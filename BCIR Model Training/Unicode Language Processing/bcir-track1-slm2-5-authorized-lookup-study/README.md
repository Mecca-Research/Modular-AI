# BCIR Track 1 Study: Source-Authorized Priced Lookup (SLM-2..SLM-5) With Verified Unicode Fallback, Transfer Topologies, and Counterfactual Controls

Self-contained, single-binary reproducible benchmark implementing and empirically testing **Track 1 (SLM-2 through SLM-5)** directly against BCIR's merged `origin/main` (`1b2f645b`, PR #851 + PR #850 + PR #846) **strictly before staged `prealign`**.

## 1. Frozen Single-Binary & Artifact Provenance

| Artifact | Verified Value / SHA-256 |
|---|---|
| Single Track 1 C11 Engine (`bcir_track1_engine`) | `29c80e962bf021539bcce7ce6b54ce159d4e2036519c1ba762d71af2ade67b37` |
| 6-Arm Central FD `--gradcheck` + Partial-BPE Live Fallback (`E2 88 + 89 -> U+2209 ∉`) | `all_pass=True`, `partial_bpe_live_resolve_pass=True` |
| BCIR UC-8b Generation | `g-10d1b427d12456d1` |
| `unicode.bin` SHA-256 | `043430c6f58cdadec68f45e4931f415530ceb4bf2cde7659c695f4ea99f7c1fc` |
| `records.der` SHA-256 (`2,285` DER Latin records) | `f3b8819b42e2265fe2dd4ae16fce8694538acdf483df394c00a7a818cf257d8a` |
| Pre-load SHA-256 Checkpoint Guard | `9/9` frozen PR #243 checkpoints + `6/6` Stage 2B continuation checkpoints verified on disk prior to every load |
| Host Hardware | 2-core Intel Xeon Haswell-EP @ 2.3 GHz (AVX2/FMA/F16C/PCLMULQDQ, no AVX-512/AMX), 7.8 GiB RAM |

---

## 2. Executive Findings (Data-Plane Pass vs Honest Model-Side Exit Gate)

1. **SLM-2..SLM-5 Data Plane & Policy Enforcement — 100% PASS (Stage 1 & Stage 2A):**
   - **SLM-2:** All 6 appended legality rules (`binding, space, generation, bounds, fanout, engine`) trip in isolation with **`0` unauthorized bytes read**; `Theta.cool() == Theta.hot() == Theta.mem_bound()` legality is bit-identical; all 4 unmodeled axes (`fabric`, `sync`, `reliability`, `security`) remain strictly `0`; a synthetic 1,000× cheaper illegal `q8` plan is refused under `protected=True`; and protected requests missing `live_registry_head` or presenting a stale/spoofed head are refused under `generation` before any vector search even when `want_text=False`.
   - **SLM-3:** Sharded C11 `bcir_ai_q15_topk` matches exact `uint64` Python reference **100% bit-identically** across `N ∈ {65,535, 65,536, 65,537, 131,073}` (`1..3` shards), delivering **`64.92×`** (`65,536`) and **`69.53×`** (`131,073`) speedups on Haswell-EP, plus exact `cascade(8)` on 2 shards and `sum` at `|E|=1024` (legal) vs `|E|=1025` (native refused by `fanout`).
   - **SLM-4:** Canonical DER `LookupEnvelope` (`1273 B` single-space; `1277 B` two-space `cascade` binding an ordered commitment to both spaces) extends `BCIR-Unicode` (`OID 1.3.6.1.4.1.62596.5`, decoding all `2285` existing UC-8a records alongside envelopes), replays byte-identically, canonicalizes non-minimal BER→DER (Laws A1–A5), and refuses **`10/10`** tamper/pin-substitution attacks (including swapped second space and reversed space order).
   - **SLM-5:** Real frozen `R1-OPT-B1` hidden states (`d=192`) projected via C11 `bcir_ai_q8_rows_dot_f64` (`512×192`, `group_size=64`) achieve **`max_abs_fp64_err = 0.000e+00`** and **`100%` bit-identical Q15 query codes** (`4,096/4,096` in Stage 1; `12,288/12,288` on `2,285`-record `UNICODE_TABLE`).
   - **Real `sources.Registry` RAG Authorization:** Across a 120-row BCIR Catalog (`96` live authorized + `16` enterprise restricted + `8` stale), decoupled retrieval hits **`Recall@1 = 100.0%`**, **`Recall@3 = 100.0%`**, **`MRR@3 = 1.0000`**, **`0` unauthorized hits**, **`0` unauthorized bytes read**, **`12/12` (`100%`) explicit abstentions** after revocation, and **`4/4`** stale-head refusals at `mean = 17.84 ms/query`.

