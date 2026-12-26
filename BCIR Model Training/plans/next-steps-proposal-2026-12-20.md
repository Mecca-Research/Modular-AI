# Next training steps for BCIR #844, #847, #848 and Modular-AI #241, #242

Proposal, 20 December 2026. Nothing here has been run or pushed. Every step is yours to approve, change or drop.

## What changed since the last results

Merged into BCIR main since 19 December:

- **#846** Unicode 17 catalogs, DER character records and text segmentation (UC-1a to UC-8b).
- **#850** UC-8b compiled to freestanding C11 and the hosted C++23 solver, with the handoff frozen for SLM-1 (generation `g-10d1b427d12456d1`).
- **#851** Data foundation extension: a versioned offline source registry, revision-scoped access, 16-defect fault sweep. The joint tracker now marks **SLM-2 as the next build**, then SLM-3, SLM-4 and the "Initial offline RAG" trial.
- **#849** Haswell Xeon report synced to Modular-AI #240.

Open, and read for this proposal:

- **BCIR #852 + Modular-AI #243:** six-arm UC-8b SLM vs optimized study on the 2-core Haswell (OPT-H1, OPT-B1, SLM-V2-NoFeat, SLM-UC-Shuf, SLM-UC, HYBRID-H1-UC), R0 to R2, and a proposed HYBRID-H2-UC.
- **BCIR #853 + Modular-AI #244:** paired B1 / B1 + UC-8b / shuffled SLM-1 template on an EPYC guest, 3 seeds, frozen protocol, 18 checkpoints, plus a cross-study note against #243.

I took the "852, 852" in your message as #852 and #853, since #853 is the BCIR side of #244. Still open and not merged: #838 (parser and serialization, IF-9/IF-10), and all five PRs this proposal covers (#844, #847, #848, #241, #242).

## How the new studies line up with ours

| Question | #844 R0 on AMX (ours) | #243 / #852 on Haswell | #244 / #853 on EPYC | What it means |
|---|---|---|---|---|
| Do 3:1 delta-rule hybrids learn exact recall at about 1M parameters? | No. R1, R2, H1, H2, H3 all 0.4 to 1.6% kv1 | No. OPT-H1 6.2%, HYBRID-H1-UC 6.5% | not tested | All three engines agree. Recall at this size needs more attention layers or an outside lookup. |
| How well does attention recall? | B0 51.7%, B1 22.7% kv1 (T256, 5M tokens) | OPT-B1 kv_single 100%, mean 61.8% (T48, vocab 256, 260 steps) | not tested | **Not comparable.** The tasks differ in context length, vocabulary and training length. Only the direction can be compared. |
| Does gated GQA with QK-norm (B1) help or hurt recall? | Hurts: 22.7% vs 51.7% for plain GQA | No B0 arm; B1 strong | not tested | Open. Haswell #240 also had B0 slightly ahead (0.503 vs 0.475 composite), but the AMX gap is much wider. |
| Do UC-8b features help? | not tested | Yes. SLM-UC beats its shuffled control on all 5 splits (−0.048 to −0.172 BPB) | Small but consistent: −0.019 BPB vs shuffled; top-1 accuracy screen **failed** | Real effect, smaller once the control is clean. #243's shuffle also switched off fallback and auxiliary labels, which #244 points out. |
| Is the hybrid the fast trainer? | **No on AMX.** R0: B0 82k, H1 20k tok/s; at 34M GQA 5,290 vs hybrid 2,850 tok/s | Yes on Haswell: HYBRID-H1-UC fastest raw-byte trainer | n/a | Haswell speed rankings do not carry to AMX. On AMX the hybrid's case rests on its 7.6x smaller 4K state, not speed. |
| Can structured lookup stand in for recall? | #848: structured retrieval 97% unseen two-hop; learned memory no gain | Proposes database lookup for SLM-2 to SLM-5 | Recommends SLM-2 next with B1 as control | #848's struct arm is already the model side of the "Initial offline RAG" row (changed facts with fixed weights, abstain without evidence). |

Five conflicts or gaps to keep in view:

