"""Check experiment inputs, individual predictions, training traces and checkpoint contents."""

import csv
import json
from hashlib import sha256
from math import isclose, isfinite


HEADER = [
    "script",
    "seed",
    "features",
    "correct",
    "total",
    "identity_correct_of_6",
    "leading_jamo_correct_of_6",
    "tibetan_correct_of_6",
    "latin_correct_of_6",
    "record_correct",
    "record_total",
    "mae_l1",
    "mae_l2",
    "mae_l3",
    "initial_loss",
    "final_loss",
]
SEEDS = (101, 202, 303)
ARMS = ("off", "shuffled", "true")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_bytes())


def digest(value):
    return sha256(
        json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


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
        recipe["seed"] == seed
        and recipe["mode"] == arm
        and recipe["teacher"] is None
        and recipe["width"] == 32
        and recipe["lr"] == 0.02
        and recipe["weight_decay"] == 0.01,
        "wrong arm",
    )
    require(
        all(recipe[k] == pins[k] for k in pins) and recipe["generation"] == profile["generation"],
        "input pins",
    )
    require(
        run["midpoint"] == 32
        and recipe["steps"] == len(run["trace"]) == 64
        and summary["resume"] is True,
        "step counts",
    )
    require(
        all(isfinite(v) for item in run["trace"] for v in (item["loss"], item["grad_norm"])),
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
        [r["parent_sha256"] for r in rows] == [[], [profile["generation"]], [pins["tokenizer"]]],
        "parents",
    )
    require(
        [r["report_sha256"] for r in rows] == [profile["records"], pins["targets"], digest(run)],
        "ledger reports",
    )
    held = run["held"]
    targets = data["pairs"][data["train_count"] :]
    correct = sum(p["route"] == v for p, v in zip(targets, held["route_predictions"], strict=True))
    require(
        correct == held["route_correct"] == summary["correct"] and summary["n"] == len(targets),
        "held predictions",
    )
    require(
        held["record_total"] == summary["record_total"] == 10 * len(targets)
        and 0 <= held["record_correct"] == summary["record_correct"] <= held["record_total"],
        "field counts",
    )
    for i in range(3):
        mae = sum(
            abs(p["distances"][i] - v[i]) for p, v in zip(targets, held["distances"], strict=True)
        ) / len(targets)
        require(
            isclose(mae, summary["mae"][i], abs_tol=1e-6)
            and summary["mae"][i] == held["mean_absolute_error"][i],
            "distance error",
        )

    return run


def scores(folder, targets, runs):
    """Recompute the CSV from the individual predictions, one row per fit."""
    for seed in SEEDS:
        for arm in ARMS:
            summary = runs[f"{seed}-{arm}-direct"]
            run = verify_run(folder, targets, summary, seed, arm)
            held = run["held"]
            correct = [
                pair["route"] == got
                for pair, got in zip(targets["pairs"][80:], held["route_predictions"], strict=True)
            ]
            yield [
                "Hangul",
                seed,
                arm,
                sum(correct),
                len(correct),
                *(sum(correct[i::4]) for i in range(4)),
                held["record_correct"],
                held["record_total"],
                *held["mean_absolute_error"],
                run["trace"][0]["loss"],
                run["trace"][-1]["loss"],
            ]


def inputs(root, catalog, features, scalar):
    targets = read(root / "prealign" / "Hang" / "targets.json")
    profile = targets["profile"]
    require(
        profile["count"] == catalog["rows"] == 18291
        and profile["generation"] == catalog["generation"]
        and profile["records"] == catalog["records"]
        and features["tables"]["primary"] == targets["pins"]["primary"]
        and features["tokenizer"]
        == targets["pins"]["tokenizer"]
        == sha256(scalar.read_bytes()).hexdigest(),
        "retrieval and training feature bindings",
    )
    # Rebuild the scalar byte strings independently from the token merges.
    table = {i + 4: bytes([i]) for i in range(256)}
    for left, right, token in read(scalar)["merges"]:
        require(token == len(table) + 4, "nonconsecutive merge")
        table[token] = table[left] + table[right]
    for key, value in targets["scalars"].items():
        require(table[int(key)] == chr(int(value[2:], 16)).encode(), "scalar ID disagreement")
    pairs = targets["pairs"]
    require(
        targets["train_count"] == 80
        and len(pairs) == 104
        and digest(pairs) == targets["pins"]["targets"],
        "target pin",
    )
    require([p["route"] for p in pairs] == [1, 1, 0, 0] * 26, "target balance")
    fit, held = ({str(i) for p in part for i in p["ids"]} for part in (pairs[:80], pairs[80:]))
    require(
        not fit & held
        and fit | held == set(targets["scalars"])
        and len(fit) == 74
        and len(held) == 23
        and len(set(targets["scalars"].values())) == 97,
        "scalar leakage",
    )

    # Reconstruct the onset holdout without consulting the training code.
    def ordered(points):
        return sorted(points, key=lambda cp: sha256(chr(cp).encode()).digest())

    initials = ordered(range(0x1100, 0x1113))
    tibetan = ordered(
        {0xF00, *range(0xF40, 0xF48), *range(0xF49, 0xF6D), *range(0xF88, 0xF8D)}
        - {0xF43, 0xF4D, 0xF52, 0xF57, 0xF5C, 0xF69}
    )

    def point(index):
        return int(targets["scalars"][str(index)][2:], 16)

    for start, count, leads in ((0, 20, initials[:14]), (20, 6, initials[14:])):
        for i in range(count):
            pos = (start + i) * 4
            group = pairs[pos : pos + 4]
            base = point(group[0]["ids"][0])
            lead, r = divmod(base - 0xAC00, 588)
            vowel, tail = divmod(r, 28)
            a, other, neg, latin = [point(pair["ids"][1]) for pair in group]
            require(
                all(point(pair["ids"][0]) == base for pair in group)
                and a == base
                and 0x1100 + lead == other == leads[i % len(leads)]
                and vowel == i * 5 % 21
                and tail == (0 if not i % 2 else 1 + i * 11 % 27)
                and neg == tibetan[start + i]
                and (0x61 <= latin <= 0x24F or 0x1E00 <= latin <= 0x1EFF or latin == 0x2184),
                "onset separation, LV/LVT coverage or distractor drift",
            )
    return targets


def verify(root, receipt, scalar):
    data = inputs(root, receipt["catalog"], receipt["record_features"], scalar)
    require(data["profile"]["profile"] == scalar.parent.parent.name, "profile tag")
    results = read(root / "prealign" / "summary.json")
    runs = {r["run"]: r for r in results if r["script"] == "Hang"}
    require(len(runs) == len(results) == 9, "run inventory")
    rows = list(scores(root / "prealign" / "Hang", data, runs))
    with (root / "scores.csv").open(encoding="utf-8", newline="") as file:
        table = list(csv.reader(file))
    require(table[0] == HEADER and table[1:] == [[str(v) for v in r] for r in rows], "CSV mismatch")
    for mode in ARMS:
        print("Hangul", mode, sum(row[3] for row in rows if row[2] == mode), "/ 72")
    print("Verified all nine SLM-7 fits, scalar splits, ledgers and tensor digests")
