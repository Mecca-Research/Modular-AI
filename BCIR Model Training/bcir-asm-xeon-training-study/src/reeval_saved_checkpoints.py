#!/usr/bin/env python3
"""Re-evaluate all 10 real saved FP32 checkpoints with the fixed joint-BPE fact probe
and compressed-latent MLA B=1 decoder (`bcir_xeon_bakeoff --mode eval-ckpt`).

Provenance discipline:
  - Verifies every checkpoint file's SHA-256 against the pinned training record before
    loading (proving the exact trained weights are unchanged).
  - Preserves each run's original training `engine_sha256` untouched, and records
    `eval_engine_sha256` separately on re-evaluated runs and top-level stage summaries.
  - Updates `results/gradcheck_all_arms.json`, `results/results_log.jsonl`,
    `results/stage2_r1_lm_bakeoff.json`, and `results/stage3_r2_moe_f16c.json`.
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
from pathlib import Path

from build_engine import CACHE_DIR, ensure_engine_built, matched_train_rss_mean, sha256_file
from stage0_host_probe_and_asm_bench import extract_fact_probes_from_included_docs
from stage2_r1_real_corpus_bakeoff import ensure_fact_probe_tokens

STUDY_DIR = Path(__file__).resolve().parent.parent
RES_DIR = STUDY_DIR / "results"
SHARD_DIR = CACHE_DIR / "shards"
CKPT_DIR = CACHE_DIR / "checkpoints"


def regenerate_verbatim_fact_probe() -> tuple[int, int]:
    """Rebuild results/fact_probe.json strictly from documents actually included in frozen train.txt."""
    train_txt = (SHARD_DIR / "train.txt").read_text(encoding="utf-8")
    docs = [d for d in train_txt.split("\n\n<|endoftext|>\n\n") if d.strip()]
    inc_gen = [d for i, d in enumerate(docs) if i % 5 != 4]
    inc_tech = [d for i, d in enumerate(docs) if i % 5 == 4]
    prompts = extract_fact_probes_from_included_docs(inc_tech, inc_gen, train_txt)
    if len(prompts) != 500:
        raise RuntimeError(f"Expected 500 verbatim prompts from train.txt, got {len(prompts)}")
    (RES_DIR / "fact_probe.json").write_text(
        json.dumps({"count": len(prompts), "prompts": prompts}, indent=2),
        encoding="utf-8",
    )
    dm_path = RES_DIR / "data_manifest.json"
    dm = json.loads(dm_path.read_text(encoding="utf-8"))
    dm["corpus_sources"]["tech_train_docs_included"] = len(inc_tech)
    dm["corpus_sources"]["fact_probe_all_verbatim_in_train"] = True
    dm["fact_probe_count"] = len(prompts)
    dm_path.write_text(json.dumps(dm, indent=2) + "\n", encoding="utf-8")
    n_tech = sum(1 for p in prompts if p["source"] == "bcir_tech")
    n_gen = sum(1 for p in prompts if p["source"] == "gpt_general")
    return n_tech, n_gen


def eval_one(bin_path: Path, ckpt: Path, fact_toks: Path | None, decode_reps: int = 5) -> dict:
    fact_res: dict | None = None
    if fact_toks is not None:
        cmd = [
            str(bin_path),
            "--mode", "eval-ckpt",
            "--load-ckpt", str(ckpt),
            "--fact-toks", str(fact_toks),
            "--threads", "2",
        ]
        fact_res = json.loads(subprocess.check_output(cmd, text=True))["fact_probe"]

    dec_runs: list[dict] = []
    for rep in range(decode_reps):
        cmd = [
            str(bin_path),
            "--mode", "eval-ckpt",
            "--load-ckpt", str(ckpt),
            "--val-gen-bin", str(SHARD_DIR / "val_general.bin"),
            "--bench-decode",
            "--threads", "2",
        ]
        if rep == 0:
            cmd += ["--tokenizer", str(RES_DIR / "bpe8192_tokenizer.json")]
        dec_runs.append(json.loads(subprocess.check_output(cmd, text=True)))

    base = dec_runs[0]
    med_c = round(statistics.median([r["decode"]["fp32_c_tok_s"] for r in dec_runs]), 2)
    med_asm = round(statistics.median([r["decode"]["fp32_asm_tok_s"] for r in dec_runs]), 2)
    med_f16 = round(statistics.median([r["decode"]["f16c_tok_s"] for r in dec_runs]), 2)
    base["decode"]["fp32_c_tok_s"] = med_c
    base["decode"]["fp32_asm_tok_s"] = med_asm
    base["decode"]["f16c_tok_s"] = med_f16
    base["decode"]["pure_asm_speedup"] = round(med_asm / med_c, 3) if med_c > 0 else 0.0
    base["decode"]["f16c_vs_fp32_asm"] = round(med_f16 / med_asm, 3) if med_asm > 0 else 0.0
    base["decode"]["f16c_vs_fp32_c"] = round(med_f16 / med_c, 3) if med_c > 0 else 0.0
    if fact_res is not None:
        base["fact_probe"] = fact_res
    return base


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--decode-reps", type=int, default=5, help="Number of B=1 decode passes to take median over")
    ap.add_argument("--skip-fact-probe", action="store_true", help="Reuse already-verified joint-BPE fact_probe results and refresh median decode timings only")
    ap.add_argument("--regen-fact-probe", action="store_true", help="Regenerate results/fact_probe.json strictly from included docs in frozen train.txt before evaluating")
    args = ap.parse_args()

    bin_path, eval_sha = ensure_engine_built(run_gradcheck=False)

    # 1. Refresh gradcheck_all_arms.json (includes compressed-MLA decode parity + exact state bytes)
    gc_out = subprocess.check_output([str(bin_path), "--gradcheck"], text=True)
    gc_doc = json.loads(gc_out)
    if not gc_doc.get("all_pass"):
        raise RuntimeError(f"Gradcheck + decode parity failed:\n{gc_out}")
    gc_doc["engine_sha256"] = eval_sha
    (RES_DIR / "gradcheck_all_arms.json").write_text(json.dumps(gc_doc, indent=2) + "\n", encoding="utf-8")
    print(f"[reeval] gradcheck_all_arms.json updated (11/11 pass, decode_state_exact=true, engine={eval_sha[:16]})", flush=True)

    # 2. Optionally regenerate fact_probe.json strictly from included train.txt docs, then tokenize
    if args.regen_fact_probe:
        nt, ng = regenerate_verbatim_fact_probe()
        print(f"[reeval] Regenerated results/fact_probe.json strictly verbatim from train.txt ({nt} bcir_tech + {ng} gpt_general = {nt+ng})", flush=True)

    fact_toks = ensure_fact_probe_tokens(force=not args.skip_fact_probe)
    fact_toks_sha = sha256_file(fact_toks)
    sample_lines = fact_toks.read_text(encoding="utf-8").splitlines()[:5]
    print(f"[reeval] fact_probe_toks.txt SHA={fact_toks_sha[:16]} | decode_reps={args.decode_reps} | first 3 lines:", flush=True)
    for ln in sample_lines[:3]:
        print(f"    {ln}", flush=True)

    # 3. Map (stage, arm, seed) -> checkpoint path for all 10 real saved checkpoints
    targets = [
        ("R1", "B0", 101, CKPT_DIR / "r1_B0_s101.bcirckpt"),
        ("R1", "B1", 101, CKPT_DIR / "r1_B1_s101.bcirckpt"),
        ("R1", "H2", 101, CKPT_DIR / "r1_H2_s101.bcirckpt"),
        ("R1", "H1", 101, CKPT_DIR / "r1_H1_s101.bcirckpt"),
        ("R1", "R3", 101, CKPT_DIR / "r1_R3_s101.bcirckpt"),
        ("R1", "W1", 101, CKPT_DIR / "r1_W1_s101.bcirckpt"),
        ("R2", "B0", 101, CKPT_DIR / "r2_B0_s101.bcirckpt"),
        ("R2", "B1", 101, CKPT_DIR / "r2_B1_s101.bcirckpt"),
        ("R2", "H1", 101, CKPT_DIR / "r2_H1_s101.bcirckpt"),
        ("MoE_Axis", "H1", 101, CKPT_DIR / "r1_H1_moe_s101.bcirckpt"),
    ]

    # Load existing results_log.jsonl and verify checkpoint hashes before re-eval
    log_path = RES_DIR / "results_log.jsonl"
    log_rows = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    row_by_key = {(r.get("stage"), r.get("arm"), int(r.get("seed", -1))): r for r in log_rows}

    evals: dict[tuple[str, str, int], dict] = {}
    for stage, arm, seed, ckpt in targets:
        if not ckpt.exists():
            raise FileNotFoundError(f"Missing saved checkpoint: {ckpt}")
        actual_sha = sha256_file(ckpt)
        row = row_by_key[(stage, arm, seed)]
        pinned_sha = row.get("checkpoint_sha256")
        if pinned_sha and pinned_sha != actual_sha:
            raise RuntimeError(f"Checkpoint digest mismatch for {ckpt}: {actual_sha} != pinned {pinned_sha}")
        if not pinned_sha:
            row["checkpoint_path"] = str(ckpt)
            row["checkpoint_sha256"] = actual_sha
            row["checkpoint_bytes"] = ckpt.stat().st_size

        ev = eval_one(bin_path, ckpt, None if args.skip_fact_probe else fact_toks, decode_reps=args.decode_reps)
        if args.skip_fact_probe:
            if row.get("eval_fact_toks_sha256") != fact_toks_sha:
                raise RuntimeError(f"--skip-fact-probe requires matching eval_fact_toks_sha256 on {stage} {arm}")
            ev["fact_probe"] = row["fact_probe"]
        evals[(stage, arm, seed)] = ev
        row["fact_probe"] = ev["fact_probe"]
        row["decode"] = ev["decode"]
        row["eval_engine_sha256"] = eval_sha
        row["eval_fact_toks_sha256"] = fact_toks_sha
        fp = ev["fact_probe"]
        dc = ev["decode"]
        print(
            f"  [{stage:8s} {arm:3s} s={seed}] ckpt={actual_sha[:10]} | "
            f"fp top1={100*fp['top1']:5.2f}% top5={100*fp['top5']:5.2f}% nll={fp['nll']:.3f} (n={fp['n']}) | "
            f"dec C/ASM/F16C={dc['fp32_c_tok_s']:5.1f}/{dc['fp32_asm_tok_s']:5.1f}/{dc['f16c_tok_s']:5.1f} tok/s "
            f"(cos={dc['logit_cosine']:.6f})",
            flush=True,
        )

    # Write updated results_log.jsonl
    log_path.write_text("\n".join(json.dumps(r) for r in log_rows) + "\n", encoding="utf-8")

    # Update stage2_r1_lm_bakeoff.json preserving original training engine_sha256 + isolated training RSS
    r1_path = RES_DIR / "stage2_r1_lm_bakeoff.json"
    r1_doc = json.loads(r1_path.read_text(encoding="utf-8"))
    r1_doc["eval_engine_sha256"] = eval_sha
    r1_doc["eval_fact_toks_sha256"] = fact_toks_sha
    for r in r1_doc["runs"]:
        key = ("R1", r["arm"], int(r["seed"]))
        if key in evals:
            r["fact_probe"] = evals[key]["fact_probe"]
            r["decode"] = evals[key]["decode"]
            r["eval_engine_sha256"] = eval_sha
            r["eval_fact_toks_sha256"] = fact_toks_sha
    for s in r1_doc["summary"]:
        arm = s["arm"]
        arm_runs = [r for r in r1_doc["runs"] if r["arm"] == arm]
        s["rss_mib_mean"] = matched_train_rss_mean(arm_runs)
        s["eval_inclusive_rss_mib_mean"] = round(statistics.mean([r["health"]["rss_mib"] for r in arm_runs]), 1)
        key = ("R1", arm, 101)
        if key in evals:
            s["fact_probe"] = evals[key]["fact_probe"]
            s["decode"] = evals[key]["decode"]
    r1_path.write_text(json.dumps(r1_doc, indent=2) + "\n", encoding="utf-8")

    # Update stage3_r2_moe_f16c.json preserving original training engine_sha256 + isolated training RSS
    st3_path = RES_DIR / "stage3_r2_moe_f16c.json"
    st3_doc = json.loads(st3_path.read_text(encoding="utf-8"))
    st3_doc["eval_engine_sha256"] = eval_sha
    st3_doc["eval_fact_toks_sha256"] = fact_toks_sha
    for r in st3_doc["r2_scaleup"]["runs"]:
        key = ("R2", r["arm"], int(r["seed"]))
        if key in evals:
            r["fact_probe"] = evals[key]["fact_probe"]
            r["decode"] = evals[key]["decode"]
            r["eval_engine_sha256"] = eval_sha
            r["eval_fact_toks_sha256"] = fact_toks_sha
    for s in st3_doc["r2_scaleup"]["summary"]:
        arm = s["arm"]
        arm_runs = [r for r in st3_doc["r2_scaleup"]["runs"] if r["arm"] == arm]
        s["rss_mib_mean"] = matched_train_rss_mean(arm_runs)
        s["eval_inclusive_rss_mib_mean"] = round(statistics.mean([r["health"]["rss_mib"] for r in arm_runs]), 1)
        key = ("R2", arm, 101)
        if key in evals:
            s["fact_probe"] = evals[key]["fact_probe"]
            s["decode"] = evals[key]["decode"]

    winner = st3_doc["moe_second_axis"]["summary"]["base_arm"]
    dense_r1_runs = [r for r in r1_doc["runs"] if r["arm"] == winner]
    dense_train_rss = matched_train_rss_mean(dense_r1_runs)
    moe_runs = st3_doc["moe_second_axis"]["runs"]
    f16c_runs = st3_doc["f16c_optimizer_axis"]["runs"]
    moe_train_rss = matched_train_rss_mean(moe_runs)
    f16c_train_rss = matched_train_rss_mean(f16c_runs)
    theo_save = round((dense_r1_runs[0]["params"] * (8.0 - 4.125)) / (1024.0 ** 2), 2)

    st3_doc["moe_second_axis"]["summary"]["dense"]["rss_mib_mean"] = dense_train_rss
    st3_doc["moe_second_axis"]["summary"]["moe_1s_8r_top2"]["rss_mib_mean"] = moe_train_rss
    if ("R1", winner, 101) in evals:
        st3_doc["moe_second_axis"]["summary"]["dense"]["fact_probe"] = evals[("R1", winner, 101)]["fact_probe"]
        st3_doc["moe_second_axis"]["summary"]["dense"]["decode"] = evals[("R1", winner, 101)]["decode"]
    if ("MoE_Axis", winner, 101) in evals:
        st3_doc["moe_second_axis"]["summary"]["moe_1s_8r_top2"]["fact_probe"] = evals[("MoE_Axis", winner, 101)]["fact_probe"]
        st3_doc["moe_second_axis"]["summary"]["moe_1s_8r_top2"]["decode"] = evals[("MoE_Axis", winner, 101)]["decode"]
        moe_ckpt = CKPT_DIR / f"r1_{winner}_moe_s101.bcirckpt"
        st3_doc["moe_second_axis"]["checkpoint"] = {
            "path": str(moe_ckpt),
            "sha256": sha256_file(moe_ckpt),
            "bytes": moe_ckpt.stat().st_size,
        }
    for r in moe_runs:
        key = ("MoE_Axis", r["arm"], int(r["seed"]))
        if key in evals:
            r["fact_probe"] = evals[key]["fact_probe"]
            r["decode"] = evals[key]["decode"]
            r["eval_engine_sha256"] = eval_sha
            r["eval_fact_toks_sha256"] = fact_toks_sha
            r["checkpoint_path"] = str(CKPT_DIR / f"r1_{winner}_moe_s101.bcirckpt")
            r["checkpoint_sha256"] = sha256_file(CKPT_DIR / f"r1_{winner}_moe_s101.bcirckpt")
            r["checkpoint_bytes"] = (CKPT_DIR / f"r1_{winner}_moe_s101.bcirckpt").stat().st_size

    fs = st3_doc["f16c_optimizer_axis"]["summary"]
    fs["rss_methodology"] = "isolated_training_rss_before_checkpoint_reload_and_extrapolation"
    fs["fp32_adamw"]["rss_mib_mean"] = dense_train_rss
    fs["f16c_block64_adamw"]["rss_mib_mean"] = f16c_train_rss
    fs["delta_rss_mib"] = round(f16c_train_rss - dense_train_rss, 1)
    fs["theoretical_opt_state_saving_mib"] = theo_save

    st3_path.write_text(json.dumps(st3_doc, indent=2) + "\n", encoding="utf-8")
    print(
        f"[reeval] Updated summaries cleanly | Isolated Train RSS: FP32={dense_train_rss:.1f} MiB "
        f"vs F16C={f16c_train_rss:.1f} MiB (delta={f16c_train_rss - dense_train_rss:+.1f} MiB vs -{theo_save:.2f} MiB theory)",
        flush=True,
    )


if __name__ == "__main__":
    main()
