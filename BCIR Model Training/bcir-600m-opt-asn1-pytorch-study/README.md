# 600M Tokens/Second Comparative Study & Kernel Targets (1)–(3): `BCIR-Opt-600M` vs `BCIR-ASN1-600M` vs `PyTorch-600M` + 3-Tier `BCIR-HAM` / `TMSAO` Basis

**Date:** 2026-12-02
**Target BCIR revision:** `main >= 46ade582` (post PR #814 ASN.1 performance assessment, PR #827–#829 native C/C++23/MLIR port reaching `93/317` = `29.3% ≈ 30%` native oracle coverage, and PR #834 numerical precision contracts)
**Primary Optimization Objective:** Maximize end-to-end **`tokens/second`** across autoregressive decode, long-context (`256 → 131,072`) decode, prefill (`Chunkwise WY GDN-2 + Tiled GEMM Attn + Single-Barrier Parallel MoE`), live 600M training (`P5`-witnessed Sparse Active-Expert `AdaBF16` + Closed-Form Lazy-AdamW), and 3-tier **BCIR Hierarchical Access Memory (`HAM`: Disk/NVMe → Bounded RAM Cache → `L3–L1` Hotpath)** under verified numerical, determinism, memory-safety, and 4-way co-gated `P4` fidelity contracts.

---

## 1. Confirmed Host Hardware & ISA Scope

Direct hardware probing (`lscpu`, `/sys/devices/system/cpu/cpu0/cache`, `/proc/meminfo`, cold `POSIX_FADV_DONTNEED` I/O — recorded in [`results/stage3_600m_wy_sparse_ham_tmsao.json`](results/stage3_600m_wy_sparse_ham_tmsao.json)):

| Parameter | Measured Host Value | Notes |
|---|---|---|
| **CPU** | `2 vCPU` Intel Xeon Haswell-EP @ `2.30 GHz` (`KVM`) | Single virtualized slice |
| **SIMD / Crypto ISA** | **`AVX2 = True`, `FMA = True`, `F16C = True`, `PCLMULQDQ = True`** | `bcir_digest_probe() == 0x4` |
| **AVX-512 / AMX / SHA-NI** | **`AVX-512 = False`, `AMX = False`, `SHA-NI = False`** | Strictly worked within `AVX2+FMA+F16C+PCLMULQDQ` + 2-thread determinism |
| **Cache Hierarchy** | `L1d = 32 KiB`, `L1i = 32 KiB`, `L2 = 256 KiB`, **`L3 = 45.0 MiB` (`46080K`)** | `45 MiB` L3 holds 600M active layer weights + 64-slot HAM cache |
| **Physical RAM** | **`7.77 GiB`** (`8,342 MiB` MemTotal) | Forces memory-budget discipline (`PyTorch AdamW` 9.3 GiB OOMs) |
| **Tier 3 Disk / Storage** | `585.5 MB/s` cold seq (`POSIX_FADV_DONTNEED`), `1.58 ms` median random `675 KiB` shard read | Immutable `SHA-256` + `PCLMULQDQ` `CRC-32` expert shard pool |
| **Toolchains** | GCC `13.3` (`-O3 -mavx2 -mfma -mf16c -mpclmul -ffp-contract=off -Wall -Wextra -Wpedantic -Werror`), Clang `23.1.6` (`-fsanitize=address,leak,undefined`), `PyTorch 2.15.0+cpu` (`oneDNN/MKL`) | Links **21 production BCIR C11/C++23 units** (`bcir_shard_manifest.c` + `bcir_control_plane.c` added) |

---

## 2. Executive Summary & Headline Results

| Metric (`V = 4,096` native `bcir_bpe.c`, `2.554` UTF-8 B/tok) | `PyTorch-600M` (Dense GQA, FP32 MKL) | `PyTorch-MoE-600M` (Control, FP32 MKL) | `BCIR-Dense-600M` (Control, C11 AVX2) | `BCIR-Opt-600M` (Arch7d-MoE, C11) | `BCIR-ASN1-600M` (Arch7d-MoE + ASN.1) | Best Gain vs `PyTorch-600M` |
|---|---:|---:|---:|---:|---:|---:|
| **Total / Active Parameters** | `608.4M / 608.4M` | `571.9M / 175.6M` | `608.4M / 608.4M` | `604.9M / 204.3M` | `604.9M / 184.8M` *(dyn-K)* | `3.29×` less active |
| **Deploy Weight Footprint (MiB)** | `2,320.8 MiB` | `2,181.7 MiB` | `475.1 MiB` *(het)* | `384.9 MiB` | **`364.7 MiB`** *(HAM 64-slot: `154 MiB`)* | **`6.36×` smaller** (`15.1×` w/ HAM) |
| **Active Read / Token (MiB/tok)** | `2,332.8 MiB` | `681.7 MiB` | `475.1 MiB` | `164.4 MiB` | **`134.4 MiB`** *(L3 `B=8`: `18.0 MiB`)* | **`17.36×` less DRAM** |
| **Autoregressive Decode (`B = 1`)** | `7.26 tok/s` *(Dyn QINT8: `13.42`)* | `15.53 tok/s` | `15.81 tok/s` *(FP32: `9.41`)* | `38.86 tok/s` | **`41.46 tok/s`** *(trained P4: **`40.81`**)* | **`5.71×`** (`3.09×` vs QINT8) |
| **Tier 1 `L3–L1` Batch Decode (`B = 8`)** | — | — | — | `50.27 tok/s` *(0 bit diffs)* | **`53.95 tok/s` (`0` bit diffs vs `B=1`)** | **`7.43×`** vs `PyTorch-600M` |
| **Decode @ `T = 4,096` Context** | `1.29 tok/s` | `5.43 tok/s` | — | `18.57 tok/s` | **`21.08 tok/s`** | **`16.34×` faster** |
| **Decode @ `T = 16,384` Context** | `0.32 tok/s` (`3,089 MiB`) | — | — | `8.42 tok/s` (`444 MiB`) | **`8.53 tok/s` (`424 MiB`)** | **`26.66×` faster** (`7.3×` less RAM) |
| **Decode @ `T = 131,072` (128K!)** | *Exceeds `7.8 GiB`* (`8,465 MiB`) | *Exceeds `7.8 GiB`* (`8,326 MiB`) | — | `1.26 tok/s` (`821.8 MiB`) | **`1.27 tok/s` (`801.5 MiB`)** | **`10.56×` smaller** |
| **Prefill (`T = 256 / 512 / 1024`)** | `79.3 / 83.2 / 78.5 tok/s` | `209.1 / 220.2 / —` (`77.3 GF/s`) | `72.8 / 72.2 / —` (`87.7 GF/s`) | `153.1 / 183.7 / 170.4` (`75.1 GF/s`) | **`164.0 / 196.4 / 195.0`** (`80.3 GF/s`) | **`2.36×` @ `512`, `2.48×` @ `1024`** |
| **Train Context Sweep (`T = 256 / 512 / 1024`)** | `13.1 / 17.3 / — tok/s` | — | — | `32.3 / 35.9 / 33.1 tok/s` | **`34.5 / 36.6 / 35.0 tok/s`** | **`2.63×` @ `256`, `2.12×` @ `512`** |
| **Live 180s Train Race (`T = 256`)** | `12.8 tok/s` (`8` st, `2,048` tok) | `12.9 tok/s` *(st 3: `22.3`)* | — | `33.9 tok/s` (`23` st, `5,888` tok) | **`35.6 tok/s` (`24` st, `6,144` tok)** | **`2.79×` faster** (`3.0×` steps) |
| **Held-Out Val CE (`Init → 180s`)** | `8.3276 → 8.3154` *(Adafactor rel-step)* | — | — | **`8.3493 → 6.9796` (`-1.370`)** | `8.3432 → 6.9828` (`-1.360`) | Full `AdaBF16` in `7.8 GiB` |
| **Live Generation (`3 × 48` tok)** | `7.91 tok/s` (`2/3` ASCII) | — | — | `36.67 tok/s` (`3/3` ASCII) | **`40.78 tok/s` (`100%` TokenDFA)** | **`5.16×` faster** + `100%` grammar |

---

## 3. Kernel Targets (1)–(3) Breakdown (`Stage 3`)

### 3.1 Target (1): Chunkwise WY Blocked `GDN-2` (`C = 32`) + Tiled GEMM Attention + Single-Barrier Parallel MoE

- **Algorithmic & Systems Fix:** Replaced serial token-by-token `GDN-2` recurrence with a **Chunkwise WY Blocked `GDN-2` (`C = 32`)** formulation executing all 7 intra- and inter-chunk matrix ops (`K@K^T`, `K_bg@S`, `T_wy@B_rhs`, `Q@K^T`, `Q_g@S`, `M_att@U`, `K_end^T@U`) on `bcir_tensor_mm_kblock` across 16 head tasks via `bcir_tensor_pool_run` (with exact FP64 unit lower-triangular $T_{\text{wy}} = A^{-1}$). Paired with 2-thread tiled GEMM causal attention (`BQ = 64`) and single-barrier 2-thread parallel routed MoE with deterministic `e = 0..E-1` scatter (`48 → 1` barrier/layer).
- **Determinism & Accuracy Witnesses:** Micro-witness `wy_max = 2.68e-7`, `attn_max = 1.19e-7`, `moe_max = 1.79e-6`, **`1T == 2T = 0` bit diffs across all three**. Real 600M `T = 128` full-model logit parity vs legacy serial: `max_abs = 6.42e-6`, `rel_l2 = 3.87e-6`, `ce_diff = 6.23e-8`.
- **Controlled 600M Prefill Ablation (`results/stage3_wy_prefill_ablation.csv`):**
  - `BCIR-ASN1-600M`: `136.4 → 180.5 tok/s` (`1.32×`) @ `T = 256`; **`116.5 → 187.1 tok/s` (`1.61×`) @ `T = 512`** (and **`196.4 tok/s` / `80.3 GF/s`** @ `T = 512`, **`195.0 tok/s`** @ `T = 1024` in Stage 1 — **exceeding `PyTorch-MoE-600M`'s `77.3 GF/s` MKL throughput with zero BLAS dependency**; raw `tok/s` gap narrows to `10.8%` because `PyTorch-MoE` has `175.6M` active params vs `BCIR-ASN1`'s `184.8M`).
  - `BCIR-Opt-600M`: `135.8 → 163.4 tok/s` (`1.20×`) @ `T = 256`; **`113.5 → 176.0 tok/s` (`1.55×`) @ `T = 512`** (`183.7 tok/s` / `75.1 GF/s` in Stage 1).
  - `BCIR-Dense-600M`: `51.5 → 75.5 tok/s` (`1.47×`, `95%` of `PyTorch-600M` MKL `79.3 tok/s`).

### 3.2 Target (2): `P5`-Witnessed Sparse Active-Expert `AdaBF16` & Closed-Form Lazy-AdamW Momentum Catch-Up

- **Formal `P5-A` & `P5-B` Witnesses (`bcir_600m_verify_p5_sparse_opt`):**
  - **`P5-A` (12-step multi-expert Sparse vs Dense `AdaBF16` on 16-expert Arch7d-MoE, `skip = 45.8%`):** Register-only exact FP32 wake-up replay (`delta <= 8`) + $O(1)$ closed-form `lazy_adabf16_coeffs` (`delta > 8`) achieves **`max_weight_abs_diff = 5.96e-8` (1 FP32 ULP)**, `rel_l2 = 9.94e-9`, **`max_loss_abs_diff = 0.00e+00`**, and **`1T == 2T = 0` bit diffs**!
  - **`P5-B` (20-step full `AdamW` `(m_t, v_t)` closed-form geometric-series momentum catch-up over a 10-step sleep window):** Lazy catch-up matches Dense `AdamW` to **`1.19e-7`** (`rel_l2 = 5.79e-7`), whereas naive skipping diverges by **`3.55e-3` (`30,000×` worse)** — demonstrating why closed-form momentum catch-up is mandatory when `m_t != 0`.
- **Controlled 600M Live Training Recovery (`results/stage3_sparse_opt_ablation.csv`):**
  - Fused 2-thread row-major AVX2+FMA `AdaBF16` + precomputed `inv_sqrt_vc` (eliminating column-major cache thrashing and 605M `sqrt()` calls) + sparse active-expert lazy tracking cut optimizer time **`11.8×–12.7×` (`6,660–6,759 ms → 527–570 ms`)**!
  - **`BCIR-ASN1-600M` (`T = 256`):** `17.34 →` **`35.68 tok/s` (`+105.8%`)** (`wall = 14.77 s → 7.17 s`, `opt = 6.76 s → 0.55 s`). At `T = 64`: `6.79 →` **`20.68 tok/s` (`+204.5%`)**.
  - **`BCIR-Opt-600M` (`T = 256`):** `17.29 →` **`33.43 tok/s` (`+93.3%`)** (`wall = 14.80 s → 7.66 s`, `opt = 6.66 s → 0.57 s`). At `T = 64`: `6.46 →` **`19.15 tok/s` (`+196.5%`)**.
  - **Live 180s Equal-Wall-Time Training Impact (`Stage 2`):** `BCIR-Opt-600M` jumped `15.8 →` **`33.9 tok/s`** (`11 → 23` steps, `5,888` tokens) and `BCIR-ASN1-600M` jumped `16.3 →` **`35.6 tok/s`** (`11 → 24` steps, `6,144` tokens — **`2.79×` faster** and **`3.0×` more steps** than `PyTorch-600M`'s `12.8 tok/s` / `8` steps)! On trained weights, **`BCIR-Opt BCIRQ8_I8` (`34.51 tok/s`, `ΔCE = -0.0001`, `KL = 4.61e-4`, `93.8%` top-1)** joined `ASN1_CHOICE_DynK_m003` (`40.81 tok/s`, `100%` top-1) and `ASN1_CHOICE_StaticK2` (`38.39 tok/s`, `100%` top-1) in clearing all four co-gated `P4` gates!

### 3.3 Target (3): 3-Tier `BCIR-HAM` Sharding/Caching, `L3–L1` Hotpath Batch Decode, `BSHM` v0 & `TMSAO` Basis

- **Live 3-Tier `HAM` Sharded Decode (`BCIR-ASN1-600M`, `384` `UPER-Q4` experts = `243.0 MiB` on Tier 3 Disk, `POSIX_FADV_DONTNEED`, `SHA-256` + `PCLMULQDQ` `CRC-32`, `0` bit diffs vs All-in-RAM & `R11 data_gen` epoch invalidation verified on all 19 configs — `results/stage3_ham_sharding_sweep.csv`):**
  - `All_In_RAM` ceiling (`243.0 MiB` experts): **`40.66 tok/s`** (`24.6 ms/tok`, `io = 0.0 ms`).
  - `NoCache_ColdDisk` (`0` slots): **`11.41 tok/s`** (`87.6 ms/tok`, `io = 59.0 ms`).
  - **Scan-Thrashing Cliff (`32` slots = `20.2 MiB` = `8.3%` of disk pool, `< L × k_avg`):** `HAM_LRU` collapses to **`0.0%` hit / `10.65 tok/s`**, whereas scan-resistant **`HAM_LFU_HotPin` achieves `71.5%` hit and `22.42 tok/s` (`2.11×` faster than LRU, `1.96×` faster than cold disk)**!
  - **Working-Set Knee (`64` slots = `40.5 MiB` = `16.7%` of disk pool, fits inside `45 MiB` L3!):** **`HAM_LRU` reaches `99.4%` hit and `40.98 tok/s` (`io = 0.5 ms`) — matching `All_In_RAM` (`40.66 tok/s`) while shrinking resident expert RAM `6.0×` (`243 → 40.5 MiB`, total resident model `154 MiB`)**!
  - **2-vCPU Async Prefetcher Finding:** `HAM_Lookahead_Prefetch` cuts I/O stalls to `0.0–0.8 ms`, but spawning a 3rd userspace `pthread` on a 2-vCPU host steals cycles from the 2 AVX2 compute workers (`comp` `24.5 → 33.2–36.0 ms/tok`), directly motivating **zero-thread `io_uring`/DMA completion queues (`HAM-UPG-3`)** for small-core edge CPUs.
  - **Uniform-Routing Control (`zipf_domain_trace = 0`):** `64` slots achieves `10.1%` (`LRU`, `12.48 tok/s`) / `16.6%` (`LFU_HotPin`, `13.22 tok/s`), and `144` slots achieves `40.5%` (`13.94 tok/s`), honestly bounding HAM's benefit to domain-local/Zipfian routing.
- **Tier 1 `L3–L1` Hotpath Multi-Token Batch Decode (`results/stage3_l3_hotpath_batch.csv`, raw `bit_diffs_vs_b1 == 0`):**
  - `BCIR-ASN1-600M`: `41.17 tok/s (B=1, 144 MiB/tok)` → `47.59 (B=2)` → `52.51 (B=4, 36 MiB/tok)` → **`53.95 tok/s (B=8, 18 MiB/tok, 7.43× PyTorch-600M)`**!
  - `BCIR-Opt-600M`: `40.37 (B=1)` → `49.01 (B=2)` → `51.31 (B=4)` → `50.27 tok/s (B=8, 1.45× direct)`.
- **Compiler Lowering, `BSHM` v0 Sharding, 5-Level `bcir_io_roofline` & Honest `TMSAO-1..4` Ledger (`results/stage3_ham_5level_roofline.csv`):**
  - Lowered a full 24-layer `BCIR-ASN1-600M` `HAMWorkload` (`72` resources, `72` accesses) through `bcir.kbcir.ham.lower_ham_workload()` → **`359` verified actions (`0` `verify_ham_plan()` errors)** → canonical `75,401 B` `StreamPack v4` → cut into `4` freestanding `BSHM` v0 shards (`bcir_shard_manifest.c`) in `4.68 ms`, reassembled **byte-identically** in `3.19 ms`, and **refused 1-bit tamper (`tamper_refused = True`)**.
  - **5-Level `bcir_io_roofline`:** Shows `B = 1` All-in-RAM (`136.3 tok/s` ceiling) is `DRAM_18GBs`-bound (`7.34 ms`), `B = 2/4/8` L3-Hotpath (`191.2 tok/s`) shifts into `Compute_AVX2_FMA`-bound (`dram = 0.00 ms` at `B = 4, 8`), `HAM 95% hit` stays `DRAM`-bound (`disk = 2.10 ms < dram = 7.34 ms` — holding even for projected `1.2B-MoE` at `111.7 tok/s` and `2.4B-MoE` at `91.9 tok/s` ceilings!), while `<= 75%` hit transitions to `Tier3_Disk_IO`-bound.
  - **Honest `TMSAO-1..4` Classification:** `TMSAO-1` verified on closed subproblems (`bcir_static_memory` `G26` exact `6.625 MiB`, `24L` `optimize_precision_pareto` exact DAG); `TMSAO-2` verified with explicit `(L, U)` roofline/pebble gaps; **`TMSAO-3` EXPLICITLY REFUSED** per BCIR `G7` / Stage 6 two-target bare-metal PMU rule (single virtualized KVM host); `TMSAO-4` verified end-to-end. Five concrete BCIR HAM upgrades (`HAM-UPG-1..5`) are archived in `stage3_600m_wy_sparse_ham_tmsao.json`.

---

## 4. Verification & Sanitizer Gate (`Stage 0`)

Every single check in [`results/stage0_gate0_verify.json`](results/stage0_gate0_verify.json) passed **100%**:
- **Real 10.51M BPE Corpus (`bcir_bpe.c` + `bcir_tokload.c`):** `25.60 MiB` → `10,512,967` BPE tokens (`V = 4,096`, `2.554 B/tok`, `2.64 Mtok/s`, lossless round-trip, `41,066` `BTKS` windows SHA-256 verified).
- **ASN.1 / ECN / Law A3 / `BSHM` v0:** `UPER-12` byte-identical (`384 B`, `2,441 Mtok/s` grouped decode); Law A3 24L `DER (4,003 B) → Native (7,435 B)` byte-identical (`184.5 µs`); `PCLMULQDQ` CRC-32 = `15,999 MB/s` (`9.96×` vs slicing-by-8); `lower_ham_workload()` + `BSHM` v0 byte-identical & tamper-refused.
- **Exact AD, Determinism, `MXFP6`, `WY`, `P5-A/B`, `HAM`, `L3`:** `Arch7d_MoE_Mini cos = 0.9999968`, `GQA_Mini cos = 0.9999994`, `train == eval = 0.0`, **`1T == 2T = 0` bit diffs** across train, all 5 decode modes, WY GDN-2, Tiled Attn, Parallel MoE, and Sparse `AdaBF16`; `MXFP6_E2M3` `64/64` codepoints & `67 × 128` matvec `0` bit diffs; `P5-A` `5.96e-8` / `0.00e+00` loss diff; `P5-B` `1.19e-7` vs naive `3.55e-3`; `HAM` `0` bit diffs & `coherency_invalidation_ok = 1`; `L3 B=4` `0` bit diffs.
- **Clang `23.1.6` ASan + LSan + UBSan:** **`CLANG23_ASAN_LSAN_UBSAN_PASS`** (`0` errors, `0` leaks, `0` UB across all 21 linked BCIR C/C++23 units + `m600codec.c` + WY + P5 + HAM async prefetcher + L3 batch decode + 5-level roofline).

---

## 5. Figures (`39` SHA-256-Verified Artifacts in [`results/MANIFEST.json`](results/MANIFEST.json))

| Figure | Description |
|---|---|
| [`figures/fig1_600m_tokens_per_sec_frontier.png`](figures/fig1_600m_tokens_per_sec_frontier.png) | Decode (`41.46 tok/s`), upgraded WY prefill (`196.4 tok/s`), and upgraded live training (`35.6 tok/s`) frontier across all 5 model configs. |
| [`figures/fig2_600m_context_scaling_128k.png`](figures/fig2_600m_context_scaling_128k.png) | Long-context decode speed & deploy+KV footprint from `T = 256` to `T = 131,072` (`1.27 tok/s` at `128K` in `801.5 MiB` vs PyTorch's `8,465 MiB` wall). |
| [`figures/fig3_600m_training_curves_eqtime_eqtok.png`](figures/fig3_600m_training_curves_eqtime_eqtok.png) | Live 180s equal-wall-time training (`23–24` steps / `5,888–6,144` tok vs PyTorch `8` steps), held-out Val CE, and context-window sweep (`36.6 tok/s` @ `T = 512`, `35.0` @ `T = 1024`). |
| [`figures/fig4_asn1_codecs_coer_uper12_hwcrc.png`](figures/fig4_asn1_codecs_coer_uper12_hwcrc.png) | `UPER-12` grouped (`2,441 Mtok/s`, `-25%` bytes), COER `OPTIONAL` `MoETokenRoute`, PCLMULQDQ CRC-32 (`9.96×`), and Law A3 proof. |
| [`figures/fig5_cpp23_solvers_roofline_and_pareto24l.png`](figures/fig5_cpp23_solvers_roofline_and_pareto24l.png) | PR #829 C++23 `G26` static-memory optimum, DRAM roofline vs measured decode, and PR #834 24L exact Pareto-DAG precision savings (`-23%` to `-32%`). |
| [`figures/fig6_600m_coherence_mqar_and_p4_fidelity.png`](figures/fig6_600m_coherence_mqar_and_p4_fidelity.png) | Post-training accuracy/diversity, long-range needle probe (`T = 256..1024`), and trained-checkpoint 4-way co-gated `P4` frontier (`ASN1 Dyn-K` **`40.8 tok/s`**, `BCIRQ8` `34.5 tok/s`). |
| [`figures/fig7_wy_gdn2_sparse_adabf16_and_ham_tmsao.png`](figures/fig7_wy_gdn2_sparse_adabf16_and_ham_tmsao.png) | **New:** 4-panel Kernel Targets (1)–(3) synthesis — Chunkwise WY `GDN-2` prefill (`1.61×`), `P5` Sparse `AdaBF16` training recovery (`+93%–+205%`, `opt` `12×` faster), live 3-tier `BCIR-HAM` sharded decode (`41.0 tok/s` in `40.5 MiB` cache; `LFU` `2.11×` over `LRU` at `20.2 MiB`), and Tier 1 `L3–L1` batch decode (`53.95 tok/s` at `B = 8`) vs 5-level `bcir_io_roofline`. |

---

## 6. Reproduction

Requires `Mecca-Research/Binary-Correspondence-Intermediate-Representation` at **`main >= 46ade582`**, GCC 13+ / G++ 13+, and Python 3.12+ with `torch` (`2.15+cpu`), `numpy`, and `matplotlib`:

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
python3 -u src/stage3_600m_wy_sparse_ham_tmsao.py --part wy_opt
python3 -u src/stage3_600m_wy_sparse_ham_tmsao.py --part ham_l3
python3 -u src/stage3_600m_wy_sparse_ham_tmsao.py --part tmsao
python3 -u src/stage3_600m_wy_sparse_ham_tmsao.py --part merge
python3 -u src/generate_figures_and_manifest.py
```
