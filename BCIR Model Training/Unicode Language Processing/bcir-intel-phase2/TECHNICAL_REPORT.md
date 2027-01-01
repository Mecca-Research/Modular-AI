# BCIR Intel CPU driver optimization · Phase 2

**Warm evidence service throughput increased 4.02× on frozen batches and 4.03× on transfer batches. Exact B0 training throughput rose 7.00%.** All 24 profiles gained on both service workloads. Canonical proofs, the original model checkpoint, historical predictions and retention outcomes matched. The controlled temporal repair removed 960 known false refusals without updating model weights.

| Decision | Evidence |
| --- | --- |
| Use the scoped reader for compatible offline exact hybrid batches | The large saving came from sharing planning and canonical framing within each pass. The Q15 choice stayed constant. |
| Keep exact word VNNI with 16-row tiles on this guest | Wide integer ranking preserved every checked score. The two 256-bit loops responded differently to unrolling. |
| Advance the exact packed projection to replication | 3,860.3 → 4,130.7 tokens/s under fixed affinity. One chronological pair warrants a repeat before default dispatch. |
| Exclude Taylor from exact execution | It reached 4,225.7 tokens/s and worsened all three B0 bits-per-byte scores. |
| Use unscaled wedge as the next control | It won all three paired seeds on development and both test sets. Follow-up telemetry located late gradient spikes. |
| Scope StreamPack reuse by workload | Reusing the verified program dominated at the short shape. Two workers won selection at the larger shape. |

The measurements come from one Linux x86-64 guest reporting Intel Xeon Platinum 8573C, family 6, model 207, stepping 2. It exposed three logical CPUs and a 200,000/100,000 μs cgroup limit. The guest reports a shared L2 group on CPUs 0 and 1, a separate group on CPU 2, 48 KiB L1 data, 2 MiB L2 and 260 MiB last-level cache. Matched training used CPUs 0 and 2. GCC 14.2 built the original Haswell engine and the optional target functions. No physical Haswell, AMX, dedicated core or reserved cache was assumed.

