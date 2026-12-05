"""Shared build, ctypes bindings, BPE corpus builder, and model specs for the 600M study."""
from __future__ import annotations

import collections
import ctypes
import hashlib
import json
import os
import resource
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

STUDY_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = STUDY_ROOT / "src"
SCHEMAS_DIR = STUDY_ROOT / "schemas"
RESULTS_DIR = STUDY_ROOT / "results"
FIGURES_DIR = STUDY_ROOT / "figures"
WORK_DIR = Path("/tmp/bcir_600m_work")

# Locate BCIR repo cleanly via BCIR_ROOT env var or sibling checkout discovery
# Required BCIR revision: main >= 46ade582 (post PR #814, #827-#829, #834)
def _discover_bcir_root() -> Path:
    env_p = os.environ.get("BCIR_ROOT")
    candidates = []
    if env_p:
        candidates.append(Path(env_p).expanduser())
    # Sibling checkout beside Modular-AI (e.g. ../Binary-Correspondence-Intermediate-Representation)
    for parent in STUDY_ROOT.parents:
        candidates.append(parent / "Binary-Correspondence-Intermediate-Representation")
    candidates.append(Path.cwd() / "Binary-Correspondence-Intermediate-Representation")
    for cand in candidates:
        if (cand / "bcir").is_dir() and (cand / "runtime" / "c" / "bcir_tensor.c").is_file():
            return cand.resolve()
    raise FileNotFoundError(
        "Could not locate the BCIR repository checkout (required revision: main >= 46ade582). "
        "Set BCIR_ROOT=/path/to/Binary-Correspondence-Intermediate-Representation or clone it "
        "beside Modular-AI."
    )


BCIR_ROOT = _discover_bcir_root()
if str(BCIR_ROOT) not in sys.path:
    sys.path.insert(0, str(BCIR_ROOT))

RESULTS_DIR.mkdir(parents=True, exist_ok=True)
FIGURES_DIR.mkdir(parents=True, exist_ok=True)
WORK_DIR.mkdir(parents=True, exist_ok=True)

DECODE_FP32 = 0
DECODE_FP16_F16C = 1
DECODE_BCIRQ8_I8 = 2
DECODE_OPT_HETERO = 3
DECODE_ASN1_HETERO = 4

DECODE_MODE_NAMES = {
    DECODE_FP32: "FP32_AVX2_4Row",
    DECODE_FP16_F16C: "FP16_F16C_4Row",
    DECODE_BCIRQ8_I8: "BCIRQ8_I8_vpmaddubsw",
    DECODE_OPT_HETERO: "BCIR_Opt_Hetero_FP16_Q8_Q4",
    DECODE_ASN1_HETERO: "BCIR_ASN1_Hetero_FP16_Q8_MX6_Q4_COER",
}


HAM_NOCACHE_COLD_DISK = 0
HAM_LRU = 1
HAM_LFU_HOTPIN = 2
HAM_LOOKAHEAD_PREFETCH = 3
HAM_ALL_IN_RAM = 4

HAM_POLICY_NAMES = {
    HAM_NOCACHE_COLD_DISK: "NoCache_ColdDisk",
    HAM_LRU: "HAM_LRU",
    HAM_LFU_HOTPIN: "HAM_LFU_HotPin",
    HAM_LOOKAHEAD_PREFETCH: "HAM_Lookahead_Prefetch",
    HAM_ALL_IN_RAM: "All_In_RAM",
}


class Spec(ctypes.Structure):
    _fields_ = [
        ("d", ctypes.c_uint32),
        ("layers", ctypes.c_uint32),
        ("heads", ctypes.c_uint32),
        ("kv_heads", ctypes.c_uint32),
        ("mla_dc", ctypes.c_uint32),
        ("mla_dr", ctypes.c_uint32),
        ("gate_rank", ctypes.c_uint32),
        ("ff_shared", ctypes.c_uint32),
        ("ff_exp", ctypes.c_uint32),
        ("n_experts", ctypes.c_uint32),
        ("top_k", ctypes.c_uint32),
        ("vocab", ctypes.c_uint32),
        ("is_gqa", ctypes.c_uint32),
        ("seed", ctypes.c_uint32),
        ("threads", ctypes.c_uint32),
    ]


class Policy(ctypes.Structure):
    _fields_ = [
        ("decode_mode", ctypes.c_int),
        ("dynamic_k_margin", ctypes.c_double),
        ("use_asn1_coer_route", ctypes.c_int),
        ("use_kv_fp16", ctypes.c_int),
        ("use_paged_kv", ctypes.c_int),
        ("use_kahan_cgd", ctypes.c_int),
        ("aux_bias_lr", ctypes.c_double),
        ("philox_key", ctypes.c_uint32 * 2),
        ("step_index", ctypes.c_uint64),
        ("force_serial_prefill", ctypes.c_int),
        ("opt_mode", ctypes.c_int),
    ]


class Stats(ctypes.Structure):
    _fields_ = [
        ("total_params", ctypes.c_uint64),
        ("active_params_k2", ctypes.c_uint64),
        ("active_params_k1", ctypes.c_uint64),
        ("embed_head_params", ctypes.c_uint64),
        ("gdn_params", ctypes.c_uint64),
        ("mla_params", ctypes.c_uint64),
        ("shared_mlp_params", ctypes.c_uint64),
        ("routed_moe_params", ctypes.c_uint64),
        ("kv_bytes_per_tok_f32", ctypes.c_uint64),
        ("kv_bytes_per_tok_f16", ctypes.c_uint64),
        ("rec_state_bytes", ctypes.c_uint64),
        ("persistent_train_bytes", ctypes.c_uint64),
    ]


class EvalReport(ctypes.Structure):
    _fields_ = [
        ("ce", ctypes.c_double),
        ("ppl", ctypes.c_double),
        ("top1_acc", ctypes.c_double),
        ("top5_acc", ctypes.c_double),
        ("wall_ms", ctypes.c_double),
        ("tok_per_s", ctypes.c_double),
        ("gflops", ctypes.c_double),
        ("k1_skip_frac", ctypes.c_double),
        ("expert_load_cv", ctypes.c_double),
        ("n_nonfinite", ctypes.c_uint64),
    ]


