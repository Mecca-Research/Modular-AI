"""Verify the archive with Python's standard library. Optionally compare a fresh replay."""

import argparse
import hashlib
import json
from pathlib import Path

import verify_training
import verify_epochs
import verify_query
import verify_batch
import verify_join
import verify_text
import reader_diagnostic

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
        and not {"__pycache__", ".ruff_cache"}.intersection(path.relative_to(root).parts)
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
            saved, fresh = stable(read(a)), stable(read(b))
            if directory == "results" and path == Path("summary.json"):
                scope = saved.pop("reused_tibetan_profiles")
                require(
                    fresh.pop("reused_tibetan_profiles", scope) == scope, "different reuse scope"
                )
            require(saved == fresh, f"result drift in {path}")
        else:
            require(a.read_bytes() == b.read_bytes(), f"byte drift in {path}")


def citation(record, payload):
    c = record["citation"]
    require(c["sha256"] == digest(payload), "source digest")
    require(0 <= c["begin"] < c["end"] <= len(payload), "source range")
    require(payload[c["begin"] : c["end"]] == record["value"].encode(), "source span")


PROFILES = (
    "latin-v5",
    "latin-greek-v1",
    "latin-greek-cyrillic-v1",
    "latin-greek-cyrillic-armenian-v1",
    "latin-greek-cyrillic-armenian-georgian-v1",
    "latin-greek-cyrillic-armenian-georgian-hebrew-v1",
    "latin-greek-cyrillic-armenian-georgian-hebrew-arabic-v1",
    "latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-v1",
    "latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-v1",
    "latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-v1",
    "latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-devanagari-v1",
    "latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-devanagari-bengali-v1",
    "latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-devanagari-bengali-gurmukhi-v1",
    "latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-devanagari-bengali-gurmukhi-gujarati-v1",
    "latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-devanagari-bengali-gurmukhi-gujarati-odia-v1",
    "latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-devanagari-bengali-gurmukhi-gujarati-odia-tamil-v1",
    "latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-devanagari-bengali-gurmukhi-gujarati-odia-tamil-telugu-v1",
    "latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-devanagari-bengali-gurmukhi-gujarati-odia-tamil-telugu-kannada-v1",
    "latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-devanagari-bengali-gurmukhi-gujarati-odia-tamil-telugu-kannada-malayalam-v1",
    "latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-devanagari-bengali-gurmukhi-gujarati-odia-tamil-telugu-kannada-malayalam-sinhala-v1",
    "latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-devanagari-bengali-gurmukhi-gujarati-odia-tamil-telugu-kannada-malayalam-sinhala-thai-v1",
    "latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-devanagari-bengali-gurmukhi-gujarati-odia-tamil-telugu-kannada-malayalam-sinhala-thai-lao-v1",
    "latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-devanagari-bengali-gurmukhi-gujarati-odia-tamil-telugu-kannada-malayalam-sinhala-thai-lao-tibetan-v1",
    "hangul-storage-v1",
)
PANELS = (
    "Latin",
    "Greek",
    "Cyrillic",
    "Mixed",
    "Armenian",
    "Georgian",
    "Lookalikes",
    "Hebrew",
    "Arabic",
    "Bidirectional",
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
)
RESULTS = ROOT / "results"
CYRILLIC = ROOT.parent / "bcir-uc9-cyrillic"
GEORGIAN = ROOT.parent / "bcir-uc9-armenian-georgian"
ARABIC = ROOT.parent / "bcir-uc9-hebrew-arabic"
SYRIAC = ROOT.parent / "bcir-uc9-syriac"
THAANA = ROOT.parent / "bcir-uc9-thaana"
NKO = ROOT.parent / "bcir-uc9-nko"
DEVANAGARI = ROOT.parent / "bcir-uc9-devanagari"
BENGALI = ROOT.parent / "bcir-uc9-bengali"
GURMUKHI = ROOT.parent / "bcir-uc9-gurmukhi"
GUJARATI = ROOT.parent / "bcir-uc9-gujarati"
ODIA = ROOT.parent / "bcir-uc9-odia"
TAMIL = ROOT.parent / "bcir-uc9-tamil"
TELUGU = ROOT.parent / "bcir-uc9-telugu"
KANNADA = ROOT.parent / "bcir-uc9-kannada"
MALAYALAM = ROOT.parent / "bcir-uc9-malayalam"
SINHALA = ROOT.parent / "bcir-uc9-sinhala"
THAI = ROOT.parent / "bcir-uc9-thai"
LAO = ROOT.parent / "bcir-uc9-lao"
TIBETAN = ROOT.parent / "bcir-uc9-tibetan"
PRIOR = TIBETAN / "results"


