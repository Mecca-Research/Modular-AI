"""Shared build harness, ctypes ABI bindings, and model specifications for the
BCIR 17-Paper 600M-to-1.02B Architecture & Optimization Study.

Links directly against BCIR's native C11/C++23 runtime units including the newly
landed `runtime/c/bcir_arch_ops.c` (C twin of `bcir/kbcir/arch_ops.py`).
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

STUDY_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = STUDY_DIR / "src"
RESULTS_DIR = STUDY_DIR / "results"
FIGURES_DIR = STUDY_DIR / "figures"
MODULAR_AI_ROOT = STUDY_DIR.parent.parent
GPT_DATA_DIR = MODULAR_AI_ROOT / "GPT Data"
BCIR_ROOT = MODULAR_AI_ROOT.parent / "Binary-Correspondence-Intermediate-Representation"
BCIR_C_DIR = BCIR_ROOT / "runtime" / "c"
BCIR_CPP_DIR = BCIR_ROOT / "runtime" / "cpp"
BUILD_DIR = Path("/tmp/bcir_17p_build")

# Layer mixer constants
LAYER_GDN2 = 0
LAYER_LINOSS_IM = 1
LAYER_LINOSS_IMEX = 2
LAYER_MLA = 3

# FFN constants
FFN_COER_MOE = 0
FFN_AOE = 1
FFN_DENSE = 2

# Quantization modes
QUANT_FP32 = 0
QUANT_FP16 = 1
QUANT_BCIRQ8 = 2
QUANT_UPER_Q4 = 3
QUANT_HIGGS4 = 4
QUANT_SVD_HIGGS4 = 5
QUANT_HIGGS_DP_MIX = 6

QUANT_NAMES = {
    QUANT_FP32: "FP32",
    QUANT_FP16: "FP16 (F16C)",
    QUANT_BCIRQ8: "BCIRQ8 (g=32)",
    QUANT_UPER_Q4: "UPER-Q4 (Uniform)",
    QUANT_HIGGS4: "HIGGS-4 (FWHT+LloydMax)",
    QUANT_SVD_HIGGS4: "SVDQuant(r=16)+HIGGS-4",
    QUANT_HIGGS_DP_MIX: "HIGGS-DP Mixed-Bit",
}

MAX_LAYERS = 40
MAX_AD_GROUPS = 128


class Spec(ctypes.Structure):
    _fields_ = [
        ("d", ctypes.c_uint32),
        ("layers", ctypes.c_uint32),
        ("heads", ctypes.c_uint32),
        ("mla_dc", ctypes.c_uint32),
        ("mla_dr", ctypes.c_uint32),
        ("gate_rank", ctypes.c_uint32),
        ("ff_shared", ctypes.c_uint32),
        ("ff_exp", ctypes.c_uint32),
        ("n_experts", ctypes.c_uint32),
        ("top_k", ctypes.c_uint32),
        ("aoe_d_low", ctypes.c_uint32),
        ("vocab", ctypes.c_uint32),
        ("ffn_type", ctypes.c_uint32),
        ("use_laurel", ctypes.c_uint32),
        ("use_ssmax", ctypes.c_uint32),
        ("use_mta", ctypes.c_uint32),
        ("use_lm2", ctypes.c_uint32),
        ("mtp_heads", ctypes.c_uint32),
        ("bf16_experts", ctypes.c_uint32),
        ("seed", ctypes.c_uint32),
        ("threads", ctypes.c_uint32),
        ("layer_types", ctypes.c_uint8 * MAX_LAYERS),
    ]


class TrainPolicy(ctypes.Structure):
    _fields_ = [
        ("lr", ctypes.c_double),
        ("weight_decay", ctypes.c_double),
        ("grad_clip", ctypes.c_double),
        ("aux_bias_lr", ctypes.c_double),
        ("dynamic_k_margin", ctypes.c_double),
        ("mtp_loss_weight", ctypes.c_double),
        ("use_sgg", ctypes.c_int),
        ("use_sparse_opt", ctypes.c_int),
        ("ooc_opt_mode", ctypes.c_int),
        ("freeze_experts", ctypes.c_int),
        ("philox_key", ctypes.c_uint32 * 2),
        ("step_index", ctypes.c_uint64),
        ("ooc_path", ctypes.c_char_p),
    ]


class Stats(ctypes.Structure):
    _fields_ = [
        ("total_params", ctypes.c_uint64),
        ("active_params_k2", ctypes.c_uint64),
        ("active_params_k1", ctypes.c_uint64),
        ("embed_head_params", ctypes.c_uint64),
        ("mixer_params", ctypes.c_uint64),
        ("mla_params", ctypes.c_uint64),
        ("laurel_params", ctypes.c_uint64),
        ("lm2_params", ctypes.c_uint64),
        ("mtp_params", ctypes.c_uint64),
        ("shared_ffn_params", ctypes.c_uint64),
        ("routed_ffn_params", ctypes.c_uint64),
        ("model_ram_bytes", ctypes.c_uint64),
        ("opt_ram_bytes", ctypes.c_uint64),
        ("kv_bytes_per_tok_f16", ctypes.c_uint64),
    ]


class StepReport(ctypes.Structure):
    _fields_ = [
        ("loss", ctypes.c_double),
        ("ntp_loss", ctypes.c_double),
        ("mtp_loss", ctypes.c_double),
        ("grad_norm", ctypes.c_double),
        ("wall_ms", ctypes.c_double),
        ("fwd_bwd_ms", ctypes.c_double),
        ("opt_ms", ctypes.c_double),
        ("ooc_io_ms", ctypes.c_double),
        ("tok_per_s", ctypes.c_double),
        ("k1_skip_frac", ctypes.c_double),
        ("sparse_skip_frac", ctypes.c_double),
        ("expert_load_cv", ctypes.c_double),
        ("sgg_mean_scale", ctypes.c_double),
        ("peak_rss_mib", ctypes.c_double),
        ("n_nonfinite", ctypes.c_uint64),
    ]


class EvalReport(ctypes.Structure):
    _fields_ = [
        ("ce", ctypes.c_double),
        ("ppl", ctypes.c_double),
        ("top1_acc", ctypes.c_double),
        ("top5_acc", ctypes.c_double),
        ("mtp_accept_avg", ctypes.c_double),
        ("wall_ms", ctypes.c_double),
        ("tok_per_s", ctypes.c_double),
        ("k1_skip_frac", ctypes.c_double),
        ("expert_load_cv", ctypes.c_double),
        ("n_nonfinite", ctypes.c_uint64),
    ]


class AdGroup(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_char * 48),
        ("layer_idx", ctypes.c_uint32),
        ("n_checked", ctypes.c_uint32),
        ("cosine", ctypes.c_double),
        ("max_rel_err", ctypes.c_double),
        ("max_abs_err", ctypes.c_double),
        ("grad_norm_an", ctypes.c_double),
        ("grad_norm_fd", ctypes.c_double),
        ("passed", ctypes.c_int),
    ]


class QuantDecodeReport(ctypes.Structure):
    _fields_ = [
        ("quant_mode", ctypes.c_int),
        ("packed_total_mib", ctypes.c_double),
        ("active_read_mib_per_tok", ctypes.c_double),
        ("bits_per_weight", ctypes.c_double),
        ("ms_per_tok", ctypes.c_double),
        ("tok_per_s_b1", ctypes.c_double),
        ("tok_per_s_b4", ctypes.c_double),
        ("tok_per_s_b8", ctypes.c_double),
        ("tok_per_s_mtp_b1", ctypes.c_double),
        ("mtp_accept_len", ctypes.c_double),
        ("mtp_tokens_verified", ctypes.c_uint32),
        ("fp32_self_check_max_diff", ctypes.c_double),
        ("val_ce_fp32", ctypes.c_double),
        ("val_ce_quant", ctypes.c_double),
        ("val_ce_delta", ctypes.c_double),
        ("val_ppl_fp32", ctypes.c_double),
        ("val_ppl_quant", ctypes.c_double),
        ("val_ppl_delta", ctypes.c_double),
        ("top1_next_tok_acc_fp32", ctypes.c_double),
        ("top1_next_tok_acc_quant", ctypes.c_double),
        ("top1_agree_vs_fp32", ctypes.c_double),
        ("max_logit_abs_diff", ctypes.c_double),
        ("rel_logit_l2_diff", ctypes.c_double),
        ("kl_div_vs_f32", ctypes.c_double),
        ("mtp_exact_match", ctypes.c_int),
        ("n_nonfinite", ctypes.c_uint64),
    ]


class KvReport(ctypes.Structure):
    _fields_ = [
        ("context_len", ctypes.c_uint32),
        ("n_mla_layers", ctypes.c_uint32),
        ("sink_tokens", ctypes.c_uint32),
        ("window_tokens", ctypes.c_uint32),
        ("eval_tail_tokens", ctypes.c_uint32),
        ("passkey_span_len", ctypes.c_uint32),
        ("dense_fp16_kv_mib", ctypes.c_double),
        ("sink_win_q4_kv_mib", ctypes.c_double),
        ("namm_sink_q4_kv_mib", ctypes.c_double),
        ("namm_eviction_ratio", ctypes.c_double),
        ("namm_score_us", ctypes.c_double),
        ("attn_l2_err_sink_q4", ctypes.c_double),
        ("attn_l2_err_namm_q4", ctypes.c_double),
        ("suffix_ce_dense", ctypes.c_double),
        ("suffix_ce_sink_q4", ctypes.c_double),
        ("suffix_ce_namm_q4", ctypes.c_double),
        ("suffix_ppl_dense", ctypes.c_double),
        ("suffix_ppl_sink_q4", ctypes.c_double),
        ("suffix_ppl_namm_q4", ctypes.c_double),
        ("passkey_key_retained_frac", ctypes.c_double),
        ("passkey_ce_dense", ctypes.c_double),
        ("passkey_ce_sink_q4", ctypes.c_double),
        ("passkey_ce_namm_q4", ctypes.c_double),
        ("passkey_top1_agree_sink_q4", ctypes.c_double),
        ("passkey_top1_agree_namm_q4", ctypes.c_double),
        ("decode_us_per_tok_dense", ctypes.c_double),
        ("decode_us_per_tok_namm", ctypes.c_double),
    ]


class HamReport(ctypes.Structure):
    _fields_ = [
        ("disk_bundle_mib", ctypes.c_double),
        ("ram_resident_mib", ctypes.c_double),
        ("l3_hot_mib", ctypes.c_double),
        ("cold_expert_hit_rate", ctypes.c_double),
        ("uncached_io_gb_s", ctypes.c_double),
        ("cached_pread_gb_s", ctypes.c_double),
        ("io_mode", ctypes.c_char * 32),
        ("ham_tok_per_s_b1_cold", ctypes.c_double),
        ("ham_tok_per_s_b4_cold", ctypes.c_double),
        ("ham_tok_per_s_b8_cold", ctypes.c_double),
        ("ham_tok_per_s_b8_cached", ctypes.c_double),
        ("modelled_nvme_gen4_tok_s_b1", ctypes.c_double),
        ("modelled_nvme_gen4_tok_s_b8", ctypes.c_double),
        ("peak_rss_mib", ctypes.c_double),
        ("parity_zero_diff", ctypes.c_int),
        ("tmsao3_refused_on_kvm", ctypes.c_int),
    ]


class SolverReport(ctypes.Structure):
    _fields_ = [
        ("n_items", ctypes.c_int64),
        ("exact_bytes", ctypes.c_int64),
        ("first_fit_bytes", ctypes.c_int64),
        ("solve_ms", ctypes.c_double),
        ("pebble_total_io", ctypes.c_int64),
        ("roofline_bound_ns", ctypes.c_double),
        ("dispatch_rail", ctypes.c_int),
        ("context_shard_count", ctypes.c_int64),
        ("context_shard_max_bytes", ctypes.c_int64),
    ]


def struct_to_dict(s: ctypes.Structure) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, _ in s._fields_:
        val = getattr(s, name)
        if isinstance(val, bytes):
            out[name] = val.decode("utf-8", errors="replace")
        elif hasattr(val, "__len__") and not isinstance(val, str):
            out[name] = list(val)
        else:
            out[name] = val
    return out


# Exact BCIR C & C++23 runtime units linked into libbcir_17p.so
BCIR_C_UNITS = [
    "bcir_arch_ops.c",
    "bcir_tensor.c",
    "bcir_runtime.c",
    "bcir_sha256.c",
    "bcir_ed25519.c",
    "bcir_plan_sign.c",
    "bcir_rng.c",
    "bcir_digest_hw.c",
    "bcir_tokload.c",
    "bcir_asn1.c",
    "bcir_jer.c",
    "bcir_bpe.c",
    "bcir_dma.c",
]

BCIR_CPP_UNITS = [
    "bcir_static_memory.cpp",
    "bcir_io_bounds.cpp",
    "bcir_dispatch.cpp",
    "bcir_context_shard.cpp",
]


def build_shared_library(force: bool = False) -> Path:
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    so_path = BUILD_DIR / "libbcir_17p.so"

    c_sources = [SRC_DIR / "bcir_17p_core.c", SRC_DIR / "bcir_17p_serve.c"] + [
        BCIR_C_DIR / u for u in BCIR_C_UNITS
    ]
    cpp_sources = [SRC_DIR / "bcir_17p_solvers.cpp"] + [
        BCIR_CPP_DIR / u for u in BCIR_CPP_UNITS
    ]
    headers = [
        SRC_DIR / "bcir_17p_engine.h",
        SRC_DIR / "bcir_17p_internal.h",
        BCIR_C_DIR / "bcir_arch_ops.h",
    ]

    if not force and so_path.exists():
        newest = max(p.stat().st_mtime for p in c_sources + cpp_sources + headers)
        if so_path.stat().st_mtime >= newest:
            return so_path

    objs: list[Path] = []
    c_flags = [
        "gcc",
        "-std=c11",
        "-O3",
        "-fPIC",
        "-ffp-contract=off",
        "-mavx2",
        "-mfma",
        "-mf16c",
        "-mpclmul",
        "-pthread",
        "-I",
        str(SRC_DIR),
        "-I",
        str(BCIR_C_DIR),
    ]
    for src in c_sources:
        obj = BUILD_DIR / f"{src.stem}.o"
        extra = ["-Wall", "-Wextra", "-Wpedantic", "-Werror"] if src.parent == SRC_DIR else ["-w"]
        cmd = c_flags + extra + ["-c", str(src), "-o", str(obj)]
        subprocess.run(cmd, check=True)
        objs.append(obj)

    cpp_flags = [
        "g++",
        "-std=c++23",
        "-O3",
        "-fPIC",
        "-fno-rtti",
        "-pthread",
        "-I",
        str(SRC_DIR),
        "-I",
        str(BCIR_C_DIR),
        "-I",
        str(BCIR_CPP_DIR),
    ]
    for src in cpp_sources:
        obj = BUILD_DIR / f"{src.stem}_cpp.o"
        extra = ["-Wall", "-Wextra", "-Werror"] if src.parent == SRC_DIR else ["-w"]
        cmd = cpp_flags + extra + ["-c", str(src), "-o", str(obj)]
        subprocess.run(cmd, check=True)
        objs.append(obj)

    link_cmd = ["g++", "-shared", "-pthread"] + [str(o) for o in objs] + ["-lm", "-o", str(so_path)]
    subprocess.run(link_cmd, check=True)
    return so_path


def load_lib(force: bool = False) -> ctypes.CDLL:
    so = build_shared_library(force=force)
    lib = ctypes.CDLL(str(so))

    lib.bcir_17p_bpe_encode.argtypes = [
        ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_uint32), ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
        ctypes.POINTER(ctypes.c_uint8), ctypes.POINTER(ctypes.c_double),
    ]
    lib.bcir_17p_bpe_encode.restype = ctypes.c_int

    lib.bcir_17p_bpe_decode.argtypes = [
        ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_uint32), ctypes.c_size_t,
        ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
        ctypes.POINTER(ctypes.c_double),
    ]
    lib.bcir_17p_bpe_decode.restype = ctypes.c_int

    lib.bcir_17p_uper13_encode_256.argtypes = [
        ctypes.POINTER(ctypes.c_uint16), ctypes.POINTER(ctypes.c_uint8)
    ]
    lib.bcir_17p_uper13_encode_256.restype = ctypes.c_int
    lib.bcir_17p_uper13_decode_256.argtypes = [
        ctypes.POINTER(ctypes.c_uint8), ctypes.POINTER(ctypes.c_uint32)
    ]
    lib.bcir_17p_uper13_decode_256.restype = ctypes.c_int

    lib.bcir_17p_crc32_hw.argtypes = [
        ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_uint)
    ]
    lib.bcir_17p_crc32_hw.restype = ctypes.c_uint32

    lib.bcir_17p_btks_batch.argtypes = [
        ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_uint64, ctypes.POINTER(ctypes.c_uint32), ctypes.c_int,
        ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint8),
    ]
    lib.bcir_17p_btks_batch.restype = ctypes.c_int

    lib.bcir_17p_run_cpp_solvers.argtypes = [
        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.c_uint64, ctypes.c_uint64, ctypes.c_uint32,
        ctypes.POINTER(SolverReport),
    ]
    lib.bcir_17p_run_cpp_solvers.restype = ctypes.c_int

    lib.bcir_17p_model_create.argtypes = [ctypes.POINTER(Spec), ctypes.c_int, ctypes.c_char_p]
    lib.bcir_17p_model_create.restype = ctypes.c_void_p
    lib.bcir_17p_model_destroy.argtypes = [ctypes.c_void_p]
    lib.bcir_17p_model_destroy.restype = None
    lib.bcir_17p_model_get_stats.argtypes = [ctypes.c_void_p, ctypes.POINTER(Stats)]
    lib.bcir_17p_model_get_stats.restype = None
    lib.bcir_17p_model_save_weights.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    lib.bcir_17p_model_save_weights.restype = ctypes.c_int
    lib.bcir_17p_model_load_weights.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    lib.bcir_17p_model_load_weights.restype = ctypes.c_int
    lib.bcir_17p_model_reset_opt_state.argtypes = [ctypes.c_void_p]
    lib.bcir_17p_model_reset_opt_state.restype = ctypes.c_int
    lib.bcir_17p_current_rss_mib.argtypes = []
    lib.bcir_17p_current_rss_mib.restype = ctypes.c_double
    lib.bcir_17p_peak_rss_mib.argtypes = []
    lib.bcir_17p_peak_rss_mib.restype = ctypes.c_double

    lib.bcir_17p_train_step.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_uint32, ctypes.POINTER(TrainPolicy), ctypes.POINTER(StepReport),
    ]
    lib.bcir_17p_train_step.restype = ctypes.c_int

    lib.bcir_17p_distill_step.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_uint32), ctypes.c_uint32, ctypes.c_double,
        ctypes.c_double, ctypes.POINTER(TrainPolicy), ctypes.POINTER(StepReport),
    ]
    lib.bcir_17p_distill_step.restype = ctypes.c_int

    lib.bcir_17p_eval.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_uint32, ctypes.c_double, ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(EvalReport),
    ]
    lib.bcir_17p_eval.restype = ctypes.c_int

    lib.bcir_17p_eval_mtp_speculative.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_double, ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_uint32),
    ]
    lib.bcir_17p_eval_mtp_speculative.restype = ctypes.c_int

    lib.bcir_17p_generate_sample.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_double, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double),
    ]
    lib.bcir_17p_generate_sample.restype = ctypes.c_int

    lib.bcir_17p_minitron_prune.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double),
    ]
    lib.bcir_17p_minitron_prune.restype = ctypes.c_int

    lib.bcir_17p_soup_capture_delta.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_size_t),
    ]
    lib.bcir_17p_soup_capture_delta.restype = ctypes.c_int

    lib.bcir_17p_soup_apply_blend.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(ctypes.c_float)),
        ctypes.POINTER(ctypes.c_float), ctypes.c_uint32, ctypes.c_size_t,
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_double),
    ]
    lib.bcir_17p_soup_apply_blend.restype = ctypes.c_int

    lib.bcir_17p_quant_decode_bench.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_int, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint8), ctypes.c_double,
        ctypes.POINTER(QuantDecodeReport),
    ]
    lib.bcir_17p_quant_decode_bench.restype = ctypes.c_int

    lib.bcir_17p_prefill_bench.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_uint32, ctypes.c_int,
        ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_double),
    ]
    lib.bcir_17p_prefill_bench.restype = ctypes.c_int

    lib.bcir_17p_real_prefill_kv_bench.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_double, ctypes.POINTER(KvReport),
    ]
    lib.bcir_17p_real_prefill_kv_bench.restype = ctypes.c_int

    lib.bcir_17p_ham_serve_bench.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_int, ctypes.c_char_p, ctypes.c_double, ctypes.POINTER(HamReport),
    ]
    lib.bcir_17p_ham_serve_bench.restype = ctypes.c_int

    lib.bcir_17p_verify_ad_groups.argtypes = [
        ctypes.POINTER(Spec), ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_uint32, ctypes.c_float, ctypes.c_uint32,
        ctypes.POINTER(AdGroup), ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
    ]
    lib.bcir_17p_verify_ad_groups.restype = ctypes.c_int

    lib.bcir_17p_verify_ad_and_determinism.argtypes = [
        ctypes.POINTER(Spec), ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_uint32, ctypes.c_char_p, ctypes.POINTER(ctypes.c_double),
        ctypes.POINTER(ctypes.c_double), ctypes.POINTER(ctypes.c_uint64),
        ctypes.POINTER(ctypes.c_uint64),
    ]
    lib.bcir_17p_verify_ad_and_determinism.restype = ctypes.c_int
    return lib


def make_layer_pattern(layers: int, mode: str) -> list[int]:
    """Build 3:1 recurrent-to-MLA layer schedules."""
    pat: list[int] = []
    for l in range(layers):
        if (l + 1) % 4 == 0:
            pat.append(LAYER_MLA)
        elif mode == "gdn2":
            pat.append(LAYER_GDN2)
        elif mode == "linoss_im":
            pat.append(LAYER_LINOSS_IM)
        elif mode == "linoss_imex":
            pat.append(LAYER_LINOSS_IMEX)
        elif mode == "hybrid":
            # 2 GDN-2 + 1 LinOSS-IM + 1 MLA per 4-layer block (12 GDN-2 + 6 LinOSS-IM + 6 MLA @ 24L)
            pat.append(LAYER_LINOSS_IM if (l % 4) == 2 else LAYER_GDN2)
        else:
            raise ValueError(f"Unknown layer pattern mode: {mode}")
    return pat


def build_spec(
    *,
    d: int,
    layers: int,
    heads: int,
    mla_dc: int,
    ff_shared: int,
    ff_exp: int,
    n_experts: int = 16,
    top_k: int = 2,
    aoe_d_low: int = 64,
    vocab: int = 8192,
    layer_mode: str = "hybrid",
    ffn_type: int = FFN_COER_MOE,
    use_laurel: int = 1,
    use_ssmax: int = 1,
    use_mta: int = 1,
    use_lm2: int = 1,
    mtp_heads: int = 4,
    bf16_experts: int = 1,
    seed: int = 20261206,
    threads: int = 2,
) -> Spec:
    sp = Spec()
    sp.d = d
    sp.layers = layers
    sp.heads = heads
    sp.mla_dc = mla_dc
    sp.mla_dr = min(32, d // heads)
    sp.gate_rank = min(64, d // 4)
    sp.ff_shared = ff_shared
    sp.ff_exp = ff_exp
    sp.n_experts = n_experts
    sp.top_k = top_k
    sp.aoe_d_low = aoe_d_low
    sp.vocab = vocab
    sp.ffn_type = ffn_type
    sp.use_laurel = use_laurel
    sp.use_ssmax = use_ssmax
    sp.use_mta = use_mta
    sp.use_lm2 = use_lm2
    sp.mtp_heads = mtp_heads
    sp.bf16_experts = bf16_experts
    sp.seed = seed
    sp.threads = threads
    pat = make_layer_pattern(layers, layer_mode)
    for i, lt in enumerate(pat):
        sp.layer_types[i] = lt
    return sp


def get_matched_600m_shootout_specs(
    seed: int, vocab: int = 8192, threads: int = 2
) -> dict[str, Spec]:
    """Matched 600M multi-seed shootout pair (exact ~620M parameter parity,
    identical seed, identical batches, identical µP LR, exact reverse-mode AD)."""
    return {
        # M2: Hybrid 12 GDN-2 + 6 LinOSS-IM + 6 MLA-SSMax-MTA-LM2 + LAuReL + COER-MoE + MTP-4 (621.60M)
        "M2_BCIR_Next_600M": build_spec(
            d=1024, layers=24, heads=16, mla_dc=256, ff_shared=640, ff_exp=384,
            n_experts=16, top_k=2, vocab=vocab, layer_mode="hybrid", ffn_type=FFN_COER_MOE,
            use_laurel=1, use_ssmax=1, use_mta=1, use_lm2=1, mtp_heads=4,
            bf16_experts=1, seed=seed, threads=threads,
        ),
        # M3: Pure 18 LinOSS-IM + 6 MLA-SSMax-MTA-LM2 + LAuReL + Router-Free AoE + MTP-4 (620.08M)
        "M3_BCIR_AoE_LinOSS_600M": build_spec(
            d=1024, layers=24, heads=16, mla_dc=256, ff_shared=640, ff_exp=528,
            n_experts=16, top_k=2, aoe_d_low=64, vocab=vocab, layer_mode="linoss_im",
            ffn_type=FFN_AOE, use_laurel=1, use_ssmax=1, use_mta=1, use_lm2=1,
            mtp_heads=4, bf16_experts=1, seed=seed, threads=threads,
        ),
    }


def get_full_scale_specs(vocab: int = 8192, threads: int = 2) -> dict[str, Spec]:
    """Full reference spec table (including matched 600M shootout specs)."""
    return {
        "M1_BCIR_v1_ASN1_600M": build_spec(
            d=1024, layers=24, heads=16, mla_dc=256, ff_shared=640, ff_exp=384,
            n_experts=16, top_k=2, vocab=vocab, layer_mode="gdn2", ffn_type=FFN_COER_MOE,
            use_laurel=0, use_ssmax=0, use_mta=0, use_lm2=0, mtp_heads=1,
            bf16_experts=1, seed=101, threads=threads,
        ),
        **get_matched_600m_shootout_specs(seed=101, vocab=vocab, threads=threads),
    }


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    lib = load_lib(force=True)
    print(f"Built & loaded {BUILD_DIR / 'libbcir_17p.so'}")
    for name, sp in get_full_scale_specs().items():
        # Print exact parameter counts without keeping all models alive at once
        m = lib.bcir_17p_model_create(ctypes.byref(sp), 0, None)
        assert m, f"Failed to create {name}"
        st = Stats()
        lib.bcir_17p_model_get_stats(m, ctypes.byref(st))
        print(
            f"  {name:24s}: total={st.total_params/1e6:7.2f}M  "
            f"act_k2={st.active_params_k2/1e6:6.2f}M  "
            f"act_k1={st.active_params_k1/1e6:6.2f}M  "
            f"model_ram={st.model_ram_bytes/1048576:7.1f} MiB  "
            f"kv_f16={st.kv_bytes_per_tok_f16} B/tok"
        )
        lib.bcir_17p_model_destroy(m)
    print(f"Peak RSS after 600M..1.02B creation sweep: {lib.bcir_17p_peak_rss_mib():.1f} MiB")
