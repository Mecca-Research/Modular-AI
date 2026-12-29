# UC-9 Gurmukhi training and retrieval

[Study and commands](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/50defe12e3f138caefc4cd0b9d7f590c2cfc8c77/training/tools/slm/UC9_GURMUKHI.md)
 · [Scores CSV](scores.csv)
 · [Training results](prealign/summary.json)
 · [Retrieval results](results/summary.json)
 · [Reader diagnostic](reader-diagnostic.json)
 · [File inventory](manifest.json)

The thirteenth Unicode 17 profile adds 80 assigned characters to
the [Bengali control](../bcir-uc9-bengali/README.md). The catalog
contains 5,611 records in 48 blocks. Its DER tables occupy 739,592
bytes. The [native receipt](native-gurmukhi.json) and [log](native-gurmukhi.txt)
cover the C and C++ checks. The Python checks include six nukta
composition exclusions and 5,202 letter and mark combinations.
Gurmukhi virama and addak both attach to the preceding letter.
The next grapheme in `ਕ੍ਖ` and `ਪੱਕ` starts at byte 6.

## Direct SLM-7 training

The [input pairs](prealign/Guru/targets.json) test whether two
characters share a script and broad Unicode category. The 80 training
pairs and 24 held-out pairs use disjoint sets of characters. Each seed
repeats the same held-out examples. Each fit ran 64 full-batch AdamW
steps.

| Seed | Features off | Shuffled | Aligned |
|---|---:|---:|---:|
| 101 | 14/24 | 16/24 | 23/24 |
| 202 | 18/24 | 15/24 | 20/24 |
| 303 | 15/24 | 17/24 | 22/24 |
| Total | 47/72 | 48/72 | 65/72 |

Excluding identical pairs, the aligned arm scored 47/54, features off
scored 29/54 and shuffled features scored 30/54. Aligned features
gave the lowest secondary and tertiary collation errors. Features
off gave the lowest primary error. The aligned models see the
properties scored in field reconstruction. These character-level
tests cannot establish Punjabi fluency.

The [run files](prealign/Guru) include nine safetensors checkpoints,
predictions, optimizer digests, traces and ledgers. All nine fits
resumed exactly at step 32. Repeating them on the [same host](environment.json)
reproduced every training file byte for byte. All 63 earlier fits
from Hebrew through Bengali also reproduced. Training used no
retrieval examples.

## Frozen reader and citations

[Thirteen profiles](results) contain 123,994 outcomes including
106,908 archived outcomes. All 28,600 denied requests withheld both
answers and citations. The [Gurmukhi profile](results/latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-devanagari-bengali-gurmukhi-v1)
covers both fields of 16/16 Gurmukhi queries, up from 0/16. The reader
already used decoded UTF-8. Its decisions stayed fixed across catalogs.

All four retrieval methods verified 16/16 changed answers at the
primary cutoff of three. The raw reader tracked 14/16. For subjects
`ਸ਼ਾਮ੦੮` and `ਸ਼ਾਮ੦੯`, its score stayed below 0.5 even with the exact
row as the sole candidate. Increasing lexical depth to four or eight
kept the same 14/16 raw and 16/16 verified changes. The 192 [depth
probes](lexical.json) count separately from the primary results.

The [reader diagnostic](reader_diagnostic.py) recomputes 128 single-row
scores from the original weights and captured fields on the Latin
control. The two subjects share two of eleven distinct boundary-marked
bigrams with `ਸ਼ਹਿਰ`. Zeroing just the subject-to-relation similarity
raised their scores from 0.088663 to 0.984982. No negative control
passed the threshold. This post-hoc test uses the same cases for
diagnosis. Changing the reader would require independent examples.

Two revisions of the [constructed Punjabi notices](results/latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-devanagari-bengali-gurmukhi-v1/gurmukhi)
cover canonical spelling, omitted nukta or addak, literal digits,
qualifiers and quoted word order. Each provider cited 16/16 supported
passages, clarified 4/4 ambiguities, withheld 10/10 unsupported answers
and tracked all four changes.

## Verification and replay

Run `python3 verify.py` from this directory with the ten earlier retrieval
studies alongside it, from `bcir-offline-rag-slm67` through `bcir-uc9-bengali`.
The [verifier](verify.py), [training checks](verify_training.py) and
[reader diagnostic](reader_diagnostic.py) use the Python standard
library. They check file hashes, decisions, scores, access denials,
original bytes, character splits, labels, tensors and ledger links.
Run `python3 reader_diagnostic.py` to print the sensitivity results.

For a fresh run, place both repositories in the same parent directory.
Use BCIR at `50defe12e3f138caefc4cd0b9d7f590c2cfc8c77` with the versions in [environment.json](environment.json)
and fresh output paths. Start in this directory.

```sh
HERE="$PWD"
cd ../../../Binary-Correspondence-Intermediate-Representation
export MKL_CBWR=COMPATIBLE OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
export PYTHONPATH=.:training/tools
python3 training/tools/slm/rtl_prealign.py build/gurmukhi-fits --gurmukhi
python3 training/tools/slm/hebrew_arabic_transfer.py "$HERE/.." build/uc9-thirteen --gurmukhi
python3 training/tools/slm/thaana_lexical.py "$HERE/.." build/gurmukhi-lexical.json --gurmukhi
python3 "$HERE/verify.py" --bcir . --training build/gurmukhi-fits \
    --replay build/uc9-thirteen --lexical build/gurmukhi-lexical.json
```

The optional `--bcir` check reads three original technical documents.
Retrieval replay excludes timing and peak RSS. Timings are indicative.
Exact weight replay depends on CPU and numerical libraries.
