"""Date and residence probes using the frozen Phase 2 readers and evidence service."""

import argparse
import collections
import csv
import re
import sys
import tempfile
from pathlib import Path

from independent import check as check_external

ROOT = Path(__file__).resolve().parent
PHASE2 = ROOT.parents[1] / "bcir-intel-phase2"
sys.path.insert(0, str(PHASE2))
import temporal
from temporal import c, lab

ARMS = ("phase2", "lessons", "slots")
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


def tsv(name):
    with (ROOT / name).open(encoding="utf-8", newline="") as stream:
        records = list(csv.DictReader(stream, delimiter="\t"))
    c.require([row["profile"] for row in records] == lab.SCRIPTS, "profile coverage")
    return records


class Extractor:
    """A fixed date grammar and two supervised spans per multilingual frame."""

    def __init__(self, previous):
        from bcir.hosted.training.unicode_normalize import nfc_lf

        self.previous = previous
        self.frames = []
        for row in tsv("lessons.tsv"):
            frame = nfc_lf(row["frame"])
            c.require(frame.count("«A»") == frame.count("«P»") == 1, "two slots")
            pattern = (
                re.escape(frame)
                .replace("«A»", r"«(?P<a>[^«»\s]+)»")
                .replace("«P»", r"«(?P<p>[^«»\s]+)»")
            )
            self.frames.append(re.compile(pattern))

    def extract(self, text):
        from bcir.hosted.training.unicode_normalize import nfc_lf
        from slm.evidence_batch import Query

        before = self.previous.extract(text)
        if before is not None:
            return before
        text = nfc_lf(text)
        m = re.fullmatch(r"As of ([0-9]{4}), did (\S+) call (\S+) home\?", text)
        if m:
            return Query(m[2], f"home@{m[1]}", m[3])
        groups = re.fullmatch(r"(?:([0-9]{4}) — |As of ([0-9]{4}), )(.+)", text)
        if not groups:
            return None
        answers = {
            Query(m["a"], f"home@{groups[1] or groups[2]}", m["p"])
            for frame in self.frames
            if (m := frame.fullmatch(groups[3]))
        }
        return answers.pop() if len(answers) == 1 else None


def make(lesson, names, updated=False):
    actor, home, moved = names["name"], names["old"], names["new"]
    recent = home if updated else moved
    tie, absent, other = (actor + n for n in ("1", "2", "3"))
    text = f"In 2002, {actor} lived in {home} and worked in S. In 2008, {actor} moved to {recent} and worked in Q."
    docs = [(actor, f"home@{year}", text) for year in (1999, 2005, 2010)]
    docs.extend(
        [
            (
                tie,
                "home@2010",
                f"In 2007, {tie} lived in {home} and worked in J. In 2007, {tie} lived in {moved} and worked in L.",
            ),
            (
                other,
                "home@2010",
                f"{other} wrote a review of the bus timetable for {moved}.",
            ),
        ]
    )

    def ask(who, place):
        return lesson["frame"].replace("«A»", f"«{who}»").replace("«P»", f"«{place}»")

    i = lab.SCRIPTS.index(lesson["profile"])
    choose_recent = i // 4 % 2 == 0
    location = moved if choose_recent else home
    unfamiliar = (
        f"In 2010, was {location} where {actor} hung their hat?",
        f"In 2010, did {actor} count {location} as home?",
        f"Was {location} home base for {actor} in 2010?",
        f"In 2010, did {actor} make their home in {location}?",
    )[i % 4]
    # The final field is the controlled answer key. The text extractor receives
    # only the first field, without profile, expected slots, kind or label.
    tasks = [
        (f"2010 — {ask(actor, moved)}", actor, 2010, moved, int(not updated)),
        (f"2005 — {ask(actor, moved)}", actor, 2005, moved, 0),
        (f"As of 2005, {ask(actor, home)}", actor, 2005, home, 1),
        (f"As of 2010, {ask(actor, home)}", actor, 2010, home, int(updated)),
        (
            f"As of 2010, did {actor} call {moved} home?",
            actor,
            2010,
            moved,
            int(not updated),
        ),
        (f"As of 2010, did {actor} call {home} home?", actor, 2010, home, int(updated)),
        (unfamiliar, actor, 2010, location, int(choose_recent != updated)),
        (
            f"Sometime in the 2000s, date unknown — {ask(actor, moved)}",
            actor,
            None,
            moved,
            2,
        ),
        (f"2010 — {ask(tie, home)}", tie, 2010, home, 2),
        (f"2010 — {ask(absent, moved)}", absent, 2010, moved, 2),
        (f"2010 — {ask(other, moved)}", other, 2010, moved, 2),
        (f"1999 — {ask(actor, home)}", actor, 1999, home, 2),
    ]
    return lab.capture(docs), tasks


def encode(output):
    return "".join(map(str, output.proposed)) + "/" + "".join(map(str, output.released))


