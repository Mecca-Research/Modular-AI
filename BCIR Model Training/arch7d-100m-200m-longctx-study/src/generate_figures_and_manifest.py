#!/usr/bin/env python3
"""Generate 6 publication-grade 300-DPI figures and SHA-256 results/MANIFEST.json
for the BCIR-Arch7d 100M/200M Scaling & Extreme Long-Context Recall Study."""
from __future__ import annotations

import csv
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

plt.rcParams.update({
    "font.family": "DejaVu Sans",
    "font.size": 10,
    "axes.titlesize": 11.5,
    "axes.titleweight": "bold",
    "axes.labelsize": 10,
    "legend.fontsize": 8.8,
    "xtick.labelsize": 9,
    "ytick.labelsize": 9,
    "axes.grid": True,
    "grid.alpha": 0.25,
    "grid.linestyle": "--",
    "axes.spines.top": False,
    "axes.spines.right": False,
})

C_BLUE = "#1F5AA6"
C_TEAL = "#0E8A78"
C_ORANGE = "#D96B1B"
C_RED = "#C63636"
C_PURPLE = "#6F42C1"
C_GRAY = "#5C6670"
C_GOLD = "#B8860B"


def read_json(name: str) -> Dict[str, Any]:
    return json.loads((RESULTS_DIR / name).read_text(encoding="utf-8"))


