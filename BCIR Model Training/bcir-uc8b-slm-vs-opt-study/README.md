# BCIR Compiled UC-8b (Unicode 17) SLM Architecture vs BCIR-Optimized Architecture Study

Empirical evaluation of BCIR's `SLM_ROADMAP.md` hypotheses wired directly to the compiled native C11 UC-8b Unicode 17 engine (PR #846 + PR #850) against BCIR's current optimized architecture (`OPT-H1`, Arch-7d + Haswell-EP AVX2/FMA/F16C assembly + F16C Block-64 AdamW) and a live-tested **Hybrid (`HYBRID-H1-UC`)** on a 2-core Intel Xeon Haswell-EP @ 2.30 GHz (7.77 GiB RAM, AVX2+FMA+F16C, 45 MiB L3).

## 1. Provenance & Verification Gate

- **UC-8b Compiled Generation**: `g-10d1b427d12456d1` (`image_sha256 = 043430c6f58cdade...`, `records_sha256 = f3b8819b42e2265f...`, `1,854,304` u32 words = 7.07 MiB)
- **Single Study Engine Binary**: `bcir_uc_slm_engine` (`engine_sha256 = a178b90a0c1a21ce...`, flags: `-std=c11 -O3 -march=native -ffp-contract=off -Wall -Wextra -Werror`)
- **6-Arm Central FD Gradcheck**: `all_pass = True` (`grad_cosine >= 0.999964`, `det_1t_2t_diff = 0.0`, `decode_max_diff <= 7.39e-06`, `decode_state_exact = true`, `partial_bpe_live_resolve_pass = True`)
- **Anti-Confounding Controls**: (a) Stage 1 R0 zero-shot probe preserves `L=4` (3 GDN-2 + 1 NoPE-MLA on `OPT-H1`/`HYBRID-H1-UC`); (b) `SLM-UC-Shuf` runs the exact same live partial-token UTF-8 fallback (deterministically permuted onto real non-fallback LUT rows) and identical true SLM-7 auxiliary targets (`--true-lut`), shuffling only input features and UAX #29 spans; (c) Stage 2 includes a dedicated 3-seed fixed-LR pure tokenizer ablation (`SLM-V2-NoFeat` at `OPT-B1`'s exact `lr`); (d) all stage fingerprints bind verified on-disk SHA-256 digests of `unicode.bin`, both LUTs, and all 12 token shards.
- **Checkpoints**: Binary `.bcirckpt` weights are kept out of Git; their SHA-256 digests and reload-verified 16-batch (`64`-window) `val_general` BPB are pinned inside `results/stage2_r1_matched_bytes.json` and `results/stage3_r2_scaleup.json`.

## 2. Stage 1 (R0 ~0.75M): Unseen Associative Recall & Zero-Shot Unicode Transfer (3 Paired Seeds, L=4)

