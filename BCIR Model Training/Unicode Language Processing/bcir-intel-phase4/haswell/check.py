"""Verify paired #905 runtime replays separately from the frozen protocol."""

import json
import math
from pathlib import Path
from statistics import mean

OUT = Path(__file__).resolve().parent
ARMS = ("p4_original", "p3_905", "p4_905")


def read(p):
    return json.loads(p.read_bytes())


def need(ok, why):
    if not ok:
        raise ValueError(why)


def run():
    panel = read(OUT / "exponential.json")
    need(len(panel) == 12, "exponential panel")
    positions = {a: [] for a in ARMS}
    hist = {}
    fields = ("loss", "gradient", "sha256", "scripts", "eval", "bytes")
    for seed in (101, 202, 303):
        ref = read(OUT.parent / f"training/gcc-{seed}.json")
        records = [x for x in panel if x["seed"] == seed]
        need(
            len(records) == 4
            and {(x["runtime"], x["exp"]) for x in records}
            == {(r, e) for r in ("905", "old") for e in ("905", "old")},
            "factorial coverage",
        )
        need(len({x["initial"] for x in records}) == 1, "initial state")
        for key in ("source", "binary", "gradient", "weights", "loss", "norm"):
            need(len({r[key] for r in records}) == 4, "exponential separation " + key)
        for r in records:
            if r["runtime"] == r["exp"]:
                name = "p4_905" if r["runtime"] == "905" else "p4_original"
                trace = read(OUT / f"{name}-{seed}.json")
                need(
                    (r["loss"], r["norm"], r["binary"])
                    == (trace["loss"][0], trace["gradient"][0], trace["binary"]),
                    "exponential control",
                )
        group = {}
        for arm in ARMS:
            d = read(OUT / f"{arm}-{seed}.json")
            need(d["masks"] == [[0], [2]], "CPU placement")
            positions[arm].append(d["position"])
            need(
                d["arm"] == arm and d["seed"] == seed and d["windows"] == ref["windows"], "identity"
            )
            need(d["calls"] == ref["calls"] and d["compiler"] == ref["compiler"], "coverage")
            need(
                d["bytes"] == ref["bytes"] and hist.setdefault(arm, d["binary"]) == d["binary"],
                "build",
            )
            need(
                len(d["scripts"]) == 24 and d["scripts"].keys() == ref["scripts"].keys(), "profiles"
            )
            for k, v in d["scripts"].items():
                need(
                    v["tokens"] == ref["scripts"][k]["tokens"]
                    and 0 <= v["correct"] <= v["tokens"]
                    and math.isfinite(v["nll"]),
                    "script result",
                )
            for k in ("loss", "gradient", "ns"):
                need(
                    len(d[k]) == 120 and min(d[k]) > 0 and all(map(math.isfinite, d[k])), "updates"
                )
            group[arm] = d
        need(all(group["p4_original"][k] == ref[k] for k in fields), "historical reference")
        need(
            all(group["p3_905"][k] == group["p4_905"][k] for k in fields), "schedule drift on #905"
        )
    need(all(sorted(v) == [0, 1, 2] for v in positions.values()), "order balance")
    need(len(set(hist.values())) == 3, "binary identity")
    for arm in ARMS:
        allrows = [read(OUT / f"{arm}-{seed}.json") for seed in (101, 202, 303)]
        print(
            arm,
            round(245760e9 / mean(sum(row["ns"]) for row in allrows), 1),
            "tok/s",
            round(mean(row["eval"]["dev"]["bpb"] for row in allrows), 6),
            "dev bpb",
        )


if __name__ == "__main__":
    run()
