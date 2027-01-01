# AIS-1 and UC-9 Malayalam training and retrieval

[BCIR study and commands](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/4a5becd542964a5c611b1cd20521dfeaa70b3a69/training/tools/slm/UC9_MALAYALAM.md)
 · [Scores CSV](scores.csv)
 · [Training results](prealign/summary.json)
 · [Retrieval results](results/summary.json)
 · [Reader diagnostic](reader-diagnostic.json)
 · [Epoch evidence](epochs)
 · [Paired timings](epoch-timings.json)
 · [Inventory](manifest.json)

The nineteenth profile adds the 118 assigned Malayalam characters to
the [Kannada profile](../bcir-uc9-kannada/README.md). The catalog spans
6,176 records across 54 blocks in 804,062 DER bytes. The [native receipt](native-malayalam.json)
and [C and C++ checks](native-malayalam.txt) cover the same generation.
The new tests check split O, OO and AU, nine chillu letters, 1,444 virama
pairs, exact fractions and original UTF-8 spans.

## Direct SLM-7 training

[The split](prealign/Mlym/targets.json) contains 80 training pairs and
24 evaluation pairs with disjoint scalar IDs. Each seed evaluates the
same 24 pairs. There are 11 nonspacing marks and no need to pool spacing
marks. The width-32 models run 64 AdamW steps and resume from step 32.
The [traces and checkpoints](prealign/Mlym) include the predictions,
gradients, moments and training ledger for each fit.

| Input features | Seed 101 | Seed 202 | Seed 303 | Correct / 72 | Excluding identity / 54 | Fields / 720 |
|---|---:|---:|---:|---:|---:|---:|
| Off | 16 | 14 | 17 | 47 | 29 | 273 |
| Shuffled | 18 | 15 | 16 | 49 | 31 | 474 |
| Aligned | 22 | 24 | 23 | 69 | 51 | 716 |

Aligned features had the best mean secondary and tertiary collation
errors. Feature-off had the lowest primary error. The main target is
script and category agreement. Some input fields are also reconstruction
targets. This small controlled experiment cannot establish fluency.

## Frozen reader

The original 4→16→2 reader sees decoded text. Scalar coverage of both
Malayalam query fields rose from 0/16 to 16/16 while rankings, scores
and citations stayed fixed. The table counts the same 16 questions
across two revisions once, without multiplying by profile count.

| Retrieval | First / 32 | Top three / 32 | Verified updated answers / 16 |
|---|---:|---:|---:|
| Lexical | 0 | 28 | 14 |
| Dense bigram | 0 | 32 | 16 |
| Structured | 32 | 32 | 16 |
| Hybrid | 32 | 32 | 16 |

Lexical cases 2 and 13 abstained on both revisions. The correct rows
ranked fourth in ties. [Separate depth probes](lexical.json) check
3, 4 and 8 on the endpoint profiles. Both larger depths recover
the four missed answers. The [isolated reader](reader_diagnostic.py)
accepted four wrong district relations on eight names. Appending
`ജില്ല` suppressed eight exact matches for that relation. Independent
matching, citation checks and access control remain essential.

Per method, Malayalam notices produced 16/16 supported citations, four
updates, four ambiguity decisions and ten correct abstentions. Across
the 19 profiles the archive contains 252,928 outcomes, including 228,294
earlier controls and 59,470 denials with no released text or citation.

## AIS-1 evidence

Each of 38 serving folders in [epochs](epochs) holds the canonical DER
epoch, semantic pins, admission mask, 64 consecutive original lookup
envelopes and their lengths and certificates. Each of nine training
folders binds three stage records and a checkpoint. The 7,332 detached
certificates cover 2,432 paired lookups, their proposals and delivery
decisions, 27 stages and nine exact checkpoint files. The serving
epochs use the frozen reader. The training epochs use the individual
safetensors files. A historical certificate cannot authorize a request.

The [independent verifier](verify_epochs.py) reproduces DER from the
catalog and capture metadata, recomputes the scope and admission digests,
checks the original envelope hashes and reconstructs every certificate.
The Q15 buffer digests, plan baseline and training catalog pins are fixed
controls. Replaying BCIR regenerates the underlying embeddings, registry
and plans. The [timings](epoch-timings.json) alternate the original and
bound serving paths, reversing order on the second revision. They exclude
ingest and offline archival work. Wall times remain outside certificates.

## Verification and replay

Run `python3 verify.py` here with the sixteen earlier retrieval studies
alongside this one, starting with `bcir-offline-rag-slm67` and ending with
`bcir-uc9-kannada`. [Archive checks](verify.py), [fit checks](verify_training.py),
epoch checks and the reader diagnostic use only the Python standard
library. Run `python3 reader_diagnostic.py` to print the diagnostic.

For a fresh run, place both repositories in the same parent directory.
Use BCIR at `4a5becd542964a5c611b1cd20521dfeaa70b3a69` with the versions in [environment.json](environment.json)
and fresh output paths. Start in this directory.

```sh
HERE="$PWD"
cd ../../../Binary-Correspondence-Intermediate-Representation
export MKL_CBWR=COMPATIBLE OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
export PYTHONPATH=.:training/tools
python3 training/tools/slm/rtl_prealign.py build/malayalam-fits --malayalam
python3 training/tools/slm/hebrew_arabic_transfer.py "$HERE/.." build/uc9-nineteen --malayalam
python3 training/tools/slm/thaana_lexical.py "$HERE/.." build/malayalam-lexical.json --malayalam
python3 training/tools/slm/knowledge_study.py "$HERE/.." build/uc9-nineteen \
    build/malayalam-fits build/malayalam-epochs --timings build/epoch-timings.json
diff -rq "$HERE/epochs" build/malayalam-epochs
python3 "$HERE/verify.py" --bcir . --training build/malayalam-fits \
    --replay build/uc9-nineteen --lexical build/malayalam-lexical.json
```

The optional `--bcir` check reads three original technical documents
and the plan baseline. Retrieval replay excludes timing and peak RSS.
Exact weight replay depends on CPU and numerical libraries.
