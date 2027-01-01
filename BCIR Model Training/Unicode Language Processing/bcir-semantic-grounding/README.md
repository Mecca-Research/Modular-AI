# Semantic grounding, evidence use and retention

**The reader passed all 57 controlled panels after we added direct
supervision for the number comparison.** Across the nine original language
panels, mean accuracy rose from 45.19% for frozen D to 88.89% for the
initial structured reader and 100.00% for the corrected reader.

The initial reader answered every question about the 4,800 new worlds
correctly. It still failed qualification because seed 202 lost the earlier
number course in all three languages. The corrected reader retained every
earlier judgment across the three registered seeds.

This measures limited, inspectable judgments with a fixed grammar. The
system receives the task, lexical and syntactic cues and explicit query
slots. It has to learn how to combine them. The new test uses invented
names from each script in English sentence frames. It evaluates transfer
of relations across scripts. It cannot establish reading fluency in 24
languages, an education level or general factual knowledge.

## What changed

1. The 847-parameter reader learns number compatibility and separate
   participant, evidence and contradiction attention. A null slot competes
   with the two candidate assertions.
2. Contrastive lessons exchange actor and patient, exchange residents'
   homes with the question fixed, negate questions and require abstention
   for missing or conflicting facts.
3. Balanced training rehearses earlier courses at every later stage. A
   blocked control sees the same initial weights, 30,720 draws, bytes
   and 640 updates per seed. Seeds are 101, 202 and 303.
4. The exact Unicode path handles script and category comparisons without a
   learned call. A protected hybrid index returns cited evidence. A second
   lookup after inference checks current access and the original byte
   span. The release policy may only withhold a proposed answer.
5. Every seed must pass the [registered rules](PROTOCOL.md), including
   separate yes and no recall, nulls, prior loss and revision tests.
   Performance on one course cannot compensate for failure elsewhere.

The six original arms remain frozen. D is the 24,861-parameter byte and
record control. On previously measured items, D reproduced all 23,760 archived decisions across three seeds.
The exact route, additional supervision, controlled parser and smaller
hypothesis space all matter. Only the within-reader order and loss
comparisons isolate their respective changes.

## Held results

Each cell is the mean of the three fixed seeds on the same items. The
exact path is deterministic. Counts exclude seed repetitions. Intervals
are descriptive paired 95% family bootstrap intervals for the secondary
system's accuracy change relative to D, in percentage points.

| Task | Items | D | Initial | Secondary | Change, 95% interval |
| --- | ---: | ---: | ---: | ---: | ---: |
| Exact Unicode | 5,760 | 51.02% | 100.00% | 100.00% | +48.98 [+48.54, +49.40] |
| Number cues | 720 | 52.50% | 66.67% | 100.00% | +47.50 [+46.16, +48.75] |
| Grammatical roles | 720 | 49.63% | 100.00% | 100.00% | +50.37 [+49.12, +51.57] |
| Verified reading | 720 | 33.43% | 100.00% | 100.00% | +66.57 [+64.68, +68.66] |
| Verified 24-script binding | 28,800 | 33.33% | 100.00% | 100.00% | +66.67 [+66.66, +66.68] |

The original 7,920 questions are a regression set. The new 28,800 questions
are six interventions on each of 4,800 first-use source situations. Each
profile contributes 200 worlds. The six variants of one world remain
together during resampling. Constant effects can produce a zero-width
empirical interval. That does not imply certainty on other text.

Secondary reader by language, 240 distinct situations per cell

| Language | Number | Roles | Reading | Reading abstention |
| --- | ---: | ---: | ---: | ---: |
| English | 100.00% | 100.00% | 100.00% | 34.58% |
| Hindi | 100.00% | 100.00% | 100.00% | 31.67% |
| Korean | 100.00% | 100.00% | 100.00% | 32.50% |

### Evidence and abstention

For every secondary seed, full passages, oracle evidence, live retrieval
and verified delivery gave identical correct judgments on all 29,520
reading and binding requests. Retrieval matched 29,520 oracle contexts.
All six judgments were correct in each of 4,800 new worlds. The verifier
never had to veto a proposal on this set. Its only intervention is abstention.

* The reader answered all 19,683 supported requests. It abstained on the
  5,037 absent-subject requests and 4,800 conflicts. This is 33.32%
  overall abstention, and zero unsupported claims. D gave definite answers
  on every unsupported request.
* On the 720 original reading questions, 237 needed abstention. D answered
  them all. The secondary reader abstained on exactly those 237 (32.92%).
  On the new challenge, abstention was 33.33%.
