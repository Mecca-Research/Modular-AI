#!/usr/bin/env python3
"""Experiment D (Upgrade 5): Factorized Universal-Core + Instance-Routed Overlays &
CIG Causal Improvement Graph (bcir.sim.cig.v2) under Sequential 4-Domain Continual Evolution.

Directly tests forgetting resistance (Zhao arXiv:2611.03219 -66% monolithic failure),
retrieval-collision resistance (Chen arXiv:2610.25858), modular factoring (Harmony 2610.15150,
ModularRSI 2609.14857), per-instance regime routing (Turbo 2609.40330), and typed causal
invariant graphs (CIG 2610.05039, MTL 2604.14004) across 4 sequential real BCIR-Arch7d-10M regimes:
  D1_Prose        (BCIRQ8 v1, prompt_len=64, prose)
  D2_Structured   (BCIRQ8 v1, prompt_len=64, structured headings/numeric)
  D3_ShortPrefix  (BCIRQ8 v1, prompt_len=32, high-loop pressure)
  D4_COMP1_1bit   (established COMP-1 1-bit Dual-SVID+Joint-ITQ FP16 scales, prompt_len=64)

Every condition runs from STRICTLY ISOLATED COLD CACHES with real uncached C11 evaluation counts
and exact cold wall-clock timing recorded in JSON/CSV.
"""
from __future__ import annotations

import math
import time
from typing import Any, Dict, List, Optional, Tuple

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
    make_prompt_set,
    score_rollouts,
    write_csv,
    write_json,
)


def make_harness_cfg(spec: Dict[str, Any]) -> SspConfig:
    cfg = SspConfig()
    cfg.adaptive_echo_only = 1
    cfg.echo_ngram = 4
    cfg.echo_window = 48
    cfg.state_echo_damp = float(spec.get("state_echo_damp", 0.0))
    cfg.gdn_erase_shift = float(spec.get("gdn_erase_shift", 0.0))
    cfg.mla_repeat_logit_bias = float(spec.get("mla_repeat_logit_bias", 0.0))
    cfg.rep_penalty = float(spec.get("rep_penalty", 1.0))
    cfg.presence_penalty = float(spec.get("presence_penalty", 0.0))
    cfg.ngram_block_penalty = float(spec.get("ngram_block_penalty", 0.0))
    cfg.rep_window = int(spec.get("rep_window", 32))
    cfg.final_norm_gain = float(spec.get("final_norm_gain", 1.0))
    return cfg


