"""Portable Phase 2 release audit. Does not run native code or open sealed data."""

import argparse
import itertools
import math
from pathlib import Path
import statistics
import subprocess
from unittest.mock import patch

import service
from service import HERE, PREV, lab, c, prior
import ham_check
import fanout
import interference
import temporal

EV = HERE / "evaluation"
require = c.require


def manifest():
    runtime = Path("runtime/c")
    files = sorted(Path("database/tools/intel_driver").rglob("*.py"))
    files += [
        runtime / n
        for n in (
            "bcir_intel_projection.c",
            "bcir_intel_projection.h",
            "bcir_intel_q15.c",
            "bcir_asm_avx2.c",
            "bcir_decoder_train.c",
            "bcir_tensor.c",
            "MEMORY_CLASSIFICATION.txt",
        )
    ] + [Path("runtime/manifest.json")]
    return dict(
        predecessor=lab.sha(PREV / "manifest.json"),
        driver={p.as_posix(): lab.sha(p) for p in files},
        files={
            p.relative_to(HERE).as_posix(): lab.sha(p)
            for p in sorted(HERE.rglob("*"))
            if p.is_file() and p.name != "manifest.json" and "__pycache__" not in p.parts
        },
    )


def weights():
    meta = c.read(HERE / "weights.json")
    require(
        len(meta) == 11 and len({r["sha256"] for r in meta.values()}) == 9, "weight deduplication"
    )
    paths = {r["path"]: r["blob"] for r in meta.values()}
    root = HERE.parents[2]
    records = subprocess.check_output(
        ["git", "-C", str(root), "ls-tree", "-rz", "--full-tree", "HEAD", "--", *paths]
    )
    seen = {}
    for row in records.decode().split("\0"):
        if row:
            info, path = row.split("\t")
            seen[path] = info.split()[2]
    require(seen == paths, "archived blobs")
    for tag, item in meta.items():
        folder = "wg11" if "-" in tag else "trajectory"
        if tag.startswith("peer_"):
            folder, tag = "peer", tag.removeprefix("peer_")
        record = c.read(HERE / folder / (tag + ".json"))
        require(all(record[k] == item[k] for k in ("bytes", "sha256")), "weight commitment")
        if (root / item["path"]).exists():
            require(lab.sha(root / item["path"]) == item["sha256"], "weight data")


def peer():
    folder = HERE / "peer"
    scan = c.read(folder / "projections.json")
    parent = c.read(HERE / "projections.json")
    require(
        scan["host"] == parent["host"] and scan["binaries"]["v3"] == parent["binary"], "peer host"
    )
    require(scan["groups"].keys() == parent["pool"].keys(), "peer grid")
    for name, group in scan["groups"].items():
        require(parent["pool"][name]["confirmed"] == f"4/{group['tier']}", "peer route")
        expected = {k + "-" + v for k in ("v3", "v4") for v in ("original", "phase2")}
        require(set(group["ns"]) == expected and len(group["sha256"]) == 64, "peer projections")
        for key, ns in group["ns"].items():
            require(
                len(ns) == 48 and min(ns) > 0 and statistics.median(ns) == group["median_ns"][key],
                "peer measurements",
            )
    ref = c.read(HERE / "trajectory/control.json")
    control, exact = [c.read(folder / (key + ".json")) for key in ("control", "exact")]
    for key, row in (("control", control), ("exact", exact)):
        registered = c.read(HERE / "trajectory" / (key + ".json"))
        require(
            all(
                row[k] == registered[k]
                for k in ("mode", "arch", "seed", "windows", "masks", "route", "calls")
            ),
            "peer design",
        )
        require(
            row["ns"] > 0 and len(row["per_step_ms"]) == 120 and row["eval"] == row["legacy_eval"],
            "peer reload",
        )
        require(len(row["loss"]) == len(row["gradient"]) == 120, "peer steps")
    require(
        all(control[k] == exact[k] for k in ("loss", "gradient", "eval", "sha256")),
        "peer within-runtime parity",
    )
    require(
        control["sha256"] != ref["sha256"] and control["loss"][0] != ref["loss"][0],
        "separate v4 reference",
    )


