#!/usr/bin/env python3
"""Stage 4 — Longer Multi-Seed 50.13M Precision Sweep (N6):
Closes PR #834's remaining training horizon gap using PR #834's verified exact-AD
C11 engine (bcir_fp400m_engine.c, Arch7d GDN-2 + MLA + SwiGLU, L=8, d=768, h=12,
ff=1664, d_c=192 -> 50.13M parameters) on real WikiText-2 / GPT-Data bytes.

3 seeds (42, 137, 271) x 5 policies:
  1. FP32_Ref             (full FP32 compute + FP32 master + Kahan norm)
  2. BF16_Master_RNE      (BF16 compute + BF16 master RNE)
  3. BF16_Master_Kahan    (BF16 compute + BF16 master Kahan CGD + Kahan norm)
  4. BF16_Master_PhiloxSR (BF16 Philox-SR compute + BF16 Philox-SR master)
  5. GraphAware_BCIR_G5   (G5 transfer: FP32 embed/GDN/MLA + Kahan norm + AEDACI guard,
                           BF16 bulky MLP + BF16-Kahan master)

Reports BOTH equal-token curves AND equal-wall-time curves, held-out val CE/PPL,
paired deltas vs FP32_Ref across seeds, and gradient/overflow telemetry.
Supports shard execution (--policy P --seed S) and deterministic merge (--merge).
"""
from __future__ import annotations

import argparse
import ctypes as ct
import json
import math
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

import numpy as np

from common_g5_geo import (
    FP400M_SRC_DIR,
    RESULTS_DIR,
    get_host_provenance,
    load_gpt_data_corpus_bytes,
    save_json,
)

if str(FP400M_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(FP400M_SRC_DIR))

import common_fp400m as cfp  # noqa: E402

SHARD_DIR = RESULTS_DIR / "stage4_shards"
SHARD_DIR.mkdir(parents=True, exist_ok=True)

SEEDS = [42, 137, 271]
POLICIES = [
    "FP32_Ref",
    "BF16_Master_RNE",
    "BF16_Master_Kahan",
    "BF16_Master_PhiloxSR",
    "GraphAware_BCIR_G5",
]


def _make_50m_spec(seed: int) -> cfp.ModelSpec:
    # Exact 50.13M BCIR-Arch7 hybrid GDN-2 + MLA + SwiGLU
    return cfp.ModelSpec(
        d=768,
        layers=8,
        heads=12,
        kv_heads=12,
        ff=1664,
        mla_dc=192,
        mla_dr=64,
        gate_rank=64,
        vocab=256,
        is_gqa=0,
        seed=seed,
        threads=2,
    )


