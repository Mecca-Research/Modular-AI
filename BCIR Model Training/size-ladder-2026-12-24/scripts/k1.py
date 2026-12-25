#!/usr/bin/env python3
"""Key-value track K1: cache shapes at R0 (3 seeds, lr 5e-4, R0's rate), then the best four at R1 with
the learning rate stage 1 chose for the same family. Waits for stage 1 to finish first."""
import json, os, sys, time
from pathlib import Path
sys.path.insert(0, "/home/claude/ladder/scripts")
import stage1 as S
S.OUT = Path("/home/claude/ladder/k1"); S.PF = Path("/mnt/project-files/modular-ai/size-ladder-2026-12-24/k1")
S.LOG = S.OUT / "queue.log"
ARMS = ["K1mqa", "K1mha", "K1h8g2", "K1h8g1", "K1h2g1", "K1mla50", "K1mla25", "K1mlaNoPE", "K1mlaR8",
        "K1mlaR25", "K1m31", "K1mggm", "K1mh11g4", "K1mh11h8"]
STATE_KIB = {"K1mqa": 4096, "K1mha": 16384, "K1h8g2": 4096, "K1h8g1": 2048, "K1h2g1": 8192, "K1mla50": 5120,
             "K1mla25": 3072, "K1mlaNoPE": 4096, "K1mlaR8": 4352, "K1mlaR25": 4608, "K1m31": 2099,
             "K1mggm": 4130, "K1mh11g4": 8226, "K1mh11h8": 2084}
B0_KV1, B0_MQ16 = 0.517, 0.052  # R0 B0, 3 seeds (2026-12-20/23 records; seed 101 reproduced today)
def mean(xs): return sum(xs) / len(xs)
if __name__ == "__main__":
    s1 = Path("/home/claude/ladder/stage1/queue.log")
    while "stage1 done" not in (s1.read_text() if s1.exists() else ""):
        time.sleep(60)
    S.log("K1 start")
    res = {}
    for seed in (101, 202, 303):
        for arm in ARMS:
            r = S.recall("R0", arm, seed, 0.0005)
            if r: res.setdefault(arm, []).append(r)
    summ = {}
    for arm, rs in res.items():
        kv1 = mean([r["eval"]["kv1_T256"]["acc"] for r in rs]); mq = mean([r["eval"]["mqar16_T256"]["acc"] for r in rs])
        summ[arm] = dict(kv1=round(kv1, 4), mqar16=round(mq, 4), state_kib=STATE_KIB[arm], n=len(rs),
                         keep=bool(kv1 >= B0_KV1 - 0.05 and abs(mq - B0_MQ16) <= 0.05))
    passers = sorted([a for a in summ if summ[a]["keep"]], key=lambda a: -summ[a]["kv1"])
    pick = passers[:3]
    small = sorted(passers, key=lambda a: summ[a]["state_kib"])
    if small and small[0] not in pick: pick.append(small[0])
    elif len(passers) > 3: pick.append(passers[3])
    S.log("K1 R0 summary " + json.dumps(summ)); S.log("K1 picked for R1 " + json.dumps(pick))
    (S.PF / "r0_summary.json").write_text(json.dumps(dict(summary=summ, picked=pick), indent=1))
    chosen = json.loads(Path("/mnt/project-files/modular-ai/size-ladder-2026-12-24/stage1/chosen.json").read_text())
    for arm in pick:
        fam = "R1/MH11" if arm in ("K1m31", "K1mggm", "K1mh11g4", "K1mh11h8") else "R1/B0"
        lr = chosen[fam]
        for seed in (101, 202, 303):
            S.recall("R1", arm, seed, lr)
    S.log("K1 done")
