#!/usr/bin/env python3
"""Stage 3: Extreme Zero-Shot Context Extrapolation (T = 64 -> 65,536 = 128x Train T)
on Converged BCIR-Arch7d-10M (1.114M-tok BCIRQ8 v1 checkpoint, T_train=512):
  3A. SHA-256-verified Fixed-Target Tail Accuracy & PPL across 11 doublings (64..65,536)
  3B. Continuous 32,768-byte Stream Position-Bucketed Profile + Attention Entropy/Sink/GDN2 Norm
  3C. Natural WikiText-2 Long-Range Entity/8-Gram Copy Recall (D = 64..32,768)
  3D. Zero-Retrain NoPE log_n / Scalable-Softmax Temperature Scaling Audit (32K stream + 64K fixed-tail)."""
from __future__ import annotations

import hashlib
import math
import time
from typing import Any, Dict, List

import numpy as np

from common_longctx import (
    LOGN_LINEAR,
    LOGN_OFF,
    LOGN_SQRT,
    OPT_Q8_BF16_GRAD,
    RESULTS_DIR,
    Abi6Model,
    LongCtxEngine,
    default_policy,
    host_provenance,
    load_bcirq8_10m_weights,
    load_wikitext_bytes,
    make_arch7d_10m_spec,
    peak_rss_mib,
    write_csv,
    write_json,
)


