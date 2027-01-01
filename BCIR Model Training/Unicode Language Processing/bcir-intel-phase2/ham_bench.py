"""Linux Intel lab, run from BCIR. See HAM.md for source pins and methodology."""

import argparse
import csv
import hashlib
import json
import random
import shutil
import subprocess
import sys
from array import array
from collections import Counter, defaultdict
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path
from statistics import median
from time import perf_counter_ns

HERE = Path(__file__).resolve().parent
ROOT = Path.cwd()
MERGE = "f1837a8f8a42dadd560ef1e6811d1b38b1808ea4"
BUDGET = 1 << 20


def sha(data):
    return hashlib.sha256(data).hexdigest()


def save(path, data):
    path.write_text(
        json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )


def checked(*args, **kwargs):
    return subprocess.check_output(args, text=True, **kwargs).strip()


def samples(ham):
    values = defaultdict(list)
    with (HERE / "ham_samples.csv").open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            values[row["pattern"], int(row["footprint"]), row["kernel"]].append(
                round(float(row["median_ps"]))
            )
    return tuple(ham.Sample(*key, tuple(ps)) for key, ps in sorted(values.items()))


def measure(ham, topology, work):
    directory = work / "silicon"
    source = ROOT / "tools/silicon/ham_isa_bench"
    shutil.copytree(
        source, directory, dirs_exist_ok=True, ignore=shutil.ignore_patterns("*.o", "hambench")
    )
    subprocess.run(["sh", "build.sh"], cwd=directory, check=True)
    exe = directory / "probe"
    subprocess.run(
        [
            "gcc",
            "-O2",
            "-fno-strict-aliasing",
            "-march=x86-64",
            "-mtune=generic",
            "-I.",
            *(["-DHAM_SMALL_L2"] if topology.points[1] == 128 << 10 else []),
            HERE / "ham_probe.c",
            *sorted(directory.glob("kern_*.o")),
            "-lpthread",
            "-lm",
            "-o",
            exe,
        ],
        cwd=directory,
        check=True,
    )
    core = topology.host.allowed[0]
    path = work / "ham_samples.csv"
    with path.open("w", encoding="utf-8", newline="") as log:
        subprocess.run(["taskset", "-c", str(core), exe], stdout=log, check=True)
    if ham.probe() != topology:
        raise ValueError("host changed during sampling")
    shutil.copyfile(path, HERE / path.name)
    profile = ham.Profile(topology, samples(ham))
    target = profile.target()
    picks = [
        profile.pick(pattern, size)
        for pattern, size in sorted({(s.pattern, s.footprint) for s in profile.samples})
    ]
    inventory = {
        "topology": asdict(topology),
        "probe_points": list(topology.points),
        "probe_cpu": core,
        "compiler": checked("gcc", "--version").splitlines()[0],
        "probe_sha256": sha(exe.read_bytes()),
        "tools_sha256": {
            p.name: sha(p.read_bytes())
            for p in sorted(source.iterdir())
            if p.suffix in {".c", ".h", ".sh"}
        },
        "sample_sha256": sha(path.read_bytes()),
        "gather_penalty": target.gather_penalty,
        "target": target.name,
        "tiers": [asdict(t) for t in target.mem.tiers[:4]],
        "program_bank": asdict(profile.hardware(BUDGET).banks[0]),
        "choices": [asdict(row) for row in picks],
        "layout": {
            str(size): profile.head_layout(footprint=size, heads=8, head_bytes=64)
            for size in sorted({s.footprint for s in profile.samples})
        },
    }
    save(HERE / "ham_profile.json", inventory)
    print("HAM", topology, target.name, inventory["layout"], flush=True)


def state(trainer, event):
    digest = hashlib.sha256()
    for name in ("weights", "gradients", "moment1", "moment2"):
        digest.update(trainer.buffers[name])
    digest.update(
        array(
            "d",
            (
                event["loss"],
                event["grad_norm"],
                trainer.state.beta1_power,
                trainer.state.beta2_power,
            ),
        )
    )
    digest.update(int(event["step"]).to_bytes(8, "little"))
    return digest.digest()


