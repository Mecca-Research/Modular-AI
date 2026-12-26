#!/usr/bin/env python3
"""Deterministic dataset builder for the BCIR KV Hardware x Math Co-Design Study.

Builds:
  1. Canonical R0 synthetic recall streams + K6 MQAR-heavy stream + T=256/T=1024
     held-out eval suite using Modular-AI's frozen recall_gen.c (bit-exact across hosts).
  2. Real-text BPE-4096 language modeling corpus from BCIR docs/ + Modular-AI GPT Data/
     with strict document-level train/dev/test splits, byte-exact round-trip verification
     via BCIR's runtime/c/bcir_bpe.c, and exact per-token UTF-8 byte lengths for exact
     per-window BPB evaluation.

All outputs are SHA-256 hashed into data_manifest.json.
"""
from __future__ import annotations

import hashlib
import json
import os
import struct
import subprocess
import sys
from pathlib import Path

BCIR_ROOT = Path(os.getenv("BCIR_ROOT", Path(__file__).resolve().parents[4] / "Binary-Correspondence-Intermediate-Representation"))
MODAI_ROOT = Path(__file__).resolve().parents[3]
BAKEOFF_SRC = MODAI_ROOT / "BCIR Model Training" / "bcir-bakeoff-data" / "src"
WORK_DIR = Path(os.getenv("BCIR_KV_WORK", Path.home() / "kv_study_work"))
BIN_DIR = WORK_DIR / "bin"
DATA_DIR = WORK_DIR / "data"
RESULTS_DIR = MODAI_ROOT / "BCIR Model Training" / "bcir-kv-hw-math-codesign-study" / "results"


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run(cmd: list[str], cwd: Path | None = None) -> None:
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=str(cwd) if cwd else None, check=True)


def compile_tools() -> tuple[Path, Path, Path]:
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    recall_bin = BIN_DIR / "recall_gen"
    bpe_bin = BIN_DIR / "bpe_train"
    enc_bin = BIN_DIR / "encode_shards"

    run(["gcc", "-std=c11", "-O3", "-Wall", "-Wextra",
         str(BAKEOFF_SRC / "recall_gen.c"), "-o", str(recall_bin)])
    run(["gcc", "-std=c11", "-O3", "-Wall", "-Wextra",
         str(BAKEOFF_SRC / "bpe_train.c"), "-o", str(bpe_bin)])
    # encode_shards links BCIR runtime/c/bcir_bpe.c, bcir_jer.c, bcir_sha256.c + crc32_shim.c
    run(["gcc", "-std=c11", "-O3", "-Wall", "-Wextra",
         f"-I{BCIR_ROOT / 'runtime' / 'c'}",
         str(BAKEOFF_SRC / "encode_shards.c"),
         str(BAKEOFF_SRC / "crc32_shim.c"),
         str(BCIR_ROOT / "runtime" / "c" / "bcir_bpe.c"),
         str(BCIR_ROOT / "runtime" / "c" / "bcir_jer.c"),
         str(BCIR_ROOT / "runtime" / "c" / "bcir_sha256.c"),
         "-o", str(enc_bin), "-pthread"])
    return recall_bin, bpe_bin, enc_bin


def build_recall_sets(recall_bin: Path) -> dict[str, dict]:
    rdir = DATA_DIR / "recall"
    edir = rdir / "eval"
    rdir.mkdir(parents=True, exist_ok=True)
    edir.mkdir(parents=True, exist_ok=True)
    files: dict[str, dict] = {}

    # 3 deterministic R0 training mixtures (3.2M tokens each -> 12,500 sequences at T=256, strictly single-pass!)
    for seed in (101, 202, 303):
        outp = rdir / f"r0_train_T256_s{seed}.rcl"
        run([str(recall_bin), "train", "256", "3200000", str(seed), str(outp)])
        files[f"recall/{outp.name}"] = {"bytes": outp.stat().st_size, "sha256": sha256_file(outp)}

    # K6 MQAR-focused eval/train supplements + canonical held-out eval sets at T=256 and T=1024
    eval_specs = [
        ("kv1_T256",          "kv",           256,  128, 999001, 1),
        ("kv2_T256",          "kv",           256,  128, 999001, 2),
        ("kv4_T256",          "kv",           256,  128, 999001, 4),
        ("mqar8_T256",        "mqar",         256,  128, 999001, 8),
        ("mqar16_T256",       "mqar",         256,  128, 999001, 16),
        ("value_swap_T256",   "value_swap",   256,  128, 999001, 0),
        ("query_change_T256", "query_change", 256,  128, 999001, 0),
        ("ordered_T256",      "ordered",      256,  128, 999001, 127),
        ("passkey_T256",      "passkey",      256,  128, 999001, 0),
        ("kv1_T1024",         "kv",           1024,  64, 999001, 1),
        ("kv4_T1024",         "kv",           1024,  64, 999001, 4),
        ("passkey_T1024",     "passkey",      1024,  64, 999001, 0),
        ("fixed127_T1024",    "ordered",      1024,  64, 999001, 127),
        ("ordered_T1024",     "ordered",      1024,  64, 999001, 511),
    ]
    for name, task, T, n, seed, param in eval_specs:
        outp = edir / f"{name}.rcl"
        run([str(recall_bin), "one", task, str(T), str(n), str(seed), str(param), str(outp)])
        files[f"recall/eval/{outp.name}"] = {"bytes": outp.stat().st_size, "sha256": sha256_file(outp)}

    # Also build K6 MQAR-focused training set (pure MQAR P=8, 1.5M tokens) to test K6 separation!
    k6p = rdir / "k6_mqar8_T256_s101.rcl"
    run([str(recall_bin), "one", "mqar", "256", "6000", "101", "8", str(k6p)])
    files[f"recall/{k6p.name}"] = {"bytes": k6p.stat().st_size, "sha256": sha256_file(k6p)}
    return files


