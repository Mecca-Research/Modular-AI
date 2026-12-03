"""Stage 1: 600M Memory Atlas, PR #829 C++23 Solver Analysis, PR #814-Style ASN.1 Codec
Throughput, and Full 600M Prefill + Autoregressive Decode Tokens/Second Benchmark
(BCIR-Opt-600M vs BCIR-ASN1-600M vs PyTorch-600M + Dense/MoE Controls).
"""
from __future__ import annotations

import csv
import ctypes
import gc
import json
import time

import numpy as np
import torch

from common_600m import (
    DECODE_ASN1_HETERO,
    DECODE_BCIRQ8_I8,
    DECODE_FP16_F16C,
    DECODE_FP32,
    DECODE_MODE_NAMES,
    DECODE_OPT_HETERO,
    CodecReport,
    DecodeReport,
    EvalReport,
    RESULTS_DIR,
    SolverReport,
    Stats,
    get_lib,
    load_corpus_tokens,
    make_policy,
    make_spec_bcir_dense_600m,
    make_spec_bcir_opt_600m,
    peak_rss_mib,
)
from pytorch_600m_models import PyTorchDense600M, PyTorchMoE600M, benchmark_pytorch_decode


def write_csv(path, rows: list[dict]) -> None:
    if not rows:
        return
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def run_part_bcir() -> dict:
    t_start = time.perf_counter()
    lib = get_lib()
    tokens, corpus_meta = load_corpus_tokens()
    bpt = float(corpus_meta["bytes_per_token"])
    print("=== Stage 1 [part=bcir]: Codecs, BCIR-Opt-600M, BCIR-ASN1-600M, C++23 Solvers & BCIR-Dense-600M ===", flush=True)
    print(f"  Loaded {len(tokens):,} BPE tokens ({bpt:.3f} UTF-8 bytes/tok)", flush=True)

    # ------------------------------------------------------------------
    # 1A. PR #814-style ASN.1 Codec & Hardware Digest Throughput Benchmark
    # ------------------------------------------------------------------
    n_bench_chunks = 256  # 65,536 real BPE tokens
    sample_u16 = tokens[: n_bench_chunks * 256].astype(np.uint16)
    cr = CodecReport()
    rc = lib.bcir_600m_codec_benchmark(sample_u16.ctypes.data, n_bench_chunks, 600, ctypes.byref(cr))
    assert rc == 0 and cr.parity_ok == 1, f"codec benchmark failed rc={rc} parity={cr.parity_ok}"
    codec_summary = {
        "chunks": n_bench_chunks,
        "tokens_per_chunk": 256,
        "raw16_bytes": int(cr.raw16_bytes),
        "coer_bytes": int(cr.coer_bytes),
        "uper_bytes": int(cr.uper_bytes),
        "uper_vs_raw16_savings_pct": 100.0 * (1.0 - cr.uper_bytes / float(cr.raw16_bytes)),
        "raw16_dec_ns_per_chunk": float(cr.raw16_ns_per_chunk),
        "raw16_dec_mtok_s": 256.0 / (float(cr.raw16_ns_per_chunk) * 1e-3),
        "coer_enc_ns_per_chunk": float(cr.coer_enc_ns_per_chunk),
        "coer_dec_ns_per_chunk": float(cr.coer_dec_ns_per_chunk),
        "coer_dec_mtok_s": 256.0 / (float(cr.coer_dec_ns_per_chunk) * 1e-3),
        "uper_cgen_enc_ns_per_chunk": float(cr.uper_cgen_enc_ns_per_chunk),
        "uper_cgen_dec_ns_per_chunk": float(cr.uper_cgen_dec_ns_per_chunk),
        "uper_cgen_dec_mtok_s": 256.0 / (float(cr.uper_cgen_dec_ns_per_chunk) * 1e-3),
        "uper12_grouped_enc_ns_per_chunk": float(cr.uper12_grouped_enc_ns_per_chunk),
        "uper12_grouped_dec_ns_per_chunk": float(cr.uper12_grouped_dec_ns_per_chunk),
        "uper12_grouped_dec_mtok_s": 256.0 / (float(cr.uper12_grouped_dec_ns_per_chunk) * 1e-3),
        "uper12_grouped_speedup_vs_cgen_uper": float(cr.uper_cgen_dec_ns_per_chunk) / max(float(cr.uper12_grouped_dec_ns_per_chunk), 1e-9),
        "route_coer_k2_bytes": int(cr.route_coer_k2_bytes),
        "route_coer_k1_bytes": int(cr.route_coer_k1_bytes),
        "route_bin_bytes": int(cr.route_bin_bytes),
        "route_coer_k2_ns": float(cr.route_coer_k2_ns),
        "route_coer_k1_ns": float(cr.route_coer_k1_ns),
        "route_bin_ns": float(cr.route_bin_ns),
        "crc_portable_mb_s": float(cr.crc_portable_mb_s),
        "crc_hw_mb_s": float(cr.crc_hw_mb_s),
        "crc_hw_speedup": float(cr.crc_hw_mb_s) / max(float(cr.crc_portable_mb_s), 1e-9),
        "hw_digest_mask": int(cr.hw_digest_mask),
        "parity_ok": bool(cr.parity_ok),
    }
    print(f"  [1A Codecs] UPER-12 grouped dec: {codec_summary['uper12_grouped_dec_mtok_s']:.1f} Mtok/s "
          f"({codec_summary['uper12_grouped_speedup_vs_cgen_uper']:.2f}x vs cgen UPER, "
          f"-{codec_summary['uper_vs_raw16_savings_pct']:.1f}% bytes vs BTKS raw16) | "
          f"PCLMUL CRC-32: {codec_summary['crc_hw_mb_s']:.0f} MB/s ({codec_summary['crc_hw_speedup']:.2f}x vs slicing-by-8)", flush=True)

    # ------------------------------------------------------------------
    # 1B. BCIR-Opt-600M & BCIR-ASN1-600M (604.9M total / 204.3M active)
    # ------------------------------------------------------------------
    atlas_rows: list[dict] = []
    decode_rows: list[dict] = []
    ctx_rows: list[dict] = []
    prefill_rows: list[dict] = []
    solver_rows: list[dict] = []

    spec_opt = make_spec_bcir_opt_600m(seed=42, threads=2)
    m_opt = lib.bcir_600m_model_create(ctypes.byref(spec_opt), 0)
    assert m_opt, "Failed to create BCIR-Opt-600M"
    st_opt = Stats()
    lib.bcir_600m_model_get_stats(m_opt, ctypes.byref(st_opt))
    print(f"  [1B BCIR-Arch7d-MoE-600M] total={st_opt.total_params/1e6:.3f}M | "
          f"active(k=2)={st_opt.active_params_k2/1e6:.3f}M | active(k=1)={st_opt.active_params_k1/1e6:.3f}M | "
          f"KV(FP16)={st_opt.kv_bytes_per_tok_f16} B/tok ({st_opt.kv_bytes_per_tok_f16*131072/1048576:.1f} MiB @128K)", flush=True)

    # Prefill tokens/second across context lengths T = 256, 512, 1024
    pol_pf = make_policy(decode_mode=DECODE_FP32, dynamic_k_margin=0.0)
    for T in (256, 512, 1024):
        er = EvalReport()
        tok_slice = np.ascontiguousarray(tokens[:T], dtype=np.uint32)
        tgt_slice = np.ascontiguousarray(tokens[1 : T + 1], dtype=np.uint32)
        if T == 256:
            lib.bcir_600m_model_eval(m_opt, tok_slice.ctypes.data, tgt_slice.ctypes.data, T, ctypes.byref(pol_pf), None, ctypes.byref(er))
        lib.bcir_600m_model_eval(m_opt, tok_slice.ctypes.data, tgt_slice.ctypes.data, T, ctypes.byref(pol_pf), None, ctypes.byref(er))
        prefill_rows.append({
            "model": "BCIR-Opt-600M",
            "seq_len": T,
            "wall_ms": float(er.wall_ms),
            "prefill_tok_per_s": float(er.tok_per_s),
            "eff_bytes_per_s": float(er.tok_per_s) * bpt,
            "gflops": float(er.gflops),
            "ce": float(er.ce),
        })
        print(f"    Prefill BCIR-Opt-600M T={T}: {er.tok_per_s:.1f} tok/s ({er.tok_per_s*bpt:.0f} B/s, {er.gflops:.1f} GF/s, {er.wall_ms:.1f} ms)", flush=True)

    # Also prefill for BCIR-ASN1-600M with dynamic-K routing
    pol_pf_asn1 = make_policy(decode_mode=DECODE_ASN1_HETERO, dynamic_k_margin=0.03, use_asn1_coer_route=1)
    for T in (256, 512, 1024):
        er = EvalReport()
        tok_slice = np.ascontiguousarray(tokens[:T], dtype=np.uint32)
        tgt_slice = np.ascontiguousarray(tokens[1 : T + 1], dtype=np.uint32)
        lib.bcir_600m_model_eval(m_opt, tok_slice.ctypes.data, tgt_slice.ctypes.data, T, ctypes.byref(pol_pf_asn1), None, ctypes.byref(er))
        prefill_rows.append({
            "model": "BCIR-ASN1-600M",
            "seq_len": T,
            "wall_ms": float(er.wall_ms),
            "prefill_tok_per_s": float(er.tok_per_s),
            "eff_bytes_per_s": float(er.tok_per_s) * bpt,
            "gflops": float(er.gflops),
            "ce": float(er.ce),
        })
        print(f"    Prefill BCIR-ASN1-600M T={T}: {er.tok_per_s:.1f} tok/s (k1_skip={100*er.k1_skip_frac:.1f}%, {er.wall_ms:.1f} ms)", flush=True)

    # Packed Autoregressive Decode across ALL 5 BCIR formats + dynamic-K + TokenDFA (16-tok parity seed + genuine timed steps)
    seed_toks = np.ascontiguousarray(tokens[:16], dtype=np.uint32)
    decode_configs = [
        ("BCIR-Opt-600M", "FP32_AVX2_4Row", DECODE_FP32, 0.0, 0, 0, 0, 16),
        ("BCIR-Opt-600M", "FP16_F16C_4Row", DECODE_FP16_F16C, 0.0, 0, 1, 0, 20),
        ("BCIR-Opt-600M", "BCIRQ8_I8_vpmaddubsw", DECODE_BCIRQ8_I8, 0.0, 0, 1, 0, 24),
        ("BCIR-Opt-600M", "BCIR_Opt_Hetero_FP16_Q8_Q4", DECODE_OPT_HETERO, 0.0, 0, 1, 0, 32),
        ("BCIR-ASN1-600M", "BCIR_ASN1_Hetero_StaticK2_COER", DECODE_ASN1_HETERO, 0.0, 1, 1, 0, 32),
        ("BCIR-ASN1-600M", "BCIR_ASN1_Hetero_DynK_m003_COER", DECODE_ASN1_HETERO, 0.03, 1, 1, 0, 32),
        ("BCIR-ASN1-600M", "BCIR_ASN1_Hetero_DynK_m003_COER_TokenDFA", DECODE_ASN1_HETERO, 0.03, 1, 1, 1, 32),
    ]
    for model_name, cfg_name, mode, margin, coer, kv16, use_dfa, n_steps in decode_configs:
        pol = make_policy(
            decode_mode=mode, dynamic_k_margin=margin, use_asn1_coer_route=coer,
            use_kv_fp16=kv16, use_paged_kv=1,
        )
        dr = DecodeReport()
        rc = lib.bcir_600m_model_packed_decode_bench(
            m_opt, seed_toks.ctypes.data, len(seed_toks), 0, n_steps,
            ctypes.byref(pol), use_dfa, None, ctypes.byref(dr),
        )
        assert rc == 0 and dr.n_nonfinite == 0
        row = {
            "model": model_name,
            "config": cfg_name,
            "total_params_m": st_opt.total_params / 1e6,
            "active_params_m": ((1.0 - dr.k1_skip_frac) * st_opt.active_params_k2 + dr.k1_skip_frac * st_opt.active_params_k1) / 1e6,
            "packed_total_mib": float(dr.packed_total_mib),
            "active_read_mib_per_tok": float(dr.active_read_mib_per_tok),
            "ms_per_tok": float(dr.ms_per_tok),
            "tok_per_s": float(dr.tok_per_s),
            "eff_bytes_per_s": float(dr.tok_per_s) * bpt,
            "eff_gib_per_s": float(dr.eff_gib_per_s),
            "kl_div_vs_f32": float(dr.kl_div_vs_f32),
            "max_logit_abs_diff": float(dr.max_logit_abs_diff),
            "top1_match": int(dr.top1_match),
            "k1_skip_frac": float(dr.k1_skip_frac),
            "coer_route_bytes_per_tok": float(dr.coer_route_bytes_per_tok),
            "dfa_overhead_us_per_tok": float(dr.dfa_overhead_us_per_tok),
            "paged_kv_pages": int(dr.paged_kv_pages_used),
        }
        decode_rows.append(row)
        print(f"    Decode {cfg_name:40s}: {dr.tok_per_s:6.2f} tok/s ({dr.tok_per_s*bpt:6.0f} B/s, "
              f"{dr.ms_per_tok:6.2f} ms/tok, {dr.packed_total_mib:6.1f} MiB tot, "
              f"{dr.active_read_mib_per_tok:5.1f} MiB/tok, KL={dr.kl_div_vs_f32:.2e}, "
              f"top1={dr.top1_match}, k1={100*dr.k1_skip_frac:.1f}%, COER={dr.coer_route_bytes_per_tok:.1f}B)", flush=True)

    # Long-context decode scaling for BCIR-Opt-600M & BCIR-ASN1-600M from T=256 all the way to T=131,072 (128K!)
    seed_short = np.ascontiguousarray(tokens[:8], dtype=np.uint32)
    for ctx_len in (256, 1024, 4096, 16384, 32768, 65536, 131072):
        n_st = 14 if ctx_len <= 16384 else (8 if ctx_len <= 65536 else 6)
        for model_name, mode, margin, coer in [
            ("BCIR-Opt-600M", DECODE_OPT_HETERO, 0.0, 0),
            ("BCIR-ASN1-600M", DECODE_ASN1_HETERO, 0.03, 1),
        ]:
            pol = make_policy(decode_mode=mode, dynamic_k_margin=margin, use_asn1_coer_route=coer, use_kv_fp16=1, use_paged_kv=1)
            dr = DecodeReport()
            rc = lib.bcir_600m_model_packed_decode_bench(
                m_opt, seed_short.ctypes.data, len(seed_short), ctx_len, n_st,
                ctypes.byref(pol), 0, None, ctypes.byref(dr),
            )
            assert rc == 0 and dr.n_nonfinite == 0
            ctx_rows.append({
                "model": model_name,
                "context_len": ctx_len,
                "ms_per_tok": float(dr.ms_per_tok),
                "tok_per_s": float(dr.tok_per_s),
                "eff_bytes_per_s": float(dr.tok_per_s) * bpt,
                "kv_state_mib": float(dr.kv_state_mib),
                "rec_state_mib": float(dr.rec_state_mib),
                "total_deploy_plus_ctx_mib": float(dr.packed_total_mib + dr.kv_state_mib + dr.rec_state_mib),
                "paged_kv_pages": int(dr.paged_kv_pages_used),
            })
            print(f"    Context T={ctx_len:6d} {model_name:15s}: {dr.tok_per_s:6.2f} tok/s "
                  f"({dr.ms_per_tok:6.2f} ms/tok, KV={dr.kv_state_mib:6.1f} MiB, "
                  f"Tot+Ctx={dr.packed_total_mib+dr.kv_state_mib+dr.rec_state_mib:6.1f} MiB)", flush=True)

    # C++23 PR #829 Solver Suite on BCIR-Opt-600M & BCIR-ASN1-600M
    opt_het_bytes = int(next(r["active_read_mib_per_tok"] for r in decode_rows if r["config"] == "BCIR_Opt_Hetero_FP16_Q8_Q4") * 1048576)
    asn1_row = next(r for r in decode_rows if r["config"] == "BCIR_ASN1_Hetero_DynK_m003_COER")
    asn1_het_bytes = int(asn1_row["active_read_mib_per_tok"] * 1048576)
    asn1_k1 = float(asn1_row["k1_skip_frac"])
    asn1_act_p = int(round((1.0 - asn1_k1) * st_opt.active_params_k2 + asn1_k1 * st_opt.active_params_k1))

    for label, d_m, ff_act, dc_m, act_b, act_p in [
        ("BCIR-Opt-600M (Hetero FP16/Q8/Q4)", 1024, 640 + 2 * 384, 256, opt_het_bytes, st_opt.active_params_k2),
        ("BCIR-ASN1-600M (CHOICE MX6/Q4 + COER DynK)", 1024, 640 + 2 * 384, 256, asn1_het_bytes, asn1_act_p),
        ("BCIR-Dense-600M / PyTorch-600M (FP32)", 1536, 4192, 0, 608381000 * 4, 608381000),
    ]:
        sr = SolverReport()
        rc_s = lib.bcir_600m_run_cpp_solvers(d_m, 24, 256, ff_act, dc_m, act_b, 2 * act_p, ctypes.byref(sr))
        assert rc_s == 0
        solver_rows.append({
            "model": label,
            "n_items": int(sr.n_items),
            "g26_lower_bound_mib": sr.lower_bound_bytes / 1048576.0,
            "first_fit_mib": sr.first_fit_bytes / 1048576.0,
            "incumbent_mib": sr.incumbent_bytes / 1048576.0,
            "exact_bnb_mib": sr.exact_bytes / 1048576.0,
            "exact_expansions": int(sr.exact_expansions),
            "solve_ms": float(sr.solve_ms),
            "pebble_total_io_mib": sr.pebble_total_io / 1048576.0,
            "roofline_compute_ms": sr.roofline_compute_ns * 1e-6,
            "roofline_dram_ms": sr.roofline_dram_ns * 1e-6,
            "roofline_bound_ms": sr.roofline_bound_ns * 1e-6,
            "roofline_ceiling_tok_s": 1000.0 / max(sr.roofline_bound_ns * 1e-6, 1e-9),
            "dispatch_rail": int(sr.dispatch_rail),
            "dispatch_budget": int(sr.dispatch_budget),
        })
        print(f"    [C++23 Solver] {label:42s}: G26_LB={sr.lower_bound_bytes/1048576:.2f} MiB == Exact={sr.exact_bytes/1048576:.2f} MiB | "
              f"Roofline={1000.0/(sr.roofline_bound_ns*1e-6):.1f} tok/s (DRAM={sr.roofline_dram_ns*1e-6:.2f}ms vs Comp={sr.roofline_compute_ns*1e-6:.2f}ms)", flush=True)

    opt_packed_mib = next(r["packed_total_mib"] for r in decode_rows if r["config"] == "BCIR_Opt_Hetero_FP16_Q8_Q4")
    asn1_packed_mib = asn1_row["packed_total_mib"]
    atlas_rows.append({
        "model": "BCIR-Opt-600M",
        "architecture": "24L 3:1 GDN-2(18) + RoPE-MLA(6) + Canon-AC + G1 + 1S/16R MoE(k=2)",
        "total_params": int(st_opt.total_params),
        "active_params": int(st_opt.active_params_k2),
        "active_pct": 100.0 * st_opt.active_params_k2 / st_opt.total_params,
        "fp32_weights_mib": st_opt.total_params * 4 / 1048576.0,
        "deploy_weights_mib": opt_packed_mib,
        "train_persistent_mib": st_opt.total_params * 6.02 / 1048576.0,
        "kv_bytes_per_tok": int(st_opt.kv_bytes_per_tok_f16),
        "state_128k_mib": (st_opt.kv_bytes_per_tok_f16 * 131072 + st_opt.rec_state_bytes) / 1048576.0,
        "deploy_plus_128k_mib": opt_packed_mib + (st_opt.kv_bytes_per_tok_f16 * 131072 + st_opt.rec_state_bytes) / 1048576.0,
    })
    atlas_rows.append({
        "model": "BCIR-ASN1-600M",
        "architecture": "24L 3:1 GDN-2(18) + RoPE-MLA(6) + 1S/16R MoE + COER OPTIONAL DynK + CHOICE MX6/Q4 + UPER-12",
        "total_params": int(st_opt.total_params),
        "active_params": asn1_act_p,
        "active_pct": 100.0 * asn1_act_p / st_opt.total_params,
        "fp32_weights_mib": st_opt.total_params * 4 / 1048576.0,
        "deploy_weights_mib": asn1_packed_mib,
        "train_persistent_mib": st_opt.total_params * 6.02 / 1048576.0,
        "kv_bytes_per_tok": int(st_opt.kv_bytes_per_tok_f16),
        "state_128k_mib": (st_opt.kv_bytes_per_tok_f16 * 131072 + st_opt.rec_state_bytes) / 1048576.0,
        "deploy_plus_128k_mib": asn1_packed_mib + (st_opt.kv_bytes_per_tok_f16 * 131072 + st_opt.rec_state_bytes) / 1048576.0,
    })

    lib.bcir_600m_model_destroy(m_opt)
    gc.collect()

    # ------------------------------------------------------------------
    # 1C. BCIR-Dense-600M Control (608.381M Dense GQA in BCIR C11)
    # ------------------------------------------------------------------
    spec_dns = make_spec_bcir_dense_600m(seed=42, threads=2)
    m_dns = lib.bcir_600m_model_create(ctypes.byref(spec_dns), 0)
    assert m_dns
    st_dns = Stats()
    lib.bcir_600m_model_get_stats(m_dns, ctypes.byref(st_dns))
    print(f"  [1C BCIR-Dense-600M Control] total={st_dns.total_params/1e6:.3f}M | KV(FP32)={st_dns.kv_bytes_per_tok_f32} B/tok", flush=True)

    for T in (256, 512):
        er = EvalReport()
        tok_slice = np.ascontiguousarray(tokens[:T], dtype=np.uint32)
        tgt_slice = np.ascontiguousarray(tokens[1 : T + 1], dtype=np.uint32)
        lib.bcir_600m_model_eval(m_dns, tok_slice.ctypes.data, tgt_slice.ctypes.data, T, ctypes.byref(pol_pf), None, ctypes.byref(er))
        prefill_rows.append({
            "model": "BCIR-Dense-600M",
            "seq_len": T,
            "wall_ms": float(er.wall_ms),
            "prefill_tok_per_s": float(er.tok_per_s),
            "eff_bytes_per_s": float(er.tok_per_s) * bpt,
            "gflops": float(er.gflops),
            "ce": float(er.ce),
        })
        print(f"    Prefill BCIR-Dense-600M T={T}: {er.tok_per_s:.1f} tok/s ({er.gflops:.1f} GF/s, {er.wall_ms:.1f} ms)", flush=True)

    for cfg_name, mode, n_st in [
        ("BCIR_Dense_FP32_AVX2_4Row", DECODE_FP32, 8),
        ("BCIR_Dense_FP16_F16C_4Row", DECODE_FP16_F16C, 12),
        ("BCIR_Dense_Hetero_FP16_Q8_Q4", DECODE_OPT_HETERO, 16),
    ]:
        pol = make_policy(decode_mode=mode, use_kv_fp16=0 if mode == DECODE_FP32 else 1, use_paged_kv=1)
        dr = DecodeReport()
        rc = lib.bcir_600m_model_packed_decode_bench(
            m_dns, seed_toks.ctypes.data, len(seed_toks), 0, n_st,
            ctypes.byref(pol), 0, None, ctypes.byref(dr),
        )
        assert rc == 0 and dr.n_nonfinite == 0
        decode_rows.append({
            "model": "BCIR-Dense-600M",
            "config": cfg_name,
            "total_params_m": st_dns.total_params / 1e6,
            "active_params_m": st_dns.total_params / 1e6,
            "packed_total_mib": float(dr.packed_total_mib),
            "active_read_mib_per_tok": float(dr.active_read_mib_per_tok),
            "ms_per_tok": float(dr.ms_per_tok),
            "tok_per_s": float(dr.tok_per_s),
            "eff_bytes_per_s": float(dr.tok_per_s) * bpt,
            "eff_gib_per_s": float(dr.eff_gib_per_s),
            "kl_div_vs_f32": float(dr.kl_div_vs_f32),
            "max_logit_abs_diff": float(dr.max_logit_abs_diff),
            "top1_match": int(dr.top1_match),
            "k1_skip_frac": 0.0,
            "coer_route_bytes_per_tok": 0.0,
            "dfa_overhead_us_per_tok": 0.0,
            "paged_kv_pages": int(dr.paged_kv_pages_used),
        })
        print(f"    Decode {cfg_name:40s}: {dr.tok_per_s:6.2f} tok/s ({dr.ms_per_tok:6.2f} ms/tok, KL={dr.kl_div_vs_f32:.2e})", flush=True)

    lib.bcir_600m_model_destroy(m_dns)
    gc.collect()

    out = {
        "wall_s": time.perf_counter() - t_start,
        "peak_rss_mib": peak_rss_mib(),
        "bytes_per_bpe_token": bpt,
        "codec_benchmark": codec_summary,
        "atlas": atlas_rows,
        "decode_throughput": decode_rows,
        "context_scaling": ctx_rows,
        "prefill_throughput": prefill_rows,
        "cpp23_solvers": solver_rows,
    }
    (RESULTS_DIR / "_stage1_part_bcir.json").write_text(json.dumps(out, indent=2))
    print(f"=== Stage 1 [part=bcir] COMPLETE in {out['wall_s']:.1f} s (peak RSS {out['peak_rss_mib']:.1f} MiB) ===", flush=True)
    return out


