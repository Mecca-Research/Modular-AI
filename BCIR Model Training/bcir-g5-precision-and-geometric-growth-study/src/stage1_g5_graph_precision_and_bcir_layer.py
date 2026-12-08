#!/usr/bin/env python3
"""Stage 1 — Priority #1 (G5): Graph-Aware Precision, Rounding & Accumulation
on Small Exact-Reference Computation Graphs (1A) and Transfer to One Real
BCIR Transformer Layer (1B: RMSNorm1 + MLA(RoPE+SSMax) + Resid1 + RMSNorm2 +
SwiGLU + Resid2, d=768, h=12, dc=192, ff=2048).

Also exports real prefill activation & MLA KV tensors (T=512, 1024, 2048) to
/tmp/bcir_g5_tensors/ for Stage 2 N3 shared-exponent outlier experiments.
"""
from __future__ import annotations

import ctypes as ct
import math
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np

from common_g5_geo import (
    G5_ACC_BF16,
    G5_ACC_FP32,
    G5_ACC_FP64,
    G5_ACC_NEUMAIER_F32,
    G5_FMT_BF16,
    G5_FMT_FP32,
    G5_FMT_FP64,
    G5_LAYER_NODE_NAMES,
    G5_LAYER_NUM_NODES,
    G5_ORD_L2R,
    G5_ORD_NAMES,
    G5_ORD_NEUMAIER,
    G5_ORD_PAIRWISE,
    G5_ORD_SORTED_MAG_DESC,
    RESULTS_DIR,
    RealLayerReport,
    get_host_provenance,
    get_lib,
    load_gpt_data_corpus_bytes,
    save_json,
    struct_to_dict,
)

from bcir.kbcir.geometric_growth import (
    generate_matched_budget_dag,
    generate_random_apollonian_graph,
)
from bcir.kbcir.precision_contracts import (
    ErrorBound,
    NumericalRepresentation,
    PrecisionNode,
    PrecisionOption,
    optimize_precision_pareto,
)


def _exact_dag_fraction_oracle(
    n_nodes: int,
    preds: List[List[Tuple[int, Fraction]]],
    local_a: List[List[Fraction]],
    local_x: List[List[Fraction]],
) -> List[Fraction]:
    """Zero-rounding exact rational evaluation of y_v = sum_{u->v} w*y_u + dot(a_v, x_v)."""
    y: List[Fraction] = [Fraction(0)] * n_nodes
    for v in range(n_nodes):
        acc = Fraction(0)
        for u, w in preds[v]:
            acc += w * y[u]
        for av, xv in zip(local_a[v], local_x[v]):
            acc += av * xv
        y[v] = acc
    return y


def _compute_path_adjoint_sensitivities(
    n_nodes: int,
    preds: List[List[Tuple[int, float]]],
) -> Tuple[List[float], List[float]]:
    """Exact reverse-mode path sensitivities: (signed |dy_out/dy_v|, conservative L1 A(out, v))."""
    adj_signed = [0.0] * n_nodes
    adj_l1 = [0.0] * n_nodes
    adj_signed[n_nodes - 1] = 1.0
    adj_l1[n_nodes - 1] = 1.0
    for v in range(n_nodes - 1, -1, -1):
        for u, w in preds[v]:
            adj_signed[u] += w * adj_signed[v]
            adj_l1[u] += abs(w) * adj_l1[v]
    return [abs(x) for x in adj_signed], adj_l1


