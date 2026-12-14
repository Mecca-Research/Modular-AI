#!/usr/bin/env python3
"""Stage 5 — Generate 8 publication-grade 300-DPI figures from Stages 0–4 JSON
artifacts and build deterministic SHA-256 MANIFEST.json."""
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

from common_g5_geo import FIG_DIR, RESULTS_DIR, STUDY_DIR, save_json

plt.rcParams.update(
    {
        "font.size": 9.5,
        "axes.titlesize": 10.5,
        "axes.titleweight": "bold",
        "axes.labelsize": 9.5,
        "xtick.labelsize": 8.5,
        "ytick.labelsize": 8.5,
        "legend.fontsize": 8.0,
        "figure.dpi": 300,
        "savefig.dpi": 300,
        "axes.grid": True,
        "grid.alpha": 0.25,
    }
)


def _load(name: str) -> Dict[str, Any]:
    return json.loads((RESULTS_DIR / name).read_text(encoding="utf-8"))


def plot_fig01_g5_small_graphs(s1: Dict[str, Any]) -> Path:
    s1a = s1["stage1a_small_exact_graphs"]
    gnames = [
        "G_chain",
        "G_tree",
        "G_expander_dag",
        "G_apollonian_dag",
        "G_fanout_reconverge_coherent",
        "G_fanout_reconverge_cancel",
    ]
    short = ["Chain\n(fanout=1)", "Tree\n(fanout=1)", "Expander\nDAG", "Apollonian\nDAG", "Reconverge\nCoherent", "Reconverge\nCancel (+/-)"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.2, 4.8), constrained_layout=True)
    x = np.arange(len(gnames))
    w = 0.19
    pols = [
        ("Uniform_BF16", "Uniform BF16", "#d62728"),
        ("Hetero_DepthOnly_BF16_FP32", "Depth-Only Het", "#ff7f0e"),
        ("GraphAware_Pareto_L1Path", "Pareto (L1 Path)", "#9467bd"),
        ("GraphAware_Pareto_AdjointKappa", "Pareto (Adjoint+κ)", "#1f77b4"),
    ]
    for idx, (pkey, label, col) in enumerate(pols):
        vals = [max(s1a[g]["policies"][pkey]["rms_rel_err"], 1e-8) for g in gnames]
        ax1.bar(x + (idx - 1.5) * w, vals, width=w, label=label, color=col, edgecolor="black", linewidth=0.5)
    ax1.set_yscale("log")
    ax1.set_xticks(x)
    ax1.set_xticklabels(short)
    ax1.set_ylabel("32-Trial RMS Relative Error vs Exact Fraction")
    ax1.set_title("A. G5 Graph Shape Amplifies Rounding Error (Depth=8, Matched MACs)")
    ax1.set_ylim(1e-4, 0.35)
    ax1.legend(loc="upper left", ncol=2, framealpha=0.92)

    # Panel B: Accumulator-Only Ablation (Matched K=8 upgraded accumulators, all BF16 storage)
    w2 = 0.24
    acc_pols = [
        ("AccOnly_HighSens_K8", "Acc-Only Top-8 Sensitivity", "#2ca02c"),
        ("AccOnly_HighDegOnly_K8", "Acc-Only Top-8 Degree Only", "#bcbd22"),
        ("AccOnly_LowSens_K8", "Acc-Only Bottom-8 Sensitivity", "#7f7f7f"),
    ]
    for idx, (pkey, label, col) in enumerate(acc_pols):
        vals = [max(s1a[g]["policies"][pkey]["rms_rel_err"], 1e-8) for g in gnames]
        ax2.bar(x + (idx - 1.0) * w2, vals, width=w2, label=label, color=col, edgecolor="black", linewidth=0.5)
    ax2.set_yscale("log")
    ax2.set_xticks(x)
    ax2.set_xticklabels(short)
    ax2.set_ylabel("32-Trial RMS Relative Error (Matched BF16 Storage)")
    ax2.set_title("B. Matched-Cost Accumulator Ablation: True Sensitivity vs Raw Degree")
    ax2.set_ylim(1e-3, 0.25)
    ax2.legend(loc="upper left", framealpha=0.92)

    out = FIG_DIR / "fig01_g5_small_graphs_and_accumulators.png"
    fig.savefig(out, bbox_inches="tight")
    plt.close(fig)
    return out


