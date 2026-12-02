# 600M Tokens/Second Comparative Study: `BCIR-Opt-600M` vs `BCIR-ASN1-600M` vs `PyTorch-600M`

**Date:** 2026-12-02
**Target BCIR revision:** `main >= 46ade582` (post PR #814 ASN.1 performance assessment, PR #827–#829 native C/C++23/MLIR port reaching `93/317` = `29.3% ≈ 30%` native oracle coverage, and PR #834 numerical precision contracts)
**Primary Optimization Objective:** Maximize end-to-end **`tokens/second`** (autoregressive decode, long-context `256 → 131,072` decode, prefill, and live training throughput) at **600M+ parameters** while preserving verified numerical, determinism, memory-safety, and 4-way co-gated `P4` fidelity contracts.

---

## 1. Executive Summary & Headline Results

All benchmarks ran on an isolated **2-core x86-64 Intel Xeon @ 2.30 GHz** (`AVX2`, `FMA`, `F16C`, `PCLMULQDQ` live; no AVX-512/AMX/GPU), **`7.8 GiB` physical RAM**, GCC 13.3 (`-O3 -mavx2 -mfma -mf16c -mpclmul -Wall -Wextra -Wpedantic -Werror`), Clang `23.1.6` (`-fsanitize=address,leak,undefined`), and `PyTorch 2.15.0+cpu` (`oneDNN`/`MKL` AVX2 + `SDPA` + `torch.utils.checkpoint` + `Adafactor`).

| Metric (`V = 4,096` native `bcir_bpe.c`, `2.554` UTF-8 B/tok) | `PyTorch-600M` (Dense GQA, FP32 MKL) | `PyTorch-MoE-600M` (Control, FP32 MKL) | `BCIR-Dense-600M` (Control, C11 AVX2) | `BCIR-Opt-600M` (Arch7d-MoE, C11) | `BCIR-ASN1-600M` (Arch7d-MoE + ASN.1) | Best Gain vs `PyTorch-600M` |
|---|---:|---:|---:|---:|---:|---:|
| **Total / Active Parameters** | `608.4M / 608.4M` | `571.9M / 175.6M` | `608.4M / 608.4M` | `604.9M / 204.3M` | `604.9M / 184.9M` *(dyn-K)* | `3.29×` less active |
| **Deploy Weight Footprint (MiB)** | `2,320.8 MiB` | `2,181.7 MiB` | `475.1 MiB` *(het)* | `384.9 MiB` | **`364.7 MiB`** | **`6.36×` smaller** |
| **Active Read / Token (MiB/tok)** | `2,332.8 MiB` | `681.7 MiB` | `475.1 MiB` | `164.4 MiB` | **`134.3 MiB`** | **`17.37×` less DRAM** |
| **Autoregressive Decode (`T=64–256`)** | `7.26 tok/s` *(Dyn QINT8: `13.42`)* | `15.53 tok/s` | `16.53 tok/s` *(FP32: `9.12`)* | `38.13 tok/s` *(trained: `37.69`)* | **`38.89 tok/s`** *(trained P4: **`40.86`**)* | **`5.36×`** (`5.63×` trained; `2.90×` vs QINT8) |
| **Effective UTF-8 Throughput (Decode)** | `18.5 B/s` | `39.7 B/s` | `42.2 B/s` | `97.4 B/s` | **`99.3 B/s`** *(trained: `104.4 B/s`)* | **`5.36×`–`5.63×` faster** |
| **Decode @ `T = 4,096` Context** | `1.29 tok/s` | `5.43 tok/s` | — | `17.33 tok/s` | **`19.62 tok/s`** | **`15.21×` faster** |
| **Decode @ `T = 16,384` Context** | `0.32 tok/s` (`3,089 MiB`) | — | — | `7.45 tok/s` (`444 MiB`) | **`7.88 tok/s` (`424 MiB`)** | **`24.6×` faster** (`7.3×` less RAM) |
| **Decode @ `T = 131,072` (128K!)** | *Exceeds `7.8 GiB`* (`8,465 MiB`) | *Exceeds `7.8 GiB`* (`8,326 MiB`) | — | `1.17 tok/s` (`821.8 MiB`) | **`1.19 tok/s` (`801.5 MiB`)** | **`10.56×` smaller** (fits in `<1 GiB`!) |
| **Prefill (`T = 256 / 512`)** | `79.3 / 83.2 tok/s` | **`209.1 / 220.2 tok/s`** | `46.3 / 34.8 tok/s` | `126.8 / 98.3 tok/s` | `128.7 / 101.4 tok/s` | **`1.62× / 1.22×`** vs Dense |
| **Optimal Train Context (`T=256` fwd+bwd)** | `13.1 tok/s` (`T=512: 17.3`) | — | — | `22.9 tok/s` | **`24.1 tok/s`** | **`1.84×` faster** (`T=256`) |
| **Live 180s Train Step Throughput** | `12.8 tok/s` (`8` steps, `2,048` tok) | `12.9 tok/s` *(step 3: `22.3`)* | — | `15.8 tok/s` (`11` steps, `2,816` tok) | **`16.3 tok/s` (`11` steps, `2,816` tok)** | **`1.28×` faster** |
| **Held-Out Val CE (`Init → 180s`)** | `8.3276 → 8.3154` *(Adafactor rel-step)* | — | — | **`8.3304 → 6.8192` (`-1.511` nats)** | `8.3252 → 6.8382` (`-1.487` nats) | Full Adam (`AdaBF16`) in `7.8 GiB` |
| **Live Generation (`3 × 48` tok)** | `7.91 tok/s` (`2/3` valid UTF-8) | — | — | `37.70 tok/s` (`0/3` strict UTF-8) | **`38.35 tok/s` (`3/3` / `100%` TokenDFA)** | **`4.85×` faster** + `100%` grammar |

### Key Architectural & Systems Attribution

1. **Speedup Decomposition (`7.26 → 38.89` init / `40.86` trained `tok/s` = `5.36×`–`5.63×`):**
   - **Pure C11 Runtime & Kernel Optimization (same 608.4M Dense GQA):** `PyTorch-600M FP32 (7.26)` → `BCIR-Dense FP32 (9.12, 1.26×)` → `BCIR-Dense Hetero Q8/Q4 (16.53, 2.28×; vs PyTorch Dyn QINT8 13.42 = 1.23×)`.
   - **Architecture (`3:1 GDN-2 + Absorbed RoPE-MLA + 1S/16R MoE`):** `PyTorch-600M (7.26)` → `PyTorch-MoE (15.53, 2.14×)` → `BCIR-Opt FP32 (21.17, 2.92×)` → `BCIR-Opt Hetero (38.13, 5.25×)`.
   - **ASN.1-Native Structural Optimizations (`BCIR-ASN1-600M` over `BCIR-Opt-600M`):**
     - **X.692 ECN Bit-Plane `MXFP6_E2M3`** (`25 B / 32 weights = 6.25 bpw` on 18 `GDN-2` layers, 4-row unrolled branchless AVX2 `vpshufb + vpmaddubsw`, verified **`0` bit diffs / `0.00e+00` max abs diff** against an independent scalar bit-plane reference across all 64 codepoints and a `67 × 128` matvec; `26.5%` fewer bytes than `BCIRQ8`): cuts weights `384.9 → 364.7 MiB` and lifts `BCIR-ASN1-600M` **`2.4×+`** over scalar `MXFP6` unpacking (`16.04 tok/s`).
     - **COER `OPTIONAL` Presence-Bitmap Dynamic-K Routing (`m600MoETokenRoute`):** Omits `secondExpert` when router margin `p1 - p2 >= 0.03`, shrinking route records **`-37.5%`** (`8 B → 5 B`, avg `137.1–145.3 B/tok` vs `192.0 B/tok`), skipping `64.8%` (init) / `76.3%` (trained) of second-expert GEMVs, and driving trained 4-way `P4`-passing decode to **`40.86 tok/s`**!
     - **Trained-Checkpoint Full 4-Way 32-Token Co-Gated `P4` (`|ΔCE| ≤ 0.04`, `KL_f64 ≤ 0.01`, `top1_agree ≥ 90%`, `0` nonfinite):** On the live trained checkpoints, **both** `ASN1_CHOICE_StaticK2` (`36.66 tok/s`, `ΔCE = +0.0062`, `KL = 2.27e-4`, `100.0%` top-1) and **`ASN1_CHOICE_DynK_m003` (`40.86 tok/s`, `ΔCE = -0.0054`, `KL = 6.45e-4`, `100.0%` top-1)** passed all four `P4` gates alongside `BCIR-Opt FP32` (`23.55 tok/s`, `ΔCE = +0.0000`) and `FP16_F16C` (`32.75 tok/s`, `ΔCE = -0.0004`). By contrast, restoring `|ΔCE| ≤ 0.04` caught `BCIR-Opt BCIRQ8_I8` (`ΔCE = +0.0600` despite `KL = 3.39e-3` & `93.8%` top-1) and `BCIR_Opt_Hetero` (`ΔCE = -0.1225`, `KL = 2.49e-2`) after `BCIR-Opt`'s step-10 gradient spike (`gnorm = 196.7`).
     - **PR #829 `bcir_serve.c` `TokenDFA`:** Guarantees **`3/3` (`100.0%`)** valid printable UTF-8/ASCII continuations at **`38.35 tok/s`** live generation (`rep-4 = 0.000`, `distinct-2 = 0.915`), whereas unconstrained `BCIR-Opt-600M` emitted `0/3` strict UTF-8 strings and `PyTorch-600M` emitted `2/3`.
     - **PR #814 Grouped `UPER-12` Token Shards (Single-Host x86-64 Measurement):** Cuts the `10.51M`-token corpus **`-25.0%`** (`21.02 MB` `BTKS raw16` → `15.76 MB` `UPER-12`) while decoding at **`2,371.3 Mtok/s`** (`4.44×` faster than generated `cgen.py` UPER at `534.5 Mtok/s`, and `1.37×` faster than range-checked `BTKS raw16` at `1,726.5 Mtok/s`).

2. **Honest Bottlenecks & Hardware Scope Disclosed:**
   - **Prefill (`T = 256..1024`):** `BCIR-Opt`/`BCIR-ASN1` beat `PyTorch-600M` Dense at `T = 256` (`126.8–128.7` vs `79.3 tok/s`) and `T = 512` (`98.3–101.4` vs `83.2 tok/s`), but `PyTorch-MoE-600M` (`209.1–220.2 tok/s`) beats BCIR's `51.8–52.6 GF/s` prefill because our C11 `GDN-2` recurrence executes token-by-token serially rather than as chunkwise WY blocked `NDT-KBLOCK` GEMM.
   - **`PyTorch-600M` Live Training Loss (`8.3276 → 8.3154`):** Because `PyTorch AdamW` on `608.4M` parameters requires `9,283 MiB` persistent state (`> 7.8 GiB` host RAM), `PyTorch-600M` had to use `torch.optim.Adafactor`. PyTorch's `Adafactor` applies relative RMS weight scaling (`~0.025 × lr`), reducing effective step size `~40×` at matched `lr = 3e-4` compared to BCIR's full-moment `AdaBF16 + Kahan-CGD` (`3,473 MiB` persistent, `-1.5112` / `-1.4870` nats drop).
   - **500M+ Coherence & MQAR Scope:** `11` CPU updates (`2,816` tokens = `4.6×10⁻⁶` tok/param) validate live end-to-end 600M training throughput, stability, and early unigram/bigram learning (`-1.51` nats, `4.5×` PPL drop), not Chinchilla-scale fluent prose emergence (`≥ 6B–12B` pretraining tokens on GPU/multi-node hardware). On the untrained/lightly-trained MQAR needle probe, `BCIR-ASN1-600M` achieved the lowest absolute needle tail CE (`8.32–8.34` vs `8.40–8.42` `BCIR-Opt` and `8.43–8.51` `PyTorch-600M`), while full-attention `PyTorch-600M` showed positive relative needle gain across all 3 distances (`+0.031/+0.094/+0.048`).
   - **ASN.1 Claim Discipline (BCIR Interface Roadmap §4.3):** All ASN.1 vs binary numbers are strictly single-host x86-64 codec-call observations and do not qualify as cross-architecture §4.3 superiority claims without paired `x86-64` + `aarch64` whole-process comparisons. On single fixed-layout structs (`MoETokenRoute`), fixed C binary (`2.14 ns`) is faster than COER (`16.9–20.3 ns`) despite COER's smaller wire footprint (`5 B` / `8 B` vs `12 B`).

---

## 2. Verification & Sanitizer Gate (`Stage 0`)

Every single check in `results/stage0_gate0_verify.json` passed **100%**:
- **Real 10M+ BPE Corpus (PR #828 `bcir_bpe.c` + `bcir_tokload.c`):** `1,957` clean BCIR source/doc/training files (`25.60 MiB` UTF-8) → **`10,509,764` BPE tokens** (`V = 4,096`, `2.554 B/tok`) encoded natively in C in `4,039.1 ms` (`2.60 Mtok/s`), lossless round-trip & SHA-256 verified (`41,053` `BTKS` windows of `T=256`).
- **Real ASN.1 / ECN / Law A3:** `schemas/BCIR-Model600M.asn1` compiled by `bcir.frontends.asn1.lower` + verbatim `cgen.py` (`src/m600codec.{h,c}`); `schemas/BCIR-Model600M-WeightBlock.ecn` parsed cleanly (`6` classes, `10` objects, `biasQ4 = increment:7`); `UPER-12` C vs Python oracle **byte-identical** (`384 B`); 24-layer `StreamPack v4` `DER (4,003 B) → Native (7,435 B)` **byte-identical** (`187.9 µs`).
- **Direct Scalar-vs-AVX2 `MXFP6_E2M3` Parity Witness (`bcir_600m_verify_mxfp6_simd_vs_scalar`):** Exhaustive verification of all `64/64` OCP `MXFP6_E2M3` codepoints (`0` mismatches) and a `67 × 128` 4-row+tail AVX2 vs independent scalar bit-plane matvec (**`0` bit diffs, `0.00e+00` max abs diff**).
- **PyTorch Cached Prefix Causal-Mask Parity (`pos = 8, chunk = 6`):** Split-chunk cached forward matches full-sequence uncached causal forward on both `PyTorchDense600M_Mini` (`max_abs_diff = 5.01e-07`) and `PyTorchMoE600M_Mini` (`max_abs_diff = 3.35e-07`).
- **Exact Reverse-Mode AD (Central Finite Differences):** `Arch7d_MoE_Mini` `cos = 0.9999972`, `GQA_Mini` `cos = 0.9999994`.
- **Determinism & Flash-MLA Weight-Absorbed Parity:** `train == eval diff = 0.00e+00`, **`1T == 2T = 0` bit diffs** across training and all 5 packed decode modes, Flash-MLA FP32 absorbed decode vs batched eval max logit diff = **`4.77e-07`** (and separate quantized-vs-FP32 drift on `BCIR-ASN1` mini = `0.262905`).
- **Clang `23.1.6` ASan + LSan + UBSan:** **`CLANG23_ASAN_LSAN_UBSAN_PASS`** (0 memory errors, 0 leaks, 0 UB across all 19 linked BCIR PR #827–#829 C/C++23 units + generated `m600codec.c`, including the `MXFP6` parity and `P4` eval harnesses).
- **PR #829 Hardware Digest (`bcir_digest_hw.c`):** `PCLMULQDQ` CRC-32 = **`15,588.8 MB/s`** vs `CRC-SLICE` slicing-by-8 `1,558.8 MB/s` (**`10.00×` speedup**, bit-exact parity).
- **PR #829 C++23 N5 Solvers (`bcir_static_memory.cpp`, `bcir_io_bounds.cpp`, `bcir_dispatch.cpp`):** Exact BnB activation scratch = `G26` lower bound (`6.625 MiB` `BCIR-Opt/ASN1` vs `16.031 MiB` `Dense/PyTorch`, solved in `0.03–0.09 ms`); DRAM roofline = `156.2 tok/s` (`ASN1`) / `127.6 tok/s` (`Opt`) / `9.0 tok/s` (`Dense FP32`).
- **PR #834 24-Layer Pareto DAG (`optimize_precision_pareto`):** Cuts 24L storage **`-19.7%` to `-33.4%`** below `propagate_precision` (`400.5` vs `601.1 MiB` at `Tight_Q8_Anchor`, `345.0` vs `479.7 MiB` at `Mid_MX6_Anchor`, `331.5` vs `412.9 MiB` at `Relaxed_Hybrid`) and **`-22.6%` to `-33.9%`** below uniform formats in `569–640 ms`.

---

## 3. Figures

| Figure | Description |
|---|---|
| [`figures/fig1_600m_tokens_per_sec_frontier.png`](figures/fig1_600m_tokens_per_sec_frontier.png) | Decode, prefill, and live training `tokens/second` frontier across all 5 model configurations (`BCIR-ASN1-600M` `38.89 tok/s` = `5.36×` `PyTorch-600M`). |
| [`figures/fig2_600m_context_scaling_128k.png`](figures/fig2_600m_context_scaling_128k.png) | Long-context decode speed and total deploy + context footprint from `T = 256` to `T = 131,072` (`1.19 tok/s` at `128K` in `801.5 MiB` vs PyTorch's `8,465 MiB` wall). |
| [`figures/fig3_600m_training_curves_eqtime_eqtok.png`](figures/fig3_600m_training_curves_eqtime_eqtok.png) | Live 180s equal-wall-time training trajectories on the `10.51M`-token BPE corpus, held-out Val CE (`Init / EqTok / EqTime`), and context-window training sweep (`T = 128..1024`). |
| [`figures/fig4_asn1_codecs_coer_uper12_hwcrc.png`](figures/fig4_asn1_codecs_coer_uper12_hwcrc.png) | `UPER-12` grouped (`2,371 Mtok/s`, `-25%` bytes), COER `OPTIONAL` `MoETokenRoute` (`5 B` vs `8 B` vs `12 B`), PCLMULQDQ CRC-32 (`10.00×`), and Law A3 proof. |
| [`figures/fig5_cpp23_solvers_roofline_and_pareto24l.png`](figures/fig5_cpp23_solvers_roofline_and_pareto24l.png) | PR #829 C++23 `G26` static-memory optimum, DRAM roofline vs measured decode, and PR #834 24L exact Pareto-DAG precision savings (`-23%` to `-34%`). |
| [`figures/fig6_600m_coherence_mqar_and_p4_fidelity.png`](figures/fig6_600m_coherence_mqar_and_p4_fidelity.png) | Post-training accuracy/diversity, long-range needle probe (`T = 256..1024`), and trained-checkpoint 4-way co-gated `P4` frontier (`ASN1 Dyn-K` **`40.9 tok/s`**, `ΔCE = -0.0054`, `KL = 6.45e-4`, `100%` top-1). |

---

## 4. Artifact Inventory & Reproduction

All 31 schema, source, result, and figure files are SHA-256 verified in [`results/MANIFEST.json`](results/MANIFEST.json).

- **Schemas:** [`schemas/BCIR-Model600M.asn1`](schemas/BCIR-Model600M.asn1), [`schemas/BCIR-Model600M-WeightBlock.ecn`](schemas/BCIR-Model600M-WeightBlock.ecn)
- **Generated ASN.1 C Codec (`cgen.py` verbatim):** [`src/m600codec.h`](src/m600codec.h), [`src/m600codec.c`](src/m600codec.c)
- **Engine & Solvers (linking 19 BCIR PR #827–#829 C/C++23 units):** [`src/bcir_600m_engine.h`](src/bcir_600m_engine.h), [`src/bcir_600m_engine.c`](src/bcir_600m_engine.c), [`src/bcir_600m_solvers.cpp`](src/bcir_600m_solvers.cpp)
- **PyTorch Baselines & Harness:** [`src/pytorch_600m_models.py`](src/pytorch_600m_models.py), [`src/common_600m.py`](src/common_600m.py)
- **Runners:** [`src/stage0_build_corpus_and_verify.py`](src/stage0_build_corpus_and_verify.py), [`src/stage1_600m_atlas_solvers_and_throughput.py`](src/stage1_600m_atlas_solvers_and_throughput.py), [`src/stage2_600m_training_and_coherence.py`](src/stage2_600m_training_and_coherence.py), [`src/generate_figures_and_manifest.py`](src/generate_figures_and_manifest.py)

### Prerequisites & Reproduction

Requires a local checkout of `Mecca-Research/Binary-Correspondence-Intermediate-Representation` at **`main >= 46ade582`** (post PR #814, #827–#829, #834), GCC 13+ / G++ 13+ (`-std=c11` / `-std=c++23`), and a Python 3.12+ environment with `torch` (`2.15+cpu`), `numpy`, and `matplotlib`. `src/common_600m.py` automatically discovers a sibling checkout beside `Modular-AI`, or accepts an explicit `BCIR_ROOT` override:

```bash
export BCIR_ROOT=/path/to/Binary-Correspondence-Intermediate-Representation
python3 -u src/stage0_build_corpus_and_verify.py
python3 -u src/stage1_600m_atlas_solvers_and_throughput.py --part bcir
python3 -u src/stage1_600m_atlas_solvers_and_throughput.py --part pytorch
python3 -u src/stage1_600m_atlas_solvers_and_throughput.py --part merge
python3 -u src/stage2_600m_training_and_coherence.py --part opt
python3 -u src/stage2_600m_training_and_coherence.py --part asn1
python3 -u src/stage2_600m_training_and_coherence.py --part pytorch
python3 -u src/stage2_600m_training_and_coherence.py --part merge
python3 -u src/generate_figures_and_manifest.py
```
