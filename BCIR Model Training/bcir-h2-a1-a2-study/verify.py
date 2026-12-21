"""Check this archive without a model build. Optionally reassemble in a new directory."""

import argparse
import csv
import gzip
import hashlib
import io
import json
import math
import shutil
import statistics
from collections import Counter
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
TASKS = ("kv_single", "kv_4pair", "value_swap", "mqar_8")
SEEDS = (101, 202, 303)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(p):
    return json.loads(p.read_bytes())


def lines(p):
    return list(map(json.loads, p.read_bytes().splitlines()))


def blob(path):
    if path.is_file():
        return path.read_bytes()
    parts = sorted(path.parent.glob(path.name + ".part*"))
    require(
        parts
        and parts
        == [path.with_name(path.name + f".part{i:02d}") for i in range(len(parts))],
        path,
    )
    return b"".join(f.read_bytes() for f in parts)


def inventory():
    names = set()
    for item in (HERE / "SHA256SUMS").read_text().splitlines():
        expected, name = item.split("  ", 1)
        path = HERE / name
        require(path.resolve().is_relative_to(HERE) and name not in names, name)
        require(expected == digest(path.read_bytes()), "file hash " + name)
        names.add(name)
    require(
        not {str(p.relative_to(HERE)) for p in HERE.rglob("*.part*")} - names,
        "extra fragment",
    )
    return names


def materialize(dest, names):
    require(
        not dest.resolve().is_relative_to(HERE), "choose an output outside this archive"
    )
    dest.mkdir(parents=True, exist_ok=False)
    for name in sorted(names):
        p = HERE / name
        target = dest / name
        target.parent.mkdir(exist_ok=True, parents=True)
        if ".part" in p.name:
            if p.name.endswith(".part00"):
                target.with_suffix("").write_bytes(blob(p.with_suffix("")))
        else:
            shutil.copyfile(p, target)


def check_recall(folder, meta, count):
    if count:
        weights = gzip.decompress(blob(folder / "final.f32.gz"))
        require(
            len(weights) == meta["params"] * 4
            and digest(weights) == meta["weights_sha256"],
            "bad weights",
        )
        steps = lines(folder / "steps.jsonl")
        require(
            [s["step"] for s in steps] == list(range(1, count + 1)),
            "incomplete history",
        )
        require(
            all(
                math.isfinite(s["loss"]) and math.isfinite(s["grad_norm"])
                for s in steps
            ),
            "nonfinite",
        )
    p = lines(folder / "predictions.jsonl")
    require(
        [(r["task"], r["episode"], r["position"]) for r in p]
        == [
            (t, e, j)
            for t in range(4)
            for e in range(96)
            for j in ((36, 39, 42, 45) if t == 3 else (45,))
        ],
        "mask",
    )
    scores = {
        k: statistics.mean(r["target"] == r["prediction"] for r in p if r["task"] == i)
        for i, k in enumerate(TASKS)
    }
    scores["macro"] = statistics.mean(scores.values())
    return scores


def recall(a0):
    root = HERE / "calibration"
    dev = HERE / "development"
    schedule = read(root / "schedule.json")
    require(
        len({(j["seed"], j["name"]) for j in schedule}) == len(schedule) == 24,
        "calibration schedule",
    )
    mapping = {
        "B1-4x128": "B1-ref",
        "H1-4x128": "H1-ref",
        "B1-12x64": "B1",
        "H1-12x64": "D3M",
    }
    pairs = {s: set() for s in SEEDS}
    replay = 0
    for job in schedule:
        s, arm = job["seed"], job["name"]
        folder = root / f"{s}-{arm}"
        meta = read(folder / "run.json")
        pairs[s].add((meta["train_sha256"], meta["eval_sha256"]))
        scores = check_recall(folder, meta, 260)
        result = next(
            r for r in read(root / "summary.json")[arm]["runs"] if r["seed"] == s
        )
        require(all(v == result[k] for k, v in scores.items()), "task average")
        if arm in mapping:
            ref = a0 / f"{s}-{mapping[arm]}"
            for file in ("predictions.jsonl", "final.f32.gz"):
                require(blob(folder / file) == blob(ref / file), "A0 replay")
            for a, b in zip(
                lines(folder / "steps.jsonl"), lines(ref / "steps.jsonl"), strict=True
            ):
                a.pop("seconds")
                b.pop("seconds")
                require(a == b, "step drift")
            replay += 1
    require(replay == 12 and all(len(p) == 1 for p in pairs.values()), "pairing")
    dev_pairs = {s: set() for s in SEEDS}
    with (dev / "development.csv").open() as stream:
        runs = list(csv.DictReader(stream))
    require(
        Counter(r["condition"] for r in runs)
        == {"replay": 24, "half-lr": 6, "double-steps": 6},
        "development schedule",
    )
    for r in runs:
        seed = int(r["seed"])
        name = r["seed"] + "-" + r["arm"]
        d = dev / (name + "-" + r["condition"])
        base = read(root / name / "run.json")
        meta = read(d / "run.json")
        dev_pairs[seed].add(meta["eval_sha256"])
        require(meta["eval_sha256"] != base["eval_sha256"], "same episodes")
        n = {"replay": 0, "half-lr": 260, "double-steps": 520}[r["condition"]]
        if not n:
            require(base["weights_sha256"] == meta["weights_sha256"], "replay")
        if n == 260:
            require(
                base["train_sha256"] == meta["train_sha256"],
                "rate changed training set",
            )
        scores = check_recall(d, meta, n)
        require(all(v == float(r[k]) for k, v in scores.items()), "development metric")
    require(all(len(v) == 1 for v in dev_pairs.values()), "development pairing")


