#!/usr/bin/env python3
"""Experiment A (Upgrade 1): Per-tensor AdaGC EMA Clipping + FP32 Kahan Compensated
Rounding on embed/final_norm + Per-Group cos(g_t, m_{t-1}) Telemetry & Reactive OPAL LR.

Supports crash-atomic incremental execution via --only {2m_a,2m_b,spike,cont10m,finalize}
saving every completed arm immediately to results/expA_partial.json.
"""
from __future__ import annotations

import argparse
import json
import math
import time
from typing import Any, Dict, List

import numpy as np

from common_upgrades import (
    CKPT_10M_Q8,
    OPT_MUON_FP32,
    OPT_Q8_MUON_BF16_GRAD,
    RESULTS_DIR,
    Abi6UpgradesModel,
    AdamWParams,
    decode_bcirq8_ckpt,
    load_wikitext_bytes,
    make_arch7d_10m_spec,
    make_arch7d_2m_spec,
    sample_lm_batches,
    write_csv,
    write_json,
)

PARTIAL_PATH = RESULTS_DIR / "expA_partial.json"


def load_partial() -> Dict[str, Any]:
    if PARTIAL_PATH.exists():
        return json.loads(PARTIAL_PATH.read_text(encoding="utf-8"))
    return {"runs_2m": {}, "spike_stress_test": {}, "continuation_10m": {}}


def save_partial(state: Dict[str, Any]) -> None:
    write_json(PARTIAL_PATH, state)


def cosine_lrs(steps: int, max_lr: float, min_lr: float, warmup: int) -> np.ndarray:
    lrs = np.empty(steps, dtype=np.float64)
    for s in range(steps):
        if s < warmup:
            lrs[s] = max_lr * float(s + 1) / float(max(1, warmup))
        else:
            frac = float(s - warmup) / float(max(1, steps - warmup))
            lrs[s] = min_lr + 0.5 * (max_lr - min_lr) * (1.0 + math.cos(math.pi * frac))
    return lrs


def classify_tensor_group(name: str) -> str:
    if name in ("embed", "lm_head"):
        return "embed"
    if "norm" in name:
        return "norm"
    if ".wv" in name or ".w_uv" in name:
        return "value_proj"
    if any(k in name for k in (".wgate", ".wup", ".wdown")):
        return "mlp"
    if any(k in name for k in (".wa", ".we", ".ww", ".ba_", ".be_", ".bw_")):
        return "gdn2_gates"
    if any(k in name for k in (".wg1", ".wg2", ".bg")):
        return "g1_gate"
    if "canon" in name or "mhc" in name:
        return "canon_mhc"
    return "attn_proj"


def apply_static_group_lrs(model: Abi6UpgradesModel) -> Dict[int, float]:
    base_mults: Dict[int, float] = {}
    for row in model.tensor_telemetry():
        idx = row["index"]
        name = row["name"]
        base = float(row["lr_mult"])
        if ".wv" in name or ".w_uv" in name:
            mult = base * 0.75
        elif name == "final_norm":
            mult = base * 0.50
        else:
            mult = base
        model.set_tensor_lr_mult(idx, mult)
        base_mults[idx] = mult
    return base_mults


