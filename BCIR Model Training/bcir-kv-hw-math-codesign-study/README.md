# BCIR KV-Cache Hardware × Math Co-Design Study & Haswell-EP Macro-Assembly Registry (2026-12-25)

Complete reproducible experiment archive for the BCIR KV-cache hardware programming + mathematical modeling co-design study on the **2-core Intel Xeon Haswell-EP @ 2.30 GHz / 7.8 GiB RAM** host.

> **Data provenance:** Every number, ratio, parity residual, and table below is dynamically generated from [`results/*.json`](results/) by [`src/stage4_figures_readme_manifest.py`](src/stage4_figures_readme_manifest.py). Wall timings are labeled `[wall, indicative]`; model accuracies and exact UTF-8 BPB are `[measured]`; SHA-256 hashes, parameter counts, and `1T == 2T` 0-bit determinism checks are `[exact]`.

## 1. Hardware Envelope (`HAM-D0` on 2-Core Xeon Haswell-EP)

- **Peak FP32 FMA:** `71.53 GF/s` (1T) / **`145.36 GF/s`** (2T) `[wall, indicative]`
- **Peak 64-bit `POPCNT` (`HASHEVICT`):** `1.966 Gtok/s` (1T) / **`3.956 Gtok/s`** (2T) `[wall, indicative]`
- **2T Streaming Read BW:** L1d (`32 KiB`) `111.6 GB/s`, L2 (`256 KiB`) `131.2 GB/s`, L3 (`16 MiB`) `36.1 GB/s`, DRAM (`128 MiB`) **`21.92 GB/s`** → **2T Roofline Ridge = `6.63 FLOP/byte`**
- **Haswell vs Emerald Rapids Inversion:** Regular AVX2 writes beat NT stores at DRAM (`16.28` vs `12.97 GB/s`) and for KV appends `<= 4 KiB` (`2.0` vs `8.5 ns` at 64B).
- **TLB Cliff & MLP:** At `64 MiB`, `2 MiB THP` cuts random latency `-10.7%` (`125.7 → 112.2 ns`); 128 MiB DRAM MLP saturates at ~8 chains (`34.45 → 27.16 ns/load` 2M THP).

![Haswell HAM Envelope](figures/fig1_haswell_ham_dual_envelope.png)

## 2. Stage 0B/0C: 600M-Class KV Decode Kernel Matrix (`K5`, `T=65,536`) & `K2.1` AVX2 MPK

| Kernel (`H=24, H_kv=6, d_h=64, d_c=256, d_r=32`) | `T=64K` Latency (`µs/L`, 2T) | `T=64K` KV (`MiB/L`) | `24L` Time (`ms`) | FP64 `rel_L2` (`T=2048`) | Speedup vs `GQA_TokMaj_AVX2` |
|---|---:|---:|---:|---:|---:|
| `GQA_TokenMajor_Scalar_FP32` | `227868.3` | `192.00` | `5468.8` | `9.88e-07` | **`0.45×`** |
| `GQA_TokenMajor_AVX2_FP32` | `102499.4` | `192.00` | `2460.0` | `9.77e-07` | **`1.00×`** |
| `GQA_HeadMajor_AVX2_Online_FP32` | `18516.5` | `192.00` | `444.4` | `9.90e-07` | **`5.54×`** |
| `GQA_HeadMajor_F16C_FP16` | `14700.1` | `96.00` | `352.8` | `3.10e-04` | **`6.97×`** |
| `GQA_HeadMajor_Q8_AffineFold` | `14002.0` | `48.00` | `336.0` | `1.25e-02` | **`7.32×`** |
| `GQA_HeadMajor_Q4_FWHT_AffineFold` | `13243.8` | `24.00` | `317.9` | `2.08e-01` | **`7.74×`** |
| `MLA_Absorbed_NaiveLoop_F16C` | `83659.1` | `36.00` | `2007.8` | `8.95e-05` | **`1.23×`** |
| `MLA_Absorbed_L1Pinned_F16C` | `29827.8` | `36.00` | `715.9` | `8.95e-05` | **`3.44×`** |
| `MLA_Absorbed_L1Pinned_Q8_Affine` | `28844.2` | `20.00` | `692.3` | `3.51e-03` | **`3.55×`** |
| `MLA_Absorbed_L1Pinned_Q4_FWHT` | `28911.1` | `12.00` | `693.9` | `5.92e-02` | **`3.55×`** |
| `MTLA_s2_Absorbed_L1Pinned_F16C` | `15132.0` | `18.00` | `363.2` | N/A (sparse/strided) | **`6.77×`** |
| `MTLA_s2_Absorbed_L1Pinned_Q8` | `19232.0` | `10.00` | `461.6` | N/A (sparse/strided) | **`5.33×`** |
| `MTLA_s4_Absorbed_L1Pinned_Q8` | `14099.4` | `5.00` | `338.4` | N/A (sparse/strided) | **`7.27×`** |
| `Tiered_L2SinkWin_L3Popcnt_ColdQ8` | `2080.8` | `20.50` | `49.9` | N/A (sparse/strided) | **`49.26×`** |

