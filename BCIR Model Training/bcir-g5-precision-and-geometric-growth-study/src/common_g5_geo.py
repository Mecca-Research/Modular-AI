#!/usr/bin/env python3
"""Shared ctypes harness, GCC 13 / Clang 23 sanitizer builders, corpus loader,
and BCIR Python oracle imports for the BCIR G5 Graph-Aware Precision &
Geometric Growth Study."""
from __future__ import annotations

import ctypes as ct
import hashlib
import json
import os
import platform
import resource
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

STUDY_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = STUDY_DIR / "src"
BUILD_DIR = STUDY_DIR / "build"
RESULTS_DIR = STUDY_DIR / "results"
FIG_DIR = STUDY_DIR / "figures"
LIB_PATH = BUILD_DIR / "libbcir_g5_geo.so"

MODULAR_AI_REPO = STUDY_DIR.parent.parent
GPT_DATA_DIR = MODULAR_AI_REPO / "GPT Data"
FP400M_SRC_DIR = STUDY_DIR.parent / "bcir-fp-400m-precision-study" / "src"
WIKITEXT_DIR = STUDY_DIR.parent / "wedge-pr818" / "data"
BCIR_REPO = Path(
    os.environ.get(
        "BCIR_REPO",
        "/home/antigravity/Mecca-Research/Binary-Correspondence-Intermediate-Representation",
    )
)
CLANG23_BIN = Path("/home/antigravity/.cache/bcir/mamba/envs/m23/bin/clang")

for _d in (BUILD_DIR, RESULTS_DIR, FIG_DIR):
    _d.mkdir(parents=True, exist_ok=True)

if str(BCIR_REPO) not in sys.path:
    sys.path.insert(0, str(BCIR_REPO))

# Format IDs matching bcir_g5_geo_engine.h
G5_FMT_FP64 = 0
G5_FMT_FP32 = 1
G5_FMT_BF16 = 2
G5_FMT_FP16 = 3
G5_FMT_MXFP8_E4M3 = 4
G5_FMT_MXINT8 = 5
G5_FMT_MXFP6_E2M3 = 6
G5_FMT_MXFP4_E2M1 = 7

G5_FMT_NAMES: Dict[int, str] = {
    G5_FMT_FP64: "FP64",
    G5_FMT_FP32: "FP32",
    G5_FMT_BF16: "BF16",
    G5_FMT_FP16: "FP16",
    G5_FMT_MXFP8_E4M3: "MXFP8_E4M3",
    G5_FMT_MXINT8: "MXINT8",
    G5_FMT_MXFP6_E2M3: "MXFP6_E2M3",
    G5_FMT_MXFP4_E2M1: "MXFP4_E2M1",
}

# Accumulator modes
G5_ACC_BF16 = 0
G5_ACC_FP32 = 1
G5_ACC_NEUMAIER_F32 = 2
G5_ACC_FP64 = 3
G5_ACC_KULISCH = 4

G5_ACC_NAMES: Dict[int, str] = {
    G5_ACC_BF16: "ACC_BF16",
    G5_ACC_FP32: "ACC_FP32",
    G5_ACC_NEUMAIER_F32: "ACC_NEUMAIER_F32",
    G5_ACC_FP64: "ACC_FP64",
    G5_ACC_KULISCH: "ACC_KULISCH",
}

# Reduction orders
G5_ORD_L2R = 0
G5_ORD_PAIRWISE = 1
G5_ORD_SORTED_MAG_DESC = 2
G5_ORD_NEUMAIER = 3

G5_ORD_NAMES: Dict[int, str] = {
    G5_ORD_L2R: "L2R",
    G5_ORD_PAIRWISE: "Pairwise",
    G5_ORD_SORTED_MAG_DESC: "SortedMagDesc",
    G5_ORD_NEUMAIER: "Neumaier",
}

# 16 explicit nodes in bcir_g5_real_layer_bench
G5_LAYER_NUM_NODES = 16
G5_LAYER_NODE_NAMES: Tuple[str, ...] = (
    "norm1",
    "q_proj",
    "kv_down",
    "kv_up_k",
    "kv_up_v",
    "attn_scores",
    "softmax",
    "attn_pv",
    "o_proj",
    "resid1",
    "norm2",
    "ffn_gate",
    "ffn_up",
    "silu_mul",
    "ffn_down",
    "resid2",
)


