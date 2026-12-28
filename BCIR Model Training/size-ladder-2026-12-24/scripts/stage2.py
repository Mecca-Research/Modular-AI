#!/usr/bin/env python3
"""Stage 2 of the size ladder (asked for 2026-12-25 after stage 1): the three-way mix MGWG (MPK, GQA,
wedge, GQA) against B0, MH11 and WG11 at 13.3M non-embedding parameters: recall rung R2 (60M tokens of
the synthetic recall stream) and language rung L2 (60M tokens, about 2.5 passes of the curated mix).

Sequential and resumable: a run whose JSON exists is skipped, and every run checkpoints every 20 minutes
so a restarted container loses at most that much. Waits for K1 to finish (one run at a time on 4 cores).
Learning rates: 2 points per arm on seed 101 (the plan's rule: the stage 1 best and half of it; for the
mix, MH11's and WG11's stage 1 bests), one more point above when the best is the top point, at most 3;
then seeds 202 and 303 at the chosen rate. Recall picks by final training loss, language by dev BPB.
"""
import json, os, shutil, subprocess, sys, time
from pathlib import Path

ROOT = "/home/claude/binary-correspondence-intermediate-representation"  # runners with R2/L2 + resume
HERE = Path("/home/claude/ladder"); LIB = HERE / "build2/bcir_mixer_ext.so"
OUT = HERE / "stage2"; PF = Path("/mnt/project-files/modular-ai/size-ladder-2026-12-24/stage2")
CK = HERE / "ckpt2"; LOG = OUT / "queue.log"
ENV = {**os.environ, "BCIR_ROOT": ROOT}
TOKENS = 60_000_000
ARMS = ("MGWG", "B0", "MH11", "WG11")
RLR = {"B0": [0.00025, 0.0005], "MH11": [0.00025, 0.0005], "WG11": [0.0005, 0.001], "MGWG": [0.0005, 0.001]}
LLR = {"B0": [0.001, 0.002], "MH11": [0.001, 0.002], "WG11": [0.002, 0.004], "MGWG": [0.002, 0.004]}


HOLD = HERE / "hold"  # another driver (a6.py) holds the host while this file exists


def wait_turn():
    """Start a run only when no other driver holds the host and no other run is training."""
    while HOLD.exists() or subprocess.run(["pgrep", "-f", "bakeoff_r[01]/r[01]_run.py"],
                                          capture_output=True).returncode == 0:
        time.sleep(30)


def log(msg):
    line = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) + " " + msg
    print(line, flush=True); OUT.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a") as f: f.write(line + "\n")
    PF.mkdir(parents=True, exist_ok=True); shutil.copy(LOG, PF / "queue.log")


def last_line(r):
    return r.stdout.strip().splitlines()[-1] if r.stdout.strip() else r.stderr[-300:]


def copy_out(files, sub):
    pd = PF / sub; pd.mkdir(parents=True, exist_ok=True)
    for f in files:
        if f.exists(): shutil.copy(f, pd / f.name)


def recall(arm, seed, lr):
    d = OUT / "R2" / f"lr{lr}"; d.mkdir(parents=True, exist_ok=True)
    js = d / f"{arm}_s{seed}.json"
    if not js.exists():
        wait_turn()
    if not js.exists():
        log(f"start R2 {arm} s{seed} lr{lr}")
        r = subprocess.run([sys.executable, f"{ROOT}/tools/models/bakeoff_r0/r0_run.py", "--arm", arm,
                            "--seed", str(seed), "--lr", str(lr), "--rung", "R2", "--data", str(HERE / "data/bake"),
                            "--lib", str(LIB), "--out", str(d), "--ckpt-dir", str(CK / "R2" / f"lr{lr}"), "--ckpt-every-s", "300"],
                           capture_output=True, text=True, env=ENV)
        with open(d / f"{arm}_s{seed}.log", "a") as f: f.write(r.stdout + r.stderr)
        log(f"end R2 {arm} s{seed} lr{lr} rc{r.returncode} {last_line(r)}")
    copy_out((js, d / f"{arm}_s{seed}.log", d / f"{arm}_s{seed}.layout.json"), f"R2/lr{lr}")
    return json.loads(js.read_text()) if js.exists() else None


def lm(arm, seed, lr):
    d = OUT / "L2"; d.mkdir(parents=True, exist_ok=True)
    name = f"{arm}_s{seed}_lr{lr:g}"
    js = d / f"{name}.json"
    if not js.exists():
        wait_turn()
    if not js.exists():
        log(f"start L2 {arm} s{seed} lr{lr}")
        r = subprocess.run([sys.executable, f"{ROOT}/tools/models/bakeoff_r1/r1_run.py", "--arm", arm,
                            "--seed", str(seed), "--lr", str(lr), "--rung", "L2", "--tokens", str(TOKENS),
                            "--data", str(HERE / "data/nowiki"), "--lib", str(LIB), "--out", str(d),
                            "--ckpt-dir", str(CK / "L2"), "--ckpt-every-s", "300"],
                           capture_output=True, text=True, env=ENV)
        with open(d / f"{name}.log", "a") as f: f.write(r.stdout + r.stderr)
        log(f"end L2 {arm} s{seed} lr{lr} rc{r.returncode} {last_line(r)}")
    copy_out((js, d / f"{name}.log"), "L2")
    return json.loads(js.read_text()) if js.exists() else None


def sweep(run, arm, lrs, score):
    lrs = sorted(lrs)
    while True:
        ok = [(score(r), lr) for lr in lrs if (r := run(arm, 101, lr)) and score(r) == score(r)]
        if not ok: return lrs[-1]
        best = min(ok)[1]
        if best != lrs[-1] or len(lrs) >= 3: return best
        lrs.append(round(lrs[-1] * 2, 6))


if __name__ == "__main__":
    k1 = HERE / "k1/queue.log"
    while "K1 done" not in (k1.read_text() if k1.exists() else ""):
        time.sleep(60)
    log("stage2 start")
    chosen = {}
    for arm in ARMS:
        chosen[f"R2/{arm}"] = sweep(recall, arm, RLR[arm], lambda r: r["final_loss_last200"])
    for arm in ARMS:
        chosen[f"L2/{arm}"] = sweep(lm, arm, LLR[arm], lambda r: r["dev"]["pooled"])
    log("chosen " + json.dumps(chosen)); (PF / "chosen.json").write_text(json.dumps(chosen, indent=1))
    for seed in (202, 303):
        for arm in ARMS:
            recall(arm, seed, chosen[f"R2/{arm}"])
        for arm in ARMS:
            lm(arm, seed, chosen[f"L2/{arm}"])
    log("stage2 done")