def plot_fig02_g5_real_layer(s1: Dict[str, Any]) -> Path:
    s1b = s1["stage1b_real_bcir_layer"]
    sens = s1b["empirical_node_sensitivities"]
    heavy_nodes = {"q_proj", "kv_up_k", "kv_up_v", "o_proj", "ffn_gate", "ffn_up", "ffn_down"}
    items = sorted(sens.items(), key=lambda kv: kv[1], reverse=True)
    names = [k for k, _ in items]
    vals = [v for _, v in items]
    colors = ["#4c78a8" if k in heavy_nodes else "#e45756" for k in names]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.2, 4.9), constrained_layout=True)
    y = np.arange(len(names))
    ax1.barh(y, vals, color=colors, edgecolor="black", linewidth=0.5)
    ax1.set_yticks(y)
    ax1.set_yticklabels(names)
    ax1.invert_yaxis()
    ax1.set_xlabel("Empirical Output RMS Sensitivity (||ΔY||_RMS / ε)")
    ax1.set_title("A. Real BCIR Layer (d=768, MLA+SwiGLU) Node Sensitivities")
    from matplotlib.patches import Patch
    ax1.legend(
        handles=[
            Patch(facecolor="#e45756", edgecolor="black", label="Zero/Tiny-Weight Graph Ops (Norm/Attn/Resid/kv_down)"),
            Patch(facecolor="#4c78a8", edgecolor="black", label="Heavy Projection Matrices (d×d, ff×d)"),
        ],
        loc="lower right",
        framealpha=0.92,
    )

    pols = s1b["policies"]
    pts = [
        ("Uniform_BF16", "Uniform BF16", "#d62728", "o", (15.2, 0.25)),
        ("AccOnly_LowSens_6", "Acc-Only LowSens (6)", "#8c564b", "v", (15.2, 0.085)),
        ("AccOnly_HighSens_6", "Acc-Only HighSens (6)", "#9467bd", "^", (15.2, 0.030)),
        ("GraphAware_BCIR_Pareto", "BCIR Pareto", "#17becf", "D", (15.2, 0.011)),
        ("Uniform_BF16_FP32Acc", "BF16 + All FP32Acc", "#7f7f7f", "s", (15.2, 0.0035)),
        ("GraphAware_BCIR_G5_LowByte", "BCIR G5 Low-Byte", "#2ca02c", "*", (14.4, 0.0008)),
        ("Hetero_Naive_MLP_FP32", "Naive MLP-FP32", "#ff7f0e", "X", (19.0, 0.0065)),
        ("Uniform_FP32", "Uniform FP32", "#1f77b4", "P", (19.0, 5.5e-6)),
    ]
    for pkey, lbl, col, mk, xy_txt in pts:
        r = pols[pkey]
        sz = 175 if mk == "*" else 85
        ax2.scatter(r["total_weight_mib"], r["rel_l2_err"], s=sz, c=col, marker=mk, edgecolors="black", linewidth=0.7, zorder=4)
        ax2.annotate(
            f"{lbl} ({r['total_weight_mib']:.2f} MiB, {r['rel_l2_err']:.2e})",
            xy=(r["total_weight_mib"], r["rel_l2_err"]),
            xytext=xy_txt,
            textcoords="data",
            fontsize=7.6,
            va="center",
            arrowprops=dict(arrowstyle="->", color=col, lw=0.8, shrinkA=2, shrinkB=4),
            bbox=dict(boxstyle="round,pad=0.22", fc="white", ec=col, alpha=0.92, lw=0.8),
        )
    ax2.set_yscale("log")
    ax2.set_xlabel("Total Layer Weight Footprint (MiB)")
    ax2.set_ylabel("Output Relative L2 Error vs Exact FP64 Reference")
    ax2.set_title("B. Real BCIR Layer Precision-Memory Pareto Frontier (T=64)")
    ax2.set_xlim(11.3, 25.5)
    ax2.set_ylim(4e-7, 0.65)

    out = FIG_DIR / "fig02_g5_real_bcir_layer_transfer.png"
    fig.savefig(out, bbox_inches="tight")
    plt.close(fig)
    return out


