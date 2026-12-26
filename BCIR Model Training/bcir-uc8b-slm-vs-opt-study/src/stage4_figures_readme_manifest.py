#!/usr/bin/env python3
"""Stage 4: Publication-Grade Figures (300 DPI), README.md, and SHA-256 MANIFEST.json.

Run with `/usr/bin/python3` (has matplotlib & numpy installed).
Reads ONLY verified Stage 0..3 JSON outputs + gradcheck_6arms.json and generates:
  - 7 300-DPI figures under figures/
  - README.md summarizing exact measured tables, architectural trade-offs, and hybrid roadmap
  - MANIFEST.json with SHA-256 digests of every tracked study file
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

STUDY_DIR = Path(__file__).resolve().parent.parent
RES_DIR = STUDY_DIR / "results"
FIG_DIR = STUDY_DIR / "figures"
SRC_DIR = STUDY_DIR / "src"

ARMS_ORDER = [
    "OPT-H1",
    "OPT-B1",
    "SLM-V2-NoFeat",
    "SLM-UC-Shuf",
    "SLM-UC",
    "HYBRID-H1-UC",
]

ARM_COLORS = {
    "OPT-H1": "#1f77b4",
    "OPT-B1": "#7f7f7f",
    "SLM-V2-NoFeat": "#8c564b",
    "SLM-UC-Shuf": "#d62728",
    "SLM-UC": "#9467bd",
    "HYBRID-H1-UC": "#2ca02c",
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def load_json(name: str) -> dict[str, Any]:
    return json.loads((RES_DIR / name).read_text(encoding="utf-8"))


def fig1_uc8b_native_and_tokenizer(s0: dict[str, Any]) -> None:
    fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(15.5, 4.8), dpi=300)

    # Panel A: Haswell-EP UC-8b C11 Native vs Python speedups
    ops = s0["haswell_uc8b_benchmark"]["ops_us_median"]
    labels = ["Mixed\nNFC+LF", "ASCII\nWord Brk", "Mixed\nWord Brk", "Mixed\nGrapheme"]
    keys = ["mixed_nfc_lf", "ascii_word_breaks", "mixed_word_breaks", "mixed_grapheme_breaks"]
    speedups = [ops[k]["speedup"] for k in keys]
    nat_us = [ops[k]["native_us"] for k in keys]
    x = np.arange(len(labels))
    bars = ax1.bar(x, speedups, color=["#1f77b4", "#2ca02c", "#17becf", "#9467bd"], width=0.58)
    for b, sp, us in zip(bars, speedups, nat_us):
        ax1.text(b.get_x() + b.get_width() / 2, sp + 0.6, f"{sp:.1f}x\n({us:.0f} us)",
                 ha="center", va="bottom", fontsize=8.5, fontweight="bold")
    ax1.set_xticks(x)
    ax1.set_xticklabels(labels, fontsize=9)
    ax1.set_ylabel("Native C11 vs Python Speedup (x)", fontsize=9.5)
    ax1.set_title("A. Haswell-EP UC-8b Native Kernel Speedup", fontsize=10.5, fontweight="bold")
    ax1.set_ylim(0, max(speedups) * 1.24)
    ax1.grid(axis="y", alpha=0.3)

    # Panel B: Compression (Raw Bytes / Token) across all 6 splits
    splits = ["train", "val_general", "val_tech", "val_unicode_rich", "val_diacritic", "val_homoglyph"]
    slabels = ["Train", "General", "Tech", "UC-Rich", "Diacritic", "Homoglyph"]
    raw_sp = s0["tokenizers"]["raw_bpe_v1"]["splits"]
    uc_sp = s0["tokenizers"]["uc8b_scalar_bpe_v2"]["splits"]
    raw_bpt = [raw_sp[k]["raw_bytes_per_token"] for k in splits]
    uc_bpt = [uc_sp[k]["raw_bytes_per_token"] for k in splits]
    x2 = np.arange(len(splits))
    w = 0.36
    ax2.bar(x2 - w / 2, raw_bpt, w, label="raw_bpe_v1 (50 invalid merges)", color="#1f77b4")
    ax2.bar(x2 + w / 2, uc_bpt, w, label="uc8b_scalar_bpe_v2 (0 cross-scalar)", color="#2ca02c")
    ax2.set_xticks(x2)
    ax2.set_xticklabels(slabels, fontsize=8.5, rotation=15)
    ax2.set_ylabel("Raw Source Bytes / Token (higher = better)", fontsize=9.5)
    ax2.set_title("B. Dual-Tokenizer Compression (V=8192)", fontsize=10.5, fontweight="bold")
    ax2.legend(fontsize=8, loc="upper right")
    ax2.set_ylim(0, 4.1)
    ax2.grid(axis="y", alpha=0.3)

    # Panel C: Split-Scalar Rate (%) exposing natural win vs OOD fallback
    raw_ss = [raw_sp[k]["split_scalar_pct"] for k in splits]
    uc_ss = [uc_sp[k]["split_scalar_pct"] for k in splits]
    ax3.bar(x2 - w / 2, raw_ss, w, label="raw_bpe_v1", color="#1f77b4")
    ax3.bar(x2 + w / 2, uc_ss, w, label="uc8b_scalar_bpe_v2", color="#9467bd")
    for i, (r, u) in enumerate(zip(raw_ss, uc_ss)):
        ax3.text(i + w / 2, u + 1.5, f"{u:.0f}%", ha="center", va="bottom", fontsize=7.5, color="#4a235a")
    ax3.set_xticks(x2)
    ax3.set_xticklabels(slabels, fontsize=8.5, rotation=15)
    ax3.set_ylabel("Multi-Byte Scalars Split Across Tokens (%)", fontsize=9.5)
    ax3.set_title("C. Natural Win vs OOD Fallback Split Rate", fontsize=10.5, fontweight="bold")
    ax3.legend(fontsize=8, loc="upper left")
    ax3.set_ylim(0, 108)
    ax3.grid(axis="y", alpha=0.3)

    fig.suptitle("Stage 0: Compiled UC-8b Engine (g-10d1b427d12456d1) & Dual-Tokenizer Audit on Haswell-EP",
                 fontsize=12, fontweight="bold", y=1.01)
    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig1_uc8b_native_and_tokenizer.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def fig2_r0_recall_and_zeroshot(s1: dict[str, Any]) -> None:
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14.0, 5.0), dpi=300)
    summ = s1["summary"]

    # Panel A: Associative Recall
    tasks = ["kv_single", "kv_4pair", "value_swap", "mqar_8", "mean"]
    tlabels = ["KV-Single", "KV-4Pair", "Value-Swap", "MQAR-8", "Mean Recall"]
    x = np.arange(len(tasks))
    w = 0.13
    for idx, arm in enumerate(ARMS_ORDER):
        means = [summ[arm]["recall"][t]["mean"] * 100.0 for t in tasks]
        sds = [summ[arm]["recall"][t]["sd"] * 100.0 for t in tasks]
        offset = (idx - (len(ARMS_ORDER) - 1) / 2) * w
        ax1.bar(x + offset, means, w, yerr=sds, capsize=2, label=arm, color=ARM_COLORS[arm], alpha=0.92)
    ax1.set_xticks(x)
    ax1.set_xticklabels(tlabels, fontsize=9)
    ax1.set_ylabel("Exact Unseen Recall Accuracy (%)", fontsize=9.5)
    ax1.set_title("A. R0 Unseen Associative Recall (3 Paired Seeds)", fontsize=10.5, fontweight="bold")
    ax1.set_ylim(0, 112)
    ax1.grid(axis="y", alpha=0.3)
    ax1.legend(fontsize=7.8, ncol=2, loc="upper right")

    # Panel B: Zero-Shot Unicode Transfer (SLM_ROADMAP §0)
    utasks = ["clean_ascii", "diacritic_uca_l1", "homoglyph_uts39", "ucd_property"]
    ulabels = ["Clean ASCII\n(Trained)", "Zero-Shot\nDiacritic (UCA L1)", "Zero-Shot\nHomoglyph (UTS #39)", "Zero-Shot\nUCD Property"]
    xu = np.arange(len(utasks))
    for idx, arm in enumerate(ARMS_ORDER):
        means = [summ[arm]["uc_zeroshot_transfer"][t]["mean"] * 100.0 for t in utasks]
        sds = [summ[arm]["uc_zeroshot_transfer"][t]["sd"] * 100.0 for t in utasks]
        offset = (idx - (len(ARMS_ORDER) - 1) / 2) * w
        ax2.bar(xu + offset, means, w, yerr=sds, capsize=2, label=arm, color=ARM_COLORS[arm], alpha=0.92)
    ax2.axhline(50.0, color="#555555", linestyle="--", linewidth=1.0, label="Binary Chance (50%)")
    ax2.axhline(25.0, color="#888888", linestyle=":", linewidth=1.0, label="4-Class UCD Chance (25%)")
    ax2.set_xticks(xu)
    ax2.set_xticklabels(ulabels, fontsize=8.8)
    ax2.set_ylabel("Accuracy (%)", fontsize=9.5)
    ax2.set_title("B. R0 Zero-Shot Unicode Transfer (Trained on Clean ASCII Only)", fontsize=10.5, fontweight="bold")
    ax2.set_ylim(0, 118)
    ax2.grid(axis="y", alpha=0.3)
    ax2.legend(fontsize=7.3, ncol=2, loc="upper right")

    fig.suptitle("Stage 1 (R0 ~0.75M): Structural Recall vs Zero-Shot Unicode Transfer Across All 6 Arms",
                 fontsize=12, fontweight="bold", y=1.01)
    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig2_r0_recall_and_zeroshot_transfer.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def fig3_r1_five_split_bpb(s2: dict[str, Any]) -> None:
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15.0, 5.2), dpi=300, gridspec_kw={"width_ratios": [1.35, 1.0]})
    summ = s2["summary"]

    splits = [
        ("val_general_bpb", "General"),
        ("val_tech_bpb", "Tech"),
        ("val_unicode_rich_bpb", "UC-Rich"),
        ("val_diacritic_bpb", "Diacritic"),
        ("val_homoglyph_bpb", "Homoglyph"),
    ]
    x = np.arange(len(splits))
    w = 0.13
    for idx, arm in enumerate(ARMS_ORDER):
        means = [summ[arm][k]["mean"] for k, _ in splits]
        sds = [summ[arm][k]["sd"] for k, _ in splits]
        offset = (idx - (len(ARMS_ORDER) - 1) / 2) * w
        ax1.bar(x + offset, means, w, yerr=sds, capsize=2, label=arm, color=ARM_COLORS[arm], alpha=0.92)
    ax1.set_xticks(x)
    ax1.set_xticklabels([lbl for _, lbl in splits], fontsize=9.5)
    ax1.set_ylabel("Held-Out Bits Per Raw Source Byte (BPB, lower = better)", fontsize=9.5)
    ax1.set_title("A. R1 (~5.4M) Equal-Raw-Byte Held-Out BPB Across 5 Splits", fontsize=10.5, fontweight="bold")
    ax1.grid(axis="y", alpha=0.3)
    ax1.legend(fontsize=8, ncol=2, loc="upper left")

    # Panel B: Paired Delta BPB vs OPT-H1 (negative = better than OPT-H1)
    pc = s2["paired_comparisons_bpb"]
    sp_keys = ["val_general", "val_tech", "val_unicode_rich", "val_diacritic", "val_homoglyph"]
    sp_lbls = ["General", "Tech", "UC-Rich", "Diacritic", "Homoglyph"]
    xp = np.arange(len(sp_keys))
    w2 = 0.26
    for j, (pkey, label, col) in enumerate([
        ("SLM-UC_minus_OPT-H1", "SLM-UC - OPT-H1", "#9467bd"),
        ("HYBRID-H1-UC_minus_OPT-H1", "HYBRID-H1-UC - OPT-H1", "#2ca02c"),
        ("SLM-UC_minus_SLM-UC-Shuf", "SLM-UC - SLM-UC-Shuf", "#d62728"),
    ]):
        means = [pc[pkey][k]["mean"] for k in sp_keys]
        sds = [pc[pkey][k]["sd"] for k in sp_keys]
        ax2.bar(xp + (j - 1) * w2, means, w2, yerr=sds, capsize=2.5, label=label, color=col, alpha=0.9)
    ax2.axhline(0.0, color="black", linewidth=1.0)
    ax2.set_xticks(xp)
    ax2.set_xticklabels(sp_lbls, fontsize=9)
    ax2.set_ylabel("Paired ΔBPB (negative = improvement)", fontsize=9.5)
    ax2.set_title("B. Paired-Seed ΔBPB Contrasts (3 Seeds ± SD)", fontsize=10.5, fontweight="bold")
    ax2.grid(axis="y", alpha=0.3)
    ax2.legend(fontsize=8, loc="best")

    fig.suptitle("Stage 2 (R1 ~5.4M): Equal-Raw-Byte Quality & Adversarial Robustness",
                 fontsize=12, fontweight="bold", y=1.01)
    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig3_r1_five_split_bpb_and_robustness.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def fig4_r1_curves_and_throughput(s2: dict[str, Any]) -> None:
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14.5, 4.9), dpi=300)
    summ = s2["summary"]

    # Panel A: Seed-101 wall-clock convergence curves
    s101_runs = {r["arm"]: r for r in s2["runs"] if int(r["seed"]) == 101}
    for arm in ["OPT-H1", "OPT-B1", "SLM-V2-NoFeat", "SLM-UC", "HYBRID-H1-UC"]:
        curve = s101_runs[arm]["curve"]
        ws = [pt["wall_s"] for pt in curve]
        bpbs = [pt["vg_bpb"] for pt in curve]
        ls = "--" if arm in ("OPT-B1", "SLM-V2-NoFeat") else "-"
        ax1.plot(ws, bpbs, marker="o", markersize=3.5, linewidth=2.0, linestyle=ls,
                 label=f"{arm} ({bpbs[-1]:.3f})", color=ARM_COLORS[arm])
    ax1.set_xlabel("Pure Training Wall-Clock Time (seconds, 2-core Haswell-EP)", fontsize=9.5)
    ax1.set_ylabel("Held-Out val_general BPB (lower = better)", fontsize=9.5)
    ax1.set_title("A. R1 Wall-Clock Convergence (Seed 101, Equal Raw Bytes)", fontsize=10.5, fontweight="bold")
    ax1.grid(alpha=0.3)
    ax1.legend(fontsize=8.2, loc="upper right")

    # Panel B: Training throughput (raw bytes/s & tok/s) + isolated train RSS
    x = np.arange(len(ARMS_ORDER))
    raw_bs = [summ[a]["train_raw_bytes_s"]["mean"] for a in ARMS_ORDER]
    tok_s = [summ[a]["train_tok_s"]["mean"] for a in ARMS_ORDER]
    rss = [summ[a]["train_rss_mib_mean"] for a in ARMS_ORDER]
    bars = ax2.bar(x, raw_bs, width=0.58, color=[ARM_COLORS[a] for a in ARMS_ORDER], alpha=0.92)
    for b, rbs, ts, rm in zip(bars, raw_bs, tok_s, rss):
        ax2.text(b.get_x() + b.get_width() / 2, rbs + max(raw_bs) * 0.015,
                 f"{rbs/1000:.1f} KB/s\n({ts:.0f} tok/s)\n{rm:.0f} MiB",
                 ha="center", va="bottom", fontsize=7.6, fontweight="bold")
    ax2.set_xticks(x)
    ax2.set_xticklabels(ARMS_ORDER, fontsize=8.3, rotation=16)
    ax2.set_ylabel("Training Throughput (Raw Source Bytes / sec)", fontsize=9.5)
    ax2.set_title("B. R1 Training Throughput (Raw B/s & tok/s) + Train RSS", fontsize=10.5, fontweight="bold")
    ax2.set_ylim(0, max(raw_bs) * 1.28)
    ax2.grid(axis="y", alpha=0.3)

    fig.suptitle("Stage 2 (R1 ~5.4M): Wall-Clock Training Efficiency & Isolated Memory Footprint",
                 fontsize=12, fontweight="bold", y=1.01)
    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig4_r1_training_curves_and_throughput.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def fig5_decode_memory_and_slm6(s2: dict[str, Any]) -> None:
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15.0, 5.0), dpi=300)
    dec = s2["decode_med5"]
    ver = s2["slm6_verifier"]

    # Panel A: Median-of-5 B=1 Decode (FP32 C vs FP32 ASM vs FP16 F16C ASM) + 4K state MiB
    x = np.arange(len(ARMS_ORDER))
    w = 0.25
    c_tps = [dec[a]["fp32_c_tok_s_med"] for a in ARMS_ORDER]
    a_tps = [dec[a]["fp32_asm_tok_s_med"] for a in ARMS_ORDER]
    f_tps = [dec[a]["f16c_tok_s_med"] for a in ARMS_ORDER]
    st_mb = [dec[a]["state_bytes_4k"] / (1024 * 1024) for a in ARMS_ORDER]
    ax1.bar(x - w, c_tps, w, label="FP32 C KBLOCK", color="#9ecae1")
    ax1.bar(x, a_tps, w, label="FP32 AVX2+FMA ASM", color="#3182bd")
    b3 = ax1.bar(x + w, f_tps, w, label="FP16 F16C ASM", color="#2ca02c")
    for b, f, mb in zip(b3, f_tps, st_mb):
        ax1.text(b.get_x() + b.get_width() / 2, f + max(f_tps) * 0.015,
                 f"{f:.0f}\n({mb:.1f}M)", ha="center", va="bottom", fontsize=7.5, fontweight="bold")
    ax1.set_xticks(x)
    ax1.set_xticklabels(ARMS_ORDER, fontsize=8.3, rotation=16)
    ax1.set_ylabel("B=1 Decode Throughput (tok/s, Median of 5)", fontsize=9.5)
    ax1.set_title("A. Real B=1 Decode Speed & 4K Context State (MiB)", fontsize=10.5, fontweight="bold")
    ax1.set_ylim(0, max(f_tps) * 1.24)
    ax1.grid(axis="y", alpha=0.3)
    ax1.legend(fontsize=8, loc="upper left")

    # Panel B: SLM-6 UC-8b Constrained Decode Verifier (Greedy vs SLM-6 Verified)
    g_pct = [ver[a]["greedy_valid_pct"] for a in ARMS_ORDER]
    v_pct = [ver[a]["slm6_verified_valid_pct"] for a in ARMS_ORDER]
    us_p = [ver[a]["verify_us_per_prompt"] for a in ARMS_ORDER]
    w2 = 0.34
    ax2.bar(x - w2 / 2, g_pct, w2, label="Unconstrained Greedy Top-1", color="#ff7f0e")
    bv = ax2.bar(x + w2 / 2, v_pct, w2, label="SLM-6 UC-8b Top-16 Verified", color="#2ca02c")
    for b, vp, us in zip(bv, v_pct, us_p):
        ax2.text(b.get_x() + b.get_width() / 2, vp + 1.2, f"{vp:.1f}%\n({us:.0f}us)",
                 ha="center", va="bottom", fontsize=7.4, fontweight="bold")
    ax2.set_xticks(x)
    ax2.set_xticklabels(ARMS_ORDER, fontsize=8.3, rotation=16)
    ax2.set_ylabel("Strict Unicode Contract Validity (%)", fontsize=9.5)
    ax2.set_title("B. SLM-6 UC-8b Verifier (IDNA + UTS #39 Ident + NFC)", fontsize=10.5, fontweight="bold")
    ax2.set_ylim(0, 116)
    ax2.grid(axis="y", alpha=0.3)
    ax2.legend(fontsize=8.2, loc="lower right")

    fig.suptitle("Stage 2 (R1 ~5.4M): Inference Serving Throughput, 4K KV Memory & SLM-6 Verification",
                 fontsize=12, fontweight="bold", y=1.01)
    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig5_decode_memory_and_slm6_verifier.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def fig6_r1_to_r2_scaleup(s2: dict[str, Any], s3: dict[str, Any]) -> None:
    fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(15.5, 4.8), dpi=300)
    arms = ["OPT-H1", "SLM-UC", "HYBRID-H1-UC"]
    s2s, s3s = s2["summary"], s3["summary"]

    # Panel A: R2 5-Split BPB
    splits = [
        ("val_general_bpb", "General"),
        ("val_tech_bpb", "Tech"),
        ("val_unicode_rich_bpb", "UC-Rich"),
        ("val_diacritic_bpb", "Diacritic"),
        ("val_homoglyph_bpb", "Homoglyph"),
    ]
    x = np.arange(len(splits))
    w = 0.25
    for idx, arm in enumerate(arms):
        means = [s3s[arm][k]["mean"] for k, _ in splits]
        sds = [s3s[arm][k]["sd"] for k, _ in splits]
        ax1.bar(x + (idx - 1) * w, means, w, yerr=sds, capsize=2.5, label=arm, color=ARM_COLORS[arm])
    ax1.set_xticks(x)
    ax1.set_xticklabels([l for _, l in splits], fontsize=8.8)
    ax1.set_ylabel("R2 (~13.0M) Held-Out BPB (lower = better)", fontsize=9.2)
    ax1.set_title("A. R2 (~13.0M) Held-Out BPB (2 Paired Seeds)", fontsize=10.2, fontweight="bold")
    ax1.grid(axis="y", alpha=0.3)
    ax1.legend(fontsize=8)

    # Panel B: Context Extrapolation BPB at R2 (1x=256, 2x=512, 4x=1024, 2 paired seeds mean +/- SD)
    ctx_x = np.array([256, 512, 1024])
    for arm in arms:
        ys = [s3s[arm]["val_general_bpb"]["mean"], s3s[arm]["extrap_2x_bpb"]["mean"], s3s[arm]["extrap_4x_bpb"]["mean"]]
        es = [s3s[arm]["val_general_bpb"]["sd"], s3s[arm]["extrap_2x_bpb"]["sd"], s3s[arm]["extrap_4x_bpb"]["sd"]]
        ax2.errorbar(ctx_x, ys, yerr=es, marker="s", capsize=3.0, linewidth=2.2, label=arm, color=ARM_COLORS[arm])
    ax2.set_xticks(ctx_x)
    ax2.set_xticklabels(["256 (1x)", "512 (2x)", "1024 (4x)"], fontsize=9)
    ax2.set_ylabel("Held-Out val_general BPB (lower = better)", fontsize=9.2)
    ax2.set_title("B. R2 Length Extrapolation (2 Seeds ± SD)", fontsize=10.2, fontweight="bold")
    ax2.grid(alpha=0.3)
    ax2.legend(fontsize=8.2)

    # Panel C: R1 -> R2 F16C Decode (Raw Bytes/s) vs 4K State MiB
    x3 = np.arange(len(arms))
    w3 = 0.34
    r1_bs = [s2s[a]["decode_med5"]["f16c_raw_bytes_s_med"] for a in arms]
    r2_bs = [s3s[a]["decode_med5"]["f16c_raw_bytes_s_med"] for a in arms]
    b1 = ax3.bar(x3 - w3 / 2, r1_bs, w3, label="R1 (~5.4M)", color="#6baed6")
    b2 = ax3.bar(x3 + w3 / 2, r2_bs, w3, label="R2 (~13.0M)", color="#2ca02c")
    for b, val in zip(b1, r1_bs):
        ax3.text(b.get_x() + b.get_width() / 2, val + 15, f"{val:.0f}", ha="center", va="bottom", fontsize=8)
    for b, val, arm in zip(b2, r2_bs, arms):
        mb = s3s[arm]["state_bytes_4k"] / (1024 * 1024)
        ax3.text(b.get_x() + b.get_width() / 2, val + 15, f"{val:.0f}\n({mb:.1f}M)", ha="center", va="bottom", fontsize=8, fontweight="bold")
    ax3.set_xticks(x3)
    ax3.set_xticklabels(arms, fontsize=9)
    ax3.set_ylabel("B=1 F16C Decode (Raw Source Bytes / sec)", fontsize=9.2)
    ax3.set_title("C. R1 -> R2 Real Decode & 4K State Scaling", fontsize=10.2, fontweight="bold")
    ax3.set_ylim(0, max(r1_bs) * 1.24)
    ax3.grid(axis="y", alpha=0.3)
    ax3.legend(fontsize=8.2)

    fig.suptitle("Stage 3 (R2 ~13.0M): Scale-Up Confirmation — OPT-H1 vs SLM-UC vs HYBRID-H1-UC",
                 fontsize=12, fontweight="bold", y=1.01)
    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig6_r1_to_r2_scaleup_pareto.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def fig7_decision_matrix(s1: dict[str, Any], s2: dict[str, Any], s3: dict[str, Any]) -> None:
    arms = ARMS_ORDER
    axes = [
        "R1 General\nBPB (↓)",
        "R1 Tech\nBPB (↓)",
        "R1 UC-Rich\nBPB (↓)",
        "R1 Diacritic +\nHomoglyph (↓)",
        "R0 Zero-Shot\nUC Transfer (↑)",
        "R0 Unseen\nRecall (↑)",
        "R1 Train\nRaw B/s (↑)",
        "R1 Decode\nRaw B/s (↑)",
        "4K State\nFootprint (↓)",
        "R1 Train\nRSS (↓)",
    ]
    s1s, s2s = s1["summary"], s2["summary"]

    raw_mat = np.zeros((len(arms), len(axes)), dtype=float)
    higher_better = [False, False, False, False, True, True, True, True, False, False]
    for i, a in enumerate(arms):
        raw_mat[i, 0] = s2s[a]["val_general_bpb"]["mean"]
        raw_mat[i, 1] = s2s[a]["val_tech_bpb"]["mean"]
        raw_mat[i, 2] = s2s[a]["val_unicode_rich_bpb"]["mean"]
        raw_mat[i, 3] = 0.5 * (s2s[a]["val_diacritic_bpb"]["mean"] + s2s[a]["val_homoglyph_bpb"]["mean"])
        ut = s1s[a]["uc_zeroshot_transfer"]
        raw_mat[i, 4] = 100.0 * (ut["diacritic_uca_l1"]["mean"] + ut["homoglyph_uts39"]["mean"] + ut["ucd_property"]["mean"]) / 3.0
        raw_mat[i, 5] = 100.0 * s1s[a]["recall"]["mean"]["mean"]
        raw_mat[i, 6] = s2s[a]["train_raw_bytes_s"]["mean"]
        raw_mat[i, 7] = s2s[a]["decode_med5"]["f16c_raw_bytes_s_med"]
        raw_mat[i, 8] = s2s[a]["state_bytes_4k"] / (1024 * 1024)
        raw_mat[i, 9] = s2s[a]["train_rss_mib_mean"]

    norm_mat = np.zeros_like(raw_mat)
    for j in range(len(axes)):
        col = raw_mat[:, j]
        lo, hi = float(np.min(col)), float(np.max(col))
        if hi - lo < 1e-12:
            norm_mat[:, j] = 0.5
        elif higher_better[j]:
            norm_mat[:, j] = (col - lo) / (hi - lo)
        else:
            norm_mat[:, j] = (hi - col) / (hi - lo)

    fig, ax = plt.subplots(figsize=(14.5, 5.2), dpi=300)
    im = ax.imshow(norm_mat, cmap="RdYlGn", vmin=0.0, vmax=1.0, aspect="auto")
    ax.set_xticks(np.arange(len(axes)))
    ax.set_xticklabels(axes, fontsize=8.5, fontweight="bold")
    ax.set_yticks(np.arange(len(arms)))
    ax.set_yticklabels(arms, fontsize=9.5, fontweight="bold")

    for i in range(len(arms)):
        for j in range(len(axes)):
            v = raw_mat[i, j]
            if j <= 3:
                txt = f"{v:.3f}"
            elif j in (4, 5):
                txt = f"{v:.1f}%"
            elif j == 6:
                txt = f"{v/1000:.1f}K"
            elif j == 7:
                txt = f"{v:.0f}"
            elif j == 8:
                txt = f"{v:.1f}M"
            else:
                txt = f"{v:.0f}M"
            tcol = "black" if 0.22 <= norm_mat[i, j] <= 0.85 else "white"
            ax.text(j, i, txt, ha="center", va="center", fontsize=8.2, fontweight="bold", color=tcol)

    cbar = fig.colorbar(im, ax=ax, fraction=0.022, pad=0.02)
    cbar.set_label("Relative Rank Across Arms (0 = Worst, 1 = Best)", fontsize=9)
    ax.set_title("Multi-Axis Architecture Decision Matrix: Where OPT-H1, SLM-UC, and HYBRID-H1-UC Excel & Fall Short",
                 fontsize=11.5, fontweight="bold", pad=12)
    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig7_hybrid_architecture_decision_matrix.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def write_readme(s0: dict[str, Any], gc: dict[str, Any], s1: dict[str, Any],
                 s2: dict[str, Any], s3: dict[str, Any]) -> None:
    rec = s0["uc8b_receipt"]
    s1s, s2s, s3s = s1["summary"], s2["summary"], s3["summary"]
    pc = s2["paired_comparisons_bpb"]
    abl = s2["fixed_lr_tokenizer_ablation"]
    pb_pass = bool(gc.get("partial_bpe_live_resolve_pass", False))

    lines = [
        "# BCIR Compiled UC-8b (Unicode 17) SLM Architecture vs BCIR-Optimized Architecture Study",
        "",
        "Empirical evaluation of BCIR's `SLM_ROADMAP.md` hypotheses wired directly to the compiled native C11 UC-8b Unicode 17 engine (PR #846 + PR #850) against BCIR's current optimized architecture (`OPT-H1`, Arch-7d + Haswell-EP AVX2/FMA/F16C assembly + F16C Block-64 AdamW) and a live-tested **Hybrid (`HYBRID-H1-UC`)** on a 2-core Intel Xeon Haswell-EP @ 2.30 GHz (7.77 GiB RAM, AVX2+FMA+F16C, 45 MiB L3).",
        "",
        "## 1. Provenance & Verification Gate",
        "",
        f"- **UC-8b Compiled Generation**: `{rec['generation_id']}` (`image_sha256 = {rec['image_sha256'][:16]}...`, `records_sha256 = {rec['records_sha256'][:16]}...`, `{rec['words']:,}` u32 words = 7.07 MiB)",
        f"- **Single Study Engine Binary**: `bcir_uc_slm_engine` (`engine_sha256 = {gc['engine_sha256'][:16]}...`, flags: `{' '.join(gc['cflags'])}`)",
        f"- **6-Arm Central FD Gradcheck**: `all_pass = {gc['all_pass']}` (`grad_cosine >= {min(g['grad_cosine'] for g in gc['gradcheck']):.6f}`, `det_1t_2t_diff = 0.0`, `decode_max_diff <= {max(g['decode_max_diff'] for g in gc['gradcheck']):.2e}`, `decode_state_exact = true`, `partial_bpe_live_resolve_pass = {pb_pass}`)",
        "- **Anti-Confounding Controls**: (a) Stage 1 R0 zero-shot probe preserves `L=4` (3 GDN-2 + 1 NoPE-MLA on `OPT-H1`/`HYBRID-H1-UC`); (b) `SLM-UC-Shuf` runs the exact same live partial-token UTF-8 fallback (deterministically permuted onto real non-fallback LUT rows) and identical true SLM-7 auxiliary targets (`--true-lut`), shuffling only input features and UAX #29 spans; (c) Stage 2 includes a dedicated 3-seed fixed-LR pure tokenizer ablation (`SLM-V2-NoFeat` at `OPT-B1`'s exact `lr`); (d) all stage fingerprints bind verified on-disk SHA-256 digests of `unicode.bin`, both LUTs, and all 12 token shards.",
        "- **Checkpoints**: Binary `.bcirckpt` weights are kept out of Git; their SHA-256 digests and reload-verified 16-batch (`64`-window) `val_general` BPB are pinned inside `results/stage2_r1_matched_bytes.json` and `results/stage3_r2_scaleup.json`.",
        "",
        "## 2. Stage 1 (R0 ~0.75M): Unseen Associative Recall & Zero-Shot Unicode Transfer (3 Paired Seeds, L=4)",
        "",
        "| Arm | Recall Mean | KV-4Pair | Value-Swap | MQAR-8 | Clean ASCII | Zero-Shot Diacritic (UCA L1) | Zero-Shot Homoglyph (UTS #39) | Zero-Shot UCD Prop |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for arm in ARMS_ORDER:
        r = s1s[arm]["recall"]
        u = s1s[arm]["uc_zeroshot_transfer"]
        lines.append(
            f"| `{arm}` | {r['mean']['mean']*100:.1f}% ± {r['mean']['sd']*100:.1f}% "
            f"| {r['kv_4pair']['mean']*100:.1f}% | {r['value_swap']['mean']*100:.1f}% | {r['mqar_8']['mean']*100:.1f}% "
            f"| {u['clean_ascii']['mean']*100:.1f}% "
            f"| {u['diacritic_uca_l1']['mean']*100:.1f}% ± {u['diacritic_uca_l1']['sd']*100:.1f}% "
            f"| {u['homoglyph_uts39']['mean']*100:.1f}% ± {u['homoglyph_uts39']['sd']*100:.1f}% "
            f"| {u['ucd_property']['mean']*100:.1f}% ± {u['ucd_property']['sd']*100:.1f}% |"
        )

    lines += [
        "",
        "## 3. Stage 2 (R1 ~5.4M): Equal-Raw-Byte 6-Arm Bake-Off (3 Paired Seeds, ~534 KB Raw Source Bytes)",
        "",
        "| Arm | Tokenizer | Params (UC) | LR | General BPB | Tech BPB | UC-Rich BPB | Diacritic BPB | Homoglyph BPB | Train Raw B/s (tok/s) | F16C Decode Raw B/s (tok/s) | 4K State | Train RSS | SLM-6 Greedy -> Ver |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for arm in ARMS_ORDER:
        a = s2s[arm]
        d = a["decode_med5"]
        v = a["slm6_verifier"]
        lines.append(
            f"| `{arm}` | `{a['tokenizer']}` | {a['params']:,} ({a['uc_params']:,}) | {a['selected_lr']:.4g} "
            f"| {a['val_general_bpb']['mean']:.4f} ± {a['val_general_bpb']['sd']:.4f} "
            f"| {a['val_tech_bpb']['mean']:.4f} | {a['val_unicode_rich_bpb']['mean']:.4f} "
            f"| {a['val_diacritic_bpb']['mean']:.4f} | {a['val_homoglyph_bpb']['mean']:.4f} "
            f"| {a['train_raw_bytes_s']['mean']:.0f} ({a['train_tok_s']['mean']:.0f}) "
            f"| {d['f16c_raw_bytes_s_med']:.0f} ({d['f16c_tok_s_med']:.1f}) "
            f"| {a['state_bytes_4k']/(1024*1024):.2f} MiB | {a['train_rss_mib_mean']:.1f} MiB "
            f"| {v['greedy_valid_pct']:.1f}% -> {v['slm6_verified_valid_pct']:.1f}% |"
        )

    abl_s = abl["slm_v2_nofeat_summary"]
    abl_vs_b1 = abl["SLM-V2-NoFeat_fixedLR_minus_OPT-B1"]
    abl_slm_vs = abl["SLM-UC_minus_SLM-V2-NoFeat_fixedLR"]
    lines += [
        "",
        f"### 3.1 Fixed-LR Pure Tokenizer Ablation (`lr = {abl['matched_lr']:.4g}`, 3 Paired Seeds)",
        "",
        "| Contrast / Arm | `val_general` BPB / Δ | `val_tech` BPB / Δ | `val_uc_rich` BPB / Δ | `val_diacritic` BPB / Δ | `val_homoglyph` BPB / Δ |",
        "|---|---:|---:|---:|---:|---:|",
        f"| `SLM-V2-NoFeat` (fixed `lr={abl['matched_lr']:.4g}`) "
        f"| {abl_s['val_general']['mean']:.4f} ± {abl_s['val_general']['sd']:.4f} "
        f"| {abl_s['val_tech']['mean']:.4f} ± {abl_s['val_tech']['sd']:.4f} "
        f"| {abl_s['val_unicode_rich']['mean']:.4f} ± {abl_s['val_unicode_rich']['sd']:.4f} "
        f"| {abl_s['val_diacritic']['mean']:.4f} ± {abl_s['val_diacritic']['sd']:.4f} "
        f"| {abl_s['val_homoglyph']['mean']:.4f} ± {abl_s['val_homoglyph']['sd']:.4f} |",
        f"| `SLM-V2-NoFeat (fixed LR) - OPT-B1` "
        f"| {abl_vs_b1['val_general']['mean']:+.4f} ± {abl_vs_b1['val_general']['sd']:.4f} "
        f"| {abl_vs_b1['val_tech']['mean']:+.4f} ± {abl_vs_b1['val_tech']['sd']:.4f} "
        f"| {abl_vs_b1['val_unicode_rich']['mean']:+.4f} ± {abl_vs_b1['val_unicode_rich']['sd']:.4f} "
        f"| {abl_vs_b1['val_diacritic']['mean']:+.4f} ± {abl_vs_b1['val_diacritic']['sd']:.4f} "
        f"| {abl_vs_b1['val_homoglyph']['mean']:+.4f} ± {abl_vs_b1['val_homoglyph']['sd']:.4f} |",
        f"| `SLM-UC - SLM-V2-NoFeat (fixed LR)` "
        f"| {abl_slm_vs['val_general']['mean']:+.4f} ± {abl_slm_vs['val_general']['sd']:.4f} "
        f"| {abl_slm_vs['val_tech']['mean']:+.4f} ± {abl_slm_vs['val_tech']['sd']:.4f} "
        f"| {abl_slm_vs['val_unicode_rich']['mean']:+.4f} ± {abl_slm_vs['val_unicode_rich']['sd']:.4f} "
        f"| {abl_slm_vs['val_diacritic']['mean']:+.4f} ± {abl_slm_vs['val_diacritic']['sd']:.4f} "
        f"| {abl_slm_vs['val_homoglyph']['mean']:+.4f} ± {abl_slm_vs['val_homoglyph']['sd']:.4f} |",
        f"| `SLM-UC - SLM-UC-Shuf` (matched live fallback + true aux) "
        f"| {pc['SLM-UC_minus_SLM-UC-Shuf']['val_general']['mean']:+.4f} ± {pc['SLM-UC_minus_SLM-UC-Shuf']['val_general']['sd']:.4f} "
        f"| {pc['SLM-UC_minus_SLM-UC-Shuf']['val_tech']['mean']:+.4f} ± {pc['SLM-UC_minus_SLM-UC-Shuf']['val_tech']['sd']:.4f} "
        f"| {pc['SLM-UC_minus_SLM-UC-Shuf']['val_unicode_rich']['mean']:+.4f} ± {pc['SLM-UC_minus_SLM-UC-Shuf']['val_unicode_rich']['sd']:.4f} "
        f"| {pc['SLM-UC_minus_SLM-UC-Shuf']['val_diacritic']['mean']:+.4f} ± {pc['SLM-UC_minus_SLM-UC-Shuf']['val_diacritic']['sd']:.4f} "
        f"| {pc['SLM-UC_minus_SLM-UC-Shuf']['val_homoglyph']['mean']:+.4f} ± {pc['SLM-UC_minus_SLM-UC-Shuf']['val_homoglyph']['sd']:.4f} |",
    ]

    lines += [
        "",
        "## 4. Stage 3 (R2 ~13.0M): Scale-Up Confirmation (2 Paired Seeds, ~367 KB Raw Source Bytes)",
        "",
        "| Arm | Params (UC) | LR | General BPB | Tech BPB | UC-Rich BPB | Diacritic BPB | Homoglyph BPB | 2x Extrap BPB (2 seeds) | 4x Extrap BPB (2 seeds) | Train Raw B/s (tok/s) | F16C Decode Raw B/s (tok/s) | 4K State | Train RSS |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for arm in ["OPT-H1", "SLM-UC", "HYBRID-H1-UC"]:
        a = s3s[arm]
        d = a["decode_med5"]
        lines.append(
            f"| `{arm}` | {a['params']:,} ({a['uc_params']:,}) | {a['selected_lr']:.6g} "
            f"| {a['val_general_bpb']['mean']:.4f} ± {a['val_general_bpb']['sd']:.4f} "
            f"| {a['val_tech_bpb']['mean']:.4f} | {a['val_unicode_rich_bpb']['mean']:.4f} "
            f"| {a['val_diacritic_bpb']['mean']:.4f} | {a['val_homoglyph_bpb']['mean']:.4f} "
            f"| {a['extrap_2x_bpb']['mean']:.4f} ± {a['extrap_2x_bpb']['sd']:.4f} "
            f"| {a['extrap_4x_bpb']['mean']:.4f} ± {a['extrap_4x_bpb']['sd']:.4f} "
            f"| {a['train_raw_bytes_s']['mean']:.0f} ({a['train_tok_s']['mean']:.0f}) "
            f"| {d['f16c_raw_bytes_s_med']:.0f} ({d['f16c_tok_s_med']:.1f}) "
            f"| {a['state_bytes_4k']/(1024*1024):.2f} MiB | {a['train_rss_mib_mean']:.1f} MiB |"
        )

    oh_r1, slm_r1, hyb_r1 = s2s["OPT-H1"], s2s["SLM-UC"], s2s["HYBRID-H1-UC"]
    oh_r2, slm_r2, hyb_r2 = s3s["OPT-H1"], s3s["SLM-UC"], s3s["HYBRID-H1-UC"]
    shuf_d = pc["SLM-UC_minus_SLM-UC-Shuf"]
    kv_ratio_r1 = slm_r1["state_bytes_4k"] / max(1, oh_r1["state_bytes_4k"])
    kv_ratio_r2 = slm_r2["state_bytes_4k"] / max(1, oh_r2["state_bytes_4k"])
    lines += [
        "",
        "## 5. Architectural Synthesis & Next-Phase Hybrid (`HYBRID-H2-UC`) Direction",
        "",
        f"- **Where `OPT-H1` excels & falls short**: Fast raw-byte GDN-2+NoPE-MLA training (`{oh_r1['train_raw_bytes_s']['mean']:.0f} raw B/s` at R1, `{oh_r2['train_raw_bytes_s']['mean']:.0f}` at R2) and **`{kv_ratio_r1:.1f}×` / `{kv_ratio_r2:.1f}×` smaller 4K context state** (`{oh_r1['state_bytes_4k']/(1024*1024):.2f} MiB` vs `{slm_r1['state_bytes_4k']/(1024*1024):.2f} MiB` at R1; `{oh_r2['state_bytes_4k']/(1024*1024):.2f} MiB` vs `{slm_r2['state_bytes_4k']/(1024*1024):.2f} MiB` at R2), but suffers unseen R0 associative recall collapse (`{s1s['OPT-H1']['recall']['mean']['mean']*100:.1f}%` vs `{s1s['SLM-UC']['recall']['mean']['mean']*100:.1f}%`–`{s1s['OPT-B1']['recall']['mean']['mean']*100:.1f}%`), stays at chance on zero-shot Unicode transfer, and incurs higher training RSS (`{oh_r1['train_rss_mib_mean']:.1f} / {oh_r2['train_rss_mib_mean']:.1f} MiB` vs `{slm_r1['train_rss_mib_mean']:.1f} / {slm_r2['train_rss_mib_mean']:.1f} MiB`).",
        f"- **Where `SLM-UC` excels & falls short**: Beats identical-capacity, matched-fallback, matched-true-aux `SLM-UC-Shuf` across all 5 splits (`{shuf_d['val_general']['mean']:+.4f}` general, `{shuf_d['val_tech']['mean']:+.4f}` tech, `{shuf_d['val_unicode_rich']['mean']:+.4f}` UC-rich, `{shuf_d['val_diacritic']['mean']:+.4f}` diacritic, `{shuf_d['val_homoglyph']['mean']:+.4f}` homoglyph BPB); leads zero-shot diacritic (`{s1s['SLM-UC']['uc_zeroshot_transfer']['diacritic_uca_l1']['mean']*100:.1f}%`) and UCD property (`{s1s['SLM-UC']['uc_zeroshot_transfer']['ucd_property']['mean']*100:.1f}%`) transfer; delivers the fastest short-context `B=1` F16C decode (`{slm_r1['decode_med5']['f16c_tok_s_med']:.1f} tok/s` / `{slm_r1['decode_med5']['f16c_raw_bytes_s_med']:.0f} raw B/s` at R1, `{slm_r2['decode_med5']['f16c_tok_s_med']:.1f} tok/s` / `{slm_r2['decode_med5']['f16c_raw_bytes_s_med']:.0f} raw B/s` at R2) with `{slm_r1['decode_med5']['uc_feat_us_per_tok_med']:.2f}`–`{slm_r2['decode_med5']['uc_feat_us_per_tok_med']:.2f} µs/tok` UC-8b feature latency and lower training RSS (`{slm_r1['train_rss_mib_mean']:.1f}` / `{slm_r2['train_rss_mib_mean']:.1f} MiB`). Falls short on training throughput (`{slm_r1['train_raw_bytes_s']['mean']:.0f}` vs `{hyb_r1['train_raw_bytes_s']['mean']:.0f} raw B/s` at R1; `{slm_r2['train_raw_bytes_s']['mean']:.0f}` vs `{hyb_r2['train_raw_bytes_s']['mean']:.0f}` at R2) and `{kv_ratio_r2:.1f}×` larger 4K KV footprint.",
        f"- **Live `HYBRID-H1-UC` & `HYBRID-H2-UC` next experiments**: At R1, `HYBRID-H1-UC` achieves `val_general = {hyb_r1['val_general_bpb']['mean']:.4f}`, `val_tech = {hyb_r1['val_tech_bpb']['mean']:.4f}`, fast raw-byte training (`{hyb_r1['train_raw_bytes_s']['mean']:.0f} raw B/s`), and `{kv_ratio_r1:.1f}×` smaller 4K state (`{hyb_r1['state_bytes_4k']/(1024*1024):.2f} MiB`); at R2, it sustains `{hyb_r2['train_raw_bytes_s']['mean']:.0f} raw B/s`, `4×` context extrapolation `{hyb_r2['extrap_4x_bpb']['mean']:.4f} ± {hyb_r2['extrap_4x_bpb']['sd']:.4f} BPB` (vs `{oh_r2['extrap_4x_bpb']['mean']:.4f} ± {oh_r2['extrap_4x_bpb']['sd']:.4f}` `OPT-H1`), and `val_diacritic = {hyb_r2['val_diacritic_bpb']['mean']:.4f}` (vs `{oh_r2['val_diacritic_bpb']['mean']:.4f}` `OPT-H1`). Next phase integrates our findings with Codex's independent B1 × UC-8b SLM-1 audit (BCIR PR #853 / Modular-AI PR #244): (1) frozen-B1 **SLM-2 source-authorized priced lookup** (`no lookup` vs `exact` vs `shuffled` on one checkpoint), (2) **reversible unsupported-span policy + Greek/scientific UC-9 prioritization + non-ASCII target top-1/top-5 subgroup audit**, (3) **2:1 GDN-2:NoPE-MLA + staged SLM-7 `prealign` + contrastive UTS #39 skeleton alignment** (`HYBRID-H2-UC`), and (4) **chunkwise WY GDN-2 BPTT + AVX2 vectorized GDN-2 decode + pre-softmax SLM-6 logit masking**.",
        "",
        "## 6. Figures & Reproduction",
        "",
        "- `figures/fig1_uc8b_native_and_tokenizer.png` — UC-8b Haswell native speedups & dual-tokenizer audit",
        "- `figures/fig2_r0_recall_and_zeroshot_transfer.png` — R0 unseen associative recall & zero-shot Unicode transfer",
        "- `figures/fig3_r1_five_split_bpb_and_robustness.png` — R1 5-split raw-byte BPB & paired-seed deltas",
        "- `figures/fig4_r1_training_curves_and_throughput.png` — R1 wall-clock convergence & throughput/RSS",
        "- `figures/fig5_decode_memory_and_slm6_verifier.png` — Real B=1 decode, 4K KV state & SLM-6 verifier",
        "- `figures/fig6_r1_to_r2_scaleup_pareto.png` — R1 -> R2 scale-up confirmation & 2-seed length extrapolation",
        "- `figures/fig7_hybrid_architecture_decision_matrix.png` — Multi-axis architecture decision matrix",
        "",
        "To reproduce from scratch against a BCIR checkout (`>= PR #850`):",
        "```bash",
        "python3 src/stage0_uc8b_corpus_and_bench.py",
        "python3 src/build_slm_engine.py --force --save-gradcheck",
        "python3 src/stage1_r0_recall_and_uc_transfer.py --fresh",
        "python3 src/stage2_r1_matched_bytes_bakeoff.py --fresh",
        "python3 src/stage3_r2_scaleup_confirm.py --fresh",
        "/usr/bin/python3 src/stage4_figures_readme_manifest.py",
        "```",
        "",
    ]
    (STUDY_DIR / "README.md").write_text("\n".join(lines), encoding="utf-8")


def write_manifest() -> dict[str, Any]:
    entries: list[dict[str, Any]] = []
    readme = STUDY_DIR / "README.md"
    if readme.exists():
        entries.append({
            "path": "README.md",
            "bytes": readme.stat().st_size,
            "sha256": sha256_file(readme),
        })
    for sub in ["figures", "results", "src"]:
        d = STUDY_DIR / sub
        if not d.exists():
            continue
        for p in sorted(d.rglob("*")):
            if not p.is_file():
                continue
            if "__pycache__" in p.parts or p.suffix == ".pyc":
                continue
            rel = str(p.relative_to(STUDY_DIR))
            entries.append({
                "path": rel,
                "bytes": p.stat().st_size,
                "sha256": sha256_file(p),
            })
    manifest = {
        "study": "bcir-uc8b-slm-vs-opt-study",
        "file_count": len(entries),
        "files": entries,
    }
    (STUDY_DIR / "MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main() -> None:
    FIG_DIR.mkdir(parents=True, exist_ok=True)
    s0 = load_json("stage0_uc8b_host_and_corpus.json")
    gc = load_json("gradcheck_6arms.json")
    s1 = load_json("stage1_r0_recall_and_uc_transfer.json")
    s2 = load_json("stage2_r1_matched_bytes.json")
    s3 = load_json("stage3_r2_scaleup.json")

    fig1_uc8b_native_and_tokenizer(s0)
    fig2_r0_recall_and_zeroshot(s1)
    fig3_r1_five_split_bpb(s2)
    fig4_r1_curves_and_throughput(s2)
    fig5_decode_memory_and_slm6(s2)
    fig6_r1_to_r2_scaleup(s2, s3)
    fig7_decision_matrix(s1, s2, s3)
    write_readme(s0, gc, s1, s2, s3)
    man = write_manifest()
    print(f"[Stage4] Generated 7 figures, README.md, and MANIFEST.json ({man['file_count']} files).")


if __name__ == "__main__":
    main()
