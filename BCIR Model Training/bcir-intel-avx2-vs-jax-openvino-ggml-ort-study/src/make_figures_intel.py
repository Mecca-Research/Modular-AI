#!/usr/bin/env python3
"""Generate 5 publication-grade figures for the BCIR vs Intel AVX2/JAX/OpenVINO/ggml/ORT study."""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

WORK = Path(__file__).resolve().parent.parent
RES = WORK / "results"
FIG = WORK / "figures"
FIG.mkdir(parents=True, exist_ok=True)

plt.rcParams.update({
    "font.family": "DejaVu Sans",
    "font.size": 9.5,
    "axes.titlesize": 11,
    "axes.titleweight": "bold",
    "axes.labelsize": 9.5,
    "axes.grid": True,
    "grid.alpha": 0.25,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "legend.frameon": True,
    "legend.framealpha": 0.92,
})

C_BCIR = "#0B5ED7"
C_BCIR2 = "#084298"
C_PR872 = "#6EA8FE"
C_MKL = "#D9480F"
C_DNN = "#2B8A3E"
C_DNN_G = "#66A80F"
C_JAX64 = "#E8590C"
C_JAX32 = "#F76707"
C_GGML = "#1971C2"
C_OV = "#7048E8"
C_OV_RAW = "#C2255C"
C_ORT = "#495057"
C_MIX = "#0CA678"


