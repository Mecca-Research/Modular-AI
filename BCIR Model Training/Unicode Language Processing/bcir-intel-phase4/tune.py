"""Calibrate KERN_20 on a training-only development window and freeze both compilers."""

from dataclasses import asdict
from pathlib import Path
import hashlib
import json
import os
import random
import subprocess
import sys
import time
from statistics import median

import numpy as np

import native
from native import CPU, Engine, placement, prev, require, spec
import stage1_bcir_vs_jax_train as tr
from pitch import code
from database.tools.intel_driver.phase4 import tiles

HERE = Path(__file__).resolve().parent
LOCK = prev.read(native.ROOT / "calibration.json")
STAGES = native.OPS[:-1]


def name(v):
    return f"{v.compiler}-u{v.unroll}-p{v.panel}"


def variants(c):
    return sorted(
        set(tiles.candidates(c, 3) + tiles.candidates(c, 2)), key=lambda v: (v.panel, v.unroll)
    )


def compile_all(l1, work):
    from bcir.toolchain import unit_options

    prev.verify(l1)
    native.build(l1, work)
    objs = [l1 / (k + ".o") for k in ("bcir_asm_avx2", "bcir_tensor", "bcir_decoder_train")]
    objs.extend(work / (k + ".o") for k in ("profile", "native", "route"))
    for c in LOCK["compilers"]:
        base = Engine(work, c)
        print(c, base.digest, flush=True)
        require([base.compiler, base.digest] == LOCK["compilers"][c], "Phase 3 binary drift")
        for v in variants(c):
            target = work / name(v)
            target.mkdir(exist_ok=True)
            src = "bcir_intel_tiles.c"
            obj = target / "tiles.o"
            subprocess.run(
                [
                    c,
                    "-std=gnu11",
                    "-fPIC",
                    *(["-fp-model=precise"] if c == "icx" else []),
                    *unit_options([src], "gcc"),
                    *v.options,
                    "-c",
                    Path("runtime/c") / src,
                    "-o",
                    obj,
                ],
                check=True,
            )
            subprocess.run(
                [
                    c,
                    "-shared",
                    "-Wl,-z,defs",
                    *["-Wl,--wrap=bcir_asm_avx2_" + w for w in native.WRAPS],
                    *objs,
                    obj,
                    work / (c + "-projection.o"),
                    "-lm",
                    "-pthread",
                    "-o",
                    target / (c + ".so"),
                ],
                check=True,
            )


def controller(work, arm, hardware):
    c = "icx" if arm == "icx" else "gcc"
    if arm == "phase3":
        e = Engine(work, c)
        require([e.compiler, e.digest] == LOCK["compilers"][c], "stale control")
        route = LOCK["choices"][c]
    else:
        plan = prev.read(HERE / "calibration.json")
        host, cores = hardware
        require(
            plan["host"] == json.loads(json.dumps(asdict(host)))
            and plan["cores"] == json.loads(json.dumps([asdict(core) for core in cores])),
            "host drift",
        )
        trial = plan["experiment"][c]
        e = Engine(work / trial["path"], c)
        require(
            e.digest == trial["binary"] and e.compiler == trial["compiler"],
            "stale experimental binary",
        )
        route = trial["route"]
    e.reset(route)
    return e, route


def calibrate(l1, work):
    host, cores = native.hardware()
    data = prev.verify(l1)
    x, y = tr.load_u16_shard(data / "train.bin", 8, 256, 3971)
    read = native.observer(work)
    engines = {}
    plans = {}
    bins = {}
    for c in LOCK["compilers"]:
        for v in variants(c):
            key = name(v)
            engine = engines[key] = Engine(work / key, c)
            bins[key] = dict(
                variant=asdict(v),
                binary=engine.digest,
                compiler=engine.compiler,
                code=code(work / key / "tiles.o"),
                panel=v.transpose(3, 448, cores[0].caches[0]),
            )
            for t in (2, 3):
                if v.pressure(t) >= 0:
                    plans[f"{key}-{t}"] = (key, t, dict.fromkeys(STAGES, t))
            if v.panel and v.pressure(3) >= 0:
                plans[key + "-mixed"] = (key, 3, LOCK["choices"]["gcc"])
        plans[c] = (name(tiles.Variant(c, 4, 0)), 3, LOCK["choices"][c])
        require(engines[plans[c][0]].digest == LOCK["compilers"][c][1], "calibration parent")

    rows = []
    rng = random.Random(417)
    proof = None
    for rep in range(10):
        order = list(plans)
        rng.shuffle(order)
        if rep == 0:
            order.remove("gcc")
            order.insert(0, "gcc")
        for key in order:
            label, t, route = plans[key]
            e = engines[label]
            with placement._mask(CPU), tr.AmixModel(e.lib, spec(3971)) as m:
                require(
                    sorted(
                        sorted(os.sched_getaffinity(int(p.name)))
                        for p in Path("/proc/self/task").iterdir()
                    )
                    == [[0], [2]],
                    "calibration placement",
                )
                e.reset(route)
                start = time.perf_counter_ns()
                loss = m.loss_backward(x, y)
                mid = time.perf_counter_ns()
                # Hash outside both timing regions. Each trial starts at identical weights.
                buf = np.ctypeslib.as_array(read.phase2_gradient(m.ptr), shape=(m.n_params,))
                grad = hashlib.sha256(buf.tobytes()).hexdigest()
                opt = time.perf_counter_ns()
                norm = m.opt_step(0.0001, beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1)
                duration = mid - start + (time.perf_counter_ns() - opt)
                got = [loss, norm, grad, hashlib.sha256(m.weights_view().tobytes()).hexdigest()]
                if proof is None:
                    proof = got
                require(got == proof and all(e.stages(True).values()), "nonidentical update " + key)
                rows.append(dict(rep=rep, key=key, ns=duration, stages=e.stages()))
        print("block", rep, flush=True)

    def samples(k):
        return tuple(r["ns"] for r in rows if r["key"] == k and r["rep"])

    experiments = {}
    winners = {}
    for c in LOCK["compilers"]:
        trials = {}
        base = None
        for key, (label, t, route) in plans.items():
            if not key.startswith(c):
                continue
            obs = tiles.Observation(
                tiles.Variant(**bins[label]["variant"]),
                native.scope(engines[label], "training", 3, host, cores),
                samples(key),
                True,
                tuple(route[k] for k in STAGES),
            )
            if key == c:
                base = obs
            else:
                trials[key] = obs
        eligible = []
        for k, obs in trials.items():
            if tiles.select(base, [obs]) is obs:
                eligible.append(k)
        winners[c] = min(eligible, key=lambda k: median(samples(k)), default=c)
        # Even when no trial passes promotion, exercise the best challenger
        # on the unseen trajectories, labeling it experimental.
        best = min(eligible or list(trials), key=lambda k: median(samples(k)))
        path, t, route = plans[best]
        experiments[c] = dict(
            key=best,
            path=path,
            route=route,
            tier=t,
            binary=bins[path]["binary"],
            compiler=bins[path]["compiler"],
            admissible=bool(eligible),
        )
        print(c, winners[c], best, median(samples(c)), median(samples(best)), flush=True)
    prev.write(
        HERE / "calibration.json",
        dict(
            rows=rows,
            binaries=bins,
            plans=plans,
            proof=proof,
            experiment=experiments,
            winners=winners,
            host=asdict(host),
            cores=[asdict(x) for x in cores],
        ),
    )


if __name__ == "__main__":
    command, l1, work = sys.argv[1:]
    {"build": compile_all, "calibrate": calibrate}[command](Path(l1), Path(work))
