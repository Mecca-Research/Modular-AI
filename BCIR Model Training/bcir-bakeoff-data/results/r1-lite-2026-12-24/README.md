# R1-lite on the no-Wikipedia mix, MIXER-EXT AMX engine (2026-12-24)

Records for the section "R1-lite on the no-Wikipedia mix" of BCIR's `docs/research/BCIR_MIXER_EXT_AMX_PORT_2026-12-14.md`.
The run driver and aggregator are BCIR's `tools/models/bakeoff_r1/`; the data scripts are this folder's
`src/build_r1_nowiki.py` and `src/build_uc8b_rows.py`. Host: 4-vCPU Xeon @ 2.10 GHz, family 6 model 207, AVX-512
and AMX BF16, 15 GiB.

| path | what it holds |
|---|---|
| `data/r1_manifest.json` | the data build: dev/test split of the 28 held-out documents, token counts per shard, SHA-256 of every file |
| `data/tokenizer_bpe8192_curated.json`, `data/tokenizer_train_stats.json` | the BPE-8192 fitted on curated train only (`bpe_train.c`, 7,935 merges) |
| `data/uc8b_rows.json` | the UC-8b input rows: digests of #853's archive files, token coverage, row and shuffle digests |
| `stage0/` | the 1,000-step GQA gate rerun on this data (`gate_guard0.txt`) and the dense BF16/FP32 noise floor (`dd_fp32.txt`) |
| `runs/ARM_sSEED_lrLR.json` | 22 runs (20 plus the two fixed-row checks on seed 101): loss curve, dev-slice BPB against training time, dev and test BPB per source, tok/s, 4K state, B=1 forward |
| `r1_results.md`, `r1_summary.json` | the LR sweep, seeds at the chosen rate, equal time and the UC-8b pairs |
| `speed_pass.json` | each arm's training and B=1 speed alone on 4 threads, 3 rounds in rotating order |
| `run_log.txt` | start and end of every run |
| `runs/ARM_sSEED_lrLR.log` | each run's console log: loss and dev-slice BPB every 5% of training, then the final scores |
| `stage0/dd.c`, `stage0/parity.c` | the C sources behind the dense BF16/FP32 noise floor and the GQA parity check that `stage0/run.sh` runs |
| `scripts/` | the run queue (`queue.sh`), the fixed input-row check (`check_features.py`: zero rows change nothing; rows F match an embedding pre-shifted by F) and the per-arm speed pass (`speed_pass.py`, which wrote `speed_pass.json`). Paths in them are the ones used on the run host |

Short version: B0 (GQA x 6) has the lowest dev and test BPB on every seed, at equal exposure and at equal time
(test 1.793 against B1 1.842 and A2 1.925). A2 trains 20% faster with a third of the 4K state but loses at equal
time too. Fixed UC-8b rows help B1 a little, but the shuffled rows help as much or more, so the gain does not come
from the Unicode content. Stage 0's speed passes (94%); its loss gap misses the adopted limit by 0.003 nats.

Fixed-row checks (seed 101): random-sign rows on the same tokens recover 0.006 of the rows' 0.008 dev BPB gain,
and switching off weight decay on the embedding alone recovers none of it, so the gain comes mostly from adding
any fixed per-token offset.

Not committed: the training stream, shards and orders (`build_r1_nowiki.py` rebuilds them byte for byte; the
manifest has their SHA-256) and the trained weights.