2. **Reversible Unsupported-Span Coverage Beats Strict Latin Dropping (`0.0%` vs `18.37%` Corpus Loss):**
   - Across **111 BCIR `docs/**/*.md` files** (`5,897,952` NFC+LF bytes, `8,842` paragraphs), only **`453` scalars** (`0.0077%` — `314` Greek, `90` Math, `24` Arabic, `24` Other, `1` Emoji) lie outside UC-8a's `2,285` DER Latin records, yet strict Latin-only paragraph dropping discards **`171` paragraphs (`1,080,116` bytes = `18.37%`)**. On **16 `GPT Data` `.md` files**, strict dropping loses **`7.46%`** (`201` paragraphs). BCIR's reversible unsupported-span coverage preserves **`100.00%` (`0` drops)** with byte-exact reconstruction.

3. **Causal Non-ASCII Unicode Feature Advantage Confirmed Under Identical Query-Group Byte Denominators (`Stage 2B`):**
   - Scoring the complete target answers of all 24 ASCII queries (`1,182 B`) and 24 non-ASCII queries (`890 B`, total `2,072 B` verified bit-identical across both `raw_bpe_v1` and `uc8b_scalar_bpe_v2`) after matched `+102.4K`-token continuation, **`R1-HYBRID-H1-UC-RAG` (`5.874 BPB` non-ASCII, `3.999 BPB` overall best at `3.16 MiB` 4K state)** and **`R1-SLM-UC-RAG` (`5.928 BPB`)** outperform `R1-OPT-B1-RAG` (`5.945`), `R1-OPT-H1-RAG` (`6.000`), `R1-SLM-V2-NoFeat-RAG` (`6.043`), and the matched permuted live-fallback control **`R1-SLM-UC-Shuf-RAG` (`6.032 BPB`, `-0.157` / `-0.104 BPB` causal UC-8b gain)**.

4. **Honest Negative Result & Mandatory Control Proof — Why Fixed-Weight Fact Flipping Has NOT Yet Passed:**
   - On all 9 frozen PR #243 checkpoints (Stage 2A, `160–240` LM steps), naive `no_lookup → exact_lookup` showed an apparent `-0.055 BPB` fact gain on `R1-OPT-B1`, **which our length-matched `shuffled_lookup` and counterfactual `H1-vs-H2` controls exposed as a pure prompt-length/format artifact (`Δ(exact vs shuffled) = -0.000 BPB`, `copy_shift = -0.001 BPB`, `0–1/16` fixed-weight flips)**.
   - Even after `+102.4K` disjoint tokens of **unmasked** `SRC/Q/A` causal LM continuation (Stage 2B, strictly pre-`prealign`), OOD fixed-weight fact flipping remained **`0/16` raw / `0–1/16` calibrated** across all 6 R1 topologies (with early in-format copy preference `-0.183 BPB` just emerging on `TRN-Node-001`), because random sequence slicing split ~40% of `SRC` headers and unmasked LM spent ~96% of gradient steps on prompt boilerplate rather than copied answer spans.
   - Meanwhile, SLM-5 frozen `BCIRQ8` hidden-state projection improved from `62.5% → 83.3%` UCD General_Category Top-1 (`0.0% → 12.5%` Recall@5) vs `100.0%` direct lexical Recall@1, empirically motivating **answer-span-masked retrieval-augmented loss (`SLM_ROADMAP.md` §5 phase 3)** and **relational-Gram distillation (`train_embedding_distillation`)** as the immediate next step before staged `prealign`.

