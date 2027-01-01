"""Regenerate the descriptive tables and figure. Run from an unmodified archive."""

import csv
import json
import statistics as st
from collections import defaultdict
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "analysis"
SEEDS = [101, 202, 303]


def read(name):
    with (ROOT / name).open() as stream:
        return list(csv.DictReader(stream))


def save(name, rows):
    with (OUT / name).open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def aggregate(rows, by, fields, name):
    groups = defaultdict(list)
    for r in rows:
        groups[tuple(r[k] for k in by)].append(r)
    table = []
    for keys, group in groups.items():
        if sorted(int(r["seed"]) for r in group) != SEEDS:
            raise ValueError("seed set")
        out = dict(zip(by, keys, strict=True))
        for key in fields:
            vals = [float(r[key]) for r in group]
            out[key + "_mean"] = st.mean(vals)
            out[key + "_sd"] = st.stdev(vals)
        table.append(out)
    save(name + ".csv", table)


def script_table():
    content = json.loads((ROOT / "transfer/split.json").read_bytes())["test"]
    scripts = dict(zip(content["scalars"], content["scripts"], strict=True))
    rows = []
    for p in sorted((ROOT / "transfer").glob("*/predictions.jsonl")):
        groups = defaultdict(list)
        for q in map(json.loads, p.read_bytes().splitlines()):
            if q["kind"] != "clean":
                groups[q["kind"], scripts[q["scalar"]]].append(q)
        for (task, script), group in sorted(groups.items()):
            rows.append(
                {
                    "run": p.parent.name,
                    "task": task,
                    "script": script,
                    "items": len(group),
                    "correct": sum(r["pred"] == r["label"] for r in group),
                    "unrestricted": sum(
                        r["unrestricted"] == 52 + r["label"] for r in group
                    ),
                }
            )
    save("by_script.csv", rows)


