"""B0 calibration and locked paired replay. Run from the BCIR root on the study host."""

import argparse
import ctypes as ct
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import random
from statistics import median
import subprocess
import time

from matched import HERE, P2, prev, placement, require, observer
from database.tools.intel_driver.phase3 import layout

OPS = ("dx", "dw", "vocabulary", "vocabulary_dx", "vocabulary_dw", "residual", "prepack")
WRAPS = (
    "qkv_prepacked_fwd_pool",
    "fused_swiglu_proj_prepacked_fwd_pool",
    "mm_kblock_prepacked_pool",
    "mm_kblock_prepacked_res_add_pool",
    "mm_kblock_dw_gnorm_pool",
)
ROOT = HERE / "native"
CPU = (0, 2)


def build(l1, work, compilers=("gcc", "icx")):
    from bcir.toolchain import unit_options

    work.mkdir(parents=True, exist_ok=True)
    source = prev.V3 / "bcir_avx2_mixer_engine.c"
    require(prev.sha(source) == prev.read(prev.REF / "build.json")["engine"], "v3 engine")
    anchor = "if (m->use_prepack && !m->prepack_valid) amix_refresh_prepack(m);"
    text = source.read_text()
    require(text.count(anchor) == 1, "prepack timing anchor")
    engine = work / "profile.c"
    engine.write_text(
        text.replace(
            anchor,
            """if (m->use_prepack && !m->prepack_valid) {
        extern uint64_t p3_begin(void);
        extern void p3_prepack(uint64_t);
        uint64_t start = p3_begin();
        amix_refresh_prepack(m);
        p3_prepack(start);
    }""",
        )
    )
    objs = [l1 / (k + ".o") for k in ("bcir_asm_avx2", "bcir_tensor", "bcir_decoder_train")]
    flags = [
        "-std=gnu11",
        "-fPIC",
        "-O3",
        "-I",
        "runtime/c",
        "-I",
        prev.V3,
        "-ffp-contract=off",
        "-fno-math-errno",
    ]
    for file in (engine, HERE / "native.c", P2 / "route.c"):
        obj = work / (file.stem + ".o")
        subprocess.run(["gcc", *flags, "-march=haswell", "-c", file, "-o", obj], check=True)
        objs.append(obj)
    for compiler in compilers:
        blocks = []
        for k in ("tiles", "projection"):
            file = f"bcir_intel_{k}.c"
            obj = work / f"{compiler}-{k}.o"
            args = unit_options([file], "gcc")
            subprocess.run(
                [
                    compiler,
                    "-std=gnu11",
                    "-fPIC",
                    *(["-fp-model=precise"] if compiler == "icx" else []),
                    *args,
                    "-DBCIR_PROJECT_UNROLL=4",
                    "-DBCIR_TILE_UNROLL=4",
                    "-c",
                    Path("runtime/c") / file,
                    "-o",
                    obj,
                ],
                check=True,
            )
            blocks.append(obj)
        subprocess.run(
            [
                compiler,
                "-shared",
                "-Wl,-z,defs",
                *["-Wl,--wrap=bcir_asm_avx2_" + n for n in WRAPS],
                *objs,
                *blocks,
                "-lm",
                "-pthread",
                "-o",
                work / (compiler + ".so"),
            ],
            check=True,
        )


class Engine:
    def __init__(self, work, compiler, required=15):
        import numpy as np
        import stage1_bcir_vs_jax_train as tr

        self.path = work / (compiler + ".so")
        self.lib = lib = tr.load_lib(self.path)
        self.scratch = np.empty((2048, 688), np.float32)
        lib.phase2_route.argtypes = [ct.c_uint] * 3
        lib.phase2_route.restype = None
        lib.p3_setup.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_size_t]
        lib.p3_setup.restype = None
        lib.p3_read.argtypes = [ct.c_uint, ct.c_int]
        lib.p3_read.restype = ct.c_uint64
        require(lib.bcir_tile_tiers() & required == required, "required tiers")
        self.compiler = subprocess.check_output([compiler, "--version"], text=True).splitlines()[0]
        self.digest = prev.sha(self.path)

    def reset(self, tiers, forward=3):
        self.lib.phase2_route(forward, forward, 0)
        self.lib.p3_setup(
            (ct.c_uint * len(OPS))(*(tiers.get(n, 0) for n in OPS)),
            self.scratch.ctypes.data,
            self.scratch.size,
        )

    def stages(self, calls=False):
        return {n: self.lib.p3_read(i, int(calls)) for i, n in enumerate(OPS)}