def make_fig1():
    b_base = json.loads((RES / "track3_kernels_pr872_baseline.json").read_text())
    b_v2 = json.loads((RES / "track3_kernels_v2_opt.json").read_text())

    fig, axes = plt.subplots(1, 3, figsize=(17.5, 5.4), dpi=180)
    fig.suptitle(
        "Track 3: Direct C/C++ Microkernel Roofline on 2-Core Xeon Haswell-EP (147.2 GFLOP/s FP32 FMA Peak, Zero Python)",
        fontsize=12.5, fontweight="bold", y=0.98,
    )

    # Panel A: KERN_0 SGEMM % of Peak GFLOP/s
    ax = axes[0]
    k0 = b_v2["kern0_sgemm"]
    labels = [r["shape"].replace("PR869_", "P869\n").replace("L1_", "L1\n") for r in k0]
    x = np.arange(len(labels))
    w = 0.25
    v_bcir = [r["bcir_sel_2t_gflops"] for r in k0]
    v_mkl = [r["mkl_2t_gflops"] for r in k0]
    v_dnn = [r["onednn_2t_gflops"] for r in k0]
    b1 = ax.bar(x - w, v_bcir, w, label="BCIR KERN_0 (0 diffs)", color=C_BCIR)
    b2 = ax.bar(x, v_mkl, w, label="oneMKL 2026.0.3", color=C_MKL)
    b3 = ax.bar(x + w, v_dnn, w, label="oneDNN 3.15.0", color=C_DNN)
    ax.axhline(147.2, ls="--", lw=1.2, color="#212529", label="Haswell 2T FMA Peak (147.2)")
    for bars in (b1, b2, b3):
        for bar in bars:
            h = bar.get_height()
            ax.text(bar.get_x() + bar.get_width() / 2, h + 1.8, f"{h:.0f}", ha="center", va="bottom", fontsize=7.2)
    # Annotate MKL 1T != 2T determinism flaw on L1_LMH_NT
    ax.annotate(
        "MKL: 29,828\n1T≠2T diffs\n(BCIR: 0)",
        xy=(2, v_mkl[2]), xytext=(2.15, 137.0),
        fontsize=7.5, fontweight="bold", color="#A61E4D",
        bbox=dict(boxstyle="round,pad=0.25", fc="#FFF0F6", ec="#C2255C", lw=0.8),
        arrowprops=dict(arrowstyle="->", color="#C2255C", lw=0.9),
    )
    ax.set_xticks(x)
    ax.set_xticklabels(labels, fontsize=8.2)
    ax.set_ylabel("Throughput (GFLOP/s, 2T)")
    ax.set_ylim(0, 165)
    ax.set_title("A. KERN_0 SGEMM vs oneMKL & oneDNN")
    ax.legend(loc="lower right", fontsize=7.6)

    # Panel B: KERN_16 Flash GQA Fwd+Bwd Latency & Speedup
    ax = axes[1]
    k16_old = b_base["kern16_flash_gqa"]
    k16_new = b_v2["kern16_flash_gqa"]
    s_names = ["L1 B8×T256\n(Normal)", "L1 B8×T256\n(Sharp Subnorm)", "PR869 B8×T512\n(H8/KV2)"]
    # Normalize as speedup vs oneDNN Primitives (higher is better!)
    x = np.arange(len(s_names))
    w = 0.20
    sp_v2_tot = [r["onednn_prim_tot_2t_ms"] / r["bcir_tot_2t_ms"] for r in k16_new]
    sp_old_tot = [r_new["onednn_prim_tot_2t_ms"] / r_old["bcir_tot_2t_ms"] for r_old, r_new in zip(k16_old, k16_new)]
    sp_mkl_tot = [r["onednn_prim_tot_2t_ms"] / r["mkl_tot_2t_ms"] for r in k16_new]
    sp_v2_fwd_vs_graph = [r["onednn_graph_fwd_2t_ms"] / r["bcir_fwd_2t_ms"] for r in k16_new]

    r1 = ax.bar(x - 1.5 * w, sp_old_tot, w, label="PR #872 KERN_16 (Tot vs oneDNN)", color=C_PR872)
    r2 = ax.bar(x - 0.5 * w, sp_v2_tot, w, label="BCIR v2 6×16 ASM (Tot vs oneDNN)", color=C_BCIR)
    r3 = ax.bar(x + 0.5 * w, sp_v2_fwd_vs_graph, w, label="BCIR v2 Fwd vs oneDNN Graph SDPA", color=C_MIX)
    r4 = ax.bar(x + 1.5 * w, sp_mkl_tot, w, label="oneMKL 2026 (Tot vs oneDNN)", color=C_MKL)
    ax.axhline(1.0, ls="--", lw=1.1, color="#212529")
    for bars in (r1, r2, r3, r4):
        for bar in bars:
            h = bar.get_height()
            ax.text(bar.get_x() + bar.get_width() / 2, h + 0.03, f"{h:.2f}×", ha="center", va="bottom", fontsize=7.3, fontweight="bold")
    ax.set_xticks(x)
    ax.set_xticklabels(s_names, fontsize=8.3)
    ax.set_ylabel("Speedup Ratio (Higher = Faster, 1.0× = Intel Baseline)")
    ax.set_ylim(0, 2.05)
    ax.set_title("B. KERN_16 v2 Flash GQA (0 B Heap, 0-Bit 1T=2T)")
    ax.legend(loc="upper left", fontsize=7.3)

    # Panel C: KERN_13 CE & KERN_8/KERN_18 4K Decode Speedups
    ax = axes[2]
    k13 = b_v2["kern13_ce"]
    d_old = b_base["kern8_18_decode"]
    d_new = b_v2["kern8_18_decode"]
    cats = [
        "KERN_13 CE\nvs oneDNN\n(L1 2K×4K)",
        "KERN_13 CE\nvs MKL VML\n(L1 2K×4K)",
        "KERN_13 CE\nvs MKL VML\n(P869 4K×8K)",
        "KERN_8 F16C\nv2 vs PR#872\n(4K Decode)",
        "KERN_18 FP32\nvs Scalar\n(4K Decode)",
    ]
    vals = [
        k13[0]["speedup_vs_onednn_2t"],
        k13[0]["speedup_vs_mkl_2t"],
        k13[1]["speedup_vs_mkl_2t"],
        d_old["kern8_f16c_2t_us"] / d_new["kern8_f16c_2t_us"],
        d_new["kern18_speedup_vs_scalar"],
    ]
    cols = [C_DNN, C_MKL, C_MKL, C_MIX, C_BCIR]
    xp = np.arange(len(cats))
    bars = ax.bar(xp, vals, width=0.58, color=cols)
    ax.axhline(1.0, ls="--", lw=1.0, color="#212529")
    for bar, v in zip(bars, vals):
        ax.text(bar.get_x() + bar.get_width() / 2, v + 0.35, f"{v:.2f}×", ha="center", va="bottom", fontsize=8.5, fontweight="bold")
    ax.set_xticks(xp)
    ax.set_xticklabels(cats, fontsize=7.8)
    ax.set_ylabel("Speedup Factor (2T, 0-Bit 1T==2T)")
    ax.set_ylim(0, 17.5)
    ax.set_title("C. KERN_13 CE & KERN_8 / KERN_18 4K Decode Gains")

    fig.tight_layout(rect=[0, 0, 1, 0.93])
    out = FIG / "fig1_track3_kernel_roofline.png"
    fig.savefig(out)
    plt.close(fig)
    print(f"Saved {out}")


