#!/usr/bin/env python3
"""Track 1 v4: Haswell-EP v4 BCIR AVX2 (Tropical + Peephole + NDT-MEM) vs JAX 0.12.2.

Isolates every JAX and BCIR timing/training arm in a clean subprocess so cold
init/compile time, steady-state step time, Peak RSS (ru_maxrss), selective
<=64 MiB hot-band THP residency, KERN_22 NDT-MEM strip mode, prepack mode,
and KERN_16 v4 exact Tropical (max,+) block-pruning telemetry are measured
without cross-run contamination.

Subcommands:
  --stage parity     Stage 0A numerical parity + 1T==2T determinism (5 archs, BT=512 strip-active!)
  --stage 1a         Track 1A cold-compile + steady-state step speed & RSS sweep
                     + v4 targeted ablations (Selective THP / 1-Layer Ring / KERN_22 Strip)
  --stage 1b         Track 1B matched L1 real-text training (120 steps, 4 archs, live Tropical stats)
  --stage 1c         Track 1C matched R0 recall & WSD iso-wall-clock (4 models, live Tropical stats)
"""
from __future__ import annotations

import argparse
import json
import math
import os
import resource
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

WORK = Path(__file__).resolve().parent.parent
PR872_WORK = WORK.parent / "avx2_mixer_vs_pytorch_work"
DATA_BASE = Path(os.environ.get("BCIR_DATA_BASE", str(WORK.parent / "kv_study_work" / "data")))
R0_DIR = Path(os.environ.get("BCIR_R0_DIR", str(PR872_WORK / "data" / "r0_t64")))
UC8B_FEATS_PATH = Path(os.environ.get("BCIR_UC8B_FEATS", str(PR872_WORK / "data" / "bpe4096_uc8b_f156.npy")))
LIB_PATH = WORK / "build" / "libbcir_amix_v4.so"
INTEL_PY = os.environ.get("BCIR_PYTHON") or sys.executable

sys.path.insert(0, str(WORK / "src"))
from amix_py import AmixModel, MIXER_MAP, load_lib, make_spec  # noqa: E402


def peak_rss_mib() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def anon_hugepages_mib() -> float:
    p = Path("/proc/self/smaps_rollup")
    if not p.exists():
        return -1.0
    for line in p.read_text().splitlines():
        if line.startswith("AnonHugePages:"):
            parts = line.split()
            if len(parts) >= 2:
                return float(parts[1]) / 1024.0
    return 0.0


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


