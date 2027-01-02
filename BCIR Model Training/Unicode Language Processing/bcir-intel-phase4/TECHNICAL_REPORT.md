# Intel CPU Phase 4 technical report

**Decision.** Retain the Phase 3 route. The strongest portable training result is the algebraic correction for WG11. On B0, the new vocabulary schedule saves real time in one stage, but the held-out training runs give no evidence for a faster default. OpenVINO has the lowest median batch-eight latency on this host. A compact stored model and a cheap executable graph remain separate engineering goals.

[Measurements by run](training.csv) · [24 profiles](profiles.csv) · [Inference](inference.csv) · [Stage timings](stages.csv) · [Reproduction](REPRODUCE.md) · [Weights](weights.json)

## What was compared

The primary measurement is on the same two-worker Linux Xeon Platinum 8573C guest as Phase 3. CPUID reports GenuineIntel family 6, model 207, stepping 2. Threads use logical CPUs 0 and 2 in different advertised L2 groups under a two-CPU quota. AVX2, FMA and AVX-512 are visible. Logical cache topology and static assembly are observations. No claim relies on cache pinning, measured miss rates or effective FMA port occupancy. The primary guest lacks usable hardware event counters.

The [frozen protocol](PROTOCOL.md) fixes B0 GQA at 6,450,432 parameters, untied input and output matrices, six blocks, width 256, FFN 688 and vocabulary 4,096. Each of six implementations trains from initialization for 120 updates of 8 × 256 positions at each of three seeds. That gives 245,760 targets per trajectory and 737,280 per arm. Wall time includes loss, backward propagation, norm, clipping, AdamW and repacking. Setup, evaluation and saving are separate. All 24 scripts share the network. Separate balanced adaptation visits every profile five times. The same windows across arms and repeated timing passes are paired observations.

The study uses GCC 14.2 and Intel ICX 2026.3.1. The Intel kit and installation procedure are inherited from [Phase 3](../bcir-intel-phase3/REPRODUCE.md). Each [vendor training adapter](VENDOR.md) substitutes the 43 dense forward, 43 input-gradient and 43 weight-gradient products in each step. Attention, loss, normalization, clipping and optimizer remain common. oneDNN uses persistent primitives. Packed oneMKL repacks changing weights for forward and dX, while regular SGEMM delegates packing to the library. OpenVINO runs the full inference graph. It supplies no training optimizer here.

## Whole-model B0 results

The test panel has 16,384 BCIR and 32,768 GPT-text targets per seed. Metrics below weight those two sets by position count, then average the three seeds. Accuracy is next-token top-1. CE is mean cross-entropy in nats. All use the same evaluator after training. The separate script-prompt fields in [training.csv](training.csv) have only 3,038 targets per seed.

| Arm | Tokens/s by seed 101, 202, 303 | Pooled tokens/s | vs Phase 3 | Test top-1 | CE |
|---|---|---:|---:|---:|---:|
| Phase 3 GCC | 5,565 / 5,524 / 5,649 | 5,579.05 | 1.000× | 3.9551% | 6.84766 |
| Phase 4 GCC | 5,152 / 5,700 / 5,839 | 5,547.11 | 0.994× | 3.9551% | 6.84766 |
| Phase 4 ICX | 5,664 / 5,454 / 5,632 | 5,581.65 | 1.0005× | 3.9551% | 6.84766 |
| oneDNN | 6,031 / 5,862 / 5,969 | 5,953.43 | 1.067× | 3.9368% | 6.85506 |
| oneMKL packed | 5,855 / 5,718 / 6,086 | 5,882.68 | 1.054× | 3.9063% | 6.84663 |
| oneMKL SGEMM | 5,925 / 6,178 / 6,170 | 6,088.79 | 1.091× | 3.8942% | 6.84709 |

Both experimental native builds reproduced all 360 losses and pre-clip norms per build and every final checkpoint byte. Vendor products changed the reduction order and trajectories. Small movement of average CE in either direction with three seeds cannot establish better generalization. The SGEMM result is useful for planning training with mutable weights. It saved about 3.5% against explicit oneMKL packing in throughput terms. The cause cannot be isolated to packing alone. The guest also reported less CPU throttling on that arm. The aggregate timing and per-seed numbers allow that uncertainty to be inspected.

