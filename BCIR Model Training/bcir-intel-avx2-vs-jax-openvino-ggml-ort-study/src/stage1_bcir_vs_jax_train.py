#!/usr/bin/env python3
"""Track 1: Matched BCIR AVX2 vs JAX 0.12.2 (jax.jit + lax.scan OpenXLA CPU).

Isolates every JAX and BCIR timing/training arm in a clean subprocess so XLA
cold-compile time, steady-state step time, and Peak RSS (ru_maxrss) are measured
without cross-run contamination.

Subcommands:
  --stage parity   Stage 0A numerical parity + 1T==2T determinism (5 archs)
  --stage 1a       Track 1A cold-compile + steady-state step speed & RSS sweep
  --stage 1b       Track 1B matched L1 real-text training (120 steps, 4 archs)
  --stage 1c       Track 1C matched R0 recall & WSD iso-wall-clock (WG11_gNorm_t1 + MWMG)
"""
from __future__ import annotations

import argparse
import json
import math
import os
import resource
import struct
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

WORK = Path(__file__).resolve().parent.parent
PR872_WORK = Path(
    "/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/"
    "5124d9cd-2278-46fe-b98a-b6c13dc72259/scratch/avx2_mixer_vs_pytorch_work"
)
DATA_BASE = Path(
    "/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/"
    "5124d9cd-2278-46fe-b98a-b6c13dc72259/scratch/kv_study_work/data"
)
R0_DIR = PR872_WORK / "data" / "r0_t64"
UC8B_FEATS_PATH = PR872_WORK / "data" / "bpe4096_uc8b_f156.npy"
LIB_PATH = WORK / "build" / "libbcir_amix_v2.so"
INTEL_PY = "/home/antigravity/.cache/bcir/intel-venv/bin/python3"

sys.path.insert(0, str(WORK / "src"))
from amix_py import AmixModel, MIXER_MAP, load_lib, make_spec  # noqa: E402


def peak_rss_mib() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def cosine_lrs(steps: int, peak_lr: float, warmup: int, min_ratio: float = 0.1) -> np.ndarray:
    lrs = np.empty(steps, dtype=np.float64)
    for s in range(steps):
        if s < warmup:
            lrs[s] = peak_lr * (s + 1) / max(1, warmup)
        else:
            prog = (s - warmup) / max(1, steps - warmup)
            lrs[s] = peak_lr * (min_ratio + (1.0 - min_ratio) * 0.5 * (1.0 + math.cos(math.pi * prog)))
    return lrs


def wsd_lrs(steps: int, peak_lr: float, warmup: int = 30, decay_frac: float = 0.2, min_ratio: float = 0.1) -> np.ndarray:
    decay_steps = max(1, int(round(steps * decay_frac)))
    stable_end = max(warmup, steps - decay_steps)
    lrs = np.empty(steps, dtype=np.float64)
    for s in range(steps):
        if s < warmup:
            lrs[s] = peak_lr * (s + 1) / max(1, warmup)
        elif s < stable_end:
            lrs[s] = peak_lr
        else:
            prog = (s - stable_end) / max(1, steps - stable_end)
            lrs[s] = peak_lr * (1.0 - (1.0 - min_ratio) * prog)
    return lrs


def load_u16_shard(path: Path, n_windows: int, T: int, seed: int, stride_eval: bool = False):
    arr = np.fromfile(path, dtype=np.uint16)
    max_start = len(arr) - T - 1
    if stride_eval:
        starts = np.linspace(0, max_start, n_windows, dtype=np.int64)
    else:
        rng = np.random.default_rng(seed)
        starts = rng.integers(0, max_start, size=n_windows, dtype=np.int64)
    tk = np.empty((n_windows, T), dtype=np.uint32)
    tg = np.empty((n_windows, T), dtype=np.uint32)
    for i, st in enumerate(starts):
        tk[i] = arr[st : st + T]
        tg[i] = arr[st + 1 : st + 1 + T]
    return tk, tg


def load_rcl(path: Path):
    raw = path.read_bytes()
    assert raw[:8] == b"BCIRRCL1"
    h = np.frombuffer(raw[8:40], "<u4")
    vocab, n, T = int(h[1]), int(h[2]), int(h[3])
    N = n * T
    tk = np.frombuffer(raw, "<u2", N, 64).reshape(n, T).astype(np.uint32)
    tg = np.frombuffer(raw, "<u2", N, 64 + 2 * N).reshape(n, T).astype(np.uint32)
    return tk, tg, vocab, T


def matched_ff(lib, target_params: int, mixers: list[str], vocab: int, width: int,
               heads: int, kvheads: int, feat_dim: int = 0) -> tuple[int, int]:
    ffs = list(range(256, 1408, 16))
    best_ff, best_p, best_err = 512, 0, 10**18
    for ff_val in ffs:
        sp = make_spec(
            mixers=mixers, vocab=vocab, width=width, heads=heads, kvheads=kvheads,
            ff=ff_val, batch=1, time=16, feat_dim=feat_dim, threads=1, seed=1,
        )
        with AmixModel(lib, sp) as m:
            p = m.n_params
        err = abs(p - target_params)
        if err < best_err:
            best_ff, best_p, best_err = ff_val, p, err
    return best_ff, best_p