def run_2m_regime(
    regime: str,
    seed: int,
    train_stream: np.ndarray,
    val_tk: np.ndarray,
    val_tg: np.ndarray,
    test_tk: np.ndarray,
    test_tg: np.ndarray,
    steps: int = 80,
) -> Dict[str, Any]:
    sp = make_arch7d_2m_spec(batch=4, time_len=128, threads=2, seed=seed)
    tk, tg = sample_lm_batches(train_stream, steps, 4, 128, seed=10000 + seed * 1000)
    lrs = cosine_lrs(steps, max_lr=3.0e-3, min_lr=3.0e-4, warmup=12)
    opt_cfg = AdamWParams(3.0e-3, 0.9, 0.95, 1e-8, 0.01, 3.0)

    with Abi6UpgradesModel(sp, opt_kind=OPT_Q8_MUON_BF16_GRAD) as m:
        ms_before = m.mem_stats()
        m.enable_tensor_telemetry(True)
        base_mults: Dict[int, float] = {r["index"]: float(r["lr_mult"]) for r in m.tensor_telemetry()}

        if regime in ("AdaGC_Only", "AdaGC_Kahan_StaticLR", "AdaGC_Kahan_ReactiveOPAL"):
            m.configure_adagc(enable=True, beta=0.98, lambda_mult=1.05, abs_floor=1e-4, warmup_steps=2)
        if regime in ("AdaGC_Kahan_StaticLR", "AdaGC_Kahan_ReactiveOPAL"):
            m.configure_kahan(embed=True, norm=True)
            base_mults = apply_static_group_lrs(m)
        ms_after = m.mem_stats()

        chunk = 10
        train_seconds = 0.0
        losses: List[float] = []
        gnorms: List[float] = []
        clipped_steps = 0
        group_cos_hist: Dict[str, List[float]] = {}
        cur_scale: Dict[str, float] = {}

        t_wall0 = time.perf_counter()
        for s0 in range(0, steps, chunk):
            s1 = min(steps, s0 + chunk)
            t_tr0 = time.perf_counter()
            evs = m.train_loop(tk[s0:s1], tg[s0:s1], lrs[s0:s1], opt_cfg)
            train_seconds += time.perf_counter() - t_tr0
            for e in evs:
                losses.append(float(e["loss"]))
                gnorms.append(float(e["grad_norm"]))
                if int(e["clipped"]) != 0:
                    clipped_steps += 1
            tt = m.tensor_telemetry()
            by_grp: Dict[str, List[float]] = {}
            for row in tt:
                grp = classify_tensor_group(row["name"])
                by_grp.setdefault(grp, []).append(float(row["grad_mom_cos"]))
            for grp, vals in by_grp.items():
                mc = float(np.mean(vals))
                group_cos_hist.setdefault(grp, []).append(round(mc, 5))
                if regime == "AdaGC_Kahan_ReactiveOPAL" and s1 >= 20:
                    sc = cur_scale.get(grp, 1.0)
                    if mc < -0.05:
                        sc = max(0.50, sc * 0.85)
                    elif mc > 0.15:
                        sc = min(1.20, sc * 1.05)
                    cur_scale[grp] = sc
            if regime == "AdaGC_Kahan_ReactiveOPAL" and cur_scale:
                for info in m.tensor_infos():
                    grp = classify_tensor_group(info["name"])
                    sc = cur_scale.get(grp, 1.0)
                    m.set_tensor_lr_mult(info["index"], base_mults[info["index"]] * sc)

        total_wall = time.perf_counter() - t_wall0
        val_res = m.evaluate(val_tk, val_tg)
        test_res = m.evaluate(test_tk, test_tg)
        tt_final = m.tensor_telemetry()
        total_adagc_hits = sum(int(r["adagc_clip_hits"]) for r in tt_final)
        tel = m.telemetry()

        return {
            "regime": regime,
            "seed": seed,
            "steps": steps,
            "tokens": steps * 4 * 128,
            "persistent_mib": round(ms_after["persistent_bytes"] / (1024 * 1024), 3),
            "kahan_delta_kib": round((ms_after["persistent_bytes"] - ms_before["persistent_bytes"]) / 1024.0, 2),
            "train_seconds": round(train_seconds, 3),
            "total_wall_seconds": round(total_wall, 3),
            "tok_per_s": round((steps * 4 * 128) / max(train_seconds, 1e-6), 1),
            "final_train_loss": round(float(np.mean(losses[-8:])), 5),
            "val_ce": round(float(val_res["ce"]), 5),
            "val_ppl": round(math.exp(float(val_res["ce"])), 4),
            "test_ce": round(float(test_res["ce"]), 5),
            "test_ppl": round(math.exp(float(test_res["ce"])), 4),
            "global_clip_steps": int(clipped_steps),
            "total_adagc_tensor_hits": int(total_adagc_hits),
            "max_grad_norm": round(float(tel["max_grad_norm"]), 4),
            "nonfinite_events": int(tel["nonfinite_events"]),
            "group_cos_mean": {g: round(float(np.mean(v)), 5) for g, v in group_cos_hist.items()},
            "group_cos_final": {g: v[-1] for g, v in group_cos_hist.items()},
            "loss_curve": [round(x, 5) for x in losses],
            "gnorm_curve": [round(x, 4) for x in gnorms],
        }


