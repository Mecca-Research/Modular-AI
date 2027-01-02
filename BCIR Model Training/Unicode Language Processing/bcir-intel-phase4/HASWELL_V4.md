# What Gemini's Haswell v4 results contribute to the Intel driver

**Retain the bounded language-model head, the one-layer packing option
and explicit worker placement as candidates.** Each has a useful measured
case and a distinct cost. The archived evidence supports calibrating them
by shape and lifetime. It gives no single throughput multiplier for
Phase 4.

## Two experiments and two hosts

Gemini's [BCIR #905][bpr] added the AVX2 runtime kernels and pool changes
at [fb333e21][report]. The training engine and its policies are in the
[Modular AI #298][mpr] archive at [ae656751][archive]. The [Phase 4
compatibility replay](haswell/replay.py) holds the trainer fixed while
swapping runtime units. Replaying the runtime alone cannot reproduce the
archive's choice of strip size, weight lifetime or training arena. The
[Phase 4 primary comparisons](PROTOCOL.md) retain the original frozen
trainer and seeds.

| Reported property | Gemini Haswell v4 | Phase 4 primary guest |
|---|---|---|
| CPU exposure | Xeon Haswell-EP, 2.30 GHz, two virtual CPUs | Xeon Platinum 8573C, family 6, model 207, stepping 2 |
| Linux guest | Ubuntu 24.04, KVM | KVM, CPUs 0–2, quota of two CPUs |
| Relevant instruction sets | AVX2, FMA3, F16C | AVX2 and AVX-512 |
| L1 data, L2, shared L3 | 32 KiB, 256 KiB, 45 MiB | 48 KiB, 2 MiB, 260 MiB |

The historical [report][report] describes a virtual machine. The six
result files do not certify the underlying physical processor, effective
frequency or cache residency. The quoted 147.2 GFLOP/s is a theoretical
ceiling of 2 workers × 2.30 GHz × 2 vector FMAs per cycle × 8 FP32 lanes
× 2 operations. The reported 96.6% uses that denominator. Neither guest
demonstrates dedicated bare-metal Haswell-EP performance. Running AVX2
on the current guest also retains its cache hierarchy.

**Provenance check.** The report quotes the earlier [806c9222
manifest][old] with SHA-256
`47cfbb20dc04e62e913d9067f2321f0a7e9f535b53a11b4e7b340c5dcd1e5223`.
The [merge manifest][manifest] hashes to
`dd5b18659cad7f706b8e857f810d4f27e8f0582de9ac135652ea8c37b5b3a857`.
Only the archive-copy helper and manifest changed within the study
between those revisions. All six result JSON files checked against the
merged byte hashes. This check does not validate physical hardware or
rerun the original study.

## Prepacking and matrix shape

[KERN_20][kernels] reuses packed B, unrolls the 6 × 16 AVX2 kernel by
two along K, packs A in eight-column groups and splits sufficiently
wide outputs across N. The [C++ harness][bench] times packing and execution
separately. Below, the final column estimates the fastest listed vendor
time divided by the sum of BCIR's median GEMM time and one median B pack.
It is a cost estimate from [Track 3][direct]. A ratio above one favors
BCIR. Vendor implementations were oneDNN 3.15.0 and oneMKL 2026.0.3.

| Operation, M × N × K | BCIR GFLOP/s | B pack ms | BCIR ms | oneDNN ms | oneMKL ms | With one pack |
|---|---:|---:|---:|---:|---:|---:|
| QKV, 2048 × 256 × 256 | 132.15 | 0.0065 | 2.0313 | 1.8814 | 1.9497 | 0.923× |
| FFN, 2048 × 704 × 256 | 142.24 | 0.0183 | 5.1899 | 5.6780 | 7.8240 | 1.090× |
| Head, 2048 × 4096 × 256 | 131.60 | 0.1870 | 32.6367 | 33.2459 | 31.3629 | 0.955× |
| FFN gradient, 704 × 256 × 2048 | 128.34 | 0.1100 | 5.7518 | 5.8960 | 5.6681 | 0.967× |
| Larger FFN, 4096 × 1024 × 384 | 134.85 | 0.0510 | 23.8876 | 25.1878 | 22.6545 | 0.946× |

