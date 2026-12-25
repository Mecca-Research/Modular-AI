# B1 transformer with and without UC-8b features

**20 December 2026 · Independent BCIR SLM-1 experiment · CPU only**

Keep the conventional B1 decoder as the reference for SLM-2. The Unicode
version assigned higher probability to the held-out text on all three seeds.
It did not reliably change which token ranked first. **None of the models
predicted even one non-ASCII target correctly** in either held-out sample.
These short runs support a better coverage experiment before scaling up.

[Architecture and runner](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/tree/d7aa3a36209c58dade3b993c0570ccdf2a9d5533/training/tools/slm) · [Machine record](hardware.json) ·
[Protocol](protocol.json) · [Individual runs](by_seed.csv) ·
[Paired estimates](summary.json) · [File checksums](SHA256SUMS)

The [post-run comparison with the six-arm study](CROSS_STUDY.md) uses
the frozen #243 archive to check which effects repeat and proposes
controls for SLM-2 and later stages. It was added after these results
were committed.

The [follow-up R0 recall experiment](h2-recall/README.md) reproduces
the four-layer B1 and H1 controls, then compares 3:1, 2:1 and 1:1
GDN-2 to MLA schedules. Its 18 synthetic runs have a separate score,
weight archive and next training plan. They do not enter the nine
language-model runs below.

## Results at equal training exposure

Means across three matched seeds. Each checkpoint saw 163,840 targets.
The primary test contains 16,384 next-token predictions over 35,511 UTF-8
bytes. Accuracy is the fraction of teacher-forced next tokens ranked first.
It does not measure factual answers or conversational ability.

| Metric | B1 plain | B1 + UC-8b | B1 + shuffled rows |
|---|---:|---:|---:|
| Top-1 accuracy | 35.545% | 35.748% | 35.669% |
| Top-5 accuracy | 49.953% | 50.321% | 50.108% |
| Bits per byte, lower is better | 2.88806 | 2.86330 | 2.88265 |
| Research bits per byte | 2.68482 | 2.65837 | 2.67825 |
| Systems bits per byte | 3.10034 | 3.07734 | 3.09614 |
| Token perplexity | 76.63 | 73.82 | 76.00 |
| Training targets/s | 1,860 | 1,830 | 1,921 |
| Training seconds | 88.19 | 89.59 | 85.33 |
| Prompt tokens/s, batch one | 1,477 | 1,214 | 1,173 |
| Cached decode tokens/s, original | 1,319 | 1,077 | 1,127 |
| Mean of per-run p95 decode latencies, ms | 1.157 | 1.387 | 1.353 |
| Peak training process RSS, MiB | 343.65 | 349.68 | 349.67 |

![Per-seed results for accuracy, bits per byte, training and decode. Unicode lowered bits per byte on each paired seed.](comparison.png)

### How much did the real record help?

| Seed | B1 top-1 | Unicode top-1 | Shuffled top-1 | Unicode minus B1, percentage points | Unicode minus B1, bits/byte |
|---|---:|---:|---:|---:|---:|
| 101 | 35.565% | 36.694% | 35.870% | +1.129 | −0.03271 |
| 202 | 35.303% | 35.516% | 35.461% | +0.214 | −0.02646 |
| 303 | 35.767% | 35.034% | 35.675% | −0.732 | −0.01512 |

| Difference in matched runs | Mean | Two-sided 95% interval |
|---|---:|---:|
| Unicode minus plain, top-1 percentage points | +0.203 | −2.109 to +2.516 |
| Unicode minus shuffled, top-1 percentage points | +0.079 | −1.741 to +1.900 |
| Unicode minus plain, bits/byte | −0.02476 | −0.04692 to −0.00261 |
| Unicode minus shuffled, bits/byte | −0.01935 | −0.03354 to −0.00517 |

The [decision rule](protocol.json) required the lower accuracy bounds to
exceed +0.50 percentage points against both controls. Both failed. Each
domain's upper bits/byte change stayed under +0.01 versus plain. Training
cleared 95% of baseline throughput and the original decode measurement
fell short. **The screen failed.** Lower bits per byte (about 0.86% versus
plain) is a promising secondary result. The model can raise the probability
of the correct token while still ranking another token first.

Intervals use the three seed differences and a Student t critical value
of 4.303 with two degrees of freedom. They describe variation over these
initializations and batch schedules for a fixed test. Document selection,
other domains, the single fixed permutation and machine variation remain
sources of uncertainty. No multiplicity adjustment was applied to secondary
metrics. Treat them as exploratory.

### Equal training time

