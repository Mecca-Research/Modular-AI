# From the training archive to this Intel experiment

[Pull request index](history.csv) covers BCIR #832 through #901 and Modular AI
#227 through #295, including reports, corrections and non-training work.
The "Haswell" field records GitHub PR search matches in BCIR, including
mentions in older work. Related PR numbers are navigation aids. They do
not assert a fresh run or a one-to-one correspondence. The user identified
the Haswell work as Gemini's and the ladder and memory studies as Claude's.
The links identify the actual studies. Tool attribution is not a factor
in any estimate.

[Full model index](full_runs.csv) links to every section of the four
FULL_MODEL_RUNS.md tables at Modular AI revision 496cbe57b92c4ebc45af511dbcd0ba880104e511.
Use the individual training rows to distinguish weights, seed, dataset,
optimizer schedule, native engines and evaluation windows. Later archives
include earlier runs, follow-ups, comparisons, parity and serving benchmarks.
Do not sum the archive counts as distinct training runs.

## Hardware and model results that affect the choice of experiment

| BCIR | Modular AI | Published observation | Implication for this pass |
|---|---|---|---|
| [#832](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/832), [#835](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/835), [#837](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/837) | [#227](https://github.com/Mecca-Research/Modular-AI/pull/227), [#235](https://github.com/Mecca-Research/Modular-AI/pull/235) | LittleBit and the 600M roofline series include a footprint revision. | Model storage, process RSS and active bytes per step need separate budgets. |
| [#839](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/839), [#840](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/840), [#844](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/844) | [#236](https://github.com/Mecca-Research/Modular-AI/pull/236), [#237](https://github.com/Mecca-Research/Modular-AI/pull/237), [#253](https://github.com/Mecca-Research/Modular-AI/pull/253), [#255](https://github.com/Mecca-Research/Modular-AI/pull/255) | Architecture study, audit corrections and the AMX implementation. | Compare training against the corrected records. AMX needs guest permission as well as hardware. |
| [#845](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/845), [#849](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/849) | [#240](https://github.com/Mecca-Research/Modular-AI/pull/240) | Ten-arm Haswell-EP study, 78 training runs. Two workers, AVX2, FMA and F16C. Matched pre-evaluation RSS 610.0 → 592.3 MiB on Block-64 AdamW. | Keep the isolated memory window. The verbatim training probes do not establish held-out recall. |
| [#860](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/860) | [#249](https://github.com/Mecca-Research/Modular-AI/pull/249) | HAM ISA measurements on the same Xeon model with different VM resources. | Compare medians for like-for-like cells. Recheck exposed ISA and contention. |
| [#863](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/863), [#865](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/865) | [#257](https://github.com/Mecca-Research/Modular-AI/pull/257), [#258](https://github.com/Mecca-Research/Modular-AI/pull/258), [#264](https://github.com/Mecca-Research/Modular-AI/pull/264) | KV and geometry studies. Combined archive covers 12 architectures and 40 seed runs (20 L1, 18 R0, 2 K6). | Rebuild the KV text corpus and check every binary split before comparing the v3 jobs. |
| [#872](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/872) | [#267](https://github.com/Mecca-Research/Modular-AI/pull/267) | KERN_13 through KERN_17. The matched sections contain 20 L1, 16 R0 and 12 staged SLM-7 runs. 72 checkpoints include extensions. | Keep long-horizon gate stability distinct from one-seed perplexity. Symmetric tie handling matters for retrieval. |
| [#883](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/883) | [#278](https://github.com/Mecca-Research/Modular-AI/pull/278) | KERN_16 v2 uses a 6 × 16 block. At 4K, FP32 KERN_18 took 153.5 µs and the F16C KERN_8 change cut 435.4 to 190.6 µs. | Useful candidates for a dense decoder. Timing a GQA kernel alone cannot predict a request with authority checks. |
| [#886](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/886) | [#281](https://github.com/Mecca-Research/Modular-AI/pull/281) | The v3 report gives 146.2 µs cached GQA, 121.7 GFLOP/s on KERN_20 L1_FFN_NT, and 820.0 tokens/s B0 F16C decode. | Replicate the complete four-model native Track 1B training schedule here. Keep its units separate from 4K decode and synthetic kernels. |

These historical Haswell optimizations target 32 KiB L1d, 256 KiB L2 and
45 MiB shared L3. The new Intel guest has larger private caches and a
different shared topology. Size below a nominal cache capacity does not
prove residency. The historical version labels identify the published
engine. The current build links against the pinned current BCIR runtime.

## Controls from the training and language work

| BCIR | Modular AI | Published result and use |
|---|---|---|
| [#848](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/848), [#857](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/857) | [#242](https://github.com/Mecca-Research/Modular-AI/pull/242), [#247](https://github.com/Mecca-Research/Modular-AI/pull/247) | At 4.8M, unseen-entity two-hop accuracy was 96.8 ± 5.6% with structured joins, 15.8 ± 9.5% on text and 4.4 ± 1.3% for learned memory. One-hop reached 100% even shuffled after matching by relation, but the unseen path composed in only four of ten runs. Test supplied slots separately from question parsing and evidence release. |
| [#868](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/868), [#880](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/880) | [#250](https://github.com/Mecca-Research/Modular-AI/pull/250), [#262](https://github.com/Mecca-Research/Modular-AI/pull/262), [#275](https://github.com/Mecca-Research/Modular-AI/pull/275) | At 4.4M, MWMG development bits per byte were 1.4515 ± 0.0041. At 13.3M MGWG lost to B0 on all three seeds (1.2341 vs 1.2257) while using 24.1 vs 48.0 MiB FP32 state at 4K. Report speed, accuracy and state independently. These are different sizes and architectures. |
| [#869](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/869), [#877](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/877) | [#263](https://github.com/Mecca-Research/Modular-AI/pull/263), [#272](https://github.com/Mecca-Research/Modular-AI/pull/272) | Five matched MWMG seeds gave 2.2349 native vs 2.2339 PyTorch BF16 test bits per byte. Check serialized weights as well as aggregate quality. |
| [#852](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/852), [#853](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/853), [#854](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/854), [#862](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/862) | [#243](https://github.com/Mecca-Research/Modular-AI/pull/243), [#244](https://github.com/Mecca-Research/Modular-AI/pull/244), [#245](https://github.com/Mecca-Research/Modular-AI/pull/245), [#256](https://github.com/Mecca-Research/Modular-AI/pull/256) | UC-8b, shuffled controls, source admission and answer-masked retrieval motivate separating lexical grounding from evidence use. |
| [#890](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/890) through [#896](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/896) | [#285](https://github.com/Mecca-Research/Modular-AI/pull/285) through [#291](https://github.com/Mecca-Research/Modular-AI/pull/291) | Profile and AIS updates end with Hangul activation. Keep every script in the regression and timing blocks. |
| [#898](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/898), [#899](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/899), [#900](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/900) | [#293](https://github.com/Mecca-Research/Modular-AI/pull/293), [#294](https://github.com/Mecca-Research/Modular-AI/pull/294), [#295](https://github.com/Mecca-Research/Modular-AI/pull/295) | Portable, language-only and semantic baselines. The step-640 balanced readers and held panels remain fixed throughout this study. |

The training stream is historical Markdown from BCIR and GPT Data.
The semantic transfer tasks and the L1 language-model runs do not share a
scoring function. A lower bits-per-byte score cannot establish correction,
abstention, transfer or factual generalization. This pass repeats the
native v3 L1 panel only. R0, K6, AMX, alternative stacks and the size
ladder retain their published values.
