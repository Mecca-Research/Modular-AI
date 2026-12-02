#!/usr/bin/env python3
"""Stage 3: Full 17-Format 400M Post-Training Precision Sweep (vs True FP64 Oracle),
Per-Role Sensitivity Ablation (Embed vs GDN-2 vs MLA vs MLP at 405.055M),
and COMP-1 + Data-Free IWI5 Depth-Scaling Verification (20L 400M)."""
from __future__ import annotations

import argparse
import json
import math
import time
from pathlib import Path
from typing import Any, Dict, List

import numpy as np

from common_fp400m import (
    FMT_BCIRQ8,
    FMT_BF16_RNE,
    FMT_BF16_SR,
    FMT_BPW,
    FMT_FP16_RNE,
    FMT_FP16_SR,
    FMT_FP32,
    FMT_FP64,
    FMT_FP8_E4M3_RNE,
    FMT_FP8_E4M3_SR,
    FMT_FP8_E5M2_RNE,
    FMT_MXFP4_E2M1_RNE,
    FMT_MXFP4_E2M1_SR,
    FMT_MXFP6_E2M3,
    FMT_MXFP6_E3M2,
    FMT_MXFP8_E4M3,
    FMT_MXFP8_E5M2,
    FMT_MXINT8,
    FMT_NAMES,
    RESULTS_DIR,
    FpModel,
    host_provenance,
    load_wikitext_bytes,
    logit_divergence,
    make_arch7d_400m_spec,
    make_policy,
    peak_rss_mib,
    sha256_bytes,
    write_csv,
    write_json,
)

CKPT_400M_PATH = Path("/tmp/arch7d_400m_trained.npy")
S3_CACHE_JSON = RESULTS_DIR / ".stage3_partial_cache.json"
S3_F64_NPY = Path("/tmp/stage3_logits_f64.npy")

# Co-gated P4 contract thresholds: prevents logit-damping artifacts (lower CE + broken KL/top-1)
# from passing as faithful quantized deployments.
P4_MAX_ABS_DCE = 0.04
P4_MAX_KL_F64 = 0.01
P4_MIN_TOP1_AGREE = 0.90


