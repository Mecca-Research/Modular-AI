# BCIR-FP 400M Floating-Point, OCP MX v1.0, MPAT & AEDACI Empirical Study

Bare-metal ISO C11 (`AVX2` + `FMA` + `F16C`, `-ffp-contract=off`, `-Werror`) floating-point, microscaling, numerical-stability, and verifier-gated approximation study scaled to **`405.055M` parameters (`BCIR-Arch7d-400M`, 20L: 15× GDN-2 + 5× MLA, $d=1536, h=24, ff=2368, d_c=256$)** alongside a parameter-matched **`GQA_Full-400M` (`405.985M`)** control and **multi-seed `10M`** complete learning trajectories.

All stochastic rounding links directly against BCIR `origin/main`'s freestanding `Philox4x32-10` counter-based PRNG (`runtime/c/bcir_rng.{h,c}`), and the 20-layer 400M DAG optimization experiments invoke BCIR's pure-Python exact rational contract planner (`bcir/kbcir/precision_contracts.py`, Phases NC-1 through NC-4).

---

## 0. Provenance & Gate-0 Verification (`results/stage0_gate0_verify.json`)

- **Host:** Intel Xeon CPU @ 2.30 GHz (2 physical cores, `AVX2` + `FMA` + `F16C`, `7.8 GiB` RAM, Linux 6.18.57 x86_64)
- **Production Compiler:** `cc` (GCC 13.3.0), `-std=c11 -O3 -mavx2 -mfma -mf16c -ffp-contract=off -fno-math-errno -Wall -Wextra -Wpedantic -Werror`
- **Sanitizer Audit:** **Clang 23.1.6** with `-fsanitize=address,undefined -fno-omit-frame-pointer -Werror` → **`PASS` (`0` leaks, `0` UB across all 17 formats, reductions, AEDACI guards, training, and packed decode APIs)**
- **Format Oracle (`17/17` formats verified):** `FP64`, `FP32`, `BF16` (`RNE`/`SR`), `FP16` (`RNE`/`SR`), `FP8_E4M3` (`RNE`/`SR`), `FP8_E5M2`, OCP MX v1.0 (`MXFP8_E4M3`, `MXFP8_E5M2`, `MXFP6_E3M2`, `MXFP6_E2M3`, `MXFP4_E2M1` `RNE`/`SR`, `MXINT8` — strict 32-element blocks, `E8M0` scale), and `BCIRQ8_v1` (verified exact $|w - \hat w| \le 2^{e-1}$, `max_bound_ratio = 0.999997`).
- **Counter-Addressed `Philox4x32-10` Stochastic Rounding:**
  - `BF16-SR`: `858.3×` bias reduction over `BF16-RNE` (`-2.89e-3 → +3.37e-6` over `262,144` draws), **`0` chunked counter-replay bit diffs** (thread/chunk-order invariant).
  - `MXFP4-SR`: `364.6×` bias reduction over `MXFP4-RNE` (`-0.180 → -4.94e-4`).
- **Thread-Count & Golden Reference Parity (`Arch7d_Mini` & `GQA_Mini`):**
  - `1T == 2T` bitwise determinism: **`0` forward bit diffs**, **`0` training bit diffs**; packed `FP32` decode diff = `0.0`.
  - True `FP64` vs `FP32` forward logits: max abs diff `1.08e-5` (`Arch7d_Mini`) / `1.91e-6` (`GQA_Mini`).

---

## 1. 400M Bare-Metal Sizing Atlas & True Packed-Storage Decode (`Stage 1`)

![Figure 1: 400M Bare-Metal Sizing Atlas & True Packed-Storage Decode](figures/fig1_400m_atlas_and_packed_decode.png)

### 400M Memory & 128K Context Atlas (`results/stage1_400m_sizing_atlas.csv`)

