"""Check experiment inputs, individual predictions, training traces and checkpoint contents."""

import argparse
import json
from hashlib import sha256
from math import isclose, isfinite
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCRIPTS = ("Hebr", "Arab", "Syrc")
SEEDS = (101, 202, 303)
ARMS = ("off", "shuffled", "true")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_bytes())


def digest(value):
    return sha256(
        json.dumps(
            value, allow_nan=False, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()


def inventory(root):
    return {
        p.relative_to(root).as_posix(): {
            "bytes": p.stat().st_size,
            "sha256": sha256(p.read_bytes()).hexdigest(),
        }
        for p in sorted(root.rglob("*"))
        if p.is_file()
        and p != root / "manifest.json"
        and not {"__pycache__", ".ruff_cache"}.intersection(p.relative_to(root).parts)
    }


def tensor_digest(path):
    """Recompute BCIR's named tensor digest without loading PyTorch or pickle."""
    raw = path.read_bytes()
    end = 8 + int.from_bytes(raw[:8], "little")
    require(8 < end < len(raw), "safetensors header")
    tensors = json.loads(raw[8:end])
    data = memoryview(raw)[end:]
    digest = sha256()
    types = {"F32": (b"torch.float32", 4), "U8": (b"torch.uint8", 1)}
    offset = 0
    for tensor in sorted(tensors.values(), key=lambda t: t["data_offsets"]):
        start, stop = tensor["data_offsets"]
        require(start == offset and start < stop <= len(data), "overlap or gap")
        offset = stop
    require(offset == len(data), "unbound tensor bytes")
    for key, tensor in sorted(tensors.items()):
        name = key.encode()
        dtype, size = types[tensor["dtype"]]
        shape = tensor["shape"]
        digest.update(len(name).to_bytes(4, "little") + name)
        digest.update(len(dtype).to_bytes(2, "little") + dtype)
        digest.update(len(shape).to_bytes(2, "little"))
        for d in shape:
            digest.update(d.to_bytes(8, "little"))
            size *= d
        start, stop = tensor["data_offsets"]
        require(stop - start == size, "wrong tensor extent")
        digest.update(size.to_bytes(8, "little"))
        digest.update(data[start:stop])
    return digest.hexdigest()


def verify_run(folder, data, summary, seed, arm):
    tag = f"{seed}-{arm}-direct"
    run = read(folder / (tag + ".json"))
    pins = data["pins"]
    profile = data["profile"]
    recipe = run["recipe"]
    require(
        recipe["seed"] == seed and recipe["mode"] == arm and recipe["teacher"] is None,
        "wrong arm",
    )
    require(
        all(recipe[k] == pins[k] for k in pins)
        and recipe["generation"] == profile["generation"],
        "input pins",
    )
    require(
        run["midpoint"] == 32
        and recipe["steps"] == len(run["trace"]) == 64
        and summary["resume"] is True,
        "step counts",
    )
    require(
        all(
            isfinite(v)
            for item in run["trace"]
            for v in (item["loss"], item["grad_norm"])
        ),
        "nonfinite fit",
    )
    checkpoint = tensor_digest(folder / (tag + ".safetensors"))
    require(run["model"] == checkpoint == summary["model"], "wrong weights")
    ledger = run.pop("ledger")
    require(digest(ledger) == run.pop("ledger_sha256"), "ledger digest")
    rows = ledger["records"]
    require(
        [r["stage"] for r in rows] == ["data", "tokenizer", "prealign"],
        "training stages",
    )
    require(
        [r["output_sha256"] for r in rows]
        == [profile["generation"], pins["tokenizer"], checkpoint],
        "lineage",
    )
    require(
        [r["parent_sha256"] for r in rows]
        == [[], [profile["generation"]], [pins["tokenizer"]]],
        "parents",
    )
    require(
        [r["report_sha256"] for r in rows]
        == [profile["records"], pins["targets"], digest(run)],
        "ledger reports",
    )
    held = run["held"]
    targets = data["pairs"][data["train_count"] :]
    correct = sum(
        p["route"] == v for p, v in zip(targets, held["route_predictions"], strict=True)
    )
    require(
        correct == held["route_correct"] == summary["correct"]
        and summary["n"] == len(targets),
        "held predictions",
    )
    require(
        held["record_total"] == summary["record_total"] == 10 * len(targets)
        and 0
        <= held["record_correct"]
        == summary["record_correct"]
        <= held["record_total"],
        "field counts",
    )
    for i in range(3):
        mae = sum(
            abs(p["distances"][i] - v[i])
            for p, v in zip(targets, held["distances"], strict=True)
        ) / len(targets)
        require(
            isclose(mae, summary["mae"][i], abs_tol=1e-6)
            and summary["mae"][i] == held["mean_absolute_error"][i],
            "distance error",
        )


def verify(root):
    results = read(root / "summary.json")
    runs = {(v["script"], v["run"]): v for v in results}
    require(len(runs) == len(results) == 27, "run inventory")
    for script in SCRIPTS:
        folder = root / script
        data = read(folder / "targets.json")
        n = data["train_count"]
        pairs = data["pairs"]
        require(
            n == 80 and len(pairs) == 104 and digest(pairs) == data["pins"]["targets"],
            "target pin",
        )
        require([p["route"] for p in pairs] == [1, 1, 0, 0] * 26, "target balance")
        fit, held = (
            {str(i) for p in part for i in p["ids"]} for part in (pairs[:n], pairs[n:])
        )
        require(
            not fit & held
            and fit | held == set(data["scalars"])
            and len(set(data["scalars"].values())) == len(fit | held),
            "scalar leakage",
        )
        for arm in ARMS:
            correct = 0
            for seed in SEEDS:
                row = runs[script, f"{seed}-{arm}-direct"]
                verify_run(folder, data, row, seed, arm)
                correct += row["correct"]
            print(script, arm, correct, "/ 72")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--replay",
        type=Path,
        help="fresh rtl_prealign.py output on the same CPU software stack",
    )
    args = parser.parse_args()
    entries = read(ROOT / "manifest.json")["files"]
    require(entries and inventory(ROOT) == entries, "file integrity")
    control = read(ROOT / "control.json")
    latin = read(ROOT / "latin-101-true-direct.json")
    require(
        control["original_equals_revised"] is True
        and control["original_local_model"]
        == control["revised_local_model"]
        == latin["model"]
        and latin["held"]["route_correct"] == 128,
        "Latin control regression",
    )
    prior = ROOT.parent / "bcir-offline-rag-slm67/prealign/101-true-direct.json"
    if prior.is_file():
        original = read(prior)
        delta = max(
            abs(x - y)
            for a, b in zip(
                latin["held"]["distances"], original["held"]["distances"], strict=True
            )
            for x, y in zip(a, b, strict=True)
        )
        require(
            control["prior_archive_model"] == original["model"]
            and latin["recipe"] == original["recipe"]
            and delta == control["max_distance_difference"],
            "unmatched archived control",
        )
    verify(ROOT / "results")
    if args.replay:
        require(
            inventory(ROOT / "results") == inventory(args.replay),
            "training replay drift",
        )
        print("Training replay matched every byte")
    print(f"Verified {len(entries)} file digests and all 27 training runs")