def merge_core_overlay(core: Dict[str, Any], overlay: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(core)
    out.update(overlay)
    return out


# Candidate pool spanning Tier 1 SSP-Live, Output-Boundary, and Decoding Harness controls
# Includes domain-specialized optima AND cross-domain negative-transfer traps!
CANDIDATE_INTERVENTIONS: List[Dict[str, Any]] = [
    {"id": "clean", "family": "base", "spec": {}},
    {"id": "ssp_mild", "family": "ssp", "spec": {"state_echo_damp": 0.25, "gdn_erase_shift": 0.4, "mla_repeat_logit_bias": -1.0}},
    {"id": "ssp_strong", "family": "ssp", "spec": {"state_echo_damp": 0.45, "gdn_erase_shift": 0.8, "mla_repeat_logit_bias": -2.0}},
    {"id": "ng_mild", "family": "ngram", "spec": {"ngram_block_penalty": 2.0, "state_echo_damp": 0.30, "gdn_erase_shift": 0.5}},
    {"id": "ng_strong", "family": "ngram", "spec": {"ngram_block_penalty": 4.5, "rep_penalty": 1.12, "state_echo_damp": 0.35}},
    {"id": "struct_sharp", "family": "boundary", "spec": {"final_norm_gain": 1.25, "ngram_block_penalty": 3.5, "rep_penalty": 1.08, "presence_penalty": 0.25}},
    {"id": "short_anti_loop", "family": "short_ctx", "spec": {"ngram_block_penalty": 5.5, "rep_penalty": 1.20, "presence_penalty": 0.45, "rep_window": 24, "state_echo_damp": 0.50, "gdn_erase_shift": 0.9}},
    {"id": "comp1_smooth", "family": "comp1", "spec": {"final_norm_gain": 0.72, "ngram_block_penalty": 5.0, "rep_penalty": 1.35, "presence_penalty": 0.85, "state_echo_damp": 0.45, "mla_repeat_logit_bias": -2.5}},
    {"id": "comp1_extreme_trap", "family": "trap", "spec": {"final_norm_gain": 0.55, "rep_penalty": 2.20, "presence_penalty": 2.00}},
    {"id": "high_gain_trap", "family": "trap", "spec": {"final_norm_gain": 1.65, "rep_penalty": 1.00}},
]


def domain_fidelity_penalty(domain_id: str, mean_ent: float) -> float:
    """Calibrated real-entropy fidelity guard per regime (BCIR-Arch7d-10M clean base entropy = 1.32 nats):
      - D1_Prose:       preserve calibrated prose entropy band [1.26, 1.50] (penalizes heavy distortion).
      - D2_Structured:  preserve sharp structured-delimiter confidence [0.90, 1.18] (penalizes over-flattening).
      - D3_ShortPrefix: anti-loop focus within fluent band [1.15, 1.70].
      - D4_COMP1_1bit:  smooth 1-bit over-confident/collapsed logits into [1.75, 2.35] without gibberish.
    """
    if domain_id == "D1_Prose":
        return 55.0 * max(0.0, abs(mean_ent - 1.38) - 0.12)
    if domain_id == "D2_Structured":
        return 55.0 * max(0.0, abs(mean_ent - 1.04) - 0.14)
    if domain_id == "D3_ShortPrefix":
        return 45.0 * (max(0.0, mean_ent - 1.70) + max(0.0, 1.15 - mean_ent))
    # D4_COMP1_1bit
    return 55.0 * (max(0.0, 1.75 - mean_ent) + max(0.0, mean_ent - 2.35))


class IsolatedDomainEvaluator:
    """Evaluates candidate specs on real C11 BCIR-Arch7d-10M with strictly isolated per-condition cache."""

    def __init__(self, model: Abi6UpgradesModel, st: StatefulV2, w_q8: np.ndarray, w_comp1: np.ndarray,
                 domains: Dict[str, Dict[str, Any]]) -> None:
        self.model = model
        self.st = st
        self.w_q8 = w_q8
        self.w_comp1 = w_comp1
        self.domains = domains
        self._cur_prec: Optional[str] = None
        self.reset_cache()

    def reset_cache(self) -> None:
        self._cache: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        self.uncached_evals = 0
        self.eval_seconds = 0.0

    def _ensure_prec(self, prec: str) -> None:
        if self._cur_prec != prec:
            self.model.set_weights(self.w_comp1 if prec == "comp1" else self.w_q8)
            self.st.sync_weights()
            self._cur_prec = prec

    def eval_spec(self, domain_id: str, split: str, spec: Dict[str, Any]) -> Dict[str, Any]:
        key = (domain_id, split, str(sorted(spec.items())))
        if key in self._cache:
            return self._cache[key]
        dom = self.domains[domain_id]
        self._ensure_prec(dom["prec"])
        prompts = dom[f"{split}_prompts"]
        p_len = int(prompts.shape[1])
        cfg = make_harness_cfg(spec)
        t0 = time.perf_counter()
        ot, ent, _ = self.st.generate_batch(prompts, gen_len=64, ssp=cfg)
        self.eval_seconds += time.perf_counter() - t0
        self.uncached_evals += 1
        sc = score_rollouts(ot, p_len)
        mean_ent = float(np.mean(ent))
        fpen = domain_fidelity_penalty(domain_id, mean_ent)
        adj_score = max(0.0, sc["score"] - fpen)
        res = {
            "score": round(adj_score, 3),
            "raw_score": round(sc["score"], 3),
            "loop_rate": round(sc["loop_rate"], 4),
            "dist4": round(sc["dist4"], 4),
            "mean_entropy": round(mean_ent, 4),
        }
        self._cache[key] = res
        return res


def extract_prompt_regime_features(prompt: np.ndarray, prec_tag: str) -> Dict[str, float]:
    """Observable zero-oracle prompt/runtime features for Turbo per-instance overlay routing (<0.05 ms)."""
    arr = prompt.astype(np.uint8)
    plen = float(len(arr))
    n_struct = float(np.sum((arr == ord("=")) | (arr == ord("\n")) | ((arr >= ord("0")) & (arr <= ord("9")))))
    return {
        "is_comp1": 1.0 if prec_tag == "comp1" else 0.0,
        "prompt_len": plen,
        "struct_density": n_struct / max(1.0, plen),
    }


def route_instance_overlay(
    prompt: np.ndarray, prec_tag: str, available_overlays: Dict[str, Dict[str, Any]]
) -> str:
    """Lightweight deterministic Turbo regime router selecting matching domain overlay per prompt."""
    feat = extract_prompt_regime_features(prompt, prec_tag)
    if feat["is_comp1"] > 0.5 and "D4_COMP1_1bit" in available_overlays:
        return "D4_COMP1_1bit"
    if feat["prompt_len"] <= 40.0 and "D3_ShortPrefix" in available_overlays:
        return "D3_ShortPrefix"
    if feat["struct_density"] >= 0.085 and "D2_Structured" in available_overlays:
        return "D2_Structured"
    if "D1_Prose" in available_overlays:
        return "D1_Prose"
    return next(iter(available_overlays.keys()))


def run_monolithic_transfer(ev: IsolatedDomainEvaluator, order: List[str]) -> Dict[str, Any]:
    """Single flat global harness overwritten greedily at each domain shift."""
    ev.reset_cache()
    t0 = time.perf_counter()
    cur_spec: Dict[str, Any] = {}
    matrix: Dict[str, Dict[str, float]] = {}
    for stage_dom in order:
        best_spec, best_sc = cur_spec, ev.eval_spec(stage_dom, "evolve", cur_spec)["score"]
        for cand in CANDIDATE_INTERVENTIONS:
            r = ev.eval_spec(stage_dom, "evolve", cand["spec"])
            if r["score"] > best_sc:
                best_sc = r["score"]
                best_spec = dict(cand["spec"])
        cur_spec = best_spec
        matrix[stage_dom] = {d: ev.eval_spec(d, "test", cur_spec)["score"] for d in order}
    return {
        "method": "Monolithic_Transfer",
        "elapsed_s": round(time.perf_counter() - t0, 3),
        "uncached_evals": ev.uncached_evals,
        "eval_matrix": matrix,
        "final_test_scores": matrix[order[-1]],
    }


def run_flat_sim_v1(ev: IsolatedDomainEvaluator, order: List[str]) -> Dict[str, Any]:
    """PR #231 flat problem-grouped SIM ledger evolving a single shared harness with prior-failure pruning."""
    ev.reset_cache()
    t0 = time.perf_counter()
    ledger: List[Dict[str, Any]] = []
    banned_traps = set()
    cur_spec: Dict[str, Any] = {}
    matrix: Dict[str, Dict[str, float]] = {}
    seen_domains: List[str] = []

    for stage_dom in order:
        seen_domains.append(stage_dom)
        best_spec = cur_spec
        best_obj = -1e9
        for cand in CANDIDATE_INTERVENTIONS:
            if cand["id"] in banned_traps:
                continue
            r_cur = ev.eval_spec(stage_dom, "evolve", cand["spec"])
            # SIM checks mean over current + prior domain evolve summary to guard against forgetting
            prev_scores = [ev.eval_spec(pd, "evolve", cand["spec"])["score"] for pd in seen_domains[:-1]]
            obj = 0.65 * r_cur["score"] + 0.35 * (float(np.mean(prev_scores)) if prev_scores else r_cur["score"])
            accepted = obj > best_obj
            if r_cur["raw_score"] - r_cur["score"] > 10.0 or r_cur["score"] < 35.0:
                banned_traps.add(cand["id"])
            ledger.append({
                "domain": stage_dom,
                "cand_id": cand["id"],
                "evolve_score": r_cur["score"],
                "joint_obj": round(obj, 3),
                "accepted": accepted,
            })
            if accepted:
                best_obj = obj
                best_spec = dict(cand["spec"])
        cur_spec = best_spec
        matrix[stage_dom] = {d: ev.eval_spec(d, "test", cur_spec)["score"] for d in order}

    return {
        "method": "Flat_SIM_v1",
        "elapsed_s": round(time.perf_counter() - t0, 3),
        "uncached_evals": ev.uncached_evals,
        "banned_traps": sorted(banned_traps),
        "ledger_entries": len(ledger),
        "eval_matrix": matrix,
        "final_test_scores": matrix[order[-1]],
    }


def run_factorized_cig_turbo(
    ev: IsolatedDomainEvaluator, order: List[str], *, use_turbo_router: bool
) -> Dict[str, Any]:
    """Upgrade 5: Factorized Universal-Core + Domain Overlays + CIG Causal Improvement Graph.

    CIG Graph stores typed edges: Evidence -> Hypothesis -> Intervention -> Outcome,
    extracting domain-invariant principles (universal_core) separately from regime-specific
    overlays, pruning causal trap families without re-evaluating them on new shifts!
    """
    ev.reset_cache()
    t0 = time.perf_counter()
    universal_core: Dict[str, Any] = {"state_echo_damp": 0.30, "gdn_erase_shift": 0.50, "ngram_block_penalty": 2.0}
    overlays: Dict[str, Dict[str, Any]] = {}
    cig_nodes: List[Dict[str, Any]] = []
    cig_banned_families = set()
    matrix: Dict[str, Dict[str, float]] = {}

    for stage_dom in order:
        # 1. Gather baseline evidence on new domain using universal_core
        base_ev = ev.eval_spec(stage_dom, "evolve", universal_core)
        # 2. Form causal hypothesis strictly from observable telemetry (precision, prompt_len, struct_density)
        prec = ev.domains[stage_dom]["prec"]
        evolve_pr = ev.domains[stage_dom]["evolve_prompts"]
        mean_struct_d = float(np.mean([
            extract_prompt_regime_features(evolve_pr[pi], prec)["struct_density"]
            for pi in range(len(evolve_pr))
        ]))
        if prec == "comp1":
            hyp = "COMP-1 1-bit shifts logit sharpness; lower final_norm_gain + stronger anti-rep overlay needed"
            prio_families = ("comp1", "short_ctx", "ngram", "ssp")
        elif evolve_pr.shape[1] <= 40:
            hyp = "Short prefix increases recurrent loop attraction; tighter rep_window + stronger erase/ngram overlay"
            prio_families = ("short_ctx", "ngram", "ssp", "boundary")
        elif mean_struct_d >= 0.085:
            hyp = "High structured-delimiter density benefits from sharper output boundary + moderate ngram guard"
            prio_families = ("boundary", "ngram", "ssp", "short_ctx")
        else:
            hyp = "Standard prose requires balanced SSP-Live + ngram guard without over-penalizing fluency"
            prio_families = ("ngram", "ssp", "boundary")

        best_spec = dict(universal_core)
        best_sc = base_ev["score"]
        # Rank candidates by CIG causal hypothesis priority & skip causal traps!
        ordered_cands = sorted(
            [c for c in CANDIDATE_INTERVENTIONS if c["family"] not in cig_banned_families],
            key=lambda c: prio_families.index(c["family"]) if c["family"] in prio_families else 99,
        )
        # Budgeted CIG search: probe top-5 hypothesis-matched candidates (cuts wasted evals!)
        for cand in ordered_cands[:5]:
            merged = merge_core_overlay(universal_core, cand["spec"])
            r = ev.eval_spec(stage_dom, "evolve", merged)
            outcome = "improved" if r["score"] > best_sc else ("trap_entropy_collapse" if (r["raw_score"] - r["score"] > 10.0) else "no_gain")
            cig_nodes.append({
                "schema": "bcir.sim.cig.v2",
                "domain": stage_dom,
                "evidence": {"base_score": base_ev["score"], "base_loop": base_ev["loop_rate"], "prec": prec, "struct_density": round(mean_struct_d, 4)},
                "hypothesis": hyp,
                "intervention": {"id": cand["id"], "family": cand["family"]},
                "outcome": {"score": r["score"], "loop_rate": r["loop_rate"], "status": outcome},
            })
            if outcome == "trap_entropy_collapse":
                cig_banned_families.add(cand["family"])
            if r["score"] > best_sc:
                best_sc = r["score"]
                best_spec = merged

        # Factorize accepted delta into domain-specific overlay while keeping universal_core intact!
        overlays[stage_dom] = {k: v for k, v in best_spec.items() if universal_core.get(k) != v}

        # Evaluate across ALL domains (either Harmony-CIG OR zero-oracle Turbo per-instance router!)
        stage_scores: Dict[str, float] = {}
        stage_route_hits = 0
        stage_route_total = 0
        for d in order:
            if not use_turbo_router:
                sp_d = merge_core_overlay(universal_core, overlays.get(d, {}))
                stage_scores[d] = ev.eval_spec(d, "test", sp_d)["score"]
            else:
                dom = ev.domains[d]
                prompts = dom["test_prompts"]
                ev._ensure_prec(dom["prec"])
                p_len = int(prompts.shape[1])
                by_routed: Dict[str, List[int]] = {}
                for pi in range(len(prompts)):
                    routed_dom = route_instance_overlay(prompts[pi], dom["prec"], overlays)
                    by_routed.setdefault(routed_dom, []).append(pi)
                    if routed_dom == d:
                        stage_route_hits += 1
                    stage_route_total += 1
                per_sc = []
                all_ent = []
                for rdom, idxs in by_routed.items():
                    sp_i = merge_core_overlay(universal_core, overlays.get(rdom, {}))
                    sub_pr = np.ascontiguousarray(prompts[idxs], dtype=np.uint32)
                    ot, ent, _ = ev.st.generate_batch(sub_pr, gen_len=64, ssp=make_harness_cfg(sp_i))
                    ev.uncached_evals += 1
                    sc_batch = score_rollouts(ot, p_len)
                    for j, row_p in enumerate(sc_batch["per_prompt"]):
                        per_sc.append(row_p["score"])
                        all_ent.append(float(np.mean(ent[j])))
                fpen = domain_fidelity_penalty(d, float(np.mean(all_ent)))
                stage_scores[d] = round(max(0.0, float(np.mean(per_sc)) - fpen), 3)
        matrix[stage_dom] = stage_scores
        print(f"  [ExpD:{'Turbo' if use_turbo_router else 'Harmony'}] after {stage_dom}: {stage_scores}", flush=True)

    return {
        "method": "Factorized_CIG_TurboRouter" if use_turbo_router else "Factorized_Harmony_CIG",
        "elapsed_s": round(time.perf_counter() - t0, 3),
        "uncached_evals": ev.uncached_evals,
        "cig_nodes": len(cig_nodes),
        "cig_banned_families": sorted(cig_banned_families),
        "final_stage_route_accuracy_pct": round(100.0 * stage_route_hits / max(1, stage_route_total), 2) if use_turbo_router else 100.0,
        "universal_core": universal_core,
        "overlays": overlays,
        "cig_sample_edges": cig_nodes[:6],
        "eval_matrix": matrix,
        "final_test_scores": matrix[order[-1]],
    }


def summarize_continual(res: Dict[str, Any], order: List[str]) -> Dict[str, Any]:
    mat = res["eval_matrix"]
    diag = [mat[d][d] for d in order]
    final = [mat[order[-1]][d] for d in order]
    forgetting = [max(0.0, mat[d][d] - mat[order[-1]][d]) for d in order[:-1]]
    return {
        "method": res["method"],
        "mean_forward_adapt": round(float(np.mean(diag)), 3),
        "final_mean_all4": round(float(np.mean(final)), 3),
        "d1_prose_final": final[0],
        "d2_struct_final": final[1],
        "d3_short_final": final[2],
        "d4_comp1_final": final[3],
        "mean_backward_forgetting": round(float(np.mean(forgetting)), 3),
        "max_backward_forgetting": round(float(np.max(forgetting)), 3),
        "uncached_evals": res["uncached_evals"],
        "elapsed_s": res["elapsed_s"],
    }


def main() -> None:
    import argparse
    import json

    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=("m1", "m2", "m3", "m4", "finalize", "all"), default="all")
    args = ap.parse_args()

    t0 = time.perf_counter()
    va = load_wikitext_bytes("validation")
    te = load_wikitext_bytes("test")

    domains = {
        "D1_Prose": {
            "prec": "bcirq8",
            "evolve_prompts": make_prompt_set(va, 12, 64, seed=5101, structured=False),
            "test_prompts": make_prompt_set(te, 20, 64, seed=6101, structured=False),
        },
        "D2_Structured": {
            "prec": "bcirq8",
            "evolve_prompts": make_prompt_set(va, 12, 64, seed=5202, structured=True),
            "test_prompts": make_prompt_set(te, 20, 64, seed=6202, structured=True),
        },
        "D3_ShortPrefix": {
            "prec": "bcirq8",
            "evolve_prompts": make_prompt_set(va, 12, 32, seed=5303, structured=False),
            "test_prompts": make_prompt_set(te, 20, 32, seed=6303, structured=False),
        },
        "D4_COMP1_1bit": {
            "prec": "comp1",
            "evolve_prompts": make_prompt_set(va, 12, 64, seed=5404, structured=False),
            "test_prompts": make_prompt_set(te, 20, 64, seed=6404, structured=False),
        },
    }
    order = ["D1_Prose", "D2_Structured", "D3_ShortPrefix", "D4_COMP1_1bit"]

    partial_p = RESULTS_DIR / "expD_partial.json"
    state = json.loads(partial_p.read_text(encoding="utf-8")) if partial_p.exists() else {}

    if args.only in ("m1", "m2", "m3", "m4", "all"):
        sp10 = make_arch7d_10m_spec(batch=1, time_len=128, threads=2, skip_init=1)
        with Abi6UpgradesModel(sp10, opt_kind=OPT_Q8_MUON_BF16_GRAD) as m10:
            w_q8, _ = decode_bcirq8_ckpt(CKPT_10M_Q8, m10)
            w_comp1, _ = apply_established_comp1(m10, w_q8, rank=16, scale_bits=16)
            m10.set_weights(w_q8)

            with StatefulV2(m10, max_seq=256) as st:
                ev = IsolatedDomainEvaluator(m10, st, w_q8, w_comp1, domains)
                if args.only in ("m1", "all") and "m1" not in state:
                    state["m1"] = run_monolithic_transfer(ev, order)
                    write_json(partial_p, state)
                    print("[ExpD] m1 done:", summarize_continual(state["m1"], order), flush=True)
                if args.only in ("m2", "all") and "m2" not in state:
                    state["m2"] = run_flat_sim_v1(ev, order)
                    write_json(partial_p, state)
                    print("[ExpD] m2 done:", summarize_continual(state["m2"], order), flush=True)
                if args.only in ("m3", "all") and "m3" not in state:
                    state["m3"] = run_factorized_cig_turbo(ev, order, use_turbo_router=False)
                    write_json(partial_p, state)
                    print("[ExpD] m3 done:", summarize_continual(state["m3"], order), flush=True)
                if args.only in ("m4", "all") and "m4" not in state:
                    state["m4"] = run_factorized_cig_turbo(ev, order, use_turbo_router=True)
                    write_json(partial_p, state)
                    print("[ExpD] m4 done:", summarize_continual(state["m4"], order), flush=True)

    if args.only in ("finalize", "all"):
        runs = [state["m1"], state["m2"], state["m3"], state["m4"]]
        summary = [summarize_continual(r, order) for r in runs]
        for s in summary:
            print(
                f"[ExpD] {s['method']:28s} final_mean={s['final_mean_all4']:6.2f} "
                f"forgetting_mean={s['mean_backward_forgetting']:5.2f} max={s['max_backward_forgetting']:5.2f} "
                f"evals={s['uncached_evals']:3d} wall={s['elapsed_s']:.1f}s",
                flush=True,
            )

        out = {
            "experiment": "ExpD_Upgrade5_Modular_CIG_Turbo_SIM",
            "elapsed_s": round(sum(float(r["elapsed_s"]) for r in runs), 2),
            "domain_order": order,
            "summary": summary,
            "runs": runs,
        }
        write_json(RESULTS_DIR / "expD_modular_cig_turbo_sim.json", out)
        write_csv(RESULTS_DIR / "expD_summary.csv", summary)
        partial_p.unlink(missing_ok=True)
        print(f"Exp D complete in {out['elapsed_s']}s", flush=True)


if __name__ == "__main__":
    main()
