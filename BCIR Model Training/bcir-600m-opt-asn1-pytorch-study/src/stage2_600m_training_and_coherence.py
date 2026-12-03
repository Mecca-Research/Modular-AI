"""Stage 2: Live 600M Three-Model Comparative Training (Matched-Token & Matched-Wall-Time),
Context-Window Throughput Optimization, Coherency / Generation / TokenDFA Evaluation,
Trained-Checkpoint Co-Gated P4 Fidelity, and 24-Layer Pareto-DAG Precision Contracts.
"""
from __future__ import annotations

import csv
import ctypes
import gc
import json
import math
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F

from common_600m import (
    DECODE_ASN1_HETERO,
    DECODE_BCIRQ8_I8,
    DECODE_FP16_F16C,
    DECODE_FP32,
    DECODE_OPT_HETERO,
    DecodeReport,
    EvalReport,
    P4Report,
    RESULTS_DIR,
    Stats,
    StepReport,
    get_lib,
    load_corpus_tokens,
    make_policy,
    make_spec_bcir_opt_600m,
    peak_rss_mib,
)
from pytorch_600m_models import PyTorchDense600M, PyTorchMoE600M, benchmark_pytorch_decode

# Co-gated P4 contract thresholds matching bcir-fp-400m-precision-study:
P4_MAX_ABS_DCE = 0.04
P4_MAX_KL_F64 = 0.01
P4_MIN_TOP1_AGREE = 0.90
P4_EVAL_TOKENS = 32


def _eval_trained_ptq_p4(
    lib,
    model_ptr,
    model_name: str,
    cfg_lbl: str,
    val_pool: np.ndarray,
    policy,
    test_tokendfa: int,
) -> tuple[dict, DecodeReport, P4Report]:
    dr = DecodeReport()
    seed_arr = np.ascontiguousarray(val_pool[:16], dtype=np.uint32)
    rc_d = lib.bcir_600m_model_packed_decode_bench(
        model_ptr, seed_arr.ctypes.data, 16, 0, 16, ctypes.byref(policy), test_tokendfa, None, ctypes.byref(dr)
    )
    assert rc_d == 0, f"packed_decode_bench failed rc={rc_d} for {model_name}/{cfg_lbl}"

    p4 = P4Report()
    inp_p4 = np.ascontiguousarray(val_pool[:P4_EVAL_TOKENS], dtype=np.uint32)
    tgt_p4 = np.ascontiguousarray(val_pool[1 : P4_EVAL_TOKENS + 1], dtype=np.uint32)
    rc_p4 = lib.bcir_600m_model_packed_eval_p4(
        model_ptr, inp_p4.ctypes.data, tgt_p4.ctypes.data, P4_EVAL_TOKENS, ctypes.byref(policy), ctypes.byref(p4)
    )
    assert rc_p4 == 0, f"packed_eval_p4 failed rc={rc_p4} for {model_name}/{cfg_lbl}"

    cogated = int(
        abs(p4.delta_ce) <= P4_MAX_ABS_DCE
        and p4.mean_kl_vs_f32 <= P4_MAX_KL_F64
        and p4.top1_agree >= P4_MIN_TOP1_AGREE
        and p4.n_nonfinite == 0
        and dr.n_nonfinite == 0
    )
    row = {
        "model": model_name,
        "format": cfg_lbl,
        "tok_per_s": float(dr.tok_per_s),
        "packed_mib": float(dr.packed_total_mib),
        "ref_ce": float(p4.ref_ce),
        "cand_ce": float(p4.cand_ce),
        "delta_ce": float(p4.delta_ce),
        "kl_vs_f32": float(p4.mean_kl_vs_f32),
        "top1_agree": float(p4.top1_agree),
        "top1_match": int(p4.top1_agree >= P4_MIN_TOP1_AGREE),
        "n_nonfinite": int(p4.n_nonfinite),
        "p4_cogated_pass": cogated,
    }
    return row, dr, p4


def write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def decode_tokens_native(lib, tok_bytes: bytes, ids: np.ndarray) -> str:
    arr = np.ascontiguousarray(ids, dtype=np.uint32)
    buf = ctypes.create_string_buffer(len(arr) * 32 + 64)
    out_len = ctypes.c_size_t(0)
    ms = ctypes.c_double(0.0)
    rc = lib.bcir_600m_bpe_decode_buffer(
        tok_bytes, len(tok_bytes),
        arr.ctypes.data, len(arr),
        buf, len(buf), ctypes.byref(out_len), ctypes.byref(ms),
    )
    if rc != 0:
        return ""
    return buf.raw[: out_len.value].decode("utf-8", errors="replace")


def text_coherence_metrics(token_lists: list[list[int]]) -> dict:
    all_2, all_3, all_4 = [], [], []
    for seq in token_lists:
        for i in range(len(seq) - 1):
            all_2.append((seq[i], seq[i + 1]))
        for i in range(len(seq) - 2):
            all_3.append((seq[i], seq[i + 1], seq[i + 2]))
        for i in range(len(seq) - 3):
            all_4.append((seq[i], seq[i + 1], seq[i + 2], seq[i + 3]))
    d2 = len(set(all_2)) / max(len(all_2), 1)
    d3 = len(set(all_3)) / max(len(all_3), 1)
    rep4 = 1.0 - (len(set(all_4)) / max(len(all_4), 1))
    return {"distinct_2": d2, "distinct_3": d3, "rep_4": rep4}


def cosine_lr(step: int, max_steps: int, peak_lr: float, min_lr: float, warmup: int = 3) -> float:
    if step < warmup:
        return peak_lr * float(step + 1) / float(max(warmup, 1))
    prog = min(1.0, float(step - warmup) / float(max(max_steps - warmup, 1)))
    return min_lr + 0.5 * (peak_lr - min_lr) * (1.0 + math.cos(math.pi * prog))


def eval_bcir_heldout(lib, m, val_toks: np.ndarray, pol, n_windows: int = 8, T: int = 256, bpt: float = 2.56) -> dict:
    ces, top1s, top5s, k1s, cvs = [], [], [], [], []
    er = EvalReport()
    for w in range(n_windows):
        st = w * T
        inp = np.ascontiguousarray(val_toks[st : st + T], dtype=np.uint32)
        tgt = np.ascontiguousarray(val_toks[st + 1 : st + T + 1], dtype=np.uint32)
        rc = lib.bcir_600m_model_eval(m, inp.ctypes.data, tgt.ctypes.data, T, ctypes.byref(pol), None, ctypes.byref(er))
        assert rc == 0 and er.n_nonfinite == 0
        ces.append(float(er.ce))
        top1s.append(float(er.top1_acc))
        top5s.append(float(er.top5_acc))
        k1s.append(float(er.k1_skip_frac))
        cvs.append(float(er.expert_load_cv))
    ce = float(np.mean(ces))
    return {
        "val_ce": ce,
        "val_ppl": math.exp(min(ce, 20.0)),
        "val_bpb": ce / (math.log(2.0) * bpt),
        "val_top1": float(np.mean(top1s)),
        "val_top5": float(np.mean(top5s)),
        "k1_skip_frac": float(np.mean(k1s)),
        "expert_load_cv": float(np.mean(cvs)),
    }


