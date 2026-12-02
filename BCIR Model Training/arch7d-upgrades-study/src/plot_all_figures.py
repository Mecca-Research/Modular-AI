#!/usr/bin/env python3
"""Generate publication-grade PNG figures for all 7 BCIR upgrades from saved JSON results
and emit a SHA-256 verified results/MANIFEST.json."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from common_upgrades import FIG_DIR, RESULTS_DIR, STUDY_DIR, write_json

plt.rcParams.update({
    "font.size": 9.5,
    "axes.titlesize": 10.5,
    "axes.labelsize": 9.5,
    "xtick.labelsize": 8.5,
    "ytick.labelsize": 8.5,
    "legend.fontsize": 8.0,
    "figure.dpi": 160,
    "axes.grid": True,
    "grid.alpha": 0.28,
})


def load_res(name: str) -> Dict[str, Any]:
    return json.loads((RESULTS_DIR / name).read_text(encoding="utf-8"))


def fig1_upgrade1_adagc_kahan() -> None:
    d = load_res("expA_adagc_kahan_pergroup.json")
    fig, axes = plt.subplots(1, 3, figsize=(14.5, 4.4))

    # Panel A: 2M Multi-seed Test PPL & Speed
    s2 = d["summary_2m"]
    labels = ["GlobalGC\n(Base)", "AdaGC\nOnly", "AdaGC+Kahan\n+StaticLR", "AdaGC+Kahan\n+OPAL"]
    ppls = [r["mean_test_ppl"] for r in s2]
    colors = ["#4c72b0", "#55a868", "#dd8452", "#8172b3"]
    bars = axes[0].bar(range(len(labels)), ppls, color=colors, width=0.58, edgecolor="#222")
    axes[0].set_xticks(range(len(labels)))
    axes[0].set_xticklabels(labels)
    axes[0].set_ylabel("Untouched WikiText-2 Test PPL (lower better)")
    axes[0].set_title("A. Arch7d_2M (2-Seed Mean, Q8-Muon)")
    ymin = min(ppls) * 0.96
    ymax = max(ppls) * 1.04
    axes[0].set_ylim(ymin, ymax)
    for b, v in zip(bars, ppls):
        axes[0].text(b.get_x() + b.get_width() / 2, v + (ymax - ymin) * 0.015, f"{v:.2f}", ha="center", va="bottom", fontsize=8.5, fontweight="bold")

    # Panel B: Spike-Injection Stress Test Loss Trajectory
    sp = d["spike_stress_test"]
    for mode, col, lbl in (("GlobalGC_3.0", "#c44e52", "GlobalGC (clip=3.0)"), ("AdaGC_PerTensor", "#2ca02c", "AdaGC Per-Tensor")):
        lc = sp[mode]["loss_curve"]
        axes[1].plot(range(len(lc)), lc, label=f"{lbl} (test CE={sp[mode]['test_ce']:.3f})", color=col, lw=1.8)
    spike_steps = [int(r["step"]) for r in sp["AdaGC_PerTensor"]["spike_step_scales"]]
    for stp in spike_steps:
        axes[1].axvline(stp, color="#666", ls="--", lw=0.9, alpha=0.6)
    axes[1].set_xlabel(f"Training Step (OOD Spike at {', '.join(str(x) for x in spike_steps)})")
    axes[1].set_ylabel("Step Cross-Entropy Loss (nats)")
    axes[1].set_title("B. Synthetic OOD Spike Isolation Stress Test")
    axes[1].legend(loc="upper right", frameon=True)

    # Panel C: Per-group cos(g_t, m_{t-1}) on Real BCIR-Arch7d-10M
    c10 = d["continuation_10m"]["Upgrade1_AdaGC_Kahan_PerGroup"]["group_cos_final"]
    grps = sorted(c10.keys())
    vals = [c10[g] for g in grps]
    cols_c = ["#2ca02c" if v >= 0 else "#d62728" for v in vals]
    y_pos = np.arange(len(grps))
    axes[2].barh(y_pos, vals, color=cols_c, edgecolor="#222")
    axes[2].axvline(0.0, color="#222", lw=1.0)
    axes[2].set_yticks(y_pos)
    axes[2].set_yticklabels(grps)
    axes[2].set_xlabel(r"Final $\cos(g_t, m_{t-1})$ Alignment")
    axes[2].set_title("C. BCIR-Arch7d-10M Per-Group Gradient Alignment")

    fig.suptitle("Upgrade 1: Per-Tensor AdaGC EMA Clipping, FP32 Kahan Rounding & Per-Group Telemetry", fontsize=11.5, fontweight="bold", y=0.99)
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    fig.savefig(FIG_DIR / "fig1_upgrade1_adagc_kahan.png")
    plt.close(fig)


def fig2_upgrades2_3_boundary_fwp() -> None:
    d = load_res("expB_boundary_and_fwp_snapshot.json")
    fig, axes = plt.subplots(1, 3, figsize=(15.5, 4.7))

    # Panel A: Upgrade 2 Output-Boundary Control Test Scores
    b1 = d["part_b1_output_boundary"]["test_results"]
    name_map = {
        "Clean_Base": "Clean Base",
        "Boundary_FinalNorm_Only": "FinalNorm Only",
        "Boundary_CtrlBias_Only": "CtrlBias Only",
        "Boundary_FinalNorm_Plus_CtrlBias": "Gain + CtrlBias",
        "SSP_Live_GDN2_Only": "SSP-Live Only",
        "Composed_Boundary_Plus_SSP_Live": "Boundary + SSP",
    }
    short_names = [name_map.get(r["arm"], r["arm"]) for r in b1]
    scores = [r["test_score"] for r in b1]
    cols = ["#7f7f7f", "#d62728", "#ff7f0e", "#2ca02c", "#1f77b4", "#9467bd"]
    y = np.arange(len(short_names))
    bars = axes[0].barh(y, scores, color=cols[: len(y)], edgecolor="#222")
    axes[0].set_yticks(y)
    axes[0].set_yticklabels(short_names)
    axes[0].set_xlim(0, 138)
    axes[0].set_xlabel("Held-Out Test Behavioral Score (higher better)")
    axes[0].set_title("A. Upgrade 2: Output-Boundary vs SSP-Live")
    for b, r in zip(bars, b1):
        axes[0].text(b.get_width() + 1.5, b.get_y() + b.get_height() / 2, f"{r['test_score']:.1f} (KL={r['kl_vs_base']:.3f})", va="center", fontsize=7.8)

    # Panel B: Upgrade 3 FWP-Snapshot Rollout Scores & Loop Rate
    b2 = d["part_b2_fwp_snapshot"]["rollout_results"]
    m_lbls = ["Forward\nOnly", "Blind\nReset", "FWP-Snap\nRollback", "FWP-Snap\n+Revise"]
    m_sc = [r["test_score"] for r in b2]
    m_lp = [r["loop_rate_pct"] for r in b2]
    x = np.arange(len(m_lbls))
    w = 0.36
    b_sc = axes[1].bar(x - w / 2, m_sc, w, label="Score (higher better)", color="#2ca02c", edgecolor="#222")
    b_lp = axes[1].bar(x + w / 2, m_lp, w, label="Loop Rate % (lower better)", color="#d62728", edgecolor="#222")
    axes[1].set_xticks(x)
    axes[1].set_xticklabels(m_lbls)
    axes[1].set_ylim(0, 126)
    axes[1].set_ylabel("Score / Loop %")
    axes[1].set_title("B. Upgrade 3: FWP-Snapshot Stall Recovery")
    axes[1].legend(loc="upper right", frameon=True, fontsize=7.8)
    for b in b_sc:
        axes[1].text(b.get_x() + b.get_width() / 2, b.get_height() + 1.6, f"{b.get_height():.1f}", ha="center", fontsize=7.8)
    for b in b_lp:
        axes[1].text(b.get_x() + b.get_width() / 2, b.get_height() + 1.6, f"{b.get_height():.0f}%", ha="center", fontsize=7.8)

    # Panel C: Prefix Retention After Mid-Episode Stall (Continuation CE vs Oracle!)
    pr = d["part_b2_fwp_snapshot"]["prefix_retention_after_stall"]
    pkeys = ["Oracle_NoStall", "FWP_Rollback", "FWP_Rollback_Revise", "Forward_AfterStall", "Blind_Full_Reset"]
    plbls = ["Oracle\n(No Stall)", "FWP\nRollback", "FWP Rollback\n+Revise", "Forward\nAfter Stall", "Blind Full\nReset"]
    pces = [pr[k]["continuation_ce"] for k in pkeys]
    pcols = ["#1f77b4", "#2ca02c", "#17becf", "#ff7f0e", "#d62728"]
    bars_p = axes[2].bar(range(len(pkeys)), pces, color=pcols, width=0.58, edgecolor="#222")
    axes[2].set_xticks(range(len(pkeys)))
    axes[2].set_xticklabels(plbls, fontsize=8.0)
    axes[2].set_ylabel("Prefix-Conditioned Continuation CE (lower better)")
    axes[2].set_title(f"C. Prefix Retention After Stall (cos={pr['mean_fwp_retain_cos']:.3f})")
    axes[2].set_ylim(min(pces) * 0.90, max(pces) * 1.12)
    for b, v in zip(bars_p, pces):
        axes[2].text(b.get_x() + b.get_width() / 2, v + (max(pces) - min(pces)) * 0.04, f"{v:.3f}", ha="center", fontsize=8.0, fontweight="bold")

    fig.suptitle("Upgrades 2 & 3 on BCIR-Arch7d-10M: Output-Boundary Control & Revisable GDN-2 FWP-Snapshot", fontsize=11.5, fontweight="bold", y=0.99)
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    fig.savefig(FIG_DIR / "fig2_upgrades2_3_boundary_fwp.png")
    plt.close(fig)


def fig3_upgrade4_coevolution() -> None:
    d = load_res("expC_coevolution_onpolicy.json")
    arms = d["arms"]
    fig, axes = plt.subplots(1, 2, figsize=(13.2, 4.6))

    lbl_map = {
        "Base_Student": "Base\nStudent",
        "OffPolicy_FullImitation": "Off-Policy\nFull Imit.",
        "OnPolicy_FullHarness": "On-Policy\nFull Harn.",
        "OnPolicy_Localized_NoReplay": "On-Policy\nLoc. (NoRep)",
        "OnPolicy_Localized_Anchored": "On-Policy\nLoc.+Anchor",
    }
    lbls = [lbl_map.get(r["arm"], r["arm"]) for r in arms]
    no_h = [r["no_harness_score"] for r in arms]
    wi_h = [r["with_harness_score"] for r in arms]
    x = np.arange(len(lbls))
    w = 0.35
    b1 = axes[0].bar(x - w / 2, no_h, w, label="No Harness (Standalone)", color="#4c72b0", edgecolor="#222")
    b2 = axes[0].bar(x + w / 2, wi_h, w, label="With Active Tier-1 Harness", color="#2ca02c", edgecolor="#222")
    axes[0].set_xticks(x)
    axes[0].set_xticklabels(lbls, fontsize=8.0)
    axes[0].set_ylim(0, 102)
    axes[0].set_ylabel("Untouched Held-Out Test Score")
    axes[0].set_title("A. Model–Harness Fit Across Co-Evolution Laws")
    axes[0].legend(loc="upper left", frameon=True)
    for b in list(b1) + list(b2):
        axes[0].text(b.get_x() + b.get_width() / 2, b.get_height() + 1.5, f"{b.get_height():.1f}", ha="center", fontsize=7.6)

    dces = [r["delta_ce_vs_base"] for r in arms]
    cols_d = ["#7f7f7f" if i == 0 else ("#2ca02c" if v <= 0.04 else ("#ff7f0e" if v < 0.10 else "#d62728")) for i, v in enumerate(dces)]
    bars2 = axes[1].bar(x, dces, color=cols_d, width=0.52, edgecolor="#222")
    axes[1].axhline(0.0, color="#222", lw=1.0)
    axes[1].axhline(0.04, color="#2ca02c", ls="--", lw=1.2, label="BCIR P4 Drift Gate (+0.04 nats)")
    axes[1].set_xticks(x)
    axes[1].set_xticklabels(lbls, fontsize=8.0)
    axes[1].set_ylabel("Untouched WikiText-2 Test ΔCE vs Base (lower better)")
    axes[1].set_title(f"B. General-Language Drift (Mask Sparsity={d['dataset_stats']['localized_mask_sparsity_pct']}%)")
    axes[1].legend(loc="upper right", frameon=True, fontsize=7.8)
    span = max(abs(min(dces)), abs(max(dces)), 0.03)
    axes[1].set_ylim(-0.02, max(dces) + 0.25 * span)
    for b, v in zip(bars2, dces):
        axes[1].text(b.get_x() + b.get_width() / 2, v + 0.03 * span, f"{v:+.4f}", ha="center", va="bottom", fontsize=7.8, fontweight="bold")

    fig.suptitle("Upgrade 4: On-Policy Localized Correction vs Off-Policy Imitation (Weight + Harness Co-Evolution)", fontsize=11.0, fontweight="bold", y=0.99)
    fig.tight_layout(rect=[0, 0, 1, 0.93])
    fig.savefig(FIG_DIR / "fig3_upgrade4_coevolution.png")
    plt.close(fig)


def fig4_upgrade5_modular_cig_turbo() -> None:
    d = load_res("expD_modular_cig_turbo_sim.json")
    summ = d["summary"]
    order = d["domain_order"]
    fig, axes = plt.subplots(1, 2, figsize=(13.2, 4.7))

    # Panel A: Final Score across all 4 sequential domains (zoomed 84..101 to highlight D1 forgetting clearly!)
    x = np.arange(len(order))
    w = 0.19
    cols = ["#c44e52", "#dd8452", "#4c72b0", "#2ca02c"]
    for idx, s in enumerate(summ):
        vals = [s["d1_prose_final"], s["d2_struct_final"], s["d3_short_final"], s["d4_comp1_final"]]
        axes[0].bar(x + (idx - 1.5) * w, vals, w, label=s["method"], color=cols[idx], edgecolor="#222")
    axes[0].set_xticks(x)
    axes[0].set_xticklabels(["D1\nProse", "D2\nStructured", "D3\nShortPrefix", "D4\nCOMP-1 1b"])
    axes[0].set_ylim(84, 102.5)
    axes[0].set_ylabel("Final Held-Out Score After All 4 Shifts")
    axes[0].set_title("A. Per-Domain Final Retention After 4-Stage Evolution")
    axes[0].legend(loc="lower right", frameon=True, fontsize=7.4)

    # Panel B: Final Mean Score vs Max Backward Forgetting
    mx = np.arange(len(summ))
    fmean = [s["final_mean_all4"] for s in summ]
    bforg = [s["max_backward_forgetting"] for s in summ]
    b1 = axes[1].bar(mx - 0.18, fmean, 0.34, label="Final Mean All-4 Score", color="#2ca02c", edgecolor="#222")
    b2 = axes[1].bar(mx + 0.18, bforg, 0.34, label="Max Backward Forgetting", color="#d62728", edgecolor="#222")
    axes[1].set_xticks(mx)
    axes[1].set_xticklabels(["Monolithic\nTransfer", "Flat\nSIM v1", "Factorized\nHarmony+CIG", "Factorized+CIG\n+TurboRouter"], fontsize=8.2)
    axes[1].set_ylim(0, 126)
    axes[1].set_ylabel("Score / Forgetting Points")
    axes[1].set_title("B. Continual Retention vs Catastrophic Forgetting")
    axes[1].legend(loc="upper right", frameon=True, fontsize=7.8)
    for b in list(b1) + list(b2):
        axes[1].text(b.get_x() + b.get_width() / 2, b.get_height() + 1.6, f"{b.get_height():.1f}", ha="center", fontsize=8.0)

    fig.suptitle("Upgrade 5: Factorized Universal-Core + Turbo Instance-Routed Overlays & CIG Graph (bcir.sim.cig.v2)", fontsize=11.0, fontweight="bold", y=0.99)
    fig.tight_layout(rect=[0, 0, 1, 0.93])
    fig.savefig(FIG_DIR / "fig4_upgrade5_modular_cig_turbo.png")
    plt.close(fig)


def fig5_upgrade6_es_mezo_critic() -> None:
    d = load_res("expE_es_mezo_critic_scaling.json")
    e1 = d["part_e1_es_mezo_vs_search"]["results"]
    e2 = d["part_e2_idea_level_critic"]
    fig, axes = plt.subplots(1, 2, figsize=(13.8, 4.7))

    # Panel A: Forward-only ES/MeZO vs Matched-Budget Test-Time Search + COMP-1 ES
    names = [
        r["arm"].replace("RandomSearch_LowDim520", "Rand520").replace("MeZO_Antithetic_LowDim520", "MeZO520")
        .replace("ES_Antithetic_LowDim520", "ES520").replace("TestTimeSearch_BestOf", "BestOf-")
        .replace("Clean_Base_Q8", "Base Q8").replace("COMP1_1bit_Base", "COMP1 Base").replace("COMP1_1bit_ES_12Scales", "COMP1+ES12")
        for r in e1
    ]
    scores = [r["test_score"] for r in e1]
    cols = ["#7f7f7f", "#8c564b", "#ff7f0e", "#2ca02c", "#1f77b4", "#17becf", "#d62728", "#9467bd"]
    y = np.arange(len(names))
    bars = axes[0].barh(y, scores, color=cols[: len(y)], edgecolor="#222")
    axes[0].set_yticks(y)
    axes[0].set_yticklabels(names)
    axes[0].set_xlim(0, 148)
    axes[0].set_xlabel("Untouched Held-Out Test Score")
    axes[0].set_title("A. Forward-Only ES/MeZO vs Matched-Budget Best-of-K Search")
    for b, r in zip(bars, e1):
        axes[0].text(b.get_width() + 1.5, b.get_y() + b.get_height() / 2, f"{r['test_score']:.1f} ({r['test_ms_per_prompt']:.0f}ms/p)", va="center", fontsize=7.8)

    # Panel B: Idea-Level Critic Pre-Screening Speedup on Held-Out D4 COMP-1
    cr = e2["prescreening_curve"]
    ks = [f"Top-{r['top_k_verified']}\n({r['verification_speedup_x']}x)" for r in cr]
    bf = [r["best_d4_score_found"] for r in cr]
    sv = [r["c11_evals_saved_pct"] for r in cr]
    x = np.arange(len(ks))
    b1 = axes[1].bar(x - 0.18, bf, 0.34, label="Best Held-Out D4 Score", color="#2ca02c", edgecolor="#222")
    b2 = axes[1].bar(x + 0.18, sv, 0.34, label="C11 Rollouts Saved %", color="#4c72b0", edgecolor="#222")
    axes[1].set_xticks(x)
    axes[1].set_xticklabels(ks)
    axes[1].set_ylim(0, 126)
    axes[1].set_ylabel("Score / Compute Saved %")
    axes[1].set_title(f"B. Idea-Level Critic Pre-Screening (D4 Spearman ρ={e2['heldout_d4_spearman']:.3f})")
    axes[1].legend(loc="upper right", frameon=True, fontsize=7.8)
    for b in list(b1) + list(b2):
        axes[1].text(b.get_x() + b.get_width() / 2, b.get_height() + 1.6, f"{b.get_height():.1f}", ha="center", fontsize=8.0)

    fig.suptitle("Upgrade 6: Forward-Only ES/MeZO (Inference RAM), Matched-Budget Search & Idea-Level Critic", fontsize=11.0, fontweight="bold", y=0.99)
    fig.tight_layout(rect=[0, 0, 1, 0.93])
    fig.savefig(FIG_DIR / "fig5_upgrade6_es_mezo_critic.png")
    plt.close(fig)


def fig6_upgrade7_ww_tracr_iwi() -> None:
    d = load_res("expF_weightwatcher_tracr_iwi.json")
    f1 = d["part_f1_weightwatcher"]["summary"]
    f2 = d["part_f2_tracr_circuits"]
    f3 = d["part_f3_iwibench"]["tasks"]
    fig, axes = plt.subplots(1, 3, figsize=(15.6, 4.7))

    # Panel A: Data-Free WeightWatcher ESD Alpha vs Test PPL
    m_map = {
        "Arch7d_2M_Untrained_Init": "A7d2M\nInit",
        "Arch7d_2M_AdamW_FP32": "A7d2M\nAdamW",
        "Arch7d_2M_Q8Muon": "A7d2M\nQ8Muon",
        "Arch7d_2M_Q8Muon_AdaGC": "A7d2M\n+AdaGC",
        "GQA_Full_2M_Q8Muon": "GQA2M\nQ8Muon",
        "BCIR_Arch7d_10M_BCIRQ8": "10M\nBCIRQ8",
        "BCIR_Arch7d_10M_COMP1_1bit": "10M\nCOMP-1",
    }
    short_m = [m_map.get(r["model"], r["model"]) for r in f1]
    alphas = [r["mean_alpha"] for r in f1]
    x = np.arange(len(f1))
    cols_a = ["#7f7f7f", "#ff7f0e", "#1f77b4", "#2ca02c", "#d62728", "#9467bd", "#8c564b"]
    bars = axes[0].bar(x, alphas, color=cols_a[: len(x)], width=0.58, edgecolor="#222")
    axes[0].axhspan(2.0, 4.0, color="#2ca02c", alpha=0.10, label="Classical SGD HT-SR [2, 4]")
    axes[0].set_xticks(x)
    axes[0].set_xticklabels(short_m, fontsize=7.6)
    axes[0].set_ylabel(r"Mean CSN Power-Law ESD $\alpha$ (0 fwd passes)")
    axes[0].set_title("A. WSP-2 WeightWatcher ESD α Across Models")
    axes[0].legend(loc="upper left", fontsize=7.5)
    for b, r in zip(bars, f1):
        axes[0].text(b.get_x() + b.get_width() / 2, b.get_height() + 0.10, f"{r['mean_alpha']:.2f}\n(PPL {r['test_ppl']:.1f})", ha="center", fontsize=6.8)
    axes[0].set_ylim(0, max(alphas) * 1.28)

    # Panel B: Tracr Compiled Exact Circuits vs 3-Seed SGD Controls
    c_lbls = ["12-bit Parity\n(4,096 inputs)", "Dyck-1 Balance\n(2,048 seqs)"]
    comp_acc = [f2["circuit1_12bit_parity"]["compiled_exact_acc"] * 100.0, f2["circuit2_dyck1_depth_balance"]["compiled_exact_acc"] * 100.0]
    sgd_acc = [f2["circuit1_12bit_parity"]["sgd_mean_acc"] * 100.0, f2["circuit2_dyck1_depth_balance"]["sgd_mean_acc"] * 100.0]
    cx = np.arange(2)
    b1 = axes[1].bar(cx - 0.18, comp_acc, 0.34, label="Compiled Tracr/RASP", color="#2ca02c", edgecolor="#222")
    b2 = axes[1].bar(cx + 0.18, sgd_acc, 0.34, label="3-Seed Adam Control", color="#dd8452", edgecolor="#222")
    axes[1].set_xticks(cx)
    axes[1].set_xticklabels(c_lbls)
    axes[1].set_ylim(0, 118)
    axes[1].set_ylabel("Exact Test Accuracy (%)")
    axes[1].set_title("B. WSP-4 Tracr Compiled Circuit Gate")
    axes[1].legend(loc="lower right", frameon=True)
    for b in list(b1) + list(b2):
        axes[1].text(b.get_x() + b.get_width() / 2, b.get_height() + 1.5, f"{b.get_height():.1f}%", ha="center", fontsize=8.2, fontweight="bold")

    # Panel C: IWIBench 5-Task Collateral KL vs Before/After Summary
    t_lbls = [r["task"].split("_", 1)[0] + "\n" + r["target_tensor"].replace("12_MLP_scales", "12 MLP\nscales") for r in f3]
    kls = [r["collateral_kl"] for r in f3]
    tx = np.arange(len(f3))
    bars3 = axes[2].bar(tx, kls, color="#4c72b0", width=0.55, edgecolor="#222")
    axes[2].set_xticks(tx)
    axes[2].set_xticklabels(t_lbls, fontsize=7.6)
    axes[2].set_ylabel("Collateral KL Divergence vs Base")
    axes[2].set_title("C. IWIBench 5-Task Intra-Weight Injection KL")
    axes[2].set_ylim(0, max(max(kls) * 1.35, 0.01))
    for b, r in zip(bars3, f3):
        fmt_ba = f"{r['before']:.3f}→{r['after']:.3f}" if "ce" in r["metric_name"] else f"{r['before']:.1f}→{r['after']:.1f}"
        axes[2].text(b.get_x() + b.get_width() / 2, b.get_height() + max(max(kls), 0.01) * 0.03,
                     f"{fmt_ba}\nKL={r['collateral_kl']:.4f}", ha="center", fontsize=6.9)

    fig.suptitle("Upgrade 7: Data-Free WeightWatcher ESD α, Tracr Compiled Circuit Gate & IWIBench 5-Task Suite", fontsize=11.0, fontweight="bold", y=0.99)
    fig.tight_layout(rect=[0, 0, 1, 0.93])
    fig.savefig(FIG_DIR / "fig6_upgrade7_ww_tracr_iwi.png")
    plt.close(fig)


def write_manifest() -> None:
    entries = []
    for top_name in ("Makefile", "README.md"):
        p = STUDY_DIR / top_name
        if p.is_file():
            raw = p.read_bytes()
            entries.append({
                "path": top_name,
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            })
    for sub in ("docs", "src", "results", "figures"):
        base = STUDY_DIR / sub
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file() or p.name == "MANIFEST.json" or "__pycache__" in p.parts:
                continue
            rel = str(p.relative_to(STUDY_DIR))
            raw = p.read_bytes()
            entries.append({
                "path": rel,
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            })
    write_json(RESULTS_DIR / "MANIFEST.json", {"schema": "bcir.study.manifest.v1", "files": entries})


def main() -> None:
    fig1_upgrade1_adagc_kahan()
    fig2_upgrades2_3_boundary_fwp()
    fig3_upgrade4_coevolution()
    fig4_upgrade5_modular_cig_turbo()
    fig5_upgrade6_es_mezo_critic()
    fig6_upgrade7_ww_tracr_iwi()
    write_manifest()
    print("Generated all 6 PNG figures and results/MANIFEST.json")


if __name__ == "__main__":
    main()
