# BCIR Haswell-EP x86-64 Assembly Training & 10-Arm Architecture Bake-Off

> **Hardware Target:** 2-core Intel Xeon Haswell-EP (`Family 6 Model 63`, `@ 2.30 GHz` base / `2.57 GHz` sustained, **AVX2 + FMA + F16C**, **NO AVX-512, NO AMX**, 32 KiB 8-way L1d, 256 KiB L2, 45 MiB L3, 7.77 GiB RAM).
> **Upstream Kernel PR:** BCIR `runtime/c/bcir_asm_avx2.{h,c}` (0-ULP bit-exact under BCIR KBLOCK v3 & FUSED v2 contracts, ASM-1 no-regret shape-topology selector, ASM-5 matched-precision FP32/FP16 B=1 GEMV, Haswell F16C block-scaled AdamW).

## 1. Executive Summary

- **Silicon Roofline:** Measured 2-thread AVX2+FMA peak **`137.25` GFLOP/s**, 2T L1 read BW **`137.2` GB/s**, DRAM BW **`18.44` GB/s** (ridge **`7.44` FLOP/byte**).
- **4-Way GEMM & ASM-1/ASM-2 Shape-Topology Verification (`n=16` alternating A/B/B/A, 0-ULP bit-exact):**
  - Unblocked `alesha-pro/llm.asm` hits a **-50% 4K-aliasing cliff** at power-of-2 stride `N=512` (`49.1` vs `98.8` at `N=384`) and collapses to `32.8 GFLOP/s` at `N=1536`.
  - BCIR's L1/L2-blocked `6×16` AVX2+FMA assembly (`MC=96`, `+32B/+256B` 4K-aliasing skew, L1d half-split `bt <= 14 KiB`, 4-panel `ta=1` packing) + ASM-1 no-regret selector delivers **zero regressions** across all 14 shape topologies (`0.99×–2.02×` vs BCIR C KBLOCK, peaking at **`125.4 GFLOP/s` = 91.4% of silicon peak** on `NT 1024×8192×256` and **`2.02×`** on `TN 1024×1024×1024`).
- **ASM-5 Matched-Precision 4-Arm B=1 Decode GEMV Decomposition:** Cleanly isolates **`2.75×–3.79×`** pure assembly/loop-scheduling speedup (FP32 ASM vs FP32 C at identical 4 B/wt) × **`1.74×–2.11×`** storage-compression + hardware `vcvtph2ps` speedup (FP16 F16C ASM vs FP32 ASM) = **`4.81×–7.64×`** total (`rel_L2 <= 2.14e-4` even under 1% `100×` heavy-tail weight outliers).
- **ASM-6 Full-Step Amdahl Attribution (`bcir_decoder_train`, 0-ULP bit-exact):** At `27.4M` (`d=512`), GEMM accounts for **`71.4%`** of step time and accelerates **`1.24×`** (`TN` weight adjoints `1.49×`), yielding **`1.166×`** measured end-to-end (`363.4 -> 423.7` tok/s) vs **`1.160×`** Amdahl prediction.
- **11/11 Architecture Arms Finite-Difference Gradcheck + Decode Parity Verified:** Every arm (`B0, B1, R1, R2, R3, H1, H2, H3, G1, W1, H1+MoE`) passed analytical-vs-finite-difference verification (`grad_cosine = 0.99999896–0.99999998`), **0-ULP 1T == 2T determinism**, and **B=1 decode-vs-forward logit parity (`< 1e-4` max diff) with byte-exact decode state allocation** (including true compressed-latent MLA caching in `H1` with `dc.v_cache = NULL` and ring-buffered SWA in `H3`).
- **R0 -> R1 -> R2 Bake-Off Result:** Promoted `B0, B1, H2, H1, R3, W1` from R0 to R1 (`~4.8M`, real frozen BPE-8192 shards: `10.97M` train / `517K` val_general / `141K` val_tech tokens, verified via BCIR `bcir_bpe.c`). Best overall R1 arm: **`H1`** (`2.7050` gen BPB); best non-baseline arm: **`H1`** (`2.7050` gen BPB, `1296.0` tok/s real B=1 F16C compressed-MLA decode, `3230` KiB 4K state). R1→R2 (`~11.5M`) rank order: R1 `['H1', 'B1', 'B0']` vs R2 `['H1', 'B1', 'B0']` (`proxy_rank_preserved=True`).
- **MoE & Haswell F16C Optimizer Axes (on `H1`, 3 seeds):** MoE (`1 shared + 8 routed top-2`, `8.35M` total / `4.81M` active) improved general BPB by **`-0.01766`** and tech BPB by **`-0.00980`** at `936.4 tok/s`; Haswell F16C block-scaled AdamW cut optimizer state **-48.44%** (`8.0 -> 4.125 B/param`), increased training speed **`+5.4%`** (`1,011.7 -> 1,066.5 tok/s`), cut matched isolated training RSS by **`-17.7 MiB`** (`610.0 -> 592.3 MiB`, matching the exact `-17.75 MiB` theoretical optimizer-state reduction), with **`+0.00455`** BPB delta (within ±0.013 seed SD) and zero NaN/Inf.

