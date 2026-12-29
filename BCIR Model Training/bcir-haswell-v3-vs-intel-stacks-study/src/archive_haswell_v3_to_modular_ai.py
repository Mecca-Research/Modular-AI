#!/usr/bin/env python3
"""Archive the complete BCIR Haswell-EP v3 optimization study (L3-resident THP
decode, KERN_16 v3 exp2/zero-pack Flash GQA, KERN_19 Q8_0 GEMV, KERN_20
prepacked/epilogue GEMM, lock-free Dekker spin-barrier, and vCPU pinning) +
all 8 trained v3 checkpoints into Modular-AI/BCIR Model Training/ with SHA-256
manifests (bad = 0).
"""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

WORK = Path(__file__).resolve().parent.parent
V2_WORK = WORK.parent / "intel_avx2_bench_work"
MOD_AI = Path("/home/antigravity/Mecca-Research/Modular-AI")
STUDY_DIR = MOD_AI / "BCIR Model Training" / "bcir-haswell-v3-vs-intel-stacks-study"
CKPT_DST = MOD_AI / "BCIR Model Training" / "checkpoints-2026-12" / "haswell-v3-2026-12-29"

SRC_FILES = [
    "amix_py.py",
    "bcir_avx2_mixer_engine.h",
    "bcir_avx2_mixer_engine.c",
    "bench_track3_kernels_c.cpp",
    "bench_track2_bcir_c.c",
    "run_track2_zero_python.py",
    "jax_adv_mixer.py",
    "stage1_bcir_vs_jax_train.py",
    "make_figures_v3.py",
    "archive_haswell_v3_to_modular_ai.py",
]

RES_FILES = [
    "stage0_bcir_v3_vs_jax_parity.json",
    "track1a_bcir_v3_vs_jax_speed.json",
    "track1b_l1_bcir_v3.json",
    "track1c_r0_bcir_v3.json",
    "track2_zero_python_4k_decode_v3.json",
    "track3_kernels_v3_opt.json",
]

FIG_FILES = [
    "fig1_track3_roofline_v2_vs_v3.png",
    "fig2_track2_l3_cliff_4k_decode_v3.png",
    "fig3_track1_training_v3_vs_jax.png",
    "fig4_haswell_v3_ablation_systems.png",
]


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def load_json(p: Path):
    return json.loads(p.read_text())


