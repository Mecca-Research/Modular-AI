#!/usr/bin/env python3
"""Stage 3 — Geometric Growth Models G2, G3, G4:
  G2: Matched-Budget Sparse Architecture Comparison across 5 Topologies
      (apollonian_det, apollonian_rand, expander, preferential_attachment,
      local_strided; exact V=43, E=123, 3 seeds) on:
        (a) Real GPT-Data byte-level causal sparse-graph Transformer LM
        (b) 2-Layer long-range multi-hop associative recall
  G3: Adaptive Growth During Training (Fixed_Small, Fixed_Large,
      Selective_Apollonian_FaceSplit [zero-init], Net2Net_Widen, RigL_Rewire;
      3 seeds) on strict train/val/held-out-test split of real GPT Data,
      scored with BCIR's score_growth_candidate S(g).
  G4: Dual-Graph (G_s, G_f) + Exact Vietoris-Rips Persistent Homology (H_0, H_1,
      persistence entropy), Effective Rank & Gromov delta-hyperbolicity across
      saved training checkpoints WITH shuffled-activation null controls.
"""
from __future__ import annotations

import math
import time
from fractions import Fraction
from typing import Any, Dict, List, Tuple

import numpy as np

from common_g5_geo import (
    RESULTS_DIR,
    get_host_provenance,
    load_gpt_data_corpus_bytes,
    save_json,
)

from bcir.kbcir.geometric_growth import (
    GeometricGraph,
    GrowthEvent,
    compute_vietoris_rips_persistence,
    effective_rank_from_singular_values,
    generate_apollonian_graph,
    generate_matched_budget_dag,
    generate_random_apollonian_graph,
    gromov_delta_hyperbolicity,
    score_growth_candidate,
)


def _softmax(x: np.ndarray, axis: int = -1) -> np.ndarray:
    xm = x - np.max(x, axis=axis, keepdims=True)
    e = np.exp(xm)
    return e / np.sum(e, axis=axis, keepdims=True)


def _adamw_step(
    params: Dict[str, np.ndarray],
    grads: Dict[str, np.ndarray],
    m: Dict[str, np.ndarray],
    v: Dict[str, np.ndarray],
    t: int,
    lr: float,
    wd: float = 1e-2,
    b1: float = 0.9,
    b2: float = 0.999,
    eps: float = 1e-8,
) -> None:
    bc1 = 1.0 - b1**t
    bc2 = 1.0 - b2**t
    for k, p in params.items():
        g = grads[k]
        # Global-safe clip per tensor
        gn = float(np.linalg.norm(g))
        if gn > 5.0:
            g = g * (5.0 / gn)
        m[k] = b1 * m[k] + (1.0 - b1) * g
        v[k] = b2 * v[k] + (1.0 - b2) * (g * g)
        mh = m[k] / bc1
        vh = v[k] / bc2
        p -= lr * (mh / (np.sqrt(vh) + eps) + wd * p)


def _build_g2_graphs(seed: int) -> List[GeometricGraph]:
    """All 5 topologies at exact matched V=43, E=123 (Apollonian t=4)."""
    return [
        generate_apollonian_graph(4),
        generate_random_apollonian_graph(43, seed=seed),
        generate_matched_budget_dag("expander", 43, 123, seed=seed),
        generate_matched_budget_dag("preferential_attachment", 43, 123, seed=seed),
        generate_matched_budget_dag("local_strided", 43, 123, seed=seed),
    ]


def _graph_to_causal_mask(g: GeometricGraph) -> np.ndarray:
    """Boolean causal attention mask M[q, k] = True iff q == k or (k, q) in E(g) (with k < q)."""
    n = g.num_nodes
    mask = np.eye(n, dtype=bool)
    for u, v in g.edges:
        # u < v guaranteed -> query v attends to earlier key u
        mask[v, u] = True
    return mask