| Model | Params (M) | MLP Share | FP32 Weights | FP32 AdamW | AdaBF16 Train | COMP-1 Deploy | KV B/tok | 128K Context State | COMP-1 + 128K |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`BCIR_Arch7d_400M_NoPE`** | **405.055** | 53.9% | 1,545.2 MiB | 6,180.7 MiB | **2,323.9 MiB** | **219.5 MiB (7.04×)** | **5,120 B/t** | **646.0 MiB** | **865.5 MiB** |
| **`BCIR_Arch7d_400M_RoPE`** | 405.547 | 53.8% | 1,547.0 MiB | 6,188.2 MiB | 2,326.7 MiB | 220.0 MiB (7.03×) | 5,760 B/t | 726.0 MiB | 946.0 MiB |
| `GQA_Full_400M` | 405.985 | 72.6% | 1,548.7 MiB | 6,194.8 MiB | 2,329.3 MiB | 153.3 MiB (10.10×) | 40,960 B/t | **5,120.0 MiB (7.93×)** | **5,273.3 MiB** |

### True Packed-Storage 400M Single-Token Decode (`results/stage1_400m_packed_decode.csv`)

Every candidate stores weights in its true packed physical byte representation and unpacks on-the-fly during GEMV (`2` threads, `AVX2` + `FMA` + `F16C`):

| Model | Format | BPW | Packed MiB | ms/tok | tok/s | vs FP32 | Eff. GiB/s | KL vs FP32 | Top-1 Match |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `Arch7d-400M` | `FP32` | 32.00 | 1,545.2 | 119.01 | 8.40 | 1.00× | 12.68 | `0.00e+00` | 1 |
| `Arch7d-400M` | **`FP16_RNE` (hw F16C)** | 16.00 | 772.6 | **101.01** | **9.90** | **1.18×** | 7.47 | **`6.00e-07`** | **1** |
| `Arch7d-400M` | `BF16_RNE` | 16.00 | 772.6 | 108.01 | 9.26 | 1.10× | 6.99 | `3.40e-05` | 1 |
| `Arch7d-400M` | **`MXINT8`** | 8.25 | **398.4** | 119.62 | **8.36** | **0.99×** | 3.25 | **`7.34e-04`** | **1** |
| `Arch7d-400M` | `BCIRQ8_v1` | 8.50 | 398.4 | 130.45 | 7.67 | 0.91× | 2.98 | `8.12e-04` | 1 |
| `Arch7d-400M` | `FP8_E4M3` (SW unpack) | 8.00 | 386.3 | 265.19 | 3.77 | 0.45× | 1.42 | `7.69e-03` | 1 |
| `Arch7d-400M` | `MXFP8_E4M3` (SW unpack) | 8.25 | 398.4 | 344.91 | 2.90 | 0.35× | 1.13 | `1.03e-02` | 1 |
| `Arch7d-400M` | `MXFP4_E2M1` (SW unpack) | 4.25 | 205.2 | 1,365.76 | 0.73 | 0.09× | 0.15 | `1.35e-01` | **0** |
| `GQA_Full-400M` | `FP16_RNE` (hw F16C) | 16.00 | 774.4 | **76.67** | **13.04** | **1.48×** | 9.86 | `4.00e-07` | 1 |

**Key takeaway (`BCIR-FP` §2D / §4):** Hardware-accelerated **`FP16_RNE` (`F16C`)** delivers **1.18×** (`Arch7d-400M`) to **1.48×** (`GQA_Full-400M`) true wall-time speedup at `56×` tighter KL divergence than `BF16`, and **`MXINT8`** cuts weight storage **`3.88×`** (`398.4 MiB`) at `0.99×` FP32 speed. Conversely, software-emulated `FP8`/`MXFP8`/`MXFP4` on an AVX2 host lacking native `FP8`/`FP4` tensor cores are **`2.2×–11.5×` slower** than `FP32`, proving format selection MUST be hardware-qualified.

---

## 2. Live 400M & Multi-Seed 10M Training Frontier (`Stage 2`)

![Figure 2: Live 400M Training Frontier & Multi-Seed 10M Trajectories](figures/fig2_400m_10m_training_frontier.png)

### Live Bare-Metal `405.055M` Mixed-Precision Training (`results/stage2_400m_training_frontier.csv`)

Executed with `TRAIN-OPT-11` layer-boundary checkpointing + bias-corrected `Adafactor-BF16Grad` (`2,324 MiB` persistent RAM; peak RSS `< 3.26 GiB`). The `FP32_Ref` 12-step run lowered held-out WikiText-2 test CE from `~6.07` to **`4.5664` (`PPL = 96.20`)** and served as the live-trained 400M checkpoint for Stages 3 and 4. Matched 4-step (`T = 32`, `lr = 3e-4`, `grad_clip = 1.0`, identical initial weights and batches) across all 9 policies + `GQA_Full-400M`:

| Policy (`BCIR-Arch7d-400M` unless noted) | Test CE (4st) | ΔCE vs FP32 | ms/step | tok/s | Overflow Clips | Underflows | Subnormals | Nonfinite |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `FP32_Ref` | 5.5162 | `+0.0000` | **7,493** | **4.3** | 0 | 0 | 0 | 0 |
| `BF16_RNE_Compute` | 5.5103 | `-0.0059` | 10,641 | 3.0 | 0 | 0 | 0 | 0 |
| `BF16_PhiloxSR_Compute` | 5.4771 | `-0.0391` | 32,821 | 1.0 | 0 | 0 | 0 | 0 |
| `FP16_RNE_Compute` | 5.5141 | `-0.0021` | 29,758 | 1.1 | 0 | **8,701** | **17,735,954** | 0 |
| `FP8_E4M3_E5M2` | 5.5417 | `+0.0255` | 32,608 | 1.0 | 253 | 29,549 | 413,294 | 0 |
| `MXFP8_E4M3_Block32` | 5.3697 | `-0.1465` | 33,673 | 0.9 | 35,767,175 | 16,766 | 233,141 | 0 |
| `MXFP4_E2M1_RNE` | 5.5424 | `+0.0262` | 36,792 | 0.9 | **104,060,784** | **271,649,654** | **527,445,289** | 0 |
| `MXFP4_E2M1_PhiloxSR` | 5.4838 | `-0.0324` | 60,853 | 0.5 | 104,049,411 | 270,989,287 | 526,228,394 | 0 |
| **`RoleHetero_BCIR_FP`** | **5.5012** | **`-0.0150`** | 26,421 | 1.2 | 26,702,484 | **11,851** | 165,388 | 0 |
| `GQA_Full_400M` (FP32 control) | 4.4954 | `-1.0208` | 8,650 | 3.7 | 0 | 0 | 0 | 0 |

> **Honesty note (`BCIR-FP` P5):** 4-to-12-step 400M training (`128–384` tokens on `405M` params) validates live bare-metal memory envelopes, numeric exception counts (`17.7M` FP16 subnormals; `903M` MXFP4 clip/underflow/subnormal events), and early optimization stability — it is **not** a compute-optimal Chinchilla pretraining curve. Complete multi-seed equal-token vs equal-wall-time qualification is measured at `10M` below.

### Multi-Seed `10M` Cosine Trajectories: Equal-Token vs Equal-Wall-Time (`results/stage2_10m_multiseed_trajectories.csv`)

2 seeds (`42, 137`), 20 steps × `T = 128` (`2,560` tokens/seed), cosine LR `8e-4 → 8e-5`:

| Policy (`10M` Arch7d) | Eq-Token CE (mean ± std) | ΔCE (Eq-Tok) | Eq-Wall-Time CE | Eq-Time Steps | ms/step | Underflows |
|---|---:|---:|---:|---:|---:|---:|
| `FP32_Ref` | `3.2693 ± 0.0612` | `+0.0000` | **3.2693** | 20.0 | 524.9 | 0 |
| `BF16_Master_RNE_Swamp` | `3.2995 ± 0.0567` | **`+0.0302`** | 3.3098 | 19.0 | 546.8 | 0 |
| **`BF16_Master_Kahan_CGD`** | **`3.2690 ± 0.0610`** | **`-0.0003`** | **3.2832** | **19.0** | **556.3** | 0 |
| `BF16_Master_PhiloxSR` | `3.2695 ± 0.0614` | `+0.0002` | **3.7720** (`+0.503`) | 8.0 | 1,359.7 | 0 |
| `BF16_Compute_FP32Master` | `3.2690 ± 0.0612` | `-0.0003` | **3.2690** | 20.0 | 524.1 | 0 |
| `FP8_E4M3_E5M2` | `3.2738 ± 0.0608` | `+0.0045` | 3.6254 | 10.0 | 1,092.1 | 6,954 |
| `MXFP6_E3M2_Block32` | `3.2767 ± 0.0513` | `+0.0074` | 3.6116 | 10.0 | 1,100.4 | 2,087,632 |
| `MXFP4_E2M1_RNE` | `3.3293 ± 0.0462` | **`+0.0600` (P4 FAIL)** | 3.7264 | 9.0 | 1,205.8 | 66,574,014 |
| `MXFP4_E2M1_PhiloxSR` | `3.3613 ± 0.0438` | **`+0.0920` (P4 FAIL)** | 4.2011 | 6.0 | 1,824.3 | 66,427,603 |
| `RoleHetero_BCIR_FP` | `3.2793 ± 0.0548` | `+0.0100` | 3.5030 | 11.0 | 952.2 | 2,957 |

