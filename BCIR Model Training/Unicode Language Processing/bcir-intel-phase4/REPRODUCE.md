# Replaying Intel Phase 4

Start in the BCIR root at the toolkit revision pinned by the warehouse
workflow. Keep the warehouse study folders together. A full checkout can
be several gigabytes. Use the sparse paths in the workflow to audit
without downloading all model states. The Git tree must include the
archived checkpoint blob IDs.

~~~bash
export DATA=/absolute/path/to/Modular-AI
export WORK=/absolute/path/to/empty-scratch
U="$DATA/BCIR Model Training/Unicode Language Processing"
F="$U/bcir-intel-phase4"
P="$U/bcir-intel-phase3"
S="$U/bcir-semantic-generalization"
L="$WORK/l1"
M="$WORK/b0"
mkdir -p "$WORK"
python -B -S "$F/check.py"
python -m unittest discover -s database/tests
~~~

The portable audit verifies trajectory commitments, schedule selection,
inference coverage, packed-weight reuse, label and evidence controls,
StreamPack and the derived tables. Timings are observations, never CI
requirements. A second x86-64 Linux host with GCC, Python 3.12 and NumPy
2.3.5 can compare all 120 B0 updates on all three seeds. No SDK is
needed for that test.

~~~bash
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 python -B "$F/second4.py"
~~~

An unsupported host reports a skip. A qualifying host reports CPU
identity, virtualization, actual pair, routes, checkpoint and trajectory
digests, timing and scheduler statistics. If user-mode hardware counters
are permitted, it records cycles, instructions and cache misses with
running and enabled times. An AVX2-only guest takes tier 1 with a
one-iteration unroll. Use a physical Haswell-EP and a dedicated contemporary
Intel server for hardware-specific claims. Inspect dedicated counters for
effective frequency, DTLB, L1D, L2 and memory controller traffic separately.
Record model-specific event definitions and scaling before comparing hosts.

## Rebuilding the primary records

Use disposable copies for all runs that write into the study. Keep the
published originals as references. Follow [Phase 3 setup](../bcir-intel-phase3/REPRODUCE.md)
for the exact Intel packages, compiler, historical source checkouts
`HB` and `HM`, v3 engine and input preparation. Use a private scratch
volume with room for the SDK, corpus, reference logits and checkpoints.
The pinned kit includes ICX, oneDNN, oneMKL and the OpenVINO CPU plugin.
There is no vendor download in the core build. Set `KIT` to the extracted
installation prefix. Keep the two workers on logical CPUs 0 and 2 of the
specified Xeon guest. Serialize measurements and keep unrelated processes
idle. Use a separate work directory for each hardware configuration.

~~~bash
export MKL_CBWR=COMPATIBLE MKL_NUM_THREADS=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
export PYTHONPATH="$F:$P:$U/bcir-intel-phase2:$PWD"
python "$S/intel_training.py" "$L" compile
python "$S/intel_training.py" "$L" prepare --historical "$HB" "$HM"
python "$F/longer.py" "$L" "$WORK/longer"
(
    source "$P/intel-env.sh"
    python "$F/tune.py" build "$L" "$M"
    for v in build rawmkl onemkl onednn
    do
        python "$F/vendor4.py" "$L" "$M" "$v" || exit 1
    done
    python "$F/tune.py" calibrate "$L" "$M"
    python "$F/train4.py" "$L" "$M"
    python "$F/infer4.py" "$L" "$M"
)
python "$F/tables.py"
python "$F/viewer.py"
~~~

Before a fresh measurement, move the existing `inference` output folder
in the disposable copy outside the study. Individual completed inference
records, or training records with matching scratch checkpoints, are resume
points. Use the same compiler, host, source, data, libraries and plans
for a resume. The exact primary replay checks the Phase 3 binaries and
CPU topology. To port the protocol, register an independent local baseline
for the new compiler and CPU before any timing. Do not transfer a winning
schedule silently. The ordinary audit reads the published measurements.
New measurements have different timings and need a separate release.

