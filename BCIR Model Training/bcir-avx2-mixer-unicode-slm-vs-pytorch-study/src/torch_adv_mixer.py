"""Bit-matched PyTorch 2.16 twin of BCIR Haswell-EP AVX2 Mixer+SLM Engine.

Supports GQA, full-Markov MPK, Global Query-Aware Plucker Wedge, optional
UC-8b/SLM-7 FeatureEmbedding (vocab_feats @ feat_proj * feat_gate), exact
mup_v1 AdamW (fused=True AND exact FP64 reference), AND true B=1 cached
autoregressive decode for apples-to-apples speed & accuracy comparison.
"""
from __future__ import annotations

import math
import torch
import torch.nn.functional as F
from torch import nn

MPK_R_EPS = 1e-4


def rms_norm(x: torch.Tensor, g: torch.Tensor, eps: float) -> torch.Tensor:
    # Match BCIR Rule P3 FP64 sum-of-squares statistic
    xd = x.double()
    inv = torch.rsqrt(xd.pow(2).mean(-1, keepdim=True) + eps)
    return (xd * inv * g.double()).to(x.dtype)


def rope_tables(max_t: int, dh: int, base: float = 10000.0):
    half = dh // 2
    k = torch.arange(half, dtype=torch.float64)
    f = base ** (-2.0 * k / dh)
    ang = torch.arange(max_t, dtype=torch.float64)[:, None] * f[None, :]
    return ang.cos().float(), ang.sin().float()


def apply_rope(x: torch.Tensor, cos: torch.Tensor, sin: torch.Tensor) -> torch.Tensor:
    half = x.shape[-1] // 2
    x1, x2 = x[..., :half], x[..., half:]
    return torch.cat((x1 * cos - x2 * sin, x2 * cos + x1 * sin), dim=-1)


def mpk_scan(q, k, v, rpre, trans, u, qn, p0, br, S: int, rec_dtype=torch.float64):
    B, T, H, dh = q.shape
    dt = rec_dtype
    sc = 1.0 / math.sqrt(dh)
    A = torch.softmax(trans.to(dt).view(H, S, S), dim=-1)
    U = u.to(dt).view(H, S, dh)
    Q = F.softplus(qn.to(dt))
    P0 = F.softplus(p0.to(dt))
    R = F.softplus(rpre.to(dt) + br.to(dt)) + MPK_R_EPS
    phi = torch.einsum("bthc,hjc->bthj", k.to(dt), U) * sc
    wq = torch.softmax(torch.einsum("bthc,hjc->bthj", q.to(dt), U) * sc, dim=-1)
    vv = v.to(dt)
    alpha = torch.full((B, H, S), 1.0 / S, dtype=dt, device=q.device)
    M = torch.zeros((B, H, S, dh), dtype=dt, device=q.device)
    P = P0.view(1, H, 1).expand(B, H, S)
    ys = []
    phis, wqs, Rs, vs = phi.unbind(1), wq.unbind(1), R.unbind(1), vv.unbind(1)
    Qh = Q.view(1, H, 1)
    for t in range(T):
        pi = torch.einsum("bhi,hij->bhj", alpha, A)
        a = pi * torch.exp(phis[t] - phis[t].amax(-1, keepdim=True))
        alpha = a / a.sum(-1, keepdim=True)
        Pb = P + Qh
        num = alpha * Pb
        K = num / (num + Rs[t].unsqueeze(-1))
        M = M + K.unsqueeze(-1) * (vs[t].unsqueeze(2) - M)
        P = (1.0 - K) * Pb
        ys.append(torch.einsum("bhj,bhjc->bhc", wqs[t], M))
    return torch.stack(ys, dim=1).to(q.dtype)


def wedge_head(z: torch.Tensor, rec_dtype=torch.float64):
    B, T, R = z.shape
    zs = z.to(rec_dtype)
    csum = torch.cumsum(zs, dim=1) - zs
    t = torch.arange(T, device=z.device, dtype=rec_dtype)
    scale = torch.where(t > 0, 1.0 / t.clamp(min=1).sqrt(), torch.zeros_like(t))
    v = (csum * scale.view(1, T, 1)).to(z.dtype)
    iu, ku = torch.triu_indices(R, R, offset=1, device=z.device)
    raw = z[..., iu].to(rec_dtype) * v[..., ku].to(rec_dtype) - z[..., ku].to(rec_dtype) * v[..., iu].to(rec_dtype)
    nrm = raw.pow(2).sum(-1, keepdim=True).clamp(min=1e-12).sqrt()
    p = (raw / nrm).to(z.dtype)
    zn = z.to(rec_dtype).pow(2).sum(-1, keepdim=True).clamp(min=1e-12).sqrt()
    qv = (z.to(rec_dtype) / zn).to(z.dtype)
    Pm = z.new_zeros(B, T, R, R)
    Pm[..., iu, ku] = p
    Pm = Pm - Pm.transpose(-1, -2)
    c = torch.einsum("bti,btik->btk", qv.to(rec_dtype), Pm.to(rec_dtype)).to(z.dtype)
    return p, c