1. **Recall scales differ.** Without one shared recall suite, nobody can rank the three engines' attention arms against each other.
2. **B1's recall on AMX is much lower than B0's.** It could be the learning rate (both picked 5e-4), the output gate or QK-norm. Until that's explained, B1 is a risky SLM-2 control on AMX, though it is the right one on EPYC and Haswell.
3. **#852 says build HYBRID-H2-UC next; #244 says keep B1 as the SLM-2 control.** Both can hold: B1 as the control, a 2:1 or 1:1 hybrid as the low-state candidate, once a ratio is found that recalls.
4. **#848's struct arm has no legality mask.** It reads every record. SLM-2 requires the registry's row mask and refusals before any read, so #848 can't yet count as SLM-2 to SLM-5 evidence.
5. **#847's README is out of date.** It says #846 is in progress with "UC-2a next" and that no SLM slice has landed. Main's README says the same.

## Proposed next steps, by PR

Compute estimates come from measured rates (AMX R0 tok/s, Stage 0 tok/s, #848 tok/s). They are estimates, not timed runs.

### BCIR #844: MIXER-EXT on AMX (bake-off)

**Before any run, your two decisions** (already drafted in "Finish the mixer and ablation tests"): restate Stage 0's loss limit as "within the dense trainer's own BF16 vs FP32 gap on the day" with the FP64 guard off, and set R0's keep rule against the best arm of the day instead of 99% kv1.

1. **R0b: attention-ratio sweep.** This is #852's experiment H2-A, run on AMX with our frozen recall sets.
   - **Arms:** B0 control, H2 at 3:1 (exists), H2 at 1:1 (L4, two gated-GQA layers), H2 at 2:1 (L6), and H1 at 1:1 with two MLA layers. Match non-embedding parameters within 2%.
   - **Run:** 3 seeds, T256, 5M tokens, same `.rcl` evals, LR 5e-4 and 1e-3 on seed 101 first.
   - **Gate:** keep a hybrid if kv1 is at least 0.9x B0's and MQAR-16 is within 5 points, then record tok/s and 4K state.
   - **Cost:** about 25 runs at 1 to 4 minutes each, roughly 1.5 to 2 hours.
2. **B1 recall diagnostic.** Five seed-101 runs, about 10 minutes in total:
   - B1 at LR 2.5e-4, 1e-3 and 2e-3
   - B1 with the output gate off
   - B1 with QK-norm off

   This settles whether B1 or B0 is the AMX attention control.
3. **Stage 0 rerun on real data.** Run 1,000 steps once #241's no-Wikipedia mix exists (below). R1 needs it, and R0 doesn't.
4. **R1-lite, in place of R1 to R3 for now.**
   - **Sweep:** 20M tokens, seed 101, LR 0.5x/1x/2x, on four arms: B0 or B1 (whichever step 2 picks), the best hybrid from R0b, B1 + UC-8b fixed rows, and B1 + shuffled rows. The UC pair ports #853's protocol unchanged, which also gives a third-host replication of #244.
   - **Seeds:** then 3 seeds at the chosen LR for the top three.
   - **Reporting:** BPB on raw bytes, equal-exposure and equal-time results, 4K state, and B=1 decode.
   - **Cost:** about 10 to 12 runs at 30 to 50 minutes each, roughly 6 to 9 hours.
5. **Hold R2 (34M) and R3 (98M)** until R1-lite has a winner. Build the missing arms only if R0b shows any delta-rule arm can recall. W1 DeltaProduct goes first, since it was competitive on Haswell R1 (2.717 BPB) with a 210 KiB state.

**Host:** a Claude Code or Claude Duet host with AMX, surveyed first. Gemini's Haswell and Codex's EPYC can't run the AMX path.

**What would change this plan:**

- **1:1 still at chance:** if the 1:1 hybrid is still at chance in R0b, recall isn't fixed by attention density at this size. Leave recall to #848's lookup, and compare hybrids only on language modeling and state.
- **B1's gate or QK-norm is the cause:** B0 becomes the AMX control, and #847 should say so.

### BCIR #847: README status

This one involves no training. Two refreshes:

1. **Now:**
   - Mark #846, #850 and #851 merged.
   - Describe UC-8b native and the source registry, with SLM-2 as next.
   - Add rows for #852/#243 and #853/#244.
   - Fix "no SLM slice has landed" to name the two SLM-1 studies.
   - Add the cross-engine recall table above, with its not-comparable warning.
   - Reorder "Next": 844 limits, R0b, SLM-2 on the registry, 848 as the offline RAG model test.
2. **After R0b and #848's next round:** pin the new results commits, as before.

### BCIR #848 (code and report) with Modular-AI #242 (data and records)

1. **Seeds for shuffled-record training.** Only seed 101 ran. Add 202 and 303 (2 runs, about 30 minutes each).
2. **A relation-matched answer readout.** This is the report's "what to run next" item 2. One-hop born_in and lives_in sit near a coin flip with two city records.
   - **Change:** supervise which record holds the answer, given the predicted relation.
   - **Run:** 3 seeds.
   - **Gate:** one-hop at least 90% in order and shuffled, with unseen-path two-hop holding at 80% or more.
3. **Lookup controls** from SLM_ROADMAP §7.2(3) and #244's cross-study note.
   - **Arms:** no lookup, real lookup and shuffled lookup (records from the wrong entity), on the same candidate set.
   - **Scoring:** score retrieval recall apart from answer accuracy. 3 seeds.
4. **Bind the fact store to the #851 registry.** Each record gets a revision, a purpose and a revocable source. Add fixtures for:
   - a revoked source
   - a stale revision
   - an out-of-bounds request
   - a cheap but illegal request

   **Gate:** a refused request reads zero bytes. Abstain stays at 100% with no eligible evidence, and changed-fact accuracy is reported with weights fixed. That makes #848 the model-side test of the tracker's "Initial offline RAG" row. Wire it to `LookupRequest` once SLM-2 lands.
5. **Unicode entity names.** Add a split whose entity names carry diacritics or Cyrillic/Greek lookalikes, using UC-8b's UCA level-1 key and UTS #39 skeleton for the join.
   - **Gate:** a lookalike name is refused or flagged, never silently joined. A diacritic variant is joined only where the policy allows.
6. **Defer the 20-40M-token continuity run.** All three engines now say recall at this size depends on architecture, so #844's R0b covers it.

**#242's part:**

- deterministic generators and a sha256 manifest for the new fixtures (registry-bound rows, revoked and stale sources, shuffled lookup, Unicode names)
- the two added shuffled-record seeds
- results folders in the same layout as `followup-2026-12-20`

**Host:** CPU PyTorch, so any host works. Codex's EPYC can run these alongside the AMX work. Each run takes about 25 to 30 minutes at the measured 4,500 to 5,400 tok/s, and steps 1 to 3 come to roughly 5 hours.

### Modular-AI #241: bake-off data

1. **A no-Wikipedia R1 mix.** Use the curated set (96.6 MB) plus GPT Data general documents, split by document before windowing, following #243's discipline. Freeze a dev set and a locked test. This unblocks the Stage 0 rerun and R1-lite without Hugging Face. Keep the Wikipedia stage as an option for a host that can reach it.
2. **A second tokenizer track.** Add `uc8b_scalar_bpe_v2` pinned to generation `g-10d1b427d12456d1`, with per-token feature rows, beside BPE-8192. Fit both on train only, and compare on raw-byte BPB.
3. **Unicode eval splits.** Add `val_unicode_rich`, `val_diacritic` and `val_homoglyph`, certified by UC-8b's UCA and UTS #39 functions as in #243.
4. **One shared recall suite.** Keep our T256 to T4096 sets, and add a short-context set (T48, vocab 256) built like #243's. All three engines can then score the same items, with one manifest.
5. **One results schema.** Use a `protocol.json` like #853's: frozen decision rule, equal exposure and equal time, per-seed records.

**Host:** any. The data build is cheap, about an hour without the Wikipedia download.

## Suggested order

1. Your decisions on #844's two limits. This needs no compute.
2. #844 R0b and the B1 diagnostic, about 2 hours on AMX. In parallel, #848 steps 1 to 3 on another host, about 5 hours.
3. #241 steps 1 to 4, about 1 hour.
4. #844 Stage 0 rerun and R1-lite, about 6 to 9 hours on AMX.
5. #848 steps 4 and 5, once SLM-2's `LookupRequest` lands. The registry part can start now.
6. #847's README at each merge.

## Not covered here

- **COER lab run:** the learned cost model from your "Interface Serialization Model Training" mail isn't in these five PRs. It can start from #838 once that merges.
- **HYBRID-H2-UC (#852):** its WY checkpointing and AVX2 decode kernel belong to the Haswell engine in #243, not to these PRs.
