#!/usr/bin/env python3
"""Stage 2: Real Bare-Metal Training, Larger-Context Curriculum (T=256->512->1024),
BCIROPT1 v2 0-Bit-Drift Resume, Matched 100M/200M Controls, Multi-Horizon Eval
(T=256..4096), and BCIRQ8 v1 / COMP-1 + IWI5 Data-Free RMS Restoration Qualification
for BCIR-Arch7d-100M (102.455M) and BCIR-Arch7d-200M (208.741M)."""
from __future__ import annotations

import hashlib
import math
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np

from common_longctx import (
    OPT_NAMES,
    OPT_Q8_BF16_GRAD,
    OPT_Q8_MUON_BF16_GRAD,
    RESULTS_DIR,
    Abi6Model,
    LongCtxEngine,
    comp1_footprint_stats,
    default_policy,
    host_provenance,
    load_wikitext_bytes,
    make_arch7d_100m_spec,
    make_arch7d_200m_spec,
    make_fixed_eval_batches,
    make_gqa_spec,
    peak_rss_mib,
    quantize_bcirq8_per_tensor,
    quantize_comp1_model,
    sample_lm_steps,
    write_csv,
    write_json,
)


def cosine_lrs(n_steps: int, max_lr: float, min_lr: float, warmup: int) -> List[float]:
    lrs = []
    for s in range(n_steps):
        if s < warmup:
            lrs.append(max_lr * float(s + 1) / float(max(1, warmup)))
        else:
            prog = float(s - warmup) / float(max(1, n_steps - warmup - 1))
            lrs.append(min_lr + 0.5 * (max_lr - min_lr) * (1.0 + math.cos(math.pi * prog)))
    return lrs


def group_cos_summary(tels: List[Dict[str, Any]]) -> Dict[str, float]:
    buckets: Dict[str, List[float]] = {}
    for t in tels:
        nm = t["name"]
        if nm == "embed" or nm == "lm_head":
            g = "embed"
        elif "norm" in nm:
            g = "norm"
        elif "canon" in nm or "mhc" in nm:
            g = "canon_mhc"
        elif "wg1" in nm or ".bg" in nm:
            g = "g1_gate"
        elif any(k in nm for k in ("wa1", "wa2", "ba_", "we1", "we2", "be_", "ww1", "ww2", "bw_")):
            g = "gdn2_gates"
        elif "wgate" in nm or "wup" in nm or "wdown" in nm:
            g = "mlp"
        else:
            g = "attn_proj"
        buckets.setdefault(g, []).append(float(t["grad_mom_cos"]))
    return {g: round(float(np.mean(vs)), 5) for g, vs in sorted(buckets.items())}


