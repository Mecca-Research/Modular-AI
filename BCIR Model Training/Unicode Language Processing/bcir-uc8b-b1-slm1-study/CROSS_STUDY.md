# What the two UC-8b experiments tell us about SLM-2

**Post-run analysis, 20 December 2026.** The [original B1 run](https://github.com/Mecca-Research/Modular-AI/tree/b76c2416539ff1a946d6d0d0d426058a67298798/BCIR%20Model%20Training/bcir-uc8b-b1-slm1-study)
was frozen before this comparison. The other experiment is the
[six-arm archive in Modular-AI #243](https://github.com/Mecca-Research/Modular-AI/tree/7eb944250eb344d4aa719adbce5783c6d4c08fef/BCIR%20Model%20Training/bcir-uc8b-slm-vs-opt-study)
and its [BCIR #852 report](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/f754b7fe8821293026ab26ce4e46e64863ee7f60/docs/research/BCIR_UC8B_SLM_VS_OPT_COMPARATIVE_REPORT_2026-12-20.md).
This analysis uses their recorded metrics. It does not rerun the other
models or alter any training result or decision threshold.

## The finding that survives both designs

On every paired seed, real UC-8b records improved bits per byte (BPB)
over each study's shuffled control. The effect was small in the fixed
input experiment. It was larger in the other study, which also trained
on Unicode structure. Treat this as evidence to test the mechanism further.
The studies measure different tasks and do not establish a shared accuracy
or throughput advantage.

| Real minus shuffled BPB, lower is better | Seed 101 | Seed 202 | Seed 303 | Mean |
|---|---:|---:|---:|---:|
| B1 fixed inputs, primary holdout | −0.02591 | −0.01670 | −0.01545 | −0.01935 |
| #243 R1, general | −0.06623 | −0.03765 | −0.04091 | −0.04826 |
| #243 R1, technical | −0.12177 | −0.07414 | −0.04246 | −0.07946 |
| #243 R1, Unicode-rich | −0.10511 | −0.08683 | −0.08608 | −0.09267 |
| #243 R1, diacritic | −0.17383 | −0.19806 | −0.13495 | −0.16895 |
| #243 R1, homoglyph | −0.18978 | −0.17952 | −0.14606 | −0.17179 |

The five R1 rows share trained models. Perturbation sets draw on the same
underlying validation documents. They are correlated observations. The same
numbers in the seed column do not pair one study's examples with the other's.

### How the comparisons differ

| Factor | Fixed-input B1, #244 | Six-arm study, #243 R1 |
|---|---|---|
| Common inputs | UC-8b generation `g-10d1b427d12456d1` and pinned character records | Same generation and record digests |
| Training texts | BCIR documents only, unsupported paragraphs excluded | GPT Data and technical documents, separate Unicode-rich and perturbation sets |
| Budget | 163,840 targets, 383,514 to 384,623 actual scored UTF-8 training bytes | 157,696 targets for UC and 163,840 for raw BPE, approximately 534 KB using corpus-average bytes per token |
| Tokenizer | One scalar-aligned vocabulary for all three arms | Raw and scalar-aware tokenizers with byte fallback. Real/shuffled pair shares a tokenizer |
| Real versus shuffled | Fixed 192-component input offset, frequency-binned permutation, 4,820,672 weights | 5,376,324 weights including 113,284 UC parameters, learned features, structured attention, composition and auxiliary losses, global permutation |
| Optimizer and selection | FP32 moments, fixed peak LR 0.002 | F16C block optimizer, LR selected on general validation, 0.002 for both real and shuffled |
| CPU and decode | EPYC guest, two workers, FP32, three seeds and a balanced repeat | Two-core Haswell-EP Xeon, two workers, F16C median of five on seed 101 |

In [the other engine](https://github.com/Mecca-Research/Modular-AI/tree/7eb944250eb344d4aa719adbce5783c6d4c08fef/BCIR%20Model%20Training/bcir-uc8b-slm-vs-opt-study/src/bcir_uc_slm_engine.c),
the same lookup table supplies input features and auxiliary targets for
category, word boundary and collation. Shuffling also disables live fallback
resolution. Its R1 difference measures the combined change. Our fixed table
changes only the input and never supplies an auxiliary label. A clean follow-up
would hold the true auxiliary labels and fallback rule fixed while shuffling
only inputs, then toggle auxiliary loss separately.

## Which baseline should move forward?

- **Accuracy and recall.** In #243's smaller R0 probe, B1 and the scalar
  no-feature control averaged 61.8% associative recall, SLM-UC 56.2%
  and HYBRID-H1-UC about 6.5%. On a different four-class character-property
  probe SLM-UC reached 52.1% versus 28.3% for B1. That result can coexist
  with zero non-ASCII next-token hits in #244. A property label is a much
  smaller prediction space. Keep both probes and a held-out language test.
- **Training and state.** Within #243 R1, HYBRID-H1-UC averaged roughly
  4,596 estimated training bytes/s and 3.16 MiB of 4K state versus 3,558
  bytes/s and 24.00 MiB for SLM-UC. Technical BPB was nearly identical
  (3.39702 and 3.39699). Retain the hybrid as a candidate for constrained
  state and compare its recall before deploying it as the default.
- **Short decode.** The [R1 timing records](https://github.com/Mecca-Research/Modular-AI/tree/7eb944250eb344d4aa719adbce5783c6d4c08fef/BCIR%20Model%20Training/bcir-uc8b-slm-vs-opt-study/results/stage2_r1_matched_bytes.json)
  put SLM-V2-NoFeat at 1,438.99 tokens/s, SLM-UC at 1,425.08,
  SLM-UC-Shuf at 1,424.33 and OPT-B1 at 1,372.98. SLM-UC beat OPT-B1,
  while the no-feature control had the highest median across all six.
  The small gap to the no-feature control is within the observed trial
  spread. Our own 18.35% initial gap narrowed to 2.50% on replay. A common
  host, precision, prompts and timed loop are needed for a speed ranking.
- **Long context.** The [R2 runner](https://github.com/Mecca-Research/Modular-AI/tree/7eb944250eb344d4aa719adbce5783c6d4c08fef/BCIR%20Model%20Training/bcir-uc8b-slm-vs-opt-study/src/stage3_r2_scaleup_confirm.py)
  enabled extrapolation on seed 101 only. Four-times-context BPB was
  2.78818 for HYBRID-H1-UC, 2.79608 for SLM-UC and 2.84195 for OPT-H1.
  Seed 202's zeros mark skipped measurements. Replicate the context result
  before using that narrow lead to select a mixer or learning rate.

## Next experiment in roadmap order

1. **SLM-2.** Freeze one B1 checkpoint and a document manifest. Bind
   the permitted source mask, generation, address space, bounds, fanout
   and engine before pricing. Include stale, revoked, out-of-bounds
   and cheap-but-illegal requests. No rejected request should read data.
   Capture request, decision, reason, bytes and cost components.
2. **SLM-3 through SLM-5.** Check exact results against exhaustive lookup.
   Reuse the same authorized candidates and query trace for no lookup,
   real and shuffled results. Score retrieval recall separately from
   next-token top-1, BPB, latency, memory and source violations. Compare
   B1 with the low-state hybrid once the retrieval controls are fixed.
3. **SLM-6 and SLM-7.** Count valid strings and correct answers separately.
   Cross input features with auxiliary supervision, keep fallback policy
   constant, and test staged alignment against joint training with held-out
   selection. Expand supported scripts and training exposure before claiming
   multilingual progress. Preserve a fresh final test and multiple shuffles.

## Reproduce the comparison

[compare_studies.py](compare_studies.py) checks the pinned peer manifest
and all 30 files, matches 42 raw JSONL records to the corresponding run
records, verifies both UC digests and the R1 pair settings, counts actual
target bytes here, and recalculates the tables in [cross_study.json](cross_study.json).
It requires Python and NumPy, reads the two local archives and needs no
model executables. Set `PEER` to the directory containing `MANIFEST.json`
at Modular-AI revision `7eb944250eb344d4aa719adbce5783c6d4c08fef`.

```bash
python3 compare_studies.py "$PEER" > /tmp/bcir_uc8b_comparison.json
cmp cross_study.json /tmp/bcir_uc8b_comparison.json
```
