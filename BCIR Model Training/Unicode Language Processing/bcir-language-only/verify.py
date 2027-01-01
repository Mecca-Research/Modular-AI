"""Offline release audit. Optionally replay the open development data with Torch."""

import argparse
import csv
import gzip
import json
import math
import sys
from pathlib import Path
from statistics import fmean

import course as c

RESULTS = c.ROOT / "results"
FITS = RESULTS / "fits"
check = c.require


def read_rows(path):
    with path.open(encoding="utf8", newline="") as f:
        return list(csv.DictReader(f))


def verify_inputs(lock):
    base = c.ROOT.parent / "bcir-portable-unicode"
    check(
        c.sha((base / "summary.json").read_bytes())
        == lock["measured_from"]["portable"],
        "baseline drift",
    )
    profiles = c.read(base / "forward/run.json")["profiles"]
    audit = c.read(c.ROOT / "audit.json")
    check(
        set(audit["profiles"]) == set(lock["bindings"]) == set(c.SCRIPTS),
        "profile coverage",
    )
    check(audit["overlap"]["duplicates"] == 0, "leakage reported")
    for key, info in lock["bindings"].items():
        pin = profiles[info["name"]]
        check(
            all(
                pin[x] == info[x]
                for x in ("generation", "count", "tokenizer", "rows", "records")
            ),
            "binding",
        )
        check(
            audit["profiles"][key]["test"]["items"]
            == (960 if key in c.LANG.values() else 240),
            "script coverage",
        )
    for name, spec in lock["inputs"].items():
        traces = [p[name] for p in audit["profiles"].values()]
        check(sum(x["bytes"] for x in traces) == spec["input_bytes"], "byte count")
        check(sum(x["items"] for x in traces) == spec["items"], "input count")
    for file, digest in lock["toolkit"].items():
        root = (
            Path("database/tools")
            if Path("database/tools", file).is_file()
            else c.ROOT.parents[2] / "coding/tools"
        )
        check(c.sha((root / file).read_bytes()) == digest, file)
    items = c.read_split("train")
    control = c.read_split("characters")
    dev = c.read_split("dev")
    check(
        all(
            x["skill"] == "orthography" and c.byte_count(x) == c.byte_count(y)
            for x, y in zip(control, items, strict=True)
        ),
        "unequal training input",
    )
    ids = {r["family"] for r in items + dev}
    check(len(ids) == len(items) + len(dev), "repeated training or development family")
    return items


def validate_fits(items):
    meta = c.read(FITS / "fits.json")
    check(
        meta["freeze"] == c.sha((c.ROOT / "freeze.json").read_bytes()),
        "changed registration",
    )
    wanted = set()
    for seed in c.SEEDS:
        schedule = list(c.batches(seed, items))
        digest = c.sha(c.obj(schedule))
        seen = 0
        expected = {}
        for step, (_, _, ids) in enumerate(schedule, 1):
            seen += sum(c.byte_count(items[i]) for i in ids)
            if step % c.STRIDE == 0:
                expected[step] = seen
        group = [meta["fits"][f"{arm}-{seed}"] for arm in c.TRAIN]
        check(len({r["initial"] for r in group}) == 1, "unmatched initial state")
        budget = min(r["final"]["ns"] for r in group)
        for arm, r in zip(c.TRAIN, group, strict=True):
            check(
                (r["arm"], r["seed"], r["schedule"]) == (arm, seed, digest),
                "schedule or seed",
            )
            check(
                r["parameters"] == 24861
                and r["auxiliary_positions"] == len(schedule) * c.BATCH * 8,
                "model budget",
            )
            check(
                r["final"] == r["checkpoints"][-1] and r["common_ns"] == budget,
                "fit budget",
            )
            check(
                r["equal_time"]
                == [x for x in r["checkpoints"] if x["ns"] <= budget][-1],
                "time selection",
            )
            times = [x["ns"] for x in r["checkpoints"]]
            check(0 < times[0] and times == sorted(set(times)), "checkpoint timing")
            check(
                [x["step"] for x in r["checkpoints"]] == list(expected),
                "checkpoint cadence",
            )
            for state in r["checkpoints"]:
                check(state["bytes"] == expected[state["step"]], "unequal exposure")
                if state in (r["equal_time"], r["final"]) or (
                    arm == "D" and state["step"] % c.STEPS == 0
                ):
                    file = FITS / f"{arm}-{seed}-{state['step']}.safetensors"
                    check(
                        c.sha(file.read_bytes()) == state["file"], "checkpoint mismatch"
                    )
                    wanted.add(file.name)
    check(
        len(meta["fits"]) == 12
        and {f.name for f in FITS.glob("*.safetensors")} == wanted,
        "fit coverage",
    )
    repeat = c.read(RESULTS / "replication.json")
    check(repeat["freeze"] == meta["freeze"], "replication protocol drift")
    for tag, run in meta["fits"].items():
        for a, b in zip(
            run["checkpoints"], repeat["fits"][tag]["checkpoints"], strict=True
        ):
            check(
                all(a[k] == b[k] for k in ("step", "stage", "bytes", "file", "state")),
                "replication drift",
            )
    transfer = c.read(RESULTS / "transfer.json")
    check(set(transfer) == set(c.SCRIPTS), "transfer coverage")
    for i, script in enumerate(c.SCRIPTS):
        for language, base in c.LANG.items():
            panel = transfer[script][language]
            passed = i >= c.SCRIPTS.index(base)
            check(
                (panel["admit"], panel["refuse"]) == ((720, 0) if passed else (0, 720)),
                "transfer admission",
            )
            if passed:
                check(
                    panel["record_fields"] == transfer[base][language]["record_fields"],
                    "feature mismatch",
                )
    return meta


