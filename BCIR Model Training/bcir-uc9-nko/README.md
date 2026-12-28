# UC-9 NKo training and retrieval

[BCIR study](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/ae6e9fad2e48b683919fc02703ccd9fb5a6d3543/training/tools/slm/UC9_NKO.md)
 · [Scores CSV](scores.csv)
 · [Training results](prealign/summary.json)
 · [Catalog and retrieval results](results/summary.json)
 · [Inventory](manifest.json)

This archive extends the [Thaana study](../bcir-uc9-thaana/README.md).
The tenth profile adds the 62 assigned NKo characters, bringing the
Unicode 17 catalog to 5,265 records in 699,064 DER bytes. The native
[receipt](native-nko.json) and [log](native-nko.txt) cover the C and
C++ checks. The Python reference tests all 330 combinations of letters
and nonspacing signs, RTL digits, joining and source spans.

## Direct SLM-7 training

The [input pairs](prealign/Nkoo/targets.json) test whether two symbols
share a script and broad Unicode category. The 80 training pairs and
24 held-out pairs have disjoint scalar sets. Each seed repeats the same
24 held-out pairs. Every model took 64 full-batch AdamW steps.

| Seed | Features off | Shuffled | Aligned |
|---|---:|---:|---:|
| 101 | 15/24 | 18/24 | 22/24 |
| 202 | 19/24 | 16/24 | 22/24 |
| 303 | 16/24 | 16/24 | 24/24 |
| Total | 50/72 | 50/72 | 68/72 |

For the 54 decisions excluding identity pairs, the aligned arm got
50 right and the controls each got 32 right. Aligned features gave
the lowest mean absolute error on secondary and tertiary collation
distances. The shuffled control had the lowest primary error.
The aligned arm can see the properties used in field reconstruction.
This small study measures character properties. No passage entered
training and the reader and decoder stayed fixed.

[Run files](prealign/Nkoo) include nine final safetensors checkpoints,
predictions, optimizer digests, traces and ledgers. All nine fits resumed
exactly from step 32. A fresh run on the [same host](environment.json)
reproduced every training file byte for byte. The 27 earlier RTL fits
and nine Thaana fits also reproduced exactly.

## Frozen retrieval

[Ten profiles](results) contain 76,510 decisions, including the 63,198
previously archived outcomes. All 17,350 denials withheld text and
citations. The [NKo profile](results/latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-v1)
adds scalar coverage of both fields for 16/16 NKo queries, up from
0/16. The frozen reader already used decoded UTF-8. Its decisions stayed
the same across profiles.

Bigram, structured and hybrid search returned the changed value on
16/16 NKo pairs at both revisions. Lexical search returned 13/16.
Four-way and six-way ties placed three targets below the cutoff.
The [separate diagnostic](lexical.json) found 15/16 at k=4 and 16/16
at k=8 on both Latin and NKo. Its 192 probes are outside the main k=3
counts. The original ranking and reader settings remain fixed.

The constructed [notices](results/latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-v1/nko)
test reordered marks, missing tones, literal digits, a lookalike flight
code, qualifiers and word order. On both revisions combined, all three
providers cited 16/16 supported passages, clarified 4/4 ambiguities,
withheld 10/10 unsupported answers and tracked all four changes.
These fixtures cannot establish fluency or general retrieval quality.

## Reproduction

Run `python3 verify.py` here with the seven earlier retrieval studies
alongside this directory, from `bcir-offline-rag-slm67` through
`bcir-uc9-thaana`. The [verifier](verify.py) and its [training checks](verify_training.py)
use Python's standard library. They check inventories, paired decisions,
permissions, source spans, token IDs, scalar splits, scores, tensor
digests and ledger links.

For a fresh replay, clone both repositories under the same parent
directory. Use BCIR at `ae6e9fad2e48b683919fc02703ccd9fb5a6d3543`, the versions in
[environment.json](environment.json) and unused output paths. Start here.

```sh
HERE="$PWD"
cd ../../../Binary-Correspondence-Intermediate-Representation
export MKL_CBWR=COMPATIBLE OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
export PYTHONPATH=.:training/tools
python3 training/tools/slm/rtl_prealign.py build/nko-fits --nko
python3 training/tools/slm/hebrew_arabic_transfer.py "$HERE/.." build/uc9-ten --nko
python3 training/tools/slm/thaana_lexical.py "$HERE/.." build/nko-lexical.json --nko
python3 "$HERE/verify.py" --bcir . --training build/nko-fits \
    --replay build/uc9-ten --lexical build/nko-lexical.json
```

The optional `--bcir` check reads the three technical source documents.
Retrieval replay ignores timing and peak RSS. Exact weight replay
depends on CPU and numerical libraries. Timings are indicative.
