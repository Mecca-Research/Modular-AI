#!/usr/bin/env python3
"""Stage 3: Real Trained-Checkpoint Q4 KV Rotation Study (Plain vs FWHT vs Hartley DHT).

Loads REAL trained .kvckpt binary checkpoints (both PR #257 baselines A1_GQA_B0,
A6_MPK32_WideGQA and this study's A6W_Triad and A6W_Poisson_Kernel), verifies exact
FP32 UTF-8 BPB parity against the C11 engine (<1e-4), and measures exact held-out
BPE-4096 UTF-8 BPB under:
  - FP32 (baseline)
  - FP16 (F16C)
  - Q4_Plain (4-bit per-channel uniform affine, unrotated)
  - Q4_FWHT (4-bit Walsh-Hadamard rotation)
  - Q4_DHT (4-bit Real-to-Real Involutory Discrete Hartley Transform rotation)
  - Q2_DHT_Sink4_Win64 (2-bit Hartley cold KV + FP16 4 sinks + 64-token hot window,
    applied per query position: for query i, key/value j is read as FP16 when j < 4
    or i - j < 64, and as Q2-DHT otherwise, exactly as an online cache would hold it)

Before any quantization comparison, every target's Python FP32 evaluator is checked
against the C11 engine's own 64-window dev BPB (recorded by the training run); the
measured values are written to the output JSON and the run aborts if any differs by
more than --parity-tol.

Paths default to this script's own checkout (results/ next to src/); the checkpoint
and corpus work directories are given with --kv-work / --adv-work (or the
BCIR_KV_WORK / BCIR_ADV_WORK environment variables).
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import math
import struct
from pathlib import Path
from typing import Any

import numpy as np

STUDY_DIR = Path(__file__).resolve().parent.parent
RES_DIR = STUDY_DIR / "results"
# Work directories holding the trained .kvckpt checkpoints and BPE-4096 corpus shards
# (not committed). Override with --kv-work / --adv-work or these environment variables.
KV_WORK = Path(os.environ.get("BCIR_KV_WORK", str(STUDY_DIR / "work" / "kv_study_work")))
ADV_WORK = Path(os.environ.get("BCIR_ADV_WORK", str(STUDY_DIR / "work" / "adv_math_work")))

SINK_TOKENS = 4
HOT_WINDOW = 64

# Optional BCIR Haswell AVX2+FMA assembly GEMM accelerator
_BCIR_LIB = None
_BCIR_POOL = None
_BCIR_POOL_BUF = None
_SO_PATH = Path(os.environ.get("BCIR_ASM_SO", str(KV_WORK / "bin" / "libbcir_asm_avx2.so")))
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
    a32 = np.ascontiguousarray(a, dtype=np.float32)
    b32 = np.ascontiguousarray(b, dtype=np.float32)
    if _BCIR_LIB is None:
        return a32 @ b32.T
    m, k = a32.shape
    n, k2 = b32.shape
    assert k == k2
    c = np.empty((m, n), dtype=np.float32)
    _BCIR_LIB.bcir_asm_avx2_mm_select_pool(
        _BCIR_POOL, 0, 1, m, n, k, 1.0,
        a32.ctypes.data, b32.ctypes.data, 0.0, c.ctypes.data,
    )
    return c


KV_MIX_GQA, KV_MIX_MLA_ABS, KV_MIX_MTLA_S2, KV_MIX_MPK32, KV_MIX_WEDGE = 0, 1, 2, 3, 4
KV_MIX_POISSON_GQA, KV_MIX_HARTLEY_POISSON = 5, 6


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
    if arm == 7:  # A6W_IsoKV
        if l % 2 == 1:
            return KV_MIX_GQA
        return KV_MIX_MPK32 if (l % 4 == 0) else KV_MIX_WEDGE
    if arm in (8, 9):  # A6W_Triad, A6W_CSD_Semigroup
        return (KV_MIX_MPK32, KV_MIX_WEDGE, KV_MIX_GQA)[l % 3]
    if arm == 10:  # A6W_Poisson_Kernel
        return (KV_MIX_MPK32, KV_MIX_WEDGE, KV_MIX_POISSON_GQA)[l % 3]
    if arm == 11:  # A6W_Hartley_Poisson
        return (KV_MIX_MPK32, KV_MIX_HARTLEY_POISSON, KV_MIX_GQA)[l % 3]
    return KV_MIX_GQA


class AdvKVCheckpoint:
    """Exact binary loader for both PR #257 (112B cfg) and new (116B cfg) BCIRKV01 checkpoints."""

    def __init__(self, path: Path) -> None:
        raw = path.read_bytes()
        assert raw[:8] == b"BCIRKV01", f"Bad magic in {path}"
        # Auto-detect 112B (PR #257) vs 116B (new engine with use_csd_semigroup)
        fmt_old = "<i7I12I5I2fi"
        fmt_new = "<i7I12I5I2fii"
        sz_old = struct.calcsize(fmt_old)
        sz_new = struct.calcsize(fmt_new)
        np_old, st_old = struct.unpack_from("<QQ", raw, 8 + sz_old)
        np_new, st_new = struct.unpack_from("<QQ", raw, 8 + sz_new)
        if len(raw) == 8 + sz_new + 16 + 4 * np_new:
            vals = struct.unpack_from(fmt_new, raw, 8)
            self.use_csd_semigroup = vals[28]
            off = 8 + sz_new + 16
            self.n_params, self.step = np_new, st_new
        elif len(raw) == 8 + sz_old + 16 + 4 * np_old:
            vals = struct.unpack_from(fmt_old, raw, 8)
            self.use_csd_semigroup = 0
            off = 8 + sz_old + 16
            self.n_params, self.step = np_old, st_old
        else:
            raise ValueError(f"Unrecognized BCIRKV01 layout in {path} (len={len(raw)})")

        self.arm = vals[0]
        self.vocab, self.d, self.layers, self.heads, self.kv_heads, self.hd, self.ff = vals[1:8]
        self.mla_dc = list(vals[8:20])
        self.mla_dr, self.mpk_slots, self.wedge_rank, self.batch, self.seq_len = vals[20:25]
        self.rms_eps, self.rope_base = vals[25:27]
        self.use_f16c_opt = vals[27]
        self.params = np.frombuffer(raw, dtype=np.float32, count=self.n_params, offset=off).copy()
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
            if mix in (KV_MIX_GQA, KV_MIX_POISSON_GQA):
                kv_dim = self.kv_heads * self.hd
                w["wq"] = p[pos:pos + d * d].reshape(d, d); pos += d * d
                w["wk"] = p[pos:pos + kv_dim * d].reshape(kv_dim, d); pos += kv_dim * d
                w["wv"] = p[pos:pos + kv_dim * d].reshape(kv_dim, d); pos += kv_dim * d
                w["wo"] = p[pos:pos + d * d].reshape(d, d); pos += d * d
                if mix == KV_MIX_POISSON_GQA:
                    w["poisson_rho"] = p[pos:pos + self.heads]; pos += self.heads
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
            if self.use_csd_semigroup:
                half = d // 2
                w["csd_a1"] = p[pos:pos + half]; pos += half
                w["csd_w1"] = p[pos:pos + half]; pos += half
                w["csd_a2"] = p[pos:pos + half]; pos += half
                w["csd_w2"] = p[pos:pos + half]; pos += half
            w["norm2"] = p[pos:pos + d]; pos += d
            w["w_gate"] = p[pos:pos + ff * d].reshape(ff, d); pos += ff * d
            w["w_up"] = p[pos:pos + ff * d].reshape(ff, d); pos += ff * d
            w["w_down"] = p[pos:pos + d * ff].reshape(d, ff); pos += d * ff
            self.layer_w.append(w)
        self.final_n = p[pos:pos + d]; pos += d
        assert pos == self.n_params, f"Offset mismatch {pos} != {self.n_params}"


