"""Follow-up. Fixed FP16 scale and persistent signed fixed-point residuals."""

import argparse
import ctypes as ct
import hashlib
import math
import os
import random
import subprocess
import time
from pathlib import Path
from unittest.mock import patch

import numpy as np

import run as base
from run import CPU, HERE, PRIOR, native, placement, prev, require, tr

MODES = ("fp16", "scaled_fp16", "q8_8", "q8_8_ef")
ARMS = (MODES[1], MODES[3])


def compile_vector(work):
    target = work / "rescue.so"
    subprocess.run(
        [
            "gcc",
            "-std=c11",
            "-fPIC",
            "-shared",
            "-O3",
            "-march=haswell",
            "-fno-fast-math",
            "-ffp-contract=off",
            "-fno-math-errno",
            HERE / "rescue.c",
            "-lm",
            "-o",
            target,
        ],
        check=True,
    )
    library = ct.CDLL(str(target))
    library.round_vector.argtypes = [ct.c_int, ct.c_size_t] + [ct.c_void_p] * 3
    library.verify_vector.argtypes = [ct.c_int, ct.c_size_t] + [ct.c_void_p] * 8
    return library


def reference(arm, source, prior):
    """Reference conversions for the bounded transfer and timing panel."""
    if arm in ("fp16", "scaled_fp16"):
        factor = 1024 if arm == "scaled_fp16" else 1
        return (source * factor).astype("f2").astype("f4") / factor, None
    u = source + prior if arm == "q8_8_ef" else source
    value = np.rint(u * 256).astype("i2").astype("f4") / 256
    return value, u - value if arm == "q8_8_ef" else None


def vector_inputs(arm, source, dest, carry):
    return (MODES.index(arm), source.size, source.ctypes.data, dest.ctypes.data, carry.ctypes.data)


def reject_invalid(lib):
    for arm in MODES:
        x = np.zeros(8, dtype="f4")
        y = x.copy()
        c = x.copy()
        args = vector_inputs(arm, x, y, c)
        cap = 65504 if arm == "fp16" else (65504 / 1024 if arm == "scaled_fp16" else 32767 / 256)
        x[-1] = cap
        require(lib.round_vector(*args) == 0, "rejected representable limit")
        for invalid in (cap + 1, -65536, np.inf, np.nan):
            x[-1] = invalid
            require(lib.round_vector(*args) == -3, "accepted invalid conversion")
    return True


def measure(lib, source):
    n = source.size
    dest = np.zeros(n, dtype="f4")
    carry = np.zeros(n, dtype="f4")
    oracle = np.zeros(n, dtype="f4")
    args = {arm: vector_inputs(arm, source, dest, carry) for arm in MODES}
    samples = []
    rng = random.Random(601)
    with placement._mask((CPU[0],)):
        require(os.sched_getaffinity(0) == {CPU[0]}, "timing placement")
        for rep in range(-2, 21):
            order = list(MODES)
            rng.shuffle(order)
            for arm in order:
                values = args[arm]
                start = time.perf_counter_ns()
                rc = lib.round_vector(*values)
                duration = time.perf_counter_ns() - start
                require(rc == 0, "conversion")
                expected, feedback = reference(arm, source, oracle)
                require(np.array_equal(dest, expected), "gradient mismatch")
                if feedback is not None:
                    require(np.array_equal(carry, feedback), "residual mismatch")
                    oracle = feedback
                samples.append([rep, arm, duration])
    return {
        "parameters": n,
        "source": hashlib.sha256(source).hexdigest(),
        "cpu": CPU[0],
        "samples": samples,
        "edge_rejections": reject_invalid(lib),
    }


