"""Recompute frozen Gurmukhi reader scores and vary only the two cross-field inputs."""

import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def key(fields):
    # Only canonical changes present in these fixture tokens. Never rewrite the source bytes.
    expand = str.maketrans({"ਲ਼": "ਲ਼", "ਸ਼": "ਸ਼", "ਖ਼": "ਖ਼", "ਗ਼": "ਗ਼", "ਜ਼": "ਜ਼", "ਫ਼": "ਫ਼"})
    return [field.translate(expand).replace("\u0a4d\u0a3c", "\u0a3c\u0a4d") for field in fields]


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


def run(transfer):
    reader = ROOT.parent / "bcir-offline-rag-slm67/reader.json"
    weights = json.loads(reader.read_bytes())["weights"]
    results = json.loads((transfer / "Gurmukhi-cases.json").read_bytes())
    arms = ("exact", "reversed", "shuffled", "wrong_relation")
    modes = ("observed", "zero_subject_relation", "zero_relation_subject", "zero_both")
    counts = {arm: dict.fromkeys(modes, 0) for arm in arms}
    changes = []
    for epoch in (0, 1):
        facts = [
            line.split("\t")
            for source in ("file", "download", "link")
            for line in (transfer / f"Gurmukhi-{epoch}-{source}.tsv")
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
                raise ValueError("mislabeled Gurmukhi control")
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
                    raise ValueError("inconsistent Gurmukhi reader score")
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
    return dict(threshold=0.5, rows_per_arm=32, accepted=counts, exceptions=changes)


if __name__ == "__main__":
    detail = run(ROOT / "results/latin-v5/transfer")
    print(json.dumps(detail, sort_keys=True, ensure_ascii=False, indent=2))