def make_fig2():
    data = json.loads((RES / "track1a_bcir_vs_jax_speed.json").read_text())["rows"]

    def get_row(suite, engine, arch):
        for r in data:
            if r["suite"] == suite and r["engine"] == engine and r["arch"] == arch:
                return r
        return None

    fig, axes = plt.subplots(1, 3, figsize=(17.5, 5.5), dpi=180)
    fig.suptitle(
        "Track 1A: BCIR AVX2 v2 vs JAX 0.12.2 (jax.jit + lax.scan OpenXLA CPU) — Speed, Compile Latency & Peak RSS",
        fontsize=12.5, fontweight="bold", y=0.98,
    )

    # Panel A: L1 B8xT256 Steady-State tok/s
    ax = axes[0]
    archs_l1 = ["B0_GQA", "WG11_WedgeGQA", "WG11_gNorm_t1", "MWMG_Hybrid", "Triad_GW_UniSLM"]
    alabels = ["B0\nGQA", "WG11\nWedge", "WG11\ngNorm_t1", "MWMG\nHybrid", "Triad\nUniSLM"]
    x = np.arange(len(archs_l1))
    w = 0.26
    bcir_v = [get_row("L1_B8_T256_V4096", "BCIR_AVX2", a)["tok_s"] for a in archs_l1]
    jax64_v = [get_row("L1_B8_T256_V4096", "JAX_XLA_FP64REC", a)["tok_s"] for a in archs_l1]
    jax32_v = [(get_row("L1_B8_T256_V4096", "JAX_XLA_FP32", a) or {}).get("tok_s", 0.0) for a in archs_l1]

    b1 = ax.bar(x - w, bcir_v, w, label="BCIR AVX2 v2 (FP64 MPK)", color=C_BCIR)
    b2 = ax.bar(x, jax64_v, w, label="JAX XLA (FP64 scan)", color=C_JAX64)
    b3 = ax.bar(x + w, jax32_v, w, label="JAX XLA (FP32 scan)", color="#FFA94D")
    for i, bar in enumerate(b1):
        sp = bcir_v[i] / jax64_v[i]
        ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 45, f"{bcir_v[i]:.0f}\n({sp:.2f}×)", ha="center", va="bottom", fontsize=7.2, fontweight="bold", color=C_BCIR2)
    for bar in b2:
        ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 30, f"{bar.get_height():.0f}", ha="center", va="bottom", fontsize=7.0)
    for bar in b3:
        if bar.get_height() > 0:
            ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 30, f"{bar.get_height():.0f}", ha="center", va="bottom", fontsize=7.0)
    ax.set_xticks(x)
    ax.set_xticklabels(alabels, fontsize=8.3)
    ax.set_ylabel("Steady-State Training Throughput (tok/s, 2T)")
    ax.set_ylim(0, 2950)
    ax.set_title("A. L1 Shape (B=8, T=256, V=4096, 6.45M)")
    ax.legend(loc="upper center", ncol=3, fontsize=7.0, columnspacing=0.8, handlelength=1.4)

    # Panel B: PR869 B8xT512 Steady-State tok/s
    ax = axes[1]
    archs_p = ["B0_GQA", "WG11_gNorm_t1", "MWMG_Hybrid", "Triad_GW_UniSLM"]
    plabels = ["B0\nGQA", "WG11\ngNorm_t1", "MWMG\nHybrid", "Triad\nUniSLM"]
    x = np.arange(len(archs_p))
    w = 0.27
    bcir_p = [get_row("PR869_B8_T512_V8192", "BCIR_AVX2", a)["tok_s"] for a in archs_p]
    jax64_p = [get_row("PR869_B8_T512_V8192", "JAX_XLA_FP64REC", a)["tok_s"] for a in archs_p]
    jax32_p = [(get_row("PR869_B8_T512_V8192", "JAX_XLA_FP32", a) or {}).get("tok_s", 0.0) for a in archs_p]

    b1 = ax.bar(x - w, bcir_p, w, label="BCIR AVX2 v2", color=C_BCIR)
    b2 = ax.bar(x, jax64_p, w, label="JAX XLA (FP64 scan)", color=C_JAX64)
    b3 = ax.bar(x + w, jax32_p, w, label="JAX XLA (FP32 scan)", color="#FFA94D")
    for i, bar in enumerate(b1):
        sp = bcir_p[i] / jax64_p[i]
        ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 20, f"{bcir_p[i]:.0f}\n({sp:.2f}×)", ha="center", va="bottom", fontsize=7.4, fontweight="bold", color=C_BCIR2)
    for bar in b2:
        ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 15, f"{bar.get_height():.0f}", ha="center", va="bottom", fontsize=7.2)
    for bar in b3:
        if bar.get_height() > 0:
            ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 15, f"{bar.get_height():.0f}", ha="center", va="bottom", fontsize=7.2)
    ax.set_xticks(x)
    ax.set_xticklabels(plabels, fontsize=8.5)
    ax.set_ylabel("Steady-State Training Throughput (tok/s, 2T)")
    ax.set_ylim(0, 1320)
    ax.set_title("B. PR869 Shape (B=8, T=512, V=8192, 16.8M)")
    ax.legend(loc="upper center", ncol=3, fontsize=7.0, columnspacing=0.8, handlelength=1.4)

    # Panel C: Isolated Peak RSS & Cold Compile
    ax = axes[2]
    items = [
        ("L1 B0", "L1_B8_T256_V4096", "B0_GQA"),
        ("L1 WG11", "L1_B8_T256_V4096", "WG11_gNorm_t1"),
        ("L1 MWMG", "L1_B8_T256_V4096", "MWMG_Hybrid"),
        ("P869 B0", "PR869_B8_T512_V8192", "B0_GQA"),
        ("P869 MWMG", "PR869_B8_T512_V8192", "MWMG_Hybrid"),
        ("P869 Triad", "PR869_B8_T512_V8192", "Triad_GW_UniSLM"),
    ]
    x = np.arange(len(items))
    w = 0.35
    rss_b = [get_row(s, "BCIR_AVX2", a)["peak_rss_mib"] for _, s, a in items]
    rss_j = [get_row(s, "JAX_XLA_FP64REC", a)["peak_rss_mib"] for _, s, a in items]
    comp_j = [get_row(s, "JAX_XLA_FP64REC", a)["cold_compile_s"] for _, s, a in items]

    b1 = ax.bar(x - w / 2, rss_b, w, label="BCIR AVX2 v2 RSS (init 0.2–0.5s)", color=C_BCIR)
    b2 = ax.bar(x + w / 2, rss_j, w, label="JAX XLA FP64 RSS (compile 3.6–15.5s)", color=C_JAX64)
    for i, (rb, rj, cj) in enumerate(zip(rss_b, rss_j, comp_j)):
        ax.text(x[i] - w / 2, rb + 55, f"{rb:.0f}", ha="center", va="bottom", fontsize=7.2, color=C_BCIR2, fontweight="bold")
        ax.text(x[i] + w / 2, rj + 55, f"{rj:.0f}\n({cj:.1f}s)", ha="center", va="bottom", fontsize=6.9, color="#B23A00")
    ax.set_xticks(x)
    ax.set_xticklabels([it[0] for it in items], fontsize=8.0, rotation=15)
    ax.set_ylabel("Isolated Process Peak RSS (MiB)")
    ax.set_ylim(0, 4700)
    ax.set_title("C. Peak RSS (MiB) & XLA Cold-Compile Time (s)")
    ax.legend(loc="upper left", fontsize=7.5)

    fig.tight_layout(rect=[0, 0, 1, 0.93])
    out = FIG / "fig2_track1a_bcir_vs_jax_speed_compile.png"
    fig.savefig(out)
    plt.close(fig)
    print(f"Saved {out}")


