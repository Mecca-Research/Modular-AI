"""Matched B0 dense adapters. Use a clean subprocess per vendor and CPU mask."""

import ctypes as ct
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess

from native import prev, require

HERE = Path(__file__).resolve().parent
BACKENDS = ("onednn", "onemkl", "rawmkl")
FIELDS = ("forward", "dx", "dw", "plans", "hits", "packs", "pack_bytes", "live_bytes", "reuses")
WRAPS = ("mm_select_pool", "fused_swiglu_proj_fwd_pool", "mm_kblock_dw_gnorm_pool")


def build(l1, work):
    work.mkdir(exist_ok=True, parents=True)
    objects = [
        l1 / (n + ".o")
        for n in ("bcir_asm_avx2", "bcir_tensor", "bcir_decoder_train", "bcir_avx2_mixer_engine")
    ]
    test = work / "vendor-check.so"
    subprocess.run(
        ["gcc", "-shared", "-Wl,-z,defs", *objects, "-lm", "-pthread", "-o", test], check=True
    )
    require(prev.sha(test) == prev.read(prev.REF / "build.json")["binary"], "v3 object identity")
    root = Path(os.environ["ONEAPI_ROOT"])
    for name in BACKENDS:
        libraries = (
            [
                "-DUSE_DNNL",
                "-L" + str(root / "dnnl/latest/lib"),
                "-L" + str(root / "tbb/latest/lib"),
                "-ldnnl",
                "-ltbb",
            ]
            if name == "onednn"
            else ["-L" + str(root / "mkl/latest/lib"), "-lmkl_rt"]
        )
        subprocess.run(
            [
                "g++",
                "-std=c++17",
                "-shared",
                "-fPIC",
                "-O3",
                "-march=haswell",
                "-ffp-contract=off",
                "-I",
                "runtime/c",
                "-Wl,-z,defs",
                *["-Wl,--wrap=bcir_asm_avx2_" + wrap for wrap in WRAPS],
                *(["-DRAW_MKL"] if name == "rawmkl" else []),
                HERE / "vendor.cpp",
                *objects,
                *libraries,
                "-lm",
                "-ldl",
                "-pthread",
                "-o",
                work / (name + ".so"),
            ],
            check=True,
        )


class Vendor:
    def __init__(self, path, training):
        import stage1_bcir_vs_jax_train as tr

        self.binary = prev.sha(path)
        self.lib = lib = tr.load_lib(path)
        lib.vendor_start.argtypes = [ct.c_int]
        lib.vendor_start.restype = ct.c_char_p
        lib.vendor_end.argtypes = []
        lib.vendor_end.restype = None
        lib.vendor_count.argtypes = [ct.c_size_t]
        lib.vendor_count.restype = ct.c_size_t
        version = lib.vendor_start(training)
        require(version, "nested vendor session")
        self.version = version.decode()

    def stats(self):
        values = {key: self.lib.vendor_count(i) for i, key in enumerate(FIELDS)}
        return dict(version=self.version, binary=self.binary, **values)


@contextmanager
def session(work, arm, spec, training):
    """Inference weights must remain fixed after the first forward."""
    import stage1_bcir_vs_jax_train as tr

    require(arm in BACKENDS and spec.threads == 2 and spec.mm_mode == 0, "vendor B0 recipe")
    old = {key: os.environ.get(key) for key in ("BCIR_NO_PREPACK", "BCIR_NO_PIN")}
    try:
        os.environ.update(BCIR_NO_PREPACK="1", BCIR_NO_PIN="1")
        v = Vendor(work / (arm + ".so"), training)
        try:
            with tr.AmixModel(v.lib, spec) as model:
                yield model, v
        finally:
            v.lib.vendor_end()
    finally:
        for key, value in old.items():
            if value is None:
                del os.environ[key]
            else:
                os.environ[key] = value


def smoke(l1, work, arm):
    """Untimed check. Cross-check post-update gradients, reload and cached inference."""
    import tempfile

    import numpy as np
    from native import CPU, placement, spec
    import stage1_bcir_vs_jax_train as tr

    lib = tr.load_lib(l1 / "libbcir_amix_v3.so")
    with np.load(HERE.parent / "bcir-intel-phase3/b0-train.npz", allow_pickle=False) as data:
        window = data["101"][:1].astype("<u4")
    x, y = window[:, :256], window[:, 1:]
    settings = spec(101, 1, 256)

    def update(m):
        loss = m.loss_backward(x, y)
        norm = m.opt_step(0.0001, beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1.0)
        # Reading the gradient view invalidates the fused clipping norm,
        # so read it only after AdamW consumed the precomputed norm.
        return loss, norm, m.grads_view().copy()

    with placement._mask(CPU), tempfile.TemporaryDirectory(dir=work) as d:
        path = Path(d) / "updated.amixckpt"
        with tr.AmixModel(lib, settings) as ref:
            loss, norm, grad = update(ref)
        with session(work, arm, settings, training=True) as (m, v):
            got_loss, got_norm, got_grad = update(m)
            np.testing.assert_allclose([got_loss, got_norm], [loss, norm], rtol=1e-5)
            np.testing.assert_allclose(got_grad, grad, rtol=1e-4, atol=1e-6)
            require(all(v.stats()[k] == 43 for k in FIELDS[:3]), "backward coverage")
            m.save_checkpoint(path)
            after = m.forward(x)
        with tr.AmixModel(lib, settings) as ref:
            ref.load_checkpoint(path)
            expected = ref.forward(x)
        np.testing.assert_allclose(after, expected, rtol=1e-4, atol=1e-5)
        with session(work, arm, settings, training=False) as (m, v):
            m.load_checkpoint(path)
            np.testing.assert_allclose(m.forward(x), expected, rtol=1e-4, atol=1e-5)
            cold = v.stats()
            np.testing.assert_allclose(m.forward(x), expected, rtol=1e-4, atol=1e-5)
            warm = v.stats()
            require(warm["forward"] == 86 and not (warm["dx"] or warm["dw"]), "forward coverage")
            require(warm["packs"] == cold["packs"] == warm["reuses"], "weight reuse")
            require(arm != "onemkl" or warm["packs"] == 43, "oneMKL coverage")
            require(arm != "onednn" or warm["hits"] - cold["hits"] == 43, "oneDNN coverage")
            print(arm, "passed", warm)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=smoke.__doc__)
    parser.add_argument("l1", type=Path)
    parser.add_argument("work", type=Path)
    parser.add_argument("action", choices=("build", *BACKENDS))
    args = parser.parse_args()
    if args.action == "build":
        build(args.l1, args.work)
    else:
        smoke(args.l1, args.work, args.action)
