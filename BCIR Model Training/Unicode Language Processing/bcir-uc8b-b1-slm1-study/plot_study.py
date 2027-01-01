"""Recreate the study figure from the public CSV and JSONL files."""

import csv
import json
from pathlib import Path
import numpy as np
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import MaxNLocator

folder = Path(__file__).resolve().parent
rows = list(csv.DictReader((folder / "by_seed.csv").open(encoding="utf-8")))
colors = ["#24476b", "#007b67", "#b3651e"]
arms = ["plain", "unicode", "shuffle"]
labels = ["B1", "B1 + UC", "Shuffled"]
seeds = [101, 202, 303]
fig, axes = plt.subplots(2, 2, figsize=(12.2, 8.6), dpi=144)
fig.subplots_adjust(top=0.82, left=0.083, right=0.966, bottom=0.115, hspace=0.53, wspace=0.26)
fig.text(
    0.044,
    0.943,
    "BCIR   /   B1 TRANSFORMER      •      UC-8b      •      SLM-1",
    fontsize=10,
    weight="bold",
    color="#007b67",
)
fig.text(
    0.044,
    0.878,
    "What changes when each token carries Unicode features?",
    fontsize=20,
    weight="bold",
    color="#172f48",
)
for ax in axes.ravel():
    ax.spines[["top", "right", "left"]].set_visible(False)
    ax.spines["bottom"].set_color("#bdc6d0")
    ax.tick_params(colors="#3b4f65", labelsize=9, length=0, pad=6)
    ax.set_axisbelow(True)
    ax.grid(axis="y", color="#e3e8ef", lw=0.9)
    ax.yaxis.set_major_locator(MaxNLocator(5))
    ax.title.set_color("#172f48")
for key, ax, title, when, fmt in [
    ("top1", axes[0, 0], "Held-out top-1 accuracy (%)", "final", ".2f"),
    ("bpb", axes[0, 1], "Held-out bits per byte (lower is better)", "final", ".3f"),
    ("train_tps", axes[1, 0], "Training throughput (tokens/s)", "final", ",.0f"),
    ("decode_tps", axes[1, 1], "Cached FP32 decode (tokens/s)", "final", ",.0f"),
]:
    vals = np.array(
        [
            [
                float(
                    next(
                        r[key]
                        for r in rows
                        if r["when"] == when and int(r["seed"]) == s and r["arm"] == arm
                    )
                )
                for arm in arms
            ]
            for s in seeds
        ]
    )
    ax.set_title(title, fontsize=12, weight="bold", loc="left", pad=16)
    span = np.ptp(vals)
    ax.set_ylim(vals.min() - 0.17 * span, vals.max() + 0.23 * span)
    for i, v in enumerate(vals):
        ax.plot(range(3), v, lw=1.1, ls=["-", "--", ":"][i], color="#9aaaba", alpha=0.9)
        ax.scatter(range(3), v, s=27, c=colors, edgecolors="white", lw=0.7, zorder=4)
    for j, m in enumerate(vals.mean(axis=0)):
        ax.scatter(j, m, marker="D", s=75, color=colors[j], edgecolors="white", lw=1, zorder=5)
        ax.text(
            j,
            vals[:, j].max() + 0.089 * span,
            format(m, fmt),
            ha="center",
            va="bottom",
            fontsize=10,
            color=colors[j],
            weight="bold",
        )
    ax.set_xlim(-0.3, 2.3)
    ax.set_xticks(range(3), labels)
fig.text(
    0.046,
    0.044,
    "Diamonds show means. Lines connect matched seeds 101, 202 and 303. Each run used 163,840 training targets and 16,384 held-out targets.",
    fontsize=9,
    color="#43566b",
)
fig.savefig(folder / "comparison.png", facecolor="white")
