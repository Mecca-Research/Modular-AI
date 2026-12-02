# BCIR-FP 400M Floating-Point, OCP MX v1.0, MPAT & AEDACI Empirical Study

Bare-metal ISO C11 (`AVX2` + `FMA` + `F16C`, `-ffp-contract=off`, `-Werror`) floating-point, microscaling, numerical-stability, and verifier-gated approximation study scaled to **`405.055M` parameters (`BCIR-Arch7d-400M`, 20L: 15× GDN-2 + 5× MLA, $d=1536, h=24, ff=2368, d_c=256$)** alongside a parameter-matched **`GQA_Full-400M` (`405.985M`)** control and **multi-seed `10M`** complete learning trajectories.

All stochastic rounding links directly against BCIR `origin/main`'s freestanding `Philox4x32-10` counter-based PRNG (`runtime/c/bcir_rng.{h,c}`), and the 20-layer 400M DAG optimization experiments invoke BCIR's pure-Python exact rational contract planner (`bcir/kbcir/precision_contracts.py`, Phases NC-1 through NC-4).

---

## 0. Provenance & Gate-0 Verification (`results/stage0_gate0_verify.json`)

- **Host:** Intel Xeon CPU @ 2.30 GHz (2 physical cores, `AVX2` + `FMA` + `F16C`, Linux 6.18.57 x86_64)
- **Production Compiler:** `cc` (GCC 13.3.0), `-std=c11 -O3 -mavx2 -mfma -mf16c -ffp-contract=off -fno-math-errno -Wall -Wextra -Wpedantic -Werror`
- **Sanitizer Audit:** **Clang 23.1.6** with `-fsanitize=address,undefined -Werror` → **`PASS` (`0` leaks, `0` UB across all 17 formats, reductions, AEDACI guards, exact reverse-mode AD training, COMP-1, whole-layer sensitivity, and all 8 stateful packed decode formats)**
- **Format Oracle (`17/17` formats verified):** `FP64`, `FP32`, `BF16` (`RNE`/`SR`), `FP16` (`RNE`/`SR`), `FP8_E4M3` (`RNE`/`SR`), `FP8_E5M2`, OCP MX v1.0 (`MXFP8_E4M3`, `MXFP8_E5M2`, `MXFP6_E3M2`, `MXFP6_E2M3`, `MXFP4_E2M1` `RNE`/`SR`, `MXINT8` — strict 32-element blocks, `E8M0` scale), and `BCIRQ8_v1` (1-byte `int8` + 2-byte `int16` group-32 exponent = `8.50 bpw`; verified exact $|w - \hat w| \le 2^{e-1}$, `max_bound_ratio = 0.999997` on normal weights and `0.847` on `3e38f`/`FLT_MAX` with `0` clips; nonfinite preservation and tiny-tensor `[1e-38f, 0, ...]` finite `double`-precision scaling verified across all `17/17` formats).
- **Counter-Addressed `Philox4x32-10` Stochastic Rounding & Exact Replay:**
  - `BF16-SR`: `858.3×` bias reduction over `BF16-RNE` (`-2.89e-3 → +3.37e-6` over `262,144` draws), **`0` chunked counter-replay bit diffs**.
  - `MXFP4-SR`: `364.6×` bias reduction over `MXFP4-RNE` (`-0.180 → -4.94e-4`).
  - Stable per-`(step, layer, tensor)` stream addressing replays identical SR draws across forward, layer-checkpoint rematerialization, and backward `dX`.
