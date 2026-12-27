# Full Model Runs Catalog — All 72 Archived Trained Checkpoints + Roofline, Decode, Stage 4 & SLM Gates

Every single trained model checkpoint (`72` total `.amixckpt` files, `692.2 MiB`) is archived under `../checkpoints-2026-12/avx2-mixer-unicode-slm-vs-pytorch-2026-12-27/` with SHA-256 verification in `CHECKPOINTS_MANIFEST.json`.

## 1. Track 1B — All 20 Matched Multi-Seed L1 Real-Text Training Runs (`6L, D=256, B=8, T=256, 120 steps = 245,760 tok, lr=2e-3`)

| Run ID | Engine | Arm | Seed | Params | Wall (s) | Train tok/s | Opt MiB | Dev BPB | Test BCIR | Test GPT | **Pooled Test BPB** | Checkpoint SHA-256 (12c) |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `L1_BCIR_AVX2_B0_GQA_s101` | `BCIR_AVX2` | `B0_GQA` | `101` | `6,450,432` | `114.18` | `2152.4` | `49.21` | `3.2045` | `3.3759` | `2.8828` | **`3.1294`** | `57db1e8812a4` |
| `L1_PyTorch_2.16_FP32_B0_GQA_s101` | `PyTorch_2.16_FP32` | `B0_GQA` | `101` | `6,450,432` | `121.48` | `2023.1` | `49.21` | `3.1992` | `3.3722` | `2.8766` | **`3.1244`** | `d0f3cc71ed14` |
| `L1_BCIR_AVX2_WG11_WedgeGQA_s101` | `BCIR_AVX2` | `WG11_WedgeGQA` | `101` | `6,440,448` | `111.16` | `2210.9` | `49.14` | `2.7386` | `2.8996` | `2.4099` | **`2.6548`** | `74bab58782d4` |
| `L1_PyTorch_2.16_FP32_WG11_WedgeGQA_s101` | `PyTorch_2.16_FP32` | `WG11_WedgeGQA` | `101` | `6,440,448` | `130.29` | `1886.3` | `49.14` | `2.7377` | `2.8993` | `2.4091` | **`2.6542`** | `37dff082d34c` |
| `L1_BCIR_AVX2_MWMG_Hybrid_s101` | `BCIR_AVX2` | `MWMG_Hybrid` | `101` | `6,478,820` | `117.11` | `2098.5` | `49.43` | `3.1325` | `3.2829` | `2.7865` | **`3.0347`** | `56986891c187` |
| `L1_PyTorch_2.16_FP32_MWMG_Hybrid_s101` | `PyTorch_2.16_FP32` | `MWMG_Hybrid` | `101` | `6,478,820` | `319.74` | `768.6` | `49.43` | `3.1325` | `3.2829` | `2.7865` | **`3.0347`** | `b7c3829fde0b` |
| `L1_BCIR_AVX2_Triad_GW_UniSLM_s101` | `BCIR_AVX2` | `Triad_GW_UniSLM` | `101` | `6,414,232` | `117.76` | `2086.9` | `48.94` | `3.0883` | `3.2742` | `2.7463` | **`3.0102`** | `bc51f88bb393` |
| `L1_PyTorch_2.16_FP32_Triad_GW_UniSLM_s101` | `PyTorch_2.16_FP32` | `Triad_GW_UniSLM` | `101` | `6,414,232` | `237.69` | `1034.0` | `48.94` | `3.0883` | `3.2742` | `2.7463` | **`3.0102`** | `1dce59647c5a` |
| `L1_BCIR_AVX2_Triad_GW_NoUni_s101` | `BCIR_AVX2` | `Triad_GW_NoUni` | `101` | `6,448,024` | `122.08` | `2013.1` | `49.19` | `3.1287` | `3.2708` | `2.7886` | **`3.0297`** | `a3cd9932e78e` |
| `L1_BCIR_AVX2_F16C_OPT_Triad_GW_F16C_Opt_s101` | `BCIR_AVX2_F16C_OPT` | `Triad_GW_F16C_Opt` | `101` | `6,414,232` | `124.29` | `1977.3` | `25.23` | `3.0883` | `3.2742` | `2.7463` | **`3.0102`** | `94c2bbffb4d5` |
| `L1_BCIR_AVX2_B0_GQA_s202` | `BCIR_AVX2` | `B0_GQA` | `202` | `6,450,432` | `120.08` | `2046.6` | `49.21` | `3.1244` | `3.2867` | `2.7841` | **`3.0354`** | `896c6fad1c62` |
| `L1_PyTorch_2.16_FP32_B0_GQA_s202` | `PyTorch_2.16_FP32` | `B0_GQA` | `202` | `6,450,432` | `123.05` | `1997.2` | `49.21` | `3.1094` | `3.2826` | `2.7695` | **`3.0261`** | `6a5cef1fa2f4` |
| `L1_BCIR_AVX2_WG11_WedgeGQA_s202` | `BCIR_AVX2` | `WG11_WedgeGQA` | `202` | `6,440,448` | `108.89` | `2256.9` | `49.14` | `2.7060` | `2.8422` | `2.3685` | **`2.6054`** | `bf8797193cf3` |
| `L1_PyTorch_2.16_FP32_WG11_WedgeGQA_s202` | `PyTorch_2.16_FP32` | `WG11_WedgeGQA` | `202` | `6,440,448` | `123.36` | `1992.3` | `49.14` | `2.7060` | `2.8422` | `2.3685` | **`2.6054`** | `986539e5cfdf` |
| `L1_BCIR_AVX2_MWMG_Hybrid_s202` | `BCIR_AVX2` | `MWMG_Hybrid` | `202` | `6,478,820` | `115.94` | `2119.8` | `49.43` | `3.1229` | `3.2643` | `2.7738` | **`3.0191`** | `4c849c114538` |
| `L1_PyTorch_2.16_FP32_MWMG_Hybrid_s202` | `PyTorch_2.16_FP32` | `MWMG_Hybrid` | `202` | `6,478,820` | `303.92` | `808.6` | `49.43` | `3.1229` | `3.2643` | `2.7738` | **`3.0191`** | `9229fc492305` |
| `L1_BCIR_AVX2_Triad_GW_UniSLM_s202` | `BCIR_AVX2` | `Triad_GW_UniSLM` | `202` | `6,414,232` | `120.30` | `2042.8` | `48.94` | `3.1521` | `3.3214` | `2.8152` | **`3.0683`** | `be34b05d33f0` |
| `L1_PyTorch_2.16_FP32_Triad_GW_UniSLM_s202` | `PyTorch_2.16_FP32` | `Triad_GW_UniSLM` | `202` | `6,414,232` | `243.54` | `1009.1` | `48.94` | `3.1521` | `3.3214` | `2.8152` | **`3.0683`** | `ca746dedd0af` |
| `L1_BCIR_AVX2_Triad_GW_NoUni_s202` | `BCIR_AVX2` | `Triad_GW_NoUni` | `202` | `6,448,024` | `124.06` | `1981.0` | `49.19` | `3.1106` | `3.2561` | `2.7595` | **`3.0078`** | `6a1c98ef2e81` |
| `L1_BCIR_AVX2_F16C_OPT_Triad_GW_F16C_Opt_s202` | `BCIR_AVX2_F16C_OPT` | `Triad_GW_F16C_Opt` | `202` | `6,414,232` | `111.36` | `2206.9` | `25.23` | `3.1521` | `3.3214` | `2.8150` | **`3.0682`** | `8060686ad736` |

