#!/usr/bin/env python3
"""Generate publication-grade figures for the BCIR Haswell-EP v3 optimization study.

Produces 4 high-DPI (200 DPI) multi-panel figures under figures/:
  1. fig1_track3_roofline_v2_vs_v3.png   — Track 3 C/C++ microkernel roofline (KERN_16 v3, KERN_20, KERN_19)
  2. fig2_track2_l3_cliff_4k_decode_v3.png — Track 2 L3-cliff RSS vs tok/s, 4K context curves & leaderboard
  3. fig3_track1_training_v3_vs_jax.png  — Track 1A/1B/1C training throughput, RSS/THP & wall-clock vs JAX 0.12.2
  4. fig4_haswell_v3_ablation_systems.png — Track 2 & Track 1 THP / Pinning / Prepack systems ablations
"""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

WORK = Path(__file__).resolve().parent.parent
V2_WORK = WORK.parent / "intel_avx2_bench_work"
RES = WORK / "results"
V2_RES = V2_WORK / "results"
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
    "legend.framealpha": 0.92,
    "figure.dpi": 200,
})

C_BCIR_V3 = "#0B6E4F"
C_BCIR_Q8 = "#009E73"
C_BCIR_V2 = "#2B8CBE"
C_PR872   = "#9ECAE1"
C_MKL     = "#D95F02"
C_DNN     = "#7570B3"
C_GGML    = "#E6AB02"
C_OV      = "#E7298A"
C_ORT     = "#666666"
C_JAX     = "#C0392B"


def load(p: Path):
    return json.loads(p.read_text())


