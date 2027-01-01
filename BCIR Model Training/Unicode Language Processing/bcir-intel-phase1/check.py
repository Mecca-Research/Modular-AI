"""Verify commitments and recompute decisions on any CPU, without the sealed data."""

import argparse
import collections
import subprocess
from pathlib import Path

import summary
from phase import ROOT, PRIOR, c, lab
from summary import EV, TRAIN


def manifest():
    tree = Path("database/tools/intel_driver")
    sources = [
        *tree.glob("*.py"),
        Path("runtime/manifest.json"),
        Path("runtime/c/bcir_intel_q15.c"),
        Path("runtime/c/MEMORY_CLASSIFICATION.txt"),
    ]
    return dict(
        reference=lab.sha(PRIOR / "manifest.json"),
        toolkit={p.as_posix(): lab.sha(p) for p in sorted(sources)},
        files={
            p.relative_to(ROOT).as_posix(): lab.sha(p)
            for p in sorted(ROOT.rglob("*"))
            if p.is_file() and p.name != "manifest.json" and "__pycache__" not in p.parts
        },
    )


def check_weight_index():
    weights = c.read(ROOT / "weights.json")
    c.require(
        len(weights) == 15 and len({v["sha256"] for v in weights.values()}) == 15,
        "unique weights",
    )
    for model in (*summary.MODELS, summary.CONTROL):
        for seed in lab.SEEDS:
            r = c.read(TRAIN / f"{model}-{seed}-driver.json")
            item = weights[f"{model}-{seed}"]
            c.require(
                item["sha256"] == r["sha256"] and item["bytes"] == r["bytes"],
                "checkpoint commitment",
            )
    repo = ROOT.parents[2]
    paths = {v["path"]: v["blob"] for v in weights.values()}
    records = subprocess.check_output(
        ["git", "-C", str(repo), "ls-tree", "-rz", "--full-tree", "HEAD", "--", *paths]
    )
    entries = {}
    for row in records.decode().split("\0"):
        if row:
            info, name = row.split("\t")
            entries[name] = info.split()[2]
    c.require(entries == paths, "Git weight index")
    for item in weights.values():
        file = repo / item["path"]
        if file.exists():
            c.require(lab.sha(file) == item["sha256"], "weight bytes")


def regression():
    import evaluate
    import check_release

    check_release.check_folder(EV)
    for name in ("scores.json", "paired.csv", "panels.csv", "diagnostics.csv", "verified.der"):
        c.require(lab.sha(EV / name) == lab.sha(PRIOR / "corrected" / name), "score drift " + name)
    for file, old_dir in (("regression", "test"), ("transfer", "corrected")):
        now = c.read(EV / (file + ".json"))
        old = c.read(PRIOR / old_dir / (file + ".json"))
        c.require(
            now["trace"] == old["trace"]
            and evaluate.audit_payload(now["scalar"]) == evaluate.audit_payload(old["scalar"]),
            "trace or scalar drift",
        )
        if file == "regression":
            c.require(
                old["items"] == now["items"]
                and old["panels"] == now["panels"]
                and all(
                    not r[k]
                    for r in now["timing"].values()
                    for k in ("slot_mismatch", "proposal_mismatch", "proof_mismatch")
                ),
                "changed regression",
            )
    for p, record in c.read(PRIOR / "test/memory.json").items():
        current = c.read(EV / "memory.json")[p]
        c.require(all(v == current[k] for k, v in record.items() if k != "elapsed_ns"), "retention")
    pool = c.read(EV / "pool.json")
    summary.placement(pool["choice"])
    c.require(pool["profiles"] == 24 and pool["requests"] == 360, "pool coverage")
    probes = c.read(ROOT / "probes.json")
    c.require(
        collections.Counter(v["profile"] for v in probes["ablation"])
        == collections.Counter(lab.SCRIPTS)
        and all(
            v["ordered"] <= min(v["unordered"], v["first"]) <= v["queries"]
            and v["selected"] <= v["queries"]
            and 0 <= v["changed_costs"] <= 3 * v["queries"]
            for v in probes["ablation"]
        )
        and probes["projection"] == 8192,
        "probe coverage",
    )


def supplement():
    import statistics
    from itertools import product
    import evaluate

    ops = c.read(ROOT / "operations.json")
    rows = ops["rows"]
    grid = set(product(lab.SCRIPTS, lab.TIMED, evaluate.PLANS))
    c.require(
        len(rows) == len(grid) and {(r["profile"], r["workload"], r["mode"]) for r in rows} == grid,
        "missing instrumented path",
    )
    for r in rows:
        c.require(
            (r["neural"], r["table"]) == ((0, 1) if r["mode"] == "fused" else (1, 0)),
            "reader count",
        )
        c.require(all(type(r[k]) is int and r[k] >= 0 for k in ops["events"]), "invalid counts")
        if r["mode"] in ("group", "kernel", "fused"):
            c.require(
                r["decode"] == 0 and r["shared_pass"] == 2 and r["fetch"] == 2,
                "unexpected authority or encoding work",
            )
            if r["mode"] != "group":
                c.require(
                    r["reference"] == 0 and 0 < r["native_batch"] <= 2 * r["pairs"],
                    "physical scan count",
                )
    u = c.read(ROOT / "unroll.json")
    key = lambda r: (r["profile"], r["tier"], r["tile"], r["unroll"])
    by_key = {key(r): r for r in u["trials"]}
    c.require(len(by_key) == len(u["trials"]) == 480, "unroll count")
    for p, t, n, k in product(
        lab.SCRIPTS, ("avx2", "vl"), (16, 32), ("default", "1", "2", "4", "8")
    ):
        row = by_key[p, t, n, k]
        base = by_key[p, t, n, "default"]
        c.require(
            len(row["ns"]) == 9
            and min(row["ns"]) > 0
            and row["requests"] == base["requests"]
            and row["ratio"] == statistics.median(base["ns"]) / statistics.median(row["ns"]),
            "unroll measurements",
        )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--freeze", action="store_true", help="maintainer only, regenerate commitments")
    args = ap.parse_args()
    if args.freeze:
        c.save(ROOT / "manifest.json", manifest())
    c.require(c.read(ROOT / "manifest.json") == manifest(), "study or driver drift")
    check_weight_index()
    regression()
    supplement()
    for name, rows in summary.collect().items():
        c.require((ROOT / name).read_bytes() == summary.table(rows), "invalid summary " + name)
    print("24 profiles, 57 panels, 27 schedules, 15 checkpoint IDs and 2,160 kernel cells verified")


if __name__ == "__main__":
    main()
