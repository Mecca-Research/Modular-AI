#!/usr/bin/env python3
"""Stage 4: WG11_oNorm Stabilization, 3-Seed x 900-Step Matrix, WSD Secondary-Cliff
Unlock (1,800 & Iso-Wall-Clock <= 266.91s), Memory/Determinism Scoreboard, & L1 Check.

Design rules:
- NEVER imports torch at module level so BCIR-only runs report genuine uncontaminated
  process Peak RSS (ru_maxrss & /proc/self/status VmHWM).
- Identical initial weights w0, identical mup_v1 AdamW (0.5x LR on layer mats, wd=0
  on norms), identical R0 datasets (s101, s202, s303), single FP32 rescorer.
- Saves every trained checkpoint (.amixckpt) for archival into Modular-AI.
"""
from __future__ import annotations

import argparse
import json
import math
import resource
import sys
import time
from pathlib import Path

import numpy as np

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

PYTORCH_2X_WALL_BUDGET_S = 266.91


def get_peak_rss_mib() -> float:
    """Return process peak resident set size in MiB (Linux ru_maxrss is in KiB)."""
    ru_mib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmHWM:"):
                kb = float(line.split()[1])
                return max(ru_mib, kb / 1024.0)
    except OSError:
        pass
    return ru_mib


def load_rcl(path: Path) -> tuple[np.ndarray, np.ndarray, int, int]:
    raw = path.read_bytes()
    assert raw[:8] == b"BCIRRCL1"
    h = np.frombuffer(raw[8:40], "<u4")
    vocab, n, T = int(h[1]), int(h[2]), int(h[3])
    N = n * T
    inp = np.frombuffer(raw, "<u2", N, 64).reshape(n, T).astype(np.uint32)
    tgt = np.frombuffer(raw, "<u2", N, 64 + 2 * N).reshape(n, T).astype(np.uint32)
    return inp, tgt, vocab, T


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


def cosine_lrs(steps: int, peak_lr: float, warmup: int, min_ratio: float = 0.1) -> np.ndarray:
    lrs = np.empty(steps, dtype=np.float64)
    for s in range(steps):
        if s < warmup:
            lrs[s] = peak_lr * (s + 1) / max(1, warmup)
        else:
            prog = (s - warmup) / max(1, steps - warmup)
            lrs[s] = peak_lr * (min_ratio + (1.0 - min_ratio) * 0.5 * (1.0 + math.cos(math.pi * prog)))
    return lrs


def wsd_lrs(
    steps: int,
    peak_lr: float,
    warmup: int,
    decay_frac: float = 0.2,
    min_ratio: float = 0.1,
    decay_shape: str = "linear",
) -> np.ndarray:
    """Warmup-Stable-Decay LR schedule: linear warmup, constant peak_lr through
    (1 - decay_frac) of total steps, then cooldown to peak_lr * min_ratio."""
    lrs = np.empty(steps, dtype=np.float64)
    decay_start = max(warmup, int(round(steps * (1.0 - decay_frac))))
    decay_len = max(1, steps - decay_start)
    for s in range(steps):
        if s < warmup:
            lrs[s] = peak_lr * (s + 1) / max(1, warmup)
        elif s < decay_start:
            lrs[s] = peak_lr
        else:
            prog = (s - decay_start + 1) / decay_len
            if decay_shape == "1msqrt":
                frac = 1.0 - math.sqrt(min(1.0, max(0.0, prog)))
            else:
                frac = 1.0 - min(1.0, max(0.0, prog))
            lrs[s] = peak_lr * (min_ratio + (1.0 - min_ratio) * frac)
    return lrs


def build_lrs(schedule: str, steps: int, peak_lr: float, warmup: int) -> np.ndarray:
    if schedule == "cosine":
        return cosine_lrs(steps, peak_lr, warmup, min_ratio=0.1)
    if schedule == "wsd":
        return wsd_lrs(steps, peak_lr, warmup, decay_frac=0.2, min_ratio=0.1, decay_shape="linear")
    if schedule == "wsd_sqrt":
        return wsd_lrs(steps, peak_lr, warmup, decay_frac=0.2, min_ratio=0.1, decay_shape="1msqrt")
    raise ValueError(f"Unknown schedule: {schedule}")


def load_r0_eval_sets() -> dict[str, tuple[np.ndarray, np.ndarray, int]]:
    eval_t64 = ["kv1_T64", "kv2_T64", "kv4_T64", "mqar8_T64", "ordered_T64", "passkey_T64"]
    eval_t256 = ["kv1_T256", "ordered_T256", "passkey_T256"]
    out = {}
    for en in eval_t64:
        inp, tgt, v, T = load_rcl(WORK / f"data/r0_t64/eval/{en}.rcl")
        assert v == 512 and T == 64
        out[en] = (inp.reshape(-1, 16, 64), tgt.reshape(-1, 16, 64), 64)
    for en in eval_t256:
        inp, tgt, v, T = load_rcl(DATA_BASE / f"recall/eval/{en}.rcl")
        assert v == 512 and T == 256
        out[en] = (inp.reshape(-1, 8, 256), tgt.reshape(-1, 8, 256), 256)
    return out


