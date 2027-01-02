# Phase 3 measurements · Intel HAM and StreamPack

**Keep automatic promotion disabled.** Repeated reads of one head from
a large token-major image often repay extraction. In training, guarded
reuse usually beat lowering at every update on the compact model. The
previously selected resident route retained an advantage where it was
already available. On the larger #877 model, the policy made the wrong
choice. The [protocol](PLAN.md) fixes the thresholds before evaluation.

## What the checks establish

All ten native cases completed 114 updates per arm, or 3,420 individual
updates. All three arms produced identical event traces and boundary
state digests at each of 240 checkpoints. The four cases shared with
Phase 2 reproduced all 36 initial step digests. The eight invalidation
tests per ABI rejected each stale entry before another update. Median
rejection took 8 µs in both cases. Rebuilding the compact 2 × 16 workload
took 17.47 ms on ABI 5 and 18.31 ms on ABI 6.

All 400 held-out layout windows matched the reference sum. Each extracted
head matched every byte in order. The four separate codec fixtures also
round-tripped. The 64-segment v1 and v2 samples used 4,737 bytes each.
With channel metadata the v3 fixture used 5,313 bytes and with generation
metadata v4 used 5,953 bytes. Median encode/decode times respectively were
88.59/163.11, 86.82/158.59, 92.34/176.70 and 115.00/206.22 µs. Fixture
contents vary by feature. The native runs all retained v4.

## Where the time went

**Program reuse.** At 2 × 16, width 32, ABI 5 saved a median 0.570 ms
per update in calibration by reusing the C program. The extra verification
cost 1.104 ms per submitted window. Nine paired observations priced the
window at a minimum of three updates. In the held-out run, one update
took a median 2.167 ms with the guards, compared with 0.959 ms for
lowering. For 16 updates the medians were 7.926 and 15.018 ms. Direct
Phase 2 resident execution took 6.879 ms. It omits the new lineage checks.