def _make_policy(name: str, seed: int) -> cfp.PrecisionPolicy:
    pol = cfp.PrecisionPolicy()
    pol.opt_mode = cfp.OPT_ADAFACTOR_BF16
    pol.apt_enable = 0
    pol.aedaci_guard = 0
    pol.aedaci_kappa_thresh = 1e4
    pol.philox_key[0] = seed
    pol.philox_key[1] = seed ^ 0xA5A55A5A
    pol.step_index = 0

    if name == "FP32_Ref":
        pol.embed_fmt = cfp.FMT_FP32
        pol.gdn_fmt = cfp.FMT_FP32
        pol.mla_fmt = cfp.FMT_FP32
        pol.mlp_fmt = cfp.FMT_FP32
        pol.act_fmt = cfp.FMT_FP32
        pol.grad_fmt = cfp.FMT_FP32
        pol.master_mode = cfp.MASTER_FP32
        pol.use_kahan_norm = 1
    elif name == "BF16_Master_RNE":
        pol.embed_fmt = cfp.FMT_BF16_RNE
        pol.gdn_fmt = cfp.FMT_BF16_RNE
        pol.mla_fmt = cfp.FMT_BF16_RNE
        pol.mlp_fmt = cfp.FMT_BF16_RNE
        pol.act_fmt = cfp.FMT_BF16_RNE
        pol.grad_fmt = cfp.FMT_BF16_RNE
        pol.master_mode = cfp.MASTER_BF16_RNE
        pol.use_kahan_norm = 0
    elif name == "BF16_Master_Kahan":
        pol.embed_fmt = cfp.FMT_BF16_RNE
        pol.gdn_fmt = cfp.FMT_BF16_RNE
        pol.mla_fmt = cfp.FMT_BF16_RNE
        pol.mlp_fmt = cfp.FMT_BF16_RNE
        pol.act_fmt = cfp.FMT_BF16_RNE
        pol.grad_fmt = cfp.FMT_BF16_RNE
        pol.master_mode = cfp.MASTER_BF16_KAHAN
        pol.use_kahan_norm = 1
    elif name == "BF16_Master_PhiloxSR":
        pol.embed_fmt = cfp.FMT_BF16_SR
        pol.gdn_fmt = cfp.FMT_BF16_SR
        pol.mla_fmt = cfp.FMT_BF16_SR
        pol.mlp_fmt = cfp.FMT_BF16_SR
        pol.act_fmt = cfp.FMT_BF16_SR
        pol.grad_fmt = cfp.FMT_BF16_SR
        pol.master_mode = cfp.MASTER_BF16_SR
        pol.use_kahan_norm = 0
    elif name == "GraphAware_BCIR_G5":
        # G5 transfer: high-fanout / reconvergent nodes (embed, recurrent GDN, MLA, norms) in FP32 + Kahan + AEDACI;
        # bulky MLP projections (~60% of layer weights) in BF16 with BF16-Kahan master!
        pol.embed_fmt = cfp.FMT_FP32
        pol.gdn_fmt = cfp.FMT_FP32
        pol.mla_fmt = cfp.FMT_FP32
        pol.mlp_fmt = cfp.FMT_BF16_RNE
        pol.act_fmt = cfp.FMT_BF16_RNE
        pol.grad_fmt = cfp.FMT_BF16_RNE
        pol.master_mode = cfp.MASTER_BF16_KAHAN
        pol.use_kahan_norm = 1
        pol.aedaci_guard = 1
    else:
        raise ValueError(f"Unknown policy: {name}")
    return pol


def _load_real_train_val_tokens() -> tuple[np.ndarray, np.ndarray, str]:
    try:
        tr = cfp.load_wikitext_bytes("train")
        va = cfp.load_wikitext_bytes("validation")
        return tr, va, "wikitext2_parquet"
    except Exception:
        raw, _ = load_gpt_data_corpus_bytes(max_bytes=1_500_000)
        u32 = raw.astype(np.uint32)
        split = int(0.85 * len(u32))
        return u32[:split], u32[split:], "modular_ai_gpt_data"