The headline FFN win uses width 704. The actual [B0 recipe][trainer]
uses width 688. Use the actual dimensions, leading dimensions and
transpose direction as part of dispatch. Price both packing and
refresh after every optimizer update. Frozen inference can amortize a
pack across calls. An interleaved end-to-end measurement remains
necessary even where the sum of medians looks favorable.

## Bounded logits and HAM

[KERN_22][strip] evaluates a vocabulary projection strip, overwrites it
with cross-entropy gradients normalized by the global valid-target count,
computes dH and accumulates dW. The final strip also computes the squared
weight-gradient norm. At 384 rows × 4,096 classes × 4 bytes, the temporary
is 6 MiB. At 8,192 classes the [archived trainer][engine] uses 192 rows
for the same budget. The packed path enables strips at 512 or more
input rows. The 256-row single-profile Phase 4 adaptation experiment is
below that historical threshold.

| Track 3 head, forward and backward | BCIR strip | BCIR full | oneDNN full | oneMKL full | Temporary bytes in MiB, full → strip |
|---|---:|---:|---:|---:|---:|
| 2,048 rows, D256, V4096 | 116.97 ms | 119.98 ms | 121.13 ms | 145.80 ms | 64 → 6 |
| 4,096 rows, D512, V4096 | 479.19 ms | 428.35 ms | 428.65 ms | 473.75 ms | 128 → 6 |

The second strip ran 11.9% longer than full BCIR. It also differs from
the actual larger training model, D384 and V8192. Track 3 reports zero
one-versus-two-thread bit differences, yet relative dW error versus the
full reference reached 2.903 × 10⁻⁷. Preserve the [Phase 4](PROTOCOL.md)
exact trajectory check before adopting any regrouping of reductions.

The [whole-step ablations][speed] separate several effects.

* B0 at 8 × 256 improved from 745.97 to 710.09 ms with strips. Peak RSS
  fell from 426.00 to 368.09 MiB. At 8 × 512 and V8192 the corresponding
  change was 3,214.61 to 3,199.84 ms and 1,182.01 to 931.98 MiB. A
  large memory saving can coexist with a small throughput change.
* On the larger training configuration, packing one layer at a time
  with a persistent output head reduced RSS from 990.94 to 931.98 MiB
  and step time from 3,288.58 to 3,199.84 ms versus full prepacking.
  Store the ring as an explicit HAM allocation with an epoch per
  weight revision. Cache capacity alone cannot guarantee residency.
* Advising huge pages only on the hot region reduced reported larger-model
  startup from 6.080 to 0.558 s versus advising the whole arena. The
  separate GEMM page-size probe reported 102 MiB of anonymous huge pages
  in both arms. Its 1.048× timing does not isolate actual page backing.
  Record per-mapping backing and page faults before crediting the TLB.
* The [pool change][pool] uses 128-byte spacing for shared counters.
  The reported two-worker empty barrier was 372.49 ns. In our distinct
  [fixed-placement experiment](stream/AFFINITY.md), moving the worker
  from CPU 1 to 2 at fixed caller 0 gave 1.378× over 16 resident updates
  on the wide hybrid, but only 12 wins in 24 short prompt pairs.
  Calibrate pool placement separately from padding and retain the
  original profile when a different mask invalidates its measurements.

## Training, inference and accuracy

[Stage 0A][parity] checks five smaller models at 8 × 64. All passed
one-step comparisons against JAX 0.12.2 and showed zero one-versus-two
thread differences in forward output, gradients and updated weights.
[Track 1A][speed] measured steady steps against JAX on the same session.
For B0 it reported 710.09 versus 1,149.50 ms. The historical [Track 1B
tables][runs] instead take their JAX wall times from #883. Their end-to-end
ratios use a historical comparator.

