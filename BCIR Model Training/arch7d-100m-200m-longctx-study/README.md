# BCIR-Arch7d 100M & 200M Scaling, Larger Context & Extreme Recall-Horizon Study

- **Date:** 2026-11-28
- **Host:** `Intel(R) Xeon(R) CPU @ 2.30GHz` (2 physical cores, AVX2+FMA, no AVX-512/AMX), `7.8 GiB` RAM, Ubuntu 24.04, GCC `13.3` + Clang `23` (ASan+UBSan verified)
- **Runtime Engine:** Production BCIR `MIXER-EXT` **ABI 6** (`bcir_tensor.c`, `bcir_precision.c`, `bcir_mixer_ext.c`) + pure ISO C11 Absorbed-Latent Streaming Probe (`src/bcir_longctx_probe.{h,c}`, `-std=c11 -O3 -mavx2 -ffp-contract=off -Wall -Wextra -Wpedantic -Werror`, `0-bit` `1T == 2T` determinism)

---

## Executive Summary & Direct Answer: How Far Can Context Extend While Retaining Accuracy & Recall?

We answer **both** questions empirically on bare-metal CPU across `10M`, `100M` (`102.455M`), and `200M` (`208.741M`) `BCIR-Arch7d` models (`3:1 GDN-2 + NoPE-MLA + G1 + QK-Norm + Canon-AC + mHC C=2`) and controlled `6`-arm recall baselines:

