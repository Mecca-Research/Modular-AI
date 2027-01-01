"""Shared frozen lesson format. No test text or gold labels are stored here."""

import gzip
import hashlib
import json
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCRIPTS = [
    "Latn",
    "Grek",
    "Cyrl",
    "Armn",
    "Geor",
    "Hebr",
    "Arab",
    "Syrc",
    "Thaa",
    "Nkoo",
    "Deva",
    "Beng",
    "Guru",
    "Gujr",
    "Orya",
    "Taml",
    "Telu",
    "Knda",
    "Mlym",
    "Sinh",
    "Thai",
    "Laoo",
    "Tibt",
    "Hang",
]
LANG = {"en": "Latn", "hi": "Deva", "ko": "Hang"}
SKILLS = ("orthography", "vocabulary", "grammar", "reading")
SEEDS = (101, 202, 303)
TRAIN = ("B", "C", "D", "E")
CONDITIONS = (
    "B",
    "C",
    "D",
    "E",
    "E-no0",
    "E-no1",
    "F-empty",
    "F-oracle",
    "F-live",
    "F-wrong",
)
STEPS = 160
BATCH = 48
STRIDE = 20
PERMUTE = 7819
PANELS = [(k, l) for k in SKILLS for l in (SCRIPTS if k == SKILLS[0] else LANG)]
PLAN = {
    "schema": "bcir.language-only.v1",
    "seeds": list(SEEDS),
    "stages": list(SKILLS),
    "batch": BATCH,
    "updates_per_stage": STEPS,
    "save_every": STRIDE,
    "feature_permutation": PERMUTE,
    "draws": 1000,
    "confidence_bins": 10,
    "attention_heads": 2,
    "learning_rate": 0.005,
    "clip": 1.0,
    "byte_weight": 0.15,
    "examples_per_panel": 240,
    "minimum_families": 200,
    "accuracy_min": 0.85,
    "unsupported_max_exclusive": 0.05,
    "forgetting_max": 0.02,
    "conditions": ["A", *CONDITIONS],
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def obj(raw):
    return json.dumps(
        raw, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode()


def save(path, value):
    path.write_bytes(
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False
        ).encode()
        + b"\n"
    )


def read(path):
    return json.loads(path.read_bytes())


def verify_lock():
    lock = read(ROOT / "freeze.json")
    require(lock["plan"] == PLAN, "configuration drift")
    for name, digest in lock["code"].items():
        require(
            sha((ROOT / name).read_bytes()) == digest,
            f"experiment source drift: {name}",
        )
    return lock


def read_split(name, folder=None):
    d = read(ROOT / "freeze.json")["inputs"][name]
    path = (folder or ROOT / "lessons") / (name + ".jsonl.gz")
    raw = gzip.decompress(path.read_bytes())
    require(sha(raw) == d["sha256"], name + " commitment")
    items = [json.loads(line) for line in raw.splitlines()]
    require(len(items) == d["items"], name + " sample size")
    return items


def data_key(item):
    return item["skill"], item["lang"]


def byte_count(item):
    return len((item["c"] + "\n" + item["q"]).encode())


def batches(seed, items):
    rng = random.Random(seed + 9271)
    seen = []
    for stage, skill in enumerate(SKILLS, 1):
        current = [i for i, row in enumerate(items) if row["skill"] == skill]
        for step in range(STEPS):
            replay = BATCH // 4 if seen else 0
            indices = rng.sample(current, BATCH - replay) + rng.sample(seen, replay)
            rng.shuffle(indices)
            yield stage, step + 1, indices
        seen.extend(current)


def permuted(rows):
    keys = sorted(rows)
    copy = keys[:]
    random.Random(PERMUTE).shuffle(copy)
    return {key: rows[other] for key, other in zip(keys, copy, strict=True)}


def init_paths():
    import sys

    root = Path.cwd()
    # database/assemble.py creates this tree from a trusted warehouse.
    tools = root / "training/tools"
    require(
        (tools / "slm/lesson_reader.py").is_file(), "run in an assembled BCIR checkout"
    )
    sys.path[:0] = [str(root), str(tools), str(tools / "unicode"), str(tools / "slm")]
    from slm import record_profile as rp

    return rp


def catalog(path):
    rp = init_paths()
    lock = verify_lock()
    tools = Path.cwd() / "training/tools"
    for file, digest in lock["toolkit"].items():
        require(
            sha((tools / file).read_bytes()) == digest, "toolkit source drift " + file
        )
    rows = rp.records(path, rp.HANGUL.generation)
    require(rp.binding(rows) == rp.HANGUL, "catalog mismatch")
    return rp, rows