### Where the time went

The tuner limits simultaneous vector temporaries, stages contiguous slices of the transposed left operand and pads the row pitch to an odd count of cache lines. At K 448 with 12 rows this changes 21,504 bytes to 22,272 bytes per worker. A simple modulo-64 model spreads successive starts over 64 sets instead of 16. The model predicts a mapping. Actual cache hits require measurement. Padding is never consumed in the arithmetic.

[Development calibration](calibration.json) used a warm-up and nine randomized paired blocks. ICX chose one K iteration and padded panels at tier 3. Its median step fell from 464.303 to 360.205 ms, a 1.289× gain over the old ICX build in nine of nine blocks. Static ZMM stack references fell from 718 to 183 and instructions from 3,336 to 1,845 in the inspected code. Stack references can include arrays. The GCC two-iteration candidate improved from 354.892 to 348.204 ms in eight of nine blocks, below the required 3% reduction. It was tested as a challenger. The selector retained GCC's prior schedule. The ICX comparison is to a slower compiler-specific baseline.

| Mean ms per full step | Phase 3 | Phase 4 GCC | Phase 4 ICX |
|---|---:|---:|---:|
| Block dW | 93.86 | 93.56 | 96.77 |
| Block dX | 56.16 | 59.66 | 58.13 |
| Prepack | 4.20 | 4.34 | 4.25 |
| Residual products | 20.97 | 21.67 | 21.44 |
| Vocabulary forward | 15.78 | 16.37 | 16.43 |
| Vocabulary dW | 27.71 | 19.49 | 21.77 |
| Vocabulary dX | 12.85 | 13.62 | 13.02 |
| Optimizer | 6.32 | 6.57 | 6.27 |
| Other elapsed work | 129.24 | 133.92 | 128.85 |
| Total | 367.09 | 369.20 | 366.92 |

GCC saved 8.22 ms or 29.7% on vocabulary dW. Block dX cost 3.50 ms more, and time outside these measured calls rose 4.68 ms. The remaining small regressions explain the net 2.11 ms increase. The residual time bucket includes uninstrumented operations and scheduling delays. Phase 3 AdamW at 6.32 ms was only 1.72% of the step. Even eliminating it entirely would give about 1.018× at fixed costs elsewhere.

### Optimizer scheduling

The [independent optimizer test](adam/step.py) intercepts all 120 real seed-101 updates. It snapshots the weights, FP32 moments and step metadata before each update. It restores the same state before timing each of three schedules and balances ordinal position over 40 three-step blocks. The reference submits work per tensor. Both challengers submit a single group of independent 4,096-coordinate tasks. The first retains the four-lane AVX2 FP64 arithmetic. The second uses eight AVX-512 FP64 lanes with the original fallback for incomplete chunks. The experiment preserves tensor-specific learning rates and decay, norm order, clipping and bias correction. Snapshot work is outside the timers.

| Schedule | Median optimizer ms | Median paired block speed ratio | Blocks faster |
|---|---:|---:|---:|
| Per tensor, four lanes | 5.9178 | 1.0000× | Reference |
| Grouped, four lanes | 5.6825 | 1.0663× | 35/40 |
| Grouped, eight lanes | 5.7433 | 1.0333× | 29/40 |

All 240 alternate state comparisons were byte-exact for weights and both moments. Metadata, every loss and norm and the final checkpoint matched. [Raw timing records](adam/matched.json) support regrouping work before widening SIMD for this shape. The difference of medians for the best candidate is only 0.2353 ms, about 0.064% of a 367 ms full step. Cache state after restoration differs from ordinary training. This is a study-only optimizer candidate with no claim of an end-to-end speedup.

## Fixed-weight inference and graph execution

The primary [latency sweep](inference.csv) uses one common seed-101 checkpoint. Each arm and batch ran three repetitions across 24 script windows plus 320 corpus windows. One score per window prevents counting repeated calls as new examples. Each window contains 256 input positions. Reported medians are milliseconds per group with an owned output, including the copy out of an OpenVINO request. These are teacher-forced full-sequence passes. Cached autoregressive decode has a different cost model.

