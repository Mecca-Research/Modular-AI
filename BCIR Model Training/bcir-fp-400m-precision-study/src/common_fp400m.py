#!/usr/bin/env python3
"""Shared ctypes harness, host provenance, dataset loader, and format definitions
for the BCIR-FP 400M Floating-Point & Approximation Study."""
from __future__ import annotations

import csv
import ctypes as ct
import hashlib
import json
import math
import os
import platform
import resource
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

STUDY_DIR = Path(__file__).resolve().parent.parent
BUILD_DIR = STUDY_DIR / "build"
RESULTS_DIR = STUDY_DIR / "results"
FIG_DIR = STUDY_DIR / "figures"
LIB_PATH = BUILD_DIR / "libbcir_fp400m.so"
WIKITEXT_DIR = STUDY_DIR.parent / "wedge-pr818" / "data"
BCIR_REPO = Path(
    os.environ.get(
        "BCIR_REPO",
        "/home/antigravity/Mecca-Research/Binary-Correspondence-Intermediate-Representation",
    )
)

for _d in (BUILD_DIR, RESULTS_DIR, FIG_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# Format IDs matching bcir_fp400m_engine.h
FMT_FP64 = 0
FMT_FP32 = 1
FMT_BF16_RNE = 2
FMT_BF16_SR = 3
FMT_FP16_RNE = 4
FMT_FP16_SR = 5
FMT_FP8_E4M3_RNE = 6
FMT_FP8_E4M3_SR = 7
FMT_FP8_E5M2_RNE = 8
FMT_MXFP8_E4M3 = 9
FMT_MXFP8_E5M2 = 10
FMT_MXFP6_E3M2 = 11
FMT_MXFP6_E2M3 = 12
FMT_MXFP4_E2M1_RNE = 13
FMT_MXFP4_E2M1_SR = 14
FMT_MXINT8 = 15
FMT_BCIRQ8 = 16

FMT_NAMES: Dict[int, str] = {
    FMT_FP64: "FP64",
    FMT_FP32: "FP32",
    FMT_BF16_RNE: "BF16_RNE",
    FMT_BF16_SR: "BF16_SR",
    FMT_FP16_RNE: "FP16_RNE",
    FMT_FP16_SR: "FP16_SR",
    FMT_FP8_E4M3_RNE: "FP8_E4M3",
    FMT_FP8_E4M3_SR: "FP8_E4M3_SR",
    FMT_FP8_E5M2_RNE: "FP8_E5M2",
    FMT_MXFP8_E4M3: "MXFP8_E4M3",
    FMT_MXFP8_E5M2: "MXFP8_E5M2",
    FMT_MXFP6_E3M2: "MXFP6_E3M2",
    FMT_MXFP6_E2M3: "MXFP6_E2M3",
    FMT_MXFP4_E2M1_RNE: "MXFP4_E2M1",
    FMT_MXFP4_E2M1_SR: "MXFP4_E2M1_SR",
    FMT_MXINT8: "MXINT8",
    FMT_BCIRQ8: "BCIRQ8_v1",
}

FMT_BPW: Dict[int, float] = {
    FMT_FP64: 64.0,
    FMT_FP32: 32.0,
    FMT_BF16_RNE: 16.0,
    FMT_BF16_SR: 16.0,
    FMT_FP16_RNE: 16.0,
    FMT_FP16_SR: 16.0,
    FMT_FP8_E4M3_RNE: 8.0,
    FMT_FP8_E4M3_SR: 8.0,
    FMT_FP8_E5M2_RNE: 8.0,
    FMT_MXFP8_E4M3: 8.25,
    FMT_MXFP8_E5M2: 8.25,
    FMT_MXFP6_E3M2: 6.25,
    FMT_MXFP6_E2M3: 6.25,
    FMT_MXFP4_E2M1_RNE: 4.25,
    FMT_MXFP4_E2M1_SR: 4.25,
    FMT_MXINT8: 8.25,
    FMT_BCIRQ8: 8.50,
}

MASTER_FP32 = 0
MASTER_FP32_KAHAN = 1
MASTER_BF16_RNE = 2
MASTER_BF16_KAHAN = 3
MASTER_BF16_SR = 4

OPT_ADAFACTOR_BF16 = 0
OPT_Q8_BF16 = 1
OPT_SGDM_BF16 = 2


class QuantStats(ct.Structure):
    _fields_ = [
        ("max_abs_err", ct.c_double),
        ("rmse", ct.c_double),
        ("rel_l2_err", ct.c_double),
        ("sqnr_db", ct.c_double),
        ("max_bound_ratio", ct.c_double),
        ("n_elems", ct.c_uint64),
        ("n_overflow_clip", ct.c_uint64),
        ("n_underflow_zero", ct.c_uint64),
        ("n_subnormal", ct.c_uint64),
        ("n_nonfinite", ct.c_uint64),
        ("wall_ns", ct.c_double),
    ]


class DotReport(ct.Structure):
    _fields_ = [
        ("exact_f64", ct.c_double),
        ("naive_f32", ct.c_double),
        ("kahan_f32", ct.c_double),
        ("neumaier_f32", ct.c_double),
        ("ozaki2_f32", ct.c_double),
        ("aedaci_guard_val", ct.c_double),
        ("abs_err_naive", ct.c_double),
        ("abs_err_kahan", ct.c_double),
        ("abs_err_neumaier", ct.c_double),
        ("abs_err_ozaki2", ct.c_double),
        ("abs_err_aedaci", ct.c_double),
        ("sum_abs", ct.c_double),
        ("kappa_est", ct.c_double),
        ("aedaci_escalated", ct.c_int),
        ("ns_naive", ct.c_double),
        ("ns_kahan", ct.c_double),
        ("ns_neumaier", ct.c_double),
        ("ns_ozaki2", ct.c_double),
        ("ns_aedaci", ct.c_double),
        ("ns_f64", ct.c_double),
    ]


class WedgeReport(ct.Structure):
    _fields_ = [
        ("n_trials", ct.c_uint64),
        ("n_escalated", ct.c_uint64),
        ("max_res_f32", ct.c_double),
        ("max_res_f64", ct.c_double),
        ("max_res_aedaci", ct.c_double),
        ("mean_res_f32", ct.c_double),
        ("mean_res_f64", ct.c_double),
        ("mean_res_aedaci", ct.c_double),
        ("ns_per_op_f32", ct.c_double),
        ("ns_per_op_f64", ct.c_double),
        ("ns_per_op_aedaci", ct.c_double),
    ]


class CgdReport(ct.Structure):
    _fields_ = [
        ("step_ratio", ct.c_double),
        ("exact_final", ct.c_double),
        ("f32_err", ct.c_double),
        ("f32_kahan_err", ct.c_double),
        ("bf16_rne_err", ct.c_double),
        ("bf16_kahan_err", ct.c_double),
        ("bf16_sr_err", ct.c_double),
        ("bf16_rne_stalled_frac", ct.c_double),
        ("bf16_sr_stalled_frac", ct.c_double),
    ]


class ModelSpec(ct.Structure):
    _fields_ = [
        ("d", ct.c_uint32),
        ("layers", ct.c_uint32),
        ("heads", ct.c_uint32),
        ("kv_heads", ct.c_uint32),
        ("ff", ct.c_uint32),
        ("mla_dc", ct.c_uint32),
        ("mla_dr", ct.c_uint32),
        ("gate_rank", ct.c_uint32),
        ("vocab", ct.c_uint32),
        ("is_gqa", ct.c_uint32),
        ("seed", ct.c_uint32),
        ("threads", ct.c_uint32),
    ]


class PrecisionPolicy(ct.Structure):
    _fields_ = [
        ("embed_fmt", ct.c_int),
        ("gdn_fmt", ct.c_int),
        ("mla_fmt", ct.c_int),
        ("mlp_fmt", ct.c_int),
        ("act_fmt", ct.c_int),
        ("grad_fmt", ct.c_int),
        ("master_mode", ct.c_int),
        ("opt_mode", ct.c_int),
        ("use_kahan_norm", ct.c_int),
        ("apt_enable", ct.c_int),
        ("aedaci_guard", ct.c_int),
        ("aedaci_kappa_thresh", ct.c_double),
        ("philox_key", ct.c_uint32 * 2),
        ("step_index", ct.c_uint64),
    ]


class EvalReport(ct.Structure):
    _fields_ = [
        ("ce", ct.c_double),
        ("ppl", ct.c_double),
        ("accuracy", ct.c_double),
        ("wall_ms", ct.c_double),
        ("tok_per_s", ct.c_double),
        ("max_act_abs", ct.c_double),
        ("n_overflow_clip", ct.c_uint64),
        ("n_underflow_zero", ct.c_uint64),
        ("n_subnormal", ct.c_uint64),
        ("n_nonfinite", ct.c_uint64),
        ("n_aedaci_escalations", ct.c_uint64),
    ]


class StepReport(ct.Structure):
    _fields_ = [
        ("loss", ct.c_double),
        ("grad_norm", ct.c_double),
        ("wall_ms", ct.c_double),
        ("tok_per_s", ct.c_double),
        ("gflops", ct.c_double),
        ("n_overflow_clip", ct.c_uint64),
        ("n_underflow_zero", ct.c_uint64),
        ("n_subnormal", ct.c_uint64),
        ("n_nonfinite", ct.c_uint64),
        ("n_apt_upgrades", ct.c_uint64),
        ("n_aedaci_escalations", ct.c_uint64),
    ]


class PackedDecodeReport(ct.Structure):
    _fields_ = [
        ("fmt", ct.c_int),
        ("bpw", ct.c_double),
        ("packed_mib", ct.c_double),
        ("ms_per_tok", ct.c_double),
        ("tok_per_s", ct.c_double),
        ("eff_gib_per_s", ct.c_double),
        ("max_logit_abs_diff", ct.c_double),
        ("rel_logit_l2_diff", ct.c_double),
        ("kl_div_vs_f32", ct.c_double),
        ("top1_match", ct.c_int),
        ("kv_cache_bytes_per_tok", ct.c_uint64),
        ("rec_state_bytes", ct.c_uint64),
    ]


_LIB: Optional[ct.CDLL] = None


def build_engine(force: bool = False) -> Path:
    src_c = STUDY_DIR / "src" / "bcir_fp400m_engine.c"
    src_h = STUDY_DIR / "src" / "bcir_fp400m_engine.h"
    rng_c = BCIR_REPO / "runtime" / "c" / "bcir_rng.c"
    if not force and LIB_PATH.exists():
        mtime = LIB_PATH.stat().st_mtime
        if all(p.stat().st_mtime <= mtime for p in (src_c, src_h, rng_c)):
            return LIB_PATH
    cmd = [
        "cc",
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
        "-fPIC",
        "-shared",
        f"-I{BCIR_REPO / 'runtime' / 'c'}",
        f"-I{STUDY_DIR / 'src'}",
        str(src_c),
        str(rng_c),
        "-lm",
        "-lpthread",
        "-o",
        str(LIB_PATH),
    ]
    subprocess.run(cmd, check=True)
    return LIB_PATH


def get_lib() -> ct.CDLL:
    global _LIB
    if _LIB is not None:
        return _LIB
    build_engine(force=False)
    lib = ct.CDLL(str(LIB_PATH))

    lib.bcir_fp_quantize_array.argtypes = [
        ct.POINTER(ct.c_float),
        ct.POINTER(ct.c_float),
        ct.c_size_t,
        ct.c_int,
        ct.POINTER(ct.c_uint32),
        ct.c_uint64,
        ct.c_uint64,
        ct.POINTER(QuantStats),
    ]
    lib.bcir_fp_quantize_array.restype = ct.c_int

    lib.bcir_fp_comp1_svid_matrix.argtypes = [
        ct.POINTER(ct.c_float),
        ct.POINTER(ct.c_float),
        ct.c_uint32,
        ct.c_uint32,
        ct.c_int,
        ct.POINTER(ct.c_double),
    ]
    lib.bcir_fp_comp1_svid_matrix.restype = ct.c_int

    lib.bcir_fp_dot_suite.argtypes = [
        ct.POINTER(ct.c_float),
        ct.POINTER(ct.c_float),
        ct.c_size_t,
        ct.c_double,
        ct.c_int,
        ct.POINTER(DotReport),
    ]
    lib.bcir_fp_dot_suite.restype = ct.c_int

    lib.bcir_fp_wedge_guard_suite.argtypes = [
        ct.c_uint64,
        ct.c_double,
        ct.c_double,
        ct.c_double,
        ct.c_uint32,
        ct.POINTER(WedgeReport),
    ]
    lib.bcir_fp_wedge_guard_suite.restype = ct.c_int

    lib.bcir_fp_cgd_swamping_suite.argtypes = [
        ct.c_double,
        ct.c_double,
        ct.c_uint64,
        ct.c_uint32,
        ct.POINTER(CgdReport),
    ]
    lib.bcir_fp_cgd_swamping_suite.restype = ct.c_int

    lib.bcir_fp_model_create.argtypes = [ct.POINTER(ModelSpec), ct.c_int, ct.c_int]
    lib.bcir_fp_model_create.restype = ct.c_void_p
    lib.bcir_fp_model_destroy.argtypes = [ct.c_void_p]
    lib.bcir_fp_model_destroy.restype = None

    for fn in (
        "bcir_fp_model_n_params",
        "bcir_fp_model_mlp_params",
        "bcir_fp_model_gdn_params",
        "bcir_fp_model_mla_params",
        "bcir_fp_model_embed_params",
        "bcir_fp_model_kv_bytes_per_tok",
        "bcir_fp_model_rec_state_bytes",
        "bcir_fp_model_persistent_train_bytes",
    ):
        f = getattr(lib, fn)
        f.argtypes = [ct.c_void_p]
        f.restype = ct.c_uint64

    lib.bcir_fp_model_copy_weights_out.argtypes = [ct.c_void_p, ct.POINTER(ct.c_float), ct.c_size_t]
    lib.bcir_fp_model_copy_weights_out.restype = ct.c_int
    lib.bcir_fp_model_copy_weights_in.argtypes = [ct.c_void_p, ct.POINTER(ct.c_float), ct.c_size_t]
    lib.bcir_fp_model_copy_weights_in.restype = ct.c_int
    lib.bcir_fp_model_copy_grads_out.argtypes = [ct.c_void_p, ct.POINTER(ct.c_float), ct.c_size_t]
    lib.bcir_fp_model_copy_grads_out.restype = ct.c_int

    lib.bcir_fp_model_apply_comp1_ptq.argtypes = [
        ct.c_void_p,
        ct.POINTER(ct.c_float),
        ct.c_int,
        ct.c_int,
        ct.c_int,
        ct.POINTER(ct.c_double),
        ct.POINTER(ct.c_double),
        ct.POINTER(ct.c_double),
    ]
    lib.bcir_fp_model_apply_comp1_ptq.restype = ct.c_int

    lib.bcir_fp_model_quantize_weights_by_role.argtypes = [
        ct.c_void_p,
        ct.POINTER(ct.c_float),
        ct.POINTER(PrecisionPolicy),
        ct.POINTER(QuantStats),
    ]
    lib.bcir_fp_model_quantize_weights_by_role.restype = ct.c_int

    lib.bcir_fp_model_eval.argtypes = [
        ct.c_void_p,
        ct.POINTER(ct.c_uint32),
        ct.POINTER(ct.c_uint32),
        ct.c_uint32,
        ct.POINTER(PrecisionPolicy),
        ct.c_int,
        ct.POINTER(ct.c_float),
        ct.POINTER(ct.c_double),
        ct.POINTER(EvalReport),
    ]
    lib.bcir_fp_model_eval.restype = ct.c_int

    lib.bcir_fp_model_train_step.argtypes = [
        ct.c_void_p,
        ct.POINTER(ct.c_uint32),
        ct.POINTER(ct.c_uint32),
        ct.c_uint32,
        ct.c_double,
        ct.c_double,
        ct.c_double,
        ct.POINTER(PrecisionPolicy),
        ct.POINTER(ct.c_int),
        ct.POINTER(StepReport),
    ]
    lib.bcir_fp_model_train_step.restype = ct.c_int

    lib.bcir_fp_model_packed_decode_bench.argtypes = [
        ct.c_void_p,
        ct.POINTER(ct.c_uint32),
        ct.c_uint32,
        ct.c_uint32,
        ct.c_int,
        ct.POINTER(PackedDecodeReport),
    ]
    lib.bcir_fp_model_packed_decode_bench.restype = ct.c_int

    lib.bcir_fp_model_layer_sensitivity.argtypes = [
        ct.c_void_p,
        ct.POINTER(ct.c_uint32),
        ct.c_uint32,
        ct.c_int,
        ct.POINTER(ct.c_double),
        ct.POINTER(ct.c_double),
        ct.POINTER(ct.c_double),
    ]
    lib.bcir_fp_model_layer_sensitivity.restype = ct.c_int

    _LIB = lib
    return lib


def make_policy(
    fmt: int = FMT_FP32,
    *,
    embed_fmt: Optional[int] = None,
    gdn_fmt: Optional[int] = None,
    mla_fmt: Optional[int] = None,
    mlp_fmt: Optional[int] = None,
    act_fmt: int = FMT_FP32,
    grad_fmt: int = FMT_FP32,
    master_mode: int = MASTER_FP32,
    opt_mode: int = OPT_ADAFACTOR_BF16,
    use_kahan_norm: int = 0,
    apt_enable: int = 0,
    aedaci_guard: int = 0,
    aedaci_kappa_thresh: float = 500.0,
    seed0: int = 0x13572468,
    seed1: int = 0x24681357,
    step_index: int = 0,
) -> PrecisionPolicy:
    p = PrecisionPolicy()
    p.embed_fmt = fmt if embed_fmt is None else embed_fmt
    p.gdn_fmt = fmt if gdn_fmt is None else gdn_fmt
    p.mla_fmt = fmt if mla_fmt is None else mla_fmt
    p.mlp_fmt = fmt if mlp_fmt is None else mlp_fmt
    p.act_fmt = act_fmt
    p.grad_fmt = grad_fmt
    p.master_mode = master_mode
    p.opt_mode = opt_mode
    p.use_kahan_norm = use_kahan_norm
    p.apt_enable = apt_enable
    p.aedaci_guard = aedaci_guard
    p.aedaci_kappa_thresh = aedaci_kappa_thresh
    p.philox_key[0] = seed0
    p.philox_key[1] = seed1
    p.step_index = step_index
    return p


def make_arch7d_400m_spec(threads: int = 2, seed: int = 42, mla_dr: int = 32) -> ModelSpec:
    """Canonical BCIR-Arch7d-400M (~405M params, 3:1 GDN-2 + MLA, d=1536, L=20 [15+5], h=24, ff=2368, dc=256)."""
    return ModelSpec(
        d=1536,
        layers=20,
        heads=24,
        kv_heads=4,
        ff=2368,
        mla_dc=256,
        mla_dr=mla_dr,
        gate_rank=64,
        vocab=256,
        is_gqa=0,
        seed=seed,
        threads=threads,
    )


def make_gqa_400m_spec(threads: int = 2, seed: int = 42) -> ModelSpec:
    """Parameter-matched GQA_Full-400M (~406M params, d=1536, L=20, h=24, kv_h=4, ff=3200)."""
    return ModelSpec(
        d=1536,
        layers=20,
        heads=24,
        kv_heads=4,
        ff=3200,
        mla_dc=0,
        mla_dr=0,
        gate_rank=0,
        vocab=256,
        is_gqa=1,
        seed=seed,
        threads=threads,
    )


def make_arch7d_10m_spec(threads: int = 2, seed: int = 42, mla_dr: int = 32) -> ModelSpec:
    """Canonical BCIR-Arch7d-10M (d=512, L=4 [3+1], h=8, ff=928, dc=128, gr=32)."""
    return ModelSpec(
        d=512,
        layers=4,
        heads=8,
        kv_heads=2,
        ff=928,
        mla_dc=128,
        mla_dr=mla_dr,
        gate_rank=32,
        vocab=256,
        is_gqa=0,
        seed=seed,
        threads=threads,
    )


class FpModel:
    def __init__(self, spec: ModelSpec, alloc_train_state: int = 0, opt_mode: int = OPT_ADAFACTOR_BF16):
        self.lib = get_lib()
        self.spec = spec
        self.ptr = self.lib.bcir_fp_model_create(ct.byref(spec), alloc_train_state, opt_mode)
        if not self.ptr:
            raise MemoryError("bcir_fp_model_create failed")
        self.n_params = int(self.lib.bcir_fp_model_n_params(self.ptr))
        self.mlp_params = int(self.lib.bcir_fp_model_mlp_params(self.ptr))
        self.gdn_params = int(self.lib.bcir_fp_model_gdn_params(self.ptr))
        self.mla_params = int(self.lib.bcir_fp_model_mla_params(self.ptr))
        self.embed_params = int(self.lib.bcir_fp_model_embed_params(self.ptr))
        self.kv_bytes_per_tok = int(self.lib.bcir_fp_model_kv_bytes_per_tok(self.ptr))
        self.rec_state_bytes = int(self.lib.bcir_fp_model_rec_state_bytes(self.ptr))
        self.persistent_train_bytes = int(self.lib.bcir_fp_model_persistent_train_bytes(self.ptr))

    def close(self) -> None:
        if self.ptr:
            self.lib.bcir_fp_model_destroy(self.ptr)
            self.ptr = None

    def __enter__(self) -> "FpModel":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def copy_weights_out(self) -> np.ndarray:
        arr = np.empty(self.n_params, dtype=np.float32)
        rc = self.lib.bcir_fp_model_copy_weights_out(
            self.ptr, arr.ctypes.data_as(ct.POINTER(ct.c_float)), self.n_params
        )
        if rc != 0:
            raise RuntimeError(f"copy_weights_out rc={rc}")
        return arr

    def copy_weights_in(self, arr: np.ndarray) -> None:
        arr = np.ascontiguousarray(arr, dtype=np.float32)
        rc = self.lib.bcir_fp_model_copy_weights_in(
            self.ptr, arr.ctypes.data_as(ct.POINTER(ct.c_float)), arr.size
        )
        if rc != 0:
            raise RuntimeError(f"copy_weights_in rc={rc}")

    def copy_grads_out(self) -> np.ndarray:
        arr = np.empty(self.n_params, dtype=np.float32)
        rc = self.lib.bcir_fp_model_copy_grads_out(
            self.ptr, arr.ctypes.data_as(ct.POINTER(ct.c_float)), self.n_params
        )
        if rc != 0:
            raise RuntimeError(f"copy_grads_out rc={rc}")
        return arr

    def eval_seq(
        self,
        tokens: np.ndarray,
        targets: np.ndarray,
        policy: PrecisionPolicy,
        *,
        use_f64_ref: bool = False,
        return_logits: bool = False,
        return_layer_rms: bool = False,
    ) -> Tuple[Dict[str, Any], Optional[np.ndarray], Optional[np.ndarray]]:
        toks = np.ascontiguousarray(tokens, dtype=np.uint32)
        tgts = np.ascontiguousarray(targets, dtype=np.uint32)
        T = int(toks.size)
        logits = np.empty((T, int(self.spec.vocab)), dtype=np.float32) if return_logits else None
        lrms = np.empty(int(self.spec.layers), dtype=np.float64) if return_layer_rms else None
        rep = EvalReport()
        rc = self.lib.bcir_fp_model_eval(
            self.ptr,
            toks.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            tgts.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            T,
            ct.byref(policy),
            1 if use_f64_ref else 0,
            logits.ctypes.data_as(ct.POINTER(ct.c_float)) if logits is not None else None,
            lrms.ctypes.data_as(ct.POINTER(ct.c_double)) if lrms is not None else None,
            ct.byref(rep),
        )
        if rc != 0:
            raise RuntimeError(f"bcir_fp_model_eval rc={rc}")
        out = {f: getattr(rep, f) for f, _ in EvalReport._fields_}
        return out, logits, lrms

    def train_step(
        self,
        tokens: np.ndarray,
        targets: np.ndarray,
        lr: float,
        weight_decay: float,
        grad_clip: float,
        policy: PrecisionPolicy,
        layer_fmts: Optional[np.ndarray] = None,
    ) -> Dict[str, Any]:
        toks = np.ascontiguousarray(tokens, dtype=np.uint32)
        tgts = np.ascontiguousarray(targets, dtype=np.uint32)
        rep = StepReport()
        lptr = (
            layer_fmts.ctypes.data_as(ct.POINTER(ct.c_int))
            if layer_fmts is not None
            else None
        )
        rc = self.lib.bcir_fp_model_train_step(
            self.ptr,
            toks.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            tgts.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            int(toks.size),
            float(lr),
            float(weight_decay),
            float(grad_clip),
            ct.byref(policy),
            lptr,
            ct.byref(rep),
        )
        if rc != 0:
            raise RuntimeError(f"bcir_fp_model_train_step rc={rc}")
        return {f: getattr(rep, f) for f, _ in StepReport._fields_}

    def apply_comp1(
        self,
        src_fp32: np.ndarray,
        *,
        apply_iwi5: bool = False,
        roles_mask: int = 8,
        other_roles_fmt: int = FMT_BCIRQ8,
    ) -> Dict[str, float]:
        src = np.ascontiguousarray(src_fp32, dtype=np.float32)
        mib, bpw, gam = ct.c_double(0.0), ct.c_double(0.0), ct.c_double(1.0)
        rc = self.lib.bcir_fp_model_apply_comp1_ptq(
            self.ptr,
            src.ctypes.data_as(ct.POINTER(ct.c_float)),
            1 if apply_iwi5 else 0,
            int(roles_mask),
            int(other_roles_fmt),
            ct.byref(mib),
            ct.byref(bpw),
            ct.byref(gam),
        )
        if rc != 0:
            raise RuntimeError(f"apply_comp1 rc={rc}")
        return {"comp1_mib": mib.value, "eff_bpw": bpw.value, "mean_iwi5_gamma": gam.value}

    def quantize_weights_by_role(
        self, src_fp32: np.ndarray, policy: PrecisionPolicy
    ) -> Dict[str, Any]:
        src = np.ascontiguousarray(src_fp32, dtype=np.float32)
        qs = QuantStats()
        rc = self.lib.bcir_fp_model_quantize_weights_by_role(
            self.ptr,
            src.ctypes.data_as(ct.POINTER(ct.c_float)),
            ct.byref(policy),
            ct.byref(qs),
        )
        if rc != 0:
            raise RuntimeError(f"quantize_weights_by_role rc={rc}")
        return {f: getattr(qs, f) for f, _ in QuantStats._fields_}

    def packed_decode_bench(
        self, seed_tokens: np.ndarray, n_decode_steps: int, fmt: int
    ) -> Dict[str, Any]:
        toks = np.ascontiguousarray(seed_tokens, dtype=np.uint32)
        rep = PackedDecodeReport()
        rc = self.lib.bcir_fp_model_packed_decode_bench(
            self.ptr,
            toks.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            int(toks.size),
            int(n_decode_steps),
            int(fmt),
            ct.byref(rep),
        )
        if rc != 0:
            raise RuntimeError(f"packed_decode_bench fmt={fmt} rc={rc}")
        return {f: getattr(rep, f) for f, _ in PackedDecodeReport._fields_}

    def layer_sensitivity(self, tokens: np.ndarray, probe_fmt: int) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        toks = np.ascontiguousarray(tokens, dtype=np.uint32)
        L = int(self.spec.layers)
        loc = np.empty(L, dtype=np.float64)
        lip = np.empty(L, dtype=np.float64)
        ms = np.empty(L, dtype=np.float64)
        rc = self.lib.bcir_fp_model_layer_sensitivity(
            self.ptr,
            toks.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            int(toks.size),
            int(probe_fmt),
            loc.ctypes.data_as(ct.POINTER(ct.c_double)),
            lip.ctypes.data_as(ct.POINTER(ct.c_double)),
            ms.ctypes.data_as(ct.POINTER(ct.c_double)),
        )
        if rc != 0:
            raise RuntimeError(f"layer_sensitivity rc={rc}")
        return loc, lip, ms


def logit_divergence(ref_logits: np.ndarray, cand_logits: np.ndarray) -> Dict[str, float]:
    r = np.asarray(ref_logits, dtype=np.float64)
    c = np.asarray(cand_logits, dtype=np.float64)
    diff = c - r
    max_abs = float(np.max(np.abs(diff)))
    rel_l2 = float(np.linalg.norm(diff) / max(1e-12, float(np.linalg.norm(r))))
    # Softmax KL(p_ref || p_cand) averaged over tokens
    r_m = r - np.max(r, axis=-1, keepdims=True)
    c_m = c - np.max(c, axis=-1, keepdims=True)
    pr = np.exp(r_m)
    pr /= np.sum(pr, axis=-1, keepdims=True)
    pc = np.exp(c_m)
    pc /= np.sum(pc, axis=-1, keepdims=True)
    kl = float(np.mean(np.sum(pr * (np.log(np.maximum(pr, 1e-15)) - np.log(np.maximum(pc, 1e-15))), axis=-1)))
    top1 = float(np.mean(np.argmax(r, axis=-1) == np.argmax(c, axis=-1)))
    return {"max_abs_logit": max_abs, "rel_l2_logit": rel_l2, "kl_vs_ref": kl, "top1_agree": top1}


_WIKI_CACHE: Dict[str, np.ndarray] = {}


def load_wikitext_bytes(split: str) -> np.ndarray:
    if split in _WIKI_CACHE:
        return _WIKI_CACHE[split]
    import pyarrow.parquet as pq

    path = WIKITEXT_DIR / f"wikitext2-{split}.parquet"
    if not path.exists():
        raise FileNotFoundError(f"Missing {path}")
    tbl = pq.read_table(path)
    raw = "\n".join(s for s in tbl.column(0).to_pylist() if s).encode("utf-8")
    arr = np.frombuffer(raw, dtype=np.uint8).astype(np.uint32)
    _WIKI_CACHE[split] = arr
    return arr


def peak_rss_mib() -> float:
    return float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) / 1024.0


def host_provenance() -> Dict[str, Any]:
    cpu_model = platform.processor()
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu_model = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    cc_ver = subprocess.check_output(["cc", "--version"], text=True).splitlines()[0].strip()
    return {
        "cpu_model": cpu_model,
        "cpu_cores": os.cpu_count() or 2,
        "platform": platform.platform(),
        "compiler": cc_ver,
        "cflags": "-std=c11 -O3 -mavx2 -mfma -mf16c -ffp-contract=off -fno-math-errno -Wall -Wextra -Wpedantic -Werror",
        "rng_source": "BCIR runtime/c/bcir_rng.c (Philox4x32-10, freestanding C11)",
    }


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def write_csv(path: Path, rows: Sequence[Dict[str, Any]], fieldnames: Sequence[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames, lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()