**Key findings (`MPAT CGD` & `BCIR-FP` §2E/P5):**
1. **`BF16_Master_RNE` suffers `+0.0302` nat cosine-tail update swamping**, which **`MPAT CGD` (`BF16_Master_Kahan_CGD`) eliminates 100.0% (`ΔCE = -0.0003`)** while running **`2.44×` faster** than software `BF16_Master_PhiloxSR` (`556 ms` vs `1,360 ms`, equal-wall-time `3.283` vs `3.772`).
2. **`MXFP4_E2M1_PhiloxSR` degrades `eqTok CE` by `+0.032` nats over `MXFP4_E2M1_RNE`**, empirically confirming `BCIR-FP` §2E: SR removes bias in **accumulator/master updates**, whereas injecting SR variance onto ultra-coarse 4-bit forward operands amplifies gradient variance.

---

## 3. Full 17-Format 400M PTQ Atlas vs True `FP64` Oracle, Role Sensitivity & 20L `IWI5` (`Stage 3`)

![Figure 3: 400M 17-Format PTQ Atlas & Role Sensitivity Law](figures/fig3_400m_17fmt_and_role_sensitivity.png)

Evaluated on the live-trained `405.055M` checkpoint against an exact on-the-fly **`IEEE binary64` (`FP64`) oracle** (`results/stage3_400m_17fmt_sweep.csv`, `results/stage3_400m_role_sensitivity.csv`):

- **`FP32` vs True `FP64` Oracle at 405.055M:** `max_logit_diff = 1.68e-5`, `KL = 2.05e-12`.
- **16-bit (`772.6 MiB`):** `FP16_RNE` (`KL_f64 = 2.30e-7`, `100%` top-1) is **`72×` tighter** than `BF16_RNE` (`KL_f64 = 1.65e-5`, `100%` top-1).
- **8-bit (`~400 MiB`):** `MXINT8` (`KL_f64 = 3.37e-4`, `100%` top-1) and `BCIRQ8_v1` (`KL_f64 = 3.39e-4`, `97.9%` top-1) beat `MXFP8_E4M3` (`KL_f64 = 4.93e-3`) by **`14.6×`**, while `MXFP8_E5M2` (`ΔCE = +0.04435`) **FAILS P4**.
- **6-bit OCP MX (`301.8 MiB`) — Mantissa Dominates Block-Scaled Weights:** **`MXFP6_E2M3` (`KL_f64 = 4.43e-3`, `ΔCE = +0.00627`, `95.8%` top-1, P4 PASS)** beats `MXFP8_E4M3` at `24%` fewer bytes, while `MXFP6_E3M2` (`KL_f64 = 1.49e-2`, `ΔCE = +0.04428`) **FAILS P4**.
- **Why P4 Must Co-Gate `KL_f64` & Top-1 Alongside `ΔCE`:** `MXFP4_E2M1` shows `ΔCE = -0.05561` on the lightly trained checkpoint due to norm-shrinkage regularization, **yet suffers `KL_f64 = 6.92e-2` and flips `22.9%` of top-1 predictions (`77.1%` agreement)**.
- **Per-Role Sensitivity Law (`405.055M`):** Compressing one role at a time reveals **`Embed_and_Head` (`0.79M`, only `0.19%` of params) is `103.7×` more sensitive per parameter than `MLP_SwiGLU_20L` in `MXFP4` (`KL/M = 2.03e-2` vs `1.96e-4`) and `94.3×` in `COMP-1`**, while `MLA_GlobalAnchor_5L` is `2.1×–6.3×` more sensitive per parameter than `GDN2_Recurrent_15L`.
- **`COMP-1 + Data-Free IWI5` Depth-Scaling Confirmed at 20L `400M` (`210.6 MiB`, `4.36 bpw`):**
  - `COMP1_Raw_PTQ`: `CE = 4.56668` (`ΔCE = +0.28267`, `PPL = 96.225`).
  - **`COMP1_Plus_IWI5_RMS` (`0` training, 4 B/matrix, `mean_gamma = 1.1514`):** `CE = 4.51412` (`ΔCE = +0.23011`, `PPL = 91.297`) → **`-0.05256` nats / `-4.93` PPL FREE recovery (`18.6%` of PTQ gap)**, extending the monotonic depth-scaling law **`4L (-0.008) → 12L (-0.023) → 16L (-0.030) → 20L (-0.0526 nats)`**.

