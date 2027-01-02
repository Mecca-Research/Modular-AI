"""Replay B0 training on an independent x86-64 Linux CPU. No Intel SDK needed.

The frozen Phase 3 plan is an explicit experimental arm here. It must not
become a dispatch default on the new host. An AVX2-only guest tests tier 1.
"""

from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path.cwd()))
from native import HERE, ROOT, build, layout, spec, placement, prev, require, Engine
import interference


def replay(work, pair, tier, seeds, limit=120):
    import numpy as np
    import stage1_bcir_vs_jax_train as tr
    from bcir.toolchain import unit_options

    sources = prev.read(prev.REF / "build.json")["runtime"]
    for name in sources:
        src = Path("runtime/c") / name
        require(prev.sha(src) == sources[name], "different runtime " + name)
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
                work / (src.stem + ".o"),
            ],
            check=True,
        )
    build(work, work, ("gcc",))
    e = Engine(work, "gcc", (1 << tier) | 1)
    locked = prev.read(ROOT / "calibration.json")
    choices = locked["choices"][locked["selected"]]
    if tier == 1:
        choices = {k: int(v > 0) for k, v in choices.items()}
    routes = {"v3": (0, {}), "phase2": (tier, {}), "phase3": (tier, choices)}
    order = [(seed, arm) for seed in seeds for arm in routes]
    random.Random(311).shuffle(order)
    panel = np.load(HERE / "b0-train.npz", allow_pickle=False)
    rates = tr.cosine_lrs(120, peak_lr=2.5e-3, warmup=20, min_ratio=0.1)
    seen, rows = {}, []
    for seed, arm in order:
        ref = prev.read(prev.ROOT / f"training/B0_GQA-{seed}-driver.json")
        window = panel[str(seed)]
        x, y = window[:, :256].astype("<u4"), window[:, 1:].astype("<u4")
        require(hashlib.sha256(x.tobytes() + y.tobytes()).hexdigest() == ref["windows"], "windows")
        path = work / "current.amixckpt"
        losses, norms, times = [], [], []
        forward, backward = routes[arm]
        with placement._mask(pair), tr.AmixModel(e.lib, spec(seed)) as m:
            masks = sorted(
                sorted(os.sched_getaffinity(int(p.name))) for p in Path("/proc/self/task").iterdir()
            )
            require(masks == [[x] for x in sorted(pair)], "independent replay placement")
            e.reset(backward, forward)
            for i, lr in enumerate(rates[:limit]):
                start = time.perf_counter_ns()
                loss = m.loss_backward(x[i * 8 : i * 8 + 8], y[i * 8 : i * 8 + 8])
                norm = m.opt_step(lr, beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1)
                times.append(time.perf_counter_ns() - start)
                losses.append(loss)
                norms.append(norm)
            m.save_checkpoint(path)
        proof = (prev.sha(path), losses, norms)
        require(seen.setdefault(seed, proof) == proof, "cross-route drift " + str(seed))
        historic = (ref["sha256"], ref["loss"], ref["gradient"])
        row = dict(
            seed=seed,
            arm=arm,
            sha256=proof[0],
            historic=proof == historic,
            masks=masks,
            ns=sum(times),
            tokens_per_sec=2048e9 * limit / sum(times),
        )
        rows.append(row)
        print("B0", seed, arm, round(row["tokens_per_sec"], 1), row["historic"], flush=True)
    return dict(compiler=e.compiler, binary=e.digest, routes=routes, rows=rows)


def run():
    host = interference.observed_host(True)
    cores = layout.topology()
    if not host or not {"fma", "f16c", "avx2"} <= set(host.flags) or len(host.allowed) < 2:
        return dict(skip="requires Intel AVX2, F16C, FMA and two logical CPUs")
    flags = [
        set(line.split(":", 1)[1].split())
        for line in Path("/proc/cpuinfo").read_text().splitlines()
        if line.startswith("flags")
    ]
    if not flags or not {"bmi1", "bmi2", "popcnt", "avx2", "fma", "f16c"} <= set.intersection(
        *flags
    ):
        return dict(skip="missing features for historical Haswell target")
    pair = layout.place(cores) or host.allowed[:2]
    tier = 3 if "avx512f" in host.flags and "avx512f" in set.intersection(*flags) else 1
    with tempfile.TemporaryDirectory() as temp:
        data = replay(Path(temp), pair, tier, prev.SEEDS)
    return dict(host=asdict(host), pair=pair, **data)


if __name__ == "__main__":
    print("PHASE3_B0 " + json.dumps(run(), separators=(",", ":")))
