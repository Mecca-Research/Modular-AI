"""Generate all 6 publication-grade 300-DPI figures and SHA-256 results/MANIFEST.json
for the 600M BCIR-Opt vs BCIR-ASN1 vs PyTorch comparative throughput & coherence study.
"""
from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

STUDY_ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = STUDY_ROOT / "results"
FIGURES_DIR = STUDY_ROOT / "figures"
FIGURES_DIR.mkdir(parents=True, exist_ok=True)

# Clean colorblind-friendly palette
C_OPT = "#1b6ca8"      # Deep cobalt blue (BCIR-Opt-600M)
C_ASN1 = "#0f9d58"     # Emerald green (BCIR-ASN1-600M)
C_DENSE = "#6a4c93"    # Muted purple (BCIR-Dense-600M control)
C_PT = "#d94e34"       # Vermilion red (PyTorch-600M)
C_PTMOE = "#e08e45"    # Warm amber (PyTorch-MoE-600M control)
C_GRAY = "#5c6770"

plt.rcParams.update({
    "font.family": "DejaVu Sans",
    "font.size": 9.5,
    "axes.titlesize": 10.5,
    "axes.titleweight": "bold",
    "axes.labelsize": 9.5,
    "axes.edgecolor": "#333333",
    "axes.linewidth": 0.8,
    "grid.color": "#dddddd",
    "grid.linewidth": 0.6,
    "legend.framealpha": 0.92,
    "legend.edgecolor": "#cccccc",
    "figure.facecolor": "white",
    "savefig.facecolor": "white",
})


def load_json(name: str) -> dict:
    return json.loads((RESULTS_DIR / name).read_text())


def load_csv(name: str) -> list[dict]:
    with open(RESULTS_DIR / name, newline="") as f:
        return list(csv.DictReader(f))


def fig1_tokens_per_sec_frontier(s1: dict, s2: dict) -> Path:
    dec = s1["decode_throughput"]
    pf = s1["prefill_throughput"]
    bpt = float(s1["bytes_per_bpe_token"])

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.5, 5.4), gridspec_kw={"width_ratios": [1.35, 1.0]})

    # Panel A: Autoregressive Decode tok/s across models & precision configs
    order = [
        ("PyTorch_Dense_FP32_MKL_SDPA", "PyTorch-600M\n(FP32 MKL)", C_PT),
        ("PyTorch_Dense_Dynamic_QINT8", "PyTorch-600M\n(Dyn QINT8)", "#b53c28"),
        ("BCIR_Dense_FP32_AVX2_4Row", "BCIR-Dense\n(FP32 AVX2)", C_DENSE),
        ("PyTorch_MoE_FP32_MKL_SDPA", "PyTorch-MoE\n(FP32 MKL)", C_PTMOE),
        ("BCIR_Dense_Hetero_FP16_Q8_Q4", "BCIR-Dense\n(Hetero Q8/Q4)", "#8d6cb8"),
        ("FP32_AVX2_4Row", "BCIR-Opt\n(FP32 AVX2)", "#5899d6"),
        ("FP16_F16C_4Row", "BCIR-Opt\n(FP16 F16C)", "#3880c4"),
        ("BCIRQ8_I8_vpmaddubsw", "BCIR-Opt\n(BCIRQ8 i8)", "#2672b5"),
        ("BCIR_Opt_Hetero_FP16_Q8_Q4", "BCIR-Opt-600M\n(Hetero Q8/Q4)", C_OPT),
        ("BCIR_ASN1_Hetero_StaticK2_COER", "BCIR-ASN1\n(CHOICE k=2)", "#28b463"),
        ("BCIR_ASN1_Hetero_DynK_m003_COER", "BCIR-ASN1-600M\n(COER Dyn-K)", C_ASN1),
    ]
    dec_map = {r["config"]: r for r in dec}
    labels, vals, cols = [], [], []
    for cfg, lbl, col in order:
        if cfg in dec_map:
            labels.append(lbl)
            vals.append(float(dec_map[cfg]["tok_per_s"]))
            cols.append(col)

    y = np.arange(len(labels))
    bars = ax1.barh(y, vals, color=cols, height=0.68, edgecolor="#222222", linewidth=0.5)
    ax1.set_yticks(y)
    ax1.set_yticklabels(labels, fontsize=8.5)
    ax1.set_xlabel("Autoregressive Decode Throughput (BPE tokens / second)")
    ax1.set_title("A. 600M Decode Tokens/s Frontier (2-Core AVX2, T=64–256)")
    ax1.grid(axis="x", linestyle="--", alpha=0.7)
    ax1.set_xlim(0, max(vals) * 1.46)

    pt_base = float(dec_map["PyTorch_Dense_FP32_MKL_SDPA"]["tok_per_s"])
    for bar, v in zip(bars, vals):
        mult = v / max(pt_base, 1e-9)
        ax1.text(
            v + max(vals) * 0.015,
            bar.get_y() + bar.get_height() / 2.0,
            f"{v:.2f} tok/s ({mult:.1f}× | {v*bpt:.0f} B/s)",
            va="center", ha="left", fontsize=7.8, fontweight="bold" if v == max(vals) else "normal",
        )

    # Panel B: Prefill (T=256, 512) & Training (T=256) Throughput Comparison
    pf256 = {r["model"]: float(r["prefill_tok_per_s"]) for r in pf if int(r["seq_len"]) == 256}
    pf512 = {r["model"]: float(r["prefill_tok_per_s"]) for r in pf if int(r["seq_len"]) == 512}
    tr_map = {r["model"]: float(r["mean_train_tok_per_s"]) for r in s2["model_summary"]}
    tr_map["PyTorch-MoE-600M"] = float(s2["pytorch_moe_train_tok_per_s_ctrl"])

    m_order = [
        ("PyTorch-600M", "PyTorch\n600M", C_PT),
        ("PyTorch-MoE-600M", "PyTorch\nMoE-600M", C_PTMOE),
        ("BCIR-Dense-600M", "BCIR\nDense-600M", C_DENSE),
        ("BCIR-Opt-600M", "BCIR-Opt\n600M", C_OPT),
        ("BCIR-ASN1-600M", "BCIR-ASN1\n600M", C_ASN1),
    ]
    x = np.arange(len(m_order))
    w = 0.26
    v_pf256 = [pf256.get(m, 0.0) for m, _, _ in m_order]
    v_pf512 = [pf512.get(m, 0.0) for m, _, _ in m_order]
    v_tr = [tr_map.get(m, 0.0) for m, _, _ in m_order]

    b1 = ax2.bar(x - w, v_pf256, width=w, label="Prefill T=256 (tok/s)", color="#2b7bba", edgecolor="#222", lw=0.5)
    b2 = ax2.bar(x, v_pf512, width=w, label="Prefill T=512 (tok/s)", color="#5ea4d8", edgecolor="#222", lw=0.5)
    b3 = ax2.bar(x + w, v_tr, width=w, label="Live Train T=256 (tok/s)", color="#0f9d58", edgecolor="#222", lw=0.5)

    for grp in (b1, b2, b3):
        for bar in grp:
            h = bar.get_height()
            if h > 0:
                ax2.text(bar.get_x() + bar.get_width() / 2.0, h + max(v_pf512) * 0.02,
                         f"{h:.1f}", ha="center", va="bottom", fontsize=7.4, rotation=90)

    ax2.set_xticks(x)
    ax2.set_xticklabels([lbl for _, lbl, _ in m_order], fontsize=8.5)
    ax2.set_ylabel("Throughput (BPE tokens / second)")
    ax2.set_title("B. 600M Prefill & Live Training Tokens/s")
    ax2.set_ylim(0, max(v_pf256 + v_pf512 + v_tr) * 1.36)
    ax2.grid(axis="y", linestyle="--", alpha=0.7)
    ax2.legend(loc="upper right", fontsize=8.1)

    fig.suptitle("600M Tokens/Second Frontier: BCIR-Opt-600M vs BCIR-ASN1-600M vs PyTorch-600M (V=4096 Native BPE)", fontsize=11.5, fontweight="bold", y=0.98)
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    out = FIGURES_DIR / "fig1_600m_tokens_per_sec_frontier.png"
    fig.savefig(out, dpi=300)
    plt.close(fig)
    return out