def arch_specs_l1(lib):
    # Target params = B0_GQA at ff=688 (exact PR #872 L1 config!)
    sp0 = make_spec(mixers=["gqa"] * 6, vocab=4096, width=256, heads=4, kvheads=2, ff=688, batch=1, time=16, threads=1, seed=1)
    with AmixModel(lib, sp0) as m0:
        tgt = m0.n_params
    out = {}
    configs = [
        ("B0_GQA",          ["gqa"] * 6,                                          0, 0.0),
        ("WG11_WedgeGQA",   ["wedge", "gqa", "wedge", "gqa", "wedge", "gqa"],     0, 0.0),
        ("WG11_gNorm_t1",   ["wedge_gnorm_t1", "gqa", "wedge_gnorm_t1", "gqa", "wedge_gnorm_t1", "gqa"], 0, 0.0),
        ("MWMG_Hybrid",     ["mpk", "wedge", "mpk", "gqa", "mpk", "gqa"],         0, 0.0),
        ("Triad_GW_UniSLM", ["gqa", "mpk", "wedge", "gqa", "mpk", "wedge"],     156, 0.25),
    ]
    for name, mixers, fd, fg in configs:
        ff = 688 if name == "B0_GQA" else matched_ff(lib, tgt, mixers, 4096, 256, 4, 2, fd)[0]
        sp = make_spec(mixers=mixers, vocab=4096, width=256, heads=4, kvheads=2, ff=ff, batch=1, time=16, feat_dim=fd, feat_gate=fg, threads=1, seed=1)
        with AmixModel(lib, sp) as m:
            n_p = m.n_params
        out[name] = {"mixers": mixers, "ff": ff, "feat_dim": fd, "feat_gate": fg, "n_params": n_p}
    return out


def arch_specs_pr869(lib):
    # PR869 shape: 6L, D=384, H=8, HKV=2, V=8192, B=8, T=512
    sp0 = make_spec(mixers=["gqa"] * 6, vocab=8192, width=384, heads=8, kvheads=2, ff=1024, batch=1, time=16, threads=1, seed=1)
    with AmixModel(lib, sp0) as m0:
        tgt = m0.n_params
    out = {}
    configs = [
        ("B0_GQA",          ["gqa"] * 6,                                          0, 0.0),
        ("WG11_gNorm_t1",   ["wedge_gnorm_t1", "gqa", "wedge_gnorm_t1", "gqa", "wedge_gnorm_t1", "gqa"], 0, 0.0),
        ("MWMG_Hybrid",     ["mpk", "wedge", "mpk", "gqa", "mpk", "gqa"],         0, 0.0),
        ("Triad_GW_UniSLM", ["gqa", "mpk", "wedge", "gqa", "mpk", "wedge"],     156, 0.25),
    ]
    for name, mixers, fd, fg in configs:
        ff = 1024 if name == "B0_GQA" else matched_ff(lib, tgt, mixers, 8192, 384, 8, 2, fd)[0]
        sp = make_spec(mixers=mixers, vocab=8192, width=384, heads=8, kvheads=2, ff=ff, batch=1, time=16, feat_dim=fd, feat_gate=fg, threads=1, seed=1)
        with AmixModel(lib, sp) as m:
            n_p = m.n_params
        out[name] = {"mixers": mixers, "ff": ff, "feat_dim": fd, "feat_gate": fg, "n_params": n_p}
    return out


def make_jax_spec(mixers, vocab, width, heads, kvheads, ff, feat_dim=0, feat_gate=0.0, mup_d_base=128, tied=0):
    from jax_adv_mixer import JaxSpec
    return JaxSpec(
        vocab=vocab, width=width, heads=heads, kvheads=kvheads, layers=len(mixers), ff=ff,
        layer_mixer=[MIXER_MAP[x] for x in mixers], feat_dim=feat_dim, feat_gate=feat_gate,
        tied=tied, mup_d_base=mup_d_base,
    )


def run_worker_subprocess(worker_args: dict, x64: bool = True, threads: int = 2) -> dict:
    env = os.environ.copy()
    env["OMP_NUM_THREADS"] = str(threads)
    env["OPENBLAS_NUM_THREADS"] = str(threads)
    env["MKL_NUM_THREADS"] = str(threads)
    env["JAX_PLATFORMS"] = "cpu"
    env["JAX_ENABLE_X64"] = "1" if x64 else "0"
    env["XLA_FLAGS"] = (
        f"--xla_cpu_multi_thread_eigen=true intra_op_parallelism_threads={threads}"
    )
    out_file = WORK / "results" / "_tmp_worker_out.json"
    if out_file.exists():
        out_file.unlink()
    cmd = [
        INTEL_PY,
        str(Path(__file__).resolve()),
        "--worker-json",
        json.dumps(worker_args),
        "--worker-out",
        str(out_file),
    ]
    res = subprocess.run(cmd, env=env, check=False)
    if res.returncode != 0 or not out_file.exists():
        raise RuntimeError(f"Worker failed rc={res.returncode} args={worker_args}")
    return json.loads(out_file.read_text())


