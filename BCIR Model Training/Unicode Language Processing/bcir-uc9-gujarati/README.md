# UC-9 Gujarati training and retrieval

[Study and commands](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/8a7940d0c7f202df82337b522b58ba91c0901ac7/training/tools/slm/UC9_GUJARATI.md)
 · [Scores CSV](scores.csv)
 · [Training results](prealign/summary.json)
 · [Retrieval results](results/summary.json)
 · [Reader diagnostic](reader-diagnostic.json)
 · [File inventory](manifest.json)

The fourteenth Unicode 17 profile adds 91 assigned characters to
the [Gurmukhi control](../bcir-uc9-gurmukhi/README.md). The catalog
contains 5,702 records in 49 blocks. Its DER tables occupy 749,920
bytes. The [native receipt](native-gujarati.json) and [log](native-gujarati.txt)
cover the C and C++ checks. The Python checks cover all 1,225 pairs
of Gujarati consonants joined by virama. Each forms one word and one
grapheme at all ten UTF-8 splits. Reordering nukta ahead of virama
preserves each mark's original byte span.

## Direct SLM-7 training

The [input pairs](prealign/Gujr/targets.json) test whether two
characters share a script and broad Unicode category. The 80 training
pairs and 24 held-out pairs use disjoint characters. Each seed repeats
the same held-out examples. Each fit ran 64 full-batch AdamW steps.

| Seed | Features off | Shuffled | Aligned |
|---|---:|---:|---:|
| 101 | 17/24 | 15/24 | 18/24 |
| 202 | 16/24 | 14/24 | 18/24 |
| 303 | 14/24 | 17/24 | 22/24 |
| Total | 47/72 | 46/72 | 58/72 |

Excluding identical pairs, aligned features scored 40/54, features
off 29/54 and shuffled features 28/54. The aligned arm improved on
different-letter pairs (13/18 versus 5/18 with features off) and
lost ground on letter-mark pairs (9/18 versus 12/18). Aligned
features gave the lowest secondary and tertiary collation errors.
Features off gave the lowest primary error. The aligned arm sees
the fields it reconstructs. These tests cannot establish Gujarati
fluency.

The [run files](prealign/Gujr) include nine safetensors checkpoints,
predictions, optimizer digests, traces and ledgers. All nine fits
resumed exactly at step 32. Repeating them on the [same host](environment.json)
reproduced every training file byte for byte. All 72 previous fits from
Hebrew through Gurmukhi also reproduced. Training used no retrieval
examples.

## Frozen reader and citations

[Fourteen profiles](results) contain 142,338 outcomes, including
all 123,994 earlier outcomes. All 32,970 denied requests withheld
answers and citations. The [Gujarati profile](results/latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-devanagari-bengali-gurmukhi-gujarati-v1)
covers both fields of 16/16 Gujarati queries, up from 0/16. The
reader already used decoded UTF-8 and its decisions stayed fixed.

With three candidates, structured, hybrid and bigram search tracked
all 16 changed answers. Lexical search tracked 14/16. The correct
row came fourth for `સુરત૦૧` and `શાળા૦૭` with relation `શહેર`.
Both queries recovered at depths four and eight. The 192
[depth probes](lexical.json) count separately.

The [reader diagnostic](reader_diagnostic.py) recomputes 128
single-candidate scores from the original weights and captures.
The reader accepted all 32 exact matches and rejected 96 negatives.
A separate synthetic panel varies bigram overlap between five-letter
fields. At zero overlap a one-letter error in the relation scored
0.547523, above the 0.5 threshold. With two shared bigrams an exact
match scored only 0.038586. The 320 controlled scores repeat 20 input
patterns. They test the reader in isolation. They do not measure
natural query frequencies or modify the release decision.

The [Gujarati notices](results/latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-devanagari-bengali-gurmukhi-gujarati-v1/gujarati) use two revisions
of a file, a download and a link. They cover reordered marks, missing
nukta, candra O versus O, digits, quoted order and qualifications.
Each provider cited 16/16 supported passages, clarified 4/4 ambiguities,
withheld 10/10 unsupported answers and tracked all four changes.

## Verification and replay

Run `python3 verify.py` in this directory with the eleven earlier
retrieval studies alongside it, from `bcir-offline-rag-slm67` through
`bcir-uc9-gurmukhi`. The [verifier](verify.py), [training checks](verify_training.py)
and [reader diagnostic](reader_diagnostic.py) use the Python standard
library. They check file hashes, predictions, scores, access denials,
original bytes, character splits, labels, tensors and ledger links.
Run `python3 reader_diagnostic.py` to print the two reader tests.

For a fresh run, place both repositories in the same parent directory.
Use BCIR at `8a7940d0c7f202df82337b522b58ba91c0901ac7` with the versions in [environment.json](environment.json)
and fresh output paths. Start in this directory.

```sh
HERE="$PWD"
cd ../../../Binary-Correspondence-Intermediate-Representation
export MKL_CBWR=COMPATIBLE OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
export PYTHONPATH=.:training/tools
python3 training/tools/slm/rtl_prealign.py build/gujarati-fits --gujarati
python3 training/tools/slm/hebrew_arabic_transfer.py "$HERE/.." build/uc9-fourteen --gujarati
python3 training/tools/slm/thaana_lexical.py "$HERE/.." build/gujarati-lexical.json --gujarati
python3 "$HERE/verify.py" --bcir . --training build/gujarati-fits \
    --replay build/uc9-fourteen --lexical build/gujarati-lexical.json
```

The optional `--bcir` check reads three original technical documents.
Retrieval replay excludes timing and peak RSS. Timings are indicative.
Exact weight replay depends on CPU and numerical libraries.