- **Unified Forward, Exact Mixer AD, Stateful Decode & Determinism (`Arch7d_Mini` & `GQA_Mini`):**
  - `1T == 2T` bitwise determinism: **`0` forward bit diffs**, **`0` training bit diffs**.
  - `train_step(lr=0)` vs `eval_seq` CE diff: **`0.0e+00`** (identical shared `forward_layer_f32` including `Canon-AC` and `MLA` per-head QK-Norm).
  - **Central finite-difference gradient check** across EVERY parameter role (`tok_emb`, `norm1`, `norm2`, `canon_tap0/1`, `GDN-2` BPTT + `wa1/wa2/wb1/wb2`, `MLA` + QK-Norm + `G1`, `GQA`, `MLP`, `final_norm`, `lm_head`): `Arch7d_Mini` **cosine = `0.9999995`**, `max_rel_err = 0.00364` across `29` roles (within the `0.5 ULP_BF16 = 0.0039` gradient-storage floor); `GQA_Mini` **cosine = `0.9999998`**, `max_rel_err = 0.00247` across `18` roles.
  - **Stateful packed `FP32` decode vs `bcir_fp_model_eval(FP32)`:** max abs logit diff = **`4.77e-7` (`Arch7d_Mini`) / `0.0e+00` (`GQA_Mini`)** (`top1_match = 1`), actual runtime cache allocations match the atlas accessors **byte-for-byte** (`Arch7d_Mini`: `128 B/tok` compressed latent cache, `57,344 B` recurrent+Canon-AC state; `GQA_Mini`: `2,048 B/tok`, `8,192 B`), and sub-BF16 auxiliary-weight perturbation witnesses (`packed_bf16_aux_weight_diff = 0.019933` / `0.013892`) prove `norm1`/`norm2`/`canon`/`bg1`/`wa1..wb2`/`final_norm` are decoded exclusively from packed storage.
  - **Guard, role-quantizer & APT escalation witnesses:** Kahan+AEDACI RMSNorm escalates `72/72` extreme `1e20f` norms (`0` nonfinites) AND replays wide-precision `double` statistics in `rmsnorm_bwd_f32` (`final_norm` max grad = `0.0845`, strictly nonzero `L0.norm1` grad, `0` nonfinites); `bcir_fp_model_quantize_weights_by_role` verifies `100%` parameter coverage (`n_elems == n_params`); MPAT APT escalates `act_fmt`/`grad_fmt` alongside `layer_fmts` (`0` FP16 subnormals after FP32 escalation).
  - True `FP64` vs `FP32` forward logits: max abs diff `3.64e-6` (`Arch7d_Mini`) / `1.91e-6` (`GQA_Mini`).

---

## 1. 400M Bare-Metal Sizing Atlas & Stateful Packed-Storage Decode (`Stage 1`)

![Figure 1: 400M Bare-Metal Sizing Atlas & True Packed-Storage Decode](figures/fig1_400m_atlas_and_packed_decode.png)

### 400M Memory & 128K Context Atlas (`results/stage1_400m_sizing_atlas.csv`)

`COMP-1` deployment footprints account for the exact physical 2-bitmap Dual-SVID representation (`2` full 1-bit sign bitmaps + `2(r+c)+2` FP16 scales per MLP matrix) plus `BCIRQ8_v1` (`8.50 bpw`) on non-MLP roles. For `BCIR_Arch7d_400M_NoPE` and `GQA_Full_400M`, the KV and recurrent/Canon-AC state columns are asserted byte-for-byte equal to the live decoder buffers allocated in `bcir_fp_model_packed_decode_bench` (`BCIR_Arch7d_400M_RoPE` is an analytical sizing row adding `32` decoupled RoPE dimensions per MLA layer):

| Model | Params (M) | MLP Share | FP32 Weights | FP32 AdamW | AdaBF16 Train | COMP-1 Deploy (2-Bitmap) | KV B/tok | 128K Context State | COMP-1 + 128K |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`BCIR_Arch7d_400M_NoPE`** | **405.055** | 53.9% | 1,545.2 MiB | 6,180.7 MiB | **2,323.9 MiB** | **242.2 MiB (6.38×)** | **5,120 B/t** | **646.1 MiB** | **888.3 MiB** |
| **`BCIR_Arch7d_400M_RoPE`** | 405.547 | 53.8% | 1,547.0 MiB | 6,188.2 MiB | 2,326.7 MiB | 242.7 MiB (6.37×) | 5,760 B/t | 726.1 MiB | 968.8 MiB |
| `GQA_Full_400M` | 405.985 | 72.6% | 1,548.7 MiB | 6,194.8 MiB | 2,329.3 MiB | 183.9 MiB (8.42×) | 40,960 B/t | **5,120.5 MiB (7.93×)** | **5,304.4 MiB** |

### True Stateful Latent-Cache Packed-Storage 400M Single-Token Decode (`results/stage1_400m_packed_decode.csv`)

Every candidate stores **100% of model weights** (embeddings, norms, `Canon-AC`, `MLA` `bg1`, `GDN-2` `wa1`/`wa2`/`wb1`/`wb2`, and all linear projections — never referencing `FP32` master weights during decode) in its counted packed physical byte representation, executes the **complete stateful autoregressive decoder** with **true compressed MLA latent caching (`mla_c_cache[5][T][256] = 5,120 B/tok`, zero expanded K/V cache; on-the-fly `W_uk`/`W_uv` latent reconstruction + per-head QK-Norm + `G1` gate)**, `GDN-2` recurrent state (`15` layers) + `Canon-AC` ring buffer (`20` layers, `6.09 MiB` total), and compares final-token logits directly against `bcir_fp_model_eval(..., FP32)` (`2` threads, `AVX2` + `FMA` + `F16C`):

