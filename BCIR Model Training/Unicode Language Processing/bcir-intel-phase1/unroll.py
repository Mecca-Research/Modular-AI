"""Post-hoc GCC loop experiment prompted by the AVX2 stack traffic.

Compile disposable variants using only the trusted, pinned Q15 source.
No change to the calibrated service or held-input results.
"""

import collections
import random
import statistics
import subprocess
import tempfile
from pathlib import Path
from time import perf_counter_ns as clock

from phase import ROOT, lab, c
from probes import assembly


def build(folder):
    from intel_driver import scan

    (source,), _ = scan.runtime_unit()
    original = source.read_text()
    loop = "    for (unsigned j = 0; j < 2*D; j += 16) {"
    c.require(original.count(loop) == 2, "unrecognized AVX2 or VL loop")
    libs, code = {}, {}
    for factor in (0, 1, 2, 4, 8):
        prefix = folder / ("factor" + str(factor))
        source, library = prefix.with_suffix(".c"), prefix.with_suffix(".so")
        text = (
            original
            if not factor
            else original.replace(loop, f"#pragma GCC unroll {factor}\n" + loop)
        )
        source.write_text(text)
        subprocess.run(
            [
                "gcc",
                "-std=c11",
                "-O3",
                "-fPIC",
                "-shared",
                "-Wall",
                "-Wextra",
                "-Werror",
                source,
                "-o",
                library,
            ],
            check=True,
        )
        name = str(factor) if factor else "default"
        libs[name] = scan.Library(library)
        c.require({"avx2", "vl"} <= set(libs[name].entries), "missing AVX2 or AVX-512VL")
        code[name] = assembly(library, ["run_avx2", "run_vl"])
    return libs, code


def compare(libs):
    import domain
    from unicode import offline_rag as rag
    from intel_driver import evidence

    rng = random.Random(719)
    results = []
    for profile, group in lab.batches(lab.split()):
        raw, tasks = lab.bundle(group)
        qs = [domain.extract(t[1]) for _, t in tasks]
        with lab.catalog(profile, raw) as (engine, _):
            pairs = dict.fromkeys((rag.key(q.subject), rag.key(q.relation)) for q in qs if q)
            req = {p: engine._request(p, rag.MODES["hybrid"], 3) for p in pairs}
            ids = rag.lookup._current(engine.index, next(iter(req.values()))).rows
            jobs = list(evidence.batches(engine, req, ids))
            refs = list(evidence._rank(engine, req, ids, None))
            variants = {}
            for name, lib in libs.items():
                for tier in ("avx2", "vl"):
                    for tile in (16, 32):
                        now = [r for job in jobs for r in job.run(lib, tier, tile)]
                        c.require(now == refs, "changed result")
                        variants[name, tier, tile] = [job.bind(lib, tier, tile) for job in jobs]
            samples = collections.defaultdict(list)
            for i in range(10):
                order = list(variants)
                rng.shuffle(order)
                for key in order:
                    calls = variants[key]
                    start = clock()
                    for _ in range(16):
                        for execute in calls:
                            execute()
                    ns = clock() - start
                    if i:
                        samples[key].append(ns)
            for (factor, tier, tile), v in samples.items():
                base = samples["default", tier, tile]
                results.append(
                    dict(
                        profile=profile,
                        unroll=factor,
                        tier=tier,
                        tile=tile,
                        requests=len(req) * 16,
                        ns=v,
                        ratio=statistics.median(base) / statistics.median(v),
                    )
                )
    return results


if __name__ == "__main__":
    lab.load_models()
    with tempfile.TemporaryDirectory() as td:
        libs, code = build(Path(td))
        trials = compare(libs)
        c.save(ROOT / "unroll.json", dict(assembly=code, trials=trials))
        for tier in ("avx2", "vl"):
            for name in libs:
                values = [r["ratio"] for r in trials if r["unroll"] == name and r["tier"] == tier]
                print(
                    tier,
                    name,
                    code[name]["run_" + tier]["frame_references"],
                    round(statistics.median(values), 3),
                    sum(x > 1 for x in values),
                )
