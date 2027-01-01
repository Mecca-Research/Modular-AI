# UC-9 Syriac retrieval and catalog evidence

[Implementation and measurements](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/56c6334d0edbcf513c0863a9332daf650370a088/training/tools/slm/UC9_SYRIAC.md)
 · [Summary](results/summary.json) · [Inventory](manifest.json)
 · [CPU configuration](environment.json) · [Native receipt](native-syriac.json)
 · [Native parity](native-syriac.txt)

This extends the [Hebrew and Arabic comparison](../bcir-uc9-hebrew-arabic/README.md)
by one generation with 77 Syriac and 11 Syriac Supplement records.
The result has 5,153 records, a 124,100-byte manifest, 3,849 populated
cells out of 11,691 possible across 171 column pairs and a 686,662-byte
DER file. Two tables hold 4,096 and 1,057 records.

The retrieval experiment used the [original reader](../bcir-offline-rag-slm67/reader.json)
without training. [New SLM-7 training results](../bcir-uc9-rtl-prealign/README.md)
are stored independently. The new checkpoints never score these queries.

## Results

Adding Syriac made all 16 subject and relation pairs available to
the scalar tokenizer. None were covered on the first seven generations.
The vocabulary now has 5,355 IDs. The median of three warm catalog
opens was 26.84 ms. The SLM-5 Q15 query remained
`[-5525, -22283, 17325, 15700]`. The Syrc filter returned zero candidates
before admission and ten afterward. The runner checked each lookup
against exhaustive scores and replayed its DER envelope.

The original 4→16→2 reader used decoded UTF-8 on all eight profiles.
Each of the four ranked methods returned the correct supported value
in both revisions for 16/16 Syriac pairs even before scalar admission.
The seven earlier bindings reproduced all 40,348 prior decisions.
Scores, answers and logical citation offsets stayed fixed across profiles.
No improvement in retrieval can be attributed to the new rows.

| Syriac retrieval | First / 32 | In top three / 32 | Raw switches / 16 | Verified / 16 | Median ms |
|---|---:|---:|---:|---:|---:|
| Lexical | 0 | 32 | 14 | 16 | 23.73 |
| Bigram | 0 | 32 | 14 | 16 | 24.46 |
| Structured | 32 | 32 | 14 | 16 | 23.66 |
| Hybrid | 32 | 32 | 14 | 16 | 27.51 |

For cases 10 and 11 the reader abstained on both revisions. The correct
candidate scored 0.08866 against the fixed 0.5 threshold even when
presented alone. The subject and relation share two of eleven distinct
bigrams. The independent exact-key selector found the right candidate
and replayed its supporting bytes. Neither the cutoff nor the reader
weights changed.

The notice panel contains constructed Syriac labels with native
punctuation, marked names and a mixed-script flight code. Each of
lexical, bigram and hybrid retrieval ranked 14/16 targets first,
cited 16/16, requested clarification in 4/4 ambiguous cases,
abstained on 10/10 unsupported queries and returned all four updates.
On the 223 earlier technical passages hybrid still cited 9/12 at k=3.

Each profile has 4,224 transfer cases, 880 transfer denials, 299
original passage decisions and six sets of 165 timetable outcomes.
Across 51,144 total outcomes, all 11,400 access denials withheld text
and citations. The seven-profile results are a subset of this count.

## Verification

Run `python3 verify.py` from here with the five preceding archives as
siblings. Each generation under [results](results) contains raw captures
and per-case data. Its `transfer` directory includes the tokenizer,
feature tensors and category projection. Source ranges use original
logical UTF-8 bytes. The [verifier](verify.py) checks the digests, ranks,
switch counts, passage spans, denials, binding changes, and paired
results. Use `--bcir` to recheck the three technical files.

Use BCIR at `56c6334d0edbcf513c0863a9332daf650370a088`. The following assumes both repositories sit
in the same directory. Replay needs the CPU packages in
[environment.json](environment.json) and a new output directory.

```sh
HERE="$PWD"
cd ../../../Binary-Correspondence-Intermediate-Representation
export MKL_CBWR=COMPATIBLE OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
PYTHONPATH=.:training/tools python3 training/tools/slm/hebrew_arabic_transfer.py \
  "$HERE/.." build/uc9-eight-repeat --syriac
python3 "$HERE/verify.py" --bcir . --replay build/uc9-eight-repeat
```

The comparison excludes elapsed times and peak RSS. Treat the medians
as indicative wall times on a single guest. The C/C++ receipt covers
the catalog and existing native engines. The display, joining and
citation tests use Python. Preserve these eight controls for Thaana.
