#!/usr/bin/env python3
"""Stage 1 of the size ladder: R0 and R1 recall rungs, L1 language rung. Sequential, resumable
(a run whose JSON exists is skipped), learning rate chosen on seed 101 then seeds 202/303."""
import json, os, shutil, subprocess, sys, time
from pathlib import Path
ROOT = os.environ["BCIR_ROOT"]; HERE = Path("/home/claude/ladder"); LIB = HERE / "build2/bcir_mixer_ext.so"
OUT = HERE / "stage1"; PF = Path("/mnt/project-files/modular-ai/size-ladder-2026-12-24/stage1")
LOG = OUT / "queue.log"
def log(msg):
    line = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) + " " + msg
    print(line, flush=True); OUT.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a") as f: f.write(line + "\n")
    PF.mkdir(parents=True, exist_ok=True); shutil.copy(LOG, PF / "queue.log")
def recall(rung, arm, seed, lr):
    d = OUT / f"{rung}" / f"lr{lr}"; d.mkdir(parents=True, exist_ok=True)
    js = d / f"{arm}_s{seed}.json"
    if not js.exists():
        log(f"start {rung} {arm} s{seed} lr{lr}")
        r = subprocess.run([sys.executable, f"{ROOT}/tools/models/bakeoff_r0/r0_run.py", "--arm", arm, "--seed", str(seed),
             "--lr", str(lr), "--rung", rung, "--data", str(HERE / "data/bake"), "--lib", str(LIB), "--out", str(d)],
             capture_output=True, text=True)
        (d / f"{arm}_s{seed}.log").write_text(r.stdout + r.stderr)
        log(f"end {rung} {arm} s{seed} lr{lr} rc{r.returncode} {r.stdout.strip().splitlines()[-1] if r.stdout.strip() else r.stderr[-300:]}")
    pd = PF / rung / f"lr{lr}"; pd.mkdir(parents=True, exist_ok=True)
    for f in (js, d / f"{arm}_s{seed}.log", d / f"{arm}_s{seed}.layout.json"):
        if f.exists(): shutil.copy(f, pd / f.name)
    if seed == 101 and (d / f"{arm}_s{seed}.weights").exists(): shutil.copy(d / f"{arm}_s{seed}.weights", pd)
    return json.loads(js.read_text()) if js.exists() else None
def lm(arm, seed, lr):
    d = OUT / "L1"; d.mkdir(parents=True, exist_ok=True)
    name = f"{arm}_s{seed}_lr{lr}"
    js = d / f"{name}.json"
    if not js.exists():
        log(f"start L1 {arm} s{seed} lr{lr}")
        r = subprocess.run([sys.executable, f"{ROOT}/tools/models/bakeoff_r1/r1_run.py", "--arm", arm, "--seed", str(seed),
             "--lr", str(lr), "--data", str(HERE / "data/nowiki"), "--lib", str(LIB), "--out", str(d)], capture_output=True, text=True)
        (d / f"{name}.log").write_text(r.stdout + r.stderr)
        log(f"end L1 {arm} s{seed} lr{lr} rc{r.returncode} {r.stdout.strip().splitlines()[-1] if r.stdout.strip() else r.stderr[-300:]}")
    pd = PF / "L1"; pd.mkdir(parents=True, exist_ok=True)
    for f in (js, d / f"{name}.log"):
        if f.exists(): shutil.copy(f, pd / f.name)
    if seed == 101 and (d / f"{name}.weights").exists(): shutil.copy(d / f"{name}.weights", pd)
    return json.loads(js.read_text()) if js.exists() else None
# A rate at the top of the sweep gets one more point above it (doubling), as R1-lite did.
def best_recall(rung, arm, lrs):
    lrs = list(lrs)
    while True:
        rs = [(recall(rung, arm, 101, lr), lr) for lr in lrs]
        ok = [(r["final_loss_last200"], lr) for r, lr in rs if r and r.get("final_loss_last200") == r.get("final_loss_last200")]
        if not ok: return lrs[len(lrs) // 2]
        best = min(ok)[1]
        if best != lrs[-1] or len(lrs) > 3: return best
        lrs.append(round(lrs[-1] * 2, 6))
def best_lm(arm, lrs):
    lrs = list(lrs)
    while True:
        rs = [(lm(arm, 101, lr), lr) for lr in lrs]
        ok = [(r["dev"]["pooled"], lr) for r, lr in rs if r and "dev" in r]
        if not ok: return lrs[1]
        best = min(ok)[1]
        if best != lrs[-1] or len(lrs) > 3: return best
        lrs.append(round(lrs[-1] * 2, 6))
if __name__ == "__main__":
    RLR = [0.00025, 0.0005, 0.001]; LLR = [0.001, 0.002, 0.004]
    chosen = {}
    # R0: the wedge arms (B0, A2, MH11 at R0 are the Dec 20-24 records; B0 s101 reproduced bit for bit)
    chosen["R0/WG11"] = best_recall("R0", "WG11", RLR)
    recall("R0", "WG11a", 101, 0.0005); recall("R0", "W4", 101, 0.0005)
    for s in (202, 303): recall("R0", "WG11", s, chosen["R0/WG11"])
    # L1 regression, then the L1 sweep
    lm("B0", 101, 0.002)
    for arm in ("WG11", "MH11"): chosen[f"L1/{arm}"] = best_lm(arm, LLR)
    # R1 sweep
    for arm in ("B0", "MH11", "WG11"): chosen[f"R1/{arm}"] = best_recall("R1", arm, RLR)
    log("chosen " + json.dumps(chosen)); (PF / "chosen.json").write_text(json.dumps(chosen, indent=1))
    for arm in ("WG11", "MH11"):
        for s in (202, 303): lm(arm, s, chosen[f"L1/{arm}"])
    for arm in ("B0", "MH11", "WG11"):
        for s in (202, 303): recall("R1", arm, s, chosen[f"R1/{arm}"])
    log("stage1 done")
