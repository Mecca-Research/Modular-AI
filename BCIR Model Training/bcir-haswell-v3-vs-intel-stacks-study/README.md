# BCIR Haswell-EP v3 Microarchitectural Optimization Study vs. Intel-Optimized Frameworks

- **Date:** 2026-12-29
- **Hardware:** 2-core Intel Xeon Haswell-EP @ `2.30 GHz` (`AVX2 + FMA3 + F16C + POPCNT + PCLMULQDQ`, `147.2 GFLOP/s` FP32 FMA 2T peak, `32 KiB` L1d / `256 KiB` L2 per core, `45 MiB` shared L3, `7.8 GiB` RAM, Ubuntu 24.04 KVM VM)
- **External Intel-Optimized Baselines (PyTorch retired, same-session controls):**
  - **Track 1 (Training):** JAX `0.12.2` (`jax.jit` + `lax.scan` OpenXLA CPU)
  - **Track 2 (Zero-Python 4K Decode):** `llama.cpp` / `ggml v1.2.0` C++ AVX2, OpenVINO `2026.5.1` C++ `StatefulSDPA` (`f32` & `f16` KV), ONNX Runtime `1.32.0` C API (`CPUExecutionProvider` MLAS)
  - **Track 3 (Direct C/C++ Microkernels):** Intel oneMKL `2026.0.3` (`cblas_sgemm`, `cblas_sgemv`, VML `vmsExp`), oneDNN `3.15.0` (`dnnl::matmul`, `dnnl::softmax`, `dnnl::graph` fused SDPA)

## Executive Summary

BCIR Haswell-EP v3 lands four coordinated hardware-aware runtime upgrades in `runtime/c/bcir_tensor.{h,c}` and `runtime/c/bcir_asm_avx2.{h,c}` (registry extended append-only to `KERN_0..KERN_20`, passing GCC 13 + Clang 23 strict `-std=c11 -Wall -Wextra -Wpedantic -Werror`, portable fallback, ASan/UBSan, GCC `-fanalyzer`, `check_memory_discipline.sh`, `manifest.py --check`, and `decoder_train_tsan.sh`):

1. **Crossing Haswell's 45 MiB Shared L3 Cliff (`amix_serve_open_ckpt` + `KERN_19` `Q8_0` + Fused Decode):**
   - Stream-packing weights directly from `.amixckpt` into a single 2 MiB THP-aligned arena (`AnonHugePages = 100%` of arena) cuts `B0_GQA` serving Peak RSS from `57.3–58.8 MiB` (PR #883 v2) to **`33.4 MiB` (`F16C`)** and **`31.4 MiB` (`Q8_0+F16C KV`)** — 100% inside Haswell's 45 MiB shared L3 (`2.78×–3.64×` smaller than `ggml` `93–117 MiB` and OpenVINO `114–127 MiB`).
   - Fused QKV, fused SwiGLU GEMV, residual-add GEMV, vectorized RoPE/RMSNorm, and the **`485.2 ns`** lock-free Dekker spin-barrier push `B0_GQA` to **`820.0 tok/s`** (`F16C`, **`2.17×`** vs `ggml` F16C, **`4.22×`** vs OpenVINO `f16KV`), **`968.1 tok/s`** (`Q8_0+FP32KV`, **`2.57×`** vs `ggml` F16C, **`4.98×`** vs OpenVINO, **`8.69×`** vs ORT), and **`595.6 tok/s` at full `ctx=4096`** (`Q8_0+F16CKV`, real held-out text `ΔPPL = +0.01%`, `100.0%` Top-1 parity, `0`-bit `1T == 2T`).
   - Custom **`MWMG_Hybrid` `Q8_0+F16CKV`** reaches **`1643.0 tok/s` 4K mean (`1471.9 tok/s` at `ctx=4096`)** at **`1.1 MiB` state** and **`31.4 MiB` RSS** (`4.35×` faster than `ggml` `B0_GQA` F16C, `ΔPPL = +0.00%`).
2. **`KERN_16` v3 Flash GQA (`bcir_exp2_256_neg` + Lazy `O` Rescaling + Zero-Pack Strided Inline-ASM `P@V`):**
   - `L1 B8×T256`: **`5.17 / 10.99 / 16.16 ms`** (**`1.32×`** vs oneDNN Graph Fwd, **`1.94×`** vs oneDNN Prim Tot, **`2.15×`** vs MKL Tot).
   - `PR869 B8×T512`: **`38.49 / 84.47 / 122.96 ms`** (**`1.55×`** vs oneDNN Graph Fwd, **`2.04×`** vs oneDNN Prim Tot, **`1.85×`** vs MKL Tot; `0 B` heap vs `256 MiB`, `0/0/0/0` `1T == 2T`).
3. **`KERN_20` Prepacked B-Panel Cache + Epilogue-Fused Training GEMMs + POOL-AFFINITY Work-Stealing (`mm_mode=0`):**
   - Eliminates `22×–43×` repeated weight packing per GEMM (`0-ULP` bit-identical to `KERN_0`, `0-bit 1T == 2T`), hitting **`121.8 GFLOP/s` (`82.7%` peak)** on `L1_FFN_NT` (beating both oneMKL `107.7` and oneDNN `113.6`), while pushing Track 1A training (`mm_mode=0`) to **`1.61×–2.49×` steady** vs same-session JAX `0.12.2` OpenXLA CPU across all 9 `L1`/`PR869` configurations (`1.91×–3.73×` lower RSS, `5/5` parity `<= 8.38e-07`, `0/0/0` `1T == 2T`).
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
