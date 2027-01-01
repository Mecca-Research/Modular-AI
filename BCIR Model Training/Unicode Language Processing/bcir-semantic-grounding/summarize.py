"""Blind trace scoring. Bootstrap situations, never the three seeds or six variants."""

import argparse
import collections
import csv
import gzip
import json
from pathlib import Path
from statistics import fmean

import ledger
import study as s
from bridge import SKILLS, VARIANTS, c, encode, support


def table(path, rows):
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=rows[0], lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def summaries(items, path, out):
    from slm.grounding import qualifies
    from slm.language_eval import course_gate, paired_interval, score

    indices = collections.defaultdict(list)
    targets = []
    for i, r in enumerate(items):
        indices[c.data_key(r)].append(i)
        targets.append(
            support(encode(r), r["y"]) if r["skill"] != "orthography" else None
        )
    rows = []
    results = {}
    variants = []
    with gzip.open(path, "rb") as src:
        runtime = json.loads(next(src))
        proofs = runtime.pop("proofs")
        split = runtime["split"]
        c.require(
            runtime["fits"] == s.sha(s.FITS / "fits.json")
            and runtime["freeze"] == s.sha(s.LOCK),
            "trace mismatch",
        )
        for line in src:
            name, votes = json.loads(line)
            arm, num = name.rsplit("-", 1)
            seed = int(num)
            data = {i: rest for i, *rest in votes}
            c.require(len(data) == len(votes), "duplicate decision")
            total = 0
            for (skill, panel), ids in indices.items():
                if ids[0] not in data:
                    continue
                total += len(ids)
                reading = skill in ("reading", "binding")
                y = [items[i]["y"] for i in ids]
                pred = [data[i][0] for i in ids]
                confidence = [data[i][1] for i in ids]
                metrics = score(
                    y,
                    pred,
                    confidence if confidence[0] is not None else [1] * len(y),
                    classes=3 if reading else 2,
                )
                if confidence[0] is None:
                    metrics["ece"] = None
                families = [items[i]["family"] for i in ids]
                row = dict(
                    arm=arm,
                    seed=seed,
                    skill=skill,
                    panel=panel,
                    families=len(set(families)),
                    **metrics,
                )
                obs = [True] * len(ids)
                if reading:
                    if arm in ("wrong", "empty"):
                        obs = [False] * len(ids)
                    elif arm in ("live", "verified"):
                        obs = [proofs[str(i)][0] == "supported" for i in ids]
                    else:
                        obs = [label != 2 for label in y]
                row["without_support"] = obs.count(False)
                row["unsupported_shown"] = sum(
                    not a and p != 2 for a, p in zip(obs, pred, strict=True)
                )
                row["span_hits"] = None
                if (
                    (reading or skill == "grammar")
                    and data[ids[0]][2] is not None
                    and arm not in ("oracle", "wrong", "empty", "live", "verified")
                ):
                    row["span_hits"] = sum(
                        data[i][3 if reading else 2] == targets[i] for i in ids
                    )
                results[skill, panel, arm, seed] = (row, bytes(pred))
                rows.append(row)
                if skill == "binding" and arm in (
                    "balanced",
                    "D",
                    "live",
                    "verified",
                    "blocked",
                ):
                    complete = collections.defaultdict(list)
                    for v in VARIANTS:
                        pairs = [
                            (p, t, items[i]["family"])
                            for i, p, t in zip(ids, pred, y, strict=True)
                            if items[i]["kind"] == v
                        ]
                        for p, t, f in pairs:
                            complete[f].append(p == t)
                        variants.append(
                            {
                                "arm": arm,
                                "seed": seed,
                                "panel": panel,
                                "variant": v,
                                "n": len(pairs),
                                "correct": sum(p == t for p, t, _ in pairs),
                                "abstained": sum(p == 2 for p, _, _ in pairs),
                            }
                        )
                    row["complete_families"] = sum(
                        all(z) and len(z) == len(VARIANTS) for z in complete.values()
                    )
            c.require(total == len(data), "unmatched predictions")

    # The historical D stage scores are immutable. Confirm every final matrix
    # on the original panels before comparing the earlier endpoints.
    old = c.ROOT / f"results/{split}/scores.csv"
    c.require(
        s.sha(old)
        == c.read(c.ROOT / "manifest.json")["files"][
            old.relative_to(c.ROOT).as_posix()
        ],
        "old scores",
    )
    historical = {}
    with old.open(encoding="utf8", newline="") as f:
        for r in csv.DictReader(f):
            key = r["skill"], r["panel"], r["arm"], int(r["seed"])
            if r["arm"] == "D":
                c.require(
                    results[key][0]["confusion"] == json.loads(r["confusion"]),
                    "D replay drift",
                )
            historical[key] = int(r["correct"])

    def cell(sk, panel, arm, seed):
        return results[sk, panel, arm, seed][0]

    def avg(sk, panel, arm, metric="accuracy"):
        return fmean(cell(sk, panel, arm, seed)[metric] for seed in c.SEEDS)

    retention = []
    worst = {}
    for order in ("D", "balanced", "blocked"):
        for seed in c.SEEDS:
            drops = [0.0]
            for sk, panel in indices:
                stages = c.SKILLS if order == "D" else SKILLS
                if sk not in stages:
                    continue
                initial = stages.index(sk) + 1
                n = cell(sk, panel, order, seed)["n"]

                def count(stage, order=order, sk=sk, panel=panel, seed=seed):
                    if order == "D":
                        return historical[
                            sk,
                            panel,
                            "stage" + str(stage) if stage < 4 else order,
                            seed,
                        ]
                    return cell(
                        sk, panel, order + str(stage) if stage < 4 else order, seed
                    )["correct"]

                before = count(initial)
                for stage in range(initial + 1, 5):
                    now = count(stage)
                    drop = (before - now) / n
                    drops.append(drop)
                    retention.append(
                        {
                            "arm": order,
                            "seed": seed,
                            "skill": sk,
                            "panel": panel,
                            "endpoint": initial,
                            "later": stage,
                            "n": n,
                            "before": before,
                            "after": now,
                            "drop": drop,
                        }
                    )
            worst[f"{order}-{seed}"] = max(drops)

    paired = []
    panels = []
    exact = all(
        cell(sk, p, "exact", 0)["accuracy"] == 1
        for sk, p in indices
        if sk == "orthography"
    )
    for (skill, panel), ids in sorted(indices.items()):
        reading = skill in ("binding", "reading")
        selected = (
            "verified" if reading else "exact" if skill == "orthography" else "balanced"
        )
        arms = (
            ["balanced", "blocked", "time-balanced", "time-blocked"]
            if skill != "orthography"
            else ["exact"]
        )
        if reading:
            arms += ["verified", "live", "wrong", "empty", "oracle"]
        comparisons = [(selected, "D")]
        if skill != "orthography":
            comparisons.append(("balanced", "blocked"))
        if reading:
            comparisons.extend(
                [
                    ("balanced", "D"),
                    ("live", "empty"),
                    ("live", "oracle"),
                    ("live", "wrong"),
                    ("verified", "live"),
                ]
            )
        for a, b in comparisons:

            def correct(arm, skill=skill, panel=panel, ids=ids):
                seeds = [0] if arm == "exact" else c.SEEDS
                votes = [results[skill, panel, arm, seed][1] for seed in seeds]
                return [
                    sum(ps[j] == items[i]["y"] for ps in votes) / len(seeds)
                    for j, i in enumerate(ids)
                ]

            delta = [x - y for x, y in zip(correct(a), correct(b), strict=True)]
            paired.append(
                dict(
                    skill=skill,
                    panel=panel,
                    left=a,
                    right=b,
                    **paired_interval(
                        [items[i]["family"] for i in ids],
                        delta,
                        draws=s.PLAN["draws"],
                        seed=s.PLAN["bootstrap"],
                    ),
                )
            )
        ok = exact
        if skill != "orthography":
            for seed in c.SEEDS:
                for arm in (
                    ("balanced", "live", "verified") if reading else ("balanced",)
                ):
                    r = cell(skill, panel, arm, seed)
                    kwargs = {
                        "families": r["families"],
                        "prior_loss": worst[f"balanced-{seed}"],
                    }
                    passed = (
                        qualifies(r, exact=exact, **kwargs)
                        if reading
                        else course_gate(r, **kwargs)
                    )
                    r["gate"] = passed
                    ok &= passed
            if reading:
                ok &= all(
                    cell(skill, panel, a, seed)["unsupported_shown"] == 0
                    for seed in c.SEEDS
                    for a in ("empty", "wrong", "verified")
                )
        record = {
            "skill": skill,
            "panel": panel,
            "families": len({items[i]["family"] for i in ids}),
            "n": len(ids),
            "D": avg(skill, panel, "D"),
            "balanced": None,
            "blocked": None,
            "live": None,
            "verified": None,
            "oracle": None,
            "empty": None,
            "wrong": None,
            "exact": None,
            "abstain_D": avg(skill, panel, "D", "abstained") / len(ids),
            "abstain_selected": None,
            "unsupported_D": None,
            "unsupported_selected": None,
            "all_six": None,
            "gate": ok,
        }
        if reading:
            record.update(
                unsupported_D=avg(skill, panel, "D", "unsupported_rate"),
                unsupported_selected=avg(skill, panel, selected, "unsupported_rate"),
            )
            if skill == "binding":
                record["all_six"] = (
                    avg(skill, panel, selected, "complete_families")
                    / record["families"]
                )
        for arm in arms:
            if not arm.startswith("time-"):
                record[arm] = (
                    avg(skill, panel, arm)
                    if arm != "exact"
                    else cell(skill, panel, arm, 0)["accuracy"]
                )
        record["abstain_selected"] = (
            avg(skill, panel, selected, "abstained") / len(ids)
            if selected != "exact"
            else 0
        )
        panels.append(record)
    c.require(
        len(panels) == 57
        and len(proofs)
        == sum(r["n"] for r in panels if r["skill"] in ("reading", "binding")),
        "missing panels",
    )
    for r in rows:
        if r["arm"] == "verified":
            c.require(r["unsupported_shown"] == 0, "release without evidence")
    runtime.update(
        prior_loss=worst,
        trace=s.sha(path),
        exact=exact,
        panel_qualification=all(p["gate"] for p in panels),
    )
    out.mkdir(parents=True, exist_ok=False)
    ledger.exercise()
    (out / "verified.der").write_bytes(ledger.pack(rows))
    (out / "scores.json.gz").write_bytes(gzip.compress(c.obj(rows), mtime=0))
    for name, data in (
        ("paired", paired),
        ("variants", variants),
        ("panels", panels),
        ("retention", retention),
    ):
        table(out / (name + ".csv"), data)
    c.save(out / "runtime.json", runtime)
    print(split, len(rows), "cells", worst, runtime["panel_qualification"])


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("trace", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--sealed", type=Path)
    a = p.parse_args()
    import experiment

    c.init_paths()
    s.verify()

    summaries(
        experiment.items_for("test" if a.sealed else "dev", a.sealed), a.trace, a.out
    )
