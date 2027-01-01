# Pre-fusion semantic grounding v1

Freeze the files in `freeze.json` before any fits. Commit the fitted states
and development results before running test inference. Archive all seeds
and conditions, even failed gates. Use CPU FP32 with one Torch thread,
deterministic algorithms and no new native kernels. The original six arms
remain unchanged. The new system has more structure and supervision.
A difference from D is a system comparison. Only the order comparison
matches the model, initialization and training exposure.

## Populations

* Reuse all 7,920 original test items as a regression set. Earlier results
  and this synthetic grammar are known. Replay the three frozen D readers
  and require all 99 original final confusion matrices to agree. Also
  preserve D's published stage endpoints. Test exact script and category
  routing with zero learned calls across 24 profiles. Keep the nine English,
  Hindi and Korean language panels separate from script accuracy.
* In a first-use challenge, each profile supplies identifiers to controlled
  English home assertions. There are 32 training, 8 development and 200 test
  worlds per profile. Each has independent invented names, two residents
  with one home each, and six correlated interventions. Hold the question
  fixed while exchanging homes. Negate the question in both worlds. Ask
  about an absent person and supply two conflicting homes. Both latter
  cases require null, even under negation. Neither co-occurrence nor one
  polarity suffices. The two residents exchange order across families.
  Transfer is to unseen names and a held question frame, within an explicit
  finite grammar. The profiles do not establish fluency in 24 languages.
* These are original synthetic exercises for this study. Allocate name
  prefixes by split before drawing distinct seven-scalar identifiers.
  Check source separation, NFC duplicates, cross-split character five-gram
  Jaccard similarity of at least 0.80, and reference versus portable token
  IDs. Keep test text, gold labels, private authoring and per-item traces
  outside Git. The same author and topics occur across splits. Independent
  review and unfamiliar genres remain open.

## Information and training

Learn vocabulary cue compatibility, participant attention, source attention
with an explicit null and query polarity attention. Use the task and language
to choose a transparent adapter. The model receives nine fields comprising
task, request and two cue IDs, two subject and two target equality indicators,
and negation. Grammar uses surface order, passive cues and case particles.
Vocabulary uses distinct numeral and question phrase IDs. Evidence uses
validated slots, a finite assertion grammar and literal NFC equality.
No gold labels, support indices, variant names, profiles or family IDs enter
inference. The parser knows the accepted forms, including the held frames.
The neural module does not learn tokenization or discover these rules.

Use the earlier public language lessons, their participant-reversed grammar
pairs, and the new binding lessons. Train from scratch on number, roles,
24-profile binding and finally three-language reading. Each of four phases
has 160 updates of 48. Share draws equally across introduced courses, then
cycle through shuffled language by class or profile by variant buckets.
The blocked control sorts the identical draws by introduction course,
retaining order within each. Each seed (101, 202, 303) has the same initial
state in both schedules. Require equal bytes and identical draw multisets.
Use AdamW, learning rate 0.05, clip 1, width 8 and unit weight on each
applicable auxiliary span loss. No gradients through database retrieval.
Compare final states, course endpoints and the last checkpoint within the
shorter training time for each seed. Save every 40 steps and at endpoints.
No model selection. No causal objective, so byte perplexity is inapplicable.

## Evidence, memory and qualification

Record full passages, uniform attention interventions on individual heads,
empty input, distractor only, unique oracle support, protected hybrid lookup
at depth three and verified delivery. When no distractor exists, show no
context. Keep original labels during interventions. Count definite responses
without shown support separately. Reuse a lookup only for the same source
world and subject. Check binding, source bytes and a fresh lookup after
inference. Policy may veto a proposal and cannot replace it with an answer.
Score no, yes and null by argmax. Use the lowest index on ties.

Independently reopen a registry at each revision. Insert the held facts,
change only the other resident, exchange homes, then revoke access. Query
the same person and site throughout. Count correct releases lost after the
unrelated edit, corrections, stale proof refusals and abstention on revocation.
Do not modify weights. This tests indexed retention separately from
forgetting earlier learned tasks and from unaided factual recall.

Use the frozen scoring functions. Report accuracy, macro F1, calibration
for probabilistic predictions, span hits, abstention and unsupported rates
by panel and seed. Pair correctness within each item across seeds, then use
1,000 percentile bootstrap draws of whole families with seed 719. Report
descriptive 95% intervals without a multiplicity correction. A saturated
empirical interval is not population certainty. Measure the greatest later
accuracy loss from each task's first completed stage, not from peak test
performance. Also report the worst such loss across panels per seed.

Require scalar parity and the exact path to be correct, at least 200 held
families per panel, at least 85% accuracy, under 5% unsupported answers
and at most two points of worst prior loss for every seed. Apply the reader
gate to full, live and verified decisions. Require at least 85% recall of
both yes and no, explicit null cases and no definite answers on empty or
irrelevant input. Qualification also requires zero releases after revocation,
at least 85% correct at each memory stage and no more than two points
forgotten after unrelated edits. Development cannot qualify. Passing
permits a broader controlled test only. It confers no education level,
world knowledge or permission to connect an external knowledge source.

### Execution amendment before development and test

The first blocked sampler incorrectly required every course to fill whole
batches. It stopped after the first balanced fit, before any development
or test inference. Keep the original balanced sequence and all examples.
Sort the complete blocked stream before chunking into batches of 48.
Use the first update completing each block (334, 507, 600, 640).
The two boundary batches contain 32 and 16 examples of the next course.
This correction changes neither exposure nor the planned comparisons.
Restart all fits and verify the first balanced state against the partial run.

The first development audit stopped before inference because the frozen
scalar helper always logs a field named `test`. Its adapter now passes
only the selected split, restores its name and checks all token digests
against the prior split audit. Repeat the six fits to verify state parity.
