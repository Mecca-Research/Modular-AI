# Reproducing the Intel Phase 2 study

Use a clean, disposable BCIR checkout at `a219d5891e28044dad4c4f8190e7e760a38c03ee` and an absolute
`DATA` pointing to this Modular AI checkout. Keep the adjacent Phase 1,
semantic, language and Unicode study directories. The artifacts are
immutable on the publication branch. Use a separate copy when measuring.
The protocol and source split were registered in Modular AI commits
`31d1fef6` and `d41e8f22`. Preserve the previous release for comparison.

## Portable verification

Run from BCIR. The first audit uses the Git tree to check sparse checkpoint
IDs. Present weight files are also hashed. It does not invoke native code.
The audit checks released records and their internal consistency. Only
the sealed replay can independently reproduce private item-level traces.

~~~sh
export MKL_CBWR=COMPATIBLE OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
U="$DATA/BCIR Model Training/Unicode Language Processing"
S="$U/bcir-semantic-generalization"
F="$U/bcir-intel-phase2"
python "$F/check.py"
python -m unittest discover -s database/tests
python database/assemble.py "$DATA/coding" --stage
python "$F/service.py" public build/phase2
~~~

The open reader stage uses CPU Torch, NumPy and safetensors. Non-Linux
hosts take the portable path. The Linux native scan requires a C11
compiler. The warehouse workflow audits the original Phase 1 toolkit at
its own commit. The new toolkit also runs the original public replay.

## Execution and numerical experiments

The registered host exposed Linux x86-64, three vCPUs and a two-core
quota. The matched training pair was CPUs 0 and 2. Use Python 3.12.14,
NumPy 2.3.5, CPU Torch 2.8.0, safetensors 0.8.0, GNU binutils, taskset,
GCC 14.2 and the original native build. Work on a machine you control
with a private temporary directory. Run one experiment at a time. Set
`WORK` outside both repositories. Run the [HAM steps](HAM.md) separately,
including the distinct ABI 6 checkout. The origin for HB and HM and the
archived input list are in the [original L1 protocol](../bcir-semantic-generalization/REPRODUCE.md#intel-profile-and-historical-l1-schedules).
Use a second working copy for historical preparation, which writes to
the original study.

~~~sh
L="$WORK/l1"
python "$S/intel_training.py" "$L" compile
python "$S/intel_training.py" "$L" prepare --historical "$HB" "$HM"
python "$F/wedge.py" "$L" "$WORK/weights"
python "$F/wedge.py" "$L" "$WORK/weights" --peaks
python "$F/wedge.py" "$L" "$WORK/weights" --contrast
python "$F/b0_projection.py" calibrate "$L" "$WORK/router"
python "$F/b0_projection.py" train "$L" "$WORK/router"
python "$F/interference.py"
python "$F/fanout.py"
~~~

`wedge.py` uses the archived trainer unchanged. A read-only C bridge
observes the gradient and wedge buffers without invalidating the cached
gradient reduction. The second invocation is exploratory. For both
members of a seed pair it replays through one update past the last
post-prefix gradient norm above 1,000, verifies every observed loss
and norm, and saves the neighboring layers. It changes no parameters
of the original trial. The [contrast](PREFIX.md) replays the first 16 updates
and compares three gradients at the same weights on step 17. After the input contrasts, we added a separate exploratory decomposition
to the same command. [reduction.py](reduction.py) observes the final
layer-zero scratch buffers. It runs the original backward kernel and
weight reduction on copies with the original, isolated and complementary
upstream gradients. Require byte equality for both full native replays
and an equal replay on restoration. Only the summary norms and counts
are stored. The FP64 reference consumes the stored FP32 activations and
adjoints. A separate tied-row trial reassociates just two inputs on copies.
Neither experiment writes to optimizer state.

The two groups have different numbers of scale
parameters. The checkpoint [index](weights.json) stores one Git object
per unique state and reuses historical bytes for exact duplicates.

The projection experiment verifies the original object files by
relinking them and checking the original binary. GNU ld wraps the
prepacked QKV and SwiGLU forward calls in a study-only build. The
attention score, softmax, residual, down projection, loss, adjoint and
optimizer are unchanged. The baseline routes through the original
entry points. Each exact kernel is checked against ordered scalar FMA
on all shapes. The two-worker comparison times projection plus the
corresponding activation for the FFN, including dispatch but excluding
readback, verification and initial packing. The fastest development
candidate is rechecked on another tensor. A single unroll setting for
the full B0 experiment minimizes the sum of the development medians
for QKV and FF=688. This experimental route remains separate from the
per-shape confirmation and promotion rule.

The Taylor experiment alters the forward sigmoid only. It retains the
old backward function, which makes it a deliberately mismatched
approximation. Reload each checkpoint on both the measured path and
the original evaluation path. Keep different rounding experiments out
of the exactness claim. Binary identity and affinity checks intentionally
refuse a different local setup for a matched run. Use a new study ID
and compile fresh reference objects on other hosts.

## Service and transfer

Use the same sealed family bundle and numbered anchor trace described
in [Phase 1](../bcir-intel-phase1/REPRODUCE.md#original-comparison).
Set `SEALED` and `ANCHOR` accordingly. The [temporal extension](temporal-replay.md)
needs the transfer trace in the scratch directory. Timing calls run
before any held results are used for analysis. The separate operator
counts use development requests and have no effect on timing.

~~~sh
python database/warehouse.py install build/full --mode pretrained --local "$DATA/warehouse/v1"
python "$F/service.py" calibrate "$WORK/eval"
for step in time regression memory transfer temporal
do
  python "$F/service.py" "$step" "$WORK/eval" --catalog "$PWD/build/full/catalog" \
    --sealed "$SEALED" --anchored "$ANCHOR"
done
~~~

The calibration requires the same topology, flags, binary and compiler
when reused. The release compares the two plans using the same Q15
schedule. The third service arm can isolate any change in Q15 selection.
If calibration retains the prior route, the two optimized arms are
timing replicates. Report the preregistered comparison and its variation.
Warm intervals use 10,000 bootstrap draws of the 24 paired profiles, with
replacement. Tail estimates describe observed batch latency. First calls
use a newly built catalog and exclude setup. They do not evict OS caches.
Never add or multiply speed ratios from unrelated experiments.
