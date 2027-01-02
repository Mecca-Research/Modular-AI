"""Portable Phase 3 audit. No model execution, Intel SDK, or private evaluation files."""

import argparse
import hashlib
import json
import math
from pathlib import Path
from statistics import median
import subprocess
import sys

HERE = Path(__file__).resolve().parent
P2, P1 = (HERE.parent / f"bcir-intel-phase{x}" for x in (2, 1))
SEEDS = (101, 202, 303)
EXTRA = (404, 505, 606)


def read(p):
    return json.loads(p.read_bytes())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def need(ok, message):
    if not ok:
        raise ValueError(message)


def inventory():
    c = Path("runtime/c")
    files = [
        *Path("database/tools/intel_driver").rglob("*.py"),
        *c.glob("bcir_intel_*.[ch]"),
        c / "bcir_tensor.c",
        c / "bcir_asm_avx2.c",
        c / "bcir_decoder_train.c",
        Path("runtime/manifest.json"),
    ]
    return dict(
        parent=sha(P2 / "manifest.json"),
        toolkit={p.as_posix(): sha(p) for p in files},
        files={
            p.relative_to(HERE).as_posix(): sha(p)
            for p in HERE.rglob("*")
            if p.is_file()
            and "__pycache__" not in p.parts
            and ".ruff_cache" not in p.parts
            and p.name != "manifest.json"
        },
    )


def weights():
    data = read(HERE / "weights.json")
    root = HERE.parents[2]
    paths = {x["path"]: x["blob"] for x in data.values()}
    need(len(data) == 15 and len(paths) == 13, "weight reuse")
    tree = subprocess.check_output(
        ["git", "-C", root, "ls-tree", "-rz", "--full-tree", "HEAD", "--", *paths]
    )
    blobs = {}
    for row in tree.decode().split("\0"):
        if row:
            info, path = row.split("\t")
            blobs[path] = info.split()[2]
    need(blobs == paths, "weight blobs")
    for name, item in data.items():
        file = root / item["path"]
        if file.exists():
            need(file.stat().st_size == item["bytes"] and sha(file) == item["sha256"], name)
    return data


def trajectory(model, seed, arm, n, fresh):
    row = read(HERE / ("fresh" if fresh else "matched") / f"{model}-{seed}-{arm}.json")
    need((row["mode"], row["seed"], row["arm"]) == (model, seed, arm), "run identity")
    need(row["masks"] == [[0], [2]], "placement")
    for k in ("loss", "norm", "ns", "optimizer_ns"):
        need(len(row[k]) == n and all(math.isfinite(v) and v > 0 for v in row[k]), k)
    if fresh:
        path = HERE / "fresh" / f"{model}-{seed}-{arm}.npy"
        need(
            row["source"] == sha(HERE / "FRESH.md")
            and path.stat().st_size == 128 + n * 256 * 8
            and b"(240, 256)" in path.read_bytes()[:128],
            "position matrix",
        )
    return row


def training(meta):
    for seed in SEEDS + EXTRA:
        fresh = seed in EXTRA
        for model in ("norm", "plain"):
            key = f"{model}-{seed}"
            a, b = [trajectory(model, seed, arm, 240, fresh) for arm in ("control", "stable")]
            first = min(map(int, a["events"]), default=241)
            need(
                a["events"].keys() == b["events"].keys()
                and a["common"] == b["common"]
                and a["windows"] == b["windows"],
                "pair",
            )
            need(
                a["loss"][:first] == b["loss"][:first]
                and a["norm"][: first - 1] == b["norm"][: first - 1],
                "prefix",
            )
            if first == 241:
                need(a["sha256"] == b["sha256"], "untied control")
            if not fresh:
                path = P2 / "wg11" / (key + ".json")
                old = read(path)
                need(
                    all(
                        a[k] == old[k]
                        for k in (
                            "windows",
                            "common",
                            "loss",
                            "norm",
                            "step120",
                            "step240",
                            "bytes",
                            "sha256",
                        )
                    ),
                    "Phase 2 control",
                )
                for x in (a, b):
                    committed = meta[key + "-" + x["arm"]]
                    need(
                        x["source"] == sha(path)
                        and all(x[k] == committed[k] for k in ("sha256", "bytes")),
                        "state",
                    )
            elif model == "norm":
                for mode, arm in (("unmasked", "stable"), ("norm", "smooth")):
                    c = trajectory(mode, seed, arm, 240, True)
                    need(c["windows"] == a["windows"] and c["common"] == a["common"], "ablation")
    for name, values in read(HERE / "derivative.json").items():
        need(len(values) == 5 and values[0]["c"] == 0 and values[1]["c"] == -1250000, name)
        for x in values:
            need(math.isclose(x["c"], x["numeric"], abs_tol=0.001, rel_tol=3e-6), x["case"])


