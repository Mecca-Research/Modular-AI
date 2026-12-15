#!/usr/bin/env python3
"""Reproducible build & provenance helpers for the Haswell-EP ASM bake-off study.

Builds the exact study executables from source against BCIR's runtime/c units:
  1. bcir_xeon_bakeoff   — unified training, gradcheck, fact-probe & B=1 decode engine
  2. tokenize_fact_probe — joint-BPE boundary-preserving fact-probe tokenizer

Also provides strict run-provenance validation (`load_verified_runs`) so no stage
script can silently reuse cached results from a different engine binary or config
or stamp a new `engine_sha256` onto stale measurements.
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
MODULAR_ROOT = STUDY_DIR.parent.parent
DEFAULT_BCIR_ROOT = MODULAR_ROOT.parent / "Binary-Correspondence-Intermediate-Representation"
CACHE_DIR = Path(os.environ.get("BCIR_ASM_STUDY_CACHE", "/home/antigravity/.cache/bcir_asm_study"))
BIN_DIR = CACHE_DIR / "bin"
ENGINE_BIN = BIN_DIR / "bcir_xeon_bakeoff"
FACT_TOK_BIN = BIN_DIR / "tokenize_fact_probe"

ENGINE_CFLAGS = [
    "-std=c11",
    "-O3",
    "-march=native",
    "-ffp-contract=off",
    "-Wall",
    "-Wextra",
    "-Werror",
]

TOOL_CFLAGS = [
    "-std=c11",
    "-O2",
    "-Wall",
    "-Wextra",
    "-Werror",
]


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
        "bcir_bpe.h", "bcir_bpe.c",
        "bcir_jer.h", "bcir_jer.c",
        "bcir_sha256.h", "bcir_sha256.c",
        "bcir_runtime.h", "bcir_runtime.c",
    ]
    missing = [name for name in required if not (bcir_c / name).exists()]
    if missing:
        raise FileNotFoundError(
            f"BCIR runtime/c directory at {bcir_c} is missing required files: {missing}. "
            "Set BCIR_ROOT or pass --bcir-root pointing to a Binary-Correspondence-Intermediate-Representation checkout."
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


def _needs_rebuild(out_bin: Path, inputs: list[Path], force: bool) -> bool:
    if force or not out_bin.exists():
        return True
    out_mtime = out_bin.stat().st_mtime
    return any(p.stat().st_mtime > out_mtime for p in inputs)


def ensure_engine_built(
    *,
    force: bool = False,
    bcir_root: Path | None = None,
    cc: str | None = None,
    run_gradcheck: bool = False,
) -> tuple[Path, str]:
    """Build `bcir_xeon_bakeoff` if absent or stale; return (bin_path, sha256)."""
    bcir_c = resolve_bcir_c(bcir_root)
    compiler = cc or os.environ.get("CC", "gcc")
    BIN_DIR.mkdir(parents=True, exist_ok=True)

    c_sources = [
        SRC_DIR / "bcir_xeon_bakeoff_engine.c",
        SRC_DIR / "bcir_xeon_mixers.c",
        bcir_c / "bcir_asm_avx2.c",
        bcir_c / "bcir_tensor.c",
        bcir_c / "bcir_bpe.c",
        bcir_c / "bcir_jer.c",
        bcir_c / "bcir_sha256.c",
        bcir_c / "bcir_runtime.c",
    ]
    headers = [
        SRC_DIR / "bcir_xeon_bakeoff.h",
        bcir_c / "bcir_asm_avx2.h",
        bcir_c / "bcir_tensor.h",
        bcir_c / "bcir_bpe.h",
        bcir_c / "bcir_jer.h",
        bcir_c / "bcir_sha256.h",
        bcir_c / "bcir_runtime.h",
    ]

    if _needs_rebuild(ENGINE_BIN, c_sources + headers, force):
        cmd = [
            compiler,
            *ENGINE_CFLAGS,
            f"-I{SRC_DIR}",
            f"-I{bcir_c}",
            *[str(p) for p in c_sources],
            "-lpthread",
            "-lm",
            "-o",
            str(ENGINE_BIN),
        ]
        print(f"[build_engine] Building {ENGINE_BIN} with {compiler} ...")
        subprocess.check_call(cmd)

    digest = sha256_file(ENGINE_BIN)
    if run_gradcheck:
        print(f"[build_engine] Running --gradcheck on {ENGINE_BIN} (SHA={digest[:16]}) ...")
        out = subprocess.check_output([str(ENGINE_BIN), "--gradcheck"], text=True)
        doc = json.loads(out)
        if not doc.get("all_pass"):
            raise RuntimeError(f"Engine --gradcheck failed:\n{out}")
        print(f"[build_engine] --gradcheck PASSED ({len(doc.get('gradcheck', []))} arms, decode parity verified).")
    return ENGINE_BIN, digest


def ensure_tokenize_fact_probe_built(
    *,
    force: bool = False,
    bcir_root: Path | None = None,
    cc: str | None = None,
) -> Path:
    """Build `tokenize_fact_probe` if absent or stale; return binary path."""
    bcir_c = resolve_bcir_c(bcir_root)
    compiler = cc or os.environ.get("CC", "gcc")
    BIN_DIR.mkdir(parents=True, exist_ok=True)

    c_sources = [
        SRC_DIR / "tokenize_fact_probe.c",
        bcir_c / "bcir_bpe.c",
        bcir_c / "bcir_jer.c",
        bcir_c / "bcir_sha256.c",
        bcir_c / "bcir_runtime.c",
    ]
    headers = [
        bcir_c / "bcir_bpe.h",
        bcir_c / "bcir_jer.h",
        bcir_c / "bcir_sha256.h",
        bcir_c / "bcir_runtime.h",
    ]

    if _needs_rebuild(FACT_TOK_BIN, c_sources + headers, force):
        cmd = [
            compiler,
            *TOOL_CFLAGS,
            f"-I{bcir_c}",
            *[str(p) for p in c_sources],
            "-o",
            str(FACT_TOK_BIN),
        ]
        print(f"[build_engine] Building {FACT_TOK_BIN} with {compiler} ...")
        subprocess.check_call(cmd)
    return FACT_TOK_BIN


def compute_config_fingerprint(stage: str, engine_sha256: str, config: dict[str, Any]) -> str:
    payload = {
        "stage": stage,
        "engine_sha256": engine_sha256,
        "config": config,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _validate_run_provenance(
    run: dict[str, Any],
    *,
    stage: str,
    expected_engine_sha: str,
    expected_steps: int,
    expected_tokens: int,
    expected_moe: bool | None = None,
    expected_f16c_opt: bool | None = None,
    expected_lr: float | None = None,
    expected_fingerprint: str | None = None,
) -> list[str]:
    errs: list[str] = []
    got_sha = run.get("engine_sha256", "")
    if got_sha != expected_engine_sha:
        errs.append(f"engine_sha256 {got_sha[:12]!r} != current {expected_engine_sha[:12]!r}")
    if int(run.get("steps", -1)) != int(expected_steps):
        errs.append(f"steps {run.get('steps')} != {expected_steps}")
    if int(run.get("tokens", -1)) != int(expected_tokens):
        errs.append(f"tokens {run.get('tokens')} != {expected_tokens}")
    if expected_moe is not None and bool(run.get("moe", False)) != bool(expected_moe):
        errs.append(f"moe {run.get('moe')} != {expected_moe}")
    if expected_f16c_opt is not None and bool(run.get("f16c_opt", False)) != bool(expected_f16c_opt):
        errs.append(f"f16c_opt {run.get('f16c_opt')} != {expected_f16c_opt}")
    if expected_lr is not None:
        got_lr = run.get("lr")
        if got_lr is None or abs(float(got_lr) - float(expected_lr)) > 1e-9:
            errs.append(f"lr {got_lr} != {expected_lr}")
    if expected_fingerprint is not None:
        got_fp = run.get("config_fingerprint")
        if got_fp != expected_fingerprint:
            errs.append(
                f"config_fingerprint {str(got_fp)[:12]!r} != {expected_fingerprint[:12]!r}"
            )
    if run.get("stage") != stage:
        errs.append(f"stage {run.get('stage')!r} != {stage!r}")
    return errs


def matched_train_rss_mean(runs: list[dict[str, Any]]) -> float:
    """Return isolated training peak RSS mean (MiB), excluding post-training eval/reload inflation.

    Uses `health.train_rss_mib` (captured before checkpoint reload, 2x/4x extrapolation,
    fact-probe, and decode) when recorded on every run; for archived runs captured prior
    to `train_rss_mib`, averages only the training-only seeds (no extrapolation/decode/reload).
    """
    if all("train_rss_mib" in r.get("health", {}) for r in runs):
        vals = [float(r["health"]["train_rss_mib"]) for r in runs]
    else:
        train_only = [
            float(r["health"]["rss_mib"])
            for r in runs
            if float(r.get("extrap_2x_nll", 0.0)) == 0.0
            and float(r.get("decode", {}).get("f16c_tok_s", 0.0)) == 0.0
            and "checkpoint_sha256" not in r
        ]
        vals = train_only if train_only else [float(r["health"]["rss_mib"]) for r in runs]
    return round(sum(vals) / len(vals), 1)


def load_verified_runs(
    log_path: Path,
    *,
    stage: str,
    expected_engine_sha: str,
    expected_steps: int,
    expected_tokens: int,
    expected_moe: bool | None = None,
    expected_f16c_opt: bool | None = None,
    expected_lr_by_arm: dict[str, float] | None = None,
    expected_fingerprint: str | None = None,
    target_keys: set[tuple[str, int]] | None = None,
) -> dict[tuple[str, int], dict[str, Any]]:
    """Load cached runs for `stage` ONLY if every matching entry passes strict provenance checks.

    Raises RuntimeError if `log_path` contains runs for `stage` produced by a different
    engine binary or incompatible configuration, preventing silent reuse and false provenance.
    """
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
        exp_lr = expected_lr_by_arm.get(arm) if expected_lr_by_arm is not None else None
        errs = _validate_run_provenance(
            r,
            stage=stage,
            expected_engine_sha=expected_engine_sha,
            expected_steps=expected_steps,
            expected_tokens=expected_tokens,
            expected_moe=expected_moe,
            expected_f16c_opt=expected_f16c_opt,
            expected_lr=exp_lr,
            expected_fingerprint=expected_fingerprint,
        )
        if errs:
            mismatches.append(f"line {lineno} ({stage} {arm} s={seed}): " + "; ".join(errs))
        else:
            done[(arm, seed)] = r

    if mismatches:
        sample = "\n  ".join(mismatches[:8])
        more = f"\n  ... (+{len(mismatches) - 8} more)" if len(mismatches) > 8 else ""
        raise RuntimeError(
            f"Provenance mismatch in {log_path} for stage={stage}: refusing to reuse incompatible "
            f"cached runs or stamp mismatched engine_sha256.\n  {sample}{more}\n"
            "Pass --log-path <separate_log.jsonl> or --fresh to run cleanly under the current engine/config."
        )
    return done


def reset_stage_in_log(log_path: Path, stage: str) -> int:
    """Remove cached entries for `stage` from `log_path` (used only with explicit --fresh)."""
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


def assert_homogeneous_engine_sha(runs: list[dict[str, Any]], expected_engine_sha: str | None = None) -> str:
    """Verify all runs share a single training engine_sha256 (matching expected if supplied)."""
    shas = {r.get("engine_sha256", "") for r in runs}
    if len(shas) != 1 or "" in shas:
        raise RuntimeError(f"Non-homogeneous or missing engine_sha256 across finalized runs: {sorted(shas)}")
    only = next(iter(shas))
    if expected_engine_sha is not None and only != expected_engine_sha:
        raise RuntimeError(
            f"Finalized runs engine_sha256 ({only[:16]}) != current engine_sha256 ({expected_engine_sha[:16]})"
        )
    return only


def main() -> None:
    ap = argparse.ArgumentParser(description="Build bcir_xeon_bakeoff and tokenize_fact_probe from source.")
    ap.add_argument("--force", action="store_true", help="Force recompilation even if binaries are up to date")
    ap.add_argument("--gradcheck", action="store_true", help="Run --gradcheck after building bcir_xeon_bakeoff")
    ap.add_argument("--bcir-root", type=Path, default=None, help="Path to BCIR repo checkout")
    ap.add_argument("--cc", default=None, help="C compiler (default: $CC or gcc)")
    args = ap.parse_args()

    eng_path, eng_sha = ensure_engine_built(
        force=args.force,
        bcir_root=args.bcir_root,
        cc=args.cc,
        run_gradcheck=args.gradcheck,
    )
    tok_path = ensure_tokenize_fact_probe_built(
        force=args.force,
        bcir_root=args.bcir_root,
        cc=args.cc,
    )
    print(json.dumps({
        "engine_bin": str(eng_path),
        "engine_sha256": eng_sha,
        "tokenize_fact_probe_bin": str(tok_path),
        "tokenize_fact_probe_sha256": sha256_file(tok_path),
        "cflags": ENGINE_CFLAGS,
    }, indent=2))


if __name__ == "__main__":
    main()
