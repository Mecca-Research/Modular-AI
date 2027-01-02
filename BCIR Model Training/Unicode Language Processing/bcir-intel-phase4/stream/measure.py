"""From BCIR, python -I -B measure.py CLEAN_CHECKOUT_877 SCRATCH."""

import argparse
import csv
import json
import os
import random
import subprocess
import sys
from array import array
from contextlib import ExitStack
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from time import perf_counter_ns as clock
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
P3 = HERE.parents[1] / "bcir-intel-phase3" / "stream"
P2 = HERE.parents[1] / "bcir-intel-phase2"
TASK = Path("/proc/self/task")
HORIZONS = (1, 4, 16, 32)
ROUNDS = 6
BUDGET = 1 << 20


def profile_streams():
    """Same Phase 3 questions as platforms.py, as raw octets for vocab 512."""

    def load(filename):
        with (P3.parent / "comprehension" / filename).open(encoding="utf-8") as source:
            return {row["profile"]: row for row in csv.DictReader(source, delimiter="\t")}

    names = load("names.tsv")
    frames = load("lessons.tsv")
    if len(names) != 24 or names.keys() != frames.keys():
        raise ValueError("missing prompts")
    return {
        code: (
            " ".join(
                frames[code]["frame"].replace("«A»", row["name"]).replace("«P»", row[key])
                for key in ("old", "new")
            )
            + "\n"
        ).encode("utf-8")
        for code, row in names.items()
    }


def workers(tids):
    # proc_pid_stat(5), field 39. Only the last CPU, not a residency history.
    return [int((TASK / t / "stat").read_text().rsplit(")", 1)[1].split()[36]) for t in tids]


def prices(rows):
    return tuple(
        tuple(
            tuple(
                next(r["ns"][arm] for r in rows[i : i + 2] if r["pool"][arm] == p)
                for arm in ("pack", "resident")
            )
            for i in range(0, ROUNDS, 2)
        )
        for p in range(2)
    )


def identify(w):
    p = w._prepared
    return {
        "pack_sha256": sha256(p.pack).hexdigest(),
        "plan_sha256": sha256(p.plan).hexdigest(),
        "words_sha256": sha256(p._program).hexdigest(),
        "artifact": p.artifact.workload_digest,
    }