def native(meta):
    folder = HERE / "native"
    plan = read(folder / "calibration.json")
    need(len(plan["records"]) == 60, "calibration")
    need(all(r["masks"] == [[0], [2]] for r in plan["records"]), "development placement")
    need(
        len({(r["compiler"], r["tier"], r["repeat"]) for r in plan["records"]}) == 60,
        "calibration duplicates",
    )
    for compiler in ("gcc", "icx"):

        def samples(tier, op, compiler=compiler):
            values = [
                r["ns"][op]
                for r in plan["records"]
                if r["compiler"] == compiler and r["tier"] == tier and r["repeat"]
            ]
            need(len(values) == 9 and min(values) > 0, "selection coverage")
            return values

        for op, pick in plan["choices"][compiler].items():
            t = min((2, 3), key=lambda tier: median(samples(tier, op)))
            a, b = samples(0, op), samples(t, op)
            wins = sum(x > y for x, y in zip(a, b, strict=True))
            need(pick == (t if wins >= 7 and median(b) < 0.97 * median(a) else 0), op)
    need(plan["selected"] == min(plan["forecast"], key=plan["forecast"].get), "compiler")
    for seed in SEEDS:
        ref = read(P1 / f"training/B0_GQA-{seed}-driver.json")
        for phase in ("phase2", "phase3"):
            r = read(folder / f"{phase}-{seed}.json")
            need(
                r["mode"] == phase
                and r["seed"] == seed
                and r["compiler"] == ("gcc" if phase == "phase2" else plan["selected"]),
                "paired build",
            )
            need(
                len(r["elapsed_ns"]) == len(r["optimizer_ns"]) == 120 and r["masks"] == [[0], [2]],
                "optimizer",
            )
            need(
                all(r[k] == ref[k] for k in ("loss", "gradient", "windows", "eval", "sha256"))
                and r["sha256"] == meta[f"B0-{seed}"]["sha256"],
                "B0 drift",
            )
            need(
                all(v > 0 for v in r["calls"].values())
                and 0 < sum(r["stages"].values()) <= sum(r["elapsed_ns"]) - sum(r["optimizer_ns"]),
                "stage coverage",
            )


def layout():
    folder = HERE / "native"
    digests = {}
    for name, compilers in (
        ("pitch", ("gcc", "icx")),
        ("unroll", tuple(f"{c}-{i}" for c in ("gcc", "icx") for i in (1, 2, 4))),
    ):
        r = read(folder / (name + ".json"))
        rows = r["rows"]
        grid = {
            (c, t, pitch, transposed)
            for c in compilers
            for t in (1, 2, 3)
            for pitch in (256, 272, 688, 704, 4096, 4112)
            for transposed in (0, 1)
        }
        need(len(rows) == len(grid) and set(r["static"]) == set(compilers), "layout cells")
        for item in rows:
            ta = item["transpose"]
            grid.remove((item["compiler"], item["tier"], item["pitch"], ta))
            need(item["output"] == digests.setdefault(ta, item["output"]), "different values")
            need(len(item["ns"]) == 11 and min(item["ns"]) > 0, "layout observations")
    need(len(read(HERE / "oneapi.lock.json")) == 33, "Intel components")
    need(len(read(HERE / "replica.json")["templates"]) == 5, "replica shapes")


def platforms(meta):
    seen = {}
    for arm in ("phase2", "gcc", "icx", "onemkl", "onednn", "openvino"):
        for repeat in range(3):
            data = read(HERE / f"platforms/{arm}-{repeat}.json")
            need(
                data["arm"] == arm
                and data["iteration"] == repeat
                and data["checkpoint"] == meta["B0-101"]["sha256"],
                "platform",
            )
            rows = data["rows"]
            need(
                len(rows) == 64 and len({r["key"] for r in rows if r["shape"][0] == 1}) == 24,
                "scripts",
            )
            need(sum(r["tokens"] for r in rows if r["shape"][0] == 8) == 81920, "held tokens")
            keys = set()
            for r in rows:
                k = (tuple(r["shape"]), r["index"])
                identity = (r["key"], r["tokens"], r["bytes"])
                need(k not in keys and seen.setdefault(k, identity) == identity, "panel")
                keys.add(k)
                need(
                    0 < r["ns"]
                    and 0 < r["setup_ns"]
                    and 0 <= r["max_error"] < 0.01
                    and math.isfinite(r["nll"])
                    and 0 <= r["correct"] <= r["tokens"],
                    "inference",
                )
                if arm in ("phase2", "gcc", "icx"):
                    need(r["exact"] and r["agreed"] == r["tokens"], "native agreement")
            need(len(seen) == 64, "matched shapes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--freeze", action="store_true")
    opts = parser.parse_args()
    meta = weights()
    training(meta)
    native(meta)
    layout()
    platforms(meta)
    for script, args in (
        ("stream/check.py", []),
        ("comprehension/controlled.py", ["check"]),
        ("service/paired.py", ["check"]),
    ):
        subprocess.run([sys.executable, "-B", "-S", HERE / script, *args], check=True)
    manifest = HERE / "manifest.json"
    if opts.freeze:
        manifest.write_bytes((json.dumps(inventory(), sort_keys=True, indent=2) + "\n").encode())
    need(inventory() == read(manifest), "archive identity")
    print(
        "Phase 3 trajectories, gradients, checkpoint reuse, hardware plans and inference panels verified"
    )


if __name__ == "__main__":
    main()
