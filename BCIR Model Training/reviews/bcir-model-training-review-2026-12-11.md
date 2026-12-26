# BCIR Model Training review: latest work and open PRs #237 and #238

Reviewed 2026-12-11 against Mecca-Research/Modular-AI `main` at 11ba217, PR #237 head 138199f and PR #238 head 305ca30. Read only: nothing was posted to GitHub and nothing was pushed.

## Bottom line

- The engineering is getting stronger: exact gradients are now checked on every parameter group, sanitizers run clean, checkpoints are hashed and reloaded, and cold-disk timing is honest. PR #237 is the fix that makes the 600M study trustworthy and should be merged first, because `main` still shows the retracted v1 numbers (for example "100% needle recall at 128K").
- PR #238 is not ready to merge as is. Codex's second review left three findings open, and I reproduced all three in a small C harness. I also found two framing problems that change how its headline numbers read (details below).
- The biggest scientific gap is training length. The "600M shootout" trains each model for 6 steps of 128 tokens (768 tokens per seed). Validation loss ends near 8.5 nats against 9.01 for a uniform guess over the 8,192-token vocabulary, so the models are barely past initialization. These runs test that the code works at scale; they cannot rank architectures. The same applies, less severely, to the 14M proxies (24 steps, 3,072 tokens, one seed) and the 50M precision sweep (36 steps, 4,608 tokens).
- Key/value association, the open question from the October wedge-head reports, is still not shown above chance with confidence. The best multi-key recall results are 16 to 26% against a 10% chance level after 300 steps on 2 seeds, and 33% against a 25% candidate baseline on 12 probes.

## Where the work stands (timeline from the repo)