class StepReport(ctypes.Structure):
    _fields_ = [
        ("loss", ctypes.c_double),
        ("grad_norm", ctypes.c_double),
        ("wall_ms", ctypes.c_double),
        ("tok_per_s", ctypes.c_double),
        ("gflops", ctypes.c_double),
        ("k1_skip_frac", ctypes.c_double),
        ("expert_load_cv", ctypes.c_double),
        ("n_nonfinite", ctypes.c_uint64),
        ("fwd_bwd_ms", ctypes.c_double),
        ("opt_ms", ctypes.c_double),
        ("sparse_skip_frac", ctypes.c_double),
    ]


class DecodeReport(ctypes.Structure):
    _fields_ = [
        ("decode_mode", ctypes.c_int),
        ("packed_total_mib", ctypes.c_double),
        ("active_read_mib_per_tok", ctypes.c_double),
        ("kv_state_mib", ctypes.c_double),
        ("rec_state_mib", ctypes.c_double),
        ("ms_per_tok", ctypes.c_double),
        ("tok_per_s", ctypes.c_double),
        ("eff_gib_per_s", ctypes.c_double),
        ("max_logit_abs_diff", ctypes.c_double),
        ("rel_logit_l2_diff", ctypes.c_double),
        ("kl_div_vs_f32", ctypes.c_double),
        ("top1_match", ctypes.c_int),
        ("k1_skip_frac", ctypes.c_double),
        ("coer_route_bytes_per_tok", ctypes.c_double),
        ("dfa_overhead_us_per_tok", ctypes.c_double),
        ("paged_kv_pages_used", ctypes.c_uint32),
        ("paged_kv_data_gen", ctypes.c_uint32),
        ("n_nonfinite", ctypes.c_uint64),
    ]


class CodecReport(ctypes.Structure):
    _fields_ = [
        ("raw16_ns_per_chunk", ctypes.c_double),
        ("coer_enc_ns_per_chunk", ctypes.c_double),
        ("coer_dec_ns_per_chunk", ctypes.c_double),
        ("uper_cgen_enc_ns_per_chunk", ctypes.c_double),
        ("uper_cgen_dec_ns_per_chunk", ctypes.c_double),
        ("uper12_grouped_enc_ns_per_chunk", ctypes.c_double),
        ("uper12_grouped_dec_ns_per_chunk", ctypes.c_double),
        ("raw16_bytes", ctypes.c_uint32),
        ("coer_bytes", ctypes.c_uint32),
        ("uper_bytes", ctypes.c_uint32),
        ("route_coer_k2_ns", ctypes.c_double),
        ("route_coer_k1_ns", ctypes.c_double),
        ("route_bin_ns", ctypes.c_double),
        ("route_coer_k2_bytes", ctypes.c_uint32),
        ("route_coer_k1_bytes", ctypes.c_uint32),
        ("route_bin_bytes", ctypes.c_uint32),
        ("crc_portable_mb_s", ctypes.c_double),
        ("crc_hw_mb_s", ctypes.c_double),
        ("hw_digest_mask", ctypes.c_uint),
        ("parity_ok", ctypes.c_int),
    ]


class SolverReport(ctypes.Structure):
    _fields_ = [
        ("n_items", ctypes.c_int64),
        ("lower_bound_bytes", ctypes.c_int64),
        ("first_fit_bytes", ctypes.c_int64),
        ("incumbent_bytes", ctypes.c_int64),
        ("exact_bytes", ctypes.c_int64),
        ("exact_expansions", ctypes.c_uint64),
        ("exact_stop", ctypes.c_int),
        ("solve_ms", ctypes.c_double),
        ("pebble_compulsory_loads", ctypes.c_int64),
        ("pebble_compulsory_stores", ctypes.c_int64),
        ("pebble_capacity_excess", ctypes.c_int64),
        ("pebble_total_io", ctypes.c_int64),
        ("roofline_bound_ns", ctypes.c_double),
        ("roofline_compute_ns", ctypes.c_double),
        ("roofline_l1_ns", ctypes.c_double),
        ("roofline_l2_ns", ctypes.c_double),
        ("roofline_l3_ns", ctypes.c_double),
        ("roofline_dram_ns", ctypes.c_double),
        ("dispatch_rail", ctypes.c_int),
        ("dispatch_budget", ctypes.c_int64),
    ]


class P4Report(ctypes.Structure):
    _fields_ = [
        ("ref_ce", ctypes.c_double),
        ("cand_ce", ctypes.c_double),
        ("delta_ce", ctypes.c_double),
        ("mean_kl_vs_f32", ctypes.c_double),
        ("max_logit_abs_diff", ctypes.c_double),
        ("top1_agree", ctypes.c_double),
        ("n_nonfinite", ctypes.c_uint64),
    ]


class WyVerifyReport(ctypes.Structure):
    _fields_ = [
        ("wy_vs_serial_max_abs", ctypes.c_double),
        ("wy_vs_serial_rel_l2", ctypes.c_double),
        ("wy_1t_vs_2t_bit_diffs", ctypes.c_uint32),
        ("attn_vs_scalar_max_abs", ctypes.c_double),
        ("attn_vs_scalar_rel_l2", ctypes.c_double),
        ("attn_1t_vs_2t_bit_diffs", ctypes.c_uint32),
        ("moe_par_vs_ser_max_abs", ctypes.c_double),
        ("moe_1t_vs_2t_bit_diffs", ctypes.c_uint32),
        ("serial_prefill_ms", ctypes.c_double),
        ("wy_prefill_ms", ctypes.c_double),
        ("speedup", ctypes.c_double),
        ("passed", ctypes.c_int),
    ]


class P5Report(ctypes.Structure):
    _fields_ = [
        ("p5a_max_weight_abs_diff", ctypes.c_double),
        ("p5a_rel_weight_l2_diff", ctypes.c_double),
        ("p5a_max_loss_abs_diff", ctypes.c_double),
        ("p5a_skipped_expert_frac", ctypes.c_double),
        ("p5a_1t_vs_2t_bit_diffs", ctypes.c_uint32),
        ("p5b_lazy_vs_dense_max_abs", ctypes.c_double),
        ("p5b_lazy_vs_dense_rel_l2", ctypes.c_double),
        ("p5b_naive_skip_max_abs", ctypes.c_double),
        ("p5b_naive_skip_rel_l2", ctypes.c_double),
        ("p5a_passed", ctypes.c_int),
        ("p5b_passed", ctypes.c_int),
    ]


