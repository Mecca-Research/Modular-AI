"""Aggregate paired outcomes. Keep individual test records outside the repository."""

import argparse
import collections
import csv
import gzip
import json
from pathlib import Path
from statistics import fmean

import course as c


def attach(arm, seed):
    return arm if arm == "A" else f"{arm}-{seed}"


def aggregate(items, trace, meta):
    from database.tools.slm.language_eval import score

    conditions = trace["conditions"]
    rows = []
    by_panel = {}
    runtime = {}
    for tag, log in conditions.items():
        votes = log["values"]
        arm, seed = (
            ("A", 0) if tag == "A" else (tag.rsplit("-", 1)[0], int(tag.split("-")[-1]))
        )
        expected = list(range(len(items)))
        if arm.startswith("stage"):
            expected = [
                i for i, r in enumerate(items) if r["skill"] in c.SKILLS[: int(arm[-1])]
            ]
        if arm.startswith("F-"):
            expected = [i for i, r in enumerate(items) if r["skill"] == "reading"]
        c.require([x[0] for x in votes] == expected, "missing or repeated question")
        if seed:
            root = arm.removeprefix("time-")
            root = root if root in c.TRAIN else "D"
            fit = meta["fits"][attach(root, seed)]
            saved = fit["equal_time"] if arm.startswith("time-") else fit["final"]
            if arm.startswith("stage"):
                saved = fit["checkpoints"][int(arm[-1]) * c.STEPS // c.STRIDE - 1]
            c.require(log["state"] == saved["state"], "wrong checkpoint")
        elapsed = log["model_ns"]
        runtime[tag] = {
            "items": len(votes),
            "model_examples": len(votes) if seed else 0,
            "judgment_batches": log["batches"],
            "judge_ns": elapsed,
            "prepare_ns_shared": log["prepare_ns"],
            "input_bytes": sum(x[4] for x in votes),
            "attended_words": sum(x[5] for x in votes),
        }
        groups = collections.defaultdict(list)
        for x in votes:
            groups[c.data_key(items[x[0]])].append(x)
        for panel, sample in groups.items():
            skill, lang = panel
            labels = [items[x[0]]["y"] for x in sample]
            pred = [x[1] for x in sample]
            confidence = [x[2] if seed else 1 for x in sample]
            stats = score(
                labels, pred, confidence, classes=3 if skill == "reading" else 2
            )
            if not seed:
                stats["ece"] = None
            volume = sum(x[4] for x in sample)
            bpb = (
                sum(x[3] for x in sample) / volume
                if all(x[3] is not None for x in sample)
                else None
            )
            # Re-evaluate support against what was actually shown. A missing
            # passage cannot justify a definite answer, even a lucky one.
            missing = unsupported = 0
            if skill == "reading":
                for x in sample:
                    item = items[x[0]]
                    if arm.startswith("F-"):
                        context = trace["evidence"][item["family"]][arm]
                        absent = item["subject"] not in context
                    else:
                        absent = item["y"] == 2
                    missing += absent
                    unsupported += absent and x[1] != 2
            rows.append(
                {
                    "arm": arm,
                    "seed": seed,
                    "skill": skill,
                    "panel": lang,
                    **stats,
                    "bytes": volume,
                    "bits_per_byte": bpb,
                    "missing_evidence": missing,
                    "unsupported_shown": unsupported,
                }
            )
            by_panel[panel, tag] = {
                items[x[0]]["family"]: int(x[1] == items[x[0]]["y"]) for x in sample
            }
    return rows, by_panel, runtime


def compare(by_panel, panel, a, b):
    from database.tools.slm.language_eval import paired_interval

    families = sorted(by_panel[panel, "A"])
    delta = [
        fmean(
            by_panel[panel, attach(a, s)][key] - by_panel[panel, attach(b, s)][key]
            for s in c.SEEDS
        )
        for key in families
    ]
    return {
        "skill": panel[0],
        "panel": panel[1],
        "left": a,
        "right": b,
        **paired_interval(families, delta, draws=c.PLAN["draws"]),
    }


def retention(rows):
    from database.tools.slm.language_eval import course_gate

    scores = {(x["skill"], x["panel"], x["arm"], x["seed"]): x for x in rows}
    result = []
    for stage in range(1, 5):
        tag = f"stage{stage}" if stage < 4 else "D"
        for seed in c.SEEDS:
            losses = []
            for skill, lang in c.PANELS:
                initial = 1 + c.SKILLS.index(skill)
                if initial < stage:
                    before = scores[skill, lang, f"stage{initial}", seed]
                    now = scores[skill, lang, tag, seed]
                    losses.append((before["correct"] - now["correct"]) / now["n"])
            result.append(
                {"stage": stage, "seed": seed, "worst_drop": max([0, *losses])}
            )
    for x in rows:
        if x["arm"] == "D":
            drop = max(v["worst_drop"] for v in result if v["seed"] == x["seed"])
            x["gate"] = course_gate(x, families=x["n"], prior_loss=drop)
    return result


def table(path, rows):
    with path.open("w", encoding="utf-8", newline="") as f:
        out = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        out.writeheader()
        out.writerows(rows)


def report(items, trace, meta, out):
    rows, by_panel, runtime = aggregate(items, trace, meta)
    drops = retention(rows)
    held = trace["split"] == "test"
    panels = []
    intervals = []
    for panel in c.PANELS:
        skill, lang = panel
        stats = [r for r in rows if (r["skill"], r["panel"]) == panel]
        row = {"skill": skill, "panel": lang, "n": stats[0]["n"]}
        choices = ["A", "B", "C", "D", "E", "E-no0", "E-no1"]
        if skill == "reading":
            choices.extend(["F-empty", "F-oracle", "F-live", "F-wrong"])
        for arm in c.CONDITIONS + ("A",):
            subset = [v for v in stats if v["arm"] == arm]
            row[arm] = round(fmean(v["accuracy"] for v in subset), 7) if subset else ""
        row["D_each_seed"] = " / ".join(
            str(v["correct"]) for v in stats if v["arm"] == "D"
        )
        row["gate"] = all(v["gate"] for v in stats if v["arm"] == "D")
        panels.append(row)
        if held:
            for arm in choices:
                if arm != "D":
                    intervals.append(compare(by_panel, panel, "D", arm))
            if skill == "reading":
                intervals.extend(
                    compare(by_panel, panel, a, b)
                    for a, b in [
                        ("F-oracle", "F-empty"),
                        ("F-live", "F-oracle"),
                        ("F-live", "F-wrong"),
                    ]
                )
    proof = trace["evidence"]
    live = {
        "n": len(proof),
        "matching_oracle": sum(p["F-live"] == p["F-oracle"] for p in proof.values()),
        "cited": sum(p["span"] is not None for p in proof.values()),
        **{
            k: sum(p[k] for p in proof.values())
            for k in ("setup_ns", "lookup_ns", "citation_audit_ns")
        },
    }
    out.mkdir(parents=True, exist_ok=True)
    table(out / "panels.csv", panels)
    if held:
        table(out / "paired.csv", intervals)
    table(
        out / "scores.csv",
        [
            {
                **x,
                "confusion": json.dumps(x["confusion"], separators=(",", ":")),
                "gate": x.get("gate", ""),
            }
            for x in rows
        ],
    )
    c.save(
        out / "runtime.json",
        {
            "host": trace["host"],
            "fit_digest": trace["fits"],
            "conditions": runtime,
            "exact_ns": trace["exact_ns"],
            "live": live,
            "retention": drops,
        },
    )
    print(
        trace["split"],
        len(items),
        "items",
        len(rows),
        "scores",
        len(intervals),
        "paired intervals",
        live,
        flush=True,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("fits", type=Path)
    p.add_argument("trace", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--sealed", type=Path)
    args = p.parse_args()
    c.init_paths()
    c.verify_lock()
    meta = c.read(args.fits / "fits.json")
    trace = json.loads(gzip.decompress(args.trace.read_bytes()))
    c.require(
        trace["fits"] == c.sha((args.fits / "fits.json").read_bytes()),
        "wrong fit ledger",
    )
    c.require(trace["split"] == ("test" if args.sealed else "dev"), "wrong split")
    report(c.read_split(trace["split"], args.sealed), trace, meta, args.output)
