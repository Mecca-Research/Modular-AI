# SLM-7 training on Hebrew, Arabic and Syriac

[BCIR training code](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/blob/56c6334d0edbcf513c0863a9332daf650370a088/training/tools/slm/rtl_prealign.py)
 · [Results by seed](results/summary.json) · [Scores by pair type](scores.csv)
 · [Host specifications](environment.json) · [Inventory](manifest.json)

The [Hebrew and Arabic retrieval archive](../bcir-uc9-hebrew-arabic/README.md)
and [Syriac follow-up](../bcir-uc9-syriac/README.md) use a frozen reader.
This folder contains the separately trained SLM-7 feature models,
including all 27 final checkpoints.

## Direct SLM-7 experiment

With the correct Unicode features the alignment model classified
206/216 held-out pairs correctly across the three scripts. The shuffled
control scored 154/216 and the feature-free control scored 146/216.
All arms got every identity pair right. Excluding those pairs leaves
152/162, 100/162 and 92/162 respectively. These are repeated measures
on 24 held-out examples per script. They test the model's use of
visible character properties. They cannot establish language fluency,
recall, better retrieval or a reason to change the decoder.

| Script | Features | Pair labels / 72 | Record fields / 720 | L1 MAE | L2 MAE | L3 MAE |
|---|---|---:|---:|---:|---:|---:|
| Hebrew | Off | 51 | 161 | 0.6459 | 0.6249 | 0.7479 |
| Hebrew | Shuffled | 51 | 420 | 0.5637 | 0.6284 | 0.6892 |
| Hebrew | True | 68 | 719 | 0.5087 | 0.4883 | 0.5948 |
| Arabic | Off | 47 | 195 | 0.9920 | 0.9086 | 1.0132 |
| Arabic | Shuffled | 52 | 298 | 0.8243 | 0.7329 | 1.0220 |
| Arabic | True | 70 | 695 | 0.7136 | 0.6195 | 0.7649 |
| Syriac | Off | 48 | 223 | 0.2169 | 0.6203 | 0.7305 |
| Syriac | Shuffled | 51 | 492 | 0.2834 | 0.5884 | 0.6079 |
| Syriac | True | 68 | 718 | 0.2390 | 0.4300 | 0.4195 |

MAE is mean absolute error in edit distance at each of three collation
levels. In Syriac, removing the features gave the lowest primary error.
Keep that control. Each record head reconstructs a field available to
the true-feature arm, so its accuracy measures consistency.

The experiment used each script's first cumulative generation. Within
each script, order NFC-stable characters by SHA-256 of the UTF-8 spelling.
Split 20 training and six held-out letters before drawing partners.
Pair each letter with itself, the next letter in its split, a mark of
the same script and a Latin lowercase letter. The two splits also have
disjoint marks and Latin letters. A positive label requires the same
broad category and script. No case pairs occur. Each split is balanced.

Each of seeds 101, 202 and 303 started three matched direct fits of the
width-32 SLM-7 model. Each fit used 64 full-batch AdamW steps on 80 pairs.
All 27 resumed from step 32 in fresh models and optimizers with identical
remaining losses, gradient norms, final tensor digests and optimizer
moments. Reloading the saved weights also reproduced each model digest.
No passage or retrieval answer trained the model. No router was fitted.

As a regression control, the UC-8b seed-101 direct true-feature run on
this host gave identical training records with the original and revised
code. Both scored 128/128 on the original split. The earlier AMD archive
has a different floating-point tensor digest. The largest absolute
difference in held-out distance predictions was 5.96 × 10⁻⁷. Exact
resume here applies to the same training environment.

## Files and replay

- [Hebrew](results/Hebr), [Arabic](results/Arab), and [Syriac](results/Syrc)
  each have a `targets.json` with scalar IDs, Unicode code points, target
  labels, three collation distances, skeleton equivalence and generation
  pins. The first 80 pairs are the fit split.
- Per-seed JSON files hold the recipe, losses, gradient norms, ledger,
  optimizer digest and predictions. Matching `.safetensors` files contain
  the final weights. The step-32 resume checks use in-memory checkpoints.
  To restore final weights, use the same generation and recreate the
  static input tables with `rtl_prealign.prepare`. The transfer archive
  also contains the [tokenizers and feature tensors](../bcir-uc9-syriac/results).
- The [Latin check](control.json) compares [the local control](latin-101-true-direct.json)
  against the [earlier archived run](../bcir-offline-rag-slm67/prealign/101-true-direct.json).
  The original BCIR code was `7142692c917e3d0c2b4da789210a46b83c972584`.
  The revised code is `56c6334d0edbcf513c0863a9332daf650370a088`.

Run `python3 verify.py` here. It needs only Python's standard library.
The verifier checks file hashes, pair splits, scores, distances, ledger
links and each tensor digest. To repeat training, check out the revised
BCIR commit and use the software in [environment.json](environment.json).
Start in this archive, with BCIR and Modular-AI in sibling folders.

```sh
HERE="$PWD"
cd ../../../Binary-Correspondence-Intermediate-Representation
export MKL_CBWR=COMPATIBLE OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
PYTHONPATH=.:training/tools python3 training/tools/slm/rtl_prealign.py build/rtl-repeat
python3 "$HERE/verify.py" --replay build/rtl-repeat
```

The optional replay compares every byte. A different CPU or numerical
library can yield the same decisions with different floating-point weights.
