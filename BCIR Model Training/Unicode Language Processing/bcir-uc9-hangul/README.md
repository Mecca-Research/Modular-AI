# UC-9 Hangul training and replay

[BCIR study and reproduction commands](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/ef0097ca1269bf8ee5cd148d3f92e75c03a09fbc/training/tools/slm/UC9_HANGUL.md) ·
[Storage evidence](../bcir-uc9-hangul-storage/README.md) ·
[Previous study](../bcir-uc9-tibetan/README.md)

## What the fits measure

The three seeds use the same 80 training pairs and 24 evaluation
pairs. Fourteen leading consonants occur only in training and five
only in evaluation. Within each group a syllable is paired with
itself, its leading Jamo, a Tibetan letter and a Latin lowercase
letter. The routing target asks whether both characters agree on
script and general category. No character crosses the split.
The aligned features include information used to construct this
target. Success here measures feature use on synthetic data.

| Features | Seed 101 | Seed 202 | Seed 303 | Correct attribute predictions |
|---|---:|---:|---:|---:|
| Aligned | 24/24 | 24/24 | 24/24 | 717/720 |
| Shuffled | 16/24 | 17/24 | 18/24 | 466/720 |
| Off | 16/24 | 17/24 | 17/24 | 317/720 |

A second run produced identical tensors, ledgers and predictions.
The [per-seed scores](scores.csv) split the four pair types and report
the errors on the continuous outputs. The [fits](prealign/Hang) are
separate from the frozen [reader](../bcir-offline-rag-slm67/reader.json).
These runs do not measure fluency or open-domain question answering.

## Retrieval and grounding

The same 16 authored Korean questions run against two revisions of three
local sources. The answer changes while each source keeps the exact
UTF-8 evidence used for citations. Prompts contain conjoining Jamo.
A separate Korean timetable panel exercises matching in both directions,
quoted spans, ambiguous matches, denied requests and invalid lookalikes.

| Mode | First / 32 | Top three / 32 | Correct proposal / 32 | Correct release / 32 |
|---|---:|---:|---:|---:|
| Lexical | 0 | 26 | 26 | 26 |
| Dense | 0 | 32 | 32 | 32 |
| Structured | 32 | 32 | 32 | 32 |
| Hybrid | 32 | 32 | 32 | 32 |

Lexical retrieval abstained six times. Each miss was tied with three
other candidates. The [separate depth probes](lexical.json) recovered
all six at four and eight. In each revision the three pairs of requests
(0, 2), (6, 10) and (3, 11) share lexical retrieval addresses. Grounding
must stay specific to the original question even on a cache hit.

The [reader diagnostic](reader-diagnostic.json) records all individual
scores. On the independent district panel the frozen reader accepted
16 of 32 wrong relations. The errors all involved 구청장 and 부구청장.
The exact role mask must exclude them before release.

## Controls and artifacts

Each of the 24 profiles carries 27 panels of 384 transfer observations
and 80 denials each. The Korean transfer and notice panels ran on all
24 profiles. For the first 22 profiles, the older observations come
from the pinned Tibetan archive. Both Tibetan and Hangul reran every
panel. Each profile rebuilt its catalog, feature bindings, projection
and scalar-token configuration. Repeated profile runs test invariance
on the same questions. They cannot increase the independent sample size.

| Evidence | Contents |
|---|---|
| [Transfer summary](results/summary.json) | Catalog pins, coverage, denominators, scores, prior study hashes and reuse scope |
| [Korean cases](results/hangul-storage-v1/transfer/Hangul-cases.json) | Rankings, reader outputs, gold labels, decisions and source spans |
| [Epochs](epochs) | Training records and serving scopes with lookup and certificate bytes |
| [Queries](queries.json) | Plan decisions and replay per profile and revision |
| [Batches](batches.json) | Solo, cold and warm plans, rankings, cache addresses and expected costs |
| [Joins](joins.json) | Per-key products, posting group digests, explicit pair windows and ordered masks |
| [Streaming text](text.json) | Token, split, boundary and source digests for every profile plus 1,197 modern syllable runs |
| [Native build](native-hangul.json) | Compiler, tables, data image and record binding |
| [Environment](environment.json) | CPU, operating system, package versions and thread settings |

## Measured timings

Two single-thread CPU runs used the same reader and requests. Training
and serving evidence, plans, batch decisions, joins and text ledgers
matched byte for byte on replay. Each timing file has a second set of
samples with the suffix "-two". The results describe this host and this
closed workload. They do not establish a general hardware speedup.

| Per-run measurement | Run 1 | Run 2 |
|---|---:|---:|
| Median paired cost of binding 3,072 lookups | +0.606 ms | +0.592 ms |
| Median paired change from Python to native Q15 execution | -24.25% | -24.28% |
| Median time through release for 64 requests, solo | 1,389.43 ms | 1,404.33 ms |
| Median time through release for 64 requests, cold | 1,314.58 ms | 1,367.31 ms |
| Median time through release for 64 requests, warm | 1,238.36 ms | 1,313.90 ms |
| Median scalar / fused text time, 2,160 admitted captures | 8.07× | 8.09× |
| Median scalar / fused text time, 162 Hangul-profile captures | 8.48× | 8.59× |

The text comparison runs with resident tables and returns tokens and
boundaries. Timing excludes table construction. The cold and warm batch
comparison measures the full release path over 48 serving epochs. The
60 catalog joins cover all matching posting groups. For the full catalog,
pair emission is timed only on eight-row windows at three syllable shard
boundaries. Twenty-five full-catalog counts exceed 1,048,576 pairs.
See the [join ledger](joins.json) for exact logical and emitted counts.

## Verify offline

Keep the UC-9 study folders and `bcir-offline-rag-slm67` together.
From this directory run the verifier with Python 3.11 or later.
Supplying the matching BCIR checkout also checks technical source bytes.

~~~sh
python3 -B verify.py
python3 -B verify.py --bcir /path/to/BCIR
~~~

The verifier checks the file inventory, prior artifact hashes, scalar
split, predictions, checkpoint digests, lookup evidence, plan decisions,
release masks, timing coverage and text streams. It uses the standard
library. Regenerate tensors and execute the native code with the linked
BCIR instructions. The full replay excludes timings and peak RSS from
semantic comparisons. This directory contains no shared libraries.
