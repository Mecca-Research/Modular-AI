"""Supplemental numerical graph experiment. See GRAPH_PROTOCOL.md."""

from collections import Counter
from fractions import Fraction
import hashlib
from pathlib import Path
import random
import statistics
import subprocess
import sys
from time import perf_counter_ns as timer

import numpy as np

from database.tools.intel_driver.phase4.precision import Image, projection_plan
from infer4 import panels, ov4
from matched import fields
from tune import HERE, native, controller, CPU, placement, prev, require, spec, tr

ROOT = HERE / "graph"
FORMATS = ("fp32", "fp16", "bf16", "s8")
BUDGETS = (0, 2048, 512, 192, 64)
VENDOR = ("expanded", "sdpa", "expanded-bf16", "sdpa-bf16")
SELECT = (0, 24, 152, 216)
INDICES = list(range(24)) + [j for i in SELECT[1:] for j in range(i, i + 8)]


def tensor_bytes(w, fmt):
    if fmt == "fp32":
        return w.tobytes()
    if fmt == "fp16":
        return w.astype("<f2").tobytes()
    if fmt == "bf16":
        u = w.view("<u4")
        return ((u + (0x7FFF + ((u >> 16) & 1))) >> 16).astype("<u2").tobytes()
    require(fmt == "s8", "unknown storage")
    # Exact binary powers. The exponent is shared across one output row.
    scales = np.ceil(np.log2(np.maximum(np.max(np.abs(w), axis=1).astype("f8"), 2.0**-100) / 127))
    require(scales.min() >= -126 and scales.max() <= 127, "scale out of range")
    code = np.rint(np.ldexp(w.astype("f8"), -scales[:, None].astype(int)))
    require(np.max(np.abs(code)) <= 127, "overflow")
    return scales.astype("i1").tobytes() + code.astype("i1").tobytes()


def decode(buf, shape, fmt):
    if fmt == "s8":
        scales = np.frombuffer(buf, "i1", shape[0])
        data = np.frombuffer(buf, "i1", offset=shape[0]).reshape(shape).astype("f4")
        return np.ldexp(data, scales[:, None])
    if fmt == "bf16":
        return (np.frombuffer(buf, "<u2").astype("<u4") << 16).view("<f4").reshape(shape)
    return (
        np.frombuffer(buf, "<f2" if fmt == "fp16" else "<f4")
        .astype("f4", copy=False)
        .reshape(shape)
    )


def catalog(w):
    bank = {}
    for key, x in w.items():
        bank[key] = {}
        for fmt in (
            FORMATS
            if key.rsplit(".", 1)[-1] in {"wq", "wk", "wv", "wgate", "wup", "lm_head"}
            else ("fp32",)
        ):
            buf = tensor_bytes(x, fmt)
            y = decode(buf, x.shape, fmt)
            require(np.isfinite(y).all(), "nonfinite reconstructed weight")
            # Check Sterbenz's condition whenever neither value is zero so
            # the binary difference is exact, including the selected max.
            live = (x != 0) & (y != 0)
            require(
                np.all((np.signbit(x) == np.signbit(y))[live])
                and np.all((abs(x) <= 2 * abs(y))[live])
                and np.all((abs(y) <= 2 * abs(x))[live]),
                "inexact difference",
            )
            peak = Fraction(float(max(abs(x).max(), abs(y).max())))
            delta = Fraction(float(abs(x.astype("f8") - y).max()))
            proof = hashlib.sha256(x.tobytes() + buf + y.tobytes()).hexdigest()
            bank[key][fmt] = (Image(fmt, len(buf), peak, delta, proof), buf)
    return bank


def selections(w, bank, den):
    choice = dict.fromkeys(w, "fp32")
    bounds = []

    def region(kind, norm, a, b=None):
        def options(key):
            return tuple(r[0] for r in bank[key].values()) if key else ()

        factor = Fraction(float(abs(w[norm]).max()))
        plan, tol = projection_plan(
            kind,
            options(a),
            options(b),
            width=256,
            gamma=factor,
            relative=Fraction(1, den) if den else 0,
        )
        choice[a] = plan.selected["left"].name
        if b:
            choice[b] = plan.selected["right"].name
        achieved = plan.output_bounds[kind if b else "left"].amount
        require(achieved <= tol.amount, "NC-3 contract")
        bounds.append(
            dict(
                kind=kind,
                left=a,
                right=b,
                gamma=str(factor),
                bound=str(achieved),
                tolerance=str(tol.amount),
                payload=plan.total_cost,
            )
        )

    for i in range(6):
        p = f"L{i}."
        region("attention", p + "norm1", p + "wq", p + "wk")
        region("projection", p + "norm1", p + "wv")
        region("swiglu", p + "norm2", p + "wgate", p + "wup")
    region("projection", "final_norm", "lm_head")
    return choice, bounds


