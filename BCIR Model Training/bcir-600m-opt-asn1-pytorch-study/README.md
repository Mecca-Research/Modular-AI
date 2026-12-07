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
| **Tier 3 Disk / Storage** | `661.2 MB/s` cold seq (`POSIX_FADV_DONTNEED`), `1.55 ms` median random `675 KiB` shard read | Immutable `SHA-256` + `PCLMULQDQ` `CRC-32` expert shard pool |
| **Toolchains** | GCC `13.3` (`-O3 -mavx2 -mfma -mf16c -mpclmul -ffp-contract=off -Wall -Wextra -Wpedantic -Werror`), Clang `23.1.6` (`-fsanitize=address,leak,undefined`), `PyTorch 2.15.0+cpu` (`oneDNN/MKL`) | Links **22 production BCIR C11/C++23 units** (`bcir_shard_manifest.c`, `bcir_control_plane.c`, `bcir_kplan.c`) |

---

## 2. Executive Summary & Headline Results

| Metric (`V = 4,096` native `bcir_bpe.c`, `2.554` UTF-8 B/tok) | `PyTorch-600M` (Dense GQA, FP32 MKL) | `PyTorch-MoE-600M` (Control, FP32 MKL) | `BCIR-Dense-600M` (Control, C11 AVX2) | `BCIR-Opt-600M` (Arch7d-MoE, C11) | `BCIR-ASN1-600M` (Arch7d-MoE + ASN.1) | Best Gain vs `PyTorch-600M` |
|---|---:|---:|---:|---:|---:|---:|
| **Total / Active Parameters** | `608.4M / 608.4M` | `571.9M / 175.6M` | `608.4M / 608.4M` | `604.9M / 204.3M` | `604.9M / 184.8M` *(dyn-K)* | `3.29×` less active |
| **Deploy Weight Footprint (MiB)** | `2,320.8 MiB` | `2,181.7 MiB` | `475.1 MiB` *(het)* | `384.9 MiB` | **`364.7 MiB`** *(HAM 64-slot proj. packed: `162.2 MiB`)* | **`6.36×` smaller** (`14.3×` w/ HAM) |
| **Active Read / Token (MiB/tok)** | `2,332.8 MiB` | `681.7 MiB` | `475.1 MiB` | `164.3 MiB` *(L3 `B=8`: `39.5`)* | **`136.9 MiB`** *(L3 `B=8` exact distinct-exp: **`33.4 MiB`**)* | **`17.0×` less DRAM** (`B=1`) |
| **Autoregressive Decode (`B = 1`)** | `7.26 tok/s` *(Dyn QINT8: `13.42`)* | `15.53 tok/s` | `15.81 tok/s` *(FP32: `9.41`)* | `38.86 tok/s` | **`41.46 tok/s`** *(trained P4: **`40.81`**)* | **`5.71×`** (`3.09×` vs QINT8) |
| **Tier 1 `L3–L1` Batch Decode (`B = 4 / 8`)** | — | — | — | `40.79 /` **`55.71 tok/s`** *(0 bit diffs)* | **`55.46 / 54.71 tok/s`** *(0 bit diffs vs `B=1`)* | **`7.64×–7.67×`** vs `PyTorch-600M` |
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
  - *Memory accounting discipline:* In every bounded-cache / disk-backed HAM run (`packed_experts_freed_before_timing = 1`), all `384` packed expert payloads (`243.0 MiB`) are physically `free()`d and nulled before creating the bounded Tier 2 cache and timing decode. Because the multi-config benchmark harness retains the caller's FP32 parent model across sweep points to avoid rebuilding 2.4 GiB weights 19 times, `projected_packed_serving_mib` (`backbone_l3_mib + ram_cache_mib`) reports the standalone packed serving footprint rather than total harness process RSS.
  - `All_In_RAM` ceiling (`384` slots / `243.0 MiB` experts, `364.65 MiB` packed serving): **`41.26 tok/s`** (`24.2 ms/tok`, `io = 0.0 ms`).
  - `NoCache_ColdDisk` (`0` slots / `121.65 MiB` backbone): **`11.13 tok/s`** (`89.9 ms/tok`, `io = 62.1 ms`).
  - **Scan-Thrashing Cliff (`32` slots = `20.2 MiB` = `8.3%` of disk pool, `< L × k_avg`):** `HAM_LRU` collapses to **`0.0%` hit / `10.32 tok/s`**, whereas scan-resistant **`HAM_LFU_HotPin` achieves `71.6%` hit and `20.43 tok/s` (`1.98×` faster than LRU, `1.84×` faster than cold disk)**!
  - **Working-Set Knee (`64` slots = `40.5 MiB` = `16.7%` of disk pool, fits inside `45 MiB` L3!):** **`HAM_LRU` reaches `99.5%` hit (`3` misses in 16 steps) and `40.40 tok/s` (`io = 0.2 ms`)** (`HAM_LFU_HotPin`: `99.5%` hit, `39.25 tok/s`) — achieving **`97.9%` of `All_In_RAM` (`41.26 tok/s`)** while shrinking packed expert RAM **`6.0×`** (`243.0 → 40.5 MiB`, projected standalone packed serving footprint `162.15 MiB` vs `364.65 MiB`)!
  - **2-vCPU Async Prefetcher Finding:** `HAM_Lookahead_Prefetch` keeps I/O stalls at `0.2 ms`, but spawning a 3rd userspace `pthread` on a 2-vCPU host steals cycles from the 2 AVX2 compute workers (`comp` `24.2 → 33.7–35.8 ms/tok`, `27.8–29.4 tok/s`), directly motivating **zero-thread `io_uring`/DMA completion queues (`HAM-UPG-3`)** for small-core edge CPUs.
  - **Uniform-Routing Control (`zipf_domain_trace = 0`):** `64` slots achieves `10.1%` (`LRU`, `11.57 tok/s`) / `16.7%` (`LFU_HotPin`, `11.23 tok/s`), and `144` slots achieves `40.5%` (`14.27 tok/s`), honestly bounding HAM's benefit to domain-local/Zipfian routing.
