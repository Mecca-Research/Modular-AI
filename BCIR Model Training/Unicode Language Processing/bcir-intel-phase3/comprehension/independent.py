"""Fixed four-choice lexical probes on the pinned Belebele test split."""

import argparse
import collections
import hashlib
import json
import random
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(Path.cwd()))
REVISION = "c8e56b6fb6e58e7000e648ffb8828375ac7c059b"
BASE = f"https://huggingface.co/datasets/facebook/belebele/resolve/{REVISION}/data/"
DIALECTS = [
    "eng_Latn",
    "ell_Grek",
    "rus_Cyrl",
    "hye_Armn",
    "kat_Geor",
    "heb_Hebr",
    "arb_Arab",
    "hin_Deva",
    "ben_Beng",
    "pan_Guru",
    "guj_Gujr",
    "ory_Orya",
    "tam_Taml",
    "tel_Telu",
    "kan_Knda",
    "mal_Mlym",
    "sin_Sinh",
    "tha_Thai",
    "lao_Laoo",
    "bod_Tibt",
    "kor_Hang",
]
N = 120
ARMS = ("words", "grams", "unrelated", "absent")


def require(condition, note):
    if not condition:
        raise ValueError(note)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def save(path, obj):
    path.write_bytes(
        json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2).encode() + b"\n"
    )


def read(path):
    return json.loads(path.read_bytes())


def fetch(cache):
    cache.mkdir(parents=True, exist_ok=True)
    for variant in DIALECTS:
        name = variant + ".jsonl"
        path = cache / name
        if not path.exists():
            with urllib.request.urlopen(BASE + name, timeout=30) as stream:
                raw = stream.read()
            require(len(raw.splitlines()) == 900, variant)
            path.write_bytes(raw)
            print(name, sha(raw)[:10], flush=True)


def load(cache, variant):
    raw = (cache / (variant + ".jsonl")).read_bytes()
    rows = [json.loads(line) for line in raw.splitlines()]
    keyed = {(r["link"], int(r["question_number"])): r for r in rows}
    require(len(keyed) == len(rows) == 900, variant + " question IDs")
    return sha(raw), keyed


def select(cache):
    keys = None
    inputs = {}
    for variant in DIALECTS:
        inputs[variant], rows = load(cache, variant)
        keys = set(rows) if keys is None else keys.intersection(rows)
    ranked = sorted((sha(f"{url}#{n}".encode()), url, n) for url, n in keys)
    selected = {}
    for digest, url, n in ranked:
        selected.setdefault(url, (digest, n))
        if len(selected) == N:
            break
    require(len(selected) == N, "insufficient common questions")
    return inputs, {digest: (url, n) for url, (digest, n) in selected.items()}


def choose(scores):
    top = max(scores)
    return scores.index(top) + 1 if top > 0 and scores.count(top) == 1 else 0


def tokens(text):
    return set(text.split())


def grams(text):
    return {text[i : i + 3] for i in range(len(text) - 2)}


def rank(passage, q, answers, transform):
    """Question-conditioned overlap. Fixed-size integer ratios avoid score-order drift."""
    query = transform(q)
    words = transform(passage)
    # Overlapping code-point windows avoid assuming a word-segmented script.
    candidates = [transform(passage[i : i + 160]) for i in range(0, len(passage), 80)]
    if not candidates:
        return 0
    local = max(candidates, key=lambda region: len(region & query))
    scores = []
    for answer in answers:
        features = transform(answer) - query
        hits = len(words & features) + len(local & features)
        scores.append((hits * 1000000) // max(1, len(features)))
    return choose(scores)


def normalize(text):
    from bcir.hosted.training.unicode_normalize import packaged

    engine = packaged().engine
    return " ".join(
        engine.normalize("NFC", engine.casefold(engine.normalize("NFC", text))).split()
    )


def evaluate(rows, selected):
    cases = [rows[key] for key in selected.values()]
    passages = [normalize(r["flores_passage"]) for r in cases]
    outputs = []
    for i, row in enumerate(cases):
        question = normalize(row["question"])
        answers = [normalize(row[f"mc_answer{j}"]) for j in range(1, 5)]
        options = [
            (passages[i], tokens),
            (passages[i], grams),
            (passages[(i + 1) % N], grams),
            ("", grams),
        ]
        decisions = [rank(passage, question, answers, fn) for passage, fn in options]
        outputs.append(
            str(int(row["correct_answer_num"])) + "".join(map(str, decisions))
        )
    return outputs


def summarize(observations):
    require(set(observations) == set(DIALECTS), "coverage")
    pooled = {arm: collections.Counter() for arm in ARMS}
    breakdown = {}
    for variant, cases in observations.items():
        require(len(cases) == N, "wrong item count")
        stats = {arm: collections.Counter() for arm in ARMS}
        for row in cases:
            require(
                len(row) == 5 and row[0] in "1234" and set(row) <= set("01234"),
                "decision",
            )
            require(row[-1] == "0", "release without passage")
            for arm, pred in zip(ARMS, row[1:], strict=True):
                tally = stats[arm]
                tally["items"] += 1
                tally["correct"] += int(pred == row[0])
                tally["refused"] += int(pred == "0")
                tally["wrong"] += int(pred not in ("0", row[0]))
        for arm, counts in stats.items():
            pooled[arm].update(counts)
        breakdown[variant] = stats
    # A sample index selects a whole parallel source across all variants.
    paired = []
    for i in range(N):
        row = [observations[variant][i] for variant in DIALECTS]
        paired.append(
            sum(int(case[0] == case[2]) - int(case[0] == case[1]) for case in row)
        )
    rng = random.Random(52719)
    draws = sorted(sum(rng.choices(paired, k=N)) for _ in range(2000))
    return {
        "total": pooled,
        "profiles": breakdown,
        "trigram_minus_word": {
            "denominator": N * len(DIALECTS),
            "delta": sum(paired),
            "low": draws[49],
            "high": draws[1949],
        },
    }


def run(cache, folder):
    inputs, selected = select(cache)
    expected = ROOT / "independent.json"
    if expected.exists():
        record = read(expected)
        require(
            record["sha256"] == inputs and list(selected) == record["question_ids"],
            "input drift",
        )
    rows = {}
    for variant in DIALECTS:
        raw, records = load(cache, variant)
        require(raw == inputs[variant], "source changed")
        rows[variant] = evaluate(records, selected)
    report = {
        "revision": REVISION,
        "sha256": inputs,
        "question_ids": list(selected),
        "observations": rows,
        **summarize(rows),
    }
    if expected.exists():
        require(report == read(expected), "replay mismatch")
    folder.mkdir(parents=True, exist_ok=True)
    save(folder / "independent.json", report)
    print(report["total"])


def check(folder=ROOT):
    report = read(folder / "independent.json")
    require(
        report["revision"] == REVISION and set(report["sha256"]) == set(DIALECTS),
        "source",
    )
    require(len(set(report["question_ids"])) == len(report["question_ids"]) == N, "IDs")
    for k, value in summarize(report["observations"]).items():
        require(value == report[k], k + " mismatch")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["fetch", "run", "check"])
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--out", type=Path, default=ROOT)
    args = parser.parse_args()
    if args.mode == "check":
        check(args.out)
    elif not args.cache:
        parser.error("--cache required")
    elif args.mode == "fetch":
        fetch(args.cache)
    else:
        run(args.cache, args.out)
