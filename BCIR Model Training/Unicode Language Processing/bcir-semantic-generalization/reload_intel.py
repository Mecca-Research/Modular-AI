"""Reload every new model and independently re-score the three archived splits."""

import argparse
import sys
from pathlib import Path

import lab
from intel_training import ARCHES, V3
from lab import c


def reload(work):
    import numpy as np

    sys.path.insert(0, str(V3 / "src"))
    import stage1_bcir_vs_jax_train as trainer

    lib = trainer.load_lib(work / "libbcir_amix_v3.so")
    data = work / "data/corpus"
    lengths = np.fromfile(data / "tok_byte_lens.u8", dtype=np.uint8)
    control = c.read(work / "corpus.json")
    c.require(lab.sha(data / "tok_byte_lens.u8") == control["tok_byte_lens_sha256"], "lengths")
    out = {}
    for arch in ARCHES:
        report = c.read(work / (arch + ".json"))
        cfg = report["config"]
        ckpt = work / "checkpoints/l1" / report["checkpoint"]
        c.require(lab.sha(ckpt) == report["sha256"], "checkpoint drift")
        sp = trainer.make_spec(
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
        scores = {}
        with trainer.AmixModel(lib, sp) as model:
            if cfg["feat_dim"]:
                c.require(lab.sha(work / "features.npy") == report["features"], "features")
                model.set_vocab_feats(np.load(work / "features.npy").astype(np.float32))
            model.load_checkpoint(ckpt)
            for i, (name, windows) in enumerate(
                (("dev", 128), ("test_bcir", 64), ("test_gpt", 128)), 1
            ):
                shard = data / (name + ".bin")
                c.require(lab.sha(shard) == control["splits"][name]["sha256"], "reload shard")
                x, y = trainer.load_u16_shard(shard, windows, 256, i, stride_eval=True)
                r = model.eval_dataset(x.reshape(-1, 8, 256), y.reshape(-1, 8, 256), lengths)
                scores[name] = {k: round(r[k], 5) for k in ("ce", "acc", "bpb")}
        c.require(scores == report["report"]["eval"], "reload changed scores " + arch)
        out[arch] = scores
        print("Reload verified", arch)
    c.save(work / "reload.json", out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("work", type=Path)
    reload(ap.parse_args().work.resolve())