---

## 3. Stage 2A — Zero-Shot Frozen PR #243 Checkpoints (All 9 R1 & R2 Topologies)

| Checkpoint | Scale | Tokenizer / LUT | `no_lookup` BPB | `shuffled` BPB | `exact` BPB | Δ(exact−shuf) | Non-ASCII `exact` BPB | Top-1 (`no→exact`) | Fact Flip (`raw / cal`) | 4K State |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `R1-OPT-B1` | R1 | raw_bpe_v1 / none | 4.559 | 4.561 | 4.561 | +0.000 | 6.988 | 3.1% → 3.1% | 1/16 / 0/16 | 24.00 MiB |
| `R1-OPT-H1` | R1 | raw_bpe_v1 / none | 4.663 | 4.659 | 4.657 | -0.003 | 7.088 | 4.5% → 4.5% | 0/16 / 2/16 | 3.16 MiB |
| `R1-SLM-V2-NoFeat` | R1 | uc8b_scalar_bpe_v2 / none | 4.523 | 4.537 | 4.510 | -0.027 | 6.869 | 4.6% → 5.3% | 0/16 / 2/16 | 24.00 MiB |
| `R1-SLM-UC-Shuf` | R1 | uc8b_scalar_bpe_v2 / shuffled | 4.562 | 4.567 | 4.562 | -0.006 | 6.952 | 5.8% → 6.0% | 0/16 / 2/16 | 24.00 MiB |
| `R1-SLM-UC` | R1 | uc8b_scalar_bpe_v2 / true | 4.539 | 4.537 | 4.540 | +0.003 | 6.921 | 3.4% → 3.7% | 0/16 / 1/16 | 24.00 MiB |
| `R1-HYBRID-H1-UC` | R1 | uc8b_scalar_bpe_v2 / true | 4.438 | 4.437 | 4.436 | -0.001 | 6.708 | 4.7% → 4.7% | 0/16 / 1/16 | 3.16 MiB |
| `R2-OPT-H1` | R2 | raw_bpe_v1 / none | 4.694 | 4.692 | 4.690 | -0.002 | 7.161 | 5.7% → 5.7% | 0/16 / 0/16 | 5.26 MiB |
| `R2-SLM-UC` | R2 | uc8b_scalar_bpe_v2 / true | 4.505 | 4.496 | 4.499 | +0.003 | 6.766 | 4.4% → 4.5% | 0/16 / 1/16 | 40.00 MiB |
| `R2-HYBRID-H1-UC` | R2 | uc8b_scalar_bpe_v2 / true | 4.629 | 4.632 | 4.630 | -0.001 | 7.077 | 5.3% → 5.4% | 0/16 / 1/16 | 5.26 MiB |

---

## 4. Stage 2B — Post-Continuation Transfer Topologies (`+102.4K` Disjoint Tokens, Pre-`prealign`)