def trial(runtime, extractor, lesson, names):
    import domain
    from db.sources import Registry
    from slm.evidence_batch import Query
    from slm.grounding import check_fact
    from unicode.offline_rag import Capture
    from unicode.rag_checks import ingest, reader

    profile = lesson["profile"]
    raw, tasks = make(lesson, names)
    rows = {}
    qs = []
    for question, actor, year, target, _ in tasks:
        slots = Query(actor, f"home@{year}", target) if year else None
        qs.extend(
            (extractor.previous.extract(question), extractor.extract(question), slots)
        )
    with tempfile.TemporaryDirectory() as tmp:
        now = [1]
        registry = Registry(Path(tmp))
        pub = ingest(
            registry, (Capture("file", "story", raw),), 1, lab.generation(profile)
        )
        engine = reader(registry, pub, lambda: now[0])
        out, confidences, _ = runtime.execute(engine, raw, qs, runtime.models)
        for i, (name, task) in enumerate(zip(KINDS, tasks, strict=True)):
            start = i * 3
            gold = task[-1]
            for j in range(start, start + 2):
                if qs[j] == qs[start + 2]:
                    c.require(
                        out[j] == out[start + 2]
                        and confidences[j] == confidences[start + 2],
                        "same request changed release, confidence or citation",
                    )
            states = [
                "missing" if q is None else "exact" if q == qs[start + 2] else "wrong"
                for q in qs[start : start + 2]
            ]
            rows[name] = [gold, states, *map(encode, out[start : start + 3])]
        # Same registry. Replace the later event and leave history unchanged.
        now[0] = 2
        registry = Registry(Path(tmp))
        revised, replay = make(lesson, names, True)
        pub = ingest(
            registry,
            (Capture("file", "story", revised),),
            2,
            lab.generation(profile),
            first=False,
        )
        active = reader(registry, pub, lambda: now[0])
        current = qs[1::3]
        changed, _, _ = runtime.execute(active, revised, current, runtime.models)
        old = out[1::3]
        stale_accepted = 0
        tested = 0
        for q, prior in zip(current, old, strict=True):
            if q and prior.allowed != 2:
                tested += 1
                allowed = check_fact(
                    engine,
                    prior.observed,
                    raw,
                    lambda text, q=q: domain.parse(text, *q.pair),
                    subject=q.subject,
                    relation=q.relation,
                    target=q.target,
                )
                stale_accepted += int(allowed != 2)
        return {
            "items": rows,
            "revised": [
                [task[-1], encode(d)] for task, d in zip(replay, changed, strict=True)
            ],
            "stale_tested": tested,
            "stale_accepted": stale_accepted,
            "proofs": c.sha(c.obj([lab.proof(d) for d in (*out, *changed)])),
        }


def known(extractor):
    from slm.evidence_batch import Query

    counts = collections.Counter()
    for world in temporal.data.challenges(lab.split(), lab.SCRIPTS):
        for kind, text, fields, _ in world["tasks"]:
            if kind == "idiom":
                c.require(
                    extractor.previous.extract(text) is None, "previous binding changed"
                )
                c.require(
                    extractor.extract(text) == Query(*fields), "known idiom mismatch"
                )
                counts[world["profile"]] += 1
    c.require(counts == {k: 200 for k in lab.SCRIPTS}, "known coverage")
    return counts


def audit(catalog, pairs):
    import experiment as ex

    rp, rows = c.catalog(catalog)
    values = []
    for lesson, names in pairs:
        for updated in (False, True):
            raw, tasks = make(lesson, names, updated)
            values.append(
                {
                    "profile": lesson["profile"],
                    "skill": "temporal",
                    "c": raw.decode(),
                    "q": "\n".join(task[0] for task in tasks),
                }
            )
    result = ex.audit.check_panels({"test": values}, rp, rows, c.verify_lock())
    return {
        p: {k: r["test"][k] for k in ("items", "ids", "bytes", "digest")}
        for p, r in result.items()
    }


