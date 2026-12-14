# BCIR G5 Graph-Aware Precision, Open Numerical Contracts (N1–N6) & Geometric Growth Study (G1–G4)

**Hardware:** 2-core Intel Xeon @ 2.30 GHz (Haswell-EP, AVX2 + FMA + F16C; no AVX-512 / AMX), 7.8 GiB RAM.  
**Compilers:** GCC 13 (`-std=c11 -O3 -mavx2 -mfma -mf16c -ffp-contract=off -Wall -Wextra -Wpedantic -Werror`) and Clang 23.1.6 (`-fsanitize=address,leak,undefined -fno-sanitize-recover=all -Werror`, **0 errors, 0 leaks**).  
**Linked BCIR C runtime:** `runtime/c/bcir_rng.c` (Philox-4x32-10) and `runtime/c/bcir_arch_ops.c` (FWHT).  
**Linked BCIR Python reference:** `bcir/kbcir/precision_contracts.py` (Phases NC-1–NC-5) and `bcir/kbcir/geometric_growth.py` (G1–G4).

## Directory Layout

- `src/bcir_g5_geo_engine.{h,c}` — Pure ISO C11 benchmark engine (bit-exact `Posit(32, es=2)` + 512-bit Quire, 1,024-bit IEEE-FP32 Kulisch superaccumulator, OCP MX block-32 quantizers, 16-node real BCIR MLA+SwiGLU layer, streaming error feedback, Symplectic Verlet ODE & 1D Heat PDE steppers, shared-exponent outlier splitting + FWHT, fixed-width integer fault injection, and tile-level AEDACI crossover).
- `src/common_g5_geo.py` — Shared `ctypes` wrapper, GCC 13 builder, host provenance, and `Modular-AI/GPT Data` corpus loader.
- `src/stage0_gate0_verify.py` — Gate-0 compiler/sanitizer gate + G1 exact Apollonian (`t=0..7`), Random Apollonian, Farey/Ford (`D=1..64`), and `MidRadBall` Rump checks (`results/stage0_gate0_verify.json`).
- `src/stage1_g5_graph_precision_and_bcir_layer.py` — Priority #1 (**G5**): 32-trial exact-`Fraction` DAG sweep across 6 depth-8 matched-MAC topologies + real 16-node BCIR layer transfer (`results/stage1_g5_graph_precision_and_bcir_layer.json`).
- `src/stage2_streaming_ode_outliers_fallbacks.py` — **N1–N5**: streaming error feedback, 100k-step Verlet ODE & 20k-step Heat PDE, real-prefill outlier handling (`T=512, 1024, 2048`), fixed-width fault injection, `MidRadBall` vs `Fraction`, `Posit(32,2)+Quire` vs `Kulisch`, Tile-AEDACI crossover, and reformulate-before-widening witness tables (`results/stage2_streaming_ode_outliers_fallbacks.json`).
- `src/stage3_geometric_growth_g2_g3_g4.py` — **G2–G4**: matched-budget 5-topology sparse LM & 2-layer long-range recall (`V=43, E=123`, 3 seeds), adaptive growth on strict `val → select / held-out test` split with BCIR's `score_growth_candidate` (3 seeds), and dual-graph `(G_s, G_f)` + exact Vietoris–Rips persistent homology across checkpoints with shuffled-activation null controls (`results/stage3_geometric_growth_g2_g3_g4.json`).
- `src/stage4_50m_multiseed_precision_sweep.py` — **N6**: 50.48M (`L=8, d=768, h=12, ff=1664, d_c=192`) exact-AD BCIR-Arch7 precision sweep across 3 seeds × 5 policies × 36 cosine steps (`results/stage4_50m_multiseed_precision_sweep.json`, 15 shards in `results/stage4_shards/`).
- `src/stage5_figures_and_manifest.py` — Generates all 8 300-DPI figures under `figures/` and SHA-256 `MANIFEST.json`.

## Headline Results Summary

1. **G5 Small Exact-Reference Graphs (32 trials, exact `Fraction` oracle, depth = 8, matched MACs):**
   - Holding operator, depth, and FLOP budget fixed, graph topology alone amplifies `Uniform_BF16` RMS relative error by **`8.16×`** (`G_chain` `1.108e-2` → `G_apollonian_dag` `1.671e-2` → `G_fanout_reconverge_coherent` `2.406e-2` → `G_fanout_reconverge_cancel` `9.040e-2`).
   - On cancelling reconvergence (`G_fanout_reconverge_cancel`), unsigned L1-path Lipschitz bounds (`Pareto_L1Path`) explode to `1.20×10^7` on early nodes and fail (`1.028e-1`), whereas exact signed-adjoint + local-cancellation (`Pareto_AdjointKappa`) cuts error by **`11.9×`** (`7.618e-3`) at cost `98` vs `Uniform_FP32` `138`.
   - Matched-cost accumulator-only ablation (`K = 8` upgraded accumulators, all `BF16` storage) proves **degree ≠ sensitivity**: on `G_apollonian_dag`, top-8 sensitivity (`4.362e-3`) beats top-8 raw degree (`1.175e-2`) by **`2.69×`** and bottom-8 sensitivity (`1.671e-2`) by **`3.83×`**.
