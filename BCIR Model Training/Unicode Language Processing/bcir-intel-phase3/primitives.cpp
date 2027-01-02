// Extra oneAPI probes on the same signed 128-coordinate score.
// OpenVINO, oneMKL and oneDNN B0 comparisons live in platforms.py.
#include <oneapi/tbb/global_control.h>
#include <oneapi/tbb/parallel_for.h>
#include <oneapi/dpl/execution>
#include <oneapi/dpl/algorithm>
#include <ipp.h>
#include <sycl/sycl.hpp>
#include <cstdint>
#include <cstdio>
#include <numeric>
#include <vector>

int main() {
    constexpr int d=128, n=8197;
    tbb::global_control threads(tbb::global_control::max_allowed_parallelism,2);
    std::vector<Ipp16s> table(n*d),query(d);
    std::vector<Ipp64s> truth(n),ipp(n),dpl(n),device(n);
    std::vector<int> index(n);
    std::iota(index.begin(),index.end(),0);
    for (int k=0;k<d;++k) query[k]=(k*1013%65536)-32768;
    for (int i=0;i<n;++i) for (int k=0;k<d;++k) {
        table[i*d+k]=((k*213+i*191)%65536)-32768;
        truth[i]+=Ipp64s(table[i*d+k])*query[k];
    }
    tbb::parallel_for(0,n,[&](int i) {
        if (ippsDotProd_16s64s(table.data()+i*d,query.data(),d,&ipp[i])!=ippStsNoErr)
            std::abort();
    });
    oneapi::dpl::transform(oneapi::dpl::execution::par,index.begin(),index.end(),dpl.begin(),[&](int i) {
        Ipp64s sum=0;
        for (int k=0;k<d;++k) sum+=Ipp64s(table[i*d+k])*query[k];
        return sum;
    });
    if (truth!=ipp || truth!=dpl) return 1;
    std::puts("oneTBB + IPP and parallel oneDPL match 8197 signed 64-bit scores");
    sycl::queue queue{sycl::cpu_selector_v};
    {
        sycl::buffer<Ipp16s> x(table.data(),sycl::range<1>(table.size()));
        sycl::buffer<Ipp16s> q(query.data(),sycl::range<1>(d));
        sycl::buffer<Ipp64s> y(device.data(),sycl::range<1>(n));
        queue.submit([&](sycl::handler& h){
            auto a=x.get_access<sycl::access_mode::read>(h);
            auto b=q.get_access<sycl::access_mode::read>(h);
            auto c=y.get_access<sycl::access_mode::write>(h);
            h.parallel_for(sycl::range<1>(n),[=](sycl::id<1> id){
                Ipp64s dot=0;
                for (int k=0;k<d;++k) dot+=Ipp64s(a[id[0]*d+k])*b[k];
                c[id]=dot;
            });
        }).wait_and_throw();
    }
    if (truth!=device) return 2;
    std::printf("SYCL CPU %s matches 8197 signed 64-bit scores\n",
        queue.get_device().get_info<sycl::info::device::name>().c_str());
}
