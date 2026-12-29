"""Track 1: Matched BCIR AVX2 vs PyTorch 2.16 Training Speed, Real-Text L1, & R0 Recall.

Zero confounding:
- Identical architecture, matched parameter count, identical flat initial weights w0,
  identical mup_v1 optimizer (0.5x LR on layer mats, wd=0 on norms/MPK scalars),
  identical training windows & LR schedule, and single FP32 rescorer.
- Saves EVERY trained checkpoint (.amixckpt) for Track 2 cached decode & Modular-AI archival.
"""
from __future__ import annotations

import json
import math
import os
import resource
import sys
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F

WORK = Path(
    "/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/"
    "5124d9cd-2278-46fe-b98a-b6c13dc72259/scratch/avx2_mixer_vs_pytorch_work"
)
DATA_BASE = Path(
    "/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/"
    "5124d9cd-2278-46fe-b98a-b6c13dc72259/scratch/kv_study_work/data"
)
sys.path.insert(0, str(WORK / "src"))

from amix_py import AmixModel, load_lib, make_spec  # noqa: E402
from torch_adv_mixer import TorchAdvMixer  # noqa: E402
from unicode_vocab_features import F_DIM, build_bpe4096_uc8b_features  # noqa: E402


def cosine_lrs(steps: int, peak_lr: float, warmup: int, min_ratio: float = 0.1) -> np.ndarray:
    lrs = np.empty(steps, dtype=np.float64)
    for s in range(steps):
        if s < warmup:
            lrs[s] = peak_lr * (s + 1) / max(1, warmup)
        else:
            prog = (s - warmup) / max(1, steps - warmup)
            lrs[s] = peak_lr * (min_ratio + (1.0 - min_ratio) * 0.5 * (1.0 + math.cos(math.pi * prog)))
    return lrs


_MATCHED_FF_CACHE: dict = {}


def matched_ff(lib, target_params: int, mixers: list[str], vocab: int, width: int,
               heads: int, kvheads: int, feat_dim: int = 0) -> tuple[int, int]:
    key = (target_params, tuple(mixers), vocab, width, heads, kvheads, feat_dim)
    if key in _MATCHED_FF_CACHE:
        return _MATCHED_FF_CACHE[key]
    ffs = list(range(256, 1280, 16))
    def params_for(ff_val: int) -> int:
        sp = make_spec(
            mixers=mixers, vocab=vocab, width=width, heads=heads, kvheads=kvheads,
            ff=ff_val, batch=1, time=16, feat_dim=feat_dim, threads=1, seed=1,
        )
        with AmixModel(lib, sp) as m:
            return m.n_params
    lo, hi = 0, len(ffs) - 1
    while lo < hi:
        mid = (lo + hi) // 2
        if params_for(ffs[mid]) < target_params:
            lo = mid + 1
        else:
            hi = mid
    cands = [ffs[i] for i in {max(0, lo - 1), lo, min(len(ffs) - 1, lo + 1)}]
    best_ff, best_p, best_err = 512, 0, 10**18
    for ff_val in cands:
        p = params_for(ff_val)
        err = abs(p - target_params)
        if err < best_err:
            best_ff, best_p, best_err = ff_val, p, err
    _MATCHED_FF_CACHE[key] = (best_ff, best_p)
    return best_ff, best_p


def load_u16_shard(path: Path, n_windows: int, T: int, seed: int, stride_eval: bool = False) -> tuple[np.ndarray, np.ndarray]:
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


def load_rcl(path: Path) -> tuple[np.ndarray, np.ndarray, int, int]:
    raw = path.read_bytes()
    assert raw[:8] == b"BCIRRCL1"
    h = np.frombuffer(raw[8:40], "<u4")
    vocab, n, T = int(h[1]), int(h[2]), int(h[3])
    N = n * T
    inp = np.frombuffer(raw, "<u2", N, 64).reshape(n, T).astype(np.uint32)
    tgt = np.frombuffer(raw, "<u2", N, 64 + 2 * N).reshape(n, T).astype(np.uint32)
    return inp, tgt, vocab, T


def _cached_run_matches(path: Path, expected: dict) -> dict | None:
    if not path.exists():
        return None
    try:
        rec = json.loads(path.read_text())
    except Exception:
        return None
    for k, v in expected.items():
        if k not in rec:
            return None
        rv = rec[k]
        if isinstance(v, float):
            if not isinstance(rv, (int, float)) or abs(float(rv) - v) > 1e-12 * max(1.0, abs(v)):
                return None
        elif rv != v:
            return None
    return rec