| Arm | Corpus B1 | B2 | B4 | B8 | Profiles B1 | Profiles B8 |
|---|---:|---:|---:|---:|---:|---:|
| Phase 3 | 12.81 | 25.42 | 51.28 | 112.51 | 12.66 | 118.17 |
| Phase 4 GCC | 13.40 | 25.49 | 51.78 | 111.50 | 13.18 | 112.93 |
| Phase 4 ICX | 13.05 | 25.77 | 52.62 | 110.41 | 13.26 | 111.83 |
| oneDNN | 16.42 | 29.32 | 56.72 | 111.76 | 16.22 | 109.32 |
| oneMKL packed | 17.29 | 28.24 | 54.30 | 108.44 | 17.83 | 108.09 |
| oneMKL SGEMM | 17.80 | 30.00 | 56.16 | 111.80 | 17.89 | 110.13 |
| OpenVINO | 12.83 | 24.43 | 47.78 | 98.10 | 12.84 | 102.09 |

OpenVINO had 11.1% lower median latency than Phase 4 ICX at B8. Borrowing its output further reduced the median to 92.08 ms, with a request lifetime constraint. At B1 the Phase 3 and OpenVINO medians differed by only 0.02 ms. The B8 p95 values were 134.21 ms for ICX and 138.04 ms for OpenVINO, and GCC had a 228.75 ms tail. Report [startup](startup.csv) separately. For example at B1 OpenVINO recorded 255.26 ms setup and 30.69 ms first owned call versus 170.00 and 19.66 ms for Phase 3. Small shifts in the native inference timings do not measure a gain from a training-only dW schedule.

All arms got 2,707 of 81,920 corpus targets correct. oneDNN and OpenVINO each changed one argmax relative to the reference despite that identical count. Both native candidates matched the native logits exactly. Agreement with another numerical implementation and accuracy against the target are distinct measurements.

### What graph rewriting buys

The [graph study](GRAPH_EXECUTION.md) follows the OpenVINO CPU sequence from graph normalization through layout, implementation choice, reorders, memory assignment, constant execution and request reuse. The supplemental panel contains the 24 prompts and 24 text windows. It is smaller than the primary panel. Expanded FP32 attention started at 517 source nodes and finished at 378 runtime nodes with 159 executed. The explicit SDPA form began at 486, finished at 390 and executed 165. Expanded versus SDPA text medians were 12.78 vs 13.45 ms at B1 and 96.54 vs 99.01 ms at B8. Fewer source nodes did not predict lower latency. No speedup follows from naming a fused operation alone.

Use typed e-graph regions to preserve shapes, layout, accumulation order, numeric domain and side effects. Extract alternatives under a target error and memory budget. Price boundary copies, packing, reorder lifetimes, register pressure and reuse horizons in GEM+. Keep executable descriptors and checked StreamPack lifetimes across compatible calls. Invalidate packed constants on each weight generation. The delivered work covers boundary planning, placement, experiments and checks. It does not implement an entire OpenVINO-equivalent graph compiler or a fused attention-training kernel.

### Separating stored precision from execution precision

The [NC-3 experiment](GRAPH_PROTOCOL.md) priced 95 local plans. It keeps sensitive projections and normalization in FP32. The compact candidates reconstruct FP32 weights before execution. The byte counts below are payload sizes. They exclude resident decoded buffers, executable code and workspace. The change counts compare with a NumPy FP64 graph on 6,144 text targets.

| Storage budget | Bytes | Reduction | Top-1 changes | BCIR B1 ms | OpenVINO expanded B1 ms |
|---|---:|---:|---:|---:|---:|
| FP32 | 25,801,728 | 0% | 0 | 13.18 | 12.78 |
| 1/2,048 | 20,411,392 | 20.9% | 4 | 13.58 | 20.93 |
| 1/512 | 17,904,640 | 30.6% | 4 | 13.38 | 22.64 |
| 1/192 | 17,663,920 | 31.5% | 5 | 12.79 | 12.63 |
| 1/64 | 13,971,520 | 45.9% | 62 | 12.99 | 12.75 |

