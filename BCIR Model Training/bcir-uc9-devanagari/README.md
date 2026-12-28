# UC-9 Devanagari training and retrieval

[Study and commands](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/5821e3621cb0b92733b90d31966a94d26d1aeccf/training/tools/slm/UC9_DEVANAGARI.md)
 · [Scores CSV](scores.csv)
 · [Training results](prealign/summary.json)
 · [Retrieval results](results/summary.json)
 · [File inventory](manifest.json)

The eleventh catalog builds on the [NKo study](../bcir-uc9-nko/README.md).
It adds all 170 assigned characters in the three Devanagari blocks.
The 5,435 Unicode 17 records occupy 719,469 DER bytes. The [native
receipt](native-devanagari.json) and [log](native-devanagari.txt)
cover the C and C++ checks. The Python reference also checks all 2,809
consonant pairs across virama, canonical composition exclusions and
the byte ranges behind normalized text.

## Direct SLM-7 training

[Input pairs](prealign/Deva/targets.json) test whether two symbols
share a script and broad Unicode category. The 80 training pairs and
24 held-out pairs use disjoint sets of scalars. Each seed repeats
the same held-out examples. Each fit took 64 full-batch AdamW steps.

| Seed | Features off | Shuffled | Aligned |
|---|---:|---:|---:|
| 101 | 14/24 | 18/24 | 22/24 |
| 202 | 17/24 | 13/24 | 22/24 |
| 303 | 14/24 | 17/24 | 22/24 |
| Total | 45/72 | 48/72 | 66/72 |

Excluding identical pairs, the aligned arm got 48/54 right. The
feature-free control got 27/54 and the shuffled control got 30/54.
Aligned features gave the lowest secondary collation error. The
feature-free control had the lowest primary and tertiary errors.
The aligned arm can see the properties scored by field reconstruction.
These character-level tests cannot establish language fluency.

[Run files](prealign/Deva) include nine final safetensors checkpoints,
predictions, optimizer digests, traces and ledgers. Each run resumed
exactly at step 32. Repeating the fits on the [same host](environment.json)
reproduced every training file byte for byte. All 45 prior RTL fits
also reproduced. No retrieval examples entered training.

## Retrieval and citations

[Eleven profiles](results) contain 91,080 outcomes, including all
76,510 prior outcomes. Every one of the 20,790 denied requests withheld
text and citations. The [Devanagari profile](results/latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-devanagari-v1)
covers both fields of all 16 queries, up from zero. The reader already
used decoded UTF-8. Its decisions stayed fixed across profiles.

Bigram, structured and hybrid search tracked the correct value across
both revisions on 16/16 pairs. Lexical search tracked 14/16 at three
candidates. In two four-way ties, the correct fact ranked fourth.
The [depth diagnostic](lexical.json) checked both revisions on Latin
and Devanagari. Each recovered 16/16 at four and eight candidates.
The 192 diagnostic probes count separately from the primary study.

The constructed [Hindi notices](results/latin-greek-cyrillic-armenian-georgian-hebrew-arabic-syriac-thaana-nko-devanagari-v1/devanagari)
cover canonical spelling, conjuncts, danda boundaries, literal digits
and word order. Each provider cited 16/16 supported passages, clarified
4/4 ambiguous requests, withheld 10/10 unsupported answers and tracked
all four changes. These fixtures cannot measure general retrieval quality.

## Verification and replay

Run `python3 verify.py` from this directory with the eight previous
retrieval studies alongside it, from `bcir-offline-rag-slm67` through
`bcir-uc9-nko`. The [verifier](verify.py) and [training checks](verify_training.py)
use Python's standard library. They check inventory hashes, paired
decisions, access denials, source bytes, sample selection, labels,
scores, tensors and ledger links.

For a new replay, place both repositories in the same parent directory.
Use BCIR at `5821e3621cb0b92733b90d31966a94d26d1aeccf` with the versions in
[environment.json](environment.json) and fresh output paths. Start here.

```sh
HERE="$PWD"
cd ../../../Binary-Correspondence-Intermediate-Representation
export MKL_CBWR=COMPATIBLE OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
export PYTHONPATH=.:training/tools
python3 training/tools/slm/rtl_prealign.py build/devanagari-fits --devanagari
python3 training/tools/slm/hebrew_arabic_transfer.py "$HERE/.." build/uc9-eleven --devanagari
python3 training/tools/slm/thaana_lexical.py "$HERE/.." build/devanagari-lexical.json --devanagari
python3 "$HERE/verify.py" --bcir . --training build/devanagari-fits \
    --replay build/uc9-eleven --lexical build/devanagari-lexical.json
```

The optional `--bcir` check reads the three original technical documents.
Retrieval replay excludes wall times and peak RSS. Timings are indicative.
Exact weight replay depends on CPU and numerical libraries.
