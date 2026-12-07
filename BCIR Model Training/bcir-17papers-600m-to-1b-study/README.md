# BCIR 17-Paper Architecture & Optimization Study (600M → 800M → 1.01B)

Complete, reproducible, native C11/C++23 + BCIR-kernel study evaluating **17 recent arXiv architecture, optimization, quantization, KV-cache, distillation, and inference-scaling papers** integrated with BCIR's native runtime (`runtime/c/bcir_arch_ops.c`, `bcir/kbcir/arch_ops.py`, StreamPack, ASN.1 UPER-13, `PCLMULQDQ` CRC-32, C++23 solvers, and 3-tier BCIR-HAM) on a **real 98.90 MiB (28.58M-token) 4-domain corpus** built from `Modular-AI/GPT Data` plus BCIR IR documentation/training texts.

All experiments were executed live on the constrained development host (**2 vCPU Intel Xeon Haswell-EP @ 2.30 GHz, AVX2/FMA/F16C/PCLMULQDQ, no AVX-512/AMX, L3 = 45 MiB, 7.77 GiB RAM, Ubuntu 24.04**) with zero fabricated metrics, bit-exact determinism verification, and Clang 23.1.6 ASan+LSan+UBSan sign-off.

---

## 1. Host Verification & 98.90 MiB Real Corpus (`results/stage0_corpus_and_verify.json`)

| Domain | Source | Docs | Cleaned Size | Train Tokens | Val Tokens | Bytes / Token |
|---|---|---:|---:|---:|---:|---:|
| `D0_bcir_ir_spec` | BCIR `docs/` + `training/` | 429 | 7.48 MiB | 2,394,104 | 48,065 | 3.213 |
| `D1_gpt_ai_math_systems` | `Modular-AI/GPT Data` (AI/Math/CS) | 58 | 24.55 MiB | 7,169,722 | 17,260 | 3.581 |
| `D2_gpt_science_strategy` | `Modular-AI/GPT Data` (Science/Strategy) | 135 | 56.88 MiB | 15,693,808 | 400,008 | 3.703 |
| `D3_gpt_narrative_dialogue` | `Modular-AI/GPT Data` (Narrative) | 17 | 9.98 MiB | 2,212,492 | 642,606 | 3.783 |
| **Total** | **4 Domains (`V = 8,192` BPE)** | **639** | **98.90 MiB** | **27,470,126** | **1,107,939** | **3.628** |

- **Native BCIR BPE (`bcir_bpe.c`)**: `4.48 MB/s` (`1.23M tok/s`), tokenizer SHA-256 `4a5afffa6f48f227...`.
- **ASN.1 UPER-13 Token Packing**: exact round-trip on 256-token chunks (`512 B → 416 B`, **`-18.75%`** storage), `PCLMULQDQ` hardware CRC-32 active (`hw_digest_mask = 0x4`, `crc32 = 0xdbe1041b`).
- **Verification Gates**: Clang 23.1.6 ASan+LSan+UBSan **`PASS` (0 errors, 0 leaks)**; central finite-difference AD cosine **`1.000000`** (`max_rel = 0.0022–0.0039`); `1T vs 2T` = **`0` bit diffs**; `Out-of-Core vs In-RAM AdaBF16+SGG` = **`0` bit diffs** on both `hybrid_coer_moe` and `linoss_aoe`.

---

## 2. Stage 1: Systematic 17-Paper Viability Screen & STAR Synthesis (`results/stage1_17paper_viability_and_star.json`)

Fourteen controlled `~13.8M`-parameter proxy ablations (24 steps @ `T = 128`, `3,072` tokens on the real 4-domain corpus) plus BCIR's native `HIGGS-DP` bit-width allocator and `STAR` evolutionary synthesis established which techniques to adopt, which to isolate in dedicated challengers, and how many full-scale models (**6 models: `M1..M6`**) to build.

![Stage 1 17-Paper Viability Matrix](figures/fig1_17paper_viability_matrix.png)

