"""Common B0 inference panels for Phase 2, K_BCIR, Intel libraries and OpenVINO."""

import argparse
import csv
import ctypes as ct
from contextlib import ExitStack
import os
from pathlib import Path
import random
import subprocess
import sys
import time

import numpy as np

from matched import HERE, P2, prev, fields, require, placement
from native import CPU, Engine, spec, hardware

DEST = HERE / "platforms"
ARMS = ["phase2", "gcc", "icx", "onemkl", "onednn", "openvino"]


def build(l1, work):
    root = Path(os.environ["ONEAPI_ROOT"])
    objs = [
        l1 / (n + ".o")
        for n in ("bcir_asm_avx2", "bcir_tensor", "bcir_decoder_train", "bcir_avx2_mixer_engine")
    ]
    for backend in ("onednn", "onemkl"):
        deps = (
            [
                "-DUSE_DNNL",
                "-L" + str(root / "dnnl/latest/lib"),
                "-L" + str(root / "tbb/latest/lib"),
                "-ldnnl",
                "-ltbb",
            ]
            if backend == "onednn"
            else ["-L" + str(root / "mkl/latest/lib"), "-lmkl_rt"]
        )
        subprocess.run(
            [
                "g++",
                "-shared",
                "-fPIC",
                "-std=c++17",
                "-O3",
                "-ffp-contract=off",
                "-Wl,-z,defs",
                "-Wl,--wrap=bcir_asm_avx2_mm_select_pool",
                "-Wl,--wrap=bcir_asm_avx2_fused_swiglu_proj_fwd_pool",
                "-I",
                "runtime/c",
                HERE / "vendor.cpp",
                *objs,
                *deps,
                "-lm",
                "-ldl",
                "-pthread",
                "-o",
                work / (backend + ".so"),
            ],
            check=True,
        )


def prompts(l1, work):
    def rows(filename):
        with (HERE / "comprehension" / filename).open(encoding="utf-8") as f:
            return {v["profile"]: v for v in csv.DictReader(f, delimiter="\t")}

    names, lessons = rows("names.tsv"), rows("lessons.tsv")
    require(len(names) == 24 and names.keys() == lessons.keys(), "profiles")
    texts = []
    for code, r in names.items():
        frame = lessons[code]["frame"]
        texts.append(
            " ".join(
                frame.replace("«A»", r["name"]).replace("«P»", r[key]) for key in ("old", "new")
            )
        )
    prefix = work / "scripts"
    prefix.with_suffix(".txt").write_bytes(b"\0".join(t.encode() for t in texts))
    subprocess.run(
        [
            l1 / "bin/encode_shards",
            l1 / "data/corpus/tokenizer_bpe4096.json",
            prefix.with_suffix(".txt"),
            prefix,
            "1",
        ],
        check=True,
    )
    ids = np.fromfile(prefix.with_suffix(".bin"), dtype="<u2")
    bounds = np.fromfile(prefix.with_suffix(".idx"), dtype="<u8")
    require(len(bounds) == 25 and int(bounds[-1]) == len(ids), "offsets")
    inputs = {}
    for idx, key in enumerate(names):
        values = ids[int(bounds[idx]) : int(bounds[idx + 1])].astype(np.int32)
        require(values[-1] == 4095 and 2 < len(values) <= 257, "prompt extent")
        inputs[key] = values
    return inputs


def cases(l1, work, shape):
    import stage1_bcir_vs_jax_train as tr

    if shape == (1, 256):
        for code, doc in prompts(l1, work).items():
            values = np.full(257, 4095, dtype=np.int32)
            values[: len(doc)] = doc
            yield code, values[None, :256], values[None, 1:], len(doc) - 1
    else:
        for i, (name, n) in enumerate((("dev", 128), ("test_bcir", 64), ("test_gpt", 128)), 1):
            x, y = tr.load_u16_shard(
                l1 / "data/corpus" / (name + ".bin"), n, 256, i, stride_eval=True
            )
            for j in range(0, n, 8):
                yield name, x[j : j + 8].astype(np.int32), y[j : j + 8].astype(np.int32), 2048


def load(arm, l1, work, checkpoint, stack, shape):
    import stage1_bcir_vs_jax_train as tr

    if arm == "openvino":
        from ov_graph import graph

        return graph(np.load(work / "weights.npz"), *shape)
    version = {}
    if arm in ("onemkl", "onednn"):
        os.environ.update(BCIR_NO_PREPACK="1", BCIR_NO_PIN="1")
        lib = tr.load_lib(work / (arm + ".so"))
        lib.backend_version.restype = ct.c_char_p
        lib.dense_calls.restype = ct.c_size_t
        version["version"] = lib.backend_version().decode()

        def forward(x):
            before = lib.dense_calls()
            y = model.forward(x.view("u4"))
            require(lib.dense_calls() - before == 43, "expected 43 vendor matrices")
            return y
    else:
        locked = prev.read(HERE / "native/calibration.json")
        c = "gcc" if arm == "phase2" else arm
        engine = Engine(work, c)
        require([engine.compiler, engine.digest] == locked["compilers"][c], "binary identity")
        engine.reset({} if arm == "phase2" else locked["choices"][c])
        version.update(compiler=engine.compiler, binary=engine.digest)
        lib = engine.lib

        def forward(x):
            return model.forward(x.view("u4"))

    model = stack.enter_context(tr.AmixModel(lib, spec(101, *shape)))
    model.load_checkpoint(checkpoint)
    return forward, version


