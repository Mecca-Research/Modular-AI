"""Frozen-reader replay and a new controlled multilingual residence panel."""

import argparse
import collections
import csv
import hashlib
import io
import re
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
PRIOR = ROOT.parents[1] / "bcir-intel-phase3"
sys.path.append(str(Path.cwd()))
from database.tools.intel_driver.phase4.language import Residence

sys.path.insert(0, str(PRIOR / "comprehension"))
import controlled as old
from controlled import c, lab, temporal

FROZEN = old.make
ARMS = "phase3", "phase4", "slots"
KINDS = (
    "current",
    "earlier",
    "switch_yes",
    "switch_no",
    "known_yes",
    "known_no",
    "unseen",
    "vague",
    "tie",
    "absent",
    "unrelated",
    "future",
)
need = c.require


def lessons():
    with (ROOT / "lessons.tsv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream, delimiter="\t"))
    for a, b in zip(rows, old.tsv("lessons.tsv"), strict=True):
        need(
            a["profile"] == b["profile"] and a["frame"] != b["frame"], "lesson coverage"
        )
    return rows


class Extension:
    """Unchanged Phase 3 route first, then the two composition exercises."""

    def __init__(self, previous):
        self.previous = previous
        self.local = Residence(
            [r["frame"] for r in lessons()],
            ["{year} — {body}", "At the end of {year}, {body}"],
        )
        self.english = temporal.Grammar(
            [
                (
                    "In 2001, ",
                    "was R where X hung their hat",
                    "",
                    ("X", "home@2001", "R", False),
                ),
                (
                    "In 2001, ",
                    "did X count R as home",
                    "",
                    ("X", "home@2001", "R", False),
                ),
                (
                    "",
                    "was R home base for X",
                    " in 2001",
                    ("X", "home@2001", "R", False),
                ),
                (
                    "In 2001, ",
                    "did X make their home in R",
                    "",
                    ("X", "home@2001", "R", False),
                ),
            ]
        )

    def extract(self, text):
        from slm.evidence_batch import Query

        known = self.previous.extract(text)
        if known is not None:
            return known
        binding = self.local.bind(text)
        return Query(*binding) if binding else self.english.extract(text)


def make(lesson, names, updated=False):
    # Reverse the places so a previous release cannot answer by memorized name order.
    swapped = dict(names, old=names["new"], new=names["old"])
    raw, items = FROZEN(lesson, swapped, updated)
    actor, home, moved = swapped["name"], swapped["old"], swapped["new"]
    i = lab.SCRIPTS.index(lesson["profile"])
    for j in (2, 3):
        q, *fields = items[j]
        items[j] = (q.replace("As of ", "At the end of "), *fields)
    for j, place in ((4, moved), (5, home)):
        # Each sentence pairs a familiar clause with its *other* date envelope.
        q = (
            f"Was {place} where {actor} hung their hat in 2010?",
            f"Did {actor} count {place} as home in 2010?",
            f"In 2010, was {place} home base for {actor}?",
            f"Did {actor} make their home in {place} in 2010?",
        )[i % 4]
        items[j] = (q, *items[j][1:])
    place = moved if i // 2 % 2 else home
    q = (
        f"In 2010, was {place} where {actor} laid their head at night?",
        f"Was {place} where {actor} had their nest in 2010?",
    )[i % 2]
    items[6] = (q, actor, 2010, place, int((place == moved) != updated))
    return raw, items


def worksheet():
    """Assign IDs using only reviewer-visible fields. Avoid encoding task order."""
    rows = []
    for lesson, pair in zip(lessons(), old.tsv("names.tsv"), strict=True):
        need(lesson["profile"] == pair["profile"], "review coverage")
        raw, tasks = make(lesson, pair)
        docs = [line.split("\t") for line in raw.decode().splitlines()]
        for question, subject, *_ in tasks:
            # Use all evidence for this subject, even for an unbound date.
            # Multiple dated lookup keys may point to the very same timeline.
            texts = dict.fromkeys(text for actor, _, text in docs if actor == subject)
            fields = (lesson["profile"], lesson["language"], " ".join(texts), question)
            digest = hashlib.sha256("\t".join(fields).encode()).hexdigest()
            rows.append((digest[:16], *fields, "", "", "", ""))
    need(len(rows) == len({row[0] for row in rows}) == 288, "unique reviewer IDs")
    stream = io.StringIO()
    writer = csv.writer(
        stream, quoting=csv.QUOTE_ALL, delimiter="\t", lineterminator="\n"
    )
    writer.writerow(
        (
            "id",
            "profile_script",
            "profile_language",
            "evidence",
            "question",
            "answer",
            "natural",
            "unambiguous",
            "correction_or_note",
        )
    )
    writer.writerows(sorted(rows))
    return stream.getvalue()


def summarize(records, generator, frames):
    need(set(records) == set(lab.SCRIPTS), "reader coverage")
    summaries = {}
    for j, seed in enumerate(lab.SEEDS):
        tally = {name: collections.Counter() for name in (*ARMS, "changes")}
        for lesson, names in zip(frames, old.tsv("names.tsv"), strict=True):
            profile = records[lesson["profile"]]
            need(
                set(profile["items"]) == set(KINDS)
                and len(profile["revised"]) == len(KINDS),
                "kinds",
            )
            need(re.fullmatch("[a-f0-9]{64}", profile["proofs"]), "proof digest")
            before = generator(lesson, names)[1]
            after = generator(lesson, names, True)[1]
            change = tally["changes"]
            change["stale_tested"] += profile["stale_tested"]
            change["stale_accepted"] += profile["stale_accepted"]
            for i, kind in enumerate(KINDS):
                gold, bindings, *outputs = profile["items"][kind]
                revised, output = profile["revised"][i]
                need([gold, revised] == [before[i][-1], after[i][-1]], "gold drift")
                need(
                    all(
                        re.fullmatch("[012]{3}/[012]{3}", v) for v in (*outputs, output)
                    ),
                    "classes",
                )
                need(
                    len(bindings) == 2 and set(bindings) <= {"exact", "missing"},
                    "binding",
                )
                for arm, state in enumerate(bindings):
                    need(
                        outputs[arm] == outputs[-1]
                        if state == "exact"
                        else outputs[arm].endswith("/222"),
                        "route drift",
                    )
                for arm, row in zip(ARMS, outputs, strict=True):
                    pred = int(row[4 + j])
                    m = tally[arm]
                    need(pred == 2 or pred == int(row[j]), "override")
                    m["items"] += 1
                    m["correct"] += pred == gold
                    m["refused"] += pred == 2
                    m["unsupported"] += pred != 2 and gold == 2
                    m["false_refusals"] += pred == 2 and gold != 2
                    m["lost"] += pred != gold and int(outputs[0][4 + j]) == gold
                    m["correct_" + kind] += pred == gold
                prior, now = int(outputs[1][4 + j]), int(output[4 + j])
                need(now == 2 or now == int(output[j]), "revised override")
                if gold == 2:
                    change["unsupported"] += now != 2
                elif prior == gold:
                    if gold == revised:
                        change["retained_tests"] += 1
                        change["forgotten"] += now != revised
                    else:
                        change["correction_tests"] += 1
                        change["corrected"] += now == revised
                        change["stale_answers"] += now == gold
        summaries[str(seed)] = tally
    return summaries


def check(result=None):
    if result is None:
        result = c.read(ROOT / "residence.json")
    need(
        worksheet() == (ROOT / "human-review.tsv").read_text(encoding="utf-8"),
        "review packet drift",
    )
    review = c.read(ROOT / "review.json")
    questions = (ROOT / "review.txt").read_text(encoding="utf-8").splitlines()[1:]
    need(
        len(review["author"])
        == len(review["reader"])
        == len(review["notes"])
        == len(questions)
        == 9
        and set(review["author"] + review["reader"]) <= set(review["codes"])
        and all(q.startswith(f"{i}. ") for i, q in enumerate(questions, 1)),
        "review",
    )
    previous = c.read(PRIOR / "comprehension/controlled.json")
    need(result["previous"] == c.sha(c.obj(previous["records"])), "frozen replay")
    need(result["known"] == previous["known_bindings"], "previous bindings")
    for panel, gen, frames, expected in (
        ("repaired", FROZEN, old.tsv("lessons.tsv"), 288),
        ("new", make, lessons(), 264),
    ):
        rows = result[panel]
        if panel == "repaired":
            for script, profile in previous["records"].items():
                for name, prior in profile["items"].items():
                    current = rows["records"][script]["items"][name]
                    need(
                        current[1][0] == prior[1][1]
                        and current[2] == prior[3]
                        and current[4] == prior[4],
                        "Phase 3 prediction drift",
                    )
        need(rows["counts"] == summarize(rows["records"], gen, frames), "count drift")
        for count in rows["counts"].values():
            extended, change = count["phase4"], count["changes"]
            need(
                extended["correct"] == expected
                and extended["correct_unseen"] == expected - 264
                and count["slots"]["correct"] == 288,
                "answers",
            )
            need(extended["lost"] == extended["unsupported"] == 0, "regression")
            need(
                change["stale_accepted"]
                == change["stale_answers"]
                == change["forgotten"]
                == change["unsupported"]
                == 0,
                "revision drift",
            )
            need(
                change["stale_tested"] == expected - 120
                and change["retained_tests"] == 48,
                "check coverage",
            )
            need(
                change["correction_tests"] == change["corrected"] == expected - 168,
                "corrections",
            )
    need(
        set(result["unicode"]) == set(lab.SCRIPTS)
        and all(
            item["items"] == 2 and item["ids"] > 0
            for item in result["unicode"].values()
        ),
        "scalar parity",
    )
    print("Residence and revision records verified")


def run(catalog, out):
    sys.path.insert(0, str(PRIOR / "service"))
    import paired

    models = lab.load_models()
    runtime = paired.Runtime(models, None)
    previous = old.Extractor(temporal.fit()[0])
    extractor = Extension(previous)
    pairs = list(zip(old.tsv("lessons.tsv"), old.tsv("names.tsv"), strict=True))
    replay = {a["profile"]: old.trial(runtime, previous, a, b) for a, b in pairs}
    need(
        replay == c.read(PRIOR / "comprehension/controlled.json")["records"],
        "regression",
    )
    print("288 prior items replayed", flush=True)
    report = {"previous": c.sha(c.obj(replay)), "known": old.known(previous)}
    for panel, gen, frames in (
        ("repaired", FROZEN, old.tsv("lessons.tsv")),
        ("new", make, lessons()),
    ):
        pairs = list(zip(frames, old.tsv("names.tsv"), strict=True))
        with patch.object(old, "make", gen):
            if panel == "new":
                report["unicode"] = old.audit(catalog, pairs)
            records = {
                a["profile"]: old.trial(runtime, extractor, a, b) for a, b in pairs
            }
        counts = summarize(records, gen, frames)
        report[panel] = {"records": records, "counts": counts}
        print(panel, counts["101"], flush=True)
    lab.unchanged(models)
    check(report)
    out.mkdir(exist_ok=True, parents=True)
    c.save(out / "residence.json", report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--catalog", type=Path)
    mode.add_argument("--worksheet", type=Path)
    parser.add_argument("--out", type=Path, default=ROOT)
    args = parser.parse_args()
    if args.worksheet:
        args.worksheet.write_bytes(worksheet().encode())
    elif args.catalog:
        run(args.catalog, args.out)
    else:
        check()
