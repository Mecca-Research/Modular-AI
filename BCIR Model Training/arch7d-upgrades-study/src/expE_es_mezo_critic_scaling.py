#!/usr/bin/env python3
"""Experiment E (Upgrade 6):
  Part E1 — Forward-Only ES (arXiv:2509.24372) & MeZO (arXiv:2305.17333) on low-dim
            Tier 2 surfaces (L3.bg + final_norm = 520 params = 0.0052% of 10M, inside
            inference-only RAM with 0 backward passes) vs Matched-Budget Test-Time
            Search Control (Best-of-K verifier-guided decoding, Wang arXiv:2607.12227),
            plus forward-only ES on established COMP-1 1-bit MLP scale gains.
  Part E2 — Deterministic Idea-Level Critic pre-screening (Bai arXiv:2610.08993) trained
            strictly on D1..D3 CIG attempt features and evaluated on held-out D4 COMP-1.
"""
from __future__ import annotations

import ctypes as ct
import math
import time
from typing import Any, Dict, List, Tuple

import numpy as np

from common_upgrades import (
    CKPT_10M_Q8,
    OPT_Q8_MUON_BF16_GRAD,
    RESULTS_DIR,
    Abi6UpgradesModel,
    SspConfig,
    StatefulV2,
    apply_established_comp1,
    decode_bcirq8_ckpt,
    load_wikitext_bytes,
    make_arch7d_10m_spec,
    make_eval_seqs,
    make_prompt_set,
    score_rollouts,
    write_csv,
    write_json,
)


def extract_surface_vec(w: np.ndarray, slices: List[Tuple[int, int]]) -> np.ndarray:
    return np.concatenate([w[off : off + ln].copy() for off, ln in slices]).astype(np.float64)


def write_surface_vec(w_base: np.ndarray, slices: List[Tuple[int, int]], vec: np.ndarray) -> np.ndarray:
    w = w_base.copy()
    p = 0
    for off, ln in slices:
        w[off : off + ln] = vec[p : p + ln].astype(np.float32)
        p += ln
    return w


def eval_ce_single_pass(st: StatefulV2, ce_seqs: np.ndarray) -> float:
    """Exact single-pass teacher-forced CE (avoids 2x pass in eval_ce_kl when ssp is None)."""
    n_s, s_len = ce_seqs.shape
    ce_s = 0.0
    cnt = 0
    for i in range(n_s):
        st.reset()
        for t in range(s_len - 1):
            lg = st.step(int(ce_seqs[i, t])).astype(np.float64)
            mx = float(np.max(lg))
            lse = mx + math.log(float(np.sum(np.exp(lg - mx))))
            ce_s += lse - float(lg[int(ce_seqs[i, t + 1])])
            cnt += 1
    return ce_s / max(1, cnt)


def eval_objective(
    model: Abi6UpgradesModel,
    st: StatefulV2,
    w_cand: np.ndarray,
    prompts: np.ndarray,
    ce_seqs: np.ndarray,
    base_ce: float,
    gen_len: int = 48,
) -> Dict[str, float]:
    model.set_weights(w_cand)
    st.sync_weights()
    ot, _, _ = st.generate_batch(prompts, gen_len=gen_len, ssp=None)
    sc = score_rollouts(ot, int(prompts.shape[1]))
    ce = eval_ce_single_pass(st, ce_seqs)
    ce_pen = 30.0 * max(0.0, ce - base_ce - 0.04)
    obj = sc["score"] - ce_pen
    return {"obj": float(obj), "score": float(sc["score"]), "loop_rate": float(sc["loop_rate"]), "dist4": float(sc["dist4"]), "ce": float(ce)}


def compute_seq_logits(model: Abi6UpgradesModel, w: np.ndarray, eval_seqs: np.ndarray) -> np.ndarray:
    n_s, s_len = eval_seqs.shape
    model.set_weights(w)
    with StatefulV2(model, max_seq=256) as st:
        logits = np.empty((n_s, s_len - 1, model.spec.vocab), dtype=np.float32)
        for i in range(n_s):
            st.reset()
            for t in range(s_len - 1):
                logits[i, t] = st.step(int(eval_seqs[i, t]))
    return logits