def paired(path):
    """Require new bindings but identical answers, ranks, scores and source spans."""
    panels = [read(RESULTS / tag / path) for tag in PROFILES]
    for rows in zip(*panels, strict=True):
        for field in ("envelope_sha256", "registry"):
            if field == "registry" and path.name.endswith("denials.json"):
                continue
            require(
                len({r.pop(field) for r in rows}) == len(PROFILES),
                f"reused {field} in {path}",
            )
        baseline = stable(rows[0])
        require(all(stable(r) == baseline for r in rows[1:]), f"semantic change in {path}")


def verify_switches(rows, arms, lang):
    expected = {
        "lexical",
        "dense",
        "structured",
        "hybrid",
        "correct_first",
        "correct_last",
        "exact",
        "none",
        "reversed",
        "shuffled",
        "wrong_relation",
        "wrong_subject",
    }
    require(set(arms) == expected, f"missing {lang} arm")
    require(len(arms) == 12 and set(arms) == {r["arm"] for r in rows}, "arm names")
    for arm, stats in arms.items():
        samples = [r for r in rows if r["arm"] == arm]
        by_case = {(r["case"], r["epoch"]): r for r in samples}
        require(len(by_case) == len(samples) == stats["n"] == 32, "sample count")
        pairs = [(by_case[i, 0], by_case[i, 1]) for i in range(16)]
        require(all(a["gold"] != b["gold"] for a, b in pairs), "unchanged target")
        for name, field in (("raw", "raw"), ("verified", "value")):
            correct = sum(a[field] == a["gold"] and b[field] == b["gold"] for a, b in pairs)
            require(correct == stats[name]["switched"], "switch count")
            require(
                sum(r[field] is None for r in samples) == stats[name]["abstained"]
                and sum(r[field] == r["gold"] for r in samples) == stats[name]["correct"]
                and sum(b[field] == a["gold"] for a, b in pairs) == stats[name]["stale"],
                f"{lang} {arm} choices",
            )
        require(
            sum(r["rank"] == 1 for r in samples) == stats["evidence_first"]
            and sum(bool(r["rank"]) for r in samples) == stats["evidence_any"],
            "evidence ranks",
        )