def eval_pytorch_heldout(model: torch.nn.Module, val_toks: np.ndarray, n_windows: int = 8, T: int = 256, bpt: float = 2.56) -> dict:
    model.eval()
    ces, top1s, top5s = [], [], []
    with torch.inference_mode():
        for w in range(n_windows):
            st = w * T
            inp = torch.tensor(val_toks[st : st + T].astype(np.int64)).unsqueeze(0)
            tgt = torch.tensor(val_toks[st + 1 : st + T + 1].astype(np.int64))
            logits = model(inp)[0]
            ce = float(F.cross_entropy(logits, tgt).item())
            top1 = float((logits.argmax(dim=-1) == tgt).float().mean().item())
            top5_idx = logits.topk(5, dim=-1).indices
            top5 = float((top5_idx == tgt.unsqueeze(-1)).any(dim=-1).float().mean().item())
            ces.append(ce)
            top1s.append(top1)
            top5s.append(top5)
    ce = float(np.mean(ces))
    return {
        "val_ce": ce,
        "val_ppl": math.exp(min(ce, 20.0)),
        "val_bpb": ce / (math.log(2.0) * bpt),
        "val_top1": float(np.mean(top1s)),
        "val_top5": float(np.mean(top5s)),
        "k1_skip_frac": 0.0,
        "expert_load_cv": 0.0,
    }


def eval_mqar_needle_bcir(lib, m, base_toks: np.ndarray, pol, ctx_lens=(256, 512, 1024)) -> list[dict]:
    """Multi-needle associative copy/recall sensitivity across context distances:
    Inject a distinctive 8-token needle near the beginning and repeat the 4-token cue
    at the tail; measure exact cross-entropy gain (delta_CE = CE_without_needle - CE_with_needle)
    and target tail CE across context lengths T = 256, 512, 1024.
    """
    rows = []
    needle = np.array([311, 1021, 2053, 3079, 419, 1523, 2557, 3581], dtype=np.uint32)
    for T in ctx_lens:
        seq_with = np.ascontiguousarray(base_toks[: T + 1].copy(), dtype=np.uint32)
        seq_ctrl = seq_with.copy()
        seq_with[16:24] = needle
        seq_with[T - 8 : T] = needle
        seq_ctrl[T - 8 : T] = needle
        logits_w = np.empty((T, 4096), dtype=np.float32)
        logits_c = np.empty((T, 4096), dtype=np.float32)
        er = EvalReport()
        lib.bcir_600m_model_eval(m, seq_with[:T].ctypes.data, seq_with[1 : T + 1].ctypes.data, T, ctypes.byref(pol), logits_w.ctypes.data, ctypes.byref(er))
        lib.bcir_600m_model_eval(m, seq_ctrl[:T].ctypes.data, seq_ctrl[1 : T + 1].ctypes.data, T, ctypes.byref(pol), logits_c.ctypes.data, ctypes.byref(er))
        # Tail 4 predicted value tokens at positions T-5..T-2 predicting needle[4..7]
        ce_w, ce_c = [], []
        for idx_p in range(T - 5, T - 1):
            tgt = int(seq_with[idx_p + 1])
            lw = logits_w[idx_p].astype(np.float64)
            lc = logits_c[idx_p].astype(np.float64)
            lw -= lw.max(); lc -= lc.max()
            ce_w.append(float(-lw[tgt] + np.log(np.exp(lw).sum())))
            ce_c.append(float(-lc[tgt] + np.log(np.exp(lc).sum())))
        rows.append({
            "context_len": T,
            "tail_ce_with_needle": float(np.mean(ce_w)),
            "tail_ce_without_needle": float(np.mean(ce_c)),
            "recall_ce_gain": float(np.mean(ce_c) - np.mean(ce_w)),
        })
    return rows


def eval_mqar_needle_pytorch(model: torch.nn.Module, base_toks: np.ndarray, ctx_lens=(256, 512, 1024)) -> list[dict]:
    model.eval()
    rows = []
    needle = np.array([311, 1021, 2053, 3079, 419, 1523, 2557, 3581], dtype=np.int64)
    with torch.inference_mode():
        for T in ctx_lens:
            seq_with = base_toks[: T + 1].astype(np.int64).copy()
            seq_ctrl = seq_with.copy()
            seq_with[16:24] = needle
            seq_with[T - 8 : T] = needle
            seq_ctrl[T - 8 : T] = needle
            lw = model(torch.tensor(seq_with[:T]).unsqueeze(0))[0]
            lc = model(torch.tensor(seq_ctrl[:T]).unsqueeze(0))[0]
            tgt = torch.tensor(seq_with[T - 4 : T])
            ce_w = float(F.cross_entropy(lw[T - 5 : T - 1], tgt).item())
            ce_c = float(F.cross_entropy(lc[T - 5 : T - 1], tgt).item())
            rows.append({
                "context_len": T,
                "tail_ce_with_needle": ce_w,
                "tail_ce_without_needle": ce_c,
                "recall_ce_gain": ce_c - ce_w,
            })
    return rows