These [separate sweeps](crossover.csv) were sensitive to host contention, especially at B8. Use the matched full-panel sweep for throughput. The compact 1/192 image warrants deployment testing if five changed decisions on this sample are acceptable. A zero-drift requirement retains FP32. At 1/64 the number of changed decisions grew more than twelvefold even though mean CE barely moved.

The [434 isolated checks](contracts.csv) cover 31 projections per plan and engine combination, four positions per profile and 1,480,704 scalar outputs per combination. BCIR and OpenVINO FP32 satisfied all 31 execution bounds on each of six decoded images. For the original image the largest absolute execution deviation was about 5.28 × 10⁻⁶. Storage error reached 0.02114 for 1/192 even as FP32 execution error stayed below 0.000005. The FP16 and BF16 OpenVINO hints met the stricter FP32 criterion on 11/31 and 0/31 respectively. This tests suitability for the FP32 contract. It makes no assertion of a vendor precision violation. No isolated new zero appeared on this sample. Training has separate precision hazards.

## Which weak signals survived?

The [arithmetic study](arithmetic/README.md) captured operands from the actual seed-101 trajectory at updates 1, 20, 60 and 120. An exact integer reference prices 456 dots and 577,920 products. The historical blocked FMA schedule was reproduced in software and on four kernel tiers. No sampled nonzero result was silently erased by native FP32 or OpenVINO. One severe cancellation in a layer-zero key projection had an exact sum of −4.2353 × 10⁻⁸. An ordinary bound of ±1.05 × 10⁻⁷ could not establish its sign. Accounting for the K-block accumulation depth tightened the bound to ±2.33 × 10⁻⁸. The observed error was 1.39 × 10⁻¹¹. This is an example of a verifiable reason to retain an efficient schedule.

| Arithmetic on captured vectors | Correctly rounded FP32 stores / 456 | Mean absolute error | Median ns/dot |
|---|---:|---:|---:|
| Blocked FP32 replay | 87 | 1.13e−8 | 1,290 |
| OpenVINO CPU FP32 | 120 | 5.12e−9 | 647 |
| AVX2 horizontal FMA | 120 | 5.45e−9 | 285 |
| AVX-512 horizontal FMA | 144 | 4.91e−9 | 281 |
| FP64 accumulation | 456 | 2.37e−9 | 832 |
| x87 extended accumulation | 456 | 2.37e−9 | 1,194 |

These are single-worker extracted-vector API timings. The blocked replay is a scalar reconstruction of the dependency order. It cannot predict the throughput of the tiled matrix engine. FP64 was cheaper than x87 here and had identical rounding quality. Use x87 as a diagnostic. Separate testing of fixed-point operands erased 385 dots under Q8.8, including all 384 backward samples. Scaling the input vectors preserved every sampled dot but lost 8,402 individual products. A signed 32-bit accumulator would overflow in 144 examples. Prove scale and accumulator width separately.

### Rounding the gradient versus rounding the new weight

The [optimizer audit](rounding/README.md) observes each of 774,051,840 coordinate updates per trajectory. In the actual fused FP32 path, 4,122 nonzero FP64 candidate changes rounded back to the old weight. That is 5.33 per million. Neither moment lost a nonzero candidate to zero. At step 51, coordinate 1,048,729 moved by only 0.494 of its downward FP32 spacing before storage. A deliberately tiny learning rate of 10⁻¹⁰ lost 6,044,043 changes in one stress step. These events are distinct from an input gradient that vanished. AdamW can still move weights through prior moments or decay when the current gradient is zero.

The two FP32 paths use identical gradient storage. Changing the order of the FP64 norm reduction altered the first norm by roughly 4.77 × 10⁻¹³, the weight digest after step two and the loss after step four. Keep a fixed reduction tree, accumulation precision, contraction policy, subnormal mode and execution order for reproducibility. Rounding more coordinates to zero does not ensure determinism.

The [gradient interventions](rounding/summary.csv) convert once before norm, clipping and AdamW. Only the first row uses fused partial norms. All other rows recompute a complete sequential FP64 norm. The comparison uses the held-out BCIR text subset at seed 101.

