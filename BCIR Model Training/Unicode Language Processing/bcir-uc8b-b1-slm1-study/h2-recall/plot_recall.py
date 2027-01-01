"""Render the two screening thresholds and individual seed results."""

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D

root = Path(__file__).resolve().parent
summary = json.loads((root / "summary.json").read_bytes())
arms = ["B1-ref", "H1-ref", "B1", "D3M", "D2M", "D1M"]
labels = [
    "B1   ·   GQA",
    "H1   ·   3:1",
    "B1   ·   GQA",
    "GDN-2 / MLA   ·   3:1",
    "GDN-2 / MLA   ·   2:1",
    "GDN-2 / MLA   ·   1:1",
]
y = [5.5, 4.5, 2.95, 1.95, 0.95, -0.05]
navy, green, gray = "#193850", "#087264", "#536878"
fig, axes = plt.subplots(
    1, 2, figsize=(12.8, 6.5), dpi=140, gridspec_kw={"width_ratios": [1.25, 1]}
)
fig.subplots_adjust(left=0.214, right=0.949, top=0.735, bottom=0.19, wspace=0.23)
fig.text(
    0.052,
    0.923,
    "BCIR    /    H2-A0    •    THREE PAIRED SEEDS",
    fontsize=10,
    color=green,
    weight="bold",
)
fig.text(
    0.052,
    0.851,
    "No mixer met both recall and state targets",
    fontsize=23,
    color=navy,
    weight="bold",
)
fig.text(
    0.052,
    0.803,
    "Dots show individual seeds. Labels show means. State is measured against B1 at the same depth and width.",
    fontsize=10.5,
    color=gray,
)
for i, (ax, limit, threshold, title) in enumerate(
    zip(axes, [75, 9], [50, 4], ["Recall   (%)", "Decoder state compression   (×)"])
):
    ax.set_title(title, loc="left", fontsize=12, color=navy, weight="bold", pad=12)
    ax.set_xlim(0, limit)
    ax.set_ylim(-0.6, 6.1)
    ax.axvspan(threshold, limit, color="#e7f5f0", zorder=-5)
    ax.axvline(threshold, ls="--", lw=1, color=green)
    ax.axhline(3.72, color="#c6d5d8", lw=0.8)
    ax.set_xticks([0, 10, 20, 30, 40, 50, 60, 70] if not i else [0, 1, 2, 3, 4, 5, 6, 7, 8])
    ax.set_yticks([])
    ax.spines[:].set_visible(False)
    ax.tick_params(axis="x", labelsize=9, colors=gray, length=0, pad=7)
    for k, arm in enumerate(arms):
        item = summary[arm]
        value = item["compression_with_history"] if i else 100 * item["mean"]["macro"]
        color = green if value >= threshold else navy
        if not i:
            ax.text(-2, y[k], labels[k], va="center", ha="right", color=navy, fontsize=10)
            vals = [100 * r["macro"] for r in item["runs"]]
            ax.plot([min(vals), max(vals)], [y[k], y[k]], lw=1.4, color=color)
            ax.scatter(vals, [y[k]] * 3, s=35, c=color, edgecolors="white", lw=0.65, zorder=4)
            x = max(vals) + 2
        else:
            ax.barh(y[k], value, color=color, height=0.27)
            x = value + 0.23
        ax.text(
            x, y[k], f"{value:.2f}", ha="left", va="center", fontsize=10, weight="bold", color=color
        )
    for tick in ax.get_xticklabels():
        if tick.get_text() == str(threshold):
            tick.set_fontweight("bold")
            tick.set_color(green)
for pos, label in [(5.5, "4 × 128"), (2.95, "12 × 64")]:
    axes[0].text(
        -2, pos + 0.40, label, color=green, ha="right", va="center", fontsize=9, weight="bold"
    )
fig.add_artist(Line2D([0.052, 0.95], [0.115, 0.115], color="#c6d5d8", lw=0.8))
fig.text(
    0.052,
    0.064,
    "Green marks the target range. Recall uses 48 positions and four equally weighted tasks. State includes history buffers at a 4,096-position capacity.",
    fontsize=9.4,
    color=gray,
)
fig.savefig(root / "recall.png", facecolor="white")
