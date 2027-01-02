# Architectures & Kernel Registry — BCIR Haswell-EP v4 Study

## 1. Model Architectures Tested (Parameter-Matched per Suite)

| Architecture | Layer Mixer Schedule (L=6 for L1/PR869; L=4 for R0) | Key Features |
|---|---|---|
| `B0_GQA` | `GQA × L` | Standard Grouped-Query Attention (`H=4/HKV=2` on L1 & R0, `H=8/HKV=2` on PR869), RoPE, SwiGLU FFN, RMSNorm, `mup_v1` |
| `WG11_WedgeGQA` | `[Wedge, GQA] × (L/2)` | Global Query-Aware Plücker Wedge (`R=22`, `P=231` bivectors, `KERN_15`) alternating with causal GQA (`KERN_16` v4) |
| `WG11_gNorm_t1` | `[Wedge_gNorm_t1, GQA] × (L/2)` | Post-wedge RMSNorm (`gNorm`) + `t=0` zero-mask (`t1`) eliminating spherical pole spikes (`100.0%` R0 ordered copy across `3/3` seeds) |
| `MWMG_Hybrid` | `[MPK, Wedge, MPK, GQA, MPK, GQA]` (`L=6`) / `[MPK, Wedge, MPK, GQA]` (`L=4`) | Full-Markov FP64 Kalman-slot recurrence (`S=16`, `KERN_14` v4 Tropical bypass) + Plücker Wedge + GQA (`2.3 MiB` 4K state in `q8_kv8`) |
| `Triad_GW_UniSLM` | `[GQA, MPK, Wedge, GQA, MPK, Wedge]` (`L=6`) | Tri-mixer hybrid + UC-8b 156-D Unicode/SLM `FeatureEmbedding` (`feat_gate=0.25`, `2,133.4 tok/s` 4K mean decode in `q8_kv8`) |

## 2. Haswell-EP v4 Kernel Registry (`KERN_0 .. KERN_22`, 23 Entries)

| ID | Kernel Name | Haswell-EP v4 Upgrade / Contract |
|---:|---|---|
| `KERN_0` | `mm_kblock_pool` / `mm_select_pool` | `2×` K-unrolled disp8-biased (`ap+128`, `bp+128`) LSD-resident `6×16` microkernel (`45` uops) + 8-col AVX2 `asm_pack_a_block` |
| `KERN_8` | `gqa_headmajor_f16c_decode_pool` | Fused memory-source `vcvtph2ps` + Port-5-free magic-bias Estrin `exp2` + zero-weight `V` skip |
| `KERN_13` | `ce_loss_pool` / `ce_loss_sum_scaled_pool` | In-place safe (`target_val` captured before overwrite), `2×8` interleaved Estrin `exp2`, `(row - mx) * LOG2E` large-offset cancellation (`1.71×–1.84×` vs oneDNN) |
| `KERN_14` | `mpk_scan_fwd/bwd_pool` | Exact FP64 Tropical `(max,+)` `log(za)` bypass (`gap >= 42.0`) with full posterior-tail preservation down to FP64 underflow (`-750.0`) + zero-gain slot skips |
| `KERN_16` | `flash_gqa_fwd/bwd_pool` | Per-KV-head `K`-slab (`128 KiB`), descending `j0`, Higham rounding-certified FP64 4-corner Tropical `(max,+)` exact `0-bit` pruning (`<= -86.6`), L2-resident `24 KiB` Q/dO backward slabs, pre-`dO@V^T` zero-`P` skip, atomic telemetry |
| `KERN_17` | `q15_topk` | Exact `0-bit` monotonic partial-sum early-exit every 64 elements (`1.56×` vs MKL FP32 at `dim=256`, exact `int64`) |
| `KERN_18` | `gqa_headmajor_fp32_decode_pool` | Port-5-free magic-bias Estrin `exp2` + zero-weight `V` skip (`12.55×` vs scalar) |
| `KERN_19` | `q8_gemv_pool` / `q8_swiglu_gemv_pool` | Pre-computed `abs(x_q)` outside row loop + `2×` block unroll + software prefetch (`3.03×` vs FP32 on `4096×256` LMH) |
| `KERN_20` | `mm_kblock_prepacked_pool` + epilogues | `2×` K-unrolled LSD microkernel + N-split dispatch when `m < n` + M-split cap `ceil(m/96)` (`142.2 GFLOP/s` = `96.6%` peak!) |
| `KERN_21` | `gqa_headmajor_q8_decode_pool` (**NEW**) | Block-32 symmetric `Q8_0` head-major KV cache (`vpmaddubsw+vpmaddwd` `Q·K` + Port-1 `vpmovsxbd+vcvtdq2ps` `P·V`; `177.1 µs` vs `201.3 µs` F16C at `1.125 MiB` vs `2.00 MiB`/layer) |
| `KERN_22` | `lmh_ce_strip_pool` (**NEW**) | NDT-MEM L3-pinned chunked `LM_Head + in-place CE + dH + dW + ||dW||_2^2` (`6 MiB` vs `64–256 MiB` monolithic, `0/0/0/0` `1T==2T`) |

## 3. Systems & Memory-Hierarchy Upgrades

- **Pool Barrier (`runtime/c/bcir_tensor.c`):** Separated `p->pending` and `p->next` onto distinct `128 B` cache lines + guarded `lock xadd` (`372.5 ns` 2T lock-free barrier; all 11 `pool-affinity.json` fault anchors preserved).
- **Selective `<= 64 MiB` Hot-Band THP (`bcir_asm_thp_advise` + `bcir_asm_thp_nohuge`):** Covers Haswell's 32-entry `2 MiB` L1 DTLB (`64 MiB`) while marking cold saved-activation tapes `MADV_NOHUGEPAGE` (cutting `PR869` init `6.08 s → 0.56 s`).
- **1-Layer L3 Prepack Ring (`BCIR_PREPACK_MODE=2`):** Auto-engages when full prepack exceeds `32 MiB`, cutting `PR869` prepack cache from `+94 MiB` to `~8 MiB` while accelerating steady throughput (`+2.7%`).
