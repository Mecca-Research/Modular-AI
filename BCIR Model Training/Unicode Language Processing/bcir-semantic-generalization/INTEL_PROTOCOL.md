# Intel driver research profile

This supplemental run uses the current Intel guest only. Do not infer
AMD or bare-metal performance. Reuse the BCIR HAM ISA bench as published.
Run three serial passes of survey, dispatch, tiers, lat, pf and kv on
CPU 0. Retain all readings and compare their median with the matching
metric in BCIR #860. Separate streaming bandwidth from pointer chasing.
Do not request frequency control, change the guest or require counters.
Never select a tier from nominal capacity alone.

## Separate training replication

The four v3 Track 1B jobs in Modular AI #281 provide a second comparison
with BCIR #886. Use all four architectures in the archived order, seed
101, six layers, width 256, B8, T256, 4,096 tokens of vocabulary and
120 updates (245,760 token positions per run), with two native worker
threads. Run the archived worker function from initialization. Compare
all checkpoint bytes by SHA-256, final loss, development and two test
scores, and wall time for training. Keep differences, including CPU,
toolchain and feature versions, visible. Do not tune or refit on
evaluation scores.

Prepare only from the original document roots. Require the archived
tokenizer, lengths and all binary split digests to match before training.
Check the archived engine against the current pinned BCIR runtime.
Obtain BCIR unit options from its manifest. Use the Haswell target for
the historical engine translation unit on the Intel 8573C, separately
from the AVX-512 measurements. Record the local Python Unicode version
used by the historical Unicode feature extractor. No new JAX or PyTorch
baseline is implied. A historical throughput ratio is descriptive across
machines. A within-guest optimization claim requires a matched ablation.

## Supplemental placement probe

The VM lists separate cores but shared L1 and L2 IDs for CPUs 0 and 1.
Test 0+1 against 0+2 independently of the full model scores. For B0
and MWMG, use six paired sequences of six updates each on the training
stream, alternating order, resetting the model, optimizer and cosine
warmup each time. Time train_steps including the first step, excluding
model setup. Check the actual thread affinities, every loss and gradient
norm, and a digest of all final parameter bytes. Report the ratio of
total times and the pairwise wins. No topology or speed guarantee for
another VM. The archived schedule and runtime defaults stay unchanged.

## Full-schedule confirmation after observing the placement probe

The 0+2 placement won all 12 short pairs. Before using those rates as a
guide, re-run the identical four native L1 schedules, from initialization,
in the same order. Clone only the prepared inputs and compiled binary.
Restrict the process mask to 0 and 2 before the engine creates its worker.
Use the same parameter search, data and evaluation, then reload all files.
Record a placement benefit only with unchanged weights and scores. No
further affinity selection on the full jobs. One later run per model has
a time-order confound, so keep the interleaved short controls in view.