def plot(rec, transfer):
    colors = {"B1": "#136b77", "H1": "#a0481a"}
    ink = "#142b40"
    plt.rcParams.update(
        {"font.family": "DejaVu Sans", "text.color": ink, "axes.labelcolor": ink}
    )
    fig, axes = plt.subplots(1, 2, figsize=(13.4, 7.15), dpi=150)
    fig.subplots_adjust(left=0.139, right=0.941, wspace=0.55, bottom=0.208, top=0.741)
    fig.text(
        0.04,
        0.924,
        "BCIR     /     SLM-1        •        H2-A1 AND H2-A2",
        weight="bold",
        size=10,
        color="#136b77",
    )
    fig.text(
        0.04,
        0.852,
        "GQA led on recall. Staged H1 led on homoglyph transfer.",
        size=20,
        weight="bold",
    )
    for i, ax in enumerate(axes):
        ax.set_xlim(0, 100)
        ax.set_ylim(7.6, -0.65)
        ax.set_xticks(range(0, 101, 20), [f"{n}%" for n in range(0, 101, 20)])
        ax.tick_params(length=0, pad=7, labelcolor="#34485a", labelsize=9)
        ax.spines[:].set_visible(False)
        ax.grid(axis="x", color="#e4e9ee", linewidth=0.85)
        ax.set_axisbelow(True)
        cut = [50, 80][i]
        ax.axvline(cut, color="#66788a", linestyle=(0, (3, 3)), lw=1.1)
        ax.text(cut, -0.77, f"{cut}% target", ha="center", fontsize=9, color="#546b7d")
        ax.text(104, -0.77, "Mean", size=9, color="#546b7d", ha="left")
        keys = (
            [
                f"{arch}-{shape}"
                for shape in ("4x64", "4x128", "12x64", "12x128")
                for arch in ("B1", "H1")
            ]
            if i == 0
            else [
                f"{arch}-{mode}"
                for arch in ("B1", "H1")
                for mode in ("off", "joint", "staged", "staged-zero")
            ]
        )
        labels = []
        for j, k in enumerate(keys):
            a, detail = k.split("-", 1)
            detail = (
                detail.replace("x", " × ")
                .replace("off", "no features")
                .replace("staged-zero", "staged + zero")
            )
            labels.append(("GQA" if a == "B1" else "H1") + "   " + detail)
            rowset = rec if i == 0 else transfer
            data = {
                int(r["seed"]): 100 * float(r["macro" if i == 0 else "homoglyph"])
                for r in rowset
                if (r["arm"] if i == 0 else r["architecture"] + "-" + r["mode"]) == k
            }
            vals = list(data.values())
            ax.plot([min(vals), max(vals)], [j, j], lw=2.4, c=colors[a], alpha=0.45)
            for seed, marker, y in zip(
                SEEDS, ["o", "s", "^"], [-0.16, 0, 0.16], strict=True
            ):
                ax.scatter(
                    data[seed],
                    j + y,
                    marker=marker,
                    s=30,
                    color=colors[a],
                    edgecolors="white",
                    linewidth=0.5,
                    zorder=4,
                )
            ax.scatter(
                st.mean(vals),
                j,
                marker="D",
                s=38,
                color=ink,
                edgecolors="white",
                linewidth=0.75,
                zorder=5,
            )
            ax.text(
                104,
                j,
                f"{st.mean(vals):.2f}%",
                ha="left",
                va="center",
                fontsize=9.1,
                weight="bold",
                color=colors[a],
            )
        ax.set_yticks(range(8), labels)
        for tick, k in zip(ax.get_yticklabels(), keys, strict=True):
            tick.set_color(colors[k[:2]])
        for j in [1.5, 3.5, 5.5] if i == 0 else [3.5]:
            ax.axhline(j, color="#e4e9ee", lw=1)
    fig.text(
        0.04, 0.783, "A1    Macro recall by depth × width", weight="bold", size=12.4
    )
    fig.text(
        0.537, 0.783, "A2    Two-choice homoglyph accuracy", weight="bold", size=12.4
    )
    for xpos, label, marker in zip(
        [0.048, 0.15, 0.252, 0.354],
        ["Seed 101", "Seed 202", "Seed 303", "Mean"],
        ["o", "s", "^", "D"],
        strict=True,
    ):
        axes[0].scatter(
            [xpos],
            [0.104],
            transform=fig.transFigure,
            clip_on=False,
            marker=marker,
            color=ink,
            s=26,
        )
        fig.text(xpos + 0.012, 0.104, label, size=9, va="center")
    fig.text(
        0.537,
        0.1,
        "A1 weights four tasks equally. A2 uses 20 held-out characters.",
        size=9,
    )
    fig.text(
        0.04,
        0.045,
        "Each panel shows 24 primary fits. A2 starts from fresh four-layer models. Development and auxiliary controls are listed separately.",
        size=9.2,
        color="#536c7f",
    )
    fig.savefig(ROOT / "comparison.png", metadata={"Software": "BCIR H2 study"})


if __name__ == "__main__":
    rec = read("calibration/by_seed.csv")
    transfer = read("analysis/transfer.csv")
    aggregate(
        rec,
        ["arm"],
        [
            "macro",
            "kv_single",
            "kv_4pair",
            "value_swap",
            "mqar_8",
            "unique_predictions",
            "state_ratio",
        ],
        "calibration_means",
    )
    aggregate(
        read("development/development.csv"),
        ["arm", "condition"],
        [
            "macro",
            "mean_top_gap",
            "clip_fraction",
            "last10_kv_single",
            "last10_kv_4pair",
            "last10_value_swap",
            "last10_mqar_8",
        ],
        "development_means",
    )
    aggregate(
        transfer,
        ["architecture", "mode"],
        [
            "clean",
            "diacritic",
            "homoglyph",
            "homoglyph_full",
            "property",
            "byte_top1",
            "byte_top5",
            "seconds",
        ],
        "transfer_means",
    )
    aggregate(
        read("analysis/tokenizer.csv"),
        ["tokenizer", "lr"],
        ["dev", "general", "tech", "unicode_rich", "diacritic", "homoglyph"],
        "tokenizer_means",
    )
    script_table()
    plot(rec, transfer)
