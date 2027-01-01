# BCIR Intel CPU driver, Phase 1
**1 January 2027 · Intel Xeon Platinum 8573C under KVM**

The exact driver improved warm end-to-end throughput over the previous indexed reader on every profile. Grouping repeated database work contributed most of the elapsed time saved. A separate native training experiment changed the placement of two workers while retaining the historical Haswell binary. The experiments cover different workloads. Their ratios cannot be multiplied.

| Comparison | Control | Phase 1 | Ratio | Scope |
| --- | ---: | ---: | ---: | ---: |
| Frozen requests | 135.00 Q/s | 375.31 Q/s | 2.780× | 24 profiles |
| Transfer requests | 140.89 Q/s | 394.72 Q/s | 2.802× | 24 profiles |
| Training loop | 2,260.0 tok/s | 3,750.1 tok/s | 1.659× | 12 matched pairs |
| Training with selection | 1,304.92 s | 868.89 s | 1.502× | One calibration per model |

**Accuracy is unchanged.** The 36,720 prior cases were perfect. On 72,000 transfer items the text route again achieved 98.667% accuracy with 28.00% abstention. All 960 avoidable refusals remain. The three readers repeated the same items. Their predictions do not triple the independent sample size.

## 1. What was held fixed

BCIR #902 at 1413a2de and Modular AI #296 at 82ba05e0 supplied the frozen inputs, code, three balanced step-640 readers, reference traces and the corrected transfer manifest. The measured driver is BCIR #903 at 5e861949. The final manifest integration and machine code check are described below. The experimental protocol is recorded in Modular AI commit 3c04573f. The supplemental probes were exploratory. No model or threshold was chosen from held-out performance.

The 24 profiles use script-specific Unicode keys with English questions and controlled facts. The new driver changes exact execution. These replays test retention of previous behavior. They do not measure conversational fluency or establish accuracy on unseen languages. Full L1 training is an independent Markdown next-token experiment.

## 2. Service throughput and latency

Each timing block uses the same raw catalog and questions with independent readers for each plan. The frozen workload uses the largest repeated binding batch per profile. Transfer uses the first two families per profile. One initial call and five warm calls per plan were interleaved with seed 719. There were 1,440 timed batches in total. Each warm plan processed 2,715 frozen and 3,600 transfer questions. The clock includes lookup, cue preparation, proposal and final release. It excludes engine construction. Q/s divides total questions by total wall time. Percentiles describe whole batches.

| Panel | Plan | Warm Q/s | ms/question | Batch p50 ms | Batch p95 ms | First Q/s | Setup ms/catalog |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Frozen | scalar | 84.42 | 11.8451 | 263.39 | 303.04 | 80.16 | 23.32 |
| Frozen | indexed | 135.00 | 7.4073 | 164.10 | 193.23 | 128.43 | 20.70 |
| Frozen | group | 309.25 | 3.2336 | 71.89 | 82.96 | 300.21 | 19.94 |
| Frozen | kernel | 366.35 | 2.7296 | 60.92 | 69.59 | 355.16 | 21.52 |
| Frozen | fused | 375.31 | 2.6645 | 59.06 | 68.59 | 354.70 | 21.26 |
| Transfer | scalar | 84.17 | 11.8805 | 344.75 | 407.09 | 87.27 | 22.85 |
| Transfer | indexed | 140.89 | 7.0980 | 205.33 | 248.16 | 145.39 | 19.44 |
| Transfer | group | 334.40 | 2.9905 | 87.12 | 101.16 | 323.32 | 21.17 |
| Transfer | kernel | 382.33 | 2.6156 | 75.22 | 86.46 | 396.45 | 19.53 |
| Transfer | fused | 394.72 | 2.5335 | 73.32 | 90.45 | 393.86 | 20.34 |

The first call follows catalog construction in the same process. It does not represent a reboot or a cold page cache. The full transfer plan improved total throughput, but its 90.45 ms batch p95 exceeded the native-only plan's 86.46 ms. A tail-sensitive service should repeat that comparison at production concurrency.

### Where the milliseconds went

The scalar plan runs per-key reference lookups with scalar verification. The indexed control is the previous support-index and proof replay plan. The group plan coalesces admitted work and fetches the union of ranked rows while keeping Python distances and the original reader. The kernel plan substitutes the exact native scan. The fused plan additionally uses the compiled single-slot evidence states. All paths compare proposals, confidence, releases and observed proofs in the timing loop.

