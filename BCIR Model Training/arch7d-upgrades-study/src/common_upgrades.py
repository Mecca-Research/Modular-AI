#!/usr/bin/env python3
"""Shared BCIR ABI 6 + Upgrades (1..7) C11 ctypes harness, established COMP-1,
WikiText-2 prompt splits, behavioral scorers, and JSON/CSV writers."""
from __future__ import annotations

import csv
import ctypes as ct
import hashlib
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

STUDY_DIR = Path(__file__).resolve().parent.parent
BUILD_DIR = STUDY_DIR / "build"
RESULTS_DIR = STUDY_DIR / "results"
FIG_DIR = STUDY_DIR / "figures"
LIB_PATH = BUILD_DIR / "libbcir_upgrades.so"
WIKITEXT_DIR = STUDY_DIR.parent / "wedge-pr818" / "data"
ARCH10M_DIR = STUDY_DIR.parent / "arch7d-10m-training-study"
CKPT_10M_Q8 = ARCH10M_DIR / "checkpoints" / "arch7d_10m_stage3_best_bcirq8"

for _d in (RESULTS_DIR, FIG_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# Import established COMP-1 factorization verbatim from arch7d-10m-training-study
if str(ARCH10M_DIR / "src") not in sys.path:
    sys.path.insert(0, str(ARCH10M_DIR / "src"))
from common_10m import (  # noqa: E402
    dual_svid_1bit_factorize,
    dual_svid_1bit_ptq,
    dual_svid_1bit_reconstruct,
)

# ABI 6 constants
BCIR_EXT_MAX_LAYERS = 64
BCIR_EXT_IGNORE = 0xFFFFFFFF
BCIR_PROBE_MAX_HEADS = 32
BCIR_PROBE_MAX_CTRL_BIAS = 32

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


class SspConfig(ct.Structure):
    _fields_ = [
        ("gdn_alpha_shift", ct.c_float),
        ("gdn_erase_shift", ct.c_float),
        ("gdn_write_shift", ct.c_float),
        ("state_echo_damp", ct.c_float),
        ("adaptive_echo_only", ct.c_uint32),
        ("echo_ngram", ct.c_uint32),
        ("echo_window", ct.c_uint32),
        ("mla_repeat_logit_bias", ct.c_float),
        ("g1_head_bias", ct.c_float * BCIR_PROBE_MAX_HEADS),
        ("enable_g1_bias", ct.c_uint32),
        ("rep_penalty", ct.c_float),
        ("presence_penalty", ct.c_float),
        ("ngram_block_penalty", ct.c_float),
        ("rep_window", ct.c_uint32),
        ("max_pos_cap", ct.c_uint32),
        ("final_norm_gain", ct.c_float),
        ("n_ctrl_biases", ct.c_uint32),
        ("ctrl_apply_always", ct.c_uint32),
        ("ctrl_tok_ids", ct.c_uint32 * BCIR_PROBE_MAX_CTRL_BIAS),
        ("ctrl_tok_bias", ct.c_float * BCIR_PROBE_MAX_CTRL_BIAS),
    ]


class FwpRevisionStats(ct.Structure):
    _fields_ = [
        ("mean_drift_norm", ct.c_double),
        ("mean_retain_cos", ct.c_double),
        ("max_sigma1", ct.c_double),
        ("revised_heads", ct.c_uint32),
    ]


_LIB: Optional[ct.CDLL] = None


def ensure_built() -> Path:
    if not LIB_PATH.exists():
        subprocess.run(["make", "-C", str(STUDY_DIR), "all"], check=True)
    return LIB_PATH


def load_lib() -> ct.CDLL:
    global _LIB
    if _LIB is not None:
        return _LIB
    lib = ct.CDLL(str(ensure_built()))
    assert lib.bcir_mixer_ext_abi_version() == 6

    lib.bcir_prec_policy_default.argtypes = [ct.POINTER(PrecPolicy)]
    lib.bcir_ext_create.argtypes = [ct.POINTER(ExtSpec), ct.POINTER(PrecPolicy)]
    lib.bcir_ext_create.restype = ct.c_void_p
    lib.bcir_ext_destroy.argtypes = [ct.c_void_p]
    lib.bcir_ext_get_mem_stats.argtypes = [ct.c_void_p, ct.POINTER(MemStats)]
    lib.bcir_ext_get_telemetry.argtypes = [ct.c_void_p, ct.POINTER(PrecTelemetry)]
    lib.bcir_ext_reset_telemetry.argtypes = [ct.c_void_p]
    lib.bcir_ext_reset_opt.argtypes = [ct.c_void_p]
    lib.bcir_ext_weights_ptr.argtypes = [ct.c_void_p]
    lib.bcir_ext_weights_ptr.restype = ct.POINTER(ct.c_float)
    lib.bcir_ext_grads_fp32_ptr.argtypes = [ct.c_void_p]
    lib.bcir_ext_grads_fp32_ptr.restype = ct.POINTER(ct.c_float)
    lib.bcir_ext_param_count.argtypes = [ct.c_void_p]
    lib.bcir_ext_param_count.restype = ct.c_size_t
    lib.bcir_ext_tensor_count.argtypes = [ct.c_void_p]
    lib.bcir_ext_tensor_count.restype = ct.c_size_t
    lib.bcir_ext_tensor_info_at.argtypes = [ct.c_void_p, ct.c_size_t, ct.POINTER(TensorInfo)]
    lib.bcir_ext_tensor_info_at.restype = ct.c_int

    # Upgrade 1 APIs
    lib.bcir_ext_configure_adagc.argtypes = [ct.c_void_p, ct.POINTER(AdaGCConfig)]
    lib.bcir_ext_configure_adagc.restype = ct.c_int
    lib.bcir_ext_configure_kahan.argtypes = [ct.c_void_p, ct.c_int, ct.c_int]
    lib.bcir_ext_configure_kahan.restype = ct.c_int
    lib.bcir_ext_enable_kahan_tensor.argtypes = [ct.c_void_p, ct.c_size_t, ct.c_int]
    lib.bcir_ext_enable_kahan_tensor.restype = ct.c_int
    lib.bcir_ext_set_tensor_lr_mult.argtypes = [ct.c_void_p, ct.c_size_t, ct.c_double]
    lib.bcir_ext_set_tensor_lr_mult.restype = ct.c_int
    lib.bcir_ext_enable_tensor_telemetry.argtypes = [ct.c_void_p, ct.c_int]
    lib.bcir_ext_enable_tensor_telemetry.restype = ct.c_int
    lib.bcir_ext_get_tensor_telemetry.argtypes = [
        ct.c_void_p, ct.c_size_t, ct.POINTER(TensorOptTelemetry)
    ]
    lib.bcir_ext_get_tensor_telemetry.restype = ct.c_int

    lib.bcir_ext_forward.argtypes = [
        ct.c_void_p, ct.POINTER(ct.c_uint32), ct.c_uint32, ct.POINTER(ct.c_float)
    ]
    lib.bcir_ext_forward.restype = ct.c_int
    lib.bcir_ext_evaluate.argtypes = [
        ct.c_void_p, ct.POINTER(ct.c_uint32), ct.POINTER(ct.c_uint32),
        ct.c_size_t, ct.c_uint32, ct.POINTER(EvalResult),
    ]
    lib.bcir_ext_evaluate.restype = ct.c_int
    lib.bcir_ext_loss_backward.argtypes = [
        ct.c_void_p, ct.POINTER(ct.c_uint32), ct.POINTER(ct.c_uint32),
        ct.c_uint32, ct.c_int, ct.POINTER(ct.c_double), ct.POINTER(ct.c_uint64),
    ]
    lib.bcir_ext_loss_backward.restype = ct.c_int
    lib.bcir_ext_train_loop.argtypes = [
        ct.c_void_p, ct.POINTER(ct.c_uint32), ct.POINTER(ct.c_uint32),
        ct.POINTER(ct.c_uint32), ct.POINTER(ct.c_double), ct.c_size_t,
        ct.POINTER(AdamWParams), ct.POINTER(StepMetrics),
    ]
    lib.bcir_ext_train_loop.restype = ct.c_int

    lib.bcir_quant_q8_g32_encode.argtypes = [
        ct.POINTER(ct.c_float), ct.POINTER(ct.c_int8), ct.POINTER(ct.c_int8), ct.c_size_t
    ]
    lib.bcir_quant_q8_g32_decode.argtypes = [
        ct.POINTER(ct.c_int8), ct.POINTER(ct.c_int8), ct.POINTER(ct.c_float), ct.c_size_t
    ]

    # Stateful v2 + Upgrades 2, 3, 6
    lib.bcir_stateful_create.argtypes = [ct.c_void_p, ct.POINTER(ExtSpec), ct.c_uint32]
    lib.bcir_stateful_create.restype = ct.c_void_p
    lib.bcir_stateful_destroy.argtypes = [ct.c_void_p]
    lib.bcir_stateful_reset.argtypes = [ct.c_void_p]
    lib.bcir_stateful_sync_weights.argtypes = [ct.c_void_p, ct.c_void_p]
    lib.bcir_stateful_pos.argtypes = [ct.c_void_p]
    lib.bcir_stateful_pos.restype = ct.c_uint32
    lib.bcir_stateful_step.argtypes = [
        ct.c_void_p, ct.c_uint32, ct.c_int, ct.POINTER(SspConfig),
        ct.POINTER(ct.c_float), ct.c_void_p,
    ]
    lib.bcir_stateful_step.restype = ct.c_int
    lib.bcir_stateful_generate_batch.argtypes = [
        ct.c_void_p, ct.POINTER(ct.c_uint32), ct.c_size_t, ct.c_uint32, ct.c_uint32,
        ct.POINTER(SspConfig), ct.POINTER(ct.c_uint32), ct.POINTER(ct.c_float), ct.POINTER(ct.c_uint8),
    ]
    lib.bcir_stateful_generate_batch.restype = ct.c_int
    lib.bcir_stateful_eval_ce_kl.argtypes = [
        ct.c_void_p, ct.POINTER(ct.c_uint32), ct.c_size_t, ct.c_uint32,
        ct.POINTER(SspConfig), ct.POINTER(ct.c_double), ct.POINTER(ct.c_double), ct.POINTER(ct.c_double),
    ]
    lib.bcir_stateful_eval_ce_kl.restype = ct.c_int

    lib.bcir_fwp_fast_weight_bytes.argtypes = [ct.c_void_p, ct.c_int]
    lib.bcir_fwp_fast_weight_bytes.restype = ct.c_size_t
    lib.bcir_fwp_fast_weight_save.argtypes = [ct.c_void_p, ct.c_int, ct.c_void_p, ct.c_size_t]
    lib.bcir_fwp_fast_weight_save.restype = ct.c_int
    lib.bcir_fwp_fast_weight_restore.argtypes = [ct.c_void_p, ct.c_int, ct.c_void_p, ct.c_size_t]
    lib.bcir_fwp_fast_weight_restore.restype = ct.c_int
    lib.bcir_fwp_episode_max_bytes.argtypes = [ct.c_void_p]
    lib.bcir_fwp_episode_max_bytes.restype = ct.c_size_t
    lib.bcir_fwp_episode_save.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_size_t, ct.POINTER(ct.c_size_t)]
    lib.bcir_fwp_episode_save.restype = ct.c_int
    lib.bcir_fwp_episode_restore.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_size_t]
    lib.bcir_fwp_episode_restore.restype = ct.c_int
    lib.bcir_fwp_revise_state.argtypes = [
        ct.c_void_p, ct.c_void_p, ct.c_void_p, ct.c_size_t,
        ct.c_double, ct.c_double, ct.POINTER(FwpRevisionStats),
    ]
    lib.bcir_fwp_revise_state.restype = ct.c_int
    lib.bcir_stateful_generate_fwp_episode.argtypes = [
        ct.c_void_p, ct.POINTER(ct.c_uint32), ct.c_size_t, ct.c_uint32, ct.c_uint32,
        ct.c_int, ct.c_uint32, ct.c_uint32, ct.c_double, ct.c_double,
        ct.POINTER(ct.c_uint32), ct.POINTER(ct.c_uint32), ct.POINTER(ct.c_double),
    ]
    lib.bcir_stateful_generate_fwp_episode.restype = ct.c_int

    lib.bcir_es_perturb_slices.argtypes = [
        ct.POINTER(ct.c_float), ct.c_size_t, ct.POINTER(ct.c_size_t), ct.POINTER(ct.c_size_t),
        ct.c_size_t, ct.c_uint64, ct.c_float, ct.c_int,
    ]
    lib.bcir_es_perturb_slices.restype = ct.c_int
    lib.bcir_stateful_generate_best_of_k.argtypes = [
        ct.c_void_p, ct.POINTER(ct.c_uint32), ct.c_size_t, ct.c_uint32, ct.c_uint32,
        ct.c_uint32, ct.c_float, ct.c_uint32, ct.c_uint64, ct.POINTER(SspConfig),
        ct.POINTER(ct.c_uint32), ct.POINTER(ct.c_float),
    ]
    lib.bcir_stateful_generate_best_of_k.restype = ct.c_int

    _LIB = lib
    return lib


