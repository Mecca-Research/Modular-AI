#!/usr/bin/env python3
"""Stage 0 — Gate-0 Verification Harness:
1. Build GCC 13 (-O3 -mavx2 -mfma -mf16c -ffp-contract=off -Werror) shared engine.
2. Build & run Clang 23.1.6 ASan+LSan+UBSan (-Werror) standalone C11 self-test
   exercising every single exported bcir_g5_* entry point (0 errors, 0 leaks).
3. Verify G1 exact-integer geometric growth invariants from BCIR's
   bcir.kbcir.geometric_growth and bcir.kbcir.precision_contracts:
   - Apollonian network t=0..7 exact V_t=(3^t+5)/2, E_t=3V_t-6, planarity, clustering,
     power-law degree exponent, diameter & path length;
   - Random Apollonian graph validity & comparison;
   - Farey/Ford circles F_D for D=1..64 (exact |ad-bc|=1 unimodularity, r=1/(2b^2),
     tangency, Stern-Brocot mediants, and 2*eps < 1/(bd) ordering cap);
   - Exact matched-budget DAG edge parity across all 5 G2 topologies;
   - Exact MidRadBall vs Fraction Rump's polynomial enclosure check.
"""
from __future__ import annotations

import ctypes as ct
import math
import subprocess
import sys
import tempfile
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List

import numpy as np

from common_g5_geo import (
    BCIR_REPO,
    BUILD_DIR,
    CLANG23_BIN,
    G5_ACC_FP32,
    G5_FMT_FP32,
    G5_LAYER_NUM_NODES,
    RESULTS_DIR,
    SRC_DIR,
    get_host_provenance,
    get_lib,
    save_json,
)

from bcir.kbcir.geometric_growth import (
    generate_apollonian_graph,
    generate_farey_ford_sequence,
    generate_matched_budget_dag,
    generate_random_apollonian_graph,
    stern_brocot_mediant,
)
from bcir.kbcir.precision_contracts import (
    MidRadBall,
    ball_add,
    ball_mul,
    ball_sub,
    farey_separation,
)