def run_worker_subprocess(worker_args: dict, x64: bool = True, threads: int = 2, extra_env: dict[str, str] | None = None) -> dict:
    env = os.environ.copy()
    env["OMP_NUM_THREADS"] = str(threads)
    env["OPENBLAS_NUM_THREADS"] = str(threads)
    env["MKL_NUM_THREADS"] = str(threads)
    env["JAX_PLATFORMS"] = "cpu"
    env["JAX_ENABLE_X64"] = "1" if x64 else "0"
    env["XLA_FLAGS"] = f"--xla_cpu_multi_thread_eigen=true intra_op_parallelism_threads={threads}"
    if extra_env:
        env.update(extra_env)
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
            strip_rows = m2.lmh_strip_rows()
            pp_mode = m2.prepack_mode()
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

            # Verify strip eval_dataset matches 1T==2T as well
            ev1 = m1.eval_dataset(tk.reshape(1, B, T), tg.reshape(1, B, T))
            ev2 = m2.eval_dataset(tk.reshape(1, B, T), tg.reshape(1, B, T))
            eval_1t2t_diff = abs(ev1["ce"] - ev2["ce"])

        jsp = make_jax_spec(mixers, V, D, H, HKV, FF, fd, fg, mup_d_base=128)
        jr = JaxAdvMixerRunner(jsp, T=T, flat_w0=w0, vocab_feats=vf, mpk_fp64=True, wedge_fp64=True)
        lg_j = jr.forward(tk)
        loss_j, g_j = jr.loss_and_grad(tk, tg)
        _loss_js, gn_j = jr.step(tk, tg, lr=1e-3, beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1.0)
        w1_j = jr.weights_flat()

        def rel_l2(a, b):
            return float(np.linalg.norm(a.astype(np.float64) - b.astype(np.float64)) / (np.linalg.norm(b.astype(np.float64)) + 1e-12))

        rec = {
            "arch": name, "n_params": int(w0.size), "B": B, "T": T,
            "prepack_mode": pp_mode, "lmh_strip_rows": strip_rows,
            "bcir_1t2t_fwd_diffs": fwd_1t2t_diffs,
            "bcir_1t2t_grad_diffs": grad_1t2t_diffs,
            "bcir_1t2t_step_diffs": w_1t2t_diffs,
            "bcir_1t2t_eval_ce_diff": eval_1t2t_diff,
            "fwd_rel_l2_vs_jax": rel_l2(lg2, lg_j),
            "loss_abs_diff_vs_jax": abs(float(loss2) - float(loss_j)),
            "grad_rel_l2_vs_jax": rel_l2(g2, g_j),
            "step1_w_rel_l2_vs_jax": rel_l2(w1_2, w1_j),
            "gnorm_bcir": float(gn2), "gnorm_jax": float(gn_j),
            "pass": (fwd_1t2t_diffs == 0 and grad_1t2t_diffs == 0 and w_1t2t_diffs == 0
                     and eval_1t2t_diff == 0.0
                     and rel_l2(lg2, lg_j) < 1e-5 and rel_l2(g2, g_j) < 2e-5 and rel_l2(w1_2, w1_j) < 1e-5),
        }
        print(f"  [PARITY v4 {name:16s} strip={strip_rows:3d}] 1T==2T={fwd_1t2t_diffs}/{grad_1t2t_diffs}/{w_1t2t_diffs} | "
              f"vs JAX: fwd={rec['fwd_rel_l2_vs_jax']:.2e} grad={rec['grad_rel_l2_vs_jax']:.2e} "
              f"w1={rec['step1_w_rel_l2_vs_jax']:.2e} loss_d={rec['loss_abs_diff_vs_jax']:.2e} | PASS={rec['pass']}",
              flush=True)
        return rec

    if mode == "1a_bcir":
        name = args["arch"]
        mixers, V, D, H, HKV, FF, B, T = args["mixers"], args["V"], args["D"], args["H"], args["HKV"], args["FF"], args["B"], args["T"]
        fd, fg, threads, mm_mode = args["feat_dim"], args["feat_gate"], args["threads"], args.get("mm_mode", 0)
        ab_tag = args.get("ablation", "full_v4")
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
            for _ in range(2):
                m.loss_backward(tk, tg)
                m.opt_step(lr=1e-3, wd=0.02, clip=1.0)
            m.flash_gqa_prune_stats(reset=True)
            ts = []
            for _ in range(6):
                t0 = time.perf_counter()
                m.loss_backward(tk, tg)
                m.opt_step(lr=1e-3, wd=0.02, clip=1.0)
                ts.append((time.perf_counter() - t0) * 1000.0)
            prune = m.flash_gqa_prune_stats(reset=False)
            n_p = m.n_params
            pp_mode = m.prepack_mode()
            strip_rows = m.lmh_strip_rows()
            hot_thp_mib = m.hot_thp_bytes() / (1024.0 * 1024.0)
            huge_mib = anon_hugepages_mib()
        med_ms = float(np.median(ts))
        tok_s = (B * T) / (med_ms * 1e-3)
        rec = {
            "engine": "BCIR_AVX2_V4", "ablation": ab_tag, "suite": args["suite"], "arch": name, "n_params": n_p,
            "B": B, "T": T, "V": V, "threads": threads, "mm_mode": mm_mode,
            "prepack_mode": pp_mode, "lmh_strip_rows": strip_rows,
            "hot_thp_mib": round(hot_thp_mib, 2),
            "cold_compile_s": round(init_s, 4), "step_ms": round(med_ms, 2),
            "step_ms_all": [round(x, 2) for x in ts], "tok_s": round(tok_s, 1),
            "peak_rss_mib": round(peak_rss_mib(), 2), "anon_hugepages_mib": round(huge_mib, 2),
            "flash_gqa_prune": prune,
        }
        print(f"  [1A BCIR_V4({ab_tag:15s}) {args['suite']:19s} {name:15s}] init={init_s:.3f}s | step={med_ms:7.2f}ms ({tok_s:7.0f} tok/s) | "
              f"RSS={rec['peak_rss_mib']:6.1f}MiB THP={huge_mib:4.0f}MiB(hot={hot_thp_mib:.0f}) pp={pp_mode} strip={strip_rows}", flush=True)
        return rec

    if mode == "1a_jax":
        import jax
        x64 = bool(args["x64"])
        jax.config.update("jax_enable_x64", x64)
        from jax_adv_mixer import JaxAdvMixerRunner, make_param_layout

        name = args["arch"]
        mixers, V, D, H, HKV, FF, B, T = args["mixers"], args["V"], args["D"], args["H"], args["HKV"], args["FF"], args["B"], args["T"]
        fd, fg, threads = args["feat_dim"], args["feat_gate"], args["threads"]
        rng = np.random.default_rng(7)
        tk = rng.integers(0, V, size=(B, T), dtype=np.uint32)
        tg = rng.integers(0, V, size=(B, T), dtype=np.uint32)
        vf = rng.standard_normal((V, fd)).astype(np.float32) * 0.1 if fd > 0 else None

        jsp = make_jax_spec(mixers, V, D, H, HKV, FF, fd, fg)
        layout = make_param_layout(jsp)
        n_p = sum(x["size"] for x in layout)
        w0 = rng.standard_normal(n_p).astype(np.float32) * 0.02

        jr = JaxAdvMixerRunner(jsp, T=T, flat_w0=w0, vocab_feats=vf, mpk_fp64=x64, wedge_fp64=x64)
        t_c0 = time.perf_counter()
        jr.step(tk, tg, lr=1e-3, wd=0.02, clip=1.0)
        first_s = time.perf_counter() - t_c0
        jr.step(tk, tg, lr=1e-3, wd=0.02, clip=1.0)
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
        print(f"  [1A {eng_tag:15s} {args['suite']:19s} {name:15s}] compile={cold_compile_s:6.2f}s | step={med_ms:7.2f}ms ({tok_s:7.0f} tok/s) | RSS={rec['peak_rss_mib']:.1f}MiB", flush=True)
        return rec

    if mode == "1b_bcir":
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
                raise FileNotFoundError(f"Required UC-8b features missing: {UC8B_FEATS_PATH}")
            vf = np.load(UC8B_FEATS_PATH).astype(np.float32)
            if vf.shape != (V, fd):
                raise ValueError(f"UC-8b features shape mismatch: expected {(V, fd)}, got {vf.shape}")
        else:
            vf = None

        sp = make_spec(mixers=mixers, vocab=V, width=D, heads=H, kvheads=HKV, ff=FF, batch=B, time=T,
                       feat_dim=fd, feat_gate=fg, threads=threads, seed=seed, mup_d_base=128)
        ckpt_dir = WORK / "checkpoints" / "l1"
        ckpt_dir.mkdir(parents=True, exist_ok=True)
        with AmixModel(lib, sp) as m:
            if vf is not None:
                m.set_vocab_feats(vf)
            m.flash_gqa_prune_stats(reset=True)
            t0 = time.perf_counter()
            losses, sms, gns = m.train_steps(tr_tk, tr_tg, lrs, beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1.0)
            wall_s = time.perf_counter() - t0
            train_prune = m.flash_gqa_prune_stats(reset=True)
            ev = {}
            for ek, (etk, etg) in eval_sets.items():
                r = m.eval_dataset(etk.reshape(-1, B, T), etg.reshape(-1, B, T), tok_bytes)
                ev[ek] = {"ce": round(r["ce"], 5), "acc": round(r["acc"], 5), "bpb": round(r["bpb"], 5)}
            eval_prune = m.flash_gqa_prune_stats(reset=False)
            ck_path = ckpt_dir / f"L1_BCIR_v4_{name}_st{steps}_s{seed}.amixckpt"
            m.save_checkpoint(ck_path)
            n_p = m.n_params
            pp_mode = m.prepack_mode()
            strip_rows = m.lmh_strip_rows()
            hot_thp_mib = m.hot_thp_bytes() / (1024.0 * 1024.0)
            huge_mib = anon_hugepages_mib()
        rec = {
            "track": "L1", "engine": "BCIR_AVX2_V4", "arch": name, "seed": seed, "steps": steps,
            "mm_mode": int(sp.mm_mode), "prepack_mode": pp_mode, "lmh_strip_rows": strip_rows,
            "hot_thp_mib": round(hot_thp_mib, 2),
            "n_params": n_p, "ff": FF, "compile_s": 0.0, "train_wall_s": round(wall_s, 3),
            "total_wall_s": round(wall_s, 3), "median_step_ms": round(float(np.median(sms)), 2),
            "train_tok_s": round((steps * B * T) / wall_s, 1),
            "final_loss": round(float(losses[-1]), 5), "max_gnorm": round(float(np.max(gns)), 4),
            "eval": ev, "peak_rss_mib": round(peak_rss_mib(), 2), "anon_hugepages_mib": round(huge_mib, 2),
            "flash_gqa_prune_train": train_prune, "flash_gqa_prune_eval": eval_prune,
            "ckpt": str(ck_path),
        }
        print(f"  [1B BCIR_V4 {name:16s} s{seed}] {rec['train_tok_s']:7.0f} tok/s ({wall_s:5.1f}s) | "
              f"dev={ev['dev']['bpb']:.4f} bcir={ev['test_bcir']['bpb']:.4f} gpt={ev['test_gpt']['bpb']:.4f} | "
              f"max_gn={rec['max_gnorm']:.2f} | RSS={rec['peak_rss_mib']:.1f}MiB | "
              f"prune_eval={eval_prune['fwd_pruned_pct']:.2f}%", flush=True)
        return rec

    if mode == "1c_bcir":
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
        with AmixModel(lib, sp) as m:
            m.flash_gqa_prune_stats(reset=True)
            t0 = time.perf_counter()
            losses, sms, gns = m.train_steps(seq_tk, seq_tg, lrs, beta1=0.9, beta2=0.95, eps=1e-8, wd=wd, clip=clip)
            wall_s = time.perf_counter() - t0
            train_prune = m.flash_gqa_prune_stats(reset=True)
            ev = {}
            for pk, (etk, etg, _v, eT) in probes.items():
                if eT == T:
                    r = m.eval_dataset(etk.reshape(-1, B, eT), etg.reshape(-1, B, eT))
                    ev[pk] = {"ce": round(r["ce"], 5), "acc": round(r["acc"], 5)}
            eval_prune_t64 = m.flash_gqa_prune_stats(reset=True)
            wf = m.weights_view().copy()
            ck_path = ckpt_dir / f"R0_BCIR_v4_{name}_{sched}_st{steps}_s{seed}.amixckpt"
            m.save_checkpoint(ck_path)
            n_p = m.n_params
        with AmixModel(lib, sp_256) as m256:
            m256.weights_view()[:] = wf
            m256.flash_gqa_prune_stats(reset=True)
            etk, etg, _v, eT = probes["kv1_T256"]
            r = m256.eval_dataset(etk.reshape(-1, 8, eT), etg.reshape(-1, 8, eT))
            ev["kv1_T256"] = {"ce": round(r["ce"], 5), "acc": round(r["acc"], 5)}
            eval_prune_t256 = m256.flash_gqa_prune_stats(reset=False)
        rec = {
            "track": "R0", "engine": "BCIR_AVX2_V4", "arch": name, "sched": sched, "seed": seed,
            "steps": steps, "mm_mode": int(sp.mm_mode), "n_params": n_p, "ff": FF, "compile_s": 0.0,
            "train_wall_s": round(wall_s, 3), "total_wall_s": round(wall_s, 3),
            "median_step_ms": round(float(np.median(sms)), 2),
            "train_tok_s": round((steps * B * T) / wall_s, 1),
            "final_loss": round(float(losses[-1]), 5), "max_gnorm": round(float(np.max(gns)), 4),
            "eval": ev, "peak_rss_mib": round(peak_rss_mib(), 2),
            "flash_gqa_prune_train": train_prune,
            "flash_gqa_prune_eval_t64": eval_prune_t64,
            "flash_gqa_prune_eval_t256": eval_prune_t256,
            "ckpt": str(ck_path),
        }
        print(f"  [1C BCIR_V4 {name:16s} {sched:3s} st{steps:4d} s{seed}] {wall_s:6.1f}s ({rec['train_tok_s']:6.0f} tok/s) | "
              f"ord={ev['ordered_T64']['acc']*100:5.1f}% kv1={ev['kv1_T64']['acc']*100:4.1f}% kv2={ev['kv2_T64']['acc']*100:4.1f}% "
              f"pk={ev['passkey_T64']['acc']*100:4.1f}% kv1@256={ev['kv1_T256']['acc']*100:4.1f}% | max_gn={rec['max_gnorm']:.2f} | "
              f"prune_t256={eval_prune_t256['fwd_pruned_pct']:.1f}% | RSS={rec['peak_rss_mib']:.1f}MiB", flush=True)
        return rec

    raise ValueError(f"Unknown mode: {mode}")


