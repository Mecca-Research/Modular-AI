"""Phase 1 public calibration, interleaved services and sealed regression."""

import argparse
import collections
import gzip
import json
import random
import statistics
import tempfile
from pathlib import Path
from time import perf_counter_ns as clock

import phase
from phase import PRIOR, ROOT, c, lab

PLANS = ("scalar", "indexed", "group", "kernel", "fused")
COMPARISONS = (
    ("scalar", "fused"),
    ("indexed", "group"),
    ("group", "kernel"),
    ("kernel", "fused"),
    ("indexed", "fused"),
)


def micro(lib, worlds):
    from intel_driver import evidence, scan
    from unicode import offline_rag as rag
    import domain

    rows = []
    rand = random.Random(719)
    for profile, group in lab.batches(worlds):
        raw, tasks = lab.bundle(group)
        queries = [domain.extract(t[1]) for _, t in tasks]
        with lab.catalog(profile, raw) as (engine, _):
            names = dict.fromkeys((rag.key(q.subject), rag.key(q.relation)) for q in queries if q)
            req = {p: engine._request(p, rag.MODES["hybrid"], 3) for p in names}
            ids = rag.lookup._current(engine.index, next(iter(req.values()))).rows
            reference = list(evidence._rank(engine, req, ids, None))
            batches = list(evidence.batches(engine, req, ids))
            prepared = {}
            for tier in lib.entries:
                for n in scan.TILES:
                    val = [r for job in batches for r in job.run(lib, tier, n)]
                    c.require(val == reference, "micro parity")
                    prepared[tier, n] = [job.bind(lib, tier, n) for job in batches]
            for repeat in range(9):
                order = list(prepared)
                rand.shuffle(order)
                for tier, tile in order:
                    tasks = prepared[tier, tile]
                    start = clock()
                    for _ in range(16):
                        for execute in tasks:
                            execute()
                    ns = clock() - start
                    rows.append(
                        dict(
                            profile=profile,
                            tier=tier,
                            tile=tile,
                            repeat=repeat,
                            ns=ns,
                            requests=16 * len(names),
                            admitted=len(ids),
                        )
                    )
    return rows


def services(runtime, sealed):
    import benchmark
    import contextlib

    rand = random.Random(719)
    for profile, name, raw, qs in benchmark.workloads(sealed):
        with contextlib.ExitStack() as stack:
            pool = {p: stack.enter_context(lab.catalog(profile, raw)) for p in PLANS}
            expected = None
            for repeat in range(6):
                order = list(PLANS)
                rand.shuffle(order)
                for j, plan in enumerate(order):
                    (engine, setup) = pool[plan]
                    out, conf, metrics = runtime.execute(engine, raw, qs, runtime.models, plan)
                    if expected is None:
                        expected = (out, conf)
                    c.require(
                        (out, conf) == expected,
                        "decision or proof mismatch " + profile + " " + plan,
                    )
                    yield dict(
                        workload=name,
                        profile=profile,
                        mode=plan,
                        repeat=repeat,
                        order=j,
                        questions=len(qs),
                        setup_ns=setup if not repeat else 0,
                        **metrics,
                    )
        if name == "transfer":
            print("timed", profile, flush=True)


def summarize(rows):
    import math

    summaries = []
    intervals = []
    rng = random.Random(719)
    draws = [rng.choices(range(24), k=24) for _ in range(10000)]
    for workload in lab.TIMED:
        times = {}
        for mode in PLANS:
            for warm in (False, True):
                group = [
                    r
                    for r in rows
                    if r["workload"] == workload and r["mode"] == mode and bool(r["repeat"]) == warm
                ]
                n = sum(r["questions"] for r in group)
                elapsed = sorted(r["wall_ns"] for r in group)
                total = sum(elapsed)
                t = collections.Counter()
                for r in group:
                    t[r["profile"]] += r["wall_ns"]
                summaries.append(
                    dict(
                        workload=workload,
                        mode=mode,
                        warm=warm,
                        batches=len(elapsed),
                        questions=n,
                        ns=total,
                        qps=n * 1e9 / total,
                        p50_ms=statistics.median(elapsed) / 1e6,
                        p95_ms=elapsed[math.ceil(len(elapsed) * 0.95) - 1] / 1e6,
                        **{
                            k: sum(r.get(k, 0) for r in group)
                            for k in (
                                "lookup_ns",
                                "verify_ns",
                                "model_ns",
                                "prepare_ns",
                                "setup_ns",
                                "scan_ns",
                            )
                        },
                    )
                )
                if warm:
                    times[mode] = [t[p] for p in lab.SCRIPTS]
        for before, after in COMPARISONS:
            x, y = times[before], times[after]
            ratios = sorted(
                sum(x[i] for i in sample) / sum(y[i] for i in sample) for sample in draws
            )
            intervals.append(
                dict(
                    workload=workload,
                    baseline=before,
                    mode=after,
                    ratio=sum(x) / sum(y),
                    wins=sum(a > b for a, b in zip(x, y, strict=True)),
                    low=ratios[249],
                    high=ratios[9749],
                )
            )
    return summaries, intervals


