#!/usr/bin/env python3
"""Stage 2 (R1 ~5.4M): Equal-Raw-Byte 6-Arm Bake-Off + Median-of-5 Decode + SLM-6 Verifier.

Executes on one SHA-256-pinned engine binary:
  1. Per-arm LR sweep ([1e-3, 2e-3, 3.5e-3] x 30 steps, seed 101) -> results/r1_lr_sweeps.json
  2. Equal-raw-byte training across all 6 arms x 3 paired seeds (101, 202, 303):
       - raw_bpe_v1 arms:       160 steps x 1,024 tok = 163,840 tok (~533.7 KB raw)
       - uc8b_scalar_bpe_v2:    154 steps x 1,024 tok = 157,696 tok (~534.7 KB raw, +0.19%)
     Captures isolated pre-eval `train_rss_mib`, saves & reloads seed-101 checkpoints,
     evaluates all 5 held-out raw-byte BPB splits (general, tech, unicode_rich,
     diacritic, homoglyph) + 2x/4x extrapolation BPB.
  3. Uncontended median-of-5 real B=1 decode (`eval-ckpt --bench-decode`) on all 6 checkpoints.
  4. SLM-6 UC-8b deterministic constrained-decode verification (`verify-slm6`) on all 6 checkpoints.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import subprocess
from pathlib import Path
from typing import Any

from build_slm_engine import (
    ARMS_ALL,
    ARM_LUT_KIND,
    ARM_USES_UC_V2,
    CKPT_DIR,
    RES_DIR,
    SHARD_DIR,
    arm_shard_and_bpt_args,
    compute_config_fingerprint,
    ensure_slm_engine_built,
    load_stage0_meta,
    load_verified_runs,
    matched_train_rss_mean,
    reset_stage_in_log,
    sha256_file,
    verify_checkpoint_matches_record,
    uc_bundle_args,
    verified_stage0_input_digests,
)

STAGE_SWEEP = "Stage2_R1_LR_Sweep"
STAGE_MAIN = "Stage2_R1_Matched_Bytes"
STAGE_TOK_ABL = "Stage2_R1_FixedLR_Tokenizer_Ablation"
SEEDS = [101, 202, 303]
LR_GRID = [1e-3, 2e-3, 3.5e-3]

R1_BASE = {
    "vocab": 8192,
    "d": 192,
    "heads": 6,
    "kv_heads": 3,
    "layers": 8,
    "match_ff": 512,
    "batch": 4,
    "seq_len": 256,
    "raw_steps": 160,
    "sweep_steps": 30,
    "wd": 0.1,
    "f16c_opt": True,
    "threads": 2,
    "seeds": SEEDS,
}


def mean_sd(vals: list[float], ndigits: int = 4) -> dict[str, float]:
    n = len(vals)
    m = sum(vals) / n
    sd = math.sqrt(sum((v - m) ** 2 for v in vals) / (n - 1)) if n > 1 else 0.0
    return {"mean": round(m, ndigits), "sd": round(sd, ndigits)}


def steps_for_arm(arm: str, stage0: dict[str, Any], raw_steps: int) -> int:
    if not ARM_USES_UC_V2[arm]:
        return raw_steps
    bpt_raw = float(stage0["tokenizers"]["raw_bpe_v1"]["splits"]["train"]["raw_bytes_per_token"])
    bpt_uc = float(stage0["tokenizers"]["uc8b_scalar_bpe_v2"]["splits"]["train"]["raw_bytes_per_token"])
    return max(1, int(round(raw_steps * bpt_raw / bpt_uc)))


def run_lm_cmd(
    eng_bin: Path,
    arm: str,
    stage0: dict[str, Any],
    *,
    steps: int,
    lr: float,
    seed: int,
    save_ckpt: Path | None = None,
    eval_extrap: bool = False,
    curve_points: int = 0,
    sweep_eval: bool = False,
) -> dict[str, Any]:
    shard_args, meta = arm_shard_and_bpt_args(arm, stage0)
    cmd = [
        str(eng_bin),
        "--mode", "lm",
        "--arm", arm,
        "--vocab", str(R1_BASE["vocab"]),
        "--d", str(R1_BASE["d"]),
        "--heads", str(R1_BASE["heads"]),
        "--kv-heads", str(R1_BASE["kv_heads"]),
        "--layers", str(R1_BASE["layers"]),
        "--match-ff", str(R1_BASE["match_ff"]),
        "--batch", str(R1_BASE["batch"]),
        "--seq-len", str(R1_BASE["seq_len"]),
        "--steps", str(steps),
        "--curve-points", str(curve_points),
        "--lr", f"{lr:.6g}",
        "--wd", str(R1_BASE["wd"]),
        "--f16c-opt",
        "--seed", str(seed),
        "--threads", str(R1_BASE["threads"]),
        *shard_args,
    ]
    if sweep_eval:
        cmd += ["--sweep-eval"]
    if save_ckpt is not None:
        save_ckpt.parent.mkdir(parents=True, exist_ok=True)
        cmd += ["--save-ckpt", str(save_ckpt)]
    if eval_extrap:
        cmd += ["--eval-extrap"]

    out = subprocess.check_output(cmd, text=True)
    rec = json.loads(out)
    rec["tokenizer"] = meta["tokenizer"]
    rec["tokenizer_sha256"] = meta["tokenizer_sha256"]
    rec["lut_kind"] = meta["lut_kind"]
    rec["train_raw_bpt"] = meta["train_raw_bpt"]
    rec["raw_bytes_trained"] = round(rec["tokens"] * meta["train_raw_bpt"], 1)
    rec["train_raw_bytes_s"] = round(rec["train_tok_s"] * meta["train_raw_bpt"], 1)
    if save_ckpt is not None and save_ckpt.exists():
        rec["checkpoint_path"] = str(save_ckpt.relative_to(RES_DIR.parent))
        rec["checkpoint_sha256"] = sha256_file(save_ckpt)
    return rec


def run_median5_decode(eng_bin: Path, arm: str, ckpt: Path, stage0: dict[str, Any]) -> dict[str, Any]:
    use_uc = ARM_USES_UC_V2[arm]
    prefix = "uc" if use_uc else "raw"
    tok_key = "uc8b_scalar_bpe_v2" if use_uc else "raw_bpe_v1"
    val_gen_bpt = float(stage0["tokenizers"][tok_key]["splits"]["val_general"]["raw_bytes_per_token"])

    cmd = [
        str(eng_bin),
        "--mode", "eval-ckpt",
        "--load-ckpt", str(ckpt),
        "--val-gen-bin", str(SHARD_DIR / f"{prefix}_val_general.bin"),
        "--bpt-gen", f"{val_gen_bpt:.8f}",
        "--threads", str(R1_BASE["threads"]),
        "--bench-decode",
        *uc_bundle_args(stage0),
    ]
    lut_kind = ARM_LUT_KIND[arm]
    if lut_kind == "true":
        cmd += ["--uc-lut", str(SHARD_DIR / "uc_token_features.bin")]
    elif lut_kind == "shuffled":
        cmd += [
            "--uc-lut", str(SHARD_DIR / "uc_token_features_shuffled.bin"),
            "--true-lut", str(SHARD_DIR / "uc_token_features.bin"),
        ]
    trials = []
    for _ in range(5):
        out = subprocess.check_output(cmd, text=True)
        trials.append(json.loads(out))

    med_c = statistics.median(t["decode"]["fp32_c_tok_s"] for t in trials)
    med_asm = statistics.median(t["decode"]["fp32_asm_tok_s"] for t in trials)
    med_f16 = statistics.median(t["decode"]["f16c_tok_s"] for t in trials)
    med_uc_us = statistics.median(t["decode"]["uc_feat_us_per_tok"] for t in trials)
    return {
        "arm": arm,
        "checkpoint_sha256": sha256_file(ckpt),
        "n_trials": 5,
        "fp32_c_tok_s_med": round(med_c, 2),
        "fp32_asm_tok_s_med": round(med_asm, 2),
        "f16c_tok_s_med": round(med_f16, 2),
        "f16c_raw_bytes_s_med": round(med_f16 * val_gen_bpt, 1),
        "val_general_raw_bpt": round(val_gen_bpt, 6),
        "logit_cosine": trials[0]["decode"]["logit_cosine"],
        "uc_feat_us_per_tok_med": round(med_uc_us, 3),
        "state_bytes_4k": trials[0]["decode"]["state_bytes_4k"],
        "trials_f16c_tok_s": [round(t["decode"]["f16c_tok_s"], 2) for t in trials],
        "verified_val_general_bpb": trials[0]["val_general"]["bpb"],
    }


def run_slm6_verifier(eng_bin: Path, arm: str, ckpt: Path, stage0: dict[str, Any]) -> dict[str, Any]:
    use_uc = ARM_USES_UC_V2[arm]
    prefix = "uc" if use_uc else "raw"
    tok_json = RES_DIR / ("uc8b_bpe8192_v2.json" if use_uc else "raw_bpe8192_v1.json")
    cmd = [
        str(eng_bin),
        "--mode", "verify-slm6",
        "--load-ckpt", str(ckpt),
        "--val-gen-bin", str(SHARD_DIR / f"{prefix}_val_general.bin"),
        "--tokenizer", str(tok_json),
        "--threads", str(R1_BASE["threads"]),
        *uc_bundle_args(stage0),
    ]
    if use_uc:
        cmd += ["--is-uc-v2"]
    lut_kind = ARM_LUT_KIND[arm]
    if lut_kind == "true":
        cmd += ["--uc-lut", str(SHARD_DIR / "uc_token_features.bin")]
    elif lut_kind == "shuffled":
        cmd += ["--uc-lut", str(SHARD_DIR / "uc_token_features_shuffled.bin")]
    out = subprocess.check_output(cmd, text=True)
    rec = json.loads(out)
    rec["checkpoint_sha256"] = sha256_file(ckpt)
    return rec


def main() -> None:
    ap = argparse.ArgumentParser(description="Run Stage 2 R1 equal-raw-byte 6-arm bake-off.")
    ap.add_argument("--fresh", action="store_true")
    ap.add_argument("--phase", choices=["sweep", "train", "tok-ablation", "finalize", "all"], default="all")
    ap.add_argument("--arms", nargs="+", default=None, help="Subset of arms to run during --phase train")
    ap.add_argument("--log-path", type=Path, default=RES_DIR / "stage2_r1_runs.jsonl")
    args = ap.parse_args()

    stage0 = load_stage0_meta()
    eng_bin, eng_sha = ensure_slm_engine_built(run_gradcheck=False)
    input_digests = verified_stage0_input_digests(stage0, require_shards=True)
    RES_DIR.mkdir(parents=True, exist_ok=True)
    CKPT_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Per-arm LR sweep
    sweep_cfg = {
        **input_digests,
        "lr_grid": LR_GRID,
        **R1_BASE,
    }
    sweep_fp = compute_config_fingerprint(STAGE_SWEEP, eng_sha, sweep_cfg)
    sweep_path = RES_DIR / "r1_lr_sweeps.json"

    best_lr: dict[str, float] = {}
    sweep_doc: dict[str, Any] | None = None
    if not (args.fresh and args.phase in ("sweep", "all")) and sweep_path.exists():
        cand = json.loads(sweep_path.read_text(encoding="utf-8"))
        if cand.get("engine_sha256") == eng_sha and cand.get("config_fingerprint") == sweep_fp:
            sweep_doc = cand
            best_lr = {arm: float(v) for arm, v in cand["selected_lr"].items()}
            print("[Stage2] Reusing verified r1_lr_sweeps.json")

    if sweep_doc is None:
        if args.phase not in ("sweep", "all"):
            raise RuntimeError("Missing verified r1_lr_sweeps.json; run --phase sweep first.")
        sweep_rows: dict[str, list[dict[str, Any]]] = {}
        for arm in ARMS_ALL:
            st = steps_for_arm(arm, stage0, R1_BASE["sweep_steps"])
            rows = []
            for lr in LR_GRID:
                print(f"[Stage2-LR] {arm:14s} lr={lr:.4g} steps={st} ...", flush=True)
                r = run_lm_cmd(eng_bin, arm, stage0, steps=st, lr=lr, seed=101, curve_points=0, sweep_eval=True)
                rows.append({
                    "lr": lr,
                    "steps": st,
                    "val_general_bpb": r["val_general"]["bpb"],
                    "val_unicode_rich_bpb": r["val_unicode_rich"]["bpb"],
                    "train_tok_s": r["train_tok_s"],
                    "nan_inf": r["health"]["nan_inf"],
                })
                print(
                    f"   val_gen_bpb={r['val_general']['bpb']:.4f}  "
                    f"val_uc_bpb={r['val_unicode_rich']['bpb']:.4f}  "
                    f"tok/s={r['train_tok_s']:.1f}  wall={r['train_wall_s']:.1f}s",
                    flush=True,
                )
            sweep_rows[arm] = rows
            valid_rows = [x for x in rows if x["nan_inf"] == 0]
            winner = min(valid_rows, key=lambda x: x["val_general_bpb"])
            best_lr[arm] = float(winner["lr"])
            print(f"[Stage2-LR] Selected {arm}: lr={best_lr[arm]:.4g} (bpb={winner['val_general_bpb']:.4f})", flush=True)

        sweep_doc = {
            "stage": STAGE_SWEEP,
            "engine_sha256": eng_sha,
            "config_fingerprint": sweep_fp,
            "config": sweep_cfg,
            "selected_lr": best_lr,
            "sweeps": sweep_rows,
        }
        sweep_path.write_text(json.dumps(sweep_doc, indent=2) + "\n", encoding="utf-8")
        print(f"[Stage2-LR] Saved {sweep_path}")

    if args.phase == "sweep":
        return

    # 2. Equal-raw-byte main bake-off (6 arms x 3 paired seeds)
    main_cfg = {
        **sweep_cfg,
        "selected_lr": best_lr,
        "steps_by_arm": {arm: steps_for_arm(arm, stage0, R1_BASE["raw_steps"]) for arm in ARMS_ALL},
    }
    main_fp = compute_config_fingerprint(STAGE_MAIN, eng_sha, main_cfg)
    if args.fresh and args.phase in ("train", "all"):
        reset_stage_in_log(args.log_path, STAGE_MAIN)

    target_keys = {(arm, s) for arm in ARMS_ALL for s in SEEDS}
    done = load_verified_runs(
        args.log_path,
        stage=STAGE_MAIN,
        expected_engine_sha=eng_sha,
        expected_fingerprint=main_fp,
        target_keys=target_keys,
    )

    run_arms = args.arms if args.arms is not None else ARMS_ALL
    if args.phase in ("train", "all"):
        for arm in run_arms:
            st = main_cfg["steps_by_arm"][arm]
            lr = best_lr[arm]
            for seed in SEEDS:
                ckpt_p = CKPT_DIR / f"r1_{arm.lower().replace('-', '_')}_s{seed}.bcirckpt" if seed == 101 else None
                if (arm, seed) in done:
                    if ckpt_p is None or (ckpt_p.exists() and sha256_file(ckpt_p) == done[(arm, seed)].get("checkpoint_sha256")):
                        print(f"[Stage2] Reusing verified {arm} seed={seed}")
                        continue
                print(f"[Stage2] Training {arm:14s} seed={seed} steps={st} lr={lr:.4g} ...", flush=True)
                rec = run_lm_cmd(
                    eng_bin, arm, stage0,
                    steps=st, lr=lr, seed=seed,
                    save_ckpt=ckpt_p, eval_extrap=(seed == 101),
                    curve_points=(5 if seed == 101 else 0),
                )
                rec["stage"] = STAGE_MAIN
                rec["engine_sha256"] = eng_sha
                rec["config_fingerprint"] = main_fp
                with open(args.log_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec) + "\n")
                done[(arm, seed)] = rec
                print(
                    f"   gen={rec['val_general']['bpb']:.4f}  tech={rec['val_tech']['bpb']:.4f}  "
                    f"uc={rec['val_unicode_rich']['bpb']:.4f}  dia={rec['val_diacritic']['bpb']:.4f}  "
                    f"hom={rec['val_homoglyph']['bpb']:.4f}  "
                    f"tok/s={rec['train_tok_s']:.1f}  rawB/s={rec['train_raw_bytes_s']:.0f}  "
                    f"rss={rec['health']['train_rss_mib']:.1f}MiB  wall={rec['train_wall_s']:.1f}s",
                    flush=True,
                )

    if args.phase == "train":
        return

    # 2b. Fixed-LR pure tokenizer ablation: SLM-V2-NoFeat at OPT-B1's exact LR (3 paired seeds)
    fixed_tok_lr = float(best_lr["OPT-B1"])
    tok_abl_cfg = {
        **sweep_cfg,
        "ablation_arm": "SLM-V2-NoFeat",
        "matched_lr": fixed_tok_lr,
        "steps": main_cfg["steps_by_arm"]["SLM-V2-NoFeat"],
    }
    tok_abl_fp = compute_config_fingerprint(STAGE_TOK_ABL, eng_sha, tok_abl_cfg)
    if args.fresh and args.phase in ("tok-ablation", "all"):
        reset_stage_in_log(args.log_path, STAGE_TOK_ABL)

    tok_abl_done = load_verified_runs(
        args.log_path,
        stage=STAGE_TOK_ABL,
        expected_engine_sha=eng_sha,
        expected_fingerprint=tok_abl_fp,
        target_keys={("SLM-V2-NoFeat", s) for s in SEEDS},
    )
    if args.phase in ("tok-ablation", "all"):
        if abs(best_lr["SLM-V2-NoFeat"] - fixed_tok_lr) < 1e-12:
            print(f"[Stage2-TokAbl] SLM-V2-NoFeat already selected matched lr={fixed_tok_lr:.4g}; reusing main runs.")
            for s in SEEDS:
                if ("SLM-V2-NoFeat", s) in done and ("SLM-V2-NoFeat", s) not in tok_abl_done:
                    r = dict(done[("SLM-V2-NoFeat", s)])
                    r["stage"] = STAGE_TOK_ABL
                    r["config_fingerprint"] = tok_abl_fp
                    with open(args.log_path, "a", encoding="utf-8") as f:
                        f.write(json.dumps(r) + "\n")
                    tok_abl_done[("SLM-V2-NoFeat", s)] = r
        else:
            st = main_cfg["steps_by_arm"]["SLM-V2-NoFeat"]
            for seed in SEEDS:
                if ("SLM-V2-NoFeat", seed) in tok_abl_done:
                    print(f"[Stage2-TokAbl] Reusing verified SLM-V2-NoFeat fixed_lr={fixed_tok_lr:.4g} seed={seed}")
                    continue
                print(
                    f"[Stage2-TokAbl] Training SLM-V2-NoFeat seed={seed} steps={st} fixed_lr={fixed_tok_lr:.4g} ...",
                    flush=True,
                )
                rec = run_lm_cmd(
                    eng_bin, "SLM-V2-NoFeat", stage0,
                    steps=st, lr=fixed_tok_lr, seed=seed,
                    save_ckpt=None, eval_extrap=False, curve_points=0,
                )
                rec["stage"] = STAGE_TOK_ABL
                rec["engine_sha256"] = eng_sha
                rec["config_fingerprint"] = tok_abl_fp
                with open(args.log_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec) + "\n")
                tok_abl_done[("SLM-V2-NoFeat", seed)] = rec
                print(
                    f"   gen={rec['val_general']['bpb']:.4f}  tech={rec['val_tech']['bpb']:.4f}  "
                    f"uc={rec['val_unicode_rich']['bpb']:.4f}  dia={rec['val_diacritic']['bpb']:.4f}  "
                    f"hom={rec['val_homoglyph']['bpb']:.4f}  tok/s={rec['train_tok_s']:.1f}  wall={rec['train_wall_s']:.1f}s",
                    flush=True,
                )

    if args.phase == "tok-ablation":
        return

    missing = [(a, s) for a in ARMS_ALL for s in SEEDS if (a, s) not in done]
    if missing:
        raise RuntimeError(f"Cannot finalize Stage 2; missing runs: {missing}")
    if abs(best_lr["SLM-V2-NoFeat"] - fixed_tok_lr) < 1e-12:
        for s in SEEDS:
            if ("SLM-V2-NoFeat", s) not in tok_abl_done:
                tok_abl_done[("SLM-V2-NoFeat", s)] = done[("SLM-V2-NoFeat", s)]
    missing_abl = [s for s in SEEDS if ("SLM-V2-NoFeat", s) not in tok_abl_done]
    if missing_abl:
        raise RuntimeError(f"Cannot finalize Stage 2; missing fixed-LR tokenizer ablation seeds: {missing_abl}. Run --phase tok-ablation first.")

    # 3. Uncontended median-of-5 real B=1 decode on all 6 seed-101 checkpoints
    decode_med5: dict[str, Any] = {}
    slm6_verify: dict[str, Any] = {}
    for arm in ARMS_ALL:
        ckpt_p = CKPT_DIR / f"r1_{arm.lower().replace('-', '_')}_s101.bcirckpt"
        ckpt_sha = verify_checkpoint_matches_record(ckpt_p, done[(arm, 101)], f"Stage2 {arm} seed=101")
        print(f"[Stage2-Decode] Median-of-5 real B=1 decode for {arm} ...", flush=True)
        dres = run_median5_decode(eng_bin, arm, ckpt_p, stage0)
        if dres["checkpoint_sha256"] != ckpt_sha:
            raise RuntimeError(f"Stage2 {arm}: checkpoint changed during decode evaluation")
        decode_med5[arm] = dres
        print(
            f"   FP32-C={dres['fp32_c_tok_s_med']:.2f}  FP32-ASM={dres['fp32_asm_tok_s_med']:.2f}  "
            f"F16C={dres['f16c_tok_s_med']:.2f} tok/s ({dres['f16c_raw_bytes_s_med']:.1f} raw B/s)  "
            f"uc_feat={dres['uc_feat_us_per_tok_med']:.1f} us/tok  cos={dres['logit_cosine']:.6f}",
            flush=True,
        )
        print(f"[Stage2-SLM6] UC-8b constrained decode verifier for {arm} ...", flush=True)
        vres = run_slm6_verifier(eng_bin, arm, ckpt_p, stage0)
        if vres["checkpoint_sha256"] != ckpt_sha:
            raise RuntimeError(f"Stage2 {arm}: checkpoint changed during SLM-6 verification")
        slm6_verify[arm] = vres
        print(
            f"   greedy={vres['greedy_valid_pct']:.1f}% -> SLM-6={vres['slm6_verified_valid_pct']:.1f}% "
            f"(rescued={vres['slm6_rescued']}, {vres['verify_us_per_prompt']:.1f} us/prompt)",
            flush=True,
        )

    # 4. Aggregate summary + paired seed deltas
    summary: dict[str, Any] = {}
    for arm in ARMS_ALL:
        runs = [done[(arm, s)] for s in SEEDS]
        s101 = done[(arm, 101)]
        summary[arm] = {
            "tokenizer": runs[0]["tokenizer"],
            "lut_kind": runs[0]["lut_kind"],
            "selected_lr": best_lr[arm],
            "params": runs[0]["params"],
            "non_embed_params": runs[0]["non_embed_params"],
            "uc_params": runs[0]["uc_params"],
            "ff": runs[0]["ff"],
            "steps": runs[0]["steps"],
            "tokens": runs[0]["tokens"],
            "raw_bytes_trained": runs[0]["raw_bytes_trained"],
            "train_tok_s": mean_sd([r["train_tok_s"] for r in runs], 1),
            "train_raw_bytes_s": mean_sd([r["train_raw_bytes_s"] for r in runs], 1),
            "train_rss_mib_mean": matched_train_rss_mean(runs),
            "state_bytes_4k": runs[0]["health"]["state_bytes_4k"],
            "val_general_bpb": mean_sd([r["val_general"]["bpb"] for r in runs], 4),
            "val_tech_bpb": mean_sd([r["val_tech"]["bpb"] for r in runs], 4),
            "val_unicode_rich_bpb": mean_sd([r["val_unicode_rich"]["bpb"] for r in runs], 4),
            "val_diacritic_bpb": mean_sd([r["val_diacritic"]["bpb"] for r in runs], 4),
            "val_homoglyph_bpb": mean_sd([r["val_homoglyph"]["bpb"] for r in runs], 4),
            "diacritic_degradation_bpb": mean_sd(
                [r["val_diacritic"]["bpb"] - r["val_general"]["bpb"] for r in runs], 4
            ),
            "homoglyph_degradation_bpb": mean_sd(
                [r["val_homoglyph"]["bpb"] - r["val_general"]["bpb"] for r in runs], 4
            ),
            "aux_gc_acc": mean_sd([r["val_general"]["aux_gc_acc"] for r in runs], 4),
            "aux_wb_acc": mean_sd([r["val_general"]["aux_wb_acc"] for r in runs], 4),
            "aux_uca_acc": mean_sd([r["val_general"]["aux_uca_acc"] for r in runs], 4),
            "extrap_2x_bpb_s101": s101["extrap_2x_bpb"],
            "extrap_4x_bpb_s101": s101["extrap_4x_bpb"],
            "decode_med5": decode_med5[arm],
            "slm6_verifier": slm6_verify[arm],
            "nan_inf_total": sum(r["health"]["nan_inf"] for r in runs),
        }

    def paired_delta(arm_a: str, arm_b: str, split: str) -> dict[str, float]:
        diffs = [done[(arm_a, s)][split]["bpb"] - done[(arm_b, s)][split]["bpb"] for s in SEEDS]
        return mean_sd(diffs, 4)

    paired_comparisons = {}
    pairs = [
        ("SLM-UC_minus_OPT-H1", "SLM-UC", "OPT-H1"),
        ("HYBRID-H1-UC_minus_OPT-H1", "HYBRID-H1-UC", "OPT-H1"),
        ("HYBRID-H1-UC_minus_SLM-UC", "HYBRID-H1-UC", "SLM-UC"),
        ("SLM-UC_minus_SLM-UC-Shuf", "SLM-UC", "SLM-UC-Shuf"),
        ("SLM-V2-NoFeat_minus_OPT-B1", "SLM-V2-NoFeat", "OPT-B1"),
        ("SLM-UC_minus_SLM-V2-NoFeat", "SLM-UC", "SLM-V2-NoFeat"),
    ]
    for label, a, b in pairs:
        paired_comparisons[label] = {
            sp: paired_delta(a, b, sp)
            for sp in ["val_general", "val_tech", "val_unicode_rich", "val_diacritic", "val_homoglyph"]
        }

    abl_runs = [tok_abl_done[("SLM-V2-NoFeat", s)] for s in SEEDS]
    fixed_lr_tokenizer_ablation = {
        "matched_lr": fixed_tok_lr,
        "slm_v2_nofeat_summary": {
            sp: mean_sd([r[sp]["bpb"] for r in abl_runs], 4)
            for sp in ["val_general", "val_tech", "val_unicode_rich", "val_diacritic", "val_homoglyph"]
        },
        "SLM-V2-NoFeat_fixedLR_minus_OPT-B1": {
            sp: mean_sd(
                [tok_abl_done[("SLM-V2-NoFeat", s)][sp]["bpb"] - done[("OPT-B1", s)][sp]["bpb"] for s in SEEDS],
                4,
            )
            for sp in ["val_general", "val_tech", "val_unicode_rich", "val_diacritic", "val_homoglyph"]
        },
        "SLM-UC_minus_SLM-V2-NoFeat_fixedLR": {
            sp: mean_sd(
                [done[("SLM-UC", s)][sp]["bpb"] - tok_abl_done[("SLM-V2-NoFeat", s)][sp]["bpb"] for s in SEEDS],
                4,
            )
            for sp in ["val_general", "val_tech", "val_unicode_rich", "val_diacritic", "val_homoglyph"]
        },
        "runs": abl_runs,
    }

    final = {
        "stage": STAGE_MAIN,
        "engine_sha256": eng_sha,
        "config_fingerprint": main_fp,
        "config": main_cfg,
        "summary": summary,
        "paired_comparisons_bpb": paired_comparisons,
        "fixed_lr_tokenizer_ablation": fixed_lr_tokenizer_ablation,
        "decode_med5": decode_med5,
        "slm6_verifier": slm6_verify,
        "runs": [done[(arm, s)] for arm in ARMS_ALL for s in SEEDS],
    }
    out_path = RES_DIR / "stage2_r1_matched_bytes.json"
    out_path.write_text(json.dumps(final, indent=2) + "\n", encoding="utf-8")
    print(f"\n[Stage2] Wrote {out_path}")


if __name__ == "__main__":
    main()