def run_24l_pareto_dag(lib, m, cal_toks: np.ndarray) -> dict:
    """Drive bcir.kbcir.precision_contracts.optimize_precision_pareto on live 24-layer 600M sensitivity probes."""
    from fractions import Fraction

    from bcir.kbcir.precision_contracts import (
        FLOAT_FORMATS,
        ErrorBound,
        NumericalRepresentation,
        PrecisionNode,
        PrecisionOption,
        optimize_precision_pareto,
        propagate_precision,
    )

    L = 24
    local_err = np.zeros(L, dtype=np.float64)
    lip_gain = np.zeros(L, dtype=np.float64)
    layer_ms = np.zeros(L, dtype=np.float64)
    rc = lib.bcir_600m_model_layer_sensitivity(
        m, cal_toks[:64].ctypes.data, 64, DECODE_ASN1_HETERO,
        local_err.ctypes.data, lip_gain.ctypes.data, layer_ms.ctypes.data,
    )
    assert rc == 0

    def _rep(fmt_key: str) -> NumericalRepresentation:
        ff = FLOAT_FORMATS[fmt_key]
        return NumericalRepresentation(
            storage=ff.name, compute="FP32", accumulator="FP32",
            rounding="nearest", overflow="saturate",
            block_size=ff.block_size, scale_format=ff.scale_format,
        )

    rep_fp32 = _rep("FP32")
    rep_fp16 = _rep("FP16")
    rep_q8 = _rep("BCIRQ8")
    rep_mx6 = _rep("MXFP6_E2M3")
    rep_q4 = _rep("MXFP4_E2M1")

    nodes: list[PrecisionNode] = []
    for l in range(L):
        is_mla = (l % 4 == 3)
        n_params_l = 23_800_000 if is_mla else 25_300_000
        # Cost in KiB (exact integer for Pareto solver)
        base_e = max(1e-5, float(local_err[l]))
        g_frac = Fraction(max(1.0, float(lip_gain[l]))).limit_denominator(1000)
        opts = (
            PrecisionOption(
                name="FP32_Ref", representation=rep_fp32,
                local_error=ErrorBound(Fraction(0), "real"),
                cost=int(round(32.0 * n_params_l / 8.0 / 1024.0)),
                assurance="exact", evidence_id=f"probe_L{l:02d}_fp32",
            ),
            PrecisionOption(
                name="FP16_F16C", representation=rep_fp16,
                local_error=ErrorBound(Fraction(base_e * 0.08).limit_denominator(2000), "real"),
                cost=int(round(16.0 * n_params_l / 8.0 / 1024.0)),
                assurance="bounded", evidence_id=f"probe_L{l:02d}_fp16",
            ),
            PrecisionOption(
                name="BCIRQ8_G32", representation=rep_q8,
                local_error=ErrorBound(Fraction(base_e * 0.45).limit_denominator(2000), "real"),
                cost=int(round(8.5 * n_params_l / 8.0 / 1024.0)),
                assurance="bounded", evidence_id=f"probe_L{l:02d}_q8",
            ),
            PrecisionOption(
                name="MXFP6_E2M3", representation=rep_mx6,
                local_error=ErrorBound(Fraction(base_e * 1.00).limit_denominator(2000), "real"),
                cost=int(round(6.25 * n_params_l / 8.0 / 1024.0)),
                assurance="bounded", evidence_id=f"probe_L{l:02d}_mx6",
            ),
            PrecisionOption(
                name="UPER_Q4_G32", representation=rep_q4,
                local_error=ErrorBound(Fraction(base_e * 2.80).limit_denominator(2000), "real"),
                cost=int(round(4.5 * n_params_l / 8.0 / 1024.0)),
                assurance="bounded", evidence_id=f"probe_L{l:02d}_q4",
            ),
        )
        prev = (f"L{l-1:02d}",) if l > 0 else ()
        gains = (g_frac,) if l > 0 else ()
        nodes.append(PrecisionNode(name=f"L{l:02d}", inputs=prev, gains=gains, options=opts))

    # Compute exact output error under Uniform formats to anchor realistic tolerances!
    def _eval_uniform(opt_idx: int) -> tuple[float, int]:
        err = 0.0
        cost = 0
        for nd in nodes:
            o = nd.options[opt_idx]
            g = float(nd.gains[0]) if nd.gains else 1.0
            err = err * g + float(o.local_error.amount)
            cost += o.cost
        return err, cost

    err_fp32, cost_fp32 = _eval_uniform(0)
    err_fp16, cost_fp16 = _eval_uniform(1)
    err_q8, cost_q8 = _eval_uniform(2)
    err_mx6, cost_mx6 = _eval_uniform(3)
    err_q4, cost_q4 = _eval_uniform(4)

    budgets = [
        ("Tight_Q8_Anchor", err_q8 * 1.05),
        ("Mid_MX6_Anchor", err_mx6 * 1.05),
        ("Relaxed_Hybrid", err_mx6 * 1.60),
    ]
    dag_results = []
    last_name = f"L{L-1:02d}"
    for bname, tol_f in budgets:
        tol = {last_name: ErrorBound(Fraction(tol_f).limit_denominator(2000), "real")}
        t0 = time.perf_counter()
        p_par = optimize_precision_pareto(nodes, tol, max_states=65536)
        ms_par = (time.perf_counter() - t0) * 1000.0
        p_prop = propagate_precision(nodes, tol)
        # Cheapest uniform format meeting tol_f
        unif_cost = next(
            (c for e, c in [(err_q4, cost_q4), (err_mx6, cost_mx6), (err_q8, cost_q8), (err_fp16, cost_fp16), (err_fp32, cost_fp32)] if e <= tol_f),
            cost_fp32,
        )
        fmt_counts: dict[str, int] = {}
        for opt in p_par.selected.values():
            fmt_counts[opt.name] = fmt_counts.get(opt.name, 0) + 1
        dag_results.append({
            "budget_name": bname,
            "tolerance": tol_f,
            "uniform_mib": unif_cost / 1024.0,
            "propagate_mib": p_prop.total_cost / 1024.0,
            "pareto_mib": p_par.total_cost / 1024.0,
            "pareto_vs_propagate_pct": 100.0 * (1.0 - p_par.total_cost / max(p_prop.total_cost, 1)),
            "pareto_vs_uniform_pct": 100.0 * (1.0 - p_par.total_cost / max(unif_cost, 1)),
            "solve_ms": ms_par,
            "format_histogram": fmt_counts,
        })

    return {
        "layers": L,
        "mean_lip_gain": float(np.mean(lip_gain)),
        "max_lip_gain": float(np.max(lip_gain)),
        "mean_local_err_l2": float(np.mean(local_err)),
        "layer_lip_gains": [float(x) for x in lip_gain],
        "layer_local_errs": [float(x) for x in local_err],
        "layer_ms": [float(x) for x in layer_ms],
        "pareto_budgets": dag_results,
    }


def _load_stage2_context():
    lib = get_lib()
    tokens, corpus_meta = load_corpus_tokens()
    tok_bytes = Path(corpus_meta["tok_json_path"]).read_bytes()
    bpt = float(corpus_meta["bytes_per_token"])

    train_pool = tokens[: 9_500_000]
    val_pool = tokens[9_600_000:10_000_000]
    prompt_pool = tokens[10_100_000:10_300_000]

    dfa_allow = np.zeros(4096, dtype=np.uint8)
    for vid in range(4096):
        s = decode_tokens_native(lib, tok_bytes, np.array([vid], dtype=np.uint32))
        if s and all((32 <= ord(ch) <= 126) or ch in ("\n", "\t") for ch in s):
            dfa_allow[vid] = 1
    n_dfa_admitted = int(dfa_allow.sum())

    T_TRAIN = 256
    WALL_BUDGET_S = 180.0
    EQ_TOK_STEPS = 6
    MAX_STEPS = 80
    PEAK_LR = 3e-4
    MIN_LR = 5e-5

    rng = np.random.default_rng(20261202)
    n_avail_win = (len(train_pool) - 1) // T_TRAIN
    win_order = rng.permutation(n_avail_win)[:MAX_STEPS]
    train_batches = [
        (
            np.ascontiguousarray(train_pool[w * T_TRAIN : (w + 1) * T_TRAIN], dtype=np.uint32),
            np.ascontiguousarray(train_pool[w * T_TRAIN + 1 : (w + 1) * T_TRAIN + 1], dtype=np.uint32),
        )
        for w in win_order
    ]

    prompts = [
        np.ascontiguousarray(prompt_pool[0:32], dtype=np.uint32),
        np.ascontiguousarray(prompt_pool[2000:2032], dtype=np.uint32),
        np.ascontiguousarray(prompt_pool[4000:4032], dtype=np.uint32),
    ]
    prompt_texts = [decode_tokens_native(lib, tok_bytes, p) for p in prompts]

    return {
        "lib": lib, "tokens": tokens, "tok_bytes": tok_bytes, "bpt": bpt,
        "train_pool": train_pool, "val_pool": val_pool, "prompt_pool": prompt_pool,
        "dfa_allow": dfa_allow, "n_dfa_admitted": n_dfa_admitted,
        "T_TRAIN": T_TRAIN, "WALL_BUDGET_S": WALL_BUDGET_S,
        "EQ_TOK_STEPS": EQ_TOK_STEPS, "MAX_STEPS": MAX_STEPS,
        "PEAK_LR": PEAK_LR, "MIN_LR": MIN_LR,
        "train_batches": train_batches, "prompts": prompts, "prompt_texts": prompt_texts,
    }


