# Reproducing Intel Phase 3

Work in a clean copy of both repositories. The exact BCIR toolkit SHA is
the first toolkit ref in [warehouse CI](../../../.github/workflows/ci.yml).
Use that BCIR root as your current directory. Preserve this folder and
its siblings in Modular AI. Run experiments in a separate copy because
the measurement programs write their observations here. An existing
native training record is a resume point, so start with an empty
`native` output directory on a fresh measurement copy.

~~~bash
export DATA=/absolute/path/to/Modular-AI
export WORK=/absolute/path/to/private/work
U="$DATA/BCIR Model Training/Unicode Language Processing"
F="$U/bcir-intel-phase3"
S="$U/bcir-semantic-generalization"
L="$WORK/l1"
mkdir -p "$WORK"
python -B -S "$F/check.py"
python -m unittest discover -s database/tests
python database/assemble.py "$DATA/coding" --stage
python -B "$F/service/paired.py" public --work "$WORK/public"
~~~

The audit checks Git blob IDs for sparse checkouts and the contents where
locally present. It verifies the previous study identity, exact proof and
trajectory constraints, floor derivatives, model and panel coverage, and
all archived file hashes. The independent reading probe has its own source
checks. The public service uses CPU Torch, safetensors and NumPy.
See the [service](service/README.md), [comprehension](comprehension/README.md)
and [StreamPack](stream/README.md) protocols for their additional inputs.
No SDK is required for the portable audit or BCIR build.

## Intel CPU installation

Use Linux x86-64 with Python 3.12, NumPy 2.3.5, binutils, GCC/G++ 14,
Open MPI with development headers, curl, dpkg-deb, the OpenCL ICD loader
and a private volume with at least 8 GiB free for the SDK and cache.
Read the [Intel component licenses and installation guide](https://www.intel.com/content/www/us/en/docs/oneapi-toolkit/installation-guide-linux/latest/overview.html)
and [archive information](https://www.intel.com/content/www/us/en/developer/articles/tool/oneapi-archive.html)
before installing. Use a **new** prefix. The CPU components come from
Intel's distribution repository, with 33 pinned .deb digests in
[oneapi.lock.json](oneapi.lock.json). The OpenVINO CPU wheel and its two
support packages are version pinned. Use an existing NumPy install.
No drivers, debugger, GPU toolkit, IDE, or system packages are replaced.
The packages remain subject to their own licenses. No SDK binaries are
included in the study.

~~~bash
export KIT="$WORK/kit"
python "$F/install_intel.py" "$KIT" "$WORK/archives"
python "$F/install_intel.py" "$KIT" "$WORK/archives" --check
(
    source "$F/intel-env.sh"
    icx --version
    sycl-ls
    python -c 'import openvino as ov; print(ov.__version__, ov.Core().available_devices)'
)
taskset -c 0,2 bash "$F/companions.sh" "$WORK/sdk"
~~~

The companion tests compare exact signed 64-bit scores through
[IPP](https://www.intel.com/content/www/us/en/developer/tools/oneapi/ipp.html)
with [oneTBB](https://www.intel.com/content/www/us/en/developer/tools/oneapi/onetbb.html),
[oneDPL](https://www.intel.com/content/www/us/en/developer/tools/oneapi/dpc-library.html)
and a SYCL CPU kernel. [oneCCL](https://www.intel.com/content/www/us/en/developer/tools/oneapi/oneccl.html)
uses two local MPI processes. These are integration tests. Network
scaling and accelerator performance require their own experiments.

## Full training

Use the [historical preparation instructions](../bcir-intel-phase2/REPRODUCE.md#execution-and-numerical-experiments)
to obtain the original HB and HM checkouts. Use the same base compiler,
source digests, Python, NumPy and CPU-only dependencies. Preserve the
historical binary, including the object files needed to relink the
measurement builds. Run each heavy measurement alone. The original
study used logical CPUs 0 and 2 under a two-core quota. The primary
replay refuses a mismatched topology, original binary or input digest.

~~~bash
export MKL_CBWR=COMPATIBLE MKL_NUM_THREADS=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
python "$S/intel_training.py" "$L" compile
python "$S/intel_training.py" "$L" prepare --historical "$HB" "$HM"
python "$F/matched.py" "$L" "$WORK/matched"
python "$F/matched.py" "$L" "$WORK/fresh" --fresh
python -B "$F/replica.py"
(
    source "$F/intel-env.sh"
    export MKL_CBWR=COMPATIBLE OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
    for stage in build calibrate train
    do
        python "$F/native.py" "$stage" "$L" "$WORK/native"
    done
    python "$F/pitch.py" "$WORK/native"
    python "$F/pitch.py" "$WORK/native" --sweep
)
~~~

The short B0 replay only needs GCC and NumPy. The compressed
[b0-train.npz](b0-train.npz) stores 960 sequences × 257 uint16 IDs
for each seed. Each pair of overlapping 256-token views is cast to
uint32 and checked against the [original window commitments](../bcir-intel-phase1/training).
These sequences came from the public historical BCIR and GPT training
split. There are no evaluation items in this file. Run the following
command with the frozen release and the archived v3 engine sources.
The replay tests the exact projection and complete updates under a
different host or compiler. It reports historical drift independently
of any difference between the three local routes.

~~~bash
python -B "$F/second.py"
~~~

## Full model inference

Supply the verified six-layer B0 seed-101 checkpoint at
`$L/checkpoints/l1/L1_BCIR_v3_B0_GQA_st120_s101.amixckpt`.
The [weight index](weights.json) identifies the exact archived file.
Preserve the BPE encoder built by the original corpus preparation.
Allow an additional 2 GiB for temporary logits and packed buffers.

~~~bash
(
    source "$F/intel-env.sh"
    python "$F/platforms.py" "$L" "$WORK/native" --smoke
    python "$F/platforms.py" "$L" "$WORK/native"
)
~~~

The [Intel compiler](https://www.intel.com/content/www/us/en/developer/tools/oneapi/dpc-compiler.html)
uses [precise FP settings](https://www.intel.com/content/www/us/en/docs/dpcpp-cpp-compiler/developer-guide-reference/2025-1/fp-model-fp.html)
with implicit contraction disabled. Explicit FMA intrinsics remain.
GCC compiles the common trainer and glue. ICX and GCC compile the two
K_BCIR units separately. The vendor adapters use row-major FP32
[oneMKL SGEMM](https://www.intel.com/content/www/us/en/docs/onemkl/developer-reference-c/2025-0/cblas-gemm-001.html)
and [oneDNN SGEMM](https://github.com/uxlfoundation/oneDNN/blob/main/include/oneapi/dnnl/dnnl.h)
for all 43 dense projections in one forward pass. These APIs accept
unpacked transposed weights. A separate [OpenVINO CPU](https://docs.openvino.ai/2025/openvino-workflow/running-inference/inference-devices-and-modes/cpu-device.html#inference-precision-hint)
graph sets and reads back the FP32 hint. It uses one stream and two
inference threads. Each process has two allowed CPU IDs. Operator
fusion, activation approximations, layout conversion and library thread
pools can differ. Treat this as a comparison of the implemented routes.
