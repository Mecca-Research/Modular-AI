# BCIR Haswell-EP v4 Microarchitectural, Tropical Semiring & NDT-MEM Optimization Study

- **Date:** 2027-01-01
- **Hardware:** 2-core Intel Xeon Haswell-EP @ `2.30 GHz` (`AVX2 + FMA3 + F16C + POPCNT + PCLMULQDQ`, `147.2 GFLOP/s` FP32 FMA 2T peak, `32 KiB` L1d / `256 KiB` L2 per core, `45 MiB` shared L3, `7.8 GiB` RAM, Ubuntu 24.04 KVM VM)
- **Competitor Scope (ONNX Runtime & OpenVINO dropped after v3 `4.22×–8.68×` margins):**
  - **Track 1 (Training & Recurrence):** JAX `0.12.2` (`jax.jit` + `jax.lax.scan` OpenXLA CPU, `jax_enable_x64=True`, same-session controls)
  - **Track 2 (Zero-Python Pure C/C++ 4K Cached Decode):** `llama.cpp` / `ggml v1.2.0` (`AVX2+FMA+F16C`, `FP32` & `F16C`, same-session controls on exact v4 `B0_GQA` weights)
  - **Track 3 (Direct C/C++ Microkernels):** Intel oneMKL `2026.0.3` (`cblas_sgemm`, `cblas_sgemv`, VML `vmsExp`) and oneDNN `3.15.0` (`dnnl::matmul`, `dnnl::softmax`, `dnnl::graph` fused SDPA)

## Executive Summary

BCIR Haswell-EP v4 extends the C11 AVX2 kernel registry append-only to **`KERN_0..KERN_22` (`23` entries)** in `runtime/c/bcir_tensor.c` and `runtime/c/bcir_asm_avx2.{h,c}` (passing GCC 13 + Clang 23 `-std=c11` native & portable, Clang 23 `-std=c23`, ASan+UBSan, GCC 13 TSan, GCC `-fanalyzer`, `manifest.py --check`, and `check_memory_discipline.sh`):

