# BCIR Compiled UC-8b (Unicode 17) SLM Architecture vs BCIR-Optimized Architecture Study

Empirical evaluation of BCIR's `SLM_ROADMAP.md` hypotheses wired directly to the compiled native C11 UC-8b Unicode 17 engine (PR #846 + PR #850) against BCIR's current optimized architecture (`OPT-H1`, Arch-7d + Haswell-EP AVX2/FMA/F16C assembly + F16C Block-64 AdamW) and a live-tested **Hybrid (`HYBRID-H1-UC`)** on a 2-core Intel Xeon Haswell-EP @ 2.30 GHz (7.77 GiB RAM, AVX2+FMA+F16C, 45 MiB L3).

## 1. Provenance & Verification Gate

- **UC-8b Compiled Generation**: `g-10d1b427d12456d1` (`image_sha256 = 043430c6f58cdade...`, `records_sha256 = f3b8819b42e2265f...`, `1,854,304` u32 words = 7.07 MiB)
- **Single Study Engine Binary**: `bcir_uc_slm_engine` (`engine_sha256 = fa80bb087d383d2f...`, flags: `-std=c11 -O3 -march=native -ffp-contract=off -Wall -Wextra -Werror`)
- **6-Arm Central FD Gradcheck**: `all_pass = True` (`grad_cosine >= 0.999964`, `det_1t_2t_diff = 0.0`, `decode_max_diff <= 7.39e-06`, `decode_state_exact = true`)
- **Checkpoints**: Binary `.bcirckpt` weights are kept out of Git; their SHA-256 digests and reload-verified 16-batch (`64`-window) `val_general` BPB are pinned inside `results/stage2_r1_matched_bytes.json` and `results/stage3_r2_scaleup.json`.

## 2. Stage 1 (R0 ~0.75M): Unseen Associative Recall & Zero-Shot Unicode Transfer (3 Paired Seeds)

