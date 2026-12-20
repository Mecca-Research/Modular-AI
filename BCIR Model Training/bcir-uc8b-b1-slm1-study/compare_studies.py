"""Post-run comparison with the frozen, separately trained six-arm study."""

import argparse
import hashlib
import json
import statistics
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
PEER_SHA = "56d2d153bf27084e3e59b440452034cc4c9a6050012c9bdc2758b825a822ca27"


def checked_peer(folder):
    raw = (folder / "MANIFEST.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != PEER_SHA:
        raise ValueError(
            "Expected the manifest from Modular-AI 7eb944250eb344d4aa719adbce5783c6d4c08fef"
        )
    manifest = json.loads(raw)
    for item in manifest["files"]:
        data = (folder / item["path"]).read_bytes()
        if len(data) != item["bytes"] or hashlib.sha256(data).hexdigest() != item["sha256"]:
            raise ValueError(item["path"])
    results = folder / "results"
    receipt = json.loads((results / "stage0_uc8b_host_and_corpus.json").read_bytes())[
        "uc8b_receipt"
    ]
    local = json.loads((HERE / "data_manifest.json").read_bytes())
    for key in ("generation", "records"):
        if receipt[key + "_sha256"] != local[key]:
            raise ValueError("Different Unicode " + key)
    for stem, suffix in [
        ("stage1_r0", "recall_and_uc_transfer"),
        ("stage2_r1", "matched_bytes"),
        ("stage3_r2", "scaleup"),
    ]:
        stage = json.loads((results / f"{stem}_{suffix}.json").read_bytes())
        raw = (results / f"{stem}_runs.jsonl").read_bytes().splitlines()
        if [json.loads(row) for row in raw] != stage["runs"]:
            raise ValueError("Raw records differ from " + stem)
        yield stage


def local_train_bytes():
    result = {}
    with np.load(HERE / "data.npz", allow_pickle=False) as data:
        sizes = data["lengths"][data["train"][:, 1:]].sum(axis=1)
        for seed in (101, 202, 303):
            ids = []
            for arm in ("plain", "unicode", "shuffle"):
                log = (HERE / f"{seed}-{arm}" / "steps.jsonl").read_bytes().splitlines()
                ids.append([i for line in log for i in json.loads(line)["windows"]])
            if ids[0] != ids[1] or ids[0] != ids[2]:
                raise ValueError("Unpaired windows")
            result[seed] = int(sizes[ids[0]].sum())
    return result


def compare(stages):
    r0, r1, r2 = stages
    b1 = json.loads((HERE / "summary.json").read_bytes())["final"]
    report = {
        "local_scored_training_bytes": local_train_bytes(),
        "local_unicode_minus_shuffled_bpb": b1["bpb"]["unicode_minus"]["shuffle"],
    }
    for name, stage in (("R0", r0), ("R1", r1), ("R2", r2)):
        arms = sorted({r["arm"] for r in stage["runs"]})
        seeds = stage["config"]["seeds"]
        rows = {(r["arm"], r["seed"]): r for r in stage["runs"]}
        if len(rows) != len(arms) * len(seeds) or len(rows) != len(stage["runs"]):
            raise ValueError("Missing or duplicate pairs")
        summary = {}
        for arm in arms:
            group = [rows[arm, s] for s in seeds]
            if name == "R0":
                summary[arm] = {
                    "recall": statistics.mean(r["recall"]["mean"] for r in group),
                    "property": statistics.mean(
                        r["uc_zeroshot_transfer"]["ucd_property"] for r in group
                    ),
                }
                continue
            d = stage["decode_med5"][arm]
            median = statistics.median(d["trials_f16c_tok_s"])
            if median != d["f16c_tok_s_med"]:
                raise ValueError("Decode median mismatch")
            summary[arm] = {
                "estimated_train_bytes_s": statistics.mean(r["train_raw_bytes_s"] for r in group),
                "f16c_median_tokens_s": median,
                "state_4k_mib": d["state_bytes_4k"] / 2**20,
                "general_bpb": statistics.mean(r["val_general"]["bpb"] for r in group),
                "tech_bpb": statistics.mean(r["val_tech"]["bpb"] for r in group),
            }
            if name == "R2":
                # Only seed 101 enabled --eval-extrap. Seed 202 contains a zero sentinel.
                extrap = rows[arm, 101]["extrap_4x_bpb"]
                if extrap != stage["summary"][arm]["extrap_4x_bpb_s101"] or extrap <= 0:
                    raise ValueError("Missing seed 101 extrapolation")
                summary[arm]["extrap_4x_bpb_seed101"] = extrap
        report[name] = dict(seeds=seeds, arms=summary)
        if name == "R1":
            pairs = {}
            for split in ("general", "tech", "unicode_rich", "diacritic", "homoglyph"):
                a, b = "SLM-UC", "SLM-UC-Shuf"
                for seed in seeds:
                    for k in (
                        "params",
                        "lr",
                        "steps",
                        "tokens",
                        "tokenizer_sha256",
                        "engine_sha256",
                    ):
                        if rows[a, seed][k] != rows[b, seed][k]:
                            raise ValueError("Control mismatch: " + k)
                diffs = [
                    round(rows[a, s]["val_" + split]["bpb"] - rows[b, s]["val_" + split]["bpb"], 6)
                    for s in seeds
                ]
                pairs[split] = dict(paired=diffs, mean=statistics.mean(diffs))
            report["R1_unicode_minus_shuffled_bpb"] = pairs
    return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "peer", type=Path, help="Path to bcir-uc8b-slm-vs-opt-study from Modular-AI PR #243"
    )
    output = compare(checked_peer(cli.parse_args().peer))
    print(json.dumps(output, indent=2, sort_keys=True, allow_nan=False))
