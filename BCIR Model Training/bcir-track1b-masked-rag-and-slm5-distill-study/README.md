# BCIR Track 1B: Answer-Span-Masked Retrieval SFT & SLM-5 Relational-Gram Distillation (Strictly Pre-`prealign`)

This study executes the two strictly pre-`prealign` (`include_aux_loss = 0`) prerequisites identified by Track 1 before staged UCD pre-alignment:

1. **Stage 1B-A (`SLM_ROADMAP.md` §5 phase 3):** 2-phase answer-span-masked retrieval-augmented SFT on complete, zero-truncation `(SRC, Q, A)` windows backed by real SLM-2..4 authorized lookups and `318` verified canonical DER `LookupEnvelope`s (`0` leaked evaluation items), across all 6 `R1` (`~5.4M`, `L=4`) arms, 2 matched `UnmaskedWin` controls on identical `(toks, tgts)` tensors, and all 3 `R2` (`~13.0M`, `L=8`) arms.
2. **Stage 1B-B (`SLM_ROADMAP.md` §2.5 & §6, SLM-5):** Relational-Gram distillation of `T_q^s` (`BCIRQ8`, `512 × 192`, `group_size = 64`) over all `2285` DER `UNICODE_TABLE` records (per-category stratified `1828 / 228 / 229` split embedding the exact `24` Track 1 held-out characters), directly audited against BCIR's `relational_gram_loss` and `relational_reference_loss` (`bcir/hosted/training/providers.py`), quantized via `bcir_native.quantize_q8`, and replayed end-to-end through C11 `bcir_ai_q8_rows_dot_f64` + canonical DER `LookupEnvelope` verification with zero `torch` imports on the lookup path.

## 1. Frozen Toolchain & Verification Pins

| Artifact | Verified Value |
|---|---|
| Single frozen C11 engine binary SHA-256 | `4bd71625668af9130ea1c7f3bf7e9c2baf56b3373281fc51de792edea2a74426` |
| Gradcheck suite (`track1b_engine_gradcheck.json`) | `all_pass = True`, `partial_bpe_live_resolve_pass = True`, SFT masked cos `OPT-B1=0.99999983`, `HYBRID-H1-UC=0.99999990`, SLM-5 distill backbone cos `OPT-B1=0.99999992`, `HYBRID-H1-UC=0.99998749`, `1T == 2T` `0.0` diff |
| UC-8b Generation / Image SHA-256 | `g-10d1b427d12456d1` / `043430c6f58cdadec68f45e4931f415530ceb4bf2cde7659c695f4ea99f7c1fc` |
| UC-8b `records.der` SHA-256 | `f3b8819b42e2265fe2dd4ae16fce8694538acdf483df394c00a7a818cf257d8a` |
| Strictly pre-`prealign` | `include_aux_loss = 0` (`strictly_pre_prealign = True`) |
| SFT dataset audit | `1790` examples (`{'corpus_rag': 495, 'induction_copy': 595, 'kv_counterfactual': 500, 'general_retention': 200}`), `318` DER envelopes verified, `leaked_items = 0`, `truncated_targets = 0` |
| Revocation & eval retrieval audit | `48/48` RAG exact (`top_k=2`), `16/16` Fact16 H1 & H2 recall@1 = `1.00`, `12/12` abstentions with `0` unauthorized bytes read |
| SLM-5 Q8/Q15 & DER audit (all 32 evals) | `q8_rows_dot_max_abs_fp64_err = 0.0`, `117248/117248` Q15 bit-identical, `229/229` DER envelopes verified, `zero_torch_lookup_verified = True` |

---

## 2. Stage 1B-A: Answer-Span-Masked Retrieval SFT (11 Controlled Arms)

![Stage 1B-A RAG & Fact16 Results](figures/fig1_masked_sft_rag_and_fact_flips.png)

