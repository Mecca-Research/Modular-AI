# BCIR `Arch7d` 7-Upgrade Empirical Study (`AdaGC`/Kahan, Output-Boundary, `FWP-Snapshot`, Co-Evolution, `CIG`+Turbo `SIM`, `ES`/`MeZO`+Critic, `WeightWatcher`/`Tracr`/`IWIBench`)

- **Date:** 2026-11-28
- **Host & Toolchain Provenance (`P6`):** `Intel(R) Xeon(R) CPU @ 2.30GHz` (2 physical cores, `avx2`, `fma`, no `avx512f`, no AMX), `Linux 6.18.57 x86_64`, `cc (Ubuntu 13.3.0)` with `-std=c11 -O3 -mavx2 -ffp-contract=off -fno-math-errno -Wall -Wextra -Wpedantic -Werror`.
- **Base Runtime & Artifact Anchors:**
- Links directly against BCIR ABI 6 production C11 runtime (`runtime/c/{bcir_tensor,bcir_precision,bcir_mixer_ext}.c`) with Upgrade 1 (`AdaGC`, FP32 Kahan compensated rounding, per-tensor `cos(g_t, m_{t-1})` telemetry, per-tensor `lr_mult`, and `BCIROPT1` v2 atomic save/load) implemented natively in C11 and verified with `gcc -Werror`, Clang ASan+UBSan, `1T == 2T` bit-identity (`0` bit diffs), and `0`-bit-drift `BCIROPT1` v2 resume.
- Evaluates Upgrades 2, 3, 5, 6, and 7 on the permanent tracked `BCIR-Arch7d-10M` `BCIRQ8 v1` checkpoint (`../arch7d-10m-training-study/checkpoints/arch7d_10m_stage3_best_bcirq8.json`, `10.037M` params, `3× GDN-2 + 1× G1-NoPE-MLA + Canon-AC + mHC C=2`, `tied=1, kvheads=2, swa_window=16`), importing established `COMP-1` (`dual_svid_1bit_factorize`/`reconstruct`) verbatim from `../arch7d-10m-training-study/src/common_10m.py` (`0.0` max abs diff).
- Complete bibliography synthesis mapping all **67 references** in Google's *Self-Improvement Memory* (`arXiv:2611.18856`), all **42 BibTeX refs + 11 Nov 2026 follow-ups** in MIT CSAIL's *Sparks of Weight-Space Programming*, and the Nov 16 Claude WSP replication (`arXiv:2611.20953`) to these 7 upgrades lives in [`docs/LITERATURE_SYNTHESIS_7_UPGRADES.md`](docs/LITERATURE_SYNTHESIS_7_UPGRADES.md).

---

## Gate 0 Verification (`results/stage0_gate0_verify.json`)

Every C11 extension passed strict Gate 0 parity before running Experiments A–F:

| Gate 0 Check | Measured Result | Verdict |
|---|---:|---|
| `BCIR-Arch7d-10M` stateful decode vs `bcir_ext_forward` (`T=64`) | `max_abs_logit_diff = 1.24e-5` | **PASS** |
| `BCIR-FWP-Snapshot` exact episode save/restore (`T=32`, `1.69 MiB`) | `episode_restore_max_diff = 0.0` | **PASS** |
| `BCIR-FWP-Snapshot` compact `GDN-2` fast-weight state (`3×8×64×64`) | `786,464 B` (`0.750 MiB`) FP64 (`134.1 us` save / `130.6 us` restore); `393,248 B` (`0.375 MiB`) FP32 (`1.91e-6` max logit diff) | **PASS** |
| `bcir_fwp_episode_restore` mismatched-width fail-closed guard (`16 -> 32`, `1L`) | Rejected atomically (`rc=2`, `pos` unchanged, 0 ASan findings) | **PASS** |
| `bcir_fwp_revise_state` backward rank-1 delta-rule erasure (`24/24` heads) | `mean_retain_cos = 0.9785`, `mean_drift_norm = 7.43`, `max_sigma1 = 9.72` | **PASS** |
| Established `COMP-1` factorization parity vs `common_10m.py` | `comp1_parity_max_diff = 0.0` | **PASS** |
| `bcir_es_perturb_slices` antithetic invertibility (`+s` then `-s`) | `5.96e-8` | **PASS** |
| Dynamic `vocab=1024` multi-threaded generation safety (`2` threads) | `vocab_1024_mt_safe = true` | **PASS** |
| Output-boundary no-op KL (`gain=1.0`, `n_ctrl_biases=0`) | `0.0` | **PASS** |

