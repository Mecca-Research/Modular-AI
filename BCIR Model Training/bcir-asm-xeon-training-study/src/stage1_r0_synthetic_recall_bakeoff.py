#!/usr/bin/env python3
"""Stage 1 (R0): Resumable Synthetic Recall Ladder across all 10 architecture arms x 3 seeds.
Applies the exact decision rules from BCIR_architecture_bake-off_plan.PDF:
  - Runs all 10 arms (B0, B1, R1, R2, R3, H1, H2, H3, G1, W1) at ~0.73M matched
    non-embedding parameters (d=128, L=4, H=4, hd=32, V=64, B=16, T=64) x 3 seeds.
  - Resumes automatically from results/results_log.jsonl; supports --arms ... to batch
    cleanly within per-command wall-clock limits.
  - Auto-finalizes results/stage1_r0_recall.json and results/dead_ends.jsonl once all
    30 runs (10 arms x 3 seeds) are present.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import subprocess
import time
from pathlib import Path

STUDY_DIR = Path(__file__).resolve().parent.parent
RES_DIR = STUDY_DIR / "results"
BIN_PATH = Path("/home/antigravity/.cache/bcir_asm_study/bin/bcir_xeon_bakeoff")

ARMS = ["B0", "B1", "R1", "R2", "R3", "H1", "H2", "H3", "G1", "W1"]
SEEDS = [101, 202, 303]
STEPS = 400   # 400 * (B=16 * T=64 = 1024) = 409,600 tokens/run


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def run_one(arm: str, seed: int) -> dict:
    cmd = [
        str(BIN_PATH),
        "--mode", "r0",
        "--arm", arm,
        "--vocab", "64",
        "--d", "128",
        "--heads", "4",
        "--kv-heads", "2",
        "--layers", "4",
        "--match-ff-b0", "352",
        "--batch", "16",
        "--seq-len", "64",
        "--swa-win", "32",
        "--steps", str(STEPS),
        "--lr", "5e-3",
        "--wd", "0.02",
        "--seed", str(seed),
        "--threads", "2",
    ]
    out = subprocess.check_output(cmd, text=True)
    return json.loads(out)


def load_existing_r0(log_path: Path) -> dict[tuple[str, int], dict]:
    done: dict[tuple[str, int], dict] = {}
    if not log_path.exists():
        return done
    for line in log_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        r = json.loads(line)
        if r.get("stage") == "R0":
            done[(r["arm"], int(r["seed"]))] = r
    return done


def finalize(existing: dict[tuple[str, int], dict], bin_sha: str) -> None:
    dead_path = RES_DIR / "dead_ends.jsonl"
    dead_path.write_text("", encoding="utf-8")

    by_arm: dict[str, list[dict]] = {a: [existing[(a, s)] for s in SEEDS] for a in ARMS}
    all_runs = [existing[(a, s)] for a in ARMS for s in SEEDS]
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
        "engine_sha256": bin_sha,
        "config": {"d": 128, "layers": 4, "heads": 4, "kv_heads": 2, "vocab": 64, "batch": 16, "seq_len": 64, "steps": STEPS, "tokens_per_run": STEPS * 1024, "lr": 5e-3, "seeds": SEEDS},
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
    args = ap.parse_args()

    RES_DIR.mkdir(parents=True, exist_ok=True)
    log_path = RES_DIR / "results_log.jsonl"
    bin_sha = sha256_file(BIN_PATH)
    existing = load_existing_r0(log_path)
    t0 = time.time()

    print(f"[Stage 1 R0] Engine SHA={bin_sha[:16]} | Existing={len(existing)}/30 | Target arms={args.arms}")
    for arm in args.arms:
        for seed in SEEDS:
            if (arm, seed) in existing:
                print(f"  [SKIP] {arm:3s} s={seed} (already in results_log.jsonl)")
                continue
            r = run_one(arm, seed)
            r["stage"] = "R0"
            r["engine_sha256"] = bin_sha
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
