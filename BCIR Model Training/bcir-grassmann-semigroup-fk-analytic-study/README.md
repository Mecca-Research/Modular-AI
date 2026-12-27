# BCIR Grassmannian Wedge + A6_MPK32_WideGQA & Advanced Mathematical Architectures Study

**Host:** 2-core Intel Xeon Haswell-EP @ 2.30 GHz (AVX2, FMA, F16C, POPCNT; no AVX-512/AMX), 7.8 GiB RAM.
**Engine:** Pure ISO C11 + AVX2/FMA/F16C (`bcir_adv_math_engine.{h,c}` + `bcir_adv_train_cli.c` + `bcir_adv_math_bench.c`) linked against `BCIR/runtime/c/bcir_asm_avx2.c` and `bcir_tensor.c` (`-O3 -march=native -ffp-contract=off -Wall -Wextra -Werror`).
**Paired Baselines:** Reuses the exact frozen R0/K6 recall streams, BPE-4096 real-text shards, and trained checkpoints from `Mecca-Research/Modular-AI#257` (`0f12f9d6a302ffae5932adb40025ba15ca089180`).
**Complete Model Catalogs & Weights:** Full layer-by-layer specifications for all 12 architectures are in [`ARCHITECTURES.md`](ARCHITECTURES.md) (`results/model_architectures.json`), all 40 per-seed training runs are in [`FULL_MODEL_RUNS.md`](FULL_MODEL_RUNS.md) (`results/full_model_runs_catalog.json`), and all 40 trained `.kvckpt` checkpoints are archived under [`../checkpoints-2026-12/`](../checkpoints-2026-12/README.md).

## 1. Stage 1 Mandatory Verification Gate (100% PASS)

- **Bracewell Real-to-Real Radix-2 DHT (`N=16..256`):** FP64 oracle max error `1.59e-07`, involutory $H^2=I$ max error `2.98e-07` (`PASS`).
- **Kalman-BSDE Adjoint Step (`A6W_Triad`):** 1T==2T bitwise diff `0`, mean Kalman gain `0.2707` (`PASS`).

| Architecture | Non-Emb Params | FF | FD Probes | Gradcheck Cosine | Prefill vs Decode Max | 1T==2T Bit Diff | Verdict |
|---|---:|---:|---:|---:|---:|---:|:---:|
| `A6_MPK32_WideGQA` | 583,436 | 224 | 96 | `0.9999959` | `4.77e-07` | `0` | **PASS** |
| `A6W_IsoKV` | 597,830 | 224 | 96 | `0.9999986` | `5.96e-07` | `0` | **PASS** |
| `A6W_Triad` | 594,060 | 208 | 96 | `0.9999980` | `5.36e-07` | `0` | **PASS** |
| `A6W_CSD_Semigroup` | 595,084 | 208 | 160 | `0.9999936` | `4.77e-07` | `0` | **PASS** |
| `A6W_Poisson_Kernel` | 594,062 | 208 | 98 | `0.9999992` | `5.66e-07` | `0` | **PASS** |
| `A6W_Hartley_Poisson` | 591,884 | 240 | 112 | `0.9999926` | `4.17e-07` | `0` | **PASS** |

![Stage 1 Verification Gate and L1 Multi-Domain Breakdown](figures/fig6_stage1_verify_and_4x_extrap.png)

## 2. Track A: `A6_MPK32_WideGQA` + Grassmannian Wedge, `BCIR-CSD`, Poisson Attention & Hartley-Poisson

### 2.1 L1 Real-Text BPE-4096 Results (6L, `d=256`, `614.4K` tok, Matched Non-Emb Params)

| Architecture | Seeds | 4K F16 State (MiB) | Dev BPB | Test BCIR BPB | Test GPT BPB | 4x Extrap BPB | Train tok/s | 4K Decode tok/s | NaN |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `A1_GQA_B0` | 2 | 12.00 | **2.8628** ± 0.1083 | 2.9992 | 2.4855 | 2.8014 | 1941 | 104.6 | 0 |
| `A5_PyramidMLA` | 2 | 6.75 | **2.8833** ± 0.0460 | 3.0236 | 2.5097 | 2.8268 | 1593 | 97.3 | 0 |
| `A6_MPK32_WideGQA` | 2 | 3.10 | **2.8860** ± 0.0063 | 3.0089 | 2.4867 | 2.8248 | 1824 | 170.1 | 0 |
| `A7_CoDesign_Hybrid` | 2 | 3.44 | **2.8433** ± 0.0217 | 2.9623 | 2.4536 | 2.7821 | 1652 | 151.1 | 0 |
| `A6W_IsoKV` | 2 | 3.06 | **2.8447** ± 0.0011 | 2.9685 | 2.4464 | 2.7815 | 1942 | 191.2 | 0 |
| `A6W_Triad` | 2 | 2.06 | **2.8191** ± 0.0114 | 2.9407 | 2.4217 | 2.7531 | 1956 | 220.1 | 0 |
| `A6W_CSD_Semigroup` | 1 | 2.06 | **2.8369** | 2.9657 | 2.4598 | 2.7663 | 1874 | 209.3 | 0 |
| `A6W_Poisson_Kernel` | 1 | 2.06 | **2.8165** | 2.9439 | 2.4347 | 2.7554 | 1910 | 266.2 | 0 |
| `A6W_Hartley_Poisson` | 1 | 2.07 | **2.8294** | 2.9343 | 2.4402 | 2.7574 | 1964 | 223.6 | 0 |

