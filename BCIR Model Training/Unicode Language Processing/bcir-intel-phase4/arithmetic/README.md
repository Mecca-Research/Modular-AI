# What arithmetic did B0 training actually execute?

**The original FP32 path preserved every sampled nonzero result.** A
counterfactual replacement with rounded Q8.8 erased 385 of the same 456
outputs, including all 384 sampled backward dots. Those are different
execution policies. The [optimizer study](../rounding/README.md) tests
what happens when rounding affects the training state itself.

We recorded 577,920 products in six blocks and the vocabulary head at
updates 1, 20, 60 and 120. The instrumented Phase 3 GCC training run
reproduced all 120 losses, all 120 clipping norms and the seed-101
checkpoint SHA-256
`bd3e98ef42238b1e5f6e62bdd84d16eadf1dd774e19a2861229e91b0d2a751d9`.
Each observed result matched an independent integer simulation of the
blocked FP32 FMA rounding schedule and a replay through all four BCIR
tile tiers. No sampled operand or result was nonfinite. This is one
shared training trajectory with selected coordinates. It cannot rule out
a loss elsewhere.

## Local error and cost

These are **extracted contiguous dot pairs** on one Xeon Platinum 8573C
guest logical CPU. All paths include the same observed base and store
FP32. The exact reference uses integers on a 2^-298 grid. A correctly
rounded store means equality with the exact sum rounded once to FP32.
Times are medians across 19 blocks of prebound API calls, in ns per dot.
The native inner column amortizes the Python call across 16 repetitions.

| Arithmetic | Mean absolute error | Max absolute error | Correctly rounded / 456 | API ns | Inner ns |
| --- | ---: | ---: | ---: | ---: | ---: |
| Blocked scalar FMA, training order | 1.13e-8 | 4.12e-7 | 87 | 1,290 | 1,245 |
| Unblocked scalar FMA | 1.15e-8 | 4.12e-7 | 60 | 1,495 | 1,500 |
| Scalar FP32 multiply then add | 9.54e-9 | 3.77e-7 | 65 | 795 | 775 |
| AVX2 horizontal FMA | 5.45e-9 | 3.38e-7 | 120 | 285 | 269 |
| AVX-512 horizontal FMA | 4.91e-9 | 2.60e-7 | 144 | 281 | 256 |
| OpenVINO CPU FP32 | 5.12e-9 | 3.38e-7 | 120 | 647 | — |
| FP64 accumulation | 2.37e-9 | 9.99e-8 | 456 | 832 | 808 |
| x87 extended accumulation | 2.37e-9 | 9.99e-8 | 456 | 1,194 | 1,161 |
| Q8.8 with 64-bit sum | 1.35e-3 | 4.26e-2 | 0 | 1,888 | 1,884 |
| Per-vector scaled signed 16-bit with 64-bit sum | 1.25e-6 | 5.98e-5 | 0 | 5,065 | 4,958 |

OpenVINO 2026.5.1 selected brgemm_avx2_f32 for the batched dot graph
and jit_avx512_f32 for its addition. Horizontal AVX-512 reduced mean
error by about 4% and used 43% of the OpenVINO API time on this panel.
It changes the reduction order. The production matrix kernels use lanes
for independent output columns, preserving order and sharing operands.
The grouped-dot API result does not establish a model speedup or permit
substitution in an exact route.

Disassembly confirmed scalar FMA, separate multiply and add, YMM/ZMM
packed FMA, scalar FP64 and x87 FMULS/FADDP with an FP32 store.
Before storing, FP64 and x87 mean absolute errors were 2.17e-17 and
1.96e-21. That x87 advantage disappeared at the FP32 boundary. An FP64
reference or selective recomputation is the cheaper first candidate
here. Measure it in the model before changing dispatch.

## Which bounds changed the decision?

For all sampled dots the observed FP32 errors fit the common Higham
envelope. The largest fractions were 2.36% for blocked FMA, 0.60% for
OpenVINO and 0.54% for horizontal AVX-512. The common envelope uses
K+1 operations along a rounding path. Applying the actual block structure
reduces that maximum to 453 at K=2,048 and 458 at K=4,096. The latter
shrinks the envelope by 8.95× without changing an instruction.

One dot had a possible zero under the common cancellation diagnostic.
It was the first update's layer-zero key-weight gradient at row 20,
column 132, sample 109. Its condition number was 20,383 against a median
of 9.31. Its exact sum was about −4.23527314e-8. The common error radius
of 1.05e-7 contained zero. The blocked radius of 2.33e-8 excluded zero.
The measured blocked absolute error was 1.39e-11, still 3,922 FP32
representable steps from correct rounding. OpenVINO's absolute error was
1.52e-11. Bounds explain a risk of cancellation and can narrow a fallback
decision. An interval overlap alone cannot establish an actual error.

## Integer range and resolution

Q8.8 loses any magnitude below 1/512 at conversion. It erased 555,505 of
577,882 nonzero products, or 96.13%. Scaling each operand vector separately
reduced the count to 8,402, or 1.45%, with no output lost to zero or sign
reversal. Its largest absolute accumulator prefix was 1,310,017,564,611.
A signed 32-bit implementation would have overflowed in 144 sampled dots.
The symmetric-code contract requires up to 43 signed bits for the full
range. The tested implementation used 64. The extra scan and conversions
were expensive here, and scaling still failed to produce a correctly
rounded FP32 store on this sample.

See the [protocol and replay commands](METHOD.md), [verified numerical
summary](summary.json), [capture metadata](capture.json), [raw operands](operands.f32.gz)
and [per-dot outputs, instruction evidence and timings](measurements.json).