| Arm | Masking | Base RAG Δshuf | **SFT RAG Δshuf** | SFT ASCII Δshuf | SFT Non-ASCII Δshuf | RAG Exact Top-1 | Fact16 H1→H2 (Cal, H1→V1 Top-1) | OOD12 Format-Shift | Δ`val_general` BPB |
|---|---|---:|---:|---:|---:|---:|---|---|---:|
| `R1-OPT-B1` | Masked | +0.000 | **-0.168** | -0.045 | -0.331 | 8.7% | 0/16 (cal 2/16, 16.7%) | 0/12 (cal 0/12) | +0.135 |
| `R1-OPT-H1` | Masked | -0.003 | **-0.084** | -0.034 | -0.150 | 11.0% | 0/16 (cal 0/16, 18.2%) | 0/12 (cal 1/12) | +0.155 |
| `R1-SLM-V2-NoFeat` | Masked | -0.027 | **-0.230** | -0.073 | -0.440 | 9.9% | 0/16 (cal 3/16, 17.4%) | 1/12 (cal 3/12) | +0.142 |
| `R1-SLM-UC-Shuf` | Masked | -0.006 | **-0.193** | -0.035 | -0.403 | 10.5% | 0/16 (cal 3/16, 17.4%) | 0/12 (cal 2/12) | +0.116 |
| `R1-SLM-UC` | Masked | +0.003 | **-0.154** | -0.035 | -0.312 | 11.8% | 0/16 (cal 3/16, 19.7%) | 0/12 (cal 1/12) | +0.140 |
| `R1-HYBRID-H1-UC` | Masked | -0.001 | **-0.095** | -0.041 | -0.167 | 12.5% | 0/16 (cal 2/16, 19.7%) | 0/12 (cal 0/12) | +0.134 |
| `R1-OPT-B1-UnmaskedWin` | UnmaskedWin | +0.000 | **-0.123** | -0.036 | -0.239 | 9.6% | 0/16 (cal 1/16, 15.9%) | 0/12 (cal 1/12) | +0.102 |
| `R1-HYBRID-H1-UC-UnmaskedWin` | UnmaskedWin | -0.001 | **-0.043** | -0.011 | -0.086 | 11.7% | 0/16 (cal 1/16, 14.4%) | 0/12 (cal 0/12) | +0.120 |
| `R2-OPT-H1` | Masked | -0.002 | **-0.001** | -0.002 | +0.001 | 6.2% | 0/16 (cal 0/16, 14.4%) | 0/12 (cal 0/12) | +0.235 |
| `R2-SLM-UC` | Masked | +0.003 | **-0.019** | -0.018 | -0.019 | 8.8% | 0/16 (cal 2/16, 15.9%) | 0/12 (cal 1/12) | +0.231 |
| `R2-HYBRID-H1-UC` | Masked | -0.001 | **-0.004** | -0.000 | -0.009 | 6.7% | 0/16 (cal 0/16, 13.6%) | 0/12 (cal 1/12) | +0.178 |

### Key Causal Findings (Stage 1B-A)

1. **Answer-span masking causally beats matched unmasked complete windows on identical `(toks, tgts)` arrays:**
   - `R1-OPT-B1`: `-0.168` vs. `-0.123` BPB (`+36.2%` stronger counterfactual RAG gain).
   - `R1-HYBRID-H1-UC`: `-0.095` vs. `-0.043` BPB (`2.21x` stronger counterfactual RAG gain).
2. **Negative `ΔBPB(exact − shuffled)` achieved on BOTH ASCII (`1,182 B`) and non-ASCII (`890 B`) across `10 / 11` arms**, led by `R1-SLM-V2-NoFeat` (`-0.230` overall, `-0.440` non-ASCII) while `R1-HYBRID-H1-UC` and `R1-SLM-UC` reach the highest exact-lookup next-token top-1 (`12.5%` and `11.8%`).
3. **Full GQA outperforms matched 3:1 GDN-2 + NoPE-MLA hybrids in counterfactual `ΔBPB` at both scales:** at `R1` (`L=4`), `R1-SLM-UC` vs. `R1-HYBRID-H1-UC` is `1.63x` (`-0.154` vs. `-0.095`), `R1-OPT-B1` vs. `R1-OPT-H1` is `2.00x` (`-0.168` vs. `-0.084`), and `R1-SLM-V2-NoFeat` vs. `R1-HYBRID-H1-UC` is `2.43x`; at `R2` (`L=8`, lower 31K masked-token budget), `R2-SLM-UC` vs. `R2-HYBRID-H1-UC` is `4.65x` (`-0.0186` vs. `-0.0040`). Meanwhile, hybrids retain **`7.60x` smaller 4K context state** (`3.16 MiB` vs `24.00 MiB` at `R1`; `5.26 MiB` vs `40.00 MiB` at `R2`) and **`1.27x–1.34x` lower median exact-lookup query latency**.
4. **Honest pre-`prealign` gate hold on fixed-weight `Fact16` flips:** Across all 11 arms (and 8 mechanistic calibration pilots including 1-hop MQAR and 2-chunk selective copy), uncalibrated `Fact16` flips remain `0/16` (calibrated up to `3/16`, `h1_v1_top1` up to `19.7%`). Consequently, **`fact16_ge_12_of_16_met = False`**, and Track 1B holds staged `prealign` until deeper LM pre-training crosses the content-based 2-layer induction-head phase transition.

