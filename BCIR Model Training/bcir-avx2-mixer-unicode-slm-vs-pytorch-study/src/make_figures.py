"""Generate 5 publication-grade comparison figures for BCIR AVX2 vs PyTorch 2.16 study."""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

WORK = Path(
    "/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/"
    "5124d9cd-2278-46fe-b98a-b6c13dc72259/scratch/avx2_mixer_vs_pytorch_work"
)
RES = WORK / "results"
FIG = WORK / "figures"
FIG.mkdir(parents=True, exist_ok=True)

plt.rcParams.update({
    "font.size": 9.5,
    "axes.titlesize": 10.5,
    "axes.titleweight": "bold",
    "axes.grid": True,
    "grid.alpha": 0.25,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "figure.dpi": 150,
})

C_BCIR = "#1565C0"
C_BCIR2 = "#00897B"
C_PT32 = "#D84315"
C_PT16 = "#F9A825"
C_GRAY = "#607D8B"


def fig1_microkernel_and_step_speed():
    s0 = json.loads((RES / "stage0_parity_and_roofline.json").read_text())["stage0b_roofline"]["kernels"]
    t1a = json.loads((RES / "track1a_step_speed.json").read_text())

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.2, 4.8))

    # Panel A: Microkernel speedup vs PyTorch 2.16
    labels = [
        "KERN_0 SGEMM\n(2048x4096)",
        "KERN_13 CE\n(4096x8192)",
        "KERN_14 MPK\n(B8xT512 FP64)",
        "KERN_15 Wedge\n(B8xT512 R22)",
        "KERN_16 FlashGQA\n(B8xT256 KV2)",
        "KERN_17 Q15TopK\n(N8192xD64)",
    ]
    vals = [
        s0["KERN_0_SGEMM"][1]["speedup_vs_pt"],
        s0["KERN_13_CE_LOSS"][1]["speedup_vs_pt"],
        s0["KERN_14_MPK_SCAN"][1]["speedup_vs_pt64"],
        s0["KERN_15_WEDGE"]["speedup_vs_pt"],
        s0["KERN_16_FLASH_GQA"][0]["speedup_vs_pt"],
        s0["KERN_17_Q15_TOPK"]["speedup_vs_pt"],
    ]
    colors = [C_BCIR if v >= 1.0 else C_GRAY for v in vals]
    y = np.arange(len(labels))
    bars = ax1.barh(y, vals, color=colors, height=0.6)
    ax1.axvline(1.0, color="#222", linestyle="--", linewidth=1.0, label="PyTorch 2.16 = 1.0x")
    ax1.set_yticks(y)
    ax1.set_yticklabels(labels)
    ax1.invert_yaxis()
    ax1.set_xlabel("Speedup vs. PyTorch 2.16 (2 threads, Haswell-EP AVX2)")
    ax1.set_title("A. Haswell-EP Microkernel Speedup (BCIR KERN_0..17 vs PyTorch)")
    ax1.set_xlim(0, max(vals) * 1.18)
    for b, v in zip(bars, vals):
        ax1.text(v + 0.18, b.get_y() + b.get_height() / 2, f"{v:.2f}x", va="center", fontweight="bold")
    ax1.legend(loc="lower right", frameon=True)

    # Panel B: End-to-End Training Step Speed (PR869 B8xT512 V8192 geometry)
    rows = t1a["PR869_B8_T512_V8192"]
    arms = [r["arm"].replace("_", "\n") for r in rows]
    x = np.arange(len(arms))
    w = 0.25
    v_b = [r["bcir_avx2_tok_s"] for r in rows]
    v_p32 = [r["pt_fp32_rec64_tok_s"] for r in rows]
    v_p16 = [r["pt_bf16_rec64_tok_s"] for r in rows]
    b1 = ax2.bar(x - w, v_b, w, color=C_BCIR, label="BCIR AVX2 (KERN_0..16)")
    b2 = ax2.bar(x, v_p32, w, color=C_PT32, label="PyTorch 2.16 FP32 (MKL)")
    b3 = ax2.bar(x + w, v_p16, w, color=C_PT16, label="PyTorch 2.16 BF16 (oneDNN)")
    ax2.set_xticks(x)
    ax2.set_xticklabels(arms)
    ax2.set_ylabel("Training Throughput (tokens / sec)")
    ax2.set_title("B. Full 6L Step Throughput (B=8, T=512, D=256, V=8192, 2T)")
    ax2.set_ylim(0, max(max(v_b), max(v_p32), max(v_p16)) * 1.40)
    for idx, r in enumerate(rows):
        ax2.text(
            x[idx] - w, v_b[idx] + 55,
            f"{v_b[idx]:.0f}\n({r['speedup_vs_pt_fp32_rec64']:.2f}x)",
            ha="center", va="bottom", fontsize=8.0, fontweight="bold", color=C_BCIR,
        )
    ax2.legend(loc="upper center", ncol=3, frameon=True, fontsize=7.8)

    fig.tight_layout()
    fig.savefig(FIG / "fig1_microkernel_roofline_and_step_speed.png")
    plt.close(fig)