class RealLayerReport(ct.Structure):
    _fields_ = [
        ("rel_l2_err", ct.c_double),
        ("max_abs_err", ct.c_double),
        ("cosine_sim", ct.c_double),
        ("us_per_token", ct.c_double),
        ("total_weight_mib", ct.c_double),
        ("active_bytes_per_tok", ct.c_double),
        ("node_sens", ct.c_double * G5_LAYER_NUM_NODES),
    ]


class StreamingReport(ct.Structure):
    _fields_ = [
        ("mean_signed_err", ct.c_double),
        ("cum_integral_err", ct.c_double),
        ("rmse", ct.c_double),
        ("p50_abs_err", ct.c_double),
        ("p99_abs_err", ct.c_double),
        ("p999_abs_err", ct.c_double),
        ("max_abs_err", ct.c_double),
        ("clip_events", ct.c_uint64),
        ("post_clip_recovery_steps", ct.c_uint64),
        ("replay_bit_diffs", ct.c_uint64),
        ("stateless_restart_drift", ct.c_double),
    ]


class SteppingReport(ct.Structure):
    _fields_ = [
        ("traj_l2_err", ct.c_double),
        ("final_pos_err", ct.c_double),
        ("max_energy_drift", ct.c_double),
        ("final_energy_drift", ct.c_double),
        ("mass_drift", ct.c_double),
        ("stagnation_frac", ct.c_double),
        ("wall_ms", ct.c_double),
    ]


class OutlierReport(ct.Structure):
    _fields_ = [
        ("rel_l2_err", ct.c_double),
        ("max_abs_err", ct.c_double),
        ("sqnr_db", ct.c_double),
        ("attn_out_rel_l2", ct.c_double),
        ("total_bytes", ct.c_double),
        ("eff_bpw", ct.c_double),
        ("encode_decode_us", ct.c_double),
        ("total_pipeline_us", ct.c_double),
    ]


class FixedFaultReport(ct.Structure):
    _fields_ = [
        ("exact_sum", ct.c_int64),
        ("i16_wrap_sum", ct.c_int64),
        ("i16_sat_sum", ct.c_int64),
        ("i32_exact_sum", ct.c_int64),
        ("q8_naive_shift_sum", ct.c_int64),
        ("q8_comp_shift_sum", ct.c_int64),
        ("q8_exact_shift_sum", ct.c_int64),
        ("wrap_fault_detected", ct.c_int),
        ("sat_fault_detected", ct.c_int),
        ("shift_drift_ulp", ct.c_int),
        ("dep_interval_width", ct.c_int64),
        ("dep_true_range", ct.c_int64),
    ]


class QuireReport(ct.Structure):
    _fields_ = [
        ("exact_ref", ct.c_double),
        ("f32_naive", ct.c_double),
        ("f32_neumaier", ct.c_double),
        ("f64_val", ct.c_double),
        ("kulisch_val", ct.c_double),
        ("posit32_naive_val", ct.c_double),
        ("posit32_quire_val", ct.c_double),
        ("rel_err_f32_naive", ct.c_double),
        ("rel_err_f32_neumaier", ct.c_double),
        ("rel_err_f64", ct.c_double),
        ("rel_err_kulisch", ct.c_double),
        ("rel_err_posit32_naive", ct.c_double),
        ("rel_err_posit32_quire", ct.c_double),
        ("ns_per_elem_f32", ct.c_double),
        ("ns_per_elem_neumaier", ct.c_double),
        ("ns_per_elem_f64", ct.c_double),
        ("ns_per_elem_kulisch", ct.c_double),
        ("ns_per_elem_posit_quire", ct.c_double),
    ]


class TileFallbackReport(ct.Structure):
    _fields_ = [
        ("tile_size", ct.c_uint32),
        ("ill_frac", ct.c_double),
        ("n_tiles", ct.c_uint64),
        ("n_escalated_tiles", ct.c_uint64),
        ("max_err_f32", ct.c_double),
        ("max_err_f64", ct.c_double),
        ("max_err_tile_aedaci", ct.c_double),
        ("ns_per_dot_f32", ct.c_double),
        ("ns_per_dot_f64", ct.c_double),
        ("ns_per_dot_scalar_aedaci", ct.c_double),
        ("ns_per_dot_tile_aedaci", ct.c_double),
        ("speedup_tile_vs_f64", ct.c_double),
    ]


