"""Composition from annotated questions. The old trace stays unchanged."""

import argparse
import collections
import csv
import gzip
import hashlib
import json
import re
import sys
from pathlib import Path
from unittest.mock import patch

import temporal_data as data

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "bcir-intel-phase1"))
from phase import PRIOR, c, lab

PANELS = ("repair", "controls", "letters")
ARMS = ("previous", "composed", "slots")
COUNTS = (3000, 2400, 128)
BINDINGS = ("exact", "missing", "wrong")


def question(prefix, clause, suffix):
    line = prefix + clause + suffix + "?"
    return line[0].upper() + line[1:]


class Grammar:
    """Two supervised substitutions, with ambiguity resolved by refusal."""

    def __init__(self, lessons):
        frames = set()
        rules = {}
        for prefix, clause, suffix, (who, relation, place, negative) in lessons:
            role, year = relation.split("@")
            c.require(who != place and clause.count(who) == clause.count(place) == 1, "spans")
            c.require((prefix + suffix).count(year) == 1, "date span")
            frame = re.escape(prefix) + "(?P<clause>.+)" + re.escape(suffix)
            frames.add(frame.replace(year, "(?P<year>[0-9]{4})"))
            pattern = re.escape(clause)
            for slot, name in ((who, "subject"), (place, "target")):
                pattern = pattern.replace(re.escape(slot), rf"(?P<{name}>[^\s,?]+)")
            rules.setdefault(pattern, set()).add((role, negative))
        self.frames = [re.compile(f) for f in sorted(frames)]
        self.rules = [(re.compile(k), labels) for k, labels in sorted(rules.items())]

    def extract(self, question):
        import domain
        from bcir.hosted.training.unicode_normalize import nfc_lf
        from slm.evidence_batch import Query

        old = domain.extract(question)
        if old is not None:
            return old
        text = nfc_lf(question)
        if not text.endswith("?"):
            return None
        candidates = set()
        for frame in self.frames:
            parts = frame.fullmatch(text[:-1])
            if parts:
                phrase = parts["clause"]
                for rule, labels in self.rules:
                    m = rule.fullmatch(phrase[0].lower() + phrase[1:])
                    if m:
                        for role, negative in labels:
                            candidates.add(
                                Query(
                                    m["subject"], role + "@" + parts["year"], m["target"], negative
                                )
                            )
        return candidates.pop() if len(candidates) == 1 else None


def dateline(text, subject, relation):
    """Transcribe the printed heading and check the cutoff. Accept one line only."""
    q = re.fullmatch(r"letter@([0-9]{4})", relation)
    m = re.fullmatch(
        r"(\S+) \| ([A-Z]{3,}), ([A-Za-z_., ]{0,45})[A-Z][a-z]{2,9}\.? +"
        r"[0-9]{1,2}(?:st|th|rd|d|nd)?, *(18[0-9]{2})\.?_?",
        text,
    )
    if q and m and m[1] == subject and int(m[4]) <= int(q[1]):
        return subject, relation, m[2]
    return None


def fit():
    from slm.evidence_batch import Query

    lessons = list(data.lessons(lab.split()))
    grammar = Grammar(lessons)
    c.require((len(lessons), len(grammar.frames), len(grammar.rules)) == (1536, 3, 8), "inventory")
    for pre, clause, end, fields in lessons:
        c.require(grammar.extract(question(pre, clause, end)) == Query(*fields), "lesson mismatch")
    return grammar, c.sha(c.obj(lessons))


def public():
    """Open tests for exact span extraction, ambiguity and evidence binding."""
    c.init_paths()
    grammar, _ = fit()
    for q in (
        "By 2022, had A made B or C their home?",
        "By 2022, had A made B their home? trailing",
        "By 2022, had A made B their home by 2023?",
        "By 20, had A made B their home?",
        "By 2022, had A not not made B their home?",
        "By 2022, had A made B their home",
    ):
        c.require(grammar.extract(q) is None, "invalid temporal parse")
    row = ("", "had A made B their home", " by 1998", ("A", "home@1998", "B", False))
    clash = Grammar([row, (*row[:3], ("A", "work@1998", "B", False))])
    c.require(clash.extract(question(*row[:3])) is None, "ambiguous lesson")
    for record in data.datelines()[0]:
        value = "A | " + record["text"]
        year = record["year"]
        rel = f"letter@{year}"
        c.require(dateline(value, "A", rel) == ("A", rel, record["place"]), "transcription")
        c.require(dateline(value, "B", rel) is None, "wrong author")
        c.require(dateline(value, "A", f"letter@{year - 1}") is None, "future heading")
        c.require(dateline(value + " etc.", "A", rel) is None, "unparsed text")
    print("Temporal lessons and malformed controls passed", flush=True)