def training():
    for seed in lab.SEEDS:
        old = c.read(PREV / f"training/WG11_gNorm_t1-{seed}-driver.json")
        a, b = [c.read(HERE / f"wg11/{arm}-{seed}.json") for arm in ("norm", "plain")]
        require(a["common"] == b["common"] and a["windows"] == b["windows"], "unmatched arm")
        require(
            a["loss"][:120] == old["loss"]
            and a["norm"][:120] == old["gradient"]
            and a["step120"] == old["eval"],
            "normalized prefix",
        )
        targets = sorted(
            {i for r in (a, b) for i, n in enumerate(r["norm"], 1) if i > 120 and n > 1000}
        )
        for arm, r in zip(("norm", "plain"), (a, b), strict=True):
            require(
                r["arch"] == arm
                and r["seed"] == seed
                and r["prefix_windows"] == old["windows"]
                and r["threads"] == [[0], [2]]
                and r["reloaded"],
                "model attribution",
            )
            require(
                all(
                    len(r[key]) == 240 and all(math.isfinite(v) and v > 0 for v in r[key])
                    for key in ("norm", "loss", "ns")
                ),
                "trajectory",
            )
            require(set(map(int, r["diagnostics"])) == set(range(12, 41)), "diagnostic coverage")
            extra = {}
            if targets:
                tag = f"{arm}-{seed}.json"
                diag = c.read(HERE / "posthoc" / tag)
                extra = diag["diagnostics"]
                require(
                    diag["events"] == targets
                    and diag["source"] == lab.sha(HERE / "wg11" / tag)
                    and set(map(int, extra))
                    == {j for i in targets for j in (i - 1, i, i + 1) if j <= 240},
                    "spike coverage",
                )
            for step, x in (r["diagnostics"] | extra).items():
                total = sum(x["squared_by_layer"].values())
                require(
                    set(x["wedge_rms"]) == {"0", "2", "4"}
                    and total > 0
                    and math.isclose(math.sqrt(total), r["norm"][int(step) - 1], rel_tol=2e-5),
                    "gradient energy " + arm + str(seed) + "/" + step,
                )
    old = c.read(PREV / "training/B0_GQA-101-driver.json")
    f, q, h = c.read(HERE / "projections.json")["trial"]
    for mode, route in (("control", [0, 0, 0]), ("exact", [q, h, 0]), ("taylor", [q, h, 1])):
        r = c.read(HERE / f"trajectory/{mode}.json")
        require(
            r["route"] == route
            and r["windows"] == old["windows"]
            and r["masks"] == [[0], [2]]
            and r["calls"] == [720, 720]
            and r["ns"] > 0,
            "B0 shape and hooks",
        )
        require(
            all(
                len(r[k]) == 120 and all(v > 0 and math.isfinite(v) for v in r[k])
                for k in ("loss", "gradient", "per_step_ms")
            ),
            "B0 full trajectory",
        )
        if mode != "taylor":
            require(
                all(r[k] == old[k] for k in ("eval", "loss", "gradient", "sha256"))
                and r["legacy_eval"] == r["eval"],
                "exact B0 drift",
            )


def prefixes():
    repeated = set()
    largest = set()
    for seed in lab.SEEDS:
        pair = []
        for arm in ("norm", "plain"):
            name = f"{arm}-{seed}.json"
            a = c.read(HERE / "prefix" / name)
            h = c.read(HERE / "wg11" / name)
            x, y = a["baseline"], a["changed"]
            require(
                a["source"] == h["windows"] and a["step"] == 17 and 0 <= a["slot"] < 8,
                "contrast source",
            )
            require(
                x == a["repeat"]
                and x["weights"] == y["weights"]
                and x["duplicate"] != y["duplicate"]
                and x["loss"] == h["loss"][16]
                and math.isclose(x["norm"], h["norm"][16], rel_tol=1e-10),
                "fixed state contrast",
            )
            for r in (x, y):
                require(
                    0 <= r["z_share"] <= 1
                    and r["norm"] > 0
                    and math.isfinite(r["norm"])
                    and (r["wedge_rms"] == 0) == r["duplicate"],
                    "prefix signal",
                )
            sums = c.read(HERE / "reduction" / name)
            for role in ("baseline", "changed"):
                r, obs = sums[role], a[role]
                require(
                    r["duplicate"] == obs["duplicate"]
                    and math.isclose(
                        r["full_native"], obs["norm"] * math.sqrt(obs["z_share"]), rel_tol=1e-9
                    ),
                    "wrong projection energy",
                )
                if r["duplicate"]:
                    require(
                        r["opposite"]
                        and r["dz_first"] == r["dz_second"] > 0
                        and r["fma_equal"] == 22 * 256
                        and r["pair_wide"] == 0
                        and r["pair_native"] > 0
                        and r["combined_gap"] < 1e-5 * r["full_wide"]
                        and abs(r["combined"] - r["full_wide"]) <= r["combined_gap"],
                        "tied-row reduction",
                    )
                else:
                    require(
                        r["combined"] == r["full_native"] and r["fma_equal"] == 0,
                        "distinct-row reduction",
                    )
            require(x["duplicate"] == ("17" in a["events"]), "prefix assignment")
            pair.append(a["events"])
            if arm == "norm":
                repeated.update((seed, int(n)) for n in a["events"])
                largest.update((seed, i) for i, v in enumerate(h["norm"], 1) if v > 500)
        require(pair[0] == pair[1], "prefix window drift")
    require(len(repeated) == 4 and repeated == largest, "observed duplicate-prefix events")


