"""Verify the archive with Python's standard library. Optionally compare a fresh replay."""

import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TIMINGS = {
    "read_and_replay_ns",
    "retrieval_ns",
    "lookup_ns",
    "warm_open_ns",
    "median_open_ms",
    "median_ms",
    "process_maxrss_kib",
}


def read(path):
    return json.loads(path.read_bytes())


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def inventory(root):
    return {
        path.relative_to(root).as_posix(): {
            "bytes": path.stat().st_size,
            "sha256": digest(path.read_bytes()),
        }
        for path in sorted(root.rglob("*"))
        if path.is_file()
        and path != root / "manifest.json"
        and not {"__pycache__", ".ruff_cache"}.intersection(
            path.relative_to(root).parts
        )
    }


def stable(value):
    if isinstance(value, list):
        return [stable(v) for v in value]
    if isinstance(value, dict):
        return {k: stable(v) for k, v in value.items() if k not in TIMINGS}
    return value


def compare(directory, rerun):
    expected = ROOT / directory

    def paths(root):
        return {p.relative_to(root) for p in root.rglob("*") if p.is_file()}

    require(paths(expected) == paths(rerun), f"wrong replay files for {directory}")
    for path in sorted(paths(expected)):
        a, b = expected / path, rerun / path
        if path.suffix == ".json":
            require(stable(read(a)) == stable(read(b)), f"result drift in {path}")
        else:
            require(a.read_bytes() == b.read_bytes(), f"byte drift in {path}")


def citation(record, payload):
    c = record["citation"]
    require(c["sha256"] == digest(payload), "source digest")
    require(0 <= c["begin"] < c["end"] <= len(payload), "source range")
    require(payload[c["begin"] : c["end"]] == record["value"].encode(), "source span")


PROFILES = ("latin-v5", "latin-greek-v1", "latin-greek-cyrillic-v1")
PANELS = ("Latin", "Greek", "Cyrillic", "Mixed")
RESULTS = ROOT / "results"
GREEK = ROOT.parent / "bcir-uc9-greek-transfer"


def paired(path):
    """Require new bindings but identical answers, ranks, scores and source spans."""
    panels = [read(RESULTS / tag / path) for tag in PROFILES]
    for rows in zip(*panels, strict=True):
        for field in ("envelope_sha256", "registry"):
            if field == "registry" and path.name.endswith("denials.json"):
                continue
            require(len({r.pop(field) for r in rows}) == 3, f"reused {field} in {path}")
        a, b, c = map(stable, rows)
        require(a == b == c, f"semantic change in {path}")


def verify_switches(rows, arms, lang):
    expected = {
        "lexical": dict(zip(PANELS, (16, 14, 14, 15)))[lang],
        "dense": 16,
        "structured": 16,
        "hybrid": 16,
    }
    require(len(arms) == 12 and set(arms) == {r["arm"] for r in rows}, "arm names")
    for arm, stats in arms.items():
        samples = [r for r in rows if r["arm"] == arm]
        by_case = {(r["case"], r["epoch"]): r for r in samples}
        require(len(by_case) == len(samples) == stats["n"] == 32, "sample count")
        pairs = [(by_case[i, 0], by_case[i, 1]) for i in range(16)]
        require(all(a["gold"] != b["gold"] for a, b in pairs), "unchanged target")
        for name, field in (("raw", "raw"), ("verified", "value")):
            correct = sum(
                a[field] == a["gold"] and b[field] == b["gold"] for a, b in pairs
            )
            require(correct == stats[name]["switched"], "switch count")
            if arm in expected:
                require(correct == expected[arm], f"{lang} {arm} switches")