## 2. Track 1C — All 16 Matched Multi-Seed R0 Associative Recall Runs (`4L, D=128, V=512, tied, B=16, T=64, 900 steps = 921,600 tok, lr=2e-3`)

| Run ID | Engine | Arm | Seed | Params | Wall (s) | Train tok/s | `kv1@64` | `kv2@64` | `ord@64` | `pk@64` | `ord@256` (4×) | Checkpoint SHA-256 (12c) |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `R0_BCIR_AVX2_B0_GQA_s101` | `BCIR_AVX2` | `B0_GQA` | `101` | `803,968` | `74.57` | `12359.1` | `61.7%` | `34.8%` | `100.0%` | `27.0%` | `6.4%` | `ba81d03f1f15` |
| `R0_PyTorch_2.16_FP32_B0_GQA_s101` | `PyTorch_2.16_FP32` | `B0_GQA` | `101` | `803,968` | `91.38` | `10085.1` | `78.1%` | `34.4%` | `100.0%` | `26.1%` | `6.4%` | `ca7443b07201` |
| `R0_BCIR_AVX2_WG11_WedgeGQA_s101` | `BCIR_AVX2` | `WG11_WedgeGQA` | `101` | `800,640` | `80.59` | `11436.2` | `3.9%` | `1.6%` | `49.8%` | `8.6%` | `6.3%` | `0efc1c728e82` |
| `R0_PyTorch_2.16_FP32_WG11_WedgeGQA_s101` | `PyTorch_2.16_FP32` | `WG11_WedgeGQA` | `101` | `800,640` | `125.79` | `7326.2` | `3.1%` | `1.9%` | `5.8%` | `9.7%` | `6.3%` | `61d7920e4fd4` |
| `R0_BCIR_AVX2_MWMG_Hybrid_s101` | `BCIR_AVX2` | `MWMG_Hybrid` | `101` | `797,272` | `95.10` | `9691.1` | `3.1%` | `6.2%` | `6.0%` | `9.7%` | `6.3%` | `eccd555b64a1` |
| `R0_PyTorch_2.16_FP32_MWMG_Hybrid_s101` | `PyTorch_2.16_FP32` | `MWMG_Hybrid` | `101` | `797,272` | `305.97` | `3012.1` | `3.1%` | `1.6%` | `8.4%` | `9.7%` | `6.8%` | `6701f25bcce5` |
| `R0_BCIR_AVX2_Triad_GW_R0_s101` | `BCIR_AVX2` | `Triad_GW_R0` | `101` | `793,644` | `84.31` | `10931.1` | `3.1%` | `1.2%` | `6.4%` | `9.7%` | `6.3%` | `2ae3439567de` |
| `R0_PyTorch_2.16_FP32_Triad_GW_R0_s101` | `PyTorch_2.16_FP32` | `Triad_GW_R0` | `101` | `793,644` | `204.75` | `4501.2` | `2.3%` | `5.9%` | `6.6%` | `9.7%` | `6.3%` | `afb9c071eaf9` |
| `R0_BCIR_AVX2_B0_GQA_s202` | `BCIR_AVX2` | `B0_GQA` | `202` | `803,968` | `75.09` | `12273.8` | `56.2%` | `22.3%` | `100.0%` | `28.0%` | `6.3%` | `a146dc5450ad` |
| `R0_PyTorch_2.16_FP32_B0_GQA_s202` | `PyTorch_2.16_FP32` | `B0_GQA` | `202` | `803,968` | `92.32` | `9983.1` | `58.6%` | `25.8%` | `100.0%` | `25.6%` | `6.2%` | `f2150697d320` |
| `R0_BCIR_AVX2_WG11_WedgeGQA_s202` | `BCIR_AVX2` | `WG11_WedgeGQA` | `202` | `800,640` | `80.79` | `11407.4` | `3.1%` | `1.9%` | `98.9%` | `10.6%` | `6.1%` | `3381f91db0b6` |
| `R0_PyTorch_2.16_FP32_WG11_WedgeGQA_s202` | `PyTorch_2.16_FP32` | `WG11_WedgeGQA` | `202` | `800,640` | `123.56` | `7458.5` | `2.3%` | `2.3%` | `5.8%` | `10.5%` | `6.3%` | `29c38894f39c` |
| `R0_BCIR_AVX2_MWMG_Hybrid_s202` | `BCIR_AVX2` | `MWMG_Hybrid` | `202` | `797,272` | `95.56` | `9644.1` | `25.8%` | `13.3%` | `8.3%` | `10.5%` | `6.5%` | `cb50fae56872` |
| `R0_PyTorch_2.16_FP32_MWMG_Hybrid_s202` | `PyTorch_2.16_FP32` | `MWMG_Hybrid` | `202` | `797,272` | `300.00` | `3072.0` | `25.8%` | `11.7%` | `8.9%` | `10.3%` | `6.7%` | `15cd6e4c5916` |
| `R0_BCIR_AVX2_Triad_GW_R0_s202` | `BCIR_AVX2` | `Triad_GW_R0` | `202` | `793,644` | `82.23` | `11207.6` | `18.0%` | `11.7%` | `100.0%` | `13.0%` | `6.4%` | `6d86831a13fa` |
| `R0_PyTorch_2.16_FP32_Triad_GW_R0_s202` | `PyTorch_2.16_FP32` | `Triad_GW_R0` | `202` | `793,644` | `201.77` | `4567.5` | `22.7%` | `12.1%` | `100.0%` | `10.3%` | `6.4%` | `e963d2b74f40` |