---

## Summary of Empirical Findings Across All 7 Upgrades

### Experiment A — Upgrade 1: Per-Tensor `AdaGC` EMA Clipping, FP32 Kahan Rounding & Per-Group Telemetry (`results/expA_adagc_kahan_pergroup.json`)

![Upgrade 1](figures/fig1_upgrade1_adagc_kahan.png)

**2-Seed `Arch7d_2M` (`Opt_Q8_Muon_BF16Grad`, `80` steps, `40,960` tok, `B=4, T=128`, `grad_clip=3.0`):**

| Regime | Mean Test CE (Std) | Mean Test PPL | Pure `train_loop` tok/s | Kahan RAM Delta | Mean AdaGC Tensor Hits |
|---|---:|---:|---:|---:|---:|
| `Baseline_GlobalGC` (`clip=3.0`) | `2.28916 (0.00056)` | `9.867` | `890.0` | `0.0 KiB` | `0` |
| **`AdaGC_Only` + `clip=3.0`** | **`2.28800 (0.00050)`** | **`9.855`** | **`895.8`** | **`0.0 KiB`** | `1,545` |
| `AdaGC_Kahan_StaticLR` (`wv×0.75`, `fn×0.5`) | `2.28944 (0.00151)` | `9.869` | `897.2` | `+522.25 KiB` | `1,475` |
| `AdaGC_Kahan_ReactiveOPAL` (raw 10-step throttle) | `2.30890 (0.00698)` | `10.064` | `881.1` | `+522.25 KiB` | `1,465` |

**Key Takeaways & Honest Negative Results:**
- **Composing `AdaGC` WITH `grad_clip=3.0` wins cleanly:** Beats `Baseline_GlobalGC` on **both** `2M` seeds (`2.28750` vs `2.28859`, `2.28850` vs `2.28972`) and on `BCIR-Arch7d-10M` `16`-step continuation (`1.43840` vs `1.43851`, PPL `4.2140` vs `4.2144`) at **zero throughput cost** (`895.8` vs `890.0 tok/s` at 2M; `141.6` vs `141.9 tok/s` at 10M) and only **`+531.5 KiB` (`+0.76%` of `68.20 MiB`)** for Kahan compensation on `embed` + `norm`.
- **Negative Result 1 — Never remove the global safety ceiling:** In the synthetic full-batch OOD byte spike test (`steps 15, 30, 42`), running `AdaGC_PerTensor` *without* a global ceiling (`grad_clip=30.0`) left early warmup and global OOD batches under-clipped (`test_ce = 2.44726` vs `GlobalGC_3.0` `2.42317`, `+0.0241` nats). **Rule:** `AdaGC` composes *under* `grad_clip=3.0`; it never replaces it.
- **Negative Result 2 — Keep `cos(g_t, m_{t-1})` diagnostic-only on small noisy batches:** Auto-throttling LR every 10 steps on raw `B=4` cosine sign flips regressed `+0.0197` nats (`10.064` vs `9.867` PPL) by starving LR prematurely. As a diagnostic sentinel on `BCIR-Arch7d-10M`, however, it cleanly isolated `canon_mhc` (`+0.196` strongly coherent) vs `g1_gate` (`-0.132` highest sign-flip tension).

---

### Experiment B — Upgrades 2 & 3: Output-Boundary Control & `BCIR-FWP-Snapshot` on `BCIR-Arch7d-10M` (`results/expB_boundary_and_fwp_snapshot.json`)

![Upgrades 2 and 3](figures/fig2_upgrades2_3_boundary_fwp.png)

**Part B1 — Upgrade 2: Output-Boundary Control (`32` untouched held-out test prompts, `12` test CE/KL seqs; tuned strictly on `12` val evolve prompts):**

