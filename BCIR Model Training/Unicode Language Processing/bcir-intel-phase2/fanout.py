"""Supplementary protected fan-out experiment. Run from an assembled BCIR checkout.

Each publisher validates the same immutable capture and indexes only its disjoint
contiguous slice. All cells keep the 24 records, row order and supported answers.
The temperature labels refer to a fresh registry instance and its warm reuse.
OS page-cache eviction is neither requested nor implied. A fixed proposal keeps
neural work outside this experiment. Run with --check for a pure archive audit.
"""

import contextlib
import hashlib
import json
import math
from pathlib import Path
import random
from statistics import median
import sys
import tempfile
from time import perf_counter_ns as clock
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
OUT = HERE / "fanout.json"
PLANS = ("fused", "scoped")
COUNTS = (1, 2, 3)
FANOUT = (1, 6, 24)
WRITES = ("revoke", "replace", "withdraw")
WARM = 12
RAW = "".join(f"X{i}\thome\tX{i} at Y{i}\n" for i in range(24)).encode()
ORDER = [8 * j + i for i in range(8) for j in range(3)]


def require(ok):
    if not ok:
        raise ValueError("fanout parity or coverage")


def parse(text, *_):
    a, b = text.split(" at ")
    return a, "home", b


def propose(values):
    return [(0, 1, 2)] * len(values)


