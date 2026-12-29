# UC-9 Tamil training and retrieval

[BCIR study and commands](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/79d59fc0243800138592f9a1e1c2d40bc156c02d/training/tools/slm/UC9_TAMIL.md)
 · [Scores CSV](scores.csv)
 · [Training results](prealign/summary.json)
 · [Retrieval results](results/summary.json)
 · [Reader diagnostic](reader-diagnostic.json)
 · [Inventory](manifest.json)

The sixteenth catalog adds all 72 assigned characters of the Unicode 17
Tamil block to the [Odia profile](../bcir-uc9-odia/README.md). It holds
5,865 records across 51 blocks. The two DER tables use 768,134 bytes.
The 51 Tamil Supplement characters remain outside the profile.

See the [native receipt](native-tamil.json) and [C and C++ results](native-tamil.txt).
The BCIR checks exercise four vowel compositions, 1,369 ordered pairs
of letters around pulli, numbers, collation, identifiers and IDNA.
A search for `கோவை` can cite `கோவை` with both source spans of OO intact.

## Direct SLM-7 training

The [pairs](prealign/Taml/targets.json) test whether two characters
agree in script and broad category. The 80 training and 24 held-out
pairs share no scalar IDs. Tamil has only three nonspacing marks.
For Tamil alone the digest sort includes all eleven spacing marks
alongside those three. Training uses eight and evaluation uses two.
The verifier reconstructs the split independently.

| Features | Seed 101 / 24 | 202 / 24 | 303 / 24 | All / 72 | Nonidentity / 54 | Fields / 720 |
|---|---:|---:|---:|---:|---:|---:|
| Off | 14 | 17 | 16 | 47 | 29 | 249 |
| Shuffled | 16 | 18 | 15 | 49 | 31 | 480 |
| Aligned | 24 | 21 | 21 | 66 | 48 | 714 |

The [training directory](prealign/Taml) holds nine width-32 checkpoints,
predictions, loss and gradient traces, optimizer digests and resume checks.
Each model ran 64 AdamW steps. Aligned features scored 26.4 percentage
points above features off. They reduced secondary and tertiary collation
error but increased primary error. The same 24 pairs recur across seeds.
The aligned arm sees the properties it reconstructs. This small test
cannot establish Tamil fluency.

## Frozen reader

The original reader used the same weights, cutoff and top three
candidates across 19 panels and 16 profiles. Tamil field coverage
grew from 0/16 to 16/16. The retrieval outcomes stayed fixed.

| Tamil search | Evidence in top three / 32 | Correct verified changes / 16 |
|---|---:|---:|
| Lexical | 30 | 15 |
| Bigram | 32 | 16 |
| Structured | 32 | 16 |
| Hybrid | 32 | 16 |

For `கொடி௦௩` and `நகரம்`, the target ranked fourth in a four-way
lexical tie. The reader abstained on both revisions. [Depth probes](lexical.json)
on Latin and Tamil recovered the target at four and eight. These 192
probes are separate from the primary run.

The [reader diagnostic](reader_diagnostic.py) scores candidates in
isolation. The reader accepted all 32 exact fixtures and rejected 96
negatives. In 320 controlled scores it rejected exact rows sharing
two or more boundary-marked bigrams between fields. In 128 scores on
eight district names, adding `மாவட்டம்` to both subjects reduced exact
acceptances from 14/16 to 4/16. With bare names the reader accepted
`துணை மாவட்ட ஆட்சியர்` for `மாவட்ட ஆட்சியர்` twice. These authored probes
show why the selector checks the fields and source bytes independently.

The 182,800 outcomes include all 161,940 earlier controls and
42,640 denied requests. No denial released an answer or citation.
Each provider cited 16/16 supported Tamil notices, flagged four
ambiguities, withheld ten unsupported answers and tracked four changes.
The notice controls cover split spellings, missing pulli, O versus OO,
native digits, quoted word order and a Cyrillic lookalike.

## Verification and replay

Run `python3 verify.py` here with the thirteen earlier retrieval studies
alongside it, from `bcir-offline-rag-slm67` through `bcir-uc9-odia`.
The [verifier](verify.py), [training checks](verify_training.py) and
[reader diagnostic](reader_diagnostic.py) use the Python standard library.
They check digests, decisions, scores, denials, source bytes, character
splits, labels, tensors and ledger links. Run `python3 reader_diagnostic.py`
to print the diagnostic results.

For a fresh run, place both repositories in the same parent directory.
Use BCIR at `79d59fc0243800138592f9a1e1c2d40bc156c02d` with the versions in [environment.json](environment.json)
and fresh output paths. Start in this directory.

```sh
HERE="$PWD"
cd ../../../Binary-Correspondence-Intermediate-Representation
export MKL_CBWR=COMPATIBLE OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
export PYTHONPATH=.:training/tools
python3 training/tools/slm/rtl_prealign.py build/tamil-fits --tamil
python3 training/tools/slm/hebrew_arabic_transfer.py "$HERE/.." build/uc9-sixteen --tamil
python3 training/tools/slm/thaana_lexical.py "$HERE/.." build/tamil-lexical.json --tamil
python3 "$HERE/verify.py" --bcir . --training build/tamil-fits \
    --replay build/uc9-sixteen --lexical build/tamil-lexical.json
```

The optional `--bcir` check reads three original technical documents.
Retrieval replay excludes timing and peak RSS. Timings are indicative.
Exact weight replay depends on CPU and numerical libraries.
