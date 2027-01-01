# Reproducing the measurements

Run inside a clean, disposable BCIR checkout at
[1413a2de](https://github.com/Mecca-Research/Binary-Correspondence-Intermediate-Representation/commit/1413a2de600a64d1c5a1a120733122c9f82c89cb).
Set DATA to the absolute path of this Modular AI checkout. The public
checks need the three neighboring evaluation studies (language only,
semantic grounding and this study). Leave the original archive read-only
and use a second copy for any commands that write results. The release
manifest checks original bytes, including machine-dependent timings.

## Public evaluation

The first audit only needs Python. To repeat execution use the same
environment as the semantic study (Linux x86-64, Python 3.12.14, CPU
Torch 2.8.0, NumPy 2.3.5 and safetensors 0.8.0). A fresh checkout needs
coding for assembly and warehouse/v1 for rebuilding the full catalog.

~~~sh
export MKL_CBWR=COMPATIBLE OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
U="$DATA/BCIR Model Training/Unicode Language Processing"
S="$U/bcir-semantic-generalization"
python "$S/check_release.py"
python database/assemble.py "$DATA/coding" --stage
python "$S/check_release.py" --replay
python database/warehouse.py install build/full --mode pretrained --local "$DATA/warehouse/v1"
P="$PWD/build/full/catalog"
mkdir -p build/replay
python "$S/transfer.py" "$P" build/replay/dev.json build/replay/dev.gz
python "$S/retention.py" build/replay/memory.json
python "$S/projections.py" build/replay/projections.json.gz
python "$S/cache_probe.py" build/replay/cache.json.gz
python "$S/curriculum.py" build/replay/critique.json
~~~

The replay flag checks open examples on all scripts and live revisions.
The pure audit recomputes arithmetic, plan legality, digests, support
and parity from published inputs and summaries. It cannot authenticate
the original hidden text independently. The archived Intel controls
under intel/training/historical.json are compact extracts so CI does
not need the old study directories or checkpoint binaries. Its inputs
map lists original file hashes relative to BCIR Model Training.

## Sealed replay in a second copy

The public repository excludes held items and traces. An authorized
evaluator with the sealed archive can point SEALED at its extracted
directory. The previous reference trace is anchored.jsonl.gz. Read
[the fixture correction](AMENDMENT.md) first. The following commands
replace recorded results. Use an empty scratch directory for TEMP.

~~~sh
python "$S/regression.py" "$P" "$SEALED/anchored.jsonl.gz" "$S/test/regression.json" --sealed "$SEALED"
python "$S/benchmark.py" "$S/test/benchmark.json" --sealed "$SEALED"
python "$S/timing_intervals.py"
python "$S/transfer.py" "$P" "$S/test/transfer.json" "$TEMP/trace-test.gz" --sealed "$SEALED"
python "$S/retention.py" "$S/test/memory.json" --sealed "$SEALED"
python "$S/scores.py" "$S/test" "$TEMP/trace-test.gz"
python "$S/repair.py" "$P" "$SEALED" "$TEMP/repaired.gz"
python "$S/scores.py" "$S/corrected" "$TEMP/repaired.gz"
~~~

The amendment is bound to the original held trace digest. Keep the
supplied trace-test.gz unchanged. Compare semantic results and digests
separately from timings. Do not use this holdout for constructing lessons.

## Intel profile and historical L1 schedules

Use Linux on a compatible Intel host with GCC, the CPU and thread
conditions in [the addendum](INTEL_PROTOCOL.md), enough free RAM for the
HAM working arrays, and writable scratch space. Use the historical Haswell
engine, KV and AVX2 mixer studies at Modular AI commit
496cbe57b92c4ebc45af511dbcd0ba880104e511. This study leaves those files
unchanged. Include their src and results folders and the archived
checkpoints-2026-12/haswell-v3-2026-12-29/CHECKPOINTS_MANIFEST.json.
The historical corpus requires two more clean checkouts. Set HB and HM to
their absolute paths. The trainer validates the revisions, original BPE
tokenizer, byte lengths and all four binary shards.

| Variable | Repository revision | Required input paths |
|---|---|---|
| HB | BCIR 6d8c16f9a627b0afae3279017eadd6893868566b | docs/**/*.md and runtime/c |
| HM | Modular AI f0d1685dee8b9324c23592d60da7bbb8553b1c8b | GPT Data/**/*.md and BCIR Model Training/bcir-bakeoff-data/src |

~~~sh
python "$S/intel_profile.py" "$TEMP/ham"
L="$TEMP/l1"
python "$S/intel_training.py" "$L" compile
python "$S/intel_training.py" "$L" prepare --historical "$HB" "$HM"
for arch in B0_GQA WG11_gNorm_t1 MWMG_Hybrid Triad_GW_UniSLM
do
  python "$S/intel_training.py" "$L" "$arch"
done
python "$S/reload_intel.py" "$L"
python "$S/affinity.py" "$L"
~~~

Run these in sequence on a quiet machine. Leave BCIR_NO_PIN unset.
The last probe requires CPUs 0, 1 and 2 and a two-thread native pool.
Each job runs in a new process. Host libraries use one thread. The native
engine runs two. The trainer uses the published worker directly, removing
the author's environment-specific paths. The timed training window
excludes parameter matching, setup, evaluation, and checkpoint I/O.
Model binaries are written below L/checkpoints/l1. Verify the corresponding
JSON digests and reload scores before comparing throughput.


For the full placement confirmation only, use a fresh directory and
the same prepared inputs as the first four runs. The Linux taskset
command restricts just the new process and its workers.

~~~sh
P2="$TEMP/pair02"
mkdir "$P2"
cp -a "$L/data" "$L/features.npy" "$L/libbcir_amix_v3.so" "$L/build.json" "$L/corpus.json" "$P2/"
for arch in B0_GQA WG11_gNorm_t1 MWMG_Hybrid Triad_GW_UniSLM
do
  taskset -c 0,2 python "$S/intel_training.py" "$P2" "$arch"
done
taskset -c 0,2 python "$S/reload_intel.py" "$P2"
~~~