| Run | Mechanism Tested | Val CE@128 | Δ vs P0 | Tech CE (`D0+D1`) | Val CE@384 | Top-1 | Train tok/s | Mean Grad Norm | UPER-Q4 / HIGGS-4 / SVD+H4 KL |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| `P0_Baseline_GDN2_MLA` | Baseline GDN-2 + MLA + COER MoE | 7.6543 | +0.0000 | 7.5565 | 7.9249 | 5.08% | 215.9 | 7,940.8 | 0.01696 / 0.00123 / 0.00286 |
| `A1_Plus_LAuReL_r4` | LAuReL-RW+LR (`2411.07501`) | 7.5808 | **-0.0735** | 7.4714 | 7.8646 | 1.95% | 212.7 | 3,497.5 | 0.00077 / 0.00284 / 0.00100 |
| `A2_Plus_SSMax` | Scalable-Softmax (`2501.19399`) | 7.5295 | **-0.1248** | 7.3670 | **7.8364** | 5.86% | 219.0 | 1,639.7 | 0.00192 / 0.01417 / 0.00076 |
| `A3_Plus_MTA_2D_HeadMix` | Multi-Token Attention (`2504.00927`) | **7.4832** | **-0.1711** | **7.3003** | 7.8438 | **6.05%** | 213.0 | 1,618.1 | 0.00018 / 0.00035 / 0.00026 |
| `A4_LinOSS_IM_6L` | Pure LinOSS-IM (`2410.03943`) | 7.5348 | **-0.1195** | 7.4044 | 7.9336 | 5.08% | 226.5 | **5.6** | 0.00144 / 0.01461 / 0.02280 |
| `A5_LinOSS_IMEX_6L` | Pure LinOSS-IMEX (`2410.03943`) | 7.6257 | -0.0286 | 7.4906 | 7.9282 | 4.10% | 233.6 | 5.1 | 0.00131 / 0.01373 / 0.02191 |
| `A6_Hybrid_GDN2_LinOSS` | Hybrid GDN-2 + LinOSS-IM | 7.6274 | -0.0269 | 7.5253 | 7.9135 | 4.10% | 215.3 | 606.4 | 0.00134 / 0.00123 / 0.07897 |
| `A7_AoE_RouterFree` | Autonomy-of-Experts (`2501.13074`) | 7.6255 | -0.0288 | 7.5168 | 8.0208 | 4.88% | **254.4** | **5.4** | 0.00140 / 0.00273 / 0.00210 |
| `A8_Plus_LM2_MemBank` | LM2 16-Slot Memory (`2502.06049`) | 7.5627 | **-0.0916** | 7.4293 | 7.8581 | 2.15% | 213.5 | 3,724.4 | 0.00144 / 0.00070 / 0.08168 |
| `A9_Plus_MTP4` | Multi-Token Pred-4 (`2404.19737`) | 7.6060 | **-0.0483** | 7.4892 | 7.9053 | 3.71% | 169.7 | 6,125.4 | 0.00084 / 0.00081 / 0.00063 |
| `A10_Plus_SGG_K3_MDA` | Statistical Grad Grouping (`2506.01049`) | 7.6633 | +0.0090 | 7.5921 | 7.9497 | 3.91% | 192.4 | **687.5** | 0.00047 / 0.00109 / 0.00040 |
| `A11_SmolLM2_Curriculum` | SmolLM2 2-Stage Curr (`2502.02737`) | 7.6644 | +0.0101 | **7.5124** | 7.9704 | 2.73% | 220.8 | 1,028.6 | 0.28016 / 0.13237 / 0.41221 |
| `A12_Combined_BCIR_Next` | Combined BCIR-Next Stack | 7.6403 | -0.0140 | 7.4267 | 7.9154 | 4.49% | 156.7 | 1,099.2 | **0.02912 / 0.01132 / 0.00144** |
| `A13_Combined_AoE_LinOSS` | Combined AoE + LinOSS-IM (`MTP=3.67x`) | 7.7291 | +0.0748 | 7.4952 | 8.0441 | 3.12% | 177.1 | 6.9 | 0.00046 / 0.00083 / 0.00024 |

