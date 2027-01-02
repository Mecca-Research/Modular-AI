# Rounding between backward and AdamW
See the [follow-up](RECOVERY.md) for scaled binary16 and fixed-point error feedback.

This experiment asks what the completed data gradient loses when stored
at lower precision, whether the optimizer uses the changed values, and
whether a nonzero FP64 weight proposal can disappear when written to
FP32. The [protocol](PROTOCOL.md) specifies a single seed and a separate
positive control. No timing comparison includes this instrumentation.

## Scope

The five 120-step B0 runs use the same 6,450,432-parameter initialization
and 245,760 next-token targets each. The study changes one boundary after
the complete backward pass and before gradient clipping. All arms feed
FP32 storage into the actual CPU optimizer. The three reduced-precision
arms round then widen the values. Activations, matrix products, optimizer
state and final inference all retain their previous formats.

| Arm | Completed data gradient | Norm used for clipping |
|---|---|---|
| [fused](fused.json) | Unchanged FP32 | Original fused dW partials plus remaining tensors |
| [fp32](fp32.json) | Unchanged FP32 | Full sequential sum of squares in FP64 |
| [fp16](fp16.json) | IEEE binary16 round trip | Same full sum |
| [bf16](bf16.json) | bfloat16 round trip | Same full sum |
| [q8_8](q8_8.json) | Signed 16-bit integer at 1/256 spacing | Same full sum |

The fixed-point scale is a counterfactual. It has range −128 to
127.99609375. No earlier scale or production configuration is inferred.
The wide range of bfloat16 retains small gradients at the cost of
coarser spacing around ordinary nonzero values. Binary16 has more
fraction bits and a much higher minimum subnormal.

## Observed FP32 storage losses

The original fused run reproduced the Phase 3 checkpoint exactly.
Across 774,051,840 proposed nonzero parameter changes, **4,122** were
too small to move the FP32 weight at the final store, or 5.33 per
million. No nonzero FP64 moment candidate became zero in a moment
store. In a concrete example at step 51, coordinate 1,048,729 started
at 1.0055100917816162. Its FP64 candidate was 1.0055100328699744.
The next lower FP32 value was 1.0055099725723267. The proposed
change was about 0.494 of that spacing, so the stored weight stayed
put. This is the largest such discarded absolute change observed on
the fused trajectory. It does not imply the entire gradient was lost.

The sequential FP32 control had 4,019 lost stores. No input component
changed at the conversion boundary in either control. Changing only the
order of the FP64 norm sum nevertheless gave a different trajectory.
At step one the fused norm was 3.953322570558816 and the sequential norm
was 3.9533225705592927. Both triggered clipping. The weight digests first
differed after step two. The raw gradients and losses first differed at
step four. The fused and sequential BCIR cross-entropies were 6.99779
and 6.99790, with top-1 accuracy of 3.210% and 3.204%. This is why the
narrower formats use a full-sum FP32 control.

A separate fresh model on the first batch used an intentionally tiny
learning rate of 10⁻¹⁰ as a positive control. The diagnostic detected
6,044,043 lost changes among 6,450,432 weight proposals on that step
alone. The registered learning-rate schedule never used this stress rate.

## Gradient storage tradeoffs

| Projection | Nonzeros rounded to zero | Relative L2 error | Clipped steps | Lost weight changes |
|---|---:|---:|---:|---:|
| FP32, full norm | 0 | 0 | 15 | 4,019 |
| Binary16 | 8,519,419 (1.2601%) | 0.0209% | 14 | 4,189 |
| Bfloat16 | 0 | 0.1663% | 15 | 4,207 |
| Q8.8 | 671,023,458 (99.2469%) | 25.3537% | 26 | 125,346 |

No gradient was nonfinite or saturated. Each projection operated on
roughly 676.1 million nonzero components over 120 steps. Binary16 left
488,757,098 nonzero subnormal results. A flush-to-zero conversion would
need its own trial. Bfloat16 kept the small nonzeros but moved most
other values, giving a larger aggregate conversion error than binary16.
This distinction matters because counting zeros alone cannot measure
the quality of a gradient approximation.

A projection to zero removes that component's new contribution to
the first and second moments for this step. Prior moments still decay
and the weight can move from momentum or weight decay. Q8.8 had
768,484,151 stored weight changes at coordinates with a zero incoming
gradient. Counting changed weights would miss the extent to which
fresh learning signals disappeared. Because changed gradients can
also affect clipping, subsequent parameters, activations and gradients
may differ throughout the model.

| Projection | BCIR CE | BCIR top-1 | GPT CE | GPT top-1 | Script top-1 / 3,038 | Script CE |
|---|---:|---:|---:|---:|---:|---:|
| FP32, full norm | 6.99790 | 3.204% | 6.84454 | 3.769% | 3 | 9.93863 |
| Binary16 | 7.04241 | 2.460% | 6.87856 | 3.482% | 4 | 10.08332 |
| Bfloat16 | 7.03799 | 2.704% | 6.87779 | 3.455% | 9 | 10.06687 |
| Q8.8 | 7.50147 | 1.154% | 7.46992 | 1.535% | 0 | 9.13073 |

