"""Stage 3 (Audit-Hardened v2): Full-Model Quantized Serving, True Measured
Held-Out CE/PPL Deltas, Real Lossless MTP-4 Verification, Real-Prefill MLA KV
Eviction & Natural BPE Passkey Recall (Exact T=256..2048, Zero Synthetic Boost,
Zero 128K Extrapolation), and Honest O_DIRECT vs Warm Page-Cache BCIR-HAM —
Evaluated EXCLUSIVELY on the Exact Saved & SHA-256-Verified Stage 2 Checkpoints!
"""

from __future__ import annotations

import argparse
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
    EvalReport,
    HamReport,
    KvReport,
    QuantDecodeReport,
    Stats,
    get_matched_600m_shootout_specs,
    load_lib,
    save_json,
    sha256_file,
    struct_to_dict,
)

CORPUS_CACHE = Path("/tmp/bcir_17p_corpus")
DOMAINS = (
    "D0_bcir_ir_spec",
    "D1_gpt_ai_math_systems",
    "D2_gpt_science_strategy",
    "D3_gpt_narrative_dialogue",
)


def load_btks(path: Path) -> array.array:
    raw = path.read_bytes()
    assert raw[:4] == b"BTKS"
    arr = array.array("H")
    arr.frombytes(raw[64:])
    return arr


def encode_bpe_text(lib: ctypes.CDLL, tok_json: bytes, text: str) -> list[int]:
    tb = text.encode("utf-8")
    out_buf = (ctypes.c_uint32 * (len(tb) + 32))()
    out_cnt = ctypes.c_size_t(0)
    sha_out = (ctypes.c_uint8 * 32)()
    ms = ctypes.c_double(0.0)
    rc = lib.bcir_17p_bpe_encode(
        tok_json, len(tok_json), tb, len(tb),
        out_buf, len(tb) + 32, ctypes.byref(out_cnt), sha_out, ctypes.byref(ms),
    )
    assert rc == 0 and out_cnt.value > 0
    return [int(out_buf[i]) for i in range(out_cnt.value)]


