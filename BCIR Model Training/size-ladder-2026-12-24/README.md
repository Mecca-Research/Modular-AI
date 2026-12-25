# Size ladder and key-value design tests (2026-12-24)

Engine and runners: BCIR draft PR #861 (the October global wedge head as MIXER-EXT mixer kind 7,
recall rungs R0 to R3, the R1-lite language rung with MH11 and WG11, and the K1 key-value shapes).
Study page with the live result tables: BCIR `docs/research/BCIR_SIZE_LADDER_2026-12-24.md`.

| File | What it holds |
|---|---|
| `size-ladder-plan-2026-12-24.md` | rungs, arms, budgets, decision rules and other platforms for the size question |
| `kv-test-plan-2026-12-24.md` | key-value tracks K1 to K6 and the 14 papers they draw on |
| `stage1_results.md`, `k1_results.md` | aggregated tables, regenerated as runs land |
| `runs/stage1/`, `runs/k1/` | one JSON record and log per run (weights are not committed) |
| `probes/` | speed and decode-state probes on the host (random tokens, a few steps), host fingerprint, budget |
| `scripts/` | the probes, the stage 1 and K1 drivers, the aggregate and page writer |

Data: the recall eval sets and R0 streams are `bcir-bakeoff-data/recall/`; the larger recall streams
come from `recall_gen train 256 TOKENS SEED` (R1: 20M tokens per seed). The language rung uses the
no-Wikipedia R1-lite data, rebuilt with `build_r1_nowiki.py` and checked against its manifest (all 26
files match by SHA-256).

Status: stage 1 and K1 are finished (verdicts in `stage1_verdict.md` and `k1_verdict.md`, tables in
`stage1_results.md` and `k1_results.md`). Stage 2, the three-way mix MGWG against B0, MH11 and WG11 at 13.3M, is
running from `scripts/stage2.py`, and `stage2_results.md` fills in as its runs land.