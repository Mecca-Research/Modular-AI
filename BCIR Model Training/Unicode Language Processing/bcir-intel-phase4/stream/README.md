# Intel Phase 4 HAM and StreamPack

This study prices two separate operations. The first is preparing an
arena and lowering one program. The second is training with a previously
verified program. [Tables](TABLES.md) give every shape, horizon and
profile, including slowdowns. [ABI 5](main.json) uses the dense trainer.
[ABI 6](877.json) uses the isolated [#877](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/877)
mixed MPK, wedge and GQA trainer with per-tensor optimizer groups. Both
reuse the [Phase 2 HAM measurements](../../bcir-intel-phase2/HAM.md)
after verifying the Intel guest fingerprint. The native probes are
independent of B0 and WG11. Their costs cannot be added to model speedups.

## Findings

All 13,284 native updates agreed at 618 paired boundaries, including
90 historical checkpoints. All ten arena bounds closed at line granularity
without search. The most striking case was the #877 1 × 8 trainer.
Sizing and lowering fell from 19,162.202 ms to 21.782 ms in one replay.
Its 49,120-byte bound and 49,152-byte extent each cost 768 lines. The
879.7× setup ratio applies only to this former double search. On the
dense wide model setup got slightly slower, from 51.890 to 53.228 ms.

**Keep the route policy opt-in.** Seven width-32 cases switched to a
resident program for one update. All seven won every held-out trial,
by median ratios of 1.196–1.514×. The same rule mispriced the dense
1 × 128 model at 16 updates. Switching away from the resident program
raised the median from 23.755 to 32.831 ms, with six losses. The dense
wide model switched to reuse at four updates. On the 24 profile streams
it won 23 pairs with a median paired ratio of 1.126×. The corresponding
synthetic windows were less conclusive at 1.037× and four wins in six.

**The #877 wide regression has a plausible placement confounder.**
At 16 steps both policies kept the resident program. Medians were
229.153 and 232.590 ms with three wins each. Pool 0 always ended on
guest CPUs (0, 2), with a median of 193.798 ms. Pool 1 ended on (0, 1)
and took 265.536 ms, about 37% longer. The guest reports that CPUs
0 and 1 share L2. The four-update profile streams showed the same split,
49.208 vs 66.922 ms. Both policies used the same resident route there
too. Their apparent 1.234× paired ratio had only 13 wins in 24. Repeat
on disjoint cores with fixed worker placement before attributing a gain
to either policy. The wide ABI 6 median stale check took 42.533 µs
and rebuilding after restoration took 29.928 ms.

## What changed in the allocator

The [earlier diagnosis](../../bcir-intel-phase3/stream/RESULTS.md)
found two exact searches on the same value lifetimes. Sizing and lowering
each tried 200,000 expansions to narrow a 32-byte gap. The new opt-in
allocator starts from K_BCIR's G26 incumbent portfolio on each disconnected
interval and stores an immutable placement. Sizing lends an aligned arena
with that extent rounded up to whole 64-byte lines. The global bound B
and best achieved extent E give a remaining gap of
`ceil(E/64) − ceil(B/64)` lines. Zero proves the line count is minimal.
Byte optimality would require an independent argument when E exceeds B.

Process parts in decreasing incumbent extent. Once an earlier placement
is fixed, neither its rounded extent nor the rounded global lower bound
can be improved by moving a later part. Above this floor, allow up to 64
candidate expansions per remaining line, capped at 4,096 across the
entire pack. These are search limits, independent of processor speed.
The alternative byte objective retains sub-line gaps and prices partial
lines as one unit of search. BCIR tests include cases where a byte-only
improvement exists, a real line can be saved, and another interval hides
the entire gap.

At binding time, compare the freshly generated trainer placements, arena
size and base alignment. Recheck every offset, lifetime, permanent resource,
alias and the G26 bound. The driver still generates the current GEM plan,
checks every lowered C word and verifies HAM residency within the original
1 MiB program budget. Only the placement is shared. The two independent
pools have their own actual model, optimizer, lowered program and lineage.

We time the old sizing call plus the old Window constructor, then the new
sizing call plus the first new Window constructor. Both include their
respective checks. Compilation, trainer allocation, initial weights and
the shared provisional training pack are outside these intervals. The
second bind time is also archived. Treat these as setup observations,
especially for close ties. Every pack, plan, word sequence and HAM
workload digest must reproduce the [Phase 3 measurements](../../bcir-intel-phase3/stream/README.md).

## Guarded execution and the wide model

Two trainers replay the nine original checkpoints. Then each workload is
calibrated separately at 1, 4, 16 and 32 updates. Within each trial,
both arms receive the same data and swap trainer pools on the next trial.
Execution order is shuffled. Every arm includes Phase 3 checks of the
optimizer, topology, external resources, actual weights and current step,
along with the new stamp after the final update. The C runtime still
checks each transaction. Linux [stat field 39](https://man7.org/linux/man-pages/man5/proc_pid_stat.5.html)
records the last CPU of the caller and pool worker after timing. This
cannot establish residency or physical placement during the window.

Six development trials compare guarded per-update lowering with guarded
resident execution. Pair adjacent trials within each pool, producing
three paired costs per pool. Admit reuse only if the median paired ratio
reaches 1.05, at least three quarters favor reuse and each pool's median
ratio exceeds one. Bind prices to the build, plan, topology, exact shape,
epoch and window length. Never extrapolate a one-update measurement.
Six new trials then compare the original Phase 3 threshold, reconstructed
from the recorded development data, against the frozen Phase 4 decision.
Both use the same verified programs and guards. When both choose the
same path, the difference mainly describes timing noise and scheduling.
No dispatcher is promoted automatically.

The width-96 trainers also continue for one four-update window per
profile, rotating both prices across pools. Inputs use the original
[24 prompts](../../bcir-intel-phase3/platforms.py) as cyclic UTF-8 byte
streams in a 512-entry vocabulary. Each step consumes 129 bytes to form
one shifted input and target pair. The experiment checks numerical
agreement across scripts. It cannot measure comprehension or be compared
directly with B0's 4,096-token vocabulary. These are sequential windows
in a shared model. Digest checks cover all event traces plus each
window's weights, gradients, AdamW moments, beta powers, final loss,
gradient norm and step. Before exit, independently invalidate resource
revisions below a common maximum, placement, optimizer, actual weights
and, for ABI 6, group membership or scale. Each must reject before
another step and permit a clean rebind after restoration.

## Fixed-placement follow-up

The exploratory [worker crossover](AFFINITY.md) isolates the two
regressions above with the exact same trainer binaries, model shapes,
verified layouts, StreamPack, lowered instructions and optimizer groups.
The [ABI 5](affinity-main.json) run uses 1 × 128, width 32. The
[ABI 6](affinity-877.json) run uses 2 × 64, width 96.

On this guest, logical CPUs 0, 1 and 2 have different core IDs and
singleton thread-sibling lists. CPUs 0 and 1 share the reported L2,
while CPU 2 has a separate L2 group. The diagnostic compares (0, 1)
with (0, 2), always keeping the caller on logical CPU 0. With both
per-step lowering and resident execution this gives four arms. Each
arm visits each pool once per four trials. No two pools execute at the
same time. Each trial shuffles arm order and uses identical updates.

Only the caller and the newly created native worker in its own process
are pinned, using [Linux thread affinity](https://man7.org/linux/man-pages/man2/sched_setaffinity.2.html).
A matched untimed update wakes the worker after each change. Check
both singleton masks and last CPU observations immediately before and
after timing. Restore and check original masks after every observation.
The experiment relies on direct Prepared.run with the C runtime's
per-call validation. The guarded service binds its topology to the
original calibration mask and would correctly reject a changed mask.
Setup, pinning, warmup and the service's lineage checks are outside
the measured interval. This experiment cannot establish physical
placement or attribute a difference to a specific cache event.

After a nine-step historical replay, use eight development trials of
16 timed steps. Compare each candidate to shared-L2 per-step lowering.
Require at least 75% wins and a median paired ratio of 1.05. Choose
the lowest median time among eligible arms and the control, then
freeze. Execute all four arms for 16 new trials with independent input
seed 9199. The 24 original UTF-8 prompt streams follow on ABI 6, with
four timed steps per profile and one extra matched warmup. These
windows never contribute to calibration. Check every event digest
and window boundary across all four arms and retain every timing.

The recorded crossover verified 3,816 more updates, including warmups
and historical prefixes. All 288 timed windows passed both affinity
observations and restoration. Both eight-trial calibrations selected the
resident route on separate L2 groups. On the width-96 model, moving only
the worker while retaining the resident program lowered 16-step medians
from 275.572 to 193.335 ms. The paired ratio reached 1.378× with 16 wins
in 16 trials. At fixed separate placement, reusing the program yielded
1.076× with 14 wins in 16. In contrast, the width-32 model showed
1.206× from placement alone and 1.435× from resident execution at
separate placement. The latter supports the concern that falling back
to lowering on that shape was costly.

The width-96 four-step prompt panel failed to reproduce the longer
resident result. Placement won only 12 of 24 pairs with a median paired
ratio of 1.045×. Retain the high-latency observations, including the
368.214 ms Odia window. One window per profile cannot separate script
effects from scheduling noise. Recalibrate at each horizon before using
a fixed placement in the guarded service.

## Reproduction

Run from the Phase 4 BCIR checkout. Set STUDY to this directory.
The [portable replay](check.py) needs only Python, the toolkit and
the neighboring Phase 3 study. It recalculates prices, trajectory
agreement, prefix and program digests, profile coverage, objective
arithmetic, worker counts, invalidations and all published tables.

~~~sh
python -B -m unittest database.tests.test_intel_phase4_stream
python -I -B "$STUDY/check.py"
python -I -B "$STUDY/affinity_check.py"
~~~

For a new measurement use a disposable Modular AI tree. Set BRANCH877
to the clean [pinned checkout](../../bcir-intel-phase2/HAM.md).
Use one local job, GCC and a matching Linux Intel guest with at most
two compute workers. These commands replace the result files and tables.

~~~sh
work=$(mktemp -d)
python -I -B "$STUDY/measure.py" "$BRANCH877" "$work"
python -I -B "$STUDY/check.py" --write-tables
python -I -B "$STUDY/affinity.py" "$BRANCH877" "$work"
python -I -B "$STUDY/affinity_check.py" --write-tables
~~~

The published run supplied `--reuse` with the original Phase 3 scratch
directory and verified the native library hashes before loading them.
The default rebuilds the libraries with the trainer's own build command.
