#!/usr/bin/env python3
"""Exact JAX (jax.jit + jax.lax.scan on OpenXLA CPU) twin of BCIR Advanced Mixers.

Supports ALL architectures with bit-matched flat parameter layout & mup_v1
decoupled AdamW:
  - AMIX_GQA (0):           Grouped-Query Attention + NeoX half-split RoPE
  - AMIX_MPK (1):           Full-Markov Kalman-slot recurrence via jax.lax.scan
                            (supports exact FP64 under jax_enable_x64=True AND
                            pure FP32 XLA speed ablation!)
  - AMIX_WEDGE (2):         Global Query-Aware Plucker Wedge (prefix sum + unit norm)
  - AMIX_WEDGE_ONORM (3):   Post-gate RMSNorm Wedge
  - AMIX_WEDGE_GNORM (4):   Pre-gate RMSNorm Wedge
  - AMIX_WEDGE_GNORM_T1 (5): Position-masked (t >= 1) pre-gate RMSNorm Wedge
  - Optional UC-8b/SLM-7 FeatureEmbedding (vocab_feats[V, F] @ feat_proj[F, D])
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import jax
import jax.numpy as jnp
import numpy as np

AMIX_GQA = 0
AMIX_MPK = 1
AMIX_WEDGE = 2
AMIX_WEDGE_ONORM = 3
AMIX_WEDGE_GNORM = 4
AMIX_WEDGE_GNORM_T1 = 5


@dataclass
class JaxSpec:
    vocab: int
    width: int
    heads: int
    kvheads: int
    layers: int
    ff: int
    layer_mixer: List[int]
    mpk_states: int = 16
    wedge_rank: int = 22
    rope_base: float = 10000.0
    rms_eps: float = 1e-5
    feat_dim: int = 0
    tied: int = 0
    feat_gate: float = 0.0
    mup_d_base: int = 128


def _rmsnorm(x: jax.Array, w: jax.Array, eps: float) -> jax.Array:
    ms = jnp.mean(x * x, axis=-1, keepdims=True)
    inv = jax.lax.rsqrt(ms + eps)
    return (x * inv) * w


def _rope_apply(x: jax.Array, cos_t: jax.Array, sin_t: jax.Array) -> jax.Array:
    # x: [B, T, H, dh], cos_t/sin_t: [1, T, 1, dh//2]
    half = x.shape[-1] // 2
    x1 = x[..., :half]
    x2 = x[..., half:]
    y1 = x1 * cos_t - x2 * sin_t
    y2 = x2 * cos_t + x1 * sin_t
    return jnp.concatenate([y1, y2], axis=-1)


def _gqa_layer_fwd(
    n1: jax.Array,
    wq: jax.Array,
    wk: jax.Array,
    wv: jax.Array,
    cos_t: jax.Array,
    sin_t: jax.Array,
    causal_mask: jax.Array,
    H: int,
    HKV: int,
    dh: int,
) -> jax.Array:
    B, T, _ = n1.shape
    q = jnp.matmul(n1, wq.T).reshape(B, T, H, dh)
    k = jnp.matmul(n1, wk.T).reshape(B, T, HKV, dh)
    v = jnp.matmul(n1, wv.T).reshape(B, T, HKV, dh)
    q = _rope_apply(q, cos_t, sin_t)
    k = _rope_apply(k, cos_t, sin_t)
    # [B, H, T, dh]
    q = jnp.transpose(q, (0, 2, 1, 3))
    k = jnp.transpose(k, (0, 2, 1, 3))
    v = jnp.transpose(v, (0, 2, 1, 3))
    grp = H // HKV
    if grp > 1:
        k = jnp.repeat(k, grp, axis=1)
        v = jnp.repeat(v, grp, axis=1)
    scale = 1.0 / math.sqrt(float(dh))
    scores = jnp.matmul(q, jnp.swapaxes(k, -1, -2)) * scale
    scores = jnp.where(causal_mask, scores, -1e9)
    probs = jax.nn.softmax(scores, axis=-1)
    ctx = jnp.matmul(probs, v)
    return jnp.transpose(ctx, (0, 2, 1, 3)).reshape(B, T, H * dh)


def _mpk_scan_fwd(
    q: jax.Array,
    k: jax.Array,
    v: jax.Array,
    rpre: jax.Array,
    trans: jax.Array,
    u: jax.Array,
    qn: jax.Array,
    p0: jax.Array,
    br: jax.Array,
    use_fp64: bool,
) -> jax.Array:
    """Exact full-Markov Kalman-slot recurrence compiled natively via jax.lax.scan."""
    B, T, H, dh = q.shape
    S = u.shape[1]
    dt = jnp.float64 if use_fp64 else jnp.float32
    sc = 1.0 / math.sqrt(float(dh))

    q_d = q.astype(dt)
    k_d = k.astype(dt)
    v_d = v.astype(dt)
    rpre_d = rpre.astype(dt)

    # Row log-softmax of trans: [H, S, S]
    log_A = jax.nn.log_softmax(trans.astype(dt), axis=-1)
    A = jnp.exp(log_A)  # [H, S, S]
    U_d = u.astype(dt)  # [H, S, dh]
    Q_d = jax.nn.softplus(qn.astype(dt))[None, :, None]  # [1, H, 1]
    P0_d = jax.nn.softplus(p0.astype(dt))                # [H]
    br_d = br.astype(dt)[None, None, :]                  # [1, 1, H]
    R_d = jax.nn.softplus(rpre_d + br_d) + 1e-4          # [B, T, H]

    # Precompute phi_k and w_q over all T (vectorized outside scan!)
    # k_d: [B, T, H, dh], U_d: [H, S, dh] -> [B, T, H, S]
    phi_all = jnp.einsum("bthd,hsd->bths", k_d, U_d) * sc
    wq_logits = jnp.einsum("bthd,hsd->bths", q_d, U_d) * sc
    wq_all = jax.nn.softmax(wq_logits, axis=-1)  # [B, T, H, S]

    # Transpose time axis first for lax.scan: [T, B, H, ...]
    phi_t = jnp.transpose(phi_all, (1, 0, 2, 3))
    wq_t = jnp.transpose(wq_all, (1, 0, 2, 3))
    v_t = jnp.transpose(v_d, (1, 0, 2, 3))
    R_t = jnp.transpose(R_d, (1, 0, 2))  # [T, B, H]

    alpha0 = jnp.full((B, H, S), 1.0 / float(S), dtype=dt)
    M0 = jnp.zeros((B, H, S, dh), dtype=dt)
    P_init = jnp.broadcast_to(P0_d[None, :, None], (B, H, S))

    def step_fn(carry, xs):
        alp, M, P = carry
        phi, wq, vv, Rv = xs
        # pi[b, h, j] = sum_i alp[b, h, i] * A[h, i, j]
        pi = jnp.einsum("bhi,hij->bhj", alp, A)
        log_pi = jnp.log(jnp.maximum(pi, jnp.array(1e-300 if use_fp64 else 1e-30, dtype=dt)))
        lp = log_pi + phi
        alp_new = jax.nn.softmax(lp, axis=-1)  # [B, H, S]

        Pb = P + Q_d  # [B, H, S]
        num = alp_new * Pb
        K_gain = num / (num + Rv[:, :, None])  # [B, H, S]
        P_new = (1.0 - K_gain) * Pb
        M_new = M + K_gain[:, :, :, None] * (vv[:, :, None, :] - M)
        y_step = jnp.einsum("bhs,bhsd->bhd", wq, M_new)
        return (alp_new, M_new, P_new), y_step

    _, y_seq = jax.lax.scan(step_fn, (alpha0, M0, P_init), (phi_t, wq_t, v_t, R_t))
    # [T, B, H, dh] -> [B, T, H, dh]
    return jnp.transpose(y_seq, (1, 0, 2, 3)).astype(jnp.float32)


def _wedge_head_fwd(z: jax.Array, tri_i: jax.Array, tri_j: jax.Array, use_fp64: bool) -> Tuple[jax.Array, jax.Array]:
    """Exact Global Query-Aware Plucker Wedge forward (KERN_15 parity)."""
    B, T, R = z.shape
    dt = jnp.float64 if use_fp64 else jnp.float32
    z_d = z.astype(dt)

    # Exclusive prefix sum: psum[t] = sum_{u < t} z[u]
    csum = jnp.cumsum(z_d, axis=1) - z_d
    t_idx = jnp.arange(T, dtype=dt)
    inv_sq = jnp.where(t_idx > 0, 1.0 / jnp.sqrt(jnp.maximum(t_idx, 1.0)), 0.0)[None, :, None]
    v = (csum * inv_sq).astype(jnp.float32).astype(dt)  # match BCIR FP32 v_cache

    # Plucker bivector: raw_ij = z_i * v_j - z_j * v_i
    raw = z_d[:, :, tri_i] * v[:, :, tri_j] - z_d[:, :, tri_j] * v[:, :, tri_i]  # [B, T, P]
    rn = jnp.sqrt(jnp.maximum(jnp.sum(raw * raw, axis=-1, keepdims=True), jnp.array(1e-12, dtype=dt)))
    p_f32 = (raw / rn).astype(jnp.float32)

    # Unit-normalized query qv
    zn = jnp.sqrt(jnp.maximum(jnp.sum(z_d * z_d, axis=-1, keepdims=True), jnp.array(1e-12, dtype=dt)))
    qv = (z_d / zn).astype(jnp.float32).astype(dt)

    # Skew-symmetric contraction c_k = sum_i qv_i * Pm_{i, k}
    Pm = jnp.zeros((B, T, R, R), dtype=dt)
    p_d = p_f32.astype(dt)
    Pm = Pm.at[:, :, tri_i, tri_j].set(p_d)
    Pm = Pm.at[:, :, tri_j, tri_i].set(-p_d)
    c_f32 = jnp.einsum("bti,btik->btk", qv, Pm).astype(jnp.float32)
    return p_f32, c_f32


def make_param_layout(spec: JaxSpec) -> List[dict]:
    """Build exact BCIR tensor metadata list matching amix_create order."""
    V, D, H, HKV = spec.vocab, spec.width, spec.heads, spec.kvheads
    dh = D // H
    L, FF, S, R = spec.layers, spec.ff, spec.mpk_states, spec.wedge_rank
    P = (R * (R - 1)) // 2
    F = spec.feat_dim

    layout = []
    off = 0

    def reg(name: str, shape: Tuple[int, ...], is_layer_mat: bool, no_decay: bool):
        nonlocal off
        n = int(np.prod(shape))
        layout.append(
            {
                "name": name,
                "offset": off,
                "size": n,
                "shape": shape,
                "is_layer_mat": is_layer_mat,
                "no_decay": no_decay,
            }
        )
        off += n

    reg("embed", (V, D), False, False)
    if F > 0:
        reg("feat_proj", (F, D), False, False)
    for l in range(L):
        kind = spec.layer_mixer[l]
        reg(f"L{l}.norm1", (D,), False, True)
        if kind == AMIX_GQA:
            reg(f"L{l}.wq", (H * dh, D), True, False)
            reg(f"L{l}.wk", (HKV * dh, D), True, False)
            reg(f"L{l}.wv", (HKV * dh, D), True, False)
        elif kind == AMIX_MPK:
            reg(f"L{l}.wq", (H * dh, D), True, False)
            reg(f"L{l}.wk", (H * dh, D), True, False)
            reg(f"L{l}.wv", (H * dh, D), True, False)
            reg(f"L{l}.mpk_wr", (H, D), True, False)
            reg(f"L{l}.mpk_trans", (H, S, S), False, True)
            reg(f"L{l}.mpk_u", (H, S, dh), False, False)
            reg(f"L{l}.mpk_qn", (H,), False, True)
            reg(f"L{l}.mpk_p0", (H,), False, True)
            reg(f"L{l}.mpk_br", (H,), False, True)
            reg(f"L{l}.o_norm", (dh,), False, True)
        elif kind in (AMIX_WEDGE, AMIX_WEDGE_ONORM, AMIX_WEDGE_GNORM, AMIX_WEDGE_GNORM_T1):
            reg(f"L{l}.wedge_z", (R, D), True, False)
            reg(f"L{l}.wedge_p", (D, P), True, False)
            reg(f"L{l}.wedge_c", (D, R), True, False)
            reg(f"L{l}.wedge_a", (D, D), True, False)
            reg(f"L{l}.wedge_b", (D, D), True, False)
            if kind in (AMIX_WEDGE_ONORM, AMIX_WEDGE_GNORM, AMIX_WEDGE_GNORM_T1):
                reg(f"L{l}.o_norm", (D,), False, True)
        reg(f"L{l}.wo", (D, D), True, False)
        reg(f"L{l}.norm2", (D,), False, True)
        reg(f"L{l}.wgate", (FF, D), True, False)
        reg(f"L{l}.wup", (FF, D), True, False)
        reg(f"L{l}.wdown", (D, FF), True, False)
    reg("final_norm", (D,), False, True)
    if not spec.tied:
        reg("lm_head", (V, D), False, False)
    return layout


def flat_to_pytree(flat_w: np.ndarray, layout: List[dict]) -> Dict[str, jax.Array]:
    params = {}
    for info in layout:
        sl = flat_w[info["offset"] : info["offset"] + info["size"]].reshape(info["shape"])
        params[info["name"]] = jnp.asarray(sl, dtype=jnp.float32)
    return params


def pytree_to_flat(params: Dict[str, jax.Array], layout: List[dict]) -> np.ndarray:
    total = sum(info["size"] for info in layout)
    out = np.empty(total, dtype=np.float32)
    for info in layout:
        out[info["offset"] : info["offset"] + info["size"]] = np.asarray(
            params[info["name"]], dtype=np.float32
        ).ravel()
    return out


class JaxAdvMixerRunner:
    """Compiled JAX (jax.jit + lax.scan) training & eval runner matching BCIR exactly."""

    def __init__(
        self,
        spec: JaxSpec,
        T: int,
        flat_w0: np.ndarray,
        vocab_feats: Optional[np.ndarray] = None,
        mpk_fp64: bool = True,
        wedge_fp64: bool = True,
    ):
        self.spec = spec
        self.T = T
        self.layout = make_param_layout(spec)
        self.mpk_fp64 = mpk_fp64
        self.wedge_fp64 = wedge_fp64

        D, H, HKV = spec.width, spec.heads, spec.kvheads
        dh = D // H
        half = dh // 2
        # Exact FP64 -> FP32 RoPE tables matching BCIR C
        pos = np.arange(T, dtype=np.float64)[:, None]
        freqs = np.power(spec.rope_base, -2.0 * np.arange(half, dtype=np.float64) / float(dh))[None, :]
        ang = pos * freqs
        self.cos_t = jnp.asarray(np.cos(ang).astype(np.float32))[None, :, None, :]
        self.sin_t = jnp.asarray(np.sin(ang).astype(np.float32))[None, :, None, :]
        self.causal_mask = jnp.tril(jnp.ones((T, T), dtype=jnp.bool_))[None, None, :, :]

        R = spec.wedge_rank
        ti_list, tj_list = [], []
        for i in range(R):
            for j in range(i + 1, R):
                ti_list.append(i)
                tj_list.append(j)
        self.tri_i = jnp.asarray(ti_list, dtype=jnp.int32)
        self.tri_j = jnp.asarray(tj_list, dtype=jnp.int32)
        self.t_ge1_mask = (jnp.arange(T) > 0)[None, :, None]  # [1, T, 1]

        self.vocab_feats = (
            jnp.asarray(vocab_feats, dtype=jnp.float32) if vocab_feats is not None else None
        )

        # Precompute per-parameter mup LR multiplier and decay mask pytrees
        mup_mult = min(1.0, float(spec.mup_d_base) / float(spec.width)) if spec.mup_d_base > 0 else 1.0
        self.lr_mults = {
            info["name"]: (mup_mult if info["is_layer_mat"] else 1.0) for info in self.layout
        }
        self.wd_mults = {
            info["name"]: (0.0 if info["no_decay"] else 1.0) for info in self.layout
        }

        self.params = flat_to_pytree(flat_w0, self.layout)
        self.m1 = jax.tree.map(jnp.zeros_like, self.params)
        self.m2 = jax.tree.map(jnp.zeros_like, self.params)
        self.opt_step = 0

        self._build_jitted_fns()

    def _forward_logits(self, params: Dict[str, jax.Array], tokens: jax.Array) -> jax.Array:
        sp = self.spec
        D, H, HKV = sp.width, sp.heads, sp.kvheads
        dh = D // H
        eps = float(sp.rms_eps)

        x = params["embed"][tokens]  # [B, T, D]
        if sp.feat_dim > 0 and self.vocab_feats is not None and sp.feat_gate != 0.0:
            feat_emb = jnp.matmul(self.vocab_feats, params["feat_proj"])
            x = x + float(sp.feat_gate) * feat_emb[tokens]

        for l in range(sp.layers):
            kind = sp.layer_mixer[l]
            n1 = _rmsnorm(x, params[f"L{l}.norm1"], eps)
            if kind == AMIX_GQA:
                ctx = _gqa_layer_fwd(
                    n1,
                    params[f"L{l}.wq"],
                    params[f"L{l}.wk"],
                    params[f"L{l}.wv"],
                    self.cos_t,
                    self.sin_t,
                    self.causal_mask,
                    H,
                    HKV,
                    dh,
                )
            elif kind == AMIX_MPK:
                B, T, _ = n1.shape
                q = jnp.matmul(n1, params[f"L{l}.wq"].T).reshape(B, T, H, dh)
                k = jnp.matmul(n1, params[f"L{l}.wk"].T).reshape(B, T, H, dh)
                v = jnp.matmul(n1, params[f"L{l}.wv"].T).reshape(B, T, H, dh)
                rpre = jnp.matmul(n1, params[f"L{l}.mpk_wr"].T)
                y_raw = _mpk_scan_fwd(
                    q,
                    k,
                    v,
                    rpre,
                    params[f"L{l}.mpk_trans"],
                    params[f"L{l}.mpk_u"],
                    params[f"L{l}.mpk_qn"],
                    params[f"L{l}.mpk_p0"],
                    params[f"L{l}.mpk_br"],
                    use_fp64=self.mpk_fp64,
                )
                ctx = _rmsnorm(y_raw, params[f"L{l}.o_norm"], eps).reshape(B, T, D)
            elif kind in (AMIX_WEDGE, AMIX_WEDGE_ONORM, AMIX_WEDGE_GNORM, AMIX_WEDGE_GNORM_T1):
                z = jnp.matmul(n1, params[f"L{l}.wedge_z"].T)
                p, c = _wedge_head_fwd(z, self.tri_i, self.tri_j, use_fp64=self.wedge_fp64)
                g = jnp.matmul(p, params[f"L{l}.wedge_p"].T) + jnp.matmul(c, params[f"L{l}.wedge_c"].T)
                if kind == AMIX_WEDGE_GNORM:
                    g_in = _rmsnorm(g, params[f"L{l}.o_norm"], eps)
                elif kind == AMIX_WEDGE_GNORM_T1:
                    # Position-masked pre-gate g_norm strictly for t >= 1 (zero t=0 backward pole!)
                    g_normed = _rmsnorm(g, params[f"L{l}.o_norm"], eps)
                    g_in = jnp.where(self.t_ge1_mask, g_normed, 0.0)
                else:
                    g_in = g
                apre = jnp.matmul(n1, params[f"L{l}.wedge_a"].T) + jnp.matmul(g_in, params[f"L{l}.wedge_b"].T)
                a_sig = jax.nn.sigmoid(apre)
                gated = a_sig * n1 + (1.0 - a_sig) * g_in
                if kind == AMIX_WEDGE_ONORM:
                    ctx = _rmsnorm(gated, params[f"L{l}.o_norm"], eps)
                else:
                    ctx = gated
            else:
                raise ValueError(f"Unknown mixer kind: {kind}")

            x_mid = x + jnp.matmul(ctx, params[f"L{l}.wo"].T)
            n2 = _rmsnorm(x_mid, params[f"L{l}.norm2"], eps)
            gate = jnp.matmul(n2, params[f"L{l}.wgate"].T)
            up = jnp.matmul(n2, params[f"L{l}.wup"].T)
            h = jax.nn.silu(gate) * up
            x = x_mid + jnp.matmul(h, params[f"L{l}.wdown"].T)

        xf = _rmsnorm(x, params["final_norm"], eps)
        lm_w = params["embed"] if sp.tied else params["lm_head"]
        return jnp.matmul(xf, lm_w.T)

    def _loss_fn(self, params: Dict[str, jax.Array], tokens: jax.Array, targets: jax.Array) -> jax.Array:
        logits = self._forward_logits(params, tokens)  # [B, T, V]
        V = self.spec.vocab
        valid = targets < V
        safe_tg = jnp.where(valid, targets, 0)
        lse = jax.nn.logsumexp(logits, axis=-1)
        picked = jnp.take_along_axis(logits, safe_tg[..., None], axis=-1)[..., 0]
        row_loss = jnp.where(valid, lse - picked, 0.0)
        denom = jnp.maximum(jnp.sum(valid.astype(jnp.float32)), 1.0)
        return jnp.sum(row_loss) / denom

    def _build_jitted_fns(self):
        lr_mults = self.lr_mults
        wd_mults = self.wd_mults

        @jax.jit
        def fwd_fn(params, tokens):
            return self._forward_logits(params, tokens)

        @jax.jit
        def loss_and_grad_fn(params, tokens, targets):
            return jax.value_and_grad(self._loss_fn)(params, tokens, targets)

        @jax.jit
        def train_step_fn(params, m1, m2, step_idx, tokens, targets, lr, beta1, beta2, eps, wd, clip):
            loss, grads = jax.value_and_grad(self._loss_fn)(params, tokens, targets)
            # Global L2 norm
            sq_sum = sum(jnp.sum(g.astype(jnp.float32) ** 2) for g in jax.tree.leaves(grads))
            gnorm = jnp.sqrt(sq_sum)
            cs = jnp.where((clip > 0.0) & (gnorm > clip), clip / jnp.maximum(gnorm, 1e-12), 1.0)

            step_f = step_idx.astype(jnp.float32)
            bc1 = 1.0 - jnp.power(beta1, step_f)
            bc2 = 1.0 - jnp.power(beta2, step_f)

            new_params = {}
            new_m1 = {}
            new_m2 = {}
            for k in params:
                g = grads[k] * cs
                m1_k = beta1 * m1[k] + (1.0 - beta1) * g
                m2_k = beta2 * m2[k] + (1.0 - beta2) * (g * g)
                t_lr = lr * lr_mults[k]
                t_wd = wd * wd_mults[k]
                w_k = params[k] * (1.0 - t_lr * t_wd) - (t_lr / bc1) * m1_k / (
                    jnp.sqrt(m2_k / bc2) + eps
                )
                new_params[k] = w_k
                new_m1[k] = m1_k
                new_m2[k] = m2_k
            return new_params, new_m1, new_m2, loss, gnorm

        @jax.jit
        def eval_batch_fn(params, tokens, targets):
            logits = self._forward_logits(params, tokens)
            V = self.spec.vocab
            valid = targets < V
            safe_tg = jnp.where(valid, targets, 0)
            lse = jax.nn.logsumexp(logits, axis=-1)
            picked = jnp.take_along_axis(logits, safe_tg[..., None], axis=-1)[..., 0]
            ce_sum = jnp.sum(jnp.where(valid, lse - picked, 0.0))
            preds = jnp.argmax(logits, axis=-1)
            acc_sum = jnp.sum(jnp.where(valid, (preds == targets).astype(jnp.float32), 0.0))
            cnt = jnp.sum(valid.astype(jnp.float32))
            return ce_sum, acc_sum, cnt

        self._fwd_fn = fwd_fn
        self._loss_and_grad_fn = loss_and_grad_fn
        self._train_step_fn = train_step_fn
        self._eval_batch_fn = eval_batch_fn

    def forward(self, tokens_np: np.ndarray) -> np.ndarray:
        out = self._fwd_fn(self.params, jnp.asarray(tokens_np, dtype=jnp.int32))
        return np.asarray(jax.block_until_ready(out), dtype=np.float32)

    def loss_and_grad(self, tokens_np: np.ndarray, targets_np: np.ndarray) -> Tuple[float, np.ndarray]:
        loss, grads = self._loss_and_grad_fn(
            self.params, jnp.asarray(tokens_np, dtype=jnp.int32), jnp.asarray(targets_np, dtype=jnp.int32)
        )
        jax.block_until_ready(grads)
        return float(loss), pytree_to_flat(grads, self.layout)

    def step(
        self,
        tokens_np: np.ndarray,
        targets_np: np.ndarray,
        lr: float,
        beta1: float = 0.9,
        beta2: float = 0.95,
        eps: float = 1e-8,
        wd: float = 0.02,
        clip: float = 1.0,
    ) -> Tuple[float, float]:
        self.opt_step += 1
        self.params, self.m1, self.m2, loss, gnorm = self._train_step_fn(
            self.params,
            self.m1,
            self.m2,
            jnp.asarray(self.opt_step, dtype=jnp.int32),
            jnp.asarray(tokens_np, dtype=jnp.int32),
            jnp.asarray(targets_np, dtype=jnp.int32),
            jnp.asarray(lr, dtype=jnp.float32),
            jnp.asarray(beta1, dtype=jnp.float32),
            jnp.asarray(beta2, dtype=jnp.float32),
            jnp.asarray(eps, dtype=jnp.float32),
            jnp.asarray(wd, dtype=jnp.float32),
            jnp.asarray(clip, dtype=jnp.float32),
        )
        jax.block_until_ready(self.params)
        return float(loss), float(gnorm)

    def eval_dataset(
        self,
        tokens_seq: np.ndarray,
        targets_seq: np.ndarray,
        B: int,
        tok_byte_lens: Optional[np.ndarray] = None,
    ) -> Tuple[float, float, float]:
        n_batches = tokens_seq.shape[0] // B
        tot_ce = 0.0
        tot_acc = 0.0
        tot_cnt = 0.0
        tot_bytes = 0.0
        for bi in range(n_batches):
            tk = tokens_seq[bi * B : (bi + 1) * B]
            tg = targets_seq[bi * B : (bi + 1) * B]
            ce_s, acc_s, cnt = self._eval_batch_fn(
                self.params, jnp.asarray(tk, dtype=jnp.int32), jnp.asarray(tg, dtype=jnp.int32)
            )
            tot_ce += float(ce_s)
            tot_acc += float(acc_s)
            tot_cnt += float(cnt)
            if tok_byte_lens is not None:
                valid = tg < self.spec.vocab
                tot_bytes += float(np.sum(tok_byte_lens[tg[valid]]))
        mean_ce = tot_ce / max(tot_cnt, 1.0)
        mean_acc = tot_acc / max(tot_cnt, 1.0)
        bpb = (tot_ce / math.log(2.0)) / max(tot_bytes, 1.0) if tok_byte_lens is not None else 0.0
        return mean_ce, mean_acc, bpb

    def weights_flat(self) -> np.ndarray:
        return pytree_to_flat(self.params, self.layout)