| Panel | Transition | Ratio | 95% interval | Wins | ms saved/question | Share of new savings |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Frozen | scalar → fused | 4.446× | 4.293–4.595 | 24/24 | 9.1806 | — |
| Frozen | indexed → group | 2.291× | 2.256–2.326 | 24/24 | 4.1736 | 88.0% |
| Frozen | group → kernel | 1.185× | 1.169–1.198 | 24/24 | 0.5040 | 10.6% |
| Frozen | kernel → fused | 1.024× | 0.995–1.054 | 17/24 | 0.0652 | 1.4% |
| Frozen | indexed → fused | 2.780× | 2.696–2.877 | 24/24 | 4.7428 | — |
| Transfer | scalar → fused | 4.689× | 4.565–4.800 | 24/24 | 9.3471 | — |
| Transfer | indexed → group | 2.374× | 2.338–2.416 | 24/24 | 4.1075 | 90.0% |
| Transfer | group → kernel | 1.143× | 1.114–1.167 | 23/24 | 0.3749 | 8.2% |
| Transfer | kernel → fused | 1.032× | 1.010–1.062 | 15/24 | 0.0821 | 1.8% |
| Transfer | indexed → fused | 2.802× | 2.747–2.856 | 24/24 | 4.5645 | — |

Each interval resamples 24 whole profiles with replacement 10,000 times, preserving paired repeats. These are workload-conditional intervals on one host. Each incremental share divides that step's time saving by indexed time minus fused time. The shares depend on the order of the ablation. They are not independent instruction-level effects. The frozen final table step has an interval spanning 1.0.

| Panel | Plan | Lookup ms | Verification ms | Preparation ms | Reader ms | Of which scan ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Frozen | scalar | 5.5814 | 6.1865 | 0.0243 | 0.0529 | — |
| Frozen | indexed | 5.5409 | 1.7753 | 0.0301 | 0.0610 | — |
| Frozen | group | 1.6524 | 1.5117 | 0.0077 | 0.0618 | 0.5781 |
| Frozen | kernel | 1.3949 | 1.2641 | 0.0085 | 0.0621 | 0.0681 |
| Frozen | fused | 1.3804 | 1.2638 | 0.0080 | 0.0122 | 0.0702 |
| Transfer | scalar | 5.2796 | 6.5084 | 0.0477 | 0.0448 | — |
| Transfer | indexed | 5.2856 | 1.7153 | 0.0498 | 0.0473 | — |
| Transfer | group | 1.5099 | 1.3924 | 0.0331 | 0.0551 | 0.5044 |
| Transfer | kernel | 1.3093 | 1.2083 | 0.0344 | 0.0636 | 0.0640 |
| Transfer | fused | 1.3159 | 1.1724 | 0.0332 | 0.0119 | 0.0621 |

All phase times are per question. Scan time is nested in lookup and verification and must not be added again. Older plans do not expose that subclock. The indexed and driver adapters differ slightly in which Python wrapping instructions fall on either side of the model subclock. End-to-end time uses the same boundary.

The transfer turnaround came primarily from lookup. It fell from 5.286 to 1.316 ms per question. Final verification fell from 1.715 to 1.172 ms. The isolated scan in the grouped plan took 0.504 ms per question and the native plan took 0.064 ms. The remaining fused scan is 2.45% of transfer time and the reader is 0.47%. Even removing both entirely at unchanged overhead would only yield about 1.03× additional throughput. Registry and canonical proof work are now the priority.

### Counting work independently

The following counts come from a separate instrumented run on public development batches across 24 profiles. Execution was checked against the scalar result. These counts explain the mechanism without treating instrumented elapsed times as throughput. One Python function call may represent several rows, several encodings or a cache hit. Counts do not measure disk I/O.

| Panel | Plan | Q | Pairs | Live checks | Registry loads | Fetch | Describe | Python rank | Native batch | Encode | Decode | Reader | Table |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Frozen | scalar | 472 | 304 | 9,488 | 504 | 1,280 | 504 | 1,280 | 0 | 1,280 | 640 | 24 | 0 |
| Frozen | indexed | 472 | 304 | 5,792 | 336 | 776 | 336 | 776 | 0 | 776 | 472 | 24 | 0 |
| Frozen | group | 472 | 304 | 216 | 48 | 48 | 48 | 608 | 0 | 608 | 0 | 24 | 0 |
| Frozen | kernel | 472 | 304 | 216 | 48 | 48 | 48 | 0 | 96 | 608 | 0 | 24 | 0 |
| Frozen | fused | 472 | 304 | 216 | 48 | 48 | 48 | 0 | 96 | 608 | 0 | 0 | 24 |
| Transfer | scalar | 720 | 432 | 14,304 | 840 | 1,920 | 840 | 1,920 | 0 | 1,920 | 960 | 24 | 0 |
| Transfer | indexed | 720 | 432 | 8,304 | 552 | 1,104 | 552 | 1,104 | 0 | 1,104 | 672 | 24 | 0 |
| Transfer | group | 720 | 432 | 216 | 48 | 48 | 48 | 864 | 0 | 864 | 0 | 24 | 0 |
| Transfer | kernel | 720 | 432 | 216 | 48 | 48 | 48 | 0 | 144 | 864 | 0 | 24 | 0 |
| Transfer | fused | 720 | 432 | 216 | 48 | 48 | 48 | 0 | 144 | 864 | 0 | 0 | 24 |

