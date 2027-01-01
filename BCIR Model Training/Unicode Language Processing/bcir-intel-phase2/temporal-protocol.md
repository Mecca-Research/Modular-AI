# Phase 2 temporal extension

## Design registered before running the extractor

Keep the three balanced readers and their veto policy frozen. Fit a finite rule
inventory to the eight open development families for each of 24 profiles.
Generalize *only* marked spans for actor, place, date and clause, retaining
polarity and role. Learn front and trailing date frames independently of the
clause. Use full matches, refuse nonunique bindings and keep the previous
extractor for every construction it already recognizes. Compare the previous
text route, the composed text route and supplied slots on identical captures.
Only text reaches the extractor. No control labels or candidate answers enter
the reader.

Use these combinations for lessons, in affirmative and negative polarity.

| Clause | Date |
|---|---|
| Had A made P their home | by Y |
| Had A made P their workplace | As of Y, … |
| Was P A's workplace | By Y, … |
| Had record A been dated at P | by Y |

1. **Known repair.** Re-extract all 72,000 previously amended questions.
   Require identical bindings everywhere except the 960 known unbound
   changed-home questions. Verify the Phase 1 compressed trace commitment.
   Execute the changed questions in their original full eight-world captures.
   Require parity of proposals, confidences, releases and proofs with the
   previous supplied-slot records. Reuse unchanged records explicitly.
   The closed timeline reports the latest assertion applicable at the
   requested year, including for “by” questions. This convention is narrower
   than unrestricted English.
2. **New controls.** For each profile generate 200 new families of twelve
   questions from previously unseen identifiers using a deterministic
   permutation, varying year and order of evidence. Use seed 52719.
   Combine an “As of” prefix with the home clause, a “By” prefix with
   the active workplace clause, and a trailing date with the inverted
   workplace clause. Include a positive/negative pair, changed roles,
   prior state, obsolete and future targets, one familiar question,
   and one unfamiliar idiom per family. Count failure on that idiom as
   an error on an answerable question. Balance its true and false labels.
   Four nulls per family cover absent subject, unresolved pronoun, tie
   and a query earlier than all evidence.
3. **New datelines.** On 32 independently written dated headings per script,
   put the date before the record clause. Contrast a matching with a wrong
   heading, negate the match and use an earlier unsupported year. The
   current-year question asks about the first printed heading token.
   A record first appearing after the cutoff provides no evidence.
   The historical source authors are disjoint. Script aliases and English
   questions are synthetic, and each of the 32 source lines recurs across
   24 profiles. Keep these results separate.

Record confusion counts, refusals on answerable items, definite answers
on nulls, lost correct releases, extracted slots, and submitted versus
released answers per seed and profile. Report one item count for three
readers. Check fresh question and context encodings against the scalar
reference. Keep the training checkpoint digests fixed. These tests measure
the effect of a finite extraction grammar and new source adapter. They
cannot establish general comprehension, training retention or translation.

## Public sources

[Mark Twain's Letters, volume 2](https://www.gutenberg.org/ebooks/3194)
is the lesson source, arranged by Albert Bigelow Paine (1917 collection).
[The Letters of Charles Dickens, volume 1](https://www.gutenberg.org/ebooks/25852)
is the evaluation source, edited by Mamie Dickens and Georgina Hogarth
(1880 edition). These editions are public domain in the United States.
The small printed dateline extracts preserve punctuation and transcription
markers. They carry no endorsement. Full source byte commitments and
one-based line numbers appear in [temporal-datelines.json](temporal-datelines.json),
SHA-256 `166b81b56f21c1893a9a2be5396a1686559242baeaf3f7d4d498f5343d3d3c7d`.
Take the first 8 and 32 single-line headings respectively, after trimming,
that begin with a single uppercase name and comma, include a month and day,
and end in a four-digit 1800s year with optional punctuation and italics.
Labels transcribe the leading token and date mechanically. They neither
establish geography nor imply independent human review.

The controlled contrasts follow the behavior-testing approach of
[Ribeiro et al. (ACL 2020)](https://aclanthology.org/2020.acl-main.442/).
The decision to separate substitutions from complete learned questions
draws on [Andreas (ACL 2020)](https://aclanthology.org/2020.acl-main.676/).
Our supervised finite grammar and data differ from both papers.
