#!/usr/bin/env python3
"""Stage 4: Controlled Long-Context Recall & Accuracy Cliff Study (T = 256 -> 65,536 = 128x Train T).
Trains 4 parameter-matched (~0.67-0.72M, d=128, L=4) architectures on the exact same 3-phase
WSD Short-to-Long Curriculum (P1_T48 induction grokking -> P2_T256 -> P3_T512 joint WikiText-2
+ variable-position Multi-Key Associative Recall inside untouched WikiText-2 haystacks):
  1. Arch7d_NoPE_MLA       (3x GDN-2 + 1x NoPE-MLA + G1 + QK-Norm + Canon-AC + mHC C=2)
  2. Arch7d_NoPE_<LogN>    (same weights, test-time NoPE log_n / Scalable-Softmax tuned on val)
  3. Arch7d_RoPE_MLA       (3x GDN-2 + 1x RoPE-MLA; isolates NoPE vs RoPE inside Arch-7d)
  4. Arch7a_Pure_GDN2      (4x GDN-2, 0 KV cache; pure constant-memory recurrence)
  5. GQA_Full_RoPE10k      (4x RoPE-GQA, rope_base=10,000)
  6. GQA_Full_RoPE_NTK500k (same GQA_Full weights, test-time NTK rope_base=500,000)

Token space (vocab=256):
  - 0..127: untouched raw WikiText-2 ASCII prose (haystack + LM evaluation)
  - 128..143: 16 unique key tokens K_0..K_15 (disjoint from ASCII prose)
  - 160..175: 16 unique value tokens V_0..V_15 (random exact-match chance = 6.25%)
  - 192 / 193: BIND / QUERY delimiters ([BIND, K, V] ... [QUERY, K] -> V)

Evaluates exact NIAH recall (depths 15%/50%/85%, 6..18 probes/horizon) and 4-key MQAR
from T=256 to T=65,536 (128x T_train=512)."""
from __future__ import annotations

import argparse
import json
import math
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np

from common_longctx import (
    BCIR_EXT_IGNORE,
    LOGN_LINEAR,
    LOGN_OFF,
    LOGN_SQRT,
    OPT_Q8_BF16_GRAD,
    RESULTS_DIR,
    Abi6Model,
    LongCtxEngine,
    default_policy,
    host_provenance,
    load_wikitext_bytes,
    make_arch7d_spec,
    make_gqa_spec,
    make_pure_gdn2_spec,
    peak_rss_mib,
    write_csv,
    write_json,
)

KEY_BASE = 128
VAL_BASE = 160
N_KV = 16
TOK_BIND = 192
TOK_QUERY = 193


def make_niah_prompt(
    haystack_stream: np.ndarray,
    total_prompt_len: int,
    depth_frac: float,
    rng: np.random.Generator,
    n_distractor_keys: int = 0,
) -> Tuple[np.ndarray, np.ndarray]:
    """Build exact byte-level Needle-in-a-Haystack prompt of length `total_prompt_len`
    embedding `[BIND, K_0, V_0]` at `depth_frac` inside untouched WikiText-2 prose,
    plus `n_distractor_keys` extra bindings (MQAR), ending with `[QUERY, K_0]` -> `V_0`."""
    ks = rng.choice(N_KV, size=1 + n_distractor_keys, replace=False) + KEY_BASE
    vs = rng.choice(N_KV, size=1 + n_distractor_keys, replace=True) + VAL_BASE

    max_off = len(haystack_stream) - total_prompt_len - 16
    off = int(rng.integers(0, max(1, max_off)))
    buf = haystack_stream[off : off + total_prompt_len].copy()

    usable = total_prompt_len - 10
    tpos = max(2, min(usable - 4, int(usable * depth_frac)))
    placed = [(tpos, tpos + 3)]

    for di in range(n_distractor_keys):
        pos = max(2, min(usable - 4, int(usable * ((di + 1) / (n_distractor_keys + 2)))))
        for _ in range(32):
            if all(pos + 5 <= a or pos >= b + 2 for a, b in placed):
                break
            pos = (pos + 11) % max(16, usable - 4)
            pos = max(2, min(usable - 4, pos))
        buf[pos] = TOK_BIND
        buf[pos + 1] = int(ks[di + 1])
        buf[pos + 2] = int(vs[di + 1])
        placed.append((pos, pos + 3))

    buf[tpos] = TOK_BIND
    buf[tpos + 1] = int(ks[0])
    buf[tpos + 2] = int(vs[0])
    buf[total_prompt_len - 2] = TOK_QUERY
    buf[total_prompt_len - 1] = int(ks[0])
    return np.ascontiguousarray(buf, dtype=np.uint32), np.array([int(vs[0])], dtype=np.uint32)


