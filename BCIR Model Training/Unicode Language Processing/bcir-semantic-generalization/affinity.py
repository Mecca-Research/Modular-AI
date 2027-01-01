"""Paired train-only probe of two thread placements on the 8573C guest."""

import argparse
import hashlib
import os
import sys
from pathlib import Path

import lab
from intel_training import V3
from lab import c, clock

ROUTES = ((0, 1), (0, 2))


def sample(trainer, lib, cfg, inputs, targets, lrs, cpus):
    original = os.sched_getaffinity(0)
    try:
        os.sched_setaffinity(0, cpus)
        threads = set(Path("/proc/self/task").iterdir())
        spec = trainer.make_spec(
            mixers=cfg["mixers"],
            vocab=4096,
            width=256,
            heads=4,
            kvheads=2,
            ff=cfg["FF"],
            batch=8,
            time=256,
            threads=2,
            seed=101,
            mup_d_base=128,
        )
        with trainer.AmixModel(lib, spec) as model:
            workers = set(Path("/proc/self/task").iterdir()) - threads
            c.require(len(workers) == 1, "expected a single pool worker")
            worker = int(workers.pop().name)
            c.require(
                os.sched_getaffinity(0) == {cpus[0]} and os.sched_getaffinity(worker) == {cpus[1]},
                "pin",
            )
            start = clock()
            losses, _, gn = model.train_steps(
                inputs, targets, lrs, beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1.0
            )
            ns = clock() - start
            return dict(
                cpus=list(cpus),
                ns=ns,
                losses=losses.tolist(),
                norms=gn.tolist(),
                weights=hashlib.sha256(model.weights_view().tobytes()).hexdigest(),
            )
    finally:
        os.sched_setaffinity(0, original)


def run(work):
    sys.path.insert(0, str(V3 / "src"))
    import stage1_bcir_vs_jax_train as trainer

    lib = trainer.load_lib(work / "libbcir_amix_v3.so")
    train = work / "data/corpus/train.bin"
    c.require(lab.sha(train) == c.read(work / "corpus.json")["splits"]["train"]["sha256"], "stream")
    c.require(
        lab.sha(work / "libbcir_amix_v3.so") == c.read(work / "build.json")["binary"], "engine"
    )
    ids = sorted(os.sched_getaffinity(0))
    groups = {
        str(i): [
            (Path(f"/sys/devices/system/cpu/cpu{i}/cache/index{j}/shared_cpu_list"))
            .read_text()
            .strip()
            for j in (0, 2, 3)
        ]
        for i in ids
    }
    results = {}
    for arch in ("B0_GQA", "MWMG_Hybrid"):
        cfg = c.read(work / (arch + ".json"))["config"]
        c.require(cfg["feat_dim"] == 0, "featureless model")
        trials = []
        for i in range(6):
            tk, tg = trainer.load_u16_shard(train, 8 * 6, 256, 101 * 1009 + i)
            lr = trainer.cosine_lrs(120, peak_lr=2.5e-3, warmup=20, min_ratio=0.1)[:6]
            pair = [
                sample(trainer, lib, cfg, tk, tg, lr, cpus)
                for cpus in ROUTES[:: 1 if i % 2 == 0 else -1]
            ]
            c.require(
                all(pair[0][k] == pair[1][k] for k in ("weights", "losses", "norms")), "parity"
            )
            trials.append(pair)
        results[arch] = trials
        print(arch, "6 matched pairs", flush=True)
    c.save(work / "affinity.json", dict(cache_groups=groups, measurements=results))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("work", type=Path)
    run(ap.parse_args().work.resolve())
