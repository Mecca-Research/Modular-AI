#!/usr/bin/env python3
"""Stage 2: Live Bare-Metal 400M (BCIR-Arch7d-400M 405.055M vs GQA_Full-400M 405.985M)
Mixed-Precision Training Frontier (TRAIN-OPT-11 Layer Checkpointing) AND
Multi-Seed 10M Complete Trajectory Frontier (Equal-Token + Equal-Wall-Time,
Philox-SR, MPAT CGD Swamping Recovery, MPAT APT Per-Layer Escalation).

Supports `--part {all, 400m_a, 400m_b, 400m_c, 10m}` for resumable execution within
bounded shell timeouts; running with no flags executes all parts end-to-end."""
from __future__ import annotations

import argparse
import json
import math
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from common_fp400m import (
    FMT_BF16_RNE,
    FMT_BF16_SR,
    FMT_FP16_RNE,
    FMT_FP32,
    FMT_FP8_E4M3_RNE,
    FMT_FP8_E5M2_RNE,
    FMT_MXFP4_E2M1_RNE,
    FMT_MXFP4_E2M1_SR,
    FMT_MXFP6_E3M2,
    FMT_MXFP8_E4M3,
    MASTER_BF16_KAHAN,
    MASTER_BF16_RNE,
    MASTER_BF16_SR,
    MASTER_FP32,
    MASTER_FP32_KAHAN,
    OPT_ADAFACTOR_BF16,
    RESULTS_DIR,
    FpModel,
    host_provenance,
    load_wikitext_bytes,
    make_arch7d_10m_spec,
    make_arch7d_400m_spec,
    make_gqa_400m_spec,
    make_policy,
    peak_rss_mib,
    write_csv,
    write_json,
)

CKPT_400M_PATH = Path("/tmp/arch7d_400m_trained.npy")
PARTIAL_CACHE = RESULTS_DIR / ".stage2_partial_cache.json"


def load_cache() -> Dict[str, Any]:
    if PARTIAL_CACHE.exists():
        return json.loads(PARTIAL_CACHE.read_text(encoding="utf-8"))
    return {"rows_400m": {}, "meta_400m": {}, "rows_10m": []}


def save_cache(cache: Dict[str, Any]) -> None:
    PARTIAL_CACHE.write_text(json.dumps(cache, indent=2) + "\n", encoding="utf-8")


def make_slices(stream: np.ndarray, n_steps: int, seq_len: int, seed: int) -> List[Tuple[np.ndarray, np.ndarray]]:
    rng = np.random.default_rng(seed)
    max_off = len(stream) - seq_len - 2
    offs = rng.integers(0, max_off, size=n_steps)
    return [(stream[o : o + seq_len].copy(), stream[o + 1 : o + seq_len + 1].copy()) for o in offs]