The new execution groups only compatible requests within a live admission. It fetches the distinct top-three union, keeps ties stable by row ID and checks conflicts across the entire admission. Two passes reconstruct and compare canonical DER on either side of inference. They also recheck the current registry state and exact citation binding. No caller proof is trusted. Byte reconstruction removes repeated decode work for an internal record. Revocation, expiry or replacement during a prediction must still veto release.

## 3. Accuracy, abstention and forgetting

The prior 57 panels × three readers produced zero changed classes, proposal mismatches, citation-proof mismatches and lost correct answers. The amended transfer run recomputed all 72,000 items including the previously repaired cases. Its compressed trace commitment is 3f179977990471600557e91e8c5ccc7dac10684482d912987cbd2221bf1715d5. The score, paired, diagnostic and DER artifacts match the corrected baseline byte for byte.

| Route | Task | Items | Correct | Accuracy | Abstention | Excess refusals | Unsupported |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Frozen grammar | prose | 14,400 | 4,800 | 33.333% | 100.00% | 9,600 | 0 |
| Frozen grammar | temporal | 57,600 | 14,400 | 25.000% | 100.00% | 43,200 | 0 |
| Frozen grammar | all | 72,000 | 19,200 | 26.667% | 100.00% | 52,800 | 0 |
| Supplied slots | prose | 14,400 | 14,400 | 100.000% | 33.33% | 0 | 0 |
| Supplied slots | temporal | 57,600 | 57,600 | 100.000% | 25.00% | 0 | 0 |
| Supplied slots | all | 72,000 | 72,000 | 100.000% | 26.67% | 0 | 0 |
| Text | prose | 14,400 | 14,400 | 100.000% | 33.33% | 0 | 0 |
| Text | temporal | 57,600 | 56,640 | 98.333% | 26.67% | 960 | 0 |
| Text | all | 72,000 | 71,040 | 98.667% | 28.00% | 960 | 0 |

Counts average the three readers over the same items. Frozen grammar is an older text parser on the transfer construction. It is distinct from the frozen service workload. A null response earns credit only when the target is null. Text answered 51,840 of 52,800 answerable questions, or 98.18%, and correctly refused all 19,200 required nulls. All 960 remaining misses were missing extractions in the changed temporal construction. Supplied slots remove that bottleneck. None of this lift over the older grammar comes from CPU optimization.

The revision test used 4,800 sequences. The readers retained the original values after unrelated writes, adopted the corrections and abstained after revocation. All 14,400 stale-proof attempts were denied. Zero losses measure frozen behavioral retention under database changes. Gradient-based continual-learning forgetting was not tested. Separate in-flight trials exercised expiry, replacement and revocation in both physical paths for every script, totaling 144 vetoes.

### Per-profile results

Each row uses all warm calls. I and F denote indexed and fused Q/s. Transfer accuracy and abstention use the full 3,000-item text route per profile. The 24 complete profiles all retain the previous scores.

