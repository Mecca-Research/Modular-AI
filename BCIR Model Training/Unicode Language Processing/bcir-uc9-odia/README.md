# UC-9 Odia training and retrieval

[BCIR study and commands](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/db7e7961c7449f4fe2b1d2a96f3a9fefd9229d48/training/tools/slm/UC9_ODIA.md)
 · [Scores CSV](scores.csv)
 · [Training results](prealign/summary.json)
 · [Retrieval results](results/summary.json)
 · [Reader diagnostic](reader-diagnostic.json)
 · [Inventory](manifest.json)

The fifteenth catalog adds 91 characters in the Unicode 17 Oriya
block to the [Gujarati profile](../bcir-uc9-gujarati/README.md).
The catalog holds 5,793 records across 50 blocks. Its two DER tables
use 760,108 bytes. See the [native receipt](native-odia.json) and
[C and C++ results](native-odia.txt).

The Python checks cover all 1,444 consonant pairs with intervening
virama, three two-part vowels, two excluded nukta letters, six
fractions, digits, identifiers and IDNA. A query for `ଓଡ଼ିଆ` can cite
the original spelling `ଓଡ଼ିଆ`. The normalized DDA and nukta both refer
to the bytes of the single RRA in the capture.

## Direct SLM-7 training

The [input pairs](prealign/Orya/targets.json) test agreement in script
and broad Unicode category. The 80 training pairs and 24 held-out pairs
use disjoint characters. Each seed repeats the same held-out pairs.
The width-32 models each ran 64 full-batch AdamW steps.

| Seed | Features off | Shuffled | Aligned |
|---|---:|---:|---:|
| 101 | 14/24 | 17/24 | 20/24 |
| 202 | 15/24 | 16/24 | 23/24 |
| 303 | 15/24 | 17/24 | 23/24 |
| Total | 44/72 | 50/72 | 66/72 |

Excluding identical pairs, aligned features scored 48/54, features off
26/54 and shuffled features 32/54. The aligned models missed four
other-letter pairs and two letter-mark pairs. They gave the lowest
secondary and tertiary collation errors. Features off gave the lowest
primary error. The aligned models see the fields they reconstruct.
These character measurements cannot establish Odia fluency.

The [run files](prealign/Orya) include nine safetensors checkpoints,
predictions, optimizer digests, traces and ledgers. All nine fits
resumed exactly at step 32. Repeating them on the [same host](environment.json)
reproduced every training file byte for byte. The 81 earlier fits from
Hebrew through Gujarati also reproduced. Training used no retrieval
examples.

## Frozen reader and citations

[Fifteen profiles](results) contain 161,940 outcomes including
142,338 earlier outcomes. All 37,650 denied requests withheld both
answers and citations. The [Odia profile](results/latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-devanagari-bengali-gurmukhi-gujarati-odia-v1)
covers both fields of all 16 Odia queries, up from zero. The reader
already used decoded UTF-8 and kept its decisions across catalogs.

At three candidates, structured, hybrid and bigram search tracked
all 16 changed answers. Lexical search tracked 15/16. The correct
row for `ଓଡ଼ିଆ୦୬` and `ସହର` came fourth in a four-way tie. The
192 [depth probes](lexical.json) on Latin and Odia found both
revisions at depths four and eight.

The [reader diagnostic](reader_diagnostic.py) recomputes 128
single-candidate scores from the original weights and captures.
All 32 exact rows passed and all 96 negatives failed. The controlled
overlap experiment repeats 20 input patterns across 320 synthetic
scores. Another 128 scores use eight authored district labels with
two relations, each with and without a district suffix. Appending
`ଜିଲ୍ଲା` to both matching subjects reduced acceptance of exact
`ଜିଲ୍ଲାପାଳ` matches from 8/8 to 0/8. With bare names the reader
accepted `ଉପଜିଲ୍ଲାପାଳ` for that relation in all eight cases.
The `ମୁଖ୍ୟାଳୟ` controls retained every exact match and rejected
all negatives. These diagnostics test the reader alone and release
no answers. They cannot estimate production error rates.

The [Odia notices](results/latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-devanagari-bengali-gurmukhi-gujarati-odia-v1/odia) use two revisions each
of a file, a download and a link. Each search provider cited 16/16
supported passages, clarified 4/4 ambiguities, withheld 10/10
unsupported answers and tracked all four changes. Tests also check
canonical spelling, literal digits, missing nukta, quoted word order
and different vowel signs.

## Verification and replay

Run `python3 verify.py` here with the twelve earlier retrieval studies
alongside it, from `bcir-offline-rag-slm67` through `bcir-uc9-gujarati`.
The [verifier](verify.py), [training checks](verify_training.py) and
[reader diagnostic](reader_diagnostic.py) use the Python standard
library. They check hashes, decisions, scores, access denials, original
bytes, character splits, labels, tensors and ledger links.
Run `python3 reader_diagnostic.py` to print the reader tests.

For a fresh run, place both repositories in the same parent directory.
Use BCIR at `db7e7961c7449f4fe2b1d2a96f3a9fefd9229d48` with the versions in [environment.json](environment.json)
and fresh output paths. Start in this directory.

```sh
HERE="$PWD"
cd ../../../Binary-Correspondence-Intermediate-Representation
export MKL_CBWR=COMPATIBLE OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
export PYTHONPATH=.:training/tools
python3 training/tools/slm/rtl_prealign.py build/odia-fits --odia
python3 training/tools/slm/hebrew_arabic_transfer.py "$HERE/.." build/uc9-fifteen --odia
python3 training/tools/slm/thaana_lexical.py "$HERE/.." build/odia-lexical.json --odia
python3 "$HERE/verify.py" --bcir . --training build/odia-fits \
    --replay build/uc9-fifteen --lexical build/odia-lexical.json
```

The optional `--bcir` check reads three original technical documents.
Retrieval replay excludes timing and peak RSS. Timings are indicative.
Exact weight replay depends on CPU and numerical libraries.
