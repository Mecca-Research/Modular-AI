"""Deterministic public temporal fixtures. No reader or extractor dependency."""

import hashlib
import json
import random
from pathlib import Path

SOURCE = Path(__file__).with_name("temporal-datelines.json")
DIGEST = "166b81b56f21c1893a9a2be5396a1686559242baeaf3f7d4d498f5343d3d3c7d"


def datelines():
    raw = SOURCE.read_bytes()
    if hashlib.sha256(raw).hexdigest() != DIGEST:
        raise ValueError("temporal source drift")
    data = json.loads(raw)
    return data["lessons"]["rows"], data["challenge"]["rows"]


def lessons(open_worlds):
    """Labeled spans. Role, polarity and date are supervised, answers are absent."""
    letters, _ = datelines()
    for i, world in enumerate(open_worlds):
        who, _, home, _, work, _, tag = world["memory"]
        record = letters[i % len(letters)]
        for negative in (False, True):
            prefix = "not " if negative else ""
            yield (
                "",
                f"had {who} {prefix}made {home} their home",
                " by 2022",
                (who, "home@2022", home, negative),
            )
            yield (
                "As of 2025, ",
                f"had {who} {prefix}made {work} their workplace",
                "",
                (who, "work@2025", work, negative),
            )
            yield (
                "By 2022, ",
                f"was {work} {prefix}{who}'s workplace",
                "",
                (who, "work@2022", work, negative),
            )
            year, place = record["year"], record["place"]
            yield (
                "",
                f"had record {tag} {prefix}been dated at {place}",
                f" by {year}",
                (tag, f"letter@{year}", place, negative),
            )


def timeline(names, year, flip, rng):
    actor, absent, tie, vague, old, home, first, work = names
    start, early, before = year - 4, year - 1, year - 5
    clauses = [
        f"In {start}, {actor} lived in {old} and worked in {first}.",
        f"In {year}, {actor} started work in {work} and moved to {home}.",
        f"In {early}, {vague} lived in {home} and worked in {old}.",
    ]
    rng.shuffle(clauses)
    story = " ".join(clauses)
    docs = [(actor, f"{rel}@{y}", story) for y in (year, early) for rel in ("home", "work")]
    docs += [
        (actor, f"home@{before}", story),
        (
            vague,
            f"home@{year}",
            f"In {start}, {vague} met {actor}. In {year}, they moved to {old}.",
        ),
        (
            tie,
            f"work@{year}",
            (
                f"In {year}, {tie} lived in {old} and worked in {first}. "
                f"In {year}, {tie} lived in {old} and worked in {work}."
            ),
        ),
    ]
    # Labels follow the constructed events directly. No parse or gold answer is
    # required to construct a catalog. A missing subject has no posting.
    tasks = [
        (
            "new",
            f"As of {year}, had {actor} made {home} their home?",
            (actor, f"home@{year}", home, False),
            1,
        ),
        (
            "negated",
            f"As of {year}, had {actor} not made {home} their home?",
            (actor, f"home@{year}", home, True),
            0,
        ),
        (
            "prior",
            f"As of {early}, had {actor} made {old} their home?",
            (actor, f"home@{early}", old, False),
            1,
        ),
        (
            "role",
            f"By {year}, had {actor} made {home} their workplace?",
            (actor, f"work@{year}", home, False),
            0,
        ),
        (
            "future",
            f"By {early}, had {actor} made {work} their workplace?",
            (actor, f"work@{early}", work, False),
            0,
        ),
        (
            "inverted",
            f"Was {work} {actor}'s workplace by {year}?",
            (actor, f"work@{year}", work, False),
            1,
        ),
        (
            "familiar",
            f"Did {actor} {'not ' if flip else ''}work in {work} as of {year}?",
            (actor, f"work@{year}", work, flip),
            int(not flip),
        ),
        (
            "idiom",
            f"As of {year}, did {actor} call {home if flip else old} home?",
            (actor, f"home@{year}", home if flip else old, False),
            int(flip),
        ),
        (
            "absent",
            f"As of {year}, had {absent} not made {home} their home?",
            (absent, f"home@{year}", home, True),
            2,
        ),
        (
            "ambiguous",
            f"As of {year}, had {vague} made {old} their home?",
            (vague, f"home@{year}", old, False),
            2,
        ),
        (
            "tie",
            f"Was {first} not {tie}'s workplace by {year}?",
            (tie, f"work@{year}", first, True),
            2,
        ),
        (
            "before",
            f"As of {before}, had {actor} made {old} their home?",
            (actor, f"home@{before}", old, False),
            2,
        ),
    ]
    rng.shuffle(docs)
    rng.shuffle(tasks)
    return docs, tasks


def letter(tag, row, other):
    year, place = row["year"], row["place"]
    text = tag + " | " + row["text"]
    docs = [(tag, f"letter@{y}", text) for y in (year, year - 1)]
    tasks = []
    for kind, y, p, neg, gold in (
        ("original", year, place, False, 1),
        ("counterfactual", year, other, False, 0),
        ("negated", year, place, True, 0),
        ("before", year - 1, place, False, 2),
    ):
        q = f"By {y}, had record {tag} {'not ' if neg else ''}been dated at {p}?"
        tasks.append((kind, q, (tag, f"letter@{y}", p, neg), gold))
    return docs, tasks


def challenges(open_worlds, scripts):
    """Use the public script alphabets, never the old challenge to select names."""
    from bcir.hosted.training.unicode_normalize import nfc_lf

    rng = random.Random(52719)
    _, records = datelines()
    for script in scripts:
        alphabet = sorted(
            {
                ch
                for w in open_worlds
                if w["profile"] == script
                for word in w["memory"]
                for ch in word
            }
        )

        def name(alphabet=alphabet):
            return nfc_lf("".join(rng.choices(alphabet, k=11)))

        for i in range(200):
            docs, tasks = timeline(
                [name() for _ in range(8)], rng.randrange(1970, 2019), bool(i % 2), rng
            )
            yield dict(
                profile=script,
                family=f"{script}-{i}",
                docs=docs,
                tasks=tasks,
                panel="controls",
            )
        for row in records:
            other = next(r["place"] for r in records if r["place"] != row["place"])
            docs, tasks = letter(name(), row, other)
            yield dict(
                profile=script,
                family=f"line-{row['line']}",
                docs=docs,
                tasks=tasks,
                panel="letters",
            )
