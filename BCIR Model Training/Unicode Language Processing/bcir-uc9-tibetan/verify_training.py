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
    "other_letter_correct_of_6",
    "mark_correct_of_6",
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
                "Tibetan",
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
    targets = read(root / "prealign" / "Tibt" / "targets.json")
    profile = targets["profile"]
    require(
        profile["count"] == catalog["rows"] == 6668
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
        and len(fit) == 48
        and len(held) == 14
        and len(set(targets["scalars"].values())) == 62,
        "scalar leakage",
    )

    # Reconstruct the Unicode 17 Tibetan Lo and Mn inventories independently.
    def ordered(points):
        return sorted(points, key=lambda cp: sha256(chr(cp).encode()).digest())

    letters = ordered({0xF00, *range(0xF40, 0xF48), *range(0xF49, 0xF6D), *range(0xF88, 0xF8D)})
    marks = ordered(
        {
            0xF18,
            0xF19,
            0xF35,
            0xF37,
            0xF39,
            *range(0xF71, 0xF7F),
            *range(0xF80, 0xF85),
            0xF86,
            0xF87,
            *range(0xF8D, 0xF98),
            *range(0xF99, 0xFBD),
            0xFC6,
        }
    )
    require(len(letters) == 50 and len(marks) == 74, "Tibetan scalar inventory")
    # Sampling admits only NFC-stable scalars. The 17 canonical
    # exclusions expand under NFC. U+0F77 and U+0F79 remain eligible.
    letters = [c for c in letters if c not in {0xF43, 0xF4D, 0xF52, 0xF57, 0xF5C, 0xF69}]
    marks = [
        c
        for c in marks
        if c not in {0xF73, 0xF75, 0xF76, 0xF78, 0xF81, 0xF93, 0xF9D, 0xFA2, 0xFA7, 0xFAC, 0xFB9}
    ]
    require(len(letters) == 44 and len(marks) == 63, "NFC sample eligibility")
    for split, expected_letters, expected_marks in (
        (pairs[:80], letters[:20], marks[:8]),
        (pairs[80:], letters[20:26], marks[8:10]),
    ):
        bases = [p["ids"][0] for p in split[::4]]
        require(len(bases) == len(set(bases)), "duplicate letter")
        for i, base in enumerate(bases):
            group = split[4 * i : 4 * i + 4]
            a, other, sign, latin = (
                int(targets["scalars"][str(p["ids"][1])][2:], 16) for p in group
            )
            require(
                all(p["ids"][0] == base for p in group)
                and group[0]["ids"][1] == base
                and group[1]["ids"][1] == bases[(i + 1) % len(bases)]
                and a == expected_letters[i]
                and other != a
                and sign == expected_marks[i % len(expected_marks)]
                and (0x61 <= latin <= 0x24F or 0x1E00 <= latin <= 0x1EFF or latin == 0x2184),
                "pair construction",
            )
    return targets


def verify(root, receipt, scalar):
    data = inputs(root, receipt["catalog"], receipt["record_features"], scalar)
    require(data["profile"]["profile"] == scalar.parent.parent.name, "profile tag")
    results = read(root / "prealign" / "summary.json")
    runs = {r["run"]: r for r in results if r["script"] == "Tibt"}
    require(len(runs) == len(results) == 9, "run inventory")
    rows = list(scores(root / "prealign" / "Tibt", data, runs))
    with (root / "scores.csv").open(encoding="utf-8", newline="") as file:
        table = list(csv.reader(file))
    require(table[0] == HEADER and table[1:] == [[str(v) for v in r] for r in rows], "CSV mismatch")
    for mode in ARMS:
        print("Tibetan", mode, sum(row[3] for row in rows if row[2] == mode), "/ 72")
    print("Verified all nine SLM-7 fits, scalar splits, ledgers and tensor digests")