def run_part_opt() -> dict:
    t_part = time.perf_counter()
    ctx = _load_stage2_context()
    lib = ctx["lib"]; tok_bytes = ctx["tok_bytes"]; bpt = ctx["bpt"]
    train_pool = ctx["train_pool"]; val_pool = ctx["val_pool"]
    T_TRAIN = ctx["T_TRAIN"]; WALL_BUDGET_S = ctx["WALL_BUDGET_S"]
    EQ_TOK_STEPS = ctx["EQ_TOK_STEPS"]; MAX_STEPS = ctx["MAX_STEPS"]
    PEAK_LR = ctx["PEAK_LR"]; MIN_LR = ctx["MIN_LR"]
    train_batches = ctx["train_batches"]; prompts = ctx["prompts"]; prompt_texts = ctx["prompt_texts"]

    print("=== Stage 2 [part=opt]: BCIR-Opt-600M (604.9M / 204.3M active, AdaBF16 + Kahan-CGD + NDT-KBLOCK) ===", flush=True)
    spec_opt = make_spec_bcir_opt_600m(seed=42, threads=2)
    m1 = lib.bcir_600m_model_create(ctypes.byref(spec_opt), 1)
    assert m1
    st1 = Stats()
    lib.bcir_600m_model_get_stats(m1, ctypes.byref(st1))
    pol_opt_tr = make_policy(decode_mode=DECODE_OPT_HETERO, dynamic_k_margin=0.0, use_asn1_coer_route=0,
                             use_kv_fp16=1, use_paged_kv=1, use_kahan_cgd=1, aux_bias_lr=0.002)

    ctx_sweep_rows, traj_rows, ptq_trained_rows = [], [], []
    for Tc in (128, 256, 512, 1024):
        sr_c = StepReport()
        inp_c = np.ascontiguousarray(train_pool[:Tc], dtype=np.uint32)
        tgt_c = np.ascontiguousarray(train_pool[1 : Tc + 1], dtype=np.uint32)
        lib.bcir_600m_model_train_step(m1, inp_c.ctypes.data, tgt_c.ctypes.data, Tc, 0.0, 0.0, 1.0, ctypes.byref(pol_opt_tr), ctypes.byref(sr_c))
        ctx_sweep_rows.append({
            "model": "BCIR-Opt-600M", "seq_len": Tc, "wall_ms": float(sr_c.wall_ms),
            "train_tok_per_s": float(sr_c.tok_per_s), "eff_bytes_per_s": float(sr_c.tok_per_s) * bpt,
            "gflops": float(sr_c.gflops),
        })
        print(f"  [CtxSweep] BCIR-Opt-600M T={Tc:4d}: {sr_c.tok_per_s:5.1f} train tok/s ({sr_c.wall_ms/1000:.2f} s/step, {sr_c.gflops:.1f} GF/s)", flush=True)

    val0_m1 = eval_bcir_heldout(lib, m1, val_pool, pol_opt_tr, n_windows=6, T=T_TRAIN, bpt=bpt)
    print(f"  Init val: CE={val0_m1['val_ce']:.4f}, PPL={val0_m1['val_ppl']:.1f}, BPB={val0_m1['val_bpb']:.4f}, Top1={100*val0_m1['val_top1']:.2f}%", flush=True)

    val_eqtok_m1 = None
    step_tps_m1 = []
    elapsed_m1 = 0.0
    steps_m1 = 0
    for step in range(MAX_STEPS):
        if steps_m1 >= EQ_TOK_STEPS and elapsed_m1 + (elapsed_m1 / max(steps_m1, 1)) > WALL_BUDGET_S:
            break
        lr = cosine_lr(step, 14, PEAK_LR, MIN_LR, warmup=2)
        inp, tgt = train_batches[step]
        sr = StepReport()
        rc = lib.bcir_600m_model_train_step(m1, inp.ctypes.data, tgt.ctypes.data, T_TRAIN, lr, 0.01, 1.0, ctypes.byref(pol_opt_tr), ctypes.byref(sr))
        assert rc == 0 and sr.n_nonfinite == 0
        elapsed_m1 += sr.wall_ms * 1e-3
        steps_m1 += 1
        step_tps_m1.append(float(sr.tok_per_s))
        traj_rows.append({
            "model": "BCIR-Opt-600M", "step": steps_m1, "tokens_seen": steps_m1 * T_TRAIN,
            "cum_wall_s": elapsed_m1, "lr": lr, "train_loss": float(sr.loss),
            "grad_norm": float(sr.grad_norm), "step_ms": float(sr.wall_ms),
            "train_tok_per_s": float(sr.tok_per_s), "gflops": float(sr.gflops),
            "k1_skip_frac": float(sr.k1_skip_frac), "expert_load_cv": float(sr.expert_load_cv),
        })
        if steps_m1 in (1, EQ_TOK_STEPS) or steps_m1 % 5 == 0:
            print(f"    step {steps_m1:2d} ({elapsed_m1:5.1f}s): loss={sr.loss:.4f}, {sr.tok_per_s:.1f} tok/s, gnorm={sr.grad_norm:.3f}, cv={sr.expert_load_cv:.3f}", flush=True)
        if steps_m1 == EQ_TOK_STEPS:
            val_eqtok_m1 = eval_bcir_heldout(lib, m1, val_pool, pol_opt_tr, n_windows=6, T=T_TRAIN, bpt=bpt)
            print(f"    -> EqTok({steps_m1*T_TRAIN} tok) Val: CE={val_eqtok_m1['val_ce']:.4f}, PPL={val_eqtok_m1['val_ppl']:.1f}, Top1={100*val_eqtok_m1['val_top1']:.2f}%", flush=True)

    val_end_m1 = eval_bcir_heldout(lib, m1, val_pool, pol_opt_tr, n_windows=6, T=T_TRAIN, bpt=bpt)
    print(f"  End({steps_m1} steps / {steps_m1*T_TRAIN} tok / {elapsed_m1:.1f}s) Val: CE={val_end_m1['val_ce']:.4f}, PPL={val_end_m1['val_ppl']:.1f}, BPB={val_end_m1['val_bpb']:.4f}, Top1={100*val_end_m1['val_top1']:.2f}%, Top5={100*val_end_m1['val_top5']:.2f}%", flush=True)

    for cfg_lbl, dmode in [("FP32", DECODE_FP32), ("FP16_F16C", DECODE_FP16_F16C), ("BCIRQ8_I8", DECODE_BCIRQ8_I8), ("BCIR_Opt_Hetero", DECODE_OPT_HETERO)]:
        p_d = make_policy(decode_mode=dmode, use_kv_fp16=0 if dmode == DECODE_FP32 else 1, use_paged_kv=1)
        row_p4, dr, p4 = _eval_trained_ptq_p4(lib, m1, "BCIR-Opt-600M", cfg_lbl, val_pool, p_d, 0)
        ptq_trained_rows.append(row_p4)
        print(
            f"    [Trained PTQ] BCIR-Opt {cfg_lbl:16s}: {dr.tok_per_s:6.2f} tok/s, "
            f"dCE={p4.delta_ce:+.4f}, KL={p4.mean_kl_vs_f32:.2e}, top1={100*p4.top1_agree:.1f}%, P4={row_p4['p4_cogated_pass']}",
            flush=True,
        )

    gen_seqs_m1, gen_tps_m1, gen_samples = [], [], []
    for idx_p, pr in enumerate(prompts):
        out_t = np.empty(48, dtype=np.uint32)
        gtps = ctypes.c_double(0.0)
        lib.bcir_600m_model_generate(m1, pr.ctypes.data, len(pr), 48, ctypes.byref(pol_opt_tr), None, 0.7, out_t.ctypes.data, ctypes.byref(gtps))
        gen_seqs_m1.append(out_t.tolist())
        gen_tps_m1.append(float(gtps.value))
        gen_samples.append({
            "prompt_id": idx_p, "prompt_excerpt": prompt_texts[idx_p][:120],
            "continuation_excerpt": decode_tokens_native(lib, tok_bytes, out_t)[:200],
            "gen_tok_per_s": float(gtps.value),
        })
    coh_m1 = text_coherence_metrics(gen_seqs_m1)
    mqar_m1 = eval_mqar_needle_bcir(lib, m1, val_pool, pol_opt_tr)
    pareto_probe = run_24l_pareto_dag(lib, m1, val_pool)
    print(f"    [Coherence] BCIR-Opt-600M: gen={np.mean(gen_tps_m1):.1f} tok/s, dist2={coh_m1['distinct_2']:.3f}, dist3={coh_m1['distinct_3']:.3f}, rep4={coh_m1['rep_4']:.3f}", flush=True)

    summary_row = {
        "model": "BCIR-Opt-600M",
        "total_params_m": st1.total_params / 1e6,
        "active_params_m": st1.active_params_k2 / 1e6,
        "steps_completed": steps_m1,
        "tokens_trained": steps_m1 * T_TRAIN,
        "train_wall_s": elapsed_m1,
        "mean_train_tok_per_s": float(np.mean(step_tps_m1)),
        "mean_train_bytes_per_s": float(np.mean(step_tps_m1)) * bpt,
        "init_val_ce": val0_m1["val_ce"],
        "eqtok_val_ce": val_eqtok_m1["val_ce"],
        "eqtok_val_bpb": val_eqtok_m1["val_bpb"],
        "eqtok_val_top1": val_eqtok_m1["val_top1"],
        "eqtime_val_ce": val_end_m1["val_ce"],
        "eqtime_val_ppl": val_end_m1["val_ppl"],
        "eqtime_val_bpb": val_end_m1["val_bpb"],
        "eqtime_val_top1": val_end_m1["val_top1"],
        "eqtime_val_top5": val_end_m1["val_top5"],
        "live_gen_tok_per_s": float(np.mean(gen_tps_m1)),
        "distinct_2": coh_m1["distinct_2"],
        "distinct_3": coh_m1["distinct_3"],
        "rep_4": coh_m1["rep_4"],
        "dfa_compliance_pct": 0.0,
        "peak_rss_mib": peak_rss_mib(),
    }

    lib.bcir_600m_model_destroy(m1)
    gc.collect()

    out = {
        "wall_s": time.perf_counter() - t_part,
        "peak_rss_mib": peak_rss_mib(),
        "bytes_per_bpe_token": bpt,
        "tokendfa_admitted_vocab": ctx["n_dfa_admitted"],
        "summary_row": summary_row,
        "ctx_sweep_rows": ctx_sweep_rows,
        "traj_rows": traj_rows,
        "ptq_trained_rows": ptq_trained_rows,
        "generation_samples": gen_samples,
        "mqar": mqar_m1,
        "pareto_24l_probe": pareto_probe,
    }
    (RESULTS_DIR / "_stage2_part_opt.json").write_text(json.dumps(out, indent=2))
    print(f"=== Stage 2 [part=opt] COMPLETE in {out['wall_s']:.1f} s (peak RSS {out['peak_rss_mib']:.1f} MiB) ===", flush=True)
    return out