def run_400m_live_frontier(
    train_s: np.ndarray,
    test_s: np.ndarray,
    cache: Dict[str, Any],
    selected_indices: Optional[List[int]] = None,
    include_gqa: bool = True,
) -> None:
    print("\n=== STAGE 2A: LIVE BARE-METAL 400M MIXED-PRECISION TRAINING FRONTIER (405.055M) ===")
    T = 32
    n_steps_cmp = 4
    n_steps_ref = 12
    lr = 1.5e-5
    eval_tok = test_s[4096 : 4096 + 64].copy()
    eval_tgt = test_s[4097 : 4097 + 64].copy()
    batches_ref = make_slices(train_s, n_steps_ref, T, seed=202612)

    policies_400m = [
        ("FP32_Ref", lambda st: make_policy(FMT_FP32, step_index=st)),
        ("BF16_RNE_Compute", lambda st: make_policy(FMT_BF16_RNE, act_fmt=FMT_BF16_RNE, grad_fmt=FMT_BF16_RNE, step_index=st)),
        ("BF16_PhiloxSR_Compute", lambda st: make_policy(FMT_BF16_SR, act_fmt=FMT_BF16_SR, grad_fmt=FMT_BF16_SR, step_index=st)),
        ("FP16_RNE_Compute", lambda st: make_policy(FMT_FP16_RNE, act_fmt=FMT_FP16_RNE, grad_fmt=FMT_FP16_RNE, step_index=st)),
        ("FP8_E4M3_E5M2", lambda st: make_policy(FMT_FP8_E4M3_RNE, act_fmt=FMT_FP8_E4M3_RNE, grad_fmt=FMT_FP8_E5M2_RNE, step_index=st)),
        ("MXFP8_E4M3_Block32", lambda st: make_policy(FMT_MXFP8_E4M3, act_fmt=FMT_MXFP8_E4M3, grad_fmt=FMT_FP8_E5M2_RNE, step_index=st)),
        ("MXFP4_E2M1_RNE", lambda st: make_policy(FMT_MXFP4_E2M1_RNE, act_fmt=FMT_BF16_RNE, grad_fmt=FMT_BF16_RNE, step_index=st)),
        ("MXFP4_E2M1_PhiloxSR", lambda st: make_policy(FMT_MXFP4_E2M1_SR, act_fmt=FMT_BF16_RNE, grad_fmt=FMT_BF16_RNE, step_index=st)),
        (
            "RoleHetero_BCIR_FP",
            lambda st: make_policy(
                FMT_FP32,
                embed_fmt=FMT_FP32,
                mla_fmt=FMT_FP32,
                gdn_fmt=FMT_BF16_RNE,
                mlp_fmt=FMT_MXFP8_E4M3,
                act_fmt=FMT_BF16_RNE,
                grad_fmt=FMT_BF16_RNE,
                use_kahan_norm=1,
                aedaci_guard=1,
                aedaci_kappa_thresh=500.0,
                step_index=st,
            ),
        ),
    ]

    sp400 = make_arch7d_400m_spec(threads=2, seed=42, mla_dr=0)
    indices = list(range(len(policies_400m))) if selected_indices is None else selected_indices

    for idx in indices:
        pname, pol_fn = policies_400m[idx]
        with FpModel(sp400, alloc_train_state=1, opt_mode=OPT_ADAFACTOR_BF16) as m:
            n_st = n_steps_ref if pname == "FP32_Ref" else n_steps_cmp
            step_ms: List[float] = []
            losses: List[float] = []
            ovf = uf = sub = nf = esc = 0
            ce_at_cmp = None
            wall_at_cmp = None
            gflops_list: List[float] = []
            ref_curve: List[Dict[str, Any]] = []
            t_start = time.perf_counter()
            for st in range(n_st):
                tok, tgt = batches_ref[st]
                sr = m.train_step(tok, tgt, lr, 0.01, 1.0, pol_fn(st))
                step_ms.append(sr["wall_ms"])
                losses.append(sr["loss"])
                gflops_list.append(sr["gflops"])
                ovf += int(sr["n_overflow_clip"])
                uf += int(sr["n_underflow_zero"])
                sub += int(sr["n_subnormal"])
                nf += int(sr["n_nonfinite"])
                esc += int(sr["n_aedaci_escalations"])
                if pname == "FP32_Ref":
                    ref_curve.append(
                        {
                            "step": st + 1,
                            "tokens": (st + 1) * T,
                            "loss": round(sr["loss"], 5),
                            "grad_norm": round(sr["grad_norm"], 4),
                            "wall_ms": round(sr["wall_ms"], 1),
                        }
                    )
                if st + 1 == n_steps_cmp:
                    ev_cmp, _, _ = m.eval_seq(eval_tok, eval_tgt, make_policy(FMT_FP32))
                    ce_at_cmp = ev_cmp["ce"]
                    wall_at_cmp = (time.perf_counter() - t_start) * 1000.0
            ev_fin, _, _ = m.eval_seq(eval_tok, eval_tgt, make_policy(FMT_FP32))
            if pname == "FP32_Ref":
                np.save(CKPT_400M_PATH, m.copy_weights_out())
                cache["meta_400m"] = {
                    "fp32_ref_12step_curve": ref_curve,
                    "fp32_ref_wall_4st_ms": wall_at_cmp,
                    "fp32_ref_12step_test_ce": round(ev_fin["ce"], 5),
                    "fp32_ref_12step_test_ppl": round(ev_fin["ppl"], 3),
                }
                print(
                    f"  Saved live-trained 400M FP32 checkpoint ({m.n_params/1e6:.3f}M, {n_steps_ref} steps, "
                    f"test CE={ev_fin['ce']:.4f} PPL={ev_fin['ppl']:.2f}) -> {CKPT_400M_PATH}"
                )

            med_ms = float(np.median(step_ms[:n_steps_cmp]))
            assert ce_at_cmp is not None and wall_at_cmp is not None
            fp32_ce = cache["rows_400m"]["FP32_Ref"]["test_ce_matched"] if "FP32_Ref" in cache["rows_400m"] else ce_at_cmp
            dce = 0.0 if pname == "FP32_Ref" else (ce_at_cmp - fp32_ce)
            row = {
                "model": "BCIR_Arch7d_400M",
                "n_params_m": round(m.n_params / 1e6, 3),
                "policy": pname,
                "steps_matched": n_steps_cmp,
                "tokens_matched": n_steps_cmp * T,
                "train_loss_step1": round(losses[0], 5),
                "train_loss_end": round(losses[n_steps_cmp - 1], 5),
                "test_ce_matched": round(ce_at_cmp, 5),
                "test_ppl_matched": round(math.exp(ce_at_cmp), 3) if math.isfinite(ce_at_cmp) else float("nan"),
                "delta_ce_vs_fp32": round(dce, 5),
                "median_step_ms": round(med_ms, 1),
                "tok_per_s": round(T * 1000.0 / med_ms, 2),
                "gflops": round(float(np.median(gflops_list[:n_steps_cmp])), 2),
                "matched_wall_s": round(wall_at_cmp / 1000.0, 2),
                "persistent_ram_mib": round(m.persistent_train_bytes / (1024.0 ** 2), 1),
                "n_overflow_clip": ovf,
                "n_underflow_zero": uf,
                "n_subnormal": sub,
                "n_nonfinite": nf,
                "n_aedaci_escalations": esc,
            }
            cache["rows_400m"][pname] = row
            save_cache(cache)
            print(
                f"  400M {pname:22s}: loss {row['train_loss_step1']:.3f}->{row['train_loss_end']:.3f} | "
                f"test CE={row['test_ce_matched']:.4f} (dCE={row['delta_ce_vs_fp32']:+.4f}, PPL={row['test_ppl_matched']:.2f}) | "
                f"{row['median_step_ms']:.0f} ms/st ({row['tok_per_s']:.1f} tok/s, {row['gflops']:.1f} GF/s) | "
                f"ovf={ovf} uf={uf} sub={sub} nf={nf}"
            )

    if include_gqa:
        sp_gqa = make_gqa_400m_spec(threads=2, seed=42)
        with FpModel(sp_gqa, alloc_train_state=1, opt_mode=OPT_ADAFACTOR_BF16) as mg:
            step_ms_g: List[float] = []
            losses_g: List[float] = []
            gf_g: List[float] = []
            t_g0 = time.perf_counter()
            for st in range(n_steps_cmp):
                tok, tgt = batches_ref[st]
                sr = mg.train_step(tok, tgt, lr, 0.01, 1.0, make_policy(FMT_FP32, step_index=st))
                step_ms_g.append(sr["wall_ms"])
                losses_g.append(sr["loss"])
                gf_g.append(sr["gflops"])
            ev_g, _, _ = mg.eval_seq(eval_tok, eval_tgt, make_policy(FMT_FP32))
            wall_g = time.perf_counter() - t_g0
            med_g = float(np.median(step_ms_g))
            fp32_ce = cache["rows_400m"].get("FP32_Ref", {}).get("test_ce_matched", ev_g["ce"])
            row_g = {
                "model": "GQA_Full_400M",
                "n_params_m": round(mg.n_params / 1e6, 3),
                "policy": "FP32_Ref_Control",
                "steps_matched": n_steps_cmp,
                "tokens_matched": n_steps_cmp * T,
                "train_loss_step1": round(losses_g[0], 5),
                "train_loss_end": round(losses_g[-1], 5),
                "test_ce_matched": round(ev_g["ce"], 5),
                "test_ppl_matched": round(ev_g["ppl"], 3),
                "delta_ce_vs_fp32": round(ev_g["ce"] - fp32_ce, 5),
                "median_step_ms": round(med_g, 1),
                "tok_per_s": round(T * 1000.0 / med_g, 2),
                "gflops": round(float(np.median(gf_g)), 2),
                "matched_wall_s": round(wall_g, 2),
                "persistent_ram_mib": round(mg.persistent_train_bytes / (1024.0 ** 2), 1),
                "n_overflow_clip": 0,
                "n_underflow_zero": 0,
                "n_subnormal": 0,
                "n_nonfinite": int(ev_g["n_nonfinite"]),
                "n_aedaci_escalations": 0,
            }
            cache["rows_400m"]["GQA_Full_400M"] = row_g
            save_cache(cache)
            print(
                f"  400M {'GQA_Full_400M Control':22s}: loss {row_g['train_loss_step1']:.3f}->{row_g['train_loss_end']:.3f} | "
                f"test CE={row_g['test_ce_matched']:.4f} (dCE vs Arch7d={row_g['delta_ce_vs_fp32']:+.4f}, PPL={row_g['test_ppl_matched']:.2f}) | "
                f"{row_g['median_step_ms']:.0f} ms/st ({row_g['tok_per_s']:.1f} tok/s)"
            )


