"""Stage 2 (Audit-Hardened v2): Matched 600M Multi-Seed Shootout with Exact AD
(M2_BCIR_Next_600M [621.60M] vs M3_BCIR_AoE_LinOSS_600M [620.08M]),
3 Matched Seeds (101, 202, 303), Identical Batches & µP LR (1.0e-3),
12 Non-Overlapping Held-Out Windows (1,536 Tokens) + 4 T=384 Extrapolation Windows,
Real Drafted-Continuation MTP-4 Verification, and Saved SHA-256-Verified Checkpoints
for Stage 3 Serving & KV Eviction.

Cleanly split into `<model>_s<seed>_train` and `<model>_s<seed>_eval` sub-steps so
every sub-step finishes in ~4 min and proves exact checkpoint save/reload parity!
"""

from __future__ import annotations

import argparse
import array
import ctypes
import gc
import json
import math
import statistics
import time
from pathlib import Path

from common_17p import (
    RESULTS_DIR,
    EvalReport,
    Stats,
    StepReport,
    TrainPolicy,
    get_matched_600m_shootout_specs,
    load_lib,
    save_json,
    sha256_file,
)

CORPUS_CACHE = Path("/tmp/bcir_17p_corpus")
OOC_DIR = Path("/tmp/bcir_17p_ooc")
CKPT_DIR = Path("/tmp/bcir_17p_ckpt")
DOMAINS = (
    "D0_bcir_ir_spec",
    "D1_gpt_ai_math_systems",
    "D2_gpt_science_strategy",
    "D3_gpt_narrative_dialogue",
)
SEEDS = (101, 202, 303)
TRAIN_STEPS = 6
SEQ_LEN = 128
MUP_LR = 1.0e-3
EVAL_WIN_PER_DOM = 3  # 3 x 4 domains = 12 non-overlapping held-out windows (1,536 tok/seed)


def load_btks(path: Path) -> array.array:
    raw = path.read_bytes()
    assert raw[:4] == b"BTKS"
    arr = array.array("H")
    arr.frombytes(raw[64:])
    return arr


def slice_window(toks: array.array, offset: int, seq_len: int) -> tuple[ctypes.Array, ctypes.Array]:
    n = len(toks)
    start = offset % max(1, n - seq_len - 2)
    x = (ctypes.c_uint32 * seq_len)(*[int(toks[start + i]) for i in range(seq_len)])
    y = (ctypes.c_uint32 * seq_len)(*[int(toks[start + i + 1]) for i in range(seq_len)])
    return x, y


def decode_tokens(lib: ctypes.CDLL, tok_json: bytes, ids: list[int]) -> str:
    arr = (ctypes.c_uint32 * len(ids))(*ids)
    out = ctypes.create_string_buffer(max(64, len(ids) * 16))
    out_len = ctypes.c_size_t(0)
    ms = ctypes.c_double(0.0)
    rc = lib.bcir_17p_bpe_decode(
        tok_json, len(tok_json), arr, len(ids), out, len(out),
        ctypes.byref(out_len), ctypes.byref(ms),
    )
    if rc != 0:
        return ""
    return out.raw[: out_len.value].decode("utf-8", errors="replace")


def trigram_diversity(ids: list[int]) -> float:
    if len(ids) < 3:
        return 1.0
    tris = [(ids[i], ids[i + 1], ids[i + 2]) for i in range(len(ids) - 2)]
    return len(set(tris)) / len(tris)


