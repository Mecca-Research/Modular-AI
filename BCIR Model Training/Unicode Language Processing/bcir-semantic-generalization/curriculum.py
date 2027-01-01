"""Developer exercise for a teacher interface. No fitting, test inputs or external teacher."""

import argparse
import collections
from dataclasses import dataclass, replace
from pathlib import Path

import lab
from lab import SEEDS, c

LESSONS = {
    "bind": "Contrast the same person at different workplaces and dates.",
    "source": "Swap the supporting span for a neighboring record and recheck its subject.",
    "route": "Require the selected candidate or null on incomplete evidence.",
    "release": "Contrast an affirmative question with its negation and an unsupported query.",
}


@dataclass(frozen=True)
class Event:
    fields: tuple
    span: tuple | None
    selected: int
    result: int


def expected(raw, fields, label):
    # Independent of the reader's ranking. The controlled data supplies an
    # annotation. Only supported questions with a unique row have a span.
    if label == 2:
        return Event(tuple(fields), None, 2, 2)
    prefix = ("\t".join(fields[:2]) + "\t").encode()
    matches = []
    offset = 0
    for row in raw.splitlines(keepends=True):
        if row.startswith(prefix):
            matches.append((c.sha(raw), offset + len(prefix), offset + len(row) - 1))
        offset += len(row)
    c.require(len(matches) == 1, "needs human adjudication")
    return Event(tuple(fields), matches[0], 0, label)


def critique(observed, annotation):
    if observed.fields != annotation.fields:
        return "bind"
    if observed.span != annotation.span:
        return "source"
    if observed.selected != annotation.selected:
        return "route"
    if observed.result != annotation.result:
        return "release"
    return "pass"


def faults(event):
    who, rel, target, neg = event.fields
    yield "bind", replace(event, fields=(who, rel, target, not neg))
    yield "bind", replace(event, fields=(target, rel, who, neg))
    yield "bind", replace(event, fields=(who, rel.split("@")[0] + "@1900", target, neg))
    if event.span:
        h, lo, hi = event.span
        yield "source", replace(event, span=(h, lo + 1, hi))
    else:
        yield "source", replace(event, span=("0" * 64, 1, 2))
    yield "route", replace(event, selected=(event.selected + 1) % 3)
    yield "release", replace(event, result=(event.result + 1) % 3)


def measure():
    models = lab.load_models()
    import domain

    profiles = {}
    for profile, group in lab.batches(lab.split()):
        raw, worlds = lab.bundle(group)
        # Only publicly available controlled material. No silver passage labels.
        tasks = [t for _, t in worlds if t[0] != "prose"]
        queries = [domain.extract(q) for _, q, _, _ in tasks]
        counts = collections.Counter()
        with lab.catalog(profile, raw) as (engine, _):
            out, _, _ = lab.execute(engine, raw, queries, models)
            predictions, _ = lab.forward(
                models,
                [domain.features(q, d.observed.value) for q, d in zip(queries, out, strict=True)],
            )
            for task, q, d, preds in zip(tasks, queries, out, predictions, strict=True):
                _, _, fields, label = task
                teacher = expected(raw, fields, label)
                pin = d.observed.citation
                for j in range(len(SEEDS)):
                    choice = preds[j][3]
                    span = (pin.sha256, pin.begin, pin.end) if choice == 0 and pin else None
                    event = Event(
                        (q.subject, q.relation, q.target, q.negative), span, choice, d.released[j]
                    )
                    verdict = critique(event, teacher)
                    counts["student_" + verdict] += 1
                    for reason, probe in faults(teacher):
                        c.require(critique(probe, teacher) == reason, "uncaught mutation")
                        counts["injected_" + reason] += 1
        profiles[profile] = counts
    lab.unchanged(models)
    return dict(public_profiles=profiles, lessons=LESSONS)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    args = ap.parse_args()
    result = measure()
    c.save(args.out, result)
    print(
        sum(
            (collections.Counter(v) for v in result["public_profiles"].values()),
            collections.Counter(),
        )
    )