![Masked vs Unmasked & R1 vs R2 Scaling](figures/fig2_masked_vs_unmasked_and_r1_vs_r2_induction.png)

### Balanced 6-Order Serving Latency Replay & 4K Context State

![Pareto Frontier & Latency](figures/fig3_rag_gain_vs_lm_retention_and_latency.png)

| SFT Checkpoint | No-Lookup Median | **Exact-Lookup Median** | Shuffled Median | Peak RSS (`VmHWM`) | 4K Context State |
|---|---:|---:|---:|---:|---:|
| `R1-OPT-B1` | 15.72 ms | **37.72 ms** | 37.88 ms | 75.9 MiB | 24.00 MiB |
| `R1-OPT-H1` | 14.08 ms | **30.59 ms** | 30.46 ms | 75.8 MiB | 3.16 MiB |
| `R1-SLM-UC` | 16.26 ms | **40.23 ms** | 38.81 ms | 74.5 MiB | 24.00 MiB |
| `R1-HYBRID-H1-UC` | 14.00 ms | **30.04 ms** | 30.17 ms | 74.5 MiB | 3.16 MiB |
| `R2-SLM-UC` | 31.39 ms | **78.06 ms** | 77.21 ms | 128.5 MiB | 40.00 MiB |
| `R2-HYBRID-H1-UC` | 28.21 ms | **61.58 ms** | 63.88 ms | 128.2 MiB | 5.26 MiB |

---

## 3. Stage 1B-B: SLM-5 Relational-Gram Distillation (`UNICODE_TABLE`, 2,285 DER Records)

- **Per-category stratified split (`split_sha256`):** `0bdfcdc0ddb7cfebdd15839834ced7081e21e6cf4dd30d326852045a31beff2a` (`1828 / 228 / 229` across all General Categories, embedding the exact `24` Track 1 held-out characters)
- **BCIR orthogonal reference floors:** `val_228 = 0.209190`, `test_229 = 0.211484`
- **Direct `LexicalHashProvider` oracle (`test_229`):** standard prompt R@1 = `99.13%`, unseen minimal paraphrase R@1 = `51.53%`

![SLM-5 Relational-Gram Ablation Ladder](figures/fig4_slm5_relational_gram_ablation.png)
![BCIR Floor, Collapse Cure & Minimal-Paraphrase Stress Test](figures/fig5_slm5_bcir_floor_and_minimal_paraphrase.png)

