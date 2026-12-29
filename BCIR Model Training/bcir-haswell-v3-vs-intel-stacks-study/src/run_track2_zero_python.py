#!/usr/bin/env python3
"""Track 2 v3 Orchestrator: Zero-Python Pure C/C++ L3-Resident 4K Cached Decode.

Runs each pure C/C++ engine binary in its own isolated process (zero Python
dispatch or interpreter RSS contamination) on the EXACT trained L1 checkpoints:
  - BCIR C11 v3 (stream-packing 2 MiB THP arena, fused QKV/SwiGLU/ResAdd,
    lock-free Dekker spin-barrier, KERN_8/18 v3 exp2, KERN_19 Q8_0):
      * B0_GQA: f32, f16_kv32, f16, q8_kv32, q8_kv16 (+ THP/Pinning ablations!)
      * MWMG_Hybrid: f32, f16, q8_kv16
      * Triad_GW_UniSLM: f32, f16, q8_kv16 (with exact UC-8b 156-D vocab features!)
      * WG11_gNorm_t1: f32, f16, q8_kv16
  - Same-session external C/C++ controls (B0_GQA, 2T):
      * ggml v1.2.0 C++ (FP32 & F16C)
      * OpenVINO 2026.5.1 C++ StatefulSDPA (FP32 KV & F16 KV)
      * ONNX Runtime 1.32.0 C API (FP32 MLAS)

Verifies 64-step autoregressive logit parity (rel_L2, max_abs, Top-1 match %)
AND real held-out text next-token CE/Perplexity delta (1,024 real tokens from
dev.bin across 4 x 256-tok windows) against BCIR C11 FP32 reference, and writes
results/track2_zero_python_4k_decode_v3.json.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import numpy as np

WORK = Path(__file__).resolve().parent.parent
V2_WORK = WORK.parent / "intel_avx2_bench_work"
BUILD = WORK / "build"
V2_BUILD = V2_WORK / "build"
DEPS = WORK / "deps"
RES = WORK / "results"

_PR872_MOD_AI = Path(
    "/home/antigravity/Mecca-Research/Modular-AI/BCIR Model Training/"
    "checkpoints-2026-12/avx2-mixer-unicode-slm-vs-pytorch-2026-12-27/l1"
)
_PR872_SCRATCH = Path(
    "/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/"
    "5124d9cd-2278-46fe-b98a-b6c13dc72259/scratch/avx2_mixer_vs_pytorch_work/checkpoints/l1"
)
PR872_CKPT_L1 = _PR872_MOD_AI if _PR872_MOD_AI.exists() else _PR872_SCRATCH
UC8B_FEATS = Path(
    "/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/"
    "5124d9cd-2278-46fe-b98a-b6c13dc72259/scratch/avx2_mixer_vs_pytorch_work/data/"
    "bpe4096_uc8b_f156.npy"
)
DEV_BIN = Path(
    "/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/"
    "5124d9cd-2278-46fe-b98a-b6c13dc72259/scratch/kv_study_work/data/corpus/dev.bin"
)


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

    b0_ckpt = PR872_CKPT_L1 / "L1_BCIR_B0_GQA_s101.amixckpt"
    mwmg_ckpt = PR872_CKPT_L1 / "L1_BCIR_MWMG_Hybrid_s101.amixckpt"
    triad_ckpt = PR872_CKPT_L1 / "L1_BCIR_Triad_GW_UniSLM_s101.amixckpt"
    wg11_t1_ckpt = V2_WORK / "checkpoints" / "l1" / "L1_BCIR_WG11_gNorm_t1_s101.amixckpt"
    wg11_onorm_ckpt = PR872_CKPT_L1 / "L1_BCIR_WG11_oNorm_s101.amixckpt"
    wg11_ckpt = wg11_t1_ckpt if wg11_t1_ckpt.exists() else wg11_onorm_ckpt
    wg11_name = "WG11_gNorm_t1" if wg11_t1_ckpt.exists() else "WG11_oNorm"

    weights_bin = BUILD / "b0_gqa_l1_weights.bin"
    onnx_path = BUILD / "b0_gqa_l1_decode_kv.onnx"
    ov_sdpa_xml = BUILD / "b0_gqa_l1_ov_sdpa.xml"

    ov_lib = f"{DEPS / 'openvino-2026.5.1/runtime/lib/intel64'}:{DEPS / 'openvino-2026.5.1/runtime/3rdparty/tbb/lib'}"
    ggml_lib = str(DEPS / "ggml-v1.2.0/build/src")
    ort_lib = str(DEPS / "onnxruntime-linux-x64-1.32.0/lib")

    bcir_v3_bin = BUILD / "bench_track2_bcir_v3_c"
    eval_arg = str(DEV_BIN) if DEV_BIN.exists() else "-"

    rows = []
    ref_logits = logits_dir / "bcir_v3_b0_f32.bin"
    ref_ppl = None

    # 1. BCIR C11 v3 B0_GQA across all 5 precision/KV modes
    for mode in ["f32", "f16_kv32", "f16", "q8_kv32", "q8_kv16"]:
        lg_out = logits_dir / f"bcir_v3_b0_{mode}.bin"
        jout = t2_dir / f"bcir_v3_B0_GQA_{mode}_2t.json"
        run_bin([str(bcir_v3_bin), str(b0_ckpt), mode, "2", "B0_GQA_v3", str(jout), str(lg_out), "-", eval_arg])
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

    # 1b. OS/Systems Ablation on B0_GQA (f16 & f16_kv32: no_thp, no_pin, no_thp_no_pin)
    ablations = []
    for mode in ["f16_kv32", "f16", "q8_kv16"]:
        for ab_tag, ab_env in [
            ("no_thp", {"BCIR_NO_THP": "1"}),
            ("no_pin", {"BCIR_NO_PIN": "1"}),
            ("no_thp_no_pin", {"BCIR_NO_THP": "1", "BCIR_NO_PIN": "1"}),
        ]:
            jout = t2_dir / f"ablation_B0_GQA_{mode}_{ab_tag}_2t.json"
            run_bin(
                [str(bcir_v3_bin), str(b0_ckpt), mode, "2", f"B0_GQA_{ab_tag}", str(jout), "-", "-", "-"],
                extra_env=ab_env,
            )
            rec = json.loads(jout.read_text())
            rec["arch"] = "B0_GQA"
            rec["ablation"] = ab_tag
            ablations.append(rec)

    # 2. Same-session external pure C/C++ baselines on B0_GQA (2T)
    for prec in ["f32", "f16"]:
        gg_lg = logits_dir / f"ggml_b0_{prec}.bin"
        gg_out = t2_dir / f"ggml_B0_GQA_{prec}_2t.json"
        run_bin(
            [str(V2_BUILD / "bench_track2_ggml_cpp"), str(weights_bin), prec, "2", str(gg_out), str(gg_lg)],
            extra_env={"LD_LIBRARY_PATH": ggml_lib},
        )
        gg_rec = json.loads(gg_out.read_text())
        gg_rec["arch"] = "B0_GQA"
        gg_rec["parity_vs_bcir_fp32"] = compare_logits(ref_logits, gg_lg)
        rows.append(gg_rec)

    for kv_flag, tag in [("kv_f32", "stateful_sdpa_f32"), ("kv_f16", "stateful_sdpa_f16kv")]:
        sdpa_lg = logits_dir / f"openvino_b0_{tag}.bin"
        sdpa_out = t2_dir / f"openvino_B0_GQA_{tag}_2t.json"
        run_bin(
            [str(V2_BUILD / "bench_track2_openvino_cpp"), str(ov_sdpa_xml), "2", str(sdpa_out), str(sdpa_lg), kv_flag],
            extra_env={"LD_LIBRARY_PATH": ov_lib},
        )
        sdpa_rec = json.loads(sdpa_out.read_text())
        sdpa_rec["arch"] = "B0_GQA"
        sdpa_rec["parity_vs_bcir_fp32"] = compare_logits(ref_logits, sdpa_lg)
        rows.append(sdpa_rec)

    ort_lg = logits_dir / "ort_b0_f32.bin"
    ort_out = t2_dir / "ort_B0_GQA_f32_2t.json"
    run_bin(
        [str(V2_BUILD / "bench_track2_ort_c"), str(onnx_path), "2", str(ort_out), str(ort_lg)],
        extra_env={"LD_LIBRARY_PATH": ort_lib},
    )
    ort_rec = json.loads(ort_out.read_text())
    ort_rec["arch"] = "B0_GQA"
    ort_rec["parity_vs_bcir_fp32"] = compare_logits(ref_logits, ort_lg)
    rows.append(ort_rec)

    # 3. BCIR C11 v3 Custom Advanced Mixers (4K decode showcase: f32, f16, q8_kv16)
    adv_ckpts = [
        ("MWMG_Hybrid", mwmg_ckpt, "-"),
        ("Triad_GW_UniSLM", triad_ckpt, str(UC8B_FEATS)),
        (wg11_name, wg11_ckpt, "-"),
    ]
    for aname, cpath, fpath in adv_ckpts:
        if not cpath.exists():
            continue
        a_ref_ppl = None
        for mode in ["f32", "f16", "q8_kv16"]:
            jout = t2_dir / f"bcir_v3_{aname}_{mode}_2t.json"
            run_bin([str(bcir_v3_bin), str(cpath), mode, "2", f"{aname}_v3", str(jout), "-", fpath, eval_arg])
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

    summary_path = RES / "track2_zero_python_4k_decode_v3.json"
    summary_path.write_text(json.dumps({"rows": rows, "ablations": ablations}, indent=2) + "\n")
    print(f"\n=== TRACK 2 v3 ZERO-PYTHON 4K DECODE SUMMARY ({summary_path}) ===")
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