def make_fig3():
    r1b = json.loads((RES / "track1b_l1_bcir_vs_jax.json").read_text())["rows"]
    r1c = json.loads((RES / "track1c_r0_bcir_vs_jax.json").read_text())["rows"]

    fig, axes = plt.subplots(1, 2, figsize=(15.5, 5.6), dpi=180)
    fig.suptitle(
        "Track 1B & 1C: Matched Real-Text (L1, 120 Steps) & R0 Recall/WSD Training — BCIR AVX2 v2 vs JAX 0.12.2",
        fontsize=12.5, fontweight="bold", y=0.98,
    )

    # Panel A: L1 120-step dev BPB vs Wall Time (paired lines connecting BCIR <-> JAX!)
    ax = axes[0]
    archs = ["B0_GQA", "WG11_gNorm_t1", "MWMG_Hybrid", "Triad_GW_UniSLM"]
    colors = [C_ORT, C_BCIR, C_MIX, C_OV]
    placements = {
        "B0_GQA":          (137.0, 3.063),
        "WG11_gNorm_t1":   (143.0, 2.905),
        "MWMG_Hybrid":     (176.0, 3.144),
        "Triad_GW_UniSLM": (197.0, 3.068),
    }
    for a, col in zip(archs, colors):
        rb = next(r for r in r1b if r["engine"] == "BCIR_AVX2" and r["arch"] == a)
        rj = next(r for r in r1b if r["engine"] == "JAX_XLA_FP64REC" and r["arch"] == a)
        ax.plot([rb["total_wall_s"], rj["total_wall_s"]],
                [rb["eval"]["dev"]["bpb"], rj["eval"]["dev"]["bpb"]],
                color=col, lw=2.0, ls="--", alpha=0.75)
        ax.scatter(rb["total_wall_s"], rb["eval"]["dev"]["bpb"], s=95, marker="o", color=col, edgecolor="black", zorder=5)
        ax.scatter(rj["total_wall_s"], rj["eval"]["dev"]["bpb"], s=95, marker="s", color=col, edgecolor="black", zorder=5)
        sp = rj["total_wall_s"] / rb["total_wall_s"]
        tx, ty = placements[a]
        mid_x = 0.5 * (rb["total_wall_s"] + rj["total_wall_s"])
        ax.annotate(
            f"{a}: BCIR {sp:.2f}× faster\n(|ΔBPB|={abs(rb['eval']['dev']['bpb']-rj['eval']['dev']['bpb']):.4f})",
            xy=(rj["total_wall_s"] if a == "Triad_GW_UniSLM" else mid_x, rb["eval"]["dev"]["bpb"]),
            xytext=(tx, ty),
            ha="center", va="center", fontsize=7.8, fontweight="bold", color=col,
            bbox=dict(boxstyle="round,pad=0.22", fc="white", ec=col, alpha=0.92, lw=0.8),
            arrowprops=dict(arrowstyle="->", color=col, lw=0.85, alpha=0.75),
        )
    ax.scatter([], [], s=80, marker="o", color="#333333", label="BCIR AVX2 v2 (0.0s compile, 421–458 MiB RSS)")
    ax.scatter([], [], s=80, marker="s", color="#333333", label="JAX 0.12.2 XLA CPU (4.2–9.9s compile, 1,229–1,899 MiB RSS)")
    ax.set_xlabel("Total End-to-End 120-Step Wall Time (seconds, lower = faster)")
    ax.set_ylabel("Held-Out Dev Bits-per-Byte (BPB, lower = better)")
    ax.set_xlim(95, 245)
    ax.set_ylim(2.83, 3.185)
    ax.set_title("A. Track 1B L1 Real-Text Pareto Frontier (Exact BPB Parity)")
    ax.legend(loc="lower right", fontsize=8.0)

    # Panel B: Track 1C R0 Wall Time, RSS, & Ordered Recall (BCIR vs JAX)
    ax = axes[1]
    labels = [
        "WG11_gNorm_t1\nBCIR s101\n(2600 WSD)",
        "WG11_gNorm_t1\nBCIR s202\n(2600 WSD)",
        "WG11_gNorm_t1\nBCIR s303\n(2600 WSD)",
        "WG11_gNorm_t1\nJAX s202\n(2600 WSD)",
        "MWMG_Hybrid\nBCIR s202\n(900 cos)",
        "MWMG_Hybrid\nJAX s202\n(900 cos)",
    ]
    walls = [r["total_wall_s"] for r in r1c]
    ords = [r["eval"]["ordered_T64"]["acc"] * 100.0 for r in r1c]
    rsss = [r["peak_rss_mib"] for r in r1c]
    cols = [C_BCIR, C_BCIR, C_BCIR, C_JAX64, C_MIX, "#E67700"]

    x = np.arange(len(labels))
    bars = ax.bar(x, walls, width=0.58, color=cols)
    for i, (bar, w_s, o_p, r_m) in enumerate(zip(bars, walls, ords, rsss)):
        ax.text(
            bar.get_x() + bar.get_width() / 2, w_s + 8,
            f"{w_s:.0f}s\nord={o_p:.1f}%\n{r_m:.0f}MiB",
            ha="center", va="bottom", fontsize=7.6, fontweight="bold",
        )
    ax.annotate(
        "BCIR 2.01× faster\n& 4.46× lower RSS",
        xy=(1, 290), xytext=(0.45, 425),
        fontsize=8.0, fontweight="bold", color=C_BCIR2,
        bbox=dict(boxstyle="round,pad=0.25", fc="#E7F5FF", ec=C_BCIR, lw=0.8),
        arrowprops=dict(arrowstyle="->", color=C_BCIR, lw=1.0),
    )
    ax.annotate(
        "BCIR 2.32× faster\n& 6.11× lower RSS\n(same max_gn=6.26)",
        xy=(4, 162), xytext=(4.35, 395),
        fontsize=7.8, fontweight="bold", color="#087F5B",
        bbox=dict(boxstyle="round,pad=0.25", fc="#E6FCF5", ec=C_MIX, lw=0.8),
        arrowprops=dict(arrowstyle="->", color=C_MIX, lw=1.0),
    )
    ax.set_xticks(x)
    ax.set_xticklabels(labels, fontsize=7.8)
    ax.set_ylabel("Total Wall Time (seconds, lower = faster)")
    ax.set_ylim(0, 565)
    ax.set_title("B. Track 1C R0 Recall & WSD (WG11_gNorm_t1 + MWMG)")

    fig.tight_layout(rect=[0, 0, 1, 0.93])
    out = FIG / "fig3_track1bc_l1_r0_wg11_gnorm_t1_vs_jax.png"
    fig.savefig(out)
    plt.close(fig)
    print(f"Saved {out}")


