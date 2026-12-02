#!/usr/bin/env python3
"""Experiment C (Upgrade 4): On-Policy Localized Correction Law for Weight + Harness
Co-Evolution (SIA arXiv:2605.27276, Yu et al. arXiv:2609.09134, Yang arXiv:2607.08938).

Directly tests whether off-policy full-trajectory expert imitation breaks student-harness fit
(Yu et al. 2026d) and whether on-policy localized failure-segment correction (masking all
non-failing tokens with BCIR_EXT_IGNORE so gradients update ONLY failing spans inside the
active Tier 1 harness) preserves/improves BOTH standalone and co-evolved performance.
"""
from __future__ import annotations

import math
import time
from typing import Any, Dict, List, Tuple

import numpy as np

from common_upgrades import (
    BCIR_EXT_IGNORE,
    CKPT_10M_Q8,
    OPT_Q8_MUON_BF16_GRAD,
    RESULTS_DIR,
    Abi6UpgradesModel,
    AdamWParams,
    SspConfig,
    StatefulV2,
    decode_bcirq8_ckpt,
    load_wikitext_bytes,
    make_arch7d_10m_spec,
    make_arch7d_2m_spec,
    make_prompt_set,
    sample_lm_batches,
    score_rollouts,
    write_csv,
    write_json,
)


def make_evolved_harness() -> SspConfig:
    """Tier 1 SSP-Live harness (partially effective on Arch7d_2M so real failing spans exist for co-evolution)."""
    cfg = SspConfig()
    cfg.adaptive_echo_only = 1
    cfg.echo_ngram = 4
    cfg.echo_window = 48
    cfg.state_echo_damp = 0.40
    cfg.gdn_erase_shift = 0.70
    cfg.mla_repeat_logit_bias = -1.75
    cfg.ngram_block_penalty = 0.85
    cfg.rep_penalty = 1.04
    cfg.rep_window = 32
    return cfg