- **Nuanced Short-Horizon Trade-offs**: On 24 proxy steps, `SGG` cut mean gradient norm **11.6×** (`687.5` vs `7,940.8`) at zero memory overhead with a `+0.0090` CE trade-off, and `SmolLM2` improved technical `D0+D1` CE by `-0.0441` (`7.5124` vs `7.5565`) while trading off `D3` narrative (`+0.0101` macro). On trained `A12` weights, `HIGGS-4` cut KL `-61.1%` vs `UPER-Q4`, and `SVDQuant(r=16)+HIGGS-4` cut KL **`-95.0%`** (`0.02912 → 0.00144`).
- **STAR Synthesis & Model Count (`6` Full-Scale Models)**: BCIR's native `STAR` engine converged across `600M / 800M / 1B` on `hybrid_gdn2_linoss + mla_ssmax_mta + laurel_rw_lr + moe_coer + lm2 + mtp4 + l3_cold_q4_namm`, lowering each top genome to verified 979-byte BCIR StreamPacks (`0080da66d37e`, `327cb13168bf`, `1ab4ee5a4336`).

![STAR Pareto Frontiers and 6-Model Sizing](figures/fig2_star_pareto_and_model_sizing.png)

---

## 3. Stage 2: Live 600M → 800M → 1.01B Training, Accuracy, Soup-of-Experts, Minitron KD & WC-vs-SE (`results/stage2_600m_to_1b_training_accuracy.json`)

All six models were trained live inside the host `7.77 GiB` RAM budget using BF16-master routed experts, single-layer gradient slabs, and layer-streamed Out-of-Core `AdaBF16 + SGG` (`0` bit diffs vs in-RAM), with µP-scaled learning rates (`1.0e-3` @ `600M`, `8.5e-4` @ `800M`, `7.0e-4` @ `1.01B`, matched 6 steps × `T = 128`).

![Stage 2 600M to 1.01B Training Accuracy](figures/fig3_600m_to_1b_training_accuracy.png)

| Model | Total / Active (`k=2`) | Step-0 CE | Val CE@128 (PPL) | 3× Extrap CE@384 | Top-1 / Top-5 | MTP Accept | Train tok/s (OOC I/O) | Peak RSS |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `M1_BCIR_v1_ASN1_600M` | 612.50M / 216.14M | 9.138 | 8.9405 (`7,634.6`) | 8.6810 | 0.78% / 5.86% | 1.00× | 4.22 (`1.21s`) | 1,915.7 MiB |
| `M2_BCIR_Next_600M` | 621.60M / 225.24M | 9.232 | 8.7695 (`6,434.9`) | 8.5216 | 0.78% / 5.66% | 1.00× | 3.78 (`1.25s`) | 1,983.8 MiB |
| **`M3_BCIR_AoE_LinOSS_600M`** | **620.08M / 248.54M** | 9.209 | **8.6533 (`5,729.0`)** | **8.3951** | **2.15% / 4.49%** | 1.02× | **4.15 (`1.24s`)** | **1,976.2 MiB** |
| `M4_BCIR_Next_800M` (Base) | 808.57M / 288.34M | 9.315 | 8.9629 (`7,808.4`) | 8.8321 | 2.15% / 5.27% | 1.01× | 2.92 (`1.64s`) | 2,520.4 MiB |
| **`M4_BCIR_Next_800M` (Soup)** | **808.57M** (4-Dom Bank) | — | **8.5572 Unif / 8.5676 Spec** | — | — | — | `2.45s` linear merge | 5,269.1 MiB |
| **`M5_BCIR_Next_1B`** | **1,008.28M / 382.08M** | 9.244 | **8.6204 (`5,543.3`)** | **8.3713** | **2.34% / 7.81%** | 1.00× | 2.33 (`2.70s`) | **3,079.5 MiB** |
| **`M6_BCIR_Minitron_600M`** | **621.60M / 225.24M** | 9.254 | **8.6858 (`5,918.1`)** | **8.3971** | 1.95% / 5.47% | **1.98×** | 3.72 KD (`84.0%` E) | 4,465.7 MiB |

