"""Fixed-placement follow-up. From BCIR, python -I -B affinity.py BRANCH877 SCRATCH."""

import argparse
import json
import os
import random
import subprocess
import sys
from array import array
from contextlib import ExitStack, contextmanager
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from statistics import median
from time import perf_counter_ns as clock
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from measure import BUDGET, P2, P3, TASK, identify, profile_streams, workers

INDEX = {"main": 4, "877": 3}
ARMS = ("shared-pack", "shared-resident", "separate-pack", "separate-resident")
PAIRS = {"shared": (0, 1), "separate": (0, 2)}
STEPS = 16
ROUNDS = {"calibration": 8, "test": 16}


def need(ok, msg):
    if not ok:
        raise ValueError("fixed-placement probe failed: " + msg)


def pair(arm):
    return PAIRS[arm.split("-")[0]]


def select(rows):
    """Use only paired calibration times, with the Phase 2 admission criterion."""
    from database.tools.intel_driver.placement import stable_gain

    times = {arm: [r["runs"][arm]["ns"] for r in rows] for arm in ARMS}
    control = ARMS[0]
    eligible = [
        a for a in ARMS[1:] if stable_gain(list(zip(times[control], times[a], strict=True)))
    ]
    return min([control, *eligible], key=lambda a: median(times[a]))


def affinity(tids):
    return [sorted(os.sched_getaffinity(tid)) for tid in tids]


@contextmanager
def fixed(tids, target):
    """Only the caller and its one newly created worker, verified before and after."""
    need(tids[0] == os.getpid() and tids[0] != tids[1], "caller or worker identity")
    need(all((TASK / str(tid)).is_dir() for tid in tids), "thread is outside this process")
    original = affinity(tids)
    need(original == [[0, 1, 2]] * 2, "unexpected initial masks")
    with ExitStack() as stack:
        for tid, allowed, cpu in zip(tids, original, target, strict=True):
            need(cpu in allowed, "CPU unavailable")
            os.sched_setaffinity(tid, {cpu})
            stack.callback(os.sched_setaffinity, tid, allowed)
        need(affinity(tids) == [[cpu] for cpu in target], "pin rejected")
        yield
    need(affinity(tids) == original, "mask restoration")


def observed(tids, target):
    masks = affinity(tids)
    cpus = workers(map(str, tids))
    need(masks == [[cpu] for cpu in target] and tuple(cpus) == target, "affinity drift")
    return dict(masks=masks, cpus=cpus)


