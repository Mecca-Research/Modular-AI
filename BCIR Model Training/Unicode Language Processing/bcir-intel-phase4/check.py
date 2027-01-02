"""Replay integrity and numerical checks without NumPy, oneAPI or a corpus checkout."""

import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys
from statistics import median

HERE = Path(__file__).resolve().parent
P3 = HERE.parent / "bcir-intel-phase3"
SEEDS = (101, 202, 303)
NATIVE = ("phase3", "gcc", "icx")
TRAIN = (*NATIVE, "onednn", "onemkl", "rawmkl")
INFER = (*TRAIN, "openvino")
STAGES = ("dx", "dw", "vocabulary", "vocabulary_dx", "vocabulary_dw", "residual")


def need(ok, label):
    if not ok:
        raise ValueError(label)


def read(p):
    return json.loads(p.read_bytes())


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def inventory():
    c = Path("runtime/c")
    units = [
        *Path("database/tools/intel_driver").rglob("*.py"),
        *c.glob("bcir_intel_*.[ch]"),
        c / "bcir_tensor.c",
        c / "bcir_asm_avx2.c",
        c / "bcir_decoder_train.c",
        Path("runtime/manifest.json"),
    ]
    return dict(
        parent=sha(P3 / "manifest.json"),
        toolkit={f.as_posix(): sha(f) for f in units},
        files={
            f.relative_to(HERE).as_posix(): sha(f)
            for f in HERE.rglob("*")
            if f.is_file()
            and "__pycache__" not in f.parts
            and ".ruff_cache" not in f.parts
            and f != HERE / "manifest.json"
        },
    )


def weights():
    meta = read(HERE / "weights.json")
    extra = read(HERE / "haswell/weights.json")
    need(
        len(meta) == 37
        and set(extra)
        == {
            f"haswell/{arm}-{seed}" for arm in ("p3_905", "p4_905", "p4_original") for seed in SEEDS
        },
        "checkpoint tags",
    )
    meta.update(extra)
    repo = HERE.parents[2]
    paths = {v["path"]: v["blob"] for v in meta.values()}
    tree = subprocess.check_output(
        ["git", "-C", repo, "ls-tree", "-rz", "--full-tree", "HEAD", "--", *paths]
    )
    blobs = {}
    for rec in tree.decode().split("\0"):
        if rec:
            fields, name = rec.split("\t")
            blobs[name] = fields.split()[2]
    need(blobs == paths and len(meta) == 46, "checkpoint inventory")
    for tag, v in meta.items():
        r = read(HERE / (tag + ".json"))
        need(r["sha256"] == v["sha256"] and r["bytes"] == v["bytes"], tag)
        file = repo / v["path"]
        if file.exists():
            need(file.stat().st_size == v["bytes"] and sha(file) == v["sha256"], "checkpoint bytes")
    return meta


def continuous():
    for seed in SEEDS:
        rows = []
        for arm in ("stable", "control"):
            tag = f"norm-{seed}-{arm}.json"
            row = read(HERE / "longer" / tag)
            old = read(P3 / "matched" / tag)
            for k in ("loss", "norm"):
                need(
                    row[k][:240] == old[k]
                    and len(row[k]) == 360
                    and all(map(math.isfinite, row[k])),
                    tag,
                )
            need(row["prefix"] == old["sha256"] and row["arm"] == arm and row["seed"] == seed, tag)
            need(row["step120"] == old["step120"] and row["step240"] == old["step240"], "scores")
            need(
                len(row["ns"]) == 360
                and min(row["ns"]) > 0
                and set(row["step360"]) == {"dev", "test_bcir", "test_gpt"},
                "long trajectory",
            )
            rows.append(row)
        a, b = rows
        need(a["windows"] == b["windows"] and a["events"] == b["events"], "unpaired windows")
        first = min(a["events"], default=361)
        need(
            a["loss"][:first] == b["loss"][:first]
            and a["norm"][: first - 1] == b["norm"][: first - 1],
            "pre-event disagreement",
        )
        if not a["events"]:
            need(a["sha256"] == b["sha256"], "no-event control")


