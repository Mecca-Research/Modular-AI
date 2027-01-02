"""Single-worker layout sensitivity. Controlled row pitches, same values and FLOP count."""

import ctypes as ct
from collections import Counter
import hashlib
from pathlib import Path
import random
import re
import subprocess
import sys
import time
from dataclasses import asdict

import numpy as np

from native import hardware, layout, Engine, CPU, ROOT, prev, require, placement


def code(obj):
    text = subprocess.check_output(
        ["objdump", "-d", "--no-show-raw-insn", "-M", "intel", obj], text=True
    )
    by_symbol = {}
    for section in re.split(r"(?m)^[0-9a-f]+ <", text)[1:]:
        name, listing = section.split(">:", 1)
        inst = [s.split(":", 1)[1].strip() for s in listing.splitlines() if ":" in s]
        c = Counter(i.split()[0] for i in inst if i)
        by_symbol[name] = dict(
            instructions=len(inst),
            fma_ps=sum(v for k, v in c.items() if k.startswith("vfmadd") and k.endswith("ps")),
            zmm=sum("zmm" in i for i in inst),
            zmm_stack_refs=sum("zmm" in i and "[rsp" in i for i in inst),
            broadcasts=sum("broadcast" in i or "1to16" in i for i in inst),
        )
    return dict(sha256=prev.sha(obj), symbols=by_symbol)


def extra(work):
    from bcir.toolchain import unit_options

    src = "bcir_intel_tiles.c"
    builds = {}
    for c in ("gcc", "icx"):
        for factor in (1, 2, 4):
            name = f"{c}-{factor}"
            obj = work / (name + "u.o")
            dll = work / (name + "u.so")
            subprocess.run(
                [
                    c,
                    "-std=gnu11",
                    "-fPIC",
                    *(["-fp-model=precise"] if c == "icx" else []),
                    *unit_options([src], "gcc"),
                    f"-DBCIR_TILE_UNROLL={factor}",
                    "-c",
                    Path("runtime/c") / src,
                    "-o",
                    obj,
                ],
                check=True,
            )
            subprocess.run([c, "-shared", "-Wl,-z,defs", obj, "-lm", "-o", dll], check=True)
            builds[name] = (ct.CDLL(str(dll)), code(obj))
    return builds


def run(work, sweep=False):
    host, cores = hardware()
    lock = prev.read(ROOT / "calibration.json")
    funcs = {}
    counts = {}
    engines = {c: Engine(work, c) for c in lock["compilers"]}
    for c, e in engines.items():
        require(lock["compilers"][c] == [e.compiler, e.digest], "stale calibration")
        f = e.lib.bcir_tile_update
        f.argtypes = [ct.c_uint] * 2 + [ct.c_size_t] * 4 + [ct.c_void_p, ct.c_size_t] * 4
        funcs[c] = f
        counts[c] = {k: code(work / f"{c}-{k}.o") for k in ("projection", "tiles")}
    if sweep:
        builds = extra(work)
        abi = funcs["gcc"].argtypes
        funcs = {name: x[0].bcir_tile_update for name, x in builds.items()}
        for f in funcs.values():
            f.argtypes = abi
        counts = {name: x[1] for name, x in builds.items()}
    l1 = next(c for c in cores[0].caches if c.level == 1)
    rng = np.random.default_rng(374)
    shuffle = random.Random(213)
    rows = []
    with placement._mask((CPU[0],)):
        for transpose, k in ((0, 256), (1, 2048)):
            m, n = 96, 256
            h, w = (k, m) if transpose else (m, k)
            values = rng.standard_normal((h, w), dtype="f")
            packed = rng.standard_normal((k, n), dtype="f")
            out = np.empty((m, n), dtype="f")
            data = {}
            for stride in (256, 272, 688, 704, 4096, 4112):
                # Hold base alignment, input values and allocation policy fixed.
                storage = np.empty(h * stride + 16, dtype="f")
                offset = (-storage.ctypes.data % 64) // 4
                a = storage[offset : offset + h * stride].reshape(h, stride)
                a.fill(0)
                a[:, :w] = values
                data[stride] = a

            def invoke(
                c, t, s, data=data, transpose=transpose, m=m, k=k, n=n, packed=packed, out=out
            ):
                a = data[s]
                args = (
                    t,
                    transpose,
                    m,
                    k,
                    n,
                    s,
                    a.ctypes.data,
                    a.size,
                    packed.ctypes.data,
                    packed.size,
                    None,
                    0,
                    out.ctypes.data,
                    out.size,
                )
                start = time.perf_counter_ns()
                status = funcs[c](*args)
                ns = time.perf_counter_ns() - start
                require(status == 0, "tile failure")
                return ns

            invoke("gcc-4" if sweep else "gcc", 0, 256)
            reference = out.tobytes()
            plan = [(c, t, s) for c in funcs for t in (1, 2, 3) for s in data]
            samples = {v: [] for v in plan}
            for repeat in range(12):
                shuffle.shuffle(plan)
                for case in plan:
                    ns = invoke(*case)
                    require(out.tobytes() == reference, "pitch parity")
                    if repeat:
                        samples[case].append(ns)
            for (c, t, s), ns in samples.items():
                rows.append(
                    dict(
                        compiler=c,
                        tier=t,
                        pitch=s,
                        transpose=transpose,
                        m=m,
                        k=k,
                        n=n,
                        footprint=layout.footprint(t, min(k, 448), s, l1),
                        ns=ns,
                        output=hashlib.sha256(reference).hexdigest(),
                    )
                )
    prev.write(
        ROOT / ("unroll.json" if sweep else "pitch.json"),
        dict(host=asdict(host), cpu=CPU[0], static=counts, rows=rows),
    )
    print("pitch parity", len(rows), "cells")


if __name__ == "__main__":
    run(Path(sys.argv[1]), "--sweep" in sys.argv)
