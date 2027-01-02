# Phase 3 protected evidence service

[paired.py](paired.py) keeps the Phase 2 readers, evidence features, lesson
grammar and chosen Q15 implementation fixed. The experimental driver is
opt-in through `intel_driver.phase3.evidence.evaluate`. The reference API,
trusted service boundary and ordinary BCIR defaults are unchanged.

## What is factored

Each call can share three kinds of work. No retained object crosses a call.

* **Shared inputs.** Bind native query packs once per admitted set. Recompute
  both physical rankings. Bind a DER layout once, then require a fresh
  equivalent typed decision, candidate list, scan charges and first result
  before writing the second set of envelopes. Preserve the original
  per-key receipt times.
* **Ranked rows.** Validate and encode the integer and fixed-width score
  header once per distinct fetched row. Locate the eight score octets by
  their schema tag and length. Supply every fresh score in order, rebuilding
  the ranking length, input address, outer length and record digest. The
  first record of both passes must agree with the generic canonical example.
* **Dense queries.** The original provider gives each of 128 features a
  contribution of +1 or −1 per character bigram position. Accumulate the
  low bit of each digest octet in a separate 16-bit lane of a Python
  integer. With N positions and C positives the exact signed sum is
  2C − N. N must be below 65,536, so carries cannot cross lanes. Apply the
  original integer square root and Q15 floor division. A per-batch table
  stores at most 2,048 distinct bigram words. Repeated occurrences always
  count again. The first key in every batch also runs the original encoder
  as a differential check.

The immutable parts are useful only within a validated scope. All nine
live checks, both physical fetches, both planning calls and the final
publication guard remain in place for supported batches. The registry
still verifies journal bytes and row contents. Evidence matching and
conflict detection cover the entire admitted set. Release still checks
the original capture, exact NFC pair and cited span. Any replay difference
vetoes the request. Altering an unselected row can change conflict status,
so replacing the facts tuple also vetoes the request.