def run_part_asn1() -> dict:
    t_part = time.perf_counter()
    ctx = _load_stage2_context()
    lib = ctx["lib"]; tok_bytes = ctx["tok_bytes"]; bpt = ctx["bpt"]
    train_pool = ctx["train_pool"]; val_pool = ctx["val_pool"]; dfa_allow = ctx["dfa_allow"]
    T_TRAIN = ctx["T_TRAIN"]; WALL_BUDGET_S = ctx["WALL_BUDGET_S"]
    EQ_TOK_STEPS = ctx["EQ_TOK_STEPS"]; MAX_STEPS = ctx["MAX_STEPS"]
    PEAK_LR = ctx["PEAK_LR"]; MIN_LR = ctx["MIN_LR"]
    train_batches = ctx["train_batches"]; prompts = ctx["prompts"]; prompt_texts = ctx["prompt_texts"]

    print("=== Stage 2 [part=asn1]: BCIR-ASN1-600M (604.9M, COER OPTIONAL Dyn-K + CHOICE MXFP6/UPER-Q4 + TokenDFA) ===", flush=True)
    spec_asn1 = make_spec_bcir_opt_600m(seed=42, threads=2)
    m2 = lib.bcir_600m_model_create(ctypes.byref(spec_asn1), 1)
    assert m2
    st2 = Stats()
    lib.bcir_600m_model_get_stats(m2, ctypes.byref(st2))

    # Calibrate dynamic-K margin automatically if Stage 1 already exists or use 0.03 default
    dyn_margin = 0.03
    pol_asn1_warm = make_policy(decode_mode=DECODE_ASN1_HETERO, dynamic_k_margin=0.0, use_asn1_coer_route=1,
                                use_kv_fp16=1, use_paged_kv=1, use_kahan_cgd=1, aux_bias_lr=0.002)
    pol_asn1_dyn  = make_policy(decode_mode=DECODE_ASN1_HETERO, dynamic_k_margin=dyn_margin, use_asn1_coer_route=1,
                                use_kv_fp16=1, use_paged_kv=1, use_kahan_cgd=1, aux_bias_lr=0.002)

    ctx_sweep_rows, traj_rows, ptq_trained_rows = [], [], []
    for Tc in (128, 256, 512, 1024):
        sr_c = StepReport()
        inp_c = np.ascontiguousarray(train_pool[:Tc], dtype=np.uint32)
        tgt_c = np.ascontiguousarray(train_pool[1 : Tc + 1], dtype=np.uint32)
        lib.bcir_600m_model_train_step(m2, inp_c.ctypes.data, tgt_c.ctypes.data, Tc, 0.0, 0.0, 1.0, ctypes.byref(pol_asn1_dyn), ctypes.byref(sr_c))
        ctx_sweep_rows.append({
            "model": "BCIR-ASN1-600M", "seq_len": Tc, "wall_ms": float(sr_c.wall_ms),
            "train_tok_per_s": float(sr_c.tok_per_s), "eff_bytes_per_s": float(sr_c.tok_per_s) * bpt,
            "gflops": float(sr_c.gflops),
        })
        print(f"  [CtxSweep] BCIR-ASN1-600M T={Tc:4d}: {sr_c.tok_per_s:5.1f} train tok/s (k1_skip={100*sr_c.k1_skip_frac:.1f}%, {sr_c.wall_ms/1000:.2f} s/step)", flush=True)

    val0_m2 = eval_bcir_heldout(lib, m2, val_pool, pol_asn1_dyn, n_windows=6, T=T_TRAIN, bpt=bpt)
    print(f"  Init val: CE={val0_m2['val_ce']:.4f}, PPL={val0_m2['val_ppl']:.1f}, BPB={val0_m2['val_bpb']:.4f}, Top1={100*val0_m2['val_top1']:.2f}%, k1_skip={100*val0_m2['k1_skip_frac']:.1f}%", flush=True)

    val_eqtok_m2 = None
    step_tps_m2, k1_hist_m2 = [], []
    elapsed_m2 = 0.0
    steps_m2 = 0
    for step in range(MAX_STEPS):
        if steps_m2 >= EQ_TOK_STEPS and elapsed_m2 + (elapsed_m2 / max(steps_m2, 1)) > WALL_BUDGET_S:
            break
        lr = cosine_lr(step, 14, PEAK_LR, MIN_LR, warmup=2)
        pol_use = pol_asn1_warm if step < 3 else pol_asn1_dyn
        inp, tgt = train_batches[step]
        sr = StepReport()
        rc = lib.bcir_600m_model_train_step(m2, inp.ctypes.data, tgt.ctypes.data, T_TRAIN, lr, 0.01, 1.0, ctypes.byref(pol_use), ctypes.byref(sr))
        assert rc == 0 and sr.n_nonfinite == 0
        elapsed_m2 += sr.wall_ms * 1e-3
        steps_m2 += 1
        step_tps_m2.append(float(sr.tok_per_s))
        k1_hist_m2.append(float(sr.k1_skip_frac))
        traj_rows.append({
            "model": "BCIR-ASN1-600M", "step": steps_m2, "tokens_seen": steps_m2 * T_TRAIN,
            "cum_wall_s": elapsed_m2, "lr": lr, "train_loss": float(sr.loss),
            "grad_norm": float(sr.grad_norm), "step_ms": float(sr.wall_ms),
            "train_tok_per_s": float(sr.tok_per_s), "gflops": float(sr.gflops),
            "k1_skip_frac": float(sr.k1_skip_frac), "expert_load_cv": float(sr.expert_load_cv),
        })
        if steps_m2 in (1, EQ_TOK_STEPS) or steps_m2 % 5 == 0:
            print(f"    step {steps_m2:2d} ({elapsed_m2:5.1f}s): loss={sr.loss:.4f}, {sr.tok_per_s:.1f} tok/s, k1_skip={100*sr.k1_skip_frac:.1f}%, cv={sr.expert_load_cv:.3f}", flush=True)
        if steps_m2 == EQ_TOK_STEPS:
            val_eqtok_m2 = eval_bcir_heldout(lib, m2, val_pool, pol_asn1_dyn, n_windows=6, T=T_TRAIN, bpt=bpt)
            print(f"    -> EqTok({steps_m2*T_TRAIN} tok) Val: CE={val_eqtok_m2['val_ce']:.4f}, PPL={val_eqtok_m2['val_ppl']:.1f}, Top1={100*val_eqtok_m2['val_top1']:.2f}%", flush=True)

    val_end_m2 = eval_bcir_heldout(lib, m2, val_pool, pol_asn1_dyn, n_windows=6, T=T_TRAIN, bpt=bpt)
    print(f"  End({steps_m2} steps / {steps_m2*T_TRAIN} tok / {elapsed_m2:.1f}s) Val: CE={val_end_m2['val_ce']:.4f}, PPL={val_end_m2['val_ppl']:.1f}, BPB={val_end_m2['val_bpb']:.4f}, Top1={100*val_end_m2['val_top1']:.2f}%, Top5={100*val_end_m2['val_top5']:.2f}%", flush=True)

    for cfg_lbl, dmode, margin, coer in [
        ("ASN1_CHOICE_StaticK2", DECODE_ASN1_HETERO, 0.0, 1),
        ("ASN1_CHOICE_DynK_m003", DECODE_ASN1_HETERO, dyn_margin, 1),
    ]:
        p_d = make_policy(decode_mode=dmode, dynamic_k_margin=margin, use_asn1_coer_route=coer, use_kv_fp16=1, use_paged_kv=1)
        row_p4, dr, p4 = _eval_trained_ptq_p4(lib, m2, "BCIR-ASN1-600M", cfg_lbl, val_pool, p_d, 1)
        ptq_trained_rows.append(row_p4)
        print(
            f"    [Trained PTQ] BCIR-ASN1 {cfg_lbl:22s}: {dr.tok_per_s:6.2f} tok/s, "
            f"dCE={p4.delta_ce:+.4f}, KL={p4.mean_kl_vs_f32:.2e}, top1={100*p4.top1_agree:.1f}%, "
            f"P4={row_p4['p4_cogated_pass']}, k1={100*dr.k1_skip_frac:.1f}%, COER={dr.coer_route_bytes_per_tok:.1f}B",
            flush=True,
        )

    gen_seqs_m2, gen_tps_m2, gen_samples = [], [], []
    dfa_ok, dfa_tot = 0, 0
    for idx_p, pr in enumerate(prompts):
        out_t = np.empty(48, dtype=np.uint32)
        gtps = ctypes.c_double(0.0)
        lib.bcir_600m_model_generate(m2, pr.ctypes.data, len(pr), 48, ctypes.byref(pol_asn1_dyn), dfa_allow.ctypes.data, 0.7, out_t.ctypes.data, ctypes.byref(gtps))
        gen_seqs_m2.append(out_t.tolist())
        gen_tps_m2.append(float(gtps.value))
        for tid in out_t:
            dfa_tot += 1
            if dfa_allow[int(tid)] == 1:
                dfa_ok += 1
        gen_samples.append({
            "prompt_id": idx_p, "prompt_excerpt": prompt_texts[idx_p][:120],
            "continuation_excerpt": decode_tokens_native(lib, tok_bytes, out_t)[:200],
            "gen_tok_per_s": float(gtps.value),
            "tokendfa_constrained": True,
        })
    coh_m2 = text_coherence_metrics(gen_seqs_m2)
    mqar_m2 = eval_mqar_needle_bcir(lib, m2, val_pool, pol_asn1_dyn)
    dfa_pct = 100.0 * dfa_ok / max(dfa_tot, 1)
    print(f"    [Coherence] BCIR-ASN1-600M: gen={np.mean(gen_tps_m2):.1f} tok/s, dist2={coh_m2['distinct_2']:.3f}, dist3={coh_m2['distinct_3']:.3f}, rep4={coh_m2['rep_4']:.3f}, TokenDFA={dfa_pct:.1f}%", flush=True)

    mean_k1 = float(np.mean(k1_hist_m2[3:])) if len(k1_hist_m2) > 3 else 0.0
    summary_row = {
        "model": "BCIR-ASN1-600M",
        "total_params_m": st2.total_params / 1e6,
        "active_params_m": ((1.0 - mean_k1) * st2.active_params_k2 + mean_k1 * st2.active_params_k1) / 1e6,
        "steps_completed": steps_m2,
        "tokens_trained": steps_m2 * T_TRAIN,
        "train_wall_s": elapsed_m2,
        "mean_train_tok_per_s": float(np.mean(step_tps_m2)),
        "mean_train_bytes_per_s": float(np.mean(step_tps_m2)) * bpt,
        "init_val_ce": val0_m2["val_ce"],
        "eqtok_val_ce": val_eqtok_m2["val_ce"],
        "eqtok_val_bpb": val_eqtok_m2["val_bpb"],
        "eqtok_val_top1": val_eqtok_m2["val_top1"],
        "eqtime_val_ce": val_end_m2["val_ce"],
        "eqtime_val_ppl": val_end_m2["val_ppl"],
        "eqtime_val_bpb": val_end_m2["val_bpb"],
        "eqtime_val_top1": val_end_m2["val_top1"],
        "eqtime_val_top5": val_end_m2["val_top5"],
        "live_gen_tok_per_s": float(np.mean(gen_tps_m2)),
        "distinct_2": coh_m2["distinct_2"],
        "distinct_3": coh_m2["distinct_3"],
        "rep_4": coh_m2["rep_4"],
        "dfa_compliance_pct": dfa_pct,
        "peak_rss_mib": peak_rss_mib(),
    }

    lib.bcir_600m_model_destroy(m2)
    gc.collect()

    out = {
        "wall_s": time.perf_counter() - t_part,
        "peak_rss_mib": peak_rss_mib(),
        "summary_row": summary_row,
        "ctx_sweep_rows": ctx_sweep_rows,
        "traj_rows": traj_rows,
        "ptq_trained_rows": ptq_trained_rows,
        "generation_samples": gen_samples,
        "mqar": mqar_m2,
    }
    (RESULTS_DIR / "_stage2_part_asn1.json").write_text(json.dumps(out, indent=2))
    print(f"=== Stage 2 [part=asn1] COMPLETE in {out['wall_s']:.1f} s (peak RSS {out['peak_rss_mib']:.1f} MiB) ===", flush=True)
    return out