def make_fig1(t3_v3, t3_v2, t3_pr872):
    fig, axes = plt.subplots(1, 3, figsize=(17.5, 5.2))
    fig.subplots_adjust(wspace=0.30, left=0.055, right=0.985, top=0.84, bottom=0.17)
    fig.suptitle(
        "Track 3 Direct C/C++ Microkernel Roofline — Haswell-EP v3 vs. PR #883 v2, Intel oneMKL 2026.0.3 & oneDNN 3.15.0 (2T)",
        fontsize=12.5, fontweight="bold", y=0.97,
    )

    # Panel A: KERN_16 Flash GQA Fwd+Bwd Tot (ms) & Speedups
    ax = axes[0]
    shapes = ["L1_B8_T256_H4_KV2", "L1_SHARP_T256_SUBNORM", "PR869_B8_T512_H8_KV2"]
    slabels = ["L1 B8×T256\n(std)", "L1 B8×T256\n(sharp 6×)", "PR869 B8×T512\n(H8/KV2)"]
    by_v3 = {r["shape"]: r for r in t3_v3["kern16_flash_gqa"]}
    by_v2 = {r["shape"]: r for r in t3_v2["kern16_flash_gqa"]}
    by_872 = {r["shape"]: r for r in t3_pr872["kern16_flash_gqa"]}

    # Normalize each shape to BCIR v3 = 1.0x (relative latency, lower is faster -> plot speedup vs BCIR v3 OR speedup of BCIR v3 over competitors!)
    # Even clearer: plot Speedup of BCIR v3 (higher is better) against each competitor!
    x = np.arange(len(shapes))
    w = 0.20
    sp_graph = [by_v3[s]["speedup_fwd_vs_onednn_graph"] for s in shapes]
    sp_prim  = [by_v3[s]["speedup_tot_vs_onednn_prim"] for s in shapes]
    sp_mkl   = [by_v3[s]["speedup_tot_vs_mkl"] for s in shapes]
    sp_v2    = [by_v2[s]["bcir_tot_2t_ms"] / by_v3[s]["bcir_tot_2t_ms"] for s in shapes]

    b1 = ax.bar(x - 1.5*w, sp_v2, w, label="vs PR #883 v2 (Tot)", color=C_BCIR_V2)
    b2 = ax.bar(x - 0.5*w, sp_graph, w, label="vs oneDNN Graph (Fwd)", color=C_DNN)
    b3 = ax.bar(x + 0.5*w, sp_prim, w, label="vs oneDNN Prim (Tot)", color=C_OV)
    b4 = ax.bar(x + 1.5*w, sp_mkl, w, label="vs oneMKL (Tot)", color=C_MKL)
    ax.axhline(1.0, color="#333333", linestyle=":", linewidth=1.0)
    for bars in (b1, b2, b3, b4):
        for bar in bars:
            h = bar.get_height()
            ax.text(bar.get_x() + bar.get_width()/2, h + 0.04, f"{h:.2f}×", ha="center", va="bottom", fontsize=7.5, fontweight="bold")
    ax.set_xticks(x)
    ax.set_xticklabels(slabels)
    ax.set_ylabel("BCIR KERN_16 v3 Speedup (×, higher is better)")
    ax.set_ylim(0, 2.95)
    ax.set_title("A. KERN_16 v3 Flash GQA (exp2 + Lazy O + Zero-Pack P@V)")
    ax.legend(loc="upper right", fontsize=7.3)
    ax.text(
        0.02, 0.96,
        f"BCIR v3 Tot: L1={by_v3['L1_B8_T256_H4_KV2']['bcir_tot_2t_ms']:.1f}ms, P869={by_v3['PR869_B8_T512_H8_KV2']['bcir_tot_2t_ms']:.1f}ms\n"
        f"0 B heap vs 256 MiB O(T²); 0/0/0/0 1T==2T",
        transform=ax.transAxes, va="top", fontsize=7.3,
        bbox=dict(boxstyle="round,pad=0.3", facecolor="#F0FAF5", edgecolor=C_BCIR_V3, alpha=0.92),
    )

    # Panel B: KERN_20 Prepacked SGEMM vs KERN_0 vs MKL vs oneDNN (GFLOP/s)
    ax = axes[1]
    gshapes = t3_v3["kern0_kern20_sgemm"]
    glabels = [r["shape"].replace("L1_", "L1\n").replace("PR869_", "P869\n") for r in gshapes]
    xg = np.arange(len(gshapes))
    wg = 0.20
    gf_sel = [r["bcir_sel_2t_gflops"] for r in gshapes]
    gf_pre = [r["bcir_prepack_2t_gflops"] for r in gshapes]
    gf_mkl = [r["mkl_2t_gflops"] for r in gshapes]
    gf_dnn = [r["onednn_2t_gflops"] for r in gshapes]

    ax.bar(xg - 1.5*wg, gf_sel, wg, label="KERN_0 Select", color=C_BCIR_V2)
    b_pre = ax.bar(xg - 0.5*wg, gf_pre, wg, label="KERN_20 Prepack (0-ULP)", color=C_BCIR_V3)
    ax.bar(xg + 0.5*wg, gf_mkl, wg, label="oneMKL 2026.0.3", color=C_MKL)
    ax.bar(xg + 1.5*wg, gf_dnn, wg, label="oneDNN 3.15.0", color=C_DNN)
    ax.axhline(147.2, color="#B2182B", linestyle="--", linewidth=1.1, label="Haswell 2T Peak (147.2 GF)")
    for bar in b_pre:
        h = bar.get_height()
        ax.text(bar.get_x() + bar.get_width()/2, h + 2.2, f"{h:.0f}", ha="center", va="bottom", fontsize=7.5, fontweight="bold", color=C_BCIR_V3)
    ax.annotate("MKL: 29,828 1T≠2T diffs\n(BCIR: 0)", xy=(2 + 0.5*wg, gf_mkl[2]), xytext=(2.2, 155),
                fontsize=7.3, fontweight="bold", color="#990000", ha="center",
                arrowprops=dict(arrowstyle="->", color="#990000", lw=0.9))
    ax.set_xticks(xg)
    ax.set_xticklabels(glabels, fontsize=8)
    ax.set_ylabel("2T Throughput (GFLOP/s)")
    ax.set_ylim(0, 178)
    ax.set_title("B. KERN_20 Prepacked SGEMM vs. Intel BLAS (0-ULP)")
    ax.legend(loc="lower right", fontsize=7.2, ncol=2)

    # Panel C: KERN_19 Q8_0 GEMV & Fused SwiGLU GEMV vs FP32 / F16C / oneMKL
    ax = axes[2]
    gv = t3_v3["kern19_q8_gemv"]["gemv_shapes"]
    sw = t3_v3["kern19_q8_gemv"]["fused_swiglu_gemv_688x256"]
    vlabels = ["WO\n256²", "QKV\n512×256", "FFN\n688×256", "Gate+Up\n1376×256", "LMH\n4096×256", "SwiGLU\n688×256"]
    xv = np.arange(len(vlabels))
    wv = 0.21
    t_f32 = [r["kern6_fp32_2t_us"] for r in gv] + [sw["sep_fp32_2t_us"]]
    t_f16 = [r["kern7_f16c_2t_us"] for r in gv] + [sw["fused_f16c_2t_us"]]
    t_q8  = [r["kern19_q8_2t_us"]  for r in gv] + [sw["fused_q8_2t_us"]]
    t_mkl = [r["mkl_sgemv_2t_us"]  for r in gv] + [sw["fused_fp32_2t_us"]]

    s_mkl = [t_f32[i] / t_mkl[i] for i in range(5)] + [sw["speedup_fused_fp32"]]
    s_f16 = [t_f32[i] / t_f16[i] for i in range(5)] + [sw["speedup_fused_f16c"]]
    s_q8  = [t_f32[i] / t_q8[i]  for i in range(5)] + [sw["speedup_fused_q8"]]

    ax.bar(xv - wv, s_mkl, wv, label="oneMKL sgemv (or Fused FP32*)", color=C_MKL)
    ax.bar(xv,      s_f16, wv, label="BCIR KERN_7 F16C", color=C_BCIR_V2)
    bq = ax.bar(xv + wv, s_q8,  wv, label="BCIR KERN_19 Q8_0 (vpmaddwd)", color=C_BCIR_Q8)
    ax.axhline(1.0, color="#333333", linestyle=":", linewidth=1.0)
    for idx, bar in enumerate(bq):
        h = bar.get_height()
        us_val = t_q8[idx]
        ax.text(bar.get_x() + bar.get_width()/2, h + 0.05, f"{h:.2f}×\n({us_val:.1f}µs)",
                ha="center", va="bottom", fontsize=7.0, fontweight="bold", color=C_BCIR_V3)
    ax.set_xticks(xv)
    ax.set_xticklabels(vlabels, fontsize=7.8)
    ax.set_ylabel("Speedup vs. Unfused FP32 GEMV (×)")
    ax.set_ylim(0, 3.35)
    ax.set_title("C. KERN_19 Q8_0 & Fused SwiGLU Decode GEMV (2T)")
    ax.legend(loc="upper left", fontsize=7.2)

    out = FIGS / "fig1_track3_roofline_v2_vs_v3.png"
    fig.savefig(out, dpi=200)
    plt.close(fig)
    print(f"WROTE {out}")


