"""Check the revised #243 artifact and emit the measured R0/R1/R2 means."""

import argparse
import hashlib
import json
import math
import statistics
from pathlib import Path

MANIFEST = "3c6f7613cdb6e60edef73e5236f8df70f3ab65935b00d8381e49596e9af5d052"
SPLITS = ("general", "tech", "unicode_rich", "diacritic", "homoglyph")


def require(ok, name):
    if not ok:
        raise ValueError(name)


def check(peer):
    data = (peer / "MANIFEST.json").read_bytes()
    require(hashlib.sha256(data).hexdigest() == MANIFEST, "require Modular-AI edd26522")
    files = json.loads(data)["files"]
    for p in files:
        content = (peer / p["path"]).read_bytes()
        require(
            len(content) == p["bytes"]
            and hashlib.sha256(content).hexdigest() == p["sha256"],
            p["path"],
        )
    results = peer / "results"
    out = {"verified_files": len(files), "log_rows": 0, "decode_record_digests": 0}
    for stage, count in enumerate((18, 21, 6), 1):
        mr = json.loads(next(results.glob(f"stage{stage}_*.json")).read_bytes())
        rows = list(
            map(
                json.loads,
                next(results.glob(f"stage{stage}_*.jsonl")).read_bytes().splitlines(),
            )
        )
        fixed = mr.get("fixed_lr_tokenizer_ablation", {})
        require(
            rows == mr["runs"] + fixed.get("runs", []) and len(rows) == count,
            "run inventory",
        )
        require(all(r["engine_sha256"] == mr["engine_sha256"] for r in rows), "engine")
        require(
            all(
                r["config_fingerprint"] == mr["config_fingerprint"] for r in mr["runs"]
            ),
            "fingerprint",
        )
        seeds = mr["config"]["seeds"]
        out["log_rows"] += len(rows)
        table = {}
        for arm, stats in mr["summary"].items():
            group = [r for r in mr["runs"] if r["arm"] == arm]
            require(sorted(r["seed"] for r in group) == seeds, "missing seed")
            table[arm] = {}
            if stage == 1:
                require(mr["config"]["zeroshot_layers"] == 4, "partial transfer cycle")
                for name in ("recall", "uc_zeroshot_transfer"):
                    table[arm][name] = {}
                    for key, value in stats[name].items():
                        mean = statistics.mean(r[name][key] for r in group)
                        require(
                            abs(mean - value["mean"]) < 0.000050001, "transfer mean"
                        )
                        table[arm][name][key] = mean
                continue
            require(
                all(not r["health"]["nan_inf"] for r in group), "nonfinite training"
            )
            for name in SPLITS:
                vals = [r["val_" + name]["bpb"] for r in group]
                mean = statistics.mean(vals)
                require(all(math.isfinite(v) and v > 0 for v in vals), "BPB")
                require(
                    abs(mean - stats["val_" + name + "_bpb"]["mean"]) < 0.000050001,
                    "BPB mean",
                )
                table[arm][name] = mean
            fit = next(r for r in group if r["seed"] == 101)["checkpoint_sha256"]
            require(
                len(fit) == 64 and fit == mr["decode_med5"][arm]["checkpoint_sha256"],
                "decode provenance",
            )
            out["decode_record_digests"] += 1
        if fixed:
            runs = fixed["runs"]
            require(sorted(r["seed"] for r in runs) == seeds, "LR seeds")
            require(
                all(
                    r["lr"] == fixed["matched_lr"]
                    for r in rows
                    if r["arm"] == "OPT-B1" or r in runs
                ),
                "LR",
            )
            table["v2_control_fixed_lr"] = {}
            for name in SPLITS:
                key = "val_" + name
                mean = statistics.mean(r[key]["bpb"] for r in runs)
                require(
                    abs(mean - fixed["slm_v2_nofeat_summary"][key]["mean"])
                    < 0.000050001,
                    "fixed LR mean",
                )
                table["v2_control_fixed_lr"][name] = mean
        out["R" + str(stage - 1)] = table
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("peer", type=Path)
    print(json.dumps(check(parser.parse_args().peer), sort_keys=True, indent=2))
