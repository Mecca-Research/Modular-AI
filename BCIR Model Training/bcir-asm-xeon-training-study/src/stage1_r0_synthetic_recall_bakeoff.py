#!/usr/bin/env python3
"""Stage 1 (R0): Resumable Synthetic Recall Ladder across all 10 architecture arms x 3 seeds.
Applies the exact decision rules from BCIR_architecture_bake-off_plan.PDF:
  - Auto-builds `bcir_xeon_bakeoff` from source via `src/build_engine.py` if missing/stale.
  - Runs all 10 arms (B0, B1, R1, R2, R3, H1, H2, H3, G1, W1) at ~0.73M matched
    non-embedding parameters (d=128, L=4, H=4, hd=32, V=64, B=16, T=64) x 3 seeds.
  - Validates exact engine_sha256 + configuration provenance on every cached run before
    skipping; refuses to mix incompatible runs or stamp false provenance unless `--fresh`
    or a separate `--log-path` is specified.
  - Auto-finalizes results/stage1_r0_recall.json and results/dead_ends.jsonl once all
    30 verified runs (10 arms x 3 seeds) are present.
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import time
from pathlib import Path

from build_engine import (
    assert_homogeneous_engine_sha,
    compute_config_fingerprint,
    ensure_engine_built,
    load_verified_runs,
    reset_stage_in_log,
)

STUDY_DIR = Path(__file__).resolve().parent.parent
RES_DIR = STUDY_DIR / "results"

ARMS = ["B0", "B1", "R1", "R2", "R3", "H1", "H2", "H3", "G1", "W1"]
SEEDS = [101, 202, 303]
STEPS = 400   # 400 * (B=16 * T=64 = 1024) = 409,600 tokens/run
R0_CONFIG = {
    "d": 128,
    "layers": 4,
    "heads": 4,
    "kv_heads": 2,
    "vocab": 64,
    "match_ff_b0": 352,
    "batch": 16,
    "seq_len": 64,
    "swa_win": 32,
    "steps": STEPS,
    "tokens_per_run": STEPS * 1024,
    "lr": 5e-3,
    "wd": 0.02,
    "seeds": SEEDS,
}


def run_one(bin_path: Path, arm: str, seed: int) -> dict:
    cmd = [
        str(bin_path),
        "--mode", "r0",
        "--arm", arm,
        "--vocab", str(R0_CONFIG["vocab"]),
        "--d", str(R0_CONFIG["d"]),
        "--heads", str(R0_CONFIG["heads"]),
        "--kv-heads", str(R0_CONFIG["kv_heads"]),
        "--layers", str(R0_CONFIG["layers"]),
        "--match-ff-b0", str(R0_CONFIG["match_ff_b0"]),
        "--batch", str(R0_CONFIG["batch"]),
        "--seq-len", str(R0_CONFIG["seq_len"]),
        "--swa-win", str(R0_CONFIG["swa_win"]),
        "--steps", str(R0_CONFIG["steps"]),
        "--lr", str(R0_CONFIG["lr"]),
        "--wd", str(R0_CONFIG["wd"]),
        "--seed", str(seed),
        "--threads", "2",
    ]
    out = subprocess.check_output(cmd, text=True)
    return json.loads(out)


def finalize(existing: dict[tuple[str, int], dict], expected_bin_sha: str) -> None:
    dead_path = RES_DIR / "dead_ends.jsonl"
    dead_path.write_text("", encoding="utf-8")

    by_arm: dict[str, list[dict]] = {a: [existing[(a, s)] for s in SEEDS] for a in ARMS}
    all_runs = [existing[(a, s)] for a in ARMS for s in SEEDS]
    verified_sha = assert_homogeneous_engine_sha(all_runs, expected_bin_sha)
    b0_non_emb = by_arm["B0"][0]["non_embed_params"]

    summary = []
    for arm in ARMS:
        runs = by_arm[arm]

        def stat(key: str) -> tuple[float, float]:
            vals = [x["acc"][key] for x in runs]
            return round(statistics.mean(vals), 4), round(statistics.stdev(vals), 4) if len(vals) > 1 else 0.0

        m_1p, s_1p = stat("kv_single")
        m_4p, s_4p = stat("kv_4pair")
        m_sw, s_sw = stat("value_swap")
        m_m8, s_m8 = stat("mqar_8")
        m_m16, s_m16 = stat("mqar_16")
        avg_recall = round((m_1p + m_4p + m_sw + m_m8 + m_m16) / 5.0, 4)
        tok_s = round(statistics.mean([x["tok_s"] for x in runs]), 1)
        non_emb = runs[0]["non_embed_params"]
        param_delta_pct = round(100.0 * (non_emb - b0_non_emb) / b0_non_emb, 2)
        summary.append({
            "arm": arm,
            "params": runs[0]["params"],
            "non_embed_params": non_emb,
            "param_delta_vs_b0_pct": param_delta_pct,
            "ff": runs[0]["ff"],
            "state_bytes_4k": runs[0]["state_bytes_4k"],
            "tok_s_mean": tok_s,
            "kv_single_mean": m_1p, "kv_single_std": s_1p,
            "kv_4pair_mean": m_4p, "kv_4pair_std": s_4p,
            "value_swap_mean": m_sw, "value_swap_std": s_sw,
            "mqar_8_mean": m_m8, "mqar_8_std": s_m8,
            "mqar_16_mean": m_m16, "mqar_16_std": s_m16,
            "overall_recall_mean": avg_recall,
            "nan_inf_total": sum(x["nan_inf"] for x in runs),
        })

    by_name = {s["arm"]: s for s in summary}
    r1_m16, r3_m16 = by_name["R1"]["mqar_16_mean"], by_name["R3"]["mqar_16_mean"]
    r1_sw, r3_sw = by_name["R1"]["value_swap_mean"], by_name["R3"]["value_swap_mean"]
    g1_4p = by_name["G1"]["kv_4pair_mean"]

    promoted = ["B0", "B1"]
    dead_ends = []
    candidates = [a for a in ARMS if a not in ("B0", "B1")]

    gate_verdicts = {
        "G1_4pair_80pct_gate": {
            "g1_kv_4pair_mean": g1_4p,
            "threshold": 0.80,
            "passed": g1_4p >= 0.80,
        },
        "R1_vs_R3_delta_rule_gate": {
            "r1_value_swap": r1_sw, "r3_value_swap": r3_sw,
            "r1_mqar_16": r1_m16, "r3_mqar_16": r3_m16,
            "delta_rule_earns_keep": (r1_sw > r3_sw + 0.02) or (r1_m16 > r3_m16 + 0.02),
        },
    }

    linear_arms = [a for a in ["R1", "R2", "R3", "G1", "W1"] if not (a == "G1" and g1_4p < 0.80)]
    if gate_verdicts["R1_vs_R3_delta_rule_gate"]["delta_rule_earns_keep"] and "R3" in linear_arms:
        linear_arms.remove("R3")
    linear_arms.sort(key=lambda a: (by_name[a]["overall_recall_mean"], by_name[a]["mqar_16_mean"]), reverse=True)
    hybrid_arms = sorted(["H1", "H2", "H3"], key=lambda a: (by_name[a]["overall_recall_mean"], by_name[a]["mqar_16_mean"]), reverse=True)

    # Promote top 2 hybrids (ensure H1 Arch-7d is included if competitive) + top 2 pure-linear survivors -> 6 arms in R1
    for a in hybrid_arms[:2]:
        if a not in promoted:
            promoted.append(a)
    if "H1" not in promoted and by_name["H1"]["overall_recall_mean"] >= 0.40:
        promoted.append("H1")
    for a in linear_arms[:2]:
        if a not in promoted and len(promoted) < 6:
            promoted.append(a)

    for a in candidates:
        if a not in promoted:
            reason = (
                f"Failed G1 4-pair 80% gate ({g1_4p:.3f} < 0.80)" if (a == "G1" and g1_4p < 0.80)
                else (f"Retired ablation: delta-rule R1 beat decay-only R3 (swap {r1_sw:.3f} vs {r3_sw:.3f}, mqar16 {r1_m16:.3f} vs {r3_m16:.3f})"
                      if (a == "R3" and gate_verdicts["R1_vs_R3_delta_rule_gate"]["delta_rule_earns_keep"])
                      else f"Outranked within family at R0 (overall={by_name[a]['overall_recall_mean']:.3f}, mqar16={by_name[a]['mqar_16_mean']:.3f})")
            )
            de = {"stage": "R0", "arm": a, "reason": reason, "metrics": by_name[a]}
            dead_ends.append(de)
            with open(dead_path, "a", encoding="utf-8") as df:
                df.write(json.dumps(de) + "\n")

    tot_elapsed = round(sum(x["elapsed_s"] for x in all_runs), 2)
    out_doc = {
        "stage": "R0",
        "engine_sha256": verified_sha,
        "config_fingerprint": compute_config_fingerprint("R0", verified_sha, R0_CONFIG),
        "config": R0_CONFIG,
        "elapsed_total_s": tot_elapsed,
        "summary": summary,
        "gate_verdicts": gate_verdicts,
        "promoted_to_r1": promoted,
        "dead_ends": [d["arm"] for d in dead_ends],
        "runs": all_runs,
    }
    (RES_DIR / "stage1_r0_recall.json").write_text(json.dumps(out_doc, indent=2), encoding="utf-8")

    print("\n=== Stage 1 (R0) Final Summary (3-seed mean, 30/30 runs complete) ===")
    for s in summary:
        tag = "PROMOTE" if s["arm"] in promoted else "RETIRE "
        print(
            f"  [{tag}] {s['arm']:3s} | dP={s['param_delta_vs_b0_pct']:+5.2f}% | {s['tok_s_mean']:7.1f} tok/s | "
            f"1p={s['kv_single_mean']:.3f} 4p={s['kv_4pair_mean']:.3f} sw={s['value_swap_mean']:.3f} "
            f"m8={s['mqar_8_mean']:.3f} m16={s['mqar_16_mean']:.3f} | avg={s['overall_recall_mean']:.3f}"
        )
    print(f"Promoted to R1: {promoted} | Retired: {[d['arm'] for d in dead_ends]} | Total compute={tot_elapsed:.1f}s")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arms", nargs="*", default=ARMS)
    ap.add_argument("--log-path", type=Path, default=RES_DIR / "results_log.jsonl")
    ap.add_argument("--fresh", action="store_true", help="Clear existing R0 entries in --log-path before running")
    ap.add_argument("--bcir-root", type=Path, default=None, help="Path to BCIR repo checkout")
    args = ap.parse_args()

    RES_DIR.mkdir(parents=True, exist_ok=True)
    log_path = args.log_path
    bin_path, bin_sha = ensure_engine_built(bcir_root=args.bcir_root)
    cfg_fp = compute_config_fingerprint("R0", bin_sha, R0_CONFIG)

    if args.fresh:
        removed = reset_stage_in_log(log_path, "R0")
        print(f"[Stage 1 R0] --fresh cleared {removed} cached R0 entries from {log_path}")

    existing = load_verified_runs(
        log_path,
        stage="R0",
        expected_engine_sha=bin_sha,
        expected_steps=R0_CONFIG["steps"],
        expected_tokens=R0_CONFIG["tokens_per_run"],
        expected_fingerprint=cfg_fp,
    )
    t0 = time.time()

    print(f"[Stage 1 R0] Engine SHA={bin_sha[:16]} | Verified cached={len(existing)}/30 | Target arms={args.arms}")
    for arm in args.arms:
        for seed in SEEDS:
            if (arm, seed) in existing:
                print(f"  [SKIP] {arm:3s} s={seed} (verified provenance match in {log_path.name})")
                continue
            r = run_one(bin_path, arm, seed)
            r["stage"] = "R0"
            r["engine_sha256"] = bin_sha
            r["config_fingerprint"] = cfg_fp
            existing[(arm, seed)] = r
            with open(log_path, "a", encoding="utf-8") as lf:
                lf.write(json.dumps(r) + "\n")
            acc = r["acc"]
            print(
                f"  {arm:3s} s={seed} | non_emb={r['non_embed_params']:,} ff={r['ff']:3d} | "
                f"{r['tok_s']:7.1f} tok/s | 1p={acc['kv_single']:.3f} 4p={acc['kv_4pair']:.3f} "
                f"sw={acc['value_swap']:.3f} m8={acc['mqar_8']:.3f} m16={acc['mqar_16']:.3f}"
            )

    print(f"[Stage 1 R0 Batch] Done in {time.time()-t0:.1f}s | Completed={len(existing)}/30")
    if all((a, s) in existing for a in ARMS for s in SEEDS):
        finalize(existing, bin_sha)


if __name__ == "__main__":
    main()
