"""Portable audit of the two follow-up runs, including every recorded affinity mask."""

import argparse
import json
import random
import sys
from hashlib import sha256
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(Path.cwd()), str(HERE)]
from affinity import ARMS, INDEX, ROUNDS, STEPS, need, pair, select, profile_streams


def check(key):
    doc = json.loads((HERE / f"affinity-{key}.json").read_bytes())
    parent = (HERE / f"{key}.json").read_bytes()
    archive = json.loads(parent)
    case = archive["cases"][INDEX[key]]
    shape = [2, 64, 96, 2] if key == "877" else [1, 128, 32, 2]
    need(doc["parent"] == sha256(parent).hexdigest(), "parent digest")
    need(doc["shape"] == case["shape"] == shape, "shape")
    need(doc["program"] == case["program"], "arena or program drift")
    need(doc["library_sha256"] == archive["library_sha256"], "binary drift")
    cores = doc["topology"]
    need([c["cpu"] for c in cores] == [0, 1, 2], "guest CPUs")
    need(len({c["socket"] for c in cores}) == 1, "package")
    need(
        [next(cache["shared"] for cache in c["caches"] if cache["level"] == 2) for c in cores]
        == ["0-1", "0-1", "2"],
        "L2 domains",
    )
    need(len(doc["prefix"]) == 9 and len(ARMS) == 4, "prefix")
    for row, old in zip(doc["prefix"], case["prefix"], strict=True):
        need(row == [old["states"]["pack"]] * 4, "historical state")
    need(ROUNDS == {"calibration": 8, "test": 16} and STEPS == 16, "protocol")
    step = 9
    rng = random.Random(4117)
    stages = dict(ROUNDS)
    if key == "877":
        prompts = list(profile_streams().items())
        stages["profiles"] = 24
    else:
        need("profiles" not in doc, "unexpected prompt panel")
    for stage, count in stages.items():
        need(len(doc[stage]) == count, "trial count")
        for i, row in enumerate(doc[stage]):
            if stage == "profiles":
                code, raw = prompts[i]
                need(
                    row["code"] == code and row["digest"] == sha256(raw).hexdigest(),
                    "prompt order or input",
                )
                step += 5
            else:
                step += STEPS + 1
            order = list(ARMS)
            rng.shuffle(order)
            need(row["order"] == order and set(row["runs"]) == set(ARMS), "arm order")
            for j, arm in enumerate(ARMS):
                obs = row["runs"][arm]
                cpus = pair(arm)
                need(obs["pool"] == (i + j) % 4, "trainer rotation")
                need(
                    obs["step"] == step and type(obs["ns"]) is int and obs["ns"] > 0,
                    "duration or step",
                )
                for side in ("before", "after"):
                    need(
                        obs[side] == dict(masks=[[c] for c in cpus], cpus=list(cpus)),
                        "worker observation",
                    )
                need(obs["restored"] == [[0, 1, 2], [0, 1, 2]], "restored affinity")
            for field in ("state", "events"):
                digests = {obs[field] for obs in row["runs"].values()}
                need(
                    len(digests) == 1 and len(bytes.fromhex(digests.pop())) == 32,
                    "different events or weights",
                )
    need(doc["choice"] == select(doc["calibration"]), "development-only choice")
    return doc


def ratio(rows, base, target):
    pairs = [(r["runs"][base]["ns"], r["runs"][target]["ns"]) for r in rows]
    a, b = zip(*pairs, strict=True)
    return f"{median(a) / 1e6:.3f} | {median(b) / 1e6:.3f} | {median(x / y for x, y in pairs):.3f}× | {sum(y < x for x, y in pairs)}/{len(pairs)}"


def tables(results):
    lines = [
        "# Fixed worker placement on the two prior regressions",
        "",
        "Each row compares direct native execution under a matched schedule. The two",
        "worker arrangements are guest CPUs (0, 1) sharing L2 and (0, 2) in distinct",
        "L2 groups. Times exclude one warmup update per observation and cover the",
        "next 16 synthetic updates or four prompt updates. Ratios are medians",
        "of paired observations. The 'wins'",
        "column counts strict wins by the second arm. No guarded policy overhead",
        "is included. Timings across these two experiments cannot be subtracted",
        "from the guarded measurements to infer validity-check overhead.",
        "",
    ]
    for key, doc in results.items():
        b, t, d, _ = doc["shape"]
        lines.extend(
            [
                f"## ABI {6 if key == '877' else 5} with {b} × {t} and width {d}",
                "",
                f"Eight calibration trials selected **{doc['choice']}** before the sixteen test trials.",
                "",
                "| Stage | First arm | Second arm | First ms | Second ms | First / second | Wins |",
                "|---|---|---|---:|---:|---:|---:|",
            ]
        )
        for stage in [*ROUNDS, *(["profiles"] if key == "877" else [])]:
            for a, b in (
                ("shared-pack", "separate-pack"),
                ("shared-resident", "separate-resident"),
                ("shared-pack", "shared-resident"),
                ("separate-pack", "separate-resident"),
                ("shared-pack", "separate-resident"),
            ):
                lines.append(f"| {stage} | {a} | {b} | {ratio(doc[stage], a, b)} |")
        lines.extend(
            [
                "",
                "Held-out pooled median by trainer in milliseconds. Each cell covers four windows.",
                "",
                "| Pool | Shared pack | Shared resident | Separate pack | Separate resident |",
                "|---:|---:|---:|---:|---:|",
            ]
        )
        for pool in range(4):
            values = []
            for arm in ARMS:
                times = [
                    r["runs"][arm]["ns"] for r in doc["test"] if r["runs"][arm]["pool"] == pool
                ]
                need(len(times) == 4, "balanced pool trials")
                values.append(f"{median(times) / 1e6:.3f}")
            lines.append(f"| {pool} | " + " | ".join(values) + " |")
        lines.append("")
        if key == "877":
            lines.extend(
                [
                    "### Resident execution by profile at four updates",
                    "",
                    "| Profile | Shared ms | Separate ms | Shared / separate | Separate wins |",
                    "|---|---:|---:|---:|---:|",
                ]
            )
            for row in doc["profiles"]:
                lines.append(
                    f"| {row['code']} | {ratio([row], 'shared-resident', 'separate-resident')} |"
                )
            lines.append("")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-tables", action="store_true")
    args = parser.parse_args()
    results = {k: check(k) for k in INDEX}
    report = tables(results)
    path = HERE / "AFFINITY.md"
    if args.write_tables:
        path.write_text(report, encoding="utf-8")
    need(path.read_text(encoding="utf-8") == report, "tables")
    print(
        "Verified two ABIs, 288 fixed windows and 3,816 updates including warmups and historical prefixes"
    )


if __name__ == "__main__":
    main()
