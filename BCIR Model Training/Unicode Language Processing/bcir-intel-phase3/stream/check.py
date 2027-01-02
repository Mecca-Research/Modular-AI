"""Portable replay of pricing and evidence, with no native load or CPU assumptions."""

import argparse
import json
import sys
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(Path.cwd()), str(HERE)]
import heads
import measure
from database.tools.intel_driver.phase3 import stream

MERGE = "f1837a8f8a42dadd560ef1e6811d1b38b1808ea4"


def require(value, message):
    if not value:
        raise ValueError(message)


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def verify_rounds(rows, horizons, arms):
    require(len(rows) == measure.REPEATS * len(horizons), "missing timing window")
    for offset in range(0, len(rows), len(horizons)):
        counts = [r["count"] for r in rows[offset : offset + len(horizons)]]
        require(sorted(counts) == sorted(horizons), "horizon imbalance")
    for row in rows:
        require(sorted(row["order"]) == sorted(arms) == sorted(row["ns"]), "arm imbalance")
        require(all(type(t) is int and t > 0 for t in row["ns"].values()), "duration")


def native(case, shape, previous, branch):
    require(tuple(case["shape"]) == shape, "native shape")
    require(case["spec"]["d_model"] == shape[2], "width")
    require(case["hybrid"] is not None if branch else case["hybrid"] is None, "ABI")
    require(set(case["setup"]) == set(measure.ARMS), "missing setup")
    for item in case["setup"].values():
        require(
            item["prepare_ns"] > 0
            and item["pack_version"] == 4
            and item["plan_version"] in (1, 2, 3),
            "native setup or wire version",
        )
        require(item["claims"] * 48 * 8 == item["words_bytes"], "record count")
        require((item["groups"] > 0) == branch, "optimizer groups")
        require(
            sum(item[k] for k in ("pack_bytes", "plan_bytes", "words_bytes")) <= measure.BUDGET,
            "exceeded HAM budget",
        )
    for k in ("pack_sha256", "plan_sha256", "words_sha256", "artifact"):
        require(len({s[k] for s in case["setup"].values()}) == 1, f"changed {k}")
    before, after = case["calibration"], case["evaluation"]
    require(len(before) == 9 and all(r["count"] == 1 for r in before), "calibration count")
    verify_rounds(after, measure.HORIZONS, measure.ARMS)
    step = 0
    for row in before + after:
        step += row["count"]
        require(
            row["step"] == step and sorted(row["order"]) == sorted(measure.ARMS),
            "step discontinuity",
        )
        for key in ("events", "states"):
            values = row[key]
            require(
                set(values) == set(measure.ARMS)
                and len(set(values.values())) == 1
                and len(bytes.fromhex(values["pack"])) == 32,
                "training disagreement",
            )
    samples = tuple((r["ns"]["pack"], r["ns"]["resident"], r["verification_ns"]) for r in before)
    price = stream.Price(("native",), samples)
    require(
        case["minimum"] == price.minimum
        and all(row["resident"] == price.use(price.scope, row["count"]) for row in after),
        "route decision",
    )
    if shape in (measure.SHAPES[1], measure.SHAPES[3]):
        prior = previous["cases"][int(shape[2] == 96)]
        require(case["phase2_route"] == prior["route"], "reference route")
        for row, old in zip(before, prior["rows"][:9], strict=True):
            require(
                row["states"]["window"] == old["state_sha256"][prior["route"]],
                "phase 2 prefix disagreement",
            )
    if shape == measure.SHAPES[1]:
        iv = case["invalidations"]
        require(
            set(iv)
            == {
                "generation",
                "schema",
                "weights",
                "placement",
                "resources",
                "optimizer",
                "weight_bytes",
                "live_affinity",
            },
            "untested change",
        )
        require(
            all(r["reject_ns"] > 0 and r["rebuild_ns"] > 0 for r in iv.values()),
            "missing invalidation timing",
        )


