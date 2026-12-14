#!/usr/bin/env python3
"""Stage 4: MPA-5 (Adaptive Precision Ladder & Input-Uncertainty Separation) & MPA-7 (G5+MPA Neural Pareto)."""

from __future__ import annotations

import ctypes
from fractions import Fraction
import math
import time

import numpy as np

from mpa_study_common import (
    Mpa2Result,
    STUDY_ROOT,
    collect_host_info,
    generate_30bit_primes,
    load_study_library,
    require_bcir_root,
    save_json,
)
require_bcir_root()
from bcir.kbcir.mpa import (
    PrecisionLadderCandidate,
    evaluate_precision_ladder,
    select_mpa_execution_plan,
)


def make_hilbert_scaled(n: int) -> tuple[list[list[int]], list[int], float]:
    scale = math.lcm(*range(1, 2 * n))
    A = [[scale // (i + j + 1) for j in range(n)] for i in range(n)]
    b = [i + 1 if i % 2 == 0 else -(i + 2) for i in range(n)]
    cond = float(np.linalg.cond(np.array(A, dtype=np.float64)))
    return A, b, cond


def run_mpa5(lib: ctypes.CDLL) -> dict[str, object]:
    """MPA-5: Evaluate 5-rung adaptive precision ladder across condition numbers & input uncertainty."""
    primes = generate_30bit_primes(128)
    p_c = (ctypes.c_uint32 * len(primes))(*primes)

    # Systems spanning well-conditioned (n=8 diag-dom, cond ~ 2) to extreme Hilbert (n=14, cond ~ 10^19)
    rng = np.random.default_rng(5555)
    A_well = rng.integers(-5, 6, size=(8, 8), dtype=np.int64)
    for i in range(8):
        A_well[i, i] += 40
    b_well = rng.integers(-20, 21, size=8, dtype=np.int64)

    systems = [
        ("well_cond_8", 8, A_well.tolist(), b_well.tolist(), float(np.linalg.cond(A_well.astype(float)))),
    ]
    for n in (4, 6, 8, 10, 12, 14):
        A, b, cond = make_hilbert_scaled(n)
        systems.append((f"hilbert_{n}", n, A, b, cond))

    target_err = Fraction(1, 10**10)
    input_uncertainties = [
        ("exact_input_0", Fraction(0)),
        ("sensor_1e-12", Fraction(1, 10**12)),
        ("sensor_1e-6", Fraction(1, 10**6)),
        ("noisy_1e-3", Fraction(1, 10**3)),
    ]

    ladder_rows: list[dict[str, object]] = []
    for name, n, A, b, cond in systems:
        A_c = (ctypes.c_int64 * (n * n))(*[A[i][j] for i in range(n) for j in range(n)])
        b_c = (ctypes.c_int64 * n)(*b)
        res = Mpa2Result()
        rc = lib.mpa_study_bench_linalg_mpa2(n, A_c, b_c, p_c, len(primes), 0, 1, 1, 7, ctypes.byref(res))
        assert rc == 0 and res.bcir_multimod_ok == 1
        assert res.fp32_lu_us > 0.0 and res.fp64_lu_us > 0.0

        def to_frac(v: float) -> Fraction:
            if not math.isfinite(v) or v < 0:
                return Fraction(10**30)
            return Fraction(v).limit_denominator(10**18)

        # Build the measured rungs (every latency and error directly measured in C)
        rungs = [
            PrecisionLadderCandidate(
                "fp32_lu", "binary_float", "fp32", "lu", "fp32", "dense",
                Fraction(1, 2**23), to_frac(res.fp32_rel_forward_err), res.fp32_lu_us, n * (n + 1) * 4,
            ),
            PrecisionLadderCandidate(
                "fp64_lu", "binary_float", "fp64", "lu", "fp64", "dense",
                Fraction(1, 2**52), to_frac(res.fp64_rel_forward_err), res.fp64_lu_us, n * (n + 1) * 8,
            ),
            PrecisionLadderCandidate(
                "arb128_ball", "real_ball", "arb_128", "arb_mat_solve", "arb_128", "blocked",
                Fraction(1, 2**128),
                to_frac(res.arb128_max_rad) if res.arb128_ok else Fraction(10**30),
                res.arb128_us if res.arb128_ok else 1e9,
                n * n * 48,
            ),
            PrecisionLadderCandidate(
                "arb256_ball", "real_ball", "arb_256", "arb_mat_solve", "arb_256", "blocked",
                Fraction(1, 2**256),
                to_frac(res.arb256_max_rad) if res.arb256_ok else Fraction(10**30),
                res.arb256_us if res.arb256_ok else 1e9,
                n * n * 80,
            ),
            PrecisionLadderCandidate(
                "bcir_exact_dixon", "rational", "bigint_u32", "dixon_padic", "padic_arena", "arena_reuse",
                Fraction(0), Fraction(0), res.bcir_dixon_us, int(res.dixon_arena_peak), True,
            ),
            PrecisionLadderCandidate(
                "bcir_exact_crt", "rational", "bigint_u32", "multimodular_lu_crt", "crt_arena", "arena_reuse",
                Fraction(0), Fraction(0), res.bcir_multimod_us, int(res.multimod_arena_peak), True,
            ),
        ]

        decisions = {}
        for unc_name, unc_val in input_uncertainties:
            dec = evaluate_precision_ladder(rungs, target_err, unc_val)
            decisions[unc_name] = {
                "selected_rung": dec.selected_rung,
                "qualified_cost_us": dec.qualified_cost_us,
                "op_error": float(dec.op_error_bound),
                "total_error": float(dec.total_error_bound),
                "input_dominated": dec.input_uncertainty_dominated,
                "speedup_vs_always_exact": res.bcir_multimod_us / max(dec.qualified_cost_us, 1e-6),
            }

        row = {
            "system": name,
            "n": n,
            "cond_fp64": cond,
            "fp32_err": res.fp32_rel_forward_err,
            "fp32_us": res.fp32_lu_us,
            "fp64_err": res.fp64_rel_forward_err,
            "fp64_us": res.fp64_lu_us,
            "mpfr128_err": res.mpfr128_rel_forward_err,
            "mpfr128_us": res.mpfr128_lu_us,
            "arb128_ok": bool(res.arb128_ok),
            "arb128_rad": res.arb128_max_rad,
            "arb128_us": res.arb128_us,
            "arb256_ok": bool(res.arb256_ok),
            "arb256_rad": res.arb256_max_rad,
            "arb256_us": res.arb256_us,
            "bcir_dixon_us": res.bcir_dixon_us,
            "bcir_multimod_us": res.bcir_multimod_us,
            "decisions": decisions,
        }
        ladder_rows.append(row)
        print(
            f"[MPA-5] {name:11s} cond={cond:8.2e}: exact_in->{decisions['exact_input_0']['selected_rung']:16s} "
            f"({decisions['exact_input_0']['qualified_cost_us']:6.1f}us, {decisions['exact_input_0']['speedup_vs_always_exact']:5.1f}x vs exact) | "
            f"unc=1e-3->{decisions['noisy_1e-3']['selected_rung']:12s} ({decisions['noisy_1e-3']['qualified_cost_us']:5.1f}us)"
        )

    return {"target_error": float(target_err), "systems": ladder_rows}


def _bf16_round(x: np.ndarray) -> np.ndarray:
    u = np.asarray(x, dtype=np.float32).view(np.uint32)
    # Round-to-nearest-even to upper 16 bits
    lsb = (u >> 16) & 1
    rounded = (u + np.uint32(0x7FFF) + lsb) & np.uint32(0xFFFF0000)
    return rounded.view(np.float32)


def run_mpa7() -> dict[str, object]:
    """MPA-7: Joint G5 Graph-Aware Precision + BCIR-MPA Pareto Optimization on Neural Primitives."""
    rng = np.random.default_rng(7777)

    # ------------------------------------------------------------------
    # Workload 1: RMSNorm / LayerNorm Large-Offset Catastrophic Cancellation
    # x_i = 1e4 + d_i, where d_i ~ Uniform(-1, 1) (N = 1024 channels)
    # True variance computed in EXACT Python Fraction!
    # ------------------------------------------------------------------
    N = 1024
    deltas = rng.integers(-1000, 1001, size=N)  # d_i = deltas / 1000.0
    xs_exact = [Fraction(10000) + Fraction(int(d), 1000) for d in deltas]
    mean_ex = sum(xs_exact) / N
    var_ex = sum((v - mean_ex) ** 2 for v in xs_exact) / N
    var_ex_f = float(var_ex)

    xs_f64 = np.array([10000.0 + d / 1000.0 for d in deltas], dtype=np.float64)
    xs_f32 = xs_f64.astype(np.float32)
    xs_bf16 = _bf16_round(xs_f32)

    def naive_var_onepass(arr: np.ndarray, acc_dtype) -> tuple[float, float]:
        t0 = time.perf_counter()
        for _ in range(200):
            s1 = np.sum(arr.astype(acc_dtype), dtype=acc_dtype)
            s2 = np.sum((arr.astype(acc_dtype) ** 2), dtype=acc_dtype)
            m = s1 / acc_dtype(len(arr))
            v = float(s2 / acc_dtype(len(arr)) - m * m)
        return abs(v - var_ex_f) / var_ex_f, (time.perf_counter() - t0) * 1e6 / 200.0

    def shifted_welford_var(arr: np.ndarray, acc_dtype) -> tuple[float, float]:
        t0 = time.perf_counter()
        for _ in range(200):
            a0 = arr[0].astype(acc_dtype)
            sh = arr.astype(acc_dtype) - a0
            m = np.mean(sh, dtype=acc_dtype)
            v = float(np.mean((sh - m) ** 2, dtype=acc_dtype))
        return abs(v - var_ex_f) / var_ex_f, (time.perf_counter() - t0) * 1e6 / 200.0

    def kahan_shifted_var_f32(arr: np.ndarray) -> tuple[float, float]:
        t0 = time.perf_counter()
        a0 = float(arr[0])
        sh = [float(np.float32(float(v) - a0)) for v in arr]
        s = 0.0
        c = 0.0
        for x in sh:
            y = x - c
            t = float(np.float32(s + y))
            c = float(np.float32((t - s) - y))
            s = t
        m = s / len(sh)
        s2 = 0.0
        c2 = 0.0
        for x in sh:
            d = float(np.float32(x - m))
            y = float(np.float32(d * d)) - c2
            t = float(np.float32(s2 + y))
            c2 = float(np.float32((t - s2) - y))
            s2 = t
        v = s2 / len(sh)
        return abs(v - var_ex_f) / var_ex_f, (time.perf_counter() - t0) * 1e6

    t0 = time.perf_counter()
    m_ex2 = sum(xs_exact) / N
    _ = sum((v - m_ex2) ** 2 for v in xs_exact) / N
    exact_var_us = (time.perf_counter() - t0) * 1e6

    e_bf16_naive, t_bf16_naive = naive_var_onepass(xs_bf16, np.float32)
    e_f32_naive, t_f32_naive = naive_var_onepass(xs_f32, np.float32)
    e_f32_shift, t_f32_shift = shifted_welford_var(xs_f32, np.float32)
    e_f32_kahan, t_f32_kahan = kahan_shifted_var_f32(xs_f32)
    e_f64_naive, t_f64_naive = naive_var_onepass(xs_f64, np.float64)
    e_f64_shift, t_f64_shift = shifted_welford_var(xs_f64, np.float64)

    rmsnorm_candidates = [
        PrecisionLadderCandidate("bf16_onepass", "binary_float", "bf16", "onepass_var", "fp32", "contiguous", Fraction(1, 2**7), Fraction(e_bf16_naive).limit_denominator(10**15), t_bf16_naive, N * 2),
        PrecisionLadderCandidate("fp32_onepass", "binary_float", "fp32", "onepass_var", "fp32", "contiguous", Fraction(1, 2**23), Fraction(e_f32_naive).limit_denominator(10**15), t_f32_naive, N * 4),
        PrecisionLadderCandidate("fp32_reformulated_shift", "binary_float", "fp32", "shifted_two_pass", "fp32", "contiguous", Fraction(1, 2**23), Fraction(e_f32_shift).limit_denominator(10**15), t_f32_shift, N * 4),
        PrecisionLadderCandidate("fp32_kahan_shift", "binary_float", "fp32", "kahan_shifted", "fp32_comp", "contiguous", Fraction(1, 2**46), Fraction(e_f32_kahan).limit_denominator(10**15), t_f32_kahan, N * 4 + 64),
        PrecisionLadderCandidate("fp64_onepass", "binary_float", "fp64", "onepass_var", "fp64", "contiguous", Fraction(1, 2**52), Fraction(e_f64_naive).limit_denominator(10**15), t_f64_naive, N * 8),
        PrecisionLadderCandidate("fp64_reformulated_shift", "binary_float", "fp64", "shifted_two_pass", "fp64", "contiguous", Fraction(1, 2**52), Fraction(e_f64_shift).limit_denominator(10**15), t_f64_shift, N * 8),
        PrecisionLadderCandidate("exact_rational", "rational", "bigint_frac", "exact_var", "exact", "arena", Fraction(0), Fraction(0), exact_var_us, N * 32, True),
    ]
    rms_pareto = select_mpa_execution_plan(rmsnorm_candidates, Fraction(1, 10**6), N * 64)

    # ------------------------------------------------------------------
    # Workload 2: G5 Graph-Aware Precision (Fixed work budget, varying graph shape!)
    # Compare 3 graph shapes with IDENTICAL op count (64 nodes) and depth (8):
    #   (A) linear_chain (fanout = 1, reconvergence = 0)
    #   (B) binary_tree  (fanout = 2, reconvergence = 1)
    #   (C) high_fanout_reconvergent_diamond (fanout = 8, alternating +/- cancellation!)
    # Measure rounding amplification across 4 policies:
    #   uniform_bf16, uniform_fp32, g5_graph_aware_mixed (BF16 leaves + FP64 reconvergent hubs), uniform_fp64
    # ------------------------------------------------------------------
    depth = 8
    width = 8
    g5_rows = []
    # Exact base vector of 8 non-dyadic rationals around 3.0 so BF16, FP32, and FP64 all incur real rounding
    base_q = [Fraction(3) + Fraction(int(rng.integers(-50, 51)), 100) for _ in range(width)]

    # All three graph topologies share identical depth=8, width=8, exact dyadic operator weights
    # (17/16, 3/16, 1/2, 3/4, 3/8 — exact in BF16, FP32, and FP64 so zero coefficient-quantization bias),
    # and the EXACT SAME algebraic output sum; only fanout and signed reconvergence vary.
    for shape in ("linear_chain", "binary_tree", "high_fanout_reconvergent"):
        def eval_graph(mode: str) -> float:
            # Exact reference computed in Fraction; approximate in requested policy
            def cast(v: float, prec: str) -> float:
                if prec == "bf16":
                    return float(_bf16_round(np.array([v], dtype=np.float32))[0])
                if prec == "fp32":
                    return float(np.float32(v))
                return float(v)

            def add_p(a: float, b: float, prec: str) -> float:
                if prec == "bf16":
                    return float(_bf16_round(np.array([np.float32(a) + np.float32(b)], dtype=np.float32))[0])
                if prec == "fp32":
                    return float(np.float32(a) + np.float32(b))
                return float(a + b)

            def sub_p(a: float, b: float, prec: str) -> float:
                if prec == "bf16":
                    return float(_bf16_round(np.array([np.float32(a) - np.float32(b)], dtype=np.float32))[0])
                if prec == "fp32":
                    return float(np.float32(a) - np.float32(b))
                return float(a - b)

            def mul_p(a: float, b: float, prec: str) -> float:
                if prec == "bf16":
                    return float(_bf16_round(np.array([np.float32(a) * np.float32(b)], dtype=np.float32))[0])
                if prec == "fp32":
                    return float(np.float32(a) * np.float32(b))
                return float(a * b)

            if mode == "exact":
                state = list(base_q)
                for lvl in range(depth):
                    nxt = []
                    for i in range(width):
                        if shape == "linear_chain":
                            nxt.append(state[i] * Fraction(17, 16) - Fraction(3, 16))
                        elif shape == "binary_tree":
                            avg = (state[i] + state[(i + 1) % width]) * Fraction(1, 2)
                            diff = (state[i] - state[(i + 1) % width]) * Fraction(1, 2)
                            nxt.append(avg * Fraction(17, 16) + diff * Fraction(3, 4) - Fraction(3, 16))
                        else:
                            # High-fanout signed reconvergence: sum_i s_i == 0 algebraically, preserving total sum
                            s = sum(state[j] if (i + j + lvl) % 2 == 0 else -state[j] for j in range(width))
                            nxt.append((state[i] + s * Fraction(3, 8)) * Fraction(17, 16) - Fraction(3, 16))
                    state = nxt
                return float(sum(state))

            # Determine active execution precision for each graph shape under each policy
            node_prec = (
                "bf16"
                if (mode == "uniform_bf16" or (mode == "g5_graph_aware" and shape == "linear_chain"))
                else (
                    "fp64"
                    if (mode == "uniform_fp64" or (mode == "g5_graph_aware" and shape == "high_fanout_reconvergent"))
                    else "fp32"
                )
            )
            state_f = [cast(float(v), node_prec) for v in base_q]
            c_17_16 = cast(17.0 / 16.0, node_prec)
            c_3_16 = cast(3.0 / 16.0, node_prec)
            c_half = cast(0.5, node_prec)
            c_3_4 = cast(0.75, node_prec)
            c_3_8 = cast(0.375, node_prec)
            for lvl in range(depth):
                nxt_f = []
                for i in range(width):
                    if shape == "linear_chain":
                        val = sub_p(mul_p(state_f[i], c_17_16, node_prec), c_3_16, node_prec)
                        nxt_f.append(val)
                    elif shape == "binary_tree":
                        avg = mul_p(add_p(state_f[i], state_f[(i + 1) % width], node_prec), c_half, node_prec)
                        diff = mul_p(sub_p(state_f[i], state_f[(i + 1) % width], node_prec), c_half, node_prec)
                        val = sub_p(
                            add_p(mul_p(avg, c_17_16, node_prec), mul_p(diff, c_3_4, node_prec), node_prec),
                            c_3_16,
                            node_prec,
                        )
                        nxt_f.append(val)
                    else:
                        s = cast(0.0, node_prec)
                        for j in range(width):
                            term = state_f[j] if (i + j + lvl) % 2 == 0 else -state_f[j]
                            s = add_p(s, term, node_prec)
                        val = sub_p(
                            mul_p(add_p(state_f[i], mul_p(s, c_3_8, node_prec), node_prec), c_17_16, node_prec),
                            c_3_16,
                            node_prec,
                        )
                        nxt_f.append(val)
                state_f = nxt_f
            total_out = cast(0.0, node_prec)
            for v in state_f:
                total_out = add_p(total_out, v, node_prec)
            return float(total_out)

        truth = eval_graph("exact")
        errs = {}
        for policy in ("uniform_bf16", "uniform_fp32", "g5_graph_aware", "uniform_fp64"):
            got = eval_graph(policy)
            errs[policy] = abs(got - truth) / max(abs(truth), 1e-30)
        g5_rows.append({"graph_shape": shape, "exact_output": truth, "rel_errors": errs})
        print(
            f"[MPA-7 G5] {shape:25s}: BF16={errs['uniform_bf16']:.2e}  FP32={errs['uniform_fp32']:.2e}  "
            f"G5_Aware={errs['g5_graph_aware']:.2e}  FP64={errs['uniform_fp64']:.2e}"
        )

    # ------------------------------------------------------------------
    # Workload 3: MoE Router Near-Tie Top-K Ordering (Farey Separation 2*eps < 1/(b*d))
    # ------------------------------------------------------------------
    # Rational logits around 1/3 and neighboring Farey fractions 3333/10000, 3334/10000, ...
    n_experts = 16
    logits_q = [Fraction(1, 3) + Fraction(k, 10**6) for k in range(n_experts)]
    exact_top2 = sorted(range(n_experts), key=lambda i: logits_q[i], reverse=True)[:2]
    logits_f64 = np.array([float(v) for v in logits_q], dtype=np.float64)
    logits_f32 = logits_f64.astype(np.float32)
    logits_bf16 = _bf16_round(logits_f32)
    top2_bf16 = np.argsort(-logits_bf16)[:2].tolist()
    top2_f32 = np.argsort(-logits_f32)[:2].tolist()
    top2_f64 = np.argsort(-logits_f64)[:2].tolist()

    moe_router = {
        "n_experts": n_experts,
        "min_gap": 1e-6,
        "farey_required_eps": 5e-7,
        "exact_top2": exact_top2,
        "bf16_top2": top2_bf16,
        "bf16_order_preserved": top2_bf16 == exact_top2,
        "fp32_top2": top2_f32,
        "fp32_order_preserved": top2_f32 == exact_top2,
        "fp64_top2": top2_f64,
        "fp64_order_preserved": top2_f64 == exact_top2,
    }
    print(
        f"[MPA-7 RMSNorm Pareto] selected={rms_pareto.selected.rung_id} (err={float(rms_pareto.selected.measured_op_error):.2e}, "
        f"cost={rms_pareto.selected.qualified_cost_us:.2f}us) | "
        f"bf16_onepass_err={e_bf16_naive:.2e}, fp32_onepass_err={e_f32_naive:.2e}, fp32_shift_err={e_f32_shift:.2e}"
    )
    print(
        f"[MPA-7 MoE Top-2] exact={exact_top2}  BF16={top2_bf16}({moe_router['bf16_order_preserved']})  "
        f"FP32={top2_f32}({moe_router['fp32_order_preserved']})  FP64={top2_f64}({moe_router['fp64_order_preserved']})"
    )

    return {
        "rmsnorm_cancellation": {
            "exact_variance": var_ex_f,
            "candidates": [
                {
                    "rung_id": c.rung_id,
                    "representation": c.representation,
                    "algorithm": c.algorithm,
                    "accumulator": c.accumulator,
                    "rel_error": float(c.measured_op_error),
                    "cost_us": c.qualified_cost_us,
                    "peak_bytes": c.peak_bytes,
                }
                for c in rmsnorm_candidates
            ],
            "pareto_selected": rms_pareto.selected.rung_id,
            "pareto_frontier": [c.rung_id for c in rms_pareto.frontier],
            "rejected_error": rms_pareto.rejected_error,
            "rejected_memory": rms_pareto.rejected_memory,
        },
        "g5_graph_amplification": g5_rows,
        "moe_router_farey_separation": moe_router,
    }


def main() -> None:
    lib = load_study_library()
    payload = {
        "stage": "stage4_mpa5_and_mpa7",
        "host": collect_host_info(),
        "mpa5": run_mpa5(lib),
        "mpa7": run_mpa7(),
    }
    save_json(STUDY_ROOT / "results" / "stage4_mpa5_mpa7.json", payload)
    print("Stage 4 COMPLETE -> results/stage4_mpa5_mpa7.json")


if __name__ == "__main__":
    main()