def _train_sparse_attn_lm_one(
    mask: np.ndarray,
    train_bytes: np.ndarray,
    val_bytes: np.ndarray,
    test_bytes: np.ndarray,
    seed: int,
    steps: int = 160,
    batch_size: int = 16,
    d: int = 40,
    n_layers: int = 1,
    vocab: int = 256,
) -> Dict[str, Any]:
    """Exact analytic-backprop sparse-graph causal attention LM (NumPy FP32, exact AdamW)."""
    T = mask.shape[0]
    rng = np.random.default_rng(seed)
    scale = 1.0 / math.sqrt(d)
    params: Dict[str, np.ndarray] = {
        "E": (rng.normal(0.0, 0.2, size=(vocab, d))).astype(np.float32),
        "P": (rng.normal(0.0, 0.05, size=(T, d))).astype(np.float32),
        "W_head": (rng.normal(0.0, scale, size=(d, vocab))).astype(np.float32),
        "b_head": np.zeros(vocab, dtype=np.float32),
    }
    for L in range(n_layers):
        params[f"Wq{L}"] = (rng.normal(0.0, scale, size=(d, d))).astype(np.float32)
        params[f"Wk{L}"] = (rng.normal(0.0, scale, size=(d, d))).astype(np.float32)
        params[f"Wv{L}"] = (rng.normal(0.0, scale, size=(d, d))).astype(np.float32)
        params[f"Wo{L}"] = (rng.normal(0.0, scale * 0.5, size=(d, d))).astype(np.float32)
        params[f"W1_{L}"] = (rng.normal(0.0, scale, size=(d, d * 2))).astype(np.float32)
        params[f"W2_{L}"] = (rng.normal(0.0, scale * 0.5, size=(d * 2, d))).astype(np.float32)

    m_opt = {k: np.zeros_like(v) for k, v in params.items()}
    v_opt = {k: np.zeros_like(v) for k, v in params.items()}
    inv_sqrt_d = np.float32(1.0 / math.sqrt(d))
    neg_inf = np.float32(-1e9)
    mask_bias = np.where(mask, np.float32(0.0), neg_inf)

    def _forward_and_loss(
        x_tok: np.ndarray, y_tok: np.ndarray, need_grad: bool
    ) -> Tuple[float, float, Dict[str, np.ndarray]]:
        B = x_tok.shape[0]
        h = params["E"][x_tok] + params["P"][None, :, :]  # (B, T, d)
        caches = []
        for L in range(n_layers):
            h_in = h
            Q = h_in @ params[f"Wq{L}"]
            K = h_in @ params[f"Wk{L}"]
            V = h_in @ params[f"Wv{L}"]
            scores = (Q @ K.transpose(0, 2, 1)) * inv_sqrt_d + mask_bias[None, :, :]
            A = _softmax(scores, axis=-1)
            ctx = A @ V
            h1 = h_in + ctx @ params[f"Wo{L}"]
            z1 = h1 @ params[f"W1_{L}"]
            u1 = np.maximum(z1, 0.0)
            h = h1 + u1 @ params[f"W2_{L}"]
            caches.append((h_in, Q, K, V, A, ctx, h1, z1, u1))

        logits = h @ params["W_head"] + params["b_head"]  # (B, T, V)
        probs = _softmax(logits, axis=-1)
        b_idx = np.arange(B)[:, None]
        t_idx = np.arange(T)[None, :]
        p_true = np.clip(probs[b_idx, t_idx, y_tok], 1e-12, 1.0)
        ce = float(-np.mean(np.log(p_true)))
        acc = float(np.mean(np.argmax(logits, axis=-1) == y_tok))
        if not need_grad:
            return ce, acc, {}

        grads: Dict[str, np.ndarray] = {k: np.zeros_like(v) for k, v in params.items()}
        dlogits = probs.copy()
        dlogits[b_idx, t_idx, y_tok] -= 1.0
        dlogits /= float(B * T)

        h_flat = h.reshape(B * T, d)
        dl_flat = dlogits.reshape(B * T, vocab)
        grads["W_head"] = h_flat.T @ dl_flat
        grads["b_head"] = np.sum(dl_flat, axis=0)
        dh = (dl_flat @ params["W_head"].T).reshape(B, T, d)

        for L in range(n_layers - 1, -1, -1):
            h_in, Q, K, V, A, ctx, h1, z1, u1 = caches[L]
            u1_f = u1.reshape(B * T, d * 2)
            dh_f = dh.reshape(B * T, d)
            grads[f"W2_{L}"] = u1_f.T @ dh_f
            du1 = (dh_f @ params[f"W2_{L}"].T).reshape(B, T, d * 2)
            dz1 = du1 * (z1 > 0.0)
            h1_f = h1.reshape(B * T, d)
            grads[f"W1_{L}"] = h1_f.T @ dz1.reshape(B * T, d * 2)
            dh1 = dh + (dz1.reshape(B * T, d * 2) @ params[f"W1_{L}"].T).reshape(B, T, d)

            ctx_f = ctx.reshape(B * T, d)
            dh1_f = dh1.reshape(B * T, d)
            grads[f"Wo{L}"] = ctx_f.T @ dh1_f
            dctx = (dh1_f @ params[f"Wo{L}"].T).reshape(B, T, d)

            dA = dctx @ V.transpose(0, 2, 1)
            dV = A.transpose(0, 2, 1) @ dctx
            dot_AdA = np.sum(A * dA, axis=-1, keepdims=True)
            dscores = A * (dA - dot_AdA) * inv_sqrt_d
            dscores = np.where(mask[None, :, :], dscores, np.float32(0.0))

            dQ = dscores @ K
            dK = dscores.transpose(0, 2, 1) @ Q

            hin_f = h_in.reshape(B * T, d)
            grads[f"Wq{L}"] = hin_f.T @ dQ.reshape(B * T, d)
            grads[f"Wk{L}"] = hin_f.T @ dK.reshape(B * T, d)
            grads[f"Wv{L}"] = hin_f.T @ dV.reshape(B * T, d)

            dh = (
                dh1
                + (dQ.reshape(B * T, d) @ params[f"Wq{L}"].T).reshape(B, T, d)
                + (dK.reshape(B * T, d) @ params[f"Wk{L}"].T).reshape(B, T, d)
                + (dV.reshape(B * T, d) @ params[f"Wv{L}"].T).reshape(B, T, d)
            )

        grads["P"] = np.sum(dh, axis=0)
        oh = np.zeros((B * T, vocab), dtype=np.float32)
        oh[np.arange(B * T), x_tok.ravel()] = 1.0
        grads["E"] = oh.T @ dh.reshape(B * T, d)
        return ce, acc, grads

    def _sample_batch(buf: np.ndarray, bsz: int, r: np.random.Generator) -> Tuple[np.ndarray, np.ndarray]:
        starts = r.integers(0, len(buf) - T - 2, size=bsz)
        idx = starts[:, None] + np.arange(T)[None, :]
        return buf[idx], buf[idx + 1]

    t0 = time.perf_counter()
    tr_rng = np.random.default_rng(seed + 1000)
    for st in range(1, steps + 1):
        xb, yb = _sample_batch(train_bytes, batch_size, tr_rng)
        lr = 4e-3 * 0.5 * (1.0 + math.cos(math.pi * st / steps)) + 4e-4
        _, _, grads = _forward_and_loss(xb, yb, need_grad=True)
        _adamw_step(params, grads, m_opt, v_opt, st, lr=lr, wd=1e-3)
    wall_ms = (time.perf_counter() - t0) * 1000.0

    ev_rng_v = np.random.default_rng(99901)
    xv, yv = _sample_batch(val_bytes, 64, ev_rng_v)
    val_ce, val_acc, _ = _forward_and_loss(xv, yv, need_grad=False)

    ev_rng_t = np.random.default_rng(99902)
    xt, yt = _sample_batch(test_bytes, 64, ev_rng_t)
    test_ce, test_acc, _ = _forward_and_loss(xt, yt, need_grad=False)

    n_params = int(sum(p.size for p in params.values()))
    return {
        "n_params": n_params,
        "active_edges": int(np.sum(mask)),
        "val_ce": val_ce,
        "test_ce": test_ce,
        "test_bpb": test_ce / math.log(2.0),
        "test_acc": test_acc,
        "wall_ms": round(wall_ms, 2),
    }