def make_phase_batches(
    train_stream: np.ndarray,
    n_steps: int,
    batch: int,
    seq_len: int,
    n_pairs: int,
    lm_lanes: int,
    seed: int,
) -> Tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    toks = np.empty((n_steps, batch, seq_len), dtype=np.uint32)
    tgts = np.empty((n_steps, batch, seq_len), dtype=np.uint32)
    max_off = len(train_stream) - seq_len - 32
    for s in range(n_steps):
        for b in range(batch):
            off = int(rng.integers(0, max_off))
            arr = train_stream[off : off + seq_len + 1].copy()
            mask = np.zeros(seq_len, dtype=bool)
            if b < lm_lanes:
                # Untouched WikiText-2 prose supervision (trailing 16 bytes -> balanced with recall tokens from P1 onward)
                mask[max(0, seq_len - 16) :] = True
            else:
                ks = rng.choice(N_KV, size=n_pairs, replace=False) + KEY_BASE
                vs = rng.choice(N_KV, size=n_pairs, replace=True) + VAL_BASE
                q_blk = n_pairs * 3 + 1
                min_qs = min(seq_len - q_blk - 1, max(n_pairs * 3 + 2, seq_len // 2))
                q_start = int(rng.integers(min_qs, max(min_qs + 1, seq_len - q_blk)))
                span = max(3, (q_start - 2) // n_pairs)
                for i in range(n_pairs):
                    lo = 1 + i * span
                    hi = max(lo + 1, min(q_start - 3, lo + span - 2))
                    p = int(rng.integers(lo, max(lo + 1, hi)))
                    arr[p] = TOK_BIND
                    arr[p + 1] = int(ks[i])
                    arr[p + 2] = int(vs[i])
                cur = q_start
                for qi in rng.permutation(n_pairs):
                    idx_q = int(qi)
                    arr[cur] = TOK_QUERY
                    arr[cur + 1] = int(ks[idx_q])
                    arr[cur + 2] = int(vs[idx_q])
                    mask[cur + 1] = True  # target at cur+1 is arr[cur+2] = vs[qi]
                    cur += 3
            toks[s, b] = arr[:-1]
            t_row = arr[1:].copy()
            t_row[~mask] = BCIR_EXT_IGNORE
            tgts[s, b] = t_row
    return np.ascontiguousarray(toks), np.ascontiguousarray(tgts)


def wsd_lrs(n_steps: int, lr_hi: float, lr_lo: float, warmup: int, stable_end: int) -> List[float]:
    out = []
    for s in range(n_steps):
        if s < warmup:
            out.append(lr_hi * float(s + 1) / float(max(1, warmup)))
        elif s < stable_end:
            out.append(lr_hi)
        else:
            prog = float(s - stable_end) / float(max(1, n_steps - stable_end - 1))
            out.append(lr_lo + 0.5 * (lr_hi - lr_lo) * (1.0 + math.cos(math.pi * prog)))
    return out


def make_arch_catalog():
    # Parameter-matched (~0.68-0.78M, d=128, L=4, h=4, kvh=2, mla_dc=64, mla_dr=16)
    return [
        (
            "Arch7d_NoPE_MLA",
            lambda B, T, sk=0: make_arch7d_spec(
                128, 4, 4, 2, 224, 64, 16, batch=B, seq=T, threads=2, skip_init=sk, use_rope_mla=False
            ),
        ),
        (
            "Arch7d_RoPE_MLA",
            lambda B, T, sk=0: make_arch7d_spec(
                128, 4, 4, 2, 208, 64, 16, batch=B, seq=T, threads=2, skip_init=sk, use_rope_mla=True
            ),
        ),
        (
            "Arch7a_Pure_GDN2",
            lambda B, T, sk=0: make_pure_gdn2_spec(
                128, 4, 4, 2, 224, 16, batch=B, seq=T, threads=2, skip_init=sk
            ),
        ),
        (
            "GQA_Full_RoPE10k",
            lambda B, T, sk=0: make_gqa_spec(
                128, 4, 4, 2, 320, batch=B, seq=T, threads=2, skip_init=sk, rope_base=10000.0
            ),
        ),
    ]


def train_single_arch(
    name: str, spec_fn, train_stream: np.ndarray, test_stream: np.ndarray, tmp_dir: Path
) -> Dict[str, Any]:
    # 3-phase WSD curriculum on pure associative recall inside untouched WikiText-2 haystacks
    phases = [
        ("P1_T48", 8, 48, 1800, 4, 0, 5.0e-3, 2.5e-3, 25, 1500),
        ("P2_T256", 4, 256, 160, 6, 0, 2.5e-3, 1.5e-3, 0, 110),
        ("P3_T512", 4, 512, 120, 6, 0, 1.5e-3, 3.0e-4, 0, 50),
    ]
    w = None
    opt_b = None
    t_all = time.perf_counter()
    phase_logs = []
    tot_tokens = 0
    n_params = 0
    kv_bt = 0
    rec_kib = 0.0

    for pi, (pname, B, T, nst, npa, lml, lr_hi, lr_lo, warm, st_end) in enumerate(phases):
        tk, tg = make_phase_batches(train_stream, nst, B, T, npa, lml, seed=2026 + pi * 97)
        lrs = wsd_lrs(nst, lr_hi, lr_lo, warm, st_end)
        tp = time.perf_counter()
        with Abi6Model(spec_fn(B, T, 0 if w is None else 1), default_policy(OPT_Q8_BF16_GRAD)) as m:
            m.configure_adagc(enable=True, beta=0.98, lambda_mult=1.05, warmup_steps=1)
            m.configure_kahan(embed=True, norm=True)
            if w is not None:
                m.load_weights(w)
                assert opt_b is not None
                m.load_opt_state(opt_b)
            evs = m.train_steps(tk, tg, lrs=lrs, lr_base=lr_hi, beta1=0.9, beta2=0.95, wd=0.01, grad_clip=3.0)
            w = m.weights_copy()
            opt_b = m.save_opt_state()
            ms = m.mem_stats()
            n_params = m.n_params
            kv_bt = ms["infer_kv_bytes_per_tok"]
            rec_kib = ms["infer_rec_state_bytes"] / 1024.0
        pwall = time.perf_counter() - tp
        ptoks = nst * B * T
        tot_tokens += ptoks
        pl = {
            "phase": pname,
            "seq_len": T,
            "steps": nst,
            "tokens": ptoks,
            "wall_s": round(pwall, 2),
            "start_loss": round(evs[0]["loss"], 4),
            "end_loss": round(evs[-1]["loss"], 4),
        }
        phase_logs.append(pl)
        print(f"  {name:18s} {pname:7s}: loss {pl['start_loss']:.3f} -> {pl['end_loss']:.4f} ({pwall:.1f}s)")

    assert w is not None
    np.save(tmp_dir / f"{name}.npy", w)
    wall = time.perf_counter() - t_all

    # Quick in-dist & 4x extrap sanity check at T=256/512/2048
    sanity = {}
    with Abi6Model(spec_fn(1, 512, 1), default_policy(OPT_Q8_BF16_GRAD)) as mev:
        mev.load_weights(w)
        with LongCtxEngine(mev, max_seq=2100, threads=2) as lc:
            cfg = lc.make_cfg()
            for Th in (256, 512, 2048):
                rng = np.random.default_rng(700 + Th)
                ex = [
                    lc.eval_needle_prompt(*make_niah_prompt(test_stream, Th - 4, d, rng), cfg=cfg)["exact_match"]
                    for d in (0.15, 0.50, 0.85)
                    for _ in range(4)
                ]
                sanity[f"T{Th}"] = round(float(np.mean(ex)), 4)

    ts = {
        "model": name,
        "n_params": n_params,
        "params_m": round(n_params / 1e6, 3),
        "kv_bytes_per_tok": kv_bt,
        "rec_state_kib": round(rec_kib, 2),
        "train_tokens": tot_tokens,
        "train_wall_s": round(wall, 2),
        "train_tok_per_s": round(tot_tokens / wall, 1),
        "phases": phase_logs,
        "end_train_loss": phase_logs[-1]["end_loss"],
        "sanity_recall": sanity,
    }
    print(
        f"  TRAINED {name:18s} ({ts['params_m']:.3f}M, KV={kv_bt}B/t) in {wall:.1f}s | "
        f"sanity T256={100*sanity['T256']:.0f}% T512={100*sanity['T512']:.0f}% T2048={100*sanity['T2048']:.0f}%"
    )
    return ts


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--part",
        choices=(
            "train_0", "train_1", "train_2", "train_3",
            "eval_val", "eval_0", "eval_1", "eval_2", "eval_3",
            "eval_4", "eval_5",
            "eval_4a", "eval_4b", "eval_4c",
            "eval_5a", "eval_5b", "eval_5c",
            "all",
        ),
        default="all",
    )
    args = ap.parse_args()

    t0 = time.perf_counter()
    train_s = load_wikitext_bytes("train")
    val_s = load_wikitext_bytes("validation")
    test_s = load_wikitext_bytes("test")

    catalog = make_arch_catalog()
    json_path = RESULTS_DIR / "stage4_recall_horizon_cliff.json"
    doc: Dict[str, Any] = json.loads(json_path.read_text(encoding="utf-8")) if json_path.exists() else {}
    ts_map: Dict[str, Dict[str, Any]] = {x["model"]: x for x in doc.get("train_summaries", [])}
    tmp_dir = Path("/tmp/bcir_stage4_wts")
    tmp_dir.mkdir(parents=True, exist_ok=True)

    train_indices: List[int] = []
    if args.part.startswith("train_"):
        train_indices = [int(args.part.split("_")[1])]
    elif args.part == "all":
        train_indices = [0, 1, 2, 3]

    if train_indices:
        for ti in train_indices:
            name, sp_fn = catalog[ti]
            print(f"=== 4A. TRAINING {name} (3-phase WSD T=48->256->512) ===")
            ts = train_single_arch(name, sp_fn, train_s, test_s, tmp_dir)
            ts_map[name] = ts
        doc["train_summaries"] = [ts_map[n] for n, _ in catalog if n in ts_map]
        doc["stage"] = "stage4_recall_horizon_cliff"
        doc["provenance"] = host_provenance()
        write_json(json_path, doc)

    if args.part in ("eval_val", "all"):
        print("\n=== 4B. VALIDATION TUNING OF NoPE log_n / SCALABLE-SOFTMAX (VAL T=2048, 4096, 8192) ===")
        w_nope = np.load(tmp_dir / "Arch7d_NoPE_MLA.npy")
        sp_nope = catalog[0][1](1, 512, 1)
        val_tuning = []
        best_cfg_spec = ("LogN_Sqrt", LOGN_SQRT, 0.0)
        best_val_score = -1.0
        with Abi6Model(sp_nope, default_policy(OPT_Q8_BF16_GRAD)) as m_nope:
            m_nope.load_weights(w_nope)
            with LongCtxEngine(m_nope, max_seq=8400, threads=2) as lc_val:
                cands = [
                    ("Unscaled", LOGN_OFF, 0.0),
                    ("LogN_Sqrt", LOGN_SQRT, 0.0),
                    ("LogN_Lin_k015", LOGN_LINEAR, 0.15),
                    ("LogN_Lin_k030", LOGN_LINEAR, 0.30),
                    ("LogN_Lin_k050", LOGN_LINEAR, 0.50),
                    ("LogN_Lin_k080", LOGN_LINEAR, 0.80),
                    ("LogN_Lin_k120", LOGN_LINEAR, 1.20),
                ]
                for cname, mode, kap in cands:
                    cfg = lc_val.make_cfg(nope_logn_mode=mode, train_ctx=512, logn_kappa=kap)
                    rng_v = np.random.default_rng(555)
                    ex_v, ce_v = [], []
                    nf_v = 0
                    for Tv in (2048, 4096, 8192):
                        for d in (0.15, 0.50, 0.85):
                            for _ in range(2):
                                pt, et = make_niah_prompt(val_s, Tv - 4, d, rng_v)
                                rv = lc_val.eval_needle_prompt(pt, et, cfg=cfg)
                                nf_v += int(rv["nonfinite"])
                                ex_v.append(rv["exact_match"])
                                ce_v.append(rv["target_ce"])
                    mean_ex = float(np.mean(ex_v))
                    mean_ce = float(np.mean(ce_v))
                    valid_cand = (nf_v == 0) and math.isfinite(mean_ce)
                    sc = (mean_ex - 1e-3 * mean_ce) if valid_cand else float("-inf")
                    val_tuning.append({
                        "candidate": cname,
                        "mode": mode,
                        "kappa": kap,
                        "val_exact_recall": round(mean_ex, 4),
                        "val_target_ce": round(mean_ce, 4) if math.isfinite(mean_ce) else None,
                        "val_nonfinite": nf_v,
                    })
                    print(f"  VAL {cname:16s}: exact={100*mean_ex:5.1f}%, ce={mean_ce:.4f}, nf={nf_v}")
                    if mode != LOGN_OFF and valid_cand and sc > best_val_score:
                        best_val_score = sc
                        best_cfg_spec = (cname, mode, kap)
        print(f"  SELECTED NoPE log_n winner on validation: {best_cfg_spec}")
        doc["val_logn_tuning"] = val_tuning
        doc["selected_logn"] = {"name": best_cfg_spec[0], "mode": best_cfg_spec[1], "kappa": best_cfg_spec[2]}
        write_json(json_path, doc)

    eval_tasks: List[Tuple[int, List[int], List[int], int | None]] = []
    full_h = [256, 512, 1024, 2048, 4096, 8192, 16384, 32768, 65536]
    full_mq = [512, 2048, 8192, 32768]
    if args.part in ("eval_0", "eval_1", "eval_2", "eval_3", "eval_4", "eval_5"):
        eval_tasks = [(int(args.part.split("_")[1]), full_h, full_mq, None)]
    elif args.part in ("eval_4a", "eval_5a"):
        idx = 4 if args.part == "eval_4a" else 5
        eval_tasks = [(idx, [256, 512, 1024, 2048, 4096, 8192], [512, 2048, 8192], None)]
    elif args.part in ("eval_4b", "eval_5b"):
        idx = 4 if args.part == "eval_4b" else 5
        eval_tasks = [(idx, [16384], [], 2)]
    elif args.part in ("eval_4c", "eval_5c"):
        idx = 4 if args.part == "eval_4c" else 5
        eval_tasks = [(idx, [32768], [], 1)]
    elif args.part == "all":
        eval_tasks = [(i, full_h, full_mq, None) for i in range(6)]

    if eval_tasks:
        sel = doc["selected_logn"]
        best_cfg_spec = (sel["name"], int(sel["mode"]), float(sel["kappa"]))

        eval_plan = [
            ("Arch7d_NoPE_MLA", "Arch7d_NoPE_MLA", catalog[0][1](1, 512, 1), dict(nope_logn_mode=LOGN_OFF, train_ctx=512)),
            (f"Arch7d_NoPE_{best_cfg_spec[0]}", "Arch7d_NoPE_MLA", catalog[0][1](1, 512, 1), dict(nope_logn_mode=best_cfg_spec[1], train_ctx=512, logn_kappa=best_cfg_spec[2])),
            ("Arch7d_RoPE_MLA", "Arch7d_RoPE_MLA", catalog[1][1](1, 512, 1), dict(nope_logn_mode=LOGN_OFF, train_ctx=512)),
            ("Arch7a_Pure_GDN2", "Arch7a_Pure_GDN2", catalog[2][1](1, 512, 1), dict(nope_logn_mode=LOGN_OFF, train_ctx=512)),
            ("GQA_Full_RoPE10k", "GQA_Full_RoPE10k", catalog[3][1](1, 512, 1), dict(nope_logn_mode=LOGN_OFF, train_ctx=512)),
            ("GQA_Full_RoPE_NTK500k", "GQA_Full_RoPE10k", catalog[3][1](1, 512, 1), dict(nope_logn_mode=LOGN_OFF, train_ctx=512, rope_base_override=500000.0)),
        ]

        niah_by_arm: Dict[str, List[Dict[str, Any]]] = doc.get("_niah_by_arm", {})
        mqar_by_arm: Dict[str, List[Dict[str, Any]]] = doc.get("_mqar_by_arm", {})

        for ei, h_sub, mq_sub, reps_override in eval_tasks:
            arm_name, wkey, sp_ev, cfg_kw = eval_plan[ei]
            print(f"\n=== 4C ({args.part}). EVALUATING {arm_name} (horizons={h_sub}, mqar={mq_sub}) ===")
            w = np.load(tmp_dir / f"{wkey}.npy")
            with Abi6Model(sp_ev, default_policy(OPT_Q8_BF16_GRAD)) as m_ev:
                m_ev.load_weights(w)
                with LongCtxEngine(m_ev, max_seq=64, threads=1) as tmp_lc:
                    cfg = tmp_lc.make_cfg(**cfg_kw)
                max_h = max(h_sub + mq_sub) + 64
                nr_new: List[Dict[str, Any]] = []
                mr_new: List[Dict[str, Any]] = []
                with LongCtxEngine(m_ev, max_seq=max_h, threads=2) as lc:
                    for T in h_sub:
                        depths = [0.15, 0.50, 0.85]
                        reps = reps_override if reps_override is not None else (6 if T <= 4096 else (4 if T <= 16384 else 3))
                        rng = np.random.default_rng(90000 + T)
                        ex_list, ce_list, ent_list, sink_list, far_list = [], [], [], [], []
                        by_depth = {d: [] for d in depths}
                        tot_ms, max_sn, last_state_b = 0.0, 0.0, 0
                        for d in depths:
                            for _ in range(reps):
                                pt, et = make_niah_prompt(test_s, T - 4, d, rng, n_distractor_keys=0)
                                r = lc.eval_needle_prompt(pt, et, cfg=cfg)
                                ex_list.append(r["exact_match"])
                                ce_list.append(r["target_ce"])
                                ent_list.append(r["mean_attn_entropy"])
                                sink_list.append(r["mean_attn_sink"])
                                far_list.append(r["mean_far_attn_mass"])
                                max_sn = max(max_sn, r["max_gdn_state_norm"])
                                by_depth[d].append(r["exact_match"])
                                tot_ms += r["total_ms"]
                                last_state_b = r["state_bytes"]
                        row = {
                            "arm": arm_name,
                            "horizon_T": T,
                            "extrap_mult": round(T / 512.0, 2),
                            "n_probes": len(ex_list),
                            "niah_exact_recall": round(float(np.mean(ex_list)), 4),
                            "niah_target_ce": round(float(np.mean(ce_list)), 4),
                            "recall_depth_15": round(float(np.mean(by_depth[0.15])), 4),
                            "recall_depth_50": round(float(np.mean(by_depth[0.50])), 4),
                            "recall_depth_85": round(float(np.mean(by_depth[0.85])), 4),
                            "attn_entropy": round(float(np.mean(ent_list)), 4),
                            "attn_sink": round(float(np.mean(sink_list)), 5),
                            "far_attn_mass": round(float(np.mean(far_list)), 4),
                            "max_gdn_state_norm": round(max_sn, 4),
                            "state_mib": round(last_state_b / (1024.0 ** 2), 3),
                            "eval_ms_per_probe": round(tot_ms / len(ex_list), 1),
                        }
                        nr_new.append(row)
                        print(
                            f"  {arm_name:24s} T={T:5d} ({row['extrap_mult']:5.1f}x): "
                            f"NIAH={100*row['niah_exact_recall']:5.1f}% "
                            f"(d15/50/85={100*row['recall_depth_15']:.0f}/{100*row['recall_depth_50']:.0f}/{100*row['recall_depth_85']:.0f}%, "
                            f"ce={row['niah_target_ce']:.3f}, H={row['attn_entropy']:.2f}) | state={row['state_mib']:.2f}MiB | {row['eval_ms_per_probe']:.0f}ms/p"
                        )
                    for T in mq_sub:
                        rng = np.random.default_rng(77000 + T)
                        reps = 12 if T <= 4096 else 6
                        ex_l, ce_l = [], []
                        for idx_m in range(reps):
                            d = [0.15, 0.50, 0.85][idx_m % 3]
                            pt, et = make_niah_prompt(test_s, T - 4, d, rng, n_distractor_keys=3)
                            r = lc.eval_needle_prompt(pt, et, cfg=cfg)
                            ex_l.append(r["exact_match"])
                            ce_l.append(r["target_ce"])
                        mr_new.append({
                            "arm": arm_name,
                            "horizon_T": T,
                            "n_keys": 4,
                            "n_probes": reps,
                            "mqar_exact_recall": round(float(np.mean(ex_l)), 4),
                            "mqar_target_ce": round(float(np.mean(ce_l)), 4),
                        })

                # Merge incrementally by horizon_T
                hmap = {int(r["horizon_T"]): r for r in niah_by_arm.get(arm_name, [])}
                for r in nr_new:
                    hmap[int(r["horizon_T"])] = r
                merged_nr = [hmap[k] for k in sorted(hmap.keys())]
                niah_by_arm[arm_name] = merged_nr

                mmap = {int(r["horizon_T"]): r for r in mqar_by_arm.get(arm_name, [])}
                for r in mr_new:
                    mmap[int(r["horizon_T"])] = r
                mqar_by_arm[arm_name] = [mmap[k] for k in sorted(mmap.keys())]

        arm_order = [x[0] for x in eval_plan if x[0] in niah_by_arm]
        all_niah = [r for a in arm_order for r in niah_by_arm[a]]
        all_mqar = [r for a in arm_order for r in mqar_by_arm.get(a, [])]
        arm_summaries = []
        for a in arm_order:
            merged_nr = niah_by_arm[a]
            by_t = {int(r["horizon_T"]): r for r in merged_nr}

            def _max_t_a(thresh: float) -> int:
                best = 0
                for r in merged_nr:
                    if int(r["horizon_T"]) < 512:
                        continue
                    if r["niah_exact_recall"] >= thresh:
                        best = int(r["horizon_T"])
                    else:
                        break
                return best

            arm_summaries.append({
                "arm": a,
                "t_train": 512,
                "in_dist_t512_recall": by_t[512]["niah_exact_recall"] if 512 in by_t else "",
                "max_t_ge_95pct": _max_t_a(0.95),
                "max_t_ge_90pct": _max_t_a(0.90),
                "max_t_ge_80pct": _max_t_a(0.80),
                "max_t_ge_50pct": _max_t_a(0.50),
                "t8k_exact_recall": by_t[8192]["niah_exact_recall"] if 8192 in by_t else "",
                "t16k_exact_recall": by_t[16384]["niah_exact_recall"] if 16384 in by_t else "",
                "t32k_exact_recall": by_t[32768]["niah_exact_recall"] if 32768 in by_t else "",
                "t64k_exact_recall": by_t[65536]["niah_exact_recall"] if 65536 in by_t else "",
                "max_measured_T": max(by_t.keys()),
                "max_measured_state_mib": by_t[max(by_t.keys())]["state_mib"],
            })

        write_csv(RESULTS_DIR / "stage4_recall_cliff_256_to_64k.csv", all_niah, list(all_niah[0].keys()))
        write_csv(RESULTS_DIR / "stage4_mqar_4key.csv", all_mqar, list(all_mqar[0].keys()))
        write_csv(RESULTS_DIR / "stage4_arm_horizon_summary.csv", arm_summaries, list(arm_summaries[0].keys()))
        doc["_niah_by_arm"] = niah_by_arm
        doc["_mqar_by_arm"] = mqar_by_arm
        doc["arm_summaries"] = arm_summaries
        doc["peak_rss_mib"] = max(float(doc.get("peak_rss_mib", 0.0)), peak_rss_mib())
        doc["last_part_wall_s"] = round(time.perf_counter() - t0, 2)
        write_json(json_path, doc)

    print(f"Stage 4 (part={args.part}) COMPLETE in {time.perf_counter() - t0:.1f}s (peak_rss={peak_rss_mib():.1f} MiB)")


if __name__ == "__main__":
    main()
