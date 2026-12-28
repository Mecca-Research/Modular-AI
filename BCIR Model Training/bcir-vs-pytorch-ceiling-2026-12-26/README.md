# Native BCIR vs PyTorch vs the CPU's ceiling (2026-12-26)

> **Hardware:** 4-vCPU Intel Xeon 6 class guest (CPUID family 6 model 167, reported "Xeon Processor @ 2.30GHz",
> about 3.8 GHz under load), AVX-512 + AMX, 48 KiB L1d, 2 MiB L2, 504 MiB shared L3, 15.7 GiB RAM, KVM, no PMU.
> **Upstream:** BCIR `docs/research/BCIR_VS_PYTORCH_CEILING_2026-12-26.md` and `tools/models/bcir_vs_pytorch/`
> (draft PR).

Same model, same data, same initial weights and data order, trained three ways: fully native BCIR (GEM/StreamPack
program with dispatch measured on this host), BCIR's MIXER-EXT engine, and PyTorch 2.16 (CPU, oneDNN/MKL). Then
each stack's machine code is measured against this CPU's measured peaks. The BCIR report has the full analysis;
this folder holds the results it is built from.

## Summary

- **Accuracy (5M tokens, 3 seeds, one scorer):** with the optimizer copied exactly, BCIR and PyTorch train to the
  same model: MWMG test BPB 2.2357 (MIXER-EXT) vs 2.2328 (PyTorch BF16), B0 2.2654 (native BCIR) vs 2.2587 / 2.2566
  (PyTorch BF16 / FP32). The big gap is inside BCIR: MIXER-EXT's optimizer (learning rate x 0.5 on layer matrices, no
  decay on norms) gives B0 2.2124, 0.053 better than the native GEM/StreamPack run on every seed. BF16 costs nothing
  measurable (at most 0.00003 BPB when scoring). B0 beats MWMG by 0.023 at this size; MWMG learns no R0 recall in
  either stack.
- **Speed (4 threads, ms per training step):** B0 native BCIR 418, MIXER-EXT 418, PyTorch BF16 589, FP32 1,017.
  MWMG MIXER-EXT 521, PyTorch 2,089 to 2,458.
- **Ceiling:** measured peaks AMX BF16 12.9 TFLOP/s, AVX-512 FP32 0.90, FP64 0.45. Every stack runs at 3.4% of the AMX
  peak or less; the roofline floor is about 36 ms per step, 12x under native BCIR.
- **Where the time goes in BCIR:** the FP64 libm loss (26% of a native step; an AVX-512 version is 10x faster at
  4e-10 loss error), BF16 repacking of weights on every GEMM call (about 20%), unfused SwiGLU/norm passes (about 22%),
  attention at a tenth of oneDNN's speed (19%), and in MWMG the scalar FP64 MPK filter (23% of the step for 0.9% of
  the FLOPs; an AVX-512 version is 3.1x faster, bit-identical). In PyTorch: OpenMP spin between small ops (26% of a
  B0 step, 61% of an MWMG step) and the MPK Python time loop.
- **Registry ID schema:** filled for this host from the native run (396 resource IDs, 226 claims, 147 phases,
  StreamPack BSPK v4 46,216 bytes, kernel registry and AMX tile map) in `results/host_registry.json`.

## Contents

| Path | What |
|---|---|
| `results/host_registry.json` | Registry ID Schema (7 layers) filled for this host from the native run |
| `results/timing_summary.json` | Clean timing study: median step, tokens/s, achieved TFLOP/s, % of peak |
| `results/kernels.json` | Native BCIR job clock per kernel; sampled CPU time per code family for every stack |
| `results/flops.json`, `results/roofline.json` | Work model (FLOPs and bytes per operation) and the roofline floors |
| `results/insmix_base.json` | Static instruction mix of MIXER-EXT's hot functions |
| `results/onednn_kernels_B0_bf16.json` | PyTorch's oneDNN GEMM and attention kernels, achieved rate per shape |
| `results/parity/` | BCIR vs PyTorch loss, logits, gradients at init (FP32 and AMX policies) |
| `results/loss_bench_contended.json`, `results/mpk_bench_contended.json` | The two kernel rewrites vs BCIR's loops |
| `results/rescore.json`, `results/accuracy_tables.md` | Every model rescored with MIXER-EXT's FP32 evaluator (L1 dev/test BPB, also with BF16 GEMMs; R0 recall) and the tables |
| `results/*_clean.jsonl` | The two kernel rewrites re-run on the quiet machine (3 runs each) |
| `accuracy/` | Training logs and per-run records (curves, dev/test, speed); `accuracy/nomup/` holds the first PyTorch MWMG runs that lacked MIXER-EXT's learning-rate multiplier (not used in the tables) |
| `timing/` | Per-round timing records and the neighbour-probe log |
| `profiles/` | PyTorch operator profiles, symbolised samples, oneDNN kernel summaries, native job clock and plan |
| `host/` | Peak and memory-tier survey (CSV) |

Weights, raw traces and the 1.3M-line oneDNN log are not committed (about 2.5 GB); they can be regenerated with the
BCIR tools.