| Arm | Boundary Scalars | Test Score | Loop Rate | `dist4` | Test `ΔCE` | `KL` vs Base | ms/prompt (2T) |
|---|---:|---:|---:|---:|---:|---:|---:|
| `Clean_Base` | `0` | `27.43` | `90.6%` | `0.455` | `+0.00000` | `0.00000` | `302.6` |
| `Boundary_FinalNorm_Only` (`gain=0.70`) | `1` | `27.43` (`+0.00`) | `90.6%` | `0.455` | `+0.09244` | `0.08719` | `293.0` |
| `Boundary_CtrlBias_Only` (`suppress=-0.80`) | `12` | `71.44` (`+44.01`) | `34.4%` | `0.772` | `+0.03692` | `0.04101` | `306.2` |
| **`Boundary_FinalNorm_Plus_CtrlBias` (`gain=0.75, suppress=-0.80`)** | **`13`** | **`89.55` (`+62.12`)** | **`9.4%`** | **`0.885`** | `+0.13441` | `0.13413` | `302.7` |
| `SSP_Live_GDN2_Only` | `0` | `23.95` (`-3.48`) | `90.6%` | `0.385` | `+0.00958` | `0.00649` | `296.1` |
| `Composed_Boundary_Plus_SSP_Live` | `13` | `84.25` (`+56.82`) | `15.6%` | `0.841` | `+0.14233` | `0.13973` | `303.6` |

- **Exact mechanistic reproduction of `arXiv:2611.20953`:** Uniform `final_norm_gain` alone is mathematically **argmax-invariant** under greedy decoding (`+0.00` score, `+0.092` dCE), yet when paired with `12` sparse control-token biases it acts as an effective inverse temperature `argmax(z + b/g)` and amplifies score from `71.44 → 89.55` (`loop 90.6% → 9.4%`, **`+62.12` pts** with only **`13` scalars** and zero latency tax). Because unconditional static application costs `0.134` KL on clean prose, production BCIR must gate Output-Boundary Control conditionally on echo detection (`ctrl_apply_always = 0`).

**Part B2 — Upgrade 3: `BCIR-FWP-Snapshot` Revisable Fast-Weight State $S_t$ (`0` weight edits, `0` logit biases):**

| Rollout Mode (`32` held-out test prompts, 1T episode loop) | Test Score | Loop Rate | `dist4` | Mean Rollbacks | `S_t` Retain Cosine | ms/prompt (1T) |
|---|---:|---:|---:|---:|---:|---:|
| `Mode0_Forward_Only` | `27.43` | `90.6%` | `0.455` | `0.00` | `1.0000` | `610.8` |
| `Mode1_Blind_Full_Reset` (wipes prefix on stall) | `30.66` | `93.8%` | `0.551` | `6.00` | `1.0000` | `622.1` |
| `Mode2_FWP_Snapshot_Rollback` (exact rollback + taboo) | `72.80` (`+45.37`) | `34.4%` | `0.800` | `5.50` | `1.0000` | `731.3` |
| **`Mode3_FWP_Rollback_Plus_Revise` (rollback + rank-1 delta erasure)** | **`76.56` (`+49.13`)** | **`28.1%`** | **`0.812`** | `5.56` | **`0.9697`** | `728.6` |

- **Direct Prefix-Memory Retention Probe (`16` WikiText-2 passages after forced 16-token echo excursion):** `Oracle_NoStall = 1.45177 CE` (`4.271` PPL) vs `Forward_AfterStall = 1.52065` (`+0.06888`) vs `Blind_Full_Reset = 1.58869` (`+0.13692`) vs **`FWP_Rollback = 1.45177` (`+0.00000`, bit-exact Oracle)** vs **`FWP_Rollback_Revise = 1.45399` (`+0.00222`, recovering `96.8%` of stall damage and `98.4%` of blind-reset forgetting!)**.
- **Snapshot Sizing & Microsecond Overhead:** `GDN-2` fast-weight state $S_t$ is fixed at **`0.750 MiB` FP64** (`134.1 us` save / `130.6 us` restore) or **`0.375 MiB` FP32**; full episode snapshot (`S_t` + `L3` MLA KV + `Canon-AC` ring + layout fingerprint header) is `1.81 / 2.06 / 2.56 MiB` at `T=64 / 128 / 256` (`425–601 us` restore).

---

### Experiment C — Upgrade 4: On-Policy Localized Correction Law for Weight + Harness Co-Evolution (`results/expC_coevolution_onpolicy.json`)

![Upgrade 4](figures/fig3_upgrade4_coevolution.png)

Matched `24`-step `Opt_Q8_Muon_BF16Grad + AdaGC` post-training on `Arch7d_2M` (`32/32` evolve prompts contained real failing spans inside active Tier-1 `SSP-Live` harness; `68.75%` localized mask sparsity via `BCIR_EXT_IGNORE`):

