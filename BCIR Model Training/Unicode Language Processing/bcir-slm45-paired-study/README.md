# Paired GQA, MPK/GQA and BCIR kernel selection

**26 December 2026 · CPU research run.** Four-layer GQA remains the
control. The four-head hybrid nearly halved batch-one decode time at
4K. It also lost about 0.28 bits per byte on a small technical document
test. Its 127-symbol copy score varied from 6.26% to 99.51%. The
eight-head hybrid saved the most cache space and performed poorly on
copying and recall. These results support a controlled retrieval test
before deeper training.

## Measured means over three paired seeds

| Arm | KV1 at 256 | KV4 at 256 | Copy at 256 | Held-out bits/byte ↓ | Training tokens/s | 4K state in KiB | 4K decode p50 in µs ↓ |
|---|---:|---:|---:|---:|---:|---:|---:|
| GQA4 | 71.00% | 13.17% | 99.27% | 4.887 | 11,262 | 4,096 | 1,239 |
| MPK4 | 70.33% | 14.42% | 58.93% | 5.167 | 10,229 | 2,082 | 623 |
| MPK8 | 38.67% | 7.75% | 6.89% | 5.167 | 8,778 | 1,060 | 884 |

The state column counts FP16 keys and values plus any FP32 slot means
and FP64 beliefs. The decode metric averages within-seed medians.
Training speed refers to recall. Each model saw 2,662,400 recall tokens.
The byte test retrained from scratch on 409,600 tokens per run and scored
32,768 disjoint held-out byte targets. Total exposure was 27,648,000
input tokens across 18 runs. All restart checks reproduced the next
update exactly. The UC-8b projection experiment is separate.

The growing copy task was near the 6.25% chance baseline for all arms
at 1,024. A fixed 127-symbol copy padded to 1,024 gave GQA 99.29%.
No arm returned a whole five-digit passkey correctly. The calibrated
selector chose the faster implementation on 68 of 87 held-out shapes
versus 33 for stock dispatch. GQA's 1,024 dense forward nevertheless
slowed from 118.31 to 131.00 ms. Keep stock dispatch.

## Files and verification

- `{seed}-{suffix}/` holds the R0 run for each seed 101, 202 or 303.
  Suffix 0 means GQA4, 4 means MPK4, and 8 means MPK8. `byte-` directories
  hold the independent byte runs. Each has `steps.csv`, `fit.json`,
  `eval.jsonl`, `fit.sha256` and evaluation weights in `final.bin`.
  The weights use the study engine's native ABI. They omit optimizer
  state. Use only trusted matching builds and regenerated inputs.
- [Summary](summary.json) includes every run, means and paired deltas
  in seed order. Minima and maxima describe observed differences.
  [Exposure](exposure.json) gives sequence and target counts and
  step-normalized task weights. [Corpus](corpus.json) pins the document
  pools and generated split hashes.
- [Inputs](inputs.json) records hardware, compiler, study, generator,
  dataset, source and binary pins. The host reported AMD EPYC 9V74,
  family 25, model 17, stepping 1, microcode 0x1000065, 2596.142 MHz,
  1,024 KB cache, 9 accessible logical CPUs and 10,206,448 KiB RAM.
  Linux 6.18.64, GCC 14.2.0, Python 3.12.16, NumPy 2.3.5.
  Training used two workers. Evaluation and shape calibration used one.
- [Shape measurements](costs.json) include coefficients, raw nanoseconds
  and disjoint held-out predictions. [Decisions](choices.h) is the
  compiled table. Forward `calls` pairs index the table and count calls.
  Cache traces report differences from the full causal forward.
- [Projection](l2/projection.json), [witness](l2/witness.json) and
  [distillation](l2/distillation.json) record the independent frozen
  head fit and all 32 UC-8b queries. Correct retrieval fell from 24/24
  on train to 1/8 on held-out characters.
- [SHA256SUMS](SHA256SUMS) covers all 99 payloads. Run the commands
  below in a copy of this directory. The companion BCIR PR provides
  the exact source revision under `training/tools/slm`. Its
  `paired/README.md` explains full regeneration using the engines from
  [#250](https://github.com/Mecca-Research/Modular-AI/pull/250) and
  [#257](https://github.com/Mecca-Research/Modular-AI/pull/257).
  Use `BCIR` for the path to the matching BCIR checkout.

```bash
set -eu
sha256sum -c --quiet SHA256SUMS
python3 "$BCIR/training/tools/slm/paired/report.py" .
sha256sum -c --quiet SHA256SUMS
```
