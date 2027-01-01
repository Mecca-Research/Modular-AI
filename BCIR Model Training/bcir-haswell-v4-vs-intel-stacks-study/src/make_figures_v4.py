#!/usr/bin/env python3
"""Generate publication-grade figures for the BCIR Haswell-EP v4 optimization study.

Produces 4 high-DPI (200 DPI) multi-panel figures under figures/:
  1. fig1_track3_v4_tropical_roofline.png  — Track 3 C/C++ microkernel roofline (KERN_16 v4, KERN_20 v4, KERN_13/19/21/22)
  2. fig2_track2_v4_q8kv_l3_decode.png     — Track 2 L3-cliff RSS vs tok/s, KERN_21 Q8_0 KV context curves & leaderboard vs ggml v1.2.0
  3. fig3_track1_v4_ndtmem_vs_jax.png      — Track 1A/1B/1C NDT-MEM + ring training speed, RSS & E2E wall vs JAX 0.12.2
  4. fig4_haswell_v4_ablations_pruning.png — Selective THP / 1-Layer Ring / KERN_22 ablations + KERN_16 Tropical pruning audit
"""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

WORK = Path(__file__).resolve().parent.parent
_ARCHIVED_V3_RES = WORK.parent / "bcir-haswell-v3-vs-intel-stacks-study" / "results"
_ARCHIVED_V2_RES = WORK.parent / "bcir-intel-avx2-vs-jax-openvino-ggml-ort-study" / "results"
_FALLBACK_V3_RES = Path(
    "/home/antigravity/Mecca-Research/Modular-AI/BCIR Model Training/"
    "bcir-haswell-v3-vs-intel-stacks-study/results"
)
_FALLBACK_V2_RES = WORK.parent / "intel_avx2_bench_work" / "results"
V3_RES = _ARCHIVED_V3_RES if _ARCHIVED_V3_RES.exists() else _FALLBACK_V3_RES
V2_RES = _ARCHIVED_V2_RES if _ARCHIVED_V2_RES.exists() else _FALLBACK_V2_RES
RES = WORK / "results"
FIGS = WORK / "figures"
FIGS.mkdir(parents=True, exist_ok=True)

plt.rcParams.update({
    "font.family": "DejaVu Sans",
    "font.size": 9.5,
    "axes.titlesize": 10.5,
    "axes.titleweight": "bold",
    "axes.labelsize": 9.5,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.grid": True,
    "grid.alpha": 0.25,
    "grid.linestyle": "--",
    "legend.frameon": True,
    "legend.framealpha": 0.94,
    "figure.dpi": 200,
})

C_V4   = "#0B6E4F"
C_Q8   = "#009E73"
C_Q8KV = "#00441B"
C_V3   = "#2B8CBE"
C_MKL  = "#D95F02"
C_DNN  = "#7570B3"
C_GGML = "#E6AB02"
C_JAX  = "#C0392B"
C_PINK = "#E7298A"
C_GRAY = "#666666"


def load(p: Path):
    return json.loads(p.read_text())


