#!/usr/bin/env python3
"""Stage 0 (Gate 0): Bit-Exact Format Verification, Philox4x32-10 Counter-SR
Unbiasedness & 1T == 2T Determinism, BCIRQ8 Error Bound Law (|w - w_hat| <= 2^(e-1)),
FP64 vs FP32 Parity, and Clang 23 ASan+UBSan Runtime Sanitizer Proof."""
from __future__ import annotations

import ctypes as ct
import math
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List

import numpy as np

from common_fp400m import (
    BCIR_REPO,
    FMT_BCIRQ8,
    FMT_BF16_RNE,
    FMT_BF16_SR,
    FMT_FP16_RNE,
    FMT_FP16_SR,
    FMT_FP32,
    FMT_FP64,
    FMT_FP8_E4M3_RNE,
    FMT_FP8_E4M3_SR,
    FMT_FP8_E5M2_RNE,
    FMT_MXFP4_E2M1_RNE,
    FMT_MXFP4_E2M1_SR,
    FMT_MXFP6_E2M3,
    FMT_MXFP6_E3M2,
    FMT_MXFP8_E4M3,
    FMT_MXFP8_E5M2,
    FMT_MXINT8,
    FMT_NAMES,
    MASTER_BF16_KAHAN,
    MASTER_BF16_SR,
    MASTER_FP32,
    MASTER_FP32_KAHAN,
    OPT_ADAFACTOR_BF16,
    RESULTS_DIR,
    STUDY_DIR,
    FpModel,
    ModelSpec,
    QuantStats,
    build_engine,
    get_lib,
    host_provenance,
    logit_divergence,
    make_policy,
    peak_rss_mib,
    write_json,
)


