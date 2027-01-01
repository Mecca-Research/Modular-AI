"""Audit the two recorded trials and recompute their summaries without Torch."""

import argparse
import csv
import gzip
import hashlib
import io
import json
import math
from pathlib import Path
from statistics import median

PROFILES = [
    "Latin",
    "Greek",
    "Cyrillic",
    "Armenian",
    "Georgian",
    "Hebrew",
    "Arabic",
    "Syriac",
    "Thaana",
    "NKo",
    "Devanagari",
    "Bengali",
    "Gurmukhi",
    "Gujarati",
    "Odia",
    "Tamil",
    "Telugu",
    "Kannada",
    "Malayalam",
    "Sinhala",
    "Thai",
    "Lao",
    "Tibetan",
    "Hangul",
]
MODES = ("lexical", "dense", "structured", "hybrid")
PATHS = ("reference", "portable")
FILES = ("tokens", "requests", "batches")


def require(ok, label):
    if not ok:
        raise ValueError(label)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def load(folder):
    meta = json.loads((folder / "run.json").read_bytes())
    require(
        meta["schema"] == "bcir.unicode.portable.v1"
        and set(meta["profiles"]) == set(PROFILES),
        "profile set",
    )
    require(meta["host"]["intraop"] == meta["host"]["interop"] == 1, "thread budget")
    require(
        meta["archive"]
        == "4fdcf9b46254657d05045dc56cbe06c8ec41c99a4050c6f44c606a555cf841c5"
        and meta["reader"]
        == "2b8dc07f8862ebecd49e4c231fc14b7b9efe5b4f1c4a6431d4f20cb11a11c51f",
        "unexpected study or reader",
    )
    require(
        meta["districts"]
        == {"wrong_relation_accepted_by_reader": 16, "blocked": 32, "positive": 32},
        "district controls",
    )
    require(
        len({row["generation"] for row in meta["profiles"].values()}) == 24,
        "generation collapse",
    )
    tables = []
    for stem in FILES:
        name = stem + ".csv.gz"
        raw = (folder / name).read_bytes()
        require(sha(raw) == meta["artifacts"][name], name)
        data = list(csv.DictReader(io.StringIO(gzip.decompress(raw).decode())))
        tables.append(data)
    return meta, *tables


def signature(rows):
    # Timing and ambient allocator occupancy are intentionally excluded.
    obj = sorted(
        tuple(
            sorted(
                (k, v)
                for k, v in row.items()
                if not k.endswith(("_ns", "_bytes")) and k != "portable_first"
            )
        )
        for row in rows
    )
    return sha(json.dumps(obj, separators=(",", ":")).encode())


def audit(meta, tokens, requests, batches):
    versions = {(p, l, v) for p in PROFILES for l in {p, "Hangul"} for v in range(2)}
    expected = {
        (p, l, v, m, i, c)
        for p, l, v in versions
        for m in MODES
        for c in (0, 1)
        for i in range(1 if c else 16)
    }
    key = lambda r: (r["profile"], r["panel"], int(r["revision"]))
    found = set()
    same_case = {}
    for row in requests:
        p, l, v = key(row)
        case = int(row["case"])
        pins = (row["evidence"], row["decision"])
        require(
            same_case.setdefault((p, l, v, row["arm"], case), pins) == pins,
            "cold versus warm",
        )
        require(all(len(bytes.fromhex(h)) == 32 for h in pins), "decision digest")
        found.add((p, l, v, row["arm"], case, int(row["cold"])))
        require(
            int(row["portable_first"])
            == (case + v + PROFILES.index(p) + meta["reverse"]) % 2,
            "paired order",
        )
        require(
            len(bytes.fromhex(row["decision"]))
            == len(bytes.fromhex(row["evidence"]))
            == 32,
            "receipt",
        )
        for field in ("first", "recalled", "proposed", "correct", "abstained"):
            require(row[field] in ("0", "1"), "flag")
        require(
            int(row["correct"]) + int(row["abstained"]) == 1
            and row["first"] <= row["recalled"] == row["correct"],
            "unsupported release",
        )
        for path in PATHS:
            ns = [
                int(row[path + "_" + phase + "_ns"])
                for phase in ("lookup", "reader", "release")
            ]
            require(min(ns) > 0 and sum(ns) == int(row[path + "_ns"]), "phase sum")
    require(
        found == expected and len(requests) == len(expected),
        "incomplete request matrix",
    )
    require(
        len(batches) == len(versions) and set(map(key, batches)) == versions,
        "batch matrix",
    )
    for row in batches:
        require(
            int(row["members"]) == int(row["hits"]) == 64
            and int(row["denials"]) == 32 + 16 * int(row["revision"]),
            "cache or denial",
        )
        require(
            int(row["unique"]) + int(row["observed"]) == int(row["requests"]) == 128,
            "reuse counts",
        )
        ties = {"Hangul": 3, "Malayalam": 2, "Sinhala": 1}.get(row["panel"], 0)
        require(int(row["depth4_recovered"]) == ties, "depth-four ties")
    require(len(tokens) == 24 * 162, "capture counts")
    names = {r["file"]: r["source"] for r in tokens}
    require(
        len(names) == 162
        and {(r["profile"], r["file"]) for r in tokens}
        == {(p, f) for p in PROFILES for f in names},
        "capture set",
    )
    for row in tokens:
        require(row["source"] == names[row["file"]], "text drift")
        for path in PATHS:
            require(
                (int(row[path + "_ns"]) > 0) == (int(row["tokens"]) > 0), "text refusal"
            )
    require(
        sum(int(row["tokens"]) for row in tokens) == 700484
        and sum(int(row["tokens"]) > 0 for row in tokens) == 2160,
        "admitted capture coverage",
    )
    warm = [r for r in requests if r["cold"] == "0" and r["panel"] == "Hangul"]
    require(sum(int(r["correct"]) for r in warm) == 2928, "Korean release count")
    pins = {
        key: signature(table)
        for key, table in zip(FILES, (tokens, requests, batches), strict=True)
    }
    pins["bindings"] = signature(
        [{"profile": name, **fields} for name, fields in meta["profiles"].items()]
    )
    pins["plan_baseline"] = meta["baseline"]
    return pins


