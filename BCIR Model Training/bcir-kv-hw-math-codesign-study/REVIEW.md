# Codex review of Modular-AI #257

Reviewed the eight source files, build and evaluation paths, archived metrics,
figures, and file inventory at `0f12f9d6a302ffae5932adb40025ba15ca089180`.
This revision leaves the original results and figures byte-for-byte intact.
Use the following qualifications in place of conflicting claims in the
historical paper or PR description.

| Priority | Original location and trigger | Consequence and repair |
|---|---|---|
| P1 | `stage3_posthoc_kv_and_transmla.py` quantizer, lines 240–277 | Full-window channel extrema and variance include answers when scoring earlier tokens. The archived low-bit 3A numbers are offline reconstructions. Compute append-time prefix statistics and outlier sets. The simulation retains per-append scales and the static last-64 experiment knows the planned window length. Neither measures a packed streaming implementation. |
| P1 | Same file, GQA budget loop, lines 465–579 | SVD and merged keys altered already-computed prefix states. ConflictCut also mutated a shared group for the next head. Restore original prefill outputs and use per-head copies. Record realized token counts or SVD rank for every window and layer. A requested 12.5% uniform budget retains 24 of 128 (18.75%) after flooring and alignment. Per-head selections do not prove shared-cache savings. |
| P1 | `bcir_kv_hw_bench.c` tiered kernel, lines 1391–1471 | Signatures started four tokens before their pages, the partial tail vanished, early threshold ties displaced better pages and the affine key offset canceled only within the cold partition. Use a full hot first page, aligned landmarks, a fixed tie quota and the offset in the partition merge. Treat prior tiered timing and quality as superseded. |
| P1 | `bcir_kv_train_cli.c` decode benchmark and trainer | Repeating 32 positions bypassed positional and recurrent history. Old rates measure cache occupancy on a synthetic trace. New runs consume every synthetic prompt token in order, time serial prefill separately, then feed back argmax at B=1. Teacher-forced accuracy still uses batched forward. Checkpoints contain weights and step only. |
| P1 | CLI argument, corpus and recall readers, engine checkpoint loader | Missing argv, zero windows, batch above 64, invalid indices, malformed geometry and missing evaluations could crash or yield plausible metrics. Bound the study shapes and IDs, check coverage and finite results, refuse partial inputs and failed writes. Use only trusted local study data and native ABI checkpoints. |
| P2 | `build_kv_datasets.py` lines 95 and 125 | The historical ordered T1024 task copied 127 symbols. Keep that as fixed127, require a separate 511-symbol row, check task headers and score counts. Remove duplicate byte-identical documents across roots before splitting and pin document digests. This does not exclude near-duplicates. |
| P2 | Hardware harness, verification and reporting | Tiered runs used one thread. Report thread count, modeled payload bytes and explicit target assumptions. Isolate worker accumulators, require affinity and worker startup, compare optimizer state, check window stride against C, require seed coverage and keep parity checks active under Python -O. |

## Recheck

Use a clean working copy of this folder for regenerated results. Set
`BCIR_ROOT` to the BCIR checkout and `BCIR_KV_WORK` to a scratch directory.
The optional `BCIR_ASM_LIB` selects the shared library. In this folder run

```sh
R="$BCIR_ROOT/runtime/c"
gcc -std=c11 -O3 -march=x86-64-v3 -ffp-contract=off -I"$R" \
  src/bcir_kv_train_cli.c src/bcir_kv_codesign_engine.c \
  "$R/bcir_tensor.c" "$R/bcir_asm_avx2.c" -lm -pthread -o "$BCIR_KV_WORK/cli"
"$BCIR_KV_WORK/cli" verify "$BCIR_KV_WORK/check.json"
gcc -std=c11 -O3 -march=x86-64-v3 src/bcir_kv_hw_bench.c -pthread -lm -o "$BCIR_KV_WORK/hw"
"$BCIR_KV_WORK/hw" "$BCIR_KV_WORK/probe.json"
KV_CLI="$BCIR_KV_WORK/cli" KV_MODEL="$BCIR_KV_WORK/model" python3 -OB src/test_review.py
```

For the optional model check, generate the R0 inputs with
`build_kv_datasets.build_recall_sets` and the bake-off recall generator,
then run the CLI with `train_recall A1_GQA_B0 101 TRAIN_RCL EVAL_DIR 1 2 0.001 MODEL OUT_JSON`.
Use the resulting MODEL as KV_MODEL.

Local review used Linux x86-64, AMD EPYC 9V74 and BCIR `097ffa485`.
All seven arms passed. Minimum gradient cosine was 0.9999951, maximum
prefill versus decode error 8.34e-7 and all determinism mismatch counts
zero. The one-step A1 smoke exercised both copy lengths and full 4096
prefill. The CPU harness emitted 93 measurements. These checks qualify
the runner only. The original Xeon timing, multi-seed training panel and
checkpoint-dependent post-hoc quality study require fresh runs before
using revised scores for promotion. The archive contains no original
weights. Envelope projections remain estimates.
