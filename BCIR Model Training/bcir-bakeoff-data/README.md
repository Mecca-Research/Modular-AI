# BCIR architecture bake-off: data build and run instructions

This folder builds the frozen data for the BCIR architecture bake-off (plan Stage 0c) and says
how to run the bake-off on it. It holds only scripts, docs and small reference files; the data
itself (about 4-5 GB once built) is made by one command and is never committed.

| Path | What |
|---|---|
| `src/` | every build script and C file, `build_all.sh`, and `src/README.md` (the data format reference, copied into the data folder by the build) |
| `reference/manifest_2026-12-15_partial.json` | SHA-256 of every file built on 2026-12-15; a rebuild's recall sets and curated corpus must match it byte for byte |
| `reference/recall_check_2026-12-15.txt` | the recall-set checks from that build (exact oracle 100% on all 43 sets, no train/eval overlap) |
| `reference/dryrun/` | stats from a full pipeline test with WikiText-2 standing in for Wikipedia (not training data) |
| `results/r0-amx-2026-12-20/` | the Stage 0 gate and R0 (7 arms x 3 seeds) on BCIR's MIXER-EXT AMX engine, raw records and tables |
| `results/r1-lite-2026-12-24/` | the no-Wikipedia R1 data records (tokenizer, manifest, UC-8b rows), the Stage 0 rerun on that data, and R1-lite (5 arms, LR sweep and 3 seeds) on the AMX engine |

## What the build makes

- **Recall tests:** 40 evaluation sets (MQAR 8/16/32 pairs, key/value 1-8 pairs, value swap,
  query change, ordered recall and passkey up to T = 4096) and three 5M-token R0 training
  streams (seeds 101, 202, 303).
- **Curated corpus:** BCIR docs and training notes plus the `GPT Data` transcripts, cleaned and
  deduplicated, with about 1M held-out tokens.
- **Wikipedia sample:** English Wikipedia (`wikimedia/wikipedia` 20231101.en) chosen by title
  hash, about 2M held-out tokens, and WikiText-103 test (its articles are kept out of training).
- **Tokenizer:** byte-level BPE, vocabulary 8,192, `<|endoftext|>` = id 8191, trained once on an
  80/20 sample and encoded with BCIR's own `bcir_bpe.c`.
- **Training stream:** `mix/train_mix.bin`, 500M tokens, 80% Wikipedia and 20% curated by tokens,
  and one window order per seed (`mix/order_s{101,202,303}.u32`).
- **Fact probe:** 500 Wikipedia year clozes from training articles and 500 from held-out articles.
- **`manifest.json`:** SHA-256 and size of every file, the results of every check, and a list of
  anything still missing.

## Build it in Claude Code

The build needs a machine that can reach github.com (for the two pinned repos) and huggingface.co
(for the Wikipedia stage only), with gcc, git, curl, Python 3.10+ with `numpy` and `pyarrow`,
about 25 GB of free disk while the Wikipedia stage runs, and 4 GB of RAM.

1. Open a Claude Code session on `Mecca-Research/Modular-AI` (the web app or the CLI in a clone).
   In Claude Code on the web, the environment's network access has to allow huggingface.co. If
   the Wikipedia stage gets a 403 from the proxy, that host is blocked there: change the
   environment's network setting, or run the build in the CLI on your own machine.
2. Paste this prompt:

   ```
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

3. When it finishes, keep the data folder where the training runs will happen. It is about
   4-5 GB: the training stream is 1 GB (500M uint16 tokens), the Wikipedia text about 2 GB and
   the shards about 1 GB.

The comparison in step 4 by hand:

```
python3 - <<'EOF'
import json, sys
ref = json.load(open("BCIR Model Training/bcir-bakeoff-data/reference/manifest_2026-12-15_partial.json"))
new = json.load(open(sys.argv[1] if len(sys.argv) > 1 else "/root/bakeoff-data/manifest.json"))
key = lambda m: {p: f["sha256"] for p, f in m["files"].items() if p.startswith(("recall/", "curated/"))}
r, n = key(ref), key(new)
bad = [p for p in r if n.get(p) != r[p]]
print(f"{len(r) - len(bad)}/{len(r)} reference files identical", *bad, sep="\n")
EOF
```

`MIX_TOKENS` shortens the training stream (R1 needs 100M, R2 200M, R3 500M), `THREADS` sets the
encoder threads, and `WIKI_RATE` changes the share of Wikipedia sampled (default 0.09, about
450M tokens before mixing).

Everything is deterministic: the same pinned inputs (BCIR `1d579eb5`, Modular-AI `6c5218f1`,
`wikimedia/wikipedia` 20231101.en) give the same bytes on any host, so data built in Claude Code,
on the Gemini/Antigravity Xeon or on the Codex EPYC host can be checked against each other with
the manifest.

## Run the bake-off on this data

The engine is BCIR's MIXER-EXT (ABI 6) on the AMX bf16 policy, from BCIR PR #844
(`claude/mixer-ext-amx-bf16`). It reads this data in Python:

```python
from bcir.hosted.models.mixer_ext import BakeoffStream, read_recall_set

