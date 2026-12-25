# Size ladder for BCIR architectures: plan (2026-12-24)

Plan only. Nothing here was trained; the only runs were speed probes of a few steps on random tokens.
Every figure is marked **M** (measured on this host today) or **E** (estimate, with its basis).
Probe scripts, raw probe output and the budget script: `modular-ai/size-ladder-2026-12-24/`.

## The question

Do geometric layers (the October Grassmann/Plücker wedge head) close their gap to plain attention (B0)
as models grow, while keyed-memory layers (MPK's Kalman slots) help most at small size?

If the size threshold is real, the wedge arm's gap to B0 shrinks or flips as parameters grow, first on
ordered and long-context recall and then on language-model BPB. If the gap stays flat, the October result
was a property of the layer, not of the size.

## What this host is (M)

- 4 vCPU Intel Xeon @ 2.30 GHz (the VM reports model 167), AVX-512 with BF16/FP16/VNNI, AMX BF16 and
  INT8 tiles, 15 GiB RAM, no swap. GCC 13.3, Python 3.13. Engine: BCIR draft PR 859 (`80368c3`, MIXER-EXT
  ABI 6 with MPK), AMX policy, FP64 guard off, 4 threads.
- It cannot reach Hugging Face (the proxy refuses `huggingface.co`), so the Wikipedia part of the
  bake-off mix cannot be built here. The only LM data here is the curated no-Wikipedia stream:
  **24.2M training tokens** (BCIR docs and GPT Data). That, not compute, caps the LM ladder on this host.
- Thread scaling, B0 at 13.3M: 1 thread 2,693 tok/s, 2 threads 5,066, 4 threads 9,812 (3.64x, 91% at 4).
- Without AMX (FP32 AVX-512 policy on the same cores): 6,455 tok/s at 4.4M and 2,148 at 23.6M, so AMX
  is worth 2.4x to 3.2x here.

## Where the wedge head is today

It is not in the current engine. Two different designs carry the name:

| Design | What it is | Where the code is | Last result |
|---|---|---|---|
| **Global wedge (October)** | rank-22 reduce `z = W h`, strictly-earlier prefix average `v_t`, Plücker plane `z_t ^ v_t` (231 coordinates), query-aware interior product, readout under a gate | Codex overlays in Modular-AI `BCIR Model Training/wedge-pr818` and `wedge-query-qware` (ABI-3 trainer copies); formulas in BCIR `docs/research/BCIR_GEOMETRIC_HEAD_REVIEW_2026-10-19.md` §1 | 0.53M byte decoder: ordered recall T2048 89.1% (95.3% BF16) vs attention 93.2%; key/value recall at chance |
| **Keyed-Wedge (Dec 14 "G1")** | a delta rule with an extra antisymmetric term, `S = a S + u k^T - lambda k u^T` | Modular-AI `bcir-asm-xeon-training-study/src/bcir_xeon_mixers.c` (`MIX_WEDGE`), Haswell harness | R0 score 0.223 vs B0 0.503; retired |

The global wedge is the geometric layer the question is about, so it is the main arm here. Keyed-Wedge is a
member of the delta-rule family, which failed recall at every ratio in R0b, so it is a side arm only.

## Arms

All arms keep B0's non-embedding parameter count within 2% (MLP width adjusted, as in R0b and R1-lite).

| Arm | Layers | Role |
|---|---|---|
| **B0** | GQA x L | control |
| **A2** | GQA x max(2, L/3), wider MLP | speed and decode-state control (L2 only) |
| **MH11** | (MPK, GQA) alternating, MPK first, 16 states | keyed memory beside attention |
| **WG11** | (wedge, GQA) alternating, wedge first, query-aware global wedge | geometric layer beside attention |
| KW11 (side) | (Keyed-Wedge, GQA) alternating | delta-family wedge, R0 and R1 only |

Wedge rank: 22 (231 coordinates) up to width 384, 32 (496 coordinates) from width 512, so the plane grows
with the model. On seed 101 at R0 and R1, also try wedge-second order and an all-wedge model, since MPK only
worked when it read the raw stream first.

## Rungs and measured speed (M, tok/s, 4 threads, AMX)

Two ladders, because recall and language modelling need different data.

**Recall ladder** (R0 protocol: vocabulary 512, T 256, batch 16; synthetic recall stream, which
`recall_gen train 256 TOKENS SEED` makes locally in any size; the 40 frozen eval sets, T up to 4,096):

| Rung | Shape | Non-embedding | Train tokens | B0 | A2 | MH11 | GDN-2 1:1 (KW11 proxy) |
|---|---|---:|---:|---:|---:|---:|---:|
| R0 | d 128, 4 layers | 0.74-0.79M | 5M (done for B0, A2, MH11) | 88,580 | 118,201 | 57,270 | 45,841 |
| R1 | d 256, 6 layers | 4.43M | 20M | 32,060 | 41,517 | 20,463 | 14,625 |
| R2 | d 384, 8 layers | 13.3M | 60M | 14,708 | 18,178 | 9,863 | 7,021 |
| R3 | d 512, 8 layers | 23.6M | 100M | 9,698 | 12,390 | 6,620 | 4,880 |

**Language-model ladder** (R1-lite protocol: BPE-8192 untied, T 512, batch 8, raw-byte BPB on the frozen
dev and locked test sets, equal-time curve, speed and 4K state; tokens kept at about 4.5 per
non-embedding parameter, R1-lite's ratio):

| Rung | Shape | Non-embedding (all) | Train tokens | Epochs of curated data | B0 | A2 | MH11 | GDN-2 1:1 | Peak RSS, B0 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| L1 | d 256, 6 layers | 4.43M (8.6M) | 20M | 0.8 | 15,464 | 17,700 | 12,423 | 9,906 | 1.3 GiB |
| L2 | d 384, 8 layers | 13.3M (19.6M) | 60M | 2.5 | 9,812 | 12,118 | 7,379 | 5,645 | 2.0 GiB |
| L3 | d 512, 8 layers | 23.6M (32.0M) | 100M | 4.1 | 6,807 | 8,459 | 5,138 | 4,072 | 2.6 GiB |
| L4 | d 768, 10 layers | 64.9M (77.5M) | 300M | needs new data | 3,456 | 4,027 | 2,702 | 2,138 | 4.6 GiB |
| L5 | d 1024, 14 layers | 165M (182M) | 750M | needs new data | 1,635 | | | | 8.6 GiB |

Notes on these speeds:
- MH11 runs at 65-80% of B0 and costs a little more than B0's parameters (+4.7% at 23.6M) because its
  MLP width was not matched in the probe; the real runs match it.
- WG11 is not built, so its speed is **E**: a wedge layer's projections are about a tenth of a GQA layer's
  FLOPs at these widths, so WG11 should run between B0 and A2. The budgets below use B0's speed.
- Four epochs is about where repeated data stops being as good as new data in the published
  data-constrained scaling work (Muennighoff et al., 2023), so L3 is the last LM rung this host can feed.

## Budget on this host (E, from the measured speeds)

Hours per run = tokens / measured tok/s x 1.35. The 1.35 covers what the real R1-lite runs showed on
Dec 24: a slower host that day (12.5k vs 15.5k tok/s for B0 at L1) and the dev and test evaluations.
Learning rates are swept on seed 101 (3 points at R1/L1, then 2 points per later rung: the previous best
and half of it, since MPK at R0 collapsed at 2x), then seeds 202 and 303 run at the chosen rate.

| Stage | Rungs and arms | Runs | Hours on this host |
|---|---|---:|---:|
| 0. Engine work | port the global wedge, runner with rung shapes, recall streams, regression | none | one working session |
| 1. Small | R0 and R1 (B0, MH11, WG11; KW11 at R0); L1 (MH11, WG11; B0 seed 101 rerun as regression) | 36 | about 10 |
| 2. Middle | R2 (B0, MH11, WG11); L2 (B0, A2, MH11, WG11) | 28 | about 59 |
| 3. Large | R3 (B0, WG11); L3 (B0, MH11, WG11) | 20 | about 104 |
| 4. Larger | L4, one seed of B0 and WG11 | 2 | about 65 |

Ways to cut host time that change no result: run R-ladder seeds 202 and 303 on another platform (below);
run Stage 2 and 3 seed 303 only where the first two seeds leave the gap within 2 standard errors.

Long runs (L3, L4) must checkpoint to the project folder every 30 minutes (`save_checkpoint` keeps the
optimizer state), because the container can be reclaimed between sessions. Resume only on a host that runs
the same numerical contract, and record the host for every segment.

## The other platforms

None of the platforms named so far has more training compute than this host, because this one has AMX.
Their value is parallel seeds, data this host can't fetch, and a cross-hardware check, which is BCIR's
portability goal anyway.

| Platform (as described by the project owner) | Expected speed vs this host | Fits | Best use in the ladder |
|---|---|---|---|
| Gemini and Antigravity: 2-core Xeon 2.3 GHz, AVX2 + FMA, 7.8 GB | about 1/15 (**E**: the Dec 14 Haswell study measured about 1,000 tok/s at 4.8M; this host does 15,464 at 4.4M) | up to L4 by memory | build the Wikipedia/curated mix if it can reach Hugging Face; R0 and R1 seeds 202/303 (about 3 to 6 hours a run at R1, **E**); KW11 and all-wedge side arms at R0; FP32 bit-identity check against this host |
| Codex: AMD EPYC (October sessions had an EPYC 9V74 VM, 8 cores, 8 GiB, AVX-512 BF16, no AMX) | about 0.3x on FP32 (**E**: 8 Zen 4 cores with double-pumped AVX-512 ≈ 4 of these cores on FP32, which run at 0.32-0.42x of AMX) | up to L4 (4.6 GiB at L4 here) | R2 and L2 seeds 202/303 in parallel with this host; check its core count each session first |
| Claude Code app: host changes each session | same as here on an AMX Xeon, 1/15 on a Haswell | depends | L3 seeds and L4 segments on AMX sessions, resuming from checkpoints |

**What the larger rungs need.** On this host the LM ladder spans 4.4M to 23.6M, under one decade of size,
which is thin for a trend. L4 (65M) and L5 (165M) would stretch it to 1.6 decades, and they need two things
no named platform has:
- **Data:** at least 300M unique tokens for L4 and 750M for L5, so the planned Wikipedia/curated mix
  (`bakeoff-data/src/build_all.sh`) has to be built on a machine that reaches Hugging Face and copied in.
- **Compute:** L5 B0 at 1,635 tok/s (**M**) takes about 170 hours a run here. A many-core AMX machine, such
  as an AWS .metal Xeon 6, would run the same engine and contract. If thread
  scaling held near this host's 91% at 32 cores, L5 would take about 20 to 25 hours a run (**E**; measure scaling
  with `speed_probe2.py` before committing). A GPU would need a PyTorch port of MPK and the wedge, with
  different numerics, so it fits only after the CPU ladder shows a trend worth chasing.

## Decision rules

For each arm X and rung r: gap g_X(r) = mean over seeds of (test BPB of X minus test BPB of B0), paired by
seed, at equal tokens; also at equal wall-clock time. For the recall ladder, the same with accuracy points
per task (ordered T2048 and T4096, passkey, kv1, kv1 T1024, MQAR-16).

Noise floor: B0's 3-seed spread at L1 was 0.006 test BPB, so a change in gap below about 0.015 BPB between
rungs, or 5 recall points, is noise. Fit g against log10(non-embedding parameters), weighted by each rung's
standard error.

| Result across 3 or more rungs | Reading |
|---|---|
| WG11's gap slope below zero with its 95% interval below zero, or a measured flip (paired interval below zero at some rung) | **Size threshold supported.** Propose L4 and L5 for WG11 and B0, and state the size where the fit crosses zero |
| Slope interval includes zero and the gap moves less than 0.015 BPB per decade | **Threshold rejected at these sizes.** Record it as a negative result and stop the wedge at L3 |
| Recall gap shrinks but LM gap doesn't (or the reverse) | Report it split by task; the wedge may be a recall component, not an LM one |
| MH11's kv1 gain over B0 (+20 points at R0, measured Dec 24) shrinks below 10 points by R2 | Keyed slots matter most when attention is small |
| MH11's kv1 gain stays at 10 points or more through R2 | Keyed slots help at every size tried: keep MPK as a component |

The project's middle-ground rule, applied per rung: among arms within 0.01 BPB of the best, prefer the faster or
smaller-state one (A2, MH11), and say what accuracy was given up for it.

Stage gates: after Stage 1, drop any arm that fails R0b's keep rule at R1 unless it is the arm under test
(WG11 goes on to R2 either way, since the question is about its trend). After Stage 2, run Stage 3 for WG11
only if its gap has moved toward zero by more than the noise floor; otherwise record the negative result.

## Order to run

1. Engine (no training): port the October query-aware global wedge into MIXER-EXT as mixer kind 7 with
   AMX GEMMs, finite-difference gradcheck, 1 vs 3 thread bit identity and the decode-state count (r floats
   per head); optionally Keyed-Wedge as kind 8; a runner that takes rung shapes, multi-epoch orders and
   checkpoints; recall streams of 20M, 60M and 100M tokens per seed; B0 seed 101 at R0 and L1 must reproduce
   the Dec 20 and Dec 24 records bit for bit on the new build.
2. Stage 1 on this host (about 10 hours). Start the Wikipedia mix build on Gemini or Antigravity at the
   same time, if either reaches Hugging Face.
3. Stage 2 (about 59 hours), with seeds 202 and 303 of R2 and L2 sent to Codex where it is free.
4. Gate, then Stage 3 (about 104 hours) across this host and AMX Claude Code sessions.
5. Gate, then L4 and L5 on a rented many-core machine with the Wikipedia mix.

Optional and cheap: save the final weights of seed 101 at each rung and read them afterwards for structure
(effective rank of each layer's activations, how heads cluster), which tests the idea that topology tools
fit best as a way to read trained networks.
