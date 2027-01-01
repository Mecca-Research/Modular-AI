"""Derive public tables directly from per-step records without Torch or NumPy."""

import csv
import io
import math
import statistics
from pathlib import Path

from phase import ROOT, PRIOR, c, lab

MODELS = ("B0_GQA", "WG11_gNorm_t1", "MWMG_Hybrid", "Triad_GW_UniSLM")
CONTROL = "WG11_unscaled"
SPLITS = ("dev", "test_bcir", "test_gpt")
TOKENS = 120 * 8 * 256
TRAIN = ROOT / "training"
REF = PRIOR / "intel/training"
EV = ROOT / "evaluation"


def table(rows):
    f = io.StringIO()
    writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return f.getvalue().encode()


def trajectory(r):
    g = r["gradient"]
    x = r["loss"]
    peak = g.index(max(g))
    return dict(
        arch=r["arch"],
        seed=r["seed"],
        parameters=r["n_params"],
        peak=max(g),
        peak_step=peak + 1,
        peak_loss=x[peak],
        scale_at_peak=min(1, 1 / max(g)),
        warm_peak=max(g[:20]),
        mid_peak=max(g[20:100]),
        tail_peak=max(g[100:]),
        warm_clipped=sum(v > 1 for v in g[:20]),
        mid_clipped=sum(v > 1 for v in g[20:100]),
        tail_clipped=sum(v > 1 for v in g[100:]),
        median=statistics.median(g),
        final_loss=x[-1],
        final20_loss=statistics.mean(x[100:]),
        **{k + "_bpb": r["eval"][k]["bpb"] for k in SPLITS},
        **{k + "_acc": r["eval"][k]["acc"] for k in SPLITS},
    )


def placement(choice):
    from database.tools.intel_driver.placement import Host, stable_gain

    machine = choice["host"]
    host = Host(**{k: tuple(v) if isinstance(v, list) else v for k, v in machine.items()})
    pairs = host.candidates()
    times = choice["times"]
    c.require(len(times) == 4 and all(min(t) > 0 for t in times), "missing calibration")
    c.require(tuple(choice["pair"]) == (pairs[1] if stable_gain(times) else ()), "placement")
    return pairs[0], tuple(choice["pair"]) or pairs[0]


def train_tables():
    archive = c.read(REF / "historical.json")["rows"]
    binary = c.read(REF / "build.json")["binary"]
    trials, gradients, matched = [], [], []
    windows = {}
    for arch in (*MODELS, CONTROL):
        tuning = c.read(TRAIN / f"{arch}-tuning.json")
        choice = tuning["choice"]
        a, b = placement(choice)
        expected = c.read(REF / f"{MODELS[1] if arch == CONTROL else arch}.json")["config"]
        mixers = expected["mixers"]
        if arch == CONTROL:
            mixers = ["wedge" if k == "wedge_gnorm_t1" else k for k in mixers]
        c.require(
            (mixers, expected["FF"]) == (tuning["mixers"], tuning["width"])
            and choice["operation"] == f"{arch}/B8T256/{binary}"
            and tuning["driver"] == lab.sha(Path("database/tools/intel_driver/placement.py")),
            "changed experiment",
        )
        for j, seed in enumerate(lab.SEEDS):
            prefix = f"{arch}-{seed}-"
            after = c.read(TRAIN / (prefix + "driver.json"))
            if arch != CONTROL:
                before = c.read(TRAIN / (prefix + "default.json"))
                c.require(
                    before["mode"] == "default"
                    and before["threads"] == [[x] for x in a]
                    and before["ns"] > 0
                    and len(before["per_step_ms"]) == 120
                    and all(
                        before[k] == after[k]
                        for k in (
                            "windows",
                            "gradient",
                            "loss",
                            "eval",
                            "sha256",
                            "bytes",
                            "n_params",
                            "seed",
                            "arch",
                        )
                    ),
                    "paired output drift",
                )
                saved = before["ns"] - after["ns"]
                trials.append(
                    dict(
                        arch=arch,
                        seed=seed,
                        first="driver" if (j + MODELS.index(arch)) % 2 else "default",
                        default_s=before["ns"] / 1e9,
                        driver_s=after["ns"] / 1e9,
                        default_tok_s=TOKENS * 1e9 / before["ns"],
                        driver_tok_s=TOKENS * 1e9 / after["ns"],
                        time_ratio=before["ns"] / after["ns"],
                        calibration_s=tuning["elapsed_ns"] / 1e9,
                        break_even_steps=120 * tuning["elapsed_ns"] / saved if saved > 0 else "",
                        **{k + "_bpb": after["eval"][k]["bpb"] for k in SPLITS},
                        **{k + "_acc": after["eval"][k]["acc"] for k in SPLITS},
                        sha256=after["sha256"],
                    )
                )
                if seed == 101:
                    old = archive[arch]
                    first = c.read(REF / f"{arch}.json")
                    second = c.read(REF / f"pair02/{arch}.json")
                    c.require(
                        after["sha256"] == old["sha256"] == first["archived"] == second["sha256"]
                        and after["eval"]
                        == old["report"]["eval"]
                        == first["report"]["eval"]
                        == second["report"]["eval"],
                        "seed 101 archive drift",
                    )
                    matched.append(
                        dict(
                            arch=arch,
                            original_281_tok_s=old["report"]["train_tok_s"],
                            default_296_tok_s=first["report"]["train_tok_s"],
                            placed_296_tok_s=second["report"]["train_tok_s"],
                            new_default_tok_s=trials[-1]["default_tok_s"],
                            new_placed_tok_s=trials[-1]["driver_tok_s"],
                            delta_bpb=0,
                            delta_acc=0,
                            sha256=after["sha256"],
                        )
                    )
            c.require(
                (after["arch"], after["seed"], after["mode"]) == (arch, seed, "driver")
                and after["threads"] == [[x] for x in b]
                and after["ns"] > 0
                and after["windows"] == windows.setdefault(seed, after["windows"])
                and all(
                    len(after[k]) == 120 and all(map(math.isfinite, after[k]))
                    for k in ("gradient", "loss", "per_step_ms")
                )
                and after["eval"] == c.read(TRAIN / (prefix + "reload.json"))
                and set(after["eval"]) == set(SPLITS)
                and all(
                    0 <= m["acc"] <= 1 and m["bpb"] > 0 and m["ce"] > 0
                    for m in after["eval"].values()
                ),
                "training coverage or reload",
            )
            gradients.append(trajectory(after))
    c.require(len(set(windows.values())) == 3, "sampling")
    return {"train.csv": trials, "gradients.csv": gradients, "history.csv": matched}


