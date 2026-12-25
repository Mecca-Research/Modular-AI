"""Separate target spelling from input intervention using saved final predictions."""

import csv
import math
from pathlib import Path

import numpy as np


def rows(folder):
    with np.load(folder / "data.npz", allow_pickle=False) as data:
        mask, lengths = data["nonascii"], data["lengths"]
    for seed in (101, 202, 303):
        for arm in ("plain", "unicode", "shuffle"):
            path = folder / f"{seed}-{arm}" / "final_predictions.npz"
            with np.load(path, allow_pickle=False) as p:
                for split, names in [("primary", ("research", "systems")), ("stress", ("stress",))]:
                    target, nll, rank = [
                        np.concatenate([p[name + "_" + key] for name in names])
                        for key in ("target", "nll", "rank")
                    ]
                    for label, selected in [("ascii", ~mask[target]), ("nonascii", mask[target])]:
                        n = int(selected.sum())
                        size = int(lengths[target[selected]].sum())
                        loss = float(nll[selected].sum())
                        yield dict(
                            seed=seed,
                            arm=arm,
                            split=split,
                            target_group=label,
                            targets=n,
                            bytes=size,
                            correct=int((rank[selected] == 1).sum()),
                            top5_correct=int((rank[selected] <= 5).sum()),
                            nll_sum=loss,
                            nats_per_target=loss / n,
                            bits_per_byte=loss / (size * math.log(2)),
                        )


if __name__ == "__main__":
    folder = Path(__file__).resolve().parent
    records = list(rows(folder))
    with (folder / "target_groups.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(records[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(records)