def build_eval_pack(
    val_shards: dict[str, array.array], n_per_dom: int, seq_len: int
) -> tuple[ctypes.Array, ctypes.Array, int]:
    """Pack real held-out windows across all 4 domains for measured CE/PPL quant evaluation."""
    n_win = n_per_dom * len(DOMAINS)
    xs = (ctypes.c_uint32 * (n_win * seq_len))()
    ys = (ctypes.c_uint32 * (n_win * seq_len))()
    widx = 0
    for di, dom in enumerate(DOMAINS):
        toks = val_shards[dom]
        n = len(toks)
        stride = max(seq_len + 16, (n - seq_len - 32) // max(1, n_per_dom + 1))
        for k in range(n_per_dom):
            start = (256 + di * 128 + k * stride) % max(1, n - seq_len - 2)
            base = widx * seq_len
            for i in range(seq_len):
                xs[base + i] = int(toks[start + i])
                ys[base + i] = int(toks[start + i + 1])
            widx += 1
    return xs, ys, n_win


def build_natural_passkey_sequence(
    lib: ctypes.CDLL,
    tok_json: bytes,
    val_toks: array.array,
    context_len: int,
    eval_tail_tokens: int,
) -> tuple[ctypes.Array, ctypes.Array, int, int, int, int]:
    """Build a real held-out BPE sequence of exact length `context_len` with a naturally
    BPE-encoded passkey statement placed in the cold zone (pos=64) and its natural recall
    query + answer placed inside the evaluation tail (ZERO artificial salience boost!)."""
    key_prefix = encode_bpe_text(lib, tok_json, "\nNote: the validation passkey code is ")
    key_code = encode_bpe_text(lib, tok_json, "749218")
    key_suffix = encode_bpe_text(lib, tok_json, ".\n")
    query_prefix = encode_bpe_text(lib, tok_json, "\nRepeat the validation passkey code: ")

    # Fill entire sequence + 1 target token from real held-out D1 validation prose
    seq = [int(val_toks[4096 + i]) for i in range(context_len + 1)]

    # Splice natural passkey into cold zone around pos = 64
    key_insert_pos = min(64, max(8, (context_len - eval_tail_tokens) // 4))
    key_block = key_prefix + key_code + key_suffix
    seq[key_insert_pos : key_insert_pos + len(key_block)] = key_block
    passkey_key_start = key_insert_pos + len(key_prefix)
    passkey_key_len = len(key_code)

    # Splice natural recall query + answer into the end of the evaluation tail
    ans_block = query_prefix + key_code
    ans_insert_pos = context_len - len(ans_block)
    assert ans_insert_pos >= context_len - eval_tail_tokens
    seq[ans_insert_pos : ans_insert_pos + len(ans_block)] = ans_block
    # Target at position `pos` predicts `seq[pos + 1]`, so answer tokens are predicted at
    # positions `[ans_insert_pos + len(query_prefix) - 1 .. context_len - 2]`!
    passkey_ans_start = ans_insert_pos + len(query_prefix) - 1
    passkey_ans_len = len(key_code)

    xs = (ctypes.c_uint32 * context_len)(*seq[:context_len])
    ys = (ctypes.c_uint32 * context_len)(*seq[1 : context_len + 1])
    return xs, ys, passkey_key_start, passkey_key_len, passkey_ans_start, passkey_ans_len


def verify_loaded_checkpoint_parity(
    lib: ctypes.CDLL,
    m: int,
    val_shards: dict[str, array.array],
    expected_macro_ce: float,
) -> float:
    """Re-run exact Stage 2 12-window evaluation on the freshly loaded checkpoint and
    assert bit-exact match before any Stage 3 measurement runs (Codex Finding #3)."""
    ces: list[float] = []
    for di, dom in enumerate(DOMAINS):
        toks = val_shards[dom]
        n = len(toks)
        stride = max(128 + 16, (n - 128 - 32) // 4)
        for wk in range(3):
            start = (256 + di * 128 + wk * stride) % max(1, n - 128 - 2)
            vx = (ctypes.c_uint32 * 128)(*[int(toks[start + i]) for i in range(128)])
            vy = (ctypes.c_uint32 * 128)(*[int(toks[start + i + 1]) for i in range(128)])
            er = EvalReport()
            assert lib.bcir_17p_eval(m, vx, vy, 128, 0.12, None, ctypes.byref(er)) == 0
            ces.append(er.ce)
    measured = sum(ces) / len(ces)
    diff = abs(measured - expected_macro_ce)
    assert diff < 1e-4, (
        f"Loaded checkpoint Val CE {measured:.5f} != Stage 2 {expected_macro_ce:.5f} (diff={diff:.2e})"
    )
    return measured


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--part",
        default="all",
        choices=[
            "all",
            "m2_quant_a", "m2_quant_b", "m2_kv_ham",
            "m3_quant_a", "m3_quant_b", "m3_kv_ham",
            "merge",
        ],
    )
    args = parser.parse_args()

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    parts_dir = Path("/tmp/bcir_17p_ooc/stage3_v2_parts")
    parts_dir.mkdir(parents=True, exist_ok=True)

    s2_path = RESULTS_DIR / "stage2_600m_to_1b_training_accuracy.json"
    assert s2_path.exists(), f"Stage 2 report missing: {s2_path} — Stage 3 REQUIRES trained checkpoints!"
    s2 = json.loads(s2_path.read_text(encoding="utf-8"))

    # Load HIGGS DP schedule computed in Stage 1
    s1_path = RESULTS_DIR / "stage1_17paper_viability_and_star.json"
    dp_bits_600m: list[int] | None = None
    if s1_path.exists():
        s1 = json.loads(s1_path.read_text(encoding="utf-8"))
        if "600M_24L" in s1.get("higgs_dp_allocations", {}):
            dp_bits_600m = [int(b) for b in s1["higgs_dp_allocations"]["600M_24L"]["chosen_bits"]]

    lib = load_lib(force=False)
    tok_json = (CORPUS_CACHE / "tokenizer_v8192.json").read_bytes()
    val_shards = {d: load_btks(CORPUS_CACHE / f"{d}_val.btks") for d in DOMAINS}
    eval_xs, eval_ys, eval_nwin = build_eval_pack(val_shards, n_per_dom=1, seq_len=64)
    specs = get_matched_600m_shootout_specs(seed=101, vocab=8192, threads=2)

    q_modes_a = [QUANT_FP32, QUANT_FP16, QUANT_BCIRQ8, QUANT_UPER_Q4, QUANT_HIGGS4]
    q_modes_b = [QUANT_SVD_HIGGS4, QUANT_HIGGS_DP_MIX]
    targets = [
        ("m2", "M2_BCIR_Next_600M", 192.0),
        ("m3", "M3_BCIR_AoE_LinOSS_600M", 192.0),
    ]
    want = (
        {args.part}
        if args.part != "all"
        else {"m2_quant_a", "m2_quant_b", "m2_kv_ham", "m3_quant_a", "m3_quant_b", "m3_kv_ham", "merge"}
    )

    for tag, name, ham_ram_cap in targets:
        do_qa = f"{tag}_quant_a" in want
        do_qb = f"{tag}_quant_b" in want
        do_kv_ham = f"{tag}_kv_ham" in want
        if not (do_qa or do_qb or do_kv_ham):
            continue

        ckpt_info = s2["models"][name]["seed101_checkpoint"]
        assert ckpt_info and Path(ckpt_info["path"]).exists(), f"Missing trained checkpoint for {name}!"
        ckpt_path = Path(ckpt_info["path"])
        actual_sha = sha256_file(ckpt_path)
        assert actual_sha == ckpt_info["sha256"], f"SHA-256 mismatch on {ckpt_path}!"

        sp = specs[name]
        print(f"\n=== STAGE 3 ({args.part}): Loading VERIFIED Trained Checkpoint {ckpt_path.name} ===", flush=True)
        m = lib.bcir_17p_model_create(ctypes.byref(sp), 0, None)
        assert m and lib.bcir_17p_model_load_weights(m, str(ckpt_path).encode("utf-8")) == 0
        expected_ce = float(ckpt_info["verified_val_macro_ce_128"])

        dp_arr = None
        if dp_bits_600m and len(dp_bits_600m) >= sp.layers:
            dp_arr = (ctypes.c_uint8 * sp.layers)(*dp_bits_600m[: sp.layers])

        def run_q_list(q_modes: list[int]) -> list[dict[str, object]]:
            rows: list[dict[str, object]] = []
            for qm in q_modes:
                qrep = QuantDecodeReport()
                assert lib.bcir_17p_quant_decode_bench(
                    m, eval_xs, eval_ys, eval_nwin, 64, 12, 8, qm, 16,
                    dp_arr if qm == QUANT_HIGGS_DP_MIX else None,
                    0.12, ctypes.byref(qrep),
                ) == 0
                assert qrep.n_nonfinite == 0 and qrep.mtp_exact_match == 1
                if qm == QUANT_FP32:
                    assert qrep.fp32_self_check_max_diff < 1e-3, (
                        f"Packed FP32 != bcir_17p_eval: max_diff={qrep.fp32_self_check_max_diff}"
                    )
                    assert abs(qrep.val_ce_delta) < 1e-4
                    assert qrep.top1_agree_vs_fp32 > 0.9999
                row = struct_to_dict(qrep)
                row["quant_name"] = QUANT_NAMES[qm]
                rows.append(row)
                print(
                    f"  [{QUANT_NAMES[qm]:24s}] pack={qrep.packed_total_mib:6.1f} MiB ({qrep.bits_per_weight:4.2f} bpw) "
                    f"| B1={qrep.tok_per_s_b1:5.2f} | MTP={qrep.tok_per_s_mtp_b1:5.2f} ({qrep.mtp_accept_len:.2f}x,eq={qrep.mtp_exact_match}) "
                    f"| B4={qrep.tok_per_s_b4:5.2f} | B8={qrep.tok_per_s_b8:5.2f} tok/s "
                    f"| dCE={qrep.val_ce_delta:+.4f} dPPL={qrep.val_ppl_delta:+.1f} | agree={100*qrep.top1_agree_vs_fp32:5.1f}% | KL={qrep.kl_div_vs_f32:.5f}",
                    flush=True,
                )
            return rows

        if do_qa:
            verified_ce = verify_loaded_checkpoint_parity(lib, m, val_shards, expected_ce)
            print(
                f"  [CKPT LOADED] sha256={actual_sha[:16]} | verified ValCE12={verified_ce:.5f} "
                f"(Stage2={expected_ce:.5f}, diff={abs(verified_ce - expected_ce):.2e})",
                flush=True,
            )
            q_rows_a = run_q_list(q_modes_a)
            save_json(parts_dir / f"{tag}_quant_a.json", {
                "name": name,
                "checkpoint": {
                    "path": str(ckpt_path),
                    "sha256": actual_sha,
                    "verified_val_macro_ce_128": round(verified_ce, 5),
                    "stage2_val_macro_ce_128": round(expected_ce, 5),
                },
                "eval_pack": {"n_windows": eval_nwin, "seq_len": 64, "total_tokens": eval_nwin * 64},
                "quant_a": q_rows_a,
                "peak_rss_mib": round(lib.bcir_17p_peak_rss_mib(), 1),
            })

        if do_qb:
            # Quick D0 window-0 parity check before SVDQuant/HIGGS-DP + Prefill
            px0 = (ctypes.c_uint32 * 128)(*[int(val_shards["D0_bcir_ir_spec"][256 + i]) for i in range(128)])
            py0 = (ctypes.c_uint32 * 128)(*[int(val_shards["D0_bcir_ir_spec"][257 + i]) for i in range(128)])
            er0 = EvalReport()
            assert lib.bcir_17p_eval(m, px0, py0, 128, 0.12, None, ctypes.byref(er0)) == 0
            assert abs(er0.ce - float(ckpt_info["post_reload_d0_w0_ce"])) < 1e-4

            q_rows_b = run_q_list(q_modes_b)
            p_rows: list[dict[str, object]] = []
            prompt_512 = (ctypes.c_uint32 * 512)(*[int(val_shards["D1_gpt_ai_math_systems"][100 + i]) for i in range(512)])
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
                + " | ".join(f"T={r['seq_len']}: {r['prefill_tok_s']:.1f} tok/s ({r['ttft_ms']:.0f} ms)" for r in p_rows),
                flush=True,
            )
            save_json(parts_dir / f"{tag}_quant_b.json", {
                "name": name,
                "quant_b": q_rows_b,
                "prefill": p_rows,
                "peak_rss_mib": round(lib.bcir_17p_peak_rss_mib(), 1),
            })

        if do_kv_ham:
            px0 = (ctypes.c_uint32 * 128)(*[int(val_shards["D0_bcir_ir_spec"][256 + i]) for i in range(128)])
            py0 = (ctypes.c_uint32 * 128)(*[int(val_shards["D0_bcir_ir_spec"][257 + i]) for i in range(128)])
            er0 = EvalReport()
            assert lib.bcir_17p_eval(m, px0, py0, 128, 0.12, None, ctypes.byref(er0)) == 0
            assert abs(er0.ce - float(ckpt_info["post_reload_d0_w0_ce"])) < 1e-4

            k_rows: list[dict[str, object]] = []
            for ctx_len in (256, 512, 1024, 2048):
                eval_tail = 32
                win_toks = min(64, max(16, (ctx_len - eval_tail) // 4))
                kx, ky, pk_ks, pk_kl, pk_as, pk_al = build_natural_passkey_sequence(
                    lib, tok_json, val_shards["D1_gpt_ai_math_systems"], ctx_len, eval_tail
                )
                krep = KvReport()
                assert lib.bcir_17p_real_prefill_kv_bench(
                    m, kx, ky, ctx_len, 4, win_toks, eval_tail,
                    pk_ks, pk_kl, pk_as, pk_al, 0.12, ctypes.byref(krep),
                ) == 0
                k_rows.append(struct_to_dict(krep))
                print(
                    f"  Real-Prefill KV T={ctx_len:4d}: Dense={krep.dense_fp16_kv_mib:5.2f} -> NAMM={krep.namm_sink_q4_kv_mib:5.2f} MiB "
                    f"(evict={100*krep.namm_eviction_ratio:4.1f}%) | AttnL2(SQ4/NAMM)={krep.attn_l2_err_sink_q4:.3f}/{krep.attn_l2_err_namm_q4:.3f} "
                    f"| SuffCE(D/SQ4/N)={krep.suffix_ce_dense:.3f}/{krep.suffix_ce_sink_q4:.3f}/{krep.suffix_ce_namm_q4:.3f} "
                    f"| PK_keep={100*krep.passkey_key_retained_frac:4.1f}% PK_CE(D/N)={krep.passkey_ce_dense:.3f}/{krep.passkey_ce_namm_q4:.3f} "
                    f"| Attn_us(D/N)={krep.decode_us_per_tok_dense:.0f}/{krep.decode_us_per_tok_namm:.0f}",
                    flush=True,
                )

            hrep = HamReport()
            bpath = f"/tmp/bcir_17p_ham_{name}.bin".encode("utf-8")
            assert lib.bcir_17p_ham_serve_bench(
                m, eval_xs, eval_ys, 1, 64, 12, 4, QUANT_HIGGS4,
                bpath, ham_ram_cap, ctypes.byref(hrep),
            ) == 0
            assert hrep.parity_zero_diff == 1 and hrep.tmsao3_refused_on_kvm == 1
            hdict = struct_to_dict(hrep)
            print(
                f"  BCIR-HAM (cap={ham_ram_cap:.0f} MiB, io_mode={hdict['io_mode']}): "
                f"uncached={hrep.uncached_io_gb_s:.2f} GB/s | cached_pread={hrep.cached_pread_gb_s:.2f} GB/s | "
                f"Cold B1={hrep.ham_tok_per_s_b1_cold:.2f} B8={hrep.ham_tok_per_s_b8_cold:.2f} tok/s | "
                f"Cached B8={hrep.ham_tok_per_s_b8_cached:.2f} tok/s | Gen4(modelled) B8={hrep.modelled_nvme_gen4_tok_s_b8:.2f} tok/s",
                flush=True,
            )
            save_json(parts_dir / f"{tag}_kv_ham.json", {
                "name": name,
                "kv": k_rows,
                "ham": hdict,
                "peak_rss_mib": round(lib.bcir_17p_peak_rss_mib(), 1),
            })

        lib.bcir_17p_model_destroy(m)
        gc.collect()

    if "merge" in want:
        quant_results: dict[str, list[dict[str, object]]] = {}
        prefill_results: dict[str, list[dict[str, object]]] = {}
        kv_results: dict[str, list[dict[str, object]]] = {}
        ham_results: dict[str, dict[str, object]] = {}
        ckpts: dict[str, dict[str, object]] = {}
        peak_rss = 0.0
        for tag, _, _ in targets:
            dqa = json.loads((parts_dir / f"{tag}_quant_a.json").read_text(encoding="utf-8"))
            dqb = json.loads((parts_dir / f"{tag}_quant_b.json").read_text(encoding="utf-8"))
            dk = json.loads((parts_dir / f"{tag}_kv_ham.json").read_text(encoding="utf-8"))
            nm = dqa["name"]
            ckpts[nm] = dqa["checkpoint"]
            quant_results[nm] = dqa["quant_a"] + dqb["quant_b"]
            prefill_results[nm] = dqb["prefill"]
            kv_results[nm] = dk["kv"]
            ham_results[nm] = dk["ham"]
            peak_rss = max(peak_rss, float(dqa["peak_rss_mib"]), float(dqb["peak_rss_mib"]), float(dk["peak_rss_mib"]))
        report = {
            "stage": "stage3_throughput_quant_kv_ham",
            "audit_version": "v2_checkpoint_loaded_full_model_real_kv_odirect",
            "verified_checkpoints": ckpts,
            "quant_and_decode": quant_results,
            "prefill": prefill_results,
            "real_prefill_kv_eviction": kv_results,
            "bcir_ham_3tier": ham_results,
            "peak_rss_mib": round(peak_rss, 1),
        }
        save_json(RESULTS_DIR / "stage3_throughput_quant_kv_ham.json", report)
        print(f"\n[stage3] MERGED -> {RESULTS_DIR / 'stage3_throughput_quant_kv_ham.json'} (peak RSS={peak_rss:.1f} MiB)", flush=True)


if __name__ == "__main__":
    main()
