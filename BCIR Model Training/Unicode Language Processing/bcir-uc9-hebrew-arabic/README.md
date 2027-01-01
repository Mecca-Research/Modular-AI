# UC-9 Hebrew and Arabic transfer

[BCIR implementation and measurements](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/7142692c917e3d0c2b4da789210a46b83c972584/training/tools/slm/UC9_HEBREW_ARABIC.md)
 · [Full summary](results/summary.json)
 · [Guest specifications](environment.json)
 · [Inventory](manifest.json)

We replayed [the original reader](../bcir-offline-rag-slm67/reader.json)
on seven cumulative Unicode catalogs, holding the weights fixed. This
adds two stages after [Armenian and Georgian](../bcir-uc9-armenian-georgian/README.md).
The two new generations contain 3,661 and 5,065 records. Arabic crosses
the single-table limit and uses two DER tables of 4,096 and 969 records.
Both share one generation and one pinned file digest.

## What changed

| Fully covered subject and relation fields | Through Georgian | Through Hebrew | Through Arabic |
|---|---:|---:|---:|
| Hebrew | 0/16 | 16/16 | 16/16 |
| Arabic | 0/16 | 0/16 | 16/16 |
| Hebrew, Arabic and Latin in a single key | 0/16 | 0/16 | 16/16 |

The new panels reached 16/16 verified switches with lexical, bigram,
structured and hybrid retrieval. A switch requires the right answer
on both revisions. The earlier UTF-8 reader already met that target.
All seven runs agree on ranks, scores, answers and citation byte ranges.
Generation-specific DER and registry bindings changed. Do not infer
a language-model improvement from the change in tokenizer coverage.

Each profile has ten panels, two revisions, 16 questions per panel
and 12 arms, including eight controls. The first five profiles match
the 20,210 earlier outcomes, including their previous bindings.
Each new language's prose panel spans user file, download and link
captures over two revisions. For each of three providers it placed
14/16 targets first, cited 16/16 and correctly withheld all 14 ambiguous
or unsupported answers. Four revised facts changed as expected. Source
hashes and end-exclusive byte offsets refer to the logical UTF-8, even
when marks are reordered for display. The older technical control still
cites only 9/12 targets with hybrid top-three retrieval.

| Scope | Decisions | Access denials included |
|---|---:|---:|
| Ten transfer panels per profile | 4,640 | 800 |
| Original passage study per profile | 299 | 95 |
| Five additional notice sets per profile | 825 | 375 |
| Seven-profile total | 40,348 | 8,890 |

No denial released text or a citation. These are repeated checks on
constructed questions and captured passages. Profiles ran in a fixed
order on one CPU guest, with no training or hardware tuning. Treat
the recorded timings as indicative.

## Reading and reproducing the archive

Each profile under [results](results) has a `transfer` directory with
the scalar tokenizer, SLM-7 feature tensor, SLM-5 Q8 projection,
inputs, per-case outputs, denials and summaries. The other directories
hold the query and passage records for the same profile. The native
[Hebrew](native-hebrew.json) and [Arabic](native-arabic.json) receipts
pin the two images and the compiled code. The corresponding
[Hebrew](native-hebrew.txt) and [Arabic](native-arabic.txt) logs cover
the native catalog and existing engines. BCIR runs the new bidi and
joining checks in the Python reference path.

Run `python3 verify.py` here with the four predecessor archives as
siblings. The manifest covers every file except itself. For a full
replay check out BCIR at `7142692c917e3d0c2b4da789210a46b83c972584` as a sibling
of Modular-AI. Use the CPU packages in [environment.json](environment.json)
and a fresh output directory.

```sh
HERE="$PWD"
BCIR="$(cd ../../../Binary-Correspondence-Intermediate-Representation && pwd)"
OUT="$BCIR/build/uc9-seven-repeat"
export MKL_CBWR=COMPATIBLE OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
cd "$BCIR"
PYTHONPATH=.:training/tools python3 training/tools/slm/hebrew_arabic_transfer.py \
  "$HERE/.." "$OUT"
python3 "$HERE/verify.py" --bcir "$BCIR" --replay "$OUT"
```

The verifier rechecks technical source bytes with `--bcir`. The replay
requires identical inputs, non-timing results and tensors, excluding
elapsed times and peak RSS. Preserve all seven profiles for UC-9 Syriac.
