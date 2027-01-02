"""Independent Linux Intel B0 replay, no SDK, training archive or local calibration.

Run in the BCIR root with OPENBLAS_NUM_THREADS=1. Test the nominated plan
as a fixed experiment on the new machine. Never install it as a default.
"""

from contextlib import ExitStack, contextmanager
import ctypes as ct
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import random
import re
import struct
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(Path.cwd()), str(HERE.parent / "bcir-intel-phase3")]
import native
from native import Engine, layout, placement, prev, require, spec
import interference
from database.tools.intel_driver.phase4 import tiles


def scheduler():
    # Process usage, process context switches and calling thread schedstat.
    values = {k: v for k, v in interference.scheduler().items() if not k.startswith("cgroup_")}
    # Read the current v2 group, which can be below the visible root in CI.
    # These deltas include other jobs in the same group.
    for line in (interference.read("/proc/self/cgroup") or "").splitlines():
        if not line.startswith("0::/"):
            continue
        parts = Path(line[3:]).parts[1:]
        if ".." in parts:
            continue
        root = Path("/sys/fs/cgroup").joinpath(*parts)
        for field in (interference.read(root / "cpu.stat") or "").splitlines():
            key, _, amount = field.partition(" ")
            if (
                key in {"nr_periods", "nr_throttled", "throttled_usec", "usage_usec"}
                and amount.isdigit()
            ):
                values["cgroup_" + key] = int(amount)
    return values


def open_pmu(stack, tids):
    """Linux perf_event_open(2), only our own user-mode worker threads.

    Same x86-64 ABI as BCIR tools/perf/ot_contract.py. Request the first
    64-byte perf_event_attr ABI, PERF_TYPE_HARDWARE and include both time
    enabled and time running. Keep raw counts so multiplexing is visible.
    No system-wide sampling or changes to permissions or policy.
    """
    if sys.platform != "linux" or os.uname().machine != "x86_64":
        return {}, "unsupported OS or architecture"
    if not interference.counters(min(os.sched_getaffinity(0)))["cpu_pmu"]:
        return {}, "no CPU PMU exposed"
    libc = ct.CDLL(None, use_errno=True)
    events = {}
    for name, event in (("cycles", 0), ("instructions", 1), ("cache_misses", 3)):
        fds = []
        # User mode only, exclude_kernel | exclude_hv.
        attr = struct.pack("=IIQQQQQ16x", 0, 64, event, 0, 0, 3, (1 << 5) | (1 << 6))
        for tid in tids:
            fd = libc.syscall(298, attr, tid, -1, -1, 0)
            if fd < 0:
                return {}, os.strerror(ct.get_errno())
            stack.callback(os.close, fd)
            fds.append(fd)
        events[name] = fds
    return events, None


def sample(events):
    return {k: [struct.unpack("=QQQ", os.read(fd, 24)) for fd in fds] for k, fds in events.items()}


@contextmanager
def telemetry():
    """Scope includes Python between updates. Keep this outside update timers."""
    report = {}
    with ExitStack() as stack:
        tids = sorted(int(p.name) for p in Path("/proc/self/task").iterdir())
        try:
            events, error = open_pmu(stack, tids)
            initial = sample(events)
        except (OSError, AttributeError, struct.error) as exc:
            events, error = {}, str(exc)
        before = scheduler()
        yield report
        report["scheduler"] = {k: v - before[k] for k, v in scheduler().items() if k in before}
        if events:
            try:
                end = sample(events)
                changes = {
                    k: [[x - y for x, y in zip(a, b)] for a, b in zip(end[k], initial[k])]
                    for k in events
                }
                if all(0 < r[2] <= r[1] for rows in changes.values() for r in rows):
                    report["pmu"] = dict(
                        fields=["raw", "enabled_ns", "running_ns"], workers=changes
                    )
                else:
                    error = "incomplete worker PMU coverage"
            except (OSError, struct.error) as exc:
                error = str(exc)
        if error:
            report["pmu"] = dict(unavailable=error)