def calibration():
    sys.path.insert(0, str(Path.cwd()))
    from database.tools.intel_driver.phase4.tiles import Variant

    plan = read(HERE / "calibration.json")
    ref = read(P3 / "native/calibration.json")
    for i in range(10):
        block = [r for r in plan["rows"] if r["rep"] == i]
        need(Counter(r["key"] for r in block) == Counter(plan["plans"].keys()), "development grid")
        for row in block:
            need(row["ns"] > 0 and all(v > 0 for v in row["stages"].values()), "stage sample")
    for compiler in ("gcc", "icx"):
        base = plan["binaries"][plan["plans"][compiler][0]]
        need([base["compiler"], base["binary"]] == ref["compilers"][compiler], "baseline compiler")
        series = {
            key: [r["ns"] for r in plan["rows"] if r["key"] == key and r["rep"]]
            for key in plan["plans"]
            if key.startswith(compiler)
        }
        control = series.pop(compiler)
        eligible = []
        for k, t in series.items():
            label, _, route = plan["plans"][k]
            variant = Variant(**plan["binaries"][label]["variant"])
            need(
                set(route) == set(STAGES)
                and all(variant.pressure(z) >= 0 for z in route.values() if z),
                "budget",
            )
            if (
                median(t) < 0.97 * median(control)
                and sum(x < y for x, y in zip(t, control, strict=True)) >= 7
            ):
                eligible.append(k)
        trial = plan["experiment"][compiler]
        need(
            trial["admissible"] == bool(eligible)
            and trial["key"] in (eligible or series)
            and median(series[trial["key"]])
            == min(median(series[k]) for k in (eligible or series)),
            "selection",
        )
        need(
            [trial["path"], trial["tier"], trial["route"]] == plan["plans"][trial["key"]]
            and trial["binary"] == plan["binaries"][trial["path"]]["binary"],
            "selected artifact",
        )
    return plan


def training(plan):
    scope = set()
    profiles = set(read(HERE / "inference/reference.json")["keys"][:24])
    jobs = read(HERE / "order.json")
    need(
        sorted(map(tuple, jobs)) == sorted((a, str(k)) for a in TRAIN for k in (*SEEDS, "adapt")),
        "run schedule",
    )
    for key in (*SEEDS, "adapt"):
        control = read(HERE / f"training/phase3-{key}.json")
        if key != "adapt":
            old = read(P3 / f"native/phase3-{key}.json")
            for f in ("windows", "loss", "gradient", "eval", "sha256"):
                need(control[f] == old[f], "historical " + f)
        for arm in TRAIN:
            r = read(HERE / f"training/{arm}-{key}.json")
            scope.add(r["identity"])
            need(
                r["arm"] == arm
                and r["seed"] == (101 if key == "adapt" else key)
                and r["batch"] == (1 if key == "adapt" else 8),
                "run identity",
            )
            for f in ("windows", "initial", "parameters", "profiles"):
                need(r[f] == control[f], "matched " + f)
            if key == "adapt":
                need(
                    all(set(r["profiles"][j : j + 24]) == profiles for j in range(0, 120, 24)),
                    "adaptation balance",
                )
            need(
                len(profiles) == 24
                and set(r["scripts"]) == profiles
                and sum(z["tokens"] for z in r["scripts"].values()) == 3038,
                "profile scores",
            )
            for f in ("elapsed_ns", "optimizer_ns", "gradient", "loss"):
                need(
                    len(r[f]) == 120 and all(math.isfinite(v) and v > 0 for v in r[f]),
                    "training samples " + f,
                )
            if arm in NATIVE:
                for f in ("loss", "gradient", "scripts", "sha256", "eval"):
                    need(r[f] == control[f], "native trajectory " + f)
                if arm != "phase3":
                    trial = plan["experiment"][arm]
                    need(
                        r["binary"] == trial["binary"] and r["route"] == trial["route"],
                        "wrong training variant",
                    )
                need(r["calls"] == read(P3 / "native/phase3-101.json")["calls"], "update stages")
            else:
                v = r["vendor"]
                need(all(v[s] == 5160 for s in ("forward", "dx", "dw")), "training coverage")
                if arm == "onemkl":
                    need(v["packs"] == 10320 and v["reuses"] == 0, "dynamic packing")
                if arm == "onednn":
                    need(v["plans"] + v["hits"] == 3 * 5160 and v["hits"] > 0, "training plans")
    need(len(scope) == 1, "training build drift")
    return scope.pop()