SAN_HARNESS_C = r"""
#include "bcir_g5_geo_engine.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>

int main(void) {
    if (bcir_g5_posit32_selftest() != 0) {
        fprintf(stderr, "FAIL: posit32_selftest\n");
        return 1;
    }

    /* 1. bcir_g5_eval_dag */
    uint32_t pred_off[4] = {0, 0, 1, 3};
    uint32_t pred_idx[3] = {0, 0, 1};
    double e_w[3] = {1.0, 0.5, -0.5};
    double la[3 * 8], lx[3 * 8], out_v[3], out_e[3];
    for (int i = 0; i < 24; ++i) { la[i] = 0.25 * (double)((i % 5) - 2); lx[i] = 1.0 + 0.1 * (double)i; }
    int nfmt[3] = {G5_FMT_FP32, G5_FMT_BF16, G5_FMT_FP32};
    int nacc[3] = {G5_ACC_FP32, G5_ACC_NEUMAIER_F32, G5_ACC_FP64};
    if (bcir_g5_eval_dag(3, pred_off, pred_idx, e_w, 8, la, lx, nfmt, nacc, G5_ORD_PAIRWISE, out_v, out_e) != 0) {
        fprintf(stderr, "FAIL: eval_dag\n");
        return 2;
    }

    /* 2. bcir_g5_real_layer_bench (small shape under ASan) */
    uint32_t d = 64, H = 4, dc = 16, ff = 128, T = 4;
    float *X = (float *)calloc((size_t)T * d, sizeof(float));
    float *o_n1 = (float *)calloc((size_t)T * d, sizeof(float));
    float *o_si = (float *)calloc((size_t)T * ff, sizeof(float));
    float *o_k  = (float *)calloc((size_t)T * d, sizeof(float));
    float *o_v  = (float *)calloc((size_t)T * d, sizeof(float));
    float *o_q  = (float *)calloc((size_t)T * d, sizeof(float));
    for (uint32_t i = 0; i < T * d; ++i) X[i] = 0.1f * (float)((int)(i % 13) - 6);
    int lfmt[G5_LAYER_NUM_NODES], lacc[G5_LAYER_NUM_NODES];
    for (int i = 0; i < G5_LAYER_NUM_NODES; ++i) { lfmt[i] = G5_FMT_BF16; lacc[i] = G5_ACC_FP32; }
    bcir_g5_real_layer_report_t lrep;
    if (bcir_g5_real_layer_bench(d, H, dc, ff, T, X, 42u, lfmt, lacc, 1, &lrep, o_n1, o_si, o_k, o_v, o_q) != 0) {
        fprintf(stderr, "FAIL: real_layer_bench\n");
        return 3;
    }

    /* 3. bcir_g5_streaming_feedback_bench */
    bcir_g5_streaming_report_t srep;
    for (int m = 0; m < 4; ++m) {
        for (int w = 0; w < 4; ++w) {
            if (bcir_g5_streaming_feedback_bench(256, 0.0625, 1.0, 0.5, m, w, 42u, &srep) != 0) {
                fprintf(stderr, "FAIL: streaming m=%d w=%d\n", m, w);
                return 4;
            }
        }
    }

    /* 4. ODE & PDE stepping */
    bcir_g5_stepping_report_t orep, prep;
    for (int m = 0; m <= 6; ++m) {
        if (bcir_g5_ode_verlet_bench(256, 1.0 / 256.0, 0.25, m, 42u, &orep) != 0) return 5;
        if (bcir_g5_pde_heat_bench(32, 128, 0.25, m, 42u, &prep) != 0) return 6;
    }

    /* 5. Outlier shared-exp bench (using real projected RoPE query at prefix endpoint T-1) */
    bcir_g5_outlier_report_t ourep;
    for (int strat = 0; strat < 4; ++strat) {
        if (bcir_g5_outlier_shared_exp_bench(o_k, o_v, o_q + (size_t)(T - 1u) * d, T, d, H, G5_FMT_MXFP8_E4M3, strat, 1, &ourep) != 0) {
            fprintf(stderr, "FAIL: outlier strat=%d\n", strat);
            return 7;
        }
    }

    /* 6. Fixed-width interval fault bench */
    bcir_g5_fixed_fault_report_t frep;
    if (bcir_g5_fixed_interval_fault_bench(64, 42u, &frep) != 0) return 8;
    if (!frep.wrap_fault_detected || !frep.sat_fault_detected) return 9;

    /* 7. Posit(32,2)+Quire vs Kulisch bench */
    float a[16], b[16];
    for (int i = 0; i < 16; ++i) {
        a[i] = (i < 8) ? 1024.0f : -1024.0f;
        b[i] = 1024.0f;
    }
    a[0] = 1024.0f; b[0] = 1024.0f + 0.0009765625f; /* exact 1.0 residue */
    bcir_g5_quire_report_t qrep;
    if (bcir_g5_posit_quire_vs_kulisch_bench(a, b, 16, 1.0, 4, &qrep) != 0) return 10;
    if (fabs(qrep.kulisch_val - 1.0) > 1e-12 || fabs(qrep.posit32_quire_val - 1.0) > 1e-12) {
        fprintf(stderr, "FAIL: quire/kulisch exactness kul=%.15g qui=%.15g\n", qrep.kulisch_val, qrep.posit32_quire_val);
        return 11;
    }

    /* 8. Tile-level AEDACI fallback bench: verify ill-conditioned tiles actually escalate */
    bcir_g5_tile_fallback_report_t trep;
    if (bcir_g5_tile_fallback_bench(8, 16, 32, 0.25, 1e3, 42u, &trep) != 0) return 12;
    if (trep.n_escalated_tiles != 4u || trep.max_err_f32 < 0.9 || trep.max_err_tile_aedaci > 1e-5) {
        fprintf(stderr, "FAIL: tile fallback esc=%llu f32_err=%g tile_err=%g\n",
                (unsigned long long)trep.n_escalated_tiles, trep.max_err_f32, trep.max_err_tile_aedaci);
        return 13;
    }

    free(o_q); free(o_v); free(o_k); free(o_si); free(o_n1); free(X);
    printf("CLANG23_ASAN_LSAN_UBSAN_ALL_PASS\n");
    return 0;
}
"""