1. **`KERN_20` v4 Prepack SGEMM (`2×` K-Unrolled Disp8 LSD Microkernel + 8-Col AVX2 A-Pack + N-Split):**
   - `L1_FFN_NT`: **`142.2 GFLOP/s` (`96.6%` of `147.2 GF` hardware peak!)** vs oneDNN `130.0 GF` (`1.094×`) and oneMKL `94.3 GF` (`1.51×`), up from `121.8 GF` in PR #886 v3.
   - `PR869_FFN_NT`: **`134.8 GFLOP/s` (`91.6%` peak)** vs oneDNN `127.9 GF` (`1.054×`); `L1_dFFN_TN`: **`128.3 GF`** (up from `100.6 GF`); **`0` `1T!=2T` bit diffs** across all shapes (vs MKL's `29,828` bit diffs on `L1_LMH_NT`).
2. **`KERN_13` v4 Softmax CE (Port-5-Free Magic-Bias Estrin `exp2` + In-Place Safe + Cancellation-Safe):**
   - `L1_2048x4096`: **`5.626 ms`** = **`1.71×`** vs oneDNN (`9.648 ms`) and **`7.32×`** vs MKL VML (`41.170 ms`).
   - `PR869_4096x8192`: **`23.062 ms`** = **`1.84×`** vs oneDNN and **`6.55×`** vs MKL VML (`0/0` `1T==2T`, `0.00e+00` error at `+1e20` logit offset).
3. **`KERN_16` v4 Flash GQA (L2-Resident `24 KiB` Q/dO Slabs + Per-KV-Head `K`-Slab + Exact 0-Bit Tropical `(max,+)` Block Pruning):**
   - Dense (`0%` pruned, zero overhead): `L1 B8×T256` **`3.85 / 9.11 / 12.96 ms`** (**`1.65×`** vs oneDNN Graph Fwd, **`2.04×`** vs oneDNN Prim Tot, **`2.93×`** vs MKL Tot); `PR869 B8×T512` **`30.61 / 70.44 / 101.05 ms`** (**`1.70×`** vs oneDNN Graph Fwd, **`2.38×`** vs oneDNN Prim Tot, `0 B` heap vs `256 MiB`, `0/0/0/0` `1T==2T`).
   - Clustered Tropical Ceiling (`L1_TROP_CLUSTER_T256`, **`67.56%` Fwd / `67.56%` Bwd** exact 0-bit pruned): **`1.79 / 5.91 ms`** (**`3.46×`** vs oneDNN Graph Fwd, **`4.74×`** vs oneDNN Prim Tot, **`193.5×`** vs MKL subnormal trap).
   - Live Real-Training Telemetry: `0.00%` on early 120-step `L1` real text; **`0.23%–1.06%` Fwd / `1.26%–3.42%` Bwd** (`144K–432K` exact skipped `6×16` blocks per run!) on converged 2,600-step `R0 WG11_gNorm_t1` recall runs — confirming exact Tropical pruning activates naturally on sharpened trained heads (with backward pruning engaging `3.2×–6.7×` earlier than forward via final `lse` + zero-`P` tile skips).
4. **Track 2 Pure C/C++ 4K Cached Decode (`KERN_21` `Q8_0` KV-Cache + `KERN_19` v4 vs `ggml v1.2.0`):**
   - `B0_GQA` `q8_kv8` (`KERN_21` NEW): **`1214.4 tok/s`** 4K mean (**`772.4 tok/s` at `ctx=4096`**) with only **`6.8 MiB` 4K KV** (`3.56×` smaller than FP32 KV) and **`31.4 MiB` Peak RSS** — **`2.20×`** faster than same-session `ggml` F16C (`552.3 tok/s`, `39.0 MiB`) and **`2.83×`** faster than `ggml` FP32, with **`0` `1T==2T` bit diffs** and **`ΔPPL = +0.01%`** on real held-out `dev.bin`.
   - `B0_GQA` `f16`: **`1045.2 tok/s`** (**`1.89×`** vs `ggml` F16C, `100.0%` Top-1, `ΔPPL = -0.00%`); `B0_GQA` `f32`: **`701.1 tok/s`** (**`1.63×`** vs `ggml` FP32, `rel_L2 = 9.55e-08`).
   - Custom Mixers (`q8_kv8`, `31.4 MiB` RSS, `0` `1T==2T`): **`Triad_GW_UniSLM` `2133.4 tok/s` (`1590.1` @ 4096, `2.3 MiB` KV, `ΔPPL = +0.00%`)**, **`MWMG_Hybrid` `2024.6 tok/s` (`1491.6` @ 4096, `2.3 MiB` KV)**, **`WG11_gNorm_t1` `1799.2 tok/s` (`1234.9` @ 4096, `3.4 MiB` KV)**.
5. **Track 1 NDT-MEM Training (`KERN_22` Strip LMH+CE + 1-Layer L3 Ring + Selective `<= 64 MiB` Hot-Band THP vs JAX `0.12.2`):**
   - **Stage 0A Parity (`BT=512`, `KERN_22` `strip=384` active):** `5/5` PASS (`0/0/0` `1T==2T`, `max rel_L2 = 9.51e-07` vs JAX `0.12.2`).
   - **Track 1A Speed & RSS:** **`1.62×–2.85×`** steady-state speedup vs same-session JAX `0.12.2` across all 9 `L1`/`PR869` configs at **`2.63×–4.29×`** lower Peak RSS (`0.24–0.64 s` init vs JAX `3.81–17.50 s`). Absolute BCIR throughput jumped **`+15.8%`** on `L1 B0_GQA` (`2490 → 2884 tok/s`) and **`+15.6%`** on `PR869 B0_GQA` (`1107 → 1280 tok/s`, **`-397 MiB` RSS vs v3**).
   - **Targeted v4 Ablations (`PR869 B0_GQA` & `L1 B0_GQA`):**
     - **Selective `<= 64 MiB` THP vs v3 All-THP:** slashes `PR869` init **`10.9×`** (`6.08s → 0.56s`) while improving steady throughput (`1266 → 1280 tok/s`).
     - **`KERN_22` Strip vs Monolithic:** saves **`250.0 MiB`** RSS on `PR869` (`1182.0 → 932.0 MiB`) and **`57.9 MiB`** RSS + **`+5.1%`** speed on `L1`!
     - **1-Layer L3 Ring (`pp=2`) vs Full Prepack (`pp=1`):** saves **`59.0 MiB`** RSS AND beats full prepack by **`+2.8%`** (`1246 → 1280 tok/s`) on `PR869`!

## Figures

- `figures/fig1_track3_v4_tropical_roofline.png` — Track 3 direct C/C++ microkernel roofline (`KERN_16` v4, `KERN_20` v4, `KERN_13/19/21/22/17`).
- `figures/fig2_track2_v4_q8kv_l3_decode.png` — Track 2 L3-cliff RSS vs tok/s, `KERN_21` `Q8_0` KV context scaling, and sorted pure C/C++ leaderboard vs `ggml v1.2.0`.
- `figures/fig3_track1_v4_ndtmem_vs_jax.png` — Track 1A/1B/1C NDT-MEM + ring training speedup, Peak RSS savings, and E2E wall-clock vs JAX `0.12.2`.
- `figures/fig4_haswell_v4_ablations_pruning.png` — `PR869` selective THP / 1-layer ring / `KERN_22` ablations and `KERN_16` v4 exact Tropical pruning audit.

## Companion Checkpoints

All 8 v4 trained checkpoints (`4` L1 120-step + `4` R0 recall models) are archived with SHA-256 verification (`bad = 0`) under:
- `BCIR Model Training/checkpoints-2027-01/haswell-v4-2027-01-01/`

## Next Phase Connection (UC-9 / Database Evidence / ASN.1 Fusion + PR #903 Intel Phase 1)

With the Haswell-EP v4 hardware microkernel and NDT-MEM memory-hierarchy floor now established (`96.6%` SGEMM peak, `1.65×–3.46×` Flash GQA vs oneDNN Graph, `2,133 tok/s` L3-resident 4K decode, `1.62×–2.85×` training vs JAX), the next experimental phase can evaluate deeper architectures integrating BCIR's newly merged UC-9 multi-script Unicode database, live DER evidence replay (`PR #902`), ASN.1 IF-3..IF-9 deep encoding, and `intel_driver` Phase 1 exact Q15 evidence scans (`PR #903`) on top of this verified C11 runtime.