def plans(trial, tier):
    parsed = re.fullmatch(r"gcc-u([124])-p([01])", trial["path"])
    require(parsed and tier in (1, 3), "unexpected GCC variant or tier")
    variant = tiles.Variant("gcc", 1 if tier == 1 else int(parsed[1]), int(parsed[2]))
    phase3 = prev.read(native.ROOT / "calibration.json")["choices"]["gcc"]

    def route(stages):
        require(
            set(stages) == set(native.OPS[:-1])
            and all(type(v) is int and 0 <= v <= 3 for v in stages.values()),
            "invalid stage plan",
        )
        return {k: min(v, tier) for k, v in stages.items()}

    phase4 = route(trial["route"])
    require(all(variant.pressure(v) >= 0 for v in phase4.values() if v), "tile register pressure")
    return variant, {"v3": (0, {}), "phase3": (tier, route(phase3)), "phase4": (tier, phase4)}


def compile_replay(work, variant, tier):
    """Share the same v3 objects, forward projection, wrappers and optimizer."""
    from bcir.toolchain import unit_options

    sources = prev.read(prev.REF / "build.json")["runtime"]
    objects = []
    for name in ("bcir_asm_avx2.c", "bcir_tensor.c", "bcir_decoder_train.c"):
        digest = sources[name]
        src = Path("runtime/c") / name
        require(prev.sha(src) == digest, "different runtime " + name)
        obj = work / (src.stem + ".o")
        subprocess.run(
            [
                "gcc",
                "-std=gnu11",
                "-fPIC",
                "-I",
                "runtime/c",
                *unit_options(list(sources), "gcc"),
                "-c",
                src,
                "-o",
                obj,
            ],
            check=True,
        )
        objects.append(obj)
    native.build(work, work, ("gcc",))
    baseline = Engine(work, "gcc", (1 << tier) | 1)
    dest = work / "phase4"
    dest.mkdir()
    src = Path("runtime/c/bcir_intel_tiles.c")
    obj = dest / "tiles.o"
    subprocess.run(
        [
            "gcc",
            "-std=gnu11",
            "-fPIC",
            *unit_options([src.name], "gcc"),
            *variant.options,
            "-c",
            src,
            "-o",
            obj,
        ],
        check=True,
    )
    subprocess.run(
        [
            "gcc",
            "-shared",
            "-Wl,-z,defs",
            *["-Wl,--wrap=bcir_asm_avx2_" + n for n in native.WRAPS],
            *objects,
            work / "profile.o",
            work / "native.o",
            work / "route.o",
            obj,
            work / "gcc-projection.o",
            "-lm",
            "-pthread",
            "-o",
            dest / "gcc.so",
        ],
        check=True,
    )
    return {"v3": baseline, "phase3": baseline, "phase4": Engine(dest, "gcc", (1 << tier) | 1)}


