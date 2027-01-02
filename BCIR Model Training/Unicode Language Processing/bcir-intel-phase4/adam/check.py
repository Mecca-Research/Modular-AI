"""Portable replay commitments for batched adaptive updates."""

import json
from pathlib import Path
from statistics import median

OUT = Path(__file__).resolve().parent
ARMS = ["tensor4", "batch4", "batch8"]


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def run():
    data = json.loads((OUT / "matched.json").read_text())
    ref = json.loads((OUT.parent / "training/gcc-101.json").read_text())
    rows = data["rows"]
    check(
        len(rows) == 120 and all(data[k] == ref[k] for k in ["sha256", "windows"]), "run identity"
    )
    for i, row in enumerate(rows):
        check(row["loss"] == ref["loss"][i] and row["norm"] == ref["gradient"][i], "trajectory")
        check(
            row["matched"] == 2 and set(row["ns"]) == set(ARMS) and min(row["ns"].values()) > 0,
            "state or timing",
        )
        check(sorted(row["order"]) == sorted(ARMS), "missing arm")
    for i in range(0, 120, 3):
        for j in range(3):
            check(
                sorted(r["order"][j] for r in rows[i : i + 3]) == sorted(ARMS), "position imbalance"
            )
    for a in ARMS:
        sample = [r["ns"][a] for r in rows]
        if a == ARMS[0]:
            print(a, round(median(sample) / 1e6, 4), "ms, reference")
            continue
        ratio = [
            sum(r["ns"][ARMS[0]] for r in rows[i : i + 3]) / sum(sample[i : i + 3])
            for i in range(0, 120, 3)
        ]
        print(
            a,
            round(median(sample) / 1e6, 4),
            "ms, ratio",
            round(median(ratio), 4),
            "wins",
            sum(r > 1 for r in ratio),
            "/40",
        )


if __name__ == "__main__":
    run()
