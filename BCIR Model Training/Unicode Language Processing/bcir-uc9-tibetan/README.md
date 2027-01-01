# Tibetan training and streaming text parity

[BCIR code, procedure and interpretation](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/d4d25cb0f3d2e06dc3dbef73368653b5357ef722/training/tools/slm/UC9_TIBETAN.md)

## What changed

UC-9 adds 211 Tibetan block records to the prior Lao catalog. AIS-5
runs strict UTF-8, NFC with LF line endings, original and normalized
grapheme and word boundaries, and token execution in native C. The
training task, frozen-reader study and text benchmarks answer different
questions. None of the nine new checkpoints replaces the retrieval reader.

## Results

| Feature input | Seed 101 | 202 | 303 | Routing / 72 | Record fields / 720 |
|---|---:|---:|---:|---:|---:|
| Aligned | 21 | 23 | 21 | 65 | 718 |
| Shuffled | 19 | 15 | 17 | 51 | 436 |
| Off | 16 | 17 | 15 | 48 | 243 |

The three seeds share the same held-out set of 24 examples. The
aligned run gets 47 of 54 nonidentity decisions right. Record
reconstruction has overlapping inputs and targets. Treat these as
small controlled measurements of feature utility.

| Tibetan mode | First / 32 | Found within three | Reader correct | Verified correct |
|---|---:|---:|---:|---:|
| Lexical | 0 | 30 | 26 | 30 |
| Dense | 0 | 32 | 28 | 32 |
| Structured | 32 | 32 | 28 | 32 |
| Hybrid | 32 | 32 | 28 | 32 |

Each mode covers 16 questions in two synthetic revisions. Lexical
cases 0 and 7 collide. Case 7 abstains at three and recovers at four.
On cases 8 and 9 the frozen reader scores valid evidence below 0.5.
The exact lookup can release an answer with a citation. The masked
reader abstains. The ledger preserves both outcomes.

Across 2,944 joined decisions the masked reader returned 2,530
supported answers. It abstained 368 times with evidence below the
threshold and 46 times without a matching ranked row. The underlying
64 questions and modes repeat across profiles and revisions.

The matrix contains 364,044 observations with 86,250 denial checks.
Of those observations, 319,179 retain the original bytes and timings
from 21 pinned controls in the [Lao study](../bcir-uc9-lao/README.md).
44,865 are fresh. All 23 profiles ran the Tibetan panel. Each profile
also has two new serving epochs and separate text comparisons.

All 110 archived B1 document digests matched, covering 2,058,249 token
IDs. The two implementations agreed on 1,998 supported inputs and
1,590 out-of-inventory refusals across 23 profiles. The median paired
scalar-to-native ratio was 8.12× over supported inputs and 8.62× in
the final profile. Each capture is timed once per implementation in
alternating order with resident tables. This measures the Python-facing
text operations. It excludes setup, per-token attribution and model
execution. Host and compiler details are in [environment.json](environment.json).

## Replay

Keep this directory beside the previous UC-9 studies and
`bcir-offline-rag-slm67`. From here, use Python 3.11 or later.

~~~sh
python3 -B verify.py
python3 -B verify.py --bcir /path/to/BCIR
~~~

The first command verifies the study under the standard library.
The second additionally checks source citations. To reproduce the fits
and text ledger from scratch, follow the linked BCIR procedure with a
checkout containing the B1 source revision. Keep timing data separate
when comparing deterministic outputs.

| Evidence | Contents |
|---|---|
| [scores.csv](scores.csv) and [prealign](prealign) | Held-out decisions, targets, losses and nine Safetensors checkpoints |
| [results](results) and [lexical.json](lexical.json) | Captures, tokenizers, feature receipts, releases, denials and depth controls |
| [reader-diagnostic.json](reader-diagnostic.json) | Candidate scores, feature controls and district role tests |
| [epochs](epochs) and [queries.json](queries.json) | 55 bound epochs, 8,868 certificates, 984 baseline decisions and 2,944 tagged lookups |
| [batches.json](batches.json) and [joins.json](joins.json) | 46 batches, 60 catalog joins, role masks and release evidence |
| [b1](b1) and [text.json](text.json) | Original split and tokenizer, per-document digests, capture IDs and parity digests |
| [text-timings.json](text-timings.json) | Scalar and native wall times in nanoseconds for each admitted input |
| [native-tibetan.json](native-tibetan.json) and [native-tibetan.txt](native-tibetan.txt) | Build receipt, conformance counts and sanitizer run |
| [manifest.json](manifest.json) | File sizes, SHA-256 digests and BCIR revision |

The independent checker reconstructs the scalar vocabulary, uses the
host NFC implementation only for the fixed capture differential and
compares the pinned ledger. Full Unicode 17 boundary and attribution
replay requires the BCIR runner. The archive contains the data needed
to verify the original IDs by digest, without redistributing the Git
source corpus or a host shared library.