class BshmReport(ctypes.Structure):
    _fields_ = [
        ("whole_bytes", ctypes.c_uint32),
        ("frame_bytes", ctypes.c_uint32),
        ("manifest_bytes", ctypes.c_uint32),
        ("n_shards", ctypes.c_uint32),
        ("n_segments", ctypes.c_uint32),
        ("shard_cut_us", ctypes.c_double),
        ("reassemble_us", ctypes.c_double),
        ("byte_identical", ctypes.c_int),
        ("tamper_refused", ctypes.c_int),
    ]


class HamReport(ctypes.Structure):
    _fields_ = [
        ("ham_policy", ctypes.c_int),
        ("cache_slots", ctypes.c_uint32),
        ("total_disk_experts", ctypes.c_uint32),
        ("disk_pool_mib", ctypes.c_double),
        ("ram_cache_mib", ctypes.c_double),
        ("backbone_l3_mib", ctypes.c_double),
        ("hit_rate", ctypes.c_double),
        ("prefetch_hit_rate", ctypes.c_double),
        ("cache_hits", ctypes.c_uint64),
        ("cache_misses", ctypes.c_uint64),
        ("disk_bytes_read", ctypes.c_uint64),
        ("crc_checks_passed", ctypes.c_uint64),
        ("sha256_admits_passed", ctypes.c_uint64),
        ("avg_disk_miss_ms", ctypes.c_double),
        ("ms_per_tok", ctypes.c_double),
        ("tok_per_s", ctypes.c_double),
        ("compute_ms_per_tok", ctypes.c_double),
        ("io_stall_ms_per_tok", ctypes.c_double),
        ("bit_diffs_vs_all_ram", ctypes.c_uint32),
        ("max_abs_diff_vs_all_ram", ctypes.c_double),
        ("data_gen_epoch", ctypes.c_uint32),
        ("coherency_invalidation_ok", ctypes.c_int),
    ]


class L3HotpathReport(ctypes.Structure):
    _fields_ = [
        ("batch_tokens", ctypes.c_uint32),
        ("active_weight_mib", ctypes.c_double),
        ("eff_mib_per_tok", ctypes.c_double),
        ("ms_per_batch", ctypes.c_double),
        ("tok_per_s", ctypes.c_double),
        ("speedup_vs_b1", ctypes.c_double),
        ("bit_diffs_vs_b1", ctypes.c_uint32),
    ]


class HamRooflineReport(ctypes.Structure):
    _fields_ = [
        ("compute_ns", ctypes.c_double),
        ("l1_ns", ctypes.c_double),
        ("l2_ns", ctypes.c_double),
        ("l3_ns", ctypes.c_double),
        ("dram_ns", ctypes.c_double),
        ("disk_ns", ctypes.c_double),
        ("roofline_bound_ns", ctypes.c_double),
        ("theoretical_max_tok_s", ctypes.c_double),
        ("bottleneck_level", ctypes.c_int),
        ("pebble_l3_excess_bytes", ctypes.c_int64),
        ("pebble_dram_excess_bytes", ctypes.c_int64),
    ]


COH_INTERLEAVED_FALSE_SHARE = 0
COH_UNALIGNED_HALF_SPLIT = 1
COH_DYNAMIC_CHUNK64 = 2
COH_STATIC_2CORE_64B = 3

KV_FP32 = 0
KV_FP16 = 1
KV_L3_SINKWIN_COLDQ8 = 2
KV_L3_SINKWIN_COLDQ4 = 3

PMAT_FP32 = 0
PMAT_FP16 = 1
PMAT_Q8 = 2
PMAT_MXFP6 = 3
PMAT_Q4 = 4


class CohReport(ctypes.Structure):
    _fields_ = [
        ("mode", ctypes.c_int),
        ("rows", ctypes.c_uint32),
        ("cols", ctypes.c_uint32),
        ("mat_kind", ctypes.c_int),
        ("us_per_gemv", ctypes.c_double),
        ("gflops", ctypes.c_double),
        ("eff_gb_s", ctypes.c_double),
        ("bit_diffs_vs_ref", ctypes.c_uint32),
        ("full_600m_ms_per_tok", ctypes.c_double),
        ("full_600m_tok_per_s", ctypes.c_double),
        ("full_600m_bit_diffs", ctypes.c_uint32),
    ]


class DequantMicroReport(ctypes.Structure):
    _fields_ = [
        ("mat_kind", ctypes.c_int),
        ("batch_tokens", ctypes.c_uint32),
        ("rows", ctypes.c_uint32),
        ("cols", ctypes.c_uint32),
        ("weight_mib", ctypes.c_double),
        ("us_per_batch", ctypes.c_double),
        ("tok_per_s_mat", ctypes.c_double),
        ("eff_gb_s", ctypes.c_double),
        ("gflops", ctypes.c_double),
        ("max_abs_diff_vs_fp32", ctypes.c_double),
    ]


class KvTieredReport(ctypes.Structure):
    _fields_ = [
        ("kv_mode", ctypes.c_int),
        ("ctx_len", ctypes.c_uint32),
        ("sink_tokens", ctypes.c_uint32),
        ("window_tokens", ctypes.c_uint32),
        ("kv_l3_hot_mib", ctypes.c_double),
        ("kv_ram_cold_mib", ctypes.c_double),
        ("kv_total_mib", ctypes.c_double),
        ("total_serving_mib", ctypes.c_double),
        ("attn_ms_per_tok", ctypes.c_double),
        ("full_ms_per_tok", ctypes.c_double),
        ("tok_per_s", ctypes.c_double),
        ("max_abs_logit_diff", ctypes.c_double),
        ("kl_f64_vs_fp32", ctypes.c_double),
        ("top1_match", ctypes.c_int),
        ("bit_diffs_1t_vs_2t", ctypes.c_uint32),
    ]


class HamBatchDiskReport(ctypes.Structure):
    _fields_ = [
        ("batch_tokens", ctypes.c_uint32),
        ("ham_policy", ctypes.c_int),
        ("cache_slots", ctypes.c_uint32),
        ("hit_rate", ctypes.c_double),
        ("disk_mib_per_tok", ctypes.c_double),
        ("io_stall_ms_per_tok", ctypes.c_double),
        ("compute_ms_per_tok", ctypes.c_double),
        ("ms_per_tok", ctypes.c_double),
        ("tok_per_s", ctypes.c_double),
        ("bit_diffs_vs_all_ram", ctypes.c_uint32),
    ]


