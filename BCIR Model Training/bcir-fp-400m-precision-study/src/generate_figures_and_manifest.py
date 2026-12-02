#!/usr/bin/env python3
"""Generate 6 publication-quality 300-DPI PNG figures and SHA-256 results/MANIFEST.json
for the BCIR-FP 400M Floating-Point & Approximation Study."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any, Dict, List

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

STUDY_DIR = Path(__file__).resolve().parent.parent
RESULTS_DIR = STUDY_DIR / "results"
FIG_DIR = STUDY_DIR / "figures"
FIG_DIR.mkdir(parents=True, exist_ok=True)

plt.rcParams.update(
    {
        "font.size": 9.5,
        "axes.titlesize": 10.5,
        "axes.titleweight": "bold",
        "axes.labelsize": 9.5,
        "xtick.labelsize": 8.5,
        "ytick.labelsize": 8.5,
        "legend.fontsize": 8.0,
        "axes.grid": True,
        "grid.alpha": 0.25,
        "axes.spines.top": False,
        "axes.spines.right": False,
    }
)

# Colorblind-safe Okabe-Ito / publication palette
C_BLUE = "#0072B2"
C_ORANGE = "#E69F00"
C_VERM = "#D55E00"
C_GREEN = "#009E73"
C_PURPLE = "#CC79A7"
C_SKY = "#56B4E9"
C_GREY = "#666666"
C_DARK = "#222222"


def load_json(name: str) -> Dict[str, Any]:
    return json.loads((RESULTS_DIR / name).read_text(encoding="utf-8"))


def make_fig1(s1: Dict[str, Any]) -> None:
    """Fig 1: 400M Memory/128K Context Atlas & True Packed-Storage Decode Throughput vs KL."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.2, 5.0), constrained_layout=True)

    # Panel A: 400M Sizing & 128K Context Footprint (Arch7d NoPE vs RoPE vs GQA_Full)
    atlas = s1["sizing_atlas"]
    models = ["Arch7d-400M\nNoPE (405.1M)", "Arch7d-400M\nRoPE (405.5M)", "GQA_Full-400M\n(406.0M)"]
    x = np.arange(len(models))
    w = 0.20

    fp32_w = [r["fp32_weights_mib"] for r in atlas]
    ada_tr = [r["adafactor_bf16_train_mib"] for r in atlas]
    st_128 = [r["state_128k_mib"] for r in atlas]
    c1_128 = [r["comp1_plus_128k_mib"] for r in atlas]

    b1 = ax1.bar(x - 1.5 * w, fp32_w, w, label="FP32 Weights", color=C_SKY)
    b2 = ax1.bar(x - 0.5 * w, ada_tr, w, label="AdaBF16 Train RAM", color=C_BLUE)
    b3 = ax1.bar(x + 0.5 * w, st_128, w, label="128K Context State", color=C_ORANGE)
    b4 = ax1.bar(x + 1.5 * w, c1_128, w, label="COMP-1 + 128K Deploy", color=C_GREEN)

    for bars in (b1, b2, b3, b4):
        for bar in bars:
            h = bar.get_height()
            ax1.text(
                bar.get_x() + bar.get_width() / 2.0,
                h + 80,
                f"{h:.0f}",
                ha="center",
                va="bottom",
                fontsize=7.5,
                rotation=0,
            )
    ax1.set_xticks(x)
    ax1.set_xticklabels(models)
    ax1.set_ylabel("Memory Footprint (MiB)")
    ax1.set_ylim(0, max(c1_128) * 1.16)
    ax1.set_title("A. 400M Bare-Metal Memory & 128K Context Atlas (7.93x KV Cut)")
    ax1.legend(loc="upper left", frameon=True, framealpha=0.9)

    # Panel B: True Packed-Storage 400M Decode Speedup vs KL Divergence (Arch7d-400M)
    dec = [r for r in s1["packed_decode_400m"] if r["model"] == "BCIR_Arch7d_400M_NoPE"]
    fmts = [r["format"] for r in dec]
    tok_s = [r["tok_per_s"] for r in dec]
    kls = [max(1e-7, float(r["kl_div_vs_f32"])) for r in dec]
    mibs = [r["packed_mib"] for r in dec]

    colors = [
        C_DARK if f == "FP32" else (C_GREEN if f in ("FP16_RNE", "BF16_RNE") else (C_BLUE if f in ("MXINT8", "BCIRQ8_v1") else C_VERM))
        for f in fmts
    ]
    sizes = [max(55, m / 6.0) for m in mibs]
    ax2.scatter(kls, tok_s, s=sizes, c=colors, edgecolors="black", linewidth=0.8, zorder=4)
    ax2.set_xscale("log")
    ax2.axhline(
        dec[0]["tok_per_s"],
        color=C_GREY,
        linestyle="--",
        linewidth=1.0,
        label=f"FP32 Baseline ({dec[0]['tok_per_s']:.2f} tok/s)",
    )

    offsets = {
        "FP32": (12, -4),
        "FP16_RNE": (10, 6),
        "BF16_RNE": (-15, 13),
        "MXINT8": (11, 2),
        "BCIRQ8_v1": (-88, -14),
        "FP8_E4M3": (-86, 6),
        "MXFP8_E4M3": (11, -12),
        "MXFP4_E2M1": (-92, 10),
    }
    for f, kl, ts, mb in zip(fmts, kls, tok_s, mibs):
        dx, dy = offsets.get(f, (8, 5))
        ax2.annotate(
            f"{f}\n({mb:.0f} MiB, {ts:.2f} t/s)",
            xy=(kl, ts),
            xytext=(dx, dy),
            textcoords="offset points",
            fontsize=7.3,
            bbox=dict(boxstyle="round,pad=0.2", fc="white", ec="none", alpha=0.8),
        )
    ax2.set_xlabel("Logit KL Divergence vs FP32 (log scale; FP32 pinned at 1e-7)")
    ax2.set_ylabel("True Packed Decode Throughput (tok/s, 2-core AVX2+F16C)")
    ax2.set_xlim(5e-8, 2.5)
    ax2.set_ylim(0, max(tok_s) * 1.22)
    ax2.set_title("B. 405.1M Packed-Storage Decode: Hardware F16C/INT8 vs SW-Emulated FP8/FP4")
    ax2.legend(loc="lower left", frameon=True)

    fig.savefig(FIG_DIR / "fig1_400m_atlas_and_packed_decode.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_fig2(s2: Dict[str, Any]) -> None:
    """Fig 2: Live 400M 9-Policy Training Frontier & 10M Multi-Seed Equal-Token vs Equal-Wall-Time."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.6, 5.4), constrained_layout=True)

    # Panel A: Live 400M 9-Policy Matched-Token Frontier
    f400 = [r for r in s2["frontier_400m"] if r["model"] == "BCIR_Arch7d_400M"]
    labels = [r["policy"].replace("_Compute", "").replace("_Block32", "") for r in f400]
    dces = [float(r["delta_ce_vs_fp32"]) for r in f400]
    y = np.arange(len(labels))
    cols = [
        C_DARK if r["policy"] == "FP32_Ref" else (C_GREEN if d <= 0.015 else (C_ORANGE if d <= 0.08 else C_VERM))
        for r, d in zip(f400, dces)
    ]
    bars = ax1.barh(y, dces, color=cols, edgecolor="black", linewidth=0.6)
    ax1.axvline(0.0, color=C_DARK, linewidth=0.9)
    ax1.axvline(0.04, color=C_VERM, linestyle="--", linewidth=1.0, label="P4 Gate (+0.04 nats)")
    ax1.set_yticks(y)
    ax1.set_yticklabels(labels)
    ax1.invert_yaxis()
    x_min = min(-0.22, min(dces) * 1.58)
    x_max = max(0.085, max(dces) * 1.65 + 0.03)
    ax1.set_xlim(x_min, x_max)
    for bar, r in zip(bars, f400):
        val = bar.get_width()
        xpos = val + (x_max - x_min) * 0.015 if val >= 0 else val - (x_max - x_min) * 0.015
        ha = "left" if val >= 0 else "right"
        ax1.text(
            xpos,
            bar.get_y() + bar.get_height() / 2.0,
            f"{val:+.4f} ({r['tok_per_s']:.1f} t/s)",
            va="center",
            ha=ha,
            fontsize=7.6,
        )
    ax1.set_xlabel("Matched-Token Test ΔCE vs FP32 Reference (nats; lower is better)")
    ax1.set_title("A. Live Bare-Metal 405.1M Training Frontier (9 Policies, AdaBF16)")
    ax1.legend(loc="lower right", frameon=True)

    # Panel B: 10M Multi-Seed Equal-Token vs Equal-Wall-Time (BF16 Swamping, CGD, SR, APT, MX)
    t10 = s2["multiseed_10m_trajectories"]
    # Select key representative policies for clean side-by-side display
    short_names = [
        r["policy"]
        .replace("_Compute_FP32Master", "_FP32M")
        .replace("_Master_", "_")
        .replace("_Block32", "")
        .replace("_E2M1", "")
        .replace("_E4M3", "")
        .replace("_E3M2", "")
        for r in t10
    ]
    y2 = np.arange(len(t10))
    h2 = 0.36
    eqtok = [float(r["eqtok_test_ce_mean"]) for r in t10]
    eqtime = [float(r["eqtime_test_ce_mean"]) for r in t10]

    ax2.barh(y2 - h2 / 2.0, eqtok, h2, label="Equal-Token Test CE (2 seeds)", color=C_BLUE)
    ax2.barh(y2 + h2 / 2.0, eqtime, h2, label="Equal-Wall-Time Test CE", color=C_ORANGE)
    ax2.axvline(eqtok[0], color=C_DARK, linestyle=":", linewidth=1.0, label=f"FP32 Ref ({eqtok[0]:.3f})")
    ax2.set_yticks(y2)
    ax2.set_yticklabels(short_names, fontsize=7.8)
    ax2.invert_yaxis()
    lo_x = max(0.0, min(min(eqtok), min(eqtime)) - 0.15)
    hi_x = max(max(eqtok), max(eqtime)) + 0.25
    ax2.set_xlim(lo_x, hi_x)
    ax2.set_xlabel("Held-Out WikiText-2 Test Cross-Entropy (nats; lower is better)")
    ax2.set_title("B. 10M Multi-Seed Trajectories: Equal-Token vs Equal-Wall-Time (CGD, SR, APT)")
    ax2.legend(loc="upper right", frameon=True)

    fig.savefig(FIG_DIR / "fig2_400m_10m_training_frontier.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_fig3(s3: Dict[str, Any]) -> None:
    """Fig 3: 400M Full 17-Format PTQ Atlas vs FP64 Oracle & Per-Role Sensitivity + IWI5 Depth Scaling."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.6, 5.2), constrained_layout=True)

    # Panel A: 400M 17-Format + Hetero + COMP-1 Pareto Curve (BPW vs KL_f64 & Co-Gated P4)
    rows = [r for r in s3["format_sweep_400m"] if r["format"] != "FP64_Oracle"]
    bpws = [float(r["bpw"]) for r in rows]
    kls = [max(1e-10, float(r["kl_vs_f64"])) for r in rows]
    p4 = [bool(r["p4_cogated_pass"]) for r in rows]

    for r, b, k, ok in zip(rows, bpws, kls, p4):
        fmt = r["format"]
        is_special = fmt.startswith(("BCIR_FP", "COMP1"))
        marker = "D" if is_special else ("o" if ok else "X")
        col = C_GREEN if (ok and not is_special) else (C_BLUE if (is_special and ok) else (C_ORANGE if is_special else C_VERM))
        ax1.scatter(b, k, s=75 if is_special else 52, marker=marker, color=col, edgecolors="black", linewidth=0.7, zorder=4)

    # Annotate key formats cleanly with subtle leader arrows and zero overlap
    label_offsets = {
        "FP32": (-38, 12),
        "FP16_RNE": (14, -4),
        "BF16_RNE": (14, -2),
        "BCIRQ8_v1": (14, -14),
        "MXINT8": (16, 8),
        "MXFP8_E4M3": (24, 2),
        "MXFP6_E2M3": (-70, -14),
        "MXFP6_E3M2": (-68, 10),
        "MXFP4_E2M1": (-28, -22),
        "BCIR_FP_Hetero_Q8_MX6": (26, -18),
        "BCIR_FP_Hetero_Q8_MX4": (52, 16),
        "COMP1_Raw_PTQ": (28, 10),
        "COMP1_Plus_IWI5_RMS": (28, -10),
    }
    for r in rows:
        fmt = r["format"]
        if fmt in label_offsets:
            dx, dy = label_offsets[fmt]
            short = fmt.replace("BCIR_FP_Hetero_", "Hetero_").replace("_E2M1", "").replace("_Plus_IWI5_RMS", "+IWI5")
            ax1.annotate(
                short,
                xy=(float(r["bpw"]), max(1e-10, float(r["kl_vs_f64"]))),
                xytext=(dx, dy),
                textcoords="offset points",
                fontsize=7.2,
                arrowprops=dict(arrowstyle="-", color="#999999", lw=0.6, shrinkA=0, shrinkB=3),
                bbox=dict(boxstyle="round,pad=0.14", fc="white", ec="none", alpha=0.85),
            )
    ax1.axhline(0.01, color=C_GREY, linestyle=":", linewidth=0.9)
    ax1.set_yscale("log")
    ax1.set_xlabel("Effective Storage Precision (bits per weight)")
    ax1.set_ylabel("KL Divergence vs True IEEE FP64 Oracle (log scale)")
    ax1.set_xlim(0.2, 34.5)
    ax1.set_ylim(2e-11, 14.0)
    ax1.set_title("A. 405.1M 17-Format + Hetero + COMP-1 Atlas vs True FP64 Oracle")
    ax1.scatter([], [], marker="o", color=C_GREEN, edgecolors="black", label="Uniform P4 Co-Gated PASS (|ΔCE|≤0.04, KL≤0.01, top-1≥90%)")
    ax1.scatter([], [], marker="D", color=C_ORANGE, edgecolors="black", label="BCIR Role-Hetero / COMP-1 PTQ (fails co-gated P4; QAT req.)")
    ax1.scatter([], [], marker="X", color=C_VERM, edgecolors="black", label="Uniform P4 Co-Gated FAIL")
    ax1.legend(loc="lower left", frameon=True, fontsize=7.2)

    # Panel B: Per-Role Per-Parameter Sensitivity at 405.1M (MXFP4 & COMP-1 normalized to MLP = 1.0x)
    roles = s3["role_sensitivity_400m"]
    rlabels = [f"{r['role'].replace('_', ' ')}\n({r['param_share_pct']:.1f}% params)" for r in roles]
    x = np.arange(len(roles))
    w = 0.36
    s_mx4 = [max(0.02, float(r["mxfp4_rel_sens_vs_mlp"])) for r in roles]
    s_c1 = [max(0.02, float(r["comp1_rel_sens_vs_mlp"])) for r in roles]

    b1 = ax2.bar(x - w / 2.0, s_mx4, w, label="MXFP4 KL / M-param (vs MLP=1x)", color=C_BLUE)
    b2 = ax2.bar(x + w / 2.0, s_c1, w, label="COMP-1 |ΔCE| / M-param (vs MLP=1x)", color=C_ORANGE)
    ax2.set_yscale("log")
    ax2.axhline(1.0, color=C_GREY, linestyle="--", linewidth=0.9)
    for bars in (b1, b2):
        for bar in bars:
            h = bar.get_height()
            lbl = f"{h:.2f}x" if h < 0.2 else f"{h:.1f}x"
            ax2.text(
                bar.get_x() + bar.get_width() / 2.0,
                h * 1.22,
                lbl,
                ha="center",
                va="bottom",
                fontsize=7.6,
            )
    ax2.set_xticks(x)
    ax2.set_xticklabels(rlabels, fontsize=8.0)
    ax2.set_ylabel("Relative Sensitivity per Million Params (log scale, MLP = 1.0x)")
    ax2.set_ylim(0.012, max(max(s_mx4), max(s_c1)) * 3.8)
    ax2.set_title("B. 405.1M Role Sensitivity Law: Why Role-Heterogeneous Precision Wins")
    ax2.legend(loc="upper right", frameon=True)

    fig.savefig(FIG_DIR / "fig3_400m_17fmt_and_role_sensitivity.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_fig4(s4: Dict[str, Any]) -> None:
    """Fig 4: BCIR-FP Exp A — Smart Tensor (NEC-Net) vs Deterministic IWI5 & SVD Residual (In-Dist vs OOD)."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.4, 5.0), constrained_layout=True)
    rows = s4["exp_a"]["rows"]
    regimes = ["InDist_WikiText2", "OOD_Scale5x", "OOD_HeavyTail_Laplace", "OOD_Outlier20x"]
    reg_labels = ["In-Dist\nWikiText-2", "OOD\n5x Scale", "OOD\nLaplace Tail", "OOD\n20x Outliers"]
    methods = [
        ("Base_Quant", "Base Quant (0 B)", C_GREY),
        ("IWI5_RMS_Match", "IWI5 RMS (4 B, cert)", C_SKY),
        ("Det_SVD_Rank16", "Det-SVD r=16 (64 KiB, cert)", C_GREEN),
        ("NEC_Net_Matched", "NEC-Net r=16 (64 KiB, ML)", C_VERM),
        ("NEC_Net_2x", "NEC-Net 2x (128 KiB, ML)", C_ORANGE),
    ]

    for ax, qname, title in [
        (ax1, "MXFP4_E2M1", "A. 400M L0 MLP_W1 Quantized to MXFP4 (4.25 bpw): In-Dist vs OOD"),
        (ax2, "COMP1_DualSVID", "B. 400M L0 MLP_W1 Quantized to COMP-1 (2-Bitmap Dual-SVID): In-Dist vs OOD"),
    ]:
        sub = [r for r in rows if r["matrix"] == "400M_L0_MLP_W1" and r["quantizer"] == qname]
        x = np.arange(len(regimes))
        w = 0.16
        for idx, (mkey, mlabel, col) in enumerate(methods):
            vals = [
                next(r["rel_l2_err"] for r in sub if r["regime"] == rg and r["method"] == mkey)
                for rg in regimes
            ]
            bars = ax.bar(x + (idx - 2) * w, vals, w, label=mlabel, color=col, edgecolor="black", linewidth=0.4)
            if mkey in ("Det_SVD_Rank16", "NEC_Net_Matched"):
                for bar, v in zip(bars, vals):
                    ax.text(
                        bar.get_x() + bar.get_width() / 2.0,
                        v + 0.008,
                        f"{v:.2f}",
                        ha="center",
                        va="bottom",
                        fontsize=6.9,
                        rotation=90,
                    )
        ax.set_xticks(x)
        ax.set_xticklabels(reg_labels)
        ax.set_ylabel("Output Relative L2 Error (lower is better)")
        ymax = max(r["rel_l2_err"] for r in sub) * 1.25
        ax.set_ylim(0, ymax)
        ax.set_title(title)
        ax.legend(loc="upper left", fontsize=7.5, frameon=True)

    fig.savefig(FIG_DIR / "fig4_expA_necnet_vs_deterministic_ood.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_fig5(s4: Dict[str, Any]) -> None:
    """Fig 5: BCIR-FP Exp B — Real 405.1M 20-Layer Unclipped Empirical-Probe DAG."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.6, 5.1), constrained_layout=True)
    rows = s4["exp_b"]["rows"]
    prof = s4["exp_b"]["meta"]["per_layer_profile"]

    # Panel A: Memory Cost across 7 Tolerance Budgets (Uniform vs MPAT Conservative vs Exact Pareto)
    x = np.arange(len(rows))
    w = 0.27
    labels = [r["budget_name"].replace("_", "\n") for r in rows]
    u_mib = [r["best_uniform_mib"] for r in rows]
    c_mib = [r["mpat_conservative_mib"] for r in rows]
    p_mib = [r["bcir_pareto_mib"] for r in rows]

    ax1.bar(x - w, u_mib, w, label="Best Feasible Uniform Format", color=C_GREY)
    ax1.bar(x, c_mib, w, label="MPAT Conservative (propagate_precision)", color=C_ORANGE)
    b3 = ax1.bar(x + w, p_mib, w, label="BCIR Exact Pareto (optimize_precision_pareto)", color=C_GREEN)

    for bar, r in zip(b3, rows):
        h = bar.get_height()
        ax1.text(
            bar.get_x() + bar.get_width() / 2.0,
            h + 25,
            f"-{r['pareto_saving_vs_conservative_pct']:.0f}%",
            ha="center",
            va="bottom",
            fontsize=7.6,
            color=C_DARK,
            fontweight="bold",
        )
    ax1.set_xticks(x)
    ax1.set_xticklabels(labels, fontsize=7.6)
    ax1.set_ylabel("Planned 20-Layer Weight Storage (MiB)")
    ax1.set_ylim(0, max(max(u_mib), max(c_mib)) * 1.18)
    ax1.set_title("A. 405.1M Unclipped Empirical-Probe DAG: Exact Pareto vs Conservative MPAT")
    ax1.legend(loc="upper right", frameon=True)

    # Panel B: Measured Per-Layer Local Error Profile across All 20 Layers of 405.1M Arch7d
    ls = [p["layer"] for p in prof]
    ax2.plot(ls, [p["err_fp16"] for p in prof], "o-", color=C_GREEN, label="FP16_RNE (16 bpw)")
    ax2.plot(ls, [p["err_bf16"] for p in prof], "s-", color=C_SKY, label="BF16_RNE (16 bpw)")
    ax2.plot(ls, [p["err_mxfp8"] for p in prof], "^-", color=C_BLUE, label="MXFP8_E4M3 (8.25 bpw)")
    ax2.plot(ls, [p["err_mxfp6"] for p in prof], "d-", color=C_ORANGE, label="MXFP6_E3M2 (6.25 bpw)")
    ax2.plot(ls, [p["err_mxfp4"] for p in prof], "v-", color=C_VERM, label="MXFP4_E2M1 (4.25 bpw)")
    # Shade MLA global anchor layers (3, 7, 11, 15, 19)
    for ml in [3, 7, 11, 15, 19]:
        ax2.axvspan(ml - 0.35, ml + 0.35, color=C_PURPLE, alpha=0.12)
    ax2.set_yscale("log")
    ax2.set_xticks(ls)
    ax2.set_xlabel("Layer Index (shaded = MLA global anchor layers 3, 7, 11, 15, 19)")
    ax2.set_ylabel("Measured Layer Local L2 Error vs FP32 (log scale)")
    ax2.set_title("B. Real 405.1M Whole-Layer Error Profile Feeding Empirical-Probe DAG")
    ax2.legend(loc="center right", ncol=2, fontsize=7.5, frameon=True, framealpha=0.95)

    fig.savefig(FIG_DIR / "fig5_expB_mpat_400m_pareto_dag.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_fig6(s4: Dict[str, Any]) -> None:
    """Fig 6: BCIR-FP Exp C & D — AEDACI Guard, Compensated Dot, CGD Swamping & Verifier-Gated Selector."""
    fig, ((ax1, ax2), (ax3, ax4)) = plt.subplots(2, 2, figsize=(13.6, 9.2), constrained_layout=True)

    # Panel A: C1 Dot-product conditioning sweep
    dots = s4["exp_c"]["dot_conditioning_sweep"]
    kappas = [r["target_kappa"] for r in dots]
    eps = 1e-16
    ax1.loglog(kappas, [max(eps, r["rel_err_naive"]) for r in dots], "o-", color=C_VERM, label="Naive FP32")
    ax1.loglog(kappas, [max(eps, r["rel_err_kahan"]) for r in dots], "s-", color=C_ORANGE, label="Kahan FP32")
    ax1.loglog(kappas, [max(eps, r["rel_err_ozaki2"]) for r in dots], "^-", color=C_BLUE, label="Ozaki-2 EFT")
    ax1.loglog(kappas, [max(eps, r["rel_err_aedaci"]) for r in dots], "D--", color=C_GREEN, linewidth=2.0, label="AEDACI Guard (κ≥1e3→FP64)")
    ax1.axvline(1e3, color=C_GREY, linestyle=":", label="Guard Threshold (κ=1e3)")
    ax1.set_xlabel("Condition Number κ (N = 4096)")
    ax1.set_ylabel("Relative Error vs Exact FP64 (log scale)")
    ax1.set_title("A. Exp C1: Dot-Product Conditioning — Compensated vs AEDACI Guard")
    ax1.legend(loc="lower right", fontsize=7.5, frameon=True)

    # Panel B: C2 Wedge 2D Cancellation Guard Crossover (ns/op vs ill-conditioned fraction)
    wedges = s4["exp_c"]["wedge_guard_crossover"]
    fracs = [100.0 * r["ill_cond_frac"] for r in wedges]
    ax2.plot(fracs, [r["ns_per_op_f32"] for r in wedges], "o-", color=C_VERM, label="Always-FP32 (unsafe: max res 0.102)")
    ax2.plot(fracs, [r["ns_per_op_f64"] for r in wedges], "s-", color=C_BLUE, label="Always-FP64 (safe: max res 1.95e-10)")
    ax2.plot(fracs, [r["ns_per_op_aedaci"] for r in wedges], "D-", color=C_GREEN, linewidth=2.0, label="AEDACI Guard (safe: max res 1.2e-5)")
    ax2.set_xlabel("Ill-Conditioned Input Fraction (%)")
    ax2.set_ylabel("Bare-Metal Latency (ns / 2D Wedge Op)")
    ax2.set_title("B. Exp C2: Scalar x86-64 AEDACI Branch Cost vs Always-FP64 (c=1e6)")
    ax2.legend(loc="upper left", fontsize=7.6, frameon=True)

    # Panel C: C3 MPAT CGD Update-Swamping Cliff (10,000 steps)
    cgds = s4["exp_c"]["cgd_swamping_cliff"]
    ratios = [r["step_ratio"] for r in cgds]
    ax3.loglog(ratios, [max(1e-12, r["bf16_rne_err"]) for r in cgds], "o-", color=C_VERM, linewidth=2.0, label="BF16-RNE (100% swamped!)")
    ax3.loglog(ratios, [max(1e-12, r["bf16_sr_err"]) for r in cgds], "^-", color=C_ORANGE, label="BF16 + Philox4x32-10 SR")
    ax3.loglog(ratios, [max(1e-12, r["bf16_kahan_err"]) for r in cgds], "D-", color=C_GREEN, linewidth=2.0, label="BF16 + Kahan (MPAT CGD)")
    ax3.loglog(ratios, [max(1e-12, r["f32_err"]) for r in cgds], "s--", color=C_BLUE, label="FP32 Master")
    ax3.loglog(ratios, [max(1e-12, r["f32_kahan_err"]) for r in cgds], "x:", color=C_DARK, label="FP32 + Kahan")
    ax3.set_xlabel("Per-Step Update Ratio η·g / w (10,000 steps)")
    ax3.set_ylabel("Final Weight Drift |w_hat - w_exact| (log scale)")
    ax3.set_title("C. Exp C3: MPAT CGD & Philox-SR Eliminate BF16 Swamping Cliff")
    ax3.legend(loc="lower right", fontsize=7.5, frameon=True)

    # Panel D: Exp D Offline Verifier-Gated Policy Selector (Real Held-Out 400M Matrices)
    expd = s4["exp_d"]["rows"]
    xd = np.arange(len(expd))
    wd = 0.21
    dlabels = [
        f"{r.get('scenario', '').replace('_', ' ')}\n(τ={r['tau_rel_l2']:.4f}, Unif:{r['uniform_safe_fmt']})"
        for r in expd
    ]
    n_ho = expd[0]["heldout_matrices"]
    ax4.bar(xd - 1.5 * wd, [r["uniform_safe_mib"] for r in expd], wd, label="Uniform Safe", color=C_GREY)
    b_unv = ax4.bar(xd - 0.5 * wd, [r["unverified_ml_mib"] for r in expd], wd, label="Unverified ML (UNSAFE)", color=C_VERM)
    b_gat = ax4.bar(xd + 0.5 * wd, [r["verifier_gated_mib"] for r in expd], wd, label="BCIR Verifier-Gated (0 viol.)", color=C_GREEN)
    ax4.bar(xd + 1.5 * wd, [r["oracle_min_mib"] for r in expd], wd, label="Oracle Minimum", color=C_BLUE)

    for bar, r in zip(b_unv, expd):
        if r["unverified_ml_violations"] > 0:
            ax4.text(
                bar.get_x() + bar.get_width() / 2.0,
                bar.get_height() + 5,
                f"{r['unverified_ml_violation_pct']:.0f}%\nviol!",
                ha="center",
                va="bottom",
                fontsize=7.3,
                color=C_VERM,
                fontweight="bold",
            )
    for bar, r in zip(b_gat, expd):
        sav = r["gated_saving_vs_uniform_pct"]
        sav_txt = "0%" if abs(sav) < 0.5 else (f"-{sav:.0f}%" if sav > 0 else f"+{-sav:.0f}%")
        ax4.text(
            bar.get_x() + bar.get_width() / 2.0,
            bar.get_height() + 5,
            f"0% viol\n{sav_txt}",
            ha="center",
            va="bottom",
            fontsize=7.3,
            color=C_GREEN,
            fontweight="bold",
        )
    ax4.set_xticks(xd)
    ax4.set_xticklabels(dlabels, fontsize=7.6)
    ax4.set_ylabel(f"Held-Out 400M Layer Storage (MiB, {n_ho} matrices)")
    ax4.set_ylim(0, max(max(r["uniform_safe_mib"], r["verifier_gated_mib"]) for r in expd) * 1.48)
    ax4.set_title("D. Exp D: Verifier-Gated Selector (0% Violations vs Unverified ML)")
    ax4.legend(loc="upper right", ncol=2, fontsize=7.3, frameon=True)

    fig.savefig(FIG_DIR / "fig6_expC_D_aedaci_compensated_cgd.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def build_manifest() -> None:
    entries: List[Dict[str, Any]] = []
    for sub in ("src", "results", "figures"):
        base = STUDY_DIR / sub
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file() or "__pycache__" in p.parts or p.name == "MANIFEST.json":
                continue
            data = p.read_bytes()
            entries.append(
                {
                    "path": p.relative_to(STUDY_DIR).as_posix(),
                    "bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            )
    manifest = {
        "study": "bcir-fp-400m-precision-study",
        "file_count": len(entries),
        "files": entries,
    }
    (RESULTS_DIR / "MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote results/MANIFEST.json ({len(entries)} files pinned with SHA-256)")


def main() -> None:
    s1 = load_json("stage1_400m_atlas_and_decode.json")
    s2 = load_json("stage2_training_frontier.json")
    s3 = load_json("stage3_400m_ptq_and_sensitivity.json")
    s4 = load_json("stage4_bcir_fp_mpat_aedaci.json")

    make_fig1(s1)
    make_fig2(s2)
    make_fig3(s3)
    make_fig4(s4)
    make_fig5(s4)
    make_fig6(s4)
    print("Generated all 6 publication-quality 300-DPI PNG figures in figures/")
    build_manifest()


if __name__ == "__main__":
    main()