def inference(folder):
    r = read(folder / "run.json")
    for name, sha in r["inputs"].items():
        require(digest((folder.parent / name).read_bytes()) == sha, "provenance")
    data = blob(folder / "final.npz")
    require(digest(data) == r["checkpoint"], "fit digest")
    with np.load(io.BytesIO(data), allow_pickle=False) as z:
        w = z["backbone" if "final" in r else "weights"]
        require(w.shape == (r["params"],) and np.isfinite(w).all(), "shape")
        require(
            digest(w) == (r["final"][1] if "final" in r else r["weight_digest"]),
            "raw weights",
        )
    return r


def transfer():
    root = HERE / "transfer"
    schedule = read(root / "protocol.json")["schedule"]
    require(len({tuple(job) for job in schedule}) == len(schedule) == 33, "A2 schedule")
    pairs = {}
    counts = {"clean": 42, "homoglyph": 20, "diacritic": 26, "property": 22}
    for seed, arch, mode in schedule:
        folder = root / f"{seed}-{arch}-{mode}"
        r = inference(folder)
        require(r["mixers"] == {"B1": "QQQQ", "H1": "DDDM"}[arch], "cycle")
        log = lines(folder / "steps.jsonl")
        require(
            len(log) == 80 and sum(not x["frozen"] for x in log) == r["final"][0],
            "updates",
        )
        if mode.startswith("staged"):
            require(
                r["initial"] == r["after_align"]
                and all(x["gate"] == 0 for x in log[:17]),
                "prealign",
            )
        if mode in ("staged", "staged-zero"):
            pairs.setdefault((arch, seed), set()).add(r["checkpoint"])
        pred = lines(folder / "predictions.jsonl")
        require(Counter(q["kind"] for q in pred) == counts, "question counts")
        for q in pred:
            require(
                int(np.argmax(q["logits"])) == q["pred"] and q["cache_error"] < 0.002,
                "score",
            )
        for k in counts:
            rows = [q for q in pred if q["kind"] == k]
            for key, field, offset in (
                (k, "pred", 0),
                (k + "_full", "unrestricted", 52),
            ):
                value = statistics.mean(q[field] == q["label"] + offset for q in rows)
                require(value == r["scores"][key], key)
    require(
        len(pairs) == 6 and all(len(v) == 1 for v in pairs.values()),
        "inference isolation",
    )


def tokenizer():
    root = HERE / "tokenizer"
    scores = read(root / "summary.json")
    require(len(scores) == 12, "tokenizer schedule")
    for key, values in scores.items():
        folder = root / key
        r = inference(folder)
        require(
            len(lines(folder / "steps.jsonl")) == 64 and values == r["test"],
            "tokenizer mismatch",
        )
        for name, expected in {"dev": r["dev"], **values}.items():
            pred = lines(folder / (name + ".jsonl"))
            lengths = [len(s.encode()) for s in read(root / (name + ".json"))]
            require([p["bytes"] for p in pred] == lengths, "target bytes")
            bits = math.fsum(b for p in pred for b in p["bits"])
            require(abs(bits / sum(lengths) - expected) < 1.0e-12, "bits per byte")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--a0", type=Path, default=HERE.parent / "bcir-uc8b-b1-slm1-study/h2-recall"
    )
    parser.add_argument(
        "--restore", type=Path, help="Write joined copies outside this archive"
    )
    args = parser.parse_args()
    names = inventory()
    recall(args.a0)
    transfer()
    tokenizer()
    if args.restore:
        materialize(args.restore, names)
    print(
        f"Verified {len(names)} files, 24 calibration, 12 development, 33 transfer, 12 tokenizer fits and 12 A0 matches."
    )