| Dates | Study folder | What it did |
| --- | --- | --- |
| Oct 17-18 (archived Nov 21) | wedge-pr818, wedge-next, wedge-query-qware, wedge-integrated, gp-global | Native C geometric (Grassmann/Plücker) wedge head vs attention at about 0.5M params. Ordered recall improved; random key/value association stayed near chance. Next step named then: an explicit keyed write/read memory. |
| Nov 4 | BCIR-50M-Study | 10M and 50M ladder in native C; picked a "50.5M wide" candidate. |
| Nov 22-28 | precision-arch, littlebit-sub1bit, mixer-ext-abi6, arch7d-10m, wsp-sim-hybrid, arch7d-upgrades | Precision policies, sub-1-bit weights, mixer zoo (GQA, DeltaNet, GDN-2, MLA, KDA), the Arch7d hybrid (3x GDN-2 + 1x NoPE-MLA), weight-space programming and self-improvement memory. |
| Nov 29-Dec 1 | arch7d-100m-200m-longctx | 100M/200M scaling and long-context recall. RoPE-MLA doubled single-needle retention horizons vs NoPE-MLA; pure GDN-2 held single-needle recall to 4x training length. |
| Dec 2 | bcir-fp-400m-precision | 405M Arch7d precision study: FP16 (F16C) decode 1.30-1.36x faster than BF16 with much tighter KL; 8.5-bit weights cut storage 3.77x. |
| Dec 2-6 | bcir-600m-opt-asn1-pytorch | 600M tokens/second comparison of BCIR-Opt vs BCIR-ASN1 vs PyTorch, plus 3-tier HAM memory. |
| Dec 6-7 | bcir-17papers-600m-to-1b (PR #236 merged, PR #237 open) | 17 recent papers tested as add-ons; v1 had nine defects and was retracted by v2. |
| Dec 8 | bcir-g5-precision-and-geometric-growth (PR #238 open) | Graph-aware precision (G5), numerical contracts N1-N6, geometric growth G1-G4. |

Direction of travel: the project moved from the custom geometric head toward a standard-looking hybrid (gated delta-rule recurrence plus compressed-latent attention), then toward numerics, quantization and serving on a 2-core CPU. The geometric idea returns in #238 as graph topology (Apollonian, expander) for sparse layers and growth.

## PR #237: fix(bcir-17papers) exact reverse-mode AD, checkpoint-loaded serving, real KV and O_DIRECT HAM

What it changes: 30 files (+12,010 / -4,962). Replaces surrogate backward passes for GDN-2 and MLA with exact reverse-mode gradients, checks all 361 parameter groups by finite differences, loads trained Stage 2 checkpoints into Stage 3 instead of fresh random models, serves the full 24-layer model instead of a 2-projection surrogate, packs the compressed KV cache for real, and measures disk reads with O_DIRECT instead of warm page cache. It formally retracts the v1 rankings and the 128K needle claim.

Review state: Codex's three findings on 750a37a (KV byte accounting, LinOSS time step during pruning, MTP snapshot overflow) are marked outdated, and the fixes are visible in 138199f (`linoss_dt[0]` copied outside the channel loop, `BCIR_17P_MAX_MTP_HEADS` bound, packed latent buffers). No human review; no CI checks shown.

Key findings, read carefully:
- Exact gradients changed the conclusion: once GDN-2 and MLA had true gradients, gradient norms fell from 1,600-7,940 to 3-4 and GDN-2 beat pure LinOSS at the 14M proxy (7.647 vs 7.767). That is a good example of why the verification gate matters.
- M2 vs M3 at 600M: paired difference +0.070 ± 0.095 nats over 3 seeds, not significant. The PR says so honestly. At 768 training tokens per seed this comparison says almost nothing about the architectures.
- Serving: full-model FP16 decode at batch 8 is 59.8 tok/s (M2) and 71.3 tok/s (M3), about 4.4-5x faster than the 4-bit HIGGS path on AVX2-only hardware. This is a solid systems result because it does not depend on model quality.
- KV eviction at 2,048 tokens: 6.0 MiB dense latent to 1.24-1.31 MiB with 1.43-1.48x faster attention and under 0.004 nats suffix loss drift. Also solid as a systems result.
- Cold storage: uncached reads are 0.068-0.089 GB/s on this VM, 46-58x slower than warm cache. Correcting this was important.

Concerns:
- Quality numbers on near-untrained models are noise. Several 4-bit modes show negative loss change (quantized better than FP32) on 256 targets; MTP-4 shows 2.00x acceptance on one seed; passkey loss sits at about 9.9 nats, which is no recall. These should be labelled as plumbing checks, not quality results.
- Stage 1 deltas of 0.004-0.02 nats on one seed (for example "MTA edges baseline by 0.0045") are well inside the 0.11-0.14 seed spread seen at 600M.

Recommendation: merge #237 so `main` stops showing retracted numbers, after softening the wording on the quality columns.

## PR #238: BCIR G5 graph-aware precision, N1-N6 numerical contracts, G1-G4 geometric growth

What it adds: a new folder with a 2,090-line C11 engine, five stage scripts, JSON results (15 shards for the 50M sweep), 8 figures and a SHA-256 manifest. 39 files, +28,634 lines. The engine builds cleanly with GCC 13.3 and `-Wall -Wextra -Wpedantic -Werror` (I rebuilt it against the BCIR runtime at 790bca0).

Review state: Codex raised 5 findings on 72e57b0; commit 305ca30 addresses them (Tile-AEDACI cancellation pairs, projected RoPE queries for KV tests, nonzero lateral-edge init, probe compute billed, shard-config validation). Codex's second review of 305ca30 raised new findings that have no follow-up commit. I tested the three visible ones:

| Finding | Status | What I measured |
| --- | --- | --- |
| MXFP4 element rounding breaks ties toward the smaller value instead of round-to-nearest-even | Confirmed | 0.75 to 0.5, 1.75 to 1.5, 3.5 to 3.0 (RNE gives 1, 2, 4). Rare on continuous data, but it is a correctness bug in a quantizer labelled as OCP MX. |
| Shared scale uses `frexpf`, so an exact power-of-two block maximum gets a 2x larger scale | Confirmed | Block with max exactly 6.0: squared error 3.13; same block scaled by 0.999: 1.86. More broadly the rule keeps every block in [max/2, max) and never clips, which differs from the OCP v1.0 rule (floor(log2 amax) minus element emax). Results are for a no-clip variant, not exact OCP MX. |
| Posit(32,2) encoder saturates when the regime fills 31 bits | Confirmed | 2^116 encodes as 2^120 (relative error 15); 2^117 gives error 7. Values used in the study (up to about 1e20) are unaffected. |

Two further issues I found:
1. N2 "BF16_Kahan beats FP32 by 35.8x" is not a like-for-like comparison. The comments say "FP32 Kahan residual", but the compensators (`cq`, `cv` in the ODE, `comp[]` in the PDE) are `double`, and the update arithmetic runs in double. That arm carries 2 bytes of BF16 state plus 8 bytes of FP64 correction per value, more precision and more memory than FP32. The headline should be restated, or the compensator should be stored as FP32 (or BF16) and rerun.
2. G5 real-layer result (23x lower error at +2.3% memory) uses a randomly initialized layer fed with byte embeddings (not trained weights), one 64-token input, and the same input both to measure node sensitivity and to score the chosen policy. It is an in-sample result. A held-out input and a trained layer (for example a 50M Arch7d checkpoint) would make it convincing.

Other results, in context:
- G5 small graphs: topology alone changes BF16 error 8.2x at matched work; signed adjoint sensitivity beats raw degree for choosing where to spend precision (2.7-3.8x). This is the most interesting idea in the PR and it is measured against an exact rational oracle over 32 trials.
- N1 streaming error feedback with anti-windup and N4 Kulisch vs posit: well-built numerical experiments; conclusions match known theory (Kulisch exact and faster than posit+quire on AVX2).
- G2 topology: apollonian_det (34.8 ± 0.8%) and expander (32.0 ± 3.4%) 2-hop recall are statistically tied on 3 seeds; both beat local strided (11.7%, near the 12.5% chance level).
- G3 growth: Net2Net widening slightly beats the Apollonian face split once probe compute is counted. The PR states this honestly.
- N6 50M sweep: all five precision policies are within seed noise after 4,608 tokens. The useful finding is the cost of software stochastic rounding (2.48x slower).

Recommendation: before merging, fix the three quantizer/posit bugs, restate or rerun the N2 Kahan comparison, and add a held-out check to the G5 layer transfer. Then regenerate the affected N3/N4 tables and the manifest.

## Cross-cutting concerns

1. Training budgets are too small for the comparisons being drawn. Most "model A beats model B" claims come from runs of a few hundred to a few thousand tokens. On a 2-vCPU host the realistic path is to pick fewer, smaller comparisons and train them much longer (for example 10M-50M models to 50-200M tokens) rather than many large models for a handful of steps.
2. Single seeds and tiny probe sets. Differences under about 0.1 nats at these budgets are inside seed variance. Recall percentages like 8.3% or 88.9% come from 12-18 probes.
3. Headline language runs ahead of evidence. The READMEs use words like "proven", "decisively" and "slashing" for in-sample or near-noise effects, and PR #236 had to be retracted after nine defects. A short checklist for every study would help: trained or random weights, tokens seen, seeds, held-out or in-sample, and chance level.
4. Automated review is doing real work. Codex caught genuine bugs in both PRs. Waiting for a clean second Codex pass before merging would have caught #238's open items.
5. The key/value write path is still the open research question. GDN-2 and DeltaNet are delta-rule key/value memories, so the stack already has one, but the multi-query recall tests have not been trained long enough to show it works.

## Recommended next steps

1. Merge #237 after relabelling the Stage 2/3 quality columns as plumbing checks, so `main` no longer carries the retracted v1 claims.
2. Fix #238's three confirmed bugs and the N2 Kahan comparison, add a held-out input to the G5 layer test, regenerate, then merge.
3. Run one decisive, long associative-recall experiment: a 10-20M Arch7d (GDN-2 + RoPE-MLA) vs a GQA baseline on multi-query associative recall with 8-16 keys, 3+ seeds, trained for tens of thousands of steps, reporting chance level and confidence intervals. That answers the October question directly.

## GPT Data index

A full map is in `gpt-data-index.md` with per-file metadata in `gpt-data-files.csv` (both in the project's modular-ai folder). In short: 210 ChatGPT transcripts (about 98 MB), captured 2026-09-30 to 2026-10-14, grouped into 11 themes. The research-relevant core is the BDI/Chimera/BCIR systems stack, AI training and token work, frontier-model sessions, the Mathematical Machine custom GPT, and the UTC/CMF theory. Six transcripts are still partial, two pairs are duplicates, and only placeholder API keys appear. The 17-paper study already uses this folder as three of its four training-corpus domains.

## How this was checked

- Cloned the public repo, read all 16 study READMEs, both PR branches and their commit messages, and the PR pages on github.com (the GitHub API is not connected to this project).
- Rebuilt the #238 engine with -Werror and wrote a small C harness that calls its quantizer and posit functions directly.
- Read the training and evaluation settings in the #237 and #238 scripts (step counts, sequence lengths, seeds, evaluation windows).
- Did not rerun the full training stages; on this hardware they take hours.
