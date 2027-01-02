"""Phase 2 versus Phase 3. Run in a dedicated, assembled BCIR process.

This study adapts the unchanged Phase 1 measurement boundary and uses
the exact same Q15 executable for all arms. All overrides are local
to this single-process harness and end before returning to the caller.
"""

import argparse
import contextlib
import csv
import io
import dataclasses
import itertools
import json
import math
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
OLD = HERE.parents[1] / "bcir-intel-phase2"
sys.path.insert(0, str(OLD))
from service import c, lab, phase, prior
import fanout

EV = HERE / "evaluation"
MODES = ("phase2", "shared", "rows", "phase3")
PAIRS = (*zip(MODES[:-1], MODES[1:], strict=True), ("phase2", "phase3"))
require = c.require


def generic_record(frame, request, hits):
    from unicode import envelope

    at = request.admission.at
    if at not in frame.receipts:
        frame.receipts[at] = envelope._pin(dataclasses.asdict(request.admission))
    return frame.encode(frame.receipts[at], request.q, hits)


class Runtime(phase.Runtime):
    def execute(self, engine, raw, queries, models, mode="phase3"):
        from intel_driver import evidence
        from intel_driver.phase2 import evidence as old
        from intel_driver.phase3 import evidence as new
        from unicode import offline_rag as rag

        require(mode in MODES, "unknown paired plan")
        with contextlib.ExitStack() as stack:
            execute = old.evaluate if mode == "phase2" else new.evaluate
            stack.enter_context(patch.object(evidence, "evaluate", execute))
            if mode in ("shared", "rows"):
                stack.enter_context(
                    patch.object(new, "_dense", lambda pair, _: rag.encode("dense", pair))
                )
            if mode == "shared":
                stack.enter_context(patch.object(new._Records, "record", generic_record))
            return super().execute(engine, raw, queries, models, "fused")


def counters(runtime):
    import benchmark, attribution
    from db.sources import Registry
    from intel_driver import scan
    from intel_driver.phase2.frame import Frame
    from intel_driver.phase3.evidence import _Records
    from unicode import envelope, lookup, offline_rag

    events = dict(
        current=(lookup, "_current"),
        plans=(lookup, "_plans"),
        fetch=(Registry, "fetch"),
        journal=(Registry, "_admission_state"),
        generic=(envelope.wire, "encode_lookup"),
        encode=(Frame, "encode"),
        direct=(_Records, "record"),
        vectors=(offline_rag, "encode"),
        pack=(scan.Batch, "__init__"),
        run=(scan.Batch, "run"),
    )
    for profile, workload, raw, qs in benchmark.workloads(None):
        expected = None
        for mode in ("phase2", "phase3"):
            with lab.catalog(profile, raw) as (engine, _), attribution.calls(events) as counts:
                actual = runtime.execute(engine, raw, qs, runtime.models, mode)[:2]
            if expected is None:
                expected = actual
            require(expected == actual, "counted service differs")
            yield dict(
                profile=profile, workload=workload, mode=mode, **{k: counts[k] for k in events}
            )


@contextlib.contextmanager
def comparison():
    with patch.object(prior, "PLANS", MODES), patch.object(prior, "COMPARISONS", PAIRS):
        yield


def summarize(rows):
    with comparison():
        summary, intervals = prior.summarize(rows)
    for s in summary:
        group = [
            r
            for r in rows
            if (r["mode"], r["workload"], bool(r["repeat"]))
            == (s["mode"], s["workload"], s["warm"])
        ]
        if s["warm"]:
            values = sorted(r["wall_ns"] for r in group)
            s["p99_ms"] = values[math.ceil(len(values) * 0.99) - 1] / 1e6
        else:
            s["p99_ms"] = None
    return summary, intervals


def profile_rows(rows):
    for p, workload in itertools.product(lab.SCRIPTS, lab.TIMED):
        group = [r for r in rows if r["profile"] == p and r["workload"] == workload and r["repeat"]]
        times = {m: sum(r["wall_ns"] for r in group if r["mode"] == m) for m in MODES}
        yield dict(
            profile=p,
            workload=workload,
            questions=sum(r["questions"] for r in group if r["mode"] == "phase3"),
            **times,
            ratio=times["phase2"] / times["phase3"],
        )


