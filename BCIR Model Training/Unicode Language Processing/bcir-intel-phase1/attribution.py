"""Count operations on public workloads separately from uninstrumented timing."""

import collections
import contextlib
from unittest.mock import patch
import tempfile
from pathlib import Path

import phase
from phase import ROOT, c, lab


@contextlib.contextmanager
def calls(events):
    """Wrap the exact call sites, including frames a sampling profiler might skip."""
    tally = collections.Counter()
    with contextlib.ExitStack() as stack:
        for key, (owner, method) in events.items():
            original = getattr(owner, method)

            def wrapped(*args, original=original, key=key, **kwargs):
                tally[key] += 1
                return original(*args, **kwargs)

            stack.enter_context(patch.object(owner, method, wrapped))
        yield tally


def count(runtime, locations):
    import benchmark
    from db.sources import Registry
    from unicode import lookup, envelope
    from intel_driver import evidence, reader, scan

    events = dict(
        admission=(lookup, "_current"),
        plan=(lookup, "_plans"),
        reference=(lookup, "_reference"),
        fetch=(Registry, "fetch"),
        describe=(Registry, "describe"),
        registry_load=(Registry, "_load"),
        encode=(envelope.wire, "encode_lookup"),
        decode=(envelope.wire, "decode_lookup"),
        replay=(envelope, "replay"),
        shared_pass=(evidence, "_pass"),
        native_batch=(scan.Batch, "run"),
        neural=(lab, "forward"),
        table=(reader.EvidenceTable, "predict"),
    )
    for profile, workload, raw, qs in benchmark.workloads(None):
        expected = None
        for mode in ("scalar", "indexed", "group", "kernel", "fused"):
            with lab.catalog(profile, raw) as (engine, _):
                with calls(events) as tally:
                    output = runtime.execute(engine, raw, qs, runtime.models, mode)[:2]
            if expected is None:
                expected = output
            c.require(expected == output, "profiled path changed result")
            yield dict(
                profile=profile,
                workload=workload,
                mode=mode,
                questions=len(qs),
                pairs=len({q.pair for q in qs if q}),
                **{k: tally[k] for k in events},
            )
    for k, (owner, method) in events.items():
        fn = getattr(owner, method)
        locations[k] = Path(fn.__code__.co_filename).name + "." + fn.__qualname__


if __name__ == "__main__":
    models = lab.load_models()
    from intel_driver import evidence, scan

    with tempfile.TemporaryDirectory() as td:
        lib = scan.Library(scan.build(td))
        chosen = c.read(ROOT / "evaluation/calibration.json")
        runtime = phase.Runtime(models, evidence.Kernel(lib, chosen["tier"], chosen["tile"]))
        locations = {}
        rows = list(count(runtime, locations))
        lab.unchanged(models)
        c.save(ROOT / "operations.json", dict(events=locations, rows=rows))
