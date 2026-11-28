#!/usr/bin/env python3
"""Experiment B (Upgrades 2 & 3):
  Part B1 — Output-Boundary Control (final_norm gain + sparse control-token logit bias;
            Pipis et al. arXiv:2512.12895, Claude WSP Replication arXiv:2611.20953).
  Part B2 — BCIR-FWP-Snapshot (revisable/rollbackable GDN-2 fast-weight state S_t +
            backward delta-rule state revision; Schlag FWP arXiv:2102.11174,
            ReHarness arXiv:2610.12668).

Runs strictly on trained BCIR-Arch7d-10M (BCIRQ8 v1), with strict Evolve (val) -> Held-Out (test) split.
"""
from __future__ import annotations

import math
import time
from collections import Counter
from typing import Any, Dict, List, Tuple

import numpy as np

from common_upgrades import (
    BCIR_PROBE_MAX_CTRL_BIAS,
    CKPT_10M_Q8,
    OPT_Q8_MUON_BF16_GRAD,
    RESULTS_DIR,
    Abi6UpgradesModel,
    SspConfig,
    StatefulV2,
    decode_bcirq8_ckpt,
    load_wikitext_bytes,
    make_arch7d_10m_spec,
    make_eval_seqs,
    make_prompt_set,
    score_rollouts,
    write_csv,
    write_json,
)


def identify_loop_and_boundary_tokens(out_toks: np.ndarray, prompt_len: int) -> Tuple[List[int], List[int]]:
    """Find tokens over-represented inside repeated 4-grams on the EVOLVE split (zero test leakage)."""
    loop_cnt: Counter = Counter()
    clean_cnt: Counter = Counter()
    n_p, total = out_toks.shape
    for i in range(n_p):
        gen = out_toks[i, prompt_len:].tolist()
        seen = set()
        for j in range(max(0, len(gen) - 3)):
            ng = tuple(gen[j : j + 4])
            if ng in seen:
                for tok in ng:
                    loop_cnt[tok] += 1
            else:
                seen.add(ng)
                for tok in ng:
                    clean_cnt[tok] += 1
    # Score excess loop ratio for each byte token
    excess = []
    for tok, lc in loop_cnt.items():
        if lc < 4:
            continue
        ratio = lc / max(1, clean_cnt[tok] + 1)
        excess.append((ratio * math.log1p(lc), int(tok)))
    excess.sort(reverse=True)
    suppress_toks = [t for _, t in excess[:12]]
    # Structural boundary / transition tokens (newline, period, comma, semicolon)
    boost_toks = [10, 46, 44, 59]
    return suppress_toks, boost_toks


def make_boundary_ssp(
    final_norm_gain: float = 1.0,
    suppress_toks: List[int] | None = None,
    suppress_val: float = 0.0,
    boost_toks: List[int] | None = None,
    boost_val: float = 0.0,
    with_ssp_live: bool = False,
) -> SspConfig:
    cfg = SspConfig()
    cfg.final_norm_gain = float(final_norm_gain)
    idx = 0
    if suppress_toks and suppress_val != 0.0:
        for t in suppress_toks:
            if idx >= BCIR_PROBE_MAX_CTRL_BIAS:
                break
            cfg.ctrl_tok_ids[idx] = int(t)
            cfg.ctrl_tok_bias[idx] = float(suppress_val)
            idx += 1
    if boost_toks and boost_val != 0.0:
        for t in boost_toks:
            if idx >= BCIR_PROBE_MAX_CTRL_BIAS:
                break
            if suppress_toks and t in suppress_toks:
                continue
            cfg.ctrl_tok_ids[idx] = int(t)
            cfg.ctrl_tok_bias[idx] = float(boost_val)
            idx += 1
    cfg.n_ctrl_biases = idx
    if with_ssp_live:
        cfg.adaptive_echo_only = 1
        cfg.echo_ngram = 4
        cfg.echo_window = 48
        cfg.state_echo_damp = 0.35
        cfg.gdn_erase_shift = 0.60
        cfg.mla_repeat_logit_bias = -1.50
    return cfg