def check_formats_and_sr() -> Dict[str, Any]:
    lib = get_lib()
    rng = np.random.default_rng(20261201)
    # Mix of Gaussian weights + heavy-tailed outliers + tiny subnormals
    x = rng.standard_normal(65536).astype(np.float32) * 0.15
    x[:32] = np.array([1e-7 * (i + 1) for i in range(32)], dtype=np.float32)
    x[32:64] = np.array([(-1.0) ** i * (2.5 + 0.3 * i) for i in range(32)], dtype=np.float32)
    dst = np.empty_like(x)
    key = (ct.c_uint32 * 2)(0xDEADBEEF, 0xCAFEBABE)

    fmt_checks: List[Dict[str, Any]] = []
    for fmt in [
        FMT_FP64,
        FMT_FP32,
        FMT_BF16_RNE,
        FMT_BF16_SR,
        FMT_FP16_RNE,
        FMT_FP16_SR,
        FMT_FP8_E4M3_RNE,
        FMT_FP8_E4M3_SR,
        FMT_FP8_E5M2_RNE,
        FMT_MXFP8_E4M3,
        FMT_MXFP8_E5M2,
        FMT_MXFP6_E3M2,
        FMT_MXFP6_E2M3,
        FMT_MXFP4_E2M1_RNE,
        FMT_MXFP4_E2M1_SR,
        FMT_MXINT8,
        FMT_BCIRQ8,
    ]:
        qs = QuantStats()
        rc = lib.bcir_fp_quantize_array(
            x.ctypes.data_as(ct.POINTER(ct.c_float)),
            dst.ctypes.data_as(ct.POINTER(ct.c_float)),
            x.size,
            fmt,
            key,
            42,
            0,
            ct.byref(qs),
        )
        assert rc == 0, f"quantize failed for {FMT_NAMES[fmt]}"
        assert qs.n_nonfinite == 0
        # Verify BCIRQ8 exact mathematical bound |w - w_hat| <= 2^(e-1) (BCIR-FP Finding 1)
        if fmt == FMT_BCIRQ8:
            assert qs.max_bound_ratio <= 1.0 + 1e-6, f"BCIRQ8 bound violated: {qs.max_bound_ratio}"
            assert qs.max_abs_err > 0.0, "BCIRQ8 must be lossy on arbitrary FP32 values"
        fmt_checks.append(
            {
                "fmt": FMT_NAMES[fmt],
                "sqnr_db": round(qs.sqnr_db, 2),
                "rel_l2_err": round(qs.rel_l2_err, 6),
                "max_abs_err": round(qs.max_abs_err, 6),
                "max_bound_ratio": round(qs.max_bound_ratio, 6),
                "n_overflow_clip": int(qs.n_overflow_clip),
                "n_underflow_zero": int(qs.n_underflow_zero),
                "n_subnormal": int(qs.n_subnormal),
            }
        )

    # Verify Philox4x32-10 Stochastic Rounding unbiasedness: E[SR(x)] == x
    # Test midpoint-biased value x = 1.0 + 0.37 * ulp_bf16 (where RNE always rounds DOWN to 1.0!)
    n_draws = 262144
    target_val = np.float32(1.0 + 0.37 * (2.0 ** -7))  # 1.002890625
    src_u = np.full(n_draws, target_val, dtype=np.float32)
    out_rne = np.empty_like(src_u)
    out_sr1 = np.empty_like(src_u)
    out_sr2 = np.empty_like(src_u)
    lib.bcir_fp_quantize_array(src_u.ctypes.data_as(ct.POINTER(ct.c_float)), out_rne.ctypes.data_as(ct.POINTER(ct.c_float)), n_draws, FMT_BF16_RNE, key, 99, 0, None)
    lib.bcir_fp_quantize_array(src_u.ctypes.data_as(ct.POINTER(ct.c_float)), out_sr1.ctypes.data_as(ct.POINTER(ct.c_float)), n_draws, FMT_BF16_SR, key, 99, 0, None)
    # Chunked counter-indexed replay must be BIT-IDENTICAL to monolithic call (thread-schedule invariant!)
    half = n_draws // 2
    lib.bcir_fp_quantize_array(src_u[:half].ctypes.data_as(ct.POINTER(ct.c_float)), out_sr2[:half].ctypes.data_as(ct.POINTER(ct.c_float)), half, FMT_BF16_SR, key, 99, 0, None)
    lib.bcir_fp_quantize_array(src_u[half:].ctypes.data_as(ct.POINTER(ct.c_float)), out_sr2[half:].ctypes.data_as(ct.POINTER(ct.c_float)), half, FMT_BF16_SR, key, 99, half, None)
    sr_replay_bit_diff = int(np.sum(out_sr1.view(np.uint32) != out_sr2.view(np.uint32)))
    assert sr_replay_bit_diff == 0, f"Philox SR chunked replay differed on {sr_replay_bit_diff} elems!"

    rne_bias = float(np.mean(out_rne, dtype=np.float64) - float(target_val))
    sr_bias = float(np.mean(out_sr1, dtype=np.float64) - float(target_val))
    assert abs(sr_bias) < 5e-5, f"BF16-SR bias too large: {sr_bias}"
    assert abs(rne_bias) > 2e-3, f"Expected large RNE bias on 0.37 ULP test: {rne_bias}"

    # Verify MXFP4-SR unbiasedness on a non-grid point x = 1.18 (between 1.0 and 1.5 in E2M1)
    # Include one anchor element 4.0 in each 32-element block so shared E8M0 scale = 1.0!
    src_m4 = np.full(n_draws, 1.18, dtype=np.float32)
    src_m4[0::32] = 4.0
    out_m4_rne = np.empty_like(src_m4)
    out_m4_sr = np.empty_like(src_m4)
    lib.bcir_fp_quantize_array(src_m4.ctypes.data_as(ct.POINTER(ct.c_float)), out_m4_rne.ctypes.data_as(ct.POINTER(ct.c_float)), n_draws, FMT_MXFP4_E2M1_RNE, key, 101, 0, None)
    lib.bcir_fp_quantize_array(src_m4.ctypes.data_as(ct.POINTER(ct.c_float)), out_m4_sr.ctypes.data_as(ct.POINTER(ct.c_float)), n_draws, FMT_MXFP4_E2M1_SR, key, 101, 0, None)
    mask = np.ones(n_draws, dtype=bool)
    mask[0::32] = False
    m4_rne_bias = float(np.mean(out_m4_rne[mask], dtype=np.float64) - 1.18)
    m4_sr_bias = float(np.mean(out_m4_sr[mask], dtype=np.float64) - 1.18)
    assert abs(m4_sr_bias) < 2e-3, f"MXFP4-SR bias too large: {m4_sr_bias}"
    assert abs(m4_rne_bias) > 0.15, f"Expected large MXFP4-RNE bias: {m4_rne_bias}"

    # Verify nonfinite values (+Inf, -Inf, NaN) in zero-magnitude blocks are preserved and counted across ALL 17 formats
    nf_src = np.zeros(32, dtype=np.float32)
    nf_src[0] = np.float32(np.inf)
    nf_src[1] = np.float32(-np.inf)
    nf_src[2] = np.float32(np.nan)
    nf_dst = np.empty_like(nf_src)
    for fmt in sorted(FMT_NAMES):
        st = QuantStats()
        rc = lib.bcir_fp_quantize_array(
            nf_src.ctypes.data_as(ct.POINTER(ct.c_float)),
            nf_dst.ctypes.data_as(ct.POINTER(ct.c_float)),
            len(nf_src),
            fmt,
            key,
            2026 + fmt,
            0,
            ct.byref(st),
        )
        assert rc == 0, f"nonfinite zero-block check rc={rc} for {FMT_NAMES[fmt]}"
        assert int(st.n_nonfinite) == 3, f"{FMT_NAMES[fmt]} dropped nonfinites in zero-block: n_nonfinite={st.n_nonfinite}"
        assert math.isinf(float(nf_dst[0])) and float(nf_dst[0]) > 0, f"{FMT_NAMES[fmt]} failed to preserve +Inf"
        assert math.isinf(float(nf_dst[1])) and float(nf_dst[1]) < 0, f"{FMT_NAMES[fmt]} failed to preserve -Inf"
        assert math.isnan(float(nf_dst[2])), f"{FMT_NAMES[fmt]} failed to preserve NaN"
        assert np.all(nf_dst[3:] == 0.0), f"{FMT_NAMES[fmt]} corrupted zeros in zero-block"

    # Verify BCIRQ8 no-clipping bound across extreme finite FP32 magnitudes (3e38f, FLT_MAX, 1e-38f)
    big_src = np.zeros(32, dtype=np.float32)
    big_src[0] = np.float32(3.0e38)
    big_src[1] = np.float32(-3.0e38)
    big_src[2] = np.finfo(np.float32).max
    big_src[3] = np.float32(1.0e-38)
    big_dst = np.empty_like(big_src)
    big_st = QuantStats()
    rc = lib.bcir_fp_quantize_array(
        big_src.ctypes.data_as(ct.POINTER(ct.c_float)),
        big_dst.ctypes.data_as(ct.POINTER(ct.c_float)),
        len(big_src),
        FMT_BCIRQ8,
        key,
        3030,
        0,
        ct.byref(big_st),
    )
    assert rc == 0 and int(big_st.n_overflow_clip) == 0 and int(big_st.n_nonfinite) == 0, (
        f"BCIRQ8 clipped or overflowed large finite inputs: clips={big_st.n_overflow_clip} nf={big_st.n_nonfinite}"
    )
    assert np.all(np.isfinite(big_dst)), f"BCIRQ8 produced nonfinite outputs: {big_dst[:4]}"
    assert float(big_st.max_bound_ratio) <= 1.0001, (
        f"BCIRQ8 violated |w - w_hat| <= 2^(e-1) on 3e38f/FLT_MAX: ratio={big_st.max_bound_ratio}"
    )

    # Verify tiny finite tensors ([1e-38f, 0, ...]) stay finite across ALL 17 formats
    # (prevents subnormal FP8 scale reciprocal 1.0f/scale overflowing to +Inf/NaN!)
    tiny_src = np.zeros(32, dtype=np.float32)
    tiny_src[0] = np.float32(1.0e-38)
    tiny_dst = np.empty_like(tiny_src)
    for fmt in sorted(FMT_NAMES):
        tst = QuantStats()
        rc = lib.bcir_fp_quantize_array(
            tiny_src.ctypes.data_as(ct.POINTER(ct.c_float)),
            tiny_dst.ctypes.data_as(ct.POINTER(ct.c_float)),
            len(tiny_src),
            fmt,
            key,
            4040 + fmt,
            0,
            ct.byref(tst),
        )
        assert rc == 0 and int(tst.n_nonfinite) == 0, f"{FMT_NAMES[fmt]} failed tiny-tensor check: nf={tst.n_nonfinite}"
        assert np.all(np.isfinite(tiny_dst)), f"{FMT_NAMES[fmt]} produced nonfinite on [1e-38f, 0]: {tiny_dst[:4]}"
        assert np.all(tiny_dst[1:] == 0.0), f"{FMT_NAMES[fmt]} corrupted zeros on [1e-38f, 0]: {tiny_dst[:4]}"
        if fmt in (FMT_FP8_E4M3_RNE, FMT_FP8_E4M3_SR, FMT_FP8_E5M2_RNE):
            assert abs(float(tiny_dst[0]) - 1.0e-38) <= 2.0e-39, (
                f"{FMT_NAMES[fmt]} inaccurate on 1e-38f: got {tiny_dst[0]}"
            )

    return {
        "formats_verified": len(fmt_checks),
        "nonfinite_zero_block_formats_verified": len(FMT_NAMES),
        "tiny_1e38_formats_verified": len(FMT_NAMES),
        "bcirq8_extreme_finite_max_bound_ratio": round(float(big_st.max_bound_ratio), 6),
        "format_table": fmt_checks,
        "bf16_sr_unbiasedness": {
            "target_val": float(target_val),
            "n_draws": n_draws,
            "rne_bias": rne_bias,
            "sr_bias": sr_bias,
            "bias_reduction_x": round(abs(rne_bias) / max(1e-12, abs(sr_bias)), 1),
            "chunked_replay_bit_diffs": sr_replay_bit_diff,
        },
        "mxfp4_sr_unbiasedness": {
            "target_val": 1.18,
            "rne_bias": m4_rne_bias,
            "sr_bias": m4_sr_bias,
            "bias_reduction_x": round(abs(m4_rne_bias) / max(1e-12, abs(m4_sr_bias)), 1),
        },
    }


