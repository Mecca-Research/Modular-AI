# Registered comparison before kernel fusion

## Frozen reference

Use the final balanced number-anchored readers from Modular AI #295,
step 640, seeds 101, 202 and 303. Preserve all earlier arms. No fitting,
decoding changes or selection on test results. Bind the public source
files, checkpoints and sealed inputs by digest. Recompute all 57 old
panels. Compare each prediction and citation with the original trace.
Compare orthography and every script's input stream to scalar reference
encoding. Report the maximum positive accuracy loss per seed over all
original panels and separately count correct releases lost after an
unrelated source edit. A frozen-weight comparison measures interference
from execution and adapters. It cannot measure forgetting due to training.

## Fresh questions

[Input commitments](inputs.json) cover 8 public development and 200
held worlds per script. Never treat 24 uses of a single source passage
as independent prose. Per world use twelve controlled questions about
simultaneous residence and employment, coordinated predicates with
omitted subjects, date order, corrections, negation, absence, ambiguous
reference and conflicts. A subject can have one value per relation and
date. Only the latest applicable dated assertion can answer. Tied
different values are unresolved. Query ordering and document ordering
vary. Include an unfamiliar test question construction.

Use three additional questions per world about the **printed birth
locality** in independently written English prose. The title of the entry
supplies the implicit subject. A script identifier locates the record.
No translation is implied. These are transcription questions, including
the town named after "near". They do not assert modern geographical facts.
See [Sources](SOURCES.md) for sampling, authorship and review limits.

Measure three routes on exactly these items.

1. Frozen grammar with its original slot checks. Record out-of-domain
   questions as abstentions, including parser exceptions. Distinguish
   coverage from accuracy. This control gets no vocabulary extension.
2. Supply the four unlabelled query fields including time and polarity.
   Parse the retrieved passage independently of the proposed answer.
3. Give the extractor only the question text. Derive all fields or refuse.
   Measure exact field-tuple match, no parse and incorrect parse separately.
   The scoring code alone compares extracted fields with annotations.

Use the same frozen heads for all applicable questions. Route just the
evidence cues to the reader. Count raw and verified decisions separately.
Retain a negative control with no evidence. The parser and the single-value
contract do substantive work. No claim of general language comprehension.
Report confusion, accuracy, macro F1, answerable refusal, null refusal,
unsupported definite responses on nulls and separate yes/no recalls.
Use per-seed per-panel thresholds from the semantic study, including at
least 200 families, accuracy and both recalls at least 85%, unsupported
under 5%, prior loss at most two percentage points and exact parity.
Require zero answers with no evidence. Compare arms with matched correctness
averaged over seeds before 1,000 whole-family percentile bootstrap draws
(seed 719). Cluster repeated prose by source across scripts. These intervals
are descriptive. Human review of new annotations remains a separate gate.

Reopen a protected registry before each of four steps. Insert, edit an
unrelated record, correct the answer and revoke. Require at least 85%
correct for the first three steps, at most two points loss after an
unrelated edit, no stale proof accepted and no answer after revocation.

## Execution and evaluation freedom

Use a single CPU thread. Execute all four plans with the same raw bytes,
order, generation, questions and three frozen models. Compare the complete
decisions including observed values, citations and envelope digests before
reporting timing. Use indexed execution on the full evaluation. Compare
all plans on a fixed subset of the frozen binding task and new workload
for each script. Give each plan one first call then five interleaved warm
rounds with deterministic shuffled order. Track setup separately. Report
paired wall-time ratios, p50 and p95 batch latency, throughput, model time,
cache reuse and process peak RSS if available. First call means new batch,
not a cold CPU or OS. Time the complete old replay separately. Never divide
historical wall time by a fresh run as a controlled speed comparison.

Test equations 7, 11 and 14 of Gatterbauer (arXiv 2612.50641v1) separately
from envelope and verification changes. Compare explicit occurrence counts,
K_BCIR posting products, existence loops and hash semijoins. Include
duplicates, no overlap, early and late matches. Compare automatic plan
selection with each eligible fixed plan. Time setup and execution separately.
A rewrite is eligible only with zero mismatches on the corresponding
observable. A candidate for a native experiment should win on matched
inputs without a correctness, refusal, retention or access regression.
Report losses too. No kernel, hardware optimum or new default is authorized
by this experiment.

### Timing detail fixed before development

For each script, use the largest repeated frozen binding batch, resolving
ties by order, and the first two fresh worlds. Every plan gets its own
registry for these identical captures. The timed interval starts with an
already extracted request and includes lookup through release. In the full
transfer run, pool identical requests across routes after each arm binds
its own fields. Empty input gets the supplied questions and no assertions.

For projected joins, use 1, 4, 16, 64 and 256 distinct keys per side with
one or eight copies per key. Test first-only, last-only, absent and complete
overlap. Eleven interleaved rounds per cell. Compare exact count with an
explicit occurrence loop through 64 groups. For larger inputs retain a
linear occurrence oracle. The advisory per-size plan table minimizes the
sum of cell median times on even-indexed scripts in the frozen list.
Evaluate on odd-indexed scripts. It may inspect group count alone.
Compare with the analytic K_BCIR cost choice, fixed plans and the best
measured eligible plan per cell. This is a retrospective cost estimate
from measured plans. It excludes dispatch and cannot establish a deployed
speedup. Report platform and timing scope explicitly.
