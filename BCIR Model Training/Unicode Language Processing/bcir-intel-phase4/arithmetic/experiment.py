"""Single-worker arithmetic replay. Run from BCIR after capture.py in the same work directory."""

import argparse
import ctypes as ct
import gzip
import hashlib
import json
import os
from pathlib import Path
import random
import re
import subprocess
import time

import numpy as np

from check import MODES, audit, verify_control, INSTRUCTIONS
from capture import HERE, require, prev, CPU, placement

POINTER = ct.c_void_p
UINT = ct.c_uint
CALLS = 16
BLOCKS = 19


def build(work):
    obj = work / "original/gcc-tiles.o"
    target = work / "dots.so"
    flags = [
        "-std=gnu11",
        "-fPIC",
        "-O3",
        "-fno-tree-vectorize",
        "-march=haswell",
        "-ffp-contract=off",
        "-fno-math-errno",
        "-Wall",
        "-Wextra",
        "-Werror",
    ]
    subprocess.run(
        [
            "gcc",
            *flags,
            "-shared",
            "-Wl,-z,defs",
            "-I",
            "runtime/c",
            HERE / "dots.c",
            obj,
            "-lm",
            "-o",
            target,
        ],
        check=True,
    )
    evidence = {}
    for function, expressions in INSTRUCTIONS.items():
        listing = subprocess.check_output(
            ["objdump", "-d", "--no-show-raw-insn", "--disassemble=" + function, target], text=True
        ).splitlines()
        evidence[function] = []
        for expr in expressions:
            found = next((line.strip() for line in listing if re.search(expr, line)), None)
            require(found, "missing instruction " + function + " " + expr)
            evidence[function].append(found)
    lib = ct.CDLL(str(target.resolve()))
    lib.measure.argtypes = [UINT, UINT, UINT, POINTER, POINTER, POINTER, POINTER, UINT]
    lib.measure.restype = lib.control.restype = UINT
    lib.verify.argtypes = [POINTER, POINTER, UINT, ct.c_float, ct.c_float, POINTER, POINTER]
    return lib, dict(
        compiler=subprocess.check_output(["gcc", "--version"], text=True).splitlines()[0],
        flags=flags,
        binary=prev.sha(target),
        tiles=prev.sha(obj),
        instructions=evidence,
    )


def graph(a, b, c, out):
    import openvino as ov
    from openvino import opset13 as op

    n, k = a.shape
    args = [
        op.parameter([n, 1, d], np.float32, name=name)
        for d, name in ((k, "left"), (k, "right"), (1, "base"))
    ]
    dot = op.matmul(*args[:2], False, True, name="dot")
    add = op.add(dot, args[2], name="plus")
    compiled = ov.Core().compile_model(
        ov.Model([add], args, "paired_dots"),
        "CPU",
        {
            "INFERENCE_PRECISION_HINT": ov.Type.f32,
            "INFERENCE_NUM_THREADS": 1,
            "NUM_STREAMS": 1,
            "PERF_COUNT": False,
            "ENABLE_CPU_PINNING": False,
            "CPU_DENORMALS_OPTIMIZATION": False,
        },
    )
    req = compiled.create_infer_request()
    for i, buf in enumerate((a, b, c)):
        req.set_input_tensor(i, ov.Tensor(buf.reshape(n, 1, -1), shared_memory=True))
    req.set_output_tensor(ov.Tensor(out.reshape(n, 1, 1), shared_memory=True))
    nodes = []
    for node in compiled.get_runtime_model().get_ordered_ops():
        info = node.get_rt_info()
        if info["layerType"].value not in ("Input", "Output"):
            nodes.append(
                {
                    key: info[key].value
                    for key in (
                        "originalLayersNames",
                        "primitiveType",
                        "runtimePrecision",
                        "layerType",
                    )
                }
            )

    def invoke():
        return req.infer(share_outputs=True)[0]

    require(np.shares_memory(invoke(), out), "unshared result")
    return invoke, dict(
        nodes=nodes,
        threads=int(compiled.get_property("INFERENCE_NUM_THREADS")),
        streams=int(compiled.get_property("NUM_STREAMS")),
    )