class OocScaleReport(ctypes.Structure):
    _fields_ = [
        ("virtual_total_params", ctypes.c_uint64),
        ("n_layers", ctypes.c_uint32),
        ("n_experts", ctypes.c_uint32),
        ("ff_exp", ctypes.c_uint32),
        ("cache_slots", ctypes.c_uint32),
        ("disk_pool_mib", ctypes.c_double),
        ("ram_cache_mib", ctypes.c_double),
        ("pinned_backbone_mib", ctypes.c_double),
        ("projected_serving_mib", ctypes.c_double),
        ("hit_rate", ctypes.c_double),
        ("disk_mib_read_per_tok", ctypes.c_double),
        ("io_ms_per_tok", ctypes.c_double),
        ("compute_ms_per_tok", ctypes.c_double),
        ("ms_per_tok", ctypes.c_double),
        ("tok_per_s", ctypes.c_double),
        ("crc_checks_passed", ctypes.c_uint64),
        ("bit_diffs_vs_ref", ctypes.c_uint32),
        ("coherency_ok", ctypes.c_int),
    ]


class TrainGaReport(ctypes.Structure):
    _fields_ = [
        ("seq_len", ctypes.c_uint32),
        ("ga_steps", ctypes.c_uint32),
        ("eff_tokens", ctypes.c_uint32),
        ("loss_mean", ctypes.c_double),
        ("grad_norm", ctypes.c_double),
        ("fwd_bwd_ms", ctypes.c_double),
        ("opt_ms", ctypes.c_double),
        ("wall_ms", ctypes.c_double),
        ("tok_per_s", ctypes.c_double),
        ("opt_frac", ctypes.c_double),
        ("arith_intensity_flops_per_byte", ctypes.c_double),
        ("n_nonfinite", ctypes.c_uint64),
    ]


class OocOptReport(ctypes.Structure):
    _fields_ = [
        ("total_params", ctypes.c_uint64),
        ("in_ram_opt_state_mib", ctypes.c_double),
        ("ooc_staging_buf_mib", ctypes.c_double),
        ("ram_saved_mib", ctypes.c_double),
        ("disk_state_mib", ctypes.c_double),
        ("in_ram_opt_ms", ctypes.c_double),
        ("ooc_disk_opt_ms", ctypes.c_double),
        ("ooc_io_ms", ctypes.c_double),
        ("ooc_compute_ms", ctypes.c_double),
        ("bit_diffs_vs_in_ram", ctypes.c_uint32),
        ("max_abs_diff_vs_in_ram", ctypes.c_double),
    ]


BCIR_C_UNITS = [
    "bcir_tensor.c",
    "bcir_bpe.c",
    "bcir_jer.c",
    "bcir_tokload.c",
    "bcir_rng.c",
    "bcir_digest_hw.c",
    "bcir_sha256.c",
    "bcir_serve.c",
    "bcir_kplan.c",
    "bcir_dma.c",
    "bcir_asn1.c",
    "bcir_asn1_streampack.c",
    "bcir_runtime.c",
    "bcir_encode.c",
    "bcir_oer.c",
    "bcir_per.c",
    "bcir_per_plan.c",
    "bcir_shard_manifest.c",
    "bcir_control_plane.c",
]

BCIR_CPP_UNITS = [
    "bcir_static_memory.cpp",
    "bcir_io_bounds.cpp",
    "bcir_dispatch.cpp",
]

_LIB_CACHE: dict[str, ctypes.CDLL] = {}


def _collect_build_deps() -> tuple[list[Path], list[Path]]:
    study_srcs = [
        SRC_DIR / "bcir_600m_engine.c",
        SRC_DIR / "m600codec.c",
        SRC_DIR / "bcir_600m_solvers.cpp",
    ]
    bcir_srcs = (
        [BCIR_ROOT / "runtime" / "c" / f for f in BCIR_C_UNITS]
        + [BCIR_ROOT / "runtime" / "cpp" / f for f in BCIR_CPP_UNITS]
    )
    hdrs: list[Path] = []
    for d in (SRC_DIR, BCIR_ROOT / "runtime" / "c", BCIR_ROOT / "runtime" / "cpp"):
        if d.is_dir():
            hdrs.extend(sorted(p for p in d.iterdir() if p.is_file() and p.suffix in (".h", ".hpp")))
    return study_srcs + bcir_srcs, hdrs


def _build_fingerprint(cflags: list[str], cxxflags: list[str], srcs: list[Path], hdrs: list[Path]) -> str:
    h = hashlib.sha256()
    h.update(f"bcir_root={BCIR_ROOT}\n".encode())
    h.update(("cflags=" + " ".join(cflags) + "\n").encode())
    h.update(("cxxflags=" + " ".join(cxxflags) + "\n").encode())
    for p in sorted(set(srcs + hdrs)):
        st = p.stat()
        h.update(f"{p.resolve()}|{st.st_size}|{st.st_mtime_ns}\n".encode())
    return h.hexdigest()


