"""Shared ctypes bindings, build helper, and prime generator for the BCIR-MPA empirical study."""

from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import platform
import subprocess
import sys

STUDY_ROOT = Path(__file__).resolve().parents[1]
BCIR_ROOT = Path("/home/antigravity/Mecca-Research/Binary-Correspondence-Intermediate-Representation")
if str(BCIR_ROOT) not in sys.path:
    sys.path.insert(0, str(BCIR_ROOT))

LIB_PATH = Path("/tmp/libbcir_mpa_study.so")


class Mpa1Result(ctypes.Structure):
    _fields_ = [
        ("bit_width", ctypes.c_int),
        ("limbs", ctypes.c_int),
        ("schoolbook_us", ctypes.c_double),
        ("karatsuba_us", ctypes.c_double),
        ("toom3_us", ctypes.c_double),
        ("ntt_crt_us", ctypes.c_double),
        ("gmp_us", ctypes.c_double),
        ("flint_us", ctypes.c_double),
        ("karatsuba_peak_bytes", ctypes.c_size_t),
        ("toom3_peak_bytes", ctypes.c_size_t),
        ("ntt_peak_bytes", ctypes.c_size_t),
        ("ntt_setup_frac", ctypes.c_double),
        ("all_exact_vs_gmp", ctypes.c_int),
        ("gmp_eq_flint", ctypes.c_int),
    ]


class Mpa4Result(ctypes.Structure):
    _fields_ = [
        ("n", ctypes.c_int),
        ("ntt_crt_us", ctypes.c_double),
        ("cyclotomic_negacyc_us", ctypes.c_double),
        ("fp64_fft_us", ctypes.c_double),
        ("acb64_dft_us", ctypes.c_double),
        ("acb128_dft_us", ctypes.c_double),
        ("fp64_max_abs_err", ctypes.c_double),
        ("fp64_rounded_wrong_count", ctypes.c_double),
        ("acb64_max_rad", ctypes.c_double),
        ("acb128_max_rad", ctypes.c_double),
        ("ntt_exact_vs_direct", ctypes.c_int),
        ("acb128_contains_exact", ctypes.c_int),
    ]


class Mpa2Result(ctypes.Structure):
    _fields_ = [
        ("n", ctypes.c_int),
        ("bcir_bareiss_us", ctypes.c_double),
        ("bcir_multimod_us", ctypes.c_double),
        ("bcir_dixon_us", ctypes.c_double),
        ("flint_fflu_us", ctypes.c_double),
        ("flint_multimod_us", ctypes.c_double),
        ("flint_dixon_us", ctypes.c_double),
        ("flint_auto_us", ctypes.c_double),
        ("fp64_lu_us", ctypes.c_double),
        ("mpfr128_lu_us", ctypes.c_double),
        ("arb64_us", ctypes.c_double),
        ("arb128_us", ctypes.c_double),
        ("arb256_us", ctypes.c_double),
        ("bcir_bareiss_ok", ctypes.c_int),
        ("bcir_multimod_ok", ctypes.c_int),
        ("bcir_dixon_ok", ctypes.c_int),
        ("arb64_ok", ctypes.c_int),
        ("arb128_ok", ctypes.c_int),
        ("arb256_ok", ctypes.c_int),
        ("multimod_primes_used", ctypes.c_size_t),
        ("multimod_unlucky_skipped", ctypes.c_size_t),
        ("multimod_arena_peak", ctypes.c_size_t),
        ("multimod_arena_resets", ctypes.c_uint64),
        ("dixon_steps_used", ctypes.c_uint32),
        ("dixon_arena_peak", ctypes.c_size_t),
        ("bareiss_arena_peak", ctypes.c_size_t),
        ("fp64_rel_residual", ctypes.c_double),
        ("fp64_rel_forward_err", ctypes.c_double),
        ("mpfr128_rel_forward_err", ctypes.c_double),
        ("arb64_max_rad", ctypes.c_double),
        ("arb128_max_rad", ctypes.c_double),
        ("arb256_max_rad", ctypes.c_double),
        ("max_exact_den_bits", ctypes.c_int),
    ]


class Mpa6Result(ctypes.Structure):
    _fields_ = [
        ("n", ctypes.c_int),
        ("primes_used", ctypes.c_int),
        ("sm_lower_bound_bytes", ctypes.c_int64),
        ("sm_first_fit_bytes", ctypes.c_int64),
        ("sm_incumbent_bytes", ctypes.c_int64),
        ("unrestricted_peak_bytes", ctypes.c_size_t),
        ("arena_reuse_peak_bytes", ctypes.c_size_t),
        ("ham_dram_peak_bytes", ctypes.c_size_t),
        ("ham_checkpoint_bytes", ctypes.c_size_t),
        ("ham_total_io_bytes", ctypes.c_size_t),
        ("dma_desc_count", ctypes.c_size_t),
        ("dma_admitted", ctypes.c_int),
        ("used_o_direct", ctypes.c_int),
        ("unrestricted_us", ctypes.c_double),
        ("arena_reuse_us", ctypes.c_double),
        ("ham_total_us", ctypes.c_double),
        ("ham_io_us", ctypes.c_double),
        ("ham_compute_us", ctypes.c_double),
        ("all_modes_exact_match", ctypes.c_int),
    ]


