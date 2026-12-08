#!/usr/bin/env python3
"""Stage 2 — Open Precision Gaps N1–N5:
  N1: Stateful Error Feedback for Streaming Values (Det_RNE, Philox_SR, EF_Unclamped, EF_AntiWindup)
  N2: Long-Horizon Scientific Stepping (100k-step Symplectic Verlet ODE + 20k-step 1D Heat PDE)
  N3: Outlier Handling for Shared-Exponent Activations & Real-Prefill MLA KV (T=512, 1024, 2048)
  N4: Verified Reference & Fallback Paths:
      - N4A: Native C11 fixed-width integer interval fault injection + BCIR contract check
      - N4B: Exact-int MidRadBall vs Fraction vs FP32/FP64 (Rump + kappa=10^2..10^14)
      - N4C: Bit-exact C11 Posit(32, es=2) + 512-bit Quire vs 1024-bit IEEE-FP32 Kulisch
      - N4D: Tile-Level AEDACI Fallback Crossover Frontier (tile_size x ill_frac)
  N5: Reformulate Before Widening Witness Tables (coords, timestamps, uncertainty, Delta(q))
"""
from __future__ import annotations

import ctypes as ct
import math
import time
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List

import numpy as np

from common_g5_geo import (
    G5_FMT_MXFP4_E2M1,
    G5_FMT_MXFP6_E2M3,
    G5_FMT_MXFP8_E4M3,
    G5_FMT_MXINT8,
    G5_FMT_NAMES,
    FixedFaultReport,
    OutlierReport,
    QuireReport,
    RESULTS_DIR,
    SteppingReport,
    StreamingReport,
    TileFallbackReport,
    get_host_provenance,
    get_lib,
    save_json,
    struct_to_dict,
)

from bcir.kbcir.precision_contracts import (
    ErrorBound,
    FixedWidthInterval,
    MidRadBall,
    ball_dot,
    fixed_width_dot_overflow_check,
    ieee_ulp_spacing,
    modular_discriminant_cancellation_rewrite,
    timestamp_resolution_contract,
    uncertainty_dominated_cutoff,
)


def run_n1_streaming_feedback(lib: ct.CDLL) -> Dict[str, Any]:
    modes = {0: "Det_RNE", 1: "Philox_SR", 2: "EF_Unclamped", 3: "EF_AntiWindup"}
    workloads = {0: "sub_lsb_drift", 1: "laplace_tail", 2: "clipping_overload", 3: "restart_replay"}
    n_steps = 20_000
    q_step = 0.0625  # 2^-4 (exact dyadic)
    clip_lim = 1.0
    aw_max = 0.5 * q_step * 4.0  # bounded anti-windup cap = 2 LSBs (0.125)

    out: Dict[str, Any] = {}
    for w_id, w_name in workloads.items():
        w_res: Dict[str, Any] = {}
        for m_id, m_name in modes.items():
            seeds = [42, 137, 271, 509, 997] if m_id == 1 else [42]
            runs: List[Dict[str, Any]] = []
            for sd in seeds:
                rep = StreamingReport()
                rc = lib.bcir_g5_streaming_feedback_bench(
                    n_steps, q_step, clip_lim, aw_max, m_id, w_id, sd, ct.byref(rep)
                )
                assert rc == 0
                runs.append(struct_to_dict(rep))
            if len(runs) == 1:
                w_res[m_name] = runs[0]
            else:
                agg: Dict[str, Any] = {"n_seeds": len(runs)}
                for k in runs[0]:
                    vals = [float(r[k]) for r in runs]
                    agg[k] = float(np.mean(vals))
                    agg[f"{k}_std"] = float(np.std(vals, ddof=1))
                w_res[m_name] = agg
        out[w_name] = w_res
    # Periodic stateless-restart check (restarts every 17 steps on sub_lsb_drift, non-commensurate with 0.21):
    # Proves saving/restoring residual state yields bounded error vs dropping residual at checkpoints leaks huge bias!
    q = q_step
    x_const = 0.21 * q  # sub-LSB positive drift
    r_stateful = 0.0
    r_stateless = 0.0
    cum_stateful = 0.0
    cum_stateless = 0.0
    restart_int = 17
    for t in range(n_steps):
        if t > 0 and (t % restart_int == 0):
            r_stateless = 0.0  # simulate checkpoint restart WITHOUT persisting EF residual
        u1 = x_const + r_stateful
        y1 = round(u1 / q) * q
        r_stateful = max(-aw_max, min(aw_max, u1 - y1))
        cum_stateful += (y1 - x_const)
        u2 = x_const + r_stateless
        y2 = round(u2 / q) * q
        r_stateless = max(-aw_max, min(aw_max, u2 - y2))
        cum_stateless += (y2 - x_const)
    out["periodic_checkpoint_restart"] = {
        "n_steps": n_steps,
        "restart_interval": restart_int,
        "n_restarts": (n_steps - 1) // restart_int,
        "stateful_cum_err": cum_stateful,
        "stateless_reset_cum_err": cum_stateless,
        "bias_leak_ratio": abs(cum_stateless) / max(abs(cum_stateful), 1e-12),
    }
    return out