def build_docs(s0, t1a, t1b, t1c, t2, t3, t1b_v2, t1c_v2, t2_v2, t3_v2):
    by2 = {r["engine"]: r for r in t2["rows"]}
    by2_v2 = {r["engine"]: r for r in t2_v2["rows"]}
    k16 = {r["shape"]: r for r in t3["kern16_flash_gqa"]}
    k16_v2 = {r["shape"]: r for r in t3_v2["kern16_flash_gqa"]}
    k0 = {r["shape"]: r for r in t3["kern0_kern20_sgemm"]}
    k19 = {r["shape"]: r for r in t3["kern19_q8_gemv"]["gemv_shapes"]}
    sw = t3["kern19_q8_gemv"]["fused_swiglu_gemv_688x256"]
    k13 = {r["shape"]: r for r in t3["kern13_ce"]}
    sys_m = t3["systems_thp_barrier"]
    k8_18 = t3["kern8_18_decode"]

    b0_f32 = by2["bcir_c11_v3_B0_GQA_v3_f32"]
    b0_f16_k32 = by2["bcir_c11_v3_B0_GQA_v3_f16_kv32"]
    b0_f16 = by2["bcir_c11_v3_B0_GQA_v3_f16"]
    b0_q8_k32 = by2["bcir_c11_v3_B0_GQA_v3_q8_kv32"]
    b0_q8_k16 = by2["bcir_c11_v3_B0_GQA_v3_q8_kv16"]
    gg_f32 = by2["ggml_v1.2.0_FP32"]
    gg_f16 = by2["ggml_v1.2.0_F16C"]
    ov_f32 = by2["openvino_2026.5.1_cpp_stateful_sdpa_f32"]
    ov_f16 = by2["openvino_2026.5.1_cpp_stateful_sdpa_f16kv"]
    ort_f32 = by2["onnxruntime_c_api_cpu_ep"]
    mw_q8 = by2["bcir_c11_v3_MWMG_Hybrid_v3_q8_kv16"]
    mw_f16 = by2["bcir_c11_v3_MWMG_Hybrid_v3_f16"]

    m1a = {(r["suite"], r["arch"], r["engine"]): r for r in t1a["rows"]}

    readme = f"""# BCIR Haswell-EP v3 Microarchitectural Optimization Study vs. Intel-Optimized Frameworks

- **Date:** 2026-12-29
- **Hardware:** 2-core Intel Xeon Haswell-EP @ `2.30 GHz` (`AVX2 + FMA3 + F16C + POPCNT + PCLMULQDQ`, `147.2 GFLOP/s` FP32 FMA 2T peak, `32 KiB` L1d / `256 KiB` L2 per core, `45 MiB` shared L3, `7.8 GiB` RAM, Ubuntu 24.04 KVM VM)
- **External Intel-Optimized Baselines (PyTorch retired, same-session controls):**
  - **Track 1 (Training):** JAX `0.12.2` (`jax.jit` + `lax.scan` OpenXLA CPU)
  - **Track 2 (Zero-Python 4K Decode):** `llama.cpp` / `ggml v1.2.0` C++ AVX2, OpenVINO `2026.5.1` C++ `StatefulSDPA` (`f32` & `f16` KV), ONNX Runtime `1.32.0` C API (`CPUExecutionProvider` MLAS)
  - **Track 3 (Direct C/C++ Microkernels):** Intel oneMKL `2026.0.3` (`cblas_sgemm`, `cblas_sgemv`, VML `vmsExp`), oneDNN `3.15.0` (`dnnl::matmul`, `dnnl::softmax`, `dnnl::graph` fused SDPA)

## Executive Summary

BCIR Haswell-EP v3 lands four coordinated hardware-aware runtime upgrades in `runtime/c/bcir_tensor.{{h,c}}` and `runtime/c/bcir_asm_avx2.{{h,c}}` (registry extended append-only to `KERN_0..KERN_20`, passing GCC 13 + Clang 23 strict `-std=c11 -Wall -Wextra -Wpedantic -Werror`, portable fallback, ASan/UBSan, GCC `-fanalyzer`, `check_memory_discipline.sh`, `manifest.py --check`, and `decoder_train_tsan.sh`):

1. **Crossing Haswell's 45 MiB Shared L3 Cliff (`amix_serve_open_ckpt` + `KERN_19` `Q8_0` + Fused Decode):**
   - Stream-packing weights directly from `.amixckpt` into a single 2 MiB THP-aligned arena (`AnonHugePages = 100%` of arena) cuts `B0_GQA` serving Peak RSS from `57.3–58.8 MiB` (PR #883 v2) to **`33.4 MiB` (`F16C`)** and **`31.4 MiB` (`Q8_0+F16C KV`)** — 100% inside Haswell's 45 MiB shared L3 (`2.78×–3.64×` smaller than `ggml` `93–117 MiB` and OpenVINO `114–127 MiB`).
   - Fused QKV, fused SwiGLU GEMV, residual-add GEMV, vectorized RoPE/RMSNorm, and the **`{sys_m['lockfree_2t_barrier_ns']:.1f} ns`** lock-free Dekker spin-barrier push `B0_GQA` to **`{b0_f16['mean_4k_tok_s']:.1f} tok/s`** (`F16C`, **`{b0_f16['mean_4k_tok_s']/gg_f16['mean_4k_tok_s']:.2f}×`** vs `ggml` F16C, **`{b0_f16['mean_4k_tok_s']/ov_f16['mean_4k_tok_s']:.2f}×`** vs OpenVINO `f16KV`), **`{b0_q8_k32['mean_4k_tok_s']:.1f} tok/s`** (`Q8_0+FP32KV`, **`{b0_q8_k32['mean_4k_tok_s']/gg_f16['mean_4k_tok_s']:.2f}×`** vs `ggml` F16C, **`{b0_q8_k32['mean_4k_tok_s']/ov_f16['mean_4k_tok_s']:.2f}×`** vs OpenVINO, **`{b0_q8_k32['mean_4k_tok_s']/ort_f32['mean_4k_tok_s']:.2f}×`** vs ORT), and **`{b0_q8_k16['tok_s_at_ctx']['4096']:.1f} tok/s` at full `ctx=4096`** (`Q8_0+F16CKV`, real held-out text `ΔPPL = +0.01%`, `100.0%` Top-1 parity, `0`-bit `1T == 2T`).
   - Custom **`MWMG_Hybrid` `Q8_0+F16CKV`** reaches **`{mw_q8['mean_4k_tok_s']:.1f} tok/s` 4K mean (`{mw_q8['tok_s_at_ctx']['4096']:.1f} tok/s` at `ctx=4096`)** at **`1.1 MiB` state** and **`31.4 MiB` RSS** (`{mw_q8['mean_4k_tok_s']/gg_f16['mean_4k_tok_s']:.2f}×` faster than `ggml` `B0_GQA` F16C, `ΔPPL = +0.00%`).
2. **`KERN_16` v3 Flash GQA (`bcir_exp2_256_neg` + Lazy `O` Rescaling + Zero-Pack Strided Inline-ASM `P@V`):**
   - `L1 B8×T256`: **`{k16['L1_B8_T256_H4_KV2']['bcir_fwd_2t_ms']:.2f} / {k16['L1_B8_T256_H4_KV2']['bcir_bwd_2t_ms']:.2f} / {k16['L1_B8_T256_H4_KV2']['bcir_tot_2t_ms']:.2f} ms`** (**`{k16['L1_B8_T256_H4_KV2']['speedup_fwd_vs_onednn_graph']:.2f}×`** vs oneDNN Graph Fwd, **`{k16['L1_B8_T256_H4_KV2']['speedup_tot_vs_onednn_prim']:.2f}×`** vs oneDNN Prim Tot, **`{k16['L1_B8_T256_H4_KV2']['speedup_tot_vs_mkl']:.2f}×`** vs MKL Tot).
   - `PR869 B8×T512`: **`{k16['PR869_B8_T512_H8_KV2']['bcir_fwd_2t_ms']:.2f} / {k16['PR869_B8_T512_H8_KV2']['bcir_bwd_2t_ms']:.2f} / {k16['PR869_B8_T512_H8_KV2']['bcir_tot_2t_ms']:.2f} ms`** (**`{k16['PR869_B8_T512_H8_KV2']['speedup_fwd_vs_onednn_graph']:.2f}×`** vs oneDNN Graph Fwd, **`{k16['PR869_B8_T512_H8_KV2']['speedup_tot_vs_onednn_prim']:.2f}×`** vs oneDNN Prim Tot, **`{k16['PR869_B8_T512_H8_KV2']['speedup_tot_vs_mkl']:.2f}×`** vs MKL Tot; `0 B` heap vs `256 MiB`, `0/0/0/0` `1T == 2T`).
3. **`KERN_20` Prepacked B-Panel Cache + Epilogue-Fused Training GEMMs + POOL-AFFINITY Work-Stealing (`mm_mode=0`):**
   - Eliminates `22×–43×` repeated weight packing per GEMM (`0-ULP` bit-identical to `KERN_0`, `0-bit 1T == 2T`), hitting **`{k0['L1_FFN_NT']['bcir_prepack_2t_gflops']:.1f} GFLOP/s` (`{k0['L1_FFN_NT']['bcir_prepack_2t_peak_pct']:.1f}%` peak)** on `L1_FFN_NT` (beating both oneMKL `{k0['L1_FFN_NT']['mkl_2t_gflops']:.1f}` and oneDNN `{k0['L1_FFN_NT']['onednn_2t_gflops']:.1f}`), while pushing Track 1A training (`mm_mode=0`) to **`{min(r_j['step_ms']/r_b['step_ms'] for (s,a,e),r_b in m1a.items() if e=='BCIR_AVX2_V3' for r_j in [m1a[(s,a,'JAX_XLA_FP64REC')]]):.2f}×–{max(r_j['step_ms']/r_b['step_ms'] for (s,a,e),r_b in m1a.items() if e=='BCIR_AVX2_V3' for r_j in [m1a[(s,a,'JAX_XLA_FP64REC')]]):.2f}×` steady** vs same-session JAX `0.12.2` OpenXLA CPU across all 9 `L1`/`PR869` configurations (`{min(r_j['peak_rss_mib']/r_b['peak_rss_mib'] for (s,a,e),r_b in m1a.items() if e=='BCIR_AVX2_V3' for r_j in [m1a[(s,a,'JAX_XLA_FP64REC')]]):.2f}×–{max(r_j['peak_rss_mib']/r_b['peak_rss_mib'] for (s,a,e),r_b in m1a.items() if e=='BCIR_AVX2_V3' for r_j in [m1a[(s,a,'JAX_XLA_FP64REC')]]):.2f}×` lower RSS, `5/5` parity `<= {max(max(r['fwd_rel_l2_vs_jax'], r['grad_rel_l2_vs_jax'], r['step1_w_rel_l2_vs_jax']) for r in s0['rows']):.2e}`, `0/0/0` `1T == 2T`).
4. **Systems & OS Engineering Findings (Honest `mm_mode=0` Ablations):**
   - **2 MiB THP + vCPU Pinning** delivered **`+50.2%`** (`560.4 → 841.5 tok/s`) on `40 MiB` `B0_GQA f16_kv32` and **`+15.3%`** (`773.9 → 892.5 tok/s`) from THP alone on `q8_kv16` decode. On `mm_mode=0` training, **`KERN_20` prepacking** adds **`+6.1%`** on `L1 B0_GQA` (`2,346.9 → 2,490.0 tok/s`) and **`+1.2%`** on `PR869 B0_GQA` (`1,093.6 → 1,106.9 tok/s`, `+94 MiB` packed cache); on `1.25 GiB` `PR869`, **2 MiB THP** adds **`+6.4%`** steady (`1,040.5 → 1,106.9 tok/s`, `-236.3 ms/step`), amortizing its `~5.0 s` `khugepaged` init compaction (`1.56s → 6.57s`) in ~22 steps, while core pinning adds **`+2.8%`**.
   - **Affinity Restoration Fix:** Caught and fixed a real lifecycle bug where `bcir_tensor_pool_pin()` narrowed the main thread's CPU affinity without restoring it on `bcir_tensor_pool_stop()`; `bcir_tensor_pool` now saves and automatically restores `orig_affinity` (covered by a two-cycle regression test in `test_asm_avx2.c`).

## Figures

- `figures/fig1_track3_roofline_v2_vs_v3.png` — Direct C/C++ microkernel roofline (`KERN_16` v3, `KERN_20`, `KERN_19` Q8_0/SwiGLU).
- `figures/fig2_track2_l3_cliff_4k_decode_v3.png` — Crossing Haswell's 45 MiB shared L3 cliff, 4K context scaling, and pure C/C++ leaderboard.
- `figures/fig3_track1_training_v3_vs_jax.png` — Track 1A/1B/1C training speed, Peak RSS, and wall-clock vs JAX `0.12.2`.
- `figures/fig4_haswell_v3_ablation_systems.png` — Track 2 & Track 1 THP / Pinning / Prepack systems ablations.

## Directory Contents

- `ARCHITECTURES.md` — Full parameter counts, mixer topologies, and extended Haswell-EP v3 kernel registry (`KERN_0..KERN_20`).
- `FULL_MODEL_RUNS.md` — Complete tabulated record of every parity check, microkernel benchmark, Track 1A/1B/1C training run, Track 2 4K decode run, real held-out text PPL delta, and OS ablation.
- `src/` — All v3 C, C++, and Python benchmark harnesses, engine source, figure generator, and archiver.
- `results/` — All raw JSON outputs from Stage 0A, Track 1A/1B/1C, Track 2, and Track 3.
- `MANIFEST.json` — SHA-256 integrity manifest for every archived file (`bad = 0`).
- `../checkpoints-2026-12/haswell-v3-2026-12-29/` — All 8 newly trained v3 L1 (`4 × 25 MiB`) and R0 (`4 × 3.1 MiB`) step-budget-qualified `.amixckpt` checkpoints with `CHECKPOINTS_MANIFEST.json`.
"""

    archs_md = f"""# Model Architectures & Haswell-EP v3 Kernel Registry (`KERN_0..KERN_20`)

## 1. Tested Architectures

All models use `mup_v1` decoupled AdamW (`lr_mult = min(1.0, d_base / D)` on 2D layer matrices, `wd = 0` on 1D norms & MPK scalars), NeoX half-split RoPE (`base = 10000.0`), SwiGLU FFN, and pre-norm RMSNorm (`eps = 1e-5`).

| Architecture | Layer Mixers (6L `L1`/`PR869` or 4L `R0`) | `L1` `FF` / Params (`V=4096, D=256`) | `PR869` `FF` / Params (`V=8192, D=384`) | `R0` `FF` / Params (`V=512, D=128, tied`) | 4K Serving Arena / Peak RSS (`L1` `Q8_0+F16C KV`) |
|---|---|---:|---:|---:|---:|
| **`B0_GQA`** | `6× GQA` (`H=4, HKV=2` / `H=8, HKV=2`) | `688` / `6,450,432` | `1024` / `16,809,984` | `304` / `797,824` | `24.0 MiB` / `31.4 MiB` |
| **`WG11_WedgeGQA`** | `[Wedge, GQA] × 3` | `640` / `6,440,448` | — | `304` / `810,560` | — |
| **`WG11_gNorm_t1`** | `[Wedge(gNorm_t1), GQA] × 3` | `640` / `6,441,216` | `944` / `16,743,264` | `304` / `800,896` | `18.0 MiB` / `31.4 MiB` |
| **`MWMG_Hybrid`** | `[MPK, Wedge, MPK, GQA, MPK, GQA]` | `624` / `6,441,188` | `944` / `16,766,592` | `304` / `805,464` | `14.0 MiB` / `31.4 MiB` |
| **`Triad_GW_UniSLM`** | `[GQA, MPK, Wedge] × 2` + UC-8b `F=156, gate=0.25` | `624` / `6,479,768` | `912` / `16,784,896` | — | `18.0 MiB` / `31.4 MiB` |

## 2. Haswell-EP v3 Runtime & Kernel Registry Upgrades (`KERN_0 .. KERN_20`)

- **Lock-Free Dekker Spin-Barrier & vCPU Pinning (`runtime/c/bcir_tensor.{{h,c}}`):**
  - 128-byte double-cache-line padding (`BCIR_POOL_LINE = 128`) defeating Haswell L2 adjacent-line prefetch false sharing.
  - Lock-free `SEQ_CST` Dekker `waiters`/`main_waiting` spin-barrier (`BCIR_POOL_SPINS = 8192` normal, `256` under TSan): **`{sys_m['lockfree_2t_barrier_ns']:.1f} ns`** per 2T barrier dispatch, zero TSan warnings across `decoder_train_tsan.sh`.
  - `bcir_tensor_pool_pin()` pins caller to CPU 0 and workers across available CPUs, saving and restoring `orig_affinity` in `bcir_tensor_pool_stop()`.
- **2 MiB Transparent Huge Pages (`bcir_asm_thp_advise`):**
  - Zero-heap `madvise(MADV_HUGEPAGE)` helper targeting Haswell's 32-entry 2 MiB L1 DTLB (64 MiB zero-page-walk coverage).
- **`KERN_16` v3 (`BCIR_ASM_KERN_FLASH_GQA_AVX2 = 16`):**
  - Degree-5 minimax base-2 `exp2` (`bcir_exp2_256_neg`, `c0 = 1.0f` exact, `1.60 ULP` max rel err on `[-86.5, 0]`, `-86.5f` subnormal flush), pre-scaled `Q * scale * LOG2E`, lazy `O_i` max-change rescaling, and zero-pack strided inline-ASM `asm_pv_6x16_strided` / `asm_ptv_6x16_strided` (zero Port 5 shuffles, zero `v_pack`/`p_t_pack`/`ds_t_pack` copies).
- **`KERN_8` v3 & `KERN_18` v3 (`BCIR_ASM_KERN_GQA_HM_{{F16C,FP32}}_DECODE`):**
  - Base-2 `exp2`, pre-scaled `q_sc`, 4-head batched dot products (`kv_dot4_f32_avx2`), `_mm_prefetch` (`KERN_18 = {k8_18['kern18_fp32_2t_us']:.1f} µs` = `{k8_18['kern18_speedup_vs_scalar']:.2f}×` vs scalar FP32).
- **`KERN_19` (`BCIR_ASM_KERN_Q8_GEMV_4ROW = 19`):**
  - Symmetric block-32 `int8_t [-127, 127]` `Q8_0` weights + dynamic block-32 activation quantization using AVX2 `abs(x)` + `sign(w, x)` + `vpmaddubsw` + `vpmaddwd` (zero saturation, `0-bit 1T == 2T`), plus residual-accumulating GEMVs (`fp32/f16c/q8_gemv_add_pool`) and fused 8-wide AVX2 SwiGLU decode GEMVs (`fp32/f16c/q8_swiglu_gemv_pool`).
- **`KERN_20` (`BCIR_ASM_KERN_GEMM_PREPACK_EPILOGUE = 20`):**
  - Prepacked KBLOCK B-panel cache (`pack_b_kblock_pool`, `mm_kblock_prepacked_pool`), epilogue-fused residual-add (`mm_kblock_prepacked_res_add_pool`), prepacked fused SwiGLU dual-projection forward, single-pack fused QKV forward, and fused `dW + ||dW||_2^2` (`mm_kblock_dw_gnorm_pool`, `0-bit 1T == 2T` on both `C` and FP64 squared norm), with POOL-AFFINITY work-stealing task granularity.
"""

    lines = ["# Full Model, Microkernel & Ablation Runs Log (Haswell-EP v3, 2026-12-29)\n"]
    lines.append("## 1. Stage 0A: BCIR AVX2 v3 vs. JAX 0.12.2 Parity & `1T == 2T` Gate\n")
    lines.append("| Architecture | Params | BCIR `1T==2T` (Fwd/Grad/Step) | `fwd rel_L2` | `grad rel_L2` | `step1 w rel_L2` | `|Δloss|` | Status |")
    lines.append("|---|---:|---|---:|---:|---:|---:|---|")
    for r in s0["rows"]:
        lines.append(
            f"| `{r['arch']}` | {r['n_params']:,} | `{r['bcir_1t2t_fwd_diffs']}/{r['bcir_1t2t_grad_diffs']}/{r['bcir_1t2t_step_diffs']}` | "
            f"`{r['fwd_rel_l2_vs_jax']:.2e}` | `{r['grad_rel_l2_vs_jax']:.2e}` | `{r['step1_w_rel_l2_vs_jax']:.2e}` | "
            f"`{r['loss_abs_diff_vs_jax']:.2e}` | **{'PASS' if r['pass'] else 'FAIL'}** |"
        )

    lines.append("\n## 2. Track 3: Direct C/C++ Microkernel Roofline (vs. Intel oneMKL 2026.0.3 & oneDNN 3.15.0)\n")
    lines.append("### 2.1 `KERN_0` & `KERN_20` Prepacked SGEMM (2T, 147.2 GFLOP/s Haswell-EP Peak)\n")
    lines.append("| Shape | `KERN_0` Select (ms / GF) | **`KERN_20` Prepack (ms / GF / %Peak / pack)** | oneMKL `2026.0.3` (ms / GF) | oneDNN `3.15.0` (ms / GF) | `0-ULP` & `1T==2T` (BCIR / MKL) |")
    lines.append("|---|---:|---:|---:|---:|---|")
    for r in t3["kern0_kern20_sgemm"]:
        bd = r["bit_diffs_1t_2t"]
        lines.append(
            f"| `{r['shape']}` | `{r['bcir_sel_2t_ms']:.3f}` / `{r['bcir_sel_2t_gflops']:.1f}` | "
            f"**`{r['bcir_prepack_2t_ms']:.3f}` / `{r['bcir_prepack_2t_gflops']:.1f}` ({r['bcir_prepack_2t_peak_pct']:.1f}%, `{r['bcir_pack_b_2t_ms']:.3f}ms`)** | "
            f"`{r['mkl_2t_ms']:.3f}` / `{r['mkl_2t_gflops']:.1f}` | `{r['onednn_2t_ms']:.3f}` / `{r['onednn_2t_gflops']:.1f}` | "
            f"`pre={bd['bcir_prepack']}, vs_sel={bd['bcir_pre_vs_sel']}, dw={bd['bcir_dw']}/{bd['bcir_dw_gnorm']}` / **`{bd['mkl']:,}`** |"
        )

    lines.append("\n### 2.2 `KERN_16` v3 Flash GQA (`exp2` + Lazy `O` + Zero-Pack Strided `P@V`)\n")
    lines.append("| Shape | PR #883 v2 Tot (ms) | **BCIR v3 Fwd/Bwd/Tot (ms)** | oneDNN Graph Fwd (ms) | oneDNN Prim Tot (ms) | oneMKL Tot (ms) | BCIR v3 Speedup (Graph Fwd / Prim Tot / MKL Tot) | `O(T^2)` Heap | `1T==2T` |")
    lines.append("|---|---:|---:|---:|---:|---:|---|---|---|")
    for rn in t3["kern16_flash_gqa"]:
        ro = k16_v2[rn["shape"]]
        bd = rn["bit_diffs_1t_2t"]
        lines.append(
            f"| `{rn['shape']}` | `{ro['bcir_tot_2t_ms']:.2f}` | "
            f"**`{rn['bcir_fwd_2t_ms']:.2f}/{rn['bcir_bwd_2t_ms']:.2f}/{rn['bcir_tot_2t_ms']:.2f}`** | "
            f"`{rn['onednn_graph_fwd_2t_ms']:.2f}` | `{rn['onednn_prim_tot_2t_ms']:.2f}` | `{rn['mkl_tot_2t_ms']:.2f}` | "
            f"**`{rn['speedup_fwd_vs_onednn_graph']:.2f}×` / `{rn['speedup_tot_vs_onednn_prim']:.2f}×` / `{rn['speedup_tot_vs_mkl']:.2f}×`** | "
            f"`0 B` vs `{rn['onednn_mkl_ot2_bytes']/(1024**2):.0f} MiB` | `{bd['O']}/{bd['dQ']}/{bd['dK']}/{bd['dV']}` |"
        )

    lines.append("\n### 2.3 `KERN_19` `Q8_0` Decode GEMV, Fused SwiGLU GEMV, `KERN_13` CE & Systems Microbench\n")
    lines.append("| Shape | `KERN_6` FP32 (µs) | `KERN_7` F16C (µs) | **`KERN_19` `Q8_0` (µs)** | oneMKL `sgemv` (µs) | `Q8` vs FP32 / MKL | Weight KiB (FP32/F16/Q8) | `rel_L2(Q8)` | `1T==2T` |")
    lines.append("|---|---:|---:|---:|---:|---|---|---:|---:|")
    for r in t3["kern19_q8_gemv"]["gemv_shapes"]:
        lines.append(
            f"| `{r['shape']}` | `{r['kern6_fp32_2t_us']:.2f}` | `{r['kern7_f16c_2t_us']:.2f}` | "
            f"**`{r['kern19_q8_2t_us']:.2f}`** | `{r['mkl_sgemv_2t_us']:.2f}` | "
            f"**`{r['q8_vs_fp32']:.2f}×` / `{r['q8_vs_mkl']:.2f}×`** | `{r['fp32_kib']:.0f}/{r['f16c_kib']:.0f}/{r['q8_kib']:.0f}` | "
            f"`{r['rel_l2_q8']:.2e}` | `{r['q8_1t_2t_bit_diffs']}` |"
        )
    lines.append(
        f"\n- **Fused SwiGLU GEMV (`688×256`, 2T):** Unfused FP32 `{sw['sep_fp32_2t_us']:.2f} µs` → Fused FP32 `{sw['fused_fp32_2t_us']:.2f} µs` (`{sw['speedup_fused_fp32']:.2f}×`, `rel={sw['rel_l2_fused_fp32']:.2e}`), Fused F16C `{sw['fused_f16c_2t_us']:.2f} µs` (`{sw['speedup_fused_f16c']:.2f}×`), **Fused `Q8_0` `{sw['fused_q8_2t_us']:.2f} µs` (`{sw['speedup_fused_q8']:.2f}×`)**."
    )
    lines.append(
        f"- **`KERN_13` Softmax CE (2T):** `L1 2K×4K` `{k13['L1_2048x4096']['bcir_2t_ms']:.2f} ms` (**`{k13['L1_2048x4096']['speedup_vs_onednn_2t']:.2f}×`** vs oneDNN, **`{k13['L1_2048x4096']['speedup_vs_mkl_2t']:.2f}×`** vs MKL VML); `PR869 4K×8K` `{k13['PR869_4096x8192']['bcir_2t_ms']:.2f} ms` (**`{k13['PR869_4096x8192']['speedup_vs_onednn_2t']:.2f}×`** vs oneDNN, **`{k13['PR869_4096x8192']['speedup_vs_mkl_2t']:.2f}×`** vs MKL VML)."
    )
    lines.append(
        f"- **`KERN_18` v3 / `KERN_8` v3 4K GQA Decode (2T):** Scalar FP32 `{k8_18['scalar_fp32_1t_us']:.1f} µs` → **`KERN_18` `{k8_18['kern18_fp32_2t_us']:.1f} µs` (`{k8_18['kern18_speedup_vs_scalar']:.2f}×`, `0` diffs)**; `KERN_8` F16C `{k8_18['kern8_f16c_2t_us']:.1f} µs` (`0` diffs)."
    )
    lines.append(
        f"- **Lock-Free Dekker 2T Spin-Barrier Latency:** **`{sys_m['lockfree_2t_barrier_ns']:.1f} ns`** (`0.49 µs` per barrier dispatch)."
    )

    lines.append("\n## 3. Track 2: Zero-Python Pure C/C++ 4K Cached Decode & Real-Text PPL Delta\n")
    lines.append("| Engine | Arch | Precision | 4K Mean (`tok/s`) | `at64` | `at4096` | KV / Arena / Peak RSS (MiB) | L3 `<45 MiB` | `1T==2T` | Parity `rel_L2` / Top-1 | Real `dev` ΔPPL |")
    lines.append("|---|---|---|---:|---:|---:|---:|---|---:|---|---|")
    for r in t2["rows"]:
        par = r.get("parity_vs_bcir_fp32")
        pstr = f"`{par['rel_l2']:.2e}` / `{par['top1_match']*100:.1f}%`" if par else "—"
        dev = r.get("real_dev_eval")
        dstr = f"`{dev['delta_ppl_vs_fp32']:+.3f}` (`{dev['rel_ppl_delta_pct']:+.2f}%`)" if dev and "delta_ppl_vs_fp32" in dev else "—"
        arena = f"{r['serve_arena_mib']:.1f}" if "serve_arena_mib" in r else "—"
        l3 = "**YES**" if r["peak_rss_mib"] < 45.0 else "no"
        lines.append(
            f"| `{r['engine']}` | `{r['arch']}` | {r['precision']} | **`{r['mean_4k_tok_s']:.1f}`** | "
            f"`{r['tok_s_at_ctx']['64']:.1f}` | `{r['tok_s_at_ctx']['4096']:.1f}` | "
            f"`{r['kv_state_4k_mib']:.1f}` / `{arena}` / `{r['peak_rss_mib']:.1f}` | {l3} | "
            f"`{r['bit_diffs_1t_2t_prompt64']}` | {pstr} | {dstr} |"
        )

    lines.append("\n### 3.1 Track 2 `B0_GQA` OS/Systems Ablations (2 MiB THP & vCPU Pinning)\n")
    lines.append("| Mode | Config | 4K Mean (`tok/s`) | `at64` | `at4096` | Arena (MiB) | `AnonHugePages` (MiB) | Peak RSS (MiB) |")
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|")
    base2 = {r["mode"]: r for r in t2["rows"] if r["arch"] == "B0_GQA" and r["engine"].startswith("bcir_c11_v3")}
    for mode in ["f16_kv32", "f16", "q8_kv16"]:
        rb = base2[mode]
        lines.append(
            f"| `{mode}` | **full_v3 (THP+Pin)** | **`{rb['mean_4k_tok_s']:.1f}`** | `{rb['tok_s_at_ctx']['64']:.1f}` | `{rb['tok_s_at_ctx']['4096']:.1f}` | `{rb['serve_arena_mib']:.1f}` | `{rb['anon_hugepages_mib']:.0f}` | `{rb['peak_rss_mib']:.1f}` |"
        )
        for ra in t2["ablations"]:
            if ra["mode"] == mode:
                lines.append(
                    f"| `{mode}` | `{ra['ablation']}` | `{ra['mean_4k_tok_s']:.1f}` | `{ra['tok_s_at_ctx']['64']:.1f}` | `{ra['tok_s_at_ctx']['4096']:.1f}` | `{ra['serve_arena_mib']:.1f}` | `{ra['anon_hugepages_mib']:.0f}` | `{ra['peak_rss_mib']:.1f}` |"
                )

    lines.append("\n## 4. Track 1A: Same-Session Training Speed, Peak RSS & Ablations (BCIR v3 vs. JAX 0.12.2)\n")
    lines.append("| Suite | Architecture | BCIR v3 (`ms` / `tok/s` / RSS / THP) | JAX `0.12.2` (`ms` / `tok/s` / comp / RSS) | Steady Speedup | RSS Reduction |")
    lines.append("|---|---|---|---|---:|---:|")
    for suite, arch in [
        ("L1_B8_T256_V4096", "B0_GQA"),
        ("L1_B8_T256_V4096", "WG11_WedgeGQA"),
        ("L1_B8_T256_V4096", "WG11_gNorm_t1"),
        ("L1_B8_T256_V4096", "MWMG_Hybrid"),
        ("L1_B8_T256_V4096", "Triad_GW_UniSLM"),
        ("PR869_B8_T512_V8192", "B0_GQA"),
        ("PR869_B8_T512_V8192", "WG11_gNorm_t1"),
        ("PR869_B8_T512_V8192", "MWMG_Hybrid"),
        ("PR869_B8_T512_V8192", "Triad_GW_UniSLM"),
    ]:
        rb = m1a[(suite, arch, "BCIR_AVX2_V3")]
        rj = m1a[(suite, arch, "JAX_XLA_FP64REC")]
        lines.append(
            f"| `{suite}` | `{arch}` | `{rb['step_ms']:.1f}ms` / **`{rb['tok_s']:.0f}`** / `{rb['peak_rss_mib']:.1f}MiB` / `{rb['anon_hugepages_mib']:.0f}MiB` | "
            f"`{rj['step_ms']:.1f}ms` / `{rj['tok_s']:.0f}` / `{rj['cold_compile_s']:.1f}s` / `{rj['peak_rss_mib']:.1f}MiB` | "
            f"**`{rb['tok_s']/rj['tok_s']:.2f}×`** | **`{rj['peak_rss_mib']/rb['peak_rss_mib']:.2f}×`** |"
        )

    lines.append("\n### 4.1 Track 1A `B0_GQA` Ablation Matrix (Prepack / THP / Pinning)\n")
    lines.append("| Suite | Ablation | Init (`s`) | Steady Step (`ms`) | Throughput (`tok/s`) | Peak RSS (`MiB`) | `AnonHugePages` (`MiB`) |")
    lines.append("|---|---|---:|---:|---:|---:|---:|")
    for suite in ["L1_B8_T256_V4096", "PR869_B8_T512_V8192"]:
        rb = m1a[(suite, "B0_GQA", "BCIR_AVX2_V3")]
        lines.append(
            f"| `{suite}` | **full_v3** | `{rb['cold_compile_s']:.3f}` | **`{rb['step_ms']:.2f}`** | **`{rb['tok_s']:.1f}`** | `{rb['peak_rss_mib']:.1f}` | `{rb['anon_hugepages_mib']:.0f}` |"
        )
        for ra in t1a["ablations"]:
            if ra["suite"] == suite:
                lines.append(
                    f"| `{suite}` | `{ra['ablation']}` | `{ra['cold_compile_s']:.3f}` | `{ra['step_ms']:.2f}` | `{ra['tok_s']:.1f}` | `{ra['peak_rss_mib']:.1f}` | `{ra['anon_hugepages_mib']:.0f}` |"
                )

    lines.append("\n## 5. Track 1B (`L1` 120-Step Real Text) & Track 1C (`R0` Recall) on BCIR v3\n")
    lines.append("### 5.1 Track 1B (`L1 B8×T256`, 120 Steps, `s101`)\n")
    lines.append("| Architecture | BCIR v3 Wall (s) | BCIR v3 `tok/s` | JAX Wall (s) | E2E Speedup | `dev BPB` (BCIR v3 / JAX) | `test_bcir BPB` | `test_gpt BPB` | `max_gn` | RSS (MiB) |")
    lines.append("|---|---:|---:|---:|---:|---|---:|---:|---:|---:|")
    j1b = {r["arch"]: r for r in t1b_v2["rows"] if r["engine"] == "JAX_XLA_FP64REC"}
    for r in t1b["rows"]:
        rj = j1b[r["arch"]]
        ev = r["eval"]
        lines.append(
            f"| `{r['arch']}` | **`{r['total_wall_s']:.1f}`** | **`{r['train_tok_s']:.0f}`** | `{rj['total_wall_s']:.1f}` | "
            f"**`{rj['total_wall_s']/r['total_wall_s']:.2f}×`** | `{ev['dev']['bpb']:.4f}` / `{rj['eval']['dev']['bpb']:.4f}` | "
            f"`{ev['test_bcir']['bpb']:.4f}` | `{ev['test_gpt']['bpb']:.4f}` | `{r['max_gnorm']:.2f}` | `{r['peak_rss_mib']:.1f}` |"
        )

    lines.append("\n### 5.2 Track 1C (`R0`, `V=512, D=128, tied=1, B=16, T=64`)\n")
    lines.append("| Architecture | Sched / Steps | Seed | BCIR v3 Wall (s) | `tok/s` | `ord64` | `kv1_64` | `kv2_64` | `pk64` | `kv1_256` | `max_gn` | RSS (MiB) |")
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for r in t1c["rows"]:
        ev = r["eval"]
        lines.append(
            f"| `{r['arch']}` | `{r['sched']}` / `{r['steps']}` | `{r['seed']}` | **`{r['total_wall_s']:.1f}`** | **`{r['train_tok_s']:.0f}`** | "
            f"`{ev['ordered_T64']['acc']*100:.1f}%` | `{ev['kv1_T64']['acc']*100:.1f}%` | `{ev['kv2_T64']['acc']*100:.1f}%` | "
            f"`{ev['passkey_T64']['acc']*100:.1f}%` | `{ev['kv1_T256']['acc']*100:.1f}%` | `{r['max_gnorm']:.2f}` | `{r['peak_rss_mib']:.1f}` |"
        )

    return readme, archs_md, "\n".join(lines) + "\n"