| Model | Format | BPW | Packed MiB | ms/tok | tok/s | vs FP32 | Eff. GiB/s | KL vs FP32 | Top-1 Match |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `Arch7d-400M` | `FP32` | 32.00 | 1,545.2 | 118.59 | 8.43 | 1.00× | 12.72 | `0.00e+00` | 1 |
| `Arch7d-400M` | **`FP16_RNE` (hw F16C)** | 16.00 | 772.6 | **87.29** | **11.46** | **1.36×** | 8.64 | **`3.51e-06`** | **1** |
| `Arch7d-400M` | `BF16_RNE` | 16.00 | 772.6 | 87.76 | 11.39 | 1.35× | 8.60 | `2.35e-04` | **1** |
| `Arch7d-400M` | `MXINT8` | 8.25 | **398.4** | 137.98 | 7.25 | 0.86× | 2.82 | `4.80e-03` | 0 |
| `Arch7d-400M` | **`BCIRQ8_v1`** | 8.50 | **410.4** | 147.46 | **6.78** | **0.80×** | 2.72 | `4.57e-03` | 0 |
| `Arch7d-400M` | `FP8_E4M3` (SW unpack) | 8.00 | 386.3 | 280.86 | 3.56 | 0.42× | 1.34 | `4.18e-02` | 0 |
| `Arch7d-400M` | `MXFP8_E4M3` (SW unpack) | 8.25 | 398.4 | 348.98 | 2.87 | 0.34× | 1.11 | `6.23e-02` | 1 |
| `Arch7d-400M` | `MXFP4_E2M1` (SW unpack) | 4.25 | 205.2 | 1,386.08 | 0.72 | 0.09× | 0.14 | `4.64e-01` | 0 |
| `GQA_Full-400M` | `FP32` | 32.00 | 1,548.7 | 102.25 | 9.78 | 1.00× | 14.79 | `0.00e+00` | 1 |
| `GQA_Full-400M` | `BF16_RNE` | 16.00 | 774.4 | **77.82** | **12.85** | **1.31×** | 9.72 | `3.93e-05` | 1 |
| `GQA_Full-400M` | `FP16_RNE` (hw F16C) | 16.00 | 774.4 | 78.70 | 12.71 | 1.30× | 9.61 | **`5.30e-07`** | 1 |
| `GQA_Full-400M` | `BCIRQ8_v1` | 8.50 | 411.4 | 126.27 | 7.92 | 0.81× | 3.18 | `7.03e-04` | 1 |
| `GQA_Full-400M` | `MXFP4_E2M1` (SW unpack) | 4.25 | 205.7 | 1,320.13 | 0.76 | 0.08× | 0.15 | `1.33e-01` | 0 |

**Key takeaway (`BCIR-FP` §2D / §4):** With 100% packed weights and true compressed latent-cache MLA decoding (`5,120 B/tok`), hardware-accelerated **`FP16_RNE` (`F16C`)** delivers **1.36×** (`Arch7d-400M`, `11.46 tok/s`) to **1.30×** (`GQA_Full-400M`, `12.71 tok/s`) real stateful decode speedup at **`67×` tighter KL divergence than `BF16`**, and **`BCIRQ8_v1` (`8.50 bpw`, `410.4 MiB`)** cuts weight storage **`3.77×`** at `0.80×–0.81×` FP32 speed. Conversely, software-emulated `FP8`/`MXFP8`/`MXFP4` on an AVX2 host lacking native `FP8`/`FP4` tensor cores are **`2.4×–11.7×` slower** than `FP32`, proving format selection MUST be hardware-qualified.

---

## 2. Live 400M & Multi-Seed 10M Training Frontier (`Stage 2`)

![Figure 2: Live 400M Training Frontier & Multi-Seed 10M Trajectories](figures/fig2_400m_10m_training_frontier.png)

### Live Bare-Metal `405.055M` Mixed-Precision Training (`results/stage2_400m_training_frontier.csv`)

