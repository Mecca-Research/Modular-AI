# Pre-fusion generalization and evidence execution

This study asks how far a frozen evidence reader transfers, which database
operations can be shared, and what to test first on an Intel host. Start
with [the protocol](PROTOCOL.md), [the paper experiment](EXECUTION.md),
[the Intel measurements](INTEL.md) or [prior model runs](CROSS_REFERENCE.md).
The separate Intel language-model training jobs never see these semantic
evaluation items or alter the readers.

## What transferred

These are verified answers **per seed**. All three step-640 balanced
readers from [the grounding study](../bcir-semantic-grounding) agree on
these totals. Each of 24 script profiles contributes 200 held worlds.
Questions and prose are English. The scripts supply identifiers. Repeated
prose is clustered by its 200 source biographies. Neither a fluency claim
nor an age or education score follows from this controlled task.

| Task and route | Correct | Accuracy | Abstentions | Answerable refusals |
|---|---:|---:|---:|---:|
| 57 prior panels, frozen replay | 36,720 / 36,720 | 100% | 9,837 | 0 |
| New tasks, unchanged question grammar | 19,200 / 72,000 | 26.67% | 72,000 | 52,800 |
| New tasks, query fields supplied | 72,000 / 72,000 | 100% | 19,200 | 0 |
| New tasks, text only, first observation | 70,824 / 72,000 | 98.37% | 20,376 | 1,176 |
| New tasks, text only, corrected inputs | 71,040 / 72,000 | 98.67% | 20,160 | 960 |

The unchanged parser refused every unfamiliar question. Its correct
outputs are the required nulls. With supplied fields the passage still
needs parsing, retrieval and proof. The extended text parser recovered
56,640 of 57,600 temporal answers including nulls and 14,400 of 14,400
prose answers. It declined the 960 unfamiliar residence questions
using “made ... their home”. Temporal yes recall was 96%, no and null
recall 100%. The paired text-minus-fields gap on time questions was
−1.67 percentage points (family bootstrap interval −1.77 to −1.56).
No wrong definite response, unsupported answer on a null or definite
release from empty evidence was observed. This result depends on the
controlled grammar, schema and proof rules. Reader weights never changed.

**Post-observation correction.** A fixture branch changed the sense of
288 prompts. Of 1,248 original extraction misses, 72 required a null. [The amendment](AMENDMENT.md) records the exact repair
and paired checks. The revised score reuses the same holdout. Keep the
[first observation](test/panels.csv) alongside [the corrected analysis](corrected/panels.csv).
No label, threshold, adapter or model changed. The [source notes](SOURCES.md)
explain the silver prose labels and missing independent human review.

### Retention

Original decisions, proposals, slots and proofs replayed unchanged.
Worst prior panel loss was 0 percentage points. In 4,800 update sequences
each reader retained all prior correct answers after unrelated writes,
followed all 4,800 corrections, and refused all 4,800 revoked answers.
All 14,400 stale-proof checks rejected the superseded proof. In-flight
expiry, replacement and revocation stopped release on each of four plans.
These are interference controls on frozen weights. Learning-related
forgetting still needs a before-and-after training experiment.

## What got faster

Paired Python CPU timings from 1,152 calls cover four plans, 24 profiles,
two workloads, one first call and five subsequent calls per cell. Timing
starts after field extraction, through verified release. It excludes
registry setup. The paired subset uses the original inputs. Each plan
receives the same requests, order, registry and weights. Decisions,
confidences and citations had to agree. Throughput counts input questions,
including any unparsed ones. Setup and first calls are in
[the raw trials](test/benchmark.json).

| Warm panel | Scalar → indexed questions/s | Batch p95 ms | Total time ratio | 95% interval |
|---|---:|---:|---:|---:|
| Frozen | 91.44 → 147.63 | 279.47 → 171.02 | 1.614× | 1.586–1.649 |
| Transfer | 92.38 → 156.45 | 365.58 → 210.61 | 1.694× | 1.672–1.718 |

Ratios divide totals on this host. [Intervals](test/timing_intervals.csv)
resample whole profiles 10,000 times. They describe these workloads and
exclude cross-host variation. Indexed won against scalar on all 24.
Sharing supported verification keys achieved 1.360× and 1.411×. Replaying
the existing DER envelope with fresh authority added about 1.169× in
each workload. Isolating the grouped conflict test gave **1.015×**
(14/24 wins, 1.002–1.031) and **1.026×** (18/24, 1.013–1.042).
That last comparison is the direct service-level evidence for the
paper-inspired rewrite. The larger gain includes both earlier changes.

Lookup took 74.00% and verification 24.73% of indexed transfer time.
Reader inference took 0.59%. Preserve full-domain conflict checks and
measure vector scoring, decoding and registry access separately next.
A faster reader alone has little effect on the whole request.

## What the paper contributes

[Evaluation freedom](EXECUTION.md) separates an observable from the
intermediate witnesses used to compute it. For a Boolean existence query,
short circuit or probe an index. For a bag count, multiply matching group
multiplicities and sum. A positive support bit loses information for counts,
rank and provenance. All 14,641 small bag pairs and 1,089 connective cases
passed. Naively squashing counts changed 12,999 answers. Across 960 timed
shapes, the best method varied with cardinality, duplicates and hit position.
The estimated size table was close to a fixed hash method on the other
12 scripts. Keep the scalar contract and K_BCIR cost model. The experiment
does not justify a universal switch. See [the microstudy](test/projections.json.gz).

## Separate development probes

All 11,520 measured reader configurations matched the reference. For a
single evidence slot, six reachable states need only 144 bytes of FP32
output tables per checkpoint. At 120 requests, table lookup achieved
4.58× versus full reader computation on prepared input and 2.82× including
frame construction. Frame packing still allocates. This component benchmark
excludes database work. The [cache protocol](CACHE_PROTOCOL.md) and
[hardware plan](NEXT_STEPS.md) describe its limits.

A deterministic development critic accepted 6,912 observed events and
caught all 41,472 deliberately corrupted variants. It exercises feedback
on query selection, support and release. A learned teacher, student updates
and genuine out-of-domain lesson transfer remain untested.

## Files and review

* [Reproduction](REPRODUCE.md) covers the public audit, private replay and
  separate full-model schedule. [Manifest](manifest.json) binds the release
  and the toolkit. The CI audit never needs held item text or an Intel host.
* [Development](dev/), [first observations](test/) and [correction](corrected/)
  retain separate score tables, paired intervals and DER ledgers. A row in
  a table represents one script, skill, route, seed and verification stage.
  Do not pool seeds as extra items.
* [Intel cells](intel/cells.csv), [model records](intel/training/),
  [PR map](history.csv) and [archive sections](full_runs.csv) keep measured
  results and historical controls available for the next driver experiment.
