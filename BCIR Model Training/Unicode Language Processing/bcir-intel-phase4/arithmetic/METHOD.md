# Arithmetic replay protocol

## Follow a real update

Run B0 seed 101 on the complete Phase 3 training panel and AdamW schedule.
The clean GCC relink must match the frozen Phase 3 binary. GNU objcopy
renames three wrapper symbols in a scratch object. An observer records one
row, one column and the accumulator input immediately before each selected
operation, then its output after the original function returns. The observer
leaves the original objects and model weights untouched. The instrumented
binary has its own digest. Every loss and clipping norm must match the
original trajectory bitwise. The final saved checkpoint must match as well.

Capture steps 1, 20, 60 and 120. Coordinates follow fixed modular strides in
[capture.c](capture.c), independent of numerical values. Use one cell per
non-vocabulary matrix and six per vocabulary matrix. The resulting 456
dots contain 577,920 FP32 products. A step means the forward and backward
pass before that update. These are samples from one shared training run.
They cannot measure the frequency of rare errors in the entire model.

| Stage | Calls per observed step | Meaning of zero-based call index | Actual Phase 3 path |
| --- | ---: | --- | --- |
| residual | 12 | Layer floor(call/2), alternating output and down projections | Tier 2 AVX-512 |
| dx, dw | 42 each | Layer 5 − floor(call/7), then down, gate, up, output, Q, K, V | Tier 3 AVX-512 |
| vocabulary | 1 | Head logits | Tier 3 AVX-512 |
| vocabulary_dx | 1 | Head activation gradient | Tier 3 AVX-512 |
| vocabulary_dw | 1 | Head weight gradient | Original KERN_20 AVX2 |

The rows of [capture.json](capture.json) specify the stage, call index,
sample index, matrix shape, output coordinate, initial base and observed
result. Each row consumes exactly 2K little-endian FP32 values from the
decompressed [operands.f32.gz](operands.f32.gz), left operand first.
The replay unpacks the historical 16-column strips and reconstructs the
K-block boundaries, including the odd final split. Every output must also
match the four repository tiers (scalar, AVX2, two AVX-512 row heights)
on a one-row problem with the sampled column repeated sixteen times.
This last test checks arithmetic and strip interpretation only.

## Independent reference

For every observed binary32 x, x × 2^149 is an exact integer. Python
integers thus represent each product, the base and every partial sum on a
common grid of 2^-298. The reference sums exactly on this grid. A separate
integer simulation rounds to nearest, ties to even after each operation
specified by the scalar schedules. It checks the blocked FP32 FMA, serial
FMA, separate FP32 multiply and add, FP64 and 80-bit x87 schedules against
the native results, including the final FP32 stores. No host floating-point
sum serves as ground truth.

The 80-bit path uses the 64-bit significand of x86 extended precision.
The replay decodes its ten significant bytes directly, omitting ABI
padding. It checks that the x87 precision and rounding controls and the
MXCSR rounding, denormal and flush settings match the assumptions. Native
exception checks cover invalid, overflow, underflow and divide by zero.
Rounding inexactness is expected and measured explicitly. Disassembly
evidence and the selected OpenVINO runtime operations are in
[measurements.json](measurements.json).

## Test the bounds

Let T = base + Σ aᵢbᵢ and S = |base| + Σ |aᵢbᵢ|. The local condition
number is S/|T| for nonzero T. For p significant bits use u = 2^-p.
BCIR's higham_dot_gamma computes γ(d) = du/(1−du) with exact rational
arithmetic. The common comparison envelope is γ(K+1)S, using p = 24, 53
or 64. The separate multiply and add path starts by adding to zero, an
exact operation after product rounding. A wider accumulator's final
binary32 store has the additional bound u32(|T| + γ(K+1)S).

There is a tighter envelope for the blocked FMA path. For B K blocks,
zero-based block j of length Lⱼ, the longest rounding path through a
product is d = maxⱼ(Lⱼ + B − j). Each block starts an independent FMA
chain, then adds to the running output once. A product from an earlier
block encounters the later block additions only. The check applies γ(d)S
as well. This depends on the actual accumulation order and can change if
a compiler reassociates it.

The audit verifies a lower bound on the common nonzero dyadic grid and an
upper bound on the total absolute magnitude before applying the relative
rounding model. The observed range stays clear of binary32 underflow and
overflow. For cancellation diagnostics, enclose the positive subtotal P
and the magnitude N of the negative subtotal in their separate intervals
v(1 ± γ). BCIR's detect_interval_cancellation tests whether their difference
could contain zero. An overlap signals sensitivity. It does not prove that
rounding erased a value. For OpenVINO, the test reports compliance with
the common envelope on the observed results. Its lowering and internal
reduction depth remain implementation choices.

### Fixed-point controls

* **Q8.8** uses symmetric signed 16-bit codes with grid 2^-8 on both
  operands, the initial base and the final result. Quantize by nearest
  with ties to even. Accumulate full products and the shifted base in
  signed 64 bits, then round once back to the Q8.8 output grid. It is an
  illustrative replacement evaluated on real operands. No integer
  replacement runs inside the original FP32 training trajectory.
* **scaled16** uses the finest fitting power-of-two grid for each operand
  vector, full signed 64-bit products and sum, then an FP64 addition of the
  observed base and one FP32 store. This changes the data representation.
  The timing includes choosing scales and converting the values.

Both paths reject out-of-range conversions. With half-step bounds ea, eb,
the summed product error is at most ea Σ|bᵢ| + eb Σ|aᵢ| + K ea eb, using
quantization_error_bound_real and multiply_error_bound. Add the base and
output half-steps for Q8.8 or bound the two final floating-point roundings
for scaled16. BCIR's signed_dot_accumulator_bits covers the dot. Check
the shifted base separately. All integer prefixes are recomputed without
overflow in Python. Counts of samples exceeding signed 32 bits describe
a narrower hypothetical implementation.

## Timing boundaries

One worker, one stream, prebound inputs and preallocated binary32 outputs.
Group equal K into five panels. OpenVINO executes batched [N,1,K] by
[N,K,1] MatMul and base addition with explicit FP32 inference. The native
API runs one contiguous dot per pair. Its alternative SIMD reductions
split K across 8 or 16 lanes and reduce horizontally. Production KERN_20
instead uses lanes for independent output columns. Timings here cannot
predict GEMM or training throughput.

Two warm-up blocks precede 19 randomized complete blocks. Each observation
executes 16 repetitions. The API comparison includes the calls from Python.
The native inner measurement performs all repetitions behind one ctypes
call. GCC interprocedural optimization is disabled on the dot functions.
The driver calls through a function pointer, exposes every output store
through a compiler memory barrier and checks repeat outputs. For each block,
sum the five panel times and divide by 16 × 456. The summary reports the
median and the second-lowest and second-highest of the 19 block means.
They show repeat variability, without assuming independent training seeds.

## Reproduce

From the pinned BCIR root, use the Phase 4 environment and historical
object directory in [REPRODUCE.md](../REPRODUCE.md). Set A to this
directory, L1 to the historical work directory and TEMP4 to a separate
scratch directory. The full capture requires the original compiler and
host topology. Reproduction replaces the local observation files.

~~~sh
python -B "$A/capture.py" "$L1" "$TEMP4"
taskset -c 0 python -B "$A/experiment.py" "$TEMP4"
python -B -S "$A/check.py"
~~~

Use --smoke on both of the first two commands to test one step in scratch.
The last command independently audits the published observations with the
Python standard library and BCIR. It needs neither the Intel SDK nor a new
training run.