| Gradient presented to AdamW | Nonzero gradients lost | Relative L2 conversion error | CE | Top-1 |
|---|---:|---:|---:|---:|
| Original FP32 | 0 | 0 | 6.99779 | 3.210% |
| Sequential-norm FP32 | 0 | 0 | 6.99790 | 3.204% |
| FP16 | 8,519,419 (1.26%) | 0.0209% | 7.04241 | 2.460% |
| BF16 | 0 | 0.1663% | 7.03799 | 2.704% |
| Q8.8 | 671,023,458 (99.25%) | 25.3537% | 7.50147 | 1.154% |

BF16 retained the small values while perturbing other values enough to change the learned trajectory. Counting zeros alone would miss that regression. Q8.8 here is an experimental signed 16-bit quantizer with spacing 1/256 and ties to even. It is absent from the ordinary training path. Quantizing a gradient has different consequences from compressing stored inference weights or a KV cache.

### What is worth recovering?

Two independent [recovery experiments](rounding/RECOVERY.md) ran from initialization. Multiplying by 1,024 before a binary16 store and unscaling after it reduced the losses to 36,338 of 676,115,455 nonzero gradients (0.00537%). On that run's own raw values, unscaled conversion would have erased 8,553,152. Scaling saved 8,516,814. BCIR CE improved to 7.02302 and accuracy to 3.046%. GPT-text CE improved from 6.87856 to 6.86352, with accuracy rising from 3.482% to 3.720%. This remains below the FP32 control. The isolated single-worker conversion cost rose by 12.74% with zero extra persistent bytes. Check overflow before scaling. A fixed gain that works on this trace does not certify another model or learning rate.

For residual feedback, quantize the sum of raw gradient and prior FP32 residual, then carry the difference between that sum and the projected value. A sequence of consistent small changes can eventually cross half a quantization step. Opposing changes can cancel. Clipping and AdamW are nonlinear, so equality of a cumulative sum would still not imply the same trajectory. Full Q8.8 feedback reduced the cumulative pre-clip error norm on that same raw history from 9.030 to 2.212. Clipping occurred at 78 steps versus 26 with ordinary Q8.8. BCIR CE improved from 7.50147 to 7.41676. Top-1 stayed at 1.154%.

That recovery requires one extra FP32 value per parameter, or 24.61 MiB for B0. One read and one write cost 49.21 MiB of logical traffic per step before caching, and resuming a run would require this state as well. Median paired conversion cost rose by 58.06%. Use the late-branch measurements for total update costs. [Fresh-process repeats](rounding/repeat.json) of both plain Q8.8 and sequential FP32 matched all gradient and weight digests, traces and checkpoint bytes. The highly lossy arm was just as repeatable in this setting.

### Confidence, rare targets and late correction

All seven checkpoints picked temperature 1.0 on the [development grid](TEMPERATURE.md). Positive temperature applied after training preserves argmax ordering in real arithmetic. It can adjust confidence but cannot reconstruct missing weight changes. On the [held-out panel](temperature.csv) of 49,152 positions, sequential FP32 got 1,760 correct, scaled FP16 got 1,718, unscaled FP16 got 1,544 and plain Q8.8 got 692. All missed every one of the 459 targets in the 1–8 exposure group defined over the entire training trajectory. Q8.8 even had lower binned calibration error than FP32 (0.00043 versus 0.00456) while predicting far fewer correct tokens. Use several quality measures together.

The [late-branch experiment](signals/PROTOCOL.md) defines rarity again using only the first 90 updates. It copies the live weights, moments, beta powers and step, then changes the gradient policy for steps 91–120. These branches inherit all early damage. They answer a different question from the seven fresh runs. The predeclared practical threshold requires an improvement of at least 0.01 nats on rare targets, all three seeds improving, the upper paired 95% bootstrap limit below zero and overall CE worsening by at most 0.002 nats. Confidence intervals resample seeds and matched 256-position windows within each text source. With only three training seeds, treat them as exploratory.

[Explore the threshold](weak.html) · [All bands and time points](signals/scores.csv) · [Cost and decision table](signals/decisions.csv)