def label(route):
    return f"{route.workers}-{'resident' if route.resident else 'pack'}"


def trial(profile, lib, hybrid, full, ham):
    from bcir.frontends.models.decode import DecoderSpec
    from bcir.hosted.models import native, native_pack
    from bcir.hosted.models.native_launch import RECORD_WORDS

    # Public #877 coincidence check and a larger six-layer MWMG topology.
    if full:
        v, d, h, kv, layers, ff, batch, time = 512, 96, 6, 2, 6, 192, 2, 64
        mixers = ("mpk", "wedge", "mpk", "gqa", "mpk", "wedge")
    else:
        v, d, h, kv, layers, ff, batch, time = 64, 32, 2, 1, 3, 48, 2, 16
        mixers = ("mpk", "wedge", "gqa")
    spec = DecoderSpec(
        vocab_size=v,
        d_model=d,
        n_heads=h,
        n_layers=layers,
        d_ff=ff,
        rope_base=10000.0,
        activation="silu_gate",
        n_kv_heads=kv,
        tied_embeddings=False,
        rms_norm_eps=1e-5,
    )
    extra = (
        {"hybrid": native.Hybrid(mixers, states=4, rank=8 if full else 5, chunk=4)}
        if hybrid
        else {}
    )
    opt = native.NativeAdamW(lr=0.001, weight_decay=0.1)
    config = {
        "spec": asdict(spec),
        "batch": batch,
        "time": time,
        "hybrid": asdict(extra["hybrid"]) if hybrid else None,
        "contract": "v1",
        "optimizer": asdict(opt),
        "groups_d_base": d // 2 if hybrid else None,
        "library_sha256": sha(lib.read_bytes()),
        "seed": 1729,
    }
    key = sha(json.dumps(config, sort_keys=True).encode())
    opts = dict(batch_size=batch, context_length=time, contract="v1", seed=1729)
    programs, structures = {}, {}
    with ExitStack() as stack:
        for route in ham.ROUTES:
            before = perf_counter_ns()
            stub = native.NativeDecoder(
                lib, spec, **opts, threads=route.workers, transient=(16, 16), **extra
            )
            try:
                decisions = stub.program_decisions(steps=1)
            finally:
                stub.close()
            tp = native_pack.training_pack(spec, batch, time, **decisions, **extra)
            placed = native_pack.place_by_lifetime(tp)
            trainer = native.NativeDecoder(
                lib, spec, **opts, threads=route.workers, transient=(placed.floats, 0), **extra
            )
            stack.callback(trainer.close)
            groups = trainer.mixer_ext_groups(d_base=d // 2) if hybrid else []
            if groups:
                trainer.set_groups(groups)
            program = ham.prepare(trainer, profile, BUDGET)
            startup = perf_counter_ns() - before
            kinds = Counter(program._program[::RECORD_WORDS])
            if hybrid and not all(kinds[k] for k in range(25, 31)):
                raise ValueError("missing ABI 6 records")
            structures[label(route)] = {
                "setup_ns": startup,
                "parameters": trainer.state.plan.parameters,
                "transient_floats": placed.floats,
                "memory_bytes": trainer.memory_bytes,
                "instance_masks": trainer.instance_families(),
                "groups": len(groups),
                "record_kinds": dict(kinds),
                "phases": len(tp.module.phases),
                "pack_bytes": len(program.pack),
                "plan_bytes": len(program.plan),
                "program_bytes": len(program._program) * 8,
                "pack_sha256": sha(program.pack),
                "plan_sha256": sha(program.plan),
                "words_sha256": sha(program._program),
                "ham_workload_sha256": program.artifact.workload_digest,
                "ham_streampack_sha256": program.artifact.streampack_sha256,
                "ham_transfer_bytes": program.artifact.wire_transfer_bytes,
            }
            programs[route] = program

        streams = {
            "parity": random.Random(17),
            "calibrate": random.Random(29),
            "evaluate": random.Random(41),
        }
        rows, training = [], []
        for phase, repeats in (("parity", 1), ("calibrate", 8), ("evaluate", 12)):
            if phase == "evaluate":
                decision = ham.choose(key, profile.topology, training)
                selected = decision.resolve(key)
            for step in range(repeats):
                sequence = array(
                    "I", (streams[phase].randrange(v) for _ in range(batch * time + 1))
                )
                toks, targets = sequence[:-1], sequence[1:]
                shift = step % len(ham.ROUTES)
                routes = ham.ROUTES[shift:] + ham.ROUTES[:shift]
                run = {}
                events = {}
                for route in routes:
                    p = programs[route]
                    start = perf_counter_ns()
                    (event,) = p.run(toks, targets, resident=route.resident, optimizer=opt)
                    elapsed = perf_counter_ns() - start
                    run[route] = (elapsed, state(p.trainer, event))
                    events[route] = event
                if len({value[1] for value in run.values()}) != 1:
                    raise ValueError(f"trajectory mismatch {phase} {step}")
                if phase == "calibrate":
                    training.append(run)
                rows.append(
                    {
                        "phase": phase,
                        "order": [label(r) for r in routes],
                        "ns": {label(r): run[r][0] for r in routes},
                        "state_sha256": {label(r): run[r][1].hex() for r in routes},
                        **events[routes[0]],
                    }
                )
        evals = [r["ns"] for r in rows if r["phase"] == "evaluate"]
        baseline, chosen = label(ham.Route()), label(selected)
        factor = median(row[baseline] / row[chosen] for row in evals)
        print(
            "native", "877" if hybrid else "main", batch, time, chosen, round(factor, 3), flush=True
        )
        return {
            "config": config,
            "operation": key,
            "structures": structures,
            "rows": rows,
            "route": chosen,
            "paired_median_gain": factor,
        }


def native_run(ham, host, checkout, work, branch):
    from bcir.hosted.models import native

    if native._ROOT != checkout or hasattr(native, "Hybrid") != branch:
        raise ValueError("wrong native source or ABI")
    inventory = json.loads((HERE / "ham_profile.json").read_text(encoding="utf-8"))
    if (
        json.loads(json.dumps(asdict(host))) != inventory["topology"]
        or sha((HERE / "ham_samples.csv").read_bytes()) != inventory["sample_sha256"]
    ):
        raise ValueError("HAM sample or host changed")
    profile = ham.Profile(host, samples(ham))
    name = "877" if branch else "main"
    lib = native.NativeDecoder.build(work / name, cc="gcc", pack=True)
    results = {
        "source": MERGE if branch else "main",
        "unit_sha256": {
            u: sha((native._C / u).read_bytes()) for u in (*native._UNITS, *native._PACK_UNITS)
        },
        "cases": [trial(profile, lib, branch, full, ham) for full in (False, True)],
    }
    save(HERE / f"ham_native_{name}.json", results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hybrid", type=Path)
    parser.add_argument("work", type=Path)
    parser.add_argument("--stage", choices=("all", "probe", "main", "877"), default="all")
    args = parser.parse_args()
    branch = args.stage == "877"
    checkout = args.hybrid.resolve() if branch else ROOT
    sys.path[:0] = [str(checkout), str(ROOT)]
    if branch:
        if checked("git", "rev-parse", "HEAD", cwd=checkout) != MERGE or checked(
            "git", "status", "--porcelain", "--", "bcir", "runtime", cwd=checkout
        ):
            raise ValueError("use a clean checkout of the #877 merge")
    from database.tools.intel_driver.phase2 import ham

    host = ham.probe()
    if host is None:
        raise SystemExit("Intel Linux two-worker topology and probe dimensions required")
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    if args.stage in {"all", "probe"}:
        measure(ham, host, work)
    if args.stage == "all":
        for stage in ("main", "877"):
            subprocess.run(
                [sys.executable, "-I", "-B", __file__, args.hybrid, work, "--stage", stage],
                check=True,
            )
    elif args.stage != "probe":
        native_run(ham, host, checkout, work, branch)


if __name__ == "__main__":
    main()