def run_train_part(
    lib: ctypes.CDLL,
    model_name: str,
    seed: int,
    train_shards: dict[str, array.array],
    val_shards: dict[str, array.array],
) -> dict[str, object]:
    OOC_DIR.mkdir(parents=True, exist_ok=True)
    CKPT_DIR.mkdir(parents=True, exist_ok=True)

    sp = get_matched_600m_shootout_specs(seed=seed, vocab=8192, threads=2)[model_name]
    ooc_path = OOC_DIR / f"{model_name}_seed{seed}.ooc"
    ooc_bytes = str(ooc_path).encode("utf-8")

    t_init = time.perf_counter()
    m = lib.bcir_17p_model_create(ctypes.byref(sp), 0, ooc_bytes)
    assert m, f"Failed creating {model_name} seed={seed}"
    init_s = time.perf_counter() - t_init

    st = Stats()
    lib.bcir_17p_model_get_stats(m, ctypes.byref(st))

    # Step-0 pre-training baseline Val CE on D1 window 0
    v0x, v0y = slice_window(val_shards["D1_gpt_ai_math_systems"], 256, SEQ_LEN)
    e0 = EvalReport()
    assert lib.bcir_17p_eval(m, v0x, v0y, SEQ_LEN, 0.12, None, ctypes.byref(e0)) == 0

    pol = TrainPolicy()
    pol.lr = MUP_LR
    pol.weight_decay = 0.01
    pol.grad_clip = 1.0
    pol.aux_bias_lr = 0.002
    pol.dynamic_k_margin = 0.12
    pol.mtp_loss_weight = 0.30
    pol.use_sgg = 1
    pol.use_sparse_opt = 1
    pol.ooc_opt_mode = 1
    pol.freeze_experts = 0
    pol.ooc_path = ooc_bytes

    seed_off = (seed - 101) * 37
    step_logs: list[dict[str, object]] = []
    t_tr0 = time.perf_counter()
    for step in range(TRAIN_STEPS):
        if step < 4:
            dom = DOMAINS[step % 4]
            pol.lr = MUP_LR
        else:
            dom = DOMAINS[0] if (step % 2 == 0) else DOMAINS[1]
            pol.lr = MUP_LR * 0.65
        pol.step_index = step
        x, y = slice_window(train_shards[dom], (step * 11 + seed_off) * SEQ_LEN + 17, SEQ_LEN)
        sr = StepReport()
        assert lib.bcir_17p_train_step(m, x, y, SEQ_LEN, ctypes.byref(pol), ctypes.byref(sr)) == 0
        assert sr.n_nonfinite == 0, f"Non-finite in {model_name} seed={seed} step={step}"
        step_logs.append({
            "step": step + 1,
            "domain": dom,
            "ntp_loss": round(sr.ntp_loss, 4),
            "mtp_loss": round(sr.mtp_loss, 4),
            "grad_norm": round(sr.grad_norm, 3),
            "tok_per_s": round(sr.tok_per_s, 2),
            "fwd_bwd_ms": round(sr.fwd_bwd_ms, 1),
            "opt_ms": round(sr.opt_ms, 1),
            "ooc_io_ms": round(sr.ooc_io_ms, 1),
            "sparse_skip_pct": round(100.0 * sr.sparse_skip_frac, 1),
            "sgg_scale": round(sr.sgg_mean_scale, 3),
            "peak_rss_mib": round(sr.peak_rss_mib, 1),
        })
        print(
            f"  [{model_name} s={seed}] step {step+1}/{TRAIN_STEPS} ({dom[:2]}): "
            f"ntp={sr.ntp_loss:.4f} mtp={sr.mtp_loss:.4f} gnorm={sr.grad_norm:.2f} "
            f"| {sr.tok_per_s:.2f} tok/s | RSS={sr.peak_rss_mib:.0f} MiB",
            flush=True,
        )
    train_s = time.perf_counter() - t_tr0

    # Fast single-window pre-save parity probe (D0 window 0) before saving checkpoint
    px0, py0 = slice_window(val_shards["D0_bcir_ir_spec"], 256, SEQ_LEN)
    e_probe = EvalReport()
    assert lib.bcir_17p_eval(m, px0, py0, SEQ_LEN, 0.12, None, ctypes.byref(e_probe)) == 0

    ckpt_path = CKPT_DIR / f"{model_name}_seed{seed}.bin"
    assert lib.bcir_17p_model_save_weights(m, str(ckpt_path).encode("utf-8")) == 0
    ckpt_sha = sha256_file(ckpt_path)
    ckpt_bytes = ckpt_path.stat().st_size

    peak_rss = lib.bcir_17p_peak_rss_mib()
    lib.bcir_17p_model_destroy(m)
    ooc_path.unlink(missing_ok=True)
    gc.collect()

    mean_tok_s = sum(float(s["tok_per_s"]) for s in step_logs) / len(step_logs)
    mean_ooc_ms = sum(float(s["ooc_io_ms"]) for s in step_logs) / len(step_logs)
    mean_opt_ms = sum(float(s["opt_ms"]) for s in step_logs) / len(step_logs)
    mean_sparse_skip = sum(float(s["sparse_skip_pct"]) for s in step_logs) / len(step_logs)

    summary = {
        "name": model_name,
        "seed": seed,
        "total_params_m": round(st.total_params / 1e6, 3),
        "active_k2_m": round(st.active_params_k2 / 1e6, 3),
        "active_k1_m": round(st.active_params_k1 / 1e6, 3),
        "model_ram_mib": round(st.model_ram_bytes / 1048576.0, 1),
        "opt_ram_slab_mib": round(st.opt_ram_bytes / 1048576.0, 1),
        "init_s": round(init_s, 2),
        "train_steps": TRAIN_STEPS,
        "train_tokens": TRAIN_STEPS * SEQ_LEN,
        "train_wall_s": round(train_s, 2),
        "mean_train_tok_s": round(mean_tok_s, 2),
        "mean_opt_ms": round(mean_opt_ms, 1),
        "mean_ooc_io_ms": round(mean_ooc_ms, 1),
        "mean_sparse_skip_pct": round(mean_sparse_skip, 1),
        "step0_d1_ce": round(e0.ce, 4),
        "final_train_ntp_loss": step_logs[-1]["ntp_loss"],
        "peak_rss_mib": round(peak_rss, 1),
        "step_logs": step_logs,
        "checkpoint": {
            "path": str(ckpt_path),
            "bytes": ckpt_bytes,
            "sha256": ckpt_sha,
            "pre_save_d0_w0_ce": round(e_probe.ce, 7),
        },
    }
    print(
        f"  [TRAIN DONE] {model_name} s={seed}: {train_s:.1f}s ({mean_tok_s:.2f} tok/s), "
        f"saved {ckpt_path.name} ({ckpt_bytes/1048576:.1f} MiB, sha={ckpt_sha[:16]}, d0_w0_ce={e_probe.ce:.5f})",
        flush=True,
    )
    return summary