## 3. Track 3B — All 12 Matched Multi-Seed SLM-7 Staged UC-8b Cross-Script Transfer Runs (`4L Triad, D=128, ASCII train only`)

| Run ID | Engine | Mode | Seed | Wall (s) | Train tok/s | Clean ASCII | Unseen Diacritics | **Homoglyphs** | **Fresh-48 Skel** | Fresh-48 UCA | Checkpoint SHA-256 (12c) |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `SLM7_BCIR_AVX2_UC8b_Staged_True_s101` | `BCIR_AVX2` | `UC8b_Staged_True` | `101` | `3.13` | `9827.1` | `100.0%` | `50.0%` | **`85.0%`** | **`77.1%`** | `45.8%` | `5e9e63a99800` |
| `SLM7_PyTorch_2.16_FP32_UC8b_Staged_True_s101` | `PyTorch_2.16_FP32` | `UC8b_Staged_True` | `101` | `11.76` | `2611.9` | `100.0%` | `61.5%` | **`95.0%`** | **`83.3%`** | `54.2%` | `78c61756db7f` |
| `SLM7_BCIR_AVX2_UC8b_Staged_Shuffled_s101` | `BCIR_AVX2` | `UC8b_Staged_Shuffled` | `101` | `4.34` | `7085.3` | `100.0%` | `53.9%` | **`45.0%`** | **`39.6%`** | `66.7%` | `754decc1f4c8` |
| `SLM7_PyTorch_2.16_FP32_UC8b_Staged_Shuffled_s101` | `PyTorch_2.16_FP32` | `UC8b_Staged_Shuffled` | `101` | `10.46` | `2937.6` | `100.0%` | `53.9%` | **`45.0%`** | **`39.6%`** | `56.2%` | `07df2d91b0ed` |
| `SLM7_BCIR_AVX2_No_Unicode_Off_s101` | `BCIR_AVX2` | `No_Unicode_Off` | `101` | `2.90` | `10586.3` | `100.0%` | `34.6%` | **`30.0%`** | **`50.0%`** | `52.1%` | `42f80486e6cd` |
| `SLM7_PyTorch_2.16_FP32_No_Unicode_Off_s101` | `PyTorch_2.16_FP32` | `No_Unicode_Off` | `101` | `10.34` | `2972.2` | `100.0%` | `50.0%` | **`50.0%`** | **`54.2%`** | `50.0%` | `dcf2c9f1729b` |
| `SLM7_BCIR_AVX2_UC8b_Staged_True_s202` | `BCIR_AVX2` | `UC8b_Staged_True` | `202` | `3.13` | `9799.1` | `100.0%` | `65.4%` | **`95.0%`** | **`85.4%`** | `52.1%` | `ac8310f6f545` |
| `SLM7_PyTorch_2.16_FP32_UC8b_Staged_True_s202` | `PyTorch_2.16_FP32` | `UC8b_Staged_True` | `202` | `10.11` | `3037.9` | `100.0%` | `65.4%` | **`95.0%`** | **`85.4%`** | `52.1%` | `ad0eb31f5297` |
| `SLM7_BCIR_AVX2_UC8b_Staged_Shuffled_s202` | `BCIR_AVX2` | `UC8b_Staged_Shuffled` | `202` | `3.10` | `9926.5` | `100.0%` | `46.1%` | **`30.0%`** | **`47.9%`** | `47.9%` | `d5de94455a2a` |
| `SLM7_PyTorch_2.16_FP32_UC8b_Staged_Shuffled_s202` | `PyTorch_2.16_FP32` | `UC8b_Staged_Shuffled` | `202` | `10.11` | `3039.9` | `100.0%` | `46.1%` | **`30.0%`** | **`54.2%`** | `50.0%` | `5e73a712b3e2` |
| `SLM7_BCIR_AVX2_No_Unicode_Off_s202` | `BCIR_AVX2` | `No_Unicode_Off` | `202` | `2.85` | `10771.6` | `100.0%` | `42.3%` | **`55.0%`** | **`62.5%`** | `60.4%` | `39b7f588d0c1` |
| `SLM7_PyTorch_2.16_FP32_No_Unicode_Off_s202` | `PyTorch_2.16_FP32` | `No_Unicode_Off` | `202` | `10.16` | `3024.3` | `100.0%` | `46.1%` | **`50.0%`** | **`52.1%`** | `54.2%` | `ad3e8f5ed070` |