def run_n2_scientific_stepping(lib: ct.CDLL) -> Dict[str, Any]:
    solver_names = {
        0: "FP64_Ref",
        1: "FP32_RNE",
        2: "FP16_RNE",
        3: "FP16_SR",
        4: "BF16_RNE",
        5: "BF16_SR",
        6: "BF16_Kahan",
    }
    sr_modes = {3, 5}
    sr_seeds = [42, 137, 271, 509, 997]

    ode_configs = [
        ("harmonic_dt_2m10_100k", 100_000, 2.0**-10, 0.0),
        ("harmonic_dt_2m12_100k", 100_000, 2.0**-12, 0.0),
        ("duffing_beta05_dt_2m10_100k", 100_000, 2.0**-10, 0.5),
    ]
    ode_res: Dict[str, Any] = {}
    for cfg_name, steps, dt, beta in ode_configs:
        c_out: Dict[str, Any] = {}
        for m_id, m_name in solver_names.items():
            seeds = sr_seeds if m_id in sr_modes else [42]
            runs: List[Dict[str, Any]] = []
            for sd in seeds:
                rep = SteppingReport()
                rc = lib.bcir_g5_ode_verlet_bench(steps, dt, beta, m_id, sd, ct.byref(rep))
                assert rc == 0
                runs.append(struct_to_dict(rep))
            if len(runs) == 1:
                c_out[m_name] = runs[0]
            else:
                agg: Dict[str, Any] = {"n_seeds": len(runs)}
                for k in runs[0]:
                    vals = [float(r[k]) for r in runs]
                    agg[k] = float(np.mean(vals))
                    agg[f"{k}_std"] = float(np.std(vals, ddof=1))
                c_out[m_name] = agg
        ode_res[cfg_name] = c_out

    # 1D Heat / Diffusion PDE: M=128, 20,000 steps, r=0.25
    pde_res: Dict[str, Any] = {}
    for m_id, m_name in solver_names.items():
        seeds = sr_seeds if m_id in sr_modes else [42]
        runs = []
        for sd in seeds:
            rep = SteppingReport()
            rc = lib.bcir_g5_pde_heat_bench(128, 20_000, 0.25, m_id, sd, ct.byref(rep))
            assert rc == 0
            runs.append(struct_to_dict(rep))
        if len(runs) == 1:
            pde_res[m_name] = runs[0]
        else:
            agg = {"n_seeds": len(runs)}
            for k in runs[0]:
                vals = [float(r[k]) for r in runs]
                agg[k] = float(np.mean(vals))
                agg[f"{k}_std"] = float(np.std(vals, ddof=1))
            pde_res[m_name] = agg

    return {"ode_verlet": ode_res, "pde_heat_M128_20k": pde_res}


