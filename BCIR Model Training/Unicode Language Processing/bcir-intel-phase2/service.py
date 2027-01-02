"""Paired Phase 1 vs Phase 2 services. Call in a dedicated single process."""

import argparse
import json
import dataclasses
import sys
import tempfile
from collections import Counter
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
PREV = HERE.parent / "bcir-intel-phase1"
sys.path.insert(0, str(PREV))
import phase
from phase import lab, c
import evaluate as prior

PLANS = ("fused", "scoped", "phase2")
PAIRS = (("fused", "scoped"), ("scoped", "phase2"), ("fused", "phase2"))


class Runtime(phase.Runtime):
    def __init__(self, models, kernel, original=None):
        super().__init__(models, kernel)
        self.prior = phase.Runtime(models, original or kernel)

    def execute(self, engine, raw, queries, models, mode="phase2"):
        from intel_driver import evidence
        from intel_driver.phase2.evidence import evaluate

        if mode == "fused":
            return self.prior.execute(engine, raw, queries, models, "fused")
        c.require(mode in ("scoped", "phase2"), "plan")
        execute = self.prior.execute if mode == "scoped" else super().execute
        with patch.object(evidence, "evaluate", evaluate):
            return execute(engine, raw, queries, models, "fused")


def calibrate(dev, folder, temp):
    import domain
    import probes
    from unicode import offline_rag as rag
    from intel_driver import scan, evidence
    from intel_driver.phase2 import tuning

    jobs, shapes = [], Counter()
    for profile, group in lab.batches(dev):
        raw, tasks = lab.bundle(group)
        qs = [domain.extract(t[1]) for _, t in tasks]
        with lab.catalog(profile, raw) as (engine, _):
            pairs = dict.fromkeys((rag.key(q.subject), rag.key(q.relation)) for q in qs if q)
            requests = {p: engine._request(p, rag.MODES["hybrid"], 3) for p in pairs}
            ids = rag.lookup._current(engine.index, next(iter(requests.values()))).rows
            refs = list(evidence._rank(engine, requests, ids, None))
            for j, job in enumerate(evidence.batches(engine, requests, ids)):
                jobs.append((job, tuple(refs[8 * j : 8 * j + 8])))
                shapes[(len(ids), job.count)] += 1
    old = c.read(PREV / "evaluation/calibration.json")
    paths = [tuning.build(temp, "q15", unroll=factor) for factor in (0, 1, 2, 4, 8)]
    scope = tuning.Scope.current("q15", tuple((*k, v) for k, v in sorted(shapes.items())), paths)
    callbacks, assembly = {}, {}
    for factor, path in zip((0, 1, 2, 4, 8), paths, strict=True):
        lib = scan.Library(path)
        assembly[str(factor)] = probes.assembly(path, ["run_avx2", "run_vl"])
        for tier in lib.entries:
            if factor and tier not in ("avx2", "vl"):
                continue
            for tile in scan.TILES:
                for job, reference in jobs:
                    c.require(job.run(lib, tier, tile) == reference, "rank drift")
                calls = [job.bind(lib, tier, tile) for job, _ in jobs]

                def run(calls=calls):
                    for call in calls:
                        call()

                buffers = tuple(call() for call in calls)

                def read(buffers=buffers):
                    return b"".join(bytes(buf) for buf in buffers)

                callbacks[f"{factor}/{tier}/{tile}"] = (run, read)
    default = "0/{tier}/{tile}".format(**old)
    oracle = callbacks["0/scalar/16"][1]()
    choice, times = tuning.race(scope, callbacks, oracle, default, rounds=11, repeats=4)
    winner = choice.resolve(scope)
    factor, tier, tile = winner.split("/")
    c.save(
        folder / "calibration.json",
        dict(
            scope=dataclasses.asdict(scope),
            factor=int(factor),
            tier=tier,
            tile=int(tile),
            baseline=default,
            samples=times,
            assembly=assembly,
            jobs=len(jobs),
            profiles=sorted({p for p, _ in lab.batches(dev)}),
        ),
    )
    print("Q15", winner, len(jobs), "groups", flush=True)