def transfer(report):
    require(
        report["weights"] == "2b8dc07f8862ebecd49e4c231fc14b7b9efe5b4f1c4a6431d4f20cb11a11c51f",
        "reader pin",
    )
    for archive, pin in (
        (ROOT.parent / "bcir-uc9-greek-transfer", "greek_manifest"),
        (CYRILLIC, "cyrillic_manifest"),
        (GEORGIAN, "georgian_manifest"),
        (ARABIC, "arabic_manifest"),
        (SYRIAC, "syriac_manifest"),
        (THAANA, "thaana_manifest"),
        (NKO, "nko_manifest"),
        (DEVANAGARI, "devanagari_manifest"),
        (BENGALI, "bengali_manifest"),
        (GURMUKHI, "gurmukhi_manifest"),
        (GUJARATI, "gujarati_manifest"),
        (ODIA, "odia_manifest"),
        (TAMIL, "tamil_manifest"),
        (TELUGU, "telugu_manifest"),
        (KANNADA, "kannada_manifest"),
        (MALAYALAM, "malayalam_manifest"),
        (SINHALA, "sinhala_manifest"),
        (THAI, "thai_manifest"),
        (LAO, "lao_manifest"),
        (TIBETAN, "tibetan_manifest"),
        (ROOT.parent / "bcir-offline-rag-slm67", "original_manifest"),
    ):
        require(archive.is_dir(), f"missing archive {archive.name}")
        inventory_path = archive / "manifest.json"
        require(digest(inventory_path.read_bytes()) == report[pin], "prior manifest")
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
            == (
                2285,
                2802,
                3308,
                3399,
                3573,
                3661,
                5065,
                5153,
                5203,
                5265,
                5435,
                5531,
                5611,
                5702,
                5793,
                5865,
                5966,
                6058,
                6176,
                6287,
                6374,
                6457,
                6668,
                18291,
            )[index],
            "catalog count",
        )
        catalog = receipt["catalog"]
        require(
            catalog["rows"] + catalog["remaining_der_rows"]
            == (4096 if index < 6 else 8192 if index < 23 else 5 * 4096)
            and catalog["der_bytes"] + catalog["remaining_der_bytes"]
            == (1048576 if index < 23 else 16 * 1048576 + 2048 + 16),
            "DER limits",
        )
        tokenizer = read(here / "scalar.json")
        require(
            features["vocabulary"]
            == 256 + len(tokenizer["special_tokens"]) + len(tokenizer["merges"])
            and tokenizer["normalization"] == "NFC+LF@17.0.0:" + catalog["generation"]
            and tokenizer["records"] == catalog["records"],
            "tokenizer binding",
        )
        captures = list(here.glob("*.tsv"))
        require(
            len(captures) == 162
            and all(
                p.read_bytes() == (RESULTS / PROFILES[0] / "transfer" / p.name).read_bytes()
                for p in captures
            ),
            "capture drift",
        )
        if index == 23:
            require(
                receipt["projected"]["hangul_top"]
                == [
                    "U+1100",
                    "U+1101",
                    "U+1102",
                    "U+1103",
                    "U+1104",
                    "U+1105",
                    "U+1106",
                    "U+1107",
                    "U+1108",
                    "U+1109",
                ],
                "wrong Hangul projection",
            )
            native = read(ROOT / "native-hangul.json")
            require(
                native["generation"] == catalog["generation"]
                and native["records_sha256"] == catalog["records"]
                and catalog["der_bytes"] == 1991206
                and catalog["manifest_bytes"] == 236444
                and catalog["joint_cells"] == 5122
                and catalog["joint_cross_product"] == 17733,
                "native receipt or catalog extent",
            )
        else:
            require(receipt["tibetan_control"] == 15828, "Tibetan control count")
            if index < 22:
                require(receipt["lao_control"] == 15199, "Lao control count")
            if index < 21:
                require(receipt["thai_control"] == 14570, "Thai control count")
            if index < 20:
                require(receipt["sinhala_control"] == 13941, "Sinhala control count")
            if index < 19:
                require(receipt["malayalam_control"] == 13312, "Malayalam control count")
            if index < 18:
                require(receipt["kannada_control"] == 12683, "Kannada control count")
            if index < 17:
                require(receipt["telugu_control"] == 12054, "Telugu control count")
            if index < 16:
                require(receipt["tamil_control"] == 11425, "Tamil control count")
            if index < 15:
                require(receipt["odia_control"] == 10796, "Odia control count")
            if index < 14:
                require(receipt["gujarati_control"] == 10167, "Gujarati control count")
            if index < 13:
                require(receipt["gurmukhi_control"] == 9538, "Gurmukhi control count")
            if index < 12:
                require(receipt["bengali_control"] == 8909, "Bengali control count")
            if index < 11:
                require(receipt["devanagari_control"] == 8280, "Devanagari control count")
            if index < 10:
                require(receipt["nko_control"] == 7651, "NKo control count")
            if index < 9:
                require(receipt["thaana_control"] == 7022, "Thaana control count")
            if index < 8:
                require(receipt["syriac_control"] == 6393, "Syriac control count")
            if index < 7:
                require(receipt["arabic_control"] == 5764, "Arabic control count")
            prior = read(PRIOR / "summary.json")[tag]
            require(stable(prior["catalog"]) == stable(catalog), "changed control inventory")
            for key, value in prior["projected"].items():
                require(receipt["projected"][key] == value, "prior projection")
            for name in ("scalar.json", "features.safetensors", "categories.q8.json"):
                require(
                    (here / name).read_bytes() == (PRIOR / tag / "transfer" / name).read_bytes(),
                    "changed control artifact",
                )
        for script, first in (
            ("armenian", 3),
            ("georgian", 4),
            ("hebrew", 5),
            ("arabic", 6),
            ("syriac", 7),
            ("thaana", 8),
            ("nko", 9),
            ("devanagari", 10),
            ("bengali", 11),
            ("gurmukhi", 12),
            ("gujarati", 13),
            ("odia", 14),
            ("tamil", 15),
            ("telugu", 16),
            ("kannada", 17),
            ("malayalam", 18),
            ("sinhala", 19),
            ("thai", 20),
            ("lao", 21),
            ("tibetan", 22),
            ("hangul", 23),
        ):
            require(
                len(receipt["projected"][script + "_top"]) == (10 if index >= first else 0),
                "filtered results",
            )
        require(receipt["projected"]["q15"] == [-5525, -22283, 17325, 15700], "projection")
        for lang, first in zip(
            PANELS,
            (
                0,
                1,
                2,
                2,
                3,
                4,
                4,
                5,
                6,
                6,
                7,
                8,
                9,
                10,
                11,
                12,
                13,
                14,
                15,
                16,
                17,
                18,
                19,
                20,
                21,
                22,
                23,
            ),
            strict=True,
        ):
            field = features["fields"][lang]
            require(field["supported"] == (16 if index >= first else 0), "scalar coverage")
            require(
                field["segmentation"]
                == report[PROFILES[0]]["record_features"]["fields"][lang]["segmentation"],
                "segmentation",
            )
            for suffix, size in (("cases", 384), ("denials", 80)):
                name = f"{lang}-{suffix}.json"
                rows = read(here / name)
                require(len(rows) == size, "panel size")
                if index == 0:
                    paired(Path("transfer") / name)
                if index < 23 and lang in PANELS[:-1]:
                    require(
                        stable(rows) == stable(read(PRIOR / tag / "transfer" / name)),
                        f"prior scores {tag} {name}",
                    )
                if suffix == "denials":
                    require(
                        sorted((r["reason"], r["epoch"]) for r in rows)
                        == sorted(
                            [
                                ("ungranted", 0),
                                ("ungranted", 1),
                                ("stale", 0),
                                ("stale", 1),
                                ("revoked", 1),
                            ]
                            * 16
                        ),
                        "missing grant or revision check",
                    )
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
                        require(
                            r["value"] == r["gold"] and r["status"] == "supported",
                            "wrong release",
                        )
                        source = r["citation"]["source"]
                        citation(r, (here / f"{lang}-{r['epoch']}-{source}.tsv").read_bytes())
    print("Verified 10,368 transfer cases and 2,160 denials per profile")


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
        for kind, (path, sha) in zip(("file", "download", "link"), summary["inputs"], strict=True):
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
                stats["cited"] == sum(r["value"] is not None and r["correct"] for r in group),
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
                        and pair[0]["value"] != pair[1]["value"]
                        and pair[0]["citation"]["revision"] != pair[1]["citation"]["revision"],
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
                        stats["by_target"][target] == {"total": len(probes), "correct": len(probes)}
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
            require(r["status"] == "passage" and r["rank"] and r["correct"], "wrong release")
            require(
                [c["source"], c["begin"], c["end"]] == r["ranked"][r["rank"] - 1],
                "ranked source",
            )
            require(
                c["begin"] <= r["begin"] and r["begin"] + len(r["anchor"].encode()) <= c["end"],
                "anchor range",
            )
            if key == "notices":
                citation(r, (root / f"{r['epoch']}-{c['source']}.txt").read_bytes())
            elif repo:
                citation(r, sources[c["source"]])