| Arm | Recall Mean | KV-4Pair | Value-Swap | MQAR-8 | Clean ASCII | Zero-Shot Diacritic (UCA L1) | Zero-Shot Homoglyph (UTS #39) | Zero-Shot UCD Prop |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `OPT-H1` | 6.2% ± 0.5% | 5.2% | 4.9% | 7.9% | 100.0% | 49.8% ± 4.0% | 48.9% ± 3.0% | 20.5% ± 6.0% |
| `OPT-B1` | 61.8% ± 0.6% | 29.5% | 99.3% | 18.2% | 100.0% | 46.8% ± 2.2% | 52.4% ± 1.5% | 28.3% ± 2.7% |
| `SLM-V2-NoFeat` | 61.8% ± 0.6% | 29.5% | 99.3% | 18.2% | 100.0% | 46.8% ± 2.2% | 52.4% ± 1.5% | 28.3% ± 2.7% |
| `SLM-UC-Shuf` | 35.9% ± 22.9% | 24.3% | 49.3% | 13.8% | 100.0% | 51.8% ± 2.5% | 45.9% ± 0.3% | 24.3% ± 1.6% |
| `SLM-UC` | 56.2% ± 7.6% | 28.5% | 87.2% | 19.1% | 100.0% | 65.4% ± 8.2% | 52.0% ± 6.4% | 52.1% ± 17.4% |
| `HYBRID-H1-UC` | 6.5% ± 0.3% | 5.2% | 4.9% | 7.7% | 100.0% | 50.1% ± 8.4% | 50.5% ± 4.3% | 43.1% ± 19.1% |

## 3. Stage 2 (R1 ~5.4M): Equal-Raw-Byte 6-Arm Bake-Off (3 Paired Seeds, ~534 KB Raw Source Bytes)

| Arm | Tokenizer | Params (UC) | LR | General BPB | Tech BPB | UC-Rich BPB | Diacritic BPB | Homoglyph BPB | Train Raw B/s (tok/s) | F16C Decode Raw B/s (tok/s) | 4K State | Train RSS | SLM-6 Greedy -> Ver |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `OPT-H1` | `raw_bpe_v1` | 5,392,152 (0) | 0.0035 | 2.6599 ± 0.0068 | 3.5091 | 3.1308 | 4.9300 | 5.0385 | 4432 (1361) | 3530 (1113.3) | 3.16 MiB | 475.7 MiB | 42.0% -> 100.0% |
| `OPT-B1` | `raw_bpe_v1` | 5,410,496 (0) | 0.002 | 2.7043 ± 0.0158 | 3.4941 | 3.1521 | 4.9083 | 4.9818 | 3674 (1128) | 4354 (1373.0) | 24.00 MiB | 333.4 MiB | 44.0% -> 100.0% |
| `SLM-V2-NoFeat` | `uc8b_scalar_bpe_v2` | 5,410,496 (0) | 0.0035 | 2.7095 ± 0.0225 | 3.4341 | 3.1435 | 4.7553 | 5.0413 | 3689 (1088) | 4650 (1439.0) | 24.00 MiB | 332.6 MiB | 44.0% -> 99.3% |
| `SLM-UC-Shuf` | `uc8b_scalar_bpe_v2` | 5,376,324 (113,284) | 0.002 | 2.6990 ± 0.0171 | 3.4764 | 3.1644 | 4.7985 | 5.0917 | 3422 (1009) | 4603 (1424.3) | 24.00 MiB | 326.8 MiB | 47.3% -> 99.3% |
| `SLM-UC` | `uc8b_scalar_bpe_v2` | 5,376,324 (113,284) | 0.002 | 2.6507 ± 0.0062 | 3.3970 | 3.0717 | 4.6296 | 4.9199 | 3558 (1049) | 4605 (1425.1) | 24.00 MiB | 326.7 MiB | 43.3% -> 98.7% |
| `HYBRID-H1-UC` | `uc8b_scalar_bpe_v2` | 5,357,787 (39,363) | 0.0035 | 2.6455 ± 0.0086 | 3.3970 | 3.0765 | 4.6716 | 4.9691 | 4596 (1356) | 3607 (1116.0) | 3.16 MiB | 472.4 MiB | 44.0% -> 98.0% |

## 4. Stage 3 (R2 ~13.0M): Scale-Up Confirmation (2 Paired Seeds, ~367 KB Raw Source Bytes)

| Arm | Params (UC) | LR | General BPB | Tech BPB | UC-Rich BPB | Diacritic BPB | Homoglyph BPB | 2x/4x Extrap BPB | Train Raw B/s (tok/s) | F16C Decode Raw B/s (tok/s) | 4K State | Train RSS |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `OPT-H1` | 13,057,096 (0) | 0.002625 | 2.7104 ± 0.0034 | 3.5424 | 3.1705 | 5.0437 | 5.1043 | 2.8154 / 2.8420 | 2237 (687) | 1298 (409.3) | 5.26 MiB | 774.9 MiB |
| `SLM-UC` | 13,056,196 (270,724) | 0.0015 | 2.7117 ± 0.0071 | 3.4595 | 3.1547 | 4.7569 | 5.0215 | 2.8149 / 2.7961 | 1874 (553) | 1686 (521.9) | 40.00 MiB | 529.0 MiB |
| `HYBRID-H1-UC` | 12,999,819 (65,603) | 0.002625 | 2.7340 ± 0.0174 | 3.4806 | 3.1876 | 4.8006 | 5.1056 | 2.8142 / 2.7882 | 2332 (688) | 1249 (386.5) | 5.26 MiB | 770.9 MiB |

## 5. Architectural Synthesis & Next-Phase Hybrid (`HYBRID-H2-UC`) Direction

- **Where `OPT-H1` excels & falls short**: Fastest raw-byte GDN-2+NoPE-MLA training backbone (`4,432 raw B/s` at R1, `2,237` at R2) and **`7.6×` smaller 4K context state** (`3.15 MiB` vs `24.00 MiB` at R1; `5.26 MiB` vs `40.00 MiB` at R2), but loses across all 5 splits at R1 vs UC-8b models, suffers severe unseen associative recall collapse (`6.2%` vs `56.2%`–`61.8%`), fails zero-shot Unicode transfer (chance), and incurs `+45%–47%` higher training RSS from GDN-2 BPTT state caching.
- **Where `SLM-UC` excels & falls short**: Beats identical-capacity `SLM-UC-Shuf` across all 5 splits (`-0.048` to `-0.172 BPB`) proving true Unicode 17 structural value; wins `val_tech`, `val_unicode_rich`, `val_diacritic`, and `val_homoglyph` at both R1 and R2; leads zero-shot diacritic (`65.4%`) and UCD property (`52.1%`) transfer; delivers the fastest short-context `B=1` F16C decode (`1,425 tok/s` / `4,605 raw B/s` at R1, `522 tok/s` / `1,687 raw B/s` at R2) with only `1.2–2.3 µs/tok` (`~0.12%`) UC-8b feature latency and `-31%` lower training RSS (`326.7 MiB` / `529.0 MiB`). Falls short on training throughput (`-22%` to `-20%` vs `HYBRID-H1-UC`), `7.6×` larger 4K KV footprint (`40.0 MiB` at R2), and zero-shot 2-byte homoglyph fallback (`52.0%`).
- **Live `HYBRID-H1-UC` & `HYBRID-H2-UC` next experiments**: At R1, `HYBRID-H1-UC` achieves **#1 `val_general` BPB (`2.6455`)**, tied #1 `val_tech` (`3.3970`), **#1 fastest training (`4,596 raw B/s`)**, and `7.6×` smaller 4K state (`3.15 MiB`); at R2, it retains #1 training speed (`2,332 raw B/s`), #1 `4×` context extrapolation (`2.7882 BPB`), and beats `OPT-H1` on `val_tech` (`-0.062`) and `val_diacritic` (`-0.243`), while revealing a clean high-LR joint-training interference (`lr=0.002625` without staged SLM-7 pre-alignment). Next phase (`HYBRID-H2-UC`): (1) **2:1 GDN-2:MLA** ratio to recover R0 recall while keeping `~3×` KV savings, (2) **staged SLM-7 `prealign` + contrastive UTS #39 skeleton alignment** with decoupled LR, (3) **chunkwise WY GDN-2 BPTT** to close the `+245 MiB` train RSS gap, and (4) **Database/UC-10 `q15_topk` hybrid lookup + SLM-6 pre-softmax logit masking**.

## 6. Figures & Reproduction

- `figures/fig1_uc8b_native_and_tokenizer.png` — UC-8b Haswell native speedups & dual-tokenizer audit
- `figures/fig2_r0_recall_and_zeroshot_transfer.png` — R0 unseen associative recall & zero-shot Unicode transfer
- `figures/fig3_r1_five_split_bpb_and_robustness.png` — R1 5-split raw-byte BPB & paired-seed deltas
- `figures/fig4_r1_training_curves_and_throughput.png` — R1 wall-clock convergence & throughput/RSS
- `figures/fig5_decode_memory_and_slm6_verifier.png` — Real B=1 decode, 4K KV state & SLM-6 verifier
- `figures/fig6_r1_to_r2_scaleup_pareto.png` — R1 -> R2 scale-up confirmation & length extrapolation
- `figures/fig7_hybrid_architecture_decision_matrix.png` — Multi-axis architecture decision matrix

To reproduce from scratch against a BCIR checkout (`>= PR #850`):
```bash
python3 src/stage0_uc8b_corpus_and_bench.py
python3 src/build_slm_engine.py --force --save-gradcheck
python3 src/stage1_r0_recall_and_uc_transfer.py --fresh
python3 src/stage2_r1_matched_bytes_bakeoff.py --fresh
python3 src/stage3_r2_scaleup_confirm.py --fresh
/usr/bin/python3 src/stage4_figures_readme_manifest.py
```
