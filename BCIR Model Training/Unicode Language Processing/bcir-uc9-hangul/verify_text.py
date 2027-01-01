"""Independent checks on AIS-5 token payloads, coverage and lineage. Standard library only."""

import unicodedata

from verify_epochs import canonical, read, require, sha

B1_DATA = "38167770817cb1c887421ad702cb74e86cb631c0809ab4f9d660bd2132430985"
B1_MODEL = "23b115780b31055a86b015b6f15f4de6a49c1070f9a6e03ebd84a1db25ee1e63"
# Includes both sets of boundary digests and the per-token SLM-1 alignment digests.
# Recompute with the BCIR scalar and native runners to compare another build.
TEXT = "4bd3029415528f13edd11de239ceaec55bfe88e0e6cd58279e1dca9a4fccb550"


def b1(root, entry):
    directory = root / "b1"
    path = directory / "data_manifest.json"
    require(sha(path.read_bytes()) == B1_DATA, "B1 manifest drift")
    require(sha((directory / "tokenizer.json").read_bytes()) == B1_MODEL, "B1 model drift")
    manifest = read(path)
    documents = [
        {k: r[k] for k in ("path", "split", "sha256", "tokens", "tokens_sha256")}
        for r in manifest["documents"]
    ]
    require(
        entry
        == dict(
            revision=manifest["revision"], manifest=B1_DATA, tokenizer=B1_MODEL, documents=documents
        )
        and len(documents) == 110
        and sum(d["tokens"] for d in documents) == 2058249,
        "B1 split or token ID digest drift",
    )


def scalars(path):
    # These scalar controls contain only the deterministic inventory prefix.
    parts = {i + 4: bytes([i]) for i in range(256)}
    for a, b, i in read(path)["merges"]:
        require(i == len(parts) + 4 and a in parts and b in parts, "invalid scalar table")
        parts[i] = parts[a] + parts[b]
    result = {}
    for i, raw in parts.items():
        try:
            ch = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue  # A UTF-8 prefix, never a final scalar ID.
        require(len(ch) == 1 and ch not in result, "ambiguous scalar")
        result[ch] = i
    return result


def families(records, ids):
    """Derive all three source and output streams from the Unicode 17 arithmetic."""
    require(len(records) == 1197, "incomplete syllable inventory")
    it = iter(records)
    for base in range(0xAC00, 0xD7A4, 28):
        lead, vowel = divmod((base - 0xAC00) // 28, 21)
        jamo = chr(0x1100 + lead) + chr(0x1161 + vowel)
        composed = "".join(chr(base + t) for t in range(28))

        def expand(prefix):
            return prefix + "".join(prefix + chr(0x11A7 + i) for i in range(1, 28))

        # Each family has 28 syllable clusters in one word. All code
        # points in these patterns occupy three UTF-8 bytes.
        def boundaries(prefix, closed):
            ends = [0] + [prefix + i * closed for i in range(28)]
            stops = [[i, 3 * i] for i in ends]
            return [stops, [stops[0], stops[-1]]]

        for source, widths in (
            (composed, (1, 1)),
            (expand(jamo), (2, 3)),
            (expand(chr(base)), (1, 2)),
        ):
            raw, text, tokens, cuts = next(it)
            require(
                raw == sha(source.encode())
                and text == sha(composed.encode())
                and tokens == [ids[c] for c in composed]
                and cuts == sha(canonical(boundaries(*widths) + boundaries(1, 1))),
                "syllable stream or ID drift",
            )


def verify(root, report, profiles, trial):
    path = root / "text.json"
    data = read(path)
    require(data["schema"] == "bcir.text.v1" and sha(path.read_bytes()) == TEXT, "text ledger")
    b1(root, data["b1"])
    timings = read(root / f"text-timings{trial}.json")
    require(set(data["profiles"]) == set(timings) == set(profiles), "text study scope")
    admitted = refused = 0
    for spec in profiles:
        table = root / "results" / spec / "transfer"
        catalog = report[spec]["catalog"]
        ledger = data["profiles"][spec]
        tokenizer = table / "scalar.json"
        require(
            ledger["generation"] == catalog["generation"]
            and ledger["records"] == catalog["records"]
            and ledger["tokenizer"] == sha(tokenizer.read_bytes()),
            "stale text binding",
        )
        ids = scalars(tokenizer)
        if spec == "hangul-storage-v1":
            families(ledger["syllable_families"], ids)
        else:
            require("syllable_families" not in ledger, "wrong syllable profile")
        captures = sorted(table.glob("*.tsv"))
        require(len(captures) == len(ledger["cases"]) == 162, "missing captures")
        times = iter(timings[spec])
        for p, row in zip(captures, ledger["cases"], strict=True):
            raw = p.read_bytes()
            base = dict(file=p.name, source=sha(raw))
            # A differential check only on the archived, stable fixture characters.
            # The normative Unicode 17 answers and segmentation come from BCIR.
            text = unicodedata.normalize(
                "NFC", raw.decode().replace("\r\n", "\n").replace("\r", "\n")
            )
            if not all(ch in ids for ch in text):
                require(row == dict(**base, outside=True), "outside-profile acceptance")
                refused += 1
                continue
            expected = [ids[ch] for ch in text]
            require(
                row
                == dict(
                    **base,
                    normalized=sha(text.encode()),
                    ids=expected,
                    counts=row["counts"],
                    cuts=row["cuts"],
                    alignment=row["alignment"],
                )
                and len(row["counts"]) == 4
                and all(
                    type(n) is int and 1 <= n <= lim + 1
                    for n, lim in zip(
                        row["counts"], [len(raw.decode())] * 2 + [len(text)] * 2, strict=True
                    )
                )
                and all(len(bytes.fromhex(row[k])) == 32 for k in ("alignment", "cuts")),
                "text payload or boundary drift",
            )
            sample = next(times)
            require(
                sample["file"] == p.name
                and sample["bytes"] == len(raw)
                and all(type(sample[k]) is int and sample[k] > 0 for k in ("scalar", "native")),
                "timing mismatch",
            )
            admitted += 1
        require(next(times, None) is None, "extra text timing")
    print(
        f"Verified 110 B1 document digests, {admitted} scalar token streams and {refused} inventory refusals"
    )