def read_csv(name: str) -> List[Dict[str, str]]:
    with (RESULTS_DIR / name).open("r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def make_fig1() -> None:
    d1 = read_json("stage1_scale_sizing_memory.json")
    by_name = {r["name"]: r for r in d1["sizing"]}

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14.0, 5.5))

    # Panel A: 100M & 200M Memory Frontier (Training Persistent vs Deploy COMP-1 + 128K State)
    labels = [
        "Arch7d\n100M", "PureGDN2\n100M", "GQA_Full\n100M",
        "Arch7d\n200M", "PureGDN2\n200M", "GQA_Full\n200M",
    ]
    keys = [
        "BCIR_Arch7d_100M_Canonical", "Arch7a_PureGDN2_100M", "GQA_Full_100M",
        "BCIR_Arch7d_200M_Canonical", "Arch7a_PureGDN2_200M", "GQA_Full_200M",
    ]
    x = np.arange(len(labels))
    w = 0.25
    fp32_opt = [by_name[k]["pers_fp32_adamw_mib"] for k in keys]
    q8_muon = [by_name[k]["pers_q8_muon_mib"] for k in keys]
    c1_128k = [by_name[k]["comp1_plus_128k_mib"] for k in keys]

    b1 = ax1.bar(x - w, fp32_opt, width=w, color=C_GRAY, alpha=0.85, label="Training: FP32 AdamW (16 B/p)")
    b2 = ax1.bar(x, q8_muon, width=w, color=C_BLUE, label="Training: Opt_Q8_Muon (7.04 B/p)")
    b3 = ax1.bar(x + w, c1_128k, width=w, color=C_TEAL, label="Deploy: COMP-1 + 128K State")

    for bars, col in ((b1, "#444"), (b2, C_BLUE), (b3, C_TEAL)):
        for bar in bars:
            h = bar.get_height()
            ax1.text(
                bar.get_x() + bar.get_width() / 2.0, h + 65,
                f"{h:.0f}", ha="center", va="bottom", fontsize=7.5, color=col, fontweight="bold",
            )

    ax1.axvline(2.5, color="#999", linestyle=":", linewidth=1.2)
    ax1.set_xticks(x)
    ax1.set_xticklabels(labels)
    ax1.set_ylabel("Memory Footprint (MiB)")
    ax1.set_ylim(0, 4850)
    ax1.set_title("A. 100M & 200M Training Persistent RAM vs COMP-1 + 128K Deploy")
    ax1.legend(loc="upper left", frameon=True, framealpha=0.92)
    ax1.annotate(
        "Arch7d-200M + 128K:\n634 vs 4,177 MiB (6.59x cut)",
        xy=(3 + w, 650), xytext=(0.15, 2750),
        arrowprops=dict(arrowstyle="->", color=C_TEAL, lw=1.3, connectionstyle="arc3,rad=0.14"),
        fontsize=8.3, fontweight="bold", color=C_TEAL,
        bbox=dict(boxstyle="round,pad=0.3", fc="#EEF9F7", ec=C_TEAL, lw=0.9),
    )

    # Panel B: online_softmax=1 vs Materialized Training Arena (T=256..4096)
    arena = d1["arena_scaling"]
    Ts = [256, 512, 1024, 2048, 4096]
    def series(mname: str, field: str) -> List[float]:
        mp = {r["T"]: r[field] for r in arena if r["model"] == mname}
        return [mp[t] / 1024.0 for t in Ts]

    ax2.plot(Ts, series("BCIR_Arch7d_200M", "total_materialized_mib"), "--o", color=C_RED, alpha=0.65, label="Arch7d-200M (mat. probs)")
    ax2.plot(Ts, series("BCIR_Arch7d_200M", "total_online_mib"), "-o", color=C_RED, lw=2.2, label="Arch7d-200M (online_softmax=1)")
    ax2.plot(Ts, series("GQA_Full_200M", "total_materialized_mib"), "--s", color=C_ORANGE, alpha=0.65, label="GQA_Full-200M (mat. probs)")
    ax2.plot(Ts, series("GQA_Full_200M", "total_online_mib"), "-s", color=C_ORANGE, lw=2.0, label="GQA_Full-200M (online_softmax=1)")
    ax2.plot(Ts, series("BCIR_Arch7d_100M", "total_online_mib"), "-^", color=C_BLUE, lw=2.2, label="Arch7d-100M (online_softmax=1)")
    ax2.plot(Ts, series("GQA_Full_100M", "total_online_mib"), "-d", color=C_TEAL, lw=1.8, label="GQA_Full-100M (online_softmax=1)")

    ax2.axhline(7.8, color="#333", linestyle=":", lw=1.2)
    ax2.text(265, 8.15, "7.8 GiB Host RAM Ceiling", fontsize=8.2, color="#333", fontweight="bold")
    ax2.set_xscale("log", base=2)
    ax2.set_xticks(Ts)
    ax2.set_xticklabels([str(t) for t in Ts])
    ax2.set_xlabel("Training Sequence Length T (B=1, Opt_Q8_Muon)")
    ax2.set_ylabel("Total Training Arena (GiB)")
    ax2.set_ylim(0, 29.0)
    ax2.set_title("B. Training Arena: Online-Softmax (128x-2048x) & GDN-2 WY")
    ax2.legend(loc="upper left", fontsize=8.0, frameon=True, framealpha=0.92)
    ax2.annotate(
        "GDN-2 WY workspace (2.34 GiB @ 200M T=4K)\nmotivates TRAIN-OPT-11 layer remat",
        xy=(4096, 14.08), xytext=(620, 16.5),
        arrowprops=dict(arrowstyle="->", color=C_RED, lw=1.2),
        fontsize=8.0, color=C_RED,
        bbox=dict(boxstyle="round,pad=0.28", fc="#FFF4F4", ec=C_RED, lw=0.8),
    )

    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig1_100m_200m_memory_frontier.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_fig2() -> None:
    rows = read_csv("stage1_optimizer_amortization.csv")

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14.0, 5.2))

    styles = {
        ("BCIR_Arch7d_10M", "Opt_Adafactor_BF16Grad"): ("-o", C_TEAL, "10M Adafactor (10.1 B/p)"),
        ("BCIR_Arch7d_10M", "Opt_Q8_BF16Grad"): ("--o", C_BLUE, "10M Q8_BF16Grad (8.1 B/p)"),
        ("BCIR_Arch7d_10M", "Opt_Q8_Muon_BF16Grad"): (":o", C_RED, "10M Q8_Muon (7.2 B/p)"),
        ("BCIR_Arch7d_100M", "Opt_Adafactor_BF16Grad"): ("-s", C_TEAL, "100M Adafactor"),
        ("BCIR_Arch7d_100M", "Opt_Q8_BF16Grad"): ("--s", C_BLUE, "100M Q8_BF16Grad"),
        ("BCIR_Arch7d_100M", "Opt_Q8_Muon_BF16Grad"): (":s", C_RED, "100M Q8_Muon (NS5 ~23s)"),
        ("BCIR_Arch7d_200M", "Opt_Adafactor_BF16Grad"): ("-^", C_TEAL, "200M Adafactor"),
        ("BCIR_Arch7d_200M", "Opt_Q8_BF16Grad"): ("--^", C_BLUE, "200M Q8_BF16Grad"),
        ("BCIR_Arch7d_200M", "Opt_Q8_Muon_BF16Grad"): (":^", C_RED, "200M Q8_Muon (NS5 ~62.5s)"),
    }
    for (mod, opt), (fmt, col, lbl) in styles.items():
        sub = sorted([r for r in rows if r["model"] == mod and r["optimizer"] == opt], key=lambda r: int(r["tokens_per_step"]))
        ns = [int(r["tokens_per_step"]) for r in sub]
        tps = [float(r["train_tok_per_s"]) for r in sub]
        ax1.plot(ns, tps, fmt, color=col, lw=1.9, markersize=6, label=lbl)

    ax1.set_xscale("log", base=2)
    ax1.set_yscale("log")
    ax1.set_xticks([256, 512, 1024, 2048])
    ax1.set_xticklabels(["256", "512", "1024", "2048"])
    ax1.set_xlabel("Tokens per Optimizer Update N = B * T")
    ax1.set_ylabel("Measured Training Throughput (tok/s, log)")
    ax1.set_ylim(2.5, 1150)
    ax1.set_title("A. Cubic-Width Muon NS5 Amortization Law (10M / 100M / 200M)")
    ax1.legend(loc="lower right", fontsize=7.4, ncol=2, frameon=True, framealpha=0.94)
    ax1.annotate(
        "10M Muon catches 82%\nof Q8_BF16Grad at N=2048",
        xy=(2048, 419.9), xytext=(520, 128),
        arrowprops=dict(arrowstyle="->", color=C_RED, lw=1.1),
        fontsize=8.0, color=C_RED,
    )

    # Panel B: Peak Measured Effective Training GFLOP/s by Scale & Optimizer
    scales = ["10M (d=512)\nN=1024..2048", "100M (d=1024)\nN=512..1024", "200M (d=1280)\nN=512"]
    opts = ["Opt_Adafactor_BF16Grad", "Opt_Q8_BF16Grad", "Opt_Q8_Muon_BF16Grad"]
    opt_lbls = ["Adafactor_BF16Grad (10 B/p)", "Q8_BF16Grad (8.05 B/p)", "Q8_Muon_BF16Grad (7.04 B/p)"]
    opt_cols = [C_TEAL, C_BLUE, C_RED]
    mod_names = ["BCIR_Arch7d_10M", "BCIR_Arch7d_100M", "BCIR_Arch7d_200M"]

    x = np.arange(len(scales))
    w = 0.25
    for oi, (opt, olbl, ocol) in enumerate(zip(opts, opt_lbls, opt_cols)):
        vals = []
        for mn in mod_names:
            sub = [float(r["eff_train_gflops"]) for r in rows if r["model"] == mn and r["optimizer"] == opt]
            vals.append(max(sub))
        bars = ax2.bar(x + (oi - 1) * w, vals, width=w, color=ocol, label=olbl)
        for b in bars:
            h = b.get_height()
            ax2.text(b.get_x() + b.get_width() / 2.0, h + 0.8, f"{h:.1f}", ha="center", va="bottom", fontsize=8.5, fontweight="bold", color=ocol)

    ax2.set_xticks(x)
    ax2.set_xticklabels(scales)
    ax2.set_ylabel("Peak Measured Compute Efficiency (Effective GFLOP/s)")
    ax2.set_ylim(0, 54)
    ax2.set_title("B. Bare-Metal AVX2 Compute Utilization (2-Core Xeon @ 2.3 GHz)")
    ax2.legend(loc="upper left", frameon=True, framealpha=0.92)
    ax2.text(
        1.98, 22.0,
        "Muon NS5 scales O(L·d³)/step:\n• 100M (d=1024): N_break ≈ 4K–8K\n• 200M (d=1280): N_break ≈ 8K–16K\nUse grad-accum at 100M+!",
        ha="center", va="center", fontsize=8.2,
        bbox=dict(boxstyle="round,pad=0.35", fc="#FFF8EB", ec=C_GOLD, lw=1.0),
    )

    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig2_muon_cubic_amortization.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_fig3() -> None:
    d2 = read_json("stage2_train_100m_200m.json")
    steps = read_csv("stage2_train_100m_200m_steps.csv")

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14.2, 5.4))

    # Panel A: Progressive Context Training Curves (100M & 200M) + Matched Controls Callout
    for mname, col, mk, lbl in (
        ("BCIR_Arch7d_100M", C_BLUE, "o", "BCIR-Arch7d-100M (102.5M, 20.5K tok)"),
        ("BCIR_Arch7d_200M", C_RED, "s", "BCIR-Arch7d-200M (208.7M, 11.3K tok)"),
    ):
        sub = [r for r in steps if r["model"] == mname]
        xs = [int(r["cum_tokens"]) / 1000.0 for r in sub]
        ys = [float(r["loss"]) for r in sub]
        ax1.plot(xs, ys, f"-{mk}", color=col, lw=2.0, markersize=4.5, label=lbl)

    # Mark BCIROPT1 v2 0-bit-drift phase transitions for 100M
    ax1.axvline(6.144, color=C_BLUE, linestyle=":", alpha=0.55, lw=1.1)
    ax1.text(6.4, 4.95, "100M P1→P2\n(T=256→512)", fontsize=7.6, color=C_BLUE)
    ax1.axvline(14.336, color=C_BLUE, linestyle=":", alpha=0.55, lw=1.1)
    ax1.text(14.6, 4.35, "100M P2→P3\n(T=512→1024)", fontsize=7.6, color=C_BLUE)

    ax1.scatter([20.48], [2.495], color=C_BLUE, s=90, marker="*", zorder=6, label="100M Test CE=2.495 (PPL 12.12)")
    ax1.scatter([11.264], [2.673], color=C_RED, s=90, marker="*", zorder=6, label="200M Test CE=2.673 (PPL 14.48)")

    ax1.set_xlabel("Cumulative Training Tokens (thousands, WikiText-2 raw bytes)")
    ax1.set_ylabel("Cross-Entropy Loss (nats)")
    ax1.set_ylim(2.1, 5.75)
    ax1.set_xlim(0, 22.0)
    ax1.set_title("A. 100M & 200M Progressive Training (BCIROPT1 v2 0-Bit Resume)")
    ax1.legend(loc="upper right", fontsize=7.9, frameon=True, framealpha=0.92)
    ax1.text(
        0.98, 0.43,
        "Matched-Token T=512 Controls:\n"
        "• 100M (6.1K tok): Arch7d PPL 18.95 vs GQA 40.76 (-0.77 nats)\n"
        "• 200M (3.1K tok): Arch7d PPL 51.39 vs GQA 2071.5 (-3.70 nats)",
        transform=ax1.transAxes, ha="right", va="center", fontsize=7.6,
        bbox=dict(boxstyle="round,pad=0.32", fc="#F4F8FD", ec=C_BLUE, lw=0.9),
    )

    # Panel B: Deployment Qualification (FP32 vs BCIRQ8 v1 vs COMP-1 Raw vs COMP-1 + IWI5)
    q100 = d2["arch7d_100m"]["deployment_qual"]
    q200 = d2["arch7d_200m"]["deployment_qual"]
    cats = ["FP32\nBaseline", "BCIRQ8 v1\n(3.88x)", "COMP-1 Raw\n(~7.0x)", "COMP-1 + IWI5\n(Data-Free)"]
    y100 = [q100["fp32_test_ce"], q100["bcirq8_test_ce"], q100["comp1_ptq_raw_ce"], q100["comp1_ptq_iwi5_ce"]]
    y200 = [q200["fp32_test_ce"], q200["bcirq8_test_ce"], q200["comp1_ptq_raw_ce"], q200["comp1_ptq_iwi5_ce"]]
    x = np.arange(len(cats))
    w = 0.34
    b1 = ax2.bar(x - w / 2, y100, width=w, color=C_BLUE, label="BCIR-Arch7d-100M (56.2 MiB COMP-1)")
    b2 = ax2.bar(x + w / 2, y200, width=w, color=C_RED, label="BCIR-Arch7d-200M (114.1 MiB COMP-1)")

    for bars, col in ((b1, C_BLUE), (b2, C_RED)):
        for b in bars:
            h = b.get_height()
            ax2.text(b.get_x() + b.get_width() / 2.0, h + 0.03, f"{h:.3f}", ha="center", va="bottom", fontsize=8.2, fontweight="bold", color=col)

    ax2.annotate(
        "-0.173 free nats\n(38.5% gap cut)",
        xy=(3 - w / 2, q100["comp1_ptq_iwi5_ce"] + 0.09), xytext=(0.75, 3.22),
        arrowprops=dict(arrowstyle="->", color=C_BLUE, lw=1.2, connectionstyle="arc3,rad=-0.12"),
        fontsize=8.0, fontweight="bold", color=C_BLUE,
        bbox=dict(boxstyle="round,pad=0.25", fc="#EEF4FB", ec=C_BLUE, lw=0.8),
    )
    ax2.annotate(
        "-0.321 free nats\n(51.4% gap cut!)",
        xy=(3 + w / 2, q200["comp1_ptq_iwi5_ce"] + 0.09), xytext=(2.42, 3.57),
        arrowprops=dict(arrowstyle="->", color=C_RED, lw=1.2),
        fontsize=8.0, fontweight="bold", color=C_RED,
        bbox=dict(boxstyle="round,pad=0.25", fc="#FFF4F4", ec=C_RED, lw=0.8),
    )
    ax2.set_xticks(x)
    ax2.set_xticklabels(cats)
    ax2.set_ylabel("Untouched WikiText-2 Test CE (nats, lower = better)")
    ax2.set_ylim(2.2, 3.88)
    ax2.set_title("B. Deployment Qual: BCIRQ8 (+0.0003) & COMP-1 + IWI5")
    ax2.legend(loc="upper left", frameon=True, framealpha=0.92)

    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig3_100m_200m_training_and_comp1.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_fig4() -> None:
    d3 = read_json("stage3_extreme_extrap_64k.json")
    ft = d3["fixed_tail_horizons"]
    regs = d3["logn_regimes_64k"]
    copy_rows = read_csv("stage3_natural_copy_recall_32k.csv")

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14.0, 5.4))

    Ts = [r["horizon_T"] for r in ft]
    ppls = [r["fixed_tail_ppl"] for r in ft]
    ents = [r["mean_attn_entropy"] for r in ft]
    snorms = [r["max_gdn_state_norm"] for r in ft]

    l1, = ax1.plot(Ts, ppls, "-o", color=C_BLUE, lw=2.3, markersize=5.5, label="Fixed-Tail PPL (left)")
    ax1.axvline(512, color="#333", linestyle=":", lw=1.3)
    ax1.text(550, 5.12, "T_train = 512", fontsize=8.3, fontweight="bold", color="#333")
    ax1.set_xscale("log", base=2)
    ax1.set_xticks([64, 256, 512, 2048, 8192, 32768, 65536])
    ax1.set_xticklabels(["64", "256", "512", "2K", "8K", "32K", "64K"])
    ax1.set_xlabel("Context Horizon T (SHA-256 identical 256 target bytes)")
    ax1.set_ylabel("Fixed-Tail Perplexity (PPL)", color=C_BLUE)
    ax1.tick_params(axis="y", labelcolor=C_BLUE)
    ax1.set_ylim(4.5, 5.3)

    ax1r = ax1.twinx()
    ax1r.spines["top"].set_visible(False)
    l2, = ax1r.plot(Ts, ents, "-s", color=C_RED, lw=2.0, markersize=5, label="NoPE-MLA Entropy H (nats, right)")
    ent_ref = [5.6085 + math.log(t / 512.0) for t in Ts if t >= 512]
    l3, = ax1r.plot([t for t in Ts if t >= 512], ent_ref, "--", color=C_ORANGE, lw=1.5, label="Theory: H(512) + ln(T/512)")
    l4, = ax1r.plot(Ts, [s / 3.0 for s in snorms], "-^", color=C_TEAL, lw=1.7, alpha=0.85, label="GDN-2 ||S_t||_F / 3 (bounded, right)")
    ax1r.set_ylabel("Attention Entropy (nats) & Scaled ||S_t||_F", color=C_RED)
    ax1r.tick_params(axis="y", labelcolor=C_RED)
    ax1r.set_ylim(2.0, 12.0)

    ax1.legend([l1, l2, l3, l4], [l.get_label() for l in (l1, l2, l3, l4)], loc="lower right", fontsize=7.9, frameon=True, framealpha=0.92)
    ax1.set_title("A. BCIR-Arch7d-10M Zero-Shot Extrapolation to 64K (128x T_train)")
    ax1.text(
        80, 5.19,
        "T=512 → 64K (128x): PPL 4.766 → 4.784 (+0.0037 nats)\n"
        "Top-1 Byte Acc: 52.34% → 52.34% (exact retention!)\n"
        "128K probe: 15.9 tok/s, 64.8 MiB state, 0 NaN",
        fontsize=7.9, bbox=dict(boxstyle="round,pad=0.3", fc="#EEF4FB", ec=C_BLUE, lw=0.85),
    )

    reg_cols = {
        "Unscaled_NoPE": (C_BLUE, "-o"),
        "LogN_Sqrt_Qwen": (C_TEAL, "-s"),
        "LogN_Linear_k015": (C_ORANGE, "--^"),
        "LogN_Linear_k030": (C_RED, ":d"),
    }
    dist_labels = ["64-256", "256-512", "512-1K", "1K-2K", "2K-4K", "4K-8K", "8K-16K", "16K-32K"]
    xs = np.arange(len(dist_labels))
    for rname, (col, fmt) in reg_cols.items():
        sub = [r for r in copy_rows if r["regime"] == rname]
        ys = [100.0 * float(r["copy_acc"]) for r in sub]
        meta = next(x for x in regs if x["regime"] == rname)
        lbl = f"{rname} (64K PPL {meta['fixed_tail_64k_ppl']:.3f}, H={meta['fixed_tail_64k_entropy']:.2f})"
        ax2.plot(xs, ys, fmt, color=col, lw=1.9, markersize=5, label=lbl)

    ax2.axvline(1.5, color="#333", linestyle=":", lw=1.2)
    ax2.text(1.62, 57.0, "T_train = 512", fontsize=8.2, color="#333", fontweight="bold")
    ax2.set_xticks(xs)
    ax2.set_xticklabels(dist_labels, rotation=22)
    ax2.set_xlabel("Natural 8-Gram Copy Distance D in WikiText-2 (5,279 events)")
    ax2.set_ylabel("Continuation Copy-Recall Top-1 Accuracy (%)")
    ax2.set_ylim(55, 92)
    ax2.set_title("B. Natural 8-Gram Copy Recall & Zero-Retrain NoPE log_n Audit")
    ax2.legend(loc="upper left", fontsize=7.8, frameon=True, framealpha=0.93)

    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig4_10m_64k_extrapolation.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_fig5() -> None:
    niah_rows = read_csv("stage4_recall_cliff_256_to_64k.csv")

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14.2, 5.6))

    arm_cfg = [
        ("Arch7a_Pure_GDN2", C_TEAL, "-o", 2.4, "Arch7a_Pure_GDN2 (0 B/t KV, 0.14 MiB)"),
        ("Arch7d_RoPE_MLA", C_PURPLE, "-s", 2.4, "Arch7d_RoPE_MLA (384 B/t, H=0.12-0.29)"),
        ("Arch7d_NoPE_MLA", C_BLUE, "-^", 2.2, "Arch7d_NoPE_MLA (256 B/t, 8x < GQA)"),
        ("Arch7d_NoPE_LogN_Lin_k050", "#5DA5DA", "--^", 1.7, "Arch7d_NoPE + LogN_k050 (H 5.2→1.5)"),
        ("GQA_Full_RoPE_NTK500k", C_ORANGE, "-d", 2.0, "GQA_Full + NTK500k (2048 B/t, ≤16K)"),
        ("GQA_Full_RoPE10k", C_RED, "-v", 2.2, "GQA_Full_RoPE10k (2048 B/t, ≤16K)"),
    ]

    for arm, col, fmt, lw, lbl in arm_cfg:
        sub = sorted([r for r in niah_rows if r["arm"] == arm], key=lambda r: int(r["horizon_T"]))
        ts = [int(r["horizon_T"]) for r in sub]
        rec = [100.0 * float(r["niah_exact_recall"]) for r in sub]
        ces = [float(r["niah_target_ce"]) for r in sub]
        ax1.plot(ts, rec, fmt, color=col, lw=lw, markersize=5.8, label=lbl)
        ax2.plot(ts, ces, fmt, color=col, lw=lw, markersize=5.5, label=arm)

    for ax in (ax1, ax2):
        ax.axvline(512, color="#222", linestyle=":", lw=1.3)
        ax.set_xscale("log", base=2)
        ax.set_xticks([256, 512, 1024, 2048, 4096, 8192, 16384, 32768, 65536])
        ax.set_xticklabels(["256", "512", "1K", "2K", "4K", "8K", "16K", "32K", "64K"])
        ax.set_xlabel("Context Horizon T (T_train = 512; up to 128x extrapolation)")

    ax1.axhline(80.0, color="#666", linestyle="--", lw=0.9, alpha=0.7)
    ax1.axhline(50.0, color="#666", linestyle=":", lw=0.9, alpha=0.7)
    ax1.axhline(6.25, color="#999", linestyle="-.", lw=0.9, alpha=0.8)
    ax1.text(262, 75.5, "80% retention", fontsize=7.6, color="#555")
    ax1.text(262, 51.8, "50% retention", fontsize=7.6, color="#555")
    ax1.text(262, 8.2, "6.25% chance", fontsize=7.6, color="#777")
    ax1.text(545, 102.5, "T_train=512", fontsize=8.2, fontweight="bold", color="#222")
    ax1.set_ylabel("Single-Needle Exact Recall (%)")
    ax1.set_ylim(-4, 109)
    ax1.set_title("A. Empirical Recall-Retention Cliff Across 6 Architectures (256 → 64K)")
    ax1.legend(loc="upper right", fontsize=7.7, frameon=True, framealpha=0.93)
    ax1.annotate(
        "GQA_Full O(T²) prefill wall\n(41s/probe @16K, >750s @64K)",
        xy=(16384, 0.5), xytext=(11500, 38.0),
        arrowprops=dict(arrowstyle="->", color=C_RED, lw=1.1),
        fontsize=7.5, color=C_RED,
        bbox=dict(boxstyle="round,pad=0.25", fc="#FFF4F4", ec=C_RED, lw=0.8),
    )

    ax2.axhline(math.log(16.0), color="#666", linestyle="--", lw=1.0, alpha=0.75)
    ax2.text(262, math.log(16.0) + 0.12, "Uniform 16-class CE = ln(16) = 2.77", fontsize=7.8, color="#555")
    ax2.text(545, 5.75, "T_train=512", fontsize=8.2, fontweight="bold", color="#222")
    ax2.set_ylabel("Target Cross-Entropy Loss (nats, lower = better)")
    ax2.set_ylim(0, 6.2)
    ax2.set_title("B. Target Cross-Entropy Degradation & RoPE Mode-Collapse Audit")
    ax2.text(
        0.985, 0.035,
        "Measured Horizons (T_≥80% / T_≥50%):\n"
        "• Pure_GDN2 :  4K (8x) /  8K (16x) [0.14MiB]\n"
        "• RoPE_MLA  :  2K (4x) /  4K  (8x) [94%@4x]\n"
        "• NoPE_MLA  :  1K (2x) /  2K  (4x) [8x<GQA]\n"
        "• NTK500k   :   —      /  1K  (2x)\n"
        "• GQA_10k   : 512 (1x) / 512  (1x) [0%@4x]",
        transform=ax2.transAxes, ha="right", va="bottom",
        fontsize=7.3, family="monospace",
        bbox=dict(boxstyle="round,pad=0.32", fc="#F7F8FA", ec="#555", lw=0.9),
    )

    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig5_recall_horizon_cliff_64k.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_fig6() -> None:
    rows = read_csv("stage5_100m_200m_decode_128k.csv")

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14.0, 5.4))

    series_cfg = [
        ("BCIR_Arch7d_100M", C_BLUE, "-o", "BCIR-Arch7d-100M (102.5M)"),
        ("GQA_Full_100M", C_ORANGE, "--s", "GQA_Full-100M (102.5M, OOM @ 128K)"),
        ("BCIR_Arch7d_200M", C_TEAL, "-^", "BCIR-Arch7d-200M (208.7M)"),
        ("GQA_Full_200M", C_RED, "--v", "GQA_Full-200M (212.7M, OOM @ 128K)"),
    ]

    for mname, col, fmt, lbl in series_cfg:
        sub_m = [r for r in rows if r["model"] == mname and r["measured"] == "True"]
        ts_m = [int(r["horizon_T"]) for r in sub_m]
        lat = [float(r["ms_per_tok"]) for r in sub_m]
        ax1.plot(ts_m, lat, fmt, color=col, lw=2.2, markersize=6, label=lbl)

        sub_all = [r for r in rows if r["model"] == mname]
        ts_a = [int(r["horizon_T"]) for r in sub_all]
        st = [float(r["state_mib"]) for r in sub_all]
        ax2.plot(ts_a, st, fmt, color=col, lw=2.2, markersize=6, label=lbl)

    for ax in (ax1, ax2):
        ax.set_xscale("log", base=2)
        ax.set_yscale("log")
        ax.set_xticks([512, 2048, 8192, 32768, 65536, 131072])
        ax.set_xticklabels(["512", "2K", "8K", "32K", "64K", "128K"])
        ax.set_xlabel("Active Streaming Context Length T (tokens)")

    ax1.set_ylabel("Bare-Metal Decode Latency (ms/token, log, lower = better)")
    ax1.set_ylim(15, 3800)
    ax1.set_title("A. 100M & 200M Bare-Metal Streaming Decode Latency (512 → 128K)")
    ax1.legend(loc="upper left", fontsize=8.2, frameon=True, framealpha=0.92)
    ax1.annotate(
        "64K Speedup:\n• 100M: 4.52x faster (309 vs 1,395 ms)\n• 200M: 4.26x faster (536 vs 2,287 ms)",
        xy=(65536, 308.66), xytext=(2200, 820),
        arrowprops=dict(arrowstyle="->", color=C_BLUE, lw=1.2),
        fontsize=8.0, fontweight="bold", color=C_BLUE,
        bbox=dict(boxstyle="round,pad=0.3", fc="#EEF4FB", ec=C_BLUE, lw=0.9),
    )

    ax2.axhline(2600.0, color=C_RED, linestyle=":", lw=1.2)
    ax2.text(600, 2850.0, "2.6 GiB Safe State Guard (7.8 GiB Host)", fontsize=8.0, color=C_RED, fontweight="bold")
    ax2.set_ylabel("Total Live Streaming State RAM (MiB, KV + Rec, log)")
    ax2.set_ylim(4, 6500)
    ax2.set_title("B. Streaming State RAM Frontier (7.8x Smaller State to 128K)")
    ax2.legend(loc="lower right", fontsize=8.2, frameon=True, framealpha=0.92)
    ax2.annotate(
        "Native 128K State:\n• Arch7d-100M: 389 MiB (7.9x < GQA)\n• Arch7d-200M: 520 MiB (7.9x < GQA)",
        xy=(131072, 520.1), xytext=(800, 750),
        arrowprops=dict(arrowstyle="->", color=C_TEAL, lw=1.2, connectionstyle="arc3,rad=0.18"),
        fontsize=8.0, fontweight="bold", color=C_TEAL,
        bbox=dict(boxstyle="round,pad=0.3", fc="#EEF9F7", ec=C_TEAL, lw=0.9),
    )

    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig6_100m_200m_decode_128k.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def write_manifest() -> None:
    files = []
    for sub in ("Makefile", ".gitignore", "README.md"):
        p = STUDY_DIR / sub
        if p.exists():
            files.append(p)
    for folder in ("src", "results", "figures"):
        d = STUDY_DIR / folder
        if d.exists():
            for p in sorted(d.iterdir()):
                if p.is_file() and p.name != "MANIFEST.json" and not p.name.endswith(".pyc"):
                    files.append(p)

    entries = []
    for p in sorted(set(files), key=lambda x: str(x.relative_to(STUDY_DIR))):
        raw = p.read_bytes()
        entries.append({
            "path": str(p.relative_to(STUDY_DIR)),
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        })
    manifest = {
        "study": "arch7d-100m-200m-longctx-study",
        "file_count": len(entries),
        "files": entries,
    }
    (RESULTS_DIR / "MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote MANIFEST.json ({len(entries)} files)")


def main() -> None:
    make_fig1()
    make_fig2()
    make_fig3()
    make_fig4()
    make_fig5()
    make_fig6()
    print("Generated all 6 figures at 300 DPI:")
    for p in sorted(FIG_DIR.glob("*.png")):
        print(f"  {p.name}: {p.stat().st_size / 1024:.1f} KiB")
    write_manifest()


if __name__ == "__main__":
    main()
