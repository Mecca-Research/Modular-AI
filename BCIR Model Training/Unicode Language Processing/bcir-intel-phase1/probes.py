"""Target-specific, open-data diagnostics. Never selects a deployed kernel."""

import ctypes as ct
import os
import platform
import random
import re
import subprocess
import tempfile
from array import array
from pathlib import Path
from statistics import median
from time import perf_counter_ns as clock

from phase import ROOT, c, lab

FLAGS = "-O3 -march=native -mtune=emeraldrapids -mprefer-vector-width=512 -funroll-loops".split()


def assembly(so, names):
    s = subprocess.check_output(
        ["objdump", "-d", "-M", "intel", "--no-show-raw-insn", so], text=True
    )
    groups = {}
    for name in names:
        start = s.index("<" + name + ">:")
        body = s[start:].split("\n\n")[0].splitlines()[1:]
        stack = [
            line
            for line in body
            if re.search(r"[xyz]mm\d+", line) and re.search(r"\[(rsp|rbp)[+\-\]]", line)
        ]
        joined = "\n".join(body)
        groups[name] = dict(
            instructions=len(body),
            frame_references=len(stack),
            frame_examples=[x.strip() for x in stack[:2]],
            vzeroupper=[x.strip() for x in body if "vzeroupper" in x],
            calls=sum("call " in x for x in body),
            counts={
                k: joined.count(k)
                for k in (
                    "vpdpwssd",
                    "vpdpbusd",
                    "vpmaddwd",
                    "vpcompressb",
                    "vpshufb",
                    "vfmadd",
                    "vbroadcastss",
                    "{1to16}",
                    "prefetcht0",
                )
            },
        )
    return groups