def fig2_l1_language_bpb_and_pareto():
    t1b = json.loads((RES / "track1b_l1_training.json").read_text())["runs"]
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.4, 5.0))

    arms_order = ["B0_GQA", "WG11_WedgeGQA", "MWMG_Hybrid", "Triad_GW_UniSLM"]
    x = np.arange(len(arms_order))
    w = 0.34

    def mean_std(arm, eng):
        vals = [r["eval"]["test_pooled_bpb"] for r in t1b if r["arm"] == arm and r["engine"] == eng]
        return float(np.mean(vals)), float(np.std(vals))

    b_m = [mean_std(a, "BCIR_AVX2")[0] for a in arms_order]
    b_s = [mean_std(a, "BCIR_AVX2")[1] for a in arms_order]
    p_m = [mean_std(a, "PyTorch_2.16_FP32")[0] for a in arms_order]
    p_s = [mean_std(a, "PyTorch_2.16_FP32")[1] for a in arms_order]

    ax1.bar(x - w / 2, b_m, w, yerr=b_s, capsize=3, color=C_BCIR, label="BCIR AVX2 (KERN_0..16)")
    ax1.bar(x + w / 2, p_m, w, yerr=p_s, capsize=3, color=C_PT32, label="PyTorch 2.16 FP32")
    f16_m, _ = mean_std("Triad_GW_F16C_Opt", "BCIR_AVX2_F16C_OPT")
    ax1.axhline(f16_m, color=C_BCIR2, linestyle=":", linewidth=1.5, label=f"Triad F16C-Opt (-48% opt RAM): {f16_m:.4f}")
    ax1.set_xticks(x)
    ax1.set_xticklabels([a.replace("_", "\n") for a in arms_order])
    ax1.set_ylabel("Pooled Test BPB (lower is better)")
    ax1.set_title("A. Matched Multi-Seed L1 Real-Text Quality (246K tok, 2 seeds)")
    lo = min(min(b_m), min(p_m), f16_m) - 0.05
    hi = max(max(b_m), max(p_m)) + 0.16
    ax1.set_ylim(lo, hi)
    for i in range(len(arms_order)):
        ax1.text(x[i] - w / 2, b_m[i] + b_s[i] + 0.006, f"{b_m[i]:.4f}", ha="center", va="bottom", fontsize=7.8, color=C_BCIR, fontweight="bold")
        ax1.text(x[i] + w / 2, p_m[i] + p_s[i] + 0.006, f"{p_m[i]:.4f}", ha="center", va="bottom", fontsize=7.8, color=C_PT32)
    ax1.legend(loc="upper right", fontsize=8.0, frameon=True)

    # Panel B: Speed vs Quality Pareto (inverted y-axis: top-right is best!)
    offsets = {
        "WG11_WedgeGQA": (90, 0.000),
        "MWMG_Hybrid": (90, -0.024),
        "Triad_GW_UniSLM": (90, +0.012),
        "B0_GQA": (90, +0.030),
    }
    for arm in arms_order:
        rb = [r for r in t1b if r["arm"] == arm and r["engine"] == "BCIR_AVX2"]
        rp = [r for r in t1b if r["arm"] == arm and r["engine"] == "PyTorch_2.16_FP32"]
        bx, by = np.mean([r["train_tok_s"] for r in rb]), np.mean([r["eval"]["test_pooled_bpb"] for r in rb])
        px, py = np.mean([r["train_tok_s"] for r in rp]), np.mean([r["eval"]["test_pooled_bpb"] for r in rp])
        ax2.scatter([px], [py], color=C_PT32, s=85, marker="s", zorder=4)
        ax2.scatter([bx], [by], color=C_BCIR, s=95, marker="o", zorder=5)
        ax2.annotate("", xy=(bx, by), xytext=(px, py),
                     arrowprops=dict(arrowstyle="->", color="#455A64", lw=1.3, ls="--"))
        dx, dy = offsets[arm]
        ax2.text(bx + dx, by + dy, f"{arm} ({bx/px:.2f}x)", fontsize=8.1, va="center", fontweight="bold", color=C_BCIR)

    ax2.scatter([], [], color=C_BCIR, s=75, marker="o", label="BCIR AVX2 (KERN_0..16)")
    ax2.scatter([], [], color=C_PT32, s=75, marker="s", label="PyTorch 2.16 FP32")
    ax2.set_xlabel("Live Training Throughput (tokens / sec, higher is better)")
    ax2.set_ylabel("Pooled Test BPB (lower is better)")
    ax2.set_title("B. L1 Speed-Quality Frontier (Arrows: PyTorch -> BCIR AVX2)")
    ax2.set_ylim(3.15, 2.58)
    ax2.set_xlim(400, 3150)
    ax2.legend(loc="upper left", frameon=True, fontsize=8.5)

    fig.tight_layout()
    fig.savefig(FIG / "fig2_l1_language_bpb_and_pareto.png")
    plt.close(fig)


