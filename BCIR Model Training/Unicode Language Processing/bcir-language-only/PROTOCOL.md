# Frozen protocol • language-only v1

This is a supervised two-field judgment experiment with an auxiliary causal
byte predictor. It measures controlled transfer. It does not evaluate free
generation, human age, natural proficiency or general world knowledge.

## Commitments before fitting

Bind the portable baseline, the scalar tokenizer of every generation, the
BCIR toolkit sources, the experiment configuration and the decompressed
bytes of each split in `freeze.json`. Keep the test questions, gold answers,
private authoring source and individual test traces outside both repositories.
Use only the training split for gradients. Fit with no test path. Open the
development split after fitting with fixed rules. Save each checkpoint,
verify all frozen inputs and evaluate the held split once with no tuning.
Archive any failed or inconclusive comparisons.

These are original authored synthetic exercises. The authoring process
allocates nonce entities, source situations, inflected noun sets, verb sets
and template frames to partitions before question generation. Each item
is one new source instance. All versions of a given question remain in its
family. Orthographic stems use disjoint initial letter-pair pools. Reject
identical NFC inputs and cross-split character five-gram Jaccard similarity
of 0.8 or higher. B may reuse the training orthography items. The language
panels share an authoring process, concepts, function words and structural
patterns. Topic and author independence and first-language human review are
unestablished. Intervals describe variability over these generated situations,
not unrelated natural texts or authors.

## Lessons and scoring

Use 240 held source instances per panel, 24 script panels and 3 × 3 language
panels. Each model sees the same multilingual mixture and is scored separately
by panel. Inputs are a context, one LF byte and a question. Space delimits
words. Classes are no (0), yes (1) and insufficient evidence (2).

1. **Orthography** uses the relevant cumulative generation. Compare the
   final scalar's script and general category in two invented spellings.
   Exact Unicode equality of those fields supplies the answer. Letter case,
   punctuation, digits and mixed scripts can change that answer. The rest
   of each spelling is irrelevant. Every held pair also runs through the
   independent ranked-byte and portable record encoders.
2. **Vocabulary and morphology** asks whether a quantity is singular or
   plural, with new noun families and changed wording in the test set.
   Distinguish a number cue from the inflected noun. Number words can solve
   some cases on their own, so success cannot certify vocabulary breadth.
3. **Grammar** identifies the actor or the affected party in a directional
   event. A passive clause or reordered case-marked phrase can make a
   first-name shortcut fail. Held-out events use different verbs and frames.
4. **Reading** asks whether a named person lives at the proposed location.
   Each invented world has two residents, each with one distinct current
   home. A different stated home contradicts the query. An unmentioned
   resident requires abstention. Co-occurrence across sentences is insufficient.

English, Hindi and Korean use the Latin, Devanagari and Hangul generations
respectively. Hindi includes combining marks. Script regression gives no
additional language samples. Do not train on Wikipedia, code, conversations,
earlier weights, archived benchmark questions or knowledge outside a passage.

## Six arms

- **A** uses no learned calls. Read Unicode records for the character task.
  For reading, the exact engine can affirm literal subject and location
  co-occurrence in one source sentence with supplied query slots. Otherwise
  abstain. There is no hand-built rule for number semantics or grammatical
  roles. This is a capability boundary, not a trained majority classifier.
- **B** learns only from character pairs. Its matched nonprose replacements
  have the same byte counts as the other training examples, independent
  spelling and labels derived from records.
- **C** learns from the lessons with byte n-gram features and exact byte-word
  overlap. All record channels are zero.
- **D** uses the same lessons and model with real script, category and
  combining-class features. Projection is identical across the cumulative
  generations for a shared character.
- **E** trains with one fixed permutation of record rows. Also evaluate
  frozen D with attention heads 0 and 1 disabled separately. No refit.
- **F** freezes D for reading. Compare no context, the oracle sentence,
  the live BCIR protected hybrid index at depth three, and a wrong resident's
  sentence. Use the same question and original-world target throughout.
  Oracle and live supply an empty context when the subject is absent.
  Measure unsupported answers under the actually supplied evidence separately.
  Index keys are provided slots. Retrieval does not test parsing the question.
  Acquire live evidence once for the three seeds, verify the source byte span,
  and never give an answer key to the reader.

## Estimands and budgets

Start B through E from the same new initialization per seed (101, 202, 303).
Train on CPU FP32 with one Torch thread, AdamW, 160 updates of 48 per stage.
After stage one, each update replays 12 earlier examples. Use the same index
schedule and data bytes by seed. The auxiliary causal head predicts eight
sampled next bytes per training item from the previous byte and, when enabled,
the class of the most recently completed scalar. Score every held byte,
including the LF, in bits per byte. This is a local byte model. Its loss
does not measure the quality of a generative dialogue model.

Record parameter count, train bytes, timings, feature preparation and process
peak memory. Equal-time uses the last saved step every 20 updates within
the shortest training time in each seed, excluding setup and checkpoint I/O.
Treat that comparison as host-specific. Report whole-run accuracy, macro F1,
ten-bin expected calibration error, abstentions, definite errors, unsupported
answers on missing evidence, paired changes versus D and stage retention.
No post-hoc probability threshold or checkpoint selection. Use argmax with
the lowest index breaking ties. Exact A has no probability calibration.

Average matched correctness differences across seeds *within* a family
before a 1,000-resample paired family bootstrap (seed 719, percentile 95%).
Keep separate seed scores. An interval spanning zero is inconclusive.
For a provisional panel pass require every D seed to have at least 85%
accuracy on at least 200 families, fewer than 5% definite answers to missing
evidence where applicable, and no earlier panel dropping over two percentage
points relative to its own course endpoint. Publish retention independently.
All checks precede kernel fusion. A passing synthetic panel still requires
independent language review and new tasks for promotion.