def transfer(report):
    require(
        report["weights"]
        == "2b8dc07f8862ebecd49e4c231fc14b7b9efe5b4f1c4a6431d4f20cb11a11c51f",
        "reader pin",
    )
    for archive, pin in (
        (GREEK, "greek_manifest"),
        (ROOT.parent / "bcir-offline-rag-slm67", "original_manifest"),
    ):
        if archive.is_dir():
            inventory_path = archive / "manifest.json"
            require(
                digest(inventory_path.read_bytes()) == report[pin], "prior manifest"
            )
            for name, entry in read(inventory_path)["files"].items():
                raw = (archive / name).read_bytes()
                require(
                    entry == {"bytes": len(raw), "sha256": digest(raw)},
                    f"prior file {name}",
                )
    for index, tag in enumerate(PROFILES):
        here = RESULTS / tag / "transfer"
        receipt = report[tag]
        features = receipt["record_features"]
        require(
            receipt["catalog"]["rows"]
            == features["tables"]["mapped"]
            == (2285, 2802, 3308)[index],
            "catalog count",
        )
        require(features["vocabulary"] == (2444, 2971, 3485)[index], "token count")
        for lang, first in zip(PANELS, (0, 1, 2, 2), strict=True):
            field = features["fields"][lang]
            require(
                field["supported"] == (16 if index >= first else 0), "scalar coverage"
            )
            require(
                field["segmentation"]
                == report[PROFILES[0]]["record_features"]["fields"][lang][
                    "segmentation"
                ],
                "segmentation",
            )
            for suffix, size in (("cases", 384), ("denials", 80)):
                name = f"{lang}-{suffix}.json"
                rows = read(here / name)
                require(len(rows) == size, "panel size")
                if index == 0:
                    paired(Path("transfer") / name)
                if index < 2 and lang in PANELS[:2] and GREEK.is_dir():
                    require(
                        stable(rows) == stable(read(GREEK / "transfer" / tag / name)),
                        f"prior scores {tag} {name}",
                    )
                if suffix == "denials":
                    require(
                        all(
                            r["value"] is None
                            and r["citation"] is None
                            and r["status"] == "abstain"
                            for r in rows
                        ),
                        "denial leak",
                    )
                    continue
                verify_switches(rows, receipt[lang]["arms"], lang)
                for r in rows:
                    if r["value"] is None:
                        require(r["citation"] is None, "dangling citation")
                    else:
                        source = r["citation"]["source"]
                        citation(
                            r, (here / f"{lang}-{r['epoch']}-{source}.tsv").read_bytes()
                        )
    print("Verified 1,536 transfer cases and 320 denials per profile")