def make_fig1(t3_v4, t3_v3):
    fig, axes = plt.subplots(1, 3, figsize=(18.8, 5.5))
    fig.subplots_adjust(wspace=0.29, left=0.050, right=0.988, top=0.84, bottom=0.19)
    fig.suptitle(
        "Track 3 Direct C/C++ Microkernel Roofline — Haswell-EP v4 vs. PR #886 v3, Intel oneMKL 2026.0.3 & oneDNN 3.15.0 (2T)",
        fontsize=12.5, fontweight="bold", y=0.97,
    )

    # Panel A: KERN_16 v4 Flash GQA (L2 24 KiB Slabs + Tropical 4-Corner Pruning)
    ax = axes[0]
    by4 = {r["shape"]: r for r in t3_v4["kern16_flash_gqa"]}
    by3 = {r["shape"]: r for r in t3_v3["kern16_flash_gqa"]}
    shapes = ["L1_B8_T256_H4_KV2", "L1_SHARP_T256_SUBNORM", "PR869_B8_T512_H8_KV2", "L1_TROP_CLUSTER_T256"]
    slabels = ["L1 B8×T256\n(dense)", "L1 B8×T256\n(sharp 6×)", "PR869 B8×T512\n(dense)", "L1 B8×T256\n(67.6% Trop.)"]
    x = np.arange(len(shapes))
    w = 0.20

    sp_v3    = [by3[s]["bcir_tot_2t_ms"] / by4[s]["bcir_tot_2t_ms"] if s in by3 else 0.0 for s in shapes]
    sp_graph = [by4[s]["speedup_fwd_vs_onednn_graph"] for s in shapes]
    sp_prim  = [by4[s]["speedup_tot_vs_onednn_prim"] for s in shapes]
    sp_mkl   = [min(by4[s]["speedup_tot_vs_mkl"], 5.2) for s in shapes]

    b1 = ax.bar(x - 1.5*w, sp_v3,    w, label="vs PR #886 v3 (Tot)", color=C_V3)
    b2 = ax.bar(x - 0.5*w, sp_graph, w, label="vs oneDNN Graph (Fwd)", color=C_DNN)
    b3 = ax.bar(x + 0.5*w, sp_prim,  w, label="vs oneDNN Prim (Tot)", color=C_PINK)
    b4 = ax.bar(x + 1.5*w, sp_mkl,   w, label="vs oneMKL (Tot, cap 5.2×)", color=C_MKL)
    ax.axhline(1.0, color="#333333", linestyle=":", linewidth=1.0)
    for idx, bars in enumerate((b1, b2, b3, b4)):
        for j, bar in enumerate(bars):
            h = bar.get_height()
            if h <= 0.01:
                continue
            txt = "193.5×*" if (idx == 3 and j == 3) else f"{h:.2f}×"
            ax.text(bar.get_x() + bar.get_width()/2, h + 0.06, txt, ha="center", va="bottom",
                    fontsize=6.8, fontweight="bold")
    ax.set_xticks(x)
    ax.set_xticklabels(slabels, fontsize=8.0)
    ax.set_ylabel("BCIR KERN_16 v4 Speedup (×, higher is better)")
    ax.set_ylim(0, 6.0)
    ax.set_title("A. KERN_16 v4 Flash GQA (L2 Slabs + Tropical Pruning)")
    ax.legend(loc="upper left", fontsize=7.0)
    ax.text(
        0.02, 0.72,
        f"Dense: L1={by4['L1_B8_T256_H4_KV2']['bcir_fwd_2t_ms']:.2f}/{by4['L1_B8_T256_H4_KV2']['bcir_tot_2t_ms']:.1f}ms, "
        f"P869={by4['PR869_B8_T512_H8_KV2']['bcir_fwd_2t_ms']:.1f}/{by4['PR869_B8_T512_H8_KV2']['bcir_tot_2t_ms']:.1f}ms\n"
        f"Clustered: 1.79/5.91ms (*MKL 1144ms subnormal trap)\n0 B heap vs 256 MiB O(T²); 0/0/0/0 1T==2T",
        transform=ax.transAxes, va="top", fontsize=6.9,
        bbox=dict(boxstyle="round,pad=0.3", facecolor="#F0FAF5", edgecolor=C_V4, alpha=0.92),
    )

    # Panel B: KERN_20 v4 Prepack SGEMM vs v3, oneDNN 3.15.0 & oneMKL 2026.0.3
    ax = axes[1]
    g4 = t3_v4["kern0_kern20_sgemm"]
    g3 = {r["shape"]: r for r in t3_v3["kern0_kern20_sgemm"]}
    glabels = [r["shape"].replace("L1_", "L1\n").replace("PR869_", "P869\n") for r in g4]
    xg = np.arange(len(g4))
    wg = 0.20
    gf_v3  = [g3[r["shape"]]["bcir_prepack_2t_gflops"] for r in g4]
    gf_v4  = [r["bcir_prepack_2t_gflops"] for r in g4]
    gf_mkl = [r["mkl_2t_gflops"] for r in g4]
    gf_dnn = [r["onednn_2t_gflops"] for r in g4]

    ax.bar(xg - 1.5*wg, gf_v3,  wg, label="PR #886 v3 Prepack", color=C_V3)
    b_v4 = ax.bar(xg - 0.5*wg, gf_v4,  wg, label="BCIR v4 Prepack (2×K LSD)", color=C_V4)
    ax.bar(xg + 0.5*wg, gf_mkl, wg, label="oneMKL 2026.0.3", color=C_MKL)
    ax.bar(xg + 1.5*wg, gf_dnn, wg, label="oneDNN 3.15.0", color=C_DNN)
    ax.axhline(147.2, color="#B2182B", linestyle="--", linewidth=1.1, label="Haswell 2T Peak (147.2 GF)")
    for idx, bar in enumerate(b_v4):
        h = bar.get_height()
        y_off = 6.2 if idx == 1 else 2.2
        ax.text(bar.get_x() + bar.get_width()/2, h + y_off, f"{h:.1f}", ha="center", va="bottom",
                fontsize=7.3, fontweight="bold", color=C_V4,
                bbox=dict(boxstyle="round,pad=0.12", facecolor="white", edgecolor="none", alpha=0.85))
    ax.annotate("MKL: 29,828 1T≠2T\n(BCIR v4: 0 diffs)", xy=(2 + 0.5*wg, gf_mkl[2]), xytext=(2.45, 162),
                fontsize=7.0, fontweight="bold", color="#990000", ha="center",
                arrowprops=dict(arrowstyle="->", color="#990000", lw=0.9))
    ax.set_xticks(xg)
    ax.set_xticklabels(glabels, fontsize=8.0)
    ax.set_ylabel("2T Throughput (GFLOP/s)")
    ax.set_ylim(0, 184)
    ax.set_title("B. KERN_20 v4 SGEMM (Up to 142.2 GF = 96.6% Peak!)")
    ax.legend(loc="lower right", fontsize=6.9, ncol=2)

    # Panel C: v4 New & Upgraded Primitives (clean 3-line non-overlapping x labels)
    ax = axes[2]
    k13 = {r["shape"]: r for r in t3_v4["kern13_ce"]}
    k21 = t3_v4["kern8_18_21_decode"]
    k22 = {r["shape"]: r for r in t3_v4["kern22_lmh_ce_strip"]}
    k19 = {r["shape"]: r for r in t3_v4["kern19_q8_gemv"]["gemv_shapes"]}
    k17 = t3_v4["kern14_15_17"]["kern17_q15_topk"]

    items = [
        ("KERN_13 v4\nCE L1\nvs oneDNN",       k13["L1_2048x4096"]["speedup_vs_onednn_2t"],       C_V4,   "5.63ms\n(7.3× MKL)"),
        ("KERN_13 v4\nCE P869\nvs oneDNN",     k13["PR869_4096x8192"]["speedup_vs_onednn_2t"],    C_V4,   "23.1ms\n(6.6× MKL)"),
        ("KERN_19 v4\nQ8 LMH\nvs MKL",         k19["L1_LMH_4096x256"]["q8_vs_mkl"],               C_Q8,   "30.4µs\n(3.03× FP32)"),
        ("KERN_21\nQ8 KV\nvs F16C KV",         k21["kern8_f16c_2t_us"] / k21["kern21_q8_2t_us"],  C_Q8KV, "177.1µs\n(1.13 MiB)"),
        ("KERN_22\nStrip384\nvs MKL",          k22["L1_M2048_D256_V4096"]["speedup_vs_mkl"],      C_V3,   "6 vs 64MiB\n(1.04× DNN)"),
        ("KERN_17 v4\nQ15 d256\nvs MKL",       k17["dim256_speedup_vs_mkl_fp32"],                 C_DNN,  "518µs\n(exact i64)"),
    ]
    xp = np.arange(len(items))
    vals = [x[1] for x in items]
    cols = [x[2] for x in items]
    bars = ax.bar(xp, vals, width=0.56, color=cols)
    ax.axhline(1.0, color="#333333", linestyle=":", linewidth=1.0)
    for bar, (_, v, _, note) in zip(bars, items):
        ax.text(bar.get_x() + bar.get_width()/2, v + 0.06, f"{v:.2f}×\n{note}",
                ha="center", va="bottom", fontsize=6.7, fontweight="bold")
    ax.set_xticks(xp)
    ax.set_xticklabels([x[0] for x in items], fontsize=7.0)
    ax.set_ylabel("Speedup Ratio (×, higher is better)")
    ax.set_ylim(0, 3.65)
    ax.set_title("C. v4 Primitives: Estrin exp2, Q8 KV, NDT-MEM & Early-Exit")

    out = FIGS / "fig1_track3_v4_tropical_roofline.png"
    fig.savefig(out, dpi=200)
    plt.close(fig)
    print(f"WROTE {out}")