def fig3_r0_recall():
    t1c = json.loads((RES / "track1c_r0_recall.json").read_text())["runs"]
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.4, 4.9))

    arms = ["B0_GQA", "WG11_WedgeGQA", "MWMG_Hybrid", "Triad_GW_R0"]
    suites = ["kv1_T64", "kv2_T64", "ordered_T64", "passkey_T64", "ordered_T256"]
    slabels = ["kv1\n(T=64)", "kv2\n(T=64)", "ordered\n(T=64)", "passkey\n(T=64)", "ordered\n(4x T=256)"]
    x = np.arange(len(suites))
    w = 0.19
    pal = [C_GRAY, "#00897B", "#7B1FA2", C_BCIR]

    for idx, arm in enumerate(arms):
        rs = [r for r in t1c if r["arm"] == arm and r["engine"] == "BCIR_AVX2"]
        vals = [float(np.mean([r["eval"][s]["acc_pct"] for r in rs])) for s in suites]
        ax1.bar(x + (idx - 1.5) * w, vals, w, color=pal[idx], label=f"BCIR {arm}")
    ax1.set_xticks(x)
    ax1.set_xticklabels(slabels)
    ax1.set_ylabel("Exact Match Accuracy (%)")
    ax1.set_ylim(0, 126)
    ax1.set_title("A. R0 Associative Recall & 4x Extrap (T=64, 922K tok, tied, 2 seeds)")
    ax1.legend(loc="upper center", fontsize=8.0, frameon=True, ncol=2)

    xa = np.arange(len(arms))
    wb = 0.34
    btok = [float(np.mean([r["train_tok_s"] for r in t1c if r["arm"] == a and r["engine"] == "BCIR_AVX2"])) for a in arms]
    ptok = [float(np.mean([r["train_tok_s"] for r in t1c if r["arm"] == a and r["engine"] == "PyTorch_2.16_FP32"])) for a in arms]
    ax2.bar(xa - wb / 2, btok, wb, color=C_BCIR, label="BCIR AVX2 (KERN_0..16)")
    ax2.bar(xa + wb / 2, ptok, wb, color=C_PT32, label="PyTorch 2.16 FP32")
    ax2.set_xticks(xa)
    ax2.set_xticklabels([a.replace("_", "\n") for a in arms])
    ax2.set_ylabel("R0 Training Throughput (tokens / sec)")
    ax2.set_title("B. R0 Live Training Speed (4L, D=128, V=512, 2T)")
    ax2.set_ylim(0, max(max(btok), max(ptok)) * 1.32)
    for i in range(len(arms)):
        ax2.text(xa[i] - wb / 2, btok[i] + 350, f"{btok[i]/1000:.1f}K\n({btok[i]/ptok[i]:.2f}x)",
                 ha="center", va="bottom", fontsize=8.2, fontweight="bold", color=C_BCIR)
        ax2.text(xa[i] + wb / 2, ptok[i] + 350, f"{ptok[i]/1000:.1f}K",
                 ha="center", va="bottom", fontsize=8.0, color=C_PT32)
    ax2.legend(loc="upper right", frameon=True)

    fig.tight_layout()
    fig.savefig(FIG / "fig3_r0_recall_and_length_extrapolation.png")
    plt.close(fig)


