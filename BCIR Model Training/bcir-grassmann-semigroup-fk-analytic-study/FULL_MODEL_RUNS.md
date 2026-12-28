# Full Per-Run & Per-Seed Model Training Archive (40 Complete Runs Across 12 Architectures)

Every individual model training run, seed, hyperparameter setting, evaluation score, throughput measurement, peak RSS (`VmHWM`), and reloadable `.kvckpt` weight checkpoint SHA-256 across `bcir-kv-hw-math-codesign-study` (PR #257, 24 runs) and `bcir-grassmann-semigroup-fk-analytic-study` (PR #258, 16 runs).

- **Total Archived Runs:** `40` (`20` L1 real-text BPE-4096 runs, `18` R0 associative recall runs, `2` K6 MQAR stress runs).
- **Checkpoints Verified on Disk:** `40` / `40` (`BCIR Model Training/checkpoints-2026-12/`).

## 1. All L1 Real-Text BPE-4096 Runs (`6L, d=256`, Individual Seeds)

| Run ID | Study | Architecture | Opt | Seed | B | Steps | Tokens | Non-Emb | FF | Final Loss | Dev BPB | Test BCIR | Test GPT | 4x Extrap | Train tok/s | 4K Dec tok/s | 4K F16 (MiB) | VmHWM (MiB) | Checkpoint SHA-256 (12) |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `l1_A1_GQA_B0_s101` | #257 | `A1_GQA_B0` | `F16C_AdamW` | 101 | 8 | 300 | 614,400 | 4,427,008 | 704 | 6.1733 | **2.7862** | 2.9218 | 2.4125 | 2.7193 | 1952 | 106.4 | 12.000 | 412.3 | `7fea34823a9f` |
| `l1_A1_GQA_B0_s202` | #257 | `A1_GQA_B0` | `F16C_AdamW` | 202 | 8 | 300 | 614,400 | 4,427,008 | 704 | 6.5636 | **2.9393** | 3.0766 | 2.5584 | 2.8836 | 1929 | 102.8 | 12.000 | 412.5 | `1aa30ae310a2` |
| `l1_A2_GQA_WideHead_s101` | #257 | `A2_GQA_WideHead` | `F16C_AdamW` | 101 | 8 | 300 | 614,400 | 4,451,584 | 752 | 6.2607 | **2.8206** | 2.9593 | 2.4476 | 2.7543 | 1882 | 114.6 | 6.000 | 413.5 | `b1001faa07b8` |
| `l1_A3_MLA_Absorbed_s101` | #257 | `A3_MLA_Absorbed` | `F16C_AdamW` | 101 | 8 | 300 | 614,400 | 4,452,352 | 640 | 6.6222 | **2.9619** | 3.0959 | 2.5979 | 2.8976 | 1581 | 97.5 | 6.750 | 433.6 | `7424f023f486` |
| `l1_A4_MTLA_s2_s101` | #257 | `A4_MTLA_s2` | `F16C_AdamW` | 101 | 8 | 300 | 614,400 | 4,453,900 | 640 | 6.6170 | **2.9573** | 3.1046 | 2.5898 | 2.9010 | 1531 | 155.0 | 3.375 | 440.6 | `ae4cb01f8846` |
| `l1_A5_PyramidMLA_s101` | #257 | `A5_PyramidMLA` | `F16C_AdamW` | 101 | 8 | 300 | 614,400 | 4,452,352 | 640 | 6.5230 | **2.9158** | 3.0484 | 2.5549 | 2.8571 | 1590 | 97.5 | 6.750 | 434.5 | `ee9ccb43c0aa` |
| `l1_A5_PyramidMLA_s202` | #257 | `A5_PyramidMLA` | `F16C_AdamW` | 202 | 8 | 300 | 614,400 | 4,452,352 | 640 | 6.3264 | **2.8508** | 2.9988 | 2.4644 | 2.7966 | 1595 | 97.1 | 6.750 | 434.5 | `a1a424a85f6f` |
| `l1_A6_MPK32_WideGQA_s101` | #257 | `A6_MPK32_WideGQA` | `F16C_AdamW` | 101 | 8 | 300 | 614,400 | 4,405,732 | 672 | 6.4398 | **2.8815** | 3.0211 | 2.4927 | 2.8148 | 1814 | 169.4 | 3.097 | 399.6 | `20d816232f88` |
| `l1_A6_MPK32_WideGQA_s202` | #257 | `A6_MPK32_WideGQA` | `F16C_AdamW` | 202 | 8 | 300 | 614,400 | 4,405,732 | 672 | 6.3996 | **2.8904** | 2.9967 | 2.4807 | 2.8347 | 1835 | 170.8 | 3.097 | 399.5 | `a5d35ea59167` |
| `l1_A7_CoDesign_Hybrid_s101` | #257 | `A7_CoDesign_Hybrid` | `F16C_AdamW` | 101 | 8 | 300 | 614,400 | 4,438,552 | 624 | 6.3723 | **2.8586** | 2.9923 | 2.4774 | 2.7975 | 1817 | 149.2 | 3.440 | 406.8 | `049dda555ad1` |
| `l1_A7_CoDesign_Hybrid_s202` | #257 | `A7_CoDesign_Hybrid` | `F16C_AdamW` | 202 | 8 | 300 | 614,400 | 4,438,552 | 624 | 6.2607 | **2.8279** | 2.9324 | 2.4299 | 2.7667 | 1487 | 152.9 | 3.440 | 406.9 | `a09a3bd6bf45` |
| `l1_A6W_CSD_Semigroup_s101` | #258 | `A6W_CSD_Semigroup` | `F16C_AdamW` | 101 | 8 | 300 | 614,400 | 4,433,816 | 656 | 6.3019 | **2.8369** | 2.9657 | 2.4598 | 2.7663 | 1874 | 209.3 | 2.065 | 393.1 | `76cfb85d531c` |
| `l1_A6W_Hartley_Poisson_s101` | #258 | `A6W_Hartley_Poisson` | `F16C_AdamW` | 101 | 8 | 300 | 614,400 | 4,454,808 | 720 | 6.2582 | **2.8294** | 2.9343 | 2.4402 | 2.7574 | 1964 | 223.6 | 2.066 | 405.1 | `168fda4e12b3` |
| `l1_A6W_IsoKV_s101` | #258 | `A6W_IsoKV` | `F16C_AdamW` | 101 | 8 | 300 | 614,400 | 4,401,304 | 672 | 6.3286 | **2.8455** | 2.9842 | 2.4565 | 2.7871 | 1970 | 195.5 | 3.065 | 398.0 | `2e64955eaea7` |
| `l1_A6W_IsoKV_s202` | #258 | `A6W_IsoKV` | `F16C_AdamW` | 202 | 8 | 300 | 614,400 | 4,401,304 | 672 | 6.2767 | **2.8440** | 2.9528 | 2.4363 | 2.7759 | 1914 | 186.9 | 3.065 | 398.0 | `4caaaeed55a2` |
| `l1_A6W_Poisson_Kernel_s101` | #258 | `A6W_Poisson_Kernel` | `F16C_AdamW` | 101 | 8 | 300 | 614,400 | 4,430,752 | 656 | 6.2552 | **2.8165** | 2.9439 | 2.4347 | 2.7554 | 1910 | 266.2 | 2.065 | 412.1 | `69b4b46993c9` |
| `l1_A6W_Triad_B4_AdamW_s101` | #258 | `A6W_Triad` | `F16C_AdamW` | 101 | 4 | 450 | 460,800 | 4,430,744 | 656 | 6.1743 | **2.8139** | 2.9398 | 2.4329 | 2.7479 | 2060 | 239.4 | 2.065 | 239.6 | `4932a5a11159` |
| `l1_A6W_Triad_B4_BSDE_s101` | #258 | `A6W_Triad` | `Kalman_BSDE_Adjoint` | 101 | 4 | 450 | 460,800 | 4,430,744 | 656 | 6.3376 | **2.8737** | 3.0086 | 2.4870 | 2.8064 | 1634 | 241.1 | 2.065 | 267.7 | `aec4885c4b0d` |
| `l1_A6W_Triad_s101` | #258 | `A6W_Triad` | `F16C_AdamW` | 101 | 8 | 300 | 614,400 | 4,430,744 | 656 | 6.2391 | **2.8110** | 2.9381 | 2.4227 | 2.7449 | 1984 | 226.3 | 2.065 | 391.1 | `14e9db196148` |
| `l1_A6W_Triad_s202` | #258 | `A6W_Triad` | `F16C_AdamW` | 202 | 8 | 300 | 614,400 | 4,430,744 | 656 | 6.2369 | **2.8271** | 2.9434 | 2.4206 | 2.7614 | 1927 | 213.9 | 2.065 | 391.1 | `62bf6d9d9cfe` |

## 2. All R0 Associative Recall Runs (`4L, d=128`, Individual Seeds)

| Run ID | Study | Architecture | Seed | Steps | Tokens | Non-Emb | FF | Final Loss | KV-1 | KV-2 | KV-4 | MQAR-8 | MQAR-16 | Passkey | Ordered | KV1-1K | Train tok/s | 4K Dec tok/s | 4K F16 (KiB) | Checkpoint SHA-256 (12) |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `r0_A1_GQA_B0_s101` | #257 | `A1_GQA_B0` | 101 | 650 | 2,662,400 | 738,432 | 352 | 1.9545 | 79.7% | 33.6% | 15.2% | 5.7% | 3.9% | 9.7% | 99.2% | 37.5% | 9295 | 309 | 4096.0 | `629d6e2bd273` |
| `r0_A1_GQA_B0_s202` | #257 | `A1_GQA_B0` | 202 | 650 | 2,662,400 | 738,432 | 352 | 1.8483 | 64.1% | 25.8% | 16.0% | 7.6% | 4.5% | 6.6% | 99.3% | 50.0% | 9447 | 291 | 4096.0 | `5c0686040931` |
| `r0_A2_GQA_WideHead_s101` | #257 | `A2_GQA_WideHead` | 101 | 650 | 2,662,400 | 738,432 | 352 | 1.9035 | 84.4% | 34.4% | 14.1% | 8.4% | 4.2% | 14.1% | 99.3% | 18.8% | 10270 | 374 | 4096.0 | `87570112ff71` |
| `r0_A3_MLA_Absorbed_s101` | #257 | `A3_MLA_Absorbed` | 101 | 650 | 2,662,400 | 742,784 | 320 | 3.5894 | 84.4% | 39.1% | 13.3% | 4.7% | 2.3% | 9.7% | 8.1% | 87.5% | 6754 | 275 | 2304.0 | `b3abd68b4a96` |
| `r0_A4_MTLA_s2_s101` | #257 | `A4_MTLA_s2` | 101 | 650 | 2,662,400 | 743,304 | 320 | 3.5206 | 37.5% | 16.4% | 7.0% | 2.7% | 1.9% | 9.7% | 27.9% | 12.5% | 6816 | 499 | 1152.0 | `3765c17e458b` |
| `r0_A5_PyramidMLA_s101` | #257 | `A5_PyramidMLA` | 101 | 650 | 2,662,400 | 742,784 | 320 | 3.5768 | 85.9% | 30.5% | 15.2% | 5.7% | 3.5% | 9.7% | 8.8% | 93.8% | 7183 | 240 | 2304.0 | `da590c9ab6ee` |
| `r0_A5_PyramidMLA_s202` | #257 | `A5_PyramidMLA` | 202 | 650 | 2,662,400 | 742,784 | 320 | 3.4251 | 78.1% | 25.8% | 12.1% | 5.5% | 3.2% | 14.1% | 18.9% | 56.2% | 7285 | 267 | 2304.0 | `85b4ce3d587f` |
| `r0_A6_MPK32_WideGQA_s101` | #257 | `A6_MPK32_WideGQA` | 101 | 650 | 2,662,400 | 730,892 | 320 | 1.8859 | 85.9% | 38.3% | 17.2% | 9.6% | 5.1% | 10.0% | 100.0% | 0.0% | 8142 | 620 | 2081.0 | `166c4333330c` |
| `r0_A6_MPK32_WideGQA_s202` | #257 | `A6_MPK32_WideGQA` | 202 | 650 | 2,662,400 | 730,892 | 320 | 2.3759 | 79.7% | 35.9% | 15.2% | 8.2% | 5.0% | 8.1% | 99.9% | 6.2% | 8055 | 554 | 2081.0 | `78ce1297a93e` |
| `r0_A7_CoDesign_Hybrid_s101` | #257 | `A7_CoDesign_Hybrid` | 101 | 650 | 2,662,400 | 747,692 | 304 | 3.4841 | 78.1% | 34.4% | 13.7% | 5.1% | 3.3% | 11.2% | 20.8% | 62.5% | 6721 | 343 | 1169.2 | `355d383292ae` |
| `r0_A7_CoDesign_Hybrid_s202` | #257 | `A7_CoDesign_Hybrid` | 202 | 650 | 2,662,400 | 747,692 | 304 | 3.4773 | 85.9% | 39.1% | 17.2% | 6.6% | 4.8% | 11.2% | 15.8% | 75.0% | 8561 | 516 | 1169.2 | `28a514b06a62` |
| `r0_A6W_CSD_Semigroup_s101` | #258 | `A6W_CSD_Semigroup` | 101 | 650 | 2,662,400 | 742,540 | 304 | 3.0723 | 10.9% | 6.2% | 8.2% | 5.3% | 4.1% | 7.5% | 68.4% | 12.5% | 7472 | 848 | 1057.2 | `b33b15638faa` |
| `r0_A6W_Hartley_Poisson_s101` | #258 | `A6W_Hartley_Poisson` | 101 | 650 | 2,662,400 | 739,340 | 336 | 3.6693 | 3.1% | 4.7% | 2.7% | 3.3% | 3.1% | 9.7% | 7.4% | 6.2% | 8231 | 874 | 1057.5 | `81b9be27679f` |
| `r0_A6W_IsoKV_s101` | #258 | `A6W_IsoKV` | 101 | 650 | 2,662,400 | 745,286 | 320 | 2.0980 | 89.1% | 44.5% | 21.5% | 9.4% | 5.7% | 10.6% | 100.0% | 25.0% | 8714 | 606 | 2064.7 | `259d7812a5db` |
| `r0_A6W_IsoKV_s202` | #258 | `A6W_IsoKV` | 202 | 650 | 2,662,400 | 745,286 | 320 | 1.9820 | 70.3% | 37.5% | 16.4% | 9.0% | 5.6% | 8.4% | 100.0% | 12.5% | 9479 | 613 | 2064.7 | `dd6b5fe69905` |
| `r0_A6W_Poisson_Kernel_s101` | #258 | `A6W_Poisson_Kernel` | 101 | 650 | 2,662,400 | 741,518 | 304 | 3.6553 | 4.7% | 1.6% | 2.3% | 2.9% | 2.2% | 9.7% | 8.3% | 6.2% | 7804 | 1075 | 1057.2 | `b2f3acdec272` |
| `r0_A6W_Triad_s101` | #258 | `A6W_Triad` | 101 | 650 | 2,662,400 | 741,516 | 304 | 3.2753 | 10.9% | 4.7% | 4.7% | 4.9% | 3.3% | 9.7% | 38.2% | 12.5% | 7684 | 889 | 1057.2 | `580a55e15fb9` |
| `r0_A6W_Triad_s202` | #258 | `A6W_Triad` | 202 | 650 | 2,662,400 | 741,516 | 304 | 3.5154 | 12.5% | 3.1% | 2.3% | 2.7% | 1.9% | 7.8% | 13.7% | 0.0% | 7778 | 857 | 1057.2 | `34404640cc81` |

## 3. All K6 MQAR Long-Horizon Stress Runs (`4L, d=128`, PR #257)

| Run ID | Architecture | Seed | Steps | Tokens | Non-Emb | Final Loss | MQAR-8 | MQAR-16 | Train tok/s | 4K Dec tok/s | Checkpoint SHA-256 (12) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `k6_A1_GQA_B0_s101` | `A1_GQA_B0` | 101 | 350 | 1,433,600 | 738,432 | 4.9734 | 8.2% | 4.2% | 9519 | 299 | `0655cbb1f3d7` |
| `k6_A6_MPK32_WideGQA_s101` | `A6_MPK32_WideGQA` | 101 | 350 | 1,433,600 | 730,892 | 4.7824 | 10.7% | 4.4% | 8067 | 556 | `3eb2a96bd6a1` |

## 4. Reloading Archived Checkpoints

All 40 trained `.kvckpt` weight files are stored under `BCIR Model Training/checkpoints-2026-12/` and can be reloaded without retraining:
- **Python (all 40 checkpoints):** `src/stage3_q4_dht_vs_fwht.py::load_kvckpt` automatically detects both the 112-byte PR #257 `kv_model_cfg` header and the 116-byte PR #258 `kv_model_cfg` header (`use_csd_semigroup`).
- **Native C11 (`kv-hw-math-codesign-2026-12-25/`, 24 PR #257 baseline checkpoints, 112-byte header):** `BCIR Model Training/bcir-kv-hw-math-codesign-study/src/bcir_kv_codesign_engine.c::kv_model_load` (and `stage3_posthoc_kv_and_transmla.py`).
- **Native C11 (`grassmann-semigroup-fk-2026-12-25/`, 16 PR #258 checkpoints, 116-byte header):** `BCIR Model Training/bcir-grassmann-semigroup-fk-analytic-study/src/bcir_adv_math_engine.c::kv_model_load`.
