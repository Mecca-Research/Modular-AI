"""Regenerate compact analysis tables from the archived measurements, stdlib only."""

from collections import Counter
import csv
import io
import math
import sys
from statistics import mean, median
from check import HERE, INFER, NATIVE, TRAIN, SEEDS, read, need


def save(name, rows):
    text = io.StringIO()
    writer = csv.DictWriter(text, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(
        {k: round(v, 8) if isinstance(v, float) else v for k, v in row.items()} for row in rows
    )
    p = HERE / (name + ".csv")
    if "--check" in sys.argv:
        need(text.getvalue() == p.read_text(encoding="utf-8"), "analysis drift in " + name)
    else:
        p.write_bytes(text.getvalue().encode())


def accuracy(scripts):
    n = sum(r["tokens"] for r in scripts)
    return dict(
        tokens=n,
        correct=sum(r["correct"] for r in scripts),
        top1=sum(r["correct"] for r in scripts) / n,
        nats=sum(r["nll"] for r in scripts) / n,
    )


def training():
    table = []
    by_profile = []
    stages = []
    for arm in TRAIN:
        for key in (*SEEDS, "adapt"):
            r = read(HERE / f"training/{arm}-{key}.json")
            seconds = sum(r["elapsed_ns"]) / 1e9
            count = r["batch"] * 256 * 120
            row = dict(
                arm=arm,
                run=key,
                tokens_seen=count,
                seconds=seconds,
                tps=count / seconds,
                p50_step_ms=median(r["elapsed_ns"]) / 1e6,
                first_step_ms=r["elapsed_ns"][0] / 1e6,
                optimizer_ms=mean(r["optimizer_ns"]) / 1e6,
                cpu_seconds=r["cpu_ns"] / 1e9,
                throttled_us=r["cgroup"]["throttled_usec"],
                throttled_periods=r["cgroup"]["nr_throttled"],
                final_loss=r["loss"][-1],
                peak_gradient=max(r["gradient"]),
                **accuracy(list(r["scripts"].values())),
            )
            row.update({f"{k}_{m}": v for k, d in r["eval"].items() for m, v in d.items()})
            table.append(row)
            if arm in NATIVE:
                stage = {k: v / 120e6 for k, v in r["stages"].items()}
                step = seconds * 1000 / 120
                opt = row["optimizer_ms"]
                stages.append(
                    dict(
                        arm=arm,
                        run=key,
                        step_ms=step,
                        **stage,
                        optimizer=opt,
                        remaining=step - sum(stage.values()) - opt,
                    )
                )
            if key == "adapt":
                for code, q in r["scripts"].items():
                    times = [
                        v for k, v in zip(r["profiles"], r["elapsed_ns"], strict=True) if k == code
                    ]
                    by_profile.append(
                        dict(
                            profile=code,
                            arm=arm,
                            updates=len(times),
                            p50_training_ms=median(times) / 1e6,
                            training_tps=256 * len(times) * 1e9 / sum(times),
                            **accuracy([q]),
                        )
                    )
    save("training", table)
    save("stages", stages)
    save("profiles", by_profile)
    return table


def longer():
    rows = []
    for seed in SEEDS:
        for arm in ("control", "stable"):
            r = read(HERE / f"longer/norm-{seed}-{arm}.json")
            for n in (120, 240, 360):
                score = r[f"step{n}"]
                rows.append(
                    dict(
                        seed=seed,
                        arm=arm,
                        step=n,
                        peak_gradient=max(r["norm"][:n]),
                        segment_peak=max(r["norm"][n - 120 : n]),
                        shared_prefix_steps=sum(x <= n for x in r["events"]),
                        **{f"{k}_{m}": v for k, d in score.items() for m, v in d.items()},
                    )
                )
    save("longer", rows)


def inference():
    table = []
    singles = []
    sessions = []
    groups = []
    for b in (1, 2, 4, 8):
        data = read(HERE / f"inference/profile-{b}.json")["snapshot"]
        totals = Counter()
        for node in data["rows"]:
            if node["status"] == "EXECUTED":
                totals[node["group"]] += node["real_us"]
        groups.extend(dict(batch=b, group=k, reported_us=n) for k, n in sorted(totals.items()))
        for arm in INFER:
            samples = [read(HERE / f"inference/{arm}-{b}-{i}.json") for i in range(3)]
            first = samples[0]
            sessions.append(
                dict(
                    arm=arm,
                    batch=b,
                    bind_ms=median(r["bind_ns"] for r in samples) / 1e6,
                    setup_ms=median(r["setup_ns"] for r in samples) / 1e6,
                    first_ms=median(r["first_ns"] for r in samples) / 1e6,
                    first_owned_ms=median(r["first_ns"] + r["first_copy_ns"] for r in samples)
                    / 1e6,
                    packs=first["stats"].get("first", {}).get("packs", ""),
                    packed_bytes=first["stats"].get("first", {}).get("live_bytes", ""),
                )
            )
            for partition in ("profiles", "corpus"):

                def match(r, partition=partition):
                    return (r["index"] < 24) == (partition == "profiles")

                blocks = [[q for q in r["rows"] if match(q)] for r in samples]
                raw = [[q["ns"] / 1e6 for q in blk] for blk in blocks]
                owned = [[(q["ns"] + q["copy_ns"]) / 1e6 for q in blk] for blk in blocks]
                times = [x for blk in owned for x in blk]
                q = [s for s in first["scores"] if match(s)]
                score = accuracy(q)
                table.append(
                    dict(
                        arm=arm,
                        batch=b,
                        panel=partition,
                        groups=len(blocks[0]),
                        repetitions=len(blocks),
                        p50_ms=median(times),
                        p95_ms=sorted(times)[math.ceil(0.95 * len(times)) - 1],
                        borrowed_or_native_p50_ms=median(x for blk in raw for x in blk),
                        mean_ms=mean(times),
                        positions_per_sec=b * 256000 / mean(times),
                        targets_per_sec=score["tokens"] * 3000 / sum(times),
                        **{f"rep{i}_ms": sum(a) for i, a in enumerate(owned)},
                        **score,
                        agree=sum(s["agreed"] for s in q),
                        max_error=max(s["max_error"] for s in q),
                        rmse=math.sqrt(sum(s["squared"] for s in q) / (score["tokens"] * 4096)),
                    )
                )
                if b == 1 and partition == "profiles":
                    for s in sorted(q, key=lambda s: s["index"]):
                        one = [q for blk in blocks for q in blk if q["index"] == s["index"]]
                        singles.append(
                            dict(
                                profile=s["key"],
                                arm=arm,
                                p50_ms=median(z["ns"] + z["copy_ns"] for z in one) / 1e6,
                                **accuracy([s]),
                                max_error=s["max_error"],
                            )
                        )
    save("inference", table)
    save("latency", singles)
    save("startup", sessions)
    save("openvino", groups)
    return table


if __name__ == "__main__":
    longer()
    training()
    inference()