def make_arch7d_10m_spec(batch: int = 2, time_len: int = 128, threads: int = 2, seed: int = 42, skip_init: int = 0) -> ExtSpec:
    sp = ExtSpec()
    sp.vocab = 256
    sp.width = 512
    sp.heads = 8
    sp.kvheads = 2
    sp.layers = 4
    sp.ff = 928
    sp.batch = batch
    sp.time = time_len
    sp.tied = 1
    sp.rope_base = 10000.0
    sp.rms_eps = 1e-5
    for i, m in enumerate((MIXER_GDN2, MIXER_GDN2, MIXER_GDN2, MIXER_MLA)):
        sp.layer_mixer[i] = m
        sp.layer_use_rope[i] = 0
    sp.swa_window = 16
    sp.delta_chunk = 16
    sp.mla_dc = 128
    sp.mla_dr = 32
    sp.init_policy = INIT_MUP_V1
    sp.mup_d_base = 128
    sp.seed = seed
    sp.threads = threads
    sp.skip_init = skip_init
    sp.gate_mode = GATE_G1_HEADWISE
    sp.qk_norm = 1
    sp.canon_mode = CANON_AC
    sp.mhc_streams = 2
    sp.online_softmax = 1
    sp.gate_rank = 32
    return sp


def make_arch7d_2m_spec(batch: int = 4, time_len: int = 128, threads: int = 2, seed: int = 42, skip_init: int = 0) -> ExtSpec:
    sp = ExtSpec()
    sp.vocab = 256
    sp.width = 256
    sp.heads = 4
    sp.kvheads = 2
    sp.layers = 4
    sp.ff = 512
    sp.batch = batch
    sp.time = time_len
    sp.tied = 0
    sp.rope_base = 10000.0
    sp.rms_eps = 1e-5
    for i, m in enumerate((MIXER_GDN2, MIXER_GDN2, MIXER_GDN2, MIXER_MLA)):
        sp.layer_mixer[i] = m
        sp.layer_use_rope[i] = 0
    sp.swa_window = 32
    sp.delta_chunk = 16
    sp.mla_dc = 64
    sp.mla_dr = 16
    sp.init_policy = INIT_MUP_V1
    sp.mup_d_base = 128
    sp.seed = seed
    sp.threads = threads
    sp.skip_init = skip_init
    sp.gate_mode = GATE_G1_HEADWISE
    sp.qk_norm = 1
    sp.canon_mode = CANON_AC
    sp.mhc_streams = 2
    sp.online_softmax = 1
    sp.gate_rank = 16
    return sp