![Grassmannian A6W vs A6 L1 Pareto and R0 Recall](figures/fig1_grassmann_a6w_vs_a6_l1_r0.png)

### 2.2 R0 Synthetic Associative Recall Results (4L, `d=128`, `2.66M` tok)

| Architecture | Seeds | 4K F16 State (KiB) | KV-1 | KV-2 | KV-4 | MQAR-8 | MQAR-16 | Passkey | Ordered | KV1-1K | 4K Decode tok/s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `A1_GQA_B0` | 2 | 4096.0 | 71.9% | 29.7% | 15.6% | 6.6% | 4.2% | 8.1% | 99.2% | 43.8% | 300 |
| `A6_MPK32_WideGQA` | 2 | 2081.0 | 82.8% | 37.1% | 16.2% | 8.9% | 5.0% | 9.1% | 100.0% | 3.1% | 587 |
| `A7_CoDesign_Hybrid` | 2 | 1169.2 | 82.0% | 36.7% | 15.4% | 5.9% | 4.1% | 11.2% | 18.3% | 68.8% | 429 |
| `A6W_IsoKV` | 2 | 2064.7 | 79.7% | 41.0% | 18.9% | 9.2% | 5.6% | 9.5% | 100.0% | 18.8% | 610 |
| `A6W_Triad` | 2 | 1057.2 | 11.7% | 3.9% | 3.5% | 3.8% | 2.6% | 8.8% | 26.0% | 6.2% | 873 |
| `A6W_CSD_Semigroup` | 1 | 1057.2 | 10.9% | 6.2% | 8.2% | 5.3% | 4.1% | 7.5% | 68.4% | 12.5% | 848 |
| `A6W_Poisson_Kernel` | 1 | 1057.2 | 4.7% | 1.6% | 2.3% | 2.9% | 2.2% | 9.7% | 8.3% | 6.2% | 1075 |
| `A6W_Hartley_Poisson` | 1 | 1057.5 | 3.1% | 4.7% | 2.7% | 3.3% | 3.1% | 9.7% | 7.4% | 6.2% | 874 |

### 2.3 Live Small-Batch (`B=4`, `450` steps, `460.8K` tok) Kalman-BSDE Adjoint Filter vs F16C AdamW (`A6W_Triad`, `s101`)

| Optimizer | Batch | Steps | Mean Kalman Gain K | Final Train Loss | Dev BPB | Test BCIR BPB | Test GPT BPB | 4x Extrap BPB | Train tok/s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `F16C_AdamW` | 4 | 450 | — | 6.1743 | 2.8139 | 2.9398 | 2.4329 | 2.7479 | 2060 |
| `Kalman_BSDE_Adjoint` | 4 (2+2) | 450 | 0.0573 | 6.3376 | 2.8737 | 3.0086 | 2.4870 | 2.8064 | 1634 |

## 3. Track B: Advanced Mathematical Foundations (`M1`–`M5`)

### 3.1 `M1`: $C_0$-Semigroups, Lumer-Phillips Contraction & Lie-Trotter / Trotter-Kato Splitting
- **Non-Normal Spectral Radius Paradox (`rho = 0.95`):** Jordan-coupled recurrence explodes to `||M^64||_2 = 2.05e+09` despite `rho < 1`. **`BCIR-CSD`** (`mu_2 = -0.05129 < 0`) stays monotonically `<= 1.0000` (`0.95^t`).
- **Trotter-Kato Convergence Slopes (`||[B, C]||_F = 1.497`):** Lie-Trotter `1.00` ($O(n^{-1})$), Strang `2.00` ($O(n^{-2})$), **BCIR Cayley-Strang `2.00`** ($O(n^{-2})$, Cayley $SO(n)$ orthogonality error `9.64e-16`).

![C0-Semigroup Contraction and Trotter-Kato Splitting](figures/fig2_c0_semigroup_trotter_kato.png)