The following [real-text archived results][real] use one seed, 101,
and 120 updates of 8 × 256. Accuracy is next-token accuracy on test_bcir.
The 24-profile evidence tests measure a different task.

| Archived model | Tokens/s | Peak gradient norm | Accuracy | test_bcir bits/byte | test_gpt bits/byte |
|---|---:|---:|---:|---:|---:|
| B0 GQA | 2,858.9 | 3.95 | 3.229% | 3.26239 | 2.76000 |
| WG11 gNorm t1 | 2,807.1 | 858.51 | 4.999% | 3.07223 | 2.54943 |
| MWMG hybrid | 2,607.9 | 2.88 | 2.771% | 3.26330 | 2.76745 |
| Triad GW UniSLM | 2,680.3 | 5.27 | 1.929% | 3.29649 | 2.79120 |

For context, [Phase 4 B0 on seed 101](training.csv) yielded 5,565.0
tokens/s for the Phase 3 control, 5,151.5 for GCC, 5,663.5 for ICX,
5,855.5 for packed oneMKL and 6,031.0 for oneDNN. The three native
trajectories gave 3.210% test_bcir accuracy and 3.26389 bits/byte.
These are separate guest observations. The archive times a complete
training call and Phase 4 sums timed loss, backward and optimizer calls.
The archive supplies no matching input-window and initial-weight digests.
A cross-host throughput quotient cannot isolate the effect of #905.

For [Phase 4 normalized WG11](longer.csv), seed 101 through step 120,
the matched control and stable derivative peaked at 554.62 and 3.07.
Accuracy reached 5.048% and 6.219%, respectively. The old 858.51 spike
supports retesting the stable derivative with the archived trainer.
Its cause cannot be established from the archive's single maximum.

Three further boundaries matter for the driver.

1. **Attention.** KERN_16 took 12.96 ms forward plus backward on
   8 × 256 against 26.50 ms for oneDNN primitives and 38.03 ms for the
   oneMKL composition. oneDNN Graph's 6.33 ms is forward only, comparable
   to BCIR's 3.85 ms. The clustered fixture skipped 67.56% of blocks.
   All four Track 1B training records measured zero blocks skipped.
   Keep actual skip counts beside any pruning claim.
2. **Decode.** [Track 2][decode] reports B0 mean cached throughput over
   4,096 steps of 701.08 tokens/s FP32, 1,045.25 with F16C and 1,214.37
   with Q8 weights and KV. The ggml 1.2.0 controls gave 429.33 and
   552.27 tokens/s in FP32 and F16C. Holding Q8 weights fixed, replacing
   FP32 KV with KERN_21 Q8 KV reduced storage from 24 to 6.75 MiB and
   raised mean throughput from 1,123.00 to 1,214.37. The combined Q8
   output agreed on 63 of 64 top predictions versus BCIR FP32. Relative
   perplexity rose 0.0131% on 1,024 development tokens. Require a larger
   script-stratified decode test before adoption. The archive omits
   OpenVINO. Use the [Phase 4 graph comparison](GRAPH_EXECUTION.md) for
   full-sequence inference and keep cached decode separate.
3. **Recall.** In [Track 1C][recall], normalized WG11 reached 100%
   ordered recall at length 64 across three seeds. Single-key lookup at
   length 256 ranged from 7.8% to 22.7%. Ordered recall alone cannot
   support claims about evidence retrieval or general language ability.