def run_stage_parity():
    print("\n=== STAGE 0A v4: BCIR AVX2 v4 (KERN_22 Strip + KERN_16 v4) vs JAX 0.12.2 PARITY & 1T==2T GATE ===")
    configs = [
        ("B0_GQA",          ["gqa"] * 4,                                      0, 0.0),
        ("WG11_WedgeGQA",   ["wedge", "gqa", "wedge", "gqa"],                 0, 0.0),
        ("WG11_gNorm_t1",   ["wedge_gnorm_t1", "gqa", "wedge_gnorm_t1", "gqa"], 0, 0.0),
        ("MWMG_Hybrid",     ["mpk", "wedge", "mpk", "gqa"],                   0, 0.0),
        ("Triad_GW_UniSLM", ["gqa", "mpk", "wedge", "gqa"],                  32, 0.25),
    ]
    rows = []
    # Use B=8, T=64 (BT=512) so KERN_22 NDT-MEM strip (strip_rows=384 -> 384+128) AND
    # multi-tile KERN_16 v4 (T=64) are directly verified against JAX 0.12.2!
    for name, mixers, fd, fg in configs:
        rec = run_worker_subprocess({
            "mode": "parity_one", "arch": name, "mixers": mixers,
            "V": 256, "D": 128, "H": 4, "HKV": 2, "FF": 256, "B": 8, "T": 64,
            "feat_dim": fd, "feat_gate": fg,
        }, x64=True, threads=2)
        rows.append(rec)
    out = {"all_pass": all(r["pass"] for r in rows), "rows": rows}
    p = WORK / "results" / "stage0_bcir_v4_vs_jax_parity.json"
    p.write_text(json.dumps(out, indent=2) + "\n")
    assert out["all_pass"], "PARITY GATE FAILED!"
    print(f"SAVED {p} (ALL {len(rows)}/{len(rows)} PASS)")


