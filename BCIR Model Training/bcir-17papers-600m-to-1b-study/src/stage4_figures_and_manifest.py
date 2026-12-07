"""Stage 4: Generate 8 Publication-Grade Figures (300 DPI) + SHA-256 MANIFEST.json
for the BCIR 17-Paper 600M-to-1.02B Architecture & Optimization Study.
"""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from common_17p import FIGURES_DIR, RESULTS_DIR, STUDY_DIR, save_json, sha256_file

plt.rcParams.update({
    "font.size": 10,
    "axes.titlesize": 11.5,
    "axes.titleweight": "bold",
    "axes.labelsize": 10,
    "xtick.labelsize": 9,
    "ytick.labelsize": 9,
    "legend.fontsize": 8.5,
    "figure.facecolor": "white",
    "axes.grid": True,
    "grid.alpha": 0.25,
    "axes.spines.top": False,
    "axes.spines.right": False,
})

PALETTE = ["#1f4e79", "#2e8b57", "#d95f02", "#7570b3", "#e7298a", "#66a61e", "#a6761d"]


def load_json(name: str) -> dict:
    return json.loads((RESULTS_DIR / name).read_text(encoding="utf-8"))


def fig1_viability_matrix(s1: dict) -> None:
    abls = s1["proxy_ablations"]
    p0 = abls[0]
    names = [r["name"].replace("_", " ") for r in abls]
    dce = [r["val_macro_ce_128"] - p0["val_macro_ce_128"] for r in abls]
    drift = [r["extrap_drift_384_minus_128"] for r in abls]
    tok_s = [r["train_tok_s"] for r in abls]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15.5, 6.4))
    y = np.arange(len(names))
    colors = ["#2e8b57" if v < -0.001 else ("#888888" if abs(v) <= 0.001 else "#c0392b") for v in dce]
    bars = ax1.barh(y, dce, color=colors, edgecolor="#222222", linewidth=0.6)
    ax1.axvline(0.0, color="#222222", linewidth=1.0, linestyle="--")
    ax1.set_yticks(y)
    ax1.set_yticklabels(names)
    ax1.invert_yaxis()
    ax1.set_xlabel("Held-out Val CE Delta vs Baseline P0 (Lower = Better)")
    ax1.set_title("A. 17-Paper Proxy Ablations: Accuracy Impact (Real 101 MiB Corpus)")
    pad = max(0.005, (max(abs(v) for v in dce) or 0.05) * 0.18)
    ax1.set_xlim(min(dce) - pad * 1.4, max(dce) + pad * 1.6)
    for bar, v in zip(bars, dce):
        ha = "right" if v < 0 else "left"
        dx = -pad * 0.12 if v < 0 else pad * 0.12
        ax1.text(v + dx, bar.get_y() + bar.get_height() / 2, f"{v:+.4f}", va="center", ha=ha, fontsize=8)

    sc = ax2.scatter(tok_s, drift, c=dce, cmap="RdYlGn_r", s=95, edgecolor="#222222", linewidth=0.8, zorder=3)
    offsets = {
        "A1": (-20, -10),
        "A6": (7, 4),
        "A2": (-20, 6),
        "A11": (7, -8),
        "A4": (7, -6),
        "A7": (-18, -12),
    }
    for i, r in enumerate(abls):
        short = r["name"].split("_")[0]
        ox, oy = offsets.get(short, (6, 4))
        ax2.annotate(short, (tok_s[i], drift[i]), textcoords="offset points", xytext=(ox, oy), fontsize=8.5, fontweight="bold")
    cbar = fig.colorbar(sc, ax=ax2, pad=0.02)
    cbar.set_label("Val CE Delta vs P0")
    ax2.set_xlabel("Measured Training Throughput (tok/s, 2-Core AVX2)")
    ax2.set_ylabel("3x Length Extrapolation Drift (CE@384 - CE@128, Lower = Better)")
    ax2.set_title("B. Throughput vs 3x Context Extrapolation Stability")

    fig.suptitle("Stage 1: Systematic 17-Paper Viability Screen on Modular-AI GPT Data + BCIR Corpus", fontsize=13, fontweight="bold", y=0.98)
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    fig.savefig(FIGURES_DIR / "fig1_17paper_viability_matrix.png", dpi=300)
    plt.close(fig)