- **Tier 1 `L3–L1` Hotpath Multi-Token Batch Decode (`results/stage3_l3_hotpath_batch.csv`, raw `bit_diffs_vs_b1 == 0`, exact shared backbone + per-token MLA `wkv_b` + distinct selected routed experts per batch):**
  - `BCIR-ASN1-600M`: `41.77 tok/s (B=1, ws 136.9 MiB = 136.9 MiB/tok)` → `46.87 (B=2, ws 160.2 MiB = 80.1 MiB/tok)` → **`55.46 (B=4, ws 203.1 MiB = 50.8 MiB/tok, 1.41× direct, 7.64× PyTorch-600M)`** → `54.71 tok/s (B=8, ws 267.5 MiB = 33.4 MiB/tok amortized, 1.32× direct)`.
  - `BCIR-Opt-600M`: `38.27 (B=1, ws 164.3 MiB = 164.3 MiB/tok)` → `39.19 (B=2, ws 194.2 MiB = 97.1 MiB/tok)` → `40.79 (B=4, ws 243.6 MiB = 60.9 MiB/tok)` → **`55.71 tok/s (B=8, ws 316.3 MiB = 39.5 MiB/tok amortized, 1.42× direct, 7.67× PyTorch-600M)`**.
  - *Distinct working-set vs amortized traffic accounting:* With disjoint token streams at `B = 8`, shared layers (`~100.3 MiB`) amortize `8×`, while disjoint routing activates `~9.3` distinct experts/layer (`~141.5 MiB`) for `BCIR-ASN1` (`267.5 MiB` distinct batch working set, `33.4 MiB/tok` amortized) and `~12` distinct experts/layer for `BCIR-Opt` (`316.3 MiB` working set, `39.5 MiB/tok` amortized). Because the distinct batch working set (`267.5–316.3 MiB`) exceeds the `45 MiB` L3 cache, weights stream from DRAM once per batch rather than staying L3-resident across batches, while each loaded weight row is reused across `B` tokens inside `L1d`/`L2`/`L3`.