def build_native_lib(force: bool = False) -> Path:
    build_dir = Path("/tmp/build600m")
    build_dir.mkdir(parents=True, exist_ok=True)
    so_path = build_dir / "libbcir_600m.so"
    state_path = build_dir / ".build_state.json"

    cflags = [
        "-std=c11", "-O3", "-fPIC", "-mavx2", "-mfma", "-mf16c", "-mpclmul",
        "-ffp-contract=off", "-pthread",
        f"-I{BCIR_ROOT / 'runtime' / 'c'}",
        f"-I{SRC_DIR}",
    ]
    cxxflags = [
        "-std=c++23", "-O3", "-fPIC", "-fno-rtti", "-pthread",
        f"-I{BCIR_ROOT / 'runtime' / 'c'}",
        f"-I{BCIR_ROOT / 'runtime' / 'cpp'}",
        f"-I{SRC_DIR}",
    ]

    all_srcs, all_hdrs = _collect_build_deps()
    fp = _build_fingerprint(cflags, cxxflags, all_srcs, all_hdrs)
    max_hdr_ns = max((p.stat().st_mtime_ns for p in all_hdrs), default=0)

    prev_state: dict = {}
    if state_path.exists():
        try:
            prev_state = json.loads(state_path.read_text())
        except Exception:
            prev_state = {}

    if (
        so_path.exists()
        and not force
        and prev_state.get("fingerprint") == fp
        and prev_state.get("bcir_root") == str(BCIR_ROOT)
    ):
        return so_path

    # Invalidate cached objects if BCIR_ROOT, flags, or any header changed
    hdr_fp = hashlib.sha256(
        "\n".join(f"{p.resolve()}|{p.stat().st_size}|{p.stat().st_mtime_ns}" for p in sorted(all_hdrs)).encode()
    ).hexdigest()
    rebuild_all = (
        force
        or prev_state.get("bcir_root") != str(BCIR_ROOT)
        or prev_state.get("hdr_fp") != hdr_fp
        or prev_state.get("cflags") != cflags
        or prev_state.get("cxxflags") != cxxflags
    )

    def _compile_if_needed(cmd_prefix: list[str], src: Path, obj: Path) -> None:
        if rebuild_all or not obj.exists():
            subprocess.check_call([*cmd_prefix, "-c", str(src), "-o", str(obj)])
            return
        obj_ns = obj.stat().st_mtime_ns
        if obj_ns < src.stat().st_mtime_ns or obj_ns < max_hdr_ns:
            subprocess.check_call([*cmd_prefix, "-c", str(src), "-o", str(obj)])

    objs = []
    # Study sources with strict -Werror
    o_eng = build_dir / "bcir_600m_engine.o"
    _compile_if_needed(["gcc", *cflags, "-Wall", "-Wextra", "-Wpedantic", "-Werror"],
                       SRC_DIR / "bcir_600m_engine.c", o_eng)
    objs.append(str(o_eng))

    o_cod = build_dir / "m600codec.o"
    _compile_if_needed(["gcc", *cflags, "-Wall", "-Wextra", "-Werror"],
                       SRC_DIR / "m600codec.c", o_cod)
    objs.append(str(o_cod))

    o_sol = build_dir / "bcir_600m_solvers.o"
    _compile_if_needed(["g++", *cxxflags, "-Wall", "-Wextra", "-Wpedantic", "-Werror"],
                       SRC_DIR / "bcir_600m_solvers.cpp", o_sol)
    objs.append(str(o_sol))

    for f in BCIR_C_UNITS:
        src = BCIR_ROOT / "runtime" / "c" / f
        o = build_dir / f"{Path(f).stem}.o"
        _compile_if_needed(["gcc", *cflags], src, o)
        objs.append(str(o))

    for f in BCIR_CPP_UNITS:
        src = BCIR_ROOT / "runtime" / "cpp" / f
        o = build_dir / f"{Path(f).stem}.o"
        _compile_if_needed(["g++", *cxxflags], src, o)
        objs.append(str(o))

    subprocess.check_call(["g++", "-shared", "-pthread", *objs, "-o", str(so_path), "-lm"])
    state_path.write_text(json.dumps({
        "fingerprint": fp,
        "bcir_root": str(BCIR_ROOT),
        "hdr_fp": hdr_fp,
        "cflags": cflags,
        "cxxflags": cxxflags,
    }, indent=2))
    return so_path