The study began on BCIR ea28ad9a and Modular AI 4cc98c91. Toolkit [PR #904](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/904) contains the public source register, production interfaces and tests. Modular AI contains all datasets, study code and checkpoint references. Reported external results remain separate from these runs. Full reproducibility details are in [REPRODUCE.md](REPRODUCE.md).

## 1. Verified service across all 24 profiles

The baseline is the Phase 1 fused plan with the same archived readers, calibrated exact scan, lexical inputs, entity and relation keys, three hits, verification and final release. The timed boundary begins with prepared queries and includes evidence parsing, both authorization passes, lookup, scoring and publication. Catalog creation, question extraction and calibration are outside it. One batch per profile and workload is measured on a fresh catalog, then five more times. Plan order is shuffled within each repeat. These are single-stream service measurements, not training tokens per second.

Scoped holds the Phase 1 scan fixed. Phase 2 uses the new calibration. This machine kept the same exact word-VNNI 16-row plan. The last two arms therefore estimate timing variability within the same implementation. The comparison of interest is Phase 1 against the independently calibrated Phase 2 service.

| Workload | Plan | Call | Batches | Questions/s | p50 ms | p95 ms | p99 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| frozen | Phase 1 | first | 24 | 381.2 | 59.22 | 64.63 | — |
| frozen | Phase 1 | warm | 120 | 379.4 | 59.04 | 66.18 | 74.95 |
| frozen | Scoped | first | 24 | 1,553.4 | 14.36 | 16.07 | — |
| frozen | Scoped | warm | 120 | 1,439.1 | 14.04 | 16.59 | 21.71 |
| frozen | Phase 2 | first | 24 | 1,493.1 | 14.63 | 21.16 | — |
| frozen | Phase 2 | warm | 120 | 1,524.1 | 14.42 | 17.23 | 23.33 |
| transfer | Phase 1 | first | 24 | 388.1 | 73.83 | 101.89 | — |
| transfer | Phase 1 | warm | 120 | 406.1 | 73.40 | 81.16 | 88.29 |
| transfer | Scoped | first | 24 | 1,520.7 | 19.31 | 20.89 | — |
| transfer | Scoped | warm | 120 | 1,606.7 | 18.37 | 21.30 | 22.52 |
| transfer | Phase 2 | first | 24 | 1,537.3 | 19.06 | 22.01 | — |
| transfer | Phase 2 | warm | 120 | 1,635.6 | 18.24 | 20.05 | 22.09 |

| Warm workload | Baseline | Candidate | Time ratio | 95% paired interval | Profile wins |
| --- | ---: | ---: | ---: | ---: | ---: |
| frozen | Phase 1 | Scoped | 3.794× | 3.195–4.223 | 24/24 |
| frozen | Scoped | Phase 2 | 1.059× | 0.939–1.270 | 9/24 |
| frozen | Phase 1 | Phase 2 | 4.018× | 3.845–4.161 | 24/24 |
| transfer | Phase 1 | Scoped | 3.957× | 3.892–4.019 | 24/24 |
| transfer | Scoped | Phase 2 | 1.018× | 1.004–1.033 | 18/24 |
| transfer | Phase 1 | Phase 2 | 4.028× | 3.962–4.093 | 24/24 |

The speed ratio is total baseline wall time divided by total candidate wall time. The bootstrap resamples whole paired profiles 10,000 times. Repeated timings and three reader seeds are dependent. The p99 uses rank 119 of 120 warm observations per arm. It is descriptive. The first-call panel has only 24 batches.

### Which work disappeared

| Workload | Stage | Phase 1 ms | Phase 2 ms | Saved ms | Share of wall saving |
| --- | ---: | ---: | ---: | ---: | ---: |
| frozen | Wall | 7,156.926 | 1,781.352 | 5,375.574 | 100.000% |
| frozen | Lookup | 3,751.278 | 994.072 | 2,757.206 | 51.291% |
| frozen | Verify and release | 3,362.040 | 743.246 | 2,618.793 | 48.717% |
| frozen | Prepare | 23.251 | 20.903 | 2.348 | 0.044% |
| frozen | Reader | 20.358 | 23.131 | -2.773 | -0.052% |
| frozen | Nested scan | 169.972 | 174.901 | -4.929 | included above |
| transfer | Wall | 8,865.507 | 2,201.029 | 6,664.478 | 100.000% |
| transfer | Lookup | 4,554.290 | 1,168.581 | 3,385.709 | 50.802% |
| transfer | Verify and release | 4,177.845 | 897.655 | 3,280.190 | 49.219% |
| transfer | Prepare | 111.999 | 112.971 | -0.972 | -0.015% |
| transfer | Reader | 21.372 | 21.822 | -0.449 | -0.007% |
| transfer | Nested scan | 193.622 | 197.327 | -3.705 | included above |

The scan is nested within lookup and verification. Its timing includes batch assembly and reduction. The other four stages add to wall time. Signed shares show overhead increases as negative savings. Separate invocations of the instrumented development runs count control operations.

| Operation, 48 development batches | Phase 1 | Phase 2 |
| --- | ---: | ---: |
| plans | 1472 | 96 |
| encode | 1472 | 96 |
| template | 0 | 1472 |
| admit | 1168 | 480 |
| current | 432 | 432 |
| describe | 96 | 0 |
| load | 96 | 0 |
| native_batch | 240 | 240 |
| fetch | 96 | 96 |

The full planner and generic ASN.1 encoder now run once on each side of prediction. Per-key work still binds a fresh receipt, query vectors, canonical input address and ranked matches. Row IDs may change encoded length. A first-record check compares the frame with the normal v1 encoder. Each pass reauthorizes and checks the ranked row union. The second result must match and publication rechecks the generation. Cached authority is never carried between requests. A zero in the counted registry-load helper does not mean the live journal is ignored. The next instrumented split groups the underlying calls explicitly.

### Source count, fan-out and writer changes

| Sources | Keys | First P1 ms | First P2 ms | Warm P1 median ms | Warm P2 median ms | Warm total ratio |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 1 | 13.49 | 6.72 | 6.18 | 6.17 | 1.05× |
| 1 | 6 | 27.04 | 8.90 | 24.36 | 8.45 | 2.84× |
| 1 | 24 | 88.61 | 17.79 | 90.80 | 15.86 | 6.31× |
| 2 | 1 | 7.71 | 6.91 | 6.59 | 6.67 | 1.03× |
| 2 | 6 | 29.09 | 9.19 | 27.38 | 8.41 | 3.16× |
| 2 | 24 | 90.46 | 18.19 | 91.62 | 16.15 | 5.38× |
| 3 | 1 | 7.16 | 7.08 | 6.92 | 6.16 | 1.11× |
| 3 | 6 | 27.94 | 9.48 | 27.12 | 8.23 | 3.53× |
| 3 | 24 | 93.57 | 18.13 | 93.01 | 15.83 | 5.76× |

| Independent instrumentation | Call | Head ms | Journal ms | Fetch ms | DER ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| Phase 1 | first | 10.355 | 22.496 | 0.110 | 289.983 |
| Phase 1 | warm | 11.439 | 21.155 | 0.108 | 305.398 |
| Scoped | first | 6.667 | 7.766 | 0.108 | 48.318 |
| Scoped | warm | 6.324 | 4.665 | 0.111 | 48.513 |

The measured capture holds 24 Latin fixture records, partitioned across one to three publishers. Each cell uses fixed proposals and twelve warm calls per arm. Across the balanced mix of 108 warm observations per plan the p99 changed from 121.82 to 25.68 ms. The stage totals are exclusive over nine separately instrumented calls per row and include measurement overhead. First denotes a new registry instance. No OS caches were evicted. Fetch is the in-memory catalog read. These figures do not predict disk-backed query latency. Each plan rejected publication on three synchronized writer changes covering revocation, replacement and withdrawal. The 24-profile public replay also exercised expiry and changed input.

### Warm service by profile

| Profile | Frozen P1 q/s | Frozen P2 q/s | Ratio | Transfer P1 q/s | Transfer P2 q/s | Ratio |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Arab | 393.7 | 1,621.2 | 4.118× | 421.4 | 1,696.0 | 4.025× |
| Armn | 371.7 | 1,571.2 | 4.227× | 404.1 | 1,631.7 | 4.038× |
| Beng | 395.7 | 1,634.2 | 4.130× | 417.0 | 1,679.2 | 4.027× |
| Cyrl | 382.4 | 1,501.0 | 3.925× | 389.2 | 1,663.6 | 4.275× |
| Deva | 400.8 | 1,667.7 | 4.160× | 405.9 | 1,718.8 | 4.234× |
| Geor | 364.2 | 1,557.5 | 4.276× | 408.2 | 1,624.0 | 3.979× |
| Grek | 375.4 | 1,459.5 | 3.888× | 400.1 | 1,459.7 | 3.649× |
| Gujr | 385.2 | 1,612.4 | 4.186× | 396.9 | 1,699.6 | 4.282× |
| Guru | 362.9 | 1,622.1 | 4.470× | 402.3 | 1,677.7 | 4.170× |
| Hang | 389.7 | 1,660.7 | 4.261× | 412.1 | 1,563.2 | 3.793× |
| Hebr | 367.3 | 1,404.2 | 3.823× | 426.6 | 1,734.0 | 4.064× |
| Knda | 372.9 | 1,497.1 | 4.015× | 404.8 | 1,600.9 | 3.955× |
| Laoo | 360.2 | 1,535.6 | 4.263× | 407.8 | 1,634.0 | 4.007× |
| Latn | 356.9 | 1,486.1 | 4.164× | 406.1 | 1,613.4 | 3.973× |
| Mlym | 391.7 | 1,329.3 | 3.394× | 411.6 | 1,676.5 | 4.073× |
| Nkoo | 398.3 | 1,433.5 | 3.599× | 429.0 | 1,677.7 | 3.911× |
| Orya | 377.0 | 1,654.9 | 4.390× | 394.4 | 1,633.5 | 4.141× |
| Sinh | 386.7 | 1,524.8 | 3.943× | 393.2 | 1,587.8 | 4.038× |
| Syrc | 382.0 | 1,576.4 | 4.126× | 388.9 | 1,618.1 | 4.161× |
| Taml | 382.1 | 1,105.2 | 2.892× | 409.7 | 1,611.9 | 3.934× |
| Telu | 374.7 | 1,547.8 | 4.130× | 381.9 | 1,652.7 | 4.328× |
| Thaa | 385.3 | 1,627.1 | 4.223× | 430.0 | 1,637.1 | 3.807× |
| Thai | 371.2 | 1,628.9 | 4.388× | 411.5 | 1,592.3 | 3.870× |
| Tibt | 386.2 | 1,573.7 | 4.075× | 401.6 | 1,619.0 | 4.031× |

## 2. Frozen language capability and temporal generalization

The new service reproduced 36,720 prior regression items and all 72,000 corrected transfer questions. Scored panels, diagnostics, the canonical DER ledger and the trace commitments are unchanged. The frozen control, text extractor and supplied slots are each scored before and after verification. Verified includes the evidence release rule. Accuracy includes correct refusals on missing or conflicting evidence. An unsupported release is a definite answer on an unanswerable item.

| Input | Release | Items per reader | Accuracy | Abstention | Unsupported | Refused answerable |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| frozen | proposal | 72000 | 26.667% | 100.000% | 0 | 52800 |
| frozen | verified | 72000 | 26.667% | 100.000% | 0 | 52800 |
| text | proposal | 72000 | 98.667% | 28.000% | 0 | 960 |
| text | verified | 72000 | 98.667% | 28.000% | 0 | 960 |
| slots | proposal | 72000 | 100.000% | 26.667% | 0 | 0 |
| slots | verified | 72000 | 100.000% | 26.667% | 0 | 0 |

Where reader results differ the order is 101, 202, 303. Three readers share the questions. Across 4,800 update scenarios per reader, all retained and corrected cases passed. Forgetting was zero. No revoked item remained visible and none of 14,400 stale-evidence probes were accepted. This is retention across database updates with the reader fixed.

### Additional temporal lessons
The extension uses a symbolic grammar induced from 1,536 annotated questions. It composes date frames with positive and negative clauses. An ambiguous or unrecognized mapping can still abstain. Original bindings take priority. The known panel reuses unchanged decisions after re-extraction and reissues only the 960 changed requests against the original eight-world catalogs. Separately the new material exercises 4,800 synthetic families and a historical-dateline challenge. The table reports decisions after verification. Counts are per reader, showing ranges when readers differ.

| Panel | Binding | Items | Accuracy | Abstention | False refusals | Unsupported | Gained | Lost |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| controls | previous | 57600 | 41.667% | 91.667% | 33600 | 0 | 0 | 0 |
| controls | composed | 57600 | 91.667% | 41.667% | 4800 | 0 | 28800 | 0 |
| controls | slots | 57600 | 100.000% | 33.333% | 0 | 0 | 33600 | 0 |
| letters | previous | 3072 | 25.000% | 100.000% | 2304 | 0 | 0 | 0 |
| letters | composed | 3072 | 100.000% | 25.000% | 0 | 0 | 2304 | 0 |
| letters | slots | 3072 | 100.000% | 25.000% | 0 | 0 | 2304 | 0 |
| repair | previous | 72000 | 98.667% | 28.000% | 960 | 0 | 0 | 0 |
| repair | composed | 72000 | 100.000% | 26.667% | 0 | 0 | 960 | 0 |
| repair | slots | 72000 | 100.000% | 26.667% | 0 | 0 | 960 | 0 |

The known repair raises verified text accuracy from 98.667% to 100% and returns abstention from 28% to its required 26.667%. It removes 40 avoidable refusals per profile. The fixed model weights are unchanged. All 4,800 remaining control errors were false refusals on the reserved idiom “As of [year], did [actor] call [place] home?” The grammar had no binding for that expression. Supplying the slots recovered all 4,800 answers. This locates the residual failure at extraction. These cases are now observed regression material. The new controls use unseen identifiers and recombinations. The letter sources are public-domain transcriptions of Mark Twain for lessons and Charles Dickens for evaluation. Only the datelines are independently authored. Labels, aliases and English questions are constructed. Multiple script aliases do not create independent authors or demonstrate fluency in 24 languages. The timeline uses the latest applicable assertion at the query year. Details and original line references are in the temporal protocol.

## 3. Projection kernels and end-to-end B0 training
The Haswell KERN_20 control packs one K block into adjacent 16-column strips. The Phase 2 path consumes those strips directly. The AVX2 tile computes six rows against two eight-float halves of one strip. AVX-512 loads two adjacent strips, keeping 16 or 24 independent accumulation chains for eight or twelve rows. Broadcasting each activation across columns preserves the order of each FP32 FMA reduction. The worker reads its input slab directly and revisits a strip or a few rows at the tail. No new model representation is required.

The synthetic preflight covered eight shapes, including odd widths, rows that straddle tiles and K=448. All outputs agreed byte for byte with scalar ordered FMA. For training-size measurements two workers project 2,048 × 256 inputs using the same original packed layout. QKV uses output widths 256/128/128. The FFN projects gate and up, then computes SwiGLU. These measurements exclude the attention softmax, FFN down projection and the backward pass.

| Operation | Tile | K unroll | KERN_20 ms | Candidate ms | Ratio | Paired wins | Confirmed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| QKV | 12×32 | 4 | 3.065 | 1.564 | 1.960× | 11/11 | yes |
| FF624 | 8×32 | 4 | 9.823 | 5.327 | 1.844× | 11/11 | yes |
| FF640 | 8×32 | 4 | 9.571 | 5.160 | 1.855× | 11/11 | yes |
| FF688 | 12×32 | 4 | 10.613 | 6.041 | 1.757× | 11/11 | yes |

Each row uses eleven confirmation pairs on another input after nine calibration pairs. Ratios divide the two medians. The candidate must win at least 75% of pairs and beat the fallback median by more than 3%. The common B0 experiment uses the development minima for QKV and width 688 with one unroll setting. Its selection precedes the full training run. Kernel timings alone cannot promote an application default.

| K unroll | Block | Disassembled instructions | FMA text matches | Vector frame references |
| --- | ---: | ---: | ---: | ---: |
| 1 | ymm6 | 309 | 14 | 0 |
| 1 | zmm12 | 465 | 26 | 1 |
| 1 | zmm8 | 391 | 18 | 0 |
| 2 | ymm6 | 372 | 38 | 0 |
| 2 | zmm12 | 560 | 74 | 2 |
| 2 | zmm8 | 463 | 50 | 0 |
| 4 | ymm6 | 469 | 86 | 0 |
| 4 | zmm12 | 754 | 170 | 2 |
| 4 | zmm8 | 596 | 114 | 4 |

These counts cover the whole function including compiler-generated cleanup. Frame references are static occurrences and cannot establish dynamic spills. A 12 × 32 tile with K=256 touches 12 KiB of X and 32 KiB of weights before the output store. That 44 KiB total is close to this guest's reported 48 KiB L1d. The screening rule budgets a 64-term slice and a bounded L2 working set. The driver neither locks cache lines nor assumes the entire input stays resident.

| B0 / seed 101 | Train s | Step p50 ms | Step p99 ms | Tokens/s | Throughput ratio | Final loss | Peak norm | SHA-256 prefix |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| control | 63.663 | 519.89 | 622.37 | 3,860.3 | 1.000× | 6.92574 | 3.95332 | bd3e98ef4223 |
| exact | 59.496 | 485.36 | 647.04 | 4,130.7 | 1.070× | 6.92574 | 3.95332 | bd3e98ef4223 |
| taylor | 58.159 | 479.74 | 572.58 | 4,225.7 | 1.095× | 6.93232 | 3.95332 | 25d3a556da3e |

| Mode | Split | BPB | Top-1 accuracy | Cross-entropy | BPB via old reader |
| --- | ---: | ---: | ---: | ---: | ---: |
| control | dev | 3.09011 | 2.896% | 6.95485 | 3.09011 |
| control | test_bcir | 3.26389 | 3.210% | 6.99779 | 3.26389 |
| control | test_gpt | 2.75947 | 3.760% | 6.84452 | 2.75947 |
| exact | dev | 3.09011 | 2.896% | 6.95485 | 3.09011 |
| exact | test_bcir | 3.26389 | 3.210% | 6.99779 | 3.26389 |
| exact | test_gpt | 2.75947 | 3.760% | 6.84452 | 2.75947 |
| taylor | dev | 3.09960 | 2.914% | 6.97621 | 3.09960 |
| taylor | test_bcir | 3.27391 | 3.119% | 7.01927 | 3.27391 |
| taylor | test_gpt | 2.76717 | 3.665% | 6.86362 | 2.76717 |

In the same hosted session the exact path changed training time by 4.167 s saved over 120 updates (34.73 ms per update). It executed 720 QKV and 720 FFN calls. All 120 losses, gradient norms, scored outputs and final checkpoint bytes matched the original Phase 1 run. The original B0 seed-101 training rate on Haswell was 2,469.1 tokens/s. The earlier Phase 1 placed run on this guest was 3,934.3. The denominator above is this session's placed control. This is one chronological training pair, so scheduling and thermal effects remain possible. No cross-host speedup is attributed to these instructions.

The backward pass, output vocabulary, attention reductions, preprocessing, optimizer and packing still consume time. The full run also changes how row work is divided and where the activation is applied. A per-layer speed ratio cannot isolate each of those changes. The step median improved, but the observed p99 rose from 622.37 to 647.04 ms. With only 120 steps per arm, the p99 is the second slowest step. Replicate tail behavior before claiming a latency improvement. The separate operator and full-run measurements bound the practical effect.

### Nonlinear approximation
The Taylor candidate range-reduces the negative absolute gate, evaluates a fourth-degree exponential polynomial, and applies the inverse power-of-two scaling. It retains the original backward formula. Across 200,003 finite gate values with unit multiplier, the maximum absolute error against double precision was 1.226e-05, compared with 1.272e-06 for the prior implementation. 88,022 outputs differed from the control. The largest observed training loss and gradient-norm differences were 0.0441753 and 0.379554. Its checkpoint digest differs. Keep this path experimental even if the endpoint score improves. A bounded forward error supplies no trajectory guarantee.

### Additional check with the concurrent Haswell v4 branch

[BCIR #905](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/905) and [Modular AI #298](https://github.com/Mecca-Research/Modular-AI/pull/298) appeared during this build. We checked interoperability with BCIR head fb77fa73 in a disposable tree. Its [Haswell report](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/fb77fa73dfcf21619776571fcf8ac4e5e5ebdd10/docs/research/BCIR_HASWELL_V4_TROPICAL_PEEPHOLE_NDTMEM_REPORT_2027-01-01.md) describes a two-way K unroll, new packing and thread scheduling, and changes to other kernels. We tested how the runtime and the Phase 2 projection compose on the 8573C. The published physical Haswell results and this follow-up answer different questions.

We froze all four Phase 2 routes before this check. For each generated tensor we alternated the two runtime builds across 12 cycles, warmed both routes once per cycle and alternated order for four more paired calls. All 768 measured outputs and 192 warmups matched the same control bytes within their shape. Values are median milliseconds per call over 48 timed calls per cell. The [raw data](peer/projections.json) include the input configuration’s two binary identities and one output digest per shape.

| Shape | v3 control | v3 Phase 2 | v3 gain | v4 control | v4 Phase 2 | v4 gain |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| qkv | 2.9235 | 1.6031 | 1.824× | 2.8721 | 1.5717 | 1.827× |
| ff688 | 9.6365 | 5.3358 | 1.806× | 9.6014 | 5.3165 | 1.806× |
| ff640 | 8.8543 | 5.3513 | 1.655× | 8.9229 | 5.4594 | 1.634× |
| ff624 | 8.7450 | 4.9448 | 1.769× | 8.8281 | 4.8387 | 1.824× |

We also ran [Phase 2](peer/exact.json) first, then the [control](peer/control.json), reversing the original training order. With the new runtime, B0 rose from **4,012.9 to 4,290.5 tokens/s (+6.92%)**. Training took 61.243 and 57.281 seconds. The step p99 was 817.12 and 584.67 ms. Each configuration has just one complete run and 120 step samples. Tail latency moved in opposite directions in the two runtime pairs.

Within this v4 build the complete loss and gradient-norm traces, all three scored panels, reloads and final checkpoint bytes matched. Both arms produced SHA-256 `e43b91e5f54118269008ffd29285f01f59970e7a3ad2e12396c330ecd1b121ea`. Against the earlier v3 control, loss and gradient norm differed at step one, even with the same training windows. Development, BCIR and GPT BPB moved from 3.09011, 3.26389 and 2.75947 to 3.09025, 3.26242 and 2.75962. Multiple runtime kernels changed. The cause of the cross-version difference remains unassigned. Treat v4 as a separate reference and avoid multiplying speedups from different studies. This check covers B0 and four projection shapes. It leaves v4’s other workloads and hardware claims to their own qualification.

## 4. Intel memory pricing, GEM+ and StreamPack

The memory study uses the original #860 kernels and checks for supported instruction sets. It probes latency and bandwidth with different access patterns. The reported values are useful-data rates for this guest. Read them as workload measurements. A nominal cache level is a size target. The VM supplies no proof of physical placement.

### HAM measurements

The first two columns of rates use useful GB/s and G-elements/s respectively. The pointer chase reports ns per load. Each KV column reports useful GB/s for one of eight heads at the stated total footprint.

| Footprint | Stream | Gather | Chase | Head | Token 64 B | Token 1 KiB |
|---|---:|---:|---:|---:|---:|---:|
| 32 KiB | 333.33 avx512z | 6.21 avx512y | 1.51 | 285.71 avx512z | 166.67 avx512z | 166.67 avx512z |
| 1 MiB | 166.67 avx512z | 2.54 avx2 | 4.71 | 160.00 avx512z | 59.70 avx512z | 166.67 avx512z |
| 4 MiB | 32.26 avx512z | 0.78 scalar | 31.05 | 160.00 avx512z | 12.27 avx512z | 25.48 avx512z |
| 8 MiB | 32.26 avx512z | 0.61 scalar | 31.79 | 166.67 avx512z | 11.30 avx512z | 24.69 avx512z |
| 16 MiB | 32.00 avx512z | 0.52 scalar | 32.01 | 153.85 avx512z | 11.49 avx512z | 25.32 avx512z |
| 64 MiB | 32.26 avx512z | 0.48 scalar | 32.65 | 32.26 avx512z | 11.40 avx512z | 24.39 avx512z |
| 128 MiB | 31.01 avx512z | 0.45 avx2 | 78.91 | 31.75 avx512z | 11.11 avx512z | 25.32 avx512z |
| 512 MiB | 18.87 avx512z | 0.27 avx512z | 118.36 | 31.50 avx512z | 7.62 avx512z | 16.95 avx512z |

### Native programs

Median microseconds per training update over twelve evaluation windows. The pack columns include C lowering at each step. The resident columns reuse the verified words. Gains are median paired ratios against one worker with lowering. The two controlled effects hold worker count or reuse fixed.

| ABI and shape | 1 pack | 1 resident | 2 pack | 2 resident | Selected | Gain | Wins | Reuse, 1 worker | 2 workers, resident |
|---|---:|---:|---:|---:|---|---:|---:|---:|---:|
| 5 dense 2 × 16 | 1249.5 | 598.4 | 1346.2 | 630.7 | 1-resident | 2.170× | 12/12 | 2.170× | 0.946× |
| 5 dense 2 × 64 | 15147.1 | 13668.7 | 10685.2 | 13629.4 | 2-pack | 1.396× | 12/12 | 1.085× | 0.994× |
| 6 hybrid 2 × 16 | 1075.8 | 531.8 | 1185.6 | 610.1 | 1-resident | 2.056× | 12/12 | 2.056× | 0.840× |
| 6 hybrid 2 × 64 | 17685.2 | 16629.5 | 13907.0 | 12472.9 | 2-pack | 1.297× | 10/12 | 1.072× | 1.354× |

The program benchmark supplies a real serialized training pack and placed plan to the C lowering path. Prepared execution reuses the verified word sequence. Both paths retain native validation. The timer excludes preparation and state hashing. Every route is initialized identically within each shape, then runs one warmup, eight development and twelve separate evaluation windows. All four route digests agreed after every update across the four cases. That is 336 state observations, with 84 matched groups. These timings apply to short synthetic training updates. The language-quality comparison is separate.

| K_BCIR tier | Reported capacity KiB | Q8 bandwidth cost | Q8 latency cost | Seeded cycles |
| --- | ---: | ---: | ---: | ---: |
| L1 | 48 | 14 | 3 | 4 |
| L2 | 2048 | 29 | 10 | 12 |
| L3 | 266240 | 151 | 69 | 40 |

The driver expresses relative time in Q8 units with the 512 MiB reference at 256. The measured gather penalty was 18. The original cycle priors stay visible because the guest supplies no validated conversion to hardware cycles. The one-bank residency plan covers the budget for the pack, plan and verified program only. A zero planned inter-bank transfer says nothing about cache traffic.

At the eight sampled footprints the single-head stream favored head-major over the 64-byte interleaved layout. At 512 MiB it reached 31.50 vs 7.62 useful GB/s. Conversion and write costs are outside this comparison.

Small sequences favor lowering once. On 2 × 64 the development decision was two workers with fresh lowering for both ABIs. The hybrid's two-worker resident route had a lower median in evaluation. Retain the selected route when reporting gains. Recalibrate on a separate development set before making any deployment change. Mainline ABI 5 uses dense GQA. ABI 6 comes from the #877 pilot at f1837a8f and exercises MPK, wedge, GQA, record kinds 25–30 and its optimizer groups. Those groups and architectures differ across the two codebases. Do not rank the two ABIs by training quality using this table.

## 5. Q15 precision, instruction selection and interference

The service's calibration covers 216 development batches on 24 profiles. It measures four sweeps per round, with eleven paired rounds. The Phase 1 exact signed-word VNNI route at tile 16 survived calibration. The registered scalar reference, signed operands, row order, distance widening, tie breaks, selected row and conflict flag remain unchanged. The AVX2 and 256-bit EVEX loops have separate unroll effects even with the same factor.

| GCC unroll | AVX2 tile 16 ms | AVX2 tile 32 ms | VL tile 16 ms | VL tile 32 ms |
| --- | ---: | ---: | ---: | ---: |
| auto | 19.910 | 19.172 | 19.935 | 20.047 |
| 1 | 18.158 | 18.445 | 25.334 | 25.733 |
| 2 | 18.938 | 18.268 | 23.499 | 25.090 |
| 4 | 18.032 | 17.683 | 24.485 | 24.645 |
| 8 | 18.361 | 18.014 | 24.251 | 25.006 |

At tile 16 the default scalar, AVX-512 wide and word-VNNI medians were 48.100, 13.865, 12.741 ms. These are scan sweeps only. The byte-VNNI approximation from Phase 1 remains excluded because its distances and ordered top three can change.

Prepared Q15 batch times in microseconds. The p99 is the nearest-rank 100th observation of 101. The table uses 16-row tiles.

| Load | CPUs | Admitted / total × queries | AVX2 default | AVX2 u8 | VL default | VL u8 | VNNI | VNNI p99 |
|---|---|---|---:|---:|---:|---:|---:|---:|
| idle | 0 | 64/64 × 8 | 19.34 | 18.92 | 20.74 | 26.30 | 12.97 | 33.87 |
| idle | 0 | 64/257 × 3 | 9.51 | 8.07 | 8.64 | 10.89 | 5.88 | 7.32 |
| idle | 0 | 4096/4096 × 8 | 1175.35 | 1184.31 | 1288.24 | 1660.79 | 709.55 | 1003.08 |
| idle | 0 | 4099/8197 × 5 | 759.75 | 775.52 | 810.48 | 1084.96 | 475.96 | 818.04 |
| idle | 2 | 64/64 × 8 | 19.50 | 19.04 | 20.92 | 26.50 | 13.39 | 143.12 |
| idle | 2 | 64/257 × 3 | 9.57 | 8.09 | 8.65 | 10.88 | 5.85 | 10.52 |
| idle | 2 | 4096/4096 × 8 | 1262.82 | 1178.33 | 1328.30 | 1730.46 | 754.83 | 4850.25 |
| idle | 2 | 4099/8197 × 5 | 821.68 | 815.75 | 860.49 | 1122.47 | 506.95 | 1202.51 |
| cpu | 0 + 1 | 64/64 × 8 | 27.81 | 23.79 | 26.75 | 32.77 | 16.43 | 34.18 |
| cpu | 0 + 1 | 64/257 × 3 | 12.25 | 11.03 | 11.83 | 14.23 | 9.17 | 32.75 |
| cpu | 0 + 1 | 4096/4096 × 8 | 1778.20 | 1499.94 | 1711.56 | 2126.18 | 933.92 | 3342.79 |
| cpu | 0 + 1 | 4099/8197 × 5 | 1114.75 | 1022.41 | 1061.70 | 1399.64 | 592.06 | 5503.34 |
| cpu | 0 + 2 | 64/64 × 8 | 19.52 | 19.08 | 20.90 | 26.46 | 13.42 | 18.42 |
| cpu | 0 + 2 | 64/257 × 3 | 9.38 | 8.03 | 8.57 | 10.81 | 5.87 | 8.90 |
| cpu | 0 + 2 | 4096/4096 × 8 | 1212.56 | 1181.65 | 1280.61 | 1669.04 | 726.95 | 1812.43 |
| cpu | 0 + 2 | 4099/8197 × 5 | 771.90 | 772.10 | 820.67 | 1110.76 | 474.49 | 1192.69 |
| copy | 0 + 1 | 64/64 × 8 | 66.11 | 52.73 | 51.17 | 61.20 | 26.11 | 109.03 |
| copy | 0 + 1 | 64/257 × 3 | 30.06 | 27.16 | 26.94 | 29.01 | 15.74 | 95.80 |
| copy | 0 + 1 | 4096/4096 × 8 | 3794.52 | 2639.25 | 2665.58 | 3451.87 | 1197.64 | 1969.43 |
| copy | 0 + 1 | 4099/8197 × 5 | 2611.08 | 2469.78 | 2290.23 | 2665.87 | 1011.21 | 1532.67 |
| copy | 0 + 2 | 64/64 × 8 | 19.52 | 19.10 | 20.95 | 26.51 | 13.36 | 97.09 |
| copy | 0 + 2 | 64/257 × 3 | 9.46 | 8.15 | 8.76 | 10.98 | 5.99 | 17.56 |
| copy | 0 + 2 | 4096/4096 × 8 | 1244.27 | 1204.36 | 1330.13 | 1710.72 | 773.90 | 1262.68 |
| copy | 0 + 2 | 4099/8197 × 5 | 765.66 | 763.57 | 814.56 | 1106.81 | 481.78 | 1062.74 |

The local interference trials pin the foreground to CPU 0 or 2. A second worker shares the reported L2 group on CPU 1 or works in a different group on CPU 2. The 64/257 and 4,099/8,197 subsets isolate partial admission. A separate full-sort reference checks the ties and conflict semantics. At 4,096 admitted rows and eight queries the idle CPU 0 VNNI median of 709.55 μs rose to 1,197.64 μs with the copy worker on CPU 1 and 773.90 μs with the worker on CPU 2. The pattern supports separating workers under this load. The available counters cannot isolate the cause. Results are per prepared batch. The p99 estimate uses the 100th ordered sample out of 101 per condition and is sensitive to scheduling.

| Load | CPU | Peer | Foreground CPU ms | Run queue ms | Involuntary switches | Throttle periods |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| idle | 0 | — | 2,637.57 | 22.60 | 99 | 0 |
| idle | 2 | — | 2,856.94 | 10.32 | 52 | 0 |
| cpu | 0 | 1 | 4,002.37 | 52.74 | 303 | 9 |
| cpu | 0 | 2 | 2,676.12 | 106.28 | 39 | 9 |
| copy | 0 | 1 | 6,482.53 | 101.92 | 282 | 10 |
| copy | 0 | 2 | 2,816.72 | 273.53 | 93 | 17 |

Scheduler sums cover complete timed groups for tile 16 across variants. They cannot assign a context switch to an individual instruction. The guest did not expose effective clock telemetry, CPU cache counters, memory-controller counters or a perf executable. Useful GB/s in the HAM section are software timings. There is no hardware-counter estimate of DRAM traffic, cache misses, frequency loss or AVX downclocking. The CI replica emits a separate host record or an explicit skip. Its shorter sample is excluded from the local table.

## 6. Matched WG11 training and early-layer stability

The two arms start from the same 6,440,448 common parameters per seed. The gNorm + t1 arm adds three 256-element scales. It normalizes the wedge vector supplied to the gate and zeroes the first normalized position. The other arm supplies the unscaled vector. Consequently this is a joint intervention on normalization and first-position treatment. It cannot identify which part causes a difference.

Each run used batch 8, sequence length 256, width 256, six layers, FFN width 640 and the original 4,096-symbol tokenizer. The first 120 steps repeat the scheduled warmup and cosine decay to 0.00025. The next 120 hold that rate. AdamW uses β1=0.9, β2=0.95, ε=10⁻⁸, weight decay 0.02 and clip threshold 1.0. All three normalized prefixes reproduced every Phase 1 loss, gradient norm and evaluation panel. Each trajectory uses 491,520 token positions. These positions repeat between arms.

| Arm | Seed | Dev 120 | Dev 240 | BCIR 240 | GPT 240 | BCIR top-1 | GPT top-1 | Peak norm | Step | Above clip |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| norm | 101 | 2.88146 | 2.73839 | 2.92112 | 2.40117 | 7.587% | 10.153% | 61,290.67 | 183 | 28 |
| norm | 202 | 2.83430 | 2.69505 | 2.84458 | 2.37971 | 8.160% | 9.705% | 210,073.74 | 136 | 32 |
| norm | 303 | 2.76827 | 2.63553 | 2.80277 | 2.29470 | 8.160% | 11.697% | 17.25 | 35 | 50 |
| plain | 101 | 2.68573 | 2.57034 | 2.72357 | 2.23140 | 9.613% | 12.982% | 30.57 | 22 | 97 |
| plain | 202 | 2.67717 | 2.55226 | 2.69043 | 2.21509 | 9.882% | 12.662% | 59.96 | 136 | 94 |
| plain | 303 | 2.63647 | 2.52684 | 2.68197 | 2.18107 | 9.924% | 13.049% | 32.57 | 19 | 119 |

| Update | Split | Normalized BPB | Unscaled BPB | Unscaled − normalized | Reduction | Unscaled wins |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 120 | dev | 2.82801 ± 0.05686 | 2.66646 ± 0.02632 | -0.16155 | 5.713% | 3 |
| 120 | test_bcir | 3.00118 ± 0.06784 | 2.82019 ± 0.02386 | -0.18099 | 6.031% | 3 |
| 120 | test_gpt | 2.49981 ± 0.06018 | 2.32991 ± 0.02928 | -0.16990 | 6.797% | 3 |
| 240 | dev | 2.68966 ± 0.05164 | 2.54981 ± 0.02185 | -0.13984 | 5.199% | 3 |
| 240 | test_bcir | 2.85616 ± 0.06002 | 2.69866 ± 0.02199 | -0.15750 | 5.514% | 3 |
| 240 | test_gpt | 2.35853 ± 0.05631 | 2.20919 ± 0.02568 | -0.14934 | 6.332% | 3 |

BPB means bits per byte, with lower better. The ± term is the sample standard deviation across three seeds. These runs are paired by seed and initialization. Three seeds leave substantial uncertainty about other corpora, schedules and sizes. Unscaled is the stronger candidate for this specific recipe.

### Gradient diagnostics
We observed every step from 12 to 40 before clipping and reconstructed the total gradient norm from layer energies. Layer −1 groups global tensors. The table shows each arm's largest norm in the registered window, the leading layer and tensor by squared-gradient energy and the smallest per-position RMS after the zero position across the three wedge layers.

| Arm | Seed | Step | Norm | Layer | Layer share | Tensor | Tensor share | Min later RMS |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| norm | 101 | 17 | 554.62 | 0 | 100.000% | L0.wedge_z | 100.000% | 0 |
| norm | 202 | 34 | 4.90 | 0 | 33.112% | L0.wo | 19.370% | 0.02733 |
| norm | 303 | 35 | 17.25 | 0 | 43.270% | L0.wo | 28.505% | 0.02599 |
| plain | 101 | 22 | 30.57 | 0 | 72.316% | L0.wo | 58.714% | 0.0243 |
| plain | 202 | 24 | 9.18 | 0 | 53.622% | L0.wo | 45.069% | 0.02573 |
| plain | 303 | 19 | 32.57 | 0 | 62.082% | L0.wo | 54.077% | 0.02511 |

### Follow-up after seeing the full trajectories

The registered early window missed the most extreme late events. The follow-up selected every later update above a norm of 1,000 and inspected both arms at the same positions, including one step on either side. Loss and norm sequences had to reproduce the original values exactly through the last inspected step. These events were selected after observation. Treat their layer attribution as diagnostic evidence.

| Arm | Seed | Step | Norm | Layer | Layer share | Tensor | Tensor share | Min later RMS |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| norm | 101 | 183 | 61,290.67 | 0 | 100.000% | L0.wedge_z | 100.000% | 0 |
| norm | 101 | 217 | 28,498.42 | 0 | 100.000% | L0.wedge_z | 100.000% | 0 |
| plain | 101 | 183 | 1.75 | 0 | 79.329% | L0.wedge_z | 69.438% | 0 |
| plain | 101 | 217 | 2.67 | 0 | 88.098% | L0.wedge_z | 84.243% | 0 |
| norm | 202 | 136 | 210,073.74 | -1 | 71.459% | embed | 71.459% | 0 |
| plain | 202 | 136 | 59.96 | -1 | 89.218% | embed | 89.208% | 0 |

A large pre-clip norm downscales every gradient in that update. The energy ledger localizes where the gradient accumulated. It cannot by itself prove the originating operation. A practical follow-up is a factorial comparison of normalization, first-position masking and RMS epsilon on fresh seeds with per-position adjoint measurements. Avoid changing the default based on a single trajectory.

### Single-token contrast at fixed weights

Four of 720 paired training batches contained at least one sequence starting with the same token twice. Those four batches produced the four largest normalized gradient norms. Both the initial observation and the threshold of 500 were retrospective. In seed 101, almost all the squared gradient at steps 183 and 217 accumulated in the layer-zero wedge projection. In seed 202 at step 136, the embedding table instead accounted for 71.459%.

We recorded a [contrast protocol](PREFIX.md) in commit 5d6dcc3d before intervening. We restored each arm at step 17, changed only the first input token of one sequence, held all targets fixed, then reran the original batch. In all six [records](prefix) the two original calls agreed exactly on loss, pre-clip norm, weights and raw gradient digest. RMS measures the layer-zero wedge signal at position two. Z share measures the fraction of total squared gradient in that layer’s wedge projection.

| Arm | Seed | Originally repeated | Distinct norm | Duplicate norm | Ratio | Distinct RMS | Duplicate RMS | Duplicate Z share |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| norm | 101 | yes | 0.7204 | 554.6211 | 769.915× | 0.028709 | 0.000000 | 99.999832% |
| plain | 101 | yes | 0.7289 | 0.7299 | 1.001× | 0.030028 | 0.000000 | 0.243710% |
| norm | 202 | no | 0.6162 | 1,009.3396 | 1,637.900× | 0.028587 | 0.000000 | 99.999963% |
| plain | 202 | no | 0.5747 | 0.5775 | 1.005× | 0.027667 | 0.000000 | 0.764520% |
| norm | 303 | no | 1.8845 | 3,379.9677 | 1,793.539× | 0.028905 | 0.000000 | 99.999969% |
| plain | 303 | no | 4.0876 | 3.8947 | 0.953× | 0.028003 | 0.000000 | 0.148383% |

Removing the duplicate in seed 101 reduced the normalized norm from 554.62 to 0.72. Introducing it in seeds 202 and 303 raised the norm from 0.62 to 1,009.34 and from 1.88 to 3,379.97. The same interventions moved unscaled norms by less than 5%. All six duplicate inputs produced zero wedge signal there.

At position two, the prefix vector v equals the first projected token. If the current projection z equals v, every term zᵢvₖ − zₖvᵢ vanishes. The [native wedge](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/a219d5891e28044dad4c4f8190e7e760a38c03ee/runtime/c/bcir_asm_avx2.c#L4447-L4504) divides by the square root of the larger of the squared norm and 10⁻¹². Its inverse can reach 10⁶. The first-position mask leaves position two active. The contrast isolates input sensitivity in these states. The contrast alone cannot identify the numerical source of the spike. Repeated tokens are valid training data.

### Where the large projection gradient came from

After inspecting the contrasts, we isolated the second output's gradient on copies of the archived trainer’s scratch buffers. We reran the original [wedge backward pass](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/a219d5891e28044dad4c4f8190e7e760a38c03ee/runtime/c/bcir_asm_avx2.c#L4528-L4620) and [AVX2 weight reduction](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/a219d5891e28044dad4c4f8190e7e760a38c03ee/runtime/c/bcir_asm_avx2.c#L6599-L6639) with the complete inputs first. Both matched the trainer byte for byte. We then ran the second output alone and every other output together. These [additional measurements](reduction) were exploratory.

With identical inputs, the isolated gradient reaching the first two projections was exactly u and −u. Both multiply the same normalized input row x. In real arithmetic the contribution to the shared projection weight is zero. For each entry let a = uᵢxⱼ. In the [ordered 6×16 loop](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/a219d5891e28044dad4c4f8190e7e760a38c03ee/runtime/c/bcir_asm_avx2.c#L216-L236), the first operation stores the rounded product. The next fused multiply-add subtracts the exact product before rounding. This predicts **round32(round32(a) − a)**. Each binary32 product here fits exactly in binary64, allowing a direct check. The prediction matched all 33,792 isolated entries across both arms and all seeds. All six corresponding binary64 reductions gave zero.

The table gives Euclidean norms for one position's projected gradient u and Frobenius norms for layer zero's 22 × 256 projection gradient. Full columns use all outputs. The combined trial adds the two stored projection gradients before multiplying by their shared row, then runs the original FP32 reduction. Gap is the norm of the combined matrix minus the FP64 reference, divided by the reference norm.

| Arm | Seed | Position | Pair FP32 | Full FP32 | Full FP64 | Combined FP32 | Relative gap |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| norm | 101 | 1.3965e+09 | 554.6206187 | 554.6206122 | 0.0286373 | 0.0286373 | 3.605e-07 |
| plain | 101 | 9.0654e+04 | 0.0359639 | 0.0360320 | 0.0028011 | 0.0028011 | 2.581e-07 |
| norm | 202 | 2.5013e+09 | 1,009.3393037 | 1,009.3394042 | 0.0272560 | 0.0272560 | 3.439e-07 |
| plain | 202 | 1.2739e+05 | 0.0504301 | 0.0504933 | 0.0023214 | 0.0023214 | 3.101e-07 |
| norm | 303 | 8.7956e+09 | 3,379.9679031 | 3,379.9671647 | 0.0410104 | 0.0410104 | 3.697e-07 |
| plain | 303 | 3.7587e+05 | 0.1497652 | 0.1500256 | 0.0110294 | 0.0110294 | 2.921e-07 |

The FP32 residual accounts for the dominant layer-zero weight spike in these normalized replays. Each FMA obeyed its specified semantics. A small error in a large product became significant when opposite terms cancelled. In the distinct-token controls the combined trial left the matrices unchanged.

This test changes the summation order on copies only. FP64 starts with the same stored gradients and cannot recover precision already lost within those rows. For example, seed 101's normalized full FP64 norm was 0.0286373 while removing the mathematically cancelling local contribution before storing the rows gave 0.0287715. This distinction also matters for input gradients. This experiment neither corrects the embedding reduction nor establishes the impact of retraining. Retain exact kernel parity as the default and measure a separate training variant.

## 7. How the earlier studies inform the Intel driver

BCIR's [operation register](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/a219d5891e28044dad4c4f8190e7e760a38c03ee/database/tools/intel_driver/phase2/history.py) ties each constraint to a merge SHA and its Modular AI companions. The [Phase 1 inventory](../bcir-semantic-generalization/CROSS_REFERENCE.md) and [cross-repository index](../bcir-semantic-generalization/history.csv) cover the earlier model runs. The table distinguishes referenced results from replications performed here.

| BCIR | Modular AI | Published observation | Use in this study |
| --- | ---: | ---: | ---: |
| [#845](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/845), [#849](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/849) | [#240](https://github.com/Mecca-Research/Modular-AI/pull/240) | Haswell-EP, 78 runs. Block-64 F16C AdamW reduced isolated pre-evaluation RSS from 610.0 to 592.3 MiB. | Use the corrected window. Preserve the 6×16 reduction. Separate verbatim probes from generalization. |
| [#860](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/860) | [#249](https://github.com/Mecca-Research/Modular-AI/pull/249) | Earlier 8573C guest with a different CPU allocation. Access pattern changed the winning path. | Resample working sets, latency, gather and KV layout locally. Resolve once outside the batch loop. |
| [#863](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/863) | [#257](https://github.com/Mecca-Research/Modular-AI/pull/257), [#264](https://github.com/Mecca-Research/Modular-AI/pull/264) | KERN_8..12 and KV packing, scales and registry identity. | Time an individual head with several layouts and retain the logical order. |
| [#872](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/872) | [#267](https://github.com/Mecca-Research/Modular-AI/pull/267) | KERN_13..17, matched L1 and recall controls, longer-horizon stability questions. | Measure early layer energy, gradient norms and the complete B0 trajectory. |
| [#877](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/877) | [#272](https://github.com/Mecca-Research/Modular-AI/pull/272) | Hybrid ABI 6. Original five-seed MWMG test BPB 2.2349 native vs 2.2339 Torch BF16. | Run the original pilot separately. Compare lowering and program reuse within ABI and shape. |
| [#883](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/883), [#886](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/886) | [#278](https://github.com/Mecca-Research/Modular-AI/pull/278), [#281](https://github.com/Mecca-Research/Modular-AI/pull/281) | KERN_16 v2, 18, 19, 20. The v3 report timed 146.2 μs cached GQA and 121.7 GFLOP/s on L1_FFN_NT. | Reuse packed B and compare the full trainer. A cached decoder is a different workload. |
| [#848](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/848), [#857](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/857) | [#242](https://github.com/Mecca-Research/Modular-AI/pull/242), [#247](https://github.com/Mecca-Research/Modular-AI/pull/247) | 4.8M memory controls reported 96.8% unseen two-hop with structured joins vs 15.8% on text and 4.4% with learned memory. | Separate missing slots, relation matches, retrieval and evidence release. |
| [#861](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/861), [#868](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/868), [#880](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/880) | [#259](https://github.com/Mecca-Research/Modular-AI/pull/259), [#250](https://github.com/Mecca-Research/Modular-AI/pull/250), [#262](https://github.com/Mecca-Research/Modular-AI/pull/262), [#275](https://github.com/Mecca-Research/Modular-AI/pull/275) | 13.3M MGWG at 1.2341 vs B0 at 1.2257 BPB, with 24.1 vs 48.0 MiB of 4K state. | Compare initialization and scale separately. WG11 here is a different model and budget. |
| [#902](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/902), [#903](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/903) | [#296](https://github.com/Mecca-Research/Modular-AI/pull/296), [#297](https://github.com/Mecca-Research/Modular-AI/pull/297) | Frozen profiles and trace digests, placed Haswell trainer, exact Q15 control. | Use the earlier archive as reference for every exact replay. |

### Public research used during this build

* [Goldberg on cancellation](https://docs.oracle.com/cd/E19957-01/806-3568/ncg_goldberg.html#9518), [Higham on summation](https://doi.org/10.1137/0914050) and [IEEE fused multiply-add semantics](https://docs.nvidia.com/cuda/floating-point/index.html#the-fused-multiply-add-fma) informed the isolated weight-gradient comparison. The experiment used the Intel AVX2 CPU path.

* Intel's [Optimization Reference Manual, volume 1](https://cdrdv2.intel.com/v1/dl/getContent/671488), 248966-051US, sections 3.4.1.6, 3.6.5 and 11.7.1, and the [Intrinsics Guide](https://www.intel.com/content/www/us/en/docs/intrinsics-guide/index.html) motivated explicit comparison of loop growth, register pressure and tile layouts.
* [Goto and van de Geijn](https://www.cs.utexas.edu/~flame/pubs/GotoTOMS_final.pdf) and [BLIS](https://doi.org/10.1145/2764454) motivate the small register kernel and reusable packing boundary. Streaming through L2 and address translation can limit a tile even when the capacity arithmetic seems favorable.
* [FlashAttention](https://arxiv.org/abs/2205.14135) and [FlashAttention-2](https://arxiv.org/abs/2307.08691) motivate separating data-movement and work-partition hypotheses. Their GPU speedups cannot predict this CPU. [GLU Variants Improve Transformer](https://arxiv.org/abs/2002.05202) provides the activation context. The Taylor trial is a local engineering experiment.
* [MonetDB/X100](https://www.cidrdb.org/cidr2005/papers/P19.pdf) informs the vectorized database control experiment. [ITU-T X.690](https://www.itu.int/rec/T-REC-X.690-202102-I/en) supplies DER framing requirements. The paper on [evaluation declarativity](https://arxiv.org/abs/2612.50641v1) informs the inherited witness semantics. No change to counts, absence or ordered proofs was licensed by those ideas.
* Intel's [Memory Latency Checker](https://www.intel.com/content/www/us/en/developer/articles/tool/intelr-memory-latency-checker.html), [Linux CPU topology](https://docs.kernel.org/admin-guide/cputopology.html), [CPU quotas](https://www.kernel.org/doc/html/latest/admin-guide/cgroup-v2.html) and [GCC feature detection](https://gcc.gnu.org/onlinedocs/gcc/x86-Built-in-Functions.html) motivated separate topology, contention and scheduling records. Measurements here come from BCIR's own kernels.
* [Mark Twain's Letters](https://www.gutenberg.org/ebooks/3194) and [The Letters of Charles Dickens](https://www.gutenberg.org/ebooks/25852) supply distinct historical datelines. The public [source ledger](temporal-datelines.json) preserves exact excerpts, source commitments and line numbers.

## 8. Recommended Phase 3

1. Test tied-input accumulation before gradient clipping, including the embedding path. Check derivatives by finite differences at identical and nearly parallel prefixes. Compare a smooth floor, the current normalization and unscaled wedge, separating first-position masking. Repeat complete trajectories on fresh seeds and windows with per-position gradients and held-out BPB.
2. Replicate the exact B0 projection on physical Haswell-EP and another Intel generation. Use a randomized order of complete training runs and at least three seeds per architecture, with the initial state and input windows pinned. Promote only after independent replay.
3. Measure backward dX and dW, vocabulary projection, optimizer and prepack refresh separately. Start with the largest measured stage. Test a packed-transpose or residual epilogue with the original reduction and clipping order. Retain a fast scalar fallback for small shapes.
4. Price StreamPack reuse over a range of sequence lengths, training shapes and schema versions. Measure preparation cost and invalidation on optimizer, generation and placement changes. Test head-major conversion only when a read count can amortize its cost.
5. Freeze independently authored questions and label ambiguous dates with multiple reviewers. Include code switching, unrelated writing and deliberately incomplete evidence. Retain answerable refusal, unsupported release, stale recall and forgetting as separate metrics before adding new knowledge sources.

The [protocol](PROTOCOL.md), [reproduction guide](REPRODUCE.md), [HAM notes](HAM.md), [temporal split](temporal-protocol.md), [checkpoint index](weights.json), [raw service trials](evaluation/time.json) and [viewer](viewer.html) accompany this report.
