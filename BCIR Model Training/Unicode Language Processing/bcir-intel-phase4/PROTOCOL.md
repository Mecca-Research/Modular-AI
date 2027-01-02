# Intel CPU Phase 4 protocol

Freeze before measurement. Parent toolkit b1cc69ca and warehouse 1dd60539.
No production dispatch or throughput threshold in CI.

1. Run matched B0 trajectories in randomized complete blocks by seed
   (101, 202, 303), each at 120 AdamW steps of 8 × 256. Record elapsed
   wall, cgroup throttling and available hardware telemetry. Distinguish
   a virtual CPU, an ISA ceiling and physical hardware. Retain original
   scalar tile checks and the historical training commitment.
2. Calibrate GCC and ICX separately, using development windows only.
   Charge padding, staging, gradient norms and packing inside the step.
   Keep changes opt-in. Require exact gradients and final states for
   K_BCIR. Include negative results and uncertainty from run order.
3. Compare full B0 against Phase 3 and persistent oneDNN and oneMKL
   replacements with the same data, loss, optimizer and initialization.
   Compare all of these and the OpenVINO inference graph at one common
   checkpoint, batching the same 24 prompts and held-out panels at
   1, 2, 4 and 8 sequences of length 256. Record setup, first call,
   warmed samples, held-out quality and deviations. Separate profiling.
   Evaluate the independently trained weights separately. Never count
   OpenVINO inference as training.
4. Check arena sizing and lowering, budget and line objective against
   historical StreamPack, including the wide case.
5. Continue paired normalized WG11 control and stable derivatives to
   step 360 at the Phase 3 tail rate. Replay all three seeds from scratch,
   checking step 240 before scoring step 360. Independently evaluate
   unrelated evidence, ambiguous dates, idioms and prior profiles.
   Keep reviewer and translation limitations explicit.

B0 is a single shared model, with one training workload per backend and
seed. Scripts are evaluation strata. No 24-fold multiplication of training
observations. Do not select implementations or thresholds on test labels.

Before any B0 calibration, add a separate full-parameter adaptation
experiment to measure training on every script. Use the identical frozen
B0 seed 101 weights, a new optimizer, constant LR 0.0001, 5 balanced
shuffled passes over 24 Phase 4 question frames with unfilled slots.
Cycle each encoded frame with its end marker into one 256-token
next-token update per pass, rotating the start by pass. Test on Phase 3
wordings with actual names, plus the original retention panel. This is a
small rehearsal stress test, with repeated tokens and shared vocabulary.
Do not count these synthetic windows as additional independent examples.
Common evaluation uses the historical FP32 engine for all checkpoints.

For the development tuner, test both compact and line-padded panels and
all pressure-feasible unrolls at tiers 2 and 3, plus the Phase 3 GCC mixed
route under the new panel. Use one warm-up plus nine randomized blocks,
requiring at least seven whole-step wins and a 3% median reduction in the
matching compiler class for eligibility. Exercise the fastest eligible
challenger (or fastest trial when none qualify) on held-out trajectories.
Eligibility alone does not promote a production default.