def run_spike_stress_test(train_stream: np.ndarray, test_tk: np.ndarray, test_tg: np.ndarray) -> Dict[str, Any]:
    steps = 50
    spike_steps = {15, 30, 42}
    sp = make_arch7d_2m_spec(batch=4, time_len=128, threads=2, seed=77)
    tk, tg = sample_lm_batches(train_stream, steps, 4, 128, seed=77000)
    lrs = cosine_lrs(steps, max_lr=3.0e-3, min_lr=5.0e-4, warmup=8)
    opt_cfg = AdamWParams(3.0e-3, 0.9, 0.95, 1e-8, 0.01, 3.0)

    tk_mod = tk.copy()
    tg_mod = tg.copy()
    rng_sp = np.random.default_rng(999)
    for s in spike_steps:
        tk_mod[s] = rng_sp.integers(180, 255, size=tk_mod[s].shape, dtype=np.uint32)
        tg_mod[s] = rng_sp.integers(180, 255, size=tg_mod[s].shape, dtype=np.uint32)

    out = {}
    for mode in ("GlobalGC_3.0", "AdaGC_PerTensor"):
        with Abi6UpgradesModel(sp, opt_kind=OPT_MUON_FP32) as m:
            m.enable_tensor_telemetry(True)
            if mode == "AdaGC_PerTensor":
                m.configure_adagc(enable=True, beta=0.95, lambda_mult=1.10, abs_floor=1e-4, warmup_steps=2)
                step_cfg = AdamWParams(3.0e-3, 0.9, 0.95, 1e-8, 0.01, 30.0)
            else:
                step_cfg = opt_cfg

            tinfos = m.tensor_infos()
            spike_ti = next(t for t in tinfos if t["name"] == "L3.wdown")
            healthy_ti = next(t for t in tinfos if t["name"] == "L0.wdown")
            loss_curve, gnorm_curve, spike_scales = [], [], []
            t0 = time.perf_counter()
            for s in range(steps):
                evs = m.train_loop(tk_mod[s : s + 1], tg_mod[s : s + 1], lrs[s : s + 1], step_cfg)
                loss_curve.append(float(evs[0]["loss"]))
                gnorm_curve.append(float(evs[0]["grad_norm"]))
                if s in spike_steps:
                    tt = m.tensor_telemetry()
                    spike_scales.append({
                        "step": s,
                        "global_gnorm": round(float(evs[0]["grad_norm"]), 4),
                        "embed_adagc_scale": round(float(tt[0]["last_adagc_scale"]), 4),
                        "L3_wdown_adagc_scale": round(float(tt[spike_ti["index"]]["last_adagc_scale"]), 4),
                        "L0_wdown_adagc_scale": round(float(tt[healthy_ti["index"]]["last_adagc_scale"]), 4),
                    })
            tr_s = time.perf_counter() - t0
            test_res = m.evaluate(test_tk, test_tg)
            post_spike_mean = float(np.mean([loss_curve[s + 2] for s in sorted(spike_steps) if s + 2 < steps]))
            out[mode] = {
                "test_ce": round(float(test_res["ce"]), 5),
                "test_ppl": round(math.exp(float(test_res["ce"])), 4),
                "final_5_train_loss": round(float(np.mean(loss_curve[-5:])), 5),
                "post_spike_plus2_loss": round(post_spike_mean, 5),
                "peak_grad_norm": round(float(max(gnorm_curve)), 4),
                "train_seconds": round(tr_s, 3),
                "spike_step_scales": spike_scales,
                "loss_curve": [round(x, 5) for x in loss_curve],
                "gnorm_curve": [round(x, 4) for x in gnorm_curve],
            }
            print(f"[Spike] {mode:18s} test_ce={out[mode]['test_ce']:.5f} post_spike={post_spike_mean:.5f} ({tr_s:.1f}s)", flush=True)
    return out


