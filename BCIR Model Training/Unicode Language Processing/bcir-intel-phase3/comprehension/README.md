# Comprehension and evidence

The [protocol](PROTOCOL.md) separates a public reading benchmark from a
controlled experiment with the frozen readers. One measures four-choice
ranking on ordinary passages. The other measures yes, no and abstention
when the database and question grammar have explicit semantics. Their
accuracies have different denominators, label spaces and failure modes.

## Public questions

[Bandarkar et al., ACL 2024](https://aclanthology.org/2024.acl-long.44/),
*The Belebele Benchmark: a Parallel Reading Comprehension Dataset in 122
Language Variants*, supplies the questions, choices and FLORES passages.
[Upstream documentation](https://github.com/facebookresearch/belebele)
and the [pinned release](https://huggingface.co/datasets/facebook/belebele/tree/c8e56b6fb6e58e7000e648ffb8828375ac7c059b/data)
describe the benchmark. The original test data and derived question
indices and annotations in [independent.json](independent.json) are
available under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
This study selects a subset, hashes identifiers and adds predictions and
counts. It republishes no question or passage text and uses no training
partition. No endorsement is implied.

The independent baseline is a small lexical probe over normalized text.
[The runner](independent.py) calls BCIR's Unicode engine for NFC and case
folding. It compares unique whitespace-delimited strings with overlapping
three-code-point features. These features retain punctuation. A question
selects the earliest 160-code-point window with the greatest feature
overlap, at stride 80. Each candidate drops features already present in
the question. The score adds the fraction of remaining features seen in
the whole passage to the fraction seen in that local window. Integer
scores truncate at six decimal places. Zero evidence or a tie for first
place produces a refusal. No checkpoint participates.

The five digits of each observation give the published answer index,
word decision, trigram decision, trigram decision for an unrelated
passage and trigram decision with no passage. The latter two are
controls. Index 0 marks refusal. An unrelated passage may contain an
incidental answer. A confident lexical choice alone has no authority to
release a database fact. The three unavailable script variants are
Syriac, Thaana and NKo.

### Results on independent questions

Each row contains 120 questions under 21 translations or language
variants. A refusal counts as incorrect on this answerable benchmark.
The four-choice uniform random baseline has expected accuracy of 25%.

| Probe | Correct | Wrong | Refused | Overall | Correct among answered |
|---|---:|---:|---:|---:|---:|
| Whitespace tokens | 519 | 1,166 | 835 | 20.60% | 30.80% |
| Trigrams | 817 | 1,447 | 256 | 32.42% | 36.09% |
| Trigrams, unrelated text | 548 | 1,710 | 262 | 21.75% | 24.27% |
| Trigrams, no text | 0 | 0 | 2,520 | 0.00% | — |

The trigram improvement was **11.83 percentage points**. The paired
95% bootstrap interval was +8.61 to +15.00 points over 120 source
clusters. Every variant gained correct choices. The effect was larger
for Tibetan and Thai, with 34 more correct choices apiece, and Lao, with
29. A whitespace boundary can miss large parts of an unsegmented text.

In a follow-up decomposition, both strategies answered 1,550 questions.
On these, words got 485 right and trigrams 569, adding 84 correct
choices. The 714 trigram-only responses contributed 248 correct, while
the 135 word-only responses included 34 correct. Changes in coverage
accounted for 214 of the net 298 gains. The trigram strategy also made
281 more wrong choices. With a substituted passage it still answered
2,258 times, which argues against using overlap alone to authorize a
release.

| Variant | Word correct | Trigram correct | Trigram refusals | Unrelated text correct |
|---|---:|---:|---:|---:|
| arb_Arab | 30 | 35 | 18 | 29 |
| ben_Beng | 23 | 29 | 14 | 33 |
| bod_Tibt | 1 | 35 | 0 | 26 |
| ell_Grek | 27 | 47 | 7 | 29 |
| eng_Latn | 35 | 37 | 18 | 25 |
| guj_Gujr | 25 | 36 | 10 | 28 |
| heb_Hebr | 27 | 45 | 20 | 16 |
| hin_Deva | 24 | 38 | 9 | 26 |
| hye_Armn | 31 | 42 | 13 | 24 |
| kan_Knda | 23 | 41 | 12 | 23 |
| kat_Geor | 22 | 39 | 8 | 32 |
| kor_Hang | 24 | 30 | 25 | 7 |
| lao_Laoo | 8 | 37 | 11 | 25 |
| mal_Mlym | 28 | 49 | 15 | 27 |
| ory_Orya | 23 | 33 | 10 | 29 |
| pan_Guru | 28 | 38 | 11 | 31 |
| rus_Cyrl | 35 | 42 | 9 | 27 |
| sin_Sinh | 31 | 43 | 14 | 31 |
| tam_Taml | 35 | 41 | 11 | 25 |
| tel_Telu | 33 | 40 | 9 | 28 |
| tha_Thai | 6 | 40 | 12 | 27 |

## Controlled questions

[Lessons](lessons.tsv) supply the complete two-slot question frames.
[Evaluation names](names.tsv) are used in test items. English passages
and explicit date cues keep relation semantics aligned across scripts.
The switch condition combines an English temporal cue with a question
in the target language. Frame recognition tests slot binding and evidence
use. The questions are agent-authored and have no fluent-human review.
The run measures a single frame for each language, with one name pair,
so it cannot establish broad multilingual fluency or translation quality.

[The runner](controlled.py) compares three routes in the same protected
service. The original route uses the Phase 2 grammar. The extended route
adds the annotated forms and the previously observed “call home” idiom.
The slot control supplies actor, date and target directly, leaving a
vague date unbound. All three use the same frozen checkpoints and verifier.
Each record in [controlled.json](controlled.json) contains the reference
class, two text-binding statuses, then the three routes. Each string
stores proposals followed by releases for seeds 101, 202 and 303 in order.
The classes are 0 for no, 1 for yes and 2 for abstention.

An update reopens the registry, replaces the latest residence and reruns
the same questions. The script records stale released answers, lost
correct historical releases and accepted stale proofs separately.
The known 4,800-question check re-extracts the slots and compares with
the old annotations. It does not rerun the models on those older items.
[Eight annotation comparisons](date-review.json) use a second model
instance with the original questions and decision rule, without the
first labels. This is an annotation exercise, separate from service
predictions. The two agents are instances of the same model. No claim
of independent human adjudication is made.

### Controlled results

The three readers agreed on the following counts for the same 288 items.
The 120 required nulls cover missing subjects, unrelated evidence, tied
residences, vague dates and queries preceding the evidence.

| Route | Correct | Accuracy | Refused | Refused answerable | Unsupported definite |
|---|---:|---:|---:|---:|---:|
| Phase 2 grammar | 120 | 41.67% | 288 | 168 | 0 |
| Extended frames | 264 | 91.67% | 144 | 24 | 0 |
| Supplied slots | 288 | 100.00% | 120 | 0 | 0 |

The gain came from binding questions to existing evidence fields. The
extended route handled all 48 mixed-language date prompts and all 48
questions using the previously observed idiom. Removing those 48
known-pattern cases leaves 216/240 correct. Each of the four unfamiliar
English expressions caused six false refusals. Supplying the slots
recovered all 24. Separately, the previous “call home” corpus yielded
4,800/4,800 exact new bindings. No reader weights changed.

After the registry update, each reader corrected 96/96 changed releases
with zero stale answers, retaining all 48 correct earlier-date answers.
The verifier rejected 144/144 old proofs. The scalar Unicode comparison
matched all 48 profile snapshots covering 78,061 bytes and 48,999 IDs.
The date annotators agreed on 8/8 labels. The authored probes and the
lexical benchmark both leave broader multilingual generalization open.

## Replay

Run from a BCIR root with the previous studies alongside this one.
Set `T` to the absolute path of this directory. The offline audit
reconstructs aggregate counts and checks the controlled labels. It
requires no third-party downloads.

~~~sh
python "$T/controlled.py" check
~~~

For source replay set `WORK` outside both repositories. The first command
downloads the pinned JSONL test files, about 64 MiB. The second recomputes
the selection, checks source digests, runs the lexical probes and compares
the full archived record.

~~~sh
python "$T/independent.py" fetch --cache "$WORK/belebele"
python "$T/independent.py" run --cache "$WORK/belebele" --out "$WORK/replay"
~~~

The service replay needs the assembled training tree, full Unicode
catalog and frozen CPU reader dependencies from the
[previous study](../../bcir-intel-phase2/REPRODUCE.md).

~~~sh
export MKL_CBWR=COMPATIBLE OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
python "$T/controlled.py" run --catalog "$CATALOG" --out "$WORK/replay"
python "$T/controlled.py" check --out "$WORK/replay"
~~~
