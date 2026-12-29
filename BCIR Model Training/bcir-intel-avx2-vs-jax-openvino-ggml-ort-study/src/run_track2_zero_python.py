#!/usr/bin/env python3
"""Track 2 Orchestrator: Zero-Python Pure C/C++ 4K Cached Decode Comparison.

Runs each pure C/C++ engine binary in its own isolated process (zero Python
dispatch or interpreter RSS contamination) on the EXACT trained L1 checkpoints:
  - BCIR C11 AVX2+FMA+F16C (B0_GQA FP32 & F16C, WG11_gNorm_t1 FP32 & F16C,
    MWMG_Hybrid FP32 & F16C, Triad_GW_UniSLM FP32 & F16C)
  - OpenVINO 2026.5.1 C++ Runtime (B0_GQA FP32, ov::pass::MakeStateful,
    INFERENCE_PRECISION_HINT=f32 forced)
  - llama.cpp / ggml v1.2.0 C++ (B0_GQA FP32 & F16C, AVX2+FMA+F16C FlashAttn)
  - ONNX Runtime 1.32.0 C API (B0_GQA FP32, CPUExecutionProvider MLAS AVX2/FMA)

Verifies 64-step autoregressive logit parity (rel_L2, max_abs, Top-1 match %)
across all B0_GQA engines against BCIR C11 FP32 reference, and writes
results/track2_zero_python_4k_decode.json.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np

WORK = Path(__file__).resolve().parent.parent
BUILD = WORK / "build"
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
    wg11_t1_ckpt = WORK / "checkpoints" / "l1" / "L1_BCIR_WG11_gNorm_t1_s101.amixckpt"
    wg11_onorm_ckpt = PR872_CKPT_L1 / "L1_BCIR_WG11_oNorm_s101.amixckpt"

    weights_bin = BUILD / "b0_gqa_l1_weights.bin"
    onnx_path = BUILD / "b0_gqa_l1_decode_kv.onnx"

    ov_lib = f"{DEPS / 'openvino-2026.5.1/runtime/lib/intel64'}:{DEPS / 'openvino-2026.5.1/runtime/3rdparty/tbb/lib'}"
    ggml_lib = str(DEPS / "ggml-v1.2.0/build/src")
    ort_lib = str(DEPS / "onnxruntime-linux-x64-1.32.0/lib")

    rows = []
    ref_logits = logits_dir / "bcir_b0_fp32.bin"

    # 1. BCIR C11 v2 B0_GQA (FP32 KERN_18 & F16C Bc=16 KERN_8, 2T)
    for prec, lg_out in [("f32", ref_logits), ("f16", logits_dir / "bcir_b0_f16.bin")]:
        jout = t2_dir / f"bcir_v2_B0_GQA_{prec}_2t.json"
        run_bin([str(BUILD / "bench_track2_bcir_c"), str(b0_ckpt), prec, "2", "B0_GQA_v2", str(jout), str(lg_out)])
        rec = json.loads(jout.read_text())
        rec["arch"] = "B0_GQA"
        rec["parity_vs_bcir_fp32"] = compare_logits(ref_logits, lg_out)
        rows.append(rec)

    # 1b. BCIR C11 PR #872 baseline B0_GQA (pre-KERN_18 scalar FP32 & pre-Bc=16 KERN_8, 2T)
    pr872_bin = BUILD / "bench_track2_bcir_pr872_c"
    if pr872_bin.exists():
        for prec in ["f32", "f16"]:
            lg_out = logits_dir / f"bcir_pr872_b0_{prec}.bin"
            jout = t2_dir / f"bcir_pr872_B0_GQA_{prec}_2t.json"
            run_bin([str(pr872_bin), str(b0_ckpt), prec, "2", "B0_GQA_pr872", str(jout), str(lg_out)])
            rec = json.loads(jout.read_text())
            rec["arch"] = "B0_GQA"
            rec["parity_vs_bcir_fp32"] = compare_logits(ref_logits, lg_out)
            rows.append(rec)

    # 2. OpenVINO 2026.5.1 C++ (B0_GQA: Raw ONNX MakeStateful + Native StatefulSDPA f32 KV & f16 KV, 2T)
    ov_lg = logits_dir / "openvino_b0_f32.bin"
    ov_out = t2_dir / "openvino_B0_GQA_f32_2t.json"
    run_bin(
        [str(BUILD / "bench_track2_openvino_cpp"), str(onnx_path), "2", str(ov_out), str(ov_lg)],
        extra_env={"LD_LIBRARY_PATH": ov_lib},
    )
    ov_rec = json.loads(ov_out.read_text())
    ov_rec["arch"] = "B0_GQA"
    ov_rec["parity_vs_bcir_fp32"] = compare_logits(ref_logits, ov_lg)
    rows.append(ov_rec)

    ov_sdpa_xml = BUILD / "b0_gqa_l1_ov_sdpa.xml"
    if not ov_sdpa_xml.exists():
        run_bin([sys.executable, str(Path(__file__).resolve().parent / "export_b0_gqa_ov_sdpa.py")])
    for kv_flag, tag in [("kv_f32", "stateful_sdpa_f32"), ("kv_f16", "stateful_sdpa_f16kv")]:
        sdpa_lg = logits_dir / f"openvino_b0_{tag}.bin"
        sdpa_out = t2_dir / f"openvino_B0_GQA_{tag}_2t.json"
        run_bin(
            [str(BUILD / "bench_track2_openvino_cpp"), str(ov_sdpa_xml), "2", str(sdpa_out), str(sdpa_lg), kv_flag],
            extra_env={"LD_LIBRARY_PATH": ov_lib},
        )
        sdpa_rec = json.loads(sdpa_out.read_text())
        sdpa_rec["arch"] = "B0_GQA"
        sdpa_rec["parity_vs_bcir_fp32"] = compare_logits(ref_logits, sdpa_lg)
        rows.append(sdpa_rec)

    # 3. ggml v1.2.0 C++ (B0_GQA FP32 & F16C, 2T)
    for prec in ["f32", "f16"]:
        gg_lg = logits_dir / f"ggml_b0_{prec}.bin"
        gg_out = t2_dir / f"ggml_B0_GQA_{prec}_2t.json"
        run_bin(
            [str(BUILD / "bench_track2_ggml_cpp"), str(weights_bin), prec, "2", str(gg_out), str(gg_lg)],
            extra_env={"LD_LIBRARY_PATH": ggml_lib},
        )
        gg_rec = json.loads(gg_out.read_text())
        gg_rec["arch"] = "B0_GQA"
        gg_rec["parity_vs_bcir_fp32"] = compare_logits(ref_logits, gg_lg)
        rows.append(gg_rec)

    # 4. ONNX Runtime 1.32.0 C API (B0_GQA FP32, 2T)
    ort_lg = logits_dir / "ort_b0_f32.bin"
    ort_out = t2_dir / "ort_B0_GQA_f32_2t.json"
    run_bin(
        [str(BUILD / "bench_track2_ort_c"), str(onnx_path), "2", str(ort_out), str(ort_lg)],
        extra_env={"LD_LIBRARY_PATH": ort_lib},
    )
    ort_rec = json.loads(ort_out.read_text())
    ort_rec["arch"] = "B0_GQA"
    ort_rec["parity_vs_bcir_fp32"] = compare_logits(ref_logits, ort_lg)
    rows.append(ort_rec)

    # 5. BCIR C11 Custom Advanced Mixers (4K decode showcase: MWMG_Hybrid, Triad_GW_UniSLM, WG11_gNorm_t1/oNorm)
    adv_ckpts = [
        ("MWMG_Hybrid", mwmg_ckpt, "-"),
        ("Triad_GW_UniSLM", triad_ckpt, str(UC8B_FEATS)),
        ("WG11_gNorm_t1" if wg11_t1_ckpt.exists() else "WG11_oNorm",
         wg11_t1_ckpt if wg11_t1_ckpt.exists() else wg11_onorm_ckpt, "-"),
    ]
    for aname, cpath, fpath in adv_ckpts:
        if not cpath.exists():
            continue
        for prec in ["f32", "f16"]:
            jout = t2_dir / f"bcir_{aname}_{prec}_2t.json"
            run_bin([str(BUILD / "bench_track2_bcir_c"), str(cpath), prec, "2", aname, str(jout), "-", fpath])
            rec = json.loads(jout.read_text())
            rec["arch"] = aname
            rows.append(rec)

    summary_path = RES / "track2_zero_python_4k_decode.json"
    summary_path.write_text(json.dumps({"rows": rows}, indent=2) + "\n")
    print(f"\n=== TRACK 2 ZERO-PYTHON 4K DECODE SUMMARY ({summary_path}) ===")
    for r in rows:
        par = r.get("parity_vs_bcir_fp32")
        pstr = f"rel={par['rel_l2']:.2e} top1={par['top1_match']*100:.1f}%" if par else "-"
        print(
            f"  {r['engine']:34s} | {r['arch']:15s} | TTFT64={r['ttft_64_ms']:6.2f}ms | "
            f"4K_mean={r['mean_4k_tok_s']:6.1f} tok/s (at4096={r['tok_s_at_ctx']['4096']:6.1f}) | "
            f"KV={r['kv_state_4k_mib']:5.2f}MiB RSS={r['peak_rss_mib']:5.1f}MiB | "
            f"1T==2T={r['bit_diffs_1t_2t_prompt64']:4d} | {pstr}"
        )


if __name__ == "__main__":
    main()