def rmsnorm(x: np.ndarray, g: np.ndarray, eps: float) -> np.ndarray:
    x64 = x.astype(np.float64)
    inv = 1.0 / np.sqrt(np.mean(x64 * x64, axis=-1, keepdims=True) + eps)
    return (x64 * inv).astype(np.float32) * g


def rope_apply_np(x: np.ndarray, base: float) -> np.ndarray:
    T, H, dim = x.shape
    half = dim // 2
    pos = np.arange(T, dtype=np.float64)[:, None]
    freqs = base ** (-2.0 * np.arange(half, dtype=np.float64) / dim)[None, :]
    ang = pos * freqs
    c = np.cos(ang).astype(np.float32)[:, None, :]
    s = np.sin(ang).astype(np.float32)[:, None, :]
    out = np.empty_like(x)
    out[..., 0::2] = x[..., 0::2] * c - x[..., 1::2] * s
    out[..., 1::2] = x[..., 0::2] * s + x[..., 1::2] * c
    return out


def fwht_matrix(n: int) -> np.ndarray:
    H = np.array([[1.0]], dtype=np.float32)
    while H.shape[0] < n:
        H = np.block([[H, H], [H, -H]])
    return H / math.sqrt(n)


def dht_matrix(n: int) -> np.ndarray:
    k = np.arange(n, dtype=np.float64)[:, None]
    j = np.arange(n, dtype=np.float64)[None, :]
    ang = (2.0 * math.pi * k * j) / n
    return ((np.cos(ang) + np.sin(ang)) / math.sqrt(n)).astype(np.float32)


