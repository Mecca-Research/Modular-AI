# Independent comprehension probes

Keep these three panels separate. This study changes neither the checkpoints
nor any earlier outcomes. Record a frozen-text comparison, controlled
extension and supplied slots wherever the service can express the task.

## External human-written questions

Use the public test partition of [Belebele](https://huggingface.co/datasets/facebook/belebele/tree/c8e56b6fb6e58e7000e648ffb8828375ac7c059b)
at revision `c8e56b6fb6e58e7000e648ffb8828375ac7c059b`. Use one variant per
available script, 21 total. There is no coverage for Syriac, Thaana or NKo.
Use no training partition or fitted threshold. Intersect keys by source URL
and question number, ignoring answer keys. Select one item per source URL
by smallest SHA-256 of its key, then the 120 smallest hashes overall.
Keep each parallel translation with its original. Count these as 120
source questions. Do not create independent sample counts by pooling
translations.

Compare word overlap with a character-trigram ranker. Normalize by BCIR's
Unicode 17 NFC and case fold. Give a candidate credit for evidence in the
passage, emphasizing spans in the neighborhood of the question's terms.
A tie or zero evidence gives no decision. Report exact choice accuracy,
withheld responses, and wrong definite choices. Include a no-context
control and replace each passage by the next unrelated source. Report
releases under that substitution as a sensitivity test. Different articles
can express similar facts, so this is not a gold count of false answers.
Keep raw text and answers out of the repositories. Publish selection IDs,
per-variant checksums, answer indices, proposals and aggregate results.
The rankers are lexical probes, independent of the three binary readers.
Never route an unverified choice through the protected release policy.

## Controlled residence judgments

For each of 24 profiles use one agent-authored question frame,
a controlled date header and an English temporal passage with native-script
names. Teach the question form with two explicit spans and no answer label.
Test on other names. Compare the original frame with an English date
clause followed by the target language. Include context contrasts,
two answerable instances of the previous “call home” pattern,
an untrained idiom, an underspecified date, a tied assertion, a missing
subject, unrelated text and a query preceding every relevant assertion.
Use 12 questions per profile. Each of the three frozen readers sees the
same 288 questions. A lexical miss on an answerable item is an error.
Count definite releases on nulls separately. Verify the same inputs with
the Unicode scalar reference. Reopen an updated registry, swap the latest
home, and count stale answers and correct historical releases lost.

The previous 4,800 idioms are known, so check their bindings separately.
Use only the old supplied fields as controls. Do not call this a blind
test. Naturalness and morphology require fluent human review.

## Ambiguous dates

One agent wrote eight dated questions and their labels. A second agent
read the text and the decision rule without the first set of labels or
model outputs. Report agreement and all disagreements. Unknown effective
dates, a tie or no applicable assertion require refusal. An effective home
continues to the next change. This is a small annotation check by two
instances of the same model. There are no independent human reviews.

## Details set before scoring

Balance the 24 new idiom questions by target, six examples apiece of
four English expressions used in the sense of one's residence. Record
descriptive 95% paired percentile bounds for trigram minus word accuracy.
Use seed 52719 and 2,000 bootstrap resamples of the 120 complete source
clusters. Translate differences in correct counts to percentage points
by dividing by the fixed denominator and multiplying by 100.
