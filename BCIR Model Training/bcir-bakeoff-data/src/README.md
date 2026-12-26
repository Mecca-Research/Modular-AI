# BCIR bake-off data

Data for the BCIR architecture bake-off (plan Stage 0c): recall tests, the curated corpus, the
Wikipedia sample, the BPE-8192 tokenizer, pre-tokenized shards, held-out sets, the fact probe, one
data order per seed, and a manifest with the SHA-256 of every file. Everything is deterministic:
the same pinned inputs give the same bytes on any host (Claude Code, Gemini/Antigravity 2-core
AVX2 Xeon, Codex AMD EPYC). `manifest.json` says what is built and what is still missing.

## Rebuild

```
bash src/build_all.sh DATA_DIR                 # everything
bash src/build_all.sh DATA_DIR wiki tokenizer shards mix probes recallbpe manifest
```

Needs gcc, Python 3.10+, numpy, pyarrow, git, curl. GitHub for the two repos (pinned: BCIR
`1d579eb5`, Modular-AI `6c5218f1`); huggingface.co for the `wiki` stage only. About 25 GB of
free disk while the Wikipedia stage runs (one parquet file at a time), 4 GB RAM.
`MIX_TOKENS` sets the training stream length (default 500M, enough for R3; R1 needs 100M, R2 200M).

## No-Wikipedia R1 data (2026-12-24)

For hosts that cannot reach huggingface.co, two scripts build R1-lite's data from the curated corpus alone
(no network beyond GitHub; minutes on 4 cores). Records: `results/r1-lite-2026-12-24/`.

```
bpe_train curated/curated_train.txt 8192 tok/tokenizer.json        # BPE-8192 on curated train only
python3 -I src/build_r1_nowiki.py --curated curated --tokenizer tok/tokenizer.json \
    --encoder encode_shards --out r1                                  # splits, shards, stream, orders
python3 -I src/build_uc8b_rows.py --archive BCIR_853_ARCHIVE --tokenizer tok/tokenizer.json \
    --stream r1/train_nowiki.bin --out r1/uc8b                        # UC-8b fixed input rows
```

- **Split by document first.** The 28 curated held-out documents are cut into a frozen dev set and a locked
  test set (within each source, documents alternate in SHA-256 order of `r1-nowiki-v1|source|path`); training
  documents never move. Dev chooses learning rates; test is read only for the final runs.
- **Training stream.** Every training document once, in a fixed splitmix64 order (seed 20261224), each ending in
  the end-of-text id: 24,244,226 tokens, 47,352 windows of 512. A 20M-token run reads no window twice.
- **`token_bytes.u16`** gives each id's byte length, for raw-byte bits per byte.
- **UC-8b rows.** BCIR #853's feature table (UC-8b generation `g-10d1b427d12456d1`) ported to this tokenizer.
  The per-scalar codes come from #853's archive (Modular-AI `bcir-uc8b-b1-slm1-study`, `data.npz` and
  `tokenizer.json`), because rebuilding the generation reads unicode.org. The reduction reproduces all 5,748
  multi-scalar rows of #853's own table exactly. See the script's docstring for the two rules added for a
  byte-level tokenizer (zero rows for partial UTF-8; leading spaces dropped before the reduction).