## 4. Track 2 — Cached `B=1` Autoregressive Decode on Trained L1 Checkpoints (`T = 256, 1024, 4096`)

| Arm | 4K F16 State | BCIR F16C `T=4096` | BCIR FP32 `T=4096` | PyTorch FP32 `T=4096` | PyTorch BF16 `T=4096` | **Speedup vs PT-FP32** | **Speedup vs PT-BF16** | `rel_L2` (FP32 / F16C) | Top-1 Match |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `B0_GQA` | `12.00 MiB` | **`267.7 tok/s`** | `62.8` | `125.2` | `77.4` | **`2.14×`** | **`3.46×`** | `<5e-6` / `5.00e-05` | `True` |
| `WG11_WedgeGQA` | `6.00 MiB` | **`464.2 tok/s`** | `112.4` | `173.9` | `106.1` | **`2.67×`** | **`4.38×`** | `<5e-6` / `6.00e-05` | `True` |
| `MWMG_Hybrid` | `1.09 MiB` | **`687.6 tok/s`** | `261.7` | `174.3` | `133.6` | **`3.94×`** | **`5.15×`** | `<5e-6` / `5.00e-05` | `True` |
| `Triad_GW_UniSLM` | `2.06 MiB` | **`428.1 tok/s`** | `162.7` | `146.1` | `119.0` | **`2.93×`** | **`3.60×`** | `<5e-6` / `5.00e-05` | `True` |

