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
a6p = Path("/home/claude/ladder/pub/a6_verdict.md")
a6v = a6p.read_text() if a6p.exists() else ""
kp = Path("/home/claude/ladder/pub/k1_verdict.md")
k1v = kp.read_text() if kp.exists() else ""
vp = Path("/home/claude/ladder/pub/stage1_verdict.md")
verdict = vp.read_text() if vp.exists() else ""
out.write_text(f"""# Size ladder for BCIR architectures: the wedge head ported, and stage 1 (2026-12-24)

Status at {stamp}: stage 1 and K1 (key-value shapes) are finished, and stage 2 (the three-way mix at 13.3M) is
running; its tables are regenerated as runs land. Everything here is experimental and changes no earlier result.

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
MGWG, MH11's and WG11's bests), one more above if the best is the top point, then seeds 202 and 303. Runs
checkpoint every 20 minutes and a resumed run repeats the uninterrupted one bit for bit, so a container
restart costs at most that much. A2 is left out of L2 to save host time.

{s2t}
## A6: MPK with 32 slots beside one-group attention (asked for 2026-12-25)

A6 is our reading of an arm from a Gemini run, A6_MPK32_WideGQA, whose exact shape was not shared: MPK with
32 slots alternating with GQA that keeps one key-value group, the MLP widened to B0's non-embedding count.
Its 4K decode memory here is 6.19 MiB, 25.8% of B0's 24.0 MiB, which is the -74.2% the Gemini run reported,
so the cache shape matches. It runs at 4.4M on recall (R1, lr 5e-4, 3 seeds) and language (L1, two rates
on seed 101 then 3 seeds) beside K1's pick, K1mh11h8 (8 heads, 2 groups, 6.10 MiB). B0 and MH11 rows come
from stage 1. This engine has no cached-decode path, so decode speed is not measured here.

{a6v}
{a6t}""")
