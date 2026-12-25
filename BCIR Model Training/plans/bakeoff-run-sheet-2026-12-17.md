# Bake-off run sheet for tonight (2026-12-17)

Prepared without changing any repository. Sources: Modular-AI draft PR 241 (README, branch
`claude/bakeoff-data-build`), BCIR draft PR 844 (branch `claude/mixer-ext-amx-bf16`, head 1616820d),
the Stage 0 gate results in `modular-ai/amx-port/stage0-gate/RESULTS.md` (run 2026-12-16 on PR 844's
head), and the bake-off plan. Neither PR is merged, so Claude Code has to work from those two branches.

## 1. Data build prompt (from the PR 241 README, with the branch line added)

```
Check out branch claude/bakeoff-data-build of Mecca-Research/Modular-AI (draft PR 241, not merged yet).
Build the BCIR bake-off data from "BCIR Model Training/bcir-bakeoff-data".
1. Check the host: lscpu, free -g, df -h. Install numpy and pyarrow with pip if missing.
2. Run: bash "BCIR Model Training/bcir-bakeoff-data/src/build_all.sh" ~/bakeoff-data
   (stages can be rerun one at a time: tools recall curated wiki tokenizer shards mix
   probes recallbpe manifest). If huggingface.co is refused, stop and tell me; do not
   look for another route.
3. Check ~/bakeoff-data/manifest.json: every check passed and "missing" is empty.
4. Compare it with reference/manifest_2026-12-15_partial.json: every recall/ and curated/
   file listed there must have the same sha256 in the new manifest.
5. Report the token counts from manifest.json and the tokenizer's bytes per token on both
   held-out sets. Do not commit the data folder to any repository.
```

## 2. Disk and time

- Disk: about 25 GB free during the Wikipedia stage (one parquet file at a time); about 4-5 GB
  once built. RAM: 4 GB is enough.
- Network: github.com and huggingface.co. The Wikipedia stage reads every parquet file of
  `wikimedia/wikipedia` 20231101.en to pick articles by title hash, so it downloads the whole
  English dump once. That download is the one step I could not time.
- Compute, measured here on a 4-core Xeon: the shard encoder runs about 22 MB/s on 4 threads, and
  the recall and curated stages take minutes. My estimate for everything except the download is
  under an hour; it is not measured end to end.
- The Claude Code cloud disk does not outlast the session, and the data must not be committed, so
  build the data in the same session that trains (or rebuild it; the build is deterministic and the
  manifest proves two builds match).

## 3. Stage 0 gate choices (measured 2026-12-16, PR 844 head, stand-in data)

| Setting | Loss gap vs dense, last 50 steps | Speed vs dense |
|---|---|---|
| fp64 guard off | -0.008 nats | 91% (passes 90%, thin) |
| fp64 guard on (default) | -0.005 nats | 75% (fails) |
| Dense BF16 vs dense FP32 (noise floor) | +0.012 nats | n/a |

Per-100-step gaps swing 0.01 to 0.03 nats both ways in every pair, including dense against itself.
The dense trainer's own speed moved 6.7% between two runs (13,502 and 14,408 tok/s).

- **Loss limit.** Keeping 1e-3 nats fails every setting, including dense FP32 against dense BF16.
  Lean: restate it as "within the dense trainer's own BF16 vs FP32 gap, measured on the day on the
  same data" (0.012 nats in this run). Both guard settings pass that.
- **fp64 guard.** Lean: off for every arm, so all arms run the same contract at 91% speed, and log
  the non-finite count; rerun one guard-on check if any arm shows a non-finite value. With the
  guard on, the engine misses the speed gate by a wide margin.
- **Speed limit.** Keep 90%, but measure dense and ext alternately on the same host, since host
  timing moved about 7% between runs.
- The gate was measured on stand-in data (a tokenizer trained on the curated set only). Rerun the
  1,000-step check once on the real mix after the build, before R1. R0 does not depend on it.

## 4. R0 order

R0 uses only the synthetic recall data (`recall/r0_train/r0_train_T256_s<seed>.rcl`, context 256,
about 1M parameters, d 128, 4 layers, 5M tokens), so it can start after the `tools recall` stages,
which take minutes, without waiting for the Wikipedia download.

Seven of the ten arms exist today: B0 GQA, B1 GQA with G1 gate and QK-norm, R1 GDN-2, R2 KDA,
H1 3 GDN-2 : 1 NoPE-MLA with Canon and mHC, H2 3 GDN-2 : 1 GQA with gate, H3 sliding-window GQA with
GDN-2. G1 Keyed-Wedge, R3 scalar-decay and W1 DeltaProduct still need building. H3's sliding-window
attention is not on the AMX path yet, so its speed is not comparable.

Lean on order: seed 101 across all seven arms first (B0, B1, R1, R2, H1, H2, H3), then seed 202,
then 303. One full seed pass gives a ranking early if the session or the usage limit ends mid-way.
Score every run on `recall/eval/` and log one JSON line per evaluation. The plan estimates about
6 hours for all ten arms at three seeds (0.15 to 0.3 hours a run; an estimate, not measured).

Nothing yet drives a whole R0 run: the engine has the readers (`BakeoffStream`, `read_recall_set`)
and `train_steps`/`evaluate`, so Claude Code will write a small driver for the arm table,
seeds, checkpoints every 30 minutes and the results log.