- **Compiler Lowering, `BSHM` v0 Sharding, 5-Level `bcir_io_roofline` & Honest `TMSAO-1..4` Ledger (`results/stage3_ham_5level_roofline.csv`):**
  - Lowered a full 24-layer `BCIR-ASN1-600M` `HAMWorkload` (`72` resources, `72` accesses) through `bcir.kbcir.ham.lower_ham_workload()` → **`359` verified actions (`0` `verify_ham_plan()` errors)** → canonical `75,401 B` `StreamPack v4` → cut into `4` freestanding `BSHM` v0 shards (`bcir_shard_manifest.c`, `4.68 ms`), reassembled **byte-identically** (`3.20 ms`), and **refused 1-bit tamper (`tamper_refused = True`)**.
  - **5-Level `bcir_io_roofline` (distinct `batch_working_set_mib` for L3/DRAM capacity & Hong-Kung pebble accounting, normalized by `batch_tokens`):** Shows `B = 1` All-in-RAM (`ws = 136.9 MiB`, `dram = 7.32 ms`, `pebble_l3_excess = 91.9 MiB`, `136.7 tok/s` ceiling) is `DRAM_18GBs`-bound, whereas `B = 2/4/8` (`ws = 160.2 / 203.1 / 267.5 MiB`, `pebble_l3_excess = 115.2 / 158.1 / 222.5 MiB`) amortize per-token DRAM traffic down to `dram = 4.34 / 2.79 / 1.87 ms/tok` (below `compute = 5.23 ms`), shifting the roofline into `Compute_AVX2_FMA`-bound (`191.2 tok/s` ceiling); `HAM 95% hit` stays `DRAM`-bound (`disk = 1.85 ms < dram = 7.32 ms` — holding even for projected `1.2B-MoE` at `111.7 tok/s` and `2.4B-MoE` at `91.9 tok/s` ceilings!), while `<= 75%` hit transitions to `Tier3_Disk_IO`-bound (`107.8 / 53.9 / 26.9 tok/s`).
  - **Honest `TMSAO-1..4` Classification:** `TMSAO-1` verified on closed subproblems (`bcir_static_memory` `G26` exact `6.625 MiB`, `24L` `optimize_precision_pareto` exact DAG); `TMSAO-2` verified with explicit `(L, U)` roofline/pebble gaps; **`TMSAO-3` EXPLICITLY REFUSED** per BCIR `G7` / Stage 6 two-target bare-metal PMU rule (single virtualized KVM host); `TMSAO-4` verified end-to-end. Five concrete BCIR HAM upgrades (`HAM-UPG-1..5`) are archived in `stage3_600m_wy_sparse_ham_tmsao.json`.

### 3.4 Stage 4: HAM Systems & Haswell-EP Microarchitecture Deep-Dive (`results/stage4_600m_ham_systems_deep_dive.json`)

Empirical investigation of six systems/microarchitecture hypotheses on the confirmed 2-vCPU Xeon Haswell-EP (`AVX2/FMA/F16C/PCLMULQDQ`, NO `AVX-512`/`AMX`, `L3 = 45 MiB`, `7.77 GiB` RAM), driven by the verified Stage 0 BPE corpus (`bcir_corpus_v4096.btks` via `load_corpus_tokens()`, `11,006,005` tokens, `btks_payload_sha256` recorded in JSON):