def eval_prefix_retention_after_rollback(
    st: StatefulV2,
    w_base: np.ndarray,
    model: Abi6UpgradesModel,
    test_stream: np.ndarray,
) -> Dict[str, Any]:
    """Direct prefix-memory retention probe after a forced mid-episode stall/rollback.

    Constructs 16 real WikiText-2 96-byte passages [prefix_64 | continuation_32].
    After ingesting prefix_64, simulates a 16-token stalling loop excursion, then compares
    next-token CE on the true continuation_32 under:
      - Oracle_NoStall (ideal upper bound, no stall happened)
      - Forward_AfterStall (state polluted by 16-token echo excursion)
      - Blind_Full_Reset (forgets prefix_64 completely!)
      - FWP_Snapshot_Rollback (bit-exact rollback to t=64)
      - FWP_Snapshot_Plus_Revision (rollback + backward delta-rule erasure of echo drift)
    """
    seqs = make_eval_seqs(test_stream, 16, 96, seed=31415)
    V = model.spec.vocab

    def nll_of_logits(logits: np.ndarray, target: int) -> float:
        x = logits.astype(np.float64)
        mx = float(np.max(x))
        lse = mx + math.log(float(np.sum(np.exp(x - mx))))
        return float(lse - x[target])

    sums = {k: 0.0 for k in ("Oracle_NoStall", "Forward_AfterStall", "Blind_Full_Reset", "FWP_Rollback", "FWP_Rollback_Revise")}
    cnt = 0
    rev_cos_list: List[float] = []

    for i in range(16):
        sq = seqs[i]
        # 1. Ingest prefix[0..62], save pre-63 snapshot, then step prefix[63]
        st.reset()
        for t in range(63):
            st.step(int(sq[t]))
        snap_ep = st.episode_save()
        snap_fw = st.fw_save(fp32_compress=False)
        logits_63 = st.step(int(sq[63]))

        # Oracle continuation CE (no stall)
        ce_o = nll_of_logits(logits_63, int(sq[64]))
        for k in range(64, 95):
            lg = st.step(int(sq[k]))
            ce_o += nll_of_logits(lg, int(sq[k + 1]))
        sums["Oracle_NoStall"] += ce_o

        # 2. Simulate 16-token echo stall excursion starting from clean t=64
        st.episode_restore(snap_ep)
        st.step(int(sq[63]))
        echo_quad = [int(sq[60]), int(sq[61]), int(sq[62]), int(sq[63])]
        lg = None
        for e in range(16):
            lg = st.step(echo_quad[e % 4], in_gen=True)
        fail_fw = st.fw_save(fp32_compress=False)
        # Continue scoring true continuation_32 right after polluted echo state
        ce_f = nll_of_logits(lg, int(sq[64]))
        for k in range(64, 95):
            lg = st.step(int(sq[k]))
            ce_f += nll_of_logits(lg, int(sq[k + 1]))
        sums["Forward_AfterStall"] += ce_f

        # 3. Blind full reset (wipes prefix, starts from last token sq[63] only)
        st.reset()
        lg = st.step(int(sq[63]))
        ce_b = nll_of_logits(lg, int(sq[64]))
        for k in range(64, 95):
            lg = st.step(int(sq[k]))
            ce_b += nll_of_logits(lg, int(sq[k + 1]))
        sums["Blind_Full_Reset"] += ce_b

        # 4. FWP-Snapshot exact rollback
        st.episode_restore(snap_ep)
        lg = st.step(int(sq[63]))
        ce_r = nll_of_logits(lg, int(sq[64]))
        for k in range(64, 95):
            lg = st.step(int(sq[k]))
            ce_r += nll_of_logits(lg, int(sq[k + 1]))
        sums["FWP_Rollback"] += ce_r

        # 5. FWP-Snapshot rollback + backward delta-rule state revision
        st.episode_restore(snap_ep)
        rst = st.revise_state(snap_fw, fail_fw, eta_erase=0.50, gamma_anti=0.20)
        rev_cos_list.append(float(rst["mean_retain_cos"]))
        lg = st.step(int(sq[63]))
        ce_rv = nll_of_logits(lg, int(sq[64]))
        for k in range(64, 95):
            lg = st.step(int(sq[k]))
            ce_rv += nll_of_logits(lg, int(sq[k + 1]))
        sums["FWP_Rollback_Revise"] += ce_rv

        cnt += 32

    res = {}
    oracle_ce = sums["Oracle_NoStall"] / cnt
    for k, s in sums.items():
        ce = s / cnt
        res[k] = {
            "continuation_ce": round(ce, 5),
            "continuation_ppl": round(math.exp(ce), 4),
            "delta_vs_oracle_ce": round(ce - oracle_ce, 5),
        }
    res["mean_fwp_retain_cos"] = round(float(np.mean(rev_cos_list)), 5)
    return res