- **Materialized MLA (`T=4096`)**: `165360.7 µs/L` vs L1d-pinned absorbed MLA `1979.2 µs/L` (**`83.5×` faster**!).
- **K2.1 AVX2 MPK (`T=256, H=4, d_h=64`, FP64 `rel_L2 <= 1.70e-7`):** `S=16`: `5.51 → 0.84 ms` (`6.55×`); `S=32`: `11.76 → 1.57 ms` (`7.49×`); `S=128`: `67.11 → 5.98 ms` (**`11.22×`**).

![600M KV Decode Matrix & MPK AVX2](figures/fig2_k5_600m_hw_math_kv_matrix.png)

## 3. Stage 1 Mandatory Verification Gate (`7/7` Architectures PASS `[exact]`)

| Architecture | Non-Emb Params | `ff` | Gradcheck Cosine | Max FD Abs | Prefill vs Cached Decode | `1T == 2T` Bit Diff (`B=2` Dense+Sparse) |
|---|---:|---:|---:|---:|---:|---:|
| `A1_GQA_B0` | `590,976` | `256` | `0.9999994` | `4.39e-05` | `5.07e-07` | **`0`** |
| `A2_GQA_WideHead` | `590,976` | `256` | `0.9999969` | `6.06e-05` | `6.56e-07` | **`0`** |
| `A3_MLA_Absorbed` | `595,328` | `224` | `0.9999983` | `7.92e-05` | `6.86e-07` | **`0`** |
| `A4_MTLA_s2` | `595,848` | `224` | `0.9999985` | `5.70e-05` | `7.30e-07` | **`0`** |
| `A5_PyramidMLA` | `595,328` | `224` | `0.9999951` | `4.85e-05` | `8.35e-07` | **`0`** |
| `A6_MPK32_WideGQA` | `583,436` | `224` | `0.9999959` | `4.94e-05` | `4.77e-07` | **`0`** |
| `A7_CoDesign_Hybrid` | `600,236` | `208` | `0.9999952` | `6.07e-05` | `4.47e-07` | **`0`** |

## 4. Stage 2A: R0 Synthetic Recall Across 7 Matched Architectures (`2.66M` Tok, `lr=5e-4`, `nan_inf=0` `[measured]`)

| Arm | Seeds | 4K F16 State (`KiB`) | 4K Decode (`tok/s`) | `kv1_T256` | `kv2_T256` | `kv4_T256` | `mqar8` | `ordered` | `passkey` | `kv1_T1024` (4×) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `A1_GQA_B0` | `101,202` | `4096.0` | `300.0 ± 13.2` | `71.88 ± 11.05` | `29.69 ± 5.52` | `15.62 ± 0.56` | `6.64 ± 1.39` | `99.23 ± 0.04` | `8.12 ± 2.21` | `43.75 ± 8.84` |
| `A2_GQA_WideHead` | `101` | `4096.0` | `373.5` | `84.38` | `34.38` | `14.06` | `8.40` | `99.29` | `14.06` | `18.75` |
| `A3_MLA_Absorbed` | `101` | `2304.0` | `275.2` | `84.38` | `39.06` | `13.28` | `4.69` | `8.08` | `9.69` | `87.50` |
| `A4_MTLA_s2` | `101` | `1152.0` | `498.9` | `37.50` | `16.41` | `7.03` | `2.73` | `27.89` | `9.69` | `12.50` |
| `A5_PyramidMLA` | `101,202` | `2304.0` | `253.1 ± 19.2` | `82.03 ± 5.53` | `28.12 ± 3.32` | `13.67 ± 2.21` | `5.56 ± 0.13` | `13.83 ± 7.11` | `11.88 ± 3.09` | `75.00 ± 26.52` |
| `A6_MPK32_WideGQA` | `101,202` | `2081.0` | `587.1 ± 46.5` | `82.81 ± 4.42` | `37.11 ± 1.65` | `16.21 ± 1.39` | `8.88 ± 0.97` | `99.97 ± 0.05` | `9.06 ± 1.33` | `3.12 ± 4.42` |
| `A7_CoDesign_Hybrid` | `101,202` | `1169.2` | `429.4 ± 122.1` | `82.03 ± 5.53` | `36.72 ± 3.31` | `15.43 ± 2.49` | `5.86 ± 1.10` | `18.29 ± 3.55` | `11.25 ± 0.00` | `68.75 ± 8.84` |