def select(times, base, n):
    require(all(len(v) == n and min(v) > 0 for v in times.values()), "missing paired trials")
    winner = min(times, key=lambda k: statistics.median(times[k]))
    x, y = times[winner], times[base]
    return (
        winner
        if (
            sum(a < b for a, b in zip(x, y, strict=True)) >= math.ceil(0.75 * n)
            and statistics.median(x) < 0.97 * statistics.median(y)
        )
        else base
    )


def kernel():
    data = c.read(HERE / "projections.json")
    require(len(data["results"]) == 8 and data["activation"]["max_vs_double"] < 1e-4, "preflight")
    for r in data["results"]:
        require(r["checked"] == 10 and select(r["ns"], "1/0", 7) == r["winner"], "scalar parity")
    require(set(data["pool"]) == {"qkv", "ff624", "ff640", "ff688"}, "projection coverage")
    for r in data["pool"].values():
        require(
            select(r["ns"], "1/0", 9) == r["winner"]
            and select(r["confirmation"], "1/0", 11) == r["confirmed"],
            "projection choice",
        )
    q = c.read(EV / "calibration.json")
    require(
        select(q["samples"], q["baseline"], 11) == "{factor}/{tier}/{tile}".format(**q)
        and q["profiles"] == sorted(lab.SCRIPTS),
        "Q15 selection",
    )


def service_audit():
    import check_release

    check_release.check_folder(EV)
    for name in ("scores.json", "paired.csv", "panels.csv", "diagnostics.csv", "verified.der"):
        require(lab.sha(EV / name) == lab.sha(PREV / "evaluation" / name), "score drift " + name)
    for file in ("regression.json", "transfer.json"):
        a, b = (c.read(folder / file) for folder in (PREV / "evaluation", EV))
        require(
            a["trace"] == b["trace"]
            and prior.audit_payload(a["scalar"]) == prior.audit_payload(b["scalar"]),
            "held drift",
        )
        if file == "regression.json":
            require(a["items"] == b["items"] and a["panels"] == b["panels"], "prior panels")
    old = c.read(PREV / "evaluation/memory.json")
    for profile, row in c.read(EV / "memory.json").items():
        require(all(row[k] == v for k, v in old[profile].items() if k != "elapsed_ns"), "retention")
    times = c.read(EV / "time.json")
    trials = times["trials"]
    grid = set(itertools.product(lab.SCRIPTS, lab.TIMED, service.PLANS, range(6)))
    require(
        len(trials) == len(grid)
        and {(r["profile"], r["workload"], r["mode"], r["repeat"]) for r in trials} == grid
        and min(r["wall_ns"] for r in trials) > 0,
        "timing grid",
    )
    with (
        patch.object(prior, "PLANS", service.PLANS),
        patch.object(prior, "COMPARISONS", service.PAIRS),
    ):
        summary, ratios = prior.summarize(trials)
    require(summary == times["summary"] and ratios == times["intervals"], "paired timings")
    ops = c.read(EV / "operations.json")
    require(
        len(ops) == 96
        and {(r["profile"], r["workload"], r["mode"]) for r in ops}
        == set(itertools.product(lab.SCRIPTS, lab.TIMED, ("fused", "phase2"))),
        "operation grid",
    )
    for r in ops:
        require(
            r["current"] == 9
            and r["fetch"] == 2
            and r["encode"] == r["plans"]
            and (r["mode"] != "phase2" or (r["plans"] == 2 and r["template"] > 0)),
            "live scope counts",
        )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--freeze", action="store_true", help="maintainer release only")
    args = ap.parse_args()
    weights()
    peer()
    training()
    prefixes()
    kernel()
    ham_check.check()
    fanout.check()
    interference.check()
    service_audit()
    temporal.check()
    if args.freeze:
        c.save(HERE / "manifest.json", manifest())
    require(manifest() == c.read(HERE / "manifest.json"), "study or toolkit drift")
    print("Phase 2 evidence, trajectories, checkpoints and execution plans passed")