def collect_docs(root: Path, glob_pat: str, max_bytes: int) -> list[tuple[str, bytes]]:
    docs: list[tuple[str, bytes]] = []
    paths = sorted(p for p in root.rglob(glob_pat) if p.is_file())
    total = 0
    for p in paths:
        rel = p.relative_to(root).as_posix()
        raw = p.read_bytes().replace(b"\x00", b" ")
        if len(raw) < 256:
            continue
        if total + len(raw) > max_bytes and len(docs) >= 30:
            break
        docs.append((rel, raw))
        total += len(raw)
    return docs


def split_docs(docs: list[tuple[str, bytes]]) -> tuple[list[bytes], list[bytes], list[bytes]]:
    train, dev, test = [], [], []
    for rel, raw in docs:
        h = int(hashlib.sha256(rel.encode("utf-8")).hexdigest()[:8], 16) % 100
        if h < 86:
            train.append(raw)
        elif h < 93:
            dev.append(raw)
        else:
            test.append(raw)
    # guarantee non-empty dev/test
    if not dev and len(train) > 4:
        dev.append(train.pop())
    if not test and len(train) > 4:
        test.append(train.pop())
    if not train or not dev or not test:
        raise ValueError("Need three nonempty disjoint splits per corpus")
    return train, dev, test


def write_nul_joined(path: Path, docs: list[bytes]) -> int:
    total = 0
    with path.open("wb") as f:
        for i, d in enumerate(docs):
            if i > 0:
                f.write(b"\x00")
            f.write(d)
            total += len(d)
    return total


def extract_token_byte_lens(tok_json_path: Path, vocab: int) -> list[int]:
    """Compute exact UTF-8 byte length of every token ID 0..vocab-1 from tokenizer.json."""
    obj = json.loads(tok_json_path.read_text(encoding="utf-8"))
    # bpe_train.c writes standard HuggingFace-like tokenizer.json with model.vocab / merges
    # Ids 0..255 are single bytes (length 1), merges 256..V-2 have length = len(left) + len(right),
    # V-1 is <|endoftext|> (0 UTF-8 document bytes).
    lens = [1] * 256
    merges = obj.get("model", {}).get("merges", [])
    vocab_map = obj.get("model", {}).get("vocab", {})
    inv_vocab = {int(v): k for k, v in vocab_map.items()}
    # Derive exact byte lengths directly from byte-level BPE string or merge tree
    if merges:
        # Rebuild from merges in rank order (IDs 256..256+len(merges)-1)
        tok_lens = [1] * vocab
        tok_lens[vocab - 1] = 0
        for rank, m in enumerate(merges):
            if isinstance(m, str):
                parts = m.split(" ")
            else:
                parts = list(m)
            a, b = parts[0], parts[1]
            ia = vocab_map[a]
            ib = vocab_map[b]
            tok_lens[256 + rank] = tok_lens[ia] + tok_lens[ib]
        return tok_lens
    # Fallback: GPT-2 byte encoder has 1 unicode codepoint per raw byte
    tok_lens = [0] * vocab
    for tid in range(vocab - 1):
        s = inv_vocab.get(tid, "")
        tok_lens[tid] = len(s)
    tok_lens[vocab - 1] = 0
    return tok_lens