* With no passage or only an irrelevant one, every secondary reader
  abstained. Accuracy against the original labels fell to 32.92%
  on reading and 33.33% on the new challenge. The facts were
  available through evidence. These observations do not establish recall
  from the weights.

Replacing the role head with uniform attention reduced role accuracy to
49.17%. Replacing the evidence head reduced full-passage reading to
33.19%. A uniform polarity head yielded 66.81% there. This last
intervention produces yes/no ties, so the fixed tie rule matters. These
are functional dependency tests. They cannot establish that the network
discovered grammar unaided.

### Forgetting and corrections

The initial balanced fit for seed 202 went from 720/720 number judgments
at the end of that course to 0/720 after the final reading course. Its
blocked counterpart lost the course earlier. Seeds 101 and 303 retained
it. A perfect reading score would have hidden this failure.

Both the local number comparison and the polarity head could invert
their interpretation during early training. The two inversions cancelled
until later evidence lessons changed polarity. We retained all six initial
fits and registered a second experiment using the existing number label
to supervise the local comparison before polarity mixing. No new examples,
parameters or inference rules were added.

Worst prior course loss in percentage points across later checkpoints

| Condition | Seed 101 | Seed 202 | Seed 303 |
| --- | ---: | ---: | ---: |
| Frozen D | 36.25 | 50.83 | 27.50 |
| Initial balanced | 0.00 | 100.00 | 0.00 |
| Initial blocked | 0.00 | 100.00 | 0.00 |
| Secondary balanced | 0.00 | 0.00 | 0.00 |
| Secondary blocked | 0.00 | 0.00 | 0.00 |

Rehearsal delayed the initial failure by one stage. At the final update
the blocked and balanced schedules tied in both studies. These data
provide no terminal accuracy advantage for rehearsal. The D curriculum
also includes spelling and has a different stage order. The new readers
route spelling exactly. The historical worst D loss and the new worst loss
are system-level comparisons.

Across 4,800 indexed situations per seed, every answer survived an
unrelated edit, every correction changed the answer and every revocation
caused abstention. All 14,400 superseded proofs were refused. These are
controlled source updates with reopened registries and unchanged model
weights. They do not test long-term recall without storage.

### Before kernel fusion

The secondary audit matched all 3,315,006 token IDs over 5,646,065
UTF-8 bytes. The exact route handled 5,760 of 36,720 requests (15.69%)
without reader calls in this particular mix. The other 30,960 examples
used the structured reader. This fraction depends on the workload.

| Instrumented operation | Seconds |
| --- | ---: |
| Scalar reference encoding | 3.474 |
| Portable encoding | 1.241 |
| Catalog setup | 11.316 |
| Hybrid lookup, parsing and oracle accounting | 162.026 |
| Live reader forward passes across three seeds | 2.119 |
| Source recheck and decision release | 163.688 |

The live path shared 19,920 initial lookups across 29,520 requests.
Initial retrieval and verification dominated reader math in this small
CPU run. Timers cover different operations. Model time excludes adapter
and tensor preparation. These single-run observations cannot establish a throughput
claim. Training consumed 3,264,617, 3,264,422, 3,264,456 bytes
for seeds 101, 202 and 303 respectively in either order and experiment.
Inference peak process RSS was 640.6 MiB including test instrumentation.

The next experiment should use independently authored, first-language
reviewed passages with unfamiliar syntax, implicit arguments, multiple
relations and time-qualified corrections. Withhold the structured query
slots from a separate arm and report extraction failures separately.
Test batched retrieval and verification against the same revision and
revocation cases before drawing conclusions about hardware fusion.

## Experiment record

