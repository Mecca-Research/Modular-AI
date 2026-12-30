# UC-9 Kannada training and retrieval

[BCIR study and commands](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/e1e3e3e79c655e00126a8eed93a1f2fc68900a65/training/tools/slm/UC9_KANNADA.md)
 · [Scores CSV](scores.csv)
 · [Training results](prealign/summary.json)
 · [Retrieval results](results/summary.json)
 · [Reader diagnostic](reader-diagnostic.json)
 · [Inventory](manifest.json)

The eighteenth catalog adds all 92 assigned Kannada characters from
Unicode 17 to the [Telugu profile](../bcir-uc9-telugu/README.md).
It contains 6,058 records across 53 blocks and uses 790,210 DER bytes.
The [native receipt](native-kannada.json) and [C and C++ results](native-kannada.txt)
cover the same generation as the training inputs.

All three spellings `ಕೋ`, `ಕೋ` and `ಕೋ` normalize to the same
text. In the last spelling the OO sign retains three ranges in the
original UTF-8. The tests check both composition steps, the other
vowel signs, canonical reordering and 3,364 virama sequences.

## Direct SLM-7 training

The [input pairs](prealign/Knda/targets.json) test agreement in script
and broad category. Training and evaluation contain 80 and 24 pairs,
with disjoint scalar IDs. Kannada supplies only eight nonspacing marks.
The verifier reconstructs all 58 letters and the combined pool of
eight nonspacing and fifteen spacing marks. It sorts by UTF-8 digest,
checks the eight training marks and reserves U+0CC3 and U+0CD5 for
evaluation.

| Features | Seed 101 / 24 | 202 / 24 | 303 / 24 | All / 72 | Nonidentity / 54 | Fields / 720 |
|---|---:|---:|---:|---:|---:|---:|
| Off | 15 | 15 | 17 | 47 | 29 | 243 |
| Shuffled | 16 | 16 | 17 | 49 | 31 | 490 |
| Aligned | 22 | 24 | 22 | 68 | 50 | 718 |

The [training directory](prealign/Knda) includes nine width-32
checkpoints, predictions, losses, gradient traces, optimizer digests
and resume checks. Each fit ran 64 AdamW steps. The aligned models
made four errors, all on pairs of different Kannada letters.
Features off gave the lowest primary collation error, aligned the
lowest secondary error and shuffled the lowest tertiary error.
Aligned models see the properties the field head reconstructs.
The three seeds repeat the same 24 examples. These scores measure
character properties and cannot establish language fluency.

## Frozen reader

The original reader, cutoff and top three candidates remain fixed
across 21 panels and 18 profiles. Full scalar coverage rose from
0/16 to 16/16 Kannada queries. The reader already used decoded text.

| Kannada search | First / 32 | Top three / 32 | Correct verified changes / 16 |
|---|---:|---:|---:|
| Lexical | 0 | 30 | 15 |
| Bigram | 0 | 32 | 16 |
| Structured | 32 | 32 | 16 |
| Hybrid | 32 | 32 | 16 |

A four-way lexical tie placed the answer for `ಕೋಣೆ೧೧` and `ನಗರ`
fourth in both revisions. At depth three the system abstained.
The [192 separate probes](lexical.json) cover the Latin and Kannada
profiles. Each recovered 32/32 answers at depths four and eight.

The [reader diagnostic](reader_diagnostic.py) recomputes scores on
individual candidates. The reader accepted 32 exact fixtures and
rejected 96 negatives. Across 320 synthetic scores, exact matches
fell below threshold at two or more shared boundary-marked bigrams.
On 128 authored place-label probes it accepted 23/32 exact matches
and 7/32 wrong relations. Adding `ಜಿಲ್ಲೆ` to the subjects suppressed
all eight exact matches for `ಜಿಲ್ಲಾಧಿಕಾರಿ`. Independent field and
citation checks remain necessary.

The 228,294 outcomes include 204,918 historical controls and 53,550
denied requests. No denial released text or a citation. Each provider
cited 16/16 supported Kannada notices, identified four ambiguities,
withheld ten unsupported answers and tracked four changes. Queries
for `ಕೋಲಾರ` and `ಮೈಸೂರು` return the original bytes for `ಕೋಲಾರ`
and `ಮೈಸೂರು`.

## Verification and replay

Run `python3 verify.py` here with the fifteen earlier retrieval
studies alongside it, from `bcir-offline-rag-slm67` through
`bcir-uc9-telugu`. The [verifier](verify.py), [training checks](verify_training.py)
and [reader diagnostic](reader_diagnostic.py) use the Python standard
library. They check hashes, decisions, scores, denials, original bytes,
character splits, labels, tensors and ledger links. Run
`python3 reader_diagnostic.py` to print the diagnostics.

For a fresh run, place both repositories in the same parent directory.
Use BCIR at `e1e3e3e79c655e00126a8eed93a1f2fc68900a65` with the versions in [environment.json](environment.json)
and fresh output paths. Start in this directory.

```sh
HERE="$PWD"
cd ../../../Binary-Correspondence-Intermediate-Representation
export MKL_CBWR=COMPATIBLE OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
export PYTHONPATH=.:training/tools
python3 training/tools/slm/rtl_prealign.py build/kannada-fits --kannada
python3 training/tools/slm/hebrew_arabic_transfer.py "$HERE/.." build/uc9-eighteen --kannada
python3 training/tools/slm/thaana_lexical.py "$HERE/.." build/kannada-lexical.json --kannada
python3 "$HERE/verify.py" --bcir . --training build/kannada-fits \
    --replay build/uc9-eighteen --lexical build/kannada-lexical.json
```

The optional `--bcir` check reads three original technical documents.
Retrieval replay excludes timing and peak RSS. Timings are indicative.
Exact weight replay depends on CPU and numerical libraries.