2. **G5 Real 16-Node BCIR Layer (`d=768, h=12, d_c=192, ff=2048`, `T=64` vs `FP64`):**
   - Five of the top-6 empirically sensitive nodes are zero/tiny-weight graph ops (`softmax`, `norm1`, `resid1`, `kv_down`, `resid2`).
   - `Hetero_Naive_MLP_FP32` spends `+9.00 MiB` (`21.10 MiB`) widening bulky FFN weights for only `-1.6%` error drop (`1.846e-1 → 1.818e-1`).
   - `GraphAware_BCIR_G5_LowByte` keeps bulky projections in `BF16+FP32Acc` and widens only graph-critical nodes (`12.38 MiB`, `+2.3%` over BF16), slashing output L2 error **`23.0×`** (`8.035e-3`, `cos = 0.999968`).
3. **N1 Streaming Error Feedback (`N = 20,000`):** `EF_AntiWindup` cuts sub-LSB cumulative drift **`15,328×`** vs `Det_RNE` (`-0.022` vs `-337.21`) and cuts `10×` post-clip recovery lag **`1,800×`** vs `EF_Unclamped` (`1` step vs `1,800` steps). Dropping residual state across `1,176` periodic checkpoints leaks `+31.625` drift vs `1.53e-14` when persisted.
4. **N2 Scientific Stepping (`100k` Verlet ODE `dt=2^-12` & `20k` Heat PDE):** `BF16_RNE` and `FP16_RNE` stagnate `100%` (`L2 ≈ 1.43–1.45`); `BF16_SR` breaks freeze (`0.198`) but injects Brownian energy drift (`0.300`) and PDE mass drift (`1.22e-2`); `BF16_Kahan` achieves `ODE L2 = 1.39e-3` (`1,034×` better than `BF16_RNE`) and `PDE L2 = 2.07e-6` (`35.8×` better than `FP32_RNE`!) with machine-zero `8.88e-16` mass drift.
5. **N3 Shared-Exponent Outlier Handling (Real BCIR Activations & Real-Prefill MLA KV `T=512..2048`, OCP MX v1.0 `ocp_mx_shared_exp` & RNE MXFP4, exact projected RoPE+SSMax per-prefix queries):**
   - Axis-aligned norm outliers (`act_norm1`, `κ_4 = 100.9`): **`Outlier_Split 1.56%`** wins decisively across all 4 MX formats (`MXFP4` `1.732e-1 → 5.832e-2` = `2.97×`↓, `MXINT8` `1.626e-2 → 4.137e-3` = `3.93×`↓, `MXFP6` `2.88×`↓, `MXFP8` `2.51×`↓).
   - Token-varying SwiGLU spikes (`act_silu`, `κ_4 = 22.5`): zero-byte **`Hadamard_FWHT`** wins across all 4 MX formats (`MXINT8` `1.80×`↓, `MXFP6` `1.28×`↓, `MXFP4` `1.29×`↓, `MXFP8` `1.17×`↓).
   - Real-prefill MLA KV (`κ_4 = 3.2`) evaluated with the layer's actual projected, RoPE-rotated query and SSMax scaling at each prefix endpoint (`T = 512, 1024, 2048`): at `T = 2048`, **`Plain_Block32 MXINT8`** (`2.469e-2`, `15.6 ms`) dominates the overall accuracy-latency frontier; with true OCP MX v1.0 shared exponents eliminating artificial underflow, **`Plain_Block32 MXFP8_E4M3`** (`8.124e-2`, `65.9 ms`) beats both `Hadamard_FWHT` (`9.757e-2`, `109.5 ms`) and `Outlier_Split` (`1.198e-1–1.200e-1`); on **`MXFP6_E2M3`**, **`Hadamard_FWHT`** cuts attention-output L2 **`1.58×`** (`1.334e-1 → 8.431e-2`, `1.62×` encode+decode cost); and on **`MXFP4_E2M1`**, **`Outlier_Split 1.56%`** (`3.211e-1`, `1.21×`↓) and `3.12%` (`3.232e-1`) beat both `Plain_Block32` (`3.893e-1`) and `Hadamard_FWHT` (`4.581e-1`).