def spec(seed, batch=8, length=256):
    import stage1_bcir_vs_jax_train as tr

    cfg = prev.read(prev.REF / "B0_GQA.json")["config"]
    return tr.make_spec(
        mixers=cfg["mixers"],
        vocab=4096,
        width=256,
        heads=4,
        kvheads=2,
        ff=688,
        batch=batch,
        time=length,
        threads=2,
        seed=seed,
        mup_d_base=128,
    )


def hardware():
    host = placement.probe()
    cores = layout.topology()
    require(
        host
        and host.signature == "GenuineIntel/6/207/2"
        and layout.place(cores) == CPU
        and "avx512f" in host.flags,
        "need matching Intel host",
    )
    return host, cores


def scope(e, op, t, host, cores):
    return layout.Identity(
        op,
        (8, 256, 256, 688, 4096),
        t,
        e.digest,
        e.compiler,
        host.signature,
        CPU,
        host.quota,
        cores,
        "KERN_20/v3",
        "fp32",
    )


def calibrate(l1, work, engines):
    import numpy as np
    import stage1_bcir_vs_jax_train as tr

    host, cores = hardware()
    read = observer(work)
    data = prev.verify(l1)
    x, y = tr.load_u16_shard(data / "train.bin", 8, 256, 3971)
    plan = [(c, t) for c in engines for t in (0, 2, 3)]
    rng = random.Random(316)
    reference = None
    records = []
    for rep in range(10):
        rng.shuffle(plan)
        if not rep:
            plan.remove(("gcc", 0))
            plan.insert(0, ("gcc", 0))
        for c, t in plan:
            e = engines[c]
            with placement._mask(CPU), tr.AmixModel(e.lib, spec(3971)) as m:
                masks = sorted(
                    sorted(os.sched_getaffinity(int(p.name)))
                    for p in Path("/proc/self/task").iterdir()
                )
                require(masks == [[0], [2]], "calibration placement")
                e.reset(dict.fromkeys(OPS[:-1], t))
                start = time.perf_counter_ns()
                loss = m.loss_backward(x, y)
                elapsed = time.perf_counter_ns() - start
                buf = np.ctypeslib.as_array(read.phase2_gradient(m.ptr), shape=(m.n_params,))
                digest = hashlib.sha256(buf.tobytes()).hexdigest()
                norm = m.opt_step(0.0001, beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1)
                proof = [loss, norm, digest, hashlib.sha256(m.weights_view().tobytes()).hexdigest()]
                if reference is None:
                    reference = proof
                require(
                    proof == reference, f"development drift {c} tier {t}: {proof} vs {reference}"
                )
                require(all(e.stages(True).values()), "missing stage")
                records.append(
                    dict(
                        compiler=c,
                        tier=t,
                        repeat=rep,
                        masks=masks,
                        wall_ns=elapsed,
                        ns=e.stages(),
                        calls=e.stages(True),
                    )
                )
        print("calibration", rep, flush=True)
    choices = {}
    for c, e in engines.items():

        def samples(t, op, c=c):
            return [
                r["ns"][op]
                for r in records
                if r["repeat"] and r["tier"] == t and r["compiler"] == c
            ]

        choices[c] = {}
        for op in OPS[:-1]:
            t = min((2, 3), key=lambda k: median(samples(k, op)))
            identity = scope(e, op, t, host, cores)
            selected = layout.choose(
                identity, identity, samples(0, op), samples(t, op), identical=True
            )
            choices[c][op] = selected
    # Predict full forward/backward cost from matched disjoint stage deltas.
    forecast = {}
    for c in engines:
        rows = [r for r in records if r["repeat"] and r["compiler"] == c]
        rest = median([r["wall_ns"] - sum(r["ns"].values()) for r in rows if not r["tier"]])
        forecast[c] = rest + sum(
            median(r["ns"][op] for r in rows if r["tier"] == choices[c].get(op, 0)) for op in OPS
        )
    result = dict(
        host=asdict(host),
        cores=[asdict(x) for x in cores],
        proof=reference,
        records=records,
        choices=choices,
        forecast=forecast,
        selected=min(forecast, key=forecast.get),
        compilers={k: [e.compiler, e.digest] for k, e in engines.items()},
        footprint={
            str(t): [layout.footprint(t, 448, ld, cores[0].caches[0]) for ld in (256, 688, 4096)]
            for t in (1, 2, 3)
        },
    )
    prev.write(ROOT / "calibration.json", result)
    print("frozen", choices, forecast, flush=True)