def run_track1a_speed(lib, uc8b_feats: np.ndarray, geom_filter: str = "", arm_filter: set[str] | None = None) -> dict:
    print("\n=== TRACK 1A: ISOLATED TRAINING STEP SPEED (BCIR AVX2 vs PyTorch 2.16) ===")
    torch.set_num_threads(2)
    run_dir = WORK / "results/runs_1a"
    run_dir.mkdir(parents=True, exist_ok=True)
    arms_spec = [
        ("B0_GQA", ["gqa"] * 6, 2, 0, 0.0),
        ("WG11_WedgeGQA", ["wedge", "gqa"] * 3, 2, 0, 0.0),
        ("MWMG_Hybrid", ["mpk", "wedge", "mpk", "gqa", "mpk", "wedge"], 1, 0, 0.0),
        ("Triad_GW_UniSLM", ["mpk", "wedge", "gqa"] * 2, 1, F_DIM, 0.25),
    ]
    geometries = [
        ("PR869_B8_T512_V8192", 8, 512, 256, 4, 8192, 688),
        ("L1_B8_T256_V4096", 8, 256, 256, 4, 4096, 688),
    ]
    out = {}
    for gname, B, T, D, H, V, b0_ff in geometries:
        rows = []
        run_this_geom = (not geom_filter) or (geom_filter == gname)
        if run_this_geom:
            print(f"\n  -- Geometry: {gname} (B={B}, T={T}, D={D}, L=6, V={V}, 2 threads) --")
        with AmixModel(lib, make_spec(mixers=["gqa"]*6, vocab=V, width=D, heads=H, kvheads=2, ff=b0_ff, batch=1, time=16, threads=1)) as m0:
            target_p = m0.n_params
        rng = np.random.default_rng(777)
        tk = rng.integers(0, V, size=(4, B, T), dtype=np.uint32)
        tg = rng.integers(0, V, size=(4, B, T), dtype=np.uint32)
        lrs = np.full(4, 1e-3, dtype=np.float64)
        feats_v = uc8b_feats if V == 4096 else np.tile(uc8b_feats, (2, 1))[:V].copy()
        for aname, mixers, kvh, fdim, fgate in arms_spec:
            ff, n_p = matched_ff(lib, target_p, mixers, V, D, H, kvh, fdim)
            cpath = run_dir / f"{gname}_{aname}.json"
            cached = _cached_run_matches(
                cpath,
                {"arm": aname, "ff": ff, "n_params": n_p, "bf16_warmed": True},
            )
            if cached is not None:
                rows.append(cached)
                if run_this_geom:
                    print(
                        f"    [cached] {aname:16s} ({cached['n_params']/1e6:.2f}M) | BCIR={cached['bcir_avx2_ms']:6.1f}ms ({cached['bcir_avx2_tok_s']:7.0f} tok/s) | "
                        f"PT-FP32={cached['pt_fp32_rec64_ms']:7.1f}ms ({cached['speedup_vs_pt_fp32_rec64']:.2f}x) | "
                        f"PT-BF16={cached['pt_bf16_rec64_ms']:7.1f}ms ({cached['speedup_vs_pt_bf16_rec64']:.2f}x)"
                    )
                continue
            if not run_this_geom or (arm_filter is not None and aname not in arm_filter):
                continue
            # 1. BCIR AVX2 (FP32 AdamW)
            sp_b = make_spec(mixers=mixers, vocab=V, width=D, heads=H, kvheads=kvh, ff=ff,
                             batch=B, time=T, feat_dim=fdim, feat_gate=fgate, mm_mode=1, use_f16c_adamw=0, threads=2, seed=101)
            with AmixModel(lib, sp_b) as mb:
                if fdim > 0:
                    mb.set_vocab_feats(feats_v)
                lay = mb.layout()
                w0 = mb.weights_view().copy()
                opt_fp32_mib = mb.opt_state_bytes() / (1024**2)
                ws_mib = mb.workspace_bytes() / (1024**2)
                _, sms, _ = mb.train_steps(tk, tg, lrs, wd=0.1, clip=1.0)
            bcir_ms = float(np.median(sms[1:]))

            # 2. BCIR AVX2 + KERN_5 F16C AdamW
            sp_f16 = make_spec(mixers=mixers, vocab=V, width=D, heads=H, kvheads=kvh, ff=ff,
                               batch=B, time=T, feat_dim=fdim, feat_gate=fgate, mm_mode=1, use_f16c_adamw=1, threads=2, seed=101)
            with AmixModel(lib, sp_f16) as mf:
                if fdim > 0:
                    mf.set_vocab_feats(feats_v)
                opt_f16_mib = mf.opt_state_bytes() / (1024**2)
                _, sms16, _ = mf.train_steps(tk, tg, lrs, wd=0.1, clip=1.0)
            bcir_f16_ms = float(np.median(sms16[1:]))

            # 3. PyTorch 2.16 FP32 (rec64 exact match & rec32) + warmed BF16 autocast
            pt_times = {}
            for tag, use_bf16, rec_dt in [
                ("pt_fp32_rec64", False, torch.float64),
                ("pt_fp32_rec32", False, torch.float32),
                ("pt_bf16_rec64", True, torch.float64),
            ]:
                pt = TorchAdvMixer(lay, mixers, vocab=V, width=D, heads=H, kvheads=kvh, ff=ff, max_t=T,
                                   feat_dim=fdim, feat_gate=fgate, rec_dtype=rec_dt)
                if fdim > 0:
                    pt.set_vocab_feats(torch.from_numpy(feats_v))
                pt.from_bcir(torch.from_numpy(w0))
                opt = torch.optim.AdamW(pt.mup_param_groups(1e-3, wd=0.1), betas=(0.9, 0.95), eps=1e-8, fused=True)
                X = torch.from_numpy(tk.astype(np.int64))
                Y = torch.from_numpy(tg.astype(np.int64))
                ts = []
                if use_bf16:
                    n_it = 3
                    warm = 1
                else:
                    n_it = 3 if T == 512 else 4
                    warm = 1
                for s in range(n_it):
                    t0 = time.perf_counter()
                    opt.zero_grad(set_to_none=False)
                    if use_bf16:
                        with torch.autocast("cpu", dtype=torch.bfloat16):
                            lg = pt(X[s])
                    else:
                        lg = pt(X[s])
                    loss = F.cross_entropy(lg.float().reshape(-1, V), Y[s].reshape(-1))
                    loss.backward()
                    torch.nn.utils.clip_grad_norm_(pt.parameters(), 1.0)
                    opt.step()
                    ts.append((time.perf_counter() - t0) * 1000.0)
                pt_times[tag] = float(np.median(ts[warm:]))

            tok_per_step = B * T
            row = {
                "arm": aname, "ff": ff, "n_params": n_p,
                "bf16_warmed": True, "bf16_n_it": 3, "bf16_warm": 1,
                "bcir_avx2_ms": round(bcir_ms, 2),
                "bcir_avx2_tok_s": round(tok_per_step / (bcir_ms / 1000.0), 1),
                "bcir_f16c_opt_ms": round(bcir_f16_ms, 2),
                "bcir_f16c_opt_tok_s": round(tok_per_step / (bcir_f16_ms / 1000.0), 1),
                "pt_fp32_rec64_ms": round(pt_times["pt_fp32_rec64"], 2),
                "pt_fp32_rec64_tok_s": round(tok_per_step / (pt_times["pt_fp32_rec64"] / 1000.0), 1),
                "pt_fp32_rec32_ms": round(pt_times["pt_fp32_rec32"], 2),
                "pt_bf16_rec64_ms": round(pt_times["pt_bf16_rec64"], 2),
                "pt_bf16_rec64_tok_s": round(tok_per_step / (pt_times["pt_bf16_rec64"] / 1000.0), 1),
                "speedup_vs_pt_fp32_rec64": round(pt_times["pt_fp32_rec64"] / bcir_ms, 2),
                "speedup_vs_pt_fp32_rec32": round(pt_times["pt_fp32_rec32"] / bcir_ms, 2),
                "speedup_vs_pt_bf16_rec64": round(pt_times["pt_bf16_rec64"] / bcir_ms, 2),
                "opt_fp32_mib": round(opt_fp32_mib, 2),
                "opt_f16c_mib": round(opt_f16_mib, 2),
                "opt_ram_reduction_pct": round(100.0 * (1.0 - opt_f16_mib / opt_fp32_mib), 2),
                "workspace_mib": round(ws_mib, 2),
            }
            cpath.write_text(json.dumps(row, indent=2) + "\n")
            rows.append(row)
            print(
                f"    {aname:16s} ({n_p/1e6:.2f}M) | BCIR={bcir_ms:6.1f}ms ({row['bcir_avx2_tok_s']:7.0f} tok/s) | "
                f"PT-FP32={row['pt_fp32_rec64_ms']:7.1f}ms ({row['speedup_vs_pt_fp32_rec64']:.2f}x) | "
                f"PT-BF16={row['pt_bf16_rec64_ms']:7.1f}ms ({row['speedup_vs_pt_bf16_rec64']:.2f}x) | "
                f"F16C-opt RAM: -{row['opt_ram_reduction_pct']:.1f}%"
            )
        if rows:
            out[gname] = rows
    return out


