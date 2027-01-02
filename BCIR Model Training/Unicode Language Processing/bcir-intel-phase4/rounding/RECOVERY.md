# Which gradients can we retain?

The [follow-up protocol](RECOVERY_PROTOCOL.md) adds two interventions to
the [primary storage experiment](README.md). Keep the same FP32 master
weights, AdamW equations, clipping and model. Use the two interventions
separately. Neither participates in driver dispatch.

## Results

Each arm has one seed and the same 120 updates. Losses are next-token
cross-entropies in nats. The percentages below count only gradients
that were nonzero immediately before conversion.

| Arm | Zeroed | Clipped steps | BCIR CE | BCIR top-1 | GPT CE | GPT top-1 | Script top-1 / 3,038 |
|---|---:|---:|---:|---:|---:|---:|---:|
| FP32, full norm | 0 | 15 | 6.99790 | 3.204% | 6.84454 | 3.769% | 3 |
| Binary16 | 1.2601% | 14 | 7.04241 | 2.460% | 6.87856 | 3.482% | 4 |
| Scaled binary16 | 0.0054% | 14 | 7.02302 | 3.046% | 6.86352 | 3.720% | 2 |
| Q8.8 | 99.2469% | 26 | 7.50147 | 1.154% | 7.46992 | 1.535% | 0 |
| Q8.8 with feedback | 98.2224% | 78 | 7.41676 | 1.154% | 7.37053 | 1.538% | 0 |

Scaled binary16 recovered much of the lost BCIR and GPT accuracy.
Both top-1 scores remained below FP32. On the short script probe it
lost two correct predictions against plain binary16, and cross-entropy
rose from 10.08332 to 10.13549. There is insufficient evidence to
adopt a narrower format by default. The next test should retain FP32
accumulation, vary scale by tensor and compare end-to-end conversion
costs over multiple matched seeds.

## Scaling around the binary16 store

[scaled_fp16.json](scaled_fp16.json) multiplies each completed FP32
gradient by 1,024 before the binary16 store and multiplies the widened
result by 1/1,024. This changes the quantization grid near zero. The
minimum nonzero magnitude drops from 2⁻²⁴ to 2⁻³⁴. Values exactly halfway
to the first positive or negative level round to zero. The largest
representable input also drops, from 65,504 to 63.96875. An input outside
that interval fails the experiment. There is no saturation or scale
selection using held-out scores.

The power-of-two shift preserves the significand on the way into the
converter. Where both versions are normal, the spacing relative to the
value is unchanged. The method cannot recover a term that disappeared
inside the backward pass. This experiment scales at storage time, after
gradient accumulation.

This run reached a peak gradient magnitude of 0.1289921. None exceeded
the supported range. On those exact inputs, unscaled binary16 would
have zeroed 8,553,152 nonzeros. Scaling recovered 8,516,814 (99.575%)
and left 36,338 losses. Across complete trajectories, pooled relative
L2 error changed only from 0.02087% to 0.02075%. The large reduction in
zero counts concerns tiny values, which contribute little to that norm.

## Error feedback around the fixed-point store

[q8_8_ef.json](q8_8_ef.json) maintains a signed FP32 remainder for every
parameter. Given incoming gradient `g` and previous remainder `r`,
form `u = FP32(g + r)`. Send `q = roundEven(256 u) / 256` to the
optimizer, then keep `FP32(u − q)` for the next step. Each projection
requires `−128 ≤ u ≤ 127.99609375`. The remainder has magnitude at most
1/512. With 6,450,432 parameters, the persistent state costs 25,801,728
bytes (24.61 MiB). It would also have to accompany the optimizer state
to resume training. The archived inference checkpoints hold weights and
do not provide resumable training.

Small inputs can now cross a threshold after several steps. Their
effects can also cancel before crossing. The running difference between
the unprojected and projected sums equals the residual in exact arithmetic.
The reported `max_imbalance` measures the largest discrepancy from that
identity after FP32 rounding of the feedback calculation, using FP64
running sums. This identity precedes clipping and AdamW. A delayed
contribution can have a different sign, clipping factor, momentum
history or learning rate when it finally reaches the optimizer.

On the same raw gradient history, feedback recovered 8,363,623 nonzero
inputs that would have rounded to zero and deferred 780,149 that otherwise
would have survived. The cumulative pre-clipping error norm fell from
9.02985 to 2.21200, a 75.50% drop. Maximum coordinate imbalance from
the residual identity was 9.55 × 10⁻⁹. However, the relative L2 error
over all individual projections reached 90.54%, compared with 25.35%
on the plain Q8.8 trajectory. The individual steps and their clipping
are important to the optimizer. Preserving the sum alone cannot recover
their original influence on AdamW. BCIR cross-entropy improved but the
top-1 score remained unchanged at the reported precision.

## Measurements and limits

[recovery.csv](recovery.csv) compares complete runs. Each intervention
also includes a local counterfactual on its own raw gradients. At each
step `plain_zeroed` counts losses without scaling or feedback on those
values. `recovered` counts nonzeros dropped by that independent projection
and preserved by the intervention. `deferred` counts the reverse.
`cumulative_error` and `plain_cumulative_error` are Euclidean norms of the
per-coordinate accumulated pre-clipping differences. The latter always
uses the intervention's own gradient sequence. Trajectories can diverge
even after one different update.

[rescue.py](rescue.py) reuses the native optimizer observer. The
[AVX2 conversion](rescue.c) handles eight FP32 inputs per iteration and
checks the conversion interval on every vector. The FP16 path uses F16C.
The fixed-point path rounds to integers, packs to signed 16-bit lanes,
widens and rescales. A separate scalar conversion checks all values and
every residual. The live optimizer's norm and every weight and moment
store receive the same checks as the primary arms. Only the persistent
feedback state is required by the algorithm. Snapshot, replay and
instrumentation buffers are separate experimental costs.

[conversion.json](conversion.json) records out-of-place round trips on
the first full gradient vector. Each timed call includes the foreign
function crossing and range checks. The same AVX2 loop serves both
binary16 cases, with unit scale as the baseline. Each fixed-point case
uses the same packing instructions. A separate NumPy calculation checks
all outputs and feedback after each call. [cost.json](cost.json) reports
the median paired duration ratio, with values above one indicating a
slower conversion. The single-threaded loop reads and writes FP32
buffers. It does not measure compressed gradient transport, net RAM
savings or full-model throughput. Live memory traffic depends on cache
behavior.

### Conversion timing

| Paired experiment | Original median | Modified median | Median paired ratio | 95% paired interval |
|---|---:|---:|---:|---:|
| Binary16 scaling | 2.884 ms | 3.535 ms | 1.127× | 1.016–1.262× |
| Q8.8 residual | 3.239 ms | 5.021 ms | 1.581× | 1.375–1.753× |

The median of per-pair ratios can differ from the ratio of the two
marginal medians. Each call touches 6,450,432 values on logical CPU 0.
Feedback also reads and writes a full FP32 residual vector. An integrated
kernel would need to demonstrate enough saved bandwidth or compute
elsewhere to justify these costs.

## Verification

From the BCIR root use the [primary environment](README.md#replay).
The first command audits the published records. The following commands
rebuild them in a disposable checkout with all five primary records in
place. Use `--smoke` on the experiment for two training steps without
writing results.

~~~sh
python -B -S "$F/rounding/check_rescue.py"
python -B "$F/rounding/rescue.py" "$L" "$M" "$WORK/rounding"
python -B -S "$F/rounding/check_rescue.py" --write
~~~