def make_fig2(t2_v4):
    fig, axes = plt.subplots(1, 3, figsize=(19.4, 5.6))
    fig.subplots_adjust(wspace=0.40, left=0.048, right=0.988, top=0.84, bottom=0.16)
    fig.suptitle(
        "Track 2 Zero-Python Pure C/C++ 4K Cached Decode — BCIR v4 (incl. KERN_21 Q8_0 KV) vs. llama.cpp / ggml v1.2.0 (2T, ORT/OV Dropped)",
        fontsize=12.2, fontweight="bold", y=0.97,
    )

    by4 = {r["engine"]: r for r in t2_v4["rows"]}

    # Panel A: Peak RSS vs 4K Mean tok/s across the 45 MiB L3 Cliff (zero label overlap!)
    ax = axes[0]
    ax.axvspan(0, 45.0, color="#E8F8F0", alpha=0.72, zorder=0)
    ax.axvline(45.0, color="#C0392B", linestyle="--", linewidth=1.5, zorder=1)
    ax.text(47.5, 1650, "45 MiB Shared L3\nCapacity Cliff", color="#C0392B", fontsize=8.0, fontweight="bold", va="top")
    ax.text(22.5, 95, "100% L3-Resident\nZero-DRAM Decode", color=C_V4, fontsize=7.8, fontweight="bold", ha="center")

    pts = [
        ("ggml 1.2\nFP32",          by4["ggml_v1.2.0_FP32"],                       C_GGML,    "s", (-10, 10)),
        ("ggml 1.2\nF16C",          by4["ggml_v1.2.0_F16C"],                       "#B8860B", "^", (-14, 12)),
        ("BCIR v4\nB0 FP32",        by4["bcir_c11_v4_B0_GQA_v4_f32"],              "#4292C6", "s", (10, -6)),
        ("BCIR v4\nB0 F16C",        by4["bcir_c11_v4_B0_GQA_v4_f16"],              C_V3,      "o", (-46, -24)),
        ("BCIR v4\nB0 Q8+KV32",     by4["bcir_c11_v4_B0_GQA_v4_q8_kv32"],          C_Q8,      "D", (12, -16)),
        ("BCIR v4\nB0 Q8+KV16",     by4["bcir_c11_v4_B0_GQA_v4_q8_kv16"],          C_V4,      "P", (-64, -10)),
        ("BCIR v4\nB0 Q8+Q8KV",     by4["bcir_c11_v4_B0_GQA_v4_q8_kv8"],           C_Q8KV,    "*", (-62, 12)),
        ("BCIR v4\nWG11 Q8+Q8KV",   by4["bcir_c11_v4_WG11_gNorm_t1_v4_q8_kv8"],    "#238B45", "h", (10, -6)),
        ("BCIR v4\nMWMG Q8+Q8KV",   by4["bcir_c11_v4_MWMG_Hybrid_v4_q8_kv8"],      C_Q8KV,    "*", (10, -10)),
        ("BCIR v4\nTriad Q8+Q8KV",  by4["bcir_c11_v4_Triad_GW_UniSLM_v4_q8_kv8"],  "#1B9E77", "^", (10, 6)),
    ]
    max_y = max(r["mean_4k_tok_s"] for _, r, _, _, _ in pts)
    for lbl, r, col, mk, (dx, dy) in pts:
        sz = 135 if mk == "*" else 68
        ax.scatter(r["peak_rss_mib"], r["mean_4k_tok_s"], color=col, marker=mk, s=sz, zorder=4, edgecolors="white", linewidths=0.6)
        ax.annotate(lbl, (r["peak_rss_mib"], r["mean_4k_tok_s"]), xytext=(dx, dy),
                    textcoords="offset points", fontsize=6.9, fontweight="bold" if "v4" in lbl else "normal", color=col,
                    bbox=dict(boxstyle="round,pad=0.10", facecolor="white", edgecolor="none", alpha=0.72))
    ax.set_xlabel("True Single-Model Serving Peak RSS (MiB, lower is better)")
    ax.set_ylabel("4K Mean Autoregressive Decode (tok/s)")
    ax.set_xlim(0, 138)
    ax.set_ylim(0, max_y * 1.18)
    ax.set_title("A. Crossing the 45 MiB Shared L3 Cliff (RSS vs. tok/s)")

    # Panel B: Context Scaling Curve (B0_GQA ctx = 64..4096)
    ax = axes[1]
    ctxs = [64, 256, 1024, 2048, 4096]
    curves = [
        (f"BCIR v4 Q8+Q8KV KERN_21 ({by4['bcir_c11_v4_B0_GQA_v4_q8_kv8']['mean_4k_tok_s']:.0f})",  by4["bcir_c11_v4_B0_GQA_v4_q8_kv8"],  C_Q8KV, "-",  "*"),
        (f"BCIR v4 Q8+KV16 ({by4['bcir_c11_v4_B0_GQA_v4_q8_kv16']['mean_4k_tok_s']:.0f})",         by4["bcir_c11_v4_B0_GQA_v4_q8_kv16"], C_Q8,   "--", "^"),
        (f"BCIR v4 Q8+KV32 ({by4['bcir_c11_v4_B0_GQA_v4_q8_kv32']['mean_4k_tok_s']:.0f})",         by4["bcir_c11_v4_B0_GQA_v4_q8_kv32"], C_V4,   "-",  "o"),
        (f"BCIR v4 F16C+KV16 ({by4['bcir_c11_v4_B0_GQA_v4_f16']['mean_4k_tok_s']:.0f})",           by4["bcir_c11_v4_B0_GQA_v4_f16"],     C_V3,   "--", "d"),
        (f"BCIR v4 FP32 ({by4['bcir_c11_v4_B0_GQA_v4_f32']['mean_4k_tok_s']:.0f})",                by4["bcir_c11_v4_B0_GQA_v4_f32"],     "#6BAED6", "-", "v"),
        (f"ggml v1.2 F16C ({by4['ggml_v1.2.0_F16C']['mean_4k_tok_s']:.0f})",                       by4["ggml_v1.2.0_F16C"],              C_GGML, "-.", "s"),
        (f"ggml v1.2 FP32 ({by4['ggml_v1.2.0_FP32']['mean_4k_tok_s']:.0f})",                       by4["ggml_v1.2.0_FP32"],              "#A6761D", ":", "o"),
    ]
    max_cy = 0.0
    for lbl, r, col, ls, mk in curves:
        ys = [r["tok_s_at_ctx"][str(c)] for c in ctxs]
        max_cy = max(max_cy, max(ys))
        ax.plot(ctxs, ys, label=lbl, color=col, linestyle=ls, marker=mk, markersize=5.2 if mk == "*" else 4.2, linewidth=1.8)
    ax.set_xscale("log", base=2)
    ax.set_xticks(ctxs)
    ax.set_xticklabels([str(c) for c in ctxs])
    ax.set_xlabel("Cached Context Length (tokens)")
    ax.set_ylabel("Windowed Decode Throughput (tok/s)")
    ax.set_ylim(0, max_cy * 1.15)
    ax.set_title("B. B0_GQA Context Scaling (ctx = 64 → 4,096)")
    ax.legend(loc="upper right", fontsize=6.9)

    # Panel C: Strictly Sorted Horizontal Leaderboard with RSS, KV MiB & Real ΔPPL
    ax = axes[2]
    lb_items = [
        ("BCIR v4 Triad Q8+Q8KV",   by4["bcir_c11_v4_Triad_GW_UniSLM_v4_q8_kv8"],   "#1B9E77"),
        ("BCIR v4 MWMG Q8+Q8KV",    by4["bcir_c11_v4_MWMG_Hybrid_v4_q8_kv8"],       C_Q8KV),
        ("BCIR v4 WG11 Q8+Q8KV",    by4["bcir_c11_v4_WG11_gNorm_t1_v4_q8_kv8"],     "#238B45"),
        ("BCIR v4 MWMG F16C",       by4["bcir_c11_v4_MWMG_Hybrid_v4_f16"],          C_V4),
        ("BCIR v4 B0 Q8+Q8KV",      by4["bcir_c11_v4_B0_GQA_v4_q8_kv8"],            C_Q8KV),
        ("BCIR v4 B0 Q8+KV16",      by4["bcir_c11_v4_B0_GQA_v4_q8_kv16"],           "#41AE76"),
        ("BCIR v4 B0 Q8+KV32",      by4["bcir_c11_v4_B0_GQA_v4_q8_kv32"],           C_Q8),
        ("BCIR v4 B0 F16C+KV16",    by4["bcir_c11_v4_B0_GQA_v4_f16"],               "#4292C6"),
        ("BCIR v4 B0 F16C+KV32",    by4["bcir_c11_v4_B0_GQA_v4_f16_kv32"],          C_V3),
        ("BCIR v4 B0 FP32",         by4["bcir_c11_v4_B0_GQA_v4_f32"],               "#6BAED6"),
        ("ggml v1.2 B0 F16C",       by4["ggml_v1.2.0_F16C"],                        C_GGML),
        ("ggml v1.2 B0 FP32",       by4["ggml_v1.2.0_FP32"],                        "#A6761D"),
    ]
    lb_items.sort(key=lambda item: item[1]["mean_4k_tok_s"])
    yl = np.arange(len(lb_items))
    vals = [r["mean_4k_tok_s"] for _, r, _ in lb_items]
    cols = [c for _, _, c in lb_items]
    bars = ax.barh(yl, vals, color=cols, height=0.72)
    ax.set_yticks(yl)
    ax.set_yticklabels([n for n, _, _ in lb_items], fontsize=7.5)
    ax.set_xlabel("4K Mean Decode Throughput (tok/s)")
    ax.set_xlim(0, max(vals) * 1.66)
    ax.set_title("C. Pure C/C++ 4K Decode Leaderboard (RSS, KV & ΔPPL)")
    for bar, (_, r, _) in zip(bars, lb_items):
        v = bar.get_width()
        dev = r.get("real_dev_eval")
        extra = f" | ΔPPL {dev['rel_ppl_delta_pct']:+.2f}%" if dev and "rel_ppl_delta_pct" in dev else ""
        ax.text(v + 25, bar.get_y() + bar.get_height()/2,
                f"{v:.0f} ({r['peak_rss_mib']:.0f}M/{r['kv_state_4k_mib']:.1f}K{extra})",
                va="center", fontsize=6.5, fontweight="bold" if v > 1100 else "normal")

    out = FIGS / "fig2_track2_v4_q8kv_l3_decode.png"
    fig.savefig(out, dpi=200)
    plt.close(fig)
    print(f"WROTE {out}")


