# Full Model Runs Catalog — All 48 Trained Runs + Roofline, Decode & SLM Gates

Every single trained model checkpoint (`48` total `.amixckpt` files, `575.8 MiB`) is archived under `../checkpoints-2026-12/avx2-mixer-unicode-slm-vs-pytorch-2026-12-27/` with SHA-256 verification in `CHECKPOINTS_MANIFEST.json`.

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

- **Warmup / clipping stabilization takeaway:** Because the baseline already used `clip = 1.0`, extending warmup to `150` steps (at `clip = 1.0` or `0.5`) or raising LR to `3e-3` (`warmup = 90`) did **not** make 900-step `WG11` cross reliably: longer warmup shifted the gradient spike later (`steps 136–391`) and reduced early cumulative LR so both seeds remained at `5.8%–9.3%` at 900 steps. Only `clip = 0.5 + warmup = 150` capped the severe `16–30` gradient spikes (`max_gn <= 5.84`, whereas `clip = 1.0` still suffered a `29.51` spike at step `1579` in the 1,800-step BCIR `s202` run). Adding a post-wedge `RMSNorm` (`o_norm`, matching `MPK`) alongside `clip = 0.5` is the next architectural fix to test.