| Script | Frozen I | Frozen F | Gain | Transfer I | Transfer F | Gain | Text accuracy | Abstention |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Latin | 135.9 | 364.9 | 2.68× | 145.0 | 378.9 | 2.61× | 98.67% | 28.00% |
| Greek | 131.5 | 372.9 | 2.84× | 139.5 | 384.4 | 2.76× | 98.67% | 28.00% |
| Cyrillic | 138.2 | 393.6 | 2.85× | 138.0 | 399.3 | 2.89× | 98.67% | 28.00% |
| Armenian | 131.7 | 392.5 | 2.98× | 141.4 | 404.0 | 2.86× | 98.67% | 28.00% |
| Georgian | 139.4 | 376.3 | 2.70× | 147.1 | 396.9 | 2.70× | 98.67% | 28.00% |
| Hebrew | 137.8 | 394.1 | 2.86× | 148.3 | 406.5 | 2.74× | 98.67% | 28.00% |
| Arabic | 136.0 | 376.1 | 2.76× | 143.8 | 406.0 | 2.82× | 98.67% | 28.00% |
| Syriac | 137.2 | 343.6 | 2.50× | 141.1 | 413.8 | 2.93× | 98.67% | 28.00% |
| Thaana | 129.3 | 350.2 | 2.71× | 124.8 | 397.4 | 3.19× | 98.67% | 28.00% |
| NKo | 138.8 | 377.5 | 2.72× | 144.0 | 390.2 | 2.71× | 98.67% | 28.00% |
| Devanagari | 142.0 | 393.4 | 2.77× | 146.2 | 406.6 | 2.78× | 98.67% | 28.00% |
| Bengali | 136.8 | 385.9 | 2.82× | 142.6 | 407.1 | 2.85× | 98.67% | 28.00% |
| Gurmukhi | 140.0 | 398.5 | 2.85× | 148.7 | 368.3 | 2.48× | 98.67% | 28.00% |
| Gujarati | 144.2 | 390.4 | 2.71× | 147.9 | 421.8 | 2.85× | 98.67% | 28.00% |
| Odia | 129.3 | 378.4 | 2.93× | 136.9 | 393.5 | 2.87× | 98.67% | 28.00% |
| Tamil | 138.5 | 340.6 | 2.46× | 152.8 | 409.6 | 2.68× | 98.67% | 28.00% |
| Telugu | 143.4 | 396.8 | 2.77× | 143.6 | 419.9 | 2.92× | 98.67% | 28.00% |
| Kannada | 132.2 | 314.3 | 2.38× | 141.6 | 404.4 | 2.86× | 98.67% | 28.00% |
| Malayalam | 146.1 | 415.2 | 2.84× | 141.3 | 405.4 | 2.87× | 98.67% | 28.00% |
| Sinhala | 135.2 | 405.1 | 3.00× | 124.0 | 333.2 | 2.69× | 98.67% | 28.00% |
| Thai | 100.5 | 346.9 | 3.45× | 108.6 | 302.1 | 2.78× | 98.67% | 28.00% |
| Lao | 142.1 | 383.8 | 2.70× | 149.2 | 426.5 | 2.86× | 98.67% | 28.00% |
| Tibetan | 131.9 | 355.3 | 2.69× | 153.4 | 423.6 | 2.76× | 98.67% | 28.00% |
| Hangul | 142.6 | 408.9 | 2.87× | 150.4 | 430.5 | 2.86× | 98.67% | 28.00% |

## 4. What ran on the CPU

The Intel guest exposed 3 virtual CPUs under a two-CPU quota, 48 KiB L1d, 2 MiB L2 and 260 MiB nominal shared L3. The reported L2 groups were {0,1} and {2}. The hardware-specific code is opt-in. It does not infer physical core placement or cache residency from these reports. The native driver selected 16-row word VNNI from seven open calibration rounds after checking all variants against Python. Its end-to-end calibration cost was 5.553 seconds including dev catalog creation and independent oracles, excluding compilation and later checks. At the observed indexed-to-fused savings that corresponds to about 1,171 frozen or 1,217 transfer questions to recover that one-time calibration alone.

### Microbenchmarks on development data

Each variant scanned the same two Q15 spaces with 128 values per space. A prepared call handles at most eight queries. Nine interleaved replicates per profile, tier and tile gave 2,160 cells. The summary takes each profile's median then the median over the profiles. Each value is in nanoseconds per prepared query with the native call included. The separate selection pass times all profiles together. It is independent of the held score.

| Variant | 16 rows ns | 32 rows ns | vs C 16 | vs C 32 | Fastest profile count |
| --- | ---: | ---: | ---: | ---: | ---: |
| Portable C | 6,691.8 | 6,666.1 | 1.000× | 1.000× | 0 |
| AVX2 | 2,536.9 | 2,494.4 | 2.638× | 2.672× | 0 |
| AVX-512VL | 2,605.9 | 2,633.0 | 2.568× | 2.532× | 0 |
| AVX-512F | 1,824.4 | 1,830.8 | 3.668× | 3.641× | 0 |
| AVX-512 word VNNI | 1,530.0 | 1,547.4 | 4.374× | 4.308× | 24 |

A VNNI product of two signed 16-bit differences can wrap at the subtraction and at the sum of two squares. BCIR corrects wrapped subtraction, widens unsigned pair products and sums in 64 bits. This preserves rank, the full exact score and canonical proofs. The microbenchmark advantage is larger than the end-to-end effect because both service passes still perform registry and proof work.

### GCC loop follow-up

Disassembly of the fully optimized AVX2 function showed many vector instructions referencing the stack. This motivated an exploratory test after the service measurements. Disposable compilations of the same code varied only the requested unroll factor on the two 256-bit loops. Each cell is normalized to the matching default on that same profile and tile. The 48 cells per row are 24 profiles × two tile sizes, with nine randomized repetitions after a warmup. A ratio above one favors the alternative.