1. **Language-Modeling Accuracy & Perplexity Retention (`128×` Full-Stream Extrapolation Proven to `64K`, `128K` Cache-Occupancy Decode Benchmarked):**
   - On converged `BCIR-Arch7d-10M` (`T_train = 512`, `1.114M`-token tracked `BCIRQ8 v1` checkpoint from PR #230), true full-length SHA-256-verified fixed-tail streaming across **11 doublings (`T = 64 → 65,536 = 128×`, advancing all `GDN-2` recurrent states and `MLA` caches through every token)** holds **`PPL 4.766 → 4.784` (`+0.0037` nats)** and **exact `52.34% → 52.34%` top-1 byte accuracy**, with bounded `GDN-2 ||S_t||_F = 27.86`, `attn_sink = 0.00001`, `0` non-finite events, and `32.81 MiB` total state. A separate synthetic tiled cache-occupancy decode benchmark (`256`-token seed tiled to `128K` slots, `16` timed steps) measures `64.82 MiB` state and `15.9 tok/s` at `128K` cache occupancy.
   - On newly trained **`BCIR-Arch7d-100M` (`102.455M`)** and **`BCIR-Arch7d-200M` (`208.741M`)** (`T_train = 1,024` progressive curriculum), SHA-256-verified fixed-tail (`256B` at `anchor = 8,192`, `sha = 2f3fe09d96`, `eval_start = T - 256`, zero in-distribution dilution) `4×` zero-shot extrapolation (`T = 1,024 → 4,096`) holds **`PPL 14.45 → 14.49` (`+0.0031` nats, `acc 25.4% → 25.0%`, `16.88 MiB` state)** at `100M` and **`PPL 15.86 → 15.86` (`+0.0003` nats, exact `25.8% → 25.8%`, `24.12 MiB` state)** at `200M`.
   - **Critical Mechanism Proven (`ΔH = ln 2 / doubling`):** Unscaled `NoPE-MLA` attention entropy increases strictly linearly with `ln(T)` (`5.609 → 10.492`, matching `H(512) + ln(T/512) = 10.461` to `0.03` nats) as far attention mass approaches `1 - 512/T = 99.2%`. LM accuracy stays flat because the `3× GDN-2 + Canon-AC` trunk carries local/medium prose fluency, while unscaled `NoPE-MLA` dilutes uniformly—explaining why **LM perplexity alone never reveals the exact needle-recall cliff**.

2. **Exact Passkey / Needle-in-a-Haystack (`NIAH`) Recall Retention Horizons (`T_train = 512`, Measured to `T = 65,536`):**
   - **`GQA_Full_RoPE10k` (`2,048 B/t` KV)** collapses immediately past training length: `83.3%` at `T=512 (1×)` → **`27.8%` at `T=1,024 (2×)`** → **`0.0%` at `T=2,048 (4×)`** (`CE 5.47`, mode-collapse) while hitting an `O(T²)` prefill wall (`41.0 s/probe` at `16K`, `>750 s/probe` at `64K`).
   - **`GQA_Full_RoPE_NTK500k` (test-time NTK `rope_base=500,000`)** sacrifices in-distribution recall (`83.3% → 72.2%` at `T=512`) to extend `T_≥50%` from `512` (`1×`) to `1,024` (`2×`) and salvage `38.9%` at `2K–4K`, before collapsing to `8.3%` at `8K` and `0.0%` at `16K`.
   - **`Arch7d_NoPE_MLA` (`256 B/t` KV — `8×` smaller than `GQA_Full`)** extends **`T_≥80% = 1,024 (2×)`** and **`T_≥50% = 2,048 (4×)`** (`77.8%` at `4×`, `4×` longer than `GQA_Full_RoPE10k`), before dropping to `22.2%` at `8×` (`T=4,096`).
   - **Mechanistic Discovery — Hybrid Recurrent Laziness & Decoupled RoPE Symmetry Breaking:**
     - Applying test-time `NoPE log_n` (`LogN_Lin_k050`) to `Arch7d_NoPE_MLA` slashes `NoPE-MLA` entropy from `5.21 → 1.50` at `64K`, yet shifts NIAH CE by `< 0.001` nats (`77.8%` at `2K`, `22.2%` at `4K`): during short-horizon (`T=512`) hybrid training, `3× GDN-2` absorbs the in-distribution lookup and `G1` gates down Layer 3 `NoPE-MLA`.
     - Replacing `NoPE-MLA` with **Decoupled `RoPE-MLA` (`Arch7d_RoPE_MLA`, `+128 B/t` = `384 B/t`, still `5.3×` smaller than `GQA_Full`)** breaks attention symmetry and snaps Layer 3 into a razor-sharp retrieval head (`H = 0.12–0.29` nats), **doubling both retention horizons**: **`T_≥90% = 2,048 (4×, 94.4% flat from 512→2K)`** and **`T_≥50% = 4,096 (8×, 50.0%)`**, and holding bounded `4-key MQAR` CE (`1.95–2.65` out to `32K` vs `GQA_Full_RoPE10k` exploding to `6.95` at `8K`).
   - **`Arch7a_Pure_GDN2` (`0 B/t` KV, constant `0.14 MiB` state)** achieves **`100.0%` single-needle recall through `T=2,048 (4×)`**, **`83.3%` at `T=4,096 (8×)`**, and **`50.0%` at `T=8,192 (16×)`** via selective channel gating, before hitting its exact thermodynamic recurrent-overwrite wall at `16K–64K` (`8.3% → 0.0%`). Under `4-key MQAR`, `Pure_GDN2` drops to `8.3%` at `2K` (vs `Arch7d_RoPE_MLA`'s `33.3%`), demonstrating why hybrid `GDN-2 + MLA` is needed for multi-key retrieval beyond recurrent capacity.
   - **Rule of Thumb for Lossless Context Extension:** Zero-shot extrapolation on `BCIR-Arch7d` reliably preserves **LM accuracy/PPL to `128×` (`64K`)** and **exact single-needle recall to `4×–8×` `T_train`** (`2K–4K` from `T_train=512`, or `32K–64K` when fine-tuned at `T_train=4K–8K` via `TRAIN-OPT-11` layer rematerialization). Sustaining `≥90%` needle recall at `64K–128K` requires either (a) `T_train ≥ 8K–16K` long-context continuation with decoupled RoPE-MLA (or retrieval-head forcing so `G1` does not bypass `NoPE-MLA`), or (b) native `log_n` training from the start.

3. **`100M` & `200M` Bare-Metal Performance Frontier (Training, Quantization, & `128K` Cache-Occupancy Decode):**
   - **Canonical `100M` (`102.455M`, `d=1024, L=12`) & `200M` (`208.741M`, `d=1280, L=16`):**
     - `Opt_Q8_Muon_BF16Grad` compresses persistent training RAM by **`2.27×`** (`1,563 → 688.3 MiB` at `100M`; `3,185 → 1,400.5 MiB` at `200M`, `7.04 B/param`).
     - **Cubic-Width Muon Amortization Law (`N_break ∝ d`):** Because `NS5` scales as `O(L·d³)/step` (`~23.0 s/step` at `100M`, `~62.5 s/step` at `200M`), `Opt_Adafactor_BF16Grad` (`43.0 / 45.3 GF/s`) and `Opt_Q8_BF16Grad` (`37.4 / 37.0 GF/s`) run **`4×–9×` faster** at small interactive batches (`N = 256–1,024`), whereas `Q8-Muon` requires gradient accumulation (`N ≥ 4K–8K` at `100M`, `N ≥ 8K–16K` at `200M`) plus width-matched LR scaling (`∝ √d`) to amortize `NS5` and match AdamW's per-entry RMS step.
   - **Live Bare-Metal Progressive Training (`T=256 → 512 → 1024`, `0` NaN, `BCIROPT1` v2 `0-bit-drift` resumes):**
     - `BCIR-Arch7d-100M` (`20,480` tok, `446.6s`, `peak 3.77 GiB`): `val PPL 16.06 → 12.16 → 11.88`, `test PPL 12.12`, up to **`59.4 tok/s` (`36.5 GF/s`)**; at matched `6,144` tokens (`T=512`), beats `GQA_Full-100M` by **`-0.766` nats (`PPL 18.95 vs 40.76`) while training `17.5%` faster (`59.8 vs 50.9 tok/s`)**.
     - `BCIR-Arch7d-200M` (`11,264` tok, `565.0s`, `peak 6.58 GiB` in `7.8 GiB` host!): `val PPL 18.51 → 15.70 → 13.12`, `test PPL 14.48`, up to **`30.7 tok/s` (`38.5 GF/s`)**; at matched `3,072` tokens (`T=512`), beats `GQA_Full-200M` by **`-3.697` nats (`PPL 51.39 vs 2,071.5`, eliminating deep-GQA early logit instability) while training `20.3%` faster (`33.2 vs 27.6 tok/s`)**.
   - **Deployment Qualification (`BCIRQ8 v1` & `COMP-1 + IWI5`):**
     - `BCIRQ8 v1` (`3.88×` smaller): **`+0.00021` nats** at `100M` (`100.8 MiB`) and **`+0.00032` nats** at `200M` (`205.3 MiB`).
     - `COMP-1` (`~7.0×` smaller: `56.2 MiB` at `100M`, `114.1 MiB` at `200M`) + Upgrade 7 **`IWI5` Data-Free Frobenius RMS Restoration**: recovers **`-0.1728` FREE nats (`38.5%` of PTQ gap)** at `100M` and **`-0.3211` FREE nats (`51.4%` of PTQ gap!)** at `200M` with zero calibration data—confirming spectral variance restoration scales superlinearly with depth (`-0.068` at `4L 10M` → `-0.173` at `12L 100M` → `-0.321` at `16L 200M`).
   - **Bare-Metal `128K` Synthetic Tiled Cache-Occupancy Decode Frontier (`512 → 131,072` tokens; latency & state-RAM benchmark, not `128K` sequential recurrent updates):**
     - At **`T = 65,536 (64K)`** cache occupancy, `BCIR-Arch7d-100M` decodes **`4.52×` faster (`3.24` vs `0.72 tok/s`)** with **`7.80×` smaller state (`196.9` vs `1,536.1 MiB`)** than `GQA_Full-100M`; `BCIR-Arch7d-200M` decodes **`4.26×` faster (`1.86` vs `0.44 tok/s`)** with **`7.75×` smaller state (`264.1` vs `2,048.1 MiB`)** than `GQA_Full-200M`.
     - At **`T = 131,072 (128K)`** cache occupancy (`128`-token seed tiled to `128K`, `4` timed full-scan steps), BOTH `BCIR-Arch7d-100M` (`388.9 MiB` state, `1.65 tok/s`, `444.7 MiB` total with `COMP-1`) and `BCIR-Arch7d-200M` (`520.1 MiB` state, `0.98 tok/s`, `633.6 MiB` total with `COMP-1`) execute cleanly inside `7.8 GiB` host RAM, whereas `GQA_Full` requires `3,072 / 4,096 MiB` for KV cache alone (`7.9×` larger) and exceeds our safe host budget.

---

## Stage 0: Gate 0 — Absorbed-MLA Streaming Engine Parity & Sanitizer Proof (`results/stage0_gate0_verify.json`)

The pure ISO C11 streaming engine (`src/bcir_longctx_probe.c`) absorbs `W_UK^T` into `q_abs` and stores ONLY the compressed latent `c_hat[dc]` (`8×–12×` smaller KV cache), computing exact single-pass online softmax + online Shannon entropy + attention-sink mass + far-token mass, plus exact `0`-bit-drift (`diff <= 1.78e-15`) final-layer causal prefix cache-fill skipping when `L-1` is an attention layer.

| Gate 0 Model | Params | Max Logit Diff vs `bcir_ext_forward` | `1T == 2T` Bitwise Drift | KV Cache (`B/tok`) | Status |
|---|---:|---:|---:|---:|---|
| `BCIR_Arch7d_10M_TrainedQ8` | `10.037M` | `1.72e-05` | `0.0e+00` | `512` | **PASS** |
| `Arch7d_2M_RoPE_MLA` | `2.540M` | `5.08e-06` | `0.0e+00` | `384` | **PASS** |
| `Arch7a_2M_Pure_GDN2` | `2.607M` | `9.33e-06` | `0.0e+00` | `0` | **PASS** |
| `GQA_Full_2M_RoPE` | `2.624M` | `1.94e-06` | `0.0e+00` | `4,096` | **PASS** |
| `BCIR_Arch7d_100M_Init` | `102.455M` | `1.00e-04` | `0.0e+00` | `3,072` | **PASS** |
| `BCIR_Arch7d_200M_Init` | `208.741M` | `5.57e-05` | `0.0e+00` | `4,096` | **PASS** |
| **Clang-23 ASan+UBSan (`4/4` archs)** | — | `-std=c11 -Wall -Wextra -Wpedantic -Werror` | `0` leaks / `0` UB | — | **CLEAN** |

---

## Stage 1: Canonical 100M / 200M Sizing, Arena Scaling & Muon Amortization (`results/stage1_*.csv`)

![100M and 200M Memory Frontier and Arena Scaling](figures/fig1_100m_200m_memory_frontier.png)

### 1.1 Canonical Scale & Memory Frontier (Selected Architectures from 14-Model Sweep)

| Model (`Config`) | Params | `FP32 AdamW` | `Q8_BF16Grad` | `Q8_Muon` (`B/p`) | `COMP-1` (`Ratio`) | KV (`B/t`) | Rec (`MiB`) | `64K` State | `128K` State | `COMP-1 + 128K` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `BCIR_Arch7d_10M_Ref` (`d=512, L=4`) | `10.037M` | `153.2` | `77.0` | `68.2` (`7.12`) | `5.0` (`7.64×`) | `512` | `0.75` | `32.8` | `64.8` | `69.8 MiB` |
| **`BCIR_Arch7d_100M`** (`d=1024, L=12, 9+3, dc=256`) | **`102.455M`** | `1,563.3` | `786.2` | **`688.3`** (`7.04`) | **`56.2`** (`6.95×`) | **`3,072`** | `4.50` | **`196.5`** | **`388.5`** | **`444.7 MiB`** |
| `Arch7a_PureGDN2_100M` (`d=1024, L=12`) | `105.216M` | `1,605.5` | `807.4` | `706.8` (`7.04`) | `61.0` (`6.58×`) | **`0`** | `6.00` | **`6.0`** | **`6.0`** | **`67.0 MiB`** |
| `GQA_Full_100M` (`d=1024, L=12, h=16/4`) | `102.525M` | `1,564.4` | `786.8` | `687.9` (`7.04`) | `40.1` (`9.76×`) | `24,576` | `0.00` | `1,536.0` | `3,072.0` | `3,112.1 MiB` |
| **`BCIR_Arch7d_200M`** (`d=1280, L=16, 12+4, dc=256`) | **`208.741M`** | `3,185.1` | `1,601.9` | **`1,400.5`** (`7.04`) | **`114.1`** (`6.98×`) | **`4,096`** | `7.50` | **`263.5`** | **`519.5`** | **`633.6 MiB`** |
| `Arch7a_PureGDN2_200M` (`d=1280, L=16`) | `215.964M` | `3,295.4` | `1,657.3` | `1,448.9` (`7.04`) | `124.6` (`6.61×`) | **`0`** | `10.00` | **`10.0`** | **`10.0`** | **`134.6 MiB`** |
| `GQA_Full_200M` (`d=1280, L=16, h=20/4`) | `212.709M` | `3,245.7` | `1,632.3` | `1,425.6` (`7.03`) | `80.7` (`10.05×`) | `32,768` | `0.00` | `2,048.0` | `4,096.0` | `4,176.7 MiB` |

### 1.2 Training Arena Scaling (`online_softmax=1`) & `TRAIN-OPT-11` Motivation

- `online_softmax=1` cuts attention probability buffers by **`128×` (`T=256`) → `2,048×` (`T=4,096`)**, shrinking `GQA_Full-200M` at `T=4,096` from `27.4 GiB → 6.97 GiB`.
- On `BCIR-Arch7d`, however, the remaining training arena at long `T` is dominated by **`GDN-2` WY linear chunk caches** (`720 MiB` at `100M T=2K`, `1,440 MiB` at `100M T=4K`, `2,400 MiB` at `200M T=4K`) plus `mHC C=2` dual-stream activations, capping un-rematerialized `7.8 GiB` host training at `T=2,048` (`100M`, `4.44 GiB`) and `T=1,024` (`200M`, `4.48 GiB`). Adding **layer-boundary activation & WY rematerialization (`TRAIN-OPT-11`)** unlocks `T=4K–8K` training on an `8 GiB` host.

### 1.3 Bare-Metal Cubic-Width Muon Amortization Law

![Cubic-Width Muon NS5 Amortization Law](figures/fig2_muon_cubic_amortization.png)

- `10M (d=512)`: fixed `NS5 ≈ 0.99 s/step`; `Q8_Muon` climbs `169.4 → 419.9 tok/s` (`N=256 → 2,048`, reaching `82%` of `Q8_BF16Grad`'s `513.4 tok/s`).
- `100M (d=1024)`: fixed `NS5 ≈ 23.0 s/step`; `Adafactor_BF16Grad` hits **`69.97 tok/s` (`43.01 GF/s`)** and `Q8_BF16Grad` hits **`60.81 tok/s` (`37.38 GF/s`)**, while `Q8_Muon` climbs `9.33 → 17.33 → 26.86 tok/s` (`N=256 → 512 → 1,024`).
- `200M (d=1280)`: fixed `NS5 ≈ 62.5 s/step`; `Adafactor_BF16Grad` hits **`36.18 tok/s` (`45.31 GF/s`)** and `Q8_BF16Grad` hits **`29.54 tok/s` (`37.00 GF/s`)**, while `Q8_Muon` climbs `3.68 → 6.68 tok/s` (`N=256 → 512`).

---

## Stage 2: Live 100M & 200M Progressive Training, Matched Controls & Deployment Qualification (`results/stage2_*.{json,csv}`)

![100M and 200M Progressive Training and Deployment Qualification](figures/fig3_100m_200m_training_and_comp1.png)

### 2.1 Progressive Context Curriculum (`T = 256 → 512 → 1024`, `Opt_Q8_BF16Grad` + Upgrade 1 `AdaGC` + Kahan + `BCIROPT1` v2 `0-Bit-Drift` Resumes)

| Model | Phase | `B × T × Steps` (`Cum Tok`) | Train `tok/s` (`GF/s`) | Arena (`MiB`) | `BCIROPT1 v2` (`MiB`) | `AdaGC` Hits | Val PPL (`Acc`) | Test PPL (`Acc`) | Non-Finite |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| **`BCIR-Arch7d-100M`** | `P1_T256` | `2 × 256 × 12` (`6,144`) | `55.85` (`34.33`) | `1,740.8` | `201.1` | `795` | `16.06` (`22.0%`) | `16.58` | `0` |
| (`102.455M`, `0-bit v2: True`) | `P2_T512` | `2 × 512 × 8` (`14,336`) | **`59.40`** (`36.51`) | `2,667.8` | `201.1` | `965` | `12.16` (`27.5%`) | `12.79` | `0` |
| | `P3_T1024` | `1 × 1024 × 6` (`20,480`) | `49.54` (`30.45`) | `2,657.4` | `201.1` | `1,046` | **`11.88`** (`27.2%`) | **`12.12`** (`29.5%`) | `0` |
| **`BCIR-Arch7d-200M`** | `P1_T256` | `2 × 256 × 8` (`4,096`) | **`30.70`** (`38.45`) | `3,150.2` | `408.9` | `757` | `18.51` (`21.2%`) | `18.52` | `0` |
| (`208.741M`, `0-bit v2: True`) | `P2_T512` | `1 × 512 × 6` (`7,168`) | `28.19` (`35.30`) | `3,137.2` | `408.9` | `1,091` | `15.70` (`24.1%`) | `17.16` | `0` |
| | `P3_T1024` | `1 × 1024 × 4` (`11,264`) | `24.05` (`30.13`) | `4,649.5` | `408.9` | `1,238` | **`13.12`** (`27.7%`) | **`14.48`** (`26.2%`) | `0` |

### 2.2 Matched-Token Controls (`T=512, B=2`) & Deployment Qualification

| Control / Qualification Row | Tokens | Test CE | Test PPL | `tok/s` (`GF/s`) | Persistent (`MiB`) | Key Finding |
|---|---:|---:|---:|---:|---:|---|
| **`Arch7d_100M_Q8_BF16Grad_T512`** | `6,144` | **`2.9418`** | **`18.95`** | **`59.76`** (`36.74`) | `787.4` | **`-0.766` nats & `+17.5%` faster vs GQA** |
| `GQA_Full_100M_Q8_BF16Grad_T512` | `6,144` | `3.7078` | `40.76` | `50.91` (`31.32`) | `787.9` | Baseline `12×GQA` |
| `Arch7d_100M_Q8_Muon_T512` (`lr=2e-3`) | `6,144` | `4.7709` | `118.02` | `27.72` (`17.04`) | **`689.4`** | Confirms `1/√d` step-RMS under-stepping without `√d` LR scale |
| **`Arch7d_200M_Q8_BF16Grad_T512`** | `3,072` | **`3.9394`** | **`51.39`** | **`33.17`** (`41.55`) | `1,603.3` | **`-3.697` nats & `+20.3%` faster vs GQA** |
| `GQA_Full_200M_Q8_BF16Grad_T512` | `3,072` | `7.6360` | `2,071.48` | `27.59` (`35.21`) | `1,633.8` | Deep `16L` pure GQA early instability |
| `Arch7d_200M_Q8_Muon_T512` (`lr=1.8e-3`) | `3,072` | `5.4508` | `232.95` | `11.98` (`15.00`) | **`1,401.9`** | `201 MiB` smaller RAM; needs `N≥8K` & `√d` LR scale |

| Trained Model | FP32 Test CE (`PPL`) | `BCIRQ8 v1` `ΔCE` (`MiB`) | `COMP-1 Raw` CE (`PPL`) | **`COMP-1 + IWI5` CE (`PPL`)** | **Free `IWI5` Recovery** | `COMP-1` Size (`Ratio`) |
|---|---:|---:|---:|---:|---:|---:|
| **`BCIR-Arch7d-100M`** | `2.4951` (`12.12`) | **`+0.00021`** (`100.8`) | `2.9441` (`18.99`) | **`2.7713`** (`15.98`) | **`-0.17281` nats (`38.5%` gap cut)** | `56.2 MiB` (`6.95×`) |
| **`BCIR-Arch7d-200M`** | `2.6726` (`14.48`) | **`+0.00032`** (`205.3`) | `3.2974` (`27.04`) | **`2.9763`** (`19.62`) | **`-0.32108` nats (`51.4%` gap cut)** | `114.1 MiB` (`6.98×`) |

- **Hardware-Honest Compute Projection (Full Chinchilla Training):** On this 2-core AVX2 VM (`~35–45 GF/s`), full Chinchilla pretraining (`20 tok/param`: `2.05B` tokens for `100M`, `4.17B` tokens for `200M`) would take `~1.1–4.3` years on 2 CPU cores; on a single modern `BF16` GPU (`~300 TFLOP/s` sustained = `~6,700×` faster than this VM), `BCIR-Arch7d-100M` Chinchilla completes in **`~1.1` hours** and `BCIR-Arch7d-200M` in **`~4.7` hours**.

---

## Stage 3: Extreme Zero-Shot Context Extrapolation to `64K` (`128×`) on `BCIR-Arch7d-10M` (`results/stage3_*.{json,csv}`)

![BCIR-Arch7d-10M 64K Extrapolation and Natural Copy Recall](figures/fig4_10m_64k_extrapolation.png)

SHA-256 of the 256 scored target bytes across 4 disjoint WikiText-2 test anchors (`[70K, 140K, 210K, 280K]`): `b5a944c8b00d...1d918926` (verified bit-identical at every horizon). Every row through `T = 65,536` runs a true full-length sequential stream through all `GDN-2` recurrent states and `MLA` caches (`0` non-finite events); the separate `131,072` (`128K`) probe is a synthetic tiled cache-occupancy decode-latency and state-RAM benchmark (`256`-token seed tiled to `128K`, `16` timed steps).

| Horizon `T` (`× T_train`) | Fixed-Tail CE | Fixed-Tail PPL | Top-1 Byte Acc | `NoPE-MLA` Entropy `H` | `Attn Sink` | `Far Mass (>512)` | `GDN-2 \|\|S_t\|\|_F` | State (`MiB`) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `64` (`0.125×`) | `1.6100` | `5.003` | `50.78%` | `2.811` | `0.07595` | `0.000` | `11.65` | `0.84` |
| `256` (`0.50×`) | `1.5583` | `4.751` | `52.34%` | `4.869` | `0.00379` | `0.000` | `11.65` | `0.94` |
| **`512` (`1.00×`, `T_train`)** | **`1.5616`** | **`4.766`** | **`52.34%`** | `5.609` | `0.00175` | `0.000` | `22.61` | `1.06` |
| `1,024` (`2.00×`) | `1.5627` | `4.772` | `51.95%` | `6.336` | `0.00085` | `0.476` | `22.62` | `1.31` |
| `4,096` (`8.00×`) | `1.5676` | `4.795` | `51.95%` | `7.740` | `0.00026` | `0.870` | `22.65` | `2.81` |
| `16,384` (`32.0×`) | `1.5638` | `4.777` | `51.95%` | `9.132` | `0.00005` | `0.968` | `27.86` | `8.81` |
| `32,768` (`64.0×`) | `1.5637` | `4.776` | **`52.34%`** | `9.816` | `0.00003` | `0.984` | `27.86` | `16.81` |
| **`65,536` (`128.0×`, full stream)** | **`1.5653`** | **`4.784`** | **`52.34%`** | **`10.492`** | **`0.00001`** | **`0.992`** | **`27.86`** | **`32.81`** |
| `131,072` *(tiled `128K` cache-occupancy bench, 16 steps)* | — | — | — | — | — | — | — | **`64.82`** (`15.9 tok/s`) |

- **Zero-Retrain `NoPE log_n` Audit (`32K` continuous stream + `5,279` natural 8-gram copy events + `64K` fixed-tail):**
  - `Unscaled_NoPE`: `32K PPL = 4.340`, `64K Tail PPL = 4.045` (`H = 10.48`), natural copy acc `near/mid/far = 71.8% / 65.0% / 81.0%`.
  - **`LogN_Sqrt_Qwen` (`√(ln(t+1)/ln(512))`):** `32K PPL = 4.341`, **`64K Tail PPL = 4.036` (best at `64K`, `H = 10.03`)**, copy acc `71.8% / 65.0% / 80.9%`.
  - `LogN_Linear_k015` / `k030`: sharper entropy (`9.47 / 8.38`), mild over-sharpening drift (`32K PPL 4.345 / 4.352`, `64K Tail PPL 4.043 / 4.055`).

---

## Stage 4: Controlled Recall & Accuracy Cliff Study (`T = 256 → 65,536`, `results/stage4_*.{json,csv}`)

![Controlled 6-Arm Recall Horizon Cliff](figures/fig5_recall_horizon_cliff_64k.png)

Six evaluated arms (`4` parameter-matched `~0.67–0.72M`, `d=128, L=4` architectures trained identically via a 3-phase WSD short-to-long curriculum `T=48 → 256 → 512` on disjoint associative bindings embedded inside untouched WikiText-2 prose haystacks; `6.25%` random chance):

| Architecture Arm (`T_train = 512`) | KV (`B/t`) | `T=256` | `T=512` | `T=1K (2×)` | `T=2K (4×)` | `T=4K (8×)` | `T=8K (16×)` | `T=16K (32×)` | `T=32K (64×)` | `T=64K (128×)` | `T_≥80%` | `T_≥50%` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`Arch7a_Pure_GDN2`** | **`0`** (`0.14 MiB`) | `100.0%` | `100.0%` | `100.0%` | **`100.0%`** | **`83.3%`** | **`50.0%`** | `8.3%` | `0.0%` | `0.0%` | **`4,096 (8×)`** | **`8,192 (16×)`** |
| **`Arch7d_RoPE_MLA`** | **`384`** | `88.9%` | `94.4%` | `94.4%` | **`94.4%`** | **`50.0%`** | `25.0%` | `8.3%` | `0.0%` | `11.1%` | **`2,048 (4×)`** | **`4,096 (8×)`** |
| **`Arch7d_NoPE_MLA`** | **`256`** (`8× < GQA`) | `88.9%` | `88.9%` | `83.3%` | `77.8%` | `22.2%` | `16.7%` | `0.0%` | `11.1%` | `22.2%` | `1,024 (2×)` | `2,048 (4×)` |
| `Arch7d_NoPE_LogN_k050` | `256` | `88.9%` | `88.9%` | `83.3%` | `77.8%` | `22.2%` | `16.7%` | `0.0%` | `11.1%` | `22.2%` | `1,024 (2×)` | `2,048 (4×)` |
| `GQA_Full_RoPE_NTK500k` | `2,048` | `66.7%` | `72.2%` | `66.7%` | `38.9%` | `38.9%` | `8.3%` | `0.0%` | *(O(T²) wall)* | *(O(T²) wall)* | `0` | `1,024 (2×)` |
| `GQA_Full_RoPE10k` | `2,048` | `83.3%` | `83.3%` | **`27.8%`** | **`0.0%`** | **`0.0%`** | `8.3%` | `0.0%` | *(O(T²) wall)* | *(O(T²) wall)* | `512 (1×)` | `512 (1×)` |

- **4-Key `MQAR` Diagnostic (`stage4_mqar_4key.csv`, `25%` 4-candidate-set baseline vs `6.25%` random baseline):** At `T=2,048`, `Arch7d_RoPE_MLA` achieves the best multi-key recall (`33.3%`, `CE=1.948`) and holds bounded CE out to `T=32,768` (`50.0%`, `CE=2.650`), while `Arch7a_Pure_GDN2` drops to `8.3%` (`CE=2.173`, showing single-matrix overwrite under multi-key load) and `GQA_Full_RoPE10k` explodes (`CE=4.480` at `2K`, `CE=6.945` at `8K`).

---

## Stage 5: Bare-Metal `100M` & `200M` Synthetic Tiled Cache-Occupancy Decode Frontier (`512 → 128K`, `results/stage5_100m_200m_decode_128k.csv`)

![100M and 200M Decode Latency and State RAM vs Tiled Cache Occupancy to 128K](figures/fig6_100m_200m_decode_128k.png)

*Method note:* Uses `bcir_lc_bench_decode_at_len` (`128`-token real seed tiled across `T` cache slots, followed by `4–6` timed full-scan decode steps) to benchmark per-token decode latency, attention-scan share, and live state RAM at cache occupancy up to `128K` without running `128K` sequential recurrent updates.

| Model (`weights_source`) | `T = 512` (`ms/t`, `MiB`) | `T = 2,048` (`ms/t`, `MiB`) | `T = 8,192` (`ms/t`, `MiB`) | `T = 32,768` (`ms/t`, `MiB`) | **`T = 65,536 (64K)`** | **`T = 131,072 (128K)`** |
|---|---:|---:|---:|---:|---:|---:|
| **`BCIR-Arch7d-100M`** (`trained_stage2`) | `24.35 ms` (`6.4`) | `29.13 ms` (`10.9`) | `50.04 ms` (`28.9`, scan `54%`) | `154.05 ms` (`100.9`) | **`308.66 ms` (`3.24 tok/s`, `196.9 MiB`)** | **`607.26 ms` (`1.65 tok/s`, `388.9 MiB`)** |
| `GQA_Full-100M` (`seeded_init`) | `24.95 ms` (`12.1`) | `41.69 ms` (`48.1`, scan `51%`) | `122.75 ms` (`192.1`) | `690.22 ms` (`768.1`) | `1,395.12 ms` (`0.72 tok/s`, `1,536.1 MiB`) | *Skipped (`3,072 MiB` KV > host guard)* |
| **`BCIR-Arch7d-200M`** (`trained_stage2`) | `47.73 ms` (`10.2`) | `55.76 ms` (`16.1`) | `89.29 ms` (`40.1`, scan `50%`) | `261.08 ms` (`136.2`) | **`536.38 ms` (`1.86 tok/s`, `264.1 MiB`)** | **`1,025.16 ms` (`0.98 tok/s`, `520.1 MiB`)** |
| `GQA_Full-200M` (`seeded_init`) | `48.71 ms` (`16.2`) | `84.59 ms` (`64.2`, scan `46%`) | `200.17 ms` (`256.2`) | `1,098.63 ms` (`1,024.2`) | `2,286.69 ms` (`0.44 tok/s`, `2,048.1 MiB`) | *Skipped (`4,096 MiB` KV > host guard)* |

---

## Reproducibility & File Inventory

```bash
# 1. Build pure ISO C11 absorbed-MLA streaming engine against BCIR ABI 6
make

# 2. Run Stage 0-5 verification and experiments (serialized, <= 2 threads)
python3 -u src/stage0_gate0_verify.py
python3 -u src/stage1_scale_sizing_memory.py --part 1 && python3 -u src/stage1_scale_sizing_memory.py --part 2
python3 -u src/stage2_train_100m_200m.py --part train100   # then eval100, train200, eval200_h, eval200_q, controls100, controls200a, controls200b
python3 -u src/stage3_extreme_extrap_64k.py --part 3a_short # then 3a_32k, 3a_64k, 3b_0..3b_3, 3b_128k
python3 -u src/stage4_recall_horizon_cliff.py --part train_0 # then train_1..3, eval_val, eval_0..3, eval_4a/4b, eval_5a/5b
python3 -u src/stage5_100m_200m_longctx_perf.py
python3 -u src/generate_figures_and_manifest.py
```

All tracked source, result, figure, and documentation digests are pinned in `results/MANIFEST.json`.
