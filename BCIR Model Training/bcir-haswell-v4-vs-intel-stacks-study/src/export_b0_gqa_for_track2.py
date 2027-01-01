#!/usr/bin/env python3
"""Export trained BCIR B0_GQA L1 v4 checkpoint to flat raw binary weights + JSON
metadata for zero-Python pure C++ ggml v1.2.0 Track 2 comparison (ORT & OpenVINO dropped).
"""
from __future__ import annotations

import argparse
import json
import struct
from pathlib import Path

import numpy as np

WORK = Path(__file__).resolve().parent.parent
_CKPT_NAME = "L1_BCIR_v4_B0_GQA_st120_s101.amixckpt"
_LOCAL_CKPT = WORK / "checkpoints" / "l1" / _CKPT_NAME
_ARCHIVED_CKPT = WORK.parent / "checkpoints-2027-01" / "haswell-v4-2027-01-01" / "l1" / _CKPT_NAME
DEFAULT_CKPT = _LOCAL_CKPT if _LOCAL_CKPT.exists() else _ARCHIVED_CKPT
OUT_DIR = WORK / "build"


def parse_amixckpt(path: Path):
    """Parse AMIXCKP1 binary header matching bcir_avx2_mixer_engine.c exactly."""
    raw = path.read_bytes()
    magic = raw[:8]
    assert magic == b"AMIXCKP1", f"bad magic: {magic!r}"
    version, _pad, n_params = struct.unpack_from("<IIQ", raw, 8)
    assert version == 1, f"bad version: {version}"
    spec_off = 24
    vocab, width, heads, kvheads, layers, ff, batch, time_ = struct.unpack_from(
        "<8I", raw, spec_off
    )
    layer_mixer = list(struct.unpack_from("<64I", raw, spec_off + 32))[:layers]
    mpk_states, wedge_rank = struct.unpack_from("<2I", raw, spec_off + 288)
    rope_base, rms_eps = struct.unpack_from("<2d", raw, spec_off + 296)
    feat_dim, tied = struct.unpack_from("<2I", raw, spec_off + 312)
    (feat_gate,) = struct.unpack_from("<d", raw, spec_off + 320)
    mup_d_base, mm_mode, use_f16c_adamw, threads = struct.unpack_from(
        "<4I", raw, spec_off + 328
    )
    (seed,) = struct.unpack_from("<Q", raw, spec_off + 344)
    hdr_size = spec_off + 352
    expected_bytes = hdr_size + n_params * 4
    assert len(raw) == expected_bytes, (
        f"size mismatch: got {len(raw)}, expected {expected_bytes}"
    )
    weights = np.frombuffer(raw, dtype=np.float32, count=n_params, offset=hdr_size).copy()
    spec = {
        "vocab": vocab,
        "width": width,
        "heads": heads,
        "kvheads": kvheads,
        "layers": layers,
        "ff": ff,
        "layer_mixer": layer_mixer,
        "rope_base": rope_base,
        "rms_eps": rms_eps,
        "feat_dim": feat_dim,
        "tied": tied,
        "n_params": n_params,
        "seed": seed,
    }
    return spec, weights


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ckpt", type=Path, default=DEFAULT_CKPT)
    args = ap.parse_args()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    spec, weights = parse_amixckpt(args.ckpt)
    assert all(m == 0 for m in spec["layer_mixer"]), "Expected pure B0_GQA"
    bin_path = OUT_DIR / "b0_gqa_l1_v4_weights.bin"
    meta_path = OUT_DIR / "b0_gqa_l1_v4_meta.json"
    weights.astype(np.float32).tofile(bin_path)
    meta_path.write_text(json.dumps(spec, indent=2) + "\n")
    print(
        f"Exported B0_GQA L1 v4 ({spec['n_params']:,} params, L={spec['layers']}, D={spec['width']}, "
        f"H={spec['heads']}, HKV={spec['kvheads']}, FF={spec['ff']}, V={spec['vocab']}, tied={spec['tied']})\n"
        f"  ckpt:        {args.ckpt}\n"
        f"  raw weights: {bin_path} ({bin_path.stat().st_size / 1e6:.2f} MB)"
    )


if __name__ == "__main__":
    main()
