"""Exploratory paired ratios. Resample whole script profiles, including all warm repeats."""

import collections
import random

import lab
from lab import c
from scores import table


def intervals(data):
    work = collections.defaultdict(collections.Counter)
    for r in data["trials"]:
        if r["repeat"]:
            work[r["workload"], r["profile"]][r["mode"]] += r["wall_ns"]
    rng = random.Random(719)
    n = len(lab.SCRIPTS)
    indices = [rng.choices(range(n), k=n) for _ in range(10000)]
    rows = []
    for workload in lab.TIMED:
        for base, new in (
            ("scalar", "grouped"),
            ("grouped", "replay"),
            ("replay", "indexed"),
            ("scalar", "indexed"),
        ):
            pairs = [work[workload, p] for p in lab.SCRIPTS]
            a = [r[base] for r in pairs]
            b = [r[new] for r in pairs]
            sample = sorted(sum(a[i] for i in ix) / sum(b[i] for i in ix) for ix in indices)
            rows.append(
                dict(
                    workload=workload,
                    reference=base,
                    plan=new,
                    ratio=sum(a) / sum(b),
                    low=sample[249],
                    high=sample[9749],
                    wins=sum(x > y for x, y in zip(a, b, strict=True)),
                    profiles=n,
                )
            )
    return rows


if __name__ == "__main__":
    folder = lab.ROOT / "test"
    table(folder / "timing_intervals.csv", intervals(c.read(folder / "benchmark.json")))