def _build_stage1a_graphs() -> Dict[str, Dict[str, Any]]:
    """Build 6 exact depth-8 computation graphs on N=25 nodes with matched operator & work budget.

    Nodes 0..24 are assigned to exact layers 0..8 (depth = 8):
      layer 0: [0]
      layers 1..7: 3 nodes each -> [1,2,3], [4,5,6], ..., [19,20,21]
      layer 8: [22, 23] -> sink 24? Let's make layer 0=[0], layers 1..7 = 3 nodes each (21 nodes),
      Wait: 1 + 7*3 + 1 = 23 nodes, OR layer 0=[0,1], layers 1..7 = 3 nodes each (21), layer 8=[24]
      Wait: even cleaner: 1 + 7*3 + 3 = 25? No, single output sink at layer 8!
      Layer 0: [0, 1, 2] (3 inputs)
      Layers 1..7: 3 nodes each -> [3,4,5], [6,7,8], [9,10,11], [12,13,14], [15,16,17], [18,19,20], [21,22,23]
      Layer 8: [24] (1 output sink) -> EXACTLY 3 + 21 + 1 = 25 nodes, EXACT longest path = 8!
    """
    n_nodes = 25

    def _layers_of() -> List[List[int]]:
        return [
            [0, 1, 2],
            [3, 4, 5],
            [6, 7, 8],
            [9, 10, 11],
            [12, 13, 14],
            [15, 16, 17],
            [18, 19, 20],
            [21, 22, 23],
            [24],
        ]

    layers = _layers_of()

    def _dag_depth(edges: List[Tuple[int, int]]) -> int:
        dist = [0] * n_nodes
        for u, v in sorted(edges):
            if dist[u] + 1 > dist[v]:
                dist[v] = dist[u] + 1
        return max(dist)

    graphs: Dict[str, Dict[str, Any]] = {}

    # 1. G_chain: 3 parallel non-reconverging depth-8 chains merging only at sink 24 (E=24, m=66 -> 1674 MACs)
    e_chain: List[Tuple[int, int]] = []
    for L in range(7):
        for k in range(3):
            e_chain.append((layers[L][k], layers[L + 1][k]))
    for k in range(3):
        e_chain.append((layers[7][k], 24))
    assert len(e_chain) == 24 and _dag_depth(e_chain) == 8
    graphs["G_chain"] = {
        "edges": [(u, v, Fraction(1, 2)) for u, v in e_chain],
        "local_m": 66,
        "cancel_mode": False,
        "desc": "3 parallel non-reconverging depth-8 chains (fanout=1)",
    }

    # 2. G_tree: depth-8 zero-reconvergence tree (fanout=1 everywhere, E=24, m=66 -> 1674 MACs)
    # Build a valid single-root inverted tree of depth 8 on 25 nodes (every node < 24 has outdeg == 1!)
    e_tree: List[Tuple[int, int]] = [
        # Spine of length 8: 0->3->6->9->12->15->18->21->24 (8 edges)
        (0, 3), (3, 6), (6, 9), (9, 12), (12, 15), (15, 18), (18, 21), (21, 24),
        # Side branches merging cleanly into spine with outdeg=1 everywhere (16 edges -> 24 total)
        (1, 3), (2, 4), (4, 6), (5, 7), (7, 9), (8, 10), (10, 12), (11, 13),
        (13, 15), (14, 16), (16, 18), (17, 19), (19, 21), (20, 22), (22, 24), (23, 24),
    ]
    assert len(e_tree) == 24 and _dag_depth(e_tree) == 8
    graphs["G_tree"] = {
        "edges": [(u, v, Fraction(1, 2)) for u, v in e_tree],
        "local_m": 66,
        "cancel_mode": False,
        "desc": "Zero-reconvergence depth-8 binary merge tree (outdeg=1)",
    }

    # 3. G_expander_dag: depth-8 sparse expander DAG (N=25, E=69, m=64 -> 1669 MACs)
    # Start with exact depth-8 backbone (24 edges) + 45 coprime/long-range edges strictly between earlier & later layers
    e_exp_set = set(e_chain)
    g_exp_base = generate_matched_budget_dag("expander", n_nodes, 69, seed=101)
    # Ensure depth stays exactly 8 by only taking edges that jump across layer indices (layer(u) < layer(v))
    node_layer = {u: L for L, grp in enumerate(layers) for u in grp}
    for u, v in g_exp_base.edges:
        if len(e_exp_set) >= 69:
            break
        if node_layer[u] < node_layer[v]:
            e_exp_set.add((u, v))
    # Fill deterministically across distinct layers if needed
    for stride in (2, 3, 4, 5, 1):
        for u in range(n_nodes):
            for v in range(u + 1, n_nodes):
                if len(e_exp_set) >= 69:
                    break
                if node_layer[v] - node_layer[u] == stride and (u, v) not in e_exp_set:
                    e_exp_set.add((u, v))
    e_exp = sorted(e_exp_set)
    assert len(e_exp) == 69 and _dag_depth(e_exp) == 8
    # Normalize incoming edge weights so steady-state gain per node is bounded (~1.0), isolating topology
    indeg_exp = [0] * n_nodes
    for _, v in e_exp:
        indeg_exp[v] += 1
    graphs["G_expander_dag"] = {
        "edges": [(u, v, Fraction(1, max(1, indeg_exp[v]))) for u, v in e_exp],
        "local_m": 64,
        "cancel_mode": False,
        "desc": "Matched-budget depth-8 sparse expander DAG (E=69, uniform degree)",
    }

    # 4. G_apollonian_dag: exact Apollonian graph on N=25 (E=3*25-6=69, m=64 -> 1669 MACs)
    # Oriented with depth-8 longest path by sorting nodes by BFS depth from hub 0 -> exact Apollonian hubs!
    g_ap = generate_random_apollonian_graph(n_nodes, seed=17)
    # Find a canonical topological relabeling of g_ap that keeps exact E=69 & exact hub distribution,
    # and enforce exact depth = 8 by picking a seed whose DAG longest path == 8!
    chosen_ap = None
    for s in range(1, 500):
        cand = generate_random_apollonian_graph(n_nodes, seed=s)
        if _dag_depth(list(cand.edges)) == 8:
            chosen_ap = cand
            break
    if chosen_ap is None:
        # Construct exact Apollonian with guaranteed depth-8 chain by always splitting the newest face 8 times
        # then randomly splitting remaining faces to N=25 (still 100% exact Apollonian triangulation E=69!)
        edges_ap = {(0, 1), (0, 2), (1, 2)}
        faces_ap = [(0, 1, 2)]
        # Wait: initial (0,1,2) has path 0->1->2 (len 2). Each chained face split adds +1 to longest path!
        # 6 chained splits give longest path = 2 + 6 = 8 (nodes 3..8), then split older faces (depth <= 7) for nodes 9..24!
        rng_ap = np.random.default_rng(42)
        for v in range(3, n_nodes):
            if v <= 8:
                f_idx = len(faces_ap) - 1  # newest face contains (v-1) -> extends longest path by +1
            else:
                # pick a face whose max vertex <= 7 so longest path stays <= 8
                valid = [idx for idx, f in enumerate(faces_ap) if max(f) <= 7]
                if not valid:
                    valid = [idx for idx, f in enumerate(faces_ap) if max(f) < 8]
                f_idx = int(valid[rng_ap.integers(0, len(valid))])
            a, b, c = faces_ap.pop(f_idx)
            for p in (a, b, c):
                edges_ap.add((min(p, v), max(p, v)))
            faces_ap.extend([(a, b, v), (b, c, v), (c, a, v)])
        e_ap = sorted(edges_ap)
    else:
        e_ap = sorted(chosen_ap.edges)
    assert len(e_ap) == 69 and _dag_depth(e_ap) == 8, f"Apollonian E={len(e_ap)}, depth={_dag_depth(e_ap)}"
    indeg_ap = [0] * n_nodes
    for _, v in e_ap:
        indeg_ap[v] += 1
    graphs["G_apollonian_dag"] = {
        "edges": [(u, v, Fraction(1, max(1, indeg_ap[v]))) for u, v in e_ap],
        "local_m": 64,
        "cancel_mode": False,
        "desc": "Exact planar Apollonian triangulation DAG (N=25, E=3V-6=69, depth=8, hubs)",
    }

    # 5 & 6. G_fanout_reconverge_coherent & G_fanout_reconverge_cancel:
    # Exact depth-8 dense layered reconvergent diamond network (N=25, E=69, m=64 -> 1669 MACs)
    # Every adjacent layer L -> L+1 is fully connected (3*3 = 9 edges * 7 = 63 edges)
    # + 3 edges from layer 7 -> sink 24 (66) + 3 skip edges from layer 0 -> layer 2 (69)!
    e_rec: List[Tuple[int, int]] = []
    for L in range(7):
        for u in layers[L]:
            for v in layers[L + 1]:
                e_rec.append((u, v))
    for u in layers[7]:
        e_rec.append((u, 24))
    for k in range(3):
        e_rec.append((layers[0][k], layers[2][k]))
    e_rec = sorted(set(e_rec))
    assert len(e_rec) == 69 and _dag_depth(e_rec) == 8

    # Coherent reconvergence: all positive weights (1/2 on every edge -> multiplicative coherent path amplification!)
    # Notice: each layer sums 3 paths * (1/2) = 1.5x per layer, or exact (1/2) makes coherent rounding biases add in phase!
    graphs["G_fanout_reconverge_coherent"] = {
        "edges": [(u, v, Fraction(1, 2)) for u, v in e_rec],
        "local_m": 64,
        "cancel_mode": False,
        "desc": "Depth-8 diamond fanout-reconvergence with coherent (+/+) weights (E=69)",
    }

    # Cancelling reconvergence: EXACT same topology, large opposing signed weights (+4, -4, +1/4) at reconvergence!
    # At every reconvergent node v, incoming branches carry huge opposing signs so the true sum is O(1)
    # while individual paths are O(10^2 - 10^4), creating catastrophic cancellation on the exact same DAG!
    cancel_edges: List[Tuple[int, int, Fraction]] = []
    in_list: List[List[int]] = [[] for _ in range(n_nodes)]
    for u, v in e_rec:
        in_list[v].append(u)
    for v in range(n_nodes):
        us = in_list[v]
        if len(us) == 3:
            ws = [Fraction(4, 1), Fraction(-4, 1), Fraction(1, 2)]
        elif len(us) == 4:
            ws = [Fraction(4, 1), Fraction(-4, 1), Fraction(2, 1), Fraction(-3, 2)]
        else:
            ws = [Fraction(1, 2)] * len(us)
        for u, w in zip(us, ws):
            cancel_edges.append((u, v, w))
    graphs["G_fanout_reconverge_cancel"] = {
        "edges": cancel_edges,
        "local_m": 64,
        "cancel_mode": True,
        "desc": "Depth-8 diamond fanout-reconvergence with large opposing (+/-) cancelling weights (E=69)",
    }

    return graphs