def validate_scores(split):
    sys.path.insert(0, str(Path.cwd()))
    from database.tools.slm.language_eval import course_gate, score

    n = 240 if split == "test" else 48
    folder = RESULTS / split
    rt = c.read(folder / "runtime.json")
    check(
        rt["fit_digest"] == c.sha((FITS / "fits.json").read_bytes()),
        "unbound inference",
    )
    check(rt["live"]["n"] == 3 * n, "missing retrieval trials")
    check(len(rt["conditions"]) == 52, "incomplete inference")
    losses = {
        seed: max(x["worst_drop"] for x in rt["retention"] if x["seed"] == seed)
        for seed in c.SEEDS
    }
    cells = {}
    for r in read_rows(folder / "scores.csv"):
        skill, panel, arm, seed = (r["skill"], r["panel"], r["arm"], int(r["seed"]))
        counts = json.loads(r["confusion"])
        gold, pred = [], []
        for i, row in enumerate(counts):
            for j, k in enumerate(row):
                check(type(k) is int and 0 <= k <= n, "bad confusion")
                gold.extend([i] * k)
                pred.extend([j] * k)
        report = score(gold, pred, [1] * n, classes=3 if skill == "reading" else 2)
        check(report["n"] == n, "panel size")
        for name, val in report.items():
            if name in ("ece", "confusion"):
                continue
            check(
                r[name] == "" if val is None else math.isclose(float(r[name]), val),
                name,
            )
        if seed:
            check(0 <= float(r["ece"]) <= 1, "calibration")
        if arm in c.TRAIN:
            check(0 < float(r["bits_per_byte"]) < 100, "byte loss")
        if arm == "D":
            check(
                r["gate"]
                == str(course_gate(report, families=n, prior_loss=losses[seed])),
                "gate",
            )
        key = (skill, panel, arm, seed)
        check(key not in cells, "duplicated score")
        cells[key] = report["accuracy"]
    expected = set()
    summaries = read_rows(folder / "panels.csv")
    check([(r["skill"], r["panel"]) for r in summaries] == c.PANELS, "cohort order")
    for line in summaries:
        skill, panel = line["skill"], line["panel"]
        for arm in [
            "A",
            *c.CONDITIONS,
            *("time-" + x for x in c.TRAIN),
            "stage1",
            "stage2",
            "stage3",
        ]:
            if arm.startswith("F-") and skill != "reading":
                continue
            if arm.startswith("stage") and c.SKILLS.index(skill) >= int(arm[-1]):
                continue
            keys = [
                (skill, panel, arm, seed) for seed in ((0,) if arm == "A" else c.SEEDS)
            ]
            expected.update(keys)
            if arm in line:
                check(
                    abs(float(line[arm]) - fmean(cells[k] for k in keys)) < 1e-6,
                    "panel mean",
                )
    check(set(cells) == expected, "missing or extra arm")
    if split == "test":
        effects = read_rows(folder / "paired.csv")
        check(len(effects) == 219, "paired coverage")
        for r in effects:
            s, p = r["skill"], r["panel"]

            def mean(arm, s=s, p=p):
                seeds = (0,) if arm == "A" else c.SEEDS
                return fmean(cells[s, p, arm, k] for k in seeds)

            check(
                int(r["families"]) == 240
                and -1 <= float(r["low"]) <= float(r["high"]) <= 1,
                "family interval",
            )
            check(
                abs(mean(r["left"]) - mean(r["right"]) - float(r["delta"])) < 1e-8,
                "paired estimate",
            )
    print(split, len(cells), "rows across", len(summaries), "panels verified")


def replay(catalog, meta):
    import fit
    from measure import checkpoint, predict

    fit.configure()
    _, rows = c.catalog(catalog)
    data = c.read_split("dev")
    saved = json.loads(gzip.decompress((RESULTS / "dev-trace.json.gz").read_bytes()))
    check(saved["split"] == "dev", "invalid development trace")
    count = 0
    for arm in c.TRAIN:
        features = None if arm == "C" else c.permuted(rows) if arm == "E" else rows
        batch = fit.Data(data, features)
        for seed in c.SEEDS:
            key = f"{arm}-{seed}"
            model, state = checkpoint(FITS, meta["fits"][key], "final")
            reference = saved["conditions"][key]
            check(reference["state"] == state["state"], "development state")
            values, _, _ = predict(model, batch, list(range(len(data))))
            for v, ref in zip(values, reference["values"], strict=True):
                check(v[:2] == ref[:2] and v[4:] == ref[4:], "open decision drift")
                check(
                    abs(v[2] - ref[2]) <= 5e-5 and abs(v[3] - ref[3]) / v[4] <= 5e-5,
                    "numeric drift",
                )
                count += 1
        del batch
    print(count, "development decisions matched the registered fits")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--replay", type=Path, metavar="CATALOG")
    args = p.parse_args()
    lock = c.verify_lock()
    manifest = c.read(c.ROOT / "manifest.json")
    for path, digest in manifest["files"].items():
        check(c.sha((c.ROOT / path).read_bytes()) == digest, "archive drift " + path)
    public = verify_inputs(lock)
    ledger = validate_fits(public)
    validate_scores("dev")
    validate_scores("test")
    if args.replay:
        replay(args.replay, ledger)
