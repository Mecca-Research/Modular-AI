#!/usr/bin/env bash
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
source "$here/intel-env.sh"
out=${1:?working directory}
mkdir -p "$out"
export SYCL_CACHE_DIR="$out/sycl" CL_CONFIG_CPU_MAX_COMPUTE_UNITS=2
export OMP_NUM_THREADS=1
icpx -std=c++17 -fsycl -O2 "$here/primitives.cpp" -L"$ONEAPI_ROOT/ipp/latest/lib" -L"$ONEAPI_ROOT/tbb/latest/lib" -lipps -lippcore -ltbb -o "$out/primitives"
"$out/primitives"
export CCL_ROOT="$ONEAPI_ROOT/ccl/latest"
export LD_LIBRARY_PATH="$CCL_ROOT/lib/ccl/cpu/lib:$LD_LIBRARY_PATH"
export FI_PROVIDER_PATH="$ONEAPI_ROOT/libfabric/latest/lib/prov"
export CCL_ATL_TRANSPORT=ofi FI_PROVIDER=tcp CCL_WORKER_COUNT=1
mpicxx -std=c++17 -O2 "$here/collective.cpp" -L"$CCL_ROOT/lib/ccl/cpu/lib" -lccl -o "$out/collective"
timeout 90 mpirun -np 2 --bind-to none "$out/collective"
