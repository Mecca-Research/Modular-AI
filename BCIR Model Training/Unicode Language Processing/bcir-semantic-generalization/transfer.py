"""Execute fresh worlds without exposing answer keys to text adapters or heads."""

import argparse
import collections
import gzip
from pathlib import Path

import lab
from lab import SEEDS, bridge, c


def inspect(worlds, catalog, sealed):
    import experiment as ex

    rp, rows = c.catalog(catalog)
    parts = []
    families = set()
    sources = set()
    for w in worlds:
        families.add(w["family"])
        sources.add(w["source"])
        source = [v for _, k, v in w["docs"] if k == "birth"]
        c.require(
            len(source) == 1 and c.sha(source[0].split(" | ", 1)[1].encode()) == w["source"],
            "bio commitment",
        )
        parts.append(
            dict(
                profile=w["profile"],
                skill="transfer",
                c=lab.capture(w["docs"]).decode(),
                q="\n".join(q for _, q, _, _ in w["tasks"]),
            )
        )
    if sealed:
        dev = lab.split()
        c.require(
            not sources.intersection(w["source"] for w in dev)
            and not families.intersection(w["family"] for w in dev),
            "development leakage",
        )
    audit = ex.audit.check_panels({"test": parts}, rp, rows, c.verify_lock())
    return {p: v["test"] for p, v in audit.items()}


def old(fields, text):
    from slm.evidence_batch import Query

    # The previous grammar has only home. There are no temporal fields.
    who, rel, place, _ = fields
    try:
        neg = bridge.query(text, who, place)
    except ValueError:
        return None
    return Query(who, rel, place, neg) if rel == "home" else None


def run(models, worlds):
    import domain
    from slm.evidence_batch import Query

    timing = collections.defaultdict(collections.Counter)
    for profile, group in lab.batches(worlds):
        raw, tasks = lab.bundle(group)
        # A separate call signature for the unsupplied arm. One search is
        # shareable when two independently built requests bind the same pair.
        free = [domain.extract(q) for _, (_, q, _, _) in tasks]
        provided = [Query(*fields) for _, (_, _, fields, _) in tasks]
        frozen = [old(fields, q) for _, (_, q, fields, _) in tasks]
        queries = provided + free + frozen
        with lab.catalog(profile, raw) as (engine, setup):
            out, conf, elapsed = lab.execute(engine, raw, queries, models)
        # The empty condition retains polarity and query bindings.
        empty, _ = lab.forward(models, [domain.features(q, None) for q in provided])
        n = len(tasks)
        t = timing[profile]
        t.update(elapsed)
        t["setup_ns"] += setup
        t["questions"] += n
        t["catalogs"] += 1
        t["searches"] += len({q.pair for q in queries if q})
        t["resolved"] += sum(q is not None for q in queries)
        for i, (w, (kind, _, _, label)) in enumerate(tasks):
            skill = "prose" if kind == "prose" else "temporal"
            extract = (
                "missing" if free[i] is None else ("exact" if free[i] == provided[i] else "wrong")
            )
            record = dict(
                profile=profile,
                kind=kind,
                skill=skill,
                family=w["source"] if skill == "prose" else w["family"],
                gold=label,
                extract=extract,
                legacy=frozen[i] is not None,
                empty=[v[0] for v in empty[i]],
            )
            for a, name in enumerate(("slots", "text", "frozen")):
                j = a * n + i
                d = out[j]
                record[name] = [d.proposed, d.released, conf[j], lab.proof(d)]
            yield record
        if t["questions"] % 3000 == 0:
            print(profile, t["questions"], "transfer", flush=True)
    yield dict(timing=timing)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("catalog", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("trace", type=Path)
    ap.add_argument("--sealed", type=Path)
    args = ap.parse_args()
    models = lab.load_models()
    lab.compare_domain()
    worlds = lab.split(args.sealed)
    scalar = inspect(worlds, args.catalog, args.sealed)
    with (
        args.trace.open("xb") as f,
        gzip.GzipFile(fileobj=f, mode="wb", filename="", mtime=0) as zipped,
    ):
        for record in run(models, worlds):
            if "timing" in record:
                timing = record["timing"]
            else:
                zipped.write(c.obj(record) + b"\n")
    lab.unchanged(models)
    import experiment as ex

    c.save(
        args.out, dict(scalar=scalar, host=ex.fit.host(), timing=timing, trace=lab.sha(args.trace))
    )
    print("transfer", sum(x["questions"] for x in timing.values()))