| Post-Cont Arm (`~5.4M`) | `no_lookup` BPB | `shuffled` BPB | `exact` BPB | Δ(exact−shuf) | Non-ASCII `exact` BPB | Fact H1/H2 Top-1% | Fact Flip (`raw / cal`) | `val_tech` BPB | `val_gen` BPB | 4K State |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `R1-OPT-B1-RAG` | 4.054 | 4.037 | 4.029 | -0.008 | 5.945 | 9.1% / 9.4% | 0/16 / 0/16 | 3.338 | 3.258 | 24.00 MiB |
| `R1-OPT-H1-RAG` | 4.083 | 4.082 | 4.080 | -0.002 | 6.000 | 6.8% / 5.5% | 0/16 / 1/16 | 3.314 | 3.280 | 3.16 MiB |
| `R1-SLM-V2-NoFeat-RAG` | 4.111 | 4.112 | 4.087 | -0.024 | 6.043 | 12.9% / 12.0% | 0/16 / 1/16 | 3.237 | 3.208 | 24.00 MiB |
| `R1-SLM-UC-Shuf-RAG` | 4.092 | 4.089 | 4.076 | -0.013 | 6.032 | 11.4% / 9.6% | 0/16 / 0/16 | 3.214 | 3.223 | 24.00 MiB |
| `R1-SLM-UC-RAG` | 4.034 | 4.036 | 4.041 | +0.004 | 5.928 | 13.6% / 12.0% | 0/16 / 0/16 | 3.189 | 3.191 | 24.00 MiB |
| `R1-HYBRID-H1-UC-RAG` | 3.998 | 3.998 | 3.999 | +0.001 | 5.874 | 9.8% / 10.4% | 0/16 / 1/16 | 3.187 | 3.197 | 3.16 MiB |

---

## 5. Balanced 6-Order Uncontended Latency Replay & Isolated Post-Exec Peak RSS (`VmHWM`)

Decoupled SLM-2..4 lookup overhead across 48 queries: **`17.835 ms/query`** (`2.491 ms` `Registry.admit` + `11.090 ms` SLM-2/3 Q15 + `Registry.fetch` + `4.254 ms` canonical DER verify). Peak memory is read from Linux `/proc/self/status` `VmHWM` inside each child C11 process (reset on `execve()`, avoiding inherited parent Python RSS).

| Checkpoint | `no_lookup` (ms/q) | `exact_lookup` (ms/q) | `shuffled` (ms/q) | Total End-to-End `exact` (ms/q) | Post-Exec `VmHWM` RSS (MiB) |
|---|---:|---:|---:|---:|---:|
| `R1-OPT-B1` | 17.118 | 38.732 | 38.597 | **56.57** | 76.07 |
| `R1-OPT-H1` | 13.911 | 30.197 | 30.254 | **48.03** | 76.01 |
| `R1-SLM-UC` | 15.823 | 39.017 | 38.343 | **56.85** | 74.70 |
| `R1-HYBRID-H1-UC` | 13.726 | 31.126 | 30.303 | **48.96** | 74.63 |
| `R2-SLM-UC` | 33.875 | 79.005 | 78.689 | **96.84** | 128.71 |
| `R2-HYBRID-H1-UC` | 26.918 | 59.981 | 60.301 | **77.82** | 128.34 |

---

## 6. Figures

![SLM-2..5 Conformance & Q15 Sharding](figures/fig1_slm2_5_conformance_and_q15_sharding.png)
![Reversible Unicode Spans & Non-ASCII RAG](figures/fig2_reversible_unicode_spans_and_nonascii_rag.png)
![Cross-Topology RAG Controls Pre vs Post](figures/fig3_cross_topology_rag_controls_pre_vs_post.png)
![Counterfactual Artifact Exposure & Fact-Flip Audit](figures/fig4_fact_update_artifact_vs_counterfactual.png)
![SLM-5 Frozen Q8 Projection & Authorization Gate](figures/fig5_slm5_q8_projection_and_revocation_guard.png)
![Balanced 6-Order Latency & 4K Context State Pareto](figures/fig6_balanced_latency_and_kv_pareto.png)

---

## 7. Reproduction Commands

```bash
python3 src/build_track1_engine.py --force --save-gradcheck
python3 src/stage1_slm2_5_conformance_and_faults.py
python3 src/stage2_frozen_b1_and_topology_rag.py
python3 src/stage2b_retrieval_conditioned_transfer.py
/usr/bin/python3 src/stage3_figures_readme_manifest.py
```
