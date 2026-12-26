#!/usr/bin/env python3
"""Reproducible build & provenance helpers for the BCIR UC-8b SLM vs Opt study.

Builds the exact study C11 binaries from source against BCIR's runtime/c units:
  1. bcir_uc_slm_engine  — unified 6-arm Haswell ASM + compiled UC-8b engine
  2. build_uc_bpe_corpus — dual tokenizer (raw_bpe_v1 vs uc8b_scalar_bpe_v2) + LUT builder

Provides strict run-provenance validation (`load_verified_runs`, `compute_config_fingerprint`,
`matched_train_rss_mean`) so no stage script can silently reuse cached results from a
different engine binary, UC-8b bundle, LUT, or training budget.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any

STUDY_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = STUDY_DIR / "src"
RES_DIR = STUDY_DIR / "results"
CKPT_DIR = STUDY_DIR / "checkpoints"
MODULAR_ROOT = STUDY_DIR.parent.parent
DEFAULT_BCIR_ROOT = MODULAR_ROOT.parent / "Binary-Correspondence-Intermediate-Representation"
CACHE_DIR = Path(os.environ.get("BCIR_UC_SLM_CACHE", "/home/antigravity/.cache/bcir_uc_slm_study"))
BIN_DIR = CACHE_DIR / "bin"
SHARD_DIR = CACHE_DIR / "shards"
UC_NATIVE_DIR = CACHE_DIR / "unicode-native"
ENGINE_BIN = BIN_DIR / "bcir_uc_slm_engine"
CORPUS_BIN = BIN_DIR / "build_uc_bpe_corpus"

ENGINE_CFLAGS = [
    "-std=c11",
    "-O3",
    "-march=native",
    "-ffp-contract=off",
    "-Wall",
    "-Wextra",
    "-Werror",
]

ARMS_ALL = [
    "OPT-H1",
    "OPT-B1",
    "SLM-V2-NoFeat",
    "SLM-UC-Shuf",
    "SLM-UC",
    "HYBRID-H1-UC",
]

ARM_USES_UC_V2 = {
    "OPT-H1": False,
    "OPT-B1": False,
    "SLM-V2-NoFeat": True,
    "SLM-UC-Shuf": True,
    "SLM-UC": True,
    "HYBRID-H1-UC": True,
}

ARM_LUT_KIND = {
    "OPT-H1": None,
    "OPT-B1": None,
    "SLM-V2-NoFeat": None,
    "SLM-UC-Shuf": "shuffled",
    "SLM-UC": "true",
    "HYBRID-H1-UC": "true",
}


def resolve_bcir_c(bcir_root: Path | None = None) -> Path:
    if bcir_root is not None:
        root = Path(bcir_root)
    elif os.environ.get("BCIR_ROOT"):
        root = Path(os.environ["BCIR_ROOT"])
    else:
        root = DEFAULT_BCIR_ROOT
    bcir_c = root / "runtime" / "c"
    required = [
        "bcir_asm_avx2.h", "bcir_asm_avx2.c",
        "bcir_tensor.h", "bcir_tensor.c",
        "bcir_unicode.h", "bcir_unicode.c",
        "bcir_uc_bpe.h", "bcir_uc_bpe.c",
        "bcir_uc_catalog.c",
        "bcir_uc_idna.c",
        "bcir_uc_segment.c",
        "bcir_asn1.h", "bcir_asn1.c",
        "bcir_bpe.h", "bcir_bpe.c",
        "bcir_jer.h", "bcir_jer.c",
        "bcir_sha256.h", "bcir_sha256.c",
        "bcir_runtime.h", "bcir_runtime.c",
    ]
    missing = [name for name in required if not (bcir_c / name).exists()]
    if missing:
        raise FileNotFoundError(
            f"BCIR runtime/c at {bcir_c} missing required files: {missing}. "
            "Set BCIR_ROOT or pass --bcir-root pointing to BCIR (>= PR #850)."
        )
    return bcir_c


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def verify_checkpoint_matches_record(ckpt_p: Path, rec: dict[str, Any], label: str) -> str:
    """Refuse to evaluate a checkpoint that is not the one its cached training record produced.

    Finalization combines the verified training/BPB record with decode and verifier results
    measured on the checkpoint file; if the file was replaced (for example by another run
    sharing the checkpoint directory) the report would describe two different models.
    """
    expected = rec.get("checkpoint_sha256")
    if not expected:
        raise RuntimeError(f"{label}: cached training record has no checkpoint_sha256; retrain with --fresh")
    if not ckpt_p.exists():
        raise FileNotFoundError(f"{label}: checkpoint missing at {ckpt_p}")
    got = sha256_file(ckpt_p)
    if got != expected:
        raise RuntimeError(
            f"{label}: checkpoint {ckpt_p} SHA-256 {got} != training record {expected}; "
            "it was replaced after training, so retrain this arm before finalizing"
        )
    return expected


def _needs_rebuild(out_bin: Path, inputs: list[Path], force: bool) -> bool:
    if force or not out_bin.exists():
        return True
    out_mtime = out_bin.stat().st_mtime
    return any(p.stat().st_mtime > out_mtime for p in inputs)


def load_stage0_meta() -> dict[str, Any]:
    p = RES_DIR / "stage0_uc8b_host_and_corpus.json"
    if not p.exists():
        raise FileNotFoundError(f"Missing Stage 0 metadata at {p}; run stage0_uc8b_corpus_and_bench.py first.")
    return json.loads(p.read_text(encoding="utf-8"))


SPLIT_NAMES = [
    "train",
    "val_general",
    "val_tech",
    "val_unicode_rich",
    "val_diacritic",
    "val_homoglyph",
]


def verified_stage0_input_digests(
    stage0: dict[str, Any],
    *,
    require_shards: bool = True,
) -> dict[str, Any]:
    """Verify on-disk SHA-256 of UC-8b image, both LUTs, and (optionally) all 12 token shards
    against stage0_uc8b_host_and_corpus.json so cached runs can never silently reuse stale inputs."""
    img = UC_NATIVE_DIR / "unicode.bin"
    expected_img = stage0["uc8b_receipt"]["image_sha256"]
    if not img.exists():
        raise FileNotFoundError(f"Compiled UC-8b image missing at {img}")
    actual_img = sha256_file(img)
    if actual_img != expected_img:
        raise RuntimeError(f"UC-8b image SHA-256 drift on disk: {actual_img} != {expected_img}")

    fl = stage0["tokenizers"]["uc8b_scalar_bpe_v2"]["feature_lut"]
    true_lut_p = SHARD_DIR / "uc_token_features.bin"
    shuf_lut_p = SHARD_DIR / "uc_token_features_shuffled.bin"
    for label, p, exp in [
        ("true_lut", true_lut_p, fl["true_sha256"]),
        ("shuf_lut", shuf_lut_p, fl["shuffled_sha256"]),
    ]:
        if not p.exists():
            raise FileNotFoundError(f"Missing {label} at {p}")
        got = sha256_file(p)
        if got != exp:
            raise RuntimeError(f"{label} SHA-256 mismatch on disk ({p}): {got} != {exp}")

    out: dict[str, Any] = {
        "uc8b_image_sha256": expected_img,
        "raw_tok_sha": stage0["tokenizers"]["raw_bpe_v1"]["tokenizer_sha256"],
        "uc_tok_sha": stage0["tokenizers"]["uc8b_scalar_bpe_v2"]["tokenizer_sha256"],
        "true_lut_sha256": fl["true_sha256"],
        "shuf_lut_sha256": fl["shuffled_sha256"],
    }
    if require_shards:
        raw_sh: dict[str, str] = {}
        uc_sh: dict[str, str] = {}
        for prefix, tok_key, dst in [
            ("raw", "raw_bpe_v1", raw_sh),
            ("uc", "uc8b_scalar_bpe_v2", uc_sh),
        ]:
            splits = stage0["tokenizers"][tok_key]["splits"]
            for sp in SPLIT_NAMES:
                p = SHARD_DIR / f"{prefix}_{sp}.bin"
                exp = splits[sp]["sha256"]
                if not p.exists():
                    raise FileNotFoundError(f"Missing token shard {p}")
                got = sha256_file(p)
                if got != exp:
                    raise RuntimeError(f"Shard {p} SHA-256 mismatch on disk: {got} != {exp}")
                dst[sp] = got
        out["raw_shard_sha256"] = raw_sh
        out["uc_shard_sha256"] = uc_sh
    return out


def uc_bundle_args(stage0: dict[str, Any]) -> list[str]:
    img = UC_NATIVE_DIR / "unicode.bin"
    if not img.exists():
        raise FileNotFoundError(f"Compiled UC-8b image missing at {img}")
    sha = stage0["uc8b_receipt"]["image_sha256"]
    return ["--uc-image", str(img), "--uc-sha", sha]


def arm_shard_and_bpt_args(arm: str, stage0: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
    use_uc = ARM_USES_UC_V2[arm]
    prefix = "uc" if use_uc else "raw"
    tok_key = "uc8b_scalar_bpe_v2" if use_uc else "raw_bpe_v1"
    splits = stage0["tokenizers"][tok_key]["splits"]

    args = [
        "--train-bin", str(SHARD_DIR / f"{prefix}_train.bin"),
        "--val-gen-bin", str(SHARD_DIR / f"{prefix}_val_general.bin"),
        "--val-tech-bin", str(SHARD_DIR / f"{prefix}_val_tech.bin"),
        "--val-uc-bin", str(SHARD_DIR / f"{prefix}_val_unicode_rich.bin"),
        "--val-dia-bin", str(SHARD_DIR / f"{prefix}_val_diacritic.bin"),
        "--val-hom-bin", str(SHARD_DIR / f"{prefix}_val_homoglyph.bin"),
        "--bpt-gen", f"{splits['val_general']['raw_bytes_per_token']:.8f}",
        "--bpt-tech", f"{splits['val_tech']['raw_bytes_per_token']:.8f}",
        "--bpt-uc", f"{splits['val_unicode_rich']['raw_bytes_per_token']:.8f}",
        "--bpt-dia", f"{splits['val_diacritic']['raw_bytes_per_token']:.8f}",
        "--bpt-hom", f"{splits['val_homoglyph']['raw_bytes_per_token']:.8f}",
    ]
    lut_kind = ARM_LUT_KIND[arm]
    if lut_kind == "true":
        args += ["--uc-lut", str(SHARD_DIR / "uc_token_features.bin")]
    elif lut_kind == "shuffled":
        args += [
            "--uc-lut", str(SHARD_DIR / "uc_token_features_shuffled.bin"),
            "--true-lut", str(SHARD_DIR / "uc_token_features.bin"),
        ]
    args += uc_bundle_args(stage0)
    return args, {
        "tokenizer": tok_key,
        "tokenizer_sha256": stage0["tokenizers"][tok_key]["tokenizer_sha256"],
        "train_raw_bpt": float(splits["train"]["raw_bytes_per_token"]),
        "lut_kind": lut_kind,
    }


def ensure_slm_engine_built(
    *,
    force: bool = False,
    bcir_root: Path | None = None,
    cc: str | None = None,
    run_gradcheck: bool = False,
    save_gradcheck: bool = False,
) -> tuple[Path, str]:
    bcir_c = resolve_bcir_c(bcir_root)
    compiler = cc or os.environ.get("CC", "gcc")
    BIN_DIR.mkdir(parents=True, exist_ok=True)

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

    obj_dir = BIN_DIR / "obj"
    obj_dir.mkdir(parents=True, exist_ok=True)
    objs: list[Path] = []
    any_recompiled = False
    for src in c_sources:
        obj = obj_dir / (src.stem + ".o")
        objs.append(obj)
        if _needs_rebuild(obj, [src, *headers], force):
            cc_cmd = [
                compiler,
                *ENGINE_CFLAGS,
                f"-I{SRC_DIR}",
                f"-I{bcir_c}",
                "-c",
                str(src),
                "-o",
                str(obj),
            ]
            subprocess.check_call(cc_cmd)
            any_recompiled = True

    if any_recompiled or not ENGINE_BIN.exists():
        link_cmd = [
            compiler,
            *ENGINE_CFLAGS,
            *[str(o) for o in objs],
            "-lpthread",
            "-lm",
            "-o",
            str(ENGINE_BIN),
        ]
        print(f"[build_slm_engine] Linking {ENGINE_BIN} with {compiler} ...")
        subprocess.check_call(link_cmd)

    digest = sha256_file(ENGINE_BIN)
    if run_gradcheck:
        print(f"[build_slm_engine] Running --gradcheck on {ENGINE_BIN} (SHA={digest[:16]}) ...")
        gc_cmd = [str(ENGINE_BIN), "--gradcheck"]
        s0_path = RES_DIR / "stage0_uc8b_host_and_corpus.json"
        if s0_path.exists() and (UC_NATIVE_DIR / "unicode.bin").exists():
            s0 = json.loads(s0_path.read_text(encoding="utf-8"))
            gc_cmd += uc_bundle_args(s0)
        out = subprocess.check_output(gc_cmd, text=True)
        doc = json.loads(out)
        if not doc.get("all_pass"):
            raise RuntimeError(f"Engine --gradcheck failed:\n{out}")
        doc["engine_sha256"] = digest
        doc["cflags"] = ENGINE_CFLAGS
        if save_gradcheck:
            RES_DIR.mkdir(parents=True, exist_ok=True)
            out_p = RES_DIR / "gradcheck_6arms.json"
            out_p.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
            print(f"[build_slm_engine] Saved {out_p}")
        print(
            f"[build_slm_engine] --gradcheck PASSED ({len(doc.get('gradcheck', []))} arms, "
            f"partial_bpe_live_resolve={doc.get('partial_bpe_live_resolve_pass')}, 0-ULP 1T==2T, decode parity)."
        )
    return ENGINE_BIN, digest


def compute_config_fingerprint(stage: str, engine_sha256: str, config: dict[str, Any]) -> str:
    payload = {
        "stage": stage,
        "engine_sha256": engine_sha256,
        "config": config,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def load_verified_runs(
    log_path: Path,
    *,
    stage: str,
    expected_engine_sha: str,
    expected_fingerprint: str,
    target_keys: set[tuple[str, int]] | None = None,
) -> dict[tuple[str, int], dict[str, Any]]:
    done: dict[tuple[str, int], dict[str, Any]] = {}
    if not log_path.exists():
        return done
    mismatches: list[str] = []
    for lineno, raw_line in enumerate(log_path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        r = json.loads(line)
        if r.get("stage") != stage:
            continue
        arm = str(r["arm"])
        seed = int(r["seed"])
        if target_keys is not None and (arm, seed) not in target_keys:
            continue
        if r.get("engine_sha256") != expected_engine_sha:
            mismatches.append(f"line {lineno} ({arm} s={seed}): engine_sha256 mismatch")
        elif r.get("config_fingerprint") != expected_fingerprint:
            mismatches.append(f"line {lineno} ({arm} s={seed}): config_fingerprint mismatch")
        else:
            done[(arm, seed)] = r
    if mismatches:
        raise RuntimeError(
            f"Provenance mismatch in {log_path} for stage={stage}:\n  "
            + "\n  ".join(mismatches[:8])
            + "\nPass --fresh to clear stale entries cleanly."
        )
    return done


def reset_stage_in_log(log_path: Path, stage: str) -> int:
    if not log_path.exists():
        return 0
    kept: list[str] = []
    removed = 0
    for raw_line in log_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        r = json.loads(line)
        if r.get("stage") == stage:
            removed += 1
        else:
            kept.append(raw_line)
    log_path.write_text(("\n".join(kept) + ("\n" if kept else "")), encoding="utf-8")
    return removed


def matched_train_rss_mean(runs: list[dict[str, Any]]) -> float:
    vals = [float(r["health"]["train_rss_mib"]) for r in runs]
    return round(sum(vals) / len(vals), 1)


def main() -> None:
    ap = argparse.ArgumentParser(description="Build bcir_uc_slm_engine and run 6-arm --gradcheck.")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--gradcheck", action="store_true")
    ap.add_argument("--save-gradcheck", action="store_true")
    ap.add_argument("--bcir-root", type=Path, default=None)
    ap.add_argument("--cc", default=None)
    args = ap.parse_args()

    eng_path, eng_sha = ensure_slm_engine_built(
        force=args.force,
        bcir_root=args.bcir_root,
        cc=args.cc,
        run_gradcheck=args.gradcheck or args.save_gradcheck,
        save_gradcheck=args.save_gradcheck,
    )
    print(json.dumps({
        "engine_bin": str(eng_path),
        "engine_sha256": eng_sha,
        "cflags": ENGINE_CFLAGS,
    }, indent=2))


if __name__ == "__main__":
    main()
