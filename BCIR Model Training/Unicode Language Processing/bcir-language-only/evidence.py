"""Exact record and literal query control, and independent passage acquisition."""

from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns as clock

import course as c


def exact(item, rows, rp):
    if item["skill"] == "orthography":
        a, b = (rows[ord(rp.nfc_lf(item[k])[-1])] for k in ("c", "q"))
        return int(all(a[x] == b[x] for x in ("script", "general_category")))
    if item["skill"] == "reading":
        query = rp.nfc_lf(item["q"])
        who, where = (rp.nfc_lf(item[field]) for field in ("subject", "place"))
        c.require(who in query and where in query, "query literal")
        if any(
            who in rp.nfc_lf(text) and where in rp.nfc_lf(text)
            for _, text in item["docs"]
        ):
            return 1
    return 2


def live(items, bindings):
    from db import sources
    from unicode import offline_rag as rag
    from unicode.rag_checks import ingest, reader

    results = {}
    for lang, profile in c.LANG.items():
        subset = [r for r in items if r["skill"] == "reading" and r["lang"] == lang]
        for offset in range(0, len(subset), 8):
            chunk = subset[offset : offset + 8]
            with TemporaryDirectory() as tmp:
                registry = sources.Registry(Path(tmp))
                raw = "".join(
                    f"{n}\thome\t{text}\n" for r in chunk for n, text in r["docs"]
                ).encode()
                caps = (rag.Capture("file", "story", raw),)
                start = clock()
                pub = ingest(registry, caps, 1, bindings[profile]["generation"])
                engine = reader(registry, pub, lambda: 1)
                setup = clock() - start
                for j, row in enumerate(chunk):
                    name = row["subject"]
                    oracle = next((text for n, text in row["docs"] if n == name), "")
                    wrong = next(text for n, text in row["docs"] if n != name)
                    c.require(name not in wrong, "irrelevant subject")
                    start = clock()
                    answer = engine.ask(name, "home", mode="hybrid", k=3)
                    stop = clock()
                    value = answer.value or ""
                    pin = answer.citation
                    if pin:
                        c.require(
                            pin.sha256 == c.sha(raw)
                            and 0 <= pin.begin < pin.end <= len(raw)
                            and raw[pin.begin : pin.end] == value.encode()
                            and value == oracle,
                            "source citation",
                        )
                    else:
                        c.require(not value, "uncited release")
                    end = clock()
                    results[row["family"]] = {
                        "F-oracle": oracle,
                        "F-wrong": wrong,
                        "F-live": value,
                        "F-empty": "",
                        "lookup_ns": stop - start,
                        "citation_audit_ns": end - stop,
                        "setup_ns": setup if not j else 0,
                        "proof": answer.envelope_sha256,
                        "span": None
                        if pin is None
                        else [pin.sha256, pin.begin, pin.end],
                    }
    return results