def count_operations(runtime):
    import benchmark, attribution
    from db.sources import Registry
    from unicode import lookup, envelope
    from intel_driver.phase2.frame import Frame
    from intel_driver import scan

    events = dict(
        current=(lookup, "_current"),
        plans=(lookup, "_plans"),
        fetch=(Registry, "fetch"),
        describe=(Registry, "describe"),
        load=(Registry, "_load"),
        admit=(Registry, "admit"),
        encode=(envelope.wire, "encode_lookup"),
        template=(Frame, "encode"),
        native_batch=(scan.Batch, "run"),
    )
    for p, w, raw, qs in benchmark.workloads(None):
        ref = None
        for mode in ("fused", "phase2"):
            with lab.catalog(p, raw) as (engine, _), attribution.calls(events) as tally:
                actual = runtime.execute(engine, raw, qs, runtime.models, mode)[:2]
            if ref is None:
                ref = actual
            c.require(actual == ref, "operation counter drift")
            yield dict(profile=p, mode=mode, workload=w, **{k: tally[k] for k in events})


def run(args):
    models = lab.load_models()
    from intel_driver import evidence, scan
    from intel_driver.phase2 import tuning
    from intel_driver.phase2.evidence import evaluate
    import scores

    out = HERE / "evaluation" if args.step != "public" else args.work
    args.work.mkdir(parents=True, exist_ok=True)
    out.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.work) as td:
        if args.step == "public":
            kernel = None
            if sys.platform == "linux":
                lib = scan.Library(scan.build(td))
                kernel = evidence.Kernel(lib, "scalar", 16)
            with patch.object(evidence, "evaluate", evaluate):
                phase.smoke(kernel, models, lab.split(), True)
            import temporal

            temporal.public()
            return
        if args.step == "calibrate":
            calibrate(lab.split(), out, td)
        cfg = c.read(out / "calibration.json")
        old = c.read(PREV / "evaluation/calibration.json")
        paths = [tuning.build(td, "q15", unroll=factor) for factor in sorted({0, cfg["factor"]})]
        saved = cfg["scope"]
        current = tuning.Scope.current("q15", saved["shape"], paths)
        view = json.loads(json.dumps(dataclasses.asdict(current))) if current else {}
        c.require(
            all(view.get(k) == v for k, v in saved.items() if k != "binaries"),
            "calibration context changed",
        )
        for factor, p in zip(sorted({0, cfg["factor"]}), paths, strict=True):
            c.require(
                lab.sha(p) == saved["binaries"][(0, 1, 2, 4, 8).index(factor)],
                "uncalibrated binary",
            )
        kernel = evidence.Kernel(scan.Library(paths[-1]), cfg["tier"], cfg["tile"])
        original = evidence.Kernel(scan.Library(paths[0]), old["tier"], old["tile"])
        runtime = Runtime(models, kernel, original)
        if args.step == "calibrate":
            with patch.object(evidence, "evaluate", evaluate):
                for profile in lab.SCRIPTS:
                    for k in (kernel, None):
                        phase.verify_live(k, profile)
            c.save(out / "operations.json", list(count_operations(runtime)))
        if args.step == "time":
            with patch.object(prior, "PLANS", PLANS), patch.object(prior, "COMPARISONS", PAIRS):
                rows = list(prior.services(runtime, args.sealed))
                summary, ratios = prior.summarize(rows)
            c.save(out / "time.json", dict(trials=rows, summary=summary, intervals=ratios))
            scores.table(out / "ratios.csv", ratios)
            scores.table(out / "times.csv", summary)
        if args.step == "regression":
            prior.regression_run(runtime, out, args.catalog, args.sealed, args.anchored)
        if args.step == "transfer":
            prior.transfer_run(runtime, out, args.catalog, args.sealed, args.work)
            scores.summarize(out, args.work / "transfer.gz")
            for name in (
                "scores.json",
                "paired.csv",
                "panels.csv",
                "diagnostics.csv",
                "verified.der",
            ):
                c.require(
                    lab.sha(out / name) == lab.sha(phase.PRIOR / "corrected" / name), "score drift"
                )
        if args.step == "memory":
            prior.memory_run(runtime, out, args.sealed)
        if args.step == "temporal":
            import temporal

            temporal.run(runtime, args.sealed, HERE, args.work / "transfer.gz", args.catalog)
        lab.unchanged(models)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "step",
        choices=("public", "calibrate", "time", "regression", "transfer", "memory", "temporal"),
    )
    ap.add_argument("work", type=Path)
    for name in ("catalog", "sealed", "anchored"):
        ap.add_argument("--" + name, type=Path)
    run(ap.parse_args())