def train(l1, work, engines):
    import numpy as np
    import stage1_bcir_vs_jax_train as tr

    host, cores = hardware()
    locked = prev.read(ROOT / "calibration.json")
    require(
        locked["compilers"] == {k: [e.compiler, e.digest] for k, e in engines.items()}
        and locked["host"] == json.loads(json.dumps(asdict(host)))
        and locked["cores"] == json.loads(json.dumps([asdict(x) for x in cores])),
        "new calibration required",
    )
    compiler = locked["selected"]
    data = prev.verify(l1)
    rates = tr.cosine_lrs(120, peak_lr=2.5e-3, warmup=20, min_ratio=0.1)
    lengths = np.fromfile(data / "tok_byte_lens.u8", dtype=np.uint8)
    splits = {
        k: tr.load_u16_shard(data / (k + ".bin"), n, 256, i, stride_eval=True)
        for i, (k, n) in enumerate((("dev", 128), ("test_bcir", 64), ("test_gpt", 128)), 1)
    }

    def evaluate(m):
        results = {}
        for k, (x, y) in splits.items():
            r = m.eval_dataset(x.reshape(-1, 8, 256), y.reshape(-1, 8, 256), lengths)
            results[k] = {j: round(r[j], 5) for j in ("ce", "acc", "bpb")}
        return results

    schedule = list((seed, mode) for seed in prev.SEEDS for mode in ("phase2", "phase3"))
    random.Random(403).shuffle(schedule)
    for seed, mode in schedule:
        dest = ROOT / f"{mode}-{seed}.json"
        if dest.exists():
            continue
        c = compiler if mode == "phase3" else "gcc"
        e = engines[c]
        ref = prev.read(prev.ROOT / f"training/B0_GQA-{seed}-driver.json")
        samples = tr.load_u16_shard(data / "train.bin", 960, 256, seed * 1009)
        require(
            hashlib.sha256(samples[0].tobytes() + samples[1].tobytes()).hexdigest()
            == ref["windows"],
            "input drift",
        )
        ckpt = work / f"{mode}-{seed}.amixckpt"
        with placement._mask(CPU), tr.AmixModel(e.lib, spec(seed)) as m:
            masks = sorted(
                sorted(os.sched_getaffinity(int(p.name))) for p in Path("/proc/self/task").iterdir()
            )
            require(masks == [[0], [2]], "placement")
            e.reset(locked["choices"][c] if mode == "phase3" else {})
            elapsed = []
            opt = []
            losses = []
            norms = []
            x, y = samples
            for i, lr in enumerate(rates):
                start = time.perf_counter_ns()
                loss = m.loss_backward(x[i * 8 : (i + 1) * 8], y[i * 8 : (i + 1) * 8])
                mid = time.perf_counter_ns()
                norm = m.opt_step(lr, beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1.0)
                end = time.perf_counter_ns()
                elapsed.append(end - start)
                opt.append(end - mid)
                losses.append(loss)
                norms.append(norm)
                require(
                    loss == ref["loss"][i] and norm == ref["gradient"][i], f"numerical drift at {i}"
                )
            ns, calls = e.stages(), e.stages(True)
            scores = evaluate(m)
            m.save_checkpoint(ckpt)
        with placement._mask(CPU), tr.AmixModel(e.lib, spec(seed)) as check:
            check.load_checkpoint(ckpt)
            require(scores == evaluate(check), "reload")
        require(prev.sha(ckpt) == ref["sha256"] and scores == ref["eval"], "checkpoint drift")
        prev.write(
            dest,
            dict(
                mode=mode,
                seed=seed,
                compiler=c,
                masks=masks,
                elapsed_ns=elapsed,
                optimizer_ns=opt,
                stages=ns,
                calls=calls,
                loss=losses,
                gradient=norms,
                eval=scores,
                sha256=prev.sha(ckpt),
                windows=ref["windows"],
            ),
        )
        print(seed, mode, 245760e9 / sum(elapsed), flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=("build", "calibrate", "train"))
    ap.add_argument("l1", type=Path)
    ap.add_argument("work", type=Path)
    args = ap.parse_args()
    ROOT.mkdir(exist_ok=True)
    if args.mode == "build":
        build(args.l1, args.work)
    else:
        engines = {c: Engine(args.work, c) for c in ("gcc", "icx")}
        (train if args.mode == "train" else calibrate)(args.l1, args.work, engines)