6. **N4 Reference & Fallback Paths:**
   - `MidRadBall-128` certifies `κ = 10^16` where `FP64` collapses `100%` and beats `Fraction` by **`3.23×`** at depth-14 rational denominator blowup (`24,576`-bit denominators), while `Fraction` stays `4×` faster on short exact dyadic dots.
   - At `κ = 10^15`, both `FP32` and `FP64` fail `100%` while both `Kulisch` (`8.5–10.0 ns/elem`) and `Posit(32,2)+Quire` (`25.8–38.0 ns/elem`, including exact regime-only `±2^116`/`±2^-120` endpoint round-trips) hold exact `0.00` error — `Kulisch` is **`2.9×–4.5×` faster** on x86-64 AVX2 without Posit's `10^20` tapered-precision tail loss.
   - `Tile-AEDACI` (real balanced-cancellation ill-conditioned dots `κ ≈ 1.5×10^9`, `100%` escalation of every ill tile, `FP32` `1.00` rel err vs `Tile-AEDACI ≤ 1.69e-7`): vs `Always-FP64` on L3-bandwidth-bound `float` dots (`~52 ns/dot`), the FP32 tile guard sits near parity (`0.87×–1.03×` for `tile = 16..128, p_ill ≤ 10%`, dropping to `0.50×–0.54×` at `p_ill = 100%` where every tile pays both guard + FP64 recompute). Against an expensive exact fallback (`Always-Kulisch = 1,147 ns/dot`), the same measured tile guard yields **`10.4×–21.7×`** speedup for `p_ill ≤ 5%` (`6.85×` at `p_ill = 10%`).
7. **G1–G4 Geometric Growth:**
   - **G2 (`V=43, E=123`, 3 seeds, true multi-permutation Hamiltonian `expander`):** `local_strided` (`diam=14`) wins local byte LM (`3.0102 ± 0.0118`) but stays at chance on 2-hop recall (`11.7% ± 1.1%` vs `12.5%`); **`expander`** (`diam=4, clust=0.120`) delivers the strongest overall Pareto trade-off (`LM 3.0372 ± 0.0118`, `Recall 32.0% ± 3.4%`); `apollonian_det` (`diam=3`) achieves the highest mean 2-hop recall with lowest variance (`34.8% ± 0.8%`, `2.97×` over `local_strided`, within 1 SD of `expander`) while trailing on byte LM (`3.0949 ± 0.0083`).
   - **G3 (3 seeds, strict val/test, nonzero lateral init & inclusive probe compute):** `Selective_Apollonian_FaceSplit` (`func_delta = 0.0`, BCIR `S(g) > 0` accepted on all 3 seeds, all `36/36` added lateral edges verified learning with `L2 ΔW = 1.09–1.23`) reaches `test_CE = 3.1313 ± 0.0283` (`83.8%` of `Fixed_Large`'s gain) at **`2,654.6 MFLOPs` inclusive** (`2,495.0` train + `159.6` probe/select = `-11.3%` vs `Fixed_Large` `2,994.3`), slightly behind `Net2Net_Widen` (`3.1286 ± 0.0247` at `2,504.8 MFLOPs`, `-16.3%`) once probe compute is honestly billed.
   - **G4 (with shuffled controls):** Real activations cleanly separate from shuffled nulls (`H_0` `3.85→8.19` vs `0.00`; transient `H_1` `0→6→2` loops vs `0`; effective rank expands `18.54→23.14` post-split vs flat `27.8` shuffled; structural-edge functional alignment rises `+0.0428→+0.0568` after lateral edges activate; Gromov `δ = 0.145→0.316→0.274` vs `0.06` shuffled, showing trained representations are non-tree-like).
8. **N6 50.48M Multi-Seed Sweep (3 seeds × 36 steps = 4,608 tok/seed, `seq_len`-validated shard caching & merge):**
   - Equal-token val CE sits within seed noise across all 5 policies (`BF16_Kahan` `3.5872 ± 0.0731`, `BF16_RNE` `3.5890 ± 0.0485`, `BF16_PhiloxSR` `3.6035 ± 0.1730`, `FP32_Ref` `3.6338 ± 0.0332`, `GraphAware_BCIR_G5` `3.6539 ± 0.0771`; `0` non-finites).
   - On **equal wall time (`132s`)**, software `BF16_PhiloxSR` (`14.00 tok/s`, `2.48×` slower than `FP32_Ref` `34.78 tok/s`) stalls at step `14.0` (`loss 6.476`), whereas `BF16_RNE`/`BF16_Kahan`/`GraphAware_BCIR_G5`/`FP32_Ref` all reach `3.29–3.50`.

## Reproducibility

```bash
/usr/bin/python3 src/stage0_gate0_verify.py
/usr/bin/python3 src/stage1_g5_graph_precision_and_bcir_layer.py
/usr/bin/python3 src/stage2_streaming_ode_outliers_fallbacks.py
OPENBLAS_NUM_THREADS=2 /usr/bin/python3 src/stage3_geometric_growth_g2_g3_g4.py --part g3g4
OPENBLAS_NUM_THREADS=2 /usr/bin/python3 src/stage3_geometric_growth_g2_g3_g4.py --part g2
/usr/bin/python3 src/stage4_50m_multiseed_precision_sweep.py --steps 36 --skip-existing
/usr/bin/python3 src/stage5_figures_and_manifest.py
```
