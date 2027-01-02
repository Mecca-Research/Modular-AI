"""Same-prefix, live-optimizer branches for late updates. Run from BCIR."""

import ctypes as ct
import hashlib
import os
from pathlib import Path
import random
import subprocess
import sys
from time import perf_counter_ns as timer

import numpy as np
from train4 import CPU, native, controller, placement, prev, require, spec, tr

HERE = Path(__file__).resolve().parent
ARMS = ("plain", "full", "rare", "fp32")


def compile_probe(work):
    from bcir.toolchain import unit_options

    work.mkdir(exist_ok=True, parents=True)
    binary = work / "fork.so"
    subprocess.run(
        [
            "gcc",
            "-std=gnu11",
            "-shared",
            "-fPIC",
            "-fvisibility=hidden",
            "-ffunction-sections",
            "-fdata-sections",
            "-Wl,--gc-sections,-z,defs",
            "-I",
            prev.V3,
            "-I",
            "runtime/c",
            *unit_options(["bcir_asm_avx2.c"], "gcc"),
            "-march=haswell",
            "-O3",
            "-fno-fast-math",
            "-ffp-contract=off",
            HERE / "fork.c",
            "-lm",
            "-o",
            binary,
        ],
        check=True,
    )
    probe = ct.CDLL(str(binary))
    ptr, size = ct.c_void_p, ct.c_size_t
    probe.branch_state.argtypes = [ptr, ptr]
    probe.recover.argtypes = [size, ptr, ptr, size, ptr, size]
    return probe


def windows(seed):
    a = np.load(native.HERE / "b0-train.npz", allow_pickle=False)[str(seed)]
    x, y = a[:, :256].astype("<u4"), a[:, 1:].astype("<u4")
    digest = hashlib.sha256(x.tobytes() + y.tobytes()).hexdigest()
    require(digest == prev.read(native.ROOT / f"phase3-{seed}.json")["windows"], "window digest")
    band = np.digitize(np.bincount(y[:720].ravel(), minlength=4096), [1, 9, 129])
    return x, y, digest, band


def selections(m, band):
    layout = {r["name"]: r for r in m.layout()}
    entries = []
    for k in ("embed", "lm_head"):
        r = layout[k]
        require((r["rows"], r["cols"]) == (4096, 256), "expected row layout")
        entries.extend(int(r["offset"]) + 256 * np.flatnonzero(band == 1))
    return np.asarray(sorted(entries), dtype=np.uintp)


def evaluate(m, batches, band):
    result = []
    for x, y in batches:
        logits = m.forward(x).reshape(-1, 4096)
        targets = y.ravel()
        shifted = logits - logits.max(axis=1, keepdims=True)
        losses = (
            np.log(np.exp(shifted).sum(axis=1, dtype=np.float64))
            - shifted[np.arange(len(targets)), targets]
        )
        correct = logits.argmax(axis=1) == targets
        key = 4 * np.repeat(np.arange(8), 256) + band[targets]
        result.extend(
            np.stack(
                [np.bincount(key, weights=w, minlength=32) for w in (None, correct, losses)], axis=1
            )
            .reshape(8, 4, 3)
            .tolist()
        )
    m.weights_view()  # invalidate evaluation's packed weights before timing
    return result


def tasks():
    return {int(p.name) for p in Path("/proc/self/task").iterdir()}


def check_pair(idle):
    live = tasks() - idle
    masks = sorted(sorted(os.sched_getaffinity(t)) for t in live)
    require(masks == [[cpu] for cpu in sorted(CPU)], "active worker placement")
    return masks


def run(l1, work, smoke):
    probe = compile_probe(work)
    e, _ = controller(work.parent / "b0", "phase3", native.hardware())
    rates = tr.cosine_lrs(120, peak_lr=2.5e-3, warmup=20, min_ratio=0.1)
    batches = []
    for i, (key, n) in enumerate((("test_bcir", 64), ("test_gpt", 128)), 2):
        x, y = tr.load_u16_shard(l1 / f"data/corpus/{key}.bin", n, 256, i, stride_eval=True)
        batches.extend((x[j : j + 8], y[j : j + 8]) for j in range(0, n, 8))
    with placement._mask(CPU):
        for seed in prev.SEEDS:
            x, y, digest, band = windows(seed)
            config = spec(seed)

            def fresh(config=config):
                return tr.AmixModel(e.lib, config)

            require(len(tasks()) == 1, "unexpected worker")
            with fresh() as root:
                parked = tasks() - {os.getpid()}
                chosen = selections(root, band)

                def segment(m, arm, start, end, x=x, y=y, band=band, chosen=chosen):
                    idle = set() if m is root else parked
                    before = check_pair(idle)
                    sizes = dict(plain=0, full=m.n_params, rare=256 * len(chosen), fp32=0)
                    carry = np.zeros(sizes[arm], np.float32)
                    ids = chosen if arm == "rare" else np.empty(0, np.uintp)
                    row = dict(
                        carry=carry.nbytes,
                        index=ids.nbytes,
                        ns=[],
                        convert_ns=[],
                        loss=[],
                        norm=[],
                        eval={},
                    )
                    for i in range(start, end):
                        sl = slice(i * 8, i * 8 + 8)
                        then = timer()
                        loss = m.loss_backward(x[sl], y[sl])
                        g = m.grads_view()
                        tick = timer()
                        if arm != "fp32":
                            rc = probe.recover(
                                g.size,
                                g.ctypes.data,
                                ids.ctypes.data,
                                len(ids),
                                carry.ctypes.data,
                                carry.size,
                            )
                            require(rc == 0, "conversion " + str(rc))
                        extra = timer() - tick
                        norm = m.opt_step(
                            rates[i], beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1
                        )
                        row["ns"].append(timer() - then)
                        row["convert_ns"].append(extra)
                        row["loss"].append(loss)
                        row["norm"].append(norm)
                        if i + 1 in (90, 105, 120):
                            row["eval"][str(i + 1)] = evaluate(
                                m, batches[:1] if smoke else batches, band
                            )
                    row["masks"] = [before, check_pair(idle)]
                    p = work / "current.amixckpt"
                    m.save_checkpoint(p)
                    row["sha256"] = prev.sha(p)
                    return row

                prefix = segment(root, "plain", 0, 90 if not smoke else 1)
                if smoke:
                    os.sched_setaffinity(0, CPU)
                    with fresh() as test:
                        require(
                            probe.branch_state(test.ptr, root.ptr) != 0, "guard wrong source step"
                        )
                        print(
                            "adapter",
                            len(chosen),
                            segment(test, "rare", 0, 1)["sha256"] == prefix["sha256"],
                            flush=True,
                        )
                    return
                arms = list(ARMS)
                random.Random(452 + seed).shuffle(arms)
                output = dict(
                    prefix=prefix,
                    windows=digest,
                    seed=seed,
                    frequency=np.bincount(band).tolist(),
                    order=arms,
                    runs={},
                )
                for arm in arms:
                    # The parked pool pinned its caller to CPU 0. Reapply
                    # the already leased pair before creating each new pool.
                    os.sched_setaffinity(0, CPU)
                    with fresh() as m:
                        require(probe.branch_state(m.ptr, root.ptr) == 0, "live branch")
                        row = segment(m, arm, 90, 120)
                        output["runs"][arm] = row
                        print(seed, arm, row["sha256"][:10], flush=True)
                prev.write(HERE / f"{seed}.json", output)


if __name__ == "__main__":
    run(*map(Path, sys.argv[1:3]), "--smoke" in sys.argv)