---

## 4. `BCIR-FP` §7 Experiments A–D, `MPAT` & `AEDACI` Validation (`Stage 4`)

### Experiment A: Smart Tensor (`NEC-Net`) vs Deterministic `IWI5` & `Det-SVD` (`results/stage4_expA_necnet_ood.csv`)

![Figure 4: Exp A Smart Tensor NEC-Net vs Deterministic IWI5 & SVD Residual (In-Dist vs OOD)](figures/fig4_expA_necnet_vs_deterministic_ood.png)

On real trained `400M` Layer 0 (`w1`) & Layer 18 (`w2`) `512×512` MLP blocks quantized to `MXFP4` and `COMP-1`:
- **In-Distribution (WikiText-2):** Matched-byte `NEC-Net r=16` (`64 KiB`) cuts `MXFP4` relative L2 error **`2.35×`** (`0.1172 → 0.0499`) and `COMP-1` **`2.38×`** (`0.5125 → 0.2154`), beating matched-byte `Det-SVD r=16` (`0.1114` / `0.4830`).
- **OOD Stress Failure (`BCIR-FP` §1/§7 Exp A Confirmed):**
  - Under **Laplace heavy tails**, `NEC-Net` blows up to **`0.1674`** (`MXFP4`, **`+42%` worse than raw uncompensated `Base 0.1177`!**) and **`0.6276`** (`COMP-1`, `+22%` worse than `Base 0.5136`).
  - Under **`20×` outlier channels**, `NEC-Net` degrades to **`0.1295`** (`L0 MXFP4` vs `Base 0.1172`) and **`0.5742`** (`L18 COMP-1` vs `Base 0.5143`), while **`Det-SVD r=16` (`0.1107` / `0.4802`) and 4-byte `IWI5` (`0.4802`) remain strictly improving and exact under `5×` scale shifts (`0.1114 → 0.1114`)**.
- **Verdict:** Learned `NEC-Net` corrections MUST remain outside BCIR's deterministic proof boundary and never replace certified arithmetic.

### Experiment B: `MPAT` Conservative Propagation vs `BCIR` Exact Global Pareto DAG (`results/stage4_expB_400m_pareto_dag.csv`)

![Figure 5: Exp B Real 405.1M 20-Layer DAG Exact Pareto vs Conservative MPAT](figures/fig5_expB_mpat_400m_pareto_dag.png)

Invoking `bcir.kbcir.precision_contracts.propagate_precision` vs `optimize_precision_pareto` directly on the real 20-layer `405.055M` sensitivity DAG across 7 tolerance budgets (while injecting uncertifiable stochastic `Philox-SR` and predicted `NEC-Net` distractors, **`100%` rejected by the proof boundary**):
- **`BCIR Exact Pareto` beats BOTH Uniform (`-5.8%` to `-21.2%`) AND `MPAT Conservative` (`-6.8%` to `-15.7%`)** in **`64–346 ms`**:
  - `T4_MXFP8_Budget` (`τ = 8.625`): Uniform `397.6 MiB`, MPAT Conservative `397.3 MiB`, **`BCIR Pareto = 334.8 MiB` (`-15.7%` vs Conservative, `-15.8%` vs Uniform)** (`BCIRQ8:8, MXFP6:10, MXFP4:2`).
  - `T5_Mid_MX8_MX6` (`τ = 11.216`): Uniform `397.6 MiB`, MPAT Conservative `360.9 MiB`, **`BCIR Pareto = 313.1 MiB` (`-13.2%` vs Conservative, `-21.2%` vs Uniform)**.
  - `T7_Relaxed_MX4` (`τ = 22.826`): Uniform `301.2 MiB`, MPAT Conservative `282.3 MiB`, **`BCIR Pareto = 238.5 MiB` (`-15.5%` vs Conservative, `-20.8%` vs Uniform)** (`MXFP4:13, MXFP6:7`).