def p4_gate_flags(dce: float, kl_vs_f64: float, top1_agree: float, n_nonfinite: int) -> Dict[str, bool]:
    ce_only = bool(dce <= P4_MAX_ABS_DCE and n_nonfinite == 0)
    cogated = bool(
        abs(dce) <= P4_MAX_ABS_DCE
        and kl_vs_f64 <= P4_MAX_KL_F64
        and top1_agree >= P4_MIN_TOP1_AGREE
        and n_nonfinite == 0
    )
    return {
        "p4_ce_only_pass": ce_only,
        "p4_cogated_pass": cogated,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--part", choices=["all", "p1", "p2"], default="all")
    args = parser.parse_args()

    t0 = time.perf_counter()
    if not CKPT_400M_PATH.exists():
        raise FileNotFoundError(f"Missing live-trained 400M checkpoint {CKPT_400M_PATH}; run Stage 2 first.")

    test_s = load_wikitext_bytes("test")
    T_eval = 128
    T_f64 = 48
    eval_tok = test_s[4096 : 4096 + T_eval].copy()
    eval_tgt = test_s[4097 : 4097 + T_eval].copy()
    eval_sha = sha256_bytes(eval_tgt.astype(np.uint8).tobytes())

    sp400 = make_arch7d_400m_spec(threads=2, seed=42, mla_dr=0)
    w_fp32 = np.load(CKPT_400M_PATH)

    print(f"=== STAGE 3 ({args.part}): FULL 400M (405.055M, 20L) 17-FORMAT PRECISION ATLAS vs FP64 ORACLE (tail sha={eval_sha[:12]}) ===")
    sweep_rows: List[Dict[str, Any]] = []
    role_rows: List[Dict[str, Any]] = []

    all_fmts = [
        FMT_FP32,
        FMT_BF16_RNE,
        FMT_BF16_SR,
        FMT_FP16_RNE,
        FMT_FP16_SR,
        FMT_FP8_E4M3_RNE,
        FMT_FP8_E4M3_SR,
        FMT_FP8_E5M2_RNE,
        FMT_MXFP8_E4M3,
        FMT_MXFP8_E5M2,
        FMT_MXFP6_E3M2,
        FMT_MXFP6_E2M3,
        FMT_MXFP4_E2M1_RNE,
        FMT_MXFP4_E2M1_SR,
        FMT_MXINT8,
        FMT_BCIRQ8,
    ]

    with FpModel(sp400, alloc_train_state=0) as m:
        m.copy_weights_in(w_fp32)
        n_params = m.n_params

        if args.part in ("all", "p1"):
            ev_f64, logits_f64, lrms_f64 = m.eval_seq(
                eval_tok[:T_f64], eval_tgt[:T_f64], make_policy(FMT_FP64),
                use_f64_ref=True, return_logits=True, return_layer_rms=True
            )
            assert logits_f64 is not None and lrms_f64 is not None
            print(
                f"  TRUE FP64 ORACLE (T={T_f64}): CE={ev_f64['ce']:.6f} PPL={ev_f64['ppl']:.4f} "
                f"acc={100*ev_f64['accuracy']:.2f}% ({ev_f64['wall_ms']:.0f} ms)"
            )
            ev_f32, logits_f32, _ = m.eval_seq(eval_tok, eval_tgt, make_policy(FMT_FP32), return_logits=True)
            assert logits_f32 is not None
            div_f32_f64 = logit_divergence(logits_f64, logits_f32[:T_f64])
            ce_f32_ref = ev_f32["ce"]
            print(
                f"  FP32 BASELINE    (T={T_eval}): CE={ce_f32_ref:.6f} PPL={ev_f32['ppl']:.4f} | "
                f"vs FP64 max_logit={div_f32_f64['max_abs_logit']:.2e} KL={div_f32_f64['kl_vs_ref']:.2e}"
            )
            sweep_rows.append(
                {
                    "format": "FP64_Oracle",
                    "bpw": 64.0,
                    "artifact_mib": round(n_params * 8 / (1024.0 ** 2), 1),
                    "test_ce_t128": round(ce_f32_ref, 6),
                    "test_ppl_t128": round(math.exp(ce_f32_ref), 4),
                    "delta_ce_vs_fp32": 0.0,
                    "max_abs_logit_vs_f64": 0.0,
                    "rel_l2_logit_vs_f64": 0.0,
                    "kl_vs_f64": 0.0,
                    "top1_agree_f64": 1.0,
                    **p4_gate_flags(0.0, 0.0, 1.0, 0),
                    "n_overflow_clip": 0,
                    "n_underflow_zero": 0,
                    "n_subnormal": 0,
                }
            )
            run_fmts = all_fmts if args.part == "all" else all_fmts[:10]
        else:
            cached = json.loads(S3_CACHE_JSON.read_text(encoding="utf-8"))
            ev_f64 = cached["ev_f64"]
            div_f32_f64 = cached["div_f32_f64"]
            ce_f32_ref = float(cached["ce_f32_ref"])
            sweep_rows = list(cached["sweep_rows"])
            logits_f64 = np.load(S3_F64_NPY)
            run_fmts = all_fmts[10:]

        for fmt in run_fmts:
            pol = make_policy(fmt, act_fmt=FMT_FP32)
            qst = m.quantize_weights_by_role(w_fp32, pol)
            ev, lgs, _ = m.eval_seq(eval_tok, eval_tgt, make_policy(FMT_FP32), return_logits=True)
            assert lgs is not None
            div = logit_divergence(logits_f64, lgs[:T_f64])
            dce = ev["ce"] - ce_f32_ref
            bpw = FMT_BPW[fmt]
            mib = (n_params * bpw / 8.0) / (1024.0 ** 2)
            n_nf = int(qst["n_nonfinite"]) + int(ev["n_nonfinite"])
            gates = p4_gate_flags(dce, div["kl_vs_ref"], div["top1_agree"], n_nf)
            row = {
                "format": FMT_NAMES[fmt],
                "bpw": bpw,
                "artifact_mib": round(mib, 1),
                "test_ce_t128": round(ev["ce"], 6),
                "test_ppl_t128": round(ev["ppl"], 4),
                "delta_ce_vs_fp32": round(dce, 6),
                "max_abs_logit_vs_f64": round(div["max_abs_logit"], 6),
                "rel_l2_logit_vs_f64": round(div["rel_l2_logit"], 6),
                "kl_vs_f64": round(div["kl_vs_ref"], 8),
                "top1_agree_f64": round(div["top1_agree"], 4),
                **gates,
                "n_overflow_clip": int(qst["n_overflow_clip"]),
                "n_underflow_zero": int(qst["n_underflow_zero"]),
                "n_subnormal": int(qst["n_subnormal"]),
            }
            sweep_rows.append(row)
            print(
                f"  {row['format']:16s} ({bpw:5.2f} bpw, {mib:6.1f} MiB): CE={row['test_ce_t128']:.5f} "
                f"(dCE={row['delta_ce_vs_fp32']:+.5f}, PPL={row['test_ppl_t128']:.3f}) | "
                f"KL_f64={row['kl_vs_f64']:.2e} top1={100*row['top1_agree_f64']:5.1f}% "
                f"P4_cogated={'PASS' if row['p4_cogated_pass'] else 'FAIL'} "
                f"(CE_only={'PASS' if row['p4_ce_only_pass'] else 'FAIL'})"
            )
        m.copy_weights_in(w_fp32)

        if args.part == "p1":
            np.save(S3_F64_NPY, logits_f64)
            write_json(
                S3_CACHE_JSON,
                {
                    "ev_f64": ev_f64,
                    "div_f32_f64": div_f32_f64,
                    "ce_f32_ref": ce_f32_ref,
                    "sweep_rows": sweep_rows,
                },
            )
            print(f"Stage 3 p1 CACHED ({len(sweep_rows)} rows) in {time.perf_counter() - t0:.1f}s")
            return

        # 3. Role-Heterogeneous BCIR-FP Policies (100% of every role's weights quantized in its assigned format!)
        hetero_cfgs = [
            ("BCIR_FP_Hetero_Q8_MX6", FMT_BCIRQ8, FMT_BCIRQ8, FMT_BCIRQ8, FMT_MXFP6_E3M2),
            ("BCIR_FP_Hetero_Q8_MX4", FMT_BCIRQ8, FMT_BCIRQ8, FMT_BCIRQ8, FMT_MXFP4_E2M1_RNE),
            ("BCIR_FP_Hetero_BF16_MX4", FMT_BF16_RNE, FMT_BF16_RNE, FMT_BF16_RNE, FMT_MXFP4_E2M1_RNE),
        ]
        for hname, ef, gf, mf, pf in hetero_cfgs:
            pol = make_policy(FMT_FP32, embed_fmt=ef, gdn_fmt=gf, mla_fmt=mf, mlp_fmt=pf)
            qst = m.quantize_weights_by_role(w_fp32, pol)
            ev, lgs, _ = m.eval_seq(eval_tok, eval_tgt, make_policy(FMT_FP32), return_logits=True)
            assert lgs is not None
            div = logit_divergence(logits_f64, lgs[:T_f64])
            dce = ev["ce"] - ce_f32_ref
            eff_bpw = (
                m.embed_params * FMT_BPW[ef]
                + m.gdn_params * FMT_BPW[gf]
                + m.mla_params * FMT_BPW[mf]
                + m.mlp_params * FMT_BPW[pf]
            ) / n_params
            mib = (n_params * eff_bpw / 8.0) / (1024.0 ** 2)
            n_nf = int(qst["n_nonfinite"]) + int(ev["n_nonfinite"])
            gates = p4_gate_flags(dce, div["kl_vs_ref"], div["top1_agree"], n_nf)
            row = {
                "format": hname,
                "bpw": round(eff_bpw, 2),
                "artifact_mib": round(mib, 1),
                "test_ce_t128": round(ev["ce"], 6),
                "test_ppl_t128": round(ev["ppl"], 4),
                "delta_ce_vs_fp32": round(dce, 6),
                "max_abs_logit_vs_f64": round(div["max_abs_logit"], 6),
                "rel_l2_logit_vs_f64": round(div["rel_l2_logit"], 6),
                "kl_vs_f64": round(div["kl_vs_ref"], 8),
                "top1_agree_f64": round(div["top1_agree"], 4),
                **gates,
                "n_overflow_clip": int(qst["n_overflow_clip"]),
                "n_underflow_zero": int(qst["n_underflow_zero"]),
                "n_subnormal": int(qst["n_subnormal"]),
            }
            sweep_rows.append(row)
            print(
                f"  {hname:24s} ({eff_bpw:4.2f} bpw, {mib:5.1f} MiB): CE={row['test_ce_t128']:.5f} "
                f"(dCE={row['delta_ce_vs_fp32']:+.5f}, PPL={row['test_ppl_t128']:.3f}) | "
                f"KL_f64={row['kl_vs_f64']:.2e} top1={100*row['top1_agree_f64']:5.1f}% "
                f"P4_cogated={'PASS' if row['p4_cogated_pass'] else 'FAIL'} "
                f"(CE_only={'PASS' if row['p4_ce_only_pass'] else 'FAIL'})"
            )
        m.copy_weights_in(w_fp32)

        # 4. COMP-1 Raw vs COMP-1 + Data-Free IWI5 Frobenius RMS Restoration at 20L 400M!
        print("\n--- COMP-1 & Data-Free IWI5 Depth-Scaling Verification (20L 405.055M) ---")
        comp1_raw_dce = None
        for cname, use_iwi5 in [("COMP1_Raw_PTQ", False), ("COMP1_Plus_IWI5_RMS", True)]:
            cinfo = m.apply_comp1(w_fp32, apply_iwi5=use_iwi5, roles_mask=8, other_roles_fmt=FMT_BCIRQ8)
            ev, lgs, _ = m.eval_seq(eval_tok, eval_tgt, make_policy(FMT_FP32), return_logits=True)
            assert lgs is not None
            div = logit_divergence(logits_f64, lgs[:T_f64])
            dce = ev["ce"] - ce_f32_ref
            if not use_iwi5:
                comp1_raw_dce = dce
            gates = p4_gate_flags(dce, div["kl_vs_ref"], div["top1_agree"], int(ev["n_nonfinite"]))
            row = {
                "format": cname,
                "bpw": round(cinfo["eff_bpw"], 2),
                "artifact_mib": round(cinfo["comp1_mib"], 1),
                "test_ce_t128": round(ev["ce"], 6),
                "test_ppl_t128": round(ev["ppl"], 4),
                "delta_ce_vs_fp32": round(dce, 6),
                "max_abs_logit_vs_f64": round(div["max_abs_logit"], 6),
                "rel_l2_logit_vs_f64": round(div["rel_l2_logit"], 6),
                "kl_vs_f64": round(div["kl_vs_ref"], 8),
                "top1_agree_f64": round(div["top1_agree"], 4),
                **gates,
                "n_overflow_clip": 0,
                "n_underflow_zero": 0,
                "n_subnormal": 0,
            }
            sweep_rows.append(row)
            extra = ""
            if use_iwi5 and comp1_raw_dce is not None and comp1_raw_dce > 1e-6:
                rec = comp1_raw_dce - dce
                extra = f" | IWI5 FREE RECOVERY = {-rec:+.5f} nats ({100*rec/comp1_raw_dce:.1f}% of PTQ gap, mean_gamma={cinfo['mean_iwi5_gamma']:.4f})"
            print(
                f"  {cname:22s} ({cinfo['eff_bpw']:.2f} bpw, {cinfo['comp1_mib']:.1f} MiB): "
                f"CE={row['test_ce_t128']:.5f} (dCE={dce:+.5f}, PPL={row['test_ppl_t128']:.3f}) "
                f"P4_cogated={'PASS' if row['p4_cogated_pass'] else 'FAIL'}{extra}"
            )
        # Restore exact FP32 weights
        m.copy_weights_in(w_fp32)

        # 5. Per-Role Sensitivity Ablation at 400M (BCIR-FP §3: compress 100% of ONE role at a time, keeping ALL other roles FP32!)
        print("\n--- Per-Role Sensitivity Ablation at 400M (One Role Compressed at a Time, Others Kept FP32) ---")
        role_specs = [
            ("Embed_and_Head", 1, m.embed_params, dict(embed_fmt=FMT_MXFP4_E2M1_RNE)),
            ("GDN2_Recurrent_15L", 2, m.gdn_params, dict(gdn_fmt=FMT_MXFP4_E2M1_RNE)),
            ("MLA_GlobalAnchor_5L", 4, m.mla_params, dict(mla_fmt=FMT_MXFP4_E2M1_RNE)),
            ("MLP_SwiGLU_20L", 8, m.mlp_params, dict(mlp_fmt=FMT_MXFP4_E2M1_RNE)),
        ]
        for rname, rmask, rparams, kw in role_specs:
            # MXFP4 ablation (100% of selected role quantized including auxiliary tensors; non-selected roles kept FP32)
            pol = make_policy(FMT_FP32, **kw)
            m.quantize_weights_by_role(w_fp32, pol)
            ev4, lg4, _ = m.eval_seq(eval_tok, eval_tgt, make_policy(FMT_FP32), return_logits=True)
            assert lg4 is not None
            div4 = logit_divergence(logits_f64, lg4[:T_f64])
            dce4 = ev4["ce"] - ce_f32_ref
            # COMP-1 Raw ablation on this role alone (non-selected roles kept FP32!)
            m.apply_comp1(w_fp32, apply_iwi5=False, roles_mask=rmask, other_roles_fmt=FMT_FP32)
            evc, lgc, _ = m.eval_seq(eval_tok, eval_tgt, make_policy(FMT_FP32), return_logits=True)
            assert lgc is not None
            divc = logit_divergence(logits_f64, lgc[:T_f64])
            dcec = evc["ce"] - ce_f32_ref
            m.copy_weights_in(w_fp32)

            p_m = rparams / 1e6
            rrow = {
                "role": rname,
                "params_m": round(p_m, 3),
                "param_share_pct": round(100.0 * rparams / n_params, 2),
                "mxfp4_delta_ce": round(dce4, 6),
                "mxfp4_kl_f64": round(div4["kl_vs_ref"], 8),
                "mxfp4_kl_per_mparam": round(div4["kl_vs_ref"] / max(1e-6, p_m), 9),
                "comp1_delta_ce": round(dcec, 6),
                "comp1_kl_f64": round(divc["kl_vs_ref"], 8),
                "comp1_dce_per_mparam": round(dcec / max(1e-6, p_m), 6),
            }
            role_rows.append(rrow)
            print(
                f"  {rname:22s} ({p_m:6.2f}M, {rrow['param_share_pct']:5.2f}%): "
                f"MXFP4 dCE={dce4:+.5f} KL={div4['kl_vs_ref']:.2e} (KL/M={rrow['mxfp4_kl_per_mparam']:.2e}) | "
                f"COMP1 dCE={dcec:+.5f} (dCE/M={rrow['comp1_dce_per_mparam']:+.5f})"
            )

        # Normalize per-parameter sensitivity relative to MLP = 1.0x (matching BCIR-FP §3!)
        mlp_kl_per_m = next(r["mxfp4_kl_per_mparam"] for r in role_rows if r["role"] == "MLP_SwiGLU_20L")
        mlp_c1_per_m = abs(next(r["comp1_dce_per_mparam"] for r in role_rows if r["role"] == "MLP_SwiGLU_20L"))
        for r in role_rows:
            r["mxfp4_rel_sens_vs_mlp"] = round(r["mxfp4_kl_per_mparam"] / max(1e-15, mlp_kl_per_m), 2)
            r["comp1_rel_sens_vs_mlp"] = round(abs(r["comp1_dce_per_mparam"]) / max(1e-12, mlp_c1_per_m), 2)

    write_csv(RESULTS_DIR / "stage3_400m_17fmt_sweep.csv", sweep_rows, list(sweep_rows[0].keys()))
    write_csv(RESULTS_DIR / "stage3_400m_role_sensitivity.csv", role_rows, list(role_rows[0].keys()))
    write_json(
        RESULTS_DIR / "stage3_400m_ptq_and_sensitivity.json",
        {
            "stage": "stage3_400m_ptq_and_sensitivity",
            "provenance": host_provenance(),
            "eval_target_sha256": eval_sha,
            "p4_cogated_thresholds": {
                "max_abs_delta_ce": P4_MAX_ABS_DCE,
                "max_kl_vs_f64": P4_MAX_KL_F64,
                "min_top1_agree_f64": P4_MIN_TOP1_AGREE,
            },
            "fp64_oracle_t48": {
                "ce": round(ev_f64["ce"], 6),
                "ppl": round(ev_f64["ppl"], 4),
                "accuracy": round(ev_f64["accuracy"], 4),
                "wall_ms": round(ev_f64["wall_ms"], 1),
                "f32_vs_f64_t48_max_logit": div_f32_f64["max_abs_logit"],
                "f32_vs_f64_t48_kl": div_f32_f64["kl_vs_ref"],
            },
            "format_sweep_400m": sweep_rows,
            "role_sensitivity_400m": role_rows,
            "peak_rss_mib": round(peak_rss_mib(), 2),
            "wall_s": round(time.perf_counter() - t0, 2),
        },
    )
    if S3_CACHE_JSON.exists():
        S3_CACHE_JSON.unlink()
    if S3_F64_NPY.exists():
        S3_F64_NPY.unlink()
    print(f"Stage 3 COMPLETE in {time.perf_counter() - t0:.1f}s (peak_rss={peak_rss_mib():.1f} MiB)")


if __name__ == "__main__":
    main()