def inference(scope, plan):
    base = HERE / "inference"
    ref = read(base / "reference.json")
    need(ref["checkpoint"] == read(P3 / "native/phase3-101.json")["sha256"], "fixed state")
    need(len(ref["keys"]) == 344 and sum(ref["tokens"]) == 3038 + 81920, "reference panel")
    for b in (1, 2, 4, 8):
        prof = read(base / f"profile-{b}.json")
        need(
            prof["identity"] == scope
            and prof["version"]["profile"]
            and prof["snapshot"]["calls"] == 1,
            "separate profiling",
        )
        for arm in INFER:
            for rep in range(3):
                r = read(base / f"{arm}-{b}-{rep}.json")
                need(
                    r["checkpoint"] == ref["checkpoint"] and r["identity"] == scope,
                    "inference state",
                )
                need(
                    r["arm"] == arm
                    and r["batch"] == b
                    and r["rep"] == rep
                    and r["setup_ns"] > 0
                    and r["first_ns"] > 0,
                    "inference row",
                )
                need(
                    sorted(q["index"] for q in r["rows"]) == list(range(0, 344, b)),
                    "batch coverage",
                )
                need(
                    all(
                        q["ns"] > 0 and (q["copy_ns"] > 0) == (arm == "openvino") for q in r["rows"]
                    ),
                    "warm execution",
                )
                if arm == "openvino":
                    need(not r["version"]["profile"] and r["first_copy_ns"] > 0, "timed graph")
                elif arm in NATIVE:
                    if arm != "phase3":
                        need(
                            r["version"]["binary"] == plan["experiment"][arm]["binary"],
                            "inference binary",
                        )
                else:
                    stats = r["stats"]["end"]
                    need(
                        stats["forward"] == 43 * (344 // b + 2)
                        and stats["packs"] == r["stats"]["first"]["packs"]
                        and stats["reuses"] == stats["packs"] * (344 // b + 1),
                        "packing persistence",
                    )
                need(
                    sorted(s["index"] for s in r["scores"]) == ([] if rep else list(range(344))),
                    "single score pass",
                )
                for s in r["scores"]:
                    i = s["index"]
                    need(
                        s["tokens"] == ref["tokens"][i]
                        and s["key"] == ref["keys"][i]
                        and 0 <= s["correct"] <= s["tokens"]
                        and s["max_error"] < 0.01
                        and math.isfinite(s["nll"]),
                        "score",
                    )
                    if arm in NATIVE:
                        need(
                            s["exact"] and s["agreed"] == s["tokens"],
                            "native inference disagreement",
                        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--freeze", action="store_true")
    args = parser.parse_args()
    weights()
    continuous()
    plan = calibration()
    inference(training(plan), plan)
    for file in (
        "language/refusal.py",
        "language/residence.py",
        "stream/check.py",
        "stream/affinity_check.py",
        "rounding/check.py",
        "rounding/check_rescue.py",
        "rounding/check_repeat.py",
        "signals/check.py",
        "adam/check.py",
        "haswell/check.py",
        "temperature.py",
        "arithmetic/check.py",
        "fp_check.py",
    ):
        subprocess.run([sys.executable, "-B", "-S", HERE / file], check=True)
    subprocess.run([sys.executable, "-B", "-S", HERE / "tables.py", "--check"], check=True)
    subprocess.run([sys.executable, "-B", "-S", HERE / "graph_check.py"], check=True)
    subprocess.run([sys.executable, "-B", "-S", HERE / "viewer.py", "--check"], check=True)
    subprocess.run([sys.executable, "-B", "-S", HERE / "graph_view.py", "--check"], check=True)
    subprocess.run([sys.executable, "-B", "-S", HERE / "weak_view.py", "--check"], check=True)
    path = HERE / "manifest.json"
    if args.freeze:
        path.write_text(json.dumps(inventory(), indent=2, sort_keys=True) + "\n")
    need(read(path) == inventory(), "archive identity")
    print(
        "Verified 24 profiles, 37 primary and 9 compatibility trajectories, matched sweeps and state reuse"
    )


if __name__ == "__main__":
    main()
