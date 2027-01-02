# Intel CPU driver Phase 2 · registered comparisons

Start from BCIR ea28ad9a and Modular AI 4cc98c91. Preserve the Phase 1
artifacts. Keep BCIR data-free. Measure the following independently.

1. Pair the Phase 1 fused plan with the scoped registry and canonical DER
   plan on all 24 profiles. Reuse the workload construction from the
   previous study. Include parse, exact scoring, proof and publication
   inside the same service boundary as before. One initial call plus
   five warm calls per plan in interleaved order. Report wall ratios,
   paired profile bootstrap intervals and tail latency. Check earlier
   regression, corrected transfer and update records independently.
   No cached grant. Veto changed input, revision, expiry or withdrawal.
2. Probe the actual Intel guest. Compare safe paths by operation, tier,
   shape and access pattern. Calibrate on development inputs only. Keep
   portable defaults and reject drift before timing. Compare the v3
   Haswell contract and the #877 native hybrid path independently.
3. Compare WG11 gNorm with first-position handling to unscaled wedge
   for seeds 101, 202 and 303. Start from the normalized variant's
   initialization. Copy every common tensor by name and shape and
   validate equal bytes. Hold FF width, windows, clipping, optimizer
   and rates fixed. Use the original pinned trainer and 8 × 256 shape.
   Repeat the original 120-step cosine schedule exactly, then extend it
   by 120 updates at its floor of 0.00025. Read-only diagnostics on
   steps 12–40 include gradient energy by layer and wedge input RMS.
   Verify the normalized prefix against the original trajectories.
   Record both endpoints, reload final checkpoints, keep all seeds.
4. Compare exact FP32 attention and FFN projections to a scalar-order
   reference, including tail and unusual shapes. Test a nonlinear
   approximation as a separate ablation. Validate through a trained
   model and keep loss, gradient and accuracy differences visible.
   A stand-alone SIMD timing cannot select a new training default.
5. The previous 960 temporal misses are known. Build controlled lessons
   and a separate challenge with unseen identifiers and constructions.
   Report gains on the old observations as regression repair. Measure
   fresh transfer with negative, ambiguous and unsupported controls.
   Do not pool readers as extra items. Do not claim blind human language
   evaluation or independent human authorship for synthetic material.

Treat all follow-up hardware experiments as single-guest observations.
No inference about physical placement or other CPU families. Use only
two compute workers, serialize the local experiments, and never select
from test performance.