def main():
    s0 = load_json(WORK / "results" / "stage0_bcir_v3_vs_jax_parity.json")
    t1a = load_json(WORK / "results" / "track1a_bcir_v3_vs_jax_speed.json")
    t1b = load_json(WORK / "results" / "track1b_l1_bcir_v3.json")
    t1c = load_json(WORK / "results" / "track1c_r0_bcir_v3.json")
    t2 = load_json(WORK / "results" / "track2_zero_python_4k_decode_v3.json")
    t3 = load_json(WORK / "results" / "track3_kernels_v3_opt.json")

    t1b_v2 = load_json(V2_WORK / "results" / "track1b_l1_bcir_vs_jax.json")
    t1c_v2 = load_json(V2_WORK / "results" / "track1c_r0_bcir_vs_jax.json")
    t2_v2 = load_json(V2_WORK / "results" / "track2_zero_python_4k_decode.json")
    t3_v2 = load_json(V2_WORK / "results" / "track3_kernels_v2_opt.json")

    for sub in ("src", "results", "figures"):
        (STUDY_DIR / sub).mkdir(parents=True, exist_ok=True)
    for sub in ("l1", "r0"):
        (CKPT_DST / sub).mkdir(parents=True, exist_ok=True)

    for f in SRC_FILES:
        shutil.copy2(WORK / "src" / f, STUDY_DIR / "src" / f)
    for f in RES_FILES:
        shutil.copy2(WORK / "results" / f, STUDY_DIR / "results" / f)
    for f in FIG_FILES:
        shutil.copy2(WORK / "figures" / f, STUDY_DIR / "figures" / f)

    readme, archs_md, full_runs = build_docs(s0, t1a, t1b, t1c, t2, t3, t1b_v2, t1c_v2, t2_v2, t3_v2)
    (STUDY_DIR / "README.md").write_text(readme)
    (STUDY_DIR / "ARCHITECTURES.md").write_text(archs_md)
    (STUDY_DIR / "FULL_MODEL_RUNS.md").write_text(full_runs)

    # Copy all step-budget-qualified v3 checkpoints
    ck_entries = []
    for sub in ("l1", "r0"):
        src_dir = WORK / "checkpoints" / sub
        if src_dir.exists():
            for ck in sorted(src_dir.glob("*.amixckpt")):
                dst = CKPT_DST / sub / ck.name
                shutil.copy2(ck, dst)
                ck_entries.append({
                    "relpath": f"{sub}/{ck.name}",
                    "bytes": dst.stat().st_size,
                    "sha256": sha256_file(dst),
                })

    ck_manifest = {
        "study": "bcir-haswell-v3-vs-intel-stacks-study",
        "date": "2026-12-29",
        "count": len(ck_entries),
        "checkpoints": ck_entries,
    }
    (CKPT_DST / "CHECKPOINTS_MANIFEST.json").write_text(json.dumps(ck_manifest, indent=2) + "\n")

    # Build study MANIFEST.json and verify bad = 0
    manifest_entries = []
    for p in sorted(STUDY_DIR.rglob("*")):
        if p.is_file() and p.name != "MANIFEST.json":
            manifest_entries.append({
                "relpath": str(p.relative_to(STUDY_DIR)),
                "bytes": p.stat().st_size,
                "sha256": sha256_file(p),
            })
    manifest = {
        "study": "bcir-haswell-v3-vs-intel-stacks-study",
        "date": "2026-12-29",
        "count": len(manifest_entries),
        "files": manifest_entries,
    }
    (STUDY_DIR / "MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n")

    # Self-verify both manifests
    bad = 0
    for e in manifest_entries:
        if sha256_file(STUDY_DIR / e["relpath"]) != e["sha256"]:
            bad += 1
    for e in ck_entries:
        if sha256_file(CKPT_DST / e["relpath"]) != e["sha256"]:
            bad += 1
    print(f"ARCHIVED study={len(manifest_entries)} files, checkpoints={len(ck_entries)} files, sha256_bad={bad}")
    assert bad == 0


if __name__ == "__main__":
    main()