def plot_fig03_n1_n2(s2: Dict[str, Any]) -> Path:
    n1 = s2["n1_streaming_error_feedback"]
    n2 = s2["n2_scientific_stepping"]

    fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(14.4, 4.7), constrained_layout=True)

    modes = ["Det_RNE", "Philox_SR", "EF_Unclamped", "EF_AntiWindup"]
    mlbls = ["Det\nRNE", "Philox\nSR", "EF\nUnclamp", "EF\nAntiWind"]
    drift = [max(abs(n1["sub_lsb_drift"][m]["cum_integral_err"]), 1e-4) for m in modes]
    recov = [max(n1["clipping_overload"][m]["post_clip_recovery_steps"], 0.1) for m in modes]
    x = np.arange(len(modes))
    w = 0.36
    ax1.bar(x - w / 2, drift, width=w, label="|Cum. Integral Err| (Sub-LSB)", color="#1f77b4", edgecolor="black", linewidth=0.5)
    ax1.bar(x + w / 2, recov, width=w, label="Post-Clip Recovery Steps", color="#ff7f0e", edgecolor="black", linewidth=0.5)
    ax1.set_yscale("log")
    ax1.set_ylim(1e-2, 1.5e4)
    ax1.set_xticks(x)
    ax1.set_xticklabels(mlbls)
    ax1.set_ylabel("Error / Recovery Steps (log)")
    ax1.set_title("A. N1 Streaming Feedback (N=20k)")
    ax1.legend(loc="upper left", fontsize=7.5, framealpha=0.95)

    solvers = ["FP32_RNE", "FP16_RNE", "FP16_SR", "BF16_RNE", "BF16_SR", "BF16_Kahan"]
    slbls = ["FP32", "FP16\nRNE", "FP16\nSR", "BF16\nRNE", "BF16\nSR", "BF16\nKahan"]
    ode_d = n2["ode_verlet"]["harmonic_dt_2m12_100k"]
    l2_ode = [max(ode_d[s]["traj_l2_err"], 1e-9) for s in solvers]
    de_ode = [max(ode_d[s]["max_energy_drift"], 1e-9) for s in solvers]
    xs = np.arange(len(solvers))
    ax2.bar(xs - w / 2, l2_ode, width=w, label="Trajectory Rel L2 Err", color="#2ca02c", edgecolor="black", linewidth=0.5)
    ax2.bar(xs + w / 2, de_ode, width=w, label="Max Energy Drift |ΔE|", color="#d62728", edgecolor="black", linewidth=0.5)
    ax2.set_yscale("log")
    ax2.set_ylim(2e-5, 12.0)
    ax2.set_xticks(xs)
    ax2.set_xticklabels(slbls)
    ax2.set_ylabel("Error vs FP64 Reference (log)")
    ax2.set_title("B. N2 Verlet ODE (100k steps, dt=2⁻¹²)")
    ax2.legend(loc="upper right", fontsize=7.5, framealpha=0.95)

    pde_d = n2["pde_heat_M128_20k"]
    l2_pde = [max(pde_d[s]["traj_l2_err"], 1e-9) for s in solvers]
    md_pde = [max(pde_d[s]["mass_drift"], 1e-9) for s in solvers]
    ax3.bar(xs - w / 2, l2_pde, width=w, label="PDE Rel L2 Err", color="#9467bd", edgecolor="black", linewidth=0.5)
    ax3.bar(xs + w / 2, md_pde, width=w, label="Heat Mass Drift", color="#8c564b", edgecolor="black", linewidth=0.5)
    ax3.set_yscale("log")
    ax3.set_ylim(5e-10, 6.0)
    ax3.set_xticks(xs)
    ax3.set_xticklabels(slbls)
    ax3.set_ylabel("Error vs FP64 Reference (log)")
    ax3.set_title("C. N2 1D Heat PDE (M=128, 20k steps)")
    ax3.legend(loc="upper right", fontsize=7.5, framealpha=0.95)

    out = FIG_DIR / "fig03_n1_n2_streaming_and_ode_pde.png"
    fig.savefig(out, bbox_inches="tight")
    plt.close(fig)
    return out


