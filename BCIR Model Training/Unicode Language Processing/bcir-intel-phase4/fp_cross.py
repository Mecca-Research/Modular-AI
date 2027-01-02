"""Matched storage/compute crossover and isolated projection checks on real normalized inputs."""

import ctypes as ct
from fractions import Fraction
from pathlib import Path
import random
import sys
import subprocess
from time import perf_counter_ns as timer

import numpy as np
from bcir.kbcir.precision_contracts import higham_dot_gamma
from graph4 import (
    ROOT,
    CPU,
    controller,
    decode,
    inputs,
    native,
    placement,
    prev,
    reference,
    require,
)


def probes(l1, work, w):
    # Take four genuine scored positions from each prompt, with the same
    # input for every weight choice. A single real-valued upstream graph.
    values = {}
    for _, x, _, n in inputs(l1, work)[:24]:
        captured = {}
        reference(x[None], w, captured)
        for key, tensor in captured.items():
            values.setdefault(key, []).extend(tensor[0, np.linspace(0, n - 1, 4, dtype=int)])
    return {k: np.ascontiguousarray(v, dtype=np.float32) for k, v in values.items()}


def source(k):
    if k == "lm_head":
        return "final_norm"
    prefix, role = k.split(".")
    return prefix + (".norm2" if role in ("wgate", "wup") else ".norm1")


