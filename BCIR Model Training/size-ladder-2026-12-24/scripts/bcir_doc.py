#!/usr/bin/env python3
"""Write docs/research/BCIR_SIZE_LADDER_2026-12-24.md: fixed text plus the live stage-1 / K1 tables."""
import subprocess, sys, time
from pathlib import Path
out = Path(sys.argv[1])
tables = subprocess.run([sys.executable, "/home/claude/ladder/scripts/aggregate.py", "/home/claude/ladder/stage1"],
                        capture_output=True, text=True).stdout
k1 = Path("/home/claude/ladder/k1")
k1t = subprocess.run([sys.executable, "/home/claude/ladder/scripts/aggregate.py", str(k1)], capture_output=True,
                     text=True).stdout if k1.exists() and any(k1.glob("R*")) else "Not started yet (it waits for stage 1).\n"
log = Path("/home/claude/ladder/stage1/queue.log").read_text().splitlines()
done = sum(1 for l in log if " end " in l)
stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
s2 = Path("/home/claude/ladder/stage2")
s2t = subprocess.run([sys.executable, "/home/claude/ladder/scripts/aggregate.py", str(s2)], capture_output=True,
                     text=True).stdout if s2.exists() and (any(s2.glob("R*/lr*/*.json")) or any(s2.glob("L*/*.json"))) \
    else "Queued: it starts when K1 ends.\n"
a6d = Path("/home/claude/ladder/a6")
a6t = subprocess.run([sys.executable, "/home/claude/ladder/scripts/aggregate.py", str(a6d)], capture_output=True,
                     text=True).stdout if a6d.exists() and (any(a6d.glob("R*/lr*/*.json")) or any(a6d.glob("L*/*.json"))) \
    else "Queued.\n"
lkd = Path("/home/claude/ladder/lookup")
lkt = subprocess.run([sys.executable, "/home/claude/ladder/scripts/aggregate.py", str(lkd)], capture_output=True,
                     text=True).stdout if lkd.exists() and any(lkd.glob("R*/lr*/*.json")) else "Queued.\n"
tpp = Path("/home/claude/ladder/pub/triad_poisson_r0.md")
tpv = tpp.read_text() if tpp.exists() else ""
lkp = Path("/home/claude/ladder/pub/lookup_verdict.md")
lkv = lkp.read_text() if lkp.exists() else ""
import json as _json
_db = Path("/home/claude/ladder/decode_bench_triad_poisson.json")
dbt = ""
if _db.exists():
    dbt = "| arm | layers | key-value groups | 4K decode state MiB (FP32) | tok/s, 4K, one thread |\n|---|---|---:|---:|---:|\n" + "".join(
        f"| {r['arm']} | {r['pattern']} | {r['kv']} | {r['state_mib']:.2f} | {r['tok_s']:.0f} |\n" for r in _json.loads(_db.read_text()))
