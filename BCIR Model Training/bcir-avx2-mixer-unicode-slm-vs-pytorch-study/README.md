# BCIR Haswell-EP AVX2 Advanced Mixers + Unicode/SLM vs PyTorch 2.16 Study (2026-12-27)

Direct head-to-head accuracy and throughput study comparing **BCIR's native Haswell-EP AVX2+FMA+F16C C11 engine (`KERN_0 .. KERN_17`)** against **PyTorch 2.16 (oneAPI MKL 2026.2 + oneDNN 3.14.1)** on the **exact same architectures, parameter counts, initial flat weights, `mup_v1` optimizer schedule, training windows, and single FP32 evaluator**, advancing BCIR's advanced mixer family (`B0_GQA`, `WG11_WedgeGQA`, `MWMG_Hybrid`, `Triad_GW_UniSLM`) with UC-8b Unicode 17.0 & SLM-3/4/5/7 relational infrastructure.

## Headline Measured Results (2-Core Intel Xeon Haswell-EP @ 2.30 GHz, 7.8 GiB RAM)

- **Stage 0A Parity Gate (`4/4` PASS):** `1T == 2T` `0`-bit diff on forward & backward across all 4 architectures; vs PyTorch 2.16: `fwd rel_L2 <= 7.29e-7`, `loss abs <= 7.04e-7`, `grad rel_L2 <= 4.15e-7`, `1-step mup_v1 AdamW <= 1.22e-6`.
- **Stage 0B Microkernel Roofline:** `KERN_0` SGEMM **`1.09×`** MKL (`63.4%` FP32 peak), `KERN_13` CE **`9.70×`**, `KERN_14` FP64 AVX2 MPK **`11.19×`** (`0.000e+00` bit diff), `KERN_15` Wedge **`9.56×`**, `KERN_16` `Br=4` Flash GQA **`0.93×–0.99×`** SDPA, `KERN_17` Q15 Top-K **`2.85×`** (`0`-bit exact, `2×` less RAM).
- **Track 1A Isolated Step Speed (`8/8` Clean Sweep):** BCIR beats PyTorch 2.16 FP32 by **`1.29×–3.49×`** and emulated Haswell BF16 by **`23.5×–29.3×`** across both `PR #869` (`B=8, T=512, V=8192`) and `L1` (`B=8, T=256, V=4096`) geometries.
- **Track 1B Matched L1 Real-Text Training (`20` runs):** BCIR beats PyTorch on speed across all 4 arms (`1.04×–2.73×`, `~2.9×` lower RSS) with **`0.0000` BPB drift** on `MWMG_Hybrid` (`3.0269` vs `3.0269`) and `Triad_GW_UniSLM` (`3.0392` vs `3.0393`); `WG11_WedgeGQA` leads quality (`2.6301 BPB`, `-0.452 BPB` vs `B0_GQA`); `KERN_5` F16C block-64 AdamW cuts optimizer RAM **`-48.4%`** at **`0.0000–0.0001 BPB`** delta.
- **Track 1C Matched R0 Recall (`16` runs, `T=64`, tied):** BCIR beats PyTorch **`1.23×–3.22×`** (`9.7K–12.3K` vs `3.0K–10.0K tok/s`); `B0_GQA` reaches `100.0% ord64` / `59.0% kv1`; `Triad_GW_R0` (`s202`) hits `100.0% ord64` / `18.0% kv1`; `MWMG_Hybrid` (`s202`) matches PyTorch to the exact decimal (`25.8% == 25.8% kv1`) at `3.14×` speedup.
- **Track 2 Cached `B=1` 4K Decode on Trained Checkpoints (`4/4` Sweep):** BCIR F16C (`KERN_7+KERN_8`) hits **`267.7–687.6 tok/s`** at `T=4096` (**`2.14×–3.94×`** vs PyTorch FP32, **`3.46×–5.15×`** vs PyTorch BF16, `1.09–12.00 MiB` 4K state, `100%` Top-1 agreement).
- **Track 3 Native UC-8b Unicode + SLM-7 Transfer + `KERN_17` Q15 RAG (`12` runs):** Native C11 UAX#29 Word **`17.4×`** faster than Python; SLM-7 staged UC-8b zero-shot Greek/Cyrillic homoglyph transfer **`85.0%–95.0%`** (vs `37.5%` shuffled control & `42.5%` off) at **`3.23×–3.76×`** faster training than PyTorch; `KERN_17` Q15 RAG **`2.55×–2.82×`** faster than PyTorch with `32/32` reversed-field Top-1 (`0/32` bag), `32/32` fixed-weight Latin/Greek switches, `0/160` auth leaks, `0/1,200` homoglyph false joins.

## Figures

![Microkernel Roofline and Full 6L Step Speed](figures/fig1_microkernel_roofline_and_step_speed.png)
![L1 Language Modeling Quality and Speed-Quality Frontier](figures/fig2_l1_language_bpb_and_pareto.png)
![R0 Associative Recall and Live Training Speed](figures/fig3_r0_recall_and_length_extrapolation.png)
![Cached B=1 4K Decode Speed and Memory Frontier](figures/fig4_cached_decode_4k_and_kv_footprint.png)
![SLM-7 Staged UC-8b Cross-Script Transfer and KERN_17 Q15 RAG](figures/fig5_unicode_slm_transfer_and_q15_rag.png)

## Archive Contents

- [`ARCHITECTURES.md`](ARCHITECTURES.md) & [`results/model_architectures.json`](results/model_architectures.json): Exact specs for all 13 model configurations.
- [`FULL_MODEL_RUNS.md`](FULL_MODEL_RUNS.md) & [`results/full_model_runs_catalog.json`](results/full_model_runs_catalog.json): All **48** trained model runs with metrics & checkpoint hashes.
- [`../checkpoints-2026-12/avx2-mixer-unicode-slm-vs-pytorch-2026-12-27/`](../checkpoints-2026-12/avx2-mixer-unicode-slm-vs-pytorch-2026-12-27/): All **48** `.amixckpt` checkpoints (`575.9 MiB`) + `CHECKPOINTS_MANIFEST.json`.
- [`src/`](src/): Complete C11 engine, Python ctypes bridge, bit-matched PyTorch 2.16 twin, all stage runners, and figure generator.
- [`MANIFEST.json`](MANIFEST.json): Self-verified SHA-256 inventory of every study file (`bad = 0`).
