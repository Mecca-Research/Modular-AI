# MPK pilot: Markov / path-integral / Kalman slot mixer at R0 (2026-12-24)

Raw records of the pilot reported in BCIR's `docs/research/BCIR_MPK_MIXER_PILOT_2026-12-24.md` (BCIR draft PR #859,
branch `claude/mpk-mixer-pilot`, which also holds the mixer `BCIR_MIXER_MPK = 6` and the run driver
`tools/models/bakeoff_r0/r0_run.py`). Data: the R0 recall streams and eval sets built by `src/` in this folder.
Host: 4-core Xeon 6 with AMX BF16.

| path | what it holds |
|---|---|
| `pilot/lr5e-4/`, `pilot/lr1e-3/` | B0, A2, M4 (MPK x 4), M4s32 (32 states), MH11 (MPK/GQA x 2), MH11a (GQA first) at two rates |
| `pilot/chain-uniform/lr5e-4/` | the chain ablation: MPK with a frozen uniform transition kernel |
| `refs/` | B0 and A2 seeds 202/303 copied unchanged from `r0-amx-2026-12-20/` and `r0b-ratio-sweep-2026-12-23/` for the 3-seed table |
| `ARM_sSEED.json`, `ARM_sSEED.layout.json` | per run: loss curve, recall per task and length, tok/s, 4K state; layer layout and parameter counts |
| `mpk_results.md`, `mpk_summary.json` | the aggregated tables (mean ± std over seeds) and keep/gate verdicts |
| `speed_s101_alone.json` | each arm's training speed alone on 4 threads, tok/s |
| `queue_*.sh`, `pilot.log`, `seeds.log`, `ablate.log` | run queues as used on the run host and their one-line-per-run logs |
| `ablate_failed_lr_mult0.log` | the first try at the chain ablation, which the engine refused (a learning-rate multiplier of 0 is not allowed); the ablation was re-run with a frozen uniform kernel |

Short version, 3 seeds at 5e-4: MH11 reaches kv1 72.0% against A2 63.8% and B0 51.7%, with lower loss on every seed
(1.708 against 1.745 and 1.764). Pure MPK (M4) recalls best on kv1 (77.7%) but cannot copy in order (9.6%). Putting
attention first (MH11a) gives no gain. A frozen uniform chain changes MH11's recall by under one point.

Not committed: the trained weights (about 3.5 MB each). `r0_run.py` on PR #859's branch rebuilds any run from its arm,
seed and rate, and seed-101 B0 and A2 reproduce earlier records bit for bit.