def fig2_star_pareto(s1: dict, s0: dict) -> None:
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14.5, 5.6))
    scales = [("600M", PALETTE[0], "o"), ("800M", PALETTE[1], "s"), ("1B", PALETTE[2], "D")]
    for sc_lbl, col, mk in scales:
        rows = s1["star_pareto_fronts"][sc_lbl]["pareto_summary"]
        xs = [r["est_tok_s"] for r in rows]
        ys = [r["quality"] for r in rows]
        sizes = [min(240, max(55, r["serving_mib"] * 0.036)) for r in rows]
        ax1.scatter(xs, ys, s=sizes, color=col, marker=mk, alpha=0.85, edgecolor="#111111", label=f"STAR {sc_lbl} Pareto (size~MiB)")
        ax1.annotate(f"{sc_lbl} Top", (xs[0], ys[0]), textcoords="offset points", xytext=(10, -4), fontsize=8.5, fontweight="bold", color=col)
    ax1.set_xlim(15, 64)
    ax1.set_ylim(1.765, 1.985)
    ax1.set_xlabel("Analytical Decode Throughput (tok/s, 2-Core Haswell DDR4)")
    ax1.set_ylabel("STAR Composite Quality Score")
    ax1.set_title("A. BCIR Native STAR Multi-Objective Pareto Frontiers")
    ax1.legend(loc="lower left", markerscale=0.72, frameon=True)

    atlas = s0["full_scale_atlas_600m_to_1b"]
    mnames = list(atlas.keys())
    short_names = [n.replace("_BCIR_", "\n").replace("_", " ") for n in mnames]
    tot_p = [atlas[n]["total_params_m"] for n in mnames]
    act_p = [atlas[n]["active_k2_m"] for n in mnames]
    x = np.arange(len(mnames))
    w = 0.36
    b1 = ax2.bar(x - w / 2, tot_p, w, label="Total Params (M)", color=PALETTE[0], edgecolor="#222")
    b2 = ax2.bar(x + w / 2, act_p, w, label="Active Params k=2 (M)", color=PALETTE[1], edgecolor="#222")
    for bar in b1:
        ax2.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 18, f"{bar.get_height():.0f}M", ha="center", va="bottom", fontsize=8)
    for bar in b2:
        ax2.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 18, f"{bar.get_height():.0f}M", ha="center", va="bottom", fontsize=8)
    ax2.set_xticks(x)
    ax2.set_xticklabels(short_names, fontsize=8)
    ax2.set_ylabel("Parameters (Millions)")
    ax2.set_ylim(0, max(tot_p) * 1.18)
    ax2.set_title("B. Selected 6-Model Full-Scale Test Matrix (600M -> 1.02B)")
    ax2.legend()

    fig.suptitle("STAR Evolutionary Synthesis & Full-Scale 6-Model Selection (M1..M6)", fontsize=13, fontweight="bold", y=0.98)
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    fig.savefig(FIGURES_DIR / "fig2_star_pareto_and_model_sizing.png", dpi=300)
    plt.close(fig)


