# UC-9 Armenian and Georgian transfer

[BCIR experiment and catalog measurements](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/a552431a871eca2b976db94d99388612fdda73d4/training/tools/slm/UC9_ARMENIAN_GEORGIAN.md)
 · [Summary](results/summary.json)
 · [Machine and package versions](environment.json)
 · [File inventory](manifest.json)

Two successive opt-in catalogs extend the [Cyrillic study](../bcir-uc9-cyrillic/README.md).
The experiment keeps the original [4→16→2 reader](../bcir-offline-rag-slm67/reader.json)
frozen. Every profile uses the same six language or mixed-script panels
and the new three-script lookalike panel. No parameters were trained.

| Profile | Records | DER bytes | Scalar IDs | Armenian coverage | Georgian coverage | Lookalike coverage |
|---|---:|---:|---:|---:|---:|---:|
| [Latin](results/latin-v5) | 2,285 | 287,673 | 2,444 | 0/16 | 0/16 | 0/16 |
| [Greek](results/latin-greek-v1) | 2,802 | 361,031 | 2,971 | 0/16 | 0/16 | 0/16 |
| [Cyrillic](results/latin-greek-cyrillic-v1) | 3,308 | 428,074 | 3,485 | 0/16 | 0/16 | 0/16 |
| [Armenian](results/latin-greek-cyrillic-armenian-v1) | 3,399 | 439,033 | 3,576 | 16/16 | 0/16 | 0/16 |
| [Georgian](results/latin-greek-cyrillic-armenian-georgian-v1) | 3,573 | 460,328 | 3,753 | 16/16 | 16/16 | 16/16 |

Coverage requires every normalized question field to fit the scalar
tokenizer. The reader can access UTF-8 text on every profile. Answers,
scores, rankings and cited byte spans stayed fixed. Registry and DER
bindings changed with each generation. The older three profiles
reproduced the 6,960 outcomes archived in the previous study.

## Results on the new panels

Each arrow goes from the raw model to the independent exact selector.
Both counts are out of 16. A switch needs the correct answer on
both revisions. The exact selector checks the retrieved rows against
both query fields and replays the evidence before release.

| Panel | Lexical | Character bigrams | Structured | Hybrid |
|---|---:|---:|---:|---:|
| Armenian | 14 → 16 | 14 → 16 | 14 → 16 | 14 → 16 |
| Georgian | 14 → 14 | 16 → 16 | 16 → 16 | 16 → 16 |
| Lookalikes | 13 → 13 | 16 → 16 | 16 → 16 | 16 → 16 |

Structured and hybrid retrieval ranked the evidence first for all
32 reads on each new panel. Bigrams alone placed none first but found
all of them in the candidate set. The four literal names per suffix in
the lookalike panel are permutations of Armenian OH, Georgian LABIAL
SIGN and Cyrillic O. They share a skeleton and retain distinct keys.

### Frozen reader diagnostic

The reader abstained even with the correct row as the sole candidate
on Armenian cases 06 and 07, which use the same place name. The
[diagnostic](reader-diagnostic.json) replays every one-candidate arm
on the Latin control. It tests what happens if the similarity between
the subject and relation is zeroed in either direction. It keeps
the original weights and threshold of 0.5.

| Input setting | Score on missed rows | Correct positive decisions | Incorrect acceptances |
|---|---:|---:|---:|
| Measured inputs | 0.235154 | 220/224 | 0/672 |
| Zero subject against relation | 0.988154 | 224/224 | 0/672 |
| Zero relation against subject | 0.623284 | 224/224 | 0/672 |
| Zero both | 0.997389 | 224/224 | 0/672 |

These are four reads of two suffixes of Vanadzor. Keep the production
of the frozen scores unchanged for future comparisons. A new test set
should distinguish true and false matches at high cross-field bigram
overlap before changing the reader. None of these diagnostic inputs
were used to improve the primary results.

## Evidence and limits

Each [results](results) subdirectory corresponds to one catalog.

- `transfer/` contains 42 raw TSV captures, the tokenizer, feature
  tensors, Q8 projection, 2,688 scored cases and 560 denials.
- `passages/` holds 299 outcomes for the prior technical documents
  and bilingual notices. Hybrid retrieved 12/12 technical targets
  within three candidates and released nine correct citations.
- `cyrillic/`, `armenian/` and `georgian/` each hold 90 passage
  decisions and 75 denials. On both new notice sets each method cited
  16/16 supported answers, flagged 4/4 ambiguities and abstained on
  10/10 unsupported requests. Each tracked four changed facts.
- The C/C++ runs have separate [Armenian receipt](native-armenian.json),
  [Armenian checks](native-armenian.txt), [Georgian receipt](native-georgian.json)
  and [Georgian checks](native-georgian.txt).

All 4,400 access denials withheld the answer and citation. The 20,210
total outcomes count the same constructed questions under different
catalog bindings. These are paired comparisons. The single CPU guest
and ordered execution limit interpretation of timings.

## Reproduction

Run `python3 verify.py` here for standard-library checks on the archive,
switch counts, byte spans, native bindings and denials. The manifest
covers every file except itself. Keep the three predecessor archives
beside this one for verification against the earlier results.

For a complete reproduction, check out BCIR at `a552431a871eca2b976db94d99388612fdda73d4` as a sibling
of Modular-AI. Install the CPU packages in [environment.json](environment.json).
Start here and use a fresh output directory.

```sh
HERE="$PWD"
BCIR="$(cd ../../../Binary-Correspondence-Intermediate-Representation && pwd)"
OUT="$BCIR/build/uc9-five-repeat"
export MKL_CBWR=COMPATIBLE OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
cd "$BCIR"
PYTHONPATH=.:training/tools python3 training/tools/slm/armenian_georgian_transfer.py \
  "$HERE/.." "$OUT"
python3 "$HERE/verify.py" --bcir "$BCIR" --replay "$OUT"
python3 "$HERE/reader_diagnostic.py" --bcir "$BCIR" --results "$OUT"
```

The verifier checks the technical source bytes with `--bcir`. Fresh
results must have the exact same file set, binary payloads and JSON
data except elapsed times and peak RSS. The final command checks the
sensitivity test separately. Preserve all five profiles for UC-9 Hebrew.
