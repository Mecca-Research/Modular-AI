"""Read a real protected catalog and separately test controlled interventions."""

import collections
import itertools
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns as clock

from bridge import c, encode, parse


def oracle(row):
    matches = {sentence for name, sentence in row["docs"] if name == row["subject"]}
    return list(matches) if len(matches) == 1 else []


def distractor(row):
    # Do not supply a conflicting half-truth as an irrelevant negative.
    return [s for name, s in row["docs"] if name != row["subject"]][:1]


def partitions(items):
    """A registry can share independent worlds but never two versions of one."""
    groups = collections.defaultdict(
        lambda: collections.defaultdict(lambda: collections.defaultdict(list))
    )
    for i, r in enumerate(items):
        if "docs" in r:
            key = tuple((name, s) for name, s in r["docs"])
            groups[r["profile"]][r["family"]][key].append(i)
    for profile, families in sorted(groups.items()):
        worlds = list(families.values())
        for start in range(0, len(worlds), 8):
            for group in itertools.zip_longest(
                *(list(x.items()) for x in worlds[start : start + 8])
            ):
                yield profile, [entry for entry in group if entry is not None]


def live(items, models, forward, bindings):
    from db import sources
    from slm.grounding import check_fact, release
    from unicode import offline_rag as rag
    from unicode.rag_checks import ingest, reader

    proposals = {seed: {} for seed in models}
    checked = {seed: {} for seed in models}
    traces = {}
    counters = collections.defaultdict(collections.Counter)
    for profile, worlds in partitions(items):
        stats = counters[profile]
        with TemporaryDirectory() as tmp:
            start = clock()
            registry = sources.Registry(Path(tmp))
            lines = []
            ids = []
            used = set()
            for docs, indices in worlds:
                names = {rag.key(n) for n, _ in docs} | {
                    rag.key(items[i]["subject"]) for i in indices
                }
                c.require(used.isdisjoint(names), "world alias")
                used.update(names)
                lines.extend(f"{name}\thome\t{sentence}\n" for name, sentence in docs)
                ids.extend(indices)
            raw = "".join(lines).encode()
            publication = ingest(
                registry,
                (rag.Capture("file", "story", raw),),
                1,
                bindings[profile]["generation"],
            )
            engine = reader(registry, publication, lambda: 1)
            stats["setup_ns"] += clock() - start
            stats["catalogs"] += 1
            observed = {}
            inputs = []
            start = clock()
            for i in ids:
                row = items[i]
                name = row["subject"]
                if name not in observed:
                    observed[name] = engine.ask(name, "home", mode="hybrid", k=3)
                answer = observed[name]
                supplied = [answer.value] if answer.value else []
                inputs.append(encode(row, supplied))
                stats["queries"] += 1
                stats[answer.status] += 1
                stats["oracle_matches"] += int(supplied == oracle(row))
                stats["visible_bytes"] += (
                    len((answer.value or "").encode()) + 1 + len(row["q"].encode())
                )
            stats["lookup_and_parse_ns"] += clock() - start
            stats["lookups"] += len(observed)
            for seed, model in models.items():
                values, elapsed = forward(model, inputs)
                stats["model_ns_three_seeds"] += elapsed
                proposals[seed].update(zip(ids, values, strict=True))
            start = clock()
            for i, x in zip(ids, inputs, strict=True):
                row = items[i]
                answer = observed[row["subject"]]
                allowed = check_fact(
                    engine,
                    answer,
                    raw,
                    parse,
                    subject=row["subject"],
                    relation="home",
                    target=row["place"],
                    negative=bool(x[-1]),
                )
                for seed in models:
                    p = proposals[seed][i][0]
                    checked[seed][i] = [release(p, allowed), None, None, None]
                pin = answer.citation
                traces[i] = [
                    answer.status,
                    answer.envelope_sha256,
                    [pin.sha256, pin.begin, pin.end] if pin else None,
                    allowed,
                ]
            stats["verification_ns"] += clock() - start
    return proposals, checked, counters, traces
