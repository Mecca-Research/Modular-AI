# Independent review packet

[Worksheet](human-review.tsv) contains the 288 initial questions in
a mixed order. Subject evidence appears once even when several dated
keys describe the same history. An empty evidence field means there was
no matching subject. The two profile columns identify the script code and
lesson language. Some questions are in English and
retain names in the target script. The sheet omits answer keys and model
decisions. The answer and judgment columns are intentionally blank.
The ID is a digest prefix of the four visible input fields. It has no
task index or label. To regenerate the blank sheet from the BCIR root,
run `python -B "$P4/residence.py" --worksheet "$WORK/blank.tsv"`
with the paths defined in [the replay guide](README.md#replay).

A fluent reviewer should work from a separate copy before seeing scores.
For each question mark Y, N or U for yes, no or insufficient evidence.
Use the most recent unambiguous residence at or before the specified
year-end. Refuse when there is no precise year, no evidence of residence,
a conflict at the latest applicable date or an ambiguous identity.
A workplace alone cannot establish residence. Do not infer dates from the
order of sentences. Mark naturalness and clarity independently with Y, N
or U. Give an alternative wording where needed and flag any case where
the proposed reading of an idiom would change the answer.

Record each reviewer's languages and dialects, date and anonymous review ID
alongside their copy. Reconcile disagreements only after both independent
passes, preserving the original judgments. Do not use the adjudicated
questions for tuning a system evaluated on them. No native-speaker review
was obtained as part of this measurement. The [separate nine-item model
review](review.json) cannot stand in for a fluent human assessment.
