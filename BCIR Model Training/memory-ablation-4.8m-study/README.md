# 4.8M memory ablation: data and results record

Date: 2026-12-16/17, follow-up runs 2026-12-20 and 2026-12-24. Host: Claude Duet cloud session, 4-vCPU Intel Xeon 6 (AVX-512, AMX), 15 GiB RAM.

This folder is the data and results record for the 4.8M memory ablation planned in the "Interface Serialization
Model Training" notes: the same backbone with neither addition, a learned deep memory only (Titans MAG), structured
retrieval only (pinned fact DB with exact joins outside attention), both, and ordinary text retrieval (BM25) as a
control with the same evidence budget. The code, the method and the full report are in the BCIR repository, branch
`claude/memory-ablation-4p8m`:

- code: `tools/models/memory_ablation/`
- report: `docs/research/BCIR_MEMORY_ABLATION_4P8M_REPORT_2026-12-16.md` (a copy is in this folder as `REPORT.md`)

## Layout

| path | what it holds |
|---|---|
| `data/world.json` | the synthetic world (seed 4242): people, cities, countries, companies, aliases, all 3,560 facts, the unknown-name pools |
| `data/eval_kb.jsonl` | the frozen knowledge test set (eval seed 20261216), one question per line with its tag, answer, path and any fact change |
| `data/checksums.txt` | sha256 of the two files above |
| `results/main/*.train.json`, `*.eval.json` | raw per-run records of the main track (5 arms × seeds 101, 202, 303) |
| `results/main/*.shuf.eval.json` | the record-shuffle probe on the struct and both runs (struct records shuffled at test time) |
| `results/cont/*.train.json`, `*.eval.json` | raw per-run records of the continuity track (plain and memory, recall rows only, seed 101) |
| `results/results.json`, `results/results.md` | main track: mean ± sd over seeds per arm and test, cost, probe table |
| `results/cont_results.json`, `results/cont_results.md` | continuity track tables |
| `results/evidence_hit.json` | how often each retrieval arm's evidence (k = 4) holds the answer, per test |
| `results/followup-2026-12-20/runs_shufrec/` | struct trained with shuffled records (seed 101): train, in-order and shuffled eval records |
| `results/followup-2026-12-20/runs_hop/` | struct trained with shuffled records and the per-hop path readout (seeds 101, 202, 303) |
| `results/followup-2026-12-20/followup_results.{json,md}` | the follow-ups against the original struct arm (report section "Follow-up runs") |
| `data/followup-2026-12-24/` | the 2026-12-24 fixtures: registry catalog rows with their sources, the registry generations of the open and revoked fixtures, the registry refusal checks, the wrong-entity lookup map, the certified Unicode name split, `MANIFEST.sha256` |
| `results/followup-2026-12-24/runs_shufrec/` | struct trained with shuffled records, seeds 202 and 303 (seed 101 is in the 2026-12-20 folder), with every lookup control |
| `results/followup-2026-12-24/runs_ans/` | shuffled records + per-hop path readout + relation-matched answer readout, seeds 101, 202, 303, every lookup control, Unicode names, unseen-path predictions |
| `results/followup-2026-12-24/runs_ans_detach/` | as `runs_ans`, the answer readout's loss kept off the backbone |
| `results/followup-2026-12-24/runs_hop_rep/` | the 2026-12-20 per-hop configuration retrained on the 2026-12-24 host, seed 101 (run-to-run noise check) |
| `results/followup-2026-12-24/unicode_join.json` | the Unicode name join alone, both policies, with its gates |
| `results/followup-2026-12-24/followup_results.{json,md}` | every table of the 2026-12-24 follow-ups (`lookup_table.py`) |
| `results/followup-2026-12-24/runs_*/*.log`, `*.eval.log` | console logs of the 2026-12-24 runs: training loss per logged step, then the eval summary |
| `REPORT.md` | copy of the report |

Checkpoints are not committed (about 20 MB each); `run_job.sh` rebuilds any run from its seed, and
`run_followup.sh KIND SEED` any 2026-12-24 run.

File name suffixes in the 2026-12-24 run folders: `.eval.json` real lookup, records in join order (with the
continuity sets); `.shuf.eval.json` records shuffled at test time; `.lk_none`, `.lk_wrong` the no-lookup and
wrong-entity controls; `.lk_registry_{open,revoked,stale}` the registry-bound store under each fixture. The
fixtures rebuild byte for byte with `python export_followup_data.py --out DIR` (BCIR, `tools/models/memory_ablation/`);
`sha256sum -c MANIFEST.sha256` checks them.

## Recall data

The continuity tests and the recall rows of the training stream reuse the bake-off's frozen recall data (built by
the instructions in PR #241, `BAKEOFF_DATA`). Two training mixes were made for this study with the bake-off's
`recall_gen` and are not committed; they rebuild exactly:

```
recall_gen train 1024 2500000 900101 r0mix_T1024_s101.rcl   # sha256 da4e2752...
recall_gen train 1024 2500000 900202 r0mix_T1024_s202.rcl   # sha256 7dd231dc...
recall_gen train 1024 2500000 900303 r0mix_T1024_s303.rcl   # sha256 54ec3c93...
```

`rcl.py overlap` between every training stream and every eval set: 0.

## Why synthetic facts

Hugging Face is not reachable from the session that ran this, and the held-out-path and changed-fact tests need a
world whose facts are known exactly and can be changed without touching the weights. Wikipedia-scale text would be
the next step once a host can fetch it.