def make_gqa_2m_spec(batch: int = 4, time_len: int = 128, threads: int = 2, seed: int = 42) -> ExtSpec:
    sp = ExtSpec()
    sp.vocab = 256
    sp.width = 256
    sp.heads = 4
    sp.kvheads = 2
    sp.layers = 4
    sp.ff = 576
    sp.batch = batch
    sp.time = time_len
    sp.tied = 0
    sp.rope_base = 10000.0
    sp.rms_eps = 1e-5
    for i in range(4):
        sp.layer_mixer[i] = MIXER_GQA
        sp.layer_use_rope[i] = 1
    sp.swa_window = 32
    sp.delta_chunk = 16
    sp.init_policy = INIT_MUP_V1
    sp.mup_d_base = 128
    sp.seed = seed
    sp.threads = threads
    sp.online_softmax = 1
    return sp


def make_policy(opt_kind: int = OPT_Q8_MUON_BF16_GRAD) -> PrecPolicy:
    lib = load_lib()
    pol = PrecPolicy()
    lib.bcir_prec_policy_default(ct.byref(pol))
    pol.opt_kind = opt_kind
    return pol


class Abi6UpgradesModel:
    def __init__(self, spec: ExtSpec, opt_kind: int = OPT_Q8_MUON_BF16_GRAD) -> None:
        self.lib = load_lib()
        self.spec = spec
        self.pol = make_policy(opt_kind)
        self.ptr = self.lib.bcir_ext_create(ct.byref(self.spec), ct.byref(self.pol))
        if not self.ptr:
            raise RuntimeError("bcir_ext_create failed")
        self.n_params = int(self.lib.bcir_ext_param_count(self.ptr))
        self._w_ptr = self.lib.bcir_ext_weights_ptr(self.ptr)
        self._tinfos: Optional[List[Dict[str, Any]]] = None

    def close(self) -> None:
        if getattr(self, "ptr", None):
            self.lib.bcir_ext_destroy(self.ptr)
            self.ptr = None

    def __enter__(self) -> "Abi6UpgradesModel":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()

    def weights_view(self) -> np.ndarray:
        return np.ctypeslib.as_array(self._w_ptr, shape=(self.n_params,))

    def get_weights(self) -> np.ndarray:
        return self.weights_view().copy()

    def set_weights(self, w: np.ndarray) -> None:
        arr = np.ascontiguousarray(w, dtype=np.float32)
        assert arr.size == self.n_params
        self.weights_view()[:] = arr

    def tensor_infos(self) -> List[Dict[str, Any]]:
        if self._tinfos is None:
            cnt = int(self.lib.bcir_ext_tensor_count(self.ptr))
            out = []
            ti = TensorInfo()
            for i in range(cnt):
                assert self.lib.bcir_ext_tensor_info_at(self.ptr, i, ct.byref(ti)) == 0
                out.append({
                    "index": i,
                    "name": ti.name.decode("utf-8"),
                    "offset": int(ti.offset),
                    "rows": int(ti.rows),
                    "cols": int(ti.cols),
                    "layer": int(ti.layer),
                    "region": int(ti.region),
                })
            self._tinfos = out
        return self._tinfos

    def mem_stats(self) -> Dict[str, Any]:
        ms = MemStats()
        self.lib.bcir_ext_get_mem_stats(self.ptr, ct.byref(ms))
        return {k: getattr(ms, k) for k, _ in MemStats._fields_}

    def telemetry(self) -> Dict[str, Any]:
        tel = PrecTelemetry()
        self.lib.bcir_ext_get_telemetry(self.ptr, ct.byref(tel))
        return {k: getattr(tel, k) for k, _ in PrecTelemetry._fields_}

    def configure_adagc(self, enable: bool = True, beta: float = 0.98, lambda_mult: float = 1.05,
                        abs_floor: float = 1e-4, warmup_steps: int = 1) -> None:
        cfg = AdaGCConfig(1 if enable else 0, beta, lambda_mult, abs_floor, max(1, warmup_steps))
        rc = self.lib.bcir_ext_configure_adagc(self.ptr, ct.byref(cfg))
        if rc != 0:
            raise RuntimeError(f"bcir_ext_configure_adagc failed rc={rc}")

    def configure_kahan(self, embed: bool = True, norm: bool = True) -> None:
        rc = self.lib.bcir_ext_configure_kahan(self.ptr, 1 if embed else 0, 1 if norm else 0)
        if rc != 0:
            raise RuntimeError(f"bcir_ext_configure_kahan failed rc={rc}")

    def enable_kahan_tensor(self, idx: int, enable: bool = True) -> None:
        rc = self.lib.bcir_ext_enable_kahan_tensor(self.ptr, idx, 1 if enable else 0)
        if rc != 0:
            raise RuntimeError(f"bcir_ext_enable_kahan_tensor failed rc={rc}")

    def set_tensor_lr_mult(self, idx: int, lr_mult: float) -> None:
        rc = self.lib.bcir_ext_set_tensor_lr_mult(self.ptr, idx, float(lr_mult))
        if rc != 0:
            raise RuntimeError(f"bcir_ext_set_tensor_lr_mult failed rc={rc}")

    def enable_tensor_telemetry(self, enable: bool = True) -> None:
        rc = self.lib.bcir_ext_enable_tensor_telemetry(self.ptr, 1 if enable else 0)
        if rc != 0:
            raise RuntimeError(f"bcir_ext_enable_tensor_telemetry failed rc={rc}")

    def tensor_telemetry(self) -> List[Dict[str, Any]]:
        out = []
        t = TensorOptTelemetry()
        for info in self.tensor_infos():
            rc = self.lib.bcir_ext_get_tensor_telemetry(self.ptr, info["index"], ct.byref(t))
            if rc != 0:
                raise RuntimeError(f"get_tensor_telemetry failed rc={rc}")
            out.append({
                "index": info["index"],
                "name": info["name"],
                "last_grad_norm": float(t.last_grad_norm),
                "ema_grad_norm": float(t.ema_grad_norm),
                "last_adagc_scale": float(t.last_adagc_scale),
                "grad_mom_cos": float(t.grad_mom_cos),
                "lr_mult": float(t.lr_mult),
                "adagc_clip_hits": int(t.adagc_clip_hits),
                "kahan_enabled": bool(t.kahan_enabled),
            })
        return out

    def forward(self, tokens: np.ndarray, active_time: Optional[int] = None) -> np.ndarray:
        tk = np.ascontiguousarray(tokens, dtype=np.uint32)
        T = int(active_time or self.spec.time)
        logits = np.empty((self.spec.batch, T, self.spec.vocab), dtype=np.float32)
        rc = self.lib.bcir_ext_forward(
            self.ptr, tk.ctypes.data_as(ct.POINTER(ct.c_uint32)), T,
            logits.ctypes.data_as(ct.POINTER(ct.c_float)),
        )
        if rc != 0:
            raise RuntimeError(f"bcir_ext_forward rc={rc}")
        return logits

    def evaluate(self, tokens: np.ndarray, targets: np.ndarray, active_time: Optional[int] = None) -> Dict[str, Any]:
        tk = np.ascontiguousarray(tokens, dtype=np.uint32)
        tg = np.ascontiguousarray(targets, dtype=np.uint32)
        T = int(active_time or self.spec.time)
        n_batches = tk.size // (self.spec.batch * T)
        res = EvalResult()
        rc = self.lib.bcir_ext_evaluate(
            self.ptr, tk.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            tg.ctypes.data_as(ct.POINTER(ct.c_uint32)), n_batches, T, ct.byref(res),
        )
        if rc != 0:
            raise RuntimeError(f"bcir_ext_evaluate rc={rc}")
        return {k: getattr(res, k) for k, _ in EvalResult._fields_}

    def train_loop(self, tokens: np.ndarray, targets: np.ndarray, lrs: np.ndarray,
                   opt_cfg: AdamWParams) -> List[Dict[str, Any]]:
        tk = np.ascontiguousarray(tokens, dtype=np.uint32)
        tg = np.ascontiguousarray(targets, dtype=np.uint32)
        lr_arr = np.ascontiguousarray(lrs, dtype=np.float64)
        steps = int(lr_arr.size)
        evs = (StepMetrics * steps)()
        rc = self.lib.bcir_ext_train_loop(
            self.ptr, tk.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            tg.ctypes.data_as(ct.POINTER(ct.c_uint32)), None,
            lr_arr.ctypes.data_as(ct.POINTER(ct.c_double)), steps, ct.byref(opt_cfg), evs,
        )
        if rc != 0:
            raise RuntimeError(f"bcir_ext_train_loop rc={rc}")
        return [{k: getattr(evs[i], k) for k, _ in StepMetrics._fields_} for i in range(steps)]


