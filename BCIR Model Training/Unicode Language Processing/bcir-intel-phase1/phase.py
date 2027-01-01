"""Adapters for the locked readers. No changes in the reference source tree."""

import contextlib
import functools
import sys
from pathlib import Path
from time import perf_counter_ns as clock
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
PRIOR = ROOT.parent / "bcir-semantic-generalization"
sys.path.insert(0, str(PRIOR))
import lab
from lab import c


def calibrate(lib, worlds):
    import domain
    from intel_driver import evidence, scan
    from unicode import offline_rag as rag

    samples = []
    groups = []
    for profile, group in lab.batches(worlds):
        raw, tasks = lab.bundle(group)
        qs = [domain.extract(t[1]) for _, t in tasks]
        with lab.catalog(profile, raw) as (engine, _):
            pairs = dict.fromkeys((rag.key(q.subject), rag.key(q.relation)) for q in qs if q)
            req = {p: engine._request(p, rag.MODES["hybrid"], 3) for p in pairs}
            ids = rag.lookup._current(engine.index, next(iter(req.values()))).rows
            refs = list(evidence._rank(engine, req, ids, None))
            for j, job in enumerate(evidence.batches(engine, req, ids)):
                samples.append((job, tuple(refs[j * 8 : j * 8 + 8])))
                groups.append((profile, len(ids), job.count))
    winner, times = scan.calibrate(lib, samples, repeats=2)
    return evidence.Kernel(lib, *winner), dict(
        tier=winner[0],
        tile=winner[1],
        groups=groups,
        rounds=[dict(tier=t, tile=n, ns=v) for (t, n), v in times.items()],
    )


def verify_live(kernel, profile):
    from db.sources import Registry
    from intel_driver.evidence import evaluate
    from slm.evidence_batch import Query
    from unicode import offline_rag as rag
    from unicode.rag_checks import ingest, reader
    import tempfile

    raw = ("A\thome\tA at X\n" * 5 + "A\thome\tA at Y\n" + "É\thome\tÉ at X\n" * 4).encode()
    qs = (
        Query("A", "home", "Y"),
        Query("E\u0301", "home", "X"),
        Query("É", "home", "Y"),
        Query("é", "home", "X"),
        None,
    )

    def parse(text, *_):
        a, b = text.split(" at ")
        return a, "home", b

    def propose(values):
        return [(0, 1, 2) for _ in values]

    for case in ("revoke", "expiry", "replace"):
        with tempfile.TemporaryDirectory() as tmp:
            reg = Registry(Path(tmp))
            now = [1]
            gen = lab.generation(profile)
            pub = ingest(reg, (rag.Capture("file", "record", raw),), 1, gen)
            service = reader(reg, pub, lambda now=now: now[0])
            call = functools.partial(evaluate, service, queries=qs, parse=parse, kernel=kernel)
            a = call(raw=raw, predict=propose)
            c.require(
                a[0].observed.status == "conflict" and [d.allowed for d in a] == [2, 1, 0, 2, 2],
                "binding or conflict",
            )
            c.require(
                all(
                    q is None or row.observed == service.ask(*q.pair)
                    for q, row in zip(qs, a, strict=True)
                ),
                "citation drift",
            )
            c.require(
                all(d.allowed == 2 for d in call(raw=raw + b"!", predict=propose)),
                "capture substitution",
            )

            def change(values, case=case, now=now, reg=reg, tmp=tmp, gen=gen):
                now[0] = 2
                if case == "revoke":
                    reg.apply(
                        [dict(op="revoke", org="team", source="file", at=2)], base=reg.current()
                    )
                elif case == "expiry":
                    now[0] = 61
                else:
                    ingest(
                        Registry(Path(tmp)),
                        (rag.Capture("file", "record", raw.replace(b"at X", b"at Z")),),
                        2,
                        gen,
                        first=False,
                    )
                return propose(values)

            try:
                call(raw=raw, predict=change)
            except ValueError:
                continue
            raise ValueError("changed scope escaped")


class Runtime:
    def __init__(self, models, kernel):
        from intel_driver.reader import EvidenceTable

        self.models = models
        self.kernel = kernel
        self.table = EvidenceTable.compile(
            self.identities(), lambda inputs: lab.forward(self.models, inputs)[0]
        )
        self.control = lab.execute

    def identities(self):
        import experiment as ex

        return tuple(ex.fit.state_digest(m) for m in self.models.values())

    def execute(self, engine, raw, queries, models, mode="fused"):
        import domain
        from intel_driver.evidence import evaluate

        if mode in ("scalar", "indexed"):
            return self.control(engine, raw, queries, models, mode)
        c.require(models is self.models and mode in ("group", "kernel", "fused"), "adapter")
        t = {}
        conf = []

        def predict(values):
            t["lookup_ns"] = clock() - start
            features = [domain.features(q, v) for q, v in zip(queries, values, strict=True)]
            mark = clock()
            if mode == "fused":
                preds = self.table.predict(self.identities(), features)
            else:
                preds = lab.forward(models, features)[0]
            t["model_ns"] = clock() - mark
            conf.extend(tuple(r[1] for r in p) for p in preds)
            result = [tuple(r[0] for r in p) for p in preds]
            t["prepare_ns"] = clock() - start - t["lookup_ns"] - t["model_ns"]
            return result

        start = clock()
        out = evaluate(
            engine,
            raw,
            queries,
            domain.parse,
            predict,
            kernel=None if mode == "group" else self.kernel,
            timings=t,
        )
        t["wall_ns"] = clock() - start
        t["verify_ns"] = t["wall_ns"] - t["model_ns"] - t["prepare_ns"] - t["lookup_ns"]
        return out, conf, t

    @contextlib.contextmanager
    def adapter(self):
        # Swap only the executor inside this single-process scoring harness.
        # The frozen module, source fingerprints, text, and scorers stay intact.
        with patch.object(lab, "execute", self.execute):
            yield


def smoke(kernel, models, worlds, all_profiles=False):
    import domain

    runtime = Runtime(models, kernel)
    for profile, group in lab.batches(worlds, 8):
        raw, tasks = lab.bundle(group[:1])
        qs = [domain.extract(t[1]) for _, t in tasks]
        with lab.catalog(profile, raw) as (reader, _):
            control = runtime.control(reader, raw, qs, models, "scalar")[:2]
            for mode in ("group", "kernel", "fused"):
                c.require(
                    runtime.execute(reader, raw, qs, models, mode)[:2] == control,
                    "open parity " + profile + " " + mode,
                )
        if not all_profiles:
            break
    verify_live(kernel, profile)
    lab.unchanged(models)
    print("Open predictions, proofs and live vetoes passed", flush=True)


if __name__ == "__main__":
    import tempfile

    models = lab.load_models()
    from intel_driver import scan, evidence

    with tempfile.TemporaryDirectory() as tmp:
        lib = scan.Library(scan.build(tmp))
        smoke(evidence.Kernel(lib, list(lib.entries)[-1], 16), models, lab.split())
