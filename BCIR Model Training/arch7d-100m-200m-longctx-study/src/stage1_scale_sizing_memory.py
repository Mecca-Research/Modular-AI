#!/usr/bin/env python3
"""Stage 1: Canonical 100M & 200M BCIR-Arch7d Architecture Sizing, Optimizer Memory
Frontier, Online-Softmax Training Arena Scaling (T=256..4096), Streaming State
Scaling (T=4K..256K), and Bare-Metal Muon vs Q8-AdamW Amortization Crossover."""
from __future__ import annotations

import json
import time
from typing import Any, Dict

import numpy as np

from common_longctx import (
    OPT_ADAFACTOR_BF16_GRAD,
    OPT_ADAFACTOR_M2,
    OPT_FP32,
    OPT_NAMES,
    OPT_Q8_BF16_GRAD,
    OPT_Q8_MUON_BF16_GRAD,
    RESULTS_DIR,
    Abi6Model,
    comp1_footprint_stats,
    default_policy,
    host_provenance,
    make_arch2_hybrid_spec,
    make_arch7d_100m_spec,
    make_arch7d_10m_spec,
    make_arch7d_200m_spec,
    make_arch7d_spec,
    make_gqa_spec,
    make_pure_gdn2_spec,
    peak_rss_mib,
    write_csv,
    write_json,
)


def mib(b: int) -> float:
    return float(b) / (1024.0 ** 2)