def fig2_context_scaling_128k(s1: dict) -> Path:
    rows = s1["context_scaling"]
    by_m: dict[str, list[dict]] = {}
    for r in rows:
        by_m.setdefault(r["model"], []).append(r)

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.2, 5.1))
    styles = {
        "BCIR-ASN1-600M": (C_ASN1, "o-", "BCIR-ASN1-600M (CHOICE MX6/Q4 + COER Dyn-K + MLA FP16)"),
        "BCIR-Opt-600M": (C_OPT, "s-", "BCIR-Opt-600M (Hetero FP16/Q8/Q4 + MLA FP16)"),
        "PyTorch-MoE-600M": (C_PTMOE, "^--", "PyTorch-MoE-600M (FP32 GQA Control)"),
        "PyTorch-600M": (C_PT, "D--", "PyTorch-600M (FP32 Dense GQA)"),
    }

    for m, (col, mk, lbl) in styles.items():
        if m not in by_m:
            continue
        pts = sorted(by_m[m], key=lambda r: int(r["context_len"]))
        xs = [int(r["context_len"]) for r in pts]
        ys = [float(r["tok_per_s"]) for r in pts]
        mems = [float(r["total_deploy_plus_ctx_mib"]) for r in pts]
        ax1.plot(xs, ys, mk, color=col, lw=2.0, markersize=6, label=lbl)
        ax2.plot(xs, mems, mk, color=col, lw=2.0, markersize=6, label=lbl)

    # Dynamic non-overlapping endpoint annotations from measured data
    asn1_128k = next(r for r in by_m["BCIR-ASN1-600M"] if int(r["context_len"]) == 131072)
    opt_128k = next(r for r in by_m["BCIR-Opt-600M"] if int(r["context_len"]) == 131072)
    asn1_16k = next(r for r in by_m["BCIR-ASN1-600M"] if int(r["context_len"]) == 16384)
    pt_16k = next(r for r in by_m["PyTorch-600M"] if int(r["context_len"]) == 16384)
    ptm_4k = next(r for r in by_m["PyTorch-MoE-600M"] if int(r["context_len"]) == 4096)
    ratio_16k = float(asn1_16k["tok_per_s"]) / float(pt_16k["tok_per_s"])

    ax1.annotate(f"{float(asn1_128k['tok_per_s']):.2f} tok/s\n(128K)", (131072, float(asn1_128k["tok_per_s"])),
                 textcoords="offset points", xytext=(-6, 10), ha="right", fontsize=7.8, color=C_ASN1, fontweight="bold")
    ax1.annotate(f"{float(pt_16k['tok_per_s']):.2f} tok/s\n({ratio_16k:.1f}× slower)", (16384, float(pt_16k["tok_per_s"])),
                 textcoords="offset points", xytext=(0, 9), ha="center", fontsize=7.6, color=C_PT, fontweight="bold")
    ax1.annotate(f"{float(ptm_4k['tok_per_s']):.2f}", (4096, float(ptm_4k["tok_per_s"])),
                 textcoords="offset points", xytext=(6, 2), fontsize=7.6, color=C_PTMOE, fontweight="bold")

    ax2.annotate(f"{float(asn1_128k['total_deploy_plus_ctx_mib']):.0f} MiB (ASN1)\n{float(opt_128k['total_deploy_plus_ctx_mib']):.0f} MiB (Opt)",
                 (131072, float(opt_128k["total_deploy_plus_ctx_mib"])), textcoords="offset points", xytext=(-8, 12), ha="right", fontsize=7.8, color=C_ASN1, fontweight="bold")
    ax2.annotate(f"{float(pt_16k['total_deploy_plus_ctx_mib']):,.0f} MiB\n(@16K)", (16384, float(pt_16k["total_deploy_plus_ctx_mib"])),
                 textcoords="offset points", xytext=(-6, 10), ha="right", fontsize=7.8, color=C_PT, fontweight="bold")
    ax2.annotate(f"{float(ptm_4k['total_deploy_plus_ctx_mib']):,.0f} MiB", (4096, float(ptm_4k["total_deploy_plus_ctx_mib"])),
                 textcoords="offset points", xytext=(-6, -16), ha="right", fontsize=7.6, color=C_PTMOE, fontweight="bold")

    pt_128k_mib = next(r["deploy_plus_128k_mib"] for r in s1["atlas"] if "PyTorch-600M" in r["model"])
    pt_pts = sorted(by_m["PyTorch-600M"], key=lambda r: int(r["context_len"]))
    ax2.plot([int(pt_pts[-1]["context_len"]), 131072], [float(pt_pts[-1]["total_deploy_plus_ctx_mib"]), pt_128k_mib],
             ":", color=C_PT, lw=1.6, alpha=0.85)
    ax2.scatter([131072], [pt_128k_mib], color=C_PT, marker="x", s=55, zorder=5)
    ax2.annotate(f"PyTorch 128K analytical:\n{pt_128k_mib:,.0f} MiB (>7.8 GiB host)",
                 (131072, pt_128k_mib), textcoords="offset points", xytext=(-18, -36), ha="right", fontsize=7.8, color=C_PT, fontweight="bold",
                 arrowprops=dict(arrowstyle="->", color=C_PT, lw=0.8))
    ax2.axhline(7987.0, color="#666666", linestyle="-.", lw=1.1, alpha=0.8)
    ax2.text(280, 8180.0, "Host physical RAM ceiling (7.8 GiB)", fontsize=7.8, color="#555555")

    for ax in (ax1, ax2):
        ax.set_xscale("log", base=2)
        ax.set_xticks([256, 1024, 4096, 16384, 32768, 65536, 131072])
        ax.set_xticklabels(["256", "1K", "4K", "16K", "32K", "64K", "128K"])
        ax.set_xlabel("Active Context Length (BPE tokens; 128K tok ≈ 327 KiB UTF-8)")
        ax.grid(True, linestyle="--", alpha=0.65)

    ax1.set_ylabel("Autoregressive Decode Speed (tokens / second)")
    ax1.set_title("A. Sustained Decode Tokens/s Across Context (256 → 128K)")
    ax1.set_ylim(-1.0, 42.0)
    ax1.legend(loc="upper right", fontsize=7.6)

    ax2.set_ylabel("Deploy Weights + Live KV/Recurrent State (MiB)")
    ax2.set_title("B. Total Deploy + Context Footprint (MLA Latent PagedKV vs GQA)")
    ax2.set_ylim(0, max(pt_128k_mib * 1.14, 9300.0))

    fig.suptitle("600M Long-Context Scaling to 128K Tokens: Absorbed FP16 MLA PagedKV vs PyTorch Dense GQA", fontsize=11.5, fontweight="bold", y=0.98)
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    out = FIGURES_DIR / "fig2_600m_context_scaling_128k.png"
    fig.savefig(out, dpi=300)
    plt.close(fig)
    return out


def fig3_training_curves_and_ctx_sweep(s0: dict, s2: dict) -> Path:
    traj = load_csv("stage2_600m_training_trajectories.csv")
    ctx = s2["context_train_sweep"]
    corpus_m = float(s0["corpus"]["total_bpe_tokens"]) / 1e6

    fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(14.6, 4.7))
    m_styles = {
        "BCIR-Opt-600M": (C_OPT, "s-"),
        "BCIR-ASN1-600M": (C_ASN1, "o-"),
        "PyTorch-600M": (C_PT, "D-"),
    }

    by_m: dict[str, list[dict]] = {}
    for r in traj:
        by_m.setdefault(r["model"], []).append(r)

    # Panel A: Training loss vs wall-clock time (equal-wall-time 180s race!)
    for m, (col, mk) in m_styles.items():
        pts = by_m.get(m, [])
        ts = [float(r["cum_wall_s"]) for r in pts]
        ls = [float(r["train_loss"]) for r in pts]
        ax1.plot(ts, ls, mk, color=col, lw=1.8, markersize=4.5, label=f"{m} ({len(pts)} steps)")
    ax1.axvline(float(s2["wall_budget_s_per_model"]), color="#555555", ls="--", lw=1.0, label="180s budget")
    ax1.set_xlabel("Cumulative Wall-Clock Training Time (seconds)")
    ax1.set_ylabel("Batch Cross-Entropy Loss (nats)")
    ax1.set_title("A. Live 600M Equal-Wall-Time Training")
    ax1.grid(True, ls="--", alpha=0.65)
    ax1.legend(loc="lower left", fontsize=7.6)

    # Panel B: Held-out Val CE at Init, Equal-Token (1,536 tok), and Equal-Wall-Time (180s)
    ms = [r["model"] for r in s2["model_summary"]]
    x = np.arange(len(ms))
    w = 0.25
    v0 = [float(r["init_val_ce"]) for r in s2["model_summary"]]
    veq = [float(r["eqtok_val_ce"]) for r in s2["model_summary"]]
    vend = [float(r["eqtime_val_ce"]) for r in s2["model_summary"]]

    b0 = ax2.bar(x - w, v0, width=w, color="#9aa5b1", edgecolor="#222", lw=0.5, label="Init (step 0)")
    b1 = ax2.bar(x, veq, width=w, color="#5aa0d6", edgecolor="#222", lw=0.5, label=f"Equal-Token ({s2['equal_token_checkpoint_tokens']} tok)")
    b2 = ax2.bar(x + w, vend, width=w, color="#0f9d58", edgecolor="#222", lw=0.5, label="Equal-Wall-Time (180s)")
    for grp in (b0, b1, b2):
        for bar in grp:
            h = bar.get_height()
            ax2.text(bar.get_x() + bar.get_width() / 2.0, h + 0.08, f"{h:.2f}", ha="center", va="bottom", fontsize=7.4)
    ax2.set_xticks(x)
    ax2.set_xticklabels([m.replace("-600M", "\n600M") for m in ms], fontsize=8.5)
    ax2.set_ylabel("Held-Out Validation CE (nats, lower = better)")
    ax2.set_title("B. Held-Out Validation CE (Init / EqTok / EqTime)")
    ax2.set_ylim(0, max(v0) * 1.18)
    ax2.grid(axis="y", ls="--", alpha=0.65)
    ax2.legend(loc="lower right", fontsize=7.5)

    # Panel C: Context-Window Training Throughput Sweep (T = 128..1024)
    ctx_by_m: dict[str, list[dict]] = {}
    for r in ctx:
        ctx_by_m.setdefault(r["model"], []).append(r)
    y_offs = {"BCIR-ASN1-600M": 7, "BCIR-Opt-600M": -14, "PyTorch-600M": 7}
    for m, (col, mk) in m_styles.items():
        pts = sorted(ctx_by_m.get(m, []), key=lambda r: int(r["seq_len"]))
        if not pts:
            continue
        xs = [int(r["seq_len"]) for r in pts]
        ys = [float(r["train_tok_per_s"]) for r in pts]
        ax3.plot(xs, ys, mk, color=col, lw=2.0, markersize=6, label=m)
        dy = y_offs.get(m, 6)
        for xi, yi in zip(xs, ys):
            ax3.annotate(f"{yi:.1f}", (xi, yi), textcoords="offset points", xytext=(0, dy), ha="center", fontsize=7.6, color=col, fontweight="bold")
    all_ctx_ys = [float(r["train_tok_per_s"]) for r in ctx]
    ax3.set_xscale("log", base=2)
    ax3.set_xticks([128, 256, 512, 1024])
    ax3.set_xticklabels(["128", "256", "512", "1024"])
    ax3.set_ylim(0.0, max(all_ctx_ys + [28.0]) * 1.24)
    ax3.set_xlabel("Training Context Length T (BPE tokens)")
    ax3.set_ylabel("Training Step Throughput (tokens / second)")
    ax3.set_title("C. Context-Window Training Throughput Sweep")
    ax3.grid(True, ls="--", alpha=0.65)
    ax3.legend(loc="lower right", fontsize=7.8)

    fig.suptitle(f"Live 600M Training Race ({corpus_m:.2f}M Native-BPE Corpus, AdaBF16+Kahan vs PyTorch Adafactor+Checkpoint)", fontsize=11.3, fontweight="bold", y=0.98)
    fig.tight_layout(rect=[0, 0, 1, 0.93])
    out = FIGURES_DIR / "fig3_600m_training_curves_eqtime_eqtok.png"
    fig.savefig(out, dpi=300)
    plt.close(fig)
    return out