def _exec_worker(args: dict) -> dict:
    mode = args["mode"]
    lib = load_lib(LIB_PATH)

    if mode == "parity_one":
        import jax
        jax.config.update("jax_enable_x64", True)
        from jax_adv_mixer import JaxAdvMixerRunner

        name = args["arch"]
        mixers = args["mixers"]
        V, D, H, HKV, FF, B, T = args["V"], args["D"], args["H"], args["HKV"], args["FF"], args["B"], args["T"]
        fd, fg = args["feat_dim"], args["feat_gate"]
        rng = np.random.default_rng(42)
        tk = rng.integers(0, V, size=(B, T), dtype=np.uint32)
        tg = rng.integers(0, V, size=(B, T), dtype=np.uint32)
        vf = rng.standard_normal((V, fd)).astype(np.float32) * 0.2 if fd > 0 else None

        sp1 = make_spec(mixers=mixers, vocab=V, width=D, heads=H, kvheads=HKV, ff=FF, batch=B, time=T,
                        feat_dim=fd, feat_gate=fg, threads=1, seed=101, mup_d_base=128)
        sp2 = make_spec(mixers=mixers, vocab=V, width=D, heads=H, kvheads=HKV, ff=FF, batch=B, time=T,
                        feat_dim=fd, feat_gate=fg, threads=2, seed=101, mup_d_base=128)
        with AmixModel(lib, sp1) as m1, AmixModel(lib, sp2) as m2:
            if vf is not None:
                m1.set_vocab_feats(vf)
                m2.set_vocab_feats(vf)
            w0 = m1.weights_view().copy()
            lg1 = m1.forward(tk)
            lg2 = m2.forward(tk)
            fwd_1t2t_diffs = int(np.sum(lg1.view(np.uint32) != lg2.view(np.uint32)))

            loss1 = m1.loss_backward(tk, tg)
            loss2 = m2.loss_backward(tk, tg)
            g1 = m1.grads_view().copy()
            g2 = m2.grads_view().copy()
            grad_1t2t_diffs = int(np.sum(g1.view(np.uint32) != g2.view(np.uint32)))

            gn1 = m1.opt_step(lr=1e-3, beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1.0)
            gn2 = m2.opt_step(lr=1e-3, beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1.0)
            w1_1 = m1.weights_view().copy()
            w1_2 = m2.weights_view().copy()
            w_1t2t_diffs = int(np.sum(w1_1.view(np.uint32) != w1_2.view(np.uint32)))

        jsp = make_jax_spec(mixers, V, D, H, HKV, FF, fd, fg, mup_d_base=128)
        jr = JaxAdvMixerRunner(jsp, T=T, flat_w0=w0, vocab_feats=vf, mpk_fp64=True, wedge_fp64=True)
        lg_j = jr.forward(tk)
        loss_j, g_j = jr.loss_and_grad(tk, tg)
        loss_js, gn_j = jr.step(tk, tg, lr=1e-3, beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1.0)
        w1_j = jr.weights_flat()

        def rel_l2(a, b):
            return float(np.linalg.norm(a.astype(np.float64) - b.astype(np.float64)) / (np.linalg.norm(b.astype(np.float64)) + 1e-12))

        rec = {
            "arch": name, "n_params": int(w0.size),
            "bcir_1t2t_fwd_diffs": fwd_1t2t_diffs,
            "bcir_1t2t_grad_diffs": grad_1t2t_diffs,
            "bcir_1t2t_step_diffs": w_1t2t_diffs,
            "fwd_rel_l2_vs_jax": rel_l2(lg2, lg_j),
            "loss_abs_diff_vs_jax": abs(float(loss2) - float(loss_j)),
            "grad_rel_l2_vs_jax": rel_l2(g2, g_j),
            "step1_w_rel_l2_vs_jax": rel_l2(w1_2, w1_j),
            "gnorm_bcir": float(gn2), "gnorm_jax": float(gn_j),
            "pass": (fwd_1t2t_diffs == 0 and grad_1t2t_diffs == 0 and w_1t2t_diffs == 0
                     and rel_l2(lg2, lg_j) < 1e-5 and rel_l2(g2, g_j) < 2e-5 and rel_l2(w1_2, w1_j) < 1e-5),
        }
        print(f"  [PARITY {name:16s}] 1T==2T={fwd_1t2t_diffs}/{grad_1t2t_diffs}/{w_1t2t_diffs} | "
              f"vs JAX: fwd={rec['fwd_rel_l2_vs_jax']:.2e} grad={rec['grad_rel_l2_vs_jax']:.2e} "
              f"w1={rec['step1_w_rel_l2_vs_jax']:.2e} loss_d={rec['loss_abs_diff_vs_jax']:.2e} | PASS={rec['pass']}",
              flush=True)
        return rec

    if mode == "1a_bcir":
        name = args["arch"]
        mixers, V, D, H, HKV, FF, B, T = args["mixers"], args["V"], args["D"], args["H"], args["HKV"], args["FF"], args["B"], args["T"]
        fd, fg, threads, mm_mode = args["feat_dim"], args["feat_gate"], args["threads"], args.get("mm_mode", 1)
        rng = np.random.default_rng(7)
        tk = rng.integers(0, V, size=(B, T), dtype=np.uint32)
        tg = rng.integers(0, V, size=(B, T), dtype=np.uint32)
        vf = rng.standard_normal((V, fd)).astype(np.float32) * 0.1 if fd > 0 else None
        sp = make_spec(mixers=mixers, vocab=V, width=D, heads=H, kvheads=HKV, ff=FF, batch=B, time=T,
                       feat_dim=fd, feat_gate=fg, threads=threads, mm_mode=mm_mode, seed=101)
        t_init0 = time.perf_counter()
        with AmixModel(lib, sp) as m:
            if vf is not None:
                m.set_vocab_feats(vf)
            init_s = time.perf_counter() - t_init0
            # Warmup 2 steps
            for _ in range(2):
                m.loss_backward(tk, tg)
                m.opt_step(lr=1e-3, wd=0.02, clip=1.0)
            # Timed 6 steps
            ts = []
            for _ in range(6):
                t0 = time.perf_counter()
                m.loss_backward(tk, tg)
                m.opt_step(lr=1e-3, wd=0.02, clip=1.0)
                ts.append((time.perf_counter() - t0) * 1000.0)
            n_p = m.n_params
        med_ms = float(np.median(ts))
        tok_s = (B * T) / (med_ms * 1e-3)
        rec = {
            "engine": "BCIR_AVX2", "suite": args["suite"], "arch": name, "n_params": n_p,
            "B": B, "T": T, "V": V, "threads": threads, "mm_mode": mm_mode,
            "cold_compile_s": round(init_s, 4), "step_ms": round(med_ms, 2),
            "step_ms_all": [round(x, 2) for x in ts], "tok_s": round(tok_s, 1),
            "peak_rss_mib": round(peak_rss_mib(), 2),
        }
        print(f"  [1A BCIR {args['suite']:16s} {name:16s}] compile={init_s:.3f}s | step={med_ms:7.2f}ms ({tok_s:7.0f} tok/s) | RSS={rec['peak_rss_mib']:.1f}MiB", flush=True)
        return rec

    if mode == "1a_jax":
        import jax
        x64 = bool(args["x64"])
        jax.config.update("jax_enable_x64", x64)
        from jax_adv_mixer import JaxAdvMixerRunner

        name = args["arch"]
        mixers, V, D, H, HKV, FF, B, T = args["mixers"], args["V"], args["D"], args["H"], args["HKV"], args["FF"], args["B"], args["T"]
        fd, fg, threads = args["feat_dim"], args["feat_gate"], args["threads"]
        rng = np.random.default_rng(7)
        tk = rng.integers(0, V, size=(B, T), dtype=np.uint32)
        tg = rng.integers(0, V, size=(B, T), dtype=np.uint32)
        vf = rng.standard_normal((V, fd)).astype(np.float32) * 0.1 if fd > 0 else None

        # Get exact w0 size from layout
        jsp = make_jax_spec(mixers, V, D, H, HKV, FF, fd, fg)
        from jax_adv_mixer import make_param_layout
        layout = make_param_layout(jsp)
        n_p = sum(x["size"] for x in layout)
        w0 = rng.standard_normal(n_p).astype(np.float32) * 0.02

        jr = JaxAdvMixerRunner(jsp, T=T, flat_w0=w0, vocab_feats=vf, mpk_fp64=x64, wedge_fp64=x64)
        # Step 0 = XLA cold compile + first execution
        t_c0 = time.perf_counter()
        jr.step(tk, tg, lr=1e-3, wd=0.02, clip=1.0)
        first_s = time.perf_counter() - t_c0
        # Warmup 1 more step
        jr.step(tk, tg, lr=1e-3, wd=0.02, clip=1.0)
        # Timed 5 steps
        ts = []
        for _ in range(5):
            t0 = time.perf_counter()
            jr.step(tk, tg, lr=1e-3, wd=0.02, clip=1.0)
            ts.append((time.perf_counter() - t0) * 1000.0)
        med_ms = float(np.median(ts))
        cold_compile_s = max(0.0, first_s - med_ms * 1e-3)
        tok_s = (B * T) / (med_ms * 1e-3)
        eng_tag = "JAX_XLA_FP64REC" if x64 else "JAX_XLA_FP32"
        rec = {
            "engine": eng_tag, "jax_version": jax.__version__, "x64": x64,
            "suite": args["suite"], "arch": name, "n_params": n_p,
            "B": B, "T": T, "V": V, "threads": threads,
            "cold_compile_s": round(cold_compile_s, 3), "first_step_s": round(first_s, 3),
            "step_ms": round(med_ms, 2), "step_ms_all": [round(x, 2) for x in ts],
            "tok_s": round(tok_s, 1), "peak_rss_mib": round(peak_rss_mib(), 2),
        }
        print(f"  [1A {eng_tag:15s} {args['suite']:16s} {name:16s}] compile={cold_compile_s:6.2f}s | step={med_ms:7.2f}ms ({tok_s:7.0f} tok/s) | RSS={rec['peak_rss_mib']:.1f}MiB", flush=True)
        return rec

    if mode in ("1b_bcir", "1b_jax"):
        name = args["arch"]
        mixers, FF, fd, fg = args["mixers"], args["FF"], args["feat_dim"], args["feat_gate"]
        seed, steps, threads = args["seed"], args["steps"], args["threads"]
        V, D, H, HKV, B, T = 4096, 256, 4, 2, 8, 256
        tok_bytes = np.fromfile(DATA_BASE / "corpus/tok_byte_lens.u8", dtype=np.uint8)
        eval_sets = {
            "dev": load_u16_shard(DATA_BASE / "corpus/dev.bin", 128, T, 1, stride_eval=True),
            "test_bcir": load_u16_shard(DATA_BASE / "corpus/test_bcir.bin", 64, T, 2, stride_eval=True),
            "test_gpt": load_u16_shard(DATA_BASE / "corpus/test_gpt.bin", 128, T, 3, stride_eval=True),
        }
        tr_tk, tr_tg = load_u16_shard(DATA_BASE / "corpus/train.bin", steps * B, T, seed * 1009, stride_eval=False)
        lrs = cosine_lrs(steps, peak_lr=2.5e-3, warmup=20, min_ratio=0.1)
        if fd > 0:
            if not UC8B_FEATS_PATH.exists():
                raise FileNotFoundError(
                    f"Required UC-8b vocabulary features file missing for {name} (feat_dim={fd}): {UC8B_FEATS_PATH}"
                )
            vf = np.load(UC8B_FEATS_PATH).astype(np.float32)
            if vf.shape != (V, fd):
                raise ValueError(
                    f"UC-8b vocabulary features shape mismatch for {name}: expected {(V, fd)}, got {vf.shape}"
                )
        else:
            vf = None

        sp = make_spec(mixers=mixers, vocab=V, width=D, heads=H, kvheads=HKV, ff=FF, batch=B, time=T,
                       feat_dim=fd, feat_gate=fg, threads=threads, seed=seed, mup_d_base=128)
        ckpt_dir = WORK / "checkpoints" / "l1"
        ckpt_dir.mkdir(parents=True, exist_ok=True)

        if mode == "1b_bcir":
            with AmixModel(lib, sp) as m:
                if vf is not None:
                    m.set_vocab_feats(vf)
                t0 = time.perf_counter()
                losses, sms, gns = m.train_steps(tr_tk, tr_tg, lrs, beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1.0)
                wall_s = time.perf_counter() - t0
                ev = {}
                for ek, (etk, etg) in eval_sets.items():
                    r = m.eval_dataset(etk.reshape(-1, B, T), etg.reshape(-1, B, T), tok_bytes)
                    ev[ek] = {"ce": round(r["ce"], 5), "acc": round(r["acc"], 5), "bpb": round(r["bpb"], 5)}
                ck_path = ckpt_dir / f"L1_BCIR_{name}_s{seed}.amixckpt"
                m.save_checkpoint(ck_path)
                n_p = m.n_params
            rec = {
                "track": "L1", "engine": "BCIR_AVX2", "arch": name, "seed": seed, "steps": steps,
                "n_params": n_p, "ff": FF, "compile_s": 0.0, "train_wall_s": round(wall_s, 3),
                "total_wall_s": round(wall_s, 3), "median_step_ms": round(float(np.median(sms)), 2),
                "train_tok_s": round((steps * B * T) / wall_s, 1),
                "final_loss": round(float(losses[-1]), 5), "max_gnorm": round(float(np.max(gns)), 4),
                "eval": ev, "peak_rss_mib": round(peak_rss_mib(), 2), "ckpt": str(ck_path),
            }
            print(f"  [1B BCIR {name:16s} s{seed}] {rec['train_tok_s']:7.0f} tok/s ({wall_s:5.1f}s) | "
                  f"dev={ev['dev']['bpb']:.4f} bcir={ev['test_bcir']['bpb']:.4f} gpt={ev['test_gpt']['bpb']:.4f} | "
                  f"max_gn={rec['max_gnorm']:.2f} | RSS={rec['peak_rss_mib']:.1f}MiB", flush=True)
            return rec
        else:
            import jax
            x64 = bool(args.get("x64", True))
            jax.config.update("jax_enable_x64", x64)
            from jax_adv_mixer import JaxAdvMixerRunner

            with AmixModel(lib, sp) as m_init:
                w0 = m_init.weights_view().copy()
                n_p = m_init.n_params
            jsp = make_jax_spec(mixers, V, D, H, HKV, FF, fd, fg, mup_d_base=128)
            jr = JaxAdvMixerRunner(jsp, T=T, flat_w0=w0, vocab_feats=vf, mpk_fp64=x64, wedge_fp64=x64)
            losses, sms, gns = [], [], []
            t_total0 = time.perf_counter()
            compile_s = 0.0
            for s in range(steps):
                btk = tr_tk[s * B : (s + 1) * B]
                btg = tr_tg[s * B : (s + 1) * B]
                ts0 = time.perf_counter()
                lv, gn = jr.step(btk, btg, lr=float(lrs[s]), beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1.0)
                dt = time.perf_counter() - ts0
                losses.append(lv)
                gns.append(gn)
                if s == 0:
                    first_s = dt
                else:
                    sms.append(dt * 1000.0)
            total_wall_s = time.perf_counter() - t_total0
            med_ms = float(np.median(sms))
            compile_s = max(0.0, first_s - med_ms * 1e-3)
            steady_wall_s = total_wall_s - compile_s

            # Single FP32 rescorer via BCIR C (exact same eval code!)
            ev = {}
            wf = jr.weights_flat()
            with AmixModel(lib, sp) as m_ev:
                if vf is not None:
                    m_ev.set_vocab_feats(vf)
                m_ev.weights_view()[:] = wf
                for ek, (etk, etg) in eval_sets.items():
                    r = m_ev.eval_dataset(etk.reshape(-1, B, T), etg.reshape(-1, B, T), tok_bytes)
                    ev[ek] = {"ce": round(r["ce"], 5), "acc": round(r["acc"], 5), "bpb": round(r["bpb"], 5)}
                ck_path = ckpt_dir / f"L1_JAX_{name}_s{seed}.amixckpt"
                m_ev.save_checkpoint(ck_path)
            eng_tag = "JAX_XLA_FP64REC" if x64 else "JAX_XLA_FP32"
            rec = {
                "track": "L1", "engine": eng_tag, "jax_version": jax.__version__,
                "arch": name, "seed": seed, "steps": steps, "n_params": n_p, "ff": FF,
                "compile_s": round(compile_s, 3), "train_wall_s": round(steady_wall_s, 3),
                "total_wall_s": round(total_wall_s, 3), "median_step_ms": round(med_ms, 2),
                "steady_tok_s": round((steps * B * T) / steady_wall_s, 1),
                "e2e_tok_s": round((steps * B * T) / total_wall_s, 1),
                "final_loss": round(float(losses[-1]), 5), "max_gnorm": round(float(np.max(gns)), 4),
                "eval": ev, "peak_rss_mib": round(peak_rss_mib(), 2), "ckpt": str(ck_path),
            }
            print(f"  [1B {eng_tag:15s} {name:16s} s{seed}] steady={rec['steady_tok_s']:6.0f} e2e={rec['e2e_tok_s']:6.0f} tok/s "
                  f"(comp={compile_s:.1f}s tot={total_wall_s:.1f}s) | dev={ev['dev']['bpb']:.4f} bcir={ev['test_bcir']['bpb']:.4f} "
                  f"gpt={ev['test_gpt']['bpb']:.4f} | max_gn={rec['max_gnorm']:.2f} | RSS={rec['peak_rss_mib']:.1f}MiB", flush=True)
            return rec

    if mode in ("1c_bcir", "1c_jax"):
        name = args["arch"]
        mixers, FF = args["mixers"], args["FF"]
        seed, steps, threads = args["seed"], args["steps"], args["threads"]
        sched = args["sched"]
        peak_lr, warmup, wd, clip = args["lr"], args["warmup"], args["wd"], args["clip"]
        V, D, H, HKV, B, T = 512, 128, 4, 2, 16, 64

        tr_tk, tr_tg, r_v, r_T = load_rcl(R0_DIR / f"r0_train_T64_s{seed}.rcl")
        assert r_v == V and r_T == T
        probes = {
            "ordered_T64": load_rcl(R0_DIR / "eval" / "ordered_T64.rcl"),
            "kv1_T64": load_rcl(R0_DIR / "eval" / "kv1_T64.rcl"),
            "kv2_T64": load_rcl(R0_DIR / "eval" / "kv2_T64.rcl"),
            "passkey_T64": load_rcl(R0_DIR / "eval" / "passkey_T64.rcl"),
            "kv1_T256": load_rcl(DATA_BASE / "recall" / "eval" / "kv1_T256.rcl"),
        }
        idx = np.arange(steps * B) % len(tr_tk)
        seq_tk = tr_tk[idx]
        seq_tg = tr_tg[idx]
        lrs = wsd_lrs(steps, peak_lr, warmup=warmup) if sched == "wsd" else cosine_lrs(steps, peak_lr, warmup=warmup)

        sp = make_spec(mixers=mixers, vocab=V, width=D, heads=H, kvheads=HKV, ff=FF, batch=B, time=T,
                       tied=1, threads=threads, seed=seed, mup_d_base=128)
        sp_256 = make_spec(mixers=mixers, vocab=V, width=D, heads=H, kvheads=HKV, ff=FF, batch=8, time=256,
                           tied=1, threads=threads, seed=seed, mup_d_base=128)
        ckpt_dir = WORK / "checkpoints" / "r0"
        ckpt_dir.mkdir(parents=True, exist_ok=True)

        if mode == "1c_bcir":
            with AmixModel(lib, sp) as m:
                t0 = time.perf_counter()
                losses, sms, gns = m.train_steps(seq_tk, seq_tg, lrs, beta1=0.9, beta2=0.95, eps=1e-8, wd=wd, clip=clip)
                wall_s = time.perf_counter() - t0
                ev = {}
                for pk, (etk, etg, _v, eT) in probes.items():
                    if eT == T:
                        r = m.eval_dataset(etk.reshape(-1, B, eT), etg.reshape(-1, B, eT))
                        ev[pk] = {"ce": round(r["ce"], 5), "acc": round(r["acc"], 5)}
                wf = m.weights_view().copy()
                ck_path = ckpt_dir / f"R0_BCIR_{name}_{sched}_st{steps}_s{seed}.amixckpt"
                m.save_checkpoint(ck_path)
                n_p = m.n_params
            with AmixModel(lib, sp_256) as m256:
                m256.weights_view()[:] = wf
                etk, etg, _v, eT = probes["kv1_T256"]
                r = m256.eval_dataset(etk.reshape(-1, 8, eT), etg.reshape(-1, 8, eT))
                ev["kv1_T256"] = {"ce": round(r["ce"], 5), "acc": round(r["acc"], 5)}
            rec = {
                "track": "R0", "engine": "BCIR_AVX2", "arch": name, "sched": sched, "seed": seed,
                "steps": steps, "n_params": n_p, "ff": FF, "compile_s": 0.0,
                "train_wall_s": round(wall_s, 3), "total_wall_s": round(wall_s, 3),
                "median_step_ms": round(float(np.median(sms)), 2),
                "train_tok_s": round((steps * B * T) / wall_s, 1),
                "final_loss": round(float(losses[-1]), 5), "max_gnorm": round(float(np.max(gns)), 4),
                "eval": ev, "peak_rss_mib": round(peak_rss_mib(), 2), "ckpt": str(ck_path),
            }
            print(f"  [1C BCIR {name:16s} {sched:3s} st{steps:4d} s{seed}] {wall_s:6.1f}s ({rec['train_tok_s']:6.0f} tok/s) | "
                  f"ord={ev['ordered_T64']['acc']*100:5.1f}% kv1={ev['kv1_T64']['acc']*100:4.1f}% kv2={ev['kv2_T64']['acc']*100:4.1f}% "
                  f"pk={ev['passkey_T64']['acc']*100:4.1f}% kv1@256={ev['kv1_T256']['acc']*100:4.1f}% | max_gn={rec['max_gnorm']:.2f} | RSS={rec['peak_rss_mib']:.1f}MiB", flush=True)
            return rec
        else:
            import jax
            x64 = bool(args.get("x64", True))
            jax.config.update("jax_enable_x64", x64)
            from jax_adv_mixer import JaxAdvMixerRunner

            with AmixModel(lib, sp) as m_init:
                w0 = m_init.weights_view().copy()
                n_p = m_init.n_params
            jsp = make_jax_spec(mixers, V, D, H, HKV, FF, 0, 0.0, mup_d_base=128, tied=1)
            jr = JaxAdvMixerRunner(jsp, T=T, flat_w0=w0, vocab_feats=None, mpk_fp64=x64, wedge_fp64=x64)
            losses, sms, gns = [], [], []
            t_total0 = time.perf_counter()
            for s in range(steps):
                btk = seq_tk[s * B : (s + 1) * B]
                btg = seq_tg[s * B : (s + 1) * B]
                ts0 = time.perf_counter()
                lv, gn = jr.step(btk, btg, lr=float(lrs[s]), beta1=0.9, beta2=0.95, eps=1e-8, wd=wd, clip=clip)
                dt = time.perf_counter() - ts0
                losses.append(lv)
                gns.append(gn)
                if s == 0:
                    first_s = dt
                else:
                    sms.append(dt * 1000.0)
            total_wall_s = time.perf_counter() - t_total0
            med_ms = float(np.median(sms))
            compile_s = max(0.0, first_s - med_ms * 1e-3)
            steady_wall_s = total_wall_s - compile_s

            wf = jr.weights_flat()
            ev = {}
            with AmixModel(lib, sp) as m_ev:
                m_ev.weights_view()[:] = wf
                for pk, (etk, etg, _v, eT) in probes.items():
                    if eT == T:
                        r = m_ev.eval_dataset(etk.reshape(-1, B, eT), etg.reshape(-1, B, eT))
                        ev[pk] = {"ce": round(r["ce"], 5), "acc": round(r["acc"], 5)}
                ck_path = ckpt_dir / f"R0_JAX_{name}_{sched}_st{steps}_s{seed}.amixckpt"
                m_ev.save_checkpoint(ck_path)
            with AmixModel(lib, sp_256) as m256:
                m256.weights_view()[:] = wf
                etk, etg, _v, eT = probes["kv1_T256"]
                r = m256.eval_dataset(etk.reshape(-1, 8, eT), etg.reshape(-1, 8, eT))
                ev["kv1_T256"] = {"ce": round(r["ce"], 5), "acc": round(r["acc"], 5)}
            eng_tag = "JAX_XLA_FP64REC" if x64 else "JAX_XLA_FP32"
            rec = {
                "track": "R0", "engine": eng_tag, "jax_version": jax.__version__,
                "arch": name, "sched": sched, "seed": seed, "steps": steps, "n_params": n_p, "ff": FF,
                "compile_s": round(compile_s, 3), "train_wall_s": round(steady_wall_s, 3),
                "total_wall_s": round(total_wall_s, 3), "median_step_ms": round(med_ms, 2),
                "steady_tok_s": round((steps * B * T) / steady_wall_s, 1),
                "e2e_tok_s": round((steps * B * T) / total_wall_s, 1),
                "final_loss": round(float(losses[-1]), 5), "max_gnorm": round(float(np.max(gns)), 4),
                "eval": ev, "peak_rss_mib": round(peak_rss_mib(), 2), "ckpt": str(ck_path),
            }
            print(f"  [1C {eng_tag:15s} {name:16s} {sched:3s} st{steps:4d} s{seed}] tot={total_wall_s:6.1f}s (comp={compile_s:.1f}s steady={rec['steady_tok_s']:6.0f} tok/s) | "
                  f"ord={ev['ordered_T64']['acc']*100:5.1f}% kv1={ev['kv1_T64']['acc']*100:4.1f}% kv2={ev['kv2_T64']['acc']*100:4.1f}% "
                  f"pk={ev['passkey_T64']['acc']*100:4.1f}% kv1@256={ev['kv1_T256']['acc']*100:4.1f}% | max_gn={rec['max_gnorm']:.2f} | RSS={rec['peak_rss_mib']:.1f}MiB", flush=True)
            return rec

    raise ValueError(f"Unknown mode: {mode}")


