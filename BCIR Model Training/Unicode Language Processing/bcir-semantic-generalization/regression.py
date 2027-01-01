"""Compare all delivered classes and archived lookup commitments on their original inputs."""

import argparse
import collections
import gzip
import json
from pathlib import Path
from time import perf_counter_ns as clock

import lab
from lab import SEEDS, bridge, c


def archived(trace, split):
    info = c.read(lab.BASE / "anchored" / split / "runtime.json")
    c.require(lab.sha(trace) == info["trace"], "frozen trace drift")
    with gzip.open(trace) as f:
        header = json.loads(next(f))
        c.require(
            header["fits"] == lab.sha(lab.FITS / "fits.json") and header["split"] == split,
            "wrong run",
        )
        labels = {}
        for line in f:
            if line.startswith((b'["balanced-', b'["exact-', b'["live-', b'["verified-')):
                arm, rows = json.loads(line)
                labels[arm] = {i: y for i, y, *_ in rows}
    return header, labels


def check(models, catalog, sealed, trace):
    import domain
    import experiment as ex
    from slm.evidence_batch import Query

    split = "test" if sealed else "dev"
    header, labels = archived(trace, split)
    items = ex.items_for(split, sealed)
    rp, rows = c.catalog(catalog)
    audit = ex.audit.check_panels({"test": items}, rp, rows, c.verify_lock())
    for profile in lab.SCRIPTS:
        for field in ("digest", "bytes", "ids", "items"):
            c.require(
                audit[profile]["test"][field] == header["scalar"][profile][split][field],
                "scalar drift",
            )
    metrics = collections.defaultdict(collections.Counter)
    timing = collections.defaultdict(collections.Counter)

    def record(i, j, p, arm):
        row = items[i]
        m = metrics[(row["skill"], row["lang"], SEEDS[j])]
        old = labels[arm][i]
        m["n"] += 1
        m["before"] += old == row["y"]
        m["after"] += p == row["y"]
        m["old_abstained"] += old == 2
        m["abstained"] += p == 2
        m["changed"] += p != old
        m["lost"] += old == row["y"] and p != old
        m["unsupported"] += p != 2 and row["y"] == 2

    simple = []
    for i, row in enumerate(items):
        if row["skill"] == "orthography":
            y = ex.evidence.exact(row, rows, rp)
            for j in range(len(SEEDS)):
                record(i, j, y, "exact-0")
        elif "docs" not in row:
            simple.append(i)
    preds, _ = lab.forward(models, [bridge.encode(items[i]) for i in simple])
    for i, values in zip(simple, preds, strict=True):
        for j, p in enumerate(values):
            record(i, j, p[0], f"balanced-{SEEDS[j]}")
    seen = set()
    for profile, raw, ids, queries in lab.frozen_batches(items):
        t = timing[profile]
        with lab.catalog(profile, raw) as (engine, setup):
            t["setup_ns"] += setup
            out, _, elapsed = lab.execute(engine, raw, queries, models)
            t.update(elapsed)
            t["batches"] += 1
            t["lookups"] += len({q.pair for q in queries if q})
            t["questions"] += len(ids)
            for i, q, d in zip(ids, queries, out, strict=True):
                row = items[i]
                pair = row["subject"], row["place"]
                expected = Query(pair[0], "home", pair[1], bridge.query(row["q"], *pair))
                t["slot_mismatch"] += q != expected
                t["proof_mismatch"] += lab.proof(d) != header["proofs"][str(i)]
                for j, p in enumerate(d.released):
                    record(i, j, p, f"verified-{SEEDS[j]}")
                    t["proposal_mismatch"] += d.proposed[j] != labels[f"live-{SEEDS[j]}"][i]
                seen.add(str(i))
        if len(seen) % 2400 < 4:
            print("replayed", len(seen), flush=True)
    c.require(seen == set(header["proofs"]), "missing old proofs")
    panels = [
        dict(skill=s, panel=p, seed=seed, **m, drop=(m["before"] - m["after"]) / m["n"])
        for (s, p, seed), m in sorted(metrics.items())
    ]
    c.require(
        len(panels) == 57 * len(SEEDS)
        and all(sum(r["n"] for r in panels if r["seed"] == seed) == len(items) for seed in SEEDS),
        "incomplete regression",
    )
    return dict(
        items=len(items),
        trace=lab.sha(trace),
        scalar={p: v["test"] for p, v in audit.items()},
        timing=timing,
        panels=panels,
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("catalog", type=Path)
    ap.add_argument("trace", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--sealed", type=Path)
    args = ap.parse_args()
    models = lab.load_models()
    start = clock()
    result = check(models, args.catalog, args.sealed, args.trace)
    result["elapsed_ns"] = clock() - start
    lab.unchanged(models)
    c.save(args.out, result)
    print("prior", result["items"], "changed", sum(m["changed"] for m in result["panels"]))