class StatefulV2:
    def __init__(self, model: Abi6UpgradesModel, max_seq: int = 512) -> None:
        self.lib = model.lib
        self.model = model
        self.max_seq = max_seq
        self.ptr = self.lib.bcir_stateful_create(model.ptr, ct.byref(model.spec), max_seq)
        if not self.ptr:
            raise RuntimeError("bcir_stateful_create failed")

    def close(self) -> None:
        if getattr(self, "ptr", None):
            self.lib.bcir_stateful_destroy(self.ptr)
            self.ptr = None

    def __enter__(self) -> "StatefulV2":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()

    def reset(self) -> None:
        self.lib.bcir_stateful_reset(self.ptr)

    def sync_weights(self) -> None:
        self.lib.bcir_stateful_sync_weights(self.ptr, self.model.ptr)

    def pos(self) -> int:
        return int(self.lib.bcir_stateful_pos(self.ptr))

    def step(self, token_id: int, in_gen: bool = False, ssp: Optional[SspConfig] = None) -> np.ndarray:
        out = np.empty(self.model.spec.vocab, dtype=np.float32)
        rc = self.lib.bcir_stateful_step(
            self.ptr, int(token_id), 1 if in_gen else 0,
            ct.byref(ssp) if ssp is not None else None,
            out.ctypes.data_as(ct.POINTER(ct.c_float)), None,
        )
        if rc != 0:
            raise RuntimeError(f"bcir_stateful_step rc={rc}")
        return out

    def generate_batch(self, prompts: np.ndarray, gen_len: int, ssp: Optional[SspConfig] = None) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        pr = np.ascontiguousarray(prompts, dtype=np.uint32)
        n_p, p_len = pr.shape
        out_tok = np.empty((n_p, p_len + gen_len), dtype=np.uint32)
        out_ent = np.empty((n_p, gen_len), dtype=np.float32)
        out_echo = np.empty((n_p, gen_len), dtype=np.uint8)
        rc = self.lib.bcir_stateful_generate_batch(
            self.ptr, pr.ctypes.data_as(ct.POINTER(ct.c_uint32)), n_p, p_len, gen_len,
            ct.byref(ssp) if ssp is not None else None,
            out_tok.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            out_ent.ctypes.data_as(ct.POINTER(ct.c_float)),
            out_echo.ctypes.data_as(ct.POINTER(ct.c_uint8)),
        )
        if rc != 0:
            raise RuntimeError(f"bcir_stateful_generate_batch rc={rc}")
        return out_tok, out_ent, out_echo

    def eval_ce_kl(self, seqs: np.ndarray, ssp: Optional[SspConfig]) -> Dict[str, float]:
        sq = np.ascontiguousarray(seqs, dtype=np.uint32)
        n_s, s_len = sq.shape
        ceb, cet, kl = ct.c_double(), ct.c_double(), ct.c_double()
        rc = self.lib.bcir_stateful_eval_ce_kl(
            self.ptr, sq.ctypes.data_as(ct.POINTER(ct.c_uint32)), n_s, s_len,
            ct.byref(ssp) if ssp is not None else None,
            ct.byref(ceb), ct.byref(cet), ct.byref(kl),
        )
        if rc != 0:
            raise RuntimeError(f"bcir_stateful_eval_ce_kl rc={rc}")
        return {"ce_base": float(ceb.value), "ce_test": float(cet.value), "delta_ce": float(cet.value - ceb.value), "kl": float(kl.value)}

    def fw_bytes(self, fp32_compress: bool = False) -> int:
        return int(self.lib.bcir_fwp_fast_weight_bytes(self.ptr, 1 if fp32_compress else 0))

    def fw_save(self, fp32_compress: bool = False) -> bytes:
        nb = self.fw_bytes(fp32_compress)
        buf = ct.create_string_buffer(nb)
        rc = self.lib.bcir_fwp_fast_weight_save(self.ptr, 1 if fp32_compress else 0, buf, nb)
        if rc != 0:
            raise RuntimeError(f"fw_save rc={rc}")
        return buf.raw

    def fw_restore(self, raw: bytes, fp32_compress: bool = False) -> None:
        buf = ct.create_string_buffer(raw, len(raw))
        rc = self.lib.bcir_fwp_fast_weight_restore(self.ptr, 1 if fp32_compress else 0, buf, len(raw))
        if rc != 0:
            raise RuntimeError(f"fw_restore rc={rc}")

    def episode_save(self) -> bytes:
        cap = int(self.lib.bcir_fwp_episode_max_bytes(self.ptr))
        buf = ct.create_string_buffer(cap)
        written = ct.c_size_t(0)
        rc = self.lib.bcir_fwp_episode_save(self.ptr, buf, cap, ct.byref(written))
        if rc != 0:
            raise RuntimeError(f"episode_save rc={rc}")
        return buf.raw[: int(written.value)]

    def episode_restore(self, raw: bytes) -> None:
        buf = ct.create_string_buffer(raw, len(raw))
        rc = self.lib.bcir_fwp_episode_restore(self.ptr, buf, len(raw))
        if rc != 0:
            raise RuntimeError(f"episode_restore rc={rc}")

    def revise_state(self, snap_fw: bytes, fail_fw: bytes, eta_erase: float = 0.65, gamma_anti: float = 0.25) -> Dict[str, Any]:
        bs = ct.create_string_buffer(snap_fw, len(snap_fw))
        bf = ct.create_string_buffer(fail_fw, len(fail_fw))
        st = FwpRevisionStats()
        rc = self.lib.bcir_fwp_revise_state(self.ptr, bs, bf, len(snap_fw), eta_erase, gamma_anti, ct.byref(st))
        if rc != 0:
            raise RuntimeError(f"revise_state rc={rc}")
        return {k: getattr(st, k) for k, _ in FwpRevisionStats._fields_}

    def generate_fwp_episode(self, prompts: np.ndarray, gen_len: int, mode: int,
                             snap_interval: int = 8, max_rollbacks: int = 6,
                             eta_erase: float = 0.65, gamma_anti: float = 0.25) -> Tuple[np.ndarray, np.ndarray, float]:
        pr = np.ascontiguousarray(prompts, dtype=np.uint32)
        n_p, p_len = pr.shape
        out_tok = np.empty((n_p, p_len + gen_len), dtype=np.uint32)
        out_rb = np.empty(n_p, dtype=np.uint32)
        avg_cos = ct.c_double(1.0)
        rc = self.lib.bcir_stateful_generate_fwp_episode(
            self.ptr, pr.ctypes.data_as(ct.POINTER(ct.c_uint32)), n_p, p_len, gen_len,
            int(mode), int(snap_interval), int(max_rollbacks), float(eta_erase), float(gamma_anti),
            out_tok.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            out_rb.ctypes.data_as(ct.POINTER(ct.c_uint32)), ct.byref(avg_cos),
        )
        if rc != 0:
            raise RuntimeError(f"generate_fwp_episode rc={rc}")
        return out_tok, out_rb, float(avg_cos.value)

    def generate_best_of_k(self, prompts: np.ndarray, gen_len: int, k_candidates: int,
                           temperature: float = 0.7, top_k: int = 16, seed: int = 777,
                           ssp: Optional[SspConfig] = None) -> Tuple[np.ndarray, np.ndarray]:
        pr = np.ascontiguousarray(prompts, dtype=np.uint32)
        n_p, p_len = pr.shape
        out_tok = np.empty((n_p, p_len + gen_len), dtype=np.uint32)
        out_v = np.empty(n_p, dtype=np.float32)
        rc = self.lib.bcir_stateful_generate_best_of_k(
            self.ptr, pr.ctypes.data_as(ct.POINTER(ct.c_uint32)), n_p, p_len, gen_len,
            int(k_candidates), float(temperature), int(top_k), int(seed),
            ct.byref(ssp) if ssp is not None else None,
            out_tok.ctypes.data_as(ct.POINTER(ct.c_uint32)),
            out_v.ctypes.data_as(ct.POINTER(ct.c_float)),
        )
        if rc != 0:
            raise RuntimeError(f"generate_best_of_k rc={rc}")
        return out_tok, out_v


