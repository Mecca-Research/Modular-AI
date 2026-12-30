# AIS-2 lookup programs and UC-9 Sinhala

[BCIR study and reproduction commands](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/1594dc5ef6b44378160824ee8e6baf706ee292c5/training/tools/slm/UC9_SINHALA.md)
 · [Scores](scores.csv)
 · [Training](prealign/summary.json)
 · [Retrieval](results/summary.json)
 · [Reader diagnostic](reader-diagnostic.json)
 · [Epoch evidence](epochs)
 · [Query evidence](queries.json)
 · [Manifest](manifest.json)

This release adds 91 characters in the Sinhala block and twenty
Sinhala Archaic Numbers to the [Malayalam study](../bcir-uc9-malayalam/README.md).
The catalog contains 6,287 records in 56 blocks. Its two DER pages
occupy 817,986 bytes. The [native receipt](native-sinhala.json) and
[conformance log](native-sinhala.txt) identify the tested generation.

## Direct SLM-7 training

The nine models predict whether two characters have the same script
and broad category. Each fit uses 80 training pairs, 24 disjoint
evaluation pairs and 64 full-batch AdamW steps. Two training runs
and a step-32 resume check the resulting weights. The Sinhala mark
pool includes the six Mn and fifteen Mc characters. The held-out marks
are U+0DCF and U+0D81.

| Features | Seed 101 | Seed 202 | Seed 303 | Total | Record fields |
|---|---:|---:|---:|---:|---:|
| Off | 17 | 16 | 17 | 50/72 | 251/720 |
| Shuffled | 14 | 13 | 18 | 45/72 | 513/720 |
| Aligned | 24 | 23 | 23 | 70/72 | 696/720 |

The three seeds repeat the same examples. Both aligned misses involved
two different Sinhala letters. Aligned inputs expose properties used
as field targets. The reconstruction figures and routing scores measure
this small classification experiment. Feature-off gives the lowest
primary collation error. Aligned features give the lowest secondary
and tertiary errors. The [target pairs](prealign/Sinh/targets.json)
and per-run JSON files accompany the nine SafeTensors checkpoints.

## Retrieval and verification

The frozen reader sees decoded UTF-8 across all twenty profiles.
Only the last scalar vocabulary covers both fields of all sixteen
Sinhala questions. Over two source revisions, structured and hybrid
retrieval rank the correct row first 32/32 times. The bigram method
finds 32/32 within three. Lexical retrieval finds 30/32. For case 8,
a four-way tie places the answer fourth on both revisions. The
[separate depth sweep](lexical.json) recovers both at depth four.

A district-label diagnostic catches seven wrong-relation accepts in
eight trials on one bare-name panel. Adding the district suffix
drops exact acceptance from eight to zero. The [diagnostic](reader_diagnostic.py)
recomputes reader scores with and without cross-field inputs.
These proposal-only cases remain visible. A release requires an exact
authorized pair, a replayed ranking and an original-byte citation.

Each profile includes 23 transfer panels, 299 earlier passage cases
and eighteen sets of notices. The 278,820 outcomes include 252,928
prior controls and 65,700 denials. All denials withheld text and
citations. The 49 knowledge epochs bind 7,716 detached certificates
for lookup, inference, actions, training stages and checkpoints.

## AIS-2 evidence

`queries.json` records the six-operation StreamPacks in DER hex,
their schedules, solver certificates and candidate vectors. The
baseline covers 29 public requests and twelve packed fixtures.
Updating the LLVM cost guide changed the corpus fingerprint. The pinned
decisions stayed identical. These epochs and certificates bind the updated
baseline. Use each study's own BCIR revision for source checks.
All 6,720 candidate records and 984 winners agree with the reference.
The public baseline specifies predicates and plans. For the row test
both sides encode the same request name with lexical-hash-v1.
All winners use exact Q15. The two TMSAO-1 certificates per program
cover the dispatch graph under the declared planning model.

Each of 2,560 serving comparisons includes the original envelope
digest, rows and signed-Q15 squared distances, realized scans, price and
a digest of the reader scores, proposal and release. The
[standalone verifier](verify_query.py) independently projects the
captured fields and ranks every authorized fact. The [epoch verifier](verify_epochs.py)
reconstructs the DER records and detached proofs. The [epoch](epoch-timings.json)
and [query](query-timings.json) timing files contain measured nanoseconds.
Their values remain outside deterministic replay. Query times cover
plan rechecking, DER decoding, execution and the native bridge where
applicable. They exclude the reader and source fetch.

## Replay

Keep the other studies in the same parent folder. From this directory,
`python3 -B verify.py` checks the manifest, earlier controls, checkpoints,
receipts, programs, prices and Sinhala rankings using the standard
library. The BCIR study linked above gives the full build commands.
Use the pinned BCIR source for technical citations and the plan baseline.
The commands assume sibling checkouts named `Modular-AI` and `BCIR`.
The [environment](environment.json) records the numerical libraries
and host. Exact weight replay depends on them.

```sh
HERE="$PWD"
cd ../../../BCIR
export MKL_CBWR=COMPATIBLE OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
export PYTHONPATH=.:training/tools
S=training/tools/slm
python3 "$S/rtl_prealign.py" build/sinhala-fits --sinhala
python3 "$S/hebrew_arabic_transfer.py" "$HERE/.." build/uc9-twenty --sinhala
python3 "$S/thaana_lexical.py" "$HERE/.." build/sinhala-lexical.json --sinhala
python3 "$S/knowledge_study.py" "$HERE/.." build/uc9-twenty build/sinhala-fits build/sinhala-epochs --sinhala
python3 "$S/query_study.py" "$HERE/.." build/uc9-twenty build/sinhala-epochs build/queries.json
cmp build/queries.json "$HERE/queries.json"
diff -rq build/sinhala-epochs "$HERE/epochs"
python3 "$HERE/verify.py" --bcir . --training build/sinhala-fits \
    --replay build/uc9-twenty --lexical build/sinhala-lexical.json
```

The retrieval comparison excludes elapsed times and peak memory.
Replaying the original deterministic query evidence requires the
source, the earlier studies and a native C compiler.