def _train_long_range_recall_one(
    mask: np.ndarray,
    seed: int,
    steps: int = 180,
    batch_size: int = 24,
    d: int = 32,
    n_keys: int = 6,
    n_vals: int = 8,
) -> Dict[str, Any]:
    """2-layer sparse-graph causal attention on long-range associative key-value recall (T=43).
    4 key-value pairs sit at positions 0..7; distractors at 8..36; 6 long-range queries at 37..42."""
    T = mask.shape[0]
    vocab = 24  # 0..5 keys, 6..13 values, 14..23 distractors
    rng = np.random.default_rng(seed)

    def _make_batch(bsz: int, r: np.random.Generator) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        X = np.full((bsz, T), 14, dtype=np.int64)
        Y = np.full((bsz, T), -1, dtype=np.int64)
        q_mask = np.zeros((bsz, T), dtype=bool)
        for b in range(bsz):
            keys = r.permutation(n_keys)[:4]
            vals = r.integers(0, n_vals, size=4)
            kv = {}
            for i in range(4):
                X[b, 2 * i] = int(keys[i])
                X[b, 2 * i + 1] = int(6 + vals[i])
                kv[int(keys[i])] = int(6 + vals[i])
            X[b, 8:37] = r.integers(14, 24, size=29)
            q_keys = r.choice(keys, size=6, replace=True)
            for j in range(6):
                pos = 37 + j
                X[b, pos] = int(q_keys[j])
                Y[b, pos] = kv[int(q_keys[j])]
                q_mask[b, pos] = True
        return X, Y, q_mask

    scale = 1.0 / math.sqrt(d)
    params: Dict[str, np.ndarray] = {
        "E": (rng.normal(0.0, 0.25, size=(vocab, d))).astype(np.float32),
        "P": (rng.normal(0.0, 0.1, size=(T, d))).astype(np.float32),
        "W_head": (rng.normal(0.0, scale, size=(d, vocab))).astype(np.float32),
        "b_head": np.zeros(vocab, dtype=np.float32),
    }
    for L in range(2):
        params[f"Wq{L}"] = (rng.normal(0.0, scale, size=(d, d))).astype(np.float32)
        params[f"Wk{L}"] = (rng.normal(0.0, scale, size=(d, d))).astype(np.float32)
        params[f"Wv{L}"] = (rng.normal(0.0, scale, size=(d, d))).astype(np.float32)
        params[f"Wo{L}"] = (rng.normal(0.0, scale * 0.5, size=(d, d))).astype(np.float32)

    m_opt = {k: np.zeros_like(v) for k, v in params.items()}
    v_opt = {k: np.zeros_like(v) for k, v in params.items()}
    inv_sqrt_d = np.float32(1.0 / math.sqrt(d))
    mask_bias = np.where(mask, np.float32(0.0), np.float32(-1e9))

    def _run(X: np.ndarray, Y: np.ndarray, qm: np.ndarray, need_grad: bool) -> Tuple[float, float, Dict[str, np.ndarray]]:
        B = X.shape[0]
        h = params["E"][X] + params["P"][None, :, :]
        caches = []
        for L in range(2):
            h_in = h
            Q = h_in @ params[f"Wq{L}"]
            K = h_in @ params[f"Wk{L}"]
            V = h_in @ params[f"Wv{L}"]
            scores = (Q @ K.transpose(0, 2, 1)) * inv_sqrt_d + mask_bias[None, :, :]
            A = _softmax(scores, axis=-1)
            ctx = A @ V
            h = h_in + ctx @ params[f"Wo{L}"]
            caches.append((h_in, Q, K, V, A, ctx))

        logits = h @ params["W_head"] + params["b_head"]
        probs = _softmax(logits, axis=-1)
        bq, tq = np.where(qm)
        y_true = Y[bq, tq]
        p_true = np.clip(probs[bq, tq, y_true], 1e-12, 1.0)
        ce = float(-np.mean(np.log(p_true)))
        acc = float(np.mean(np.argmax(logits[bq, tq], axis=-1) == y_true))
        if not need_grad:
            return ce, acc, {}

        grads = {k: np.zeros_like(v) for k, v in params.items()}
        dlogits = np.zeros_like(logits)
        dlogits[bq, tq] = probs[bq, tq]
        dlogits[bq, tq, y_true] -= 1.0
        dlogits /= float(len(bq))

        hf = h.reshape(B * T, d)
        dlf = dlogits.reshape(B * T, vocab)
        grads["W_head"] = hf.T @ dlf
        grads["b_head"] = np.sum(dlf, axis=0)
        dh = (dlf @ params["W_head"].T).reshape(B, T, d)

        for L in (1, 0):
            h_in, Q, K, V, A, ctx = caches[L]
            grads[f"Wo{L}"] = ctx.reshape(B * T, d).T @ dh.reshape(B * T, d)
            dctx = (dh.reshape(B * T, d) @ params[f"Wo{L}"].T).reshape(B, T, d)
            dA = dctx @ V.transpose(0, 2, 1)
            dV = A.transpose(0, 2, 1) @ dctx
            dot_AdA = np.sum(A * dA, axis=-1, keepdims=True)
            dscores = A * (dA - dot_AdA) * inv_sqrt_d
            dscores = np.where(mask[None, :, :], dscores, np.float32(0.0))
            dQ = dscores @ K
            dK = dscores.transpose(0, 2, 1) @ Q
            hif = h_in.reshape(B * T, d)
            grads[f"Wq{L}"] = hif.T @ dQ.reshape(B * T, d)
            grads[f"Wk{L}"] = hif.T @ dK.reshape(B * T, d)
            grads[f"Wv{L}"] = hif.T @ dV.reshape(B * T, d)
            dh = (
                dh
                + (dQ.reshape(B * T, d) @ params[f"Wq{L}"].T).reshape(B, T, d)
                + (dK.reshape(B * T, d) @ params[f"Wk{L}"].T).reshape(B, T, d)
                + (dV.reshape(B * T, d) @ params[f"Wv{L}"].T).reshape(B, T, d)
            )

        grads["P"] = np.sum(dh, axis=0)
        oh = np.zeros((B * T, vocab), dtype=np.float32)
        oh[np.arange(B * T), X.ravel()] = 1.0
        grads["E"] = oh.T @ dh.reshape(B * T, d)
        return ce, acc, grads

    tr_rng = np.random.default_rng(seed + 5000)
    for st in range(1, steps + 1):
        xb, yb, qm = _make_batch(batch_size, tr_rng)
        lr = 8e-3 * 0.5 * (1.0 + math.cos(math.pi * st / steps)) + 5e-4
        _, _, grads = _run(xb, yb, qm, need_grad=True)
        _adamw_step(params, grads, m_opt, v_opt, st, lr=lr, wd=1e-4)

    ev_rng = np.random.default_rng(88888)
    xt, yt, qmt = _make_batch(256, ev_rng)
    test_ce, test_acc, _ = _run(xt, yt, qmt, need_grad=False)
    return {"test_ce": test_ce, "test_recall_acc": test_acc}


def run_g2(train_b: np.ndarray, val_b: np.ndarray, test_b: np.ndarray) -> Dict[str, Any]:
    seeds = [42, 137, 271]
    families = ["apollonian_det", "apollonian_rand", "expander", "preferential_attachment", "local_strided"]
    per_fam: Dict[str, Dict[str, Any]] = {}

    for fam in families:
        lm_runs = []
        rec_runs = []
        topo_stats = None
        for sd in seeds:
            gs = {g.kind: g for g in _build_g2_graphs(sd)}
            g = gs[fam]
            mask = _graph_to_causal_mask(g)
            if topo_stats is None:
                topo_stats = {
                    "n_nodes": g.num_nodes,
                    "n_edges": len(g.edges),
                    "active_mask_entries": int(np.sum(mask)),
                    "diameter": g.exact_diameter(),
                    "mean_clustering": round(g.mean_clustering(), 5),
                    "hub_top10_share": round(g.hub_concentration_top10(), 5),
                }
            lm_runs.append(_train_sparse_attn_lm_one(mask, train_b, val_b, test_b, seed=sd))
            rec_runs.append(_train_long_range_recall_one(mask, seed=sd))

        per_fam[fam] = {
            "topology": topo_stats,
            "lm_real_text": {
                "n_seeds": len(seeds),
                "n_params": lm_runs[0]["n_params"],
                "test_ce_mean": float(np.mean([r["test_ce"] for r in lm_runs])),
                "test_ce_std": float(np.std([r["test_ce"] for r in lm_runs], ddof=1)),
                "test_bpb_mean": float(np.mean([r["test_bpb"] for r in lm_runs])),
                "test_acc_mean": float(np.mean([r["test_acc"] for r in lm_runs])),
                "wall_ms_mean": float(np.mean([r["wall_ms"] for r in lm_runs])),
                "per_seed": lm_runs,
            },
            "long_range_recall": {
                "n_seeds": len(seeds),
                "test_ce_mean": float(np.mean([r["test_ce"] for r in rec_runs])),
                "test_ce_std": float(np.std([r["test_ce"] for r in rec_runs], ddof=1)),
                "test_recall_acc_mean": float(np.mean([r["test_recall_acc"] for r in rec_runs])),
                "test_recall_acc_std": float(np.std([r["test_recall_acc"] for r in rec_runs], ddof=1)),
                "per_seed": rec_runs,
            },
        }
        print(
            f"  [G2 done] {fam:24s} LM_CE={per_fam[fam]['lm_real_text']['test_ce_mean']:.4f} "
            f"Recall={per_fam[fam]['long_range_recall']['test_recall_acc_mean']*100:.1f}%",
            flush=True,
        )
    return per_fam