def eval_r0_weights(
    lib, w_flat: np.ndarray, mixers: list[str], kvh: int, ff: int,
    eval_sets: dict, only_t64_core: bool = False,
) -> dict:
    out_ev = {}
    t_list = ((64, 16),) if only_t64_core else ((64, 16), (256, 8))
    core_names = {"kv1_T64", "kv2_T64", "ordered_T64", "passkey_T64"}
    for ev_T, ev_B in t_list:
        sp_e = make_spec(
            mixers=mixers, vocab=512, width=128, heads=4, kvheads=kvh, ff=ff,
            batch=ev_B, time=ev_T, tied=1, mup_d_base=128, mm_mode=1, threads=2, seed=1,
        )
        with AmixModel(lib, sp_e) as me:
            me.weights_view()[:] = w_flat
            for en, (etk, etg, tlen) in eval_sets.items():
                if tlen != ev_T:
                    continue
                if only_t64_core and en not in core_names:
                    continue
                r = me.eval_dataset(etk, etg, None)
                out_ev[en] = {"acc_pct": round(100.0 * r["acc"], 2), "ce": round(r["ce"], 5)}
    return out_ev


def run_r0_bcir(
    lib,
    *,
    tag: str,
    arm: str,
    mixers: list[str],
    seed: int,
    steps: int,
    warmup: int,
    lr: float,
    wd: float,
    clip: float,
    schedule: str,
    milestone_every: int = 0,
    out_json: Path,
    ckpt_path: Path,
    eval_sets: dict,
) -> dict:
    if out_json.exists():
        rec = json.loads(out_json.read_text())
        print(
            f"  [cached BCIR] {tag} s{seed} | {rec['wall_s']:5.1f}s ({rec['train_tok_s']:6.0f} tok/s) | "
            f"max_gn={rec['max_preclip_gn']:5.2f}@{rec['max_preclip_gn_step']} | "
            f"ord64={rec['eval']['ordered_T64']['acc_pct']:5.1f}% kv1={rec['eval']['kv1_T64']['acc_pct']:5.1f}% "
            f"pk={rec['eval']['passkey_T64']['acc_pct']:5.1f}%",
            flush=True,
        )
        return rec

    B, T, D, H, V, kvh, ff = 16, 64, 128, 4, 512, 2, 304
    lrs = build_lrs(schedule, steps, lr, warmup)
    r_inp, r_tgt, r_v, r_T = load_rcl(WORK / f"data/r0_t64/r0_train_T64_s{seed}.rcl")
    assert r_v == V and r_T == T
    idx = np.arange(steps * B) % len(r_inp)
    tr_tk = r_inp[idx].reshape(steps, B, T)
    tr_tg = r_tgt[idx].reshape(steps, B, T)

    sp = make_spec(
        mixers=mixers, vocab=V, width=D, heads=H, kvheads=kvh, ff=ff,
        batch=B, time=T, tied=1, mup_d_base=128, mm_mode=1, threads=2, seed=seed,
    )
    milestones = {}
    all_losses = []
    all_sms = []
    all_gns = []

    t_total0 = time.perf_counter()
    train_wall_s = 0.0
    with AmixModel(lib, sp) as mb:
        n_p = mb.n_params
        opt_mib = mb.opt_state_bytes() / (1024**2)
        ws_mib = mb.workspace_bytes() / (1024**2)
        chunk = milestone_every if milestone_every > 0 else steps
        s0 = 0
        while s0 < steps:
            s1 = min(steps, s0 + chunk)
            tc0 = time.perf_counter()
            ls, sms, gns = mb.train_steps(tr_tk[s0:s1], tr_tg[s0:s1], lrs[s0:s1], wd=wd, clip=clip)
            train_wall_s += time.perf_counter() - tc0
            all_losses.append(ls)
            all_sms.append(sms)
            all_gns.append(gns)
            if milestone_every > 0 and s1 < steps:
                ev_m = eval_r0_weights(lib, mb.weights_view(), mixers, kvh, ff, eval_sets, only_t64_core=True)
                ev_m["train_loss_last20"] = round(float(np.mean(ls[-20:])), 5)
                ev_m["train_wall_s"] = round(train_wall_s, 2)
                milestones[str(s1)] = ev_m
                print(
                    f"    [{tag} BCIR s{seed} @ {s1:4d} ({train_wall_s:5.1f}s)] "
                    f"ord64={ev_m['ordered_T64']['acc_pct']:5.1f}% kv1={ev_m['kv1_T64']['acc_pct']:5.1f}% "
                    f"pk={ev_m['passkey_T64']['acc_pct']:5.1f}% loss={ev_m['train_loss_last20']:.4f}",
                    flush=True,
                )
            s0 = s1
        w_final = mb.weights_view().copy()
        ckpt_path.parent.mkdir(parents=True, exist_ok=True)
        mb.save_checkpoint(ckpt_path)

    total_wall_s = time.perf_counter() - t_total0
    losses = np.concatenate(all_losses)
    step_ms = np.concatenate(all_sms)
    gnorms = np.concatenate(all_gns)
    max_gn_idx = int(np.argmax(gnorms))
    ev_final = eval_r0_weights(lib, w_final, mixers, kvh, ff, eval_sets, only_t64_core=False)
    if milestone_every > 0:
        milestones[str(steps)] = {
            k: ev_final[k] for k in ("kv1_T64", "kv2_T64", "ordered_T64", "passkey_T64")
        }
        milestones[str(steps)]["train_loss_last20"] = round(float(np.mean(losses[-20:])), 5)
        milestones[str(steps)]["train_wall_s"] = round(train_wall_s, 2)

    rec = {
        "tag": tag, "engine": "BCIR_AVX2", "arm": arm, "mixers": mixers,
        "seed": seed, "ff": ff, "n_params": n_p, "tied": True,
        "steps": steps, "tokens": steps * B * T,
        "schedule": schedule, "warmup": warmup, "lr": lr, "wd": wd, "clip": clip,
        "wall_s": round(train_wall_s, 2),
        "total_wall_incl_milestones_s": round(total_wall_s, 2),
        "within_pytorch_266_91s_budget": bool(train_wall_s <= PYTORCH_2X_WALL_BUDGET_S),
        "median_step_ms": round(float(np.median(step_ms[5:])), 2),
        "train_tok_s": round((steps * B * T) / train_wall_s, 1),
        "steps_per_s": round(steps / train_wall_s, 2),
        "max_preclip_gn": round(float(gnorms[max_gn_idx]), 4),
        "max_preclip_gn_step": max_gn_idx,
        "loss_last20": round(float(np.mean(losses[-20:])), 5),
        "nan_inf": int(np.count_nonzero(~np.isfinite(losses))),
        "opt_state_mib": round(opt_mib, 2),
        "workspace_mib": round(ws_mib, 2),
        "peak_rss_mib": round(get_peak_rss_mib(), 2),
        "eval": ev_final,
        "milestones": milestones,
        "checkpoint": str(ckpt_path),
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(rec, indent=2) + "\n")
    print(
        f"  [DONE BCIR] {tag:22s} s{seed} | {rec['wall_s']:5.1f}s ({rec['train_tok_s']:6.0f} tok/s) | "
        f"max_gn={rec['max_preclip_gn']:5.2f}@{rec['max_preclip_gn_step']} | "
        f"ord64={ev_final['ordered_T64']['acc_pct']:5.1f}% kv1={ev_final['kv1_T64']['acc_pct']:5.1f}% "
        f"kv2={ev_final['kv2_T64']['acc_pct']:5.1f}% pk={ev_final['passkey_T64']['acc_pct']:5.1f}% | "
        f"RSS={rec['peak_rss_mib']:.1f} MiB",
        flush=True,
    )
    return rec