def run_stage_parity():
    print("\n=== STAGE 0A: BCIR AVX2 vs JAX (OpenXLA CPU) PARITY & 1T==2T GATE ===")
    configs = [
        ("B0_GQA",          ["gqa"] * 4,                                      0, 0.0),
        ("WG11_WedgeGQA",   ["wedge", "gqa", "wedge", "gqa"],                 0, 0.0),
        ("WG11_gNorm_t1",   ["wedge_gnorm_t1", "gqa", "wedge_gnorm_t1", "gqa"], 0, 0.0),
        ("MWMG_Hybrid",     ["mpk", "wedge", "mpk", "gqa"],                   0, 0.0),
        ("Triad_GW_UniSLM", ["gqa", "mpk", "wedge", "gqa"],                  32, 0.25),
    ]
    rows = []
    for name, mixers, fd, fg in configs:
        rec = run_worker_subprocess({
            "mode": "parity_one", "arch": name, "mixers": mixers,
            "V": 256, "D": 128, "H": 4, "HKV": 2, "FF": 256, "B": 2, "T": 32,
            "feat_dim": fd, "feat_gate": fg,
        }, x64=True, threads=2)
        rows.append(rec)
    out = {"all_pass": all(r["pass"] for r in rows), "rows": rows}
    p = WORK / "results" / "stage0_bcir_vs_jax_parity.json"
    p.write_text(json.dumps(out, indent=2) + "\n")
    assert out["all_pass"], "PARITY GATE FAILED!"
    print(f"SAVED {p} (ALL {len(rows)}/{len(rows)} PASS)")