Executed with `TRAIN-OPT-11` layer-boundary checkpointing, exact reverse-mode AD through all 20 layers (`GDN-2` BPTT, `MLA` QK-Norm+`G1`, `Canon-AC`, `SwiGLU`), deterministic Philox SR counter replay, and bias-corrected `Adafactor-BF16Grad` (`2,324 MiB` persistent RAM; peak RSS `< 3.26 GiB`). Matched 4-step (`T = 32`, `lr = 1.5e-5`, `grad_clip = 1.0`, identical initial weights and batches) across all 9 policies + `GQA_Full-400M` (plus a 12-step `FP32_Ref` checkpoint exported for Stages 3–4):

| Policy (`BCIR-Arch7d-400M` unless noted) | Test CE (4st) | ΔCE vs FP32 | ms/step | tok/s | Overflow Clips | Underflows | Subnormals | Nonfinite |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `FP32_Ref` | 4.9267 | `+0.0000` | **10,085** | **3.17** | 0 | 0 | 0 | 0 |
| `BF16_RNE_Compute` | 4.9134 | `-0.0133` | 13,005 | 2.46 | 0 | 0 | 0 | 0 |
| `BF16_PhiloxSR_Compute` | 4.9188 | `-0.0079` | 42,538 | 0.75 | 0 | 0 | 0 | 0 |
| `FP16_RNE_Compute` | 4.9273 | `+0.0006` | 35,755 | 0.89 | 0 | **4,261** | **8,910,203** | 0 |
| `FP8_E4M3_E5M2` | 4.9290 | `+0.0023` | 42,628 | 0.75 | 146 | 14,582 | 203,570 | 0 |
| `MXFP8_E4M3_Block32` | 4.9637 | `+0.0370` | 42,526 | 0.75 | 17,672,264 | 8,233 | 115,241 | 0 |
| `MXFP4_E2M1_RNE` | 5.0716 | **`+0.1449`** | 48,489 | 0.66 | **51,349,255** | **134,361,964** | **260,885,657** | 0 |
| `MXFP4_E2M1_PhiloxSR` | 4.8673 | `-0.0594` | 80,232 | 0.40 | 51,347,804 | 134,036,153 | 260,293,787 | 0 |
| **`RoleHetero_BCIR_FP`** | **4.8530** | **`-0.0737`** | 28,484 | 1.12 | 10,029,365 | **4,604** | 62,165 | 0 |
| `GQA_Full_400M` (FP32 control) | 5.1240 | **`+0.1973`** | 8,854 | 3.61 | 0 | 0 | 0 | 0 |

With exact mixer AD active across all 20 layers: (1) **`RoleHetero_BCIR_FP` (`4.8530`, `PPL = 128.13`) achieves the best held-out CE across all 9 policies** while cutting underflows/subnormals `> 40%` vs uniform `MXFP8`; and (2) **`BCIR-Arch7d-400M` (`4.9267`, `PPL = 137.93`) beats parameter-matched `GQA_Full-400M` (`5.1240`, `PPL = 168.00`) by `-0.1973` nats** while cutting 128K context state **`7.93×`**.

> **Honesty note (`BCIR-FP` P5):** 4-to-12-step 400M training (`128–384` tokens on `405M` params) validates live bare-metal memory envelopes, exact AD numeric exception counts (`8.91M` FP16 subnormals; `446.6M` MXFP4 clip/underflow/subnormal events), and early optimization stability — it is **not** a compute-optimal Chinchilla pretraining curve. Complete multi-seed equal-token vs equal-wall-time qualification is measured at `10M` below.

### Multi-Seed `10M` Cosine Trajectories: Equal-Token vs Equal-Wall-Time (`results/stage2_10m_multiseed_trajectories.csv`)

2 seeds (`42, 137`), 20 steps × `T = 128` (`2,560` tokens/seed), cosine LR `4e-4 → 4e-5`. Equal-wall-time checkpoints strictly evaluate the **last checkpoint whose cumulative time fits within `<=` the `FP32_Ref` wall budget**:

| Policy (`10M` Arch7d) | Eq-Token CE (mean ± std) | ΔCE (Eq-Tok) | Eq-Wall-Time CE (≤ budget) | Eq-Time Steps | ms/step | Underflows |
|---|---:|---:|---:|---:|---:|---:|
| `FP32_Ref` | `3.1073 ± 0.0734` | `+0.0000` | **3.1063** | 19.5 | 752.5 | 0 |
| `FP32_Kahan_CGD` | `3.1073 ± 0.0734` | `-0.0000` | 3.1524 | 17.0 | 857.7 | 0 |
| `BF16_Master_RNE_Swamp` | `3.1105 ± 0.0778` | `+0.0032` | 3.4844 | 12.0 | 1,271.0 | 0 |
| **`BF16_Master_Kahan_CGD`** | `3.1088 ± 0.0740` | `+0.0015` | **3.1598** | **15.5** | **941.1** | 0 |
| `BF16_Master_PhiloxSR` | `3.1055 ± 0.0710` | `-0.0018` | **4.2855** (`+1.178`) | 7.5 | 1,885.6 | 0 |
| `BF16_Compute_FP32Master` | `3.1084 ± 0.0741` | `+0.0012` | 3.1673 | 17.0 | 866.0 | 0 |
| `FP8_E4M3_E5M2` | `3.1042 ± 0.0620` | `-0.0031` | 3.5270 | 9.0 | 1,605.8 | 3,396 |
| `MXFP8_E4M3_Block32` | `3.0905 ± 0.0569` | `-0.0168` | 3.5626 | 9.0 | 1,609.8 | 2,009 |
| `MXFP4_E2M1_RNE` | `3.0937 ± 0.0748` | `-0.0136` | 3.7345 | 9.0 | 1,666.3 | 32,590,389 |
| `MXFP4_E2M1_PhiloxSR` | `3.1269 ± 0.0716` | **`+0.0197`** | 4.7075 | 5.5 | 2,445.4 | 32,497,685 |
| **`RoleHetero_BCIR_FP`** | **`3.0931 ± 0.0629`** | **`-0.0142`** | **3.3693** | **12.0** | **1,198.4** | **1,076** |

**Key findings (`MPAT CGD` & `BCIR-FP` §2E/P5):**
1. **`BF16_Master_Kahan_CGD` (`MPAT CGD`)** cuts BF16 master drift while running **`2.00×` faster** than software `BF16_Master_PhiloxSR` (`941 ms` vs `1,886 ms`, strictly-within-budget equal-wall-time `3.1598` vs `4.2855` and `3.4844` for `BF16_Master_RNE`).
2. Even with exact forward/backward Philox-SR counter replay, **`MXFP4_E2M1_PhiloxSR` degrades `eqTok CE` by `+0.0333` nats over `MXFP4_E2M1_RNE` (`3.1269` vs `3.0937`)**, confirming `BCIR-FP` §2E: SR removes bias in **master updates** (`BF16_Master_PhiloxSR`: `-0.0050` nats vs `BF16_Master_RNE`), whereas injecting SR variance onto coarse 4-bit forward operands hurts converged CE.
3. **`RoleHetero_BCIR_FP`** delivers the strongest sub-16-bit equal-wall-time CE (`3.3693` at `12.0` steps) with `30,000×` fewer underflows than `MXFP4`.

---

## 3. Full 17-Format 400M PTQ Atlas vs True `FP64` Oracle, Isolated Role Sensitivity & 20L `COMP-1` (`Stage 3`)

![Figure 3: 400M 17-Format PTQ Atlas & Role Sensitivity Law](figures/fig3_400m_17fmt_and_role_sensitivity.png)

Evaluated on the live-trained `405.055M` checkpoint (`T = 128`, `T_f64 = 48`) against an exact on-the-fly **`IEEE binary64` (`FP64`) oracle** (`results/stage3_400m_17fmt_sweep.csv`, `results/stage3_400m_role_sensitivity.csv`), quantizing **100.00% (`405,055,232 / 405,055,232`) of parameters per tensor by role** (including `norm1`, `norm2`, `canon`, `bg1`, `wa1`/`wa2`/`wb1`/`wb2`, and `final_norm`) via `bcir_fp_model_quantize_weights_by_role` so every row's evaluated model matches its exact accounted `artifact_mib` and `bpw`:

- **`FP32` vs True `FP64` Oracle at 405.055M:** `max_logit_diff = 1.23e-5`, `KL = 1.46e-12` (`100.0%` top-1).
- **16-bit (`772.6 MiB`):** `FP16_RNE` (`KL_f64 = 6.70e-7`, `100.0%` top-1) is **`61×` tighter** than `BF16_RNE` (`KL_f64 = 4.06e-5`, `97.9%` top-1).
- **8-bit (`~400 MiB`):** `MXINT8` (`398.4 MiB`, `KL_f64 = 9.12e-4`, `93.8%` top-1) and `BCIRQ8_v1` (`410.4 MiB`, `KL_f64 = 9.43e-4`, `93.8%` top-1, **`0` overflow clips**) beat `MXFP8_E4M3` (`KL_f64 = 1.48e-2`, `4.46M` overflow clips) by **`16.0×`** and beat `MXFP8_E5M2` (`5.90e-2`) by **`64×`**.
- **6-bit OCP MX (`301.8 MiB`) — Mantissa Dominates Block-Scaled Weights:** **`MXFP6_E2M3` (`KL_f64 = 1.19e-2`, `91.7%` top-1)** beats `MXFP8_E4M3` (`1.48e-2`, `87.5%` top-1) at `24%` fewer bytes, and beats `MXFP6_E3M2` (`5.90e-2`) by **`5.0×`**.
- **Co-Gated P4 Qualification (`p4_cogated_pass`: $|\Delta\text{CE}| \le 0.04$, $\text{KL}_{f64} \le 0.01$, $\text{top-1} \ge 90\%$, `0` nonfinites) vs CE-Only (`p4_ce_only_pass`):** On this lightly trained 12-step checkpoint, norm-shrinking low-bit formats act as logit temperature damping so `MXFP4_E2M1` (`ΔCE = -0.3464`) and `MXFP4_E2M1_SR` (`ΔCE = -0.4392`) pass a naive one-sided CE-only check (`p4_ce_only_pass = True`) **yet fail `p4_cogated_pass` with severe distribution divergence (`KL_f64 = 0.234` / `0.608`, flipping `22.9%`–`31.2%` of top-1 predictions)**. Under co-gated P4, **exact 8/22 evaluated configurations pass (`FP64_Oracle`, `FP32`, `FP16_RNE`, `FP16_SR`, `BF16_RNE`, `BF16_SR`, `MXINT8`, `BCIRQ8_v1`)**, while all zero-shot PTQ `FP8`/`MXFP8`/`MXFP6`/`MXFP4`/heterogeneous/`COMP-1` configs fail and require QAT or calibration.
- **Isolated Per-Role Sensitivity Law (`405.055M`, 100% of selected role quantized, non-selected roles preserved in `FP32`):**
  - **`Embed_and_Head` (`0.79M`, `0.19%` of params)** is **`112.4×` more sensitive per parameter than `MLP_SwiGLU_20L` in `MXFP4` (`KL/M = 6.88e-2` vs `6.12e-4`) and `475.1×` more sensitive in `COMP-1` (`|ΔCE|/M = 0.5069` vs `0.00107`; `KL/M = 1.35` vs `9.37e-3` = `144×`)**.
  - `GDN2_Recurrent_15L` (`144.7M`) and `MLA_GlobalAnchor_5L` (`41.3M`) exhibit `0.27×` and `0.29×` the per-parameter `MXFP4` KL sensitivity of `MLP_SwiGLU_20L`.
- **Honest Negative Result on Uncalibrated 20L `COMP-1 + IWI5` (`242.2 MiB`, `5.02 bpw` exact 2-bitmap footprint):**
  - `COMP1_Raw_PTQ`: `CE = 5.14069` (`ΔCE = +0.24385`, `KL_f64 = 2.051`, `25.0%` top-1, `p4_cogated_pass = False`).
  - `COMP1_Plus_IWI5_RMS` (`mean_gamma = 1.1514`): `CE = 5.25524` (`ΔCE = +0.35840`, `KL_f64 = 2.113`, `14.6%` top-1, `p4_cogated_pass = False`) — **`+0.11455` nats WORSE** on this 12-step checkpoint! Restoring per-matrix Frobenius norm ($\gamma = 1.1514$) across 60 uncalibrated SwiGLU matrices over-sharpens noisy early-training logits (`max_abs_logit` `9.38 → 10.09`). **Takeaway:** data-free `IWI5` cannot be applied blindly at 20L depth; it MUST be validation-gated alongside QAT or logit temperature calibration.

---

## 4. `BCIR-FP` §7 Experiments A–D, `MPAT` & `AEDACI` Validation (`Stage 4`)

### Experiment A: Smart Tensor (`NEC-Net`) vs Deterministic `IWI5` & `Det-SVD` (`results/stage4_expA_necnet_ood.csv`)

![Figure 4: Exp A Smart Tensor NEC-Net vs Deterministic IWI5 & SVD Residual (In-Dist vs OOD)](figures/fig4_expA_necnet_vs_deterministic_ood.png)