def run_stage_1a():
    print("\n=== TRACK 1A v4: STEP SPEED, PEAK RSS & v4 ABLATION MATRIX (BCIR v4 vs JAX 0.12.2) ===")
    lib = load_lib(LIB_PATH)
    l1_specs = arch_specs_l1(lib)
    pr_specs = arch_specs_pr869(lib)
    run_dir = WORK / "results" / "runs_1a"
    run_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    ablations = []

    jobs = []
    for aname in ["B0_GQA", "WG11_WedgeGQA", "WG11_gNorm_t1", "MWMG_Hybrid", "Triad_GW_UniSLM"]:
        s = l1_specs[aname]
        base = {"suite": "L1_B8_T256_V4096", "arch": aname, "mixers": s["mixers"], "V": 4096, "D": 256, "H": 4, "HKV": 2,
                "FF": s["ff"], "B": 8, "T": 256, "feat_dim": s["feat_dim"], "feat_gate": s["feat_gate"], "threads": 2}
        jobs.append((f"L1_BCIR_V4_{aname}", {**base, "mode": "1a_bcir"}, True, None))
        jobs.append((f"L1_JAX64_{aname}", {**base, "mode": "1a_jax", "x64": True}, True, None))

    for aname in ["B0_GQA", "WG11_gNorm_t1", "MWMG_Hybrid", "Triad_GW_UniSLM"]:
        s = pr_specs[aname]
        base = {"suite": "PR869_B8_T512_V8192", "arch": aname, "mixers": s["mixers"], "V": 8192, "D": 384, "H": 8, "HKV": 2,
                "FF": s["ff"], "B": 8, "T": 512, "feat_dim": s["feat_dim"], "feat_gate": s["feat_gate"], "threads": 2}
        jobs.append((f"PR869_BCIR_V4_{aname}", {**base, "mode": "1a_bcir"}, True, None))
        jobs.append((f"PR869_JAX64_{aname}", {**base, "mode": "1a_jax", "x64": True}, True, None))

    for tag, jargs, x64, extra_env in jobs:
        jp = run_dir / f"{tag}.json"
        if jp.exists():
            rec = json.loads(jp.read_text())
            print(f"  [CACHED {tag}] step={rec['step_ms']}ms ({rec['tok_s']} tok/s) RSS={rec['peak_rss_mib']}MiB")
        else:
            rec = run_worker_subprocess(jargs, x64=x64, threads=2, extra_env=extra_env)
            jp.write_text(json.dumps(rec, indent=2) + "\n")
        rows.append(rec)

    # Targeted v4 Ablations: Selective <=64 MiB THP vs v3 All-THP, 1-Layer Ring vs Full Prepack, KERN_22 Strip vs Mono!
    ab_matrix = [
        ("L1_B8_T256_V4096", l1_specs, 4096, 256, 4, 2, 8, 256, [
            ("no_lmh_strip", {"BCIR_NO_LMH_STRIP": "1"}),
            ("prepack_full", {"BCIR_PREPACK_MODE": "1"}),
            ("prepack_off", {"BCIR_PREPACK_MODE": "0"}),
            ("no_thp", {"BCIR_NO_THP": "1"}),
        ]),
        ("PR869_B8_T512_V8192", pr_specs, 8192, 384, 8, 2, 8, 512, [
            ("thp_all_v3", {"BCIR_THP_ALL": "1"}),
            ("prepack_full_v3", {"BCIR_PREPACK_MODE": "1"}),
            ("prepack_off", {"BCIR_PREPACK_MODE": "0"}),
            ("no_lmh_strip", {"BCIR_NO_LMH_STRIP": "1"}),
            ("no_thp", {"BCIR_NO_THP": "1"}),
        ]),
    ]
    for suite_name, specs, V, D, H, HKV, B, T, ab_list in ab_matrix:
        s = specs["B0_GQA"]
        base = {"mode": "1a_bcir", "suite": suite_name, "arch": "B0_GQA", "mixers": s["mixers"],
                "V": V, "D": D, "H": H, "HKV": HKV, "FF": s["ff"], "B": B, "T": T,
                "feat_dim": 0, "feat_gate": 0.0, "threads": 2}
        for ab_tag, ab_env in ab_list:
            jp = run_dir / f"ABL_{suite_name}_B0_GQA_{ab_tag}.json"
            if jp.exists():
                rec = json.loads(jp.read_text())
            else:
                rec = run_worker_subprocess({**base, "ablation": ab_tag}, x64=True, threads=2, extra_env=ab_env)
                jp.write_text(json.dumps(rec, indent=2) + "\n")
            ablations.append(rec)

    p = WORK / "results" / "track1a_bcir_v4_vs_jax_speed.json"
    p.write_text(json.dumps({"rows": rows, "ablations": ablations}, indent=2) + "\n")
    print(f"SAVED {p} ({len(rows)} rows, {len(ablations)} ablations)")


