# A hardware path and a teacher experiment

The current reader is a supervised classifier over typed cues. It has a
quantity branch, a role branch, evidence attention and polarity. There is
no general dense transformer FFN here. No retained factual graph or text
can be inferred from the size of these tensors. The registry, text and
index have their own working sets.

## 1. Separate proof obligations from fast math

A useful compilation unit is a batch of already admitted candidate row
IDs with a snapshot digest and validity mask. The planner has to know
whether the consumer observes existence, counts, order, source spans,
probabilities or only the final class. An implementation may stop after
a positive hit for pure existence. A conflict veto still needs complete
negative evidence over all admitted competing values. Streaming top-k
requires stable tie order and a proof of the ignored tail. Re-run
authorization and the evidence check at release. Never let an accelerator
choose the authority, watermark or relevant revision.

For the restricted one-candidate evidence request, retain the six-state
table keyed by the checkpoint digest, feature schema, floating-point
contract and permitted observable. Discard it on weight changes. A batch
with two candidate slots, a role request or a different feature schema
must take its reference path. Preserve probabilities and selected evidence
if a caller needs them. A separate class-only table would be legal only
under an explicit class-only contract.

## 2. Budget tiles from the live working set

A 128-component Q15 vector costs 256 bytes per provider. Dense and
structured together need 512 bytes per scanned row. The third lexical
space is present on disk but is outside this hybrid scan. With 64 rows
these payloads are 32 KiB active and 48 KiB stored. Neither number includes
row metadata, cache associativity, query vectors, text, Python objects or
the rest of the process.

A conservative starting model reserves one half of L1 data capacity.
Charge 512 bytes per query vector pair, 16 bytes per temporary request
frame, 24 bytes for three class and three source probabilities, and
512 plus a provisional 64 bytes of masks, row IDs and score scratch per
scanned row. Use a 64-byte aligned 144-byte table (192-byte provision).
For eight simultaneous queries the capacity equation in bytes is

    B = 192 + 8 × (512 + 16 + 24) + rows × (512 + 64)

With 32 KiB L1 data this leaves at most 20 rows under the half-cache
budget. A 16-row first probe uses 13,824 bytes. With 48 KiB L1 data it
allows 34 rows. A 32-row probe uses 23,040 bytes. Profile neighboring
shapes, varying query count, fan-out, alignment, overlap, skew, SMT and
working sets exceeding L2. These are lower-bound payload estimates.
A network hop, an additional projection or a variable-width text buffer
invalidates this accounting. A later real FFN needs a fresh tile budget.

Use L2 for the next posting tile, query-local dictionaries and current
snapshot metadata. Prepack read-mostly hot tables, group by revision,
and test a frequency-selected hot set with disjoint time windows for
profiling and evaluation. Nominal LLC size on a VM says little about how
much a process can retain. Page locking affects paging. It cannot ensure
LLC residency. Cache allocation features, when present, partition capacity
without guaranteeing a hit. Report cold, warmed, interference and tail
latency separately. Use counters for misses, bandwidth, retired operations
and stalls on a host with access. Record migrations and frequency changes.

## 3. Gather only what the next operation consumes

Validate byte order, frame length, offsets, revision, row mask and alignment
before creating bounded views. Use batch-local IDs or validated offsets
instead of persisting process addresses. Coalesce requests by page where
observable order can be restored. Keep the original ordered selection and
byte pins alongside any permutation. Measure packing, allocation and copy
costs. A view sharing its backing buffer proves only that one boundary.

For the next implementation, keep weights and top-k accumulators local
while streaming authorized codes in fixed-size chunks. Compare scalar,
AVX2, AVX-512 and an independent native ARM path on supported hosts.
Use a safe scalar tail and a widened, bounded distance accumulator. Verify
all score ties, FP rounding, overflow and null states against the portable
reference. Check actual generated instructions and spills. A branch-free
math loop can still be slower if pointer gathers miss, masking wastes
lanes, a larger vector path changes frequency or the tile evicts its own
index. Stop fusion at ranking, authorization or provenance dependencies
that require a complete pass. Never infer zero DRAM traffic from capacity.

## 4. Teach decisions and verify corrections

[The public critic exercise](curriculum.py) compares observable query
fields, a captured byte span, the selected evidence slot and a released
class with independently computed expected events on controlled development
examples. It uses a deterministic reference. The injected errors are
deliberate unit tests. The counts say nothing about a learned teacher's
accuracy. No teacher model, alignment training or parameter update is part
of this run.

Use a separate training-only store for a future teacher. A useful lesson
has two closely matched inputs and an independently checkable difference.
For a date error, reverse sentence order and keep event dates fixed.
For a relation error, use the same two names for a job and a residence.
For support, change only an assertion's revision or inject a contradictory
row below the ranked cutoff. For pronouns, pair an unresolved antecedent
with a version containing one explicit actor. Add unambiguous positives
to prevent the critic rewarding universal refusal.

1. Generate proposals on training-only sources, stratified by error reason,
   language, revision and number of facts. Keep immutable author, source,
   license, generation, family, validation and teacher-version commitments.
2. Replay the student's query and evidence through the trusted database.
   Score only observable events. Never grant a lesson on teacher confidence
   alone. Require independent adjudication on ambiguous natural prose.
   Preserve rejected examples with a reason, outside training.
3. Allow multiple equally valid spans, aliases or legal plans. Compare the
   total probability of the permitted set. Penalizing every trajectory
   except the teacher's would erase the evaluation freedom under study.
4. With the same student, initialization, token budget, order and three
   seeds, compare a supervised control, logits-only, verified lessons,
   and lessons plus event supervision. Track training compute and teacher
   cost separately. Include a no-teacher control and a no-evidence control.
5. One candidate objective is task cross-entropy plus weighted negative log
   probabilities for the accepted route set and the evidence set, with an
   optional ranking loss on hard negatives. Mask unavailable annotations.
   Hard lookups are discrete. Use supervised route labels or a separately
   controlled reward experiment. Never backpropagate through policy checks.

Choose weights and thresholds on development families only. Lock a fresh
independently annotated test with unseen authors and constructions. Report
binding accuracy, evidence precision and recall, supported-answer coverage,
calibration, null recall, unsupported responses, worst previous-task loss,
bytes processed and p95 per verified answer. Train changes to the query
router separately from changes to the index. Logit matching can be useful.
Whether event supervision uses a fixed parameter budget better is an
empirical question.