On real trained `400M` Layer 0 (`w1`) & Layer 18 (`w2`) `512×512` MLP blocks quantized with the **exact deployed `MXFP4_E2M1` and 2-bitmap Dual-SVID `COMP1_DualSVID` (`bcir_fp_comp1_svid_matrix`)** C11 routines:
- **In-Distribution (WikiText-2):** Matched-byte `NEC-Net r=16` (`64 KiB`) cuts `MXFP4` relative L2 error **`2.30×`** (`0.1153 → 0.0500`) and deployed `COMP1_DualSVID` **`2.40×`** (`0.3643 → 0.1520` L0; `0.3600 → 0.1641` L18), beating matched-byte `Det-SVD r=16` (`0.1092` / `0.3365`).
- **OOD Stress Failure (`BCIR-FP` §1/§7 Exp A Confirmed):**
  - Under **Laplace heavy tails**, `NEC-Net` blows up to **`0.1671`** (`L0 MXFP4`, `+42%` worse than raw `Base 0.1178`) / **`0.2160`** (`L18 MXFP4`, `+84%` worse than `Base 0.1176`) and **`0.4598–0.5413`** (`COMP1_DualSVID`, `+28%–50%` worse than `Base 0.359–0.360`).
  - Under **`20×` outlier channels**, `NEC-Net` degrades to **`0.1284`** (`L0 MXFP4` vs `Base 0.1157`) and **`0.3844–0.4079`** (`COMP1_DualSVID` vs `Base 0.360–0.354`), while **`Det-SVD r=16` (`0.1083` / `0.3399` / `0.3263`) and 4-byte `IWI5` (`0.3611` / `0.3459`) remain strictly improving and exact under `5×` scale shifts (`0.1092 → 0.1092`, `0.3365 → 0.3365`)**.
- **Verdict:** Learned `NEC-Net` corrections MUST remain outside BCIR's deterministic proof boundary and never replace certified arithmetic.

### Experiment B: `MPAT` Conservative Propagation vs `BCIR` Exact Whole-Layer Pareto DAG (`results/stage4_expB_400m_pareto_dag.csv`)

![Figure 5: Exp B Real 405.1M 20-Layer Unclipped Empirical-Probe DAG](figures/fig5_expB_mpat_400m_pareto_dag.png)

Probing **complete residual layers** (`RMSNorm1 + Canon-AC + GDN-2/MLA mixer + RMSNorm2 + SwiGLU MLP`, advancing on the true full-model activation stream and quantizing ALL weights in layer $l$) and preserving the **exact unclipped measured layer amplification** (`lip_clipped = false`, including Layer 1 `1.7265` and Layer 2 `1.3718`, rounded up to exact rationals) to compare `bcir.kbcir.precision_contracts.propagate_precision` vs `optimize_precision_pareto` across 7 tolerance budgets (with `100%` of injected uncertifiable `Philox-SR` and `NEC-Net` distractors rejected by the proof boundary; explicitly scoped as an **empirical-probe calibration DAG** for planner comparison, not a worst-case global Lipschitz proof over unseen inputs):
- **`BCIR Exact Pareto` beats `MPAT Conservative` by `-11.9%` to `-16.7%` across ALL 7 budgets AND beats Uniform by up to `-27.4%`** in **`34–262 ms`**:
  - `T4_MXFP8_Budget` (`τ = 14.319`): Uniform `397.6 MiB`, MPAT Conservative `375.5 MiB`, **`BCIR Pareto = 313.9 MiB` (`-16.4%` vs Conservative, `-21.0%` vs Uniform)** (`BCIRQ8:6, MXFP6:10, MXFP4:4`).
  - `T5_Mid_MX8_MX6` (`τ = 18.675`): Uniform `397.6 MiB`, MPAT Conservative `342.2 MiB`, **`BCIR Pareto = 288.6 MiB` (`-15.7%` vs Conservative, `-27.4%` vs Uniform)** (`BCIRQ8:4, MXFP6:9, MXFP4:7`).
  - `T7_Relaxed_MX4` (`τ = 37.515`): Uniform `301.2 MiB`, MPAT Conservative `263.3 MiB`, **`BCIR Pareto = 224.7 MiB` (`-14.6%` vs Conservative, `-25.4%` vs Uniform)** (`BCIRQ8:1, MXFP6:2, MXFP4:17`).

### Experiments C & D: `AEDACI` Safe-Boundary Guard, Compensated Reductions, `CGD` Swamping & Full-Matrix Verifier-Gated Selector

