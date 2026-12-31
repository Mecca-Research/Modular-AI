# AIS-3 and UC-9 Thai

[BCIR source and replay commands](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/8c92d500fae7669dcc9f867f9171e70967bcedaf/training/tools/slm/UC9_THAI.md)
 · [Scores](scores.csv)
 · [Checkpoints](prealign/Thai)
 · [Retrieval](results/summary.json)
 · [Reader](reader-diagnostic.json)
 · [Epochs](epochs)
 · [Queries](queries.json)
 · [Batches](batches.json)
 · [Manifest](manifest.json)

The cumulative Unicode 17 profile adds 87 Thai-block characters to
[the Sinhala profile](../bcir-uc9-sinhala/README.md). There are 6,374
records and 6,602 scalar vocabulary IDs. U+0E3F belongs to the Common
script. See the [native receipt](native-thai.json) and
[conformance results](native-thai.txt).

## What was trained

The SLM-7 routing and reconstruction experiment fits nine width-32 models
on 80 pairs. Each seed evaluates the same 24 disjoint held-out pairs.

| Input features | Seed 101 | 202 | 303 | Total / 72 | Excluding identities / 54 | Correct field predictions / 720 |
|---|---:|---:|---:|---:|---:|---:|
| Off | 18 | 15 | 15 | 48 | 30 | 269 |
| Shuffled | 15 | 14 | 18 | 47 | 29 | 515 |
| Aligned | 21 | 23 | 20 | 64 | 46 | 718 |

Aligned features improve routing on this split. Reconstruction includes
properties visible to the model. Feature-off gives the smallest primary
weight error. The [fit logs](prealign/summary.json), targets, predictions,
nine Safetensors checkpoints and step-32 resume checks preserve the
individual results. Numerical reproduction depends on the [host](environment.json).

## What was held fixed

All 21 profiles use the same [extractive reader](../bcir-offline-rag-slm67)
and 24 authored panels at two revisions. Thai lexical and bigram ranking
put the evidence second 32/32 times. Structured and hybrid ranking put
it first 32/32. All four methods follow 16/16 changes in the cited answer.
At depth three the earlier Malayalam and Sinhala lexical misses remain.
Depth four recovers all three cases. [Thai depth probes](lexical.json)
remain separate from the main study.

Across 305,970 observations, all 72,240 requests denied by the source
registry withhold text and citations. The 278,820 earlier outcomes are
controls. These counts include repeated questions and repeated profiles.

The reader accepts every exact Thai single-candidate control and rejects
all 96 ordinary negatives. It also accepts 16 wrong district relations
when the titles for director and assistant director overlap. The separate
release study supplies only distractors. The service withholds every
proposed answer across 32 probes per language for Malayalam, Sinhala
and Thai, including 27 high-scoring wrong relations. Cache state does
not alter that result.

## Reconstructing the batch study

The [epoch ledger](epochs) holds 51 epochs and 8,100 detached certificates.
The [query ledger](queries.json) records 984 baseline decisions, their
6,720 candidate prices, dispatch evidence and 2,688 serving lookups.
The [batch ledger](batches.json) contains the same requests grouped into
42 serving epochs. Each group records the calibration stream, rational
prices, request addresses, matrix membership, scan charges and outcomes.

For 64 requests the width-one path visits 3,840 Q15 rows. The cold batch
visits 144 and the warm cache visits zero during ranking. The service
still verifies authority and independently replays the lookup at release.
The calibration trace consists of two ordered executions of the same
64 distinct inputs. A 64-entry LRU records 64 hits in 128 observations.
G22 estimates payload bytes saved against standalone scans. This is a
controlled reuse experiment. It cannot predict production hit rates.

The raw time files cover [epoch binding](epoch-timings.json),
[query dispatch](query-timings.json) and [batches](batch-timings.json).
For each batch, `broadcast_ns` includes the Python/C conversions, `lookup_ns`
times the lookup service, and `release_ns` measures the full path from
request preparation through delivery. These intervals overlap. All
timings are host observations and excluded from equality checks.

## Verify

Keep the sibling study directories beside this folder. From this folder,
run `python3 -B verify.py` using Python 3.11 or newer. The standard-library
verifier reconstructs the train/test split, model digests, scores,
epochs, certificates, integer rankings, DER request addresses, LRU
outcomes and fractional scan allocations. Pass `--bcir /path/to/BCIR`
for source-byte and plan checks. To repeat training, retrieval and
serving, follow the pinned BCIR commands above. Compare deterministic
outputs independently of timing and process memory.