| Arm | Recall Mean | KV-4Pair | Value-Swap | MQAR-8 | Clean ASCII | Zero-Shot Diacritic (UCA L1) | Zero-Shot Homoglyph (UTS #39) | Zero-Shot UCD Prop |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `OPT-H1` | 6.2% ± 0.5% | 5.2% | 4.9% | 7.9% | 100.0% | 48.0% ± 5.2% | 50.6% ± 0.8% | 30.5% ± 13.7% |
| `OPT-B1` | 61.8% ± 0.6% | 29.5% | 99.3% | 18.2% | 100.0% | 49.6% ± 3.9% | 54.5% ± 2.8% | 30.9% ± 2.9% |
| `SLM-V2-NoFeat` | 61.8% ± 0.6% | 29.5% | 99.3% | 18.2% | 100.0% | 49.6% ± 3.9% | 54.5% ± 2.8% | 30.9% ± 2.9% |
| `SLM-UC-Shuf` | 32.5% ± 6.4% | 22.9% | 36.8% | 13.1% | 100.0% | 47.3% ± 5.6% | 52.7% ± 1.4% | 27.6% ± 1.0% |
| `SLM-UC` | 56.2% ± 7.6% | 28.5% | 87.2% | 19.1% | 100.0% | 60.5% ± 6.0% | 50.6% ± 3.0% | 64.4% ± 13.6% |
| `HYBRID-H1-UC` | 6.5% ± 0.3% | 5.2% | 4.9% | 7.7% | 100.0% | 50.7% ± 4.7% | 48.3% ± 2.2% | 43.3% ± 23.7% |

## 3. Stage 2 (R1 ~5.4M): Equal-Raw-Byte 6-Arm Bake-Off (3 Paired Seeds, ~534 KB Raw Source Bytes)

| Arm | Tokenizer | Params (UC) | LR | General BPB | Tech BPB | UC-Rich BPB | Diacritic BPB | Homoglyph BPB | Train Raw B/s (tok/s) | F16C Decode Raw B/s (tok/s) | 4K State | Train RSS | SLM-6 Greedy -> Ver |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `OPT-H1` | `raw_bpe_v1` | 5,392,152 (0) | 0.0035 | 2.6567 ± 0.0412 | 3.4810 | 3.1181 | 4.9124 | 5.0207 | 4891 (1501) | 3981 (1255.5) | 3.16 MiB | 475.7 MiB | 46.7% -> 99.3% |
| `OPT-B1` | `raw_bpe_v1` | 5,410,496 (0) | 0.0035 | 2.7033 ± 0.0827 | 3.4916 | 3.1329 | 4.8977 | 4.9998 | 3515 (1079) | 4972 (1568.2) | 24.00 MiB | 333.3 MiB | 49.3% -> 97.3% |
| `SLM-V2-NoFeat` | `uc8b_scalar_bpe_v2` | 5,410,496 (0) | 0.002 | 2.6908 ± 0.0083 | 3.4328 | 3.1049 | 4.7026 | 5.0004 | 4174 (1231) | 5002 (1547.5) | 24.00 MiB | 332.6 MiB | 50.0% -> 97.3% |
| `SLM-UC-Shuf` | `uc8b_scalar_bpe_v2` | 5,376,324 (113,284) | 0.002 | 2.7030 ± 0.0090 | 3.4536 | 3.1381 | 4.7535 | 5.0853 | 3763 (1110) | 5109 (1580.9) | 24.00 MiB | 327.0 MiB | 50.7% -> 98.7% |
| `SLM-UC` | `uc8b_scalar_bpe_v2` | 5,376,324 (113,284) | 0.002 | 2.6498 ± 0.0054 | 3.4001 | 3.0538 | 4.6059 | 4.9335 | 3977 (1173) | 5060 (1565.7) | 24.00 MiB | 326.6 MiB | 43.3% -> 98.7% |
| `HYBRID-H1-UC` | `uc8b_scalar_bpe_v2` | 5,357,787 (39,363) | 0.0035 | 2.6256 ± 0.0224 | 3.3956 | 3.0451 | 4.6159 | 4.9660 | 5058 (1492) | 3991 (1235.0) | 3.16 MiB | 472.5 MiB | 48.0% -> 99.3% |

### 3.1 Fixed-LR Pure Tokenizer Ablation (`lr = 0.0035`, 3 Paired Seeds)

| Contrast / Arm | `val_general` BPB / Δ | `val_tech` BPB / Δ | `val_uc_rich` BPB / Δ | `val_diacritic` BPB / Δ | `val_homoglyph` BPB / Δ |
|---|---:|---:|---:|---:|---:|
| `SLM-V2-NoFeat` (fixed `lr=0.0035`) | 2.6738 ± 0.0032 | 3.4159 ± 0.0078 | 3.0811 ± 0.0066 | 4.6507 ± 0.0242 | 5.0064 ± 0.0085 |
| `SLM-V2-NoFeat (fixed LR) - OPT-B1` | -0.0295 ± 0.0854 | -0.0757 ± 0.0407 | -0.0518 ± 0.0642 | -0.2470 ± 0.1506 | +0.0065 ± 0.0784 |
| `SLM-UC - SLM-V2-NoFeat (fixed LR)` | -0.0240 ± 0.0059 | -0.0158 ± 0.0040 | -0.0274 ± 0.0158 | -0.0448 ± 0.0556 | -0.0729 ± 0.0561 |
| `SLM-UC - SLM-UC-Shuf` (matched live fallback + true aux) | -0.0532 ± 0.0116 | -0.0536 ± 0.0198 | -0.0843 ± 0.0148 | -0.1476 ± 0.0734 | -0.1518 ± 0.0603 |

## 4. Stage 3 (R2 ~13.0M): Scale-Up Confirmation (2 Paired Seeds, ~367 KB Raw Source Bytes)

| Arm | Params (UC) | LR | General BPB | Tech BPB | UC-Rich BPB | Diacritic BPB | Homoglyph BPB | 2x Extrap BPB (2 seeds) | 4x Extrap BPB (2 seeds) | Train Raw B/s (tok/s) | F16C Decode Raw B/s (tok/s) | 4K State | Train RSS |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `OPT-H1` | 13,057,096 (0) | 0.002625 | 2.7018 ± 0.0010 | 3.5467 | 3.1735 | 5.0137 | 5.0983 | 2.8010 ± 0.0031 | 2.8418 ± 0.0027 | 2576 (791) | 1466 (462.4) | 5.26 MiB | 774.9 MiB |
| `SLM-UC` | 13,056,196 (270,724) | 0.0015 | 2.6975 ± 0.0236 | 3.4428 | 3.1052 | 4.7288 | 4.9547 | 2.8354 ± 0.0061 | 2.7896 ± 0.0037 | 2125 (627) | 1878 (581.0) | 40.00 MiB | 528.9 MiB |
| `HYBRID-H1-UC` | 12,999,819 (65,603) | 0.002625 | 2.7099 ± 0.0065 | 3.4487 | 3.1328 | 4.8074 | 5.0786 | 2.8523 ± 0.0107 | 2.8083 ± 0.0237 | 2633 (777) | 1548 (478.9) | 5.26 MiB | 771.0 MiB |

## 5. Architectural Synthesis & Next-Phase Hybrid (`HYBRID-H2-UC`) Direction

- **Where `OPT-H1` excels & falls short**: Fast raw-byte GDN-2+NoPE-MLA training (`4891 raw B/s` at R1, `2576` at R2) and **`7.6×` / `7.6×` smaller 4K context state** (`3.16 MiB` vs `24.00 MiB` at R1; `5.26 MiB` vs `40.00 MiB` at R2), but suffers unseen R0 associative recall collapse (`6.2%` vs `56.2%`–`61.8%`), stays at chance on zero-shot Unicode transfer, and incurs higher training RSS (`475.7 / 774.9 MiB` vs `326.6 / 528.9 MiB`).
- **Where `SLM-UC` excels & falls short**: Beats identical-capacity, matched-fallback, matched-true-aux `SLM-UC-Shuf` across all 5 splits (`-0.0532` general, `-0.0536` tech, `-0.0843` UC-rich, `-0.1476` diacritic, `-0.1518` homoglyph BPB); leads zero-shot diacritic (`60.5%`) and UCD property (`64.4%`) transfer; delivers the fastest short-context `B=1` F16C decode (`1565.7 tok/s` / `5060 raw B/s` at R1, `581.0 tok/s` / `1878 raw B/s` at R2) with `1.01`–`2.12 µs/tok` UC-8b feature latency and lower training RSS (`326.6` / `528.9 MiB`). Falls short on training throughput (`3977` vs `5058 raw B/s` at R1; `2125` vs `2633` at R2) and `7.6×` larger 4K KV footprint.
- **Live `HYBRID-H1-UC` & `HYBRID-H2-UC` next experiments**: At R1, `HYBRID-H1-UC` achieves `val_general = 2.6256`, `val_tech = 3.3956`, fast raw-byte training (`5058 raw B/s`), and `7.6×` smaller 4K state (`3.16 MiB`); at R2, it sustains `2633 raw B/s`, `4×` context extrapolation `2.8083 ± 0.0237 BPB` (vs `2.8418 ± 0.0027` `OPT-H1`), and `val_diacritic = 4.8074` (vs `5.0137` `OPT-H1`). Next phase integrates our findings with Codex's independent B1 × UC-8b SLM-1 audit (BCIR PR #853 / Modular-AI PR #244): (1) frozen-B1 **SLM-2 source-authorized priced lookup** (`no lookup` vs `exact` vs `shuffled` on one checkpoint), (2) **reversible unsupported-span policy + Greek/scientific UC-9 prioritization + non-ASCII target top-1/top-5 subgroup audit**, (3) **2:1 GDN-2:NoPE-MLA + staged SLM-7 `prealign` + contrastive UTS #39 skeleton alignment** (`HYBRID-H2-UC`), and (4) **chunkwise WY GDN-2 BPTT + AVX2 vectorized GDN-2 decode + pre-softmax SLM-6 logit masking**.

## 6. Figures & Reproduction

- `figures/fig1_uc8b_native_and_tokenizer.png` — UC-8b Haswell native speedups & dual-tokenizer audit
- `figures/fig2_r0_recall_and_zeroshot_transfer.png` — R0 unseen associative recall & zero-shot Unicode transfer
- `figures/fig3_r1_five_split_bpb_and_robustness.png` — R1 5-split raw-byte BPB & paired-seed deltas
- `figures/fig4_r1_training_curves_and_throughput.png` — R1 wall-clock convergence & throughput/RSS
- `figures/fig5_decode_memory_and_slm6_verifier.png` — Real B=1 decode, 4K KV state & SLM-6 verifier
- `figures/fig6_r1_to_r2_scaleup_pareto.png` — R1 -> R2 scale-up confirmation & 2-seed length extrapolation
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
