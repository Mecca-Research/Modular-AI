# Which Emerald Rapids ideas survived measurement?

## Scope and placement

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

## Capacity and locality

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

## Byte versus word VNNI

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

## Instruction checks and limits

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
  register, including initialization. They are a diagnostic, not dynamic
  spill counts. Rerun objdump on the deployed compiler. Measure costs
  before attributing a stall to a port or an instruction transition.
* Full L1 training retains the original AVX2 binary. No softmax, SiLU or
  GELU approximation was substituted into the registered comparison.
  Evaluate those separately across logit ranges, extreme tails, loss,
  clipping and calibration. A local error bound on exp alone cannot
  certify unchanged attention order.
