"""Stage 3: Full-Scale 600M -> 800M -> 1.02B Inference Throughput (B=1,4,8 +
Lossless MTP-4 Self-Speculative Decode), Prefill TTFT (T=128..512), Quantization
P4 Fidelity Showdown (UPER-Q4 vs HIGGS-4 vs SVDQuant(r=16)+HIGGS-4 vs HIGGS-DP),
NAMM + L3 Sink/Win ColdQ4 4K->128K KV Scaling, and 3-Tier BCIR-HAM / SlimLM
Deployment Frontier.
"""

from __future__ import annotations

import array
import ctypes
import gc
import json
from pathlib import Path

from common_17p import (
    QUANT_BCIRQ8,
    QUANT_FP16,
    QUANT_FP32,
    QUANT_HIGGS4,
    QUANT_HIGGS_DP_MIX,
    QUANT_NAMES,
    QUANT_SVD_HIGGS4,
    QUANT_UPER_Q4,
    RESULTS_DIR,
    HamReport,
    KvReport,
    QuantDecodeReport,
    Stats,
    get_full_scale_specs,
    load_lib,
    save_json,
    struct_to_dict,
)

CORPUS_CACHE = Path("/tmp/bcir_17p_corpus")


def load_val_prompt(seq_len: int = 512) -> ctypes.Array:
    raw = (CORPUS_CACHE / "D1_gpt_ai_math_systems_val.btks").read_bytes()
    arr = array.array("H")
    arr.frombytes(raw[64:])
    return (ctypes.c_uint32 * seq_len)(*[int(arr[100 + i]) for i in range(seq_len)])


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--part",
        default="all",
        choices=["all", "m1", "m2", "m3", "m4", "m5", "merge"],
    )
    args = parser.parse_args()

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    parts_dir = Path("/tmp/bcir_17p_ooc/stage3_parts")
    parts_dir.mkdir(parents=True, exist_ok=True)

    lib = load_lib(force=False)
    specs = get_full_scale_specs(vocab=8192, threads=2)
    prompt_512 = load_val_prompt(512)

    # Load HIGGS DP per-layer schedules computed by BCIR's native oracle in Stage 1
    s1_path = RESULTS_DIR / "stage1_17paper_viability_and_star.json"
    dp_bits_map: dict[str, list[int]] = {}
    if s1_path.exists():
        s1 = json.loads(s1_path.read_text(encoding="utf-8"))
        for k, v in s1.get("higgs_dp_allocations", {}).items():
            dp_bits_map[k] = [int(b) for b in v["chosen_bits"]]

    primary_models = [
        ("m1", "M1_BCIR_v1_ASN1_600M", "600M_24L", 192.0, [QUANT_FP16, QUANT_UPER_Q4, QUANT_HIGGS4, QUANT_SVD_HIGGS4]),
        ("m2", "M2_BCIR_Next_600M", "600M_24L", 192.0, [QUANT_FP32, QUANT_FP16, QUANT_BCIRQ8, QUANT_UPER_Q4, QUANT_HIGGS4, QUANT_SVD_HIGGS4, QUANT_HIGGS_DP_MIX]),
        ("m3", "M3_BCIR_AoE_LinOSS_600M", "600M_24L", 192.0, [QUANT_FP16, QUANT_HIGGS4, QUANT_SVD_HIGGS4]),
        ("m4", "M4_BCIR_Next_800M", "800M_24L", 256.0, [QUANT_FP16, QUANT_UPER_Q4, QUANT_HIGGS4, QUANT_SVD_HIGGS4, QUANT_HIGGS_DP_MIX]),
        ("m5", "M5_BCIR_Next_1B", "1B_28L", 320.0, [QUANT_FP16, QUANT_UPER_Q4, QUANT_HIGGS4, QUANT_SVD_HIGGS4, QUANT_HIGGS_DP_MIX]),
    ]

    want = {args.part} if args.part != "all" else {"m1", "m2", "m3", "m4", "m5", "merge"}

    for tag, name, dp_key, ham_ram_cap, q_modes in primary_models:
        if tag not in want:
            continue
        sp = specs[name]
        print(f"\n=== STAGE 3 ({tag}): Benchmarking {name} ({sp.d}d x {sp.layers}L) ===")
        m = lib.bcir_17p_model_create(ctypes.byref(sp), 0, None)
        assert m, f"Failed creating {name}"
        st = Stats()
        lib.bcir_17p_model_get_stats(m, ctypes.byref(st))

        # 1. Quantization P4 Fidelity & Batched Decode (B=1,4,8 + Lossless MTP-4)
        q_rows: list[dict[str, object]] = []
        dp_arr = None
        if dp_key in dp_bits_map and len(dp_bits_map[dp_key]) >= sp.layers:
            dp_arr = (ctypes.c_uint8 * sp.layers)(*dp_bits_map[dp_key][: sp.layers])

        for qm in q_modes:
            qrep = QuantDecodeReport()
            gen_steps = 6 if st.total_params < 700_000_000 else 4
            assert lib.bcir_17p_quant_decode_bench(
                m, prompt_512, 32, gen_steps, qm, 16,
                dp_arr if qm == QUANT_HIGGS_DP_MIX else None,
                0.12, ctypes.byref(qrep),
            ) == 0
            assert qrep.n_nonfinite == 0 and qrep.mtp_exact_match == 1
            row = struct_to_dict(qrep)
            row["quant_name"] = QUANT_NAMES[qm]
            q_rows.append(row)
            print(
                f"  [{QUANT_NAMES[qm]:24s}] pack={qrep.packed_total_mib:6.1f} MiB ({qrep.bits_per_weight:4.2f} bpw) "
                f"| B1={qrep.tok_per_s_b1:5.1f} | MTP={qrep.tok_per_s_mtp_b1:5.1f} | B4={qrep.tok_per_s_b4:5.1f} | B8={qrep.tok_per_s_b8:5.1f} tok/s "
                f"| KL={qrep.kl_div_vs_f32:.5f} | L2={qrep.rel_logit_l2_diff:.4f} | top1={qrep.top1_match}"
            )

        # 2. Prefill Throughput (T = 128, 256, 512)
        p_rows: list[dict[str, object]] = []
        for seq_t in (128, 256, 512):
            ttft = ctypes.c_double(0.0)
            tps = ctypes.c_double(0.0)
            assert lib.bcir_17p_prefill_bench(m, prompt_512, seq_t, 1, ctypes.byref(ttft), ctypes.byref(tps)) == 0
            p_rows.append({
                "seq_len": seq_t,
                "ttft_ms": round(ttft.value, 2),
                "prefill_tok_s": round(tps.value, 2),
            })
        print(
            "  Prefill: "
            + " | ".join(f"T={r['seq_len']}: {r['prefill_tok_s']:.1f} tok/s ({r['ttft_ms']:.0f} ms)" for r in p_rows)
        )

        # 3. NAMM + L3 Sink/Win ColdQ4 Long-Context KV Cache (4K -> 16K -> 64K -> 128K)
        k_rows: list[dict[str, object]] | None = None
        if name in ("M2_BCIR_Next_600M", "M4_BCIR_Next_800M", "M5_BCIR_Next_1B"):
            k_rows = []
            for ctx_len in (4096, 16384, 65536, 131072):
                krep = KvReport()
                assert lib.bcir_17p_namm_kv_bench(m, ctx_len, 4, 256, 2026 + ctx_len, ctypes.byref(krep)) == 0
                k_rows.append(struct_to_dict(krep))
            k128 = k_rows[-1]
            print(
                f"  NAMM KV @ 128K: DenseFP16={k128['dense_fp16_kv_mib']:.1f} MiB -> "
                f"SinkWinQ4={k128['sink_win_q4_kv_mib']:.1f} MiB -> "
                f"NAMM+SinkWinQ4={k128['namm_sink_q4_kv_mib']:.1f} MiB "
                f"(evict={100*k128['namm_eviction_ratio']:.1f}%, needle_recall={100*k128['needle_recall_namm']:.0f}%)"
            )

        # 4. 3-Tier BCIR-HAM Serving (Disk/NVMe -> RAM -> L3/L1) under tight RAM cap!
        hrep = HamReport()
        bpath = f"/tmp/bcir_17p_ham_{name}.bin".encode("utf-8")
        assert lib.bcir_17p_ham_serve_bench(
            m, prompt_512, 32, 4, QUANT_SVD_HIGGS4, bpath, ham_ram_cap, ctypes.byref(hrep)
        ) == 0
        assert hrep.parity_zero_diff == 1 and hrep.tmsao3_refused_on_kvm == 1
        print(
            f"  BCIR-HAM (cap={ham_ram_cap:.0f} MiB): disk={hrep.disk_bundle_mib:.1f} MiB -> "
            f"RAM={hrep.ram_resident_mib:.1f} MiB | hit={100*hrep.cold_expert_hit_rate:.1f}% | "
            f"KVM virtio={hrep.virtio_read_gb_s:.2f} GB/s | HAM B1={hrep.ham_tok_per_s_b1:.1f} / "
            f"MTP={hrep.ham_tok_per_s_mtp_b1:.1f} / B8={hrep.ham_tok_per_s_b8:.1f} tok/s | "
            f"Gen4 NVMe(modelled) B8={hrep.modelled_nvme_gen4_tok_s_b8:.1f} tok/s | parity=0-diff | TMSAO3=REFUSED(G7)"
        )

        part_peak = lib.bcir_17p_peak_rss_mib()
        save_json(parts_dir / f"{tag}.json", {
            "name": name,
            "quant": q_rows,
            "prefill": p_rows,
            "kv": k_rows,
            "ham": struct_to_dict(hrep),
            "peak_rss_mib": round(part_peak, 1),
        })

        lib.bcir_17p_model_destroy(m)
        gc.collect()

    if "merge" in want:
        quant_results: dict[str, list[dict[str, object]]] = {}
        prefill_results: dict[str, list[dict[str, object]]] = {}
        kv_results: dict[str, list[dict[str, object]]] = {}
        ham_results: dict[str, dict[str, object]] = {}
        peak_rss = 0.0
        for tag, _, _, _, _ in primary_models:
            d = json.loads((parts_dir / f"{tag}.json").read_text(encoding="utf-8"))
            nm = d["name"]
            quant_results[nm] = d["quant"]
            prefill_results[nm] = d["prefill"]
            if d["kv"] is not None:
                kv_results[nm] = d["kv"]
            ham_results[nm] = d["ham"]
            peak_rss = max(peak_rss, float(d["peak_rss_mib"]))
        report = {
            "stage": "stage3_throughput_quant_kv_ham",
            "quant_and_decode": quant_results,
            "prefill": prefill_results,
            "namm_long_context_kv": kv_results,
            "bcir_ham_3tier": ham_results,
            "peak_rss_mib": round(peak_rss, 1),
        }
        save_json(RESULTS_DIR / "stage3_throughput_quant_kv_ham.json", report)
        print(f"\n[stage3] MERGED -> {RESULTS_DIR / 'stage3_throughput_quant_kv_ham.json'} (peak RSS={peak_rss:.1f} MiB)")


if __name__ == "__main__":
    main()
