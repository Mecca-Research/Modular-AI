# BCIR Unicode 17 distribution

The [v1 inventory](v1/index.json) contains the SHA-256, transferred bytes,
installed bytes and file count of each independently retrievable ZIP. Archives
contain data only. Use the BCIR installer for integrity checks and atomic
publication. No archive includes the repository's other studies.

| Choice | Download bytes | Data bytes on disk |
| --- | ---: | ---: |
| Blocks only | 6,524 | 14,211 |
| Runtime catalog | 2,182,312 | 23,522,656 |
| Catalog and one aligned fit | 4,546,872 | 27,663,842 |
| Complete source tree | 5,293,646 | 35,025,840 |
| Custom default Latin build | 5,293,646 | 38,045,686 |
| Custom cumulative Hangul build, before training | 5,293,646 | 58,548,496 |
| Pretrained package including nine fits | 27,866,092 | 82,221,516 |

Sizes count file contents only. Budget for a receipt, filesystem allocation,
temporary build files and an optional compressed cache. Individual components
may require aliases or character data. Direct server downloads include original
UCD formats and test archives and therefore have different transfer sizes.

The default compact selection includes seed 101 from the aligned Hangul arm,
the feature table, reader record, scalar map, quantized category metadata,
training targets and ledger. The full package adds the other two aligned fits,
six control fits and all input sources. These are bounded research checkpoints.
The full training history remains in [Unicode Language Processing](../BCIR%20Model%20Training/Unicode%20Language%20Processing/).

## Storage and accuracy

DEFLATE reduces the catalog transfer by 90.7% while preserving byte equality.
Extract once, then use the original BCIR catalog layout for repeated lookups.
Keep the archive only if repeat installs or offline transport matter. Do not
quantize code points, collation weights, normalization maps, graph IDs or
matching predicates. Changes there affect equality and ordering.

The [paired CPU experiment](quantization.jsonl) used the actual three Hangul
aligned checkpoints. Values are means across seeds 101, 202 and 303 unless
the column shows pooled counts. Each seed saw the **same 24 held-out examples**.

| Stored fit | Bytes | zlib bytes | Restore µs | Routes | Fields | Distance MAE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| FP32 | 2,431,172 | 2,249,851 | 309 | 72/72 | 717/720 | 0.53119 |
| FP16 | 1,216,426 | 1,121,191 | 463 | 72/72 | 717/720 | 0.53117 |
| INT8 | 686,613 | 653,694 | 701 | 72/72 | 717/720 | 0.52976 |
| INT4 | 382,906 | 344,023 | 1,337 | 72/72 | 717/720 | 0.53963 |

[measure.py](measure.py) round-trips Safetensors in memory. It verifies the
FP32 baseline against the saved ledger and leaves integer tensors intact.
Integer variants use symmetric per-row scales in FP32 and signed codes with
maxima of 127 or 7. Two four-bit codes share a byte. Each run used one CPU
thread on a Xeon Platinum 8573C. Restore times are ten-run medians after one
warmup per seed, including deserialization and conversion to FP32. Direct
routing decisions did not change. Column hit counts alone do not demonstrate
identical logits or errors.

**Recommendation** — deploy lossless compressed assets now. INT8 is the next
candidate for a storage-limited device. It cuts fit bytes by 71.8% and adds
roughly 0.39 ms to this in-memory restore. INT4 increases distance error and
restore time. All restored models used FP32 execution, so this test establishes
neither lower steady-state memory use nor faster inference. Evaluate a native
integer kernel across all profiles and larger independent samples before
promoting any lossy format. The distributed fits retain their original bytes.

## Reproduction

Use the BCIR revision pinned in [CI](../.github/workflows/ci.yml). Include
`coding` and the following study subtrees in a sparse checkout under
`BCIR Model Training/Unicode Language Processing`.

- `bcir-uc9-hangul/prealign/Hang`
- `bcir-uc9-hangul/results/hangul-storage-v1/transfer`
- `bcir-offline-rag-slm67`

```sh
python3 warehouse/check.py
python3 warehouse/build_release.py --bcir ../bcir --out ../rebuilt
python3 warehouse/measure.py --bcir ../bcir --study "BCIR Model Training/Unicode Language Processing/bcir-uc9-hangul"
```

The packer uses stable member ordering, names, timestamps and permissions.
Record the Python and zlib versions for byte-reproducible ZIPs. A change in
compressed bytes requires a new reviewed digest. CI checks the original
archive object IDs, compares the published checkpoints to Git, verifies the
source and data inventories, and compares a fresh Python UCD rebuild to the
deployed catalog.

## Lossless codec comparison

With Python 3.15 and Zstandard 1.5.7, run
`python3.15 warehouse/measure_codecs.py` to repeat the
[measurements](codec-results.jsonl). Each cell gives compressed bytes and
median in-memory decode time in milliseconds on the same Xeon. Five trials
followed a warmup. Each round trip matched every original byte.

| Payload | zlib 9 | Zstandard 5 | XZ 6 |
| --- | ---: | ---: | ---: |
| Catalog | 2,135,659 / 34.81 | 873,898 / 18.41 | 505,336 / 48.88 |
| All inputs | 5,274,086 / 76.87 | 4,060,231 / 51.49 | 2,122,664 / 151.27 |
| Aligned package | 2,368,097 / 12.35 | 2,333,255 / 3.84 | 2,281,004 / 82.40 |

These are experiments on concatenated payloads without ZIP member boundaries,
paths, checksums or random access. The table at the top gives actual transfer
sizes. Keep independent DEFLATE archives for selective downloads on Python
3.11 and up. Zstandard is the strongest next option for frequent installs.
XZ saves more space for archival copies of tables, with a higher decode cost.
Model weights benefit much more from reduced precision than from switching
between these lossless codecs.
