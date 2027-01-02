/* Standalone AVX2 gradient round trips. Each vector is narrowed and widened
 * before AdamW. Returns failure if a conversion exceeds the finite range. */
#include <immintrin.h>
#include <math.h>
#include <stdint.h>
#include <stddef.h>

enum { HALF, SCALED, FIXED, FEEDBACK };

int round_vector(int mode, size_t n, const float *x, float *out, float *residual) {
    if (mode < HALF || mode > FEEDBACK || n % 8 || (_mm_getcsr() & 0xe040u)) return -1;
    if (mode == FEEDBACK && !residual) return -2;
    const float gain = mode == SCALED ? 1024.f : 1.f;
    const __m256 mul = _mm256_set1_ps(mode < FIXED ? gain : 256.f);
    const __m256 div = _mm256_set1_ps(mode < FIXED ? 1.f / gain : 1.f / 256.f);
    const __m256 lo = _mm256_set1_ps(mode < FIXED ? -65504.f : -32768.f);
    const __m256 hi = _mm256_set1_ps(mode < FIXED ? 65504.f : 32767.f);
    for (size_t i = 0; i < n; i += 8) {
        __m256 u = _mm256_loadu_ps(x+i);
        if (mode == FEEDBACK) u = _mm256_add_ps(u, _mm256_loadu_ps(residual+i));
        __m256 v = _mm256_mul_ps(u, mul);
        __m256 valid = _mm256_and_ps(_mm256_cmp_ps(v,lo,_CMP_GE_OQ), _mm256_cmp_ps(v,hi,_CMP_LE_OQ));
        if (_mm256_movemask_ps(valid) != 255) return -3;
        __m256 y;
        if (mode < FIXED) {
            __m128i h = _mm256_cvtps_ph(v, _MM_FROUND_TO_NEAREST_INT | _MM_FROUND_NO_EXC);
            y = _mm256_cvtph_ps(h);
        } else {
            __m256i w = _mm256_cvtps_epi32(v);
            __m128i h = _mm_packs_epi32(_mm256_castsi256_si128(w), _mm256_extracti128_si256(w,1));
            y = _mm256_cvtepi32_ps(_mm256_cvtepi16_epi32(h));
        }
        y = _mm256_mul_ps(y,div);
        _mm256_storeu_ps(out+i,y);
        if (mode == FEEDBACK) _mm256_storeu_ps(residual+i,_mm256_sub_ps(u,y));
    }
    return 0;
}

static float half_store(float x) {
    return _cvtsh_ss(_cvtss_sh(x, _MM_FROUND_TO_NEAREST_INT | _MM_FROUND_NO_EXC));
}

static float fixed_store(float x) { return nearbyintf(256.f*x) / 256.f; }

/* Compute unweighted running error on precisely this raw gradient history.
 * The naive baseline projects this arm's gradients independently, and is
 * therefore a local counterfactual, not a separate training trajectory. */
int verify_vector(int mode, size_t n, const float *raw, const float *out,
                  const float *prior, const float *residual, double *sum,
                  double *naive, uint64_t *cnt, double *stats) {
    if (mode != SCALED && mode != FEEDBACK) return -1;
    const int ef = mode == FEEDBACK;
    double before = 0, after = 0, error = 0, peak = 0;
    double cumulative = 0, local = 0, stored = 0, pending = 0, imbalance = 0;
    for (size_t i=0; i<n; i++) {
        float x=raw[i], y=out[i];
        float u=ef ? x + prior[i] : x * 1024.f;
        float direct=ef ? fixed_store(x) : half_store(x);
        float expected=ef ? fixed_store(u) : half_store(u) / 1024.f;
        if (!isfinite(x) || !isfinite(y) || y!=expected || x < -128.f || x > 32767.f/256) return -2;
        cnt[0] += x==0;
        cnt[1] += x!=y;
        cnt[2] += x!=0 && y==0;
        cnt[3] += x!=0 && fabsf(x)<(ef ? 0x1p-8f : 0x1p-34f);
        cnt[4] += !ef && y!=0 && fabsf(y)<0x1p-24f;
        cnt[5] += x==0 && y!=0;
        cnt[6] += x!=0 && direct==0;
        cnt[7] += x!=0 && direct==0 && y!=0;
        cnt[8] += direct!=0 && y==0;
        before += (double)x*x;
        after += (double)y*y;
        if (fabsf(x)>peak) peak=fabsf(x);
        double diff=(double)x-y;
        error += diff*diff;
        sum[i] += diff;
        naive[i] += (double)x-direct;
        cumulative += sum[i]*sum[i];
        local += naive[i]*naive[i];
        if (ef) {
            float r=residual[i];
            if (r != u-y || fabsf(r)>0x1p-9f) return -3;
            stored += (double)r*r;
            if (fabsf(r)>pending) pending=fabsf(r);
            double miss=fabs(sum[i]-r);
            if (miss>imbalance) imbalance=miss;
        }
    }
    stats[0]=sqrt(before);
    stats[1]=sqrt(after);
    stats[2]=sqrt(error);
    stats[3]=peak;
    stats[4]=sqrt(cumulative);
    stats[5]=sqrt(local);
    stats[6]=sqrt(stored);
    stats[7]=pending;
    stats[8]=imbalance;
    return 0;
}