def plan(work):
    with np.load(work / "weights.npz") as files:
        w = dict(files)
    bank = catalog(w)
    registry = {
        k: {
            fmt: dict(
                peak=str(img.peak), delta=str(img.delta), nbytes=img.nbytes, evidence=img.evidence
            )
            for fmt, (img, _) in row.items()
        }
        for k, row in bank.items()
    }
    prev.write(ROOT / "images.json", registry)
    variants = {f"nc{d}": selections(w, bank, d) for d in BUDGETS}
    variants.update(
        {
            fmt: ({k: fmt if fmt in opts else "fp32" for k, opts in bank.items()}, [])
            for fmt in FORMATS[1:]
        }
    )
    rows = {}
    for tag, (choices, bounds) in variants.items():
        require(
            sum(v != "fp32" for v in choices.values()) == 0 if tag == "nc0" else True, "lossless"
        )
        path = work / f"{tag}.weights"
        offsets = {}
        with path.open("wb") as dst:
            for k, fmt in choices.items():
                data = bank[k][fmt][1]
                offsets[k] = [dst.tell(), len(data)]
                dst.write(data)
        rows[tag] = dict(
            choices=choices,
            bounds=bounds,
            counts=dict(Counter(choices.values())),
            offsets=offsets,
            nbytes=path.stat().st_size,
            sha256=prev.sha(path),
        )
        print(tag, rows[tag]["counts"], rows[tag]["nbytes"], flush=True)
    prev.write(ROOT / "plans.json", rows)


def reference(x, w, capture=None):
    """Float64 eager B0 with causal masking and explicit grouped-query attention."""
    t = x.shape[1]
    mask = np.triu(np.ones((t, t), dtype=bool), 1)
    a = np.arange(t)[:, None] * (10000.0 ** (-np.arange(32) / 32))
    cs, sn = np.cos(a), np.sin(a)

    def norm(x, key):
        value = x / np.sqrt(np.mean(x * x, axis=-1, keepdims=True) + 1e-5) * w[key]
        if capture is not None:
            capture[key] = value
        return value

    def rot(v):
        lo, hi = np.split(v, 2, axis=-1)
        return np.concatenate((lo * cs - hi * sn, lo * sn + hi * cs), axis=-1)

    z = w["embed"][x]
    for i in range(6):
        p = f"L{i}."
        a = norm(z, p + "norm1")

        def heads(key, h, a=a, p=p):
            return (a @ w[p + key].T).reshape(len(x), t, h, 64).transpose(0, 2, 1, 3)

        q = rot(heads("wq", 4))
        k = np.repeat(rot(heads("wk", 2)), 2, axis=1)
        v = np.repeat(heads("wv", 2), 2, axis=1)
        scores = (q @ k.swapaxes(-2, -1)) / 8
        scores[:, :, mask] = -np.inf
        e = np.exp(scores - scores.max(axis=-1, keepdims=True))
        ctx = (e / e.sum(axis=-1, keepdims=True)) @ v
        z = z + ctx.transpose(0, 2, 1, 3).reshape(len(x), t, 256) @ w[p + "wo"].T
        a = norm(z, p + "norm2")
        g = a @ w[p + "wgate"].T
        z = z + (g / (1 + np.exp(-g)) * (a @ w[p + "wup"].T)) @ w[p + "wdown"].T
    return norm(z, "final_norm") @ w["lm_head"].T


def inputs(l1, work):
    return [r for i, r in enumerate(panels(l1, work)) if i in INDICES]


def higher(l1, work):
    data = inputs(l1, work)
    with np.load(work / "weights.npz") as files:
        w = {k: x.astype("f8") for k, x in files.items()}
    gold = np.lib.format.open_memmap(work / "fp64.npy", "w+", np.float64, (48, 256, 4096))
    for j in range(0, len(data), 2):
        gold[j : j + 2] = reference(np.stack([a for _, a, _, _ in data[j : j + 2]]), w)
    gold.flush()
    prev.write(
        ROOT / "reference.json",
        dict(
            gold=prev.sha(work / "fp64.npy"),
            indices=INDICES,
            weights=prev.sha(work / "weights.npz"),
            numpy=np.__version__,
        ),
    )


def score(v, y, ref):
    require(np.isfinite(v).all(), "numerical divergence")
    best = v.argmax(axis=1)
    n = len(y)
    delta = v - ref
    exact = ref.argmax(axis=1)

    def nll(z):
        m = z.max(axis=1)
        return float((m + np.log(np.exp(z - m[:, None]).sum(axis=1)) - z[np.arange(n), y]).sum())

    # A posteriori sufficient top-1 stability test for these outputs.
    winners = np.partition(ref, -2, axis=1)[:, -2:]
    safe = (winners[:, 1] - winners[:, 0]) > 2 * abs(delta).max(axis=1)
    require(np.all(best[safe] == exact[safe]), "margin bound violation")
    return dict(
        tokens=n,
        correct=int(sum(best == y)),
        agreed=int(sum(best == exact)),
        certified_sample_margins=int(safe.sum()),
        nll=nll(v.astype("f8")),
        ref_nll=nll(ref),
        max_error=float(abs(delta).max()),
        square=float(np.square(delta).sum()),
    )