Key Stage 2 findings:
1. **`M3_BCIR_AoE_LinOSS_600M` wins the matched 600M scratch shootout**: Eliminating cold-start router noise via `AoE` (`2501.13074`) + damped `LinOSS-IM` (`2410.03943`) beat `M1` by **`-0.2872 CE` (`-25.0%` PPL)** and `M2` by **`-0.1162 CE`**, with **`2.76×` higher Top-1** and `+9.8%` faster training than `M2`.
2. **`1.01B` (`1,008.28M`) live training in `3.01 GiB` flat RSS**: `M5_BCIR_Next_1B` descended monotonically across all 6 steps (`9.3512 → 8.2408`) at `3,079.5 MiB` peak RSS (`ooc_io = 4.9%` of step time), achieving the best single-model Val CE (`8.6204`), best 3× extrapolation (`8.3713`), and highest Top-1/Top-5 (`2.34% / 7.81%`).
3. **Minitron `1.01B → 600M` (`M6`) beats from-scratch `M2`**: Structured pruning retained `84.0%` activation energy and 6 KL-distillation steps achieved **`8.6858`**, beating from-scratch `M2` (`8.7695`) by **`-0.0837 CE` (`-8.0%` PPL)** with `1.98×` MTP acceptance.
4. **4-Domain `Soup-of-Experts` on `M4 800M`**: Linear parameter-bank merging (`214.08M` shared params, `2,451.3 ms` merge, zero inference routing overhead) slashed macro CE from `8.9629` → **`8.5572` (Uniform Soup, `-0.4057 CE` / `-33.4%` PPL)** and **`8.5676` (Domain Specialist Soup)**, cutting `D0 BCIR IR` by `-0.6528 CE` (`8.9484 → 8.2956`).
5. **`Smaller-Weaker-Yet-Better` (`WC` vs `SE`, `2408.16737`)**: Fast `WC` (`M2 600M, N=4`) beat `SE` (`M5 1.01B, N=2`) on technical `D1` (`4.2011` vs `5.0840` Best-of-N NLL), while `SE` won macro mean (`3.0647` in `93.7s` vs `WC` `3.6319` in `116.5s`).

![Soup-of-Experts and WC vs SE](figures/fig4_soup_and_wc_vs_se.png)

---

## 4. Stage 3: Quantization P4 Fidelity, Batched Decode, Prefill, NAMM 128K KV & 3-Tier BCIR-HAM (`results/stage3_throughput_quant_kv_ham.json`)

![Quantization P4 Showdown and Compression](figures/fig5_quantization_p4_showdown.png)

![Decode and Prefill Throughput](figures/fig6_throughput_batched_mtp4_prefill.png)

| Model | FP16 (F16C) MiB / B1 / B4 / B8 tok/s | UPER-Q4 MiB / B8 tok/s / KL | HIGGS-4 MiB / B8 tok/s / KL | SVDQuant+H4 MiB / B8 tok/s / KL | HIGGS-DP MiB / B8 tok/s / KL | Prefill T=256 tok/s |
|---|---|---|---|---|---|---:|
| `M1_v1_600M` | 1,199.8 / 49.1 / 91.6 / **110.6** | 396.9 / 7.2 / 0.01205 | 360.4 / 18.1 / 0.01614 | 396.0 / 17.2 / 0.01565 | — | **16.7** |
| `M2_Next_600M` | 1,199.8 / 49.2 / 94.0 / **115.6** | 396.9 / 7.0 / 0.01358 | 360.4 / 17.9 / 0.01470 | 396.0 / 16.7 / 0.01587 | 365.7 / **18.0** / 0.01552 | 16.6 |
| **`M3_AoE_600M`** | **1,152.5 / 51.3 / 95.2 / 119.9** | — | 384.3 / 17.0 / 0.01947 | 413.3 / 15.5 / 0.01754 | — | 12.9 |
| `M4_Next_800M` | 1,564.1 / 38.1 / 67.6 / **82.2** | 513.5 / 5.5 / 0.01502 | 465.8 / 14.0 / 0.02197 | 506.2 / 13.0 / 0.02272 | 471.8 / 13.6 / 0.02181 | 12.5 |
| **`M5_Next_1B`** | **1,949.9 / 30.2 / 52.4 / 65.4** | 636.8 / 4.2 / 0.01473 | **591.4 / 10.0** / 0.02356 | 641.8 / 10.0 / **0.01806** | 596.2 / **10.2** / 0.02354 | 10.4 |