The code follows BCIR's [Phase 2 contract](../../bcir-intel-phase2/README.md)
and [ITU-T X.690](https://www.itu.int/rec/T-REC-X.690-202102-I/en) sections
8.1, 8.14 and 10.1. [Boncz et al., CIDR 2005](https://www.cidrdb.org/cidr2005/papers/P19.pdf)
give context for sharing execution work over batches. The lane reduction
here uses Python integer arithmetic. Its timing includes Python overhead.

## Comparison and audit

The `phase2` arm reruns the previous executor. `shared` adds the first
optimization above, `rows` adds the second, and `phase3` uses all three.
The intermediate arms keep the new first-key check and substitute the
original dense provider for that check and all other keys. The harness
switches trusted runtime adapters outside the timed call. Service time
includes the two protected passes, feature preparation, reader and release.
Compilation, initial table construction and catalog creation are separate.

One first call per newly constructed catalog and five warm calls per arm
run in shuffled order within each profile and workload. The first call
does not imply an evicted OS page cache. Check every timed result, including
observed proofs, proposed and released answers and confidences. For warm
ratios, divide total baseline time by total candidate time and resample
24 whole paired profiles 10,000 times. The p99 is the nearest rank among
120 warm batches per arm and workload. The intervals describe this workload
on this host. The successive effects depend on ablation order.

The [timing trials](evaluation/time.json) and [profile pairs](evaluation/profiles.csv)
are independent of the [development operation counts](evaluation/operations.json).
The latter also preserve separate worker interleavings for revocation,
replacement and withdrawal of training approval. Withdrawal changes the
registry head even when retrieval permission continues. Three lifecycle
checks run with native and portable scans on each profile.

The [scores](evaluation/scores.json) retain the separate verified and
unverified panels. The [frozen replay](evaluation/regression.json),
[correction and revocation replay](evaluation/memory.json) and
[temporal extension](evaluation/temporal-scores.json) use distinct
measurements. Count each reader separately. Repeated seeds observe the
same questions. Never treat the repaired temporal questions as a new
unseen panel or revision retention as a test of weight forgetting.

## Reproduce

Run from an assembled BCIR checkout. Use the historical inputs and
environment from the [Phase 2 guide](../../bcir-intel-phase2/REPRODUCE.md).
Set `STUDY` to the directory containing this file and use a private,
disposable `WORK` outside the checkouts. The full command writes study
evidence, so use a working copy. It checks the compiler, topology,
original kernel calibration and binary digest first.

~~~sh
python "$STUDY/paired.py" full --work "$WORK" --catalog "$CATALOG" \
  --sealed "$SEALED" --anchored "$ANCHOR"
~~~

Individual steps are `verify`, `time`, `regression`, `memory`, `transfer`
and `temporal`, in that order. Transfer requires the regression and
revision outputs. Temporal replay uses the transfer trace in the same
scratch directory. Keep the sealed panels and trace outside both repos.

For public development parity and a portable archive audit, respectively,
run the following commands. The latter uses no native code or sealed input.

~~~sh
python "$STUDY/paired.py" public --work "$WORK"
python "$STUDY/paired.py" check
~~~

## Results on the matched guest

The [kernel record](evaluation/kernel.json) pins the original GCC 14.2
binary with 16-row VNNI scanning. The same code produced all four arms.
The [raw rows](evaluation/time.json) contain 1,152 timed calls, including
the first call in each cell. Each arm has 2,715 warm frozen questions
and 3,600 warm transfer questions. Per-question time uses summed wall
time divided by question count. Percentiles refer to whole batches.

| Workload | Plan | Questions/s | μs/question | p50 ms | p95 ms | p99 ms | Maximum ms |
|---|---|---:|---:|---:|---:|---:|---:|
| Frozen | Phase 2 | 1,682.64 | 594.31 | 13.21 | 15.49 | 19.45 | 21.54 |
| Frozen | Shared | 2,025.54 | 493.69 | 11.03 | 12.55 | 14.12 | 16.95 |
| Frozen | Rows | 2,363.54 | 423.09 | 9.37 | 11.11 | 12.28 | 12.66 |
| Frozen | Phase 3 | 2,680.37 | 373.08 | 8.27 | 9.50 | 14.29 | 16.52 |
| Transfer | Phase 2 | 1,578.56 | 633.49 | 17.16 | 21.87 | 29.85 | 166.84 |
| Transfer | Shared | 1,896.31 | 527.34 | 14.94 | 20.73 | 24.71 | 33.69 |
| Transfer | Rows | 2,220.41 | 450.37 | 13.02 | 15.72 | 21.27 | 22.11 |
| Transfer | Phase 3 | 2,651.42 | 377.16 | 10.82 | 13.76 | 16.63 | 18.50 |

Phase 3 reduced warm wall time on all 24 profiles in both workloads.
[Paired intervals](evaluation/ratios.csv) put frozen speedup at 1.593×
(1.549–1.629) and transfer at 1.680× (1.546–1.925). The largest transfer
observation deserves attention. Phase 2 spent 166.84 ms on the fifth
warm Gurmukhi repeat, of which 158.13 ms occurred before the model hook
and 1.48 ms in the two measured scans combined. The wall clock cannot
identify the cause. Removing that repeat from **both** plans as a
sensitivity check gives 1.569×. The primary analysis retains every sample.
The frozen p99 increased from 12.28 to 14.29 ms in the final increment,
even though its median improved. Treat these tail estimates as provisional.

On the first call, throughput rose from 1,627.2 to 2,527.8 questions/s
on frozen and 1,664.8 to 2,536.9 on transfer. Setup time is preserved
separately in the [timing table](evaluation/times.csv).

### Where time changed

| Successive addition | Frozen μs saved per question | Share | Transfer μs saved per question | Share |
|---|---:|---:|---:|---:|
| Share inputs and bind one template | 100.61 | 45.48% | 106.15 | 41.41% |
| Emit variable rankings from row prefixes | 70.60 | 31.91% | 76.97 | 30.03% |
| Accumulate dense signs in parallel | 50.01 | 22.61% | 73.21 | 28.56% |

The first increment cuts work on the second pass. Frozen post-prediction
verification fell from 249.10 to 153.32 μs/question. The second brings
it to 100.85 μs. The final increment affected the initial lookup most,
from 308.76 to 256.71 μs. The frozen model hook stayed within 6.45–6.94
μs across the four arms. The final plan reduced wall time per question
by 37.22% on frozen and 40.46% on transfer. The transfer outlier inflates
the first increment's attribution.

Across the 48 instrumented development batches, the number of packs fell
from 240 to 120 and full generic template encodings fell from 96 to 48.
Both endpoints made 240 physical native calls, reconstructed 1,472
envelopes, checked live scope 432 times and fetched 96 times. The
measured scan span includes packing, foreign calls and result conversion.
It overlaps initial lookup and post-prediction verification, so adding
it to them would count work twice.

### Held outcomes

The three readers at seeds 101, 202 and 303 gave identical totals on
these panels. The table reports one reader. Accuracy credits correct
abstentions on explicitly unanswerable questions. Every row below had
zero unsupported releases. The transfer scores, paired comparisons,
diagnostics, temporal scores and [DER ledger](evaluation/verified.der)
matched Phase 2 byte for byte.

| Panel and arm | Correct | Accuracy | Abstentions | Refused answerable |
|---|---:|---:|---:|---:|
| Frozen regression | 36,720 / 36,720 | 100% | 9,837 | 0 |
| Corrected transfer, text | 71,040 / 72,000 | 98.67% | 20,160 | 960 |
| Corrected transfer, supplied slots | 72,000 / 72,000 | 100% | 19,200 | 0 |
| Same transfer, composed repair | 72,000 / 72,000 | 100% | 19,200 | 0 |
| Temporal controls, composed | 52,800 / 57,600 | 91.67% | 24,000 | 4,800 |
| Dateline questions, composed | 3,072 / 3,072 | 100% | 768 | 0 |

The 960 known misses reappear when the original text adapter runs. The
inherited compositional grammar repairs them. Its refusal of 4,800
answerable control questions is a separate limitation. These are replays
of existing material. Faster execution alone changed none of the decisions.

The 4,800 revision sequences retained all unaffected answers. Of 14,400
stale-proof attempts, none succeeded. Revocation left no visible facts.
All 144 in-flight expiry, revocation and replacement checks passed, as
did all three interleaved writer checks.
