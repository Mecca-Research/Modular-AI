"""Recompute frozen Hangul reader scores and vary only the two cross-field inputs."""

import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def key(fields):
    # Only the eight conjoining spellings in the frozen prompts are mapped.
    # Compare the canonical keys, retaining the bytes for the span checks.
    names = {
        "서울": "서울",
        "부산": "부산",
        "인천": "인천",
        "대전": "대전",
        "광주": "광주",
        "울산": "울산",
        "수원": "수원",
        "대구": "대구",
    }

    def canonical(value):
        for raw, nfc in names.items():
            value = value.replace(raw, nfc)
        return value

    return [canonical(field) for field in fields]


def similarity(left, right):
    def grams(word):
        return set(zip("^" + word, word + "$"))

    a, b = grams(left), grams(right)
    return len(a & b) / len(a | b)


def score(weights, inputs):
    """Single-candidate 4→16→2 MLP with exact GELU, evaluated in double precision."""

    def linear(name, values):
        return [
            bias + math.fsum(a * b for a, b in zip(row, values, strict=True))
            for row, bias in zip(weights[name + ".weight"], weights[name + ".bias"], strict=True)
        ]

    hidden = [0.5 * x * math.erfc(-x / math.sqrt(2)) for x in linear("body.0", inputs)]
    no, yes = linear("output", hidden)
    return 1 / (1 + math.exp(no - yes))


def controlled(weights):
    """Hold aligned bigrams fixed while varying overlap between two five-letter fields."""
    pool = "가나다라마바사아자차카타파하거너더러머버"
    panels = []
    for shared in range(5):
        counts = dict.fromkeys(("exact", "reversed", "wrong_subject", "wrong_relation"), 0)
        rows = []
        overlap = shared / (12 - shared)
        for offset in range(8):
            s = pool[offset:] + pool[:offset]
            subject = s[:5]
            relation = subject[:shared] + s[5 + shared : 10]
            candidates = {
                "exact": (subject, relation),
                "reversed": (relation, subject),
                "wrong_subject": (subject[:-1] + s[10], relation),
                "wrong_relation": (subject, relation[:-1] + s[11]),
            }
            for step in (1, -1):
                query = [subject[::step], relation[::step]]
                if similarity(*query) != overlap:
                    raise ValueError("wrong overlap")
                for arm, pair in candidates.items():
                    candidate = [s[::step] for s in pair]
                    features = [similarity(a, b) for a in query for b in candidate]
                    expected = {
                        "exact": [1, overlap, overlap, 1],
                        "reversed": [overlap, 1, 1, overlap],
                        "wrong_subject": [0.5, overlap, overlap, 1],
                        "wrong_relation": [1, overlap, overlap, 0.5],
                    }
                    if features != expected[arm]:
                        raise ValueError("wrong controlled features")
                    value = score(weights, features)
                    counts[arm] += int(value >= 0.5)
                    rows.append(
                        dict(
                            query=query,
                            candidate=candidate,
                            arm=arm,
                            features=features,
                            score=round(value, 6),
                        )
                    )
        panels.append(dict(shared_bigrams=shared, overlap=overlap, accepted=counts, rows=rows))
    return panels


def district_labels(weights):
    """Probe the reader on authored place labels outside the transfer and notice fixtures."""
    places = ("강남", "송파", "마포", "종로", "서초", "용산", "동작", "광진")
    relations = (("구청장", "부구청장"), ("구청", "주민센터"))
    panels = []
    for relation, alternative in relations:
        for suffix in ("", "구"):
            counts = dict.fromkeys(("exact", "wrong_subject", "wrong_relation", "reversed"), 0)
            rows = []
            for i, name in enumerate(places):
                subject = name + suffix
                other = places[(i + 1) % len(places)] + suffix
                query = key([subject, relation])
                for arm, candidate in (
                    ("exact", [subject, relation]),
                    ("wrong_subject", [other, relation]),
                    ("wrong_relation", [subject, alternative]),
                    ("reversed", [relation, subject]),
                ):
                    candidate = key(candidate)
                    if (query == candidate) != (arm == "exact"):
                        raise ValueError("invalid district control")
                    inputs = [similarity(a, b) for a in query for b in candidate]
                    value = score(weights, inputs)
                    counts[arm] += int(value >= 0.5)
                    rows.append(
                        dict(
                            arm=arm,
                            query=query,
                            candidate=candidate,
                            features=inputs,
                            score=round(value, 6),
                        )
                    )
            panels.append(dict(relation=relation, suffix=suffix, accepted=counts, rows=rows))
    return panels


def run(transfer):
    reader = ROOT.parent / "bcir-offline-rag-slm67/reader.json"
    weights = json.loads(reader.read_bytes())["weights"]
    results = json.loads((transfer / "Hangul-cases.json").read_bytes())
    arms = ("exact", "reversed", "shuffled", "wrong_relation")
    modes = ("observed", "zero_subject_relation", "zero_relation_subject", "zero_both")
    counts = {arm: dict.fromkeys(modes, 0) for arm in arms}
    changes = []
    for epoch in (0, 1):
        facts = [
            line.split("\t")
            for source in ("file", "download", "link")
            for line in (transfer / f"Hangul-{epoch}-{source}.tsv")
            .read_bytes()
            .decode()
            .splitlines()
        ]
        rows = [r for r in results if r["epoch"] == epoch and r["arm"] in arms]
        if len(rows) != 64 or {(r["case"], r["arm"]) for r in rows} != {
            (i, arm) for i in range(16) for arm in arms
        }:
            raise ValueError("incomplete single-candidate controls")
        for r in rows:
            (index,) = r["rows"]
            (logged,) = r["scores"]
            query = key(r["query"])
            candidate = key(facts[index][:2])
            if (query == candidate) != (r["arm"] == "exact"):
                raise ValueError("mislabeled Hangul control")
            features = [similarity(a, b) for a in query for b in candidate]
            scores = {}
            for mode, masked in zip(modes, ((), (1,), (2,), (1, 2)), strict=True):
                inputs = [0.0 if i in masked else v for i, v in enumerate(features)]
                value = score(weights, inputs)
                counts[r["arm"]][mode] += int(value >= 0.5)
                scores[mode] = round(value, 6)
                if mode == "observed" and (
                    not math.isclose(value, logged, abs_tol=2e-6)
                    or r["raw"] != (facts[index][2] if value >= 0.5 else None)
                ):
                    raise ValueError("inconsistent Hangul reader score")
            if any((v >= 0.5) != (r["arm"] == "exact") for v in scores.values()):
                changes.append(
                    dict(
                        epoch=epoch,
                        case=r["case"],
                        arm=r["arm"],
                        query=query,
                        features=features,
                        scores=scores,
                    )
                )
    return dict(
        threshold=0.5,
        rows_per_arm=32,
        accepted=counts,
        exceptions=changes,
        controlled=controlled(weights),
        districts=district_labels(weights),
    )


if __name__ == "__main__":
    detail = run(ROOT / "results/latin-v5/transfer")
    print(json.dumps(detail, sort_keys=True, ensure_ascii=False, indent=2))
