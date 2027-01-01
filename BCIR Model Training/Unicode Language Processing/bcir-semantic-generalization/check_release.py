"""Public replay has no sealed file dependency. Run at the pinned BCIR root."""

import argparse
import collections
import csv
import gzip
import json
from pathlib import Path

import benchmark
import check_intel
import check_supplement
import lab
import projections
import scores
from lab import ROOT, SCRIPTS, SEEDS, c


def check_sources():
    manifest = c.read(ROOT / "manifest.json")
    for name, digest in manifest["files"].items():
        c.require(lab.sha(ROOT / name) == digest, "release drift " + name)
    for path, digest in manifest["toolkit"].items():
        c.require(lab.sha(Path(path)) == digest, "toolkit drift " + path)
        if path.startswith("database/tools/") and Path("training/tools").is_dir():
            c.require(
                lab.sha(Path(path.replace("database/", "training/"))) == digest, "assembly drift"
            )
    c.require(manifest["reference"] == lab.sha(lab.BASE / "manifest.json"), "reference drift")
    c.require(manifest["fits"] == lab.sha(lab.FITS / "fits.json"), "reader drift")
    lab.split()


def check_folder(folder):
    dev = folder.name == "dev"
    n = 8 if dev else 200
    metrics = c.read(folder / "scores.json")
    baseline = lab.ROOT / "test" if folder.name == "corrected" else folder
    prior = c.read(baseline / "regression.json")
    losses, exact = scores.regression(prior)
    memory = c.read(baseline / "memory.json")
    c.require(exact and max(losses.values()) == 0, "prior regression")
    c.require(
        all(len([p for p in prior["panels"] if p["seed"] == s]) == 57 for s in SEEDS),
        "missing prior panel",
    )
    c.require(
        set(memory) == set(SCRIPTS)
        and all(
            m["n"] == n
            and m["stale_tests"] == 3 * n
            and m["stale_accepted"] == m["visible_after_revocation"] == 0
            and all(m[f"revoked_{s}"] == n for s in SEEDS)
            for m in memory.values()
        ),
        "revision safety",
    )
    c.require((folder / "verified.der").read_bytes() == scores.encode(metrics), "DER drift")
    meta = c.read(folder / "transfer.json")
    if folder.name == "corrected":
        fix = c.read(ROOT / "amendment.json")
        c.require(
            meta["previous"] == fix["prior_trace"] == c.read(baseline / "transfer.json")["trace"]
            and meta["rerun"] == 2880
            and meta["revised"] == 288
            and meta["reused"] == 69120,
            "amendment drift",
        )
    c.require(set(meta["scalar"]) == set(meta["timing"]) == set(SCRIPTS), "profile coverage")
    c.require(
        all(
            m["questions"] == 15 * (8 if folder.name == "corrected" else n)
            for m in meta["timing"].values()
        ),
        "missing transfer items",
    )
    keys = set()
    for r in metrics:
        c.require(
            r["profile"] in SCRIPTS
            and r["skill"] in scores.SKILLS
            and r["seed"] in SEEDS
            and r["arm"] in scores.ARMS
            and type(r["verified"]) is bool,
            "bad panel",
        )
        keys.add((r["profile"], r["skill"], r["seed"], r["arm"], r["verified"]))
        mat = r["confusion"]
        c.require(
            len(mat) == 3
            and all(len(row) == 3 and all(type(v) is int and v >= 0 for v in row) for row in mat),
            "bad matrix",
        )
        s = [sum(row) for row in mat]
        p = [sum(col) for col in zip(*mat, strict=True)]
        c.require(
            sum(s) == r["n"] == n * (12 if r["skill"] == "temporal" else 3) and r["families"] == n,
            "bad support",
        )
        c.require(
            r["correct"] == sum(mat[i][i] for i in range(3))
            and r["accuracy"] == r["correct"] / r["n"]
            and r["abstained"] == p[2]
            and r["unsupported"] == s[2] - mat[2][2]
            and r["unanswerable"] == s[2]
            and r["unsupported_rate"] == r["unsupported"] / s[2]
            and r["answerable_refusal"] == p[2] - mat[2][2]
            and r["yes_recall"] == mat[1][1] / s[1]
            and r["no_recall"] == mat[0][0] / s[0]
            and r["null_recall"] == mat[2][2] / s[2]
            and abs(r["macro_f1"] - sum(2 * mat[i][i] / (p[i] + s[i]) for i in range(3)) / 3)
            < 1e-12,
            "inconsistent scoring",
        )
        c.require(r["gate"] == scores.gate(r, losses, exact, memory), "published gate mismatch")
    c.require(len(keys) == len(metrics) == 864, "incomplete panels")
    with (folder / "diagnostics.csv").open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    c.require(sum(int(r["questions"]) for r in rows) == 24 * n * 15 * 3, "incomplete diagnostics")
    for arm in scores.ARMS:
        found = [r for r in rows if r["arm"] == arm]
        m = [r for r in metrics if r["arm"] == arm and r["verified"]]
        for k in ("correct", "abstained", "unsupported"):
            c.require(sum(int(r[k]) for r in found) == sum(r[k] for r in m), "diagnostics drift")


def check_speed():
    data = c.read(ROOT / "test/benchmark.json")
    trials = data["trials"]
    keys = {(r["profile"], r["workload"], r["mode"], r["repeat"]) for r in trials}
    c.require(len(keys) == len(trials) == 24 * 2 * 4 * 6, "timing coverage")
    c.require(benchmark.summary(trials) == data["summary"], "timing drift")
    micro = json.loads(gzip.decompress((ROOT / "test/projections.json.gz").read_bytes()))
    c.require(micro["checks"] == projections.exhaustive(), "logic drift")
    c.require(micro["summary"] == projections.summarize(micro["trials"]), "projection drift")
    c.require(micro["calibration"] == projections.calibration(micro["trials"]), "calibration drift")


def replay():
    import guards
    import transfer
    import retention

    models = lab.load_models()
    lab.compare_domain()
    check_supplement.replay(models)
    guards.run(lab.generation("Hang"))
    sample = lab.split()[::8]
    counts = collections.Counter()
    for record in transfer.run(models, sample):
        if "timing" not in record:
            for name in ("text", "slots"):
                c.require(record["extract"] == "exact", "public extraction")
                c.require(record[name][1] == (record["gold"],) * 3, "public answer")
            counts[record["profile"]] += 1
    c.require(counts == dict.fromkeys(SCRIPTS, 15), "public coverage")
    for m in retention.check(models, sample).values():
        c.require(
            m["stale_tests"] == 3
            and m["stale_accepted"] == 0
            and m["visible_after_revocation"] == 0
            and all(
                m[f"{label}_{s}"] == 1
                for s in SEEDS
                for label in ("initial", "retained", "corrected", "revoked")
            ),
            "live revision",
        )
    lab.unchanged(models)
    print("Public transfer and revision replay across 24 profiles")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--replay", action="store_true")
    args = ap.parse_args()
    check_sources()
    for d in ("dev", "test", "corrected"):
        check_folder(ROOT / d)
    check_speed()
    check_supplement.check()
    check_intel.check()
    if args.replay:
        replay()
    print("Verified 57 frozen panels, 2,592 transfer cells and three DER ledgers")