def fig4_asn1_codecs_coer_uper12_hwcrc(s0: dict, s1: dict) -> Path:
    c = s1["codec_benchmark"]
    a3 = s0["asn1_ecn_law_a3"]

    fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(14.6, 4.7))

    # Panel A: Token Shard Codecs (Size vs Decode Throughput)
    names = ["BTKS\nraw16", "ASN.1\nCOER", "cgen.py\nUPER-12", "Grouped\nUPER-12"]
    sizes = [c["raw16_bytes"], c["coer_bytes"], c["uper_bytes"], c["uper_bytes"]]
    mtoks = [c["raw16_dec_mtok_s"], c["coer_dec_mtok_s"], c["uper_cgen_dec_mtok_s"], c["uper12_grouped_dec_mtok_s"]]
    cols = [C_GRAY, C_OPT, "#4ba877", C_ASN1]

    x = np.arange(len(names))
    b_mt = ax1.bar(x - 0.18, mtoks, width=0.36, color=cols, edgecolor="#222", lw=0.5, label="Decode (Mtok/s)")
    ax1_r = ax1.twinx()
    b_sz = ax1_r.bar(x + 0.18, sizes, width=0.36, color="#f0c987", edgecolor="#555", lw=0.5, hatch="//", label="Chunk Size (B / 256 tok)")

    for bar, v in zip(b_mt, mtoks):
        ax1.text(bar.get_x() + bar.get_width() / 2.0, v + max(mtoks) * 0.02, f"{v:.0f}", ha="center", va="bottom", fontsize=7.5, fontweight="bold")
    for bar, v in zip(b_sz, sizes):
        ax1_r.text(bar.get_x() + bar.get_width() / 2.0, v + max(sizes) * 0.02, f"{v}B", ha="center", va="bottom", fontsize=7.4, color="#7a5210")

    ax1.set_xticks(x)
    ax1.set_xticklabels(names, fontsize=8.3)
    ax1.set_ylabel("Decode Speed (Mtok / second)")
    ax1_r.set_ylabel("Wire Bytes per 256-Token Chunk", color="#7a5210")
    ax1.set_ylim(0, max(mtoks) * 1.25)
    ax1_r.set_ylim(0, max(sizes) * 1.25)
    ax1.set_title("A. Token Shard Codecs (UPER-12 vs BTKS/COER)")
    ax1.grid(axis="y", ls="--", alpha=0.6)

    # Panel B: COER OPTIONAL MoETokenRoute Wire Bytes & Round-Trip ns
    r_names = ["Fixed C\nBinary", "COER\n(k=2 full)", "COER OPTIONAL\n(k=1 absent)"]
    r_bytes = [c["route_bin_bytes"], c["route_coer_k2_bytes"], c["route_coer_k1_bytes"]]
    r_ns = [c["route_bin_ns"], c["route_coer_k2_ns"], c["route_coer_k1_ns"]]
    xr = np.arange(len(r_names))
    br1 = ax2.bar(xr - 0.18, r_bytes, width=0.36, color=[C_GRAY, C_OPT, C_ASN1], edgecolor="#222", lw=0.5)
    ax2_r = ax2.twinx()
    br2 = ax2_r.bar(xr + 0.18, r_ns, width=0.36, color="#d98a6c", edgecolor="#444", lw=0.5, hatch="..")
    for bar, v in zip(br1, r_bytes):
        ax2.text(bar.get_x() + bar.get_width() / 2.0, v + 0.35, f"{v} B", ha="center", va="bottom", fontsize=8.0, fontweight="bold")
    for bar, v in zip(br2, r_ns):
        ax2_r.text(bar.get_x() + bar.get_width() / 2.0, v + max(r_ns) * 0.03, f"{v:.1f} ns", ha="center", va="bottom", fontsize=7.6, color="#8c361a")
    ax2.set_xticks(xr)
    ax2.set_xticklabels(r_names, fontsize=8.3)
    ax2.set_ylabel("Wire Footprint (bytes / layer-route)")
    ax2_r.set_ylabel("Encode + Decode Time (ns)", color="#8c361a")
    ax2.set_ylim(0, max(r_bytes) * 1.28)
    ax2_r.set_ylim(0, max(r_ns) * 1.32)
    ax2.set_title("B. COER OPTIONAL Presence-Bitmap Routing")
    ax2.grid(axis="y", ls="--", alpha=0.6)

    # Panel C: PR #828 Hardware CRC-32 (PCLMULQDQ) + Law A3 DER -> StreamPack v4
    h_names = ["Slicing-by-8\n(CRC-SLICE)", "PCLMULQDQ\n(bcir_digest_hw)"]
    h_vals = [c["crc_portable_mb_s"], c["crc_hw_mb_s"]]
    bh = ax3.bar(h_names, h_vals, color=[C_OPT, C_ASN1], width=0.50, edgecolor="#222", lw=0.6)
    for bar, v in zip(bh, h_vals):
        ax3.text(bar.get_x() + bar.get_width() / 2.0, v + max(h_vals) * 0.03, f"{v:,.0f} MB/s", ha="center", va="bottom", fontsize=8.6, fontweight="bold")
    ax3.set_ylabel("IEEE CRC-32 Throughput (MB / s)")
    ax3.set_ylim(0, max(h_vals) * 1.24)
    ax3.set_title(f"C. HW CRC-32 ({c['crc_hw_speedup']:.2f}×) & Law A3 StreamPack")
    ax3.grid(axis="y", ls="--", alpha=0.6)
    ax3.text(
        0.27, 0.62,
        f"Law A3 24L Plan:\n"
        f"DER {a3['law_a3_24L_streampack_der_bytes']:,} B →\n"
        f"Native {a3['law_a3_24L_streampack_native_bytes']:,} B\n"
        f"0-diff ({a3['law_a3_der_to_native_us']:.1f} µs)",
        transform=ax3.transAxes, ha="center", va="center", fontsize=7.8,
        bbox=dict(boxstyle="round,pad=0.38", facecolor="#f4f8fb", edgecolor=C_OPT, lw=0.8),
    )

    fig.suptitle("PR #814–#829 ASN.1 & StreamPack v4 Micro-Evidence (Workload-Scoped per Interface Roadmap §4.3)", fontsize=11.3, fontweight="bold", y=0.98)
    fig.tight_layout(rect=[0, 0, 1, 0.93])
    out = FIGURES_DIR / "fig4_asn1_codecs_coer_uper12_hwcrc.png"
    fig.savefig(out, dpi=300)
    plt.close(fig)
    return out


