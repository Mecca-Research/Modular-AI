# Source this file for isolated oneAPI, OpenVINO and K_BCIR studies.
# KIT is the prefix containing opt/intel/oneapi and ov (a pip target).
: "${KIT:?point KIT to the extracted oneAPI installation root}"
export ONEAPI_ROOT="$KIT/opt/intel/oneapi"
export PATH="$ONEAPI_ROOT/compiler/latest/bin:$PATH"
for component in compiler mkl tbb dnnl ipp dpl ccl umf tcm libfabric; do
    home="$ONEAPI_ROOT/$component/latest"
    if [ -d "$home/lib" ]; then
        export LD_LIBRARY_PATH="$home/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    fi
    if [ -d "$home/include" ]; then
        export CPATH="$home/include${CPATH:+:$CPATH}"
    fi
done
export MKLROOT="$ONEAPI_ROOT/mkl/latest"
export PYTHONPATH="$KIT/ov${PYTHONPATH:+:$PYTHONPATH}"
export OMP_NUM_THREADS=2 MKL_NUM_THREADS=2 MKL_DYNAMIC=FALSE
export OPENBLAS_NUM_THREADS=1 OMP_DYNAMIC=FALSE OMP_WAIT_POLICY=PASSIVE KMP_BLOCKTIME=0
export MKL_THREADING_LAYER=INTEL MKL_CBWR=AUTO OMP_PROC_BIND=FALSE
export ONEDNN_DEFAULT_FPMATH_MODE=STRICT
unset component home
export OCL_ICD_FILENAMES="$ONEAPI_ROOT/compiler/latest/lib/libintelocl.so"
# Optional user-local Open MPI headers matching the installed MPI runtime.
mpi_dir="$KIT/mpi-dev/usr/lib/x86_64-linux-gnu/openmpi"
if [ -f "$mpi_dir/include/mpi.h" ]; then
    export CPATH="$mpi_dir/include:$mpi_dir/include/openmpi${CPATH:+:$CPATH}"
    export LIBRARY_PATH="$mpi_dir/lib${LIBRARY_PATH:+:$LIBRARY_PATH}"
fi
unset mpi_dir
