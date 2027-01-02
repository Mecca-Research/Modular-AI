"""B0 gradient conversion at exactly one boundary. Run from the BCIR root."""

import argparse
import ctypes as ct
import hashlib
import math
import subprocess
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
PRIOR = HERE.parents[1] / "bcir-intel-phase3"
sys.path[:0] = [str(HERE.parent), str(PRIOR), str(Path.cwd())]
from bcir.toolchain import unit_options
from train4 import (
    CPU,
    controller,
    evaluate,
    masks,
    native,
    placement,
    prev,
    require,
    spec,
    tr,
)

FORMATS = {"fused": 0, "fp32": 0, "fp16": 1, "bf16": 2, "q8_8": 3}
GRAD = [
    "zero_before",
    "bad_before",
    "bad_after",
    "changed",
    "zeroed",
    "beyond_range",
    "below_min",
    "subnormal_after",
]
OPT = ["moved", "intended", "lost_update", "moved_zero_g", "still_live_g", "m1_zero", "m2_zero"]
NORMS = ["before", "converted", "error", "peak"]


def compile_probe(work):
    require(
        prev.sha(prev.V3 / "bcir_avx2_mixer_engine.c")
        == prev.read(prev.REF / "build.json")["engine"],
        "source drift",
    )
    target = work / "audit.so"
    subprocess.run(
        [
            "gcc",
            "-std=gnu11",
            "-fPIC",
            "-shared",
            "-fvisibility=hidden",
            "-ffunction-sections",
            "-fdata-sections",
            "-Wl,--gc-sections,-z,defs",
            "-I",
            prev.V3,
            "-I",
            "runtime/c",
            *unit_options(["bcir_asm_avx2.c"], "gcc"),
            "-O3",
            "-march=haswell",
            "-fno-fast-math",
            "-ffp-contract=off",
            "-fno-math-errno",
            HERE / "audit.c",
            "-lm",
            "-o",
            target,
        ],
        check=True,
    )
    f = ct.CDLL(str(target))
    ptr = ct.c_void_p
    f.fp4_round.argtypes = [ct.c_int, ct.c_size_t, ptr, ptr, ptr, ptr]
    f.fp4_cached.argtypes = [ptr]
    f.fp4_save.argtypes = [ptr, ct.c_size_t, ptr]
    f.fp4_audit.argtypes = [ptr, ct.c_size_t, ptr, ct.c_double, ct.c_double, ptr, ptr]
    f.fp4_mode.argtypes = []
    f.fp4_mode.restype = ct.c_uint
    return f


def project(probe, arm, source, target):
    counts = (ct.c_uint64 * len(GRAD))()
    norms = (ct.c_double * len(NORMS))()
    rc = probe.fp4_round(
        FORMATS[arm],
        source.size,
        source.ctypes.data,
        target.ctypes.data if target is not None else None,
        counts,
        norms,
    )
    require(rc == 0, f"rounding status {rc}")
    return {**dict(zip(GRAD, counts, strict=True)), **dict(zip(NORMS, norms, strict=True))}


def edges(probe):
    """Both directions, ties-to-even, gradual underflow, saturation and nonfinites."""
    cases = {
        "fp16": [
            (2**-25, 0),
            (3 * 2**-25, 2**-23),
            (2**-24, 2**-24),
            (2**-14, 2**-14),
            (1 + 2**-11, 1),
            (1 + 3 * 2**-11, 1 + 2**-9),
            (65504, 65504),
            (65536, 65504),
        ],
        "bf16": [
            (2**-134, 0),
            (3 * 2**-134, 2**-132),
            (2**-133, 2**-133),
            (2**-126, 2**-126),
            (1 + 2**-8, 1),
            (1 + 3 * 2**-8, 1 + 2**-6),
            (float(np.finfo("f4").max), float.fromhex("0x1.fep127")),
        ],
        "q8_8": [
            (2**-9, 0),
            (3 * 2**-9, 2**-7),
            (2**-8, 2**-8),
            (1 + 2**-9, 1),
            (1 + 3 * 2**-9, 1 + 2**-7),
        ],
        "fp32": [(2**-149, 2**-149), (2**-126, 2**-126), (1, 1)],
    }
    report = {}
    for arm, data in cases.items():
        points = [(0.0, 0.0), (-0.0, 0.0)] + [(s * x, s * y) for s in (1, -1) for x, y in data]
        if arm == "q8_8":
            points += [(128, 127.99609375), (-128, -128), (-129, -128)]
        source, expected = (np.array(a, dtype="f4") for a in zip(*points, strict=True))
        output = np.empty_like(source)
        row = project(probe, arm, source, output)
        require(np.array_equal(output, expected), arm + " edge mismatch")
        invalid = np.array([np.inf, -np.inf, np.nan], dtype="f4")
        bad = project(probe, arm, invalid, invalid.copy())
        require(bad["bad_before"] == bad["bad_after"] == 3, "failed nonfinite detector")
        report[arm] = {
            "pairs": [
                [float(x).hex(), float(y).hex()] for x, y in zip(source, output, strict=True)
            ],
            "nonfinite": bad["bad_before"],
            "saturated": row["beyond_range"],
            "zeroed": row["zeroed"],
        }
    return report


