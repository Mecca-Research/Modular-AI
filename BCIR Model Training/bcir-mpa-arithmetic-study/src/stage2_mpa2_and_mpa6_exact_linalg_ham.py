#!/usr/bin/env python3
"""Stage 2: MPA-2 (Exact Rational Linear Solvers vs FLINT/Arb/MPFR/FP64) & MPA-6 (HAM & Static Memory)."""

from __future__ import annotations

import ctypes
import math
from pathlib import Path

import numpy as np

from mpa_study_common import (
    Mpa2Result,
    Mpa6Result,
    STUDY_ROOT,
    collect_host_info,
    generate_30bit_primes,
    load_study_library,
    require_bcir_root,
    save_json,
    struct_to_dict,
)
require_bcir_root()
from bcir.kbcir.mpa import plan_exact_linear_solve


def make_hilbert_scaled(n: int) -> tuple[list[list[int]], list[int], float]:
    scale = math.lcm(*range(1, 2 * n))
    assert scale < (1 << 60), f"Hilbert scale overflow at n={n}"
    A = [[scale // (i + j + 1) for j in range(n)] for i in range(n)]
    b = [i + 1 if i % 2 == 0 else -(i + 2) for i in range(n)]
    cond = float(np.linalg.cond(np.array(A, dtype=np.float64)))
    return A, b, cond


def make_vandermonde(n: int) -> tuple[list[list[int]], list[int], float]:
    # Use centered small nodes so entries fit comfortably in int64 up to n=12
    nodes = [i - (n // 2) for i in range(n)]
    if 0 in nodes and n % 2 == 0:
        nodes = [i - (n // 2) + (1 if i >= n // 2 else 0) for i in range(n)]
    A = [[int(x ** j) for j in range(n)] for x in nodes]
    b = [(-1) ** i * (i + 3) for i in range(n)]
    cond = float(np.linalg.cond(np.array(A, dtype=np.float64)))
    return A, b, cond


def make_random_dense(n: int, seed: int, entry_bound: int = 50) -> tuple[list[list[int]], list[int], float]:
    rng = np.random.default_rng(seed)
    A_np = rng.integers(-entry_bound, entry_bound + 1, size=(n, n), dtype=np.int64)
    # Ensure nonsingularity with modest diagonal offset
    for i in range(n):
        A_np[i, i] += int(entry_bound + 7)
    b_np = rng.integers(-100, 101, size=n, dtype=np.int64)
    cond = float(np.linalg.cond(A_np.astype(np.float64)))
    return A_np.tolist(), b_np.tolist(), cond


def make_sparse_banded(n: int, seed: int, bandwidth: int = 3) -> tuple[list[list[int]], list[int], float]:
    rng = np.random.default_rng(seed)
    A = [[0] * n for _ in range(n)]
    for i in range(n):
        for j in range(max(0, i - bandwidth), min(n, i + bandwidth + 1)):
            if i == j:
                A[i][j] = int(rng.integers(25, 60))
            else:
                A[i][j] = int(rng.integers(-15, 16))
    b = [int(v) for v in rng.integers(-50, 51, size=n)]
    cond = float(np.linalg.cond(np.array(A, dtype=np.float64)))
    return A, b, cond


def make_unlucky_adversarial(n: int, bad_primes: list[int], seed: int) -> tuple[list[list[int]], list[int], float]:
    # Multiply row 0 by product of 2 small unlucky primes so det(A) == 0 mod both primes!
    A, b, _ = make_random_dense(n, seed, entry_bound=20)
    prod = 1
    for p in bad_primes:
        prod *= p
    for j in range(n):
        A[0][j] *= prod
    b[0] *= prod
    cond = float(np.linalg.cond(np.array(A, dtype=np.float64)))
    return A, b, cond


def run_mpa2(lib: ctypes.CDLL) -> dict[str, object]:
    primes_30 = generate_30bit_primes(160)
    cases: list[tuple[str, int, list[list[int]], list[int], float, list[int], bool]] = []

    # 1. Hilbert n = 4, 6, 8, 10, 12, 14 (lcm(1..27) < 2^38, fits int64 cleanly!)
    for n in (4, 6, 8, 10, 12, 14):
        A, b, cond = make_hilbert_scaled(n)
        cases.append(("hilbert", n, A, b, cond, primes_30, n <= 12))

    # 2. Vandermonde n = 4, 6, 8, 10, 12
    for n in (4, 6, 8, 10, 12):
        A, b, cond = make_vandermonde(n)
        cases.append(("vandermonde", n, A, b, cond, primes_30, n <= 10))

    # 3. Random Dense n = 8, 12, 16, 20, 24, 28, 32, 40, 48, 64 (crossover map!)
    for n in (8, 12, 16, 20, 24, 28, 32, 40, 48, 64):
        A, b, cond = make_random_dense(n, seed=1000 + n)
        cases.append(("random_dense", n, A, b, cond, primes_30, True))

    # 4. Sparse Banded n = 16, 24, 32, 48, 64
    for n in (16, 24, 32, 48, 64):
        A, b, cond = make_sparse_banded(n, seed=2000 + n)
        cases.append(("sparse_banded", n, A, b, cond, primes_30, n <= 20))

    # 5. Unlucky-Prime Adversarial n = 8, 16 (first 3 primes divide det(A)!)
    bad_3 = [101, 103, 107]
    adv_primes = bad_3 + primes_30
    for n in (8, 16):
        A, b, cond = make_unlucky_adversarial(n, bad_3, seed=3000 + n)
        cases.append(("unlucky_adversarial", n, A, b, cond, adv_primes, True))

    rows: list[dict[str, object]] = []
    for family, n, A, b, cond, plist, run_bareiss in cases:
        A_c = (ctypes.c_int64 * (n * n))(*[A[i][j] for i in range(n) for j in range(n)])
        b_c = (ctypes.c_int64 * n)(*b)
        p_c = (ctypes.c_uint32 * len(plist))(*plist)
        reps = 7 if n <= 16 else 5
        res = Mpa2Result()
        rc = lib.mpa_study_bench_linalg_mpa2(
            n, A_c, b_c, p_c, len(plist),
            1 if run_bareiss else 0,
            1,
            1,
            reps,
            ctypes.byref(res),
        )
        assert rc == 0, f"mpa2 failed on {family} n={n}: rc={rc}"
        assert res.bcir_multimod_ok == 1, f"multimod failed on {family} n={n}"
        assert res.bcir_dixon_ok == 1, f"dixon failed on {family} n={n}"
        if run_bareiss:
            assert res.bcir_bareiss_ok == 1, f"bareiss failed on {family} n={n}"
        if family == "unlucky_adversarial":
            assert res.multimod_unlucky_skipped >= 3, f"expected >=3 unlucky skipped, got {res.multimod_unlucky_skipped}"

        d = struct_to_dict(res)
        d["family"] = family
        d["cond_fp64"] = cond
        d["ran_bareiss"] = run_bareiss
        rows.append(d)
        print(
            f"[MPA-2] {family:19s} n={n:2d} (den={res.max_exact_den_bits:4d}b, cond={cond:8.2e}): "
            f"Bar={res.bcir_bareiss_us:8.1f}us  MM={res.bcir_multimod_us:8.1f}us(p={res.multimod_primes_used},unl={res.multimod_unlucky_skipped})  "
            f"Dix={res.bcir_dixon_us:8.1f}us(s={res.dixon_steps_used})  FLINT={res.flint_auto_us:7.1f}us  "
            f"FP64_res={res.fp64_rel_residual:.1e}/err={res.fp64_rel_forward_err:.1e}  "
            f"Arb64={'OK' if res.arb64_ok else 'FAIL'} Arb128={'OK' if res.arb128_ok else 'FAIL'}"
        )

    # Identify dense Bareiss vs Multi-Prime vs Dixon crossover
    dense_rows = [r for r in rows if r["family"] == "random_dense"]
    crossovers = {
        "bcir_dixon_beats_bareiss_n": next(
            (int(r["n"]) for r in dense_rows if r["ran_bareiss"] and float(r["bcir_dixon_us"]) < float(r["bcir_bareiss_us"])),
            None,
        ),
        "bcir_multimod_beats_bareiss_n": next(
            (int(r["n"]) for r in dense_rows if r["ran_bareiss"] and float(r["bcir_multimod_us"]) < float(r["bcir_bareiss_us"])),
            None,
        ),
        "bcir_dixon_beats_multimod_n": next(
            (int(r["n"]) for r in dense_rows if float(r["bcir_dixon_us"]) < float(r["bcir_multimod_us"])),
            None,
        ),
        "flint_dixon_beats_fflu_n": next(
            (int(r["n"]) for r in dense_rows if float(r["flint_dixon_us"]) < float(r["flint_fflu_us"])),
            None,
        ),
    }
    return {"cases": rows, "crossovers": crossovers}


def run_mpa6(lib: ctypes.CDLL) -> dict[str, object]:
    primes_30 = generate_30bit_primes(200)
    ham_rows: list[dict[str, object]] = []
    ham_file = Path("/tmp/bcir_mpa6_ham_backing.bin")

    for n in (16, 24, 32, 48, 64, 80):
        A, b, _ = make_random_dense(n, seed=6000 + n, entry_bound=50)
        A_c = (ctypes.c_int64 * (n * n))(*[A[i][j] for i in range(n) for j in range(n)])
        b_c = (ctypes.c_int64 * n)(*b)
        p_c = (ctypes.c_uint32 * len(primes_30))(*primes_30)
        trials: list[dict[str, object]] = []
        for _ in range(3):
            res = Mpa6Result()
            rc = lib.mpa_study_bench_ham_mpa6(
                n, A_c, b_c, p_c, len(primes_30),
                str(ham_file).encode("utf-8"),
                ctypes.byref(res),
            )
            assert rc == 0 and res.all_modes_exact_match == 1 and res.dma_admitted == 1
            trials.append(struct_to_dict(res))
        trials.sort(key=lambda t: float(t["ham_total_us"]))
        d = dict(trials[1])  # median trial by total HAM wall-clock latency
        d["ham_total_us_trials"] = [float(t["ham_total_us"]) for t in trials]
        d["arena_vs_unrestricted_mem_ratio"] = int(d["arena_reuse_peak_bytes"]) / float(max(int(d["unrestricted_peak_bytes"]), 1))
        d["sm_incumbent_vs_unrestricted_ratio"] = int(d["sm_incumbent_bytes"]) / float(max(int(d["unrestricted_peak_bytes"]), 1))
        d["ham_io_fraction"] = float(d["ham_io_us"]) / max(float(d["ham_total_us"]), 1e-6)
        d["ham_slowdown_vs_arena"] = float(d["ham_total_us"]) / max(float(d["arena_reuse_us"]), 1e-6)
        ham_rows.append(d)
        print(
            f"[MPA-6] n={n:2d} (P={d['primes_used']:2d}): Unres={int(d['unrestricted_peak_bytes'])/1024:7.1f}KiB  "
            f"SM_inc={int(d['sm_incumbent_bytes'])/1024:6.1f}KiB (LB={int(d['sm_lower_bound_bytes'])/1024:6.1f}KiB)  "
            f"Arena={int(d['arena_reuse_peak_bytes'])/1024:6.1f}KiB ({d['arena_vs_unrestricted_mem_ratio']*100:4.1f}%)  "
            f"t_arena={float(d['arena_reuse_us'])/1000:6.2f}ms  t_HAM={float(d['ham_total_us'])/1000:6.2f}ms "
            f"(IO={d['ham_io_fraction']*100:4.1f}%, O_DIRECT={d['used_o_direct']}, DMA_desc={d['dma_desc_count']})"
        )

    ham_file.unlink(missing_ok=True)

    # Also test BCIR's MPA-6 memory-budget policy planner across realistic budgets (64 KiB .. 1 GiB)
    planner_grid: list[dict[str, object]] = []
    for n in (16, 64, 256, 512, 1024):
        for budget_mib in (0.25, 1.0, 16.0, 256.0, 1024.0):
            budget_b = int(budget_mib * 1024 * 1024)
            plan = plan_exact_linear_solve(n, 32, budget_b)
            planner_grid.append(
                {
                    "n": n,
                    "budget_mib": budget_mib,
                    "selected_algorithm": plan.selected_algorithm,
                    "estimated_peak_mib": plan.estimated_peak_bytes / (1024.0 * 1024.0),
                    "fits_memory_budget": plan.fits_memory_budget,
                    "requires_ham_streaming": plan.requires_ham_streaming,
                }
            )

    return {"measured_ham": ham_rows, "budget_planner_grid": planner_grid}


def main() -> None:
    lib = load_study_library()
    payload = {
        "stage": "stage2_mpa2_and_mpa6",
        "host": collect_host_info(),
        "mpa2": run_mpa2(lib),
        "mpa6": run_mpa6(lib),
    }
    save_json(STUDY_ROOT / "results" / "stage2_mpa2_mpa6.json", payload)
    print("Stage 2 COMPLETE -> results/stage2_mpa2_mpa6.json")


if __name__ == "__main__":
    main()