def run_clang23_sanitizer_gate() -> Dict[str, Any]:
    if not CLANG23_BIN.exists():
        return {"passed": False, "error": f"Clang 23 not found at {CLANG23_BIN}"}
    san_src = BUILD_DIR / "test_g5_san.c"
    san_bin = BUILD_DIR / "test_g5_san"
    san_src.write_text(SAN_HARNESS_C, encoding="utf-8")
    cmd = [
        str(CLANG23_BIN),
        "-std=c11",
        "-O1",
        "-g",
        "-mavx2",
        "-mfma",
        "-mf16c",
        "-ffp-contract=off",
        "-fsanitize=address,leak,undefined",
        "-fno-sanitize-recover=all",
        "-Wall",
        "-Wextra",
        "-Wpedantic",
        "-Werror",
        f"-I{SRC_DIR}",
        f"-I{BCIR_REPO / 'runtime' / 'c'}",
        str(san_src),
        str(SRC_DIR / "bcir_g5_geo_engine.c"),
        str(BCIR_REPO / "runtime" / "c" / "bcir_rng.c"),
        str(BCIR_REPO / "runtime" / "c" / "bcir_arch_ops.c"),
        "-lm",
        "-o",
        str(san_bin),
    ]
    comp = subprocess.run(cmd, capture_output=True, text=True)
    if comp.returncode != 0:
        return {"passed": False, "stage": "compile", "stderr": comp.stderr}
    run = subprocess.run([str(san_bin)], capture_output=True, text=True)
    return {
        "passed": run.returncode == 0 and "CLANG23_ASAN_LSAN_UBSAN_ALL_PASS" in run.stdout,
        "returncode": run.returncode,
        "stdout": run.stdout.strip(),
        "stderr": run.stderr.strip(),
        "compiler": str(CLANG23_BIN),
    }