def run_10m_multiseed_trajectories(
    train_s: np.ndarray,
    test_s: np.ndarray,
    cache: Dict[str, Any],
    selected_indices: Optional[List[int]] = None,
) -> None:
    print("\n=== STAGE 2B: MULTI-SEED 10M TRAJECTORY FRONTIER (EQUAL-TOKEN + EQUAL-WALL-TIME + CGD + APT) ===")
    T = 128
    n_steps = 20
    seeds = [42, 137]
    lr_max = 4.0e-4
    lr_min = 4.0e-5
    eval_tok = test_s[16384 : 16384 + 256].copy()
    eval_tgt = test_s[16385 : 16385 + 256].copy()

    pol_defs = [
        ("FP32_Ref", lambda st: make_policy(FMT_FP32, master_mode=MASTER_FP32, step_index=st), False),
        ("FP32_Kahan_CGD", lambda st: make_policy(FMT_FP32, master_mode=MASTER_FP32_KAHAN, use_kahan_norm=1, step_index=st), False),
        ("BF16_Master_RNE_Swamp", lambda st: make_policy(FMT_BF16_RNE, act_fmt=FMT_BF16_RNE, master_mode=MASTER_BF16_RNE, step_index=st), False),
        ("BF16_Master_Kahan_CGD", lambda st: make_policy(FMT_BF16_RNE, act_fmt=FMT_BF16_RNE, master_mode=MASTER_BF16_KAHAN, step_index=st), False),
        ("BF16_Master_PhiloxSR", lambda st: make_policy(FMT_BF16_SR, act_fmt=FMT_BF16_SR, master_mode=MASTER_BF16_SR, step_index=st), False),
        ("BF16_Compute_FP32Master", lambda st: make_policy(FMT_BF16_RNE, act_fmt=FMT_BF16_RNE, grad_fmt=FMT_BF16_RNE, master_mode=MASTER_FP32, step_index=st), False),
        ("FP16_RNE_Naive", lambda st: make_policy(FMT_FP16_RNE, act_fmt=FMT_FP16_RNE, grad_fmt=FMT_FP16_RNE, master_mode=MASTER_FP32, step_index=st), False),
        ("FP16_MPAT_APT_Dynamic", lambda st: make_policy(FMT_FP16_RNE, act_fmt=FMT_FP16_RNE, grad_fmt=FMT_FP16_RNE, master_mode=MASTER_FP32, apt_enable=1, step_index=st), True),
        ("FP8_E4M3_E5M2", lambda st: make_policy(FMT_FP8_E4M3_RNE, act_fmt=FMT_FP8_E4M3_RNE, grad_fmt=FMT_FP8_E5M2_RNE, master_mode=MASTER_FP32, step_index=st), False),
        ("MXFP8_E4M3_Block32", lambda st: make_policy(FMT_MXFP8_E4M3, act_fmt=FMT_MXFP8_E4M3, grad_fmt=FMT_FP8_E5M2_RNE, master_mode=MASTER_FP32, step_index=st), False),
        ("MXFP6_E3M2_Block32", lambda st: make_policy(FMT_MXFP6_E3M2, act_fmt=FMT_BF16_RNE, grad_fmt=FMT_BF16_RNE, master_mode=MASTER_FP32, step_index=st), False),
        ("MXFP4_E2M1_RNE", lambda st: make_policy(FMT_MXFP4_E2M1_RNE, act_fmt=FMT_BF16_RNE, grad_fmt=FMT_BF16_RNE, master_mode=MASTER_FP32, step_index=st), False),
        ("MXFP4_E2M1_PhiloxSR", lambda st: make_policy(FMT_MXFP4_E2M1_SR, act_fmt=FMT_BF16_RNE, grad_fmt=FMT_BF16_RNE, master_mode=MASTER_FP32, step_index=st), False),
        (
            "RoleHetero_BCIR_FP",
            lambda st: make_policy(
                FMT_FP32,
                embed_fmt=FMT_FP32,
                mla_fmt=FMT_FP32,
                gdn_fmt=FMT_BF16_RNE,
                mlp_fmt=FMT_MXFP8_E4M3,
                act_fmt=FMT_BF16_RNE,
                grad_fmt=FMT_BF16_RNE,
                master_mode=MASTER_FP32_KAHAN,
                use_kahan_norm=1,
                aedaci_guard=1,
                step_index=st,
            ),
            False,
        ),
    ]

    if not isinstance(cache.get("rows_10m_map"), dict):
        cache["rows_10m_map"] = {}
    fp32_wall_budget_s = cache.get("fp32_10m_wall_budget_s")
    fp32_eqtok_mean = cache.get("fp32_10m_eqtok_mean")
    indices = list(range(len(pol_defs))) if selected_indices is None else selected_indices

    for idx in indices:
        pname, pol_fn, use_apt = pol_defs[idx]
        ce_eqtok_list: List[float] = []
        ce_eqtime_list: List[float] = []
        steps_eqtime_list: List[int] = []
        med_ms_list: List[float] = []
        uf_tot = ovf_tot = sub_tot = nf_tot = apt_tot = 0

        for sd in seeds:
            sp = make_arch7d_10m_spec(threads=2, seed=sd, mla_dr=0)
            batches = make_slices(train_s, n_steps, T, seed=10000 + sd)
            lfmts = np.full(int(sp.layers), FMT_FP16_RNE, dtype=np.int32) if use_apt else None
            with FpModel(sp, alloc_train_state=1, opt_mode=OPT_ADAFACTOR_BF16) as m:
                step_ms: List[float] = []
                cum_s = 0.0
                ce_eqtime = None
                st_eqtime = n_steps
                for st in range(n_steps):
                    prev_w = m.copy_weights_out() if (fp32_wall_budget_s is not None and ce_eqtime is None) else None
                    tok, tgt = batches[st]
                    lr_st = lr_min + 0.5 * (lr_max - lr_min) * (1.0 + math.cos(math.pi * st / max(1, n_steps - 1)))
                    sr = m.train_step(tok, tgt, lr_st, 0.01, 1.0, pol_fn(st), layer_fmts=lfmts)
                    step_ms.append(sr["wall_ms"])
                    next_cum_s = cum_s + sr["wall_ms"] / 1000.0
                    ovf_tot += int(sr["n_overflow_clip"])
                    uf_tot += int(sr["n_underflow_zero"])
                    sub_tot += int(sr["n_subnormal"])
                    nf_tot += int(sr["n_nonfinite"])
                    apt_tot += int(sr["n_apt_upgrades"])
                    if fp32_wall_budget_s is not None and ce_eqtime is None and next_cum_s > fp32_wall_budget_s:
                        # Evaluate the LAST checkpoint whose cumulative time is strictly <= fp32_wall_budget_s
                        cur_w = m.copy_weights_out()
                        assert prev_w is not None
                        m.copy_weights_in(prev_w)
                        ev_t, _, _ = m.eval_seq(eval_tok, eval_tgt, make_policy(FMT_FP32))
                        ce_eqtime = ev_t["ce"]
                        st_eqtime = st
                        m.copy_weights_in(cur_w)
                    cum_s = next_cum_s
                if pname == "FP32_Ref" and fp32_wall_budget_s is None:
                    fp32_wall_budget_s = cum_s
                    cache["fp32_10m_wall_budget_s"] = fp32_wall_budget_s
                ev_fin, _, _ = m.eval_seq(eval_tok, eval_tgt, make_policy(FMT_FP32))
                ce_eqtok_list.append(ev_fin["ce"])
                ce_eqtime_list.append(ev_fin["ce"] if ce_eqtime is None else ce_eqtime)
                steps_eqtime_list.append(st_eqtime)
                med_ms_list.append(float(np.median(step_ms)))

        m_eqtok = float(np.mean(ce_eqtok_list))
        s_eqtok = float(np.std(ce_eqtok_list))
        m_eqtime = float(np.mean(ce_eqtime_list))
        if pname == "FP32_Ref":
            fp32_eqtok_mean = m_eqtok
            cache["fp32_10m_eqtok_mean"] = fp32_eqtok_mean
        row = {
            "policy": pname,
            "seeds": len(seeds),
            "tokens_per_seed": n_steps * T,
            "eqtok_test_ce_mean": round(m_eqtok, 5),
            "eqtok_test_ce_std": round(s_eqtok, 5),
            "eqtok_test_ppl": round(math.exp(m_eqtok), 3) if math.isfinite(m_eqtok) else float("nan"),
            "delta_ce_eqtok": round(m_eqtok - (fp32_eqtok_mean or 0.0), 5),
            "eqtime_test_ce_mean": round(m_eqtime, 5),
            "delta_ce_eqtime": round(m_eqtime - (fp32_eqtok_mean or 0.0), 5),
            "eqtime_steps_mean": round(float(np.mean(steps_eqtime_list)), 1),
            "median_step_ms": round(float(np.mean(med_ms_list)), 1),
            "tok_per_s": round(T * 1000.0 / float(np.mean(med_ms_list)), 1),
            "n_overflow_clip": ovf_tot,
            "n_underflow_zero": uf_tot,
            "n_subnormal": sub_tot,
            "n_nonfinite": nf_tot,
            "n_apt_upgrades": apt_tot,
        }
        cache["rows_10m_map"][pname] = row
        save_cache(cache)
        print(
            f"  10M {pname:24s}: eqTok CE={row['eqtok_test_ce_mean']:.4f}±{row['eqtok_test_ce_std']:.4f} "
            f"(d={row['delta_ce_eqtok']:+.4f}) | eqTime CE={row['eqtime_test_ce_mean']:.4f} "
            f"({row['eqtime_steps_mean']:4.1f} st, {row['median_step_ms']:5.1f} ms) | "
            f"uf={uf_tot} sub={sub_tot} apt_up={apt_tot}"
        )