## 5. Track 1A Addendum — PyTorch 2.16 Eager vs `torch.compile(backend="inductor")` Same-Session Cold-Cache Ablation (`L1 B=8, T=256, V=4096, 2T`)

Main Track 1A/1B/1C/2/3 baselines ran PyTorch 2.16 in **eager mode** (`AdamW(fused=True)`, oneAPI MKL `2026.2`, oneDNN `3.14.1` SDPA). This same-session cold-cache (`TORCHINDUCTOR_FORCE_DISABLE_CACHES=1`, 5 timed steps per arm) ablation measures `torch.compile(backend="inductor")` (`results/track1a_torch_compile_ablation.json`):

| Arm | BCIR AVX2 (`ms`) | BCIR F16C-Opt (`ms`) | PT-Eager (`ms`) | PT-Inductor (`ms`) | Compile Mode | Cold Warmup (`s`) | BCIR vs Eager | **BCIR vs Inductor (F16C-Opt)** | Break-Even Steps |
|---|---:|---:|---:|---:|---|---:|---:|---:|---:|
| `B0_GQA` | `994.6` | `896.4` | `979.1` | `851.2` | `inductor_full` | `32.2` | `0.98×` | **`0.86×`** (`0.95×`) | `225` |
| `WG11_WedgeGQA` | `923.6` | `904.2` | `1033.2` | `811.1` | `inductor_full` | `45.5` | `1.12×` | **`0.88×`** (`0.90×`) | `405` |
| `MWMG_Hybrid` | `997.4` | `949.0` | `2679.2` | `1999.9` | `inductor_mpk_graph_break` | `48.9` | `2.69×` | **`2.01×`** (`2.11×`) | Never (BCIR faster) |
| `Triad_GW_UniSLM` | `902.4` | `944.7` | `1747.0` | `1554.1` | `inductor_mpk_graph_break` | `46.4` | `1.94×` | **`1.72×`** (`1.65×`) | Never (BCIR faster) |