def run_track1b_l1_training(
    lib, uc8b_feats: np.ndarray, steps: int = 120,
    seed_filter: set[int] | None = None,
    engine_filter: set[str] | None = None,
    arm_filter: set[str] | None = None,
) -> dict:
    print(f"\n=== TRACK 1B: MATCHED MULTI-SEED L1 REAL-TEXT TRAINING ({steps} steps, BCIR AVX2 vs PyTorch 2.16) ===")
    torch.set_num_threads(2)
    B, T, D, H, V, b0_ff = 8, 256, 256, 4, 4096, 688
    STEPS = steps
    WARMUP = max(10, STEPS // 10)
    LR = 2e-3
    SEEDS = (101, 202)
    ckpt_dir = WORK / "checkpoints/l1"
    run_dir = WORK / "results/runs_l1"
    ckpt_dir.mkdir(parents=True, exist_ok=True)
    run_dir.mkdir(parents=True, exist_ok=True)

    tok_bytes = np.fromfile(DATA_BASE / "corpus/tok_byte_lens.u8", dtype=np.uint8)
    eval_shards = {
        "dev": load_u16_shard(DATA_BASE / "corpus/dev.bin", 128, T, 1, stride_eval=True),
        "test_bcir": load_u16_shard(DATA_BASE / "corpus/test_bcir.bin", 64, T, 2, stride_eval=True),
        "test_gpt": load_u16_shard(DATA_BASE / "corpus/test_gpt.bin", 128, T, 3, stride_eval=True),
    }
    eval_batched = {
        k: (tk.reshape(-1, B, T), tg.reshape(-1, B, T)) for k, (tk, tg) in eval_shards.items()
    }

    with AmixModel(lib, make_spec(mixers=["gqa"]*6, vocab=V, width=D, heads=H, kvheads=2, ff=b0_ff, batch=1, time=16, threads=1)) as m0:
        target_p = m0.n_params

    arm_defs = [
        ("B0_GQA", ["gqa"] * 6, 2, 0, 0.0, 0, True),
        ("WG11_WedgeGQA", ["wedge", "gqa"] * 3, 2, 0, 0.0, 0, True),
        ("MWMG_Hybrid", ["mpk", "wedge", "mpk", "gqa", "mpk", "wedge"], 1, 0, 0.0, 0, True),
        ("Triad_GW_UniSLM", ["mpk", "wedge", "gqa"] * 2, 1, F_DIM, 0.25, 0, True),
        ("Triad_GW_NoUni", ["mpk", "wedge", "gqa"] * 2, 1, 0, 0.0, 0, False),
        ("Triad_GW_F16C_Opt", ["mpk", "wedge", "gqa"] * 2, 1, F_DIM, 0.25, 1, False),
    ]
    lrs = cosine_lrs(STEPS, LR, WARMUP)
    runs = []

    for seed in SEEDS:
        tr_tk, tr_tg = load_u16_shard(DATA_BASE / "corpus/train.bin", STEPS * B, T, seed * 1009, stride_eval=False)
        tr_tk_s = tr_tk.reshape(STEPS, B, T)
        tr_tg_s = tr_tg.reshape(STEPS, B, T)

        for aname, mixers, kvh, fdim, fgate, f16opt, do_pt in arm_defs:
            ff, n_p = matched_ff(lib, target_p, mixers, V, D, H, kvh, fdim)
            sp = make_spec(
                mixers=mixers, vocab=V, width=D, heads=H, kvheads=kvh, ff=ff,
                batch=B, time=T, feat_dim=fdim, feat_gate=fgate,
                mup_d_base=128, mm_mode=1, use_f16c_adamw=f16opt, threads=2, seed=seed,
            )
            b_json = run_dir / f"L1_BCIR_{aname}_s{seed}_st{STEPS}.json"
            b_expected = {
                "track": "L1", "engine": "BCIR_AVX2" if not f16opt else "BCIR_AVX2_F16C_OPT",
                "arm": aname, "seed": seed, "mixers": mixers, "kvheads": kvh,
                "ff": ff, "n_params": n_p, "feat_dim": fdim, "feat_gate": fgate,
                "steps": STEPS, "tokens": STEPS * B * T, "lr": LR,
            }
            b_cached = _cached_run_matches(b_json, b_expected)
            if b_cached is None and STEPS == 120:
                legacy_b = run_dir / f"L1_BCIR_{aname}_s{seed}.json"
                b_cached = _cached_run_matches(legacy_b, b_expected)
            if b_cached is not None and (
                b_cached.get("warmup", WARMUP) != WARMUP
                or abs(float(b_cached.get("wd", 0.1)) - 0.1) > 1e-12
                or abs(float(b_cached.get("clip", 1.0)) - 1.0) > 1e-12
                or not b_cached.get("checkpoint")
                or not Path(b_cached["checkpoint"]).exists()
            ):
                b_cached = None
            need_bcir = (
                (seed_filter is None or seed in seed_filter)
                and (arm_filter is None or aname in arm_filter)
                and (engine_filter is None or "bcir" in engine_filter)
                and b_cached is None
            )
            if need_bcir:
                with AmixModel(lib, sp) as mb:
                    if fdim > 0:
                        mb.set_vocab_feats(uc8b_feats)
                    opt_mib = mb.opt_state_bytes() / (1024**2)
                    t0 = time.perf_counter()
                    losses, step_ms, _ = mb.train_steps(tr_tk_s, tr_tg_s, lrs, wd=0.1, clip=1.0)
                    wall_s = time.perf_counter() - t0
                    ev = {sname: mb.eval_dataset(etk, etg, tok_bytes) for sname, (etk, etg) in eval_batched.items()}
                    ev["test_pooled_bpb"] = round(0.5 * (ev["test_bcir"]["bpb"] + ev["test_gpt"]["bpb"]), 5)
                    ck_path = ckpt_dir / f"L1_BCIR_{aname}_s{seed}_st{STEPS}.amixckpt"
                    mb.save_checkpoint(ck_path)
                b_rec = {
                    "track": "L1", "engine": "BCIR_AVX2" if not f16opt else "BCIR_AVX2_F16C_OPT",
                    "arm": aname, "seed": seed, "mixers": mixers, "kvheads": kvh,
                    "ff": ff, "n_params": n_p, "feat_dim": fdim, "feat_gate": fgate,
                    "steps": STEPS, "warmup": WARMUP, "tokens": STEPS * B * T,
                    "lr": LR, "wd": 0.1, "clip": 1.0, "schedule": "cosine",
                    "wall_s": round(wall_s, 2),
                    "median_step_ms": round(float(np.median(step_ms[5:])), 2),
                    "train_tok_s": round((STEPS * B * T) / wall_s, 1),
                    "opt_state_mib": round(opt_mib, 2),
                    "loss_first5": round(float(np.mean(losses[:5])), 5),
                    "loss_last20": round(float(np.mean(losses[-20:])), 5),
                    "nan_inf": int(np.count_nonzero(~np.isfinite(losses))),
                    "eval": ev, "checkpoint": str(ck_path),
                }
                b_json.write_text(json.dumps(b_rec, indent=2) + "\n")
                b_cached = b_rec
                print(
                    f"  [L1 BCIR] {aname:18s} s{seed} | {b_rec['train_tok_s']:7.0f} tok/s ({wall_s:5.1f}s) | "
                    f"dev={ev['dev']['bpb']:.4f} bcir={ev['test_bcir']['bpb']:.4f} gpt={ev['test_gpt']['bpb']:.4f} "
                    f"pool={ev['test_pooled_bpb']:.4f} BPB"
                )
            if b_cached is not None:
                runs.append(b_cached)

            if do_pt:
                p_json = run_dir / f"L1_PYTORCH_{aname}_s{seed}_st{STEPS}.json"
                p_expected = {
                    "track": "L1", "engine": "PyTorch_2.16_FP32",
                    "arm": aname, "seed": seed, "mixers": mixers, "kvheads": kvh,
                    "ff": ff, "n_params": n_p, "feat_dim": fdim, "feat_gate": fgate,
                    "steps": STEPS, "tokens": STEPS * B * T, "lr": LR,
                }
                p_cached = _cached_run_matches(p_json, p_expected)
                if p_cached is None and STEPS == 120:
                    legacy_p = run_dir / f"L1_PYTORCH_{aname}_s{seed}.json"
                    p_cached = _cached_run_matches(legacy_p, p_expected)
                if p_cached is not None and (
                    p_cached.get("warmup", WARMUP) != WARMUP
                    or abs(float(p_cached.get("wd", 0.1)) - 0.1) > 1e-12
                    or abs(float(p_cached.get("clip", 1.0)) - 1.0) > 1e-12
                    or not p_cached.get("checkpoint")
                    or not Path(p_cached["checkpoint"]).exists()
                ):
                    p_cached = None
                need_pt = (
                    (seed_filter is None or seed in seed_filter)
                    and (arm_filter is None or aname in arm_filter)
                    and (engine_filter is None or "pytorch" in engine_filter)
                    and p_cached is None
                )
                if need_pt:
                    # Extract exact deterministic initial weights w0 & layout from BCIR
                    sp_init = make_spec(
                        mixers=mixers, vocab=V, width=D, heads=H, kvheads=kvh, ff=ff,
                        batch=1, time=16, feat_dim=fdim, feat_gate=fgate, mup_d_base=128, threads=1, seed=seed,
                    )
                    with AmixModel(lib, sp_init) as mi:
                        lay = mi.layout()
                        w0 = mi.weights_view().copy()
                    pt = TorchAdvMixer(
                        lay, mixers, vocab=V, width=D, heads=H, kvheads=kvh, ff=ff, max_t=T,
                        feat_dim=fdim, feat_gate=fgate, rec_dtype=torch.float64,
                    )
                    if fdim > 0:
                        pt.set_vocab_feats(torch.from_numpy(uc8b_feats))
                    pt.from_bcir(torch.from_numpy(w0))
                    opt = torch.optim.AdamW(pt.mup_param_groups(LR, wd=0.1, mup_d_base=128),
                                            betas=(0.9, 0.95), eps=1e-8, fused=True)
                    X_all = torch.from_numpy(tr_tk_s.astype(np.int64))
                    Y_all = torch.from_numpy(tr_tg_s.astype(np.int64))
                    pt_losses = np.empty(STEPS, dtype=np.float64)
                    pt_sms = np.empty(STEPS, dtype=np.float64)
                    t0 = time.perf_counter()
                    for s in range(STEPS):
                        ts0 = time.perf_counter()
                        for g in opt.param_groups:
                            g["lr"] = float(lrs[s]) * g["lr_mult"]
                        opt.zero_grad(set_to_none=False)
                        lg = pt(X_all[s])
                        loss = F.cross_entropy(lg.reshape(-1, V), Y_all[s].reshape(-1))
                        loss.backward()
                        torch.nn.utils.clip_grad_norm_(pt.parameters(), 1.0)
                        opt.step()
                        pt_losses[s] = float(loss.item())
                        pt_sms[s] = (time.perf_counter() - ts0) * 1000.0
                    pt_wall_s = time.perf_counter() - t0
                    w_pt = pt.to_bcir(n_p).numpy()
                    with AmixModel(lib, sp) as ms:
                        if fdim > 0:
                            ms.set_vocab_feats(uc8b_feats)
                        ms.weights_view()[:] = w_pt
                        ev_pt = {sname: ms.eval_dataset(etk, etg, tok_bytes) for sname, (etk, etg) in eval_batched.items()}
                        ev_pt["test_pooled_bpb"] = round(0.5 * (ev_pt["test_bcir"]["bpb"] + ev_pt["test_gpt"]["bpb"]), 5)
                        ck_pt = ckpt_dir / f"L1_PYTORCH_{aname}_s{seed}_st{STEPS}.amixckpt"
                        ms.save_checkpoint(ck_pt)
                    p_rec = {
                        "track": "L1", "engine": "PyTorch_2.16_FP32",
                        "arm": aname, "seed": seed, "mixers": mixers, "kvheads": kvh,
                        "ff": ff, "n_params": n_p, "feat_dim": fdim, "feat_gate": fgate,
                        "steps": STEPS, "warmup": WARMUP, "tokens": STEPS * B * T,
                        "lr": LR, "wd": 0.1, "clip": 1.0, "schedule": "cosine",
                        "wall_s": round(pt_wall_s, 2),
                        "median_step_ms": round(float(np.median(pt_sms[5:])), 2),
                        "train_tok_s": round((STEPS * B * T) / pt_wall_s, 1),
                        "opt_state_mib": round(2.0 * n_p * 4.0 / (1024**2), 2),
                        "loss_first5": round(float(np.mean(pt_losses[:5])), 5),
                        "loss_last20": round(float(np.mean(pt_losses[-20:])), 5),
                        "nan_inf": int(np.count_nonzero(~np.isfinite(pt_losses))),
                        "eval": ev_pt, "checkpoint": str(ck_pt),
                    }
                    p_json.write_text(json.dumps(p_rec, indent=2) + "\n")
                    p_cached = p_rec
                    print(
                        f"  [L1 PT2 ] {aname:18s} s{seed} | {p_rec['train_tok_s']:7.0f} tok/s ({pt_wall_s:5.1f}s) | "
                        f"dev={ev_pt['dev']['bpb']:.4f} pool={ev_pt['test_pooled_bpb']:.4f} BPB"
                    )
                if p_cached is not None:
                    runs.append(p_cached)
    return {"config": {"B": B, "T": T, "D": D, "H": H, "L": 6, "V": V, "steps": STEPS, "warmup": WARMUP, "tokens": STEPS*B*T, "lr": LR, "wd": 0.1, "clip": 1.0, "seeds": list(SEEDS)}, "runs": runs}


def run_track1c_r0_recall(
    lib, steps: int = 900,
    seed_filter: set[int] | None = None,
    engine_filter: set[str] | None = None,
    arm_filter: set[str] | None = None,
) -> dict:
    print(f"\n=== TRACK 1C: MATCHED MULTI-SEED R0 ASSOCIATIVE RECALL (T=64, B=16, {steps} steps, tied=1, lr=2e-3, +4x T=256 extrap) ===")
    torch.set_num_threads(2)
    B, T, D, H, V, b0_ff = 16, 64, 128, 4, 512, 352
    STEPS = steps
    WARMUP = max(25, STEPS // 30)
    LR = 2e-3
    WD = 0.02
    SEEDS = (101, 202)
    ckpt_dir = WORK / "checkpoints/r0"
    run_dir = WORK / "results/runs_r0"
    ckpt_dir.mkdir(parents=True, exist_ok=True)
    run_dir.mkdir(parents=True, exist_ok=True)

    eval_t64 = ["kv1_T64", "kv2_T64", "kv4_T64", "mqar8_T64", "ordered_T64", "passkey_T64"]
    eval_t256 = ["kv1_T256", "ordered_T256", "passkey_T256"]
    eval_sets = {}
    for en in eval_t64:
        inp, tgt, ev_v, ev_T = load_rcl(WORK / f"data/r0_t64/eval/{en}.rcl")
        assert ev_v == V and ev_T == 64
        eval_sets[en] = (inp.reshape(-1, 16, ev_T), tgt.reshape(-1, 16, ev_T), ev_T)
    for en in eval_t256:
        inp, tgt, ev_v, ev_T = load_rcl(DATA_BASE / f"recall/eval/{en}.rcl")
        assert ev_v == V and ev_T == 256
        eval_sets[en] = (inp.reshape(-1, 8, ev_T), tgt.reshape(-1, 8, ev_T), ev_T)

    with AmixModel(lib, make_spec(mixers=["gqa"]*4, vocab=V, width=D, heads=H, kvheads=2, ff=b0_ff, batch=1, time=16, tied=1, threads=1)) as m0:
        target_p = m0.n_params

    def matched_ff_tied(mixers: list[str], kvh: int) -> tuple[int, int]:
        best_ff, best_p, best_err = 352, 0, 10**18
        for ff_val in range(256, 640, 16):
            sp = make_spec(mixers=mixers, vocab=V, width=D, heads=H, kvheads=kvh, ff=ff_val, batch=1, time=16, tied=1, threads=1, seed=1)
            with AmixModel(lib, sp) as m:
                p = m.n_params
            err = abs(p - target_p)
            if err < best_err:
                best_ff, best_p, best_err = ff_val, p, err
        return best_ff, best_p

    arm_defs = [
        ("B0_GQA", ["gqa"] * 4, 2),
        ("WG11_WedgeGQA", ["wedge", "gqa"] * 2, 2),
        ("MWMG_Hybrid", ["mpk", "wedge", "mpk", "gqa"], 1),
        ("Triad_GW_R0", ["mpk", "gqa", "wedge", "gqa"], 1),
    ]
    lrs = cosine_lrs(STEPS, LR, WARMUP)
    runs = []

    def eval_r0_weights(w_flat: np.ndarray, mixers: list[str], kvh: int, ff: int) -> dict:
        out_ev = {}
        for ev_T, ev_B in ((64, 16), (256, 8)):
            sp_e = make_spec(mixers=mixers, vocab=V, width=D, heads=H, kvheads=kvh, ff=ff,
                             batch=ev_B, time=ev_T, tied=1, mup_d_base=128, mm_mode=1, threads=2, seed=1)
            with AmixModel(lib, sp_e) as me:
                me.weights_view()[:] = w_flat
                for en, (etk, etg, tlen) in eval_sets.items():
                    if tlen == ev_T:
                        r = me.eval_dataset(etk, etg, None)
                        out_ev[en] = {"acc_pct": round(100.0 * r["acc"], 2), "ce": round(r["ce"], 5)}
        return out_ev

    for seed in SEEDS:
        r_inp, r_tgt, r_v, r_T = load_rcl(WORK / f"data/r0_t64/r0_train_T64_s{seed}.rcl")
        assert r_v == V and r_T == T
        n_win = STEPS * B
        idx = np.arange(n_win) % len(r_inp)
        tr_tk = r_inp[idx].reshape(STEPS, B, T)
        tr_tg = r_tgt[idx].reshape(STEPS, B, T)

        for aname, mixers, kvh in arm_defs:
            ff, n_p = matched_ff_tied(mixers, kvh)
            sp = make_spec(
                mixers=mixers, vocab=V, width=D, heads=H, kvheads=kvh, ff=ff,
                batch=B, time=T, tied=1, mup_d_base=128, mm_mode=1, threads=2, seed=seed,
            )
            b_json = run_dir / f"R0_BCIR_{aname}_s{seed}_st{STEPS}.json"
            b_expected = {
                "track": "R0", "engine": "BCIR_AVX2", "arm": aname, "seed": seed,
                "mixers": mixers, "kvheads": kvh, "ff": ff, "n_params": n_p, "tied": True,
                "steps": STEPS, "batch": B, "time": T, "tokens": STEPS * B * T, "lr": LR, "wd": WD,
            }
            b_cached = _cached_run_matches(b_json, b_expected)
            if b_cached is None and STEPS == 900:
                legacy_b = run_dir / f"R0_BCIR_{aname}_s{seed}.json"
                b_cached = _cached_run_matches(legacy_b, b_expected)
            if b_cached is not None and (
                b_cached.get("warmup", WARMUP) != WARMUP
                or abs(float(b_cached.get("clip", 1.0)) - 1.0) > 1e-12
                or not b_cached.get("checkpoint")
                or not Path(b_cached["checkpoint"]).exists()
            ):
                b_cached = None
            need_bcir = (
                (seed_filter is None or seed in seed_filter)
                and (arm_filter is None or aname in arm_filter)
                and (engine_filter is None or "bcir" in engine_filter)
                and b_cached is None
            )
            if need_bcir:
                with AmixModel(lib, sp) as mb:
                    t0 = time.perf_counter()
                    losses, step_ms, _ = mb.train_steps(tr_tk, tr_tg, lrs, wd=WD, clip=1.0)
                    wall_s = time.perf_counter() - t0
                    w_bcir = mb.weights_view().copy()
                    ck_b = ckpt_dir / f"R0_BCIR_{aname}_s{seed}_st{STEPS}.amixckpt"
                    mb.save_checkpoint(ck_b)
                ev_b = eval_r0_weights(w_bcir, mixers, kvh, ff)
                b_rec = {
                    "track": "R0", "engine": "BCIR_AVX2", "arm": aname, "seed": seed,
                    "mixers": mixers, "kvheads": kvh, "ff": ff, "n_params": n_p, "tied": True,
                    "steps": STEPS, "warmup": WARMUP, "batch": B, "time": T, "tokens": STEPS * B * T,
                    "lr": LR, "wd": WD, "clip": 1.0, "schedule": "cosine",
                    "wall_s": round(wall_s, 2),
                    "median_step_ms": round(float(np.median(step_ms[5:])), 2),
                    "train_tok_s": round((STEPS * B * T) / wall_s, 1),
                    "loss_last20": round(float(np.mean(losses[-20:])), 5),
                    "nan_inf": int(np.count_nonzero(~np.isfinite(losses))),
                    "eval": ev_b, "checkpoint": str(ck_b),
                }
                b_json.write_text(json.dumps(b_rec, indent=2) + "\n")
                b_cached = b_rec
                print(
                    f"  [R0 BCIR] {aname:15s} s{seed} | {b_rec['train_tok_s']:7.0f} tok/s ({wall_s:4.1f}s) | "
                    f"kv1={ev_b['kv1_T64']['acc_pct']:5.1f}% kv2={ev_b['kv2_T64']['acc_pct']:5.1f}% "
                    f"ord64={ev_b['ordered_T64']['acc_pct']:5.1f}% pk64={ev_b['passkey_T64']['acc_pct']:5.1f}% "
                    f"ord256={ev_b['ordered_T256']['acc_pct']:5.1f}%"
                )
            if b_cached is not None:
                runs.append(b_cached)

            p_json = run_dir / f"R0_PYTORCH_{aname}_s{seed}_st{STEPS}.json"
            p_expected = {
                "track": "R0", "engine": "PyTorch_2.16_FP32", "arm": aname, "seed": seed,
                "mixers": mixers, "kvheads": kvh, "ff": ff, "n_params": n_p, "tied": True,
                "steps": STEPS, "batch": B, "time": T, "tokens": STEPS * B * T, "lr": LR, "wd": WD,
            }
            p_cached = _cached_run_matches(p_json, p_expected)
            if p_cached is None and STEPS == 900:
                legacy_p = run_dir / f"R0_PYTORCH_{aname}_s{seed}.json"
                p_cached = _cached_run_matches(legacy_p, p_expected)
            if p_cached is not None and (
                p_cached.get("warmup", WARMUP) != WARMUP
                or abs(float(p_cached.get("clip", 1.0)) - 1.0) > 1e-12
                or not p_cached.get("checkpoint")
                or not Path(p_cached["checkpoint"]).exists()
            ):
                p_cached = None
            need_pt = (
                (seed_filter is None or seed in seed_filter)
                and (arm_filter is None or aname in arm_filter)
                and (engine_filter is None or "pytorch" in engine_filter)
                and p_cached is None
            )
            if need_pt:
                sp_init = make_spec(
                    mixers=mixers, vocab=V, width=D, heads=H, kvheads=kvh, ff=ff,
                    batch=1, time=16, tied=1, mup_d_base=128, threads=1, seed=seed,
                )
                with AmixModel(lib, sp_init) as mi:
                    lay = mi.layout()
                    w0 = mi.weights_view().copy()
                pt = TorchAdvMixer(lay, mixers, vocab=V, width=D, heads=H, kvheads=kvh, ff=ff, max_t=T, rec_dtype=torch.float64)
                pt.from_bcir(torch.from_numpy(w0))
                opt = torch.optim.AdamW(pt.mup_param_groups(LR, wd=WD, mup_d_base=128),
                                        betas=(0.9, 0.95), eps=1e-8, fused=True)
                X_all = torch.from_numpy(tr_tk.astype(np.int64))
                Y_all = torch.from_numpy(tr_tg.astype(np.int64))
                pt_losses = np.empty(STEPS, dtype=np.float64)
                pt_sms = np.empty(STEPS, dtype=np.float64)
                t0 = time.perf_counter()
                for s in range(STEPS):
                    ts0 = time.perf_counter()
                    for g in opt.param_groups:
                        g["lr"] = float(lrs[s]) * g["lr_mult"]
                    opt.zero_grad(set_to_none=False)
                    lg = pt(X_all[s])
                    loss = F.cross_entropy(lg.reshape(-1, V), Y_all[s].reshape(-1), ignore_index=0xFFFF)
                    loss.backward()
                    torch.nn.utils.clip_grad_norm_(pt.parameters(), 1.0)
                    opt.step()
                    pt_losses[s] = float(loss.item())
                    pt_sms[s] = (time.perf_counter() - ts0) * 1000.0
                pt_wall_s = time.perf_counter() - t0
                w_pt = pt.to_bcir(n_p).numpy()
                with AmixModel(lib, sp) as ms:
                    ms.weights_view()[:] = w_pt
                    ck_p = ckpt_dir / f"R0_PYTORCH_{aname}_s{seed}_st{STEPS}.amixckpt"
                    ms.save_checkpoint(ck_p)
                ev_p = eval_r0_weights(w_pt, mixers, kvh, ff)
                p_rec = {
                    "track": "R0", "engine": "PyTorch_2.16_FP32", "arm": aname, "seed": seed,
                    "mixers": mixers, "kvheads": kvh, "ff": ff, "n_params": n_p, "tied": True,
                    "steps": STEPS, "warmup": WARMUP, "batch": B, "time": T, "tokens": STEPS * B * T,
                    "lr": LR, "wd": WD, "clip": 1.0, "schedule": "cosine",
                    "wall_s": round(pt_wall_s, 2),
                    "median_step_ms": round(float(np.median(pt_sms[5:])), 2),
                    "train_tok_s": round((STEPS * B * T) / pt_wall_s, 1),
                    "loss_last20": round(float(np.mean(pt_losses[-20:])), 5),
                    "nan_inf": int(np.count_nonzero(~np.isfinite(pt_losses))),
                    "eval": ev_p, "checkpoint": str(ck_p),
                }
                p_json.write_text(json.dumps(p_rec, indent=2) + "\n")
                p_cached = p_rec
                print(
                    f"  [R0 PT2 ] {aname:15s} s{seed} | {p_rec['train_tok_s']:7.0f} tok/s ({pt_wall_s:4.1f}s) | "
                    f"kv1={ev_p['kv1_T64']['acc_pct']:5.1f}% kv2={ev_p['kv2_T64']['acc_pct']:5.1f}% "
                    f"ord64={ev_p['ordered_T64']['acc_pct']:5.1f}% pk64={ev_p['passkey_T64']['acc_pct']:5.1f}% "
                    f"ord256={ev_p['ordered_T256']['acc_pct']:5.1f}%"
                )
            if p_cached is not None:
                runs.append(p_cached)
    return {"config": {"B": B, "T": T, "D": D, "H": H, "L": 4, "V": V, "tied": True, "steps": STEPS, "warmup": WARMUP, "tokens": STEPS*B*T, "lr": LR, "wd": WD, "clip": 1.0, "seeds": list(SEEDS)}, "runs": runs}


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", choices=("1a", "1b", "1c", "all"), default="all")
    ap.add_argument("--l1-steps", type=int, default=120)
    ap.add_argument("--r0-steps", type=int, default=350)
    ap.add_argument("--seeds", type=str, default="")
    ap.add_argument("--engines", type=str, default="")
    ap.add_argument("--arms", type=str, default="")
    ap.add_argument("--geom", type=str, default="")
    args = ap.parse_args()

    sf = {int(x) for x in args.seeds.split(",") if x.strip()} or None
    ef = {x.strip().lower() for x in args.engines.split(",") if x.strip()} or None
    af = {x.strip() for x in args.arms.split(",") if x.strip()} or None

    lib = load_lib(WORK / "lib/libbcir_avx2_mixer.so")
    uc8b_feats = build_bpe4096_uc8b_features(
        DATA_BASE / "corpus/tokenizer_bpe4096.json", 4096, WORK / "data/bpe4096_uc8b_f156.npy"
    )
    out_dir = WORK / "results"
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.stage in ("1a", "all"):
        t1a = run_track1a_speed(lib, uc8b_feats, geom_filter=args.geom, arm_filter=af)
        (out_dir / "track1a_step_speed.json").write_text(json.dumps(t1a, indent=2) + "\n")

    if args.stage in ("1b", "all"):
        t1b = run_track1b_l1_training(lib, uc8b_feats, steps=args.l1_steps, seed_filter=sf, engine_filter=ef, arm_filter=af)
        (out_dir / "track1b_l1_training.json").write_text(json.dumps(t1b, indent=2) + "\n")

    if args.stage in ("1c", "all"):
        t1c = run_track1c_r0_recall(lib, steps=args.r0_steps, seed_filter=sf, engine_filter=ef, arm_filter=af)
        (out_dir / "track1c_r0_recall.json").write_text(json.dumps(t1c, indent=2) + "\n")

    rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
    print(f"\nTrack 1 ({args.stage}) COMPLETE. Peak RSS={rss_mb:.1f} MiB. Saved results to {out_dir}")


if __name__ == "__main__":
    main()
