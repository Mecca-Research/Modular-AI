# Evidence rejection and temporal lessons

The [protocol](PROTOCOL.md) separates two questions. Can a learned
filter detect a mismatched passage without seeing the correct answer?
Can the frozen database service answer new residence questions and
withdraw results when the facts change? The first is a lexical screening
experiment. Only the second uses the three checkpoint readers and the
evidence verifier. The B0 and WG11 model runs are separate experiments.

## Passage relevance

[Bandarkar et al., ACL 2024](https://aclanthology.org/2024.acl-long.44/)
published *The Belebele Benchmark: a Parallel Reading Comprehension
Dataset in 122 Language Variants*. This experiment reuses the
[Phase 3 source pins and ranker](../../bcir-intel-phase3/comprehension/README.md)
and [upstream test material](https://huggingface.co/datasets/facebook/belebele/tree/c8e56b6fb6e58e7000e648ffb8828375ac7c059b).
The derived identifiers, feature records and predictions in
[refusal.json](refusal.json) are available under
[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
The modifications select a subset, hash source and question IDs,
substitute passages, fit a pooled filter and append scores and controls.
No passage text is republished. The experimental repartition of test
material precludes an official benchmark claim.

[refusal.py](refusal.py) takes a single question per URL. Every
translation of the same source stays in the same partition. We fit on
180 sources with 21 variants each, using aligned versus cyclically
substituted passages, then calibrate on 64 other sources. The two
evaluation panels are the previous 120 and a further 100 sources.
The 21 variants omit Syriac, Thaana and NKo. No answer label is used to
fit the six weights or the cutoff.

After BCIR NFC and case folding, use character trigrams and five-grams.
For each width, measure the fraction of question features found in the
passage, the coverage of all answer features excluding the question,
and the best individual option coverage. Empty sets score zero. Floor
each fraction to integer basis points. For each feature, sum the paired
differences between aligned and substituted passages over all 3,780
training pairs. This gives the direction of the difference between
the feature means, scaled by the pair count. Score with one integer dot
product. Sort the 1,344 substituted development scores high to low and
require a score strictly greater than the 135th. Ties, zero overlap
and an absent proposal abstain. The 10% cap applies to the pooled
development negatives alone.

The original trigram choice is unchanged whenever the filter accepts.
A rejected correct answer counts as a miss on the answerable panel.
A replacement passage may coincidentally contain an answer. A high
rejection rate on those passages alone cannot establish factual
grounding. The uncertainty intervals resample whole parallel source rows
2,000 times. They are descriptive and conditional on the fixed cyclic
substitutions, which reuse passages in neighboring rows.

The archive stores each six-element vector as six unsigned big-endian
16-bit integers in hexadecimal. Training records concatenate the true
and substituted feature vectors. Evaluation records contain the answer
index, then the three choices on intact, substituted and absent context,
followed by the three filtered choices and the two nonempty-context
feature vectors. Zero means withheld. The offline audit refits the gate,
recomputes every veto and verifies the previous trigram predictions.

### Results on intact and substituted passages

The filter admitted 134 of 1,344 substituted development contexts.
On the original and fresh evaluation sources it admitted 210 of 2,520
(8.33%) and 221 of 2,100 (10.52%) respectively. On intact passages it
admitted 96.79% and 96.71%. These are filter-only counts. The final
choice also requires a positive, unique maximum from the ranker.

| Questions | Route | Correct | Wrong | Withheld | Correct among answered | Withheld after substitution |
|---|---|---:|---:|---:|---:|---:|
| Previous 2,520 | Trigrams | 817 | 1,447 | 256 | 36.09% | 262 (10.40%) |
| Previous 2,520 | Filtered | 802 | 1,387 | 331 | 36.64% | 2,314 (91.83%) |
| Fresh 2,100 | Trigrams | 596 | 1,276 | 228 | 31.84% | 239 (11.38%) |
| Fresh 2,100 | Filtered | 586 | 1,243 | 271 | 32.04% | 1,884 (89.71%) |

On fresh sources the filter prevented 33 incorrect responses and lost
10 correct ones. Overall accuracy fell from 28.38% to 27.90%. The paired
95% interval for this change was −0.86 to −0.19 percentage points.
Abstention on substituted passages rose by 78.33 points (95% interval
+74.48 to +82.05). The corresponding intervals on the previous sources
were −0.99 to −0.28 and +78.41 to +84.13 points. Removing passages
entirely produced zero choices across both evaluations. The pooled number
hides differences by script. Only 59 of 100 substituted Tibetan prompts
were withheld on fresh sources, compared with all 100 Korean prompts.
A single threshold does not enforce a script-specific risk budget.

### Transfer to all 24 scripts

For [each lesson](lessons.tsv), replace the place with a blank, supply
two local place options and compare passage relevance for each option.
The English sentence changes only the verb between “lived” and “worked”.
This is a deliberate shift from four-choice public material to a
two-place, mixed-language probe. A date-only match and empty text are
additional controls. These scores never reach the verifier.

All 48 home and work pairs received identical scores. The filter passed
46 true residences and 46 workplace distractors. It passed no date-only
or empty contexts. Matching entities can dominate relevance even when the
relation changes. This is a direct counterexample to using this score as
evidence of residence. Keep relation verification independent and test a
future classifier on same-entity negative examples.

## Residence and revision

[residence.py](residence.py) first replays all 288 previous records,
including proposals, releases, revision behavior and proof digests.
It then compares the Phase 3 grammar, the extended route and direct slot
input in the same protected batch. The prior grammar has precedence.
Four English lessons teach the earlier misses with placeholder names
and one date. The [24 new frames](lessons.tsv) use quoted entity IDs
and two interchangeable date prefixes. The service receives only a
question and the current registry. A unique subject, dated relation and
place must be bound before an answer can be considered.

The new panel reverses the role of the two previously published places.
It tests two local questions, two English date clauses with local
questions, two previously seen idioms with changed date placement,
one untrained English idiom and five required nulls per profile.
The latter cover vague dates, ties, missing subjects, irrelevant text
and dates before the earliest fact. The two unseen expressions are
interpreted as residence by convention. The sleeping-place metaphor is
ambiguous outside this task. Frames are explicitly taught. The
experiment tests binding and recombination, with no change to model
parameters. The runner also checks 4,800 legacy bindings and runs scalar
Unicode comparisons on both snapshots of each new panel.

The revision replaces the latest residence after reopening the registry.
We check the disposition of each previously correct definite answer
and revalidate previously allowed proofs against the old reader.
The metrics describe retention in an updated database. They cannot
measure catastrophic forgetting in a learned model.

[residence.json](residence.json) stores the reference class and binding
status, then proposals and releases separated by a slash, in checkpoint
order 101, 202, 303. Values 0, 1 and 2 mean no, yes and abstention.
Revised outcomes use the extended route. These are repeated readers
over the same questions.

### Controlled results

All three readers gave the same counts. Across the original 288 items,
the replay matched the full Phase 3 records, including proofs. The
earlier misses are a repair exercise with the vocabulary now supplied.
The two independent unseen expressions in the new panel remain unsolved.

| Panel and route | Correct | Withheld | Answerable withheld | Unsupported definite |
|---|---:|---:|---:|---:|
| Original, Phase 3 | 264 / 288 | 144 | 24 | 0 |
| Original, repaired | 288 / 288 | 120 | 0 | 0 |
| New, Phase 3 | 120 / 288 | 288 | 168 | 0 |
| New, Phase 4 | 264 / 288 | 144 | 24 | 0 |
| New, direct slots | 288 / 288 | 120 | 0 | 0 |

The 144 additional correct judgments on the new panel comprised 48
local questions, 48 mixed-language date prompts and 48 recombinations
of taught English idioms. Both truly unseen English idioms failed on
all 12 examples each. Direct slots recovered those 24 answers.
The extended grammar retained every previous correct judgment. The
4,800 legacy bindings were exact. The scalar Unicode check matched 48
snapshots containing 84,409 bytes and 52,835 IDs.

For the repaired and new panels respectively, registry updates corrected
120/120 and 96/96 previously correct answers whose facts changed. Both
kept all 48 previously correct historical judgments. Of 168 and 144
old proofs, none remained valid. No unsupported or stale answers were
released.

### Review limitations

The [blind review worksheet](REVIEW.md) covers all 288 new cases.
The offline audit regenerates each input row and its opaque ID.

On a [separate review sample](review.txt), the author and a second
instance of the same model agreed on 9/9 labels under the exact-year
policy. [Per-item notes](review.json) flag the date range, the distinction
between residence and sleeping location and limited confidence in the
three scripts missing from Belebele. The second reader saw no answer key.
A reviewer could often infer the score from the quoted names and dates.
Fluent human review is outstanding, especially for Syriac agreement,
Dhivehi phrasing and NKo polarity. Quoted forms are record identifiers,
so these exercises cannot establish correct inflection or natural usage.

## Replay

Set `P4` to this language directory and `P3` to the sibling Phase 3
comprehension directory. From the BCIR root, run the portable offline
audits with the neighboring studies present.

~~~sh
python -B "$P4/refusal.py"
python -B "$P4/residence.py"
~~~

To reconstruct the public inputs, set `WORK` outside both checkouts and
use the Phase 3 downloader. Keep its inputs and generated copies outside
the repositories.

~~~sh
python -B "$P3/independent.py" fetch --cache "$WORK/belebele"
python -B "$P4/refusal.py" --cache "$WORK/belebele" --out "$WORK/replay"
cmp "$WORK/replay/refusal.json" "$P4/refusal.json"
~~~

Use an assembled BCIR working directory, the pinned Unicode catalog
and reader dependencies from the
[earlier replay](../../bcir-intel-phase3/comprehension/README.md#replay)
for the controlled study.

~~~sh
export MKL_CBWR=COMPATIBLE OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
python -B "$P4/residence.py" --catalog "$CATALOG" --out "$WORK/replay"
cmp "$WORK/replay/residence.json" "$P4/residence.json"
~~~