- On full-graph non-recurrent arms (`B0_GQA`, `WG11_WedgeGQA`), Inductor fuses RMSNorm/SwiGLU/Wedge tensor ops and delegates `2048×768` FFN GEMMs to MKL, edging BCIR by `5%–14%` steady-state after `32.2–45.5 s` cold compilation (`225–405` steps to amortize; `489–712` steps vs BCIR F16C-Opt).
- On sequential MPK arms (`MWMG_Hybrid`, `Triad_GW_UniSLM`), full-graph Inductor unrolls the 256-step Python recurrence and hung `>39 min` consuming `>4.5 GiB` RAM without finishing a single step. With `@torch._dynamo.disable` on `mpk_scan`, Inductor compiles in `46.4–48.9 s`, yet **BCIR AVX2 (`KERN_14`) remains `2.01×–2.11×` faster on `MWMG_Hybrid` and `1.65×–1.72×` faster on `Triad_GW_UniSLM`**.

## 6. Forensic Parity Audit, `2×`-Step Check & Stabilization Sweep — `WG11_WedgeGQA` R0

Verified in `results/wg11_s202_forensic_parity.json`, `results/wg11_s202_pytorch_2x_steps.json`, and `results/wg11_stabilization_bcir.json` (`ff = 304`, `800,640` params):

- **Zero bug in PyTorch wedge twin (init, norm, forward, or backward):** Exact shared `w0` copied from BCIR; `0` bit diffs between BCIR `1T` and `2T` over 10 live steps; evaluating PyTorch on BCIR's exact weights at steps `0..199` yields per-step gradient `rel_L2 = 4.5e-7 .. 9.5e-6` (`s=0: 8.48e-7`, `s=53: 9.53e-6`, `s=54: 9.92e-7`, `s=199: 6.33e-7`); `L0` wedge `min_nrm2(t>=1) = 1.33` (no `1e-12` clamp singularity).
- **Single consistent divergence trace:** Weights agree to `w_rel <= 1.86e-6` through step 51, cross a sharp curvature ridge at steps `52–54` (`s=52: g_rel = 2.65e-4`; `s=54: grad norm = 6.49 / 7.22`), and diverge to `w_rel = 0.088` by step 100. Because all stacks match before the spike, the speed benchmarks stand unchanged.
- **Accuracy verdict (NOT a BCIR win):** At 900 steps, `WG11_WedgeGQA` `ordered_T64` sits on a cliff-edge coin flip across seeds/stacks (`5.8%–98.9%`: BCIR `49.8% / 98.9%`, PyTorch `5.8% / 5.8%`, BCIR `w0 + 1e-6` `5.80% / 5.82%`, PyTorch `w0 + 1e-6` `5.80% / 5.80%`). Report `WG11` ordered copy across seeds (`38.5%` pooled across the 4 baseline runs, `5.8%–98.9%` range), not as a per-stack accuracy win.
- **`2×`-step (`1,800`-step) check confirms late crossing, not missing capability:** Giving PyTorch `s202` `1,800` steps (`warmup = 30`, `clip = 1.0`, `lr = 2e-3`) crosses the exact same cliff late: step `300` `6.93%` → `600` `6.15%` → `900` `5.80%` → `1200` `8.80%` → `1500` `62.32%` → **`1800` `99.47%`** (`kv1 = 7.81%`).

| Engine | Config | Seed | Steps | Warmup | Clip | Peak LR | Max Grad Norm (@step) | `ord@64` | `kv1@64` | `pk@64` |
|---|---|---:|---:|---:|---:|---:|---|---:|---:|---:|
| `PyTorch_2.16_FP32` | `2x_steps_s202` | `202` | `1800` | `30` | `1.0` | `2e-3` | `9.30` (`@262`) | **`99.47%`** | `7.81%` | `10.16%` |
| `BCIR_AVX2` | `warmup150_clip1.0` | `101` | `900` | `150` | `1.0` | `2e-03` | `4.70` (`@11`) | `9.30%` | `1.56%` | `11.88%` |
| `BCIR_AVX2` | `warmup150_clip1.0` | `202` | `900` | `150` | `1.0` | `2e-03` | `16.00` (`@391`) | `5.80%` | `0.00%` | `10.47%` |
| `BCIR_AVX2` | `warmup150_clip0.5` | `101` | `900` | `150` | `0.5` | `2e-03` | `5.17` (`@224`) | `7.01%` | `1.56%` | `9.84%` |
| `BCIR_AVX2` | `warmup150_clip0.5` | `202` | `900` | `150` | `0.5` | `2e-03` | `5.84` (`@209`) | `5.80%` | `0.78%` | `10.47%` |
| `BCIR_AVX2` | `lr3e-3_warmup90_clip1.0_900s` | `101` | `900` | `90` | `1.0` | `3e-03` | `5.28` (`@126`) | `6.12%` | `0.78%` | `9.69%` |
| `BCIR_AVX2` | `lr3e-3_warmup90_clip1.0_900s` | `202` | `900` | `90` | `1.0` | `3e-03` | `11.92` (`@136`) | `5.80%` | `0.78%` | `10.47%` |
| `BCIR_AVX2` | `lr2e-3_warmup30_clip1.0_1800s` | `101` | `1800` | `30` | `1.0` | `2e-03` | `5.09` (`@1641`) | `48.92%` | `10.16%` | `9.69%` |
| `BCIR_AVX2` | `lr2e-3_warmup30_clip1.0_1800s` | `202` | `1800` | `30` | `1.0` | `2e-03` | `29.51` (`@1579`) | `88.99%` | `13.28%` | `11.88%` |