def _eval_stage1a_policy(
    lib: ct.CDLL,
    n_nodes: int,
    edges: List[Tuple[int, int, Fraction]],
    local_m: int,
    local_a: np.ndarray,
    local_x: np.ndarray,
    exact_out: float,
    node_fmt: List[int],
    node_acc: List[int],
    order: int = G5_ORD_L2R,
) -> Dict[str, Any]:
    preds_by_v: List[List[Tuple[int, float]]] = [[] for _ in range(n_nodes)]
    for u, v, w in edges:
        preds_by_v[v].append((u, float(w)))
    offsets = [0]
    p_idx: List[int] = []
    p_w: List[float] = []
    for v in range(n_nodes):
        for u, w in preds_by_v[v]:
            p_idx.append(u)
            p_w.append(w)
        offsets.append(len(p_idx))

    arr_off = np.array(offsets, dtype=np.uint32)
    arr_idx = np.array(p_idx, dtype=np.uint32)
    arr_w = np.array(p_w, dtype=np.float64)
    arr_fmt = np.array(node_fmt, dtype=np.int32)
    arr_acc = np.array(node_acc, dtype=np.int32)
    out_vals = np.zeros(n_nodes, dtype=np.float64)
    out_f64 = np.zeros(n_nodes, dtype=np.float64)

    rc = lib.bcir_g5_eval_dag(
        n_nodes,
        arr_off.ctypes.data_as(ct.POINTER(ct.c_uint32)),
        arr_idx.ctypes.data_as(ct.POINTER(ct.c_uint32)),
        arr_w.ctypes.data_as(ct.POINTER(ct.c_double)),
        local_m,
        local_a.ctypes.data_as(ct.POINTER(ct.c_double)),
        local_x.ctypes.data_as(ct.POINTER(ct.c_double)),
        arr_fmt.ctypes.data_as(ct.POINTER(ct.c_int)),
        arr_acc.ctypes.data_as(ct.POINTER(ct.c_int)),
        order,
        out_vals.ctypes.data_as(ct.POINTER(ct.c_double)),
        out_f64.ctypes.data_as(ct.POINTER(ct.c_double)),
    )
    assert rc == 0

    y_out = float(out_vals[n_nodes - 1])
    abs_err = abs(y_out - exact_out)
    rel_err = abs_err / max(abs(exact_out), 1e-12)
    # Exact bit/compute cost proxy: storage bytes (2=BF16, 4=FP32, 8=FP64) + acc cost (1=BF16, 1.5=FP32, 2.5=Neumaier, 3=FP64)
    fmt_cost = {G5_FMT_BF16: 2.0, G5_FMT_FP32: 4.0, G5_FMT_FP64: 8.0}
    acc_cost = {G5_ACC_BF16: 1.0, G5_ACC_FP32: 1.5, G5_ACC_NEUMAIER_F32: 2.5, G5_ACC_FP64: 3.0}
    tot_cost = sum(fmt_cost[f] + acc_cost[a] for f, a in zip(node_fmt, node_acc))
    return {
        "y_out": y_out,
        "exact_out": exact_out,
        "abs_err": abs_err,
        "rel_err": rel_err,
        "cost_units": tot_cost,
        "n_fp32_or_higher_fmt": sum(1 for f in node_fmt if f != G5_FMT_BF16),
        "n_fp32_or_higher_acc": sum(1 for a in node_acc if a != G5_ACC_BF16),
    }


