"""Blind split and scalar audit. Run separately from training."""

import argparse
import collections
import gzip
import hashlib
import json
import math
from pathlib import Path
from time import perf_counter_ns as clock

import course as c


def distinct(parts, normalize):
    # Any pair with Jaccard >= .8 must overlap the first n-ceil(.8n)+1
    # shingles, even if all remaining shingles match. Compare exact sets.
    documents = []
    frequency = collections.Counter()
    seen = set()
    for split, items in parts.items():
        for r in items:
            text = normalize(r["c"] + "\n" + r["q"])
            if split == "characters" and r.get("family"):
                # B reuses the unchanged training orthography rows.
                continue
            c.require(text not in seen, "duplicate normalized item")
            seen.add(text)
            shingles = {text[i : i + 5] for i in range(len(text) - 4)}
            c.require(shingles, "short input")
            documents.append((split, shingles))
            frequency.update(shingles)
    postings = collections.defaultdict(list)
    tested = 0
    for i, (split, s) in enumerate(documents):
        prefix = sorted(s, key=lambda k: (frequency[k], k))[
            : len(s) - math.ceil(0.8 * len(s)) + 1
        ]
        candidates = {j for k in prefix for j in postings[k]}
        for j in candidates:
            other, u = documents[j]
            if other == split or {split, other} == {"train", "characters"}:
                continue
            if min(len(s), len(u)) < 0.8 * max(len(s), len(u)):
                continue
            tested += 1
            c.require(5 * len(s & u) < 4 * len(s | u), "near duplicate across splits")
        for k in s:
            postings[k].append(i)
    return {"unique": len(seen), "cross_split_candidates": tested, "duplicates": 0}


def bind(rp, rows, key, spec, pin):
    blocks = {
        b.replace(" ", "-").lower()
        for b in rp.generation.records.REPERTOIRES[spec.profile]
    }
    subset = {cp: row for cp, row in rows.items() if row["block"] in blocks}
    merges, _, _ = rp.alphabet(subset)
    reader = rp.UnicodeRecordInterface(rp.BytePairTokenizer(tuple(merges)), subset)
    c.require(
        reader.digest == pin["tokenizer"]
        and reader.spec == spec
        and spec.generation == pin["generation"],
        key + " binding",
    )
    return reader


def check_panels(parts, rp, rows, lock):
    profiles = {}
    for key, spec in zip(c.SCRIPTS, rp.REPERTOIRES, strict=True):
        enc = bind(rp, rows, key, spec, lock["bindings"][key])
        ledger = {}
        for split, items in parts.items():
            digest = hashlib.sha256()
            count = volume = tokens = reference = portable = 0
            for r in items:
                if r["profile"] != key:
                    continue
                raw = (r["c"] + "\n" + r["q"]).encode()
                start = clock()
                ref = enc.encode_reference(raw)
                stop = clock()
                ids = enc.encode(raw)
                end = clock()
                c.require(ids == ref, key + " scalar mismatch")
                if r["skill"] == "orthography":
                    a, b = (rows[ord(rp.nfc_lf(r[k])[-1])] for k in ("c", "q"))
                    exact = all(
                        a[field] == b[field] for field in ("general_category", "script")
                    )
                    c.require(exact == r["y"], "invalid character target")
                digest.update(c.obj(ids) + b"\n")
                count += 1
                volume += len(raw)
                tokens += len(ids)
                reference += stop - start
                portable += end - stop
            ledger[split] = {
                "items": count,
                "bytes": volume,
                "ids": tokens,
                "digest": digest.hexdigest(),
                "reference_ns": reference,
                "portable_ns": portable,
            }
        profiles[key] = ledger
        print(key, ledger["test"]["items"], "held inputs match", flush=True)
    return profiles


def split(path):
    raw = gzip.decompress(path.read_bytes())
    rows = [json.loads(line) for line in raw.splitlines()]
    return rows, {
        "sha256": c.sha(raw),
        "items": len(rows),
        "input_bytes": sum(map(c.byte_count, rows)),
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("catalog", type=Path)
    p.add_argument("sealed", type=Path)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    lock = c.verify_lock()
    rp, rows = c.catalog(args.catalog)
    parts = {
        k: c.read_split(k, args.sealed if k == "test" else None)
        for k in ("train", "characters", "dev", "test")
    }
    evidence = distinct(parts, rp.nfc_lf)
    families = set()
    for k in ("train", "dev", "test"):
        counts = collections.Counter(map(c.data_key, parts[k]))
        c.require(set(counts) == set(c.PANELS), "missing panel")
        if k == "test":
            c.require(
                set(counts.values()) == {c.PLAN["examples_per_panel"]}, "panel size"
            )
        for item in parts[k]:
            c.require(item["family"] not in families, "source family reused")
            families.add(item["family"])
    profiles = check_panels(parts, rp, rows, lock)
    for k, items in parts.items():
        c.require(
            sum(p[k]["items"] for p in profiles.values()) == len(items),
            "missing profile",
        )
    c.save(
        args.output,
        {"overlap": evidence, "profiles": profiles, "families": len(families)},
    )


if __name__ == "__main__":
    main()
