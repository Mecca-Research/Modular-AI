"""Trace one seed through its historical training schedule, without changing a kernel."""

import argparse
import ctypes as ct
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import struct
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(Path.cwd()), str(HERE.parents[1] / "bcir-intel-phase3")]
import native
from native import CPU, Engine, prev, require, spec, placement

STEPS = (1, 20, 60, 120)
LOCK = prev.read(native.ROOT / "calibration.json")
ROUTE = LOCK["choices"]["gcc"]
FIELDS = ("stage", "call", "index", "m", "n", "k", "i", "j")


class Sample(ct.Structure):
    _fields_ = [
        *((k, ct.c_uint32) for k in FIELDS),
        ("base", ct.c_float),
        ("result", ct.c_float),
        ("left", ct.c_float * 4096),
        ("right", ct.c_float * 4096),
    ]


def build(l1, work):
    orig = work / "original"
    orig.mkdir(parents=True, exist_ok=True)
    native.build(l1, orig, ("gcc",))
    original = Engine(orig, "gcc")
    require([original.compiler, original.digest] == LOCK["compilers"]["gcc"], "Phase 3 control")
    # Rename just the three wrapper symbols. The original machine code for
    # arithmetic, routing, and AdamW remains in the same objects.
    names = {"prepacked_pool": "mm", "prepacked_res_add_pool": "residual", "dw_gnorm_pool": "dw"}
    rename = [
        "--redefine-sym=__wrap_bcir_asm_avx2_mm_kblock_" + k + "=original_" + v
        for k, v in names.items()
    ]
    subprocess.run(["objcopy", *rename, orig / "native.o", work / "instrumented.o"], check=True)
    subprocess.run(
        [
            "gcc",
            "-std=gnu11",
            "-fPIC",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-I",
            "runtime/c",
            "-c",
            HERE / "capture.c",
            "-o",
            work / "capture.o",
        ],
        check=True,
    )
    objects = [l1 / (x + ".o") for x in ("bcir_asm_avx2", "bcir_tensor", "bcir_decoder_train")]
    subprocess.run(
        [
            "gcc",
            "-shared",
            "-Wl,-z,defs",
            *["-Wl,--wrap=bcir_asm_avx2_" + w for w in native.WRAPS],
            *objects,
            orig / "profile.o",
            work / "instrumented.o",
            work / "capture.o",
            orig / "route.o",
            orig / "gcc-tiles.o",
            orig / "gcc-projection.o",
            "-lm",
            "-pthread",
            "-o",
            work / "gcc.so",
        ],
        check=True,
    )
    e = Engine(work, "gcc")
    e.lib.begin_capture.argtypes = [ct.c_uint]
    e.lib.begin_capture.restype = None
    e.lib.end_capture.argtypes = []
    e.lib.end_capture.restype = ct.POINTER(Sample)
    return e, original.digest


def collect(l1, work, output, smoke):
    import numpy as np
    import stage1_bcir_vs_jax_train as tr

    native.hardware()
    engine, identity = build(l1, work)
    ref = prev.read(native.ROOT / "phase3-101.json")
    with np.load(native.HERE / "b0-train.npz", allow_pickle=False) as panel:
        window = panel["101"]
    x, y = window[:, :256].astype("<u4"), window[:, 1:].astype("<u4")
    require(sha256(x.tobytes() + y.tobytes()).hexdigest() == ref["windows"], "training windows")
    path = work / "observed.amixckpt"
    rates = tr.cosine_lrs(120, peak_lr=2.5e-3, warmup=20, min_ratio=0.1)
    rows, raw, proof = [], bytearray(), bytearray()
    with placement._mask(CPU), tr.AmixModel(engine.lib, spec(101)) as m:
        masks = sorted(
            sorted(os.sched_getaffinity(int(p.name))) for p in Path("/proc/self/task").iterdir()
        )
        require(masks == [[0], [2]], "placement")
        engine.reset(ROUTE)
        for i, lr in enumerate(rates):
            step = i + 1
            if step in STEPS:
                engine.lib.begin_capture(step)
            sl = slice(i * 8, (i + 1) * 8)
            loss = m.loss_backward(x[sl], y[sl])
            if step in STEPS:
                samples = engine.lib.end_capture()
                require(bool(samples), "sample count")
                for s in samples[:114]:
                    row = {k: getattr(s, k) for k in FIELDS}
                    stage = native.OPS[s.stage]
                    row.update(
                        step=step, stage=stage, tier=ROUTE[stage], base=s.base, result=s.result
                    )
                    rows.append(row)
                    raw.extend(ct.string_at(s.left, s.k * 4))
                    raw.extend(ct.string_at(s.right, s.k * 4))
                print("captured", step, len(rows), flush=True)
            norm = m.opt_step(lr, beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1)
            obs = struct.pack("<dd", loss, norm)
            require(
                obs == struct.pack("<dd", ref["loss"][i], ref["gradient"][i]),
                "drift at " + str(step),
            )
            proof.extend(obs)
            if smoke:
                break
        m.save_checkpoint(path)
    checkpoint = prev.sha(path)
    require(smoke or checkpoint == ref["sha256"], "final checkpoint")
    record = dict(
        steps=step,
        seed=101,
        trajectory=sha256(proof).hexdigest(),
        sha256=checkpoint,
        original=identity,
        instrumented=engine.digest,
        masks=masks,
        windows=ref["windows"],
        vectors=sha256(raw).hexdigest(),
        rows=rows,
    )
    (output / "operands.f32.gz").write_bytes(gzip.compress(raw, compresslevel=3, mtime=0))
    (output / "capture.json").write_text(
        json.dumps(record, separators=(",", ":"), allow_nan=False) + "\n"
    )
    print("verified", step, checkpoint, len(raw), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("l1", type=Path)
    parser.add_argument("work", type=Path)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    collect(args.l1, args.work, args.work if args.smoke else HERE, args.smoke)