def run_r0_pytorch(
    lib,
    *,
    tag: str,
    arm: str,
    mixers: list[str],
    seed: int,
    steps: int,
    warmup: int,
    lr: float,
    wd: float,
    clip: float,
    schedule: str,
    milestone_every: int = 0,
    out_json: Path,
    ckpt_path: Path,
    eval_sets: dict,
) -> dict:
    if out_json.exists():
        rec = json.loads(out_json.read_text())
        print(
            f"  [cached PT2 ] {tag} s{seed} | {rec['wall_s']:5.1f}s ({rec['train_tok_s']:6.0f} tok/s) | "
            f"max_gn={rec['max_preclip_gn']:5.2f}@{rec['max_preclip_gn_step']} | "
            f"ord64={rec['eval']['ordered_T64']['acc_pct']:5.1f}% kv1={rec['eval']['kv1_T64']['acc_pct']:5.1f}% "
            f"pk={rec['eval']['passkey_T64']['acc_pct']:5.1f}%",
            flush=True,
        )
        return rec

    import torch
    import torch.nn.functional as F
    from torch_adv_mixer import TorchAdvMixer

    torch.set_num_threads(2)
    B, T, D, H, V, kvh, ff = 16, 64, 128, 4, 512, 2, 304
    lrs = build_lrs(schedule, steps, lr, warmup)
    r_inp, r_tgt, r_v, r_T = load_rcl(WORK / f"data/r0_t64/r0_train_T64_s{seed}.rcl")
    assert r_v == V and r_T == T
    idx = np.arange(steps * B) % len(r_inp)
    tr_tk = r_inp[idx].reshape(steps, B, T)
    tr_tg = r_tgt[idx].reshape(steps, B, T)

    sp_init = make_spec(
        mixers=mixers, vocab=V, width=D, heads=H, kvheads=kvh, ff=ff,
        batch=1, time=16, tied=1, mup_d_base=128, threads=1, seed=seed,
    )
    with AmixModel(lib, sp_init) as mi:
        lay = mi.layout()
        w0 = mi.weights_view().copy()
        n_p = mi.n_params

    pt = TorchAdvMixer(lay, mixers, vocab=V, width=D, heads=H, kvheads=kvh, ff=ff, max_t=T, rec_dtype=torch.float64)
    pt.from_bcir(torch.from_numpy(w0))
    opt = torch.optim.AdamW(
        pt.mup_param_groups(lr, wd=wd, mup_d_base=128),
        betas=(0.9, 0.95), eps=1e-8, fused=True,
    )
    X_all = torch.from_numpy(tr_tk.astype(np.int64))
    Y_all = torch.from_numpy(tr_tg.astype(np.int64))

    losses = np.empty(steps, dtype=np.float64)
    step_ms = np.empty(steps, dtype=np.float64)
    gnorms = np.empty(steps, dtype=np.float64)
    milestones = {}

    t_total0 = time.perf_counter()
    train_wall_s = 0.0
    for s in range(steps):
        ts0 = time.perf_counter()
        for g in opt.param_groups:
            g["lr"] = float(lrs[s]) * g["lr_mult"]
        opt.zero_grad(set_to_none=False)
        lg = pt(X_all[s])
        loss = F.cross_entropy(lg.reshape(-1, V), Y_all[s].reshape(-1), ignore_index=0xFFFF)
        loss.backward()
        gn = float(torch.nn.utils.clip_grad_norm_(pt.parameters(), clip).item())
        opt.step()
        dt = time.perf_counter() - ts0
        train_wall_s += dt
        losses[s] = float(loss.item())
        step_ms[s] = dt * 1000.0
        gnorms[s] = gn

        if milestone_every > 0 and (s + 1) % milestone_every == 0 and (s + 1) < steps:
            w_mid = pt.to_bcir(n_p).numpy()
            ev_m = eval_r0_weights(lib, w_mid, mixers, kvh, ff, eval_sets, only_t64_core=True)
            ev_m["train_loss_last20"] = round(float(np.mean(losses[max(0, s - 19) : s + 1])), 5)
            ev_m["train_wall_s"] = round(train_wall_s, 2)
            milestones[str(s + 1)] = ev_m
            print(
                f"    [{tag} PT2  s{seed} @ {s+1:4d} ({train_wall_s:5.1f}s)] "
                f"ord64={ev_m['ordered_T64']['acc_pct']:5.1f}% kv1={ev_m['kv1_T64']['acc_pct']:5.1f}% "
                f"pk={ev_m['passkey_T64']['acc_pct']:5.1f}% loss={ev_m['train_loss_last20']:.4f}",
                flush=True,
            )

    total_wall_s = time.perf_counter() - t_total0
    w_pt = pt.to_bcir(n_p).numpy()
    sp_save = make_spec(
        mixers=mixers, vocab=V, width=D, heads=H, kvheads=kvh, ff=ff,
        batch=B, time=T, tied=1, mup_d_base=128, mm_mode=1, threads=2, seed=seed,
    )
    ckpt_path.parent.mkdir(parents=True, exist_ok=True)
    with AmixModel(lib, sp_save) as ms:
        ms.weights_view()[:] = w_pt
        ms.save_checkpoint(ckpt_path)

    ev_final = eval_r0_weights(lib, w_pt, mixers, kvh, ff, eval_sets, only_t64_core=False)
    if milestone_every > 0:
        milestones[str(steps)] = {
            k: ev_final[k] for k in ("kv1_T64", "kv2_T64", "ordered_T64", "passkey_T64")
        }
        milestones[str(steps)]["train_loss_last20"] = round(float(np.mean(losses[-20:])), 5)
        milestones[str(steps)]["train_wall_s"] = round(train_wall_s, 2)

    max_gn_idx = int(np.argmax(gnorms))
    rec = {
        "tag": tag, "engine": "PyTorch_2.16_FP32", "arm": arm, "mixers": mixers,
        "seed": seed, "ff": ff, "n_params": n_p, "tied": True,
        "steps": steps, "tokens": steps * B * T,
        "schedule": schedule, "warmup": warmup, "lr": lr, "wd": wd, "clip": clip,
        "wall_s": round(train_wall_s, 2),
        "total_wall_incl_milestones_s": round(total_wall_s, 2),
        "median_step_ms": round(float(np.median(step_ms[5:])), 2),
        "train_tok_s": round((steps * B * T) / train_wall_s, 1),
        "steps_per_s": round(steps / train_wall_s, 2),
        "max_preclip_gn": round(float(gnorms[max_gn_idx]), 4),
        "max_preclip_gn_step": max_gn_idx,
        "loss_last20": round(float(np.mean(losses[-20:])), 5),
        "nan_inf": int(np.count_nonzero(~np.isfinite(losses))),
        "opt_state_mib": round(2.0 * n_p * 4.0 / (1024**2), 2),
        "peak_rss_mib": round(get_peak_rss_mib(), 2),
        "eval": ev_final,
        "milestones": milestones,
        "checkpoint": str(ckpt_path),
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(rec, indent=2) + "\n")
    print(
        f"  [DONE PT2 ] {tag:22s} s{seed} | {rec['wall_s']:5.1f}s ({rec['train_tok_s']:6.0f} tok/s) | "
        f"max_gn={rec['max_preclip_gn']:5.2f}@{rec['max_preclip_gn_step']} | "
        f"ord64={ev_final['ordered_T64']['acc_pct']:5.1f}% kv1={ev_final['kv1_T64']['acc_pct']:5.1f}% "
        f"kv2={ev_final['kv2_T64']['acc_pct']:5.1f}% pk={ev_final['passkey_T64']['acc_pct']:5.1f}% | "
        f"RSS={rec['peak_rss_mib']:.1f} MiB",
        flush=True,
    )
    return rec