def struct_to_dict(st: ct.Structure) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for name, _ in st._fields_:
        val = getattr(st, name)
        if hasattr(val, "__len__") and not isinstance(val, (str, bytes)):
            out[name] = [float(x) for x in val]
        else:
            out[name] = val
    return out


_LIB_CACHE: Optional[ct.CDLL] = None


def build_engine(force: bool = False) -> Path:
    srcs = [
        SRC_DIR / "bcir_g5_geo_engine.c",
        BCIR_REPO / "runtime" / "c" / "bcir_rng.c",
        BCIR_REPO / "runtime" / "c" / "bcir_arch_ops.c",
    ]
    hdr = SRC_DIR / "bcir_g5_geo_engine.h"
    if not force and LIB_PATH.exists():
        lib_mtime = LIB_PATH.stat().st_mtime
        if all(p.stat().st_mtime <= lib_mtime for p in srcs + [hdr]):
            return LIB_PATH
    cmd = [
        "gcc",
        "-std=c11",
        "-O3",
        "-mavx2",
        "-mfma",
        "-mf16c",
        "-ffp-contract=off",
        "-fno-math-errno",
        "-Wall",
        "-Wextra",
        "-Wpedantic",
        "-Werror",
        "-shared",
        "-fPIC",
        f"-I{SRC_DIR}",
        f"-I{BCIR_REPO / 'runtime' / 'c'}",
        *[str(s) for s in srcs],
        "-lm",
        "-o",
        str(LIB_PATH),
    ]
    subprocess.run(cmd, check=True)
    return LIB_PATH


def get_lib(force_rebuild: bool = False) -> ct.CDLL:
    global _LIB_CACHE
    if _LIB_CACHE is not None and not force_rebuild:
        return _LIB_CACHE
    lib_path = build_engine(force=force_rebuild)
    lib = ct.CDLL(str(lib_path))

    lib.bcir_g5_posit32_selftest.argtypes = []
    lib.bcir_g5_posit32_selftest.restype = ct.c_int

    lib.bcir_g5_eval_dag.argtypes = [
        ct.c_uint32,
        ct.POINTER(ct.c_uint32),
        ct.POINTER(ct.c_uint32),
        ct.POINTER(ct.c_double),
        ct.c_uint32,
        ct.POINTER(ct.c_double),
        ct.POINTER(ct.c_double),
        ct.POINTER(ct.c_int),
        ct.POINTER(ct.c_int),
        ct.c_int,
        ct.POINTER(ct.c_double),
        ct.POINTER(ct.c_double),
    ]
    lib.bcir_g5_eval_dag.restype = ct.c_int

    lib.bcir_g5_real_layer_bench.argtypes = [
        ct.c_uint32,
        ct.c_uint32,
        ct.c_uint32,
        ct.c_uint32,
        ct.c_uint32,
        ct.POINTER(ct.c_float),
        ct.c_uint32,
        ct.POINTER(ct.c_int),
        ct.POINTER(ct.c_int),
        ct.c_int,
        ct.POINTER(RealLayerReport),
        ct.POINTER(ct.c_float),
        ct.POINTER(ct.c_float),
        ct.POINTER(ct.c_float),
        ct.POINTER(ct.c_float),
        ct.POINTER(ct.c_float),
    ]
    lib.bcir_g5_real_layer_bench.restype = ct.c_int

    lib.bcir_g5_streaming_feedback_bench.argtypes = [
        ct.c_uint32,
        ct.c_double,
        ct.c_double,
        ct.c_double,
        ct.c_int,
        ct.c_int,
        ct.c_uint32,
        ct.POINTER(StreamingReport),
    ]
    lib.bcir_g5_streaming_feedback_bench.restype = ct.c_int

    lib.bcir_g5_ode_verlet_bench.argtypes = [
        ct.c_uint32,
        ct.c_double,
        ct.c_double,
        ct.c_int,
        ct.c_uint32,
        ct.POINTER(SteppingReport),
    ]
    lib.bcir_g5_ode_verlet_bench.restype = ct.c_int

    lib.bcir_g5_pde_heat_bench.argtypes = [
        ct.c_uint32,
        ct.c_uint32,
        ct.c_double,
        ct.c_int,
        ct.c_uint32,
        ct.POINTER(SteppingReport),
    ]
    lib.bcir_g5_pde_heat_bench.restype = ct.c_int

    lib.bcir_g5_outlier_shared_exp_bench.argtypes = [
        ct.POINTER(ct.c_float),
        ct.POINTER(ct.c_float),
        ct.POINTER(ct.c_float),
        ct.c_uint32,
        ct.c_uint32,
        ct.c_uint32,
        ct.c_int,
        ct.c_int,
        ct.c_int,
        ct.POINTER(OutlierReport),
    ]
    lib.bcir_g5_outlier_shared_exp_bench.restype = ct.c_int

    lib.bcir_g5_fixed_interval_fault_bench.argtypes = [
        ct.c_uint32,
        ct.c_uint32,
        ct.POINTER(FixedFaultReport),
    ]
    lib.bcir_g5_fixed_interval_fault_bench.restype = ct.c_int

    lib.bcir_g5_posit_quire_vs_kulisch_bench.argtypes = [
        ct.POINTER(ct.c_float),
        ct.POINTER(ct.c_float),
        ct.c_uint32,
        ct.c_double,
        ct.c_int,
        ct.POINTER(QuireReport),
    ]
    lib.bcir_g5_posit_quire_vs_kulisch_bench.restype = ct.c_int

    lib.bcir_g5_tile_fallback_bench.argtypes = [
        ct.c_uint32,
        ct.c_uint32,
        ct.c_uint32,
        ct.c_double,
        ct.c_double,
        ct.c_uint32,
        ct.POINTER(TileFallbackReport),
    ]
    lib.bcir_g5_tile_fallback_bench.restype = ct.c_int

    _LIB_CACHE = lib
    return lib