def main() -> None:
    import argparse
    import json

    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--part",
        choices=("3a_short", "3a_32k", "3a_64k", "3b_0", "3b_1", "3b_2", "3b_3", "3b_128k", "all"),
        default="all",
    )
    args = ap.parse_args()

    t0 = time.perf_counter()
    test_s = load_wikitext_bytes("test")
    assert len(test_s) >= 200000, f"WikiText-2 test stream too short: {len(test_s)}"

    json_path = RESULTS_DIR / "stage3_extreme_extrap_64k.json"
    doc: Dict[str, Any] = json.loads(json_path.read_text(encoding="utf-8")) if json_path.exists() else {}

    anchors_64 = [70000, 140000, 210000, 280000]
    anchors_64 = [a for a in anchors_64 if a + 2 < len(test_s)]
    ref_tail_bytes = b"".join(test_s[a - 64 : a].astype(np.uint8).tobytes() for a in anchors_64)
    tail_sha256 = hashlib.sha256(ref_tail_bytes).hexdigest()

    sp = make_arch7d_10m_spec(batch=1, seq=512, threads=2, skip_init=1)
    with Abi6Model(sp, default_policy(OPT_Q8_BF16_GRAD)) as m:
        w, ckpt_meta = load_bcirq8_10m_weights(m)
        m.load_weights(w)

        with LongCtxEngine(m, max_seq=131200, threads=2) as lc:
            cfg_off = lc.make_cfg(nope_logn_mode=LOGN_OFF, train_ctx=512, far_dist_thresh=512)

            part_horizons: List[int] = []
            if args.part == "3a_short":
                part_horizons = [64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384]
            elif args.part == "3a_32k":
                part_horizons = [32768]
            elif args.part == "3a_64k":
                part_horizons = [65536]
            elif args.part == "all":
                part_horizons = [64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768, 65536]

            if part_horizons:
                print(f"=== 3A ({args.part}). FIXED-TARGET EXTRAPOLATION (T={part_horizons}, sha={tail_sha256[:12]}) ===")
                fixed_map: Dict[int, Dict[str, Any]] = {
                    int(r["horizon_T"]): r for r in doc.get("fixed_tail_horizons", [])
                }
                for T in part_horizons:
                    ce_acc, hit_acc, ent_acc, sink_acc, far_acc = 0.0, 0.0, 0.0, 0.0, 0.0
                    max_sn, tot_ms, scan_ms, st_b, kv_b, rec_b, nf_tot = 0.0, 0.0, 0.0, 0, 0, 0, 0
                    scored_check = []
                    for a in anchors_64:
                        tk = test_s[a - T - 1 : a - 1].copy()
                        tg = test_s[a - T : a].copy()
                        scored_check.append(tg[T - 64 : T].astype(np.uint8).tobytes())
                        res = lc.eval_stream(tk, tg, eval_start=T - 64, cfg=cfg_off)
                        ce_acc += res["ce"]
                        hit_acc += res["accuracy"]
                        ent_acc += res["mean_attn_entropy"]
                        sink_acc += res["mean_attn_sink"]
                        far_acc += res["mean_far_attn_mass"]
                        max_sn = max(max_sn, res["max_gdn_state_norm"])
                        tot_ms += res["total_ms"]
                        scan_ms += res["attn_scan_ms"]
                        st_b = res["state_bytes"]
                        kv_b = res["kv_cache_bytes"]
                        rec_b = res["rec_state_bytes"]
                        nf_tot += res["nonfinite"]
                    assert hashlib.sha256(b"".join(scored_check)).hexdigest() == tail_sha256
                    na = float(len(anchors_64))
                    ce = ce_acc / na
                    row = {
                        "horizon_T": T,
                        "extrap_mult": round(T / 512.0, 4),
                        "fixed_tail_ce": round(ce, 5),
                        "fixed_tail_ppl": round(math.exp(min(ce, 50.0)), 4),
                        "fixed_tail_bpb": round(ce / math.log(2.0), 4),
                        "fixed_tail_acc": round(hit_acc / na, 4),
                        "mean_attn_entropy": round(ent_acc / na, 4),
                        "mean_attn_sink": round(sink_acc / na, 5),
                        "mean_far_attn_mass": round(far_acc / na, 4),
                        "max_gdn_state_norm": round(max_sn, 4),
                        "state_mib": round(st_b / (1024.0 ** 2), 3),
                        "kv_mib": round(kv_b / (1024.0 ** 2), 3),
                        "rec_mib": round(rec_b / (1024.0 ** 2), 3),
                        "stream_tok_per_s": round((len(anchors_64) * T) / max(1e-6, tot_ms / 1000.0), 1),
                        "attn_scan_pct": round(100.0 * scan_ms / max(1e-6, tot_ms), 1),
                        "nonfinite": nf_tot,
                    }
                    fixed_map[T] = row
                    print(
                        f"  T={T:5d} ({row['extrap_mult']:6.2f}x): CE={row['fixed_tail_ce']:.4f} "
                        f"(PPL={row['fixed_tail_ppl']:6.3f}, acc={100*row['fixed_tail_acc']:5.2f}%) | "
                        f"ent={row['mean_attn_entropy']:.3f} sink={row['mean_attn_sink']:.4f} "
                        f"far={row['mean_far_attn_mass']:.3f} | S_norm={row['max_gdn_state_norm']:.2f} | "
                        f"state={row['state_mib']:5.2f}MiB | {row['stream_tok_per_s']:6.1f} tok/s (scan {row['attn_scan_pct']:.1f}%)"
                    )
                fixed_rows = [fixed_map[k] for k in sorted(fixed_map.keys())]
                write_csv(RESULTS_DIR / "stage3_fixed_tail_64_to_64k.csv", fixed_rows, list(fixed_rows[0].keys()))
                doc["fixed_tail_horizons"] = fixed_rows

            all_regimes = [
                ("Unscaled_NoPE", lc.make_cfg(nope_logn_mode=LOGN_OFF, train_ctx=512, far_dist_thresh=512)),
                ("LogN_Sqrt_Qwen", lc.make_cfg(nope_logn_mode=LOGN_SQRT, train_ctx=512, far_dist_thresh=512)),
                ("LogN_Linear_k015", lc.make_cfg(nope_logn_mode=LOGN_LINEAR, train_ctx=512, logn_kappa=0.15, far_dist_thresh=512)),
                ("LogN_Linear_k030", lc.make_cfg(nope_logn_mode=LOGN_LINEAR, train_ctx=512, logn_kappa=0.30, far_dist_thresh=512)),
            ]
            sel_regimes = []
            if args.part in ("3b_0", "3b_1", "3b_2", "3b_3"):
                sel_regimes = [all_regimes[int(args.part.split("_")[1])]]
            elif args.part == "all":
                sel_regimes = all_regimes

            if sel_regimes:
                stream_32k = test_s[:32769].copy()
                pos_edges = [0, 512, 1024, 2048, 4096, 8192, 16384, 32768]
                dist_edges = [64, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768]
                print(f"\n=== 3B-3D ({args.part}). CONTINUOUS 32K STREAM + NATURAL 8-GRAM COPY RECALL + 64K FIXED-TAIL NoPE log_n ===")
                reg_map: Dict[str, Dict[str, Any]] = {r["regime"]: r for r in doc.get("logn_regimes_64k", [])}
                bkt_by_reg: Dict[str, List[Dict[str, Any]]] = doc.get("_buckets_by_regime", {})
                cpy_by_reg: Dict[str, List[Dict[str, Any]]] = doc.get("_copy_by_regime", {})
                for rname, rcfg in sel_regimes:
                    sc_res = lc.eval_stream_and_copy(
                        stream_32k, needle_len=8, min_dist=64,
                        dist_edges=dist_edges, pos_edges=pos_edges, cfg=rcfg,
                    )
                    bkt_by_reg[rname] = [{"regime": rname, **b} for b in sc_res["buckets"]]
                    cpy_by_reg[rname] = [{"regime": rname, **b} for b in sc_res["distance_buckets"]]

                    # Evaluate 64K fixed tail on first 2 disjoint anchors (128 SHA-verified target bytes)
                    ft_ce_list, ft_acc_list, ft_ent_list = [], [], []
                    for a in anchors_64[:2]:
                        tk = test_s[a - 65536 - 1 : a - 1].copy()
                        tg = test_s[a - 65536 : a].copy()
                        fr = lc.eval_stream(tk, tg, eval_start=65536 - 64, cfg=rcfg)
                        ft_ce_list.append(fr["ce"])
                        ft_acc_list.append(fr["accuracy"])
                        ft_ent_list.append(fr["mean_attn_entropy"])

                    near_b = [b for b in sc_res["distance_buckets"] if b["d_max"] <= 512 and b["count"] > 0]
                    mid_b = [b for b in sc_res["distance_buckets"] if 512 <= b["d_min"] and b["d_max"] <= 4096 and b["count"] > 0]
                    far_b = [b for b in sc_res["distance_buckets"] if b["d_min"] >= 4096 and b["count"] > 0]
                    wavg = lambda bs, k: (
                        sum(b[k] * b["count"] for b in bs) / max(1, sum(b["count"] for b in bs))
                    )
                    rec = {
                        "regime": rname,
                        "stream_32k_ce": round(sc_res["ce"], 5),
                        "stream_32k_ppl": round(sc_res["ppl"], 4),
                        "stream_32k_bpb": round(sc_res["bpb"], 4),
                        "stream_32k_acc": round(sc_res["accuracy"], 4),
                        "fixed_tail_64k_ce": round(float(np.mean(ft_ce_list)), 5),
                        "fixed_tail_64k_ppl": round(math.exp(float(np.mean(ft_ce_list))), 4),
                        "fixed_tail_64k_acc": round(float(np.mean(ft_acc_list)), 4),
                        "fixed_tail_64k_entropy": round(float(np.mean(ft_ent_list)), 4),
                        "mean_attn_entropy_32k": round(sc_res["mean_attn_entropy"], 4),
                        "mean_attn_sink_32k": round(sc_res["mean_attn_sink"], 5),
                        "mean_far_attn_mass_32k": round(sc_res["mean_far_attn_mass"], 4),
                        "max_gdn_state_norm": round(sc_res["max_gdn_state_norm"], 4),
                        "copy_near_64_512_acc": round(wavg(near_b, "copy_acc"), 4),
                        "copy_mid_512_4k_acc": round(wavg(mid_b, "copy_acc"), 4),
                        "copy_far_4k_32k_acc": round(wavg(far_b, "copy_acc"), 4),
                        "copy_near_prob": round(wavg(near_b, "copy_prob"), 4),
                        "copy_mid_prob": round(wavg(mid_b, "copy_prob"), 4),
                        "copy_far_prob": round(wavg(far_b, "copy_prob"), 4),
                        "copy_events_total": sum(b["count"] for b in sc_res["distance_buckets"]),
                        "stream_32k_tok_per_s": round(sc_res["tok_per_s"], 1),
                        "nonfinite": int(sc_res["nonfinite"]),
                    }
                    reg_map[rname] = rec
                    print(
                        f"  {rname:18s}: 32K_CE={rec['stream_32k_ce']:.4f} (PPL {rec['stream_32k_ppl']:.3f}) | "
                        f"tail64K={rec['fixed_tail_64k_ppl']:.3f} (H64K={rec['fixed_tail_64k_entropy']:.3f}) | "
                        f"copy_acc near/mid/far={100*rec['copy_near_64_512_acc']:.1f}%/"
                        f"{100*rec['copy_mid_512_4k_acc']:.1f}%/{100*rec['copy_far_4k_32k_acc']:.1f}% "
                        f"(events={rec['copy_events_total']})"
                    )
                order = [n for n, _ in all_regimes if n in reg_map]
                regime_results = [reg_map[n] for n in order]
                bucket_rows = [row for n in order for row in bkt_by_reg.get(n, [])]
                copy_rows = [row for n in order for row in cpy_by_reg.get(n, [])]
                write_csv(RESULTS_DIR / "stage3_stream32k_pos_buckets.csv", bucket_rows, list(bucket_rows[0].keys()))
                write_csv(RESULTS_DIR / "stage3_natural_copy_recall_32k.csv", copy_rows, list(copy_rows[0].keys()))
                write_csv(RESULTS_DIR / "stage3_logn_regimes_64k.csv", regime_results, list(regime_results[0].keys()))
                doc["logn_regimes_64k"] = regime_results
                doc["_buckets_by_regime"] = bkt_by_reg
                doc["_copy_by_regime"] = cpy_by_reg

            if args.part in ("3b_128k", "all"):
                d128k = lc.bench_decode_at_len(test_s[:256].copy(), 131072, n_decode_steps=16, cfg=cfg_off)
                d128k["probe_mode"] = "synthetic_tiled_cache_occupancy"
                d128k["seed_tokens"] = 256
                d128k["note"] = (
                    "Synthetic tiled cache-occupancy decode latency and state-RAM benchmark "
                    "(256-token seed tiled to 131,072 slots, 16 timed steps); does not advance "
                    "recurrent states through intervening tokens."
                )
                print(
                    f"\n  10M @ 128K tiled cache occupancy (131,072 slots, 256-tok seed, 16 steps): "
                    f"decode={d128k['ms_per_tok']:.2f} ms/tok ({d128k['tok_per_s']:.1f} tok/s), "
                    f"scan={d128k['attn_scan_pct']:.1f}%, "
                    f"state={d128k['state_bytes']/(1024**2):.2f} MiB (KV={d128k['kv_cache_bytes']/(1024**2):.2f}, "
                    f"Rec={d128k['rec_state_bytes']/(1024**2):.2f})"
                )
                doc["decode_128k_probe"] = d128k

    doc["stage"] = "stage3_extreme_extrap_64k"
    doc["provenance"] = host_provenance()
    doc["checkpoint_meta"] = ckpt_meta
    doc["fixed_tail_sha256"] = tail_sha256
    doc["anchors_64"] = anchors_64
    doc["peak_rss_mib"] = max(float(doc.get("peak_rss_mib", 0.0)), peak_rss_mib())
    doc["last_part_wall_s"] = round(time.perf_counter() - t0, 2)
    write_json(json_path, doc)
    print(f"Stage 3 (part={args.part}) COMPLETE in {time.perf_counter() - t0:.1f}s (peak_rss={peak_rss_mib():.1f} MiB)")


if __name__ == "__main__":
    main()
