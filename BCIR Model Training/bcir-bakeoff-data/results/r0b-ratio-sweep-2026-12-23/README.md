# R0b: recall ratio sweep and B1 gate diagnostic, MIXER-EXT AMX engine (2026-12-23)

Raw records of the R0b sweep reported in BCIR's `docs/research/BCIR_MIXER_EXT_AMX_PORT_2026-12-14.md`
(section on R0b) and summarized in BCIR `tools/models/bakeoff_r0/r0b-2026-12-23/`. The run driver, aggregator and
B1 diagnostic are BCIR's `tools/models/bakeoff_r0/` (copies of `r0_run.py`, `r0b_aggregate.py` and `r0b_b1_diag.py`
as run are kept here). Data: the R0 recall streams and eval sets built by `src/` in this folder (seeds 101/202/303).
Host: 4-vCPU Xeon @ 2.10 GHz, family 6 model 207 (Emerald Rapids), AVX-512 and AMX BF16, 15 GiB (`host_lscpu.txt`).

| path | what it holds |
|---|---|
| `p1/lrLR/` | phase 1: learning-rate sweep on seed 101 for every arm |
| `p2/lr5e-4/`, `p3/lr5e-4/` | seeds 202 and 303 at the chosen rate (5e-4) |
| `gb3/` | runs with the output gate started near full strength (`--gate-bias-init 3`, sigmoid(3)) |
| `diagw/` | the B0 and B1 runs whose weights the B1 diagnostic reads |
| `speed/`, `speed4t.json` | each arm alone on 4 threads, 120 steps |
| `ARM_sSEED.json`, `ARM_sSEED.layout.json` | per run: loss curve, recall scores per task and length, tok/s, 4K state; and the layer layout and parameter counts |
| `b1_diag.jsonl` | per-layer gate, QK-norm and logit-cap readings behind the B1 diagnosis |
| `r0b_results.md`, `r0b_summary.json` | the aggregated tables (mean ± std over seeds) and keep/gate verdicts |
| `queue*.sh`, `speed.sh`, `p*.log`, `speed.log` | the run queues as used on the run host and their one-line-per-run logs |

Short version: no GDN-2/GQA hybrid at 3:1, 2:1 or 1:1 passes the 2026-12-22 keep rule (kv1 about 7% against B0's
about 52%). B1's recall gap comes from starting its output gate at half strength: started near full strength
(sigmoid(3)) B1 reaches 63.8% kv1 on seed 101, and the gate-only arm B1g 56.1% over two seeds.

Not committed: the five weight files the B1 diagnostic read (about 3.5 MB each). `r0_run.py` rebuilds any run from
its arm, seed and rate.