| Continue from Q8.8 | Rare CE change at 120 | Paired 95% interval | Overall CE change | Median ms/step | Max carry MiB | Meets criterion |
|---|---:|---|---:|---:|---:|---|
| Plain | 0 | Reference | 0 | 371.09 | 0 | Reference |
| Rare rows only | +0.02371 | +0.01437 to +0.03632 | −0.00044 | 374.34 | 0.91 | No |
| Full residual feedback | −0.17339 | −0.22827 to −0.11006 | −0.03632 | 375.35 | 24.61 | Yes |
| Return to FP32 | −0.00094 | −0.10807 to +0.13491 | −0.06018 | 372.25 | 0 | No |

**Only full feedback met the rare-loss criterion.** After 15 late updates it reduced rare CE by 0.11382 nats in aggregate, with improvement on two seeds. After 30 the reduction reached 0.17339 and all three seeds improved. That corresponds to about 15.9% lower rare-target perplexity. Yet every treatment scored zero top-1 hits on the 3,101 rare seed-target observations. This is improved probability assignment under an intentionally damaging quantizer. It does not demonstrate recovered rare-word recall. Returning to FP32 gave the largest overall CE improvement. A rare-row-only buffer worsened rare CE on all three seeds. Rare-token learning can depend on shared layers, and these data do not identify a single responsible layer.

The median full-feedback update took 4.26 ms longer (+1.15%). Pooled throughput declined from 5,486 to 5,398 tokens/s (−1.60%). Median conversion time was 5.12 versus 3.08 ms. The smaller rare-row buffer used at most 958,464 bytes plus 7,488 bytes of indices. Logical buffer traffic fell from 51,603,456 to 1,916,928 bytes per step. The experiment gives one observed cost point per policy. It does not identify a universal break-even bandwidth or prove the effect on larger models.

A first timing attempt was excluded because the active worker inherited the parked parent's single-CPU mask. The complete rerun re-established the leased pair before each branch and checked the two active workers at entry and exit. The seed-101 plain branch reached the identical SHA-256 state as uninterrupted Q8.8. Keep FP32 as the default for gradients and optimizer state. Test scaling when a narrower transport is actually required. Consider full feedback only when constrained to a coarse representation, memory permits and validation shows the specific gain is useful.

## Stable gradients, late learning and retention

The original first-layer WG11 issue was cancellation after two independently rounded contributions. At the second position the wedge of a shared differentiable input with itself has zero local derivative. Cancel that term before reversing the prefix scan. Preserve contributions from later positions and residual paths. Equal token values deeper in the model do not establish a shared source. The [central-difference checks](../bcir-intel-phase3/derivative.json) distinguish an exact tied derivative from an independent partial as large as −1,250,000.

Each normalized control and corrected variant was retrained from initialization through 360 updates for three seeds. Every loss, pre-clip norm, score and weight commitment at the Phase 3 step-240 boundary was verified before measuring the added tail. A weights-only restart would drop optimizer state. [Full trajectories](longer.csv) include segment maxima.

| Normalized WG11 | Steps 241–360 peak norm | Test BCIR top-1 | GPT top-1 | BCIR bits/byte | GPT bits/byte | Tokens/s |
|---|---:|---:|---:|---:|---:|---:|
| Control | 403,705.61 | 9.6233% | 12.4003% | 2.72643 | 2.25069 | 3,503 |
| Stable | 2.921 | 9.8550% | 12.4490% | 2.70895 | 2.23791 | 3,618 |

The stable peak over all 360 steps was 17.245. This result supports the tied-derivative fix under normalization. It does not establish that the normalized architecture beats the simpler variants in the [Phase 3 ablation](../bcir-intel-phase3/TECHNICAL_REPORT.md). The 3.3% observed rate difference is secondary to the stability evidence.

### Adaptation and forgetting on 24 profiles

Each arm restarted from identical seed-101 weights with a fresh optimizer. Five shuffled passes each used 24 different empty question templates cycled into 256-position windows. The 120 updates per arm adjust the whole network. Evaluation uses prior wording with real slot values. The shared baseline got 3/3,038 next tokens correct. All six adapted runs reached 605/3,038 (19.91%). On the original text tests, top-1 fell from 3.5767% to 2.8467% and CE rose from 6.89561 to 7.19635. That is a 0.7300-point retention loss. Repetition of frame structure is a plausible contributor to the gain. It provides no evidence of fluent comprehension. The [profile table](profiles.csv) charges each update to the script that supplied it. ICX and Phase 3 ran about 4,491 and 4,490 tokens/s respectively here, versus 3,933 for oneDNN and 3,545 for packed oneMKL. Library rankings can change at batch one.