def eval_kl_vs_base_weights(
    model: Abi6UpgradesModel,
    w_base: np.ndarray,
    w_cand: np.ndarray,
    eval_seqs: np.ndarray,
    base_logits: np.ndarray | None = None,
) -> Dict[str, float]:
    """Exact teacher-forced CE delta and KL(p_base || p_cand) on untouched test sequences."""
    n_s, s_len = eval_seqs.shape
    if base_logits is None:
        base_logits = compute_seq_logits(model, w_base, eval_seqs)
    cand_logits = base_logits if (w_cand is w_base) else compute_seq_logits(model, w_cand, eval_seqs)

    ce_b = ce_c = kl_s = 0.0
    cnt = 0
    for i in range(n_s):
        for t in range(s_len - 1):
            y = int(eval_seqs[i, t + 1])
            lb = base_logits[i, t].astype(np.float64)
            lc = cand_logits[i, t].astype(np.float64)
            lb -= np.max(lb)
            lc -= np.max(lc)
            lseb = math.log(float(np.sum(np.exp(lb))))
            lsec = math.log(float(np.sum(np.exp(lc))))
            log_pb = lb - lseb
            log_pc = lc - lsec
            pb = np.exp(log_pb)
            ce_b += float(-log_pb[y])
            ce_c += float(-log_pc[y])
            kl_s += float(np.sum(pb * (log_pb - log_pc)))
            cnt += 1
    return {
        "ce_base": round(ce_b / cnt, 5),
        "ce_cand": round(ce_c / cnt, 5),
        "delta_ce": round((ce_c - ce_b) / cnt, 5),
        "kl": round(kl_s / cnt, 6),
    }