def eval_multi_horizon(
    spec_fn,
    weights: np.ndarray,
    test_stream: np.ndarray,
    horizons: List[int],
    *,
    anchor: int = 8192,
    tail_len: int = 256,
) -> List[Dict[str, Any]]:
    rows = []
    max_h = max(horizons)
    assert anchor > max_h and anchor < len(test_stream), f"anchor={anchor} invalid for max_h={max_h}"
    assert min(horizons) >= tail_len, f"min horizon {min(horizons)} < tail_len={tail_len}"
    ref_tail_bytes = test_stream[anchor - tail_len : anchor].astype(np.uint8).tobytes()
    tail_sha256 = hashlib.sha256(ref_tail_bytes).hexdigest()

    sp0 = spec_fn(batch=1, seq=256, skip_init=1)
    with Abi6Model(sp0, default_policy(OPT_Q8_BF16_GRAD)) as m:
        m.load_weights(weights)
        # Absorbed-MLA streaming engine over identical SHA-256-verified target tail bytes
        with LongCtxEngine(m, max_seq=max_h + 16, threads=2) as lc:
            cfg = lc.make_cfg()
            for T in horizons:
                tk = test_stream[anchor - T - 1 : anchor - 1].copy()
                tg = test_stream[anchor - T : anchor].copy()
                eval_start = T - tail_len
                scored_sha = hashlib.sha256(tg[eval_start:].astype(np.uint8).tobytes()).hexdigest()
                assert scored_sha == tail_sha256, f"fixed-tail SHA mismatch at T={T}"
                res = lc.eval_stream(tk, tg, eval_start=eval_start, cfg=cfg)
                row = {
                    "horizon_T": T,
                    "eval_start": eval_start,
                    "fixed_tail_bytes": tail_len,
                    "anchor_offset": anchor,
                    "fixed_tail_sha256": tail_sha256,
                    "ce": round(res["ce"], 5),
                    "ppl": round(res["ppl"], 3),
                    "bpb": round(res["bpb"], 4),
                    "accuracy": round(res["accuracy"], 4),
                    "mean_attn_entropy": round(res["mean_attn_entropy"], 4),
                    "mean_attn_sink": round(res["mean_attn_sink"], 5),
                    "max_gdn_state_norm": round(res["max_gdn_state_norm"], 4),
                    "state_mib": round(res["state_bytes"] / (1024.0 ** 2), 3),
                    "stream_tok_per_s": round(res["tok_per_s"], 2),
                }
                rows.append(row)
                print(
                    f"  HORIZON T={T:4d} (eval_start={eval_start:4d}, tail={tail_len}B sha={tail_sha256[:10]}): "
                    f"ce={row['ce']:.4f} (PPL {row['ppl']:.2f}, acc {100*row['accuracy']:.1f}%) | "
                    f"H={row['mean_attn_entropy']:.3f} sink={row['mean_attn_sink']:.4f} "
                    f"||S||={row['max_gdn_state_norm']:.2f} | state={row['state_mib']:.2f}MiB | {row['stream_tok_per_s']:.1f} tok/s"
                )
    return rows


def qualify_deployment(spec_fn, weights: np.ndarray, test_stream: np.ndarray, label: str) -> Dict[str, Any]:
    sp = spec_fn(batch=1, seq=256, skip_init=1)
    ev_tk, ev_tg = make_fixed_eval_batches(test_stream, n_batches=4, batch=1, seq_len=256)
    with Abi6Model(sp, default_policy(OPT_Q8_BF16_GRAD)) as m:
        fp_stats = comp1_footprint_stats(m, rank=16, scale_bits=16)
        m.load_weights(weights)
        r_fp32 = m.evaluate(ev_tk, ev_tg, n_batches=4, active_time=256)

        w_q8, q8_bytes = quantize_bcirq8_per_tensor(m, weights)
        m.load_weights(w_q8)
        r_q8 = m.evaluate(ev_tk, ev_tg, n_batches=4, active_time=256)

        t_c0 = time.perf_counter()
        w_c1_raw = quantize_comp1_model(m, weights, rank=16, scale_bits=16, apply_iwi5_rms=False)
        m.load_weights(w_c1_raw)
        r_c1_raw = m.evaluate(ev_tk, ev_tg, n_batches=4, active_time=256)

        # Upgrade 7 IWI5: data-free 1-scalar Frobenius RMS restoration on the exact same COMP-1 factors
        w_c1_iwi5 = w_c1_raw.copy()
        for ti in m.tensor_infos():
            rows, cols = ti["rows"], ti["cols"]
            if ti["region"] == 2 and min(rows, cols) >= 512:
                off = ti["offset"]
                sz = rows * cols
                nw = float(np.linalg.norm(weights[off : off + sz].astype(np.float64)))
                nr = float(np.linalg.norm(w_c1_raw[off : off + sz].astype(np.float64)))
                if nr > 1e-12 and nw > 0.0:
                    gamma = float(np.float16(nw / nr))
                    w_c1_iwi5[off : off + sz] = (w_c1_raw[off : off + sz].astype(np.float64) * gamma).astype(np.float32)
        m.load_weights(w_c1_iwi5)
        r_c1_iwi5 = m.evaluate(ev_tk, ev_tg, n_batches=4, active_time=256)
        c1_wall = time.perf_counter() - t_c0

    out = {
        "model": label,
        "footprint": fp_stats,
        "bcirq8_exact_bytes": q8_bytes,
        "fp32_test_ce": round(r_fp32["ce"], 5),
        "fp32_test_ppl": round(r_fp32["ppl"], 3),
        "fp32_test_acc": round(r_fp32["accuracy"], 4),
        "bcirq8_test_ce": round(r_q8["ce"], 5),
        "bcirq8_test_ppl": round(r_q8["ppl"], 3),
        "bcirq8_delta_ce": round(r_q8["ce"] - r_fp32["ce"], 5),
        "comp1_ptq_raw_ce": round(r_c1_raw["ce"], 5),
        "comp1_ptq_raw_ppl": round(r_c1_raw["ppl"], 3),
        "comp1_ptq_raw_delta_ce": round(r_c1_raw["ce"] - r_fp32["ce"], 5),
        "comp1_ptq_iwi5_ce": round(r_c1_iwi5["ce"], 5),
        "comp1_ptq_iwi5_ppl": round(r_c1_iwi5["ppl"], 3),
        "comp1_ptq_iwi5_delta_ce": round(r_c1_iwi5["ce"] - r_fp32["ce"], 5),
        "iwi5_free_recovery_nats": round(r_c1_iwi5["ce"] - r_c1_raw["ce"], 5),
        "comp1_factorize_wall_s": round(c1_wall, 2),
    }
    print(
        f"  QUAL {label}: FP32={out['fp32_test_ce']:.4f} (PPL {out['fp32_test_ppl']:.2f}) | "
        f"BCIRQ8 dCE={out['bcirq8_delta_ce']:+.5f} ({fp_stats['bcirq8_mib']:.1f}MiB) | "
        f"COMP1 raw={out['comp1_ptq_raw_ce']:.4f} -> +IWI5={out['comp1_ptq_iwi5_ce']:.4f} "
        f"({out['iwi5_free_recovery_nats']:+.5f} free nats, {fp_stats['comp1_mib']:.1f}MiB, {fp_stats['comp1_ratio_vs_fp32']:.2f}x)"
    )
    return out


