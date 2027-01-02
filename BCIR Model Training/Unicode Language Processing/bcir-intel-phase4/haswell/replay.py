"""Hold the trainer fixed and swap the C runtime under the Phase 3/4 routes."""

import hashlib
import json
from pathlib import Path
import random
import subprocess
import sys
import time

import native
from native import CPU, placement, prev, require, spec
import numpy as np
import stage1_bcir_vs_jax_train as tr
from train4 import evaluate, masks
from bcir.toolchain import unit_options

OUT = Path(__file__).resolve().parent
UNITS = {
    "bcir_asm_avx2.c": "98be0bfba8be211d7769e3d80723772b3551186c066c789305bf2a6ff63ecd73",
    "bcir_asm_avx2.h": "883d8db6599e989749f155fda30dcbfc11d8417356074ad3b73b06ac6c6ad7bf",
    "bcir_tensor.c": "d74e97bb7649c16dcd2fc7fc74c57ec6598ca30266ed5423841dffff5040e405",
    "bcir_decoder_train.c": "12c8b76eaba94cf44c84e6a40cae81cd2a8f2e08511c559b1ec2d0fb32fa48c9",
}


def prepare(l1, base, work):
    sources = prev.read(prev.REF / "build.json")["runtime"]
    plan = prev.read(OUT.parent / "calibration.json")["experiment"]["gcc"]
    p3 = prev.read(native.ROOT / "calibration.json")["choices"]["gcc"]
    src = work / "src"
    for k, v in UNITS.items():
        require(prev.sha(src / k) == v, "runtime source " + k)
    for path in Path("runtime/c").glob("*.h"):
        if path.name not in UNITS:
            require(prev.sha(src / path.name) == prev.sha(path), "header " + path.name)
    objs = []
    for name in sources:
        obj = work / (Path(name).stem + ".o")
        subprocess.run(
            [
                "gcc",
                "-std=gnu11",
                "-fPIC",
                "-I",
                src,
                *unit_options(list(sources), "gcc"),
                "-c",
                src / name,
                "-o",
                obj,
            ],
            check=True,
        )
        objs.append(obj)
    engines = {}
    for arm, tile, route in (
        ("p3_905", base / "gcc-tiles.o", p3),
        ("p4_905", base / plan["path"] / "tiles.o", plan["route"]),
    ):
        dest = work / arm
        dest.mkdir(exist_ok=True)
        subprocess.run(
            [
                "gcc",
                "-shared",
                "-Wl,-z,defs",
                *["-Wl,--wrap=bcir_asm_avx2_" + n for n in native.WRAPS],
                *objs,
                base / "profile.o",
                base / "native.o",
                base / "route.o",
                tile,
                base / "gcc-projection.o",
                "-lm",
                "-pthread",
                "-o",
                dest / "gcc.so",
            ],
            check=True,
        )
        engines[arm] = (native.Engine(dest, "gcc"), route)
    old = native.Engine(base / plan["path"], "gcc")
    require(old.digest == plan["binary"], "frozen control")
    engines["p4_original"] = (old, plan["route"])
    return engines


def run(l1, base, work, limit=120):
    engines = prepare(l1, base, work)
    panel = np.load(native.HERE / "b0-train.npz", allow_pickle=False)
    rates = tr.cosine_lrs(120, peak_lr=2.5e-3, warmup=20, min_ratio=0.1)
    arms = list(engines)
    rng = random.Random(905)
    rng.shuffle(arms)
    for seed in (101, 202, 303) if limit == 120 else (101,):
        ref = prev.read(OUT.parent / f"training/gcc-{seed}.json")
        window = panel[str(seed)]
        x, y = window[:, :256].astype("<u4"), window[:, 1:].astype("<u4")
        require(hashlib.sha256(x.tobytes() + y.tobytes()).hexdigest() == ref["windows"], "window")
        arms = arms[1:] + arms[:1]
        for i, arm in enumerate(arms):
            engine, route = engines[arm]
            path = work / "current.amixckpt"
            times, losses, norms = [], [], []
            with placement._mask(CPU), tr.AmixModel(engine.lib, spec(seed)) as m:
                engine.reset(route)
                locked = masks()
                require(locked == [[0], [2]], "initial placement")
                for j, lr in enumerate(rates[:limit]):
                    sl = slice(j * 8, j * 8 + 8)
                    start = time.perf_counter_ns()
                    loss = m.loss_backward(x[sl], y[sl])
                    norm = m.opt_step(lr, beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1)
                    times.append(time.perf_counter_ns() - start)
                    losses.append(loss)
                    norms.append(norm)
                if limit != 120:
                    continue
                require(masks() == locked, "final placement")
                m.save_checkpoint(path)
            with placement._mask(CPU):
                scores, scripts = evaluate(l1, base, path, seed)
            data = dict(
                arm=arm,
                masks=locked,
                seed=seed,
                position=i,
                sha256=prev.sha(path),
                bytes=path.stat().st_size,
                ns=times,
                loss=losses,
                gradient=norms,
                eval=scores,
                scripts=scripts,
                compiler=engine.compiler,
                binary=engine.digest,
                windows=ref["windows"],
                route=route,
                calls=engine.stages(True),
            )
            print(
                arm,
                seed,
                round(245760e9 / sum(times), 2),
                losses[-1],
                data["sha256"] == ref["sha256"],
                flush=True,
            )
            dest = OUT / f"{arm}-{seed}.json"
            dest.write_text(json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n")
            if data["sha256"] != ref["sha256"]:
                path.replace(work / (dest.stem + ".amixckpt"))


if __name__ == "__main__":
    run(*map(Path, sys.argv[1:4]), *map(int, sys.argv[4:]))
