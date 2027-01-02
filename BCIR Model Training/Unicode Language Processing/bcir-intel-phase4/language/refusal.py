"""Fit a passage rejection rule on shuffled supervision, never answer keys."""

import argparse
import collections
import csv
import random
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PRIOR = ROOT.parents[1] / "bcir-intel-phase3" / "comprehension"
sys.path[:0] = [str(PRIOR), str(Path.cwd())]
import independent as ext
from database.tools.intel_driver.phase4.language import features, fit

SIZES = {"previous": 120, "fit": 180, "calibration": 64, "fresh": 100}
need = ext.require


def split(cache, parent):
    common = None
    for variant in ext.DIALECTS:
        digest, rows = ext.load(cache, variant)
        need(digest == parent["sha256"][variant], "input drift")
        common = set(rows) if common is None else common.intersection(rows)
    selected = {}
    for digest, url, n in sorted(
        (ext.sha(f"{u}#{i}".encode()), u, i) for u, i in common
    ):
        selected.setdefault(url, (digest, url, n))
    need(len(selected) >= sum(SIZES.values()), "insufficient independent URLs")
    ordered = iter(selected.values())
    return {name: [next(ordered) for _ in range(n)] for name, n in SIZES.items()}


def inputs(rows, keys):
    records = [rows[url, n] for _, url, n in keys]
    passages = [ext.normalize(row["flores_passage"]) for row in records]
    for i, row in enumerate(records):
        q = ext.normalize(row["question"])
        options = [ext.normalize(row[f"mc_answer{k}"]) for k in range(1, 5)]
        contexts = passages[i], passages[(i + 1) % len(records)]
        pair = tuple(features(q, options, text) for text in contexts)
        yield pair, q, options, contexts, row


# Six unsigned basis-point values. Store numerical supervision for a
# dependency-free fit and cutoff audit without distributing source text.
PACK = struct.Struct(">6H")


def packed(row):
    need(len(row) == 6 and all(0 <= v <= 10000 for v in row), "feature bounds")
    return PACK.pack(*row).hex()


def decoded(record):
    row = PACK.unpack(bytes.fromhex(record))
    need(packed(row) == record, "feature encoding")
    return row


def cross_script(gate):
    """Two-choice transfer control. No release, only the learned relevance score."""

    def read(path):
        with path.open(encoding="utf-8", newline="") as stream:
            return list(csv.DictReader(stream, delimiter="\t"))

    clauses = read(ROOT / "lessons.tsv")
    names = read(PRIOR / "names.tsv")
    scores = {}
    passed = collections.Counter()
    same = 0
    for lesson, pair in zip(clauses, names, strict=True):
        profile = pair["profile"]
        need(profile == lesson["profile"], "cross-script order")
        actor = pair["name"]
        query = "2010 — " + lesson["frame"].replace("«A»", f"«{actor}»").replace(
            "«P»", "«…»"
        )
        places = pair["old"], pair["new"]
        options = [ext.normalize(p) for p in places]
        records = scores[profile] = []
        for place in places:
            contexts = {
                "home": f"In 2010, {actor} lived in {place}.",
                "work": f"In 2010, {actor} worked in {place}.",
                "date": "In 2010, the library opened a branch.",
                "empty": "",
            }
            record = {}
            for kind, text in contexts.items():
                features_row = features(
                    ext.normalize(query), options, ext.normalize(text)
                )
                record[kind] = gate.score(features_row)
                passed[kind] += gate.apply(1, features_row)
            same += record["home"] == record["work"]
            records.append(record)
    need(len(scores) == 24 and passed["empty"] == 0, "controlled rejection")
    return {"scores": scores, "pass": passed, "identical_scores": same}


def run(cache, out):
    parent = ext.read(PRIOR / "independent.json")
    groups = split(cache, parent)
    training, dev = [], []
    alignment = {}
    for variant in ext.DIALECTS:
        _, rows = ext.load(cache, variant)
        pairs = [r[0] for r in inputs(rows, groups["fit"])]
        negatives = [r[0][1] for r in inputs(rows, groups["calibration"])]
        training.extend(pairs)
        dev.extend(negatives)
        alignment[variant] = {
            "fit": [packed(pos) + packed(neg) for pos, neg in pairs],
            "calibration": [packed(neg) for neg in negatives],
        }
    gate = fit(training, dev)
    print("Calibrated", gate, flush=True)
    result = {
        "ids": {
            k: [[h, ext.sha(u.encode())] for h, u, _ in v] for k, v in groups.items()
        },
        "cross_script": cross_script(gate),
        "alignment": alignment,
        "gate": {"weights": list(gate.weights), "cutoff": gate.cutoff},
        "accepted_dev": sum(gate.score(r) > gate.cutoff for r in dev),
        "observations": {},
    }
    for panel in ("previous", "fresh"):
        results = result["observations"][panel] = {}
        for variant in ext.DIALECTS:
            _, rows = ext.load(cache, variant)
            cases = results[variant] = []
            for pair, q, options, contexts, row in inputs(rows, groups[panel]):
                raw = [ext.rank(p, q, options, ext.grams) for p in (*contexts, "")]
                released = [
                    gate.apply(r, values)
                    for r, values in zip(
                        raw, (*pair, features(q, options, "")), strict=True
                    )
                ]
                cases.append(
                    [
                        "".join(
                            map(str, [int(row["correct_answer_num"]), *raw, *released])
                        ),
                        *(packed(point) for point in pair),
                    ]
                )
    result["counts"] = summarize(result)
    check(result)
    out.mkdir(parents=True, exist_ok=True)
    ext.save(out / "refusal.json", result)
    for name, row in result["counts"].items():
        print(name, row["total"], row["interval"])


