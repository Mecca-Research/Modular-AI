# Reproducing Phase 1

Use a clean, disposable copy of BCIR at 5e861949aaa5d11dfb6890c252703c8ddd762df1.
Set DATA to the absolute path of this Modular AI checkout. Run commands
from the BCIR root. Use a separate copy for any step that writes new
measurements. Timing records in this release are immutable. Outputs
from another host will have different times and may select another path.

## CPU-independent audit and open examples

Keep the adjacent language-only, semantic grounding and generalization
studies available. Git needs the tree for the checkpoints, but the
weight files may be omitted in a sparse checkout. The audit verifies
the Git blob IDs and hashes the files when present. It recomputes the
score and timing summaries. It cannot independently authenticate unseen
held inputs or prove that a measurement was taken on a particular CPU.

~~~sh
export MKL_CBWR=COMPATIBLE OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
U="$DATA/BCIR Model Training/Unicode Language Processing"
S="$U/bcir-semantic-generalization"
F="$U/bcir-intel-phase1"
python "$F/check.py"
python -m unittest database.tests.test_intel_driver
python database/assemble.py "$DATA/coding" --stage
python "$F/evaluate.py" public build/phase1
~~~

Only the last command needs the CPU reader environment. We measured
with Linux x86-64, CPython 3.12.14, CPU Torch 2.8.0, NumPy 2.3.5,
safetensors 0.8.0 and GCC 14.2. The warehouse workflow also runs the
open replay on Windows via the grouped portable path. The C scan is
optional on Linux and requires a C11 compiler. CPU feature detection
limits dispatch. The public path uses only development fixtures.

## Original comparison

The sealed bundle for [the previous study](../bcir-semantic-generalization/REPRODUCE.md)
is required for these commands. Use the original test families and the
same previous regression trace. The registered amendment is applied
in memory before all 72,000 transfer items are rerun. Only aggregates
and commitments are released. Keep WORK outside the published tree.
The scratch transfer trace contains item-level outputs.

~~~sh
python database/warehouse.py install build/full --mode pretrained --local "$DATA/warehouse/v1"
mkdir -p "$WORK/eval"
python "$F/evaluate.py" calibrate "$WORK/eval"
taskset -c 2 python "$F/probes.py"
python "$F/request_pool.py"
for step in time regression transfer memory score
do
  python "$F/evaluate.py" "$step" "$WORK/eval" --catalog "$PWD/build/full/catalog" \
    --sealed "$SEALED" --anchored "$ANCHOR"
done
taskset -c 2 python "$F/unroll.py"
python "$F/attribution.py"
~~~

The supplemental probes require a matching Intel Linux guest.
Choose an allowed CPU for the isolated microstudy. It compiles an
experimental shared object for that host and inspects it with objdump.
It requires AVX-512 VNNI, BW and VBMI2. Do not copy the binary between
machines. The pool experiment times two simultaneous service streams
on different catalogs. The timed reader benchmark is a separate
single-stream replay. Calibration and harness initialization are outside
the timed warm calls. See [the protocol](PROTOCOL.md) for treatment order.

## Matched native L1 training

Use the historical files listed in the
[original replication instructions](../bcir-semantic-generalization/REPRODUCE.md#intel-profile-and-historical-l1-schedules).
Use historical checkouts HB and HM at the stated revisions. Also retain
the KV, AVX2 mixer and Haswell v3 source directories from Modular AI.
Use the exact reference compiler environment. The script verifies the
trainer binary, features, tokenizer, lengths, four shards and historical
inputs before launch. On another compiler, establish a new paired
baseline with a new identity in a separate study. Do not replace the pins.

~~~sh
L="$WORK/l1"
python "$S/intel_training.py" "$L" compile
python "$S/intel_training.py" "$L" prepare --historical "$HB" "$HM"
for arch in B0_GQA WG11_gNorm_t1 MWMG_Hybrid Triad_GW_UniSLM WG11_unscaled
do
  python "$F/training.py" "$L" "$WORK/weights" "$arch"
done
python "$F/summary.py"
~~~

The historical preparation scripts also write into the neighboring
study. Run in a second copy and preserve the published reference. A
matched replication needs the three-CPU topology and two-worker pool
in [the study](README.md). The public audit checks the archived
times without asserting a CI speed target. Each driver checkpoint
is loaded into a fresh model, including vocabulary features when
applicable. See [the index](weights.json) for archive paths relative
to Modular AI, file sizes, SHA-256 and Git IDs. The final files cover
15 distinct parameter sets. Paired default files are byte-identical.
Only the 11 new parameter sets need additional storage.

## Execution notes

The held runner initially resolved the similarly named training
transfer module after loading the models. That step stopped before
scoring. The runner now binds the frozen evaluation source by path.
Only the completed replay was used. The profiler also missed a Python
reader wrapper, so the separate development call study uses explicit
temporary counters around each named function. All other counts agreed
with the original instrumented run. The warm timings use neither
counter implementation.