def run_stage_1a():
    print("\n=== TRACK 1A: COLD-COMPILE + STEADY-STATE STEP SPEED & PEAK RSS (BCIR AVX2 vs JAX XLA:CPU) ===")
    lib = load_lib(LIB_PATH)
    l1_specs = arch_specs_l1(lib)
    pr_specs = arch_specs_pr869(lib)
    run_dir = WORK / "results" / "runs_1a"
    run_dir.mkdir(parents=True, exist_ok=True)
    rows = []

    jobs = []
    for aname in ["B0_GQA", "WG11_WedgeGQA", "WG11_gNorm_t1", "MWMG_Hybrid", "Triad_GW_UniSLM"]:
        s = l1_specs[aname]
        base = {"suite": "L1_B8_T256_V4096", "arch": aname, "mixers": s["mixers"], "V": 4096, "D": 256, "H": 4, "HKV": 2,
                "FF": s["ff"], "B": 8, "T": 256, "feat_dim": s["feat_dim"], "feat_gate": s["feat_gate"], "threads": 2}
        jobs.append((f"L1_BCIR_{aname}", {**base, "mode": "1a_bcir"}, True))
        jobs.append((f"L1_JAX64_{aname}", {**base, "mode": "1a_jax", "x64": True}, True))
        if aname in ("MWMG_Hybrid", "Triad_GW_UniSLM"):
            jobs.append((f"L1_JAX32_{aname}", {**base, "mode": "1a_jax", "x64": False}, False))

    for aname in ["B0_GQA", "WG11_gNorm_t1", "MWMG_Hybrid", "Triad_GW_UniSLM"]:
        s = pr_specs[aname]
        base = {"suite": "PR869_B8_T512_V8192", "arch": aname, "mixers": s["mixers"], "V": 8192, "D": 384, "H": 8, "HKV": 2,
                "FF": s["ff"], "B": 8, "T": 512, "feat_dim": s["feat_dim"], "feat_gate": s["feat_gate"], "threads": 2}
        jobs.append((f"PR869_BCIR_{aname}", {**base, "mode": "1a_bcir"}, True))
        jobs.append((f"PR869_JAX64_{aname}", {**base, "mode": "1a_jax", "x64": True}, True))
        if aname == "MWMG_Hybrid":
            jobs.append((f"PR869_JAX32_{aname}", {**base, "mode": "1a_jax", "x64": False}, False))

    for tag, jargs, x64 in jobs:
        jp = run_dir / f"{tag}.json"
        if jp.exists():
            rec = json.loads(jp.read_text())
            print(f"  [CACHED {tag}] step={rec['step_ms']}ms ({rec['tok_s']} tok/s) comp={rec['cold_compile_s']}s RSS={rec['peak_rss_mib']}MiB")
        else:
            rec = run_worker_subprocess(jargs, x64=x64, threads=2)
            jp.write_text(json.dumps(rec, indent=2) + "\n")
        rows.append(rec)

    p = WORK / "results" / "track1a_bcir_vs_jax_speed.json"
    p.write_text(json.dumps({"rows": rows}, indent=2) + "\n")
    print(f"SAVED {p} ({len(rows)} rows)")