def run_one_shard(policy_name: str, seed: int, steps: int = 36, seq_len: int = 128, skip_existing: bool = False) -> Path:
    shard_path = SHARD_DIR / f"shard_{policy_name}_seed{seed}.json"
    if skip_existing and shard_path.exists():
        try:
            d = json.loads(shard_path.read_text(encoding="utf-8"))
            if (
                d.get("policy") == policy_name
                and int(d.get("seed", -1)) == seed
                and int(d.get("steps", -1)) == steps
                and int(d.get("seq_len", -1)) == seq_len
            ):
                print(
                    f"SHARD SKIP (exists): {policy_name:21s} seed={seed:3d} "
                    f"(steps={steps}, seq_len={seq_len}, val_CE={d['val_final']['val_ce']:.4f})",
                    flush=True,
                )
                return shard_path
        except Exception:
            pass
    train_toks, val_toks, corpus_src = _load_real_train_val_tokens()
    spec = _make_50m_spec(seed)
    pol = _make_policy(policy_name, seed)
    eval_pol = _make_policy("FP32_Ref", seed)  # Evaluate trained weights consistently in FP32!

    rng = np.random.default_rng(seed * 10007 + 19)
    max_start = len(train_toks) - seq_len - 2
    starts = rng.integers(0, max_start, size=steps)
    val_starts = [0, 512, 1024, 1536]

    def _eval_val(m: cfp.FpModel) -> Dict[str, float]:
        ces = []
        accs = []
        for vs in val_starts:
            tok = val_toks[vs : vs + seq_len]
            tgt = val_toks[vs + 1 : vs + seq_len + 1]
            rep, _, _ = m.eval_seq(tok, tgt, eval_pol, use_f64_ref=False)
            ces.append(float(rep["ce"]))
            accs.append(float(rep["accuracy"]))
        mean_ce = float(np.mean(ces))
        return {"val_ce": mean_ce, "val_ppl": math.exp(min(mean_ce, 20.0)), "val_acc": float(np.mean(accs))}

    with cfp.FpModel(spec, alloc_train_state=1, opt_mode=cfp.OPT_ADAFACTOR_BF16) as model:
        n_params = int(model.n_params)
        persist_mib = round(model.persistent_train_bytes / (1024.0 * 1024.0), 2)
        val_init = _eval_val(model)

        curve: List[Dict[str, Any]] = []
        cum_wall_s = 0.0
        cum_toks = 0
        val_checkpoints: Dict[str, Any] = {"step_0": {**val_init, "cum_wall_s": 0.0, "cum_tokens": 0}}
        base_lr = 1.5e-3
        min_lr = 1.5e-4

        t_all0 = time.perf_counter()
        for st in range(1, steps + 1):
            if st <= 4:
                lr = base_lr * (st / 4.0)
            else:
                prog = (st - 4) / max(1, steps - 4)
                lr = min_lr + 0.5 * (base_lr - min_lr) * (1.0 + math.cos(math.pi * prog))
            s0 = int(starts[st - 1])
            tok = train_toks[s0 : s0 + seq_len]
            tgt = train_toks[s0 + 1 : s0 + seq_len + 1]
            pol.step_index = st
            rep = model.train_step(tok, tgt, lr=lr, weight_decay=0.01, grad_clip=1.0, policy=pol)
            cum_wall_s += float(rep["wall_ms"]) / 1000.0
            cum_toks += seq_len
            curve.append(
                {
                    "step": st,
                    "lr": round(lr, 7),
                    "loss": float(rep["loss"]),
                    "grad_norm": float(rep["grad_norm"]),
                    "wall_ms": float(rep["wall_ms"]),
                    "tok_per_s": float(rep["tok_per_s"]),
                    "cum_wall_s": round(cum_wall_s, 3),
                    "cum_tokens": cum_toks,
                    "n_nonfinite": int(rep["n_nonfinite"]),
                    "n_overflow_clip": int(rep["n_overflow_clip"]),
                    "n_aedaci_escalations": int(rep["n_aedaci_escalations"]),
                }
            )
            if st % 6 == 0:
                print(
                    f"  [{policy_name:21s} s={seed:3d}] step {st:2d}/{steps} loss={rep['loss']:.4f} "
                    f"tok/s={rep['tok_per_s']:.1f} wall={cum_wall_s:.1f}s",
                    flush=True,
                )
            if st in (steps // 3, (2 * steps) // 3, steps):
                vc = _eval_val(model)
                val_checkpoints[f"step_{st}"] = {
                    **vc,
                    "cum_wall_s": round(cum_wall_s, 3),
                    "cum_tokens": cum_toks,
                }
        total_wall_s = time.perf_counter() - t_all0

    out = {
        "policy": policy_name,
        "seed": seed,
        "corpus": corpus_src,
        "n_params": n_params,
        "persistent_train_mib": persist_mib,
        "steps": steps,
        "seq_len": seq_len,
        "total_tokens": cum_toks,
        "total_train_wall_s": round(cum_wall_s, 3),
        "total_wall_including_eval_s": round(total_wall_s, 3),
        "mean_tok_per_s": round(cum_toks / max(cum_wall_s, 1e-9), 3),
        "val_init": val_init,
        "val_final": val_checkpoints[f"step_{steps}"],
        "val_checkpoints": val_checkpoints,
        "final_train_loss": curve[-1]["loss"],
        "mean_last4_train_loss": float(np.mean([c["loss"] for c in curve[-4:]])),
        "total_nonfinite": sum(c["n_nonfinite"] for c in curve),
        "total_aedaci_escalations": sum(c["n_aedaci_escalations"] for c in curve),
        "curve": curve,
    }
    save_json(shard_path, out)
    print(
        f"SHARD DONE: {policy_name:21s} seed={seed:3d} | params={n_params/1e6:.2f}M | "
        f"val_CE: {val_init['val_ce']:.4f} -> {out['val_final']['val_ce']:.4f} "
        f"(PPL {out['val_final']['val_ppl']:.2f}) | {out['mean_tok_per_s']:.2f} tok/s | "
        f"train_wall={cum_wall_s:.1f}s",
        flush=True,
    )
    return shard_path


def merge_shards(expected_steps: int | None = None, expected_seq_len: int | None = None) -> None:
    shards: Dict[str, List[Dict[str, Any]]] = {p: [] for p in POLICIES}
    ref_cfg: Tuple[int, int, int, int] | None = None
    for p in POLICIES:
        for sd in SEEDS:
            sp = SHARD_DIR / f"shard_{p}_seed{sd}.json"
            if not sp.exists():
                raise FileNotFoundError(f"Missing shard: {sp}")
            rec = json.loads(sp.read_text(encoding="utf-8"))
            if rec.get("policy") != p or int(rec.get("seed", -1)) != sd:
                raise ValueError(f"Shard identity mismatch in {sp}: got ({rec.get('policy')}, {rec.get('seed')})")
            cfg = (int(rec["steps"]), int(rec["seq_len"]), int(rec["total_tokens"]), int(rec["n_params"]))
            if expected_steps is not None and cfg[0] != expected_steps:
                raise ValueError(f"Shard {sp} has steps={cfg[0]} != expected {expected_steps}")
            if expected_seq_len is not None and cfg[1] != expected_seq_len:
                raise ValueError(f"Shard {sp} has seq_len={cfg[1]} != expected {expected_seq_len}")
            if ref_cfg is None:
                ref_cfg = cfg
            elif cfg != ref_cfg:
                raise ValueError(
                    f"Incompatible shard config in {sp}: (steps, seq_len, total_tokens, n_params)={cfg} != {ref_cfg}"
                )
            shards[p].append(rec)

    # Equal-wall-time budget = minimum total_train_wall_s across all runs (so every policy is measured at exact same T_wall!)
    min_wall_s = min(r["total_train_wall_s"] for runs in shards.values() for r in runs)

    def _loss_at_wall_time(curve: List[Dict[str, Any]], target_s: float) -> Dict[str, Any]:
        best = curve[0]
        for pt in curve:
            if pt["cum_wall_s"] <= target_s:
                best = pt
            else:
                break
        return {"step": best["step"], "cum_tokens": best["cum_tokens"], "loss": best["loss"], "cum_wall_s": best["cum_wall_s"]}

    ref_by_seed = {r["seed"]: r for r in shards["FP32_Ref"]}
    summary: Dict[str, Any] = {}
    for p in POLICIES:
        runs = shards[p]
        val_ces = [r["val_final"]["val_ce"] for r in runs]
        val_ppls = [r["val_final"]["val_ppl"] for r in runs]
        val_accs = [r["val_final"]["val_acc"] for r in runs]
        tok_s = [r["mean_tok_per_s"] for r in runs]
        walls = [r["total_train_wall_s"] for r in runs]
        last4 = [r["mean_last4_train_loss"] for r in runs]
        paired_delta_ce = [r["val_final"]["val_ce"] - ref_by_seed[r["seed"]]["val_final"]["val_ce"] for r in runs]
        eq_wall_pts = [_loss_at_wall_time(r["curve"], min_wall_s) for r in runs]

        summary[p] = {
            "n_seeds": len(runs),
            "n_params": runs[0]["n_params"],
            "steps": runs[0]["steps"],
            "seq_len": runs[0]["seq_len"],
            "total_tokens_per_seed": runs[0]["total_tokens"],
            "val_ce_mean": float(np.mean(val_ces)),
            "val_ce_std": float(np.std(val_ces, ddof=1)),
            "val_ppl_mean": float(np.mean(val_ppls)),
            "val_acc_mean": float(np.mean(val_accs)),
            "mean_last4_train_loss": float(np.mean(last4)),
            "paired_delta_val_ce_vs_fp32_mean": float(np.mean(paired_delta_ce)),
            "paired_delta_val_ce_vs_fp32_std": float(np.std(paired_delta_ce, ddof=1)),
            "tok_per_s_mean": float(np.mean(tok_s)),
            "tok_per_s_std": float(np.std(tok_s, ddof=1)),
            "train_wall_s_mean": float(np.mean(walls)),
            "equal_wall_time_budget_s": round(min_wall_s, 2),
            "equal_wall_time_train_loss_mean": float(np.mean([pt["loss"] for pt in eq_wall_pts])),
            "equal_wall_time_steps_mean": float(np.mean([pt["step"] for pt in eq_wall_pts])),
            "total_nonfinite": sum(r["total_nonfinite"] for r in runs),
            "total_aedaci_escalations": sum(r["total_aedaci_escalations"] for r in runs),
            "per_seed": runs,
        }

    payload = {
        "stage": "stage4_50m_multiseed_precision_sweep",
        "host": get_host_provenance(),
        "model_spec": {
            "arch": "BCIR-Arch7d (GDN-2 + MLA + SwiGLU)",
            "d": 768,
            "layers": 8,
            "heads": 12,
            "ff": 1664,
            "mla_dc": 192,
            "n_params": summary["FP32_Ref"]["n_params"],
        },
        "equal_wall_time_budget_s": round(min_wall_s, 2),
        "policies": summary,
    }
    out_path = RESULTS_DIR / "stage4_50m_multiseed_precision_sweep.json"
    save_json(out_path, payload)
    print(f"\nStage 4 ({summary['FP32_Ref']['n_params'] / 1e6:.2f}M Multi-Seed Sweep) MERGED -> {out_path}")
    for p, d in summary.items():
        print(
            f"  {p:21s} | val_CE={d['val_ce_mean']:.4f}±{d['val_ce_std']:.4f} "
            f"(ΔFP32={d['paired_delta_val_ce_vs_fp32_mean']:+.4f}) | "
            f"PPL={d['val_ppl_mean']:.2f} | {d['tok_per_s_mean']:.2f} tok/s | "
            f"eq_wall({min_wall_s:.0f}s)_loss={d['equal_wall_time_train_loss_mean']:.4f} "
            f"@step {d['equal_wall_time_steps_mean']:.1f}"
        )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--policy", choices=POLICIES, default=None)
    ap.add_argument("--seed", type=int, choices=SEEDS, default=None)
    ap.add_argument("--steps", type=int, default=36)
    ap.add_argument("--seq-len", type=int, default=128)
    ap.add_argument("--skip-existing", action="store_true")
    ap.add_argument("--merge", action="store_true")
    args = ap.parse_args()

    if args.merge:
        merge_shards(expected_steps=args.steps, expected_seq_len=args.seq_len)
    elif args.policy is not None and args.seed is not None:
        run_one_shard(args.policy, args.seed, steps=args.steps, seq_len=args.seq_len, skip_existing=args.skip_existing)
    elif args.policy is not None:
        for sd in SEEDS:
            run_one_shard(args.policy, sd, steps=args.steps, seq_len=args.seq_len, skip_existing=args.skip_existing)
    elif args.seed is not None:
        for p in POLICIES:
            run_one_shard(p, args.seed, steps=args.steps, seq_len=args.seq_len, skip_existing=args.skip_existing)
    else:
        for p in POLICIES:
            for sd in SEEDS:
                run_one_shard(p, sd, steps=args.steps, seq_len=args.seq_len, skip_existing=args.skip_existing)
        merge_shards(expected_steps=args.steps, expected_seq_len=args.seq_len)


if __name__ == "__main__":
    main()
