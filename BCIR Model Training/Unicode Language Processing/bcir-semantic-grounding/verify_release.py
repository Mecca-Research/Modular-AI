"""Public checks never need a sealed path. Run from the pinned BCIR root."""

import argparse
import csv
import gzip
import json
import sys
from pathlib import Path

import ledger
import study as s
from bridge import ROOT, c, encode
from decision import decision

sys.path.insert(0, str(Path.cwd()))


def budgets():
    meta = c.read(s.FITS / "fits.json")
    c.require(meta["freeze"] == s.sha(s.LOCK), "registration drift")
    items = s.lessons()
    for seed in c.SEEDS:
        seen = set()
        for mode in s.PLAN["schedules"]:
            rec = meta["fits"][f"{mode}-{seed}"]
            batches, ends = s.schedule(items, seed, mode)
            indices = [i for batch in batches for i in batch]
            c.require(
                len(indices) == rec["draws"] == 30720 and rec["ends"] == ends,
                "stage mismatch",
            )
            c.require(
                sum(c.byte_count(items[i]) for i in indices) == rec["bytes"],
                "training bytes",
            )
            c.require(
                rec["schedule"] == c.sha(c.obj(batches))
                and rec["exposure"] == c.sha(c.obj(sorted(indices))),
                "exposure drift",
            )
            seen.add((rec["initial"], rec["exposure"], rec["parameters"]))
            for point in rec["checkpoints"].values():
                c.require(
                    s.sha(s.FITS / point["name"]) == point["sha256"], "weights changed"
                )
        c.require(len(seen) == 1, "unmatched schedules")
    return meta


def cells(folder):
    from database.tools.slm.language_eval import score

    rows = json.loads(gzip.decompress((folder / "scores.json.gz").read_bytes()))
    c.require(
        ledger.pack(rows) == (folder / "verified.der").read_bytes(),
        "publication counts",
    )
    runtime = c.read(folder / "runtime.json")
    memory = c.read(folder / "memory.json")
    c.require(
        runtime["split"] == folder.name
        and runtime["fits"] == s.sha(s.FITS / "fits.json")
        and runtime["freeze"] == s.sha(s.LOCK),
        "stale run",
    )
    c.require(
        set(runtime["scalar"]) == set(c.SCRIPTS) == set(runtime["retrieval"]),
        "incomplete route audit",
    )
    original = c.read(ROOT / "audit.json")["scalar"]
    for profile in c.SCRIPTS:
        for key in ("bytes", "items", "ids", "digest"):
            c.require(
                original[profile][folder.name][key]
                == runtime["scalar"][profile][folder.name][key],
                "scalar drift",
            )
        c.require(
            memory["profiles"][profile]["n"]
            == s.PLAN["families_per_profile"][folder.name],
            "wrong memory denominator",
        )

    c.require(
        decision(runtime, memory) == c.read(folder / "decision.json"), "decision drift"
    )
    check = folder.name == "test"
    expected = {*c.PANELS, *(("binding", p) for p in c.SCRIPTS)}
    with (folder / "panels.csv").open(encoding="utf8", newline="") as f:
        panels = list(csv.DictReader(f))
    c.require(
        len(panels) == len(expected)
        and {(r["skill"], r["panel"]) for r in panels} == expected,
        "panel coverage",
    )
    expected_keys = set()
    for r in rows:
        matrix = r["confusion"]
        k = r["skill"], r["panel"], r["arm"], r["seed"]
        c.require(k not in expected_keys, "duplicate result")
        expected_keys.add(k)
        n = (
            s.PLAN["families_per_profile"][folder.name]
            if r["skill"] == "binding"
            else (240 if check else 48)
        )
        c.require(
            r["families"] == n and r["n"] == (6 * n if r["skill"] == "binding" else n),
            "source count",
        )
        y = []
        votes = []
        for i, line in enumerate(matrix):
            for j, count in enumerate(line):
                c.require(type(count) is int and count >= 0, "invalid count")
                y.extend([i] * count)
                votes.extend([j] * count)
        stats = score(
            y,
            votes,
            [1] * len(y),
            classes=3 if r["skill"] in ("reading", "binding") else 2,
        )
        for field, value in stats.items():
            if field != "ece":
                c.require(r[field] == value, "bad metric " + field)
        if r["arm"] == "verified":
            c.require(r["unsupported_shown"] == 0, "uncited release")
        if r["arm"] == "exact":
            c.require(r["correct"] == r["n"], "exact path")
    for skill, panel in expected:
        for seed in c.SEEDS:
            for arm in (
                ["D"]
                + ([] if skill == "orthography" else ["balanced", "blocked"])
                + (
                    ["live", "verified", "wrong", "empty", "oracle"]
                    if skill in ("binding", "reading")
                    else []
                )
            ):
                c.require(
                    (skill, panel, arm, seed) in expected_keys, "missing condition"
                )
    return rows