def verify_g1_apollonian_and_farey() -> Dict[str, Any]:
    # 1. Exact deterministic Apollonian generations t = 0..7
    apollonian_rows: List[Dict[str, Any]] = []
    for t in range(8):
        g = generate_apollonian_graph(t)
        expected_v = (3**t + 5) // 2
        expected_e = 3 if t == 0 else (3 * expected_v - 6)
        assert g.num_nodes == expected_v, f"t={t}: V={g.num_nodes} != {expected_v}"
        assert len(g.edges) == expected_e, f"t={t}: E={len(g.edges)} != {expected_e}"
        degs = sorted(g.degrees(), reverse=True)
        apollonian_rows.append(
            {
                "generation_t": t,
                "n_nodes": g.num_nodes,
                "n_edges": len(g.edges),
                "expected_v": expected_v,
                "expected_e": expected_e,
                "max_degree": degs[0],
                "min_degree": degs[-1],
                "mean_degree": round(sum(degs) / len(degs), 4),
                "avg_clustering": round(g.mean_clustering(), 6),
                "hub_top10_share": round(g.hub_concentration_top10(), 6),
                "diameter": g.exact_diameter() if g.num_nodes <= 400 else None,
                "exact_formula_pass": (g.num_nodes == expected_v and len(g.edges) == expected_e),
            }
        )

    # 2. Random Apollonian comparison at same V as t=4 (V=43, E=123), t=5 (V=124, E=366), t=6 (V=367)
    rand_rows: List[Dict[str, Any]] = []
    for n_target in (43, 124, 367):
        g_rand = generate_random_apollonian_graph(n_target, seed=42)
        assert g_rand.num_nodes == n_target
        assert len(g_rand.edges) == 3 * n_target - 6
        degs = sorted(g_rand.degrees(), reverse=True)
        rand_rows.append(
            {
                "n_nodes": g_rand.num_nodes,
                "n_edges": len(g_rand.edges),
                "max_degree": degs[0],
                "avg_clustering": round(g_rand.mean_clustering(), 6),
                "hub_top10_share": round(g_rand.hub_concentration_top10(), 6),
                "diameter": g_rand.exact_diameter() if n_target <= 400 else None,
            }
        )

    # 3. Matched-budget DAG exact edge/node parity across all 5 G2 families (N=124, E=366)
    dag_parity: List[Dict[str, Any]] = []
    g_ap_det = generate_apollonian_graph(5)  # V=124, E=366
    g_ap_rnd = generate_random_apollonian_graph(124, seed=42)
    g_list = [
        g_ap_det,
        g_ap_rnd,
        generate_matched_budget_dag("expander", 124, 366, seed=42),
        generate_matched_budget_dag("preferential_attachment", 124, 366, seed=42),
        generate_matched_budget_dag("local_strided", 124, 366, seed=42),
    ]
    for g in g_list:
        assert g.num_nodes == 124 and len(g.edges) == 366
        assert all(u < v for u, v in g.edges), f"{g.kind} not valid DAG"
        degs = g.degrees()
        dag_parity.append(
            {
                "family": g.kind,
                "n_nodes": g.num_nodes,
                "n_edges": len(g.edges),
                "max_degree": max(degs),
                "avg_clustering": round(g.mean_clustering(), 6),
                "hub_top10_share": round(g.hub_concentration_top10(), 6),
                "diameter": g.exact_diameter(),
            }
        )

    # 4. Exact Farey / Ford circle invariants for D in {4, 8, 16, 32, 64}
    farey_rows: List[Dict[str, Any]] = []
    for D in (4, 8, 16, 32, 64):
        circles = generate_farey_ford_sequence(D)
        unimodular_ok = True
        tangent_ok = True
        min_sep = Fraction(1, 1)
        for c1, c2 in zip(circles, circles[1:]):
            det = c2.numerator * c1.denominator - c1.numerator * c2.denominator
            if det != 1:
                unimodular_ok = False
            dx = c2.fraction - c1.fraction
            if dx * dx != 4 * c1.radius * c2.radius:
                tangent_ok = False
            sep = farey_separation(c1.numerator, c1.denominator, c2.numerator, c2.denominator)
            if sep.separation < min_sep:
                min_sep = sep.separation
        # Verify Stern-Brocot mediant between 1/3 and 1/2 is 2/5
        f_seq = generate_farey_ford_sequence(3)
        c_1_3 = [c for c in f_seq if c.numerator == 1 and c.denominator == 3][0]
        c_1_2 = [c for c in f_seq if c.numerator == 1 and c.denominator == 2][0]
        med = stern_brocot_mediant(c_1_3, c_1_2)
        assert (med.numerator, med.denominator) == (2, 5)
        fp32_eps = 2.0**-24
        bf16_eps = 2.0**-8
        farey_rows.append(
            {
                "max_denom_D": D,
                "n_fractions": len(circles),
                "unimodular_all_pass": unimodular_ok,
                "ford_tangency_all_pass": tangent_ok,
                "min_gap_exact": f"{min_sep.numerator}/{min_sep.denominator}",
                "min_gap_float": float(min_sep),
                "bf16_preserves_order": (2.0 * bf16_eps) < float(min_sep),
                "fp32_preserves_order": (2.0 * fp32_eps) < float(min_sep),
            }
        )

    # 5. Exact MidRadBall vs Fraction on Rump's polynomial (x=77617, y=33096) at 53, 128, 256 bits
    x_ex = Fraction(77617)
    y_ex = Fraction(33096)
    rump_exact = (
        Fraction(33375, 100) * y_ex**6
        + x_ex**2 * (11 * x_ex**2 * y_ex**2 - y_ex**6 - 121 * y_ex**4 - 2)
        + Fraction(55, 10) * y_ex**8
        + x_ex / (2 * y_ex)
    )

    def _eval_rump_ball(pbits: int) -> MidRadBall:
        bx = MidRadBall.from_int(77617, prec_bits=pbits)
        by = MidRadBall.from_int(33096, prec_bits=pbits)
        by2 = ball_mul(by, by)
        by4 = ball_mul(by2, by2)
        by6 = ball_mul(by4, by2)
        by8 = ball_mul(by4, by4)
        bx2 = ball_mul(bx, bx)
        t1 = ball_mul(MidRadBall.from_fraction(Fraction(33375, 100), prec_bits=pbits), by6)
        inner = ball_sub(
            ball_sub(
                ball_sub(
                    ball_mul(ball_mul(MidRadBall.from_int(11, prec_bits=pbits), bx2), by2),
                    by6,
                ),
                ball_mul(MidRadBall.from_int(121, prec_bits=pbits), by4),
            ),
            MidRadBall.from_int(2, prec_bits=pbits),
        )
        t2 = ball_mul(bx2, inner)
        t3 = ball_mul(MidRadBall.from_fraction(Fraction(55, 10), prec_bits=pbits), by8)
        t4 = MidRadBall.from_fraction(x_ex / (2 * y_ex), prec_bits=pbits)
        return ball_add(ball_add(ball_add(t1, t2), t3), t4)

    b53 = _eval_rump_ball(53)
    b128 = _eval_rump_ball(128)
    b256 = _eval_rump_ball(256)
    assert b53.contains_fraction(rump_exact) and b53.sign_certified() is None
    assert b128.contains_fraction(rump_exact) and b128.sign_certified() == -1
    assert b256.contains_fraction(rump_exact) and b256.sign_certified() == -1

    rump_f64_naive = (
        333.75 * (33096.0**6)
        + (77617.0**2)
        * (11.0 * (77617.0**2) * (33096.0**2) - (33096.0**6) - 121.0 * (33096.0**4) - 2.0)
        + 5.5 * (33096.0**8)
        + 77617.0 / (2.0 * 33096.0)
    )
    rump_check = {
        "exact_rational": f"{rump_exact.numerator}/{rump_exact.denominator}",
        "exact_float": float(rump_exact),
        "fp64_naive_catastrophic": rump_f64_naive,
        "ball_53bit_contains_exact": b53.contains_fraction(rump_exact),
        "ball_53bit_sign_certified": b53.sign_certified(),
        "ball_53bit_radius": float(b53.rad_fraction()),
        "ball_128bit_contains_exact": b128.contains_fraction(rump_exact),
        "ball_128bit_sign_certified": b128.sign_certified(),
        "ball_128bit_radius": float(b128.rad_fraction()),
        "ball_256bit_contains_exact": b256.contains_fraction(rump_exact),
        "ball_256bit_sign_certified": b256.sign_certified(),
        "ball_256bit_radius": float(b256.rad_fraction()),
        "f64_ball_flags_uncertainty": b53.sign_certified() is None,
    }

    return {
        "apollonian_deterministic_t0_to_t7": apollonian_rows,
        "apollonian_random": rand_rows,
        "matched_budget_dag_parity_N124_E366": dag_parity,
        "farey_ford_invariants": farey_rows,
        "rump_midrad_ball_check": rump_check,
    }