def quant(t):
    return array("b", ((1 if x >= 0 else -1) * ((abs(x) * 127 + 16383) // 32767) for x in t))


def rank(lib, q, docs):
    values = (ct.c_int32 * len(docs))()
    lib.distances(q.tobytes(), b"".join(v.tobytes() for v in docs), len(docs), values)
    oracle = [sum((a - b) ** 2 for a, b in zip(q, v, strict=True)) for v in docs]
    c.require(list(values) == oracle, "int8 kernel drift")
    return oracle


def headers(lib, raw):
    expected = bytes(x for x in raw if x & 192 != 128)
    out = ct.create_string_buffer(len(raw) + 1)
    n = lib.headers(raw, len(raw), out)
    c.require(
        out.raw[:n] == expected and out.raw[n:] == bytes(len(raw) + 1 - n), "UTF-8 header drift"
    )
    return n


def compare(lib):
    import domain
    from intel_driver import evidence
    from unicode import offline_rag as rag

    a, b = array("b", [-127, 0, 127, -1] * 64), array("b", [127, 0, -127, 1] * 64)
    rank(lib, a, [a, b])
    for n in range(129):
        headers(lib, ("ก𐐀aé" + "x" * n).encode())
    for profile, group in lab.batches(lab.split()):
        raw, tasks = lab.bundle(group)
        h = headers(lib, raw)
        queries = [domain.extract(t[1]) for _, t in tasks]
        with lab.catalog(profile, raw) as (engine, _):
            names = dict.fromkeys((rag.key(q.subject), rag.key(q.relation)) for q in queries if q)
            req = {p: engine._request(p, rag.MODES["hybrid"], 3) for p in names}
            ids = rag.lookup._current(engine.index, next(iter(req.values()))).rows
            oracle = list(evidence._rank(engine, req, ids, None))
            batch = next(evidence.batches(engine, req, ids))
            dense, structured = [array("h", x) for x in batch._args[:2]]
            docs = [
                quant(dense[i * 128 : i * 128 + 128] + structured[i * 128 : i * 128 + 128])
                for i in ids
            ]
            top = order = sets = support = costs = ties = 0
            for (pair, request), truth in zip(req.items(), oracle, strict=True):
                scores = rank(lib, quant(request.q[0][1].codes + request.q[1][1].codes), docs)
                pairs = sorted(zip(scores, ids, strict=True))
                got = [i for _, i in pairs[:3]]
                want = [i for i, _ in truth.matches]
                top += got[0] == want[0]
                order += got == want
                sets += set(got) == set(want)
                ties += pairs[0][0] == pairs[1][0]
                costs += sum(
                    s * 32767**2 != t * 127**2
                    for (s, _), (_, t) in zip(pairs[:3], truth.matches, strict=True)
                )
                selected = next((i for i in got if engine.catalog.facts[i].pair == pair), None)
                support += selected == truth.selected
            yield dict(
                profile=profile,
                queries=len(names),
                rows=len(ids),
                first=top,
                ordered=order,
                unordered=sets,
                ties=ties,
                selected=support,
                changed_costs=costs,
                bytes=len(raw),
                headers=h,
            )


def timing(operations, count, rng):
    values = {k: [] for k in operations}
    for repeat in range(12):
        keys = list(operations)
        rng.shuffle(keys)
        for k in keys:
            run, expected = operations[k]
            start = clock()
            value = run()
            elapsed = clock() - start
            c.require(value == expected, "wrong read")
            if repeat:
                values[k].append(elapsed)
    return {
        k: dict(ns=times, count=count, median_ns=median(times) / count)
        for k, times in values.items()
    }


def layout(lib, rng):
    out = {}
    for size in (4096, 131072):
        for n in (8, 24):
            ids = list(range(n))
            rng.shuffle(ids)
            order = dict(zip(ids, ids[1:] + ids[:1], strict=True))
            count = 24000 * n
            ops = {}
            for stride in (size, size + 64):
                step = stride // 4
                a = (ct.c_uint32 * (n * step))()
                for i, k in order.items():
                    a[i * step] = k * step
                ops[str(stride)] = (lambda a=a, count=count: lib.walk(a, count), 0)
            out[f"{size}/{n}"] = timing(ops, count, rng)
    n = 2**18
    ids = list(range(n))
    rng.shuffle(ids)
    ix = (ct.c_uint32 * n)(*ids)
    buf = (ct.c_uint32 * (16 * n))()
    for i in range(n):
        buf[16 * i + i % 16] = i % 251
    expected = sum(i % 251 for i in ids)
    ops = {
        str(lead): (lambda lead=lead: lib.gather(buf, ix, n, lead), expected) for lead in (0, 2, 3)
    }
    out["indexed_16MiB"] = timing(ops, n, rng)
    return out


def projection(lib, rng):
    def floats(size):
        return (ct.c_float * size)(*(rng.uniform(-1, 1) for _ in range(size)))

    for _ in range(32):
        x, w, b = floats(4 * 128), floats(128 * 64), floats(64)
        v, ref = (ct.c_float * 256)(), (ct.c_float * 256)()
        lib.project(x, w, b, v)
        lib.reference(x, w, b, ref)
        c.require(bytes(v) == bytes(ref), "projection drift")
    return 32 * 256


def run(tmp):
    flags = set(Path("/proc/cpuinfo").read_text().split())
    required = {"avx512_vnni", "avx512f", "avx512bw", "avx512_vbmi2", "fma"}
    c.require(required <= flags, "this disposable experiment requires VNNI, VBMI2 and FMA")
    so = tmp / "probes.so"
    subprocess.run(
        [
            "gcc",
            *FLAGS,
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-shared",
            "-fPIC",
            ROOT / "probes.c",
            "-lm",
            "-o",
            so,
        ],
        check=True,
    )
    lib = ct.CDLL(str(so))
    ptr, size = ct.c_void_p, ct.c_size_t
    lib.distances.argtypes, lib.distances.restype = [ptr, ptr, size, ptr], None
    lib.headers.argtypes, lib.headers.restype = [ptr, size, ptr], size
    lib.walk.argtypes, lib.walk.restype = [ptr, size], ct.c_uint32
    lib.gather.argtypes, lib.gather.restype = [ptr, ptr, size, size], ct.c_uint32
    lib.project.argtypes = lib.reference.argtypes = [ptr] * 4
    lib.project.restype = lib.reference.restype = None
    rng = random.Random(719)
    data = dict(
        compiler=subprocess.check_output(["gcc", "--version"], text=True).splitlines()[0],
        flags=FLAGS,
        linux=platform.release(),
        cpu=sorted(os.sched_getaffinity(0)),
        features=sorted(f for f in flags if f.startswith(("avx512", "amx"))),
        layout=layout(lib, rng),
        projection=projection(lib, rng),
        assembly=assembly(so, ["distances", "gather", "headers", "project"]),
    )
    lab.load_models()
    from intel_driver import scan

    data["production"] = assembly(scan.build(tmp), ["run_" + t for t in scan.TIERS])
    data["ablation"] = list(compare(lib))
    c.save(ROOT / "probes.json", data)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as td:
        run(Path(td))
