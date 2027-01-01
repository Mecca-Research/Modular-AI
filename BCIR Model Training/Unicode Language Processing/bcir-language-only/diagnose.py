"""Post-evaluation controls. Train-split predictions and archived decisions only."""

import argparse
import collections
import gzip
import json
from pathlib import Path
from statistics import fmean

import course as c


def training(catalog, folder):
    import fit
    from measure import checkpoint, predict

    fit.configure()
    _, rows = c.catalog(catalog)
    meta = c.read(folder / "fits.json")
    items = c.read_split("train")
    data = fit.Data(items, rows)
    results = []
    for seed in c.SEEDS:
        entry = meta["fits"][f"D-{seed}"]
        for stage in range(1, 5):
            model, _ = checkpoint(folder, entry, stage * c.STEPS)
            for skill in c.SKILLS[:stage]:
                indices = [i for i, r in enumerate(items) if r["skill"] == skill]
                values, _, _ = predict(model, data, indices, probe=False)
                counts = collections.Counter(x[1] for x in values)
                results.append(
                    {
                        "seed": seed,
                        "stage": stage,
                        "skill": skill,
                        "items": len(values),
                        "correct": sum(x[1] == items[x[0]]["y"] for x in values),
                        "counts": [counts[y] for y in range(3)],
                    }
                )
    return results


def evidence(trace):
    log = json.loads(gzip.decompress(trace.read_bytes()))
    result = []
    for seed in c.SEEDS:

        def decisions(tag, seed=seed):
            return {v[0]: v[1:3] for v in log["conditions"][f"{tag}-{seed}"]["values"]}

        full = decisions("D")
        live = decisions("F-live")
        oracle = decisions("F-oracle")
        empty = decisions("F-empty")
        wrong = decisions("F-wrong")
        c.require(
            set(live) == set(oracle) == set(empty) == set(wrong), "unmatched evidence"
        )
        indices = sorted(live)
        for name, condition in (
            ("D", full),
            ("F-empty", empty),
            ("F-oracle", oracle),
            ("F-live", live),
            ("F-wrong", wrong),
        ):
            counts = collections.Counter(condition[i][0] for i in indices)
            result.append(
                {
                    "seed": seed,
                    "condition": name,
                    "counts": [counts[k] for k in range(3)],
                    "different_from_live": sum(
                        live[i][0] != condition[i][0] for i in indices
                    ),
                    "confidence_shift_vs_live": fmean(
                        abs(live[i][1] - condition[i][1]) for i in indices
                    ),
                }
            )
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("catalog", type=Path)
    p.add_argument("fits", type=Path)
    p.add_argument("trace", type=Path)
    p.add_argument("out", type=Path)
    args = p.parse_args()
    c.save(
        args.out,
        {
            "training": training(args.catalog, args.fits),
            "readout": evidence(args.trace),
        },
    )