def run_part_e1_es_mezo_vs_search(
    model: Abi6UpgradesModel,
    w_base: np.ndarray,
    w_comp1: np.ndarray,
    va: np.ndarray,
    te: np.ndarray,
    e1_state: Dict[str, Any],
    submode: str = "all",
) -> Dict[str, Any]:
    evolve_prompts = make_prompt_set(va, n_prompts=12, prompt_len=64, seed=7101)
    test_prompts = make_prompt_set(te, n_prompts=24, prompt_len=64, seed=7201)
    evolve_ce_seqs = make_eval_seqs(va, n_seqs=4, seq_len=64, seed=7102)
    test_ce_seqs = make_eval_seqs(te, n_seqs=12, seq_len=96, seed=7202)

    tinfos = model.tensor_infos()
    bg_ti = next(t for t in tinfos if t["name"] == "L3.bg")
    fn_ti = next(t for t in tinfos if t["name"] == "final_norm")
    # Tier 2 low-dim surface: L3.bg (8) + final_norm (512) = 520 params (0.0052% of 10.04M)
    slices = [(bg_ti["offset"], bg_ti["rows"] * bg_ti["cols"]), (fn_ti["offset"], fn_ti["rows"] * fn_ti["cols"])]
    d_surf = sum(ln for _, ln in slices)
    theta0 = extract_surface_vec(w_base, slices)

    # Scale mask: L3.bg logits tolerate larger sigma (0.35), final_norm gains tolerate ~0.04
    scale_vec = np.concatenate([np.full(8, 0.35), np.full(512, 0.04)])
    budget_evals = 32  # Strict matched forward-only rollout budget across Random / MeZO / ES

    e1_state.setdefault("rows_by_arm", {})

    with StatefulV2(model, max_seq=256) as st:
        base_ev = eval_objective(model, st, w_base, evolve_prompts, evolve_ce_seqs, base_ce=10.0, gen_len=48)
        base_ce_ev = base_ev["ce"]

        def _eval_and_store(name: str, w_c: np.ndarray, ref_w: np.ndarray, ref_logits: np.ndarray, evals_u: int, opt_s: float, mem_mode: str) -> None:
            model.set_weights(w_c)
            st.sync_weights()
            t_g0 = time.perf_counter()
            ot, _, _ = st.generate_batch(test_prompts, gen_len=64, ssp=None)
            inf_ms = (time.perf_counter() - t_g0) * 1000.0 / len(test_prompts)
            sc = score_rollouts(ot, 64)
            cekl = eval_kl_vs_base_weights(model, ref_w, w_c, test_ce_seqs, base_logits=ref_logits)
            row = {
                "arm": name,
                "test_score": round(sc["score"], 3),
                "loop_rate_pct": round(sc["loop_rate"] * 100.0, 2),
                "dist4": round(sc["dist4"], 4),
                "delta_ce": cekl["delta_ce"],
                "kl_vs_base": cekl["kl"],
                "evolve_rollouts": evals_u,
                "opt_wall_s": round(opt_s, 2),
                "test_ms_per_prompt": round(inf_ms, 2),
                "memory_regime": mem_mode,
            }
            e1_state["rows_by_arm"][name] = row
            print(f"[E1] {name:28s} test_score={row['test_score']:6.2f} loop={row['loop_rate_pct']:5.1f}% dCE={row['delta_ce']:+.5f} KL={row['kl_vs_base']:.5f} inf_ms={row['test_ms_per_prompt']:.1f}", flush=True)

        if submode in ("e1a", "e1", "all"):
            q8_test_logits = compute_seq_logits(model, w_base, test_ce_seqs)
            _eval_and_store("Clean_Base_Q8", w_base, w_base, q8_test_logits, 0, 0.0, "none")

            # 1. Random Search (32 probes)
            t_rs0 = time.perf_counter()
            rng_rs = np.random.default_rng(101)
            best_rs_theta = theta0.copy()
            best_rs_obj = base_ev["score"]
            for _ in range(budget_evals):
                cand_th = theta0 + scale_vec * rng_rs.standard_normal(d_surf)
                r = eval_objective(model, st, write_surface_vec(w_base, slices, cand_th), evolve_prompts, evolve_ce_seqs, base_ce_ev)
                if r["obj"] > best_rs_obj:
                    best_rs_obj = r["obj"]
                    best_rs_theta = cand_th
            rs_s = time.perf_counter() - t_rs0
            _eval_and_store("RandomSearch_LowDim520", write_surface_vec(w_base, slices, best_rs_theta), w_base, q8_test_logits, budget_evals, rs_s, "inference_only")

            # 2. MeZO (arXiv:2305.17333): 16 antithetic 2-point steps = 32 rollouts
            t_mz0 = time.perf_counter()
            rng_mz = np.random.default_rng(202)
            th_mz = theta0.copy()
            best_mz_theta = theta0.copy()
            best_mz_obj = base_ev["score"]
            mz_trace = []
            eps_mz = 0.50
            lr_mz = 0.015
            for _step in range(budget_evals // 2):
                z = rng_mz.choice([-1.0, 1.0], size=d_surf)
                th_p = th_mz + eps_mz * scale_vec * z
                th_m = th_mz - eps_mz * scale_vec * z
                rp = eval_objective(model, st, write_surface_vec(w_base, slices, th_p), evolve_prompts, evolve_ce_seqs, base_ce_ev)
                rm = eval_objective(model, st, write_surface_vec(w_base, slices, th_m), evolve_prompts, evolve_ce_seqs, base_ce_ev)
                for th_v, rv in ((th_p, rp), (th_m, rm)):
                    if rv["obj"] > best_mz_obj:
                        best_mz_obj = rv["obj"]
                        best_mz_theta = th_v.copy()
                proj_g = (rp["obj"] - rm["obj"]) / (2.0 * eps_mz)
                step_size = max(-0.4, min(0.4, lr_mz * proj_g))
                th_mz = th_mz + step_size * scale_vec * z
                mz_trace.append(round(max(rp["obj"], rm["obj"]), 3))
            mz_s = time.perf_counter() - t_mz0
            e1_state["mezo_evolve_trace"] = mz_trace
            _eval_and_store("MeZO_Antithetic_LowDim520", write_surface_vec(w_base, slices, best_mz_theta), w_base, q8_test_logits, budget_evals, mz_s, "inference_only")

        if submode in ("e1b", "e1", "all"):
            q8_test_logits = compute_seq_logits(model, w_base, test_ce_seqs)
            c1_test_logits = compute_seq_logits(model, w_comp1, test_ce_seqs)

            # 3. ES Antithetic (arXiv:2509.24372): 4 generations x 4 antithetic pairs = 32 rollouts
            t_es0 = time.perf_counter()
            rng_es = np.random.default_rng(303)
            th_es = theta0.copy()
            best_es_theta = theta0.copy()
            best_es_obj = base_ev["score"]
            es_trace = []
            n_gens, n_pairs = 4, 4
            sigma_es = 0.60
            alpha_es = 0.35
            for _gen in range(n_gens):
                zs = rng_es.standard_normal((n_pairs, d_surf))
                rewards = []
                signed_zs = []
                for k in range(n_pairs):
                    for sgn in (1.0, -1.0):
                        cand_th = th_es + sgn * sigma_es * scale_vec * zs[k]
                        r = eval_objective(model, st, write_surface_vec(w_base, slices, cand_th), evolve_prompts, evolve_ce_seqs, base_ce_ev)
                        rewards.append(r["obj"])
                        signed_zs.append(sgn * zs[k])
                        if r["obj"] > best_es_obj:
                            best_es_obj = r["obj"]
                            best_es_theta = cand_th.copy()
                rew_arr = np.array(rewards, dtype=np.float64)
                std_r = float(np.std(rew_arr))
                if std_r > 1e-6:
                    adv = (rew_arr - float(np.mean(rew_arr))) / std_r
                    grad_est = np.mean(adv[:, None] * np.array(signed_zs), axis=0)
                    th_es = th_es + alpha_es * scale_vec * grad_est
                es_trace.append(round(float(np.max(rew_arr)), 3))
            es_s = time.perf_counter() - t_es0
            e1_state["es_evolve_trace"] = es_trace
            _eval_and_store("ES_Antithetic_LowDim520", write_surface_vec(w_base, slices, best_es_theta), w_base, q8_test_logits, budget_evals, es_s, "inference_only")

        if submode in ("bestofk", "e1b", "e1", "all"):
            # 4. Matched-Budget Test-Time Search Baseline (Best-of-K, K=4 and K=8)
            model.set_weights(w_base)
            st.sync_weights()
            for k_cand in (4, 8):
                t_b0 = time.perf_counter()
                ot_bk, _vsc = st.generate_best_of_k(test_prompts, gen_len=64, k_candidates=k_cand, temperature=0.72, top_k=16, seed=888 + k_cand)
                inf_ms = (time.perf_counter() - t_b0) * 1000.0 / len(test_prompts)
                sc = score_rollouts(ot_bk, 64)
                arm_nm = f"TestTimeSearch_BestOf{k_cand}"
                row = {
                    "arm": arm_nm,
                    "test_score": round(sc["score"], 3),
                    "loop_rate_pct": round(sc["loop_rate"] * 100.0, 2),
                    "dist4": round(sc["dist4"], 4),
                    "delta_ce": 0.0,
                    "kl_vs_base": 0.0,
                    "evolve_rollouts": 0,
                    "opt_wall_s": 0.0,
                    "test_ms_per_prompt": round(inf_ms, 2),
                    "memory_regime": "inference_only_0_edits",
                }
                e1_state["rows_by_arm"][arm_nm] = row
                print(f"[E1] {arm_nm:28s} test_score={row['test_score']:6.2f} loop={row['loop_rate_pct']:5.1f}% dCE=+0.00000 KL=0.00000 inf_ms={row['test_ms_per_prompt']:.1f}", flush=True)

        if submode in ("e1b", "e1", "all"):

            # 5. Forward-only ES on established COMP-1 1-bit per-tensor MLP scale gains (12 scalars, 24 rollouts!)
            mlp_tis = [t for t in tinfos if t["region"] == 2 and min(t["rows"], t["cols"]) >= 512]
            n_mlp = len(mlp_tis)
            t_c10 = time.perf_counter()
            base_c1_ev = eval_objective(model, st, w_comp1, evolve_prompts, evolve_ce_seqs, base_ce=10.0, gen_len=48)
            base_c1_ce = base_c1_ev["ce"]
            rng_c1 = np.random.default_rng(404)
            g_cur = np.ones(n_mlp, dtype=np.float64)
            best_g_c1 = g_cur.copy()
            best_c1_obj = base_c1_ev["score"]

            def apply_mlp_gains(gains: np.ndarray) -> np.ndarray:
                w = w_comp1.copy()
                for idx, ti in enumerate(mlp_tis):
                    off, sz = ti["offset"], ti["rows"] * ti["cols"]
                    w[off : off + sz] *= float(gains[idx])
                return w

            for _gen in range(3):
                zs = rng_c1.standard_normal((4, n_mlp))
                rews, szs = [], []
                for k in range(4):
                    for sgn in (1.0, -1.0):
                        gc = np.clip(g_cur + sgn * 0.08 * zs[k], 0.70, 1.30)
                        r = eval_objective(model, st, apply_mlp_gains(gc), evolve_prompts, evolve_ce_seqs, base_c1_ce)
                        rews.append(r["obj"])
                        szs.append(sgn * zs[k])
                        if r["obj"] > best_c1_obj:
                            best_c1_obj = r["obj"]
                            best_g_c1 = gc.copy()
                ra = np.array(rews)
                if float(np.std(ra)) > 1e-6:
                    adv = (ra - float(np.mean(ra))) / float(np.std(ra))
                    g_cur = np.clip(g_cur + 0.05 * np.mean(adv[:, None] * np.array(szs), axis=0), 0.70, 1.30)
            c1_es_s = time.perf_counter() - t_c10
            e1_state["comp1_es_gains"] = [round(float(x), 4) for x in best_g_c1]

            _eval_and_store("COMP1_1bit_Base", w_comp1, w_comp1, c1_test_logits, 0, 0.0, "inference_only_comp1")
            _eval_and_store("COMP1_1bit_ES_12Scales", apply_mlp_gains(best_g_c1), w_comp1, c1_test_logits, 24, c1_es_s, "inference_only_comp1")

    arm_order = [
        "Clean_Base_Q8",
        "RandomSearch_LowDim520",
        "MeZO_Antithetic_LowDim520",
        "ES_Antithetic_LowDim520",
        "TestTimeSearch_BestOf4",
        "TestTimeSearch_BestOf8",
        "COMP1_1bit_Base",
        "COMP1_1bit_ES_12Scales",
    ]
    e1_state["surface_dim"] = d_surf
    e1_state["surface_pct_of_10m"] = round(100.0 * d_surf / model.n_params, 5)
    e1_state["matched_evolve_rollout_budget"] = budget_evals
    e1_state["results"] = [e1_state["rows_by_arm"][a] for a in arm_order if a in e1_state["rows_by_arm"]]
    return e1_state


def run_part_e2_idea_level_critic(
    model: Abi6UpgradesModel,
    w_q8: np.ndarray,
    w_comp1: np.ndarray,
    va: np.ndarray,
) -> Dict[str, Any]:
    """Idea-Level Critic Pre-Screening (Bai et al. arXiv:2610.08993):
    Train deterministic Ridge critic strictly on real C11 proposals across D1..D3 (60 real runs),
    evaluate ranking & verification speedup on strictly held-out D4 COMP-1 (20 real proposals).
    """
    rng = np.random.default_rng(20261128)
    # Generate 20 diverse structured intervention proposals spanning SSP, boundary, ngram, rep, traps
    proposals: List[Dict[str, float]] = []
    for i in range(20):
        proposals.append({
            "state_echo_damp": float(rng.choice([0.0, 0.2, 0.35, 0.5, 0.7])),
            "gdn_erase_shift": float(rng.choice([0.0, 0.4, 0.8, 1.2])),
            "mla_repeat_logit_bias": float(rng.choice([0.0, -1.0, -2.0, -3.0])),
            "ngram_block_penalty": float(rng.choice([0.0, 1.5, 3.0, 5.0])),
            "rep_penalty": float(rng.choice([1.0, 1.08, 1.20, 1.40, 2.10])),
            "presence_penalty": float(rng.choice([0.0, 0.25, 0.70, 1.80])),
            "final_norm_gain": float(rng.choice([0.70, 0.85, 1.00, 1.20, 1.60])),
        })

    def featurize(p: Dict[str, float], is_comp1: float, plen: float, struct_d: float) -> np.ndarray:
        rp_excess = max(0.0, p["rep_penalty"] - 1.5)
        gn_excess = abs(p["final_norm_gain"] - 1.0)
        return np.array([
            1.0,
            p["state_echo_damp"],
            p["gdn_erase_shift"],
            -p["mla_repeat_logit_bias"],
            p["ngram_block_penalty"] / 5.0,
            p["rep_penalty"] - 1.0,
            rp_excess * rp_excess,
            p["presence_penalty"],
            p["presence_penalty"] ** 2,
            p["final_norm_gain"] - 1.0,
            gn_excess * gn_excess,
            is_comp1,
            plen / 64.0,
            struct_d,
            is_comp1 * (p["final_norm_gain"] - 1.0),
            is_comp1 * (p["rep_penalty"] - 1.0),
        ], dtype=np.float64)

    domains_spec = [
        ("D1_Prose", "q8", make_prompt_set(va, 8, 64, seed=8101, structured=False), 0.0, 64.0, 0.03),
        ("D2_Structured", "q8", make_prompt_set(va, 8, 64, seed=8202, structured=True), 0.0, 64.0, 0.14),
        ("D3_ShortPrefix", "q8", make_prompt_set(va, 8, 32, seed=8303, structured=False), 0.0, 32.0, 0.03),
        ("D4_COMP1_HeldOut", "comp1", make_prompt_set(va, 8, 64, seed=8404, structured=False), 1.0, 64.0, 0.03),
    ]

    X_train, y_train = [], []
    X_test, y_test, test_times = [], [], []
    with StatefulV2(model, max_seq=256) as st:
        for dname, prec, pr, ic1, plen, sd in domains_spec:
            model.set_weights(w_comp1 if prec == "comp1" else w_q8)
            st.sync_weights()
            for prop in proposals:
                cfg = SspConfig()
                cfg.adaptive_echo_only = 1
                cfg.echo_ngram = 4
                cfg.echo_window = 48
                cfg.rep_window = 32
                cfg.state_echo_damp = prop["state_echo_damp"]
                cfg.gdn_erase_shift = prop["gdn_erase_shift"]
                cfg.mla_repeat_logit_bias = prop["mla_repeat_logit_bias"]
                cfg.ngram_block_penalty = prop["ngram_block_penalty"]
                cfg.rep_penalty = prop["rep_penalty"]
                cfg.presence_penalty = prop["presence_penalty"]
                cfg.final_norm_gain = prop["final_norm_gain"]
                t_e0 = time.perf_counter()
                ot, ent, _ = st.generate_batch(pr, gen_len=48, ssp=cfg)
                el = time.perf_counter() - t_e0
                sc = score_rollouts(ot, int(plen))
                adj = max(0.0, sc["score"] - max(0.0, (float(np.mean(ent)) - 1.85) * 35.0))
                fv = featurize(prop, ic1, plen, sd)
                if dname == "D4_COMP1_HeldOut":
                    X_test.append(fv)
                    y_test.append(adj)
                    test_times.append(el)
                else:
                    X_train.append(fv)
                    y_train.append(adj)

    Xtr = np.vstack(X_train)
    ytr = np.array(y_train, dtype=np.float64)
    Xte = np.vstack(X_test)
    yte = np.array(y_test, dtype=np.float64)

    # Closed-form Ridge regression critic (deterministic, <1 ms)
    t_fit0 = time.perf_counter()
    lam = 1.0
    reg = lam * np.eye(Xtr.shape[1])
    reg[0, 0] = 0.0
    w_critic = np.linalg.solve(Xtr.T @ Xtr + reg, Xtr.T @ ytr)
    pred_te = Xte @ w_critic
    critic_ms = (time.perf_counter() - t_fit0) * 1000.0

    # Tie-aware Spearman rank correlation on held-out D4 COMP-1 (handles ties & constant arrays)
    def average_ranks(vals: np.ndarray) -> np.ndarray:
        order = np.argsort(vals, kind="mergesort")
        sorted_v = vals[order]
        ranks = np.empty(len(vals), dtype=np.float64)
        i = 0
        n_v = len(vals)
        while i < n_v:
            j = i + 1
            while j < n_v and sorted_v[j] == sorted_v[i]:
                j += 1
            ranks[order[i:j]] = 0.5 * (i + j - 1)
            i = j
        return ranks

    r_true = average_ranks(yte)
    r_pred = average_ranks(pred_te)
    if float(np.std(r_true)) <= 1e-12 or float(np.std(r_pred)) <= 1e-12:
        spearman = 0.0
    else:
        spearman = float(np.corrcoef(r_true, r_pred)[0, 1])

    order_pred = np.argsort(-pred_te)
    oracle_best = float(np.max(yte))
    total_brute_s = float(np.sum(test_times))
    screen_rows = []
    for k in (3, 5, 8, 20):
        chosen = order_pred[:k]
        best_found = float(np.max(yte[chosen]))
        t_used = float(np.sum([test_times[i] for i in chosen]))
        screen_rows.append({
            "top_k_verified": k,
            "best_d4_score_found": round(best_found, 3),
            "pct_of_oracle_best": round(100.0 * best_found / max(oracle_best, 1e-6), 2),
            "c11_evals_saved_pct": round(100.0 * (1.0 - k / 20.0), 1),
            "verification_speedup_x": round(20.0 / float(k), 2),
            "verify_wall_s": round(t_used, 3),
        })
    print(f"[E2] Idea-Level Critic D4 held-out Spearman={spearman:.3f} critic_ms={critic_ms:.2f} top3={screen_rows[0]['best_d4_score_found']:.2f} vs oracle={oracle_best:.2f}")
    return {
        "train_proposals": int(len(ytr)),
        "heldout_d4_proposals": int(len(yte)),
        "critic_fit_score_ms": round(critic_ms, 3),
        "heldout_d4_spearman": round(spearman, 4),
        "heldout_d4_oracle_best": round(oracle_best, 3),
        "bruteforce_wall_s": round(total_brute_s, 3),
        "prescreening_curve": screen_rows,
    }


def main() -> None:
    import argparse
    import json

    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=("e1a", "e1b", "bestofk", "e1", "e2", "finalize", "all"), default="all")
    args = ap.parse_args()

    t0 = time.perf_counter()
    va = load_wikitext_bytes("validation")
    te = load_wikitext_bytes("test")
    partial_p = RESULTS_DIR / "expE_partial.json"
    state = json.loads(partial_p.read_text(encoding="utf-8")) if partial_p.exists() else {}

    sp10 = make_arch7d_10m_spec(batch=1, time_len=128, threads=2, skip_init=1)
    if args.only in ("e1a", "e1b", "bestofk", "e1", "e2", "all"):
        with Abi6UpgradesModel(sp10, opt_kind=OPT_Q8_MUON_BF16_GRAD) as m10:
            w_q8, _ = decode_bcirq8_ckpt(CKPT_10M_Q8, m10)
            w_comp1, _ = apply_established_comp1(m10, w_q8, rank=16, scale_bits=16)

            if args.only in ("e1a", "e1b", "bestofk", "e1", "all"):
                e1_st = state.get("part_e1", {})
                state["part_e1"] = run_part_e1_es_mezo_vs_search(m10, w_q8, w_comp1, va, te, e1_st, submode=args.only)
                write_json(partial_p, state)
            if args.only in ("e2", "all") and "part_e2" not in state:
                state["part_e2"] = run_part_e2_idea_level_critic(m10, w_q8, w_comp1, va)
                write_json(partial_p, state)

    if args.only in ("finalize", "all"):
        p1 = dict(state["part_e1"])
        p1.pop("rows_by_arm", None)
        out = {
            "experiment": "ExpE_Upgrade6_ForwardOnly_ES_MeZO_Critic_TestTimeSearch",
            "elapsed_s": round(time.perf_counter() - t0, 2),
            "part_e1_es_mezo_vs_search": p1,
            "part_e2_idea_level_critic": state["part_e2"],
        }
        write_json(RESULTS_DIR / "expE_es_mezo_critic_scaling.json", out)
        write_csv(RESULTS_DIR / "expE1_es_mezo_vs_search.csv", p1["results"])
        write_csv(RESULTS_DIR / "expE2_idea_critic.csv", state["part_e2"]["prescreening_curve"])
        partial_p.unlink(missing_ok=True)
        print(f"Exp E complete in {out['elapsed_s']}s", flush=True)


if __name__ == "__main__":
    main()