def _quantize_bf16_np(arr: np.ndarray) -> np.ndarray:
    u = arr.astype(np.float32).view(np.uint32)
    lsb = (u >> 16) & np.uint32(1)
    u_r = (u + np.uint32(0x7FFF) + lsb) & np.uint32(0xFFFF0000)
    return u_r.view(np.float32)


def _all_pairs_graph_dist(g: GeometricGraph) -> np.ndarray:
    n = g.num_nodes
    adj = g.adjacency()
    D = np.full((n, n), float(n), dtype=np.float64)
    for src in range(n):
        D[src, src] = 0.0
        q = [src]
        head = 0
        while head < len(q):
            u = q[head]
            head += 1
            for w in adj[u]:
                if D[src, w] > D[src, u] + 1.0:
                    D[src, w] = D[src, u] + 1.0
                    q.append(w)
    return D


def _analyze_checkpoint_g4(
    acts: np.ndarray,
    g_struct: GeometricGraph,
    rng: np.random.Generator,
) -> Dict[str, Any]:
    """Compute Dual-Graph (G_s, G_f), Exact Vietoris-Rips Persistent Homology (H_0, H_1),
    Effective Rank (all H units), and Gromov delta-hyperbolicity WITH shuffled-activation control!"""
    M = min(acts.shape[1], 16)
    A_full = acts.astype(np.float64)

    def _metrics_from_act_matrix(mat_full: np.ndarray) -> Dict[str, Any]:
        # Full-width effective rank across all H active units
        mu_f = mat_full.mean(axis=0, keepdims=True)
        sd_f = mat_full.std(axis=0, keepdims=True) + 1e-8
        Z_full = (mat_full - mu_f) / sd_f
        svals = np.linalg.svd(Z_full, compute_uv=False)
        eff_rank = effective_rank_from_singular_values(svals.tolist())

        # Core M=16 functional distance matrix D_f = 1 - |corr| for exact O(M^3)/O(M^4) VR & Gromov
        Z = Z_full[:, :M]
        C = (Z.T @ Z) / float(Z.shape[0])
        np.fill_diagonal(C, 1.0)
        D_f = np.clip(1.0 - np.abs(C), 0.0, 1.0)
        np.fill_diagonal(D_f, 0.0)

        d_lists = [[float(D_f[i, j]) for j in range(M)] for i in range(M)]
        pers = compute_vietoris_rips_persistence(d_lists, max_edge_radius=0.80)
        gromov_d = gromov_delta_hyperbolicity(d_lists)

        D_s = _all_pairs_graph_dist(g_struct)[:M, :M]
        iu = np.triu_indices(M, k=1)
        ds_v = D_s[iu]
        df_v = D_f[iu]
        if np.std(ds_v) > 1e-12 and np.std(df_v) > 1e-12:
            align_corr = float(np.corrcoef(ds_v, df_v)[0, 1])
        else:
            align_corr = 0.0
        adj_m = np.zeros((M, M), dtype=bool)
        for u, v in g_struct.edges:
            if u < M and v < M:
                adj_m[u, v] = adj_m[v, u] = True
        edge_mask = adj_m[iu]
        non_edge_mask = ~edge_mask
        mean_abs_corr_edges = float(np.mean(np.abs(C[iu][edge_mask]))) if np.any(edge_mask) else 0.0
        mean_abs_corr_nonedges = float(np.mean(np.abs(C[iu][non_edge_mask]))) if np.any(non_edge_mask) else 0.0

        return {
            "effective_rank": round(eff_rank, 4),
            "h0_total_persistence": round(pers.h0_total_persistence, 5),
            "h0_entropy": round(pers.h0_entropy, 5),
            "h1_num_loops": len(pers.h1_pairs),
            "h1_total_persistence": round(pers.h1_total_persistence, 5),
            "h1_entropy": round(pers.h1_entropy, 5),
            "gromov_delta": round(gromov_d, 5),
            "gs_gf_dist_corr": round(align_corr, 5),
            "mean_abs_corr_on_gs_edges": round(mean_abs_corr_edges, 5),
            "mean_abs_corr_off_gs_edges": round(mean_abs_corr_nonedges, 5),
            "gs_edge_enrichment": round(mean_abs_corr_edges - mean_abs_corr_nonedges, 5),
        }

    real_m = _metrics_from_act_matrix(A_full)
    A_shuf = A_full.copy()
    for j in range(A_shuf.shape[1]):
        rng.shuffle(A_shuf[:, j])
    shuf_m = _metrics_from_act_matrix(A_shuf)

    perm = rng.permutation(A_full.shape[1])
    A_nperm = A_full[:, perm]
    nperm_m = _metrics_from_act_matrix(A_nperm)

    return {
        "real": real_m,
        "shuffled_sample_control": shuf_m,
        "permuted_neuron_label_control": {
            "gs_gf_dist_corr": nperm_m["gs_gf_dist_corr"],
            "gs_edge_enrichment": nperm_m["gs_edge_enrichment"],
        },
        "delta_real_minus_shuffled": {
            "effective_rank": round(real_m["effective_rank"] - shuf_m["effective_rank"], 4),
            "h0_total_persistence": round(real_m["h0_total_persistence"] - shuf_m["h0_total_persistence"], 5),
            "h1_total_persistence": round(real_m["h1_total_persistence"] - shuf_m["h1_total_persistence"], 5),
            "gromov_delta": round(real_m["gromov_delta"] - shuf_m["gromov_delta"], 5),
            "gs_edge_enrichment": round(real_m["gs_edge_enrichment"] - shuf_m["gs_edge_enrichment"], 5),
        },
    }