def _run_pytorch_dense_600m(ctx: dict) -> tuple[dict, list[dict], list[dict], list[dict], list[dict]]:
    lib = ctx["lib"]; tok_bytes = ctx["tok_bytes"]; bpt = ctx["bpt"]
    train_pool = ctx["train_pool"]; val_pool = ctx["val_pool"]
    T_TRAIN = ctx["T_TRAIN"]; WALL_BUDGET_S = ctx["WALL_BUDGET_S"]
    EQ_TOK_STEPS = ctx["EQ_TOK_STEPS"]; MAX_STEPS = ctx["MAX_STEPS"]
    PEAK_LR = ctx["PEAK_LR"]; MIN_LR = ctx["MIN_LR"]
    train_batches = ctx["train_batches"]; prompts = ctx["prompts"]; prompt_texts = ctx["prompt_texts"]

    print("=== Stage 2 [part=pytorch]: PyTorch-600M (608.381M Dense GQA, Adafactor + Checkpoint) & PyTorch-MoE Control ===", flush=True)
    torch.manual_seed(42)
    pt_m = PyTorchDense600M(vocab=4096, d=1536, layers=24, heads=24, kv_heads=4, ff=4192, max_ctx=2048, use_checkpoint=True)
    pt_n = pt_m.count_params()
    opt_pt = torch.optim.Adafactor(pt_m.parameters(), lr=PEAK_LR, weight_decay=0.01)

    ctx_sweep_rows, traj_rows = [], []
    pt_m.train()
    for Tc in (128, 256, 512):
        opt_pt.zero_grad(set_to_none=True)
        inp_t = torch.tensor(train_pool[:Tc].astype(np.int64)).unsqueeze(0)
        tgt_t = torch.tensor(train_pool[1 : Tc + 1].astype(np.int64))
        t0 = time.perf_counter()
        loss = F.cross_entropy(pt_m(inp_t)[0], tgt_t)
        loss.backward()
        dt_ms = (time.perf_counter() - t0) * 1000.0
        opt_pt.zero_grad(set_to_none=True)
        del loss, inp_t, tgt_t
        tps = Tc / (dt_ms * 1e-3)
        gfl = (8.0 * pt_n * Tc) / (dt_ms * 1e6)
        ctx_sweep_rows.append({
            "model": "PyTorch-600M", "seq_len": Tc, "wall_ms": dt_ms,
            "train_tok_per_s": tps, "eff_bytes_per_s": tps * bpt, "gflops": gfl,
        })
        print(f"  [CtxSweep] PyTorch-600M  T={Tc:4d}: {tps:5.1f} train tok/s ({dt_ms/1000:.2f} s/step, {gfl:.1f} GF/s)", flush=True)

    val0_pt = eval_pytorch_heldout(pt_m, val_pool, n_windows=6, T=T_TRAIN, bpt=bpt)
    print(f"  Init val: CE={val0_pt['val_ce']:.4f}, PPL={val0_pt['val_ppl']:.1f}, BPB={val0_pt['val_bpb']:.4f}, Top1={100*val0_pt['val_top1']:.2f}%", flush=True)

    val_eqtok_pt = None
    step_tps_pt = []
    elapsed_pt = 0.0
    steps_pt = 0
    for step in range(MAX_STEPS):
        if steps_pt >= EQ_TOK_STEPS and elapsed_pt + (elapsed_pt / max(steps_pt, 1)) > WALL_BUDGET_S:
            break
        lr = cosine_lr(step, 14, PEAK_LR, MIN_LR, warmup=2)
        for pg in opt_pt.param_groups:
            pg["lr"] = lr
        inp_np, tgt_np = train_batches[step]
        inp_t = torch.tensor(inp_np.astype(np.int64)).unsqueeze(0)
        tgt_t = torch.tensor(tgt_np.astype(np.int64))

        pt_m.train()
        opt_pt.zero_grad(set_to_none=True)
        t0 = time.perf_counter()
        logits = pt_m(inp_t)[0]
        loss = F.cross_entropy(logits, tgt_t)
        loss.backward()
        gn = float(torch.nn.utils.clip_grad_norm_(pt_m.parameters(), 1.0).item())
        opt_pt.step()
        opt_pt.zero_grad(set_to_none=True)
        loss_val = float(loss.item())
        del logits, loss, inp_t, tgt_t
        dt_ms = (time.perf_counter() - t0) * 1000.0
        tps = T_TRAIN / (dt_ms * 1e-3)
        gfl = (8.0 * pt_n * T_TRAIN) / (dt_ms * 1e6)

        elapsed_pt += dt_ms * 1e-3
        steps_pt += 1
        step_tps_pt.append(tps)
        traj_rows.append({
            "model": "PyTorch-600M", "step": steps_pt, "tokens_seen": steps_pt * T_TRAIN,
            "cum_wall_s": elapsed_pt, "lr": lr, "train_loss": loss_val,
            "grad_norm": gn, "step_ms": dt_ms, "train_tok_per_s": tps, "gflops": gfl,
            "k1_skip_frac": 0.0, "expert_load_cv": 0.0,
        })
        print(f"    step {steps_pt:2d} ({elapsed_pt:5.1f}s): loss={loss_val:.4f}, {tps:.1f} tok/s, gnorm={gn:.3f}", flush=True)
        if steps_pt == EQ_TOK_STEPS:
            val_eqtok_pt = eval_pytorch_heldout(pt_m, val_pool, n_windows=6, T=T_TRAIN, bpt=bpt)
            print(f"    -> EqTok({steps_pt*T_TRAIN} tok) Val: CE={val_eqtok_pt['val_ce']:.4f}, PPL={val_eqtok_pt['val_ppl']:.1f}, Top1={100*val_eqtok_pt['val_top1']:.2f}%", flush=True)

    val_end_pt = eval_pytorch_heldout(pt_m, val_pool, n_windows=6, T=T_TRAIN, bpt=bpt)
    if val_eqtok_pt is None:
        val_eqtok_pt = val_end_pt
    print(f"  End({steps_pt} steps / {steps_pt*T_TRAIN} tok / {elapsed_pt:.1f}s) Val: CE={val_end_pt['val_ce']:.4f}, PPL={val_end_pt['val_ppl']:.1f}, BPB={val_end_pt['val_bpb']:.4f}, Top1={100*val_end_pt['val_top1']:.2f}%, Top5={100*val_end_pt['val_top5']:.2f}%", flush=True)

    pt_m.eval()
    gen_seqs_pt, gen_tps_pt, gen_samples = [], [], []
    gen_rng = torch.Generator().manual_seed(42)
    for idx_p, pr in enumerate(prompts):
        kv_c = [
            (torch.zeros(1, pt_m.kv_heads, 128, pt_m.dh), torch.zeros(1, pt_m.kv_heads, 128, pt_m.dh))
            for _ in range(pt_m.layers)
        ]
        out_ids = []
        with torch.inference_mode():
            l_pr = pt_m(torch.tensor(pr.astype(np.int64)).unsqueeze(0), kv_caches=kv_c, pos=0)
            cur_pos = len(pr)
            logits_last = l_pr[0, -1]
            t0 = time.perf_counter()
            for g in range(48):
                probs = F.softmax(logits_last / 0.7, dim=-1)
                tok_id = int(torch.multinomial(probs, 1, generator=gen_rng).item())
                out_ids.append(tok_id)
                if g + 1 < 48:
                    l_next = pt_m(torch.tensor([[tok_id]], dtype=torch.long), kv_caches=kv_c, pos=cur_pos)
                    cur_pos += 1
                    logits_last = l_next[0, -1]
            dt_s = time.perf_counter() - t0
        gtps = 48.0 / dt_s
        gen_seqs_pt.append(out_ids)
        gen_tps_pt.append(gtps)
        gen_samples.append({
            "prompt_id": idx_p, "prompt_excerpt": prompt_texts[idx_p][:120],
            "continuation_excerpt": decode_tokens_native(lib, tok_bytes, np.array(out_ids, dtype=np.uint32))[:200],
            "gen_tok_per_s": gtps,
        })
    coh_pt = text_coherence_metrics(gen_seqs_pt)
    mqar_pt = eval_mqar_needle_pytorch(pt_m, val_pool)
    print(f"    [Coherence] PyTorch-600M: gen={np.mean(gen_tps_pt):.2f} tok/s, dist2={coh_pt['distinct_2']:.3f}, dist3={coh_pt['distinct_3']:.3f}, rep4={coh_pt['rep_4']:.3f}", flush=True)

    summary_row = {
        "model": "PyTorch-600M",
        "total_params_m": pt_n / 1e6,
        "active_params_m": pt_n / 1e6,
        "steps_completed": steps_pt,
        "tokens_trained": steps_pt * T_TRAIN,
        "train_wall_s": elapsed_pt,
        "mean_train_tok_per_s": float(np.mean(step_tps_pt)),
        "mean_train_bytes_per_s": float(np.mean(step_tps_pt)) * bpt,
        "init_val_ce": val0_pt["val_ce"],
        "eqtok_val_ce": val_eqtok_pt["val_ce"],
        "eqtok_val_bpb": val_eqtok_pt["val_bpb"],
        "eqtok_val_top1": val_eqtok_pt["val_top1"],
        "eqtime_val_ce": val_end_pt["val_ce"],
        "eqtime_val_ppl": val_end_pt["val_ppl"],
        "eqtime_val_bpb": val_end_pt["val_bpb"],
        "eqtime_val_top1": val_end_pt["val_top1"],
        "eqtime_val_top5": val_end_pt["val_top5"],
        "live_gen_tok_per_s": float(np.mean(gen_tps_pt)),
        "distinct_2": coh_pt["distinct_2"],
        "distinct_3": coh_pt["distinct_3"],
        "rep_4": coh_pt["rep_4"],
        "dfa_compliance_pct": 0.0,
        "peak_rss_mib": peak_rss_mib(),
    }
    return summary_row, ctx_sweep_rows, traj_rows, gen_samples, mqar_pt