| Path | Requested unroll | Static instructions | Vector frame references | Median ratio | Wins / 48 |
| --- | ---: | ---: | ---: | ---: | ---: |
| avx2 | default | 759 | 123 | 1.000× | — |
| avx2 | 1 | 458 | 4 | 0.967× | 8 |
| avx2 | 2 | 476 | 4 | 1.000× | 24 |
| avx2 | 4 | 515 | 4 | 1.020× | 32 |
| avx2 | 8 | 574 | 4 | 1.034× | 46 |
| vl | default | 769 | 3 | 1.000× | — |
| vl | 1 | 569 | 5 | 0.742× | 0 |
| vl | 2 | 588 | 5 | 0.766× | 0 |
| vl | 4 | 647 | 5 | 0.770× | 0 |
| vl | 8 | 726 | 5 | 0.783× | 0 |

The stack diagnostic also counts initialization and other frame references. The guest did not expose enough performance counters to infer dynamic load or spill counts. This test does not change the selected path or the reported service measurements.

## 5. Full native training

All 24 primary schedules use the same Haswell-targeted BCIR AVX2 v3 trainer and matched windows. Each of four model shapes runs from initialization on both placements for seeds 101, 202 and 303. Within a pair, only placement changes. Three additional unscaled WG11 controls give 27 full schedules, 3,240 steps and 6,635,520 sampled token positions excluding calibration. They reuse text. The historical train split has 6,842,691 BPE-4096 tokens, of which each schedule samples 245,760 positions. One registered run covers 120 updates, a fraction of an epoch.

The models use six layers, width 256, four attention heads, two KV heads, FP32, batch eight and context 256. The cosine schedule has 20 warmup steps, peak learning rate 0.0025 and norm clipping at one. Evaluation uses the historical 128 development, 64 BCIR test and 128 GPT test stride windows. BPB means bits per byte, where lower is better. Accuracy here is next-token top one and cannot be compared with evidence classification accuracy.

| Model | Default tok/s | Driver tok/s | Loop ratio | Probe s | With probes | Break-even steps |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| B0 | 2,374.0 | 3,858.5 | 1.625× | 19.21 | 1.477× | 57.9 |
| WG11 | 2,267.0 | 3,811.0 | 1.681× | 20.82 | 1.518× | 56.9 |
| MWMG | 2,191.3 | 3,646.4 | 1.664× | 21.34 | 1.505× | 57.2 |
| Triad | 2,216.3 | 3,692.3 | 1.666× | 21.10 | 1.507× | 57.1 |

Over 12 pairs the default loops took 1,304.92 seconds. Selected loops took 786.42 seconds and saved 518.50 seconds, a 39.73% reduction. Charging each model's full calibration once adds 82.47 seconds. That yields 1.502× over the three runs per model. Repeating calibration on every run instead would yield 1.262×. Break-even extrapolates the measured time saved per step. A shorter run or new topology can produce a different answer.

Each choice used four interleaved pairs of three-step probes on training windows with independent initialization seed 17. Each probe required matching trajectory and end weights. Moving needed at least three wins and a median ratio of at least 1.05. The two native threads' CPU masks were checked. Timers cover training steps and exclude model creation, validation, checkpoint writing and reload. The sign of the performance change is consistent in 12/12 pairs. Reversing the order by model and seed helps expose drift, but these are repeated runs in a single guest.

| Model | Seed | First | Default tok/s | Driver tok/s | Ratio | Dev BPB | BCIR BPB | GPT BPB | BCIR acc. | GPT acc. |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| B0 | 101 | default | 2,398.4 | 3,934.3 | 1.640× | 3.09011 | 3.26389 | 2.75947 | 3.210% | 3.760% |
| B0 | 202 | driver | 2,390.0 | 3,855.5 | 1.613× | 3.08118 | 3.24742 | 2.74619 | 3.754% | 4.199% |
| B0 | 303 | default | 2,334.4 | 3,788.6 | 1.623× | 3.04387 | 3.22154 | 2.71117 | 3.638% | 4.538% |
| WG11 | 101 | driver | 2,252.9 | 3,890.2 | 1.727× | 2.88146 | 3.07590 | 2.55259 | 5.048% | 6.763% |
| WG11 | 202 | default | 2,250.5 | 3,781.2 | 1.680× | 2.83430 | 2.98419 | 2.51258 | 5.811% | 7.257% |
| WG11 | 303 | driver | 2,298.2 | 3,764.0 | 1.638× | 2.76827 | 2.94344 | 2.43427 | 6.409% | 8.865% |
| MWMG | 101 | default | 2,193.2 | 3,616.8 | 1.649× | 3.11355 | 3.26327 | 2.76744 | 2.777% | 2.969% |
| MWMG | 202 | driver | 2,214.5 | 3,698.9 | 1.670× | 3.09044 | 3.24067 | 2.75221 | 3.070% | 2.805% |
| MWMG | 303 | default | 2,166.7 | 3,624.4 | 1.673× | 3.10183 | 3.26206 | 2.75482 | 3.119% | 2.826% |
| Triad | 101 | driver | 2,210.1 | 3,575.4 | 1.618× | 3.11499 | 3.29577 | 2.78794 | 2.014% | 3.381% |
| Triad | 202 | default | 2,221.6 | 3,753.4 | 1.690× | 3.05554 | 3.22649 | 2.72783 | 2.759% | 3.839% |
| Triad | 303 | driver | 2,217.1 | 3,753.9 | 1.693× | 3.09183 | 3.26261 | 2.76499 | 1.678% | 3.421% |

