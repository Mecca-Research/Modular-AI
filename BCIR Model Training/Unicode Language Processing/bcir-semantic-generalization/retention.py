"""Time-qualified evidence, unrelated writes, superseded proof checks and revocation."""

import argparse
import collections
import tempfile
from pathlib import Path
from time import perf_counter_ns as clock

import lab
from lab import SEEDS, c


def documents(group, stage):
    for world in group:
        a, b, x, y, p, q, v = world["memory"]
        initial = f"In 2020, {a} lived in {x} and worked in {p}."
        updated = f"In 2024, {a} moved to {y} and started work in {q}."
        event = updated + " " + initial if stage == 3 else initial
        yield (a, "home@2025", event)
        yield (b, "home@2025", f"In 2020, {b} lived in {y if stage == 1 else v} and worked in {q}.")


def check(models, worlds):
    import domain
    from db.sources import Registry
    from slm.grounding import check_fact
    from unicode.offline_rag import Capture
    from unicode.rag_checks import ingest, reader

    results = collections.defaultdict(collections.Counter)
    for profile, group in lab.batches(worlds):
        start = clock()
        metrics = results[profile]
        metrics["n"] += len(group)
        queries = [
            domain.extract(f"Did {a} live in {x} as of 2025?")
            for a, _, x, *_ in (w["memory"] for w in group)
        ]
        with tempfile.TemporaryDirectory() as tmp:
            now = [1]
            previous = None
            first, before, prior_raw = (), (), b""
            for stage, label in enumerate(("initial", "retained", "corrected", "revoked"), 1):
                reg = Registry(Path(tmp))
                now[0] = stage
                if stage < 4:
                    raw = lab.capture(documents(group, stage))
                    pub = ingest(
                        reg,
                        (Capture("file", "story", raw),),
                        stage,
                        lab.generation(profile),
                        first=stage == 1,
                    )
                else:
                    reg.apply(
                        [dict(op="revoke", source="file", org="team", at=stage)], base=reg.current()
                    )
                engine = reader(reg, pub, lambda now=now: now[0])
                if previous:
                    for req, old in zip(queries, before, strict=True):
                        denied = check_fact(
                            previous,
                            old.observed,
                            prior_raw,
                            lambda text, r=req: domain.parse(text, *r.pair),
                            subject=req.subject,
                            relation=req.relation,
                            target=req.target,
                        )
                        metrics["stale_tests"] += 1
                        metrics["stale_accepted"] += denied != 2
                out, _, _ = lab.execute(engine, raw, queries, models)
                target = (1, 1, 0, 2)[stage - 1]
                for i, d in enumerate(out):
                    metrics[label + "_proof"] += d.allowed == target
                    if stage == 4:
                        metrics["visible_after_revocation"] += d.observed.value is not None
                    for seed, y in zip(SEEDS, d.released, strict=True):
                        metrics[f"{label}_{seed}"] += y == target
                        metrics[f"refused_{label}_{seed}"] += y == 2
                        if stage == 2:
                            metrics[f"lost_{seed}"] += (
                                first[i].released[SEEDS.index(seed)] == 1 and y != 1
                            )
                if stage == 1:
                    first = out
                previous, before, prior_raw = engine, out, raw
        metrics["elapsed_ns"] += clock() - start
        if metrics["n"] % 200 == 0:
            print(profile, metrics["n"], "memory", flush=True)
    return results


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--sealed", type=Path)
    args = ap.parse_args()
    models = lab.load_models()
    results = check(models, lab.split(args.sealed))
    lab.unchanged(models)
    c.save(args.out, results)
    print("memory", sum(v["n"] for v in results.values()))
