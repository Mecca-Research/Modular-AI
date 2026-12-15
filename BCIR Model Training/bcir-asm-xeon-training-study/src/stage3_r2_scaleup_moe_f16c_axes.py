#!/usr/bin/env python3
"""Stage 3: Resumable R2 Scale-Up (~11.5M) + MoE Second Axis + Haswell F16C Optimizer Axis + Sizing.
Supports --phase {r2, moe, f16c, finalize} and --arms / --seeds to run in clean <6-min batches.
Auto-builds `bcir_xeon_bakeoff` from source via `src/build_engine.py`, and validates exact
`engine_sha256` + configuration provenance before accepting any cached run from results_log.jsonl.
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import time
from pathlib import Path

from build_engine import (
    CACHE_DIR,
    assert_homogeneous_engine_sha,
    compute_config_fingerprint,
    ensure_engine_built,
    load_verified_runs,
    matched_train_rss_mean,
    reset_stage_in_log,
    sha256_file,
)
from stage2_r1_real_corpus_bakeoff import ensure_fact_probe_tokens

STUDY_DIR = Path(__file__).resolve().parent.parent
RES_DIR = STUDY_DIR / "results"
SHARD_DIR = CACHE_DIR / "shards"
CKPT_DIR = CACHE_DIR / "checkpoints"

R2_STEPS = 120
R2_SEEDS = [101, 202]
AXIS_STEPS = 160
AXIS_SEEDS = [101, 202, 303]

R2_CONFIG = {
    "d": 320,
    "layers": 8,
    "heads": 10,
    "kv_heads": 5,
    "hd": 32,
    "vocab": 8192,
    "match_ff_b0": 832,
    "batch": 4,
    "seq_len": 256,
    "swa_win": 64,
    "steps": R2_STEPS,
    "tokens_per_run": R2_STEPS * 1024,
    "seeds": R2_SEEDS,
}


def run_cmd(bin_path: Path, arm: str, d: int, heads: int, kv_heads: int, layers: int, match_ff_b0: int,
            lr: float, steps: int, seed: int, bpt_gen: float, bpt_tech: float,
            use_moe: bool = False, use_f16c: bool = False,
            ckpt_path: Path | None = None, fact_toks: Path | None = None,
            eval_extrap: bool = False, bench_decode: bool = False) -> dict:
    cmd = [
        str(bin_path),
        "--mode", "lm",
        "--arm", arm,
        "--vocab", "8192",
        "--d", str(d),
        "--heads", str(heads),
        "--kv-heads", str(kv_heads),
        "--layers", str(layers),
        "--match-ff-b0", str(match_ff_b0),
        "--batch", "4",
        "--seq-len", "256",
        "--swa-win", "64",
        "--steps", str(steps),
        "--lr", str(lr),
        "--wd", "0.1",
        "--seed", str(seed),
        "--threads", "2",
        "--train-bin", str(SHARD_DIR / "train.bin"),
        "--val-gen-bin", str(SHARD_DIR / "val_general.bin"),
        "--val-tech-bin", str(SHARD_DIR / "val_tech.bin"),
        "--bpt-gen", f"{bpt_gen:.6f}",
        "--bpt-tech", f"{bpt_tech:.6f}",
    ]
    if use_moe:
        cmd += ["--moe", "--moe-experts", "8", "--moe-topk", "2"]
    if use_f16c:
        cmd += ["--f16c-opt"]
    if ckpt_path is not None:
        cmd += ["--save-ckpt", str(ckpt_path)]
    if fact_toks is not None:
        cmd += ["--fact-toks", str(fact_toks)]
    if eval_extrap:
        cmd += ["--eval-extrap"]
    if bench_decode:
        cmd += ["--bench-decode", "--tokenizer", str(RES_DIR / "bpe8192_tokenizer.json")]
    out = subprocess.check_output(cmd, text=True)
    return json.loads(out)


def finalize(r1: dict, expected_bin_sha: str, log_path: Path) -> None:
    r2_arms: list[str] = r1["promoted_to_r2"]
    winner = r1["r1_best_non_baseline"]
    r1_lrs: dict[str, float] = r1["best_lr"]
    r1_summary_by_arm = {s["arm"]: s for s in r1["summary"]}

    r2_lrs = {a: round(r1_lrs[a] * 0.8, 6) for a in r2_arms}
    win_lr = float(r1_lrs[winner])
    r2_fp = compute_config_fingerprint("R2", expected_bin_sha, {**R2_CONFIG, "lrs": r2_lrs})
    moe_fp = compute_config_fingerprint("MoE_Axis", expected_bin_sha, {"arm": winner, "lr": win_lr, "steps": AXIS_STEPS, "moe": True})
    f16_fp = compute_config_fingerprint("F16C_Opt_Axis", expected_bin_sha, {"arm": winner, "lr": win_lr, "steps": AXIS_STEPS, "f16c_opt": True})
    r2_map = load_verified_runs(
        log_path,
        stage="R2",
        expected_engine_sha=expected_bin_sha,
        expected_steps=R2_STEPS,
        expected_tokens=R2_STEPS * 1024,
        expected_moe=False,
        expected_f16c_opt=False,
        expected_lr_by_arm=r2_lrs,
        expected_fingerprint=r2_fp,
    )
    moe_map = load_verified_runs(
        log_path,
        stage="MoE_Axis",
        expected_engine_sha=expected_bin_sha,
        expected_steps=AXIS_STEPS,
        expected_tokens=AXIS_STEPS * 1024,
        expected_moe=True,
        expected_f16c_opt=False,
        expected_lr_by_arm={winner: win_lr},
        expected_fingerprint=moe_fp,
    )
    f16_map = load_verified_runs(
        log_path,
        stage="F16C_Opt_Axis",
        expected_engine_sha=expected_bin_sha,
        expected_steps=AXIS_STEPS,
        expected_tokens=AXIS_STEPS * 1024,
        expected_moe=False,
        expected_f16c_opt=True,
        expected_lr_by_arm={winner: win_lr},
        expected_fingerprint=f16_fp,
    )

    r2_runs = [r2_map[(a, s)] for a in r2_arms for s in R2_SEEDS]
    moe_runs = [moe_map[(winner, s)] for s in AXIS_SEEDS]
    f16c_runs = [f16_map[(winner, s)] for s in AXIS_SEEDS]
    verified_sha = assert_homogeneous_engine_sha(r2_runs + moe_runs + f16c_runs, expected_bin_sha)
    eval_shas = sorted({r["eval_engine_sha256"] for r in (r2_runs + moe_runs) if r.get("eval_engine_sha256")})

    r2_summary = []
    r2_ckpts = {}
    for arm in r2_arms:
        runs = [r2_map[(arm, s)] for s in R2_SEEDS]
        s0 = runs[0]
        if "checkpoint_sha256" in s0:
            r2_ckpts[arm] = {"path": s0["checkpoint_path"], "sha256": s0["checkpoint_sha256"], "bytes": s0["checkpoint_bytes"]}
        vg = [x["val_general_bpb"] for x in runs]
        vt = [x["val_tech_bpb"] for x in runs]
        r2_summary.append({
            "arm": arm,
            "params": s0["params"],
            "non_embed_params": s0["non_embed_params"],
            "train_tok_s_mean": round(statistics.mean([x["train_tok_s"] for x in runs]), 1),
            "val_general_bpb_mean": round(statistics.mean(vg), 5),
            "val_general_bpb_std": round(statistics.stdev(vg), 5) if len(vg) > 1 else 0.0,
            "val_tech_bpb_mean": round(statistics.mean(vt), 5),
            "r1_val_general_bpb_mean": r1_summary_by_arm[arm]["val_general_bpb_mean"],
            "extrap_2x_nll": s0["extrap_2x_nll"],
            "extrap_4x_nll": s0["extrap_4x_nll"],
            "fact_probe": s0["fact_probe"],
            "decode": s0["decode"],
            "state_bytes_4k": s0["health"]["state_bytes_4k"],
            "rss_mib_mean": matched_train_rss_mean(runs),
            "eval_inclusive_rss_mib_mean": round(statistics.mean([x["health"]["rss_mib"] for x in runs]), 1),
        })

    r1_order = sorted(r2_arms, key=lambda x: r1_summary_by_arm[x]["val_general_bpb_mean"])
    r2_order = [s["arm"] for s in sorted(r2_summary, key=lambda x: x["val_general_bpb_mean"])]
    proxy_rank_preserved = (r1_order == r2_order)

    dense_ref = r1_summary_by_arm[winner]
    dense_r1_runs = [r for r in r1.get("runs", []) if r.get("arm") == winner]
    dense_train_rss = matched_train_rss_mean(dense_r1_runs) if dense_r1_runs else dense_ref["rss_mib_mean"]
    moe_train_rss = matched_train_rss_mean(moe_runs)
    f16c_train_rss = matched_train_rss_mean(f16c_runs)
    theo_opt_saving_mib = round((dense_ref["params"] * (8.0 - 4.125)) / (1024.0 ** 2), 2)

    moe_summary = {
        "base_arm": winner,
        "dense": {
            "total_params": dense_ref["params"],
            "active_params": dense_ref["params"],
            "train_tok_s_mean": dense_ref["train_tok_s_mean"],
            "val_general_bpb_mean": dense_ref["val_general_bpb_mean"],
            "val_general_bpb_std": dense_ref["val_general_bpb_std"],
            "val_tech_bpb_mean": dense_ref["val_tech_bpb_mean"],
            "fact_probe": dense_ref["fact_probe"],
            "decode": dense_ref["decode"],
            "rss_mib_mean": dense_train_rss,
        },
        "moe_1s_8r_top2": {
            "total_params": moe_runs[0]["params"],
            "active_params": moe_runs[0]["active_params"],
            "train_tok_s_mean": round(statistics.mean([x["train_tok_s"] for x in moe_runs]), 1),
            "val_general_bpb_mean": round(statistics.mean([x["val_general_bpb"] for x in moe_runs]), 5),
            "val_general_bpb_std": round(statistics.stdev([x["val_general_bpb"] for x in moe_runs]), 5),
            "val_tech_bpb_mean": round(statistics.mean([x["val_tech_bpb"] for x in moe_runs]), 5),
            "fact_probe": moe_runs[0]["fact_probe"],
            "decode": moe_runs[0]["decode"],
            "rss_mib_mean": moe_train_rss,
        },
        "delta_gen_bpb": round(statistics.mean([x["val_general_bpb"] for x in moe_runs]) - dense_ref["val_general_bpb_mean"], 5),
        "delta_tech_bpb": round(statistics.mean([x["val_tech_bpb"] for x in moe_runs]) - dense_ref["val_tech_bpb_mean"], 5),
    }

    f16c_opt_summary = {
        "base_arm": winner,
        "rss_methodology": "isolated_training_rss_before_checkpoint_reload_and_extrapolation",
        "fp32_adamw": {
            "bytes_per_param_total": 16.0,
            "bytes_per_param_opt_state": 8.0,
            "val_general_bpb_mean": dense_ref["val_general_bpb_mean"],
            "val_general_bpb_std": dense_ref["val_general_bpb_std"],
            "train_tok_s_mean": dense_ref["train_tok_s_mean"],
            "rss_mib_mean": dense_train_rss,
        },
        "f16c_block64_adamw": {
            "bytes_per_param_total": 12.125,
            "bytes_per_param_opt_state": 4.125,
            "opt_state_reduction_pct": 48.44,
            "val_general_bpb_mean": round(statistics.mean([x["val_general_bpb"] for x in f16c_runs]), 5),
            "val_general_bpb_std": round(statistics.stdev([x["val_general_bpb"] for x in f16c_runs]), 5),
            "train_tok_s_mean": round(statistics.mean([x["train_tok_s"] for x in f16c_runs]), 1),
            "rss_mib_mean": f16c_train_rss,
            "nan_inf_total": sum(x["health"]["nan_inf"] for x in f16c_runs),
        },
        "delta_rss_mib": round(f16c_train_rss - dense_train_rss, 1),
        "theoretical_opt_state_saving_mib": theo_opt_saving_mib,
        "delta_gen_bpb": round(statistics.mean([x["val_general_bpb"] for x in f16c_runs]) - dense_ref["val_general_bpb_mean"], 5),
    }

    st0 = json.loads((RES_DIR / "stage0_asm_benchmarks.json").read_text(encoding="utf-8"))
    hfp = json.loads((RES_DIR / "host_fingerprint.json").read_text(encoding="utf-8"))
    dec27 = [x for x in st0["decoder_train_e2e"] if "27.4M" in x["tag"]][0]
    win_r1_ts = dense_ref["train_tok_s_mean"]
    win_r2_ts = [x["train_tok_s_mean"] for x in r2_summary if x["arm"] == winner][0]
    eff_gf = (6.0 * dec27["params"] * dec27["asm_tok_s"]) / 1e9
    sizing_tiers = []
    for label, p_m, chinchilla_toks_m in [
        ("R1_5.1M_Haswell_L3_SweetSpot", 5.1, 102.0),
        ("R2_11.0M_Haswell_L3_Fit", 11.0, 220.0),
        ("27.4M_BCIR_Decoder_Measured", 27.4, 548.0),
        ("60M_Haswell_L3_Boundary", 60.0, 1200.0),
        ("125M_GPT2Small_F16C_RAM", 125.0, 2500.0),
        ("350M_Max_7.8GiB_F16C_RAM", 350.0, 7000.0),
    ]:
        p = p_m * 1e6
        fp32_ram_mib = (p * 16.0) / (1024.0 ** 2) + 280.0
        f16c_ram_mib = (p * 12.125) / (1024.0 ** 2) + 280.0
        if p_m == 5.1:
            tps, src = win_r1_ts, "measured_R1"
        elif p_m == 11.0:
            tps, src = win_r2_ts, "measured_R2"
        elif p_m == 27.4:
            tps, src = dec27["asm_tok_s"], "measured_Stage0"
        else:
            tps, src = round((eff_gf * 1e9) / (6.0 * p), 1), "projected_from_27.4M_measured_GFLOPs"
        sizing_tiers.append({
            "tier": label,
            "params_m": p_m,
            "fp32_adamw_ram_mib": round(fp32_ram_mib, 1),
            "f16c_adamw_ram_mib": round(f16c_ram_mib, 1),
            "fits_45mib_l3_weights_fp16": (p * 2.0) <= 45.0 * (1024.0 ** 2),
            "fits_7_8gib_ram_fp32": fp32_ram_mib <= 7400.0,
            "fits_7_8gib_ram_f16c": f16c_ram_mib <= 7400.0,
            "train_tok_s": tps,
            "rate_source": src,
            "hours_for_10m_toks": round((10e6 / tps) / 3600.0, 2),
            "hours_for_chinchilla_20x": round(((chinchilla_toks_m * 1e6) / tps) / 3600.0, 1),
        })

    tot_wall = round(sum(x["train_wall_s"] for x in r2_runs + moe_runs + f16c_runs), 2)
    out_doc = {
        "stage": "Stage3_R2_MoE_F16C_Sizing",
        "engine_sha256": verified_sha,
        "elapsed_total_s": tot_wall,
        "r2_scaleup": {
            "config": R2_CONFIG,
            "r1_order": r1_order,
            "r2_order": r2_order,
            "proxy_rank_preserved": proxy_rank_preserved,
            "summary": r2_summary,
            "checkpoints": r2_ckpts,
            "runs": r2_runs,
        },
        "moe_second_axis": {"summary": moe_summary, "runs": moe_runs},
        "f16c_optimizer_axis": {"summary": f16c_opt_summary, "runs": f16c_runs},
        "haswell_vs_granite_rapids_sizing": {
            "this_host_haswell_ep": {
                "cpu": hfp["cpu_model"],
                "cores": hfp["logical_cpus"],
                "ram_gib": round(hfp["ram_total_mib"] / 1024.0, 2),
                "isa": "AVX2+FMA+F16C (no AVX-512, no AMX)",
                "peak_2t_gflops": hfp["measured_silicon"]["avx2_fma_peak_2t_gflops"],
                "measured_27_4m_effective_gflops": round(eff_gf, 2),
                "dram_bw_gbs": hfp["measured_silicon"]["dram_bw_2t_gbs"],
            },
            "reference_granite_rapids_amx_from_sizing_md": {
                "cores": 4,
                "isa": "AVX-512 + AMX-BF16 (3200-5000 BF16 GFLOP/s)",
                "reference_50m_tok_s": "2500-5000 (projected AMX-BF16)",
                "reference_125m_12h_toks": "50M-100M",
            },
            "haswell_tiers": sizing_tiers,
        },
    }
    if eval_shas:
        out_doc["eval_engine_sha256"] = eval_shas[0] if len(eval_shas) == 1 else eval_shas
    (RES_DIR / "stage3_r2_moe_f16c.json").write_text(json.dumps(out_doc, indent=2), encoding="utf-8")
    print("\n=== Stage 3 Finalized ===")
    print(f"  R1->R2 order: R1={r1_order} vs R2={r2_order} (preserved={proxy_rank_preserved})")
    print(f"  MoE ({winner}): Dense {moe_summary['dense']['val_general_bpb_mean']:.4f} -> MoE {moe_summary['moe_1s_8r_top2']['val_general_bpb_mean']:.4f} (dBPB={moe_summary['delta_gen_bpb']:+.5f})")
    print(f"  F16C Opt ({winner}): FP32 {f16c_opt_summary['fp32_adamw']['val_general_bpb_mean']:.4f} ({f16c_opt_summary['fp32_adamw']['rss_mib_mean']:.1f} MiB) -> F16C {f16c_opt_summary['f16c_block64_adamw']['val_general_bpb_mean']:.4f} ({f16c_opt_summary['f16c_block64_adamw']['rss_mib_mean']:.1f} MiB, dBPB={f16c_opt_summary['delta_gen_bpb']:+.5f})")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=["r2", "moe", "f16c", "finalize"], required=True)
    ap.add_argument("--arms", nargs="*", default=None)
    ap.add_argument("--seeds", nargs="*", type=int, default=None)
    ap.add_argument("--log-path", type=Path, default=RES_DIR / "results_log.jsonl")
    ap.add_argument("--fresh", action="store_true", help="Clear existing entries for this phase in --log-path before running")
    ap.add_argument("--bcir-root", type=Path, default=None, help="Path to BCIR repo checkout")
    args = ap.parse_args()

    CKPT_DIR.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    bin_path, bin_sha = ensure_engine_built(bcir_root=args.bcir_root)
    manifest = json.loads((RES_DIR / "data_manifest.json").read_text(encoding="utf-8"))
    bpt_gen = float(manifest["bpe"]["val_general"]["bytes_per_token"])
    bpt_tech = float(manifest["bpe"]["val_tech"]["bytes_per_token"])
    r1 = json.loads((RES_DIR / "stage2_r1_lm_bakeoff.json").read_text(encoding="utf-8"))
    r2_arms: list[str] = r1["promoted_to_r2"]
    winner = r1["r1_best_non_baseline"]
    r1_lrs: dict[str, float] = r1["best_lr"]
    fact_toks = ensure_fact_probe_tokens(bcir_root=args.bcir_root)
    log_path = args.log_path

    if args.phase == "r2":
        if args.fresh:
            removed = reset_stage_in_log(log_path, "R2")
            print(f"[Stage 3 R2] --fresh cleared {removed} cached R2 entries from {log_path}")
        r2_lrs = {a: round(r1_lrs[a] * 0.8, 6) for a in r2_arms}
        cfg_fp = compute_config_fingerprint("R2", bin_sha, {**R2_CONFIG, "lrs": r2_lrs})
        existing = load_verified_runs(
            log_path,
            stage="R2",
            expected_engine_sha=bin_sha,
            expected_steps=R2_STEPS,
            expected_tokens=R2_STEPS * 1024,
            expected_moe=False,
            expected_f16c_opt=False,
            expected_lr_by_arm=r2_lrs,
            expected_fingerprint=cfg_fp,
        )
        target_arms = args.arms if args.arms else r2_arms
        target_seeds = args.seeds if args.seeds else R2_SEEDS
        print(f"[Stage 3 R2] Engine SHA={bin_sha[:16]} | Target={target_arms} seeds={target_seeds} | d=320 L=8 (~11.5M) x {R2_STEPS} steps")
        for arm in target_arms:
            lr = r2_lrs[arm]
            for seed in target_seeds:
                if (arm, seed) in existing:
                    print(f"  [SKIP R2] {arm} s={seed} (verified provenance match)")
                    continue
                is_s0 = (seed == R2_SEEDS[0])
                ck = (CKPT_DIR / f"r2_{arm}_s{seed}.bcirckpt") if is_s0 else None
                r = run_cmd(
                    bin_path, arm, d=320, heads=10, kv_heads=5, layers=8, match_ff_b0=832,
                    lr=lr, steps=R2_STEPS, seed=seed, bpt_gen=bpt_gen, bpt_tech=bpt_tech,
                    ckpt_path=ck, fact_toks=fact_toks if is_s0 else None,
                    eval_extrap=is_s0, bench_decode=is_s0,
                )
                r["stage"] = "R2"
                r["engine_sha256"] = bin_sha
                r["config_fingerprint"] = cfg_fp
                if ck is not None and ck.exists():
                    r["checkpoint_path"] = str(ck)
                    r["checkpoint_sha256"] = sha256_file(ck)
                    r["checkpoint_bytes"] = ck.stat().st_size
                with open(log_path, "a", encoding="utf-8") as lf:
                    lf.write(json.dumps(r) + "\n")
                print(
                    f"  [R2] {arm:3s} s={seed} | P={r['params']:,} | {r['train_tok_s']:5.1f} tok/s | "
                    f"gen_bpb={r['val_general_bpb']:.4f} tech_bpb={r['val_tech_bpb']:.4f}"
                    + (f" | 2x={r['extrap_2x_nll']:.3f} 4x={r['extrap_4x_nll']:.3f} | F16C_dec={r['decode']['f16c_tok_s']:.1f}" if is_s0 else "")
                )
    elif args.phase == "moe":
        if args.fresh:
            removed = reset_stage_in_log(log_path, "MoE_Axis")
            print(f"[Stage 3 MoE] --fresh cleared {removed} cached MoE_Axis entries from {log_path}")
        win_lr = float(r1_lrs[winner])
        cfg_fp = compute_config_fingerprint("MoE_Axis", bin_sha, {"arm": winner, "lr": win_lr, "steps": AXIS_STEPS, "moe": True})
        existing = load_verified_runs(
            log_path,
            stage="MoE_Axis",
            expected_engine_sha=bin_sha,
            expected_steps=AXIS_STEPS,
            expected_tokens=AXIS_STEPS * 1024,
            expected_moe=True,
            expected_f16c_opt=False,
            expected_lr_by_arm={winner: win_lr},
            expected_fingerprint=cfg_fp,
        )
        target_seeds = args.seeds if args.seeds else AXIS_SEEDS
        print(f"[Stage 3 MoE] Engine SHA={bin_sha[:16]} | {winner}+MoE(1s+8r/top2) seeds={target_seeds} x {AXIS_STEPS} steps")
        for seed in target_seeds:
            if (winner, seed) in existing:
                print(f"  [SKIP MoE] {winner} s={seed} (verified provenance match)")
                continue
            is_s0 = (seed == AXIS_SEEDS[0])
            ck = (CKPT_DIR / f"r1_{winner}_moe_s{seed}.bcirckpt") if is_s0 else None
            r = run_cmd(
                bin_path, winner, d=192, heads=6, kv_heads=3, layers=8, match_ff_b0=512,
                lr=win_lr, steps=AXIS_STEPS, seed=seed, bpt_gen=bpt_gen, bpt_tech=bpt_tech,
                use_moe=True, ckpt_path=ck, fact_toks=fact_toks if is_s0 else None,
                eval_extrap=is_s0, bench_decode=is_s0,
            )
            r["stage"] = "MoE_Axis"
            r["engine_sha256"] = bin_sha
            r["config_fingerprint"] = cfg_fp
            if ck is not None and ck.exists():
                r["checkpoint_path"] = str(ck)
                r["checkpoint_sha256"] = sha256_file(ck)
                r["checkpoint_bytes"] = ck.stat().st_size
            with open(log_path, "a", encoding="utf-8") as lf:
                lf.write(json.dumps(r) + "\n")
            print(
                f"  [MoE] {winner}+MoE s={seed} | P_tot={r['params']:,} P_act={r['active_params']:,} | "
                f"{r['train_tok_s']:6.1f} tok/s | gen_bpb={r['val_general_bpb']:.4f} tech_bpb={r['val_tech_bpb']:.4f}"
                + (f" | fp1={r['fact_probe']['top1']:.3f} fp5={r['fact_probe']['top5']:.3f}" if is_s0 else "")
            )
    elif args.phase == "f16c":
        if args.fresh:
            removed = reset_stage_in_log(log_path, "F16C_Opt_Axis")
            print(f"[Stage 3 F16C] --fresh cleared {removed} cached F16C_Opt_Axis entries from {log_path}")
        win_lr = float(r1_lrs[winner])
        cfg_fp = compute_config_fingerprint("F16C_Opt_Axis", bin_sha, {"arm": winner, "lr": win_lr, "steps": AXIS_STEPS, "f16c_opt": True})
        existing = load_verified_runs(
            log_path,
            stage="F16C_Opt_Axis",
            expected_engine_sha=bin_sha,
            expected_steps=AXIS_STEPS,
            expected_tokens=AXIS_STEPS * 1024,
            expected_moe=False,
            expected_f16c_opt=True,
            expected_lr_by_arm={winner: win_lr},
            expected_fingerprint=cfg_fp,
        )
        target_seeds = args.seeds if args.seeds else AXIS_SEEDS
        print(f"[Stage 3 F16C Opt] Engine SHA={bin_sha[:16]} | {winner} F16C Block-64 AdamW seeds={target_seeds} x {AXIS_STEPS} steps")
        for seed in target_seeds:
            if (winner, seed) in existing:
                print(f"  [SKIP F16C] {winner} s={seed} (verified provenance match)")
                continue
            r = run_cmd(
                bin_path, winner, d=192, heads=6, kv_heads=3, layers=8, match_ff_b0=512,
                lr=win_lr, steps=AXIS_STEPS, seed=seed, bpt_gen=bpt_gen, bpt_tech=bpt_tech,
                use_f16c=True,
            )
            r["stage"] = "F16C_Opt_Axis"
            r["engine_sha256"] = bin_sha
            r["config_fingerprint"] = cfg_fp
            with open(log_path, "a", encoding="utf-8") as lf:
                lf.write(json.dumps(r) + "\n")
            print(
                f"  [F16C_Opt] {winner} s={seed} | {r['train_tok_s']:6.1f} tok/s | "
                f"gen_bpb={r['val_general_bpb']:.4f} tech_bpb={r['val_tech_bpb']:.4f} | rss={r['health']['rss_mib']:.1f} MiB"
            )
    elif args.phase == "finalize":
        finalize(r1, bin_sha, log_path)
    print(f"[Stage 3 phase={args.phase}] Done in {time.time()-t0:.1f}s")


if __name__ == "__main__":
    main()
