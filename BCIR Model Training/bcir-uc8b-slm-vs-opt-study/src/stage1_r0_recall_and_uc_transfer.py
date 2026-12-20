#!/usr/bin/env python3
"""Stage 1 (R0): Unseen Associative Recall + Zero-Shot Unicode Transfer (6 Arms x 3 Seeds).

Runs two paired diagnostic benchmarks across all 6 arms on the exact same engine SHA:
  1. Unseen Associative Recall (kv_single, kv_4pair, value_swap, mqar_8)
     — tests whether Arch-7d (GDN-2 + MLA) vs Gated GQA vs SLM-8/SLM-9 tree-mask/recursion
       helps or hurts synthetic associative memory.
  2. Zero-Shot Unicode Transfer (SLM_ROADMAP §0 direct test!)
     — models train ONLY on clean ASCII base tokens ('a'..'z', ASCII ops, '0'..'7')
       and are evaluated ZERO-SHOT on unseen:
         (a) UTS #10 diacritic/case variants (identical UCA Level-1 weight)
         (b) UTS #39 Cyrillic/Greek homoglyphs (2-byte UTF-8 fallback resolved causally via UC-8b)
         (c) Unseen non-ASCII UCD Math/Letter/Digit property tokens.
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
from pathlib import Path
from typing import Any

from build_slm_engine import (
    ARMS_ALL,
    ARM_LUT_KIND,
    RES_DIR,
    SHARD_DIR,
    compute_config_fingerprint,
    ensure_slm_engine_built,
    load_stage0_meta,
    load_verified_runs,
    reset_stage_in_log,
    uc_bundle_args,
)

STAGE_NAME = "Stage1_R0_Recall_And_UC_Transfer"
SEEDS = [101, 202, 303]

R0_CFG = {
    "vocab": 256,
    "d": 128,
    "heads": 4,
    "kv_heads": 2,
    "layers": 4,
    "match_ff": 256,
    "batch": 8,
    "seq_len": 48,
    "steps": 260,
    "lr": 3e-3,
    "wd": 0.01,
    "threads": 2,
    "seeds": SEEDS,
}


def mean_sd(vals: list[float]) -> dict[str, float]:
    n = len(vals)
    m = sum(vals) / n
    sd = math.sqrt(sum((v - m) ** 2 for v in vals) / (n - 1)) if n > 1 else 0.0
    return {"mean": round(m, 4), "sd": round(sd, 4)}


def main() -> None:
    ap = argparse.ArgumentParser(description="Run Stage 1 R0 Associative Recall + Zero-Shot Unicode Transfer.")
    ap.add_argument("--fresh", action="store_true")
    ap.add_argument("--log-path", type=Path, default=RES_DIR / "stage1_r0_runs.jsonl")
    args = ap.parse_args()

    stage0 = load_stage0_meta()
    eng_bin, eng_sha = ensure_slm_engine_built(run_gradcheck=False)
    uc_meta = {
        "uc8b_image_sha256": stage0["uc8b_receipt"]["image_sha256"],
        "true_lut_sha256": stage0["tokenizers"]["uc8b_scalar_bpe_v2"]["feature_lut"]["true_sha256"],
        "shuf_lut_sha256": stage0["tokenizers"]["uc8b_scalar_bpe_v2"]["feature_lut"]["shuffled_sha256"],
        **R0_CFG,
    }
    fp = compute_config_fingerprint(STAGE_NAME, eng_sha, uc_meta)

    RES_DIR.mkdir(parents=True, exist_ok=True)
    if args.fresh:
        reset_stage_in_log(args.log_path, STAGE_NAME)

    target_keys = {(arm, s) for arm in ARMS_ALL for s in SEEDS}
    done = load_verified_runs(
        args.log_path,
        stage=STAGE_NAME,
        expected_engine_sha=eng_sha,
        expected_fingerprint=fp,
        target_keys=target_keys,
    )

    true_lut = str(SHARD_DIR / "uc_token_features.bin")
    shuf_lut = str(SHARD_DIR / "uc_token_features_shuffled.bin")
    uc_args = uc_bundle_args(stage0)

    for arm in ARMS_ALL:
        for seed in SEEDS:
            if (arm, seed) in done:
                print(f"[Stage1] Reusing verified {arm} seed={seed}")
                continue
            cmd = [
                str(eng_bin),
                "--mode", "r0",
                "--arm", arm,
                "--vocab", str(R0_CFG["vocab"]),
                "--d", str(R0_CFG["d"]),
                "--heads", str(R0_CFG["heads"]),
                "--kv-heads", str(R0_CFG["kv_heads"]),
                "--layers", str(R0_CFG["layers"]),
                "--match-ff", str(R0_CFG["match_ff"]),
                "--batch", str(R0_CFG["batch"]),
                "--seq-len", str(R0_CFG["seq_len"]),
                "--steps", str(R0_CFG["steps"]),
                "--lr", str(R0_CFG["lr"]),
                "--wd", str(R0_CFG["wd"]),
                "--seed", str(seed),
                "--threads", str(R0_CFG["threads"]),
                "--true-lut", true_lut,
                *uc_args,
            ]
            lut_kind = ARM_LUT_KIND[arm]
            if lut_kind == "true":
                cmd += ["--uc-lut", true_lut]
            elif lut_kind == "shuffled":
                cmd += ["--uc-lut", shuf_lut]

            print(f"[Stage1] Running {arm:14s} seed={seed} ...", flush=True)
            out = subprocess.check_output(cmd, text=True)
            rec = json.loads(out)
            rec["stage"] = STAGE_NAME
            rec["engine_sha256"] = eng_sha
            rec["config_fingerprint"] = fp
            with open(args.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")
            done[(arm, seed)] = rec
            print(
                f"   recall={rec['recall']['mean']*100:5.1f}%  "
                f"clean={rec['uc_zeroshot_transfer']['clean_ascii']*100:5.1f}%  "
                f"dia={rec['uc_zeroshot_transfer']['diacritic_uca_l1']*100:5.1f}%  "
                f"hom={rec['uc_zeroshot_transfer']['homoglyph_uts39']*100:5.1f}%  "
                f"prop={rec['uc_zeroshot_transfer']['ucd_property']*100:5.1f}%  "
                f"({rec['elapsed_s']:.2f}s)",
                flush=True,
            )

    summary: dict[str, Any] = {}
    for arm in ARMS_ALL:
        runs = [done[(arm, s)] for s in SEEDS]
        summary[arm] = {
            "params": runs[0]["params"],
            "non_embed_params": runs[0]["non_embed_params"],
            "uc_params": runs[0]["uc_params"],
            "ff": runs[0]["ff"],
            "recall_tok_s_mean": round(sum(r["recall_tok_s"] for r in runs) / len(runs), 1),
            "recall": {
                k: mean_sd([r["recall"][k] for r in runs])
                for k in ["kv_single", "kv_4pair", "value_swap", "mqar_8", "mean"]
            },
            "uc_zeroshot_transfer": {
                k: mean_sd([r["uc_zeroshot_transfer"][k] for r in runs])
                for k in ["clean_ascii", "diacritic_uca_l1", "homoglyph_uts39", "ucd_property"]
            },
        }

    final = {
        "stage": STAGE_NAME,
        "engine_sha256": eng_sha,
        "config_fingerprint": fp,
        "config": uc_meta,
        "summary": summary,
        "runs": [done[(arm, s)] for arm in ARMS_ALL for s in SEEDS],
    }
    out_path = RES_DIR / "stage1_r0_recall_and_uc_transfer.json"
    out_path.write_text(json.dumps(final, indent=2) + "\n", encoding="utf-8")
    print(f"\n[Stage1] Wrote {out_path}")


if __name__ == "__main__":
    main()
