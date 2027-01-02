# Late recovery of weak signals

Freeze this diagnostic before running any branches. Use the Phase 3 GCC
route with the original B0 optimizer and all three 120-update schedules.
This is a stress test of signed Q8.8 gradients, with spacing 1/256 and
ties to even. The historical driver does not apply this quantizer.

For each seed train 90 updates with Q8.8, then branch the live state,
including moments, powers, generation and weights. From update 91 through
120 compare plain Q8.8, full FP32 residual feedback, feedback only on
rare embedding and head rows, and returning to FP32 with the same
recomputed gradient norm. Start feedback at zero. No branch can recover
the discarded information from the first 90 updates. Round once before
clipping. All carry buffers hold pre-clipping differences. Define rare
rows by 1–8 appearances as targets **in the prefix only**. Record exposure
bands 0, 1–8, 9–128 and 129+ using that same prefix. These are token
IDs, including byte fragments.

Score identical 49,152 held-out positions at steps 90, 105 and 120,
stratified by exposure. Use exact target counts and paired differences in
mean cross-entropy. A candidate merits further testing here if by step 120
it lowers rare-target loss by at least 0.01 nats (about 1% perplexity),
has the same direction in every seed, has an upper paired 95% bootstrap
limit below zero, and increases overall loss by at most 0.002 nats.
These are proposed experimental tolerances, not universal thresholds.
Bootstrap 2,000 replicates by seed and by 256-position window within
each source. Resample the same windows for all arms and seeds. Three
seeds and sparse bins give limited precision. Check timing and bytes
separately even for candidates that qualify. No production promotion.

Only the final 30 updates count toward the per-arm performance price.
Record conversion separately from complete updates, excluding evaluation,
allocation and snapshot operations. Count actual FP32 residual capacity
and one read plus one write per update as logical traffic. Include index
bytes separately. The in-memory experiment does not simulate a packed
network link. Report both positive and negative findings.

### Timing correction

An initial run was terminated when the active child inherited CPU 0
from its parked parent. All timings from that run were excluded. Before
creating each branch, the runner now restores the original leased pair
on the caller. It checks the two active thread masks separately from the
parked pool both before and after every segment. All reported branches
are fresh runs under that correction. The evaluation windows, frequency
bands, comparison arms and acceptance thresholds stayed fixed.