def prepare(l1, work):
    import stage1_bcir_vs_jax_train as tr

    checkpoint = l1 / "checkpoints/l1/L1_BCIR_v3_B0_GQA_st120_s101.amixckpt"
    require(
        prev.sha(checkpoint) == prev.read(P2 / "weights.json")["exact"]["sha256"], "B0 reference"
    )
    with placement._mask(CPU), tr.AmixModel(tr.load_lib(l1 / "libbcir_amix_v3.so"), spec(101)) as m:
        m.load_checkpoint(checkpoint)
        np.savez(work / "weights.npz", **fields(m, m.weights_view()))
    return checkpoint


def score(logits, y, count, byte_lengths, ref):
    v = logits.reshape(-1, 4096)[:count]
    a = y.ravel()[:count]
    require(np.isfinite(v).all(), "nonfinite logits")
    z = v.max(axis=1)
    nll = np.log(np.exp(v - z[:, None]).sum(axis=1, dtype=np.float64)) + z - v[np.arange(count), a]
    best = v.argmax(axis=1)
    diff = v - ref
    return dict(
        tokens=count,
        correct=int((best == a).sum()),
        agreed=int((best == ref.argmax(axis=1)).sum()),
        nll=float(nll.sum()),
        bytes=int(byte_lengths[a].sum()),
        max_error=float(abs(diff).max()),
        squared=float(np.square(diff, dtype=np.float64).sum()),
        exact=v.tobytes() == ref.tobytes(),
    )


def run(arm, l1, work, iteration, smoke):
    byte_lengths = np.fromfile(l1 / "data/corpus/tok_byte_lens.u8", dtype=np.uint8)
    checkpoint = l1 / "checkpoints/l1/L1_BCIR_v3_B0_GQA_st120_s101.amixckpt"
    require(
        prev.sha(checkpoint) == prev.read(P2 / "weights.json")["exact"]["sha256"], "B0 reference"
    )
    rows = []
    for shape in ((1, 256), (8, 256)):
        with ExitStack() as stack:
            inputs = list(cases(l1, work, shape))
            stack.enter_context(placement._mask(CPU))
            start = time.perf_counter_ns()
            forward, version = load(arm, l1, work, checkpoint, stack, shape)
            build_ns = time.perf_counter_ns() - start
            for _ in range(2):
                forward(inputs[0][1])
            order = list(range(len(inputs)))
            random.Random(141 + iteration).shuffle(order)
            if smoke:
                order = order[:1]
            for j in order:
                key, x, y, count = inputs[j]
                start = time.perf_counter_ns()
                logits = forward(x)
                duration = time.perf_counter_ns() - start
                require(
                    logits.shape == (*shape, 4096) and logits.dtype == np.float32,
                    "output type or size",
                )
                path = work / f"ref-{shape[0]}-{j}.npy"
                if arm == "phase2" and not iteration:
                    np.save(path, logits.reshape(-1, 4096)[:count])
                ref = np.load(path)
                quality = score(logits, y, count, byte_lengths, ref)
                if arm in ("gcc", "icx", "phase2"):
                    require(quality["exact"], f"unexpected native drift {arm}")
                require(quality["max_error"] < 0.01, "inference drift " + str(quality))
                rows.append(
                    dict(key=key, index=j, shape=shape, ns=duration, setup_ns=build_ns, **quality)
                )
    print(arm, iteration, version, len(rows), max(r["max_error"] for r in rows), flush=True)
    if not smoke:
        prev.write(
            DEST / f"{arm}-{iteration}.json",
            dict(
                arm=arm,
                iteration=iteration,
                version=version,
                rows=rows,
                checkpoint=prev.sha(checkpoint),
                encoder=prev.sha(l1 / "bin/encode_shards"),
            ),
        )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("l1", type=Path)
    ap.add_argument("work", type=Path)
    ap.add_argument("--arm", choices=ARMS)
    ap.add_argument("--iteration", type=int, default=0)
    ap.add_argument("--smoke", action="store_true")
    args = ap.parse_args()
    l1, work = args.l1, args.work
    DEST.mkdir(exist_ok=True)
    hardware()
    if args.arm:
        run(args.arm, l1, work, args.iteration, args.smoke)
    else:
        prev.verify(l1)
        build(l1, work)
        prepare(l1, work)
        for i in range(1 if args.smoke else 3):
            order = ARMS.copy()
            random.Random(225 + i).shuffle(order)
            if i == 0:
                order.remove("phase2")
                order.insert(0, "phase2")
            for arm in order:
                subprocess.run(
                    [
                        sys.executable,
                        __file__,
                        l1,
                        work,
                        "--arm",
                        arm,
                        "--iteration",
                        str(i),
                        *(["--smoke"] if args.smoke else []),
                    ],
                    check=True,
                )