def softplus_np(x: np.ndarray) -> np.ndarray:
    return np.where(x > 20.0, x, np.log1p(np.exp(np.clip(x, -40.0, 20.0))))


def sigmoid_np(x: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(x, -40.0, 40.0)))


def quant_kv_matrix(x: np.ndarray, mode: str) -> np.ndarray:
    """Applies exact CAUSAL online per-token (axis=-1) KV quantization/rotation to [T, D].

    Every token vector x[t, :] is rotated (optional FWHT or real-to-real Hartley DHT)
    and quantized independently using its own (min, scale) — zero future lookahead!
    """
    if mode == "FP32":
        return x
    if mode == "FP16":
        return x.astype(np.float16).astype(np.float32)
    T, D = x.shape
    bits = 2 if mode.startswith("Q2_") else 4
    qmax = float((1 << bits) - 1)
    if mode.endswith("_Sink4_Win64"):
        raise ValueError(
            f"{mode} depends on the query position; use split_hot_cold() and "
            "hot_window_mask() instead of a single per-matrix representation")
    H = None
    if "_FWHT" in mode:
        H = fwht_matrix(D)
    elif "_DHT" in mode:
        H = dht_matrix(D)
    work = (x @ H) if H is not None else x
    mn = work.min(axis=-1, keepdims=True)
    mx = work.max(axis=-1, keepdims=True)
    sc = np.maximum((mx - mn) / qmax, 1e-8)
    q = np.clip(np.round((work - mn) / sc), 0.0, qmax)
    rec = (mn + q * sc).astype(np.float32)
    return (rec @ H) if H is not None else rec


def hot_window_mask(T: int) -> np.ndarray:
    """[T, T] bool: True where query i reads key/value j at full (FP16) precision.

    An online sink + sliding-window cache keeps the first SINK_TOKENS tokens and the
    HOT_WINDOW most recent tokens (i - j < HOT_WINDOW) in FP16; older tokens have aged
    out into the quantized cold store. Entries with j > i are masked causally anyway.
    """
    i = np.arange(T)[:, None]
    j = np.arange(T)[None, :]
    return (j < SINK_TOKENS) | ((i - j) < HOT_WINDOW)


def split_hot_cold(x: np.ndarray, kv_mode: str) -> tuple[np.ndarray, np.ndarray]:
    """For a *_Sink4_Win64 mode, the FP16 (hot) and quantized (cold) form of every token.

    Quantization is per token, so each token's cold form does not depend on any other
    token; which form a query reads is decided per (query, key) by hot_window_mask().
    """
    base = kv_mode[: -len("_Sink4_Win64")]
    return quant_kv_matrix(x, "FP16"), quant_kv_matrix(x, base)