def fig5_cpp23_solvers_roofline_and_pareto24l(s1: dict, s2: dict) -> Path:
    sol = s1["cpp23_solvers"]
    dec_map = {r["config"]: float(r["tok_per_s"]) for r in s1["decode_throughput"]}
    par = s2["pareto_24l_probe"]

    fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(14.8, 4.8))

    # Panel A: PR #829 C++23 bcir_static_memory G26 Lower Bound vs Exact BnB vs First-Fit
    s_lbls = ["BCIR-Opt\n600M", "BCIR-ASN1\n600M", "Dense / PyTorch\n600M"]
    g26 = [r["g26_lower_bound_mib"] for r in sol]
    exact = [r["exact_bnb_mib"] for r in sol]
    ff = [r["first_fit_mib"] for r in sol]
    x = np.arange(len(s_lbls))
    w = 0.25
    ax1.bar(x - w, g26, width=w, color="#6c9bd2", edgecolor="#222", lw=0.5, label="G26 Lower Bound")
    ax1.bar(x, exact, width=w, color=C_ASN1, edgecolor="#222", lw=0.5, label="Exact BnB Optimum")
    ax1.bar(x + w, ff, width=w, color="#d98a6c", edgecolor="#222", lw=0.5, label="First-Fit Heuristic")
    for i in range(len(s_lbls)):
        ax1.text(x[i], exact[i] + max(ff) * 0.03, f"{exact[i]:.2f}\nMiB", ha="center", va="bottom", fontsize=7.6, fontweight="bold")
    ax1.set_xticks(x)
    ax1.set_xticklabels(s_lbls, fontsize=8.4)
    ax1.set_ylabel("Activation Scratch Peak (MiB)")
    ax1.set_ylim(0, max(ff) * 1.25)
    ax1.set_title("A. C++23 Static Memory Solver (PR #829 N5)")
    ax1.grid(axis="y", ls="--", alpha=0.65)
    ax1.legend(loc="upper left", fontsize=7.6)

    # Panel B: C++23 Roofline Ceiling vs Measured 600M Decode tok/s
    roof = [r["roofline_ceiling_tok_s"] for r in sol]
    meas = [
        dec_map["BCIR_Opt_Hetero_FP16_Q8_Q4"],
        dec_map["BCIR_ASN1_Hetero_DynK_m003_COER"],
        dec_map["PyTorch_Dense_FP32_MKL_SDPA"],
    ]
    b_r = ax2.bar(x - 0.18, roof, width=0.35, color="#b0c4de", edgecolor="#222", lw=0.5, label="C++23 Roofline Ceiling (18 GB/s)")
    b_m = ax2.bar(x + 0.18, meas, width=0.35, color=[C_OPT, C_ASN1, C_PT], edgecolor="#222", lw=0.5, label="Measured 600M Decode")
    for bar, v in zip(b_r, roof):
        ax2.text(bar.get_x() + bar.get_width() / 2.0, v + max(roof) * 0.02, f"{v:.1f}", ha="center", va="bottom", fontsize=7.6, color="#335577")
    for bar, v, rv in zip(b_m, meas, roof):
        pct = 100.0 * v / max(rv, 1e-9)
        ax2.text(bar.get_x() + bar.get_width() / 2.0, v + max(roof) * 0.02, f"{v:.1f}\n({pct:.0f}%)", ha="center", va="bottom", fontsize=7.5, fontweight="bold")
    ax2.set_xticks(x)
    ax2.set_xticklabels(s_lbls, fontsize=8.4)
    ax2.set_ylabel("Autoregressive Decode (tokens / second)")
    ax2.set_ylim(0, max(roof) * 1.28)
    ax2.set_title("B. C++23 Roofline Bound vs Measured Decode")
    ax2.grid(axis="y", ls="--", alpha=0.65)
    ax2.legend(loc="upper right", fontsize=7.5)

    # Panel C: 24-Layer 600M Empirical Pareto DAG Precision Allocation
    pbs = par["pareto_budgets"]
    b_lbls = [p["budget_name"].replace("_", "\n") for p in pbs]
    u_m = [p["uniform_mib"] for p in pbs]
    p_m = [p["propagate_mib"] for p in pbs]
    o_m = [p["pareto_mib"] for p in pbs]
    xp = np.arange(len(b_lbls))
    ax3.bar(xp - w, u_m, width=w, color="#9aa5b1", edgecolor="#222", lw=0.5, label="Cheapest Uniform")
    ax3.bar(xp, p_m, width=w, color="#5aa0d6", edgecolor="#222", lw=0.5, label="propagate_precision")
    bo = ax3.bar(xp + w, o_m, width=w, color=C_ASN1, edgecolor="#222", lw=0.5, label="optimize_precision_pareto")
    for bar, p in zip(bo, pbs):
        h = bar.get_height()
        ax3.text(bar.get_x() + bar.get_width() / 2.0, h + max(u_m) * 0.02,
                 f"{h:.0f}\n(-{p['pareto_vs_uniform_pct']:.0f}%)", ha="center", va="bottom", fontsize=7.3, fontweight="bold", color="#0c7a44")
    ax3.set_xticks(xp)
    ax3.set_xticklabels(b_lbls, fontsize=8.2)
    ax3.set_ylabel("24-Layer Weight Storage (MiB)")
    ax3.set_ylim(0, max(u_m) * 1.26)
    ax3.set_title("C. 24L 600M Exact Pareto-DAG Precision (PR #834)")
    ax3.grid(axis="y", ls="--", alpha=0.65)
    ax3.legend(loc="upper right", fontsize=7.4)

    fig.suptitle("PR #829 C++23 N5 Planning Solvers & PR #834 24-Layer Pareto Precision Contracts on 600M", fontsize=11.3, fontweight="bold", y=0.98)
    fig.tight_layout(rect=[0, 0, 1, 0.93])
    out = FIGURES_DIR / "fig5_cpp23_solvers_roofline_and_pareto24l.png"
    fig.savefig(out, dpi=300)
    plt.close(fig)
    return out


def fig6_coherence_mqar_and_p4(s2: dict) -> Path:
    ms = s2["model_summary"]
    mqar = s2["mqar_needle_recall"]
    ptq = s2["trained_ptq_p4"]

    fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(14.8, 4.8))

    # Panel A: Held-out Top-1 / Top-5 Accuracy & Generation Distinctness (post 180s live training)
    names = [r["model"].replace("-600M", "\n600M") for r in ms]
    top1 = [100.0 * float(r["eqtime_val_top1"]) for r in ms]
    top5 = [100.0 * float(r["eqtime_val_top5"]) for r in ms]
    d2 = [100.0 * float(r["distinct_2"]) for r in ms]
    x = np.arange(len(names))
    w = 0.25
    b1 = ax1.bar(x - w, top1, width=w, color=C_OPT, edgecolor="#222", lw=0.5, label="Val Top-1 (%)")
    b2 = ax1.bar(x, top5, width=w, color="#5aa0d6", edgecolor="#222", lw=0.5, label="Val Top-5 (%)")
    b3 = ax1.bar(x + w, d2, width=w, color=C_ASN1, edgecolor="#222", lw=0.5, label="Gen Distinct-2 (%)")
    for grp in (b1, b2, b3):
        for bar in grp:
            h = bar.get_height()
            ax1.text(bar.get_x() + bar.get_width() / 2.0, h + 1.8, f"{h:.1f}%", ha="center", va="bottom", fontsize=7.3)
    ax1.set_xticks(x)
    ax1.set_xticklabels(names, fontsize=8.4)
    ax1.set_ylabel("Percentage (%)")
    ax1.set_ylim(0, 128)
    ax1.set_title("A. Post-Training Accuracy & Generation Diversity")
    ax1.grid(axis="y", ls="--", alpha=0.65)
    ax1.legend(loc="upper center", ncol=3, fontsize=7.0, columnspacing=0.8, handlelength=1.4)

    # Panel B: MQAR Needle Tail CE across Context Lengths T=256..1024
    m_styles = {
        "BCIR-Opt-600M": (C_OPT, "s-"),
        "BCIR-ASN1-600M": (C_ASN1, "o-"),
        "PyTorch-600M": (C_PT, "D--"),
    }
    all_ys = []
    dy_map = {"BCIR-ASN1-600M": -14, "BCIR-Opt-600M": 8, "PyTorch-600M": 7}
    for m, (col, mk) in m_styles.items():
        pts = mqar.get(m, [])
        xs = [int(r["context_len"]) for r in pts]
        ys = [float(r["tail_ce_with_needle"]) for r in pts]
        all_ys.extend(ys)
        ax2.plot(xs, ys, mk, color=col, lw=2.0, markersize=6, label=m)
        dy = dy_map.get(m, 6)
        for xi, yi in zip(xs, ys):
            ax2.annotate(f"{yi:.2f}", (xi, yi), textcoords="offset points", xytext=(0, dy), ha="center", fontsize=7.5, color=col)
    ax2.set_xscale("log", base=2)
    ax2.set_xticks([256, 512, 1024])
    ax2.set_xticklabels(["256", "512", "1024"])
    if all_ys:
        span = max(max(all_ys) - min(all_ys), 0.12)
        ax2.set_ylim(min(all_ys) - 0.18 * span, max(all_ys) + 0.36 * span)
    ax2.set_xlabel("Needle-to-Query Context Distance T (tokens)")
    ax2.set_ylabel("Needle Tail Cross-Entropy (nats, lower = better)")
    ax2.set_title("B. Long-Range Needle Probe (T = 256 → 1024)")
    ax2.grid(True, ls="--", alpha=0.65)
    ax2.legend(loc="upper right", fontsize=7.6)

    # Panel C: Trained-Checkpoint Co-Gated P4 Fidelity (KL_f64 vs Decode tok/s)
    callouts = {
        "FP32":                 ("FP32",          (12,  -4), "left"),
        "FP16_F16C":            ("FP16 F16C",     (-68, -22), "right"),
        "BCIRQ8_I8":            ("BCIRQ8",        (-68,   2), "right"),
        "ASN1_CHOICE_StaticK2": ("ASN1 StaticK2", (-68,  14), "right"),
        "BCIR_Opt_Hetero":      ("Opt Hetero",    (-18, -26), "center"),
        "ASN1_CHOICE_DynK_m003":("ASN1 Dyn-K",    (10,   14), "left"),
    }
    for r in ptq:
        kl = max(float(r["kl_vs_f32"]), 1e-12)
        tps = float(r["tok_per_s"])
        col = C_ASN1 if "ASN1" in r["model"] else C_OPT
        mk = "o" if int(r["p4_cogated_pass"]) == 1 else "X"
        ax3.scatter([kl], [tps], color=col, marker=mk, s=75, edgecolor="#222", lw=0.7, zorder=5)
        short_name, offset, ha = callouts.get(r["format"], (r["format"], (8, 4), "left"))
        lbl = f"{short_name} ({tps:.1f})"
        ax3.annotate(
            lbl, (kl, tps), textcoords="offset points", xytext=offset, ha=ha, fontsize=7.2,
            fontweight="bold" if int(r["p4_cogated_pass"]) == 1 else "normal",
            arrowprops=dict(arrowstyle="-", color="#666666", lw=0.6),
        )
    ax3.axvline(0.01, color=C_PT, ls="--", lw=1.2, label="P4: |ΔCE|≤0.04, KL≤0.01, top1≥90% (●/✖)")
    all_ptq_tps = [float(r["tok_per_s"]) for r in ptq]
    ax3.set_xscale("log")
    ax3.set_xlim(1e-13, 12.0)
    ax3.set_ylim(max(0.0, min(all_ptq_tps + [20.0]) - 6.0), max(all_ptq_tps + [44.0]) + 6.0)
    ax3.set_xlabel("Trained-Checkpoint Mean KL_f64 vs FP32 (32-tok, log)")
    ax3.set_ylabel("Decode Throughput (tokens / second)")
    ax3.set_title("C. Trained 600M Co-Gated P4 Frontier")
    ax3.grid(True, ls="--", alpha=0.65)
    ax3.legend(loc="lower left", fontsize=6.9)

    fig.suptitle("600M Coherence, Long-Range Recall & Co-Gated P4 Quantization Fidelity (Post 180s Live Training)", fontsize=11.3, fontweight="bold", y=0.98)
    fig.tight_layout(rect=[0, 0, 1, 0.93])
    out = FIGURES_DIR / "fig6_600m_coherence_mqar_and_p4_fidelity.png"
    fig.savefig(out, dpi=300)
    plt.close(fig)
    return out