**Why 1 × 8 on #877 took nine seconds to prepare.** Setup took 8.919,
9.057 and 9.146 seconds in the three uninstrumented trials. These timings
exclude initial transient sizing. On a [separate instrumented replay](diagnostic.json),
3,525 of 3,557 CPU samples included K_BCIR's
[exact layout search](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/f1837a8f8a42dadd560ef1e6811d1b38b1808ea4/bcir/kbcir/static_memory.py#L785).
It ran twice because the study first sizes the transient arena and then
prepares the placed program. For 87 values, each call consumed its full
200,000 candidate expansions. Sizing spent 9.155 seconds in the solver
and preparation spent another 9.521 seconds there. At 1 × 128 the same
number of values reached the 907,776-byte bound with zero expansions.

The smaller case finished with a 49,152-byte layout against a 49,120-byte
lower bound. Replaying the exact solver on the same items at budgets of
1, 64 and 2,048 preserved every offset digest and the extent. In the second
call these probes took 3.675, 5.489 and 97.803 ms respectively. These are
single isolated solver observations. The executed training programs retained
the full solver budget. None of the smaller-case results proved byte
optimality. If an allocator charges whole 64-byte lines from an aligned
base, the lower bound and the incumbent both cost 768 lines. Test an
explicit line-rounded objective with a reusable verified placement for
both calls. Keep the byte objective available where slack matters.

**Wide #877 regression.** The 2 × 64 width-96 calibration saw median
per-update savings of 5.314 ms and a guard cost of 4.158 ms, selecting
resident execution even for one update. At 16 updates, median times were
198.325 ms for direct lowering, 186.282 ms for direct resident execution
and 260.238 ms for the guarded policy. The measured guard cost alone
cannot explain the gap. These trainers use separate pools. Repeat with
rotated trainer assignments, recorded worker CPUs and longer paired windows
before using this price. On ABI 5 at the same dimensions the threshold
was 19, so all held-out windows used lowering. Its 1.015× result at 16
does not show a benefit from reuse.

**Head layout.** On a 16 MiB source the queried 2 MiB head starts at
512-byte intervals. At 64 reads, AVX-512 Y moved from a median 12.748 ms
with those strides to 2.516 ms with the priced copy included. At one
read, direct access took 194 µs, the priced path took 230 µs and a forced
copy took 507 µs. On a 4 MiB source with a 1 MiB head, AVX2 achieved
7.262× at 64 reads. The original stride is the same, but each slice now
contains two adjacent lines and the copy fits well within the reported
2 MiB L2. The experiment combines locality and a change from chunked to
contiguous reads. No cache counter establishes which effect dominates.

**Tiny images.** With 64 tokens and eight heads, the entire 32 KiB
source fits within the reported 48 KiB L1 data cache. Direct AVX2 took
1.55 µs for one read. The priced path took 2.89 µs even though it skipped
the copy. A service that already knows the layout and expects one read
should use its direct reader. The highest ratios below describe repeated
reads of one immutable head, with no inference or training speedup implied.

## Tables

These are medians of five paired ratios. A value below 1 means the
guarded or priced path was slower. Ratios can differ from the quotient
of two median times. Native timing starts after the common preparation
stage. Layout timing includes conversion whenever selected. A dash in
the minimum column means calibration supplied no stable benefit.

### Native execution

Median paired gains against lowering on each step. Shape gives batch × time, width and workers. Thresholds are in updates per guarded window. The Phase 2 column uses the earlier selected route remeasured in this experiment at 16 updates.

| ABI | Shape | Prepare ms | Guard ms | Minimum | 1 | 4 | 16 | vs Phase 2 |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| 5 | 1 × 8 / 32 / 1 | 17.89 | 1.171 | 3 | 0.366× | 1.416× | 2.573× | — |
| 5 | 2 × 16 / 32 / 1 | 18.83 | 1.104 | 3 | 0.445× | 1.368× | 1.881× | 0.862× |
| 5 | 2 × 64 / 32 / 1 | 17.88 | 1.117 | 3 | 0.621× | 1.160× | 1.331× | — |
| 5 | 2 × 64 / 96 / 2 | 36.92 | 3.971 | 19 | 0.675× | 0.889× | 1.015× | 1.015× |
| 5 | 1 × 128 / 32 / 2 | 18.20 | 1.156 | 5 | 0.586× | 0.850× | 1.343× | — |
| 6 | 1 × 8 / 32 / 1 | 9057.34 | 1.132 | 3 | 0.366× | 1.541× | 2.595× | — |
| 6 | 2 × 16 / 32 / 1 | 18.84 | 1.107 | 3 | 0.456× | 1.207× | 1.865× | 0.974× |
| 6 | 2 × 64 / 32 / 1 | 18.47 | 1.180 | 3 | 0.672× | 1.112× | 1.279× | — |
| 6 | 2 × 64 / 96 / 2 | 39.41 | 4.158 | 1 | 0.653× | 0.742× | 0.768× | 0.768× |
| 6 | 1 × 128 / 32 / 2 | 19.70 | 1.164 | 2 | 0.632× | 1.108× | 1.277× | — |

### KV layouts

Median paired gains against direct token-major reads including the cost of converting one head. Each row uses the same ISA throughout. The final column compares the priced policy to forcing a conversion at one read.

| ISA | Tokens × heads × bytes | Extract µs | Minimum | 1 | 4 | 16 | 64 | vs forced at 1 |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| avx512z | 64 × 8 × 64 | 2.05 | — | 0.497× | 0.501× | 0.570× | 0.652× | 0.941× |
| avx512z | 2048 × 8 × 64 | 19.17 | 23 | 0.687× | 0.879× | 0.953× | 1.219× | 3.702× |
| avx512z | 8192 × 4 × 128 | 169.31 | 4 | 0.876× | 1.624× | 3.538× | 5.164× | 1.695× |
| avx512z | 32768 × 8 × 64 | 441.16 | 4 | 0.945× | 1.145× | 2.421× | 3.994× | 2.762× |
| avx512z | 131072 × 8 × 64 | 2531.07 | 6 | 0.909× | 0.944× | 1.923× | 2.440× | 2.947× |
| avx512y | 64 × 8 × 64 | 1.96 | 55 | 0.505× | 0.600× | 0.620× | 1.059× | 0.915× |
| avx512y | 2048 × 8 × 64 | 18.72 | 32 | 0.736× | 0.751× | 0.970× | 1.245× | 3.654× |
| avx512y | 8192 × 4 × 128 | 165.10 | 4 | 0.857× | 1.902× | 4.610× | 5.936× | 1.651× |
| avx512y | 32768 × 8 × 64 | 456.41 | 4 | 0.844× | 1.281× | 3.084× | 5.068× | 2.281× |
| avx512y | 131072 × 8 × 64 | 2003.09 | 4 | 0.943× | 1.079× | 2.062× | 2.563× | 2.698× |
| avx2 | 64 × 8 × 64 | 1.98 | 247 | 0.522× | 0.506× | 0.609× | 0.747× | 0.960× |
| avx2 | 2048 × 8 × 64 | 18.87 | 32 | 0.664× | 0.885× | 0.963× | 1.218× | 3.815× |
| avx2 | 8192 × 4 × 128 | 167.46 | 4 | 0.882× | 1.854× | 3.846× | 7.262× | 1.690× |
| avx2 | 32768 × 8 × 64 | 474.41 | 4 | 1.005× | 1.211× | 2.984× | 4.336× | 2.647× |
| avx2 | 131072 × 8 × 64 | 2070.29 | 4 | 0.973× | 1.088× | 2.107× | 2.569× | 2.797× |
| scalar | 64 × 8 × 64 | 1.78 | 64 | 0.559× | 0.632× | 0.774× | 0.927× | 0.904× |
| scalar | 2048 × 8 × 64 | 19.76 | 12 | 0.787× | 0.927× | 1.042× | 1.241× | 2.321× |
| scalar | 8192 × 4 × 128 | 171.55 | 5 | 0.865× | 0.927× | 1.805× | 2.055× | 1.721× |
| scalar | 32768 × 8 × 64 | 560.65 | 4 | 0.955× | 1.180× | 2.217× | 2.822× | 2.203× |
| scalar | 131072 × 8 × 64 | 2129.18 | 4 | 0.984× | 1.204× | 2.144× | 2.554× | 2.351× |