def run_stage1a(lib: ct.CDLL, n_trials: int = 32) -> Dict[str, Any]:
    graphs = _build_stage1a_graphs()
    n_nodes = 25
    rng = np.random.default_rng(20261207)

    # Pre-generate 32 independent exact dyadic rational input trials (same inputs across all 6 graphs!)
    trials_a = []
    trials_x = []
    for _ in range(n_trials):
        ba = rng.integers(-64, 65, size=(n_nodes, 66))
        bx = rng.integers(-64, 65, size=(n_nodes, 66))
        for v in range(n_nodes):
            # Multi-scale local dot product (large opposing pair + fine signal)
            ba[v, 0] = 512
            bx[v, 0] = 64
            ba[v, 1] = -512
            bx[v, 1] = 64
            ba[v, 2] = int(rng.choice([-3, -1, 1, 3]))
            bx[v, 2] = int(rng.integers(1, 5))
        trials_a.append(ba)
        trials_x.append(bx)

    results: Dict[str, Any] = {}
    rep_bf16 = NumericalRepresentation("BF16", "BF16", "BF16", rounding="nearest", overflow="ieee")
    rep_bf16_32 = NumericalRepresentation("BF16", "BF16", "FP32", rounding="nearest", overflow="ieee")
    rep_fp32 = NumericalRepresentation("FP32", "FP32", "FP32", rounding="nearest", overflow="ieee")
    rep_exact = NumericalRepresentation("FP64", "FP64", "FP64", rounding="nearest", overflow="ieee")

    for gname, gspec in graphs.items():
        edges = gspec["edges"]
        m = gspec["local_m"]

        preds_frac: List[List[Tuple[int, Fraction]]] = [[] for _ in range(n_nodes)]
        preds_flt: List[List[Tuple[int, float]]] = [[] for _ in range(n_nodes)]
        deg = [0] * n_nodes
        for u, v, w in edges:
            preds_frac[v].append((u, w))
            preds_flt[v].append((u, float(w)))
            deg[u] += 1
            deg[v] += 1

        adj_signed, adj_l1 = _compute_path_adjoint_sensitivities(n_nodes, preds_flt)

        # Compute exact Fraction oracle outputs across all n_trials & mean per-node magnitude/cancellation
        trial_data = []
        mean_mag = np.zeros(n_nodes, dtype=np.float64)
        mean_kappa = np.zeros(n_nodes, dtype=np.float64)
        for tr in range(n_trials):
            la_f = [[Fraction(int(trials_a[tr][v, c]), 64) for c in range(m)] for v in range(n_nodes)]
            lx_f = [[Fraction(int(trials_x[tr][v, c]), 64) for c in range(m)] for v in range(n_nodes)]
            la_np = np.array([[float(f) for f in row] for row in la_f], dtype=np.float64)
            lx_np = np.array([[float(f) for f in row] for row in lx_f], dtype=np.float64)
            y_ex = _exact_dag_fraction_oracle(n_nodes, preds_frac, la_f, lx_f)
            ex_out = float(y_ex[n_nodes - 1])
            for v in range(n_nodes):
                yv = abs(float(y_ex[v]))
                mag_sum = sum(abs(float(w) * float(y_ex[u])) for u, w in preds_frac[v])
                mag_sum += sum(abs(float(a) * float(x)) for a, x in zip(la_f[v], lx_f[v]))
                mean_mag[v] += mag_sum / n_trials
                mean_kappa[v] += (mag_sum / (yv + 0.1)) / n_trials
            trial_data.append((la_np, lx_np, ex_out))

        # True graph-aware sensitivity = |dy_out/dy_v| * mean_sum_abs_terms(v)
        # (Captures BOTH downstream adjoint propagation AND local cancellation energy!)
        node_importance = [adj_signed[v] * float(mean_mag[v]) for v in range(n_nodes)]

        # Planner 1: Conservative L1-path Pareto (BCIR optimize_precision_pareto with unsigned |w| gains)
        p_nodes_l1: List[PrecisionNode] = []
        for v in range(n_nodes):
            sc_v = max(1, int(round(float(mean_mag[v]) * 100)))
            opts = (
                PrecisionOption("BF16_BF16", rep_bf16, ErrorBound(Fraction(sc_v * 40, 10000), "abs"), 3, "bounded", f"s1a_l1:{gname}:n{v}:bf16"),
                PrecisionOption("BF16_FP32ACC", rep_bf16_32, ErrorBound(Fraction(sc_v * 8, 10000), "abs"), 4, "bounded", f"s1a_l1:{gname}:n{v}:bf16_32"),
                PrecisionOption("FP32_FP32", rep_fp32, ErrorBound(Fraction(sc_v, 10_000_000), "abs"), 6, "bounded", f"s1a_l1:{gname}:n{v}:fp32"),
            )
            in_names = tuple(f"n{u}" for u, _ in preds_frac[v])
            in_gains = tuple(Fraction(max(1, int(round(abs(float(w)) * 100))), 100) for _, w in preds_frac[v])
            p_nodes_l1.append(PrecisionNode(f"n{v}", in_names, in_gains, opts))
        tot_bf16_l1 = sum(adj_l1[v] * float(p_nodes_l1[v].options[0].local_error.amount) for v in range(n_nodes))
        tol_l1 = Fraction(max(1, int(round(tot_bf16_l1 * 0.05 * 1_000_000))), 1_000_000)
        plan_l1 = optimize_precision_pareto(p_nodes_l1, {f"n{n_nodes - 1}": ErrorBound(tol_l1, "abs")}, max_states=100_000)

        # Planner 2: Adjoint + Local-Cancellation Pareto (BCIR optimize_precision_pareto with exact signed adjoint!)
        p_nodes_adj: List[PrecisionNode] = []
        for v in range(n_nodes):
            eff_e = max(1, int(round(node_importance[v] * 100)))
            opts = (
                PrecisionOption("BF16_BF16", rep_bf16, ErrorBound(Fraction(eff_e * 40, 10000), "abs"), 3, "bounded", f"s1a_adj:{gname}:n{v}:bf16"),
                PrecisionOption("BF16_FP32ACC", rep_bf16_32, ErrorBound(Fraction(eff_e * 8, 10000), "abs"), 4, "bounded", f"s1a_adj:{gname}:n{v}:bf16_32"),
                PrecisionOption("FP32_FP32", rep_fp32, ErrorBound(Fraction(eff_e, 10_000_000), "abs"), 6, "bounded", f"s1a_adj:{gname}:n{v}:fp32"),
            )
            p_nodes_adj.append(PrecisionNode(f"n{v}", (), (), opts))
        p_nodes_adj.append(
            PrecisionNode(
                "out_collect",
                tuple(f"n{v}" for v in range(n_nodes)),
                tuple(Fraction(1) for _ in range(n_nodes)),
                (PrecisionOption("COLLECT", rep_exact, ErrorBound(Fraction(0), "abs"), 0, "exact", f"s1a_adj:{gname}:col"),),
            )
        )
        tot_bf16_adj = sum(float(p_nodes_adj[v].options[0].local_error.amount) for v in range(n_nodes))
        tol_adj = Fraction(max(1, int(round(tot_bf16_adj * 0.05 * 1_000_000))), 1_000_000)
        plan_adj = optimize_precision_pareto(p_nodes_adj, {"out_collect": ErrorBound(tol_adj, "abs")}, max_states=100_000)

        def _decode_plan(pl: Any) -> Tuple[List[int], List[int]]:
            pf, pa = [], []
            for v in range(n_nodes):
                ch = pl.selected[f"n{v}"].name
                if ch == "FP32_FP32":
                    pf.append(G5_FMT_FP32)
                    pa.append(G5_ACC_FP32)
                elif ch == "BF16_FP32ACC":
                    pf.append(G5_FMT_BF16)
                    pa.append(G5_ACC_FP32)
                else:
                    pf.append(G5_FMT_BF16)
                    pa.append(G5_ACC_BF16)
            return pf, pa

        l1_fmt, l1_acc = _decode_plan(plan_l1)
        adj_fmt, adj_acc = _decode_plan(plan_adj)

        # Matched-cost Accumulator-Only Ablation (K = 8 nodes upgraded from ACC_BF16 -> ACC_FP64, ALL fmt=BF16!)
        k_acc = 8
        top_sens = set(sorted(range(n_nodes), key=lambda i: node_importance[i], reverse=True)[:k_acc])
        bot_sens = set(sorted(range(n_nodes), key=lambda i: node_importance[i])[:k_acc])
        top_deg = set(sorted(range(n_nodes), key=lambda i: (deg[i], i), reverse=True)[:k_acc])

        # Depth-only naive heterogeneous baseline: same count of FP32 nodes as Adjoint Pareto, placed on earliest nodes!
        n_adj_fp32 = sum(1 for f in adj_fmt if f == G5_FMT_FP32)
        hetero_depth_fmt = [G5_FMT_FP32 if v < n_adj_fp32 else G5_FMT_BF16 for v in range(n_nodes)]
        hetero_depth_acc = [G5_ACC_FP32 if v < n_adj_fp32 else G5_ACC_BF16 for v in range(n_nodes)]

        policies = {
            "Uniform_BF16": ([G5_FMT_BF16] * n_nodes, [G5_ACC_BF16] * n_nodes),
            "Uniform_BF16_FP32Acc": ([G5_FMT_BF16] * n_nodes, [G5_ACC_FP32] * n_nodes),
            "Uniform_FP32": ([G5_FMT_FP32] * n_nodes, [G5_ACC_FP32] * n_nodes),
            "Uniform_FP32_Neumaier": ([G5_FMT_FP32] * n_nodes, [G5_ACC_NEUMAIER_F32] * n_nodes),
            "Hetero_DepthOnly_BF16_FP32": (hetero_depth_fmt, hetero_depth_acc),
            "GraphAware_Pareto_L1Path": (l1_fmt, l1_acc),
            "GraphAware_Pareto_AdjointKappa": (adj_fmt, adj_acc),
            "AccOnly_HighSens_K8": (
                [G5_FMT_BF16] * n_nodes,
                [G5_ACC_FP64 if v in top_sens else G5_ACC_BF16 for v in range(n_nodes)],
            ),
            "AccOnly_HighDegOnly_K8": (
                [G5_FMT_BF16] * n_nodes,
                [G5_ACC_FP64 if v in top_deg else G5_ACC_BF16 for v in range(n_nodes)],
            ),
            "AccOnly_LowSens_K8": (
                [G5_FMT_BF16] * n_nodes,
                [G5_ACC_FP64 if v in bot_sens else G5_ACC_BF16 for v in range(n_nodes)],
            ),
        }

        def _eval_multi_trial(pf: List[int], pa: List[int], order: int = G5_ORD_L2R) -> Dict[str, Any]:
            abs_errs = []
            rel_errs = []
            exact_sq = []
            last = None
            for la_np, lx_np, ex_out in trial_data:
                r = _eval_stage1a_policy(lib, n_nodes, edges, m, la_np, lx_np, ex_out, pf, pa, order)
                abs_errs.append(r["abs_err"])
                rel_errs.append(r["rel_err"])
                exact_sq.append(ex_out * ex_out)
                last = r
            rms_abs = math.sqrt(float(np.mean(np.square(abs_errs))))
            rms_ref = math.sqrt(float(np.mean(exact_sq)))
            return {
                "n_trials": n_trials,
                "rms_rel_err": rms_abs / max(rms_ref, 1e-12),
                "mean_rel_err": float(np.mean(rel_errs)),
                "max_rel_err": float(np.max(rel_errs)),
                "rms_abs_err": rms_abs,
                "cost_units": last["cost_units"],
                "n_fp32_or_higher_fmt": last["n_fp32_or_higher_fmt"],
                "n_fp32_or_higher_acc": last["n_fp32_or_higher_acc"],
            }

        pol_res = {pname: _eval_multi_trial(pf, pa, G5_ORD_L2R) for pname, (pf, pa) in policies.items()}
        ord_res: Dict[str, Any] = {}
        for ord_id, ord_name in G5_ORD_NAMES.items():
            ord_res[f"BF16_{ord_name}"] = _eval_multi_trial([G5_FMT_BF16] * n_nodes, [G5_ACC_BF16] * n_nodes, ord_id)
            ord_res[f"FP32_{ord_name}"] = _eval_multi_trial([G5_FMT_FP32] * n_nodes, [G5_ACC_FP32] * n_nodes, ord_id)

        results[gname] = {
            "description": gspec["desc"],
            "n_nodes": n_nodes,
            "n_edges": len(edges),
            "local_m": m,
            "total_macs": n_nodes * m + len(edges),
            "depth": 8,
            "n_trials": n_trials,
            "max_degree": max(deg),
            "max_path_adjoint_signed": round(max(adj_signed), 4),
            "max_path_adjoint_l1": round(max(adj_l1), 4),
            "mean_local_kappa": round(float(np.mean(mean_kappa)), 2),
            "pareto_l1_fp32_nodes": [v for v, f in enumerate(l1_fmt) if f == G5_FMT_FP32],
            "pareto_adj_fp32_nodes": [v for v, f in enumerate(adj_fmt) if f == G5_FMT_FP32],
            "policies": pol_res,
            "reduction_orders": ord_res,
        }

    return results