def publish(folder, count):
    from bcir.hosted.training.unicode_profiles import LATIN
    from db.sources import Registry
    from unicode import offline_rag as rag, rag_checks

    kinds = rag_checks.KINDS[:count]

    def partition(capture, revision, sha):
        start = kinds.index(capture.source) * (24 // count)
        return list(rag._parse(capture, revision, sha))[start : start + 24 // count]

    def project(registry, org, captures, at, generation):
        return rag._publish(
            registry,
            org,
            captures,
            at,
            generation,
            partition,
            rag.Catalog,
            ("lexical", "dense", "structured"),
        )

    captures = tuple(rag.Capture(kind, "story", RAW) for kind in kinds)
    return rag_checks.ingest(Registry(folder), captures, 1, LATIN.generation, publish=project)


@contextlib.contextmanager
def instrument(timing):
    """Exclusive buckets. Skip nested calls when binding the template."""
    from db import retrieval, sources
    from unicode import envelope
    from intel_driver.phase2.frame import Frame

    sites = {
        "journal": [(sources.Registry, "_admission_state"), (sources.Registry, "_load")],
        "head": [(sources.Registry, "current")],
        "fetch": [(retrieval, "records")],
        "der": [
            (envelope, "_describe"),
            (envelope, "_outcome"),
            (envelope.wire, "encode_lookup"),
            (Frame, "__init__"),
            (Frame, "encode"),
        ],
    }
    busy = False

    def wrap(fn, name):
        def call(*args, **kwargs):
            nonlocal busy
            if busy:
                return fn(*args, **kwargs)
            busy = True
            start = clock()
            try:
                return fn(*args, **kwargs)
            finally:
                timing[name]["ns"] += clock() - start
                timing[name]["calls"] += 1
                busy = False

        return call

    with contextlib.ExitStack() as stack:
        for name, points in sites.items():
            timing[name] = dict(ns=0, calls=0)
            for obj, method in points:
                stack.enter_context(patch.object(obj, method, wrap(getattr(obj, method), name)))
        yield


def run_cell(folder, count, n, plans, kernel, rng):
    from db.sources import Registry
    from slm.evidence_batch import Query
    from unicode.rag_checks import reader

    published = publish(folder, count)
    qs = tuple(Query(f"X{i}", "home", f"Y{i}") for i in ORDER[:n])
    ref = None
    for measured in (False, True):
        pool = {p: reader(Registry(folder), published, lambda: 1) for p in plans}
        for repeat in range(2 if measured else 1 + WARM):
            order = list(plans)
            rng.shuffle(order)
            for slot, p in enumerate(order):
                breakdown = {}
                with instrument(breakdown) if measured else contextlib.nullcontext():
                    start = clock()
                    result = plans[p](pool[p], RAW, qs, parse, propose, kernel=kernel)
                    ns = clock() - start
                require(
                    len(result) == n
                    and all(d.allowed == 1 and d.released == (2, 1, 2) for d in result)
                )
                require(len({d.observed.citation.source for d in result}) == min(count, n))
                if ref is None:
                    ref = result
                require(result == ref)
                proof = hashlib.sha256(
                    b"".join(bytes.fromhex(d.observed.envelope_sha256) for d in result)
                ).hexdigest()
                yield dict(
                    sources=count,
                    keys=n,
                    plan=p,
                    repeat=repeat,
                    order=slot,
                    proof=proof,
                    ns=ns,
                    parts=breakdown,
                )


def writer(folder, evaluate, kernel, change):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from db.sources import Registry
    from slm.evidence_batch import Query
    from unicode.rag_checks import reader

    pub = publish(folder, 3)
    now = [1]
    engine = reader(Registry(folder), pub, lambda: now[0])
    reg = Registry(folder)
    base = reg.current()
    if change == "withdraw":
        # Training approval is independent of retrieval. Withdrawing it
        # still changes the journal and invalidates the in-flight receipt.
        base = reg.apply(
            [
                dict(
                    op="approve",
                    org="team",
                    source="file",
                    object="story",
                    at=1,
                    revision=pub[0].facts[0].citation.revision,
                )
            ],
            base=base,
        )
    gate = Barrier(2, timeout=15)

    def mutate():
        gate.wait()
        item = dict(org="team", source="file", at=2)
        if change == "replace":
            event = dict(
                item,
                op="capture",
                object="story",
                payload="p",
                provenance="fixture",
                license="fixture",
            )
        elif change == "withdraw":
            event = dict(
                item, op="withdraw", object="story", revision=pub[0].facts[0].citation.revision
            )
        else:
            event = dict(item, op="revoke")
        return reg.apply([event], base=base, payloads={"p": RAW.replace(b"Y0", b"Z0")})

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(mutate)

        def race(values):
            require(values == ("X0 at Y0",))
            gate.wait()
            head = future.result(timeout=20)
            require(head != base and head == reg.current())
            now[0] = 2
            return propose(values)

        try:
            evaluate(engine, RAW, [Query("X0", "home", "Y0")], parse, race, kernel=kernel)
        except ValueError as exc:
            require(now[0] == 2 and str(exc) == "stale or mismatched source admission")
            return dict(base=base, head=future.result(), veto=str(exc))
        raise ValueError("interleaved publication escaped")


def summary(rows):
    # 108 warm samples per plan across the fixed, balanced scenario mix.
    out = {}
    for p in PLANS:
        part = [r for r in rows if r["plan"] == p and not r["parts"]]
        first = [r["ns"] for r in part if not r["repeat"]]
        warm = sorted(r["ns"] for r in part if r["repeat"])
        out[p] = dict(
            first_median_ns=median(first),
            warm_median_ns=median(warm),
            warm_n=len(warm),
            warm_p99_ns=warm[math.ceil(0.99 * len(warm)) - 1],
        )
    return out


def cells(rows):
    details = []
    for s in COUNTS:
        for n in FANOUT:
            pair = {}
            for plan in PLANS:
                part = [r for r in rows if (r["sources"], r["keys"], r["plan"]) == (s, n, plan)]
                wall = [r["ns"] for r in part if not r["parts"]]
                pair[plan] = dict(
                    first_ns=wall[0], warm_median_ns=median(wall[1:]), warm_total_ns=sum(wall[1:])
                )
            details.append(
                dict(
                    sources=s,
                    keys=n,
                    **pair,
                    warm_ratio=pair["fused"]["warm_total_ns"] / pair["scoped"]["warm_total_ns"],
                )
            )
    return details


def check():
    record = json.loads(OUT.read_bytes())
    rows = record["rows"]
    require(
        record["capture"] == hashlib.sha256(RAW).hexdigest() and record["summary"] == summary(rows)
    )
    require(record["cells"] == cells(rows) and len(bytes.fromhex(record["binary"])) == 32)
    prior = json.loads((HERE.parent / "bcir-intel-phase1/evaluation/calibration.json").read_bytes())
    require(all(record[k] == prior[k] for k in ("tier", "tile")))
    require(len(rows) == len(COUNTS) * len(FANOUT) * len(PLANS) * (WARM + 3))
    for s in COUNTS:
        for n in FANOUT:
            cell = [r for r in rows if (r["sources"], r["keys"]) == (s, n)]
            require(
                len({r["proof"] for r in cell}) == 1 and len(bytes.fromhex(cell[0]["proof"])) == 32
            )
            for measured in (False, True):
                for repeat in range(2 if measured else WARM + 1):
                    pair = [
                        r for r in cell if bool(r["parts"]) == measured and r["repeat"] == repeat
                    ]
                    require(
                        sorted(r["plan"] for r in pair) == list(PLANS)
                        and sorted(r["order"] for r in pair) == [0, 1]
                    )
                    for r in pair:
                        require(r["ns"] > 0)
                        if measured:
                            parts = r["parts"]
                            require(set(parts) == {"head", "journal", "fetch", "der"})
                            require(all(v["ns"] > 0 and v["calls"] > 0 for v in parts.values()))
                            require(sum(v["ns"] for v in parts.values()) <= r["ns"])
                            prior = r["plan"] == "fused"
                            require(
                                parts["fetch"]["calls"] == 2
                                and parts["der"]["calls"] == (6 * n if prior else 6 + 2 * n)
                            )
                            require(
                                parts["journal"]["calls"]
                                == (11 + n + 2 * min(s, n) if prior else 14)
                            )
    writes = record["writers"]
    require(set(writes) == {p + "/" + w for p in PLANS for w in WRITES})
    require(
        all(
            r["base"] != r["head"] and r["veto"] == "stale or mismatched source admission"
            for r in writes.values()
        )
    )
    for w in WRITES:
        require(writes["fused/" + w] == writes["scoped/" + w])
    require(len({r["head"] for r in writes.values()}) == len(WRITES))
    return record["summary"]


def run():
    sys.path[:0] = [
        str(Path.cwd()),
        str(Path.cwd() / "training/tools"),
        str(Path.cwd() / "training/tools/unicode"),
    ]
    from intel_driver import scan, evidence
    from intel_driver.phase2 import evidence as scoped

    plans = dict(fused=evidence.evaluate, scoped=scoped.evaluate)
    rng = random.Random(719)
    old = json.loads((HERE.parent / "bcir-intel-phase1/evaluation/calibration.json").read_bytes())
    with tempfile.TemporaryDirectory() as td:
        path = scan.build(td)
        kernel = evidence.Kernel(scan.Library(path), old["tier"], old["tile"])
        rows = []
        for s in COUNTS:
            for n in FANOUT:
                rows.extend(run_cell(Path(td) / f"case{s}-{n}", s, n, plans, kernel, rng))
        writes = {
            p + "/" + w: writer(Path(td) / (p + w), fn, kernel, w)
            for p, fn in plans.items()
            for w in WRITES
        }
        data = dict(
            tier=kernel.tier,
            tile=kernel.tile,
            binary=hashlib.sha256(path.read_bytes()).hexdigest(),
            capture=hashlib.sha256(RAW).hexdigest(),
            summary=summary(rows),
            cells=cells(rows),
            rows=rows,
            writers=writes,
        )
        OUT.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf8")


if __name__ == "__main__":
    if sys.argv[1:] != ["--check"]:
        run()
    print(check())