a6p = Path("/home/claude/ladder/pub/a6_verdict.md")
a6v = a6p.read_text() if a6p.exists() else ""
kp = Path("/home/claude/ladder/pub/k1_verdict.md")
k1v = kp.read_text() if kp.exists() else ""
s2p = Path("/home/claude/ladder/pub/stage2_verdict.md")
s2v = s2p.read_text() if s2p.exists() else ""
vp = Path("/home/claude/ladder/pub/stage1_verdict.md")
verdict = vp.read_text() if vp.exists() else ""
out.write_text(f"""# Size ladder for BCIR architectures: the wedge head ported, and stage 1 (2026-12-24)

Status at {stamp}: all runs here are finished. Stage 1 and K1 (key-value shapes), A6, the second-lookup
study, and the Triad and Poisson-kernel arms at 0.8M and 4.4M are in, and stage 2 ran as the shorter test the
user chose on 2026-12-27: the three-way mix MGWG against B0 on language at 13.3M, 3 seeds. Everything here is
experimental and changes no earlier result.

## Question

Do geometric layers (the October global Grassmann/Pluecker wedge head) close their gap to plain attention
(B0) as models grow, while keyed-memory layers (MPK's Kalman slots, [BCIR_MPK_MIXER_PILOT_2026-12-24.md](BCIR_MPK_MIXER_PILOT_2026-12-24.md))
help most at small size? If a size threshold exists, the wedge arm's gap to B0 shrinks or flips with size.

## The wedge head in MIXER-EXT (BCIR_MIXER_WEDGE = 7)

Ported from Codex's 2026-10-18 query-aware global head (Modular-AI `BCIR Model Training/wedge-query-qware`,
`build/query_compact.c`; formulas in [BCIR_GEOMETRIC_HEAD_REVIEW_2026-10-19.md](BCIR_GEOMETRIC_HEAD_REVIEW_2026-10-19.md) §1).
Until now it lived only in research overlays of the old decoder trainer; the Dec 14 Haswell bake-off's "G1"
arm was a different design (Keyed-Wedge, a delta rule with an antisymmetric term).

| Step | Equation |
|---|---|
| reduce | z_t = Wz n_t (rank R, default 22) |
| prefix | v_t = sum_(j<t) z_j / sqrt(t), v_0 = 0 (FP64 running sum) |
| unit wedge | p_t = (z_t ^ v_t) / max(\\|z_t ^ v_t\\|, 1e-6), R(R-1)/2 coordinates (231 at R 22) |
| query contraction | c_t = q_t^T P_t, q_t = z_t / max(\\|z_t\\|, 1e-6) |
| readout | g_t = Wp p_t + Wc c_t (Wp, Wc start at unit standard deviation, as in October) |
| gate | a_t = sigmoid(Wa n_t + Wb g_t); y_t = a_t n_t + (1 - a_t) g_t, then the layer's Wo |

Decode state is R + 1 doubles per layer. New spec field `wedge_rank` (0 = 22, 3 to 64), appended to
`bcir_ext_spec` and the Python binding. Tests (`runtime/c/test_mixer_ext.c`, `bcir/tests/test_mixer_ext.py`):
finite-difference AD alone and in a G1-gated WEDGE/GQA hybrid, a dense FD sweep of every wedge tensor
(268 probes, max relative error 0.0039), 1 vs 3 thread bit identity over 3 AdamW steps, state bytes,
rank bounds. The alone check uses tolerance 1e-2: the unit wedge is sharply curved where z_t nears the
span of v_t, so central differences at eps 3e-3 carry an O(eps^2) error of a few 1e-3 on the embedding
(measured: the error falls with eps until FP32 noise, and the loss along that weight is smooth). Every
existing check still passes under GCC 13 and Clang 18, C11 and C23.

## Runners

- `tools/models/bakeoff_r0/r0_run.py --rung R0|R1|R2|R3`: recall rungs (vocabulary 512, T 256) at
  d 128/256/384/512. Pattern arms tile over the rung's layers; B0, A2, MH11 keep their R0 layouts, and B0
  seed 101 reproduces its 2026-12-20 record bit for bit (loss 1.64351, kv1 57.8%). New arms WG11
  (wedge, GQA alternating), WG11a (attention first), W4 (all wedge), and the K1 key-value shapes.
- `tools/models/bakeoff_r1/r1_run.py` (from #858): the R1-lite language rung (4.4M non-embedding,
  BPE-8192 curated no-Wikipedia mix, 20M tokens) with MH11 and WG11, MLP matched to B0's count. B0 seed 101
  reproduces its 2026-12-24 record (dev BPB 1.42722 against 1.4272), so the L1 table reuses B0 seeds 202 and 303
  from that record (#858, same data hashes) instead of rerunning them.
- Larger recall streams come from `recall_gen train 256 TOKENS SEED` (Modular-AI `bcir-bakeoff-data/src`).

## Plan

Full plans (rungs, budgets, decision rules, other platforms) are in Modular-AI
`BCIR Model Training/size-ladder-2026-12-24/`: `size-ladder-plan-2026-12-24.md` and
`kv-test-plan-2026-12-24.md`. In short: recall rungs R0 to R3 (0.8M to 23.6M) and language rungs L1 to L3
(4.4M to 23.6M) on this 4-core AMX host, where the 24.2M-token curated set caps the language ladder;
65M and 165M rungs need a Wikipedia mix built where Hugging Face is reachable and a many-core AMX machine.
Decision rule: the threshold is supported if WG11's gap to B0 shrinks across rungs by more than seed noise
(about 0.015 BPB, or 5 recall points), rejected if it stays flat.

{verdict}
## Stage 1 results

Host: 4-vCPU Xeon @ 2.30 GHz with AVX-512 and AMX, 15 GiB, AMX policy, FP64 guard off, 4 threads. Recall
rates are swept on seed 101 by final loss, language rates by dev BPB; a sweep whose best is its top point
gets one more point above it. Accuracies in %.

{tables}
## Key-value track K1 (cache shapes)

Fourteen shapes at R0 on 3 seeds (lr 5e-4), then the best three that pass the R0 keep rule plus the
smallest-state passer at R1. At 10:02 UTC the cloud host restarted onto a Xeon @ 2.10 GHz (also AMX); a
finished run (K1mqa seed 101) repeated bit for bit there, so accuracies are comparable across the move, but
tok/s after that point comes from the new host.

{k1v}
{k1t}
## Stage 2: the three-way mix at 13.3M (asked for 2026-12-25)

Stage 1 pointed to a split of work: GQA for long-range lookup, the wedge head for language and multi-key
structure, MPK slots for exact binding. MGWG tests that split as one model: MPK, GQA, wedge, GQA tiled over
8 layers (2 MPK, 4 GQA, 2 wedge), so half its layers are GQA as in MH11 and WG11. It runs against B0, MH11
and WG11 at R2 (recall, 60M tokens) and L2 (language, d 384, 8 layers, 13.3M non-embedding, 60M tokens,
about 2.5 passes of the curated mix with each later pass in a fresh seeded order), every arm's MLP matched
to B0's count within 0.5%. Two learning rates per arm on seed 101 (the stage 1 best and half of it; for
MGWG, MH11's and WG11's bests), one more above if the best is the top point, then seeds 202 and 303.
That full plan needs about 70 host hours, and this host stops background runs a few minutes after the agent's
turn ends, so on 2026-12-27 the user chose a shorter test first: MGWG against B0 on L2 only, 3 seeds, both at
lr 2e-3 (B0's 4.4M best and in both arms' sweep lists, so no rate sweep). Runs now checkpoint every 5 minutes.
The two R2 recall runs finished before that (MGWG seed 101 at lr 5e-4 and 1e-3) stay in the table below.

{s2v}
{s2t}
## A6: MPK with 32 slots beside one-group attention (asked for 2026-12-25)

A6 is our reading of an arm from a Gemini run, A6_MPK32_WideGQA, whose exact shape was not shared: MPK with
32 slots alternating with GQA that keeps one key-value group, the MLP widened to B0's non-embedding count.
Its 4K decode memory here is 6.19 MiB, 25.8% of B0's 24.0 MiB, which is the -74.2% the Gemini run reported,
so the cache shape matches. It runs at 4.4M on recall (R1, lr 5e-4, 3 seeds) and language (L1, two rates
on seed 101 then 3 seeds) beside K1's pick, K1mh11h8 (8 heads, 2 groups, 6.10 MiB). B0 and MH11 rows come
from stage 1. This engine has no cached-decode path; the reference decode timer in the next two sections gives ratios between arms.

{a6v}
{a6t}
## The cheapest second lookup (asked for 2026-12-26)

Stage 1 and A6 keep two attention layers in four (R0) or three in six (R1). The question is which cheaper
layer can stand in for one of them and keep the two-hop lookup. Candidates at R0 (0.8M, 4 layers, lr 5e-4,
3 seeds; one attention layer each unless named): M31 (three MPK, then attention), MWMG (MPK, wedge, MPK,
attention), W31 (three wedge, then attention), the same three with Canon-A short convolutions on every
mixer input (M31c, MWMGc, W31c), and MSMG (MPK, attention over the last 32 tokens, MPK, attention). A6 and
MGWG are the two-attention references. Arms that hold A6's recall go on to R1 (6 layers) and L1 language.

StreamPack, BCIR's execution-plan artifact, today drives only the native GQA decoder trainer, not this
mixer engine, so the decode costs below come from a reference timer: one FP32 decode step at 4K context on
one thread with each arm's real shapes and random weights, run while training shared the host. Treat them
as ratios between arms, not as a measured deployment speed.

{lkv}
{lkt}
## Triad and Poisson-kernel attention, from the other platform's report (asked for 2026-12-26)

Ported from the layer orders and formula in that platform's 2026-12-25 report (its code is not published):

- A6WT, the Triad: MPK32, wedge, MPK32, attention at 4 layers; MPK32, wedge, attention, twice, at 6. Each
  attention layer keeps one key-value group of 64, which is what that report's 2.06 MiB cache implies
  (its text says 2 groups of 128, which would be 4 times the cache). Our wedge is our own global
  Grassmann/Pluecker head (rank 22, 231 coordinates), not that report's version with offsets 1, 2, 4, 8.
- A6WP: the Triad with Poisson-kernel attention in place of softmax. The new engine mixer (kind 8) puts
  unit queries and keys on a ball of learned radius r = 0.99 sigmoid(theta) per head, weights each cached
  token by (1 - r^2) / (1 + r^2 - 2 r cos)^2 and normalizes the row (our reading). It computes
  (u_min / u)^2, so it takes no exp. The radius starts at 0.89 (our choice; the report gives none).
  Gradients agree with central differences and runs match across thread counts.
- A6P (A6 with Poisson attention) and B0P (B0 with every layer Poisson) test the kernel on its own.
- The report's CSD semigroup arm is not ported: it scored 0.026 BPB behind the Triad there, and its gain
  was word order in a one-attention arm, where our two-attention arms already score 100%.

A Poisson training step costs about 1.6 times an A6 step here, because softmax attention runs on the
engine's tuned AMX path and Poisson on a plain vector kernel.

{tpv}
{dbt}
The R0, R1 and L1 rows for these arms are in the A6 tables above.
""")
