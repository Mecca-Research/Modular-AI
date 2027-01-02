"""Replay Phase 2 on the pinned binary, then compare tied-source reduction."""

import argparse
import ctypes
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
P2 = HERE.parent / "bcir-intel-phase2"
sys.path.insert(0, str(P2))
from wedge import prev, require, placement, fields, weights, observer


def compile_stable(l1, work):
    from bcir.toolchain import unit_options

    source = prev.V3 / "bcir_avx2_mixer_engine.c"
    identity = prev.read(prev.REF / "build.json")
    require(prev.sha(source) == identity["engine"], "engine changed")
    text = source.read_text()
    start = "            bcir_asm_avx2_wedge_bwd_pool("
    require(text.count(start) == 1, "backward anchor")
    hook = """            if (l == 0 && bcir_tied_wedge(B, T, R, tokens, BT, a->wz, BT*R,
                        m->dp_buf, BT*P, m->dc_buf, BT*R)) return -1;
"""
    code = work / "engine.c"
    code.write_text(
        text.replace(start, hook + start).replace(
            '#include "bcir_tensor.h"',
            '#include "bcir_tensor.h"\n#include "bcir_intel_projection.h"',
        )
    )
    objects = [l1 / (k + ".o") for k in ("bcir_asm_avx2", "bcir_tensor", "bcir_decoder_train")]

    def link(name, objs):
        target = work / name
        subprocess.run(
            ["gcc", "-shared", "-Wl,-z,defs", *objs, "-lm", "-pthread", "-o", target], check=True
        )
        return target

    check = link("verified.so", [*objects, l1 / "bcir_avx2_mixer_engine.o"])
    require(prev.sha(check) == identity["binary"], "historical objects")
    flags = unit_options(["bcir_asm_avx2.c", "bcir_tensor.c", "bcir_decoder_train.c"], "gcc")
    require(list(flags) == identity["flags"], "trainer flags")
    for src, obj, opts in (
        (code, "engine.o", [*flags, "-march=haswell"]),
        (
            Path("runtime/c/bcir_intel_projection.c"),
            "tie.o",
            unit_options(["bcir_intel_projection.c"], "gcc"),
        ),
    ):
        subprocess.run(
            [
                "gcc",
                "-std=gnu11",
                "-fPIC",
                "-I",
                "runtime/c",
                "-I",
                prev.V3,
                *opts,
                "-c",
                src,
                "-o",
                work / obj,
            ],
            check=True,
        )
    return link("stable.so", [*objects, work / "engine.o", work / "tie.o"])


def smooth_floor(l1, work):
    """Modify only the outer-product denominator, with its matching derivative."""
    src = Path("runtime/c/bcir_asm_avx2.c")
    require(
        prev.sha(src) == prev.read(prev.REF / "build.json")["runtime"][src.name], "wedge source"
    )
    text = src.read_text()
    for old, new in [
        ("sqrt(nrm2 > 1e-12 ? nrm2 : 1e-12)", "sqrt(nrm2 + 1e-12)"),
        (
            "if (nrm2 > 1e-12) {\n                double nrm = sqrt(nrm2);",
            "if (1) {\n                double nrm = sqrt(nrm2 + 1e-12);",
        ),
    ]:
        require(text.count(old) == 1, "smooth floor anchor")
        text = text.replace(old, new)
    source = work / "floor.c"
    source.write_text(text)
    target = work / "smooth.so"
    flags = prev.read(prev.REF / "build.json")["flags"]
    subprocess.run(
        [
            "gcc",
            "-shared",
            "-std=gnu11",
            "-fPIC",
            "-I",
            "runtime/c",
            *flags,
            "-Wl,-z,defs",
            source,
            l1 / "bcir_tensor.o",
            l1 / "bcir_decoder_train.o",
            work / "engine.o",
            work / "tie.o",
            "-lm",
            "-pthread",
            "-o",
            target,
        ],
        check=True,
    )
    return target


