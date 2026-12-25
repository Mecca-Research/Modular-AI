#!/usr/bin/env python3
"""A6 at 4.4M (asked for 2026-12-25): our reading of the Gemini arm A6_MPK32_WideGQA (MPK with 32 slots
alternating with one-key-value-group GQA) beside K1's pick (K1mh11h8) and B0/MH11 from stage 1, on the R1
recall rung and the L1 language rung, 3 seeds. Holds the host (the `hold` file) so the stage 2 driver
waits between its runs; resumable (a run whose JSON exists is skipped; runs checkpoint every 20 minutes).

Recall: lr 5e-4, the rate stage 1 chose for MH11 at R1 (K1 used the same family rule).
Language: 2 points on seed 101 (MH11's L1 best 2e-3 and half of it), one more above if the best is the
top point, at most 3, then seeds 202 and 303 at the chosen rate; same for K1mh11h8.
"""
import json, os, shutil, subprocess, sys, time
from pathlib import Path

ROOT = "/home/claude/binary-correspondence-intermediate-representation"
HERE = Path("/home/claude/ladder"); LIB = HERE / "build2/bcir_mixer_ext.so"
OUT = HERE / "a6"; PF = Path("/mnt/project-files/modular-ai/size-ladder-2026-12-24/a6")
CK = HERE / "ckpt_a6"; LOG = OUT / "queue.log"; HOLD = HERE / "hold"
ENV = {**os.environ, "BCIR_ROOT": ROOT}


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
    d = OUT / "R1" / f"lr{lr}"; d.mkdir(parents=True, exist_ok=True)
    js = d / f"{arm}_s{seed}.json"
    if not js.exists():
        log(f"start R1 {arm} s{seed} lr{lr}")
        r = subprocess.run([sys.executable, f"{ROOT}/tools/models/bakeoff_r0/r0_run.py", "--arm", arm,
                            "--seed", str(seed), "--lr", str(lr), "--rung", "R1", "--data", str(HERE / "data/bake"),
                            "--lib", str(LIB), "--out", str(d), "--ckpt-dir", str(CK / "R1" / f"lr{lr}")],
                           capture_output=True, text=True, env=ENV)
        with open(d / f"{arm}_s{seed}.log", "a") as f: f.write(r.stdout + r.stderr)
        log(f"end R1 {arm} s{seed} lr{lr} rc{r.returncode} {last_line(r)}")
    copy_out((js, d / f"{arm}_s{seed}.log", d / f"{arm}_s{seed}.layout.json"), f"R1/lr{lr}")
    return json.loads(js.read_text()) if js.exists() else None


def lm(arm, seed, lr):
    d = OUT / "L1"; d.mkdir(parents=True, exist_ok=True)
    name = f"{arm}_s{seed}_lr{lr:g}"
    js = d / f"{name}.json"
    if not js.exists():
        log(f"start L1 {arm} s{seed} lr{lr}")
        r = subprocess.run([sys.executable, f"{ROOT}/tools/models/bakeoff_r1/r1_run.py", "--arm", arm,
                            "--seed", str(seed), "--lr", str(lr), "--rung", "L1",
                            "--data", str(HERE / "data/nowiki"), "--lib", str(LIB), "--out", str(d),
                            "--ckpt-dir", str(CK / "L1")],
                           capture_output=True, text=True, env=ENV)
        with open(d / f"{name}.log", "a") as f: f.write(r.stdout + r.stderr)
        log(f"end L1 {arm} s{seed} lr{lr} rc{r.returncode} {last_line(r)}")
    copy_out((js, d / f"{name}.log"), "L1")
    return json.loads(js.read_text()) if js.exists() else None


def sweep(arm, lrs):
    lrs = sorted(lrs)
    while True:
        ok = [(r["dev"]["pooled"], lr) for lr in lrs if (r := lm(arm, 101, lr)) and "dev" in r]
        if not ok: return lrs[-1]
        best = min(ok)[1]
        if best != lrs[-1] or len(lrs) >= 3: return best
        lrs.append(round(lrs[-1] * 2, 6))


if __name__ == "__main__":
    HOLD.write_text("a6\n")
    try:
        while subprocess.run(["pgrep", "-f", "bakeoff_r[01]/r[01]_run.py"], capture_output=True).returncode == 0:
            time.sleep(30)  # let the stage 2 run in flight finish first
        log("a6 start")
        for seed in (101, 202, 303):
            recall("A6", seed, 0.0005)
        chosen = {f"L1/{arm}": sweep(arm, [0.001, 0.002]) for arm in ("A6", "K1mh11h8")}
        log("chosen " + json.dumps(chosen)); (PF / "chosen.json").write_text(json.dumps(chosen, indent=1))
        for arm in ("A6", "K1mh11h8"):
            for seed in (202, 303):
                lm(arm, seed, chosen[f"L1/{arm}"])
        log("a6 done")
    finally:
        if (OUT / "queue.log").exists() and "a6 done" in (OUT / "queue.log").read_text():
            HOLD.unlink(missing_ok=True)