def refit(result):
    pairs, negatives = [], []
    data = result["alignment"]
    need(set(data) == set(ext.DIALECTS), "training variants")
    for variant in ext.DIALECTS:
        rows = data[variant]
        need(
            {k: len(v) for k, v in rows.items()}
            == {k: SIZES[k] for k in ("fit", "calibration")},
            "supervision coverage",
        )
        for both in rows["fit"]:
            pairs.append((decoded(both[:24]), decoded(both[24:])))
        negatives.extend(map(decoded, rows["calibration"]))
    model = fit(pairs, negatives)
    need(
        result["gate"] == {"weights": list(model.weights), "cutoff": model.cutoff},
        "fit drift",
    )
    need(
        result["accepted_dev"]
        == sum(model.score(row) > model.cutoff for row in negatives),
        "calibration drift",
    )
    return model


def summarize(result):
    prev = ext.read(PRIOR / "independent.json")
    gate = refit(result)
    need(result["cross_script"] == cross_script(gate), "cross-script rejection drift")
    output = {}
    for panel in ("previous", "fresh"):
        rows = result["observations"][panel]
        need(set(rows) == set(ext.DIALECTS), "missing translation")
        counts = {}
        total = collections.Counter()
        n = SIZES[panel]
        by_source = [0] * n
        by_answer = [0] * n
        for variant, cases in rows.items():
            need(len(cases) == n, "missing test rows")
            t = collections.Counter()
            for i, (decisions, observed, substituted) in enumerate(cases):
                real, other = decoded(observed), decoded(substituted)
                need(
                    len(decisions) == 7 and set(decisions) <= set("01234"),
                    "choice range",
                )
                gold, a, b, c, d, e, f = decisions
                need(gold != "0" and c == f == "0", "missing answer key or context")
                need(int(d) == gate.apply(int(a), real), "intact choice")
                need(int(e) == gate.apply(int(b), other), "substituted choice")
                if panel == "previous":
                    old = prev["observations"][variant][i]
                    need(gold + a + b + c == old[0] + old[2:], "Phase 3 drift")
                t["items"] += 1
                t["lost_correct"] += a == gold and d == "0"
                t["avoided_wrong"] += a not in (gold, "0") and d == "0"
                t["aligned_pass"] += gate.apply(1, real)
                t["unrelated_pass"] += gate.apply(1, other)
                for name, answer, swapped in (("base", a, b), ("gate", d, e)):
                    t[name + "_correct"] += answer == gold
                    t[name + "_refuse"] += answer == "0"
                    t[name + "_wrong"] += answer not in ("0", gold)
                    t[name + "_unrelated_refuse"] += swapped == "0"
                by_source[i] += int(e == "0") - int(b == "0")
                by_answer[i] += int(d == gold) - int(a == gold)
            counts[variant] = t
            total.update(t)
        rng = random.Random(803)

        def interval(deltas, rng=rng, n=n):
            draws = sorted(sum(rng.choices(deltas, k=n)) for _ in range(2000))
            return [draws[49], draws[1949]]

        output[panel] = {
            "total": total,
            "profiles": counts,
            "interval": {
                "unrelated_refuse": interval(by_source),
                "correct": interval(by_answer),
            },
        }
    return output


def check(result=None):
    if result is None:
        result = ext.read(ROOT / "refusal.json")
    ids = result["ids"]
    need({k: len(v) for k, v in ids.items()} == SIZES, "split sizes")
    for field in (0, 1):
        need(
            len({r[field] for group in ids.values() for r in group})
            == sum(SIZES.values()),
            "split leakage",
        )
    need(
        [r[0] for r in ids["previous"]]
        == ext.read(PRIOR / "independent.json")["question_ids"],
        "previous URLs",
    )
    need(
        0 <= result["accepted_dev"] * 10 <= SIZES["calibration"] * len(ext.DIALECTS),
        "development cap",
    )
    need(set(result["observations"]) == {"previous", "fresh"}, "panel coverage")
    need(result["counts"] == summarize(result), "count drift")
    print("Lexical filter verified")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--cache", type=Path)
    p.add_argument("--out", type=Path, default=ROOT)
    args = p.parse_args()
    if args.cache:
        run(args.cache, args.out)
    else:
        check()