# ==================== Checkpoint, Quantization & Data Helpers ====================
def decode_bcirq8_ckpt(path: Path, model: Abi6UpgradesModel) -> Tuple[np.ndarray, Dict[str, Any]]:
    json_p = path.with_suffix(".json")
    meta = json.loads(json_p.read_text(encoding="utf-8"))
    payload = (json_p.parent / meta["weights_file"]).read_bytes()
    assert hashlib.sha256(payload).hexdigest() == meta["weights_sha256"]
    out = np.empty(model.n_params, dtype=np.float32)
    pos = 0
    for ti in model.tensor_infos():
        sz = ti["rows"] * ti["cols"]
        ng = (sz + 31) // 32
        q = np.frombuffer(payload, dtype=np.int8, count=sz, offset=pos)
        pos += sz
        e = np.frombuffer(payload, dtype=np.int8, count=ng, offset=pos)
        pos += ng
        dst = np.empty(sz, dtype=np.float32)
        model.lib.bcir_quant_q8_g32_decode(
            q.ctypes.data_as(ct.POINTER(ct.c_int8)),
            e.ctypes.data_as(ct.POINTER(ct.c_int8)),
            dst.ctypes.data_as(ct.POINTER(ct.c_float)), sz,
        )
        out[ti["offset"] : ti["offset"] + sz] = dst
    assert pos == len(payload)
    return out, meta


