# Matched gradient storage experiment

Use one trajectory per arm at seed 101, the archived 120 batches of
8 × 256 input and target tokens, the Phase 3 GCC dispatch and its AdamW
schedule. This is a numerical experiment. Instrumentation overhead
precludes comparing wall time with the driver timings. The base B0
model trains once per arm. Its final checkpoint is scored on all
24 prompts and the three common held-out panels.

1. Replay the original fused norm, without modifying any gradients.
   Require the historical losses, reported norms and checkpoint bytes.
2. Repeat with unchanged FP32 values and a full sequential FP64 sum of
   squared gradients. Compare this control with the original to detect
   an effect from changing only reduction order.
3. Use that same full sum after projecting the completed data gradient
   to binary16, bfloat16 or signed fixed point with eight fractional
   bits, then widening it to FP32. Keep AdamW arithmetic, moments, master
   weights and all forward and backward operations as in the control.
   Q8.8 is a counterfactual choice of scale, with no claim about the
   original BCIR implementation.

Use nearest-even and gradual underflow. Saturate values outside each
format's finite interval and report those hits separately. Abort on
nonfinite inputs or outputs. Count nonzeros lost, not pre-existing
zeros. Distinguish changes to component values, error norm and clipping.
Verify the actual weight and both moment stores against an independent
evaluation of the native FP64 update from the pre-step state. Count a
lost parameter motion only if the FP64 candidate differs from the old
FP32 weight while the stored FP32 weight equals the old one. This
criterion includes decay and momentum. It cannot count a correction
already lost before the FP64 candidate was formed.

Compare all arms against the scalar-norm FP32 control. Report endpoint
metrics and the first diverging stored weight vector. No validation
labels, trial timing or checkpoints select the conversion rules.

Use a separate positive control on the first batch with a fresh model,
FP32 gradients and an artificially tiny learning rate of 10⁻¹⁰. This
should force storage losses, testing that the diagnostic can see them
even if the registered schedule has none. No subsequent step or held-out
metric uses that model state.

## Repeatability extension

Before seeing the primary results, specify a fresh-process repeat for
the recomputed-norm FP32 arm and the uncorrected Q8.8 arm only. Keep
the host, compiler, masks, seed, input order, learning rates and optimizer
constant. Use separate files. Require full JSON records, stress plate
and checkpoints to compare byte-for-byte. This checks repeatability on
one execution setup. It cannot establish equality across hosts, compiler
flags, worker counts or different floating-point modes.
