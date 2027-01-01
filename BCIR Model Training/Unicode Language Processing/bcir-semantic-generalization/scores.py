"""Paired outcomes. Public releases contain aggregates and commitments only."""

import argparse
import collections
import csv
import gzip
import json
from pathlib import Path

import lab
import ledger
from database.tools.slm.grounding import qualifies
from database.tools.slm.language_eval import paired_interval, score
from lab import SEEDS, c

ARMS = ("frozen", "slots", "text")
SKILLS = ("temporal", "prose")


def table(path, rows):
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def panel(rows, seed, arm, verified):
    j = SEEDS.index(seed)
    gold = [r["gold"] for r in rows]
    pred = [r[arm][int(verified)][j] for r in rows]
    conf = [r[arm][2][j] for r in rows]
    m = score(gold, pred, conf, classes=3)
    # A veto does not have a model probability.
    if verified:
        del m["ece"]
    mat = m["confusion"]
    return dict(
        profile=rows[0]["profile"],
        skill=rows[0]["skill"],
        arm=arm,
        seed=seed,
        verified=verified,
        families=len({r["family"] for r in rows}),
        **m,
        answerable_refusal=mat[0][2] + mat[1][2],
        yes_recall=mat[1][1] / sum(mat[1]),
        no_recall=mat[0][0] / sum(mat[0]),
        null_recall=mat[2][2] / sum(mat[2]),
        empty_definite=sum(r["empty"][j] != 2 for r in rows),
    )


def diagnostics(rows):
    result = []
    for key, group in itertools_groups(rows, ("profile", "kind")):
        for arm in ARMS:
            result.append(
                dict(
                    profile=key[0],
                    kind=key[1],
                    arm=arm,
                    questions=len(group),
                    legacy_parsed=sum(r["legacy"] for r in group),
                    missing=sum(r["extract"] == "missing" for r in group),
                    wrong=sum(r["extract"] == "wrong" for r in group),
                    refused_by_proof=sum(r[arm][3] is None or r[arm][3][-1] == 2 for r in group),
                    correct=sum(y == r["gold"] for r in group for y in r[arm][1]),
                    abstained=sum(y == 2 for r in group for y in r[arm][1]),
                    unsupported=sum(y != 2 and r["gold"] == 2 for r in group for y in r[arm][1]),
                )
            )
    return result


def itertools_groups(rows, keys):
    groups = collections.defaultdict(list)
    for r in rows:
        groups[tuple(r[k] for k in keys)].append(r)
    return sorted(groups.items())


def paired(rows):
    result = []
    for (skill,), group in itertools_groups(rows, ("skill",)):
        for a, b in (("slots", "frozen"), ("text", "frozen"), ("text", "slots")):

            def success(r, arm):
                return sum(y == r["gold"] for y in r[arm][1]) / len(SEEDS)

            families = [r["family"] for r in group]
            effects = [success(r, a) - success(r, b) for r in group]
            result.append(dict(skill=skill, left=a, right=b, **paired_interval(families, effects)))
    return result


def regression(prior):
    losses = {
        seed: max(0, max(x["drop"] for x in prior["panels"] if x["seed"] == seed)) for seed in SEEDS
    }
    exact = all(m["changed"] == 0 for m in prior["panels"]) and all(
        x[k] == 0
        for x in prior["timing"].values()
        for k in ("proposal_mismatch", "proof_mismatch", "slot_mismatch")
    )
    return losses, exact


def gate(m, losses, exact, memory):
    r = memory[m["profile"]]
    seed = m["seed"]
    n = r["n"]
    return (
        qualifies(m, families=m["families"], prior_loss=losses[seed], exact=exact)
        and m["empty_definite"] == 0
        and r["stale_tests"] == 3 * n
        and r["visible_after_revocation"] == r["stale_accepted"] == 0
        and r[f"lost_{seed}"] <= 0.02 * n
        and r[f"revoked_{seed}"] == n
        and all(r[f"{stage}_{seed}"] >= 0.85 * n for stage in ("initial", "retained", "corrected"))
    )


def encode(panels):
    records = []
    for r in panels:
        if r["arm"] == "text" and r["verified"]:
            records.append(
                dict(
                    profile=lab.SCRIPTS.index(r["profile"]),
                    seed=r["seed"],
                    families=r["families"],
                    questions=r["n"],
                    correct=r["correct"],
                    refused=r["abstained"],
                    missing=r["unanswerable"],
                    unsupported=r["unsupported"],
                    panelDigest=bytes.fromhex(c.sha(c.obj(r))),
                )
            )
    c.require(len(records) == len(SEEDS) * len(lab.SCRIPTS) * len(SKILLS), "incomplete ledger")
    return ledger.round_trip(ledger.schema()["Ledger"], records)


def summarize(folder, trace):
    meta = c.read(folder / "transfer.json")
    c.require(meta["trace"] == lab.sha(trace), "wrong transfer trace")
    with gzip.open(trace) as f:
        rows = [json.loads(line) for line in f]
    baseline = lab.ROOT / "test" if folder.name == "corrected" else folder
    prior = c.read(baseline / "regression.json")
    memory = c.read(baseline / "memory.json")
    losses, exact = regression(prior)
    panels = []
    for _, group in itertools_groups(rows, ("profile", "skill")):
        for seed in SEEDS:
            for arm in ARMS:
                for verified in (False, True):
                    m = panel(group, seed, arm, verified)
                    panels.append(dict(m, gate=gate(m, losses, exact, memory)))
    table(folder / "diagnostics.csv", diagnostics(rows))
    table(folder / "paired.csv", paired(rows))
    table(
        folder / "panels.csv",
        [{k: v for k, v in m.items() if k != "confusion" and k != "ece"} for m in panels],
    )
    c.save(folder / "scores.json", panels)
    (folder / "verified.der").write_bytes(encode(panels))
    print("regression parity", exact, "loss", losses)
    for skill in SKILLS:
        for arm in ARMS:
            ms = [m for m in panels if m["arm"] == arm and m["skill"] == skill and m["verified"]]
            print(
                skill,
                arm,
                *(
                    sum(m[k] for m in ms)
                    for k in ("n", "correct", "abstained", "unsupported", "gate")
                ),
            )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("folder", type=Path)
    ap.add_argument("trace", type=Path)
    args = ap.parse_args()
    summarize(args.folder, args.trace)
