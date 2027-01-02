// Observe the unmodified Phase 3 wrappers from the serial training caller.
// Each sample owns one row, one column and both sides of the output store.
#include "bcir_asm_avx2.h"
#include <stdlib.h>
#include <stdint.h>

enum { DX, DW, VOCAB, VOCAB_DX, VOCAB_DW, RESIDUAL, N };
enum { MAX_K = 4096, SAMPLES = 42 + 42 + 3*6 + 12 };
typedef struct {
    uint32_t stage, call, index, m, n, k, i, j;
    float base, result, left[MAX_K], right[MAX_K];
} sample;

static sample taken[SAMPLES];
static unsigned step, used, counts[N];

void begin_capture(unsigned number) {
    step = number;
    used = 0;
    for (unsigned id = 0; id < N; ++id) counts[id] = 0;
}

sample *end_capture(void) {
    step = 0;
    return used == SAMPLES ? taken : NULL;
}

// Historical weights are packed by K block, then by 16-column strip.
static size_t block(size_t k) {
    const size_t b = BCIR_MM_KBLOCK, u = BCIR_MM_KBLOCK_UNROLL;
    return k >= 2*b ? b : k > b ? ((k/2 + u - 1)/u)*u : k;
}

static unsigned collect(unsigned id, size_t m, size_t n, size_t k,
                        const float *x, const float *w, const float *base) {
    unsigned first = used;
    if (!step) return first;
    unsigned call = counts[id]++;
    int dw = id == DW || id == VOCAB_DW;
    unsigned copies = id >= VOCAB && id <= VOCAB_DW ? 6 : 1;
    if (!m || !k || k > MAX_K || !n || n%16 || used + copies > SAMPLES) abort();
    for (unsigned ix = 0; ix < copies; ++ix) {
        sample *s = &taken[used++];
        s->stage = id;
        s->call = call;
        s->index = ix;
        s->m = m;
        s->n = n;
        s->k = k;
        // Frozen before collection. No selection on input or output values.
        s->i = (73*step + 107*call + 19*id + 353*ix) % m;
        s->j = (37*step + 181*call + 23*id + 67*ix) % n;
        s->base = base ? base[s->i*n + s->j] : 0.0f;
        for (size_t p = 0; p < k;) {
            size_t len = block(k-p);
            for (size_t z = 0; z < len; ++z) {
                size_t a = p+z;
                s->left[a] = dw ? x[a*m+s->i] : x[s->i*k+a];
                s->right[a] = dw ? w[a*n+s->j] :
                    w[p*n + (s->j/16)*16*len + z*16 + s->j%16];
            }
            p += len;
        }
    }
    return first;
}

static void finish(unsigned first, const float *out) {
    for (; first < used; ++first) {
        sample *s = &taken[first];
        s->result = out[s->i*s->n+s->j];
    }
}

#define MM bcir_tensor_pool *pool,int ta,size_t m,size_t n,size_t k,float alpha,const float *x,const float *b
#define DWARGS bcir_tensor_pool *pool,int ta,int tb,size_t m,size_t n,size_t k,float alpha,const float *x,const float *b,float beta,float *out,double *sq
void original_mm(MM,float,float *);
void original_residual(MM,const float *,float *);
void original_dw(DWARGS);

void __wrap_bcir_asm_avx2_mm_kblock_prepacked_pool(MM,float beta,float *out) {
    if (ta || alpha != 1 || (beta != 0 && beta != 1)) abort();
    unsigned id = n == 4096 ? VOCAB : k == 4096 ? VOCAB_DX : DX;
    unsigned pos = collect(id,m,n,k,x,b,beta ? out : NULL);
    original_mm(pool,ta,m,n,k,alpha,x,b,beta,out);
    finish(pos,out);
}
void __wrap_bcir_asm_avx2_mm_kblock_prepacked_res_add_pool(MM,const float *base,float *out) {
    if (ta || alpha != 1) abort();
    unsigned pos = collect(RESIDUAL,m,n,k,x,b,base);
    original_residual(pool,ta,m,n,k,alpha,x,b,base,out);
    finish(pos,out);
}
void __wrap_bcir_asm_avx2_mm_kblock_dw_gnorm_pool(DWARGS) {
    if (!ta || tb || alpha != 1 || beta != 1) abort();
    unsigned pos = collect(m == 4096 ? VOCAB_DW : DW,m,n,k,x,b,out);
    original_dw(pool,ta,tb,m,n,k,alpha,x,b,beta,out,sq);
    finish(pos,out);
}
