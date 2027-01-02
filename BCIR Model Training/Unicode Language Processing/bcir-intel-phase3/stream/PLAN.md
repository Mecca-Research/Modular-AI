# Intel Phase 3 StreamPack and KV protocol

Compare two dimensions independently on the current Linux Intel guest.
Preserve the Phase 2 measured host profile only on a matching fingerprint.
Use deterministic synthetic inputs and separate timing from validation.

* Use the native FP32 contracts of BCIR main and the isolated #877 ABI 6
  merge. Test dense and mixed MPK/wedge models at lengths 8, 16, 64 and
  128. Retain the #877 optimizer groups. Compare C lowering each step,
  direct resident execution, and the guarded Phase 3 choice. Keep the
  previous shapes at 2 × 16 and 2 × 64, and use the Phase 2 worker count
  for those comparisons. Use identical weights and token streams within
  each case. Check loss, gradient norm, weights, gradients and AdamW state.
  Separate setup from update measurements. Include a fresh resource
  generation below unchanged header maxima among invalidation cases.
* Use the #860 read and chunkread code at identical useful bytes, including
  four ISA candidates as admitted. Convert only the queried head of an
  immutable token-major KV snapshot. Include extraction in end-to-end
  timing. Require equality on exact integer-valued FP32 sums and the
  complete bytes in original logical order. Keep KV and training times
  distinct. A scan does not measure attention, append, or a cache counter.
* Collect nine development rounds, then freeze each decision. Require
  Phase 2's stable-gain rule. Use the lower quartile of paired savings
  and the median one-off cost, rounding the minimum reuse count strictly
  upward. Compare on five new rounds with interleaved order. Report
  regressions. Never select from held-out results or promote automatically.
* Exercise all four canonical StreamPack versions with independent
  codec fixtures. Use the unchanged native pack and plan for execution.
  An application schema revision is a separate invalidation dimension.
  Leave the wire ABI, C legality checks and model math unchanged.
