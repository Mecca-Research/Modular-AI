# BCIR model training • UC-9 Lao and AIS-4

[Training code, results and reproduction commands](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/35785ab2ce5f523a786e905f6757956a15d3cb23/training/tools/slm/UC9_LAO.md) · [Catalog join contract](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/35785ab2ce5f523a786e905f6757956a15d3cb23/training/tools/unicode/LOOKUP.md#catalog-joins)

## Read the evidence

The new profile adds 83 assigned Lao characters to the Unicode 17
catalog, for 6,457 records and 6,687 scalar tokenizer IDs. Across
three seeds the small routing model chose the right class on 67/72
held-out examples with aligned features, 52/72 with features off and
45/72 with shuffled inputs. The same 24 test pairs are used for each
seed. The frozen extractive reader is a separate model.

| Evidence | What to check |
|---|---|
| [Scores](scores.csv) and [model files](prealign/Laoo) | Nine SLM-7 runs, predictions, loss histories, checkpoints and target pins |
| [Summary](results/summary.json) and [lexical depth](lexical.json) | 22 profiles, 25 panels, byte citations, revision changes and denials |
| [Reader diagnostic](reader-diagnostic.json) | Single-candidate, overlap and district controls |
| [Knowledge epochs](epochs) | Training and serving pins, admissions, original DER lookups and certificates |
| [Queries](queries.json) and [batches](batches.json) | Plans, exact top-three rankings, execution, allocation and cache traces |
| [Joins](joins.json) | Projected columns, 60 ordered pair digests and counts, 2,816 decisions with role masks, 256 district controls |
| [Epoch](epoch-timings.json), [query](query-timings.json), [batch](batch-timings.json) and [join](join-timings.json) samples | Host observations from the first run. Timings are excluded from deterministic comparisons |
| [Native build](native-lao.json) and [gate output](native-lao.txt) | Profile pins and native conformance |
| [Environment](environment.json) and [manifest](manifest.json) | Host and dependency versions, file inventory and BCIR revision |

## Reuse and interpretation

The transfer matrix stores 334,378 outcomes. Of these, 42,978 were
executed here and 291,400 came from the pinned [Thai archive](../bcir-uc9-thai).
For those 20 earlier profiles the copy preserves original observations
and clocks. This run rematerialized every catalog and projection,
ran Lao on each profile and repeated the full Thai control. All 44
serving epochs, including their query, batch and join evidence, are
fresh. See `reused_thai_profiles` in the summary.

The Lao fixtures exercise NFC reordering, literal digits, compatibility
expansion, reversed fields, ambiguous notices and changed answers.
The district controls contain synthetic relations and values. They
do not describe current office holders or real schedules. The grant
and conflict checks remain at delivery. The collected records do not
update the model or grant permission to read future revisions.

The timings and original training run used BCIR `6fad741bdf99d8320cea63a3c9f62b5f861ef4dc`.
The replay revision linked above bounds each role join by the rows
ranked for that request. Repeating the join study on this revision
reproduced [the full ledger](joins.json) byte for byte, including
all 2,816 serving decisions. The original timing samples are retained.

## Replay

Keep this directory beside the previous UC-9 studies and
`bcir-offline-rag-slm67` under `BCIR Model Training`. From here,
run the independent verifier with Python 3.11 or later.

```sh
python3 -B verify.py
python3 -B verify.py --bcir /path/to/BCIR
```

The second command additionally checks technical source bytes and
plan pins with BCIR checked out at `35785ab2ce5f523a786e905f6757956a15d3cb23`. Both commands
verify file hashes, reconstruct test partitions and scores, validate
lookup evidence and recompute joins from raw columns and capture
fields. Use the linked training commands to rerun the models and
compare a new ledger. To recompute the full earlier matrix, omit
`--reuse-thai` and compare semantic results separately from the
reuse inventory.