def layout(result, profile):
    fixtures = measure.codec()
    for spec, row in zip(fixtures, result["codec"], strict=True):
        require(all(spec[k] == row[k] for k in ("version", "bytes", "sha256")), "codec drift")
        require(
            len(row["encode_decode_ns"]) == 9
            and all(x > 0 and y > 0 for x, y in row["encode_decode_ns"]),
            "codec timing",
        )
    expected = {}
    for shape in heads.LAYOUTS:
        tokens, h, chunk = shape
        period = min(tokens, 256)
        _, one, total = heads.image(stream.KV(period, h, chunk), 83)
        expected[shape] = (sha256(one * (tokens // period)).hexdigest(), total * (tokens // period))
    isas = set()
    for row in result["cases"]:
        shape = row["shape"]
        kv = stream.KV(**shape)
        key = kv.tokens, kv.heads, kv.chunk
        require(row["isa"] in heads.TIERS.values() and (row["isa"], key) not in isas, "ISA shape")
        isas.add((row["isa"], key))
        require(expected[key] == (row["head_sha256"], row["sum"]), "KV bytes")
        previous = (
            profile["layout"].get(str(kv.tokens * kv.stride))
            if (kv.heads, kv.chunk) == (8, 64)
            else None
        )
        require(previous == row["phase2"], "layout reference")
        require(len(row["development"]) == 9, "development length")
        p = stream.Price(("head",), tuple(map(tuple, row["development"])))
        require(row["minimum"] == p.minimum, "read threshold")
        verify_rounds(row["evaluation"], heads.HORIZONS, ("token", "force", "priced"))
        require(
            all(r["converted"] == p.use(p.scope, r["count"]) for r in row["evaluation"]),
            "layout selection",
        )
    require(
        isas == {(name, shape) for name in heads.TIERS.values() for shape in heads.LAYOUTS},
        "incomplete layout sweep",
    )


def diagnostic(result, historical):
    require(
        result["library_sha256"] == historical["library_sha256"] and result["period_us"] == 5000,
        "unexpected diagnostic binary or timer",
    )
    for row, idx in zip(result["cases"], (0, -1), strict=True):
        case = historical["cases"][idx]
        require(row["shape"] == case["shape"], "diagnostic shape")
        require(row["samples"] == sum(row["paths"].values()), "stack count")
        for key in ("pack_sha256", "plan_sha256", "words_sha256", "artifact"):
            require(row["setup"][key] == case["setup"]["pack"][key], "changed program")
        require(len(row["sizing"]) > 0, "missing lifetime partition")
        for size, placed in zip(row["sizing"], row["placement"], strict=True):
            require(size["items"] == placed["items"] > 0, "changed partition")
            require(
                size["result"]["offsets"] == placed["result"]["offsets"], "placement divergence"
            )
            for part in (size, placed):
                base = part["result"]
                require(base["budget"] == 200000, "changed solver budget")
                budgets = [1, 64, 2048] if base["expanded"] else []
                require([v["budget"] for v in part["probes"]] == budgets, "missing budget probe")
                for r in [base, *part["probes"]]:
                    require(
                        r["bound"] == base["bound"] <= r["extent"]
                        and 0 <= r["expanded"] <= r["budget"]
                        and r["elapsed_ns"] > 0
                        and len(bytes.fromhex(r["offsets"])) == 32,
                        "invalid layout record",
                    )
                    require(r["reason"] in ("optimal", "budget"), "invalid solver status")
                    if r["reason"] == "budget":
                        require(r["expanded"] == r["budget"], "missing expansions")
                    if budgets:
                        require(
                            r["extent"] == base["extent"] and r["offsets"] == base["offsets"],
                            "offsets from smaller budgets changed",
                        )


def check():
    profile = load(measure.P2 / "ham_profile.json")
    results = {}
    for stage in ("main", "877", "layout"):
        result = load(HERE / f"{stage}.json")
        require(result["topology"] == profile["topology"], "stale topology")
        require(len(bytes.fromhex(result["library_sha256"])) == 32, "library identity")
        if stage == "layout":
            layout(result, profile)
        else:
            require(result["source"] == (MERGE if stage == "877" else "main"), "native ABI")
            previous = load(measure.P2 / f"ham_native_{stage}.json")
            for case, shape in zip(result["cases"], measure.SHAPES, strict=True):
                native(case, shape, previous, stage == "877")
        results[stage] = result
    diagnostic(load(HERE / "diagnostic.json"), results["877"])
    return results


def label(c):
    batch, time, width, workers = c["shape"]
    return f"{batch} × {time} / {width} / {workers}"


def times(case, count):
    return [r["ns"] for r in case["evaluation"] if r["count"] == count]


def ratio(rows, control, candidate):
    return median(r[control] / r[candidate] for r in rows)


def tables(results):
    print("### Native execution\n")
    print(
        "Median paired gains against lowering on each step. Shape gives batch × time, width "
        "and workers. Thresholds are in updates per guarded window. The Phase 2 column "
        "uses the earlier selected route remeasured in this experiment at 16 updates.\n"
    )
    print("| ABI | Shape | Prepare ms | Guard ms | Minimum | 1 | 4 | 16 | vs Phase 2 |")
    print("|---|---|---:|---:|---:|---:|---:|---:|---:|")
    for stage in ("main", "877"):
        for c in results[stage]["cases"]:
            prep = median(s["prepare_ns"] for s in c["setup"].values()) / 1e6
            guard = median(s["verification_ns"] for s in c["calibration"]) / 1e6
            gains = [f"{ratio(times(c, n), 'pack', 'window'):.3f}×" for n in measure.HORIZONS]
            selected = c.get("phase2_route", "").partition("-")[2]
            prev = f"{ratio(times(c, 16), selected, 'window'):.3f}×" if selected else "—"
            print(
                f"| {5 if stage == 'main' else 6} | {label(c)} | {prep:.2f} | {guard:.3f} | "
                f"{c['minimum'] or '—'} | " + " | ".join(gains) + f" | {prev} |"
            )
    print("\n### KV layouts\n")
    print(
        "Median paired gains against direct token-major reads including the cost of converting "
        "one head. Each row uses the same ISA throughout. The final column compares the priced "
        "policy to forcing a conversion at one read.\n"
    )
    print(
        "| ISA | Tokens × heads × bytes | Extract µs | Minimum | 1 | 4 | 16 | 64 | vs forced at 1 |"
    )
    print("|---|---|---:|---:|---:|---:|---:|---:|---:|")
    for c in results["layout"]["cases"]:
        s = c["shape"]
        shape = f"{s['tokens']} × {s['heads']} × {s['chunk']}"
        cost = median(r[2] for r in c["development"]) / 1000
        gains = [f"{ratio(times(c, n), 'token', 'priced'):.3f}×" for n in heads.HORIZONS]
        force = ratio(times(c, 1), "force", "priced")
        print(
            f"| {c['isa']} | {shape} | {cost:.2f} | {c['minimum'] or '—'} | "
            + " | ".join(gains)
            + f" | {force:.3f}× |"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--table", action="store_true")
    args = parser.parse_args()
    checked = check()
    if args.table:
        tables(checked)
    else:
        print("StreamPack decisions, Phase 2 prefixes, layout diagnostic and KV windows verified")
