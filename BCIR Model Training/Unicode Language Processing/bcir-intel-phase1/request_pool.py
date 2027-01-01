"""Two simultaneous development requests. Select independently of training."""

import concurrent.futures
import contextlib
import dataclasses
import hashlib
import os
import tempfile
import threading
from time import perf_counter_ns as clock

import phase
from phase import ROOT, c, lab


def run(runtime):
    import domain
    from intel_driver import placement

    before = os.sched_getaffinity(0)
    records = []
    with contextlib.ExitStack() as stack:
        for profile, group in lab.batches(lab.split()):
            raw, tasks = lab.bundle(group[:1])
            qs = [domain.extract(t[1]) for _, t in tasks]
            engine, _ = stack.enter_context(lab.catalog(profile, raw))
            expected = runtime.control(engine, raw, qs, runtime.models, "scalar")[:2]
            records.append((engine, raw, qs, expected))
        c.require(len(records) == 24, "profile count")

        def trial(i):
            pair = sorted(os.sched_getaffinity(0))
            c.require(len(pair) == 2, "need two workers")
            ready = threading.Barrier(2, timeout=120)

            def task(slot):
                with placement._mask((pair[slot],)):
                    ready.wait()
                    start = clock()
                    out = []
                    for n in range(slot, 24, 2):
                        j = (n + 6 * i) % 24
                        engine, raw, qs, _ = records[j]
                        result = runtime.execute(engine, raw, qs, runtime.models, "fused")
                        out.append((j, result[:2]))
                    return start, clock(), out

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                second = pool.submit(task, 1)
                a = task(0)
                b = second.result()
            elapsed = max(a[1], b[1]) - min(a[0], b[0])
            h = hashlib.sha256()
            for j, result in sorted(a[2] + b[2]):
                c.require(result == records[j][3], "concurrent proof or score drift")
                out, conf = result
                h.update(c.obj([[d.proposed, d.released, lab.proof(d)] for d in out]))
                h.update(c.obj(conf))
            return elapsed, h.digest()

        kernel = runtime.kernel
        key = "/".join(("release-v1", kernel.tier, str(kernel.tile), *runtime.identities()))
        schedule = placement.Scheduler()
        start = clock()
        choice = schedule.select(key, trial)
        duration = clock() - start
        c.require(os.sched_getaffinity(0) == before, "placement not restored")
    c.save(
        ROOT / "evaluation/pool.json",
        dict(
            choice=dataclasses.asdict(choice),
            elapsed_ns=duration,
            requests=sum(len(r[2]) for r in records),
            profiles=len(records),
        ),
    )
    print("release placement", choice.pair, choice.times, flush=True)


if __name__ == "__main__":
    models = lab.load_models()
    from intel_driver import evidence, scan

    with tempfile.TemporaryDirectory() as td:
        lib = scan.Library(scan.build(td))
        meta = c.read(ROOT / "evaluation/calibration.json")
        run(phase.Runtime(models, evidence.Kernel(lib, meta["tier"], meta["tile"])))
    lab.unchanged(models)
