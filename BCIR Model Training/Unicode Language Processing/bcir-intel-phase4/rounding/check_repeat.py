"""Separate-process paired repeats and portable receipt verification."""

import argparse
import filecmp
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from check import HERE, need, read

ARMS = ("fp32", "q8_8")
RECEIPT = HERE / "repeat.json"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def identity(path):
    return {"sha256": digest(path), "bytes": path.stat().st_size}


def compare(original, repeated):
    first, second = identity(original), identity(repeated)
    need(
        first == second and filecmp.cmp(original, repeated, shallow=False),
        "repeat mismatch " + original.name,
    )
    return {"first": first, "second": second}


def verify(receipt):
    need(receipt["source"] == {p: digest(HERE / p) for p in ("run.py", "audit.c")}, "source drift")
    need(receipt["order"] == list(ARMS), "repeat schedule")
    for arm in ARMS:
        result = read(HERE / (arm + ".json"))
        need(
            result["seed"] == 101 and result["masks"] == [[0], [2]] and len(result["steps"]) == 120,
            "replay settings",
        )
        checkpoint = {k: result[k] for k in ("bytes", "sha256")}
        entry = receipt["arms"][arm]
        for part, expected in (
            ("record", identity(HERE / (arm + ".json"))),
            ("checkpoint", checkpoint),
        ):
            need(entry[part]["first"] == entry[part]["second"] == expected, "paired " + part)
    edge = receipt["edge_control"]
    need(edge["first"] == edge["second"] == identity(HERE / "edges.json"), "edge replay")


def rerun(l1, build, work):
    # A fresh interpreter and scratch directory. Preserve both files until
    # a real byte comparison has run. Never write through a primary path.
    tmp = Path(tempfile.mkdtemp(prefix="repeat-", dir=work))
    print("Separate working directory", tmp, flush=True)
    subprocess.run(
        [sys.executable, "-B", HERE / "run.py", l1, build, tmp, "--out", tmp, "--arms", *ARMS],
        check=True,
    )
    record = {
        "source": {p: digest(HERE / p) for p in ("run.py", "audit.c")},
        "order": list(ARMS),
        "edge_control": compare(HERE / "edges.json", tmp / "edges.json"),
        "arms": {},
    }
    for arm in ARMS:
        row = arm + ".json"
        state = arm + ".amixckpt"
        record["arms"][arm] = {
            "record": compare(HERE / row, tmp / row),
            "checkpoint": compare(work / state, tmp / state),
        }
    verify(record)
    if RECEIPT.exists():
        need(read(RECEIPT) == record, "previous receipt changed")
    else:
        with RECEIPT.open("x", encoding="ascii", newline="\n") as stream:
            json.dump(record, stream, indent=2, sort_keys=True)
            stream.write("\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--run", type=Path, nargs=3, metavar=("L1", "BUILD", "WORK"))
    args = p.parse_args()
    if args.run:
        rerun(*args.run)
    verify(read(RECEIPT))
    print("Exact second-run gradient traces, optimizer checks and checkpoint receipts verified")