All three narrowed trajectories diverged from the FP32 weight vector on
step one. All scored worse on both BCIR and GPT held-out cross-entropy.
In the much smaller script probe, Q8.8 produced lower cross-entropy but
zero top-1 successes. Assigning more probability to the observed token
does not imply ranking it first. These mixed outcomes and a single seed
do not establish a universal ordering of formats.

## Numerical checks

[The driver](run.py) verifies the Phase 3 GCC binary, CPU placement and
batch commitment. It loads the Phase 2 read-only observer against the
same model definition. Calling `phase2_gradient` leaves the cached norm
intact. To use the full sum, the driver explicitly asks for the mutable
gradient view and checks pointer equality and invalidation of
`dw_sq_valid`. The optimizer's reported norm must exactly equal the
separate sequential FP64 calculation in those four arms. The fused arm
must exactly reproduce all Phase 3 losses, norms and checkpoint bytes.

[The probe](audit.c) uses F16C conversions, nearest-even bfloat16 bit
rounding and nearest-even integer rounding. It verifies the caller's
rounding mode, gradual underflow and disabled flush-to-zero. Inputs
outside the target interval saturate with a count. A nonfinite input or
output aborts the training run. [The edge record](edges.json) includes
hexadecimal input and output pairs, both signs, tie cases, small values,
out-of-range values and nonfinite detection. The portable checker
independently uses Python's IEEE binary16 packing and exact power-of-two
spacing for bfloat16 and fixed point.

Before each optimizer step the probe copies the FP32 weights and both
FP32 moment vectors. It independently replays the AVX2 AdamW equations
with scalar FP64 operations, explicit fused multiply-adds, the observed
norm, per-tensor learning rate and decay. It checks every stored weight
and both stored moments for numerical equality. A loss at the final
weight store means that the FP64 candidate differed from the previous
FP32 value but rounded back to it. Signed zeros compare equal. For
steps with such losses, `example` records the coordinate, input gradient,
old weight, FP64 candidate and adjacent FP32 value in the direction of
the proposed change for the largest discarded absolute motion.

The comparison measures rounding at the storage boundary. Earlier
losses in backward or in the FP64 calculation itself require different
instrumentation. The scalar check preserves the native operation order.
On this target, scalar and vector floating point may both use the same
physical execution resources. There is no x87 speed claim.

## Reading the archive

[The summary](summary.csv) counts parameter-step pairs. Each coordinate
can contribute once per update. `zero_before` counts values already zero
before conversion. `zeroed` counts only nonzero-to-zero changes.
`below_min` counts nonzero magnitudes below the smallest nonzero spacing.
Some of these round up. `subnormal_after` counts surviving subnormal
outputs. The aggregate relative error is the square root of summed
squared conversion errors divided by summed squared input magnitudes,
with the ratio taken inside the square root. The original gradients of
the different arms may diverge after the first update.

`moved_zero_g` counts actual changes despite a zero incoming gradient.
Momentum and weight decay can move these weights. `still_live_g` counts
unchanged weights with a nonzero gradient. The separate `lost_update`
requires the FP64 candidate comparison. A zero gradient, an unchanged
weight and a discarded update are different events.

All held-out scores use the common [Phase 4 evaluator](../train4.py).
The 24 prompts contain 3,038 next-token targets across scripts. This
small diagnostic is separate from the database comprehension tests.
The reported cross-entropies use natural logarithms. Single-seed
differences cannot establish a general accuracy advantage.

## Repeatability

[check_repeat.py](check_repeat.py) launches a fresh Python process and
new model instances for the recomputed-norm FP32 and plain Q8.8 arms.
It writes into a newly created directory, compares the complete trace,
diagnostic edge record and checkpoint bytes, then records the paired
sizes and hashes in [repeat.json](repeat.json). The portable audit
anchors that receipt to the archived first-run data and source hashes.
The other arms have component checks without a second complete pass.
Both independent 120-step repeats passed. Each primary trace and its
repeat matched byte-for-byte, including the per-step raw gradient and
stored-weight digests, losses, conversion and update counters, final
panel scores and all 24 script outputs. Each 25,802,104-byte checkpoint
also matched. The run that removed 99.2469% of nonzero gradients still
reproduced exactly. Deterministic execution alone cannot validate
the numerical approximation.

## Replay

From BCIR, with adjacent historical studies present, check the stored
records without the Intel SDK or NumPy.

~~~sh
python -B -S "$F/rounding/check.py"
python -B -S "$F/rounding/check_repeat.py"
~~~

For a full replay use the [Phase 4 environment](../REPRODUCE.md),
including the compiled Phase 3 GCC control under `$M` and the historical
data under `$L`. Run in a disposable study checkout. Use a separate
scratch directory for the observer libraries and checkpoints. Provide
the earlier Phase 4 `training/phase3-101.json` for the offline checks.
The smoke mode covers all formats on one update and the independent
positive control without writing study results.

~~~sh
python -B "$F/rounding/run.py" "$L" "$M" "$WORK/rounding" --smoke
python -B "$F/rounding/run.py" "$L" "$M" "$WORK/rounding"
python -B -S "$F/rounding/check.py" --write
python -B "$F/rounding/check_repeat.py" --run "$L" "$M" "$WORK/rounding"
~~~