def timing(runtime, sealed):
    import scores

    with comparison():
        rows = list(prior.services(runtime, sealed))
    summary, intervals = summarize(rows)
    c.save(EV / "time.json", dict(trials=rows, summary=summary, intervals=intervals))
    scores.table(EV / "times.csv", summary)
    scores.table(EV / "ratios.csv", intervals)
    scores.table(EV / "profiles.csv", list(profile_rows(rows)))
    print(intervals, flush=True)


def validate_kernel(td):
    from intel_driver import evidence, scan
    from intel_driver.phase2 import tuning

    path = OLD / "evaluation/calibration.json"
    saved = c.read(path)
    factor = saved["factor"]
    binary = tuning.build(td, "q15", unroll=factor)
    scope = tuning.Scope.current("q15", saved["scope"]["shape"], [binary])
    live = json.loads(json.dumps(dataclasses.asdict(scope))) if scope else {}
    validate_scope(live, saved)
    kernel = evidence.Kernel(scan.Library(binary), saved["tier"], saved["tile"])
    c.save(
        EV / "kernel.json",
        dict(source=lab.sha(path), scope=live, tier=kernel.tier, tile=kernel.tile, factor=factor),
    )
    return kernel


def validate_scope(live, saved):
    wanted = dict(saved["scope"])
    wanted["binaries"] = [wanted["binaries"][(0, 1, 2, 4, 8).index(saved["factor"])]]
    require(wanted == live, "changed Phase 2 host, compiler or kernel")


def run(args):
    models = lab.load_models()
    from intel_driver import evidence, scan
    from intel_driver.phase3 import evidence as new

    args.work.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.work) as td:
        if args.step == "public":
            kernel = None
            if sys.platform == "linux":
                kernel = evidence.Kernel(scan.Library(scan.build(td)), "scalar", 16)
            with patch.object(evidence, "evaluate", new.evaluate):
                phase.smoke(kernel, models, lab.split(), True)
                # The prior smoke helper calls verify_live only on its last batch.
                for profile in lab.SCRIPTS:
                    phase.verify_live(kernel, profile)
            return
        EV.mkdir(exist_ok=True)
        kernel = validate_kernel(td)
        runtime = Runtime(models, kernel)
        for name in STEPS if args.step == "full" else (args.step,):
            print("Phase 3", name, flush=True)
            if name == "verify":
                with patch.object(evidence, "evaluate", new.evaluate):
                    for profile in lab.SCRIPTS:
                        for k in (None, kernel):
                            phase.verify_live(k, profile)
                writes = {
                    w: fanout.writer(Path(td) / w, new.evaluate, kernel, w) for w in fanout.WRITES
                }
                c.save(
                    EV / "operations.json",
                    dict(
                        rows=list(counters(runtime)),
                        writers=writes,
                        profiles=list(lab.SCRIPTS),
                        vetoes=len(lab.SCRIPTS) * 6,
                    ),
                )
            elif name == "time":
                timing(runtime, args.sealed)
            elif name == "regression":
                prior.regression_run(runtime, EV, args.catalog, args.sealed, args.anchored)
            elif name == "memory":
                prior.memory_run(runtime, EV, args.sealed)
            elif name == "transfer":
                import scores

                prior.transfer_run(runtime, EV, args.catalog, args.sealed, args.work)
                scores.summarize(EV, args.work / "transfer.gz")
            elif name == "temporal":
                import temporal

                temporal.run(runtime, args.sealed, EV, args.work / "transfer.gz", args.catalog)
            lab.unchanged(models)
    if args.step == "full":
        check()


STEPS = ("verify", "time", "regression", "memory", "transfer", "temporal")


def check_counts():
    source = OLD / "evaluation/calibration.json"
    saved = c.read(source)
    kernel = c.read(EV / "kernel.json")
    validate_scope(kernel["scope"], saved)
    require(
        kernel["source"] == lab.sha(source)
        and all(kernel[k] == saved[k] for k in ("tier", "tile", "factor")),
        "kernel",
    )
    ops = c.read(EV / "operations.json")
    prior_writes = c.read(OLD / "fanout.json")["writers"]
    require(
        ops["writers"] == {w: prior_writes["scoped/" + w] for w in fanout.WRITES}, "writer mismatch"
    )
    require(ops["profiles"] == list(lab.SCRIPTS) and ops["vetoes"] == 144, "vetoes")
    require(len(ops["rows"]) == 96, "operations count")
    pairs = {(r["profile"], r["workload"], r["mode"]): r for r in ops["rows"]}
    for p, w in itertools.product(lab.SCRIPTS, lab.TIMED):
        a, b = [pairs[p, w, m] for m in ("phase2", "phase3")]
        for r in (a, b):
            require(
                r["current"] == 9 and r["fetch"] == 2 and r["plans"] == 2 and r["journal"] == 14,
                "live coverage",
            )
        require(
            a["generic"] == 2
            and b["generic"] == 1
            and a["encode"] == b["direct"] > 0
            and a["vectors"] == a["encode"] == 2 * (b["vectors"] - 1)
            and a["direct"] == b["encode"] == 0
            and a["run"] == b["run"] == a["pack"] == 2 * b["pack"] > 0,
            "execution drift",
        )


