"""Portable replay checks for the two independent gradient recovery arms."""

import json
import math
import random
import re
import sys
from statistics import median

from check import HERE, audit, need, read, step, summary

PAIRS = (("fp16", "scaled_fp16"), ("q8_8", "q8_8_ef"))


def timings(observation, control):
    need(
        observation["source"] == control["steps"][0]["raw_sha256"]
        and observation["parameters"] == control["parameters"],
        "conversion panel",
    )
    need(observation["edge_rejections"] is True and observation["cpu"] == 0, "timing setup")
    samples = observation["samples"]
    need(len(samples) == 4 * 23, "timing coverage")
    groups = {}
    for index, (rep, name, ns) in enumerate(samples):
        need(rep == index // 4 - 2 and ns > 0, "pairing")
        groups.setdefault(rep, {})[name] = ns
    names = {name for pair in PAIRS for name in pair}
    need(all(set(row) == names for row in groups.values()), "arm coverage")
    clean = [groups[i] for i in range(21)]
    results = {}
    for primary, candidate in PAIRS:
        ratios = [r[candidate] / r[primary] for r in clean]
        rng = random.Random(607)
        draws = sorted(median(rng.choices(ratios, k=21)) for _ in range(2000))
        results[candidate] = {
            "base": primary,
            "base_ns": median([r[primary] for r in clean]),
            "candidate_ns": median([r[candidate] for r in clean]),
            "paired_ratio": round(median(ratios), 6),
            "interval": [round(draws[i], 6) for i in (49, 1949)],
        }
    return results


def recovery(rows):
    baseline = rows["fp32"]
    n = baseline["parameters"]
    result = {"fp32": baseline}
    for fmt, arm in PAIRS:
        plain = rows[fmt]
        data = read(HERE / (arm + ".json"))
        need(data["arm"] == arm and len(data["steps"]) == 120, "rescue run")
        for key in (
            "seed",
            "initial",
            "windows",
            "masks",
            "mxcsr_control",
            "parameters",
            "route",
            "binary",
            "bytes",
        ):
            need(data[key] == baseline[key], "rescue mismatch " + key)
        need(re.fullmatch("[0-9a-f]{64}", data["sha256"]), "recovery state digest")
        need(data["persistent_bytes"] == (4 * n if fmt == "q8_8" else 0), "residual storage")
        for field in ("raw_sha256", "loss", "zero_before", "before", "peak"):
            need(data["steps"][0][field] == plain["steps"][0][field], "initial gradient")
        if fmt == "q8_8":
            need(
                data["steps"][0]["weights_sha256"] == plain["steps"][0]["weights_sha256"],
                "nonzero initial residual",
            )
        for row in data["steps"]:
            step(row, n, fmt)
            need(re.fullmatch("[0-9a-f]{64}", row["projected_sha256"]), "converted commitment")
            need(row["beyond_range"] == row["created"] == 0, "saturation or zero-input motion")
            need(
                0 <= row["recovered"] <= row["plain_zeroed"] <= n - row["zero_before"],
                "threshold recovery",
            )
            need(
                0 <= row["deferred"] <= row["zeroed"]
                and row["zeroed"] == row["plain_zeroed"] - row["recovered"] + row["deferred"],
                "drop balance",
            )
            for key in (
                "cumulative_error",
                "plain_cumulative_error",
                "residual_norm",
                "max_residual",
                "max_imbalance",
            ):
                need(math.isfinite(row[key]) and row[key] >= 0, "conversion error")
            if fmt == "fp16":
                need(row["peak"] * 1024 <= 65504 and row["deferred"] == 0, "unsafe scale")
                need(
                    row["max_residual"] == row["max_imbalance"] == row["residual_norm"] == 0,
                    "unexpected feedback",
                )
            else:
                need(row["max_residual"] <= 1 / 512, "residual bound")
                need(
                    abs(row["cumulative_error"] - row["residual_norm"])
                    <= math.sqrt(n) * row["max_imbalance"] + 1e-9,
                    "residual conservation",
                )
        need(set(data["scripts"]) == set(plain["scripts"]), "profile names")
        for profile, score in data["scripts"].items():
            for key in ("tokens", "bytes"):
                need(score[key] == plain["scripts"][profile][key], "changed prompts")
            need(
                0 <= score["correct"] <= score["tokens"] and 0 <= score["nll"] < math.inf,
                "script score",
            )
        need(set(data["eval"]) == set(plain["eval"]), "evaluation coverage")
        for score in data["eval"].values():
            need(
                0 <= score["acc"] <= 1
                and 0 < score["ce"] < math.inf
                and 0 < score["bpb"] < math.inf,
                "quality",
            )
        result[fmt] = plain
        result[arm] = data
    return result


if __name__ == "__main__":
    data = recovery(audit())
    time = timings(read(HERE / "conversion.json"), data["fp32"])
    table = summary(data)
    if sys.argv[1:] == ["--write"]:
        (HERE / "recovery.csv").write_bytes(table.encode("ascii"))
        (HERE / "cost.json").write_text(
            json.dumps(time, indent=2, sort_keys=True) + "\n", encoding="ascii"
        )
    need(
        (HERE / "recovery.csv").read_text(encoding="ascii") == table
        and read(HERE / "cost.json") == time,
        "recovery summaries",
    )
    print("Gradient recovery, 24-profile evaluations and paired conversion costs verified")
