// Independent arithmetic on extracted contiguous operand pairs.
// Compile with GCC, -march=haswell -ffp-contract=off -fno-tree-vectorize.
#include "bcir_intel_tiles.h"
#include "bcir_tensor.h"
#include <fenv.h>
#include <float.h>
#include <immintrin.h>
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

_Static_assert(LDBL_MANT_DIG == 64 && sizeof(long double) == 16, "x86 extended ABI");
#define DOT const float *a, const float *b, unsigned k, float base
#define ONCE __attribute__((noipa))

ONCE float blocked(DOT) {
    unsigned len;
    for (unsigned p=0; p<k; p+=len) {
        const unsigned q=BCIR_MM_KBLOCK, u=BCIR_MM_KBLOCK_UNROLL, left=k-p;
        len=left >= 2*q ? q : left>q ? ((left/2+u-1)/u)*u : left;
        float s=0;
        for (unsigned i=p; i<p+len; ++i) s=fmaf(a[i],b[i],s);
        base+=s;
    }
    return base;
}

ONCE float serial(DOT) {
    float s=0;
    for (unsigned i=0; i<k; ++i) s=fmaf(a[i],b[i],s);
    return base+s;
}

ONCE float separate(DOT) {
    float s=0;
    for (unsigned i=0; i<k; ++i) s+=a[i]*b[i];
    return base+s;
}

ONCE float horizontal8(DOT) {
    __m256 s=_mm256_setzero_ps();
    for (unsigned i=0; i<k; i+=8) s=_mm256_fmadd_ps(_mm256_loadu_ps(a+i),_mm256_loadu_ps(b+i),s);
    __m128 p=_mm_add_ps(_mm256_castps256_ps128(s),_mm256_extractf128_ps(s,1));
    p=_mm_add_ps(p,_mm_movehl_ps(p,p));
    return base+_mm_cvtss_f32(_mm_add_ss(p,_mm_shuffle_ps(p,p,1)));
}

__attribute__((target("avx512f,fma"))) ONCE float horizontal16(DOT) {
    __m512 s=_mm512_setzero_ps();
    for (unsigned i=0; i<k; i+=16) s=_mm512_fmadd_ps(_mm512_loadu_ps(a+i),_mm512_loadu_ps(b+i),s);
    return base+_mm512_reduce_add_ps(s);
}

ONCE double wide(DOT) {
    double s=0;
    for (unsigned i=0; i<k; ++i) s+=(double)a[i]*b[i];
    return base+s;
}

ONCE long double extended(DOT) {
    long double s=0;
    for (unsigned i=0; i<k; ++i) s+=(long double)a[i]*b[i];
    return base+s;
}

static float store64(DOT) { return (float)wide(a,b,k,base); }
static float store80(DOT) { return (float)extended(a,b,k,base); }

// Each operand must fit the symmetric signed 16-bit domain. For k<=4096
// all prefixes fit int64_t even if every term has the same sign.
static int64_t code(float x, float scale) {
    float scaled=x*scale;
    if (!(fabsf(scaled)<=32767)) abort();
    return (int64_t)lrintf(scaled);
}

ONCE float q8(DOT) {
    int64_t s=code(base,256)*256;
    for (unsigned i=0; i<k; ++i) s+=code(a[i],256)*code(b[i],256);
    double q=nearbyint((double)s/256);
    if (!(fabs(q)<=32767)) abort();
    return (float)q/256;
}

static int exponent(const float *a, unsigned k) {
    float peak=0;
    for (unsigned i=0; i<k; ++i) {
        float x=fabsf(a[i]);
        if (x>peak) peak=x;
    }
    if (!peak) return 0;
    int e;
    frexpf(peak,&e);
    int shift=e-15;
    if (ldexpf(peak,-shift)>32767) ++shift;
    return shift;
}

ONCE float scaled16(DOT) {
    int ea=exponent(a,k), eb=exponent(b,k);
    float sa=ldexpf(1,-ea), sb=ldexpf(1,-eb);
    int64_t s=0;
    for (unsigned i=0; i<k; ++i) s+=code(a[i],sa)*code(b[i],sb);
    return (float)(ldexp((double)s,ea+eb)+base);
}

typedef float (*dot_fn)(DOT);
static const dot_fn table[]={blocked, serial, separate, horizontal8, horizontal16,
                             store64, store80, q8, scaled16};

unsigned int control(void) {
    unsigned short cw;
    __asm__("fnstcw %0" : "=m"(cw));
    return ((unsigned)cw<<16) | (_mm_getcsr() & 65535u);
}

unsigned int measure(unsigned mode, unsigned rows, unsigned k, const float *a, const float *b,
                     const float *base, float *out, unsigned repeat) {
    if (!k || k%16 || k>4096 || mode>=sizeof(table)/sizeof(*table) || !rows || !repeat) abort();
    dot_fn fn=table[mode];
    feclearexcept(FE_ALL_EXCEPT);
    for (unsigned r=0; r<repeat; ++r) {
        for (unsigned i=0; i<rows; ++i) out[i]=fn(a+i*k,b+i*k,k,base[i]);
        // Explicitly expose all output stores on every repetition.
        __asm__ volatile("" ::: "memory");
    }
    return fetestexcept(FE_INVALID|FE_OVERFLOW|FE_UNDERFLOW|FE_DIVBYZERO);
}

// Recover the raw double and 80-bit values before their FP32 stores.
// Re-run the actual repository scalar and output-column SIMD kernels
// with one extracted row and 16 copies of the extracted output column.
int verify(DOT, float expected, double *high, unsigned char *raw) {
    if (!k || k%16 || k>4096) return -1;
    *high=wide(a,b,k,base);
    long double f=extended(a,b,k,base);
    memcpy(raw,&f,10);
    float w[4096*16], y[16], c[16];
    for (unsigned j=0; j<16; ++j) c[j]=base;
    for (unsigned i=0; i<k; ++i)
        for (unsigned j=0; j<16; ++j) w[16*i+j]=b[i];
    for (unsigned tier=0; tier<=3; ++tier) {
        if (bcir_tile_update(tier,0,1,k,16,k,a,k,w,16*k,c,16,y,16)) return -2;
        for (unsigned j=0; j<16; ++j)
            if (memcmp(y+j,&expected,sizeof(expected))) return (int)tier+1;
    }
    return 0;
}
