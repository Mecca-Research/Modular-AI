#!/usr/bin/env python3
"""Stage 0: Haswell-EP UC-8b native benchmark + document-disjoint 6-split corpus
+ dual V=8192 tokenizer build (raw_bpe_v1 vs UC-8b scalar-aligned byte_bpe.v2)
+ 256 KiB per-token UC-8b feature LUT (true & seeded shuffled control).
"""

from __future__ import annotations

import hashlib
import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

STUDY_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = STUDY_DIR / "src"
RES_DIR = STUDY_DIR / "results"
MODULAR_ROOT = STUDY_DIR.parent.parent
BCIR_ROOT = Path(os.environ.get("BCIR_ROOT", str(MODULAR_ROOT.parent / "Binary-Correspondence-Intermediate-Representation")))
BCIR_C = BCIR_ROOT / "runtime" / "c"
CACHE_DIR = Path(os.environ.get("BCIR_UC_SLM_CACHE", "/home/antigravity/.cache/bcir_uc_slm_study"))
UC_NATIVE_DIR = CACHE_DIR / "unicode-native"
SHARD_DIR = CACHE_DIR / "shards"
BIN_DIR = CACHE_DIR / "bin"

sys.path.insert(0, str(BCIR_ROOT))
from bcir.hosted.training.unicode_native import NativeUnicode, library  # noqa: E402


def sanitize_utf8(raw: bytes) -> str:
    txt = raw.decode("utf-8", errors="ignore")
    # Remove NUL and control characters except tab/newline/CR so strict UTF-8 / UC-8b passes cleanly
    return "".join(ch for ch in txt if ch in "\n\r\t" or ord(ch) >= 0x20)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def non_ascii_density(txt: str) -> float:
    if not txt:
        return 0.0
    n_non = sum(1 for ch in txt if ord(ch) >= 128)
    return n_non / len(txt)


def make_diacritic_perturbation(txt: str, uc_engine: NativeUnicode) -> tuple[str, dict]:
    """Deterministic unseen UTS #10 diacritic/NFD perturbation (12% of ASCII Latin letters).
    Every substituted character is verified via UC-8b BCIR_UC_KEY to have identical Level-1 weight!"""
    # Mix of composed NFC Latin-Extended & NFD combining-mark sequences (tests NFC+LF + UCA!)
    diac_map = {
        "a": "a\u0301",  # NFD a + combining acute -> NFC á (same UCA L1 as 'a')
        "e": "\u00e9",   # é (same UCA L1 as 'e')
        "i": "i\u0302",  # NFD i + circumflex -> NFC î (same UCA L1 as 'i')
        "o": "\u00f6",   # ö (same UCA L1 as 'o')
        "u": "\u00fc",   # ü (same UCA L1 as 'u')
        "c": "\u00e7",   # ç (same UCA L1 as 'c')
        "n": "\u00f1",   # ñ (same UCA L1 as 'n')
        "A": "A\u0300",  # NFD A + grave -> NFC À (same UCA L1 as 'a')
        "E": "\u00c9",   # É
        "O": "\u00d6",   # Ö
    }
    # Verify via UC-8b native engine that every mapping preserves exact UCA Level-1 primary weight!
    for base, repl in diac_map.items():
        k_base = uc_engine.run("key", base)
        k_repl = uc_engine.run("key", repl)
        l1_base = k_base[: k_base.index(0)] if 0 in k_base else k_base
        l1_repl = k_repl[: k_repl.index(0)] if 0 in k_repl else k_repl
        assert l1_base == l1_repl, f"UCA L1 mismatch for {base!r} -> {repl!r}: {l1_base} != {l1_repl}"

    out = []
    n_eligible = 0
    n_perturbed = 0
    rng = 0xD1AC171C12345678
    for ch in txt:
        if ch in diac_map:
            n_eligible += 1
            rng = (rng * 6364136223846793005 + 1442695040888963407) & ((1 << 64) - 1)
            if ((rng >> 33) % 100) < 12:
                out.append(diac_map[ch])
                n_perturbed += 1
                continue
        out.append(ch)
    res = "".join(out)
    return res, {
        "eligible_chars": n_eligible,
        "perturbed_chars": n_perturbed,
        "perturbation_pct": round(100.0 * n_perturbed / max(1, n_eligible), 2),
        "uca_l1_invariance_verified_by_uc8b": True,
    }