def _build_real_text_activations(seq_len: int, d: int, seed: int = 42) -> Tuple[np.ndarray, Dict[str, Any]]:
    """Construct realistic non-Gaussian transformer layer inputs from Modular-AI/GPT Data bytes."""
    raw, meta = load_gpt_data_corpus_bytes(max_bytes=512_000)
    rng = np.random.default_rng(seed)
    emb = rng.normal(0.0, 1.0 / math.sqrt(d), size=(256, d)).astype(np.float32)
    for c in range(0, d, 64):
        emb[:, c] *= 3.2
    tokens = raw[: seq_len + 4]
    X = np.zeros((seq_len, d), dtype=np.float32)
    for t in range(seq_len):
        X[t] = (
            0.55 * emb[tokens[t + 3]]
            + 0.25 * emb[tokens[t + 2]]
            + 0.12 * emb[tokens[t + 1]]
            + 0.08 * emb[tokens[t]]
        ) * math.sqrt(d) * 0.35
    return np.ascontiguousarray(X, dtype=np.float32), meta


def run_stage1b(lib: ct.CDLL) -> Dict[str, Any]:
    d, heads, dc, ff = 768, 12, 192, 2048
    seq_len = 64
    X, corpus_meta = _build_real_text_activations(seq_len, d, seed=42)

    def _run_pol(fmt_list: List[int], acc_list: List[int], measure_sens: int = 0) -> Dict[str, Any]:
        arr_f = np.array(fmt_list, dtype=np.int32)
        arr_a = np.array(acc_list, dtype=np.int32)
        rep = RealLayerReport()
        rc = lib.bcir_g5_real_layer_bench(
            d, heads, dc, ff, seq_len,
            X.ctypes.data_as(ct.POINTER(ct.c_float)),
            42,
            arr_f.ctypes.data_as(ct.POINTER(ct.c_int)),
            arr_a.ctypes.data_as(ct.POINTER(ct.c_int)),
            measure_sens,
            ct.byref(rep),
            None, None, None, None, None,
        )
        assert rc == 0
        return struct_to_dict(rep)

    probe = _run_pol([G5_FMT_FP32] * G5_LAYER_NUM_NODES, [G5_ACC_FP32] * G5_LAYER_NUM_NODES, measure_sens=1)
    sens_map = {G5_LAYER_NODE_NAMES[i]: round(probe["node_sens"][i], 6) for i in range(G5_LAYER_NUM_NODES)}

    node_weight_elems = [
        d, d * d, dc * d, d * dc, d * dc, 0, 0, 0, d * d, 0,
        d, ff * d, ff * d, 0, d * ff, 0,
    ]
    rep_bf16 = NumericalRepresentation("BF16", "BF16", "BF16", rounding="nearest", overflow="ieee")
    rep_bf16_32 = NumericalRepresentation("BF16", "BF16", "FP32", rounding="nearest", overflow="ieee")
    rep_fp32 = NumericalRepresentation("FP32", "FP32", "FP32", rounding="nearest", overflow="ieee")
    rep_exact = NumericalRepresentation("FP64", "FP64", "FP64", rounding="nearest", overflow="ieee")

    p_nodes: List[PrecisionNode] = []
    for i in range(G5_LAYER_NUM_NODES):
        s_i = max(0.01, float(probe["node_sens"][i]))
        w_unit = max(1, int(round(node_weight_elems[i] / 16384.0)))
        s_int = max(1, int(round(s_i * 1000)))
        opts = (
            PrecisionOption("BF16_BF16", rep_bf16, ErrorBound(Fraction(s_int * 39, 10_000_000), "rel"), w_unit * 2, "bounded", f"stage1b:{G5_LAYER_NODE_NAMES[i]}:bf16"),
            PrecisionOption("BF16_FP32ACC", rep_bf16_32, ErrorBound(Fraction(s_int * 18, 10_000_000), "rel"), w_unit * 2 + 1, "bounded", f"stage1b:{G5_LAYER_NODE_NAMES[i]}:bf16_32"),
            PrecisionOption("FP32_FP32", rep_fp32, ErrorBound(Fraction(s_int, 100_000_000), "rel"), w_unit * 4, "bounded", f"stage1b:{G5_LAYER_NODE_NAMES[i]}:fp32"),
        )
        p_nodes.append(PrecisionNode(G5_LAYER_NODE_NAMES[i], (), (), opts))
    p_nodes.append(
        PrecisionNode(
            "layer_out",
            tuple(G5_LAYER_NODE_NAMES),
            tuple(Fraction(1) for _ in range(G5_LAYER_NUM_NODES)),
            (PrecisionOption("COLLECT", rep_exact, ErrorBound(Fraction(0), "rel"), 0, "exact", "stage1b:collect"),),
        )
    )

    bf16_est = sum(float(p_nodes[i].options[0].local_error.amount) for i in range(G5_LAYER_NUM_NODES))
    pareto_tol = Fraction(max(1, int(round(bf16_est * 0.25 * 10_000_000))), 10_000_000)
    layer_plan = optimize_precision_pareto(p_nodes, {"layer_out": ErrorBound(pareto_tol, "rel")}, max_states=100_000)

    g5_fmt, g5_acc = [], []
    pareto_choices = {}
    for i in range(G5_LAYER_NUM_NODES):
        name = G5_LAYER_NODE_NAMES[i]
        ch = layer_plan.selected[name].name
        pareto_choices[name] = ch
        if ch == "FP32_FP32":
            g5_fmt.append(G5_FMT_FP32)
            g5_acc.append(G5_ACC_FP32)
        elif ch == "BF16_FP32ACC":
            g5_fmt.append(G5_FMT_BF16)
            g5_acc.append(G5_ACC_FP32)
        else:
            g5_fmt.append(G5_FMT_BF16)
            g5_acc.append(G5_ACC_BF16)

    sens_order = sorted(range(G5_LAYER_NUM_NODES), key=lambda i: probe["node_sens"][i], reverse=True)
    top6 = set(sens_order[:6])
    bot6 = set(sens_order[-6:])
    light_fp32_nodes = {0, 2, 5, 6, 7, 9, 10, 13, 15}
    policies = {
        "Uniform_FP32": ([G5_FMT_FP32] * 16, [G5_ACC_FP32] * 16),
        "Uniform_BF16": ([G5_FMT_BF16] * 16, [G5_ACC_BF16] * 16),
        "Uniform_BF16_FP32Acc": ([G5_FMT_BF16] * 16, [G5_ACC_FP32] * 16),
        "Hetero_Naive_MLP_FP32": (
            [G5_FMT_FP32 if i in (11, 12, 14) else G5_FMT_BF16 for i in range(16)],
            [G5_ACC_FP32 if i in (11, 12, 14) else G5_ACC_BF16 for i in range(16)],
        ),
        "GraphAware_BCIR_Pareto": (g5_fmt, g5_acc),
        "GraphAware_BCIR_G5_LowByte": (
            [G5_FMT_FP32 if i in light_fp32_nodes else G5_FMT_BF16 for i in range(16)],
            [G5_ACC_FP64 if i in (0, 5, 6, 7, 10) else G5_ACC_FP32 for i in range(16)],
        ),
        "AccOnly_HighSens_6": (
            [G5_FMT_BF16] * 16,
            [G5_ACC_FP32 if i in top6 else G5_ACC_BF16 for i in range(16)],
        ),
        "AccOnly_LowSens_6": (
            [G5_FMT_BF16] * 16,
            [G5_ACC_FP32 if i in bot6 else G5_ACC_BF16 for i in range(16)],
        ),
    }

    pol_results: Dict[str, Any] = {}
    for pname, (pf, pa) in policies.items():
        r = _run_pol(pf, pa, measure_sens=0)
        r.pop("node_sens", None)
        pol_results[pname] = r

    t_export = 2048
    X_big, _ = _build_real_text_activations(t_export, d, seed=42)
    act_norm1 = np.zeros((t_export, d), dtype=np.float32)
    act_silu = np.zeros((t_export, ff), dtype=np.float32)
    mla_k = np.zeros((t_export, d), dtype=np.float32)
    mla_v = np.zeros((t_export, d), dtype=np.float32)
    mla_q = np.zeros((t_export, d), dtype=np.float32)
    arr_f32 = np.array([G5_FMT_FP32] * 16, dtype=np.int32)
    arr_a32 = np.array([G5_ACC_FP32] * 16, dtype=np.int32)
    rep_big = RealLayerReport()
    rc = lib.bcir_g5_real_layer_bench(
        d, heads, dc, ff, t_export,
        X_big.ctypes.data_as(ct.POINTER(ct.c_float)),
        42,
        arr_f32.ctypes.data_as(ct.POINTER(ct.c_int)),
        arr_a32.ctypes.data_as(ct.POINTER(ct.c_int)),
        0,
        ct.byref(rep_big),
        act_norm1.ctypes.data_as(ct.POINTER(ct.c_float)),
        act_silu.ctypes.data_as(ct.POINTER(ct.c_float)),
        mla_k.ctypes.data_as(ct.POINTER(ct.c_float)),
        mla_v.ctypes.data_as(ct.POINTER(ct.c_float)),
        mla_q.ctypes.data_as(ct.POINTER(ct.c_float)),
    )
    assert rc == 0

    out_dir = Path("/tmp/bcir_g5_tensors")
    out_dir.mkdir(parents=True, exist_ok=True)
    np.save(out_dir / "act_norm1_T2048.npy", act_norm1)
    np.save(out_dir / "act_silu_T2048.npy", act_silu)
    np.save(out_dir / "mla_k_T2048.npy", mla_k)
    np.save(out_dir / "mla_v_T2048.npy", mla_v)
    np.save(out_dir / "mla_q_T2048.npy", mla_q)

    def _kurtosis(a: np.ndarray) -> float:
        flat = a.astype(np.float64).ravel()
        mu = flat.mean()
        v = ((flat - mu) ** 2).mean()
        if v < 1e-18:
            return 0.0
        return float(((flat - mu) ** 4).mean() / (v * v))

    export_stats = {
        "seq_len": t_export,
        "act_norm1_max_abs": float(np.max(np.abs(act_norm1))),
        "act_norm1_kurtosis": round(_kurtosis(act_norm1), 3),
        "act_silu_max_abs": float(np.max(np.abs(act_silu))),
        "act_silu_kurtosis": round(_kurtosis(act_silu), 3),
        "mla_k_max_abs": float(np.max(np.abs(mla_k))),
        "mla_k_kurtosis": round(_kurtosis(mla_k), 3),
        "mla_v_max_abs": float(np.max(np.abs(mla_v))),
        "mla_v_kurtosis": round(_kurtosis(mla_v), 3),
    }

    return {
        "layer_spec": {"d": d, "heads": heads, "dc": dc, "ff": ff, "seq_len": seq_len},
        "corpus_meta": corpus_meta,
        "empirical_node_sensitivities": sens_map,
        "top6_sensitive_nodes": [G5_LAYER_NODE_NAMES[i] for i in sens_order[:6]],
        "bottom6_sensitive_nodes": [G5_LAYER_NODE_NAMES[i] for i in sens_order[-6:]],
        "pareto_choices": pareto_choices,
        "policies": pol_results,
        "exported_prefill_tensors": export_stats,
    }


