# Trained weights from the December 2026 AMX runs

Weights that the result records elsewhere in `BCIR Model Training/` describe but did not commit. Every run can be
rebuilt from its arm, seed and rate; these files save the retraining and let the diagnostics be re-run as they were.
Each file sits under the name of the run that wrote it.

| folder | runs | format |
|---|---|---|
| `r0b-ratio-sweep-2026-12-23/` | the five runs the R0b B1 gate diagnostic read (`PHASE_ARM_sSEED.weights`; records in `bcir-bakeoff-data/results/r0b-ratio-sweep-2026-12-23/`) | BCIR MIXER-EXT raw weights: the bytes of `weights_bytes()`, reloaded with `load_weights_bytes()` (`bcir/hosted/models/mixer_ext.py`); the tensor order is in the run's `.layout.json` |
| `mpk-pilot-2026-12-24/` | every MPK pilot run (records in `bcir-bakeoff-data/results/mpk-pilot-2026-12-24/`) | as above; needs the MPK mixer from BCIR PR #859 |
| `r1-lite-2026-12-24/` | the random-sign fixed-row check (B1rnd, seed 101) | as above, at the R1-lite shape (8.62M parameters) |
| `memory-ablation-followup-2026-12-24/` | the structured-retrieval runs of the 2026-12-24 memory follow-ups (records in `memory-ablation-4.8m-study/results/followup-2026-12-24/`) | PyTorch state files written by BCIR `tools/models/memory_ablation/train.py` |

Sizes: about 3.5 MB per R0-shape file, 34.5 MB for the R1-lite file, about 20 MB per memory-ablation file.