def make_homoglyph_perturbation(txt: str, uc_engine: NativeUnicode) -> tuple[str, dict]:
    """Deterministic unseen UTS #39 Cyrillic/Greek homoglyph attack (12% of eligible ASCII letters).
    Every substituted character is verified via UC-8b BCIR_UC_INTERNAL to preserve exact skeleton!"""
    hom_map = {
        "a": "\u0430",  # Cyrillic small a
        "c": "\u0441",  # Cyrillic small es
        "e": "\u0435",  # Cyrillic small ie
        "i": "\u0456",  # Cyrillic small byelorussian-ukrainian i
        "o": "\u043e",  # Cyrillic small o
        "p": "\u0440",  # Cyrillic small er
        "s": "\u0455",  # Cyrillic small dze
        "x": "\u0445",  # Cyrillic small ha
        "y": "\u0443",  # Cyrillic small u
        "A": "\u0410",  # Cyrillic capital A
        "E": "\u0415",  # Cyrillic capital IE
        "O": "\u041e",  # Cyrillic capital O
        "P": "\u0420",  # Cyrillic capital ER
        "C": "\u0421",  # Cyrillic capital ES
        "T": "\u0422",  # Cyrillic capital TE
        "H": "\u041d",  # Cyrillic capital EN
    }
    for base, repl in hom_map.items():
        sk_base = uc_engine.run("internal", base)
        sk_repl = uc_engine.run("internal", repl)
        assert sk_base == sk_repl, f"UTS #39 skeleton mismatch for {base!r} -> {repl!r}: {sk_base!r} != {sk_repl!r}"

    out = []
    n_eligible = 0
    n_perturbed = 0
    rng = 0x4040614F98765432
    for ch in txt:
        if ch in hom_map:
            n_eligible += 1
            rng = (rng * 6364136223846793005 + 1442695040888963407) & ((1 << 64) - 1)
            if ((rng >> 33) % 100) < 12:
                out.append(hom_map[ch])
                n_perturbed += 1
                continue
        out.append(ch)
    res = "".join(out)
    return res, {
        "eligible_chars": n_eligible,
        "perturbed_chars": n_perturbed,
        "perturbation_pct": round(100.0 * n_perturbed / max(1, n_eligible), 2),
        "uts39_skeleton_invariance_verified_by_uc8b": True,
    }


def benchmark_uc8b_on_haswell(uc_engine: NativeUnicode) -> dict:
    """Measure UC-8b native C vs pure Python oracle on this Haswell-EP Xeon host."""
    sys.path.insert(0, str(BCIR_ROOT / "training" / "tools" / "unicode"))
    from bcir.hosted.training import unicode_normalize, unicode_segment  # noqa: E402

    ascii_fix = ("int bcir_tensor_mm(const float *a, const float *b, float *c, size_t n) { return 0; }\n" * 120)
    mixed_fix = (
        "BCIR Unicode 17.0: cafe\u0301 vs caf\u00e9, \u03b1+\u03b2=\u03b3, \u2200x\u2208\u211d: x\u2264y \u2192 z, "
        "homoglyph \u0430\u0435\u043e\u0440\u0441\u0445, emoji \U0001f468\u200d\U0001f4bb, CRLF\r\n"
    ) * 80
    ascii_b = ascii_fix.encode("utf-8")
    mixed_b = mixed_fix.encode("utf-8")

    def bench(fn, reps=25):
        # Warmup
        for _ in range(3):
            fn()
        ts = []
        for _ in range(reps):
            t0 = time.perf_counter_ns()
            fn()
            ts.append((time.perf_counter_ns() - t0) / 1e3)  # microseconds
        return round(statistics.median(ts), 1)

    seg_py = unicode_segment.packaged().utf8_boundaries
    py_nfc = bench(lambda: unicode_normalize.nfc_lf(mixed_fix), reps=15)
    na_nfc = bench(lambda: uc_engine.normalized_bytes(mixed_fix), reps=25)
    py_wb_a = bench(lambda: list(seg_py([ascii_b], kind="word")), reps=11)
    na_wb_a = bench(lambda: list(uc_engine.boundaries([ascii_b], kind="word")), reps=25)
    py_wb_m = bench(lambda: list(seg_py([mixed_b], kind="word")), reps=11)
    na_wb_m = bench(lambda: list(uc_engine.boundaries([mixed_b], kind="word")), reps=25)
    py_gb_m = bench(lambda: list(seg_py([mixed_b], kind="grapheme")), reps=11)
    na_gb_m = bench(lambda: list(uc_engine.boundaries([mixed_b], kind="grapheme")), reps=25)
    na_key = bench(lambda: uc_engine.run("key", mixed_fix[:1024]), reps=25)
    na_skel = bench(lambda: uc_engine.run("internal", mixed_fix[:1024]), reps=25)
    na_idna = bench(lambda: uc_engine.run("ToASCII", "b\u00fccher.example.org"), reps=50)

    return {
        "ascii_fixture_bytes": len(ascii_b),
        "mixed_fixture_bytes": len(mixed_b),
        "ops_us_median": {
            "mixed_nfc_lf": {"python_us": py_nfc, "native_us": na_nfc, "speedup": round(py_nfc / na_nfc, 2)},
            "ascii_word_breaks": {"python_us": py_wb_a, "native_us": na_wb_a, "speedup": round(py_wb_a / na_wb_a, 2)},
            "mixed_word_breaks": {"python_us": py_wb_m, "native_us": na_wb_m, "speedup": round(py_wb_m / na_wb_m, 2)},
            "mixed_grapheme_breaks": {"python_us": py_gb_m, "native_us": na_gb_m, "speedup": round(py_gb_m / na_gb_m, 2)},
            "uca_key_1kb": {"native_us": na_key},
            "uts39_skeleton_1kb": {"native_us": na_skel},
            "uts46_toascii_domain": {"native_us": na_idna},
        },
    }