### Historical comparisons on the original seed

All 12 pairs matched training window digests, 120 losses, 120 pre-clip gradient norms, serialized parameters and recorded evaluations. All 15 distinct checkpoints reproduced their evaluation after reload. They total 387,042,264 bytes, including 283,790,344 bytes of new parameters. All four seed-101 files matched Modular AI #281 and #296. The historical rates below are separate runs on earlier hosts or time blocks. The controlled placement ratio comes only from new matched runs.

| Model | #281 tok/s | #296 default | #296 placed | New default | New placed | BPB delta | Accuracy delta |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| B0 | 2,469.1 | 2,348.9 | 4,044.2 | 2,398.4 | 3,934.3 | 0 | 0 |
| WG11 | 2,407.2 | 2,404.5 | 4,142.5 | 2,252.9 | 3,890.2 | 0 | 0 |
| MWMG | 2,281.8 | 2,254.2 | 3,801.7 | 2,193.2 | 3,616.8 | 0 | 0 |
| Triad | 2,279.3 | 2,310.2 | 3,914.7 | 2,210.1 | 3,575.4 | 0 | 0 |

BCIR #845 and #849 document the earlier Haswell kernels and matched archive. #872 adds multiseed mixer and staged SLM comparisons. #883 provides the Intel AVX2 and decoder measurements. #886 and Modular AI #281 supply the directly comparable v3 L1 engine. The earlier Size Ladder and Memory Ablation runs isolate different questions. The archive index in the preceding study links those runs. No batch-one decode number is used as a training baseline.

### WG11 diagnostic

The unscaled wedge control keeps the same mixer positions, feed-forward width, schedule and sampled windows. It changes the normalization variant and associated learned parameters. The global gradient norm is measured before clipping. The displayed scale is the ideal norm cap divided by peak norm. It is not a per-layer gradient decomposition.

| Variant | Seed | Peak | Step | Scale | Warm peak | Mid peak | Last 20 peak | Clips / 120 | Final loss | BCIR BPB | GPT BPB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| WG11 | 101 | 554.621 | 17 | 0.00180 | 554.62 | 1.94 | 0.88 | 15 | 6.4634 | 3.07590 | 2.55259 |
| WG11 | 202 | 4.896 | 34 | 0.20425 | 3.38 | 4.90 | 2.18 | 24 | 6.2243 | 2.98419 | 2.51258 |
| WG11 | 303 | 17.245 | 35 | 0.05799 | 2.93 | 17.25 | 1.04 | 24 | 6.3178 | 2.94344 | 2.43427 |
| Unscaled | 101 | 30.569 | 22 | 0.03271 | 14.93 | 30.57 | 1.07 | 52 | 6.0098 | 2.84664 | 2.35413 |
| Unscaled | 202 | 9.181 | 24 | 0.10892 | 5.93 | 9.18 | 2.74 | 53 | 5.7957 | 2.81365 | 2.33823 |
| Unscaled | 303 | 32.572 | 19 | 0.03070 | 32.57 | 5.82 | 1.26 | 62 | 6.0151 | 2.80028 | 2.29737 |

The 554.621 peak was confined to seed 101 at update 17 in this experiment. Every step was finite. The last 20 steps of seed 101 stayed below 1. Seeds 202 and 303 peaked at 4.896 and 17.245. All three full trajectories were identical within placement pairs. The spike therefore reproduces independently of this affinity change.