[Vendor adapter checks](VENDOR.md), [language controls](language/README.md)
and [StreamPack replay](stream/README.md) describe the additional inputs
and coverage. The [worksheet](language/REVIEW.md) is for independent
linguistic adjudication. The study does not require network calls during
model timing.

## Supplementary measurements

Use a disposable copy of the study. Avoid modifying a published archive
in place. The source of the timing panels, exact host check, expected
corpus and precompiled Phase 3 reference are the same as above. The
following commands assume the variables and directory layout above.
Keep one benchmark active at a time. Disable competing work when
comparing latency. Clear old graph records in the disposable copy before
repeating the full graph sweep.

~~~bash
(
    source "$P/intel-env.sh"
    python -B "$F/graph4.py" "$L" "$M"
    python -B "$F/fp_cross.py" "$L" "$M"
    python -B -S "$F/graph_check.py" --write
    python -B -S "$F/fp_check.py" --write
    python -B -S "$F/graph_view.py"
)
~~~

Use the [dot-product guide](arithmetic/METHOD.md) for the x87, scalar,
FMA, wide-vector and OpenVINO comparisons. Follow [rounding](rounding/README.md)
and [recovery](rounding/RECOVERY.md) to generate the five base and two
recovery checkpoints. Keep them together in the rounding folder. A normal
temperature audit uses the seven identities in the frozen weight inventory.
The late branches fork live AdamW states and only save digests of their
outputs in the published record.

~~~bash
(
    source "$P/intel-env.sh"
    python -B "$F/temperature.py" "$L" "$WORK/rounding" fused fp32 fp16 bf16 q8_8 scaled_fp16 q8_8_ef
    python -B -S "$F/temperature.py" --write
    python -B "$F/signals/run.py" "$L" "$WORK/signals" --smoke
    python -B "$F/signals/run.py" "$L" "$WORK/signals"
    python -B -S "$F/signals/check.py" --write
    python -B "$F/adam/step.py" "$L" "$M" "$WORK/adam"
    python -B -S "$F/adam/check.py"
)
~~~

The AdamW comparison builds a study-only copy of the instrumented
trainer. The two experimental branches flatten the per-tensor work into
one set of 4,096-element tasks. The wide branch requires working AVX-512F
and FMA. Its scheduling changes do not affect the toolkit default.

## Compatibility with Gemini's merged runtime

This separate replay requires the BCIR merge object from #905 in the local
Git database. Fetch it if missing. The three replacement source files are
read from that merge. The original toolkit checkout remains untouched.
Verify the source digests in [the runner](haswell/replay.py) and use the
same compiled training adapter and panels as in the primary measurement.

~~~bash
REV=fb333e21575392525c7c83fbdfa43ea9472d1079
H="$WORK/v4"
mkdir -p "$H/src"
cp runtime/c/*.h runtime/c/bcir_decoder_train.c "$H/src/"
for unit in bcir_asm_avx2.c bcir_asm_avx2.h bcir_tensor.c
do
    git show "$REV:runtime/c/$unit" > "$H/src/$unit" || exit 1
done
(
    source "$P/intel-env.sh"
    python -B "$F/haswell/replay.py" "$L" "$M" "$H"
    python -B -S "$F/haswell/check.py"
)
~~~

See [the cross-reference](HASWELL_V4.md) for the distinct v4 training
engine, hardware, policy and workload definitions in #298. A separate
Haswell-EP host should run the independent script near the top of this
guide. Record CPU inventory, virtualization, physical core isolation,
compiler, frequency policy and observed counter availability with the
result. A forced instruction-set ceiling cannot certify the target host.

Rebuild the offline late-signal viewer with `python -B -S "$F/weak_view.py"` after regenerating the branch tables.

For the numerical isolation test, run
`python -B "$F/haswell/exponential.py" "$L" "$M" "$H"` after building
the compatibility replay. It creates two additional objects in scratch
by exchanging the single vector exponential function in the two source
trees. It probes one real update for all three seeds on all four
combinations. All other code in each runtime is fixed.
