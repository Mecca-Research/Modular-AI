"""Interleaved optimizer experiment on each real B0 step, seed 101."""

import ctypes as ct
import hashlib
import json
import random
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import native
from native import CPU, placement, prev, require, spec
import stage1_bcir_vs_jax_train as tr

OUT = Path(__file__).resolve().parent
ARMS = ["tensor4", "batch4", "batch8"]


def build(l1, base, work):
    work.mkdir(parents=True, exist_ok=True)
    src = (base / "profile.c").read_text()
    prefix, body = src.split("int amix_opt_step(")
    head, loop = body.split("blk_cursor += nb;")
    loop, tail = loop.split("    m->opt_step_n++;")
    loop = loop.replace(
        "    } else {\n        for (size_t ti",
        """    } else {
        p4_batch batch;
        batch.first[0]=0;
        batch.count=m->n_tensors;
        batch.wide=p4_mode==2;
        for (size_t ti""",
    )
    cond = "            if (m->pool != NULL && tasks > 1u)"
    require(loop.count(cond) == 1 and "batch.first[0]" in loop, "optimizer structure")
    loop = loop.replace(
        cond,
        """            if (p4_mode && m->pool != NULL) {
                batch.jobs[ti]=job;
                batch.first[ti+1]=batch.first[ti]+tasks;
                continue;
            }
"""
        + cond,
    )
    loop = (
        loop[: loop.rindex("    }")]
        + """        if (p4_mode && m->pool != NULL)
            bcir_tensor_pool_run(m->pool,p4_callback,&batch,batch.first[batch.count]);
    }

"""
    )
    file = work / "engine.c"
    file.write_text(
        prefix
        + '#include "batch.h"\nint amix_opt_step('
        + head
        + "blk_cursor += nb;"
        + loop
        + "    m->opt_step_n++;"
        + tail
    )
    obj = work / "engine.o"
    subprocess.run(
        [
            "gcc",
            "-std=gnu11",
            "-fPIC",
            "-O3",
            "-I",
            "runtime/c",
            "-I",
            prev.V3,
            "-I",
            OUT,
            "-ffp-contract=off",
            "-fno-math-errno",
            "-march=haswell",
            "-c",
            file,
            "-o",
            obj,
        ],
        check=True,
    )
    objects = [l1 / (k + ".o") for k in ("bcir_asm_avx2", "bcir_tensor", "bcir_decoder_train")]
    objects.extend(base / (k + ".o") for k in ("native", "route", "gcc-tiles", "gcc-projection"))
    subprocess.run(
        [
            "gcc",
            "-shared",
            "-Wl,-z,defs",
            *["-Wl,--wrap=bcir_asm_avx2_" + n for n in native.WRAPS],
            obj,
            *objects,
            "-lm",
            "-pthread",
            "-o",
            work / "gcc.so",
        ],
        check=True,
    )
    asm = subprocess.check_output(["objdump", "-d", "--disassemble=p4_wide", obj], text=True)
    require(all(i in asm for i in ("zmm", "vsqrtpd", "vdivpd", "vfmadd")), "missing wide code")
    return {p.name: prev.sha(p) for p in [file, obj, *objects]}


def run(l1, base, work, steps=120):
    inputs = build(l1, base, work)
    engine = native.Engine(work, "gcc")
    lib = engine.lib
    lib.p4_state.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_size_t, ct.c_int]
    lib.p4_select.argtypes = [ct.c_uint]
    ref = prev.read(OUT.parent / "training/gcc-101.json")
    window = np.load(native.HERE / "b0-train.npz", allow_pickle=False)["101"]
    x, y = window[:, :256].astype("<u4"), window[:, 1:].astype("<u4")
    require(hashlib.sha256(x.tobytes() + y.tobytes()).hexdigest() == ref["windows"], "windows")
    rates = tr.cosine_lrs(120, peak_lr=2.5e-3, warmup=20, min_ratio=0.1)
    rows = []
    rng = random.Random(401)
    with placement._mask(CPU), tr.AmixModel(lib, spec(101)) as m:
        engine.reset(prev.read(native.ROOT / "calibration.json")["choices"]["gcc"])
        pre = np.empty(3 * m.n_params, np.float32)
        post = np.empty_like(pre)

        def state(a, action):
            status = lib.p4_state(m.ptr, a.ctypes.data, a.size, action)
            require(status == 0, f"state mismatch {status} action {action}")

        for i, lr in enumerate(rates[:steps]):
            loss = m.loss_backward(x[i * 8 : i * 8 + 8], y[i * 8 : i * 8 + 8])
            require(loss == ref["loss"][i], "loss drift")
            state(pre, 0)
            if i % 3 == 0:
                order = ARMS.copy()
                rng.shuffle(order)
            order = order[1:] + order[:1]
            ns = {}
            for j, arm in enumerate(order):
                state(pre, 1)
                require(lib.p4_select(ARMS.index(arm)) == 0, "ISA")
                start = time.perf_counter_ns()
                norm = m.opt_step(lr, beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1)
                ns[arm] = time.perf_counter_ns() - start
                require(norm == ref["gradient"][i], "gradient drift")
                state(post, 2 if not j else 3)
            rows.append(dict(order=order, ns=ns, loss=loss, norm=norm, matched=2))
        path = work / "adam.amixckpt"
        m.save_checkpoint(path)
    if steps == 120:
        require(prev.sha(path) == ref["sha256"], "checkpoint drift")
        data = dict(
            inputs=inputs,
            compiler=engine.compiler,
            binary=engine.digest,
            windows=ref["windows"],
            sha256=prev.sha(path),
            rows=rows,
        )
        (OUT / "matched.json").write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    print(steps, "steps, all weights and moments matched")


if __name__ == "__main__":
    run(*map(Path, sys.argv[1:4]), *map(int, sys.argv[4:]))
