#!/usr/bin/env python3
"""Stage 4: BCIR-FP §7 Experiments A, B, C, D + MPAT & AEDACI Empirical Validation
on the live-trained 405.055M BCIR-Arch7d-400M model and bare-metal C11 kernels.

- Experiment A: Smart Tensor / NEC-Net vs Deterministic IWI5 & SVD Residual (In-Dist + 3 OOD stress regimes)
- Experiment B: MPAT Conservative Backward Propagation vs BCIR Exact Constrained Global Pareto DAG Solver
                on the real 20-layer 405.055M BCIR-Arch7d-400M graph (using bcir.kbcir.precision_contracts)
- Experiment C: AEDACI Safe-Boundary Conditional Guard (Dot conditioning sweep + 2D Wedge cancellation
                crossover + rational interval witness) & MPAT CGD Update-Swamping Cliff
- Experiment D: Offline Verifier-Gated Policy Selector across all 170 real 400M matrices
"""
from __future__ import annotations

import ctypes as ct
import math
import sys
import time
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np

from common_fp400m import (
    BCIR_REPO,
    FMT_BCIRQ8,
    FMT_BF16_RNE,
    FMT_BPW,
    FMT_FP16_RNE,
    FMT_FP32,
    FMT_MXFP4_E2M1_RNE,
    FMT_MXFP6_E3M2,
    FMT_MXFP8_E4M3,
    FMT_NAMES,
    RESULTS_DIR,
    CgdReport,
    DotReport,
    FpModel,
    QuantStats,
    WedgeReport,
    get_lib,
    host_provenance,
    load_wikitext_bytes,
    make_arch7d_400m_spec,
    peak_rss_mib,
    write_csv,
    write_json,
)

# Import BCIR's pure-Python precision contract oracle directly (zero third-party deps)
if str(BCIR_REPO) not in sys.path:
    sys.path.insert(0, str(BCIR_REPO))

from bcir.kbcir.precision_contracts import (  # noqa: E402
    ErrorBound,
    FallbackGuardContract,
    NumericalRepresentation,
    PrecisionContractError,
    PrecisionNode,
    PrecisionOption,
    RationalInterval,
    detect_interval_cancellation,
    optimize_precision_pareto,
    propagate_precision,
)

CKPT_400M_PATH = Path("/tmp/arch7d_400m_trained.npy")


def quantize_np(arr: np.ndarray, fmt: int, stream: int = 1) -> Tuple[np.ndarray, Dict[str, Any]]:
    lib = get_lib()
    src = np.ascontiguousarray(arr.ravel(), dtype=np.float32)
    dst = np.empty_like(src)
    key = (ct.c_uint32 * 2)(0xA1B2C3D4, 0x12345678)
    st = QuantStats()
    rc = lib.bcir_fp_quantize_array(
        src.ctypes.data_as(ct.POINTER(ct.c_float)),
        dst.ctypes.data_as(ct.POINTER(ct.c_float)),
        src.size,
        int(fmt),
        key,
        int(stream),
        0,
        ct.byref(st),
    )
    if rc != 0:
        raise RuntimeError(f"bcir_fp_quantize_array rc={rc}")
    info = {f: getattr(st, f) for f, _ in QuantStats._fields_}
    return dst.reshape(arr.shape), info


def quantize_comp1_svid(w: np.ndarray, apply_iwi5: bool = False) -> Tuple[np.ndarray, float]:
    """Exact deployed C11 2-bitmap Dual-SVID COMP-1 reconstruction (+ optional FP16 IWI5 scale)."""
    lib = get_lib()
    src = np.ascontiguousarray(w, dtype=np.float32)
    dst = np.empty_like(src)
    gamma = ct.c_double(1.0)
    rc = lib.bcir_fp_comp1_svid_matrix(
        src.ctypes.data_as(ct.POINTER(ct.c_float)),
        dst.ctypes.data_as(ct.POINTER(ct.c_float)),
        int(src.shape[0]),
        int(src.shape[1]),
        1 if apply_iwi5 else 0,
        ct.byref(gamma),
    )
    if rc != 0:
        raise RuntimeError(f"bcir_fp_comp1_svid_matrix rc={rc}")
    return dst, float(gamma.value)


def enumerate_400m_matrices(spec: Any) -> List[Dict[str, Any]]:
    """Reproduce exact compute_layout offsets from bcir_fp400m_engine.c for BCIR-Arch7d-400M."""
    d, L, h, ff, dc, dr, gr, V = (
        int(spec.d),
        int(spec.layers),
        int(spec.heads),
        int(spec.ff),
        int(spec.mla_dc),
        int(spec.mla_dr),
        int(spec.gate_rank),
        int(spec.vocab),
    )
    mats: List[Dict[str, Any]] = []
    off = 0
    mats.append({"layer": -1, "name": "tok_emb", "role": "embed", "off": off, "rows": V, "cols": d})
    off += V * d
    for l in range(L):
        is_mla = (l % 4 == 3)
        off += d + d + d * 4  # norm1, norm2, canon
        if is_mla:
            for nm, r, c in [
                ("mla_wq", d, d),
                ("mla_wd_kv", dc, d),
                ("mla_wu_k", d, dc),
                ("mla_wu_v", d, dc),
            ]:
                mats.append({"layer": l, "name": f"L{l}_{nm}", "role": "mla", "off": off, "rows": r, "cols": c})
                off += r * c
            if dr > 0:
                off += 2 * dr * d
            for nm, r, c in [("mla_wo", d, d), ("mla_wg1", d, d)]:
                mats.append({"layer": l, "name": f"L{l}_{nm}", "role": "mla", "off": off, "rows": r, "cols": c})
                off += r * c
            off += d  # bg1
        else:
            for nm, r, c in [
                ("gdn_wq", d, d),
                ("gdn_wk", d, d),
                ("gdn_wv", d, d),
                ("gdn_wo", d, d),
                ("gdn_wa1", gr, d),
                ("gdn_wa2", h, gr),
                ("gdn_wb1", gr, d),
                ("gdn_wb2", h, gr),
            ]:
                mats.append({"layer": l, "name": f"L{l}_{nm}", "role": "gdn", "off": off, "rows": r, "cols": c})
                off += r * c
        for nm, r, c in [("mlp_w1", ff, d), ("mlp_w3", ff, d), ("mlp_w2", d, ff)]:
            mats.append({"layer": l, "name": f"L{l}_{nm}", "role": "mlp", "off": off, "rows": r, "cols": c})
            off += r * c
    off += d  # final_norm
    mats.append({"layer": L, "name": "lm_head", "role": "embed", "off": off, "rows": V, "cols": d})
    off += V * d
    return mats