def evaluate(stack, case, profile, lib, digest):
    from bcir.frontends.models.decode import DecoderSpec
    from bcir.hosted.models import native, native_pack
    from database.tools.intel_driver.phase3 import stream as previous
    from database.tools.intel_driver.phase4 import stream as current
    import ham_bench

    batch, length, width, threads = case["shape"]
    spec = DecoderSpec(**case["spec"])
    opts = dict(batch_size=batch, context_length=length, threads=threads, contract="v1", seed=1729)
    extra = {}
    if case["hybrid"]:
        h = case["hybrid"]
        extra["hybrid"] = native.Hybrid(**dict(h, mixers=tuple(h["mixers"])))
    optimizer = native.NativeAdamW(**case["optimizer"])
    revisions = case["epoch"]
    epoch = previous.Epoch(**dict(revisions, resources=tuple(map(tuple, revisions["resources"]))))
    stub = native.NativeDecoder(lib, spec, **opts, **extra, transient=(16, 16))
    try:
        decisions = stub.program_decisions(steps=1)
    finally:
        stub.close()
    tp = native_pack.training_pack(spec, batch, length, **decisions, **extra)

    def make(transient):
        trainer = native.NativeDecoder(lib, spec, **opts, **extra, transient=transient)
        stack.callback(trainer.close)
        if extra:
            trainer.set_groups(trainer.mixer_ext_groups(d_base=width // 2))
        return trainer

    # Same timing boundary for both arms. Exclude common trainer allocation,
    # seed initialization, provisional pack and native compilation.
    t = clock()
    old = native_pack.place_by_lifetime(tp)
    sizing = clock() - t
    baseline = make((old.floats, 0))
    t = clock()
    prior = previous.Window(baseline, profile, BUDGET, epoch, optimizer)
    lowering = clock() - t
    baseline.close()
    ids = identify(prior)
    if any(v != case["setup"]["pack"][k] for k, v in ids.items()):
        raise ValueError("Phase 3 program drift")
    t = clock()
    arena = current.plan(tp)
    planning = clock() - t
    if arena.placements != old.placements or arena.bound != old.bound:
        raise ValueError("placement differs from pinned program")

    def bind(trainer):
        return current.Window(
            trainer, profile, BUDGET, epoch, optimizer, arena=arena, binary=digest
        )

    windows, timings, tasks = [], [], []
    for _ in range(2):
        before = set(os.listdir(TASK))
        trainer = make(arena.transient)
        tasks.append([str(os.getpid()), *sorted(set(os.listdir(TASK)) - before)])
        t = clock()
        w = bind(trainer)
        timings.append(clock() - t)
        if identify(w) != ids or (windows and w.scope != windows[0].scope):
            raise ValueError("different lowered program or scope")
        windows.append(w)
    data = dict(
        shape=case["shape"],
        program=ids,
        extent=arena.extent,
        bound=arena.bound,
        charged=arena.charged,
        gap=arena.gap,
        expansions=arena.expansions,
        old_sizing_ns=sizing,
        old_lowering_ns=lowering,
        new_sizing_ns=planning,
        new_lowering_ns=timings,
        prefix=[],
        dev={},
        test={},
    )
    # Reproduce the nine archived states before starting the fresh paired runs.
    scope = windows[0].scope
    rng = random.Random(451)
    force = SimpleNamespace(use=lambda scope, count: True)
    p3 = previous.Price(
        scope,
        tuple(
            (r["ns"]["pack"], r["ns"]["resident"], r["verification_ns"])
            for r in case["calibration"]
        ),
    )
    if p3.minimum != case["minimum"]:
        raise ValueError("Phase 3 price mismatch")

    def update(stream, n, start, arms):
        jobs = []
        if isinstance(stream, bytes):
            from itertools import cycle, islice

            octets = cycle(stream)
        for _ in range(n):
            seq = array(
                "I",
                islice(octets, batch * length + 1)
                if isinstance(stream, bytes)
                else (stream.randrange(spec.vocab_size) for _ in range(batch * length + 1)),
            )
            jobs.append((seq[:-1], seq[1:]))
        jobs = tuple(jobs)
        pool = {name: (start + i) % 2 for i, name in enumerate(arms)}
        order = list(arms)
        rng.shuffle(order)
        ns, cpus, traces, states = {}, {}, {}, {}
        for name in order:
            idx = pool[name]
            active = windows[idx]
            t = clock()
            events = active.train(jobs, epoch, optimizer, arms[name])
            ns[name] = clock() - t
            cpus[name] = workers(tasks[idx])
            traces[name] = sha256(
                json.dumps(events, allow_nan=False, sort_keys=True).encode()
            ).hexdigest()
            states[name] = ham_bench.state(active._prepared.trainer, events[-1]).hex()
        if len(set(states.values())) != 1 or len(set(traces.values())) != 1:
            raise ValueError("native state or event disagreement")
        return dict(
            order=order,
            pool=pool,
            ns=ns,
            cpus=cpus,
            traces=traces,
            states=states,
            step=events[-1]["step"],
        )

    for i, reference in enumerate(case["calibration"]):
        if i in (0, 1):
            stream = random.Random(17 if not i else 29)
        row = update(stream, 1, i, dict(pack=None, resident=force))
        if (
            row["states"]["pack"] != reference["states"]["pack"]
            or row["traces"]["pack"] != reference["events"]["pack"]
        ):
            raise ValueError("Phase 3 prefix mismatch")
        data["prefix"].append(row)

    policies = {}
    for n in HORIZONS:
        dev = random.Random(227 + n)
        rows = [update(dev, n, i, dict(pack=None, resident=force)) for i in range(ROUNDS)]
        policies[n] = current.Cost(scope, n, prices(rows))
        data["dev"][n] = dict(rows=rows, phase3=p3.use(scope, n), phase4=policies[n].resident)
    for n in HORIZONS:
        test = random.Random(1049 + n)
        data["test"][n] = [
            update(test, n, i, dict(phase3=p3, phase4=policies[n])) for i in range(ROUNDS)
        ]

    if width == 96:
        data["profiles"] = {
            code: dict(
                digest=sha256(raw).hexdigest(),
                row=update(raw, 4, i, dict(phase3=p3, phase4=policies[4])),
            )
            for i, (code, raw) in enumerate(profile_streams().items())
        }
        # Exercise separate invalidations and full relowering on this exact
        # wide workload including ABI 6 optimizer group membership.
        data["invalidation"] = {}
        trainer = w._prepared.trainer
        for key in ["resources", "placement", "optimizer", "weight"] + (
            ["groups"] if extra else []
        ):
            rev = replace(epoch, resources=((1, 9, 9), (2, 1, 2))) if key == "resources" else epoch
            if key == "placement":
                rev = replace(epoch, placement=epoch.placement + 1)
            opt = replace(optimizer, lr=0.02) if key == "optimizer" else optimizer
            if key == "weight":
                old_weight = trainer.buffers["weights"][0]
                trainer.buffers["weights"][0] += 0.25
            if key == "groups":
                trainer.set_groups(trainer.mixer_ext_groups(d_base=width))
            t = clock()
            try:
                w.verify(rev, opt)
            except previous.StaleProgram:
                latency = clock() - t
            else:
                raise ValueError("stale wide window")
            if w.valid:
                raise ValueError("failed to invalidate")
            if key == "groups":
                trainer.set_groups(trainer.mixer_ext_groups(d_base=width // 2))
            if key == "weight":
                trainer.buffers["weights"][0] = old_weight
            t = clock()
            w = bind(trainer)
            data["invalidation"][key] = dict(reject_ns=latency, rebuild_ns=clock() - t)
            if identify(w) != ids:
                raise ValueError("failed to restore wide program")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hybrid", type=Path)
    parser.add_argument("scratch", type=Path)
    parser.add_argument("--stage", choices=("main", "877"))
    parser.add_argument(
        "--reuse", action="store_true", help="use Phase 3 libraries after digest check"
    )
    args = parser.parse_args()
    if not args.stage:
        for stage in ("main", "877"):
            subprocess.run(
                [sys.executable, "-I", "-B", __file__, *sys.argv[1:], "--stage", stage], check=True
            )
        return
    checkout = args.hybrid.resolve() if args.stage == "877" else Path.cwd()
    sys.path[:0] = [str(checkout), str(Path.cwd()), str(P2)]
    from bcir.hosted.models import native
    from database.tools.intel_driver.phase2 import ham
    import ham_bench
    import ham_check

    if native._ROOT != checkout or hasattr(native, "Hybrid") != (args.stage == "877"):
        raise ValueError("incorrect ABI")
    if args.stage == "877" and (
        ham_bench.checked("git", "rev-parse", "HEAD", cwd=checkout) != ham_bench.MERGE
        or ham_bench.checked("git", "status", "--porcelain", "--", "bcir", "runtime", cwd=checkout)
    ):
        raise ValueError("expected clean #877")
    profile = ham_check.profile()
    if profile.topology != ham.probe():
        raise ValueError("different guest profile")
    name = args.stage + ".json"
    archive = json.loads((P3 / name).read_bytes())
    path = args.scratch.resolve() / args.stage
    if args.reuse:
        lib = path / "bcir_decoder_pack.so"
        if sha256(lib.read_bytes()).hexdigest() != archive["library_sha256"]:
            raise ValueError("wrong Phase 3 library")
    else:
        lib = native.NativeDecoder.build(path, cc="gcc", pack=True)
    digest = sha256(lib.read_bytes()).digest()
    cases = []
    for case in archive["cases"]:
        print(args.stage, case["shape"], flush=True)
        with ExitStack() as stack:
            cases.append(evaluate(stack, case, profile, lib, digest))
    result = dict(
        cases=cases,
        library_sha256=digest.hex(),
        parent=sha256((P3 / name).read_bytes()).hexdigest(),
    )
    (HERE / name).write_text(
        json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