def run_determinism_and_l1_check(lib, variant: str = "gnorm") -> dict:
    """1) 100-step 1T==2T 0-bit determinism on WG11_{oNorm/gNorm} R0 (s202);
       2) 120-step L1 Real-Text BPB preservation check on 6L WG11_{oNorm/gNorm} (s101)."""
    out_path = WORK / f"results/runs_s4/det_and_l1_{variant}.json"
    if out_path.exists():
        return json.loads(out_path.read_text())

    wkind = "wedge_gnorm" if variant == "gnorm" else "wedge_onorm"
    arm_nm = "WG11_gNorm" if variant == "gnorm" else "WG11_oNorm"

    # 1. 100-step 1T == 2T exact bit determinism on R0
    B, T, D, H, V, kvh, ff, seed = 16, 64, 128, 4, 512, 2, 304, 202
    mixers = [wkind, "gqa", wkind, "gqa"]
    r_inp, r_tgt, _, _ = load_rcl(WORK / f"data/r0_t64/r0_train_T64_s{seed}.rcl")
    idx = np.arange(100 * B) % len(r_inp)
    tk = r_inp[idx].reshape(100, B, T)
    tg = r_tgt[idx].reshape(100, B, T)
    lrs = wsd_lrs(100, 2.5e-3, 30)

    sp1 = make_spec(mixers=mixers, vocab=V, width=D, heads=H, kvheads=kvh, ff=ff, batch=B, time=T, tied=1, mup_d_base=128, mm_mode=1, threads=1, seed=seed)
    sp2 = make_spec(mixers=mixers, vocab=V, width=D, heads=H, kvheads=kvh, ff=ff, batch=B, time=T, tied=1, mup_d_base=128, mm_mode=1, threads=2, seed=seed)
    with AmixModel(lib, sp1) as m1, AmixModel(lib, sp2) as m2:
        l1, _, g1 = m1.train_steps(tk, tg, lrs, wd=0.02, clip=0.5)
        l2, _, g2 = m2.train_steps(tk, tg, lrs, wd=0.02, clip=0.5)
        w1 = m1.weights_view().copy()
        w2 = m2.weights_view().copy()
        w_bit_diffs = int(np.count_nonzero(w1.view(np.uint32) != w2.view(np.uint32)))
        lg1 = m1.forward(tk[-1])
        lg2 = m2.forward(tk[-1])
        lg_bit_diffs = int(np.count_nonzero(lg1.view(np.uint32) != lg2.view(np.uint32)))
    det_rec = {
        "arm": arm_nm,
        "steps": 100,
        "seed": seed,
        "n_params": len(w1),
        "weight_bit_diffs_1T_vs_2T": w_bit_diffs,
        "logit_bit_diffs_1T_vs_2T": lg_bit_diffs,
        "max_loss_abs_diff": float(np.max(np.abs(l1 - l2))),
        "max_gn_abs_diff": float(np.max(np.abs(g1 - g2))),
        "pass": bool(w_bit_diffs == 0 and lg_bit_diffs == 0),
    }
    print(
        f"  [1T==2T 100-STEP DET {arm_nm}] w_bit_diffs={w_bit_diffs} lg_bit_diffs={lg_bit_diffs} "
        f"loss_diff={det_rec['max_loss_abs_diff']:.2e} PASS={det_rec['pass']}",
        flush=True,
    )
    assert det_rec["pass"]

    # 2. L1 Real-Text BPB preservation check (6L, D=256, H=4, kvh=2, V=4096)
    B1, T1, D1, H1, V1, STEPS1 = 8, 256, 256, 4, 4096, 120
    mix1 = [wkind, "gqa"] * 3
    tok_bytes = np.fromfile(DATA_BASE / "corpus/tok_byte_lens.u8", dtype=np.uint8)
    eval_batched = {
        "dev": tuple(x.reshape(-1, B1, T1) for x in load_u16_shard(DATA_BASE / "corpus/dev.bin", 128, T1, 1, stride_eval=True)),
        "test_bcir": tuple(x.reshape(-1, B1, T1) for x in load_u16_shard(DATA_BASE / "corpus/test_bcir.bin", 64, T1, 2, stride_eval=True)),
        "test_gpt": tuple(x.reshape(-1, B1, T1) for x in load_u16_shard(DATA_BASE / "corpus/test_gpt.bin", 128, T1, 3, stride_eval=True)),
    }
    t1b = json.loads((WORK / "results/track1b_l1_training.json").read_text())["runs"]
    wg11_l1_ref = next(r for r in t1b if r["arm"] == "WG11_WedgeGQA" and r["engine"] == "BCIR_AVX2" and r["seed"] == 101)
    ff1 = int(wg11_l1_ref["ff"])
    tr_tk, tr_tg = load_u16_shard(DATA_BASE / "corpus/train.bin", STEPS1 * B1, T1, 101 * 1009, stride_eval=False)
    tr_tk_s, tr_tg_s = tr_tk.reshape(STEPS1, B1, T1), tr_tg.reshape(STEPS1, B1, T1)
    lrs1 = cosine_lrs(STEPS1, 2e-3, max(10, STEPS1 // 10))

    sp_l1 = make_spec(
        mixers=mix1, vocab=V1, width=D1, heads=H1, kvheads=2, ff=ff1,
        batch=B1, time=T1, mup_d_base=128, mm_mode=1, threads=2, seed=101,
    )
    ck_l1 = WORK / f"checkpoints/l1/L1_BCIR_{arm_nm}_s101.amixckpt"
    with AmixModel(lib, sp_l1) as ml:
        t0 = time.perf_counter()
        ls1, sms1, gns1 = ml.train_steps(tr_tk_s, tr_tg_s, lrs1, wd=0.1, clip=0.5)
        wall_s1 = time.perf_counter() - t0
        ev1 = {k: ml.eval_dataset(etk, etg, tok_bytes) for k, (etk, etg) in eval_batched.items()}
        ev1["test_pooled_bpb"] = round(0.5 * (ev1["test_bcir"]["bpb"] + ev1["test_gpt"]["bpb"]), 5)
        ml.save_checkpoint(ck_l1)
        n_p1 = ml.n_params
    l1_rec = {
        "arm": arm_nm, "engine": "BCIR_AVX2", "seed": 101, "ff": ff1, "n_params": n_p1,
        "steps": STEPS1, "tokens": STEPS1 * B1 * T1, "lr": 2e-3, "wd": 0.1, "clip": 0.5,
        "wall_s": round(wall_s1, 2),
        "train_tok_s": round((STEPS1 * B1 * T1) / wall_s1, 1),
        "max_preclip_gn": round(float(np.max(gns1)), 4),
        "eval": ev1,
        "ref_wg11_s101_pooled_bpb": wg11_l1_ref["eval"]["test_pooled_bpb"],
        "delta_bpb_vs_wg11": round(ev1["test_pooled_bpb"] - wg11_l1_ref["eval"]["test_pooled_bpb"], 5),
        "checkpoint": str(ck_l1),
        "peak_rss_mib": round(get_peak_rss_mib(), 2),
    }
    print(
        f"  [L1 PRESERVATION {arm_nm} s101] {l1_rec['train_tok_s']:.0f} tok/s ({wall_s1:.1f}s) | "
        f"pooled_bpb={ev1['test_pooled_bpb']:.4f} vs WG11={l1_rec['ref_wg11_s101_pooled_bpb']:.4f} "
        f"(delta={l1_rec['delta_bpb_vs_wg11']:+.4f}) | max_gn={l1_rec['max_preclip_gn']:.2f}",
        flush=True,
    )
    out = {"determinism_100s": det_rec, "l1_preservation_s101": l1_rec}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, indent=2) + "\n")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--phase",
        required=True,
        choices=(
            "base-s303-bcir", "base-s303-pt",
            "1a-bcir", "1a-pt",
            "1b-bcir", "1b-pt",
            "wsd-1800-bcir", "wsd-1800-pt",
            "wsd-2700-bcir", "wsd-isotime-bcir",
            "det-l1", "summarize",
        ),
    )
    ap.add_argument("--variant", choices=("onorm", "gnorm"), default="onorm")
    ap.add_argument("--seeds", type=str, default="101,202,303")
    ap.add_argument("--steps", type=int, default=0, help="Override step count")
    ap.add_argument("--lr", type=float, default=0.0, help="Override peak LR")
    ap.add_argument("--wd", type=float, default=-1.0, help="Override weight decay")
    ap.add_argument("--warmup", type=int, default=-1, help="Override warmup")
    ap.add_argument("--clip", type=float, default=-1.0, help="Override grad clip")
    ap.add_argument("--schedule", type=str, default="", help="Override schedule (cosine/wsd/wsd_sqrt)")
    ap.add_argument("--tag-suffix", type=str, default="")
    args = ap.parse_args()

    seeds = [int(x) for x in args.seeds.split(",") if x.strip()]
    lib = load_lib(WORK / "lib/libbcir_avx2_mixer.so")
    rdir = WORK / "results/runs_s4"
    cdir = WORK / "checkpoints/r0_s4"
    rdir.mkdir(parents=True, exist_ok=True)
    cdir.mkdir(parents=True, exist_ok=True)
    eval_sets = load_r0_eval_sets()

    vkind = "wedge_gnorm" if args.variant == "gnorm" else "wedge_onorm"
    varm = "WG11_gNorm" if args.variant == "gnorm" else "WG11_oNorm"
    vtag = "gNorm" if args.variant == "gnorm" else "oNorm"
    vmix = [vkind, "gqa", vkind, "gqa"]
    base_mix = ["wedge", "gqa", "wedge", "gqa"]
    sfx = f"_{args.tag_suffix}" if args.tag_suffix else ""
    clip_v = args.clip if args.clip > 0 else 0.5

    if args.phase == "base-s303-bcir":
        for sd in seeds:
            run_r0_bcir(
                lib, tag="Base_WG11_900s", arm="WG11_WedgeGQA", mixers=base_mix,
                seed=sd, steps=900, warmup=30, lr=2e-3, wd=0.02, clip=1.0, schedule="cosine",
                out_json=rdir / f"Base_WG11_900s_BCIR_s{sd}.json",
                ckpt_path=cdir / f"R0_BCIR_WG11_Base_900s_s{sd}.amixckpt",
                eval_sets=eval_sets,
            )
    elif args.phase == "base-s303-pt":
        for sd in seeds:
            run_r0_pytorch(
                lib, tag="Base_WG11_900s", arm="WG11_WedgeGQA", mixers=base_mix,
                seed=sd, steps=900, warmup=30, lr=2e-3, wd=0.02, clip=1.0, schedule="cosine",
                out_json=rdir / f"Base_WG11_900s_PT_s{sd}.json",
                ckpt_path=cdir / f"R0_PYTORCH_WG11_Base_900s_s{sd}.amixckpt",
                eval_sets=eval_sets,
            )
    elif args.phase == "1a-bcir":
        sch = args.schedule or "cosine"
        lr = args.lr if args.lr > 0 else 2e-3
        wd = args.wd if args.wd >= 0 else 0.02
        wu = args.warmup if args.warmup >= 0 else 30
        st = args.steps if args.steps > 0 else 900
        for sd in seeds:
            run_r0_bcir(
                lib, tag=f"Arm1A_{vtag}_{st}s{sfx}", arm=varm, mixers=vmix,
                seed=sd, steps=st, warmup=wu, lr=lr, wd=wd, clip=clip_v, schedule=sch,
                out_json=rdir / f"Arm1A_{vtag}_{st}s{sfx}_BCIR_s{sd}.json",
                ckpt_path=cdir / f"R0_BCIR_{varm}_Arm1A_{st}s{sfx}_s{sd}.amixckpt",
                eval_sets=eval_sets,
            )
    elif args.phase == "1a-pt":
        sch = args.schedule or "cosine"
        lr = args.lr if args.lr > 0 else 2e-3
        wd = args.wd if args.wd >= 0 else 0.02
        wu = args.warmup if args.warmup >= 0 else 30
        st = args.steps if args.steps > 0 else 900
        for sd in seeds:
            run_r0_pytorch(
                lib, tag=f"Arm1A_{vtag}_{st}s{sfx}", arm=varm, mixers=vmix,
                seed=sd, steps=st, warmup=wu, lr=lr, wd=wd, clip=clip_v, schedule=sch,
                out_json=rdir / f"Arm1A_{vtag}_{st}s{sfx}_PT_s{sd}.json",
                ckpt_path=cdir / f"R0_PYTORCH_{varm}_Arm1A_{st}s{sfx}_s{sd}.amixckpt",
                eval_sets=eval_sets,
            )
    elif args.phase == "1b-bcir":
        sch = args.schedule or "cosine"
        lr = args.lr if args.lr > 0 else 3e-3
        wd = args.wd if args.wd >= 0 else 0.03
        wu = args.warmup if args.warmup >= 0 else 45
        st = args.steps if args.steps > 0 else 900
        for sd in seeds:
            run_r0_bcir(
                lib, tag=f"Arm1B_{vtag}_{st}s{sfx}", arm=varm, mixers=vmix,
                seed=sd, steps=st, warmup=wu, lr=lr, wd=wd, clip=clip_v, schedule=sch,
                out_json=rdir / f"Arm1B_{vtag}_{st}s{sfx}_BCIR_s{sd}.json",
                ckpt_path=cdir / f"R0_BCIR_{varm}_Arm1B_{st}s{sfx}_s{sd}.amixckpt",
                eval_sets=eval_sets,
            )
    elif args.phase == "1b-pt":
        sch = args.schedule or "cosine"
        lr = args.lr if args.lr > 0 else 3e-3
        wd = args.wd if args.wd >= 0 else 0.03
        wu = args.warmup if args.warmup >= 0 else 45
        st = args.steps if args.steps > 0 else 900
        for sd in seeds:
            run_r0_pytorch(
                lib, tag=f"Arm1B_{vtag}_{st}s{sfx}", arm=varm, mixers=vmix,
                seed=sd, steps=st, warmup=wu, lr=lr, wd=wd, clip=clip_v, schedule=sch,
                out_json=rdir / f"Arm1B_{vtag}_{st}s{sfx}_PT_s{sd}.json",
                ckpt_path=cdir / f"R0_PYTORCH_{varm}_Arm1B_{st}s{sfx}_s{sd}.amixckpt",
                eval_sets=eval_sets,
            )
    elif args.phase == "wsd-1800-bcir":
        lr = args.lr if args.lr > 0 else 2.5e-3
        wd = args.wd if args.wd >= 0 else 0.02
        wu = args.warmup if args.warmup >= 0 else 30
        sch = args.schedule or "wsd"
        p = f"WSD_{vtag}_1800s{sfx}" if args.variant == "gnorm" else f"WSD_1800s{sfx}"
        for sd in seeds:
            run_r0_bcir(
                lib, tag=p, arm=varm, mixers=vmix,
                seed=sd, steps=1800, warmup=wu, lr=lr, wd=wd, clip=clip_v, schedule=sch,
                milestone_every=300,
                out_json=rdir / f"{p}_BCIR_s{sd}.json",
                ckpt_path=cdir / f"R0_BCIR_{varm}_{p}_s{sd}.amixckpt",
                eval_sets=eval_sets,
            )
    elif args.phase == "wsd-1800-pt":
        lr = args.lr if args.lr > 0 else 2.5e-3
        wd = args.wd if args.wd >= 0 else 0.02
        wu = args.warmup if args.warmup >= 0 else 30
        sch = args.schedule or "wsd"
        p = f"WSD_{vtag}_1800s{sfx}" if args.variant == "gnorm" else f"WSD_1800s{sfx}"
        for sd in seeds:
            run_r0_pytorch(
                lib, tag=p, arm=varm, mixers=vmix,
                seed=sd, steps=1800, warmup=wu, lr=lr, wd=wd, clip=clip_v, schedule=sch,
                milestone_every=300,
                out_json=rdir / f"{p}_PT_s{sd}.json",
                ckpt_path=cdir / f"R0_PYTORCH_{varm}_{p}_s{sd}.amixckpt",
                eval_sets=eval_sets,
            )
    elif args.phase == "wsd-2700-bcir":
        lr = args.lr if args.lr > 0 else 2.5e-3
        wd = args.wd if args.wd >= 0 else 0.02
        wu = args.warmup if args.warmup >= 0 else 30
        sch = args.schedule or "wsd"
        p = f"WSD_{vtag}_2700s{sfx}" if args.variant == "gnorm" else f"WSD_2700s{sfx}"
        for sd in seeds:
            run_r0_bcir(
                lib, tag=p, arm=varm, mixers=vmix,
                seed=sd, steps=2700, warmup=wu, lr=lr, wd=wd, clip=clip_v, schedule=sch,
                milestone_every=300,
                out_json=rdir / f"{p}_BCIR_s{sd}.json",
                ckpt_path=cdir / f"R0_BCIR_{varm}_{p}_s{sd}.amixckpt",
                eval_sets=eval_sets,
            )
    elif args.phase == "wsd-isotime-bcir":
        st = args.steps if args.steps > 0 else 3000
        lr = args.lr if args.lr > 0 else 2.5e-3
        wd = args.wd if args.wd >= 0 else 0.02
        wu = args.warmup if args.warmup >= 0 else 30
        sch = args.schedule or "wsd"
        p = f"WSD_{vtag}_IsoTime_{st}s{sfx}" if args.variant == "gnorm" else f"WSD_IsoTime_{st}s{sfx}"
        for sd in seeds:
            run_r0_bcir(
                lib, tag=p, arm=varm, mixers=vmix,
                seed=sd, steps=st, warmup=wu, lr=lr, wd=wd, clip=clip_v, schedule=sch,
                milestone_every=300,
                out_json=rdir / f"{p}_BCIR_s{sd}.json",
                ckpt_path=cdir / f"R0_BCIR_{varm}_{p}_s{sd}.amixckpt",
                eval_sets=eval_sets,
            )
    elif args.phase == "det-l1":
        run_determinism_and_l1_check(lib, variant=args.variant)
    elif args.phase == "summarize":
        files = sorted(rdir.glob("*.json"))
        print(f"Found {len(files)} stage4 run files in {rdir}")
        for f in files:
            print(" ", f.name)


if __name__ == "__main__":
    main()
