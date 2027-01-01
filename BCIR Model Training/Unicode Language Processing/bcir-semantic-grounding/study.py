"""Immutable inputs and matched-exposure training schedules."""

import collections
import gzip
import json
import random
from pathlib import Path

from bridge import CUES, ROOT, SKILLS, VARIANTS, c, reverse

LOCK = ROOT / "freeze.json"
FITS = ROOT / "fits"
PLAN = {
    "schema": "bcir.semantic.v1",
    "stages": SKILLS,
    "variants": list(VARIANTS),
    "seeds": list(c.SEEDS),
    "steps": 160,
    "batch": 48,
    "lr": 0.05,
    "clip": 1.0,
    "width": 8,
    "cues": CUES,
    "schedules": ["balanced", "blocked"],
    "draws": 1000,
    "bootstrap": 719,
    "accuracy_min": 0.85,
    "recall_min": 0.85,
    "unsupported_max_exclusive": 0.05,
    "loss_max": 0.02,
    "families_per_profile": {"train": 32, "dev": 8, "test": 200},
}


def sha(path):
    return c.sha(path.read_bytes())


def verify():
    frozen = c.read(LOCK)
    c.require(
        frozen["plan"] == PLAN and sha(c.ROOT / "manifest.json") == frozen["baseline"],
        "frozen design",
    )
    c.verify_lock()
    for root, files in ((ROOT, frozen["code"]), (Path.cwd(), frozen["toolkit"])):
        for name, digest in files.items():
            c.require(sha(root / name) == digest, "source drift " + name)
            if name.startswith("database/tools/") and Path("training/tools").is_dir():
                copy = Path(name.replace("database/tools/", "training/tools/", 1))
                c.require(sha(copy) == digest, "assembled drift " + name)
    return frozen


def new_split(split, folder=None):
    path = (folder or ROOT / "lessons") / (split + ".jsonl.gz")
    raw = gzip.decompress(path.read_bytes())
    c.require(c.sha(raw) == c.read(LOCK)["inputs"][split], "split drift")
    rows = [json.loads(line) for line in raw.splitlines()]
    expected = PLAN["families_per_profile"][split]
    seen = collections.defaultdict(set)
    groups = collections.defaultdict(set)
    for r in rows:
        c.require(
            r["skill"] == "binding" and r["profile"] == r["lang"], "binding profile"
        )
        seen[r["profile"]].add(r["family"])
        groups[r["family"]].add(r["kind"])
    c.require(
        set(seen) == set(c.SCRIPTS) and all(len(g) == expected for g in seen.values()),
        "profile coverage",
    )
    c.require(
        len(groups) == 24 * expected
        and len(rows) == len(groups) * len(VARIANTS)
        and all(g == set(VARIANTS) for g in groups.values()),
        "family coverage",
    )
    return rows


def lessons():
    items = [r for r in c.read_split("train") if r["skill"] != "orthography"]
    return (
        items
        + [reverse(r) for r in items if r["skill"] == "grammar"]
        + new_split("train")
    )


def schedule(items, seed, mode):
    """Balanced by course, then by language/profile and class or contrast."""
    rng = random.Random(seed + 5501)
    groups = collections.defaultdict(list)
    for i, r in enumerate(items):
        groups[
            (
                r["skill"],
                r["lang"],
                str(r["y"]) if r["skill"] != "binding" else r["kind"],
            )
        ].append(i)

    def stream(skill):
        keys = sorted(key for key in groups if key[0] == skill)
        pools = {key: [] for key in keys}
        while True:
            rng.shuffle(keys)
            for key in keys:
                if not pools[key]:
                    pools[key] = groups[key].copy()
                    rng.shuffle(pools[key])
                yield pools[key].pop()

    sources = [stream(k) for k in SKILLS]
    batches = []
    ends = []
    for stage in range(1, len(SKILLS) + 1):
        for _ in range(PLAN["steps"]):
            ids = [
                next(g) for g in sources[:stage] for _ in range(PLAN["batch"] // stage)
            ]
            rng.shuffle(ids)
            batches.append(ids)
        ends.append(len(batches))
    if mode == "blocked":
        sequence = [i for batch in batches for i in batch]
        width = PLAN["batch"]
        ordered = []
        ends = []
        for skill in SKILLS:
            ordered.extend(i for i in sequence if items[i]["skill"] == skill)
            # The first complete update containing the last draw of this course.
            ends.append((len(ordered) + width - 1) // width)
        c.require(
            sorted(sequence) == sorted(ordered) and len(ordered) % width == 0,
            "lost draw",
        )
        batches = [ordered[i : i + width] for i in range(0, len(ordered), width)]
    else:
        c.require(mode == "balanced", "unregistered schedule")
    return batches, ends