- **Warmup / clipping stabilization takeaway:** Because the baseline already used `clip = 1.0`, extending warmup to `150` steps (at `clip = 1.0` or `0.5`) or raising LR to `3e-3` (`warmup = 90`) did **not** make 900-step `WG11` cross reliably: longer warmup shifted the gradient spike later (`steps 136–391`) and reduced early cumulative LR so both seeds remained at `5.8%–9.3%` at 900 steps. Only `clip = 0.5 + warmup = 150` capped the severe `16–30` gradient spikes (`max_gn <= 5.84`, whereas `clip = 1.0` still suffered a `29.51` spike at step `1579` in the 1,800-step BCIR `s202` run).

## 7. Stage 4 — `WG11_oNorm` vs `WG11_gNorm`, `KERN_16` Subnormal Fix & WSD Iso-Wall-Clock Scoreboard (`<= 266.91 s`)

Archived in `results/wg11_onorm_diagnostic.json`, `results/wg11_onorm_3seed_900s.json`, `results/wg11_onorm_wsd_isotime_scoreboard.json`, and `figures/fig6_wg11_onorm_wsd_isotime.png`:

- **Spike & `min(||raw||)` diagnostic (`WG11_oNorm` post-gate, `s202`, `1,800` steps cosine, `wu=30, lr=2e-3, clip=0.5`):** Stage 0A parity PASS (`0` 1T/2T bit diffs, `fwd = 7.44e-7`, `grad = 4.86e-7`). Post-gate `o_norm` cut the step `45..65` spike `4.9×` (`1.47` vs `6.49–7.22`) and `1550..1600` spike `4.2×` (`6.97` vs `29.51`); `min(||raw||)` (`t >= 1`) remained bounded (`L0 >= 1.65`, `L2 >= 0.62`), ruling out a `1/||raw||` zero-pole. However, normalizing *after* the convex gate made the residual stream scale-invariant to `||g||`, letting `rms(g)` drift `2.8 → 14.3` and driving `a_pre` to `[-568.9, +394.2]` (`58.6%–72.1%` hard gate saturation and `max_gn = 71.62` in WSD `1,800s`).
- **Production `KERN_16` / `bcir_exp256_neg` Haswell-EP Subnormal Fix (`3.00×` late-training speedup):** Trained GQA layers sharpened `score - lse` to `-303.9` (`57,296` entries `< -87.3` per step). Because `bcir_exp256_neg` clamped to `-87.0f` (`1.65e-38`), multiplying by `1/sqrt(dh)` in Flash GQA backward created millions of float32 subnormals (`150`-cycle Haswell denormal assists), stalling `loss_bwd` from `84.4 ms` to `237.66 ms`. Masking `x <= -60.0f` (`exp(-60) = 8.76e-27`) to exact `0.0f` in `runtime/c/bcir_asm_avx2.c` cut `WSD_1800s_s202` `loss_bwd` **`237.66 → 79.24 ms` (`3.00×` faster)** with flat `~82–90 ms/step` through `2,700` steps.
- **Pre-Gate `WG11_gNorm` (`RMSNorm(g)` before `W_b` and convex gate, `AMIX_WEDGE_GNORM = 4`):** Passed Stage 0A parity (`0` 1T/2T bit diffs, `fwd = 7.77e-7`, `grad = 6.21e-7`) and 100-step R0 `1T == 2T` determinism (`0` weight/logit bit diffs). Keeps both gate inputs unit-RMS, eliminates gate saturation, and with WSD (`wu=30, lr=3.0e-3, wd=0.02, clip=0.5`) achieves **`3/3` (`100.0%`) `ordered_T64` reliability** across `s101, s202, s303` inside `<= 260 s` (step `2,400`: `223.2–259.9 s`).
- **Honest L1 Real-Text Split (`120` steps, `s101`):** Post-gate **`WG11_oNorm`** sets a **new study-best `2.6213 BPB`** (`-0.0335 BPB` vs `WG11_WedgeGQA` `2.6548`, `max_gn = 13.08`, `0` 1T/2T bit diffs), whereas `WG11_gNorm` hits `2.7824 BPB` (`max_gn = 463.58`) due to `g[t=0] = 0` inside `RMSNorm(g)` (`1/sqrt(1e-5) = 316.2×` Jacobian at `t=0`). Masking `g_norm` for `t >= 1` combines both wins.

