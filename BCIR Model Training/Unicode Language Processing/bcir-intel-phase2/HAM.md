# Intel HAM, GEM+ and native StreamPack measurements

## Provenance

[BCIR #860](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/860)
separated dependent loads, streaming, gather and KV access. This study relinks its
unmodified kernel objects. The new driver measures the current guest independently.
The public [Intel Memory Latency Checker overview](https://www.intel.com/content/www/us/en/developer/articles/tool/intelr-memory-latency-checker.html)
describes separate bandwidth, random-access latency and loaded latency measurements.
The first two motivate our tests. We do not run Intel MLC or a loaded-latency sweep.
The [Linux cache ABI](https://github.com/torvalds/linux/blob/master/Documentation/ABI/testing/sysfs-devices-system-cpu)
and [cgroup v2 CPU controller](https://docs.kernel.org/admin-guide/cgroup-v2.html#cpu)
describe the reported topology and CPU limit.

[BCIR #877](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/877)
merged into `claude/mpk-mixer-pilot`. Its native ABI 6 and MPK/wedge runtime are absent
from the Phase 2 mainline baseline. The comparison uses the
[actual merge](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/tree/f1837a8f8a42dadd560ef1e6811d1b38b1808ea4)
in its own process. The main run uses the mainline ABI 5 trainer. Both call
their own K_BCIR planner, GEM hydration, StreamPack and ExecutionPlanV1 codecs,
C lowering and native step runner. The Phase 2 driver imports the installed
branch's native interface and keeps the two layouts separate.

## Reproduce

From the BCIR Phase 2 tree on Linux with Python 3.12, GCC 13+ and taskset, set
`STUDY` to this study directory in a disposable Modular AI checkout. Allow at least
768 MiB available RAM for the single-thread memory probe. Run the native trainers
serially with at most two compute workers active. The commands below write new
measurements in the study directory. To audit the saved release without writing,
run only the last command from BCIR. No historical checkout is needed for that audit.

~~~sh
work=$(mktemp -d)
branch="$work/877"
git init -q "$branch"
git -C "$branch" remote add origin https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation.git
pin=f1837a8f8a42dadd560ef1e6811d1b38b1808ea4
git -C "$branch" fetch --no-tags --depth=1 --filter=blob:none origin "$pin"
git -C "$branch" sparse-checkout set bcir runtime
git -C "$branch" checkout --detach "$pin"
python -B "$STUDY/ham_bench.py" "$branch" "$work/results"
python -B "$STUDY/ham_check.py"
~~~

## What the samples price

The harness pins one process to the first allowed CPU and retains #860's CPUID
and XCR0 gates. It compares scalar, AVX2, 256-bit EVEX and 512-bit EVEX for each
eligible cell. A fixed set of eight working sets spans 32 KiB to 512 MiB.
The pointer chase uses the original randomized single cycle
and advances through calls. The OS receives huge-page advice with no guarantee.
Exact, bounded integer-valued reductions and write checks precede timing.
Six rotating rounds contain medians and ranges of three samples per cell.
The CSV unit is picoseconds per FP32 element or per dependent load. An FP32
stream converts to decimal GB/s as 4,000 divided by picoseconds per element.
A gather counts useful elements and excludes the index stream.

For KV, each test reads one of eight heads. Its contiguous bytes equal one
eighth of the total footprint. The strided alternatives consume an equal
payload in 64-byte slices or 1 KiB chunks. The layout advice covers new
read-mostly single-head streams only. Converting existing KV, updating every
head and appending tokens each need their own cost model.

The driver requires the host, affinity, L2 sharing, cache geometry and CPU
quota to match. Each candidate needs a median paired gain of at least 5% and
wins in at least three quarters of the paired samples. It takes the lowest
median time among eligible candidates and the control. An ISA timing prices a
memory access. Native legality always comes from that runtime's own capability
checks. K_BCIR receives relative Q8 bandwidth and latency costs from 32 KiB,
1 MiB and 16 MiB, each normalized by a 512 MiB reference. A guest reporting
a 256 KiB L2 uses a fresh 128 KiB probe in place of 1 MiB. A synthetic
topology test exercises this rule and refuses missing observations. Physical
Haswell timings remain unmeasured here. The absolute cycle
constants stay seeded. The gather penalty uses gathered versus streamed time
per element at 512 MiB. Capacities are guest reports. The probes do not identify
a physical ownership boundary, a reserved slice of LLC or a guaranteed hit rate.

## Native plans and training parity

Each trainer uses the FP32 v1 contract, seed 1729 and deterministic synthetic
next-token inputs. The smaller shape matches #877's three-layer fixture and
the larger uses six layers with width 96 and the MWMG order on the hybrid branch.
The optimizer applies #877's parameter roles and half-rate layer matrices on
that branch. Main uses its native single-group update. Compare execution routes
within a shape and ABI. These short runs measure execution and exactness.
The [original #877 report](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/f1837a8f8a42dadd560ef1e6811d1b38b1808ea4/docs/research/BCIR_NATIVE_HYBRID_2026-12-27.md)
remains the reference for its 8.6M-parameter language benchmark.

A 1 MiB logical RAM budget holds the serialized pack, plan and the native
program. The driver hashes the three payloads and verifies their dependency
order through the HAM planner. A zero-byte logical transfer means they already
share one home bank. It says nothing about cache fills or physical traffic.
The budget excludes Python objects, native weights, workspace and training
state. K_BCIR's own placed words and the C lowering must agree in every field.

The control runs one worker and lowers the pack every step. The other three
routes cross one or two workers with per-step lowering or reuse of the
verified program. Native program validation stays active on every call.
Each route owns a separate identical initial state. The four calls run in
rotating order. All callers must produce identical weights, gradients, AdamW
moments and powers, loss, gradient norm and step after every update. The
timing includes the Python runner and native training call. State hashing,
startup, compilation, planner work and input generation are outside the timer.
Startup is recorded separately. The first update checks parity, eight updates
select the route and twelve new updates measure it. The 17, 29 and 41 random
seeds belong to these three successive stages. Report the median of the
twelve paired control-to-selected time ratios. The control remains available
when no candidate qualifies, the operation changes or host calibration expires.