def run_stage_1b(flt: str = ""):
    print("\n=== TRACK 1B v4: MATCHED L1 REAL-TEXT TRAINING (120 steps, BCIR v4) ===")
    lib = load_lib(LIB_PATH)
    l1_specs = arch_specs_l1(lib)
    run_dir = WORK / "results" / "runs_1b"
    run_dir.mkdir(parents=True, exist_ok=True)
    rows = []

    for aname in ["B0_GQA", "WG11_gNorm_t1", "MWMG_Hybrid", "Triad_GW_UniSLM"]:
        s = l1_specs[aname]
        tag = f"L1_BCIR_V4_{aname}_st120_s101"
        jp = run_dir / f"{tag}.json"
        if jp.exists():
            rec = json.loads(jp.read_text())
            print(f"  [CACHED {tag}] dev={rec['eval']['dev']['bpb']} wall={rec['total_wall_s']}s")
            rows.append(rec)
        elif not flt or (flt in tag):
            rec = run_worker_subprocess({
                "mode": "1b_bcir", "arch": aname, "mixers": s["mixers"], "FF": s["ff"],
                "feat_dim": s["feat_dim"], "feat_gate": s["feat_gate"],
                "seed": 101, "steps": 120, "threads": 2, "x64": True,
            }, x64=True, threads=2)
            jp.write_text(json.dumps(rec, indent=2) + "\n")
            rows.append(rec)

    if len(rows) == 4:
        p = WORK / "results" / "track1b_l1_bcir_v4.json"
        p.write_text(json.dumps({"rows": rows}, indent=2) + "\n")
        print(f"SAVED {p} ({len(rows)} rows)")