def fig3_training_accuracy(s2: dict) -> None:
    models = s2["models"]
    mnames = list(models.keys())
    short = [n.split("_", 1)[1].replace("BCIR_", "").replace("_", " ") for n in mnames]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15.5, 5.8))
    x = np.arange(len(mnames))
    ce128 = [models[n]["eval"]["val_macro_ce_128"] for n in mnames]
    ce384 = [models[n]["eval"]["val_extrap_ce_384"] for n in mnames]
    w = 0.35
    b1 = ax1.bar(x - w / 2, ce128, w, label="Val Macro CE (T=128)", color=PALETTE[0], edgecolor="#222")
    b2 = ax1.bar(x + w / 2, ce384, w, label="3x Extrap Val CE (T=384)", color=PALETTE[2], edgecolor="#222")
    ymin = min(min(ce128), min(ce384)) - 0.35
    ymax = max(max(ce128), max(ce384)) + 0.35
    ax1.set_ylim(max(0, ymin), ymax)
    for bar in b1:
        ax1.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.03, f"{bar.get_height():.3f}", ha="center", va="bottom", fontsize=8)
    for bar in b2:
        ax1.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.03, f"{bar.get_height():.3f}", ha="center", va="bottom", fontsize=8)
    ax1.set_xticks(x)
    ax1.set_xticklabels(short, rotation=14, ha="right")
    ax1.set_ylabel("Held-Out Cross-Entropy Loss (Lower = Better)")
    ax1.set_title("A. Full-Scale 600M -> 1.02B Held-Out Val CE & 3x Extrapolation")
    ax1.legend()

    doms = ["D0_bcir_ir_spec", "D1_gpt_ai_math_systems", "D2_gpt_science_strategy", "D3_gpt_narrative_dialogue"]
    dlbls = ["D0 BCIR IR", "D1 AI/Math/Sys", "D2 Sci/Strat", "D3 Narrative"]
    dx = np.arange(len(doms))
    mw = 0.13
    for i, n in enumerate(mnames):
        vals = [models[n]["eval"]["per_domain_ce"][d] for d in doms]
        ax2.bar(dx + (i - len(mnames) / 2 + 0.5) * mw, vals, mw, label=short[i], color=PALETTE[i % len(PALETTE)], edgecolor="#222", linewidth=0.4)
    ax2.set_xticks(dx)
    ax2.set_xticklabels(dlbls)
    ax2.set_ylabel("Per-Domain Held-Out Val CE (T=128)")
    ax2.set_ylim(max(0, ymin), ymax)
    ax2.set_title("B. Per-Domain Accuracy Across Modular-AI GPT Data + BCIR")
    ax2.legend(ncol=2, fontsize=7.8)

    fig.suptitle("Stage 2: Live 600M -> 800M -> 1.02B Training Accuracy & Minitron KD (M1..M6)", fontsize=13, fontweight="bold", y=0.98)
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    fig.savefig(FIGURES_DIR / "fig3_600m_to_1b_training_accuracy.png", dpi=300)
    plt.close(fig)


def fig4_soup_and_wc_se(s2: dict) -> None:
    soup = s2["soup_of_experts_m4_800m"]
    wcse = s2["smaller_weaker_better_wc_vs_se"]
    doms = ["D0_bcir_ir_spec", "D1_gpt_ai_math_systems", "D2_gpt_science_strategy", "D3_gpt_narrative_dialogue"]
    dlbls = ["D0 BCIR IR", "D1 AI/Math/Sys", "D2 Sci/Strat", "D3 Narrative"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15.0, 5.6))
    x = np.arange(len(doms))
    w = 0.25
    base_v = [soup["per_domain"][d]["base_m4_ce"] for d in doms]
    unif_v = [soup["per_domain"][d]["uniform_soup_ce"] for d in doms]
    spec_v = [soup["per_domain"][d]["specialist_soup_ce"] for d in doms]
    ax1.bar(x - w, base_v, w, label="Base M4-800M", color=PALETTE[0], edgecolor="#222")
    ax1.bar(x, unif_v, w, label="Uniform Soup (0.25x4)", color=PALETTE[3], edgecolor="#222")
    ax1.bar(x + w, spec_v, w, label="Domain Specialist Soup (0-Routing)", color=PALETTE[1], edgecolor="#222")
    ymin = min(base_v + unif_v + spec_v) - 0.3
    ymax = max(base_v + unif_v + spec_v) + 0.35
    ax1.set_ylim(max(0, ymin), ymax)
    ax1.set_xticks(x)
    ax1.set_xticklabels(dlbls)
    ax1.set_ylabel("Held-Out Domain Val CE (Lower = Better)")
    ax1.set_title(f"A. Soup-of-Experts on M4-800M (Linear Merge = {soup['mean_linear_merge_ms']:.1f} ms)")
    ax1.legend()

    wc_v = [r["best_of_4_nll"] for r in wcse["wc_per_domain"]]
    se_v = [r["best_of_2_nll"] for r in wcse["se_per_domain"]]
    w2 = 0.34
    b1 = ax2.bar(x - w2 / 2, wc_v, w2, label=f"WC: M2-600M Best-of-4 ({wcse['wc_total_ms']/1000:.1f}s)", color=PALETTE[1], edgecolor="#222")
    b2 = ax2.bar(x + w2 / 2, se_v, w2, label=f"SE: M5-1.01B Best-of-2 ({wcse['se_total_ms']/1000:.1f}s)", color=PALETTE[2], edgecolor="#222")
    for bar in b1:
        ax2.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.04, f"{bar.get_height():.2f}", ha="center", va="bottom", fontsize=8)
    for bar in b2:
        ax2.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.04, f"{bar.get_height():.2f}", ha="center", va="bottom", fontsize=8)
    ax2.set_xticks(x)
    ax2.set_xticklabels(dlbls)
    ax2.set_ylabel("Best-of-N Continuation NLL (Lower = Better)")
    ax2.set_ylim(0, max(wc_v + se_v) * 1.18)
    ax2.set_title("B. Smaller-Weaker-Yet-Better (arXiv:2408.16737) FLOP-Matched Sampling")
    ax2.legend()

    fig.suptitle("Domain Specialization (Soup-of-Experts) & Compute-Optimal Sampling (WC vs SE)", fontsize=13, fontweight="bold", y=0.98)
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    fig.savefig(FIGURES_DIR / "fig4_soup_and_wc_vs_se.png", dpi=300)
    plt.close(fig)