def run_g3_and_g4(train_b: np.ndarray, val_b: np.ndarray, test_b: np.ndarray) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """G3 Adaptive Growth (5 regimes x 3 seeds) on strict train/val/heldout_test next-byte prediction
    + G4 Dual-Graph & Persistent Homology across training checkpoints with shuffled controls."""
    ctx_len = 8
    d_in = ctx_len * 16  # 128-dim learned-free fixed random byte projection (fast & identical across regimes!)
    vocab = 256
    proj_rng = np.random.default_rng(123456)
    byte_proj = proj_rng.normal(0.0, 1.0 / math.sqrt(16), size=(256, 16)).astype(np.float32)

    def _make_dataset(buf: np.ndarray, n_samples: int, r: np.random.Generator) -> Tuple[np.ndarray, np.ndarray]:
        starts = r.integers(0, len(buf) - ctx_len - 2, size=n_samples)
        idx = starts[:, None] + np.arange(ctx_len)[None, :]
        X = byte_proj[buf[idx]].reshape(n_samples, d_in)
        Y = buf[starts + ctx_len].astype(np.int64)
        return np.ascontiguousarray(X, dtype=np.float32), Y

    # Fixed strict splits: val is ONLY used for growth selection; heldout_test is NEVER touched until final report!
    X_val, Y_val = _make_dataset(val_b, 1024, np.random.default_rng(77001))
    X_test, Y_test = _make_dataset(test_b, 2048, np.random.default_rng(77002))

    # Structural Apollonian graphs: H_small = 16 (exact t=3 Apollonian: V=16, E=42, 27 faces!),
    # H_grown = 28 (exact +12 selective face splits -> V=28, E=78!)
    g_small = generate_apollonian_graph(3)  # V=16, E=42
    H_small = 16
    H_large = 28
    # Build masked sparse hidden->hidden lateral residual adjacency W_lat (strictly upper/lower DAG u < v!)
    def _lat_mask_from_graph(g: GeometricGraph) -> np.ndarray:
        m = np.zeros((g.num_nodes, g.num_nodes), dtype=np.float32)
        for u, v in g.edges:
            m[u, v] = 1.0  # DAG: u feeds into v (u < v)
        return m

    seeds = [42, 137, 271]
    steps_total = 360
    grow_step = 140
    batch_size = 128

    def _run_regime(regime: str, seed: int, track_g4: bool = False) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        rng = np.random.default_rng(seed)
        tr_rng = np.random.default_rng(seed + 9000)

        if regime == "Fixed_Large":
            g_cur = generate_random_apollonian_graph(H_large, seed=seed)
            H = H_large
        else:
            g_cur = g_small
            H = H_small

        lat_mask = _lat_mask_from_graph(g_cur)
        in_mask = np.ones((d_in, H), dtype=np.float32)
        if regime == "RigL_Rewire":
            # Keep exact same sparsity pattern budget as Fixed_Small with 35% pruned & rewired at grow_step
            in_mask = (rng.random((d_in, H)) > 0.35).astype(np.float32)

        def _init_params(H_dim: int) -> Dict[str, np.ndarray]:
            return {
                "W1": (rng.normal(0.0, 1.0 / math.sqrt(d_in), size=(d_in, H_dim))).astype(np.float32) * in_mask,
                "b1": np.zeros(H_dim, dtype=np.float32),
                "Wlat": (rng.normal(0.0, 0.15 / math.sqrt(H_dim), size=(H_dim, H_dim))).astype(np.float32) * lat_mask,
                "W2": (rng.normal(0.0, 1.0 / math.sqrt(H_dim), size=(H_dim, vocab))).astype(np.float32),
                "b2": np.zeros(vocab, dtype=np.float32),
            }

        params = _init_params(H)
        m_opt = {k: np.zeros_like(v) for k, v in params.items()}
        v_opt = {k: np.zeros_like(v) for k, v in params.items()}

        def _forward(X: np.ndarray, p: Dict[str, np.ndarray]) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
            z1 = X @ p["W1"] + p["b1"]
            a1 = np.maximum(z1, 0.0)
            # Single-hop DAG lateral message pass on Apollonian faces: h = a1 + ReLU(a1 @ Wlat)
            z_lat = a1 @ p["Wlat"]
            h = a1 + 0.5 * np.maximum(z_lat, 0.0)
            logits = h @ p["W2"] + p["b2"]
            return z1, a1, h, logits

        def _eval(X: np.ndarray, Y: np.ndarray, p: Dict[str, np.ndarray]) -> Tuple[float, float, np.ndarray]:
            _, _, h, logits = _forward(X, p)
            probs = _softmax(logits, axis=-1)
            ce = float(-np.mean(np.log(np.clip(probs[np.arange(len(Y)), Y], 1e-12, 1.0))))
            acc = float(np.mean(np.argmax(logits, axis=-1) == Y))
            return ce, acc, h

        def _eval_bf16_num_err(X: np.ndarray, p: Dict[str, np.ndarray]) -> float:
            """Actual measured numerical-contract delta (BF16 vs FP64 logits rel L2), NOT degree proxy!"""
            _, _, _, l32 = _forward(X[:256], p)
            p_bf = {k: _quantize_bf16_np(v) for k, v in p.items()}
            _, _, _, lbf = _forward(_quantize_bf16_np(X[:256]), p_bf)
            return float(np.linalg.norm(lbf - l32) / (np.linalg.norm(l32) + 1e-12))

        train_flops = 0.0
        probe_flops = 0.0
        func_delta_at_grow = 0.0
        growth_event_log: Dict[str, Any] = {}
        new_lat_edge_coords: List[Tuple[int, int]] = []
        new_lat_init_vals: Dict[Tuple[int, int], float] = {}
        g4_ckpts: List[Dict[str, Any]] = []
        ckpt_steps = {0, 40, 80, grow_step - 1, grow_step, 240, steps_total}

        if track_g4:
            _, _, h0 = _eval(X_val[:512], Y_val[:512], params)
            g4_ckpts.append({"step": 0, "n_units": H, **_analyze_checkpoint_g4(h0, g_cur, np.random.default_rng(100))})

        t0 = time.perf_counter()
        for st in range(1, steps_total + 1):
            xb, yb = _make_dataset(train_b, batch_size, tr_rng)
            z1, a1, h, logits = _forward(xb, params)
            probs = _softmax(logits, axis=-1)
            dlogits = probs.copy()
            dlogits[np.arange(batch_size), yb] -= 1.0
            dlogits /= float(batch_size)

            grads: Dict[str, np.ndarray] = {}
            grads["W2"] = h.T @ dlogits
            grads["b2"] = np.sum(dlogits, axis=0)
            dh = dlogits @ params["W2"].T
            z_lat = a1 @ params["Wlat"]
            dz_lat = 0.5 * dh * (z_lat > 0.0)
            grads["Wlat"] = (a1.T @ dz_lat) * lat_mask
            da1 = dh + dz_lat @ params["Wlat"].T
            dz1 = da1 * (z1 > 0.0)
            grads["W1"] = (xb.T @ dz1) * in_mask
            grads["b1"] = np.sum(dz1, axis=0)

            lr = 6e-3 * 0.5 * (1.0 + math.cos(math.pi * st / steps_total)) + 5e-4
            _adamw_step(params, grads, m_opt, v_opt, st, lr=lr, wd=1e-4)
            params["Wlat"] *= lat_mask
            params["W1"] *= in_mask
            # Track exact forward+backward FLOPs (2 * MACs * 3 for fwd+bwd)
            active_params = float(np.sum(in_mask) + np.sum(lat_mask) + H * vocab)
            train_flops += 6.0 * batch_size * active_params

            if track_g4 and st == grow_step - 1:
                _, _, h_pre = _eval(X_val[:512], Y_val[:512], params)
                g4_ckpts.append({"step": st, "n_units": H, **_analyze_checkpoint_g4(h_pre, g_cur, np.random.default_rng(100 + st))})

            # Growth / Rewire event at step == grow_step
            if st == grow_step and regime in ("Selective_Apollonian_FaceSplit", "Net2Net_Widen", "RigL_Rewire"):
                val_ce_before, _, _ = _eval(X_val, Y_val, params)
                num_err_before = _eval_bf16_num_err(X_val, params)
                _, _, _, logits_before = _forward(X_val[:128], params)
                parent_digest = g_cur.digest()

                if regime == "Selective_Apollonian_FaceSplit":
                    # Score all 27 active Apollonian triangular faces on VAL activation variance/residual
                    # and split the top-12 highest-residual faces (16 -> 28 units, exact E=3V-6=78!)
                    val_active_before = float(np.sum(in_mask) + np.sum(lat_mask) + H * vocab)
                    probe_flops += 2.0 * len(X_val) * val_active_before  # face-scoring val forward
                    _, a1_v, _, _ = _forward(X_val, params)
                    unit_var = np.var(a1_v, axis=0)
                    faces = list(g_cur.faces)
                    face_scores = [(float(unit_var[a] + unit_var[b] + unit_var[c]), idx) for idx, (a, b, c) in enumerate(faces)]
                    face_scores.sort(reverse=True)
                    n_add = H_large - H_small  # 12 splits
                    edges_new = set(g_cur.edges)
                    faces_new = list(faces)
                    chosen_faces = [faces[idx] for _, idx in face_scores[:n_add]]
                    next_v = H_small
                    new_W1_cols = []
                    new_b1_vals = []
                    Wlat_new = np.zeros((H_large, H_large), dtype=np.float32)
                    Wlat_new[:H_small, :H_small] = params["Wlat"]
                    for a, b, c in chosen_faces:
                        w = next_v
                        next_v += 1
                        for p_v in (a, b, c):
                            u_e, v_e = (min(p_v, w), max(p_v, w))
                            edges_new.add((u_e, v_e))
                            # Nonzero positive incoming lateral init so ReLU(a1 @ Wlat) is active and
                            # every newly added Apollonian edge receives gradients; W2[w, :] = 0 keeps
                            # output function-preserving (func_delta == 0.0 exact at insertion!).
                            w_lat_init = float(rng.uniform(0.05, 0.20))
                            Wlat_new[u_e, v_e] = np.float32(w_lat_init)
                            new_lat_edge_coords.append((u_e, v_e))
                            new_lat_init_vals[(u_e, v_e)] = w_lat_init
                        faces_new.remove((a, b, c))
                        faces_new.extend([(a, b, w), (b, c, w), (c, a, w)])
                        # Initialize new node's incoming feature from its parent triangle centroid + tiny symmetry break
                        w_init = (params["W1"][:, a] + params["W1"][:, b] + params["W1"][:, c]) / 3.0 + rng.normal(0.0, 0.02, size=(d_in,)).astype(np.float32)
                        new_W1_cols.append(w_init)
                        new_b1_vals.append(np.float32(0.0))

                    g_new = GeometricGraph(
                        kind="apollonian_selective",
                        num_nodes=H_large,
                        edges=tuple(sorted(edges_new)),
                        faces=tuple(faces_new),
                        generations=g_cur.generations + 1,
                    )
                    lat_mask_new = _lat_mask_from_graph(g_new)
                    W1_new = np.concatenate([params["W1"], np.stack(new_W1_cols, axis=1)], axis=1)
                    b1_new = np.concatenate([params["b1"], np.array(new_b1_vals, dtype=np.float32)])
                    # Zero-init outgoing weights from new units -> EXACT 0.0 function perturbation at insertion!
                    W2_new = np.zeros((H_large, vocab), dtype=np.float32)
                    W2_new[:H_small, :] = params["W2"]

                    params_cand = {"W1": W1_new, "b1": b1_new, "Wlat": Wlat_new, "W2": W2_new, "b2": params["b2"].copy()}
                    _, _, _, logits_after = _forward(X_val[:128], params_cand)
                    func_delta_at_grow = float(np.max(np.abs(logits_after - logits_before)))

                    # Warm-probe 15 steps on train ONLY to estimate candidate val improvement dQ (strictly no test!)
                    # Account for FULL probe training + validation compute in probe_flops!
                    p_probe = {k: v.copy() for k, v in params_cand.items()}
                    mp = {k: np.zeros_like(v) for k, v in p_probe.items()}
                    vp = {k: np.zeros_like(v) for k, v in p_probe.items()}
                    in_mask_new = np.ones((d_in, H_large), dtype=np.float32)
                    probe_active_params = float(np.sum(in_mask_new) + np.sum(lat_mask_new) + H_large * vocab)
                    pr_rng = np.random.default_rng(seed + 3333)
                    probe_lat_grad_norm_sum = 0.0
                    for pst in range(1, 16):
                        pxb, pyb = _make_dataset(train_b, batch_size, pr_rng)
                        pz1, pa1, ph, plog = _forward(pxb, p_probe)
                        ppr = _softmax(plog, axis=-1)
                        pdl = ppr.copy()
                        pdl[np.arange(batch_size), pyb] -= 1.0
                        pdl /= float(batch_size)
                        pg = {
                            "W2": ph.T @ pdl,
                            "b2": np.sum(pdl, axis=0),
                        }
                        pdh = pdl @ p_probe["W2"].T
                        pzl = pa1 @ p_probe["Wlat"]
                        pdzl = 0.5 * pdh * (pzl > 0.0)
                        pg["Wlat"] = (pa1.T @ pdzl) * lat_mask_new
                        if new_lat_edge_coords:
                            gn_new = math.sqrt(sum(float(pg["Wlat"][u_e, v_e]) ** 2 for u_e, v_e in new_lat_edge_coords))
                            probe_lat_grad_norm_sum += gn_new
                        pda1 = pdh + pdzl @ p_probe["Wlat"].T
                        pdz1 = pda1 * (pz1 > 0.0)
                        pg["W1"] = pxb.T @ pdz1
                        pg["b1"] = np.sum(pdz1, axis=0)
                        _adamw_step(p_probe, pg, mp, vp, pst, lr=3e-3, wd=1e-4)
                        p_probe["Wlat"] *= lat_mask_new
                        probe_flops += 6.0 * batch_size * probe_active_params
                    probe_flops += 2.0 * len(X_val) * probe_active_params  # post-probe val forward
                    val_ce_probe, _, _ = _eval(X_val, Y_val, p_probe)
                    num_err_after = _eval_bf16_num_err(X_val, p_probe)

                    # Evaluate BCIR's exact GrowthEvent + score_growth_candidate S(g)!
                    dq = Fraction(int(round((val_ce_before - val_ce_probe) * 10_000)), 10_000)
                    dc_comp = Fraction(H_large - H_small, H_small) * Fraction(1, 10)  # normalized added compute
                    dc_mem = Fraction(H_large - H_small, H_small) * Fraction(1, 10)
                    de_num = Fraction(int(round(max(0.0, num_err_after - num_err_before) * 10_000)), 10_000)
                    ev = GrowthEvent(
                        event_id=f"apollonian_split_seed{seed}_step{st}",
                        parent_graph_digest=parent_digest,
                        new_graph_digest=g_new.digest(),
                        op_kind="apollonian_face_split",
                        delta_quality=dq,
                        delta_compute=dc_comp,
                        delta_memory=dc_mem,
                        delta_numerical=de_num,
                        validation_passed=(val_ce_probe < val_ce_before and func_delta_at_grow < 1e-6),
                        heldout_test_used_for_selection=False,
                        degree_proxy_used_as_sensitivity=False,
                    )
                    sg_score, sg_accepted = score_growth_candidate(ev, alpha=Fraction(1, 20), beta=Fraction(1, 20), gamma=Fraction(1, 2))
                    growth_event_log = {
                        "event_id": ev.event_id,
                        "val_ce_before": round(val_ce_before, 5),
                        "val_ce_probe_after": round(val_ce_probe, 5),
                        "delta_quality": float(dq),
                        "delta_numerical_bf16": round(num_err_after - num_err_before, 6),
                        "bcir_S_g_score": float(sg_score),
                        "bcir_accepted": sg_accepted,
                        "max_func_delta_at_insert": func_delta_at_grow,
                        "n_new_lateral_edges": len(new_lat_edge_coords),
                        "probe_new_lateral_grad_norm_sum": round(probe_lat_grad_norm_sum, 6),
                    }
                    # Adopt the zero-init candidate (always adopt if accepted; record status transparently!)
                    params = params_cand
                    g_cur = g_new
                    H = H_large
                    lat_mask = lat_mask_new
                    in_mask = in_mask_new
                    m_opt = {k: np.zeros_like(v) for k, v in params.items()}
                    v_opt = {k: np.zeros_like(v) for k, v in params.items()}

                elif regime == "Net2Net_Widen":
                    # Exact Net2Net function-preserving width expansion 16 -> 28:
                    # Pick 12 existing units, duplicate W1/b1, split W2 outgoing weights in half!
                    n_add = H_large - H_small
                    src_units = list(range(n_add))
                    W1_new = np.concatenate([params["W1"], params["W1"][:, src_units].copy()], axis=1)
                    b1_new = np.concatenate([params["b1"], params["b1"][src_units].copy()])
                    W2_new = np.zeros((H_large, vocab), dtype=np.float32)
                    W2_new[:H_small, :] = params["W2"]
                    for j, u in enumerate(src_units):
                        W2_new[u, :] *= 0.5
                        W2_new[H_small + j, :] = params["W2"][u, :] * 0.5
                    # Keep lateral mask zero on new units at instant of split for exact function preservation,
                    # then unlock sparse expander-like DAG connections after verifying 0-delta!
                    g_new = generate_matched_budget_dag("expander", H_large, 3 * H_large - 6, seed=seed)
                    lat_mask_new = _lat_mask_from_graph(g_new)
                    Wlat_new = np.zeros((H_large, H_large), dtype=np.float32)
                    Wlat_new[:H_small, :H_small] = params["Wlat"]
                    for j, u in enumerate(src_units):
                        Wlat_new[:H_small, H_small + j] = params["Wlat"][:H_small, u]
                    params_cand = {"W1": W1_new, "b1": b1_new, "Wlat": Wlat_new, "W2": W2_new, "b2": params["b2"].copy()}
                    _, _, _, logits_after = _forward(X_val[:128], params_cand)
                    func_delta_at_grow = float(np.max(np.abs(logits_after - logits_before)))
                    # Add tiny noise (1e-4) to break symmetry after function-preservation check
                    params_cand["W1"][:, H_small:] += rng.normal(0.0, 1e-4, size=(d_in, n_add)).astype(np.float32)
                    params = params_cand
                    g_cur = g_new
                    H = H_large
                    # Allow all edges in lat_mask_new plus copied edges
                    lat_mask = np.maximum(lat_mask_new, (Wlat_new != 0.0).astype(np.float32))
                    in_mask = np.ones((d_in, H_large), dtype=np.float32)
                    m_opt = {k: np.zeros_like(v) for k, v in params.items()}
                    v_opt = {k: np.zeros_like(v) for k, v in params.items()}
                    growth_event_log = {"max_func_delta_at_insert": func_delta_at_grow}

                elif regime == "RigL_Rewire":
                    # Prune smallest 25% of active W1 weights, regrow top-k inactive entries by |grad|!
                    active_idx = np.where(in_mask > 0.5)
                    inactive_idx = np.where(in_mask < 0.5)
                    k_drop = min(len(active_idx[0]) // 4, len(inactive_idx[0]))
                    mags = np.abs(params["W1"][active_idx])
                    drop_ord = np.argsort(mags)[:k_drop]
                    # Compute gradient magnitude on inactive weights using validation batch (accounted in probe_flops)
                    probe_flops += 6.0 * 256.0 * float(d_in * H + np.sum(lat_mask) + H * vocab)
                    z1v, a1v, hv, logv = _forward(X_val[:256], params)
                    prv = _softmax(logv, axis=-1)
                    dlv = prv.copy()
                    dlv[np.arange(256), Y_val[:256]] -= 1.0
                    dlv /= 256.0
                    dhv = dlv @ params["W2"].T
                    dzlv = 0.5 * dhv * ((a1v @ params["Wlat"]) > 0.0)
                    da1v = dhv + dzlv @ params["Wlat"].T
                    gw1_dense = np.abs(X_val[:256].T @ (da1v * (z1v > 0.0)))
                    grow_scores = gw1_dense[inactive_idx]
                    grow_ord = np.argsort(grow_scores)[-k_drop:]
                    in_mask[active_idx[0][drop_ord], active_idx[1][drop_ord]] = 0.0
                    params["W1"][active_idx[0][drop_ord], active_idx[1][drop_ord]] = 0.0
                    in_mask[inactive_idx[0][grow_ord], inactive_idx[1][grow_ord]] = 1.0
                    params["W1"][inactive_idx[0][grow_ord], inactive_idx[1][grow_ord]] = 0.0
                    _, _, _, logits_after = _forward(X_val[:128], params)
                    func_delta_at_grow = float(np.max(np.abs(logits_after - logits_before)))
                    growth_event_log = {"rewired_weights": int(k_drop), "max_func_delta_at_insert": func_delta_at_grow}

            if track_g4 and st in ckpt_steps and st != grow_step - 1:
                _, _, h_ck = _eval(X_val[:512], Y_val[:512], params)
                g4_ckpts.append({"step": st, "n_units": H, **_analyze_checkpoint_g4(h_ck, g_cur, np.random.default_rng(100 + st))})

        wall_ms = (time.perf_counter() - t0) * 1000.0
        val_ce, val_acc, _ = _eval(X_val, Y_val, params)
        test_ce, test_acc, _ = _eval(X_test, Y_test, params)
        final_num_err = _eval_bf16_num_err(X_val, params)
        total_flops = train_flops + probe_flops

        if new_lat_edge_coords:
            deltas = [
                abs(float(params["Wlat"][u_e, v_e]) - new_lat_init_vals[(u_e, v_e)])
                for u_e, v_e in new_lat_edge_coords
            ]
            learned_cnt = sum(1 for dlt in deltas if dlt > 1e-6)
            l2_delta = math.sqrt(sum(dlt * dlt for dlt in deltas))
            growth_event_log["new_lateral_edges_learned_count"] = learned_cnt
            growth_event_log["new_lateral_weight_l2_delta"] = round(l2_delta, 6)
            assert learned_cnt > 0 and l2_delta > 1e-4, (
                f"Added Apollonian lateral edges did not learn: learned={learned_cnt}, l2_delta={l2_delta}"
            )

        summary = {
            "seed": seed,
            "final_units": H,
            "val_ce": val_ce,
            "val_acc": val_acc,
            "heldout_test_ce": test_ce,
            "heldout_test_acc": test_acc,
            "bf16_rel_l2_err": final_num_err,
            "train_mflops": round(train_flops / 1e6, 3),
            "probe_and_select_mflops": round(probe_flops / 1e6, 3),
            "total_mflops": round(total_flops / 1e6, 3),
            "wall_ms": round(wall_ms, 2),
            "growth_event": growth_event_log,
        }
        return summary, g4_ckpts

    regimes = ["Fixed_Small", "Fixed_Large", "Selective_Apollonian_FaceSplit", "Net2Net_Widen", "RigL_Rewire"]
    g3_out: Dict[str, Any] = {}
    g4_out: Dict[str, Any] = {}

    for reg in regimes:
        runs = []
        for idx, sd in enumerate(seeds):
            do_g4 = (idx == 0) and (reg in ("Selective_Apollonian_FaceSplit", "Fixed_Large"))
            res, ckpts = _run_regime(reg, sd, track_g4=do_g4)
            runs.append(res)
            if do_g4:
                g4_out[reg] = ckpts
        g3_out[reg] = {
            "n_seeds": len(seeds),
            "final_units": runs[0]["final_units"],
            "val_ce_mean": float(np.mean([r["val_ce"] for r in runs])),
            "val_ce_std": float(np.std([r["val_ce"] for r in runs], ddof=1)),
            "heldout_test_ce_mean": float(np.mean([r["heldout_test_ce"] for r in runs])),
            "heldout_test_ce_std": float(np.std([r["heldout_test_ce"] for r in runs], ddof=1)),
            "heldout_test_acc_mean": float(np.mean([r["heldout_test_acc"] for r in runs])),
            "train_mflops_mean": float(np.mean([r["train_mflops"] for r in runs])),
            "probe_and_select_mflops_mean": float(np.mean([r["probe_and_select_mflops"] for r in runs])),
            "total_mflops_mean": float(np.mean([r["total_mflops"] for r in runs])),
            "bf16_rel_l2_err_mean": float(np.mean([r["bf16_rel_l2_err"] for r in runs])),
            "per_seed": runs,
        }

        print(
            f"  [G3 done] {reg:32s} test_CE={g3_out[reg]['heldout_test_ce_mean']:.4f} "
            f"train={g3_out[reg]['train_mflops_mean']:.1f} probe={g3_out[reg]['probe_and_select_mflops_mean']:.1f} "
            f"total={g3_out[reg]['total_mflops_mean']:.1f} MFLOPs",
            flush=True,
        )

    return g3_out, g4_out


def main() -> None:
    import argparse
    import json

    ap = argparse.ArgumentParser()
    ap.add_argument("--part", choices=("g2", "g3g4", "all"), default="all")
    args = ap.parse_args()

    raw, corpus_meta = load_gpt_data_corpus_bytes(max_bytes=1_000_000)
    n = len(raw)
    train_b = raw[: int(0.60 * n)]
    val_b = raw[int(0.60 * n) : int(0.80 * n)]
    test_b = raw[int(0.80 * n) :]

    out_path = RESULTS_DIR / "stage3_geometric_growth_g2_g3_g4.json"
    existing = json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else {}

    if args.part in ("g2", "all"):
        g2_res = run_g2(train_b, val_b, test_b)
    else:
        g2_res = existing.get("g2_matched_budget_topologies", {})

    if args.part in ("g3g4", "all"):
        g3_res, g4_res = run_g3_and_g4(train_b, val_b, test_b)
    else:
        g3_res = existing.get("g3_adaptive_growth", {})
        g4_res = existing.get("g4_dual_graph_and_persistence", {})

    payload = {
        "stage": "stage3_geometric_growth_g2_g3_g4",
        "host": get_host_provenance(),
        "corpus_meta": corpus_meta,
        "g2_matched_budget_topologies": g2_res,
        "g3_adaptive_growth": g3_res,
        "g4_dual_graph_and_persistence": g4_res,
    }
    save_json(out_path, payload)

    print(f"Stage 3 ({args.part}) COMPLETE -> {out_path}", flush=True)
    if g2_res:
        print("\n--- G2 Matched-Budget Topologies (V=43, E=123, 3 seeds) ---")
        for fam, d in g2_res.items():
            lm = d["lm_real_text"]
            rc = d["long_range_recall"]
            tp = d["topology"]
            print(
                f"  {fam:24s} | diam={tp['diameter']} clust={tp['mean_clustering']:.3f} | "
                f"LM_test_CE={lm['test_ce_mean']:.4f}±{lm['test_ce_std']:.4f} ({lm['test_bpb_mean']:.3f} bpb) | "
                f"Recall_acc={rc['test_recall_acc_mean']*100:.1f}%±{rc['test_recall_acc_std']*100:.1f}%"
            )

    if g3_res:
        print("\n--- G3 Adaptive Growth (strict val->select / heldout_test, 3 seeds) ---")
        for reg, d in g3_res.items():
            ev = d["per_seed"][0].get("growth_event", {})
            fd = ev.get("max_func_delta_at_insert", 0.0)
            sg = ev.get("bcir_S_g_score", None)
            print(
                f"  {reg:32s} | H={d['final_units']:2d} | test_CE={d['heldout_test_ce_mean']:.4f}±{d['heldout_test_ce_std']:.4f} | "
                f"MFLOPs={d['total_mflops_mean']:.1f} | func_delta={fd:.2e} | S(g)={sg}"
            )

    if g4_res and "Selective_Apollonian_FaceSplit" in g4_res:
        print("\n--- G4 Dual-Graph & Persistent Homology (Selective_Apollonian_FaceSplit: Real vs Shuffled Control) ---")
        for ck in g4_res["Selective_Apollonian_FaceSplit"]:
            r = ck["real"]
            s = ck["shuffled_sample_control"]
            print(
                f"  step={ck['step']:3d} (H={ck['n_units']:2d}) | "
                f"eff_rank={r['effective_rank']:5.2f} (shuf={s['effective_rank']:5.2f}) | "
                f"H0={r['h0_total_persistence']:.3f} (shuf={s['h0_total_persistence']:.3f}) | "
                f"H1_loops={r['h1_num_loops']:2d} (shuf={s['h1_num_loops']:2d}) | "
                f"delta={r['gromov_delta']:.3f} (shuf={s['gromov_delta']:.3f}) | "
                f"Gs_edge_enr={r['gs_edge_enrichment']:+.4f}"
            )


if __name__ == "__main__":
    main()