def services():
    import evaluate

    data = c.read(EV / "time.json")
    trials = data["trials"]
    summary, ratios = evaluate.summarize(trials)
    c.require(summary == data["summary"] and ratios == data["intervals"], "service summary")
    rates = []
    for p in lab.SCRIPTS:
        for workload in lab.TIMED:
            block = [r for r in trials if r["workload"] == workload and r["profile"] == p]
            c.require(
                len(block) == len(evaluate.PLANS) * 6
                and len({r["questions"] for r in block}) == 1
                and all(
                    {r["order"] for r in block if r["repeat"] == i} == set(range(5))
                    for i in range(6)
                ),
                "time block",
            )
            out = dict(profile=p, workload=workload)
            for plan in evaluate.PLANS:
                selected = [r for r in block if r["mode"] == plan]
                c.require(sorted(r["repeat"] for r in selected) == list(range(6)), "replicates")
                warm = [r for r in selected if r["repeat"]]
                out[plan] = (
                    sum(r["questions"] for r in warm) * 1e9 / sum(r["wall_ns"] for r in warm)
                )
            rates.append(
                dict(
                    **out,
                    vs_scalar=out["fused"] / out["scalar"],
                    vs_indexed=out["fused"] / out["indexed"],
                )
            )
    return {"profiles.csv": rates, "times.csv": summary, "ratios.csv": ratios}


def tiles():
    from database.tools.intel_driver.scan import TIERS, TILES

    data = c.read(EV / "tiles.json")
    calibration = c.read(EV / "calibration.json")
    rounds = calibration["rounds"]
    c.require(
        len(rounds) == 10
        and all(len(t["ns"]) == 7 for t in rounds)
        and {v[0] for v in calibration["groups"]} == set(lab.SCRIPTS)
        and calibration["vetoes"] == 144
        and len(data) == 24 * 10 * 9,
        "calibration coverage",
    )
    winner = min(rounds, key=lambda r: statistics.median(r["ns"]))
    c.require(all(calibration[k] == winner[k] for k in ("tier", "tile")), "dispatch")
    rows = []
    for p in lab.SCRIPTS:
        values = {}
        for tier in TIERS:
            for tile in TILES:
                t = [r for r in data if (r["profile"], r["tier"], r["tile"]) == (p, tier, tile)]
                c.require(
                    sorted(r["repeat"] for r in t) == list(range(9))
                    and len({r["requests"] for r in t}) == 1,
                    "timing grid",
                )
                values[f"{tier}_{tile}"] = statistics.median(r["ns"] / r["requests"] for r in t)
        rows.append(dict(profile=p, **values, best=min(values, key=values.get)))
    return {"kernels.csv": rows}


def collect():
    return train_tables() | services() | tiles()


if __name__ == "__main__":
    for name, rows in collect().items():
        (ROOT / name).write_bytes(table(rows))