def main() -> None:
    import argparse
    import json

    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=("b1", "b2", "finalize", "all"), default="all")
    args = ap.parse_args()

    t0 = time.perf_counter()
    va = load_wikitext_bytes("validation")
    te = load_wikitext_bytes("test")

    evolve_prompts = make_prompt_set(va, n_prompts=12, prompt_len=64, seed=2026)
    test_prompts = make_prompt_set(te, n_prompts=32, prompt_len=64, seed=2027)
    test_ce_seqs = make_eval_seqs(te, n_seqs=12, seq_len=128, seed=2028)

    partial_p = RESULTS_DIR / "expB_partial.json"
    state = json.loads(partial_p.read_text(encoding="utf-8")) if partial_p.exists() else {}

    sp10 = make_arch7d_10m_spec(batch=1, time_len=128, threads=2, skip_init=1)
    if args.only in ("b1", "b2", "all"):
        with Abi6UpgradesModel(sp10, opt_kind=OPT_Q8_MUON_BF16_GRAD) as m10:
            w_base, _ = decode_bcirq8_ckpt(CKPT_10M_Q8, m10)
            m10.set_weights(w_base)

            with StatefulV2(m10, max_seq=256) as st:
                if args.only in ("b1", "all") and "part_b1" not in state:
                    # ==================== PART B1: UPGRADE 2 OUTPUT-BOUNDARY CONTROL ====================
                    ev_base_toks, _, _ = st.generate_batch(evolve_prompts, gen_len=64, ssp=None)
                    suppress_toks, boost_toks = identify_loop_and_boundary_tokens(ev_base_toks, 64)

                    # 1. FinalNorm gain grid (alone) — empirically proves greedy argmax invariance
                    best_fn_gain, best_fn_sc = 1.0, -1e9
                    fn_grid_log = []
                    for g in (0.70, 0.85, 1.0, 1.15, 1.35):
                        cfg = make_boundary_ssp(final_norm_gain=g)
                        ot, _, _ = st.generate_batch(evolve_prompts, gen_len=64, ssp=cfg)
                        sc = score_rollouts(ot, 64)
                        fn_grid_log.append({"gain": g, "evolve_score": round(sc["score"], 3), "loop_rate": round(sc["loop_rate"], 4)})
                        if sc["score"] > best_fn_sc:
                            best_fn_sc = sc["score"]
                            best_fn_gain = g
                    # Record a non-trivial gain (0.75) for the standalone final_norm test arm if all gains tied
                    test_fn_gain = best_fn_gain if best_fn_gain != 1.0 else 0.75

                    # 2. Sparse control-token bias grid (alone)
                    best_cb, best_cb_sc = (-0.70, 0.25), -1e9
                    cb_grid_log = []
                    for sv in (-0.40, -0.80, -1.40, -2.20):
                        for bv in (0.0, 0.35):
                            cfg = make_boundary_ssp(1.0, suppress_toks, sv, boost_toks, bv)
                            ot, _, _ = st.generate_batch(evolve_prompts, gen_len=64, ssp=cfg)
                            sc = score_rollouts(ot, 64)
                            cb_grid_log.append({"suppress": sv, "boost": bv, "evolve_score": round(sc["score"], 3), "loop_rate": round(sc["loop_rate"], 4)})
                            if sc["score"] > best_cb_sc:
                                best_cb_sc = sc["score"]
                                best_cb = (sv, bv)

                    # 3. Joint final_norm gain + sparse control-token bias grid
                    best_joint, best_joint_sc = (1.0, best_cb[0], best_cb[1]), -1e9
                    for g in (0.75, 0.90, 1.15):
                        for sv in (-0.80, -1.40, -2.20):
                            cfg = make_boundary_ssp(g, suppress_toks, sv, boost_toks, best_cb[1])
                            ot, _, _ = st.generate_batch(evolve_prompts, gen_len=64, ssp=cfg)
                            sc = score_rollouts(ot, 64)
                            if sc["score"] > best_joint_sc:
                                best_joint_sc = sc["score"]
                                best_joint = (g, sv, best_cb[1])

                    arms_b1 = [
                        ("Clean_Base", None, None),
                        ("Boundary_FinalNorm_Only", make_boundary_ssp(final_norm_gain=test_fn_gain), {"final_norm_gain": test_fn_gain}),
                        ("Boundary_CtrlBias_Only", make_boundary_ssp(1.0, suppress_toks, best_cb[0], boost_toks, best_cb[1]), {"suppress": best_cb[0], "boost": best_cb[1]}),
                        ("Boundary_FinalNorm_Plus_CtrlBias", make_boundary_ssp(best_joint[0], suppress_toks, best_joint[1], boost_toks, best_joint[2]), {"gain": best_joint[0], "suppress": best_joint[1], "boost": best_joint[2]}),
                        ("SSP_Live_GDN2_Only", make_boundary_ssp(1.0, with_ssp_live=True), {"ssp_live": True}),
                        ("Composed_Boundary_Plus_SSP_Live", make_boundary_ssp(best_joint[0], suppress_toks, best_joint[1], boost_toks, best_joint[2], with_ssp_live=True), {"gain": best_joint[0], "suppress": best_joint[1], "boost": best_joint[2], "ssp_live": True}),
                    ]
                    results_b1 = []
                    for name, cfg, _meta_c in arms_b1:
                        t_a0 = time.perf_counter()
                        ot, ent, _ = st.generate_batch(test_prompts, gen_len=64, ssp=cfg)
                        gen_s = time.perf_counter() - t_a0
                        sc = score_rollouts(ot, 64)
                        cekl = st.eval_ce_kl(test_ce_seqs, cfg if cfg is not None else SspConfig())
                        row = {
                            "arm": name,
                            "test_score": round(sc["score"], 3),
                            "loop_rate_pct": round(sc["loop_rate"] * 100.0, 2),
                            "rep4": round(sc["rep4"], 4),
                            "dist4": round(sc["dist4"], 4),
                            "mean_entropy": round(float(np.mean(ent)), 4),
                            "test_ce": round(cekl["ce_test"], 5),
                            "delta_ce": round(cekl["delta_ce"], 5),
                            "kl_vs_base": round(cekl["kl"], 6),
                            "gen_ms_per_prompt": round(gen_s * 1000.0 / len(test_prompts), 2),
                            "n_boundary_scalars": (1 if (cfg and cfg.final_norm_gain != 1.0 and cfg.final_norm_gain > 0.0) else 0) + (int(cfg.n_ctrl_biases) if cfg else 0),
                        }
                        results_b1.append(row)
                        print(
                            f"[B1] {name:34s} score={row['test_score']:6.2f} loop={row['loop_rate_pct']:5.1f}% "
                            f"dist4={row['dist4']:.3f} dCE={row['delta_ce']:+.5f} KL={row['kl_vs_base']:.5f} ({row['gen_ms_per_prompt']:.0f}ms/p)",
                            flush=True,
                        )
                    state["part_b1"] = {
                        "evolve_suppress_toks": suppress_toks,
                        "evolve_boost_toks": boost_toks,
                        "evolve_final_norm_grid": fn_grid_log,
                        "evolve_ctrl_bias_grid": cb_grid_log,
                        "selected_final_norm_only": test_fn_gain,
                        "selected_ctrl_bias_only": {"suppress": best_cb[0], "boost": best_cb[1]},
                        "selected_joint": {"gain": best_joint[0], "suppress": best_joint[1], "boost": best_joint[2]},
                        "test_results": results_b1,
                    }
                    write_json(partial_p, state)

                if args.only in ("b2", "all") and "part_b2" not in state:
                    # ==================== PART B2: UPGRADE 3 BCIR-FWP-SNAPSHOT ====================
                    snap_bench = {}
                    for T_b in (64, 128, 256):
                        st.reset()
                        for t in range(T_b):
                            st.step(int(test_ce_seqs[0, t % 128]))
                        ep = st.episode_save()
                        t_es0 = time.perf_counter()
                        for _ in range(25):
                            _ = st.episode_save()
                        ep_save_us = (time.perf_counter() - t_es0) * 1e6 / 25.0
                        t_er0 = time.perf_counter()
                        for _ in range(25):
                            st.episode_restore(ep)
                        ep_rest_us = (time.perf_counter() - t_er0) * 1e6 / 25.0
                        snap_bench[f"T{T_b}"] = {
                            "episode_snap_bytes": len(ep),
                            "episode_snap_mib": round(len(ep) / (1024 * 1024), 4),
                            "fw_fp64_bytes": st.fw_bytes(False),
                            "fw_fp64_mib": round(st.fw_bytes(False) / (1024 * 1024), 4),
                            "fw_fp32_bytes": st.fw_bytes(True),
                            "fw_fp32_mib": round(st.fw_bytes(True) / (1024 * 1024), 4),
                            "ep_save_us": round(ep_save_us, 1),
                            "ep_restore_us": round(ep_rest_us, 1),
                        }

                    fwp_modes = [
                        (0, "Mode0_Forward_Only", 0.0, 0.0),
                        (1, "Mode1_Blind_Full_Reset", 0.0, 0.0),
                        (2, "Mode2_FWP_Snapshot_Rollback", 0.0, 0.0),
                        (3, "Mode3_FWP_Rollback_Plus_Revise", 0.65, 0.25),
                    ]
                    results_b2_rollouts = []
                    for mode_id, mname, eta, gam in fwp_modes:
                        t_m0 = time.perf_counter()
                        ot, rbs, avg_rcos = st.generate_fwp_episode(
                            test_prompts, gen_len=64, mode=mode_id, snap_interval=8,
                            max_rollbacks=6, eta_erase=eta, gamma_anti=gam,
                        )
                        el_s = time.perf_counter() - t_m0
                        sc = score_rollouts(ot, 64)
                        row = {
                            "mode": mname,
                            "test_score": round(sc["score"], 3),
                            "loop_rate_pct": round(sc["loop_rate"] * 100.0, 2),
                            "rep4": round(sc["rep4"], 4),
                            "dist4": round(sc["dist4"], 4),
                            "mean_rollbacks": round(float(np.mean(rbs)), 2),
                            "avg_fwp_retain_cos": round(avg_rcos, 5),
                            "ms_per_prompt": round(el_s * 1000.0 / len(test_prompts), 2),
                        }
                        results_b2_rollouts.append(row)
                        print(
                            f"[B2] {mname:32s} score={row['test_score']:6.2f} loop={row['loop_rate_pct']:5.1f}% "
                            f"dist4={row['dist4']:.3f} rbs={row['mean_rollbacks']:.2f} ret_cos={row['avg_fwp_retain_cos']:.4f}",
                            flush=True,
                        )

                    prefix_retention = eval_prefix_retention_after_rollback(st, w_base, m10, te)
                    print("[B2] Prefix retention:", prefix_retention, flush=True)
                    state["part_b2"] = {
                        "snapshot_benchmarks": snap_bench,
                        "rollout_results": results_b2_rollouts,
                        "prefix_retention_after_stall": prefix_retention,
                    }
                    write_json(partial_p, state)

    if args.only in ("finalize", "all"):
        out = {
            "experiment": "ExpB_Upgrades2_and_3_OutputBoundary_and_FWP_Snapshot",
            "elapsed_s": round(time.perf_counter() - t0, 2),
            "part_b1_output_boundary": state["part_b1"],
            "part_b2_fwp_snapshot": state["part_b2"],
        }
        write_json(RESULTS_DIR / "expB_boundary_and_fwp_snapshot.json", out)
        write_csv(RESULTS_DIR / "expB1_output_boundary.csv", state["part_b1"]["test_results"])
        write_csv(RESULTS_DIR / "expB2_fwp_snapshot.csv", state["part_b2"]["rollout_results"])
        partial_p.unlink(missing_ok=True)
        print(f"Exp B complete in {out['elapsed_s']}s", flush=True)


if __name__ == "__main__":
    main()