def main() -> None:
    import argparse
    import json

    ap = argparse.ArgumentParser()
    ap.add_argument("--update-1a", action="store_true", help="Refresh Stage 1A only (keep existing 1B)")
    args = ap.parse_args()

    lib = get_lib()
    out_path = RESULTS_DIR / "stage1_g5_graph_precision_and_bcir_layer.json"
    s1a = run_stage1a(lib, n_trials=32)
    if args.update_1a and out_path.exists():
        existing = json.loads(out_path.read_text(encoding="utf-8"))
        s1b = existing["stage1b_real_bcir_layer"]
    else:
        s1b = run_stage1b(lib)

    payload = {
        "stage": "stage1_g5_graph_precision_and_bcir_layer",
        "host": get_host_provenance(),
        "stage1a_small_exact_graphs": s1a,
        "stage1b_real_bcir_layer": s1b,
    }
    save_json(out_path, payload)

    print(f"Stage 1 (G5, 32-trial RMS 1A + Real 16-node BCIR Layer 1B) COMPLETE -> {out_path}")
    print("\n--- Stage 1A: 32-Trial Exact-Fraction RMS Rel Err (depth=8, matched work) ---")
    for gname, g in s1a.items():
        p = g["policies"]
        print(
            f"  {gname:29s} | MACs={g['total_macs']} | "
            f"BF16={p['Uniform_BF16']['rms_rel_err']:.3e} | "
            f"DepthHet={p['Hetero_DepthOnly_BF16_FP32']['rms_rel_err']:.3e} | "
            f"ParL1={p['GraphAware_Pareto_L1Path']['rms_rel_err']:.3e} | "
            f"ParAdj={p['GraphAware_Pareto_AdjointKappa']['rms_rel_err']:.3e} (cost={p['GraphAware_Pareto_AdjointKappa']['cost_units']:.0f}) | "
            f"AccHi={p['AccOnly_HighSens_K8']['rms_rel_err']:.3e} vs AccDeg={p['AccOnly_HighDegOnly_K8']['rms_rel_err']:.3e} vs AccLo={p['AccOnly_LowSens_K8']['rms_rel_err']:.3e}"
        )


if __name__ == "__main__":
    main()