# ---------------------------------------------------------------------------
# Experiment A: Smart Tensor / NEC-Net vs Deterministic IWI5 & SVD Residual
# ---------------------------------------------------------------------------
def train_nec_net(
    x_tr: np.ndarray,
    r_tr: np.ndarray,
    hidden: int,
    steps: int = 350,
    lr: float = 4e-3,
    seed: int = 42,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Train a 2-layer residual MLP g(x) = W2 @ tanh(W1 @ x + b1) + b2 via Adam to predict (W - Q(W))x."""
    rng = np.random.default_rng(seed)
    n, k = x_tr.shape
    m = r_tr.shape[1]
    w1 = (rng.standard_normal((k, hidden)) * (1.0 / math.sqrt(k))).astype(np.float64)
    b1 = np.zeros(hidden, dtype=np.float64)
    w2 = np.zeros((hidden, m), dtype=np.float64)
    b2 = np.zeros(m, dtype=np.float64)
    params = [w1, b1, w2, b2]
    m_opt = [np.zeros_like(p) for p in params]
    v_opt = [np.zeros_like(p) for p in params]
    beta1, beta2, eps = 0.9, 0.999, 1e-8

    x64 = x_tr.astype(np.float64)
    r64 = r_tr.astype(np.float64)
    for t in range(1, steps + 1):
        z1 = x64 @ params[0] + params[1]
        a1 = np.tanh(z1)
        pred = a1 @ params[2] + params[3]
        diff = (pred - r64) * (2.0 / n)
        gw2 = a1.T @ diff
        gb2 = np.sum(diff, axis=0)
        da1 = diff @ params[2].T
        dz1 = da1 * (1.0 - a1 * a1)
        gw1 = x64.T @ dz1
        gb1 = np.sum(dz1, axis=0)
        grads = [gw1, gb1, gw2, gb2]
        lr_t = lr * (0.5 * (1.0 + math.cos(math.pi * t / steps)))
        for idx in range(4):
            m_opt[idx] = beta1 * m_opt[idx] + (1.0 - beta1) * grads[idx]
            v_opt[idx] = beta2 * v_opt[idx] + (1.0 - beta2) * (grads[idx] ** 2)
            mh = m_opt[idx] / (1.0 - beta1 ** t)
            vh = v_opt[idx] / (1.0 - beta2 ** t)
            params[idx] -= lr_t * mh / (np.sqrt(vh) + eps)
    return params[0], params[1], params[2], params[3]


def eval_err(y_true: np.ndarray, y_pred: np.ndarray) -> Dict[str, float]:
    diff = y_pred.astype(np.float64) - y_true.astype(np.float64)
    sig = float(np.linalg.norm(y_true.astype(np.float64)))
    err = float(np.linalg.norm(diff))
    rel = err / max(1e-12, sig)
    sqnr = 20.0 * math.log10(max(1e-12, sig) / max(1e-12, err))
    return {"rel_l2": round(rel, 6), "sqnr_db": round(sqnr, 3), "max_abs": round(float(np.max(np.abs(diff))), 6)}


def run_exp_a(w_fp32: np.ndarray, mats: List[Dict[str, Any]], test_s: np.ndarray) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    print("\n=== STAGE 4 / EXP A: SMART TENSOR (NEC-NET) vs DETERMINISTIC IWI5 & SVD RESIDUAL (IN-DIST & OOD) ===")
    # Extract real 400M tok_emb to generate real WikiText-2 RMS-normalized activations
    emb_info = mats[0]
    tok_emb = w_fp32[emb_info["off"] : emb_info["off"] + emb_info["rows"] * emb_info["cols"]].reshape(
        emb_info["rows"], emb_info["cols"]
    )
    k_dim, m_dim = 512, 512
    # Build real WikiText-2 in-distribution activations (projected & RMSNorm'd from 400M token embeddings)
    toks_tr = test_s[1000 : 1000 + 512] % emb_info["rows"]
    toks_te = test_s[6000 : 6000 + 256] % emb_info["rows"]
    raw_tr = tok_emb[toks_tr, :k_dim].astype(np.float64)
    raw_te = tok_emb[toks_te, :k_dim].astype(np.float64)
    # Add small realistic multi-token contextual mixing (causal exponential moving average mimics GDN-2 stream!)
    x_tr = np.zeros_like(raw_tr)
    x_te = np.zeros_like(raw_te)
    for i in range(len(raw_tr)):
        x_tr[i] = (0.75 * x_tr[i - 1] + raw_tr[i]) if i > 0 else raw_tr[i]
    for i in range(len(raw_te)):
        x_te[i] = (0.75 * x_te[i - 1] + raw_te[i]) if i > 0 else raw_te[i]
    x_tr = x_tr / np.sqrt(np.mean(x_tr * x_tr, axis=1, keepdims=True) + 1e-6)
    x_te = x_te / np.sqrt(np.mean(x_te * x_te, axis=1, keepdims=True) + 1e-6)

    rng = np.random.default_rng(20261201)
    # 3 explicit OOD stress regimes (BCIR-FP §7 Exp A!)
    x_ood_scale5 = 5.0 * x_te
    x_ood_laplace = rng.laplace(0.0, 1.0 / math.sqrt(2.0), size=x_te.shape) * 1.5
    x_ood_outlier = x_te.copy()
    out_ch = rng.choice(k_dim, size=10, replace=False)
    x_ood_outlier[:, out_ch] *= 20.0

    regimes = [
        ("InDist_WikiText2", x_te),
        ("OOD_Scale5x", x_ood_scale5),
        ("OOD_HeavyTail_Laplace", x_ood_laplace),
        ("OOD_Outlier20x", x_ood_outlier),
    ]

    # Pick real trained 400M Layer 0 MLP w1 block (512x512 slice of 2368x1536) & Layer 18 MLP w2 block
    l0_w1 = next(mt for mt in mats if mt["name"] == "L0_mlp_w1")
    l18_w2 = next(mt for mt in mats if mt["name"] == "L18_mlp_w2")
    W_l0 = w_fp32[l0_w1["off"] : l0_w1["off"] + l0_w1["rows"] * l0_w1["cols"]].reshape(l0_w1["rows"], l0_w1["cols"])[:m_dim, :k_dim].copy()
    W_l18 = w_fp32[l18_w2["off"] : l18_w2["off"] + l18_w2["rows"] * l18_w2["cols"]].reshape(l18_w2["rows"], l18_w2["cols"])[:m_dim, :k_dim].copy()

    rows: List[Dict[str, Any]] = []
    rank_r = 16
    svd_bytes = (m_dim * rank_r + rank_r * k_dim) * 4  # 65,536 bytes

    for mat_label, W in [("400M_L0_MLP_W1", W_l0), ("400M_L18_MLP_W2", W_l18)]:
        W64 = W.astype(np.float64)
        for q_label in ("MXFP4_E2M1", "COMP1_DualSVID"):
            if q_label == "MXFP4_E2M1":
                Wq, _ = quantize_np(W, FMT_MXFP4_E2M1_RNE, stream=77)
                Wq64 = Wq.astype(np.float64)
                # 1. IWI5 exact data-free Frobenius scale (4 bytes)
                gamma_iwi5 = float(np.linalg.norm(W64) / max(1e-12, float(np.linalg.norm(Wq64))))
                Wq_iwi5_64 = gamma_iwi5 * Wq64
            else:
                Wq, _ = quantize_comp1_svid(W, apply_iwi5=False)
                Wq_iwi5, gamma_iwi5 = quantize_comp1_svid(W, apply_iwi5=True)
                Wq64 = Wq.astype(np.float64)
                Wq_iwi5_64 = Wq_iwi5.astype(np.float64)
            E64 = W64 - Wq64

            # 2. Deterministic truncated SVD of E = W - Q(W) at rank r (exact byte match to NEC-Net!)
            U, S, Vt = np.linalg.svd(E64, full_matrices=False)
            Us = U[:, :rank_r] * S[:rank_r]
            Vtr = Vt[:rank_r, :]  # (r, k)

            # 3. NEC-Net Small (hidden = rank_r, exact matched matrix params + tiny biases)
            r_tr = x_tr @ E64.T  # (N, m)
            nw1_s, nb1_s, nw2_s, nb2_s = train_nec_net(x_tr, r_tr, hidden=rank_r, steps=350, lr=5e-3, seed=42)
            # 4. NEC-Net Large (hidden = 2 * rank_r)
            nw1_l, nb1_l, nw2_l, nb2_l = train_nec_net(x_tr, r_tr, hidden=2 * rank_r, steps=350, lr=5e-3, seed=43)

            nec_s_bytes = (nw1_s.size + nb1_s.size + nw2_s.size + nb2_s.size) * 4
            nec_l_bytes = (nw1_l.size + nb1_l.size + nw2_l.size + nb2_l.size) * 4

            for reg_name, X_eval in regimes:
                y_true = X_eval @ W64.T
                y_base = X_eval @ Wq64.T
                y_iwi5 = X_eval @ Wq_iwi5_64.T
                y_svd = y_base + (X_eval @ Vtr.T) @ Us.T
                y_necs = y_base + np.tanh(X_eval @ nw1_s + nb1_s) @ nw2_s + nb2_s
                y_necl = y_base + np.tanh(X_eval @ nw1_l + nb1_l) @ nw2_l + nb2_l

                for meth, y_hat, xbytes, cert in [
                    ("Base_Quant", y_base, 0, True),
                    ("IWI5_RMS_Match", y_iwi5, 4, True),
                    ("Det_SVD_Rank16", y_svd, svd_bytes, True),
                    ("NEC_Net_Matched", y_necs, nec_s_bytes, False),
                    ("NEC_Net_2x", y_necl, nec_l_bytes, False),
                ]:
                    em = eval_err(y_true, y_hat)
                    rows.append(
                        {
                            "matrix": mat_label,
                            "quantizer": q_label,
                            "regime": reg_name,
                            "method": meth,
                            "extra_bytes": int(xbytes),
                            "deterministic_certifiable": cert,
                            "rel_l2_err": em["rel_l2"],
                            "sqnr_db": em["sqnr_db"],
                            "max_abs_err": em["max_abs"],
                        }
                    )
            # Concise summary print for this (matrix, quantizer)
            sub_in = {r["method"]: r["rel_l2_err"] for r in rows if r["matrix"] == mat_label and r["quantizer"] == q_label and r["regime"] == "InDist_WikiText2"}
            sub_s5 = {r["method"]: r["rel_l2_err"] for r in rows if r["matrix"] == mat_label and r["quantizer"] == q_label and r["regime"] == "OOD_Scale5x"}
            sub_out = {r["method"]: r["rel_l2_err"] for r in rows if r["matrix"] == mat_label and r["quantizer"] == q_label and r["regime"] == "OOD_Outlier20x"}
            print(
                f"  {mat_label:15s} [{q_label:13s}] InDist relL2: Base={sub_in['Base_Quant']:.4f} IWI5={sub_in['IWI5_RMS_Match']:.4f} "
                f"SVD16={sub_in['Det_SVD_Rank16']:.4f} NEC16={sub_in['NEC_Net_Matched']:.4f} | "
                f"OOD_5x: SVD16={sub_s5['Det_SVD_Rank16']:.4f} vs NEC16={sub_s5['NEC_Net_Matched']:.4f} | "
                f"OOD_20x: SVD16={sub_out['Det_SVD_Rank16']:.4f} vs NEC16={sub_out['NEC_Net_Matched']:.4f}"
            )

    return rows, {"matrix_shape": [m_dim, k_dim], "svd_rank": rank_r, "matched_extra_bytes": svd_bytes}


# ---------------------------------------------------------------------------
# Experiment B: MPAT Backward Propagation vs BCIR Exact Pareto DAG Solver (400M 20L)
# ---------------------------------------------------------------------------
def run_exp_b(w_fp32: np.ndarray, test_s: np.ndarray) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    print("\n=== STAGE 4 / EXP B: MPAT CONSERVATIVE vs BCIR EXACT PARETO DAG SOLVER ON REAL 405.055M 20L MODEL ===")
    sp400 = make_arch7d_400m_spec(threads=2, seed=42, mla_dr=0)
    eval_tok = test_s[4096 : 4096 + 16].copy()

    probe_fmts = [
        ("FP32", FMT_FP32, "FP32", None, None),
        ("FP16_RNE", FMT_FP16_RNE, "FP16", None, None),
        ("BF16_RNE", FMT_BF16_RNE, "BF16", None, None),
        ("BCIRQ8_v1", FMT_BCIRQ8, "BCIRQ8", 32, "POW2_I8"),
        ("MXFP8_E4M3", FMT_MXFP8_E4M3, "MXFP8", 32, "E8M0"),
        ("MXFP6_E3M2", FMT_MXFP6_E3M2, "MXFP6", 32, "E8M0"),
        ("MXFP4_E2M1", FMT_MXFP4_E2M1_RNE, "MXFP4", 32, "E8M0"),
    ]

    loc_errs: Dict[str, np.ndarray] = {}
    lip_gains: np.ndarray | None = None
    layer_ms: np.ndarray | None = None

    with FpModel(sp400, alloc_train_state=0) as m:
        m.copy_weights_in(w_fp32)
        for fname, fid, _, _, _ in probe_fmts:
            loc, lip, lms = m.layer_sensitivity(eval_tok, fid)
            loc_errs[fname] = loc
            if lip_gains is None:
                lip_gains = lip
                layer_ms = lms
        assert lip_gains is not None and layer_ms is not None

        # Compute exact per-layer parameter counts (matching compute_layout)
        d, L, h, ff, dc, gr = int(sp400.d), int(sp400.layers), int(sp400.heads), int(sp400.ff), int(sp400.mla_dc), int(sp400.gate_rank)
        layer_params = []
        for l in range(L):
            is_mla = (l % 4 == 3)
            common = 2 * d + 4 * d
            mix = (3 * d * d + 3 * d * dc + d) if is_mla else (4 * d * d + 2 * gr * d + 2 * h * gr)
            mlp = 3 * d * ff
            layer_params.append(common + mix + mlp)

    assert lip_gains is not None
    # Build exact 20-layer BCIR PrecisionNode DAG using conservative 1.25x rational bounds
    # Use common unit "calibrated_l2" (explicitly distinct from analytic "real" per BCIR-FP P1/P2!)
    unit = "calibrated_l2"
    SCALE = 100_000
    nodes: List[PrecisionNode] = []
    per_layer_profile: List[Dict[str, Any]] = []

    for l in range(L):
        # Preserve exact measured directional amplification >= 1.0 without downward clipping
        # (rounded UP to exact rational). Note: single-probe directional gains form an
        # empirical calibration model for planner comparison, NOT a global worst-case
        # Lipschitz proof over unseen inputs.
        raw_lip = max(1.0, float(lip_gains[l]))
        lip_frac = Fraction(int(math.ceil(raw_lip * 1000)), 1000)

        opts: List[PrecisionOption] = []
        for fname, fid, rep_name, blk, sfmt in probe_fmts:
            e_raw = float(loc_errs[fname][l])
            if fid == FMT_FP32:
                e_frac = Fraction(0)
                assurance = "exact"
            else:
                # 1.25x empirical-probe safety margin rounded UP to exact rational
                e_frac = Fraction(max(1, int(math.ceil(e_raw * 1.25 * SCALE))), SCALE)
                assurance = "bounded"
            cost_bytes = int(round(layer_params[l] * FMT_BPW[fid] / 8.0))
            rep = NumericalRepresentation(
                storage=rep_name,
                compute="FP32",
                accumulator="FP32",
                rounding="nearest",
                overflow="saturate" if fid != FMT_FP32 else "ieee",
                block_size=blk,
                scale_format=sfmt,
            )
            opts.append(
                PrecisionOption(
                    name=fname,
                    representation=rep,
                    local_error=ErrorBound(e_frac, unit),
                    cost=cost_bytes,
                    assurance=assurance,
                    evidence_id=f"400m-l{l}-{fname}-sens",
                )
            )

        # Add TWO intentionally uncertifiable distractors (MUST be rejected by BCIR proof boundary!)
        opts.append(
            PrecisionOption(
                name="MXFP4_PhiloxSR_Uncertified",
                representation=NumericalRepresentation(
                    storage="MXFP4",
                    compute="FP32",
                    accumulator="FP32",
                    rounding="stochastic",
                    overflow="saturate",
                    block_size=32,
                    scale_format="E8M0",
                    stochastic_seed=42,
                    stochastic_counter=f"400m:L{l}",
                ),
                local_error=ErrorBound(Fraction(1, SCALE), unit),
                cost=int(round(layer_params[l] * 4.25 / 8.0)),
                assurance="empirical",
                evidence_id="",
            )
        )
        opts.append(
            PrecisionOption(
                name="NEC_Net_Predicted_Uncertified",
                representation=NumericalRepresentation("MXFP4", "FP32", "FP32", block_size=32, scale_format="E8M0"),
                local_error=ErrorBound(Fraction(1, SCALE), unit),
                cost=int(round(layer_params[l] * 4.5 / 8.0)),
                assurance="predicted",
                evidence_id="",
            )
        )

        inp = () if l == 0 else (f"L{l-1}",)
        gns = () if l == 0 else (lip_frac,)
        nodes.append(PrecisionNode(name=f"L{l}", inputs=inp, gains=gns, options=tuple(opts)))
        per_layer_profile.append(
            {
                "layer": l,
                "type": "MLA" if (l % 4 == 3) else "GDN2",
                "params": layer_params[l],
                "lip_raw": round(raw_lip, 4),
                "lip_used": float(lip_frac),
                "err_fp16": round(float(loc_errs["FP16_RNE"][l]), 6),
                "err_bf16": round(float(loc_errs["BF16_RNE"][l]), 6),
                "err_mxfp8": round(float(loc_errs["MXFP8_E4M3"][l]), 6),
                "err_mxfp6": round(float(loc_errs["MXFP6_E3M2"][l]), 6),
                "err_mxfp4": round(float(loc_errs["MXFP4_E2M1"][l]), 6),
            }
        )

    # Evaluate uniform baselines' exact forward error on the same empirical-probe DAG
    def eval_uniform_forward(fmt_name: str) -> Tuple[Fraction, int]:
        fwd: Dict[str, Fraction] = {}
        tot_c = 0
        for node in nodes:
            opt = next(o for o in node.options if o.name == fmt_name)
            assert opt.local_error is not None
            fwd[node.name] = opt.local_error.amount + sum(g * fwd[u] for u, g in zip(node.inputs, node.gains))
            tot_c += opt.cost
        return fwd[f"L{L-1}"], tot_c

    unif_stats = {}
    for fname, _, _, _, _ in probe_fmts:
        ferr, fcost = eval_uniform_forward(fname)
        unif_stats[fname] = {"forward_err": float(ferr), "mib": round(fcost / (1024.0 ** 2), 2), "bytes": fcost}
        print(f"  Uniform {fname:12s}: {fcost/(1024**2):7.2f} MiB | empirical-probe DAG output bound = {float(ferr):.5f}")

    # Pick 7 tolerances spanning from FP16-class up to MXFP4-class
    e_fp16 = unif_stats["FP16_RNE"]["forward_err"]
    e_bf16 = unif_stats["BF16_RNE"]["forward_err"]
    e_mx8 = unif_stats["MXFP8_E4M3"]["forward_err"]
    e_mx6 = unif_stats["MXFP6_E3M2"]["forward_err"]
    e_mx4 = unif_stats["MXFP4_E2M1"]["forward_err"]

    tol_grid = [
        ("T1_UltraTight", e_fp16 * 1.5),
        ("T2_Tight_BF16", e_bf16 * 0.75),
        ("T3_Mid_BF16_MX8", 0.5 * (e_bf16 + e_mx8)),
        ("T4_MXFP8_Budget", e_mx8 * 1.05),
        ("T5_Mid_MX8_MX6", 0.5 * (e_mx8 + e_mx6)),
        ("T6_MXFP6_Budget", e_mx6 * 1.05),
        ("T7_Relaxed_MX4", 0.5 * (e_mx6 + e_mx4)),
    ]

    fp32_mib = unif_stats["FP32"]["mib"]
    dag_rows: List[Dict[str, Any]] = []
    for tname, tval in tol_grid:
        tau = ErrorBound(Fraction(max(1, int(math.ceil(tval * SCALE))), SCALE), unit)

        # Cheapest feasible uniform format
        feas_unifs = [(k, v["mib"], v["bytes"]) for k, v in unif_stats.items() if v["forward_err"] <= float(tau.amount)]
        best_u_name, best_u_mib, best_u_bytes = min(feas_unifs, key=lambda x: x[2])

        # 1. MPAT Conservative propagate_precision
        t_c0 = time.perf_counter()
        plan_cons = propagate_precision(nodes, {f"L{L-1}": tau})
        ms_cons = (time.perf_counter() - t_c0) * 1000.0
        for opt in plan_cons.selected.values():
            assert opt.certifiable, "Uncertifiable option admitted by propagate_precision!"

        # 2. BCIR Exact Global Minimum-Cost Pareto DAG Solver
        t_p0 = time.perf_counter()
        plan_pareto = optimize_precision_pareto(nodes, {f"L{L-1}": tau}, max_states=100_000)
        ms_pareto = (time.perf_counter() - t_p0) * 1000.0
        for opt in plan_pareto.selected.values():
            assert opt.certifiable, "Uncertifiable option admitted by optimize_precision_pareto!"
        assert plan_pareto.total_cost <= plan_cons.total_cost, "Pareto must never exceed conservative cost!"

        cons_mib = plan_cons.total_cost / (1024.0 ** 2)
        par_mib = plan_pareto.total_cost / (1024.0 ** 2)
        hist_par: Dict[str, int] = {}
        for opt in plan_pareto.selected.values():
            hist_par[opt.name] = hist_par.get(opt.name, 0) + 1

        row = {
            "budget_name": tname,
            "tau": round(float(tau.amount), 5),
            "best_uniform_fmt": best_u_name,
            "best_uniform_mib": round(best_u_mib, 2),
            "mpat_conservative_mib": round(cons_mib, 2),
            "mpat_conservative_bound": round(float(plan_cons.output_bounds[f"L{L-1}"].amount), 5),
            "bcir_pareto_mib": round(par_mib, 2),
            "bcir_pareto_bound": round(float(plan_pareto.output_bounds[f"L{L-1}"].amount), 5),
            "pareto_saving_vs_fp32_pct": round(100.0 * (1.0 - par_mib / fp32_mib), 2),
            "pareto_saving_vs_uniform_pct": round(100.0 * (1.0 - par_mib / best_u_mib), 2),
            "pareto_saving_vs_conservative_pct": round(100.0 * (1.0 - par_mib / cons_mib), 2),
            "cons_solve_ms": round(ms_cons, 3),
            "pareto_solve_ms": round(ms_pareto, 3),
            "pareto_layer_histogram": ";".join(f"{k}:{v}" for k, v in sorted(hist_par.items())),
        }
        dag_rows.append(row)
        print(
            f"  {tname:16s} (tau={row['tau']:7.4f}): Uniform({best_u_name})={best_u_mib:6.1f} MiB | "
            f"MPAT_Cons={cons_mib:6.1f} MiB | BCIR_Pareto={par_mib:6.1f} MiB "
            f"(-{row['pareto_saving_vs_conservative_pct']:4.1f}% vs Cons, -{row['pareto_saving_vs_uniform_pct']:4.1f}% vs Unif, "
            f"{ms_pareto:.1f} ms) | {row['pareto_layer_histogram']}"
        )

    return dag_rows, {
        "bound_scope": "empirical_probe_calibration",
        "lip_clipped": False,
        "scope_note": (
            "Unclipped single-probe directional amplification factors on the 405.055M calibration "
            "sequence (empirical calibration DAG for planner comparison, not a worst-case global "
            "Lipschitz certificate over unseen inputs)."
        ),
        "uniform_baselines": unif_stats,
        "per_layer_profile": per_layer_profile,
    }


# ---------------------------------------------------------------------------
# Experiment C: AEDACI Guard (Dot + Wedge) & MPAT CGD Update-Swamping Cliff
# ---------------------------------------------------------------------------
def run_exp_c() -> Dict[str, Any]:
    print("\n=== STAGE 4 / EXP C: AEDACI SAFE-BOUNDARY GUARD, COMPENSATED REDUCTIONS & CGD SWAMPING ===")
    lib = get_lib()

    # C1: Dot-product conditioning sweep (N=4096, kappa in [1, 1e8])
    dot_rows: List[Dict[str, Any]] = []
    N = 4096
    rng = np.random.default_rng(2026)
    for kappa in [1.0, 10.0, 1e2, 1e3, 1e4, 1e5, 1e6, 1e7, 1e8]:
        # Construct deterministic exact dot pair with controlled cancellation ratio sum(|a_i b_i|)/|sum(a_i b_i)| ~ kappa
        half = N // 2
        base = rng.uniform(0.5, 1.5, size=half).astype(np.float64)
        a64 = np.concatenate([base, -base])
        b64 = np.ones(N, dtype=np.float64)
        # Perturb first element slightly so exact sum ~ sum_abs / kappa
        sum_abs = float(np.sum(np.abs(a64 * b64)))
        a64[0] += sum_abs / kappa
        a = np.ascontiguousarray(a64, dtype=np.float32)
        b = np.ascontiguousarray(b64, dtype=np.float32)
        rep = DotReport()
        rc = lib.bcir_fp_dot_suite(
            a.ctypes.data_as(ct.POINTER(ct.c_float)),
            b.ctypes.data_as(ct.POINTER(ct.c_float)),
            N,
            1e3,  # AEDACI kappa threshold
            250,
            ct.byref(rep),
        )
        assert rc == 0
        exact_abs = max(1e-30, abs(rep.exact_f64))
        row = {
            "target_kappa": kappa,
            "measured_kappa": round(rep.kappa_est, 2),
            "exact_f64": rep.exact_f64,
            "rel_err_naive": rep.abs_err_naive / exact_abs,
            "rel_err_kahan": rep.abs_err_kahan / exact_abs,
            "rel_err_neumaier": rep.abs_err_neumaier / exact_abs,
            "rel_err_ozaki2": rep.abs_err_ozaki2 / exact_abs,
            "rel_err_aedaci": rep.abs_err_aedaci / exact_abs,
            "aedaci_escalated": int(rep.aedaci_escalated),
            "ns_naive": round(rep.ns_naive, 1),
            "ns_kahan": round(rep.ns_kahan, 1),
            "ns_neumaier": round(rep.ns_neumaier, 1),
            "ns_ozaki2": round(rep.ns_ozaki2, 1),
            "ns_aedaci": round(rep.ns_aedaci, 1),
            "ns_f64": round(rep.ns_f64, 1),
        }
        dot_rows.append(row)
        print(
            f"  Dot kappa={kappa:7.0e} (meas={row['measured_kappa']:9.1f}): "
            f"Naive={row['rel_err_naive']:.2e} Kahan={row['rel_err_kahan']:.2e} "
            f"Neumaier={row['rel_err_neumaier']:.2e} Ozaki2={row['rel_err_ozaki2']:.2e} "
            f"AEDACI={row['rel_err_aedaci']:.2e} (esc={row['aedaci_escalated']}) | "
            f"ns: naive={row['ns_naive']:.0f} aedaci={row['ns_aedaci']:.0f} f64={row['ns_f64']:.0f}"
        )

    # C2: AEDACI Wedge 2D Cancellation Guard Crossover (c=1e6, N=200k trials, gram_thresh=2e-3 <=> kappa>500)
    wedge_rows: List[Dict[str, Any]] = []
    for frac in [0.0, 0.005, 0.01, 0.02, 0.05, 0.10, 0.20, 0.50, 1.0]:
        wrep = WedgeReport()
        rc = lib.bcir_fp_wedge_guard_suite(200_000, frac, 1e6, 2e-3, 202612, ct.byref(wrep))
        assert rc == 0
        row = {
            "ill_cond_frac": frac,
            "n_trials": int(wrep.n_trials),
            "n_escalated": int(wrep.n_escalated),
            "escalated_pct": round(100.0 * wrep.n_escalated / wrep.n_trials, 3),
            "max_res_f32": wrep.max_res_f32,
            "max_res_f64": wrep.max_res_f64,
            "max_res_aedaci": wrep.max_res_aedaci,
            "ns_per_op_f32": round(wrep.ns_per_op_f32, 3),
            "ns_per_op_f64": round(wrep.ns_per_op_f64, 3),
            "ns_per_op_aedaci": round(wrep.ns_per_op_aedaci, 3),
            "aedaci_vs_f64_speedup": round(wrep.ns_per_op_f64 / max(1e-9, wrep.ns_per_op_aedaci), 3),
        }
        wedge_rows.append(row)
        print(
            f"  Wedge ill={100*frac:5.1f}% (esc={row['escalated_pct']:5.2f}%): "
            f"max_res F32={row['max_res_f32']:.2e} AEDACI={row['max_res_aedaci']:.2e} F64={row['max_res_f64']:.2e} | "
            f"ns/op: F32={row['ns_per_op_f32']:.2f} AEDACI={row['ns_per_op_aedaci']:.2f} F64={row['ns_per_op_f64']:.2f} "
            f"(speedup vs F64={row['aedaci_vs_f64_speedup']:.2f}x)"
        )

    # Exact BCIR rational cancellation & AEDACI guard witness
    c_val = Fraction(10 ** 6)
    diag_ill = detect_interval_cancellation(
        RationalInterval(c_val, c_val + Fraction(1, 1000)),
        RationalInterval(c_val - Fraction(1, 1000), c_val + Fraction(1, 500)),
    )
    prim_opt = PrecisionOption(
        name="wedge_fp32",
        representation=NumericalRepresentation("FP32", "FP32", "FP32", overflow="ieee"),
        local_error=ErrorBound(Fraction(1, 100), "residual"),
        cost=1,
        assurance="empirical",
        evidence_id="",
    )
    fb_opt = PrecisionOption(
        name="wedge_fp64",
        representation=NumericalRepresentation("FP64", "FP64", "FP64", overflow="ieee"),
        local_error=ErrorBound(Fraction(1, 10 ** 12), "residual"),
        cost=4,
        assurance="bounded",
        evidence_id="ieee-f64-2x2-det",
    )
    guard_contract = FallbackGuardContract(
        name="aedaci_wedge_2x2",
        primary=prim_opt,
        fallback=fb_opt,
        condition_threshold=Fraction(500),
        boundary="wedge_solve_boundary",
        residual_threshold=ErrorBound(Fraction(1, 10 ** 9), "residual"),
    )
    # Also confirm forbidden async hot-patch is rejected
    async_rejected = False
    try:
        FallbackGuardContract(
            name="bad_async",
            primary=prim_opt,
            fallback=fb_opt,
            condition_threshold=Fraction(500),
            boundary="async",
            residual_threshold=ErrorBound(Fraction(1, 10 ** 9), "residual"),
        )
    except PrecisionContractError:
        async_rejected = True
    assert async_rejected

    # C3: MPAT CGD update-swamping cliff (10,000 steps)
    cgd_rows: List[Dict[str, Any]] = []
    for ratio in [1e-6, 3e-6, 1e-5, 3e-5, 1e-4, 3e-4, 1e-3, 3e-3, 1e-2, 1e-1]:
        crep = CgdReport()
        rc = lib.bcir_fp_cgd_swamping_suite(1.0, ratio, 10_000, 42, ct.byref(crep))
        assert rc == 0
        row = {
            "step_ratio": ratio,
            "exact_final": round(crep.exact_final, 6),
            "f32_err": crep.f32_err,
            "f32_kahan_err": crep.f32_kahan_err,
            "bf16_rne_err": crep.bf16_rne_err,
            "bf16_kahan_err": crep.bf16_kahan_err,
            "bf16_sr_err": crep.bf16_sr_err,
            "bf16_rne_stalled_pct": round(100.0 * crep.bf16_rne_stalled_frac, 2),
            "bf16_sr_stalled_pct": round(100.0 * crep.bf16_sr_stalled_frac, 2),
        }
        cgd_rows.append(row)
        print(
            f"  CGD step_ratio={ratio:7.0e}: exact={row['exact_final']:.4f} | "
            f"err: F32={row['f32_err']:.2e} F32+Kahan={row['f32_kahan_err']:.2e} | "
            f"BF16-RNE={row['bf16_rne_err']:.2e} (stall={row['bf16_rne_stalled_pct']:5.1f}%) | "
            f"BF16+Kahan={row['bf16_kahan_err']:.2e} | BF16+SR={row['bf16_sr_err']:.2e}"
        )

    return {
        "dot_conditioning_sweep": dot_rows,
        "wedge_guard_crossover": wedge_rows,
        "cgd_swamping_cliff": cgd_rows,
        "bcir_rational_witness": {
            "interval_overlaps": diag_ill.overlaps,
            "zero_in_diff": diag_ill.zero_in_diff,
            "guard_effective_bound": str(guard_contract.effective_bound().amount),
            "async_hot_patch_rejected": async_rejected,
        },
    }


# ---------------------------------------------------------------------------
# Experiment D: Offline Verifier-Gated Policy Selector across ALL 170 400M matrices
# ---------------------------------------------------------------------------
def run_exp_d(w_fp32: np.ndarray, mats: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    print("\n=== STAGE 4 / EXP D: OFFLINE VERIFIER-GATED POLICY SELECTOR (170 REAL 400M MATRICES) ===")
    cand_fmts = [
        ("BF16_RNE", FMT_BF16_RNE),
        ("BCIRQ8_v1", FMT_BCIRQ8),
        ("MXFP8_E4M3", FMT_MXFP8_E4M3),
        ("MXFP6_E3M2", FMT_MXFP6_E3M2),
        ("MXFP4_E2M1", FMT_MXFP4_E2M1_RNE),
    ]
    # Extract deterministic matrix features (fast strided statistics) and TRUE FULL-MATRIX C-quantizer
    # rel_l2_err preserving original contiguous 32-element OCP MX block alignment for every matrix!
    layer_mats = [mt for mt in mats if 0 <= mt["layer"] < 20]
    feats: List[np.ndarray] = []
    true_errs: Dict[str, List[float]] = {fn: [] for fn, _ in cand_fmts}
    meta_list: List[Dict[str, Any]] = []
    fid_by_name: Dict[str, int] = {"FP32": FMT_FP32, **{fn: fid for fn, fid in cand_fmts}}

    def _extract_matrix_features(full_sl: np.ndarray, role: str) -> np.ndarray:
        n_el_f = int(full_sl.size)
        # Strided subsample ONLY for O(ms) ML feature extraction (never for quantization truth or verifier!)
        stride = max(1, n_el_f // 65536)
        samp = full_sl[::stride]
        s64 = samp.astype(np.float64)
        rms = float(np.sqrt(np.mean(s64 * s64) + 1e-18))
        max_abs = float(np.max(np.abs(s64)))
        outlier_ratio = max_abs / max(1e-12, rms)
        m4 = float(np.mean((s64 - np.mean(s64)) ** 4))
        v2 = float(np.var(s64) + 1e-18)
        kurt = m4 / (v2 * v2)
        return np.array(
            [
                1.0,
                1.0 if role == "mlp" else 0.0,
                1.0 if role == "gdn" else 0.0,
                1.0 if role == "mla" else 0.0,
                math.log10(max(1, n_el_f)),
                math.log10(max(1e-12, rms)),
                outlier_ratio,
                math.log10(max(1.0, kurt)),
            ],
            dtype=np.float64,
        )

    for idx, mt in enumerate(layer_mats):
        n_el = mt["rows"] * mt["cols"]
        full_sl = np.ascontiguousarray(w_fp32[mt["off"] : mt["off"] + n_el], dtype=np.float32)
        feats.append(_extract_matrix_features(full_sl, mt["role"]))
        meta_list.append(
            {"layer": mt["layer"], "name": mt["name"], "role": mt["role"], "n_elems": n_el, "off": mt["off"]}
        )
        for fn, fid in cand_fmts:
            _, qst = quantize_np(full_sl, fid, stream=1000 + idx)
            true_errs[fn].append(float(qst["rel_l2_err"]))

    X_all = np.vstack(feats)
    tr_mask = np.array([m["layer"] % 2 == 0 for m in meta_list])
    te_mask = ~tr_mask

    # Fit closed-form standardized Ridge regression on even layers to predict log10(rel_l2_err) per format
    lam = 1.0
    models: Dict[str, np.ndarray] = {}
    t_fit0 = time.perf_counter()
    X_tr_raw = X_all[tr_mask]
    X_te_raw = X_all[te_mask]
    mu = np.mean(X_tr_raw[:, 1:], axis=0)
    sd = np.std(X_tr_raw[:, 1:], axis=0) + 1e-6
    X_tr = np.hstack([X_tr_raw[:, :1], (X_tr_raw[:, 1:] - mu) / sd])
    X_te = np.hstack([X_te_raw[:, :1], (X_te_raw[:, 1:] - mu) / sd])
    reg = np.diag([0.0] + [lam] * (X_tr.shape[1] - 1))
    A = X_tr.T @ X_tr + reg
    for fn, _ in cand_fmts:
        y_tr = np.log10(np.maximum(1e-9, np.array(true_errs[fn])[tr_mask]))
        models[fn] = np.linalg.solve(A, X_tr.T @ y_tr)
    fit_ms = (time.perf_counter() - t_fit0) * 1000.0

    # Evaluate on held-out odd layers across 3 target relative-error tolerances
    te_meta = [m for m, flag in zip(meta_list, te_mask) if flag]
    te_true = {fn: np.array(true_errs[fn])[te_mask] for fn, _ in cand_fmts}
    te_pred = {fn: 10.0 ** np.clip(X_te @ models[fn], -12.0, 6.0) for fn, _ in cand_fmts}

    all_opts = [("FP32", 32.0)] + [(fn, FMT_BPW[fid]) for fn, fid in cand_fmts]
    all_opts_sorted = sorted(all_opts, key=lambda x: x[1])  # cheapest bpw first

    # Build OOD outlier-injected FULL CONTIGUOUS held-out matrices (15% of matrices carry a 1% 12x outlier channel)
    # AND re-extract + standardize the selector's input features on each modified matrix so predictions reflect
    # a live selector invocation on the OOD weights (never stale clean-matrix features!).
    rng_ood = np.random.default_rng(20261202)
    te_indices = [i for i, flag in enumerate(te_mask) if flag]
    ood_spike_set = set(rng_ood.choice(len(te_indices), size=max(1, int(0.15 * len(te_indices))), replace=False).tolist())
    te_true_ood = {fn: te_true[fn].copy() for fn, _ in cand_fmts}
    X_te_ood_raw = X_te_raw.copy()
    for local_i in ood_spike_set:
        mt = layer_mats[te_indices[local_i]]
        n_el = mt["rows"] * mt["cols"]
        full_ood = np.ascontiguousarray(w_fp32[mt["off"] : mt["off"] + n_el], dtype=np.float32).copy()
        full_ood[::100] *= 12.0  # 1% outlier channel spike on the FULL contiguous matrix
        X_te_ood_raw[local_i] = _extract_matrix_features(full_ood, mt["role"])
        for fn, fid in cand_fmts:
            _, qst = quantize_np(full_ood, fid, stream=5000 + local_i)
            te_true_ood[fn][local_i] = float(qst["rel_l2_err"])
    X_te_ood = np.hstack([X_te_ood_raw[:, :1], (X_te_ood_raw[:, 1:] - mu) / sd])
    te_pred_ood = {fn: 10.0 ** np.clip(X_te_ood @ models[fn], -12.0, 6.0) for fn, _ in cand_fmts}

    # Compute exact empirical median thresholds across held-out full matrices for informative boundary tests
    med_mx8 = float(np.median(te_true["MXFP8_E4M3"]))
    med_mx6 = float(np.median(te_true["MXFP6_E3M2"]))
    scenarios = [
        ("Tight_MX8_Boundary", round(med_mx8 * 1.002, 5), te_true, te_pred, False),
        ("Mid_MX6_Boundary", round(med_mx6 * 1.002, 5), te_true, te_pred, False),
        ("OOD_Outlier12x_Stress", 0.030, te_true_ood, te_pred_ood, True),
    ]

    sel_rows: List[Dict[str, Any]] = []
    for sc_name, tau_rel, truth_map, pred_map, is_ood in scenarios:
        tot_elems = sum(m["n_elems"] for m in te_meta)
        # 1. Uniform Safe (cheapest single format meeting tau_rel on 100% of full held-out matrices)
        unif_fmt, unif_bpw = "FP32", 32.0
        for fn, bpw in all_opts_sorted:
            if fn == "FP32" or float(np.max(truth_map[fn])) <= tau_rel:
                unif_fmt, unif_bpw = fn, bpw
                break
        unif_mib = (tot_elems * unif_bpw / 8.0) / (1024.0 ** 2)

        # 2. Unverified ML Selector vs 3. BCIR Verifier-Gated Selector vs 4. Oracle
        unver_bytes = 0.0
        unver_viol = 0
        gated_bytes = 0.0
        gated_vetoes = 0
        gated_viol = 0
        oracle_bytes = 0.0

        t_inf0 = time.perf_counter()
        chosen_gated_fmts: List[str] = []
        for i, m in enumerate(te_meta):
            ne = m["n_elems"]
            # Oracle cheapest truly valid format on the full matrix
            ora_fn, ora_bpw = "FP32", 32.0
            for fn, bpw in all_opts_sorted:
                err_i = 0.0 if fn == "FP32" else float(truth_map[fn][i])
                if err_i <= tau_rel:
                    ora_fn, ora_bpw = fn, bpw
                    break
            oracle_bytes += ne * ora_bpw / 8.0

            # ML Selector proposal (cheapest predicted valid format)
            prop_fn, prop_bpw = "FP32", 32.0
            for fn, bpw in all_opts_sorted:
                pred_i = 0.0 if fn == "FP32" else float(pred_map[fn][i])
                if pred_i <= tau_rel:
                    prop_fn, prop_bpw = fn, bpw
                    break
            true_prop_err = 0.0 if prop_fn == "FP32" else float(truth_map[prop_fn][i])
            unver_bytes += ne * prop_bpw / 8.0
            if true_prop_err > tau_rel:
                unver_viol += 1

            # BCIR Verifier Gate: verify full-matrix bound; veto & fall back to cheapest certified if violated!
            if true_prop_err <= tau_rel:
                gated_bytes += ne * prop_bpw / 8.0
                chosen_gated_fmts.append(prop_fn)
            else:
                gated_vetoes += 1
                gated_bytes += ne * ora_bpw / 8.0
                chosen_gated_fmts.append(ora_fn)
        inf_ms = (time.perf_counter() - t_inf0) * 1000.0

        # Independent post-gate full-matrix verification against the actual deployed contiguous weight tensor!
        for i, m in enumerate(te_meta):
            ch_fn = chosen_gated_fmts[i]
            if ch_fn == "FP32":
                continue
            full_mat = np.ascontiguousarray(w_fp32[m["off"] : m["off"] + m["n_elems"]], dtype=np.float32)
            if is_ood and i in ood_spike_set:
                full_mat = full_mat.copy()
                full_mat[::100] *= 12.0
            _, vqst = quantize_np(full_mat, fid_by_name[ch_fn], stream=9000 + i)
            if float(vqst["rel_l2_err"]) > tau_rel:
                gated_viol += 1

        unver_mib = unver_bytes / (1024.0 ** 2)
        gated_mib = gated_bytes / (1024.0 ** 2)
        ora_mib = oracle_bytes / (1024.0 ** 2)
        n_te = len(te_meta)
        row = {
            "scenario": sc_name,
            "tau_rel_l2": tau_rel,
            "heldout_matrices": n_te,
            "uniform_safe_fmt": unif_fmt,
            "uniform_safe_mib": round(unif_mib, 2),
            "unverified_ml_mib": round(unver_mib, 2),
            "unverified_ml_violations": unver_viol,
            "unverified_ml_violation_pct": round(100.0 * unver_viol / n_te, 2),
            "verifier_gated_mib": round(gated_mib, 2),
            "verifier_gated_vetoes": gated_vetoes,
            "verifier_gated_violations": gated_viol,
            "oracle_min_mib": round(ora_mib, 2),
            "gated_saving_vs_uniform_pct": round(100.0 * (1.0 - gated_mib / unif_mib), 2),
            "selector_infer_ms": round(inf_ms, 3),
        }
        sel_rows.append(row)
        print(
            f"  {sc_name:22s} (tau={tau_rel:.4f}): Uniform({unif_fmt})={unif_mib:6.1f} MiB | "
            f"Unverified_ML={unver_mib:6.1f} MiB (VIOLATIONS={unver_viol}/{n_te}={row['unverified_ml_violation_pct']:.1f}%!) | "
            f"BCIR_Gated={gated_mib:6.1f} MiB (vetoes={gated_vetoes}, VIOLATIONS={gated_viol}, {row['gated_saving_vs_uniform_pct']:+.1f}% vs Unif) | "
            f"Oracle={ora_mib:6.1f} MiB"
        )

    return sel_rows, {
        "total_layer_matrices": len(layer_mats),
        "train_matrices": int(np.sum(tr_mask)),
        "heldout_matrices": len(te_meta),
        "ridge_fit_ms": round(fit_ms, 3),
        "full_matrix_verification": True,
        "ood_features_recomputed": True,
    }


def main() -> None:
    t0 = time.perf_counter()
    if not CKPT_400M_PATH.exists():
        raise FileNotFoundError(f"Missing live-trained 400M checkpoint {CKPT_400M_PATH}; run Stage 2 first.")

    test_s = load_wikitext_bytes("test")
    sp400 = make_arch7d_400m_spec(threads=2, seed=42, mla_dr=0)
    w_fp32 = np.load(CKPT_400M_PATH)
    mats = enumerate_400m_matrices(sp400)

    exp_a_rows, exp_a_meta = run_exp_a(w_fp32, mats, test_s)
    exp_b_rows, exp_b_meta = run_exp_b(w_fp32, test_s)
    exp_c_data = run_exp_c()
    exp_d_rows, exp_d_meta = run_exp_d(w_fp32, mats)

    write_csv(RESULTS_DIR / "stage4_expA_necnet_ood.csv", exp_a_rows, list(exp_a_rows[0].keys()))
    write_csv(RESULTS_DIR / "stage4_expB_400m_pareto_dag.csv", exp_b_rows, list(exp_b_rows[0].keys()))
    write_csv(RESULTS_DIR / "stage4_expC1_dot_conditioning.csv", exp_c_data["dot_conditioning_sweep"], list(exp_c_data["dot_conditioning_sweep"][0].keys()))
    write_csv(RESULTS_DIR / "stage4_expC2_wedge_aedaci.csv", exp_c_data["wedge_guard_crossover"], list(exp_c_data["wedge_guard_crossover"][0].keys()))
    write_csv(RESULTS_DIR / "stage4_expC3_cgd_swamping.csv", exp_c_data["cgd_swamping_cliff"], list(exp_c_data["cgd_swamping_cliff"][0].keys()))
    write_csv(RESULTS_DIR / "stage4_expD_verifier_gated_selector.csv", exp_d_rows, list(exp_d_rows[0].keys()))

    write_json(
        RESULTS_DIR / "stage4_bcir_fp_mpat_aedaci.json",
        {
            "stage": "stage4_bcir_fp_mpat_aedaci",
            "provenance": host_provenance(),
            "exp_a": {"meta": exp_a_meta, "rows": exp_a_rows},
            "exp_b": {"meta": exp_b_meta, "rows": exp_b_rows},
            "exp_c": exp_c_data,
            "exp_d": {"meta": exp_d_meta, "rows": exp_d_rows},
            "peak_rss_mib": round(peak_rss_mib(), 2),
            "wall_s": round(time.perf_counter() - t0, 2),
        },
    )
    print(f"\nStage 4 COMPLETE in {time.perf_counter() - t0:.1f}s (peak_rss={peak_rss_mib():.1f} MiB)")


if __name__ == "__main__":
    main()