def prepare(stack, case, anchor, profile, lib):
    from bcir.frontends.models.decode import DecoderSpec
    from bcir.hosted.models import native, native_pack
    from database.tools.intel_driver.phase2 import ham
    from database.tools.intel_driver.phase4 import stream

    batch, length, width, threads = case["shape"]
    need(threads == 2, "two-worker case")
    spec = DecoderSpec(**case["spec"])
    opts = dict(batch_size=batch, context_length=length, threads=threads, contract="v1", seed=1729)
    extra = {}
    if case["hybrid"]:
        h = case["hybrid"]
        extra["hybrid"] = native.Hybrid(**dict(h, mixers=tuple(h["mixers"])))
    stub = native.NativeDecoder(lib, spec, **opts, **extra, transient=(16, 16))
    try:
        decisions = stub.program_decisions(steps=1)
    finally:
        stub.close()
    tp = native_pack.training_pack(spec, batch, length, **decisions, **extra)
    arena = stream.plan(tp)
    need(arena.extent == anchor["extent"] and arena.charged == anchor["charged"], "arena extent")
    pools = []
    for _ in ARMS:
        before = set(os.listdir(TASK))
        trainer = native.NativeDecoder(lib, spec, **opts, **extra, transient=arena.transient)
        stack.callback(trainer.close)
        created = set(os.listdir(TASK)) - before
        need(len(created) == 1, "expected exactly one private worker")
        tids = (os.getpid(), int(created.pop()))
        if extra:
            trainer.set_groups(trainer.mixer_ext_groups(d_base=width // 2))
        prepared = ham.prepare(trainer, profile, BUDGET, arena=arena)
        need(identify(SimpleNamespace(_prepared=prepared)) == anchor["program"], "program mismatch")
        pools.append((tids, prepared))
    return pools, native.NativeAdamW(**case["optimizer"])


def run(pools, optimizer, case):
    import ham_bench

    def sample(rng):
        x = array(
            "I",
            (
                rng.randrange(case["spec"]["vocab_size"])
                for _ in range(case["shape"][0] * case["shape"][1] + 1)
            ),
        )
        return x[:-1], x[1:]

    def train(program, jobs, resident):
        return tuple(program.run(x, y, resident=resident, optimizer=optimizer)[0] for x, y in jobs)

    out = {"prefix": []}
    for i, old in enumerate(case["calibration"]):
        if i in (0, 1):
            rng = random.Random(17 if not i else 29)
        jobs = (sample(rng),)
        states = []
        for _, program in pools:
            event = train(program, jobs, False)[0]
            states.append(ham_bench.state(program.trainer, event).hex())
        need(states == [old["states"]["pack"]] * len(pools), "Phase 3 prefix")
        out["prefix"].append(states)

    order_rng = random.Random(4117)

    def trial(i, warm, block):
        order = list(ARMS)
        order_rng.shuffle(order)
        runs = {}
        for arm in order:
            number = (ARMS.index(arm) + i) % len(pools)
            tids, program = pools[number]
            target = pair(arm)
            resident = arm.endswith("-resident")
            with fixed(tids, target):
                # A sleeping worker can still report its previous CPU
                # immediately after a mask change. Wake it on an untimed
                # matched update and require both CPU observations.
                first = train(program, warm, resident)
                before = observed(tids, target)
                start = clock()
                events = train(program, block, resident)
                elapsed = clock() - start
                after = observed(tids, target)
            runs[arm] = dict(
                pool=number,
                ns=elapsed,
                before=before,
                after=after,
                restored=affinity(tids),
                step=events[-1]["step"],
                state=ham_bench.state(program.trainer, events[-1]).hex(),
                events=sha256(
                    json.dumps(first + events, allow_nan=False, sort_keys=True).encode()
                ).hexdigest(),
            )
        for key in ("state", "events", "step"):
            need(len({obs[key] for obs in runs.values()}) == 1, "training drift")
        return dict(order=order, runs=runs)

    for stage, rounds in ROUNDS.items():
        data_rng = random.Random(4201 if stage == "calibration" else 9199)
        rows = out[stage] = []
        for i in range(rounds):
            warm = (sample(data_rng),)
            block = tuple(sample(data_rng) for _ in range(STEPS))
            rows.append(trial(i, warm, block))
        if stage == "calibration":
            out["choice"] = select(rows)
    if case["hybrid"]:
        from itertools import cycle, islice

        data_rng = random.Random(15213)
        rows = out["profiles"] = []
        for i, (code, raw) in enumerate(profile_streams().items()):
            octets = cycle(raw)
            jobs = []
            for _ in range(4):
                x = array("I", islice(octets, 129))
                jobs.append((x[:-1], x[1:]))
            row = trial(i, (sample(data_rng),), tuple(jobs))
            rows.append(dict(row, code=code, digest=sha256(raw).hexdigest()))
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hybrid", type=Path)
    parser.add_argument("scratch", type=Path)
    parser.add_argument("--stage", choices=INDEX)
    args = parser.parse_args()
    if args.stage is None:
        for key in INDEX:
            subprocess.run(
                [sys.executable, "-I", "-B", __file__, *sys.argv[1:], "--stage", key], check=True
            )
        return
    key = args.stage
    checkout = args.hybrid.resolve() if key == "877" else Path.cwd()
    sys.path[:0] = [str(checkout), str(Path.cwd()), str(P2)]
    from bcir.hosted.models import native
    from database.tools.intel_driver.phase2 import ham
    from database.tools.intel_driver.phase3.layout import topology
    import ham_bench
    import ham_check

    need(native._ROOT == checkout and hasattr(native, "Hybrid") == (key == "877"), "wrong ABI")
    if key == "877":
        need(
            ham_bench.checked("git", "rev-parse", "HEAD", cwd=checkout) == ham_bench.MERGE
            and not ham_bench.checked(
                "git", "status", "--porcelain", "--", "bcir", "runtime", cwd=checkout
            ),
            "expected clean #877",
        )
    profile = ham_check.profile()
    need(profile.topology == ham.probe(), "different Phase 2 HAM profile")
    machine = topology()
    need([core.cpu for core in machine] == [0, 1, 2], "guest CPUs")
    l2 = [next(c.shared for c in core.caches if c.level == 2) for core in machine]
    need(l2 == ["0-1", "0-1", "2"], "guest L2 groups")
    parent = (HERE / f"{key}.json").read_bytes()
    previous = (P3 / f"{key}.json").read_bytes()
    doc = json.loads(parent)
    need(doc["parent"] == sha256(previous).hexdigest(), "historical input")
    anchor = doc["cases"][INDEX[key]]
    case = json.loads(previous)["cases"][INDEX[key]]
    lib = args.scratch.resolve() / key / "bcir_decoder_pack.so"
    if not lib.exists():
        lib = native.NativeDecoder.build(lib.parent, cc="gcc", pack=True)
    digest = sha256(lib.read_bytes()).hexdigest()
    need(digest == doc["library_sha256"], "use the exact Phase 4 library")
    print(key, anchor["shape"], "begin", flush=True)
    with ExitStack() as stack:
        pools, optimizer = prepare(stack, case, anchor, profile, lib)
        result = run(pools, optimizer, case)
    need(topology() == machine, "end topology")
    result.update(
        parent=sha256(parent).hexdigest(),
        library_sha256=digest,
        shape=anchor["shape"],
        program=anchor["program"],
        topology=[asdict(c) for c in machine],
    )
    (HERE / f"affinity-{key}.json").write_text(
        json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8"
    )
    print(key, result["choice"], "done", flush=True)


if __name__ == "__main__":
    main()
