"""Audit the Intel artifacts without executing host-specific instructions."""

import csv
import gzip
import json
import math
from pathlib import Path

import intel_profile as ham
import intel_training as training
import lab
from lab import ROOT, c

INTEL = ROOT / "intel"


def check_ham():
    host = c.read(INTEL / "host.json")
    c.require(lab.sha(ham.PREVIOUS) == host["previous"], "HAM control")
    for name, sha in host["source"].items():
        c.require(lab.sha(ham.SOURCE / name) == sha, "HAM source")
    samples = [(INTEL / f"pass{i}.csv").read_text() for i in (1, 2, 3)]
    combined = ham.aggregate(samples)
    expected = json.loads(gzip.decompress((INTEL / "results.json.gz").read_bytes()))
    c.require(combined == expected and len(expected) == 1625, "HAM cells")
    for data in samples:
        present = set()
        for line in csv.reader(data.splitlines()):
            if not line or line[0].startswith("#") or line[0] == "group":
                continue
            key = "|".join(line[:7])
            c.require(
                key in combined and (key not in present or key.startswith("survey|chain_clock")),
                "HAM pairing",
            )
            present.add(key)
        c.require(present == set(expected), "incomplete pass")
    with (INTEL / "cells.csv").open(newline="") as f:
        rows = list(csv.reader(f))[1:]
    c.require(len(rows) == len(expected), "size")
    for row, (key, v) in zip(rows, sorted(expected.items()), strict=True):
        c.require(
            "|".join(row[:7]) == key
            and list(map(float, row[7:])) == [v[t] for t in ("median", "lo", "hi", "previous")],
            "cross-reference",
        )


def check_training():
    p = INTEL / "training"
    ref = c.read(p / "historical.json")
    c.require(ref["historical"] == list(training.HISTORICAL), "corpus pin")
    data = c.read(p / "corpus.json")
    docs = [doc for split in data.pop("document_sha256").values() for doc in split]
    c.require(data == ref["corpus"] and len(docs) == len(set(docs)) == 168, "corpus")
    build = c.read(p / "build.json")
    for name, sha in build["runtime"].items():
        c.require(lab.sha(Path("runtime/c") / name) == sha, "runtime")
    c.require(
        build["engine"] == ref["inputs"][training.V3.name + "/src/bcir_avx2_mixer_engine.c"],
        "engine",
    )
    reloads = c.read(p / "reload.json")
    for arch in training.ARCHES:
        r = c.read(p / (arch + ".json"))
        a = ref["rows"][arch]
        b = r["report"]
        old = a["report"]
        c.require(
            b["arch"] == arch
            and b["steps"] == 120
            and b["seed"] == 101
            and r["config"]["threads"] == 2,
            "experiment",
        )
        c.require(
            all(
                b[k] == old[k]
                for k in ("arch", "seed", "steps", "ff", "n_params", "engine", "track", "mm_mode")
            ),
            "model",
        )
        c.require(
            r["archived"] == a["sha256"]
            and r["identical"] == (a["sha256"] == r["sha256"])
            and r["bytes"] == a["bytes"]
            and r["checkpoint"] == a["checkpoint"],
            "identity",
        )
        c.require(
            b["train_wall_s"] > 0 and abs(245760 / b["train_wall_s"] - b["train_tok_s"]) < 0.2,
            "throughput",
        )
        c.require(
            b["train_tok_s"] / old["train_tok_s"] == r["throughput_ratio"]
            and b["final_loss"] - old["final_loss"] == r["loss_delta"],
            "delta",
        )
        c.require(b["eval"] == reloads[arch] and b["eval"].keys() == old["eval"].keys(), "readback")
        for name, v in b["eval"].items():
            c.require(
                v["bpb"] - old["eval"][name]["bpb"] == r["deltas_bpb"][name]
                and 0 <= v["acc"] <= 1
                and v["ce"] > 0,
                "eval",
            )
    placement = c.read(p / "affinity.json")["measurements"]
    c.require(set(placement) == {"B0_GQA", "MWMG_Hybrid"}, "placement")
    for trials in placement.values():
        c.require(len(trials) == 6, "pairs")
        for i, (a, b) in enumerate(trials):
            c.require(
                [a["cpus"], b["cpus"]] == [[0, 1], [0, 2]][:: 1 if i % 2 == 0 else -1], "order"
            )
            c.require(min(a["ns"], b["ns"]) > 0 and a["weights"] == b["weights"], "paired weights")
            for name in ("losses", "norms"):
                c.require(
                    a[name] == b[name] and len(a[name]) == 6 and all(map(math.isfinite, a[name])),
                    "paired steps",
                )


def check_confirmation():
    p = INTEL / "training"
    ref = c.read(p / "historical.json")
    original = c.read(p / "reload.json")
    alternate = c.read(p / "pair02/reload.json")
    blobs = c.read(p / "weight_blobs.json")
    with (p / "placements.csv").open(newline="") as source:
        rows = list(csv.DictReader(source))
    for arch, row in zip(training.ARCHES, rows, strict=True):
        a = c.read(p / (arch + ".json"))
        b = c.read(p / "pair02" / (arch + ".json"))
        d = ref["rows"][arch]
        for field in (
            "config",
            "numpy",
            "features",
            "checkpoint",
            "bytes",
            "sha256",
            "archived",
            "deltas_bpb",
            "loss_delta",
        ):
            c.require(a[field] == b[field], "pair mismatch " + field)
        c.require(
            row["arch"] == arch
            and a["identical"]
            and b["identical"]
            and row["sha256"] == d["sha256"],
            "archived weights",
        )
        path = "BCIR Model Training/checkpoints-2026-12/haswell-v3-2026-12-29/l1/" + b["checkpoint"]
        c.require(blobs[path] == row["archived_git_blob"], "published weight")
        x, y = a["report"], b["report"]
        for field in (
            "steps",
            "seed",
            "track",
            "arch",
            "n_params",
            "engine",
            "mm_mode",
            "ff",
            "max_gnorm",
            "final_loss",
        ):
            c.require(x[field] == y[field], "training parity " + field)
        c.require(
            x["eval"] == y["eval"] == original[arch] == alternate[arch] == d["report"]["eval"],
            "placement readback",
        )
        c.require(
            y["train_wall_s"] > 0
            and abs(245760 / y["train_wall_s"] - y["train_tok_s"]) < 0.2
            and y["train_tok_s"] / d["report"]["train_tok_s"] == b["throughput_ratio"],
            "confirmation rate",
        )
        for i, report in (("01", x), ("02", y)):
            c.require(
                float(row["seconds_" + i]) == report["train_wall_s"]
                and float(row["tok_s_" + i]) == report["train_tok_s"],
                "summary times",
            )
        c.require(
            float(row["wall_time_ratio"]) == x["train_wall_s"] / y["train_wall_s"]
            and all(float(row[k + "_bpb"]) == v["bpb"] for k, v in x["eval"].items()),
            "summary stats",
        )


def check():
    check_ham()
    check_training()
    check_confirmation()
    print("Checked HAM medians, eight training reports, readbacks and placement pairs")