class Converter:
    """This state is local to a single fresh model. Only carry affects training."""

    def __init__(self, lib, n):
        self.lib = lib
        self.carry = np.zeros(n, dtype="f4")
        self.history = np.zeros(n, dtype="f8")
        self.naive = np.zeros(n, dtype="f8")

    def __call__(self, probe, arm, source, target):
        need_feedback = arm == "q8_8_ef"
        raw = source.copy()
        prior = self.carry.copy() if need_feedback else self.carry
        rc = self.lib.round_vector(*vector_inputs(arm, raw, target, self.carry))
        require(rc == 0, f"range or nonfinite gradient in {arm}")
        counters = (ct.c_uint64 * 9)()
        stats = (ct.c_double * 9)()
        rc = self.lib.verify_vector(
            MODES.index(arm),
            raw.size,
            raw.ctypes.data,
            target.ctypes.data,
            prior.ctypes.data,
            self.carry.ctypes.data,
            self.history.ctypes.data,
            self.naive.ctypes.data,
            counters,
            stats,
        )
        require(rc == 0, f"conversion reference {rc}")
        counts = (
            "zero_before",
            "changed",
            "zeroed",
            "below_min",
            "subnormal_after",
            "created",
            "plain_zeroed",
            "recovered",
            "deferred",
        )
        norms = (
            *base.NORMS,
            "cumulative_error",
            "plain_cumulative_error",
            "residual_norm",
            "max_residual",
            "max_imbalance",
        )
        return {
            **dict(zip(counts, counters, strict=True)),
            **dict(zip(norms, stats, strict=True)),
            "bad_before": 0,
            "bad_after": 0,
            "beyond_range": 0,
            "projected_sha256": hashlib.sha256(target).hexdigest(),
        }


def rescue(l1, build, work, smoke):
    hardware = native.hardware()
    scratch = work / "rescue"
    scratch.mkdir(exist_ok=True, parents=True)
    lib = compile_vector(scratch)
    read = native.observer(scratch)
    probe = base.compile_probe(scratch)
    control = probe.fp4_mode() & ~63
    require(control == 0x1F80, "FP control")
    with np.load(PRIOR / "b0-train.npz", allow_pickle=False) as data:
        tokens = data["101"]
    x, y = tokens[:, :256].astype("<u4"), tokens[:, 1:].astype("<u4")
    digest = hashlib.sha256(x.tobytes() + y.tobytes()).hexdigest()
    require(digest == prev.read(native.ROOT / "phase3-101.json")["windows"], "windows")
    rates = tr.cosine_lrs(120, peak_lr=2.5e-3, warmup=20, min_ratio=0.1)
    tape = None
    for arm in ARMS:
        path = work / (arm + ".amixckpt")
        with placement._mask(CPU):
            engine, route = base.controller(build, "phase3", hardware)
            with tr.AmixModel(engine.lib, base.spec(101)) as m:
                convert = Converter(lib, m.n_params)
                result = {
                    "arm": arm,
                    "seed": 101,
                    "windows": digest,
                    "route": route,
                    "binary": engine.digest,
                    "parameters": m.n_params,
                    "mxcsr_control": control,
                    "initial": hashlib.sha256(m.weights_view()).hexdigest(),
                    "persistent_bytes": convert.carry.nbytes if arm == "q8_8_ef" else 0,
                    "steps": [],
                }
                saved = np.empty((3, m.n_params), dtype="f4")
                # Use the unmodified primary optimizer audit with a run-local
                # replacement for the conversion stage alone.
                with patch.object(base, "project", convert):
                    for i, lr in enumerate(rates[:2] if smoke else rates):
                        s = slice(8 * i, 8 * (i + 1))
                        loss = m.loss_backward(x[s], y[s])
                        require(math.isfinite(loss), "nonfinite loss")
                        if tape is None:
                            tape = np.ctypeslib.as_array(
                                read.phase2_gradient(m.ptr), shape=(m.n_params,)
                            ).copy()
                        row = base.update(m, read, probe, saved, arm, lr)
                        result["steps"].append({"loss": loss, **row})
                        if i == 0:
                            result["masks"] = base.masks()
                            require(
                                all(mask and set(mask) <= set(CPU) for mask in result["masks"]),
                                "placement",
                            )
                        if smoke or i % 30 == 29:
                            print(arm, i + 1, loss, row["zeroed"], row["recovered"], flush=True)
                require((probe.fp4_mode() & ~63) == control, "mode drift")
                if smoke:
                    continue
                m.save_checkpoint(path)
            result.update(bytes=path.stat().st_size, sha256=prev.sha(path))
            result["eval"], result["scripts"] = base.evaluate(l1, work, path, 101)
            prev.write(HERE / (arm + ".json"), result)
    if not smoke:
        prev.write(HERE / "conversion.json", measure(lib, tape))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("l1", type=Path)
    p.add_argument("build", type=Path)
    p.add_argument("work", type=Path)
    p.add_argument("--smoke", action="store_true")
    a = p.parse_args()
    rescue(a.l1, a.build, a.work, a.smoke)