| Arm | Method | `test_229` Gram Loss (vs Ref) | Pearson `r` | `mean(\|off\|)` (Guard `<0.95`) | R@1 | R@5 | **R@10** | **GC Top-1** | T1-24 R@5 | Min-Para GC |
|---|---|---:|---:|---|---:|---:|---:|---:|---:|---:|
| `R1-OPT-B1` | `track1_ridge48_last` | 0.22322 (1.06x) | -0.003 | 0.912 (PASS) | 0.4% | 0.9% | **2.2%** | **22.3%** | 0.0% | — |
| `R1-OPT-B1` | `frozen_ridge1828_last` | 0.19566 (0.93x) | 0.317 | 0.886 (PASS) | 3.1% | 10.5% | **14.8%** | **63.8%** | 8.3% | — |
| `R1-OPT-B1` | `frozen_ridge1828_mean` | 0.17480 (0.83x) | 0.400 | 0.861 (PASS) | 0.4% | 3.9% | **7.9%** | **70.7%** | 4.2% | 20.1% |
| `R1-OPT-B1` | `frozen_pure_relgram_unaligned` | 0.08402 (0.40x) | 0.150 | 0.595 (PASS) | 0.0% | 0.0% | **0.0%** | **14.4%** | 0.0% | — |
| `R1-OPT-B1` | `frozen_pure_relgram_procrustes` | 0.08407 (0.40x) | 0.150 | 0.596 (PASS) | 0.4% | 2.2% | **3.9%** | **35.4%** | 0.0% | 12.2% |
| `R1-OPT-B1` | `frozen_relgram_xgram_nce` | 0.04378 (0.21x) | 0.357 | 0.549 (PASS) | 0.9% | 7.0% | **10.9%** | **65.1%** | 12.5% | 17.0% |
| `R1-OPT-B1` | `joint_pure_relgram_procrustes` | 0.02315 (0.11x) | 0.615 | 0.496 (PASS) | 0.4% | 3.9% | **7.0%** | **70.7%** | 8.3% | 18.3% |
| `R1-OPT-B1` | `joint_relgram_xgram_nce` | 0.01461 (0.07x) | 0.709 | 0.493 (PASS) | 0.9% | 4.4% | **9.6%** | **82.5%** | 4.2% | 44.1% |
| `R1-SLM-UC` | `track1_ridge48_last` | 0.27231 (1.29x) | 0.058 | 0.967 (**FAIL**) | 0.0% | 0.0% | **0.9%** | **16.6%** | 0.0% | — |
| `R1-SLM-UC` | `frozen_ridge1828_last` | 0.23502 (1.11x) | 0.319 | 0.930 (PASS) | 0.4% | 1.3% | **2.6%** | **43.7%** | 0.0% | — |
| `R1-SLM-UC` | `frozen_ridge1828_mean` | 0.17139 (0.81x) | 0.515 | 0.856 (PASS) | 0.9% | 4.8% | **6.1%** | **70.7%** | 4.2% | 3.1% |
| `R1-SLM-UC` | `frozen_pure_relgram_unaligned` | 0.08403 (0.40x) | 0.298 | 0.585 (PASS) | 0.0% | 0.0% | **0.0%** | **29.3%** | 0.0% | — |
| `R1-SLM-UC` | `frozen_pure_relgram_procrustes` | 0.08406 (0.40x) | 0.299 | 0.584 (PASS) | 0.4% | 1.8% | **3.9%** | **49.3%** | 0.0% | 7.4% |
| `R1-SLM-UC` | `frozen_relgram_xgram_nce` | 0.05390 (0.25x) | 0.444 | 0.554 (PASS) | 0.0% | 4.4% | **10.0%** | **59.8%** | 4.2% | 10.9% |
| `R1-SLM-UC` | `joint_pure_relgram_procrustes` | 0.02204 (0.10x) | 0.643 | 0.490 (PASS) | 0.0% | 2.6% | **7.0%** | **75.5%** | 0.0% | 7.4% |
| `R1-SLM-UC` | `joint_relgram_xgram_nce` | 0.01745 (0.08x) | 0.719 | 0.487 (PASS) | 1.3% | 2.6% | **7.4%** | **83.8%** | 4.2% | 43.7% |
| `R1-HYBRID-H1-UC` | `track1_ridge48_last` | 0.21961 (1.04x) | 0.015 | 0.895 (PASS) | 0.0% | 0.0% | **0.4%** | **16.6%** | 0.0% | — |
| `R1-HYBRID-H1-UC` | `frozen_ridge1828_last` | 0.17224 (0.81x) | 0.388 | 0.857 (PASS) | 1.8% | 9.6% | **15.3%** | **60.7%** | 4.2% | — |
| `R1-HYBRID-H1-UC` | `frozen_ridge1828_mean` | 0.16096 (0.76x) | 0.515 | 0.844 (PASS) | 0.9% | 6.1% | **10.5%** | **72.9%** | 0.0% | 27.5% |
| `R1-HYBRID-H1-UC` | `frozen_pure_relgram_unaligned` | 0.07224 (0.34x) | 0.297 | 0.553 (PASS) | 0.0% | 0.0% | **0.4%** | **16.6%** | 0.0% | — |
| `R1-HYBRID-H1-UC` | `frozen_pure_relgram_procrustes` | 0.07223 (0.34x) | 0.297 | 0.551 (PASS) | 0.9% | 2.2% | **3.9%** | **45.0%** | 0.0% | 28.8% |
| `R1-HYBRID-H1-UC` | `frozen_relgram_xgram_nce` | 0.04463 (0.21x) | 0.472 | 0.531 (PASS) | 1.8% | 6.6% | **9.6%** | **71.6%** | 8.3% | 31.0% |
| `R1-HYBRID-H1-UC` | `joint_pure_relgram_procrustes` | 0.02438 (0.12x) | 0.638 | 0.486 (PASS) | 0.4% | 4.4% | **8.3%** | **69.0%** | 0.0% | 5.7% |
| `R1-HYBRID-H1-UC` | `joint_relgram_xgram_nce` | 0.01476 (0.07x) | 0.726 | 0.476 (PASS) | 1.3% | 5.7% | **13.5%** | **86.0%** | 4.2% | 35.8% |
| `R1-SLM-UC-SFT` | `track1_ridge48_last` | 0.10174 (0.48x) | 0.141 | 0.709 (PASS) | 0.4% | 0.9% | **2.2%** | **18.3%** | 0.0% | — |
| `R1-SLM-UC-SFT` | `frozen_ridge1828_last` | 0.13095 (0.62x) | 0.564 | 0.803 (PASS) | 0.9% | 7.0% | **14.8%** | **73.8%** | 12.5% | — |
| `R1-SLM-UC-SFT` | `frozen_ridge1828_mean` | 0.11090 (0.52x) | 0.636 | 0.775 (PASS) | 2.6% | 14.4% | **24.0%** | **86.5%** | 16.7% | 36.2% |
| `R1-SLM-UC-SFT` | `joint_relgram_xgram_nce` | 0.00938 (0.04x) | 0.748 | 0.467 (PASS) | 4.4% | 17.5% | **31.0%** | **92.1%** | 16.7% | 66.4% |
| `R1-HYBRID-H1-UC-SFT` | `track1_ridge48_last` | 0.16180 (0.77x) | 0.095 | 0.837 (PASS) | 0.4% | 1.3% | **2.6%** | **21.0%** | 0.0% | — |
| `R1-HYBRID-H1-UC-SFT` | `frozen_ridge1828_last` | 0.11250 (0.53x) | 0.564 | 0.777 (PASS) | 3.9% | 18.3% | **31.4%** | **75.5%** | 29.2% | — |
| `R1-HYBRID-H1-UC-SFT` | `frozen_ridge1828_mean` | 0.10504 (0.50x) | 0.646 | 0.765 (PASS) | 4.4% | 16.2% | **28.4%** | **86.5%** | 25.0% | 34.9% |
| `R1-HYBRID-H1-UC-SFT` | `joint_relgram_xgram_nce` | 0.00815 (0.04x) | 0.777 | 0.475 (PASS) | 3.5% | 22.3% | **38.4%** | **90.4%** | 29.2% | 40.6% |

