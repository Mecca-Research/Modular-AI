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

    return {
        "formats_verified": len(fmt_checks),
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

            # Check train step 1T == 2T determinism & loss decrease over 5 steps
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

            # Verify packed FP32 decode matches exact FP32
            pd = m2.packed_decode_bench(toks[:16], 4, FMT_FP32)
            assert pd["max_logit_abs_diff"] == 0.0 and pd["top1_match"] == 1

            results[label] = {
                "n_params": m1.n_params,
                "fwd_1t_2t_bit_diffs": bit_diff_1t_2t,
                "train_1t_2t_bit_diffs": train_bit_diff,
                "f64_vs_f32_max_abs_logit": f64_div["max_abs_logit"],
                "f64_vs_f32_ce_diff": abs(rf64["ce"] - r1["ce"]),
                "train_6step_loss_drop": round(loss0 - loss_end, 4),
                "packed_f32_exact_diff": pd["max_logit_abs_diff"],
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
        assert(w != NULL);
        assert(bcir_fp_model_copy_weights_out(m, w, np) == 0);
        double mib = 0, bpw = 0, gam = 0;
        assert(bcir_fp_model_apply_comp1_ptq(m, w, 1, 8, &mib, &bpw, &gam) == 0);
        assert(bcir_fp_model_copy_weights_in(m, w, np) == 0);
        free(w);

        int fmts[5] = {BCIR_FP_FMT_FP32, BCIR_FP_FMT_BF16_RNE, BCIR_FP_FMT_FP16_RNE, BCIR_FP_FMT_BCIRQ8, BCIR_FP_FMT_MXFP4_E2M1_RNE};
        for (int fi = 0; fi < 5; fi++) {
            bcir_fp_packed_decode_report_t pr;
            assert(bcir_fp_model_packed_decode_bench(m, toks, 16, 2, fmts[fi], &pr) == 0);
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
        print(
            f"  {k:12s}: 1T==2T fwd={v['fwd_1t_2t_bit_diffs']} train={v['train_1t_2t_bit_diffs']} | "
            f"FP64 vs FP32 max_logit={v['f64_vs_f32_max_abs_logit']:.2e} | loss drop={v['train_6step_loss_drop']:.4f}"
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