### 3.2 `M2` & `M3`: Modified Feynman-Kac, Novel `SIFK` (Stein + BEL) Gradient Theorem & Kalman-BSDE
- **Modified Feynman-Kac PDE<->SDE (`N=65536`):** Monte Carlo `0.469489` vs exact RK4 Riccati `0.469006` (abs err `4.83e-04`).
- **Novel `SIFK` Hybrid Divergence-Pathwise Gradient Theorem (32D INT4 non-differentiable loss):**
  - Relative bias vs truth: `STE = 0.1210` (biased), `BEL_FK = 0.0333`, **`SIFK = 0.0134`**.
  - Variance reduction: **`8.8x` lower variance** than pure BEL.
  - 300-step hard-INT4 QAT final loss: `STE = 0.7894`, `BEL = 0.5467`, **`SIFK = 0.3397`**.
- **Synthetic Heteroscedastic `M3` Kalman-BSDE (`kappa=100`, 100x noise contrast):** `SGD+Mom = 1.4405`, `AdamW = 0.8867`, **`Kalman-BSDE = 0.6041`** (`-31.9%` vs AdamW).

![Feynman-Kac SIFK Gradient Theorem and Kalman-BSDE Filter](figures/fig3_feynman_kac_sifk_bsde.png)

### 3.3 `M4`: Cauchy's Integral Formula Contour Quadrature & Nachbin's Exponential-Type Theorem
- **Cauchy Contour Quadrature (`M=32`):** $A^{-1/2}$ Naive z-circle error `1.70e-01` vs **Conformal $w=\sqrt{z}$ Ellipse `4.69e-10`**; $e^{-0.5A}$ error `1.19e-09`.
- **Nachbin Exponential-Type Verifier:** `BCIR_CSD_exp` recovered $\hat{\tau} = 0.81394$ (exact `0.81394`); meromorphic pole trap detected exact pole radius `2.0000` (exact `2.0000`).

![Cauchy Contour Quadrature and Nachbin Growth Bound Verifier](figures/fig4_cauchy_contour_and_nachbin.png)

### 3.4 `M5` & Stage 3: Real-to-Real Hartley Transform (`DHT`), Poisson Semigroup & Causal Per-Token Q4/Q2 Rotation
- **Haswell-EP `N=256` Transform Speed:** `DHT = 2124 ns` vs `FWHT = 2854 ns` vs `Complex FFT = 5808 ns` (**`2.73x` faster than Complex FFT**).
- **Exact Poisson Semigroup & Hartley Diagonalization (`N=128`, FP64):** `||P_{r1}*P_{r2} - P_{r1*r2}||_inf = 2.08e-17`, Hartley diagonalization error `6.83e-15`.
- **Isolated 4K Decode Inner Scan (re-measured with every head and channel consumed):** `Softmax-GQA = 597.6 us` vs **Zero-`expf` Poisson-GQA = `254.2 us`** (**`2.35x` faster**), on Intel(R) Xeon(R) Haswell-EP @ 2.30GHz (study host) (median of 3 full bench runs on Haswell-EP 2.30GHz).
  - Cross-host check on Intel(R) Xeon(R) Processor @ 2.10GHz: `Softmax-GQA = 282.9 us` vs `Poisson-GQA = 88.3 us` (**`3.21x`**). The original pre-fix Haswell-EP run reported `6.13x` (`668.4` vs `109.0 us`) because its sink only consumed `acc[0][0]`. See `results/stage0_m5_decode_scan_recheck.json`.
- **Stage 3 Causal Online Per-Token KV Rotation** (64-window FP32 parity vs C11 measured for all 4 checkpoints, max abs diff `3.3e-06` BPB, tolerance `0.0001`):

| Real Trained Checkpoint | FP32 BPB | ΔQ4 Plain | ΔQ4 FWHT | ΔQ4 DHT | ΔQ2 Plain | ΔQ2 FWHT | ΔQ2 Hartley DHT | ΔQ2 DHT+Sink4/W64 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `A1_GQA_B0_s101` | 2.7895 | +0.0002 | +0.0005 | +0.0002 | +0.0073 | +0.0045 | **+0.0053** | **+0.0021** |
| `A6_MPK32_WideGQA_s101` | 2.8762 | +0.0000 | +0.0001 | +0.0001 | -0.0003 | +0.0000 | **-0.0003** | **-0.0001** |
| `A6W_Triad_s101` | 2.8131 | -0.0000 | +0.0000 | -0.0000 | -0.0001 | +0.0002 | **-0.0000** | **-0.0000** |
| `A6W_Poisson_Kernel_s101` | 2.8213 | +0.0000 | -0.0000 | -0.0000 | -0.0001 | +0.0000 | **-0.0000** | **+0.0000** |


![Hartley DHT, Zero-expf Poisson Scan, and Stage 3 Real Checkpoint Q2 Rotation](figures/fig5_hartley_poisson_and_q4_rotation.png)