def plot_fig04_n3_outliers(s2: Dict[str, Any]) -> Path:
    n3 = s2["n3_outlier_shared_exp"]
    strats = [
        ("Plain_Block32", "Plain Block-32", "#7f7f7f"),
        ("Outlier_Split_1p56pct", "Outlier Split 1.56%", "#1f77b4"),
        ("Outlier_Split_3p12pct", "Outlier Split 3.12%", "#17becf"),
        ("Hadamard_FWHT", "Hadamard FWHT (0B extra)", "#2ca02c"),
    ]
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.4, 4.8), constrained_layout=True)

    tkeys = [
        ("act_norm1_T512_d768", "RMSNorm1\n(κ₄=100.9)"),
        ("act_silu_T512_ff2048", "SwiGLU SiLU\n(κ₄=22.5)"),
        ("mla_kv_T512_d768", "MLA K/V\n(T=512, κ₄=3.2)"),
        ("mla_kv_T2048_d768", "MLA K/V\n(T=2048, κ₄=3.2)"),
    ]
    x = np.arange(len(tkeys))
    w = 0.19
    for idx, (sk, slbl, col) in enumerate(strats):
        vals = [n3[tk]["MXFP4_E2M1"][sk]["rel_l2_err"] for tk, _ in tkeys]
        ax1.bar(x + (idx - 1.5) * w, vals, width=w, label=slbl, color=col, edgecolor="black", linewidth=0.5)
    ax1.set_xticks(x)
    ax1.set_xticklabels([lbl for _, lbl in tkeys])
    ax1.set_ylabel("MXFP4 (E2M1) Tensor Relative L2 Error")
    ax1.set_title("A. N3 Shared-Exp Outlier Handling Across Real BCIR Tensors (MXFP4)")
    ax1.legend(loc="upper right", framealpha=0.95)

    # Panel B: Clean grouped bar chart of Real-Prefill MLA KV (T=2048) Attention-Output Rel L2 Error across 4 MX formats
    fmts = ["MXINT8", "MXFP8_E4M3", "MXFP6_E2M3", "MXFP4_E2M1"]
    flbls = ["MXINT8\n(8.25 bpw)", "MXFP8_E4M3\n(8.25 bpw)", "MXFP6_E2M3\n(6.25 bpw)", "MXFP4_E2M1\n(4.25 bpw)"]
    xf = np.arange(len(fmts))
    for idx, (sk, slbl, col) in enumerate(strats):
        vals = [n3["mla_kv_T2048_d768"][f][sk]["attn_out_rel_l2"] for f in fmts]
        bars = ax2.bar(xf + (idx - 1.5) * w, vals, width=w, label=slbl, color=col, edgecolor="black", linewidth=0.5)
        if sk in ("Plain_Block32", "Hadamard_FWHT"):
            for bar, f in zip(bars, fmts):
                ms = n3["mla_kv_T2048_d768"][f][sk]["encode_decode_us"] / 1000.0
                ax2.text(
                    bar.get_x() + bar.get_width() / 2.0,
                    bar.get_height() * 1.12,
                    f"{ms:.0f}ms",
                    ha="center",
                    va="bottom",
                    fontsize=6.8,
                    color=col,
                    fontweight="bold",
                )
    ax2.set_yscale("log")
    ax2.set_ylim(5e-3, 1.5)
    ax2.set_xticks(xf)
    ax2.set_xticklabels(flbls)
    ax2.set_ylabel("Downstream Attention Output Rel L2 Error (log)")
    ax2.set_title("B. N3 Real-Prefill MLA KV (T=2048): Attn Fidelity & C11 Latency (ms)")
    ax2.legend(loc="upper left", fontsize=7.6, framealpha=0.95)

    out = FIG_DIR / "fig04_n3_outlier_shared_exp_real_kv.png"
    fig.savefig(out, bbox_inches="tight")
    plt.close(fig)
    return out


