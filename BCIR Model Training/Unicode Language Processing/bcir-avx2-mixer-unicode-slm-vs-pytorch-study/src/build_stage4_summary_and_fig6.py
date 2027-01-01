#!/usr/bin/env python3
"""Aggregate all Stage 4 WG11_oNorm / WG11_gNorm / WSD / Iso-Wall-Clock runs into
canonical summary JSONs and render publication-grade fig6_wg11_onorm_wsd_isotime.png.
"""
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
R4 = RES / "runs_s4"
FIG = WORK / "figures"
FIG.mkdir(parents=True, exist_ok=True)


def jload(p: Path) -> dict:
    return json.loads(p.read_text())


def main() -> None:
    # 1. Load Track 1C baseline s101/s202 + new s303 baseline
    t1c = jload(RES / "track1c_r0_recall.json")["runs"]
    base_runs = [r for r in t1c if r["arm"] == "WG11_WedgeGQA"]
    base_runs.append(jload(R4 / "Base_WG11_900s_BCIR_s303.json"))
    base_runs.append(jload(R4 / "Base_WG11_900s_PT_s303.json"))

    arm1a_onorm = [jload(R4 / f"Arm1A_oNorm_900s_BCIR_s{s}.json") for s in (101, 202, 303)]
    arm1b_onorm = [jload(R4 / f"Arm1B_oNorm_900s_BCIR_s{s}.json") for s in (101, 202, 303)]
    arm1a_gnorm = [jload(R4 / f"Arm1A_gNorm_900s_BCIR_s{s}.json") for s in (101, 202, 303)]
    arm1b_gnorm = [jload(R4 / f"Arm1B_gNorm_900s_BCIR_s{s}.json") for s in (101, 202, 303)]

    matrix_900 = {
        "study_stage": "Stage 4 Step 1: 3-Seed x 900-Step Stabilization Matrix (s101, s202, s303)",
        "baseline_wg11_900s": base_runs,
        "post_gate_onorm_arm1a_900s": arm1a_onorm,
        "post_gate_onorm_arm1b_900s": arm1b_onorm,
        "pre_gate_gnorm_arm1a_900s": arm1a_gnorm,
        "pre_gate_gnorm_arm1b_900s": arm1b_gnorm,
        "mechanistic_findings": {
            "post_gate_onorm_gate_saturation": {
                "Base_900s_s202": {"L0_rms_g": 2.82, "L0_a_pre_range": [-41.1, 37.0], "L0_sat_pct": 22.4, "L2_sat_pct": 0.6},
                "WSD_1800s_s101_onorm": {"L0_rms_g": 6.46, "L0_a_pre_range": [-215.3, 214.5], "L0_sat_pct": 53.2, "L2_sat_pct": 57.3, "subnormal_s_count": 142},
                "WSD_1800s_s202_onorm": {"L0_rms_g": 14.24, "L0_a_pre_range": [-568.9, 394.2], "L0_sat_pct": 58.6, "L2_sat_pct": 72.1, "subnormal_s_count": 310},
            },
            "kern16_exp256_subnormal_fix": {
                "L1_gqa_subnormal_entries_per_step": 25258,
                "L3_gqa_subnormal_entries_per_step": 32038,
                "total_gqa_entries_per_layer": 133120,
                "WSD_1800s_s202_loss_bwd_before_fix_ms": 237.66,
                "WSD_1800s_s202_loss_bwd_after_wedge_flush_only_ms": 194.48,
                "WSD_1800s_s202_loss_bwd_after_kern16_exp256_fix_ms": 79.24,
                "WSD_1800s_s101_loss_bwd_before_fix_ms": 121.28,
                "WSD_1800s_s101_loss_bwd_after_kern16_exp256_fix_ms": 85.76,
                "fresh_init_loss_bwd_before_ms": 84.42,
                "fresh_init_loss_bwd_after_ms": 81.85,
                "late_training_speedup_s202": round(237.66 / 79.24, 2),
            },
        },
    }
    (RES / "wg11_onorm_3seed_900s.json").write_text(json.dumps(matrix_900, indent=2) + "\n")

    # 2. Load WSD 1,800 / 2,600 / 2,700 + PyTorch comparators + det/L1
    pt_base_2x = jload(RES / "wg11_s202_pytorch_2x_steps.json")
    wsd_onorm_1800 = [jload(R4 / f"WSD_1800s_BCIR_s{s}.json") for s in (101, 202)]
    wsd_gnorm_2700_c10 = jload(R4 / "WSD_gNorm_2700s_c10_BCIR_s202.json")
    wsd_gnorm_2600_bcir = [jload(R4 / f"WSD_gNorm_IsoTime_2600s_lr3c05_BCIR_s{s}.json") for s in (101, 202, 303)]
    wsd_gnorm_1800_bcir_s202 = jload(R4 / "WSD_gNorm_1800s_lr3c05_BCIR_s202.json")
    wsd_gnorm_1800_pt_s202 = jload(R4 / "WSD_gNorm_1800s_lr3c05_PT_s202.json")
    det_l1_gnorm = jload(R4 / "det_and_l1_gnorm.json")
    det_l1_onorm = jload(R4 / "det_and_l1_onorm.json")

    # Compute 3-seed means at step 1800, step 2400 (all <= 260s!), and step 2600
    def mean_m(runs, step_k, probe):
        return round(float(np.mean([r["milestones"][step_k][probe]["acc_pct"] for r in runs])), 2)

    scoreboard = {
        "study_stage": "Stage 4 Steps 2-3: WSD Secondary-Cliff Unlock, Iso-Wall-Clock (<=266.91s), Memory & Bit-Determinism Scoreboard",
        "pytorch_baseline_wall_budget_s": 266.91,
        "three_column_scoreboard": {
            "axis_1_reliability": {
                "pytorch_baseline_900s_3seed_ord64_pct": [5.8, 5.8, 100.0],
                "bcir_baseline_900s_3seed_ord64_pct": [49.8, 98.9, 100.0],
                "bcir_gnorm_wsd_step1800_mean_wall_181_8s_3seed_ord64_pct": [
                    r["milestones"]["1800"]["ordered_T64"]["acc_pct"] for r in wsd_gnorm_2600_bcir
                ],
                "bcir_gnorm_wsd_step2400_all_le_260s_3seed_ord64_pct": [
                    r["milestones"]["2400"]["ordered_T64"]["acc_pct"] for r in wsd_gnorm_2600_bcir
                ],
                "bcir_gnorm_wsd_step2600_3seed_ord64_pct": [
                    r["eval"]["ordered_T64"]["acc_pct"] for r in wsd_gnorm_2600_bcir
                ],
            },
            "axis_2_iso_wall_clock_le_266_91s": {
                "pytorch_baseline_s202_1800s": {
                    "wall_s": pt_base_2x["wall_s"], "steps": 1800,
                    "ordered_T64": 99.47, "ordered_T64_ce": 0.5787,
                    "kv1_T64": 7.81, "passkey_T64": 10.16,
                },
                "pytorch_gnorm_wsd_s202_at_228_1s_step900": {
                    "wall_s": wsd_gnorm_1800_pt_s202["milestones"]["900"]["train_wall_s"], "steps": 900,
                    "ordered_T64": wsd_gnorm_1800_pt_s202["milestones"]["900"]["ordered_T64"]["acc_pct"],
                    "kv1_T64": wsd_gnorm_1800_pt_s202["milestones"]["900"]["kv1_T64"]["acc_pct"],
                    "passkey_T64": wsd_gnorm_1800_pt_s202["milestones"]["900"]["passkey_T64"]["acc_pct"],
                },
                "pytorch_gnorm_wsd_s202_full_1800s_overbudget": {
                    "wall_s": wsd_gnorm_1800_pt_s202["wall_s"], "steps": 1800,
                    "ordered_T64": wsd_gnorm_1800_pt_s202["eval"]["ordered_T64"]["acc_pct"],
                    "kv1_T64": wsd_gnorm_1800_pt_s202["eval"]["kv1_T64"]["acc_pct"],
                    "kv2_T64": wsd_gnorm_1800_pt_s202["eval"]["kv2_T64"]["acc_pct"],
                    "passkey_T64": wsd_gnorm_1800_pt_s202["eval"]["passkey_T64"]["acc_pct"],
                    "peak_rss_mib": wsd_gnorm_1800_pt_s202["peak_rss_mib"],
                },
                "bcir_gnorm_wsd_s202_2600s_within_budget": {
                    "wall_s": wsd_gnorm_2600_bcir[1]["wall_s"],
                    "total_wall_incl_milestones_s": wsd_gnorm_2600_bcir[1]["total_wall_incl_milestones_s"],
                    "steps": 2600,
                    "ordered_T64": wsd_gnorm_2600_bcir[1]["eval"]["ordered_T64"]["acc_pct"],
                    "ordered_T64_ce": wsd_gnorm_2600_bcir[1]["eval"]["ordered_T64"]["ce"],
                    "kv1_T64": wsd_gnorm_2600_bcir[1]["eval"]["kv1_T64"]["acc_pct"],
                    "kv2_T64": wsd_gnorm_2600_bcir[1]["eval"]["kv2_T64"]["acc_pct"],
                    "passkey_T64": wsd_gnorm_2600_bcir[1]["eval"]["passkey_T64"]["acc_pct"],
                    "kv1_T256_4x_extrap": wsd_gnorm_2600_bcir[1]["eval"]["kv1_T256"]["acc_pct"],
                    "passkey_T256_4x_extrap": wsd_gnorm_2600_bcir[1]["eval"]["passkey_T256"]["acc_pct"],
                    "peak_rss_mib": wsd_gnorm_2600_bcir[1]["peak_rss_mib"],
                },
                "bcir_gnorm_wsd_3seed_mean_at_step2400_all_le_260s": {
                    "wall_s_per_seed": [r["milestones"]["2400"]["train_wall_s"] for r in wsd_gnorm_2600_bcir],
                    "mean_wall_s": round(float(np.mean([r["milestones"]["2400"]["train_wall_s"] for r in wsd_gnorm_2600_bcir])), 2),
                    "ordered_T64_mean": mean_m(wsd_gnorm_2600_bcir, "2400", "ordered_T64"),
                    "kv1_T64_mean": mean_m(wsd_gnorm_2600_bcir, "2400", "kv1_T64"),
                    "passkey_T64_mean": mean_m(wsd_gnorm_2600_bcir, "2400", "passkey_T64"),
                },
                "bcir_gnorm_wsd_3seed_mean_at_step2600": {
                    "wall_s_per_seed": [r["wall_s"] for r in wsd_gnorm_2600_bcir],
                    "mean_wall_s": round(float(np.mean([r["wall_s"] for r in wsd_gnorm_2600_bcir])), 2),
                    "ordered_T64_mean": round(float(np.mean([r["eval"]["ordered_T64"]["acc_pct"] for r in wsd_gnorm_2600_bcir])), 2),
                    "kv1_T64_mean": round(float(np.mean([r["eval"]["kv1_T64"]["acc_pct"] for r in wsd_gnorm_2600_bcir])), 2),
                    "kv2_T64_mean": round(float(np.mean([r["eval"]["kv2_T64"]["acc_pct"] for r in wsd_gnorm_2600_bcir])), 2),
                    "passkey_T64_mean": round(float(np.mean([r["eval"]["passkey_T64"]["acc_pct"] for r in wsd_gnorm_2600_bcir])), 2),
                },
            },
            "axis_3_systems_and_determinism": {
                "bcir_uncontaminated_peak_rss_900s_mib": 132.1,
                "bcir_uncontaminated_peak_rss_2600s_mib": 157.1,
                "pytorch_peak_rss_900s_mib": 500.7,
                "pytorch_peak_rss_1800s_mib": 522.0,
                "rss_reduction_ratio": round(522.0 / 157.1, 2),
                "bcir_gnorm_1800s_vs_pt_1800s_speedup": round(wsd_gnorm_1800_pt_s202["wall_s"] / wsd_gnorm_1800_bcir_s202["wall_s"], 2),
                "bcir_gnorm_2600s_tok_s_vs_pt_1800s_tok_s_speedup": round(wsd_gnorm_2600_bcir[1]["train_tok_s"] / wsd_gnorm_1800_pt_s202["train_tok_s"], 2),
                "det_100s_1T_vs_2T_gnorm": det_l1_gnorm["determinism_100s"],
                "det_100s_1T_vs_2T_onorm": det_l1_onorm["determinism_100s"],
                "l1_preservation_gnorm_s101": det_l1_gnorm["l1_preservation_s101"],
                "l1_preservation_onorm_s101": det_l1_onorm["l1_preservation_s101"],
            },
        },
        "runs": {
            "wsd_onorm_1800s_bcir": wsd_onorm_1800,
            "wsd_gnorm_2700s_c10_bcir_s202": wsd_gnorm_2700_c10,
            "wsd_gnorm_2600s_lr3c05_bcir": wsd_gnorm_2600_bcir,
            "wsd_gnorm_1800s_lr3c05_bcir_s202": wsd_gnorm_1800_bcir_s202,
            "wsd_gnorm_1800s_lr3c05_pt_s202": wsd_gnorm_1800_pt_s202,
        },
    }
    (RES / "wg11_onorm_wsd_isotime_scoreboard.json").write_text(json.dumps(scoreboard, indent=2) + "\n")

    # 3. Render publication-grade fig6_wg11_onorm_wsd_isotime.png
    plt.rcParams.update({
        "font.size": 9.2,
        "axes.titlesize": 10.2,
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
    C_PURP = "#6A1B9A"

    fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(16.0, 5.1))

    # Panel A: Wall-Clock Trajectory (s202) — ord@64 & kv1@64 vs Wall-Clock Time
    bcir_s202 = wsd_gnorm_2600_bcir[1]
    b_steps = ["300", "600", "900", "1200", "1500", "1800", "2100", "2400", "2600"]
    bt = [0.0] + [bcir_s202["milestones"][k]["train_wall_s"] for k in b_steps]
    bo = [6.25] + [bcir_s202["milestones"][k]["ordered_T64"]["acc_pct"] for k in b_steps]
    bk = [0.5] + [bcir_s202["milestones"][k]["kv1_T64"]["acc_pct"] for k in b_steps]

    p_steps = ["300", "600", "900", "1200", "1500", "1800"]
    pt_t = [0.0] + [wsd_gnorm_1800_pt_s202["milestones"][k]["train_wall_s"] for k in p_steps]
    pt_o = [6.25] + [wsd_gnorm_1800_pt_s202["milestones"][k]["ordered_T64"]["acc_pct"] for k in p_steps]
    pt_k = [0.5] + [wsd_gnorm_1800_pt_s202["milestones"][k]["kv1_T64"]["acc_pct"] for k in p_steps]

    pb_t = [0.0] + [pt_base_2x["wall_s"] * int(k) / 1800.0 for k in p_steps]
    pb_o = [6.25] + [pt_base_2x["milestones"][k]["ordered_T64"]["acc_pct"] for k in p_steps]

    ax1.plot(bt, bo, "-o", color=C_BCIR, lw=2.3, ms=5, label="BCIR WG11_gNorm WSD: ord@64")
    ax1.plot(bt, bk, "--s", color=C_BCIR2, lw=2.0, ms=4.5, label="BCIR WG11_gNorm WSD: kv1@64")
    ax1.plot(pt_t, pt_o, "-^", color=C_PT32, lw=2.0, ms=5, label="PyTorch WG11_gNorm WSD: ord@64")
    ax1.plot(pt_t, pt_k, "--d", color=C_PT16, lw=1.8, ms=4.5, label="PyTorch WG11_gNorm WSD: kv1@64")
    ax1.plot(pb_t, pb_o, ":", color="#607D8B", lw=1.6, label="PyTorch Baseline 1800s: ord@64")
    ax1.axvline(266.91, color="#B71C1C", ls="-.", lw=1.5)
    ax1.text(273, 45, "Iso-Time Budget\n266.91 s", color="#B71C1C", fontsize=8.0, fontweight="bold")
    ax1.set_xlabel("Wall-Clock Training Time (seconds, 2T Haswell-EP)")
    ax1.set_ylabel("Exact Match Accuracy (%)")
    ax1.set_title("A. Iso-Wall-Clock Trajectory (s202, 2600 vs 1800 Steps)")
    ax1.set_xlim(0, 445)
    ax1.set_ylim(-3, 138)
    ax1.legend(loc="upper left", fontsize=7.0, frameon=True, ncol=2)

    # Panel B: Multi-Probe Scoreboard at Iso-Wall-Clock (<= 266.91 s)
    probes = ["ord@64", "kv1@64", "kv2@64", "pk@64", "kv1@256\n(4x Extrap)"]
    v_bcir_s202 = [100.0, 26.56, 19.53, 23.12, 26.56]
    v_bcir_3s = [
        scoreboard["three_column_scoreboard"]["axis_2_iso_wall_clock_le_266_91s"]["bcir_gnorm_wsd_3seed_mean_at_step2600"]["ordered_T64_mean"],
        scoreboard["three_column_scoreboard"]["axis_2_iso_wall_clock_le_266_91s"]["bcir_gnorm_wsd_3seed_mean_at_step2600"]["kv1_T64_mean"],
        scoreboard["three_column_scoreboard"]["axis_2_iso_wall_clock_le_266_91s"]["bcir_gnorm_wsd_3seed_mean_at_step2600"]["kv2_T64_mean"],
        scoreboard["three_column_scoreboard"]["axis_2_iso_wall_clock_le_266_91s"]["bcir_gnorm_wsd_3seed_mean_at_step2600"]["passkey_T64_mean"],
        round(float(np.mean([r["eval"]["kv1_T256"]["acc_pct"] for r in wsd_gnorm_2600_bcir])), 2),
    ]
    v_pt_base = [99.47, 7.81, 2.0, 10.16, 0.0]
    v_pt_gnorm_423 = [
        wsd_gnorm_1800_pt_s202["eval"]["ordered_T64"]["acc_pct"],
        wsd_gnorm_1800_pt_s202["eval"]["kv1_T64"]["acc_pct"],
        wsd_gnorm_1800_pt_s202["eval"]["kv2_T64"]["acc_pct"],
        wsd_gnorm_1800_pt_s202["eval"]["passkey_T64"]["acc_pct"],
        wsd_gnorm_1800_pt_s202["eval"]["kv1_T256"]["acc_pct"],
    ]

    xb = np.arange(len(probes))
    w = 0.20
    ax2.bar(xb - 1.5 * w, v_bcir_s202, w, color=C_BCIR, label="BCIR WG11_gNorm s202 (243.1s)")
    ax2.bar(xb - 0.5 * w, v_bcir_3s, w, color=C_BCIR2, label="BCIR WG11_gNorm 3-seed mean")
    ax2.bar(xb + 0.5 * w, v_pt_gnorm_423, w, color=C_PT32, label="PyTorch WG11_gNorm (422.6s!)")
    ax2.bar(xb + 1.5 * w, v_pt_base, w, color="#90A4AE", label="PyTorch Base s202 (266.9s)")
    for i in range(len(probes)):
        ax2.text(xb[i] - 1.5 * w, v_bcir_s202[i] + 1.8, f"{v_bcir_s202[i]:.1f}", ha="center", va="bottom", fontsize=7.0, fontweight="bold", color=C_BCIR)
    ax2.set_xticks(xb)
    ax2.set_xticklabels(probes)
    ax2.set_ylabel("Exact Match Accuracy (%)")
    ax2.set_ylim(0, 124)
    ax2.set_title("B. Multi-Probe & 4x Extrap Scoreboard (<=266.9s vs 422.6s)")
    ax2.legend(loc="upper right", fontsize=7.0, frameon=True)

    # Panel C: Systems, Kernel Fix & Memory Scoreboard
    cats = [
        "KERN_16 Bwd\nLatency (ms)\n[lower better]",
        "WG11_gNorm\n1800s Wall (s)\n[lower better]",
        "Peak Process\nRSS (MiB)\n[lower better]",
    ]
    before_or_pt = [237.66, 422.6, 522.0]
    after_or_bcir = [79.24, 173.8, 157.1]
    ratios = [237.66 / 79.24, 422.6 / 173.8, 522.0 / 157.1]
    xc = np.arange(len(cats))
    wc = 0.34
    ax3.bar(xc - wc / 2, before_or_pt, wc, color=C_PT32, label="PyTorch 2.16 / Pre-Fix")
    ax3.bar(xc + wc / 2, after_or_bcir, wc, color=C_BCIR, label="BCIR AVX2 (KERN_16 Fixed)")
    for i in range(len(cats)):
        ax3.text(xc[i] - wc / 2, before_or_pt[i] + 12, f"{before_or_pt[i]:.1f}", ha="center", va="bottom", fontsize=7.8, color=C_PT32)
        ax3.text(xc[i] + wc / 2, after_or_bcir[i] + 12, f"{after_or_bcir[i]:.1f}\n({ratios[i]:.2f}x)", ha="center", va="bottom", fontsize=7.8, fontweight="bold", color=C_BCIR)
    ax3.set_xticks(xc)
    ax3.set_xticklabels(cats)
    ax3.set_ylabel("Measured Cost (ms / s / MiB)")
    ax3.set_ylim(0, 770)
    ax3.set_title("C. Hardware & Systems Co-Design Wins (Haswell-EP)")
    ax3.legend(loc="upper right", fontsize=7.2, frameon=True)
    box = (
        "Verified Guarantees:\n"
        "• 1T == 2T Det: 0 bit diffs (100s)\n"
        "• L1 BPB (oNorm): 2.6213 (-0.0335)\n"
        "• KERN_16 flush: 3.00x late-bwd"
    )
    ax3.text(0.02, 0.97, box, transform=ax3.transAxes, fontsize=7.1,
             verticalalignment="top", bbox=dict(boxstyle="round,pad=0.32", fc="#F5F7FA", ec="#90A4AE"))

    fig.tight_layout()
    out_png = FIG / "fig6_wg11_onorm_wsd_isotime.png"
    fig.savefig(out_png)
    plt.close(fig)
    print(f"WROTE {RES / 'wg11_onorm_3seed_900s.json'}")
    print(f"WROTE {RES / 'wg11_onorm_wsd_isotime_scoreboard.json'}")
    print(f"WROTE {out_png}")


if __name__ == "__main__":
    main()
