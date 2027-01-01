"""Projection preflight, KERN_20 comparison and full B0 trajectories."""

import argparse
import json
from contextlib import contextmanager
import ctypes as ct
import dataclasses
import hashlib
import os
from pathlib import Path
import statistics
import subprocess
import time

from wedge import ROOT, PRIOR, prev, require, placement
from intel_driver.phase2 import tuning
import numpy as np

QKV = "bcir_asm_avx2_qkv_prepacked_fwd_pool"
FFN = "bcir_asm_avx2_fused_swiglu_proj_prepacked_fwd_pool"
PTR, SIZE = ct.c_void_p, ct.c_size_t


def link(work, l1, factor):
    from bcir.toolchain import unit_options

    runtime = Path("runtime/c")
    names = ["bcir_asm_avx2", "bcir_tensor", "bcir_decoder_train", "bcir_avx2_mixer_engine"]
    objects = [l1 / (name + ".o") for name in names]
    check = work / "object-check.so"
    subprocess.run(
        ["gcc", "-shared", "-Wl,-z,defs", *objects, "-lm", "-pthread", "-o", check], check=True
    )
    require(prev.sha(check) == prev.sha(l1 / "libbcir_amix_v3.so"), "object drift")
    binary = work / f"route-{factor}.so"
    options = unit_options(["bcir_intel_projection.c"], "gcc")
    subprocess.run(
        [
            "gcc",
            "-shared",
            "-std=gnu11",
            "-fPIC",
            "-Wl,-z,defs",
            "-Wl,--wrap=" + QKV,
            "-Wl,--wrap=" + FFN,
            *options,
            "-I",
            runtime,
            f"-DBCIR_PROJECT_UNROLL={factor}",
            runtime / "bcir_intel_projection.c",
            ROOT / "route.c",
            *objects,
            "-lm",
            "-pthread",
            "-o",
            binary,
        ],
        check=True,
    )
    return tuning.Projection(binary)