### Experiments C & D: `AEDACI` Safe-Boundary Guard, Compensated Reductions, `CGD` Swamping & Verifier-Gated Selector

![Figure 6: Exp C & D AEDACI Guard, Compensated Reductions, CGD Swamping & Verifier-Gated Selector](figures/fig6_expC_D_aedaci_compensated_cgd.png)

- **Exp C1 (`results/stage4_expC1_dot_conditioning.csv`, $N=4096, \kappa \in [1, 10^8]$):** Naive FP32 explodes to **`4,640%` (`46.4`) relative error** at $\kappa = 10^8$; Kahan FP32 cuts error `31,700×` (`1.46e-3`); **Neumaier FP32, Ozaki-2 EFT, and AEDACI Guard (`κ ≥ 1e3 → FP64`) all reach `0.00e+00`**.
- **Exp C2 (`results/stage4_expC2_wedge_aedaci.csv`, 2D Wedge $c=10^6$, `200K` trials, `gram_thresh = 2e-3`):**
  - Escalation accurately tracks true ill-conditioning (`0.0% → 0.11%`, `1.0% → 1.09%`, `5.0% → 5.06%`, `50.0% → 50.04%`, `100.0% → 99.98%`) and cuts max residual **`8,500×–470,000×`** (`8.70e-2 → 1.85e-7` at `0.5%–2%`; `1.02e-1 → 1.20e-5` at `100%`).
  - **Critical hardware-honesty finding:** On scalar x86-64 CPUs where `FP64` runs at `3.5–4.0 ns/op` (faster than `FP32` due to zero double↔float conversion overhead), a per-op conditional AEDACI branch (`6.5–18.8 ns/op`, peaking at 50% branch misprediction) is **slower than Always-FP64 (`0.21×–0.86×`)**. Therefore, BCIR should use **Always-FP64 directly for scalar x86-64 wedge/Gram ops** and reserve conditional AEDACI escalation for **tile/block-amortized SIMD/GPU/NPU kernels** where `FP64` carries a `2×–64×` throughput penalty.
- **Exp C3 (`results/stage4_expC3_cgd_swamping.csv`, `10,000` steps):** `BF16-RNE` hits **`100.0%` update stall** for every step ratio $\le 10^{-3}$ (accumulating `10.0` drift), while **`BF16+Kahan` (`MPAT CGD`) achieves `0.00e+00` to `1.7e-3` error** (beating `BF16+Philox-SR` by `10×–10^6×`).
- **Exp D (`results/stage4_expD_verifier_gated_selector.csv`, `100` held-out real `400M` matrices):**
  - `Tight_MX8_Boundary` (`τ = 0.0311`): Unverified ML leaks **`26/100` (`26.0%`) contract violations**; BCIR Verifier-Gated vetoes all `26` → **`0%` violations** at `199.3 MiB` vs `201.2 MiB` Uniform (`Oracle = 198.2 MiB`).
  - `Mid_MX6_Boundary` (`τ = 0.0546`): Unverified ML leaks **`27/100` (`27.0%`) violations**; BCIR Verifier-Gated vetoes all `27` → **`0%` violations** while **saving `11.3%` storage (`173.3 MiB` vs `195.3 MiB` Uniform)**.
  - `OOD_Outlier12x_Stress` (`τ = 0.0300`, 15% of matrices spiked 12×): Unverified ML leaks **`2/100` (`2.0%`) violations**; BCIR Verifier-Gated catches both → **`0%` violations**.

---

## Reproducibility

```bash
# Prerequisites: gcc/clang, Python 3.11+ with numpy, matplotlib, pyarrow, and BCIR repo checked out
python3 src/stage0_gate0_verify.py
python3 src/stage1_400m_atlas_and_packed_decode.py
python3 src/stage2_400m_and_10m_training_frontier.py   # or --part {400m_a,400m_b,400m_c,10m_a,10m_b}
python3 src/stage3_400m_ptq_role_sensitivity_iwi5.py
python3 src/stage4_bcir_fp_mpat_aedaci_experiments.py
python3 src/generate_figures_and_manifest.py
```

All 32 source, CSV, JSON, and 300-DPI PNG artifacts are SHA-256 pinned in [`results/MANIFEST.json`](results/MANIFEST.json).