def make_fig3(t1a_v4, t1a_v3, t1b_v4, t1b_v2, t1c_v4, t1c_v2):
    fig, axes = plt.subplots(1, 3, figsize=(18.4, 5.4))
    fig.subplots_adjust(wspace=0.28, left=0.052, right=0.985, top=0.84, bottom=0.20)
    fig.suptitle(
        "Track 1 Training — BCIR Haswell-EP v4 (NDT-MEM Strip + 1-Layer Ring + Selective THP) vs. PR #886 v3 & JAX 0.12.2 (2T)",
        fontsize=12.2, fontweight="bold", y=0.97,
    )

    def idx_1a(d):
        return {(r["suite"], r["arch"], r["engine"]): r for r in d["rows"]}

    m4 = idx_1a(t1a_v4)
    m3 = idx_1a(t1a_v3)

    cfgs = [
        ("L1_B8_T256_V4096",    "B0_GQA",          "L1\nB0"),
        ("L1_B8_T256_V4096",    "WG11_WedgeGQA",   "L1\nWG11"),
        ("L1_B8_T256_V4096",    "WG11_gNorm_t1",   "L1\nWG11g"),
        ("L1_B8_T256_V4096",    "MWMG_Hybrid",     "L1\nMWMG"),
        ("L1_B8_T256_V4096",    "Triad_GW_UniSLM", "L1\nTriad"),
        ("PR869_B8_T512_V8192", "B0_GQA",          "P869\nB0"),
        ("PR869_B8_T512_V8192", "WG11_gNorm_t1",   "P869\nWG11g"),
        ("PR869_B8_T512_V8192", "MWMG_Hybrid",     "P869\nMWMG"),
        ("PR869_B8_T512_V8192", "Triad_GW_UniSLM", "P869\nTriad"),
    ]
    x = np.arange(len(cfgs))
    w = 0.27

    # Panel A: Same-Session BCIR v4 vs JAX 0.12.2 Speedup + Absolute Throughput (no cross-session noise!)
    ax = axes[0]
    sp_v4 = [m4[(s, a, "BCIR_AVX2_V4")]["tok_s"] / m4[(s, a, "JAX_XLA_FP64REC")]["tok_s"] for s, a, _ in cfgs]
    tok_v4 = [m4[(s, a, "BCIR_AVX2_V4")]["tok_s"] for s, a, _ in cfgs]
    b_cols = [C_V4 if i < 5 else C_V3 for i in range(len(cfgs))]
    bars = ax.bar(x, sp_v4, width=0.58, color=b_cols)
    ax.axhline(1.0, color="#333333", linestyle=":", linewidth=1.0)
    for bar, sp, tk in zip(bars, sp_v4, tok_v4):
        ax.text(bar.get_x() + bar.get_width()/2, sp + 0.05, f"{sp:.2f}×\n({tk:.0f})", ha="center", va="bottom",
                fontsize=6.6, fontweight="bold", color="#1A1A1A")
    ax.set_xticks(x)
    ax.set_xticklabels([lbl for _, _, lbl in cfgs], fontsize=7.6)
    ax.set_ylabel("Same-Session Speedup vs. JAX 0.12.2 (×)")
    ax.set_ylim(0, 3.72)
    ax.set_title("A. Track 1A Same-Session Speedup vs. JAX (labels: tok/s)")
    from matplotlib.patches import Patch
    ax.legend(
        handles=[
            Patch(facecolor=C_V4, label="L1 B8×T256 (V=4K): 2,558–2,935 tok/s"),
            Patch(facecolor=C_V3, label="PR869 B8×T512 (V=8K): 1,232–1,359 tok/s"),
        ],
        loc="upper right", fontsize=6.9,
    )
    ax.text(
        0.015, 0.975,
        "vs PR #886 v3 absolute tok/s:\n"
        "• L1 B0: 2,490 → 2,884 (+15.8%)\n"
        "• P869 B0: 1,107 → 1,280 (+15.6%)\n"
        "• Init: 0.24–0.64s vs JAX 3.8–17.5s",
        transform=ax.transAxes, va="top", fontsize=6.6,
        bbox=dict(boxstyle="round,pad=0.28", facecolor="#F0FAF5", edgecolor=C_V4, alpha=0.94),
    )

    # Panel B: Peak RSS Comparison (BCIR v4 vs PR #886 v3 vs JAX 0.12.2)
    ax = axes[1]
    rss_v4 = [m4[(s, a, "BCIR_AVX2_V4")]["peak_rss_mib"] for s, a, _ in cfgs]
    rss_v3 = [m3[(s, a, "BCIR_AVX2_V3")]["peak_rss_mib"] for s, a, _ in cfgs]
    rss_j  = [m4[(s, a, "JAX_XLA_FP64REC")]["peak_rss_mib"] for s, a, _ in cfgs]
    w3 = 0.25
    ax.bar(x - w3, rss_v4, w3, label="BCIR v4 (NDT-MEM + Ring)", color=C_V4)
    ax.bar(x,      rss_v3, w3, label="PR #886 v3 (Monolithic)", color=C_V3)
    ax.bar(x + w3, rss_j,  w3, label="JAX 0.12.2 (XLA CPU)", color=C_JAX)
    for i in range(len(cfgs)):
        rat = rss_j[i] / rss_v4[i]
        ax.text(x[i], max(rss_v4[i], rss_v3[i], rss_j[i]) + 75, f"{rat:.1f}×", ha="center", va="bottom",
                fontsize=7.0, fontweight="bold", color="#333333")
    ax.set_xticks(x)
    ax.set_xticklabels([lbl for _, _, lbl in cfgs], fontsize=7.6)
    rss_rats = [rss_j[i] / rss_v4[i] for i in range(len(cfgs))]
    ax.set_ylabel("Isolated Process Peak RSS (MiB, lower is better)")
    ax.set_ylim(0, max(rss_j) * 1.18)
    ax.set_title(f"B. Training Peak RSS ({min(rss_rats):.2f}×–{max(rss_rats):.2f}× Lower than JAX)")
    ax.legend(loc="upper left", fontsize=7.2)

    # Panel C: Track 1B & Track 1C End-to-End Wall-Clock vs JAX
    ax = axes[2]
    b1_v4 = {r["arch"]: r for r in t1b_v4["rows"]}
    b1_j  = {r["arch"]: r for r in t1b_v2["rows"] if r["engine"] == "JAX_XLA_FP64REC"}
    c1_v4 = {(r["arch"], r["seed"]): r for r in t1c_v4["rows"]}
    c1_j  = {(r["arch"], r["seed"]): r for r in t1c_v2["rows"] if r["engine"] == "JAX_XLA_FP64REC"}

    wlabels = ["L1 B0\n120st", "L1 WG11g\n120st", "L1 MWMG\n120st", "L1 Triad\n120st", "R0 WG11g\n2600st", "R0 MWMG\n900st"]
    wb = [
        b1_v4["B0_GQA"]["total_wall_s"],
        b1_v4["WG11_gNorm_t1"]["total_wall_s"],
        b1_v4["MWMG_Hybrid"]["total_wall_s"],
        b1_v4["Triad_GW_UniSLM"]["total_wall_s"],
        c1_v4[("WG11_gNorm_t1", 202)]["total_wall_s"],
        c1_v4[("MWMG_Hybrid", 202)]["total_wall_s"],
    ]
    wj = [
        b1_j["B0_GQA"]["total_wall_s"],
        b1_j["WG11_gNorm_t1"]["total_wall_s"],
        b1_j["MWMG_Hybrid"]["total_wall_s"],
        b1_j["Triad_GW_UniSLM"]["total_wall_s"],
        c1_j[("WG11_gNorm_t1", 202)]["total_wall_s"],
        c1_j[("MWMG_Hybrid", 202)]["total_wall_s"],
    ]
    xw = np.arange(len(wlabels))
    ax.bar(xw - w/2, wb, w, label="BCIR v4 Total Wall (s)", color=C_V4)
    ax.bar(xw + w/2, wj, w, label="JAX 0.12.2 Wall (s, PR #883 ref)", color=C_JAX)
    for i in range(len(wlabels)):
        sp = wj[i] / wb[i]
        ax.text(xw[i], max(wb[i], wj[i]) + 10, f"{sp:.2f}×", ha="center", va="bottom",
                fontsize=7.5, fontweight="bold", color=C_V4)
    ax.set_xticks(xw)
    ax.set_xticklabels(wlabels, fontsize=7.8)
    ax.set_ylabel("End-to-End Training Wall-Clock (s, lower is better)")
    ax.set_ylim(0, max(wj) * 1.15)
    ax.set_title("C. Track 1B (L1 Real Text) & Track 1C (R0 Recall) E2E Wall")
    ax.legend(loc="upper left", fontsize=7.5)

    out = FIGS / "fig3_track1_v4_ndtmem_vs_jax.png"
    fig.savefig(out, dpi=200)
    plt.close(fig)
    print(f"WROTE {out}")