def run_stage_1b(flt: str = ""):
    print("\n=== TRACK 1B: MATCHED L1 REAL-TEXT TRAINING (120 steps, BCIR AVX2 vs JAX XLA:CPU) ===")
    lib = load_lib(LIB_PATH)
    l1_specs = arch_specs_l1(lib)
    run_dir = WORK / "results" / "runs_1b"
    run_dir.mkdir(parents=True, exist_ok=True)
    rows = []

    for aname in ["B0_GQA", "WG11_gNorm_t1", "MWMG_Hybrid", "Triad_GW_UniSLM"]:
        s = l1_specs[aname]
        for eng, mode, x64 in [("BCIR", "1b_bcir", True), ("JAX64", "1b_jax", True)]:
            tag = f"L1_{eng}_{aname}_st120_s101"
            jp = run_dir / f"{tag}.json"
            if jp.exists():
                rec = json.loads(jp.read_text())
                print(f"  [CACHED {tag}] dev={rec['eval']['dev']['bpb']} wall={rec['total_wall_s']}s")
                rows.append(rec)
            elif not flt or (flt in tag):
                rec = run_worker_subprocess({
                    "mode": mode, "arch": aname, "mixers": s["mixers"], "FF": s["ff"],
                    "feat_dim": s["feat_dim"], "feat_gate": s["feat_gate"],
                    "seed": 101, "steps": 120, "threads": 2, "x64": x64,
                }, x64=x64, threads=2)
                jp.write_text(json.dumps(rec, indent=2) + "\n")
                rows.append(rec)

    if len(rows) == 8:
        p = WORK / "results" / "track1b_l1_bcir_vs_jax.json"
        p.write_text(json.dumps({"rows": rows}, indent=2) + "\n")
        print(f"SAVED {p} ({len(rows)} rows)")