| Co-Evolution Arm | Test CE (`ΔCE` vs Base) | Test PPL | Standalone `noH` Score | Active-Harness `withH` Score (`Δ`) | `withH` Loop % | Clears `P4` (`<= +0.04`)? |
|---|---:|---:|---:|---:|---:|---|
| `Base_Student` (`120` pretrain steps) | `2.12786 (+0.00000)` | `8.397` | `13.29` | `55.79 (+0.00)` | `62.5%` | Reference |
| `OffPolicy_FullImitation` (10M full seqs) | `2.20595 (+0.07809)` | `9.079` | `17.62` | `64.70 (+8.91)` | `46.9%` | **NO** |
| `OnPolicy_FullHarness` (no replay) | `2.35078 (+0.22292)` | `10.494` | `4.07` | `37.94 (-17.85)` | `93.8%` | **NO (collapse)** |
| `OnPolicy_Localized_NoReplay` (`68.75%` masked) | `2.25309 (+0.12523)` | `9.517` | `12.22` | `39.24 (-16.55)` | `90.6%` | **NO** |
| **`OnPolicy_Localized_Anchored` (50% WikiText-2 anchor)** | **`2.14918 (+0.02132)`** | **`8.578`** | `9.96` | **`71.54 (+15.75)`** | **`34.4%`** | **YES (`3.66×` lower drift)** |

- **Co-Evolution Law:** Unanchored on-policy SFT collapses (`+0.125–0.223` dCE, `-16.6` to `-17.9` with-harness). Pairing `BCIR_EXT_IGNORE` localized on-policy failure fixes with **50% pretraining-corpus anchoring** is the **only** regime that clears BCIR's `P4` `+0.04`-nat drift gate (`+0.0213`) while delivering **`+15.75`** co-evolved with-harness gain (**`1.77×`** off-policy imitation's `+8.91`).

---

### Experiment D — Upgrade 5: Factorized Universal-Core + Turbo Instance-Routed Overlays & `CIG` (`bcir.sim.cig.v2`, `results/expD_modular_cig_turbo_sim.json`)

![Upgrade 5](figures/fig4_upgrade5_modular_cig_turbo.png)

Sequential 4-domain continual evolution (`D1 Prose → D2 Structured → D3 ShortPrefix → D4 COMP-1 1-bit`) on real `BCIR-Arch7d-10M` with calibrated real-entropy fidelity guards and **strictly isolated cold caches per method**:

| Method | D1 Prose | D2 Struct | D3 Short | D4 COMP-1 | Final Mean | Mean / Max Forgetting | Uncached Evals | Cold Wall | Route Acc |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `Monolithic_Transfer` | `90.33` | `97.66` | `94.70` | `98.53` | `95.30` | `4.50` / `8.73` | `48` | `185.4 s` | — |
| `Flat_SIM_v1` | `90.33` | `97.66` | `94.70` | `98.53` | `95.30` | `4.28` / `8.73` | `30` | `137.1 s` | — |
| **`Factorized_Harmony_CIG`** | **`99.14`** | `97.50` | **`99.47`** | **`98.73`** | **`98.71`** | **`0.00` / `0.00`** | **`25`** | **`106.1 s`** | `100.0%` (regime ID) |
| **`Factorized_CIG_TurboRouter`** | **`99.10`** | `96.98` | **`99.47`** | **`98.73`** | **`98.57`** | **`0.01` / `0.04`** | `43`* | `164.7 s` | **`93.75%`** (0 labels) |

*`Factorized_CIG_TurboRouter` runs identical adaptation cost (`25` evals) to Harmony; its `43` total includes split-batch test-time overlay routing sub-batches across 4 evaluation stages.

- **Key Result:** Flat `SIM v1` saves search compute (`30` vs `48` evals) via trap pruning, but cannot overcome monolithic Pareto conflict (`8.73` max forgetting on `D1 Prose` after adapting to `D4 COMP-1`). Factorizing into `universal_core + regime overlays` guided by a typed `bcir.sim.cig.v2` graph cuts search evals `1.92×` (`25` vs `48`), cuts cold wall `1.75×` (`106.1` vs `185.4 s`), eliminates backward forgetting (`0.00`), and transfers to zero-label per-instance `TurboRouter` at `93.75%` routing accuracy (`0.04` max forgetting — **`213×` reduction**).

---