def fig7_wy_sparse_ham_tmsao(s3: dict) -> Path:
    fig, ((ax1, ax2), (ax3, ax4)) = plt.subplots(2, 2, figsize=(14.6, 9.8))

    # --- Panel A: Target (1) — 600M Prefill tok/s BEFORE (Serial) vs AFTER (Chunkwise WY+Tiled+Parallel MoE) ---
    pf = [r for r in s3["prefill_ablation"] if r["model"] in ("BCIR-Opt-600M", "BCIR-ASN1-600M")]
    labels_a = [f"{r['model'].replace('-600M','')}\nT={r['seq_len']}" for r in pf]
    v_bef = [float(r["before_serial_tok_s"]) for r in pf]
    v_aft = [float(r["after_wy_tok_s"]) for r in pf]
    v_pt = [float(r["pytorch_moe_ref_tok_s"]) for r in pf]
    xa = np.arange(len(pf))
    wa = 0.34
    ax1.bar(xa - wa / 2, v_bef, width=wa, color="#9aa5b1", edgecolor="#222", lw=0.5, label="BEFORE (Serial GDN-2 + 48-Barrier MoE)")
    ax1.bar(xa + wa / 2, v_aft, width=wa, color=[C_OPT if "Opt" in r["model"] else C_ASN1 for r in pf], edgecolor="#222", lw=0.5, label="AFTER (Chunkwise WY C=32 + Tiled + 1-Barrier MoE)")
    for i, r in enumerate(pf):
        if v_pt[i] > 0:
            ax1.hlines(v_pt[i], xa[i] - 0.42, xa[i] + 0.42, colors=C_PTMOE, linestyles="--", lw=1.6,
                       label="PyTorch-MoE-600M Ref (MKL)" if i == 1 else None)
        ax1.text(xa[i] + wa / 2, v_aft[i] + 4.5, f"{v_aft[i]:.1f}\n({r['speedup_vs_before']:.2f}×)",
                 ha="center", va="bottom", fontsize=7.5, fontweight="bold")
        ax1.text(xa[i] - wa / 2, v_bef[i] + 3.0, f"{v_bef[i]:.0f}", ha="center", va="bottom", fontsize=7.2, color="#444")
    ax1.set_xticks(xa)
    ax1.set_xticklabels(labels_a, fontsize=8.2)
    ax1.set_ylabel("Prefill Throughput (BPE tokens / second)")
    ax1.set_ylim(0, max(max(v_aft), max(v_pt) if v_pt else 0) * 1.25)
    ax1.set_title("A. Target (1): 600M Prefill Chunkwise WY GDN-2 + Parallel MoE")
    ax1.grid(axis="y", ls="--", alpha=0.65)
    ax1.legend(loc="upper left", fontsize=7.5)

    # --- Panel B: Target (2) — 600M Live Training tok/s & opt_ms Recovery ---
    opt_rows = s3["sparse_opt_ablation"]
    groups_b = [
        ("BCIR-Opt-600M", 64, "BCIR-Opt\nT=64"),
        ("BCIR-Opt-600M", 256, "BCIR-Opt\nT=256"),
        ("BCIR-ASN1-600M", 64, "BCIR-ASN1\nT=64"),
        ("BCIR-ASN1-600M", 256, "BCIR-ASN1\nT=256"),
    ]
    rmap = {(r["model"], int(r["seq_len"]), r["config"]): r for r in opt_rows}
    xb = np.arange(len(groups_b))
    wb = 0.26
    v_leg = [float(rmap[(m, T, "Legacy_Serial_ScalarDense")]["tok_per_s"]) for m, T, _ in groups_b]
    v_den = [float(rmap[(m, T, "WY_AVX2_2T_Dense")]["tok_per_s"]) for m, T, _ in groups_b]
    v_sp = [float(rmap[(m, T, "WY_AVX2_2T_SparseAdaBF16")]["tok_per_s"]) for m, T, _ in groups_b]
    ax2.bar(xb - wb, v_leg, width=wb, color="#9aa5b1", edgecolor="#222", lw=0.5, label="Legacy Serial + Scalar Dense AdaBF16")
    ax2.bar(xb, v_den, width=wb, color=C_OPT, edgecolor="#222", lw=0.5, label="WY + 2T Row-Major AVX2 Dense AdaBF16")
    ax2.bar(xb + wb, v_sp, width=wb, color=C_ASN1, edgecolor="#222", lw=0.5, label="WY + 2T AVX2 Sparse Active-Expert AdaBF16")
    for i, (m, T, _) in enumerate(groups_b):
        gain = float(rmap[(m, T, "WY_AVX2_2T_SparseAdaBF16")]["gain_vs_legacy_pct"])
        ax2.text(xb[i] - wb, v_leg[i] + 0.8, f"{v_leg[i]:.1f}", ha="center", va="bottom", fontsize=7.2, color="#444")
        ax2.text(xb[i], v_den[i] + 0.8, f"{v_den[i]:.1f}", ha="center", va="bottom", fontsize=7.2, color=C_OPT)
        ax2.text(xb[i] + wb, v_sp[i] + 0.8, f"{v_sp[i]:.1f}\n(+{gain:.0f}%)", ha="center", va="bottom", fontsize=7.3, fontweight="bold", color="#0c7a44")
    p5 = s3["p5_witness"]
    ax2.text(
        0.02, 0.78,
        f"P5-A (12st Sparse AdaBF16): w_max={p5['p5a_max_weight_abs_diff']:.1e}, loss_diff={p5['p5a_max_loss_abs_diff']:.1e}, 1T==2T=0\n"
        f"P5-B (20st Lazy-AdamW):     lazy={p5['p5b_lazy_vs_dense_max_abs']:.1e} vs naive_skip={p5['p5b_naive_skip_max_abs']:.1e}",
        transform=ax2.transAxes, fontsize=7.1, va="top",
        bbox=dict(boxstyle="round,pad=0.30", facecolor="#f4faf6", edgecolor=C_ASN1, lw=0.8),
    )
    ax2.set_xticks(xb)
    ax2.set_xticklabels([lbl for _, _, lbl in groups_b], fontsize=8.3)
    ax2.set_ylabel("Live 600M Training Step Throughput (tok/s)")
    ax2.set_ylim(0, max(v_den + v_sp) * 1.48)
    ax2.set_title("B. Target (2): 600M Training Step Recovery (Opt 12× Faster)")
    ax2.grid(axis="y", ls="--", alpha=0.65)
    ax2.legend(loc="upper left", fontsize=7.2)

    # --- Panel C: Target (3a) — Live 3-Tier HAM Sharded Disk -> RAM Cache -> L3-L1 Decode ---
    ham = s3["ham_sharding_sweep"]
    zipf_rows = [r for r in ham if r["routing_regime"] == "Zipfian_DomainLocal"]
    unif_rows = [r for r in ham if r["routing_regime"] == "Uniform_Control"]
    disk_mib = float(zipf_rows[0]["disk_pool_mib"]) if zipf_rows else 243.0
    pol_styles = [
        ("HAM_LRU", C_OPT, "s-", "HAM_LRU (Zipfian Domain-Local)"),
        ("HAM_LFU_HotPin", C_DENSE, "^-", "HAM_LFU_HotPin (Zipfian Domain-Local)"),
        ("HAM_Lookahead_Prefetch", C_ASN1, "o-", "HAM_Lookahead_Prefetch (Async I/O, Zipfian)"),
    ]
    for pname, col, mk, lbl in pol_styles:
        pts = sorted([r for r in zipf_rows if r["policy"] == pname], key=lambda r: float(r["ram_cache_mib"]))
        if pts:
            xs = [float(r["ram_cache_mib"]) for r in pts]
            ys = [float(r["tok_per_s"]) for r in pts]
            ax3.plot(xs, ys, mk, color=col, lw=2.0, markersize=6, label=lbl)
            if pname == "HAM_LFU_HotPin":
                # Highlight the scan-resistance win at 32 slots (20.2 MiB)
                ax3.annotate(f"LFU {ys[0]:.1f} ({100*pts[0]['hit_rate']:.1f}%)", (xs[0], ys[0]),
                             textcoords="offset points", xytext=(-8, 6), ha="right", fontsize=7.1, color=col, fontweight="bold")
            elif pname == "HAM_LRU":
                # Highlight the working-set knee at 64 slots (40.5 MiB < 45 MiB L3)
                if len(pts) >= 2:
                    ax3.annotate(f"LRU {ys[1]:.1f} ({100*pts[1]['hit_rate']:.1f}%)", (xs[1], ys[1]),
                                 textcoords="offset points", xytext=(8, 6), ha="left", fontsize=7.2, color=col, fontweight="bold")
            elif pname == "HAM_Lookahead_Prefetch":
                for j, (xi, yi, r) in enumerate(zip(xs, ys, pts)):
                    if j == 1:
                        ax3.annotate(f"{yi:.1f} ({100*r['hit_rate']:.1f}%)", (xi, yi),
                                     textcoords="offset points", xytext=(6, -15), ha="left", fontsize=7.0, color=col, fontweight="bold")
                    elif j == 4:
                        ax3.annotate(f"{yi:.1f} ({100*r['hit_rate']:.1f}%)", (xi, yi),
                                     textcoords="offset points", xytext=(0, -14), ha="center", fontsize=7.0, color=col, fontweight="bold")
    upts = sorted([r for r in unif_rows if r["policy"] == "HAM_Lookahead_Prefetch"], key=lambda r: float(r["ram_cache_mib"]))
    if upts:
        ax3.plot([float(r["ram_cache_mib"]) for r in upts], [float(r["tok_per_s"]) for r in upts],
                 "D--", color=C_PTMOE, lw=1.6, markersize=5.5, label="HAM_Lookahead_Prefetch (Uniform Control)")
    nocache = next((r for r in zipf_rows if r["policy"] == "NoCache_ColdDisk"), None)
    allram = next((r for r in zipf_rows if r["policy"] == "All_In_RAM"), None)
    if allram:
        ax3.axhline(float(allram["tok_per_s"]), color="#222222", ls=":", lw=1.3,
                    label=f"All_In_RAM Ceiling ({allram['tok_per_s']:.1f} tok/s, {disk_mib:.0f} MiB experts)")
    if nocache:
        ax3.scatter([0.0], [float(nocache["tok_per_s"])], color=C_PT, marker="X", s=80, zorder=6,
                    label=f"NoCache_ColdDisk ({nocache['tok_per_s']:.2f} tok/s)")
    ax3.set_xlabel(f"Tier 2 Bounded RAM Expert Cache Budget (MiB; {disk_mib:.1f} MiB on Disk)")
    ax3.set_ylabel("3-Tier Sharded Decode Throughput (tokens / second)")
    ax3.set_title("C. Target (3a): Live 3-Tier HAM Sharded Decode (0 Bit Diffs, R11 Coherent)")
    ax3.set_xlim(-18, 195)
    ax3.set_ylim(0, (float(allram["tok_per_s"]) * 1.24) if allram else 48)
    ax3.grid(True, ls="--", alpha=0.65)
    ax3.legend(loc="lower right", fontsize=7.0)

    # --- Panel D: Target (3b) — Multi-Token Batch Decode vs 5-Level Roofline (Distinct WS vs Amortized DRAM) ---
    l3_rows = s3["l3_hotpath_batch_sweep"]
    roof_by_scen = {r["scenario"]: r for r in s3["roofline_5level"]}
    bs = [1, 2, 4, 8]
    asn_pts = [next(r for r in l3_rows if r["model"] == "BCIR-ASN1-600M" and int(r["batch_tokens"]) == b) for b in bs]
    opt_pts = [next(r for r in l3_rows if r["model"] == "BCIR-Opt-600M" and int(r["batch_tokens"]) == b) for b in bs]
    scen_keys = [
        "BCIR-ASN1-600M_AllRAM_B1",
        "BCIR-ASN1-600M_L3Hotpath_B2",
        "BCIR-ASN1-600M_L3Hotpath_B4",
        "BCIR-ASN1-600M_L3Hotpath_B8",
    ]
    roof_asn = [float(roof_by_scen[k]["theoretical_max_tok_s"]) if k in roof_by_scen else 0.0 for k in scen_keys]
    roof_ws = [float(roof_by_scen[k].get("batch_working_set_mib", asn_pts[i]["active_weight_mib"])) if k in roof_by_scen else float(asn_pts[i]["active_weight_mib"]) for i, k in enumerate(scen_keys)]
    roof_dram_ms = [float(roof_by_scen[k]["dram_ms"]) if k in roof_by_scen else 0.0 for k in scen_keys]

    xd = np.arange(len(bs))
    wd = 0.26
    ax4.bar(xd - wd, [float(r["tok_per_s"]) for r in opt_pts], width=wd, color=C_OPT, edgecolor="#222", lw=0.5, label="Measured BCIR-Opt-600M (0 bit diffs vs B=1)")
    ax4.bar(xd, [float(r["tok_per_s"]) for r in asn_pts], width=wd, color=C_ASN1, edgecolor="#222", lw=0.5, label="Measured BCIR-ASN1-600M (0 bit diffs vs B=1)")
    ax4.bar(xd + wd, roof_asn, width=wd, color="#b0c4de", edgecolor="#222", lw=0.5, hatch="//", label="5-Level Roofline (Distinct WS > 45 MiB L3; Amortized DRAM)")
    for i, b in enumerate(bs):
        v_a = float(asn_pts[i]["tok_per_s"])
        sp_a = float(asn_pts[i]["speedup_vs_b1_direct"])
        ax4.text(xd[i], v_a + 3.0, f"{v_a:.1f}\n({sp_a:.2f}×)", ha="center", va="bottom", fontsize=7.2, fontweight="bold", color="#0c7a44")
        ax4.text(xd[i] + wd, roof_asn[i] + 3.0, f"{roof_asn[i]:.0f}\n({roof_dram_ms[i]:.1f}ms)", ha="center", va="bottom", fontsize=6.6, color="#335577")
    ax4.set_xticks(xd)
    ax4.set_xticklabels(
        [f"B={b}\nWS {roof_ws[i]:.0f}M\n({asn_pts[i]['eff_mib_per_tok']:.0f}M/tok)" for i, b in enumerate(bs)],
        fontsize=7.3,
    )
    ax4.set_ylabel("Aggregate Decode Throughput (tokens / second)")
    ax4.set_ylim(0, max(roof_asn + [float(r["tok_per_s"]) for r in asn_pts]) * 1.28)
    ax4.set_title("D. Target (3b): Batch Decode Amortization vs 5-Level Roofline (TMSAO-2)")
    ax4.grid(axis="y", ls="--", alpha=0.65)
    ax4.legend(loc="upper left", fontsize=6.9)

    hw = s3["hardware_probe"]
    fig.suptitle(
        f"600M Targets (1)–(3): Chunkwise WY GDN-2, P5 Sparse AdaBF16 & 3-Tier BCIR-HAM "
        f"({hw['vcpus']}× Xeon AVX2/FMA/F16C/PCLMULQDQ, L3=45 MiB, RAM={hw['ram_gib']:.1f} GiB)",
        fontsize=10.3, fontweight="bold", y=0.985,
    )
    fig.tight_layout(rect=[0, 0, 1, 0.955])
    out = FIGURES_DIR / "fig7_wy_gdn2_sparse_adabf16_and_ham_tmsao.png"
    fig.savefig(out, dpi=300)
    plt.close(fig)
    return out


