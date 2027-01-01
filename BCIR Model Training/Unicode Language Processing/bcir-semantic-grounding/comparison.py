"""Descriptive pooled checks across the two locked studies. No fitting."""

import argparse
import collections
import gzip
import json
from pathlib import Path
from statistics import fmean

import study as s
from bridge import ROOT, c
from summarize import table


def decisions(path, folder, items):
    selected = {
        "D",
        "balanced",
        "blocked",
        "verified",
        "live",
        "oracle",
        "empty",
        "wrong",
        "exact",
    }
    c.require(
        s.sha(path) == c.read(folder / "test/runtime.json")["trace"], "wrong trace"
    )
    with gzip.open(path, "rb") as f:
        c.require(json.loads(next(f))["split"] == "test", "wrong split")
        result = {}
        for line in f:
            key, rows = json.loads(line)
            if key.rsplit("-", 1)[0] not in selected:
                continue
            values = bytearray([255]) * len(items)
            for i, p, *_ in rows:
                c.require(
                    p in (0, 1, 2) and values[i] == 255,
                    "duplicate or invalid prediction",
                )
                values[i] = p
            result[key] = values
    return result


def run(sealed, first, second, output):
    c.init_paths()
    from slm.language_eval import paired_interval

    original = c.read_split("test", sealed / "language")
    items = original + s.new_split("test", sealed / "binding")
    runs = {
        "initial": decisions(first, ROOT, items),
        "anchored": decisions(second, ROOT / "anchored", items),
    }
    for tag in ["exact-0", *[f"D-{seed}" for seed in c.SEEDS]]:
        c.require(runs["initial"][tag] == runs["anchored"][tag], "control changed")
    if (sealed / "language/test-trace.json.gz").exists():
        src = sealed / "language/test-trace.json.gz"
        c.require(
            s.sha(src) == c.read(c.ROOT / "manifest.json")["external"][src.name],
            "baseline trace drift",
        )
        baseline = json.loads(gzip.decompress(src.read_bytes()))["conditions"]
        for seed in c.SEEDS:
            name = f"D-{seed}"
            values = baseline[name]["values"]
            c.require(
                len(values) == len(original)
                and all(
                    i == row[0] and row[1] == runs["initial"][name][i]
                    for i, row in enumerate(values)
                ),
                "original individual D replay",
            )
        print("Matched every original D decision", len(original) * len(c.SEEDS))
    by = collections.defaultdict(list)
    for i, r in enumerate(items):
        by[r["skill"]].append(i)
        if r["skill"] in ("vocabulary", "grammar", "reading"):
            by["language"].append(i)
    result = []
    for skill, ids in sorted(by.items()):
        families = [items[i]["family"] for i in ids]

        def estimates(study, arm, ids=ids):
            votes = [
                runs[study][f"{arm}-{seed}"]
                for seed in ([0] if arm == "exact" else c.SEEDS)
            ]
            valid = [i for i in ids if all(v[i] != 255 for v in votes)]
            c.require(valid == ids, "missing paired vote")
            hits = [fmean(v[i] == items[i]["y"] for v in votes) for i in ids]
            abstain = [fmean(v[i] == 2 for v in votes) for i in ids]
            return hits, abstain

        def delta(a, b, families=families):
            return paired_interval(families, [v - u for v, u in zip(a, b, strict=True)])

        controls = estimates("initial", "D")
        if skill == "orthography":
            paths = [("initial", "exact")]
        else:
            paths = [(name, arm) for name in runs for arm in ("balanced", "blocked")]
            if skill in ("reading", "binding"):
                paths.extend(
                    (name, arm)
                    for name in runs
                    for arm in ("live", "verified", "empty", "wrong", "oracle")
                )
        for name, arm in paths:
            hits, null = estimates(name, arm)
            paired = delta(hits, controls[0])
            null_pair = delta(null, controls[1])
            result.append(
                {
                    "skill": skill,
                    "system": name,
                    "arm": arm,
                    "n": len(ids),
                    "families": len(set(families)),
                    "D": fmean(controls[0]),
                    "accuracy": fmean(hits),
                    "gain": paired["delta"],
                    "low": paired["low"],
                    "high": paired["high"],
                    "D_abstention": fmean(controls[1]),
                    "abstention": fmean(null),
                    "change": null_pair["delta"],
                    "abstention_low": null_pair["low"],
                    "abstention_high": null_pair["high"],
                }
            )
    table(output, result)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for key in ("sealed", "first", "second", "output"):
        p.add_argument(key, type=Path)
    run(**vars(p.parse_args()))
