# Intel 8573C driver measurements and model replication

## Target

Intel Xeon Platinum 8573C (Emerald Rapids), GenuineIntel family 6,
model 207 (0xCF), stepping 2, KVM x86-64 guest. Debian 13, Linux
6.18.64, glibc 2.41, GCC 14.2.0. Three visible vCPUs (0–2), cgroup
200 ms per 100 ms and 8 GiB memory. A CPU quota of two does not imply
two dedicated physical cores. The guest exposes 64-byte lines, a 48 KiB
12-way L1d, 32 KiB L1i, 2 MiB 16-way L2 and 260 MiB shared 20-way L3.
CPUs 0 and 1 have the same guest L1/L2 IDs despite distinct core IDs.
No frequency control, performance counters, cache locking or proof
of physical cache residency. The guest scheduler can affect every time.

AVX2, FMA, F16C, AVX-512F/DQ/BW/VL and VNNI are visible. XCR0 is 0xe7.
The AMX hardware and OS state required for execution are unavailable
in this guest. [BCIR #860](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/860)
had the same family, model and stepping with different vCPU and AMX
exposure. Keep the runtime feature and OS state checks ahead of any
model-specific optimization.

## Single-thread HAM replay

[All 1,625 cells](intel/cells.csv) join to the published archive by
group, kernel, ISA, thread count, working set, parameter and unit.
The [host manifest](intel/host.json) binds source files and the prior
summary. Three serial passes used the existing HAM benchmark. Each
entry is the median of the pass values. The chain-clock diagnostic
pools three readings per pass. Full per-pass spread and guest load
are retained in [one](intel/pass1.csv), [two](intel/pass2.csv) and
[three](intel/pass3.csv). The initial third pass was killed under
memory pressure. Its partial measurements were discarded and the
whole pass repeated after freeing scratch RAM. GCC emitted existing
indentation warnings in the harness.

| Operation and working set | AVX2 | AVX-512VL (256-bit) | AVX-512 (512-bit) | #860 AVX2 | #860 512-bit |
|---|---:|---:|---:|---:|---:|
| read, 32 KiB (GB/s) | 199.8 | 202 | 358.5 | 121.2 | 192.4 |
| dot, 32 KiB (GB/s) | 262.5 | 264 | 370.1 | 145 | 210.5 |
| gather, 32 KiB (Gelem/s) | 6.095 | 5.894 | 5.821 | 3.026 | 3.039 |
| read, 1 MiB (GB/s) | 134.8 | 136.1 | 161.1 | 83.87 | 105.6 |
| dot, 2 MiB (GB/s) | 73.14 | 71.03 | 68.47 | 47.69 | 51.16 |
| read, 4 MiB (GB/s) | 31.48 | 31.17 | 31.01 | 27.96 | 26.22 |
| gather, 64 MiB (Gelem/s) | 0.1705 | 0.1736 | 0.1732 | 0.3053 | 0.2743 |
| read, 512 MiB (GB/s) | 15.98 | 16.28 | 18.44 | 10.88 | 14.09 |
| gather, 512 MiB (Gelem/s) | 0.1137 | 0.1127 | 0.1125 | 0.1616 | 0.1601 |

These kernels measure synthetic streams. Dot reports byte bandwidth,
gather reports billions of elements per second. They do not run the
semantic verifier. Several choices are worth testing on the next branch.

1. Resolve ISA once per operation family. At n=256, a preselected
   function pointer took 7.23 ns/call versus 7.22 for a direct call and
   8,843 for per-call CPUID in this guest. Include dispatch in end-to-end
   tests. CPUID cost is sensitive to virtualization.
2. Start with contiguous data. A 16 MiB eight-head AVX2 KV single-head
   read achieved 71.97 GB/s head-major versus 10.86 with 64-byte
   chunks. Sweep 16 and 32 rows per eight queries on the actual paired
   Q15 buffers, using the working-set equation in [the plan](NEXT_STEPS.md).
   Split candidate generation from full conflict and proof checks.
3. Try AVX2, masked 256-bit and 512-bit versions explicitly. ZMM won
   the small contiguous read. AVX2 led 32 KiB random gathers. At
   4 MiB the three read rates were within 2%. Keep small scalar
   intersections and compare wider masks only when support is observable.
4. Interleave independent authorized requests. For 1 GiB and 4 KiB
   pages the effective cost was 189.85 ns/load on one chase chain and
   17.81 on 32 chains. This is throughput under parallel misses.
   Latency for a dependent chain remains high. Measure head-of-line
   blocking and tail latency at the same time.
5. Treat software prefetch as a separate ablation. AVX2 64 MiB T0 reads
   produced 30.97 GB/s without lookahead, 26.11 at distance 256 and
   32.00 at 16,384 in the harness. Do not hard-code one distance.

## Full native Track 1B runs

The [historical index](CROSS_REFERENCE.md) locates the training runs in
Modular AI #281 and the matching BCIR #886 work. Four complete L1 jobs
started from initialization on this guest. Historical KV corpus build
verified 111 BCIR and 57 GPT documents, the BPE-4096 tokenizer, token
lengths, and four independent binary split digests. Train contains
6,842,691 positions, development 686,786, BCIR test 114,335 and GPT
test 1,514,805. Each job used the same sampled stream of 245,760
positions (8 × 256 × 120). The four jobs processed 983,040 positions
in total. This is the full registered schedule, a fraction of one
pass through the training corpus. Evaluation uses the published
128/64/128 stride windows for development, BCIR test and GPT test.

Six layers, width 256, seed 101, native two-thread pool, FP32, cosine
schedule with 20 warmup steps, peak 0.0025 and norm clipping at 1.
The engine translation unit uses GCC's Haswell target. BCIR runtime
objects use the current manifest flags. Python 3.12.14 supplies Unicode
15.0 categories for the historical feature builder alongside the
assembled Unicode tables. The semantic catalog is Unicode 17. No change
to the semantic checkpoints. No new alternative-stack measurement.

| Model | Parameters | Seconds | Tokens/s | #281 tokens/s | Ratio | Peak RSS MiB | Max grad norm | Identical bytes |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| [B0_GQA](intel/training/B0_GQA.json) | 6,450,432 | 104.628 | 2,348.9 | 2,469.1 | 0.951× | 463.9 | 3.95 | yes |
| [WG11_gNorm_t1](intel/training/WG11_gNorm_t1.json) | 6,441,216 | 102.210 | 2,404.5 | 2,407.2 | 0.999× | 475.9 | 554.62 | yes |
| [MWMG_Hybrid](intel/training/MWMG_Hybrid.json) | 6,441,188 | 109.021 | 2,254.2 | 2,281.8 | 0.988× | 491.9 | 2.88 | yes |
| [Triad_GW_UniSLM](intel/training/Triad_GW_UniSLM.json) | 6,479,768 | 106.383 | 2,310.2 | 2,279.3 | 1.014× | 500.2 | 5.27 | yes |

| Model | Final loss | Development BPB | BCIR test BPB | GPT test BPB | Max absolute BPB change from #281 |
|---|---:|---:|---:|---:|---:|
| B0_GQA | 6.92574 | 3.09011 | 3.26389 | 2.75947 | 0.00000 |
| WG11_gNorm_t1 | 6.46340 | 2.88146 | 3.07590 | 2.55259 | 0.00000 |
| MWMG_Hybrid | 7.02534 | 3.11355 | 3.26327 | 2.76744 | 0.00000 |
| Triad_GW_UniSLM | 7.05615 | 3.11499 | 3.29577 | 2.78794 | 0.00000 |

BPB means bits per byte, lower is better. 4 of four newly trained files
matched the published SHA-256 exactly. All four reloads reproduced the
new evaluations at the original five-decimal precision. Use [the
archived weight directory](../../checkpoints-2026-12/haswell-v3-2026-12-29/l1/)
for byte-matched models. [Machine-readable controls](intel/training/historical.json)
also bind the prior report and training source digests. Run times include
the training loop. Peak RSS is the worker process high-water mark,
including setup and evaluation. Comparing the current and prior hosts
cannot isolate the effect of any one kernel.

WG11 achieved the lowest BPB in this panel. Its gradient norm reached
554.62 before clipping compared with 3.95 for B0. Repeat with additional
seeds and inspect early-step clipping and longer schedules before making
it the default. A language-model BPB gain says nothing about which
predicate or source a query selected.

## Same-host placement experiment

[Six matched pairs per architecture](intel/training/affinity.json) each
use six training updates from initialization and the first six cosine
rates. The two CPU placements see identical sampled windows within each
pair. The order alternates. The main and worker affinity masks are checked
inside each trial. The main thread returns to its original mask. Every
loss, gradient norm and final parameter digest agreed within each pair.

| Model | 0+1 tokens/s | 0+2 tokens/s | Total time 0+1 / 0+2 | 0+2 wins |
|---|---:|---:|---:|---:|
| B0_GQA | 2,380.7 | 4,163.1 | 1.749× | 6/6 |
| MWMG_Hybrid | 2,223.8 | 3,688.1 | 1.659× | 6/6 |

Treat the placement numbers as a short paired probe. They include the
first update and omit model creation. They do not replace the full jobs
above. Replicate across host loads and hardware before setting a default.
No kernel fusion, runtime affinity default, driver dispatch or training
policy has been changed by these measurements.

## Full 120-step confirmation

After observing the paired results we repeated all four native jobs
from initialization on CPUs 0+2. Only the process mask changed. The
engine selects the first two available CPUs. Short probes verified the
per-thread masks. This follow-up uses a later block of time and a single
seed. It cannot separate concurrent host conditions from the placement
effect. Keep the interleaved short runs as a control.

| Model | 0+1 seconds | 0+2 seconds | 0+1 tokens/s | 0+2 tokens/s | Time ratio |
|---|---:|---:|---:|---:|---:|
| [B0_GQA](intel/training/pair02/B0_GQA.json) | 104.628 | 60.768 | 2,348.9 | 4,044.2 | 1.722× |
| [WG11_gNorm_t1](intel/training/pair02/WG11_gNorm_t1.json) | 102.210 | 59.327 | 2,404.5 | 4,142.5 | 1.723× |
| [MWMG_Hybrid](intel/training/pair02/MWMG_Hybrid.json) | 109.021 | 64.645 | 2,254.2 | 3,801.7 | 1.686× |
| [Triad_GW_UniSLM](intel/training/pair02/Triad_GW_UniSLM.json) | 106.383 | 62.779 | 2,310.2 | 3,914.7 | 1.695× |
| All schedules | 422.242 | 247.519 | 2,328.1 | 3,971.6 | 1.706× |

All eight training jobs reproduced their four corresponding archived
models byte for byte. The same four model configurations were repeated
on the same examples. Total processing across the two full panels was
1,966,080 training positions. The [reloaded scores](intel/training/pair02/reload.json)
matched on all three splits and the [comparison](intel/training/placements.csv)
includes both SHA-256 and the actual Git blob for every set of weights.
The archive reuses the existing files. Do not multiply a training speed
ratio by an evidence-query speed ratio.

**First driver candidate.** For a two-thread pool, enumerate allowed
processor pairs. Include one pair across distinct reported L2 groups,
and the current default. Time a representative training step and a
verified request independently. Use a measured winner only if it repeats
under interleaved loads with identical outputs, respects the caller's CPU
mask and restores that mask on exit. Cache the choice against the operation,
topology, quota and ISA. Keep the portable default when the measurements
are inconclusive. Do not hard-code guest CPU numbers.