### Evidence use and independent authorship

The [language experiments](language/README.md) separate the trained next-token model from a deterministic reader with a versioned fact database. On the new 288-case panel over 24 scripts, correct decisions including required refusals rose from 120 to 264. The new reader answered 144 of 168 answerable items and withheld all 120 unsupported items. It solved all 48 recombinations, missed both truly unseen idioms across 24 trials and made zero unsupported definite claims. Direct structured slots gave 288/288. All 4,800 legacy bindings survived. On the new revision panel, all 96 changed answers updated, all 48 historical judgments remained correct and zero of 144 old proofs remained valid.

The independently authored public Belebele evaluation covers 21 overlapping scripts. On 2,100 fresh questions the evidence filter increased abstention after passage substitution from 239 to 1,884 (11.38% to 89.71%). On intact passages correct answers fell from 596 to 586 and incorrect answers fell from 1,276 to 1,243. Accuracy dropped 0.48 percentage points while conditional accuracy rose from 31.84% to 32.04%. The filter admitted both the true home and the distractor workplace in 46 of 48 matched pairs. Keep relation verification mandatory. Tibetan substitution refusal was only 59/100. Per-script variation matters.

The new controlled tasks have separate authoring and review records, including a [blind human review form](language/REVIEW.md). They are engineered controls with mixed-language material. Independent fluent adjudication of every profile is outstanding. Neither these cases nor the public subset support an education-level claim.

## StreamPack and HAM

[Guarded replays](stream/README.md) matched 13,284 native updates at 618 paired boundaries across the dense and #877 mixed trainers. At 1 × 8 the mixed setup cost fell from 19,162.202 to 21.782 ms in one measurement. The 49,120-byte lower bound and 49,152-byte extent both occupy 768 cache lines. Recognizing that equality avoided two large searches. The 879.7× ratio applies only to this setup. Dense wide setup rose from 51.890 to 53.228 ms. In one 16-update dense case the cost model chose to repack and increased runtime from 23.755 to 32.831 ms.

[Separate fixed-mask experiments](stream/AFFINITY.md) checked 3,816 additional native updates with 288 placement and state comparisons. Keeping the #877 program resident and moving the workers from shared to distinct advertised L2 groups gave a 1.378× paired median improvement over 16-update windows, winning 16/16. At fixed disjoint placement, retaining the program gave 1.076× and won 14/16. The combined change gave 1.453×. Dense ABI 5 at 1 × 128 gave 1.435× for reuse at fixed disjoint placement. On short multilingual streams the #877 placement comparison split 12/24. Measure the complete guarded window for each horizon. The direct native comparisons exclude the cost of the outer guard.

## Hardware replication and Gemini's merged work