1. **NVMe-to-RAM Bandwidth Wall, Batched Cold-Disk Amortization & Live `1.67B`/`3.18B` OOC MoE (`stage4_nvme_bandwidth_wall.csv`, `stage4_ham_batch_disk.csv`, `stage4_ooc_moe_scale.csv`):**
   - *5-Level Roofline (`measured_host_bw = 661.2 MB/s` vs `modelled_nvme_gen4 = 7,000 MB/s`):* Dense streaming stalls at **`1.33 tok/s`** (`Dense 600M` on host virtio `661 MB/s`) and **`3.95 tok/s`** (`Dense 3B Q4` on modelled Gen4 NVMe `7 GB/s`, rising to `12.27 tok/s` at `B = 16`). By contrast, `MoE` sparsity + `HAM 95%` hit keeps disk traffic at `1.17–2.10 MiB/tok`, lifting the roofline to **`136.7 tok/s` (`MoE 600M`, host BW)** and **`136.3 tok/s` (`MoE 3B`, modelled Gen4 NVMe)** (`91.9 tok/s` even on host `661 MB/s` virtio!).
   - *Live Multi-Stream Batched Cold-Disk HAM (`NoCache_ColdDisk`, `0` RAM slots, `0` bit diffs vs All-in-RAM):* Amortizing cold disk reads across `B = 1 → 4 → 8` shrinks disk traffic **`6.04×` (`22.94 → 7.55 → 3.80 MiB/tok`)**, lifting decode **`3.11×` (`6.09 → 14.47 → 18.93 tok/s` with zero expert RAM cache)**. At `32` slots (`20.2 MiB`), `HAM_LFU_HotPin` delivers **`77.2%` hit (`20.89 tok/s`, `3.43×` vs `NoCache`)** at `B = 1`, hits the multi-stream working-set cliff (`0%` hit) at `B = 4` (`18.95 tok/s`), and reaches **`23.85 tok/s` at `B = 8`** via batch amortization.
   - *Live Out-of-Core `1.67B` & `3.18B` MoE inside `7.8 GiB` VM (`SHA-256` + `PCLMULQDQ CRC-32`, `0` bit diffs, `R11` coherent, fail-closed on shard errors):* Streaming `810 MiB` (`1.67B`, `24L × 32E`) and `1,620 MiB` (`3.18B`, `24L × 64E`) expert pools from cold disk through a `64`-slot (`189.2 MiB` projected total RAM, `4.3×–8.6×` smaller than disk!) `HAM_LFU_HotPin` cache achieves **`95.8%` hit**, **`62.0` / `71.7 tok/s` MoE stage (`35.6` / `38.5 tok/s` est. full model — `4.38×–4.88×` faster than `NoCache`'s `7.3` / `8.8 tok/s` est. full)**.
2. **2-Core Cache Coherency & False Sharing (`stage4_cache_coherency.csv`, matched 4-row AVX2 GEMV microkernel, `0` bit diffs across all modes):**
   - Keeping activation vector `x` read-only (`MESI-S`) while interleaving **matched 4-row (`16 B` = 1/4 of a 64B cache line)** output blocks across 2 cores (`Interleaved_FalseSharing`) isolates true cross-core cache-line ownership effects with zero microkernel confound: non-interleaved partitioning beats interleaved false sharing by **`+5%–+6%` (`240.36 → 225.71–229.60 µs`)** on `4096×1024 FP16`, **`+7.1%` (`1.07×`, `81.94 → 76.49 µs` with `Static_2Core_64B_Aligned`)** on `1024×1024 UPER-Q4`, and **`+5.5%` (`1.055×`, `39.29 → 41.44 tok/s` median with `Dynamic_Chunk64_Prior`; `Unaligned_HalfSplit` `40.18`, `Static_2Core_64B_Aligned` `39.49`)** on full 600M decode (odd-row `390×1024 FP16` sits within KVM noise at `16.78–17.68 µs`, `45.5–47.9 GB/s`).
   - *Key microarchitecture insight:* Because each 4-row `K = 1024` dot product performs `4,096` read-only MACs before writing 16 bytes once at the end of the inner loop, isolated output-vector false sharing accounts for `1%–7%` (whereas 4-row register blocking of `x` dominates by `~2.4×`), and 64B-aligned non-interleaved row partitioning (`Dynamic_Chunk64` or `Static_2Core_64B_Aligned`) eliminates cross-core cache-line ownership ping-pong at `0` bit diffs.
3. **Haswell AVX2 In-Register Dequantization vs Pre-Unpacked Hot Weights Crossover (`stage4_dequant_vs_preunpack.csv`):**
   - *L3-Resident Hot Matrix (`2048×1024`, fits inside `45 MiB` L3):* Without `AVX-512 VNNI`/`AMX`, pre-unpacked **`FP16 F16C` (`4.00 MiB`, `vcvtph2ps`) wins decisively at `B = 1` (`7,915.5 op/s`, `33.2 GF/s`)** — **`+23.2%` faster than `UPER_Q4` (`6,425.1`), `+86.7%` faster than `MXFP6` (`4,240.5`), `+20.8%` faster than `BCIR_Q8` (`6,553.6`), and `+56.8%` faster than `FP32` (`5,049.6`)** — and at **`B = 4` (`11,191.7 op/s`, `46.9 GF/s`, `+57.9%` vs `UPER_Q4`)** (`PreUnpack_FP32` wins `B = 8` at `10,184.8 op/s`, `42.7 GF/s`).
   - *Full 600M DRAM-Streaming Decode (`ws = 134–760 MiB >> 45 MiB` L3):* The regime flips! **`ASN1_InReg_Q4_MXFP6` (`365 MiB`) leads BOTH `B = 1` (`40.61 tok/s` vs `AllQ8` `39.44` and `AllFP16` `39.13`) AND `B = 8` (`60.60 tok/s` vs `AllFP16` `59.12` and `AllQ8` `56.78`)** at **`3.16×` smaller total weight footprint (`365` vs `1,154 MiB`)**, while `AllFP16` peaks at `B = 4` (`58.77` vs `55.01 tok/s`). Optimal Haswell HAM policy: keep cold/streaming RAM & disk weights quantized (`UPER-Q4`/`MXFP6`/`Q8`), and pre-unpack only the `<= 24–32 MiB` L3-resident hot slice to `FP16` (`F16C`).
4. **Tiered L3-Pinned Sinks (`S=4`) + Sliding Window (`W=512`) + Cold `Q8`/`Q4` MLA KV-Cache (`4K → 128K`, `stage4_kv_tiered_scaling.csv`, `1T == 2T = 0` bit diffs):**
   - Pins `S = 4` attention sinks + `W = 512` recent tokens in FP32 inside shared L3 (`3.4 MiB` across all 6 MLA layers) while quantizing cold latent KV blocks (`blk = 32`) in RAM streamed with `_mm_prefetch`:
   - At **`128K` (`T = 131,072`)**: `KV_FP16_Baseline` (`432.0 MiB`, `1.18 tok/s`, `KL = 4.31e-4`) loses greedy argmax (**`top1 = 0`**) on real BPE text, whereas pinning the `3.4 MiB` L3 FP32 sink+window preserves **`top1 = 1`** across `4K–128K` for BOTH **`KV_L3SinkWin_ColdQ8` (`232.0 MiB` KV [`3.72×` smaller vs FP32], `596.6 MiB` total serving, `1.21 tok/s`, `KL = 1.12e-3`, `top1 = 1`)** and **`KV_L3SinkWin_ColdQ4` (`124.4 MiB` KV [`6.95×` smaller], `489.1 MiB` total serving — `17.3×` smaller than `PyTorch-600M`'s `8,465 MiB` — at `1.19 tok/s`, `KL = 1.36e-3`, `top1 = 1`)**, while outrunning `KV_FP32` at `4K` (`20.33`/`20.29` vs `18.84 tok/s`), `16K` (`8.01` vs `7.96`), and `64K` (`2.35`/`2.34` vs `2.34`).
   - Verified PR #836 [`bcir.kbcir.context_shard`](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/main/bcir/kbcir/context_shard.py) quiescent activation on the `128K ColdQ4` KV shard (`quiescent_activation_ok = True`, `non_quiescent_refused = True`, `HAMResource` `126,877,696 B`).
5. **Small-Batch Training Disadvantage Audit, GA Amortization & Out-of-Core `AdaBF16` (`stage4_train_batch_ga.csv`):**
   - `T = 32, GA = 1` suffers severe arithmetic intensity collapse (`5.6 FLOPs/Byte`, `opt = 16.3%`), stalling at **`11.61 tok/s`** (`3.24×` slower than peak).
   - Raising `GA = 1 → 4` amortizes optimizer sweeps `3.1×–3.4×` at fixed activation memory (with per-microbatch `dg_fn` reset verified by a `GA = 2` vs `GA = 1` identical-microbatch gradient-norm equality check in Stage 0): `T = 64` jumps `18.86 → 22.61 tok/s` (`opt 15.8% → 4.8%`), `T = 128` jumps `26.82 → 30.93 tok/s` (`opt 11.5% → 3.4%`), and **`T = 256, GA = 4` (`eff = 1,024`) reaches `37.66 tok/s` (`AI = 87.5 F/B`, `opt = 2.2%`)**, beating `T = 512, GA = 1` (`35.74 tok/s`) at half the activation memory. Controlled 4-step gradient-norm `CV` on real BPE tokens drops from **`33.79%` (`T64·GA1`, `11.21 ± 3.79`) → `28.79%` (`T64·GA4`, `8.51 ± 2.45`, `-35%` std at identical activation RAM) → `18.49%` (`Native T256·GA1`, `6.91 ± 1.28`, `1.83×` lower `CV`)**, directly separating microbatch accumulation from longer-context variance reduction.
   - **Out-of-Core Layer-Streamed `AdaBF16` (`604.9M`, `0` bit diffs vs in-RAM):** Streams single-group `32.1 MiB` staging buffers against a `2,307.5 MiB` disk state (`in_ram_opt_state = 2,347.5 MiB` → **`2,315.5 MiB` projected standalone persistent optimizer-RAM reduction [`98.6%`]**, while the parity harness retains the caller FP32 model and `w_ref` solely to verify `0` bit diffs across all `604.9M` parameters). Host disk I/O (`4,210 ms/step`, `comp = 1,329 ms`) amortizes to **`2.06 ms/tok` at `eff = 2,048` and `1.03 ms/tok` at `eff = 4,096`** (`~0.68 ms/tok` projected on `7 GB/s` Gen4 NVMe).
6. **`6.625 MiB` Static Activation Scratch & Roofline Gap Decomposition:** The exact `G26` `6.625 MiB` scratch exceeds per-core `L1d` (`32 KiB`) / `L2` (`256 KiB`) and sits in shared `45 MiB` L3 (`14.7%` of L3, NOT DRAM); `64 KiB` Det-SVD rank-16 factors fit inside `L2`, and `384 B` `UPER-12` / `64 B` `PCLMULQDQ` buffers fit inside `L1d`. The `41.5 → 136.7 tok/s` (`B=1`) gap decomposes into DRAM streaming (`7.3 ms`), Haswell AVX2 software Q4/MXFP6 dequant ALU latency (`~10–12 ms` without VNNI/AMX), and ~260 small-matvec barrier transitions/token.

---

## 4. Verification & Sanitizer Gate (`Stage 0`)

Every single check in [`results/stage0_gate0_verify.json`](results/stage0_gate0_verify.json) passed **100%**:
- **Real 11.01M BPE Corpus (`bcir_bpe.c` + `bcir_tokload.c`):** `26.66 MiB` → `11,005,822` BPE tokens (`V = 4,096`, `2.54 B/tok`, `2.61 Mtok/s`, lossless round-trip, `42,991` `BTKS` windows SHA-256 verified); Stage 4 loads the verified `bcir_corpus_v4096.btks` corpus via `load_corpus_tokens()` with SHA-256 provenance recorded in JSON.
- **ASN.1 / ECN / Law A3 / `BSHM` v0:** `UPER-12` byte-identical (`384 B`, `2,441 Mtok/s` grouped decode); Law A3 24L `DER (4,003 B) → Native (7,435 B)` byte-identical (`185.4 µs`); `PCLMULQDQ` CRC-32 = `15,999 MB/s` (`9.96×` vs slicing-by-8); `lower_ham_workload()` + `BSHM` v0 byte-identical & tamper-refused; PR #836 `ContextShard` quiescent activation verified (`non_quiescent_refused = True`).
- **Exact AD, Determinism, `MXFP6`, `WY`, `P5-A/B`, `HAM`, `L3`, `Stage 4`:** `Arch7d_MoE_Mini cos = 0.9999968`, `GQA_Mini cos = 0.9999994`, `train == eval = 0.0`, **`1T == 2T = 0` bit diffs** across train, all 5 decode modes, WY GDN-2, Tiled Attn, Parallel MoE, Sparse `AdaBF16`, and Tiered L3+Cold Q8/Q4 KV; `MXFP6_E2M3` `64/64` codepoints & `67 × 128` matvec `0` bit diffs; `P5-A` `5.96e-8` / `0.00e+00` loss diff; `P5-B` `1.19e-7` vs naive `3.55e-3`; `HAM` `0` bit diffs & `coherency_invalidation_ok = 1`; `L3 B=4` `0` bit diffs; `GA = 2` vs `GA = 1` identical-microbatch gradient-norm equality verified; OOC `1.67B`/`3.18B` MoE (with fail-closed shard-error propagation) & OOC `AdaBF16` `0` bit diffs.
- **Clang `23.1.6` ASan + LSan + UBSan:** **`CLANG23_ASAN_LSAN_UBSAN_PASS`** (`0` errors, `0` leaks, `0` UB across all **22** linked BCIR C/C++23 units + `m600codec.c` + Stages 0–4: WY, P5, HAM async prefetcher, L3 batch decode, 5-level roofline, matched 4-row coherency modes, dequant micro, tiered KV, batched disk HAM, OOC MoE, GA training with `GA = 2` vs `1` gradient parity, and OOC `AdaBF16`).

---

## 5. Figures (`49` SHA-256-Verified Artifacts in [`results/MANIFEST.json`](results/MANIFEST.json))

| Figure | Description |
|---|---|
| [`figures/fig1_600m_tokens_per_sec_frontier.png`](figures/fig1_600m_tokens_per_sec_frontier.png) | Decode (`41.46 tok/s`), upgraded WY prefill (`196.4 tok/s`), and upgraded live training (`35.6 tok/s`) frontier across all 5 model configs. |
| [`figures/fig2_600m_context_scaling_128k.png`](figures/fig2_600m_context_scaling_128k.png) | Long-context decode speed & deploy+KV footprint from `T = 256` to `T = 131,072` (`1.27 tok/s` at `128K` in `801.5 MiB` vs PyTorch's `8,465 MiB` wall). |
| [`figures/fig3_600m_training_curves_eqtime_eqtok.png`](figures/fig3_600m_training_curves_eqtime_eqtok.png) | Live 180s equal-wall-time training (`23–24` steps / `5,888–6,144` tok vs PyTorch `8` steps), held-out Val CE, and context-window sweep (`36.6 tok/s` @ `T = 512`, `35.0` @ `T = 1024`). |
| [`figures/fig4_asn1_codecs_coer_uper12_hwcrc.png`](figures/fig4_asn1_codecs_coer_uper12_hwcrc.png) | `UPER-12` grouped (`2,441 Mtok/s`, `-25%` bytes), COER `OPTIONAL` `MoETokenRoute`, PCLMULQDQ CRC-32 (`9.96×`), and Law A3 proof. |
| [`figures/fig5_cpp23_solvers_roofline_and_pareto24l.png`](figures/fig5_cpp23_solvers_roofline_and_pareto24l.png) | PR #829 C++23 `G26` static-memory optimum, DRAM roofline vs measured decode, and PR #834 24L exact Pareto-DAG precision savings (`-23%` to `-32%`). |
| [`figures/fig6_600m_coherence_mqar_and_p4_fidelity.png`](figures/fig6_600m_coherence_mqar_and_p4_fidelity.png) | Post-training accuracy/diversity, long-range needle probe (`T = 256..1024`), and trained-checkpoint 4-way co-gated `P4` frontier (`ASN1 Dyn-K` **`40.8 tok/s`**, `BCIRQ8` `34.5 tok/s`). |
| [`figures/fig7_wy_gdn2_sparse_adabf16_and_ham_tmsao.png`](figures/fig7_wy_gdn2_sparse_adabf16_and_ham_tmsao.png) | 4-panel Kernel Targets (1)–(3) synthesis — Chunkwise WY `GDN-2` prefill (`1.61×`), `P5` Sparse `AdaBF16` training recovery (`+93%–+205%`, `opt` `12×` faster), live 3-tier `BCIR-HAM` sharded decode (`40.4 tok/s` in `40.5 MiB` cache; `LFU` `1.98×` over `LRU` at `20.2 MiB`), and batch decode (`55.5–55.7 tok/s`) vs revised 5-level `bcir_io_roofline` (distinct `WS > 45 MiB` L3 vs amortized DRAM time `7.3 → 1.9 ms/tok`). |
| [`figures/fig8_ham_systems_deep_dive.png`](figures/fig8_ham_systems_deep_dive.png) | **New (Stage 4):** 6-panel HAM Systems & Haswell-EP Microarchitecture Deep-Dive on the verified Stage 0 BPE corpus — matched 4-row 2-core coherency (`+5%–+7%` non-interleaved vs interleaved false sharing, `0` bit diffs), Haswell AVX2 in-register vs `FP16 F16C` pre-unpack crossover, tiered L3 sink+window + cold `Q8`/`Q4` KV to `128K` (`124 MiB` KV / `489 MiB` total, `top1 = 1` where uniform `FP16` drops `top1 = 0`), NVMe-to-RAM wall roofline, live out-of-core `1.67B` & `3.18B` MoE in `189 MiB` RAM (`0` bit diffs), and small-batch collapse + GA amortization + OOC `AdaBF16` (`-2,316 MiB` projected standalone optimizer RAM, `0` bit diffs). |

---

## 6. Reproduction

Requires `Mecca-Research/Binary-Correspondence-Intermediate-Representation` at **`main >= 65945118`**, GCC 13+ / G++ 13+, **Clang 18–23 / Clang++ with C++23 + ASan/LSan/UBSan runtime** (for Stage 0 sanitizer verification; auto-discovered from `BCIR_CLANG` / `BCIR_CLANGXX`, `PATH`, or BCIR's `tools/local/latest_toolchain.py` mamba env at `~/.cache/bcir/mamba/envs/m23`), and Python 3.12+ with `torch` (`2.15+cpu`), `numpy`, and `matplotlib`:

```bash
export BCIR_ROOT=/path/to/Binary-Correspondence-Intermediate-Representation
# Optional: override sanitizer compilers if clang-18..23 is not on PATH
# export BCIR_CLANG=/path/to/clang-23 BCIR_CLANGXX=/path/to/clang++-23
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
python3 -u src/stage4_600m_ham_systems_deep_dive.py --part coh_dequant
python3 -u src/stage4_600m_ham_systems_deep_dive.py --part kv_ooc
python3 -u src/stage4_600m_ham_systems_deep_dive.py --part train_ga
python3 -u src/stage4_600m_ham_systems_deep_dive.py --part merge
python3 -u src/generate_figures_and_manifest.py
```
