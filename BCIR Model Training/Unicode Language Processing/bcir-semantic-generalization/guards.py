"""Live tests on small disposable catalogs, including invalidation inside inference."""

import tempfile
from pathlib import Path


def run(generation):
    from db.sources import Registry
    from slm.evidence_batch import Query, evaluate
    from unicode import offline_rag as rag
    from unicode.rag_checks import ingest, reader

    def parse(text, *_):
        who, where = text.split(" at ")
        return who, "home", where

    def propose(values):
        return [(0, 1, 2) for _ in values]

    def must_abort(fn):
        try:
            fn()
        except ValueError:
            return
        raise AssertionError("invalidated batch escaped")

    raw = ("A\thome\tA at X\n" * 5 + "A\thome\tA at Y\n" + "É\thome\tÉ at X\n" * 4).encode()
    qs = (
        Query("A", "home", "Y"),
        Query("E\u0301", "home", "X"),
        Query("É", "home", "Y"),
        Query("é", "home", "X"),
        None,
    )
    for mode in ("scalar", "grouped", "replay", "indexed"):
        for event in ("expiry", "replace", "revoke"):
            with tempfile.TemporaryDirectory() as tmp:
                reg = Registry(Path(tmp))
                now = [1]
                cap = rag.Capture("file", "record", raw)
                pub = ingest(reg, (cap,), 1, generation)
                service = reader(reg, pub, lambda: now[0])

                def call(fn, capture=raw):
                    return evaluate(service, capture, qs, parse, fn, mode=mode)

                before = call(propose)
                assert before[0].observed.status == "conflict"
                assert [a.allowed for a in before] == [2, 1, 0, 2, 2]
                assert [a.released for a in before] == [
                    (2, 2, 2),
                    (2, 1, 2),
                    (0, 2, 2),
                    (2, 2, 2),
                    (2, 2, 2),
                ]
                for q, a in zip(qs, before, strict=True):
                    if q:
                        assert a.observed == service.ask(*q.pair)
                assert all(x.allowed == 2 for x in call(propose, raw + b"!"))

                def intervene(values):
                    now[0] = 2
                    if event == "expiry":
                        now[0] = 61
                    elif event == "replace":
                        new = rag.Capture("file", "record", raw.replace(b"at X", b"at Z"))
                        ingest(Registry(Path(tmp)), (new,), 2, generation, first=False)
                    else:
                        reg.apply(
                            [dict(op="revoke", org="team", source="file", at=2)], base=reg.current()
                        )
                    return propose(values)

                must_abort(lambda: call(intervene))
    print("four plans, equal citations and 12 mid-batch invalidations passed")
