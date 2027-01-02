# Supplementary FP and graph experiment

Freeze before evaluation and after the Phase 4 implementation request.
Use seed 101, the existing shared B0 checkpoint, full 256-token windows and
the 24 script prompts plus the first eight rows of each of the three text
splits. Compare at batches one and eight. Report the total number of scored
positions, top-1 changes, absolute errors, mean cross entropy, and group
timings. Repeats do not increase the number of scored positions.

* Execute an independent NumPy float64 forward graph using the same FP32
  weights and causal mask. Use this as a higher-precision numerical
  reference. It is neither exact arithmetic nor a performance competitor.
* Supply BCIR NC-3 with a graph of projection boundaries for QK, V,
  SwiGLU and vocabulary. Price FP32, IEEE FP16, BF16 and power-of-two
  scaled signed 8-bit weight payloads. Keep embedding, RMS scales, output
  and down projections in FP32. Use fractions 0, 1/2048, 1/512, 1/192 and
  1/64 of the local real magnitude envelope. Do not use observed answers
  to choose budgets. Include uniform storage controls on eligible weights.
  Restore FP32 once and execute the same K_BCIR graph and accumulation
  for every image. Count bytes, reconstruction and forward latency separately.
* Cross expanded masked attention with explicit causal SDPA under the
  OpenVINO CPU plugin's FP32 and BF16 hints. Inspect the compiled graph,
  runtime precision and provenance in isolated profiled calls. Compare
  repeated, warmed, owned FP32 output timings separately. BF16 is a
  separate numerical policy, outside the exact FP32 comparison.

No local bound can certify the effect of accumulated errors across layers.
No new global equality rewrite, production dispatch or ABI change.

## Hardware follow-up before the benchmark

Compare the four nonzero NC-3 budgets decoded once into FP32 weights
under both K_BCIR and OpenVINO expanded attention. Include OpenVINO FP16
hints under both attention forms. Check actual runtime precision tags.
Keep this crossover in separate files from the initial graph comparison.

For each script sample four scored positions from the independent FP64
forward, round the common normalized input to FP32 and compare all
31 eligible matrix projections in isolation. Hold shape, data and CPU
mask constant. Use a single worker, warm both APIs, retain setup and
13 execution samples including each API call with borrowed output.
Compare the observed perturbation from changing only the decoded weights
against the local envelope. Additionally price rounding at unit roundoff
2^-24 using gamma_256 on the blocked 256-FMA native computation and
gamma_512 on the FP32 vendor comparison, plus a FP64 reference allowance.
The usual assumptions of round-to-nearest, finite arguments and no
destructive underflow/overflow apply. Evaluate reduced-precision vendor
hints against the same FP32 target only as a compatibility question.
Exceeding this target is not a violation of a BF16 or FP16 guarantee.
Keep separate training diagnostics for rounded gradients, clipping,
optimizer stores, actual dense dot products and scalar FPU alternatives.