![Figure 6: Exp C & D AEDACI Guard, Compensated Reductions, CGD Swamping & Verifier-Gated Selector](figures/fig6_expC_D_aedaci_compensated_cgd.png)

- **Exp C1 (`results/stage4_expC1_dot_conditioning.csv`, $N=4096, \kappa \in [1, 10^8]$):** Naive FP32 explodes to **`4,640%` (`46.4`) relative error** at $\kappa = 10^8$; Kahan FP32 cuts error `31,700×` (`1.46e-3`); **Neumaier FP32, Ozaki-2 EFT, and AEDACI Guard (`κ ≥ 1e3 → FP64`) all reach `0.00e+00`**.
- **Exp C2 (`results/stage4_expC2_wedge_aedaci.csv`, 2D Wedge $c=10^6$, `200K` trials, `gram_thresh = 2e-3`):**
  - Escalation accurately tracks true ill-conditioning (`0.0% → 0.11%`, `1.0% → 1.09%`, `5.0% → 5.06%`, `50.0% → 50.04%`, `100.0% → 99.98%`) and cuts max residual **`8,500×–470,000×`** (`8.70e-2 → 1.85e-7` at `0.5%–2%`; `1.02e-1 → 1.20e-5` at `100%`).
  - **Critical hardware-honesty finding:** On scalar x86-64 CPUs where `FP64` runs at `3.4–4.1 ns/op` (faster than `FP32` due to zero double↔float conversion overhead), a per-op conditional AEDACI branch (`6.2–17.4 ns/op`, peaking at 50% branch misprediction) is **slower than Always-FP64 (`0.22×–0.61×`)**. Therefore, BCIR should use **Always-FP64 directly for scalar x86-64 wedge/Gram ops** and reserve conditional AEDACI escalation for **tile/block-amortized SIMD/GPU/NPU kernels** where `FP64` carries a `2×–64×` throughput penalty.
- **Exp C3 (`results/stage4_expC3_cgd_swamping.csv`, `10,000` steps):** `BF16-RNE` hits **`100.0%` update stall** for every step ratio $\le 10^{-3}$ (accumulating `10.0` drift), while **`BF16+Kahan` (`MPAT CGD`) achieves `0.00e+00` to `1.7e-3` error** (beating `BF16+Philox-SR` by `10×–10^6×`).
- **Exp D (`results/stage4_expD_verifier_gated_selector.csv`, `100` held-out FULL contiguous `400M` matrices with intact 32-element MX block layout, live OOD feature re-extraction, and independent post-gate verification):**
  - `Tight_MX8_Boundary` (`τ = 0.0312`): Unverified ML leaks **`11/100` (`11.0%`) full-matrix violations**; BCIR Verifier-Gated vetoes all `11` → **`0/100` independent violations** at `198.0 MiB` vs `201.2 MiB` Uniform (`Oracle = 196.1 MiB`).
  - `Mid_MX6_Boundary` (`τ = 0.0546`): Unverified ML leaks **`7/100` (`7.0%`) full-matrix violations**; BCIR Verifier-Gated vetoes all `7` → **`0/100` independent violations** while **saving `22.5%` storage (`151.4 MiB` vs `195.3 MiB` Uniform, `Oracle = 148.2 MiB`)**.
  - `OOD_Outlier12x_Stress` (`τ = 0.0300`, 15% of full contiguous matrices spiked `12×` with live recomputed RMS/outlier-ratio/kurtosis features): Live feature extraction lets the Ridge surrogate self-escalate on most spiked matrices, yet it still leaks **`1/100` (`1.0%`) silent violation**; BCIR Verifier-Gated vetoes it → **`0/100` independent violations** (`201.2 MiB`, `Oracle = 200.6 MiB`).

---

## Reproducibility

```bash
# Prerequisites: gcc/clang, Python 3.11+ with numpy, matplotlib, pyarrow, and BCIR repo checked out
python3 src/stage0_gate0_verify.py
python3 src/stage1_400m_atlas_and_packed_decode.py
python3 src/stage2_400m_and_10m_training_frontier.py   # or --part {400m_a..e,10m_a,10m_b1,10m_b2}
python3 src/stage3_400m_ptq_role_sensitivity_iwi5.py   # or --part {p1,p2}
python3 src/stage4_bcir_fp_mpat_aedaci_experiments.py
python3 src/generate_figures_and_manifest.py
```

All 32 source, CSV, JSON, and 300-DPI PNG artifacts are SHA-256 pinned in [`results/MANIFEST.json`](results/MANIFEST.json).