def run_n3_outlier_shared_exp(lib: ct.CDLL) -> Dict[str, Any]:
    tdir = Path("/tmp/bcir_g5_tensors")
    act_norm1 = np.ascontiguousarray(np.load(tdir / "act_norm1_T2048.npy"), dtype=np.float32)
    act_silu = np.ascontiguousarray(np.load(tdir / "act_silu_T2048.npy"), dtype=np.float32)
    mla_k = np.ascontiguousarray(np.load(tdir / "mla_k_T2048.npy"), dtype=np.float32)
    mla_v = np.ascontiguousarray(np.load(tdir / "mla_v_T2048.npy"), dtype=np.float32)
    mla_q = np.ascontiguousarray(np.load(tdir / "mla_q_T2048.npy"), dtype=np.float32)

    mx_fmts = [G5_FMT_MXFP8_E4M3, G5_FMT_MXINT8, G5_FMT_MXFP6_E2M3, G5_FMT_MXFP4_E2M1]
    strats = {
        0: "Plain_Block32",
        1: "Outlier_Split_1p56pct",
        2: "Outlier_Split_3p12pct",
        3: "Hadamard_FWHT",
    }

    def _bench_tensor(
        tk: np.ndarray,
        tv: np.ndarray | None,
        q: np.ndarray | None,
        heads: int,
        is_kv: int,
    ) -> Dict[str, Any]:
        T, d = tk.shape
        out_f: Dict[str, Any] = {}
        for fmt in mx_fmts:
            f_name = G5_FMT_NAMES[fmt]
            s_res: Dict[str, Any] = {}
            for sid, sname in strats.items():
                reps_list = []
                for _ in range(3):
                    rep = OutlierReport()
                    rc = lib.bcir_g5_outlier_shared_exp_bench(
                        tk.ctypes.data_as(ct.POINTER(ct.c_float)),
                        tv.ctypes.data_as(ct.POINTER(ct.c_float)) if tv is not None else None,
                        q.ctypes.data_as(ct.POINTER(ct.c_float)) if q is not None else None,
                        T,
                        d,
                        heads,
                        fmt,
                        sid,
                        is_kv,
                        ct.byref(rep),
                    )
                    assert rc == 0
                    reps_list.append(struct_to_dict(rep))
                med = dict(reps_list[0])
                med["encode_decode_us"] = float(np.median([r["encode_decode_us"] for r in reps_list]))
                med["total_pipeline_us"] = float(np.median([r["total_pipeline_us"] for r in reps_list]))
                s_res[sname] = med
            out_f[f_name] = s_res
        return out_f

    out: Dict[str, Any] = {
        "act_norm1_T512_d768": _bench_tensor(np.ascontiguousarray(act_norm1[:512]), None, None, 12, 0),
        "act_silu_T512_ff2048": _bench_tensor(np.ascontiguousarray(act_silu[:512]), None, None, 12, 0),
    }
    for T_kv in (512, 1024, 2048):
        out[f"mla_kv_T{T_kv}_d768"] = _bench_tensor(
            np.ascontiguousarray(mla_k[:T_kv]),
            np.ascontiguousarray(mla_v[:T_kv]),
            np.ascontiguousarray(mla_q[T_kv - 1], dtype=np.float32),
            12,
            1,
        )
    return out


