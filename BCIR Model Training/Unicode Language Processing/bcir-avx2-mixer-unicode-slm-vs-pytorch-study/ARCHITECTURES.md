# Model Architectures — BCIR Haswell-EP AVX2 Advanced Mixers + Unicode/SLM vs PyTorch 2.16

All architectures execute bit-matched forward, exact analytical backward, `mup_v1` AdamW updates, and cached `B=1` decode across **both** the BCIR Haswell-EP AVX2+FMA+F16C C11 engine (`src/bcir_avx2_mixer_engine.c`, wiring production `runtime/c/bcir_asm_avx2.c` `KERN_0..KERN_17`) and the exact PyTorch 2.16 twin (`src/torch_adv_mixer.py`).

## 1. Track 1B / Track 2 — L1 Real-Text Architectures (`6L, D=256, H=4, dh=64, V=4096, untied`)

| Architecture | Layer Mix (`L0..L5`) | `kvheads` | `ff` | Total Params | `F_uni` | `4K F16 State` | `4K FP32 State` | Optimizer |
|---|---|---:|---:|---:|---:|---:|---:|---|
| `B0_GQA` | `GQA → GQA → GQA → GQA → GQA → GQA` | `2` | `688` | `6,450,432` | `0` (`g=0.0`) | `12.00 MiB` | `24.00 MiB` | Exact FP32/FP64 mup_v1 AdamW |
| `WG11_WedgeGQA` | `WEDGE → GQA → WEDGE → GQA → WEDGE → GQA` | `2` | `640` | `6,440,448` | `0` (`g=0.0`) | `6.00 MiB` | `12.00 MiB` | Exact FP32/FP64 mup_v1 AdamW |
| `MWMG_Hybrid` | `MPK → WEDGE → MPK → GQA → MPK → WEDGE` | `1` | `624` | `6,478,820` | `0` (`g=0.0`) | `1.09 MiB` | `2.10 MiB` | Exact FP32/FP64 mup_v1 AdamW |
| `Triad_GW_UniSLM` | `MPK → WEDGE → GQA → MPK → WEDGE → GQA` | `1` | `624` | `6,414,232` | `156` (`g=0.25`) | `2.06 MiB` | `4.06 MiB` | Exact FP32/FP64 mup_v1 AdamW |
| `Triad_GW_NoUni` | `MPK → WEDGE → GQA → MPK → WEDGE → GQA` | `1` | `640` | `6,448,024` | `0` (`g=0.0`) | `2.06 MiB` | `4.06 MiB` | Exact FP32/FP64 mup_v1 AdamW |
| `Triad_GW_F16C_Opt` | `MPK → WEDGE → GQA → MPK → WEDGE → GQA` | `1` | `624` | `6,414,232` | `156` (`g=0.25`) | `2.06 MiB` | `4.06 MiB` | KERN_5 F16C block-64 mup_v1 AdamW |

## 2. Track 1C — R0 Associative Recall Architectures (`4L, D=128, H=4, dh=32, V=512, tied`)

| Architecture | Layer Mix (`L0..L3`) | `kvheads` | `ff` | Total Params | `4K F16 State` | `4K FP32 State` |
|---|---|---:|---:|---:|---:|---:|
| `B0_GQA` | `GQA → GQA → GQA → GQA` | `2` | `352` | `803,968` | `4.000 MiB` | `8.000 MiB` |
| `WG11_WedgeGQA` | `WEDGE → GQA → WEDGE → GQA` | `2` | `304` | `800,640` | `2.000 MiB` | `4.000 MiB` |
| `MWMG_Hybrid` | `MPK → WEDGE → MPK → GQA` | `1` | `304` | `797,272` | `0.500 MiB` | `1.000 MiB` |
| `Triad_GW_R0` | `MPK → GQA → WEDGE → GQA` | `1` | `320` | `793,644` | `1.000 MiB` | `2.000 MiB` |
| `WG11_oNorm` | `WEDGE_ONORM → GQA → WEDGE_ONORM → GQA` | `2` | `304` | `800,896` | `1.000 MiB` | `2.000 MiB` |
| `WG11_gNorm` | `WEDGE_GNORM → GQA → WEDGE_GNORM → GQA` | `2` | `304` | `800,896` | `1.000 MiB` | `2.000 MiB` |

## 3. Track 3B — SLM-7 Staged UC-8b Relational Transfer Architectures (`4L, D=128, H=4, HKV=1, ff=256`)

| Mode | Layer Mix (`L0..L3`) | Vocab `V` | Total Params | `F_uni` | Gate | Purpose |
|---|---|---:|---:|---:|---:|---|
| `UC8b_Staged_True` | `MPK → GQA → WEDGE → GQA` | `518` | `782,380` | `156` | `0.5` | True Unicode 17.0 UC-8b F=156 FeatureEmbedding with Stage-1 skeleton/UCA pre-alignment |
| `UC8b_Staged_Shuffled` | `MPK → GQA → WEDGE → GQA` | `518` | `782,380` | `156` | `0.5` | Row-permuted negative control (identical parameter & FLOP count, destroyed semantics) |
| `No_Unicode_Off` | `MPK → GQA → WEDGE → GQA` | `518` | `762,412` | `0` | `0.0` | Pure token embedding baseline (feat_dim=0) |

## 4. Haswell-EP Production Kernel Mapping (`KERN_0 .. KERN_17`)

- `KERN_0` (`bcir_asm_avx2_mm_fused_pool` / `mm_select_pool`): 6×16 inline-ASM AVX2+FMA SGEMM (`KC=256`, `63.4%` FP32 peak, `1.09×` MKL).
- `KERN_2/3` (`swiglu_bwd_pool`, `fused_swiglu_proj_fwd_pool`): L1d-hot dual-projection + 16-lane AVX2 SiLU/SwiGLU.
- `KERN_4` (`rmsnorm_fwd/bwd_pool`): FP64-accumulated AVX2 RMSNorm.
- `KERN_5` (`f16c_adamw_pool`): Block-64 F16C quantized AdamW (`-48.4%` optimizer RAM, `0.0000–0.0001 BPB` delta).
- `KERN_6/7/8`: FP32/F16C 4-row `B=1` GEMV and Head-Major F16C GQA decode (`267.7–687.6 tok/s` at `T=4096`).
- `KERN_13` (`ce_loss_pool`): Single-pass AVX2 `exp256` + FP64 row-sum softmax CE with masked-target support (`9.70×` faster than PyTorch).
- `KERN_14` (`mpk_scan_fwd/bwd_pool`): Full-Markov FP64 4-wide AVX2+FMA MPK forward & `C=32` chunked analytical backward (`11.19×` faster than PyTorch FP64, `0.000e+00` bit diff).
- `KERN_15` (`wedge_fwd/bwd_pool`): Exact Global Query-Aware Plücker Wedge (`BCIR_MIXER_WEDGE=7`) forward & reverse-prefix backward (`9.56×` faster than PyTorch).
- `KERN_16` (`flash_gqa_fwd/bwd_pool`): `Br=4` register-blocked AVX2+FMA FlashAttention-2 forward & backward (`0.93×–0.99×` PyTorch MKL/oneDNN SDPA, zero `O(T^2)` allocation).
- `KERN_17` (`q15_topk`): Widening-integer (`vpmuludq`) pre-masked Q15 squared-L2 top-k (`2.55×–2.85×` faster than PyTorch FP32, `0`-bit exact vs int64, `2×` less RAM).