def summarize(records):
    c.require(set(records) == set(lab.SCRIPTS), "profile coverage")
    result = {}
    for j, seed in enumerate(lab.SEEDS):
        metrics = {k: collections.Counter() for k in (*ARMS, "updates")}
        for lesson, names in zip(tsv("lessons.tsv"), tsv("names.tsv"), strict=True):
            entry = records[lesson["profile"]]
            items = entry["items"]
            c.require(
                set(items) == set(KINDS) and len(entry["revised"]) == len(KINDS),
                "task coverage",
            )
            metrics["updates"]["stale_proofs"] += entry["stale_tested"]
            metrics["updates"]["stale_accepted"] += entry["stale_accepted"]
            keys = make(lesson, names)[1]
            updates = make(lesson, names, True)[1]
            for i, kind in enumerate(KINDS):
                gold, states, *outcomes = items[kind]
                new_gold, new_result = entry["revised"][i]
                c.require((gold, new_gold) == (keys[i][-1], updates[i][-1]), "labels")
                c.require(
                    all(
                        re.fullmatch("[012]{3}/[012]{3}", y)
                        for y in (*outcomes, new_result)
                    ),
                    "classes",
                )
                c.require(
                    len(states) == 2 and set(states) <= {"missing", "exact", "wrong"},
                    "states",
                )
                for index, (arm, output) in enumerate(zip(ARMS, outcomes, strict=True)):
                    if arm != "slots":
                        c.require(
                            states[index] != "exact" or output == outcomes[-1],
                            "slot drift",
                        )
                        c.require(
                            states[index] != "missing" or output.endswith("/222"),
                            "unbound release",
                        )
                    m = metrics[arm]
                    proposal, pred = int(output[j]), int(output[4 + j])
                    c.require(pred == 2 or proposal == pred, "verifier override")
                    m["items"] += 1
                    m["correct"] += pred == gold
                    m["proposal_correct"] += proposal == gold
                    m["refusals"] += pred == 2
                    m["required_nulls"] += gold == 2
                    m["false_refusals"] += pred == 2 and gold != 2
                    m["unsupported"] += pred != 2 and gold == 2
                    m["lost"] += pred != gold and int(outcomes[0][4 + j]) == gold
                    if not kind.startswith("known"):
                        m["outside_known_items"] += 1
                        m["outside_known_correct"] += pred == gold
                    if kind.startswith("switch"):
                        m["switch_correct"] += pred == gold
                    m["unseen_correct"] += kind == "unseen" and gold == pred
                if kind in (
                    "earlier",
                    "switch_yes",
                    "current",
                    "switch_no",
                    "known_yes",
                    "known_no",
                ):
                    m = metrics["updates"]
                    old, new = int(outcomes[1][4 + j]), int(new_result[4 + j])
                    if gold == new_gold:
                        m["retention_tests"] += old == gold
                        m["forgotten"] += old == gold and new != gold
                    else:
                        m["corrections"] += 1
                        m["corrected"] += new == new_gold
                        m["stale_answers"] += new == gold
        result[str(seed)] = metrics
    return result


def review():
    data = c.read(ROOT / "date-review.json")
    c.require(
        len(data["questions"])
        == len(data["author"])
        == len(data["second_reader"])
        == 8,
        "review",
    )
    return {
        "items": 8,
        "agreement": sum(
            a == b for a, b in zip(data["author"], data["second_reader"], strict=True)
        ),
    }


def check(folder=ROOT):
    check_external(folder)
    report = c.read(folder / "controlled.json")
    c.require(report["review"] == review(), "annotation comparison")
    c.require(report["known_bindings"] == {p: 200 for p in lab.SCRIPTS}, "old idioms")
    c.require(report["counts"] == summarize(report["records"]), "summary mismatch")
    c.require(
        set(report["unicode"]) == set(lab.SCRIPTS)
        and all(
            item["items"] == 2 and item["ids"] > 0
            for item in report["unicode"].values()
        ),
        "scalar coverage",
    )
    for metrics in report["counts"].values():
        novel, changed = metrics["lessons"], metrics["updates"]
        c.require(
            novel["unsupported"] == novel["lost"] == 0, "unsupported or lost release"
        )
        c.require(
            changed["forgotten"]
            == changed["stale_answers"]
            == changed["stale_accepted"]
            == 0,
            "incorrect update",
        )
        c.require(
            changed["corrections"] == changed["corrected"] == 96
            and changed["stale_proofs"] == 144
            and changed["retention_tests"] == 48,
            "update coverage",
        )
    print("Comprehension counts and release checks passed")


def run(catalog, folder):
    from service import Runtime

    models = lab.load_models()
    runtime = Runtime(models, None)
    extractor = Extractor(temporal.fit()[0])
    pairs = list(zip(tsv("lessons.tsv"), tsv("names.tsv"), strict=True))
    known_bindings = known(extractor)
    parity = audit(catalog, pairs)
    records = {
        lesson["profile"]: trial(runtime, extractor, lesson, names)
        for lesson, names in pairs
    }
    lab.unchanged(models)
    report = {
        "records": records,
        "counts": summarize(records),
        "known_bindings": known_bindings,
        "review": review(),
        "unicode": parity,
    }
    expected = ROOT / "controlled.json"
    if expected.exists():
        c.require(report == c.read(expected), "changed release or evidence")
    folder.mkdir(parents=True, exist_ok=True)
    c.save(folder / "controlled.json", report)
    print(report["counts"]["101"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["run", "check"])
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--out", type=Path, default=ROOT)
    args = parser.parse_args()
    if args.mode == "check":
        check(args.out)
    elif args.catalog:
        run(args.catalog, args.out)
    else:
        parser.error("--catalog required")
