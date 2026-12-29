# Model Architectures & Haswell-EP v3 Kernel Registry (`KERN_0..KERN_20`)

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

- **Lock-Free Dekker Spin-Barrier & vCPU Pinning (`runtime/c/bcir_tensor.{h,c}`):**
  - 128-byte double-cache-line padding (`BCIR_POOL_LINE = 128`) defeating Haswell L2 adjacent-line prefetch false sharing.
  - Lock-free `SEQ_CST` Dekker `waiters`/`main_waiting` spin-barrier (`BCIR_POOL_SPINS = 8192` normal, `256` under TSan): **`485.2 ns`** per 2T barrier dispatch, zero TSan warnings across `decoder_train_tsan.sh`.
  - `bcir_tensor_pool_pin()` pins caller to CPU 0 and workers across available CPUs, saving and restoring `orig_affinity` in `bcir_tensor_pool_stop()`.
- **2 MiB Transparent Huge Pages (`bcir_asm_thp_advise`):**
  - Zero-heap `madvise(MADV_HUGEPAGE)` helper targeting Haswell's 32-entry 2 MiB L1 DTLB (64 MiB zero-page-walk coverage).
- **`KERN_16` v3 (`BCIR_ASM_KERN_FLASH_GQA_AVX2 = 16`):**
  - Degree-5 minimax base-2 `exp2` (`bcir_exp2_256_neg`, `c0 = 1.0f` exact, `1.60 ULP` max rel err on `[-86.5, 0]`, `-86.5f` subnormal flush), pre-scaled `Q * scale * LOG2E`, lazy `O_i` max-change rescaling, and zero-pack strided inline-ASM `asm_pv_6x16_strided` / `asm_ptv_6x16_strided` (zero Port 5 shuffles, zero `v_pack`/`p_t_pack`/`ds_t_pack` copies).
- **`KERN_8` v3 & `KERN_18` v3 (`BCIR_ASM_KERN_GQA_HM_{F16C,FP32}_DECODE`):**
  - Base-2 `exp2`, pre-scaled `q_sc`, 4-head batched dot products (`kv_dot4_f32_avx2`), `_mm_prefetch` (`KERN_18 = 146.2 µs` = `16.02×` vs scalar FP32).
- **`KERN_19` (`BCIR_ASM_KERN_Q8_GEMV_4ROW = 19`):**
  - Symmetric block-32 `int8_t [-127, 127]` `Q8_0` weights + dynamic block-32 activation quantization using AVX2 `abs(x)` + `sign(w, x)` + `vpmaddubsw` + `vpmaddwd` (zero saturation, `0-bit 1T == 2T`), plus residual-accumulating GEMVs (`fp32/f16c/q8_gemv_add_pool`) and fused 8-wide AVX2 SwiGLU decode GEMVs (`fp32/f16c/q8_swiglu_gemv_pool`).
- **`KERN_20` (`BCIR_ASM_KERN_GEMM_PREPACK_EPILOGUE = 20`):**
  - Prepacked KBLOCK B-panel cache (`pack_b_kblock_pool`, `mm_kblock_prepacked_pool`), epilogue-fused residual-add (`mm_kblock_prepacked_res_add_pool`), prepacked fused SwiGLU dual-projection forward, single-pack fused QKV forward, and fused `dW + ||dW||_2^2` (`mm_kblock_dw_gnorm_pool`, `0-bit 1T == 2T` on both `C` and FP64 squared norm), with POOL-AFFINITY work-stealing task granularity.