def run(l1, work, resume, fresh=False):
    import numpy as np
    import stage1_bcir_vs_jax_train as tr

    work.mkdir(parents=True, exist_ok=True)
    out = HERE / ("fresh" if fresh else "matched")
    out.mkdir(exist_ok=True)
    data = prev.verify(l1)
    cfg = prev.read(prev.REF / "WG11_gNorm_t1.json")["config"]
    host = placement.probe()
    require(
        host and host.signature == "GenuineIntel/6/207/2" and (0, 2) in host.candidates(),
        "training topology",
    )
    binary = compile_stable(l1, work)
    libs = {"control": tr.load_lib(l1 / "libbcir_amix_v3.so"), "stable": tr.load_lib(binary)}
    if fresh:
        smooth = smooth_floor(l1, work)
        libs["smooth"] = tr.load_lib(smooth)
        subprocess.run([sys.executable, HERE / "derivative.py", work], check=True)
    read = observer(work)
    read.phase2_row.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    read.phase2_row.restype = ctypes.POINTER(ctypes.c_float)
    lengths = np.fromfile(data / "tok_byte_lens.u8", dtype=np.uint8)
    splits = {
        k: tr.load_u16_shard(data / (k + ".bin"), n, 256, i, stride_eval=True)
        for i, (k, n) in enumerate((("dev", 128), ("test_bcir", 64), ("test_gpt", 128)), 1)
    }
    rates = np.r_[
        tr.cosine_lrs(120, peak_lr=2.5e-3, warmup=20, min_ratio=0.1), np.full(120, 0.00025)
    ]

    def make(seed, mode, arm):
        mixers = [
            {"plain": "wedge", "unmasked": "wedge_gnorm"}.get(mode, m)
            if m == "wedge_gnorm_t1"
            else m
            for m in cfg["mixers"]
        ]
        spec = tr.make_spec(
            mixers=mixers,
            vocab=4096,
            width=256,
            heads=4,
            kvheads=2,
            ff=640,
            batch=8,
            time=256,
            feat_dim=cfg["feat_dim"],
            feat_gate=cfg["feat_gate"],
            threads=2,
            seed=seed,
            mup_d_base=128,
        )
        return tr.AmixModel(libs[arm], spec)

    def evaluate(m):
        results = {}
        for k, (x, y) in splits.items():
            r = m.eval_dataset(x.reshape(-1, 8, 256), y.reshape(-1, 8, 256), lengths)
            results[k] = {j: round(r[j], 5) for j in ("ce", "acc", "bpb")}
        return results

    with placement._mask((0, 2)):
        for seed in (404, 505, 606) if fresh else prev.SEEDS:
            with make(seed, "norm", "control") as init:
                common = {
                    k: v.copy()
                    for k, v in fields(init, init.weights_view()).items()
                    if not k.endswith(".o_norm")
                }
            x, y = tr.load_u16_shard(data / "train.bin", 240 * 8, 256, seed * 1009)
            digest = hashlib.sha256(x.tobytes() + y.tobytes()).hexdigest()
            same = (x[:, 0] == x[:, 1]).reshape(240, 8)
            events = [i + 1 for i, v in enumerate(same) if v.any()]
            first = min(events, default=241)
            for mode in ("norm", "plain", "unmasked") if fresh else ("norm", "plain"):
                ref = (
                    dict(windows=digest, common=weights(common))
                    if fresh
                    else prev.read(P2 / f"wg11/{mode}-{seed}.json")
                )
                require(
                    digest == ref["windows"] and weights(common) == ref["common"],
                    "paired corpus and initialization",
                )
                order = (
                    ["stable", "control"]
                    if (seed == 202) != (mode == "norm")
                    else ["control", "stable"]
                )
                if fresh:
                    order = {
                        "norm": ["control", "stable", "smooth"],
                        "plain": ["control", "stable"],
                        "unmasked": ["stable"],
                    }[mode]
                for arm in order:
                    tag = f"{mode}-{seed}-{arm}"
                    target = out / (tag + ".json")
                    path = work / (tag + ".amixckpt")
                    if (
                        resume
                        and target.exists()
                        and path.exists()
                        and prev.read(target)["sha256"] == prev.sha(path)
                    ):
                        continue
                    print(tag, events, flush=True)
                    losses, gn, ns, opt, energy = [], [], [], [], {}
                    positions = []
                    with make(seed, mode, arm) as m:
                        current = fields(m, m.weights_view())
                        for k, v in common.items():
                            np.copyto(current[k], v)
                        require(
                            weights({k: current[k] for k in common}) == ref["common"],
                            "paired weights",
                        )
                        masks = sorted(
                            sorted(os.sched_getaffinity(int(p.name)))
                            for p in Path("/proc/self/task").iterdir()
                        )
                        require(masks == [[0], [2]], "worker placement")
                        for step, lr in enumerate(rates, 1):
                            lo = 8 * (step - 1)
                            start = time.perf_counter_ns()
                            loss = m.loss_backward(x[lo : lo + 8], y[lo : lo + 8])
                            main = time.perf_counter_ns() - start
                            if fresh:
                                dz = np.ctypeslib.as_array(
                                    read.phase2_row(m.ptr, 6), shape=(8, 256, 22)
                                )
                                positions.append(
                                    np.sqrt(
                                        np.square(dz, dtype=np.float64).sum(axis=(0, 2))
                                    ).tolist()
                                )
                            if step in events:
                                buf = np.ctypeslib.as_array(
                                    read.phase2_gradient(m.ptr), shape=(m.n_params,)
                                )
                                tensors = fields(m, buf)
                                energy[step] = {
                                    k: float(np.sqrt(np.square(tensors[k], dtype=np.float64).sum()))
                                    for k in ("embed", "L0.wedge_z")
                                }
                            start = time.perf_counter_ns()
                            norm = m.opt_step(
                                lr, beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1.0
                            )
                            opt.append(time.perf_counter_ns() - start)
                            ns.append(main + opt[-1])
                            losses.append(loss)
                            gn.append(norm)
                            require(np.isfinite(norm) and np.isfinite(loss), "nonfinite")
                            if not fresh and (arm == "control" or step <= first):
                                require(ref["loss"][step - 1] == loss, "loss drift")
                            if not fresh and (arm == "control" or step < first):
                                require(ref["norm"][step - 1] == norm, "gradient drift")
                            if step in events:
                                print(tag, step, norm, energy[step], flush=True)
                            if step == 120:
                                prefix = evaluate(m)
                        final = evaluate(m)
                        m.save_checkpoint(path)
                    with make(seed, mode, arm) as check:
                        check.load_checkpoint(path)
                        require(evaluate(check) == final, "reload drift")
                    if not fresh and (arm == "control" or not events):
                        require(
                            prev.sha(path) == ref["sha256"]
                            and final == ref["step240"]
                            and prefix == ref["step120"],
                            "historical state drift",
                        )
                    if fresh:
                        np.save(
                            out / (tag + ".npy"),
                            np.asarray(positions, dtype="<f8"),
                            allow_pickle=False,
                        )
                        if arm == "stable" and mode != "unmasked":
                            control = prev.read(out / f"{mode}-{seed}-control.json")
                            require(
                                losses[:first] == control["loss"][:first]
                                and gn[: first - 1] == control["norm"][: first - 1],
                                "prefix drift",
                            )
                            if not events:
                                require(prev.sha(path) == control["sha256"], "untied drift")
                    prev.write(
                        target,
                        dict(
                            arm=arm,
                            source=prev.sha(HERE / "FRESH.md")
                            if fresh
                            else prev.sha(P2 / f"wg11/{mode}-{seed}.json"),
                            seed=seed,
                            mode=mode,
                            windows=digest,
                            common=ref["common"],
                            masks=masks,
                            loss=losses,
                            norm=gn,
                            ns=ns,
                            optimizer_ns=opt,
                            events=energy,
                            step120=prefix,
                            step240=final,
                            bytes=path.stat().st_size,
                            sha256=prev.sha(path),
                            binary=prev.sha(
                                smooth
                                if arm == "smooth"
                                else binary
                                if arm == "stable"
                                else l1 / "libbcir_amix_v3.so"
                            ),
                        ),
                    )
                    print(tag, final, round(491520e9 / sum(ns), 1), flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("l1", type=Path)
    ap.add_argument("work", type=Path)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--fresh", action="store_true")
    a = ap.parse_args()
    run(a.l1, a.work, a.resume, a.fresh)
