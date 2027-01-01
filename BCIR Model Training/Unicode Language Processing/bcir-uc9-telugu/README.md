# UC-9 Telugu training and retrieval

[BCIR study and commands](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/c74faddf1997f348648fe784ad7647ba2d3c9317/training/tools/slm/UC9_TELUGU.md)
 · [Scores CSV](scores.csv)
 · [Training results](prealign/summary.json)
 · [Retrieval results](results/summary.json)
 · [Reader diagnostic](reader-diagnostic.json)
 · [Inventory](manifest.json)

The seventeenth catalog adds all 101 assigned Telugu characters in
Unicode 17 to the [Tamil profile](../bcir-uc9-tamil/README.md).
It holds 5,966 records across 52 blocks and uses 779,768 DER bytes.
See the [native receipt](native-telugu.json) and [C and C++ results](native-telugu.txt).

The BCIR checks cover U+0C5C TELUGU ARCHAIC SHRII, 1,521 consonant
pairs around virama, decimal and historical fraction digits, collation,
security and IDNA. A search for `మైత్రి` can cite the raw spelling
`మైత్రి`. Even when U+0C55 separates the two components of AI, the
composed sign retains just the original contributing byte ranges.

## Direct SLM-7 training

The [input pairs](prealign/Telu/targets.json) test agreement in script
and broad category. The 80 training and 24 evaluation pairs have no
scalar IDs in common. The verifier independently reconstructs the
Unicode 17 letter and nonspacing mark inventories. Eight marks go
to training. The next two in digest order go to evaluation.

| Features | Seed 101 / 24 | 202 / 24 | 303 / 24 | All / 72 | Nonidentity / 54 | Fields / 720 |
|---|---:|---:|---:|---:|---:|---:|
| Off | 15 | 13 | 19 | 47 | 29 | 272 |
| Shuffled | 18 | 19 | 17 | 54 | 36 | 475 |
| Aligned | 24 | 21 | 22 | 67 | 49 | 718 |

The [training directory](prealign/Telu) includes nine width-32
checkpoints, predictions, losses, gradient traces, optimizer digests
and resume checks. Each fit ran 64 AdamW steps. Aligned features
scored 27.8 percentage points above features off. They reduced
secondary and tertiary collation error but increased primary error.
The aligned arm sees the properties it reconstructs. All three seeds
repeat the same 24 examples. This experiment cannot establish fluency.

## Frozen reader

The original weights, cutoff and top three candidates remain fixed
across 20 panels and 17 profiles. Complete scalar coverage rose from
0/16 to 16/16 Telugu queries. The reader already used decoded text.

| Telugu search | First / 32 | Top three / 32 | Correct verified changes / 16 |
|---|---:|---:|---:|
| Lexical | 0 | 32 | 16 |
| Bigram | 0 | 32 | 16 |
| Structured | 32 | 32 | 16 |
| Hybrid | 32 | 32 | 16 |

Lexical and bigram search ranked the correct row second every time.
The separate [lexical probes](lexical.json) on Latin and Telugu
verified all 192 answers across depths three, four and eight.

The [reader diagnostic](reader_diagnostic.py) checks single candidates
in isolation. It accepted 32 exact fixtures and rejected 96 negatives.
Across 320 synthetic scores, exact matches fell below threshold when
the two fields shared at least two boundary-marked bigrams. A further
128 scores use eight place names. Adding `జిల్లా` to both subjects
reduced exact acceptances from 16/16 to 8/16. With bare names the
reader accepted `అదనపు జిల్లా కలెక్టర్` for `జిల్లా కలెక్టర్` four times.
The selector checks the fields and evidence independently.

The 204,918 outcomes include 182,800 earlier controls and 47,940
denied requests. No denial released an answer or citation. Each
provider cited 16/16 supported Telugu notices, flagged four ambiguities,
withheld ten unsupported answers and tracked four changes. The notices
exercise split AI spellings, missing virama, digits, quoted word order
and a Cyrillic lookalike.

## Verification and replay

Run `python3 verify.py` here with the fourteen earlier retrieval
studies alongside it, from `bcir-offline-rag-slm67` through
`bcir-uc9-tamil`. The [verifier](verify.py), [training checks](verify_training.py)
and [reader diagnostic](reader_diagnostic.py) use the Python standard
library. They check hashes, decisions, scores, denials, original bytes,
character splits, labels, tensors and ledger links. Run
`python3 reader_diagnostic.py` to print the diagnostics.

For a fresh run, place both repositories in the same parent directory.
Use BCIR at `c74faddf1997f348648fe784ad7647ba2d3c9317` with the versions in [environment.json](environment.json)
and fresh output paths. Start in this directory.

```sh
HERE="$PWD"
cd ../../../Binary-Correspondence-Intermediate-Representation
export MKL_CBWR=COMPATIBLE OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
export PYTHONPATH=.:training/tools
python3 training/tools/slm/rtl_prealign.py build/telugu-fits --telugu
python3 training/tools/slm/hebrew_arabic_transfer.py "$HERE/.." build/uc9-seventeen --telugu
python3 training/tools/slm/thaana_lexical.py "$HERE/.." build/telugu-lexical.json --telugu
python3 "$HERE/verify.py" --bcir . --training build/telugu-fits \
    --replay build/uc9-seventeen --lexical build/telugu-lexical.json
```

The optional `--bcir` check reads three original technical documents.
Retrieval replay excludes timing and peak RSS. Timings are indicative.
Exact weight replay depends on CPU and numerical libraries.
