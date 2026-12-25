# H2-A0 · Can more MLA layers recover associative recall?

**20 December 2026.** At roughly three quarters of a million parameters,
the 2:1 GDN-2 to NoPE-MLA configuration used **5.72× less decoder state**
than same-shape GQA, but achieved only **6.75% recall**. Across the three
seeds it always chose a single value per seed. Changing the ratio alone
did not recover recall under this budget. The deep, narrow GQA control
also struggled, so the next experiment separates width from depth.

![Recall versus state compression under both screening thresholds](recall.png)

[Training code](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/08055495d4efd9dc73abcc3c1f31cfe7ef258c73/training/tools/slm/h2_recall.py) ·
[H2 plan](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/08055495d4efd9dc73abcc3c1f31cfe7ef258c73/training/tools/slm/H2_NEXT.md) · [Per-seed data](by_seed.csv) ·
[Scores](summary.json) · [Hardware and source digests](engine.json) ·
[Checksums](SHA256SUMS)

## What reproduced

For four-layer B1 and H1, all six runs reproduced the
[archived #243 recall records](https://github.com/Mecca-Research/Modular-AI/blob/7eb944250eb344d4aa719adbce5783c6d4c08fef/BCIR%20Model%20Training/bcir-uc8b-slm-vs-opt-study/results/stage1_r0_runs.jsonl)
at their published four-decimal precision on all four tasks and the mean.
The separate two-layer Unicode transfer probe in that study had no MLA
layers in its H1 variants. This replay concerns the **four-layer recall
task only**. Neither feature learning nor character transfer is measured.
See [the prior comparison](https://github.com/Mecca-Research/Modular-AI/blob/6b07962ca3a506c38252ee43e1a5a8ea0fe2ff17/BCIR%20Model%20Training/bcir-uc8b-b1-slm1-study/CROSS_STUDY.md) for the language-model results.

| Depth × width | Mixer | Single key | Four pairs | Replacement | Multi-query | Mean ± seed SD | Constant runs |
|---|---|---:|---:|---:|---:|---:|---:|
| 4 × 128 | B1 GQA | 100.00% | 29.51% | 99.31% | 18.23% | 61.76% ± 0.57 | 0/3 |
| 4 × 128 | H1 3:1 | 6.94% | 5.21% | 4.86% | 7.90% | 6.23% ± 0.48 | 3/3 |
| 12 × 64 | B1 GQA | 37.15% | 18.75% | 27.78% | 8.68% | 23.09% ± 13.66 | 1/3 |
| 12 × 64 | 3:1 | 6.60% | 7.29% | 6.25% | 6.86% | 6.75% ± 0.68 | 3/3 |
| 12 × 64 | 2:1 | 6.60% | 7.29% | 6.25% | 6.86% | 6.75% ± 0.68 | 3/3 |
| 12 × 64 | 1:1 | 7.64% | 8.68% | 6.94% | 6.94% | 7.55% ± 1.19 | 1/3 |

Each run tests 96 episodes per task. The last task has four queries per
episode. The score averages task accuracies equally. There are 16 possible
values per query, so unconditioned uniform guessing among values yields
6.25%. “Constant” means a single predicted ID across all 672 queries.
On 3:1 and 2:1 at depth 12, those IDs were 83, 79 and 84 for seeds 101,
202 and 303 respectively. These models agree on all answers. We did
not infer equivalent internal states. B1's high four-layer mean depends
heavily on single-key and replacement probes.

## Why the state result needs a matched baseline

| Depth × width | Mixer | Trainable parameters | FF width | Mixer bytes | Plus history | B1 / model |
|---|---|---:|---:|---:|---:|---:|
| 4 × 128 | B1 GQA | 763,264 | 304 | 8,388,608 | 8,425,472 | 1.00× |
| 4 × 128 | H1 3:1 | 751,488 | 256 | 1,103,872 | 1,140,736 | 7.39× |
| 12 × 64 | B1 GQA | 731,456 | 224 | 12,582,912 | 12,619,776 | 1.00× |
| 12 × 64 | 3:1 | 742,076 | 208 | 1,655,808 | 1,692,672 | 7.46× |
| 12 × 64 | 2:1 | 739,576 | 208 | 2,170,880 | 2,207,744 | 5.72× |
| 12 × 64 | 1:1 | 734,576 | 208 | 3,201,024 | 3,237,888 | 3.90× |

At capacity 4,096, the mixer counts FP32 KV arrays for GQA, one compressed
latent per position for MLA, and the recurrent matrix and convolution ring
for GDN-2. The engine also allocates 36,864 bytes for two 32-bit histories
and an 8-bit anchor per position. Ratios include these arrays and exclude
weights, workspace, allocator overhead and pointers. They are distinct
from RSS. No 4K prompt was evaluated. Twelve layers allow complete cycles
of four, three and two. The narrower width keeps the overall parameter
count similar. Comparing the two depths mixes changes in width, feed-forward
capacity, heads and depth. Compare schedules within a shape.

## What ran

- [18 runs](schedule.json) with three paired seeds and six configurations.
  Each uses batch 8 × 48, 260 updates, 27-step warmup, peak LR 0.003,
  cosine decay, F16C block-scaled AdamW moments, weight decay 0.01 and
  global clip 1. The 256-way output is tied to the token embedding.
- The seed fixes the pseudorandom training and evaluation streams. Each
  configuration sees the same episodes per seed. Training masks only the
  queried values. Each run processes 99,840 positions with 3,640 supervised
  answers. Matching seeds across shapes does not imply identical weights.
- The CPU guest reported AMD EPYC 9V74, nine visible logical CPUs, 10,206,448
  KiB RAM, no visible GPUs, Debian 13 and Linux 6.18.64. Runs used two
  BCIR workers and GCC 14.2. The [engine receipt](engine.json) includes
  CPU flags, topology, compiler options, source and executable SHA-256.
- Forward, backward and update work totaled 160.47 seconds across 18 runs.
  This excludes generation, input hashing, evaluation and output writes.
  Timing is diagnostic. The earlier Xeon host and this EPYC guest do not
  provide a common speed baseline.
- [Preflight](preflight.json) uses the engine's small four-layer gradient
  and cached-decode fixtures for each period. An independent replay after
  adding the width option reproduced all 4,680 numerical update records
  apart from timings, 12,096 answers and 18 final weight arrays byte for
  byte. Each configuration records its actual schedule with `D` for GDN-2,
  `M` for MLA and `Q` for GQA. No zero-valued transfer placeholders enter
  this archive.

## Reproduction and next training step

Set `BCIR` to the [BCIR revision](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/tree/08055495d4efd9dc73abcc3c1f31cfe7ef258c73/training/tools/slm) checkout root and `PEER`
to the [#243 study directory](https://github.com/Mecca-Research/Modular-AI/tree/7eb944250eb344d4aa719adbce5783c6d4c08fef/BCIR%20Model%20Training/bcir-uc8b-slm-vs-opt-study) at
`7eb944250eb344d4aa719adbce5783c6d4c08fef`. Run these from this folder
on Linux with Python 3.12 and NumPy 2.3.5. The scorer re-creates
`summary.json` and the peer comparison re-creates `by_seed.csv` in place.

```bash
sha256sum --check --quiet SHA256SUMS
python3 "$BCIR/training/tools/slm/h2_recall.py" --stage ratio --out "$PWD"
python3 verify_recall.py "$PEER"
sha256sum --check --quiet SHA256SUMS
```

To train again, add `--peer "$PEER"` and choose a fresh `--out` directory
on an AVX2, FMA and F16C machine. Each seed folder holds a run receipt,
step log, every scored answer with its query position, and final weights
compressed as a single little-endian FP32 array in engine order. Preserve
the mixer sequence when reading the weights. There are no optimizer
buffers for resuming in these diagnostic exports. [plot_recall.py](plot_recall.py)
recreates the figure with Matplotlib.

**H2-A1 is planned.** [The 24-job schedule](calibration-plan.json) crosses
depths 4 and 12, widths 64 and 128 and both B1 and H1 at three seeds.
The new combinations are 4 × 64 and 12 × 128. Require the matched 12-layer
B1 control to reach 50% mean recall without any constant-answer seed
before choosing that shape for another ratio sweep. Keep 50M promotion
and hardware tuning deferred.