def decision(out, confidence):
    return [out.proposed, out.released, confidence, lab.proof(out)]


def observe(runtime, profile, raw, requests):
    with lab.catalog(profile, raw) as (engine, _):
        out, confidence, _ = runtime.execute(engine, raw, requests, runtime.models)
    return [decision(d, p) for d, p in zip(out, confidence, strict=True)]


def binding(query, slots):
    return "missing" if query is None else "exact" if query == slots else "wrong"


def repair_requests(runtime, grammar, worlds, trace):
    """Reuse committed observations only when the complete query remains unchanged."""
    import domain
    from slm.evidence_batch import Query

    with gzip.open(trace) as f:
        for profile, group in lab.batches(worlds):
            raw, tasks = lab.bundle(group)
            pending = {}
            records = []
            for i, (_, (kind, q, fields, gold)) in enumerate(tasks):
                original = json.loads(next(f))
                old, proposed, slots = domain.extract(q), grammar.extract(q), Query(*fields)
                c.require(
                    (profile, kind, gold, binding(old, slots))
                    == (
                        original["profile"],
                        original["kind"],
                        original["gold"],
                        original["extract"],
                    ),
                    "unaligned trace",
                )
                c.require(proposed == slots, "amended query mismatch")
                if proposed != old:
                    c.require(
                        old is None and kind == "changed" and proposed == slots,
                        "unexpected old binding change",
                    )
                    pending[i] = proposed
                records.append((kind, gold, original))
            for i, new in zip(
                pending, observe(runtime, profile, raw, list(pending.values())), strict=True
            ):
                old = records[i][-1]
                c.require(
                    c.obj(new) == c.obj(old["slots"]), "proposal, confidence, answer or proof drift"
                )
                old["composed"] = new
            for kind, gold, record in records:
                yield (
                    "repair",
                    profile,
                    kind,
                    gold,
                    (record["extract"], "exact", "exact"),
                    (record["text"], record.get("composed", record["text"]), record["slots"]),
                )
        c.require(next(f, None) is None, "unconsumed baseline records")


def transfer_requests(runtime, grammar, worlds):
    import domain
    from slm.evidence_batch import Query

    old_parse = domain.parse

    def parse(text, subject, relation):
        if relation.startswith("letter@"):
            return dateline(text, subject, relation)
        return old_parse(text, subject, relation)

    for profile, group in lab.batches(worlds):
        raw, tasks = lab.bundle(group)
        triples = [
            (domain.extract(q), grammar.extract(q), Query(*fields))
            for _, (_, q, fields, _) in tasks
        ]
        # Readers and verifier call the same trusted adapter during this one batch.
        with patch.object(domain, "parse", parse):
            rows = observe(runtime, profile, raw, [q for triple in triples for q in triple])
        for i, (w, (kind, _, _, gold)) in enumerate(tasks):
            bindings = tuple(binding(q, triples[i][2]) for q in triples[i])
            yield w["panel"], profile, kind, gold, bindings, rows[3 * i : 3 * i + 3]
        if group[-1]["panel"] == "letters" and group[-1]["family"] == worlds[-1]["family"]:
            print(profile, "temporal transfer", flush=True)


COLS = ("panel", "profile", "kind", "gold", "old_query", "new_query", *ARMS, "n")