- **Controls.** The same script writes the frequency-matched shuffle (#853's control) and random-sign rows on
  the same tokens at the same scale (`uc8b_random_rows.f32`, the fixed-row check).

## Layout

| Path | What |
|---|---|
| `recall/eval/*.rcl` | 40 recall test sets, 1,000 examples each (250 at T >= 2048), eval seed 20261215 |
| `recall/r0_train/*.rcl` | R0 training streams, 5M tokens each, seeds 101/202/303 |
| `recall/bpe/*.bpe.rcl` | the same eval sets in BPE-8192 ids, for language-model rungs (needs the tokenizer) |
| `curated/` | BCIR docs/specs + GPT Data transcripts: train and held-out text, document index |
| `wiki/` | Wikipedia train and held-out text, WikiText-103 test, document index |
| `tokenizer/tokenizer.json` | BPE 8,192 (HF tokenizer.json format, loads with BCIR's `bcir_bpe.c`) |
| `shards/*.bin, *.idx` | uint16 LE token ids, each document ends with the end-of-text id; uint64 LE doc offsets |
| `mix/train_mix.bin` | the 80/20 Wikipedia/curated training stream (uint16 LE) |
| `mix/order_s{101,202,303}.u32` | window order per seed (see below) |
| `probes/fact_probe_{seen,unseen}.jsonl` | 500 Wikipedia fact clozes and 500 unseen controls |
| `src/` | every script and C file used, and `build_all.sh` |

### Tokenizer

Byte-level BPE trained by `bpe_train.c` on a 200 MB sample (80% Wikipedia, 20% curated by bytes).
Ids 0-255 are the 256 bytes, 256-8190 are merges in the order learned, 8191 is `<|endoftext|>`
(the same id layout as the Haswell study's tokenizer, so the bake-off engine needs no change).
Words are split only at spaces, exactly as `bcir_bpe.c` encodes, and ties between equal pair counts
go to the lowest (left id, right id). The trainer was checked against a plain Python BPE on a
300 KB sample: all 767 merges identical. Literal `<|endoftext|>` in source text is rewritten to
`<|end of text|>` so only document ends carry the id.

### Training stream and seed orders

`train_mix.bin` interleaves documents (cut into pieces of at most 4,096 tokens, kept in order)
so that 20% of tokens are curated. The curated set is about 25-30M tokens, so at 500M tokens it
repeats 3 to 4 times; Wikipedia is never repeated.

Window `w` of the stream is tokens `[512*w, 512*w + 512]`: 512 inputs and their next-token
targets. `order_sS.u32` lists window indices in the order a trainer should read them (batch 8 =
the next 8 entries). Every arm with seed S then sees the same data in the same order. BCIR's
MIXER-EXT engine reads them with `BakeoffStream` (`bcir/hosted/models/mixer_ext.py`, BCIR PR #844).
The older Haswell study engine (`bcir-asm-xeon-training-study`) draws random offsets itself; to use
the orders it needs its `lm` loop to read `off = 512 * order[step * batch + b]`.

### Held out

- Wikipedia: about 2M tokens of articles chosen by title hash, disjoint from the training titles.
- Curated: about 1M tokens, 28 whole documents in proportion to bytes (BCIR docs and transcripts);
  any paragraph of 100+ characters that also appears in training text is removed from them.
- WikiText-103 test (raw, as published); its 60 articles and the validation articles are excluded
  from the Wikipedia sample.

### Recall tests (`.rcl`)

Header 64 bytes: `BCIRRCL1`, then u32 version, vocab, n, seq_len, task, param_a, param_b, flags,
u64 seed, 16 zero bytes. Then u16 input[n*T], u16 target[n*T] (0xFFFF = not scored), u8 kind[n*T],
u32 group[n]. `src/rcl.py` loads, checks (an exact oracle must score 100%), shows and scores them.

| Set | Lengths | What it measures |
|---|---|---|
| `mqar{8,16,32}` | T 256, 512 | multi-query associative recall (Zoology) |
| `kv{1,2,4,8}` | T 128-1024 | key/value recall with 1-8 pairs |
| `value_swap` | T 128-1024 | a key is rebound later: rebound and untouched keys, both right |
| `query_change` | T 128-1024 | pairs share the context and differ only in the queried key |
| `ordered` | T 256-4096 | recall a 16-symbol sequence in order (2x/4x training length past 1024) |
| `passkey` | T 256-4096 | five digits hidden at 10 depth bins |

Synthetic vocab 512: 0 PAD, 1 BOS, 2 EOS, 3 QRY, 4 SEP, 5 RECALL, 6 KEYIS, 7 ASK, 8-53 filler,
54-63 digits, 64-287 keys, 288-511 values. `rcl_to_bpe.py` maps each id to one whole-word BPE token.

### Fact probe

Cloze items cut just before a year in an article's lead (the year is not earlier in the prompt
or the title). Score top-1 exact and 4-way choice by log-probability (chance 25%). `seen` items come
from training articles, `unseen` from held-out articles (the floor for guessing from context).
