# Intel driver Phase 3 protocol

Use BCIR ba45d120 and Modular AI 7c918bd7 as the merged references.
Keep historical artifacts pinned. Freeze these comparisons before training.

* For WG11 run normalized and unscaled variants at seeds 101, 202 and 303,
  both with the original trainer and with tied-input cancellation before
  the layer-zero reverse wedge scan. Pair all 240 windows, learning rates,
  initialization, optimizer, clipping, worker placement and evaluation.
  Use the original binary for controls. Validate all losses, gradient norms,
  scores and final states against Phase 2. Require exact agreement through
  the first shared prefix's forward loss. Report negative results. No
  selection or retuning on held-out panels. Retain the 120-step endpoint.
* For an independent Intel run, gate on actual host features and affinity.
  Measure the two original Q15 shapes and placement matrix on hosted CI.
  Distinguish guest identity, compiler target and physical Haswell evidence.
* Profile B0 forward, backward dX/dW, vocabulary, optimizer and prepacking.
  Retain a separate exact reference. Validate optimized paths on generated
  data before timing them. Compare Intel and GNU compilers and library
  backends at matched shapes in FP32. Separate isolated and model timings.
* Test StreamPack program reuse with lengths and invalidations, and price
  table layout conversion against actual reuse. Do not change the ABI.
* Compare the 24 historical profiles, predictions, evidence, retention,
  unsupported answers and times against Phase 2. Score independently
  authored comprehension separately from the controlled temporal lessons.
  Neither is a measure of a person's educational level.

Record host limits, placement, raw samples, checkpoints and skips.
Earlier training and simulation results are references, never replications.
