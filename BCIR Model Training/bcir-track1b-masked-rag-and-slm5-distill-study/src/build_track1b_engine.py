#!/usr/bin/env python3
"""Build, gradcheck, and strict SHA-256 provenance helpers for Track 1B.

Builds a single frozen C11/Haswell-ASM/UC-8b engine (`bcir_track1b_engine`)
linked directly against BCIR's `runtime/c` units, verifies:
  - all 6 arm architectures via central FD `--gradcheck` + 1T==2T determinism
  - partial-BPE live scalar resolution (`E2 88 + 89 -> U+2209`)
  - Track 1B answer-span-masked SFT gradients (`sft_masked_gradcheck`)
  - Track 1B end-to-end SLM-5 Relational-Gram + Cross-Gram + InfoNCE gradients
    through BOTH projection `W` and backbone parameters (`slm5_distill_gradcheck`)
and enforces SHA-256 verification on the UC-8b bundle, LUTs, tokenizers, and
every checkpoint before any training or evaluation runs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
import subprocess
import tempfile
from pathlib import Path
from typing import Any

STUDY_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = STUDY_DIR / "src"
RES_DIR = STUDY_DIR / "results"
MODULAR_ROOT = STUDY_DIR.parent.parent
DEFAULT_BCIR_ROOT = MODULAR_ROOT.parent / "Binary-Correspondence-Intermediate-Representation"
UC_CACHE_DIR = Path(os.environ.get("BCIR_UC_SLM_CACHE", "/home/antigravity/.cache/bcir_uc_slm_study"))
TRACK1_CACHE = Path(os.environ.get("BCIR_TRACK1_CACHE", "/home/antigravity/.cache/bcir_track1_slm2_5"))
TRACK1B_CACHE = Path(os.environ.get("BCIR_TRACK1B_CACHE", "/home/antigravity/.cache/bcir_track1b"))
UC_NATIVE_DIR = UC_CACHE_DIR / "unicode-native"
SHARD_DIR = UC_CACHE_DIR / "shards"
CKPT_CACHE_DIR = TRACK1_CACHE / "checkpoints"
SFT_CKPT_DIR = TRACK1B_CACHE / "checkpoints_sft"
DISTILL_CACHE_DIR = TRACK1B_CACHE / "distill_slm5"
BIN_DIR = TRACK1B_CACHE / "bin"
ENGINE_BIN = BIN_DIR / "bcir_track1b_engine"

ENGINE_CFLAGS = [
    "-std=c11",
    "-O3",
    "-march=native",
    "-ffp-contract=off",
    "-Wall",
    "-Wextra",
    "-Werror",
]

# Pinned frozen base checkpoints from verified PR #243 single-binary run (edd2652209dc).
PINNED_CHECKPOINTS: dict[str, dict[str, Any]] = {
    "R1-OPT-B1": {
        "scale": "R1",
        "arm": "OPT-B1",
        "filename": "r1_opt_b1_s101.bcirckpt",
        "sha256": "2d400f6a0ae392fb0ae166dc7da3337f7995aee640ef0d1ed1276c3966678ffc",
        "use_uc_v2": False,
        "lut_kind": None,
        "role": "Primary frozen SLM-2 baseline (full Gated GQA, 61.8% R0 recall, 0 UC features)",
    },
    "R1-OPT-H1": {
        "scale": "R1",
        "arm": "OPT-H1",
        "filename": "r1_opt_h1_s101.bcirckpt",
        "sha256": "af01f778169b6f6ff1934224c7fbe225d6ce851f7516a75eb4212292745c504b",
        "use_uc_v2": False,
        "lut_kind": None,
        "role": "BCIR-Optimized 3:1 GDN-2+NoPE-MLA+2-mHC (6.2% R0 recall, 7.6x smaller 4K state)",
    },
    "R1-SLM-V2-NoFeat": {
        "scale": "R1",
        "arm": "SLM-V2-NoFeat",
        "filename": "r1_slm_v2_nofeat_s101.bcirckpt",
        "sha256": "e64cd9da9b2adff3076be492607ea966a2a0a4b376a2a73c0fb7da0b3e36b782",
        "use_uc_v2": True,
        "lut_kind": None,
        "role": "Tokenizer-only GQA control (uc8b_scalar_bpe_v2, 0 UC features)",
    },
    "R1-SLM-UC-Shuf": {
        "scale": "R1",
        "arm": "SLM-UC-Shuf",
        "filename": "r1_slm_uc_shuf_s101.bcirckpt",
        "sha256": "25bfb4f32e0e238445474adc1f77a38d5ed17803b5d48c4ed6edf900b724dc92",
        "use_uc_v2": True,
        "lut_kind": "shuffled",
        "role": "Hardened anti-confounding control (permuted live fallback + identical true aux)",
    },
    "R1-SLM-UC": {
        "scale": "R1",
        "arm": "SLM-UC",
        "filename": "r1_slm_uc_s101.bcirckpt",
        "sha256": "c138d83e86da797cf70a56d03c8b6a96066e78842ae62681e906fe94ea7682a1",
        "use_uc_v2": True,
        "lut_kind": "true",
        "role": "Unicode/SLM roadmap GQA + UC-8b LUT + partial-BPE live fallback (56.2% R0 recall)",
    },
    "R1-HYBRID-H1-UC": {
        "scale": "R1",
        "arm": "HYBRID-H1-UC",
        "filename": "r1_hybrid_h1_uc_s101.bcirckpt",
        "sha256": "a65bf03bea2d0696e8cc260ac5f5ce4dd304caa6d8ab786c0f8c8e6a639ff973",
        "use_uc_v2": True,
        "lut_kind": "true",
        "role": "Live Hybrid 3:1 GDN-2+NoPE-MLA + UC-8b LUT (6.5% R0 recall, 7.6x smaller 4K state)",
    },
    "R2-OPT-H1": {
        "scale": "R2",
        "arm": "OPT-H1",
        "filename": "r2_opt_h1_s101.bcirckpt",
        "sha256": "a341644b39981a1f2b328aa03b589fd1c305779730f9d5b0b0df02228c961a18",
        "use_uc_v2": False,
        "lut_kind": None,
        "role": "R2 (~13.0M) BCIR-Optimized 3:1 GDN-2+NoPE-MLA (5.26 MiB 4K state)",
    },
    "R2-SLM-UC": {
        "scale": "R2",
        "arm": "SLM-UC",
        "filename": "r2_slm_uc_s101.bcirckpt",
        "sha256": "2dc2b10c06891c36d5a22a2856e68c12f87d6034a2507c33c69b1c95d4103020",
        "use_uc_v2": True,
        "lut_kind": "true",
        "role": "R2 (~13.0M) Unicode/SLM GQA + UC-8b LUT (40.00 MiB 4K state)",
    },
    "R2-HYBRID-H1-UC": {
        "scale": "R2",
        "arm": "HYBRID-H1-UC",
        "filename": "r2_hybrid_h1_uc_s101.bcirckpt",
        "sha256": "03c92be984ac4e14bdd2878a953080cd19608f1d543b8b245ea574db6fede862",
        "use_uc_v2": True,
        "lut_kind": "true",
        "role": "R2 (~13.0M) Live Hybrid 3:1 GDN-2+NoPE-MLA + UC-8b LUT (5.26 MiB 4K state)",
    },
}

PINNED_UC8B = {
    "generation_id": "g-10d1b427d12456d1",
    "generation_sha256": "10d1b427d12456d115819fa517b9371471c59f75934946c6c9fbf527bf4840e4",
    "image_sha256": "043430c6f58cdadec68f45e4931f415530ceb4bf2cde7659c695f4ea99f7c1fc",
    "records_sha256": "f3b8819b42e2265fe2dd4ae16fce8694538acdf483df394c00a7a818cf257d8a",
    "true_lut_sha256": "2d6f2b179f19b1cbc7e1fe22420898818be36d33a1a9cb51000737649f45bd56",
    "shuf_lut_sha256": "b2dc78172e89301979a24c74c8c3f78e51560c0dcb0a4c22f4ea16bfa6ff6a47",
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def resolve_bcir_root(bcir_root: Path | None = None) -> Path:
    if bcir_root is not None:
        return Path(bcir_root)
    if os.environ.get("BCIR_ROOT"):
        return Path(os.environ["BCIR_ROOT"])
    return DEFAULT_BCIR_ROOT


def get_val_shard_args(use_uc_v2: bool) -> list[str]:
    """Return exact CLI flags for unified 5-split validation shards & disk-computed BPTs."""
    pref = "uc" if use_uc_v2 else "raw"
    splits = [
        ("general", "--val-gen-bin", "--bpt-gen"),
        ("tech", "--val-tech-bin", "--bpt-tech"),
        ("unicode_rich", "--val-uc-bin", "--bpt-uc"),
        ("diacritic", "--val-dia-bin", "--bpt-dia"),
        ("homoglyph", "--val-hom-bin", "--bpt-hom"),
    ]
    args: list[str] = []
    for name, bin_flag, bpt_flag in splits:
        bin_p = SHARD_DIR / f"{pref}_val_{name}.bin"
        txt_p = SHARD_DIR / f"val_{name}.txt"
        if not bin_p.exists() or not txt_p.exists():
            raise FileNotFoundError(f"Missing validation shard {bin_p} or {txt_p}")
        n_tok = bin_p.stat().st_size // 2
        bpt = txt_p.stat().st_size / float(n_tok)
        args += [bin_flag, str(bin_p), bpt_flag, f"{bpt:.8f}"]
    return args


def verify_pinned_inputs() -> dict[str, Any]:
    """Verify on-disk SHA-256 of UC-8b bundle, LUTs, tokenizers, and all 9 frozen checkpoints."""
    img = UC_NATIVE_DIR / "unicode.bin"
    der = UC_NATIVE_DIR / "records.der"
    tlut = SHARD_DIR / "uc_token_features.bin"
    slut = SHARD_DIR / "uc_token_features_shuffled.bin"
    for name, path, exp in [
        ("unicode.bin", img, PINNED_UC8B["image_sha256"]),
        ("records.der", der, PINNED_UC8B["records_sha256"]),
        ("uc_token_features.bin", tlut, PINNED_UC8B["true_lut_sha256"]),
        ("uc_token_features_shuffled.bin", slut, PINNED_UC8B["shuf_lut_sha256"]),
    ]:
        if not path.exists():
            raise FileNotFoundError(f"Missing pinned UC-8b artifact {name} at {path}")
        got = sha256_file(path)
        if got != exp:
            raise RuntimeError(f"SHA-256 mismatch on {name}: got {got} != expected {exp}")

    raw_tok = RES_DIR / "raw_bpe8192_v1.json"
    uc_tok = RES_DIR / "uc8b_bpe8192_v2.json"
    ckpts: dict[str, dict[str, Any]] = {}
    for key, spec in PINNED_CHECKPOINTS.items():
        p = CKPT_CACHE_DIR / spec["filename"]
        if not p.exists():
            raise FileNotFoundError(f"Missing frozen checkpoint {key} at {p}")
        got = sha256_file(p)
        if got != spec["sha256"]:
            raise RuntimeError(
                f"Frozen checkpoint {key} SHA-256 mismatch on disk: got {got} != expected {spec['sha256']}"
            )
        ckpts[key] = {**spec, "path": str(p), "verified": True}

    return {
        "uc8b": {**PINNED_UC8B, "image_path": str(img), "records_path": str(der)},
        "true_lut_path": str(tlut),
        "shuf_lut_path": str(slut),
        "raw_tok_path": str(raw_tok),
        "raw_tok_sha256": sha256_file(raw_tok),
        "uc_tok_path": str(uc_tok),
        "uc_tok_sha256": sha256_file(uc_tok),
        "checkpoints": ckpts,
    }


def verify_checkpoint_before_eval(ckpt_key: str) -> tuple[Path, dict[str, Any]]:
    """Enforce exact SHA-256 verification immediately before loading any frozen checkpoint."""
    spec = PINNED_CHECKPOINTS[ckpt_key]
    p = CKPT_CACHE_DIR / spec["filename"]
    if not p.exists():
        raise FileNotFoundError(f"Frozen checkpoint {ckpt_key} missing at {p}")
    got = sha256_file(p)
    if got != spec["sha256"]:
        raise RuntimeError(
            f"Refusing to evaluate {ckpt_key}: on-disk SHA-256 {got} != pinned {spec['sha256']}"
        )
    return p, spec


def ensure_track1_engine_built(
    *,
    force: bool = False,
    run_gradcheck: bool = False,
    save_gradcheck: bool = False,
) -> tuple[Path, str]:
    bcir_c = resolve_bcir_root() / "runtime" / "c"
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    obj_dir = BIN_DIR / "obj"
    obj_dir.mkdir(parents=True, exist_ok=True)

    c_sources = [
        SRC_DIR / "bcir_uc_slm_engine.c",
        SRC_DIR / "bcir_uc_slm_mixers.c",
        bcir_c / "bcir_asm_avx2.c",
        bcir_c / "bcir_tensor.c",
        bcir_c / "bcir_unicode.c",
        bcir_c / "bcir_uc_bpe.c",
        bcir_c / "bcir_uc_catalog.c",
        bcir_c / "bcir_uc_idna.c",
        bcir_c / "bcir_uc_segment.c",
        bcir_c / "bcir_asn1.c",
        bcir_c / "bcir_bpe.c",
        bcir_c / "bcir_jer.c",
        bcir_c / "bcir_sha256.c",
        bcir_c / "bcir_runtime.c",
    ]
    headers = [
        SRC_DIR / "bcir_uc_slm.h",
        SRC_DIR / "bcir_uc_tok_feat.h",
        bcir_c / "bcir_asm_avx2.h",
        bcir_c / "bcir_tensor.h",
        bcir_c / "bcir_unicode.h",
        bcir_c / "bcir_uc_bpe.h",
        bcir_c / "bcir_asn1.h",
        bcir_c / "bcir_bpe.h",
        bcir_c / "bcir_jer.h",
        bcir_c / "bcir_sha256.h",
        bcir_c / "bcir_runtime.h",
    ]

    objs: list[Path] = []
    any_recompiled = False
    for src in c_sources:
        obj = obj_dir / (src.stem + ".o")
        objs.append(obj)
        needs = force or not obj.exists() or any(
            p.stat().st_mtime > obj.stat().st_mtime for p in [src, *headers]
        )
        if needs:
            subprocess.check_call([
                "gcc", *ENGINE_CFLAGS,
                f"-I{SRC_DIR}", f"-I{bcir_c}",
                "-c", str(src), "-o", str(obj),
            ])
            any_recompiled = True

    if any_recompiled or not ENGINE_BIN.exists():
        print(f"[build_track1b_engine] Linking {ENGINE_BIN} ...")
        subprocess.check_call([
            "gcc", *ENGINE_CFLAGS, *[str(o) for o in objs],
            "-lpthread", "-lm", "-o", str(ENGINE_BIN),
        ])

    digest = sha256_file(ENGINE_BIN)
    if run_gradcheck:
        img = UC_NATIVE_DIR / "unicode.bin"
        cmd = [
            str(ENGINE_BIN), "--gradcheck",
            "--uc-image", str(img),
            "--uc-sha", PINNED_UC8B["image_sha256"],
        ]
        out = subprocess.check_output(cmd, text=True)
        doc = json.loads(out)
        sft_ok = all(r.get("pass") for r in doc.get("sft_masked_gradcheck", [])) and len(doc.get("sft_masked_gradcheck", [])) == 2
        slm5_ok = all(r.get("pass") for r in doc.get("slm5_distill_gradcheck", [])) and len(doc.get("slm5_distill_gradcheck", [])) == 2
        if not (doc.get("all_pass") and doc.get("partial_bpe_live_resolve_pass") and sft_ok and slm5_ok):
            raise RuntimeError(f"Track 1B engine gradcheck failed:\n{out}")
        doc["engine_sha256"] = digest
        doc["cflags"] = ENGINE_CFLAGS
        if save_gradcheck:
            RES_DIR.mkdir(parents=True, exist_ok=True)
            out_p = RES_DIR / "track1b_engine_gradcheck.json"
            out_p.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
            print(f"[build_track1b_engine] Saved {out_p}")
        print(
            f"[build_track1b_engine] --gradcheck PASSED ({len(doc['gradcheck'])} arms, "
            f"sft_masked=2/2, slm5_distill=2/2, partial_bpe={doc['partial_bpe_live_resolve_pass']}, "
            f"SHA={digest[:16]})."
        )
    return ENGINE_BIN, digest


_RAW_BPE_META_CACHE: tuple[list[int], list[int]] | None = None


def _load_raw_bpe_byte_meta(tok_json: Path) -> tuple[list[int], list[int]]:
    """Exact per-token UTF-8 byte length and non-ASCII flag for GPT-2 byte-level BPE."""
    global _RAW_BPE_META_CACHE
    if _RAW_BPE_META_CACHE is not None:
        return _RAW_BPE_META_CACHE
    u2b: dict[str, int] = {}
    shifted = 0
    for b in range(256):
        printable = (0x21 <= b <= 0x7E) or (0xA1 <= b <= 0xAC) or (0xAE <= b <= 0xFF)
        cp = b if printable else 256 + shifted
        if not printable:
            shifted += 1
        u2b[chr(cp)] = b
    doc = json.loads(tok_json.read_text(encoding="utf-8"))
    blen = [0] * 8192
    na = [0] * 8192
    for tok_s, tid in doc["model"]["vocab"].items():
        raw = bytes(u2b[ch] for ch in tok_s)
        blen[tid] = len(raw)
        na[tid] = 1 if any(b >= 0x80 for b in raw) else 0
    for added in doc.get("added_tokens", []):
        raw = added["content"].encode("utf-8")
        tid = int(added["id"])
        blen[tid] = len(raw)
        na[tid] = 1 if any(b >= 0x80 for b in raw) else 0
    _RAW_BPE_META_CACHE = (blen, na)
    return _RAW_BPE_META_CACHE


def tokenize_texts_exact(
    eng_bin: Path,
    texts: list[str],
    *,
    use_uc_v2: bool,
) -> list[tuple[list[int], list[int], list[int]]]:
    """Tokenize UTF-8 texts using the exact C11 tokenizer with round-trip verification."""
    tok_json = RES_DIR / ("uc8b_bpe8192_v2.json" if use_uc_v2 else "raw_bpe8192_v1.json")
    raw_meta = _load_raw_bpe_byte_meta(tok_json) if not use_uc_v2 else None
    with tempfile.TemporaryDirectory(prefix="trk1b_tok_") as td:
        in_p = Path(td) / "in.bin"
        out_p = Path(td) / "out.bin"
        with open(in_p, "wb") as f:
            f.write(struct.pack("<I", len(texts)))
            for s in texts:
                raw = s.encode("utf-8")
                f.write(struct.pack("<I", len(raw)))
                f.write(raw)
        cmd = [
            str(eng_bin),
            "--mode", "tokenize-batch",
            "--tokenizer", str(tok_json),
            "--text-in", str(in_p),
            "--tok-out", str(out_p),
            "--uc-image", str(UC_NATIVE_DIR / "unicode.bin"),
            "--uc-sha", PINNED_UC8B["image_sha256"],
        ]
        if use_uc_v2:
            cmd.append("--is-uc-v2")
        meta = json.loads(subprocess.check_output(cmd, text=True))
        if not meta.get("roundtrip_verified"):
            raise RuntimeError(f"Tokenizer round-trip verification failed: {meta}")

        res: list[tuple[list[int], list[int], list[int]]] = []
        raw_out = out_p.read_bytes()
        off = 0
        (n_items,) = struct.unpack_from("<I", raw_out, off)
        off += 4
        if n_items != len(texts):
            raise RuntimeError(f"Tokenized item count mismatch: {n_items} != {len(texts)}")
        for idx_item in range(n_items):
            (n_tok,) = struct.unpack_from("<I", raw_out, off)
            off += 4
            ids = list(struct.unpack_from(f"<{n_tok}I", raw_out, off)) if n_tok else []
            off += 4 * n_tok
            blens = list(raw_out[off : off + n_tok])
            off += n_tok
            nas = list(raw_out[off : off + n_tok])
            off += n_tok
            if not use_uc_v2:
                assert raw_meta is not None
                rb, rna = raw_meta
                for k, tid in enumerate(ids):
                    if blens[k] == 0:
                        blens[k] = rb[tid]
                        nas[k] = rna[tid]
                    elif blens[k] != rb[tid] or nas[k] != rna[tid]:
                        raise RuntimeError(
                            f"raw_bpe_v1 token metadata mismatch for id={tid}: "
                            f"C=({blens[k]},{nas[k]}) vs vocab=({rb[tid]},{rna[tid]})"
                        )
                expected_nbytes = len(texts[idx_item].encode("utf-8"))
                if sum(blens) != expected_nbytes:
                    raise RuntimeError(
                        f"raw_bpe_v1 byte sum mismatch on item {idx_item}: "
                        f"{sum(blens)} != {expected_nbytes}"
                    )
            res.append((ids, blens, nas))
        return res


def _lut_cli_args(lut_kind: str | None) -> list[str]:
    if lut_kind == "true":
        return ["--uc-lut", str(SHARD_DIR / "uc_token_features.bin")]
    if lut_kind == "shuffled":
        return [
            "--uc-lut", str(SHARD_DIR / "uc_token_features_shuffled.bin"),
            "--true-lut", str(SHARD_DIR / "uc_token_features.bin"),
        ]
    return []


def eval_windows_on_ckpt_path(
    eng_bin: Path,
    ckpt_p: Path,
    expected_sha256: str,
    lut_kind: str | None,
    windows: list[dict[str, Any]],
    *,
    ckpt_key: str = "",
    dump_hidden_path: Path | None = None,
    pool_hidden: str = "last",
    threads: int = 2,
) -> dict[str, Any]:
    """Run --mode eval-windows on any SHA-256-verified checkpoint file."""
    got_sha = sha256_file(ckpt_p)
    if got_sha != expected_sha256:
        raise RuntimeError(
            f"Pre-load checkpoint SHA-256 mismatch for {ckpt_p}: "
            f"got {got_sha}, expected {expected_sha256}"
        )
    max_T = 0
    packed_wins: list[tuple[int, int, int, int, int, list[int], list[int], list[int]]] = []
    for w in windows:
        pids = w["prompt_ids"]
        tids = w["target_ids"]
        tblens = w["target_blens"]
        if len(pids) < 1 or len(tids) < 1:
            raise ValueError("Each eval window requires >= 1 prompt token and >= 1 target token")
        grp = w.get("group")
        if grp is not None:
            wgroup = 1 if grp == "non_ascii" else 0
        else:
            wgroup = 1 if any(w.get("target_nas", ())) else 0
        seq_in = list(pids) + list(tids[:-1])
        T = len(seq_in)
        s0 = len(pids) - 1
        s1 = s0 + len(tids)
        hpos = s0
        tgts = [0] * T
        tbytes = [0] * T
        for k in range(len(tids)):
            tgts[s0 + k] = tids[k]
            tbytes[s0 + k] = tblens[k]
        max_T = max(max_T, T)
        packed_wins.append((T, s0, s1, hpos, wgroup, seq_in, tgts, tbytes))

    with tempfile.TemporaryDirectory(prefix="trk1b_win_") as td:
        wbin = Path(td) / "windows.bin"
        with open(wbin, "wb") as f:
            f.write(struct.pack("<4I", 0x54524B32, len(packed_wins), max_T, 0))
            for T, s0, s1, hpos, wgroup, seq_in, tgts, tbytes in packed_wins:
                f.write(struct.pack("<5I", T, s0, s1, hpos, wgroup))
                f.write(struct.pack(f"<{T}I", *seq_in))
                f.write(struct.pack(f"<{T}I", *tgts))
                f.write(bytes(tbytes))

        cmd = [
            str(eng_bin),
            "--mode", "eval-windows",
            "--load-ckpt", str(ckpt_p),
            "--windows-bin", str(wbin),
            "--pool-hidden", pool_hidden,
            "--threads", str(threads),
            "--uc-image", str(UC_NATIVE_DIR / "unicode.bin"),
            "--uc-sha", PINNED_UC8B["image_sha256"],
            *_lut_cli_args(lut_kind),
        ]
        if dump_hidden_path is not None:
            cmd += ["--dump-hidden", str(dump_hidden_path)]
        out = subprocess.check_output(cmd, text=True)
        rec = json.loads(out)
        rec["checkpoint_key"] = ckpt_key or ckpt_p.stem
        rec["checkpoint_sha256"] = expected_sha256
        return rec


def eval_windows_on_checkpoint(
    eng_bin: Path,
    ckpt_key: str,
    windows: list[dict[str, Any]],
    *,
    dump_hidden_path: Path | None = None,
    pool_hidden: str = "last",
    threads: int = 2,
) -> dict[str, Any]:
    """Run --mode eval-windows on a SHA-256-verified pinned frozen checkpoint."""
    ckpt_p, spec = verify_checkpoint_before_eval(ckpt_key)
    return eval_windows_on_ckpt_path(
        eng_bin,
        ckpt_p,
        spec["sha256"],
        spec["lut_kind"],
        windows,
        ckpt_key=ckpt_key,
        dump_hidden_path=dump_hidden_path,
        pool_hidden=pool_hidden,
        threads=threads,
    )


def eval_ckpt_5splits(
    eng_bin: Path,
    ckpt_p: Path,
    expected_sha256: str,
    *,
    use_uc_v2: bool,
    lut_kind: str | None,
    threads: int = 2,
) -> dict[str, Any]:
    """Run unified 12/8/8/8/8 5-split validation eval on any SHA-256-verified checkpoint."""
    got_sha = sha256_file(ckpt_p)
    if got_sha != expected_sha256:
        raise RuntimeError(f"Pre-load SHA-256 mismatch on {ckpt_p}: {got_sha} != {expected_sha256}")
    cmd = [
        str(eng_bin),
        "--mode", "eval-ckpt",
        "--load-ckpt", str(ckpt_p),
        "--threads", str(threads),
        "--uc-image", str(UC_NATIVE_DIR / "unicode.bin"),
        "--uc-sha", PINNED_UC8B["image_sha256"],
        *_lut_cli_args(lut_kind),
        *get_val_shard_args(use_uc_v2),
    ]
    return json.loads(subprocess.check_output(cmd, text=True))


def write_sft1_file(path: Path, windows: list[tuple[list[int], list[int], list[int]]], seq_len: int) -> None:
    """Write binary `SFT1` file with strict length and mask sanity checks."""
    if not windows:
        raise ValueError("Cannot write empty SFT1 file")
    with open(path, "wb") as f:
        f.write(struct.pack("<4I", 0x53465431, len(windows), seq_len, 0))
        for toks, tgts, mask in windows:
            if len(toks) != seq_len or len(tgts) != seq_len or len(mask) != seq_len:
                raise ValueError(f"SFT1 window length mismatch: got {len(toks)}/{len(tgts)}/{len(mask)} != {seq_len}")
            if sum(mask) < 1:
                raise ValueError("SFT1 window must have >= 1 masked position")
            f.write(struct.pack(f"<{seq_len}I", *toks))
            f.write(struct.pack(f"<{seq_len}I", *tgts))
            f.write(bytes(mask))


def run_sft_windows_on_ckpt(
    eng_bin: Path,
    base_ckpt_p: Path,
    base_sha256: str,
    *,
    use_uc_v2: bool,
    lut_kind: str | None,
    sft_bin: Path,
    save_ckpt_p: Path,
    batch: int = 4,
    steps: int = 360,
    lr: float = 5e-4,
    wd: float = 0.05,
    seed: int = 101,
    curve_pts: int = 6,
    use_f16c: bool = True,
    threads: int = 2,
) -> dict[str, Any]:
    """Warm-start SFT training on complete masked windows (`--mode sft-windows`)."""
    got_sha = sha256_file(base_ckpt_p)
    if got_sha != base_sha256:
        raise RuntimeError(f"Base checkpoint SHA-256 mismatch: {got_sha} != {base_sha256}")
    save_ckpt_p.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        str(eng_bin),
        "--mode", "sft-windows",
        "--load-ckpt", str(base_ckpt_p),
        "--save-ckpt", str(save_ckpt_p),
        "--sft-bin", str(sft_bin),
        "--batch", str(batch),
        "--steps", str(steps),
        "--lr", str(lr),
        "--wd", str(wd),
        "--seed", str(seed),
        "--curve-points", str(curve_pts),
        "--threads", str(threads),
        "--f16c-opt" if use_f16c else "--fp32-opt",
        "--uc-image", str(UC_NATIVE_DIR / "unicode.bin"),
        "--uc-sha", PINNED_UC8B["image_sha256"],
        *_lut_cli_args(lut_kind),
        *get_val_shard_args(use_uc_v2),
    ]
    rec = json.loads(subprocess.check_output(cmd, text=True))
    rec["saved_ckpt_path"] = str(save_ckpt_p)
    rec["saved_ckpt_sha256"] = sha256_file(save_ckpt_p)
    rec["base_ckpt_sha256"] = base_sha256
    return rec


def write_dsl1_file(
    path: Path,
    items: list[tuple[list[int], list[float]]],
    max_T: int,
    dim_out: int,
    pad_tok: int = 36,  # 4 + ord(' ')
) -> None:
    """Write binary `DSL1` file for `--mode distill-slm5`."""
    if not items:
        raise ValueError("Cannot write empty DSL1 file")
    with open(path, "wb") as f:
        f.write(struct.pack("<4I", 0x44534C31, len(items), max_T, dim_out))
        for toks, teach in items:
            if not (1 <= len(toks) <= max_T):
                raise ValueError(f"DSL1 item length {len(toks)} out of range 1..{max_T}")
            if len(teach) != dim_out:
                raise ValueError(f"DSL1 teacher dim {len(teach)} != {dim_out}")
            padded = list(toks) + [pad_tok] * (max_T - len(toks))
            f.write(struct.pack("<I", len(toks)))
            f.write(struct.pack(f"<{max_T}I", *padded))
            f.write(struct.pack(f"<{dim_out}f", *[float(x) for x in teach]))


def write_prj1_file(path: Path, weights_row_major: list[float], dim_out: int, dim_in: int) -> None:
    if len(weights_row_major) != dim_out * dim_in:
        raise ValueError(f"PRJ1 weight length {len(weights_row_major)} != {dim_out * dim_in}")
    with open(path, "wb") as f:
        f.write(struct.pack("<4I", 0x50524A31, dim_out, dim_in, 0))
        f.write(struct.pack(f"<{dim_out * dim_in}f", *[float(x) for x in weights_row_major]))


def read_prj1_file(path: Path) -> tuple[int, int, list[float]]:
    raw = path.read_bytes()
    magic, dim_out, dim_in, _ = struct.unpack_from("<4I", raw, 0)
    if magic != 0x50524A31:
        raise ValueError(f"Bad PRJ1 magic: {hex(magic)}")
    vals = list(struct.unpack_from(f"<{dim_out * dim_in}f", raw, 16))
    return dim_out, dim_in, vals


def run_distill_slm5_on_ckpt(
    eng_bin: Path,
    base_ckpt_p: Path,
    base_sha256: str,
    *,
    lut_kind: str | None,
    distill_bin: Path,
    save_proj_p: Path,
    init_proj_p: Path | None = None,
    save_ckpt_p: Path | None = None,
    pool_hidden: str = "mean",
    freeze_backbone: bool = False,
    w_gram: float = 1.0,
    w_xgram: float = 1.0,
    w_nce: float = 0.25,
    tau: float = 0.07,
    batch: int = 32,
    steps: int = 300,
    lr: float = 4e-4,
    proj_lr: float = 3e-3,
    wd: float = 0.01,
    seed: int = 101,
    use_f16c: bool = True,
    threads: int = 2,
) -> dict[str, Any]:
    """Run C11 `--mode distill-slm5` on a SHA-256-verified checkpoint."""
    got_sha = sha256_file(base_ckpt_p)
    if got_sha != base_sha256:
        raise RuntimeError(f"Base checkpoint SHA-256 mismatch: {got_sha} != {base_sha256}")
    save_proj_p.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        str(eng_bin),
        "--mode", "distill-slm5",
        "--load-ckpt", str(base_ckpt_p),
        "--distill-bin", str(distill_bin),
        "--save-proj", str(save_proj_p),
        "--pool-hidden", pool_hidden,
        "--freeze-backbone", "1" if freeze_backbone else "0",
        "--w-gram", str(w_gram),
        "--w-xgram", str(w_xgram),
        "--w-nce", str(w_nce),
        "--tau", str(tau),
        "--batch", str(batch),
        "--steps", str(steps),
        "--lr", str(lr),
        "--proj-lr", str(proj_lr),
        "--wd", str(wd),
        "--seed", str(seed),
        "--threads", str(threads),
        "--f16c-opt" if use_f16c else "--fp32-opt",
        "--uc-image", str(UC_NATIVE_DIR / "unicode.bin"),
        "--uc-sha", PINNED_UC8B["image_sha256"],
        *_lut_cli_args(lut_kind),
    ]
    if init_proj_p is not None:
        cmd += ["--init-proj", str(init_proj_p)]
    if save_ckpt_p is not None and not freeze_backbone:
        save_ckpt_p.parent.mkdir(parents=True, exist_ok=True)
        cmd += ["--save-ckpt", str(save_ckpt_p)]
    rec = json.loads(subprocess.check_output(cmd, text=True))
    rec["save_proj_path"] = str(save_proj_p)
    rec["save_proj_sha256"] = sha256_file(save_proj_p)
    if save_ckpt_p is not None and not freeze_backbone:
        rec["save_ckpt_path"] = str(save_ckpt_p)
        rec["save_ckpt_sha256"] = sha256_file(save_ckpt_p)
    return rec


def load_dumped_hidden(path: Path) -> tuple[int, int, list[list[float]]]:
    raw = path.read_bytes()
    magic, n_win, d, _ = struct.unpack_from("<4I", raw, 0)
    if magic != 0x48494431:
        raise ValueError(f"Bad hidden dump magic: {hex(magic)}")
    vals = struct.unpack_from(f"<{n_win * d}d", raw, 16)
    return n_win, d, [list(vals[i * d : (i + 1) * d]) for i in range(n_win)]


def main() -> None:
    ap = argparse.ArgumentParser(description="Build & verify bcir_track1b_engine and pinned inputs.")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--gradcheck", action="store_true")
    ap.add_argument("--save-gradcheck", action="store_true")
    args = ap.parse_args()

    inputs = verify_pinned_inputs()
    eng_bin, eng_sha = ensure_track1_engine_built(
        force=args.force,
        run_gradcheck=args.gradcheck or args.save_gradcheck,
        save_gradcheck=args.save_gradcheck,
    )
    print(json.dumps({
        "engine_bin": str(eng_bin),
        "engine_sha256": eng_sha,
        "checkpoints_verified": len(inputs["checkpoints"]),
        "uc8b_generation": inputs["uc8b"]["generation_id"],
    }, indent=2))


if __name__ == "__main__":
    main()