def make_fig2(t2_v3, t2_v2):
    fig, axes = plt.subplots(1, 3, figsize=(19.2, 5.5))
    fig.subplots_adjust(wspace=0.40, left=0.048, right=0.988, top=0.84, bottom=0.16)
    fig.suptitle(
        "Track 2 Zero-Python Pure C/C++ 4K Cached Decode — Crossing Haswell-EP's 45 MiB Shared L3 Cliff (2T, 100% Top-1 Parity)",
        fontsize=12.5, fontweight="bold", y=0.97,
    )

    by3 = {r["engine"]: r for r in t2_v3["rows"]}
    by2 = {r["engine"]: r for r in t2_v2["rows"]}

    # Panel A: Peak RSS vs 4K Mean tok/s (L3 Cliff Scatter)
    ax = axes[0]
    ax.axvspan(0, 45.0, color="#E8F8F0", alpha=0.7, zorder=0)
    ax.axvline(45.0, color="#C0392B", linestyle="--", linewidth=1.5, zorder=1)
    ax.text(49.0, 1260, "45 MiB Shared L3\nCapacity Cliff", color="#C0392B", fontsize=8.0, fontweight="bold", va="top")
    ax.text(22.5, 95, "100% L3-Resident\nZero-DRAM Decode", color=C_BCIR_V3, fontsize=7.8, fontweight="bold", ha="center")

    pts = [
        ("ORT 1.32\nFP32",           by3["onnxruntime_c_api_cpu_ep"],                C_ORT,     "s", (-10, 12)),
        ("OV 2026.5\nSDPA F32",      by3["openvino_2026.5.1_cpp_stateful_sdpa_f32"], C_OV,      "D", (8, -22)),
        ("OV 2026.5\nSDPA F16KV",    by3["openvino_2026.5.1_cpp_stateful_sdpa_f16kv"], C_OV,    "^", (-36, -24)),
        ("ggml 1.2\nFP32",           by3["ggml_v1.2.0_FP32"],                        C_GGML,    "s", (8, 6)),
        ("ggml 1.2\nF16C",           by3["ggml_v1.2.0_F16C"],                        C_GGML,    "^", (-16, 12)),
        ("BCIR v2\nB0 F16C",         by2["bcir_c11_B0_GQA_v2_F16C"],                 C_BCIR_V2, "o", (8, -6)),
        ("BCIR v3\nB0 FP32",         by3["bcir_c11_v3_B0_GQA_v3_f32"],               C_BCIR_V2, "s", (8, -10)),
        ("BCIR v3\nB0 F16C",         by3["bcir_c11_v3_B0_GQA_v3_f16"],               C_BCIR_V3, "o", (-36, -24)),
        ("BCIR v3\nB0 Q8+KV32",      by3["bcir_c11_v3_B0_GQA_v3_q8_kv32"],           C_BCIR_Q8, "*", (10, 4)),
        ("BCIR v3\nB0 Q8+KV16",      by3["bcir_c11_v3_B0_GQA_v3_q8_kv16"],           C_BCIR_Q8, "P", (-40, 10)),
        ("BCIR v3\nTriad F16C",      by3["bcir_c11_v3_Triad_GW_UniSLM_v3_f16"],      "#1B9E77", "h", (10, -8)),
        ("BCIR v3\nMWMG Q8",         by3["bcir_c11_v3_MWMG_Hybrid_v3_q8_kv16"],      "#00441B", "*", (10, -4)),
    ]
    for lbl, r, col, mk, (dx, dy) in pts:
        sz = 120 if mk == "*" else 65
        ax.scatter(r["peak_rss_mib"], r["mean_4k_tok_s"], color=col, marker=mk, s=sz, zorder=4, edgecolors="white", linewidths=0.6)
        ax.annotate(lbl, (r["peak_rss_mib"], r["mean_4k_tok_s"]), xytext=(dx, dy),
                    textcoords="offset points", fontsize=7.0, fontweight="bold" if "v3" in lbl else "normal", color=col)
    ax.set_xlabel("True Single-Model Serving Peak RSS (MiB, lower is better)")
    ax.set_ylabel("4K Mean Autoregressive Decode (tok/s)")
    ax.set_xlim(0, 198)
    ax.set_ylim(0, 1800)
    ax.set_title("A. Crossing the 45 MiB Shared L3 Cliff (RSS vs. tok/s)")

    # Panel B: Context Scaling Curve (B0_GQA ctx = 64..4096)
    ax = axes[1]
    ctxs = [64, 256, 1024, 2048, 4096]
    curves = [
        ("BCIR v3 Q8_0+KV32 (968)",    by3["bcir_c11_v3_B0_GQA_v3_q8_kv32"],             "#00441B", "-",  "o"),
        ("BCIR v3 Q8_0+KV16 (893)",    by3["bcir_c11_v3_B0_GQA_v3_q8_kv16"],             C_BCIR_Q8, "--", "^"),
        ("BCIR v3 F16C+KV32 (842)",    by3["bcir_c11_v3_B0_GQA_v3_f16_kv32"],            C_BCIR_V3, "-",  "s"),
        ("BCIR v3 F16C+KV16 (820)",    by3["bcir_c11_v3_B0_GQA_v3_f16"],                 C_BCIR_V2, "--", "d"),
        ("BCIR v3 FP32 (564)",         by3["bcir_c11_v3_B0_GQA_v3_f32"],                 "#6BAED6", "-",  "v"),
        ("ggml v1.2 F16C (377)",       by3["ggml_v1.2.0_F16C"],                          C_GGML,    "-.", "s"),
        ("ggml v1.2 FP32 (338)",       by3["ggml_v1.2.0_FP32"],                          "#A6761D", ":",  "o"),
        ("OV 2026.5 SDPA f16KV (195)", by3["openvino_2026.5.1_cpp_stateful_sdpa_f16kv"], C_OV,      "-.", "^"),
        ("ORT 1.32 C API (112)",       by3["onnxruntime_c_api_cpu_ep"],                  C_ORT,     ":",  "x"),
    ]
    for lbl, r, col, ls, mk in curves:
        ys = [r["tok_s_at_ctx"][str(c)] for c in ctxs]
        ax.plot(ctxs, ys, label=lbl, color=col, linestyle=ls, marker=mk, markersize=4.5, linewidth=1.7)
    ax.set_xscale("log", base=2)
    ax.set_xticks(ctxs)
    ax.set_xticklabels([str(c) for c in ctxs])
    ax.set_xlabel("Cached Context Length (tokens)")
    ax.set_ylabel("Windowed Decode Throughput (tok/s)")
    ax.set_ylim(0, 3100)
    ax.set_title("B. B0_GQA Context Scaling (ctx = 64 → 4,096)")
    ax.legend(loc="upper right", fontsize=6.7)

    # Panel C: Horizontal Leaderboard with Real ΔPPL & Ratios
    ax = axes[2]
    lb_items = [
        ("BCIR v3 MWMG Q8+KV16",    by3["bcir_c11_v3_MWMG_Hybrid_v3_q8_kv16"],            "#00441B"),
        ("BCIR v3 MWMG F16C",       by3["bcir_c11_v3_MWMG_Hybrid_v3_f16"],                C_BCIR_V3),
        ("BCIR v3 Triad F16C",      by3["bcir_c11_v3_Triad_GW_UniSLM_v3_f16"],            "#1B9E77"),
        ("BCIR v3 WG11 Q8+KV16",    by3["bcir_c11_v3_WG11_gNorm_t1_v3_q8_kv16"],          "#238B45"),
        ("BCIR v3 B0 Q8+KV32",      by3["bcir_c11_v3_B0_GQA_v3_q8_kv32"],                 C_BCIR_Q8),
        ("BCIR v3 B0 Q8+KV16",      by3["bcir_c11_v3_B0_GQA_v3_q8_kv16"],                 "#41AE76"),
        ("BCIR v3 B0 F16C+KV32",    by3["bcir_c11_v3_B0_GQA_v3_f16_kv32"],                C_BCIR_V2),
        ("BCIR v3 B0 F16C+KV16",    by3["bcir_c11_v3_B0_GQA_v3_f16"],                     "#4292C6"),
        ("BCIR v3 B0 FP32",         by3["bcir_c11_v3_B0_GQA_v3_f32"],                     "#6BAED6"),
        ("ggml v1.2 B0 F16C",       by3["ggml_v1.2.0_F16C"],                              C_GGML),
        ("ggml v1.2 B0 FP32",       by3["ggml_v1.2.0_FP32"],                              "#A6761D"),
        ("OV 2026.5 B0 f16KV",      by3["openvino_2026.5.1_cpp_stateful_sdpa_f16kv"],     C_OV),
        ("ORT 1.32 B0 FP32",        by3["onnxruntime_c_api_cpu_ep"],                      C_ORT),
    ]
    lb_items = lb_items[::-1]
    yl = np.arange(len(lb_items))
    vals = [r["mean_4k_tok_s"] for _, r, _ in lb_items]
    cols = [c for _, _, c in lb_items]
    bars = ax.barh(yl, vals, color=cols, height=0.72)
    ax.set_yticks(yl)
    ax.set_yticklabels([n for n, _, _ in lb_items], fontsize=7.5)
    ax.set_xlabel("4K Mean Decode Throughput (tok/s)")
    ax.set_xlim(0, 2600)
    ax.set_title("C. Pure C/C++ 4K Decode Leaderboard (RSS & Real ΔPPL)")
    for bar, (_, r, _) in zip(bars, lb_items):
        v = bar.get_width()
        dev = r.get("real_dev_eval")
        extra = f" | ΔPPL {dev['rel_ppl_delta_pct']:+.2f}%" if dev and "rel_ppl_delta_pct" in dev else ""
        ax.text(v + 25, bar.get_y() + bar.get_height()/2, f"{v:.0f} ({r['peak_rss_mib']:.0f}MiB{extra})",
                va="center", fontsize=6.6, fontweight="bold" if v > 800 else "normal")

    out = FIGS / "fig2_track2_l3_cliff_4k_decode_v3.png"
    fig.savefig(out, dpi=200)
    plt.close(fig)
    print(f"WROTE {out}")


