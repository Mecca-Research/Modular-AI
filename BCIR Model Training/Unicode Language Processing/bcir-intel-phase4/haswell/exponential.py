"""Two-by-two isolation of the first B0 update with the pre/post #905 vector exponential."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import numpy as np
from replay import native, prev, require, tr, placement, CPU, OUT, spec, unit_options, masks, UNITS


def body(text):
    lead = "static inline __m256 bcir_exp2_256_neg(__m256 x2) {"
    require(text.count(lead) == 1, "expected one vector exponential")
    i = text.index(lead)
    return text[i : text.index("\n}", i) + 2]


def build(l1, base, work, runtime, exponent):
    plan = prev.read(OUT.parent / "calibration.json")["experiment"]["gcc"]
    sources = prev.read(prev.REF / "build.json")["runtime"]
    paths = {"old": Path("runtime/c"), "905": work / "src"}
    objects = {"old": l1, "905": work}
    name = "bcir_asm_avx2.c"
    for k, v in paths.items():
        require(prev.sha(v / name) == (sources if k == "old" else UNITS)[name], "source " + k)
    root = paths[runtime]
    scratch = work / "exp" / (runtime + "-" + exponent)
    scratch.mkdir(parents=True, exist_ok=True)
    where = objects[runtime]
    material = (root / name).read_text()
    obj = where / "bcir_asm_avx2.o"
    if runtime != exponent:
        material = material.replace(body(material), body((paths[exponent] / name).read_text()))
        src = scratch / name
        src.write_text(material)
        obj = scratch / "bcir_asm_avx2.o"
        subprocess.run(
            [
                "gcc",
                "-std=gnu11",
                "-fPIC",
                "-I",
                root,
                *unit_options(list(sources), "gcc"),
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
            obj,
            *[
                where / (x + ".o")
                for x in (
                    ("bcir_tensor", "bcir_decoder_train")
                    if runtime == "old"
                    else ("bcir_decoder_train", "bcir_tensor")
                )
            ],
            base / "profile.o",
            base / "native.o",
            base / "route.o",
            base / plan["path"] / "tiles.o",
            base / "gcc-projection.o",
            "-lm",
            "-pthread",
            "-o",
            scratch / "gcc.so",
        ],
        check=True,
    )
    return (
        native.Engine(scratch, "gcc"),
        plan["route"],
        hashlib.sha256(material.encode()).hexdigest(),
    )


def digest(array):
    return hashlib.sha256(array.tobytes()).hexdigest()


def run(l1, base, work):
    panel = np.load(native.HERE / "b0-train.npz", allow_pickle=False)
    rows = []
    rates = tr.cosine_lrs(120, peak_lr=2.5e-3, warmup=20, min_ratio=0.1)
    obs = native.observer(work)
    for runtime in ("old", "905"):
        for exponent in ("old", "905"):
            e, route, source = build(l1, base, work, runtime, exponent)
            for seed in (101, 202, 303):
                w = panel[str(seed)][:8]
                x, y = w[:, :256].astype("<u4"), w[:, 1:].astype("<u4")
                with placement._mask(CPU), tr.AmixModel(e.lib, spec(seed)) as m:
                    require(masks() == [[0], [2]], "placement")
                    initial = digest(m.weights_view())
                    e.reset(route)
                    loss = m.loss_backward(x, y)
                    gradient = digest(
                        np.ctypeslib.as_array(obs.phase2_gradient(m.ptr), shape=(m.n_params,))
                    )
                    norm = m.opt_step(rates[0], beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1)
                    final = digest(m.weights_view())
                rows.append(
                    dict(
                        runtime=runtime,
                        exp=exponent,
                        source=source,
                        binary=e.digest,
                        seed=seed,
                        initial=initial,
                        loss=loss,
                        norm=norm,
                        gradient=gradient,
                        weights=final,
                    )
                )
                print(runtime, exponent, seed, loss, gradient[:10], final[:10], flush=True)
    (OUT / "exponential.json").write_text(
        json.dumps(rows, sort_keys=True, indent=2, allow_nan=False) + "\n"
    )


if __name__ == "__main__":
    run(*map(Path, sys.argv[1:4]))
