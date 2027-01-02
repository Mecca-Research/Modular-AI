"""End-to-end trajectories and a separately reset 24-profile adaptation run."""

from contextlib import ExitStack
import json
import csv
import hashlib
from pathlib import Path
import os
import random
import subprocess
import sys
import time
import numpy as np

from tune import HERE, controller, native, CPU, placement, prev, require, spec, tr
import platforms
import vendor4

ARMS = ("phase3", "gcc", "icx", *vendor4.BACKENDS)
DEST = HERE / "training"


def identity(work):
    pinned = prev.read(HERE / "calibration.json")
    inputs = [
        HERE / "calibration.json",
        native.HERE / "native/calibration.json",
        native.HERE / "b0-train.npz",
        HERE / "language/lessons.tsv",
        work / "gcc.so",
        *(work / (b + ".so") for b in vendor4.BACKENDS),
    ]
    inputs.extend(work / row["path"] / (c + ".so") for c, row in pinned["experiment"].items())
    return hashlib.sha256(json.dumps([prev.sha(p) for p in inputs]).encode()).hexdigest()


def cgroup():
    return {
        k: int(v)
        for k, v in (
            line.split() for line in Path("/sys/fs/cgroup/cpu.stat").read_text().splitlines()
        )
    }


def masks():
    return sorted(
        sorted(os.sched_getaffinity(int(p.name))) for p in Path("/proc/self/task").iterdir()
    )


def checkpoint(l1):
    path = l1 / "checkpoints/l1/L1_BCIR_v3_B0_GQA_st120_s101.amixckpt"
    require(
        prev.sha(path) == prev.read(native.ROOT / "phase3-101.json")["sha256"], "frozen checkpoint"
    )
    return path


def adaptation(l1, work):
    with (HERE / "language/lessons.tsv").open(encoding="utf-8") as f:
        docs = {r["profile"]: r["frame"] for r in csv.DictReader(f, delimiter="\t")}
    ref = platforms.prompts(l1, work)
    require(len(docs) == 24 and set(ref) == set(docs), "all profiles")
    prefix = work / "adapters"
    prefix.with_suffix(".txt").write_bytes(b"\0".join(d.encode() for d in docs.values()))
    subprocess.run(
        [
            l1 / "bin/encode_shards",
            l1 / "data/corpus/tokenizer_bpe4096.json",
            prefix.with_suffix(".txt"),
            prefix,
            "1",
        ],
        check=True,
    )
    ids = np.fromfile(prefix.with_suffix(".bin"), dtype="<u2")
    bounds = np.fromfile(prefix.with_suffix(".idx"), dtype="<u8")
    require(len(bounds) == 25 and int(bounds[-1]) == len(ids), "training offsets")
    spans = {k: ids[int(bounds[i]) : int(bounds[i + 1])] for i, k in enumerate(docs)}
    rng = random.Random(486)
    windows = []
    keys = []
    for epoch in range(5):
        order = list(docs)
        rng.shuffle(order)
        for k in order:
            row = spans[k]
            require(
                len(row) > 2 and row[-1] == 4095 and not np.array_equal(row, ref[k]),
                "distinct lessons",
            )
            windows.append(row[(np.arange(257) + epoch * 17) % len(row)])
            keys.append(k)
    return np.asarray(windows, dtype="<u4"), keys


def evaluate(l1, work, path, seed):
    """One common inference implementation prevents mixing weight drift with backend drift."""
    lib = tr.load_lib(l1 / "libbcir_amix_v3.so")
    data = l1 / "data/corpus"
    lens = np.fromfile(data / "tok_byte_lens.u8", dtype=np.uint8)
    scores = {}
    with tr.AmixModel(lib, spec(seed)) as m:
        m.load_checkpoint(path)
        for i, (k, n) in enumerate((("dev", 128), ("test_bcir", 64), ("test_gpt", 128)), 1):
            x, y = tr.load_u16_shard(data / (k + ".bin"), n, 256, i, stride_eval=True)
            r = m.eval_dataset(x.reshape(-1, 8, 256), y.reshape(-1, 8, 256), lens)
            scores[k] = {j: round(r[j], 5) for j in ("ce", "acc", "bpb")}
    scripts = {}
    with tr.AmixModel(lib, spec(seed, 1, 256)) as m:
        m.load_checkpoint(path)
        for key, x, y, count in platforms.cases(l1, work, (1, 256)):
            z = m.forward(x.view("u4"))
            quality = platforms.score(z, y, count, lens, z[0, :count])
            scripts[key] = {k: quality[k] for k in ("correct", "nll", "tokens", "bytes")}
    return scores, scripts


