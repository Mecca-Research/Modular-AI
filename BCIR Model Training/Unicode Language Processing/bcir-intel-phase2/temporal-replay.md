# Temporal study replay

The [protocol](temporal-protocol.md) and [source commitments](temporal-datelines.json)
were registered in Modular AI commit `d41e8f22`. The extraction inventory
has 1,536 annotated questions, three date frames and eight clause patterns
including polarity. The actor and place spans become named fields. An
unambiguous combination yields an evidence query. A conflicting lesson
or unrecognized clause leaves the question unresolved. The prior grammar
takes precedence, preserving its established bindings.

## Commands

Set `F` to the absolute study path and run from BCIR. The first check uses
the public aggregate release. It reconstructs the generated fixture, label
counts, paired outcomes and per-seed tables. The second uses the assembled
training tree for the open lessons, malformed inputs and refusal tests.

~~~sh
python "$F/temporal.py" check
python "$F/temporal.py" public
~~~

For the full experiment use the same assembled tree and pinned reader
dependencies as the Phase 2 service replay. The original sealed transfer
bundle, hash-matched amended transfer trace and full Unicode catalog are
required. Set `OUT` to a fresh location for independent measurements.

~~~sh
python "$F/temporal.py" run --sealed "$SEALED" --trace "$WORK/transfer.gz" \
    --catalog "$CATALOG" --out "$OUT"
python "$F/temporal.py" check --out "$OUT"
~~~

The default run uses the portable grouped scan. For a matching Phase 1
scan build, pass `--calibration` with that host's measured tier and tile.
The service harness can also pass its own runtime directly to
`temporal.run(runtime, sealed, folder, trace, catalog)`.
The fresh evaluation loads all three query routes together, permitting
exact-key work sharing. No separate throughput estimate follows from these
counts.

## Reading the results

* `temporal-counts.csv` retains paired outcomes per profile, task type
  and target. Within each route a code such as `011/021` denotes the three
  proposals followed by the three releases, in seed order 101, 202, 303.
  Class 0 is no, 1 is yes, and 2 is refusal. Multiply each row by its
  frequency `n`. A triple of equal predictions still represents one item.
* `temporal-scores.json` reports three panels separately. In each confusion
  matrix the row is the target and column the prediction. Unsupported
  answers are definite releases on required nulls. Gained and lost compare
  correct releases against the previous text route on matched questions.
  The old arm on new datelines lacks record-query bindings. All arms use
  the same frozen models. The supplied-slot route measures how much scope
  remains for extraction changes.
* The known comparison reads the committed trace and rechecks every binding.
  It reruns the 40 changed requests per profile in their original full
  catalog, preserving the source bytes and checking each resulting proof
  against the old supplied-slot record. The 71,040 unchanged observations
  are reused. This adapter experiment is separate from the complete
  service rerun that produced the matched trace.
* `known_trace` and `fresh_trace` commit to the question-level outputs,
  confidences and proofs. Reproducing those commitments requires the full
  experiment. The offline check audits the public counts and generated
  inputs. It cannot reconstruct a private trace from aggregates.