def fig4_cached_decode_4k():
    t2 = json.loads((RES / "track2_cached_decode_4k.json").read_text())["rows"]
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.4, 5.0))

    arms = [r["arm"] for r in t2]
    x = np.arange(len(arms))
    w = 0.2
    v_b16 = [r["bcir_f16c"]["T4096"]["tok_s"] for r in t2]
    v_b32 = [r["bcir_fp32"]["T4096"]["tok_s"] for r in t2]
    v_p32 = [r["pytorch_fp32"]["T4096"]["tok_s"] for r in t2]
    v_p16 = [r["pytorch_bf16"]["T4096"]["tok_s"] for r in t2]

    ax1.bar(x - 1.5 * w, v_b16, w, color=C_BCIR, label="BCIR F16C (KERN_7 + KERN_8)")
    ax1.bar(x - 0.5 * w, v_b32, w, color=C_BCIR2, label="BCIR FP32 (KERN_6)")
    ax1.bar(x + 0.5 * w, v_p32, w, color=C_PT32, label="PyTorch 2.16 FP32")
    ax1.bar(x + 1.5 * w, v_p16, w, color=C_PT16, label="PyTorch 2.16 BF16")
    ax1.set_xticks(x)
    ax1.set_xticklabels([a.replace("_", "\n") for a in arms])
    ax1.set_ylabel("Cached B=1 Decode @ T=4096 (tok/s)")
    ax1.set_title("A. Cached B=1 Autoregressive Decode @ T=4096 (Trained L1 Weights)")
    ax1.set_ylim(0, max(v_b16) * 1.24)
    for i, r in enumerate(t2):
        ax1.text(x[i] - 1.5 * w, v_b16[i] + 10,
                 f"{v_b16[i]:.0f}\n({r['speedup_bcir_f16c_vs_pt_fp32_T4096']:.2f}x)",
                 ha="center", va="bottom", fontsize=7.8, fontweight="bold", color=C_BCIR)
    ax1.legend(loc="upper left", fontsize=8.0, frameon=True)

    lbl_pos = {
        "MWMG_Hybrid": (0.7, 15, "left"),
        "WG11_WedgeGQA": (0.7, 30, "left"),
        "Triad_GW_UniSLM": (0.6, -42, "left"),
        "B0_GQA": (0.7, 25, "left"),
    }
    for r in t2:
        ax2.scatter([r["state_4k_f16_mib"]], [r["bcir_f16c"]["T4096"]["tok_s"]], color=C_BCIR, s=110, zorder=5)
        ax2.scatter([r["state_4k_fp32_mib"]], [r["pytorch_fp32"]["T4096"]["tok_s"]], color=C_PT32, s=90, marker="s", zorder=4)
        ax2.annotate("", xy=(r["state_4k_f16_mib"], r["bcir_f16c"]["T4096"]["tok_s"]),
                     xytext=(r["state_4k_fp32_mib"], r["pytorch_fp32"]["T4096"]["tok_s"]),
                     arrowprops=dict(arrowstyle="->", color="#607D8B", lw=1.2, ls="--"))
        dx, dy, ha = lbl_pos[r["arm"]]
        ax2.text(r["state_4k_f16_mib"] + dx, r["bcir_f16c"]["T4096"]["tok_s"] + dy,
                 f"{r['arm']}\n({r['state_4k_f16_mib']:.2f} MiB)", fontsize=8.0, va="center", ha=ha, fontweight="bold", color=C_BCIR)
    ax2.scatter([], [], color=C_BCIR, s=80, label="BCIR F16C (KERN_7 + KERN_8)")
    ax2.scatter([], [], color=C_PT32, s=80, marker="s", label="PyTorch 2.16 FP32")
    ax2.set_xlabel("4K Context KV + Recurrent State Footprint (MiB, lower is better)")
    ax2.set_ylabel("Cached B=1 Decode @ T=4096 (tok/s, higher is better)")
    ax2.set_title("B. 4K Decode Memory vs Speed Frontier (PyTorch FP32 -> BCIR F16C)")
    ax2.set_xlim(0, max(r["state_4k_fp32_mib"] for r in t2) * 1.15)
    ax2.set_ylim(0, max(v_b16) * 1.18)
    ax2.legend(loc="upper right", frameon=True, fontsize=8.5)

    fig.tight_layout()
    fig.savefig(FIG / "fig4_cached_decode_4k_and_kv_footprint.png")
    plt.close(fig)