def execute(l1, work, arm, b):
    hardware = native.hardware()
    data = inputs(l1, work)
    meta = prev.read(ROOT / "reference.json")
    require(prev.sha(work / "weights.npz") == meta["weights"], "model commitment")
    gold = np.load(work / "fp64.npy", mmap_mode="r")
    groups = {i: np.stack([v[1] for v in data[i : i + b]]) for i in range(0, len(data), b)}
    results = dict(arm=arm, batch=b, rows=[], samples=[])
    from contextlib import ExitStack

    with placement._mask(CPU), ExitStack() as stack:
        if arm in VENDOR or arm.startswith("ov-"):
            with np.load(work / "weights.npz") as f:
                arrays = dict(f)
            if arm.startswith("ov-nc"):
                image = arm[3:]
                row = prev.read(ROOT / "plans.json")[image]
                payload = memoryview((work / f"{image}.weights").read_bytes())
                require(hashlib.sha256(payload).hexdigest() == row["sha256"], "weight replay")
                for k, fmt in row["choices"].items():
                    off, n = row["offsets"][k]
                    arrays[k] = decode(payload[off : off + n], arrays[k].shape, fmt)
                results["payload_sha256"] = row["sha256"]
            flags = dict(sdpa="sdpa" in arm, bf16=arm.endswith("bf16"), fp16=arm.endswith("fp16"))
            forward, version, _ = ov4.graph(arrays, b, 256, **flags)

            def run(x):
                return forward(x).copy()

            results["version"] = version
        else:
            row = prev.read(ROOT / "plans.json")[arm]
            path = work / f"{arm}.weights"
            require(prev.sha(path) == row["sha256"], "payload")
            e, route = controller(work, "gcc", hardware)
            m = stack.enter_context(tr.AmixModel(e.lib, spec(101, b, 256)))
            target = fields(m, m.weights_view())
            require(target.keys() == row["choices"].keys(), "image coverage")
            payload = memoryview(path.read_bytes())

            def restore():
                for k, fmt in row["choices"].items():
                    off, n = row["offsets"][k]
                    target[k][:] = decode(payload[off : off + n], target[k].shape, fmt)

            restore()
            times = []
            for _ in range(5):
                now = timer()
                restore()
                times.append(timer() - now)
            results.update(restore=times, route=route, binary=e.digest)

            def run(x):
                return m.forward(x.view("u4"))

        run(groups[0])
        run(groups[24])
        rng = random.Random(445)
        for rep in range(3):
            order = list(groups)
            rng.shuffle(order)
            for i in order:
                x = groups[i]
                now = timer()
                z = run(x)
                ns = timer() - now
                results["samples"].append(dict(rep=rep, index=i, ns=ns))
                if rep == 0:
                    for j in range(i, i + b):
                        key, _, y, n = data[j]
                        q = score(z[j - i, :n], y[:n], gold[j, :n])
                        results["rows"].append(dict(index=j, key=key, **q))
        if arm in VENDOR or arm.startswith("ov-"):
            probe, config, stats = ov4.graph(arrays, b, 256, profile=True, **flags)
            probe(groups[0])
            results.update(profile=stats(), profile_version=config)
        if arm == "nc0" or arm in ("expanded", "sdpa"):
            require(max(r["max_error"] for r in results["rows"]) < 0.01, "FP64 cross-check")
        prev.write(ROOT / f"{arm}-{b}.json", results)
        print(
            arm,
            b,
            sum(q["tokens"] - q["agreed"] for q in results["rows"]),
            round(statistics.median(q["ns"] for q in results["samples"]) / 1e6, 3),
            flush=True,
        )


def main():
    l1, work = map(Path, sys.argv[1:3])
    ROOT.mkdir(exist_ok=True)
    if len(sys.argv) > 3:
        execute(l1, work, sys.argv[3], int(sys.argv[4]))
        return
    require(
        prev.sha(work / "weights.npz") == prev.read(HERE / "inference/reference.json")["weights"],
        "frozen state",
    )
    plan(work)
    higher(l1, work)
    jobs = [(a, b) for b in (1, 8) for a in (*prev.read(ROOT / "plans.json"), *VENDOR)]
    random.Random(446).shuffle(jobs)
    prev.write(ROOT / "order.json", jobs)
    for arm, b in jobs:
        subprocess.run([sys.executable, __file__, l1, work, arm, str(b)], check=True)


if __name__ == "__main__":
    main()