### Key Scientific Discoveries (Stage 1B-B)

1. **Track 1 Ridge-48 failed BCIR's relational floor on all 3 base arms** (`1.04x–1.29x` orthogonal reference floor), and on `R1-SLM-UC` failed BCIR's collapse guard (`mean(|off_diag|) = 0.967 >= 0.95`).
2. **Empirical proof of `O(D)` rotational invariance + train-only orthogonal Procrustes `Q*`:** Across all 3 base arms, applying train-only `Q*` (`W <- Q*^T W`) to `frozen_pure_relgram_unaligned` preserves `relational_gram_loss` to within `0.00004` Q8 rounding while rescuing held-out `R@10` from `0.0%–0.4%` to `3.9%` and `GC Top-1` from `14.4%–29.3%` to `35.4%–49.3%`.
3. **Major Stage 1B-A × Stage 1B-B synergy:** Answer-span-masked retrieval SFT de-collapsed the backbone hidden representations (`R1-SLM-UC` `track1_ridge48` `off_diag: 0.967 -> 0.709`), enabling joint `RelGram + CrossGram + InfoNCE` to reach:
   - **`R1-SLM-UC-SFT`:** `gram = 0.00938` (`0.04x` ref, **`29.0x` below Track 1**), `r = 0.748`, `off = 0.467`, **`R@1 = 4.4%`**, **`R@5 = 17.5%`**, **`R@10 = 31.0%`** (35.6x Track 1), **`GC = 92.1%`**, **`T1-24 R@5 = 16.7%`**, and unseen minimal-paraphrase **`GC = 66.4%`**.
   - **`R1-HYBRID-H1-UC-SFT`:** `gram = 0.00815` (`0.04x` ref), `r = 0.777`, `off = 0.475`, **`R@1 = 3.5%`**, **`R@5 = 22.3%`**, **`R@10 = 38.4%`**, **`GC = 90.4%`**, **`T1-24 R@5 = 29.2%`**, and unseen minimal-paraphrase **`GC = 40.6%`**, at `7.60x` smaller 4K context state.