def panel(lib, rows, vectors, k, values, rng, smoke):
    indices = [j for j, r in enumerate(rows) if r["k"] == k]
    a, b = np.stack([vectors[j] for j in indices], axis=1)
    c = np.array([rows[j]["base"] for j in indices], dtype=np.float32)
    out = np.empty_like(c)
    n = len(indices)
    require(all(x.flags.c_contiguous for x in (a, b, c)), "non-contiguous input")
    for i, j in enumerate(indices):
        high = ct.c_double()
        raw = ct.create_string_buffer(10)
        rc = lib.verify(
            a[i].ctypes.data, b[i].ctypes.data, k, c[i], rows[j]["result"], ct.byref(high), raw
        )
        require(rc == 0, f"tile tier drift at row {j}, status {rc}")
        values["raw64"][j] = high.value
        values["raw80"][j] = raw.raw.hex()
    invoke, ops = graph(a, b, c, out)
    args = (n, k, a.ctypes.data, b.ctypes.data, c.ctypes.data, out.ctypes.data)
    snapshots = {}
    flags = {}
    checks = {}
    for m, name in enumerate(MODES):
        out.fill(np.nan)
        if name == "openvino":
            invoke()
        else:
            flags[name] = lib.measure(m, *args, 1)
        require(np.isfinite(out).all(), "nonfinite result " + name)
        snapshots[name] = out.copy()
        for j, v in zip(indices, out, strict=True):
            values[name][j] = float(v)
    checks["before"] = lib.control()
    verify_control(checks["before"])
    # Per-request Python calls use prebound tensors or ctypes pointers and
    # preallocated FP32 outputs. The C-only inner loop amortizes a single
    # ctypes call and does the same work CALLS times.
    modes = [
        (name, m, kind)
        for m, name in enumerate(MODES)
        for kind in (("api",) if name == "openvino" else ("api", "inner"))
    ]
    elapsed = {
        key: {name: [] for name, _, kind in modes if kind == key} for key in ("api", "inner")
    }
    for rep in range(3 if smoke else BLOCKS + 2):
        rng.shuffle(modes)
        for name, m, kind in modes:
            out.fill(np.nan)
            start = time.perf_counter_ns()
            if name == "openvino":
                for _ in range(CALLS):
                    invoke()
            elif kind == "api":
                for _ in range(CALLS):
                    lib.measure(m, *args, 1)
            else:
                lib.measure(m, *args, CALLS)
            wall = time.perf_counter_ns() - start
            if rep >= 2:
                elapsed[kind][name].append(wall)
            require(out.tobytes() == snapshots[name].tobytes(), "unstable result " + name)
    checks["after"] = lib.control()
    verify_control(checks["after"])
    print("K", k, "dots", n, "flags", flags, "graph", ops, flush=True)
    return dict(k=k, n=n, ops=ops, control=checks, flags=flags, ns=elapsed)


def run(work, smoke):
    root = work if smoke else HERE
    record = prev.read(root / "capture.json")
    rows = record["rows"]
    raw = gzip.decompress((root / "operands.f32.gz").read_bytes())
    require(hashlib.sha256(raw).hexdigest() == record["vectors"], "corrupt capture")
    vectors = []
    p = 0
    for r in rows:
        k = r["k"]
        vectors.append(np.frombuffer(raw, dtype="<f4", offset=p, count=2 * k).reshape(2, k))
        p += 8 * k
    require(p == len(raw), "unused data")
    lib, metadata = build(work)
    values = {key: [None] * len(rows) for key in (*MODES, "raw64", "raw80")}
    rng = random.Random(4061)
    with placement._mask((CPU[0],)):
        import openvino as ov

        groups = [
            panel(lib, rows, vectors, k, values, rng, smoke) for k in sorted({r["k"] for r in rows})
        ]
        masks = sorted(
            sorted(os.sched_getaffinity(int(p.name))) for p in Path("/proc/self/task").iterdir()
        )
    result = dict(
        build=metadata,
        openvino=ov.__version__,
        groups=groups,
        calls=CALLS,
        blocks=1 if smoke else BLOCKS,
        masks=masks,
        values=values,
    )
    (root / "measurements.json").write_text(
        json.dumps(result, separators=(",", ":"), allow_nan=False) + "\n"
    )
    report = audit(root, smoke)
    prev.write(root / "summary.json", report)
    print("verified", len(rows), "dots", flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("work", type=Path)
    ap.add_argument("--smoke", action="store_true")
    args = ap.parse_args()
    run(args.work, args.smoke)
