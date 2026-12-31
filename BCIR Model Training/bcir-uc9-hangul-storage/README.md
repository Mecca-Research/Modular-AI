# UC-9 Hangul storage

This is the Unicode 17 input for the next Hangul experiment.
It adds 11,172 precomposed syllables and 451 Jamo records to the Tibetan
catalog. The 23 existing language profiles remain the controls.
This storage run produced no new checkpoints or model scores.

[BCIR storage contract](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/916b41d323cdd74acf61aaef2d06ede6394468d7/training/UNICODE_LANGREF.md#1422-uc-9-hangul-storage)
· [Prior Tibetan results](../bcir-uc9-tibetan/README.md)

## What to load

Use [records.der](records.der) with the BCIR reader and the independently
pinned `HANGUL_STORAGE` profile. Its 1,991,206 bytes contain five canonical
tables and a 339-byte DER manifest. The generation is `g-a1a79305c214b9dd`.
[catalogs.json](catalogs.json) records the complete digests, row counts,
directory entries and prior image receipts. The database indexes are
reproducible from the BCIR checkout.

| Global ordinals, inclusive | Scalar endpoints | Rows | DER table bytes |
|---|---|---:|---:|
| 0–4,095 | U+0000–U+1F92 | 4,096 | 509,573 |
| 4,096–8,191 | U+1F93–U+B52B | 4,096 | 440,576 |
| 8,192–12,287 | U+B52C–U+C52B | 4,096 | 393,217 |
| 12,288–16,383 | U+C52C–U+D52B | 4,096 | 393,219 |
| 16,384–18,290 | U+D52C–U+1EEF1 | 1,907 | 254,268 |

An endpoint range may contain holes. For joins across generations use
the primary key, such as `U+AC00`. Resolve its ordinal inside the selected
snapshot. The five tables share one namespace.

## Replay

Use Python 3.11 or newer with the BCIR checkout at
[`916b41d323cd`](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/commit/916b41d323cdd74acf61aaef2d06ede6394468d7).
Run the first command from this directory. The verifier reads the local
file and compares every table, ordered ID digest and projected row digest
with the receipts. It rebuilds all six single-table and seventeen
two-page DER images and checks their bytes against the original digests.

```sh
python3 -I verify.py --bcir /path/to/BCIR
```

To regenerate the database and exercise the boundary and refusal tests,
run the following from the BCIR root.

```sh
python3 training/tools/unicode/generation.py --publish --profile hangul-storage-v1 --root build/hangul
python3 training/tools/unicode/verify_unicode.py --group hangul-storage
```

We also built the 23 original generation trees from the
[pre-sharding revision](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/commit/2101f6b81381ce8a193a610d19a89f67efdc734c)
and reopened them under the new reader. All 117,637 row comparisons
matched by primary key. This count includes repeated records across the
cumulative profiles. The new catalog itself has 18,291 unique keys.

The [Unicode license](LICENSE-UNICODE.txt) accompanies the data.
