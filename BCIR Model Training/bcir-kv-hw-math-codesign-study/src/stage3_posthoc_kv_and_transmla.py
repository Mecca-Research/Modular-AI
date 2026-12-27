#!/usr/bin/env python3
"""Stage 3: Real Checkpoint-Loaded Post-Hoc KV Compression (K3a), TransMLA vs MHA2MLA
Conversion, and Hardware-Grounded 600M/1B Haswell-EP 7.8 GiB Envelope Modeling.

Reads EXACT binary .kvckpt files trained by bcir_kv_train_cli (ZERO synthetic dummies!),
verifies exact logit/BPB parity (<1e-4) against C11 engine before running any intervention,
and evaluates:
  - Exp 3A: Precision / Rotation / Tiering on real cached KV (FP32, FP16, Q8-Affine,
            Q4-Plain, Q4-FWHT, Q4-OutlierSplit-2%, Sink4+Win64+ColdQ4-FWHT) on both
            real BPE-4096 exact UTF-8 BPB and real recall/passkey checkpoints.
  - Exp 3B: K3a Per-Layer & Per-Head Budget Allocation (Uniform, PyramidKV, InversePyramid,
            LAVa-ZeroCopy, RAPID-Curvature-SVD+Quant, GVote-DetBitmask, ConflictCut-Exact50)
            at 50%, 25%, and 12.5% KV cache budgets + K3b trained-vs-posthoc comparison.
  - Exp 3C: Training-Free TransMLA (RoRoPE + BKV-PCA) vs MHA2MLA (S_2-norm + Joint SVD)
            conversion on real trained A1_GQA_B0 checkpoint at -50% and -75% KV.
  - Exp 3D: Hardware-grounded 600M & 1B Haswell-EP 7.8 GiB RAM envelope & roofline
            model strictly separating cache footprint from per-token traffic (PR #837 rule).
"""
from __future__ import annotations

import ctypes
import os
import json
import math
import struct
import sys
from pathlib import Path
from typing import Any

import numpy as np

MODAI_ROOT = Path(__file__).resolve().parents[3]
STUDY_DIR = MODAI_ROOT / "BCIR Model Training" / "bcir-kv-hw-math-codesign-study"
RES_DIR = STUDY_DIR / "results"
WORK_DIR = Path(os.getenv("BCIR_KV_WORK", Path.home() / "kv_study_work"))
DATA_DIR = WORK_DIR / "data"
CKPT_DIR = WORK_DIR / "ckpts"

# Optional BCIR Haswell AVX2+FMA assembly GEMM accelerator (bypasses Ubuntu scalar Netlib BLAS ~300x!)
_BCIR_LIB = None
_BCIR_POOL = None
_BCIR_POOL_BUF = None
_SO_PATH = Path(os.getenv("BCIR_ASM_LIB", WORK_DIR / "bin/libbcir_asm_avx2.so"))
if _SO_PATH.exists():
    _BCIR_LIB = ctypes.CDLL(str(_SO_PATH))
    _BCIR_LIB.bcir_tensor_pool_size.argtypes = [ctypes.c_uint]
    _BCIR_LIB.bcir_tensor_pool_size.restype = ctypes.c_size_t
    _BCIR_LIB.bcir_tensor_pool_init.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint]
    _BCIR_LIB.bcir_tensor_pool_init.restype = ctypes.c_void_p
    _BCIR_LIB.bcir_asm_avx2_mm_select_pool.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
        ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t,
        ctypes.c_float, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_float, ctypes.c_void_p,
    ]
    _BCIR_LIB.bcir_asm_avx2_mm_select_pool.restype = None
    _psz = _BCIR_LIB.bcir_tensor_pool_size(2)
    if _psz > 0:
        _BCIR_POOL_BUF = (ctypes.c_ubyte * _psz)()
        _BCIR_POOL = _BCIR_LIB.bcir_tensor_pool_init(ctypes.byref(_BCIR_POOL_BUF), _psz, 2)