| Run / Comparator | Engine | Seeds | Steps | Wall (`s`) | `tok/s` | Peak RSS (`MiB`) | `ord@64` | `kv1@64` | `kv2@64` | `pk@64` | `kv1@256` (4×) |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `WG11_Base` (`900s` cos) | BCIR AVX2 | `101/202/303` | `900` | `80.7–87.9` | `10,480–11,422` | **`130.5`** | `49.8 / 98.9 / 100.0%` | `3.1%` | `2.9%` | `9.4%` | `—` |
| `WG11_Base` (`900s` cos) | PyTorch 2.16 | `101/202/303` | `900` | `124.7–143.5` | `6,422–7,392` | `500.7` | `5.8 / 5.8 / 100.0%` | `2.6%` | `2.5%` | `10.6%` | `—` |
| `WG11_Base` (`2×` cos) | PyTorch 2.16 | `202` | `1800` | `266.91` | `6,906` | `~510` | `99.47%` (`CE 0.579`) | `7.81%` | `~2%` | `10.16%` | `—` |
| `WG11_gNorm` WSD (`@228.1s`) | PyTorch 2.16 | `202` | `900` | `228.1` | `4,362` | `522.0` | `5.8%` | `3.9%` | `3.5%` | `8.3%` | `—` |
| `WG11_gNorm` WSD (`1800s`) | PyTorch 2.16 | `202` | `1800` | `422.6` (`+156s` over) | `4,362` | `522.0` | `100.0%` | `13.3%` | `9.0%` | `20.5%` | `8.6%` |
| `WG11_gNorm` WSD (`1800s`) | BCIR AVX2 | `202` | `1800` | **`173.8`** (**`2.43×`**) | **`10,603`** | **`150.8`** | `12.5%` (early cool) | `12.5%` | `9.4%` | `17.8%` | `10.9%` |
| **`WG11_gNorm` WSD (`2600s` iso-time)** | **BCIR AVX2** | **`202`** | **`2600`** | **`243.1`** (`<=266.9`) | **`10,951`** | **`157.1`** (**`3.32×`**) | **`100.0%`** (`CE 0.00086`) | **`26.6%`** | **`19.5%`** | **`23.1%`** | **`26.6%`** |
| **`WG11_gNorm` WSD (`@2400s` iso-time)** | **BCIR AVX2** | **`101/202/303`** | **`2400`** | **`223.2–259.9`** | **`9,364–10,951`** | **`157.1`** | **`100.0 / 100.0 / 100.0%`** | **`16.4%`** (`19.5/22.7/7.0`) | `—` | **`13.8%`** (`9.7/23.4/8.4`) | `—` |
| **`WG11_gNorm` WSD (`2600s` 3-seed)** | **BCIR AVX2** | **`101/202/303`** | **`2600`** | `243.1–284.3` (`268.6` avg) | `9,364–10,951` | **`157.1`** | **`100.0 / 100.0 / 100.0%`** | **`19.3%`** (`22.7/26.6/8.6`) | **`13.7%`** | **`13.4%`** (`8.3/23.1/8.8`) | **`19.0%`** |