def main() -> None:
    RES_DIR.mkdir(parents=True, exist_ok=True)
    SHARD_DIR.mkdir(parents=True, exist_ok=True)
    BIN_DIR.mkdir(parents=True, exist_ok=True)

    receipt_path = UC_NATIVE_DIR / "receipt.json"
    if not receipt_path.exists():
        raise FileNotFoundError(
            f"Missing compiled UC-8b bundle at {UC_NATIVE_DIR}. "
            "Run training/tools/unicode/native_build.py first."
        )
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    image_sha = receipt["image_sha256"]
    gen_id = "g-" + receipt["generation"][:16]

    print(f"[Stage 0] Loading verified UC-8b native bundle: {gen_id} (image={image_sha[:16]}...)")
    lib = library((UC_NATIVE_DIR / "libbcir_unicode.so").resolve())
    uc_engine = NativeUnicode(
        lib,
        (UC_NATIVE_DIR / "unicode.bin").read_bytes(),
        image_sha,
        (UC_NATIVE_DIR / "records.der").read_bytes(),
    )

    print("[Stage 0] Benchmarking UC-8b native C vs Python oracle on Haswell-EP...")
    uc_bench = benchmark_uc8b_on_haswell(uc_engine)
    for k, v in uc_bench["ops_us_median"].items():
        if "speedup" in v:
            print(f"  {k:24s}: Py={v['python_us']:8.1f} us | Native={v['native_us']:7.1f} us | {v['speedup']:5.2f}x")
        else:
            print(f"  {k:24s}: Native={v['native_us']:7.1f} us")

    # Gather all workspace markdown documents (exclude this study's own report for post-merge determinism)
    gen_files = sorted((MODULAR_ROOT / "GPT Data").rglob("*.md"))
    tech_files = sorted(
        p for p in (BCIR_ROOT / "docs").rglob("*.md")
        if p.name != "BCIR_UC8B_SLM_VS_OPT_COMPARATIVE_REPORT_2026-12-20.md"
    )

    # Identify top Unicode-rich documents FIRST so they are 100% disjoint from train, val_general, val_tech!
    all_scored: list[tuple[float, str, Path, str]] = []
    for src_kind, flist in [("gen", gen_files), ("tech", tech_files)]:
        for fp in flist:
            txt = sanitize_utf8(fp.read_bytes())
            if len(txt) < 2000:
                continue
            dens = non_ascii_density(txt)
            all_scored.append((dens, src_kind, fp, txt))
    all_scored.sort(key=lambda x: (-x[0], str(x[2])))

    uc_rich_paths: set[Path] = set()
    val_uc_parts: list[str] = []
    val_uc_bytes = 0
    for dens, src_kind, fp, txt in all_scored:
        if dens < 0.008:
            break
        if val_uc_bytes >= 650_000:
            break
        # Limit any single giant doc to 120 KB so val_unicode_rich spans diverse documents
        snippet = txt[:120_000].strip() + "\n\n<|endoftext|>\n\n"
        uc_rich_paths.add(fp)
        val_uc_parts.append(snippet)
        val_uc_bytes += len(snippet.encode("utf-8"))

    # Now partition remaining documents into strictly disjoint train / val_general / val_tech
    tr_gen_parts: list[str] = []
    val_gen_parts: list[str] = []
    tr_gen_bytes = 0
    val_gen_bytes = 0
    for idx, fp in enumerate(gen_files):
        if fp in uc_rich_paths:
            continue
        txt = sanitize_utf8(fp.read_bytes())
        if not txt.strip():
            continue
        doc = txt.strip() + "\n\n<|endoftext|>\n\n"
        b = len(doc.encode("utf-8"))
        if idx % 19 == 7 and val_gen_bytes < 1_050_000:
            val_gen_parts.append(doc)
            val_gen_bytes += b
        elif tr_gen_bytes < 30_000_000:
            tr_gen_parts.append(doc)
            tr_gen_bytes += b

    tr_tech_parts: list[str] = []
    val_tech_parts: list[str] = []
    tr_tech_bytes = 0
    val_tech_bytes = 0
    for idx, fp in enumerate(tech_files):
        if fp in uc_rich_paths:
            continue
        txt = sanitize_utf8(fp.read_bytes())
        if not txt.strip():
            continue
        doc = txt.strip() + "\n\n<|endoftext|>\n\n"
        b = len(doc.encode("utf-8"))
        if idx % 9 == 4 and val_tech_bytes < 550_000:
            val_tech_parts.append(doc)
            val_tech_bytes += b
        else:
            tr_tech_parts.append(doc)
            tr_tech_bytes += b

    # Deterministic 4:1 general:tech interleaving
    train_docs: list[str] = []
    gi, ti = 0, 0
    while gi < len(tr_gen_parts):
        for _ in range(4):
            if gi < len(tr_gen_parts):
                train_docs.append(tr_gen_parts[gi])
                gi += 1
        if tr_tech_parts:
            train_docs.append(tr_tech_parts[ti % len(tr_tech_parts)])
            ti += 1

    train_txt = "".join(train_docs)
    val_gen_txt = "".join(val_gen_parts)
    val_tech_txt = "".join(val_tech_parts)
    val_uc_txt = "".join(val_uc_parts)

    # Build deterministic unseen adversarial perturbation splits from held-out val_general + val_tech
    base_adv = (val_gen_txt[:150_000] + "\n\n" + val_tech_txt[:110_000])
    val_dia_txt, dia_meta = make_diacritic_perturbation(base_adv, uc_engine)
    val_hom_txt, hom_meta = make_homoglyph_perturbation(base_adv, uc_engine)

    paths = {
        "train": SHARD_DIR / "train.txt",
        "val_general": SHARD_DIR / "val_general.txt",
        "val_tech": SHARD_DIR / "val_tech.txt",
        "val_unicode_rich": SHARD_DIR / "val_unicode_rich.txt",
        "val_diacritic": SHARD_DIR / "val_diacritic.txt",
        "val_homoglyph": SHARD_DIR / "val_homoglyph.txt",
    }
    raw_texts = {
        "train": train_txt,
        "val_general": val_gen_txt,
        "val_tech": val_tech_txt,
        "val_unicode_rich": val_uc_txt,
        "val_diacritic": val_dia_txt,
        "val_homoglyph": val_hom_txt,
    }
    raw_hashes = {}
    for k, p in paths.items():
        b = raw_texts[k].encode("utf-8")
        p.write_bytes(b)
        raw_hashes[k] = {
            "bytes": len(b),
            "non_ascii_chars": sum(1 for c in raw_texts[k] if ord(c) >= 128),
            "non_ascii_pct": round(100.0 * non_ascii_density(raw_texts[k]), 3),
            "sha256": sha256_bytes(b),
        }
        print(f"  Split {k:18s}: {len(b):10,d} bytes | non-ASCII={raw_hashes[k]['non_ascii_chars']:7,d} ({raw_hashes[k]['non_ascii_pct']:.2f}%)")

    # Compile build_uc_bpe_corpus.c linked directly against BCIR freestanding C11 runtime
    builder_bin = BIN_DIR / "build_uc_bpe_corpus"
    c_sources = [
        SRC_DIR / "build_uc_bpe_corpus.c",
        BCIR_C / "bcir_unicode.c",
        BCIR_C / "bcir_uc_bpe.c",
        BCIR_C / "bcir_uc_catalog.c",
        BCIR_C / "bcir_uc_idna.c",
        BCIR_C / "bcir_uc_segment.c",
        BCIR_C / "bcir_asn1.c",
        BCIR_C / "bcir_bpe.c",
        BCIR_C / "bcir_jer.c",
        BCIR_C / "bcir_sha256.c",
        BCIR_C / "bcir_runtime.c",
    ]
    cmd_cc = [
        "gcc", "-std=c11", "-O3", "-march=native", "-Wall", "-Wextra", "-Werror",
        f"-I{SRC_DIR}", f"-I{BCIR_C}",
        *[str(p) for p in c_sources],
        "-o", str(builder_bin),
    ]
    print("[Stage 0] Compiling build_uc_bpe_corpus against BCIR native UC-8b + bcir_bpe C11 runtime...")
    subprocess.check_call(cmd_cc)

    print("[Stage 0] Training Tok-A (raw_bpe_v1) & Tok-B (uc8b_scalar_bpe_v2), sharding all 6 splits & building UC-8b feature LUTs...")
    t0 = time.time()
    out_json = subprocess.check_output([
        str(builder_bin),
        str(UC_NATIVE_DIR / "unicode.bin"),
        image_sha,
        str(UC_NATIVE_DIR / "records.der"),
        str(paths["train"]),
        str(paths["val_general"]),
        str(paths["val_tech"]),
        str(paths["val_unicode_rich"]),
        str(paths["val_diacritic"]),
        str(paths["val_homoglyph"]),
        str(RES_DIR),
        str(SHARD_DIR),
        gen_id,
    ], text=True)
    tok_report = json.loads(out_json)
    print(f"[Stage 0] Dual tokenizer + 6-split sharding + feature LUTs completed in {time.time() - t0:.1f}s!")

    # Summarize headline tokenizer contrast
    for tok_name in ("raw_bpe_v1", "uc8b_scalar_bpe_v2"):
        td = tok_report[tok_name]
        print(f"\n  === {tok_name} (V={td['vocab_size']}, fit={td['fit_s']:.2f}s) ===")
        for sp_name, sp in td["splits"].items():
            print(
                f"    {sp_name:18s}: toks={sp['tokens']:9,d} | raw_B/tok={sp['raw_bytes_per_token']:.4f} | "
                f"split_scalar={sp['split_scalars']:6d} ({sp['split_scalar_pct']:5.2f}%) | "
                f"split_grapheme={sp['split_graphemes']:6d} ({sp['split_grapheme_pct']:5.2f}%) | "
                f"{sp['encode_mb_s']:6.2f} MB/s"
            )

    full_doc = {
        "stage": "Stage0_UC8b_Host_And_Dual_Tokenizer",
        "uc8b_receipt": {
            "generation_id": gen_id,
            "generation_sha256": receipt["generation"],
            "image_sha256": image_sha,
            "records_sha256": receipt["records_sha256"],
            "break_pins_sha256": receipt["break_pins"],
            "opt": receipt["opt"],
            "shift": receipt["shift"],
            "words": receipt["words"],
        },
        "haswell_uc8b_benchmark": uc_bench,
        "corpus_splits": {
            "document_level_zero_overlap": True,
            "general_train_docs": len(tr_gen_parts),
            "general_val_docs": len(val_gen_parts),
            "tech_train_docs_available": len(tr_tech_parts),
            "tech_val_docs": len(val_tech_parts),
            "unicode_rich_val_docs": len(uc_rich_paths),
            "diacritic_perturbation": dia_meta,
            "homoglyph_perturbation": hom_meta,
            "raw_splits": raw_hashes,
        },
        "tokenizers": tok_report,
    }
    out_path = RES_DIR / "stage0_uc8b_host_and_corpus.json"
    out_path.write_text(json.dumps(full_doc, indent=2) + "\n", encoding="utf-8")
    print(f"\n[Stage 0] Wrote {out_path}")


if __name__ == "__main__":
    main()
