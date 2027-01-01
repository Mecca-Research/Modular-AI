"""Post-fit coverage check. Never reads targets for scoring or runs a model."""

import argparse
import hashlib
from pathlib import Path

import audit
import course as c


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path)
    parser.add_argument("sealed", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    rp, rows = c.catalog(args.catalog)
    inputs = c.read_split("test", args.sealed)
    lock = c.verify_lock()
    probes = {}
    for language in c.LANG:
        probes[language] = [
            (x["c"] + "\n" + x["q"]).encode() for x in inputs if x["lang"] == language
        ]
    report = {}
    for key, spec in zip(c.SCRIPTS, rp.REPERTOIRES, strict=True):
        p = audit.bind(rp, rows, key, spec, lock["bindings"][key])
        data = {}
        for language, base in c.LANG.items():
            valid = c.SCRIPTS.index(key) >= c.SCRIPTS.index(base)
            digest = hashlib.sha256()
            admitted = refused = 0
            chars = set()
            for raw in probes[language]:
                if valid:
                    ids = p.encode(raw)
                    c.require(ids == p.encode_reference(raw), "ranked mismatch")
                    chars.update(raw.decode("utf8"))
                    digest.update(c.obj(ids) + b"\n")
                    admitted += 1
                else:
                    for fn in (p.encode, p.encode_reference):
                        try:
                            fn(raw)
                        except ValueError:
                            continue
                        raise ValueError("early admission")
                    refused += 1
            # The reader consumes bytes and per-scalar record fields. Its
            # overlap and position cues depend only on those original bytes.
            projection = {
                ch: [
                    p.rows[ord(ch)][name]
                    for name in ("script", "general_category", "ccc")
                ]
                for ch in sorted(chars)
            }
            data[language] = {
                "admit": admitted,
                "refuse": refused,
                "token_ids": digest.hexdigest(),
                "record_fields": c.sha(c.obj(projection)) if valid else None,
            }
        report[key] = data
    for lang, base in c.LANG.items():
        target = report[base][lang]["record_fields"]
        c.require(
            all(report[k][lang]["record_fields"] in (None, target) for k in c.SCRIPTS),
            "field drift",
        )
    c.save(args.output, report)
    print("24 profile transfers checked with no weight updates or rescoring")


if __name__ == "__main__":
    main()