def distribution(values):
    seq = sorted(values)
    return {
        f"p{q}_ms": round(seq[math.ceil(len(seq) * q / 100) - 1] / 1e6, 6)
        for q in (50, 95, 99)
    }


def summary(rows, *, text=False):
    result = {"n": len(rows)}
    if text:
        result.update(
            bytes=sum(int(r["bytes"]) for r in rows),
            tokens=sum(int(r["tokens"]) for r in rows),
        )
    else:
        for field in ("first", "recalled", "proposed", "correct", "abstained"):
            result[field] = sum(int(r[field]) for r in rows)
    for path in PATHS:
        ns = [int(r[path + "_ns"]) for r in rows]
        result[path] = distribution(ns)
        if text:
            result[path]["bytes_s"] = round(result["bytes"] * 1e9 / sum(ns), 2)
        else:
            result[path]["requests_s"] = round(len(rows) * 1e9 / sum(ns), 2)
            for stage in ("lookup", "reader", "release"):
                result[path][stage + "_p50_ms"] = distribution(
                    [int(r[path + "_" + stage + "_ns"]) for r in rows]
                )["p50_ms"]
    result["paired_median_speedup"] = round(
        median(int(r["reference_ns"]) / int(r["portable_ns"]) for r in rows), 4
    )
    result["throughput_ratio"] = round(
        sum(int(r["reference_ns"]) for r in rows)
        / sum(int(r["portable_ns"]) for r in rows),
        4,
    )
    return result


def summarize(data):
    _meta, tokens, requests, batches = data
    valid = [r for r in tokens if int(r["tokens"])]
    result = {
        "signatures": audit(*data),
        "text": summary(valid, text=True),
        "refused": len(tokens) - len(valid),
        "cache_hits": sum(int(r["hits"]) for r in batches),
        "denied": sum(int(r["denials"]) for r in batches),
        "depth4_recovered": sum(int(r["depth4_recovered"]) for r in batches),
    }
    result["traced_median_bytes"] = {
        p + "_" + k: median(int(b[p + "_" + k + "_bytes"]) for b in batches)
        for p in PATHS
        for k in ("peak", "retained")
    }
    for name, subset in (
        ("all", requests),
        ("common", [r for r in requests if r["panel"] == "Hangul"]),
        ("own", [r for r in requests if r["profile"] == r["panel"]]),
    ):
        warm = [r for r in subset if r["cold"] == "0"]
        result[name] = {
            "first_call": summary([r for r in subset if r["cold"] == "1"]),
            "warm": summary(warm),
            "modes": {m: summary([r for r in warm if r["arm"] == m]) for m in MODES},
        }
    return result


def profile_rows(trial, data):
    _, tokens, requests, _ = data
    for profile in PROFILES:
        for mode in ("common", "own", "text"):
            if mode == "text":
                rows = [
                    r for r in tokens if r["profile"] == profile and int(r["tokens"])
                ]
            else:
                lang = "Hangul" if mode == "common" else profile
                rows = [
                    r
                    for r in requests
                    if r["profile"] == profile
                    and r["panel"] == lang
                    and r["cold"] == "0"
                ]
            stats = summary(rows, text=mode == "text")
            yield {
                "trial": trial,
                "profile": profile,
                "workload": mode,
                **{k: v for k, v in stats.items() if k not in PATHS},
                **{p + "_" + k: v for p in PATHS for k, v in stats[p].items()},
            }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, nargs="?", default=Path(__file__).parent)
    parser.add_argument("--write", action="store_true")
    parser.add_argument(
        "--baseline",
        type=Path,
        help="compare the untimed results against a prior summary.json",
    )
    args = parser.parse_args()
    summaries = {}
    rows = []
    for trial in ("forward", "reverse"):
        data = load(args.folder / trial)
        require(data[0]["reverse"] == (trial == "reverse"), "traversal")
        summaries[trial] = summarize(data)
        rows.extend(profile_rows(trial, data))
    require(
        summaries["forward"]["signatures"] == summaries["reverse"]["signatures"],
        "repeat drift",
    )
    if args.baseline:
        previous = json.loads(args.baseline.read_bytes())
        require(
            previous["forward"]["signatures"] == summaries["forward"]["signatures"],
            "changed baseline identities or outcomes",
        )
    table = io.StringIO()
    writer = csv.DictWriter(
        table,
        fieldnames=list(dict.fromkeys(k for row in rows for k in row)),
        lineterminator="\n",
    )
    writer.writeheader()
    writer.writerows(rows)
    for name, content in (
        ("summary.json", json.dumps(summaries, indent=2, sort_keys=True) + "\n"),
        ("profiles.csv", table.getvalue()),
    ):
        path = args.folder / name
        if args.write:
            path.write_bytes(content.encode())
        require(path.read_bytes() == content.encode(), name + " differs")
    for trial, report in summaries.items():
        print(
            trial,
            report["all"]["warm"]["n"],
            "warm requests,",
            report["text"]["n"],
            "admitted texts,",
            report["denied"],
            "denials",
        )


if __name__ == "__main__":
    main()
