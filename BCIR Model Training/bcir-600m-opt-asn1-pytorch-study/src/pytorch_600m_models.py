"""Fair, production-optimized PyTorch 2.15+cpu 600M baselines.

Implements:
  1. PyTorch-600M (608.381M Dense GQA Llama-3 architecture: d=1536, L=24, h=24,
     kv_h=4, ff=4192, V=4096, RoPE, RMSNorm, SwiGLU, untied head) using native
     oneDNN/MKL AVX2 FP32 GEMMs, F.scaled_dot_product_attention, preallocated
     static KV cache, torch.utils.checkpoint layer rematerialization,
     torch.optim.Adafactor (matching BCIR AdaBF16's factored memory class so
     PyTorch runs cleanly inside 7.8 GiB RAM without OS swap distortion), and
     torch.inference_mode().
  2. PyTorch-MoE-600M (604.89M total / 204.3M active: d=1024, L=24, h=16,
     kv_h=4, 1 shared ff=640 + 16 routed ff=384, top_k=2, V=4096) control so
     the study rigorously separates architectural sparsity speedup from BCIR
     C11/StreamPack/ASN.1 runtime/kernel gains.
  3. Optional torch.ao.quantization dynamic qint8 decode control.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from torch.utils.checkpoint import checkpoint


def _apply_rope(x: torch.Tensor, cos: torch.Tensor, sin: torch.Tensor) -> torch.Tensor:
    # x: [B, H, T, dh], cos/sin: [1, 1, T, dh//2]
    half = x.shape[-1] // 2
    x1 = x[..., :half]
    x2 = x[..., half:]
    return torch.cat([x1 * cos - x2 * sin, x1 * sin + x2 * cos], dim=-1)


def _precompute_rope(max_ctx: int, dh: int, base: float = 10000.0) -> tuple[torch.Tensor, torch.Tensor]:
    half = dh // 2
    inv_freq = 1.0 / (base ** (torch.arange(0, half, dtype=torch.float32) * 2.0 / dh))
    pos = torch.arange(max_ctx, dtype=torch.float32)
    angles = torch.outer(pos, inv_freq)
    return torch.cos(angles)[None, None, :, :], torch.sin(angles)[None, None, :, :]


class RMSNorm(nn.Module):
    def __init__(self, d: int, eps: float = 1e-6):
        super().__init__()
        self.weight = nn.Parameter(torch.ones(d, dtype=torch.float32))
        self.eps = eps

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        var = x.pow(2).mean(dim=-1, keepdim=True)
        return x * torch.rsqrt(var + self.eps) * self.weight


class GQABlock(nn.Module):
    def __init__(self, d: int, h: int, kv_h: int, ff: int, n_layers: int):
        super().__init__()
        self.d = d
        self.h = h
        self.kv_h = kv_h
        self.dh = d // h
        self.gsize = h // kv_h

        self.norm1 = RMSNorm(d)
        self.wq = nn.Linear(d, d, bias=False)
        self.wk = nn.Linear(d, kv_h * self.dh, bias=False)
        self.wv = nn.Linear(d, kv_h * self.dh, bias=False)
        self.wo = nn.Linear(d, d, bias=False)

        self.norm2 = RMSNorm(d)
        self.w1 = nn.Linear(d, ff, bias=False)
        self.w3 = nn.Linear(d, ff, bias=False)
        self.w2 = nn.Linear(ff, d, bias=False)

        base_std = 1.0 / math.sqrt(d)
        res_std = base_std / math.sqrt(2.0 * n_layers)
        for lin in (self.wq, self.wk, self.wv, self.w1, self.w3):
            nn.init.normal_(lin.weight, mean=0.0, std=base_std)
        nn.init.normal_(self.wo.weight, mean=0.0, std=res_std)
        nn.init.normal_(self.w2.weight, mean=0.0, std=res_std / math.sqrt(ff / d))

    def forward(
        self,
        x: torch.Tensor,
        cos: torch.Tensor,
        sin: torch.Tensor,
        kv_cache: tuple[torch.Tensor, torch.Tensor] | None = None,
        pos: int = 0,
    ) -> torch.Tensor:
        B, T, D = x.shape
        h1 = self.norm1(x)
        q = self.wq(h1).view(B, T, self.h, self.dh).transpose(1, 2)
        k = self.wk(h1).view(B, T, self.kv_h, self.dh).transpose(1, 2)
        v = self.wv(h1).view(B, T, self.kv_h, self.dh).transpose(1, 2)

        q = _apply_rope(q, cos[:, :, pos : pos + T, :], sin[:, :, pos : pos + T, :])
        k = _apply_rope(k, cos[:, :, pos : pos + T, :], sin[:, :, pos : pos + T, :])

        attn_mask = None
        if kv_cache is not None:
            k_buf, v_buf = kv_cache
            k_buf[:, :, pos : pos + T, :] = k
            v_buf[:, :, pos : pos + T, :] = v
            k_use = k_buf[:, :, : pos + T, :]
            v_use = v_buf[:, :, : pos + T, :]
            if T > 1 and pos > 0:
                q_pos = torch.arange(pos, pos + T, device=x.device).unsqueeze(1)
                k_pos = torch.arange(pos + T, device=x.device).unsqueeze(0)
                attn_mask = k_pos <= q_pos
                is_causal = False
            else:
                is_causal = T > 1
        else:
            k_use, v_use = k, v
            is_causal = True

        if self.gsize > 1:
            k_exp = k_use.repeat_interleave(self.gsize, dim=1)
            v_exp = v_use.repeat_interleave(self.gsize, dim=1)
        else:
            k_exp, v_exp = k_use, v_use

        o = F.scaled_dot_product_attention(q, k_exp, v_exp, attn_mask=attn_mask, is_causal=is_causal)
        o = o.transpose(1, 2).contiguous().view(B, T, D)
        x = x + self.wo(o)

        h2 = self.norm2(x)
        x = x + self.w2(F.silu(self.w1(h2)) * self.w3(h2))
        return x


class PyTorchDense600M(nn.Module):
    """608.381M standard Llama-3 GQA Transformer in PyTorch 2.15 CPU."""

    def __init__(
        self,
        vocab: int = 4096,
        d: int = 1536,
        layers: int = 24,
        heads: int = 24,
        kv_heads: int = 4,
        ff: int = 4192,
        max_ctx: int = 4096,
        use_checkpoint: bool = True,
    ):
        super().__init__()
        self.vocab = vocab
        self.d = d
        self.layers = layers
        self.heads = heads
        self.kv_heads = kv_heads
        self.dh = d // heads
        self.ff = ff
        self.use_checkpoint = use_checkpoint

        self.tok_emb = nn.Embedding(vocab, d)
        nn.init.normal_(self.tok_emb.weight, mean=0.0, std=0.02)
        self.blocks = nn.ModuleList([GQABlock(d, heads, kv_heads, ff, layers) for _ in range(layers)])
        self.final_norm = RMSNorm(d)
        self.lm_head = nn.Linear(d, vocab, bias=False)
        nn.init.normal_(self.lm_head.weight, mean=0.0, std=0.02 / math.sqrt(d / 128.0))

        cos, sin = _precompute_rope(max_ctx, self.dh)
        self.register_buffer("rope_cos", cos, persistent=False)
        self.register_buffer("rope_sin", sin, persistent=False)

    def count_params(self) -> int:
        return sum(p.numel() for p in self.parameters())

    def forward(
        self,
        tokens: torch.Tensor,
        kv_caches: list[tuple[torch.Tensor, torch.Tensor]] | None = None,
        pos: int = 0,
    ) -> torch.Tensor:
        x = self.tok_emb(tokens)
        if self.training and self.use_checkpoint and kv_caches is None:
            for blk in self.blocks:
                x = checkpoint(blk, x, self.rope_cos, self.rope_sin, None, 0, use_reentrant=False)
        else:
            for i, blk in enumerate(self.blocks):
                c = kv_caches[i] if kv_caches is not None else None
                x = blk(x, self.rope_cos, self.rope_sin, kv_cache=c, pos=pos)
        return self.lm_head(self.final_norm(x))


class MoEBlock(nn.Module):
    """Matched-architecture PyTorch MoE control block (1 shared + 16 routed, top_k=2)."""

    def __init__(self, d: int, h: int, kv_h: int, ff_shared: int, ff_exp: int, n_experts: int, top_k: int, n_layers: int):
        super().__init__()
        self.d = d
        self.h = h
        self.kv_h = kv_h
        self.dh = d // h
        self.gsize = h // kv_h
        self.n_experts = n_experts
        self.top_k = top_k

        self.norm1 = RMSNorm(d)
        self.wq = nn.Linear(d, d, bias=False)
        self.wk = nn.Linear(d, kv_h * self.dh, bias=False)
        self.wv = nn.Linear(d, kv_h * self.dh, bias=False)
        self.wo = nn.Linear(d, d, bias=False)

        self.norm2 = RMSNorm(d)
        self.router = nn.Linear(d, n_experts, bias=False)
        self.sh_w1 = nn.Linear(d, ff_shared, bias=False)
        self.sh_w3 = nn.Linear(d, ff_shared, bias=False)
        self.sh_w2 = nn.Linear(ff_shared, d, bias=False)
        self.exp_w1 = nn.ModuleList([nn.Linear(d, ff_exp, bias=False) for _ in range(n_experts)])
        self.exp_w3 = nn.ModuleList([nn.Linear(d, ff_exp, bias=False) for _ in range(n_experts)])
        self.exp_w2 = nn.ModuleList([nn.Linear(ff_exp, d, bias=False) for _ in range(n_experts)])

        base_std = 1.0 / math.sqrt(d)
        res_std = base_std / math.sqrt(2.0 * n_layers)
        for lin in (self.wq, self.wk, self.wv, self.sh_w1, self.sh_w3):
            nn.init.normal_(lin.weight, mean=0.0, std=base_std)
        nn.init.normal_(self.router.weight, mean=0.0, std=base_std * 0.5)
        nn.init.normal_(self.wo.weight, mean=0.0, std=res_std)
        nn.init.normal_(self.sh_w2.weight, mean=0.0, std=res_std / math.sqrt(ff_shared / d))
        for e in range(n_experts):
            nn.init.normal_(self.exp_w1[e].weight, mean=0.0, std=base_std)
            nn.init.normal_(self.exp_w3[e].weight, mean=0.0, std=base_std)
            nn.init.normal_(self.exp_w2[e].weight, mean=0.0, std=res_std / math.sqrt(ff_exp / d))

    def forward(
        self,
        x: torch.Tensor,
        cos: torch.Tensor,
        sin: torch.Tensor,
        kv_cache: tuple[torch.Tensor, torch.Tensor] | None = None,
        pos: int = 0,
    ) -> torch.Tensor:
        B, T, D = x.shape
        h1 = self.norm1(x)
        q = self.wq(h1).view(B, T, self.h, self.dh).transpose(1, 2)
        k = self.wk(h1).view(B, T, self.kv_h, self.dh).transpose(1, 2)
        v = self.wv(h1).view(B, T, self.kv_h, self.dh).transpose(1, 2)
        q = _apply_rope(q, cos[:, :, pos : pos + T, :], sin[:, :, pos : pos + T, :])
        k = _apply_rope(k, cos[:, :, pos : pos + T, :], sin[:, :, pos : pos + T, :])

        attn_mask = None
        if kv_cache is not None:
            k_buf, v_buf = kv_cache
            k_buf[:, :, pos : pos + T, :] = k
            v_buf[:, :, pos : pos + T, :] = v
            k_use = k_buf[:, :, : pos + T, :]
            v_use = v_buf[:, :, : pos + T, :]
            if T > 1 and pos > 0:
                q_pos = torch.arange(pos, pos + T, device=x.device).unsqueeze(1)
                k_pos = torch.arange(pos + T, device=x.device).unsqueeze(0)
                attn_mask = k_pos <= q_pos
                is_causal = False
            else:
                is_causal = T > 1
        else:
            k_use, v_use = k, v
            is_causal = True

        if self.gsize > 1:
            k_exp = k_use.repeat_interleave(self.gsize, dim=1)
            v_exp = v_use.repeat_interleave(self.gsize, dim=1)
        else:
            k_exp, v_exp = k_use, v_use

        o = F.scaled_dot_product_attention(q, k_exp, v_exp, attn_mask=attn_mask, is_causal=is_causal)
        o = o.transpose(1, 2).contiguous().view(B, T, D)
        x = x + self.wo(o)

        h2 = self.norm2(x)
        y = self.sh_w2(F.silu(self.sh_w1(h2)) * self.sh_w3(h2))

        flat = h2.view(B * T, D)
        probs = F.softmax(self.router(flat), dim=-1)
        top_w, top_i = torch.topk(probs, self.top_k, dim=-1)
        top_w = top_w / (top_w.sum(dim=-1, keepdim=True) + 1e-12)

        y_rt = torch.zeros_like(flat)
        if B * T == 1:
            for ki in range(self.top_k):
                eid = int(top_i[0, ki].item())
                wt = top_w[0, ki]
                ey = self.exp_w2[eid](F.silu(self.exp_w1[eid](flat)) * self.exp_w3[eid](flat))
                y_rt = y_rt + wt * ey
        else:
            for e in range(self.n_experts):
                mask0 = top_i[:, 0] == e
                mask1 = top_i[:, 1] == e
                idx = torch.nonzero(mask0 | mask1, as_tuple=False).squeeze(-1)
                if idx.numel() == 0:
                    continue
                xe = flat.index_select(0, idx)
                ey = self.exp_w2[e](F.silu(self.exp_w1[e](xe)) * self.exp_w3[e](xe))
                wt = torch.where(mask0.index_select(0, idx), top_w.index_select(0, idx)[:, 0], top_w.index_select(0, idx)[:, 1])
                y_rt.index_add_(0, idx, ey * wt.unsqueeze(-1))

        return x + y + y_rt.view(B, T, D)


class PyTorchMoE600M(nn.Module):
    """~600M total / ~205M active PyTorch MoE control (isolates runtime vs architecture)."""

    def __init__(
        self,
        vocab: int = 4096,
        d: int = 1024,
        layers: int = 24,
        heads: int = 16,
        kv_heads: int = 4,
        ff_shared: int = 640,
        ff_exp: int = 384,
        n_experts: int = 16,
        top_k: int = 2,
        max_ctx: int = 4096,
        use_checkpoint: bool = True,
    ):
        super().__init__()
        self.vocab = vocab
        self.d = d
        self.layers = layers
        self.heads = heads
        self.kv_heads = kv_heads
        self.dh = d // heads
        self.use_checkpoint = use_checkpoint

        self.tok_emb = nn.Embedding(vocab, d)
        nn.init.normal_(self.tok_emb.weight, mean=0.0, std=0.02)
        self.blocks = nn.ModuleList(
            [MoEBlock(d, heads, kv_heads, ff_shared, ff_exp, n_experts, top_k, layers) for _ in range(layers)]
        )
        self.final_norm = RMSNorm(d)
        self.lm_head = nn.Linear(d, vocab, bias=False)
        nn.init.normal_(self.lm_head.weight, mean=0.0, std=0.02 / math.sqrt(d / 128.0))

        cos, sin = _precompute_rope(max_ctx, self.dh)
        self.register_buffer("rope_cos", cos, persistent=False)
        self.register_buffer("rope_sin", sin, persistent=False)

    def count_params(self) -> int:
        return sum(p.numel() for p in self.parameters())

    def forward(
        self,
        tokens: torch.Tensor,
        kv_caches: list[tuple[torch.Tensor, torch.Tensor]] | None = None,
        pos: int = 0,
    ) -> torch.Tensor:
        x = self.tok_emb(tokens)
        if self.training and self.use_checkpoint and kv_caches is None:
            for blk in self.blocks:
                x = checkpoint(blk, x, self.rope_cos, self.rope_sin, None, 0, use_reentrant=False)
        else:
            for i, blk in enumerate(self.blocks):
                c = kv_caches[i] if kv_caches is not None else None
                x = blk(x, self.rope_cos, self.rope_sin, kv_cache=c, pos=pos)
        return self.lm_head(self.final_norm(x))


def benchmark_pytorch_decode(
    model: nn.Module,
    seed_tokens: np.ndarray,
    simulated_kv_ctx: int,
    n_decode_steps: int,
) -> dict:
    """Measure genuine stateful PyTorch KV-cached autoregressive decode tokens/second."""
    model.eval()
    max_ctx = max(simulated_kv_ctx, len(seed_tokens) + n_decode_steps + 4)
    if max_ctx > model.rope_cos.shape[2]:
        cos, sin = _precompute_rope(max_ctx, model.dh)
        model.rope_cos = cos
        model.rope_sin = sin

    kv_caches = [
        (
            torch.zeros(1, model.kv_heads, max_ctx, model.dh, dtype=torch.float32),
            torch.zeros(1, model.kv_heads, max_ctx, model.dh, dtype=torch.float32),
        )
        for _ in range(model.layers)
    ]
    pre_pos = 0
    if simulated_kv_ctx > len(seed_tokens) + n_decode_steps:
        pre_pos = simulated_kv_ctx - n_decode_steps - len(seed_tokens)
        for k_buf, v_buf in kv_caches:
            k_buf[:, :, :pre_pos, :].fill_(0.01)
            v_buf[:, :, :pre_pos, :].fill_(0.01)

    with torch.inference_mode():
        seed_t = torch.tensor(seed_tokens, dtype=torch.long).unsqueeze(0)
        logits = model(seed_t, kv_caches=kv_caches, pos=pre_pos)
        cur_pos = pre_pos + len(seed_tokens)
        cur_tok = int(torch.argmax(logits[0, -1]).item())

        t0 = time.perf_counter()
        for _ in range(n_decode_steps):
            inp = torch.tensor([[cur_tok]], dtype=torch.long)
            out = model(inp, kv_caches=kv_caches, pos=cur_pos)
            cur_pos += 1
            cur_tok = int(torch.argmax(out[0, -1]).item())
        dt_ms = (time.perf_counter() - t0) * 1000.0

    ms_per_tok = dt_ms / n_decode_steps
    kv_bytes_per_tok = model.layers * 2 * model.kv_heads * model.dh * 4
    return {
        "ms_per_tok": ms_per_tok,
        "tok_per_s": 1000.0 / ms_per_tok,
        "kv_state_mib": (kv_bytes_per_tok * cur_pos) / 1048576.0,
        "kv_bytes_per_tok": kv_bytes_per_tok,
        "final_pos": cur_pos,
    }
