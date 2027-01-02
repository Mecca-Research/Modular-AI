// Two local participants. MPI shares the oneCCL bootstrap address only.
#include <mpi.h>
#include <oneapi/ccl.hpp>
#include <cstdio>
#include <memory>
#include <vector>

int main(int argc,char **argv) {
    int provided=0;
    MPI_Init_thread(&argc,&argv,MPI_THREAD_MULTIPLE,&provided);
    int size=0,rank=0;
    MPI_Comm_size(MPI_COMM_WORLD,&size);
    MPI_Comm_rank(MPI_COMM_WORLD,&rank);
    if (size!=2 || provided<MPI_THREAD_MULTIPLE) { MPI_Finalize(); return 1; }
    {
        ccl::init();
        std::shared_ptr<ccl::kvs> kvs;
        ccl::kvs::address_type address;
        if (rank==0) {
            kvs=ccl::create_main_kvs();
            address=kvs->get_address();
        }
        MPI_Bcast(address.data(),address.size(),MPI_BYTE,0,MPI_COMM_WORLD);
        if (rank!=0) kvs=ccl::create_kvs(address);
        auto comm=ccl::create_communicator(size,rank,kvs);
        std::vector<float> src(22*256),dst(src.size());
        for (int step=0;step<12;++step) {
            for (size_t i=0;i<src.size();++i)
                src[i]=float(int(i%31)-15)*(rank? -1.0f : 1.0f)+step;
            ccl::allreduce(src.data(),dst.data(),src.size(),ccl::reduction::sum,comm).wait();
            for (float v:dst) if (v!=float(2*step)) MPI_Abort(MPI_COMM_WORLD,2);
        }
        if (rank==0) std::puts("oneCCL two-rank all-reduce matched 12 x 5632 elements");
    }
    MPI_Finalize();
}