def run_n4_reference_and_fallbacks(lib: ct.CDLL) -> Dict[str, Any]:
    # N4A: Native C11 fixed-width signed integer fault injection + BCIR Python contract check
    frep = FixedFaultReport()
    assert lib.bcir_g5_fixed_interval_fault_bench(256, 42, ct.byref(frep)) == 0
    n4a_c = struct_to_dict(frep)

    from bcir.kbcir.precision_contracts import PrecisionContractError, ball_add, ball_mul
    iv_a = FixedWidthInterval(-120, 120, 8)
    iv_b = FixedWidthInterval(-120, 120, 8)
    i16_rejected = False
    try:
        fixed_width_dot_overflow_check(iv_a, iv_b, count=16, accumulator_bits=16)
    except PrecisionContractError:
        i16_rejected = True
    chk_i32 = fixed_width_dot_overflow_check(iv_a, iv_b, count=16, accumulator_bits=32)
    n4a_py = {
        "i16_overflow_rejected_by_contract": i16_rejected,
        "i32_certified_lo": chk_i32.lo,
        "i32_certified_hi": chk_i32.hi,
        "i32_bits": chk_i32.bits,
    }

    # N4B: Exact-int MidRadBall vs Exact Fraction vs FP32/FP64 across kappa = 10^2 .. 10^16
    # Use SAME catastrophic ordering for ALL methods (big positive -> fine signal -> big negative)
    n4b_rows: List[Dict[str, Any]] = []
    for log_k in (2, 4, 6, 8, 10, 12, 14, 16):
        p_exp = int(round(log_k * math.log2(10.0) / 2.0))
        big = Fraction(1 << p_exp)
        n_len = 32
        a_f = [big if i % 2 == 0 else -big for i in range(n_len - 2)] + [Fraction(1), Fraction(1, 4)]
        b_f = [big for _ in range(n_len - 2)] + [Fraction(1), Fraction(1)]
        order_idx = [0] + [n_len - 2, n_len - 1] + list(range(1, n_len - 2))
        a_ord = [a_f[i] for i in order_idx]
        b_ord = [b_f[i] for i in order_idx]
        exact_val = sum(x * y for x, y in zip(a_ord, b_ord))
        cond_est = float(sum(abs(x * y) for x, y in zip(a_ord, b_ord)) / abs(exact_val))

        t0 = time.perf_counter_ns()
        for _ in range(20):
            _ = sum(x * y for x, y in zip(a_ord, b_ord))
        us_frac = (time.perf_counter_ns() - t0) / 20_000.0

        ball_stats: Dict[str, Any] = {}
        for pbits in (53, 128, 256):
            ba = [MidRadBall.from_fraction(x, prec_bits=pbits) for x in a_ord]
            bb = [MidRadBall.from_fraction(y, prec_bits=pbits) for y in b_ord]
            t0 = time.perf_counter_ns()
            for _ in range(20):
                bd = ball_dot(ba, bb)
            us_ball = (time.perf_counter_ns() - t0) / 20_000.0
            ball_stats[f"ball_{pbits}"] = {
                "contains_exact": bd.contains_fraction(exact_val),
                "sign_certified": bd.sign_certified(),
                "radius": float(bd.rad_fraction()),
                "us_per_dot": round(us_ball, 2),
            }

        a32 = np.array([float(x) for x in a_ord], dtype=np.float32)
        b32 = np.array([float(y) for y in b_ord], dtype=np.float32)
        s32 = np.float32(0.0)
        for x32, y32 in zip(a32, b32):
            s32 = np.float32(s32 + np.float32(x32 * y32))
        s64 = 0.0
        for x, y in zip(a_ord, b_ord):
            s64 += float(x) * float(y)

        n4b_rows.append(
            {
                "target_log10_kappa": log_k,
                "actual_kappa": cond_est,
                "exact_val": float(exact_val),
                "fp32_rel_err": abs(float(s32) - float(exact_val)) / abs(float(exact_val)),
                "fp64_rel_err": abs(s64 - float(exact_val)) / abs(float(exact_val)),
                "fraction_us_per_dot": round(us_frac, 2),
                **ball_stats,
            }
        )

    # N4B-2: Non-dyadic rational denominator blowup (iterated logistic map x_{n+1} = 3.75 * x_n * (1 - x_n)
    # starting from x_0 = 1/3): exact Fraction bit-length doubles every step (2^k bits!), while 128-bit MidRadBall
    # stays O(1) bit-width and beats Fraction decisively once k >= 12!
    blowup_rows = []
    for depth in (6, 10, 14):
        r_f = Fraction(15, 4)
        t0 = time.perf_counter_ns()
        xf = Fraction(1, 3)
        for _ in range(depth):
            xf = r_f * xf * (Fraction(1) - xf)
        us_f = (time.perf_counter_ns() - t0) / 1000.0
        den_bits = xf.denominator.bit_length()

        r_b = MidRadBall.from_fraction(r_f, prec_bits=128)
        one_b = MidRadBall.from_int(1, prec_bits=128)
        t0 = time.perf_counter_ns()
        xb = MidRadBall.from_fraction(Fraction(1, 3), prec_bits=128)
        for _ in range(depth):
            xb = ball_mul(ball_mul(r_b, xb), ball_add(one_b, MidRadBall(-xb.mid_m, xb.mid_e, xb.rad_m, xb.rad_e, xb.prec_bits)))
        us_b = (time.perf_counter_ns() - t0) / 1000.0
        blowup_rows.append(
            {
                "depth": depth,
                "fraction_denom_bits": den_bits,
                "fraction_us": round(us_f, 2),
                "ball_128_us": round(us_b, 2),
                "ball_contains_exact": xb.contains_fraction(xf),
                "ball_radius": float(xb.rad_fraction()),
                "speedup_ball_vs_fraction": round(us_f / max(us_b, 1e-6), 2),
            }
        )

    # N4C: Bit-exact C11 Posit(32, es=2) + 512-bit Quire vs 1024-bit IEEE-FP32 Kulisch across kappa=10^0..10^15
    n4c_rows: List[Dict[str, Any]] = []
    n_vec = 256
    for log_k in (0, 3, 6, 9, 12, 15):
        p_exp = int(round(log_k * math.log2(10.0) / 2.0))
        big_f = float(1 << p_exp) if log_k > 0 else 1.0
        a_arr = np.zeros(n_vec, dtype=np.float32)
        b_arr = np.zeros(n_vec, dtype=np.float32)
        half = (n_vec - 16) // 2
        a_arr[:half] = big_f
        b_arr[:half] = big_f
        for i in range(16):
            a_arr[half + i] = np.float32(0.25 if (i % 2 == 0) else 0.125)
            b_arr[half + i] = np.float32(0.5 if (i % 2 == 0) else 0.25)
        a_arr[half + 16 :] = -big_f
        b_arr[half + 16 :] = big_f

        exact_q = float(sum(Fraction(float(x)) * Fraction(float(y)) for x, y in zip(a_arr, b_arr)))
        actual_k = float(sum(abs(Fraction(float(x)) * Fraction(float(y))) for x, y in zip(a_arr, b_arr)) / abs(Fraction(exact_q)))

        qrep = QuireReport()
        rc = lib.bcir_g5_posit_quire_vs_kulisch_bench(
            a_arr.ctypes.data_as(ct.POINTER(ct.c_float)),
            b_arr.ctypes.data_as(ct.POINTER(ct.c_float)),
            n_vec,
            exact_q,
            200,
            ct.byref(qrep),
        )
        assert rc == 0
        row = struct_to_dict(qrep)
        row["target_log10_kappa"] = log_k
        row["actual_kappa"] = actual_k
        n4c_rows.append(row)

    # N4D: Tile-Level AEDACI Fallback Crossover Frontier (tile_size x ill_frac)
    tile_sizes = [1, 4, 16, 32, 64, 128]
    ill_fracs = [0.0, 0.01, 0.05, 0.10, 0.25, 0.50, 1.0]
    n4d_rows: List[Dict[str, Any]] = []
    for ts in tile_sizes:
        n_tiles = max(100, 4096 // ts)
        for p_ill in ill_fracs:
            trep = TileFallbackReport()
            rc = lib.bcir_g5_tile_fallback_bench(ts, n_tiles, 128, p_ill, 1e3, 42, ct.byref(trep))
            assert rc == 0
            row = struct_to_dict(trep)
            if p_ill == 0.0:
                assert row["n_escalated_tiles"] == 0, f"Unexpected escalation at p_ill=0: {row}"
            else:
                expected_ill = n_tiles if p_ill >= 1.0 else max(1, int(round(p_ill * n_tiles)))
                assert row["n_escalated_tiles"] == expected_ill, (
                    f"Tile-AEDACI escalation mismatch for ts={ts}, p_ill={p_ill}: "
                    f"got {row['n_escalated_tiles']} != expected {expected_ill}"
                )
                assert row["max_err_f32"] > 0.9, f"Expected FP32 catastrophic failure at p_ill={p_ill}: {row}"
            assert row["max_err_tile_aedaci"] < 1e-5, f"Tile-AEDACI failed accuracy: {row}"
            n4d_rows.append(row)

    # Derived measured crossover against exact Kulisch fallback (using measured 128-elem FP32 guard & Kulisch costs)
    kul_128_ns = float(np.median([r["ns_per_elem_kulisch"] for r in n4c_rows])) * 128.0
    guard_128_ns = float(np.median([r["ns_per_dot_tile_aedaci"] for r in n4d_rows if r["ill_frac"] == 0.0]))
    kul_proj = [
        {
            "ill_frac": pf,
            "always_kulisch_ns": round(kul_128_ns, 1),
            "tile_aedaci_to_kulisch_ns": round(guard_128_ns + pf * kul_128_ns, 1),
            "speedup_vs_always_kulisch": round(kul_128_ns / (guard_128_ns + pf * kul_128_ns), 2),
        }
        for pf in ill_fracs
    ]

    return {
        "n4a_fixed_width_fault_c11": n4a_c,
        "n4a_fixed_width_contract_py": n4a_py,
        "n4b_midrad_ball_vs_fraction": n4b_rows,
        "n4b_rational_denominator_blowup": blowup_rows,
        "n4c_posit_quire_vs_kulisch": n4c_rows,
        "n4d_tile_aedaci_crossover": n4d_rows,
        "n4d_tile_aedaci_vs_kulisch_derived": kul_proj,
    }


def run_n5_reformulate_before_widening() -> Dict[str, Any]:
    # 1. Large coordinates vs local origin
    coord_global = ieee_ulp_spacing(6_400_000, "FP32")
    coord_global_64 = ieee_ulp_spacing(6_400_000, "FP64")
    coord_local = ieee_ulp_spacing(100, "FP32")
    coords = {
        "global_6400km_fp32_ulp_m": float(coord_global),
        "global_6400km_fp32_resolves_1cm": coord_global <= Fraction(1, 100),
        "global_6400km_fp64_ulp_m": float(coord_global_64),
        "local_100m_fp32_ulp_m": float(coord_local),
        "local_100m_fp32_resolves_1cm": coord_local <= Fraction(1, 100),
        "local_origin_gain_factor": float(coord_global / coord_local),
    }

    # 2. Unix timestamps at 1.8e9 s across resolutions
    ts_rows = []
    for label, step in [
        ("1_second", Fraction(1)),
        ("1_millisecond", Fraction(1, 1000)),
        ("1_microsecond", Fraction(1, 1_000_000)),
        ("1_nanosecond", Fraction(1, 1_000_000_000)),
    ]:
        dec = timestamp_resolution_contract(1_800_000_000, step)
        ts_rows.append(
            {
                "resolution": label,
                "required_step_s": float(dec.required_step),
                "fp32_spacing_s": float(dec.fp32_spacing) if dec.fp32_spacing is not None else None,
                "fp64_spacing_s": float(dec.fp64_spacing) if dec.fp64_spacing is not None else None,
                "fp32_sufficient": dec.fp32_sufficient,
                "fp64_sufficient": dec.fp64_sufficient,
                "recommendation": dec.recommended_representation,
            }
        )

    # 3. Dominant input uncertainty cutoffs (GPS +-3 m, observable universe pi digits)
    gps_fp32 = uncertainty_dominated_cutoff(
        ErrorBound(Fraction(3), "m"), ErrorBound(coord_local, "m"), dominance_ratio=10
    )
    gps_global_fp32 = uncertainty_dominated_cutoff(
        ErrorBound(Fraction(3), "m"), ErrorBound(coord_global, "m"), dominance_ratio=10
    )
    pi_15_digits = uncertainty_dominated_cutoff(
        ErrorBound(Fraction(1, 10**6), "rel"), ErrorBound(Fraction(1, 10**15), "rel"), dominance_ratio=10
    )
    cutoffs = {
        "gps_3m_vs_local_fp32": {
            "stop_widening": gps_fp32.stop_widening,
            "achieved_ratio": float(gps_fp32.achieved_ratio) if gps_fp32.achieved_ratio else None,
        },
        "gps_3m_vs_global_6400km_fp32": {
            "stop_widening": gps_global_fp32.stop_widening,
            "achieved_ratio": float(gps_global_fp32.achieved_ratio) if gps_global_fp32.achieved_ratio else None,
        },
        "sensor_1e-6_vs_fp64_1e-15": {
            "stop_widening": pi_15_digits.stop_widening,
            "achieved_ratio": float(pi_15_digits.achieved_ratio) if pi_15_digits.achieved_ratio else None,
        },
    }

    # 4. Modular discriminant Delta(q) = (E4^3 - E6^2)/1728 vs Dedekind q*prod(1-q^n)^24
    delta_rows = []
    for exp_q in (2, 4, 6, 8, 9, 10, 11, 12, 14):
        qv = Fraction(1, 10**exp_q)
        mw = modular_discriminant_cancellation_rewrite(qv, terms=8)
        delta_rows.append(
            {
                "q": f"1e-{exp_q}",
                "fp32_interval_overlaps": mw.fp32_cancellation.overlaps,
                "fp32_zero_in_diff": mw.fp32_cancellation.zero_in_diff,
                "naive_fp32_rel_err": mw.naive_fp32_rel_err,
                "dedekind_fp32_rel_err": mw.dedekind_fp32_rel_err,
                "truncation_gap_rel": float(mw.truncation_gap_rel),
                "dedekind_tail_rel_bound": float(mw.dedekind_tail_rel_bound),
                "truncation_certified": mw.truncation_certified,
                "rewrite_recommended": mw.rewrite_recommended,
            }
        )

    return {
        "coordinates": coords,
        "timestamps": ts_rows,
        "uncertainty_cutoffs": cutoffs,
        "modular_discriminant_delta_q": delta_rows,
    }


def main() -> None:
    lib = get_lib()
    n1 = run_n1_streaming_feedback(lib)
    n2 = run_n2_scientific_stepping(lib)
    n3 = run_n3_outlier_shared_exp(lib)
    n4 = run_n4_reference_and_fallbacks(lib)
    n5 = run_n5_reformulate_before_widening()

    payload = {
        "stage": "stage2_streaming_ode_outliers_fallbacks",
        "host": get_host_provenance(),
        "n1_streaming_error_feedback": n1,
        "n2_scientific_stepping": n2,
        "n3_outlier_shared_exp": n3,
        "n4_reference_and_fallbacks": n4,
        "n5_reformulate_before_widening": n5,
    }
    out_path = RESULTS_DIR / "stage2_streaming_ode_outliers_fallbacks.json"
    save_json(out_path, payload)

    print(f"Stage 2 (N1–N5) COMPLETE -> {out_path}")
    print("\n--- N1 Streaming Feedback (sub_lsb_drift cum_integral_err & clipping recovery) ---")
    for m in ("Det_RNE", "Philox_SR", "EF_Unclamped", "EF_AntiWindup"):
        d = n1["sub_lsb_drift"][m]
        c = n1["clipping_overload"][m]
        r = n1["restart_replay"][m]
        print(
            f"  {m:14s} | sub_LSB_cum_err={d['cum_integral_err']:9.3f} | "
            f"clip_recov={c['post_clip_recovery_steps']:5.0f} | "
            f"replay_diffs={r['replay_bit_diffs']:.0f} | stateless_jump={r['stateless_restart_drift']:.4f}"
        )

    print("\n--- N2 ODE Verlet harmonic dt=2^-12 (100k steps) & Heat PDE (20k steps) ---")
    for m in ("FP64_Ref", "FP32_RNE", "FP16_RNE", "FP16_SR", "BF16_RNE", "BF16_SR", "BF16_Kahan"):
        o = n2["ode_verlet"]["harmonic_dt_2m12_100k"][m]
        p = n2["pde_heat_M128_20k"][m]
        print(
            f"  {m:11s} | ODE_L2={o['traj_l2_err']:.3e} | ODE_dE={o['max_energy_drift']:.3e} | stag={o['stagnation_frac']:.2f} | "
            f"PDE_L2={p['traj_l2_err']:.3e} | PDE_mass_drift={p['mass_drift']:.3e}"
        )

    print("\n--- N3 Outlier Handling (Real MLA KV T=2048, MXFP4_E2M1 & MXFP8_E4M3) ---")
    for fmt in ("MXFP8_E4M3", "MXFP4_E2M1"):
        for s in ("Plain_Block32", "Outlier_Split_1p56pct", "Outlier_Split_3p12pct", "Hadamard_FWHT"):
            r = n3["mla_kv_T2048_d768"][fmt][s]
            print(
                f"  {fmt:10s} | {s:22s} | bpw={r['eff_bpw']:.3f} | "
                f"K_L2={r['rel_l2_err']:.4e} | Attn_L2={r['attn_out_rel_l2']:.4e} | enc_us={r['encode_decode_us']:.1f}"
            )

    print("\n--- N4C Posit(32,2)+Quire vs Kulisch ---")
    for row in n4["n4c_posit_quire_vs_kulisch"]:
        print(
            f"  kappa=1e{row['target_log10_kappa']:2d} | F32={row['rel_err_f32_naive']:.2e} | "
            f"F64={row['rel_err_f64']:.2e} | Kulisch={row['rel_err_kulisch']:.2e} ({row['ns_per_elem_kulisch']:.1f}ns) | "
            f"PositQuire={row['rel_err_posit32_quire']:.2e} ({row['ns_per_elem_posit_quire']:.1f}ns)"
        )

    print("\n--- N4D Tile-AEDACI Speedup vs Always-FP64 (p_ill=0%, 5%, 10%, 25%) ---")
    for ts in (1, 16, 64, 128):
        vals = [
            f"p={r['ill_frac']:.2f}:{r['speedup_tile_vs_f64']:.2f}x(err={r['max_err_tile_aedaci']:.1e})"
            for r in n4["n4d_tile_aedaci_crossover"]
            if r["tile_size"] == ts and r["ill_frac"] in (0.0, 0.05, 0.10, 0.25)
        ]
        print(f"  tile={ts:3d} | " + " | ".join(vals))


if __name__ == "__main__":
    main()