## 2. Figures

| Figure | Description |
|---|---|
| `figures/fig1_haswell_roofline_and_4way_gemm.png` | Haswell-EP cache/DRAM bandwidth sweep, 4-way GEMM comparison, and 4K-aliasing cliff |
| `figures/fig2_asm_topology_amdahl_and_4arm_gemv.png` | ASM-1/ASM-2 A/B/B/A shape-topology dispatch, ASM-5 4-arm B=1 GEMV decomposition, ASM-6 Amdahl step attribution |
| `figures/fig3_r0_10arm_recall_ladder.png` | R0 synthetic recall heatmap & gate verdicts across all 10 arms × 3 seeds |
| `figures/fig4_r1_equal_tokens_and_wallclock_bpb.png` | R1 held-out BPB curves (equal tokens & equal wall-clock) and 3-seed general/tech summary |
| `figures/fig5_r1_extrapolation_and_state_memory.png` | Zero-shot 1×/2×/4× context extrapolation and 4K inference state memory |
| `figures/fig6_r2_proxy_validity_and_decode_pareto.png` | R1→R2 scale-up proxy validity and real 3-arm matched-precision checkpoint decode |
| `figures/fig7_moe_and_f16c_axes.png` | MoE second axis and Haswell F16C AdamW axis on `H1` |
| `figures/fig8_haswell_vs_granite_rapids_sizing.png` | 2-core Haswell-EP 7.8 GiB RAM & throughput sizing tiers |

## 3. R1 Held-Out Results (~4.8M, 3 Seeds, Real BPE-8192)

| Arm | Best LR | ΔParams vs B0 | Train tok/s | Val Gen BPB | Val Tech BPB | 2× / 4× NLL | Fact Top-1 / Top-5 | Decode C / ASM / F16C (tok/s) | 4K State |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **H1** | `2.0e-03` | `-0.55%` | `1011.7` | `2.7050 ± 0.0131` | `3.5385` | `5.871` / `5.944` | `0.0%` / `0.0%` | `418.3` / `823.0` / `1296.0` | `3230 KiB` |
| **W1** | `3.5e-03` | `+1.05%` | `875.9` | `2.7168 ± 0.0527` | `3.5203` | `5.745` / `5.833` | `0.0%` / `0.2%` | `436.6` / `712.8` / `1369.0` | `210 KiB` |
| **B1** | `2.0e-03` | `+0.02%` | `842.2` | `2.7193 ± 0.0198` | `3.5094` | `5.896` / `5.985` | `0.0%` / `0.2%` | `433.5` / `771.9` / `1449.7` | `24576 KiB` |
| **H2** | `2.0e-03` | `+0.58%` | `1027.0` | `2.7268 ± 0.0113` | `3.5617` | `5.906` / `5.980` | `0.0%` / `0.2%` | `435.8` / `835.1` / `1492.4` | `6302 KiB` |
| **R3** | `2.0e-03` | `+0.77%` | `981.9` | `2.7814 ± 0.0297` | `3.5834` | `5.937` / `6.028` | `0.0%` / `0.0%` | `456.4` / `969.7` / `1695.2` | `210 KiB` |
| **B0** | `1.0e-03` | `+0.00%` | `867.2` | `2.7825 ± 0.0124` | `3.5671` | `6.058` / `6.160` | `0.0%` / `0.0%` | `449.6` / `917.5` / `1395.0` | `24576 KiB` |

## 4. R2 Scale-Up (~11.5M, 2 Seeds) & Proxy Validity

| Arm | Params | Train tok/s | R1 Gen BPB | R2 Gen BPB | R2 Tech BPB | R2 2× / 4× NLL | Fact Top-1 / Top-5 | R2 F16C Decode (tok/s) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **H1** | `11,459,656` | `531.0` | `2.7050` | `2.7392` | `3.5772` | `5.900` / `5.974` | `0.0%` / `0.0%` | `470.3` |
| **B1** | `11,433,792` | `455.8` | `2.7193` | `2.7803` | `3.5648` | `6.044` / `6.110` | `0.0%` / `0.0%` | `530.0` |
| **B0** | `11,474,240` | `471.2` | `2.7825` | `2.8309` | `3.6216` | `6.148` / `6.235` | `0.0%` / `0.0%` | `509.0` |