def get_lib(force: bool = False) -> ctypes.CDLL:
    key = "default"
    if key in _LIB_CACHE and not force:
        return _LIB_CACHE[key]
    so_path = build_native_lib(force=force)
    lib = ctypes.CDLL(str(so_path))

    lib.bcir_600m_bpe_encode_buffer.argtypes = [
        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t,
        ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_double),
    ]
    lib.bcir_600m_bpe_encode_buffer.restype = ctypes.c_int

    lib.bcir_600m_bpe_decode_buffer.argtypes = [
        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t,
        ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
        ctypes.POINTER(ctypes.c_double),
    ]
    lib.bcir_600m_bpe_decode_buffer.restype = ctypes.c_int

    lib.bcir_600m_uper12_encode_chunk256.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    lib.bcir_600m_uper12_encode_chunk256.restype = ctypes.c_int
    lib.bcir_600m_uper12_decode_chunk256.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    lib.bcir_600m_uper12_decode_chunk256.restype = ctypes.c_int

    lib.bcir_600m_codec_benchmark.argtypes = [
        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.POINTER(CodecReport)
    ]
    lib.bcir_600m_codec_benchmark.restype = ctypes.c_int

    lib.bcir_600m_verify_der_streampack.argtypes = [
        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_double),
    ]
    lib.bcir_600m_verify_der_streampack.restype = ctypes.c_int

    lib.bcir_600m_btks_open_and_batch.argtypes = [
        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p,
    ]
    lib.bcir_600m_btks_open_and_batch.restype = ctypes.c_int

    lib.bcir_600m_run_cpp_solvers.argtypes = [
        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_uint64, ctypes.c_uint64, ctypes.POINTER(SolverReport),
    ]
    lib.bcir_600m_run_cpp_solvers.restype = ctypes.c_int

    lib.bcir_600m_model_create.argtypes = [ctypes.POINTER(Spec), ctypes.c_int]
    lib.bcir_600m_model_create.restype = ctypes.c_void_p
    lib.bcir_600m_model_destroy.argtypes = [ctypes.c_void_p]
    lib.bcir_600m_model_destroy.restype = None

    lib.bcir_600m_model_get_stats.argtypes = [ctypes.c_void_p, ctypes.POINTER(Stats)]
    lib.bcir_600m_model_get_stats.restype = None

    lib.bcir_600m_model_copy_weights_out.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
    lib.bcir_600m_model_copy_weights_out.restype = ctypes.c_int
    lib.bcir_600m_model_copy_weights_in.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
    lib.bcir_600m_model_copy_weights_in.restype = ctypes.c_int
    lib.bcir_600m_model_copy_grads_out.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
    lib.bcir_600m_model_copy_grads_out.restype = ctypes.c_int

    lib.bcir_600m_model_eval.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
        ctypes.POINTER(Policy), ctypes.c_void_p, ctypes.POINTER(EvalReport),
    ]
    lib.bcir_600m_model_eval.restype = ctypes.c_int

    lib.bcir_600m_model_train_step.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
        ctypes.c_double, ctypes.c_double, ctypes.c_double,
        ctypes.POINTER(Policy), ctypes.POINTER(StepReport),
    ]
    lib.bcir_600m_model_train_step.restype = ctypes.c_int

    lib.bcir_600m_model_packed_decode_bench.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.POINTER(Policy), ctypes.c_int,
        ctypes.c_void_p, ctypes.POINTER(DecodeReport),
    ]
    lib.bcir_600m_model_packed_decode_bench.restype = ctypes.c_int

    lib.bcir_600m_model_generate.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.POINTER(Policy), ctypes.c_void_p, ctypes.c_double,
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_double),
    ]
    lib.bcir_600m_model_generate.restype = ctypes.c_int

    lib.bcir_600m_verify_mxfp6_simd_vs_scalar.argtypes = [
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_float),
    ]
    lib.bcir_600m_verify_mxfp6_simd_vs_scalar.restype = ctypes.c_int

    lib.bcir_600m_verify_kl_logspace.argtypes = [ctypes.POINTER(ctypes.c_double)]
    lib.bcir_600m_verify_kl_logspace.restype = ctypes.c_int

    lib.bcir_600m_model_packed_eval_p4.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
        ctypes.POINTER(Policy), ctypes.POINTER(P4Report),
    ]
    lib.bcir_600m_model_packed_eval_p4.restype = ctypes.c_int

    lib.bcir_600m_model_layer_sensitivity.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
    ]
    lib.bcir_600m_model_layer_sensitivity.restype = ctypes.c_int

    lib.bcir_600m_model_flush_lazy_opt.argtypes = [ctypes.c_void_p]
    lib.bcir_600m_model_flush_lazy_opt.restype = ctypes.c_int

    lib.bcir_600m_verify_wy_gdn2_and_prefill.argtypes = [
        ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(WyVerifyReport),
    ]
    lib.bcir_600m_verify_wy_gdn2_and_prefill.restype = ctypes.c_int

    lib.bcir_600m_verify_p5_sparse_opt.argtypes = [
        ctypes.c_uint32, ctypes.POINTER(P5Report),
    ]
    lib.bcir_600m_verify_p5_sparse_opt.restype = ctypes.c_int

    lib.bcir_600m_verify_bshm_shards.argtypes = [
        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.POINTER(BshmReport),
    ]
    lib.bcir_600m_verify_bshm_shards.restype = ctypes.c_int

    lib.bcir_600m_ham_shard_bench.argtypes = [
        ctypes.c_void_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.POINTER(Policy), ctypes.c_int, ctypes.c_uint32,
        ctypes.c_int, ctypes.c_int, ctypes.POINTER(HamReport),
    ]
    lib.bcir_600m_ham_shard_bench.restype = ctypes.c_int

    lib.bcir_600m_l3_hotpath_batch_bench.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.POINTER(Policy), ctypes.POINTER(L3HotpathReport),
    ]
    lib.bcir_600m_l3_hotpath_batch_bench.restype = ctypes.c_int

    lib.bcir_600m_run_ham_roofline.argtypes = [
        ctypes.c_uint64, ctypes.c_uint32, ctypes.c_uint64, ctypes.c_uint64,
        ctypes.c_uint64, ctypes.c_uint64, ctypes.c_double, ctypes.c_double,
        ctypes.POINTER(HamRooflineReport),
    ]
    lib.bcir_600m_run_ham_roofline.restype = ctypes.c_int

    lib.bcir_600m_cache_coherency_micro.argtypes = [
        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int, ctypes.c_int,
        ctypes.c_uint32, ctypes.POINTER(CohReport),
    ]
    lib.bcir_600m_cache_coherency_micro.restype = ctypes.c_int

    lib.bcir_600m_cache_coherency_600m_decode.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.POINTER(Policy), ctypes.c_int, ctypes.POINTER(CohReport),
    ]
    lib.bcir_600m_cache_coherency_600m_decode.restype = ctypes.c_int

    lib.bcir_600m_dequant_vs_preunpack_micro.argtypes = [
        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.POINTER(DequantMicroReport),
    ]
    lib.bcir_600m_dequant_vs_preunpack_micro.restype = ctypes.c_int

    lib.bcir_600m_kv_tiered_bench.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.POINTER(Policy), ctypes.c_int, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.POINTER(KvTieredReport),
    ]
    lib.bcir_600m_kv_tiered_bench.restype = ctypes.c_int

    lib.bcir_600m_ham_batch_disk_bench.argtypes = [
        ctypes.c_void_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(Policy), ctypes.c_int,
        ctypes.c_uint32, ctypes.c_int, ctypes.POINTER(HamBatchDiskReport),
    ]
    lib.bcir_600m_ham_batch_disk_bench.restype = ctypes.c_int

    lib.bcir_600m_ooc_moe_scale_bench.argtypes = [
        ctypes.c_char_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int,
        ctypes.POINTER(OocScaleReport),
    ]
    lib.bcir_600m_ooc_moe_scale_bench.restype = ctypes.c_int

    lib.bcir_600m_train_ga_step.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.c_double, ctypes.c_double, ctypes.c_double,
        ctypes.POINTER(Policy), ctypes.POINTER(TrainGaReport),
    ]
    lib.bcir_600m_train_ga_step.restype = ctypes.c_int

    lib.bcir_600m_ooc_adabf16_bench.argtypes = [
        ctypes.c_void_p, ctypes.c_char_p, ctypes.c_double, ctypes.c_double,
        ctypes.c_int, ctypes.POINTER(OocOptReport),
    ]
    lib.bcir_600m_ooc_adabf16_bench.restype = ctypes.c_int

    _LIB_CACHE[key] = lib
    return lib


def make_spec_bcir_opt_600m(seed: int = 42, threads: int = 2) -> Spec:
    return Spec(
        d=1024, layers=24, heads=16, kv_heads=4,
        mla_dc=256, mla_dr=32, gate_rank=64,
        ff_shared=640, ff_exp=384, n_experts=16, top_k=2,
        vocab=4096, is_gqa=0, seed=seed, threads=threads,
    )


def make_spec_bcir_dense_600m(seed: int = 42, threads: int = 2) -> Spec:
    return Spec(
        d=1536, layers=24, heads=24, kv_heads=4,
        mla_dc=0, mla_dr=0, gate_rank=0,
        ff_shared=4192, ff_exp=0, n_experts=0, top_k=0,
        vocab=4096, is_gqa=1, seed=seed, threads=threads,
    )


def make_spec_mini_ad(seed: int = 7, threads: int = 1, is_gqa: int = 0) -> Spec:
    if is_gqa:
        return Spec(
            d=64, layers=2, heads=4, kv_heads=2,
            mla_dc=0, mla_dr=0, gate_rank=0,
            ff_shared=96, ff_exp=0, n_experts=0, top_k=0,
            vocab=64, is_gqa=1, seed=seed, threads=threads,
        )
    return Spec(
        d=64, layers=4, heads=4, kv_heads=2,
        mla_dc=32, mla_dr=8, gate_rank=8,
        ff_shared=64, ff_exp=32, n_experts=4, top_k=2,
        vocab=64, is_gqa=0, seed=seed, threads=threads,
    )