def plot_fig05_n4_quire_and_tile(s2: Dict[str, Any]) -> Path:
    n4c = s2["n4_reference_and_fallbacks"]["n4c_posit_quire_vs_kulisch"]
    n4d = s2["n4_reference_and_fallbacks"]["n4d_tile_aedaci_crossover"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.4, 4.8), constrained_layout=True)

    ks = [r["target_log10_kappa"] for r in n4c]
    series = [
        ("rel_err_f32_naive", "FP32 Naive", "#d62728", "o", "-"),
        ("rel_err_f32_neumaier", "FP32 Neumaier", "#ff7f0e", "s", "--"),
        ("rel_err_f64", "IEEE FP64", "#9467bd", "^", "-."),
        ("rel_err_kulisch", "IEEE-FP32 Kulisch 1024b", "#1f77b4", "D", "-"),
        ("rel_err_posit32_quire", "Posit(32,2) + 512b Quire", "#2ca02c", "*", ":"),
    ]
    for key, lbl, col, mk, ls in series:
        ys = [max(r[key], 1e-16) for r in n4c]
        ax1.plot(ks, ys, color=col, marker=mk, linestyle=ls, linewidth=1.8, markersize=6, label=lbl)
    ax1.set_yscale("log")
    ax1.set_xticks(ks)
    ax1.set_xticklabels([f"10^{k}" for k in ks])
    ax1.set_xlabel("Dot-Product Condition Number κ")
    ax1.set_ylabel("Relative Error vs Exact Rational (floor 10⁻¹⁶)")
    ns_k = float(np.median([r["ns_per_elem_kulisch"] for r in n4c]))
    ns_q = float(np.median([r["ns_per_elem_posit_quire"] for r in n4c]))
    ns_64 = float(np.median([r["ns_per_elem_f64"] for r in n4c]))
    ax1.set_title(f"A. N4C Posit+Quire ({ns_q:.0f}ns) vs Kulisch ({ns_k:.1f}ns) vs FP64 ({ns_64:.1f}ns)")
    ax1.set_ylim(3e-17, 5.0)
    ax1.legend(loc="upper left", fontsize=7.6, framealpha=0.95)

    tiles = sorted({r["tile_size"] for r in n4d})
    fracs = sorted({r["ill_frac"] for r in n4d})
    grid = np.zeros((len(tiles), len(fracs)))
    for r in n4d:
        ti = tiles.index(r["tile_size"])
        fi = fracs.index(r["ill_frac"])
        grid[ti, fi] = r["speedup_tile_vs_f64"]

    im = ax2.imshow(grid, aspect="auto", cmap="RdYlGn", vmin=0.55, vmax=1.35, origin="lower")
    for ti in range(len(tiles)):
        for fi in range(len(fracs)):
            v = grid[ti, fi]
            ax2.text(fi, ti, f"{v:.2f}×", ha="center", va="center", fontsize=8.0, color="black", fontweight="bold" if v >= 1.0 else "normal")
    ax2.set_xticks(range(len(fracs)))
    ax2.set_xticklabels([f"{int(round(f*100))}%" for f in fracs])
    ax2.set_yticks(range(len(tiles)))
    ax2.set_yticklabels([str(t) for t in tiles])
    ax2.set_xlabel("Ill-Conditioned Tile Fraction (p_ill)")
    ax2.set_ylabel("Tile Size (dots per guard boundary)")
    k_rows = s2["n4_reference_and_fallbacks"]["n4d_tile_aedaci_vs_kulisch_derived"]
    k_lo = next(r["speedup_vs_always_kulisch"] for r in k_rows if abs(r["ill_frac"] - 0.05) < 1e-9)
    k_hi = next(r["speedup_vs_always_kulisch"] for r in k_rows if abs(r["ill_frac"] - 0.0) < 1e-9)
    ax2.set_title(f"B. N4D Tile-AEDACI vs FP64 (Real Escalation; vs Kulisch {k_lo:.1f}–{k_hi:.1f}×)")
    cbar = fig.colorbar(im, ax=ax2, shrink=0.9)
    cbar.set_label("Speedup vs Always-FP64 (>1.0× = faster)")

    out = FIG_DIR / "fig05_n4_quire_kulisch_and_tile_crossover.png"
    fig.savefig(out, bbox_inches="tight")
    plt.close(fig)
    return out