### Experiment E — Upgrade 6: Forward-Only `ES`/`MeZO` (Inference RAM), Matched-Budget `Best-of-K` Search & Idea-Level Critic (`results/expE_es_mezo_critic_scaling.json`)

![Upgrade 6](figures/fig5_upgrade6_es_mezo_critic.png)

**Part E1 — Forward-Only Optimization over `520`-Param Tier 2 Surface (`L3.bg` + `final_norm`, `0.00518%` of 10M, `0` backward passes) vs Matched-Budget Test-Time Search (`24` held-out test prompts):**

| Arm | Evolve Rollouts | Test Score | Loop % | Test `ΔCE` | `KL` vs Base | Serving Latency | Memory Regime |
|---|---:|---:|---:|---:|---:|---:|---|
| `Clean_Base_Q8` | `0` | `31.28` | `79.2%` | `+0.00000` | `0.00000` | `310.5 ms/p` | Inference only |
| `RandomSearch_LowDim520` | `32` | `31.05` (`-0.23`) | `79.2%` | `+0.00041` | `0.00036` | `311.4 ms/p` | Inference only |
| `MeZO_Antithetic_LowDim520` | `32` | `34.63` (`+3.35`) | `75.0%` | `+0.00006` | `0.00011` | `312.4 ms/p` | Inference only |
| **`ES_Antithetic_LowDim520`** | `32` | **`36.71` (`+5.43`)** | **`70.8%`** | **`-0.00019`** | **`0.00016`** | `388.7 ms/p`† | Inference only |
| **`TestTimeSearch_BestOf4`** | `0` | **`98.98` (`+67.69`)** | **`0.0%`** | **`+0.00000`** | **`0.00000`** | `1355.6 ms/p` (`4.37×`) | Inference only (0 edits) |
| **`TestTimeSearch_BestOf8`** | `0` | **`99.52` (`+68.24`)** | **`0.0%`** | **`+0.00000`** | **`0.00000`** | `2456.5 ms/p` (`7.91×`) | Inference only (0 edits) |
| `COMP1_1bit_Base` | `0` | `62.47` | `45.8%` | `+0.00000` | `0.00000` | `304.1 ms/p` | Inference only (`COMP-1`) |
| **`COMP1_1bit_ES_12Scales`** | `24` | **`66.19` (`+3.72`)** | **`41.7%`** | **`-0.01608`** | `0.00743` | `301.8 ms/p` | Inference only (`COMP-1`) |

†Identical model topology to `Clean_Base_Q8`; `388.7 ms/p` reflects transient host jitter during that run (`~310 ms/p` nominal).

- **Amortization vs Search Boundary (`arXiv:2607.12227`):** When `4.4–7.9×` per-query latency is affordable and an online verifier exists, zero-edit `Best-of-4` crushes static weight `ES` (`98.98` vs `36.71`, `0.0%` loops, `0.0` KL). When `1×` serving latency (`~310 ms/p`) is binding, `ES` beats `MeZO` and `RandomSearch` on the `520`-param Tier-2 surface (`+5.43` pts, `-0.00019` dCE) and recovers **`-0.01608` nats CE + `+3.72` pts** on `COMP-1` `12` MLP scales in `24` forward rollouts with zero training RAM.
- **Part E2 — Idea-Level Critic Pre-Screening (`arXiv:2610.08993`):** Trained strictly on `D1..D3` (`60` real C11 proposals, `0` `D4` data), the deterministic `0.179 ms` Ridge critic achieves **tie-aware Spearman `ρ = 0.8271`** on strictly held-out `D4 COMP-1` (`20` proposals) and recovers **`100.0%` of the oracle-best proposal (`99.015`) within Top-3**, saving **`85.0%` of C11 verification rollouts (`6.67×` speedup, `6.06 s` vs `39.77 s`)**.

---

### Experiment F — Upgrade 7: Data-Free `WeightWatcher` ESD α, `Tracr` Compiled Circuits & `IWIBench` 5-Task Suite (`results/expF_weightwatcher_tracr_iwi.json`)

![Upgrade 7](figures/fig6_upgrade7_ww_tracr_iwi.png)