def fig5_quantization_p4(s3: dict) -> None:
    q_m2 = s3["quant_and_decode"]["M2_BCIR_Next_600M"]
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15.5, 5.6))

    # Left: M2 600M all 7 quantization modes KL divergence & rel L2
    modes = [r["quant_name"] for r in q_m2 if r["quant_mode"] != 0]
    kls = [max(1e-7, r["kl_div_vs_f32"]) for r in q_m2 if r["quant_mode"] != 0]
    y = np.arange(len(modes))
    bars = ax1.barh(y, kls, color=PALETTE[: len(modes)], edgecolor="#222")
    ax1.set_xscale("log")
    ax1.set_yticks(y)
    ax1.set_yticklabels(modes)
    ax1.invert_yaxis()
    ax1.set_xlabel("KL Divergence vs FP32 Reference (Log Scale, Lower = Better)")
    ax1.set_title("A. P4 Quantization Fidelity on M2-BCIR-Next-600M")
    for bar, v in zip(bars, kls):
        ax1.text(v * 1.15, bar.get_y() + bar.get_height() / 2, f"{v:.5f}", va="center", fontsize=8)
    ax1.set_xlim(min(kls) * 0.4, max(kls) * 8.0)

    # Right: Packed model MiB across 600M, 800M, 1.01B (FP16 vs UPER-Q4 vs HIGGS-4 vs SVDQuant+HIGGS-4)
    scales = ["M2_BCIR_Next_600M", "M4_BCIR_Next_800M", "M5_BCIR_Next_1B"]
    slbls = ["M2 600M", "M4 800M", "M5 1.01B"]
    show_modes = [1, 3, 4, 5]
    mlbls = ["FP16 (F16C)", "UPER-Q4", "HIGGS-4", "SVDQuant+HIGGS-4"]
    x = np.arange(len(scales))
    w = 0.19
    for mi, (qm, ml) in enumerate(zip(show_modes, mlbls)):
        vals = []
        for sn in scales:
            row = next(r for r in s3["quant_and_decode"][sn] if r["quant_mode"] == qm)
            vals.append(row["packed_total_mib"])
        bars2 = ax2.bar(x + (mi - 1.5) * w, vals, w, label=ml, color=PALETTE[mi], edgecolor="#222")
        for b in bars2:
            ax2.text(b.get_x() + b.get_width() / 2, b.get_height() + 25, f"{b.get_height():.0f}", ha="center", va="bottom", fontsize=7.5)
    ax2.set_xticks(x)
    ax2.set_xticklabels(slbls)
    ax2.set_ylabel("Packed Model Footprint (MiB)")
    ax2.set_ylim(0, 2400)
    ax2.set_title("B. Packed Serving Memory Footprint (600M -> 800M -> 1.01B)")
    ax2.legend()

    fig.suptitle("Stage 3: HIGGS-4 + SVDQuant(r=16) P4 Fidelity & Compression Frontier", fontsize=13, fontweight="bold", y=0.98)
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    fig.savefig(FIGURES_DIR / "fig5_quantization_p4_showdown.png", dpi=300)
    plt.close(fig)