def lexical():
    """Rebuild the tied sets and verify each answer against the logical capture."""
    report = read(ROOT / "lexical.json")
    require(set(report) == {PROFILES[0], PROFILES[-1]}, "diagnostic profiles")

    key = reader_diagnostic.key

    def buckets(fields):
        return sorted(hashlib.sha256(s.encode()).digest()[0] % 128 for s in key(fields))

    for tag, rows in report.items():
        root = RESULTS / tag / "transfer"
        controls = {
            (r["epoch"], r["case"]): r
            for r in read(root / "Hangul-cases.json")
            if r["arm"] == "lexical"
        }
        measurements = {(r["epoch"], r["case"], r["k"]): r for r in rows}
        require(len(measurements) == len(rows) == 96, "diagnostic cases")
        for epoch in range(2):
            raw = {
                source: (root / f"Hangul-{epoch}-{source}.tsv").read_bytes()
                for source in ("file", "download", "link")
            }
            pairs = [
                line.split("\t")
                for payload in raw.values()
                for line in payload.decode().splitlines()
            ]
            misses = {3: [], 4: [], 8: []}
            for case in range(16):
                expected = controls[epoch, case]
                shallow = measurements[epoch, case, 3]
                require(
                    all(
                        shallow[f] == expected[f]
                        for f in (
                            "raw",
                            "rows",
                            "value",
                            "citation",
                            "status",
                            "scores",
                            "envelope_sha256",
                        )
                    ),
                    "changed original lexical result",
                )
                query = key(expected["query"])
                tied = [
                    i for i, fields in enumerate(pairs) if buckets(fields[:2]) == buckets(query)
                ]
                (target,) = [i for i in tied if key(pairs[i][:2]) == query]
                require(pairs[target][2] == expected["gold"], "wrong diagnostic target")
                prefix = []
                for depth in misses:
                    row = measurements[epoch, case, depth]
                    ranked = row["rows"]
                    require(
                        len(set(ranked)) == len(ranked) == len(row["scores"]) == depth
                        and ranked[: len(prefix)] == prefix
                        and all(0 <= i < len(pairs) for i in ranked),
                        "invalid ranking or prefix",
                    )
                    require(
                        tied == row["tied"] and ranked[: len(tied)] == tied[:depth],
                        "wrong tied set",
                    )
                    prefix = ranked
                    if target not in ranked:
                        require(
                            row["value"] is None
                            and row["raw"] is None
                            and row["citation"] is None
                            and row["status"] == "abstain",
                            "unsupported answer",
                        )
                        misses[depth].append(case)
                    else:
                        require(
                            row["value"] == expected["gold"]
                            and row["raw"] == expected["gold"]
                            and max(row["scores"]) >= 0.5
                            and row["status"] == "supported",
                            "unverified diagnostic answer",
                        )
                        citation(row, raw[row["citation"]["source"]])
            require(misses == {3: [2, 10, 11], 4: [], 8: []}, "unexpected depth results")
    print("Verified 192 separate depth probes, including the Hangul lexical ties")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--bcir",
        type=Path,
        help="BCIR checkout containing the three technical documents",
    )
    parser.add_argument(
        "--replay", type=Path, help="fresh output of hebrew_arabic_transfer.py --hangul"
    )
    parser.add_argument("--training", type=Path, help="fresh rtl_prealign.py --hangul output")
    parser.add_argument("--lexical", type=Path, help="fresh thaana_lexical.py --hangul output")
    args = parser.parse_args()
    manifest = read(ROOT / "manifest.json")
    require(
        manifest["schema"] == "bcir.uc9-hangul.v1"
        and len(bytes.fromhex(manifest["bcir"])) == 20
        and manifest["bcir"] in (ROOT / "README.md").read_text(encoding="utf-8"),
        "wrong archive or BCIR source revision",
    )
    files = manifest["files"]
    require(files and inventory(ROOT) == files, "missing, unexpected or modified artifact")
    print(f"Verified {len(files)} file digests")
    report = read(RESULTS / "summary.json")
    require(
        report["arabic_manifest"]
        == "f1808cbb37d8b52402418165870f846a74864f752764c75146e65a1f6e226635",
        "wrong reference study",
    )
    require(
        report["syriac_manifest"]
        == "7e956a045a3a3cb01bde79927a744fa9ac3fa0405fd69e51250823f21e8bcb66",
        "wrong Syriac study",
    )
    require(
        report["thaana_manifest"]
        == "17e92345e692d8dea99ded2af7e4b34a7202fbb6ed4cc60b056e501b4bfaa6db",
        "wrong Thaana study",
    )
    require(
        report["nko_manifest"]
        == "eb9f905b67748209da5b6f653f4eb03e25de8b3917110340abbbd545e2080a88",
        "wrong NKo study",
    )
    require(
        report["devanagari_manifest"]
        == "d34571f94562dcaffd95591664a77ee7341bad57c2b8398823aad880d29073ed",
        "wrong Devanagari study",
    )
    require(
        report["bengali_manifest"]
        == "d12989a7d226e62dd2e928511ce59551c543ed9ada65d80f7c0e306f7341057d",
        "wrong Bengali study",
    )
    require(
        report["gurmukhi_manifest"]
        == "e54d45eee21f9a390b9456906c1b14c82529162a651f210621fc506327f4b57c",
        "wrong Gurmukhi study",
    )
    require(
        report["gujarati_manifest"]
        == "de0989010e757de236e0b3d4e943feeb3a4287af3b900bb93ea9e76157d35277",
        "wrong Gujarati study",
    )
    require(
        report["odia_manifest"]
        == "0307998793908a553403b93ff0419d29e98236b7506a3a86e3b1abbdee53b2d6",
        "wrong Odia study",
    )
    require(
        report["tamil_manifest"]
        == "2cbf404fb69fb5f674bd73a31b88dde3c9f568757e4cc548fd7e0cfd73156a58",
        "wrong Tamil study",
    )
    require(
        report["telugu_manifest"]
        == "82646717ec5a7c5d61346809c1f98bcba29b8c09ba5acb6f3254119e113be6c2",
        "wrong Telugu study",
    )
    require(
        report["kannada_manifest"]
        == "ba8e56147b9b52a01fd219fafb58a1ad240d2f68eedef81108e28d3cca273103",
        "wrong Kannada study",
    )
    require(
        report["malayalam_manifest"]
        == "b5b79402674d7277ab93f9fbb74c3f8a528ed43ecca8d93d02984bea7934f789",
        "wrong Malayalam study",
    )
    require(
        report["sinhala_manifest"]
        == "ad721f3020e5193ba04a8c00a934af6207457e63343166b0990984ca928ac2e7",
        "wrong Sinhala study",
    )
    require(
        report["thai_manifest"]
        == "639cef443386239cdb89752f7ee841f33f28128e6a5eccebb799f5fb70f50385"
        and report["lao_manifest"]
        == "56cfe0060df20439bdcd863df520e7424a450891490801b1b082263053b46670"
        and report["tibetan_manifest"]
        == "84639214e263331e2d79782f9e0794bfd0585d5ccc1b44750cfdff6b3d1cb540"
        and report["reused_tibetan_profiles"] == list(PROFILES[:-2]),
        "wrong Thai, Lao or Tibetan study or control scope",
    )
    transfer(report)
    for name, entry in read(TIBETAN / "manifest.json")["files"].items():
        path = Path(name)
        if len(path.parts) > 2 and path.parts[0] == "results" and path.parts[1] in PROFILES[:-2]:
            require(files[name] == entry, "changed bytes in pinned controls")
    print("Verified original file bytes on all 22 reused profiles")
    verify_training.verify(
        ROOT, report[PROFILES[-1]], RESULTS / PROFILES[-1] / "transfer" / "scalar.json"
    )
    for trial in ("", "-two"):
        verify_epochs.verify(ROOT, report, PROFILES, args.bcir, trial)
        verify_query.verify(ROOT, PROFILES, trial)
        verify_batch.verify(ROOT, PROFILES, trial)
        verify_join.verify(ROOT, report, PROFILES, trial)
        verify_text.verify(ROOT, report, PROFILES, trial)
    lexical()
    require(
        reader_diagnostic.run(RESULTS / PROFILES[0] / "transfer")
        == read(ROOT / "reader-diagnostic.json"),
        "reader sensitivity drift",
    )
    print(
        "Verified 128 single-candidate reader controls, 320 overlap scores and 128 district controls"
    )
    for folder in (
        "passages",
        "cyrillic",
        "armenian",
        "georgian",
        "hebrew",
        "arabic",
        "syriac",
        "thaana",
        "nko",
        "devanagari",
        "bengali",
        "gurmukhi",
        "gujarati",
        "odia",
        "tamil",
        "telugu",
        "kannada",
        "malayalam",
        "sinhala",
        "thai",
        "lao",
        "tibetan",
        "hangul",
    ):
        for index, tag in enumerate(PROFILES):
            root = RESULTS / tag / folder
            documents(args.bcir, root, timetable=folder != "passages")
            if folder == "passages":
                require(
                    read(root / "summary.json")["generation"]
                    == report[tag]["catalog"]["generation"],
                    "passage binding",
                )
            for path in root.glob("*.json"):
                if path.name == "summary.json":
                    continue
                if index == 0:
                    paired(Path(folder) / path.name)
                if index < 23 and folder != "hangul":
                    require(
                        stable(read(path)) == stable(read(PRIOR / tag / folder / path.name)),
                        "legacy passages",
                    )
    print("Verified 299 prior passage cases and twenty-two sets of 165 notice outcomes per profile")
    if not args.bcir:
        print("Use --bcir to recheck the technical source bytes")
    if args.training:
        require(inventory(ROOT / "prealign") == inventory(args.training), "training drift")
        print("Training replay matched every byte")
    if args.lexical:
        require(
            (ROOT / "lexical.json").read_bytes() == args.lexical.read_bytes(), "diagnostic drift"
        )
        print("Lexical diagnostic matched every byte")
    if args.replay:
        compare("results", args.replay)
        print("Replay matched outside timing and peak RSS")


if __name__ == "__main__":
    main()
