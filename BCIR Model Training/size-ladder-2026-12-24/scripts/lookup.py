#!/usr/bin/env python3
"""Second-lookup track (asked for 2026-12-26): the cheapest way to get the second lookup step that
recall by copying needs (one step tags the previous token, a second attention step looks it up).

R0 (0.8M, 4 layers) first, 3 seeds at lr 5e-4 (K1's rate), all arms at B0's non-embedding count:
  one GQA layer after cheap layers: M31 (MPK x3), MWMG (MPK, wedge, MPK), W31 (wedge x3),
  each also with Canon-A (a causal 4-tap convolution, a learned token shift): M31c, MWMGc, W31c;
  two attention layers with the first windowed to 32 tokens: MSMG;
  two attention layers for reference at this size: A6 (one key group, MPK 32) and MGWG (MPK, GQA,
  wedge, GQA). B0, MH11 and the K1 shapes at R0 are already on record.
Then the arms that hold two-attention recall at R0 and cost less decode memory than MH11 go to R1
(4.4M, 3 seeds); the cheapest of those that still holds there goes to L1 for BPB (two rates on seed
101, then seeds 202 and 303).

Holds the host with `hold_lookup` while it runs (a6.py waits for it; stage2 waits for a6's `hold`).
Resumable: a run whose JSON exists is skipped.
"""
import json, os, shutil, subprocess, sys, time
from pathlib import Path

ROOT = "/home/claude/binary-correspondence-intermediate-representation"
HERE = Path("/home/claude/ladder"); LIB = HERE / "build2/bcir_mixer_ext.so"
OUT = HERE / "lookup"; PF = Path("/mnt/project-files/modular-ai/size-ladder-2026-12-24/lookup")
CK = HERE / "ckpt_lookup"; LOG = OUT / "queue.log"; HOLD = HERE / "hold_lookup"
ENV = {**os.environ, "BCIR_ROOT": ROOT}
R0_ARMS = ["M31", "MWMG", "W31", "M31c", "MWMGc", "W31c", "MSMG", "A6", "MGWG"]
SEEDS = (101, 202, 303)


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


def recall(rung, arm, seed, lr):
    d = OUT / rung / f"lr{lr}"; d.mkdir(parents=True, exist_ok=True)
    js = d / f"{arm}_s{seed}.json"
    if not js.exists():
        log(f"start {rung} {arm} s{seed} lr{lr}")
        r = subprocess.run([sys.executable, f"{ROOT}/tools/models/bakeoff_r0/r0_run.py", "--arm", arm,
                            "--seed", str(seed), "--lr", str(lr), "--rung", rung, "--data", str(HERE / "data/bake"),
                            "--lib", str(LIB), "--out", str(d), "--ckpt-dir", str(CK / rung / f"lr{lr}")],
                           capture_output=True, text=True, env=ENV)
        with open(d / f"{arm}_s{seed}.log", "a") as f: f.write(r.stdout + r.stderr)
        log(f"end {rung} {arm} s{seed} lr{lr} rc{r.returncode} {last_line(r)}")
    copy_out((js, d / f"{arm}_s{seed}.log", d / f"{arm}_s{seed}.layout.json"), f"{rung}/lr{lr}")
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


def mean(xs): return sum(xs) / len(xs)


def summary(rung, arms, lr):
    out = {}
    for arm in arms:
        rs = [r for s in SEEDS if (r := recall(rung, arm, s, lr))]
        if not rs: continue
        g = lambda k: mean([r["eval"][k]["acc"] for r in rs])
        out[arm] = dict(kv1=g("kv1_T256"), kv2=g("kv2_T256"), mqar16=g("mqar16_T256"), ordered=g("ordered_T256"), n=len(rs))
    return out


if __name__ == "__main__":
    HOLD.write_text("lookup\n")
    try:
        while subprocess.run(["pgrep", "-f", "bakeoff_r[01]/r[01]_run.py"], capture_output=True).returncode == 0:
            time.sleep(20)  # let the run in flight finish first
        log("lookup start")
        for seed in SEEDS:
            for arm in R0_ARMS:
                recall("R0", arm, seed, 0.0005)
        r0 = summary("R0", R0_ARMS, 0.0005)
        log("lookup R0 summary " + json.dumps({a: {k: round(v, 4) for k, v in d.items()} for a, d in r0.items()}))
        (PF / "r0_summary.json").write_text(json.dumps(r0, indent=1))
        log("lookup R0 done")
    finally:
        HOLD.unlink(missing_ok=True)