def build_coevolution_datasets(
    st_student: StatefulV2,
    st_teacher: StatefulV2,
    prompts: np.ndarray,
    harness: SspConfig,
    gen_len: int = 64,
) -> Dict[str, Any]:
    """Construct matched-size (32 seqs x 128 tokens) co-evolution datasets from student+harness rollouts:
      1. OffPolicy_FullImitation: teacher-10M clean rollouts (off-policy vs student+harness),
         supervising all 64 continuation positions.
      2. OnPolicy_FullHarness: student+harness rollouts with failing spans corrected by teacher-10M,
         supervising all 64 continuation positions.
      3. OnPolicy_LocalizedCorrection: exact same student+harness trajectories, but masking EVERY
         non-failing token via BCIR_EXT_IGNORE so gradients update ONLY on teacher-corrected failing spans!
    """
    n_p, p_len = prompts.shape
    seq_len = p_len + gen_len  # 128

    # 1. Teacher clean rollouts (with strong anti-loop guard so teacher provides fluent targets)
    t_cfg = SspConfig()
    t_cfg.ngram_block_penalty = 3.0
    t_cfg.rep_penalty = 1.10
    t_cfg.rep_window = 32
    t_cfg.echo_ngram = 4
    t_cfg.echo_window = 48
    teacher_seqs, _, _ = st_teacher.generate_batch(prompts, gen_len=gen_len, ssp=t_cfg)

    # 2. Student on-policy rollouts INSIDE active Tier 1 harness
    stud_seqs, _, stud_echo = st_student.generate_batch(prompts, gen_len=gen_len, ssp=harness)

    off_tk = np.empty((n_p, seq_len), dtype=np.uint32)
    off_tg = np.full((n_p, seq_len), BCIR_EXT_IGNORE, dtype=np.uint32)
    for i in range(n_p):
        off_tk[i] = teacher_seqs[i]
        off_tg[i, p_len - 1 : seq_len - 1] = teacher_seqs[i, p_len:seq_len]

    on_full_tk = np.empty((n_p, seq_len), dtype=np.uint32)
    on_full_tg = np.full((n_p, seq_len), BCIR_EXT_IGNORE, dtype=np.uint32)
    on_loc_tk = np.empty((n_p, seq_len), dtype=np.uint32)
    on_loc_tg = np.full((n_p, seq_len), BCIR_EXT_IGNORE, dtype=np.uint32)

    total_loc_sup = 0
    n_prompts_with_failure = 0
    for i in range(n_p):
        seq = stud_seqs[i].copy()
        gen_list = seq[p_len:].tolist()
        seen_ng = set()
        fail_flags = np.zeros(gen_len, dtype=np.bool_)
        for g in range(gen_len):
            if int(stud_echo[i, g]) != 0:
                fail_flags[g] = True
            if g >= 3:
                ng = tuple(gen_list[g - 3 : g + 1])
                if ng in seen_ng:
                    fail_flags[max(0, g - 2) : min(gen_len, g + 2)] = True
                else:
                    seen_ng.add(ng)

        corrected = seq.copy()
        sup_mask = np.zeros(gen_len, dtype=np.bool_)
        # Always query teacher-10M for localized correction: at first failure span (or last 12 tokens if no echo)
        if np.any(fail_flags):
            n_prompts_with_failure += 1
            f0 = int(np.argmax(fail_flags))
            span = min(20, gen_len - f0)
        else:
            f0 = gen_len - 12
            span = 12

        # Run teacher-10M on the EXACT on-policy prefix corrected[:p_len + f0] to generate true teacher fix
        st_teacher.reset()
        pref_len = p_len + f0
        logits = None
        for t in range(pref_len):
            logits = st_teacher.step(
                int(corrected[t]),
                in_gen=(t + 1 == pref_len),
                ssp=t_cfg if (t + 1 == pref_len) else None,
            )
        hist = corrected[:pref_len].tolist()
        for k in range(span):
            lg = logits.astype(np.float64).copy()
            if len(hist) >= 4:
                tail = tuple(hist[-3:])
                for j in range(max(0, len(hist) - 48), len(hist) - 3):
                    if tuple(hist[j : j + 3]) == tail:
                        lg[hist[j + 3]] -= 3.5
            nxt = int(np.argmax(lg))
            corrected[pref_len + k] = nxt
            hist.append(nxt)
            if np.any(fail_flags):
                sup_mask[f0 + k] = True
            if k + 1 < span:
                logits = st_teacher.step(nxt, in_gen=True, ssp=t_cfg)

        on_full_tk[i] = corrected
        on_full_tg[i, p_len - 1 : seq_len - 1] = corrected[p_len:seq_len]

        on_loc_tk[i] = corrected
        # If no failure on this prompt, supervise only the final 4 teacher-corrected tokens so batch is never all-masked
        if not np.any(sup_mask):
            sup_mask[f0 : f0 + 4] = True
        for g in range(gen_len - 1):
            if sup_mask[g]:
                on_loc_tg[i, p_len - 1 + g] = corrected[p_len + g]
                total_loc_sup += 1

    off_sup = int(np.sum(off_tg != BCIR_EXT_IGNORE))
    return {
        "OffPolicy_FullImitation": (off_tk, off_tg),
        "OnPolicy_FullHarness": (on_full_tk, on_full_tg),
        "OnPolicy_Localized_NoReplay": (on_loc_tk, on_loc_tg),
        "OnPolicy_Localized_Anchored": (on_loc_tk, on_loc_tg),
        "stats": {
            "n_prompts": int(n_p),
            "n_prompts_with_failure": int(n_prompts_with_failure),
            "off_policy_supervised_tokens": off_sup,
            "on_policy_localized_supervised_tokens": int(total_loc_sup),
            "localized_mask_sparsity_pct": round(100.0 * (1.0 - total_loc_sup / float(max(1, off_sup))), 2),
        },
    }


