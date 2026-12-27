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


def transfer():
    baseline = ROOT.parent / "bcir-offline-rag-slm67"
    here = ROOT / "transfer"
    report = read(here / "transfer.json")
    require(
        report["weights"]
        == "2b8dc07f8862ebecd49e4c231fc14b7b9efe5b4f1c4a6431d4f20cb11a11c51f",
        "reader pin",
    )
    if baseline.is_dir():
        require(
            digest((baseline / "manifest.json").read_bytes())
            == report["baseline_manifest"],
            "baseline inventory",
        )
    for language in ("Latin", "Greek"):
        for suffix, size in (("cases", 384), ("denials", 80)):
            name = f"{language}-{suffix}.json"
            before = read(here / "latin-v5" / name)
            after = read(here / "latin-greek-v1" / name)
            if baseline.is_dir():
                require(
                    stable(before) == stable(read(baseline / name)), name + " baseline"
                )
            require(len(before) == len(after) == size, "panel size")
            for a, b in zip(before, after, strict=True):
                require(
                    a.pop("envelope_sha256") != b.pop("envelope_sha256"),
                    "unchanged envelope",
                )
                if suffix == "cases":
                    require(
                        a.pop("registry") != b.pop("registry"), "unchanged registry"
                    )
                else:
                    require(a["value"] is None and a["citation"] is None, "denial leak")
                require(
                    stable(a) == stable(b), "changed prediction, citation or verdict"
                )
                for panel, r in (("latin-v5", a), ("latin-greek-v1", b)):
                    if r["value"] is not None:
                        cap = (
                            here
                            / panel
                            / f"{language}-{r['epoch']}-{r['citation']['source']}.tsv"
                        )
                        citation(r, cap.read_bytes())
    print("Paired transfer verified across 768 cases and 160 denials per generation")


def documents(repo):
    root = ROOT / "passages"
    summary = read(root / "summary.json")
    denied = read(root / "denials.json")
    require(
        len(denied) == 95
        and all(
            r["status"] == "abstain" and r["citation"] is None and r["value"] is None
            for r in denied
        ),
        "passage denial leak",
    )
    sources = {}
    if repo:
        for kind, (path, sha) in zip(
            ("file", "download", "link"), summary["inputs"], strict=True
        ):
            payload = (repo / path).read_bytes()
            require(digest(payload) == sha, path + " changed")
            sources[kind] = payload
    for key, n in (
        ("technical-3", 36),
        ("technical-16", 36),
        ("notices", 114),
        ("clarification", 18),
    ):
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
    print(
        "Passage outcomes verified",
        "including the three BCIR source files"
        if repo
        else "(use --bcir to recheck the three source files)",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bcir", type=Path)
    parser.add_argument("--transfer", type=Path)
    parser.add_argument("--passages", type=Path)
    args = parser.parse_args()
    files = read(ROOT / "manifest.json")["files"]
    require(
        files and inventory(ROOT) == files, "missing, unexpected or modified artifact"
    )
    print(f"Verified {len(files)} file digests")
    transfer()
    documents(args.bcir)
    for key in ("transfer", "passages"):
        path = getattr(args, key)
        if path:
            compare(key, path)
            print(key, "replay matched outside measurement fields")


if __name__ == "__main__":
    main()