def fig6_throughput_decode_prefill(s3: dict) -> None:
    models = ["M1_BCIR_v1_ASN1_600M", "M2_BCIR_Next_600M", "M3_BCIR_AoE_LinOSS_600M", "M4_BCIR_Next_800M", "M5_BCIR_Next_1B"]
    slbls = ["M1 v1\n600M", "M2 Next\n600M", "M3 AoE\n600M", "M4 Next\n800M", "M5 Next\n1.01B"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15.5, 5.6))
    x = np.arange(len(models))
    w = 0.16
    fp16_b1, fp16_b4, fp16_b8, h4_b8, svd_b8 = [], [], [], [], []
    for n in models:
        r_f16 = next(row for row in s3["quant_and_decode"][n] if row["quant_mode"] == 1)
        r_h4 = next(row for row in s3["quant_and_decode"][n] if row["quant_mode"] == 4)
        r_svd = next(row for row in s3["quant_and_decode"][n] if row["quant_mode"] == 5)
        fp16_b1.append(r_f16["tok_per_s_b1"])
        fp16_b4.append(r_f16["tok_per_s_b4"])
        fp16_b8.append(r_f16["tok_per_s_b8"])
        h4_b8.append(r_h4["tok_per_s_b8"])
        svd_b8.append(r_svd["tok_per_s_b8"])

    for idx, (vals, lbl, col) in enumerate([
        (fp16_b1, "FP16 (F16C) B=1", PALETTE[0]),
        (fp16_b4, "FP16 (F16C) B=4", PALETTE[1]),
        (fp16_b8, "FP16 (F16C) B=8", PALETTE[2]),
        (h4_b8, "HIGGS-4 (4.9 bpw) B=8", PALETTE[3]),
        (svd_b8, "SVDQuant+HIGGS-4 B=8", PALETTE[4]),
    ]):
        bars = ax1.bar(x + (idx - 2.0) * w, vals, w, label=lbl, color=col, edgecolor="#222")
        for b in bars:
            ax1.text(b.get_x() + b.get_width() / 2, b.get_height() + 1.4, f"{b.get_height():.1f}", ha="center", va="bottom", fontsize=6.8)
    ax1.set_xticks(x)
    ax1.set_xticklabels(slbls)
    ax1.set_ylabel("Decode Throughput (tok/s, 2-Core AVX2+F16C)")
    ax1.set_ylim(0, max(fp16_b8) * 1.22)
    ax1.set_title("A. Haswell-EP AVX2/F16C Batched Decode vs 4-Bit HIGGS-4 / SVDQuant")
    ax1.legend(fontsize=8)

    for mi, (n, lbl) in enumerate(zip(models, [s.replace("\n", " ") for s in slbls])):
        prows = s3["prefill"][n]
        ts = [r["seq_len"] for r in prows]
        tps = [r["prefill_tok_s"] for r in prows]
        ax2.plot(ts, tps, marker="o", linewidth=2.2, color=PALETTE[mi], label=lbl)
    ax2.set_xlabel("Prefill Prompt Context Length T (Tokens)")
    ax2.set_ylabel("Prefill Throughput (tok/s, 2-Core AVX2+FMA)")
    ax2.set_xticks([128, 256, 512])
    ax2.set_ylim(9.4, 17.5)
    ax2.set_title("B. Prefill Scaling (WY GDN-2 + LinOSS-IM + MLA-SSMax-MTA)")
    ax2.legend(loc="center right", frameon=True)

    fig.suptitle("Stage 3: 600M -> 800M -> 1.01B Decode (Batched + MTP-4) & Prefill Throughput", fontsize=13, fontweight="bold", y=0.98)
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    fig.savefig(FIGURES_DIR / "fig6_throughput_batched_mtp4_prefill.png", dpi=300)
    plt.close(fig)


