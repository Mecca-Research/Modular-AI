# MPK and the wedge on native BCIR: MWMG trained fully native (2026-12-27)

> **Hardware:** 4-vCPU Intel Xeon guest (CPUID family 6 model 207, reported "Xeon Processor @ 2.10GHz"), AVX-512 +
> AMX, 15 GiB RAM, KVM. Not the 2026-12-26 host (model 167); one MIXER-EXT run retrained here reproduces that host's
> result to every printed digit.
> **Upstream:** BCIR `docs/research/BCIR_NATIVE_HYBRID_2026-12-27.md` and `tools/models/bcir_vs_pytorch/` (draft PR 877).
> **Follows:** `bcir-vs-pytorch-ceiling-2026-12-26/`, whose results for seeds 101 to 303 are pooled here.

The 2026-12-26 study could train the research mix MWMG (MPK, wedge, MPK, GQA, MPK, wedge) only in MIXER-EXT, because
the fully native GEM/StreamPack path built only dense decoders, and its native B0 ended 0.053 test BPB behind
MIXER-EXT. This study fixes the native optimizer, ports the MPK slot mixer and the wedge head (with the October gate)
to the native path, and trains MWMG fully native against PyTorch BF16 and MIXER-EXT on 5 matched seeds.

## Summary

- **Accuracy (5M tokens, one scorer, same init and data order):** MWMG test BPB over 5 seeds is 2.2349 ± 0.0030
  native, 2.2339 ± 0.0060 PyTorch BF16 and 2.2355 ± 0.0040 MIXER-EXT. Native minus PyTorch per seed: +0.0046, -0.0004,
  +0.0031, -0.0062, +0.0040 (mean +0.0010 ± 0.0045, 95% interval -0.0045 to +0.0066). No measurable gap.
- **Native B0's gap was the optimizer:** native ran one learning rate and decayed every tensor; MIXER-EXT halves the
  rate on layer matrices and skips decay on norm gains and four MPK roles. With MIXER-EXT's parameter groups native B0
  reaches 2.2097 over 3 seeds (was 2.2654; MIXER-EXT 2.2124).
- **Parity at init (MWMG, batch 2 x 64):** FP32 loss difference 2.5e-8, gradients 2.6e-6 relative. BF16 AMX: loss
  -1.1e-6, gradients 0.048 globally, all from the MPK output norm gains' BF16 noise at init (every other tensor at most
  5e-3). Over 30 training steps native and MIXER-EXT stay within 2.4e-4 in loss; a fresh build of the final code
  reproduces those 30 native losses bit for bit.
- **Speed (4 threads, median of 3 rounds, ms per step):** MWMG native 401, MIXER-EXT 380, PyTorch BF16 2,101.
  B0 native 346, MIXER-EXT 301. The per-group update costs nothing measurable (344 ms without groups); re-measuring
  dispatch on the idle machine gives 343 ms.

## Contents

| Path | What |
|---|---|
| `results/hybrid_tables.md` | The report's accuracy tables (per seed, matched differences, host check) |
| `results/rescore_hybrid.json` | Every model trained here rescored with MIXER-EXT's FP32 evaluator (dev and test BPB per source) |
| `results/parity_mwmg.json` | Native vs MIXER-EXT loss and per-tensor gradients at init, FP32 and BF16 AMX contracts, with the pack's size |
| `results/follow_*.json` | Native vs MIXER-EXT losses over the first 30 steps: B0 with and without the groups, MWMG, and MWMG from a fresh build |
| `results/timing_hybrid_summary.json` | Clean timing: median step, spread, tokens per second (its percent-of-peak fields use the 2026-12-26 host's peaks) |
| `accuracy/` | Training logs and per-run records (curves, dev and test, speed, pack size, groups); native runs' execution plans; `ext/` MIXER-EXT records; `queue.log` |
| `timing/` | Per-round timing records and the neighbour-probe log |
| `b0_update_cost/` | Native B0 timed without parameter groups, and with dispatch re-measured on the idle machine |

Weights and StreamPacks are not committed (about 430 MB); `queue_hybrid.sh` and `timing_hybrid.sh` in the BCIR tools
regenerate them.