def make_fig3(t1a_v3, t1a_v2, t1b_v3, t1b_v2, t1c_v3, t1c_v2):
    fig, axes = plt.subplots(1, 3, figsize=(18.0, 5.2))
    fig.subplots_adjust(wspace=0.28, left=0.055, right=0.985, top=0.84, bottom=0.20)
    fig.suptitle(
        "Track 1 Training — BCIR Haswell-EP v3 vs. PR #883 v2 & JAX 0.12.2 (OpenXLA CPU, 2T, 0/0/0 1T==2T Determinism)",
        fontsize=12.5, fontweight="bold", y=0.97,
    )

    def idx_1a(d):
        return {(r["suite"], r["arch"], r["engine"]): r for r in d["rows"]}

    m3 = idx_1a(t1a_v3)
    m2 = idx_1a(t1a_v2)

    # Panel A: Track 1A Steady-State Speedup (BCIR v3 vs JAX 0.12.2 & BCIR v2)
    ax = axes[0]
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
    sp_v3 = [m3[(s, a, "BCIR_AVX2_V3")]["tok_s"] / m3[(s, a, "JAX_XLA_FP64REC")]["tok_s"] for s, a, _ in cfgs]
    sp_v2 = [m2[(s, a, "BCIR_AVX2")]["tok_s"] / m2[(s, a, "JAX_XLA_FP64REC")]["tok_s"] for s, a, _ in cfgs]
    b_v2 = ax.bar(x - w/2, sp_v2, w, label="PR #883 v2 / JAX", color=C_BCIR_V2)
    b_v3 = ax.bar(x + w/2, sp_v3, w, label="BCIR v3 / JAX (same session)", color=C_BCIR_V3)
    ax.axhline(1.0, color="#333333", linestyle=":", linewidth=1.0)
    for bar in b_v3:
        h = bar.get_height()
        ax.text(bar.get_x() + bar.get_width()/2, h + 0.04, f"{h:.2f}×", ha="center", va="bottom", fontsize=7.0, fontweight="bold", color=C_BCIR_V3)
    ax.set_xticks(x)
    ax.set_xticklabels([lbl for _, _, lbl in cfgs], fontsize=7.6)
    ax.set_ylabel("Steady-State Training Speedup vs. JAX 0.12.2 (×)")
    ax.set_ylim(0, 2.75)
    ax.set_title("A. Track 1A Steady-State Speedup vs. JAX (L1 & PR869)")
    ax.legend(loc="upper right", fontsize=7.5)

    # Panel B: Peak RSS Comparison (BCIR v3 vs JAX 0.12.2)
    ax = axes[1]
    rss_b = [m3[(s, a, "BCIR_AVX2_V3")]["peak_rss_mib"] for s, a, _ in cfgs]
    rss_j = [m3[(s, a, "JAX_XLA_FP64REC")]["peak_rss_mib"] for s, a, _ in cfgs]
    ax.bar(x - w/2, rss_b, w, label="BCIR v3 (THP-backed)", color=C_BCIR_V3)
    ax.bar(x + w/2, rss_j, w, label="JAX 0.12.2 (XLA CPU)", color=C_JAX)
    for i in range(len(cfgs)):
        rat = rss_j[i] / rss_b[i]
        ax.text(x[i], max(rss_b[i], rss_j[i]) + 70, f"{rat:.1f}×", ha="center", va="bottom", fontsize=7.2, fontweight="bold", color="#333333")
    ax.set_xticks(x)
    ax.set_xticklabels([lbl for _, _, lbl in cfgs], fontsize=7.6)
    rss_rats = [rss_j[i] / rss_b[i] for i in range(len(cfgs))]
    ax.set_ylabel("Isolated Process Peak RSS (MiB, lower is better)")
    ax.set_ylim(0, 4450)
    ax.set_title(f"B. Training Peak RSS Savings ({min(rss_rats):.2f}×–{max(rss_rats):.2f}× Lower)")
    ax.legend(loc="upper left", fontsize=7.5)

    # Panel C: Track 1B (L1 120-step) & Track 1C (R0 2600/900-step) Total Wall-Clock
    ax = axes[2]
    b1_v3 = {r["arch"]: r for r in t1b_v3["rows"]}
    b1_j  = {r["arch"]: r for r in t1b_v2["rows"] if r["engine"] == "JAX_XLA_FP64REC"}
    c1_v3 = {(r["arch"], r["seed"]): r for r in t1c_v3["rows"]}
    c1_j  = {(r["arch"], r["seed"]): r for r in t1c_v2["rows"] if r["engine"] == "JAX_XLA_FP64REC"}

    wlabels = ["L1 B0\n120st", "L1 WG11g\n120st", "L1 MWMG\n120st", "L1 Triad\n120st", "R0 WG11g\n2600st", "R0 MWMG\n900st"]
    wb = [
        b1_v3["B0_GQA"]["total_wall_s"],
        b1_v3["WG11_gNorm_t1"]["total_wall_s"],
        b1_v3["MWMG_Hybrid"]["total_wall_s"],
        b1_v3["Triad_GW_UniSLM"]["total_wall_s"],
        c1_v3[("WG11_gNorm_t1", 202)]["total_wall_s"],
        c1_v3[("MWMG_Hybrid", 202)]["total_wall_s"],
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
    ax.bar(xw - w/2, wb, w, label="BCIR v3 Total Wall (s)", color=C_BCIR_V3)
    ax.bar(xw + w/2, wj, w, label="JAX 0.12.2 Total Wall (s)", color=C_JAX)
    for i in range(len(wlabels)):
        sp = wj[i] / wb[i]
        ax.text(xw[i], max(wb[i], wj[i]) + 10, f"{sp:.2f}×", ha="center", va="bottom", fontsize=7.5, fontweight="bold", color=C_BCIR_V3)
    ax.set_xticks(xw)
    ax.set_xticklabels(wlabels, fontsize=7.8)
    ax.set_ylabel("End-to-End Training Wall-Clock (s, lower is better)")
    ax.set_ylim(0, 525)
    ax.set_title("C. Track 1B (L1 Real Text) & Track 1C (R0 Recall) E2E Wall")
    ax.legend(loc="upper left", fontsize=7.5)

    out = FIGS / "fig3_track1_training_v3_vs_jax.png"
    fig.savefig(out, dpi=200)
    plt.close(fig)
    print(f"WROTE {out}")


def make_fig4(t2_v3, t1a_v3, t3_v3):
    fig, axes = plt.subplots(1, 2, figsize=(14.5, 5.0))
    fig.subplots_adjust(wspace=0.28, left=0.06, right=0.98, top=0.83, bottom=0.17)
    fig.suptitle(
        "Haswell-EP v3 OS & Systems Ablations — 2 MiB THP, vCPU Pinning, KERN_20 Prepack & 485 ns Lock-Free Barrier",
        fontsize=12.0, fontweight="bold", y=0.97,
    )

    # Panel A: Track 2 Decode THP & Pinning Ablation on B0_GQA
    ax = axes[0]
    modes = ["f16_kv32", "f16", "q8_kv16"]
    mlabels = ["F16C + FP32 KV\n(40 MiB arena)", "F16C + F16C KV\n(28 MiB arena)", "Q8_0 + F16C KV\n(24 MiB arena)"]
    base_map = {r["mode"]: r for r in t2_v3["rows"] if r["arch"] == "B0_GQA" and r["engine"].startswith("bcir_c11_v3")}
    ab_map = {(r["mode"], r["ablation"]): r for r in t2_v3["ablations"]}

    x = np.arange(len(modes))
    w = 0.19
    v_none = [ab_map[(m, "no_thp_no_pin")]["mean_4k_tok_s"] for m in modes]
    v_thp  = [ab_map[(m, "no_pin")]["mean_4k_tok_s"] for m in modes]
    v_pin  = [ab_map[(m, "no_thp")]["mean_4k_tok_s"] for m in modes]
    v_full = [base_map[m]["mean_4k_tok_s"] for m in modes]

    ax.bar(x - 1.5*w, v_none, w, label="4 KiB + Unpinned", color="#BDBDBD")
    ax.bar(x - 0.5*w, v_thp,  w, label="2 MiB THP Only",   color=C_BCIR_V2)
    ax.bar(x + 0.5*w, v_pin,  w, label="vCPU Pin Only",    color=C_GGML)
    bf = ax.bar(x + 1.5*w, v_full, w, label="Full v3 (2 MiB THP + Pin)", color=C_BCIR_V3)
    for i, bar in enumerate(bf):
        h = bar.get_height()
        pct = 100.0 * (h / v_none[i] - 1.0)
        ax.text(bar.get_x() + bar.get_width()/2, h + 15, f"{h:.0f}\n({pct:+.1f}%)",
                ha="center", va="bottom", fontsize=7.5, fontweight="bold", color=C_BCIR_V3)
    ax.set_xticks(x)
    ax.set_xticklabels(mlabels)
    ax.set_ylabel("4K Mean Decode Throughput (tok/s)")
    ax.set_ylim(0, 1240)
    ax.set_title("A. Track 2 B0_GQA Decode: 2 MiB THP & vCPU Pinning Ablation")
    ax.legend(loc="upper left", fontsize=7.5, ncol=2)
    bar_ns = t3_v3["systems_thp_barrier"]["lockfree_2t_barrier_ns"]
    ax.text(
        0.98, 0.96,
        f"Lock-free Dekker 2T barrier: {bar_ns:.1f} ns\nAnonHugePages: 0 → 24–40 MiB (100% THP)",
        transform=ax.transAxes, ha="right", va="top", fontsize=7.4,
        bbox=dict(boxstyle="round,pad=0.3", facecolor="#F0FAF5", edgecolor=C_BCIR_V3, alpha=0.94),
    )

    # Panel B: Track 1 B0_GQA Training Ablations (L1 & PR869 step_ms + init_s tradeoff)
    ax = axes[1]
    t1_base = {r["suite"]: r for r in t1a_v3["rows"] if r["arch"] == "B0_GQA" and r["engine"] == "BCIR_AVX2_V3"}
    t1_ab = {(r["suite"], r["ablation"]): r for r in t1a_v3["ablations"]}

    tags = ["no_prepack", "no_thp", "no_pin", "no_all_v3_env", "full_v3"]
    tlabels = ["No Prepack\n(KERN_0)", "No THP\n(4 KiB)", "No Pin\n(OS sched)", "No Prepack/\nTHP/Pin", "Full v3\n(All ON)"]
    xt = np.arange(len(tags))
    wt = 0.34
    l1_tok = [t1_base["L1_B8_T256_V4096"]["tok_s"] if t == "full_v3" else t1_ab[("L1_B8_T256_V4096", t)]["tok_s"] for t in tags]
    pr_tok = [t1_base["PR869_B8_T512_V8192"]["tok_s"] if t == "full_v3" else t1_ab[("PR869_B8_T512_V8192", t)]["tok_s"] for t in tags]
    l1_init = [t1_base["L1_B8_T256_V4096"]["cold_compile_s"] if t == "full_v3" else t1_ab[("L1_B8_T256_V4096", t)]["cold_compile_s"] for t in tags]
    pr_init = [t1_base["PR869_B8_T512_V8192"]["cold_compile_s"] if t == "full_v3" else t1_ab[("PR869_B8_T512_V8192", t)]["cold_compile_s"] for t in tags]

    bl = ax.bar(xt - wt/2, l1_tok, wt, label="L1 B8×T256 (tok/s)", color=C_BCIR_V3)
    bp = ax.bar(xt + wt/2, pr_tok, wt, label="PR869 B8×T512 (tok/s)", color=C_BCIR_V2)
    for bar, init_s in zip(bl, l1_init):
        h = bar.get_height()
        ax.text(bar.get_x() + bar.get_width()/2, h + 35, f"{h:.0f}\n({init_s:.2f}s)", ha="center", va="bottom", fontsize=7.0, fontweight="bold", color=C_BCIR_V3)
    for bar, init_s in zip(bp, pr_init):
        h = bar.get_height()
        ax.text(bar.get_x() + bar.get_width()/2, h + 35, f"{h:.0f}\n({init_s:.1f}s)", ha="center", va="bottom", fontsize=7.0, fontweight="bold", color=C_BCIR_V2)
    ax.set_xticks(xt)
    ax.set_xticklabels(tlabels, fontsize=8.0)
    ax.set_ylabel("Steady-State Training Throughput (tok/s)")
    ax.set_ylim(0, 3680)
    ax.set_title("B. Track 1 B0_GQA Training Ablation (labels show init_s)")
    ax.legend(loc="upper left", fontsize=7.8)
    l1_full = t1_base["L1_B8_T256_V4096"]
    l1_nop  = t1_ab[("L1_B8_T256_V4096", "no_prepack")]
    pr_full = t1_base["PR869_B8_T512_V8192"]
    pr_nothp = t1_ab[("PR869_B8_T512_V8192", "no_thp")]
    l1_pre_pct = 100.0 * (l1_full["tok_s"] / l1_nop["tok_s"] - 1.0)
    pr_thp_pct = 100.0 * (pr_full["tok_s"] / pr_nothp["tok_s"] - 1.0)
    ax.text(
        0.98, 0.96,
        f"mm_mode=0 Ablation (KERN_20 active):\n"
        f"• L1 Prepack: {l1_pre_pct:+.1f}% ({l1_nop['tok_s']:.0f}→{l1_full['tok_s']:.0f} tok/s)\n"
        f"• PR869 THP: {pr_thp_pct:+.1f}% steady ({pr_nothp['tok_s']:.0f}→{pr_full['tok_s']:.0f}),\n"
        f"  init {pr_nothp['cold_compile_s']:.2f}s→{pr_full['cold_compile_s']:.2f}s (amortized ~22 steps)",
        transform=ax.transAxes, ha="right", va="top", fontsize=7.2,
        bbox=dict(boxstyle="round,pad=0.32", facecolor="#FFF8EE", edgecolor=C_MKL, alpha=0.94),
    )

    out = FIGS / "fig4_haswell_v3_ablation_systems.png"
    fig.savefig(out, dpi=200)
    plt.close(fig)
    print(f"WROTE {out}")


def main():
    t3_v3    = load(RES / "track3_kernels_v3_opt.json")
    t3_v2    = load(V2_RES / "track3_kernels_v2_opt.json")
    t3_pr872 = load(V2_RES / "track3_kernels_pr872_baseline.json")
    t2_v3    = load(RES / "track2_zero_python_4k_decode_v3.json")
    t2_v2    = load(V2_RES / "track2_zero_python_4k_decode.json")
    t1a_v3   = load(RES / "track1a_bcir_v3_vs_jax_speed.json")
    t1a_v2   = load(V2_RES / "track1a_bcir_vs_jax_speed.json")
    t1b_v3   = load(RES / "track1b_l1_bcir_v3.json")
    t1b_v2   = load(V2_RES / "track1b_l1_bcir_vs_jax.json")
    t1c_v3   = load(RES / "track1c_r0_bcir_v3.json")
    t1c_v2   = load(V2_RES / "track1c_r0_bcir_vs_jax.json")

    make_fig1(t3_v3, t3_v2, t3_pr872)
    make_fig2(t2_v3, t2_v2)
    make_fig3(t1a_v3, t1a_v2, t1b_v3, t1b_v2, t1c_v3, t1c_v2)
    make_fig4(t2_v3, t1a_v3, t3_v3)


if __name__ == "__main__":
    main()
