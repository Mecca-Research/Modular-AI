"""Reprice the individual matrix envelopes and compare the two full execution paths."""

from collections import Counter
import csv
from fractions import Fraction
import io
import math
from pathlib import Path
from statistics import median
import sys
from check import HERE, read, need

sys.path.insert(0, str(Path.cwd()))
from bcir.kbcir.precision_contracts import higham_dot_gamma

ROOT = HERE / "graph"


def emit(name, rows):
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(
        {k: round(v, 10) if isinstance(v, float) else v for k, v in r.items()} for r in rows
    )
    file = HERE / (name + ".csv")
    if "--write" in sys.argv:
        file.write_bytes(out.getvalue().encode())
    need(file.read_text(encoding="utf-8") == out.getvalue(), name + " drift")


def contracts(plans):
    data = read(ROOT / "contracts.json")
    menus = read(ROOT / "images.json")
    rows = data["rows"]
    points = []
    combos = [
        (p, a) for p in ("nc0", "nc2048", "nc512", "nc192", "nc64", "bf16") for a in ("bcir", "f32")
    ]
    combos.extend([("nc0", "f16"), ("nc0", "bf16")])
    keys = {k for k, v in menus.items() if len(v) > 1}
    need(len(keys) == 31 and len(rows) == len(combos) * len(keys), "matrix coverage")
    for plan, arm in combos:
        cells = [r for r in rows if (r["plan"], r["arm"]) == (plan, arm)]
        need({r["weight"] for r in cells} == keys, "matrix identities")
        for c in cells:
            factor = Fraction(c["input_scale"])
            delta = Fraction(c["delta"])
            peak = Fraction(c["peak"])
            menu = menus[c["weight"]][c["storage"]]
            need(
                c["storage"] == plans[plan]["choices"][c["weight"]]
                and delta == Fraction(menu["delta"])
                and peak <= Fraction(menu["peak"]),
                "image lookup",
            )
            eps = factor * (peak + delta) * higham_dot_gamma(512, Fraction(1, 2**53))
            full = (
                factor
                * (
                    delta
                    + peak * higham_dot_gamma(256 if arm == "bcir" else 512, Fraction(1, 2**24))
                )
                + eps
            )
            need(
                full == Fraction(c["fp32_limit"])
                and factor * delta == Fraction(c["storage_bound"]),
                "FP contract",
            )
            need(
                c["storage_max"] <= float(factor * delta + 2 * eps)
                and c["inside_fp32"] == (c["total_max"] <= float(full)),
                "compatibility",
            )
            need(len(c["ns"]) == 13 and min(c["ns"]) > 0, "timed call")
            if arm == "bcir":
                need(c["inside_fp32"], "native rounding envelope exceeded")
        points.append(
            dict(
                plan=plan,
                engine=arm,
                matrices=len(cells),
                within_fp32=sum(c["inside_fp32"] for c in cells),
                outputs=sum(c["outputs"] for c in cells),
                new_zeros=sum(c["zeros"] for c in cells),
                storage_max=max(c["storage_max"] for c in cells),
                execution_max=max(c["execution_max"] for c in cells),
                total_max=max(c["total_max"] for c in cells),
                sum_median_ms=sum(median(c["ns"]) for c in cells) / 1e6,
                sum_setup_ms=sum(c["setup_ns"] for c in cells) / 1e6,
            )
        )
    emit("contracts", points)


def comparison(plans):
    points = []
    for b in (1, 8):
        for engine in ("native", "openvino"):
            pairs = [
                (k, k if engine == "native" else "expanded" if k == "nc0" else "ov-" + k)
                for k in ("nc0", "nc2048", "nc512", "nc192", "nc64")
            ]
            if engine == "openvino":
                pairs.extend(
                    ("nc0", k)
                    for k in (
                        "expanded-bf16",
                        "ov-expanded-fp16",
                        "sdpa",
                        "sdpa-bf16",
                        "ov-sdpa-fp16",
                    )
                )
            for key, arm in pairs:
                run = read(ROOT / f"{arm}-{b}.json")
                need(
                    run["arm"] == arm
                    and run["batch"] == b
                    and len(run["rows"]) == 48
                    and sorted((v["rep"], v["index"]) for v in run["samples"])
                    == [(r, i) for r in range(3) for i in range(0, 48, b)],
                    "crossover coverage",
                )
                if arm.startswith("ov-nc"):
                    need(run["payload_sha256"] == plans[key]["sha256"], "matched reconstruction")
                nodes = run.get("profile", {}).get("graph", [])
                actual = Counter(
                    v.get("runtimePrecision", "unknown")
                    for v in nodes
                    if v.get("layerType") == "FullyConnected"
                )
                for index, label in ((0, "profiles"), (24, "text")):
                    rows = [r for r in run["rows"] if index <= r["index"] < index + 24]
                    lat = [v["ns"] for v in run["samples"] if index <= v["index"] < index + 24]
                    n = sum(v["tokens"] for v in rows)
                    need(n == (3038 if index == 0 else 6144) and min(lat) > 0, "token coverage")
                    points.append(
                        dict(
                            engine=engine,
                            arm=arm,
                            storage=key,
                            bytes=plans[key]["nbytes"],
                            batch=b,
                            panel=label,
                            fc_precision=" ".join(f"{k}={v}" for k, v in sorted(actual.items())),
                            median_ms=median(lat) / 1e6,
                            tokens=n,
                            correct=sum(v["correct"] for v in rows),
                            changed=sum(v["tokens"] - v["agreed"] for v in rows),
                            delta_ce=sum(v["nll"] - v["ref_nll"] for v in rows) / n,
                            max_abs=max(v["max_error"] for v in rows),
                            rmse=math.sqrt(sum(v["square"] for v in rows) / (4096 * n)),
                        )
                    )
    emit("crossover", points)


if __name__ == "__main__":
    plans = read(ROOT / "plans.json")
    contracts(plans)
    comparison(plans)
    print("Verified 434 projection checks and matched precision crossover")