def build_candidates() -> list[tuple[str, str, callable]]:
    return [
        # 10M reference tier
        ("10M", "BCIR_Arch7d_10M_Ref", lambda B=1, T=256, osmx=1, si=1: make_arch7d_10m_spec(batch=B, seq=T, skip_init=si)),
        ("10M", "GQA_Full_10M_Ref", lambda B=1, T=256, osmx=1, si=1: make_gqa_spec(512, 4, 8, 2, 1152, batch=B, seq=T, skip_init=si, online_softmax=osmx)),
        # 100M tier
        ("100M", "BCIR_Arch7d_100M_Canonical", lambda B=1, T=256, osmx=1, si=1: make_arch7d_100m_spec(batch=B, seq=T, skip_init=si, online_softmax=osmx)),
        ("100M", "Arch7d_100M_B_d896_L16", lambda B=1, T=256, osmx=1, si=1: make_arch7d_spec(896, 16, 14, 2, 1280, 256, 64, batch=B, seq=T, skip_init=si, online_softmax=osmx)),
        ("100M", "Arch7d_100M_C_d1024_dc192", lambda B=1, T=256, osmx=1, si=1: make_arch7d_spec(1024, 12, 16, 4, 1472, 192, 64, batch=B, seq=T, skip_init=si, online_softmax=osmx)),
        ("100M", "Arch7a_PureGDN2_100M", lambda B=1, T=256, osmx=1, si=1: make_pure_gdn2_spec(1024, 12, 16, 4, 1344, 64, batch=B, seq=T, skip_init=si)),
        ("100M", "Arch2_Hybrid_100M", lambda B=1, T=256, osmx=1, si=1: make_arch2_hybrid_spec(1024, 12, 16, 4, 1536, batch=B, seq=T, skip_init=si, online_softmax=osmx)),
        ("100M", "GQA_Full_100M", lambda B=1, T=256, osmx=1, si=1: make_gqa_spec(1024, 12, 16, 4, 1920, batch=B, seq=T, skip_init=si, online_softmax=osmx)),
        # 200M tier
        ("200M", "BCIR_Arch7d_200M_Canonical", lambda B=1, T=256, osmx=1, si=1: make_arch7d_200m_spec(batch=B, seq=T, skip_init=si, online_softmax=osmx)),
        ("200M", "Arch7d_200M_B_d1152_L20", lambda B=1, T=256, osmx=1, si=1: make_arch7d_spec(1152, 20, 18, 2, 1536, 256, 64, batch=B, seq=T, skip_init=si, online_softmax=osmx)),
        ("200M", "Arch7d_200M_C_d1536_L12", lambda B=1, T=256, osmx=1, si=1: make_arch7d_spec(1536, 12, 24, 4, 1792, 256, 64, batch=B, seq=T, skip_init=si, online_softmax=osmx)),
        ("200M", "Arch7a_PureGDN2_200M", lambda B=1, T=256, osmx=1, si=1: make_pure_gdn2_spec(1280, 16, 20, 4, 1664, 64, batch=B, seq=T, skip_init=si)),
        ("200M", "Arch2_Hybrid_200M", lambda B=1, T=256, osmx=1, si=1: make_arch2_hybrid_spec(1280, 16, 20, 4, 1920, batch=B, seq=T, skip_init=si, online_softmax=osmx)),
        ("200M", "GQA_Full_200M", lambda B=1, T=256, osmx=1, si=1: make_gqa_spec(1280, 16, 20, 4, 2432, batch=B, seq=T, skip_init=si, online_softmax=osmx)),
    ]


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--part", choices=("1", "2", "all"), default="all")
    args = ap.parse_args()

    t0 = time.perf_counter()
    json_path = RESULTS_DIR / "stage1_scale_sizing_memory.json"
    state_doc: Dict[str, Any] = (
        json.loads(json_path.read_text(encoding="utf-8")) if json_path.exists() else {}
    )

    if args.part in ("1", "all"):
        cands = build_candidates()
        sizing_rows = []
        print("=== 1. ARCHITECTURE SIZING & STREAMING STATE FRONTIER (10M / 100M / 200M) ===")
        for tier, name, fn in cands:
            sp_base = fn(B=1, T=256, osmx=1, si=1)
            pers = {}
            for ok in (OPT_FP32, OPT_ADAFACTOR_M2, OPT_Q8_BF16_GRAD, OPT_Q8_MUON_BF16_GRAD):
                sp_q = fn(B=1, T=16, osmx=1, si=1)
                with Abi6Model(sp_q, default_policy(ok)) as m:
                    ms = m.mem_stats()
                    pers[OPT_NAMES[ok]] = mib(ms["persistent_bytes"])
                    if ok == OPT_Q8_MUON_BF16_GRAD:
                        n = ms["n_params"]
                        attn_p = ms["attn_params"]
                        mlp_p = ms["mlp_params"]
                        kv_bt = ms["infer_kv_bytes_per_tok"]
                        rec_b = ms["infer_rec_state_bytes"]
                        c1 = comp1_footprint_stats(m, rank=16, scale_bits=16)
                        before_p = ms["persistent_bytes"]
                        m.configure_kahan(embed=True, norm=True)
                        kahan_kib = (m.mem_stats()["persistent_bytes"] - before_p) / 1024.0
            with Abi6Model(sp_base, default_policy(OPT_Q8_MUON_BF16_GRAD)) as m:
                ms256 = m.mem_stats()
                arena_t256_mib = mib(ms256["total_bytes"])
                act_t256_mib = mib(ms256["activation_bytes"] + ms256["mixer_prob_bytes"] + ms256["scratch_bytes"])

            rec_mib = mib(rec_b)
            state_at = {
                f"state_{k}k_mib": round(rec_mib + (kv_bt * k * 1024) / (1024.0 ** 2), 3)
                for k in (4, 16, 32, 64, 128, 256)
            }
            row = {
                "tier": tier,
                "name": name,
                "width": sp_base.width,
                "layers": sp_base.layers,
                "heads": sp_base.heads,
                "ff": sp_base.ff,
                "mla_dc": sp_base.mla_dc,
                "n_params": n,
                "params_m": round(n / 1e6, 3),
                "attn_pct": round(100.0 * attn_p / n, 2),
                "mlp_pct": round(100.0 * mlp_p / n, 2),
                "p4_mlp_pass": c1["p4_all_mlp_pass"],
                "p4_mlp_count": f"{c1['mlp_p4_eligible']}/{c1['mlp_total']}",
                "fp32_wts_mib": round(c1["fp32_mib"], 2),
                "bcirq8_wts_mib": round(c1["bcirq8_mib"], 2),
                "comp1_wts_mib": round(c1["comp1_mib"], 2),
                "comp1_ratio_vs_fp32": round(c1["comp1_ratio_vs_fp32"], 2),
                "pers_fp32_adamw_mib": round(pers["Opt_FP32_AdamW"], 2),
                "pers_adafactor_mib": round(pers["Opt_Adafactor"], 2),
                "pers_q8_bf16grad_mib": round(pers["Opt_Q8_BF16Grad"], 2),
                "pers_q8_muon_mib": round(pers["Opt_Q8_Muon_BF16Grad"], 2),
                "q8_muon_b_per_param": round((pers["Opt_Q8_Muon_BF16Grad"] * 1024**2) / n, 3),
                "kahan_embed_norm_kib": round(kahan_kib, 2),
                "arena_b1_t256_mib": round(arena_t256_mib, 2),
                "act_only_b1_t256_mib": round(act_t256_mib, 2),
                "infer_kv_bytes_per_tok": kv_bt,
                "infer_rec_state_mib": round(rec_mib, 3),
                **state_at,
                "comp1_plus_64k_mib": round(c1["comp1_mib"] + state_at["state_64k_mib"], 2),
                "comp1_plus_128k_mib": round(c1["comp1_mib"] + state_at["state_128k_mib"], 2),
            }
            sizing_rows.append(row)
            print(
                f"{name:28s} {row['params_m']:7.3f}M Q8Muon={row['pers_q8_muon_mib']:6.1f}MiB "
                f"COMP1={row['comp1_wts_mib']:5.1f}MiB ({row['comp1_ratio_vs_fp32']:.2f}x) "
                f"KV={kv_bt:5d}B/t 64K={row['state_64k_mib']:6.1f}MiB 128K={row['state_128k_mib']:6.1f}MiB"
            )

        print("\n=== 2. TRAINING ARENA CONTEXT SCALING (T=256..4096, B=1, online_softmax=1 vs 0) ===")
        arena_rows = []
        arena_specs = [
            ("BCIR_Arch7d_100M", make_arch7d_100m_spec),
            ("GQA_Full_100M", lambda batch=1, seq=256, skip_init=1, online_softmax=1: make_gqa_spec(1024, 12, 16, 4, 1920, batch=batch, seq=seq, skip_init=skip_init, online_softmax=online_softmax)),
            ("BCIR_Arch7d_200M", make_arch7d_200m_spec),
            ("GQA_Full_200M", lambda batch=1, seq=256, skip_init=1, online_softmax=1: make_gqa_spec(1280, 16, 20, 4, 2432, batch=batch, seq=seq, skip_init=skip_init, online_softmax=online_softmax)),
        ]
        for model_name, fn in arena_specs:
            sp256 = fn(batch=1, seq=256, skip_init=1, online_softmax=1)
            with Abi6Model(sp256, default_policy(OPT_Q8_MUON_BF16_GRAD)) as m256:
                ms256 = m256.mem_stats()
            pers_b = ms256["persistent_bytes"]
            n_attn = sum(1 for l in range(sp256.layers) if sp256.layer_mixer[l] in (0, 4))
            lse_256_b = n_attn * sp256.heads * 256 * 8
            # Separate linear GDN-2 WY workspace (inside mixer_prob_bytes) from attention LSE/prob buffer
            wy_256_b = max(0, ms256["mixer_prob_bytes"] - lse_256_b)
            lin_per_tok = (ms256["activation_bytes"] + wy_256_b + ms256["scratch_bytes"]) / 256.0

            for T in (256, 512, 1024, 2048, 4096):
                lse_b = n_attn * sp256.heads * T * 8
                mat_attn_b = n_attn * sp256.heads * T * T * 4
                wy_b = wy_256_b * (T // 256)
                est_on_mib = (pers_b + lin_per_tok * T + lse_b) / (1024.0 ** 2)
                if est_on_mib <= 4800.0:
                    sp_on = fn(batch=1, seq=T, skip_init=1, online_softmax=1)
                    with Abi6Model(sp_on, default_policy(OPT_Q8_MUON_BF16_GRAD)) as m_on:
                        ms_on = m_on.mem_stats()
                    pers_mib = mib(ms_on["persistent_bytes"])
                    act_mib = mib(ms_on["activation_bytes"])
                    wy_mib = mib(max(0, ms_on["mixer_prob_bytes"] - lse_b))
                    attn_on_mib = mib(lse_b)
                    tot_on_mib = mib(ms_on["total_bytes"])
                    on_measured = True
                else:
                    pers_mib = mib(pers_b)
                    act_mib = (ms256["activation_bytes"] / 256.0) * T / (1024.0 ** 2)
                    wy_mib = mib(wy_b)
                    attn_on_mib = mib(lse_b)
                    tot_on_mib = pers_mib + act_mib + wy_mib + attn_on_mib + mib(ms256["scratch_bytes"] * (T / 256.0))
                    on_measured = False

                if on_measured and mat_attn_b <= 900 * 1024 * 1024 and (tot_on_mib + mib(mat_attn_b)) <= 4800.0:
                    sp_off = fn(batch=1, seq=T, skip_init=1, online_softmax=0)
                    with Abi6Model(sp_off, default_policy(OPT_Q8_MUON_BF16_GRAD)) as m_off:
                        ms_off = m_off.mem_stats()
                    attn_off_mib = mib(max(0, ms_off["mixer_prob_bytes"] - wy_b))
                    tot_off_mib = mib(ms_off["total_bytes"])
                    off_measured = True
                else:
                    attn_off_mib = mib(mat_attn_b)
                    tot_off_mib = tot_on_mib - attn_on_mib + attn_off_mib
                    off_measured = False
                row = {
                    "model": model_name,
                    "T": T,
                    "persistent_mib": round(pers_mib, 2),
                    "activation_mib": round(act_mib, 2),
                    "gdn2_wy_mib": round(wy_mib, 2),
                    "attn_prob_online_mib": round(attn_on_mib, 4),
                    "attn_prob_materialized_mib": round(attn_off_mib, 2),
                    "attn_prob_reduction_x": round(attn_off_mib / max(1e-6, attn_on_mib), 1),
                    "total_online_mib": round(tot_on_mib, 2),
                    "total_materialized_mib": round(tot_off_mib, 2),
                    "online_measured": on_measured,
                    "materialized_measured": off_measured,
                }
                arena_rows.append(row)
                tag = "MEAS" if on_measured else "PROJ(>4.8GiB)"
                print(
                    f"{model_name:18s} T={T:4d} [{tag:13s}]: online_tot={row['total_online_mib']:8.1f}MiB "
                    f"(WY={row['gdn2_wy_mib']:6.1f}, attn_LSE={row['attn_prob_online_mib']:.3f}MiB) "
                    f"vs mat_tot={row['total_materialized_mib']:8.1f}MiB (attn_cut={row['attn_prob_reduction_x']:.0f}x)"
                )

        write_csv(RESULTS_DIR / "stage1_arch_sizing_100m_200m.csv", sizing_rows, list(sizing_rows[0].keys()))
        write_csv(RESULTS_DIR / "stage1_arena_context_scaling.csv", arena_rows, list(arena_rows[0].keys()))
        state_doc["sizing"] = sizing_rows
        state_doc["arena_scaling"] = arena_rows

    if args.part in ("2", "all"):
        print("\n=== 3. BARE-METAL MUON vs Q8-BF16GRAD vs ADAFACTOR AMORTIZATION CROSSOVER ===")
        amort_rows = []
        sweep_plan = [
            ("BCIR_Arch7d_10M", make_arch7d_10m_spec, [(1, 256), (2, 256), (4, 256), (4, 512)]),
            ("BCIR_Arch7d_100M", make_arch7d_100m_spec, [(1, 256), (2, 256), (2, 512)]),
            ("BCIR_Arch7d_200M", make_arch7d_200m_spec, [(1, 256), (1, 512)]),
        ]
        rng = np.random.default_rng(777)
        for model_name, fn, bt_list in sweep_plan:
            for ok in (OPT_Q8_BF16_GRAD, OPT_ADAFACTOR_BF16_GRAD, OPT_Q8_MUON_BF16_GRAD):
                for B, T in bt_list:
                    N = B * T
                    sp = fn(batch=B, seq=T, skip_init=0)
                    tk = rng.integers(32, 122, size=(1, B, T), dtype=np.uint32)
                    tg = rng.integers(32, 122, size=(1, B, T), dtype=np.uint32)
                    with Abi6Model(sp, default_policy(ok)) as m:
                        m.configure_adagc(enable=True, beta=0.98, lambda_mult=1.05, warmup_steps=1)
                        m.configure_kahan(embed=True, norm=True)
                        t_s0 = time.perf_counter()
                        evs = m.train_steps(tk, tg, lrs=[1e-3], grad_clip=3.0)
                        dt_s = time.perf_counter() - t_s0
                        ev = evs[0]
                        t_e0 = time.perf_counter()
                        er = m.evaluate(tk, tg, n_batches=1, active_time=T)
                        de_s = time.perf_counter() - t_e0
                        ms = m.mem_stats()
                        flops_fb = 6.0 * m.n_params * N
                        gflops_eff = (flops_fb / dt_s) / 1e9
                        row = {
                            "model": model_name,
                            "n_params": m.n_params,
                            "optimizer": OPT_NAMES[ok],
                            "batch": B,
                            "seq_len": T,
                            "tokens_per_step": N,
                            "step_ms": round(ev["step_ms"], 1),
                            "wall_s": round(dt_s, 3),
                            "train_tok_per_s": round(N / dt_s, 2),
                            "eval_ms": round(er["eval_ms"], 1),
                            "eval_tok_per_s": round(N / de_s, 2),
                            "eff_train_gflops": round(gflops_eff, 2),
                            "persistent_mib": round(mib(ms["persistent_bytes"]), 2),
                            "total_arena_mib": round(mib(ms["total_bytes"]), 2),
                        }
                        amort_rows.append(row)
                        print(
                            f"{model_name:17s} {OPT_NAMES[ok]:22s} B={B} T={T:3d} (N={N:4d}): "
                            f"step={dt_s:6.2f}s ({row['train_tok_per_s']:6.2f} tok/s, {gflops_eff:5.2f} GF/s), "
                            f"eval={de_s:5.2f}s ({row['eval_tok_per_s']:6.1f} tok/s), arena={row['total_arena_mib']:.1f}MiB"
                        )
        write_csv(RESULTS_DIR / "stage1_optimizer_amortization.csv", amort_rows, list(amort_rows[0].keys()))
        state_doc["optimizer_amortization"] = amort_rows

    state_doc["stage"] = "stage1_scale_sizing_memory"
    state_doc["provenance"] = host_provenance()
    state_doc["peak_rss_mib"] = peak_rss_mib()
    state_doc["wall_s"] = round(time.perf_counter() - t0, 2)
    write_json(json_path, state_doc)
    print(f"Stage 1 (part={args.part}) COMPLETE in {time.perf_counter() - t0:.1f}s (peak_rss={peak_rss_mib():.1f} MiB)")


if __name__ == "__main__":
    main()