[bpr]: https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/905
[mpr]: https://github.com/Mecca-Research/Modular-AI/pull/298
[report]: https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/fb333e21575392525c7c83fbdfa43ea9472d1079/docs/research/BCIR_HASWELL_V4_TROPICAL_PEEPHOLE_NDTMEM_REPORT_2027-01-01.md
[kernels]: https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/fb333e21575392525c7c83fbdfa43ea9472d1079/runtime/c/bcir_asm_avx2.c#L7032
[strip]: https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/fb333e21575392525c7c83fbdfa43ea9472d1079/runtime/c/bcir_asm_avx2.c#L7910
[pool]: https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/fb333e21575392525c7c83fbdfa43ea9472d1079/runtime/c/bcir_tensor.c#L1078
[archive]: https://github.com/Mecca-Research/Modular-AI/blob/ae65675146d48a78ecf5a92daa90323840ed79de/BCIR%20Model%20Training/bcir-haswell-v4-vs-intel-stacks-study/README.md
[old]: https://github.com/Mecca-Research/Modular-AI/blob/806c92227f1fe4529fc05f1da5cb5bd87373c9c5/BCIR%20Model%20Training/bcir-haswell-v4-vs-intel-stacks-study/MANIFEST.json
[manifest]: https://github.com/Mecca-Research/Modular-AI/blob/ae65675146d48a78ecf5a92daa90323840ed79de/BCIR%20Model%20Training/bcir-haswell-v4-vs-intel-stacks-study/MANIFEST.json
[trainer]: https://github.com/Mecca-Research/Modular-AI/blob/ae65675146d48a78ecf5a92daa90323840ed79de/BCIR%20Model%20Training/bcir-haswell-v4-vs-intel-stacks-study/src/stage1_bcir_vs_jax_train.py#L129
[engine]: https://github.com/Mecca-Research/Modular-AI/blob/ae65675146d48a78ecf5a92daa90323840ed79de/BCIR%20Model%20Training/bcir-haswell-v4-vs-intel-stacks-study/src/bcir_avx2_mixer_engine.c#L728
[bench]: https://github.com/Mecca-Research/Modular-AI/blob/ae65675146d48a78ecf5a92daa90323840ed79de/BCIR%20Model%20Training/bcir-haswell-v4-vs-intel-stacks-study/src/bench_track3_kernels_c.cpp#L238
[parity]: https://github.com/Mecca-Research/Modular-AI/blob/ae65675146d48a78ecf5a92daa90323840ed79de/BCIR%20Model%20Training/bcir-haswell-v4-vs-intel-stacks-study/results/stage0_bcir_v4_vs_jax_parity.json
[speed]: https://github.com/Mecca-Research/Modular-AI/blob/ae65675146d48a78ecf5a92daa90323840ed79de/BCIR%20Model%20Training/bcir-haswell-v4-vs-intel-stacks-study/results/track1a_bcir_v4_vs_jax_speed.json
[real]: https://github.com/Mecca-Research/Modular-AI/blob/ae65675146d48a78ecf5a92daa90323840ed79de/BCIR%20Model%20Training/bcir-haswell-v4-vs-intel-stacks-study/results/track1b_l1_bcir_v4.json
[recall]: https://github.com/Mecca-Research/Modular-AI/blob/ae65675146d48a78ecf5a92daa90323840ed79de/BCIR%20Model%20Training/bcir-haswell-v4-vs-intel-stacks-study/results/track1c_r0_bcir_v4.json
[decode]: https://github.com/Mecca-Research/Modular-AI/blob/ae65675146d48a78ecf5a92daa90323840ed79de/BCIR%20Model%20Training/bcir-haswell-v4-vs-intel-stacks-study/results/track2_zero_python_4k_decode_v4.json
[direct]: https://github.com/Mecca-Research/Modular-AI/blob/ae65675146d48a78ecf5a92daa90323840ed79de/BCIR%20Model%20Training/bcir-haswell-v4-vs-intel-stacks-study/results/track3_direct_c_kernels_v4.json
[runs]: https://github.com/Mecca-Research/Modular-AI/blob/ae65675146d48a78ecf5a92daa90323840ed79de/BCIR%20Model%20Training/bcir-haswell-v4-vs-intel-stacks-study/FULL_MODEL_RUNS.md