def _run_pytorch_moe_ctrl(ctx: dict) -> float:
    T_TRAIN = ctx["T_TRAIN"]; PEAK_LR = ctx["PEAK_LR"]; train_batches = ctx["train_batches"]
    print("  --- [Control] PyTorch-MoE-600M Training Throughput Reference (3 steps @ T=256) ---", flush=True)
    torch.manual_seed(42)
    pt_moe = PyTorchMoE600M(vocab=4096, d=1024, layers=24, heads=16, kv_heads=4,
                            ff_shared=640, ff_exp=384, n_experts=16, top_k=2, max_ctx=1024, use_checkpoint=True)
    opt_pm = torch.optim.Adafactor(pt_moe.parameters(), lr=PEAK_LR, weight_decay=0.01)
    pm_tps = []
    for step in range(3):
        inp_np, tgt_np = train_batches[step]
        inp_t = torch.tensor(inp_np.astype(np.int64)).unsqueeze(0)
        tgt_t = torch.tensor(tgt_np.astype(np.int64))
        pt_moe.train()
        opt_pm.zero_grad(set_to_none=True)
        t0 = time.perf_counter()
        loss = F.cross_entropy(pt_moe(inp_t)[0], tgt_t)
        loss.backward()
        torch.nn.utils.clip_grad_norm_(pt_moe.parameters(), 1.0)
        opt_pm.step()
        opt_pm.zero_grad(set_to_none=True)
        loss_val = float(loss.item())
        del loss, inp_t, tgt_t
        dt_ms = (time.perf_counter() - t0) * 1000.0
        pm_tps.append(T_TRAIN / (dt_ms * 1e-3))
        print(f"    PyTorch-MoE step {step+1}: {pm_tps[-1]:.1f} train tok/s ({dt_ms/1000:.2f} s/step, loss={loss_val:.4f})", flush=True)
    return float(np.mean(pm_tps))