def preflight(variants, rng):
    import probes
    from numpy.testing import assert_array_equal

    results = []
    sizes = [
        (1, 7, 3),
        (13, 79, 49),
        (25, 448, 65),
        (192, 256, 128),
        (192, 256, 256),
        (192, 256, 624),
        (192, 256, 640),
        (192, 256, 688),
    ]
    for m, k, n in sizes:
        shape = m, k, n
        scope = tuning.Scope.current(
            "projection", shape, [v.path for v in variants.values()], compiler="gcc"
        )
        x = rng.normal(size=(m, k)).astype("f")
        weights = rng.normal(size=(n, k)).astype("f")
        packed = np.zeros(((n + 15) // 16, k, 16), "f")
        packed.transpose(0, 2, 1)[:] = np.pad(weights, ((0, -n % 16), (0, 0))).reshape(-1, 16, k)
        v = variants[1]
        pack = v.library.bcir_asm_avx2_pack_b_kblock_pool
        pack.argtypes = (PTR, ct.c_int, SIZE, SIZE, PTR, PTR)
        pack.restype = None
        real = np.zeros_like(packed)
        pack(None, 1, n, k, weights.ctypes.data, real.ctypes.data)
        assert_array_equal(packed, real)
        result = np.empty((m, n), "f")
        v.bind(0, shape, x, packed, result)()
        oracle = result.tobytes()
        callbacks = {}
        for f, lib in variants.items():
            for tier in lib.tiers:
                if tier == 0 and f != 1:
                    continue
                y = np.full_like(result, np.nan)
                run = lib.bind(tier, shape, x, packed, y)
                run()
                require(y.tobytes() == oracle, "full FP32 mismatch")
                if tier in scope.candidates(lib.tiers):
                    callbacks[f"{f}/{tier}"] = (run, y.tobytes)
        choice, samples = tuning.race(scope, callbacks, oracle, "1/0", rounds=7)
        results.append(
            dict(
                shape=shape,
                scope=dataclasses.asdict(scope),
                winner=choice.resolve(scope),
                ns=samples,
                hash=hashlib.sha256(oracle).hexdigest(),
                checked=1 + 3 * len(variants),
            )
        )
        print("preflight", shape, choice.winner, flush=True)
    assembly = {
        str(f): probes.assembly(p.path, ["ymm6", "zmm8", "zmm12"]) for f, p in variants.items()
    }
    return dict(results=results, assembly=assembly)


@contextmanager
def worker(lib):
    lib.bcir_tensor_pool_size.argtypes = [ct.c_uint]
    lib.bcir_tensor_pool_size.restype = SIZE
    n = lib.bcir_tensor_pool_size(2)
    storage = ct.create_string_buffer(n)
    lib.bcir_tensor_pool_init.argtypes = (PTR, SIZE, ct.c_uint)
    lib.bcir_tensor_pool_init.restype = PTR
    pool = lib.bcir_tensor_pool_init(storage, n, 2)
    require(pool, "pool")
    lib.bcir_tensor_pool_pin.argtypes = [PTR]
    lib.bcir_tensor_pool_stop.argtypes = [PTR]
    lib.bcir_tensor_pool_stop.restype = None
    try:
        require(lib.bcir_tensor_pool_pin(pool) == 2, "worker pinning")
        yield pool
    finally:
        lib.bcir_tensor_pool_stop(pool)


def inputs(g, rng, width):
    m, k = 2048, 256
    x = rng.normal(size=(m, k)).astype("f")
    cols = [256, 128, 128] if g == "qkv" else [width, width]
    w = [(rng.normal(size=(n // 16, k, 16)) / 16).astype("f") for n in cols]
    out = [np.empty((m, n), "f") for n in (cols if g == "qkv" else cols + [width])]
    return x, w, out


def measured(variants, group, width, rng):
    # Use an independent tensor for the post-selection confirmation.
    q = group == "qkv"
    callbacks = {}

    scope = tuning.Scope.current(
        group, (2048, 256, width), [v.path for v in variants.values()], 2, "gcc"
    )
    # All variants link the identical tensor object. Share its one pool.
    owner = variants[1].library
    with worker(owner) as pool:
        for f, p in variants.items():
            lib = p.library
            fn = getattr(lib, "__wrap_" + (QKV if q else FFN))
            fn.argtypes = (PTR, *(SIZE,) * (5 if q else 3), *(PTR,) * (7 if q else 6))
            fn.restype = None
            lib.phase2_route.argtypes = (ct.c_uint,) * 3
            lib.phase2_route.restype = None
            for t in scope.candidates(p.tiers):
                if t == 0 and f != 1:
                    continue

                def run(lib=lib, t=t, fn=fn, pool=pool):
                    lib.phase2_route(t, t, 0)
                    fn(pool, *args)

                def read():
                    result = b"".join(o.tobytes() for o in outputs)
                    for o in outputs:
                        o.fill(np.nan)
                    return result

                callbacks[f"{f}/{t}"] = (run, read)

        def set_args():
            return [
                2048,
                256,
                *([256, 128, 128] if q else [width]),
                *(a.ctypes.data for a in [x, *mat, *outputs]),
            ]

        x, mat, outputs = inputs(group, rng, width)
        args = set_args()
        old, read = callbacks["1/0"]
        old()
        oracle = read()
        choice, ns = tuning.race(scope, callbacks, oracle, "1/0")
        winner = choice.resolve(scope)
        candidate = min(
            (v for v in ns if not v.endswith("/0")), key=lambda v: statistics.median(ns[v])
        )
        x, mat, outputs = inputs(group, rng, width)
        args = set_args()
        old()
        oracle = read()
        confirmation, held = tuning.race(
            scope, {k: callbacks[k] for k in ("1/0", candidate)}, oracle, "1/0", rounds=11
        )
        print("pool", group, width, winner, candidate, confirmation.winner, flush=True)
        return dict(
            scope=dataclasses.asdict(scope),
            ns=ns,
            confirmation=held,
            winner=winner,
            confirmed=confirmation.winner,
            candidate=candidate,
        )


def activation(lib):
    fast = lib.phase2_fast
    exact = lib.bcir_asm_avx2_swiglu_fwd_pool
    exact.argtypes = (PTR, SIZE, PTR, PTR, PTR)
    fast.argtypes = (SIZE, PTR, PTR, PTR)
    fast.restype = exact.restype = None
    a = np.r_[np.linspace(-105, 105, 200001), -1000, 1000].astype("f")
    b = np.ones_like(a)
    ref = np.empty_like(a)
    out = np.empty_like(a)
    exact(None, len(a), a.ctypes.data, b.ctypes.data, ref.ctypes.data)
    fast(len(a), a.ctypes.data, b.ctypes.data, out.ctypes.data)
    oracle = a / (1 + np.exp(-a.astype("d").clip(-700, 700)))
    require(np.isfinite(out).all() and np.max(abs(out - oracle)) < 0.0001, "activation bound")
    return dict(
        values=len(a),
        max_vs_v3=float(np.max(abs(out - ref))),
        max_vs_double=float(np.max(abs(out - oracle))),
        old_max_vs_double=float(np.max(abs(ref - oracle))),
        different=int((out != ref).sum()),
    )


def calibrate(l1, work):
    prev.verify(l1)
    host = placement.probe()
    require(host and {"avx512f", "avx2", "fma", "f16c"} <= set(host.flags), "study host")
    rng = np.random.default_rng(719)
    variants = {f: link(work, l1, f) for f in (1, 2, 4)}
    with placement._mask(host.candidates()[1]):
        info = preflight(variants, rng)
        info["activation"] = activation(variants[1].library)
        info["pool"] = {
            name: measured(variants, name, width, rng)
            for name, width in (("qkv", 256), ("ff688", 688), ("ff640", 640), ("ff624", 624))
        }
    # Lock one common binary per experiment based on development timings.
    pool = [info["pool"][k] for k in ("qkv", "ff688")]

    def best(row, f):
        return min(
            (k for k in row["ns"] if k.startswith(str(f) + "/") and not k.endswith("/0")),
            key=lambda k: statistics.median(row["ns"][k]),
        )

    f = min(variants, key=lambda a: sum(statistics.median(row["ns"][best(row, a)]) for row in pool))
    info["trial"] = [f, *(int(best(row, f).split("/")[1]) for row in pool)]
    info["host"] = dataclasses.asdict(host)
    info["binary"] = prev.sha(variants[f].path)
    prev.write(ROOT / "projections.json", info)
    print("locked", info["trial"], flush=True)


def trajectories(l1, work):
    import stage1_bcir_vs_jax_train as tr

    data = prev.verify(l1)
    locked = prev.read(ROOT / "projections.json")
    host = placement.probe()
    require(
        host
        and json.loads(json.dumps(dataclasses.asdict(host))) == locked["host"]
        and "avx512f" in host.flags,
        "CPU changed",
    )
    f, q, h = locked["trial"]
    path = work / f"route-{f}.so"
    require(prev.sha(path) == locked["binary"], "binary drift")
    lib = tr.load_lib(path)
    lib.phase2_route.argtypes = (ct.c_uint,) * 3
    lib.phase2_route.restype = None
    lib.phase2_count.argtypes = [ct.c_int]
    lib.phase2_count.restype = SIZE
    rates = tr.cosine_lrs(120, peak_lr=2.5e-3, warmup=20, min_ratio=0.1)
    lengths = np.fromfile(data / "tok_byte_lens.u8", dtype=np.uint8)
    cfg = prev.read(prev.REF / "B0_GQA.json")["config"]
    require(cfg["FF"] == 688 and cfg["feat_dim"] == 0, "B0")
    splits = {
        k: tr.load_u16_shard(data / (k + ".bin"), n, 256, i, stride_eval=True)
        for i, (k, n) in enumerate((("dev", 128), ("test_bcir", 64), ("test_gpt", 128)), 1)
    }
    folder = ROOT / "trajectory"
    folder.mkdir(exist_ok=True)
    spec = tr.make_spec(
        mixers=cfg["mixers"],
        vocab=4096,
        width=256,
        heads=4,
        kvheads=2,
        ff=cfg["FF"],
        batch=8,
        time=256,
        feat_dim=cfg["feat_dim"],
        feat_gate=cfg["feat_gate"],
        threads=2,
        seed=101,
        mup_d_base=128,
    )
    original = prev.read(PRIOR / "training/B0_GQA-101-driver.json")
    sample = tr.load_u16_shard(data / "train.bin", 120 * 8, 256, 101 * 1009)
    windows = hashlib.sha256(sample[0].tobytes() + sample[1].tobytes()).hexdigest()
    require(windows == original["windows"], "window drift")

    def evaluate(m):
        scores = {}
        for key, (x, y) in splits.items():
            result = m.eval_dataset(x.reshape(-1, 8, 256), y.reshape(-1, 8, 256), lengths)
            scores[key] = {j: round(result[j], 5) for j in ("ce", "acc", "bpb")}
        return scores

    for name, route in (("control", (0, 0, 0)), ("exact", (q, h, 0)), ("taylor", (q, h, 1))):
        lib.phase2_route(*route)
        target = work / (name + ".amixckpt")
        with placement._mask(placement.probe().candidates()[1]), tr.AmixModel(lib, spec) as m:
            masks = sorted(
                sorted(os.sched_getaffinity(int(p.name))) for p in Path("/proc/self/task").iterdir()
            )
            require(masks == [[0], [2]], "unexpected worker masks")
            start = time.perf_counter_ns()
            loss, ms, grad = m.train_steps(
                *sample, rates, beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1.0
            )
            elapsed = time.perf_counter_ns() - start
            calls = [lib.phase2_count(i) for i in (0, 1)]
            require(calls == [len(cfg["mixers"]) * 120] * 2, "missing trainer interception")
            scores = evaluate(m)
            m.save_checkpoint(target)
        with placement._mask(placement.probe().candidates()[1]), tr.AmixModel(lib, spec) as m:
            m.load_checkpoint(target)
            require(scores == evaluate(m), "reload drift")
            lib.phase2_route(0, 0, 0)
            deployed = evaluate(m)
        record = dict(
            arch="B0_GQA",
            seed=101,
            mode=name,
            route=route,
            windows=windows,
            masks=masks,
            sha256=prev.sha(target),
            bytes=target.stat().st_size,
            ns=elapsed,
            per_step_ms=ms.tolist(),
            loss=loss.tolist(),
            gradient=grad.tolist(),
            eval=scores,
            legacy_eval=deployed,
            calls=calls,
        )
        prev.write(folder / (name + ".json"), record)
        print(name, round(245760e9 / elapsed, 1), scores, flush=True)
        if name != "taylor":
            require(
                all(record[k] == original[k] for k in ("loss", "gradient", "eval", "sha256")),
                "exact trajectory",
            )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=("calibrate", "train"))
    ap.add_argument("l1", type=Path)
    ap.add_argument("work", type=Path)
    args = ap.parse_args()
    args.work.mkdir(exist_ok=True, parents=True)
    (calibrate if args.step == "calibrate" else trajectories)(args.l1, args.work)