def check_table(name, rows):
    expected = io.StringIO()
    writer = csv.DictWriter(expected, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    require((EV / name).read_text(encoding="utf-8") == expected.getvalue(), "table drift " + name)


def check():
    import check_release, temporal

    check_counts()
    data = c.read(EV / "time.json")
    rows = data["trials"]
    grid = set(itertools.product(lab.SCRIPTS, lab.TIMED, MODES, range(6)))
    require(
        len(grid) == len(rows)
        and grid == {(r["profile"], r["workload"], r["mode"], r["repeat"]) for r in rows},
        "time grid",
    )
    require(all(0 < r["scan_ns"] < r["wall_ns"] and r["unique"] > 0 for r in rows), "timing")
    control = {
        (r["profile"], r["workload"]): (r["questions"], r["unique"])
        for r in c.read(OLD / "evaluation/time.json")["trials"]
        if r["mode"] == "phase2"
    }
    slots = set()
    for r in rows:
        require(
            (r["questions"], r["unique"]) == control[r["profile"], r["workload"]], "request drift"
        )
        require(
            r["wall_ns"] == sum(r[k] for k in ("lookup_ns", "verify_ns", "model_ns", "prepare_ns")),
            "elapsed accounting",
        )
        require(r["frames"] == 1 + int(r["mode"] == "phase2"), "template count")
        slots.add((r["profile"], r["workload"], r["order"], r["repeat"]))
    require(
        slots == set(itertools.product(lab.SCRIPTS, lab.TIMED, range(len(MODES)), range(6))),
        "paired order",
    )
    summary, intervals = summarize(rows)
    check_table("times.csv", summary)
    check_table("ratios.csv", intervals)
    check_table("profiles.csv", list(profile_rows(rows)))
    require(data["summary"] == summary and data["intervals"] == intervals, "timing totals")
    check_release.check_folder(EV)
    temporal.check(EV)
    for name in ("scores.json", "panels.csv", "paired.csv", "diagnostics.csv", "verified.der"):
        require(lab.sha(EV / name) == lab.sha(OLD / "evaluation" / name), "score changed " + name)
    for name in ("temporal-scores.json", "temporal-counts.csv"):
        require(lab.sha(EV / name) == lab.sha(OLD / name), "temporal drift " + name)
    for name in ("regression.json", "transfer.json"):
        prev, now = (c.read(folder / name) for folder in (OLD / "evaluation", EV))
        require(
            prev["trace"] == now["trace"]
            and prior.audit_payload(prev["scalar"]) == prior.audit_payload(now["scalar"]),
            "profile drift",
        )
        if name == "regression.json":
            require(
                prev["panels"] == now["panels"] and prev["items"] == now["items"],
                "regression drift",
            )
    old, now = (c.read(folder / "memory.json") for folder in (OLD / "evaluation", EV))
    require(set(old) == set(now) == set(lab.SCRIPTS), "memory coverage")
    for p in old:
        require(
            all(v == now[p][k] for k, v in old[p].items() if k != "elapsed_ns"), "retention drift"
        )
    print(
        "Phase 3 service timing, safety, scores, temporal and retention evidence verified",
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("full", "check", "public", *STEPS))
    parser.add_argument("--work", type=Path)
    for key in ("sealed", "catalog", "anchored"):
        parser.add_argument("--" + key, type=Path)
    args = parser.parse_args()
    if args.step == "check":
        check()
    else:
        if not args.work:
            parser.error("supply a private --work directory")
        if args.step not in ("public", "verify") and not args.sealed:
            parser.error("paired replay requires --sealed")
        if args.step in ("full", "transfer", "regression", "temporal") and not args.catalog:
            parser.error("Unicode replay requires --catalog")
        if args.step in ("full", "regression") and not args.anchored:
            parser.error("frozen replay requires --anchored")
        run(args)
