# UC-9 Greek transfer and natural document retrieval

The [BCIR runner and complete methodology](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/5e5cf7770885a746d3ae2035a267f4b1683402a7/training/tools/slm/UC9_RESULTS.md)
define the two generation pins, coverage checks and evaluation. The
[prior reader and fixtures](https://github.com/Mecca-Research/Modular-AI/tree/c5d76c625b35af807b3374243eca4f50e6a25215/BCIR%20Model%20Training/bcir-offline-rag-slm67)
are an independent input. The reader weights stayed fixed.
This is a retrieval study. It includes no new decoder training.

## Paired transfer

| Measurement | UC-8b | UC-9 Greek |
|---|---:|---:|
| Character rows | 2,285 | 2,802 |
| Rows with primary script Grek | 1 | 500 |
| Greek questions with complete scalar coverage | 0/16 | 16/16 |
| Greek answer switches, lexical | 14/16 | 14/16 |
| Greek answer switches, structured | 16/16 | 16/16 |
| Greek answer switches, hybrid | 16/16 | 16/16 |
| Correct results under denied access | 160/160 | 160/160 |

Every one of the 768 trials per generation reproduced the prior
ranking, raw prediction and verified answer, including the prior
misses. All 928 envelopes per generation include the respective
source catalog identity. The Latin control reproduced all original
envelope digests. Every digest changed for Greek. The same grapheme
and word boundaries and citation spans survived.

Coverage and answer quality measure different things. The nine
previously missing Greek question scalars acquired records. The
four-feature reader still consumes field similarity. The two lexical
hash collisions persist. Keep structured Q15 for explicit keys.
The profile follows the four Greek-named blocks. Eighteen additional
Grek characters in other blocks remain outside its scope.

## Passage retrieval

Three complete, unmodified BCIR documents produced 223 passages.
The runner pins each source by path and digest. It assigns the three
files to simulated local, download and saved-link origins. No service
was contacted. Twelve manually written questions have byte anchors
that the ranker and verifier never receive.

| Method | Evidence first | Within three | MRR at three | Correct citations | Incorrect releases |
|---|---:|---:|---:|---:|---:|
| Term hash | 8/12 | 11/12 | 0.778 | 9/12 | 0 |
| Character bigrams | 8/12 | 11/12 | 0.792 | 9/12 | 0 |
| Hybrid | 9/12 | 12/12 | 0.847 | 9/12 | 0 |

The passage hybrid sums lexical and character-bigram distances.
The fixed-reader hybrid combines structured and character-bigram
distances. At k=16 no further passages were released. The strict
term check withheld three paraphrases about calibration, an offline
teacher and training budget. The sample is a small development panel.
It cannot qualify general factual QA or establish a speedup.

At k=1, all three methods flagged both ambiguous questions on the
technical documents. Each returned the right passage for all three
clarifying qualifiers and abstained on the unsupported qualifier.
For example, “decision gate” alone matched two documents. Adding
“native object emission” selected the intended heading.

Each provider also faced 19 bilingual questions in each of two revisions.
All 22 answerable cases returned the correct passage, six ambiguities
withheld the result and ten unsupported questions produced abstentions.
All four changing excerpts followed the new revision. The 95 additional
denied probes cover another reader, the freshness deadline and revocation.
They returned no text or citation.

## Files

- [Paired summary](transfer/transfer.json) contains catalog and DER sizes,
  warm open samples, feature and tokenizer pins, global and filtered
  category rankings, drift counts and per-arm metrics.
- [Control](transfer/latin-v5) and [Greek](transfer/latin-greek-v1)
  contain the exact input captures, scores, queries, row positions,
  byte citations, denial outcomes and envelope hashes. Each also contains
  the scalar tokenizer, a generation-bound copy of the same Q8 projection
  and the deterministic SLM-7 categorical indices, frozen primary bits
  and table content pin in `features.safetensors`.
- [Passage summary](passages/summary.json) links the inputs by digest.
  [Short search](passages/technical-3.json), [wider search](passages/technical-16.json),
  [clarification](passages/clarification.json), [notices](passages/notices.json)
  and [denials](passages/denials.json) record the decisions. The original
  multilingual notice bytes sit alongside them. BCIR holds the technical
  source documents. The byte spans are half-open and refer to raw UTF-8.
- [Environment](environment.json), [native receipt](native-receipt.json)
  and [native test output](native-check.txt) record the CPU guest and
  C/C++ validation. Runtime and peak memory can vary across hosts.
- [File inventory](manifest.json) covers every artifact except itself.

## Recheck

Use the BCIR revision `5e5cf7770885a746d3ae2035a267f4b1683402a7`. Set `BCIR` to the absolute checkout
path. From this archive directory, the verification command below also checks
technical citations against the original BCIR files. The remaining
steps reproduce the CPU results in new directories. The standard library
suffices for archive verification. The transfer runner requires the CPU
dependencies in the environment record.

```sh
python3 verify.py --bcir "$BCIR"
STUDY="$PWD"
WORK=$(mktemp -d)
cd "$BCIR"
export PYTHONPATH=.:training/tools OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
python3 training/tools/slm/greek_transfer.py "$STUDY/../bcir-offline-rag-slm67" "$WORK/transfer"
python3 training/tools/slm/passage_study.py "$WORK/passages"
python3 "$STUDY/verify.py" --bcir "$BCIR" --transfer "$WORK/transfer" --passages "$WORK/passages"
```

Replay compares all non-measurement fields and the exact capture and
tensor bytes. Preserve both generations for the next UC-9 Cyrillic test.