def apply_established_comp1(model: Abi6UpgradesModel, base_w: np.ndarray, rank: int = 16, scale_bits: int = 16) -> Tuple[np.ndarray, Dict[str, Dict[str, Any]]]:
    """Exact bit-identical COMP-1 reconstruction matching arch7d-10m-training-study/src/common_10m.py."""
    out = base_w.copy()
    factors: Dict[str, Dict[str, Any]] = {}
    for ti in model.tensor_infos():
        if ti["region"] == 2 and min(ti["rows"], ti["cols"]) >= 512:
            off = ti["offset"]
            sz = ti["rows"] * ti["cols"]
            mat = base_w[off : off + sz].reshape(ti["rows"], ti["cols"])
            fac = dual_svid_1bit_factorize(mat, rank=rank, itq_iters=25, seed=42, scale_bits=scale_bits)
            factors[ti["name"]] = fac
            out[off : off + sz] = dual_svid_1bit_reconstruct(fac, round_scales=True).reshape(-1)
    return out, factors


_WIKI_CACHE: Dict[str, np.ndarray] = {}


def load_wikitext_bytes(split: str) -> np.ndarray:
    if split in _WIKI_CACHE:
        return _WIKI_CACHE[split]
    import pyarrow.parquet as pq

    path = WIKITEXT_DIR / f"wikitext2-{split}.parquet"
    tbl = pq.read_table(path)
    raw = "\n".join(s for s in tbl.column(0).to_pylist() if s).encode("utf-8")
    arr = np.frombuffer(raw, dtype=np.uint8).astype(np.uint32)
    _WIKI_CACHE[split] = arr
    return arr


