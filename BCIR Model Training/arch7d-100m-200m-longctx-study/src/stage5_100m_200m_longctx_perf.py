#!/usr/bin/env python3
"""Stage 5: Bare-Metal Synthetic Tiled Cache-Occupancy Decode Throughput, Scan Share &
State-RAM Frontier (T = 512 -> 131,072 = 128K) on Trained BCIR-Arch7d-100M (102.455M) and
BCIR-Arch7d-200M (208.741M) vs GQA_Full-100M and GQA_Full-200M.
Note: uses bcir_lc_bench_decode_at_len (128-token seed tiled to fill_len slots, 4..6 timed
full-scan decode steps) to measure decode latency and state footprint at high cache occupancy,
NOT full 128K sequential recurrent-state stability."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, List

import numpy as np

from common_longctx import (
    LOGN_OFF,
    OPT_Q8_BF16_GRAD,
    RESULTS_DIR,
    Abi6Model,
    LongCtxEngine,
    default_policy,
    host_provenance,
    load_wikitext_bytes,
    make_arch7d_100m_spec,
    make_arch7d_200m_spec,
    make_gqa_spec,
    peak_rss_mib,
    write_csv,
    write_json,
)


def bench_model_streaming(
    name: str,
    spec_fn,
    weights_path: Path | None,
    horizons: List[int],
    seed_tokens: np.ndarray,
    allow_init_fallback: bool = False,
) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if weights_path is not None:
        if weights_path.exists():
            weights_source = "trained_stage2"
        elif allow_init_fallback:
            weights_source = "seeded_init_fallback"
        else:
            raise FileNotFoundError(
                f"Required Stage 2 trained checkpoint missing for {name}: {weights_path} "
                f"(run stage2_train_100m_200m.py first or pass --allow-init-fallback)"
            )
    else:
        weights_source = "seeded_init"

    use_ckpt = weights_source == "trained_stage2"
    sp = spec_fn(batch=1, seq=64, skip_init=(1 if use_ckpt else 0))
    with Abi6Model(sp, default_policy(OPT_Q8_BF16_GRAD)) as m:
        if use_ckpt:
            assert weights_path is not None
            m.load_weights(np.load(weights_path))
        n_params = m.n_params
        # Check exact streaming cache allocation before allocating huge GQA 128K cache
        kv_bt = m.mem_stats()["infer_kv_bytes_per_tok"]
        rec_b = m.mem_stats()["infer_rec_state_bytes"]
        for T in horizons:
            est_state_mib = (rec_b + kv_bt * (T + 16)) / (1024.0 ** 2)
            # Keep total RAM safely under 5.5 GiB on our 7.8 GiB host
            if est_state_mib > 2600.0:
                rows.append({
                    "model": name,
                    "weights_source": weights_source,
                    "n_params": n_params,
                    "horizon_T": T,
                    "measured": False,
                    "oom_guard_reason": f"state_alone={est_state_mib:.1f}MiB exceeds safe 7.8GiB host budget",
                    "state_mib": round(est_state_mib, 2),
                    "kv_mib": round((kv_bt * T) / (1024.0 ** 2), 2),
                    "rec_mib": round(rec_b / (1024.0 ** 2), 2),
                    "ms_per_tok": "",
                    "tok_per_s": "",
                    "attn_scan_ms_per_tok": "",
                    "proj_ms_per_tok": "",
                    "attn_scan_pct": "",
                    "mean_attn_entropy": "",
                    "max_gdn_state_norm": "",
                    "nonfinite": 0,
                })
                print(f"  {name:20s} [{weights_source}] T={T:6d}: SKIPPED (state={est_state_mib:.1f} MiB exceeds 7.8 GiB safe budget)")
                continue

            with LongCtxEngine(m, max_seq=T + 16, threads=2) as lc:
                cfg = lc.make_cfg(nope_logn_mode=LOGN_OFF, train_ctx=1024, far_dist_thresh=512)
                n_dec = 6 if T <= 32768 else 4
                r = lc.bench_decode_at_len(seed_tokens, fill_len=T, n_decode_steps=n_dec, cfg=cfg)
                row = {
                    "model": name,
                    "weights_source": weights_source,
                    "n_params": n_params,
                    "horizon_T": T,
                    "measured": True,
                    "oom_guard_reason": "",
                    "state_mib": round(r["state_bytes"] / (1024.0 ** 2), 2),
                    "kv_mib": round(r["kv_cache_bytes"] / (1024.0 ** 2), 2),
                    "rec_mib": round(r["rec_state_bytes"] / (1024.0 ** 2), 2),
                    "ms_per_tok": round(r["ms_per_tok"], 2),
                    "tok_per_s": round(r["tok_per_s"], 2),
                    "attn_scan_ms_per_tok": round(r["attn_scan_ms_per_tok"], 2),
                    "proj_ms_per_tok": round(r["proj_ms_per_tok"], 2),
                    "attn_scan_pct": round(r["attn_scan_pct"], 1),
                    "mean_attn_entropy": round(r["mean_attn_entropy"], 4),
                    "max_gdn_state_norm": round(r["max_gdn_state_norm"], 4),
                    "nonfinite": int(r["nonfinite"]),
                }
                rows.append(row)
                print(
                    f"  {name:20s} [{weights_source}] T={T:6d}: {row['ms_per_tok']:6.2f} ms/tok ({row['tok_per_s']:5.2f} tok/s) | "
                    f"proj={row['proj_ms_per_tok']:5.2f}ms scan={row['attn_scan_ms_per_tok']:5.2f}ms ({row['attn_scan_pct']:4.1f}%) | "
                    f"state={row['state_mib']:6.1f}MiB (KV={row['kv_mib']:.1f}, Rec={row['rec_mib']:.1f}) nf={row['nonfinite']}"
                )
    return rows


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--allow-init-fallback",
        action="store_true",
        help="Allow seeded initialization if /tmp/arch7d_{100m,200m}_trained.npy is absent (explicitly tagged in outputs).",
    )
    args = ap.parse_args()

    t0 = time.perf_counter()
    test_s = load_wikitext_bytes("test")
    seed_toks = test_s[:128].copy()
    horizons = [512, 2048, 8192, 32768, 65536, 131072]

    gqa100_fn = lambda batch=1, seq=64, skip_init=0: make_gqa_spec(1024, 12, 16, 4, 1920, batch=batch, seq=seq, skip_init=skip_init)
    gqa200_fn = lambda batch=1, seq=64, skip_init=0: make_gqa_spec(1280, 16, 20, 4, 2432, batch=batch, seq=seq, skip_init=skip_init)

    print("=== 5. BARE-METAL 100M & 200M SYNTHETIC TILED CACHE-OCCUPANCY DECODE FRONTIER (T = 512 -> 131,072 = 128K) ===")
    all_rows: List[Dict[str, Any]] = []
    all_rows.extend(
        bench_model_streaming(
            "BCIR_Arch7d_100M", make_arch7d_100m_spec, Path("/tmp/arch7d_100m_trained.npy"),
            horizons, seed_toks, allow_init_fallback=args.allow_init_fallback,
        )
    )
    all_rows.extend(bench_model_streaming("GQA_Full_100M", gqa100_fn, None, horizons, seed_toks))
    all_rows.extend(
        bench_model_streaming(
            "BCIR_Arch7d_200M", make_arch7d_200m_spec, Path("/tmp/arch7d_200m_trained.npy"),
            horizons, seed_toks, allow_init_fallback=args.allow_init_fallback,
        )
    )
    all_rows.extend(bench_model_streaming("GQA_Full_200M", gqa200_fn, None, horizons, seed_toks))

    write_csv(RESULTS_DIR / "stage5_100m_200m_decode_128k.csv", all_rows, list(all_rows[0].keys()))
    write_json(
        RESULTS_DIR / "stage5_100m_200m_longctx_perf.json",
        {
            "stage": "stage5_100m_200m_longctx_perf",
            "benchmark_mode": "synthetic_tiled_cache_occupancy",
            "seed_tokens": int(seed_toks.size),
            "note": "Measures decode latency, attention-scan share, and live state RAM at tiled cache occupancy T (4-6 full-scan steps after 128-token seed); does not advance recurrent states through intervening tokens.",
            "provenance": host_provenance(),
            "decode_frontier": all_rows,
            "peak_rss_mib": peak_rss_mib(),
            "wall_s": round(time.perf_counter() - t0, 2),
        },
    )
    print(f"Stage 5 COMPLETE in {time.perf_counter() - t0:.1f}s (peak_rss={peak_rss_mib():.1f} MiB)")


if __name__ == "__main__":
    main()
