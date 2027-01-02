"""No corpus required. Run a shape replica on the available Intel host."""

from array import array
import ctypes as ct
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import random
from statistics import median
import subprocess
import sys
import tempfile
import time

sys.path[:0] = [str(Path.cwd()), str(Path(__file__).resolve().parent.parent / "bcir-intel-phase2")]
import interference
from database.tools.intel_driver.phase3 import layout


def tile(directory):
    from bcir.toolchain import unit_options

    source = "bcir_intel_tiles.c"
    path = Path(directory) / "tile.so"
    subprocess.run(
        [
            "gcc",
            "-std=gnu11",
            "-fPIC",
            "-shared",
            *unit_options([source], "gcc"),
            Path("runtime/c") / source,
            "-lm",
            "-o",
            path,
        ],
        check=True,
    )
    lib = ct.CDLL(str(path))
    run = lib.bcir_tile_update
    run.argtypes = [ct.c_uint] * 2 + [ct.c_size_t] * 4 + [ct.c_void_p, ct.c_size_t] * 4
    tiers = [i for i in range(1, 4) if lib.bcir_tile_tiers() & (1 << i)]
    rng = random.Random(330)

    def data(n):
        return array("f", (rng.randint(-100000, 100000) / 65536 for _ in range(n)))

    results = []
    for op, m, k, n, ta in (
        ("q", 192, 256, 256, 0),
        ("ff", 192, 256, 688, 0),
        ("dx", 96, 688, 256, 0),
        ("dw", 96, 2048, 256, 1),
        ("vocab", 48, 256, 4096, 0),
    ):
        a, w, out = data(m * k), data(k * n), array("f", [0]) * (m * n)
        args = (
            ta,
            m,
            k,
            n,
            m if ta else k,
            *a.buffer_info(),
            *w.buffer_info(),
            None,
            0,
            *out.buffer_info(),
        )
        if run(0, *args):
            raise ValueError("scalar shape")
        ref = out.tobytes()
        times = {str(i): [] for i in tiers}
        for repeat in range(12):
            rng.shuffle(tiers)
            for i in tiers:
                out[0] = float("nan")
                start = time.perf_counter_ns()
                rc = run(i, *args)
                elapsed = time.perf_counter_ns() - start
                if rc or out.tobytes() != ref:
                    raise ValueError("blocked tile differs from scalar")
                if repeat:
                    times[str(i)].append(elapsed)
        results.append(
            dict(
                operation=op,
                shape=[m, k, n],
                reference=hashlib.sha256(ref).hexdigest(),
                median_ns={key: median(v) for key, v in times.items()},
            )
        )
    return results


def run():
    h = interference.observed_host(True)
    cores = layout.topology()
    if not h or not cores or "avx2" not in h.flags or "fma" not in h.flags:
        return {"skip": "requires an Intel Linux runner with AVX2, FMA and visible topology"}
    with tempfile.TemporaryDirectory() as directory:
        with interference.placement._mask((h.allowed[0],)):
            samples = tile(directory)
        q = interference.summary(interference.run(h, directory, True))
    return dict(
        templates=samples, cores=[asdict(c) for c in cores], placement=layout.place(cores), q15=q
    )


if __name__ == "__main__":
    print("PHASE3_REPLICA " + json.dumps(run(), separators=(",", ":")))
