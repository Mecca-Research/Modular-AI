"""Verify the saved #860 measurements and native route decisions without native code."""

import json
import math
import sys
from dataclasses import asdict
from pathlib import Path
from statistics import median

sys.path[:0] = [str(Path.cwd()), str(Path(__file__).resolve().parent)]

from database.tools.intel_driver import placement
from database.tools.intel_driver.phase2 import ham
from ham_bench import BUDGET, HERE, MERGE, label, samples, sha


def require(condition):
    if not condition:
        raise ValueError("HAM/StreamPack evidence mismatch")


def load(name):
    return json.loads((HERE / f"ham_{name}.json").read_text(encoding="utf-8"))


def profile():
    saved = load("profile")
    raw = (HERE / "ham_samples.csv").read_bytes().replace(b"\r\n", b"\n")
    require(sha(raw) == saved["sample_sha256"])
    t = saved["topology"]
    cpu = t["host"]
    h = placement.Host(
        cpu["signature"], tuple(cpu["flags"]), tuple(cpu["allowed"]), tuple(cpu["l2"]), cpu["quota"]
    )
    p = ham.Profile(ham.Topology(h, tuple(t["cache_bytes"]), t["line"]), samples(ham))
    require(saved["probe_points"] == list(p.topology.points))
    keys = sorted({(s.pattern, s.footprint) for s in p.samples})
    kernels = {s.kernel for s in p.samples}
    require(kernels in ({"scalar", "avx2"}, {"scalar", "avx2", "avx512y", "avx512z"}))
    sizes = {s.footprint for s in p.samples}
    require(len(keys) == len(sizes) * 7)
    require(len(p.samples) == len(sizes) * (6 * len(kernels) + 1))
    require(all(len(row.ps) == 6 for row in p.samples))
    require(
        [asdict(p.pick(*key)) | {"ps": list(p.pick(*key).ps)} for key in keys] == saved["choices"]
    )
    require(saved["program_bank"] == asdict(p.hardware(BUDGET).banks[0]))
    for size in {s.footprint for s in p.samples}:
        head = p.pick("head", size)
        token = p.pick("token64", size)
        expect = (
            "head-major"
            if placement.stable_gain(list(zip(token.ps, head.ps, strict=True)))
            else None
        )
        require(saved["layout"][str(size)] == expect)
    for tier, size in zip(saved["tiers"], p.topology.points, strict=True):
        for pattern, key in (("read", "bw_factor"), ("chase", "lat_factor")):
            expected = round(
                256 * p.pick(pattern, size).time / p.pick(pattern, ham.POINTS[-1]).time
            )
            require(tier[key] == max(1, expected))
    return p


def check_case(case, hybrid):
    require(case["operation"] == sha(json.dumps(case["config"], sort_keys=True).encode()))
    names = [label(r) for r in ham.ROUTES]
    require(set(case["structures"]) == set(names))
    for program in case["structures"].values():
        kinds = program["record_kinds"]
        require(program["program_bytes"] == sum(kinds.values()) * 48 * 8)
        require(program["ham_transfer_bytes"] == 0)
        require(sum(program[k] for k in ("pack_bytes", "plan_bytes", "program_bytes")) <= BUDGET)
        require((program["groups"] > 0) == hybrid)
        require(all((str(k) in kinds) == hybrid for k in range(25, 31)))
    rows = case["rows"]
    require([r["phase"] for r in rows] == ["parity"] + ["calibrate"] * 8 + ["evaluate"] * 12)
    for i, row in enumerate(rows):
        offset = 0 if i == 0 else (i - 1) % 4
        require(row["order"] == names[offset:] + names[:offset])
        require(
            row["step"] == i + 1 and math.isfinite(row["loss"]) and math.isfinite(row["grad_norm"])
        )
        require(set(row["state_sha256"]) == set(row["ns"]) == set(names))
        require(all(type(n) is int and n > 0 for n in row["ns"].values()))
        digests = set(row["state_sha256"].values())
        require(len(digests) == 1 and len(bytes.fromhex(next(iter(digests)))) == 32)
    calibration = [
        {r: (row["ns"][label(r)], bytes.fromhex(row["state_sha256"][label(r)])) for r in ham.ROUTES}
        for row in rows[1:9]
    ]
    chosen = label(ham.rank(calibration))
    require(chosen == case["route"])
    paired = median(row["ns"][names[0]] / row["ns"][chosen] for row in rows[9:])
    require(paired == case["paired_median_gain"])


def check():
    profile()
    for name, pin in (("main", "main"), ("877", MERGE)):
        native = load(f"native_{name}")
        require(native["source"] == pin)
        require([c["config"]["time"] for c in native["cases"]] == [16, 64])
        for case in native["cases"]:
            check_case(case, name == "877")


def table():
    """Paired medians, with access-pattern and worker effects kept separate."""
    p = profile()
    print("### HAM measurements\n")
    print(
        "The first two columns of rates use useful GB/s and G-elements/s respectively. "
        "The pointer chase reports ns per load. Each KV column reports useful GB/s "
        "for one of eight heads at the stated total footprint.\n"
    )
    print("| Footprint | Stream | Gather | Chase | Head | Token 64 B | Token 1 KiB |")
    print("|---|---:|---:|---:|---:|---:|---:|")
    for size in sorted({s.footprint for s in p.samples}):
        footprint = f"{size >> 20} MiB" if size >= 1 << 20 else f"{size >> 10} KiB"
        cells = []
        for pattern in ("read", "gather", "chase", "head", "token64", "token1024"):
            sample = p.pick(pattern, size)
            if pattern == "chase":
                cells.append(f"{sample.time / 1000:.2f}")
            else:
                rate = (1000 if pattern == "gather" else 4000) / sample.time
                cells.append(f"{rate:.2f} {sample.kernel}")
        print("| " + " | ".join([footprint, *cells]) + " |")
    print("\n### Native programs\n")
    print(
        "Median microseconds per training update over twelve evaluation windows. "
        "The pack columns include C lowering at each step. The resident columns reuse "
        "the verified words. Gains are median paired ratios against one worker with lowering. "
        "The two controlled effects hold worker count or reuse fixed.\n"
    )
    print(
        "| ABI and shape | 1 pack | 1 resident | 2 pack | 2 resident | Selected | Gain | "
        "Wins | Reuse, 1 worker | 2 workers, resident |"
    )
    print("|---|---:|---:|---:|---:|---|---:|---:|---:|---:|")
    for name in ("main", "877"):
        for case in load(f"native_{name}")["cases"]:
            selected = case["route"]
            dims = case["config"]
            shape = f"{dims['batch']} × {dims['time']}"
            rows = [r["ns"] for r in case["rows"] if r["phase"] == "evaluate"]
            times = [f"{median(row[label(r)] for row in rows) / 1000:.1f}" for r in ham.ROUTES]
            wins = sum(row["1-pack"] > row[selected] for row in rows)
            reuse = median(row["1-pack"] / row["1-resident"] for row in rows)
            parallel = median(row["1-resident"] / row["2-resident"] for row in rows)
            abi = "5 dense" if name == "main" else "6 hybrid"
            print(
                f"| {abi} {shape} | "
                + " | ".join(times)
                + f" | {selected} | {case['paired_median_gain']:.3f}× | {wins}/12 | "
                f"{reuse:.3f}× | {parallel:.3f}× |"
            )


if __name__ == "__main__":
    check()
    if sys.argv[1:] == ["--table"]:
        table()
    else:
        print("HAM profiles and native program decisions verified")