def build_study_library(force: bool = False) -> Path:
    if LIB_PATH.exists() and not force:
        return LIB_PATH
    c_inc = str(BCIR_ROOT / "runtime" / "c")
    cpp_inc = str(BCIR_ROOT / "runtime" / "cpp")
    cmds = [
        [
            "g++", "-std=c++23", "-O3", "-fPIC", "-I", c_inc, "-I", cpp_inc,
            "-c", str(BCIR_ROOT / "runtime" / "cpp" / "bcir_static_memory.cpp"),
            "-o", "/tmp/bcir_sm.o",
        ],
        [
            "gcc", "-std=c11", "-O3", "-march=native", "-fPIC", "-Wall", "-Wextra", "-Werror",
            "-I", c_inc, "-I", cpp_inc,
            "-c", str(BCIR_ROOT / "runtime" / "c" / "bcir_mpa.c"),
            "-o", "/tmp/bcir_mpa.o",
        ],
        [
            "gcc", "-std=c11", "-O3", "-march=native", "-fPIC", "-Wall", "-Wextra", "-Werror",
            "-I", c_inc, "-I", cpp_inc,
            "-c", str(BCIR_ROOT / "runtime" / "c" / "bcir_dma.c"),
            "-o", "/tmp/bcir_dma.o",
        ],
        [
            "gcc", "-std=c11", "-O3", "-march=native", "-fPIC", "-Wall", "-Wextra", "-Werror",
            "-I", c_inc, "-I", cpp_inc,
            "-c", str(STUDY_ROOT / "src" / "bcir_mpa_study_bench.c"),
            "-o", "/tmp/bcir_mpa_study_bench.o",
        ],
        [
            "g++", "-shared", "-o", str(LIB_PATH),
            "/tmp/bcir_mpa_study_bench.o", "/tmp/bcir_mpa.o", "/tmp/bcir_dma.o", "/tmp/bcir_sm.o",
            "-lflint", "-lmpfr", "-lgmp", "-lm",
        ],
    ]
    for cmd in cmds:
        subprocess.run(cmd, check=True)
    return LIB_PATH


def load_study_library() -> ctypes.CDLL:
    lib_path = build_study_library(force=False)
    lib = ctypes.CDLL(str(lib_path))
    lib.mpa_study_bench_mul.argtypes = [
        ctypes.c_int, ctypes.c_int, ctypes.c_uint32, ctypes.POINTER(Mpa1Result)
    ]
    lib.mpa_study_bench_mul.restype = ctypes.c_int

    lib.mpa_study_bench_conv_mpa4.argtypes = [
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint32, ctypes.POINTER(Mpa4Result)
    ]
    lib.mpa_study_bench_conv_mpa4.restype = ctypes.c_int

    lib.mpa_study_bench_linalg_mpa2.argtypes = [
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_int64),
        ctypes.POINTER(ctypes.c_int64),
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_size_t,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.POINTER(Mpa2Result),
    ]
    lib.mpa_study_bench_linalg_mpa2.restype = ctypes.c_int

    lib.mpa_study_bench_ham_mpa6.argtypes = [
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_int64),
        ctypes.POINTER(ctypes.c_int64),
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_size_t,
        ctypes.c_char_p,
        ctypes.POINTER(Mpa6Result),
    ]
    lib.mpa_study_bench_ham_mpa6.restype = ctypes.c_int

    lib.mpa_study_f4_rref_modp.argtypes = [
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_uint64),
        ctypes.POINTER(ctypes.c_double),
    ]
    lib.mpa_study_f4_rref_modp.restype = ctypes.c_int
    return lib


def generate_30bit_primes(count: int) -> list[int]:
    """Deterministically generate `count` distinct primes descending below 2^30."""
    def is_prime(n: int) -> bool:
        if n < 2:
            return False
        for p in (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37):
            if n == p:
                return True
            if n % p == 0:
                return False
        d = n - 1
        s = 0
        while d % 2 == 0:
            d //= 2
            s += 1
        for a in (2, 7, 61):
            if a % n == 0:
                continue
            x = pow(a, d, n)
            if x == 1 or x == n - 1:
                continue
            for _ in range(s - 1):
                x = (x * x) % n
                if x == n - 1:
                    break
            else:
                return False
        return True

    out: list[int] = []
    cand = (1 << 30) - 1
    while len(out) < count:
        if is_prime(cand):
            out.append(cand)
        cand -= 2
    return out


def struct_to_dict(st: ctypes.Structure) -> dict[str, object]:
    return {name: getattr(st, name) for name, _ in st._fields_}


def collect_host_info() -> dict[str, object]:
    cpu = "unknown"
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    return {
        "platform": platform.platform(),
        "cpu_model": cpu,
        "cpu_count": os.cpu_count(),
        "python": sys.version.split()[0],
    }


def save_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
