#!/usr/bin/env python3
"""Stage 1: Canonical 400M (BCIR-Arch7d-400M 405.355M vs GQA_Full-400M 405.862M)
Memory, Precision-Hierarchy Atlas, and True Packed-Storage Bare-Metal Decode Benchmark."""
from __future__ import annotations

import time
from typing import Any, Dict, List

import numpy as np

from common_fp400m import (
    FMT_BCIRQ8,
    FMT_BF16_RNE,
    FMT_FP16_RNE,
    FMT_FP32,
    FMT_FP8_E4M3_RNE,
    FMT_MXFP4_E2M1_RNE,
    FMT_MXFP8_E4M3,
    FMT_MXINT8,
    FMT_NAMES,
    RESULTS_DIR,
    FpModel,
    host_provenance,
    load_wikitext_bytes,
    make_arch7d_400m_spec,
    make_gqa_400m_spec,
    peak_rss_mib,
    write_csv,
    write_json,
)


def main() -> None:
    t0 = time.perf_counter()
    test_s = load_wikitext_bytes("test")
    seed_toks = test_s[:32].copy()

    print("=== STAGE 1: CANONICAL 400M SIZING ATLAS & TRUE PACKED DECODE FRONTIER ===")
    arch_rows: List[Dict[str, Any]] = []
    decode_rows: List[Dict[str, Any]] = []

    configs = [
        ("BCIR_Arch7d_400M_NoPE", make_arch7d_400m_spec(threads=2, seed=42, mla_dr=0)),
        ("BCIR_Arch7d_400M_RoPE", make_arch7d_400m_spec(threads=2, seed=42, mla_dr=32)),
        ("GQA_Full_400M", make_gqa_400m_spec(threads=2, seed=42)),
    ]

    for cname, sp in configs:
        with FpModel(sp, alloc_train_state=0) as m:
            np_tot = m.n_params
            fp32_mib = (np_tot * 4) / (1024.0 ** 2)
            adamw_mib = (np_tot * 16) / (1024.0 ** 2)
            q8_bf16_mib = (np_tot * 8.05) / (1024.0 ** 2)
            q8_muon_mib = (np_tot * 7.04) / (1024.0 ** 2)
            ada_bf16_mib = (np_tot * 6.016) / (1024.0 ** 2)
            # Exact physical 2-bitmap Dual-SVID + FP16 scales + IWI5 gamma on MLP + BCIRQ8 v1 (8.50 bpw) on non-MLP
            non_mlp = np_tot - m.mlp_params
            d_i, ff_i, L_i = int(sp.d), int(sp.ff), int(sp.layers)
            mlp_mat_bytes = 2 * ((ff_i * d_i + 7) // 8) + (2 * (ff_i + d_i) + 2) * 2
            comp1_mlp_bytes = L_i * 3 * mlp_mat_bytes
            comp1_other_bytes = non_mlp + 2 * ((non_mlp + 31) // 32)
            comp1_bytes = comp1_mlp_bytes + comp1_other_bytes
            comp1_mib = comp1_bytes / (1024.0 ** 2)
            s64k_mib = (m.rec_state_bytes + m.kv_bytes_per_tok * 65536) / (1024.0 ** 2)
            s128k_mib = (m.rec_state_bytes + m.kv_bytes_per_tok * 131072) / (1024.0 ** 2)

            row = {
                "model": cname,
                "n_params": np_tot,
                "n_params_m": round(np_tot / 1e6, 3),
                "mlp_params_m": round(m.mlp_params / 1e6, 3),
                "mlp_frac_pct": round(100.0 * m.mlp_params / np_tot, 1),
                "gdn_params_m": round(m.gdn_params / 1e6, 3),
                "mla_params_m": round(m.mla_params / 1e6, 3),
                "embed_params_m": round(m.embed_params / 1e6, 3),
                "fp32_weights_mib": round(fp32_mib, 1),
                "fp32_adamw_mib": round(adamw_mib, 1),
                "q8_bf16_train_mib": round(q8_bf16_mib, 1),
                "q8_muon_train_mib": round(q8_muon_mib, 1),
                "adafactor_bf16_train_mib": round(ada_bf16_mib, 1),
                "comp1_deploy_mib": round(comp1_mib, 1),
                "comp1_ratio_vs_fp32": round(fp32_mib / comp1_mib, 2),
                "kv_bytes_per_tok": m.kv_bytes_per_tok,
                "rec_state_mib": round(m.rec_state_bytes / (1024.0 ** 2), 2),
                "state_64k_mib": round(s64k_mib, 1),
                "state_128k_mib": round(s128k_mib, 1),
                "comp1_plus_128k_mib": round(comp1_mib + s128k_mib, 1),
            }
            arch_rows.append(row)
            print(
                f"  {cname:22s}: {row['n_params_m']:7.3f}M (MLP {row['mlp_frac_pct']}%) | "
                f"FP32={row['fp32_weights_mib']:.0f}MiB AdamW={row['fp32_adamw_mib']:.0f}MiB "
                f"AdaBF16={row['adafactor_bf16_train_mib']:.0f}MiB COMP1={row['comp1_deploy_mib']:.0f}MiB ({row['comp1_ratio_vs_fp32']}x) | "
                f"KV={row['kv_bytes_per_tok']}B/t 128K={row['state_128k_mib']:.1f}MiB (COMP1+128K={row['comp1_plus_128k_mib']:.1f}MiB)"
            )

            # True packed-storage bare-metal decode benchmark at 400M!
            if cname == "BCIR_Arch7d_400M_NoPE":
                fmts = [
                    FMT_FP32,
                    FMT_BF16_RNE,
                    FMT_FP16_RNE,
                    FMT_FP8_E4M3_RNE,
                    FMT_MXFP8_E4M3,
                    FMT_MXINT8,
                    FMT_BCIRQ8,
                    FMT_MXFP4_E2M1_RNE,
                ]
                n_dec = 4
            elif cname == "GQA_Full_400M":
                fmts = [FMT_FP32, FMT_BF16_RNE, FMT_FP16_RNE, FMT_BCIRQ8, FMT_MXFP4_E2M1_RNE]
                n_dec = 4
            else:
                continue

            fp32_ms = None
            for fmt in fmts:
                rep = m.packed_decode_bench(seed_toks, n_decode_steps=n_dec, fmt=fmt)
                assert rep["kv_cache_bytes_per_tok"] == m.kv_bytes_per_tok, (
                    f"{cname} KV cache mismatch: actual={rep['kv_cache_bytes_per_tok']} vs atlas={m.kv_bytes_per_tok}"
                )
                assert rep["rec_state_bytes"] == m.rec_state_bytes, (
                    f"{cname} rec state mismatch: actual={rep['rec_state_bytes']} vs atlas={m.rec_state_bytes}"
                )
                if fmt == FMT_FP32:
                    fp32_ms = rep["ms_per_tok"]
                spd = (fp32_ms / rep["ms_per_tok"]) if (fp32_ms and rep["ms_per_tok"] > 0) else 1.0
                drow = {
                    "model": cname,
                    "n_params_m": row["n_params_m"],
                    "format": FMT_NAMES[fmt],
                    "bpw": rep["bpw"],
                    "packed_mib": round(rep["packed_mib"], 1),
                    "kv_cache_bytes_per_tok": int(rep["kv_cache_bytes_per_tok"]),
                    "rec_state_mib": round(rep["rec_state_bytes"] / (1024.0 ** 2), 2),
                    "ms_per_tok": round(rep["ms_per_tok"], 2),
                    "tok_per_s": round(rep["tok_per_s"], 2),
                    "speedup_vs_fp32": round(spd, 2),
                    "eff_gib_per_s": round(rep["eff_gib_per_s"], 2),
                    "max_logit_abs_diff": round(rep["max_logit_abs_diff"], 6),
                    "rel_logit_l2_diff": round(rep["rel_logit_l2_diff"], 6),
                    "kl_div_vs_f32": round(rep["kl_div_vs_f32"], 8),
                    "top1_match": int(rep["top1_match"]),
                }
                decode_rows.append(drow)
                print(
                    f"    packed {drow['format']:12s} ({drow['bpw']:4.2f} bpw, {drow['packed_mib']:6.1f} MiB): "
                    f"{drow['ms_per_tok']:6.2f} ms/tok ({drow['tok_per_s']:5.2f} tok/s, {drow['speedup_vs_fp32']:4.2f}x, {drow['eff_gib_per_s']:4.2f} GiB/s) | "
                    f"logit_L2={drow['rel_logit_l2_diff']:.5f} KL={drow['kl_div_vs_f32']:.2e} top1={drow['top1_match']}"
                )

    write_csv(RESULTS_DIR / "stage1_400m_sizing_atlas.csv", arch_rows, list(arch_rows[0].keys()))
    write_csv(RESULTS_DIR / "stage1_400m_packed_decode.csv", decode_rows, list(decode_rows[0].keys()))
    write_json(
        RESULTS_DIR / "stage1_400m_atlas_and_decode.json",
        {
            "stage": "stage1_400m_atlas_and_decode",
            "provenance": host_provenance(),
            "sizing_atlas": arch_rows,
            "packed_decode_400m": decode_rows,
            "peak_rss_mib": round(peak_rss_mib(), 2),
            "wall_s": round(time.perf_counter() - t0, 2),
        },
    )
    print(f"Stage 1 COMPLETE in {time.perf_counter() - t0:.1f}s (peak_rss={peak_rss_mib():.1f} MiB)")


if __name__ == "__main__":
    main()