def forward_one_window(ck: AdvKVCheckpoint, in_ids: np.ndarray, kv_mode: str) -> np.ndarray:
    T = len(in_ids)
    d, H, HKV, hd = ck.d, ck.heads, ck.kv_heads, ck.hd
    x = ck.emb[in_ids].copy()
    mask_triu = np.triu(np.ones((T, T), dtype=bool), k=1)
    windowed = kv_mode.endswith("_Sink4_Win64")
    hot = hot_window_mask(T) if windowed else None

    for w in ck.layer_w:
        xn = rmsnorm(x, w["norm1"], ck.rms_eps)
        mix = w["mix"]
        if mix == KV_MIX_GQA:
            q = rope_apply_np(mm_nt(xn, w["wq"]).reshape(T, H, hd), ck.rope_base)
            k = rope_apply_np(mm_nt(xn, w["wk"]).reshape(T, HKV, hd), ck.rope_base)
            v = mm_nt(xn, w["wv"]).reshape(T, HKV, hd)
            if windowed:
                k_hot, k_cold = np.empty_like(k), np.empty_like(k)
                v_hot, v_cold = np.empty_like(v), np.empty_like(v)
                for g in range(HKV):
                    k_hot[:, g, :], k_cold[:, g, :] = split_hot_cold(k[:, g, :], kv_mode)
                    v_hot[:, g, :], v_cold[:, g, :] = split_hot_cold(v[:, g, :], kv_mode)
            else:
                for g in range(HKV):
                    k[:, g, :] = quant_kv_matrix(k[:, g, :], kv_mode)
                    v[:, g, :] = quant_kv_matrix(v[:, g, :], kv_mode)
            grp = H // HKV
            ctx = np.empty((T, H, hd), dtype=np.float32)
            inv_s = 1.0 / math.sqrt(hd)
            for h in range(H):
                g = h // grp
                if windowed:
                    sc = np.where(hot, q[:, h, :] @ k_hot[:, g, :].T,
                                  q[:, h, :] @ k_cold[:, g, :].T) * inv_s
                else:
                    sc = (q[:, h, :] @ k[:, g, :].T) * inv_s
                sc[mask_triu] = -1e30
                sc -= sc.max(axis=-1, keepdims=True)
                pr = np.exp(sc)
                pr[mask_triu] = 0.0
                pr /= pr.sum(axis=-1, keepdims=True)
                if windowed:
                    ctx[:, h, :] = (np.where(hot, pr, 0.0) @ v_hot[:, g, :]
                                    + np.where(hot, 0.0, pr) @ v_cold[:, g, :])
                else:
                    ctx[:, h, :] = pr @ v[:, g, :]
            out = mm_nt(ctx.reshape(T, d), w["wo"])
        elif mix == KV_MIX_POISSON_GQA:
            q = rope_apply_np(mm_nt(xn, w["wq"]).reshape(T, H, hd), ck.rope_base)
            k = rope_apply_np(mm_nt(xn, w["wk"]).reshape(T, HKV, hd), ck.rope_base)
            v = mm_nt(xn, w["wv"]).reshape(T, HKV, hd)
            q = (q / np.sqrt(np.sum(q.astype(np.float64) ** 2, axis=-1, keepdims=True) + 1e-6)).astype(np.float32)
            k = (k / np.sqrt(np.sum(k.astype(np.float64) ** 2, axis=-1, keepdims=True) + 1e-6)).astype(np.float32)
            if windowed:
                k_hot, k_cold = np.empty_like(k), np.empty_like(k)
                v_hot, v_cold = np.empty_like(v), np.empty_like(v)
                for g in range(HKV):
                    k_hot[:, g, :], k_cold[:, g, :] = split_hot_cold(k[:, g, :], kv_mode)
                    v_hot[:, g, :], v_cold[:, g, :] = split_hot_cold(v[:, g, :], kv_mode)
            else:
                for g in range(HKV):
                    k[:, g, :] = quant_kv_matrix(k[:, g, :], kv_mode)
                    v[:, g, :] = quant_kv_matrix(v[:, g, :], kv_mode)
            grp = H // HKV
            ctx = np.empty((T, H, hd), dtype=np.float32)
            for h in range(H):
                g = h // grp
                rh = float(0.05 + 0.935 * sigmoid_np(np.array(w["poisson_rho"][h], dtype=np.float64)))
                if windowed:
                    c_mat = np.where(hot, q[:, h, :] @ k_hot[:, g, :].T, q[:, h, :] @ k_cold[:, g, :].T)
                else:
                    c_mat = q[:, h, :] @ k[:, g, :].T
                den = np.maximum((1.0 + rh * rh) - (2.0 * rh) * c_mat, 1e-6)
                s = ((1.0 - rh) ** 2) / den
                u = (s * s) * (s * s)
                u[mask_triu] = 0.0
                pr = (u / u.sum(axis=-1, keepdims=True)).astype(np.float32)
                if windowed:
                    ctx[:, h, :] = (np.where(hot, pr, 0.0) @ v_hot[:, g, :]
                                    + np.where(hot, 0.0, pr) @ v_cold[:, g, :])
                else:
                    ctx[:, h, :] = pr @ v[:, g, :]
            out = mm_nt(ctx.reshape(T, d), w["wo"])
        elif mix == KV_MIX_MPK32:
            S = ck.mpk_slots
            q = mm_nt(xn, w["wq"]).reshape(T, H, hd)
            k = mm_nt(xn, w["wk"]).reshape(T, H, hd)
            v = mm_nt(xn, w["wv"]).reshape(T, H, hd)
            r_pre = mm_nt(xn, w["mpk_wr"]) + w["mpk_br"][None, :]
            inv_s = 1.0 / math.sqrt(hd)
            raw_y = np.zeros((T, H, hd), dtype=np.float32)
            for h in range(H):
                uh = w["mpk_u"][h]
                Qv = float(softplus_np(np.array(w["mpk_qn"][h], dtype=np.float64)))
                P0v = float(softplus_np(np.array(w["mpk_p0"][h], dtype=np.float64)))
                Pv = np.full(S, P0v, dtype=np.float64)
                M = np.zeros((S, hd), dtype=np.float32)
                al_all = (k[:, h, :] @ uh.T).astype(np.float64) * inv_s
                rw_all = (q[:, h, :] @ uh.T).astype(np.float64) * inv_s
                al_all -= al_all.max(axis=-1, keepdims=True)
                al_all = np.exp(al_all); al_all /= al_all.sum(axis=-1, keepdims=True)
                rw_all -= rw_all.max(axis=-1, keepdims=True)
                rw_all = np.exp(rw_all); rw_all /= rw_all.sum(axis=-1, keepdims=True)
                Rt_all = softplus_np(r_pre[:, h].astype(np.float64)) + 1e-4
                for t in range(T):
                    pb = Pv + Qv
                    kg = (al_all[t] * pb) / (al_all[t] * pb + Rt_all[t])
                    Pv = (1.0 - kg) * pb
                    M += kg.astype(np.float32)[:, None] * (v[t, h][None, :] - M)
                    raw_y[t, h] = rw_all[t].astype(np.float32) @ M
            ctx = rmsnorm(raw_y.reshape(T * H, hd), w["mpk_onorm"], ck.rms_eps).reshape(T, d)
            out = mm_nt(ctx, w["wo"])
        elif mix == KV_MIX_WEDGE:
            R = ck.wedge_rank
            biv = R * (R - 1) // 2
            z = mm_nt(xn, w["wedge_wz"])
            iu, ju = np.triu_indices(R, k=1)
            pref = np.zeros(R, dtype=np.float64)
            p_arr = np.empty((T, biv), dtype=np.float32)
            c_arr = np.zeros((T, R), dtype=np.float32)
            for t in range(T):
                zt = z[t].astype(np.float64)
                vt = np.zeros(R, dtype=np.float64) if t == 0 else (pref / math.sqrt(t))
                pref += zt
                wv = zt[iu] * vt[ju] - zt[ju] * vt[iu]
                nw = math.sqrt(float(np.dot(wv, wv)))
                pt = (wv / max(nw, 1e-6)).astype(np.float32)
                p_arr[t] = pt
                nz = math.sqrt(float(np.dot(zt, zt)))
                qt = (zt / max(nz, 1e-6)).astype(np.float32)
                np.add.at(c_arr[t], ju, qt[iu] * pt)
                np.add.at(c_arr[t], iu, -qt[ju] * pt)
            g_w = mm_nt(p_arr, w["wedge_wp"]) + mm_nt(c_arr, w["wedge_wc"])
            al = sigmoid_np((mm_nt(xn, w["wedge_wa"]) + mm_nt(g_w, w["wedge_wb"])).astype(np.float64)).astype(np.float32)
            ctx = al * xn + (1.0 - al) * g_w
            out = mm_nt(ctx, w["wo"])
        else:
            raise ValueError(f"Unsupported mixer {mix}")

        x = x + out
        fn = rmsnorm(x, w["norm2"], ck.rms_eps)
        fg = mm_nt(fn, w["w_gate"])
        fu = mm_nt(fn, w["w_up"])
        fh = (fg * sigmoid_np(fg.astype(np.float64)).astype(np.float32)) * fu
        x = x + mm_nt(fh, w["w_down"])

    xn_f = rmsnorm(x, ck.final_n, ck.rms_eps)
    return mm_nt(xn_f, ck.emb)