class TorchAdvMixer(nn.Module):
    def __init__(
        self,
        layout: list[dict],
        mixers: list[str],
        *,
        vocab: int,
        width: int,
        heads: int,
        kvheads: int,
        ff: int,
        max_t: int,
        mpk_states: int = 16,
        wedge_rank: int = 22,
        rope_base: float = 10000.0,
        rms_eps: float = 1e-5,
        feat_dim: int = 0,
        feat_gate: float = 0.0,
        rec_dtype=torch.float64,
    ):
        super().__init__()
        self.layout = list(layout)
        self.mixers = list(mixers)
        self.V, self.D, self.H, self.HKV, self.FF = vocab, width, heads, kvheads, ff
        self.dh = width // heads
        self.S, self.R = mpk_states, wedge_rank
        self.rope_base = float(rope_base)
        self.eps = rms_eps
        self.feat_dim = feat_dim
        self.feat_gate = feat_gate
        self.rec_dtype = rec_dtype

        self.params = nn.ParameterDict()
        for t in self.layout:
            shape = (t["rows"], t["cols"]) if t["rows"] > 1 else (t["cols"],)
            self.params[t["name"].replace(".", "__")] = nn.Parameter(torch.zeros(shape, dtype=torch.float32))

        cos, sin = rope_tables(max_t, self.dh, self.rope_base)
        self.register_buffer("cos", cos, persistent=False)
        self.register_buffer("sin", sin, persistent=False)
        self.register_buffer("vocab_feats", None, persistent=False)
        iu, ku = torch.triu_indices(self.R, self.R, offset=1)
        self.register_buffer("wedge_iu", iu, persistent=False)
        self.register_buffer("wedge_ku", ku, persistent=False)

    def w(self, name: str) -> torch.Tensor:
        return self.params[name.replace(".", "__")]

    def set_vocab_feats(self, feats: torch.Tensor):
        self.vocab_feats = feats.float().contiguous()

    @torch.no_grad()
    def from_bcir(self, flat: torch.Tensor):
        for t in self.layout:
            n = t["rows"] * t["cols"]
            p = self.w(t["name"])
            p.copy_(flat[t["offset"] : t["offset"] + n].view_as(p))

    @torch.no_grad()
    def to_bcir(self, n_params: int) -> torch.Tensor:
        out = torch.zeros(n_params, dtype=torch.float32)
        for t in self.layout:
            n = t["rows"] * t["cols"]
            out[t["offset"] : t["offset"] + n] = self.w(t["name"]).detach().float().reshape(-1)
        return out

    @torch.no_grad()
    def grads_to_bcir(self, n_params: int) -> torch.Tensor:
        out = torch.zeros(n_params, dtype=torch.float32)
        for t in self.layout:
            n = t["rows"] * t["cols"]
            g = self.w(t["name"]).grad
            if g is not None:
                out[t["offset"] : t["offset"] + n] = g.detach().float().reshape(-1)
        return out

    def mup_param_groups(self, lr: float, wd: float = 0.1, mup_d_base: int = 128) -> list[dict]:
        mult = min(1.0, mup_d_base / self.D) if mup_d_base > 0 else 1.0
        groups: dict[tuple[bool, float], list[nn.Parameter]] = {}
        for t in self.layout:
            p = self.w(t["name"])
            dec = not t["no_decay"]
            lm = mult if t["is_layer_mat"] else 1.0
            groups.setdefault((dec, lm), []).append(p)
        return [
            {"params": ps, "lr": lr * lm, "lr_mult": lm, "weight_decay": wd if dec else 0.0}
            for (dec, lm), ps in sorted(groups.items())
        ]

    def _attn(self, l: int, n1: torch.Tensor, B: int, T: int) -> torch.Tensor:
        H, HKV, dh = self.H, self.HKV, self.dh
        q = F.linear(n1, self.w(f"L{l}.wq")).view(B, T, H, dh)
        k = F.linear(n1, self.w(f"L{l}.wk")).view(B, T, HKV, dh)
        v = F.linear(n1, self.w(f"L{l}.wv")).view(B, T, HKV, dh)
        cos = self.cos[:T].view(1, T, 1, -1).to(q.dtype)
        sin = self.sin[:T].view(1, T, 1, -1).to(q.dtype)
        q, k = apply_rope(q, cos, sin), apply_rope(k, cos, sin)
        y = F.scaled_dot_product_attention(
            q.transpose(1, 2),
            k.transpose(1, 2),
            v.transpose(1, 2),
            is_causal=True,
            enable_gqa=(HKV != H),
        )
        return y.transpose(1, 2).reshape(B, T, H * dh)

    def _mpk(self, l: int, n1: torch.Tensor, B: int, T: int) -> torch.Tensor:
        H, dh = self.H, self.dh
        q = F.linear(n1, self.w(f"L{l}.wq")).view(B, T, H, dh)
        k = F.linear(n1, self.w(f"L{l}.wk")).view(B, T, H, dh)
        v = F.linear(n1, self.w(f"L{l}.wv")).view(B, T, H, dh)
        rp = F.linear(n1, self.w(f"L{l}.mpk_wr"))
        y = mpk_scan(
            q, k, v, rp,
            self.w(f"L{l}.mpk_trans"), self.w(f"L{l}.mpk_u"),
            self.w(f"L{l}.mpk_qn"), self.w(f"L{l}.mpk_p0"), self.w(f"L{l}.mpk_br"),
            self.S, self.rec_dtype,
        )
        y = rms_norm(y.float(), self.w(f"L{l}.o_norm"), self.eps)
        return y.reshape(B, T, H * dh).to(n1.dtype)

    def _wedge(self, l: int, n1: torch.Tensor, norm_mode: str = "none") -> torch.Tensor:
        z = F.linear(n1, self.w(f"L{l}.wedge_z"))
        p, c = wedge_head(z.float(), self.rec_dtype)
        p, c = p.to(n1.dtype), c.to(n1.dtype)
        g = F.linear(p, self.w(f"L{l}.wedge_p")) + F.linear(c, self.w(f"L{l}.wedge_c"))
        if norm_mode == "pre_gate":
            g = rms_norm(g.float(), self.w(f"L{l}.o_norm"), self.eps).to(n1.dtype)
        al = torch.sigmoid(F.linear(n1, self.w(f"L{l}.wedge_a")) + F.linear(g, self.w(f"L{l}.wedge_b")))
        y = al * n1 + (1.0 - al) * g
        if norm_mode == "post_gate":
            y = rms_norm(y.float(), self.w(f"L{l}.o_norm"), self.eps).to(n1.dtype)
        return y

    def forward(self, tokens: torch.Tensor) -> torch.Tensor:
        B, T = tokens.shape
        x = F.embedding(tokens, self.w("embed"))
        if self.feat_dim > 0 and self.vocab_feats is not None and self.feat_gate != 0.0:
            fe = self.vocab_feats.to(x.dtype) @ self.w("feat_proj").to(x.dtype)
            x = x + self.feat_gate * F.embedding(tokens, fe)
        for l, kind in enumerate(self.mixers):
            n1 = rms_norm(x, self.w(f"L{l}.norm1"), self.eps)
            if kind == "gqa":
                ctx = self._attn(l, n1, B, T)
            elif kind == "mpk":
                ctx = self._mpk(l, n1, B, T)
            elif kind == "wedge":
                ctx = self._wedge(l, n1, norm_mode="none")
            elif kind == "wedge_onorm":
                ctx = self._wedge(l, n1, norm_mode="post_gate")
            elif kind == "wedge_gnorm":
                ctx = self._wedge(l, n1, norm_mode="pre_gate")
            else:
                raise ValueError(kind)
            x = x + F.linear(ctx, self.w(f"L{l}.wo"))
            n2 = rms_norm(x, self.w(f"L{l}.norm2"), self.eps)
            h = F.silu(F.linear(n2, self.w(f"L{l}.wgate"))) * F.linear(n2, self.w(f"L{l}.wup"))
            x = x + F.linear(h, self.w(f"L{l}.wdown"))
        x = rms_norm(x, self.w("final_norm"), self.eps)
        lm_w = self.w("lm_head") if "lm_head" in self.params else self.w("embed")
        return F.linear(x, lm_w)

    # ---- True Cached B=1 Autoregressive Decode (for Track 2 comparison) ----
    @torch.no_grad()
    def init_decode_cache(self, max_ctx: int, dtype: torch.dtype = torch.float32) -> dict:
        cos, sin = rope_tables(max_ctx, self.dh, self.rope_base)
        lm_w = self.w("lm_head") if "lm_head" in self.params else self.w("embed")
        cache: dict = {
            "pos": 0,
            "max_ctx": max_ctx,
            "dtype": dtype,
            "cos": cos.to(dtype),
            "sin": sin.to(dtype),
            "layers": [],
            "feat_emb": None,
            "lm_head": lm_w.detach().to(dtype),
            "embed": self.w("embed").detach().to(dtype),
            "final_norm": self.w("final_norm").detach().float(),
        }
        if self.feat_dim > 0 and self.vocab_feats is not None and self.feat_gate != 0.0:
            cache["feat_emb"] = (self.vocab_feats @ self.w("feat_proj").detach().float()).to(dtype)

        for l, kind in enumerate(self.mixers):
            lc = {
                "kind": kind,
                "norm1": self.w(f"L{l}.norm1").detach().float(),
                "norm2": self.w(f"L{l}.norm2").detach().float(),
                "wo": self.w(f"L{l}.wo").detach().to(dtype),
                "wgate": self.w(f"L{l}.wgate").detach().to(dtype),
                "wup": self.w(f"L{l}.wup").detach().to(dtype),
                "wdown": self.w(f"L{l}.wdown").detach().to(dtype),
            }
            if kind == "gqa":
                lc["wq"] = self.w(f"L{l}.wq").detach().to(dtype)
                lc["wk"] = self.w(f"L{l}.wk").detach().to(dtype)
                lc["wv"] = self.w(f"L{l}.wv").detach().to(dtype)
                lc["k_cache"] = torch.zeros((1, self.HKV, max_ctx, self.dh), dtype=dtype)
                lc["v_cache"] = torch.zeros((1, self.HKV, max_ctx, self.dh), dtype=dtype)
            elif kind == "mpk":
                lc["wq"] = self.w(f"L{l}.wq").detach().to(dtype)
                lc["wk"] = self.w(f"L{l}.wk").detach().to(dtype)
                lc["wv"] = self.w(f"L{l}.wv").detach().to(dtype)
                lc["mpk_wr"] = self.w(f"L{l}.mpk_wr").detach().to(dtype)
                lc["o_norm"] = self.w(f"L{l}.o_norm").detach().float()
                lc["A"] = torch.softmax(self.w(f"L{l}.mpk_trans").detach().double().view(self.H, self.S, self.S), dim=-1)
                lc["U"] = self.w(f"L{l}.mpk_u").detach().double().view(self.H, self.S, self.dh)
                lc["Q"] = F.softplus(self.w(f"L{l}.mpk_qn").detach().double()).view(self.H, 1)
                lc["P0"] = F.softplus(self.w(f"L{l}.mpk_p0").detach().double())
                lc["br"] = self.w(f"L{l}.mpk_br").detach().double()
                lc["alpha"] = torch.full((self.H, self.S), 1.0 / self.S, dtype=torch.float64)
                lc["M"] = torch.zeros((self.H, self.S, self.dh), dtype=torch.float64)
                lc["P"] = lc["P0"].view(self.H, 1).expand(self.H, self.S).clone()
            elif kind in ("wedge", "wedge_onorm", "wedge_gnorm"):
                lc["wedge_z"] = self.w(f"L{l}.wedge_z").detach().to(dtype)
                lc["wedge_p"] = self.w(f"L{l}.wedge_p").detach().to(dtype)
                lc["wedge_c"] = self.w(f"L{l}.wedge_c").detach().to(dtype)
                lc["wedge_a"] = self.w(f"L{l}.wedge_a").detach().to(dtype)
                lc["wedge_b"] = self.w(f"L{l}.wedge_b").detach().to(dtype)
                if kind in ("wedge_onorm", "wedge_gnorm"):
                    lc["o_norm"] = self.w(f"L{l}.o_norm").detach().float()
                lc["psum"] = torch.zeros((self.R,), dtype=torch.float64)
            cache["layers"].append(lc)
        return cache

    @torch.no_grad()
    def decode_step(self, token: int, cache: dict, return_logits: bool = True) -> torch.Tensor | None:
        pos = cache["pos"]
        dt = cache["dtype"]
        x = cache["embed"][token].unsqueeze(0)  # [1, D]
        if cache["feat_emb"] is not None:
            x = x + self.feat_gate * cache["feat_emb"][token].unsqueeze(0)
        cos = cache["cos"][pos].view(1, 1, -1)
        sin = cache["sin"][pos].view(1, 1, -1)
        sc_mpk = 1.0 / math.sqrt(self.dh)

        for lc in cache["layers"]:
            n1 = rms_norm(x.float(), lc["norm1"], self.eps).to(dt)
            kind = lc["kind"]
            if kind == "gqa":
                q = F.linear(n1, lc["wq"]).view(1, self.H, self.dh)
                k = F.linear(n1, lc["wk"]).view(1, self.HKV, self.dh)
                v = F.linear(n1, lc["wv"]).view(1, self.HKV, self.dh)
                q = apply_rope(q, cos, sin).unsqueeze(2)  # [1, H, 1, dh]
                k = apply_rope(k, cos, sin)
                lc["k_cache"][:, :, pos, :] = k
                lc["v_cache"][:, :, pos, :] = v
                y = F.scaled_dot_product_attention(
                    q,
                    lc["k_cache"][:, :, : pos + 1, :],
                    lc["v_cache"][:, :, : pos + 1, :],
                    is_causal=False,
                    enable_gqa=(self.HKV != self.H),
                )
                ctx = y.reshape(1, self.D)
            elif kind == "mpk":
                q = F.linear(n1, lc["wq"]).double().view(self.H, self.dh)
                k = F.linear(n1, lc["wk"]).double().view(self.H, self.dh)
                v = F.linear(n1, lc["wv"]).double().view(self.H, self.dh)
                rpre = F.linear(n1, lc["mpk_wr"]).double().view(self.H)
                R = F.softplus(rpre + lc["br"]) + MPK_R_EPS
                pi = torch.einsum("hi,hij->hj", lc["alpha"], lc["A"])
                phi = torch.einsum("hc,hjc->hj", k, lc["U"]) * sc_mpk
                a = pi * torch.exp(phi - phi.amax(-1, keepdim=True))
                lc["alpha"] = a / a.sum(-1, keepdim=True)
                Pb = lc["P"] + lc["Q"]
                num = lc["alpha"] * Pb
                K = num / (num + R.unsqueeze(-1))
                lc["M"] = lc["M"] + K.unsqueeze(-1) * (v.unsqueeze(1) - lc["M"])
                lc["P"] = (1.0 - K) * Pb
                wq = torch.softmax(torch.einsum("hc,hjc->hj", q, lc["U"]) * sc_mpk, dim=-1)
                y_raw = torch.einsum("hj,hjc->hc", wq, lc["M"]).float()
                ctx = rms_norm(y_raw, lc["o_norm"], self.eps).reshape(1, self.D).to(dt)
            elif kind in ("wedge", "wedge_onorm", "wedge_gnorm"):
                z = F.linear(n1, lc["wedge_z"]).squeeze(0)
                zd = z.double()
                v = (lc["psum"] / math.sqrt(pos)).float() if pos > 0 else torch.zeros_like(z)
                lc["psum"] = lc["psum"] + zd
                iu, ku = self.wedge_iu, self.wedge_ku
                raw = zd[iu] * v.double()[ku] - zd[ku] * v.double()[iu]
                nrm = raw.pow(2).sum().clamp(min=1e-12).sqrt()
                p = (raw / nrm).float()
                zn = zd.pow(2).sum().clamp(min=1e-12).sqrt()
                qv = (zd / zn).float()
                Pm = z.new_zeros((self.R, self.R), dtype=torch.float32)
                Pm[iu, ku] = p
                Pm = Pm - Pm.T
                c = (qv.double() @ Pm.double()).float()
                g = F.linear(p.to(dt).unsqueeze(0), lc["wedge_p"]) + F.linear(c.to(dt).unsqueeze(0), lc["wedge_c"])
                if kind == "wedge_gnorm":
                    g = rms_norm(g.float(), lc["o_norm"], self.eps).to(dt)
                al = torch.sigmoid(F.linear(n1, lc["wedge_a"]) + F.linear(g, lc["wedge_b"]))
                ctx = al * n1 + (1.0 - al) * g
                if kind == "wedge_onorm":
                    ctx = rms_norm(ctx.float(), lc["o_norm"], self.eps).to(dt)
            x = x + F.linear(ctx, lc["wo"])
            n2 = rms_norm(x.float(), lc["norm2"], self.eps).to(dt)
            h = F.silu(F.linear(n2, lc["wgate"])) * F.linear(n2, lc["wup"])
            x = x + F.linear(h, lc["wdown"])

        x_f = rms_norm(x.float(), cache["final_norm"], self.eps).to(dt)
        cache["pos"] = pos + 1
        if not return_logits:
            return None
        return F.linear(x_f, cache["lm_head"]).squeeze(0).float()