def run_stage_1c(flt: str = ""):
    print("\n=== TRACK 1C v4: MATCHED R0 RECALL & WSD ISO-WALL-CLOCK (BCIR v4) ===")
    run_dir = WORK / "results" / "runs_1c"
    run_dir.mkdir(parents=True, exist_ok=True)
    rows = []

    r0_jobs = [
        ("BCIR_V4", "1c_bcir", "WG11_gNorm_t1", ["wedge_gnorm_t1", "gqa", "wedge_gnorm_t1", "gqa"], 304, "wsd", 2600, 101, 3.0e-3, 30, 0.02, 0.5),
        ("BCIR_V4", "1c_bcir", "WG11_gNorm_t1", ["wedge_gnorm_t1", "gqa", "wedge_gnorm_t1", "gqa"], 304, "wsd", 2600, 202, 3.0e-3, 30, 0.02, 0.5),
        ("BCIR_V4", "1c_bcir", "WG11_gNorm_t1", ["wedge_gnorm_t1", "gqa", "wedge_gnorm_t1", "gqa"], 304, "wsd", 2600, 303, 3.0e-3, 30, 0.02, 0.5),
        ("BCIR_V4", "1c_bcir", "MWMG_Hybrid", ["mpk", "wedge", "mpk", "gqa"], 304, "cos", 900, 202, 2.0e-3, 30, 0.02, 1.0),
    ]
    for eng, mode, aname, mixers, ff, sched, steps, seed, lr, wu, wd, clip in r0_jobs:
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
                "wd": wd, "clip": clip, "threads": 2,
            }, x64=True, threads=2)
            jp.write_text(json.dumps(rec, indent=2) + "\n")
            rows.append(rec)

    if len(rows) == len(r0_jobs):
        p = WORK / "results" / "track1c_r0_bcir_v4.json"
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