def make_fig4(t1a_v4, t1b_v4, t1c_v4, t3_v4):
    fig, axes = plt.subplots(1, 2, figsize=(15.8, 5.3))
    fig.subplots_adjust(wspace=0.29, left=0.058, right=0.982, top=0.83, bottom=0.19)
    fig.suptitle(
        "Haswell-EP v4 Systems Ablations (Selective THP / 1-Layer Ring / KERN_22 Strip) & Exact Tropical Pruning Audit",
        fontsize=12.0, fontweight="bold", y=0.97,
    )

    # Panel A: PR869 B0_GQA Ablation Matrix (Init Time, Peak RSS, Throughput)
    ax = axes[0]
    t1_base = {r["suite"]: r for r in t1a_v4["rows"] if r["arch"] == "B0_GQA" and r["engine"] == "BCIR_AVX2_V4"}
    t1_ab = {(r["suite"], r["ablation"]): r for r in t1a_v4["ablations"]}

    pr_full = t1_base["PR869_B8_T512_V8192"]
    pr_items = [
        ("v4 Default\n(SelTHP+Ring\n+Strip192)", pr_full, C_V4),
        ("v3 All-THP\n(Whole Arena\nCompaction)", t1_ab[("PR869_B8_T512_V8192", "thp_all_v3")], C_MKL),
        ("Full Prepack\n(+94 MiB\nmode=1)",       t1_ab[("PR869_B8_T512_V8192", "prepack_full_v3")], C_V3),
        ("No Prepack\n(KERN_0\nmode=0)",          t1_ab[("PR869_B8_T512_V8192", "prepack_off")], C_GRAY),
        ("No Strip\n(Monolithic\n+250 MiB)",      t1_ab[("PR869_B8_T512_V8192", "no_lmh_strip")], C_PINK),
        ("No THP\n(4 KiB\npages)",                t1_ab[("PR869_B8_T512_V8192", "no_thp")], "#999999"),
    ]
    xp = np.arange(len(pr_items))
    w = 0.36
    rss_vals = [r["peak_rss_mib"] for _, r, _ in pr_items]
    tok_vals = [r["tok_s"] for _, r, _ in pr_items]
    init_vals = [r["cold_compile_s"] for _, r, _ in pr_items]

    b_rss = ax.bar(xp - w/2, rss_vals, w, label="Peak RSS (MiB)", color=[c for _, _, c in pr_items], alpha=0.88)
    ax2 = ax.twinx()
    ax2.spines["top"].set_visible(False)
    ax2.grid(False)
    b_tok = ax2.bar(xp + w/2, tok_vals, w, label="Throughput (tok/s)", color="#222222", alpha=0.32, hatch="//", edgecolor="#222222")

    for bar, init_s in zip(b_rss, init_vals):
        h = bar.get_height()
        ax.text(bar.get_x() + bar.get_width()/2, h + 22, f"{h:.0f}M\n({init_s:.2f}s)",
                ha="center", va="bottom", fontsize=6.7, fontweight="bold")
    for bar in b_tok:
        h = bar.get_height()
        ax2.text(bar.get_x() + bar.get_width()/2, h + 22, f"{h:.0f}",
                 ha="center", va="bottom", fontsize=6.7, color="#222222", fontweight="bold")

    ax.set_xticks(xp)
    ax.set_xticklabels([n for n, _, _ in pr_items], fontsize=7.2)
    ax.set_ylabel("PR869 B0_GQA Peak RSS (MiB, label shows init_s)")
    ax2.set_ylabel("Steady-State Throughput (tok/s)")
    ax.set_ylim(0, max(rss_vals) * 1.30)
    ax2.set_ylim(0, max(tok_vals) * 1.34)
    ax.set_title("A. PR869 B0_GQA v4 NDT-MEM, Ring & Selective THP Ablation")
    lines1, labels1 = ax.get_legend_handles_labels()
    lines2, labels2 = ax2.get_legend_handles_labels()
    ax.legend(lines1 + lines2, labels1 + labels2, loc="upper right", fontsize=7.2)

    # Panel B: KERN_16 v4 Exact Tropical (max,+) Block Pruning Audit (Fwd & Bwd on Real Checkpoints vs Ceiling)
    ax = axes[1]
    k16 = {r["shape"]: r for r in t3_v4["kern16_flash_gqa"]}
    b1 = {r["arch"]: r for r in t1b_v4["rows"]}
    c1 = {(r["arch"], r["seed"]): r for r in t1c_v4["rows"]}

    audit_labels = [
        "L1 B0_GQA\n(120st train)",
        "R0 WG11g\ns101 (2600st)",
        "R0 WG11g\ns202 (2600st)",
        "R0 WG11g\ns303 (2600st)",
        "Track 3\nClustered\n(T=256 ceil)",
    ]
    fwd_pcts = [
        b1["B0_GQA"]["flash_gqa_prune_train"]["fwd_pruned_pct"],
        c1[("WG11_gNorm_t1", 101)]["flash_gqa_prune_train"]["fwd_pruned_pct"],
        c1[("WG11_gNorm_t1", 202)]["flash_gqa_prune_train"]["fwd_pruned_pct"],
        c1[("WG11_gNorm_t1", 303)]["flash_gqa_prune_train"]["fwd_pruned_pct"],
        k16["L1_TROP_CLUSTER_T256"]["tropical_fwd_prune_pct"],
    ]
    bwd_pcts = [
        b1["B0_GQA"]["flash_gqa_prune_train"]["bwd_pruned_pct"],
        c1[("WG11_gNorm_t1", 101)]["flash_gqa_prune_train"]["bwd_pruned_pct"],
        c1[("WG11_gNorm_t1", 202)]["flash_gqa_prune_train"]["bwd_pruned_pct"],
        c1[("WG11_gNorm_t1", 303)]["flash_gqa_prune_train"]["bwd_pruned_pct"],
        k16["L1_TROP_CLUSTER_T256"]["tropical_bwd_prune_pct"],
    ]
    xa = np.arange(len(audit_labels))
    wb = 0.35
    bf = ax.bar(xa - wb/2, fwd_pcts, wb, label="Forward 6×16 Blocks Pruned (%)", color=C_V3)
    bb = ax.bar(xa + wb/2, bwd_pcts, wb, label="Backward 6×16 Blocks Pruned (%)", color=C_V4)
    for bar, v in zip(bf, fwd_pcts):
        ax.text(bar.get_x() + bar.get_width()/2, v + 1.1, f"{v:.2f}%" if v < 10 else f"{v:.1f}%",
                ha="center", va="bottom", fontsize=6.8, fontweight="bold", color=C_V3)
    for bar, v in zip(bb, bwd_pcts):
        ax.text(bar.get_x() + bar.get_width()/2, v + 1.1, f"{v:.2f}%" if v < 10 else f"{v:.1f}%",
                ha="center", va="bottom", fontsize=6.8, fontweight="bold", color=C_V4)
    ax.set_xticks(xa)
    ax.set_xticklabels(audit_labels, fontsize=7.6)
    ax.set_ylabel("Exact 0-Bit Tropical Pruned 6×16 Blocks (%)")
    ax.set_ylim(0, 82)
    ax.set_title("B. KERN_16 v4 Exact 0-Bit Tropical Pruning: Live Training vs. Ceiling")
    ax.legend(loc="upper left", fontsize=7.4)
    ax.text(
        0.02, 0.79,
        "Exact IEEE-754 certificate (U_4corner(Q_i,B) - min(m2/lse) <= -86.6f):\n"
        "• R0 WG11g live training: 144K–432K blocks pruned per run (Bwd 3.2×–6.7× > Fwd)\n"
        "• Zero overhead at 0% (dense L1/PR869 still 1.65×–1.70× vs oneDNN Graph!)\n"
        "• Clustered ceiling: 67.6% Fwd/Bwd -> 3.46× Graph, 4.74× Prim, 193.5× MKL",
        transform=ax.transAxes, va="top", fontsize=6.9,
        bbox=dict(boxstyle="round,pad=0.32", facecolor="#F0FAF5", edgecolor=C_V4, alpha=0.94),
    )

    out = FIGS / "fig4_haswell_v4_ablations_pruning.png"
    fig.savefig(out, dpi=200)
    plt.close(fig)
    print(f"WROTE {out}")


def main():
    t3_v4  = load(RES / "track3_direct_c_kernels_v4.json")
    t3_v3  = load(V3_RES / "track3_kernels_v3_opt.json")
    t2_v4  = load(RES / "track2_zero_python_4k_decode_v4.json")
    t1a_v4 = load(RES / "track1a_bcir_v4_vs_jax_speed.json")
    t1a_v3 = load(V3_RES / "track1a_bcir_v3_vs_jax_speed.json")
    t1b_v4 = load(RES / "track1b_l1_bcir_v4.json")
    t1b_v2 = load(V2_RES / "track1b_l1_bcir_vs_jax.json")
    t1c_v4 = load(RES / "track1c_r0_bcir_v4.json")
    t1c_v2 = load(V2_RES / "track1c_r0_bcir_vs_jax.json")

    make_fig1(t3_v4, t3_v3)
    make_fig2(t2_v4)
    make_fig3(t1a_v4, t1a_v3, t1b_v4, t1b_v2, t1c_v4, t1c_v2)
    make_fig4(t1a_v4, t1b_v4, t1c_v4, t3_v4)


if __name__ == "__main__":
    main()
