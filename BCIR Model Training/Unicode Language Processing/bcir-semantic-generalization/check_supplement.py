"""Audit supplementary public measurements. No Torch required for the archived checks."""

import collections
import csv
import gzip
import json
import math
import statistics

import lab
import timing_intervals
from lab import ROOT, c


def check():
    data = json.loads(gzip.decompress((ROOT / "dev/cache.json.gz").read_bytes()))
    stats = data["stats"]
    c.require(
        stats["parameters"] == 847
        and stats["parameter_bytes"] == 3388
        and stats["evidence_bytes"] == 28
        and stats["table_bytes"] == 144,
        "tensor budget",
    )
    c.require(
        len(stats["states"]) == 6 and set(stats["profiles"]) == set(lab.SCRIPTS), "profile coverage"
    )
    runs = data["runs"]
    seen = set()
    groups = collections.defaultdict(list)
    for r in runs:
        c.require(
            r["seed"] in lab.SEEDS
            and r["profile"] in lab.SCRIPTS
            and r["size"] in (1, 8, 32, 120)
            and r["method"] in ("full", "frame", "branch", "table")
            and type(r["fresh"]) is bool
            and 0 <= r["repeat"] < 5
            and 0 <= r["error"] <= 1e-6
            and 0 <= r["build_ns"] <= r["ns"]
            and r["ns"] > 0,
            "invalid inner trial",
        )
        seen.add(tuple(r[k] for k in ("profile", "seed", "size", "method", "fresh", "repeat")))
        groups[r["size"], r["method"], r["fresh"]].append(r)
    c.require(
        len(seen) == len(runs) == 11520 and len(groups) == len(data["summary"]) == 32,
        "inner trial coverage",
    )
    for s in data["summary"]:
        part = groups[s["size"], s["method"], s["fresh"]]
        base = groups[s["size"], "full", s["fresh"]]
        times = sorted(r["ns"] for r in part)
        c.require(
            len(times) == s["n"] == 360
            and statistics.median(times) == s["median_ns"]
            and times[math.ceil(0.95 * len(times)) - 1] == s["p95_ns"]
            and max(r["error"] for r in part) == s["max_error"]
            and sum(r["ns"] for r in base) / sum(times) == s["speedup"],
            "inner summary drift",
        )
    critique = c.read(ROOT / "dev/critique.json")["public_profiles"]
    c.require(set(critique) == set(lab.SCRIPTS), "missing critic profile")
    for metrics in critique.values():
        c.require(
            sum(v for k, v in metrics.items() if k.startswith("student_")) == 288
            and metrics["injected_bind"] == 864
            and metrics["injected_source"]
            == metrics["injected_route"]
            == metrics["injected_release"]
            == 288,
            "missing critic observation",
        )
    with (ROOT / "test/timing_intervals.csv").open(encoding="utf-8") as f:
        c.require(
            list(csv.DictReader(f))
            == [
                {k: str(v) for k, v in r.items()}
                for r in timing_intervals.intervals(c.read(ROOT / "test/benchmark.json"))
            ],
            "timing interval drift",
        )


def replay(models):
    import cache_probe as cp
    import torch

    rows = [
        ("x", "y", who, value, neg)
        for neg in (False, True)
        for who, value in ((None, None), ("x", "z"), ("x", "y"), ("q", "y"))
    ]
    with torch.inference_mode():
        for model in models.values():
            table = cp.compile_rows(model)
            ref = cp.infer(model, "full", cp.dense(rows), table)
            for method in ("branch", "frame", "table"):
                x = cp.dense(rows) if method == "branch" else cp.frame(rows)
                cp.parity(ref, cp.infer(model, method, x, table))