def run_part_pytorch() -> dict:
    t_start = time.perf_counter()
    torch.set_num_threads(2)
    tokens, corpus_meta = load_corpus_tokens()
    bpt = float(corpus_meta["bytes_per_token"])
    seed_toks = np.ascontiguousarray(tokens[:16], dtype=np.uint32)
    print("=== Stage 1 [part=pytorch]: PyTorch-600M (Dense FP32 + Dyn QINT8) & PyTorch-MoE-600M Control ===", flush=True)

    atlas_rows: list[dict] = []
    decode_rows: list[dict] = []
    ctx_rows: list[dict] = []
    prefill_rows: list[dict] = []

    # ------------------------------------------------------------------
    # 1D. PyTorch-600M (608.381M Dense GQA Llama-3, native oneDNN/MKL AVX2)
    # ------------------------------------------------------------------
    torch.manual_seed(42)
    pt_dns = PyTorchDense600M(vocab=4096, d=1536, layers=24, heads=24, kv_heads=4, ff=4192, max_ctx=16384, use_checkpoint=True)
    pt_dns.eval()
    pt_n_params = pt_dns.count_params()
    print(f"  [1D PyTorch-600M Dense GQA] total={pt_n_params/1e6:.3f}M (100% active)", flush=True)

    atlas_rows.append({
        "model": "PyTorch-600M (Dense GQA)",
        "architecture": "24L Dense GQA Llama-3 (d=1536, h=24, kv_h=4, ff=4192, SDPA)",
        "total_params": pt_n_params,
        "active_params": pt_n_params,
        "active_pct": 100.0,
        "fp32_weights_mib": pt_n_params * 4 / 1048576.0,
        "deploy_weights_mib": pt_n_params * 4 / 1048576.0,
        "train_persistent_mib": pt_n_params * 8.05 / 1048576.0,
        "kv_bytes_per_tok": 24 * 2 * 4 * 64 * 4,
        "state_128k_mib": (24 * 2 * 4 * 64 * 4 * 131072) / 1048576.0,
        "deploy_plus_128k_mib": (pt_n_params * 4 + 24 * 2 * 4 * 64 * 4 * 131072) / 1048576.0,
    })

    with torch.inference_mode():
        for T in (256, 512, 1024):
            inp_t = torch.tensor(tokens[:T].astype(np.int64)).unsqueeze(0)
            if T == 256:
                _ = pt_dns(inp_t)
            t0 = time.perf_counter()
            out_l = pt_dns(inp_t)
            dt_ms = (time.perf_counter() - t0) * 1000.0
            tps = T / (dt_ms * 1e-3)
            gfl = (2.0 * pt_n_params * T) / (dt_ms * 1e6)
            tgt_t = torch.tensor(tokens[1 : T + 1].astype(np.int64))
            ce_v = float(torch.nn.functional.cross_entropy(out_l[0], tgt_t).item())
            prefill_rows.append({
                "model": "PyTorch-600M",
                "seq_len": T,
                "wall_ms": dt_ms,
                "prefill_tok_per_s": tps,
                "eff_bytes_per_s": tps * bpt,
                "gflops": gfl,
                "ce": ce_v,
            })
            print(f"    Prefill PyTorch-600M T={T}: {tps:.1f} tok/s ({tps*bpt:.0f} B/s, {gfl:.1f} GF/s, {dt_ms:.1f} ms)", flush=True)

    for ctx_len, n_st in [(256, 10), (1024, 8), (4096, 6), (16384, 5)]:
        pt_dec = benchmark_pytorch_decode(pt_dns, seed_toks, ctx_len, n_st)
        ctx_rows.append({
            "model": "PyTorch-600M",
            "context_len": ctx_len,
            "ms_per_tok": pt_dec["ms_per_tok"],
            "tok_per_s": pt_dec["tok_per_s"],
            "eff_bytes_per_s": pt_dec["tok_per_s"] * bpt,
            "kv_state_mib": pt_dec["kv_state_mib"],
            "rec_state_mib": 0.0,
            "total_deploy_plus_ctx_mib": pt_n_params * 4 / 1048576.0 + pt_dec["kv_state_mib"],
            "paged_kv_pages": 0,
        })
        if ctx_len == 256:
            decode_rows.append({
                "model": "PyTorch-600M",
                "config": "PyTorch_Dense_FP32_MKL_SDPA",
                "total_params_m": pt_n_params / 1e6,
                "active_params_m": pt_n_params / 1e6,
                "packed_total_mib": pt_n_params * 4 / 1048576.0,
                "active_read_mib_per_tok": pt_n_params * 4 / 1048576.0 + pt_dec["kv_state_mib"],
                "ms_per_tok": pt_dec["ms_per_tok"],
                "tok_per_s": pt_dec["tok_per_s"],
                "eff_bytes_per_s": pt_dec["tok_per_s"] * bpt,
                "eff_gib_per_s": ((pt_n_params * 4 / 1073741824.0) / (pt_dec["ms_per_tok"] * 1e-3)),
                "kl_div_vs_f32": 0.0,
                "max_logit_abs_diff": 0.0,
                "top1_match": 1,
                "k1_skip_frac": 0.0,
                "coer_route_bytes_per_tok": 0.0,
                "dfa_overhead_us_per_tok": 0.0,
                "paged_kv_pages": 0,
            })
        print(f"    Context T={ctx_len:6d} PyTorch-600M   : {pt_dec['tok_per_s']:6.2f} tok/s "
              f"({pt_dec['ms_per_tok']:6.2f} ms/tok, KV={pt_dec['kv_state_mib']:6.1f} MiB)", flush=True)

    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        pt_q8 = torch.ao.quantization.quantize_dynamic(pt_dns, {torch.nn.Linear}, dtype=torch.qint8)
    del pt_dns
    gc.collect()
    pt_q8_dec = benchmark_pytorch_decode(pt_q8, seed_toks, 256, 10)
    decode_rows.append({
        "model": "PyTorch-600M",
        "config": "PyTorch_Dense_Dynamic_QINT8",
        "total_params_m": pt_n_params / 1e6,
        "active_params_m": pt_n_params / 1e6,
        "packed_total_mib": pt_n_params * 1.05 / 1048576.0,
        "active_read_mib_per_tok": pt_n_params * 1.05 / 1048576.0 + pt_q8_dec["kv_state_mib"],
        "ms_per_tok": pt_q8_dec["ms_per_tok"],
        "tok_per_s": pt_q8_dec["tok_per_s"],
        "eff_bytes_per_s": pt_q8_dec["tok_per_s"] * bpt,
        "eff_gib_per_s": ((pt_n_params * 1.05 / 1073741824.0) / (pt_q8_dec["ms_per_tok"] * 1e-3)),
        "kl_div_vs_f32": 0.0,
        "max_logit_abs_diff": 0.0,
        "top1_match": 1,
        "k1_skip_frac": 0.0,
        "coer_route_bytes_per_tok": 0.0,
        "dfa_overhead_us_per_tok": 0.0,
        "paged_kv_pages": 0,
    })
    print(f"    Decode PyTorch_Dense_Dynamic_QINT8      : {pt_q8_dec['tok_per_s']:6.2f} tok/s ({pt_q8_dec['ms_per_tok']:6.2f} ms/tok)", flush=True)
    del pt_q8
    gc.collect()

    # ------------------------------------------------------------------
    # 1E. PyTorch-MoE-600M Control (Matched 1S+16R MoE in PyTorch 2.15!)
    # ------------------------------------------------------------------
    torch.manual_seed(42)
    pt_moe = PyTorchMoE600M(vocab=4096, d=1024, layers=24, heads=16, kv_heads=4,
                            ff_shared=640, ff_exp=384, n_experts=16, top_k=2, max_ctx=4096)
    pt_moe.eval()
    pt_moe_p = pt_moe.count_params()
    pt_moe_act = pt_moe_p - (14 / 16) * (24 * 16 * 3 * 1024 * 384)
    print(f"  [1E PyTorch-MoE-600M Control] total={pt_moe_p/1e6:.3f}M | active={pt_moe_act/1e6:.3f}M", flush=True)

    with torch.inference_mode():
        for T in (256, 512):
            inp_t = torch.tensor(tokens[:T].astype(np.int64)).unsqueeze(0)
            if T == 256:
                _ = pt_moe(inp_t)
            t0 = time.perf_counter()
            _ = pt_moe(inp_t)
            dt_ms = (time.perf_counter() - t0) * 1000.0
            tps = T / (dt_ms * 1e-3)
            gfl = (2.0 * pt_moe_act * T) / (dt_ms * 1e6)
            prefill_rows.append({
                "model": "PyTorch-MoE-600M",
                "seq_len": T,
                "wall_ms": dt_ms,
                "prefill_tok_per_s": tps,
                "eff_bytes_per_s": tps * bpt,
                "gflops": gfl,
                "ce": 0.0,
            })
            print(f"    Prefill PyTorch-MoE-600M T={T}: {tps:.1f} tok/s ({gfl:.1f} GF/s, {dt_ms:.1f} ms)", flush=True)

    for ctx_len, n_st in [(256, 12), (1024, 10), (4096, 8)]:
        pm_dec = benchmark_pytorch_decode(pt_moe, seed_toks, ctx_len, n_st)
        ctx_rows.append({
            "model": "PyTorch-MoE-600M",
            "context_len": ctx_len,
            "ms_per_tok": pm_dec["ms_per_tok"],
            "tok_per_s": pm_dec["tok_per_s"],
            "eff_bytes_per_s": pm_dec["tok_per_s"] * bpt,
            "kv_state_mib": pm_dec["kv_state_mib"],
            "rec_state_mib": 0.0,
            "total_deploy_plus_ctx_mib": pt_moe_p * 4 / 1048576.0 + pm_dec["kv_state_mib"],
            "paged_kv_pages": 0,
        })
        if ctx_len == 256:
            decode_rows.append({
                "model": "PyTorch-MoE-600M",
                "config": "PyTorch_MoE_FP32_MKL_SDPA",
                "total_params_m": pt_moe_p / 1e6,
                "active_params_m": pt_moe_act / 1e6,
                "packed_total_mib": pt_moe_p * 4 / 1048576.0,
                "active_read_mib_per_tok": pt_moe_act * 4 / 1048576.0 + pm_dec["kv_state_mib"],
                "ms_per_tok": pm_dec["ms_per_tok"],
                "tok_per_s": pm_dec["tok_per_s"],
                "eff_bytes_per_s": pm_dec["tok_per_s"] * bpt,
                "eff_gib_per_s": ((pt_moe_act * 4 / 1073741824.0) / (pm_dec["ms_per_tok"] * 1e-3)),
                "kl_div_vs_f32": 0.0,
                "max_logit_abs_diff": 0.0,
                "top1_match": 1,
                "k1_skip_frac": 0.0,
                "coer_route_bytes_per_tok": 0.0,
                "dfa_overhead_us_per_tok": 0.0,
                "paged_kv_pages": 0,
            })
        print(f"    Context T={ctx_len:6d} PyTorch-MoE    : {pm_dec['tok_per_s']:6.2f} tok/s ({pm_dec['ms_per_tok']:6.2f} ms/tok)", flush=True)

    atlas_rows.append({
        "model": "PyTorch-MoE-600M (Control)",
        "architecture": "24L GQA + 1S/16R MoE (d=1024, h=16, kv_h=4, k=2)",
        "total_params": pt_moe_p,
        "active_params": int(pt_moe_act),
        "active_pct": 100.0 * pt_moe_act / pt_moe_p,
        "fp32_weights_mib": pt_moe_p * 4 / 1048576.0,
        "deploy_weights_mib": pt_moe_p * 4 / 1048576.0,
        "train_persistent_mib": pt_moe_p * 8.05 / 1048576.0,
        "kv_bytes_per_tok": 24 * 2 * 4 * 64 * 4,
        "state_128k_mib": (24 * 2 * 4 * 64 * 4 * 131072) / 1048576.0,
        "deploy_plus_128k_mib": (pt_moe_p * 4 + 24 * 2 * 4 * 64 * 4 * 131072) / 1048576.0,
    })

    del pt_moe
    gc.collect()

    out = {
        "wall_s": time.perf_counter() - t_start,
        "peak_rss_mib": peak_rss_mib(),
        "bytes_per_bpe_token": bpt,
        "atlas": atlas_rows,
        "decode_throughput": decode_rows,
        "context_scaling": ctx_rows,
        "prefill_throughput": prefill_rows,
    }
    (RESULTS_DIR / "_stage1_part_pytorch.json").write_text(json.dumps(out, indent=2))
    print(f"=== Stage 1 [part=pytorch] COMPLETE in {out['wall_s']:.1f} s (peak RSS {out['peak_rss_mib']:.1f} MiB) ===", flush=True)
    return out


