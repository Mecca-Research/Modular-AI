/* Study-only GNU ld interposition. The original trainer, optimizer,
 * packed weights and backward pass stay unchanged. Serial experiment
 * process, one training caller. See PROTOCOL.md and the driver sources. */
#include "bcir_asm_avx2.h"
#include "bcir_intel_projection.h"
#include <immintrin.h>
#include <stdlib.h>

static unsigned mode_q, mode_f, approx;
static size_t calls[2];
void phase2_route(unsigned q, unsigned f, unsigned fast) {
    mode_q = q;
    mode_f = f;
    approx = fast;
    calls[0] = calls[1] = 0;
}
size_t phase2_count(int ff) { return calls[ff != 0]; }

/* Approximate only the forward sigmoid. For z = -|g| / log(2),
 * 2^z = 2^round(z) exp((z-round(z)) log(2)). Degree 4 Taylor
 * on [-log(2)/2,+log(2)/2]. Bound the negative tail at -150.
 * The historical adjoint is deliberately unchanged. */
__attribute__((target("avx512f,fma")))
void phase2_fast(size_t n, const float *g, const float *u, float *out) {
    const __m512 one = _mm512_set1_ps(1.0f);
    for (size_t j = 0; j < n; j += 16) {
        __mmask16 mask = n-j >= 16 ? 65535 : (1u << (n-j))-1;
        __m512 a = _mm512_maskz_loadu_ps(mask, g+j);
        __m512 b = _mm512_maskz_loadu_ps(mask, u+j);
        __m512 z = _mm512_mul_ps(_mm512_abs_ps(a),_mm512_set1_ps(-1.44269504089f));
        z = _mm512_max_ps(z, _mm512_set1_ps(-150.0f));
        __m512 k = _mm512_roundscale_ps(z,_MM_FROUND_TO_NEAREST_INT|_MM_FROUND_NO_EXC);
        __m512 r = _mm512_mul_ps(_mm512_sub_ps(z,k),_mm512_set1_ps(0.69314718056f));
        __m512 p = _mm512_fmadd_ps(r,_mm512_set1_ps(1.0f/24),_mm512_set1_ps(1.0f/6));
        p = _mm512_fmadd_ps(r,p,_mm512_set1_ps(0.5f));
        p = _mm512_fmadd_ps(r,p,one);
        __m512 e = _mm512_scalef_ps(_mm512_fmadd_ps(r,p,one),k);
        __m512 s = _mm512_div_ps(one,_mm512_add_ps(one,e));
        s = _mm512_mask_mul_ps(s,_mm512_cmp_ps_mask(a,_mm512_setzero_ps(),_CMP_LT_OQ),s,e);
        _mm512_mask_storeu_ps(out+j,mask,_mm512_mul_ps(_mm512_mul_ps(a,s),b));
    }
}

typedef struct {
    size_t m, k, n[3], workers;
    const float *x, *w[3];
    float *out[3];
    unsigned tier;
    int ff;
} group;

static void task(void *context, size_t t) {
    const group *j = (const group *)context;
    size_t i = j->m*t/j->workers;
    size_t end = j->m*(t+1)/j->workers;
    /* Stream two or three packed matrices against the same row slab. */
    for (; i < end; i += 192) {
        size_t m = end-i < 192 ? end-i : 192;
        for (unsigned p = 0; p < (j->ff ? 2u : 3u); ++p) {
            size_t n = j->n[p];
            if (bcir_project(j->tier,m,j->k,n,j->x+i*j->k,m*j->k,
                    j->w[p],((n+15)/16)*16*j->k,j->out[p]+i*n,m*n)) abort();
        }
        if (j->ff) {
            size_t n = j->n[0], b = i*n;
            if (approx) phase2_fast(m*n,j->out[0]+b,j->out[1]+b,j->out[2]+b);
            else bcir_asm_avx2_swiglu_fwd_pool(NULL,m*n,j->out[0]+b,j->out[1]+b,j->out[2]+b);
        }
    }
}

#define QKV bcir_tensor_pool *pool, size_t m, size_t d, size_t q, size_t k, size_t v, \
    const float *x, const float *wq, const float *wk, const float *wv, \
    float *oq, float *ok, float *ov
#define FFN bcir_tensor_pool *pool, size_t m, size_t d, size_t f, const float *x, \
    const float *wg, const float *wu, float *og, float *ou, float *h
void __real_bcir_asm_avx2_qkv_prepacked_fwd_pool(QKV);
void __real_bcir_asm_avx2_fused_swiglu_proj_prepacked_fwd_pool(FFN);
void __wrap_bcir_asm_avx2_qkv_prepacked_fwd_pool(QKV) {
    ++calls[0];
    if (!mode_q || d > 448) {
        __real_bcir_asm_avx2_qkv_prepacked_fwd_pool(pool,m,d,q,k,v,x,wq,wk,wv,oq,ok,ov);
        return;
    }
    group j = {m,d,{q,k,v},bcir_tensor_pool_workers(pool),x,{wq,wk,wv},{oq,ok,ov},mode_q,0};
    bcir_tensor_pool_run(pool,task,&j,j.workers);
}
void __wrap_bcir_asm_avx2_fused_swiglu_proj_prepacked_fwd_pool(FFN) {
    ++calls[1];
    if (!mode_f || d > 448) {
        __real_bcir_asm_avx2_fused_swiglu_proj_prepacked_fwd_pool(pool,m,d,f,x,wg,wu,og,ou,h);
        return;
    }
    group j = {m,d,{f,f,0},bcir_tensor_pool_workers(pool),x,{wg,wu,NULL},{og,ou,h},mode_f,1};
    bcir_tensor_pool_run(pool,task,&j,j.workers);
}