def plot_fig06_g1_g2(s0: Dict[str, Any], s3: Dict[str, Any]) -> Path:
    ap_rows = s0["g1_exact_invariants"]["apollonian_deterministic_t0_to_t7"]
    g2 = s3["g2_matched_budget_topologies"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.4, 4.8), constrained_layout=True)

    ts = [r["generation_t"] for r in ap_rows]
    vs = [r["n_nodes"] for r in ap_rows]
    es = [r["n_edges"] for r in ap_rows]
    cl = [r["avg_clustering"] for r in ap_rows]
    ax1.semilogy(ts, vs, "o-", color="#1f77b4", linewidth=2, label="Vertices V_t = (3^t+5)/2")
    ax1.semilogy(ts, es, "s-", color="#ff7f0e", linewidth=2, label="Edges E_t = 3V_t - 6")
    ax1.set_xlabel("Apollonian Generation t")
    ax1.set_ylabel("Exact Count (log scale)")
    ax1.set_title("A. G1 Exact Apollonian Growth (t=0..7, V_7=1,096, E_7=3,282)")
    ax1b = ax1.twinx()
    ax1b.plot(ts, cl, "D--", color="#2ca02c", linewidth=1.8, label="Avg. Clustering C_t")
    ax1b.set_ylabel("Mean Local Clustering Coefficient", color="#2ca02c")
    ax1b.set_ylim(0.5, 1.06)
    lines1, labels1 = ax1.get_legend_handles_labels()
    lines2, labels2 = ax1b.get_legend_handles_labels()
    ax1.legend(lines1 + lines2, labels1 + labels2, loc="center left", framealpha=0.95)

    fams = ["apollonian_det", "apollonian_rand", "expander", "preferential_attachment", "local_strided"]
    flbls = ["Apollonian\n(Det, d=3)", "Apollonian\n(Rand, d=5)", "Sparse\nExpander (d=4)", "Preferential\nAttach (d=4)", "Local +\nStrided (d=14)"]
    x = np.arange(len(fams))
    lm_ce = [g2[f]["lm_real_text"]["test_ce_mean"] for f in fams]
    lm_sd = [g2[f]["lm_real_text"]["test_ce_std"] for f in fams]
    rc_ac = [g2[f]["long_range_recall"]["test_recall_acc_mean"] * 100.0 for f in fams]
    rc_sd = [g2[f]["long_range_recall"]["test_recall_acc_std"] * 100.0 for f in fams]

    w = 0.36
    b1 = ax2.bar(x - w / 2, lm_ce, yerr=lm_sd, capsize=3, width=w, color="#4c78a8", edgecolor="black", linewidth=0.5, label="Real LM Test CE (nats, ↓ better)")
    ax2.set_ylim(2.94, 3.16)
    ax2.set_ylabel("Real GPT-Data LM Test CE (nats)", color="#4c78a8")
    ax2.set_xticks(x)
    ax2.set_xticklabels(flbls)
    ax2.set_title("B. G2 Matched-Budget Topologies (V=43, E=123, 3 Seeds)")
    ax2b = ax2.twinx()
    b2 = ax2b.bar(x + w / 2, rc_ac, yerr=rc_sd, capsize=3, width=w, color="#54a24b", edgecolor="black", linewidth=0.5, label="2-Hop Long-Range Recall Acc (%, ↑ better)")
    ax2b.axhline(12.5, color="#54a24b", linestyle=":", linewidth=1.1, alpha=0.8)
    ax2b.set_ylabel("Long-Range Recall Accuracy (%)", color="#54a24b")
    ax2b.set_ylim(0, 48)
    ax2.legend(handles=[b1, b2], loc="upper right", fontsize=7.6, framealpha=0.95)

    out = FIG_DIR / "fig06_g1_g2_geometric_topologies.png"
    fig.savefig(out, bbox_inches="tight")
    plt.close(fig)
    return out