Use the first complete update reaching 60 seconds. The clock includes batch
assembly, forward and backward work and AdamW. It excludes initialization,
evaluation, checkpoint writes and logging. The [step histories](101-plain/steps.jsonl)
record the actual crossings. Training across all runs took 789.31 measured
seconds, or 828.90 seconds summed across the training processes including
their checks. Data preparation and final evaluation were separate.

| Mean at time budget | B1 plain | B1 + UC-8b | B1 + shuffled rows |
|---|---:|---:|---:|
| Actual seconds | 60.297 | 60.215 | 60.169 |
| Updates | 108.33 | 106.00 | 113.00 |
| Top-1 accuracy | 35.227% | 35.488% | 35.181% |
| Bits per byte | 2.93708 | 2.92954 | 2.93695 |

The time-matched accuracy difference versus plain was +0.260 percentage
points (95% interval −1.319 to +1.840). The bits/byte difference was
−0.00754 (−0.06203 to +0.04695). Neither resolves the comparison.

### Why the decoding cost remains open

One warmup preceded six measured batch-one continuations per checkpoint.
There were two distinct 64-token prompts, each repeated three times, with
64 generated tokens per prompt. Decode timing includes masking, greedy
selection and cached forward steps. The original Unicode mean was 18.35%
below plain. To check sensitivity to execution order, a [separate timing
replay](decode_repeat.json) ran all six arm orders for every seed. All 54
runs reproduced the original continuations. These repeated measurements
share nine checkpoints and two prompts.

| Replay decode tokens/s | Mean | Median | Sample SD |
|---|---:|---:|---:|
| B1 plain | 1,263 | 1,260 | 255 |
| B1 + UC-8b | 1,231 | 1,245 | 162 |
| B1 + shuffled rows | 1,125 | 1,114 | 137 |

The replay gap was 2.50%. Noise was substantial even between the two arms
with identical lookup code. Keep the original decision. Measure on a
dedicated CPU with longer, randomized prompt blocks before attributing a
stable cost to Unicode.

## Model and controls