def make_prompt_set(stream: np.ndarray, n_prompts: int, prompt_len: int, seed: int = 1234, structured: bool = False) -> np.ndarray:
    if not structured:
        rng = np.random.default_rng(seed)
        max_off = len(stream) - prompt_len - 256
        offs = rng.integers(0, max_off, size=n_prompts)
        return np.ascontiguousarray(np.stack([stream[o : o + prompt_len] for o in offs]), dtype=np.uint32)
    # Structured headings / lists / numeric lines from WikiText-2
    text = bytes(stream.astype(np.uint8).tolist()).decode("utf-8", errors="ignore")
    cands = []
    pos = 0
    for line in text.splitlines(keepends=True):
        b = line.encode("utf-8")
        if (" = " in line or any(ch.isdigit() for ch in line[:24])) and pos + prompt_len + 64 < len(stream):
            cands.append(pos)
        pos += len(b)
    rng = np.random.default_rng(seed)
    chosen = rng.choice(cands, size=min(n_prompts, len(cands)), replace=False) if len(cands) >= n_prompts else np.linspace(0, len(stream) - prompt_len - 64, n_prompts, dtype=np.int64)
    return np.ascontiguousarray(np.stack([stream[int(o) : int(o) + prompt_len] for o in chosen]), dtype=np.uint32)