def plot_fig07_g3_g4(s3: Dict[str, Any]) -> Path:
    g3 = s3["g3_adaptive_growth"]
    g4 = s3["g4_dual_graph_and_persistence"]["Selective_Apollonian_FaceSplit"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.4, 4.8), constrained_layout=True)

    regs = [
        ("Fixed_Small", "Fixed Small (H=16)", "#7f7f7f", "o", (12, 8)),
        ("RigL_Rewire", "RigL Rewire (H=16)", "#ff7f0e", "s", (12, -4)),
        ("Selective_Apollonian_FaceSplit", "Selective Apollonian\n(16→28, incl. probe)", "#2ca02c", "*", (-175, 42)),
        ("Net2Net_Widen", "Net2Net Widen (16→28)", "#9467bd", "D", (-178, -24)),
        ("Fixed_Large", "Fixed Large (H=28)", "#1f77b4", "^", (-78, 56)),
    ]
    for rkey, lbl, col, mk, offset in regs:
        d = g3[rkey]
        ax1.errorbar(
            d["total_mflops_mean"],
            d["heldout_test_ce_mean"],
            yerr=d["heldout_test_ce_std"],
            fmt=mk,
            color=col,
            markersize=11 if mk == "*" else 7.5,
            capsize=4,
            markeredgecolor="black",
            label=lbl.replace("\n", " "),
        )
        ax1.annotate(
            f"{lbl.splitlines()[0]} ({d['heldout_test_ce_mean']:.3f})",
            xy=(d["total_mflops_mean"], d["heldout_test_ce_mean"]),
            xytext=offset,
            textcoords="offset points",
            fontsize=7.6,
            arrowprops=dict(arrowstyle="->", color=col, lw=0.75, shrinkA=2, shrinkB=4),
            bbox=dict(boxstyle="round,pad=0.2", fc="white", ec=col, alpha=0.9, lw=0.7),
        )
    ax1.set_xlim(1420, 3180)
    ax1.set_ylim(3.095, 3.268)
    ax1.set_xlabel("Inclusive Total Compute: Train + Probe/Select (MFLOPs)")
    ax1.set_ylabel("Held-Out Test Cross-Entropy (nats, 3 seeds)")
    ax1.set_title("A. G3 Adaptive Growth on Strict Val→Select / Held-Out Test Split")
    ax1.legend(loc="upper right", fontsize=7.4, framealpha=0.95)

    steps = [c["step"] for c in g4]
    er_real = [c["real"]["effective_rank"] for c in g4]
    er_shuf = [c["shuffled_sample_control"]["effective_rank"] for c in g4]
    h0_real = [c["real"]["h0_total_persistence"] for c in g4]
    h0_shuf = [c["shuffled_sample_control"]["h0_total_persistence"] for c in g4]

    ax2.plot(steps, er_real, "o-", color="#1f77b4", linewidth=2, label="Eff. Rank (Real)")
    ax2.plot(steps, er_shuf, "o--", color="#1f77b4", alpha=0.45, linewidth=1.4, label="Eff. Rank (Shuffled Null)")
    ax2.plot(steps, h0_real, "s-", color="#d62728", linewidth=2, label="VR H₀ Total Pers. (Real)")
    ax2.plot(steps, h0_shuf, "s--", color="#d62728", alpha=0.45, linewidth=1.4, label="VR H₀ Pers. (Shuffled Null)")
    ax2.axvline(140, color="gray", linestyle=":", linewidth=1.2, label="Face-Split Growth (Step 140)")
    ax2.set_ylim(-1.5, 33.5)
    ax2.set_xlabel("Training Step")
    ax2.set_ylabel("Effective Rank / VR H₀ Total Persistence")
    ax2.set_title("B. G4 Persistent Homology & Rank vs Shuffled-Activation Control")
    ax2.legend(loc="upper left", fontsize=7.3, ncol=2, framealpha=0.95)

    out = FIG_DIR / "fig07_g3_g4_adaptive_growth_and_persistence.png"
    fig.savefig(out, bbox_inches="tight")
    plt.close(fig)
    return out


