# UC-9 Thaana training and retrieval

[BCIR study and reproduction](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/27e6f5cd14851d647f993f57f31052a6ff34b76b/training/tools/slm/UC9_THAANA.md)
 · [Catalog and retrieval results](results/summary.json)
 · [Training results](prealign/summary.json)
 · [Scores CSV](scores.csv)
 · [Inventory](manifest.json)

This archive follows the [eight-profile Syriac study](../bcir-uc9-syriac/README.md).
The ninth catalog admits all 50 assigned Thaana scalars and contains 5,203
records in 692,229 DER bytes. The [native receipt](native-thaana.json) and
[log](native-thaana.txt) cover the C and C++ witnesses. The Python
reference checks display order, all 429 combinations of letters with
vowel signs or sukun, and mapping back to original source bytes.

## Direct SLM-7 training

The [inputs](prealign/Thaa/targets.json) contain 80 training pairs and
24 held-out pairs. The splits have disjoint sets of letters, marks and
Latin distractors. A positive label requires a shared script and broad
Unicode category. Each arm repeats the same 24 held-out pairs for
three seeds. Every model trained for 64 AdamW updates.

| Seed | Features off | Shuffled | True |
|---|---:|---:|---:|
| 101 | 16/24 | 14/24 | 22/24 |
| 202 | 18/24 | 17/24 | 23/24 |
| 303 | 18/24 | 17/24 | 22/24 |
| Combined | 52/72 | 48/72 | 67/72 |

[Per-run evidence](prealign/Thaa) includes the nine final safetensors
checkpoints, optimizer digests, traces, predictions and ledgers. Each fit
resumed from an in-memory checkpoint at step 32. A fresh run on the
[same CPU stack](environment.json) reproduced all training files byte
for byte. The default run also reproduced all 27 earlier RTL fits exactly.
Across 54 non-identity pairs the three arms scored 34, 30 and
49 respectively. The feature-free model had the lowest error on primary
collation distance. These small experiments test character properties.
The reader and decoder weights stayed fixed.

## Frozen retrieval and citations

The [nine profiles](results) contain 63,198 outcomes, including all
51,144 from the eight earlier profiles. All 14,220 access denials
withheld both text and citations. Thaana scalar coverage moved from
0/16 to 16/16 complete query pairs. The reader already used decoded
UTF-8 and returned the same answers on each generation.

The [Thaana profile](results/latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-v1)
contains the tokenizer, aligned features, Q8 projection, original
captures, rankings, scores, citation ranges and withheld cases.
Bigram, structured and hybrid retrieval answered both revisions on
16/16 Thaana pairs. Lexical retrieval answered 15/16. In case 4 the
matching row came fourth in a four-way tie. The [depth comparison](lexical.json)
verified all 16 pairs at k=4 on the Latin and Thaana catalogs. Its
128 diagnostic probes are separate from the original k=3 counts.

The constructed timetable tests use two revisions, three capture types,
literal vowels and sukun, two word orders and a mixed-script flight code.
All three providers cited 16/16 supported passages, clarified 4/4 ambiguous
queries, withheld 10/10 unsupported answers and tracked all four updates.
Hybrid retrieval still cited 9/12 on the earlier technical control.
The next roadmap step is UC-9 NKo.

## Reproduction

From this folder run `python3 verify.py` with the six earlier retrieval
studies alongside it, from `bcir-offline-rag-slm67` through
`bcir-uc9-syriac`. The [verifier](verify.py) and its
[training checks](verify_training.py) use the Python standard library.
They validate hashes, projections, paired outcomes, access denials,
token IDs, splits, scores, model tensors and ledger links.

To repeat the study, place both repositories in the same parent directory.
Use BCIR at `27e6f5cd14851d647f993f57f31052a6ff34b76b` with fresh output paths and the versions recorded
in [environment.json](environment.json). Start here.

```sh
HERE="$PWD"
cd ../../../Binary-Correspondence-Intermediate-Representation
export MKL_CBWR=COMPATIBLE OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
export PYTHONPATH=.:training/tools
python3 training/tools/slm/rtl_prealign.py build/thaana-fits --thaana
python3 training/tools/slm/hebrew_arabic_transfer.py "$HERE/.." build/uc9-nine --thaana
python3 training/tools/slm/thaana_lexical.py "$HERE/.." build/thaana-lexical.json
python3 "$HERE/verify.py" --bcir . --training build/thaana-fits \
    --replay build/uc9-nine --lexical build/thaana-lexical.json
```

The optional `--bcir` check verifies the original technical passages.
Retrieval replay excludes wall time and peak RSS. Exact weight replay
depends on CPU and numerical libraries. Treat timings as indicative.
