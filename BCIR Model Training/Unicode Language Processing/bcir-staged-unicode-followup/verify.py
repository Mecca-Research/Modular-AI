"""Re-score the fresh evaluations in place, including split NPZs. Standard library only."""

from __future__ import annotations

import csv
import hashlib
import io
import itertools
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parent


def check(ok, why):
    if not ok:
        raise ValueError(why)


def read(path):
    return json.loads(path.read_bytes())


def sha(b):
    return hashlib.sha256(b).hexdigest()


def lines(path):
    return [json.loads(row) for row in path.read_bytes().splitlines()]


def validate_weights(run, directory):
    parts = sorted(directory.glob("final.npz.part*"))
    raw = (
        b"".join(p.read_bytes() for p in parts)
        if parts
        else (directory / "final.npz").read_bytes()
    )
    check(sha(raw) == run["checkpoint"], "checkpoint digest")
    with ZipFile(io.BytesIO(raw)) as z:
        check(
            z.testzip() is None
            and sorted(z.namelist()) == ["backbone.npy", "features.npy"],
            "NPZ members",
        )
        data = z.read("backbone.npy")
        check(data[:8] == b"\x93NUMPY\x01\x00", "NumPy header")
        buf = data[10 + int.from_bytes(data[8:10], "little") :]
        check(
            len(buf) == run["params"] * 4 and sha(buf) == run["final"][1],
            "final FP32 bytes",
        )


def verify():
    sums = ROOT / "SHA256SUMS"
    if sums.exists():
        for line in sums.read_text(encoding="utf-8").splitlines():
            pin, name = line.split("  ", 1)
            path = (ROOT / name).resolve()
            check(path.is_relative_to(ROOT) and sha(path.read_bytes()) == pin, name)
    splits = read(ROOT / "split.json")
    protocol = read(ROOT / "protocol.json")
    questions = protocol["questions"]
    locked = {q["scalar"] for q in questions}
    tasks = ("skeleton", "uca_l1")
    check(len(locked) == len(questions) == 96, "question identity")
    check(locked.issubset(splits["test"]["scalars"]), "missing held-out scalar")
    check(
        all(locked.isdisjoint(splits[k]["scalars"]) for k in ("train", "dev")),
        "test leakage",
    )
    check(
        Counter((q["kind"], q["label"]) for q in questions)
        == {(t, i): 24 for t in tasks for i in (0, 1)},
        "unbalanced labels",
    )
    seeds = (404, 505, 606)
    jobs = list(itertools.product(seeds, ("B1", "H1"), ("staged", "staged-noaux")))
    check(jobs == list(map(tuple, protocol["schedule"])), "schedule")
    init = {}
    rows = []
    for seed, arch, mode in jobs:
        root = ROOT / f"{seed}-{arch}-{mode}"
        run = read(root / "run.json")
        check(
            (run["seed"], run["architecture"], run["mode"]) == (seed, arch, mode), root
        )
        check(run["mixers"] == {"B1": "QQQQ", "H1": "DDDM"}[arch], "architecture")
        check(
            run["after_align"]
            == run["initial"]
            == init.setdefault((seed, arch), run["initial"]),
            "backbone changed or unpaired",
        )
        check(
            run["steps"] == run["final"][0] == 64 and run["total"] == 80, "fit budget"
        )
        check(
            all(sha((ROOT / p).read_bytes()) == h for p, h in run["inputs"].items()),
            "input digest",
        )
        validate_weights(run, root)
        steps = lines(root / "steps.jsonl")
        check(len(steps) == 80, "update count")
        for i, r in enumerate(steps):
            check(r["update"] == i + 1 and r["frozen"] == (i < 16), "schedule")
            check(math.isclose(r["feature_lr"], 0.003 if i < 16 else 0.0009), "rate")
            check(math.isclose(r["gate"], 0.25 * max(0, min(1, (i - 16) / 15))), "gate")
            if i >= 16:
                check(
                    ("gc" in r) == (mode == "staged") and math.isfinite(r["lm_loss"]),
                    "auxiliary",
                )
        for zero in (False, True):
            pred = lines(root / ("zero.jsonl" if zero else "keep.jsonl"))
            for q, p in zip(questions, pred, strict=True):
                check(
                    all(q[k] == p[k] for k in q) and p["zeroed"] == zero,
                    "paired question",
                )
                check(
                    q["tokens"] == [*(4 + b for b in q["scalar"].encode()), 62, 36],
                    "frame",
                )
                check(p["pred"] == int(p["logits"][1] > p["logits"][0]), "choice")
                check(0 <= p["cache_error"] < 0.002, "cache")
            for task in tasks:
                group = [p for p in pred if p["kind"] == task]
                rows.append(
                    {
                        "arch": arch,
                        "seed": seed,
                        "category": mode == "staged",
                        "zero": zero,
                        "task": task,
                        "n": len(group),
                        "correct": sum(p["pred"] == p["label"] for p in group),
                        "full": sum(
                            p["unrestricted"] == 52 + p["label"] for p in group
                        ),
                        "byte_top5": sum(
                            p["tokens"][1] in p["byte_top5"] for p in group
                        ),
                    }
                )
    for row, record in zip(rows, read(ROOT / "fresh.json"), strict=True):
        check(
            all(row[k] == record[k] for k in row) and record["max_cache_error"] < 0.002,
            "rescore",
        )
    summary = defaultdict(Counter)
    for row in rows:
        key = (row["arch"], row["category"], row["zero"], row["task"])
        summary[key].update({k: row[k] for k in ("n", "correct", "full", "byte_top5")})
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(
        (
            "model",
            "category",
            "zero",
            "task",
            "labels",
            "two_choice",
            "full",
            "next_byte_top5",
        )
    )
    for key, count in summary.items():
        check(count["n"] == 144, "seed denominator")
        writer.writerow(
            (*key, count["n"], *(count[k] for k in ("correct", "full", "byte_top5")))
        )


if __name__ == "__main__":
    verify()
