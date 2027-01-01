"""Re-run full native L1 schedules using the same binary on both placements."""

import argparse
import dataclasses
import hashlib
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REF = ROOT.parent / "bcir-semantic-generalization/intel/training"
V3 = ROOT.parents[1] / "bcir-haswell-v3-vs-intel-stacks-study/src"
ARCHES = ("B0_GQA", "WG11_gNorm_t1", "MWMG_Hybrid", "Triad_GW_UniSLM")
SEEDS = (101, 202, 303)
WEDGE = "WG11_unscaled"
sys.path[:0] = [str(Path.cwd() / "database/tools"), str(V3)]
from intel_driver.placement import Scheduler


def read(p):
    return json.loads(p.read_bytes())


def write(p, d):
    p.write_text(json.dumps(d, sort_keys=True, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def verify(work):
    data = work / "data/corpus"
    control = read(REF / "historical.json")
    for path, pin in control["inputs"].items():
        if sha(ROOT.parents[1] / path) != pin:
            raise ValueError("historical input drift " + path)
    checks = {data / (key + ".bin"): r["sha256"] for key, r in control["corpus"]["splits"].items()}
    checks[data / "tok_byte_lens.u8"] = control["corpus"]["tok_byte_lens_sha256"]
    checks[data / "tokenizer_bpe4096.json"] = control["corpus"]["tokenizer_sha256"]
    checks[work / "features.npy"] = read(REF / (ARCHES[3] + ".json"))["features"]
    checks[work / "libbcir_amix_v3.so"] = read(REF / "build.json")["binary"]
    for file, pin in checks.items():
        if sha(file) != pin:
            raise ValueError("training input drift " + file.name)
    return data


def run(work, weights, out, arch):
    import numpy as np
    import stage1_bcir_vs_jax_train as tr

    data = verify(work)
    ref = read(REF / ((ARCHES[1] if arch == WEDGE else arch) + ".json"))
    cfg = ref["config"]
    if arch == WEDGE:
        cfg["mixers"] = ["wedge" if k == "wedge_gnorm_t1" else k for k in cfg["mixers"]]
    lib = tr.load_lib(work / "libbcir_amix_v3.so")
    rates = tr.cosine_lrs(120, peak_lr=2.5e-3, warmup=20, min_ratio=0.1)
    lengths = np.fromfile(data / "tok_byte_lens.u8", dtype=np.uint8)
    features = np.load(work / "features.npy") if cfg["feat_dim"] else None
    splits = {
        key: tr.load_u16_shard(data / (key + ".bin"), count, 256, i, stride_eval=True)
        for i, (key, count) in enumerate((("dev", 128), ("test_bcir", 64), ("test_gpt", 128)), 1)
    }

    def init(seed):
        spec = tr.make_spec(
            mixers=cfg["mixers"],
            vocab=4096,
            width=256,
            heads=4,
            kvheads=2,
            ff=cfg["FF"],
            batch=8,
            time=256,
            feat_dim=cfg["feat_dim"],
            feat_gate=cfg["feat_gate"],
            threads=2,
            seed=seed,
            mup_d_base=128,
        )
        return tr.AmixModel(lib, spec)

    def train(model, sample, n):
        if features is not None:
            model.set_vocab_feats(features)
        start = time.perf_counter_ns()
        loss, ms, gn = model.train_steps(
            *sample, rates[:n], beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1.0
        )
        ns = time.perf_counter_ns() - start
        if not (
            np.isfinite(loss).all()
            and np.isfinite(gn).all()
            and np.isfinite(model.weights_view()).all()
        ):
            raise ValueError("nonfinite trajectory")
        return ns, loss, ms, gn

    def trial(i):
        sample = tr.load_u16_shard(data / "train.bin", 3 * 8, 256, 19171 + i)
        with init(17) as model:
            ns, loss, _, gn = train(model, sample, 3)
            digest = hashlib.sha256(
                model.weights_view().tobytes() + loss.tobytes() + gn.tobytes()
            ).digest()
        return ns, digest

    def evaluate(model):
        values = {}
        for key, (x, y) in splits.items():
            r = model.eval_dataset(x.reshape(-1, 8, 256), y.reshape(-1, 8, 256), lengths)
            values[key] = {k: round(r[k], 5) for k in ("ce", "acc", "bpb")}
        return values

    def fit(seed, mode):
        before = os.sched_getaffinity(0)
        sample = tr.load_u16_shard(data / "train.bin", 120 * 8, 256, seed * 1009)
        ckpt = weights / f"{arch}-{seed}-{mode}.amixckpt"
        with schedule[mode].activate(), init(seed) as model:
            threads = [
                sorted(os.sched_getaffinity(int(p.name))) for p in Path("/proc/self/task").iterdir()
            ]
            if sorted(threads) != [[i] for i in sorted(schedule[mode].pair or sorted(before)[:2])]:
                raise ValueError("incorrect workers " + str(threads))
            ns, loss, ms, gn = train(model, sample, 120)
            scores = evaluate(model)
            n = model.n_params
            model.save_checkpoint(ckpt)
        if os.sched_getaffinity(0) != before:
            raise ValueError("affinity leaked")
        record = dict(
            arch=arch,
            seed=seed,
            mode=mode,
            threads=threads,
            n_params=n,
            sha256=sha(ckpt),
            bytes=ckpt.stat().st_size,
            ns=ns,
            per_step_ms=ms.tolist(),
            loss=loss.tolist(),
            gradient=gn.tolist(),
            eval=scores,
            windows=hashlib.sha256(sample[0].tobytes() + sample[1].tobytes()).hexdigest(),
        )
        write(out / (ckpt.stem + ".json"), record)
        if (
            arch != WEDGE
            and seed == 101
            and (record["sha256"] != ref["archived"] or scores != ref["report"]["eval"])
        ):
            raise ValueError("archived run changed")
        print(
            arch,
            seed,
            mode,
            threads,
            round(245760e9 / ns, 1),
            "tok/s",
            round(float(gn.max()), 3),
            "peak norm",
            scores["dev"]["bpb"],
            "dev BPB",
            flush=True,
        )
        return record

    start = time.perf_counter_ns()
    scheduler = Scheduler()
    key = arch + "/B8T256/" + sha(work / "libbcir_amix_v3.so")
    choice = scheduler.select(key, trial)
    cost = time.perf_counter_ns() - start
    if scheduler.select(key, trial) != choice:
        raise ValueError("unstable placement")
    schedule = {"default": dataclasses.replace(choice, pair=()), "driver": choice}
    write(
        out / (arch + "-tuning.json"),
        dict(
            choice=dataclasses.asdict(choice),
            elapsed_ns=cost,
            numpy=np.__version__,
            mixers=cfg["mixers"],
            width=cfg["FF"],
            driver=sha(Path.cwd() / "database/tools/intel_driver/placement.py"),
        ),
    )
    print(arch, "choice", choice.pair, "calibration s", round(cost / 1e9, 3), flush=True)
    for i, seed in enumerate(SEEDS):
        order = (
            ["driver"]
            if arch == WEDGE
            else ["default", "driver"][:: 1 if (i + ARCHES.index(arch)) % 2 == 0 else -1]
        )
        rows = [fit(seed, label) for label in order]
        for field in ("windows", "sha256", "loss", "gradient", "eval", "n_params"):
            if rows[0][field] != rows[-1][field]:
                raise ValueError("changed " + field)
        ckpt = weights / f"{arch}-{seed}-driver.amixckpt"
        with choice.activate(), init(seed) as model:
            if features is not None:
                model.set_vocab_feats(features)
            model.load_checkpoint(ckpt)
            reload = evaluate(model)
        if reload != rows[0]["eval"]:
            raise ValueError("reload drift")
        write(out / f"{arch}-{seed}-reload.json", reload)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("work", type=Path)
    ap.add_argument("weights", type=Path)
    ap.add_argument("arch", choices=(*ARCHES, WEDGE))
    ap.add_argument("--output", type=Path, default=ROOT / "training")
    args = ap.parse_args()
    args.weights.mkdir(parents=True, exist_ok=True)
    args.output.mkdir(parents=True, exist_ok=True)
    run(args.work, args.weights, args.output, args.arch)