def replay(work, pair, tier, seeds, trial, limit=120):
    import numpy as np
    import stage1_bcir_vs_jax_train as tr

    require(1 <= limit <= 120, "update count")
    variant, routes = plans(trial, tier)
    engines = compile_replay(work, variant, tier)
    rates = tr.cosine_lrs(120, peak_lr=2.5e-3, warmup=20, min_ratio=0.1)
    arms = list(routes)
    order = list(seeds)
    rng = random.Random(408)
    rng.shuffle(arms)
    rng.shuffle(order)
    path = work / "current.amixckpt"
    rows = []
    for block, seed in enumerate(order):
        ref = prev.read(native.ROOT / f"phase3-{seed}.json")
        with np.load(native.HERE / "b0-train.npz", allow_pickle=False) as panel:
            window = panel[str(seed)]
        x, y = window[:, :256].astype("<u4"), window[:, 1:].astype("<u4")
        require(hashlib.sha256(x.tobytes() + y.tobytes()).hexdigest() == ref["windows"], "windows")
        # Randomized Latin square. Each arm occupies each ordinal once.
        reference = None
        for arm in arms[block:] + arms[:block]:
            e = engines[arm]
            forward, backward = routes[arm]
            times, updates = [], []
            with placement._mask(pair), tr.AmixModel(e.lib, spec(seed)) as m:
                masks = sorted(
                    sorted(os.sched_getaffinity(int(p.name)))
                    for p in Path("/proc/self/task").iterdir()
                )
                require(masks == [[x] for x in sorted(pair)], "independent replay placement")
                e.reset(backward, forward)
                with telemetry() as counters:
                    for i, lr in enumerate(rates[:limit]):
                        sl = slice(8 * i, 8 * i + 8)
                        start = time.perf_counter_ns()
                        loss = m.loss_backward(x[sl], y[sl])
                        norm = m.opt_step(lr, beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1)
                        times.append(time.perf_counter_ns() - start)
                        update = struct.pack("<dd", loss, norm)
                        if reference is not None:
                            require(
                                update == reference[0][i],
                                f"trajectory drift {seed} {arm} step {i + 1}",
                            )
                        updates.append(update)
                m.save_checkpoint(path)
            calls = e.stages(True)
            require(
                calls.keys() == ref["calls"].keys()
                and all(count * 120 == limit * ref["calls"][key] for key, count in calls.items()),
                "stage coverage",
            )
            digest = prev.sha(path)
            if reference is None:
                reference = updates, digest
            require(reference[1] == digest, f"checkpoint drift {seed} {arm}")
            historic = (
                (
                    digest == ref["sha256"]
                    and updates
                    == [
                        struct.pack("<dd", loss_value, norm_value)
                        for loss_value, norm_value in zip(ref["loss"], ref["gradient"], strict=True)
                    ]
                )
                if limit == 120
                else None
            )
            rows.append(
                dict(
                    seed=seed,
                    arm=arm,
                    masks=masks,
                    ns=sum(times),
                    tokens_per_sec=2048e9 * limit / sum(times),
                    sha256=digest,
                    historic=historic,
                    trajectory=hashlib.sha256(b"".join(updates)).hexdigest(),
                    counters=counters,
                    stage_ns=e.stages(),
                )
            )
            print("B0", seed, arm, round(rows[-1]["tokens_per_sec"], 1), historic, flush=True)
    return dict(
        compiler=engines["phase3"].compiler,
        binary={a: e.digest for a, e in engines.items()},
        variant=asdict(variant),
        tier=tier,
        routes=routes,
        steps=limit,
        rows=rows,
    )


def run():
    host = interference.observed_host(True)
    if not host or len(host.allowed) < 2:
        return dict(skip="requires an Intel Linux CPU, two logical CPUs and visible quota")
    cpus = [
        dict(tuple(map(str.strip, s.split(":", 1))) for s in entry.splitlines() if ":" in s)
        for entry in Path("/proc/cpuinfo").read_text().strip().split("\n\n")
    ]
    allowed = [c for c in cpus if int(c["processor"]) in host.allowed]
    required = {"bmi1", "bmi2", "popcnt", "avx2", "fma", "f16c"}
    if len(allowed) != len(host.allowed) or any(
        c.get("vendor_id") != "GenuineIntel" or not required <= set(c.get("flags", "").split())
        for c in allowed
    ):
        return dict(skip="missing features for historical Haswell target")
    cores = layout.topology()
    pair = layout.place(cores) or host.allowed[:2]
    common = set.intersection(*(set(c["flags"].split()) for c in allowed))
    tier = 3 if "avx512f" in common else 1
    trial = prev.read(HERE / "calibration.json")["experiment"]["gcc"]
    with tempfile.TemporaryDirectory() as directory:
        data = replay(Path(directory), pair, tier, prev.SEEDS, trial)
    return dict(
        host=asdict(host),
        pair=pair,
        model=allowed[0].get("model name"),
        hypervisor="hypervisor" in common,
        cores=[asdict(c) for c in cores if c.cpu in pair],
        **data,
    )


if __name__ == "__main__":
    print("PHASE4_B0 " + json.dumps(run(), separators=(",", ":"), allow_nan=False))
