"""Replicate the four archived #281 L1 schedules on a second Intel host.

Use a disposable assembled BCIR checkout and pinned historical Markdown
roots. This is a separate experiment. It never reads the semantic tests.
"""

import argparse
import os
import platform
import subprocess
import sys
import unicodedata
from pathlib import Path

import lab
from lab import c

TRAINING = lab.ROOT.parents[1]
V3 = TRAINING / "bcir-haswell-v3-vs-intel-stacks-study"
KV = TRAINING / "bcir-kv-hw-math-codesign-study"
FEATURES = lab.ROOT.parent / "bcir-avx2-mixer-unicode-slm-vs-pytorch-study/src"
ARCHES = ("B0_GQA", "WG11_gNorm_t1", "MWMG_Hybrid", "Triad_GW_UniSLM")
MANIFEST = TRAINING / "checkpoints-2026-12/haswell-v3-2026-12-29/CHECKPOINTS_MANIFEST.json"
HISTORICAL = (
    "6d8c16f9a627b0afae3279017eadd6893868566b",
    "f0d1685dee8b9324c23592d60da7bbb8553b1c8b",
)


def prepare(work, bcir, data):
    for path, rev in zip((bcir, data), HISTORICAL, strict=True):
        c.require(
            subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=path, text=True).strip()
            == rev,
            "wrong corpus pin",
        )
        subprocess.run(["git", "diff", "HEAD", "--exit-code"], cwd=path, check=True)
    sys.path.insert(0, str(KV / "src"))
    os.environ["BCIR_ROOT"] = str(bcir)
    os.environ["BCIR_KV_WORK"] = str(work)
    import build_kv_datasets as builder

    builder.MODAI_ROOT = data
    builder.BAKEOFF_SRC = data / "BCIR Model Training/bcir-bakeoff-data/src"
    _, train, encode = builder.compile_tools()
    result = builder.build_real_text_corpus(train, encode)
    control = c.read(KV / "results/data_manifest.json")["corpus"]
    for key, value in control.items():
        c.require(result[key] == value, "historical corpus mismatch " + key)
    c.save(work / "corpus.json", result)
    sys.path.insert(0, str(FEATURES))
    import unicode_vocab_features as features

    # Supply the assembled tools on this host in place of the author's local path.
    sys.path.insert(0, str(Path.cwd() / "training/tools/unicode"))
    features.build_bpe4096_uc8b_features(
        work / "data/corpus/tokenizer_bpe4096.json", cache_path=work / "features.npy"
    )
    print("Historical corpus, tokenizer and token lengths verified")


def compile_engine(work):
    from bcir.toolchain import unit_options

    runtime = Path("runtime/c")
    sources = ["bcir_asm_avx2.c", "bcir_tensor.c", "bcir_decoder_train.c"]
    flags = unit_options(sources, "gcc")
    c.require("-ffp-contract=off" in flags, "floating-point contract")
    cpu = Path("/proc/cpuinfo").read_text().split("\n\n")[0]
    c.require(
        "GenuineIntel" in cpu and all(x in cpu.split() for x in ("avx2", "fma", "f16c", "popcnt")),
        "need Intel AVX2, FMA, F16C and POPCNT",
    )
    objs = []
    for source in [*(runtime / n for n in sources), V3 / "src/bcir_avx2_mixer_engine.c"]:
        obj = work / (source.stem + ".o")
        intrinsic = ["-march=haswell"] if source.parent != runtime else []
        subprocess.run(
            [
                "gcc",
                "-std=gnu11",
                "-fPIC",
                "-I",
                str(runtime),
                *flags,
                *intrinsic,
                "-c",
                str(source),
                "-o",
                str(obj),
            ],
            check=True,
        )
        objs.append(obj)
    binary = work / "libbcir_amix_v3.so"
    subprocess.run(
        ["gcc", "-shared", "-Wl,-z,defs", *objs, "-lm", "-pthread", "-o", str(binary)], check=True
    )
    c.save(
        work / "build.json",
        dict(
            compiler=subprocess.check_output(["gcc", "--version"], text=True).splitlines()[0],
            flags=flags,
            engine_target="haswell",
            python=platform.python_version(),
            category_unicode=unicodedata.unidata_version,
            engine=lab.sha(V3 / "src/bcir_avx2_mixer_engine.c"),
            binary=lab.sha(binary),
            runtime={n: lab.sha(runtime / n) for n in sources},
        ),
    )


def fit(work, arch):
    import numpy as np

    sys.path.insert(0, str(V3 / "src"))
    import stage1_bcir_vs_jax_train as trainer

    trainer.LIB_PATH = work / "libbcir_amix_v3.so"
    trainer.WORK = work
    trainer.DATA_BASE = work / "data"
    trainer.UC8B_FEATS_PATH = work / "features.npy"
    corpus = c.read(KV / "results/data_manifest.json")["corpus"]
    for name, meta in corpus["splits"].items():
        c.require(lab.sha(work / "data/corpus" / (name + ".bin")) == meta["sha256"], "shard drift")
    c.require(
        lab.sha(work / "data/corpus/tok_byte_lens.u8") == corpus["tok_byte_lens_sha256"],
        "lengths drift",
    )
    params = trainer.arch_specs_l1(trainer.load_lib(trainer.LIB_PATH))[arch]
    previous = next(
        r for r in c.read(V3 / "results/track1b_l1_bcir_v3.json")["rows"] if r["arch"] == arch
    )
    c.require(
        params["n_params"] == previous["n_params"] and params["ff"] == previous["ff"], "shape drift"
    )
    args = dict(
        mode="1b_bcir",
        arch=arch,
        mixers=params["mixers"],
        FF=params["ff"],
        feat_dim=params["feat_dim"],
        feat_gate=params["feat_gate"],
        seed=101,
        steps=120,
        threads=2,
        x64=True,
    )
    result = trainer._exec_worker(args)
    checkpoint = Path(result.pop("ckpt"))
    new = lab.sha(checkpoint)
    old = next(
        v for v in c.read(MANIFEST)["checkpoints"] if v["relpath"] == "l1/" + checkpoint.name
    )
    c.require(
        checkpoint.stat().st_size == old["bytes"] and np.isfinite(result["final_loss"]),
        "invalid checkpoint",
    )
    c.save(
        work / (arch + ".json"),
        dict(
            config=args,
            numpy=np.__version__,
            features=lab.sha(work / "features.npy"),
            report=result,
            checkpoint=checkpoint.name,
            bytes=old["bytes"],
            sha256=new,
            archived=old["sha256"],
            identical=new == old["sha256"],
            loss_delta=result["final_loss"] - previous["final_loss"],
            throughput_ratio=result["train_tok_s"] / previous["train_tok_s"],
            deltas_bpb={
                k: r["bpb"] - previous["eval"][k]["bpb"] for k, r in result["eval"].items()
            },
        ),
    )
    print(arch, "matches stored checkpoint", new == old["sha256"])


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("work", type=Path)
    ap.add_argument("action", choices=("compile", "prepare", *ARCHES))
    ap.add_argument("--historical", nargs=2, type=Path)
    args = ap.parse_args()
    work = args.work.resolve()
    work.mkdir(exist_ok=True, parents=True)
    if args.action == "prepare":
        prepare(work, *args.historical)
    elif args.action == "compile":
        compile_engine(work)
    else:
        fit(work, args.action)