def collect(records, counts):
    digest = hashlib.sha256()
    for panel, profile, kind, gold, bindings, outputs in records:
        digest.update(c.obj((panel, profile, kind, gold, bindings, outputs)) + b"\n")
        encoded = []
        for state, output in zip(bindings, outputs, strict=True):
            if state == "exact":
                c.require(c.obj(output) == c.obj(outputs[2]), "exact query changed proof")
            if state == "missing":
                c.require(output[3] is None, "proof for a missing query")
            encoded.append("/".join("".join(map(str, layer)) for layer in output[:2]))
        counts[(panel, profile, kind, gold, *bindings[:2], *encoded)] += 1
    return digest.hexdigest()


def counters():
    return {
        "proposal": [[0] * 3 for _ in range(3)],
        "release": [[0] * 3 for _ in range(3)],
        **dict.fromkeys(
            (
                *BINDINGS,
                "items",
                "correct",
                "abstained",
                "unsupported",
                "refused_answerable",
                "gained",
                "lost",
            ),
            0,
        ),
    }


def summarize(rows):
    """Keep readers separate. An item contributes once to each paired table."""
    result = {
        panel: {arm: {str(seed): counters() for seed in lab.SEEDS} for arm in ARMS}
        for panel in PANELS
    }
    coverage = collections.Counter()
    for row in rows:
        name, profile, kind, gold, before, after, *choices, count = row
        n, label = int(count), int(gold)
        c.require(n > 0 and label in range(3) and len(choices) == 3, "outcome counts")
        c.require(before in BINDINGS and after in BINDINGS, "invalid binding")
        c.require(all(re.fullmatch("[012]{3}/[012]{3}", out) for out in choices), "class encoding")
        c.require(name in PANELS and profile in lab.SCRIPTS, "unknown panel")
        if name == "repair":
            c.require(
                after == "exact"
                and (before == "exact" or (before == "missing" and kind == "changed")),
                "unexpected old query",
            )
        coverage[name, profile] += n
        for arm, state, choice in zip(ARMS, (before, after, "exact"), choices, strict=True):
            if state == "missing":
                c.require(choice.endswith("/222"), "unbound release")
            if state == "exact":
                c.require(choice == choices[-1], "slot mismatch")
            for j, seed in enumerate(lab.SEEDS):
                proposed, released = int(choice[j]), int(choice[4 + j])
                c.require(released in (2, proposed), "release corrected a proposal")
                old = int(choices[0][4 + j])
                counter = result[name][arm][str(seed)]
                counter["items"] += n
                counter["proposal"][label][proposed] += n
                counter["release"][label][released] += n
                counter[state] += n
                counter["correct"] += n * (released == label)
                counter["abstained"] += n * (released == 2)
                counter["unsupported"] += n * (released != 2 and label == 2)
                counter["refused_answerable"] += n * (released == 2 and label != 2)
                counter["gained"] += n * (old != label and released == label)
                counter["lost"] += n * (old == label and released != label)
    c.require(
        coverage
        == {(name, p): n for p in lab.SCRIPTS for name, n in zip(PANELS, COUNTS, strict=True)},
        "coverage",
    )
    for seed in lab.SEEDS:
        old = result["repair"]["previous"][str(seed)]
        new = result["repair"]["composed"][str(seed)]
        c.require(
            old["missing"] == new["gained"] == 960 and new["correct"] == 72000,
            "known repair coverage",
        )
    return result


def fingerprint(worlds):
    return c.sha(b"".join(c.obj(w) + b"\n" for w in worlds))


def identifiers(worlds):
    for w in worlds:
        names = {x[0] for x in w["docs"]}
        for _, _, (who, relation, place, _), _ in w["tasks"]:
            names.add(who)
            if not relation.startswith("letter@"):
                names.add(place)
        names.update(w.get("memory", ()))
        yield from names


def audit(catalog, worlds, old):
    import experiment as ex
    from unicode.offline_rag import key

    fresh = [key(x) for x in identifiers(worlds)]
    prior = {key(x) for x in identifiers(old + lab.split())}
    c.require(len(fresh) == len(set(fresh)) and prior.isdisjoint(fresh), "identifier overlap")
    rp, rows = c.catalog(catalog)
    samples = [
        dict(
            profile=w["profile"],
            skill="temporal",
            c=lab.capture(w["docs"]).decode(),
            q="\n".join(t[1] for t in w["tasks"]),
        )
        for w in worlds
    ]
    values = ex.audit.check_panels({"test": samples}, rp, rows, c.verify_lock())
    return {
        key: {k: row["test"][k] for k in ("items", "ids", "bytes", "digest")}
        for key, row in values.items()
    }