def run_progressive_curriculum(
    name: str,
    spec_fn,
    phases: List[Tuple[str, int, int, int]],  # (phase_name, batch, seq_len, n_steps)
    opt_kind: int,
    max_lr: float,
    min_lr: float,
    train_stream: np.ndarray,
    val_stream: np.ndarray,
    test_stream: np.ndarray,
    seed: int,
    save_tmp_path: Path,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], np.ndarray]:
    total_steps = sum(p[3] for p in phases)
    warmup = max(2, total_steps // 6)
    all_lrs = cosine_lrs(total_steps, max_lr, min_lr, warmup)
    step_rows: List[Dict[str, Any]] = []
    phase_summaries: List[Dict[str, Any]] = []

    val_tk, val_tg = make_fixed_eval_batches(val_stream, n_batches=4, batch=1, seq_len=256)
    test_tk, test_tg = make_fixed_eval_batches(test_stream, n_batches=4, batch=1, seq_len=256)

    weights = None
    opt_bytes = None
    opt_resume_exact_checks: List[bool] = []
    gstep = 0
    cum_tokens = 0
    t_all = time.perf_counter()

    for pi, (pname, B, T, n_steps) in enumerate(phases):
        sp = spec_fn(batch=B, seq=T, skip_init=(0 if weights is None else 1))
        sp.seed = seed
        pol = default_policy(opt_kind)
        with Abi6Model(sp, pol) as m:
            m.configure_adagc(enable=True, beta=0.98, lambda_mult=1.05, warmup_steps=1)
            m.configure_kahan(embed=True, norm=True)
            m.enable_tensor_telemetry(True)
            if weights is not None:
                m.load_weights(weights)
                assert opt_bytes is not None
                m.load_opt_state(opt_bytes)
                # Verify 0-bit-drift BCIROPT1 v2 round-trip across arena resize
                opt_resume_exact_checks.append(m.save_opt_state() == opt_bytes)
            ms = m.mem_stats()
            lrs_p = all_lrs[gstep : gstep + n_steps]
            tk, tg = sample_lm_steps(train_stream, gstep, n_steps, B, T, base_seed=seed * 1000 + pi * 97)
            t_p0 = time.perf_counter()
            evs = m.train_steps(tk, tg, lrs=lrs_p, lr_base=max_lr, beta1=0.95, beta2=0.95, wd=0.01, grad_clip=3.0)
            p_wall = time.perf_counter() - t_p0
            tel = m.telemetry()
            ttel = m.tensor_telemetry()
            adagc_hits = sum(int(x["adagc_clip_hits"]) for x in ttel)
            cos_grp = group_cos_summary(ttel)

            for k, ev in enumerate(evs):
                cum_tokens += int(ev["supervised_tokens"])
                step_rows.append({
                    "model": name,
                    "phase": pname,
                    "optimizer": OPT_NAMES[opt_kind],
                    "global_step": gstep + k + 1,
                    "batch": B,
                    "seq_len": T,
                    "tokens_step": int(ev["supervised_tokens"]),
                    "cum_tokens": cum_tokens,
                    "lr": round(lrs_p[k], 7),
                    "loss": round(ev["loss"], 5),
                    "grad_norm": round(ev["grad_norm"], 4),
                    "step_ms": round(ev["step_ms"], 1),
                    "tok_per_s": round(ev["supervised_tokens"] / max(1e-6, ev["step_ms"] / 1000.0), 2),
                    "clipped": int(ev["clipped"]),
                })

            weights = m.weights_copy()
            opt_bytes = m.save_opt_state()
            gstep += n_steps
            p_toks = n_steps * B * T
            p_tok_s = p_toks / p_wall
            p_gflops = (6.0 * m.n_params * p_toks / p_wall) / 1e9

        # Evaluate on fixed untouched T=256 val & test batches
        sp_ev = spec_fn(batch=1, seq=256, skip_init=1)
        with Abi6Model(sp_ev, default_policy(OPT_Q8_BF16_GRAD)) as mev:
            mev.load_weights(weights)
            vr = mev.evaluate(val_tk, val_tg, n_batches=4, active_time=256)
            tr = mev.evaluate(test_tk, test_tg, n_batches=4, active_time=256)

        ps = {
            "phase": pname,
            "batch": B,
            "seq_len": T,
            "steps": n_steps,
            "phase_tokens": p_toks,
            "cum_tokens": cum_tokens,
            "wall_s": round(p_wall, 2),
            "train_tok_per_s": round(p_tok_s, 2),
            "eff_train_gflops": round(p_gflops, 2),
            "arena_mib": round(ms["total_bytes"] / (1024.0 ** 2), 2),
            "persistent_mib": round(ms["persistent_bytes"] / (1024.0 ** 2), 2),
            "opt_state_v2_mib": round(len(opt_bytes) / (1024.0 ** 2), 2),
            "end_train_loss": round(evs[-1]["loss"], 5),
            "val_ce": round(vr["ce"], 5),
            "val_ppl": round(vr["ppl"], 3),
            "val_bpb": round(vr["bpb"], 4),
            "val_acc": round(vr["accuracy"], 4),
            "test_ce": round(tr["ce"], 5),
            "test_ppl": round(tr["ppl"], 3),
            "test_acc": round(tr["accuracy"], 4),
            "max_abs_act": round(tel["max_abs_act"], 4),
            "first_tok_attn_mean": round(tel["first_tok_attn_mean"], 5),
            "adagc_hits": adagc_hits,
            "nonfinite_events": int(tel["nonfinite_events"]),
            "group_cos_g_m": cos_grp,
        }
        phase_summaries.append(ps)
        print(
            f"  {name} {pname} (B={B} T={T} st={n_steps} cum={cum_tokens}): "
            f"val_ce={ps['val_ce']:.4f} (PPL {ps['val_ppl']:.2f}, acc {100*ps['val_acc']:.1f}%) | "
            f"test_ce={ps['test_ce']:.4f} (PPL {ps['test_ppl']:.2f}) | "
            f"{ps['train_tok_per_s']:.1f} tok/s ({ps['eff_train_gflops']:.1f} GF/s), "
            f"arena={ps['arena_mib']:.1f}MiB, nf={ps['nonfinite_events']}"
        )

    assert weights is not None
    np.save(save_tmp_path, weights)
    summary = {
        "model": name,
        "n_params": int(weights.size),
        "optimizer": OPT_NAMES[opt_kind],
        "total_steps": total_steps,
        "total_tokens": cum_tokens,
        "total_train_wall_s": round(time.perf_counter() - t_all, 2),
        "opt_v2_zero_bit_drift_resumes": all(opt_resume_exact_checks) and len(opt_resume_exact_checks) == len(phases) - 1,
        "phases": phase_summaries,
        "final_val_ce": phase_summaries[-1]["val_ce"],
        "final_val_ppl": phase_summaries[-1]["val_ppl"],
        "final_test_ce": phase_summaries[-1]["test_ce"],
        "final_test_ppl": phase_summaries[-1]["test_ppl"],
        "final_test_acc": phase_summaries[-1]["test_acc"],
    }
    return summary, step_rows, weights


def run_matched_control(
    label: str,
    spec_fn,
    opt_kind: int,
    B: int,
    T: int,
    n_steps: int,
    max_lr: float,
    train_stream: np.ndarray,
    test_stream: np.ndarray,
    seed: int = 42,
) -> Dict[str, Any]:
    sp = spec_fn(batch=B, seq=T, skip_init=0)
    sp.seed = seed
    tk, tg = sample_lm_steps(train_stream, 0, n_steps, B, T, base_seed=seed * 500)
    lrs = cosine_lrs(n_steps, max_lr, max_lr * 0.1, max(1, n_steps // 4))
    with Abi6Model(sp, default_policy(opt_kind)) as m:
        m.configure_adagc(enable=True, beta=0.98, lambda_mult=1.05, warmup_steps=1)
        m.configure_kahan(embed=True, norm=True)
        ms = m.mem_stats()
        t0 = time.perf_counter()
        evs = m.train_steps(tk, tg, lrs=lrs, lr_base=max_lr, beta1=0.95, beta2=0.95, wd=0.01, grad_clip=3.0)
        wall = time.perf_counter() - t0
        tel = m.telemetry()
        w = m.weights_copy()
        n_params = m.n_params
    ev_tk, ev_tg = make_fixed_eval_batches(test_stream, n_batches=4, batch=1, seq_len=256)
    with Abi6Model(spec_fn(batch=1, seq=256, skip_init=1), default_policy(OPT_Q8_BF16_GRAD)) as mev:
        mev.load_weights(w)
        tr = mev.evaluate(ev_tk, ev_tg, n_batches=4, active_time=256)
    toks = n_steps * B * T
    res = {
        "label": label,
        "n_params": n_params,
        "optimizer": OPT_NAMES[opt_kind],
        "batch": B,
        "seq_len": T,
        "steps": n_steps,
        "tokens": toks,
        "wall_s": round(wall, 2),
        "train_tok_per_s": round(toks / wall, 2),
        "eff_train_gflops": round((6.0 * n_params * toks / wall) / 1e9, 2),
        "persistent_mib": round(ms["persistent_bytes"] / (1024.0 ** 2), 2),
        "arena_mib": round(ms["total_bytes"] / (1024.0 ** 2), 2),
        "end_loss": round(evs[-1]["loss"], 5),
        "test_ce": round(tr["ce"], 5),
        "test_ppl": round(tr["ppl"], 3),
        "test_acc": round(tr["accuracy"], 4),
        "max_abs_act": round(tel["max_abs_act"], 4),
        "nonfinite": int(tel["nonfinite_events"]),
    }
    print(
        f"  CTRL {label:34s} ({toks} tok): test_ce={res['test_ce']:.4f} (PPL {res['test_ppl']:.2f}) "
        f"| {res['train_tok_per_s']:.1f} tok/s ({wall:.1f}s) | pers={res['persistent_mib']:.1f}MiB"
    )
    return res


def main() -> None:
    import argparse
    import json

    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--part",
        choices=("train100", "eval100", "train200", "eval200_h", "eval200_q", "controls100", "controls200a", "controls200b", "all"),
        default="all",
    )
    args = ap.parse_args()

    t0 = time.perf_counter()
    train_s = load_wikitext_bytes("train")
    val_s = load_wikitext_bytes("validation")
    test_s = load_wikitext_bytes("test")

    json_path = RESULTS_DIR / "stage2_train_100m_200m.json"
    doc: Dict[str, Any] = json.loads(json_path.read_text(encoding="utf-8")) if json_path.exists() else {}
    steps_map: Dict[str, List[Dict[str, Any]]] = doc.get("_steps_by_model", {})
    ctrl_map: Dict[str, Dict[str, Any]] = {c["label"]: c for c in doc.get("matched_controls", [])}

    if args.part in ("train100", "all"):
        print("=== 2A. BCIR-Arch7d-100M (102.455M) PROGRESSIVE CONTEXT CURRICULUM (T=256->512->1024) ===")
        s100, r100, _w100 = run_progressive_curriculum(
            "BCIR_Arch7d_100M",
            make_arch7d_100m_spec,
            [("P1_T256", 2, 256, 12), ("P2_T512", 2, 512, 8), ("P3_T1024", 1, 1024, 6)],
            OPT_Q8_BF16_GRAD,
            max_lr=1.5e-3,
            min_lr=2.0e-4,
            train_stream=train_s,
            val_stream=val_s,
            test_stream=test_s,
            seed=42,
            save_tmp_path=Path("/tmp/arch7d_100m_trained.npy"),
        )
        del _w100
        steps_map["BCIR_Arch7d_100M"] = r100
        doc.setdefault("arch7d_100m", {})["training"] = s100

    if args.part in ("eval100", "all"):
        print("\n=== 2A-EVAL. BCIR-Arch7d-100M MULTI-HORIZON (T=256..4096) & DEPLOYMENT QUAL ===")
        w100 = np.load("/tmp/arch7d_100m_trained.npy")
        h100 = eval_multi_horizon(make_arch7d_100m_spec, w100, test_s, [256, 512, 1024, 2048, 4096])
        q100 = qualify_deployment(make_arch7d_100m_spec, w100, test_s, "BCIR_Arch7d_100M")
        del w100
        doc.setdefault("arch7d_100m", {})["multi_horizon_eval"] = h100
        doc.setdefault("arch7d_100m", {})["deployment_qual"] = q100

    if args.part in ("train200", "all"):
        print("\n=== 2B. BCIR-Arch7d-200M (208.741M) PROGRESSIVE CONTEXT CURRICULUM (T=256->512->1024) ===")
        s200, r200, _w200 = run_progressive_curriculum(
            "BCIR_Arch7d_200M",
            make_arch7d_200m_spec,
            [("P1_T256", 2, 256, 8), ("P2_T512", 1, 512, 6), ("P3_T1024", 1, 1024, 4)],
            OPT_Q8_BF16_GRAD,
            max_lr=1.2e-3,
            min_lr=2.0e-4,
            train_stream=train_s,
            val_stream=val_s,
            test_stream=test_s,
            seed=42,
            save_tmp_path=Path("/tmp/arch7d_200m_trained.npy"),
        )
        del _w200
        steps_map["BCIR_Arch7d_200M"] = r200
        doc.setdefault("arch7d_200m", {})["training"] = s200

    if args.part in ("eval200_h", "all"):
        print("\n=== 2B-EVAL-H. BCIR-Arch7d-200M MULTI-HORIZON (T=256..2048) ===")
        w200 = np.load("/tmp/arch7d_200m_trained.npy")
        h200_a = eval_multi_horizon(make_arch7d_200m_spec, w200, test_s, [256, 512, 1024, 2048])
        del w200
        doc.setdefault("arch7d_200m", {})["multi_horizon_eval"] = h200_a

    if args.part in ("eval200_q", "all"):
        print("\n=== 2B-EVAL-Q. BCIR-Arch7d-200M HORIZON T=4096 & DEPLOYMENT QUAL ===")
        w200 = np.load("/tmp/arch7d_200m_trained.npy")
        h200_b = eval_multi_horizon(make_arch7d_200m_spec, w200, test_s, [4096])
        q200 = qualify_deployment(make_arch7d_200m_spec, w200, test_s, "BCIR_Arch7d_200M")
        del w200
        hmap = {int(r["horizon_T"]): r for r in doc.setdefault("arch7d_200m", {}).get("multi_horizon_eval", [])}
        for r in h200_b:
            hmap[int(r["horizon_T"])] = r
        doc["arch7d_200m"]["multi_horizon_eval"] = [hmap[k] for k in sorted(hmap.keys())]
        doc["arch7d_200m"]["deployment_qual"] = q200

    gqa100_fn = lambda batch=1, seq=256, skip_init=0: make_gqa_spec(1024, 12, 16, 4, 1920, batch=batch, seq=seq, skip_init=skip_init)
    gqa200_fn = lambda batch=1, seq=256, skip_init=0: make_gqa_spec(1280, 16, 20, 4, 2432, batch=batch, seq=seq, skip_init=skip_init)

    if args.part in ("controls100", "all"):
        print("\n=== 2C. MATCHED-TOKEN 100M CONTROLS (Arch7d+Q8-Muon vs Arch7d+Q8-AdamW vs GQA_Full) ===")
        for c in (
            run_matched_control("Arch7d_100M_Q8_BF16Grad_T512", make_arch7d_100m_spec, OPT_Q8_BF16_GRAD, 2, 512, 6, 1.5e-3, train_s, test_s),
            run_matched_control("Arch7d_100M_Q8_Muon_T512", make_arch7d_100m_spec, OPT_Q8_MUON_BF16_GRAD, 2, 512, 6, 2.0e-3, train_s, test_s),
            run_matched_control("GQA_Full_100M_Q8_BF16Grad_T512", gqa100_fn, OPT_Q8_BF16_GRAD, 2, 512, 6, 1.5e-3, train_s, test_s),
        ):
            ctrl_map[c["label"]] = c

    if args.part in ("controls200a", "all"):
        print("\n=== 2D-A. MATCHED-TOKEN 200M CONTROLS (Arch7d+Q8-AdamW vs GQA_Full) ===")
        for c in (
            run_matched_control("Arch7d_200M_Q8_BF16Grad_T512", make_arch7d_200m_spec, OPT_Q8_BF16_GRAD, 2, 512, 3, 1.2e-3, train_s, test_s),
            run_matched_control("GQA_Full_200M_Q8_BF16Grad_T512", gqa200_fn, OPT_Q8_BF16_GRAD, 2, 512, 3, 1.2e-3, train_s, test_s),
        ):
            ctrl_map[c["label"]] = c

    if args.part in ("controls200b", "all"):
        print("\n=== 2D-B. MATCHED-TOKEN 200M CONTROL (Arch7d+Q8-Muon) ===")
        c = run_matched_control("Arch7d_200M_Q8_Muon_T512", make_arch7d_200m_spec, OPT_Q8_MUON_BF16_GRAD, 2, 512, 3, 1.8e-3, train_s, test_s)
        ctrl_map[c["label"]] = c

    all_steps = [r for k in ("BCIR_Arch7d_100M", "BCIR_Arch7d_200M") for r in steps_map.get(k, [])]
    controls = list(ctrl_map.values())
    if all_steps:
        write_csv(RESULTS_DIR / "stage2_train_100m_200m_steps.csv", all_steps, list(all_steps[0].keys()))
    if controls:
        write_csv(RESULTS_DIR / "stage2_controls_100m_200m.csv", controls, list(controls[0].keys()))

    doc["stage"] = "stage2_train_100m_200m"
    doc["provenance"] = host_provenance()
    doc["_steps_by_model"] = steps_map
    doc["matched_controls"] = controls
    doc["peak_rss_mib"] = max(float(doc.get("peak_rss_mib", 0.0)), peak_rss_mib())
    doc["last_part_wall_s"] = round(time.perf_counter() - t0, 2)
    write_json(json_path, doc)
    print(f"Stage 2 (part={args.part}) COMPLETE in {time.perf_counter() - t0:.1f}s (peak_rss={peak_rss_mib():.1f} MiB)")


if __name__ == "__main__":
    main()
