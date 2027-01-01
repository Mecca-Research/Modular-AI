# Intel CPU driver, Phase 1

[Full technical report](TECHNICAL_REPORT.md) · [Offline interactive viewer](viewer.html) · [Reproduce](REPRODUCE.md) · [Protocol](PROTOCOL.md) · [BCIR implementation](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/903)

Across 24 Unicode profiles the exact driver delivered 375.31 frozen
and 394.72 transfer questions per second in paired warm runs. These
are 2.780× and 2.802× the earlier indexed reader. Grouping live work
accounts for 88% and 90% of the new time savings. The CPU calibration
selected exact word VNNI with 16-row tiles. Byte quantization changed
the ordered top three for 53 of 1,728 development queries.

The [frozen replay](evaluation/regression.json) preserved 36,720
answers per reader. The full [corrected transfer replay](evaluation/transfer.json)
matched the previous trace. The text route scored 98.667% with
28% abstention, zero unsupported releases and 960 excess refusals.
The [4,800 updates](evaluation/memory.json) had zero losses or stale
acceptances. These are controlled English prompts with script-specific
keys. The 24 profiles do not constitute 24 independently trained models.

In separate [full L1 runs](train.csv), a measured change of two-worker
placement raised throughput from 2,260 to 3,750 tokens/s, 1.659×
before calibration or 1.502× charging one calibration per model.
All 12 placement pairs matched bit for bit on weights. For the WG11
normalization diagnostic see the [gradient records](gradients.csv).
This comparison uses a single Intel KVM guest. Deployment remains opt-in.

## Review the evidence

* [Service trials](evaluation/time.json), [throughput](times.csv),
  [paired intervals](ratios.csv), [by profile](profiles.csv) and
  [separately counted calls](operations.json).
* [Q15 timings](kernels.csv), [dispatch](evaluation/calibration.json),
  [two-worker service](evaluation/pool.json), [compiler follow-up](unroll.json)
  and [INT8, UTF-8, FMA and locality probes](probes.json).
* [Accuracy by arm](evaluation/panels.csv), [verified DER](evaluation/verified.der),
  [error counts](evaluation/diagnostics.csv) and [frozen reference](../bcir-semantic-generalization/README.md).
* [Training trajectories](training/), [seed-101 comparisons](history.csv),
  [15 checkpoint paths and byte commitments](weights.json),
  [new weights](../../checkpoints-2027-01/intel-phase1-2027-01-01/),
  [earlier PR and engine map](../bcir-semantic-generalization/CROSS_REFERENCE.md)
  and [study manifest](manifest.json).

The HTML file includes its own data. Download it and open it locally
to switch profiles, plans, kernels and training seeds.
