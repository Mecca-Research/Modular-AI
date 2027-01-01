# Staged Unicode transfer on 96 fresh questions

Four-layer GQA stays the recall reference from [H2-A1 and A2](https://github.com/Mecca-Research/Modular-AI/tree/9ef70a76ba9debf8a286998fe30b7dd61bb3dd36/BCIR%20Model%20Training/bcir-h2-a1-a2-study).
The 61.76% recall measurement comes from that study. Here we trained
12 new models and tested two inference settings per checkpoint, without
retrieval. None reached 80% on the new skeleton or primary-weight
tasks. Keep tuning the staged inputs separately from database evaluation.

## Experiment

Each of three fresh seeds (404, 505 and 606) pairs a 4 × 128 GQA
transformer (B1) with a 4 × 128 hybrid (H1, three GDN-2 blocks and one
NoPE-MLA block). Each learns the two margin objectives with and without
the category term. The backbone stays frozen for 16 prealignment steps.
The next 64 ASCII batches use a ramp to 0.25 over 16 updates and a
feature rate of 0.0009 at a backbone rate of 0.003. Margin 0.5 is fixed
from H2-A2. All fits share the same seed-specific frames across conditions.
The two evaluation modes either keep the continuation input or zero
its embedding at scalar completion. All weights are identical within
each keep/zero pair. The tied output head stays intact.

Each of two tasks uses 24 characters per label. The labels correspond
to the ASCII ranges a–m and n–z. We used complete UTS #39 skeletons or
UCA primary sequences, hash-ordered the eligible two-byte left-to-right
characters below U+0590, excluded all old questions, and reserved the new
96 before creating the training and development triples. Every fit
started from scratch. A character can have occurred in older experiments.
Three seeds repeat the same item set. The small holdout limits inference
about other scripts or natural text.

## Measured accuracy

Percentages use 144 judgments per task per row. Each cell gives
two-choice accuracy followed by the same answer's accuracy over the
entire 8,192-token vocabulary. Raw numerators are in [summary.csv](summary.csv).
The old bank in each `predictions.jsonl` is a secondary diagnostic.
The new scores come only from `keep.jsonl` and `zero.jsonl`.

| Model | Category supervision | Input | Skeleton % | Primary % |
|---|---|---|---:|---:|
| B1 | Yes | Keep | 65.28 / 64.58 | 78.47 / 78.47 |
| B1 | Yes | Zero | 64.58 / 61.81 | 70.14 / 68.75 |
| B1 | No | Keep | 63.19 / 56.25 | 67.36 / 65.28 |
| B1 | No | Zero | 67.36 / 66.67 | 78.47 / 78.47 |
| H1 | Yes | Keep | 61.11 / 58.33 | 66.67 / 66.67 |
| H1 | Yes | Zero | 61.81 / 60.42 | 70.14 / 70.14 |
| H1 | No | Keep | 55.56 / 40.28 | 56.94 / 43.06 |
| H1 | No | Zero | 59.72 / 46.53 | 70.14 / 62.50 |

Zeroing helped B1 without category loss and hurt it with category loss.
Keep those factors separate in future comparisons. The H1 margin-only
advantage observed on earlier questions did not repeat. No next-byte
target reached the top five. Class-supervised transfer alone gives no
evidence of next-byte competence. Maximum cached logit drift was 0.00006676.

## Reproduction and verification

The [BCIR driver and recipe](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/codex/slm2-lookup-eligibility/training/tools/slm/H2_STAGED.md)
use the [pinned UC-8b engine](https://github.com/Mecca-Research/Modular-AI/tree/edd2652209dcc70735229195ecdbd94b5df36cf0/BCIR%20Model%20Training/bcir-uc8b-slm-vs-opt-study).
`protocol.json` binds the question bank, schedule, seeds and driver.
[engine.json](engine.json) contains the dependency hashes, compiler
options and host topology. This CPU-only VM exposed nine logical CPUs
on an AMD EPYC 9V74, 10,206,448 KiB of RAM, zero swap and no GPU.
Debian 13 ran GCC 14.2, Python 3.12.16, NumPy 2.3.5 and OpenBLAS
0.3.30. The BCIR pool used two threads, with OMP and OpenBLAS at one.

Run the independent standard-library verification from this directory.

```bash
python3 verify.py > /tmp/staged-summary.csv
diff -u summary.csv /tmp/staged-summary.csv
```

The verifier checks hashes, held-out identities, paired initial state,
backbone freeze, all 960 updates, checkpoint contents, the 2,304 fresh
answers and the accuracy counts. Each numbered checkpoint piece contains
up to 2,800,000 bytes. Concatenate the three parts in numeric order to
restore `final.npz`. Its SHA-256 is `checkpoint` in the run metadata.
These checkpoints support inference. They do not include Adam moments
for exact training resume. The BCIR and Unicode license notices are
included alongside the study.
