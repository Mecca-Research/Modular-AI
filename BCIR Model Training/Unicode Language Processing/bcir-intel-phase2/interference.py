"""Intel Phase 2, prepared Q15 batches on generated public data.

From the BCIR tree run this script, then --check or --table. The separate
--ci comparison only prints INTEL_REPLICA JSON and uses temporary binaries.
No private catalog, host tuning, external credentials or saved timings are inputs.

Public interfaces: BCIR #903 (Q15 and placement), docs.kernel.org/scheduler/sched-stats.html,
getrusage(2), and docs.kernel.org/admin-guide/cgroup-v2.html#cpu.
"""

import argparse
import hashlib
import json
import math
import os
import platform
import random
import shutil
import subprocess
import sys
import tempfile
from array import array
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from statistics import median
from time import perf_counter_ns as clock

sys.path.insert(0, str(Path.cwd()))
from database.tools.intel_driver import placement, scan
from database.tools.intel_driver.phase2 import tuning

PATH = Path(__file__).with_suffix(".json")
CASES = ((64, 64, 8), (257, 64, 3), (4096, 4096, 8), (8197, 4099, 5))
SMALL = (CASES[0], (8197, 4099, 3))
FACTORS = (0, 1, 2, 4, 8)


def case(total, count, queries):
    """Independent unbounded integer oracle. Keep ties and key conflicts live."""
    width = scan.WIDTH
    generator = random.Random(1977 + total)
    ids = [i * total // count for i in range(count)]
    values = array("h")
    values.frombytes(generator.randbytes(total * 4 * width))
    if sys.byteorder == "big":
        values.byteswap()
    # Keep the generator inside the signed Q15 contract.
    for i, value in enumerate(values):
        if value == -32768:
            values[i] = -32767
    dense, structured = values[: total * width], values[total * width :]
    keys = [3 + i % 11 for i in range(count)]
    objects = [i + 7 for i in range(count)]
    # Six identical best rows, including a late tie and a late conflict.
    # The second target has no admitted match. The third is a nonzero delta of 32768.
    for i in (0, 1, 2, 3, 35, count - 1):
        start = ids[i] * width
        dense[start : start + width] = structured[start : start + width] = (
            array("h", [32767]) * width
        )
    keys[0] = keys[2] = keys[-1] = 1
    objects[0] = objects[2] = 1
    qs = [(x,) * (width * 2) for x in (32767, -32767, -1)]
    qs += [
        tuple(generator.randint(-32767, 32767) for _ in range(2 * width))
        for _ in range(queries - 3)
    ]
    targets = [1, 2, 1, *range(3, queries)]
    batch = scan.Batch(dense.tobytes(), structured.tobytes(), ids, keys, objects, qs, targets)
    best = [[] for _ in qs]
    for i, row in enumerate(ids):
        first, last = row * width, (row + 1) * width
        vector = tuple(dense[first:last] + structured[first:last])
        for q, pairs in zip(qs, best, strict=True):
            pairs.append((sum((a - b) ** 2 for a, b in zip(vector, q, strict=True)), row, i))
    reference = []
    for target, pairs in zip(targets, best, strict=True):
        top = sorted(pairs)[:3]
        selected = next((row for _, row, i in top if keys[i] == target), None)
        conflict = len({obj for key, obj in zip(keys, objects, strict=True) if key == target}) > 1
        reference.append(
            scan.Ranking(tuple((row, score) for score, row, _ in top), selected, conflict)
        )
    if reference[0] != scan.Ranking(tuple((row, 0) for row in ids[:3]), ids[0], True):
        raise ValueError("tie fixture changed")
    return batch, tuple(reference)


def witness(reference):
    return hashlib.sha256(
        json.dumps([asdict(r) for r in reference], sort_keys=True).encode()
    ).hexdigest()


def read(path):
    try:
        return Path(path).read_text(encoding="ascii").strip()
    except OSError:
        return None


def observed_host(short):
    """A CI service may expose cpu.max only in its nested unified cgroup."""
    host = placement.probe()
    if (
        host is not None
        or not short
        or platform.system() != "Linux"
        or platform.machine() != "x86_64"
    ):
        return host
    try:
        root = Path("/sys/fs/cgroup")
        group = next(
            line[3:]
            for line in (read("/proc/self/cgroup") or "").splitlines()
            if line.startswith("0::/")
        )
        parts = Path(group).parts[1:]
        if not parts or ".." in parts:
            return None
        quotas = []
        for i in range(len(parts) + 1):
            quota = read(root.joinpath(*parts[:i]) / "cpu.max")
            if not quota:
                if i:
                    return None
                continue
            limit, period = quota.split()
            if int(period) <= 0 or (limit != "max" and int(limit) < 2 * int(period)):
                return None
            quotas.append(quota)
        if not quotas:
            return None
        allowed = tuple(sorted(os.sched_getaffinity(0)))
        cache = tuple(placement._l2(cpu) for cpu in allowed)
        if not all(cache):
            return None
        cells = []
        for entry in (read("/proc/cpuinfo") or "").strip().split("\n\n"):
            info = dict(
                tuple(map(str.strip, line.split(":", 1)))
                for line in entry.splitlines()
                if ":" in line
            )
            if int(info["processor"]) in allowed:
                cells.append(info)
        signatures = {
            "/".join(c[n] for n in ("vendor_id", "cpu family", "model", "stepping")) for c in cells
        }
        if (
            len(cells) != len(allowed)
            or len(signatures) != 1
            or cells[0]["vendor_id"] != "GenuineIntel"
        ):
            return None
        flags = {"avx2", "fma", "f16c", "avx512f", "avx512bw", "avx512vl", "avx512_vnni"}
        for cpu in cells:
            flags.intersection_update(cpu["flags"].split())
        return placement.Host(
            signatures.pop(), tuple(sorted(flags)), allowed, cache, " / ".join(quotas)
        )
    except (OSError, AttributeError, KeyError, ValueError, StopIteration):
        return None


def counters(cpu):
    pmu = Path("/sys/bus/event_source/devices")
    freq = read(f"/sys/devices/system/cpu/cpu{cpu}/cpufreq/scaling_cur_freq")
    return {
        "perf_installed": shutil.which("perf") is not None,
        "perf_event_paranoid": read("/proc/sys/kernel/perf_event_paranoid"),
        "cpu_pmu": any((pmu / n).exists() for n in ("cpu", "cpu_core")),
        "memory_pmu": bool(list(pmu.glob("uncore_imc*"))),
        "reported_khz_snapshot": int(freq) if freq else None,
        "hardware_counts": "skipped, no PMU collection in the portable runner",
    }


def scheduler():
    import resource

    ru = resource.getrusage(resource.RUSAGE_SELF)
    current = {
        "wall_ns": clock(),
        "cpu_ns": round((ru.ru_utime + ru.ru_stime) * 1e9),
        "voluntary": ru.ru_nvcsw,
        "involuntary": ru.ru_nivcsw,
        "minor_faults": ru.ru_minflt,
        "major_faults": ru.ru_majflt,
    }
    sched = read("/proc/self/schedstat")
    if sched:
        current.update(zip(("scheduled_ns", "runqueue_ns", "slices"), map(int, sched.split()[:3])))
    stats = read("/sys/fs/cgroup/cpu.stat")
    if stats:
        for line in stats.splitlines():
            key, value = line.split()
            if key in ("nr_throttled", "throttled_usec"):
                current["cgroup_" + key] = int(value)
    return current


def stress(kind, cpu):
    """One unrelated process. Count completed loops or logical copy traffic."""
    import select

    os.sched_setaffinity(0, {cpu})
    if kind == "copy":
        source, dest = bytearray(b"q") * (32 << 20), bytearray(32 << 20)
        dest[:] = source
    loops, value = 0, 1.0
    began = clock()
    print("ready", flush=True)
    while not select.select([sys.stdin], [], [], 0)[0]:
        if kind == "copy":
            dest[:] = source
        else:
            for _ in range(8192):
                value = math.sqrt(value + 3.0)
        loops += 1
    print(
        json.dumps(
            {
                "loops": loops,
                "ns": clock() - began,
                "logical_bytes": loops * (64 << 20) if kind == "copy" else 0,
            }
        )
    )


@contextmanager
def load(kind, cpu):
    stats = {}
    if kind == "idle":
        yield stats
        return
    with subprocess.Popen(
        [sys.executable, "-I", "-B", __file__, "--stress", kind, str(cpu)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as child:
        try:
            if child.stdout.readline().strip() != "ready":
                raise RuntimeError("background load unavailable")
            yield stats
        finally:
            try:
                out, _ = child.communicate("stop\n", timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
                raise
            if child.returncode:
                raise RuntimeError("pressure worker failed")
            stats.update(json.loads(out))


def layouts(host, short):
    cpu, *others = host.allowed
    shared = next((c for c, s in zip(others, host.l2[1:]) if s and s == host.l2[0]), None)
    split = next(
        (c for c, s in zip(others, host.l2[1:]) if s and host.l2[0] and s != host.l2[0]), None
    )
    yield "idle", cpu, None
    if split is not None and not short:
        yield "idle", split, None
    peers = [p for p in (shared, split) if p is not None] or others[:1]
    for mode in ("cpu", "copy"):
        for peer in peers:
            yield mode, cpu, peer


def timed(batches, variants, tile, rounds):
    rng = random.Random(421 + tile)
    measurements = []
    for shape, (batch, reference) in batches.items():
        calls = {}
        for name, (lib, tier) in variants.items():
            if batch.run(lib, tier, tile) != reference:
                raise ValueError(f"ranking parity {name} {shape}")
            calls[name] = batch.bind(lib, tier, tile)
        order = list(calls)
        timing = {k: [] for k in calls}
        start = scheduler()
        for _ in range(rounds):
            rng.shuffle(order)
            for key in order:
                before = clock()
                hits = calls[key]()
                timing[key].append(clock() - before)
                for hit, ref in zip(hits, reference, strict=True):
                    if (
                        tuple(zip(hit.row, hit.cost, strict=True)) != ref.matches
                        or hit.selected != (scan.NONE if ref.selected is None else ref.selected)
                        or hit.conflict != ref.conflict
                    ):
                        raise ValueError(f"scan drift {key} {shape}")
        end = scheduler()
        delta = {k: end[k] - n for k, n in start.items() if k in end}
        measurements.append(dict(shape=shape, tile=tile, ns=timing, scheduler=delta))
    return measurements


def run(host, directory, short):
    factors = (0, 4, 8) if short else FACTORS
    paths = {u: tuning.build(directory, "q15", compiler="gcc", unroll=u) for u in factors}
    libs = {u: scan.Library(p) for u, p in paths.items()}
    variants = {
        f"{tier}-{u}": (lib, tier)
        for tier in ("avx2", "vl")
        for u, lib in libs.items()
        if tier in lib.entries
    }
    if "vnni" in libs[0].entries:
        variants["vnni"] = libs[0], "vnni"
    if not variants:
        return {"skip": "no optional ISA admitted by the native resolver"}
    batches = {shape: case(*shape) for shape in (SMALL if short else CASES)}
    for batch, reference in batches.values():
        if batch.run(libs[0], "scalar", 16) != reference:
            raise ValueError("native scalar differs from the full-sort oracle")
    conditions = []
    for mode, cpu, peer in layouts(host, short):
        with load(mode, peer) as background, placement._mask((cpu,)):
            rows = timed(batches, variants, 16, 11 if short else 101)
            if not short and mode == "idle" and cpu == host.allowed[0]:
                rows += timed(batches, variants, 32, 101)
        conditions.append(dict(mode=mode, cpu=cpu, peer=peer, background=background, rows=rows))
    if host != observed_host(short):
        raise ValueError("host changed")
    return {
        "host": asdict(host),
        "admitted_tiers": sorted(libs[0].entries),
        "counters": counters(host.allowed[0]),
        "compiler": subprocess.check_output(["gcc", "--version"], text=True).splitlines()[0],
        "builds": {
            str(u): hashlib.sha256(path.read_bytes()).hexdigest() for u, path in paths.items()
        },
        "reference": [witness(ref) for _, ref in batches.values()],
        "runs": conditions,
    }


def summary(result):
    if "skip" in result:
        return result
    data = {k: result[k] for k in ("host", "compiler", "reference", "counters")}
    data["runs"] = [
        dict(
            mode=c["mode"],
            cpu=c["cpu"],
            peer=c["peer"],
            median_ns=[{name: median(ns) for name, ns in row["ns"].items()} for row in c["rows"]],
        )
        for c in result["runs"]
    ]
    cells = result["runs"][0]["rows"]
    data.update(shapes=[r["shape"] for r in cells], rounds=len(next(iter(cells[0]["ns"].values()))))
    return data


def check():
    """Pure replay. No native library, Linux-only module, or host affinity necessary."""
    result = json.loads(PATH.read_bytes())
    if "skip" in result:
        raise ValueError("no measurement release")
    h = result["host"]
    host = placement.Host(
        h["signature"], tuple(h["flags"]), tuple(h["allowed"]), tuple(h["l2"]), h["quota"]
    )
    if [witness(case(*shape)[1]) for shape in CASES] != result["reference"]:
        raise ValueError("oracle drift")
    if set(result["builds"]) != {str(u) for u in FACTORS}:
        raise ValueError("incomplete compiler sweep")
    tiers = result["admitted_tiers"]
    expected = {
        f"{tier}-{factor}" for tier in ("avx2", "vl") if tier in tiers for factor in FACTORS
    }
    if "vnni" in tiers:
        expected.add("vnni")
    if not expected or "scalar" not in tiers:
        raise ValueError("missing native resolver output")
    for layout, entry in zip(layouts(host, False), result["runs"], strict=True):
        kind, cpu, peer = layout
        if layout != (entry["mode"], entry["cpu"], entry["peer"]):
            raise ValueError("placement mismatch")
        if kind != "idle":
            data = entry["background"]
            if (
                data["ns"] <= 0
                or data["loops"] <= 0
                or data["logical_bytes"] != data["loops"] * ((64 << 20) if kind == "copy" else 0)
            ):
                raise ValueError("pressure missing")
        tiles = (16, 32) if cpu == host.allowed[0] and kind == "idle" else (16,)
        for row, (tile, shape) in zip(
            entry["rows"], ((t, s) for t in tiles for s in CASES), strict=True
        ):
            if (
                row["tile"] != tile
                or tuple(row["shape"]) != shape
                or row["scheduler"]["wall_ns"] <= 0
            ):
                raise ValueError("unexpected sweep")
            if set(row["ns"]) != expected:
                raise ValueError("incomplete ISA comparison")
            for name, ns in row["ns"].items():
                if len(ns) != 101 or any(type(n) is not int or n <= 0 for n in ns):
                    raise ValueError(f"invalid sample {name}")
    return result


def table(result):
    print(
        "Prepared Q15 batch times in microseconds. The p99 is the nearest-rank "
        "100th observation of 101. The table uses 16-row tiles.\n"
    )
    print(
        "| Load | CPUs | Admitted / total × queries | AVX2 default | AVX2 u8 | VL default | "
        "VL u8 | VNNI | VNNI p99 |"
    )
    print("|---|---|---|---:|---:|---:|---:|---:|---:|")
    for run in result["runs"]:
        cpus = str(run["cpu"]) + (f" + {run['peer']}" if run["peer"] is not None else "")
        for r in run["rows"]:
            if r["tile"] != 16:
                continue
            total, count, q = r["shape"]
            cells = []
            for name in ("avx2-0", "avx2-8", "vl-0", "vl-8", "vnni", "vnni"):
                ns = r["ns"].get(name)
                value = (sorted(ns)[99] if len(cells) == 5 else median(ns)) if ns else None
                cells.append(f"{value / 1000:.2f}" if ns else "—")
            print(f"| {run['mode']} | {cpus} | {count}/{total} × {q} | " + " | ".join(cells) + " |")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--ci", action="store_true")
    options.add_argument("--check", action="store_true")
    options.add_argument("--table", action="store_true")
    options.add_argument("--stress", nargs=2)
    args = parser.parse_args()
    if args.stress:
        stress(args.stress[0], int(args.stress[1]))
        return
    if args.check or args.table:
        result = check()
        if args.table:
            table(result)
        else:
            print("Q15 independent oracle and raw timing structure verified")
        return
    host = observed_host(args.ci)
    if not host or len(host.allowed) < 2 or "avx2" not in host.flags:
        result = {"skip": "requires Intel Linux x86-64, AVX2 and quota for two workers"}
    elif not shutil.which("gcc"):
        result = {"skip": "GCC not present"}
    else:
        with tempfile.TemporaryDirectory() as directory:
            result = run(host, directory, args.ci)
    if args.ci:
        print("INTEL_REPLICA " + json.dumps(summary(result), separators=(",", ":")))
    elif "skip" in result:
        raise SystemExit(result["skip"])
    else:
        PATH.write_text(
            json.dumps(result, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8"
        )
        table(result)


if __name__ == "__main__":
    main()