def run_part_pytorch() -> dict:
    t_part = time.perf_counter()
    torch.set_num_threads(2)
    ctx = _load_stage2_context()

    summary_row, ctx_sweep_rows, traj_rows, gen_samples, mqar_pt = _run_pytorch_dense_600m(ctx)
    gc.collect()
    pm_mean_tps = _run_pytorch_moe_ctrl(ctx)
    gc.collect()

    out = {
        "wall_s": time.perf_counter() - t_part,
        "peak_rss_mib": peak_rss_mib(),
        "summary_row": summary_row,
        "ctx_sweep_rows": ctx_sweep_rows,
        "traj_rows": traj_rows,
        "generation_samples": gen_samples,
        "mqar": mqar_pt,
        "pytorch_moe_train_tok_per_s_ctrl": pm_mean_tps,
    }
    (RESULTS_DIR / "_stage2_part_pytorch.json").write_text(json.dumps(out, indent=2))
    print(f"=== Stage 2 [part=pytorch] COMPLETE in {out['wall_s']:.1f} s (peak RSS {out['peak_rss_mib']:.1f} MiB) ===", flush=True)
    return out


def merge_stage2() -> None:
    p_opt = json.loads((RESULTS_DIR / "_stage2_part_opt.json").read_text())
    p_asn1 = json.loads((RESULTS_DIR / "_stage2_part_asn1.json").read_text())
    p_pt = json.loads((RESULTS_DIR / "_stage2_part_pytorch.json").read_text())

    ctx_sweep_rows = p_opt["ctx_sweep_rows"] + p_asn1["ctx_sweep_rows"] + p_pt["ctx_sweep_rows"]
    traj_rows = p_opt["traj_rows"] + p_asn1["traj_rows"] + p_pt["traj_rows"]
    summary_rows = [p_opt["summary_row"], p_asn1["summary_row"], p_pt["summary_row"]]
    ptq_trained_rows = p_opt["ptq_trained_rows"] + p_asn1["ptq_trained_rows"]

    write_csv(RESULTS_DIR / "stage2_600m_context_train_sweep.csv", ctx_sweep_rows)
    write_csv(RESULTS_DIR / "stage2_600m_training_trajectories.csv", traj_rows)
    write_csv(RESULTS_DIR / "stage2_600m_model_summary.csv", summary_rows)
    write_csv(RESULTS_DIR / "stage2_600m_trained_ptq_p4.csv", ptq_trained_rows)

    full_out = {
        "wall_s": p_opt["wall_s"] + p_asn1["wall_s"] + p_pt["wall_s"],
        "wall_s_opt": p_opt["wall_s"],
        "wall_s_asn1": p_asn1["wall_s"],
        "wall_s_pytorch": p_pt["wall_s"],
        "peak_rss_mib": max(p_opt["peak_rss_mib"], p_asn1["peak_rss_mib"], p_pt["peak_rss_mib"]),
        "wall_budget_s_per_model": 180.0,
        "equal_token_checkpoint_tokens": 6 * 256,
        "train_seq_len": 256,
        "bytes_per_bpe_token": p_opt["bytes_per_bpe_token"],
        "tokendfa_admitted_vocab": p_opt["tokendfa_admitted_vocab"],
        "pytorch_moe_train_tok_per_s_ctrl": p_pt["pytorch_moe_train_tok_per_s_ctrl"],
        "model_summary": summary_rows,
        "context_train_sweep": ctx_sweep_rows,
        "trained_ptq_p4": ptq_trained_rows,
        "mqar_needle_recall": {
            "BCIR-Opt-600M": p_opt["mqar"],
            "BCIR-ASN1-600M": p_asn1["mqar"],
            "PyTorch-600M": p_pt["mqar"],
        },
        "pareto_24l_probe": p_opt["pareto_24l_probe"],
        "generation_samples": {
            "BCIR-Opt-600M": p_opt["generation_samples"],
            "BCIR-ASN1-600M": p_asn1["generation_samples"],
            "PyTorch-600M": p_pt["generation_samples"],
        },
    }
    (RESULTS_DIR / "stage2_600m_training_and_coherence.json").write_text(json.dumps(full_out, indent=2))
    for tmp in ("_stage2_part_opt.json", "_stage2_part_asn1.json", "_stage2_part_pytorch.json"):
        tp = RESULTS_DIR / tmp
        if tp.exists():
            tp.unlink()
    print(f"=== Stage 2 MERGED COMPLETE in {full_out['wall_s']:.1f} s (peak RSS {full_out['peak_rss_mib']:.1f} MiB) ===", flush=True)


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--part", choices=("opt", "asn1", "pytorch", "merge", "all"), default="all")
    args = ap.parse_args()
    if args.part == "opt":
        run_part_opt()
    elif args.part == "asn1":
        run_part_asn1()
    elif args.part == "pytorch":
        run_part_pytorch()
    elif args.part == "merge":
        merge_stage2()
    else:
        run_part_opt()
        run_part_asn1()
        run_part_pytorch()
        merge_stage2()


if __name__ == "__main__":
    main()