- **Haswell-EP AVX2/F16C Hardware Reality Proven Live**: Without AVX-512 VNNI/AMX, hardware `F16C` (`VCVTPH2PS`) batched GEMM delivers **`119.9 tok/s` (`M3 600M`) / `82.2 tok/s` (`M4 800M`) / `65.4 tok/s` (`M5 1.01B`)** at `KL = 0.00000`, outperforming LUT `HIGGS-4` (`10.0–18.1 tok/s`) by **`6.5×`** and scalar `UPER-Q4` (`4.2–7.2 tok/s`) by **`15.6×`**. **Recommendation**: Store models at **`4.86–4.96 bpw` (`HIGGS-4` / `HIGGS-DP`)** on disk/cold RAM (`360–596 MiB`), and **pre-unpack hot L3 expert tiles into FP16 blocks** for `F16C` batched decode!
- **NAMM (`2410.13166`) + L3 Sink/Win ColdQ4 @ `128K` Context**: Slashes `1.01B` KV cache from **`616.0 MiB` (Dense FP16)** → `158.4 MiB` (Sink/Win ColdQ4) → **`1.5 MiB`** (`-99.76%`, `93.5%` eviction, **`100%` needle recall**, `17.3×` attention speedup: `87.4 ms → 5.05 ms`).
- **3-Tier BCIR-HAM (Disk → RAM → L3/L1)**: Serves `M5 1.01B` (`641.8 MiB` bundle) inside **`320.0 MiB` resident RAM** (`51.0%` Zipfian hit rate, `1.31 GB/s` measured KVM virtio, `0-diff` byte parity, `TMSAO-3` refused on KVM per Law G7) at `6.6 tok/s (B=1)` / `8.2 tok/s (B=8)` (`9.6 tok/s` modelled PCIe Gen4 NVMe `6.0 GB/s`).

![NAMM 128K KV Scaling](figures/fig7_namm_128k_kv_scaling.png)

![BCIR-HAM 3-Tier and Host RAM Envelope](figures/fig8_bcir_ham_3tier_and_rss.png)

---

## 5. Reproduction

Requires a local checkout of `Mecca-Research/Binary-Correspondence-Intermediate-Representation` (with `runtime/c/bcir_arch_ops.c` and `bcir/kbcir/arch_ops.py`) and `Modular-AI/GPT Data`:

```bash
# Stage 0: Build 98.90 MiB 4-domain corpus, BPE V=8192, Clang 23 sanitizer, AD/determinism & C++23 solvers
python3 -u "BCIR Model Training/bcir-17papers-600m-to-1b-study/src/stage0_corpus_and_verify.py"

# Stage 1: 14 proxy ablations + HIGGS-DP + STAR synthesis + verified StreamPack lowering
python3 -u "BCIR Model Training/bcir-17papers-600m-to-1b-study/src/stage1_17paper_viability_and_star.py"

# Stage 2: Full-scale 600M -> 800M -> 1.01B live training, Soup-of-Experts, Minitron KD, WC vs SE
for part in m1 m2 m3 m4 m4_soup m5 m5_eval_se m6 merge; do
  python3 -u "BCIR Model Training/bcir-17papers-600m-to-1b-study/src/stage2_600m_to_1b_training_accuracy.py" --part "$part"
done

# Stage 3: Quantization P4 fidelity, batched decode, prefill, NAMM 128K KV, 3-tier BCIR-HAM
for part in m1 m2 m3 m4 m5 merge; do
  python3 -u "BCIR Model Training/bcir-17papers-600m-to-1b-study/src/stage3_throughput_quant_kv_ham.py" --part "$part"
done

# Stage 4: 8 publication figures (300 DPI) + SHA-256 MANIFEST.json
/usr/bin/python3 -u "BCIR Model Training/bcir-17papers-600m-to-1b-study/src/stage4_figures_and_manifest.py"
```