def fig8_ham_systems_deep_dive(s4: dict) -> Path:
    """Fig 8: Stage 4 HAM Systems & Hardware Microarchitecture Deep-Dive (6 panels)."""
    fig, axes = plt.subplots(2, 3, figsize=(16.0, 9.6))
    ax1, ax2, ax3 = axes[0]
    ax4, ax5, ax6 = axes[1]

    # --- Panel A: 2-Core Cache Coherency & False Sharing ---
    coh_rows = s4["cache_coherency"]
    modes = [
        ("Interleaved_FalseSharing", "Interleaved\n(False Share)", "#c62828"),
        ("Unaligned_HalfSplit", "Unaligned\nHalf-Split", "#ef6c00"),
        ("Dynamic_Chunk64_Prior", "Dynamic\nChunk64", "#1565c0"),
        ("Static_2Core_64B_Aligned", "Static 2-Core\n64B-Aligned", "#0c8a4b"),
    ]
    w_micro = "Micro_4096x1024_FP16"
    w_odd = "Micro_390x1024_FP16_OddRows"
    w_full = "Full_600M_BCIR_ASN1_Decode_B1"
    sp_micro = [next(r["speedup_vs_interleaved"] for r in coh_rows if r["workload"] == w_micro and r["coherency_mode"] == m[0]) for m in modes]
    sp_odd = [next(r["speedup_vs_interleaved"] for r in coh_rows if r["workload"] == w_odd and r["coherency_mode"] == m[0]) for m in modes]
    sp_full = [next(r["speedup_vs_interleaved"] for r in coh_rows if r["workload"] == w_full and r["coherency_mode"] == m[0]) for m in modes]
    tok_full = [next(r["tok_per_s"] for r in coh_rows if r["workload"] == w_full and r["coherency_mode"] == m[0]) for m in modes]
    xa = np.arange(len(modes))
    wa = 0.26
    ax1.bar(xa - wa, sp_micro, width=wa, color="#4e79a7", edgecolor="#222", lw=0.5, label="4096×1024 FP16 GEMV")
    ax1.bar(xa, sp_odd, width=wa, color="#f28e2b", edgecolor="#222", lw=0.5, label="390×1024 Odd-Row GEMV")
    ax1.bar(xa + wa, sp_full, width=wa, color="#0c8a4b", edgecolor="#222", lw=0.5, label="Full 600M ASN1 Decode")
    for i in range(len(modes)):
        ax1.text(xa[i] - wa, sp_micro[i] + 0.03, f"{sp_micro[i]:.2f}×", ha="center", va="bottom", fontsize=6.4, color="#2b4c70")
        ax1.text(xa[i] + wa, sp_full[i] + 0.03, f"{sp_full[i]:.2f}×\n({tok_full[i]:.1f})", ha="center", va="bottom", fontsize=6.3, fontweight="bold", color="#0c6e3b")
    ax1.axhline(1.0, color="#666", ls=":", lw=0.8)
    ax1.set_xticks(xa)
    ax1.set_xticklabels([m[1] for m in modes], fontsize=7.4)
    ax1.set_ylabel("Speedup vs Interleaved 4-Row FS (×)")
    ax1.set_ylim(0, max(sp_micro + sp_odd + sp_full) * 1.52)
    ax1.set_title("A. 2-Core Coherency (Matched 4-Row GEMV, 0 Bit Diffs)")
    ax1.grid(axis="y", ls="--", alpha=0.6)
    ax1.legend(loc="upper left", fontsize=6.8)

    # --- Panel B: Haswell AVX2 In-Register Dequant vs Pre-Unpacked Hot Weights ---
    dq_rows = s4["dequant_vs_preunpack"]
    full_dq = [r for r in dq_rows if r["scope"] == "Full_600M_DRAM_Streaming"]
    l3_dq = [r for r in dq_rows if r["scope"] == "L3_Resident_Matrix_2048x1024" and int(r["batch_tokens"]) == 1]
    bs_dq = [1, 4, 8]
    fmts_full = [
        ("ASN1_InReg_Q4_MXFP6_365MiB", "ASN1 In-Reg Q4/MXFP6 (365M)", "#0c8a4b"),
        ("PreUnpack_AllQ8_613MiB", "Pre-Unpack All-Q8 (613M)", "#1f77b4"),
        ("PreUnpack_AllFP16_F16C_1154MiB", "Pre-Unpack All-FP16 F16C (1.15G)", "#d95f02"),
    ]
    xb = np.arange(len(bs_dq))
    wb = 0.25
    ymax_b = 0.0
    for fi, (fkey, flbl, fcol) in enumerate(fmts_full):
        vals = [next(float(r["tok_per_s"]) for r in full_dq if r["format"] == fkey and int(r["batch_tokens"]) == b) for b in bs_dq]
        ymax_b = max(ymax_b, max(vals))
        offs = (fi - 1) * wb
        ax2.bar(xb + offs, vals, width=wb, color=fcol, edgecolor="#222", lw=0.5, label=flbl)
        for bi, v in enumerate(vals):
            ax2.text(xb[bi] + offs, v + 1.0, f"{v:.1f}", ha="center", va="bottom", fontsize=6.6, fontweight="bold" if fi == 0 else "normal")
    # Annotate L3-resident matrix B=1 crossover concisely
    l3_q4 = next((r for r in l3_dq if r["format"] == "UPER_Q4_4.5bpw"), None)
    l3_f16 = next((r for r in l3_dq if r["format"] == "PreUnpack_FP16_F16C_16bpw"), None)
    l3_f32 = next((r for r in l3_dq if r["format"] == "PreUnpack_FP32_32bpw"), None)
    if l3_q4 and l3_f16 and l3_f32:
        box_txt = (
            f"L3-Hot 2048×1024 (B=1):\n"
            f"  Q4 in-reg: {l3_q4['tok_per_s']:.0f} op/s ({l3_q4['weight_mib']:.2f}M)\n"
            f"  FP16 F16C: {l3_f16['tok_per_s']:.0f} op/s ({l3_f16['weight_mib']:.2f}M)\n"
            f"  FP32 raw:  {l3_f32['tok_per_s']:.0f} op/s ({l3_f32['weight_mib']:.2f}M)"
        )
        ax2.text(
            0.47, 0.74, box_txt, transform=ax2.transAxes, fontsize=6.3, family="monospace",
            bbox=dict(boxstyle="round,pad=0.30", facecolor="#f7f9fc", edgecolor="#88a"),
        )
    ax2.set_xticks(xb)
    ax2.set_xticklabels([f"B = {b}" for b in bs_dq], fontsize=8.0)
    ax2.set_ylabel("Full 600M Decode Throughput (tok/s)")
    ax2.set_ylim(0, ymax_b * 1.56)
    ax2.set_title("B. Haswell AVX2: In-Reg Dequant vs Pre-Unpack Crossover")
    ax2.grid(axis="y", ls="--", alpha=0.6)
    ax2.legend(loc="upper left", fontsize=6.3)

    # --- Panel C: Tiered L3 Sink+Window + Cold Q8/Q4 MLA KV-Cache (4K..128K) ---
    kv_rows = s4["kv_tiered_scaling"]
    ctxs = [4096, 16384, 65536, 131072]
    kv_series = [
        ("KV_FP32_Baseline", "KV FP32 Baseline", "#d62728", "o--"),
        ("KV_FP16_Baseline", "KV FP16 Baseline", "#ff7f0e", "s--"),
        ("KV_L3SinkWin_ColdQ8", "L3 Sink+Win + Cold Q8", "#1f77b4", "^-"),
        ("KV_L3SinkWin_ColdQ4", "L3 Sink+Win + Cold Q4", "#0c8a4b", "D-"),
    ]
    xc = np.arange(len(ctxs))
    max_kv = 0.0
    for kkey, klbl, kcol, kfmt in kv_series:
        ys = [next(float(r["kv_total_mib"]) for r in kv_rows if r["kv_mode"] == kkey and int(r["ctx_len"]) == c) for c in ctxs]
        max_kv = max(max_kv, max(ys))
        ax3.plot(xc, ys, kfmt, color=kcol, lw=1.9, ms=5.5, label=klbl)
        r128 = next(r for r in kv_rows if r["kv_mode"] == kkey and int(r["ctx_len"]) == 131072)
        if kkey == "KV_FP32_Baseline":
            xy_off = (xc[-1] - 0.85, ys[-1] + 22.0)
        elif kkey == "KV_FP16_Baseline":
            xy_off = (xc[-1] - 0.85, ys[-1] + 26.0)
        elif kkey == "KV_L3SinkWin_ColdQ8":
            xy_off = (xc[-1] - 0.85, ys[-1] + 22.0)
        else:
            xy_off = (xc[-1] - 0.85, ys[-1] - 66.0)
        ax3.annotate(
            f"{ys[-1]:.0f}M ({r128['tok_per_s']:.2f} t/s)",
            xy=(xc[-1], ys[-1]), xytext=xy_off,
            fontsize=6.5, fontweight="bold" if "ColdQ4" in kkey else "normal", color=kcol,
        )
    ax3.axhline(45.0, color="#666", ls=":", lw=1.0, label="Shared L3 Capacity (45 MiB)")
    r_q4_128 = next(r for r in kv_rows if r["kv_mode"] == "KV_L3SinkWin_ColdQ4" and int(r["ctx_len"]) == 131072)
    r_q8_128 = next(r for r in kv_rows if r["kv_mode"] == "KV_L3SinkWin_ColdQ8" and int(r["ctx_len"]) == 131072)
    ax3.text(
        0.03, 0.52,
        f"L3 Pinned: S=4 + W=512 = {r_q4_128['kv_l3_hot_mib']:.1f} MiB\n"
        f"128K ColdQ8 KL={r_q8_128['kl_f64_vs_fp32']:.1e} (top1={r_q8_128['top1_match']})\n"
        f"128K ColdQ4 KL={r_q4_128['kl_f64_vs_fp32']:.1e} (top1={r_q4_128['top1_match']})",
        transform=ax3.transAxes, fontsize=6.4, family="monospace",
        bbox=dict(boxstyle="round,pad=0.3", facecolor="#f4fbf7", edgecolor="#2a7"),
    )
    ax3.set_xticks(xc)
    ax3.set_xticklabels(["4K", "16K", "64K", "128K"], fontsize=8.0)
    ax3.set_xlabel("Context Length (tokens)")
    ax3.set_ylabel("Total 6-Layer MLA KV-Cache RAM (MiB)")
    ax3.set_ylim(0, max_kv * 1.16)
    ax3.set_title("C. Tiered L3 Sink+Window + Cold Q8/Q4 KV (4K–128K)")
    ax3.grid(True, ls="--", alpha=0.6)
    ax3.legend(loc="upper left", fontsize=6.5)

    # --- Panel D: NVMe-to-RAM Bandwidth Wall Roofline (Measured Virtio vs Modelled Gen4 NVMe) ---
    nvme_rows = s4["nvme_bandwidth_wall_roofline"]
    pick_nvme = [
        ("Dense_600M_ColdVirtio_661MBs_B1", "Dense 600M\nVirtio 661MB/s B1"),
        ("Dense_3B_Q4_ColdGen4NVMe_7GBs_B1", "Dense 3B Q4\nGen4 7GB/s B1"),
        ("Dense_3B_Q4_ColdGen4NVMe_7GBs_B16", "Dense 3B Q4\nGen4 7GB/s B16"),
        ("MoE_600M_ColdVirtio_661MBs_B1", "MoE 600M\nVirtio Cold B1"),
        ("MoE_600M_HAM95_Virtio_661MBs_B1", "MoE 600M\nVirtio HAM95 B1"),
        ("MoE_3B_ColdGen4NVMe_7GBs_B1", "MoE 3B\nGen4 Cold B1"),
        ("MoE_3B_HAM95_Gen4NVMe_7GBs_B1", "MoE 3B\nGen4 HAM95 B1"),
    ]
    sel_n = [next(r for r in nvme_rows if r["scenario"] == k) for k, _ in pick_nvme]
    yd = np.arange(len(sel_n))
    vals_n = [float(r["theoretical_max_tok_s"]) for r in sel_n]
    cols_n = ["#c62828" if r["scenario"].startswith("Dense") else "#0c8a4b" for r in sel_n]
    hatches_n = ["" if r["evidence_scope"] == "measured_host_bw" else "//" for r in sel_n]
    bars_d = ax4.barh(yd, vals_n, color=cols_n, edgecolor="#222", lw=0.5, alpha=0.88)
    for bar, hch, v in zip(bars_d, hatches_n, vals_n):
        if hch:
            bar.set_hatch(hch)
        ax4.text(v * 1.10, bar.get_y() + bar.get_height() / 2.0, f"{v:.1f} tok/s", va="center", ha="left", fontsize=6.8, fontweight="bold")
    ax4.set_xscale("log")
    ax4.set_xlim(0.8, max(vals_n) * 4.2)
    ax4.set_yticks(yd)
    ax4.set_yticklabels([lbl for _, lbl in pick_nvme], fontsize=6.9)
    ax4.invert_yaxis()
    ax4.set_xlabel("5-Level Roofline Ceiling (tok/s, log; solid=Host BW, hatch=Gen4 7GB/s)")
    ax4.set_title("D. NVMe-to-RAM Wall: Dense Stall vs MoE + HAM95")
    ax4.grid(axis="x", ls="--", alpha=0.6)

    # --- Panel E: Live Out-of-Core 1.5B & 3.0B MoE Serving Inside 7.8 GiB RAM ---
    ooc_rows = s4["ooc_moe_scale"]
    oe_labels = [
        f"{r['virtual_params_b']:.2f}B\n{'NoCache' if r['cache_slots'] == 0 else 'HAM-64'}\n({r['disk_pool_mib']/1024:.2f}G→{r['projected_serving_mib']:.0f}M)"
        for r in ooc_rows
    ]
    xe = np.arange(len(ooc_rows))
    we = 0.34
    moe_tps = [float(r["moe_stage_tok_per_s"]) for r in ooc_rows]
    full_tps = [float(r["est_full_model_tok_per_s"]) for r in ooc_rows]
    ax5.bar(xe - we / 2, moe_tps, width=we, color="#1f77b4", edgecolor="#222", lw=0.5, label="Measured MoE Stage tok/s")
    ax5.bar(xe + we / 2, full_tps, width=we, color="#0c8a4b", edgecolor="#222", lw=0.5, label="Est. Full Model (+12ms pinned BB)")
    for i, r in enumerate(ooc_rows):
        ax5.text(xe[i] - we / 2, moe_tps[i] + 1.8, f"{moe_tps[i]:.1f}", ha="center", va="bottom", fontsize=6.8, fontweight="bold", color="#124e78")
        ax5.text(
            xe[i] + we / 2, full_tps[i] + 1.8,
            f"{full_tps[i]:.1f}\n({100*r['hit_rate']:.0f}%h)",
            ha="center", va="bottom", fontsize=6.4, fontweight="bold", color="#0c6e3b",
        )
    ax5.set_xticks(xe)
    ax5.set_xticklabels(oe_labels, fontsize=6.9)
    ax5.set_ylabel("Out-of-Core Streaming Throughput (tok/s)")
    ax5.set_ylim(0, max(moe_tps + full_tps) * 1.28)
    ax5.set_title("E. Live Out-of-Core 1.67B & 3.18B MoE in 7.8 GiB VM (0 Diffs)")
    ax5.grid(axis="y", ls="--", alpha=0.6)
    ax5.legend(loc="upper left", fontsize=6.7)

    # --- Panel F: Small-Batch Training Disadvantage Audit & Live OOC AdaBF16 ---
    ga_rows = s4["train_batch_ga_sweep"]
    xf = np.arange(len(ga_rows))
    tps_f = [float(r["tok_per_s"]) for r in ga_rows]
    opt_f = [float(r["opt_frac_pct"]) for r in ga_rows]
    cols_f = ["#0c8a4b" if int(r["ga_steps"]) > 1 else "#1f77b4" for r in ga_rows]
    ax6.bar(xf, tps_f, width=0.58, color=cols_f, edgecolor="#222", lw=0.5)
    for i, r in enumerate(ga_rows):
        ax6.text(xf[i], tps_f[i] + 0.7, f"{tps_f[i]:.1f}", ha="center", va="bottom", fontsize=6.5, fontweight="bold")
    ax6_r = ax6.twinx()
    ax6_r.plot(xf, opt_f, "o-", color="#c62828", lw=1.7, ms=4.5, label="Opt-Sweep Share (%)")
    ax6_r.set_ylabel("Optimizer Sweep Share (%)", color="#c62828", fontsize=8.0)
    ax6_r.tick_params(axis="y", labelcolor="#c62828", labelsize=7.5)
    ax6_r.set_ylim(0, max(opt_f) * 1.65 + 4.0)
    # Add OOC AdaBF16 + Grad CV summary callout
    ooc_opt = s4["ooc_adabf16_offload"]
    gv = s4["grad_variance_comparison"]
    gv_s = next((r["grad_norm_cv_pct"] for r in gv if r["seq_len"] == 64 and r["ga_steps"] == 1), 0.0)
    gv_a = next((r["grad_norm_cv_pct"] for r in gv if r["seq_len"] == 64 and r["ga_steps"] == 4), 0.0)
    proj_saved = ooc_opt.get("projected_opt_ram_saved_mib", ooc_opt.get("ram_saved_mib", 0.0))
    ax6.text(
        0.02, 0.74,
        f"Blue=GA1, Green=GA4 | Red=Opt%\n"
        f"Grad CV%: T64·GA1 {gv_s:.1f}% → T64·GA4 {gv_a:.1f}%\n"
        f"OOC AdaBF16: -{proj_saved:.0f}M proj opt RAM (bd=0)\n"
        f"I/O amort @2048t: {ooc_opt['amortized_io_ms_per_tok_T256_GA8']:.2f} ms/tok",
        transform=ax6.transAxes, fontsize=6.0, family="monospace",
        bbox=dict(boxstyle="round,pad=0.28", facecolor="#fff8ee", edgecolor="#c67c00"),
    )
    ax6.set_xticks(xf)
    ax6.set_xticklabels([f"T{r['seq_len']}\nGA{r['ga_steps']}" for r in ga_rows], fontsize=6.9)
    ax6.set_ylabel("Live 600M Training Throughput (tok/s)")
    ax6.set_ylim(0, max(tps_f) * 1.54)
    ax6.set_title("F. Small-Batch Collapse, GA Amortization & OOC AdaBF16")
    ax6.grid(axis="y", ls="--", alpha=0.55)

    fig.suptitle(
        "Stage 4 HAM Systems & Haswell-EP Microarchitecture Deep-Dive (2× Xeon AVX2/FMA/F16C/PCLMULQDQ, L3=45 MiB, 7.77 GiB RAM)",
        fontsize=10.6, fontweight="bold", y=0.985,
    )
    fig.tight_layout(rect=[0, 0, 1, 0.958])
    out = FIGURES_DIR / "fig8_ham_systems_deep_dive.png"
    fig.savefig(out, dpi=300)
    plt.close(fig)
    return out