def build_real_text_corpus(bpe_bin: Path, enc_bin: Path) -> dict[str, dict]:
    cdir = DATA_DIR / "corpus"
    cdir.mkdir(parents=True, exist_ok=True)
    # Curated real text: all BCIR docs/*.md (~10 MB) + deterministic ~24 MB slice of Modular-AI GPT Data
    bcir_docs = collect_docs(BCIR_ROOT / "docs", "*.md", 16 * 1024 * 1024)
    gpt_docs = collect_docs(MODAI_ROOT / "GPT Data", "*.md", 24 * 1024 * 1024)

    # Assign exact duplicates once, including copies across corpus roots.
    seen = set()
    def unique(docs):
        for rel, data in docs:
            digest = hashlib.sha256(data).digest()
            if digest not in seen:
                seen.add(digest)
                yield rel, data

    bcir_docs = list(unique(bcir_docs))
    gpt_docs = list(unique(gpt_docs))
    b_tr, b_dev, b_te = split_docs(bcir_docs)
    g_tr, g_dev, g_te = split_docs(gpt_docs)

    train_docs = b_tr + g_tr
    dev_docs = b_dev + g_dev
    test_bcir_docs = b_te
    test_gpt_docs = g_te

    p_train_txt = cdir / "train.txt"
    p_dev_txt = cdir / "dev.txt"
    p_test_bcir_txt = cdir / "test_bcir.txt"
    p_test_gpt_txt = cdir / "test_gpt.txt"

    b_train = write_nul_joined(p_train_txt, train_docs)
    b_dev = write_nul_joined(p_dev_txt, dev_docs)
    b_t_bcir = write_nul_joined(p_test_bcir_txt, test_bcir_docs)
    b_t_gpt = write_nul_joined(p_test_gpt_txt, test_gpt_docs)

    VOCAB = 4096
    tok_json = cdir / "tokenizer_bpe4096.json"
    run([str(bpe_bin), str(p_train_txt), str(VOCAB), str(tok_json)])

    # Encode all 4 splits with BCIR's byte-exact round-trip verified bcir_bpe.c!
    for name, txtp in [("train", p_train_txt), ("dev", p_dev_txt),
                       ("test_bcir", p_test_bcir_txt), ("test_gpt", p_test_gpt_txt)]:
        run([str(enc_bin), str(tok_json), str(txtp), str(cdir / name), "2"])

    # Compute exact per-token UTF-8 byte lengths & verify sum matches raw UTF-8 bytes!
    tok_lens = extract_token_byte_lens(tok_json, VOCAB)
    tok_lens_path = cdir / "tok_byte_lens.u8"
    if len(tok_lens) != VOCAB or not all(0 <= x <= 255 for x in tok_lens):
        raise ValueError("invalid token length table")
    tok_lens_path.write_bytes(bytes(tok_lens))

    # Cross-check exact sum of token byte lengths against raw UTF-8 bytes on dev/test splits!
    meta: dict[str, dict] = {
        "vocab": VOCAB,
        "bcir_docs_count": len(bcir_docs),
        "gpt_docs_count": len(gpt_docs),
        "document_sha256": {
            name: [hashlib.sha256(doc).hexdigest() for doc in docs]
            for name, docs in zip(("train", "dev", "test_bcir", "test_gpt"),
                                  (train_docs, dev_docs, test_bcir_docs, test_gpt_docs))
        },
        "splits": {},
        "tokenizer_sha256": sha256_file(tok_json),
        "tok_byte_lens_sha256": sha256_file(tok_lens_path),
    }
    for name, raw_b in [("train", b_train), ("dev", b_dev),
                        ("test_bcir", b_t_bcir), ("test_gpt", b_t_gpt)]:
        binp = cdir / f"{name}.bin"
        raw_u16 = binp.read_bytes()
        n_tok = len(raw_u16) // 2
        ids = struct.unpack(f"<{n_tok}H", raw_u16)
        sum_b = sum(tok_lens[tid] for tid in ids)
        if sum_b != raw_b:
            raise RuntimeError(f"EXACT BYTE MISMATCH on {name}: sum_tok_bytes={sum_b} vs raw_bytes={raw_b}")
        meta["splits"][name] = {
            "tokens": n_tok,
            "utf8_bytes": raw_b,
            "bytes_per_token": round(raw_b / max(1, n_tok), 4),
            "sha256": sha256_file(binp),
        }
        print(f"  [VERIFIED EXACT] {name}: {n_tok:,} tokens, {raw_b:,} UTF-8 bytes "
              f"({raw_b / n_tok:.4f} B/tok)", flush=True)

    # Remove huge raw .txt intermediates to keep scratch light (binaries + manifest remain)
    for txtp in (p_train_txt, p_dev_txt, p_test_bcir_txt, p_test_gpt_txt):
        txtp.unlink()
    return meta


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    recall_bin, bpe_bin, enc_bin = compile_tools()
    recall_files = build_recall_sets(recall_bin)
    corpus_meta = build_real_text_corpus(bpe_bin, enc_bin)

    manifest = {
        "recall_files": recall_files,
        "corpus": corpus_meta,
    }
    out_manifest = RESULTS_DIR / "data_manifest.json"
    out_manifest.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_manifest}")


if __name__ == "__main__":
    main()
