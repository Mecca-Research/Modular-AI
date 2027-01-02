"""WG11 360-step continuous optimizer replay. Run from the BCIR root."""

import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np
from matched import HERE, compile_stable, prev, placement, require
import stage1_bcir_vs_jax_train as tr

OUT = Path(__file__).resolve().parent / "longer"


def run(l1, work):
    work.mkdir(exist_ok=True, parents=True)
    OUT.mkdir(exist_ok=True)
    data = prev.verify(l1)
    info = prev.read(prev.REF / "WG11_gNorm_t1.json")["config"]
    lib = dict(control=l1 / "libbcir_amix_v3.so", stable=compile_stable(l1, work))
    rates = np.r_[
        tr.cosine_lrs(120, peak_lr=2.5e-3, warmup=20, min_ratio=0.1), np.full(240, 0.00025)
    ]
    lengths = np.fromfile(data / "tok_byte_lens.u8", dtype=np.uint8)
    splits = {
        k: tr.load_u16_shard(data / (k + ".bin"), n, 256, i, stride_eval=True)
        for i, (k, n) in enumerate((("dev", 128), ("test_bcir", 64), ("test_gpt", 128)), 1)
    }

    def evaluate(m):
        return {
            k: {
                j: round(v, 5)
                for j, v in m.eval_dataset(
                    x.reshape(-1, 8, 256), y.reshape(-1, 8, 256), lengths
                ).items()
                if j in ("ce", "acc", "bpb")
            }
            for k, (x, y) in splits.items()
        }

    for seed in prev.SEEDS:
        x, y = tr.load_u16_shard(data / "train.bin", 360 * 8, 256, seed * 1009)

        def windows(n, x=x, y=y):
            return hashlib.sha256(x[: 8 * n].tobytes() + y[: 8 * n].tobytes()).hexdigest()

        for arm in ("stable", "control") if seed == 202 else ("control", "stable"):
            tag = f"norm-{seed}-{arm}"
            ref = prev.read(HERE / f"matched/{tag}.json")
            path = work / (tag + ".amixckpt")
            target = OUT / (tag + ".json")
            if path.exists() and target.exists() and prev.sha(path) == prev.read(target)["sha256"]:
                continue
            require(windows(240) == ref["windows"], "paired prefix")
            spec = tr.make_spec(
                mixers=info["mixers"],
                vocab=4096,
                width=256,
                heads=4,
                kvheads=2,
                ff=640,
                batch=8,
                time=256,
                feat_dim=info["feat_dim"],
                feat_gate=info["feat_gate"],
                threads=2,
                seed=seed,
                mup_d_base=128,
            )
            record = dict(
                seed=seed,
                arm=arm,
                binary=prev.sha(lib[arm]),
                windows=windows(360),
                events=(
                    np.flatnonzero((x[:, 0] == x[:, 1]).reshape(360, 8).any(axis=1)) + 1
                ).tolist(),
                loss=[],
                norm=[],
                ns=[],
            )

            def make(arm=arm, spec=spec):
                return tr.AmixModel(tr.load_lib(lib[arm]), spec)

            with make() as m:
                for i, lr in enumerate(rates):
                    sl = slice(i * 8, i * 8 + 8)
                    t = time.perf_counter_ns()
                    loss = m.loss_backward(x[sl], y[sl])
                    norm = m.opt_step(lr, beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1.0)
                    record["ns"].append(time.perf_counter_ns() - t)
                    if i < 240:
                        require(
                            loss == ref["loss"][i] and norm == ref["norm"][i], "prefix trajectory"
                        )
                    record["loss"].append(loss)
                    record["norm"].append(norm)
                    if i + 1 in (120, 240, 360):
                        score = evaluate(m)
                        record[f"step{i + 1}"] = score
                        if i < 240:
                            require(score == ref[f"step{i + 1}"], "prefix score")
                        if i == 239:
                            m.save_checkpoint(path)
                            record["prefix"] = prev.sha(path)
                            require(record["prefix"] == ref["sha256"], "prefix state")
                        print(tag, i + 1, score, flush=True)
                m.save_checkpoint(path)
            with make() as m:
                m.load_checkpoint(path)
                require(evaluate(m) == score, "reload")
            record.update(sha256=prev.sha(path), bytes=path.stat().st_size)
            target.write_text(json.dumps(record, allow_nan=False, indent=2) + "\n")


if __name__ == "__main__":
    with placement._mask((0, 2)):
        run(*map(Path, sys.argv[1:]))
