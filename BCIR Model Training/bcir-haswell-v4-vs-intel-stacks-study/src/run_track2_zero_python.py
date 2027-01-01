#!/usr/bin/env python3
"""Track 2 v4 Orchestrator: Zero-Python Pure C/C++ L3-Resident 4K Cached Decode.

ORT and OpenVINO are dropped per v4 sprint scope. Compares BCIR C11 v4
(selective 2 MiB THP arena, fused QKV/SwiGLU/ResAdd, lock-free barrier,
Port-5-free magic-bias Estrin exp2 KERN_8/18 v4, KERN_19 v4 Q8_0 GEMV, and
NEW KERN_21 Q8_0 KV-cache decode!) directly against same-session llama.cpp /
ggml v1.2.0 (FP32 & F16C) on the EXACT trained L1 v4 checkpoints:
  - B0_GQA: f32, f16_kv32, f16, q8_kv32, q8_kv16, q8_kv8 (KERN_21!)
  - ggml v1.2.0 C++ (B0_GQA, 2T): FP32 & F16C
  - Custom Advanced Mixers (4K decode showcase: f32, f16, q8_kv16, q8_kv8):
      * MWMG_Hybrid
      * Triad_GW_UniSLM (with exact UC-8b 156-D vocab features!)
      * WG11_gNorm_t1

Verifies 64-step autoregressive logit parity (rel_L2, max_abs, Top-1 match %)
AND real held-out text next-token CE/Perplexity delta (1,024 real tokens from
dev.bin across 4 x 256-tok windows) against BCIR C11 FP32 reference, and writes
results/track2_zero_python_4k_decode_v4.json.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import numpy as np

WORK = Path(__file__).resolve().parent.parent
BUILD = WORK / "build"
DEPS = WORK / "deps"
RES = WORK / "results"
_LOCAL_CKPT_L1 = WORK / "checkpoints" / "l1"
_ARCHIVED_CKPT_L1 = WORK.parent / "checkpoints-2027-01" / "haswell-v4-2027-01-01" / "l1"
CKPT_L1 = _LOCAL_CKPT_L1 if _LOCAL_CKPT_L1.exists() else _ARCHIVED_CKPT_L1

_DEFAULT_UC8B = Path(
    "/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/"
    "5124d9cd-2278-46fe-b98a-b6c13dc72259/scratch/avx2_mixer_vs_pytorch_work/data/"
    "bpe4096_uc8b_f156.npy"
)
_DEFAULT_DEV_BIN = Path(
    "/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/"
    "5124d9cd-2278-46fe-b98a-b6c13dc72259/scratch/kv_study_work/data/corpus/dev.bin"
)
UC8B_FEATS = Path(os.environ.get("BCIR_UC8B_FEATS", str(_DEFAULT_UC8B)))
DEV_BIN = Path(os.environ.get("BCIR_DEV_BIN", str(_DEFAULT_DEV_BIN)))


def run_bin(cmd: list[str], extra_env: dict[str, str] | None = None):
    env = os.environ.copy()
    env["OMP_NUM_THREADS"] = "2"
    if extra_env:
        env.update(extra_env)
    print(f"  $ {' '.join(cmd)}", flush=True)
    subprocess.run(cmd, env=env, check=True)


def compare_logits(ref_path: Path, test_path: Path, V: int = 4096) -> dict:
    ref = np.fromfile(ref_path, dtype=np.float32).reshape(-1, V)
    tst = np.fromfile(test_path, dtype=np.float32).reshape(-1, V)
    assert ref.shape == tst.shape, f"shape mismatch: {ref.shape} vs {tst.shape}"
    diff = tst.astype(np.float64) - ref.astype(np.float64)
    rel_l2 = float(np.linalg.norm(diff) / (np.linalg.norm(ref.astype(np.float64)) + 1e-12))
    max_abs = float(np.max(np.abs(diff)))
    top1 = float(np.mean(np.argmax(ref, axis=-1) == np.argmax(tst, axis=-1)))
    return {
        "n_steps": int(ref.shape[0]),
        "rel_l2": rel_l2,
        "max_abs": max_abs,
        "top1_match": top1,
    }


def main():
    t2_dir = RES / "track2_runs"
    t2_dir.mkdir(parents=True, exist_ok=True)
    logits_dir = BUILD / "track2_logits"
    logits_dir.mkdir(parents=True, exist_ok=True)

    b0_ckpt = CKPT_L1 / "L1_BCIR_v4_B0_GQA_st120_s101.amixckpt"
    mwmg_ckpt = CKPT_L1 / "L1_BCIR_v4_MWMG_Hybrid_st120_s101.amixckpt"
    triad_ckpt = CKPT_L1 / "L1_BCIR_v4_Triad_GW_UniSLM_st120_s101.amixckpt"
    wg11_ckpt = CKPT_L1 / "L1_BCIR_v4_WG11_gNorm_t1_st120_s101.amixckpt"

    weights_bin = BUILD / "b0_gqa_l1_v4_weights.bin"
    ggml_lib = str(DEPS / "ggml-v1.2.0/build/src")
    bcir_v4_bin = BUILD / "bench_track2_bcir_v4_c"
    ggml_v4_bin = BUILD / "bench_track2_ggml_v4"
    eval_arg = str(DEV_BIN) if DEV_BIN.exists() else "-"

    rows = []
    ref_logits = logits_dir / "bcir_v4_b0_f32.bin"
    ref_ppl = None

    # 1. BCIR C11 v4 B0_GQA across all 6 precision/KV modes (including NEW q8_kv8 KERN_21!)
    for mode in ["f32", "f16_kv32", "f16", "q8_kv32", "q8_kv16", "q8_kv8"]:
        lg_out = logits_dir / f"bcir_v4_b0_{mode}.bin"
        jout = t2_dir / f"bcir_v4_B0_GQA_{mode}_2t.json"
        run_bin([str(bcir_v4_bin), str(b0_ckpt), mode, "2", "B0_GQA_v4", str(jout), str(lg_out), "-", eval_arg])
        rec = json.loads(jout.read_text())
        rec["arch"] = "B0_GQA"
        rec["parity_vs_bcir_fp32"] = compare_logits(ref_logits, lg_out)
        if mode == "f32" and "real_dev_eval" in rec:
            ref_ppl = rec["real_dev_eval"]["ppl"]
        if ref_ppl is not None and "real_dev_eval" in rec:
            rec["real_dev_eval"]["delta_ppl_vs_fp32"] = round(rec["real_dev_eval"]["ppl"] - ref_ppl, 5)
            rec["real_dev_eval"]["rel_ppl_delta_pct"] = round(
                100.0 * (rec["real_dev_eval"]["ppl"] - ref_ppl) / ref_ppl, 4
            )
        rows.append(rec)

    # 2. Same-session external pure C++ llama.cpp / ggml v1.2.0 controls on exact same B0_GQA weights (2T)
    for prec in ["f32", "f16"]:
        gg_lg = logits_dir / f"ggml_b0_{prec}.bin"
        gg_out = t2_dir / f"ggml_B0_GQA_{prec}_2t.json"
        run_bin(
            [str(ggml_v4_bin), str(weights_bin), prec, "2", str(gg_out), str(gg_lg)],
            extra_env={"LD_LIBRARY_PATH": ggml_lib},
        )
        gg_rec = json.loads(gg_out.read_text())
        gg_rec["arch"] = "B0_GQA"
        gg_rec["parity_vs_bcir_fp32"] = compare_logits(ref_logits, gg_lg)
        rows.append(gg_rec)

    # 3. BCIR C11 v4 Custom Advanced Mixers (4K decode showcase: f32, f16, q8_kv16, q8_kv8)
    adv_ckpts = [
        ("MWMG_Hybrid", mwmg_ckpt, "-"),
        ("Triad_GW_UniSLM", triad_ckpt, str(UC8B_FEATS)),
        ("WG11_gNorm_t1", wg11_ckpt, "-"),
    ]
    for aname, cpath, fpath in adv_ckpts:
        if not cpath.exists():
            continue
        a_ref_ppl = None
        for mode in ["f32", "f16", "q8_kv16", "q8_kv8"]:
            jout = t2_dir / f"bcir_v4_{aname}_{mode}_2t.json"
            run_bin([str(bcir_v4_bin), str(cpath), mode, "2", f"{aname}_v4", str(jout), "-", fpath, eval_arg])
            rec = json.loads(jout.read_text())
            rec["arch"] = aname
            if mode == "f32" and "real_dev_eval" in rec:
                a_ref_ppl = rec["real_dev_eval"]["ppl"]
            if a_ref_ppl is not None and "real_dev_eval" in rec:
                rec["real_dev_eval"]["delta_ppl_vs_fp32"] = round(rec["real_dev_eval"]["ppl"] - a_ref_ppl, 5)
                rec["real_dev_eval"]["rel_ppl_delta_pct"] = round(
                    100.0 * (rec["real_dev_eval"]["ppl"] - a_ref_ppl) / a_ref_ppl, 4
                )
            rows.append(rec)

    summary_path = RES / "track2_zero_python_4k_decode_v4.json"
    summary_path.write_text(json.dumps({"rows": rows}, indent=2) + "\n")
    print(f"\n=== TRACK 2 v4 ZERO-PYTHON 4K DECODE SUMMARY ({summary_path}) ===")
    for r in rows:
        par = r.get("parity_vs_bcir_fp32")
        pstr = f"rel={par['rel_l2']:.2e} top1={par['top1_match']*100:.1f}%" if par else "-"
        dev = r.get("real_dev_eval")
        dstr = f"dPPL={dev.get('delta_ppl_vs_fp32', 0.0):+.3f}({dev.get('rel_ppl_delta_pct', 0.0):+.2f}%)" if dev else "-"
        print(
            f"  {r['engine']:38s} | {r['arch']:15s} | 4K_mean={r['mean_4k_tok_s']:7.1f} (at4096={r['tok_s_at_ctx']['4096']:6.1f}) | "
            f"KV={r['kv_state_4k_mib']:5.1f}MiB RSS={r['peak_rss_mib']:5.1f}MiB | 1T==2T={r['bit_diffs_1t_2t_prompt64']:2d} | {pstr} | {dstr}"
        )


if __name__ == "__main__":
    main()
