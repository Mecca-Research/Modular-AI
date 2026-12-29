# BCIR AVX2 v2 vs. Intel-Optimized Frameworks (JAX OpenXLA, OpenVINO 2026.5.1, llama.cpp/ggml v1.2.0, ONNX Runtime 1.32.0 C API, oneMKL 2026.0.3 & oneDNN 3.15.0)

- **Date:** 2026-12-28
- **Hardware:** 2-core Intel Xeon Haswell-EP @ `2.30 GHz` (`AVX2 + FMA3 + F16C + POPCNT + PCLMULQDQ`, `147.2 GFLOP/s` FP32 FMA 2T peak, `32 KiB` L1d / `256 KiB` L2 / `45 MiB` shared L3, `7.8 GiB` RAM, Ubuntu 24.04)
- **Policy:** PyTorch retired for this study (zero PyTorch imports or runtime dependencies). Every track compares BCIR against the fastest native Intel-optimized stack for its workload, with isolated single-model Peak RSS (captured immediately after the measured serving workload and prior to determinism validation allocations), exact cross-engine numerical parity, and `1T == 2T` bit-exactness checks.

## Executive Summary

Three new BCIR production kernel upgrades landed in `runtime/c/bcir_asm_avx2.{h,c}` (passing all 6 GCC 13 + Clang 23 native/ASan+UBSan/portable gates):
1. **`KERN_16` v2 (`bcir_asm_avx2_flash_gqa_fwd/bwd_pool`):** Upgraded from `Br=4` horizontal-sum loop to `Br=6 × Bc=16` inline-ASM `6×16` (`asm_micro_6x16_acc`, 12 YMM accumulators, 45-uop LSD) + `j0`-outer L1d-pinned `dK/dV` backward, zero heap, `0`-bit `1T == 2T`.
2. **`KERN_18` (`BCIR_ASM_KERN_GQA_HM_FP32_DECODE = 18`, `bcir_asm_avx2_gqa_headmajor_fp32_decode_pool`):** Head-major `Bc=16` blocked vectorized `bcir_exp256_neg` + 4-row `V` AVX2+FMA + 2T disjoint KV-group parallelism (`15.17×` faster microkernel vs PR #872 scalar FP32, `0`-bit `1T == 2T`).
3. **Upgraded `KERN_8` (`BCIR_ASM_KERN_GQA_HM_F16C_DECODE = 8`):** Same `Bc=16` vectorized `bcir_exp256_neg` + 4-row F16C decode (`2.28×` faster microkernel vs PR #872 `KERN_8`, `0`-bit `1T == 2T`).

### Headline Results Across All Three Tracks

| Track | Workload | BCIR AVX2 v2 | Strongest Intel External Baseline | BCIR Advantage | Verification / Caveat |
|---|---|---:|---:|---|---|
| **Track 3 (C/C++)** | `KERN_16` Flash GQA (`PR869 B8×T512`) | `45.61 / 97.76 / 143.37 ms` (Fwd/Bwd/Tot) | oneDNN `3.15` Graph SDPA `54.59 ms` Fwd; oneDNN Prim `241.13 ms` Tot; oneMKL `226.77 ms` Tot | **`1.20×` Fwd**, **`1.68×` vs oneDNN Tot**, **`1.58×` vs MKL Tot** | `0 B` heap vs `256 MiB` `O(T^2)`; `0/0/0/0` `1T==2T` diffs |
| **Track 3 (C/C++)** | `KERN_13` Softmax CE (`L1 2K×4K` / `P869 4K×8K`) | `7.78 ms` / `31.40 ms` | oneDNN `9.59 / 38.66 ms`; oneMKL VML `22.59 / 84.74 ms` | **`1.23×` vs oneDNN**, **`2.70×–2.90×` vs MKL VML** | `0`-bit `1T==2T`, `1e20` offset err = `0.00e+00` |
| **Track 3 (C/C++)** | `KERN_0` SGEMM (`L1_QKV_NT` / `L1_LMH_NT`) | `121.6 GF` (`82.6%` peak) / `110.3 GF` | oneMKL `2026.0.3` `130.3` / `130.8 GF`; oneDNN `124.3` / `116.5 GF` | `0.84×–0.93×` of MKL (**honest gap**), **`0` vs `29,828` `1T≠2T` diffs** | Proves MKL non-determinism on `L1_LMH_NT` |
| **Track 3 (C/C++)** | `KERN_17` Q15 Top-K (`16,384 × 64`) | `284.3 µs` (`2.00 MiB`) | oneMKL `cblas_sgemv` FP32 `219.8 µs` (`4.00 MiB`) | `0.77×` speed (**honest gap**), **`2×` less RAM + exact `int64`** | Exact tie-breaking without float drift |
| **Track 1A (Train)** | Non-recurrent (`B0_GQA`, `WG11_*`) | `2,111–2,277 tok/s` (`L1`), `989–1,007 tok/s` (`P869`) | JAX `0.12.2` XLA CPU `1,363–1,628` (`L1`), `528–632` (`P869`) | **`1.30×–1.91×` steady**, **`2.27×–3.10×` lower RSS**, `0.2s` vs `3.6–8.8s` compile | All 5/5 archs pass `5.6e-7–1.7e-6` parity |
| **Track 1A (Train)** | Recurrent (`MWMG_Hybrid`, `Triad_GW_UniSLM`) | `2,154–2,196 tok/s` (`L1`), `960–972 tok/s` (`P869`) | JAX `0.12.2` `lax.scan` FP64 `1,009–1,033` (`L1`), `499–521` (`P869`); FP32 `1,384–1,406` (`L1`), `576` (`P869`) | **`1.84×–2.13×` vs FP64 (`1.56×–1.69×` vs FP32!)**, **`2.82×–4.08×` lower RSS** | `P869 MWMG`: `1,235 MiB` vs JAX `4,005 MiB` |
| **Track 1B/1C (Train)** | L1 120-step real text & R0 2,600-step WSD | `113–115s` (`L1`), `225–232s` (`R0 WG11`), `98.8s` (`R0 MWMG`) | JAX `158–224s` (`L1`), `465.7s` (`R0 WG11`), `229.3s` (`R0 MWMG`) | **`1.40×–2.32×` e2e**, **`2.92×–6.11×` lower RSS** | Matched to `0.00004–0.0015 BPB`; exposes Plücker collinearity pole on `WG11_gNorm_t1` |
| **Track 2 (C/C++ 4K)** | `B0_GQA` FP32 4K decode (`ctx=0→4096`) | **`483.7 tok/s`** (`at4096 = 333.6`, `58.8 MiB RSS`) | `ggml v1.2.0` FP32 `376.8` (`117.3 MiB`); OpenVINO `2026.5` `StatefulSDPA` `211.7` (`126.3 MiB`); ORT `1.32` C API `125.5` (`174.9 MiB`) | **`1.28×` vs `ggml` (`2.00×` lower RSS)**, **`2.28×` vs OpenVINO SDPA**, **`3.85×` vs ORT**, **`3.75×` vs PR #872** | `100.0%` Top-1 64-step logit parity (`rel <= 2.25e-7`); ORT leads `T=64` TTFT (`7.58` vs `8.50 ms`) |
| **Track 2 (C/C++ 4K)** | `B0_GQA` F16C 4K decode (`ctx=0→4096`) | **`754.3 tok/s`** (`at4096 = 509.0`, `57.3 MiB RSS`) | `ggml v1.2.0` F16C `516.1` (`93.1 MiB`); OpenVINO `2026.5` `StatefulSDPA` `f16KV` `227.3` (`114.0 MiB`) | **`1.46×` vs `ggml` (`1.62×` lower RSS)**, **`3.32×` vs OpenVINO `f16KV`**, **`1.45×` vs PR #872** | `100.0%` Top-1 parity (`rel = 5.21e-5`); single-model RSS beats `ggml` (`57.3` vs `93.1 MiB`) |
| **Track 2 (C/C++ 4K)** | BCIR Custom Mixers (`MWMG_Hybrid` F16C) | **`1430.5 tok/s`** (`at4096 = 1173.3`, **`1.10 MiB` state**, `47.0 MiB RSS`) | `ggml v1.2.0` `B0_GQA` F16C `516.1 tok/s` (`12.00 MiB` KV, `93.1 MiB RSS`) | **`2.77×` faster**, **`10.9×` smaller KV/state** (`21.8×` vs FP32), **`1.98×` lower RSS** | Zero Python; `0`-bit `1T == 2T` |

## Figures

- `figures/fig1_track3_kernel_roofline.png` — Direct C/C++ microkernel roofline vs oneMKL `2026.0.3` & oneDNN `3.15.0`.
- `figures/fig2_track1a_bcir_vs_jax_speed_compile.png` — Track 1A speed, XLA cold-compile, and isolated Peak RSS (`L1` & `PR869`).
- `figures/fig3_track1bc_l1_r0_wg11_gnorm_t1_vs_jax.png` — Track 1B L1 Pareto parity & Track 1C R0 WSD / MWMG runs.
- `figures/fig4_track2_zero_python_4k_decode.png` — Track 2 zero-Python pure C/C++ 4K cached decode scaling & leaderboard.
- `figures/fig5_intel_scorecard_rss_determinism.png` — Systems RSS & head-to-head speedup/determinism scorecard.

## Directory Contents

- `ARCHITECTURES.md` — Full parameter counts, mixer topologies, kernel registry (`KERN_0..18`), and `WG11_gNorm_t1` collinearity analysis.
- `FULL_MODEL_RUNS.md` — Complete tabulated record of every parity check, microkernel benchmark, training run, and zero-Python 4K decode run.
- `src/` — All C, C++, and Python benchmark harnesses, ONNX/OpenVINO IR exporters, and figure generator.
- `results/` — All raw JSON outputs from Tracks 1, 2, and 3.
- `MANIFEST.json` — SHA-256 integrity manifest for every archived study file.
- `../checkpoints-2026-12/intel-avx2-vs-jax-2026-12-28/` — All 14 newly trained L1 (`8 × 25 MiB`) and R0 (`6 × 3.1 MiB`) `.amixckpt` checkpoints with `CHECKPOINTS_MANIFEST.json`.