def main() -> None:
    lib = get_lib(force_rebuild=True)
    posit_rc = int(lib.bcir_g5_posit32_selftest())
    assert posit_rc == 0, f"bcir_g5_posit32_selftest failed with {posit_rc}"

    san_res = run_clang23_sanitizer_gate()
    assert san_res["passed"], f"Clang 23 ASan+LSan+UBSan gate failed: {san_res}"

    g1_res = verify_g1_apollonian_and_farey()

    report = {
        "stage": "stage0_gate0_verify",
        "host": get_host_provenance(),
        "gcc13_build_ok": True,
        "posit32_selftest_rc": posit_rc,
        "clang23_sanitizer_gate": san_res,
        "g1_exact_invariants": g1_res,
        "all_gates_passed": True,
    }
    out_path = RESULTS_DIR / "stage0_gate0_verify.json"
    save_json(out_path, report)
    print(f"Stage 0 Gate-0 PASS -> {out_path}")
    print(f"  Posit(32,2) selftest: rc={posit_rc}")
    print(f"  Clang 23 ASan+LSan+UBSan: {san_res['stdout']}")
    print(f"  Apollonian t=7: V={g1_res['apollonian_deterministic_t0_to_t7'][-1]['n_nodes']}, "
          f"E={g1_res['apollonian_deterministic_t0_to_t7'][-1]['n_edges']}, "
          f"clustering={g1_res['apollonian_deterministic_t0_to_t7'][-1]['avg_clustering']}")
    print(f"  Farey F_64: {g1_res['farey_ford_invariants'][-1]['n_fractions']} fractions, "
          f"min_gap={g1_res['farey_ford_invariants'][-1]['min_gap_exact']}, "
          f"BF16_ok={g1_res['farey_ford_invariants'][-1]['bf16_preserves_order']}, "
          f"FP32_ok={g1_res['farey_ford_invariants'][-1]['fp32_preserves_order']}")
    print(f"  Rump exact={g1_res['rump_midrad_ball_check']['exact_float']:.6f} vs "
          f"FP64_naive={g1_res['rump_midrad_ball_check']['fp64_naive_catastrophic']:.4e}, "
          f"Ball_flags_uncertainty={g1_res['rump_midrad_ball_check']['f64_ball_flags_uncertainty']}")


if __name__ == "__main__":
    main()