The unscaled controls reached peaks of 30.569, 9.181 and 32.572. Normalization reduced the overall incidence of clipping from 167/360 steps to 63/360. But the unscaled variant scored better on all three seeds. Averaged across seeds, BCIR test BPB fell from 3.00118 to 2.82019, a 6.03% reduction. GPT test BPB fell from 2.49981 to 2.32991, a 6.80% reduction. Mean BCIR token accuracy rose from 5.756% to 8.466% and GPT token accuracy from 7.628% to 11.429%. This is an architectural finding, separate from the driver speedup.

WG11 has 6,441,216 parameters and the diagnostic has 6,440,448. Changing the normalization also changes 768 parameters and may affect initialization. The comparison cannot identify the cause of the one extreme peak. The next study should share initial tensors explicitly, hold sampled windows fixed and record pre-normalization norms and per-layer gradient contributions around steps 12–40. The 120-step result does not establish a long-run ranking.

## 6. Engineering experiments and hardware limits

### Scope and placement

The guest reported an Intel Xeon Platinum 8573C, family 6, model 207,
stepping 2, Linux 6.18.64 under KVM, 8 GiB RAM, and CPUs 0–2 with
a 200,000 µs allowance per 100,000 µs. Linux reports the same L1d/L2
sharing groups for 0 and 1, a different group for 2, and nominal
48 KiB 12-way L1d, 2 MiB 16-way L2, 260 MiB shared L3 and 64-byte lines.
These are virtualized observations. They neither prove physical placement
nor grant private cache capacity. We did not change OS interrupt routing,
reserve a vCPU, fix frequency, collect PMU counters or establish the
effect of downclocking. No AMX feature was advertised. See
[exposed features and compiler output](probes.json).

Use up to two workers within the allowed set. Time a new pool on
the existing first two CPUs and one pair across reported L2 groups.
Alternate order and require output parity. Recheck the caller mask,
ISA, quota and topology before changing affinity. The native trainer
binds its threads inside the inherited set. The service experiment uses
the main thread plus one new worker. Each serves twelve independent
catalogs and the simultaneous workload covers all 24 profiles. A barrier
precedes execution. The clock spans the first start to the last finish.
Setup and the independent scalar comparison are outside that window.

The four verified-request trials gave two wins for each placement.
The ratio of pooled times is about 1.00. The driver keeps the service
default. See [eight measurements](evaluation/pool.json). These short
probes include Python, filesystem access, state checks and registry
operations. The training choice must be evaluated independently.

### Capacity and locality

Treat 36 KiB L1d and 1.5 MiB L2 per reported core as design budgets
to test. The 32-row hybrid tile reads 16 KiB of Q15 payload. Eight
queries add 4 KiB. The previous conservative estimate including small
masks, IDs and request state is 23,040 bytes. A 16-row tile is 13,824
bytes under that model. Text, other tables, Python objects, stack,
compiler spills and active cache lines add to the footprint. A B0
FP32 gated FFN alone has three 256 × 688 matrices, about 2.02 MiB.
Stream weight strips or reuse packed panels across tokens. Even a
single such FFN exceeds the proposed private L2 budget.

[The layout probe](probes.py) used logical CPU 2, random cyclic order,
a dependent read per hop and equal read counts in each pair. Each
cell has a warmup plus eleven randomized measurements. The entries
below are median nanoseconds per hop, lower is better.

| Bytes between addresses | Rows | Original | Plus 64 B | Ratio |
|---|---:|---:|---:|---:|
| 4,096 | 8 | 1.541 | 1.484 | 1.04× |
| 4,096 | 24 | 4.581 | 1.614 | 2.84× |
| 131,072 | 8 | 3.992 | 3.862 | 1.03× |
| 131,072 | 24 | 7.446 | 3.960 | 1.88× |

The controls favor testing a padded private layout only when a hot
stride conflicts. Physical address mapping and translation are
unobserved. Preserve tight canonical frames on disk. A 64-byte pad
on every 512-byte hybrid row would cost 12.5% and the stride in that
case is already below 4 KiB. Separate static and update arenas. A
future huge-page trial should log actual backing, fault cost, rebuild
latency and tail latency under pressure. A hint alone guarantees no
particular page size or page-walk depth.

For shuffled independent 64-byte reads from 16 MiB the same compiler
and CPU measured 6.381 ns/line with no hint, 6.758 with T0 two ahead
and 6.124 three ahead. Only the last case improved in this sample.
A dependent graph walk can lack a future address to prefetch. Keep
the existing path until a realistic fan-out experiment supports a change.

### Byte versus word VNNI