def run_stage_1c(flt: str = ""):
    print("\n=== TRACK 1C: MATCHED R0 RECALL & WSD ISO-WALL-CLOCK (WG11_gNorm_t1 + MWMG_Hybrid, BCIR vs JAX) ===")
    run_dir = WORK / "results" / "runs_1c"
    run_dir.mkdir(parents=True, exist_ok=True)
    rows = []

    r0_jobs = [
        # WG11_gNorm_t1 3-seed WSD 2600 steps (matching PR #872 Stage 4 FF=304 exact budget!)
        ("BCIR", "1c_bcir", "WG11_gNorm_t1", ["wedge_gnorm_t1", "gqa", "wedge_gnorm_t1", "gqa"], 304, "wsd", 2600, 101, 3.0e-3, 30, 0.02, 0.5, True),
        ("BCIR", "1c_bcir", "WG11_gNorm_t1", ["wedge_gnorm_t1", "gqa", "wedge_gnorm_t1", "gqa"], 304, "wsd", 2600, 202, 3.0e-3, 30, 0.02, 0.5, True),
        ("BCIR", "1c_bcir", "WG11_gNorm_t1", ["wedge_gnorm_t1", "gqa", "wedge_gnorm_t1", "gqa"], 304, "wsd", 2600, 303, 3.0e-3, 30, 0.02, 0.5, True),
        # Matched JAX WSD on s202 (same 2600 steps so iso-step AND iso-wall-clock are both directly measured!)
        ("JAX64", "1c_jax", "WG11_gNorm_t1", ["wedge_gnorm_t1", "gqa", "wedge_gnorm_t1", "gqa"], 304, "wsd", 2600, 202, 3.0e-3, 30, 0.02, 0.5, True),
        # Recurrent MWMG_Hybrid 900 steps cosine s202 (BCIR KERN_14 vs JAX lax.scan FP64!)
        ("BCIR", "1c_bcir", "MWMG_Hybrid", ["mpk", "wedge", "mpk", "gqa"], 304, "cos", 900, 202, 2.0e-3, 30, 0.02, 1.0, True),
        ("JAX64", "1c_jax", "MWMG_Hybrid", ["mpk", "wedge", "mpk", "gqa"], 304, "cos", 900, 202, 2.0e-3, 30, 0.02, 1.0, True),
    ]
    for eng, mode, aname, mixers, ff, sched, steps, seed, lr, wu, wd, clip, x64 in r0_jobs:
        tag = f"R0_{eng}_{aname}_{sched}_st{steps}_s{seed}"
        jp = run_dir / f"{tag}.json"
        if jp.exists():
            rec = json.loads(jp.read_text())
            print(f"  [CACHED {tag}] wall={rec['total_wall_s']}s ord={rec['eval']['ordered_T64']['acc']*100:.1f}% kv1={rec['eval']['kv1_T64']['acc']*100:.1f}%")
            rows.append(rec)
        elif not flt or (flt in tag):
            rec = run_worker_subprocess({
                "mode": mode, "arch": aname, "mixers": mixers, "FF": ff,
                "sched": sched, "steps": steps, "seed": seed, "lr": lr, "warmup": wu,
                "wd": wd, "clip": clip, "threads": 2, "x64": x64,
            }, x64=x64, threads=2)
            jp.write_text(json.dumps(rec, indent=2) + "\n")
            rows.append(rec)

    if len(rows) == len(r0_jobs):
        p = WORK / "results" / "track1c_r0_bcir_vs_jax.json"
        p.write_text(json.dumps({"rows": rows}, indent=2) + "\n")
        print(f"SAVED {p} ({len(rows)} rows)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", choices=["parity", "1a", "1b", "1c", "all"], default="parity")
    ap.add_argument("--filter", type=str, default="")
    ap.add_argument("--worker-json", type=str, default=None)
    ap.add_argument("--worker-out", type=str, default=None)
    args = ap.parse_args()

    if args.worker_json is not None:
        rec = _exec_worker(json.loads(args.worker_json))
        Path(args.worker_out).write_text(json.dumps(rec, indent=2) + "\n")
        return

    if args.stage in ("parity", "all"):
        run_stage_parity()
    if args.stage in ("1a", "all"):
        run_stage_1a()
    if args.stage in ("1b", "all"):
        run_stage_1b(args.filter)
    if args.stage in ("1c", "all"):
        run_stage_1c(args.filter)


if __name__ == "__main__":
    main()
