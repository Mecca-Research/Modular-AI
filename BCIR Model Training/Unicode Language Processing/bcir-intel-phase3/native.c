/* B0 measurement adapter. One serial caller per study process. KERN_20
 * owns the input layout, task boundaries and FP64 dW reduction order. */
#include "bcir_asm_avx2.h"
#include "bcir_intel_tiles.h"
#include <stdint.h>
#include <stdlib.h>
#include <time.h>
#include <immintrin.h>

enum { DX, DW, VOCAB, VOCAB_DX, VOCAB_DW, RESIDUAL, PREPACK, COUNT };
static unsigned routes[COUNT];
static uint64_t elapsed[COUNT], calls[COUNT];
static float *scratch;
static size_t capacity;

static uint64_t now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

uint64_t p3_begin(void) { return now(); }
static void end(unsigned kind, uint64_t start) {
    elapsed[kind] += now()-start;
    ++calls[kind];
}
void p3_prepack(uint64_t start) { end(PREPACK,start); }
uint64_t p3_read(unsigned kind, int want_calls) {
    return kind >= COUNT ? 0 : want_calls ? calls[kind] : elapsed[kind];
}
void p3_setup(const unsigned *modes, float *work, size_t size) {
    for (unsigned i=0; i<COUNT; ++i) {
        routes[i]=modes[i];
        elapsed[i]=calls[i]=0;
    }
    scratch=work;
    capacity=size;
}

typedef struct {
    unsigned tier, dw;
    size_t m,n,k,nt;
    const float *x,*b,*base;
    float *out;
    double sq[16];
} job;

/* Repeat the historical 96-row, 16-column, 6-row norm epilogue.
 * This harness requires the same AVX2/FMA CPU as the original trainer. */
static double tile_norm(const float *a,size_t n,size_t rows) {
    __m256d s0=_mm256_setzero_pd(),s1=s0;
    for (size_t r=0;r<rows;++r) {
        for (size_t j=0;j<16;j+=8) {
            __m256d lo=_mm256_cvtps_pd(_mm_loadu_ps(a+r*n+j));
            __m256d hi=_mm256_cvtps_pd(_mm_loadu_ps(a+r*n+j+4));
            s0=_mm256_fmadd_pd(lo,lo,s0);
            s1=_mm256_fmadd_pd(hi,hi,s1);
        }
    }
    __m256d v=_mm256_add_pd(s0,s1);
    __m128d p=_mm_add_pd(_mm256_castpd256_pd128(v),_mm256_extractf128_pd(v,1));
    return _mm_cvtsd_f64(_mm_add_sd(p,_mm_unpackhi_pd(p,p)));
}

static void part(void *ctx,size_t t) {
    job *j=ctx;
    size_t m=j->m,n=j->n,k=j->k;
    size_t groups=(m+5)/6;
    size_t lo=j->dw ? 6*(t*groups/j->nt) : t*m/j->nt;
    size_t hi=j->dw ? 6*((t+1)*groups/j->nt) : (t+1)*m/j->nt;
    if (hi>m) hi=m;
    if (lo>=hi) return;
    size_t a=j->dw ? lo : lo*k;
    size_t span=(hi-lo)*n;
    if (bcir_tile_update(j->tier,j->dw,hi-lo,k,n,j->dw ? m : k,
                         j->x+a,m*k-a,j->b,n*k,j->base ? j->base+lo*n : NULL,
                         span,j->out+lo*n,span)) abort();
    if (!j->dw) return;
    double sum=0;
    for (size_t u=lo;u<hi;u+=96) {
        size_t last=u+96<hi ? u+96 : hi;
        for (size_t col=0;col<n;col+=16)
            for (size_t row=u;row<last;row+=6)
                sum+=tile_norm(j->out+row*n+col,n,last-row<6 ? last-row : 6);
    }
    j->sq[t]=sum;
}

static void execute(bcir_tensor_pool *pool,unsigned kind,size_t m,size_t n,size_t k,
                    const float *x,const float *b,const float *base,float *out,double *sq) {
    int dw=kind==DW || kind==VOCAB_DW;
    size_t nt=bcir_tensor_pool_workers(pool);
    if (dw) {
        if (!scratch || capacity/n<k) abort();
        bcir_asm_avx2_pack_b_kblock_pool(pool,0,n,k,b,scratch);
        b=scratch;
        nt=(m+95)/96;
        if (nt<2) nt=2;
        if (nt>16) nt=16;
    }
    job task={routes[kind],dw,m,n,k,nt,x,b,base,out,{0}};
    bcir_tensor_pool_run(pool,part,&task,nt);
    if (sq) {
        double sum=0;
        for (size_t t=0;t<nt;++t) sum+=task.sq[t];
        *sq=sum;
    }
}

#define MM bcir_tensor_pool *pool,int ta,size_t m,size_t n,size_t k,float alpha,const float *x,const float *b
#define DWARGS bcir_tensor_pool *pool,int ta,int tb,size_t m,size_t n,size_t k,float alpha,const float *x,const float *b,float beta,float *out,double *sq
void __real_bcir_asm_avx2_mm_kblock_prepacked_pool(MM,float,float *);
void __real_bcir_asm_avx2_mm_kblock_prepacked_res_add_pool(MM,const float *,float *);
void __real_bcir_asm_avx2_mm_kblock_dw_gnorm_pool(DWARGS);

void __wrap_bcir_asm_avx2_mm_kblock_prepacked_pool(MM,float beta,float *out) {
    unsigned id=n==4096 ? VOCAB : k==4096 ? VOCAB_DX : DX;
    uint64_t start=now();
    if (routes[id] && m && k && n && !ta && alpha==1 && (beta==0 || beta==1) && n%16==0)
        execute(pool,id,m,n,k,x,b,beta ? out : NULL,out,NULL);
    else __real_bcir_asm_avx2_mm_kblock_prepacked_pool(pool,ta,m,n,k,alpha,x,b,beta,out);
    end(id,start);
}

void __wrap_bcir_asm_avx2_mm_kblock_prepacked_res_add_pool(MM,const float *base,float *out) {
    uint64_t start=now();
    if (routes[RESIDUAL] && !ta && alpha==1 && m && n && k && n%16==0)
        execute(pool,RESIDUAL,m,n,k,x,b,base,out,NULL);
    else __real_bcir_asm_avx2_mm_kblock_prepacked_res_add_pool(pool,ta,m,n,k,alpha,x,b,base,out);
    end(RESIDUAL,start);
}

void __wrap_bcir_asm_avx2_mm_kblock_dw_gnorm_pool(DWARGS) {
    unsigned id=m==4096 ? VOCAB_DW : DW;
    uint64_t start=now();
    if (routes[id] && ta && !tb && alpha==1 && beta==1 && m>=12 && n && k && n%16==0)
        execute(pool,id,m,n,k,x,b,out,out,sq);
    else __real_bcir_asm_avx2_mm_kblock_dw_gnorm_pool(pool,ta,tb,m,n,k,alpha,x,b,beta,out,sq);
    end(id,start);
}