**K6 Pure-MQAR-8 Probe (`1.43M` pure-MQAR-8 tokens, seed 101):**
- `A1_GQA_B0`: `mqar8=8.20%`, `kv4=19.53%`, `value_swap=7.81%`, `loss=4.973`, `dec4K=298.6 tok/s`
- `A6_MPK32_WideGQA`: `mqar8=10.74%`, `kv4=21.88%`, `value_swap=9.38%`, `loss=4.782`, `dec4K=555.8 tok/s`

![R0 Recall Pareto](figures/fig3_r0_recall_vs_kv_state_pareto.png)

## 5. Stage 2B: L1 Real-Text BPE-4096 Language Modeling (`4.4M` Non-Emb, `614.4K` Tok, Exact UTF-8 BPB `[measured]`)

Frozen BPE-4096 corpus (`train=6,842,691` tok, `dev=686,786`, `test_bcir=114,335`, `test_gpt=1,514,805`, `bcir_docs=111`, `gpt_docs=57`). Every arm trained under the same seed consumes the **exact same** 614.4K token stream (`s101` and `s202` sample distinct slices of the 6.84M-token corpus, so cross-arm comparisons are reported strictly paired per seed).

### Table 5A: Paired Seed-101 Full 7-Arm Matrix

| Arm | Non-Emb | 4K F16 State (`MiB`) | 4K Decode (`tok/s`) | `dev` BPB | `test_bcir` BPB | `test_gpt` BPB | `4× Extrap` BPB | ΔDev vs `A1` | Train (`tok/s`) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `A1_GQA_B0` | `4,427,008` | `12.00` | `106.4` | `2.7862` | `2.9218` | `2.4125` | `2.7193` | `0.0000` | `1952` |
| `A2_GQA_WideHead` | `4,451,584` | `6.00` | `114.6` | `2.8206` | `2.9593` | `2.4476` | `2.7543` | `+0.0344` | `1882` |
| `A3_MLA_Absorbed` | `4,452,352` | `6.75` | `97.5` | `2.9619` | `3.0959` | `2.5979` | `2.8976` | `+0.1757` | `1581` |
| `A4_MTLA_s2` | `4,453,900` | `3.38` | `155.0` | `2.9573` | `3.1046` | `2.5898` | `2.9010` | `+0.1711` | `1531` |
| `A5_PyramidMLA` | `4,452,352` | `6.75` | `97.5` | `2.9158` | `3.0484` | `2.5549` | `2.8571` | `+0.1296` | `1590` |
| `A6_MPK32_WideGQA` | `4,405,732` | `3.10` | `169.4` | `2.8815` | `3.0211` | `2.4927` | `2.8148` | `+0.0953` | `1814` |
| `A7_CoDesign_Hybrid` | `4,438,552` | `3.44` | `149.2` | `2.8586` | `2.9923` | `2.4774` | `2.7975` | `+0.0724` | `1817` |

### Table 5B: Independent Paired Seed-202 Replication (Frontier Arms)

| Arm | 4K F16 State (`MiB`) | 4K Decode (`tok/s`) | `dev` BPB | `test_bcir` BPB | `test_gpt` BPB | `4× Extrap` BPB | ΔDev vs `A1` (s202) | Train (`tok/s`) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `A1_GQA_B0` | `12.00` | `102.8` | `2.9393` | `3.0766` | `2.5584` | `2.8836` | `0.0000` | `1929` |
| `A5_PyramidMLA` | `6.75` | `97.1` | `2.8508` | `2.9988` | `2.4644` | `2.7966` | `-0.0886` | `1595` |
| `A6_MPK32_WideGQA` | `3.10` | `170.8` | `2.8904` | `2.9967` | `2.4807` | `2.8347` | `-0.0489` | `1835` |
| `A7_CoDesign_Hybrid` | `3.44` | `152.9` | `2.8279` | `2.9324` | `2.4299` | `2.7667` | `-0.1115` | `1487` |

![L1 Real-Text BPB Pareto](figures/fig4_l1_real_lm_bpb_vs_state_pareto.png)

## 6. Stage 3: Exact Checkpoint-Loaded KV Quantization, K3a Budgets, TransMLA & 600M/1B Envelope

- **C11-vs-Python Parity (`L1_A1_GQA_B0`):** C11=`2.786210`, Py=`2.786207`, `|diff|=3.26e-06` → **`PASS`**
- **C11-vs-Python Parity (`L1_A3_MLA_Absorbed`):** C11=`2.961860`, Py=`2.961864`, `|diff|=3.85e-06` → **`PASS`**

### Exp 3C: Zero-Shot `TransMLA` (RoRoPE + BKV-PCA) vs `MHA2MLA` on Trained `L1_A1_GQA_B0`