def fig7_namm_kv(s3: dict) -> None:
    kv = s3["namm_long_context_kv"]
    m5_kv = kv["M5_BCIR_Next_1B"]
    ctxs = [r["context_len"] // 1024 for r in m5_kv]
    dense = [r["dense_fp16_kv_mib"] for r in m5_kv]
    swq4 = [r["sink_win_q4_kv_mib"] for r in m5_kv]
    namm = [r["namm_sink_q4_kv_mib"] for r in m5_kv]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15.0, 5.6))
    ax1.plot(ctxs, dense, "o--", linewidth=2.2, color=PALETTE[2], label="Dense MLA FP16 KV")
    ax1.plot(ctxs, swq4, "s-", linewidth=2.2, color=PALETTE[0], label="L3 Sink+Win FP16 + ColdQ4")
    ax1.plot(ctxs, namm, "D-", linewidth=2.4, color=PALETTE[1], label="NAMM (STFT+MLP) + L3 Sink+Win ColdQ4")
    for idx_c, (cx, dv, nv) in enumerate(zip(ctxs, dense, namm)):
        ax1.annotate(f"{nv:.1f} MiB", (cx, nv), textcoords="offset points", xytext=(0, -15), ha="center", fontsize=8, color=PALETTE[1], fontweight="bold")
        ox_d = 12 if idx_c == 0 else 0
        ax1.annotate(f"{dv:.1f} MiB", (cx, dv), textcoords="offset points", xytext=(ox_d, 8), ha="center", fontsize=8, color=PALETTE[2])
    ax1.set_ylim(-52, 675)
    ax1.set_xlabel("Context Length (K Tokens)")
    ax1.set_ylabel("MLA KV Cache Footprint (MiB, M5 1.01B)")
    ax1.set_xticks(ctxs)
    ax1.set_xticklabels([f"{c}K" for c in ctxs])
    ax1.set_title("A. 1.01B Long-Context KV Footprint (4K -> 128K)")
    ax1.legend(loc="upper left")

    models = ["M2_BCIR_Next_600M", "M4_BCIR_Next_800M", "M5_BCIR_Next_1B"]
    mlbls = ["M2 600M", "M4 800M", "M5 1.01B"]
    x = np.arange(len(models))
    w = 0.34
    d_lat = [kv[m][-1]["decode_us_per_tok_dense"] / 1000.0 for m in models]
    n_lat = [kv[m][-1]["decode_us_per_tok_namm"] / 1000.0 for m in models]
    rec = [100.0 * kv[m][-1]["needle_recall_namm"] for m in models]
    b1 = ax2.bar(x - w / 2, d_lat, w, label="Dense FP16 Attn @ 128K (ms)", color=PALETTE[2], edgecolor="#222")
    b2 = ax2.bar(x + w / 2, n_lat, w, label="NAMM+ColdQ4 Attn @ 128K (ms)", color=PALETTE[1], edgecolor="#222")
    for b in b1:
        ax2.text(b.get_x() + b.get_width() / 2, b.get_height() + 1.5, f"{b.get_height():.1f}ms", ha="center", va="bottom", fontsize=8)
    for b, rpct in zip(b2, rec):
        ax2.text(b.get_x() + b.get_width() / 2, b.get_height() + 1.5, f"{b.get_height():.2f}ms\n({rpct:.0f}% needle)", ha="center", va="bottom", fontsize=8, fontweight="bold")
    ax2.set_xticks(x)
    ax2.set_xticklabels(mlbls)
    ax2.set_ylabel("Per-Token Attention Pass Latency at 128K (ms)")
    ax2.set_ylim(0, max(d_lat) * 1.28)
    ax2.set_title("B. 128K Context Attention Speedup & Needle Recall")
    ax2.legend()

    fig.suptitle("Stage 3: NAMM (arXiv:2410.13166) + L3 Sink/Window ColdQ4 KV Cache Scaling", fontsize=13, fontweight="bold", y=0.98)
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    fig.savefig(FIGURES_DIR / "fig7_namm_128k_kv_scaling.png", dpi=300)
    plt.close(fig)