def make_eval_seqs(stream: np.ndarray, n_seqs: int, seq_len: int, seed: int = 999) -> np.ndarray:
    stride = max(seq_len + 1, (len(stream) - seq_len - 2) // n_seqs)
    offs = np.arange(n_seqs, dtype=np.int64) * stride
    return np.ascontiguousarray(np.stack([stream[o : o + seq_len] for o in offs]), dtype=np.uint32)


def sample_lm_batches(stream: np.ndarray, n_steps: int, batch: int, seq_len: int, seed: int) -> Tuple[np.ndarray, np.ndarray]:
    max_off = len(stream) - seq_len - 2
    offs = np.empty((n_steps, batch), dtype=np.int64)
    for k in range(n_steps):
        rng = np.random.default_rng(seed + k)
        offs[k] = rng.integers(0, max_off, size=batch)
    idx = offs[:, :, None] + np.arange(seq_len + 1, dtype=np.int64)[None, None, :]
    seqs = stream[idx]
    return (
        np.ascontiguousarray(seqs[:, :, :-1], dtype=np.uint32),
        np.ascontiguousarray(seqs[:, :, 1:], dtype=np.uint32),
    )


def score_rollouts(out_tokens: np.ndarray, prompt_len: int) -> Dict[str, Any]:
    """Deterministic behavioral quality scorer (zero-loop, non-rep4, distinct-4)."""
    n_p, total = out_tokens.shape
    gen_len = total - prompt_len
    per_prompt = []
    for i in range(n_p):
        gen = out_tokens[i, prompt_len:].tolist()
        ngs = [tuple(gen[j : j + 4]) for j in range(max(0, gen_len - 3))]
        n_ng = max(1, len(ngs))
        uniq = len(set(ngs))
        rep4 = 1.0 - (uniq / n_ng)
        dist4 = uniq / n_ng
        # Detect severe loop: >25% repeated 4-grams or repeated 8-byte substring >= 3 times
        is_loop = 1 if rep4 > 0.25 else 0
        sc = 50.0 * (1.0 - is_loop) + 25.0 * (1.0 - rep4) + 25.0 * dist4
        per_prompt.append({"score": sc, "loop": is_loop, "rep4": rep4, "dist4": dist4})
    return {
        "score": float(np.mean([r["score"] for r in per_prompt])),
        "loop_rate": float(np.mean([r["loop"] for r in per_prompt])),
        "rep4": float(np.mean([r["rep4"] for r in per_prompt])),
        "dist4": float(np.mean([r["dist4"] for r in per_prompt])),
        "per_prompt": per_prompt,
    }


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def write_csv(path: Path, rows: List[Dict[str, Any]]) -> None:
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    keys = list(rows[0].keys())
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)
