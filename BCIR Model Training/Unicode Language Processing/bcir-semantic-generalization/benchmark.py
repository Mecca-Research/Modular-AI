"""Plan order is randomized within each matched block. No timing threshold in CI."""

import argparse
import collections
import contextlib
import random
from pathlib import Path

import lab
from lab import MODES, SCRIPTS, c


def workloads(sealed):
    import domain
    import experiment

    items = experiment.items_for("test" if sealed else "dev", sealed)
    # Fixed before timing. Prefer the most repeated binding batch, breaking
    # ties by the first occurrence. Selection never uses answers or labels.
    chosen = {}
    for p, raw, indices, qs in lab.frozen_batches(items):
        if items[indices[0]]["skill"] != "binding":
            continue
        if p not in chosen or len(qs) > len(chosen[p][-1]):
            chosen[p] = (raw, qs)
    worlds = lab.split(sealed)
    first = {}
    for p, group in lab.batches(worlds, 2):
        if p not in first:
            raw, tasks = lab.bundle(group)
            first[p] = (raw, [domain.extract(q) for _, (_, q, _, _) in tasks])
    for p in SCRIPTS:
        yield p, "frozen", *chosen[p]
        yield p, "transfer", *first[p]


def timed(models, sealed):
    rng = random.Random(719)
    rows = []
    for profile, name, raw, queries in workloads(sealed):
        with contextlib.ExitStack() as stack:
            engines = {m: stack.enter_context(lab.catalog(profile, raw)) for m in MODES}
            expected = None
            for repeat in range(6):
                order = list(MODES)
                rng.shuffle(order)
                for index, mode in enumerate(order):
                    (engine, setup) = engines[mode]
                    out, conf, t = lab.execute(engine, raw, queries, models, mode)
                    if expected is None:
                        expected = (out, conf)
                    c.require(
                        (out, conf) == expected,
                        "plan parity: " + str((profile, name, mode, repeat)),
                    )
                    unique = len({q.pair for q in queries if q})
                    supported = [
                        q.pair
                        for q, d in zip(queries, out, strict=True)
                        if q and d.observed.status == "supported"
                    ]
                    # Every supported value in these workloads is checked by
                    # a complete parse, or vetoed before a second lookup.
                    checked = [
                        q.pair for q, d in zip(queries, out, strict=True) if q and d.allowed != 2
                    ]
                    rows.append(
                        dict(
                            profile=profile,
                            workload=name,
                            mode=mode,
                            repeat=repeat,
                            order=index,
                            setup_ns=setup if repeat == 0 else 0,
                            questions=len(queries),
                            requests=sum(q is not None for q in queries),
                            lookups=unique,
                            supported=len(supported),
                            rechecks=len(checked) if mode == "scalar" else len(set(checked)),
                            **t,
                        )
                    )
        if name == "transfer":
            print(profile, "timed", flush=True)
    return rows


def summary(rows):
    import statistics
    import math

    def stats(part):
        n = sum(r["questions"] for r in part)
        elapsed = sum(r["wall_ns"] for r in part)
        times = sorted(r["wall_ns"] / 1e6 for r in part)
        return dict(
            batches=len(part),
            questions=n,
            qps=n * 1e9 / elapsed,
            median_ms=statistics.median(times),
            p95_ms=times[math.ceil(0.95 * len(times)) - 1],
            **{
                key: sum(r[key] for r in part)
                for key in (
                    "wall_ns",
                    "setup_ns",
                    "lookup_ns",
                    "model_ns",
                    "prepare_ns",
                    "verify_ns",
                    "requests",
                    "lookups",
                    "rechecks",
                )
            },
        )

    out = {}
    for name in lab.TIMED:
        groups = collections.defaultdict(list)
        for r in rows:
            if r["workload"] == name:
                groups[r["mode"]].append(r)
        out[name] = {}
        for mode in MODES:
            cold = stats([r for r in groups[mode] if not r["repeat"]])
            warm = stats([r for r in groups[mode] if r["repeat"]])
            out[name][mode] = dict(first=cold, warm=warm)
        for mode in MODES:
            for phase in ("first", "warm"):
                r = out[name][mode][phase]
                r["speedup"] = out[name]["scalar"][phase]["wall_ns"] / r["wall_ns"]
            byprofile = {}
            for p in SCRIPTS:

                def elapsed(m, profile=p, groups=groups):
                    return sum(
                        x["wall_ns"] for x in groups[m] if x["profile"] == profile and x["repeat"]
                    )

                byprofile[p] = elapsed("scalar") / elapsed(mode)
            out[name][mode]["paired"] = byprofile
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--sealed", type=Path)
    args = ap.parse_args()
    models = lab.load_models()
    rows = timed(models, args.sealed)
    import experiment

    lab.unchanged(models)
    c.save(args.out, dict(trials=rows, summary=summary(rows), host=experiment.fit.host()))
    print(len(rows), "paired plan calls")