def eval_bpb(ck: AdvKVCheckpoint, dev_toks: np.ndarray, tok_blens: np.ndarray,
             kv_mode: str, n_windows: int = 16, T: int = 256) -> float:
    max_w = (len(dev_toks) - 1) // T
    n_w = min(n_windows, max_w)
    stride = (len(dev_toks) - T - 1) // (n_w - 1) if (max_w > n_w and n_w > 1) else T
    sum_nll = 0.0
    sum_bytes = 0
    for w in range(n_w):
        off = w * stride
        in_w = dev_toks[off:off + T]
        tg_w = dev_toks[off + 1:off + T + 1]
        lg = forward_one_window(ck, in_w, kv_mode).astype(np.float64)
        mx = lg.max(axis=-1, keepdims=True)
        lse = mx[:, 0] + np.log(np.sum(np.exp(lg - mx), axis=-1))
        sum_nll += float(np.sum(lse - lg[np.arange(T), tg_w]))
        sum_bytes += int(np.sum(tok_blens[tg_w]))
    return (sum_nll / math.log(2.0)) / sum_bytes


def c11_ref_dev_bpb(name: str, ref_json: Path | None) -> float:
    """The C11 engine's own 64-window dev BPB for a checkpoint, from its training record."""
    if ref_json is not None:
        rec = json.loads(ref_json.read_text(encoding="utf-8"))
        rec = rec.get("l1", {}).get(name, rec)
        return float(rec["eval_bpb"]["dev"])
    base = json.loads((RES_DIR / "baseline_pr257_paired.json").read_text(encoding="utf-8"))
    if name in base.get("l1", {}):
        return float(base["l1"][name]["eval_bpb"]["dev"])
    rec = json.loads((RES_DIR / "l1_runs" / f"l1_{name}.json").read_text(encoding="utf-8"))
    return float(rec["eval_bpb"]["dev"])


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--kv-work", type=Path, default=None, help="PR #257 work dir (ckpts/, data/corpus/)")
    ap.add_argument("--adv-work", type=Path, default=None, help="this study's work dir (ckpts/)")
    ap.add_argument("--corpus-dir", type=Path, default=None, help="default: KV_WORK/data/corpus")
    ap.add_argument("--out", type=Path, default=RES_DIR / "stage3_q4_dht_vs_fwht.json")
    ap.add_argument("--target", nargs=3, action="append", metavar=("NAME", "CKPT", "REF_JSON"),
                    help="evaluate this checkpoint instead of the default four; REF_JSON holds "
                         "the C11 run record whose eval_bpb.dev is the parity reference")
    ap.add_argument("--n-windows", type=int, default=16)
    ap.add_argument("--parity-windows", type=int, default=64)
    ap.add_argument("--parity-tol", type=float, default=1e-4)
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    kv_work = args.kv_work or KV_WORK
    adv_work = args.adv_work or ADV_WORK
    corpus_dir = args.corpus_dir or (kv_work / "data" / "corpus")
    dev_toks = np.fromfile(corpus_dir / "dev.bin", dtype=np.uint16)
    tok_blens = np.fromfile(corpus_dir / "tok_byte_lens.u8", dtype=np.uint8)
    modes = [
        "FP32", "Q4_Plain", "Q4_FWHT", "Q4_DHT",
        "Q2_Plain", "Q2_FWHT", "Q2_DHT", "Q2_DHT_Sink4_Win64",
    ]

    if args.target:
        targets = [(n, Path(c), Path(r)) for n, c, r in args.target]
    else:
        targets = [
            ("A1_GQA_B0_s101",          kv_work / "ckpts" / "l1_A1_GQA_B0_s101.kvckpt", None),
            ("A6_MPK32_WideGQA_s101",   kv_work / "ckpts" / "l1_A6_MPK32_WideGQA_s101.kvckpt", None),
            ("A6W_Triad_s101",          adv_work / "ckpts" / "l1_A6W_Triad_s101.kvckpt", None),
            ("A6W_Poisson_Kernel_s101", adv_work / "ckpts" / "l1_A6W_Poisson_Kernel_s101.kvckpt", None),
        ]
    T = 256
    out: dict[str, Any] = {
        "granularity": "causal_per_token_online",
        "hot_window_policy": {
            "applies_to": "Q2_DHT_Sink4_Win64",
            "sink_tokens": SINK_TOKENS,
            "hot_window": HOT_WINDOW,
            "rule": "per query position i: key/value j is FP16 if j < sink_tokens or i - j < hot_window, else Q2-DHT",
        },
        "n_windows": args.n_windows,
        "T": T,
        "fp32_parity_vs_c11": {"n_windows": args.parity_windows, "tol_bpb": args.parity_tol, "models": {}},
        "modes": modes,
        "models": {},
    }
    loaded: list[tuple[str, Path, AdvKVCheckpoint]] = []
    # 1. FP32 parity against the C11 engine, for every target, before any quantization run.
    for name, cpath, ref_json in targets:
        if not cpath.exists():
            print(f"[SKIP] missing {cpath}")
            continue
        ck = AdvKVCheckpoint(cpath)
        ref = c11_ref_dev_bpb(name, ref_json)
        py = eval_bpb(ck, dev_toks, tok_blens, "FP32", n_windows=args.parity_windows, T=T)
        diff = abs(py - ref)
        ok = diff <= args.parity_tol
        out["fp32_parity_vs_c11"]["models"][name] = {
            "python_fp32_dev_bpb": round(py, 6),
            "c11_dev_bpb": ref,
            "abs_diff": float(f"{diff:.3e}"),
            "pass": bool(ok),
        }
        print(f"  [PARITY {name:<24}] python={py:.6f} c11={ref:.6f} |diff|={diff:.2e} -> {'PASS' if ok else 'FAIL'}")
        if not ok:
            raise SystemExit(f"FP32 parity failed for {name}: |{py:.6f} - {ref:.6f}| = {diff:.2e} > {args.parity_tol:g}")
        loaded.append((name, cpath, ck))
    if not loaded:
        raise SystemExit("no checkpoints found; pass --kv-work/--adv-work or --target")

    # 2. Quantization / rotation comparisons.
    for name, cpath, ck in loaded:
        row: dict[str, Any] = {"ckpt": cpath.name, "bpb": {}, "delta_bpb_vs_fp32": {}}
        fp32_bpb = eval_bpb(ck, dev_toks, tok_blens, "FP32", n_windows=args.n_windows, T=T)
        row["bpb"]["FP32"] = round(fp32_bpb, 6)
        row["delta_bpb_vs_fp32"]["FP32"] = 0.0
        for m in modes[1:]:
            b = eval_bpb(ck, dev_toks, tok_blens, m, n_windows=args.n_windows, T=T)
            row["bpb"][m] = round(b, 6)
            row["delta_bpb_vs_fp32"][m] = round(b - fp32_bpb, 6)
        out["models"][name] = row
        d = row["delta_bpb_vs_fp32"]
        print(f"  [STAGE3 {name:<24}] FP32={fp32_bpb:.4f} | "
              f"Q4: Plain={d['Q4_Plain']:+.4f} FWHT={d['Q4_FWHT']:+.4f} DHT={d['Q4_DHT']:+.4f} | "
              f"Q2: Plain={d['Q2_Plain']:+.4f} FWHT={d['Q2_FWHT']:+.4f} DHT={d['Q2_DHT']:+.4f} DHT_SW={d['Q2_DHT_Sink4_Win64']:+.4f}")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=2) + "\n")
    print(f"Wrote {args.out}")


if __name__ == "__main__":
    main()
