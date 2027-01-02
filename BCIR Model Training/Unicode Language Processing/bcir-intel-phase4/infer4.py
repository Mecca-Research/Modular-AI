"""Compare inference on the same 344 examples, with a separate profiling graph."""

from contextlib import ExitStack
import hashlib
from pathlib import Path
import random
import sys
import subprocess
from time import perf_counter_ns as timer
import numpy as np

from train4 import (
    ARMS,
    CPU,
    HERE,
    identity,
    cgroup,
    checkpoint,
    controller,
    masks,
    native,
    placement,
    platforms,
    prev,
    require,
    spec,
    tr,
    vendor4,
)
import ov4

DEST = HERE / "inference"
BATCHES = (1, 2, 4, 8)
RUNS = 3


def panels(l1, work):
    for key, x, y, n in platforms.cases(l1, work, (1, 256)):
        yield key, x[0], y[0], n
    for key, x, y, _ in platforms.cases(l1, work, (8, 256)):
        for a, b in zip(x, y, strict=True):
            yield key, a, b, 256


def prepare(l1, work):
    """Reference the historical engine. Never select a route on these scores."""
    ckpt = platforms.prepare(l1, work)
    lib = tr.load_lib(l1 / "libbcir_amix_v3.so")
    rows = list(panels(l1, work))
    require(len(rows) == 344, "reference count")
    with placement._mask(CPU), tr.AmixModel(lib, spec(101)) as m:
        m.load_checkpoint(ckpt)
        ref = np.lib.format.open_memmap(work / "gold.npy", "w+", np.float32, (344, 256, 4096))
        for j in range(0, len(rows), 8):
            ref[j : j + 8] = m.forward(np.stack([r[1] for r in rows[j : j + 8]]).view("u4"))
        ref.flush()
    prev.write(
        DEST / "reference.json",
        dict(
            weights=prev.sha(work / "weights.npz"),
            checkpoint=prev.sha(ckpt),
            binary=prev.sha(l1 / "libbcir_amix_v3.so"),
            encoder=prev.sha(l1 / "bin/encode_shards"),
            gold=prev.sha(work / "gold.npy"),
            keys=[r[0] for r in rows],
            tokens=[r[3] for r in rows],
            inputs=hashlib.sha256(
                b"".join(a.tobytes() + b.tobytes() for _, a, b, _ in rows)
            ).hexdigest(),
        ),
    )


