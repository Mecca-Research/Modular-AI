# H2-A1 and H2-A2 · recall and Unicode transfer

**Four-layer GQA remains the associative recall control.** Staged H1
improved transfer on the two-choice task, while unrestricted predictions
were weaker. Neither 12-layer GQA baseline cleared 50% mean recall.
No transfer condition averaged 80% on the 20 homoglyphs. Keep the
larger ratio experiment, hardware work and 50M promotion open.

[BCIR experiment and reproduction](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/4994531c4a4f5efaba46a94effa7e163b891587f/training/tools/slm/H2_RESULTS.md) ·
[Training code](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/tree/4994531c4a4f5efaba46a94effa7e163b891587f/training/tools/slm) ·
[BCIR #853](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/pull/853) ·
[Earlier B1 study](../bcir-uc8b-b1-slm1-study/README.md)

![Recall and transfer per seed across the 48 primary fits](comparison.png)

## Run ledger

Every row uses seeds 101, 202 and 303. The 81 complete fits consist of
48 primary runs and 33 additional controls. The 24 development replays reuse
the A1 weights. The seed-71 margin selection and engineering smoke tests
are outside the fit count. The two primary grids answer separate questions.
The models used for transfer start from new weights.

| Directory | Fits | What changed | Evidence |
|---|---:|---|---|
| [calibration](calibration) | 24 | Depth 4 or 12, width 64 or 128, GQA or 3 GDN-2 layers followed by 1 NoPE-MLA | [Per seed](calibration/by_seed.csv) · [Means](analysis/calibration_means.csv) |
| [development](development) | 12 | GQA depth 12 at both widths, half the peak rate or twice the budget | [Fresh episodes](development/development.csv) · [Means](analysis/development_means.csv) |
| [transfer](transfer) | 24 + 9 | GQA and H1, off / joint / staged / staged + zero. H1 also crosses real and shuffled inputs with category supervision on and off. | [Per seed](analysis/transfer.csv) · [Means](analysis/transfer_means.csv) · [By script](analysis/by_script.csv) |
| [tokenizer](tokenizer) | 12 | Raw and UC v2 at 0.002 and 0.0035, GQA with features off | [Per seed](analysis/tokenizer.csv) · [Means](analysis/tokenizer_means.csv) |

## A1 · reproduce the control before changing the mixer

The [predeclared matrix](../bcir-uc8b-b1-slm1-study/h2-recall/calibration-plan.json)
was executed with the [original engine](https://github.com/Mecca-Research/Modular-AI/tree/7eb944250eb344d4aa719adbce5783c6d4c08fef/BCIR%20Model%20Training/bcir-uc8b-slm-vs-opt-study).
All 12 overlapping A0 runs matched trained weights, individual answers
and every non-timing update field. All six four-layer reference scores
agree with the original peer results to the displayed precision.

Each fit used 260 updates of 8 × 48 tokens, cosine decay after a 27-step
warmup, peak 0.003, AdamW with F16C block moments, weight decay 0.01
and clip 1. Each seed used the same episode streams across all arms.
Each task had 96 held-out episodes. The fourth task supplies four answers
per episode. Give all four tasks equal weight for macro recall. The
4,096-position state ratio includes history. Training used length 48.

| Shape | GQA mean | H1 mean | H1 state ratio | H1 single-ID runs |
|---|---:|---:|---:|---:|
| 4 × 64 | 48.98% | 6.75% | 7.19× | 3/3 |
| 4 × 128 | 61.76% | 6.23% | 7.39× | 3/3 |
| 12 × 64 | 23.09% | 6.75% | 7.46× | 3/3 |
| 12 × 128 | 29.60% | 5.75% | 7.53× | 2/3 |

The 4 × 128 GQA control scored 100% on single-key recall, 99.31% on
value replacement, 29.51% on four-pair recall and 18.23% on eight-pair
multi-query recall. Each deep GQA shape collapsed for one seed.
All 6,240 gradient norms exceeded 1. The [development probe](development/probe.inc)
checks answer positions, masks and next-token targets. The CSV also
reports the top-two logit margin and last ten losses per task.

On fresh episodes, replay / halved LR / doubled steps averaged 19.66% /
34.96% / 44.25% at width 64 and 29.04% / 46.07% / 45.57% at width 128.
At width 128 the halved-rate scores were 60.16%, 51.43% and 26.63%.
Test clipping and warmup independently before another deep mixer trial.

## A2 · transfer does not establish recall

The [revised peer code](https://github.com/Mecca-Research/Modular-AI/tree/edd2652209dcc70735229195ecdbd94b5df36cf0/BCIR%20Model%20Training/bcir-uc8b-slm-vs-opt-study)
is pinned separately. Both rebuilt lookup tables match its digests.
The [split](transfer/split.json) assigns 1,477 training, 471 development
and 523 test scalars by script before pair formation. The 367 skeleton
and 902 level-1 training triplets use full Unicode equivalences. The
[development sweep](transfer/selection.json) selected margin 0.50
from 0.05, 0.20 and 0.50. Identity and source eligibility remain separate.

The 8,192-token models have four layers of width 128. GQA has 1,582,464
backbone parameters and H1 has 1,570,688. The adapter and category head
add 23,936. Each fit used 80 update slots with FP32 AdamW. Joint and
off used 80 ASCII updates. Staged froze the backbone and both optimizer
moments for 16 feature-only updates, then used 64 ASCII updates with
a gate ramp from 0 to 0.25 and feature rate 0.0009. The primary study
matches total updates, with different backbone exposure and compute.
Joint applies alignment concurrently in its first 16 slots. See the
[protocol](transfer/protocol.json) and [numerical checks](transfer/probes.json).

| Backbone and condition | Clean | Accent | Homoglyph | Full-vocabulary homoglyph | Property |
|---|---:|---:|---:|---:|---:|
| GQA off | 100% | 46.15% | 50.00% | 33.33% | 30.30% |
| GQA joint | 100% | 64.10% | 60.00% | 60.00% | 51.52% |
| GQA staged | 100% | 73.08% | 65.00% | 65.00% | 57.58% |
| GQA staged + zero | 100% | 74.36% | 63.33% | 63.33% | 63.64% |
| H1 off | 100% | 53.85% | 50.00% | 16.67% | 18.18% |
| H1 joint | 100% | 52.56% | 56.67% | 40.00% | 31.82% |
| H1 staged | 100% | 75.64% | **71.67%** | 66.67% | 62.12% |
| H1 staged + zero | 100% | 67.95% | 66.67% | 66.67% | 59.09% |
| H1 staged + zero, shuffled | 78.57% | 53.85% | 41.67% | 21.67% | 24.24% |
| H1 staged + zero, no category loss | 99.21% | 92.31% | 76.67% | 63.33% | 71.21% |
| H1 staged + zero, shuffled, no category loss | 100% | 56.41% | 43.33% | 11.67% | 24.24% |

Clean and property questions offer four class labels. Accents and
homoglyphs offer two. Each seed sees the same 42 clean, 26 accent,
20 homoglyph and 22 property examples. Property examples overlap
some accent items. Staged H1 scored 14/20, 11/20 and 18/20 on homoglyphs.
The same model had 40/60 correct unrestricted label predictions.
Top-one and top-five next-byte predictions missed all 50 distinct
multibyte examples per run. Training supervised the class after a
separator. This gives little evidence of general next-token learning.

Zeroing changes only the input contribution of an unseen final UTF-8
continuation at successful causal completion. Staged and staged-zero
models produced identical weights in all six pairs. All 3,630
classification answers agreed with cached decode, with maximum absolute
logit discrepancy 0.000108. Shuffling preserves labels and completion.
Disabling category supervision retains both margin losses. Repeat the
category-loss and zeroing controls on fresh characters before selecting
an adapter. These results confer no runtime or 50M promotion.

## Exact-byte control and revised peer results

Both no-feature tokenizers selected LR 0.002 on 1,023 development
bytes after 64 updates on the same 8,191 normalized training bytes.
The five tests score 1,022, 1,022, 848, 768 and 768 target bytes.
Each span uses a space prompt followed by at most 16 bytes. The first
two sets use BCIR documents. The other three are small synthetic
challenges. The [source receipt](tokenizer/corpus.json) identifies
the original documents. These are small local controls.

| Mean bits per byte, lower is better | General | Technical | Unicode-rich | Diacritics | Homoglyphs |
|---|---:|---:|---:|---:|---:|
| Local raw, 0.002 | 4.1920 | 4.6049 | 8.6231 | 9.3911 | 9.2907 |
| Local v2, 0.002 | 4.0967 | 4.5870 | 8.5967 | 9.2846 | 9.3430 |
| Local raw, 0.0035 | 4.2310 | 4.6598 | 8.6873 | 9.4214 | 9.3441 |
| Local v2, 0.0035 | 4.1226 | 4.6253 | 8.7796 | 9.4830 | 9.5461 |

[Peer recheck](analysis/peer.json) verifies the revised 30-file manifest
and 45 run records. All nine published seed-101 training and decode
digests agree. The archived hashes establish record agreement only.
The peer checkpoint files and shards are outside the published archive.
Our fresh reload checks mutate a validation shard, test shard, each LUT,
engine metadata, corpus receipt and fitted weights. All seven substitutions
were rejected. The [review](https://github.com/Mecca-Research/Modular-AI/pull/243)
on peer finalization remains separate from this experiment.

| Archived peer BPB estimates | General | Technical | Unicode-rich | Diacritics | Homoglyphs |
|---|---:|---:|---:|---:|---:|
| R1 SLM-UC | 2.6498 | 3.4001 | 3.0538 | 4.6059 | 4.9335 |
| R1 HYBRID-H1-UC | 2.6256 | 3.3956 | 3.0451 | 4.6159 | 4.9660 |
| R2 SLM-UC | 2.6975 | 3.4428 | 3.1052 | 4.7288 | 4.9547 |
| R2 HYBRID-H1-UC | 2.7099 | 3.4487 | 3.1328 | 4.8074 | 5.0786 |

The R1 means cover three seeds and R2 covers two. We recomputed the
reported rows from the peer logs. No R1 or R2 training was repeated.
Do not pool the local exact-byte control with those larger-model estimates.

## Machine and reconstruction

[The independent replay](analysis/replay.json) repeats all 33 transfer
fits and all 12 exact-byte fits after the generators were changed to
pin LF line endings. The compiled engine, all 45 NPZ files, every
prediction and all 3,408 numerical update records matched. The published
per-step logs use the rebuilt drivers. The replay file keeps both
timing totals. These repeats add no independent seeds.

The AMD EPYC 9V74 guest exposed nine x86-64 CPUs, IDs 0–8, each reported
at 2,596.142 MHz, 10,206,448 KiB RAM, no swap and no GPU device. The
physical host topology and cgroup quota were unavailable. The two-worker
native pool ran with single-threaded OpenBLAS and OpenMP. The software
was Debian 13, Linux 6.18.64, glibc 2.41, GCC 14.2.0, Python 3.12.16,
NumPy 2.3.5 and scipy-openblas 0.3.30. Each engine receipt records CPU
flags, compiler flags, clock, affinity and input pins. Training timings
exclude evaluation, publication and model loading. The two experiments
measure different work per update.

- [A1 receipt](calibration/engine.json) · [Development receipt](development/engine.json)
- [A2 receipt](transfer/engine.json) · [Tokenizer receipt](tokenizer/engine.json)
- [Checksums](SHA256SUMS) · [Offline verification](verify.py) · [Figure and tables](summarize.py)

Use an LF checkout and include the sibling A0 directory. Run the following from this
directory. Use a new external output directory for joined copies. Large
files are byte ranges of one gzip or NPZ stream, numbered from 00 in
2,800,000-byte parts. A1 weights are little-endian FP32 in the engine's
flat parameter order. A2 NPZ files hold backbone and feature arrays,
or tokenizer-control weights alone. They are inference snapshots.
Time fields depend on the machine. Aggregate CSV values are proportions
unless stated otherwise. The standard deviations use three seeds.

```bash
python3 verify.py --restore /tmp/h2-joined
python3 peer_check.py "$REVISED" > /tmp/h2-peer.json
cmp /tmp/h2-peer.json analysis/peer.json
```

For full retraining use the linked BCIR instructions. To reproduce
the development comparisons separately, run this from the matching
BCIR checkout with the initial study directory in `PEER` and the
path to this directory in `ARCHIVE`.

```bash
export PYTHONPATH="$PWD/training/tools/slm:${PYTHONPATH:-}"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
python3 "$ARCHIVE/development/development.py" --peer "$PEER" \
  --calibration /tmp/h2-joined/calibration --out build/h2-development
python3 training/tools/slm/h2_check.py --transfer /tmp/h2-joined/transfer \
  --bytes /tmp/h2-joined/tokenizer --out build/h2-analysis
```

The table data include derivatives of the [Unicode data](LICENSE-UNICODE.txt).
The source excerpts in the tokenizer control come from [BCIR](LICENSE-BCIR.txt).
The next database slice is SLM-2 eligibility and pricing. No retrieval,
driver or kernel changes are included here.