def make_fig4():
    rows = json.loads((RES / "track2_zero_python_4k_decode.json").read_text())["rows"]
    by_eng = {r["engine"]: r for r in rows}

    fig, axes = plt.subplots(1, 2, figsize=(16.5, 6.1), dpi=180)
    fig.suptitle(
        "Track 2: Zero-Python Pure C/C++ Cached 4K Decode on Trained L1 Checkpoint (2-Core Xeon Haswell-EP, 100% Top-1 Parity)",
        fontsize=12.5, fontweight="bold", y=0.98,
    )

    # Panel A: Context Scaling Curve ctx = 64 -> 4096 (B0_GQA engines + MWMG showcase)
    ax = axes[0]
    ctxs = [64, 256, 1024, 2048, 4096]
    curves = [
        ("bcir_c11_MWMG_Hybrid_F16C", "BCIR MWMG_Hybrid F16C (1.1 MiB)", C_MIX, "-o", 2.2),
        ("bcir_c11_B0_GQA_v2_F16C", "BCIR v2 B0_GQA F16C (KERN_8 v2)", C_BCIR, "-s", 2.4),
        ("bcir_c11_B0_GQA_v2_FP32", "BCIR v2 B0_GQA FP32 (KERN_18)", "#339AF0", "-^", 2.2),
        ("ggml_v1.2.0_F16C", "ggml v1.2.0 B0_GQA F16C", C_MKL, "--D", 2.0),
        ("ggml_v1.2.0_FP32", "ggml v1.2.0 B0_GQA FP32", "#FD7E14", "--v", 1.9),
        ("openvino_2026.5.1_cpp_stateful_sdpa_f16kv", "OpenVINO 2026.5 SDPA (f16 KV)", C_OV, "-.P", 1.9),
        ("openvino_2026.5.1_cpp_stateful_sdpa_f32", "OpenVINO 2026.5 SDPA (f32 KV)", "#9775FA", ":p", 1.8),
        ("onnxruntime_c_api_cpu_ep", "ONNX Runtime 1.32.0 C API", C_ORT, ":x", 1.8),
        ("bcir_c11_B0_GQA_pr872_FP32", "BCIR PR #872 B0 FP32 (scalar)", "#ADB5BD", "--.", 1.5),
    ]
    for eng, lbl, col, fmt, lw in curves:
        if eng not in by_eng:
            continue
        r = by_eng[eng]
        ys = [r["tok_s_at_ctx"][str(c)] for c in ctxs]
        ax.plot(ctxs, ys, fmt, color=col, lw=lw, markersize=5.5, label=lbl)
    ax.set_xscale("log", base=2)
    ax.set_xticks(ctxs)
    ax.set_xticklabels([str(c) for c in ctxs])
    ax.set_xlabel("KV Cache Context Length (tokens, log2 scale)")
    ax.set_ylabel("Decode Throughput (tok/s, B=1, 2T)")
    ax.set_ylim(0, 2680)
    ax.set_title("A. Autoregressive Decode Scaling (ctx = 64 → 4,096)")
    ax.legend(loc="upper center", ncol=2, fontsize=7.1, columnspacing=0.9, handlelength=1.8)

    # Panel B: Horizontal Bar Chart of 4K Mean tok/s across all Pure C/C++ Runtimes
    ax = axes[1]
    order = [
        ("bcir_c11_MWMG_Hybrid_F16C", "BCIR v2 MWMG_Hybrid (F16C, 1.1 MiB)", C_MIX),
        ("bcir_c11_Triad_GW_UniSLM_F16C", "BCIR v2 Triad_GW_UniSLM (F16C, 2.1 MiB)", "#12B886"),
        ("bcir_c11_WG11_gNorm_t1_F16C", "BCIR v2 WG11_gNorm_t1 (F16C, 6.0 MiB)", "#20C997"),
        ("bcir_c11_B0_GQA_v2_F16C", "BCIR v2 B0_GQA (F16C, KERN_8 v2)", C_BCIR),
        ("bcir_c11_B0_GQA_pr872_F16C", "BCIR PR #872 B0_GQA (F16C, old KERN_8)", C_PR872),
        ("bcir_c11_B0_GQA_v2_FP32", "BCIR v2 B0_GQA (FP32, NEW KERN_18)", "#1C7ED6"),
        ("ggml_v1.2.0_F16C", "ggml v1.2.0 B0_GQA (F16C)", C_MKL),
        ("ggml_v1.2.0_FP32", "ggml v1.2.0 B0_GQA (FP32)", "#FD7E14"),
        ("openvino_2026.5.1_cpp_stateful_sdpa_f16kv", "OpenVINO 2026.5 StatefulSDPA (f16 KV)", C_OV),
        ("openvino_2026.5.1_cpp_stateful_sdpa_f32", "OpenVINO 2026.5 StatefulSDPA (f32 KV)", "#9775FA"),
        ("onnxruntime_c_api_cpu_ep", "ONNX Runtime 1.32.0 C API (FP32)", C_ORT),
        ("bcir_c11_B0_GQA_pr872_FP32", "BCIR PR #872 B0_GQA (FP32 scalar)", "#ADB5BD"),
        ("openvino_2026.5.1_cpp_f32", "OpenVINO 2026.5 Raw ONNX (unfused)", C_OV_RAW),
    ]
    y = np.arange(len(order))
    vals = [by_eng[k]["mean_4k_tok_s"] for k, _, _ in order]
    at4k = [by_eng[k]["tok_s_at_ctx"]["4096"] for k, _, _ in order]
    lbls = [l for _, l, _ in order]
    cols = [c for _, _, c in order]

    bars = ax.barh(y, vals, color=cols, height=0.68)
    ax.invert_yaxis()
    for bar, v, v4 in zip(bars, vals, at4k):
        ax.text(v + 16, bar.get_y() + bar.get_height() / 2, f"{v:.1f} tok/s (4K: {v4:.0f})", va="center", ha="left", fontsize=7.6, fontweight="bold")
    ax.set_yticks(y)
    ax.set_yticklabels(lbls, fontsize=8.0)
    ax.set_xlabel("Mean 4K Cached Decode Throughput (tok/s, 0→4,096 tokens, 2T)")
    ax.set_xlim(0, 1850)
    ax.set_title("B. Full 4K Mean Throughput & Tail Speed (at ctx=4096)")

    fig.tight_layout(rect=[0, 0, 1, 0.93])
    out = FIG / "fig4_track2_zero_python_4k_decode.png"
    fig.savefig(out)
    plt.close(fig)
    print(f"Saved {out}")


