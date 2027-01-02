"""Exact head-locality probe over BCIR #860 kernels. Development inputs only for pricing."""

import ctypes as ct
import json
import random
import shlex
import subprocess
from array import array
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from time import perf_counter_ns as clock

HERE = Path(__file__).resolve().parent
LAYOUTS = ((64, 8, 64), (2048, 8, 64), (8192, 4, 128), (32768, 8, 64), (131072, 8, 64))
HORIZONS = (1, 4, 16, 64)
TIERS = {0: "avx512z", 1: "avx512y", 2: "avx2", 4: "scalar"}


def compile_probe(work):
    source = Path.cwd() / "tools/silicon/ham_isa_bench"
    pin = HERE.parents[1] / "bcir-intel-phase2" / "ham_profile.json"
    expected = json.loads(pin.read_bytes())["tools_sha256"]
    for name, digest in expected.items():
        if sha256((source / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"unrecognized #860 source {name}")
    lines = (source / "build.sh").read_text(encoding="utf-8").splitlines()
    (common,) = (shlex.split(line)[0][2:].split() for line in lines if line.startswith("C="))
    objects = []
    for line in lines:
        if line.startswith("gcc $C ") and "-c kern_" in line:
            args = shlex.split(line)[2:]
            out = work / args[-1]
            subprocess.run(["gcc", "-fPIC", *common, *args[:-1], out], cwd=source, check=True)
            objects.append(out)
    if len(objects) != 6:
        raise ValueError("missing HAM object")
    lib = work / "heads.so"
    subprocess.run(
        [
            "gcc",
            "-fPIC",
            "-shared",
            "-Wl,-z,defs",
            *common,
            "-march=x86-64",
            "-mtune=generic",
            "-I",
            source,
            HERE / "read.c",
            *objects,
            "-lpthread",
            "-lm",
            "-o",
            lib,
        ],
        check=True,
    )
    return lib


def image(layout, seed):
    # Exact sums in each reduction order. Different line patterns exercise
    # the token sequence in addition to the head offset.
    rng = random.Random(seed)
    period = min(256, layout.tokens)
    pattern = array("f", [0.0]) * (period * layout.stride // 4)
    for i in range(0, len(pattern), 16):
        pattern[i + rng.randrange(16)] = 1.0 + rng.randrange(2)
    raw = pattern.tobytes()
    ref = b"".join(raw[i : i + layout.chunk] for i in range(0, len(raw), layout.stride))
    repeats = layout.tokens // period
    return raw * repeats, ref * repeats, int(sum(memoryview(ref).cast("f"))) * repeats


def experiment(lib, address, name, layout, reader, stream, prior):
    epoch = stream.Epoch(1, 7, 29, 11)
    cache = stream.HeadCache(layout, layout.head_size, reader)
    direct = lambda image: stream.View(image, 0, layout.stride)
    packed = lambda image: stream.View(layout.extract(image, 0), 0, layout.chunk)
    rng = random.Random(907)
    build_context = cache.scope(epoch, 0)

    def scan(view, n, expected):
        total = lib.scan_head(
            address, view.data, len(view.data), layout.tokens, layout.chunk, view.stride, n
        )
        if total != expected * n:
            raise ValueError("changed FP32 scan reduction")

    data, reference, expected = image(layout, 61)
    original, compact = direct(data), packed(data)
    if compact.data != reference:
        raise ValueError("conversion changed bytes")
    for v in (original, compact):
        scan(v, 1, expected)
    repeats = min(256, max(1, (512 << 10) // layout.head_size))
    samples = []
    for _ in range(9):
        start = clock()
        copy = packed(data)
        setup = clock() - start
        if copy.data != reference:
            raise ValueError("extraction parity")
        order = [("direct", original), ("packed", compact)]
        rng.shuffle(order)
        ns = {}
        for operation, view in order:
            start = clock()
            scan(view, repeats, expected)
            ns[operation] = max(1, round((clock() - start) / repeats))
        samples.append((ns["direct"], ns["packed"], setup))
    price = stream.Price(build_context, tuple(samples))
    minimum = price.minimum
    del data, original, compact, copy, reference, order, view
    data, reference, expected = image(layout, 83)
    if layout.extract(data, 0) != reference:
        raise ValueError("held-out byte mismatch")
    evaluation = []
    for _ in range(5):
        horizons = list(HORIZONS)
        rng.shuffle(horizons)
        for count in horizons:
            arms = ["token", "force", "priced"]
            rng.shuffle(arms)
            ns = {}
            for arm in arms:
                cache.invalidate()
                start = clock()
                if arm == "token":
                    view = direct(data)
                elif arm == "force":
                    view = packed(data)
                else:
                    view = cache.view(data, 0, epoch, count, price)
                scan(view, count, expected)
                ns[arm] = clock() - start
                if arm == "priced":
                    chosen = view.stride == layout.chunk
                    if chosen != price.use(build_context, count):
                        raise ValueError("unexpected layout")
                if view.stride == layout.chunk and view.data != reference:
                    raise ValueError("changed KV bytes")
                del view
            evaluation.append(dict(count=count, order=arms, converted=chosen, ns=ns))
    return dict(
        isa=name,
        shape=asdict(layout),
        phase2=prior,
        minimum=minimum,
        development=samples,
        repeats=repeats,
        evaluation=evaluation,
        head_sha256=sha256(reference).hexdigest(),
        sum=expected,
    )


def measure(profile, work, stream):
    from database.tools.intel_driver import placement

    path = compile_probe(work)
    lib = ct.CDLL(str(path))
    lib.available.argtypes, lib.available.restype = (ct.c_uint,), ct.c_void_p
    lib.scan_head.argtypes = (ct.c_void_p, ct.c_char_p, *([ct.c_size_t] * 5))
    lib.scan_head.restype = ct.c_double
    digest = sha256(path.read_bytes()).hexdigest()
    cpu = profile.topology.host.allowed[0]
    results = []
    layouts = [stream.KV(*s) for s in LAYOUTS]
    previous = {
        s: profile.head_layout(footprint=s.stride * s.tokens, heads=s.heads, head_bytes=s.chunk)
        for s in layouts
    }
    with placement._mask((cpu,)):
        for tier, name in TIERS.items():
            address = lib.available(tier)
            if not address:
                continue
            for layout in layouts:
                r = experiment(
                    lib, address, name, layout, f"{digest}/{name}/{cpu}", stream, previous[layout]
                )
                results.append(r)
                print("layout", name, layout, r["minimum"], flush=True)
    if profile.topology != stream.ham.probe():
        raise ValueError("topology changed")
    return dict(cpu=cpu, library_sha256=digest, cases=results)