def eval_student_pair(
    model: Abi6UpgradesModel,
    test_prompts: np.ndarray,
    harness: SspConfig,
    test_tk: np.ndarray,
    test_tg: np.ndarray,
) -> Dict[str, Any]:
    ce_res = model.evaluate(test_tk, test_tg)
    with StatefulV2(model, max_seq=256) as st:
        ot_no, _, _ = st.generate_batch(test_prompts, gen_len=64, ssp=None)
        ot_wh, _, _ = st.generate_batch(test_prompts, gen_len=64, ssp=harness)
    sc_no = score_rollouts(ot_no, 64)
    sc_wh = score_rollouts(ot_wh, 64)
    return {
        "test_ce": round(float(ce_res["ce"]), 5),
        "test_ppl": round(math.exp(float(ce_res["ce"])), 4),
        "no_harness_score": round(sc_no["score"], 3),
        "no_harness_loop_pct": round(sc_no["loop_rate"] * 100.0, 2),
        "no_harness_dist4": round(sc_no["dist4"], 4),
        "with_harness_score": round(sc_wh["score"], 3),
        "with_harness_loop_pct": round(sc_wh["loop_rate"] * 100.0, 2),
        "with_harness_dist4": round(sc_wh["dist4"], 4),
    }


def main() -> None:
    t0 = time.perf_counter()
    tr = load_wikitext_bytes("train")
    va = load_wikitext_bytes("validation")
    te = load_wikitext_bytes("test")

    # 1. Pre-train Arch7d_2M student base (120 steps, 61,440 tok)
    sp2 = make_arch7d_2m_spec(batch=4, time_len=128, threads=2, seed=42)
    tk_pre, tg_pre = sample_lm_batches(tr, 120, 4, 128, seed=42000)
    tk_anchor, tg_anchor = sample_lm_batches(tr, 12, 4, 128, seed=49000)
    test_tk, test_tg = sample_lm_batches(te, 12, 4, 128, seed=60001)
    lrs_pre = np.array([
        3.0e-3 * (s + 1) / 16.0 if s < 16 else 3.0e-4 + 0.5 * 2.7e-3 * (1.0 + math.cos(math.pi * (s - 16) / 104.0))
        for s in range(120)
    ], dtype=np.float64)

    with Abi6UpgradesModel(sp2, opt_kind=OPT_Q8_MUON_BF16_GRAD) as m_base:
        m_base.configure_adagc(enable=True, beta=0.98, lambda_mult=1.05, abs_floor=1e-4, warmup_steps=2)
        m_base.configure_kahan(embed=True, norm=True)
        m_base.train_loop(tk_pre, tg_pre, lrs_pre, AdamWParams(3.0e-3, 0.9, 0.95, 1e-8, 0.01, 3.0))
        w_student_base = m_base.get_weights()

    evolve_prompts = make_prompt_set(va, n_prompts=32, prompt_len=64, seed=4100)
    test_prompts = make_prompt_set(te, n_prompts=32, prompt_len=64, seed=4200)
    harness = make_evolved_harness()

    # 2. Build datasets using student+harness & teacher-10M
    sp10 = make_arch7d_10m_spec(batch=1, time_len=128, threads=2, skip_init=1)
    with Abi6UpgradesModel(sp2, opt_kind=OPT_Q8_MUON_BF16_GRAD) as m_s, \
         Abi6UpgradesModel(sp10, opt_kind=OPT_Q8_MUON_BF16_GRAD) as m_t:
        m_s.set_weights(w_student_base)
        w10, _ = decode_bcirq8_ckpt(CKPT_10M_Q8, m_t)
        m_t.set_weights(w10)

        base_eval = eval_student_pair(m_s, test_prompts, harness, test_tk, test_tg)
        print("[ExpC] Base_Student:", base_eval, flush=True)

        with StatefulV2(m_s, max_seq=256) as st_s, StatefulV2(m_t, max_seq=256) as st_t:
            dsets = build_coevolution_datasets(st_s, st_t, evolve_prompts, harness, gen_len=64)
            print("[ExpC] Dataset stats:", dsets["stats"], flush=True)

    # 3. Fine-tune 4 co-evolution arms for matched 24 steps from identical w_student_base
    arms_out = [{
        "arm": "Base_Student", **base_eval,
        "delta_ce_vs_base": 0.0, "delta_with_harness": 0.0, "delta_no_harness": 0.0, "train_seconds": 0.0,
    }]
    ft_steps = 24
    ft_lrs = np.full(ft_steps, 1.8e-4, dtype=np.float64)
    ft_opt = AdamWParams(1.8e-4, 0.9, 0.95, 1e-8, 0.01, 3.0)

    for arm in (
        "OffPolicy_FullImitation",
        "OnPolicy_FullHarness",
        "OnPolicy_Localized_NoReplay",
        "OnPolicy_Localized_Anchored",
    ):
        all_tk, all_tg = dsets[arm]  # [32, 128]
        if arm == "OnPolicy_Localized_Anchored":
            # Interleave 12 localized on-policy correction steps + 12 real WikiText-2 anchor steps (=24 steps total)
            loc_b_tk = np.concatenate([all_tk.reshape(8, 4, 128), all_tk[:16].reshape(4, 4, 128)], axis=0)
            loc_b_tg = np.concatenate([all_tg.reshape(8, 4, 128), all_tg[:16].reshape(4, 4, 128)], axis=0)
            btk = np.empty((24, 4, 128), dtype=np.uint32)
            btg = np.empty((24, 4, 128), dtype=np.uint32)
            btk[0::2] = loc_b_tk
            btg[0::2] = loc_b_tg
            btk[1::2] = tk_anchor
            btg[1::2] = tg_anchor
        else:
            btk = np.concatenate([all_tk.reshape(8, 4, 128)] * 3, axis=0)
            btg = np.concatenate([all_tg.reshape(8, 4, 128)] * 3, axis=0)

        with Abi6UpgradesModel(sp2, opt_kind=OPT_Q8_MUON_BF16_GRAD) as m_arm:
            m_arm.set_weights(w_student_base)
            m_arm.configure_adagc(enable=True, beta=0.98, lambda_mult=1.05, abs_floor=1e-4, warmup_steps=2)
            m_arm.configure_kahan(embed=True, norm=True)
            t_tr0 = time.perf_counter()
            m_arm.train_loop(btk, btg, ft_lrs, ft_opt)
            tr_s = time.perf_counter() - t_tr0
            ev = eval_student_pair(m_arm, test_prompts, harness, test_tk, test_tg)
            row = {
                "arm": arm,
                **ev,
                "delta_ce_vs_base": round(ev["test_ce"] - base_eval["test_ce"], 5),
                "delta_with_harness": round(ev["with_harness_score"] - base_eval["with_harness_score"], 3),
                "delta_no_harness": round(ev["no_harness_score"] - base_eval["no_harness_score"], 3),
                "train_seconds": round(tr_s, 3),
            }
            arms_out.append(row)
            print(
                f"[ExpC] {arm:30s} CE={row['test_ce']:.5f} (dCE={row['delta_ce_vs_base']:+.5f}) "
                f"noH={row['no_harness_score']:.2f} ({row['delta_no_harness']:+.2f}) "
                f"withH={row['with_harness_score']:.2f} ({row['delta_with_harness']:+.2f})",
                flush=True,
            )

    out = {
        "experiment": "ExpC_Upgrade4_OnPolicy_Localized_Coevolution",
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "dataset_stats": dsets["stats"],
        "arms": arms_out,
    }
    write_json(RESULTS_DIR / "expC_coevolution_onpolicy.json", out)
    write_csv(RESULTS_DIR / "expC_coevolution_onpolicy.csv", arms_out)
    print(f"Exp C complete in {out['elapsed_s']}s", flush=True)


if __name__ == "__main__":
    main()
