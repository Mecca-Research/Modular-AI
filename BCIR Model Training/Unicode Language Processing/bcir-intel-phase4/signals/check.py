"""Check the late-branch controls and regenerate window-clustered paired estimates."""

import csv
import io
import json
import math
from pathlib import Path
import random
from statistics import median
import sys

HERE = Path(__file__).resolve().parent
SEEDS = (101, 202, 303)
ARMS = ("plain", "rare", "full", "fp32")


def read(p):
    return json.loads(p.read_bytes())


def need(ok, message):
    if not ok:
        raise ValueError(message)


def audit():
    data = [read(HERE / f"{s}.json") for s in SEEDS]
    for s, z in zip(SEEDS, data, strict=True):
        need(
            z["seed"] == s
            and z["windows"] == read(HERE.parent / f"training/phase3-{s}.json")["windows"],
            "trajectory",
        )
        need(set(z["runs"]) == set(z["order"]) == set(ARMS) and sum(z["frequency"]) == 4096, "arms")
        prefix = z["prefix"]
        ref = prefix["eval"]["90"]
        expected = [[n for n, c, loss in sample] for sample in ref]
        need(len(ref) == 192 and all(len(s) == 4 and sum(s) == 256 for s in expected), "panel")
        first = set()
        for arm, row in [("prefix", prefix), *z["runs"].items()]:
            need(row["masks"] == [[[0], [2]], [[0], [2]]], "branch affinity")
            n = 90 if arm == "prefix" else 30
            for key in ("ns", "convert_ns", "loss", "norm"):
                need(
                    len(row[key]) == n and min(row[key]) > 0 and all(map(math.isfinite, row[key])),
                    "samples",
                )
            if arm != "prefix":
                first.add(row["loss"][0])
            need(set(row["eval"]) == ({"90"} if n == 90 else {"105", "120"}), "endpoints")
            for values in row["eval"].values():
                need([[n for n, c, v in sample] for sample in values] == expected, "target counts")
                need(
                    all(
                        0 <= c <= n and math.isfinite(v) and v >= 0
                        for sample in values
                        for n, c, v in sample
                    ),
                    "scores",
                )
            need(
                row["carry"]
                == {"full": 25801728, "rare": 2 * z["frequency"][1] * 256 * 4}.get(arm, 0),
                "capacity",
            )
        need(len(first) == 1, "unmatched branch loss")
    need(
        data[0]["runs"]["plain"]["sha256"] == read(HERE.parent / "rounding/q8_8.json")["sha256"],
        "independent uninterrupted recovery control",
    )
    return data


def total(item, index):
    return item[index] if index < 4 else tuple(map(sum, zip(*item, strict=True)))


def sample(data, arm, index, step):
    result = []
    for z in data:
        row = z["prefix"] if step == 90 else z["runs"][arm]
        result.append([total(x, index) for x in row["eval"][str(step)]])
    return result


def confidence(runs, control):
    delta = [
        [(x[0], x[2] - y[2]) for x, y in zip(r, c, strict=True)]
        for r, c in zip(runs, control, strict=True)
    ]
    rng = random.Random(4787)
    out = []
    for _ in range(2000):
        ids = rng.choices(range(64), k=64) + rng.choices(range(64, 192), k=128)
        count = 0
        loss = 0.0
        for d in rng.choices(delta, k=3):
            for i in ids:
                n, v = d[i]
                count += n
                loss += v
        if count:
            out.append(loss / count)
    need(len(out) >= 1950, "insufficient clusters")
    out.sort()
    return out[int(len(out) * 0.025)], out[int(len(out) * 0.975)]


def emit(name, rows, write):
    f = io.StringIO()
    w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
    w.writeheader()
    w.writerows(
        {k: round(v, 9) if isinstance(v, float) else v for k, v in row.items()} for row in rows
    )
    path = HERE / name
    if write:
        path.write_bytes(f.getvalue().encode())
    need(path.read_text(encoding="utf-8") == f.getvalue(), "statistics mismatch")


def results(data, write):
    rows = []
    decisions = []
    for arm in ARMS:
        rare = None
        for step in (90, 105, 120):
            for i, band in enumerate(("absent", "1-8", "9-128", "129+", "all")):
                obs = sample(data, arm, i, step)
                base = sample(data, "plain", i, step)
                n, correct, loss = map(sum, zip(*(t for run in obs for t in run), strict=True))
                _, _, plain = map(sum, zip(*(t for run in base for t in run), strict=True))
                delta = (loss - plain) / n
                wins = sum(
                    sum(t[2] for t in r) < sum(t[2] for t in c)
                    for r, c in zip(obs, base, strict=True)
                )
                low = high = ""
                if step == 120 and i in (1, 4):
                    low, high = confidence(obs, base) if arm != "plain" else (0.0, 0.0)
                    if i == 1:
                        rare = delta <= -0.01 and wins == 3 and high < 0
                    else:
                        qualifies = rare and delta <= 0.002
                rows.append(
                    dict(
                        arm=arm,
                        step=step,
                        band=band,
                        exposures=n,
                        accuracy=correct / n,
                        nats=loss / n,
                        delta_nats=delta,
                        seed_wins=wins,
                        low=low,
                        high=high,
                    )
                )
        raw = [z["runs"][arm] for z in data]
        size = [r["carry"] for r in raw]
        decisions.append(
            dict(
                arm=arm,
                qualifies=int(qualifies),
                carry_min=min(size),
                carry_max=max(size),
                max_index=max(r["index"] for r in raw),
                max_residual_traffic=2 * max(size),
                convert_us=median(t for r in raw for t in r["convert_ns"]) / 1e3,
                step_ms=median(t for r in raw for t in r["ns"]) / 1e6,
                tokens_per_second=90 * 2048e9 / sum(sum(r["ns"]) for r in raw),
            )
        )
    emit("scores.csv", rows, write)
    emit("decisions.csv", decisions, write)


if __name__ == "__main__":
    results(audit(), "--write" in sys.argv)
    print("Verified late 30-step recovery branches and paired uncertainty")