def run_10m_continuation(train_stream: np.ndarray, test_stream: np.ndarray) -> Dict[str, Any]:
    steps = 16
    sp = make_arch7d_10m_spec(batch=2, time_len=128, threads=2, skip_init=1)
    tk, tg = sample_lm_batches(train_stream, steps, 2, 128, seed=20261128)
    eval_tk, eval_tg = sample_lm_batches(test_stream, 10, 2, 128, seed=90001)
    lrs = cosine_lrs(steps, max_lr=3.0e-4, min_lr=1.0e-4, warmup=4)
    opt_cfg = AdamWParams(3.0e-4, 0.9, 0.95, 1e-8, 0.01, 3.0)

    out = {}
    for mode in ("Baseline_GlobalGC", "Upgrade1_AdaGC_Kahan_PerGroup"):
        with Abi6UpgradesModel(sp, opt_kind=OPT_Q8_MUON_BF16_GRAD) as m:
            w10, _ = decode_bcirq8_ckpt(CKPT_10M_Q8, m)
            m.set_weights(w10)
            base_eval = m.evaluate(eval_tk, eval_tg)
            ms0 = m.mem_stats()
            m.enable_tensor_telemetry(True)
            if mode == "Upgrade1_AdaGC_Kahan_PerGroup":
                m.configure_adagc(enable=True, beta=0.98, lambda_mult=1.05, abs_floor=1e-4, warmup_steps=2)
                m.configure_kahan(embed=True, norm=True)
                apply_static_group_lrs(m)
            ms1 = m.mem_stats()

            t0 = time.perf_counter()
            evs = m.train_loop(tk, tg, lrs, opt_cfg)
            train_s = time.perf_counter() - t0
            fin_eval = m.evaluate(eval_tk, eval_tg)
            tt = m.tensor_telemetry()
            grp_cos: Dict[str, List[float]] = {}
            for row in tt:
                grp_cos.setdefault(classify_tensor_group(row["name"]), []).append(float(row["grad_mom_cos"]))
            out[mode] = {
                "base_test_ce": round(float(base_eval["ce"]), 5),
                "final_test_ce": round(float(fin_eval["ce"]), 5),
                "delta_test_ce": round(float(fin_eval["ce"] - base_eval["ce"]), 5),
                "final_test_ppl": round(math.exp(float(fin_eval["ce"])), 4),
                "train_seconds": round(train_s, 3),
                "tok_per_s": round((steps * 2 * 128) / max(train_s, 1e-6), 1),
                "persistent_mib": round(ms1["persistent_bytes"] / (1024 * 1024), 3),
                "kahan_overhead_kib": round((ms1["persistent_bytes"] - ms0["persistent_bytes"]) / 1024.0, 2),
                "total_adagc_hits": int(sum(int(r["adagc_clip_hits"]) for r in tt)),
                "group_cos_final": {g: round(float(np.mean(v)), 5) for g, v in grp_cos.items()},
                "loss_curve": [round(float(e["loss"]), 5) for e in evs],
            }
            print(f"[10M] {mode:30s} CE={out[mode]['final_test_ce']:.5f} (d={out[mode]['delta_test_ce']:+.5f}) tok/s={out[mode]['tok_per_s']:.1f} ({train_s:.1f}s)", flush=True)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=("2m_a", "2m_b", "spike", "cont10m", "finalize", "all"), default="all")
    args = ap.parse_args()

    t0 = time.perf_counter()
    tr = load_wikitext_bytes("train")
    va = load_wikitext_bytes("validation")
    te = load_wikitext_bytes("test")
    val_tk, val_tg = sample_lm_batches(va, 8, 4, 128, seed=50001)
    test_tk, test_tg = sample_lm_batches(te, 12, 4, 128, seed=60001)

    state = load_partial()
    regimes_a = ("Baseline_GlobalGC", "AdaGC_Only")
    regimes_b = ("AdaGC_Kahan_StaticLR", "AdaGC_Kahan_ReactiveOPAL")
    all_regimes = regimes_a + regimes_b
    seeds = (42, 137)

    if args.only in ("2m_a", "all"):
        for reg in regimes_a:
            for sd in seeds:
                k = f"{reg}__s{sd}"
                if k not in state["runs_2m"]:
                    r = run_2m_regime(reg, sd, tr, val_tk, val_tg, test_tk, test_tg, steps=80)
                    state["runs_2m"][k] = r
                    save_partial(state)
                    print(f"[2M] {reg:26s} s={sd:3d} test_ce={r['test_ce']:.5f} ppl={r['test_ppl']:.3f} tok/s={r['tok_per_s']:.1f} ({r['train_seconds']:.1f}s)", flush=True)

    if args.only in ("2m_b", "all"):
        for reg in regimes_b:
            for sd in seeds:
                k = f"{reg}__s{sd}"
                if k not in state["runs_2m"]:
                    r = run_2m_regime(reg, sd, tr, val_tk, val_tg, test_tk, test_tg, steps=80)
                    state["runs_2m"][k] = r
                    save_partial(state)
                    print(f"[2M] {reg:26s} s={sd:3d} test_ce={r['test_ce']:.5f} ppl={r['test_ppl']:.3f} tok/s={r['tok_per_s']:.1f} ({r['train_seconds']:.1f}s)", flush=True)

    if args.only in ("spike", "all"):
        if not state["spike_stress_test"]:
            state["spike_stress_test"] = run_spike_stress_test(tr, test_tk, test_tg)
            save_partial(state)

    if args.only in ("cont10m", "all"):
        if not state["continuation_10m"]:
            state["continuation_10m"] = run_10m_continuation(tr, te)
            save_partial(state)

    if args.only in ("finalize", "all"):
        runs_list = [state["runs_2m"][f"{reg}__s{sd}"] for reg in all_regimes for sd in seeds]
        summary_2m = []
        for reg in all_regimes:
            sub = [r for r in runs_list if r["regime"] == reg]
            summary_2m.append({
                "regime": reg,
                "mean_test_ce": round(float(np.mean([r["test_ce"] for r in sub])), 5),
                "std_test_ce": round(float(np.std([r["test_ce"] for r in sub])), 5),
                "mean_test_ppl": round(float(np.mean([r["test_ppl"] for r in sub])), 4),
                "mean_val_ce": round(float(np.mean([r["val_ce"] for r in sub])), 5),
                "mean_tok_per_s": round(float(np.mean([r["tok_per_s"] for r in sub])), 1),
                "mean_train_s": round(float(np.mean([r["train_seconds"] for r in sub])), 3),
                "kahan_delta_kib": sub[0]["kahan_delta_kib"],
                "mean_adagc_hits": round(float(np.mean([r["total_adagc_tensor_hits"] for r in sub])), 1),
            })
        out = {
            "experiment": "ExpA_Upgrade1_AdaGC_Kahan_PerGroup",
            "elapsed_s": round(time.perf_counter() - t0, 2),
            "summary_2m": summary_2m,
            "runs_2m": runs_list,
            "spike_stress_test": state["spike_stress_test"],
            "continuation_10m": state["continuation_10m"],
        }
        write_json(RESULTS_DIR / "expA_adagc_kahan_pergroup.json", out)
        write_csv(RESULTS_DIR / "expA_summary_2m.csv", summary_2m)
        if PARTIAL_PATH.exists():
            PARTIAL_PATH.unlink()
        print("Exp A finalized cleanly!", flush=True)


if __name__ == "__main__":
    main()
