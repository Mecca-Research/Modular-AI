"""Measure actual packed tensor bytes and paired held-out predictions on CPU."""

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
import zlib
from pathlib import Path

import torch
from safetensors.torch import load, load_file, save


def pack(state, bits):
    stored = {}
    for k, v in state.items():
        if not v.is_floating_point() or bits == 32:
            stored[k] = v
        elif bits == 16:
            stored[k] = v.half()
        else:
            limit = (1 << (bits - 1)) - 1
            scale = v.abs().amax(-1, keepdim=True) / limit
            scale[scale == 0] = 1
            stored[k + ".scale"] = scale
            q = (v / scale).round().clamp(-limit, limit).to(torch.int8)
            if bits == 4:
                lo = (q.flatten() + 7).to(torch.uint8)
                if lo.numel() % 2:
                    lo = torch.nn.functional.pad(lo, (0, 1))
                q = lo[::2] | (lo[1::2] << 4)
            stored[k] = q
    return save(stored)


def restore(payload, template):
    data = load(payload)
    state = {}
    for k, v in template.items():
        q = data[k]
        if k + ".scale" in data:
            if q.dtype == torch.uint8:
                q = (
                    torch.stack((q & 15, q >> 4), 1)
                    .flatten()[: v.numel()]
                    .view_as(v)
                    .to(torch.int8)
                    - 7
                )
            q = q.float() * data[k + ".scale"]
        state[k] = q.to(v.dtype)
    return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bcir", type=Path, required=True)
    parser.add_argument("--study", type=Path, required=True)
    args = parser.parse_args()
    tools = args.bcir.resolve() / "database/tools"
    sys.path[:0] = [str(tools / "unicode"), str(tools), str(args.bcir.resolve())]
    os.environ["BCIR_UNICODE_ROOT"] = str(
        Path(__file__).resolve().parents[1] / "coding/formats/unicode"
    )
    from slm import rtl_prealign as rail

    torch.set_num_threads(1)
    with tempfile.TemporaryDirectory() as tmp:
        features, _, held, _ = rail.prepare(Path(tmp), rail.rp.HANGUL, "Hang")
    model = rail.study.Alignment(
        features, rail.data.RTL_PINS["Hang"].tokenizer, rail.rp.HANGUL.generation
    ).eval()
    for seed in rail.SEEDS:
        path = args.study / f"prealign/Hang/{seed}-true-direct.safetensors"
        state = load_file(path)
        for bits in (32, 16, 8, 4):
            payload = pack(state, bits)
            timings = []
            for _ in range(11):
                start = time.perf_counter_ns()
                loaded = restore(payload, state)
                timings.append(time.perf_counter_ns() - start)
            model.load_state_dict(loaded)
            stats = rail.study.stats(model, held, "true", None)
            if bits == 32:
                if not all(torch.equal(state[k], loaded[k]) for k in state):
                    raise ValueError("FP32 round-trip")
                baseline = stats["route_predictions"]
                if stats != json.loads(path.with_suffix(".json").read_bytes())["held"]:
                    raise ValueError("FP32 result drift")
            predictions = stats["route_predictions"]
            row = {
                "seed": seed,
                "bits": bits,
                "bytes": len(payload),
                "zlib_bytes": len(zlib.compress(payload, 9)),
                "median_load_us": statistics.median(timings[1:]) / 1000,
                "changed": sum(
                    a != b for a, b in zip(predictions, baseline, strict=True)
                ),
                "routes": len(predictions),
                "correct": stats["route_correct"],
                "column_hits": stats["record_correct"],
                "columns": stats["record_total"],
                "mae": statistics.mean(stats["mean_absolute_error"]),
            }
            print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
