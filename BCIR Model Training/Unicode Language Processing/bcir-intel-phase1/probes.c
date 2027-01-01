/* Disposable native research library. GCC 14 with host flags, never shipped. */
#include <immintrin.h>
#include <math.h>
#include <stddef.h>
#include <stdint.h>

/* 2 x 128 components, signed L2. VNNI bytes use u8 x i8. */
void distances(const int8_t *q, const int8_t *rows, size_t n, int32_t *out) {
    __m512i queries[4];
    int32_t q2 = 0;
    for (int i = 0; i < 256; ++i) q2 += q[i] * q[i];
    for (int i = 0; i < 4; ++i)
        queries[i] = _mm512_xor_si512(_mm512_loadu_si512(q + i*64),
                                      _mm512_set1_epi8(-128));
    for (size_t r = 0; r < n; ++r) {
        __m512i dot = _mm512_setzero_si512();
        __m512i r2 = _mm512_setzero_si512();
        for (int i = 0; i < 4; ++i) {
            __m512i v = _mm512_loadu_si512(rows + r*256 + i*64);
            /* Both products include +128 * sum(v). */
            __m512i u = _mm512_xor_si512(v, _mm512_set1_epi8(-128));
            dot = _mm512_dpbusd_epi32(dot, queries[i], v);
            r2 = _mm512_dpbusd_epi32(r2, u, v);
        }
        int corr = 0;
        for (int i = 0; i < 256; ++i) corr += rows[r*256 + i];
        out[r] = q2 + _mm512_reduce_add_epi32(r2)
                 - 2 * _mm512_reduce_add_epi32(dot) + 128*corr;
    }
}

/* On already validated UTF-8 only. Preserve first bytes, including ASCII. */
size_t headers(const uint8_t *s, size_t n, uint8_t *out) {
    size_t count = 0;
    const __m128i lut = _mm_setr_epi8(1,1,1,1,1,1,1,1,0,0,0,0,1,1,1,1);
    for (size_t i = 0; i < n; i += 64) {
        size_t left = n-i;
        __mmask64 live = left >= 64 ? UINT64_MAX : (UINT64_C(1)<<left)-1;
        __m512i x = _mm512_maskz_loadu_epi8(live, s+i);
        __m512i hi = _mm512_and_si512(_mm512_srli_epi16(x, 4), _mm512_set1_epi8(15));
        __m512i cls = _mm512_shuffle_epi8(_mm512_broadcast_i32x4(lut), hi);
        __mmask64 k = live & _mm512_cmpneq_epi8_mask(cls, _mm512_setzero_si512());
        _mm512_mask_compressstoreu_epi8(out+count, k, x);
        count += (size_t)__builtin_popcountll(k);
    }
    return count;
}

/* 4 x 64 output strip. The reference uses the same FP32 FMA order. */
void project(const float *restrict x, const float *restrict w,
             const float *restrict bias, float *restrict out) {
    __m512 c[4][4];
    for (int i=0; i<4; ++i)
        for (int j=0; j<4; ++j) c[i][j] = _mm512_loadu_ps(bias + 16*j);
    for (int k=0; k<128; ++k) {
        for (int j=0; j<4; ++j) {
            __m512 v = _mm512_loadu_ps(w + 64*k + 16*j);
            for (int i=0; i<4; ++i)
                c[i][j] = _mm512_fmadd_ps(_mm512_set1_ps(x[128*i+k]), v, c[i][j]);
        }
    }
    for (int i=0; i<4; ++i)
        for (int j=0; j<4; ++j) _mm512_storeu_ps(out+64*i+16*j, c[i][j]);
}

__attribute__((optimize("no-tree-vectorize")))
void reference(const float *x, const float *w, const float *bias, float *out) {
    for (int i=0; i<4; ++i) {
        for (int j=0; j<64; ++j) {
            float sum = bias[j];
            for (int k=0; k<128; ++k) sum = fmaf(x[128*i+k], w[64*k+j], sum);
            out[i*64+j] = sum;
        }
    }
}

/* Dependent shuffled ring. The next offset is recorded in uint32_t units. */
uint32_t walk(const uint32_t *ring, size_t n) {
    uint32_t j = 0;
    for (size_t i=0; i<n; ++i) j = ring[j];
    return j;
}

/* Independent indexed line reads, distinct from a dependent graph walk. */
uint32_t gather(const uint32_t *data, const uint32_t *ids, size_t n, size_t lead) {
    __m512i sum = _mm512_setzero_si512();
    for (size_t i=0; i<n; ++i) {
        if (lead && i+lead<n)
            _mm_prefetch((const char *)(data+16*ids[i+lead]), _MM_HINT_T0);
        sum = _mm512_add_epi32(sum, _mm512_loadu_si512(data+16*ids[i]));
    }
    /* Input values and accumulated sums fit in signed 32 bits. */
    return (uint32_t)_mm512_reduce_add_epi32(sum);
}