def plot_fig08_50m_sweep(s4: Dict[str, Any]) -> Path:
    pols = s4["policies"]
    n_m = s4["model_spec"]["n_params"] / 1e6
    order = [
        ("FP32_Ref", "FP32 Reference", "#1f77b4", "-"),
        ("GraphAware_BCIR_G5", "Graph-Aware BCIR G5", "#2ca02c", "-"),
        ("BF16_Master_Kahan", "BF16 Master + Kahan", "#17becf", "--"),
        ("BF16_Master_PhiloxSR", "BF16 Master + Philox-SR", "#9467bd", "-."),
        ("BF16_Master_RNE", "BF16 Master RNE", "#d62728", ":"),
    ]
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.4, 4.8), constrained_layout=True)

    for pk, lbl, col, ls in order:
        runs = pols[pk]["per_seed"]
        toks = [pt["cum_tokens"] for pt in runs[0]["curve"]]
        mat = np.array([[pt["loss"] for pt in r["curve"]] for r in runs], dtype=np.float64)
        mu = mat.mean(axis=0)
        sd = mat.std(axis=0, ddof=1)
        ax1.plot(toks, mu, color=col, linestyle=ls, linewidth=2.0, label=lbl)
        ax1.fill_between(toks, mu - sd, mu + sd, color=col, alpha=0.14)
    ax1.set_xlabel("Cumulative Training Tokens (Equal-Token View)")
    ax1.set_ylabel("Training Cross-Entropy Loss (nats, 3 seeds)")
    ax1.set_title(f"A. N6 {n_m:.2f}M Exact-AD Precision Sweep (3 Seeds × {pols['FP32_Ref']['steps']} Steps)")
    ax1.legend(loc="upper right", framealpha=0.95)

    for pk, lbl, col, ls in order:
        runs = pols[pk]["per_seed"]
        max_w = min(r["total_train_wall_s"] for r in runs)
        grid = np.linspace(runs[0]["curve"][0]["cum_wall_s"], max_w, 36)
        imat = np.array(
            [np.interp(grid, [pt["cum_wall_s"] for pt in r["curve"]], [pt["loss"] for pt in r["curve"]]) for r in runs]
        )
        mu = imat.mean(axis=0)
        ax2.plot(grid, mu, color=col, linestyle=ls, linewidth=2.0, label=f"{lbl} ({pols[pk]['tok_per_s_mean']:.1f} tok/s)")
    ax2.axvline(s4["equal_wall_time_budget_s"], color="black", linestyle=":", linewidth=1.2, label=f"Equal-Wall Cutoff ({s4['equal_wall_time_budget_s']:.0f}s)")
    ax2.set_xlabel("Cumulative Training Wall Time (seconds, 2-core Xeon)")
    ax2.set_ylabel("Training Cross-Entropy Loss (nats)")
    ax2.set_title(f"B. N6 {n_m:.2f}M Equal-Wall-Time Convergence Comparison")
    ax2.legend(loc="upper right", fontsize=7.5, framealpha=0.95)

    out = FIG_DIR / "fig08_n6_50m_multiseed_precision_sweep.png"
    fig.savefig(out, bbox_inches="tight")
    plt.close(fig)
    return out


def build_manifest() -> Path:
    entries: List[Dict[str, Any]] = []
    for sub in ("src", "results", "figures"):
        base = STUDY_DIR / sub
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts:
                rel = p.relative_to(STUDY_DIR).as_posix()
                h = hashlib.sha256(p.read_bytes()).hexdigest()
                entries.append({"path": rel, "bytes": p.stat().st_size, "sha256": h})
    readme = STUDY_DIR / "README.md"
    if readme.exists():
        entries.append({"path": "README.md", "bytes": readme.stat().st_size, "sha256": hashlib.sha256(readme.read_bytes()).hexdigest()})
    entries.sort(key=lambda e: e["path"])
    mpath = STUDY_DIR / "MANIFEST.json"
    save_json(mpath, {"study": "bcir-g5-precision-and-geometric-growth-study", "n_files": len(entries), "files": entries})
    return mpath


def main() -> None:
    s0 = _load("stage0_gate0_verify.json")
    s1 = _load("stage1_g5_graph_precision_and_bcir_layer.json")
    s2 = _load("stage2_streaming_ode_outliers_fallbacks.json")
    s3 = _load("stage3_geometric_growth_g2_g3_g4.json")
    s4 = _load("stage4_50m_multiseed_precision_sweep.json")

    figs = [
        plot_fig01_g5_small_graphs(s1),
        plot_fig02_g5_real_layer(s1),
        plot_fig03_n1_n2(s2),
        plot_fig04_n3_outliers(s2),
        plot_fig05_n4_quire_and_tile(s2),
        plot_fig06_g1_g2(s0, s3),
        plot_fig07_g3_g4(s3),
        plot_fig08_50m_sweep(s4),
    ]
    mpath = build_manifest()
    print(f"Stage 5 COMPLETE: generated {len(figs)} figures + {mpath}")
    for f in figs:
        print(f"  {f.name} ({f.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