The primary schedule comparison pins [BCIR #906](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/906) and [the original warehouse](https://github.com/Mecca-Research/Modular-AI/pull/300). A [separate Intel runner](https://github.com/Mecca-Research/Modular-AI/actions/runs/53241264946/job/164876860974) identified family 6, model 173, stepping 1. Its full Phase 3 replay increased pooled throughput from 5,224.5 to 6,855.8 tokens/s against Phase 2, with historical trajectory and state agreement. Forcing AVX2 on the primary Xeon in the Phase 3 follow-up yielded 4,087.6 to 4,064.8 tokens/s. This is why the driver needs a host-specific calibration. The [independent Phase 4 replay](second4.py) records CPU identity, placement, stage coverage, historical agreement, virtualization and available performance counters. Its speed never gates CI.

[Gemini's #905 and #298 results](HASWELL_V4.md) document a KVM Haswell-EP guest. The 142.24 GFLOP/s KERN_20 microprobe used width 704. B0 uses width 688. Their L1 training run for seed 101 reached 2,858.9 tokens/s. Q8 weights and KV on the separate four-thousand-token cached decode benchmark reached 1,214.37 tokens/s with 63/64 sampled argmax decisions intact. KERN_22 reduced peak memory by 57.91 MiB on L1 in the strip ablation. The data support testing actual shapes and lifetimes. They cannot certify physical Haswell-EP or assign any difference between the two guests to software alone.

### Matched #905 runtime crossover

After the primary study, swap only the merged C runtime units at fb333e21 under the fixed trainer. The [replay](haswell/replay.py) uses the original seeds, compiler, input windows, initialization and validation procedure. It balances each arm's position across the three seed blocks and checks both active thread masks before and after training. These timings belong together. The original arm was rerun because host conditions changed. The study does not import the separate v4 training engine or enable its full set of policies.

| C runtime and GCC schedule | Seed 101 | 202 | 303 | Pooled tokens/s | Text top-1 | CE |
|---|---:|---:|---:|---:|---:|---:|
| Pinned runtime, Phase 4 | 5,769 | 5,769 | 5,785 | 5,774.50 | 3.9551% | 6.84766 |
| #905 runtime, Phase 3 | 5,659 | 5,686 | 5,632 | 5,658.67 | 3.9436% | 6.84794 |
| #905 runtime, Phase 4 | 5,716 | 5,942 | 5,634 | 5,760.91 | 3.9436% | 6.84794 |

On #905, Phase 4 improved pooled throughput 1.81% against Phase 3, with most of the difference at seed 202. Replacing the runtime at fixed Phase 4 schedule changed throughput by −0.24%. Both #905 schedules matched one another on every training loss, pre-clip norm, held-out measurement and checkpoint byte. All three new checkpoints differed from the older runtime. The 24 prompts gave 23 correct of 9,114 seed-target pairs versus 20 before. This is a small difference at very low accuracy. Keep the old and new checkpoint commitments separately.

### Does the exponential explain the change?

[Exchange only the vector exponential](haswell/exponential.py) in both directions and replay the first real update for seeds 101, 202 and 303. Each seed starts from identical weights in the four combinations. For seed 101, original loss was 8.3860570200211. Using only the new exponential inside that runtime gave 8.3860570195687. Using the old exponential in #905 gave 8.3860570080168, versus 8.3860570043572 for intact #905. All four gradient and post-update weight digests were distinct in every seed. The largest within-seed loss spread was only 1.64 × 10⁻⁸.

This [factorial control](haswell/exponential.json) isolates a contribution from the vector approximation and a separate contribution from the rest of the runtime. It rules out attributing the entire change to the exponential. It cannot apportion the remaining difference among layout, other arithmetic and compiler instruction selection. Preserve source and binary identities when changing the numerical reference.

The [primary inventory](weights.json) maps 37 run identities to 28 distinct states. [The #905 inventory](haswell/weights.json) adds nine references and three distinct states. Identical files are shared. The SHA-256 digests commit to the actual checkpoints. The portable audit verifies every Git blob link even with a sparse checkout.

## Decision for the current driver

| Area | Action supported by these measurements |
|---|---|
| Numerics | Keep the tied-source derivative correction, fixed reduction order and FP64-sensitive norm and optimizer operations. Use exact references or FP64 on badly conditioned regions and bound the conversion and execution errors separately. |
| Kernels | Keep the historical default. Treat ICX unrolling and panel pitch as compiler-specific. Use grouped AVX2 as an optimizer candidate for an integrated trial. Price backward dX and dW separately and test at the real FFN width. |
| Deployment | Compile once under a verified shape, layout, precision and host key. Reuse static descriptors and regenerate changing packed values. Distinguish setup, warm calls and output ownership. |
| Placement | Prefer the observed disjoint pairing for the tested long resident program. Keep an independent fallback for short and wide workloads. A successful line-sized arena proof does not imply every reuse window is profitable. |
| Evidence | Preserve relation checks and abstention, require fluent review before broad linguistic claims and report the retention penalty alongside task adaptation. |

No device-specific policy is promoted by this archive. Further release evidence still requires measured access to dedicated Haswell-EP and independent language review. None of the timing ratios from arithmetic, setup or placement should be multiplied together.