def get_host_provenance() -> Dict[str, Any]:
    cpu_model = "unknown"
    flags = ""
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("model name") and cpu_model == "unknown":
                    cpu_model = line.split(":", 1)[1].strip()
                elif line.startswith("flags") and not flags:
                    flags = line.split(":", 1)[1].strip()
    except OSError:
        pass
    mem_gib = 0.0
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    mem_gib = round(int(line.split()[1]) / (1024.0 * 1024.0), 3)
                    break
    except OSError:
        pass

    def _run(cmd: List[str]) -> str:
        try:
            return subprocess.check_output(cmd, stderr=subprocess.STDOUT, text=True).strip().splitlines()[0]
        except Exception:
            return "unavailable"

    bcir_sha = _run(["git", "-C", str(BCIR_REPO), "rev-parse", "HEAD"])
    mod_sha = _run(["git", "-C", str(MODULAR_AI_REPO), "rev-parse", "HEAD"])
    return {
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "numpy": np.__version__,
        "cpu_model": cpu_model,
        "cpu_count": os.cpu_count(),
        "ram_gib": mem_gib,
        "has_avx2": "avx2" in flags.split(),
        "has_fma": "fma" in flags.split(),
        "has_f16c": "f16c" in flags.split(),
        "has_avx512": any(f.startswith("avx512") for f in flags.split()),
        "gcc_version": _run(["gcc", "--version"]),
        "clang23_version": _run([str(CLANG23_BIN), "--version"]) if CLANG23_BIN.exists() else "missing",
        "bcir_git_head": bcir_sha,
        "modular_ai_git_head": mod_sha,
        "max_rss_mib": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 2),
    }


def load_gpt_data_corpus_bytes(max_bytes: int = 2_000_000) -> Tuple[np.ndarray, Dict[str, Any]]:
    """Deterministically load real prose/technical text bytes from Modular-AI/GPT Data."""
    files = sorted(GPT_DATA_DIR.glob("*.md"))
    chunks: List[bytes] = []
    used_files: List[str] = []
    total = 0
    for f in files:
        data = f.read_bytes()
        if not data:
            continue
        take = min(len(data), max_bytes - total)
        chunks.append(data[:take])
        used_files.append(f.name)
        total += take
        if total >= max_bytes:
            break
    blob = b"".join(chunks)
    arr = np.frombuffer(blob, dtype=np.uint8).copy()
    meta = {
        "source_dir": str(GPT_DATA_DIR),
        "n_files_used": len(used_files),
        "first_files": used_files[:5],
        "n_bytes": int(arr.size),
        "sha256": hashlib.sha256(blob).hexdigest(),
    }
    return arr, meta


def save_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, sort_keys=False)
        fh.write("\n")