def update(m, read, probe, saved, arm, lr):
    source = np.ctypeslib.as_array(read.phase2_gradient(m.ptr), shape=(m.n_params,))
    require(probe.fp4_cached(m.ptr) == 1, "fused norm missing before observation")
    raw_digest = hashlib.sha256(source).hexdigest()
    target = None
    if arm != "fused":
        # This public call invalidates the fused dW norm, including for the
        # scalar FP32 control where the component values remain unchanged.
        target = m.grads_view()
        require(target.ctypes.data == source.ctypes.data, "different storage")
    row = project(probe, arm, source, target)
    require(probe.fp4_cached(m.ptr) == int(arm == "fused"), "cached norm")
    require(row["bad_before"] == row["bad_after"] == 0, "nonfinite gradient")
    require(probe.fp4_save(m.ptr, m.n_params, saved.ctypes.data) == 0, "snapshot")
    norm = m.opt_step(lr, beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1)
    if arm == "fused":
        require(math.isclose(norm, row["converted"], rel_tol=1e-9), "fused norm")
    else:
        require(norm == row["converted"], f"stale norm {norm!r} vs {row['converted']!r}")
    counts = (ct.c_uint64 * len(OPT))()
    example = (ct.c_double * 5)()
    rc = probe.fp4_audit(m.ptr, m.n_params, saved.ctypes.data, lr, norm, counts, example)
    require(rc == 0, f"AdamW shadow failed {rc}")
    result = {**row, "gradient": norm, **dict(zip(OPT, counts, strict=True))}
    result["raw_sha256"] = raw_digest
    result["weights_sha256"] = hashlib.sha256(m.weights_view()).hexdigest()
    if result["lost_update"]:
        idx, g, old, proposal, neighbor = example
        require(
            old != proposal and 2 * abs(proposal - old) <= abs(neighbor - old),
            "store rounding example",
        )
        result["example"] = [int(idx), g, old, proposal, neighbor]
    return result


def run(l1, build, work, smoke, arms, output):
    output.mkdir(exist_ok=True, parents=True)
    hardware = native.hardware()
    work.mkdir(parents=True, exist_ok=True)
    require(all(name in FORMATS for name in arms), "unknown rounding arm")
    read = native.observer(work)
    probe = compile_probe(work)
    control = probe.fp4_mode() & ~63
    tests = edges(probe)
    print("Edge cases verified. MXCSR control", hex(control), flush=True)
    ref = prev.read(native.ROOT / "phase3-101.json")
    with np.load(PRIOR / "b0-train.npz", allow_pickle=False) as windows:
        tokens = windows["101"]
    x, y = tokens[:, :256].astype("<u4"), tokens[:, 1:].astype("<u4")
    digest = hashlib.sha256(x.tobytes() + y.tobytes()).hexdigest()
    require(digest == ref["windows"], "training windows")
    rates = tr.cosine_lrs(120, peak_lr=2.5e-3, warmup=20, min_ratio=0.1)
    for arm in arms:
        path = work / (arm + ".amixckpt")
        with placement._mask(CPU):
            engine, route = controller(build, "phase3", hardware)
            config = spec(101)
            with tr.AmixModel(engine.lib, config) as m:
                require(not m.spec.use_f16c_adamw, "unexpected moment format")
                result = {
                    "arm": arm,
                    "seed": 101,
                    "windows": digest,
                    "route": route,
                    "binary": engine.digest,
                    "parameters": m.n_params,
                    "initial": hashlib.sha256(m.weights_view().tobytes()).hexdigest(),
                    "mxcsr_control": control,
                    "steps": [],
                }
                saved = np.empty((3, m.n_params), dtype="f4")
                for i, lr in enumerate(rates[:1] if smoke else rates):
                    s = slice(8 * i, 8 * (i + 1))
                    loss = m.loss_backward(x[s], y[s])
                    require(math.isfinite(loss), "nonfinite loss")
                    item = update(m, read, probe, saved, arm, lr)
                    if arm == "fused":
                        require(
                            loss == ref["loss"][i] and item["gradient"] == ref["gradient"][i],
                            "fused drift",
                        )
                    if not i:
                        result["masks"] = masks()
                        require(all(s and set(s) <= set(CPU) for s in result["masks"]), "placement")
                    result["steps"].append({"loss": loss, **item})
                    if smoke or i % 30 == 29:
                        print(
                            arm,
                            i + 1,
                            loss,
                            item["gradient"],
                            item["zeroed"],
                            item["lost_update"],
                            flush=True,
                        )
                if smoke:
                    continue
                m.save_checkpoint(path)
            require((probe.fp4_mode() & ~63) == control, "FP mode drift")
            result.update(bytes=path.stat().st_size, sha256=prev.sha(path))
            result["eval"], result["scripts"] = evaluate(l1, work, path, 101)
            if arm == "fused":
                require(
                    ref["sha256"] == result["sha256"] and ref["eval"] == result["eval"],
                    "reference state",
                )
            prev.write(output / (arm + ".json"), result)
            print(arm, result["eval"]["test_bcir"], flush=True)
    # Positive control for the lost-store diagnostic. A fresh model and
    # deliberately tiny rate keep this stress test outside every trajectory.
    with placement._mask(CPU):
        engine, _ = controller(build, "phase3", hardware)
        with tr.AmixModel(engine.lib, spec(101)) as m:
            loss = m.loss_backward(x[:8], y[:8])
            saved = np.empty((3, m.n_params), dtype="f4")
            stress = update(m, read, probe, saved, "fp32", 1e-10)
            require(loss == ref["loss"][0] and stress["lost_update"] > 0, "positive control")
            tests["stress"] = {"loss": loss, "learning_rate": 1e-10, **stress}
    if not smoke:
        prev.write(output / "edges.json", tests)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("l1", type=Path)
    p.add_argument("build", type=Path)
    p.add_argument("work", type=Path)
    p.add_argument("--out", type=Path, default=HERE)
    p.add_argument("--smoke", action="store_true")
    p.add_argument("--arms", nargs="+", choices=list(FORMATS), default=list(FORMATS))
    args = p.parse_args()
    run(args.l1, args.build, args.work, args.smoke, args.arms, args.out)
