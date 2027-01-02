/* Study only. The same trained B0 model and non-matmul operations are
 * retained for each library. One caller, fixed CPU arena per process. */
#include "bcir_asm_avx2.h"
#include <cstdlib>
#include <cstdio>
#ifdef USE_DNNL
#include <oneapi/dnnl/dnnl.h>
#include <oneapi/tbb/global_control.h>
static tbb::global_control cap(tbb::global_control::max_allowed_parallelism,2);
#else
#include <mkl.h>
#endif
static size_t calls;

extern "C" size_t dense_calls() { return calls; }
extern "C" const char *backend_version() {
    static char text[256];
#ifdef USE_DNNL
    const auto *v = dnnl_version();
    std::snprintf(text, sizeof text, "%d.%d.%d",v->major,v->minor,v->patch);
#else
    mkl_set_num_threads(2);
    mkl_get_version_string(text,sizeof text);
#endif
    return text;
}

static void mm(size_t m,size_t n,size_t k,const float *a,const float *b,float beta,float *c) {
#ifdef USE_DNNL
    if (dnnl_sgemm('N','T',m,n,k,1,a,k,b,k,beta,c,n)!=dnnl_success) std::abort();
#else
    cblas_sgemm(CblasRowMajor,CblasNoTrans,CblasTrans,m,n,k,1,a,k,b,k,beta,c,n);
#endif
    ++calls;
}

extern "C" void __wrap_bcir_asm_avx2_mm_select_pool(
    bcir_tensor_pool *,int ta,int tb,size_t m,size_t n,size_t k,
    float alpha,const float *a,const float *b,float beta,float *c) {
    if (ta || !tb || alpha!=1) std::abort();
    mm(m,n,k,a,b,beta,c);
}

extern "C" void __wrap_bcir_asm_avx2_fused_swiglu_proj_fwd_pool(
    bcir_tensor_pool *pool,size_t m,size_t k,size_t n,const float *a,
    const float *g,const float *u,float *go,float *uo,float *hidden) {
    mm(m,n,k,a,g,0,go);
    mm(m,n,k,a,u,0,uo);
    bcir_asm_avx2_swiglu_fwd_pool(pool,m*n,go,uo,hidden);
}
