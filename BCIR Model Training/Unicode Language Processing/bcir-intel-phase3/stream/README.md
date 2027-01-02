# Intel driver Phase 3 · StreamPack reuse and KV layout

Read the [results](RESULTS.md), [protocol](PLAN.md), [native ABI 5 samples](main.json),
[isolated ABI 6 samples](877.json), [layout samples](layout.json) and
[follow-up preparation diagnostic](diagnostic.json).
The [portable audit](check.py) recalculates choices, coverage and trajectory
agreement from saved rows. It never loads a native binary.

## Two independent costs

A native trainer can lower a StreamPack and its execution plan before every
update, or retain the verified program. A reader can fetch one head from a
token-major KV image, or copy that head to a contiguous buffer to reuse it.
Both decisions have a one-off cost. The native program needs validity checks.
The KV reader needs a copy. The experiments measure them separately.

Each price applies to one workload. Let A and B be paired per-use times for
the existing and reusable paths. Let S be the additional setup time per
window. Require B to win at least three quarters of the pairs and the median
of A/B to reach 1.05. Take the lower quartile of A−B as G, the third
smallest of nine observations. If G is positive, the minimum count is
floor(median(S)/G) + 1. A tie stays on the original path. This is a
conservative pricing heuristic. The held-out run measures the actual cost
of the resulting policy, including its branches and bookkeeping.

### What K_BCIR plans

