"""Check per-task answers vs the #243 reference, state accounting and prediction collapse."""

import argparse
import csv
import hashlib
import json
import statistics
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
MANIFEST = "56d2d153bf27084e3e59b440452034cc4c9a6050012c9bdc2758b825a822ca27"
TASKS = ("kv_single", "kv_4pair", "value_swap", "mqar_8")


def check(peer):
    manifest = (peer / "MANIFEST.json").read_bytes()
    if hashlib.sha256(manifest).hexdigest() != MANIFEST:
        raise ValueError("use Modular-AI 7eb94425")
    path = "results/stage1_r0_runs.jsonl"
    data = (peer / path).read_bytes()
    pins = {f["path"]: f["sha256"] for f in json.loads(manifest)["files"]}
    if hashlib.sha256(data).hexdigest() != pins[path]:
        raise ValueError("wrong R0 records")
    archived = {(r["seed"], r["arm"]): r for r in map(json.loads, data.splitlines())}
    table = json.loads((HERE / "summary.json").read_bytes())
    for arm, record in table.items():
        for r in record["runs"]:
            seed = r["seed"]
            folder = HERE / f"{seed}-{arm}"
            raw = json.loads((folder / "run.json").read_bytes())
            d = raw["width"]
            # After the heads are split, hd=32, Hkv=H/2 and latent width=d/2.
            size = {"D": (32 + 4) * d * 4, "Q": 4096 * d * 4, "M": 4096 * (d // 2) * 4}
            if (
                sum(size[k] for k in raw["mixers"]) != r["mixer_state_4k"]
                or r["history_4k"] != 4096 * 9
            ):
                raise ValueError("unexpected decoder state")
            preds = list(map(json.loads, (folder / "predictions.jsonl").read_bytes().splitlines()))
            counts = Counter(x["prediction"] for x in preds)
            if any(not (69 <= x["target"] <= 84 and 0 <= x["prediction"] < 256) for x in preds):
                raise ValueError("invalid value ID")
            scores = {}
            for t, task in enumerate(TASKS):
                group = [x for x in preds if x["task"] == t]
                if len(group) != (384 if t == 3 else 96):
                    raise ValueError("query count")
                scores[task] = sum(x["prediction"] == x["target"] for x in group) / len(group)
            scores["macro"] = statistics.mean(scores.values())
            if any(r[k] != v for k, v in scores.items()):
                raise ValueError("aggregate")
            ref = {"B1-4x128": "OPT-B1", "H1-4x128": "OPT-H1"}.get(arm)
            diffs = []
            if ref:
                reference = archived[seed, ref]
                if reference["params"] != r["params"] or reference["ff"] != r["ff"]:
                    raise ValueError("capacity")
                diffs = [
                    abs(reference["recall"]["mean" if k == "macro" else k] - v)
                    for k, v in scores.items()
                ]
            top, n = counts.most_common()[0]
            yield dict(
                arm=arm,
                seed=seed,
                **scores,
                unique_predictions=len(counts),
                modal_id=top,
                modal_count=n,
                training_parameters=r["params"],
                state_bytes=r["mixer_state_4k"] + r["history_4k"],
                state_ratio=record["compression_with_history"],
                reference_within_rounding=all(x <= 0.000050001 for x in diffs) if ref else "",
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("peer", type=Path)
    rows = list(check(parser.parse_args().peer))
    with (HERE / "by_seed.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    print(
        "Reference rows within rounding:",
        sum(r["reference_within_rounding"] is True for r in rows),
        "/ 6",
    )
    print("Single-ID runs:", sum(r["unique_predictions"] == 1 for r in rows))
