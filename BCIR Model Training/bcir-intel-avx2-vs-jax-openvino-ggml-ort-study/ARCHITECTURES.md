# Model Architectures & Kernel Upgrades (Intel AVX2 v2 Study)

## 1. Tested Architectures

All models use `mup_v1` decoupled AdamW (`lr_mult = min(1.0, d_base / D)` on 2D layer matrices, `wd = 0` on 1D norms & MPK scalars), NeoX half-split RoPE (`base = 10000.0`), SwiGLU FFN, and pre-norm RMSNorm (`eps = 1e-5`).

| Architecture | Layer Mixers (6L `L1`/`PR869` or 4L `R0`) | `L1` `FF` / Params (`V=4096, D=256, untied`) | `PR869` `FF` / Params (`V=8192, D=384, untied`) | `R0` `FF` / Params (`V=512, D=128, tied`) | 4K KV/State (`L1`, FP32 / F16C) |
|---|---|---:|---:|---:|---:|
| **`B0_GQA`** | `6× GQA` (`H=4, HKV=2` / `H=8, HKV=2`) | `688` / `6,450,432` | `1024` / `16,809,984` | `304` / `797,824` | `24.00` / `12.00 MiB` |
| **`WG11_WedgeGQA`** | `[Wedge, GQA] × 3` | `640` / `6,474,048` | — | `304` / `810,560` | `12.00` / `6.00 MiB` |
| **`WG11_gNorm_t1`** | `[Wedge(gNorm_t1), GQA] × 3` | `640` / `6,474,816` | `944` / `16,743,264` | `304` / `810,816` | `12.00` / `6.00 MiB` |
| **`MWMG_Hybrid`** | `[MPK, Wedge, MPK, GQA, MPK, GQA]` | `624` / `6,466,816` | `944` / `16,766,592` | `304` / `808,976` | `2.10` / `1.10 MiB` |
| **`Triad_GW_UniSLM`** | `[GQA, MPK, Wedge] × 2` + UC-8b `F=156, gate=0.25` | `608` / `6,464,192` | `912` / `16,784,896` | — | `4.07` / `2.06 MiB` |

## 2. Diagnostic Discovery: Why `WG11_gNorm_t1` Still Spikes (`Plücker Collinearity Pole`)

`WG11_gNorm_t1` (`AMIX_WEDGE_GNORM_T1 = 5`) masked pre-gate `RMSNorm(g)` at `t = 0` to eliminate the unconditional `v[0] = 0 ⇒ g[0] = 0 ⇒ 1/sqrt(1e-5) = 316.2×` backward Jacobian pole observed on `WG11_gNorm` in PR #872.
- **L1 real-text result (120 steps):** `WG11_gNorm_t1` beat `B0_GQA` by **`-0.210 BPB`** (`dev = 2.8817` vs `3.0914`, matched by JAX at `2.8820`), **yet both BCIR (`max_gn = 680.17`) and JAX (`max_gn = 412.94`) still exhibited sharp spikes**.
- **R0 3-seed WSD result (2,600 steps):** `WG11_gNorm_t1` hit `97.8%–100.0%` on `ordered_T64` (`3/3` seeds), **yet suffered `max_gn = 59.5–113.1` (JAX `33.2`)** and stalled on `kv1` (`8.6%–17.2%`) and `passkey` (`8.4%–28.1%`) compared to PR #872's post-gate `WG11_oNorm` (`96.1% kv1`, `100.0% passkey`, `max_gn <= 8.7`).
- **Root cause (exact geometry):** For ANY `t >= 1` where consecutive tokens repeat (e.g. `tok[1] == tok[0]`), the exclusive prefix sum satisfies `v[1] = z[0] = z[1]`, so the Plücker bivector `raw[1] = z[1] ∧ v[1] = 0` identically, yielding `p = c = g = 0` directly into `RMSNorm(g, eps=1e-5)`! Post-gate `WG11_oNorm` (`RMSNorm(a·n1 + (1-a)·g)`) is provably pole-free because the non-zero residual stream `n1` bounds the denominator strictly away from zero.

## 3. BCIR Production Kernel Registry Additions (`runtime/c/bcir_asm_avx2.{h,c}`)

- **`KERN_16` v2 (`BCIR_ASM_KERN_FLASH_GQA_AVX2 = 16`):** Rewrote AVX2 Flash GQA Forward & Backward onto the `Br=6 × Bc=16` inline-ASM `asm_micro_6x16_acc` micro-kernel (`12` YMM accumulators, `45`-uop LSD, `2×` K-unrolled) with `j0`-outer L1d-pinned `dK/dV` tile accumulation, zero heap allocation, `x <= -60.0f` subnormal flush, and `0`-bit `1T == NT` determinism.
- **`KERN_18` (`BCIR_ASM_KERN_GQA_HM_FP32_DECODE = 18`):** New head-major `Bc=16` blocked FP32 GQA decode kernel using vectorized `bcir_exp256_neg` (eliminating `196,608` scalar `libm expf()` calls/token at `T=4096`), 4-row `V` AVX2+FMA accumulation, and disjoint KV-group 2T pool dispatch (`15.17×` microkernel speedup, `4.64×` end-to-end 4K decode speedup).
- **`KERN_8` v2 (`BCIR_ASM_KERN_GQA_HM_F16C_DECODE = 8`):** Upgraded to the identical `Bc=16` vectorized `bcir_exp256_neg` + 4-row F16C decode pipeline (`2.28×` microkernel speedup, `1.51×` end-to-end 4K decode speedup).
