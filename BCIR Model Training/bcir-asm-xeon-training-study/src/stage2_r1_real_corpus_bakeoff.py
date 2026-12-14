#!/usr/bin/env python3
"""Stage 2 (R1): Resumable Real BPE-8192 Language Modeling Bake-Off (Promoted Arms + B0 + B1).
Implements BCIR_architecture_bake-off_plan.PDF R1 protocol on 2-core Haswell-EP:
  - Haswell-optimal ~5.1M params (L=8, d=192, H=6, H_kv=3, hd=32, V=8192, exact 2x 3:1 blocks)
  - Non-embedding parameters matched within +-2% across every arm.
  - Per-arm 3-point LR sweep (1e-3, 2e-3, 3.5e-3) at 40 steps persisted in results/r1_lr_sweeps.json.
  - 3-seed training (101, 202, 303) x 200 steps (204,800 tokens/run) on frozen BPE-8192 shards.
  - Resumable from results/results_log.jsonl; supports --sweep, --arms, --seeds to stay well
    under per-command wall-clock limits. Auto-finalizes results/stage2_r1_lm_bakeoff.json!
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
SRC_DIR = STUDY_DIR / "src"
RES_DIR = STUDY_DIR / "results"
CACHE_DIR = Path("/home/antigravity/.cache/bcir_asm_study")
BIN_PATH = CACHE_DIR / "bin/bcir_xeon_bakeoff"
SHARD_DIR = CACHE_DIR / "shards"
CKPT_DIR = CACHE_DIR / "checkpoints"
BCIR_C = Path("/home/antigravity/Mecca-Research/Binary-Correspondence-Intermediate-Representation/runtime/c")

LRS = [1e-3, 2e-3, 3.5e-3]
SWEEP_STEPS = 40
TRAIN_STEPS = 160
SEEDS = [101, 202, 303]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def ensure_fact_probe_tokens() -> Path:
    tok_out = SHARD_DIR / "fact_probe_toks.txt"
    if tok_out.exists() and tok_out.stat().st_size > 0:
        return tok_out
    tsv_tmp = SHARD_DIR / "fact_probe.tsv"
    tool_bin = CACHE_DIR / "bin/tokenize_fact_probe"
    if not tool_bin.exists():
        subprocess.check_call([
            "gcc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
            f"-I{BCIR_C}",
            str(SRC_DIR / "tokenize_fact_probe.c"),
            str(BCIR_C / "bcir_bpe.c"),
            str(BCIR_C / "bcir_jer.c"),
            str(BCIR_C / "bcir_sha256.c"),
            str(BCIR_C / "bcir_runtime.c"),
            "-o", str(tool_bin),
        ])
    fp = json.loads((RES_DIR / "fact_probe.json").read_text(encoding="utf-8"))
    lines = []
    for item in fp["prompts"]:
        p = item["prefix"].replace("\t", " ").replace("\n", " ")
        t = item["target"].replace("\t", " ").replace("\n", " ")
        lines.append(f"{p}\t{t}\n")
    tsv_tmp.write_text("".join(lines), encoding="utf-8")
    out = subprocess.check_output([
        str(tool_bin),
        str(RES_DIR / "bpe8192_tokenizer.json"),
        str(tsv_tmp),
        str(tok_out),
    ], text=True).strip()
    print(f"[Stage 2 R1] Fact probe tokenized via bcir_bpe.c: {out}")
    return tok_out


def run_lm(arm: str, lr: float, steps: int, seed: int, bpt_gen: float, bpt_tech: float,
           ckpt_path: Path | None = None, fact_toks: Path | None = None,
           eval_extrap: bool = False, bench_decode: bool = False) -> dict:
    cmd = [
        str(BIN_PATH),
        "--mode", "lm",
        "--arm", arm,
        "--vocab", "8192",
        "--d", "192",
        "--heads", "6",
        "--kv-heads", "3",
        "--layers", "8",
        "--match-ff-b0", "512",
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


def load_existing_r1(log_path: Path) -> dict[tuple[str, int], dict]:
    done: dict[tuple[str, int], dict] = {}
    if not log_path.exists():
        return done
    for line in log_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        r = json.loads(line)
        if r.get("stage") == "R1":
            done[(r["arm"], int(r["seed"]))] = r
    return done


def finalize(arms: list[str], existing: dict[tuple[str, int], dict],
             sweep_doc: dict, bin_sha: str, bpt_gen: float, bpt_tech: float) -> None:
    best_lr = sweep_doc["best_lr"]
    lr_sweeps = sweep_doc["lr_sweeps"]
    by_arm = {a: [existing[(a, s)] for s in SEEDS] for a in arms}
    all_runs = [existing[(a, s)] for a in arms for s in SEEDS]
    b0_non_emb = by_arm["B0"][0]["non_embed_params"]

    summary = []
    ckpt_digests = {}
    for arm in arms:
        runs = by_arm[arm]
        s0 = runs[0]
        if "checkpoint_sha256" in s0:
            ckpt_digests[arm] = {
                "path": s0["checkpoint_path"],
                "sha256": s0["checkpoint_sha256"],
                "bytes": s0["checkpoint_bytes"],
            }
        vg = [x["val_general_bpb"] for x in runs]
        vt = [x["val_tech_bpb"] for x in runs]
        ts = [x["train_tok_s"] for x in runs]
        summary.append({
            "arm": arm,
            "best_lr": best_lr[arm],
            "params": s0["params"],
            "non_embed_params": s0["non_embed_params"],
            "param_delta_vs_b0_pct": round(100.0 * (s0["non_embed_params"] - b0_non_emb) / b0_non_emb, 2),
            "ff": s0["ff"],
            "train_tok_s_mean": round(statistics.mean(ts), 1),
            "train_tok_s_std": round(statistics.stdev(ts), 1) if len(ts) > 1 else 0.0,
            "val_general_bpb_mean": round(statistics.mean(vg), 5),
            "val_general_bpb_std": round(statistics.stdev(vg), 5) if len(vg) > 1 else 0.0,
            "val_tech_bpb_mean": round(statistics.mean(vt), 5),
            "val_tech_bpb_std": round(statistics.stdev(vt), 5) if len(vt) > 1 else 0.0,
            "extrap_1x_nll": s0["val_general_nll"],
            "extrap_2x_nll": s0["extrap_2x_nll"],
            "extrap_4x_nll": s0["extrap_4x_nll"],
            "fact_probe": s0["fact_probe"],
            "decode": s0["decode"],
            "state_bytes_4k": s0["health"]["state_bytes_4k"],
            "rss_mib_mean": round(statistics.mean([x["health"]["rss_mib"] for x in runs]), 1),
            "nan_inf_total": sum(x["health"]["nan_inf"] for x in runs),
        })

    non_base = [s for s in summary if s["arm"] not in ("B0", "B1")]
    r1_winner = min(non_base, key=lambda x: x["val_general_bpb_mean"])["arm"] if non_base else "B1"
    best_overall = min(summary, key=lambda x: x["val_general_bpb_mean"])["arm"]
    promoted_to_r2 = ["B0", "B1"]
    if r1_winner not in promoted_to_r2:
        promoted_to_r2.append(r1_winner)

    tot_wall = round(sum(x["train_wall_s"] for x in all_runs), 2)
    out_doc = {
        "stage": "R1",
        "engine_sha256": bin_sha,
        "config": {
            "d": 192, "layers": 8, "heads": 6, "kv_heads": 3, "hd": 32, "vocab": 8192,
            "match_ff_b0": 512, "batch": 4, "seq_len": 256, "steps": TRAIN_STEPS,
            "tokens_per_run": TRAIN_STEPS * 1024, "seeds": SEEDS,
            "bpt_general": bpt_gen, "bpt_tech": bpt_tech,
        },
        "elapsed_total_s": tot_wall,
        "lr_sweeps": lr_sweeps,
        "best_lr": best_lr,
        "summary": summary,
        "r1_best_non_baseline": r1_winner,
        "r1_best_overall": best_overall,
        "promoted_to_r2": promoted_to_r2,
        "checkpoints": ckpt_digests,
        "runs": all_runs,
    }
    (RES_DIR / "stage2_r1_lm_bakeoff.json").write_text(json.dumps(out_doc, indent=2), encoding="utf-8")

    print("\n=== Stage 2 (R1) Final Summary (3-seed mean, ~5.1M params, BPE-8192) ===")
    for s in sorted(summary, key=lambda x: x["val_general_bpb_mean"]):
        d = s["decode"]
        print(
            f"  {s['arm']:3s} | lr={s['best_lr']:.1e} | dP={s['param_delta_vs_b0_pct']:+5.2f}% | "
            f"gen_bpb={s['val_general_bpb_mean']:.4f}+/-{s['val_general_bpb_std']:.4f} | "
            f"tech_bpb={s['val_tech_bpb_mean']:.4f} | {s['train_tok_s_mean']:6.1f} tok/s | "
            f"dec C/ASM/F16C={d['fp32_c_tok_s']:.1f}/{d['fp32_asm_tok_s']:.1f}/{d['f16c_tok_s']:.1f} | "
            f"4K_state={s['state_bytes_4k']/1024:.0f} KiB"
        )
    print(f"Best non-baseline: {r1_winner} | Best overall: {best_overall} | Promoted to R2: {promoted_to_r2}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sweep", action="store_true", help="Run per-arm 3-point LR sweep only")
    ap.add_argument("--arms", nargs="*", default=None)
    ap.add_argument("--seeds", nargs="*", type=int, default=SEEDS)
    args = ap.parse_args()

    CKPT_DIR.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    bin_sha = sha256_file(BIN_PATH)
    manifest = json.loads((RES_DIR / "data_manifest.json").read_text(encoding="utf-8"))
    bpt_gen = float(manifest["bpe"]["val_general"]["bytes_per_token"])
    bpt_tech = float(manifest["bpe"]["val_tech"]["bytes_per_token"])
    r0 = json.loads((RES_DIR / "stage1_r0_recall.json").read_text(encoding="utf-8"))
    all_arms: list[str] = r0["promoted_to_r1"]
    target_arms = args.arms if args.arms else all_arms
    fact_toks = ensure_fact_probe_tokens()

    sweep_path = RES_DIR / "r1_lr_sweeps.json"
    sweep_doc = json.loads(sweep_path.read_text(encoding="utf-8")) if sweep_path.exists() else {"lr_sweeps": {}, "best_lr": {}}

    if args.sweep:
        print(f"[Stage 2 R1 LR Sweep] Target arms={target_arms} | LRs={LRS} x {SWEEP_STEPS} steps")
        for arm in target_arms:
            if arm in sweep_doc["best_lr"]:
                print(f"  [SKIP LR sweep] {arm:3s} => best={sweep_doc['best_lr'][arm]:.1e}")
                continue
            rows = []
            best_val, best_l = 1e9, LRS[1]
            for lr in LRS:
                res = run_lm(arm, lr, SWEEP_STEPS, 101, bpt_gen, bpt_tech)
                rows.append({"lr": lr, "val_general_bpb": res["val_general_bpb"], "val_general_nll": res["val_general_nll"], "train_tok_s": res["train_tok_s"]})
                if res["val_general_bpb"] < best_val:
                    best_val, best_l = res["val_general_bpb"], lr
            sweep_doc["lr_sweeps"][arm] = rows
            sweep_doc["best_lr"][arm] = best_l
            sweep_path.write_text(json.dumps(sweep_doc, indent=2), encoding="utf-8")
            print(f"  [LR sweep] {arm:3s}: " + " | ".join(f"{x['lr']:.1e}->{x['val_general_bpb']:.4f}" for x in rows) + f" => best={best_l:.1e}")
        print(f"[Stage 2 LR Sweep] Done in {time.time()-t0:.1f}s")
        return

    log_path = RES_DIR / "results_log.jsonl"
    existing = load_existing_r1(log_path)
    print(f"[Stage 2 R1 Train] Engine SHA={bin_sha[:16]} | Existing={len(existing)}/{len(all_arms)*len(SEEDS)} | Target={target_arms} seeds={args.seeds}")
    for arm in target_arms:
        lr = float(sweep_doc["best_lr"][arm])
        for seed in args.seeds:
            if (arm, seed) in existing:
                print(f"  [SKIP] {arm:3s} s={seed}")
                continue
            is_s0 = (seed == SEEDS[0])
            ck = (CKPT_DIR / f"r1_{arm}_s{seed}.bcirckpt") if is_s0 else None
            r = run_lm(
                arm, lr, TRAIN_STEPS, seed, bpt_gen, bpt_tech,
                ckpt_path=ck,
                fact_toks=fact_toks if is_s0 else None,
                eval_extrap=is_s0,
                bench_decode=is_s0,
            )
            r["stage"] = "R1"
            r["engine_sha256"] = bin_sha
            if ck is not None and ck.exists():
                r["checkpoint_path"] = str(ck)
                r["checkpoint_sha256"] = sha256_file(ck)
                r["checkpoint_bytes"] = ck.stat().st_size
            existing[(arm, seed)] = r
            with open(log_path, "a", encoding="utf-8") as lf:
                lf.write(json.dumps(r) + "\n")
            dec = r["decode"]
            extra = (f" | 2x={r['extrap_2x_nll']:.3f} 4x={r['extrap_4x_nll']:.3f} "
                     f"| fp1={r['fact_probe']['top1']:.3f} fp5={r['fact_probe']['top5']:.3f} "
                     f"| dec C/ASM/F16C={dec['fp32_c_tok_s']:.1f}/{dec['fp32_asm_tok_s']:.1f}/{dec['f16c_tok_s']:.1f} (cos={dec['logit_cosine']:.5f})") if is_s0 else ""
            print(
                f"  [R1] {arm:3s} s={seed} lr={lr:.1e} | P={r['params']:,} | {r['train_tok_s']:6.1f} tok/s | "
                f"gen_bpb={r['val_general_bpb']:.4f} tech_bpb={r['val_tech_bpb']:.4f}{extra}"
            )

    print(f"[Stage 2 R1 Batch] Done in {time.time()-t0:.1f}s | Completed={len(existing)}/{len(all_arms)*len(SEEDS)}")
    if all((a, s) in existing for a in all_arms for s in SEEDS):
        finalize(all_arms, existing, sweep_doc, bin_sha, bpt_gen, bpt_tech)


if __name__ == "__main__":
    main()