![Track 1B Executive Pre-Prealign Readiness Matrix](figures/fig6_track1b_prealign_readiness_matrix.png)

---

## 4. Exact Reproduction Commands

```bash
# 1. Build frozen Track 1B C11 engine & run full analytical gradcheck (LM + SFT masked + SLM-5 distill)
python3 -u "BCIR Model Training/bcir-track1b-masked-rag-and-slm5-distill-study/src/build_track1b_engine.py" --force --save-gradcheck

# 2. Stage 1B-A: Train all 11 arms (batched per arm to stay within single-command time limits) & finalize
for arm in R1-OPT-B1 R1-OPT-H1 R1-SLM-V2-NoFeat R1-SLM-UC-Shuf R1-SLM-UC R1-HYBRID-H1-UC R1-OPT-B1-UnmaskedWin R1-HYBRID-H1-UC-UnmaskedWin; do
  python3 -u "BCIR Model Training/bcir-track1b-masked-rag-and-slm5-distill-study/src/stage1b_masked_rag_sft.py" --arms "$arm" --reuse-saved --skip-eval
done
for arm in R2-OPT-H1 R2-SLM-UC R2-HYBRID-H1-UC; do
  python3 -u "BCIR Model Training/bcir-track1b-masked-rag-and-slm5-distill-study/src/stage1b_masked_rag_sft.py" --arms "$arm" --phase 3a --reuse-saved --skip-eval
  python3 -u "BCIR Model Training/bcir-track1b-masked-rag-and-slm5-distill-study/src/stage1b_masked_rag_sft.py" --arms "$arm" --phase 3b --reuse-saved --skip-eval
done
python3 -u "BCIR Model Training/bcir-track1b-masked-rag-and-slm5-distill-study/src/stage1b_masked_rag_sft.py" --eval-bases-only
python3 -u "BCIR Model Training/bcir-track1b-masked-rag-and-slm5-distill-study/src/stage1b_masked_rag_sft.py" --finalize

# 3. Stage 1B-B: SLM-5 Relational-Gram distillation across all 5 arms (requires NumPy via /usr/bin/python3)
for arm in R1-OPT-B1 R1-SLM-UC R1-HYBRID-H1-UC; do
  for m in frozen jgram jhyb; do
    /usr/bin/python3 -u "BCIR Model Training/bcir-track1b-masked-rag-and-slm5-distill-study/src/stage2b_slm5_relational_distill.py" --arms "$arm" --methods "$m" --reuse-saved
  done
done
for arm in R1-SLM-UC-SFT R1-HYBRID-H1-UC-SFT; do
  /usr/bin/python3 -u "BCIR Model Training/bcir-track1b-masked-rag-and-slm5-distill-study/src/stage2b_slm5_relational_distill.py" --arms "$arm" --methods all --reuse-saved
done
/usr/bin/python3 -u "BCIR Model Training/bcir-track1b-masked-rag-and-slm5-distill-study/src/stage2b_slm5_relational_distill.py" --finalize

# 4. Stage 1B-C: Regenerate all 6 figures, README.md, and verified MANIFEST.json
/usr/bin/python3 -u "BCIR Model Training/bcir-track1b-masked-rag-and-slm5-distill-study/src/stage3b_figures_readme_manifest.py"
```