def finalize_outputs(cache: Dict[str, Any], wall_s: float) -> None:
    order_400 = [
        "FP32_Ref",
        "BF16_RNE_Compute",
        "BF16_PhiloxSR_Compute",
        "FP16_RNE_Compute",
        "FP8_E4M3_E5M2",
        "MXFP8_E4M3_Block32",
        "MXFP4_E2M1_RNE",
        "MXFP4_E2M1_PhiloxSR",
        "RoleHetero_BCIR_FP",
        "GQA_Full_400M",
    ]
    order_10 = [
        "FP32_Ref",
        "FP32_Kahan_CGD",
        "BF16_Master_RNE_Swamp",
        "BF16_Master_Kahan_CGD",
        "BF16_Master_PhiloxSR",
        "BF16_Compute_FP32Master",
        "FP16_RNE_Naive",
        "FP16_MPAT_APT_Dynamic",
        "FP8_E4M3_E5M2",
        "MXFP8_E4M3_Block32",
        "MXFP6_E3M2_Block32",
        "MXFP4_E2M1_RNE",
        "MXFP4_E2M1_PhiloxSR",
        "RoleHetero_BCIR_FP",
    ]
    rows_400m = [cache["rows_400m"][k] for k in order_400 if k in cache["rows_400m"]]
    fp32_ce = cache["rows_400m"]["FP32_Ref"]["test_ce_matched"]
    for r in rows_400m:
        r["delta_ce_vs_fp32"] = round(r["test_ce_matched"] - fp32_ce, 5)
    rmap10 = cache.get("rows_10m_map", {})
    rows_10m = [rmap10[k] for k in order_10 if k in rmap10]

    write_csv(RESULTS_DIR / "stage2_400m_training_frontier.csv", rows_400m, list(rows_400m[0].keys()))
    write_csv(RESULTS_DIR / "stage2_10m_multiseed_trajectories.csv", rows_10m, list(rows_10m[0].keys()))
    write_json(
        RESULTS_DIR / "stage2_training_frontier.json",
        {
            "stage": "stage2_training_frontier",
            "provenance": host_provenance(),
            "frontier_400m": rows_400m,
            "meta_400m": cache["meta_400m"],
            "multiseed_10m_trajectories": rows_10m,
            "peak_rss_mib": round(peak_rss_mib(), 2),
            "wall_s": round(wall_s, 2),
        },
    )
    if PARTIAL_CACHE.exists():
        PARTIAL_CACHE.unlink()
    print(f"Stage 2 FINALIZED ({len(rows_400m)} 400M rows + {len(rows_10m)} 10M rows, peak_rss={peak_rss_mib():.1f} MiB)")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--part",
        choices=["all", "400m_a", "400m_b", "400m_c", "400m_d1", "400m_d2", "400m_e", "10m_a", "10m_b", "10m_b1", "10m_b2"],
        default="all",
    )
    args = parser.parse_args()

    t0 = time.perf_counter()
    train_s = load_wikitext_bytes("train")
    test_s = load_wikitext_bytes("test")
    cache = load_cache()

    if args.part == "all":
        run_400m_live_frontier(train_s, test_s, cache, None, include_gqa=True)
        run_10m_multiseed_trajectories(train_s, test_s, cache, None)
        finalize_outputs(cache, time.perf_counter() - t0)
    elif args.part == "400m_a":
        run_400m_live_frontier(train_s, test_s, cache, [0, 1], include_gqa=False)
    elif args.part == "400m_b":
        run_400m_live_frontier(train_s, test_s, cache, [2, 3], include_gqa=False)
    elif args.part == "400m_c":
        run_400m_live_frontier(train_s, test_s, cache, [4, 5], include_gqa=False)
    elif args.part == "400m_d1":
        run_400m_live_frontier(train_s, test_s, cache, [6], include_gqa=False)
    elif args.part == "400m_d2":
        run_400m_live_frontier(train_s, test_s, cache, [7], include_gqa=False)
    elif args.part == "400m_e":
        run_400m_live_frontier(train_s, test_s, cache, [8], include_gqa=True)
    elif args.part == "10m_a":
        run_10m_multiseed_trajectories(train_s, test_s, cache, list(range(0, 7)))
    elif args.part == "10m_b1":
        run_10m_multiseed_trajectories(train_s, test_s, cache, list(range(7, 11)))
    elif args.part in ("10m_b", "10m_b2"):
        rng_i = list(range(7, 14)) if args.part == "10m_b" else list(range(11, 14))
        run_10m_multiseed_trajectories(train_s, test_s, cache, rng_i)
        if len(cache.get("rows_400m", {})) >= 10 and len(cache.get("rows_10m_map", {})) >= 14:
            finalize_outputs(cache, time.perf_counter() - t0)


if __name__ == "__main__":
    main()
