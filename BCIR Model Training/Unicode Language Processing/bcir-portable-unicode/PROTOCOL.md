# Portable Unicode trial protocol

Freeze this protocol before timing. Use the Hangul archive and earlier
frozen reader identified in `run.py`. Do not train, change thresholds,
widen the primary top three, select a CPU backend or tune on the answers.

## Required comparisons

1. Open the cumulative catalog with the BCIR generation verifier. Recover
   each repertoire from its archived scalar alphabet, then rebind the row
   digest, canonical prefix, tokenizer and generation. Recompute the
   signed Q8 projection and Q15 top ten against each archived profile.
2. Test all 162 source captures per profile. Compare the byte-merge
   reference with direct scalar IDs. Require identical out-of-inventory
   refusals, source bytes, provenance, NFC with LF endings, cuts and IDs.
   Include malformed UTF-8, boundaries across chunk splits and all 11,172
   modern syllables in three representations. The 110-document B1 split is
   frozen as a manifest control. Its documents do not enter the timing pool.
3. For each generation replay the 16 Korean questions and the 16 from
   the profile's named panel. Hangul serves both roles and runs once.
   Evaluate two content revisions and four request modes per question.
   Require identical plans, prices, rankings, scores, proofs, answers,
   abstentions and byte citations. Use the original inputs, weights,
   captures, user and clock. Keep the proposal and verification scores
   separate. The transfer questions include characters outside earlier
   profiles. That retrieval path uses the original Unicode key service
   and does not indicate that those earlier tokenizers admit the bytes.
4. Compare each 64-request batch and its cached repeat against the solo
   receipts and ground each hit independently. Recompute expected scan
   savings from the measured trace and component prices. Reuse the prior
   cache against the new epoch and require zero cross-epoch hits. Compare
   ungranted, stale and revoked requests against the original denials.
   Check Malayalam, Sinhala and Hangul lexical ties separately at depth
   four. Keep the district relation challenge and positive controls.
5. Every discrete difference, wrong release, missing case or new access
   is a failure. Require exact stored FP32 reader scores on the reference
   environment. The earlier district diagnostic stores six decimals, so
   its tolerance is 0.000001 absolute with exact decisions. Keep integer
   projection codes and all top-k tie breaks exact. A host with different
   scores needs a distinct evaluation before pooling timings.

## Timings

Run one worker with one Torch thread and fixed inputs. Run two passes
with the opposite profile traversal and swapped reference and portable
order. Alternate order by case, profile and revision. Compare total
paired service time, individual request ratios and nearest-rank latency
percentiles. A repeat checks variation on the same examples. It adds
no independent questions. Summarize common Korean, own-language and
nonduplicated workloads separately. Keep all timings, including slower
cases. Report the direction of both passes before drawing conclusions.

- First call starts with a new reader and source registry per mode,
  after building the immutable catalog, model and publication. The OS
  cache is uncontrolled. This measures application initialization on
  the first request. Report catalog open and binding separately.
- Warm calls use the two resident endpoints. Time key construction,
  lookup under an epoch lease, proposal and support selection, replay,
  citation checking and final live validation. Exclude fixture preparation,
  comparison to the archive and writing CSV. Receipt and model inputs
  must match before accepting a paired observation.
- A separate fresh hybrid request measures peak and retained Python
  allocations with tracing. Whole-process high-water RSS includes the
  framework, references and evidence buffers. These have different scopes.
- Token times cover byte input through normalized, validated IDs for
  accepted captures. Rejections are checked separately. Tokenization
  and retrieval are different workloads. Do not multiply their speedups.
- Exclude any native-kernel timings from the portable comparison. Existing
  native conformance tests remain independent regressions. This experiment
  makes no claim of host-independent latency, reading age or new fluency.