def check(folder=ROOT):
    """Recompute fixtures, counts and score tables. Does not require Torch."""
    meta = c.read(folder / "temporal-scores.json")
    with (folder / "temporal-counts.csv").open(encoding="utf-8", newline="") as f:
        rows = csv.reader(f)
        c.require(tuple(next(rows)) == COLS, "columns")
        records = list(rows)
        c.require(meta["panels"] == summarize(records), "temporal score drift")
    dev = lab.split()
    c.require(meta["lessons"] == c.sha(c.obj(list(data.lessons(dev)))), "lessons changed")
    challenge = list(data.challenges(dev, lab.SCRIPTS))
    c.require(meta["fresh"] == fingerprint(challenge), "challenge drift")
    labels = collections.Counter()
    changed = collections.Counter()
    for panel, profile, kind, label, old, _, *rest in records:
        if panel != "repair":
            labels[panel, profile, kind, int(label)] += int(rest[-1])
        elif old == "missing":
            changed[profile] += int(rest[-1])
    c.require(changed == {p: 40 for p in lab.SCRIPTS}, "known extension coverage")
    c.require(
        labels
        == collections.Counter(
            (w["panel"], w["profile"], k, y) for w in challenge for k, _, _, y in w["tasks"]
        ),
        "fresh label drift",
    )
    c.require(meta["baseline"] == c.read(PRIOR / "corrected/transfer.json")["trace"], "trace drift")
    c.require(
        set(meta["unicode"]) == set(lab.SCRIPTS)
        and all(row["items"] == 232 for row in meta["unicode"].values()),
        "Unicode coverage",
    )
    print("Temporal fixtures and three-reader counts passed", flush=True)


def run(runtime, sealed, folder, trace, catalog):
    import repair

    grammar, lessons = fit()
    worlds = list(data.challenges(lab.split(), lab.SCRIPTS))
    baseline = lab.sha(trace)
    c.require(baseline == c.read(PRIOR / "corrected/transfer.json")["trace"], "baseline mismatch")
    old = repair.repair(lab.split(sealed))
    c.require(fingerprint(old) == c.read(PRIOR / "amendment.json")["corrected"], "wrong amendment")
    checks = audit(catalog, worlds, old)
    counts = collections.Counter()
    known = collect(repair_requests(runtime, grammar, old, trace), counts)
    print("Known temporal comparison complete", flush=True)
    new = collect(transfer_requests(runtime, grammar, worlds), counts)
    lab.unchanged(runtime.models)
    rows = [(*k, n) for k, n in sorted(counts.items())]
    result = dict(
        lessons=lessons,
        fresh=fingerprint(worlds),
        unicode=checks,
        baseline=baseline,
        known_trace=known,
        fresh_trace=new,
        panels=summarize(rows),
    )
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "temporal-counts.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(COLS)
        writer.writerows(rows)
    c.save(folder / "temporal-scores.json", result)
    check(folder)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("public", "check", "run"))
    parser.add_argument("--out", type=Path, default=ROOT)
    parser.add_argument("--sealed", type=Path)
    parser.add_argument("--trace", type=Path)
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--calibration", type=Path)
    args = parser.parse_args()
    if args.step == "public":
        public()
    elif args.step == "check":
        check(args.out)
    else:
        import tempfile
        from service import Runtime

        if not all((args.sealed, args.trace, args.catalog)):
            parser.error("run requires --sealed, --trace, --catalog")
        models = lab.load_models()
        with tempfile.TemporaryDirectory() as tmp:
            kernel = None
            if args.calibration:
                from intel_driver import evidence, scan

                chosen = c.read(args.calibration)
                kernel = evidence.Kernel(
                    scan.Library(scan.build(tmp)), chosen["tier"], chosen["tile"]
                )
            run(Runtime(models, kernel), args.sealed, args.out, args.trace, args.catalog)
