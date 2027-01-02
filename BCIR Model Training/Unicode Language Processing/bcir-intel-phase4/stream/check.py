"""Recompute window choices and verify archived traces without a native library."""

import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(Path.cwd()), str(HERE)]
from database.tools.intel_driver.phase3.stream import Price
from database.tools.intel_driver.phase4.stream import Cost
from measure import HORIZONS, P3, ROUNDS, prices, profile_streams


def require(ok, label):
    if not ok:
        raise ValueError("StreamPack replay failed for " + label)


def duration(x):
    return type(x) is int and x > 0


def verify_window(row, i, step, keys, allowed, threads):
    require(row["step"] == step, "step count")
    require(sorted(row["order"]) == sorted(keys), "execution order")
    require(row["pool"] == {key: (i + j) % 2 for j, key in enumerate(keys)}, "rotation")
    for field in ("ns", "states", "traces", "cpus"):
        require(set(row[field]) == set(keys), "missing arm")
    require(all(map(duration, row["ns"].values())), "timing")
    for cpus in row["cpus"].values():
        require(len(cpus) == threads and set(cpus) <= allowed, "worker CPUs")
    for kind in ("states", "traces"):
        vals = set(row[kind].values())
        require(len(vals) == 1 and len(bytes.fromhex(vals.pop())) == 32, "state or event parity")


