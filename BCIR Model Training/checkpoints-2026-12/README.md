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
| `kv-hw-math-codesign-2026-12-25/` | all 24 runs (`11` R0, `11` L1, `2` K6) across `A1..A7` from PR #257 (records in `bcir-kv-hw-math-codesign-study/results/` and `bcir-grassmann-semigroup-fk-analytic-study/FULL_MODEL_RUNS.md`) | BCIR native C11 `.kvckpt` binary weights (112-byte `kv_model_cfg` header; reload in C via `bcir-kv-hw-math-codesign-study/src/bcir_kv_codesign_engine.c::kv_model_load`, or in Python via `stage3_posthoc_kv_and_transmla.py` / `stage3_q4_dht_vs_fwht.py::load_kvckpt`) |
| `grassmann-semigroup-fk-2026-12-25/` | all 16 runs (`7` R0, `7` L1 `B=8`, `2` L1 `B=4` AdamW vs Kalman-BSDE) across `A6W_IsoKV`, `A6W_Triad`, `A6W_CSD_Semigroup`, `A6W_Poisson_Kernel`, and `A6W_Hartley_Poisson` from PR #258 (records in `bcir-grassmann-semigroup-fk-analytic-study/results/` and `FULL_MODEL_RUNS.md`) | BCIR native C11 `.kvckpt` binary weights (116-byte `kv_model_cfg` header with `use_csd_semigroup`; reload in C via `bcir-grassmann-semigroup-fk-analytic-study/src/bcir_adv_math_engine.c::kv_model_load`, or in Python via `stage3_q4_dht_vs_fwht.py::load_kvckpt`; full SHA-256 table in `bcir-grassmann-semigroup-fk-analytic-study/results/full_model_runs_catalog.json`) |

Sizes: about 3.5 MB per R0-shape file, 34.5 MB for the R1-lite file, about 20 MB per memory-ablation file, 3.1 MB per R0/K6 `.kvckpt` file, and 21 MB per L1 `.kvckpt` file.