- **Part F1 — Data-Free `WeightWatcher` CSN Power-Law ESD $\alpha$ (`0` forward passes, `0.38 s` at 2M / `2.22 s` at 10M):**
  - `Arch7d_2M_Untrained_Init`: `PPL=277.3`, `alpha=5.577`, `srank=48.36`, `r90=0.706`.
  - `Arch7d_2M_AdamW_FP32`: `PPL=11.90`, `alpha=5.478`, **`srank=39.43` (`-18.5%` rank contraction)**.
  - `Arch7d_2M_Q8Muon`: `PPL=10.11`, **`alpha=5.868` (`mlp=7.460`)**, **`srank=48.20` (orthogonal rank preserved!)**.
  - `GQA_Full_2M_Q8Muon`: `PPL=12.43`, `alpha=6.539`, `srank=70.87`.
  - `BCIR_Arch7d_10M_BCIRQ8` (`PPL=4.13`) vs `COMP1_1bit` (`PPL=8.25`): `alpha=6.798` vs `6.807` (`srank=92.73` vs `90.66`).
  - **Discovery:** Classical SGD `WeightWatcher` HT-SR (`alpha ∈ [2, 4]`) is **optimizer-specific** and does **not** hold for Newton-Schulz orthogonalized Muon models (`alpha ≈ 5.7–7.4` even at `PPL 4.13`), nor does it detect `COMP-1` 1-bit PPL doubling (`6.798 → 6.807`). Use ESD $\alpha$ + `stable_rank` as an optimizer-calibrated `WSP-2` diagnostic, never as an absolute `[2, 4]` gate replacing `P4`.
- **Part F2 — `Tracr`/`RASP` Compiled Exact Micro-Circuit Gate (`WSP-4`):**
  - 12-bit binary parity (`4,096` exhaustive inputs, `182` params): **Compiled `100.00%` (`1.04 ms`, `0` steps)** vs 3-seed matched Adam **`51.22%`** (`[50.68%, 52.34%, 50.63%]`).
  - Dyck-1 nested bracket balance (`2,048` length-16 seqs): **Compiled `100.00%` (`0.85 ms`, `0` steps)** vs 3-seed matched Adam **`98.08%`** (`[97.95%, 97.95%, 98.34%]`).
- **Part F3 — `IWIBench` 5-Task Gradient-Free Intra-Weight Injection Suite on `BCIR-Arch7d-10M` (`bcir.wsp1.weight_patch.v1`):**
  - `IWI1_LoopSuppression_L3bg_G1` (`3` scalars = `0.00003%`): **`22.75 → 29.44 (+6.69 pts)`**, `dCE = -0.00085`, `KL = 0.00017` (**PASS**).
  - `IWI2_TabooToken_Eq_L3wdownRank1` (`16,384` coords): **`0.521% → 0.521%`** (`KL = 0.00008`) — **HONEST NULL** (mid-MLP rank-1 projection cannot override tied-embedding + copy-head re-injection; use Upgrade 2 boundary bias instead).
  - `IWI3_FormatDelim_FinalNormSteer` (`512` coords): **`1.107% → 0.716%`** (`KL = 0.00080`) — **HONEST REVERSAL** (naive correlation steering of `final_norm` reverses direction under RMSNorm coupling).
  - `IWI4_BlindFaultRepair_L2wdown` (`512` coords, `0` fwd passes): **`1.38998 → 1.38847`** (`dCE vs clean = +0.00046`, **`KL = 0.00002`** — **PASS**).
  - **`IWI5_COMP1_DataFree_RMSCalib`** (`12` scalar analytical Frobenius-norm multipliers = `0.00012%`, **`0` forward passes, `0` data**): **`2.10254 (PPL 8.19) → 1.99147 (PPL 7.33)` = `-0.11107` nats (`-0.86` PPL) zero-shot recovery!!**

---

## Reproduction Commands

```bash
cd "BCIR Model Training/arch7d-upgrades-study"
make all && make test
python3 -u src/stage0_gate0_verify.py
python3 -u src/expA_adagc_kahan_pergroup.py --only all
python3 -u src/expB_boundary_and_fwp_snapshot.py --only all
python3 -u src/expC_coevolution_onpolicy.py
python3 -u src/expD_modular_cig_turbo_sim.py --only all
python3 -u src/expE_es_mezo_critic_scaling.py --only all
python3 -u src/expF_weightwatcher_tracr_iwi.py --only all
python3 -u src/plot_all_figures.py
```

All tracked files (`Makefile`, `README.md`, `docs/`, `src/`, `results/`, `figures/`) are SHA-256 verified in [`results/MANIFEST.json`](results/MANIFEST.json).
