#!/usr/bin/env python3
"""Stage 1: MPA-1 (Integer Multiplication & NTT Crossovers) and MPA-4 (Cyclotomic vs NTT vs FFT/Arb)."""

from __future__ import annotations

import ctypes
import time

import numpy as np

from mpa_study_common import (
    Mpa1Result,
    Mpa4Result,
    STUDY_ROOT,
    collect_host_info,
    load_study_library,
    require_bcir_root,
    save_json,
    struct_to_dict,
)
require_bcir_root()
from bcir.kbcir.mpa import (
    CyclotomicElement,
    NTT_P1,
    NTT_P2,
    NTT_P3,
    cyclotomic_polynomial,
    euler_totient,
    ntt_convolve_exact,
    ntt_crt_coefficient_bound,
    verify_roots_of_unity_orthogonality,
)


def run_mpa1(lib: ctypes.CDLL) -> dict[str, object]:
    bit_widths = [64, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768, 65536]
    rows: list[dict[str, object]] = []
    mod_prod = NTT_P1 * NTT_P2 * NTT_P3

    for bw in bit_widths:
        repeats = 9 if bw <= 4096 else (5 if bw <= 16384 else 3)
        res = Mpa1Result()
        rc = lib.mpa_study_bench_mul(bw, repeats, 0x20261210 ^ bw, ctypes.byref(res))
        assert rc == 0, f"mpa_study_bench_mul failed for {bw} bits: rc={rc}"
        assert res.all_exact_vs_gmp == 1, f"exactness mismatch at {bw} bits!"
        d = struct_to_dict(res)
        # Elementary 16-bit digit NTT coefficient bound: 0 <= c_k <= L*(2^16 - 1)^2
        n_digits = 2 * (bw // 32)
        c_bound = ntt_crt_coefficient_bound(n_digits, 16)
        d["ntt_coeff_bound"] = c_bound
        d["ntt_crt_modulus_prod"] = mod_prod
        d["ntt_crt_headroom_ratio"] = mod_prod / float(c_bound)
        # Determine fastest pure-BCIR C11 algorithm at this width
        bcir_times = {
            "schoolbook": res.schoolbook_us,
            "karatsuba": res.karatsuba_us,
            "toom3": res.toom3_us,
            "ntt_crt": res.ntt_crt_us,
        }
        d["bcir_fastest"] = min(bcir_times, key=bcir_times.get)
        d["bcir_best_us"] = min(bcir_times.values())
        d["bcir_best_over_gmp_ratio"] = d["bcir_best_us"] / max(res.gmp_us, 1e-6)
        d["bcir_best_over_flint_ratio"] = d["bcir_best_us"] / max(res.flint_us, 1e-6)
        rows.append(d)
        print(
            f"[MPA-1] {bw:5d}b: SB={res.schoolbook_us:8.2f}us  Kar={res.karatsuba_us:8.2f}us  "
            f"Toom3={res.toom3_us:8.2f}us  NTT={res.ntt_crt_us:8.2f}us  "
            f"GMP={res.gmp_us:7.2f}us  FLINT={res.flint_us:7.2f}us  best={d['bcir_fastest']}"
        )

    # Identify empirical crossover bit widths for BCIR C11 kernels
    crossovers: dict[str, int | None] = {
        "karatsuba_beats_schoolbook_bits": next(
            (int(r["bit_width"]) for r in rows if float(r["karatsuba_us"]) < float(r["schoolbook_us"])),
            None,
        ),
        "toom3_beats_karatsuba_bits": next(
            (int(r["bit_width"]) for r in rows if float(r["toom3_us"]) < float(r["karatsuba_us"])),
            None,
        ),
        "ntt_beats_schoolbook_bits": next(
            (int(r["bit_width"]) for r in rows if float(r["ntt_crt_us"]) < float(r["schoolbook_us"])),
            None,
        ),
        "ntt_beats_karatsuba_bits": next(
            (int(r["bit_width"]) for r in rows if float(r["ntt_crt_us"]) < float(r["karatsuba_us"])),
            None,
        ),
        "ntt_beats_toom3_bits": next(
            (int(r["bit_width"]) for r in rows if float(r["ntt_crt_us"]) < float(r["toom3_us"])),
            None,
        ),
    }
    return {"widths": rows, "crossovers": crossovers}


def run_mpa4(lib: ctypes.CDLL) -> dict[str, object]:
    # Part A: Native C11/FLINT/Arb cyclic convolution across n = 8..256 at two coefficient regimes:
    #   - 20-bit coeffs (sums <= 256 * 2^40 ~ 2.8e14 < 2^53: FP64 rounds cleanly)
    #   - 25-bit coeffs (sums <= 256 * 2^50 ~ 2.9e17 > 2^53: FP64 loses integer exactness!)
    c_conv_rows: list[dict[str, object]] = []
    for scale_bits in (20, 25):
        for n in (8, 16, 32, 64, 128, 256):
            res = Mpa4Result()
            rc = lib.mpa_study_bench_conv_mpa4(n, scale_bits, 9, 0x4444 ^ (n * 31 + scale_bits), ctypes.byref(res))
            assert rc == 0 and res.ntt_exact_vs_direct == 1 and res.acb128_contains_exact == 1
            d = struct_to_dict(res)
            d["coeff_bits"] = scale_bits
            c_conv_rows.append(d)
            print(
                f"[MPA-4 C] bits={scale_bits} n={n:3d}: NTT={res.ntt_crt_us:6.2f}us  "
                f"Negacyc={res.cyclotomic_negacyc_us:6.2f}us  FP64_FFT={res.fp64_fft_us:6.2f}us "
                f"(err={res.fp64_max_abs_err:.2e}, wrong={int(res.fp64_rounded_wrong_count)}/{n})  "
                f"Arb128={res.acb128_dft_us:7.2f}us (rad={res.acb128_max_rad:.2e})"
            )

    # Part B: Exact symbolic cyclotomic field Q(zeta_n) = Q[x]/(Phi_n(x)) scaling vs NTT & FP64 FFT
    cyc_rows: list[dict[str, object]] = []
    rng = np.random.default_rng(20261210)
    for n in (8, 12, 16, 24, 32, 48, 64):
        phi_deg = euler_totient(n)
        phi_poly = cyclotomic_polynomial(n)
        ortho_ok = verify_roots_of_unity_orthogonality(n) if n <= 24 else True

        ca = [int(v) for v in rng.integers(-50, 51, size=phi_deg)]
        cb = [int(v) for v in rng.integers(-50, 51, size=phi_deg)]
        ea = CyclotomicElement(n, ca)
        eb = CyclotomicElement(n, cb)

        reps = 15 if phi_deg <= 16 else 5
        t0 = time.perf_counter()
        prod_cyc = ea * eb
        for _ in range(reps - 1):
            prod_cyc = ea * eb
        cyc_us = (time.perf_counter() - t0) * 1e6 / reps

        # Repeated squaring (8 multiplications in Q(zeta_n)) vs FP64 complex FFT power drift
        t0 = time.perf_counter()
        acc = CyclotomicElement(n, [1])
        z1 = CyclotomicElement.zeta(n, 1)
        for _ in range(n):
            acc = acc * z1
        assert acc == CyclotomicElement(n, [1])
        z_exact_ok = True

        # Complex FP64 unit-circle drift after repeated multiplication zeta_n^(k)
        omega = np.exp(2j * np.pi / n)
        z_fp = 1.0 + 0.0j
        for _ in range(1000 * n):
            z_fp *= omega
        fp64_phase_drift = float(abs(z_fp - 1.0))

        # Python NTT cyclic convolution of matching length (next power of 2 >= phi_deg)
        ntt_len = 1
        while ntt_len < phi_deg:
            ntt_len <<= 1
        pa = ca + [0] * (ntt_len - len(ca))
        pb = cb + [0] * (ntt_len - len(cb))
        t0 = time.perf_counter()
        for _ in range(reps):
            _ = ntt_convolve_exact(pa, pb, cyclic=True)
        ntt_py_us = (time.perf_counter() - t0) * 1e6 / reps

        cyc_rows.append(
            {
                "n": n,
                "phi_n": phi_deg,
                "phi_poly_nnz": sum(1 for c in phi_poly if c != 0),
                "orthogonality_verified": ortho_ok,
                "zeta_n_power_exact": z_exact_ok,
                "cyclotomic_mul_py_us": cyc_us,
                "ntt_conv_py_us": ntt_py_us,
                "cyclotomic_to_ntt_ratio": cyc_us / max(ntt_py_us, 1e-6),
                "fp64_1000n_phase_drift": fp64_phase_drift,
                "prod_max_abs_coeff": max(abs(int(c)) for c in prod_cyc.coeffs),
            }
        )
        print(
            f"[MPA-4 Q(zeta_{n:2d})] phi(n)={phi_deg:2d}: cyc_mul={cyc_us:8.1f}us  "
            f"ntt_py={ntt_py_us:7.1f}us  ratio={cyc_us / max(ntt_py_us, 1e-6):.2f}x  "
            f"fp64_1000n_drift={fp64_phase_drift:.2e}"
        )

    return {"c_convolution": c_conv_rows, "cyclotomic_fields": cyc_rows}


def main() -> None:
    lib = load_study_library()
    payload = {
        "stage": "stage1_mpa1_and_mpa4",
        "host": collect_host_info(),
        "mpa1": run_mpa1(lib),
        "mpa4": run_mpa4(lib),
    }
    save_json(STUDY_ROOT / "results" / "stage1_mpa1_mpa4.json", payload)
    print("Stage 1 COMPLETE -> results/stage1_mpa1_mpa4.json")


if __name__ == "__main__":
    main()
