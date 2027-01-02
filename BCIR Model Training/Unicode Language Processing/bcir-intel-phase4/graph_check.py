"""Verify NC-3 extraction and report execution graph measurements without the SDK."""

from collections import Counter
import csv
from fractions import Fraction
import io
import math
from pathlib import Path
from statistics import median
import sys
from check import HERE, need, read

sys.path.insert(0, str(Path.cwd()))
from database.tools.intel_driver.phase4.precision import Image, projection_plan

ROOT = HERE / "graph"
INDEX = list(range(24)) + [i + j for i in (24, 152, 216) for j in range(8)]


def storage():
    menus = read(ROOT / "images.json")
    plans = read(ROOT / "plans.json")
    need(
        len(menus) == 57
        and set(plans) == {"nc0", "nc2048", "nc512", "nc192", "nc64", "fp16", "bf16", "s8"},
        "storage sweep",
    )

    def branch(k):
        if not k:
            return ()
        result = []
        for fmt in ("fp32", "fp16", "bf16", "s8"):
            if fmt in menus[k]:
                i = menus[k][fmt]
                result.append(
                    Image(
                        fmt, i["nbytes"], Fraction(i["peak"]), Fraction(i["delta"]), i["evidence"]
                    )
                )
        return result

    for key, row in plans.items():
        selected = row["choices"]
        need(
            selected.keys() == menus.keys() and Counter(selected.values()) == row["counts"],
            "storage coverage",
        )
        offset = 0
        for pos, n, name in sorted((*v, k) for k, v in row["offsets"].items()):
            need(pos == offset and n == menus[name][selected[name]]["nbytes"], "image extent")
            offset += n
        need(offset == row["nbytes"], "storage cost")
        if key.startswith("nc"):
            den = int(key[2:])
            need(len(row["bounds"]) == 19, "graph boundary count")
            for b in row["bounds"]:
                left, right = b["left"], b["right"]
                plan, tol = projection_plan(
                    b["kind"],
                    branch(left),
                    branch(right),
                    width=256,
                    gamma=Fraction(b["gamma"]),
                    relative=Fraction(1, den) if den else 0,
                )
                need(
                    str(tol.amount) == b["tolerance"]
                    and plan.total_cost == b["payload"]
                    and str(plan.output_bounds[b["kind"] if right else "left"].amount) == b["bound"]
                    and plan.selected["left"].name == selected[left]
                    and (not right or plan.selected["right"].name == selected[right]),
                    "NC-3 extraction",
                )
    return plans


def main():
    plans = storage()
    ref = read(ROOT / "reference.json")
    need(
        ref["indices"] == INDEX
        and ref["weights"] == read(HERE / "inference/reference.json")["weights"],
        "FP64 reference",
    )
    meta = read(HERE / "inference/reference.json")
    table = []
    for b in (1, 8):
        for arm in (*plans, "expanded", "expanded-bf16", "sdpa", "sdpa-bf16"):
            data = read(ROOT / f"{arm}-{b}.json")
            need(data["batch"] == b and data["arm"] == arm, "graph run identity")
            need(
                sorted((z["index"], z["rep"]) for z in data["samples"])
                == [(i, r) for i in range(0, 48, b) for r in range(3)],
                "graph coverage",
            )
            raw = sorted(data["rows"], key=lambda v: v["index"])
            need(len(raw) == 48, "FP64 comparison")
            for i, v in enumerate(raw):
                need(
                    v["index"] == i
                    and v["key"] == meta["keys"][INDEX[i]]
                    and v["tokens"] == meta["tokens"][INDEX[i]]
                    and 0 <= v["certified_sample_margins"] <= v["agreed"] <= v["tokens"]
                    and math.isfinite(v["nll"])
                    and math.isfinite(v["max_error"]),
                    "score",
                )
            if arm in plans:
                graph_info = dict(
                    payload=plans[arm]["nbytes"],
                    restore_ms=median(data["restore"]) / 1e6,
                    source="",
                    runtime="",
                    executed="",
                    bf16_nodes="",
                    reorders="",
                )
            else:
                profile = data["profile"]
                nodes = profile["graph"]
                need(
                    profile["calls"] == 1
                    and not data["version"]["profile"]
                    and data["profile_version"]["profile"]
                    and len(nodes) > 0,
                    "isolated graph profiling",
                )
                graph_info = dict(
                    payload="",
                    restore_ms="",
                    source=profile["source_nodes"],
                    runtime=len(nodes),
                    executed=profile["counts"]["EXECUTED"],
                    bf16_nodes=sum("bf16" in v.get("runtimePrecision", "").lower() for v in nodes),
                    reorders=sum(v.get("layerType", "").lower() == "reorder" for v in nodes),
                )
            for lo, label in ((0, "profiles"), (24, "text")):
                rows = raw[lo : lo + 24]
                times = [s["ns"] / 1e6 for s in data["samples"] if lo <= s["index"] < lo + 24]
                n = sum(v["tokens"] for v in rows)
                table.append(
                    dict(
                        arm=arm,
                        batch=b,
                        panel=label,
                        **graph_info,
                        p50_ms=median(times),
                        tokens=n,
                        correct=sum(v["correct"] for v in rows),
                        changed=sum(v["tokens"] - v["agreed"] for v in rows),
                        stable_margin=sum(v["certified_sample_margins"] for v in rows),
                        nll=sum(v["nll"] for v in rows) / n,
                        delta_ce=sum(v["nll"] - v["ref_nll"] for v in rows) / n,
                        max_abs=max(v["max_error"] for v in rows),
                        rmse=math.sqrt(sum(v["square"] for v in rows) / (4096 * n)),
                    )
                )
    f = io.StringIO()
    writer = csv.DictWriter(f, fieldnames=list(table[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(
        {k: round(v, 10) if isinstance(v, float) else v for k, v in r.items()} for r in table
    )
    out = HERE / "graph.csv"
    if "--write" in sys.argv:
        out.write_bytes(f.getvalue().encode())
    need(out.read_text(encoding="utf-8") == f.getvalue(), "graph tables")
    print("Verified 95 BCIR boundary plans, 24 full graph runs and numerical comparisons")


if __name__ == "__main__":
    main()
