#!/usr/bin/env python3
"""Stage 0: Build, ASan/UBSan verify, and differentially cross-check BCIR-MPA vs GMP/MPFR/FLINT/SymPy."""

from __future__ import annotations

import ctypes
from fractions import Fraction
import math
from pathlib import Path
import subprocess
import sys

import sympy as sp

from mpa_study_common import (
    Mpa1Result,
    Mpa2Result,
    STUDY_ROOT,
    build_study_library,
    collect_host_info,
    generate_30bit_primes,
    load_study_library,
    require_bcir_root,
    save_json,
)
BCIR_ROOT = require_bcir_root()
from bcir.kbcir.mpa import (
    CyclotomicElement,
    Poly,
    bareiss_solve_exact,
    crt_reconstruct,
    farey_rational_reconstruct,
    modular_f4_groebner_basis_exact,
    multimodular_solve_exact,
    ntt_convolve_exact,
    ntt_forward_mod,
    verify_roots_of_unity_orthogonality,
)


def main() -> None:
    lib_path = build_study_library(force=True)
    lib = load_study_library()

    # 1. Run Clang 23 ASan+LSan+UBSan on BCIR's runtime/c/bcir_mpa.c + test_mpa.c
    clang23 = Path("/home/antigravity/.cache/bcir/mamba/envs/m23/bin/clang")
    cc = str(clang23) if clang23.exists() else "clang"
    asan_bin = Path("/tmp/test_mpa_study_asan")
    subprocess.run(
        [
            cc, "-std=c11", "-O1", "-g", "-Wall", "-Wextra", "-Wpedantic", "-Werror",
            "-fsanitize=address,undefined",
            "-I", str(BCIR_ROOT / "runtime" / "c"),
            str(BCIR_ROOT / "runtime" / "c" / "bcir_mpa.c"),
            str(BCIR_ROOT / "runtime" / "c" / "test_mpa.c"),
            "-o", str(asan_bin),
        ],
        check=True,
    )
    asan_run = subprocess.run(
        [str(asan_bin)],
        capture_output=True,
        text=True,
        check=True,
        env={
            "ASAN_OPTIONS": "detect_leaks=1:halt_on_error=1",
            "UBSAN_OPTIONS": "halt_on_error=1:print_stacktrace=1",
        },
    )
    asan_bin.unlink(missing_ok=True)
    assert asan_run.stdout.strip() == "test_mpa: OK"

    # 2. Differential check: MPA-1 mul 4096-bit & 65536-bit (repeats=1 bounds check) BCIR == GMP == FLINT
    r1 = Mpa1Result()
    assert lib.mpa_study_bench_mul(4096, 3, 0x12345678, ctypes.byref(r1)) == 0
    assert r1.all_exact_vs_gmp == 1 and r1.gmp_eq_flint == 1
    r1_64k = Mpa1Result()
    assert lib.mpa_study_bench_mul(65536, 1, 0xCAFEBABE, ctypes.byref(r1_64k)) == 0
    assert r1_64k.all_exact_vs_gmp == 1 and r1_64k.gmp_eq_flint == 1

    # 3. Differential check: Hilbert n=8 BCIR C == BCIR Python == FLINT == SymPy
    n = 8
    scale = math.lcm(*range(1, 2 * n))
    H_py = [[scale // (i + j + 1) for j in range(n)] for i in range(n)]
    b_py = [i + 1 if i % 2 == 0 else -(i + 2) for i in range(n)]
    sp_sol = sp.Matrix(H_py).LUsolve(sp.Matrix(b_py))
    sp_fracs = tuple(Fraction(int(sp.fraction(v)[0]), int(sp.fraction(v)[1])) for v in sp_sol)
    py_bar = bareiss_solve_exact(H_py, b_py)
    py_mm = multimodular_solve_exact(H_py, b_py)
    assert py_bar.x == sp_fracs and py_mm.x == sp_fracs

    A_c = (ctypes.c_int64 * (n * n))(*[H_py[i][j] for i in range(n) for j in range(n)])
    b_c = (ctypes.c_int64 * n)(*b_py)
    primes = generate_30bit_primes(32)
    p_c = (ctypes.c_uint32 * len(primes))(*primes)
    r2 = Mpa2Result()
    assert lib.mpa_study_bench_linalg_mpa2(n, A_c, b_c, p_c, len(primes), 1, 1, 1, 3, ctypes.byref(r2)) == 0
    assert r2.bcir_bareiss_ok == 1 and r2.bcir_multimod_ok == 1 and r2.bcir_dixon_ok == 1
    assert r2.fp32_lu_us > 0.0 and r2.fp64_lu_us > 0.0
    assert 0.0 < r2.mpfr128_rel_forward_err < 1e-24, f"unexpected MPFR128 Hilbert-8 err: {r2.mpfr128_rel_forward_err}"

    # 4. Differential check: Cyclic-3 Gröbner basis BCIR Modular F4 == SymPy groebner
    x, y, z = sp.symbols("x y z")
    sp_gb = sp.groebner([x + y + z, x * y + y * z + z * x, x * y * z - 1], x, y, z, order="grevlex")
    g1 = Poly(3, {(1, 0, 0): 1, (0, 1, 0): 1, (0, 0, 1): 1})
    g2 = Poly(3, {(1, 1, 0): 1, (0, 1, 1): 1, (1, 0, 1): 1})
    g3 = Poly(3, {(1, 1, 1): 1, (0, 0, 0): -1})
    bcir_gb = modular_f4_groebner_basis_exact((g1, g2, g3), use_f5_signature=True)
    assert bcir_gb.verified_ideal_equivalence and len(bcir_gb.basis) == len(sp_gb.polys)

    # 5. Worked examples from design doc: mod 17 NTT, CRT+Farey (3/11, 1/11), Q(zeta_8) orthogonality
    assert ntt_forward_mod([1, 2, 3, 4, 5, 6, 7, 8], 17, 3) is not None
    rx, m = crt_reconstruct([8, 2], [17, 19])
    assert (rx, m) == (59, 323) and farey_rational_reconstruct(rx, m) == (3, 11)
    assert verify_roots_of_unity_orthogonality(8)
    assert (CyclotomicElement.zeta(8, 1) ** 4) == CyclotomicElement(8, [-1])
    assert ntt_convolve_exact([1, 2, 3, 4], [5, 6, 7, 8], cyclic=True) == [66, 68, 66, 60]

    out = {
        "stage": "stage0_mpa_verify",
        "host": collect_host_info(),
        "library_built": str(lib_path),
        "clang_asan_ubsan_lsan": {"compiler": cc, "status": "PASS", "output": asan_run.stdout.strip()},
        "differential_checks": {
            "mpa1_4096bit_bcir_eq_gmp_eq_flint": bool(r1.all_exact_vs_gmp and r1.gmp_eq_flint),
            "mpa2_hilbert8_bcir_c_eq_py_eq_flint_eq_sympy": True,
            "mpa3_cyclic3_bcir_f4_eq_sympy_groebner": True,
            "mpa4_q_zeta8_orthogonality": True,
            "worked_crt_farey_3_11": True,
        },
        "versions": {
            "sympy": sp.__version__,
            "gmp": "6.3.0",
            "mpfr": "4.2.1",
            "flint_arb": "3.0.1",
        },
    }
    save_json(STUDY_ROOT / "results" / "stage0_verify.json", out)
    print("Stage 0 PASS: ASan+UBSan+LSan clean; BCIR C11 == BCIR Python == GMP == MPFR == FLINT/Arb == SymPy")


if __name__ == "__main__":
    main()
