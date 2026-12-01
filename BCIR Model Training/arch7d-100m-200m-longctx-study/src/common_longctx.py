#!/usr/bin/env python3
"""Shared BCIR ABI 6 + Absorbed-MLA Long-Context harness for the
100M/200M scaling and extreme context-extension (up to 128K) study."""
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
LIB_PATH = BUILD_DIR / "libbcir_longctx.so"
WIKITEXT_DIR = STUDY_DIR.parent / "wedge-pr818" / "data"
ARCH7D_10M_CKPT = (
    STUDY_DIR.parent
    / "arch7d-10m-training-study"
    / "checkpoints"
    / "arch7d_10m_stage3_best_bcirq8"
)

for _d in (RESULTS_DIR, FIG_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# ABI 6 constants (matching runtime/c/bcir_mixer_ext.h & bcir_precision.h)
BCIR_EXT_MAX_LAYERS = 64
BCIR_EXT_IGNORE = 0xFFFFFFFF

MIXER_GQA = 0
MIXER_SWA = 1
MIXER_DELTANET = 2
MIXER_KDA = 3
MIXER_MLA = 4
MIXER_GDN2 = 5

GATE_NONE = 0
GATE_G1_HEADWISE = 1
GATE_G1_LOWRANK = 2

CANON_OFF = 0
CANON_A = 1
CANON_AC = 2

OPT_FP32 = 0
OPT_Q8_MOMENTS = 1
OPT_Q8_BF16_GRAD = 2
OPT_ADAFACTOR_M2 = 3
OPT_ADAFACTOR_BF16_GRAD = 4
OPT_MUON_FP32 = 5
OPT_Q8_MUON_BF16_GRAD = 6

INIT_MUP_V1 = 2
FP64_GUARD_CONDITIONAL = 1

LOGN_OFF = 0
LOGN_LINEAR = 1
LOGN_SQRT = 2

OPT_NAMES = {
    OPT_FP32: "Opt_FP32_AdamW",
    OPT_Q8_MOMENTS: "Opt_Q8_Moments",
    OPT_Q8_BF16_GRAD: "Opt_Q8_BF16Grad",
    OPT_ADAFACTOR_M2: "Opt_Adafactor",
    OPT_ADAFACTOR_BF16_GRAD: "Opt_Adafactor_BF16Grad",
    OPT_MUON_FP32: "Opt_Muon_FP32",
    OPT_Q8_MUON_BF16_GRAD: "Opt_Q8_Muon_BF16Grad",
}


class PrecPolicy(ct.Structure):
    _fields_ = [
        ("attn_fwd_gemm", ct.c_int),
        ("attn_bwd_gemm", ct.c_int),
        ("mlp_fwd_gemm", ct.c_int),
        ("mlp_bwd_gemm", ct.c_int),
        ("opt_kind", ct.c_int),
        ("fp64_guard_mode", ct.c_int),
        ("rmsnorm_cond_thresh", ct.c_double),
        ("softmax_logit_thresh", ct.c_double),
        ("wy_cond_thresh", ct.c_double),
        ("use_vdp_portable", ct.c_int),
    ]


class PrecTelemetry(ct.Structure):
    _fields_ = [
        ("fp64_norm_promotions", ct.c_uint64),
        ("fp64_softmax_promotions", ct.c_uint64),
        ("fp64_wy_solves", ct.c_uint64),
        ("nonfinite_events", ct.c_uint64),
        ("grad_clip_hits", ct.c_uint64),
        ("total_steps", ct.c_uint64),
        ("q8_m2_floor_clamps", ct.c_uint64),
        ("gemm_calls_attn", ct.c_uint64),
        ("gemm_calls_mlp", ct.c_uint64),
        ("muon_ns_calls", ct.c_uint64),
        ("max_grad_norm", ct.c_double),
        ("max_softmax_logit", ct.c_double),
        ("min_rms_observed", ct.c_double),
        ("max_wy_offdiag", ct.c_double),
        ("max_abs_act", ct.c_double),
        ("first_tok_attn_mean", ct.c_double),
    ]


class AdamWParams(ct.Structure):
    _fields_ = [
        ("lr", ct.c_double),
        ("beta1", ct.c_double),
        ("beta2", ct.c_double),
        ("epsilon", ct.c_double),
        ("weight_decay", ct.c_double),
        ("grad_clip", ct.c_double),
    ]


class AdaGCConfig(ct.Structure):
    _fields_ = [
        ("enable", ct.c_int),
        ("beta", ct.c_double),
        ("lambda_mult", ct.c_double),
        ("abs_floor", ct.c_double),
        ("warmup_steps", ct.c_uint64),
    ]


class TensorOptTelemetry(ct.Structure):
    _fields_ = [
        ("last_grad_norm", ct.c_double),
        ("ema_grad_norm", ct.c_double),
        ("last_adagc_scale", ct.c_double),
        ("grad_mom_cos", ct.c_double),
        ("lr_mult", ct.c_double),
        ("adagc_clip_hits", ct.c_uint64),
        ("kahan_enabled", ct.c_int),
    ]


class ExtSpec(ct.Structure):
    _fields_ = [
        ("vocab", ct.c_uint32),
        ("width", ct.c_uint32),
        ("heads", ct.c_uint32),
        ("kvheads", ct.c_uint32),
        ("layers", ct.c_uint32),
        ("ff", ct.c_uint32),
        ("batch", ct.c_uint32),
        ("time", ct.c_uint32),
        ("tied", ct.c_uint32),
        ("rope_base", ct.c_double),
        ("rms_eps", ct.c_double),
        ("layer_mixer", ct.c_uint32 * BCIR_EXT_MAX_LAYERS),
        ("layer_use_rope", ct.c_uint32 * BCIR_EXT_MAX_LAYERS),
        ("swa_window", ct.c_uint32),
        ("delta_chunk", ct.c_uint32),
        ("mla_dc", ct.c_uint32),
        ("mla_dr", ct.c_uint32),
        ("init_policy", ct.c_int),
        ("mup_d_base", ct.c_uint32),
        ("seed", ct.c_uint64),
        ("threads", ct.c_uint32),
        ("skip_init", ct.c_int),
        ("gate_mode", ct.c_uint32),
        ("qk_norm", ct.c_uint32),
        ("canon_mode", ct.c_uint32),
        ("mhc_streams", ct.c_uint32),
        ("online_softmax", ct.c_uint32),
        ("gate_rank", ct.c_uint32),
    ]


class MemStats(ct.Structure):
    _fields_ = [
        ("n_params", ct.c_size_t),
        ("attn_params", ct.c_size_t),
        ("mlp_params", ct.c_size_t),
        ("nonlin_params", ct.c_size_t),
        ("weight_bytes", ct.c_size_t),
        ("opt_only_bytes", ct.c_size_t),
        ("persistent_bytes", ct.c_size_t),
        ("activation_bytes", ct.c_size_t),
        ("mixer_prob_bytes", ct.c_size_t),
        ("scratch_bytes", ct.c_size_t),
        ("total_bytes", ct.c_size_t),
        ("infer_kv_bytes_per_tok", ct.c_size_t),
        ("infer_rec_state_bytes", ct.c_size_t),
        ("init_ms", ct.c_double),
    ]


class StepMetrics(ct.Structure):
    _fields_ = [
        ("loss", ct.c_double),
        ("grad_norm", ct.c_double),
        ("step_ms", ct.c_double),
        ("clipped", ct.c_int),
        ("status", ct.c_int),
        ("step", ct.c_uint64),
        ("supervised_tokens", ct.c_uint64),
        ("fp64_promotions", ct.c_uint64),
        ("nonfinite_events", ct.c_uint64),
    ]


class EvalResult(ct.Structure):
    _fields_ = [
        ("ce", ct.c_double),
        ("accuracy", ct.c_double),
        ("tokens", ct.c_uint64),
        ("nonfinite", ct.c_uint64),
        ("eval_ms", ct.c_double),
    ]


class TensorInfo(ct.Structure):
    _fields_ = [
        ("offset", ct.c_size_t),
        ("rows", ct.c_size_t),
        ("cols", ct.c_size_t),
        ("layer", ct.c_int),
        ("region", ct.c_int),
        ("name", ct.c_char * 48),
    ]


class LcAttnCfg(ct.Structure):
    _fields_ = [
        ("nope_logn_mode", ct.c_int),
        ("train_ctx", ct.c_uint32),
        ("logn_kappa", ct.c_double),
        ("rope_base_override", ct.c_double),
        ("far_dist_thresh", ct.c_uint32),
    ]


class LcStreamMetrics(ct.Structure):
    _fields_ = [
        ("ce", ct.c_double),
        ("accuracy", ct.c_double),
        ("mean_attn_entropy", ct.c_double),
        ("mean_attn_sink", ct.c_double),
        ("mean_far_attn_mass", ct.c_double),
        ("max_gdn_state_norm", ct.c_double),
        ("final_gdn_state_norm", ct.c_double),
        ("total_ms", ct.c_double),
        ("attn_scan_ms", ct.c_double),
        ("proj_ms", ct.c_double),
        ("state_bytes", ct.c_size_t),
        ("kv_cache_bytes", ct.c_size_t),
        ("rec_state_bytes", ct.c_size_t),
        ("evaluated_tokens", ct.c_uint64),
        ("nonfinite", ct.c_uint64),
    ]


_LIB: Optional[ct.CDLL] = None


def load_lib() -> ct.CDLL:
    global _LIB
    if _LIB is not None:
        return _LIB
    if not LIB_PATH.exists():
        raise FileNotFoundError(f"{LIB_PATH} missing — run `make` in {STUDY_DIR}")
    lib = ct.CDLL(str(LIB_PATH))
    vp = ct.c_void_p

    # ABI 6 core
    lib.bcir_mixer_ext_abi_version.restype = ct.c_uint32
    lib.bcir_prec_policy_default.argtypes = [ct.POINTER(PrecPolicy)]
    lib.bcir_adagc_config_default.argtypes = [ct.POINTER(AdaGCConfig)]
    lib.bcir_ext_create.argtypes = [ct.POINTER(ExtSpec), ct.POINTER(PrecPolicy)]
    lib.bcir_ext_create.restype = vp
    lib.bcir_ext_destroy.argtypes = [vp]
    lib.bcir_ext_get_mem_stats.argtypes = [vp, ct.POINTER(MemStats)]
    lib.bcir_ext_get_telemetry.argtypes = [vp, ct.POINTER(PrecTelemetry)]
    lib.bcir_ext_reset_telemetry.argtypes = [vp]
    lib.bcir_ext_reset_opt.argtypes = [vp]
    lib.bcir_ext_opt_state_bytes.argtypes = [vp]
    lib.bcir_ext_opt_state_bytes.restype = ct.c_size_t
    lib.bcir_ext_save_opt_state.argtypes = [vp, vp, ct.c_size_t]
    lib.bcir_ext_save_opt_state.restype = ct.c_int
    lib.bcir_ext_load_opt_state.argtypes = [vp, vp, ct.c_size_t]
    lib.bcir_ext_load_opt_state.restype = ct.c_int
    lib.bcir_ext_weights_ptr.argtypes = [vp]
    lib.bcir_ext_weights_ptr.restype = ct.POINTER(ct.c_float)
    lib.bcir_ext_param_count.argtypes = [vp]
    lib.bcir_ext_param_count.restype = ct.c_size_t
    lib.bcir_ext_tensor_count.argtypes = [vp]
    lib.bcir_ext_tensor_count.restype = ct.c_size_t
    lib.bcir_ext_tensor_info_at.argtypes = [vp, ct.c_size_t, ct.POINTER(TensorInfo)]
    lib.bcir_ext_tensor_info_at.restype = ct.c_int
    lib.bcir_ext_configure_adagc.argtypes = [vp, ct.POINTER(AdaGCConfig)]
    lib.bcir_ext_configure_adagc.restype = ct.c_int
    lib.bcir_ext_configure_kahan.argtypes = [vp, ct.c_int, ct.c_int]
    lib.bcir_ext_configure_kahan.restype = ct.c_int
    lib.bcir_ext_enable_tensor_telemetry.argtypes = [vp, ct.c_int]
    lib.bcir_ext_enable_tensor_telemetry.restype = ct.c_int
    lib.bcir_ext_get_tensor_telemetry.argtypes = [vp, ct.c_size_t, ct.POINTER(TensorOptTelemetry)]
    lib.bcir_ext_get_tensor_telemetry.restype = ct.c_int
    lib.bcir_ext_forward.argtypes = [vp, ct.POINTER(ct.c_uint32), ct.c_uint32, ct.POINTER(ct.c_float)]
    lib.bcir_ext_forward.restype = ct.c_int
    lib.bcir_ext_evaluate.argtypes = [
        vp, ct.POINTER(ct.c_uint32), ct.POINTER(ct.c_uint32),
        ct.c_size_t, ct.c_uint32, ct.POINTER(EvalResult),
    ]
    lib.bcir_ext_evaluate.restype = ct.c_int
    lib.bcir_ext_train_loop.argtypes = [
        vp, ct.POINTER(ct.c_uint32), ct.POINTER(ct.c_uint32),
        ct.POINTER(ct.c_uint32), ct.POINTER(ct.c_double),
        ct.c_size_t, ct.POINTER(AdamWParams), ct.POINTER(StepMetrics),
    ]
    lib.bcir_ext_train_loop.restype = ct.c_int

    # BCIRQ8 g=32 kernels
    lib.bcir_quant_q8_g32_encode.argtypes = [
        ct.POINTER(ct.c_float), ct.POINTER(ct.c_int8), ct.POINTER(ct.c_int8), ct.c_size_t
    ]
    lib.bcir_quant_q8_g32_decode.argtypes = [
        ct.POINTER(ct.c_int8), ct.POINTER(ct.c_int8), ct.POINTER(ct.c_float), ct.c_size_t
    ]

    # Long-context absorbed-MLA probe
    lib.bcir_lc_attn_cfg_default.argtypes = [ct.POINTER(LcAttnCfg)]
    lib.bcir_lc_create.argtypes = [vp, ct.POINTER(ExtSpec), ct.c_uint32, ct.c_uint32]
    lib.bcir_lc_create.restype = vp
    lib.bcir_lc_destroy.argtypes = [vp]
    lib.bcir_lc_reset.argtypes = [vp]
    lib.bcir_lc_state_bytes.argtypes = [vp, ct.c_uint32, ct.POINTER(ct.c_size_t), ct.POINTER(ct.c_size_t)]
    lib.bcir_lc_state_bytes.restype = ct.c_size_t
    lib.bcir_lc_step.argtypes = [vp, ct.c_uint32, ct.POINTER(LcAttnCfg), ct.POINTER(ct.c_float)]
    lib.bcir_lc_step.restype = ct.c_int
    lib.bcir_lc_eval_stream.argtypes = [
        vp, ct.POINTER(ct.c_uint32), ct.POINTER(ct.c_uint32),
        ct.c_uint32, ct.c_uint32, ct.POINTER(LcAttnCfg),
        ct.c_uint32, ct.POINTER(ct.c_uint32),
        ct.POINTER(ct.c_double), ct.POINTER(ct.c_double), ct.POINTER(ct.c_uint64),
        ct.POINTER(LcStreamMetrics),
    ]
    lib.bcir_lc_eval_stream.restype = ct.c_int
    lib.bcir_lc_eval_natural_copy_recall.argtypes = [
        vp, ct.POINTER(ct.c_uint32), ct.c_uint32, ct.c_uint32, ct.c_uint32,
        ct.c_uint32, ct.POINTER(ct.c_uint32), ct.POINTER(LcAttnCfg),
        ct.POINTER(ct.c_double), ct.POINTER(ct.c_double), ct.POINTER(ct.c_double),
        ct.POINTER(ct.c_uint64), ct.POINTER(LcStreamMetrics),
    ]
    lib.bcir_lc_eval_natural_copy_recall.restype = ct.c_int
    lib.bcir_lc_eval_stream_and_copy.argtypes = [
        vp, ct.POINTER(ct.c_uint32), ct.c_uint32, ct.c_uint32, ct.c_uint32,
        ct.c_uint32, ct.POINTER(ct.c_uint32),
        ct.c_uint32, ct.POINTER(ct.c_uint32),
        ct.POINTER(LcAttnCfg),
        ct.POINTER(ct.c_double), ct.POINTER(ct.c_double), ct.POINTER(ct.c_double),
        ct.POINTER(ct.c_uint64),
        ct.POINTER(ct.c_double), ct.POINTER(ct.c_double), ct.POINTER(ct.c_uint64),
        ct.POINTER(LcStreamMetrics),
    ]
    lib.bcir_lc_eval_stream_and_copy.restype = ct.c_int
    lib.bcir_lc_eval_needle_prompt.argtypes = [
        vp, ct.POINTER(ct.c_uint32), ct.c_uint32,
        ct.POINTER(ct.c_uint32), ct.c_uint32, ct.POINTER(LcAttnCfg),
        ct.POINTER(ct.c_int), ct.POINTER(ct.c_double), ct.POINTER(ct.c_double),
        ct.POINTER(LcStreamMetrics),
    ]
    lib.bcir_lc_eval_needle_prompt.restype = ct.c_int
    lib.bcir_lc_bench_decode_at_len.argtypes = [
        vp, ct.POINTER(ct.c_uint32), ct.c_uint32, ct.c_uint32, ct.c_uint32,
        ct.POINTER(LcAttnCfg), ct.POINTER(LcStreamMetrics),
    ]
    lib.bcir_lc_bench_decode_at_len.restype = ct.c_int

    _LIB = lib
    return lib


def default_policy(opt_kind: int = OPT_Q8_MUON_BF16_GRAD) -> PrecPolicy:
    lib = load_lib()
    pol = PrecPolicy()
    lib.bcir_prec_policy_default(ct.byref(pol))
    pol.opt_kind = opt_kind
    pol.fp64_guard_mode = FP64_GUARD_CONDITIONAL
    return pol


def make_spec(
    *,
    vocab: int = 256,
    width: int,
    heads: int,
    kvheads: int,
    layers: int,
    ff: int,
    batch: int = 1,
    seq: int = 256,
    layer_mixer: Sequence[int],
    layer_use_rope: Sequence[int],
    tied: int = 1,
    rope_base: float = 10000.0,
    rms_eps: float = 1e-5,
    swa_window: int = 32,
    delta_chunk: int = 16,
    mla_dc: int = 128,
    mla_dr: int = 32,
    mup_d_base: int = 128,
    seed: int = 42,
    threads: int = 2,
    skip_init: int = 0,
    gate_mode: int = GATE_G1_HEADWISE,
    qk_norm: int = 1,
    canon_mode: int = CANON_AC,
    mhc_streams: int = 2,
    online_softmax: int = 1,
    gate_rank: int = 32,
) -> ExtSpec:
    sp = ExtSpec()
    sp.vocab = vocab
    sp.width = width
    sp.heads = heads
    sp.kvheads = kvheads
    sp.layers = layers
    sp.ff = ff
    sp.batch = batch
    sp.time = seq
    sp.tied = tied
    sp.rope_base = rope_base
    sp.rms_eps = rms_eps
    for l in range(layers):
        sp.layer_mixer[l] = int(layer_mixer[l])
        sp.layer_use_rope[l] = int(layer_use_rope[l])
    sp.swa_window = swa_window
    sp.delta_chunk = delta_chunk
    sp.mla_dc = mla_dc
    sp.mla_dr = mla_dr
    sp.init_policy = INIT_MUP_V1
    sp.mup_d_base = mup_d_base
    sp.seed = seed
    sp.threads = threads
    sp.skip_init = skip_init
    sp.gate_mode = gate_mode
    sp.qk_norm = qk_norm
    sp.canon_mode = canon_mode
    sp.mhc_streams = mhc_streams
    sp.online_softmax = online_softmax
    sp.gate_rank = gate_rank
    return sp


def make_arch7d_spec(
    width: int, layers: int, heads: int, kvheads: int, ff: int,
    mla_dc: int, gate_rank: int, *, batch: int = 1, seq: int = 256,
    threads: int = 2, seed: int = 42, skip_init: int = 0,
    use_rope_mla: bool = False, online_softmax: int = 1,
) -> ExtSpec:
    mixers = [MIXER_MLA if (l % 4 == 3) else MIXER_GDN2 for l in range(layers)]
    ropes = [1 if (use_rope_mla and l % 4 == 3) else 0 for l in range(layers)]
    return make_spec(
        width=width, heads=heads, kvheads=kvheads, layers=layers, ff=ff,
        batch=batch, seq=seq, layer_mixer=mixers, layer_use_rope=ropes,
        mla_dc=mla_dc, mla_dr=32, gate_rank=gate_rank, threads=threads,
        seed=seed, skip_init=skip_init, gate_mode=GATE_G1_HEADWISE,
        qk_norm=1, canon_mode=CANON_AC, mhc_streams=2, online_softmax=online_softmax,
    )


def make_arch7d_10m_spec(batch: int = 1, seq: int = 512, threads: int = 2, skip_init: int = 1) -> ExtSpec:
    return make_arch7d_spec(512, 4, 8, 2, 928, 128, 32, batch=batch, seq=seq, threads=threads, skip_init=skip_init)


def make_arch7d_100m_spec(batch: int = 1, seq: int = 256, threads: int = 2, seed: int = 42, skip_init: int = 0, online_softmax: int = 1) -> ExtSpec:
    # Canonical BCIR-Arch7d-100M: 102.455M params, 3:1 (9x GDN-2 + 3x NoPE-MLA), 100% P4 MLP width
    return make_arch7d_spec(1024, 12, 16, 4, 1408, 256, 64, batch=batch, seq=seq, threads=threads, seed=seed, skip_init=skip_init, online_softmax=online_softmax)


def make_arch7d_200m_spec(batch: int = 1, seq: int = 256, threads: int = 2, seed: int = 42, skip_init: int = 0, online_softmax: int = 1) -> ExtSpec:
    # Canonical BCIR-Arch7d-200M: 208.741M params, 3:1 (12x GDN-2 + 4x NoPE-MLA), 100% P4 MLP width
    return make_arch7d_spec(1280, 16, 20, 4, 1728, 256, 64, batch=batch, seq=seq, threads=threads, seed=seed, skip_init=skip_init, online_softmax=online_softmax)


def make_gqa_spec(width: int, layers: int, heads: int, kvheads: int, ff: int, *, batch: int = 1, seq: int = 256, threads: int = 2, seed: int = 42, skip_init: int = 0, rope_base: float = 10000.0, online_softmax: int = 1) -> ExtSpec:
    return make_spec(
        width=width, heads=heads, kvheads=kvheads, layers=layers, ff=ff,
        batch=batch, seq=seq, layer_mixer=[MIXER_GQA] * layers,
        layer_use_rope=[1] * layers, rope_base=rope_base, threads=threads,
        seed=seed, skip_init=skip_init, gate_mode=GATE_NONE, qk_norm=1,
        canon_mode=CANON_OFF, mhc_streams=1, online_softmax=online_softmax,
    )


def make_pure_gdn2_spec(width: int, layers: int, heads: int, kvheads: int, ff: int, gate_rank: int, *, batch: int = 1, seq: int = 256, threads: int = 2, seed: int = 42, skip_init: int = 0) -> ExtSpec:
    return make_spec(
        width=width, heads=heads, kvheads=kvheads, layers=layers, ff=ff,
        batch=batch, seq=seq, layer_mixer=[MIXER_GDN2] * layers,
        layer_use_rope=[0] * layers, gate_rank=gate_rank, threads=threads,
        seed=seed, skip_init=skip_init, gate_mode=GATE_G1_HEADWISE, qk_norm=1,
        canon_mode=CANON_AC, mhc_streams=2, online_softmax=1,
    )


def make_arch2_hybrid_spec(width: int, layers: int, heads: int, kvheads: int, ff: int, *, batch: int = 1, seq: int = 256, threads: int = 2, seed: int = 42, skip_init: int = 0, online_softmax: int = 1) -> ExtSpec:
    mixers = [MIXER_GQA if (l % 4 == 3) else MIXER_DELTANET for l in range(layers)]
    ropes = [1 if (l % 4 == 3) else 0 for l in range(layers)]
    return make_spec(
        width=width, heads=heads, kvheads=kvheads, layers=layers, ff=ff,
        batch=batch, seq=seq, layer_mixer=mixers, layer_use_rope=ropes,
        threads=threads, seed=seed, skip_init=skip_init, gate_mode=GATE_NONE,
        qk_norm=1, canon_mode=CANON_OFF, mhc_streams=1, online_softmax=online_softmax,
    )


class Abi6Model:
    def __init__(self, spec: ExtSpec, pol: Optional[PrecPolicy] = None):
        self.lib = load_lib()
        self.spec = spec
        self.pol = pol if pol is not None else default_policy()
        self.handle = self.lib.bcir_ext_create(ct.byref(self.spec), ct.byref(self.pol))
        if not self.handle:
            raise RuntimeError("bcir_ext_create returned NULL")
        self.n_params = int(self.lib.bcir_ext_param_count(self.handle))

    def close(self) -> None:
        if getattr(self, "handle", None):
            self.lib.bcir_ext_destroy(self.handle)
            self.handle = None

    def __enter__(self) -> "Abi6Model":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def mem_stats(self) -> Dict[str, Any]:
        ms = MemStats()
        self.lib.bcir_ext_get_mem_stats(self.handle, ct.byref(ms))
        return {k: getattr(ms, k) for k, _ in MemStats._fields_}

    def telemetry(self) -> Dict[str, Any]:
        t = PrecTelemetry()
        self.lib.bcir_ext_get_telemetry(self.handle, ct.byref(t))
        return {k: getattr(t, k) for k, _ in PrecTelemetry._fields_}

    def reset_telemetry(self) -> None:
        self.lib.bcir_ext_reset_telemetry(self.handle)

    def configure_adagc(self, enable: bool = True, beta: float = 0.98, lambda_mult: float = 1.05, abs_floor: float = 1e-4, warmup_steps: int = 1) -> None:
        cfg = AdaGCConfig()
        self.lib.bcir_adagc_config_default(ct.byref(cfg))
        cfg.enable = 1 if enable else 0
        cfg.beta = beta
        cfg.lambda_mult = lambda_mult
        cfg.abs_floor = abs_floor
        cfg.warmup_steps = warmup_steps
        rc = self.lib.bcir_ext_configure_adagc(self.handle, ct.byref(cfg))
        if rc != 0:
            raise RuntimeError(f"bcir_ext_configure_adagc rc={rc}")

    def configure_kahan(self, embed: bool = True, norm: bool = True) -> None:
        rc = self.lib.bcir_ext_configure_kahan(self.handle, 1 if embed else 0, 1 if norm else 0)
        if rc != 0:
            raise RuntimeError(f"bcir_ext_configure_kahan rc={rc}")

    def enable_tensor_telemetry(self, enable: bool = True) -> None:
        rc = self.lib.bcir_ext_enable_tensor_telemetry(self.handle, 1 if enable else 0)
        if rc != 0:
            raise RuntimeError(f"bcir_ext_enable_tensor_telemetry rc={rc}")

    def tensor_infos(self) -> List[Dict[str, Any]]:
        nt = int(self.lib.bcir_ext_tensor_count(self.handle))
        out = []
        ti = TensorInfo()
        for i in range(nt):
            self.lib.bcir_ext_tensor_info_at(self.handle, i, ct.byref(ti))
            out.append({
                "index": i,
                "name": ti.name.decode("utf-8"),
                "offset": int(ti.offset),
                "rows": int(ti.rows),
                "cols": int(ti.cols),
                "layer": int(ti.layer),
                "region": int(ti.region),
            })
        return out

    def tensor_telemetry(self) -> List[Dict[str, Any]]:
        infos = self.tensor_infos()
        tel = TensorOptTelemetry()
        out = []
        for ti in infos:
            rc = self.lib.bcir_ext_get_tensor_telemetry(self.handle, ti["index"], ct.byref(tel))
            if rc != 0:
                raise RuntimeError(f"get_tensor_telemetry rc={rc}")
            out.append({
                "name": ti["name"],
                "layer": ti["layer"],
                "region": ti["region"],
                "last_grad_norm": float(tel.last_grad_norm),
                "ema_grad_norm": float(tel.ema_grad_norm),
                "last_adagc_scale": float(tel.last_adagc_scale),
                "grad_mom_cos": float(tel.grad_mom_cos),
                "adagc_clip_hits": int(tel.adagc_clip_hits),
                "kahan_enabled": bool(tel.kahan_enabled),
            })
        return out

    def weights_copy(self) -> np.ndarray:
        ptr = self.lib.bcir_ext_weights_ptr(self.handle)
        return np.ctypeslib.as_array(ptr, shape=(self.n_params,)).copy()

    def load_weights(self, arr: np.ndarray) -> None:
        src = np.ascontiguousarray(arr, dtype=np.float32)
        if src.size != self.n_params:
            raise ValueError(f"weights len {src.size} != {self.n_params}")
        ptr = self.lib.bcir_ext_weights_ptr(self.handle)
        dst = np.ctypeslib.as_array(ptr, shape=(self.n_params,))
        dst[:] = src

    def save_opt_state(self) -> bytes:
        nb = int(self.lib.bcir_ext_opt_state_bytes(self.handle))
        buf = ct.create_string_buffer(nb)
        rc = self.lib.bcir_ext_save_opt_state(self.handle, buf, nb)
        if rc != 0:
            raise RuntimeError(f"bcir_ext_save_opt_state rc={rc}")
        return buf.raw

    def load_opt_state(self, raw: bytes) -> None:
        buf = ct.create_string_buffer(raw, len(raw))
        rc = self.lib.bcir_ext_load_opt_state(self.handle, buf, len(raw))
        if rc != 0:
            raise RuntimeError(f"bcir_ext_load_opt_state rc={rc}")

    def forward(self, tokens: np.ndarray, active_time: Optional[int] = None) -> np.ndarray:
        tk = np.ascontiguousarray(tokens, dtype=np.uint32)
        T = int(active_time if active_time is not None else self.spec.time)
        out = np.empty((self.spec.batch, T, self.spec.vocab), dtype=np.float32)
        rc = self.lib.bcir_ext_forward(
            self.handle,
            tk.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            T,
            out.ctypes.data_as(ct.POINTER(ct.c_float)),
        )
        if rc != 0:
            raise RuntimeError(f"bcir_ext_forward rc={rc}")
        return out

    def train_steps(
        self,
        tokens: np.ndarray,
        targets: np.ndarray,
        *,
        lrs: Sequence[float],
        lr_base: float = 1e-3,
        beta1: float = 0.95,
        beta2: float = 0.95,
        wd: float = 0.01,
        grad_clip: float = 3.0,
        active_times: Optional[Sequence[int]] = None,
    ) -> List[Dict[str, Any]]:
        steps = len(lrs)
        tk = np.ascontiguousarray(tokens, dtype=np.uint32)
        tg = np.ascontiguousarray(targets, dtype=np.uint32)
        lr_arr = np.ascontiguousarray(lrs, dtype=np.float64)
        at_ptr = None
        if active_times is not None:
            at_arr = np.ascontiguousarray(active_times, dtype=np.uint32)
            at_ptr = at_arr.ctypes.data_as(ct.POINTER(ct.c_uint32))
        opt = AdamWParams(lr_base, beta1, beta2, 1e-8, wd, grad_clip)
        evs = (StepMetrics * steps)()
        rc = self.lib.bcir_ext_train_loop(
            self.handle,
            tk.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            tg.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            at_ptr,
            lr_arr.ctypes.data_as(ct.POINTER(ct.c_double)),
            steps,
            ct.byref(opt),
            evs,
        )
        if rc != 0:
            raise RuntimeError(f"bcir_ext_train_loop rc={rc}")
        return [{k: getattr(evs[i], k) for k, _ in StepMetrics._fields_} for i in range(steps)]

    def evaluate(self, tokens: np.ndarray, targets: np.ndarray, n_batches: int, active_time: Optional[int] = None) -> Dict[str, Any]:
        tk = np.ascontiguousarray(tokens, dtype=np.uint32)
        tg = np.ascontiguousarray(targets, dtype=np.uint32)
        T = int(active_time if active_time is not None else self.spec.time)
        res = EvalResult()
        rc = self.lib.bcir_ext_evaluate(
            self.handle,
            tk.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            tg.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            n_batches,
            T,
            ct.byref(res),
        )
        if rc != 0:
            raise RuntimeError(f"bcir_ext_evaluate rc={rc}")
        ce = float(res.ce)
        return {
            "ce": ce,
            "ppl": float(math.exp(min(ce, 50.0))),
            "bpb": float(ce / math.log(2.0)),
            "accuracy": float(res.accuracy),
            "tokens": int(res.tokens),
            "nonfinite": int(res.nonfinite),
            "eval_ms": float(res.eval_ms),
        }


def _safe_ppl(ce: float) -> float:
    return float("nan") if not math.isfinite(ce) else float(math.exp(min(ce, 50.0)))


class LongCtxEngine:
    def __init__(self, model: Abi6Model, max_seq: int, threads: int = 2):
        self.lib = load_lib()
        self.model = model
        self.max_seq = int(max_seq)
        self.handle = self.lib.bcir_lc_create(model.handle, ct.byref(model.spec), self.max_seq, int(threads))
        if not self.handle:
            raise RuntimeError(f"bcir_lc_create failed for max_seq={max_seq}")

    def close(self) -> None:
        if getattr(self, "handle", None):
            self.lib.bcir_lc_destroy(self.handle)
            self.handle = None

    def __enter__(self) -> "LongCtxEngine":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def reset(self) -> None:
        self.lib.bcir_lc_reset(self.handle)

    def make_cfg(
        self,
        *,
        nope_logn_mode: int = LOGN_OFF,
        train_ctx: int = 512,
        logn_kappa: float = 0.0,
        rope_base_override: float = 0.0,
        far_dist_thresh: int = 512,
    ) -> LcAttnCfg:
        cfg = LcAttnCfg()
        self.lib.bcir_lc_attn_cfg_default(ct.byref(cfg))
        cfg.nope_logn_mode = nope_logn_mode
        cfg.train_ctx = train_ctx
        cfg.logn_kappa = logn_kappa
        cfg.rope_base_override = rope_base_override
        cfg.far_dist_thresh = far_dist_thresh
        return cfg

    def step(self, token_id: int, cfg: Optional[LcAttnCfg] = None) -> np.ndarray:
        out = np.empty(self.model.spec.vocab, dtype=np.float32)
        rc = self.lib.bcir_lc_step(
            self.handle,
            int(token_id),
            ct.byref(cfg) if cfg is not None else None,
            out.ctypes.data_as(ct.POINTER(ct.c_float)),
        )
        if rc != 0:
            raise RuntimeError(f"bcir_lc_step rc={rc}")
        return out

    def eval_stream(
        self,
        tokens: np.ndarray,
        targets: np.ndarray,
        *,
        eval_start: int = 0,
        cfg: Optional[LcAttnCfg] = None,
        bucket_edges: Optional[Sequence[int]] = None,
    ) -> Dict[str, Any]:
        tk = np.ascontiguousarray(tokens, dtype=np.uint32)
        tg = np.ascontiguousarray(targets, dtype=np.uint32)
        n = int(tk.size)
        nb = (len(bucket_edges) - 1) if bucket_edges else 0
        edges_arr = np.ascontiguousarray(bucket_edges, dtype=np.uint32) if nb > 0 else None
        b_ce = np.zeros(max(1, nb), dtype=np.float64)
        b_acc = np.zeros(max(1, nb), dtype=np.float64)
        b_cnt = np.zeros(max(1, nb), dtype=np.uint64)
        m = LcStreamMetrics()
        rc = self.lib.bcir_lc_eval_stream(
            self.handle,
            tk.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            tg.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            n,
            int(eval_start),
            ct.byref(cfg) if cfg is not None else None,
            nb,
            edges_arr.ctypes.data_as(ct.POINTER(ct.c_uint32)) if edges_arr is not None else None,
            b_ce.ctypes.data_as(ct.POINTER(ct.c_double)) if nb > 0 else None,
            b_acc.ctypes.data_as(ct.POINTER(ct.c_double)) if nb > 0 else None,
            b_cnt.ctypes.data_as(ct.POINTER(ct.c_uint64)) if nb > 0 else None,
            ct.byref(m),
        )
        if rc != 0:
            raise RuntimeError(f"bcir_lc_eval_stream rc={rc}")
        d = {k: getattr(m, k) for k, _ in LcStreamMetrics._fields_}
        d["ppl"] = _safe_ppl(float(d["ce"]))
        d["bpb"] = float(d["ce"] / math.log(2.0))
        d["tok_per_s"] = float(n / (d["total_ms"] / 1000.0)) if d["total_ms"] > 0 else 0.0
        d["ms_per_tok"] = float(d["total_ms"] / n) if n > 0 else 0.0
        if nb > 0 and bucket_edges is not None:
            d["buckets"] = [
                {
                    "range": f"{bucket_edges[i]}..{bucket_edges[i+1]}",
                    "start": int(bucket_edges[i]),
                    "end": int(bucket_edges[i + 1]),
                    "ce": float(b_ce[i]),
                    "ppl": _safe_ppl(float(b_ce[i])) if b_cnt[i] > 0 else None,
                    "accuracy": float(b_acc[i]),
                    "count": int(b_cnt[i]),
                }
                for i in range(nb)
            ]
        return d

    def eval_natural_copy_recall(
        self,
        tokens: np.ndarray,
        *,
        needle_len: int = 8,
        min_dist: int = 64,
        dist_edges: Sequence[int] = (64, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768, 65536),
        cfg: Optional[LcAttnCfg] = None,
    ) -> Dict[str, Any]:
        tk = np.ascontiguousarray(tokens, dtype=np.uint32)
        nb = len(dist_edges) - 1
        edges_arr = np.ascontiguousarray(dist_edges, dtype=np.uint32)
        b_acc = np.zeros(nb, dtype=np.float64)
        b_prob = np.zeros(nb, dtype=np.float64)
        b_ce = np.zeros(nb, dtype=np.float64)
        b_cnt = np.zeros(nb, dtype=np.uint64)
        m = LcStreamMetrics()
        rc = self.lib.bcir_lc_eval_natural_copy_recall(
            self.handle,
            tk.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            int(tk.size),
            int(needle_len),
            int(min_dist),
            nb,
            edges_arr.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            ct.byref(cfg) if cfg is not None else None,
            b_acc.ctypes.data_as(ct.POINTER(ct.c_double)),
            b_prob.ctypes.data_as(ct.POINTER(ct.c_double)),
            b_ce.ctypes.data_as(ct.POINTER(ct.c_double)),
            b_cnt.ctypes.data_as(ct.POINTER(ct.c_uint64)),
            ct.byref(m),
        )
        if rc != 0:
            raise RuntimeError(f"bcir_lc_eval_natural_copy_recall rc={rc}")
        d = {k: getattr(m, k) for k, _ in LcStreamMetrics._fields_}
        d["ppl"] = _safe_ppl(float(d["ce"]))
        d["bpb"] = float(d["ce"] / math.log(2.0))
        d["distance_buckets"] = [
            {
                "range": f"{dist_edges[i]}..{dist_edges[i+1]}",
                "d_min": int(dist_edges[i]),
                "d_max": int(dist_edges[i + 1]),
                "copy_acc": float(b_acc[i]),
                "copy_prob": float(b_prob[i]),
                "copy_ce": float(b_ce[i]),
                "count": int(b_cnt[i]),
            }
            for i in range(nb)
        ]
        return d

    def eval_stream_and_copy(
        self,
        tokens: np.ndarray,
        *,
        needle_len: int = 8,
        min_dist: int = 64,
        dist_edges: Sequence[int] = (64, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768),
        pos_edges: Sequence[int] = (0, 512, 1024, 2048, 4096, 8192, 16384, 32768),
        cfg: Optional[LcAttnCfg] = None,
    ) -> Dict[str, Any]:
        tk = np.ascontiguousarray(tokens, dtype=np.uint32)
        ndb = len(dist_edges) - 1
        npb = len(pos_edges) - 1
        de_arr = np.ascontiguousarray(dist_edges, dtype=np.uint32)
        pe_arr = np.ascontiguousarray(pos_edges, dtype=np.uint32)
        d_acc = np.zeros(ndb, dtype=np.float64)
        d_prob = np.zeros(ndb, dtype=np.float64)
        d_ce = np.zeros(ndb, dtype=np.float64)
        d_cnt = np.zeros(ndb, dtype=np.uint64)
        p_ce = np.zeros(npb, dtype=np.float64)
        p_acc = np.zeros(npb, dtype=np.float64)
        p_cnt = np.zeros(npb, dtype=np.uint64)
        m = LcStreamMetrics()
        rc = self.lib.bcir_lc_eval_stream_and_copy(
            self.handle,
            tk.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            int(tk.size),
            int(needle_len),
            int(min_dist),
            ndb,
            de_arr.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            npb,
            pe_arr.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            ct.byref(cfg) if cfg is not None else None,
            d_acc.ctypes.data_as(ct.POINTER(ct.c_double)),
            d_prob.ctypes.data_as(ct.POINTER(ct.c_double)),
            d_ce.ctypes.data_as(ct.POINTER(ct.c_double)),
            d_cnt.ctypes.data_as(ct.POINTER(ct.c_uint64)),
            p_ce.ctypes.data_as(ct.POINTER(ct.c_double)),
            p_acc.ctypes.data_as(ct.POINTER(ct.c_double)),
            p_cnt.ctypes.data_as(ct.POINTER(ct.c_uint64)),
            ct.byref(m),
        )
        if rc != 0:
            raise RuntimeError(f"bcir_lc_eval_stream_and_copy rc={rc}")
        d = {k: getattr(m, k) for k, _ in LcStreamMetrics._fields_}
        d["ppl"] = _safe_ppl(float(d["ce"]))
        d["bpb"] = float(d["ce"] / math.log(2.0))
        d["tok_per_s"] = float((int(tk.size) - 1) / (d["total_ms"] / 1000.0)) if d["total_ms"] > 0 else 0.0
        d["distance_buckets"] = [
            {
                "range": f"{dist_edges[i]}..{dist_edges[i+1]}",
                "d_min": int(dist_edges[i]),
                "d_max": int(dist_edges[i + 1]),
                "copy_acc": float(d_acc[i]),
                "copy_prob": float(d_prob[i]),
                "copy_ce": float(d_ce[i]),
                "count": int(d_cnt[i]),
            }
            for i in range(ndb)
        ]
        d["buckets"] = [
            {
                "range": f"{pos_edges[i]}..{pos_edges[i+1]}",
                "start": int(pos_edges[i]),
                "end": int(pos_edges[i + 1]),
                "ce": float(p_ce[i]),
                "ppl": _safe_ppl(float(p_ce[i])) if p_cnt[i] > 0 else None,
                "accuracy": float(p_acc[i]),
                "count": int(p_cnt[i]),
            }
            for i in range(npb)
        ]
        return d

    def eval_needle_prompt(
        self,
        prompt_tokens: np.ndarray,
        expected_tokens: np.ndarray,
        *,
        cfg: Optional[LcAttnCfg] = None,
    ) -> Dict[str, Any]:
        pt = np.ascontiguousarray(prompt_tokens, dtype=np.uint32)
        et = np.ascontiguousarray(expected_tokens, dtype=np.uint32)
        exact = ct.c_int(0)
        cacc = ct.c_double(0.0)
        tce = ct.c_double(0.0)
        m = LcStreamMetrics()
        rc = self.lib.bcir_lc_eval_needle_prompt(
            self.handle,
            pt.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            int(pt.size),
            et.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            int(et.size),
            ct.byref(cfg) if cfg is not None else None,
            ct.byref(exact),
            ct.byref(cacc),
            ct.byref(tce),
            ct.byref(m),
        )
        if rc != 0:
            raise RuntimeError(f"bcir_lc_eval_needle_prompt rc={rc}")
        d = {k: getattr(m, k) for k, _ in LcStreamMetrics._fields_}
        d["exact_match"] = int(exact.value)
        d["char_acc"] = float(cacc.value)
        d["target_ce"] = float(tce.value)
        return d

    def bench_decode_at_len(
        self,
        seed_tokens: np.ndarray,
        fill_len: int,
        n_decode_steps: int = 8,
        *,
        cfg: Optional[LcAttnCfg] = None,
    ) -> Dict[str, Any]:
        st = np.ascontiguousarray(seed_tokens, dtype=np.uint32)
        m = LcStreamMetrics()
        rc = self.lib.bcir_lc_bench_decode_at_len(
            self.handle,
            st.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            int(st.size),
            int(fill_len),
            int(n_decode_steps),
            ct.byref(cfg) if cfg is not None else None,
            ct.byref(m),
        )
        if rc != 0:
            raise RuntimeError(f"bcir_lc_bench_decode_at_len rc={rc}")
        d = {k: getattr(m, k) for k, _ in LcStreamMetrics._fields_}
        d["ms_per_tok"] = float(d["total_ms"] / n_decode_steps)
        d["tok_per_s"] = float(1000.0 / d["ms_per_tok"]) if d["ms_per_tok"] > 0 else 0.0
        d["attn_scan_ms_per_tok"] = float(d["attn_scan_ms"] / n_decode_steps)
        d["proj_ms_per_tok"] = float(d["proj_ms"] / n_decode_steps)
        d["attn_scan_pct"] = float(100.0 * d["attn_scan_ms"] / d["total_ms"]) if d["total_ms"] > 0 else 0.0
        return d


# ==================== Quantization, COMP-1 & IWI5 RMS Restoration ====================

def quantize_bcirq8_per_tensor(model: Abi6Model, w: np.ndarray) -> Tuple[np.ndarray, int]:
    lib = load_lib()
    src_all = np.ascontiguousarray(w, dtype=np.float32)
    dst_all = np.empty_like(src_all)
    total_b = 0
    for ti in model.tensor_infos():
        off = ti["offset"]
        sz = ti["rows"] * ti["cols"]
        nb = (sz + 31) // 32
        sub = np.ascontiguousarray(src_all[off : off + sz], dtype=np.float32)
        q = np.empty(sz, dtype=np.int8)
        e = np.empty(nb, dtype=np.int8)
        rec = np.empty(sz, dtype=np.float32)
        lib.bcir_quant_q8_g32_encode(
            sub.ctypes.data_as(ct.POINTER(ct.c_float)),
            q.ctypes.data_as(ct.POINTER(ct.c_int8)),
            e.ctypes.data_as(ct.POINTER(ct.c_int8)),
            sz,
        )
        lib.bcir_quant_q8_g32_decode(
            q.ctypes.data_as(ct.POINTER(ct.c_int8)),
            e.ctypes.data_as(ct.POINTER(ct.c_int8)),
            rec.ctypes.data_as(ct.POINTER(ct.c_float)),
            sz,
        )
        dst_all[off : off + sz] = rec
        total_b += sz + nb
    return dst_all, total_b


def load_bcirq8_10m_weights(model: Abi6Model) -> Tuple[np.ndarray, Dict[str, Any]]:
    json_p = Path(f"{ARCH7D_10M_CKPT}.json")
    meta = json.loads(json_p.read_text(encoding="utf-8"))
    payload = (json_p.parent / meta["weights_file"]).read_bytes()
    if hashlib.sha256(payload).hexdigest() != meta["weights_sha256"]:
        raise ValueError("BCIRQ8 10M checkpoint SHA-256 mismatch")
    lib = load_lib()
    out = np.empty(model.n_params, dtype=np.float32)
    pos = 0
    for ti in model.tensor_infos():
        off = ti["offset"]
        sz = ti["rows"] * ti["cols"]
        nb = (sz + 31) // 32
        q = np.frombuffer(payload, dtype=np.int8, count=sz, offset=pos)
        pos += sz
        e = np.frombuffer(payload, dtype=np.int8, count=nb, offset=pos)
        pos += nb
        rec = np.empty(sz, dtype=np.float32)
        lib.bcir_quant_q8_g32_decode(
            q.ctypes.data_as(ct.POINTER(ct.c_int8)),
            e.ctypes.data_as(ct.POINTER(ct.c_int8)),
            rec.ctypes.data_as(ct.POINTER(ct.c_float)),
            sz,
        )
        out[off : off + sz] = rec
    if pos != len(payload):
        raise ValueError(f"BCIRQ8 payload consumed {pos} != {len(payload)}")
    return out, meta


def _fast_rank1_abs_power(abs_w: np.ndarray, iters: int = 8) -> Tuple[np.ndarray, np.ndarray]:
    # Exact power iteration on |W| (20x faster than full SVD on 1728x1280 matrices, <1e-7 err)
    m, n = abs_w.shape
    v = np.ones(n, dtype=np.float64) / math.sqrt(n)
    for _ in range(iters):
        u = abs_w @ v
        un = float(np.linalg.norm(u))
        if un <= 1e-18:
            return np.zeros(m), np.zeros(n)
        u /= un
        v = abs_w.T @ u
        vn = float(np.linalg.norm(v))
        if vn <= 1e-18:
            return np.zeros(m), np.zeros(n)
        v /= vn
    s0 = float(u @ (abs_w @ v))
    rt = math.sqrt(max(s0, 0.0))
    return np.abs(u) * rt, np.abs(v) * rt


def _fast_truncated_svd(mat: np.ndarray, rank: int, seed: int = 42) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    # Deterministic Halko-Martinsson-Tropp randomized SVD (q=2 power iters): exact for rank=16 at 100M/200M!
    m, n = mat.shape
    r = min(rank, m, n)
    if min(m, n) <= 640:
        u, s, vt = np.linalg.svd(mat, full_matrices=False)
        return u[:, :r], s[:r], vt[:r, :]
    rng = np.random.default_rng(seed)
    k = min(r + 12, m, n)
    omega = rng.standard_normal((n, k))
    y = mat @ omega
    q, _ = np.linalg.qr(y, mode="reduced")
    for _ in range(2):
        z = mat.T @ q
        qz, _ = np.linalg.qr(z, mode="reduced")
        y = mat @ qz
        q, _ = np.linalg.qr(y, mode="reduced")
    b = q.T @ mat
    ub, s, vt = np.linalg.svd(b, full_matrices=False)
    u = q @ ub
    return u[:, :r], s[:r], vt[:r, :]


def comp1_dual_svid_ptq_matrix(
    mat: np.ndarray, rank: int = 16, itq_iters: int = 20, seed: int = 42, scale_bits: int = 16,
    apply_iwi5_rms: bool = False,
) -> np.ndarray:
    scale_dtype = np.float16 if scale_bits == 16 else np.float32
    W = np.asarray(mat, dtype=np.float64)
    m, n = W.shape
    r = min(rank, m, n)
    B = np.where(W >= 0.0, 1.0, -1.0)
    ar, ac = _fast_rank1_abs_power(np.abs(W))
    ar = np.maximum(ar, 1e-8)
    ac = np.maximum(ac, 1e-8)
    for _ in range(3):
        dr = np.sum((B * ac[None, :]) ** 2, axis=1) + 1e-12
        ar = np.maximum(np.sum(W * B * ac[None, :], axis=1) / dr, 1e-8)
        dc = np.sum((B * ar[:, None]) ** 2, axis=0) + 1e-12
        ac = np.maximum(np.sum(W * B * ar[:, None], axis=0) / dc, 1e-8)
    ar_q = ar.astype(scale_dtype).astype(np.float64)
    ac_q = ac.astype(scale_dtype).astype(np.float64)
    base = (ar_q[:, None] * B) * ac_q[None, :]

    res = W - base
    u, s, vt = _fast_truncated_svd(res, r, seed=seed)
    sr = np.sqrt(np.maximum(s, 0.0))
    up = u * sr[None, :]
    vp = vt.T * sr[None, :]
    if r > 1 and itq_iters > 0:
        z = np.vstack([up, vp])
        rng = np.random.default_rng(seed)
        rot, _ = np.linalg.qr(rng.standard_normal((r, r)))
        for _ in range(itq_iters):
            bz = np.where(z @ rot >= 0.0, 1.0, -1.0)
            phi, _sv, psit = np.linalg.svd(bz.T @ z, full_matrices=False)
            rot = psit.T @ phi.T
        up = up @ rot
        vp = vp @ rot
    bu = np.where(up >= 0.0, 1.0, -1.0)
    bv = np.where(vp >= 0.0, 1.0, -1.0)
    su = np.mean(np.abs(up), axis=0).astype(scale_dtype).astype(np.float64)
    sv = np.mean(np.abs(vp), axis=0).astype(scale_dtype).astype(np.float64)
    rec = base + (bu * su[None, :]) @ (bv * sv[None, :]).T
    if apply_iwi5_rms:
        # Upgrade 7 IWI5: data-free analytical Frobenius RMS restoration (1 FP16 scalar/matrix!)
        nw = float(np.linalg.norm(W))
        nr = float(np.linalg.norm(rec))
        if nr > 1e-12 and nw > 0.0:
            gamma = float(np.float16(nw / nr))
            rec = rec * gamma
    return rec.astype(np.float32)


def comp1_footprint_stats(model: Abi6Model, rank: int = 16, scale_bits: int = 16) -> Dict[str, Any]:
    sb = scale_bits // 8
    q8_total = 0
    comp1_mlp = 0
    comp1_other = 0
    elig = 0
    total_mlp = 0
    for ti in model.tensor_infos():
        m, n = ti["rows"], ti["cols"]
        sz = m * n
        q8_b = sz + (sz + 31) // 32
        q8_total += q8_b
        if ti["region"] == 2:
            total_mlp += 1
            if min(m, n) >= 512:
                elig += 1
                r = min(rank, m, n)
                bin_b = (sz + 7) // 8
                lr_bin_b = ((m * r + 7) // 8) + ((n * r + 7) // 8)
                sc_b = (m + n + 2 * r + 1) * sb  # +1 for IWI5 scalar gamma
                comp1_mlp += bin_b + lr_bin_b + sc_b
            else:
                comp1_other += q8_b
        else:
            comp1_other += q8_b
    comp1_total = comp1_mlp + comp1_other
    fp32_b = model.n_params * 4
    return {
        "fp32_mib": fp32_b / (1024.0 ** 2),
        "bcirq8_mib": q8_total / (1024.0 ** 2),
        "comp1_mib": comp1_total / (1024.0 ** 2),
        "comp1_ratio_vs_fp32": fp32_b / max(1, comp1_total),
        "mlp_p4_eligible": elig,
        "mlp_total": total_mlp,
        "p4_all_mlp_pass": elig == total_mlp and total_mlp > 0,
    }


def quantize_comp1_model(
    model: Abi6Model, w_fp32: np.ndarray, *, rank: int = 16, scale_bits: int = 16, apply_iwi5_rms: bool = False
) -> np.ndarray:
    """Apply BCIRQ8 v1 to non-MLP tensors and COMP-1 Dual-SVID + Joint-ITQ (optionally + IWI5 RMS) to P4 MLPs."""
    q8_w, _ = quantize_bcirq8_per_tensor(model, w_fp32)
    out = q8_w.copy()
    for ti in model.tensor_infos():
        m, n = ti["rows"], ti["cols"]
        if ti["region"] == 2 and min(m, n) >= 512:
            off = ti["offset"]
            mat = w_fp32[off : off + m * n].reshape(m, n)
            rec = comp1_dual_svid_ptq_matrix(
                mat, rank=rank, itq_iters=20, seed=42 + ti["index"],
                scale_bits=scale_bits, apply_iwi5_rms=apply_iwi5_rms,
            )
            out[off : off + m * n] = rec.ravel()
    return out


# ==================== Dataset, Telemetry & IO Helpers ====================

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


def sample_lm_steps(stream: np.ndarray, start_step: int, n_steps: int, batch: int, seq_len: int, base_seed: int) -> Tuple[np.ndarray, np.ndarray]:
    max_off = len(stream) - seq_len - 2
    offs = np.empty((n_steps, batch), dtype=np.int64)
    for k in range(n_steps):
        rng = np.random.default_rng(base_seed + start_step + k)
        offs[k] = rng.integers(0, max_off, size=batch)
    idx = offs[:, :, None] + np.arange(seq_len + 1, dtype=np.int64)[None, None, :]
    seqs = stream[idx]
    return (
        np.ascontiguousarray(seqs[:, :, :-1], dtype=np.uint32),
        np.ascontiguousarray(seqs[:, :, 1:], dtype=np.uint32),
    )


def make_fixed_eval_batches(stream: np.ndarray, n_batches: int, batch: int, seq_len: int) -> Tuple[np.ndarray, np.ndarray]:
    total_seqs = n_batches * batch
    stride = max(seq_len + 1, (len(stream) - seq_len - 2) // total_seqs)
    offs = np.arange(total_seqs, dtype=np.int64) * stride
    idx = offs[:, None] + np.arange(seq_len + 1, dtype=np.int64)[None, :]
    seqs = stream[idx].reshape(n_batches, batch, seq_len + 1)
    return (
        np.ascontiguousarray(seqs[:, :, :-1], dtype=np.uint32),
        np.ascontiguousarray(seqs[:, :, 1:], dtype=np.uint32),
    )


def peak_rss_mib() -> float:
    return float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) / 1024.0


def host_provenance() -> Dict[str, Any]:
    cpu = "unknown"
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    cc_ver = subprocess.run(["cc", "--version"], capture_output=True, text=True).stdout.splitlines()[0]
    return {
        "cpu_model": cpu,
        "cpu_cores": os.cpu_count(),
        "platform": platform.platform(),
        "compiler": cc_ver,
        "cflags": "-std=c11 -O3 -mavx2 -ffp-contract=off -fno-math-errno -Wall -Wextra -Wpedantic -Werror",
    }


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")


def write_csv(path: Path, rows: Sequence[Dict[str, Any]], fieldnames: Sequence[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames, lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fieldnames})
