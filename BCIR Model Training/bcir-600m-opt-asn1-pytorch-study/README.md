# 600M Tokens/Second Comparative Study: `BCIR-Opt-600M` vs `BCIR-ASN1-600M` vs `PyTorch-600M`

**Date:** 2026-12-02
**Target BCIR revision:** `main` (`46ade582`, post PR #814 ASN.1 performance assessment, PR #827–#829 native C/C++23/MLIR port reaching `93/317` = `29.3% ≈ 30%` native oracle coverage, and PR #834 numerical precision contracts)
**Primary Optimization Objective:** Maximize end-to-end **`tokens/second`** (autoregressive decode, long-context `256 → 131,072` decode, prefill, and live training throughput) at **600M+ parameters** while preserving verified numerical, determinism, memory-safety, and co-gated `P4` fidelity contracts.

---

## 1. Executive Summary & Headline Results

All benchmarks ran on an isolated **2-core x86-64 Intel Xeon @ 2.30 GHz** (`AVX2`, `FMA`, `F16C`, `PCLMULQDQ` live; no AVX-512/AMX/GPU), **`7.8 GiB` physical RAM**, GCC 13.3 (`-O3 -mavx2 -mfma -mf16c -mpclmul -Wall -Wextra -Wpedantic -Werror`), Clang `23.1.6` (`-fsanitize=address,leak,undefined`), and `PyTorch 2.15.0+cpu` (`oneDNN`/`MKL` AVX2 + `SDPA` + `torch.utils.checkpoint` + `Adafactor`).

| Metric (`V = 4,096` native `bcir_bpe.c`, `2.555` UTF-8 B/tok) | `PyTorch-600M` (Dense GQA, FP32 MKL) | `PyTorch-MoE-600M` (Control, FP32 MKL) | `BCIR-Dense-600M` (Control, C11 AVX2) | `BCIR-Opt-600M` (Arch7d-MoE, C11) | `BCIR-ASN1-600M` (Arch7d-MoE + ASN.1) | Best Gain vs `PyTorch-600M` |
|---|---:|---:|---:|---:|---:|---:|
| **Total / Active Parameters** | `608.4M / 608.4M` | `571.9M / 175.6M` | `608.4M / 608.4M` | `604.9M / 204.3M` | `604.9M / 185.8M` *(dyn-K)* | `3.27×` less active |
| **Deploy Weight Footprint (MiB)** | `2,320.8 MiB` | `2,181.7 MiB` | `475.1 MiB` *(het)* | `384.9 MiB` | **`364.7 MiB`** | **`6.36×` smaller** |
| **Active Read / Token (MiB/tok)** | `2,332.8 MiB` | `681.7 MiB` | `475.1 MiB` | `164.4 MiB` | **`134.5 MiB`** | **`17.34×` less DRAM** |
| **Autoregressive Decode (`T=64–256`)** | `7.31 tok/s` *(Dyn QINT8: `8.88`)* | `15.29 tok/s` | `15.48 tok/s` *(FP32: `9.30`)* | `35.49 tok/s` *(trained: `39.17`)* | **`39.87 tok/s`** *(Static k=2: `37.32`)* | **`5.45×` faster** (`4.49×` vs QINT8) |
| **Effective UTF-8 Throughput (Decode)** | `18.7 B/s` | `39.1 B/s` | `39.6 B/s` | `90.7 B/s` | **`101.9 B/s`** | **`5.45×` faster** |
| **Decode @ `T = 4,096` Context** | `1.32 tok/s` | `5.45 tok/s` | — | `18.49 tok/s` | **`19.81 tok/s`** | **`15.01×` faster** |
| **Decode @ `T = 16,384` Context** | `0.34 tok/s` (`3,089 MiB`) | — | — | **`7.65 tok/s`** (`444 MiB`) | `7.60 tok/s` (`424 MiB`) | **`22.5×` faster** (`7.3×` less RAM) |
| **Decode @ `T = 131,072` (128K!)** | *OOM/Swap* (`8,465 MiB` > `7.8 GiB`) | *OOM/Swap* (`8,326 MiB`) | — | `1.13 tok/s` (`821.8 MiB`) | **`1.14 tok/s` (`801.5 MiB`)** | **`10.56×` smaller** (fits in `<1 GiB`!) |
| **Prefill (`T = 256 / 512`)** | `82.7 / 84.9 tok/s` | **`195.6 / 201.8 tok/s`** | `46.4 / 35.2 tok/s` | `124.1 / 98.7 tok/s` | `128.2 / 104.3 tok/s` | **`1.55× / 1.23×`** vs Dense |
| **Optimal Train Context (`T=256` fwd+bwd)** | `14.0 tok/s` (`T=512: 18.1`) | — | — | `22.9 tok/s` | **`23.7 tok/s`** | **`1.69×` faster** (`T=256`) |
| **Live 180s Train Step Throughput** | `13.5 tok/s` (`9` steps, `2,304` tok) | `14.6 tok/s` *(step 3: `28.6`)* | — | `15.8 tok/s` (`11` steps, `2,816` tok) | **`16.3 tok/s` (`11` steps, `2,816` tok)** | **`1.21×` faster** |
| **Held-Out Val CE (`Init → 180s`)** | `8.3413 → 8.3334` *(Adafactor rel-step)* | — | — | **`8.3302 → 7.1189` (`-1.211` nats)** | `8.3374 → 7.1543` (`-1.183` nats) | Full Adam (`AdaBF16`) in `7.8 GiB` |
| **Live Generation (`3 × 48` tok)** | `7.77 tok/s` (`1/3` empty UTF-8) | — | — | `39.08 tok/s` (`1/3` empty UTF-8) | **`40.06 tok/s` (`100%` TokenDFA valid)** | **`5.16×` faster** + `100%` grammar |

### Key Architectural & Systems Attribution

1. **Speedup Decomposition (`7.31 → 39.87 tok/s` = `5.45×`):**
   - **Pure C11 Runtime & Kernel Optimization (same 608.4M Dense GQA):** `PyTorch-600M FP32 (7.31)` → `BCIR-Dense FP32 (9.30, 1.27×)` → `BCIR-Dense Hetero Q8/Q4 (15.48, 2.12×)`.
   - **Architecture (`3:1 GDN-2 + Absorbed RoPE-MLA + 1S/16R MoE`):** `PyTorch-600M (7.31)` → `PyTorch-MoE (15.29, 2.09×)` → `BCIR-Opt FP32 (24.79, 3.39×)` → `BCIR-Opt Hetero (35.49, 4.85×)`.
   - **ASN.1-Native Structural Optimizations (`BCIR-ASN1-600M` over `BCIR-Opt-600M`):**
     - **X.692 ECN Bit-Plane `MXFP6_E2M3`** (`25 B / 32 weights = 6.25 bpw` on 18 `GDN-2` layers, 4-row unrolled branchless AVX2 `vpshufb + vpmaddubsw`, `26.5%` fewer bytes than `BCIRQ8`): lifts Static `k=2` decode from `35.49 → 37.32 tok/s` (`+5.2%`) and cuts weights `384.9 → 364.7 MiB` while **passing full co-gated P4** on the trained 600M checkpoint (`KL_f64 = 3.55e-4`, `top1 = 1`!).
     - **COER `OPTIONAL` Presence-Bitmap Dynamic-K Routing (`m600MoETokenRoute`):** Omits `secondExpert` when router margin `p1 - p2 >= 0.03`, shrinking route records **`-37.5%`** (`8 B → 5 B`, avg `141.2–145.9 B/tok` vs `192.0 B/tok`), skipping `64.1%–70.6%` of second-expert GEMVs, and raising decode from `37.32 → 39.87 tok/s` (`+6.8%`, total **`+12.3%`** over `BCIR-Opt-600M`).
     - **PR #829 `bcir_serve.c` `TokenDFA`:** Guarantees **`100.0%`** valid printable UTF-8/ASCII continuations across all prompts at **`40.06 tok/s`** live generation (both unconstrained `BCIR-Opt-600M` and `PyTorch-600M` emitted invalid UTF-8 on Prompt 1).
     - **PR #814 Grouped `UPER-12` Token Shards:** Cuts the `10.49M`-token corpus **`-25.0%`** (`20.99 MB` `BTKS raw16` → `15.74 MB` `UPER-12`) while decoding at **`2,440.7 Mtok/s`** (`4.62×` faster than generated `cgen.py` UPER at `528.3 Mtok/s`, and `1.98×` faster than `BTKS raw16` with range checks!).

2. **Honest Bottlenecks & Hardware Scope Disclosed:**
   - **Prefill (`T = 256..1024`):** `BCIR-Opt`/`BCIR-ASN1` beat `PyTorch-600M` Dense at `T = 256` (`124.1–128.2` vs `82.7 tok/s`) and `T = 512` (`98.7–104.3` vs `84.9 tok/s`), but `PyTorch-MoE-600M` (`195.6–201.8 tok/s`) beats BCIR's `50.7 GF/s` prefill because our C11 `GDN-2` recurrence executes token-by-token serially rather than as chunkwise WY blocked `NDT-KBLOCK` GEMM.
   - **`PyTorch-600M` Live Training Loss (`8.3413 → 8.3334`):** Because `PyTorch AdamW` on `608.4M` parameters requires `9,283 MiB` persistent state (`> 7.8 GiB` host RAM), `PyTorch-600M` had to use `torch.optim.Adafactor`. PyTorch's `Adafactor` applies relative RMS weight scaling (`~0.025 × lr`), reducing effective step size `~40×` at matched `lr = 3e-4` compared to BCIR's full-moment `AdaBF16 + Kahan-CGD` (`3,473 MiB` persistent, `-1.2113` nats drop).
   - **500M+ Coherence Scope:** `11` CPU updates (`2,816` tokens = `4.6×10⁻⁶` tok/param) validate live end-to-end 600M training throughput, stability, and early unigram/bigram learning (`-1.21` nats, `3.36×` PPL reduction); fluent prose emergence at 600M requires `≥ 6B–12B` pretraining tokens on GPU/multi-node hardware.
   - **ASN.1 Claim Discipline (BCIR Interface Roadmap §4.3):** All ASN.1 vs binary numbers are scoped to this exact x86-64 host and workload. For single fixed-layout structs (`MoETokenRoute`), fixed C binary (`2.04 ns`) is faster than COER (`17.2–22.8 ns`) despite COER's smaller wire footprint (`5 B` / `8 B` vs `12 B`); conversely, `UPER-12` grouped decode wins both size (`-25.0%`) and throughput (`2,441` vs `1,236 Mtok/s` raw16).

---

## 2. Verification & Sanitizer Gate (`Stage 0`)

Every single check in `results/stage0_gate0_verify.json` passed **100%**:
- **Real 10M+ BPE Corpus (PR #828 `bcir_bpe.c` + `bcir_tokload.c`):** `1,956` clean BCIR source/doc/training files (`25.57 MiB` UTF-8) → **`10,494,622` BPE tokens** (`V = 4,096`, `2.555 B/tok`) encoded natively in C in `4,167.4 ms` (`2.52 Mtok/s`), lossless round-trip & SHA-256 verified (`40,994` `BTKS` windows of `T=256`).
- **Real ASN.1 / ECN / Law A3:** `schemas/BCIR-Model600M.asn1` compiled by `bcir.frontends.asn1.lower` + verbatim `cgen.py` (`src/m600codec.{h,c}`); `schemas/BCIR-Model600M-WeightBlock.ecn` parsed cleanly (`6` classes, `10` objects, `biasQ4 = increment:7`); `UPER-12` C vs Python oracle **byte-identical** (`384 B`); 24-layer `StreamPack v4` `DER (4,003 B) → Native (7,435 B)` **byte-identical** (`192.6 µs`).
- **Exact Reverse-Mode AD (Central Finite Differences):** `Arch7d_MoE_Mini` `cos = 0.9999972`, `GQA_Mini` `cos = 0.9999994`.
- **Determinism & Flash-MLA Weight-Absorbed Parity:** `train == eval diff = 0.00e+00`, **`1T == 2T = 0` bit diffs** across training and all 5 packed decode modes, Flash-MLA FP32 absorbed decode vs batched eval max logit diff = **`4.77e-07`**.
- **Clang `23.1.6` ASan + LSan + UBSan:** **`CLANG23_ASAN_LSAN_UBSAN_PASS`** (0 memory errors, 0 leaks, 0 UB across all 19 linked BCIR PR #827–#829 C/C++23 units + generated `m600codec.c`).
- **PR #829 Hardware Digest (`bcir_digest_hw.c`):** `PCLMULQDQ` CRC-32 = **`15,738.9 MB/s`** vs `CRC-SLICE` slicing-by-8 `1,471.2 MB/s` (**`10.70×` speedup**, bit-exact parity).
- **PR #829 C++23 N5 Solvers (`bcir_static_memory.cpp`, `bcir_io_bounds.cpp`, `bcir_dispatch.cpp`):** Exact BnB activation scratch = `G26` lower bound (`6.625 MiB` `BCIR-Opt/ASN1` vs `16.031 MiB` `Dense/PyTorch`, solved in `0.03–0.09 ms`); DRAM roofline = `156.0 tok/s` (`ASN1`) / `127.6 tok/s` (`Opt`) / `9.0 tok/s` (`Dense FP32`).
- **PR #834 24-Layer Pareto DAG (`optimize_precision_pareto`):** Cuts 24L storage **`-28.0%` to `-32.0%`** below `propagate_precision` (`400.5` vs `588.6 MiB` at `Tight_Q8_Anchor`, `348.8` vs `491.7 MiB` at `Mid_MX6_Anchor`) and **`-21.7%` to `-33.9%`** below uniform formats in `634–685 ms`.

---

## 3. Figures

| Figure | Description |
|---|---|
| [`figures/fig1_600m_tokens_per_sec_frontier.png`](figures/fig1_600m_tokens_per_sec_frontier.png) | Decode, prefill, and live training `tokens/second` frontier across all 5 model configurations (`BCIR-ASN1-600M` `39.87 tok/s` = `5.45×` `PyTorch-600M`). |
| [`figures/fig2_600m_context_scaling_128k.png`](figures/fig2_600m_context_scaling_128k.png) | Long-context decode speed and total deploy + context footprint from `T = 256` to `T = 131,072` (128K in `801.5 MiB` vs PyTorch's `8,465 MiB` wall). |
| [`figures/fig3_600m_training_curves_eqtime_eqtok.png`](figures/fig3_600m_training_curves_eqtime_eqtok.png) | Live 180s equal-wall-time training trajectories, held-out Val CE (`Init / EqTok / EqTime`), and context-window training throughput sweep (`T = 128..1024`). |
| [`figures/fig4_asn1_codecs_coer_uper12_hwcrc.png`](figures/fig4_asn1_codecs_coer_uper12_hwcrc.png) | `UPER-12` grouped (`2,441 Mtok/s`, `-25%` bytes), COER `OPTIONAL` `MoETokenRoute` (`5 B` vs `8 B` vs `12 B`), PCLMULQDQ CRC-32 (`10.70×`), and Law A3 proof. |
| [`figures/fig5_cpp23_solvers_roofline_and_pareto24l.png`](figures/fig5_cpp23_solvers_roofline_and_pareto24l.png) | PR #829 C++23 `G26` static-memory optimum, DRAM roofline vs measured decode, and PR #834 24L exact Pareto-DAG precision savings (`-22%` to `-34%`). |
| [`figures/fig6_600m_coherence_mqar_and_p4_fidelity.png`](figures/fig6_600m_coherence_mqar_and_p4_fidelity.png) | Post-training accuracy/diversity, long-range needle probe (`T = 256..1024`), and trained-checkpoint co-gated `P4` frontier (`ASN1 StaticK2` `36.7 tok/s`, `KL = 3.55e-4`). |

---

## 4. Artifact Inventory & Reproduction

All 31 schema, source, result, and figure files are SHA-256 verified in [`results/MANIFEST.json`](results/MANIFEST.json).

- **Schemas:** [`schemas/BCIR-Model600M.asn1`](schemas/BCIR-Model600M.asn1), [`schemas/BCIR-Model600M-WeightBlock.ecn`](schemas/BCIR-Model600M-WeightBlock.ecn)
- **Generated ASN.1 C Codec (`cgen.py` verbatim):** [`src/m600codec.h`](src/m600codec.h), [`src/m600codec.c`](src/m600codec.c)
- **Engine & Solvers (linking 19 BCIR PR #827–#829 C/C++23 units):** [`src/bcir_600m_engine.h`](src/bcir_600m_engine.h), [`src/bcir_600m_engine.c`](src/bcir_600m_engine.c), [`src/bcir_600m_solvers.cpp`](src/bcir_600m_solvers.cpp)
- **PyTorch Baselines & Harness:** [`src/pytorch_600m_models.py`](src/pytorch_600m_models.py), [`src/common_600m.py`](src/common_600m.py)
- **Runners:** [`src/stage0_build_corpus_and_verify.py`](src/stage0_build_corpus_and_verify.py), [`src/stage1_600m_atlas_solvers_and_throughput.py`](src/stage1_600m_atlas_solvers_and_throughput.py), [`src/stage2_600m_training_and_coherence.py`](src/stage2_600m_training_and_coherence.py), [`src/generate_figures_and_manifest.py`](src/generate_figures_and_manifest.py)

```bash
# Re-run end-to-end (with PyTorch 2.15+cpu, NumPy, Matplotlib installed in venv):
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