def audit_payload(data):
    # The two implementations measure elapsed time afresh. Match every
    # input, count and output digest, never the recorded clock readings.
    return {
        p: {k: v for k, v in record.items() if k not in ("portable_ns", "reference_ns")}
        for p, record in data.items()
    }


def regression_run(runtime, folder, catalog, sealed, anchored):
    import regression

    with runtime.adapter():
        results = regression.check(runtime.models, catalog, sealed, anchored)
    old = c.read(PRIOR / "test/regression.json")
    c.require(
        all(results[k] == old[k] for k in ("trace", "panels", "items"))
        and audit_payload(results["scalar"]) == audit_payload(old["scalar"]),
        "frozen replay",
    )
    c.save(folder / "regression.json", results)


def transfer_run(runtime, folder, catalog, sealed, scratch):
    import importlib.util
    import repair

    # Loading the assembled models adds slm/transfer.py to the search path.
    # Pin this study's replay code without overriding the model's imports.
    spec = importlib.util.spec_from_file_location("reference_transfer", PRIOR / "transfer.py")
    transfer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(transfer)

    revised = repair.repair(lab.split(sealed))
    c.require(
        repair.commitment(revised) == c.read(PRIOR / "amendment.json")["corrected"],
        "held input digest",
    )
    audit = transfer.inspect(revised, catalog, sealed)
    old = c.read(PRIOR / "corrected/transfer.json")
    c.require(audit_payload(audit) == audit_payload(old["scalar"]), "Unicode parity")
    trace = scratch / "transfer.gz"
    with (
        runtime.adapter(),
        trace.open("wb") as f,
        gzip.GzipFile(fileobj=f, mode="wb", filename="", mtime=0) as out,
    ):
        for r in transfer.run(runtime.models, revised):
            if "timing" in r:
                timing = r["timing"]
            else:
                out.write(c.obj(r) + b"\n")
    c.require(lab.sha(trace) == old["trace"], "changed proposal, evidence, confidence or answer")
    c.save(folder / "transfer.json", dict(scalar=audit, timing=timing, trace=lab.sha(trace)))


def memory_run(runtime, folder, sealed):
    import retention

    with runtime.adapter():
        now = retention.check(runtime.models, lab.split(sealed))
    ref = c.read(PRIOR / "test/memory.json")
    for p in lab.SCRIPTS:
        for k, v in ref[p].items():
            if k != "elapsed_ns":
                c.require(now[p][k] == v, "update drift " + p + k)
    c.save(folder / "memory.json", now)


def execute(args):
    models = lab.load_models()
    from intel_driver import scan, evidence
    import scores
    import sys

    dev = lab.split()
    if args.step == "public" and sys.platform != "linux":
        phase.smoke(None, models, dev, True)
        return
    folder = args.out
    folder.mkdir(exist_ok=True, parents=True)
    args.work.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=args.work) as td:
        lib = scan.Library(scan.build(td))
        if args.step in ("calibrate", "public"):
            start = clock()
            kernel, details = phase.calibrate(lib, dev)
            details["calibration_ns"] = clock() - start
            phase.smoke(kernel, models, dev, True)
            if args.step == "public":
                return
            print(
                "tier",
                kernel.tier,
                kernel.tile,
                "calibration ns",
                details["calibration_ns"],
                flush=True,
            )
            for profile in lab.SCRIPTS:
                phase.verify_live(kernel, profile)
                phase.verify_live(None, profile)
            details["vetoes"] = len(lab.SCRIPTS) * 6
            c.save(folder / "calibration.json", details)
            c.save(folder / "tiles.json", micro(lib, dev))
            return
        chosen = c.read(folder / "calibration.json")
        kernel = evidence.Kernel(lib, chosen["tier"], chosen["tile"])
        runtime = phase.Runtime(models, kernel)
        if args.step == "time":
            rows = list(services(runtime, args.sealed))
            summary, ratios = summarize(rows)
            c.save(folder / "time.json", dict(trials=rows, summary=summary, intervals=ratios))
            scores.table(folder / "ratios.csv", ratios)
            scores.table(folder / "times.csv", summary)
        if args.step == "regression":
            regression_run(runtime, folder, args.catalog, args.sealed, args.anchored)
        if args.step == "transfer":
            transfer_run(runtime, folder, args.catalog, args.sealed, args.work)
        if args.step == "memory":
            memory_run(runtime, folder, args.sealed)
        if args.step == "score":
            scores.summarize(folder, args.work / "transfer.gz")
            for k in ("scores.json", "paired.csv", "panels.csv", "diagnostics.csv", "verified.der"):
                c.require(
                    lab.sha(folder / k) == lab.sha(PRIOR / "corrected" / k), "score drift " + k
                )
        lab.unchanged(models)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "step", choices=("public", "calibrate", "time", "regression", "transfer", "memory", "score")
    )
    ap.add_argument("work", type=Path)
    ap.add_argument("--out", type=Path, default=ROOT / "evaluation")
    ap.add_argument("--sealed", type=Path)
    ap.add_argument("--anchored", type=Path)
    ap.add_argument("--catalog", type=Path)
    args = ap.parse_args()
    if args.step not in ("public", "calibrate") and not args.sealed:
        ap.error("held evaluation needs the sealed directory")
    execute(args)