| KV Reduction | Cached Dims | `MHA2MLA` Zero-Shot ΔBPB | `TransMLA` Zero-Shot ΔBPB | Error Reduction (`MHA2MLA / TransMLA`) |
|---:|---:|---:|---:|---:|
| `-37.5%` | `160` | `+0.03484` | **`+0.00790`** | **`4.41×`** |
| `-50.0%` | `128` | `+0.03551` | **`+0.00793`** | **`4.48×`** |
| `-62.5%` | `96` | `+0.03555` | **`+0.00847`** | **`4.20×`** |

![Stage 3 Post-Hoc KV & TransMLA](figures/fig5_stage3_posthoc_k3a_and_transmla.png)

![600M & 1B Haswell 7.8 GiB Envelope](figures/fig6_600m_1b_haswell_7p8gib_envelope.png)

## 7. BCIR Registry ID Schema for Intel Xeon Haswell-EP Macro-Assembly Programming

Live compiled kernel registry queried directly from BCIR `runtime/c/bcir_asm_avx2.h` / `runtime/c/bcir_asm_avx2.c` (`results/haswell_asm_registry_schema.json`, host CPUID mask `0x7` = `BCIR_ASM_CAP_AVX2_FMA | BCIR_ASM_CAP_F16C | BCIR_ASM_CAP_POPCNT`, `13` normative kernels):

| `bcir_asm_kernel_id` | Registry Name | Required `BCIR_ASM_CAP_*` | Host Ready | Live YMM | LSD Uops | Align (B) | L1d Target (B) | Parity / Determinism Contract |
|---:|---|---|:---:|---:|---:|---:|---:|---|
| `0` | `sgemm_6x16_kblock` | `AVX2_FMA (0x1)` | `YES` | `16` | `45` | `32` | `20480` | 0-ULP vs bcir_tensor_mm_kblock_pool; 0-bit 1T==NT |
| `1` | `sgemm_6x16_fused` | `AVX2_FMA (0x1)` | `YES` | `16` | `45` | `32` | `22528` | 0-ULP vs bcir_tensor_mm_fused_pool; 0-bit 1T==NT |
| `2` | `swiglu_v2` | `AVX2_FMA (0x1)` | `YES` | `14` | `0` | `32` | `4096` | 0-ULP vs bcir_tensor_silu_mul_v2_pool; 0-bit 1T==NT |
| `3` | `swiglu_fused_proj` | `AVX2_FMA (0x1)` | `YES` | `16` | `45` | `32` | `24576` | 0-ULP vs dual KBLOCK + silu_mul_v2; 0-bit 1T==NT |
| `4` | `rmsnorm_fp64` | `AVX2_FMA (0x1)` | `YES` | `10` | `0` | `32` | `4096` | FP64 sum-of-squares (Rule P3); 0-bit 1T==NT |
| `5` | `f16c_adamw_blk64` | `AVX2_FMA|F16C (0x3)` | `YES` | `14` | `0` | `64` | `8192` | 64-elem FP32 block scale, FLT_MIN floor; 0-bit 1T==NT |
| `6` | `fp32_gemv_4row` | `AVX2_FMA (0x1)` | `YES` | `12` | `24` | `64` | `8192` | rel_L2<1e-5 vs FP64; 64B chunks; 0-bit 1T==NT |
| `7` | `f16c_gemv_4row` | `AVX2_FMA|F16C (0x3)` | `YES` | `12` | `28` | `64` | `8192` | rel_L2<2e-3 vs FP64; 64B chunks; 0-bit 1T==NT |
| `8` | `gqa_hm_f16c_decode` | `AVX2_FMA|F16C (0x3)` | `YES` | `12` | `0` | `64` | `16384` | head-major group-shared F16C online softmax; 0-bit 1T==NT |
| `9` | `mla_l1pin_f16c_decode` | `AVX2_FMA|F16C (0x3)` | `YES` | `14` | `0` | `64` | `24576` | L1d-pinned loop-inverted absorbed MLA F16C; 0-bit 1T==NT |
| `10` | `mla_l1pin_q8_decode` | `AVX2_FMA|F16C (0x3)` | `YES` | `14` | `0` | `64` | `24576` | L1d-pinned absorbed MLA Q8 affine-folded (RAPID Eq.6); 0-bit 1T==NT |
| `11` | `mpk_kalman_step_f32` | `AVX2_FMA (0x1)` | `YES` | `10` | `0` | `32` | `16896` | FP64 belief/gain + AVX2 slot update (rel_L2<2e-6 vs FP64) |
| `12` | `hashevict_popcnt64` | `POPCNT (0x4)` | `YES` | `0` | `8` | `64` | `16384` | exact 0-diff 64-bit Hamming similarity vs portable SWAR |