The [first registration](https://github.com/Mecca-Research/Modular-AI/commit/89c928e6144597cb466bd2c3e571b9c5256593f9)
preceded all training. A partial batch at course boundaries and a
development audit field were corrected before development inference.
All 16 files from the partial fit and all 102 from the six completed fits
reproduced byte for byte. The [initial fits and failure](https://github.com/Mecca-Research/Modular-AI/commit/c5a3f10b12c146afdb2c3cc5810b4a605806e0d6)
preceded the [secondary registration](https://github.com/Mecca-Research/Modular-AI/commit/cc7194609562289880dc7bd865186efbbbef4f3f).
[All twelve fits and development results](https://github.com/Mecca-Research/Modular-AI/commit/aa9a8b2ad806d58571bff335da7e765cf72cb512)
were committed before test inference. We publish both studies and use no
held results for fitting. The paired pooled summaries supplement the
registered panel results. The grammar and authorship are shared across
splits. These results remain subject to independent replication.

## Reproduce the study

Use a disposable BCIR checkout containing the reader at
[585395fe](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/commit/585395feff28f993f6e585533ac651f9d526d681).
The toolkit and ASN.1 files are pinned by content. Modular AI needs `coding`,
`warehouse`, this study and its sibling `bcir-language-only`. The release
host used Linux x86-64, CPython 3.12.14, CPU Torch 2.8.0, NumPy 2.3.5 and
safetensors 0.8.0. Timing varies by host. Set DATA to the absolute Modular AI
checkout path and run from the BCIR root.

```sh
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_CBWR=COMPATIBLE
S="$DATA/BCIR Model Training/Unicode Language Processing/bcir-semantic-grounding"
python3 database/assemble.py "$DATA/coding" --stage
python3 database/warehouse.py install build/compact --local "$DATA/warehouse/v1"
P="$PWD/build/compact/catalog"
python3 "$S/verify_release.py" --replay
python3 "$S/train.py" build/repeated
```

The release check recomputes schedules, confusion-matrix metrics and DER
ledgers. Replay compares confusion matrices on public
development panels and checks a live world per profile. Compare checkpoint
state digests for repeated fits, excluding elapsed times and peak RSS.

The secondary registration and both inference scripts intentionally bind
the preserved original fits. To retrain the secondary readers, use a scratch
copy of the study beside its original sibling. Move the scratch copy's
`anchored/fits` to a separate directory, then run `python3 "$S/anchor.py" train`
with S pointing to the scratch copy. Do not overwrite archived fits.
The next commands run entirely against the published checkpoints.

### External evaluation only

SEALED is the private archive root with `language` and `binding` directories.
Use it only for reproduction. Its questions have already been measured.
An independent test needs new source families. No test input is required
to train, run the public audit or exercise the CI checks.

```sh
python3 "$S/audit_splits.py" "$P" "$SEALED" build/rechecked.json
python3 "$S/summarize.py" "$SEALED/initial.jsonl.gz" build/recount --sealed "$SEALED"
python3 "$S/memory.py" build/recount/memory.json --sealed "$SEALED"
python3 "$S/decision.py" build/recount
python3 "$S/comparison.py" "$SEALED" "$SEALED/initial.jsonl.gz" "$SEALED/anchored.jsonl.gz" build/paired.csv
python3 "$S/experiment.py" "$P" build/fresh.jsonl.gz --sealed "$SEALED"
```

To repeat secondary inference, copy the study to a scratch sibling again.
Move the scratch copy's `anchored/test` out of the way. With S pointing
to this copy, run the commands below. To recount instead, use `rescore`
in place of `test`, pass the preserved `anchored.jsonl.gz` as the trace
and omit the catalog.

```sh
python3 "$S/anchor.py" test --catalog "$P" --trace build/new-number.jsonl.gz --sealed "$SEALED"
python3 "$S/anchor.py" memory --sealed "$SEALED"
```

## Reading the files

* [Registration](PROTOCOL.md), [split audit](audit.json), [implementation corrections](replication.json) and [the second registration](anchored/PROTOCOL.md) describe the exact experimental sequence.
* [First fits](fits/fits.json) and [additional fits](anchored/fits/fits.json) bind initialization, exposure, timing and checkpoints. The two experiments use the same inference path.
* [Original outcomes](test/panels.csv) and [secondary outcomes](anchored/test/panels.csv) have 57 panels each. [Pooled comparisons](comparison.csv) summarize matched accuracy and abstention. The per-panel comparisons in each `paired.csv` remain primary.
* `scores.json.gz` contains all confusion matrices, macro F1, calibration, span supervision diagnostics, unsupported counts, question counts and class support. `variants.csv` splits the six interventions. `retention.csv` gives each later checkpoint against the first completed stage. `memory.json` measures the four states of a changing database.
* `runtime.json` contains scalar parity hashes, reference and portable timings, retrieval and inference counts, timings, training ledger reference and private trace commitment. All timing fields ending in `ns` use nanoseconds. The model has no byte generator.
* `verified.der` holds 72 records per split, one for each profile and seed. [The ASN.1 schema](ledger.py) uses the IF-3 checker from BCIR #838 before and after DER encoding. Each record commits to its complete scored row. The audit exercises 64 generated records and rejects 192 out-of-domain mutations. No serialization speed or size comparison was performed.
