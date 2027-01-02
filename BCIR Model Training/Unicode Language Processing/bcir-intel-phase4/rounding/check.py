"""Portable archive and example audit. No host compiler or numerical libraries."""

import csv
import io
import json
import math
import re
import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
P3 = HERE.parents[1] / "bcir-intel-phase3"
ARMS = ("fused", "fp32", "fp16", "bf16", "q8_8")
COUNTERS = (
    "zero_before",
    "bad_before",
    "bad_after",
    "changed",
    "zeroed",
    "beyond_range",
    "below_min",
    "subnormal_after",
    "moved",
    "intended",
    "lost_update",
    "moved_zero_g",
    "still_live_g",
    "m1_zero",
    "m2_zero",
)


def need(condition, label):
    if not condition:
        raise ValueError(label)


def read(path):
    return json.loads(path.read_bytes())


def shadow(x, fmt):
    """Check nearest-even conversion independently of the C bit implementation."""
    if fmt == "fp32":
        return x, False
    if fmt == "fp16":
        clipped = min(65504, max(-65504, x))
        return struct.unpack(">e", struct.pack(">e", clipped))[0], x != clipped
    if fmt == "bf16":
        largest = float.fromhex("0x1.fep127")
        clipped = min(largest, max(-largest, x))
        exp = math.frexp(clipped)[1]
        unit = 2.0 ** max(-133, exp - 8)
        return round(clipped / unit) * unit, x != clipped
    need(fmt == "q8_8", "unknown edge format")
    clipped = min(32767 / 256, max(-128, x))
    return round(clipped * 256) / 256.0, x != clipped


def edges(data):
    for fmt, n in (("fp32", 8), ("fp16", 18), ("bf16", 16), ("q8_8", 15)):
        row = data[fmt]
        need(len(row["pairs"]) == n and row["nonfinite"] == 3, "edge coverage")
        saturated = zeroed = 0
        for a, b in row["pairs"]:
            x, y = float.fromhex(a), float.fromhex(b)
            value, cap = shadow(x, fmt)
            need(y == value, "edge decision")
            saturated += cap
            zeroed += x != 0 and y == 0
        need(row["saturated"] == saturated and row["zeroed"] == zeroed, "edge counts")


def example(fields, n):
    index, g, old, proposal, adjacent = fields
    need(0 <= index < n and math.isfinite(g) and old != proposal, "example location")
    stored = struct.unpack(">f", struct.pack(">f", proposal))[0]
    need(stored == old and 2 * abs(proposal - old) <= abs(adjacent - old), "representable store")
    need((proposal > old) == (adjacent > old), "neighbor direction")

    # Consecutive magnitudes differ by one binary32 representation.
    def magnitude(v):
        return struct.unpack(">I", struct.pack(">f", abs(v)))[0]

    need(abs(magnitude(old) - magnitude(adjacent)) == 1, "neighbor spacing")


def step(s, n, arm):
    for key in COUNTERS:
        need(type(s[key]) is int and 0 <= s[key] <= n, "counter " + key)
    for key in ("before", "converted", "gradient", "error", "peak", "loss"):
        need(math.isfinite(s[key]) and s[key] >= 0, "finite " + key)
    for k in ("raw_sha256", "weights_sha256"):
        need(re.fullmatch("[0-9a-f]{64}", s[k]), "step commitment")
    need(s["bad_before"] == s["bad_after"] == 0, "nonfinite")
    need(s["zeroed"] <= s["below_min"] <= n - s["zero_before"], "small values")
    need(s["zeroed"] <= s["changed"] <= n - s["zero_before"], "changed values")
    zeros = s["zero_before"] + s["zeroed"]
    need(s["moved"] + s["lost_update"] == s["intended"], "lost writes")
    need(0 <= s["moved_zero_g"] <= min(s["moved"], zeros), "zero input")
    need(s["moved"] - s["moved_zero_g"] + s["still_live_g"] == n - zeros, "motion partition")
    need(("example" in s) == bool(s["lost_update"]), "lost-store witness")
    if "example" in s:
        example(s["example"], n)
    if arm in ("fp32", "fused"):
        need(s["changed"] == s["error"] == 0 and s["before"] == s["converted"], "FP32 drift")
    if arm == "fused":
        need(math.isclose(s["gradient"], s["converted"], rel_tol=1e-9), "cached norm")
    else:
        need(s["gradient"] == s["converted"], "recomputed clipping norm")
    if arm == "q8_8":
        square = (256 * s["converted"]) ** 2
        need(
            abs(square - round(square)) < 1e-5 and s["subnormal_after"] == 0, "fixed-point lattice"
        )
    need(abs(s["before"] - s["converted"]) <= s["error"] + 1e-9, "norm inequality")