The native experiment reuses the recorded [Phase 2 HAM profile](../../bcir-intel-phase2/ham_profile.json)
only after checking a matching guest fingerprint. The guest reports family
6, model 207, stepping 2, logical CPUs 0–2 and quota equivalent to two CPUs.
The L2 sharing groups are {0,1} and {2}. The 64-byte line and cache sizes
come from Linux. The [Linux affinity interface](https://man7.org/linux/man-pages/man2/sched_setaffinity.2.html)
describes where the OS can schedule these tasks. The virtual topology gives
no guarantee of physical placement.

| Probe | Working set | Reported capacity | Stream time Q8 | Dependent latency Q8 |
|---|---:|---:|---:|---:|
| L1 data | 32 KiB | 48 KiB | 14 | 3 |
| L2 | 1 MiB | 2 MiB | 29 | 10 |
| Shared L3 | 16 MiB | 260 MiB | 151 | 69 |
| Large reference | 512 MiB | — | 256 | 256 |

The lower Q8 numbers indicate lower per-use cost. The two columns use
distinct experiments. The [Intel Memory Latency Checker overview](https://www.intel.com/content/www/us/en/developer/articles/tool/intelr-memory-latency-checker.html)
also distinguishes streaming bandwidth and random latency. All prices here
come from BCIR's [#860 probes](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/860).
The target retains the seeded absolute cycle constants and uses the
previously observed gather-to-stream ratio of 18. This phase tests the
effect of reuse with those prices held fixed. It cannot attribute a gain
to changing K_BCIR's cost constants.

For each shape, the trainer specifies its own decisions and operand
lifetimes. The Python planner uses the measured target, places temporary
values, hydrates GEM and emits StreamPack and ExecutionPlanV1. The trainer
checks the C-lowered words against the placed program. HAM verifies the
resource dependency order and a 1 MiB ledger for the pack, plan and
program bytes. The ledger excludes weights, temporary tensors, Python
objects, optimizer state and the optional KV image. A verified RAM budget
does not reserve hardware cache space. Every program invocation still
passes the C runtime's validation.

### What invalidates execution

An exclusive caller submits a fully materialized tuple of updates to one
trainer. The active window checks the application schema, generation,
weight revision, placement revision and optional complete external
resource generations, including changes below unchanged maxima. It
also checks the optimizer and group table, trainer decisions, pool,
guest topology, actual weight digest and current step. The trainer
owns every update inside the window. After completion the driver
records the new weights and step. An unexpected change or a failed
transaction discards the prepared program. A partial update may already
have committed. There is no automatic retry.

A caller must advance revisions for external changes, including loads
of optimizer moments outside this trainer. Membership in the same process
does not give concurrent writers a safe mutation point. Invalidation
tests run before the next update and time explicit rebuilding from a
restored model. The live affinity check narrows the calling thread's mask
temporarily, with no training step during the change.

### Native controls

[BCIR #877](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/877)
merged into an experimental branch. Its actual ABI 6 decoder runs in a
separate process. Main uses ABI 5. Only compare methods within an ABI
and shape. The synthetic inputs give execution evidence, with no new
language-accuracy claim.

For each shape, three equally initialized trainers run serially. The first
lowers on every step. The second uses the direct Phase 2 resident program.
The third uses the guarded Phase 3 window. All use FP32 v1 and AdamW.
The ABI 6 arm uses its native mixer groups. The compact model has three
layers at width 32. The larger one has six layers at width 96. Its mixed
order is MPK, wedge, MPK, GQA, MPK, wedge.

Nine matched calibration steps compare per-step lowering and resident
execution. A separate measurement charges one verification and one
post-window weight digest. The common preparation timer starts after
the initial arena sizing and trainer creation. It includes planning,
lowering, word comparison, HAM verification and the initial weight
stamp. The controls consume the already prepared artifacts. The window
timer includes validity checking and refreshed state. State hashing
for the independent comparison runs outside all timers.

In five rounds of fresh input, window lengths 1, 4 and 16 appear once
per round in shuffled order. Each trial shuffles the three methods.
Check the entire event sequence, then compare weights, gradients, both
AdamW moments and powers, loss, gradient norm and step at each boundary.
The two shapes shared with Phase 2 under each ABI must also match the
archived initial nine state digests exactly. The Phase 2 comparison uses
the route selected in that study, remeasured on this run. Ratios are
medians of matched wall-time ratios.

Four independent Python codec fixtures test identical round trips
through the canonical v1, pipelined v2, channel-aware v3 and generation-
carrying v4 StreamPack schemas. The actual native program keeps its own
generation vector and wire version. The codec sweep alone cannot certify
native training on an older schema.

### KV reader

The reader borrows immutable bytes in token, head, channel order.
The converted path uses a strided
[Python memoryview](https://docs.python.org/3/library/stdtypes.html#memoryview.tobytes)
to copy only the requested head into a contiguous byte string. One entry
fits under the caller's extra-byte budget. The cache key includes reader
identity, layout, head, epochs and observed affinity. The image must also
be the very same immutable object. The caller owns the original bytes.

The [adapter](read.c) reuses #860's CPUID and XCR0 gate and original
kernels. Each object uses the original build options plus position-
independent code. The first allowed CPU executes one head beginning at
offset zero. Data are exact integer-valued FP32 samples with a changing
active element per line. The independent oracle checks the order of every
byte and the sum. Development repeats short loops to reduce timer noise.
A separate input supplies five held-out rounds at 1, 4, 16 and 64 reads.

The direct path reads strided slices. The forced path copies once then
reads contiguously. The priced path chooses between them. Every held-out
window starts with an empty layout cache and includes any conversion.
Phase 2's advice concerned a read-only layout. Charging a copy here
estimates the cost of applying that advice to an existing token-major
image. No measured ratio covers attention scores, appends, concurrent
updates, full multi-head traversal or model-wide token throughput.

## Follow-up to the preparation anomaly

The uninstrumented #877 runs exposed a preparation outlier at length
eight. [diagnose.py](diagnose.py) samples one new preparation each at
lengths eight and 128 using a 5 ms process CPU timer on Linux. It records
the unchanged exact solver's expansion counts, lower bound, resulting
extent and offset digest for both invocations. The sampler covers arena
sizing and program construction. Its timings include instrumentation
overhead. After recording the original program, the diagnostic replays
any partition requiring search at three smaller budgets. It never uses
those alternate layouts for training. This is an exploratory analysis
outside the frozen policy selection and timing rounds.

## Reproduction

Run from the Phase 3 BCIR source checkout on a matching Linux Intel
guest. Set STUDY to this directory in a disposable Modular AI tree and
retain the adjacent Phase 2 study files. The independent audit needs
only Python and the source files. To repeat measurements, use GCC and
the [pinned #877 checkout instructions](../../bcir-intel-phase2/HAM.md).
Use one local job at a time with up to two compute workers.

~~~sh
python -B "$STUDY/check.py"
python -B "$STUDY/check.py" --table
python -B -m unittest database.tests.test_intel_stream
work=$(mktemp -d)
python -B "$STUDY/measure.py" "$BRANCH877" "$work"
python -I -B "$STUDY/diagnose.py" "$BRANCH877" "$work"
python -B "$STUDY/check.py" --table
~~~

The measurement script replaces the three main study JSON files. Its
`--stage main`, `--stage 877` and `--stage layout` switches run an
individual stage. Rerun the diagnostic after replacing the ABI 6
library or data. To use another host, first measure and validate that
host's Phase 2 profile in its own study checkout.
