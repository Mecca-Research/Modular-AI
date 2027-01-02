# Intel CPU driver Phase 3

**Training throughput rose 33.2% at unchanged B0 weights.** The two-worker
trainer completed 5,731 tokens/s across three seeds. Phase 2 completed
4,302. On the database path, all 24 profiles got faster with unchanged
answers, abstentions, evidence and retention. The largest reductions came
from avoiding repeated verification work and from the backward matrix
updates. The WG11 change has a different purpose. It fixes a numerical
failure at a shared input and changes some learned weights.

The [BCIR implementation](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/906)
builds on [#904](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/904)
and [the Phase 2 archive](../bcir-intel-phase2/TECHNICAL_REPORT.md).
[Protocol](PROTOCOL.md) · [Additional trials](FRESH.md) · [Reproduction](REPRODUCE.md)
· [Model index](weights.json) · [Offline viewer](viewer.html)

## How to interpret the numbers

The database service selects evidence for three frozen readers. WG11 and
B0 are small dense models trained on the historical BCIR and GPT windows.
The service, the two language models, the comprehension controls and the
independent lexical probe answer different questions. Their accuracy
denominators and timings are separate. Only the service and short B0
inference panels have timings for each of the 24 script profiles. The
training runs use pooled data. Parallel translations share source
questions. Repeats and reader seeds are not extra independent questions.

Measurements use a Linux guest exposing an Intel Xeon Platinum 8573C,
family 6 model 207 stepping 2, three logical CPUs and a two-CPU quota.
The primary pair is CPUs 0 and 2 on separate reported L2 groups. L1 data
is 48 KiB with 64 sets and 12 ways. L2 is 2 MiB per group. The guest
reports 260 MiB shared L3 and 64-byte lines. Counters for cache misses,
effective frequency, and CPU power were unavailable. The timing harness
serializes heavy work. System activity and quota throttling remain possible.
These results support host-specific experiments. They do not establish
cache residency or performance on physical Haswell-EP.

## Why training accelerated

B0 uses six GQA layers, width 256, four query heads, two KV heads, FFN
width 688 and a 4,096-token vocabulary. Each of the three seeds contributes
120 steps × 8 sequences × 256 tokens per arm, or 737,280 training tokens
per arm overall. A seeded shuffle set the six-run
order. Training time covers loss, backward and optimizer. Corpus setup,
checkpoint I/O and separate evaluation are excluded. The comparisons are
between fresh paired runs on the same machine.

| Seed | Phase 2 tok/s | Phase 3 tok/s | Speedup |
|---|---:|---:|---:|
| 101 | 4,287 | 5,793 | 1.351× |
| 202 | 4,326 | 5,760 | 1.332× |
| 303 | 4,292 | 5,641 | 1.314× |
| Pooled | 4,302 | 5,731 | 1.332× |

All 360 corresponding losses and pre-clip gradient norms, nine held
evaluation panels, and three serialized model states matched their
historical references. Mean update time fell 24.9%, from 476.103 to
357.369 ms. Positive differences below are time saved. Per-stage totals
come from disjoint call boundaries. The remaining work includes the
original forward projections, attention, nonlinearities and loss.

| Mean ms/update | Phase 2 | Phase 3 | Saved | Selected route |
|---|---:|---:|---:|---|
| Input gradient dX | 101.190 | 54.661 | 46.529 | 12 × 32 |
| Weight gradient dW | 129.991 | 91.620 | 38.371 | 12 × 32 |
| Forward residual projections | 35.033 | 19.986 | 15.047 | 8 × 32 |
| Vocabulary input gradient | 24.341 | 12.538 | 11.803 | 12 × 32 |
| Vocabulary logits | 23.955 | 15.517 | 8.438 | 12 × 32 |
| Vocabulary weight gradient | 26.745 | 27.086 | −0.341 | Prior kernel |
| Prepack refresh | 3.937 | 3.989 | −0.052 | Prior packer |
| Optimizer | 6.021 | 6.080 | −0.059 | Prior update |
| Remaining work | 124.889 | 125.891 | −1.002 | Shared path |

The dX and dW changes account for 71.5% of the net reduction.
The dW route transposes a bounded left panel and packs the other operand,
preserves K order and computes the FP64 norm in the original task order.
Each step used 42 dX calls, 42 dW calls, 12 residual calls and one call
per vocabulary direction. The 448-element partition, tail and in-place
update semantics are covered by scalar comparisons. Reducing optimizer
time to zero would currently save only 1.7% of the step.

### Compiler and tile selection

[Calibration](native/calibration.json) consists of a warm-up and nine
randomized blocks for each compiler and path. Each execution checks
the loss, full gradient digest, pre-clip norm and post-update digest.
A candidate needs at least seven wins out of nine and over 3% lower
median time. We price the fastest admissible tile for each operation with
the remaining measured work. Full trajectories then test that estimate.
All routes share the historical v3 engine and GCC glue. Only the two
custom translation units change compiler. Explicit FMA intrinsics are
retained. ICX warned that the explicit contraction setting overrode the
corresponding preset.

| Compiler | Reference | All 8 × 32 | All 12 × 32 | Selected forecast |
|---|---:|---:|---:|---:|
| GCC 14.2 | 463.25 | 354.40 | 354.28 | 339.91 |
| Intel ICX 2026.3.1 | 461.50 | 468.03 | 524.05 | 433.96 |

Units are milliseconds per forward/backward call. The first three
columns show measured medians, the last sums stage estimates. The
selected GCC path actually averaged 351.29 ms before the
optimizer. ICX selected 8 × 32 for dX, residual and vocabulary dX. The
other stages kept their reference paths. The fastest configuration is
specific to this implementation and toolchain.


## Numerical stability and learning

WG11 uses a paired comparison at the same optimizer schedule, clipping,
initial parameters and 240 windows of 2,048 tokens. The normalized and
unscaled models share corresponding parameters. Each arm trains on
491,520 tokens per seed. The [original matched runs](matched) include
the original binary as a control. All six controls reproduced the earlier
losses, pre-clip norms, evaluations at steps 120 and 240, and final states.
The [data table](training.csv) includes both endpoints.

For the first layer only, the second token's wedge with the first token
is identically zero if both use the same differentiable embedding.
Differentiating the two inputs separately and summing after rounding can
leave a large numerical residual. Phase 3 cancels the local derivative
before the reverse prefix scan. Later positions still contribute, as do
the residual and embedding paths. This is an algebraic reduction for a
specific shared source. The rest of the training pipeline retains its
original precision.

[Central differences](derivative.json) checked five directions per floor.
For the same values, the tied derivative was 0 and the independent
partial −1,250,000. The independent probe just above the hard floor was
−312,500. Equal values, proximity and token equality at deeper layers
cannot establish tying.

### Original seeds 101, 202 and 303

Each accuracy and bits-per-byte result is the arithmetic mean across
three seeds. Lower BPB is better. Peak norm is the maximum over all
updates and seeds. Tokens/s divides total tokens by total measured step
time. Small changes in throughput are descriptive.

| Variant | Peak norm | BCIR BPB | GPT BPB | BCIR acc. | GPT acc. | Tokens/s |
|---|---:|---:|---:|---:|---:|---:|
| norm control | 210,073.745 | 2.85616 | 2.35853 | 7.969% | 10.518% | 4,083 |
| norm stable | 17.245 | 2.83707 | 2.34244 | 8.189% | 10.865% | 4,029 |
| plain control | 59.955 | 2.69866 | 2.20919 | 9.806% | 12.898% | 4,079 |
| plain stable | 33.272 | 2.69853 | 2.20933 | 9.814% | 12.861% | 4,105 |

| Seed | Step | Global before | Global after | Embedding before | Embedding after |
|---|---:|---:|---:|---:|---:|
| 101 | 17 | 554.62108 | 0.72027 | 0.05853 | 0.05862 |
| 101 | 183 | 61,290.67147 | 0.88766 | 0.40962 | 0.41688 |
| 101 | 217 | 28,498.42407 | 0.84449 | 0.35560 | 0.37243 |
| 202 | 136 | 210,073.74482 | 0.98026 | 177,583.00959 | 0.49740 |

On the normalized model the mean BCIR change was +0.220 percentage
points and the GPT change was +0.347 points. Most of the BPB improvement
came from seed 101. Only the first affected update per seed starts from
identical state. The untreated and corrected trajectories can diverge
afterward. In both seed-303 runs no shared pair occurred, and both final
states remained identical. The unscaled model remains the stronger
tested architecture here. The narrow fix does not remove all large norms.

### Fresh seeds 404, 505 and 606

The [additional protocol](FRESH.md) fixes the three new seeds, training
windows, mask comparison and smooth ablation. The smooth variant changes
the outer-product normalization to the square root of the squared norm
plus 10⁻¹² in both passes, keeping tied cancellation. The unmasked
variant removes only the explicit first-position mask. Each extra run
includes reload verification and a [240 × 256 matrix](fresh) of layer-zero
projected-input gradient norms across the batch. The historical controls
and primary stable states are downloadable. Additional runs retain hashes
and complete replay records.

| Variant | Peak norm | BCIR BPB | GPT BPB | BCIR acc. | GPT acc. | Tokens/s |
|---|---:|---:|---:|---:|---:|---:|
| norm control | 246,870.437 | 2.87646 | 2.38763 | 7.534% | 9.825% | 3,844 |
| norm stable | 7.135 | 2.87235 | 2.38339 | 7.569% | 9.868% | 3,977 |
| norm smooth | 7.125 | 2.87243 | 2.38347 | 7.575% | 9.863% | 3,986 |
| unmasked stable | 7.135 | 2.87235 | 2.38339 | 7.569% | 9.868% | 4,041 |
| plain control | 80.510 | 2.69587 | 2.22514 | 9.871% | 12.583% | 4,067 |
| plain stable | 67.853 | 2.69517 | 2.22353 | 9.829% | 12.636% | 4,058 |

| Seed | Tied updates | Peak before | Peak after | First pair max before | First pair max after |
|---|---:|---:|---:|---:|---:|
| 404 | 0 | 4.8639 | 4.8639 | 0.046 | 0.046 |
| 505 | 4 | 225,199.7273 | 2.8872 | 116,292,839,679.913 | 9,403.427 |
| 606 | 5 | 246,870.4371 | 7.1352 | 536,552,246,773.469 | 84,749.305 |

On the fresh normalized runs, mean BCIR accuracy increased by 0.035
percentage points and GPT by 0.043. BCIR BPB fell by 0.00410 and
GPT by 0.00424. There are only three fresh seeds. The effect on the
gradient is much larger and more consistent than the effect on scores.
Across the nine affected updates the corrected global norm never
exceeded 1.236. Both the original and the fresh experiments include
a seed without a shared pair. The tied reduction preserved all losses,
gradient norms and final weights on those controls.

At seed 505 step 123, the embedding gradient alone had norm 214,107.69
in the control. The stable trajectory measured 0.286 there. Comparing
only the layer-zero projection would miss most of that event. Smoothing
the denominator on top of the correction changed fresh mean BPB by
less than 0.0001 on either test panel, with a small increase in both.
Keep the existing normalization for the next controlled run.

Removing the explicit position-zero mask gave the same 240 losses,
norms and terminal scores as the stable normalized model for all
three fresh seeds. The checkpoint bytes differ because the configurations
differ. There is no basis here to credit the mask with the stability gain.
The seed-505 unscaled control restarted from initialization after an
interruption. Completed runs were preserved. All 18 fresh checkpoint
hashes were rechecked after training.

## Intel platform comparison

The 6.45M-parameter B0 checkpoint from seed 101 is held fixed. Three
passes per route produced 1,152 timed inferences. Each pass begins with
two warm-ups per shape. Setup includes loading and compilation but excludes
warm-up. The host limits each process to two CPUs. The order is shuffled
with the reference first on the initial pass. No gradients are taken.
Median and p95 are per forward call. Speedup uses the Phase 2 median.

### One 256-position input, padded

| Path | Median ms | p95 ms | Speedup | Setup ms | Targets/s | Max logit error |
|---|---:|---:|---:|---:|---:|---:|
| Phase 2 | 15.706 | 17.576 | 1.000× | 168.9 | 7,962 | 0 |
| K_BCIR GCC | 12.609 | 14.221 | 1.246× | 168.4 | 9,903 | 0 |
| K_BCIR ICX | 15.362 | 37.968 | 1.022× | 231.4 | 6,584 | 0 |
| oneMKL | 17.246 | 25.817 | 0.911× | 206.7 | 6,780 | 3.34e-06 |
| oneDNN | 14.989 | 16.780 | 1.048× | 197.8 | 8,112 | 3.34e-06 |
| OpenVINO | 14.291 | 40.654 | 1.099× | 509.3 | 7,452 | 3.81e-06 |

### Eight full sequences of 256 positions

| Path | Median ms | p95 ms | Speedup | Setup ms | Targets/s | Max logit error |
|---|---:|---:|---:|---:|---:|---:|
| Phase 2 | 131.105 | 173.218 | 1.000× | 230.4 | 15,109 | 0 |
| K_BCIR GCC | 107.096 | 130.938 | 1.224× | 224.7 | 18,455 | 0 |
| K_BCIR ICX | 127.710 | 154.595 | 1.027× | 237.5 | 15,397 | 0 |
| oneMKL | 112.816 | 149.730 | 1.162× | 225.6 | 17,257 | 3.81e-06 |
| oneDNN | 107.368 | 138.946 | 1.221× | 228.3 | 18,325 | 3.81e-06 |
| OpenVINO | 92.433 | 111.195 | 1.418× | 314.8 | 21,541 | 5.25e-06 |

K_BCIR with GCC led at batch one. On the full panels OpenVINO
was 1.159× faster by median latency than K_BCIR with GCC. The 0.27 ms
gap between the GCC and oneDNN full-panel medians is too small to call
a robust lead. ICX's high short-input p95 explains why its median and
aggregate throughput give different impressions.

The native routes reproduced every scored reference logit byte. oneDNN
and oneMKL matched all reference top choices. OpenVINO selected one
different token among 81,920 full-panel targets per pass. It preserved
the number correct. Across all paths, the B0 checkpoint got only
**3 of 3,038** actual short-prompt targets right (0.099%) and 2,707
of 81,920 full targets (3.304%). The latter include a development
split. The trained model has very weak raw multilingual prediction on
these prompts. The much higher database scores evaluate a different
task and system.

[All inference rows](platforms) include preparation times, NLL, byte
counts, agreement, precision, compiler and weight identity. The
[summary](inference.csv) separates development, BCIR and GPT results.
[Script rows](scripts.csv) price and score each profile. Values in the
short panel exclude right padding from the scoring and throughput
numerator. The model still processes the full padded input.

The Intel SDK is installed as isolated Linux CPU components. The
[reproduction guide](REPRODUCE.md) links the Intel sources and exact
settings. Intel ICX 2026.3.1 and GCC 14.2 compile the K_BCIR units.
oneMKL 2026.3 and oneDNN 3.13.2 use SGEMM for all 43 dense projections
within BCIR. OpenVINO 2026.5.1 runs a separate full FP32 graph.
Native paths reuse prepacked weights. Library SGEMM accepts unpacked
weights. These are implemented model paths, with different preprocessing,
fusion and threading. There is no claim about the best possible vendor
configuration.

[Companion checks](companions.json) verified 8,197 signed integer scores
via IPP with oneTBB, oneDPL and SYCL CPU. Two local oneCCL ranks reduced
12 × 5,632 values exactly. The CPU compatibility wrapper and core
library triggered a linker warning. NUMA binding and OpenMP collectives
were unavailable on the selected OFI transport. These tests measure
correctness only.

## Why row pitch and unrolling matter

The [single-worker test](native/pitch.json) holds FP32 values, K order
and arithmetic fixed and changes the row pitch in floats. Each cell
uses an untimed warm-up and 11 shuffled trials. The left input begins
on a 64-byte line. The table shows the 12 × 32 tile. Each transposed
case computes a 96 × 256 output with K = 2,048. The direct comparison
uses K = 256. Compare pitches within each column.

| Pitch | L1 starting sets | Direct GCC µs | Direct ICX µs | Transpose GCC µs | Transpose ICX µs |
|---|---:|---:|---:|---:|---:|
| 256 | 4 | 63.0 | 158.7 | 811.9 | 1,379.6 |
| 272 | 64 | 62.2 | 139.8 | 637.1 | 1,194.7 |
| 688 | 64 | 61.9 | 139.5 | 705.0 | 1,244.5 |
| 704 | 16 | 63.0 | 139.4 | 885.3 | 1,407.4 |
| 4096 | 1 | 64.4 | 153.5 | 1,547.9 | 1,955.0 |
| 4112 | 64 | 63.2 | 139.4 | 662.7 | 1,229.8 |

A 4,096-float stride advances 256 lines, reaching one starting
set under simple modulo indexing. At 4,112 floats the stride is 257
lines and can visit all 64 sets. That extra 0.39% storage helped the
transposed read substantially. Padding 688 to 704 had the opposite
effect. These observations are compatible with set conflicts and
translation effects. The experiment does not separate those mechanisms.
The timing excludes changing the pitch of an existing array.

A 12 × 32 FP32 tile uses 24 vector accumulators. Counting just the
input panels and output, K = 256 takes 46,592 bytes and K = 448 takes
80,384 bytes. A 48 KiB L1 data cache cannot hold the second case in
full. The working set must stream or use higher cache levels. A
compiler-specific change in register allocation may overwhelm the
benefit of more arithmetic in flight.

### Post-calibration unroll experiment

The [additional sweep](native/unroll.json) builds the update kernel
at K-unroll factors 1, 2 and 4. These results were unavailable when
the model choices were locked. The transposed medians below use
pitch 272. Static counts cover the entire named function in the object
file. ZMM stack references include intentional stack data and are not
a measurement of runtime spills.

| Compiler and factor | 8 × 32 µs | 12 × 32 µs | 8-row ZMM stack refs | 12-row ZMM stack refs |
|---|---:|---:|---:|---:|
| gcc-1 | 686.2 | 702.1 | 0 | 1 |
| gcc-2 | 668.7 | 624.8 | 0 | 1 |
| gcc-4 | 654.3 | 631.0 | 0 | 1 |
| icx-1 | 758.2 | 676.9 | 106 | 174 |
| icx-2 | 731.5 | 1004.4 | 114 | 548 |
| icx-4 | 857.0 | 1203.2 | 260 | 718 |

At 12 × 32 the ICX sweep went from 1,203.2 μs with factor four to
676.9 μs with factor one, 1.78× faster. The number of disassembled
ZMM instructions referencing the stack fell from 718 to 174.
GCC's best 12-row result here was 624.8 μs at factor two. The 8-row
ICX case favored factor two. In this family of microkernels the planner
should tune compiler, unroll depth, pitch, tile and orientation together.
The next full-model comparison should test the smaller unroll depths
against a newly measured control. They contributed nothing to the
reported 1.332× training improvement.

The [host replica](replica.json) also times the exact Q15 reader and
five generated FP32 tile shapes with the runtime CPU guard enabled.
A second runner executes the same code and a separate three-seed B0
replay in the warehouse workflow. These probes identify a guest by its
reported CPUID. Compiling the historical trainer with a Haswell target
does not identify physical silicon.

## Evidence and language across 24 profiles

Paired warm timings cover the complete request through proof reconstruction.
There are five warm repeats for each of 24 profiles, plus a separate first
pass. Scores come from held-out replays with different item counts.
See [timing boundaries and raw trials](service/README.md) and the
[paired per-profile CSV](profiles.csv).

| Panel | Phase 2 q/s | Phase 3 q/s | Speedup | 95% interval | p95 batch ms | p99 batch ms |
|---|---:|---:|---:|---:|---:|---:|
| Frozen | 1,682.64 | 2,680.37 | 1.593× | 1.549–1.629 | 15.49 → 9.50 | 19.45 → 14.29 |
| Transfer | 1,578.56 | 2,651.42 | 1.680× | 1.546–1.925 | 21.87 → 13.76 | 29.85 → 16.63 |

Every profile improved in total warm time on each workload. One Phase 2
Gurmukhi batch took 166.84 ms. Removing only that pair drops transfer to
1.569×. The main table keeps it. Treat p99 cautiously with 120 batches.

The frozen sequence of incremental gains was 1.204× for shared preparation,
1.167× for ranked row reuse and 1.134× for packed features. Verification
fell from 249.10 to 100.85 microseconds per question. For the audited
development calls, packs fell from 240 to 120 and full generic template
encodings from 96 to 48. The two paths still executed 240 native calls,
1,472 envelope reconstructions, 432 live checks and 96 fetches each.
Reusing a candidate representation never authorizes stale evidence.

| Held-out task, per reader | Correct in both phases | Abstentions | Unsupported released |
|---|---:|---:|---:|
| Frozen regression | 36,720 / 36,720 | 9,837 | 0 |
| Transfer with supplied slots | 72,000 / 72,000 | 19,200 | 0 |
| Transfer with verified text | 71,040 / 72,000 | 20,160 | 0 |
| Transfer with frozen reader alone | 19,200 / 72,000 | 72,000 | 0 |

Each of seeds 101, 202 and 303 agreed. The frozen test includes 1,440
binding and orthography questions per script, plus grammar, vocabulary
and reading in English, Hindi and Korean. Text transfer retained 960
answerable refusals. The previous composed repair recovers those 960 cases.
A separate composed-control set still had 4,800 answerable refusals among
57,600 items. All 3,072 dateline cases passed. Across 4,800 revisions
there were no losses of unrelated facts, stale releases in 14,400
attempts, or evidence left visible after revocation. These are bounded
retention and evidence tests.

### New questions

The [comprehension protocol](comprehension/PROTOCOL.md) includes two
distinct tests. In the controlled test the original reader refused all
288 new items, including 120 required refusals. Supplying new grammar
frames and parsing known idioms brought it to 264/288 (91.67%).
Of 144 refusals, 24 were false. There were zero unsupported releases.
Excluding the 48 known-pattern items leaves 216/240. Code-switching
scored 48/48, while **all 24 unseen English idioms failed**.
The supplied-slot upper control scored 288/288. The improvement came
from explicit parsing lessons. There was no model weight update in this
test. Two model-instance reviews agreed on eight disputed dates. Human
adjudication remains open.

The publicly authored [Belebele probe](comprehension/README.md) covers
21 of the 24 scripts. Syriac, Thaana and NKo were unavailable. It includes 120 parallel source questions and 2,520
four-choice decisions. A three-code-point overlap ranker improved from
519 correct for the word baseline to 817 (20.60% → 32.42%).
The paired source bootstrap interval for the gain is +8.61 to +15.00
percentage points. Refusals fell from 835 to 256 but wrong answers rose
from 1,166 to 1,447. Of the 298 additional correct decisions, 214
came from changes in coverage and 84 from better choices on questions
both systems answered. Unrelated passages still produced 2,258 choices.
The lexical probe needs a stronger evidence test. No age-level or broad
language proficiency inference follows from these scores.

## StreamPack and HAM

[Detailed results](stream/RESULTS.md) cover ten native cases, 114
updates per arm and 3,420 updates across the three arms. All 240
boundary comparisons and 36 earlier step commitments agreed. Both the
current ABI and [#877](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/877)
were tested in isolation. Versioned codec fixtures cover v1 through v4.

* With setup separate, guarded reuse versus per-update lowering at 1 × 8
  reached 2.573× on ABI 5 and 2.595× on ABI 6 for 16 updates. At 2 × 16
  the factors were 1.881× and 1.865×. The prior resident plan can still win.
  The wide ABI 6 case regressed to 0.768×, so leave automatic promotion off.
* All 400 KV windows agreed. Including layout conversion, 64 reads of
  one head at 8,192 × 4 × 128 bytes reached 7.262× with AVX2. A 16 MiB
  image reached 5.068× on the 256-bit AVX-512 path. A short 64-token
  AVX2 case fell to 0.747×. Charge the copy against expected reuse.
* The tiny #877 configuration exhausted the 200,000-expansion layout
  budget twice. Arena sizing took 9.155 s and lowering took 9.521 s.
  Lower budgets preserved all 87 offsets in this example. The 49,120-byte
  lower bound and 49,152-byte incumbent both round up to 768 lines at
  64 bytes per line. A line-rounded objective is already closed for an
  aligned base. The byte objective is still open.

## Five recommended next steps

1. Retest the selected B0 plan on a physical Haswell-EP host and a
   dedicated current Intel server. Randomize whole runs, report effective
   clocks and quota stalls, and collect L1, L2, DTLB and memory traffic
   counters with permission. Preserve the scalar and historical controls.
2. Make row pitch and compiler-specific unrolling explicit tuning options.
   Measure the extra writes, storage and alignment in real dW and
   vocabulary updates before adopting the isolated pitch improvement.
3. Give oneDNN a persistent, prepacked matmul primitive and measure the
   same cache lifetime with packed oneMKL. Profile OpenVINO's attention
   and residual graph at multiple batch sizes. Report time to first
   inference separately from steady-state latency.
4. Reuse the verified arena layout for sizing and lowering. Add an
   explicit line-rounded objective and a budget by remaining gap.
   Keep separate invalidation and cost checks for the wide model.
5. Extend the shared-gradient checks to longer schedules and collect
   native-speaker reviews for unseen idioms, ambiguous dates and the
   missing scripts. Train and evaluate an evidence refusal rule against
   unrelated passages before introducing more knowledge sources.