def build_manifest() -> Path:
    entries = []
    for sub in ("schemas", "src", "results", "figures"):
        d = STUDY_ROOT / sub
        if not d.exists():
            continue
        for p in sorted(d.rglob("*")):
            if not p.is_file():
                continue
            if p.name == "MANIFEST.json" or "__pycache__" in p.parts:
                continue
            data = p.read_bytes()
            entries.append({
                "path": str(p.relative_to(STUDY_ROOT)),
                "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            })
    manifest = {
        "study": "bcir-600m-opt-asn1-pytorch-study",
        "file_count": len(entries),
        "total_bytes": sum(e["bytes"] for e in entries),
        "files": entries,
    }
    out = RESULTS_DIR / "MANIFEST.json"
    out.write_text(json.dumps(manifest, indent=2) + "\n")
    return out


def main() -> None:
    s0 = load_json("stage0_gate0_verify.json")
    s1 = load_json("stage1_600m_atlas_solvers_throughput.json")
    s2 = load_json("stage2_600m_training_and_coherence.json")
    s3_path = RESULTS_DIR / "stage3_600m_wy_sparse_ham_tmsao.json"
    s4_path = RESULTS_DIR / "stage4_600m_ham_systems_deep_dive.json"

    figs = [
        fig1_tokens_per_sec_frontier(s1, s2),
        fig2_context_scaling_128k(s1),
        fig3_training_curves_and_ctx_sweep(s0, s2),
        fig4_asn1_codecs_coer_uper12_hwcrc(s0, s1),
        fig5_cpp23_solvers_roofline_and_pareto24l(s1, s2),
        fig6_coherence_mqar_and_p4(s2),
    ]
    if s3_path.exists():
        s3 = json.loads(s3_path.read_text())
        figs.append(fig7_wy_sparse_ham_tmsao(s3))
    if s4_path.exists():
        s4 = json.loads(s4_path.read_text())
        figs.append(fig8_ham_systems_deep_dive(s4))
    for f in figs:
        print(f"  Generated {f.name} ({f.stat().st_size:,} B)")
    mpath = build_manifest()
    mdata = json.loads(mpath.read_text())
    print(f"  Wrote {mpath.name}: {mdata['file_count']} files verified ({mdata['total_bytes']:,} B)")


if __name__ == "__main__":
    main()