def replay(meta, rows):
    import experiment as ex

    c.init_paths()

    original = [r for r in c.read_split("dev") if r["skill"] != "orthography"]
    items = original + s.new_split("dev")
    features = [encode(r) for r in items]
    # Removing labels, variant and family must leave the inputs unchanged.
    c.require(
        features
        == [
            encode(
                {
                    k: v
                    for k, v in r.items()
                    if k not in ("y", "family", "kind", "profile")
                }
            )
            for r in items
        ],
        "metadata dependency",
    )
    models = {}
    for order in s.PLAN["schedules"]:
        for seed in c.SEEDS:
            rec = meta["fits"][f"{order}-{seed}"]
            m = ex.train.checkpoint(s.FITS, seed, rec["checkpoints"]["640"])
            if order == "balanced":
                models[seed] = m
            decisions, _ = ex.predict(m, features)
            matrices = {}
            for r, v in zip(items, decisions, strict=True):
                matrix = matrices.setdefault(c.data_key(r), [[0] * 3 for _ in range(3)])
                matrix[r["y"]][v[0]] += 1
            recorded = {
                (r["skill"], r["panel"]): r["confusion"]
                for r in rows
                if r["arm"] == order and r["seed"] == seed
            }
            c.require(matrices == recorded, "development replay " + order)
    # Rebuild one six-question world per generation. Legacy material is
    # unnecessary for this check. Use only the registered open partition.
    chosen = {}
    examples = [
        r
        for r in items
        if r["skill"] == "binding"
        and chosen.setdefault(r["profile"], r["family"]) == r["family"]
    ]
    _, verified, metrics, _ = ex.retrieve.live(
        examples, models, ex.predict, c.verify_lock()["bindings"]
    )
    c.require(len(metrics) == 24 and len(examples) == 144, "missing live profile")
    for seed in c.SEEDS:
        for i, row in enumerate(examples):
            c.require(verified[seed][i][0] == row["y"], "open live decision drift")
    print("Replayed six final checkpoints on the open development panels")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--replay", action="store_true")
    a = parser.parse_args()
    s.verify()
    manifest = c.read(ROOT / "manifest.json")
    for name, digest in manifest["files"].items():
        c.require(s.sha(ROOT / name) == digest, "release drift " + name)
    ledger.exercise()
    if a.replay:
        import experiment

        experiment.fit.configure()
    control = None
    for base in (ROOT, ROOT / "anchored"):
        s.FITS = base / "fits"
        meta = budgets()
        if control is None:
            control = meta
        else:
            reg = c.read(base / "registration.json")
            c.require(
                meta["extension"] == s.sha(base / "registration.json"),
                "anchor registration",
            )
            for name, digest in reg["files"].items():
                c.require(s.sha(ROOT / name) == digest, "bad extension input")
            for tag, rec in meta["fits"].items():
                for key in (
                    "initial",
                    "draws",
                    "bytes",
                    "schedule",
                    "parameters",
                    "exposure",
                    "ends",
                ):
                    c.require(
                        rec[key] == control["fits"][tag][key], "unmatched extension"
                    )
        dev = cells(base / "dev")
        cells(base / "test")
        if a.replay:
            replay(meta, dev)
    print("Verified 24 profiles, 57 panels, twelve matched fits and four DER ledgers")
