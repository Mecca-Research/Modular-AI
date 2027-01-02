# Intel CPU driver optimization · Phase 2

[Technical report](TECHNICAL_REPORT.md) · [Interactive viewer](viewer.html) · [Reproduction](REPRODUCE.md) · [Protocol](PROTOCOL.md) · [Checkpoints](weights.json)

[BCIR #904](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/904)
holds the opt-in implementation. This release holds the measurements,
trajectories and references to the weights. It extends [Phase 1](../bcir-intel-phase1/README.md)
without modifying its frozen files. Download the viewer to use the
offline profile and seed selectors.

| Comparison | Result on one Intel Xeon Platinum 8573C guest |
| --- | --- |
| Warm evidence service | 4.018× frozen and 4.028× transfer throughput, faster on every profile. Both arms kept the exact Q15 word-VNNI route. |
| Frozen outcomes | Identical traces for 36,720 prior and 72,000 transfer items. No forgotten updates or successful stale-evidence probes. |
| Temporal extension | All 960 known avoidable refusals repaired. Fresh controls improved from 41.667% to 91.667%. The unseen idiom accounted for all 4,800 remaining false refusals. |
| Historical datelines | 3,072 constructed questions, 100% with the adapter. The dateline authors differ. The questions are synthetic. |
| Two-worker projection | QKV 1.96×, FFN 1.76–1.86×, exact B0 training 1.070×. Identical checkpoint. The step p99 increased in this pair. |
| Separate [Haswell v4 check](peer) | On the #905 runtime, Phase 2 improved B0 from 4,012.9 to 4,290.5 tokens/s (+6.92%). Exact within v4. The v4 control differs from v3 at step one. |
| Nonlinear ablation | Faster forward approximation, worse bits per byte on all three B0 panels. Keep it experimental. |
| WG11 | Six 240-step runs starting from matched common tensors. Unscaled wedge won all three seed pairs on development and both tests. |
| Single-token contrast | Duplicate prefixes increased normalized gradient norms by roughly 770–1,794× at step 17. All unscaled changes were under 5%. |
| Rounding diagnostic | For the isolated duplicate, the FP32 multiply-add residual matched every one of 33,792 entries. Combining identical input rows first recovered the FP64 weight gradient to within 0.001% on the tested tensors. |
| Native execution | Reusing the lowered program won at 2 × 16. Two workers with fresh lowering won selection at 2 × 64. The ABI 6 pilot was tested on its own branch. |

## Evidence map

* [Warm profile measurements](profiles.csv), [paired ratios](evaluation/ratios.csv), [raw trials](evaluation/time.json), [control operations](evaluation/operations.json), [source-count experiment](fanout.json).
* [Frozen regression](evaluation/regression.json), [transfer ledger](evaluation/verified.der), [update checks](evaluation/memory.json), [temporal protocol](temporal-protocol.md), [replay instructions](temporal-replay.md), [paired outcomes](temporal-counts.csv).
* [Projection calibration](projections.json), [B0 trajectories](trajectory), [WG11 runs](wg11), [exploratory diagnostics](posthoc), [fixed-state contrast](PREFIX.md), [six replay records](prefix), [adjoint decomposition](reduction) and [reduction code](reduction.py).
* [HAM and StreamPack design](HAM.md), [raw samples](ham_samples.csv), [mainline native cases](ham_native_main.json), [pilot cases](ham_native_877.json), [Q15 interference](interference.json).
* [Intel driver register](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/a219d5891e28044dad4c4f8190e7e760a38c03ee/database/tools/intel_driver/phase2/history.py), [archive audit](check.py) and [commitments](manifest.json).

Times apply only to the recorded host, shapes, compiler and controls.
The profile gives no promise of hardware cache residency. Store new
measurements in a separate study. The CPU-independent audit validates
the archived data and selection rules without imposing speed thresholds
on shared runners.
