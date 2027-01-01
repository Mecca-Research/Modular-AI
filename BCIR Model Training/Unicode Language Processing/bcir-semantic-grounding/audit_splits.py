"""Reproduce split and Unicode checks without fitting or scoring a reader."""

import argparse
from pathlib import Path

import study as s
from bridge import c, parse, reverse

# isort: split
import audit


def main():
    p = argparse.ArgumentParser()
    p.add_argument("catalog", type=Path)
    p.add_argument("sealed", type=Path)
    p.add_argument("out", type=Path)
    args = p.parse_args()
    s.verify()
    rp, records = c.catalog(args.catalog)
    parts = {}
    names = set()
    ids = set()
    for split in ("train", "dev", "test"):
        folder = args.sealed if split == "test" else None
        rows = s.new_split(split, folder / "binding" if folder else None)
        letters = set()
        for r in rows:
            words = [r["subject"], r["place"]]
            for who, text in r["docs"]:
                fact = parse(text)
                c.require(fact and fact[0] == who, "row slot drift")
                words.extend([who, fact[2]])
            for word in words:
                letters.add(word)
                c.require(
                    len(word) == 7
                    and all(records[ord(ch)]["script"] == r["profile"] for ch in word)
                    and int(c.sha(word[:2].encode()), 16) % 3
                    == ("train", "dev", "test").index(split),
                    "script or partition drift",
                )
        c.require(
            not names.intersection(letters) and len(letters) == len(rows) * 5 // 6,
            "name overlap",
        )
        names.update(letters)
        old = c.read_split(split, folder / "language" if folder else None)
        families = {r["family"] for r in rows + old}
        c.require(not ids.intersection(families), "source reuse")
        ids.update(families)
        parts[split] = old + rows
        if split == "train":
            parts[split] += [reverse(r) for r in old if r["skill"] == "grammar"]
    report = {
        "unique_families": len(ids),
        "identifiers": len(names),
        "overlap": audit.distinct(parts, rp.nfc_lf),
    }
    report["scalar"] = audit.check_panels(parts, rp, records, c.verify_lock())
    c.save(args.out, report)
    print(report["overlap"], report["unique_families"])


if __name__ == "__main__":
    main()