The [R1/R2 Xeon study](../bcir-asm-xeon-training-study) and BCIR PRs
[#832–#845](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/tree/d7aa3a36209c58dade3b993c0570ccdf2a9d5533/training/tools/slm#why-b1) informed the template. B1 improved
technical loss and short-context decoding in that work. H1 was competitive
on general language and memory. We chose B1 to keep every decoder block
a transformer and isolate a single input change. No new search over learning
rates, host-specific kernel tuning or Gemini outputs informed this run.

- **Shared transformer.** Eight pre-normalized blocks, width 192, six
  query and three KV heads, head width 32, rotary positions, QK
  normalization, gated attention, RMSNorm, SwiGLU width 448 and a tied
  8,192-way classifier. All arms train the same 4,820,672 parameters.
  The pinned R1 C engine calls BCIR's tensor pool and AVX2 kernels.
- **Plain.** Use only the learned input embedding `E[token]`.
- **Unicode.** Add a fixed 192-element row to the current input embedding.
  The row represents category, script, block, IDNA status, identifier
  status, combining class with scalar count, UCA primary and confusable
  class. Eight 24-bit codes become signed values of magnitude 0.006.
  This costs 6 MiB. The output projection continues to use `E` alone.
- **Shuffled.** Permute those same rows within frequency groups of 256
  vocabulary slots, using training counts. This controls for perturbation
  magnitude, table footprint and lookup work.
- **Training.** FP32 weights and moments, FP64 loss and norm reductions,
  AdamW at peak 0.002 with 10 warmup updates and cosine decay, betas 0.9
  and 0.95, weight decay 0.1 and global gradient clip 1. Each update uses
  four windows of 256 targets. Seeds 101, 202 and 303 rotate arm order.
  Matched runs start at identical weights and see identical batches.
  Nine runs completed 1,440 updates and 1,474,560 target exposures.

This is an SLM-1 input experiment. There is no retrieval, RAG, trainable
router, online memory, accelerator path or claim of production readiness.
The scalar-aligned tokenizer is common to all arms, so the experiment
isolates Unicode features conditional on that tokenizer.

## Data, tokenizer and the coverage failure

The original Xeon study used local corpus caches that were absent from
the archived run. This comparison therefore uses a fresh reproducible
technical corpus from [BCIR at #851](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/tree/1b2f645b82ce7d80688c19f99cac8663624c507a/docs).
Historical scores and this study have different test sets. Document hashes,
their splits, lengths, filtering and token counts are in the
[data manifest](data_manifest.json).

A salted path hash divides Markdown documents into 90 training, eight
development and 12 test documents across research and systems. The pipeline
normalizes with BCIR Unicode 17, filters unsupported paragraphs, removes
whitespace-equivalent duplicates in split order and checks aligned halves
of 256-target windows for duplicates. Related documents can still share
phrases. Only training text fits the BPE merges. All seeds sample from
6,562 training windows. The primary test uses 32 windows in each domain.
A disjoint 64-window diagnostic from the same held-out documents favors
windows containing more non-ASCII targets. Its scores are reported separately.

The UC-8b generation `g-10d1b427d12456d1` has 2,285 DER character records.
The common tokenizer preserves scalar boundaries and has 8,023 generatable
slots. Training and scoring use all 8,192 logits. Greedy generation masks
internal and invalid slots. [Replaying the older tokenizer](tokenizer_control.json)
on the same 35,511 scored bytes required 13,541 tokens with ten UTF-8
scalar splits. The new profile took 16,384 tokens with zero splits, about
21% more tokens. This is a segmentation comparison. Measure bytes/s and
score identical text when comparing different tokenizers.

Two bottlenecks constrain what the experiment can say about language.

1. **Coverage before tokenization.** Of 4,991,471 normalized training
   scalars, 370 fell outside the record set. They occupied only 846 bytes,
   yet dropping whole affected paragraphs removed 1,052,933 bytes of
   paragraph bodies from 5,008,822 candidate bytes. Greek accounted for
   241 missing occurrences, Common for 87, Arabic for 24 and Latin for 18.
   See [coverage by document and code point](coverage.json). The roughly
   21% paragraph loss is independent of the 21% tokenizer expansion.
2. **Exposure during training.** The sampler delivered just 759, 813 and
   768 targets containing any non-ASCII bytes for seeds 101, 202 and 303,
   respectively, each under 0.5% of its run. Those represented only 26,
   40 and 36 different target IDs. [Per-ID counts](exposure.json) identify
   unseen and rarely seen tokens.

### Where did the gain occur?

This [post-run diagnostic](target_groups.csv) groups by the actual target
token, independent of the model's guess. It measures the spelling of the
target, which can differ from that of the current input. Each row shows
mean bits per byte over the three seeds. Denominators are per checkpoint.

| Target group | Tokens | Bytes | B1 plain | B1 + UC-8b | Shuffled |
|---|---:|---:|---:|---:|---:|
| Primary, ASCII | 16,319 | 35,334 | 2.8804 | 2.8555 | 2.8752 |
| Primary, non-ASCII | 65 | 177 | 4.4143 | 4.4287 | 4.3641 |
| Diagnostic, ASCII | 15,922 | 31,332 | 3.3963 | 3.3546 | 3.3874 |
| Diagnostic, non-ASCII | 462 | 2,021 | 2.7666 | 2.7500 | 2.7682 |

The primary bits/byte improvement came from ASCII targets. All nine
checkpoints scored zero top-1 **and** zero top-5 hits on non-ASCII targets
in both sets. Overall diagnostic top-1 was 29.956% plain, 30.251% Unicode
and 30.011% shuffled. Even an apparently good aggregate score can obscure
this failure. Greedy output is also repetitive. The [reloaded Unicode
checkpoint](checkpoint_smoke.jsonl) repeated “the” 16 times after the
prompt “A compiler can ”. These models were stopped at a fixed small budget.

## Cloud hardware and execution

The [hardware inventory](hardware.json) records the exact guest-visible
configuration, including CPU flags, topology, affinity, compiler options
and available memory per run. Each seed directory contains the original
measurement in `config.json`.

| Item | Observed value |
|---|---|
| CPU brand | AMD EPYC 9V74 80-Core Processor, AuthenticAMD family 25, model 17, stepping 1, microcode `0x1000065` |
| Guest topology | 9 visible logical CPUs, affinity 0–8, guest physical ID 0, core IDs 0–8, reported 2596.142 MHz and cache field 1024 KB |
| Training resources | Two BCIR workers per run, one run at a time. OMP and OpenBLAS thread limits both 1. No visible GPU devices |
| Guest memory | 10,206,448 KiB total, zero swap, 4,096-byte pages, 2,048 KiB huge page size |
| Filesystem size reported | 20,957,446,144 bytes |
| System | x86-64 Debian GNU/Linux 13 (trixie), Linux 6.18.64, glibc 2.41 |
| Engine | GCC 14.2.0 (Debian 14.2.0-19), C11, `-O3 -march=native -ffp-contract=off`, BCIR AVX2 / FMA, pthreads |
| Host tools | CPython 3.12.16, NumPy 2.3.5, scipy-openblas 0.3.30. Native C implements training |
| Timers | `CLOCK_MONOTONIC` for elapsed time and process CPU time for each update |

The processor brand describes the host model. The guest exposed nine
logical CPUs. Cgroup limit files were unavailable. Physical cache layout,
exclusive host allocation, power and sustained clocks were unobserved.
Throughput here is specific to this guest, load and executable.

## Archive and replay

[Source revisions](source.json) bind the exact template, BCIR documents
and Modular-AI engine. [Engine inputs](engine.json) include the three R1
source hashes, two BCIR runtime hashes and build flags. The final template
moved a trailing newline from the bridge fragment to its wrapper. The
[rebuild](rebuilt_engine.json) has a different fragment digest and identical
generated C and binary hashes. Rebuilding also reproduced the tokenizer,
`data.npz` and [preflight results](preflight.json) byte for byte.

| Files | Contents |
|---|---|
| `data.npz`, `stress.npz`, [tokenizer.json](tokenizer.json) | All input windows, document locators, target lengths, masks, frozen features, permutation, diagnostic windows and BPE rules. Each 257-ID row yields 256 shifted targets. |
| [progress.log](progress.log), each `steps.jsonl` | Original progress log and all 1,440 updates with window IDs, learning rate, loss, gradient norm, parameter RMS and timing. |
| Each `config.json` and `training.json` | Initialization, schedule and data digests, development losses at 40-step intervals, memory, timers, checkpoint hashes and exact step-81 restart verification. |
| Each `evaluation.json` | Both budgets, domains, pooled metrics, final diagnostic, greedy prompt and output IDs and text, per-token latency and full versus cached logit checks. |
| Each `wall_predictions.npz` and `final_predictions.npz` | For each target, its ID, rank, negative log probability, top five IDs and their log probabilities. Load with `allow_pickle=False`. |
| Each `wall/` and `final/` | All 18 inference checkpoints as lossless little-endian FP32 arrays, six gzip parts each. The loader verifies each reassembled 19,282,688-byte file against its original SHA-256. |
| [by_seed.csv](by_seed.csv), [summary.json](summary.json), [decode_repeat.json](decode_repeat.json) | Individual endpoints, paired intervals and decision, plus the post-run timing replay. |

Optimizer moments were restored and verified during training. Their hashes
are included. The archive contains inference weights and training receipts,
without the transient optimizer buffers or a host-specific shared library.
Rebuild from the pinned sources to run the models. For example, [seed 101
plain](101-plain/), [Unicode](101-unicode/) and [shuffled](101-shuffle/)
can be inspected side by side.

### Verification and reuse

From this directory on Linux, set `BCIR` to an absolute checkout of the
[template revision](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/tree/d7aa3a36209c58dade3b993c0570ccdf2a9d5533/training/tools/slm). Use the pinned R1 source files in the
same Modular-AI checkout. The following commands verify the archive and
recompute the summary from the saved predictions. The final command
builds a temporary engine and runs the checkpoint on a trusted AVX2,
FMA and F16C host with GCC and pthreads.

```bash
sha256sum --check --quiet SHA256SUMS
export OUT="$PWD"
export MODULAR="$(cd ../.. && pwd)"
python3 "$BCIR/training/tools/slm/summarize.py"
python3 target_groups.py
sha256sum --check --quiet SHA256SUMS
python3 "$BCIR/training/tools/slm/run.py" --modular "$MODULAR" generate \
  --archive "$OUT" --arm unicode --seed 101 --when final \
  --prompt "A compiler can " --tokens 32
```

The summary and subgroup scripts regenerate their CSV and JSON outputs in
place using Python 3.12 and NumPy 2.3.5. [plot_study.py](plot_study.py)
uses Matplotlib to rebuild the figure. For a fresh training run follow
the [template instructions](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/tree/d7aa3a36209c58dade3b993c0570ccdf2a9d5533/training/tools/slm#reproduce) in a new directory.
The 60-second crossing and performance numbers will vary by host.

## Handoff for Gemini and SLM-2

1. Compare Gemini's results only after matching the test document hashes,
   target bytes, training exposure, precision, model size, cache policy and
   timing boundaries. If tokenization differs, rescore a shared byte set
   and compare bits/byte and bytes/s. Report CPU allocation and accelerator
   details separately. This experiment used no Gemini outputs.
2. Freeze B1 as the SLM-2 control. Bind the approved source mask and
   generation before pricing. Compare no lookup, exact lookup and shuffled
   records on the **same checkpoint**. Measure refusals, wrong-source
   accesses, bytes read and latency alongside accuracy. This isolates
   retrieval from retraining and feature injection.
3. Before scaling the Unicode arm, test a reversible unsupported-span
   policy with explicit coverage flags, prioritize Greek and scientific
   symbols in UC-9 planning and allocate a multilingual holdout with
   enough examples per script. Refit only on training data, expand the
   seed count and repeat both budgets. Leave hardware tuning for a later
   pass.