def _finite_diff_grad_check(m: FpModel, toks: np.ndarray, tgts: np.ndarray, is_gqa: int) -> Dict[str, Any]:
    """Central finite-difference verification of exact reverse-mode AD across ALL parameter roles
    (tok_emb, norm1, canon, GDN-2/MLA/GQA mixer weights & gates, MLP w1/w3/w2, norm2, final_norm, lm_head)."""
    pol = make_policy(FMT_FP32)
    w0 = m.copy_weights_out()
    # lr=0.0 computes exact analytic gradients into grad_bf16 without mutating weights
    srep = m.train_step(toks, tgts, 0.0, 0.0, 0.0, pol)
    ev0, _, _ = m.eval_seq(toks, tgts, pol)
    train_vs_eval_ce_diff = abs(srep["loss"] - ev0["ce"])
    assert train_vs_eval_ce_diff < 1e-6, f"train_step loss != eval CE: {srep['loss']} vs {ev0['ce']}"
    grads = m.copy_grads_out()

    # Enumerate representative indices from EVERY tensor group matching compute_layout
    d, L, h, ff = int(m.spec.d), int(m.spec.layers), int(m.spec.heads), int(m.spec.ff)
    dc, gr, V, kv_d = int(m.spec.mla_dc), int(m.spec.gate_rank), int(m.spec.vocab), int(m.spec.kv_heads) * (d // h)
    off = 0
    probes: List[tuple[str, int]] = []
    # tok_emb row actually visited by toks[0]
    probes.append(("tok_emb", off + int(toks[0] % V) * d + 3))
    off += V * d
    for l in range(L):
        is_mla = (is_gqa == 1) or (l % 4 == 3)
        if l in (0, L - 1):
            probes.append((f"L{l}.norm1", off + 5))
        off += d
        if l in (0, L - 1):
            probes.append((f"L{l}.norm2", off + 7))
        off += d
        if l in (0, L - 1):
            probes.append((f"L{l}.canon_tap0", off + 4 * 3 + 0))
            probes.append((f"L{l}.canon_tap1", off + 4 * 3 + 1))
        off += d * 4
        if is_gqa:
            if l == 0:
                probes.extend([
                    ("L0.gqa_wq", off + 13),
                    ("L0.gqa_wk", off + d * d + 17),
                    ("L0.gqa_wv", off + d * d + kv_d * d + 19),
                    ("L0.gqa_wo", off + d * d + 2 * kv_d * d + 23),
                ])
            off += 2 * d * d + 2 * kv_d * d
        elif is_mla:
            probes.extend([
                (f"L{l}.mla_wq", off + 11),
                (f"L{l}.mla_wd_kv", off + d * d + 13),
                (f"L{l}.mla_wu_k", off + d * d + dc * d + 17),
                (f"L{l}.mla_wu_v", off + d * d + dc * d + d * dc + 19),
                (f"L{l}.mla_wo", off + d * d + 3 * d * dc + 23),
                (f"L{l}.mla_wg1", off + 2 * d * d + 3 * d * dc + 29),
                (f"L{l}.mla_bg1", off + 3 * d * d + 3 * d * dc + 5),
            ])
            off += 3 * d * d + 3 * d * dc + d
        else:
            if l == 0:
                probes.extend([
                    ("L0.gdn_wq", off + 11),
                    ("L0.gdn_wk", off + d * d + 13),
                    ("L0.gdn_wv", off + 2 * d * d + 17),
                    ("L0.gdn_wo", off + 3 * d * d + 19),
                    ("L0.gdn_wa1", off + 4 * d * d + 23),
                    ("L0.gdn_wa2", off + 4 * d * d + gr * d + 5),
                    ("L0.gdn_wb1", off + 4 * d * d + gr * d + h * gr + 29),
                    ("L0.gdn_wb2", off + 4 * d * d + 2 * gr * d + h * gr + 7),
                ])
            off += 4 * d * d + 2 * gr * d + 2 * h * gr
        if l == 0:
            probes.extend([
                ("L0.mlp_w1", off + 31),
                ("L0.mlp_w3", off + ff * d + 37),
                ("L0.mlp_w2", off + 2 * ff * d + 41),
            ])
        off += 3 * ff * d
    probes.append(("final_norm", off + 9))
    off += d
    probes.append(("lm_head", off + int(tgts[0] % V) * d + 11))

    eps = 2.0e-3
    w_tmp = w0.copy()
    ana_vec: List[float] = []
    num_vec: List[float] = []
    max_rel_err = 0.0
    worst_name = ""
    for name, idx in probes:
        # Pick an index with nontrivial gradient near idx so relative error is well-conditioned
        best_i = idx
        best_g = abs(float(grads[idx]))
        for delta in range(0, min(64, len(grads) - idx)):
            gval = abs(float(grads[idx + delta]))
            if gval > best_g:
                best_g = gval
                best_i = idx + delta
        w_tmp[best_i] = np.float32(float(w0[best_i]) + eps)
        m.copy_weights_in(w_tmp)
        ev_p, _, _ = m.eval_seq(toks, tgts, pol, use_f64_ref=True)
        w_tmp[best_i] = np.float32(float(w0[best_i]) - eps)
        m.copy_weights_in(w_tmp)
        ev_m, _, _ = m.eval_seq(toks, tgts, pol, use_f64_ref=True)
        w_tmp[best_i] = w0[best_i]
        num_g = (ev_p["ce"] - ev_m["ce"]) / (2.0 * eps)
        ana_g = float(grads[best_i])
        ana_vec.append(ana_g)
        num_vec.append(num_g)
        denom = max(1e-5, abs(num_g), abs(ana_g))
        rel = abs(ana_g - num_g) / denom
        if rel > max_rel_err:
            max_rel_err = rel
            worst_name = f"{name}(ana={ana_g:.5e},num={num_g:.5e})"
    m.copy_weights_in(w0)

    a_arr = np.array(ana_vec, dtype=np.float64)
    n_arr = np.array(num_vec, dtype=np.float64)
    cos_sim = float(np.dot(a_arr, n_arr) / (np.linalg.norm(a_arr) * np.linalg.norm(n_arr) + 1e-18))
    assert cos_sim > 0.9995, f"Finite-diff grad cosine too low: {cos_sim} (worst={worst_name})"
    assert max_rel_err < 0.03, f"Finite-diff max rel err too high: {max_rel_err} ({worst_name})"
    return {
        "train_vs_eval_ce_diff": train_vs_eval_ce_diff,
        "n_role_probes": len(probes),
        "grad_cos_sim": round(cos_sim, 7),
        "grad_max_rel_err": round(max_rel_err, 5),
        "worst_probe": worst_name,
    }


def check_model_parity_and_determinism() -> Dict[str, Any]:
    toks = np.arange(32, dtype=np.uint32) % 64 + 32
    tgts = (toks + 1) % 256
    results: Dict[str, Any] = {}

    for label, is_gqa in [("Arch7d_Mini", 0), ("GQA_Mini", 1)]:
        sp1 = ModelSpec(d=128, layers=4, heads=4, kv_heads=2, ff=256, mla_dc=32, mla_dr=0, gate_rank=16, vocab=256, is_gqa=is_gqa, seed=7, threads=1)
        sp2 = ModelSpec(d=128, layers=4, heads=4, kv_heads=2, ff=256, mla_dc=32, mla_dr=0, gate_rank=16, vocab=256, is_gqa=is_gqa, seed=7, threads=2)
        pol = make_policy(FMT_FP32)
        with FpModel(sp1, alloc_train_state=1) as m1, FpModel(sp2, alloc_train_state=1) as m2:
            r1, l1, _ = m1.eval_seq(toks, tgts, pol, return_logits=True)
            r2, l2, _ = m2.eval_seq(toks, tgts, pol, return_logits=True)
            rf64, lf64, _ = m1.eval_seq(toks, tgts, pol, use_f64_ref=True, return_logits=True)
            assert l1 is not None and l2 is not None and lf64 is not None
            bit_diff_1t_2t = int(np.sum(l1.view(np.uint32) != l2.view(np.uint32)))
            assert bit_diff_1t_2t == 0, f"{label} 1T != 2T ({bit_diff_1t_2t} logits differ)"
            f64_div = logit_divergence(lf64, l1)
            assert f64_div["max_abs_logit"] < 1e-4, f"{label} FP32 vs FP64 drift too large: {f64_div}"

            # Central finite-difference verification of exact reverse-mode AD + train==eval CE parity
            fd_info = _finite_diff_grad_check(m1, toks[:12], tgts[:12], is_gqa)

            # Verify stateful packed FP32 decode matches bcir_fp_model_eval(FP32) on the exact prefix
            # AND that its actual allocated KV / recurrent caches match the atlas accessors byte-for-byte
            pd = m2.packed_decode_bench(toks[:16], 6, FMT_FP32)
            assert pd["max_logit_abs_diff"] < 1e-5 and pd["top1_match"] == 1, (
                f"{label} stateful packed FP32 != eval(FP32): {pd}"
            )
            assert pd["kv_cache_bytes_per_tok"] == m2.kv_bytes_per_tok, (
                f"{label} KV cache mismatch: actual={pd['kv_cache_bytes_per_tok']} vs atlas={m2.kv_bytes_per_tok}"
            )
            assert pd["rec_state_bytes"] == m2.rec_state_bytes, (
                f"{label} rec state mismatch: actual={pd['rec_state_bytes']} vs atlas={m2.rec_state_bytes}"
            )

            # Verify auxiliary weights (norms, Canon-AC, GDN wa1, MLA bg1, final_norm) are decoded from
            # packed storage rather than FP32 m->weights: start from exact BF16 weights everywhere, then
            # inject sub-BF16 perturbations (+0.0025 on 1.0f -> rounds back to 1.0f in BF16!) ONLY into
            # auxiliary tensors; packed BF16 decode MUST differ from FP32 eval.
            w_save_aux = m2.copy_weights_out()
            w_bf16_base = np.empty_like(w_save_aux)
            rc_q = get_lib().bcir_fp_quantize_array(
                w_save_aux.ctypes.data_as(ct.POINTER(ct.c_float)),
                w_bf16_base.ctypes.data_as(ct.POINTER(ct.c_float)),
                w_save_aux.size,
                FMT_BF16_RNE,
                None,
                0,
                0,
                None,
            )
            assert rc_q == 0
            d_m = sp2.d
            off_l0 = sp2.vocab * d_m
            w_aux_test = w_bf16_base.copy()
            w_aux_test[off_l0 : off_l0 + d_m] = np.float32(1.0025)  # L0.norm1
            if not is_gqa:
                off_wa1 = off_l0 + 2 * d_m + 4 * d_m + 4 * d_m * d_m
                w_aux_test[off_wa1 : off_wa1 + sp2.gate_rank * d_m] = np.float32(0.5012)  # L0.wa1
            m2.copy_weights_in(w_aux_test)
            pd_aux = m2.packed_decode_bench(toks[:16], 4, FMT_BF16_RNE)
            assert pd_aux["max_logit_abs_diff"] > 1e-4, (
                f"{label} packed BF16 decode leaked FP32 auxiliary weights: diff={pd_aux['max_logit_abs_diff']}"
            )
            if not is_gqa:
                w_wa1_only = w_bf16_base.copy()
                off_wa1 = off_l0 + 2 * d_m + 4 * d_m + 4 * d_m * d_m
                w_wa1_only[off_wa1 : off_wa1 + sp2.gate_rank * d_m] = np.float32(0.5012)
                m2.copy_weights_in(w_wa1_only)
                pd_wa1 = m2.packed_decode_bench(toks[:16], 4, FMT_BF16_RNE)
                assert pd_wa1["max_logit_abs_diff"] > 1e-5, (
                    f"{label} packed BF16 decode leaked FP32 GDN wa1 weights: diff={pd_wa1['max_logit_abs_diff']}"
                )
            m2.copy_weights_in(w_save_aux)

            # Check train step 1T == 2T determinism & loss decrease over 6 steps
            s1 = m1.train_step(toks, tgts, 5e-3, 0.0, 1.0, make_policy(FMT_FP32, master_mode=MASTER_FP32_KAHAN))
            s2 = m2.train_step(toks, tgts, 5e-3, 0.0, 1.0, make_policy(FMT_FP32, master_mode=MASTER_FP32_KAHAN))
            w1 = m1.copy_weights_out()
            w2 = m2.copy_weights_out()
            train_bit_diff = int(np.sum(w1.view(np.uint32) != w2.view(np.uint32)))
            assert train_bit_diff == 0, f"{label} train 1T != 2T ({train_bit_diff} weights)"

            # Check loss decreases on repeated batch over 6 steps
            loss0 = s1["loss"]
            loss_end = loss0
            for st in range(1, 7):
                sr = m1.train_step(toks, tgts, 8e-3, 0.0, 1.0, make_policy(FMT_BF16_SR, master_mode=MASTER_BF16_SR, step_index=st))
                loss_end = sr["loss"]
            assert math.isfinite(loss_end) and loss_end < loss0, f"{label} failed to descend: {loss0} -> {loss_end}"

            # Verify Kahan+AEDACI RMSNorm fallback triggers on 1e20f inputs in BOTH forward AND backward
            # (prevents xt[i]^2 FP32 overflow from producing NaN forward or silently zeroing norm gradients!)
            w_orig = m2.copy_weights_out()
            w_huge = w_orig.copy()
            w_huge[: sp2.vocab * sp2.d] = np.float32(1.0e20)
            m2.copy_weights_in(w_huge)
            pol_ka = make_policy(FMT_FP32, use_kahan_norm=1, aedaci_guard=1, aedaci_kappa_thresh=500.0)
            ev_ka, _, _ = m2.eval_seq(toks[:8], tgts[:8], pol_ka)
            assert math.isfinite(ev_ka["ce"]) and ev_ka["n_nonfinite"] == 0 and ev_ka["n_aedaci_escalations"] > 0, (
                f"{label} Kahan+AEDACI failed to guard 1e20f RMSNorm overflow: {ev_ka}"
            )
            sr_ka = m2.train_step(toks[:8], tgts[:8], 0.0, 0.0, 1.0, pol_ka)
            assert math.isfinite(sr_ka["loss"]) and sr_ka["n_nonfinite"] == 0, (
                f"{label} guarded 1e20f train_step failed: {sr_ka}"
            )
            g_ka = m2.copy_grads_out()
            l0_norm1_off = sp2.vocab * sp2.d
            fn_off = m2.n_params - sp2.vocab * sp2.d - sp2.d
            norm1_gmax = float(np.max(np.abs(g_ka[l0_norm1_off : l0_norm1_off + sp2.d])))
            fn_gmax = float(np.max(np.abs(g_ka[fn_off : fn_off + sp2.d])))
            assert np.all(np.isfinite(g_ka)) and fn_gmax > 1e-4 and norm1_gmax > 0.0, (
                f"{label} guarded 1e20f RMSNorm backward dropped norm gradients: norm1={norm1_gmax}, final_norm={fn_gmax}"
            )
            m2.copy_weights_in(w_orig)

            # Verify quantize_weights_by_role quantizes 100% of n_params (including auxiliary tensors)
            q_all = m2.quantize_weights_by_role(w_orig, make_policy(FMT_BF16_RNE))
            assert int(q_all["n_elems"]) == m2.n_params and int(q_all["n_nonfinite"]) == 0, (
                f"{label} quantize_weights_by_role param mismatch: {q_all['n_elems']} vs {m2.n_params}"
            )
            m2.copy_weights_in(w_orig)

            # Verify MPAT APT escalates grad_fmt and act_fmt when layer_fmts upgrades FP16 -> BF16 -> FP32
            pol_apt = make_policy(FMT_FP16_RNE, embed_fmt=FMT_FP32, act_fmt=FMT_FP16_RNE, grad_fmt=FMT_FP16_RNE, apt_enable=1)
            lfmts_fp32 = np.full(sp2.layers, FMT_FP32, dtype=np.int32)
            sr_esc = m2.train_step(toks[:8], tgts[:8], 0.0, 0.0, 1.0, pol_apt, layer_fmts=lfmts_fp32)
            assert sr_esc["n_overflow_clip"] == 0 and sr_esc["n_underflow_zero"] == 0 and sr_esc["n_subnormal"] == 0, (
                f"{label} APT-escalated FP32 layer still ran FP16 act/grad quantization: {sr_esc}"
            )

            results[label] = {
                "n_params": m1.n_params,
                "fwd_1t_2t_bit_diffs": bit_diff_1t_2t,
                "train_1t_2t_bit_diffs": train_bit_diff,
                "f64_vs_f32_max_abs_logit": f64_div["max_abs_logit"],
                "f64_vs_f32_ce_diff": abs(rf64["ce"] - r1["ce"]),
                "train_vs_eval_ce_diff": fd_info["train_vs_eval_ce_diff"],
                "finite_diff_grad_check": fd_info,
                "train_6step_loss_drop": round(loss0 - loss_end, 4),
                "packed_f32_vs_eval_max_logit_diff": pd["max_logit_abs_diff"],
                "packed_bf16_aux_weight_diff": round(float(pd_aux["max_logit_abs_diff"]), 6),
                "kv_cache_bytes_per_tok": pd["kv_cache_bytes_per_tok"],
                "rec_state_bytes": pd["rec_state_bytes"],
                "kahan_aedaci_1e20_escalations": int(ev_ka["n_aedaci_escalations"]),
                "kahan_aedaci_1e20_final_norm_gmax": round(fn_gmax, 6),
                "quantize_by_role_elems": int(q_all["n_elems"]),
                "apt_fp32_escalated_subnormals": int(sr_esc["n_subnormal"]),
            }
    return results


def check_clang23_asan_ubsan() -> Dict[str, Any]:
    driver_c = r'''
#include "bcir_fp400m_engine.h"
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>

int main(void) {
    float a[128], b[128], dst[128];
    for (int i = 0; i < 128; i++) {
        a[i] = (float)(i - 64) * 0.03125f;
        b[i] = (float)(64 - i) * 0.015625f;
    }
    uint32_t key[2] = {12345U, 67890U};
    for (int fmt = 0; fmt < BCIR_FP_FMT_COUNT; fmt++) {
        bcir_fp_quant_stats_t qs;
        assert(bcir_fp_quantize_array(a, dst, 128, fmt, key, (uint64_t)fmt, 0, &qs) == 0);
        assert(qs.n_nonfinite == 0);
    }
    double svid_gam = 0.0;
    assert(bcir_fp_comp1_svid_matrix(a, dst, 8, 16, 1, &svid_gam) == 0);
    assert(isfinite(svid_gam) && svid_gam > 0.0);
    bcir_fp_dot_report_t dr;
    assert(bcir_fp_dot_suite(a, b, 128, 100.0, 4, &dr) == 0);
    assert(isfinite(dr.exact_f64) && isfinite(dr.aedaci_guard_val));

    bcir_fp_wedge_report_t wr;
    assert(bcir_fp_wedge_guard_suite(256, 0.25, 1e6, 1e-3, 42, &wr) == 0);
    assert(wr.max_res_aedaci < wr.max_res_f32);

    bcir_fp_cgd_report_t cr;
    assert(bcir_fp_cgd_swamping_suite(1.0, 1e-4, 1000, 42, &cr) == 0);
    assert(cr.bf16_kahan_err < cr.bf16_rne_err);

    uint32_t toks[16], tgts[16];
    for (uint32_t i = 0; i < 16; i++) { toks[i] = 32 + i; tgts[i] = 33 + i; }

    for (uint32_t is_gqa = 0; is_gqa <= 1; is_gqa++) {
        bcir_fp_model_spec_t sp = {64, 4, 4, 2, 128, 32, 0, 16, 256, is_gqa, 11, 2};
        bcir_fp_model_t *m = bcir_fp_model_create(&sp, 1, BCIR_FP_OPT_ADAFACTOR_BF16);
        assert(m != NULL);
        bcir_fp_policy_t pol = {BCIR_FP_FMT_BF16_SR, BCIR_FP_FMT_MXFP8_E4M3, BCIR_FP_FMT_FP8_E4M3_RNE,
                                BCIR_FP_FMT_MXFP4_E2M1_SR, BCIR_FP_FMT_BF16_RNE, BCIR_FP_FMT_FP8_E5M2_RNE,
                                BCIR_FP_MASTER_BF16_KAHAN, BCIR_FP_OPT_ADAFACTOR_BF16, 1, 1, 1, 200.0,
                                {1U, 2U}, 0};
        bcir_fp_eval_report_t er;
        double lrms[4];
        assert(bcir_fp_model_eval(m, toks, tgts, 16, &pol, 0, NULL, lrms, &er) == 0);
        assert(isfinite(er.ce) && er.n_nonfinite == 0);
        assert(bcir_fp_model_eval(m, toks, tgts, 16, &pol, 1, NULL, lrms, &er) == 0);
        assert(isfinite(er.ce));

        int lfmts[4] = {BCIR_FP_FMT_FP16_RNE, BCIR_FP_FMT_FP16_RNE, BCIR_FP_FMT_FP16_RNE, BCIR_FP_FMT_FP16_RNE};
        bcir_fp_step_report_t sr;
        assert(bcir_fp_model_train_step(m, toks, tgts, 16, 1e-3, 0.0, 1.0, &pol, lfmts, &sr) == 0);
        assert(isfinite(sr.loss));

        uint64_t np = bcir_fp_model_n_params(m);
        float *w = (float *)malloc(np * sizeof(float));
        float *g = (float *)malloc(np * sizeof(float));
        assert(w != NULL && g != NULL);
        assert(bcir_fp_model_copy_weights_out(m, w, np) == 0);
        assert(bcir_fp_model_copy_grads_out(m, g, np) == 0);
        bcir_fp_quant_stats_t rqs;
        assert(bcir_fp_model_quantize_weights_by_role(m, w, &pol, &rqs) == 0);
        assert(rqs.n_elems == np && rqs.n_nonfinite == 0);
        double mib = 0, bpw = 0, gam = 0;
        assert(bcir_fp_model_apply_comp1_ptq(m, w, 1, 8, BCIR_FP_FMT_BCIRQ8, &mib, &bpw, &gam) == 0);
        assert(bcir_fp_model_apply_comp1_ptq(m, w, 0, 1, BCIR_FP_FMT_FP32, &mib, &bpw, &gam) == 0);
        assert(bcir_fp_model_copy_weights_in(m, w, np) == 0);
        free(w); free(g);

        int fmts[8] = {BCIR_FP_FMT_FP32, BCIR_FP_FMT_BF16_RNE, BCIR_FP_FMT_FP16_RNE,
                       BCIR_FP_FMT_FP8_E4M3_RNE, BCIR_FP_FMT_MXFP8_E4M3, BCIR_FP_FMT_MXINT8,
                       BCIR_FP_FMT_BCIRQ8, BCIR_FP_FMT_MXFP4_E2M1_RNE};
        for (int fi = 0; fi < 8; fi++) {
            bcir_fp_packed_decode_report_t pr;
            assert(bcir_fp_model_packed_decode_bench(m, toks, 16, 2, fmts[fi], &pr) == 0);
            if (fmts[fi] == BCIR_FP_FMT_FP32) assert(pr.max_logit_abs_diff < 1e-5 && pr.top1_match == 1);
        }
        double loc[4], lip[4], lms[4];
        assert(bcir_fp_model_layer_sensitivity(m, toks, 16, BCIR_FP_FMT_MXFP4_E2M1_RNE, loc, lip, lms) == 0);
        bcir_fp_model_destroy(m);
    }
    printf("CLANG23_ASAN_UBSAN_ALL_PASS\n");
    return 0;
}
'''
    with tempfile.TemporaryDirectory() as td:
        drv = Path(td) / "test_asan.c"
        exe = Path(td) / "test_asan"
        drv.write_text(driver_c, encoding="utf-8")
        cc_cmd = [
            "clang-23",
            "-std=c11",
            "-O2",
            "-g",
            "-mavx2",
            "-mfma",
            "-mf16c",
            "-ffp-contract=off",
            "-Wall",
            "-Wextra",
            "-Wpedantic",
            "-Werror",
            "-fsanitize=address,undefined",
            f"-I{BCIR_REPO / 'runtime' / 'c'}",
            f"-I{STUDY_DIR / 'src'}",
            str(drv),
            str(STUDY_DIR / "src" / "bcir_fp400m_engine.c"),
            str(BCIR_REPO / "runtime" / "c" / "bcir_rng.c"),
            "-lm",
            "-lpthread",
            "-o",
            str(exe),
        ]
        subprocess.run(cc_cmd, check=True)
        env = {"ASAN_OPTIONS": "detect_leaks=1", "UBSAN_OPTIONS": "print_stacktrace=1:halt_on_error=1"}
        res = subprocess.run([str(exe)], check=True, capture_output=True, text=True, env=env)
        assert "CLANG23_ASAN_UBSAN_ALL_PASS" in res.stdout
        clang_ver = subprocess.check_output(["clang-23", "--version"], text=True).splitlines()[0].strip()
        return {"compiler": clang_ver, "sanitizers": "ASan+LSan+UBSan", "status": "PASS", "output": res.stdout.strip()}


def main() -> None:
    t0 = time.perf_counter()
    print("=== STAGE 0 (GATE 0): FORMAT ORACLE, PHILOX-SR, PARITY & CLANG-23 ASAN+UBSAN ===")
    build_engine(force=True)
    fmt_res = check_formats_and_sr()
    print(
        f"  17/17 formats verified | BF16-SR bias cut {fmt_res['bf16_sr_unbiasedness']['bias_reduction_x']}x "
        f"(0 chunked bit diffs) | MXFP4-SR bias cut {fmt_res['mxfp4_sr_unbiasedness']['bias_reduction_x']}x"
    )
    par_res = check_model_parity_and_determinism()
    for k, v in par_res.items():
        fd = v["finite_diff_grad_check"]
        print(
            f"  {k:12s}: 1T==2T fwd={v['fwd_1t_2t_bit_diffs']} train={v['train_1t_2t_bit_diffs']} | "
            f"train==eval={v['train_vs_eval_ce_diff']:.1e} | FD-grad cos={fd['grad_cos_sim']:.6f} "
            f"max_rel={fd['grad_max_rel_err']:.4f} ({fd['n_role_probes']} roles) | "
            f"packed==eval={v['packed_f32_vs_eval_max_logit_diff']:.1e} | loss drop={v['train_6step_loss_drop']:.4f}"
        )
    san_res = check_clang23_asan_ubsan()
    print(f"  Sanitizer: {san_res['compiler']} ({san_res['sanitizers']}) -> {san_res['status']}")

    write_json(
        RESULTS_DIR / "stage0_gate0_verify.json",
        {
            "stage": "stage0_gate0_verify",
            "provenance": host_provenance(),
            "format_and_sr_verification": fmt_res,
            "model_parity_and_determinism": par_res,
            "clang23_asan_ubsan": san_res,
            "peak_rss_mib": round(peak_rss_mib(), 2),
            "wall_s": round(time.perf_counter() - t0, 2),
        },
    )
    print(f"Stage 0 Gate 0 ALL PASS in {time.perf_counter() - t0:.2f}s!")


if __name__ == "__main__":
    main()
