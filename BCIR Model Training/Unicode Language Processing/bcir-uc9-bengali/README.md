# UC-9 Bengali training and retrieval

[Study and commands](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/419c494f8349df7729990d1a8cc50f1d7cda7ce2/training/tools/slm/UC9_BENGALI.md)
 · [Scores CSV](scores.csv)
 · [Training results](prealign/summary.json)
 · [Retrieval results](results/summary.json)
 · [File inventory](manifest.json)

The twelfth catalog extends the [Devanagari study](../bcir-uc9-devanagari/README.md)
with all 96 assigned characters in the Unicode 17 Bengali block.
The 5,531 records occupy 730,503 DER bytes. The [native receipt](native-bengali.json)
and [log](native-bengali.txt) cover the C and C++ checks. The Python
reference checks 1,369 consonant pairs across virama, two-part vowels,
nukta composition exclusions and the original bytes of normalized text.

## Direct SLM-7 training

The [input pairs](prealign/Beng/targets.json) test agreement in
script and broad Unicode category. The 80 training pairs and 24
held-out pairs use disjoint sets of scalars. Each seed repeats the
same held-out examples. Each model ran 64 full-batch AdamW steps.

| Seed | Features off | Shuffled | Aligned |
|---|---:|---:|---:|
| 101 | 16/24 | 17/24 | 21/24 |
| 202 | 18/24 | 15/24 | 22/24 |
| 303 | 18/24 | 16/24 | 19/24 |
| Total | 52/72 | 48/72 | 62/72 |

Excluding identical pairs, aligned features scored 44/54, features
off scored 34/54 and shuffled features scored 30/54. The ten aligned
errors all came from pairs of different Bengali letters. The aligned
arm got 8/18 of those pairs right compared with 10/18 with features
off. Aligned features gave the lowest secondary and tertiary collation
errors. Turning features off gave the lowest primary error. The aligned
models can see the properties scored by field reconstruction. These
character-level tests cannot establish Bengali fluency.

The [run files](prealign/Beng) include nine final safetensors
checkpoints, predictions, optimizer digests, traces and ledgers.
Each run resumed exactly from step 32. Repeating the fits on the
[same host](environment.json) matched every training file byte for
byte. The 54 earlier fits from Hebrew through Devanagari also
reproduced. Training used no retrieval examples.

## Retrieval and citations

[Twelve profiles](results) contain 106,908 outcomes including 91,080
prior outcomes. All 24,540 denied requests withheld text and citations.
The [Bengali profile](results/latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-devanagari-bengali-v1)
covers both fields of all 16 Bengali queries, up from zero. The frozen
reader already used decoded UTF-8. Its decisions stayed the same across
catalogs.

Bigram, structured and hybrid search tracked both revisions on 16/16
pairs. Lexical search tracked 15/16. In case 4 a four-way tie put the
correct row fourth, outside the first three candidates. The separate
[depth diagnostic](lexical.json) checked both revisions on Latin and
Bengali. Both recovered 16/16 at four and eight candidates. These 192
probes count separately. The primary cutoff stayed at three.

Two revisions of the [Bengali notices](results/latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-devanagari-bengali-v1/bengali)
test canonical spellings, missing nukta, O and AU, literal digits and
quoted word order. Each provider cited 16/16 supported passages,
clarified 4/4 ambiguities, withheld 10/10 unsupported answers and tracked
four changes. The notices are constructed examples. Measuring general
retrieval quality would require independent data.

## Verification and replay

Run `python3 verify.py` from this directory with the nine earlier
retrieval studies alongside it, from `bcir-offline-rag-slm67` through
`bcir-uc9-devanagari`. The [verifier](verify.py) and [training checks](verify_training.py)
use the Python standard library. They check file hashes, source bytes,
access denials, paired decisions, character selection, labels, scores,
tensors and ledger links.

For a new run, place both repositories in the same parent directory.
Use BCIR at `419c494f8349df7729990d1a8cc50f1d7cda7ce2` with the versions in [environment.json](environment.json)
and fresh output paths. Run these commands from this directory.

```sh
HERE="$PWD"
cd ../../../Binary-Correspondence-Intermediate-Representation
export MKL_CBWR=COMPATIBLE OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
export PYTHONPATH=.:training/tools
python3 training/tools/slm/rtl_prealign.py build/bengali-fits --bengali
python3 training/tools/slm/hebrew_arabic_transfer.py "$HERE/.." build/uc9-twelve --bengali
python3 training/tools/slm/thaana_lexical.py "$HERE/.." build/bengali-lexical.json --bengali
python3 "$HERE/verify.py" --bcir . --training build/bengali-fits \
    --replay build/uc9-twelve --lexical build/bengali-lexical.json
```

The optional `--bcir` check reads three original technical documents.
Retrieval replay excludes wall times and peak RSS. Timings are indicative.
Exact weight replay depends on CPU and numerical libraries.
