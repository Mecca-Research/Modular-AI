"""Cross-PR validation. Fit B0 with unchanged inputs in reverse route order."""

import argparse
import ctypes as ct
import dataclasses
import hashlib
import json
import os
from pathlib import Path
import time

from b0_projection import ROOT, PRIOR, prev, require, placement, np, SIZE


def trajectories(l1, work, expected_binary):
    import stage1_bcir_vs_jax_train as tr

    data = prev.verify(l1)
    locked = prev.read(ROOT / "projections.json")
    host = placement.probe()
    require(
        host
        and json.loads(json.dumps(dataclasses.asdict(host))) == locked["host"]
        and "avx512f" in host.flags,
        "CPU changed",
    )
    f, q, h = locked["trial"]
    path = work / f"route-{f}.so"
    require(prev.sha(path) == expected_binary, "binary drift")
    lib = tr.load_lib(path)
    lib.phase2_route.argtypes = (ct.c_uint,) * 3
    lib.phase2_route.restype = None
    lib.phase2_count.argtypes = [ct.c_int]
    lib.phase2_count.restype = SIZE
    rates = tr.cosine_lrs(120, peak_lr=2.5e-3, warmup=20, min_ratio=0.1)
    lengths = np.fromfile(data / "tok_byte_lens.u8", dtype=np.uint8)
    cfg = prev.read(prev.REF / "B0_GQA.json")["config"]
    require(cfg["FF"] == 688 and cfg["feat_dim"] == 0, "B0")
    splits = {
        k: tr.load_u16_shard(data / (k + ".bin"), n, 256, i, stride_eval=True)
        for i, (k, n) in enumerate((("dev", 128), ("test_bcir", 64), ("test_gpt", 128)), 1)
    }
    folder = work / "trajectory"
    folder.mkdir(exist_ok=True)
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
        seed=101,
        mup_d_base=128,
    )
    original = prev.read(PRIOR / "training/B0_GQA-101-driver.json")
    sample = tr.load_u16_shard(data / "train.bin", 120 * 8, 256, 101 * 1009)
    windows = hashlib.sha256(sample[0].tobytes() + sample[1].tobytes()).hexdigest()
    require(windows == original["windows"], "window drift")

    def evaluate(m):
        scores = {}
        for key, (x, y) in splits.items():
            result = m.eval_dataset(x.reshape(-1, 8, 256), y.reshape(-1, 8, 256), lengths)
            scores[key] = {j: round(result[j], 5) for j in ("ce", "acc", "bpb")}
        return scores

    for name, route in (("exact", (q, h, 0)), ("control", (0, 0, 0))):
        lib.phase2_route(*route)
        target = work / (name + ".amixckpt")
        with placement._mask(placement.probe().candidates()[1]), tr.AmixModel(lib, spec) as m:
            masks = sorted(
                sorted(os.sched_getaffinity(int(p.name))) for p in Path("/proc/self/task").iterdir()
            )
            require(masks == [[0], [2]], "unexpected worker masks")
            start = time.perf_counter_ns()
            loss, ms, grad = m.train_steps(
                *sample, rates, beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1.0
            )
            elapsed = time.perf_counter_ns() - start
            calls = [lib.phase2_count(i) for i in (0, 1)]
            require(calls == [len(cfg["mixers"]) * 120] * 2, "missing trainer interception")
            scores = evaluate(m)
            m.save_checkpoint(target)
        with placement._mask(placement.probe().candidates()[1]), tr.AmixModel(lib, spec) as m:
            m.load_checkpoint(target)
            require(scores == evaluate(m), "reload drift")
            lib.phase2_route(0, 0, 0)
            deployed = evaluate(m)
        record = dict(
            arch="B0_GQA",
            seed=101,
            mode=name,
            route=route,
            windows=windows,
            masks=masks,
            sha256=prev.sha(target),
            bytes=target.stat().st_size,
            ns=elapsed,
            per_step_ms=ms.tolist(),
            loss=loss.tolist(),
            gradient=grad.tolist(),
            eval=scores,
            legacy_eval=deployed,
            calls=calls,
        )
        prev.write(folder / (name + ".json"), record)
        print(name, round(245760e9 / elapsed, 1), scores, flush=True)

    reference = prev.read(folder / "control.json")
    exact = prev.read(folder / "exact.json")
    keys = ("windows", "loss", "gradient", "eval", "sha256")
    print("Within peer", {k: exact[k] == reference[k] for k in keys})
    print("Peer vs Phase 1", {k: reference[k] == original[k] for k in keys})
    require(all(exact[k] == reference[k] for k in keys), "within-peer drift")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("l1", type=Path)
    ap.add_argument("work", type=Path)
    ap.add_argument("binary")
    a = ap.parse_args()
    trajectories(a.l1, a.work, a.binary)