def mm_nt(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Computes a @ b.T in float32 using BCIR Haswell AVX2 assembly GEMM when available."""
    a32 = np.ascontiguousarray(a, dtype=np.float32)
    b32 = np.ascontiguousarray(b, dtype=np.float32)
    if _BCIR_LIB is None:
        return a32 @ b32.T
    m, k = a32.shape
    n, k2 = b32.shape
    if k != k2:
        raise ValueError("GEMM shape mismatch")
    c = np.empty((m, n), dtype=np.float32)
    _BCIR_LIB.bcir_asm_avx2_mm_select_pool(
        _BCIR_POOL, 0, 1, m, n, k, 1.0,
        a32.ctypes.data, b32.ctypes.data, 0.0, c.ctypes.data,
    )
    return c


def mm_nn(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Computes a @ b in float32 using BCIR Haswell AVX2 assembly GEMM when available."""
    a32 = np.ascontiguousarray(a, dtype=np.float32)
    b32 = np.ascontiguousarray(b, dtype=np.float32)
    if _BCIR_LIB is None:
        return a32 @ b32
    m, k = a32.shape
    k2, n = b32.shape
    if k != k2:
        raise ValueError("GEMM shape mismatch")
    c = np.empty((m, n), dtype=np.float32)
    _BCIR_LIB.bcir_asm_avx2_mm_select_pool(
        _BCIR_POOL, 0, 0, m, n, k, 1.0,
        a32.ctypes.data, b32.ctypes.data, 0.0, c.ctypes.data,
    )
    return c


KV_MAX_LAYERS = 12
KV_ARM_NAMES = [
    "A1_GQA_B0", "A2_GQA_WideHead", "A3_MLA_Absorbed", "A4_MTLA_s2",
    "A5_PyramidMLA", "A6_MPK32_WideGQA", "A7_CoDesign_Hybrid",
]
KV_MIX_GQA, KV_MIX_MLA_ABS, KV_MIX_MTLA_S2, KV_MIX_MPK32, KV_MIX_WEDGE = 0, 1, 2, 3, 4


def arm_layer_mixer(arm: int, l: int) -> int:
    if arm in (0, 1):
        return KV_MIX_GQA
    if arm in (2, 4):
        return KV_MIX_MLA_ABS
    if arm == 3:
        return KV_MIX_MTLA_S2
    if arm == 5:
        return KV_MIX_MPK32 if (l % 2 == 0) else KV_MIX_GQA
    if arm == 6:
        if l % 2 == 1:
            return KV_MIX_MLA_ABS
        return KV_MIX_MPK32 if (l % 4 == 0) else KV_MIX_WEDGE
    return KV_MIX_GQA


class KVCheckpoint:
    """Exact loader for BCIRKV01 binary checkpoints produced by bcir_kv_codesign_engine.c."""

    def __init__(self, path: Path) -> None:
        raw = path.read_bytes()
        if not (raw[:8] == b"BCIRKV01"):
            raise ValueError(f"Bad magic in {path}")
        # struct kv_model_cfg:
        #   int arm, 7*uint32 (vocab,d,layers,heads,kv_heads,hd,ff),
        #   12*uint32 mla_dc, 5*uint32 (mla_dr,mpk_slots,wedge_rank,batch,seq_len),
        #   2*float (rms_eps,rope_base), int use_f16c_opt
        cfg_fmt = "<i7I12I5I2fi"
        cfg_sz = struct.calcsize(cfg_fmt)
        vals = struct.unpack_from(cfg_fmt, raw, 8)
        self.arm = vals[0]
        self.vocab, self.d, self.layers, self.heads, self.kv_heads, self.hd, self.ff = vals[1:8]
        self.mla_dc = list(vals[8:20])
        self.mla_dr, self.mpk_slots, self.wedge_rank, self.batch, self.seq_len = vals[20:25]
        self.rms_eps, self.rope_base = vals[25:27]
        self.use_f16c_opt = vals[27]

        # Account for C struct padding before uint64 n_params (8 + cfg_sz is 8+112=120 -> 8-byte aligned!)
        off = 8 + cfg_sz
        self.n_params, self.step = struct.unpack_from("<QQ", raw, off)
        off += 16
        self.params = np.frombuffer(raw, dtype=np.float32, count=self.n_params, offset=off).copy()
        if (not 0 <= self.arm < len(KV_ARM_NAMES) or not 1 <= self.layers <= KV_MAX_LAYERS
                or self.heads * self.hd != self.d or self.kv_heads == 0 or self.heads % self.kv_heads
                or len(raw) != off + 4 * self.n_params or not np.isfinite(self.params).all()):
            raise ValueError("invalid checkpoint geometry or parameters")
        self._slice_weights()

    def _slice_weights(self) -> None:
        p = self.params
        d, V, ff = self.d, self.vocab, self.ff
        pos = 0
        self.emb = p[pos:pos + V * d].reshape(V, d)
        pos += V * d
        self.layer_w: list[dict[str, Any]] = []
        for l in range(self.layers):
            mix = arm_layer_mixer(self.arm, l)
            w: dict[str, Any] = {"mix": mix}
            w["norm1"] = p[pos:pos + d]; pos += d
            if mix == KV_MIX_GQA:
                kv_dim = self.kv_heads * self.hd
                w["wq"] = p[pos:pos + d * d].reshape(d, d); pos += d * d
                w["wk"] = p[pos:pos + kv_dim * d].reshape(kv_dim, d); pos += kv_dim * d
                w["wv"] = p[pos:pos + kv_dim * d].reshape(kv_dim, d); pos += kv_dim * d
                w["wo"] = p[pos:pos + d * d].reshape(d, d); pos += d * d
            elif mix in (KV_MIX_MLA_ABS, KV_MIX_MTLA_S2):
                dc, dr, H = self.mla_dc[l], self.mla_dr, self.heads
                w["dc"], w["dr"] = dc, dr
                w["wq"] = p[pos:pos + d * d].reshape(d, d); pos += d * d
                w["wq_rope"] = p[pos:pos + H * dr * d].reshape(H * dr, d); pos += H * dr * d
                w["w_dkv"] = p[pos:pos + dc * d].reshape(dc, d); pos += dc * d
                w["kv_norm"] = p[pos:pos + dc]; pos += dc
                w["w_kr"] = p[pos:pos + dr * d].reshape(dr, d); pos += dr * d
                w["w_uk"] = p[pos:pos + d * dc].reshape(d, dc); pos += d * dc
                w["w_uv"] = p[pos:pos + d * dc].reshape(d, dc); pos += d * dc
                w["wo"] = p[pos:pos + d * d].reshape(d, d); pos += d * d
                if mix == KV_MIX_MTLA_S2:
                    w["mtla_w0"] = p[pos:pos + dc]; pos += dc
                    w["mtla_b0"] = float(p[pos]); pos += 1
                    w["mtla_w1"] = p[pos:pos + dc]; pos += dc
                    w["mtla_b1"] = float(p[pos]); pos += 1
            elif mix == KV_MIX_MPK32:
                H, S, hd = self.heads, self.mpk_slots, self.hd
                w["wq"] = p[pos:pos + d * d].reshape(d, d); pos += d * d
                w["wk"] = p[pos:pos + d * d].reshape(d, d); pos += d * d
                w["wv"] = p[pos:pos + d * d].reshape(d, d); pos += d * d
                w["wo"] = p[pos:pos + d * d].reshape(d, d); pos += d * d
                w["mpk_wr"] = p[pos:pos + H * d].reshape(H, d); pos += H * d
                w["mpk_br"] = p[pos:pos + H]; pos += H
                w["mpk_u"] = p[pos:pos + H * S * hd].reshape(H, S, hd); pos += H * S * hd
                w["mpk_qn"] = p[pos:pos + H]; pos += H
                w["mpk_p0"] = p[pos:pos + H]; pos += H
                w["mpk_onorm"] = p[pos:pos + hd]; pos += hd
            elif mix == KV_MIX_WEDGE:
                R = self.wedge_rank
                biv = R * (R - 1) // 2
                w["wedge_wz"] = p[pos:pos + R * d].reshape(R, d); pos += R * d
                w["wedge_wp"] = p[pos:pos + d * biv].reshape(d, biv); pos += d * biv
                w["wedge_wc"] = p[pos:pos + d * R].reshape(d, R); pos += d * R
                w["wedge_wa"] = p[pos:pos + d * d].reshape(d, d); pos += d * d
                w["wedge_wb"] = p[pos:pos + d * d].reshape(d, d); pos += d * d
                w["wo"] = p[pos:pos + d * d].reshape(d, d); pos += d * d
            w["norm2"] = p[pos:pos + d]; pos += d
            w["w_gate"] = p[pos:pos + ff * d].reshape(ff, d); pos += ff * d
            w["w_up"] = p[pos:pos + ff * d].reshape(ff, d); pos += ff * d
            w["w_down"] = p[pos:pos + d * ff].reshape(d, ff); pos += d * ff
            self.layer_w.append(w)
        self.final_n = p[pos:pos + d]; pos += d
        if not (pos == self.n_params):
            raise ValueError(f"Offset mismatch {pos} != {self.n_params}")


def rmsnorm(x: np.ndarray, g: np.ndarray, eps: float) -> np.ndarray:
    x64 = x.astype(np.float64)
    inv = 1.0 / np.sqrt(np.mean(x64 * x64, axis=-1, keepdims=True) + eps)
    return (x64 * inv).astype(np.float32) * g


def rope_apply_np(x: np.ndarray, base: float) -> np.ndarray:
    """x: [T, H, dim]"""
    T, H, dim = x.shape
    half = dim // 2
    pos = np.arange(T, dtype=np.float64)[:, None]
    freqs = base ** (-2.0 * np.arange(half, dtype=np.float64) / dim)[None, :]
    ang = pos * freqs
    c = np.cos(ang).astype(np.float32)[:, None, :]
    s = np.sin(ang).astype(np.float32)[:, None, :]
    x0 = x[..., 0::2]
    x1 = x[..., 1::2]
    out = np.empty_like(x)
    out[..., 0::2] = x0 * c - x1 * s
    out[..., 1::2] = x0 * s + x1 * c
    return out


def fwht_matrix(n: int) -> np.ndarray:
    H = np.array([[1.0]], dtype=np.float32)
    while H.shape[0] < n:
        H = np.block([[H, H], [H, -H]])
    return H / math.sqrt(n)


def quant_dequant_per_chan(x: np.ndarray, bits: int, use_fwht: bool = False,
                           outlier_frac: float = 0.0) -> np.ndarray:
    """x: [T, D] -> quantize per-channel uniform affine + optional FWHT or outlier split."""
    if bits == 32:
        return x
    if bits == 16:
        return x.astype(np.float16).astype(np.float32)
    # Each appended row sees exactly its prefix. This is a numerical
    # simulation with per-append scales, not a packed-cache storage claim.
    T, D = x.shape
    if bits not in (4, 8) or not T or not D or not 0 <= outlier_frac <= 1:
        raise ValueError("invalid quantizer")
    if use_fwht and (D & (D - 1) or outlier_frac):
        raise ValueError("FWHT needs a power-of-two width and no split")
    H = fwht_matrix(D) if use_fwht else None
    work = x if H is None else x @ H
    mn = np.minimum.accumulate(work, axis=0)
    mx = np.maximum.accumulate(work, axis=0)
    qmax = (1 << bits) - 1
    sc = np.maximum((mx - mn) / qmax, 1e-8)
    q = np.clip(np.round((work - mn) / sc), 0, qmax)
    rec = (mn + q * sc).astype(np.float32)
    if outlier_frac:
        count = np.arange(1, T + 1)[:, None]
        v = work.astype(np.float64)
        var = (v * v).cumsum(0) / count - (v.cumsum(0) / count) ** 2
        idx = np.argsort(var, axis=1, kind="stable")[:, -max(1, round(D * outlier_frac)):]
        rows = np.arange(T)[:, None]
        rec[rows, idx] = work[rows, idx].astype(np.float16)
    return rec if H is None else rec @ H



def swiglu(gate: np.ndarray, up: np.ndarray) -> np.ndarray:
    return (gate / (1.0 + np.exp(-gate.astype(np.float64)))).astype(np.float32) * up


def softmax_rows(s: np.ndarray) -> np.ndarray:
    mx = np.max(s, axis=-1, keepdims=True)
    e = np.exp(s - mx)
    return e / np.sum(e, axis=-1, keepdims=True)


def run_seq_with_kv_hook(ckpt: KVCheckpoint, in_ids: np.ndarray,
                         kv_mode: str = "FP32_Exact",
                         budget_policy: str | None = None,
                         budget_frac: float = 1.0,
                         transmla_layers: list[dict[str, np.ndarray]] | None = None,
                         budget_log: list | None = None,
                         collect_stats: list[dict[str, Any]] | None = None) -> np.ndarray:
    """Runs exact sequence forward [T] -> logits [T, V] with optional KV quantization,
    K3a eviction/merging/SVD budget policies, or TransMLA/MHA2MLA converted layers.

    For K3a budget policies (evaluated on the second half of the sequence [T//2..T),
    prefill = [0..T//2) with sink=4 + local window=16 exact, matching real prefill->decode!).
    """
    T = len(in_ids)
    x = ckpt.emb[in_ids].copy()
    L = ckpt.layers
    prefill_len = T // 2
    sink = 4
    win = 16

    # Pre-compute per-layer static budgets for PyramidKV / InversePyramid (8-aligned!)
    layer_keep_fracs = [budget_frac] * L
    if budget_policy in ("PyramidKV", "InversePyramid") and L > 1:
        # Linear schedule with ratio 3:1 (bottom-heavy for PyramidKV, top-heavy for Inverse)
        raw_w = [1.5 - 1.0 * (l / (L - 1)) for l in range(L)]
        if budget_policy == "InversePyramid":
            raw_w = list(reversed(raw_w))
        layer_keep_fracs = [min(1.0, max(0.06, budget_frac * w)) for w in raw_w]

    # For LAVa / RAPID cross-layer dynamic budgets, do a 2-pass or online cascading score!
    # Pass 1 caches layer entropy scores (exact zero-copy LAVa Theorem 1 bound) when needed.
    lava_entropies: list[float] = []
    if budget_policy in ("LAVa_ZeroCopy", "RAPID_Curvature_SVD"):
        # Compute per-layer attention-residual importance entropy on prefill window
        x_probe = x.copy()
        for l in range(L):
            w = ckpt.layer_w[l]
            xn = rmsnorm(x_probe, w["norm1"], ckpt.rms_eps)
            if w["mix"] == KV_MIX_GQA:
                H, HKV, hd = ckpt.heads, ckpt.kv_heads, ckpt.hd
                grp = H // HKV
                q = rope_apply_np(mm_nt(xn, w["wq"]).reshape(T, H, hd), ckpt.rope_base)
                k = rope_apply_np(mm_nt(xn, w["wk"]).reshape(T, HKV, hd), ckpt.rope_base)
                v = mm_nt(xn, w["wv"]).reshape(T, HKV, hd)
                # LAVa Theorem 1: s_{l,h}[i] = max_k ||V_{l,h}[k]||_1 * mean_{j in win} A_{l,h}^j[i]
                sc_list = []
                ctx_h = np.zeros((T, H, hd), dtype=np.float32)
                for h in range(H):
                    g = h // grp
                    S = mm_nt(q[:, h], k[:, g]) / math.sqrt(hd)
                    S = np.where(np.tril(np.ones((T, T), dtype=bool)), S, -1e9)
                    P = softmax_rows(S)
                    ctx_h[:, h] = mm_nn(P, v[:, g])
                    v_bar = float(np.max(np.sum(np.abs(v[:prefill_len, g]), axis=-1)))
                    # Attention from instruction window [prefill_len-win : prefill_len] to prefix
                    a_bar = P[prefill_len - win:prefill_len, :prefill_len].mean(axis=0)
                    sc_list.append(v_bar * a_bar)
                s_all = np.concatenate(sc_list)
                s_norm = s_all / (np.sum(s_all) + 1e-12)
                ent = float(-np.sum(s_norm * np.log(s_norm + 1e-12)))
                lava_entropies.append(max(ent, 1e-4))
                out = mm_nt(ctx_h.reshape(T, ckpt.d), w["wo"])
            elif w["mix"] == KV_MIX_MLA_ABS:
                H, hd, dc, dr = ckpt.heads, ckpt.hd, w["dc"], w["dr"]
                qn = mm_nt(xn, w["wq"]).reshape(T, H, hd)
                qr = rope_apply_np(mm_nt(xn, w["wq_rope"]).reshape(T, H, dr), ckpt.rope_base)
                cn = rmsnorm(mm_nt(xn, w["w_dkv"]), w["kv_norm"], ckpt.rms_eps)
                kr = rope_apply_np(mm_nt(xn, w["w_kr"]).reshape(T, 1, dr), ckpt.rope_base)[:, 0]
                kn = mm_nt(cn, w["w_uk"]).reshape(T, H, hd)
                v = mm_nt(cn, w["w_uv"]).reshape(T, H, hd)
                # Shared-latent head-summed LAVa-MLA score (ZERO 2D jaggedness!)
                s_tok = np.zeros(prefill_len, dtype=np.float64)
                ctx_h = np.zeros((T, H, hd), dtype=np.float32)
                for h in range(H):
                    S = (mm_nt(qn[:, h], kn[:, h]) + mm_nt(qr[:, h], kr)) / math.sqrt(hd + dr)
                    S = np.where(np.tril(np.ones((T, T), dtype=bool)), S, -1e9)
                    P = softmax_rows(S)
                    ctx_h[:, h] = mm_nn(P, v[:, h])
                    v_bar = float(np.max(np.sum(np.abs(v[:prefill_len, h]), axis=-1)))
                    a_bar = P[prefill_len - win:prefill_len, :prefill_len].mean(axis=0)
                    s_tok += v_bar * a_bar
                s_norm = s_tok / (np.sum(s_tok) + 1e-12)
                ent = float(-np.sum(s_norm * np.log(s_norm + 1e-12)))
                lava_entropies.append(max(ent, 1e-4))
                out = mm_nt(ctx_h.reshape(T, ckpt.d), w["wo"])
            else:
                lava_entropies.append(1.0)
                out = np.zeros_like(x_probe)
            h_mid = x_probe + out
            fn = rmsnorm(h_mid, w["norm2"], ckpt.rms_eps)
            x_probe = h_mid + mm_nt(swiglu(mm_nt(fn, w["w_gate"]), mm_nt(fn, w["w_up"])), w["w_down"])

        mean_ent = float(np.mean(lava_entropies))
        layer_keep_fracs = [min(1.0, max(0.06, budget_frac * (e / mean_ent))) for e in lava_entropies]
        # Normalize so exact mean budget == budget_frac
        scale_f = (budget_frac * L) / (sum(layer_keep_fracs) + 1e-12)
        layer_keep_fracs = [min(1.0, f * scale_f) for f in layer_keep_fracs]

    # Actual forward with KV hook
    for l in range(L):
        w = ckpt.layer_w[l]
        xn = rmsnorm(x, w["norm1"], ckpt.rms_eps)

        if transmla_layers is not None and w["mix"] == KV_MIX_GQA:
            # TransMLA / MHA2MLA converted layer!
            tm = transmla_layers[l]
            H, hd = ckpt.heads, ckpt.hd
            if tm["kind"] == "TransMLA":
                q_r = rope_apply_np(mm_nt(xn, tm["wq_r"]).reshape(T, H, tm["dr"]), ckpt.rope_base)
                q_n = mm_nt(xn, tm["wq_n"]).reshape(T, H, tm["dn"])
                k_r = rope_apply_np(mm_nt(xn, tm["wk_r"]).reshape(T, 1, tm["dr"]), ckpt.rope_base)[:, 0]
                c_kv = mm_nt(xn, tm["w_dkv"])  # [T, r_kv]
                k_n = mm_nt(c_kv, tm["w_uk"]).reshape(T, H, tm["dn"])
                v_rec = mm_nt(c_kv, tm["w_uv"]).reshape(T, H, hd)
                ctx_h = np.zeros((T, H, hd), dtype=np.float32)
                for h in range(H):
                    S = (mm_nt(q_r[:, h], k_r) + mm_nt(q_n[:, h], k_n[:, h])) / math.sqrt(hd)
                    S = np.where(np.tril(np.ones((T, T), dtype=bool)), S, -1e9)
                    P = softmax_rows(S)
                    ctx_h[:, h] = mm_nn(P, v_rec[:, h])
            else:
                q_r = rope_apply_np(mm_nt(xn, tm["wq_r"]).reshape(T, H, tm["dr"]), ckpt.rope_base)
                q_n = mm_nt(xn, tm["wq_n"]).reshape(T, H, tm["dn"])
                HKV = ckpt.kv_heads
                grp = H // HKV
                k_r = rope_apply_np(mm_nt(xn, tm["wk_r"]).reshape(T, HKV, tm["dr"]), ckpt.rope_base)
                c_kv = mm_nt(xn, tm["w_dkv"])
                k_n = mm_nt(c_kv, tm["w_uk"]).reshape(T, HKV, tm["dn"])
                v_rec = mm_nt(c_kv, tm["w_uv"]).reshape(T, HKV, hd)
                ctx_h = np.zeros((T, H, hd), dtype=np.float32)
                for h in range(H):
                    g = h // grp
                    S = (mm_nt(q_r[:, h], k_r[:, g]) + mm_nt(q_n[:, h], k_n[:, g])) / math.sqrt(hd)
                    S = np.where(np.tril(np.ones((T, T), dtype=bool)), S, -1e9)
                    P = softmax_rows(S)
                    ctx_h[:, h] = mm_nn(P, v_rec[:, g])
            out = mm_nt(ctx_h.reshape(T, ckpt.d), w["wo"])

        elif w["mix"] == KV_MIX_GQA:
            H, HKV, hd = ckpt.heads, ckpt.kv_heads, ckpt.hd
            grp = H // HKV
            q = rope_apply_np(mm_nt(xn, w["wq"]).reshape(T, H, hd), ckpt.rope_base)
            k = rope_apply_np(mm_nt(xn, w["wk"]).reshape(T, HKV, hd), ckpt.rope_base)
            v = mm_nt(xn, w["wv"]).reshape(T, HKV, hd)

            if collect_stats is not None:
                collect_stats.append({"layer": l, "xn": xn.copy(), "q": q.copy(), "k": k.copy(), "v": v.copy()})

            # Apply Exp 3A KV quantization mode
            k_eff, v_eff = k.copy(), v.copy()
            for g in range(HKV):
                if kv_mode == "F16C_FP16":
                    k_eff[:, g] = quant_dequant_per_chan(k[:, g], 16)
                    v_eff[:, g] = quant_dequant_per_chan(v[:, g], 16)
                elif kv_mode == "Q8_PerChannel_Affine":
                    k_eff[:, g] = quant_dequant_per_chan(k[:, g], 8)
                    v_eff[:, g] = quant_dequant_per_chan(v[:, g], 8)
                elif kv_mode == "Q4_Plain_Affine":
                    k_eff[:, g] = quant_dequant_per_chan(k[:, g], 4, use_fwht=False)
                    v_eff[:, g] = quant_dequant_per_chan(v[:, g], 4, use_fwht=False)
                elif kv_mode == "Q4_FWHT_Affine":
                    k_eff[:, g] = quant_dequant_per_chan(k[:, g], 4, use_fwht=True)
                    v_eff[:, g] = quant_dequant_per_chan(v[:, g], 4, use_fwht=True)
                elif kv_mode == "Q4_OutlierSplit_2pct":
                    k_eff[:, g] = quant_dequant_per_chan(k[:, g], 4, outlier_frac=0.02)
                    v_eff[:, g] = quant_dequant_per_chan(v[:, g], 4, outlier_frac=0.02)
                elif kv_mode == "Sink4_Win64_ColdQ4_FWHT":
                    # Sinks [0..4) exact; recent 64 tokens per query stay exact -> approximate via
                    # exact [0..4) + exact [T-64..T) + Q4_FWHT middle [4..T-64)
                    if T > 68:
                        k_eff[4:T - 64, g] = quant_dequant_per_chan(k[4:T - 64, g], 4, use_fwht=True)
                        v_eff[4:T - 64, g] = quant_dequant_per_chan(v[4:T - 64, g], 4, use_fwht=True)

            # Apply Exp 3B K3a post-hoc budget eviction / SVD / merging on prefix [0..prefill_len)
            ctx_h = np.zeros((T, H, hd), dtype=np.float32)
            causal = np.tril(np.ones((T, T), dtype=bool))
            keep_n = max(sink + win, int(round(prefill_len * layer_keep_fracs[l])))
            keep_n = min(prefill_len, ((keep_n + 7) // 8) * 8)  # 8-aligned!

            if budget_log is not None and budget_policy and budget_policy != "RAPID_Curvature_SVD":
                budget_log.append({"layer": l, "prefix": prefill_len, "retained_per_head": keep_n})
            if budget_policy == "RAPID_Curvature_SVD":
                # Curvature-weighted joint [K|V] low-rank SVD + Q8 latent on prefix [0..prefill_len)
                X_kv = np.concatenate([k_eff[:prefill_len].reshape(prefill_len, -1),
                                       v_eff[:prefill_len].reshape(prefill_len, -1)], axis=-1)  # [P, 2*HKV*hd]
                D_kv = X_kv.shape[1]
                # Target rank matching budget_frac (2x factor for Q8 vs FP16/FP32)
                r = max(8, min(D_kv, prefill_len, int(round(D_kv * layer_keep_fracs[l]))))
                if budget_log is not None:
                    budget_log.append({"layer": l, "rank": r, "width": D_kv})
                # Weight rows by output-norm importance (fast curvature proxy)
                row_w = np.sqrt(np.sum(v_eff[:prefill_len].reshape(prefill_len, -1) ** 2, axis=-1) + 1e-6)
                row_w = (row_w / np.mean(row_w))[:, None]
                U, svals, Vt = np.linalg.svd(X_kv * row_w, full_matrices=False)
                C = U[:, :r] * np.sqrt(svals[:r])[None, :]
                P_proj = np.sqrt(svals[:r])[:, None] * Vt[:r, :]
                C_q = quant_dequant_per_chan(C.astype(np.float32), 8)
                X_rec = (C_q @ P_proj) / row_w
                half_d = HKV * hd
                k_eff[:prefill_len] = X_rec[:, :half_d].reshape(prefill_len, HKV, hd)
                v_eff[:prefill_len] = X_rec[:, half_d:].reshape(prefill_len, HKV, hd)

            k_base, v_base = k_eff, v_eff
            for h in range(H):
                if budget_policy == "ConflictCut_Exact50":
                    k_eff, v_eff = k_base.copy(), v_base.copy()
                g = h // grp
                S = mm_nt(q[:, h], k_eff[:, g]) / math.sqrt(hd)
                mask = causal.copy()
                logit_bias = np.zeros((T, T), dtype=np.float32)

                if budget_policy in ("Uniform", "PyramidKV", "InversePyramid", "LAVa_ZeroCopy",
                                     "GVote_DetBitmask", "ConflictCut_Exact50") and keep_n < prefill_len:
                    P_full = softmax_rows(np.where(causal, S, -1e9))
                    mid_len = prefill_len - sink - win
                    mid_keep = max(0, keep_n - sink - win)
                    if mid_len > 0 and mid_keep < mid_len:
                        if budget_policy == "GVote_DetBitmask":
                            # Deterministic sigma-points around prefill hidden mean/std
                            mu = xn[:prefill_len].mean(axis=0)
                            sd = xn[:prefill_len].std(axis=0) + 1e-6
                            # 8 deterministic orthogonal Rademacher/sigma probes
                            rng_g = np.random.default_rng(20261225 + l * 31 + h)
                            probes = mu[None, :] + rng_g.choice([-1.0, 1.0], size=(8, ckpt.d)).astype(np.float32) * sd[None, :]
                            q_syn = (probes @ w["wq"].T).reshape(8, H, hd)[:, h]
                            s_syn = (q_syn @ k_eff[sink:prefill_len - win, g].T) / math.sqrt(hd)
                            # Top-k per probe -> boolean union clamped to mid_keep!
                            k_per = max(1, mid_keep // 3)
                            votes = np.zeros(mid_len, dtype=np.int32)
                            for si in range(8):
                                top_i = np.argpartition(s_syn[si], -k_per)[-k_per:]
                                votes[top_i] += 1
                            # Tie-break by actual window attention score
                            w_attn = P_full[prefill_len - win:prefill_len, sink:prefill_len - win].mean(axis=0)
                            scores_mid = votes.astype(np.float64) + 0.1 * (w_attn / (w_attn.max() + 1e-9))
                            keep_mid = set(np.argsort(scores_mid)[len(scores_mid) - mid_keep:].tolist())
                        elif budget_policy == "ConflictCut_Exact50":
                            # 2612.33628: keep 50% exact tokens by attention*||v||, merge rest into runs!
                            v_norm = np.linalg.norm(v_eff[sink:prefill_len - win, g], axis=-1)
                            w_attn = P_full[prefill_len - win:prefill_len, sink:prefill_len - win].mean(axis=0)
                            imp = w_attn * v_norm
                            n_exact = max(1, mid_keep // 2)
                            n_runs = max(1, mid_keep - n_exact)
                            exact_idx = set(np.argsort(imp)[-n_exact:].tolist())
                            rem_idx = [i for i in range(mid_len) if i not in exact_idx]
                            # Partition remaining indices into n_runs contiguous conflict-cut segments
                            k_loc = k_eff[sink:prefill_len - win, g].copy()
                            v_loc = v_eff[sink:prefill_len - win, g].copy()
                            keep_mid = set(exact_idx)
                            if rem_idx:
                                # Pairwise adjacent K*V conflict score to place cuts!
                                cuts = []
                                if len(rem_idx) > n_runs:
                                    adj = []
                                    for ri in range(len(rem_idx) - 1):
                                        ia, ib = rem_idx[ri], rem_idx[ri + 1]
                                        dk2 = float(np.sum((k_loc[ia] - k_loc[ib]) ** 2))
                                        dv2 = float(np.sum((v_loc[ia] - v_loc[ib]) ** 2))
                                        adj.append((dk2 * dv2, ri + 1))
                                    adj.sort(reverse=True)
                                    cuts = sorted(idx for _, idx in adj[:n_runs - 1])
                                bounds = [0] + cuts + [len(rem_idx)]
                                for bi in range(len(bounds) - 1):
                                    seg = [rem_idx[r] for r in range(bounds[bi], bounds[bi + 1])]
                                    if not seg:
                                        continue
                                    rep = seg[-1]  # last position inherits merged K,V + log|S| bias
                                    wts = imp[seg] + 1e-8
                                    wts = wts / np.sum(wts)
                                    k_eff[sink + rep, g] = np.sum(k_loc[seg] * wts[:, None], axis=0)
                                    v_eff[sink + rep, g] = np.sum(v_loc[seg] * wts[:, None], axis=0)
                                    keep_mid.add(rep)
                                    logit_bias[prefill_len:, sink + rep] = math.log(len(seg))
                            # Recompute scores with merged keys
                            S = mm_nt(q[:, h], k_eff[:, g]) / math.sqrt(hd)
                        else:
                            # Uniform, PyramidKV, InversePyramid, LAVa_ZeroCopy
                            a_bar = P_full[prefill_len - win:prefill_len, sink:prefill_len - win].mean(axis=0)
                            if budget_policy == "LAVa_ZeroCopy":
                                v_bar = np.sum(np.abs(v_eff[sink:prefill_len - win, g]), axis=-1)
                                scores_mid = a_bar * (0.5 * v_bar + 0.5 * float(np.max(v_bar)))
                            else:
                                scores_mid = a_bar
                            keep_mid = set(np.argsort(scores_mid)[len(scores_mid) - mid_keep:].tolist())

                        # Mask evicted prefix tokens for all decode queries [prefill_len..T)
                        evict = np.ones(mid_len, dtype=bool)
                        for idx in keep_mid:
                            evict[idx] = False
                        evict_pos = np.where(evict)[0] + sink
                        mask[prefill_len:, evict_pos] = False

                S_eff = np.where(mask, S + logit_bias, -1e9)
                P = softmax_rows(S_eff)
                ctx_h[:, h] = mm_nn(P, v_eff[:, g])
                if budget_policy in ("ConflictCut_Exact50", "RAPID_Curvature_SVD"):
                    # The cache is compressed only after prefill. Earlier hidden
                    # states must not change, even in later layers.
                    p = prefill_len
                    scores = mm_nt(q[:p, h], k[:p, g]) / math.sqrt(hd)
                    probs = softmax_rows(np.where(causal[:p, :p], scores, -1e9))
                    ctx_h[:p, h] = mm_nn(probs, v[:p, g])
            out = mm_nt(ctx_h.reshape(T, ckpt.d), w["wo"])

        elif w["mix"] in (KV_MIX_MLA_ABS, KV_MIX_MTLA_S2):
            H, hd, dc, dr = ckpt.heads, ckpt.hd, w["dc"], w["dr"]
            is_mtla = (w["mix"] == KV_MIX_MTLA_S2)
            qn = mm_nt(xn, w["wq"]).reshape(T, H, hd)
            qr = rope_apply_np(mm_nt(xn, w["wq_rope"]).reshape(T, H, dr), ckpt.rope_base)
            cn = rmsnorm(mm_nt(xn, w["w_dkv"]), w["kv_norm"], ckpt.rms_eps)
            kr = rope_apply_np(mm_nt(xn, w["w_kr"]).reshape(T, 1, dr), ckpt.rope_base)[:, 0]

            c_src = cn.copy()
            if is_mtla:
                c_hat = np.zeros_like(cn)
                for t in range(T):
                    if t % 2 == 0:
                        al = 1.0 / (1.0 + math.exp(-float(np.dot(cn[t], w["mtla_w0"]) + w["mtla_b0"])))
                        c_hat[t] = al * cn[t]
                    else:
                        al = 1.0 / (1.0 + math.exp(-float(np.dot(cn[t], w["mtla_w1"]) + w["mtla_b1"])))
                        c_hat[t] = c_hat[t - 1] + al * cn[t]
                c_src = c_hat

            # Exp 3A KV quantization directly on the shared latent c_src (keeping kr FP16!)
            if kv_mode == "F16C_FP16":
                c_src = quant_dequant_per_chan(c_src, 16)
                kr = quant_dequant_per_chan(kr, 16)
            elif kv_mode == "Q8_PerChannel_Affine":
                c_src = quant_dequant_per_chan(c_src, 8)
                kr = quant_dequant_per_chan(kr, 16)
            elif kv_mode == "Q4_Plain_Affine":
                c_src = quant_dequant_per_chan(c_src, 4, use_fwht=False)
                kr = quant_dequant_per_chan(kr, 16)
            elif kv_mode == "Q4_FWHT_Affine":
                c_src = quant_dequant_per_chan(c_src, 4, use_fwht=True)
                kr = quant_dequant_per_chan(kr, 16)
            elif kv_mode == "Q4_OutlierSplit_2pct":
                c_src = quant_dequant_per_chan(c_src, 4, outlier_frac=0.02)
                kr = quant_dequant_per_chan(kr, 16)
            elif kv_mode == "Sink4_Win64_ColdQ4_FWHT" and T > 68:
                c_src[4:T - 64] = quant_dequant_per_chan(c_src[4:T - 64], 4, use_fwht=True)
                kr[4:T - 64] = quant_dequant_per_chan(kr[4:T - 64], 16)

            kn = mm_nt(c_src, w["w_uk"]).reshape(T, H, hd)
            v = mm_nt(c_src, w["w_uv"]).reshape(T, H, hd)

            causal = np.tril(np.ones((T, T), dtype=bool))
            if is_mtla:
                for i in range(T):
                    for j in range(i):
                        if j % 2 == 0:
                            causal[i, j] = False

            # Shared-latent MLA K3a eviction (head-summed! ZERO 2D jaggedness!)
            keep_n = max(sink + win, int(round(prefill_len * layer_keep_fracs[l])))
            keep_n = min(prefill_len, ((keep_n + 7) // 8) * 8)
            if budget_log is not None and budget_policy:
                budget_log.append({"layer": l, "prefix": prefill_len, "retained_shared": keep_n})
            shared_mask = causal.copy()
            if budget_policy in ("Uniform", "PyramidKV", "InversePyramid", "LAVa_ZeroCopy",
                                 "GVote_DetBitmask") and keep_n < prefill_len:
                mid_len = prefill_len - sink - win
                mid_keep = max(0, keep_n - sink - win)
                if mid_len > 0 and mid_keep < mid_len:
                    s_tok = np.zeros(mid_len, dtype=np.float64)
                    for h in range(H):
                        S0 = (mm_nt(qn[:, h], kn[:, h]) + mm_nt(qr[:, h], kr)) / math.sqrt(hd + dr)
                        P0 = softmax_rows(np.where(causal, S0, -1e9))
                        a_bar = P0[prefill_len - win:prefill_len, sink:prefill_len - win].mean(axis=0)
                        if budget_policy == "LAVa_ZeroCopy":
                            v_bar = float(np.max(np.sum(np.abs(v[:prefill_len, h]), axis=-1)))
                            s_tok += v_bar * a_bar
                        else:
                            s_tok += a_bar
                    keep_mid = set(np.argsort(s_tok)[len(s_tok) - mid_keep:].tolist())
                    evict = np.ones(mid_len, dtype=bool)
                    for idx in keep_mid:
                        evict[idx] = False
                    shared_mask[prefill_len:, np.where(evict)[0] + sink] = False

            ctx_h = np.zeros((T, H, hd), dtype=np.float32)
            for h in range(H):
                S = (mm_nt(qn[:, h], kn[:, h]) + mm_nt(qr[:, h], kr)) / math.sqrt(hd + dr)
                P = softmax_rows(np.where(shared_mask, S, -1e9))
                ctx_h[:, h] = mm_nn(P, v[:, h])
            out = mm_nt(ctx_h.reshape(T, ckpt.d), w["wo"])

        else:
            raise NotImplementedError("Post-hoc KV hook targets GQA/MLA/MTLA checkpoints")

        h_mid = x + out
        fn = rmsnorm(h_mid, w["norm2"], ckpt.rms_eps)
        x = h_mid + mm_nt(swiglu(mm_nt(fn, w["w_gate"]), mm_nt(fn, w["w_up"])), w["w_down"])

    xn_f = rmsnorm(x, ckpt.final_n, ckpt.rms_eps)
    return mm_nt(xn_f, ckpt.emb)


def eval_bpb_windows(ckpt: KVCheckpoint, toks: np.ndarray, tok_blens: np.ndarray,
                     T: int, n_windows: int, eval_start: int = 0, **hook_kw) -> dict[str, float]:
    if (T <= 0 or n_windows <= 0 or len(toks) <= T or not 0 <= eval_start < T or
            len(tok_blens) != ckpt.vocab or np.any(toks >= ckpt.vocab) or np.any(toks < 0)):
        raise ValueError("invalid BPB inputs")
    max_w = (len(toks) - 1) // T
    nw = min(n_windows, max_w)
    stride = (len(toks) - T - 1) // max(1, nw - 1) if max_w > nw > 1 else T
    sum_nll = 0.0
    sum_tok = 0
    sum_bytes = 0
    for wi in range(nw):
        off = wi * stride
        in_w = toks[off:off + T]
        tg_w = toks[off + 1:off + T + 1]
        lg = run_seq_with_kv_hook(ckpt, in_w, **hook_kw)
        lg_s = lg[eval_start:].astype(np.float64)
        tg_s = tg_w[eval_start:]
        mx = np.max(lg_s, axis=-1, keepdims=True)
        lse = mx[:, 0] + np.log(np.sum(np.exp(lg_s - mx), axis=-1))
        nll = lse - lg_s[np.arange(len(tg_s)), tg_s]
        sum_nll += float(np.sum(nll))
        sum_tok += len(tg_s)
        sum_bytes += int(np.sum(tok_blens[tg_s]))
    if not sum_bytes or not math.isfinite(sum_nll):
        raise ValueError("invalid BPB coverage")
    bpb = (sum_nll / math.log(2.0)) / sum_bytes
    ce = sum_nll / max(1, sum_tok)
    return {"bpb": bpb, "ce": ce, "scored_tokens": sum_tok, "scored_utf8_bytes": sum_bytes}


def eval_recall_file(ckpt: KVCheckpoint, rcl_path: Path, max_ex: int = 32, **hook_kw) -> float:
    raw = rcl_path.read_bytes()
    vocab, n, T = struct.unpack_from("<III", raw, 12)
    N = n * T
    if (raw[:12] != b"BCIRRCL1\x01\0\0\0" or vocab != ckpt.vocab or not n or not T
            or max_ex <= 0 or len(raw) != 64 + N * 5 + n * 4):
        raise ValueError("bad recall header")
    in_arr = np.frombuffer(raw, dtype=np.uint16, count=N, offset=64).reshape(n, T)
    tg_arr = np.frombuffer(raw, dtype=np.uint16, count=N, offset=64 + 2 * N).reshape(n, T)
    ok = 0
    sc = 0
    for i in range(min(n, max_ex)):
        lg = run_seq_with_kv_hook(ckpt, in_arr[i], **hook_kw)
        mask = tg_arr[i] != 0xFFFF
        if not np.any(mask) or np.any(tg_arr[i][mask] >= vocab) or not np.isfinite(lg).all():
            raise ValueError("invalid recall example")
        if np.any(mask):
            preds = np.argmax(lg[mask], axis=-1)
            ok += int(np.sum(preds == tg_arr[i][mask]))
            sc += int(np.sum(mask))
    return 100.0 * ok / max(1, sc)


def convert_gqa_to_mla(ckpt: KVCheckpoint, cal_toks: np.ndarray, T: int, n_cal: int,
                       method: str, kv_keep_frac: float) -> list[dict[str, Any]]:
    """Training-free GQA -> MLA conversion:
      - MHA2MLA: S_2-norm per-head partial RoPE (d_r = hd/4) + unweighted [W_k_nope; W_v] Joint SVD.
      - TransMLA: RoRoPE cross-head orthogonal eigendecomposition concentrating rotary energy into
                  1 shared RoPE head (d_r = hd/2 or hd) + BKV-PCA activation-balanced joint PCA!
    """
    H, HKV, hd, d = ckpt.heads, ckpt.kv_heads, ckpt.hd, ckpt.d
    grp = H // HKV
    # Collect real calibration activations X_l per layer
    layer_X: list[list[np.ndarray]] = [[] for _ in range(ckpt.layers)]
    layer_Q: list[list[np.ndarray]] = [[] for _ in range(ckpt.layers)]
    layer_K: list[list[np.ndarray]] = [[] for _ in range(ckpt.layers)]
    for wi in range(n_cal):
        stats: list[dict[str, Any]] = []
        run_seq_with_kv_hook(ckpt, cal_toks[wi * T:(wi + 1) * T], collect_stats=stats)
        for st in stats:
            l = st["layer"]
            layer_X[l].append(st["xn"])
            layer_Q[l].append(st["q"])
            layer_K[l].append(st["k"])

    converted: list[dict[str, Any]] = []
    full_kv_dims = 2 * HKV * hd  # e.g. 2 * 2 * 64 = 256
    target_dims = max(16, int(round(full_kv_dims * kv_keep_frac)))

    for l in range(ckpt.layers):
        w = ckpt.layer_w[l]
        X = np.concatenate(layer_X[l], axis=0).astype(np.float64)  # [M, d]
        Q = np.concatenate(layer_Q[l], axis=0).astype(np.float64)  # [M, H, hd]
        K = np.concatenate(layer_K[l], axis=0).astype(np.float64)  # [M, HKV, hd]
        Wq = w["wq"].reshape(H, hd, d).astype(np.float64)
        Wk = w["wk"].reshape(HKV, hd, d).astype(np.float64)
        Wv = w["wv"].reshape(HKV, hd, d).astype(np.float64)

        if method == "MHA2MLA":
            # S_2-norm selects top r = hd//8 frequency pairs (dr = hd//4) per KV group
            dr = max(8, hd // 4)
            dn = hd - dr
            r_pairs = dr // 2
            # Score each frequency pair k in 0..hd/2-1 by mean ||q_pair|| * ||k_pair||
            q_scores = np.zeros((HKV, hd // 2), dtype=np.float64)
            for g in range(HKV):
                for fp in range(hd // 2):
                    kn = np.linalg.norm(K[:, g, 2 * fp:2 * fp + 2], axis=-1)
                    qn = np.mean([np.linalg.norm(Q[:, g * grp + gi, 2 * fp:2 * fp + 2], axis=-1) for gi in range(grp)], axis=0)
                    q_scores[g, fp] = float(np.mean(qn * kn))
            # Use common top-r pairs averaged across KV groups (clean SIMD alignment)
            sel_pairs = sorted(np.argsort(q_scores.mean(axis=0))[-r_pairs:].tolist())
            rope_idx = [idx for fp in sel_pairs for idx in (2 * fp, 2 * fp + 1)]
            nope_idx = [i for i in range(hd) if i not in set(rope_idx)]

            Wq_r = Wq[:, rope_idx, :].reshape(H * dr, d)
            Wq_n = Wq[:, nope_idx, :].reshape(H * dn, d)
            Wk_r = Wk[:, rope_idx, :].reshape(HKV * dr, d)
            Wk_n = Wk[:, nope_idx, :].reshape(HKV * dn, d)
            Wv_flat = Wv.reshape(HKV * hd, d)
            # Joint unweighted weight SVD on [Wk_n; Wv_flat] -> rank r_kv = target_dims - HKV*dr
            r_kv = max(8, target_dims - HKV * dr)
            W_joint = np.concatenate([Wk_n, Wv_flat], axis=0)  # [HKV*(dn+hd), d]
            U, sv, Vt = np.linalg.svd(W_joint, full_matrices=False)
            r_kv = min(r_kv, len(sv))
            W_dkv = (np.sqrt(sv[:r_kv])[:, None] * Vt[:r_kv, :])  # [r_kv, d]
            W_ukv = U[:, :r_kv] * np.sqrt(sv[:r_kv])[None, :]      # [HKV*(dn+hd), r_kv]
            W_uk = W_ukv[:HKV * dn, :]
            W_uv = W_ukv[HKV * dn:, :]
            converted.append({
                "kind": "MHA2MLA", "dr": dr, "dn": dn, "r_kv": r_kv,
                "cached_dims": HKV * dr + r_kv,
                "wq_r": Wq_r.astype(np.float32), "wq_n": Wq_n.astype(np.float32),
                "wk_r": Wk_r.astype(np.float32), "w_dkv": W_dkv.astype(np.float32),
                "w_uk": W_uk.astype(np.float32), "w_uv": W_uv.astype(np.float32),
            })
        else:
            # TransMLA: Exact RoRoPE orthogonal invariance across KV heads per frequency!
            # Concentrates rotary energy into 1 single shared RoPE head (dr = hd),
            # leaving (HKV - 1) full heads + all V heads for BKV-PCA joint activation PCA!
            dr = hd
            # Pre-RoPE keys for orthogonal mixing
            K_pre = (X @ Wk.reshape(HKV * hd, d).T).reshape(-1, HKV, hd)
            Wk_rot = np.zeros_like(Wk)  # [HKV, hd, d]
            Wq_rot = np.zeros((H, HKV, hd, d), dtype=np.float64)
            # Expand each query head h (belonging to group g) to dot against orthogonalized KV heads
            for fp in range(hd // 2):
                # Real & imag slices across HKV heads: [M, HKV]
                Kx = K_pre[:, :, 2 * fp]
                Ky = K_pre[:, :, 2 * fp + 1]
                cov = (Kx.T @ Kx) + (Ky.T @ Ky)  # [HKV, HKV] symmetric PSD
                evals, evecs = np.linalg.eigh(cov)
                # Descending eigenvalues: column 0 is dominant shared RoPE head!
                U = evecs[:, ::-1]  # [HKV, HKV], orthogonal U^T U = I
                # Transform Wk[:, 2*fp, :] and Wk[:, 2*fp+1, :] by U^T
                Wk_rot[:, 2 * fp, :]     = U.T @ Wk[:, 2 * fp, :]
                Wk_rot[:, 2 * fp + 1, :] = U.T @ Wk[:, 2 * fp + 1, :]
                # Matching query transformation: for head h in group g, q_h interacts with e_g^T U
                for h in range(H):
                    g = h // grp
                    for j in range(HKV):
                        Wq_rot[h, j, 2 * fp, :]     = U[g, j] * Wq[h, 2 * fp, :]
                        Wq_rot[h, j, 2 * fp + 1, :] = U[g, j] * Wq[h, 2 * fp + 1, :]

            # Head 0 stays RoPE (1 shared head = dr dims!); heads 1..HKV-1 become NoPE!
            Wk_r = Wk_rot[0]  # [hd, d]
            Wq_r = Wq_rot[:, 0, :, :].reshape(H * dr, d)
            dn = max(1, (HKV - 1) * hd)
            if HKV > 1:
                Wk_n_src = Wk_rot[1:].reshape((HKV - 1) * hd, d)
                Wq_n = Wq_rot[:, 1:, :, :].reshape(H * dn, d)
                # Expand Wk_n per query head: each query head h sees Wk_rot[1:] directly!
                # Wait: Wq_rot[h, 1:] already absorbed U[g, 1:], so all query heads share the same K_n = X @ Wk_n_src^T!
            else:
                Wk_n_src = np.zeros((1, d), dtype=np.float64)
                Wq_n = np.zeros((H, d), dtype=np.float64)

            # BKV-PCA (TransMLA Eq. 20): balance NoPE-K and V activation norms before activation PCA!
            K_nope_act = X @ Wk_n_src.T  # [M, dn]
            V_act = X @ Wv.reshape(HKV * hd, d).T  # [M, HKV*hd]
            norm_k = float(np.mean(np.linalg.norm(K_nope_act, axis=-1))) + 1e-8
            norm_v = float(np.mean(np.linalg.norm(V_act, axis=-1))) + 1e-8
            alpha = norm_k / norm_v if HKV > 1 else 1.0
            Wk_n_bal = Wk_n_src / alpha
            # Joint calibrated activations [K_nope_bal ; V]
            Z = np.concatenate([K_nope_act / alpha, V_act], axis=-1)  # [M, dn + HKV*hd]
            # Activation PCA via covariance eigendecomposition
            Zc = Z - Z.mean(axis=0, keepdims=True)
            cov_z = (Zc.T @ Zc) / max(1, len(Zc))
            ev_z, V_z = np.linalg.eigh(cov_z)
            order = np.argsort(ev_z)[::-1]
            r_kv = max(8, min(len(order), target_dims - dr))
            R_kv = V_z[:, order[:r_kv]]  # [dn + HKV*hd, r_kv], orthonormal columns

            W_kv_bal = np.concatenate([Wk_n_bal, Wv.reshape(HKV * hd, d)], axis=0)
            W_dkv = R_kv.T @ W_kv_bal  # [r_kv, d]
            # Up-projections per query head h:
            # K_n is shared across heads (since U[g,1:] is already in Wq_n!), so W_uk_h = alpha * R_kv[:dn]
            R_k = alpha * R_kv[:dn, :]  # [dn, r_kv]
            R_v = R_kv[dn:, :].reshape(HKV, hd, r_kv)
            W_uk = np.tile(R_k[None, :, :], (H, 1, 1)).reshape(H * dn, r_kv)
            W_uv = np.zeros((H, hd, r_kv), dtype=np.float64)
            for h in range(H):
                W_uv[h] = R_v[h // grp]
            W_uv = W_uv.reshape(H * hd, r_kv)
            converted.append({
                "kind": "TransMLA", "dr": dr, "dn": dn, "r_kv": r_kv,
                "cached_dims": dr + r_kv,
                "wq_r": Wq_r.astype(np.float32), "wq_n": Wq_n.astype(np.float32),
                "wk_r": Wk_r.astype(np.float32), "w_dkv": W_dkv.astype(np.float32),
                "w_uk": W_uk.astype(np.float32), "w_uv": W_uv.astype(np.float32),
            })
    return converted


def build_600m_1b_envelope(stage0: dict[str, Any]) -> dict[str, Any]:
    """Exp 3D: Hardware-grounded 600M & 1B Haswell-EP 7.8 GiB RAM envelope model.
    Strictly separates working-set footprint from per-token traffic (PR #837 rule!)."""
    he = stage0["host_envelope"]
    dram_2t_gbs = next(r["rd_avx2_2t_gbs"] for r in he["streaming_tiers"] if r["kib"] == 131072)
    l3_2t_gbs = next(r["rd_avx2_2t_gbs"] for r in he["streaming_tiers"] if r["kib"] == 16384)
    k5_rows = {(r["T"], r["kernel"]): r for r in stage0["k5_decode_600m_layer"]["rows"]}

    RAM_TOTAL_MIB = 7958.9  # 8,345,567,232 B / 1024^2
    OS_HEADROOM_MIB = 768.0
    USABLE_RAM_MIB = RAM_TOTAL_MIB - OS_HEADROOM_MIB
    L3_MIB = 45.0

    # Two model sizes:
    #   600M: 24 layers, d=1536, H=24, H_kv=6, d_h=64, d_c=256, d_r=32; F16C weights ~1,144 MiB / Q8 ~602 MiB
    #   1.0B: 32 layers, d=2048, H=32, H_kv=8, d_h=64, d_c=256, d_r=32; F16C weights ~1,907 MiB / Q8 ~1,004 MiB
    # Note: 3:1 Hybrid (18 MPK/Wedge + 6 Absorbed MLA at 600M; 24 + 8 at 1B) has only 25% attention layers!
    recipes = [
        # (name, k5_kernel, kv_layers_600m, kv_layers_1b, fixed_state_mib_600m, fixed_state_mib_1b, kv_b_per_tok_per_layer)
        ("GQA_TokenMajor_FP32",           "GQA_TokenMajor_AVX2_FP32",         24, 32, 0.0,  0.0,  3072),
        ("GQA_HeadMajor_F16C",            "GQA_HeadMajor_F16C_FP16",          24, 32, 0.0,  0.0,  1536),
        ("GQA_HeadMajor_Q8_Affine",       "GQA_HeadMajor_Q8_AffineFold",      24, 32, 0.0,  0.0,   768),
        ("MLA_Absorbed_L1Pin_F16C",       "MLA_Absorbed_L1Pinned_F16C",       24, 32, 0.0,  0.0,   576),
        ("MLA_Absorbed_L1Pin_Q8",         "MLA_Absorbed_L1Pinned_Q8_Affine",  24, 32, 0.0,  0.0,   320),
        ("MTLA_s2_Absorbed_L1Pin_Q8",     "MTLA_s2_Absorbed_L1Pinned_Q8",     24, 32, 0.0,  0.0,   160),
        ("MTLA_s4_Absorbed_L1Pin_Q8",     "MTLA_s4_Absorbed_L1Pinned_Q8",     24, 32, 0.0,  0.0,    80),
        ("CoDesign_3to1_MPKWedge_AbsMLA_Q8",   "MLA_Absorbed_L1Pinned_Q8_Affine",  6,  8, 11.4, 15.2, 320),
        ("CoDesign_3to1_MPKWedge_MTLA2_Q8",    "MTLA_s2_Absorbed_L1Pinned_Q8",     6,  8, 11.4, 15.2, 160),
        ("CoDesign_Tiered_Popcnt64_ColdQ8",    "Tiered_L2SinkWin_L3Popcnt_ColdQ8", 6,  8, 11.4, 15.2, 328),
    ]

    out_models = {}
    for mlabel, w_mib, n_layers_scale, use_1b in [
        ("600M_Q8weights", 602.0, 1.0, False),
        ("1B_Q8weights",  1004.0, 1.3333, True),
    ]:
        # Weight streaming time per token at measured 2T DRAM bandwidth (21.9 GB/s)
        # (strictly DRAM-resident because 602-1004 MiB >> 45 MiB L3!)
        w_ms = (w_mib * 1024.0 * 1024.0) / (dram_2t_gbs * 1e9) * 1000.0
        static_scratch_mib = 12.0 if not use_1b else 18.0
        kv_budget_mib = USABLE_RAM_MIB - w_mib - static_scratch_mib
        rows = []
        for rname, kern, nl6, nl1, f6, f1, bpt in recipes:
            nl = nl1 if use_1b else nl6
            fstate = f1 if use_1b else f6
            tot_bpt = nl * bpt
            t_max = int(((kv_budget_mib - fstate) * 1024.0 * 1024.0) // max(1, tot_bpt))
            rec_entry: dict[str, Any] = {
                "recipe": rname,
                "kv_layers": nl,
                "bytes_per_tok_total": tot_bpt,
                "fixed_recurrent_mib": fstate,
                "t_max_in_7p8gib": t_max,
                "contexts": {},
            }
            for T in (512, 4096, 16384, 65536):
                kv_mib = (tot_bpt * T) / (1024.0 * 1024.0) + fstate
                tot_mib = w_mib + static_scratch_mib + kv_mib
                fits_ram = tot_mib <= USABLE_RAM_MIB
                kv_fits_l3 = kv_mib <= L3_MIB
                # Exact measured Stage 0 K5 layer latency * active KV layers (+ ~1.2 ms for fixed MPK/Wedge layers)
                row = k5_rows[(T, kern)]
                us_per_l = row.get("us_per_layer", row.get("us_per_layer_2t")) * (1.3333 if use_1b else 1.0)
                rec_ms = 0.08 * ((32 if use_1b else 24) - nl)
                kv_ms = (us_per_l * nl) / 1000.0 + rec_ms
                tot_ms = w_ms + kv_ms
                rec_entry["contexts"][str(T)] = {
                    "kv_footprint_mib": round(kv_mib, 2),
                    "total_footprint_mib": round(tot_mib, 2),
                    "kv_fits_45mib_l3": kv_fits_l3,
                    "fits_7p8gib_ram": fits_ram,
                    "weight_stream_ms": round(w_ms, 2),
                    "kv_decode_ms": round(kv_ms, 2),
                    "total_ms_per_tok": round(tot_ms, 2),
                    "est_decode_tok_s": round(1000.0 / tot_ms, 2) if fits_ram else 0.0,
                }
            rows.append(rec_entry)
        out_models[mlabel] = {
            "weights_mib": w_mib,
            "static_scratch_mib": static_scratch_mib,
            "usable_ram_mib": round(USABLE_RAM_MIB, 1),
            "measured_dram_2t_gbs": dram_2t_gbs,
            "measured_l3_2t_gbs": l3_2t_gbs,
            "recipes": rows,
        }
    return out_models


def main() -> None:
    # Load frozen corpus & token byte lengths
    dev_toks = np.frombuffer((DATA_DIR / "corpus" / "dev.bin").read_bytes(), dtype=np.uint16)
    tr_toks = np.frombuffer((DATA_DIR / "corpus" / "train.bin").read_bytes(), dtype=np.uint16)
    tok_blens = np.frombuffer((DATA_DIR / "corpus" / "tok_byte_lens.u8").read_bytes(), dtype=np.uint8)
    stage0 = json.loads((RES_DIR / "stage0_haswell_ham_k5_mpk.json").read_text())

    out: dict[str, Any] = {
        "protocol": "causal_append_scales_v2_static_final_window",
        "c11_vs_python_ckpt_parity": {},
        "exp3a_kv_precision": {},
        "exp3b_k3a_budgets": {},
        "exp3c_transmla_vs_mha2mla": {},
    }

    # 1. Verify checkpoint parity (<1e-4 vs C11 engine) & run Exp 3A on L1 A1_GQA_B0 and A3_MLA_Absorbed + R0!
    l1_gqa_p = CKPT_DIR / "l1_A1_GQA_B0_s101.kvckpt"
    l1_mla_p = CKPT_DIR / "l1_A3_MLA_Absorbed_s101.kvckpt"
    r0_gqa_p = CKPT_DIR / "r0_A1_GQA_B0_s101.kvckpt"
    r0_mla_p = CKPT_DIR / "r0_A3_MLA_Absorbed_s101.kvckpt"

    prec_modes = [
        "FP32_Exact", "F16C_FP16", "Q8_PerChannel_Affine",
        "Q4_Plain_Affine", "Q4_FWHT_Affine", "Q4_OutlierSplit_2pct",
        "Sink4_Win64_ColdQ4_FWHT",
    ]
    for tag, arm_name, pth in [
        ("L1_A1_GQA_B0", "A1_GQA_B0", l1_gqa_p),
        ("L1_A3_MLA_Absorbed", "A3_MLA_Absorbed", l1_mla_p),
    ]:
        if not pth.exists():
            raise FileNotFoundError(pth)
        ck = KVCheckpoint(pth)
        c11_jp = RES_DIR / "l1_runs" / f"l1_{arm_name}_s101.json"
        if not c11_jp.exists():
            raise FileNotFoundError(c11_jp)
        if c11_jp.exists():
            c11_d = json.loads(c11_jp.read_text())
            c11_dev = float(c11_d["eval_bpb"]["dev"])
            py_ev64 = eval_bpb_windows(ck, dev_toks, tok_blens, T=256, n_windows=64, kv_mode="FP32_Exact")
            diff = abs(py_ev64["bpb"] - c11_dev)
            out["c11_vs_python_ckpt_parity"][tag] = {
                "c11_dev_bpb": round(c11_dev, 6),
                "py_dev_bpb": round(py_ev64["bpb"], 6),
                "abs_diff": round(diff, 8),
                "pass_lt_1e4": diff < 1e-4,
            }
            print(f"[PARITY {tag}] C11={c11_dev:.6f} vs Py={py_ev64['bpb']:.6f} diff={diff:.2e} -> {'PASS' if diff < 1e-4 else 'FAIL'}", flush=True)
            if not (diff < 1e-4):
                raise ValueError(f"C11 vs Python checkpoint parity failed on {tag}: {diff}")
        print(f"[Exp 3A] Evaluating precision modes on {tag} ({pth.name})...", flush=True)
        res_m = {}
        base_bpb = None
        for mode in prec_modes:
            ev = eval_bpb_windows(ck, dev_toks, tok_blens, T=256, n_windows=16, kv_mode=mode)
            if base_bpb is None:
                base_bpb = ev["bpb"]
            ev["delta_bpb"] = round(ev["bpb"] - base_bpb, 6)
            res_m[mode] = ev
            print(f"  {tag} | {mode:26s}: bpb={ev['bpb']:.5f} (delta={ev['delta_bpb']:+.5f})", flush=True)
        out["exp3a_kv_precision"][tag] = res_m

    # Also test Exp 3A on R0 trained recall checkpoints (real kv1_T256 & passkey_T256!)
    for tag, pth in [("R0_A1_GQA_B0", r0_gqa_p), ("R0_A3_MLA_Absorbed", r0_mla_p)]:
        if not pth.exists():
            raise FileNotFoundError(pth)
        ck = KVCheckpoint(pth)
        print(f"[Exp 3A-Recall] Evaluating precision modes on {tag}...", flush=True)
        res_r = {}
        for mode in prec_modes:
            kv1 = eval_recall_file(ck, DATA_DIR / "recall" / "eval" / "kv1_T256.rcl", max_ex=32, kv_mode=mode)
            pk = eval_recall_file(ck, DATA_DIR / "recall" / "eval" / "passkey_T256.rcl", max_ex=32, kv_mode=mode)
            res_r[mode] = {"kv1_T256": round(kv1, 2), "passkey_T256": round(pk, 2)}
            print(f"  {tag} | {mode:26s}: kv1={kv1:.1f}% passkey={pk:.1f}%", flush=True)
        out["exp3a_kv_precision"][tag] = res_r

    # 2. Exp 3B: K3a Per-Layer & Per-Head Budget Policies at 50%, 25%, 12.5% on L1 & R0!
    k3a_policies_gqa = [
        "Uniform", "PyramidKV", "InversePyramid", "LAVa_ZeroCopy",
        "RAPID_Curvature_SVD", "GVote_DetBitmask", "ConflictCut_Exact50",
    ]
    k3a_policies_mla = ["Uniform", "PyramidKV", "InversePyramid", "LAVa_ZeroCopy"]
    for tag, pth, pols in [
        ("L1_A1_GQA_B0", l1_gqa_p, k3a_policies_gqa),
        ("L1_A3_MLA_Absorbed", l1_mla_p, k3a_policies_mla),
    ]:
        if not pth.exists():
            raise FileNotFoundError(pth)
        ck = KVCheckpoint(pth)
        base = eval_bpb_windows(ck, dev_toks, tok_blens, T=256, n_windows=12, eval_start=128)
        print(f"[Exp 3B] K3a Budgets on {tag} (2nd-half decode base BPB={base['bpb']:.5f})...", flush=True)
        res_b: dict[str, Any] = {"full_base_bpb": round(base["bpb"], 5), "budgets": {}}
        for frac in (0.50, 0.25, 0.125):
            fkey = f"{int(frac * 1000) / 10:.1f}%"
            res_b["budgets"][fkey] = {}
            for pol in pols:
                budget_log = []
                ev = eval_bpb_windows(ck, dev_toks, tok_blens, T=256, n_windows=12, eval_start=128,
                                      budget_policy=pol, budget_frac=frac, budget_log=budget_log)
                delta = ev["bpb"] - base["bpb"]
                res_b["budgets"][fkey][pol] = {"bpb": round(ev["bpb"], 5), "delta_bpb": round(delta, 5), "window_major_layers": budget_log}
                print(f"  {tag} | {fkey:5s} | {pol:22s}: bpb={ev['bpb']:.5f} ({delta:+.5f})", flush=True)
        out["exp3b_k3a_budgets"][tag] = res_b

    # Recall K3a on R0 A1_GQA_B0 (real kv1_T256 & passkey_T256 retention!)
    if r0_gqa_p.exists():
        ck = KVCheckpoint(r0_gqa_p)
        base_kv1 = eval_recall_file(ck, DATA_DIR / "recall" / "eval" / "kv1_T256.rcl", max_ex=32)
        base_pk = eval_recall_file(ck, DATA_DIR / "recall" / "eval" / "passkey_T256.rcl", max_ex=32)
        print(f"[Exp 3B-Recall] R0_A1_GQA_B0 base kv1={base_kv1:.1f}% passkey={base_pk:.1f}%", flush=True)
        res_rk: dict[str, Any] = {"base_kv1": round(base_kv1, 2), "base_passkey": round(base_pk, 2), "budgets": {}}
        for frac in (0.50, 0.25):
            fkey = f"{int(frac * 100)}%"
            res_rk["budgets"][fkey] = {}
            for pol in k3a_policies_gqa:
                kv1 = eval_recall_file(ck, DATA_DIR / "recall" / "eval" / "kv1_T256.rcl", max_ex=32,
                                       budget_policy=pol, budget_frac=frac)
                pk = eval_recall_file(ck, DATA_DIR / "recall" / "eval" / "passkey_T256.rcl", max_ex=32,
                                      budget_policy=pol, budget_frac=frac)
                res_rk["budgets"][fkey][pol] = {"kv1_T256": round(kv1, 2), "passkey_T256": round(pk, 2)}
                print(f"  R0_A1_GQA_B0 | {fkey} | {pol:22s}: kv1={kv1:.1f}% passkey={pk:.1f}%", flush=True)
        out["exp3b_k3a_budgets"]["R0_A1_GQA_B0_recall"] = res_rk

    # 3. Exp 3C: Training-Free TransMLA (RoRoPE + BKV-PCA) vs MHA2MLA (S_2-norm + Joint SVD)
    if l1_gqa_p.exists():
        ck = KVCheckpoint(l1_gqa_p)
        base = eval_bpb_windows(ck, dev_toks, tok_blens, T=256, n_windows=16)
        print(f"[Exp 3C] TransMLA vs MHA2MLA conversion on L1_A1_GQA_B0 (base BPB={base['bpb']:.5f})...", flush=True)
        res_c: dict[str, Any] = {"base_bpb": round(base["bpb"], 5), "full_kv_dims_per_layer": 2 * ck.kv_heads * ck.hd, "conversions": []}
        for keep_frac in (0.625, 0.50, 0.375):
            for meth in ("MHA2MLA", "TransMLA"):
                tm_layers = convert_gqa_to_mla(ck, tr_toks, T=256, n_cal=16, method=meth, kv_keep_frac=keep_frac)
                ev = eval_bpb_windows(ck, dev_toks, tok_blens, T=256, n_windows=16, transmla_layers=tm_layers)
                cached_dims = tm_layers[0]["cached_dims"]
                kv_cut_pct = 100.0 * (1.0 - cached_dims / (2 * ck.kv_heads * ck.hd))
                entry = {
                    "method": meth,
                    "target_keep_frac": keep_frac,
                    "actual_cached_dims": cached_dims,
                    "kv_reduction_pct": round(kv_cut_pct, 2),
                    "zero_shot_bpb": round(ev["bpb"], 5),
                    "delta_bpb": round(ev["bpb"] - base["bpb"], 5),
                }
                res_c["conversions"].append(entry)
                print(f"  {meth:10s} (-{kv_cut_pct:5.1f}% KV, dims={cached_dims:3d}): "
                      f"zero-shot BPB={ev['bpb']:.5f} (delta={ev['bpb'] - base['bpb']:+.5f})", flush=True)
        out["exp3c_transmla_vs_mha2mla"] = res_c

    # 4. Exp 3D: Hardware-grounded 600M & 1B Haswell-EP 7.8 GiB RAM envelope model
    out["exp3d_600m_1b_haswell_envelope"] = build_600m_1b_envelope(stage0)

    out_path = RES_DIR / "stage3_posthoc_transmla_and_600m_envelope.json"
    out_path.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(f"\n[DONE Stage 3] Wrote {out_path}")


if __name__ == "__main__":
    main()