def run(l1, work, arm, b, rep):
    hardware = native.hardware()
    ckpt = checkpoint(l1)
    info = prev.read(DEST / "reference.json")
    require(
        info["weights"] == prev.sha(work / "weights.npz") and info["checkpoint"] == prev.sha(ckpt),
        "reference drift",
    )
    rows = list(panels(l1, work))
    require(
        info["inputs"]
        == hashlib.sha256(b"".join(a.tobytes() + y.tobytes() for _, a, y, _ in rows)).hexdigest(),
        "input drift",
    )
    ref = np.load(work / "gold.npy", mmap_mode="r")
    lengths = np.fromfile(l1 / "data/corpus/tok_byte_lens.u8", dtype=np.uint8)
    groups = {i: np.stack([r[1] for r in rows[i : i + b]]) for i in range(0, len(rows), b)}
    order = list(groups)
    random.Random(481 + rep).shuffle(order)
    scope = identity(work)
    version = {}
    stats = {}
    with placement._mask(CPU), ExitStack() as stack:
        bindings = timer()
        if arm in ("phase3", "gcc", "icx"):
            e, route = controller(work, arm, hardware)
            version.update(binary=e.digest, compiler=e.compiler, route=route)
        elif arm in vendor4.BACKENDS:
            # Preload shared dependencies outside the model initialization timer.
            _lib = tr.load_lib(work / (arm + ".so"))
        else:
            import openvino

            version["runtime"] = openvino.__version__
        start = timer()
        bind_ns = start - bindings
        if arm in ("openvino", "profile"):
            with np.load(work / "weights.npz", allow_pickle=False) as w:
                forward, version, inspect = ov4.graph(w, b, 256, profile=arm == "profile")
        else:
            config = spec(101, b, 256)
            if arm in vendor4.BACKENDS:
                m, v = stack.enter_context(vendor4.session(work, arm, config, training=False))
            else:
                m = stack.enter_context(tr.AmixModel(e.lib, config))
            m.load_checkpoint(ckpt)

            def forward(x):
                return m.forward(x.view("u4"))

        setup = timer() - start
        start = timer()
        initial = forward(groups[0])
        first = timer() - start
        first_copy = 0
        if arm == "openvino":
            start = timer()
            initial = initial.copy()
            first_copy = timer() - start
        require(np.max(np.abs(initial - ref[:b])) < 0.01, "first inference")
        if arm == "profile":
            require(version["profile"], "profiling disabled")
            prev.write(
                DEST / f"profile-{b}.json",
                dict(identity=scope, version=version, batch=b, snapshot=inspect()),
            )
            return
        if arm in vendor4.BACKENDS:
            stats["first"] = v.stats()
        forward(groups[24])
        samples = []
        scores = []
        before = cgroup()
        for i in order:
            x = groups[i]
            start = timer()
            z = forward(x)
            ns = timer() - start
            copy = 0
            # The common ABI owns its result. Record both OpenVINO's borrowed
            # buffer time and the explicitly copied result.
            if arm == "openvino":
                start = timer()
                z = z.copy()
                copy = timer() - start
            require(z.shape == (b, 256, 4096) and z.dtype == np.float32, "output geometry")
            samples.append(dict(index=i, ns=ns, copy_ns=copy))
            if rep == 0:
                for j in range(i, i + b):
                    key, _, y, n = rows[j]
                    q = platforms.score(z[j - i], y, n, lengths, ref[j, :n])
                    require(q["max_error"] < 0.01, "logit error")
                    if arm in ("phase3", "gcc", "icx"):
                        require(q["exact"], "native drift")
                    scores.append(dict(index=j, key=key, **q))
            else:
                require(np.isfinite(z).all(), "nonfinite output")
        counters = {k: z - before[k] for k, z in cgroup().items()}
        if arm in vendor4.BACKENDS:
            end = stats["end"] = v.stats()
            require(
                end["forward"] == 43 * (2 + len(order)) and not (end["dw"] or end["dx"]),
                "matrix coverage",
            )
            require(
                stats["first"]["packs"] == end["packs"]
                and end["reuses"] == (len(order) + 1) * end["packs"],
                "immutable reuse",
            )
        affinity = masks()
        require(all(a and set(a) <= set(CPU) for a in affinity), "placement")
    print(arm, b, rep, round(sum(s["ns"] for s in samples) / 1e9, 3), flush=True)
    prev.write(
        DEST / f"{arm}-{b}-{rep}.json",
        dict(
            arm=arm,
            batch=b,
            rep=rep,
            identity=scope,
            bind_ns=bind_ns,
            version=version,
            stats=stats,
            checkpoint=prev.sha(ckpt),
            setup_ns=setup,
            first_ns=first,
            first_copy_ns=first_copy,
            masks=affinity,
            cgroup=counters,
            rows=samples,
            scores=scores,
        ),
    )


def schedule():
    rng = random.Random(488)
    jobs = []
    for rep in range(RUNS):
        order = [(arm, b, rep) for arm in (*ARMS, "openvino") for b in BATCHES]
        rng.shuffle(order)
        jobs.extend(order)
    return jobs + [("profile", b, 0) for b in BATCHES]


if __name__ == "__main__":
    l1, work = map(Path, sys.argv[1:3])
    DEST.mkdir(exist_ok=True)
    if len(sys.argv) > 3:
        arm, b, rep = sys.argv[3:]
        run(l1, work, arm, int(b), int(rep))
    else:
        prev.verify(l1)
        if not ((work / "gold.npy").exists() and (DEST / "reference.json").exists()):
            prepare(l1, work)
        require(
            prev.sha(work / "gold.npy") == prev.read(DEST / "reference.json")["gold"],
            "reference changed",
        )
        scope = identity(work)
        prev.write(DEST / "order.json", schedule())
        for arm, b, rep in schedule():
            file = DEST / (f"profile-{b}.json" if arm == "profile" else f"{arm}-{b}-{rep}.json")
            if file.exists():
                require(prev.read(file)["identity"] == scope, "stale inference output")
            else:
                subprocess.run(
                    [sys.executable, __file__, l1, work, arm, str(b), str(rep)], check=True
                )