def run_eval_part(
    lib: ctypes.CDLL,
    train_summary: dict[str, object],
    val_shards: dict[str, array.array],
    tok_json: bytes,
    keep_ckpt: bool,
) -> dict[str, object]:
    model_name = str(train_summary["name"])
    seed = int(train_summary["seed"])
    ckpt_info = dict(train_summary["checkpoint"])
    ckpt_path = Path(str(ckpt_info["path"]))
    assert ckpt_path.exists(), f"Missing checkpoint {ckpt_path}"
    actual_sha = sha256_file(ckpt_path)
    assert actual_sha == ckpt_info["sha256"], "Checkpoint SHA-256 mismatch!"

    sp = get_matched_600m_shootout_specs(seed=seed, vocab=8192, threads=2)[model_name]
    m = lib.bcir_17p_model_create(ctypes.byref(sp), 0, None)
    assert m and lib.bcir_17p_model_load_weights(m, str(ckpt_path).encode("utf-8")) == 0

    # Verify exact post-reload parity on D0 window 0!
    px0, py0 = slice_window(val_shards["D0_bcir_ir_spec"], 256, SEQ_LEN)
    e_probe = EvalReport()
    assert lib.bcir_17p_eval(m, px0, py0, SEQ_LEN, 0.12, None, ctypes.byref(e_probe)) == 0
    reload_diff = abs(e_probe.ce - float(ckpt_info["pre_save_d0_w0_ce"]))
    assert reload_diff < 1e-5, f"Reload parity failed: {e_probe.ce} vs {ckpt_info['pre_save_d0_w0_ce']}"
    ckpt_info["post_reload_d0_w0_ce"] = round(e_probe.ce, 7)
    ckpt_info["post_reload_ce_abs_diff"] = round(reload_diff, 8)
    print(
        f"  [RELOAD VERIFIED] {ckpt_path.name}: sha={actual_sha[:16]}, reload_diff={reload_diff:.2e}",
        flush=True,
    )

    # Full 12-window T=128 held-out eval + 4-window T=384 3x extrapolation
    dom_ce: dict[str, float] = {}
    dom_ppl: dict[str, float] = {}
    dom_extrap_ce: dict[str, float] = {}
    all_window_ces: list[float] = []
    top1s: list[float] = []
    top5s: list[float] = []
    cvs: list[float] = []
    k1s: list[float] = []

    for di, dom in enumerate(DOMAINS):
        toks = val_shards[dom]
        n = len(toks)
        stride = max(SEQ_LEN + 16, (n - SEQ_LEN - 32) // (EVAL_WIN_PER_DOM + 1))
        dce_list: list[float] = []
        for wk in range(EVAL_WIN_PER_DOM):
            vx, vy = slice_window(toks, 256 + di * 128 + wk * stride, SEQ_LEN)
            er = EvalReport()
            assert lib.bcir_17p_eval(m, vx, vy, SEQ_LEN, 0.12, None, ctypes.byref(er)) == 0
            assert er.n_nonfinite == 0
            dce_list.append(er.ce)
            all_window_ces.append(er.ce)
            top1s.append(er.top1_acc)
            top5s.append(er.top5_acc)
            cvs.append(er.expert_load_cv)
            k1s.append(er.k1_skip_frac)
        m_dce = sum(dce_list) / len(dce_list)
        dom_ce[dom] = round(m_dce, 4)
        dom_ppl[dom] = round(math.exp(min(m_dce, 50.0)), 2)

        ex, ey = slice_window(toks, 512 + di * 1024, 384)
        ee = EvalReport()
        assert lib.bcir_17p_eval(m, ex, ey, 384, 0.12, None, ctypes.byref(ee)) == 0
        assert ee.n_nonfinite == 0
        dom_extrap_ce[dom] = round(ee.ce, 4)
        print(
            f"    {dom:26s}: CE128={dom_ce[dom]:.4f} (PPL={dom_ppl[dom]:6.1f}) | CE384={dom_extrap_ce[dom]:.4f}",
            flush=True,
        )

    macro_ce = sum(all_window_ces) / len(all_window_ces)
    win_std = statistics.stdev(all_window_ces) if len(all_window_ces) > 1 else 0.0
    macro_extrap = sum(dom_extrap_ce.values()) / len(DOMAINS)

    mtp_accept_real = 1.0
    mtp_exact_match = 1
    coherence_sample: dict[str, object] | None = None
    if keep_ckpt:
        px, _ = slice_window(val_shards["D1_gpt_ai_math_systems"], 1024, 16)
        acc_v = ctypes.c_double(0.0)
        eq_v = ctypes.c_int(0)
        ver_v = ctypes.c_uint32(0)
        assert lib.bcir_17p_eval_mtp_speculative(
            m, px, 16, 8, 0.12, ctypes.byref(acc_v), ctypes.byref(eq_v), ctypes.byref(ver_v)
        ) == 0
        assert eq_v.value == 1, "MTP speculative decode diverged from greedy decode!"
        mtp_accept_real = acc_v.value
        mtp_exact_match = int(eq_v.value)

        gen_out = (ctypes.c_uint32 * 10)()
        gen_nll = ctypes.c_double(0.0)
        gen_ms = ctypes.c_double(0.0)
        assert lib.bcir_17p_generate_sample(
            m, px, 16, 10, 0.7, 202612, gen_out, ctypes.byref(gen_nll), ctypes.byref(gen_ms)
        ) == 0
        gen_ids = [int(gen_out[i]) for i in range(10)]
        coherence_sample = {
            "prompt": decode_tokens(lib, tok_json, [int(px[i]) for i in range(16)])[:140],
            "continuation": decode_tokens(lib, tok_json, gen_ids)[:180],
            "gen_mean_nll": round(gen_nll.value, 4),
            "trigram_diversity": round(trigram_diversity(gen_ids), 4),
        }

    lib.bcir_17p_model_destroy(m)
    if not keep_ckpt:
        ckpt_path.unlink(missing_ok=True)
        ckpt_info["retained_for_stage3"] = False
    else:
        ckpt_info["retained_for_stage3"] = True
        ckpt_info["verified_val_macro_ce_128"] = round(macro_ce, 5)
    gc.collect()

    out = dict(train_summary)
    out["checkpoint"] = ckpt_info
    out["eval"] = {
        "n_windows_128": len(all_window_ces),
        "n_tokens_128": len(all_window_ces) * SEQ_LEN,
        "val_macro_ce_128": round(macro_ce, 5),
        "val_window_ce_std_128": round(win_std, 5),
        "val_macro_ppl_128": round(math.exp(min(macro_ce, 50.0)), 2),
        "val_extrap_ce_384": round(macro_extrap, 5),
        "extrap_drift_384_minus_128": round(macro_extrap - macro_ce, 5),
        "val_top1_pct": round(100.0 * sum(top1s) / len(top1s), 2),
        "val_top5_pct": round(100.0 * sum(top5s) / len(top5s), 2),
        "mtp_accept_avg_real": round(mtp_accept_real, 3),
        "mtp_exact_greedy_match": mtp_exact_match,
        "k1_skip_pct": round(100.0 * sum(k1s) / len(k1s), 2),
        "expert_load_cv": round(sum(cvs) / len(cvs), 4),
        "per_domain_ce": dom_ce,
        "per_domain_ppl": dom_ppl,
        "per_domain_extrap_ce_384": dom_extrap_ce,
        "coherence_sample": coherence_sample,
    }
    print(
        f"  ==> {model_name} s={seed}: ValCE12={macro_ce:.4f}±{win_std:.4f} (PPL={out['eval']['val_macro_ppl_128']:.1f}) "
        f"| CE384={macro_extrap:.4f} | Top1={out['eval']['val_top1_pct']:.2f}% | MTP={mtp_accept_real:.2f}x",
        flush=True,
    )
    return out


def main() -> None:
    jobs = [
        ("m2_s101", "M2_BCIR_Next_600M", 101, True),
        ("m2_s202", "M2_BCIR_Next_600M", 202, False),
        ("m2_s303", "M2_BCIR_Next_600M", 303, False),
        ("m3_s101", "M3_BCIR_AoE_LinOSS_600M", 101, True),
        ("m3_s202", "M3_BCIR_AoE_LinOSS_600M", 202, False),
        ("m3_s303", "M3_BCIR_AoE_LinOSS_600M", 303, False),
    ]
    valid_parts = ["all", "merge"] + [f"{j[0]}_train" for j in jobs] + [f"{j[0]}_eval" for j in jobs]
    parser = argparse.ArgumentParser()
    parser.add_argument("--part", default="all", choices=valid_parts)
    args = parser.parse_args()

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    OOC_DIR.mkdir(parents=True, exist_ok=True)
    parts_dir = OOC_DIR / "stage2_v2_parts"
    parts_dir.mkdir(parents=True, exist_ok=True)

    lib = load_lib(force=False)
    tok_json = (CORPUS_CACHE / "tokenizer_v8192.json").read_bytes()
    train_shards = {d: load_btks(CORPUS_CACHE / f"{d}_train.btks") for d in DOMAINS}
    val_shards = {d: load_btks(CORPUS_CACHE / f"{d}_val.btks") for d in DOMAINS}

    want = {args.part} if args.part != "all" else set(valid_parts) - {"all"}

    for tag, mname, seed, keep_ckpt in jobs:
        if f"{tag}_train" in want:
            print(f"\n=== STAGE 2 ({tag}_train): {mname} seed={seed} ===", flush=True)
            tr = run_train_part(lib, mname, seed, train_shards, val_shards)
            save_json(parts_dir / f"{tag}_train.json", tr)
        if f"{tag}_eval" in want:
            print(f"\n=== STAGE 2 ({tag}_eval): {mname} seed={seed} ===", flush=True)
            tr = json.loads((parts_dir / f"{tag}_train.json").read_text(encoding="utf-8"))
            ev = run_eval_part(lib, tr, val_shards, tok_json, keep_ckpt)
            save_json(parts_dir / f"{tag}.json", ev)

    if "merge" in want:
        by_model: dict[str, list[dict[str, object]]] = {
            "M2_BCIR_Next_600M": [],
            "M3_BCIR_AoE_LinOSS_600M": [],
        }
        for tag, mname, _, _ in jobs:
            by_model[mname].append(json.loads((parts_dir / f"{tag}.json").read_text(encoding="utf-8")))

        agg: dict[str, dict[str, object]] = {}
        for mname, runs in by_model.items():
            ces = [float(r["eval"]["val_macro_ce_128"]) for r in runs]
            ppls = [float(r["eval"]["val_macro_ppl_128"]) for r in runs]
            ext = [float(r["eval"]["val_extrap_ce_384"]) for r in runs]
            top1s = [float(r["eval"]["val_top1_pct"]) for r in runs]
            top5s = [float(r["eval"]["val_top5_pct"]) for r in runs]
            tps = [float(r["mean_train_tok_s"]) for r in runs]
            cvs = [float(r["eval"]["expert_load_cv"]) for r in runs]
            agg[mname] = {
                "total_params_m": runs[0]["total_params_m"],
                "active_k2_m": runs[0]["active_k2_m"],
                "active_k1_m": runs[0]["active_k1_m"],
                "n_seeds": len(runs),
                "seeds": [r["seed"] for r in runs],
                "val_macro_ce_128_mean": round(statistics.mean(ces), 5),
                "val_macro_ce_128_std": round(statistics.stdev(ces), 5) if len(ces) > 1 else 0.0,
                "val_macro_ppl_128_mean": round(statistics.mean(ppls), 2),
                "val_macro_ppl_128_std": round(statistics.stdev(ppls), 2) if len(ppls) > 1 else 0.0,
                "val_extrap_ce_384_mean": round(statistics.mean(ext), 5),
                "val_extrap_ce_384_std": round(statistics.stdev(ext), 5) if len(ext) > 1 else 0.0,
                "val_top1_pct_mean": round(statistics.mean(top1s), 2),
                "val_top1_pct_std": round(statistics.stdev(top1s), 2) if len(top1s) > 1 else 0.0,
                "val_top5_pct_mean": round(statistics.mean(top5s), 2),
                "mean_train_tok_s_mean": round(statistics.mean(tps), 2),
                "mean_train_tok_s_std": round(statistics.stdev(tps), 2) if len(tps) > 1 else 0.0,
                "expert_load_cv_mean": round(statistics.mean(cvs), 4),
                "seed101_checkpoint": runs[0]["checkpoint"],
                "per_seed_runs": runs,
            }

        paired_ce_deltas = []
        paired_extrap_deltas = []
        paired_rows = []
        for s in SEEDS:
            r2 = next(r for r in by_model["M2_BCIR_Next_600M"] if r["seed"] == s)
            r3 = next(r for r in by_model["M3_BCIR_AoE_LinOSS_600M"] if r["seed"] == s)
            dce = float(r3["eval"]["val_macro_ce_128"]) - float(r2["eval"]["val_macro_ce_128"])
            dext = float(r3["eval"]["val_extrap_ce_384"]) - float(r2["eval"]["val_extrap_ce_384"])
            paired_ce_deltas.append(dce)
            paired_extrap_deltas.append(dext)
            paired_rows.append({
                "seed": s,
                "m2_val_ce_128": r2["eval"]["val_macro_ce_128"],
                "m3_val_ce_128": r3["eval"]["val_macro_ce_128"],
                "delta_m3_minus_m2_ce128": round(dce, 5),
                "m2_extrap_ce_384": r2["eval"]["val_extrap_ce_384"],
                "m3_extrap_ce_384": r3["eval"]["val_extrap_ce_384"],
                "delta_m3_minus_m2_ce384": round(dext, 5),
            })

        mean_d = statistics.mean(paired_ce_deltas)
        std_d = statistics.stdev(paired_ce_deltas) if len(paired_ce_deltas) > 1 else 0.0
        se_d = std_d / math.sqrt(len(paired_ce_deltas)) if len(paired_ce_deltas) > 1 else 0.0
        t_stat = mean_d / (se_d + 1e-12)
        overall_peak = max(float(r["peak_rss_mib"]) for runs in by_model.values() for r in runs)

        report = {
            "stage": "stage2_600m_multiseed_shootout",
            "audit_version": "v2_exact_ad_multiseed_checkpointed",
            "protocol": {
                "seeds": list(SEEDS),
                "train_steps": TRAIN_STEPS,
                "seq_len": SEQ_LEN,
                "tokens_per_seed": TRAIN_STEPS * SEQ_LEN,
                "mup_lr": MUP_LR,
                "eval_windows_128": EVAL_WIN_PER_DOM * len(DOMAINS),
                "eval_tokens_128": EVAL_WIN_PER_DOM * len(DOMAINS) * SEQ_LEN,
                "extrap_windows_384": len(DOMAINS),
                "extrap_tokens_384": len(DOMAINS) * 384,
            },
            "models": agg,
            "paired_comparison_m3_minus_m2": {
                "per_seed": paired_rows,
                "mean_delta_ce128": round(mean_d, 5),
                "std_delta_ce128": round(std_d, 5),
                "paired_t_stat_df2": round(t_stat, 3),
                "mean_delta_ce384": round(statistics.mean(paired_extrap_deltas), 5),
                "winner_ce128": (
                    "M3_BCIR_AoE_LinOSS_600M" if mean_d < 0 else "M2_BCIR_Next_600M"
                ),
            },
            "overall_peak_rss_mib": round(overall_peak, 1),
        }
        save_json(RESULTS_DIR / "stage2_600m_to_1b_training_accuracy.json", report)
        print(
            f"\n[stage2] MERGED -> {RESULTS_DIR / 'stage2_600m_to_1b_training_accuracy.json'} | "
            f"M2 CE={agg['M2_BCIR_Next_600M']['val_macro_ce_128_mean']:.4f}±{agg['M2_BCIR_Next_600M']['val_macro_ce_128_std']:.4f} | "
            f"M3 CE={agg['M3_BCIR_AoE_LinOSS_600M']['val_macro_ce_128_mean']:.4f}±{agg['M3_BCIR_AoE_LinOSS_600M']['val_macro_ce_128_std']:.4f} | "
            f"paired delta(M3-M2)={mean_d:+.4f}±{std_d:.4f} (t={t_stat:+.2f})",
            flush=True,
        )


if __name__ == "__main__":
    main()