def audit(r, parent, allowed, hybrid):
    shape = parent["shape"]
    width, threads = shape[2:]
    require(r["shape"] == shape, "shape")
    archived = parent["setup"]["pack"]
    require(
        r["program"]
        == {k: archived[k] for k in ("artifact", "pack_sha256", "plan_sha256", "words_sha256")},
        "program identity",
    )
    require(
        r["charged"] == 64 * -(-r["extent"] // 64) == 4 * archived["transient_floats"]
        and r["extent"] >= r["bound"] > 0
        and r["gap"] == r["charged"] - 64 * -(-r["bound"] // 64)
        and 0 <= r["expansions"] <= 4096,
        "arena costs",
    )
    require(
        len(r["new_lowering_ns"]) == 2
        and all(
            map(
                duration,
                [
                    r["old_sizing_ns"],
                    r["old_lowering_ns"],
                    r["new_sizing_ns"],
                    *r["new_lowering_ns"],
                ],
            )
        ),
        "setup",
    )
    require(len(r["prefix"]) == 9, "historical prefix")
    step = 0
    for i, (row, old) in enumerate(zip(r["prefix"], parent["calibration"], strict=True)):
        step += 1
        verify_window(row, i, step, ("pack", "resident"), allowed, threads)
        require(
            row["states"]["pack"] == old["states"]["pack"]
            and row["traces"]["pack"] == old["events"]["pack"],
            "anchor",
        )
    scope = tuple(shape)
    previous = Price(
        scope,
        tuple(
            (x["ns"]["pack"], x["ns"]["resident"], x["verification_ns"])
            for x in parent["calibration"]
        ),
    )
    require(previous.minimum == parent["minimum"], "parent choice")
    for stage in ("dev", "test"):
        require(set(r[stage]) == set(map(str, HORIZONS)), "horizons")
        for n in HORIZONS:
            if stage == "dev":
                block = r[stage][str(n)]
                rows = block["rows"]
                keys = ("pack", "resident")
            else:
                rows = r[stage][str(n)]
                keys = ("phase3", "phase4")
            require(len(rows) == ROUNDS, "trial count")
            for i, row in enumerate(rows):
                step += n
                verify_window(row, i, step, keys, allowed, threads)
            if stage == "dev":
                current = Cost(scope, n, prices(rows))
                require(
                    block["phase3"] is previous.use(scope, n)
                    and block["phase4"] is current.use(scope, n),
                    "price",
                )
    if width == 96:
        prompts = profile_streams()
        require(set(prompts) == set(r["profiles"]), "profile coverage")
        for i, (code, raw) in enumerate(prompts.items()):
            step += 4
            sample = r["profiles"][code]
            require(sample["digest"] == sha256(raw).hexdigest(), "profile input")
            verify_window(sample["row"], i, step, ("phase3", "phase4"), allowed, threads)
        keys = {"resources", "placement", "optimizer", "weight"}
        if hybrid:
            keys.add("groups")
        require(set(r["invalidation"]) == keys, "invalidation coverage")
        for entry in r["invalidation"].values():
            require(duration(entry["reject_ns"]) and duration(entry["rebuild_ns"]), "rebuild")
    return step


def table_row(rows):
    a = [r["ns"]["phase3"] for r in rows]
    b = [r["ns"]["phase4"] for r in rows]
    ratios = [x / y for x, y in zip(a, b, strict=True)]
    return f"{median(a) / 1e6:.3f} | {median(b) / 1e6:.3f} | {median(ratios):.3f}× | {sum(r > 1 for r in ratios)}/{len(rows)}"


def tables(results):
    setup = [
        "## Sizing and lowering",
        "",
        "Each total in milliseconds includes sizing plus the first program preparation.",
        "The initial pack, compilation and model construction are outside these intervals.",
        "",
        "| ABI | Batch × length / width / threads | Bound B | Extent B | Lines | Expansions | P3 sizing | P3 lowering | P4 sizing | P4 lowering | P3 / P4 total |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    training = [
        "## Held-out guarded training windows",
        "",
        "P means lowering on each step. R means resident. Ratios are medians of paired times.",
        "",
        "| ABI | Batch × length / width / threads | Steps | P3 → P4 | P3 ms | P4 ms | P3 / P4 | P4 wins |",
        "|---|---|---:|---|---:|---:|---:|---:|",
    ]
    profiles = [
        "## Four-step windows on the two wide configurations",
        "",
        "Each profile has one paired observation per ABI.",
        "",
        "| ABI | Panel | P3 ms | P4 ms | P3 / P4 | P4 wins |",
        "|---|---|---:|---:|---:|---:|",
    ]
    cpu = [
        "## Last CPU observed after each wide window",
        "",
        "Medians pool the two rotated arms. Each CPU pair lists the caller first.",
        "",
        "| ABI | Window | Pool | CPUs | Samples | ms |",
        "|---|---|---:|---|---:|---:|",
    ]
    stale = [
        "## Wide invalidation and relowering",
        "",
        "| ABI | Changed field | Reject µs | Rebuild ms |",
        "|---|---|---:|---:|",
    ]
    for abi, r in results:
        b, t, d, w = r["shape"]
        tag = f"| {abi} | {b} × {t} / {d} / {w} |"
        a, c, x, y = (
            r["old_sizing_ns"],
            r["old_lowering_ns"],
            r["new_sizing_ns"],
            r["new_lowering_ns"][0],
        )
        setup.append(
            f"{tag} {r['bound']} | {r['extent']} | {r['charged'] // 64} | {r['expansions']} | "
            f"{a / 1e6:.3f} | {c / 1e6:.3f} | {x / 1e6:.3f} | {y / 1e6:.3f} | {(a + c) / (x + y):.3f}× |"
        )
        for n in map(str, HORIZONS):
            dev = r["dev"][n]
            choice = " → ".join("R" if dev[k] else "P" for k in ("phase3", "phase4"))
            training.append(f"{tag} {n} | {choice} | {table_row(r['test'][n])} |")
        if d == 96:
            rows = [sample["row"] for sample in r["profiles"].values()]
            for label, panel in (("16 updates", r["test"]["16"]), ("24 prompts", rows)):
                groups = {}
                for obs in panel:
                    for arm in obs["order"]:
                        key = obs["pool"][arm], tuple(obs["cpus"][arm])
                        groups.setdefault(key, []).append(obs["ns"][arm])
                for (pool, cpus), times in sorted(groups.items()):
                    cpu.append(
                        f"| {abi} | {label} | {pool} | {cpus} | {len(times)} | {median(times) / 1e6:.3f} |"
                    )
            for name, sample in r["invalidation"].items():
                stale.append(
                    f"| {abi} | {name} | {sample['reject_ns'] / 1e3:.3f} | {sample['rebuild_ns'] / 1e6:.3f} |"
                )
            profiles.append(f"| {abi} | All 24 | {table_row(rows)} |")
            for code, sample in r["profiles"].items():
                profiles.append(f"| {abi} | {code} | {table_row([sample['row']])} |")
    return "\n".join(
        [
            "# Intel Phase 4 native StreamPack measurements",
            "",
            *setup,
            "",
            *training,
            "",
            *cpu,
            "",
            *stale,
            "",
            *profiles,
            "",
        ]
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-tables", action="store_true")
    args = parser.parse_args()
    results, updates = [], 0
    for abi, name in ((5, "main.json"), (6, "877.json")):
        raw = (P3 / name).read_bytes()
        archive = json.loads(raw)
        doc = json.loads((HERE / name).read_bytes())
        require(doc["parent"] == sha256(raw).hexdigest(), "archive")
        require(len(bytes.fromhex(doc["library_sha256"])) == 32, "binary")
        allowed = set(archive["topology"]["host"]["allowed"])
        require(len(doc["cases"]) == 5, "shape count")
        for case, parent in zip(doc["cases"], archive["cases"], strict=True):
            updates += 2 * audit(case, parent, allowed, abi == 6)
            results.append((abi, case))
    path = HERE / "TABLES.md"
    expected = tables(results)
    if args.write_tables:
        path.write_text(expected, encoding="utf-8")
    require(path.read_text(encoding="utf-8") == expected, "tables")
    print(f"HAM and StreamPack verified {updates} updates, 10 cases, 24 profiles on both ABIs")


if __name__ == "__main__":
    main()