def make_fig5():
    t1a = json.loads((RES / "track1a_bcir_vs_jax_speed.json").read_text())["rows"]
    t2 = json.loads((RES / "track2_zero_python_4k_decode.json").read_text())["rows"]
    t3 = json.loads((RES / "track3_kernels_v2_opt.json").read_text())
    by2 = {r["engine"]: r for r in t2}

    fig, axes = plt.subplots(1, 2, figsize=(16.5, 5.7), dpi=180)
    fig.suptitle(
        "Systems Scorecard: Single-Model Peak Memory Footprint, Speedup Advantage & Determinism Across Tracks 1, 2 & 3",
        fontsize=12.5, fontweight="bold", y=0.98,
    )

    # Panel A: Peak Process RSS (log scale) across Training & Serving Engines (single-model serving peak)
    ax = axes[0]
    rss_items = [
        ("Track 2: BCIR v2 MWMG FP32", by2["bcir_c11_MWMG_Hybrid_FP32"]["peak_rss_mib"], C_MIX),
        ("Track 2: BCIR v2 B0 F16C", by2["bcir_c11_B0_GQA_v2_F16C"]["peak_rss_mib"], C_BCIR),
        ("Track 2: BCIR v2 B0 FP32", by2["bcir_c11_B0_GQA_v2_FP32"]["peak_rss_mib"], "#339AF0"),
        ("Track 2: ggml v1.2.0 F16C", by2["ggml_v1.2.0_F16C"]["peak_rss_mib"], C_MKL),
        ("Track 2: OpenVINO SDPA f32", by2["openvino_2026.5.1_cpp_stateful_sdpa_f32"]["peak_rss_mib"], C_OV),
        ("Track 2: ORT 1.32 C API", by2["onnxruntime_c_api_cpu_ep"]["peak_rss_mib"], C_ORT),
        ("Track 1A: BCIR L1 MWMG", next(r["peak_rss_mib"] for r in t1a if r["suite"] == "L1_B8_T256_V4096" and r["engine"] == "BCIR_AVX2" and r["arch"] == "MWMG_Hybrid"), C_BCIR),
        ("Track 1A: BCIR P869 MWMG", next(r["peak_rss_mib"] for r in t1a if r["suite"] == "PR869_B8_T512_V8192" and r["engine"] == "BCIR_AVX2" and r["arch"] == "MWMG_Hybrid"), "#1C7ED6"),
        ("Track 1A: JAX L1 MWMG", next(r["peak_rss_mib"] for r in t1a if r["suite"] == "L1_B8_T256_V4096" and r["engine"] == "JAX_XLA_FP64REC" and r["arch"] == "MWMG_Hybrid"), C_JAX64),
        ("Track 1A: JAX P869 MWMG", next(r["peak_rss_mib"] for r in t1a if r["suite"] == "PR869_B8_T512_V8192" and r["engine"] == "JAX_XLA_FP64REC" and r["arch"] == "MWMG_Hybrid"), "#C92A2A"),
        ("Track 2: OpenVINO Raw ONNX", by2["openvino_2026.5.1_cpp_f32"]["peak_rss_mib"], C_OV_RAW),
    ]
    y = np.arange(len(rss_items))
    vals = [v for _, v, _ in rss_items]
    bars = ax.barh(y, vals, color=[c for _, _, c in rss_items], height=0.66)
    ax.invert_yaxis()
    ax.set_xscale("log")
    ax.axvline(7987.0, ls="--", lw=1.2, color="#C92A2A", label="7.8 GiB VM RAM Ceiling")
    for bar, v in zip(bars, vals):
        ax.text(v * 1.10, bar.get_y() + bar.get_height() / 2, f"{v:.1f} MiB", va="center", ha="left", fontsize=7.8, fontweight="bold")
    ax.set_yticks(y)
    ax.set_yticklabels([n for n, _, _ in rss_items], fontsize=8.2)
    ax.set_xlabel("Isolated Single-Model Peak Process RSS (MiB, log scale — lower = better)")
    ax.set_xlim(25, 19500)
    ax.set_title("A. Isolated Single-Model Peak Process RSS")
    ax.legend(loc="upper right", fontsize=8.0)

    # Panel B: Head-to-Head BCIR v2 Speedup Ratio Summary (vs Best External Intel Baseline per Workload)
    ax = axes[1]
    k16_p = t3["kern16_flash_gqa"][2]
    k13_l1 = t3["kern13_ce"][0]
    k0_qkv = t3["kern0_sgemm"][0]
    k17 = t3["kern14_15_17"]["kern17_q15_topk"]

    ov_f32_sp = by2["bcir_c11_B0_GQA_v2_FP32"]["mean_4k_tok_s"] / by2["openvino_2026.5.1_cpp_stateful_sdpa_f32"]["mean_4k_tok_s"]
    ov_f16_sp = by2["bcir_c11_B0_GQA_v2_F16C"]["mean_4k_tok_s"] / by2["openvino_2026.5.1_cpp_stateful_sdpa_f16kv"]["mean_4k_tok_s"]

    comp_rows = [
        ("T3: KERN_0 SGEMM\nvs oneMKL 2026 (2T)", k0_qkv["bcir_sel_vs_mkl_2t"], "0 vs 29,828 diffs (LMH)"),
        ("T3: KERN_17 Q15 TopK\nvs MKL FP32 (1T)", k17["speedup_vs_mkl_fp32"], "2× less RAM, exact int64"),
        ("T3: KERN_16 Fwd\nvs oneDNN Graph SDPA", k16_p["speedup_fwd_vs_onednn_graph"], "0 B heap vs 256 MiB"),
        ("T3: KERN_16 Fwd+Bwd\nvs oneDNN Primitives", k16_p["speedup_tot_vs_onednn_prim"], "0-bit 1T==2T"),
        ("T3: KERN_13 CE Loss\nvs oneDNN / MKL VML", k13_l1["speedup_vs_onednn_2t"], "2.90× vs MKL VML"),
        ("T1A: L1 B0_GQA Train\nvs JAX XLA (steady)", 1258.34 / 970.10, "2.56× lower RSS"),
        ("T1A: L1 MWMG Train\nvs JAX XLA FP64 scan", 1983.02 / 932.70, "4.08× lower RSS"),
        ("T2: B0_GQA FP32 4K\nvs ggml v1.2.0 FP32", by2["bcir_c11_B0_GQA_v2_FP32"]["mean_4k_tok_s"] / by2["ggml_v1.2.0_FP32"]["mean_4k_tok_s"], f"{ov_f32_sp:.2f}× vs OV SDPA, 2.0× less RSS"),
        ("T2: B0_GQA F16C 4K\nvs ggml v1.2.0 F16C", by2["bcir_c11_B0_GQA_v2_F16C"]["mean_4k_tok_s"] / by2["ggml_v1.2.0_F16C"]["mean_4k_tok_s"], f"{ov_f16_sp:.2f}× vs OV f16KV, 1.6× less RSS"),
        ("T2: MWMG F16C 4K\nvs ggml B0 F16C", by2["bcir_c11_MWMG_Hybrid_F16C"]["mean_4k_tok_s"] / by2["ggml_v1.2.0_F16C"]["mean_4k_tok_s"], "10.9× smaller KV, 2.0× less RSS"),
    ]
    y = np.arange(len(comp_rows))
    ratios = [r[1] for r in comp_rows]
    cols = [C_BCIR if r >= 1.0 else "#E67700" for r in ratios]
    bars = ax.barh(y, ratios, color=cols, height=0.66)
    ax.invert_yaxis()
    ax.axvline(1.0, ls="--", lw=1.2, color="#212529")
    for bar, (lbl, rat, note) in zip(bars, comp_rows):
        ax.text(rat + 0.05, bar.get_y() + bar.get_height() / 2, f"{rat:.2f}×  ({note})", va="center", ha="left", fontsize=7.4, fontweight="bold")
    ax.set_yticks(y)
    ax.set_yticklabels([r[0] for r in comp_rows], fontsize=7.9)
    ax.set_xlabel("BCIR v2 Speedup Ratio vs Fastest External Intel Baseline (>1.0× = BCIR Wins)")
    ax.set_xlim(0, 4.45)
    ax.set_title("B. Honest Head-to-Head Scorecard (Every Track)")

    fig.tight_layout(rect=[0, 0, 1, 0.93])
    out = FIG / "fig5_intel_scorecard_rss_determinism.png"
    fig.savefig(out)
    plt.close(fig)
    print(f"Saved {out}")


def main():
    make_fig1()
    make_fig2()
    make_fig3()
    make_fig4()
    make_fig5()
    print("ALL 5 FIGURES GENERATED!")


if __name__ == "__main__":
    main()
