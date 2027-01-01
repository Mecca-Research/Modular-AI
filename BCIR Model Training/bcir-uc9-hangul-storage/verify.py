#!/usr/bin/env python3
"""Replay the Hangul storage archive with a trusted checkout of BCIR. No network access."""

import argparse
import hashlib
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def check(ok, what):
    if not ok:
        raise ValueError(f"storage archive mismatch in {what}")


def verify(root):
    for directory in (root, root / "training/tools", root / "training/tools/unicode"):
        sys.path.insert(0, str(directory.resolve()))
    import wire
    from bcir.hosted.training import unicode_profiles as pins

    der = wire.der
    spec = pins.HANGUL_STORAGE
    doc = json.loads((HERE / "catalogs.json").read_bytes())
    check(doc["storage"] == spec._asdict(), "storage profile")
    check(
        (HERE / "LICENSE-UNICODE.txt").read_bytes()
        == (wire.fetch.ROOTS["characters"] / "LICENSE").read_bytes(),
        "license",
    )
    path = HERE / wire.FILE
    values = der.load_records(path, records_sha256=spec.records, sharded=True)
    raw = path.read_bytes()
    check(len(values) == spec.count and len(raw) == doc["size"], "extent")
    check(der.encode_shards(iter(values)) == raw, "canonical bytes")
    envelope = der.MODULE.decode(der.SHARDS, raw)
    manifest = der.MODULE.decode(der.MANIFEST, envelope["manifest"])
    check(len(envelope["manifest"]) == doc["manifest_bytes"], "manifest length")
    tables = [s | {"digest": s["digest"].hex()} for s in manifest["shards"]]
    check(tables == doc["tables"], "directory")
    rows = {}
    for v in values:
        row = wire.row_of(v)
        rows[v["codePoint"]] = (
            (row["record_id"] + "\n").encode("ascii"),
            (wire.canonical_json(row) + "\n").encode("utf-8"),
        )

    def projection(records):
        ids = hashlib.sha256()
        features = hashlib.sha256()
        for record in records:
            key, encoded = rows[record["codePoint"]]
            ids.update(key)
            features.update(encoded)
        return ids.hexdigest(), features.hexdigest()

    check(projection(values) == (doc["ids"], spec.rows), "storage IDs and row data")
    # The archived controls end at Tibetan even when the checkout also
    # exposes the five-table Hangul generation as a language profile.
    controls = pins.REPERTOIRES[: pins.REPERTOIRES.index(pins.TIBETAN) + 1]
    check(len(doc["legacy"]) == len(controls) == 23, "control inventory")
    historical_rows = 0
    for old, expected in zip(controls, doc["legacy"], strict=True):
        blocks = wire.records.REPERTOIRES[old.profile]
        subset = [v for v in values if wire.BLOCKS[v["block"]] in blocks]
        image = der.encode_catalog(subset)
        ids, projection_digest = projection(subset)
        check(
            len(subset) == old.count
            and projection_digest == old.rows
            and sha(image) == old.records,
            old.profile,
        )
        receipt = old._asdict() | {
            "ids": ids,
            "size": len(image),
            "root": der.ROOT if old.count <= der.MAX_RECORDS else der.PAGES,
        }
        check(receipt == expected, old.profile + " receipt")
        historical_rows += old.count
    print(f"PASS  {len(values):,} rows in {len(tables)} shards, {len(raw):,} DER bytes")
    print(f"PASS  {len(doc['legacy'])} legacy images, {historical_rows:,} historical rows")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bcir", type=Path, required=True, help="trusted BCIR source tree")
    verify(parser.parse_args().bcir)