def audit():
    baseline = read(HERE.parent / "training/phase3-101.json")
    historic = read(P3 / "native/phase3-101.json")
    library = read(P3 / "native/calibration.json")["compilers"]["gcc"][1]
    plate = read(HERE / "edges.json")
    edges(plate)
    n = baseline["parameters"]
    need(n == 6450432 and baseline["binary"] == library, "historical engine")
    out = {}
    for arm in ARMS:
        data = read(HERE / (arm + ".json"))
        need(data["arm"] == arm and data["seed"] == 101, "arm/seed")
        for key in ("initial", "parameters", "windows", "route", "binary", "bytes"):
            need(data[key] == baseline[key], "unmatched " + key)
        need(re.fullmatch("[0-9a-f]{64}", data["sha256"]), "weight digest")
        need(data["mxcsr_control"] == 0x1F80 and data["masks"] == baseline["masks"], "placement")
        need(len(data["steps"]) == 120, "steps")
        for i, s in enumerate(data["steps"]):
            step(s, n, arm)
            if arm == "fused":
                need(
                    s["loss"] == historic["loss"][i] and s["gradient"] == historic["gradient"][i],
                    "trajectory",
                )
        need(
            set(data["scripts"]) == set(baseline["scripts"]) and len(data["scripts"]) == 24,
            "profiles",
        )
        for profile, score in data["scripts"].items():
            for key in ("tokens", "bytes"):
                need(score[key] == baseline["scripts"][profile][key] > 0, "target span")
            need(
                0 <= score["correct"] <= score["tokens"]
                and math.isfinite(score["nll"])
                and score["nll"] >= 0,
                "script score",
            )
        need(set(data["eval"]) == {"dev", "test_gpt", "test_bcir"}, "held-out panels")
        for panel in data["eval"].values():
            need(
                0 <= panel["acc"] <= 1
                and all(math.isfinite(panel[k]) and panel[k] > 0 for k in ("ce", "bpb")),
                "held-out score",
            )
        if arm == "fused":
            need(
                data["sha256"] == historic["sha256"]
                and data["eval"] == historic["eval"]
                and data["scripts"] == baseline["scripts"],
                "reference outputs",
            )
        out[arm] = data
    stress = plate["stress"]
    step(stress, n, "fp32")
    need(stress["learning_rate"] == 1e-10 and stress["lost_update"] > 0, "positive control")
    for key in ("raw_sha256", "before", "peak", "zero_before", "loss"):
        need(
            all(data["steps"][0][key] == stress[key] for data in out.values()),
            "first gradient " + key,
        )
    return out


def summary(data):
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(
        [
            "arm",
            "parameter_steps",
            "nonzero_before",
            "changed",
            "zeroed",
            "beyond_range",
            "below_min",
            "subnormal_after",
            "relative_l2_error",
            "clipped_steps",
            "intended",
            "lost_update",
            "moved_zero_g",
            "still_live_g",
            "m1_zero",
            "m2_zero",
            "first_weight_difference_vs_fp32",
            "last_loss",
            "dev_ce",
            "bcir_ce",
            "bcir_acc",
            "gpt_ce",
            "gpt_acc",
            "script_correct",
            "script_tokens",
            "script_ce",
        ]
    )
    fp32 = data["fp32"]["steps"]
    for arm, row in data.items():
        steps = row["steps"]
        total = {k: sum(s[k] for s in steps) for k in COUNTERS}
        count = row["parameters"] * len(steps)
        score = row["eval"]
        script = row["scripts"].values()
        tokens = sum(r["tokens"] for r in script)
        rel = math.sqrt(
            math.fsum(s["error"] ** 2 for s in steps) / math.fsum(s["before"] ** 2 for s in steps)
        )
        first = next(
            (
                i
                for i, (a, b) in enumerate(zip(steps, fp32, strict=True), 1)
                if a["weights_sha256"] != b["weights_sha256"]
            ),
            "",
        )
        writer.writerow(
            [
                arm,
                count,
                count - total["zero_before"],
                total["changed"],
                total["zeroed"],
                total["beyond_range"],
                total["below_min"],
                total["subnormal_after"],
                f"{rel:.9g}",
                sum(s["gradient"] > 1 for s in steps),
                total["intended"],
                total["lost_update"],
                total["moved_zero_g"],
                total["still_live_g"],
                total["m1_zero"],
                total["m2_zero"],
                first,
                f"{steps[-1]['loss']:.8f}",
                score["dev"]["ce"],
                score["test_bcir"]["ce"],
                score["test_bcir"]["acc"],
                score["test_gpt"]["ce"],
                score["test_gpt"]["acc"],
                sum(r["correct"] for r in script),
                tokens,
                f"{math.fsum(r['nll'] for r in script) / tokens:.8f}",
            ]
        )
    return buffer.getvalue()


if __name__ == "__main__":
    rows = audit()
    table = summary(rows)
    dest = HERE / "summary.csv"
    if sys.argv[1:] == ["--write"]:
        dest.write_bytes(table.encode("ascii"))
    need(dest.read_text(encoding="ascii") == table, "summary table drift")
    print("Five gradient storage runs, optimizer checks and 24-profile evaluations verified")
