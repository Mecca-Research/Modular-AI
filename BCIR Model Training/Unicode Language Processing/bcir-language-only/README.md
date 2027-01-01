# Language-only baseline before kernel fusion

**Retrieval found the right evidence. The trained reader did not learn to use it reliably.** The exact Unicode engine solved 5,760/5,760 held character comparisons. The record-assisted model scored 33.43% on the three-way reading task. None of the 33 panels passed the predeclared course rule for that model. These are controlled judgments on synthetic examples.

[Protocol](PROTOCOL.md) · [Registration](freeze.json) · [Scores by seed](results/test/scores.csv) · [Panel means](results/test/panels.csv) · [Paired intervals](results/test/paired.csv) · [Retention and timing](results/test/runtime.json)

The [registration](https://github.com/Mecca-Research/Modular-AI/commit/84bff4f5f773332e8f88a6d91f2fb8737ecd3529) preceded fitting. The [fit and development commit](https://github.com/Mecca-Research/Modular-AI/commit/80539f25cf3d8e091abd9123f98201155d30db78) preceded test inference. Development exposed forgetting. We kept the original reader, features, budgets and thresholds. No BCIR native kernel was introduced.

## What was measured

A single multilingual experiment covers 24 cumulative Unicode 17 profiles with a dedicated spelling panel per script. Each of English, Hindi and Korean adds three scored panels using the corresponding Latin, Devanagari and Hangul generation. There are 7,776 training items, 1,584 development items and 7,920 held items. The final split contains 240 distinct generated source situations per panel. Three fits per condition reuse those situations. They do not multiply the sample size.

B through E use a 24,861-parameter supervised byte reader with two attention heads and a causal next-byte probe. Each seed starts from fresh weights shared across those arms. Each fit uses 640 updates of 48 items, spanning 2,428,054 bytes for seed 101, 2,423,078 for 202 and 2,420,958 for 303. B substitutes character-only items matched for byte length. Controls keep checkpoints frozen when removing a head or changing the available evidence.

| Held skill | A exact | B characters | C byte lessons | D real records | E shuffled records |
| --- | ---: | ---: | ---: | ---: | ---: |
| Final scalar class | 100.00% | 97.52% | 49.98% | 51.02% | 50.06% |
| Number and vocabulary | Abstained | 49.17% | 77.78% | 52.50% | 62.92% |
| Grammatical roles | Abstained | 49.17% | 49.63% | 49.63% | 47.59% |
| Passage judgments | 66.11% | 33.89% | 33.70% | 33.43% | 40.88% |

A uses supplied slots for literal matches on reading. It gets 239 correct affirmative answers and 237 correct refusals. It also abstains on the 244 contradictory examples. It has no grammar or number inference rule. Its abstentions on answerable items count as errors. The character task asks only about script and general category of the last scalar. It is not a test of spelling mastery.

### Language transfer

Mean percent correct across the three seeds. The final column gives the paired difference in percentage points with a 95% family bootstrap interval. Intervals are conditional on these templates and seeds. They are descriptive and unadjusted for multiple comparisons.

| Skill | Language | C | D | D minus C, 95% interval |
| --- | --- | ---: | ---: | ---: |
| Number | English | 54.58 | 50.00 | −4.6 [−6.1, −3.2] |
| Number | Hindi | 83.06 | 57.78 | −25.3 [−27.5, −23.2] |
| Number | Korean | 95.69 | 49.72 | −46.0 [−48.9, −42.8] |
| Roles | English | 49.44 | 49.03 | −0.4 [−3.2, 2.4] |
| Roles | Hindi | 50.42 | 48.33 | −2.1 [−4.2, −0.3] |
| Roles | Korean | 49.03 | 51.53 | 2.5 [−0.6, 5.4] |
| Reading | English | 32.36 | 32.08 | −0.3 [−3.9, 3.2] |
| Reading | Hindi | 32.50 | 33.61 | 1.1 [−2.2, 4.6] |
| Reading | Korean | 36.25 | 34.58 | −1.7 [−5.3, 1.7] |

Across the nine language panels, C reached **53.70%** and D **45.19%**. Their auxiliary causal byte losses were **3.330** and **2.966 bits per UTF-8 byte**, respectively, weighted by byte count. D predicted local byte sequences better but made fewer correct language judgments. At matched training time C scored 45.65% and D 34.17%. These checkpoints span 500–520 steps and had barely begun the reading course. The exact cutoffs are host-dependent. The [fit ledger](results/fits/fits.json) records all boundaries, model hashes, exposure, elapsed time and memory.

### Failure analysis

- **Retention.** D learned some number cues, then lost them. Its held number accuracy was 74.77% at the end of that lesson, 62.50% after grammar and 52.50% after reading. On Korean it fell from 87.92% to 49.72%. The largest final single-panel loss was 50.83 percentage points for seed 202. The allowed loss is two points.
- **Reading.** On full passages, seed 101 answered no on all 720 questions. Seeds 202 and 303 always answered yes. All three gave definite answers on every unanswerable question. A [post-evaluation diagnostic](results/diagnostic.json) found the same constant decisions on all 1,440 training passages per seed. This reader failed even on familiar examples. It cannot serve as a reliable release policy.
- **F and evidence.** The live protected index reproduced all 483 oracle spans byte for byte and all 237 missing-evidence cases. Oracle and live predictions matched exactly. No passage, oracle, live and wrong-passage conditions each gave 33.43% overall. Equal means can hide changes. Seed 202 changed 94 predictions between no passage and live evidence. No ablation gave a reliable reading gain.
- **What to do next.** Keep the exact record lookup for character predicates. Use a new development-only experiment to separate the learner's role assignment, negation and missing-evidence decisions. Check that it can fit a small balanced set including subject reversals before adding more lessons. Compare interleaved training and isolated task heads against this frozen baseline. Reserve new independent final questions for the next experiment.

## Scope and reproducibility

Source situations and nonce names are distinct. The generated templates share a single authoring process. The [split audit](audit.json) found no exact or near duplicates under the registered rule. The [additional profile check](results/transfer.json) compares byte-merge and portable input identities for every compatible language and checks refusal on earlier inventories. These checks add no independent questions. No native-speaker review or independently normed assessment is claimed. The current results cannot establish age, grade, fluency, factual knowledge or performance on natural prose.

A second fresh fit of all 12 models reproduced all 384 checkpoint tensor and file hashes as well as byte exposure. The release retains the 12 final checkpoints, equal-time snapshots and D course endpoints, 30 files in total. Individual held questions, answer keys and traces stay in the separate evaluation package. The public audit validates the complete panel matrix, aggregate counts, budgets and file integrity. The open replay independently executes all 19,008 final development decisions. It requires exact classes and tolerates at most 0.00005 absolute change in confidence or item-average bits per byte.

Use a disposable BCIR checkout at [3a66a5215f2d](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/commit/3a66a5215f2df488eb241d76ae40973fa8f24fa0) and a Modular AI checkout containing `coding`, `warehouse`, this study and its sibling `bcir-portable-unicode`. The original fit used Linux x86-64, Python 3.12.14, Torch 2.8.0 CPU, NumPy 2.3.5 and safetensors 0.8.0. From the BCIR root run the following.

```sh
DATA=/absolute/path/to/Modular-AI
S="$DATA/BCIR Model Training/Unicode Language Processing/bcir-language-only"
python3 "$S/verify.py"
python3 database/assemble.py "$DATA/coding" --stage
python3 database/warehouse.py install build/compact --local "$DATA/warehouse/v1"
export MKL_CBWR=COMPATIBLE OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
P=build/compact/catalog
python3 "$S/verify.py" --replay "$P"
python3 "$S/fit.py" "$P" build/fresh
python3 "$S/measure.py" "$P" build/fresh build/dev.gz
python3 "$S/score.py" build/fresh build/dev.gz build/dev-results
```

To audit the held split, set SEALED to the external directory containing `test.jsonl.gz` and `test-trace.json.gz`. Recompute scores from the original trace with its original ledger. Keep all output paths outside the study.

```sh
python3 "$S/audit.py" "$P" "$SEALED" build/audit.json
python3 "$S/transfer_check.py" "$P" "$SEALED" build/profiles.json
python3 "$S/score.py" "$S/results/fits" "$SEALED/test-trace.json.gz" build/recount --sealed "$SEALED"
python3 "$S/measure.py" "$P" "$S/results/fits" build/replay.gz --sealed "$SEALED"
python3 "$S/score.py" "$S/results/fits" build/replay.gz build/replay-results --sealed "$SEALED"
python3 "$S/diagnose.py" "$P" "$S/results/fits" "$SEALED/test-trace.json.gz" build/diagnostic.json
```

Compare discrete results and estimates across replays. Expect fresh timing and memory figures to differ.