data = BakeoffStream("DATA/mix/train_mix.bin", "DATA/mix/order_s101.u32", time=512)
tokens, targets = data.buffers(first_step=0, steps=100, batch=8)  # for train_steps
heldout = BakeoffStream("DATA/shards/wiki_heldout.bin", None, time=512)  # file order, for evaluate
recall = read_recall_set("DATA/recall/bpe/mqar16_T512.bpe.rcl")  # tokens, targets for evaluate
```

Every arm with the same seed then trains on the same windows in the same order, so seed pairs
differ only in architecture. A spec for R1 and up uses `vocab=8192, time=512, batch=8`
(4,096 tokens per step). BCIR's report `docs/research/BCIR_MIXER_EXT_AMX_PORT_2026-12-14.md`
has the same steps under "Running the bake-off on this engine".

Run order, from the bake-off plan:

1. **Stage 0 gates.** Finite-difference gradients pass for every arm; 1 vs 4 threads give
   identical bits; after 1,000 steps from the same weights on the same data, the GQA arm's
   average train loss over the last 50 steps is within the dense trainer's own gap between its
   BF16 and FP32 runs, measured on that data that day; and it runs at 90% or more of the dense
   trainer's speed, the two run one after the other, with the FP64 guard off. (This loss limit
   replaced the plan's fixed 1e-3 nats on 2026-12-22.) The GQA arm passes: on 2026-12-16 its gap
   was 0.008 nats against the dense trainer's own 0.012, at 91-93% speed on two hosts
   (`results/r0-amx-2026-12-20/stage0-gate/`, stand-in data). Build the missing arms (G1
   Keyed-Wedge, R3 scalar-decay, W1 DeltaProduct) with the same gates.
2. **Data.** Build and check it as above.
3. **Host record.** On the host of the day, write `lscpu`, cores, caches, RAM, compiler and the git
   commits of BCIR and this repo, run the peak probe, and re-measure each arm's tok/s. Rankings
   are compared only within one host.
4. **R0, synthetic recall.** About 1M parameters (d 128, 4 layers), 5M tokens from
   `recall/r0_train/r0_train_T256_s<seed>.rcl` (context 256), 10 arms x seeds 101, 202, 303,
   scored on `recall/eval/`. Keep an arm if its kv1 and MQAR-16 scores are both within 5 points
   of the best attention arm on the day, or if it is 1.3x as fast and within 15 points on both.
   (This rule replaced the plan's fixed kv1 >= 99% bar on 2026-12-22.) Run 2026-12-20 for the
   seven built arms (`results/r0-amx-2026-12-20/`): only B0 and B1 learned recall, and the rule
   keeps B0 alone (B1's kv1 is 29 points behind).
5. **R1 learning-rate sweep.** 0.5x, 1x and 2x of 3e-4 scaled by width, 20M tokens, seed 101;
   each arm keeps its best rate.
6. **R1, proxy LM.** About 8M parameters (d 256, 6 layers), 100M tokens of `train_mix.bin`,
   seeds 101, 202, 303. Then the dense vs MoE axis on the R1 winner.
7. **R2, small LM.** About 34M parameters (d 512, 8 layers), 200M tokens, top 3-4 arms, 2 seeds.
8. **R3, confirm.** About 98M parameters (d 768, 12 layers), 500M tokens, 2 arms, 1 seed, with the
   baseline rerun on that seed.

Recipe for every LM rung: AdamW with FP32 masters, betas 0.9/0.95, weight decay 0.1, clip 1.0,
2% warmup, cosine to 10%; matched non-embedding parameters within 2%. A difference counts only
when it is larger than twice the pooled seed standard deviation and at least 0.02 nats.

At every 5% of a run's tokens, score: held-out loss and bits per byte on
`shards/wiki_heldout.bin` and `shards/curated_heldout.bin`, WikiText-103 test
(`shards/wikitext103_test.bin`), the recall sets in `recall/bpe/`, the fact probe
(`probes/fact_probe_{seen,unseen}.jsonl`: top-1 and 4-way choice by log-probability), tok/s and %
of peak, and gradient health. Write one JSON line per evaluation to the results log, and checkpoint
every 30 minutes.

The older Haswell study engine (`bcir-asm-xeon-training-study`) can read the same shards, but it
draws random offsets; to follow the seed orders its `lm` loop needs
`off = 512 * order[step * batch + b]`.