def native_mm(e, x, w):
    m, k = x.shape
    n = w.shape[0]
    require(k == 256 and w.shape[1] == k and n % 16 == 0, "tile geometry")
    b = np.ascontiguousarray(w.reshape(n // 16, 16, k).transpose(0, 2, 1))
    out = np.empty((m, n), np.float32)
    f = e.lib.bcir_tile_update
    f.argtypes = [ct.c_uint] * 2 + [ct.c_size_t] * 4 + [ct.c_void_p, ct.c_size_t] * 4
    args = (
        3,
        0,
        m,
        k,
        n,
        k,
        x.ctypes.data,
        x.size,
        b.ctypes.data,
        b.size,
        None,
        0,
        out.ctypes.data,
        out.size,
    )

    def run():
        require(f(*args) == 0, "tile failure")
        return out

    return run, (x, b), {"primitive": "KERN_20 tier 3", "precision": "f32"}


def ov_mm(core, x, w, hint):
    import openvino as ov
    from openvino import opset13 as op

    arg = op.parameter(list(x.shape), np.float32)
    mm = op.matmul(arg, op.constant(w), False, True)
    model = core.compile_model(
        ov.Model([mm], [arg]),
        "CPU",
        {
            "INFERENCE_PRECISION_HINT": getattr(ov.Type, hint),
            "INFERENCE_NUM_THREADS": 1,
            "NUM_STREAMS": 1,
            "ENABLE_CPU_PINNING": False,
        },
    )
    req = model.create_infer_request()

    def run():
        return req.infer({0: x}, share_inputs=True, share_outputs=True)[0]

    nodes = []
    for n in model.get_runtime_model().get_ordered_ops():
        rt = n.get_rt_info()
        if "primitiveType" in rt and rt["layerType"].value not in ("Input", "Output", "Const"):
            nodes.append([rt[k].value for k in ("layerType", "primitiveType", "runtimePrecision")])
    return run, model, dict(nodes=nodes, requested=hint)


def test(work, l1):
    hardware = native.hardware()
    engine, _ = controller(work, "gcc", hardware)
    plans = prev.read(ROOT / "plans.json")
    with np.load(work / "weights.npz") as f:
        full = {k: w.astype("f8") for k, w in f.items()}
    xmap = probes(l1, work, full)
    rng = random.Random(444)
    rows = []
    with placement._mask((CPU[0],)):
        import openvino as ov

        core = ov.Core()
        for tag in ("nc0", "nc2048", "nc512", "nc192", "nc64", "bf16"):
            plan = plans[tag]
            payload = memoryview((work / (tag + ".weights")).read_bytes())
            for key, (off, n) in plan["offsets"].items():
                if key != "lm_head" and key.rsplit(".", 1)[-1] not in (
                    "wq",
                    "wk",
                    "wv",
                    "wgate",
                    "wup",
                ):
                    continue
                x = xmap[source(key)]
                factor = Fraction(float(np.max(abs(full[source(key)])))) * 256
                require(
                    np.max(np.sum(abs(x.astype("f8")), axis=1)) <= float(factor),
                    "normalization bound",
                )
                original = full[key]
                w = decode(payload[off : off + n], original.shape, plan["choices"][key])
                error = Fraction(float(abs(original - w).max()))
                wmax = Fraction(float(abs(w).max()))
                # The limits are conservative absolute bounds. 256 explicit
                # FMAs on BCIR, allow separately rounded multiplies and adds
                # on vendor paths. Include FP64 reference rounding.
                real = x.astype("f8") @ original.T
                rebuilt = x.astype("f8") @ w.astype("f8").T
                reference_floor = (
                    factor * (wmax + error) * higham_dot_gamma(512, Fraction(1, 2**53))
                )
                storage = factor * error
                actual = float(abs(real - rebuilt).max())
                require(actual <= float(storage + 2 * reference_floor), "local storage violation")
                arms = ["bcir", "f32"] + (["bf16", "f16"] if tag == "nc0" else [])
                rng.shuffle(arms)
                for arm in arms:
                    start = timer()
                    run, keep, meta = (
                        native_mm(engine, x, w) if arm == "bcir" else ov_mm(core, x, w, arm)
                    )
                    setup = timer() - start
                    result = run().copy()
                    times = []
                    for _ in range(13):
                        start = timer()
                        run()
                        times.append(timer() - start)
                    # Keep the input panel alive through the last native call.
                    del run, keep
                    require(result.dtype == np.float32 and np.isfinite(result).all(), "FP output")
                    observed = float(abs(real - result).max())
                    compute = float(abs(rebuilt - result).max())
                    strict = (
                        factor
                        * wmax
                        * higham_dot_gamma(256 if arm == "bcir" else 512, Fraction(1, 2**24))
                    )
                    limit = storage + reference_floor + strict
                    if arm == "bcir":
                        require(observed <= float(limit), "FP32 native envelope")
                    rows.append(
                        dict(
                            arm=arm,
                            plan=tag,
                            weight=key,
                            storage=plan["choices"][key],
                            outputs=int(result.size),
                            setup_ns=setup,
                            ns=times,
                            implementation=meta,
                            input_scale=str(factor),
                            delta=str(error),
                            peak=str(wmax),
                            storage_max=actual,
                            total_max=observed,
                            execution_max=compute,
                            storage_bound=str(storage),
                            fp32_limit=str(limit),
                            inside_fp32=observed <= float(limit),
                            zeros=int(((result == 0) & (real != 0)).sum()),
                        )
                    )
            print(tag, len(rows), flush=True)
    prev.write(
        ROOT / "contracts.json",
        dict(
            rows=rows,
            host=hardware[0].signature,
            inputs=96,
            binary=engine.digest,
            version=ov.__version__,
            capabilities=core.get_property("CPU", "OPTIMIZATION_CAPABILITIES"),
        ),
    )


if __name__ == "__main__":
    l1, work = map(Path, sys.argv[1:3])
    test(work, l1)
    extras = ["ov-nc2048", "ov-nc512", "ov-nc192", "ov-nc64", "ov-expanded-fp16", "ov-sdpa-fp16"]
    order = [(a, b) for a in extras for b in (1, 8)]
    random.Random(487).shuffle(order)
    prev.write(ROOT / "crossover-order.json", order)
    for arm, b in order:
        subprocess.run(
            [sys.executable, Path(__file__).with_name("graph4.py"), l1, work, arm, str(b)],
            check=True,
        )