def fig5_unicode_slm_and_q15_rag():
    t3 = json.loads((RES / "track3_unicode_slm_relational_rag.json").read_text())
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.4, 5.2))

    runs = t3["track3b_staged_transfer"]["runs"]
    banks = ["clean_ascii", "diacritic_unseen", "homoglyph_unseen", "fresh_skel_48", "fresh_uca_48"]
    blabels = ["Clean\nASCII", "Unseen\nDiacritics", "Greek/Cyr\nHomoglyphs", "Fresh 48\nSkeleton", "Fresh 48\nUCA-L1"]
    modes = [
        ("UC8b_Staged_True", "BCIR_AVX2", C_BCIR, "BCIR UC-8b Staged (True)"),
        ("UC8b_Staged_True", "PyTorch_2.16_FP32", C_BCIR2, "PyTorch UC-8b Staged (True)"),
        ("UC8b_Staged_Shuffled", "BCIR_AVX2", C_PT16, "Shuffled Control (Negative)"),
        ("No_Unicode_Off", "BCIR_AVX2", C_PT32, "No Unicode (Off)"),
    ]
    x = np.arange(len(banks))
    w = 0.19
    for idx, (mname, eng, col, lbl) in enumerate(modes):
        rs = [r for r in runs if r["mode"] == mname and r["engine"] == eng]
        vals = [float(np.mean([r["eval"][b]["acc_pct"] for r in rs])) for b in banks]
        ax1.bar(x + (idx - 1.5) * w, vals, w, color=col, label=lbl)
    ax1.axhline(50.0, color="#333", linestyle=":", linewidth=1.0, label="2-class chance (50%)")
    ax1.set_xticks(x)
    ax1.set_xticklabels(blabels)
    ax1.set_ylabel("Zero-Shot Transfer Accuracy (%)")
    ax1.set_ylim(0, 128)
    ax1.set_title("A. SLM-7 Staged UC-8b Cross-Script Transfer (ASCII Train Only)")
    ax1.legend(loc="upper center", ncol=2, fontsize=7.6, frameon=True)

    r3a = t3["track3a_native_unicode"]
    r3c = t3["track3c_q15_relational_rag"]
    klabels = [
        "UC-8b NFC\nvs Py UAX#15",
        "UAX#29 Grapheme\nvs Python",
        "UAX#29 Word\nvs Python",
        "KERN_17 Q15\nN=4096 vs PT",
        "KERN_17 Q15\nN=16384 vs PT",
    ]
    kvals = [
        r3a["nfc_speedup_vs_py_uax15"],
        r3a["uax29_grapheme_speedup"],
        r3a["uax29_word_speedup"],
        r3c["sharded_latency"][0]["speedup_vs_pytorch"],
        r3c["sharded_latency"][1]["speedup_vs_pytorch"],
    ]
    yk = np.arange(len(klabels))
    bars = ax2.barh(yk, kvals, color=[C_BCIR2, C_BCIR2, C_BCIR2, C_BCIR, C_BCIR], height=0.56)
    ax2.set_xscale("log")
    ax2.axvline(1.0, color="#222", linestyle="--", linewidth=1.0)
    ax2.set_yticks(yk)
    ax2.set_yticklabels(klabels)
    ax2.set_ylim(6.35, -0.65)
    ax2.set_xlabel("Speedup Factor (log scale, higher is better)")
    ax2.set_title("B. Native UC-8b C11 & KERN_17 Q15 Lookup Speedups")
    ax2.set_xlim(0.8, max(kvals) * 2.8)
    for b, v in zip(bars, kvals):
        ax2.text(v * 1.12, b.get_y() + b.get_height() / 2, f"{v:.1f}x", va="center", fontweight="bold")
    rf = r3c["reversed_field_64"]
    hg = r3c["homoglyph_confusable_gate"]
    box_txt = (
        f"SLM-3/4/5 Safety & Relational Gates:\n"
        f"• Directional Top-1 (same tie): {rf['bcir_kern17_role_top1']}/64 vs Bag {rf['pytorch_bag_top1']}/64 | Strict Margin: {rf['bcir_kern17_strict_margin']}/64 vs {rf['pytorch_bag_strict_margin']}/64\n"
        f"• Fixed-Wt Fact Switches: {r3c['fixed_weight_switches']['latin_ok']}/16 Latin, {r3c['fixed_weight_switches']['greek_ok']}/16 Greek | Auth Leaks: {r3c['authority_premask_gate']['leaks']}/160\n"
        f"• Homoglyph Join Gate: {hg['false_joins']}/{hg['spoof_probes']} spoof joins (blocked {hg['spoofs_blocked']}/{hg['spoof_probes']}, naive skel {hg['naive_skeleton_baseline_false_joins']}/{hg['spoof_probes']}, auth {hg['authentic_true_joins']}/{hg['authentic_probes']})"
    )
    ax2.text(0.03, 0.03, box_txt, transform=ax2.transAxes, fontsize=7.6,
             verticalalignment="bottom", bbox=dict(boxstyle="round,pad=0.4", fc="#F5F7FA", ec="#90A4AE"))

    fig.tight_layout()
    fig.savefig(FIG / "fig5_unicode_slm_transfer_and_q15_rag.png")
    plt.close(fig)


if __name__ == "__main__":
    fig1_microkernel_and_step_speed()
    fig2_l1_language_bpb_and_pareto()
    fig3_r0_recall()
    fig4_cached_decode_4k()
    fig5_unicode_slm_and_q15_rag()
    print(f"Generated 5 publication figures in {FIG}")