def fig8_ham_and_rss(s2: dict, s3: dict) -> None:
    ham = s3["bcir_ham_3tier"]
    models = ["M2_BCIR_Next_600M", "M4_BCIR_Next_800M", "M5_BCIR_Next_1B"]
    mlbls = ["M2 600M", "M4 800M", "M5 1.01B"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15.2, 5.6))
    x = np.arange(len(models))
    w = 0.25
    tr_rss = [s2["models"][m]["current_rss_mib"] / 1024.0 for m in models]
    disk_gb = [ham[m]["disk_bundle_mib"] / 1024.0 for m in models]
    ham_ram_gb = [ham[m]["ram_resident_mib"] / 1024.0 for m in models]
    b1 = ax1.bar(x - w, tr_rss, w, label="Live OOC Training RSS (GiB)", color=PALETTE[0], edgecolor="#222")
    b2 = ax1.bar(x, disk_gb, w, label="SVDQuant+HIGGS-4 Full Bundle (GiB)", color=PALETTE[3], edgecolor="#222")
    b3 = ax1.bar(x + w, ham_ram_gb, w, label="BCIR-HAM Tiered Resident RAM (GiB)", color=PALETTE[1], edgecolor="#222")
    ax1.axhline(7.77, color="#c0392b", linestyle="--", linewidth=1.4, label="Host Physical RAM Ceiling (7.77 GiB)")
    for grp in (b1, b2, b3):
        for b in grp:
            ax1.text(b.get_x() + b.get_width() / 2, b.get_height() + 0.12, f"{b.get_height():.2f}", ha="center", va="bottom", fontsize=7.8)
    ax1.set_xticks(x)
    ax1.set_xticklabels(mlbls)
    ax1.set_ylabel("Memory Footprint (GiB)")
    ax1.set_ylim(0, 8.6)
    ax1.set_title("A. 600M -> 1.01B Live Training & BCIR-HAM Serving Memory Envelope")
    ax1.legend(loc="upper left", fontsize=8)

    w2 = 0.20
    hb1 = [ham[m]["ham_tok_per_s_b1"] for m in models]
    hmtp = [ham[m]["ham_tok_per_s_mtp_b1"] for m in models]
    hb8 = [ham[m]["ham_tok_per_s_b8"] for m in models]
    nv8 = [ham[m]["modelled_nvme_gen4_tok_s_b8"] for m in models]
    for idx, (vals, lbl, col) in enumerate([
        (hb1, "HAM B=1 (Measured KVM)", PALETTE[0]),
        (hmtp, "HAM MTP-4 (Measured KVM)", PALETTE[1]),
        (hb8, "HAM B=8 (Measured KVM)", PALETTE[2]),
        (nv8, "HAM B=8 (Modelled Gen4 NVMe 6GB/s)", PALETTE[4]),
    ]):
        bars = ax2.bar(x + (idx - 1.5) * w2, vals, w2, label=lbl, color=col, edgecolor="#222")
        for b in bars:
            ax2.text(b.get_x() + b.get_width() / 2, b.get_height() + 0.5, f"{b.get_height():.1f}", ha="center", va="bottom", fontsize=7.5)
    ax2.set_xticks(x)
    ax2.set_xticklabels(mlbls)
    ax2.set_ylabel("Tiered Serving Throughput (tok/s)")
    ax2.set_ylim(0, max(max(hb8), max(nv8)) * 1.24)
    ax2.set_title("B. 3-Tier BCIR-HAM Serving (0-Diff Parity; TMSAO-3 Refused on KVM/G7)")
    ax2.legend(fontsize=8)

    fig.suptitle("Stage 3: 3-Tier BCIR-HAM (Disk/NVMe -> RAM -> L3/L1) & Host RAM Envelope", fontsize=13, fontweight="bold", y=0.98)
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    fig.savefig(FIGURES_DIR / "fig8_bcir_ham_3tier_and_rss.png", dpi=300)
    plt.close(fig)


def build_manifest() -> dict:
    artifacts: list[dict[str, object]] = []
    for p in sorted(STUDY_DIR.rglob("*")):
        if p.is_file() and p.name != "MANIFEST.json" and "__pycache__" not in p.parts:
            artifacts.append({
                "path": str(p.relative_to(STUDY_DIR)),
                "bytes": p.stat().st_size,
                "sha256": sha256_file(p),
            })
    manifest = {
        "schema": "bcir-study-manifest.v1",
        "study": "bcir-17papers-600m-to-1b-study",
        "artifact_count": len(artifacts),
        "total_bytes": sum(int(a["bytes"]) for a in artifacts),
        "artifacts": artifacts,
    }
    save_json(STUDY_DIR / "MANIFEST.json", manifest)
    return manifest


def main() -> None:
    FIGURES_DIR.mkdir(parents=True, exist_ok=True)
    s0 = load_json("stage0_corpus_and_verify.json")
    s1 = load_json("stage1_17paper_viability_and_star.json")
    s2 = load_json("stage2_600m_to_1b_training_accuracy.json")
    s3 = load_json("stage3_throughput_quant_kv_ham.json")

    fig1_viability_matrix(s1)
    fig2_star_pareto(s1, s0)
    fig3_training_accuracy(s2)
    fig4_soup_and_wc_se(s2)
    fig5_quantization_p4(s3)
    fig6_throughput_decode_prefill(s3)
    fig7_namm_kv(s3)
    fig8_ham_and_rss(s2, s3)
    manifest = build_manifest()
    print(f"[stage4] Generated 8 figures (300 DPI) + MANIFEST.json ({manifest['artifact_count']} artifacts, {manifest['total_bytes']:,} B)")


if __name__ == "__main__":
    main()
