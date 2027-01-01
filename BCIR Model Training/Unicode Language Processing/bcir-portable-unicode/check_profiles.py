"""Rebuild the checked alphabets from a local catalog. Run in the BCIR root."""

import argparse
import json
import sys
from pathlib import Path

from verify import PROFILES, require


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path)
    args = parser.parse_args()
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "database/tools")]
    from slm import record_profile as rp

    expected = json.loads((Path(__file__).parent / "forward/run.json").read_bytes())[
        "profiles"
    ]
    rows = rp.records(args.catalog, rp.HANGUL.generation)
    inventory = rp.generation.records.REPERTOIRES
    admitted = refused = 0
    for language, spec in zip(PROFILES, rp.REPERTOIRES, strict=True):
        blocks = {b.replace(" ", "-").lower() for b in inventory[spec.profile]}
        subset = {cp: r for cp, r in rows.items() if r["block"] in blocks}
        require(len(subset) == spec.count, "block inventory " + language)
        merges, _, atomic = rp.alphabet(subset)
        tokenizer = rp.BytePairTokenizer(tuple(merges))
        profile = rp.UnicodeRecordInterface(tokenizer, subset)
        saved = expected[language]
        require(
            profile.spec == spec
            and all(
                saved[k] == getattr(spec, k)
                for k in ("generation", "records", "rows", "count")
            )
            and profile.digest == saved["tokenizer"],
            "binding " + language,
        )
        # Include noncanonical scalars. A decomposition can be outside an
        # earlier inventory, in which case both encoders must refuse it.
        for cp in subset:
            char = chr(cp)
            raw = char.encode()
            normalized = rp.nfc_lf(char)
            if all(c in atomic for c in normalized):
                ids = profile.encode(raw)
                require(
                    ids
                    == profile.encode_reference(raw)
                    == [atomic[c] for c in normalized],
                    f"{language} U+{cp:04X}",
                )
                admitted += 1
            else:
                for encode in (profile.encode_reference, profile.encode):
                    try:
                        encode(raw)
                    except ValueError:
                        continue
                    raise ValueError(f"unexpected admission {language} U+{cp:04X}")
                refused += 1
        require(
            profile.encode(b"\r\nabc\r") == profile.encode_reference(b"\r\nabc\r"),
            language,
        )
    print(
        f"Rebuilt {len(PROFILES)} tokenizers, checked {admitted} admissions and {refused} expected refusals"
    )


if __name__ == "__main__":
    main()