## 5. Real Decoded Samples (Reloaded Seed-101 Checkpoints via `bcir_bpe.c`)

- **H1 (R1, cos=`1.000000`):** `# AI War and Ethics  - Source: https://chatgpt.com/c/6a4cf90a-1------------------------------------------------`
- **W1 (R1, cos=`1.000000`):** `# AI War and Ethics  - Source: https://chatgpt.com/c/6a4cf90a-1------------------------------------------------`
- **B1 (R1, cos=`1.000000`):** `# AI War and Ethics  - Source: https://chatgpt.com/c/6a4cf90a-1------------------------------------------------`
- **H2 (R1, cos=`1.000000`):** `# AI War and Ethics  - Source: https://chatgpt.com/c/6a4cf90a-1------------------------------------------------`
- **R3 (R1, cos=`1.000000`):** `# AI War and Ethics  - Source: https://chatgpt.com/c/6a4cf90a-1------------------------------------------------`
- **B0 (R1, cos=`1.000000`):** `# AI War and Ethics  - Source: https://chatgpt.com/c/6a4cf90a-1------------------------------------------------`

## 6. Reproducibility, Build Instructions & Integrity

### Reproducible Build from Source
```bash
# Requires a sibling Binary-Correspondence-Intermediate-Representation checkout
# (or set BCIR_ROOT=/path/to/Binary-Correspondence-Intermediate-Representation).
python3 src/build_engine.py --gradcheck

# Equivalent direct compilation command for bcir_xeon_bakeoff:
gcc -std=c11 -O3 -march=native -ffp-contract=off -Wall -Wextra -Werror \
  -Isrc -I$BCIR_ROOT/runtime/c \
  src/bcir_xeon_bakeoff_engine.c src/bcir_xeon_mixers.c \
  $BCIR_ROOT/runtime/c/bcir_asm_avx2.c $BCIR_ROOT/runtime/c/bcir_tensor.c \
  $BCIR_ROOT/runtime/c/bcir_bpe.c $BCIR_ROOT/runtime/c/bcir_jer.c \
  $BCIR_ROOT/runtime/c/bcir_sha256.c $BCIR_ROOT/runtime/c/bcir_runtime.c \
  -lpthread -lm -o ~/.cache/bcir_asm_study/bin/bcir_xeon_bakeoff
```

### Pipeline Stages & Provenance Enforcement
- `src/stage0_host_probe_and_asm_bench.py` and `src/stage0b_asm1_to_asm6_controls.py`: silicon roofline, 4-way GEMM, ASM-1..ASM-6 controls, and frozen BPE-8192 shards.
- `src/stage1_r0_synthetic_recall_bakeoff.py`, `src/stage2_r1_real_corpus_bakeoff.py`, `src/stage3_r2_scaleup_moe_f16c_axes.py`: auto-build `bcir_xeon_bakeoff` if missing/stale and validate `engine_sha256` + full configuration fingerprints before accepting any cached run in `results/results_log.jsonl` (failing loudly on mismatch unless `--fresh` or `--log-path` is specified).
- `src/tokenize_fact_probe.c`: encodes the 500 single-line prompts in `results/fact_probe.json` (extracted strictly verbatim from documents included in `train.txt`) jointly as `prefix + target` through BCIR `bcir_bpe.c` and splits at the exact valid BPE boundary before the space-prefixed target continuation (e.g., `" BCIR"` = token `1114`).
- `src/reeval_saved_checkpoints.py`: verifies every saved checkpoint's pinned SHA-256 digest and re-evaluates fact-probe accuracy and compressed-latent B=1 decode via `bcir_xeon_bakeoff --mode eval-ckpt`, recording `eval_engine_sha256` separately from the original training `engine_sha256`.
- Frozen BPE-8192 tokenizer (`results/bpe8192_tokenizer.json`, SHA-256 `6380977251bc2f21...`) verified round-trip through BCIR `runtime/c/bcir_bpe.c`.
- All source scripts (`src/`), JSON results (`results/`), and 300-DPI figures (`figures/`) are hashed in `MANIFEST.json`.
- Full trained checkpoints are stored in local cache with exact SHA-256 digests pinned in `results/stage2_r1_lm_bakeoff.json` and `results/stage3_r2_moe_f16c.json`.