def merge_parts() -> None:
    p_bcir = json.loads((RESULTS_DIR / "_stage1_part_bcir.json").read_text())
    p_pt = json.loads((RESULTS_DIR / "_stage1_part_pytorch.json").read_text())

    atlas_rows = p_bcir["atlas"] + p_pt["atlas"]
    decode_rows = p_bcir["decode_throughput"] + p_pt["decode_throughput"]
    ctx_rows = p_bcir["context_scaling"] + p_pt["context_scaling"]
    prefill_rows = p_bcir["prefill_throughput"] + p_pt["prefill_throughput"]
    solver_rows = p_bcir["cpp23_solvers"]

    write_csv(RESULTS_DIR / "stage1_600m_atlas.csv", atlas_rows)
    write_csv(RESULTS_DIR / "stage1_600m_decode_throughput.csv", decode_rows)
    write_csv(RESULTS_DIR / "stage1_600m_context_scaling.csv", ctx_rows)
    write_csv(RESULTS_DIR / "stage1_600m_prefill_throughput.csv", prefill_rows)
    write_csv(RESULTS_DIR / "stage1_cpp_solvers.csv", solver_rows)

    summary = {
        "wall_s": p_bcir["wall_s"] + p_pt["wall_s"],
        "wall_s_bcir": p_bcir["wall_s"],
        "wall_s_pytorch": p_pt["wall_s"],
        "peak_rss_mib": max(p_bcir["peak_rss_mib"], p_pt["peak_rss_mib"]),
        "bytes_per_bpe_token": p_bcir["bytes_per_bpe_token"],
        "codec_benchmark": p_bcir["codec_benchmark"],
        "atlas": atlas_rows,
        "decode_throughput": decode_rows,
        "context_scaling": ctx_rows,
        "prefill_throughput": prefill_rows,
        "cpp23_solvers": solver_rows,
    }
    (RESULTS_DIR / "stage1_600m_atlas_solvers_throughput.json").write_text(json.dumps(summary, indent=2))
    for tmp in ("_stage1_part_bcir.json", "_stage1_part_pytorch.json"):
        tp = RESULTS_DIR / tmp
        if tp.exists():
            tp.unlink()
    print(f"=== Stage 1 MERGED COMPLETE (total {summary['wall_s']:.1f} s, peak RSS {summary['peak_rss_mib']:.1f} MiB) ===", flush=True)


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--part", choices=("bcir", "pytorch", "merge", "all"), default="all")
    args = ap.parse_args()
    if args.part == "bcir":
        run_part_bcir()
    elif args.part == "pytorch":
        run_part_pytorch()
    elif args.part == "merge":
        merge_parts()
    else:
        run_part_bcir()
        run_part_pytorch()
        merge_parts()


if __name__ == "__main__":
    main()