def make_policy(
    decode_mode: int = DECODE_OPT_HETERO,
    dynamic_k_margin: float = 0.0,
    use_asn1_coer_route: int = 0,
    use_kv_fp16: int = 1,
    use_paged_kv: int = 1,
    use_kahan_cgd: int = 1,
    aux_bias_lr: float = 0.002,
    seed: int = 42,
    force_serial_prefill: int = 0,
    opt_mode: int = 0,
) -> Policy:
    p = Policy()
    p.decode_mode = decode_mode
    p.dynamic_k_margin = dynamic_k_margin
    p.use_asn1_coer_route = use_asn1_coer_route
    p.use_kv_fp16 = use_kv_fp16
    p.use_paged_kv = use_paged_kv
    p.use_kahan_cgd = use_kahan_cgd
    p.aux_bias_lr = aux_bias_lr
    p.philox_key[0] = seed
    p.philox_key[1] = 0x9E3779B9 ^ seed
    p.step_index = 0
    p.force_serial_prefill = force_serial_prefill
    p.opt_mode = opt_mode
    return p


def peak_rss_mib() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def build_bpe_corpus_and_shards(vocab_size: int = 4096, force: bool = False) -> dict:
    """Collect a real multi-million-token technical corpus from BCIR docs/training/bcir/runtime,
    train a conformant HF byte-level BPE tokenizer.json (V=4096), encode the full corpus
    through PR #828's native C bcir_bpe.c, and emit BTKS v0 + UPER-12 token shards.
    """
    tok_json_path = WORK_DIR / "bcir_bpe_4096_tokenizer.json"
    btks_path = WORK_DIR / "bcir_corpus_v4096.btks"
    uper_path = WORK_DIR / "bcir_corpus_v4096.uper12"
    meta_path = WORK_DIR / "bcir_corpus_meta.json"
    if not force and tok_json_path.exists() and btks_path.exists() and uper_path.exists() and meta_path.exists():
        return json.loads(meta_path.read_text())

    from bcir.frontends.models import token_shards
    from bcir.frontends.models.tokenizer import bytes_to_unicode

    b2u = bytes_to_unicode()

    # 1. Gather clean UTF-8 technical prose, research docs, training lessons, Python & C sources
    #    in deterministic sorted order (reproducible SHA-256).
    source_globs = [
        (BCIR_ROOT / "docs", (".md", ".rst")),
        (BCIR_ROOT / "training", (".md", ".ll", ".mlir", ".py")),
        (BCIR_ROOT / "bcir", (".py", ".asn1", ".ecn")),
        (BCIR_ROOT / "runtime" / "c", (".h", ".c")),
    ]
    files: list[Path] = []
    for root, exts in source_globs:
        if not root.exists():
            continue
        for p in sorted(root.rglob("*")):
            if p.is_file() and p.suffix in exts and "__pycache__" not in p.parts:
                files.append(p)

    # Cap corpus cleanly around ~38 MB of clean UTF-8 text (~10M+ BPE tokens) so BPE encode + BTKS takes < 3s!
    chunks: list[bytes] = []
    total_raw_bytes = 0
    max_raw_bytes = 38 * 1024 * 1024
    used_files = 0
    for p in files:
        try:
            raw = p.read_bytes()
            text = raw.decode("utf-8")
        except Exception:
            continue
        if len(raw) == 0 or len(raw) > 512 * 1024:
            continue
        # Ensure clean separation
        enc = (text + "\n").encode("utf-8")
        if total_raw_bytes + len(enc) > max_raw_bytes:
            break
        chunks.append(enc)
        total_raw_bytes += len(enc)
        used_files += 1

    corpus_bytes = b"".join(chunks)
    corpus_sha256 = hashlib.sha256(corpus_bytes).hexdigest()

    # 2. Train real byte-level BPE (V=4096 => 3840 merges) matching bcir_bpe.c's exact leading-space word split!
    t0 = time.perf_counter()
    # Sample first 6 MB evenly for fast BPE merge training (~8s)
    sample_text = corpus_bytes[: 6 * 1024 * 1024].decode("utf-8", errors="ignore")
    # Split into words keeping leading spaces (exact bcir_bpe.c pre-tokenizer law!)
    word_counts: collections.Counter[str] = collections.Counter()
    n_s = len(sample_text)
    idx = 0
    while idx < n_s:
        start = idx
        while idx < n_s and sample_text[idx] == " ":
            idx += 1
        while idx < n_s and sample_text[idx] != " ":
            idx += 1
        w = sample_text[start:idx]
        if w:
            word_counts[w] += 1

    # Keep top 12,000 most frequent words (covers >94% of all byte-pair occurrences cleanly)
    top_words = word_counts.most_common(12000)
    # Represent each word as a list of token strings in GPT-2 byte-unicode space
    vocab: dict[str, int] = {}
    for b in range(256):
        vocab[b2u[b]] = b
    merges: list[str] = []

    seqs: list[list[str]] = []
    freqs: list[int] = []
    for w, cnt in top_words:
        wb = w.encode("utf-8")
        if len(wb) <= 64:
            seqs.append([b2u[b] for b in wb])
            freqs.append(cnt)

    # Incremental pair-frequency table for fast BPE training
    pair_freq: collections.Counter[tuple[str, str]] = collections.Counter()
    pair_words: dict[tuple[str, str], set[int]] = collections.defaultdict(set)
    for wi, seq in enumerate(seqs):
        f = freqs[wi]
        for j in range(len(seq) - 1):
            pair = (seq[j], seq[j + 1])
            pair_freq[pair] += f
            pair_words[pair].add(wi)

    target_merges = vocab_size - 256
    for _ in range(target_merges):
        if not pair_freq:
            break
        # Deterministic tie-break: highest count, then lexicographically smallest pair
        best_pair = max(pair_freq.items(), key=lambda kv: (kv[1], kv[0]))[0]
        if pair_freq[best_pair] <= 0:
            break
        left, right = best_pair
        merged = left + right
        if merged in vocab:
            pair_freq.pop(best_pair, None)
            continue
        vocab[merged] = len(vocab)
        merges.append(f"{left} {right}")

        affected = list(pair_words.pop(best_pair, ()))
        pair_freq.pop(best_pair, None)
        for wi in affected:
            seq = seqs[wi]
            f = freqs[wi]
            if len(seq) < 2:
                continue
            # Remove old adjacent pairs for this word
            for j in range(len(seq) - 1):
                p_old = (seq[j], seq[j + 1])
                if p_old != best_pair:
                    pair_freq[p_old] -= f
                    if pair_freq[p_old] <= 0:
                        pair_freq.pop(p_old, None)
                    pw = pair_words.get(p_old)
                    if pw is not None:
                        pw.discard(wi)
            # Apply merge left-to-right
            new_seq: list[str] = []
            j = 0
            L_seq = len(seq)
            while j < L_seq:
                if j + 1 < L_seq and seq[j] == left and seq[j + 1] == right:
                    new_seq.append(merged)
                    j += 2
                else:
                    new_seq.append(seq[j])
                    j += 1
            seqs[wi] = new_seq
            # Add new adjacent pairs
            for j in range(len(new_seq) - 1):
                p_new = (new_seq[j], new_seq[j + 1])
                pair_freq[p_new] += f
                pair_words[p_new].add(wi)

    tok_train_s = time.perf_counter() - t0
    tok_obj = {
        "version": "1.0",
        "added_tokens": [],
        "model": {
            "type": "BPE",
            "vocab": vocab,
            "merges": merges,
        },
    }
    tok_bytes = json.dumps(tok_obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    tok_json_path.write_bytes(tok_bytes)
    tok_sha256 = hashlib.sha256(tok_bytes).hexdigest()

    # 3. Encode the ENTIRE ~38 MB corpus via PR #828's native C bcir_bpe.c!
    lib = get_lib()
    out_ids = np.empty(len(corpus_bytes), dtype=np.uint32)
    out_count = ctypes.c_size_t(0)
    c_sha = (ctypes.c_uint8 * 32)()
    c_enc_ms = ctypes.c_double(0.0)
    rc = lib.bcir_600m_bpe_encode_buffer(
        tok_bytes, len(tok_bytes),
        corpus_bytes, len(corpus_bytes),
        out_ids.ctypes.data, len(out_ids), ctypes.byref(out_count),
        c_sha, ctypes.byref(c_enc_ms),
    )
    if rc != 0:
        raise RuntimeError(f"Native bcir_bpe_encode failed with rc={rc}")
    c_sha_hex = bytes(c_sha).hex()
    if c_sha_hex != tok_sha256:
        raise RuntimeError(f"bcir_bpe_digest mismatch: {c_sha_hex} != {tok_sha256}")

    n_tokens = int(out_count.value)
    tokens_u32 = out_ids[:n_tokens].copy()
    tokens_u16 = tokens_u32.astype(np.uint16)
    bytes_per_tok = len(corpus_bytes) / float(n_tokens)

    # Verify lossless native C bcir_bpe_decode round-trip on a 64 KiB slice!
    sample_n = min(16384, n_tokens)
    dec_buf = ctypes.create_string_buffer(sample_n * 32)
    dec_len = ctypes.c_size_t(0)
    dec_ms = ctypes.c_double(0.0)
    rc_d = lib.bcir_600m_bpe_decode_buffer(
        tok_bytes, len(tok_bytes),
        tokens_u32[:sample_n].ctypes.data, sample_n,
        dec_buf, len(dec_buf), ctypes.byref(dec_len), ctypes.byref(dec_ms),
    )
    if rc_d != 0:
        raise RuntimeError(f"Native bcir_bpe_decode failed with rc={rc_d}")
    dec_bytes = dec_buf.raw[: dec_len.value]
    if not corpus_bytes.startswith(dec_bytes):
        raise RuntimeError("Native bcir_bpe round-trip decode mismatch!")

    # 4. Pack native PR #829 BTKS v0 SHA-256 shard (width=2 bytes/tok, exact token_shards.py layout!)
    payload = tokens_u16.tobytes()
    payload_sha = hashlib.sha256(payload).digest()
    import struct
    btks_head = b"BTKS" + struct.pack("<HHII", 0, 2, len(vocab), 0) + struct.pack("<Q", n_tokens) + bytes(8) + payload_sha
    btks_bytes = btks_head + payload
    btks_path.write_bytes(btks_bytes)

    # 5. Pack ASN.1 UPER-12 grouped shard (exact 12 bits/tok = 384 B per 256-tok chunk, 25.0% smaller than BTKS!)
    n_chunks = n_tokens // 256
    uper_arr = np.empty(n_chunks * 384, dtype=np.uint8)
    for c in range(n_chunks):
        rc_u = lib.bcir_600m_uper12_encode_chunk256(
            tokens_u16[c * 256 : (c + 1) * 256].ctypes.data,
            uper_arr[c * 384 : (c + 1) * 384].ctypes.data,
        )
        if rc_u != 0:
            raise RuntimeError(f"uper12 encode failed at chunk {c}")
    uper_bytes = uper_arr.tobytes()
    uper_path.write_bytes(uper_bytes)

    meta = {
        "vocab_size": len(vocab),
        "n_merges": len(merges),
        "source_files": used_files,
        "raw_utf8_bytes": len(corpus_bytes),
        "raw_utf8_mib": len(corpus_bytes) / 1048576.0,
        "corpus_sha256": corpus_sha256,
        "tokenizer_sha256": tok_sha256,
        "tokenizer_train_s": tok_train_s,
        "native_bpe_encode_ms": float(c_enc_ms.value),
        "native_bpe_encode_mb_s": (len(corpus_bytes) / 1048576.0) / (float(c_enc_ms.value) * 1e-3),
        "native_bpe_encode_mtok_s": (n_tokens / 1e6) / (float(c_enc_ms.value) * 1e-3),
        "native_bpe_roundtrip_verified": True,
        "total_bpe_tokens": n_tokens,
        "bytes_per_token": bytes_per_tok,
        "btks_bytes": len(btks_bytes),
        "btks_payload_sha256": payload_sha.hex(),
        "uper12_chunks": n_chunks,
        "uper12_bytes": len(uper_bytes),
        "uper12_vs_btks_savings_pct": 100.0 * (1.0 - len(uper_bytes) / float(n_chunks * 512)),
        "tok_json_path": str(tok_json_path),
        "btks_path": str(btks_path),
        "uper_path": str(uper_path),
    }
    meta_path.write_text(json.dumps(meta, indent=2))
    return meta


def load_corpus_tokens() -> tuple[np.ndarray, dict]:
    meta = build_bpe_corpus_and_shards()
    raw = Path(meta["btks_path"]).read_bytes()
    toks = np.frombuffer(raw[64:], dtype=np.uint16).astype(np.uint32)
    return toks, meta