def documents(repo, root, *, timetable):
    summary = read(root / "summary.json")
    denied = read(root / "denials.json")
    require(
        len(denied) == summary["denied"] == (75 if timetable else 95)
        and all(
            r["status"] == "abstain" and r["citation"] is None and r["value"] is None
            for r in denied
        ),
        "passage denial leak",
    )
    sources = {}
    if repo and not timetable:
        for kind, (path, sha) in zip(
            ("file", "download", "link"), summary["inputs"], strict=True
        ):
            payload = (repo / path).read_bytes()
            require(digest(payload) == sha, path + " changed")
            sources[kind] = payload
    groups = (
        (("notices", 90),)
        if timetable
        else (
            ("technical-3", 36),
            ("technical-16", 36),
            ("notices", 114),
            ("clarification", 18),
        )
    )
    for key, n in groups:
        rows = read(root / f"{key}.json")
        require(len(rows) == n, key + " size")
        require(set(summary[key]) == {"lexical", "dense", "hybrid"}, "missing group")
        for mode, stats in summary[key].items():
            group = [r for r in rows if r["mode"] == mode]
            require(stats["questions"] == len(group) == n // 3, key + " provider size")
            require(
                stats["retrieved"] == sum(bool(r["rank"]) for r in group),
                key + " evidence",
            )
            require(
                stats["cited"]
                == sum(r["value"] is not None and r["correct"] for r in group),
                key + " citations",
            )
            require(
                stats["first"] == sum(r["rank"] == 1 for r in group)
                and stats["wrong_releases"] == 0,
                key + " incorrect outcome",
            )
            if key == "notices":
                for case in range(4):
                    pair = sorted(
                        (r for r in group if r["case"] == case),
                        key=lambda r: r["epoch"],
                    )
                    require(
                        [r["epoch"] for r in pair] == [0, 1]
                        and all(r["value"] for r in pair)
                        and pair[0]["value"] != pair[1]["value"],
                        "unchanged answer",
                    )
                require(
                    stats["changed_answers"] == 4 and all(r["correct"] for r in group),
                    "notice outcomes",
                )
            for target in ("ambiguous", "abstain"):
                probes = [r for r in group if r["expected"] == target]
                if probes:
                    require(
                        stats["by_target"][target]
                        == {"total": len(probes), "correct": len(probes)}
                        and all(r["correct"] and r["status"] == target for r in probes),
                        key + " withheld cases",
                    )
        for r in rows:
            if r["source"] is not None:
                kind = ("file", "download", "link")[r["source"]]
                a = r["begin"]
                b = a + len(r["anchor"].encode())
                payload = (
                    (root / f"{r['epoch']}-{kind}.txt").read_bytes()
                    if key == "notices"
                    else sources.get(kind)
                )
                if payload is not None:
                    require(payload[a:b] == r["anchor"].encode(), "target source bytes")
                rank = next(
                    (
                        j
                        for j, (source, start, end) in enumerate(r["ranked"], 1)
                        if source == kind and start <= a and end >= b
                    ),
                    None,
                )
                require(rank == r["rank"], "incorrect evidence position")
            require(
                r["correct"] == (r["status"] == r["expected"]),
                "incorrect classification",
            )
            if r["value"] is None:
                require(
                    r["citation"] is None and r["status"] in ("ambiguous", "abstain"),
                    "empty result",
                )
                continue
            c = r["citation"]
            require(
                r["status"] == "passage" and r["rank"] and r["correct"], "wrong release"
            )
            require(
                [c["source"], c["begin"], c["end"]] == r["ranked"][r["rank"] - 1],
                "ranked source",
            )
            require(
                c["begin"] <= r["begin"]
                and r["begin"] + len(r["anchor"].encode()) <= c["end"],
                "anchor range",
            )
            if key == "notices":
                citation(r, (root / f"{r['epoch']}-{c['source']}.txt").read_bytes())
            elif repo:
                citation(r, sources[c["source"]])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--bcir", type=Path, help="BCIR checkout for technical source bytes"
    )
    parser.add_argument(
        "--replay", type=Path, help="fresh output of cyrillic_transfer.py"
    )
    args = parser.parse_args()
    files = read(ROOT / "manifest.json")["files"]
    require(
        files and inventory(ROOT) == files, "missing, unexpected or modified artifact"
    )
    print(f"Verified {len(files)} file digests")
    report = read(RESULTS / "summary.json")
    native = read(ROOT / "native-receipt.json")
    catalog = report[PROFILES[-1]]["catalog"]
    require(
        native["generation"] == catalog["generation"]
        and native["records_sha256"] == catalog["records"],
        "native catalog binding",
    )
    transfer(report)
    for group in ("passages", "cyrillic"):
        for tag in PROFILES:
            root = RESULTS / tag / group
            documents(args.bcir, root, timetable=group == "cyrillic")
            if group == "passages":
                require(
                    read(root / "summary.json")["generation"]
                    == report[tag]["catalog"]["generation"],
                    "passage generation",
                )
            if tag == PROFILES[0]:
                for path in root.glob("*.json"):
                    if path.name != "summary.json":
                        paired(Path(group) / path.name)
            if tag == PROFILES[1] and group == "passages" and GREEK.is_dir():
                compare_prior = GREEK / "passages"
                for path in root.glob("*.json"):
                    if path.name != "summary.json":
                        require(
                            stable(read(path))
                            == stable(read(compare_prior / path.name)),
                            "archived documents",
                        )
    print("Verified 299 passage and 165 timetable outcomes per profile")
    if not args.bcir:
        print("Use --bcir to check bytes in the three technical documents")
    if args.replay:
        compare("results", args.replay)
        print("Replay matched outside timing and RSS fields")


if __name__ == "__main__":
    main()