def run(l1, work, arm, seed, adapt):
    hardware = native.hardware()
    require(arm in ARMS and seed in prev.SEEDS, "arm or seed")
    ref = prev.read(native.ROOT / f"phase3-{seed}.json")
    tag = f"{arm}-" + ("adapt" if adapt else str(seed))
    path = work / (tag + ".amixckpt")
    if adapt:
        windows, keys = adaptation(l1, work)
        initial = checkpoint(l1)
        batch = 1
        rates = [0.0001] * 120
    else:
        windows = np.load(native.HERE / "b0-train.npz", allow_pickle=False)[str(seed)]
        keys = []
        batch = 8
        rates = tr.cosine_lrs(120, peak_lr=2.5e-3, warmup=20, min_ratio=0.1)
    x, y = windows[:, :256].astype("<u4"), windows[:, 1:].astype("<u4")
    digest = hashlib.sha256(x.tobytes() + y.tobytes()).hexdigest()
    require(adapt or digest == ref["windows"], "training window drift")
    native_arm = arm not in vendor4.BACKENDS
    result = dict(
        identity=identity(work),
        arm=arm,
        seed=seed,
        batch=batch,
        windows=digest,
        profiles=keys,
        loss=[],
        gradient=[],
        elapsed_ns=[],
        optimizer_ns=[],
    )
    with placement._mask(CPU), ExitStack() as stack:
        config = spec(seed, batch, 256)
        start = time.perf_counter_ns()
        if native_arm:
            e, route = controller(work, arm, hardware)
            m = stack.enter_context(tr.AmixModel(e.lib, config))
            result.update(compiler=e.compiler, binary=e.digest, route=route)
        else:
            m, v = stack.enter_context(vendor4.session(work, arm, config, training=True))
        if adapt:
            m.load_checkpoint(initial)
        result["setup_ns"] = time.perf_counter_ns() - start
        result["initial"] = hashlib.sha256(m.weights_view().tobytes()).hexdigest()
        result["parameters"] = m.n_params
        before = cgroup()
        cpu = time.process_time_ns()
        for i, lr in enumerate(rates):
            sl = slice(batch * i, batch * (i + 1))
            start = time.perf_counter_ns()
            loss = m.loss_backward(x[sl], y[sl])
            mid = time.perf_counter_ns()
            norm = m.opt_step(lr, beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1)
            end = time.perf_counter_ns()
            result["elapsed_ns"].append(end - start)
            result["optimizer_ns"].append(end - mid)
            result["loss"].append(loss)
            result["gradient"].append(norm)
            if not i:
                result["masks"] = masks()
                require(all(s and set(s) <= set(CPU) for s in result["masks"]), "escaped placement")
            if native_arm and not adapt:
                require(
                    loss == ref["loss"][i] and norm == ref["gradient"][i], "native trajectory drift"
                )
        result["cpu_ns"] = time.process_time_ns() - cpu
        result["cgroup"] = {k: z - before[k] for k, z in cgroup().items()}
        if native_arm:
            result.update(calls=e.stages(True), stages=e.stages())
        else:
            stats = v.stats()
            require(
                all(stats[k] == 43 * len(rates) for k in ("forward", "dx", "dw")), "matrix coverage"
            )
            result["vendor"] = stats
        m.save_checkpoint(path)
    result.update(sha256=prev.sha(path), bytes=path.stat().st_size)
    with placement._mask(CPU):
        result["eval"], result["scripts"] = evaluate(l1, work, path, seed)
    if native_arm and not adapt:
        require(
            ref["sha256"] == result["sha256"] and ref["eval"] == result["eval"],
            "historical checkpoint",
        )
    prev.write(DEST / (tag + ".json"), result)
    print(
        tag,
        round(batch * 256 * 120e9 / sum(result["elapsed_ns"]), 2),
        result["eval"]["test_bcir"],
        flush=True,
    )


def schedule():
    rng = random.Random(429)
    jobs = []
    for key in (*prev.SEEDS, "adapt"):
        arms = list(ARMS)
        rng.shuffle(arms)
        jobs.extend((arm, str(key)) for arm in arms)
    return jobs


if __name__ == "__main__":
    l1, work = map(Path, sys.argv[1:3])
    DEST.mkdir(exist_ok=True)
    if len(sys.argv) > 3:
        arm, key = sys.argv[3:]
        run(l1, work, arm, 101 if key == "adapt" else int(key), key == "adapt")
    else:
        prev.verify(l1)
        scope = identity(work)
        prev.write(HERE / "order.json", schedule())
        for arm, key in schedule():
            tag = arm + "-" + key
            file = DEST / (tag + ".json")
            path = work / (tag + ".amixckpt")
            if file.exists() and path.exists() and prev.read(file)["sha256"] == prev.sha(path):
                require(prev.read(file)["identity"] == scope, "stale training output")
                continue
            subprocess.run([sys.executable, __file__, l1, work, arm, key], check=True)
