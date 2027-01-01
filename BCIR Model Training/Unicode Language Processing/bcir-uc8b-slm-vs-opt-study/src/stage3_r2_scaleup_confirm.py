#!/usr/bin/env python3
"""Stage 3 (R2 ~13.0M): Equal-Raw-Byte Scale-Up Confirmation (3 Flagship Arms x 2 Paired Seeds).

Scales the 3 flagship architectures (`OPT-H1`, `SLM-UC`, `HYBRID-H1-UC`) from R1 (~5.4M)
to R2 (~13.0M, d=320, L=8, H=10, H_kv=5, match_ff=832) at equal raw source bytes
(110 raw steps = 366.9 KB vs 106 UC-8b steps = 368.0 KB, +0.30%), with:
  - 2 paired seeds (101, 202)
  - Isolated pre-eval `train_rss_mib`
  - Seed-101 SHA-256 checkpoints + reload verification + 2x/4x extrap BPB
  - Uncontended median-of-5 real B=1 decode (FP32 C / FP32 ASM / FP16 F16C ASM)
  - SLM-6 UC-8b constrained decode verification at R2 scale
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

STAGE_NAME = "Stage3_R2_Scaleup_Confirm"
ARMS_R2 = ["OPT-H1", "SLM-UC", "HYBRID-H1-UC"]
SEEDS = [101, 202]

R2_BASE = {
    "vocab": 8192,
    "d": 320,
    "heads": 10,
    "kv_heads": 5,
    "layers": 8,
    "match_ff": 832,
    "batch": 4,
    "seq_len": 256,
    "raw_steps": 110,
    "wd": 0.1,
    "f16c_opt": True,
    "threads": 2,
    "seeds": SEEDS,
    "eval_extrap_all_seeds": True,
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


def load_r1_selected_lrs() -> dict[str, float]:
    p = RES_DIR / "r1_lr_sweeps.json"
    if not p.exists():
        return {arm: 2e-3 for arm in ARMS_R2}
    doc = json.loads(p.read_text(encoding="utf-8"))
    # Scale LR mildly by sqrt(192/320) ~ 0.775, clamped to clean value
    out: dict[str, float] = {}
    for arm in ARMS_R2:
        r1_lr = float(doc["selected_lr"].get(arm, 2e-3))
        out[arm] = round(r1_lr * 0.75, 6)
    return out


def run_r2_lm(
    eng_bin: Path,
    arm: str,
    stage0: dict[str, Any],
    *,
    steps: int,
    lr: float,
    seed: int,
    save_ckpt: Path | None,
    eval_extrap: bool,
    curve_points: int = 0,
) -> dict[str, Any]:
    shard_args, meta = arm_shard_and_bpt_args(arm, stage0)
    cmd = [
        str(eng_bin),
        "--mode", "lm",
        "--arm", arm,
        "--vocab", str(R2_BASE["vocab"]),
        "--d", str(R2_BASE["d"]),
        "--heads", str(R2_BASE["heads"]),
        "--kv-heads", str(R2_BASE["kv_heads"]),
        "--layers", str(R2_BASE["layers"]),
        "--match-ff", str(R2_BASE["match_ff"]),
        "--batch", str(R2_BASE["batch"]),
        "--seq-len", str(R2_BASE["seq_len"]),
        "--steps", str(steps),
        "--curve-points", str(curve_points),
        "--lr", f"{lr:.6g}",
        "--wd", str(R2_BASE["wd"]),
        "--f16c-opt",
        "--seed", str(seed),
        "--threads", str(R2_BASE["threads"]),
        *shard_args,
    ]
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
        "--threads", str(R2_BASE["threads"]),
        "--bench-decode",
        *uc_bundle_args(stage0),
    ]
    lut_kind = ARM_LUT_KIND[arm]
    if lut_kind == "true":
        cmd += ["--uc-lut", str(SHARD_DIR / "uc_token_features.bin")]
    trials = [json.loads(subprocess.check_output(cmd, text=True)) for _ in range(5)]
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
        "--threads", str(R2_BASE["threads"]),
        *uc_bundle_args(stage0),
    ]
    if use_uc:
        cmd += ["--is-uc-v2"]
    lut_kind = ARM_LUT_KIND[arm]
    if lut_kind == "true":
        cmd += ["--uc-lut", str(SHARD_DIR / "uc_token_features.bin")]
    out = subprocess.check_output(cmd, text=True)
    rec = json.loads(out)
    rec["checkpoint_sha256"] = sha256_file(ckpt)
    return rec


def main() -> None:
    ap = argparse.ArgumentParser(description="Run Stage 3 R2 ~13.0M scale-up confirmation.")
    ap.add_argument("--fresh", action="store_true")
    ap.add_argument("--phase", choices=["train", "finalize", "all"], default="all")
    ap.add_argument("--arms", nargs="+", default=None)
    ap.add_argument("--log-path", type=Path, default=RES_DIR / "stage3_r2_runs.jsonl")
    args = ap.parse_args()

    stage0 = load_stage0_meta()
    eng_bin, eng_sha = ensure_slm_engine_built(run_gradcheck=False)
    input_digests = verified_stage0_input_digests(stage0, require_shards=True)
    lrs = load_r1_selected_lrs()

    r2_cfg = {
        **input_digests,
        "selected_lr": lrs,
        "steps_by_arm": {arm: steps_for_arm(arm, stage0, R2_BASE["raw_steps"]) for arm in ARMS_R2},
        **R2_BASE,
    }
    fp = compute_config_fingerprint(STAGE_NAME, eng_sha, r2_cfg)

    RES_DIR.mkdir(parents=True, exist_ok=True)
    CKPT_DIR.mkdir(parents=True, exist_ok=True)
    if args.fresh and args.phase in ("train", "all"):
        reset_stage_in_log(args.log_path, STAGE_NAME)

    target_keys = {(arm, s) for arm in ARMS_R2 for s in SEEDS}
    done = load_verified_runs(
        args.log_path,
        stage=STAGE_NAME,
        expected_engine_sha=eng_sha,
        expected_fingerprint=fp,
        target_keys=target_keys,
    )

    run_arms = args.arms if args.arms is not None else ARMS_R2
    if args.phase in ("train", "all"):
        for arm in run_arms:
            st = r2_cfg["steps_by_arm"][arm]
            lr = lrs[arm]
            for seed in SEEDS:
                ckpt_p = CKPT_DIR / f"r2_{arm.lower().replace('-', '_')}_s{seed}.bcirckpt" if seed == 101 else None
                if (arm, seed) in done:
                    if ckpt_p is None or (ckpt_p.exists() and sha256_file(ckpt_p) == done[(arm, seed)].get("checkpoint_sha256")):
                        print(f"[Stage3] Reusing verified {arm} seed={seed}")
                        continue
                print(f"[Stage3-R2] Training {arm:14s} seed={seed} steps={st} lr={lr:.4g} ...", flush=True)
                rec = run_r2_lm(
                    eng_bin, arm, stage0,
                    steps=st, lr=lr, seed=seed,
                    save_ckpt=ckpt_p, eval_extrap=True,
                    curve_points=(4 if seed == 101 else 0),
                )
                rec["stage"] = STAGE_NAME
                rec["engine_sha256"] = eng_sha
                rec["config_fingerprint"] = fp
                with open(args.log_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec) + "\n")
                done[(arm, seed)] = rec
                print(
                    f"   gen={rec['val_general']['bpb']:.4f}  tech={rec['val_tech']['bpb']:.4f}  "
                    f"uc={rec['val_unicode_rich']['bpb']:.4f}  dia={rec['val_diacritic']['bpb']:.4f}  "
                    f"hom={rec['val_homoglyph']['bpb']:.4f}  ex4={rec['extrap_4x_bpb']:.4f}  "
                    f"tok/s={rec['train_tok_s']:.1f}  rawB/s={rec['train_raw_bytes_s']:.0f}  "
                    f"rss={rec['health']['train_rss_mib']:.1f}MiB  wall={rec['train_wall_s']:.1f}s",
                    flush=True,
                )

    if args.phase == "train":
        return

    missing = [(a, s) for a in ARMS_R2 for s in SEEDS if (a, s) not in done]
    if missing:
        raise RuntimeError(f"Cannot finalize Stage 3; missing runs: {missing}")

    decode_med5: dict[str, Any] = {}
    slm6_verify: dict[str, Any] = {}
    for arm in ARMS_R2:
        ckpt_p = CKPT_DIR / f"r2_{arm.lower().replace('-', '_')}_s101.bcirckpt"
        ckpt_sha = verify_checkpoint_matches_record(ckpt_p, done[(arm, 101)], f"Stage3 {arm} seed=101")
        print(f"[Stage3-Decode] Median-of-5 real B=1 decode for {arm} ...", flush=True)
        dres = run_median5_decode(eng_bin, arm, ckpt_p, stage0)
        if dres["checkpoint_sha256"] != ckpt_sha:
            raise RuntimeError(f"Stage3 {arm}: checkpoint changed during decode evaluation")
        decode_med5[arm] = dres
        print(
            f"   FP32-C={dres['fp32_c_tok_s_med']:.2f}  FP32-ASM={dres['fp32_asm_tok_s_med']:.2f}  "
            f"F16C={dres['f16c_tok_s_med']:.2f} tok/s ({dres['f16c_raw_bytes_s_med']:.1f} raw B/s)",
            flush=True,
        )
        vres = run_slm6_verifier(eng_bin, arm, ckpt_p, stage0)
        if vres["checkpoint_sha256"] != ckpt_sha:
            raise RuntimeError(f"Stage3 {arm}: checkpoint changed during SLM-6 verification")
        slm6_verify[arm] = vres
        print(
            f"   SLM-6: greedy={vres['greedy_valid_pct']:.1f}% -> verified={vres['slm6_verified_valid_pct']:.1f}% "
            f"(rescued={vres['slm6_rescued']})",
            flush=True,
        )

    summary: dict[str, Any] = {}
    for arm in ARMS_R2:
        runs = [done[(arm, s)] for s in SEEDS]
        s101 = done[(arm, 101)]
        summary[arm] = {
            "tokenizer": runs[0]["tokenizer"],
            "selected_lr": lrs[arm],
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
            "aux_gc_acc": mean_sd([r["val_general"]["aux_gc_acc"] for r in runs], 4),
            "aux_wb_acc": mean_sd([r["val_general"]["aux_wb_acc"] for r in runs], 4),
            "aux_uca_acc": mean_sd([r["val_general"]["aux_uca_acc"] for r in runs], 4),
            "extrap_2x_bpb": mean_sd([r["extrap_2x_bpb"] for r in runs], 4),
            "extrap_4x_bpb": mean_sd([r["extrap_4x_bpb"] for r in runs], 4),
            "extrap_2x_bpb_s101": s101["extrap_2x_bpb"],
            "extrap_4x_bpb_s101": s101["extrap_4x_bpb"],
            "decode_med5": decode_med5[arm],
            "slm6_verifier": slm6_verify[arm],
            "nan_inf_total": sum(r["health"]["nan_inf"] for r in runs),
        }

    final = {
        "stage": STAGE_NAME,
        "engine_sha256": eng_sha,
        "config_fingerprint": fp,
        "config": r2_cfg,
        "summary": summary,
        "decode_med5": decode_med5,
        "slm6_verifier": slm6_verify,
        "runs": [done[(arm, s)] for arm in ARMS_R2 for s in SEEDS],
    }
    out_path = RES_DIR / "stage3_r2_scaleup.json"
    out_path.write_text(json.dumps(final, indent=2) + "\n", encoding="utf-8")
    print(f"\n[Stage3] Wrote {out_path}")


if __name__ == "__main__":
    main()