The registered path uses exact Q15. Word VNNI computes pairwise squares
of wrapped differences. For each overflowing lane add
`(32768 - abs(wrapped)) << 17` before final reduction. Widen pair sums
as unsigned, including the two-lane 0x80000000 case. The combined
distance is below 2^40. Stable top three follows ascending row ID.
A positive hit is insufficient to prove uniqueness, so continue
checking all admitted values and recheck authority on release.

The separate INT8 trial rounds each signed component to the nearest
integer after scaling by 127/32767. For signed row r and query q,
`vpdpbusd` on (q+128) and r adds 128 times the row sum. Correct that
term in the squared L2 identity. All 103,680 pair scores matched a
Python INT8 oracle. Across 1,728 distinct development lookups the
first row matched 1,725 times, ordered top three 1,675 times, the top
three as a set 1,694 times, and the selected evidence row or null
1,728 times. There were 114 first-place ties in INT8. At 3,744 of
5,184 rank positions the distance changed even after accounting for
scale. Halving the vector payload would change canonical proof bytes.
Reranking only the INT8 top three can miss the exact set. Keep INT8
experimental and require certified error bounds or exact fallback
before pruning.

### Instruction checks and limits

The disposable [C probes](probes.c) used GCC 14.2, native features,
Emerald Rapids tuning, 512-bit preference and loop unrolling. The
portable driver uses a baseline build with explicit target functions.
There is no global fast math, approximate exponential or native-only
build in the shipped toolkit.

* VBMI2 byte compression and a nibble shuffle reproduced 227,880
  leading bytes in 369,929 bytes of valid captures, plus masked tail
  fixtures. This only tests byte classification and compaction. UTF-8
  validity, normalization, segmentation, collation and source offsets
  still require the Unicode implementation.
* A 4 × 64 output strip used 16 vector accumulators initialized with
  bias and 128 reductions. All 8,192 outputs matched a scalar FP32
  fused multiply-add reference with the same order. The function had
  no calls or detected vector frame references. GCC emitted separate
  broadcasts reused across columns. No memory broadcast operand was
  observed. Folding each broadcast into its consumers could increase
  load pressure. This is an isolated strip with synthetic inputs.
  Changing the contraction order of the full historical trainer would
  need another matched byte and accuracy test.
* GCC emitted word dot products in the exact path and byte dot products
  in the quantized experiment. The scan symbols have no internal calls.
  The disassembly records static vector instructions mentioning a frame
  register, including initialization. They do not count dynamic
  spill counts. Rerun objdump on the deployed compiler. Measure costs
  before attributing a stall to a port or an instruction transition.
* Full L1 training retains the original AVX2 binary. No softmax, SiLU or
  GELU approximation was substituted into the registered comparison.
  Evaluate those separately across logit ranges, extreme tails, loss,
  clipping and calibration. A local error bound on exp alone cannot
  certify unchanged attention order.

### Build integration and byte parity

After measurement the native source moved without edits to `runtime/c/bcir_intel_q15.c`. BCIR #903 at d713f726 builds a hosted library through the canonical runtime manifest. The ctypes build reads that source and the same unit options. We compiled the measured and integrated versions using GCC 14.2, extracted the shared libraries' executable `.text` sections with objcopy and compared them byte for byte. Both SHA-256 values were `3b8e9be3f22c76526d480c121c702c2e0638699da89af5e7e33af701319d232f`. This checks the code used for the service measurements on this compiler. It does not imply that another compiler emits identical instructions.

## 7. What to optimize next

1. Profile the remaining database work by source count, fan-out, cache temperature and concurrent writers. Split authority-state loading from physical fetch and ASN.1 construction. Prototype a scoped read transaction that checks the live generation again at publication. Keep withdrawal, replacement and expiry tests mandatory.
2. Replicate the CPU placement and Q15 results on another Intel host, including a different L2 topology. Measure p99, effective frequency, scheduling, memory bandwidth and cache misses where counters are available. Preserve the opt-in fallback and keep requests distinct from training.
3. Evaluate AVX2 unrolling independently of AVX-512VL. Test larger admissions, partial masks and unrelated interference before adopting a per-compiler setting. Word VNNI remains the exact choice for this guest. An INT8 shortlist needs a proof that it cannot discard an exact winner, including ties.
4. Run a longer, matched-initialization WG11 study with a held learning-rate and clipping plan. Test a dense FP32 projection on a full model separately from the affinity change. Require trajectory checks before testing new rounding or nonlinear approximations.
5. Improve the temporal extractor on independently sourced training examples and freeze new author-disjoint test material. The existing 960 refusals are already observed and cannot serve as a new blind test. Retain supplied slots, unsupported release and stale-proof gates.

The linked evidence files, protocol, reproduction commands, weight index and machine-readable records are in the companion Modular AI study. BCIR retains the implementation and tests.
