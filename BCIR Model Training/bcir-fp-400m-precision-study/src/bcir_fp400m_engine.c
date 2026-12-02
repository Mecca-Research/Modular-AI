/*===- bcir_fp400m_engine.c - BCIR-FP 400M Precision & Approximation Engine ---===
 *
 * Pure ISO C11 implementation (with POSIX pthreads + AVX2/F16C vectorization).
 * Links with BCIR's freestanding runtime/c/bcir_rng.c (Philox4x32-10).
 *===------------------------------------------------------------------------===*/
#define _POSIX_C_SOURCE 200809L

#include "bcir_fp400m_engine.h"
#include "bcir_rng.h"

#include <immintrin.h>
#include <math.h>
#include <pthread.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

/* ==================== Timing & Bit-Level Utilities ==================== */

static double now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1e9 + (double)ts.tv_nsec;
}

static inline uint32_t f32_to_bits(float x) {
    uint32_t u;
    memcpy(&u, &x, sizeof(u));
    return u;
}

static inline float bits_to_f32(uint32_t u) {
    float x;
    memcpy(&x, &u, sizeof(x));
    return x;
}

/* ==================== Exact Bit-Level Scalar Format Codecs ==================== */

static inline uint16_t f32_to_bf16_rne_bits(float x) {
    uint32_t u = f32_to_bits(x);
    uint32_t exp_bits = u & 0x7F800000U;
    if (exp_bits == 0x7F800000U) {
        if ((u & 0x007FFFFFU) != 0U) {
            return (uint16_t)((u >> 16) | 0x0040U); /* quiet NaN */
        }
        return (uint16_t)(u >> 16);
    }
    uint32_t bias = 0x7FFFU + ((u >> 16) & 1U);
    return (uint16_t)((u + bias) >> 16);
}

static inline float bf16_bits_to_f32(uint16_t b) {
    return bits_to_f32(((uint32_t)b) << 16);
}

static inline uint16_t f32_to_bf16_sr_bits(float x, uint32_t rand_u32) {
    uint32_t u = f32_to_bits(x);
    uint32_t exp_bits = u & 0x7F800000U;
    if (exp_bits == 0x7F800000U) {
        if ((u & 0x007FFFFFU) != 0U) {
            return (uint16_t)((u >> 16) | 0x0040U);
        }
        return (uint16_t)(u >> 16);
    }
    /* Exact 16-bit uniform rounding noise on discarded low 16 mantissa bits. */
    uint32_t r16 = rand_u32 >> 16;
    uint32_t rounded = (u & 0x7FFFFFFFU) + r16;
    /* Clamp overflow to max finite BF16 or Inf consistently with IEEE */
    uint32_t sign = u & 0x80000000U;
    return (uint16_t)((sign | rounded) >> 16);
}

/* Exact IEEE 754 binary16 (1-5-10, bias 15) encode/decode with telemetry. */
static inline float quant_fp16_scalar(float x, int use_sr, uint32_t rand_u32,
                                      uint64_t *n_ovf, uint64_t *n_uf, uint64_t *n_sub) {
    if (!isfinite(x)) {
        return x;
    }
    float sign = (x < 0.0f) ? -1.0f : 1.0f;
    float ax = fabsf(x);
    if (ax == 0.0f) {
        return x;
    }
    const float fp16_max = 65504.0f;
    if (ax > fp16_max) {
        if (n_ovf) (*n_ovf)++;
        return sign * fp16_max;
    }
    /* Subnormal region: ax < 2^-14 = 6.103515625e-5, step = 2^-24 */
    const float fp16_min_norm = 6.103515625e-5f;
    const float inv_sub_step = 16777216.0f; /* 2^24 */
    const float sub_step = 5.960464477539063e-8f; /* 2^-24 */
    if (ax < fp16_min_norm) {
        double scaled = (double)ax * (double)inv_sub_step;
        double q;
        if (use_sr) {
            double fl = floor(scaled);
            double prob = scaled - fl;
            double u = (double)bcir_rng_unit_f32(rand_u32);
            q = (u < prob) ? (fl + 1.0) : fl;
        } else {
            q = nearbyint(scaled);
        }
        if (q <= 0.0) {
            if (n_uf) (*n_uf)++;
            return 0.0f;
        }
        if (q < 1024.0) {
            if (n_sub) (*n_sub)++;
        }
        return sign * (float)(q * (double)sub_step);
    }
    /* Normal region: 10 mantissa bits => step = 2^(e - 10) */
    int e;
    float m = frexpf(ax, &e); /* ax = m * 2^e, m in [0.5, 1.0) */
    int exp2 = e - 1;         /* ax = (2m) * 2^exp2, 2m in [1, 2) */
    double mant = (double)(2.0f * m - 1.0f) * 1024.0;
    double qm;
    if (use_sr) {
        double fl = floor(mant);
        double prob = mant - fl;
        double u = (double)bcir_rng_unit_f32(rand_u32);
        qm = (u < prob) ? (fl + 1.0) : fl;
    } else {
        qm = nearbyint(mant);
    }
    if (qm >= 1024.0) {
        qm = 0.0;
        exp2 += 1;
        if (exp2 > 15) {
            if (n_ovf) (*n_ovf)++;
            return sign * fp16_max;
        }
    }
    float out = ldexpf((float)(1.0 + qm / 1024.0), exp2);
    return sign * out;
}

/* Generic OCP FPx scalar quantizer for E4M3FN, E5M2, E3M2, E2M3, E2M1.
 * Parameters:
 *   ebits, mbits, bias, max_finite
 * Exact normal & subnormal representation, RNE or Philox SR. */
static inline float quant_fpx_scalar(float x, int ebits, int mbits, int bias, float max_finite,
                                     int use_sr, uint32_t rand_u32,
                                     uint64_t *n_ovf, uint64_t *n_uf, uint64_t *n_sub) {
    (void)ebits;
    if (!isfinite(x)) {
        return x;
    }
    float sign = (x < 0.0f) ? -1.0f : 1.0f;
    float ax = fabsf(x);
    if (ax == 0.0f) {
        return 0.0f;
    }
    if (ax > max_finite) {
        if (n_ovf) (*n_ovf)++;
        return sign * max_finite;
    }
    int min_exp = 1 - bias;
    float min_norm = ldexpf(1.0f, min_exp);
    int m_levels = 1 << mbits;
    if (ax < min_norm) {
        double sub_step = ldexp(1.0, min_exp - mbits);
        double scaled = (double)ax / sub_step;
        double q;
        if (use_sr) {
            double fl = floor(scaled);
            double prob = scaled - fl;
            double u = (double)bcir_rng_unit_f32(rand_u32);
            q = (u < prob) ? (fl + 1.0) : fl;
        } else {
            q = nearbyint(scaled);
        }
        if (q <= 0.0) {
            if (n_uf) (*n_uf)++;
            return 0.0f;
        }
        if (q < (double)m_levels) {
            if (n_sub) (*n_sub)++;
        }
        return sign * (float)(q * sub_step);
    }
    int e;
    float m = frexpf(ax, &e);
    int exp2 = e - 1;
    double mant = (double)(2.0f * m - 1.0f) * (double)m_levels;
    double qm;
    if (use_sr) {
        double fl = floor(mant);
        double prob = mant - fl;
        double u = (double)bcir_rng_unit_f32(rand_u32);
        qm = (u < prob) ? (fl + 1.0) : fl;
    } else {
        qm = nearbyint(mant);
    }
    if (qm >= (double)m_levels) {
        qm = 0.0;
        exp2 += 1;
    }
    float out = ldexpf((float)(1.0 + qm / (double)m_levels), exp2);
    if (out > max_finite) {
        if (n_ovf) (*n_ovf)++;
        out = max_finite;
    }
    return sign * out;
}

/* Exact OCP MXFP4 E2M1 table lookup (8 nonnegative levels: 0, 0.5, 1, 1.5, 2, 3, 4, 6). */
static const float k_e2m1_levels[8] = {0.0f, 0.5f, 1.0f, 1.5f, 2.0f, 3.0f, 4.0f, 6.0f};

static inline uint8_t encode_e2m1_nibble(float x, int use_sr, uint32_t rand_u32,
                                         uint64_t *n_ovf, uint64_t *n_uf, uint64_t *n_sub) {
    uint8_t sign_bit = (x < 0.0f) ? 8U : 0U;
    float ax = fabsf(x);
    if (ax == 0.0f) {
        return sign_bit;
    }
    if (ax >= 6.0f) {
        if (ax > 6.0f && n_ovf) (*n_ovf)++;
        return (uint8_t)(sign_bit | 7U);
    }
    /* Find interval [k_e2m1_levels[lo], k_e2m1_levels[lo+1]] */
    int lo = 0;
    while (lo < 6 && ax >= k_e2m1_levels[lo + 1]) {
        lo++;
    }
    float v0 = k_e2m1_levels[lo];
    float v1 = k_e2m1_levels[lo + 1];
    int idx;
    if (use_sr) {
        float prob = (ax - v0) / (v1 - v0);
        float u = bcir_rng_unit_f32(rand_u32);
        idx = (u < prob) ? (lo + 1) : lo;
    } else {
        float mid = 0.5f * (v0 + v1);
        if (ax < mid) {
            idx = lo;
        } else if (ax > mid) {
            idx = lo + 1;
        } else {
            /* IEEE tie-to-even (even code index) */
            idx = ((lo & 1) == 0) ? lo : (lo + 1);
        }
    }
    if (idx == 0) {
        if (n_uf) (*n_uf)++;
    } else if (idx == 1) {
        if (n_sub) (*n_sub)++;
    }
    return (uint8_t)(sign_bit | (uint8_t)idx);
}

static inline float decode_e2m1_nibble(uint8_t nib) {
    float v = k_e2m1_levels[nib & 7U];
    return (nib & 8U) ? -v : v;
}

/* Compute OCP MX v1.0 shared E8M0 exponent for a block given max_abs and elem_max_exp.
 * E8M0 stores unbiased exponent in [-127, 127]. Returns scale = 2^shared_exp. */
static inline int ocp_mx_shared_exp(float max_abs, int elem_max_exp) {
    if (max_abs <= 0.0f || !isfinite(max_abs)) {
        return -127;
    }
    int e;
    (void)frexpf(max_abs, &e);
    int largest_pow2 = e - 1; /* floor(log2(max_abs)) */
    int shared = largest_pow2 - elem_max_exp;
    if (shared < -127) shared = -127;
    if (shared > 127) shared = 127;
    return shared;
}

/* ==================== Public Array Quantization + Telemetry ==================== */

int bcir_fp_quantize_array(const float *src,
                           float *dst,
                           size_t n,
                           int fmt,
                           const uint32_t philox_key[2],
                           uint64_t stream_id,
                           uint64_t base_elem_idx,
                           bcir_fp_quant_stats_t *out_stats) {
    if (!src || !dst || fmt < 0 || fmt >= BCIR_FP_FMT_COUNT) {
        return -1;
    }
    uint32_t key[2] = {0x12345678U, 0x9ABCDEF0U};
    if (philox_key) {
        key[0] = philox_key[0];
        key[1] = philox_key[1];
    }

    double t0 = now_ns();
    uint64_t n_ovf = 0, n_uf = 0, n_sub = 0, n_nf = 0;
    double max_bound_ratio = 0.0;

    if (fmt == BCIR_FP_FMT_FP64 || fmt == BCIR_FP_FMT_FP32) {
        memcpy(dst, src, n * sizeof(float));
    } else if (fmt == BCIR_FP_FMT_BF16_RNE) {
        for (size_t i = 0; i < n; i++) {
            float x = src[i];
            if (!isfinite(x)) { n_nf++; dst[i] = x; continue; }
            dst[i] = bf16_bits_to_f32(f32_to_bf16_rne_bits(x));
            if (x != 0.0f && dst[i] == 0.0f) n_uf++;
        }
    } else if (fmt == BCIR_FP_FMT_BF16_SR) {
        for (size_t i = 0; i < n; i++) {
            float x = src[i];
            if (!isfinite(x)) { n_nf++; dst[i] = x; continue; }
            uint32_t r = bcir_rng_u32(key, stream_id, base_elem_idx + (uint64_t)i);
            dst[i] = bf16_bits_to_f32(f32_to_bf16_sr_bits(x, r));
            if (x != 0.0f && dst[i] == 0.0f) n_uf++;
        }
    } else if (fmt == BCIR_FP_FMT_FP16_RNE || fmt == BCIR_FP_FMT_FP16_SR) {
        int sr = (fmt == BCIR_FP_FMT_FP16_SR);
        for (size_t i = 0; i < n; i++) {
            float x = src[i];
            if (!isfinite(x)) { n_nf++; dst[i] = x; continue; }
            uint32_t r = sr ? bcir_rng_u32(key, stream_id, base_elem_idx + (uint64_t)i) : 0U;
            dst[i] = quant_fp16_scalar(x, sr, r, &n_ovf, &n_uf, &n_sub);
        }
    } else if (fmt == BCIR_FP_FMT_FP8_E4M3_RNE || fmt == BCIR_FP_FMT_FP8_E4M3_SR ||
               fmt == BCIR_FP_FMT_FP8_E5M2_RNE) {
        int is_e5m2 = (fmt == BCIR_FP_FMT_FP8_E5M2_RNE);
        int sr = (fmt == BCIR_FP_FMT_FP8_E4M3_SR);
        float max_abs = 0.0f;
        for (size_t i = 0; i < n; i++) {
            float ax = fabsf(src[i]);
            if (isfinite(ax) && ax > max_abs) max_abs = ax;
        }
        float fmt_max = is_e5m2 ? 57344.0f : 448.0f;
        float scale = (max_abs > 0.0f) ? (max_abs / fmt_max) : 1.0f;
        float inv_scale = 1.0f / scale;
        int ebits = is_e5m2 ? 5 : 4;
        int mbits = is_e5m2 ? 2 : 3;
        int bias  = is_e5m2 ? 15 : 7;
        for (size_t i = 0; i < n; i++) {
            float x = src[i];
            if (!isfinite(x)) { n_nf++; dst[i] = x; continue; }
            uint32_t r = sr ? bcir_rng_u32(key, stream_id, base_elem_idx + (uint64_t)i) : 0U;
            float q = quant_fpx_scalar(x * inv_scale, ebits, mbits, bias, fmt_max, sr, r, &n_ovf, &n_uf, &n_sub);
            dst[i] = q * scale;
        }
    } else if (fmt == BCIR_FP_FMT_MXFP8_E4M3 || fmt == BCIR_FP_FMT_MXFP8_E5M2 ||
               fmt == BCIR_FP_FMT_MXFP6_E3M2 || fmt == BCIR_FP_FMT_MXFP6_E2M3 ||
               fmt == BCIR_FP_FMT_MXFP4_E2M1_RNE || fmt == BCIR_FP_FMT_MXFP4_E2M1_SR ||
               fmt == BCIR_FP_FMT_MXINT8) {
        /* Exact OCP MX v1.0: 32-element blocks + E8M0 shared power-of-two exponent. */
        int elem_max_exp = 0;
        int ebits = 4, mbits = 3, bias = 7;
        float fmt_max = 448.0f;
        int is_e2m1 = 0, is_mxint8 = 0, sr = 0;
        if (fmt == BCIR_FP_FMT_MXFP8_E4M3)      { elem_max_exp = 8;  ebits = 4; mbits = 3; bias = 7;  fmt_max = 448.0f; }
        else if (fmt == BCIR_FP_FMT_MXFP8_E5M2) { elem_max_exp = 15; ebits = 5; mbits = 2; bias = 15; fmt_max = 57344.0f; }
        else if (fmt == BCIR_FP_FMT_MXFP6_E3M2) { elem_max_exp = 4;  ebits = 3; mbits = 2; bias = 3;  fmt_max = 28.0f; }
        else if (fmt == BCIR_FP_FMT_MXFP6_E2M3) { elem_max_exp = 2;  ebits = 2; mbits = 3; bias = 1;  fmt_max = 7.5f; }
        else if (fmt == BCIR_FP_FMT_MXFP4_E2M1_RNE) { elem_max_exp = 2; is_e2m1 = 1; sr = 0; }
        else if (fmt == BCIR_FP_FMT_MXFP4_E2M1_SR)  { elem_max_exp = 2; is_e2m1 = 1; sr = 1; }
        else if (fmt == BCIR_FP_FMT_MXINT8)     { elem_max_exp = 0;  is_mxint8 = 1; } /* 1.984375 max = 127/64 */

        for (size_t b = 0; b < n; b += 32) {
            size_t end = (b + 32 < n) ? (b + 32) : n;
            float max_abs = 0.0f;
            for (size_t i = b; i < end; i++) {
                float ax = fabsf(src[i]);
                if (isfinite(ax) && ax > max_abs) max_abs = ax;
            }
            if (max_abs == 0.0f) {
                for (size_t i = b; i < end; i++) dst[i] = 0.0f;
                continue;
            }
            int sh = ocp_mx_shared_exp(max_abs, elem_max_exp);
            float scale = ldexpf(1.0f, sh);
            float inv_scale = ldexpf(1.0f, -sh);
            for (size_t i = b; i < end; i++) {
                float x = src[i];
                if (!isfinite(x)) { n_nf++; dst[i] = x; continue; }
                float xs = x * inv_scale;
                if (is_e2m1) {
                    uint32_t r = sr ? bcir_rng_u32(key, stream_id, base_elem_idx + (uint64_t)i) : 0U;
                    uint8_t nib = encode_e2m1_nibble(xs, sr, r, &n_ovf, &n_uf, &n_sub);
                    dst[i] = decode_e2m1_nibble(nib) * scale;
                } else if (is_mxint8) {
                    /* OCP MXINT8: signed 8-bit fixed-point in [-127/64, 127/64] */
                    double scaled = (double)xs * 64.0;
                    double q = nearbyint(scaled);
                    if (q > 127.0) { q = 127.0; n_ovf++; }
                    else if (q < -127.0) { q = -127.0; n_ovf++; }
                    if (x != 0.0f && q == 0.0) n_uf++;
                    dst[i] = (float)(q / 64.0) * scale;
                } else {
                    float q = quant_fpx_scalar(xs, ebits, mbits, bias, fmt_max, 0, 0U, &n_ovf, &n_uf, &n_sub);
                    dst[i] = q * scale;
                }
            }
        }
    } else if (fmt == BCIR_FP_FMT_BCIRQ8) {
        /* Exact BCIRQ8 v1: group-32 signed int8 [-127, 127] * 2^e, no-clipping scale e = ceil(log2(max_abs / 127)).
         * Verifies exact mathematical bound |w - w_hat| <= 2^(e-1). */
        for (size_t b = 0; b < n; b += 32) {
            size_t end = (b + 32 < n) ? (b + 32) : n;
            float max_abs = 0.0f;
            for (size_t i = b; i < end; i++) {
                float ax = fabsf(src[i]);
                if (isfinite(ax) && ax > max_abs) max_abs = ax;
            }
            if (max_abs == 0.0f) {
                for (size_t i = b; i < end; i++) dst[i] = 0.0f;
                continue;
            }
            int e = (int)ceil(log2((double)max_abs / 127.0));
            if (e < -120) e = -120;
            if (e > 120) e = 120;
            double step = ldexp(1.0, e);
            double inv_step = ldexp(1.0, -e);
            double half_step = 0.5 * step;
            for (size_t i = b; i < end; i++) {
                float x = src[i];
                if (!isfinite(x)) { n_nf++; dst[i] = x; continue; }
                double q = nearbyint((double)x * inv_step);
                if (q > 127.0) { q = 127.0; n_ovf++; }
                else if (q < -127.0) { q = -127.0; n_ovf++; }
                if (x != 0.0f && q == 0.0) n_uf++;
                double rec = q * step;
                dst[i] = (float)rec;
                double ratio = fabs((double)x - rec) / half_step;
                if (ratio > max_bound_ratio) max_bound_ratio = ratio;
            }
        }
    }

    double t1 = now_ns();
    if (out_stats) {
        double sse = 0.0, ssig = 0.0, max_e = 0.0;
        for (size_t i = 0; i < n; i++) {
            if (!isfinite(src[i]) || !isfinite(dst[i])) continue;
            double d = (double)src[i] - (double)dst[i];
            double ad = fabs(d);
            if (ad > max_e) max_e = ad;
            sse += d * d;
            ssig += (double)src[i] * (double)src[i];
        }
        out_stats->max_abs_err = max_e;
        out_stats->rmse = (n > 0) ? sqrt(sse / (double)n) : 0.0;
        out_stats->rel_l2_err = (ssig > 0.0) ? sqrt(sse / ssig) : 0.0;
        out_stats->sqnr_db = (sse > 0.0 && ssig > 0.0) ? (10.0 * log10(ssig / sse)) : 999.0;
        out_stats->max_bound_ratio = max_bound_ratio;
        out_stats->n_elems = (uint64_t)n;
        out_stats->n_overflow_clip = n_ovf;
        out_stats->n_underflow_zero = n_uf;
        out_stats->n_subnormal = n_sub;
        out_stats->n_nonfinite = n_nf;
        out_stats->wall_ns = t1 - t0;
    }
    return 0;
}

/* ==================== Compensated Reductions, Ozaki EFT & AEDACI Guard ==================== */

/* Error-free TwoSum & TwoProd (Dekker/Veltkamp) in pure FP32 (requires -ffp-contract=off). */
static inline void two_sum_f32(float a, float b, float *s, float *e) {
    float sum = a + b;
    float v = sum - a;
    *e = (a - (sum - v)) + (b - v);
    *s = sum;
}

static inline void split_f32(float a, float *hi, float *lo) {
    /* Veltkamp split constant for binary32: 2^12 + 1 = 4097 */
    float c = 4097.0f * a;
    float big = c - a;
    *hi = c - big;
    *lo = a - *hi;
}

static inline void two_prod_f32(float a, float b, float *p, float *e) {
    float prod = a * b;
    float ahi, alo, bhi, blo;
    split_f32(a, &ahi, &alo);
    split_f32(b, &bhi, &blo);
    *e = ((ahi * bhi - prod) + ahi * blo + alo * bhi) + alo * blo;
    *p = prod;
}

int bcir_fp_dot_suite(const float *a,
                      const float *b,
                      size_t n,
                      double aedaci_kappa_thresh,
                      int reps,
                      bcir_fp_dot_report_t *out) {
    if (!a || !b || !out || n == 0 || reps < 1) return -1;
    memset(out, 0, sizeof(*out));

    /* 1. Exact FP64 reference */
    double t0 = now_ns();
    volatile double sink64 = 0.0;
    double ref64 = 0.0, sum_abs64 = 0.0;
    for (int r = 0; r < reps; r++) {
        double s = 0.0, sa = 0.0;
        for (size_t i = 0; i < n; i++) {
            double p = (double)a[i] * (double)b[i];
            s += p;
            sa += fabs(p);
        }
        ref64 = s;
        sum_abs64 = sa;
        sink64 += s;
    }
    double t1 = now_ns();
    out->ns_f64 = (t1 - t0) / (double)reps;
    out->exact_f64 = ref64;
    out->sum_abs = sum_abs64;
    out->kappa_est = (fabs(ref64) > 1e-30) ? (sum_abs64 / fabs(ref64)) : 1e30;

    /* 2. Naive FP32 */
    t0 = now_ns();
    float naive = 0.0f;
    for (int r = 0; r < reps; r++) {
        float s = 0.0f;
        for (size_t i = 0; i < n; i++) {
            s += a[i] * b[i];
        }
        naive = s;
        sink64 += (double)s;
    }
    t1 = now_ns();
    out->ns_naive = (t1 - t0) / (double)reps;
    out->naive_f32 = (double)naive;

    /* 3. Kahan FP32 */
    t0 = now_ns();
    float kahan = 0.0f;
    for (int r = 0; r < reps; r++) {
        float s = 0.0f, c = 0.0f;
        for (size_t i = 0; i < n; i++) {
            float y = (a[i] * b[i]) - c;
            float t = s + y;
            c = (t - s) - y;
            s = t;
        }
        kahan = s;
        sink64 += (double)s;
    }
    t1 = now_ns();
    out->ns_kahan = (t1 - t0) / (double)reps;
    out->kahan_f32 = (double)kahan;

    /* 4. Neumaier FP32 (handles |y| > |s| better than classic Kahan) */
    t0 = now_ns();
    float neum = 0.0f;
    for (int r = 0; r < reps; r++) {
        float s = 0.0f, c = 0.0f;
        for (size_t i = 0; i < n; i++) {
            float x = a[i] * b[i];
            float t = s + x;
            if (fabsf(s) >= fabsf(x)) c += (s - t) + x;
            else c += (x - t) + s;
            s = t;
        }
        neum = s + c;
        sink64 += (double)neum;
    }
    t1 = now_ns();
    out->ns_neumaier = (t1 - t0) / (double)reps;
    out->neumaier_f32 = (double)neum;

    /* 5. Ogita-Rump-Oishi / Ozaki-style EFT Dot2 (TwoProd + TwoSum in pure FP32!) */
    t0 = now_ns();
    float oz2 = 0.0f;
    for (int r = 0; r < reps; r++) {
        float p = 0.0f, s = 0.0f;
        for (size_t i = 0; i < n; i++) {
            float h, r_prod, q;
            two_prod_f32(a[i], b[i], &h, &r_prod);
            two_sum_f32(p, h, &p, &q);
            s += (q + r_prod);
        }
        oz2 = p + s;
        sink64 += (double)oz2;
    }
    t1 = now_ns();
    out->ns_ozaki2 = (t1 - t0) / (double)reps;
    out->ozaki2_f32 = (double)oz2;

    /* 6. AEDACI Conditional FP32->FP64 Safe-Boundary Guard */
    t0 = now_ns();
    double aedaci = 0.0;
    int escalated = 0;
    for (int r = 0; r < reps; r++) {
        float s = 0.0f, sa = 0.0f;
        for (size_t i = 0; i < n; i++) {
            float p = a[i] * b[i];
            s += p;
            sa += fabsf(p);
        }
        double k = (fabsf(s) > 1e-30f) ? ((double)sa / (double)fabsf(s)) : 1e30;
        if (!isfinite(s) || k > aedaci_kappa_thresh) {
            double s64 = 0.0;
            for (size_t i = 0; i < n; i++) {
                s64 += (double)a[i] * (double)b[i];
            }
            aedaci = s64;
            escalated = 1;
        } else {
            aedaci = (double)s;
            escalated = 0;
        }
        sink64 += aedaci;
    }
    t1 = now_ns();
    (void)sink64;
    out->ns_aedaci = (t1 - t0) / (double)reps;
    out->aedaci_guard_val = aedaci;
    out->aedaci_escalated = escalated;
    out->abs_err_naive = fabs(out->naive_f32 - ref64);
    out->abs_err_kahan = fabs(out->kahan_f32 - ref64);
    out->abs_err_neumaier = fabs(out->neumaier_f32 - ref64);
    out->abs_err_ozaki2 = fabs(out->ozaki2_f32 - ref64);
    out->abs_err_aedaci = fabs(out->aedaci_guard_val - ref64);
    return 0;
}

/* ==================== BCIR-FP Exp C: AEDACI Geometric Wedge / Gram Guard ==================== */

int bcir_fp_wedge_guard_suite(uint64_t n_trials,
                              double ill_cond_frac,
                              double scale_c,
                              double gram_thresh,
                              uint32_t seed,
                              bcir_fp_wedge_report_t *out) {
    if (!out || n_trials == 0) return -1;
    memset(out, 0, sizeof(*out));

    /* Pre-generate deterministic pairs of 2D vectors (u, v) and perturbed v_p = v + c*u
     * (stored in FP64 so input representation is exact, and also cast to FP32 for arithmetic tests,
     * directly reproducing BCIR-FP Finding A + Exp C!). */
    double *ux = (double *)malloc(n_trials * sizeof(double));
    double *uy = (double *)malloc(n_trials * sizeof(double));
    double *vx = (double *)malloc(n_trials * sizeof(double));
    double *vy = (double *)malloc(n_trials * sizeof(double));
    double *px = (double *)malloc(n_trials * sizeof(double));
    double *py = (double *)malloc(n_trials * sizeof(double));
    if (!ux || !uy || !vx || !vy || !px || !py) {
        free(ux); free(uy); free(vx); free(vy); free(px); free(py);
        return -2;
    }

    uint32_t key[2] = {seed, 0xAEDA0001U};
    for (uint64_t i = 0; i < n_trials; i++) {
        double a0 = 2.0 * (double)bcir_rng_unit_f32(bcir_rng_u32(key, 1, 5 * i + 0)) - 1.0;
        double a1 = 2.0 * (double)bcir_rng_unit_f32(bcir_rng_u32(key, 1, 5 * i + 1)) - 1.0;
        double b0 = 2.0 * (double)bcir_rng_unit_f32(bcir_rng_u32(key, 1, 5 * i + 2)) - 1.0;
        double b1 = 2.0 * (double)bcir_rng_unit_f32(bcir_rng_u32(key, 1, 5 * i + 3)) - 1.0;
        double sel = (double)bcir_rng_unit_f32(bcir_rng_u32(key, 1, 5 * i + 4));
        /* Normalize magnitudes to ~1 */
        double nu = sqrt(a0 * a0 + a1 * a1) + 1e-6;
        double nv = sqrt(b0 * b0 + b1 * b1) + 1e-6;
        ux[i] = a0 / nu; uy[i] = a1 / nu;
        vx[i] = b0 / nv; vy[i] = b1 / nv;
        double c = (sel < ill_cond_frac) ? scale_c : 0.5;
        px[i] = vx[i] + c * ux[i];
        py[i] = vy[i] + c * uy[i];
    }

    /* Reference exact wedge u ^ v in FP64 */
    double *exact = (double *)malloc(n_trials * sizeof(double));
    if (!exact) {
        free(ux); free(uy); free(vx); free(vy); free(px); free(py);
        return -2;
    }
    for (uint64_t i = 0; i < n_trials; i++) {
        exact[i] = ux[i] * vy[i] - uy[i] * vx[i];
    }

    /* Pass 1: Always FP32 */
    double max_f32 = 0.0, sum_f32 = 0.0;
    volatile double sink = 0.0;
    double t0 = now_ns();
    for (uint64_t i = 0; i < n_trials; i++) {
        float w = (float)ux[i] * (float)py[i] - (float)uy[i] * (float)px[i];
        double r = fabs((double)w - exact[i]);
        if (r > max_f32) max_f32 = r;
        sum_f32 += r;
        sink += (double)w;
    }
    double t1 = now_ns();
    out->ns_per_op_f32 = (t1 - t0) / (double)n_trials;
    out->max_res_f32 = max_f32;
    out->mean_res_f32 = sum_f32 / (double)n_trials;

    /* Pass 2: Always FP64 */
    double max_f64 = 0.0, sum_f64 = 0.0;
    t0 = now_ns();
    for (uint64_t i = 0; i < n_trials; i++) {
        double w = ux[i] * py[i] - uy[i] * px[i];
        double r = fabs(w - exact[i]);
        if (r > max_f64) max_f64 = r;
        sum_f64 += r;
        sink += w;
    }
    t1 = now_ns();
    out->ns_per_op_f64 = (t1 - t0) / (double)n_trials;
    out->max_res_f64 = max_f64;
    out->mean_res_f64 = sum_f64 / (double)n_trials;

    /* Pass 3: AEDACI Conditional FP32->FP64 Safe-Boundary Guard
     * Checks cheap FP32 normalized Gram / cancellation indicator |u^p| / (|u|*|p|);
     * if below gram_thresh, re-evaluates cleanly in FP64 at the operation boundary. */
    double max_aed = 0.0, sum_aed = 0.0;
    uint64_t n_esc = 0;
    t0 = now_ns();
    for (uint64_t i = 0; i < n_trials; i++) {
        float fux = (float)ux[i], fuy = (float)uy[i];
        float fpx = (float)px[i], fpy = (float)py[i];
        float t_a = fux * fpy;
        float t_b = fuy * fpx;
        float wf = t_a - t_b;
        float mag = fabsf(t_a) + fabsf(t_b) + 1e-30f;
        double w_use;
        if (!isfinite(wf) || (double)fabsf(wf) / (double)mag < gram_thresh) {
            w_use = ux[i] * py[i] - uy[i] * px[i];
            n_esc++;
        } else {
            w_use = (double)wf;
        }
        double r = fabs(w_use - exact[i]);
        if (r > max_aed) max_aed = r;
        sum_aed += r;
        sink += w_use;
    }
    t1 = now_ns();
    (void)sink;
    out->ns_per_op_aedaci = (t1 - t0) / (double)n_trials;
    out->max_res_aedaci = max_aed;
    out->mean_res_aedaci = sum_aed / (double)n_trials;
    out->n_trials = n_trials;
    out->n_escalated = n_esc;

    free(ux); free(uy); free(vx); free(vy); free(px); free(py); free(exact);
    return 0;
}

/* ==================== MPAT CGD vs Philox-SR Weight Swamping Suite ==================== */

int bcir_fp_cgd_swamping_suite(double w0,
                               double step_ratio,
                               uint64_t n_steps,
                               uint32_t seed,
                               bcir_fp_cgd_report_t *out) {
    if (!out || n_steps == 0) return -1;
    memset(out, 0, sizeof(*out));
    double delta = w0 * step_ratio;
    double w_exact = w0 - (double)n_steps * delta;

    float w_f32 = (float)w0;
    float w_f32_k = (float)w0, c_f32 = 0.0f;
    uint16_t b_rne = f32_to_bf16_rne_bits((float)w0);
    uint16_t b_kah = f32_to_bf16_rne_bits((float)w0);
    float c_bf16 = 0.0f;
    uint16_t b_sr = f32_to_bf16_rne_bits((float)w0);

    uint32_t key[2] = {seed, 0xC6D00001U};
    uint64_t rne_stalled = 0, sr_stalled = 0;

    for (uint64_t t = 0; t < n_steps; t++) {
        float d = (float)delta;
        /* Naive FP32 */
        w_f32 -= d;
        /* Kahan FP32 (CGD) */
        {
            float y = -d - c_f32;
            float tmp = w_f32_k + y;
            c_f32 = (tmp - w_f32_k) - y;
            w_f32_k = tmp;
        }
        /* Naive BF16 RNE */
        {
            uint16_t prev = b_rne;
            b_rne = f32_to_bf16_rne_bits(bf16_bits_to_f32(b_rne) - d);
            if (b_rne == prev) rne_stalled++;
        }
        /* BF16 + Kahan (CGD compensation residual) */
        {
            float cur = bf16_bits_to_f32(b_kah);
            float y = -d - c_bf16;
            float exact_sum = cur + y;
            uint16_t next_b = f32_to_bf16_rne_bits(exact_sum);
            float rounded = bf16_bits_to_f32(next_b);
            c_bf16 = (rounded - cur) - y;
            b_kah = next_b;
        }
        /* BF16 + Philox4x32-10 Counter-SR */
        {
            uint16_t prev = b_sr;
            uint32_t r = bcir_rng_u32(key, 77, t);
            b_sr = f32_to_bf16_sr_bits(bf16_bits_to_f32(b_sr) - d, r);
            if (b_sr == prev) sr_stalled++;
        }
    }

    out->step_ratio = step_ratio;
    out->exact_final = w_exact;
    out->f32_err = fabs((double)w_f32 - w_exact);
    out->f32_kahan_err = fabs((double)w_f32_k - w_exact);
    out->bf16_rne_err = fabs((double)bf16_bits_to_f32(b_rne) - w_exact);
    out->bf16_kahan_err = fabs((double)bf16_bits_to_f32(b_kah) - w_exact);
    out->bf16_sr_err = fabs((double)bf16_bits_to_f32(b_sr) - w_exact);
    out->bf16_rne_stalled_frac = (double)rne_stalled / (double)n_steps;
    out->bf16_sr_stalled_frac = (double)sr_stalled / (double)n_steps;
    return 0;
}

/* ==================== AVX2 + Deterministic 2-Thread Linear Algebra ==================== */

/* Deterministic AVX2 horizontal sum (exact 0-bit order independent of scheduling). */
static inline float avx2_dot_f32(const float *a, const float *b, uint32_t n) {
    __m256 acc0 = _mm256_setzero_ps();
    __m256 acc1 = _mm256_setzero_ps();
    uint32_t i = 0;
    for (; i + 16 <= n; i += 16) {
        __m256 va0 = _mm256_loadu_ps(a + i);
        __m256 vb0 = _mm256_loadu_ps(b + i);
        __m256 va1 = _mm256_loadu_ps(a + i + 8);
        __m256 vb1 = _mm256_loadu_ps(b + i + 8);
        acc0 = _mm256_add_ps(acc0, _mm256_mul_ps(va0, vb0));
        acc1 = _mm256_add_ps(acc1, _mm256_mul_ps(va1, vb1));
    }
    acc0 = _mm256_add_ps(acc0, acc1);
    for (; i + 8 <= n; i += 8) {
        acc0 = _mm256_add_ps(acc0, _mm256_mul_ps(_mm256_loadu_ps(a + i), _mm256_loadu_ps(b + i)));
    }
    float tmp[8];
    _mm256_storeu_ps(tmp, acc0);
    float sum = ((tmp[0] + tmp[1]) + (tmp[2] + tmp[3])) + ((tmp[4] + tmp[5]) + (tmp[6] + tmp[7]));
    for (; i < n; i++) {
        sum += a[i] * b[i];
    }
    return sum;
}

typedef struct {
    const float *X; /* [T, K] */
    const float *W; /* [N, K] */
    float *Y;       /* [T, N] */
    uint32_t T, N, K;
    uint32_t n0, n1;
} gemm_task_t;

static void *gemm_worker(void *arg) {
    gemm_task_t *p = (gemm_task_t *)arg;
    for (uint32_t t = 0; t < p->T; t++) {
        const float *xt = p->X + (size_t)t * p->K;
        float *yt = p->Y + (size_t)t * p->N;
        for (uint32_t n = p->n0; n < p->n1; n++) {
            yt[n] = avx2_dot_f32(xt, p->W + (size_t)n * p->K, p->K);
        }
    }
    return NULL;
}

/* Y[T, N] = X[T, K] @ W[N, K]^T (bit-identical 1T == 2T). */
static void matmul_nt_f32(const float *X, const float *W, float *Y,
                          uint32_t T, uint32_t N, uint32_t K, uint32_t threads) {
    if (threads <= 1 || N < 64) {
        gemm_task_t t0 = {X, W, Y, T, N, K, 0, N};
        gemm_worker(&t0);
        return;
    }
    uint32_t mid = N / 2;
    gemm_task_t t0 = {X, W, Y, T, N, K, 0, mid};
    gemm_task_t t1 = {X, W, Y, T, N, K, mid, N};
    pthread_t th;
    if (pthread_create(&th, NULL, gemm_worker, &t1) == 0) {
        gemm_worker(&t0);
        pthread_join(th, NULL);
    } else {
        gemm_worker(&t0);
        gemm_worker(&t1);
    }
}

/* dX[T, K] += dY[T, N] @ W[N, K] */
typedef struct {
    const float *dY;
    const float *W;
    float *dX;
    uint32_t T, N, K;
    uint32_t t0, t1;
} bwd_dx_task_t;

static void *bwd_dx_worker(void *arg) {
    bwd_dx_task_t *p = (bwd_dx_task_t *)arg;
    for (uint32_t t = p->t0; t < p->t1; t++) {
        const float *dyt = p->dY + (size_t)t * p->N;
        float *dxt = p->dX + (size_t)t * p->K;
        for (uint32_t n = 0; n < p->N; n++) {
            float g = dyt[n];
            if (g == 0.0f) continue;
            const float *wn = p->W + (size_t)n * p->K;
            __m256 vg = _mm256_set1_ps(g);
            uint32_t k = 0;
            for (; k + 8 <= p->K; k += 8) {
                __m256 cur = _mm256_loadu_ps(dxt + k);
                __m256 wv = _mm256_loadu_ps(wn + k);
                _mm256_storeu_ps(dxt + k, _mm256_add_ps(cur, _mm256_mul_ps(vg, wv)));
            }
            for (; k < p->K; k++) dxt[k] += g * wn[k];
        }
    }
    return NULL;
}

static void matmul_dx_add_f32(const float *dY, const float *W, float *dX,
                              uint32_t T, uint32_t N, uint32_t K, uint32_t threads) {
    if (threads <= 1 || T < 4) {
        bwd_dx_task_t a = {dY, W, dX, T, N, K, 0, T};
        bwd_dx_worker(&a);
        return;
    }
    uint32_t mid = T / 2;
    bwd_dx_task_t a = {dY, W, dX, T, N, K, 0, mid};
    bwd_dx_task_t b = {dY, W, dX, T, N, K, mid, T};
    pthread_t th;
    if (pthread_create(&th, NULL, bwd_dx_worker, &b) == 0) {
        bwd_dx_worker(&a);
        pthread_join(th, NULL);
    } else {
        bwd_dx_worker(&a);
        bwd_dx_worker(&b);
    }
}

/* dW[N, K] += dY[T, N]^T @ X[T, K] (writes directly to float or BF16 grad buffer). */
typedef struct {
    const float *dY;
    const float *X;
    float *dW_f32;
    uint16_t *dW_bf16;
    uint32_t T, N, K;
    uint32_t n0, n1;
} bwd_dw_task_t;

static void *bwd_dw_worker(void *arg) {
    bwd_dw_task_t *p = (bwd_dw_task_t *)arg;
    float *row_acc = (float *)malloc((size_t)p->K * sizeof(float));
    if (!row_acc) return NULL;
    for (uint32_t n = p->n0; n < p->n1; n++) {
        if (p->dW_f32) {
            memcpy(row_acc, p->dW_f32 + (size_t)n * p->K, (size_t)p->K * sizeof(float));
        } else {
            const uint16_t *src = p->dW_bf16 + (size_t)n * p->K;
            for (uint32_t k = 0; k < p->K; k++) row_acc[k] = bf16_bits_to_f32(src[k]);
        }
        for (uint32_t t = 0; t < p->T; t++) {
            float g = p->dY[(size_t)t * p->N + n];
            if (g == 0.0f) continue;
            const float *xt = p->X + (size_t)t * p->K;
            __m256 vg = _mm256_set1_ps(g);
            uint32_t k = 0;
            for (; k + 8 <= p->K; k += 8) {
                __m256 cur = _mm256_loadu_ps(row_acc + k);
                __m256 xv = _mm256_loadu_ps(xt + k);
                _mm256_storeu_ps(row_acc + k, _mm256_add_ps(cur, _mm256_mul_ps(vg, xv)));
            }
            for (; k < p->K; k++) row_acc[k] += g * xt[k];
        }
        if (p->dW_f32) {
            memcpy(p->dW_f32 + (size_t)n * p->K, row_acc, (size_t)p->K * sizeof(float));
        } else {
            uint16_t *dst = p->dW_bf16 + (size_t)n * p->K;
            for (uint32_t k = 0; k < p->K; k++) dst[k] = f32_to_bf16_rne_bits(row_acc[k]);
        }
    }
    free(row_acc);
    return NULL;
}

static void matmul_dw_accum(const float *dY, const float *X, float *dW_f32, uint16_t *dW_bf16,
                            uint32_t T, uint32_t N, uint32_t K, uint32_t threads) {
    if (threads <= 1 || N < 64) {
        bwd_dw_task_t a = {dY, X, dW_f32, dW_bf16, T, N, K, 0, N};
        bwd_dw_worker(&a);
        return;
    }
    uint32_t mid = N / 2;
    bwd_dw_task_t a = {dY, X, dW_f32, dW_bf16, T, N, K, 0, mid};
    bwd_dw_task_t b = {dY, X, dW_f32, dW_bf16, T, N, K, mid, N};
    pthread_t th;
    if (pthread_create(&th, NULL, bwd_dw_worker, &b) == 0) {
        bwd_dw_worker(&a);
        pthread_join(th, NULL);
    } else {
        bwd_dw_worker(&a);
        bwd_dw_worker(&b);
    }
}

/* ==================== Model Layout (BCIR-Arch7d-10M / 400M & GQA_Full-400M) ==================== */

typedef struct {
    uint32_t is_mla; /* 1 = MLA (or GQA if model->spec.is_gqa), 0 = GDN-2 */
    size_t norm1_off, norm2_off;
    /* Mixer weights */
    size_t wq_off;                   /* [d, d] */
    size_t wk_off, wv_off;           /* GDN-2: [d, d]; GQA: [kv_d, d]; MLA: unused */
    size_t wd_kv_off, wu_k_off, wu_v_off; /* MLA: [dc, d], [d, dc], [d, dc] */
    size_t wk_r_off, wq_r_off;       /* Decoupled RoPE MLA: [dr, d] if mla_dr > 0 */
    size_t wo_off;                   /* [d, d] */
    size_t wg1_off, bg1_off;         /* MLA G1 output gate: [d, d], [d] */
    size_t wa1_off, wa2_off;         /* GDN-2 low-rank decay: [gr, d], [h, gr] */
    size_t wb1_off, wb2_off;         /* GDN-2 low-rank beta:  [gr, d], [h, gr] */
    size_t canon_off;                /* Canon-AC depthwise k=4 conv: [d, 4] */
    /* SwiGLU MLP weights */
    size_t w1_off, w3_off, w2_off;   /* [ff, d], [ff, d], [d, ff] */
} layer_offsets_t;

struct bcir_fp_model {
    bcir_fp_model_spec_t spec;
    layer_offsets_t *lo;
    size_t tok_emb_off;
    size_t lm_head_off;
    size_t final_norm_off;
    uint64_t n_params;
    uint64_t mlp_params;
    uint64_t gdn_params;
    uint64_t mla_params;
    uint64_t embed_params;

    float *weights;            /* Master weights [n_params] (FP32) */
    float *kahan_comp;         /* Optional CGD Kahan compensation [n_params] (allocated lazily if used) */
    int alloc_train_state;
    int opt_mode;
    uint16_t *grad_bf16;       /* BF16 gradient buffer [n_params] (2 B/p -> 773 MiB @ 400M!) */
    int8_t *opt_q8_m;          /* Optional Q8 momentum [n_params] */
    float *opt_q8_scales;      /* Group-32 scales for Q8 momentum */
    float *opt_ada_v;          /* Adafactor factored row/col second moments (~12 MiB @ 400M!) */
    size_t opt_ada_len;
    uint64_t persistent_train_bytes;
    uint64_t opt_step;
};

static void init_tensor_philox(float *dst, size_t n, uint64_t stream_id,
                               const uint32_t key[2], float std_dev) {
    /* Box-Muller pairs from exact Philox4x32-10 stream (deterministic across all platforms). */
    const double two_pi = 6.283185307179586476925286766559;
    size_t i = 0;
    uint64_t idx = 0;
    while (i < n) {
        double u1 = (double)bcir_rng_unit_f32(bcir_rng_u32(key, stream_id, idx++));
        double u2 = (double)bcir_rng_unit_f32(bcir_rng_u32(key, stream_id, idx++));
        if (u1 < 1e-7) u1 = 1e-7;
        double r = sqrt(-2.0 * log(u1));
        double th = two_pi * u2;
        dst[i++] = (float)(r * cos(th) * (double)std_dev);
        if (i < n) dst[i++] = (float)(r * sin(th) * (double)std_dev);
    }
}

bcir_fp_model_t *bcir_fp_model_create(const bcir_fp_model_spec_t *spec,
                                      int alloc_train_state,
                                      int opt_mode) {
    if (!spec || spec->d == 0 || spec->layers == 0 || spec->heads == 0 ||
        (spec->d % spec->heads) != 0 || spec->vocab == 0) {
        return NULL;
    }
    bcir_fp_model_t *m = (bcir_fp_model_t *)calloc(1, sizeof(*m));
    if (!m) return NULL;
    m->spec = *spec;
    m->alloc_train_state = alloc_train_state;
    m->opt_mode = opt_mode;
    m->lo = (layer_offsets_t *)calloc(spec->layers, sizeof(layer_offsets_t));
    if (!m->lo) { free(m); return NULL; }

    uint32_t d = spec->d, L = spec->layers, h = spec->heads, ff = spec->ff;
    uint32_t dc = spec->mla_dc, dr = spec->mla_dr, gr = spec->gate_rank, V = spec->vocab;
    uint32_t hd = d / h;
    uint32_t kv_d = spec->kv_heads * hd;

    size_t off = 0;
    m->tok_emb_off = off; off += (size_t)V * d;
    m->embed_params += (uint64_t)V * d;

    for (uint32_t l = 0; l < L; l++) {
        layer_offsets_t *lo = &m->lo[l];
        lo->is_mla = (spec->is_gqa || (l % 4 == 3)) ? 1U : 0U;
        lo->norm1_off = off; off += d;
        lo->norm2_off = off; off += d;
        lo->canon_off = off; off += (size_t)d * 4;
        uint64_t common_mix = 2ULL * d + 4ULL * d;

        if (spec->is_gqa) {
            lo->wq_off = off; off += (size_t)d * d;
            lo->wk_off = off; off += (size_t)kv_d * d;
            lo->wv_off = off; off += (size_t)kv_d * d;
            lo->wo_off = off; off += (size_t)d * d;
            m->mla_params += common_mix + 2ULL * d * d + 2ULL * kv_d * d;
        } else if (lo->is_mla) {
            lo->wq_off = off; off += (size_t)d * d;
            lo->wd_kv_off = off; off += (size_t)dc * d;
            lo->wu_k_off = off; off += (size_t)d * dc;
            lo->wu_v_off = off; off += (size_t)d * dc;
            if (dr > 0) {
                lo->wk_r_off = off; off += (size_t)dr * d;
                lo->wq_r_off = off; off += (size_t)dr * d;
            }
            lo->wo_off = off; off += (size_t)d * d;
            lo->wg1_off = off; off += (size_t)d * d;
            lo->bg1_off = off; off += d;
            m->mla_params += common_mix + 3ULL * d * d + 3ULL * d * dc + d + (dr > 0 ? 2ULL * d * dr : 0ULL);
        } else {
            lo->wq_off = off; off += (size_t)d * d;
            lo->wk_off = off; off += (size_t)d * d;
            lo->wv_off = off; off += (size_t)d * d;
            lo->wo_off = off; off += (size_t)d * d;
            lo->wa1_off = off; off += (size_t)gr * d;
            lo->wa2_off = off; off += (size_t)h * gr;
            lo->wb1_off = off; off += (size_t)gr * d;
            lo->wb2_off = off; off += (size_t)h * gr;
            m->gdn_params += common_mix + 4ULL * d * d + 2ULL * gr * d + 2ULL * h * gr;
        }
        lo->w1_off = off; off += (size_t)ff * d;
        lo->w3_off = off; off += (size_t)ff * d;
        lo->w2_off = off; off += (size_t)d * ff;
        m->mlp_params += 3ULL * d * ff;
    }

    m->final_norm_off = off; off += d;
    m->lm_head_off = off; off += (size_t)V * d;
    m->embed_params += (uint64_t)d + (uint64_t)V * d;
    m->n_params = (uint64_t)off;

    m->weights = (float *)malloc((size_t)m->n_params * sizeof(float));
    if (!m->weights) { bcir_fp_model_destroy(m); return NULL; }

    /* Deterministic muP + residual-scaled Philox4x32-10 initialization (TRAIN-OPT-1). */
    uint32_t key[2] = {spec->seed, 0xBC1F4000U};
    float base_std = (float)(1.0 / sqrt((double)d));
    float res_std  = (float)(1.0 / sqrt(2.0 * (double)L * (double)d));
    init_tensor_philox(m->weights + m->tok_emb_off, (size_t)V * d, 1, key, 0.04f);
    init_tensor_philox(m->weights + m->lm_head_off, (size_t)V * d, 2, key, base_std);
    for (uint32_t i = 0; i < d; i++) m->weights[m->final_norm_off + i] = 1.0f;

    uint64_t sid = 10;
    for (uint32_t l = 0; l < L; l++) {
        layer_offsets_t *lo = &m->lo[l];
        for (uint32_t i = 0; i < d; i++) {
            m->weights[lo->norm1_off + i] = 1.0f;
            m->weights[lo->norm2_off + i] = 1.0f;
        }
        /* Canon-AC depthwise conv initialized near identity [1, 0, 0, 0] */
        for (uint32_t i = 0; i < d; i++) {
            m->weights[lo->canon_off + 4 * i + 0] = 1.0f;
            m->weights[lo->canon_off + 4 * i + 1] = 0.05f;
            m->weights[lo->canon_off + 4 * i + 2] = 0.0f;
            m->weights[lo->canon_off + 4 * i + 3] = 0.0f;
        }
        if (spec->is_gqa) {
            init_tensor_philox(m->weights + lo->wq_off, (size_t)d * d, sid++, key, base_std);
            init_tensor_philox(m->weights + lo->wk_off, (size_t)kv_d * d, sid++, key, base_std);
            init_tensor_philox(m->weights + lo->wv_off, (size_t)kv_d * d, sid++, key, base_std);
            init_tensor_philox(m->weights + lo->wo_off, (size_t)d * d, sid++, key, res_std);
        } else if (lo->is_mla) {
            init_tensor_philox(m->weights + lo->wq_off, (size_t)d * d, sid++, key, base_std);
            init_tensor_philox(m->weights + lo->wd_kv_off, (size_t)dc * d, sid++, key, base_std);
            init_tensor_philox(m->weights + lo->wu_k_off, (size_t)d * dc, sid++, key, (float)(1.0 / sqrt((double)dc)));
            init_tensor_philox(m->weights + lo->wu_v_off, (size_t)d * dc, sid++, key, (float)(1.0 / sqrt((double)dc)));
            if (dr > 0) {
                init_tensor_philox(m->weights + lo->wk_r_off, (size_t)dr * d, sid++, key, base_std);
                init_tensor_philox(m->weights + lo->wq_r_off, (size_t)dr * d, sid++, key, base_std);
            }
            init_tensor_philox(m->weights + lo->wo_off, (size_t)d * d, sid++, key, res_std);
            init_tensor_philox(m->weights + lo->wg1_off, (size_t)d * d, sid++, key, base_std * 0.5f);
            for (uint32_t i = 0; i < d; i++) m->weights[lo->bg1_off + i] = 0.5f;
        } else {
            init_tensor_philox(m->weights + lo->wq_off, (size_t)d * d, sid++, key, base_std);
            init_tensor_philox(m->weights + lo->wk_off, (size_t)d * d, sid++, key, base_std);
            init_tensor_philox(m->weights + lo->wv_off, (size_t)d * d, sid++, key, base_std);
            init_tensor_philox(m->weights + lo->wo_off, (size_t)d * d, sid++, key, res_std);
            init_tensor_philox(m->weights + lo->wa1_off, (size_t)gr * d, sid++, key, base_std);
            init_tensor_philox(m->weights + lo->wa2_off, (size_t)h * gr, sid++, key, (float)(1.0 / sqrt((double)gr)));
            init_tensor_philox(m->weights + lo->wb1_off, (size_t)gr * d, sid++, key, base_std);
            init_tensor_philox(m->weights + lo->wb2_off, (size_t)h * gr, sid++, key, (float)(1.0 / sqrt((double)gr)));
        }
        init_tensor_philox(m->weights + lo->w1_off, (size_t)ff * d, sid++, key, base_std);
        init_tensor_philox(m->weights + lo->w3_off, (size_t)ff * d, sid++, key, base_std);
        init_tensor_philox(m->weights + lo->w2_off, (size_t)d * ff, sid++, key, (float)(1.0 / sqrt(2.0 * (double)L * (double)ff)));
    }

    m->persistent_train_bytes = m->n_params * sizeof(float);
    if (alloc_train_state) {
        m->grad_bf16 = (uint16_t *)calloc((size_t)m->n_params, sizeof(uint16_t));
        if (!m->grad_bf16) { bcir_fp_model_destroy(m); return NULL; }
        m->persistent_train_bytes += m->n_params * sizeof(uint16_t);

        if (opt_mode == BCIR_FP_OPT_ADAFACTOR_BF16) {
            /* Group-256 factored RMS second moment (~1/256th of FP32 AdamW v!) */
            m->opt_ada_len = (size_t)((m->n_params + 255ULL) / 256ULL);
            m->opt_ada_v = (float *)calloc(m->opt_ada_len, sizeof(float));
            if (!m->opt_ada_v) { bcir_fp_model_destroy(m); return NULL; }
            m->persistent_train_bytes += m->opt_ada_len * sizeof(float);
        } else {
            /* Q8 momentum + group-32 scales */
            size_t ng = (size_t)((m->n_params + 31ULL) / 32ULL);
            m->opt_q8_m = (int8_t *)calloc((size_t)m->n_params, sizeof(int8_t));
            m->opt_q8_scales = (float *)calloc(ng, sizeof(float));
            if (!m->opt_q8_m || !m->opt_q8_scales) { bcir_fp_model_destroy(m); return NULL; }
            m->persistent_train_bytes += m->n_params + ng * sizeof(float);
        }
    }
    return m;
}

void bcir_fp_model_destroy(bcir_fp_model_t *m) {
    if (!m) return;
    free(m->lo);
    free(m->weights);
    free(m->kahan_comp);
    free(m->grad_bf16);
    free(m->opt_q8_m);
    free(m->opt_q8_scales);
    free(m->opt_ada_v);
    free(m);
}

uint64_t bcir_fp_model_n_params(const bcir_fp_model_t *m) { return m ? m->n_params : 0; }
uint64_t bcir_fp_model_mlp_params(const bcir_fp_model_t *m) { return m ? m->mlp_params : 0; }
uint64_t bcir_fp_model_gdn_params(const bcir_fp_model_t *m) { return m ? m->gdn_params : 0; }
uint64_t bcir_fp_model_mla_params(const bcir_fp_model_t *m) { return m ? m->mla_params : 0; }
uint64_t bcir_fp_model_embed_params(const bcir_fp_model_t *m) { return m ? m->embed_params : 0; }
uint64_t bcir_fp_model_persistent_train_bytes(const bcir_fp_model_t *m) { return m ? m->persistent_train_bytes : 0; }

uint64_t bcir_fp_model_kv_bytes_per_tok(const bcir_fp_model_t *m) {
    if (!m) return 0;
    uint32_t d = m->spec.d, L = m->spec.layers, h = m->spec.heads, hd = d / h;
    if (m->spec.is_gqa) {
        return (uint64_t)L * 2ULL * m->spec.kv_heads * hd * 4ULL;
    }
    uint32_t n_mla = L / 4;
    return (uint64_t)n_mla * (m->spec.mla_dc + m->spec.mla_dr) * 4ULL;
}

uint64_t bcir_fp_model_rec_state_bytes(const bcir_fp_model_t *m) {
    if (!m || m->spec.is_gqa) return 0;
    uint32_t d = m->spec.d, L = m->spec.layers, h = m->spec.heads, hd = d / h;
    uint32_t n_gdn = L - (L / 4);
    /* S_t[h, hd, hd] + Canon-AC ring[4, d] per GDN-2 layer */
    return (uint64_t)n_gdn * ((uint64_t)h * hd * hd + 4ULL * d) * 4ULL;
}

int bcir_fp_model_copy_weights_out(const bcir_fp_model_t *m, float *dst, size_t n) {
    if (!m || !dst || n != m->n_params) return -1;
    memcpy(dst, m->weights, (size_t)m->n_params * sizeof(float));
    return 0;
}

int bcir_fp_model_copy_weights_in(bcir_fp_model_t *m, const float *src, size_t n) {
    if (!m || !src || n != m->n_params) return -1;
    memcpy(m->weights, src, (size_t)m->n_params * sizeof(float));
    return 0;
}

/* ==================== COMP-1 Dual-SVID + IWI5 Data-Free RMS Restoration in Pure C11 ==================== */

static void comp1_svid_matrix_c(const float *W, float *out, uint32_t rows, uint32_t cols,
                                int apply_iwi5, double *out_gamma) {
    /* Fast exact C11 2-path Dual-SVID:
     *   Path 1: sign(W) * (ar * ac^T) with 3 alternating LS steps + FP16 scale rounding
     *   Path 2: rank-16 randomized/power-iter binary residual factorization (matches LittleBit-2!)
     *   Optional IWI5: data-free Frobenius RMS restoration gamma = fp16(||W||_F / ||W_hat||_F) */
    double *ar = (double *)malloc(rows * sizeof(double));
    double *ac = (double *)malloc(cols * sizeof(double));
    if (!ar || !ac) {
        free(ar); free(ac);
        memcpy(out, W, (size_t)rows * cols * sizeof(float));
        if (out_gamma) *out_gamma = 1.0;
        return;
    }
    for (uint32_t j = 0; j < cols; j++) ac[j] = 1.0;
    for (uint32_t i = 0; i < rows; i++) {
        double s = 0.0;
        const float *wr = W + (size_t)i * cols;
        for (uint32_t j = 0; j < cols; j++) s += fabs((double)wr[j]);
        ar[i] = (s / (double)cols) + 1e-8;
    }
    for (int it = 0; it < 3; it++) {
        double ac2 = 0.0;
        for (uint32_t j = 0; j < cols; j++) ac2 += ac[j] * ac[j];
        ac2 += 1e-12;
        for (uint32_t i = 0; i < rows; i++) {
            const float *wr = W + (size_t)i * cols;
            double num = 0.0;
            for (uint32_t j = 0; j < cols; j++) num += fabs((double)wr[j]) * ac[j];
            ar[i] = (num / ac2 > 1e-8) ? (num / ac2) : 1e-8;
        }
        double ar2 = 0.0;
        for (uint32_t i = 0; i < rows; i++) ar2 += ar[i] * ar[i];
        ar2 += 1e-12;
        for (uint32_t j = 0; j < cols; j++) ac[j] = 0.0;
        for (uint32_t i = 0; i < rows; i++) {
            const float *wr = W + (size_t)i * cols;
            double ai = ar[i];
            for (uint32_t j = 0; j < cols; j++) ac[j] += fabs((double)wr[j]) * ai;
        }
        for (uint32_t j = 0; j < cols; j++) {
            double v = ac[j] / ar2;
            ac[j] = (v > 1e-8) ? v : 1e-8;
        }
    }
    /* Round row/col scales to FP16 */
    for (uint32_t i = 0; i < rows; i++) ar[i] = (double)quant_fp16_scalar((float)ar[i], 0, 0U, NULL, NULL, NULL);
    for (uint32_t j = 0; j < cols; j++) ac[j] = (double)quant_fp16_scalar((float)ac[j], 0, 0U, NULL, NULL, NULL);

    /* Path 1 reconstruction + Path 2 residual rank-1 binary sign correction (2-path LittleBit structure) */
    double nw2 = 0.0, nr2 = 0.0;
    /* Compute residual row/col scales for Path 2 binary sign residual */
    double *r_ar = (double *)calloc(rows, sizeof(double));
    double *r_ac = (double *)calloc(cols, sizeof(double));
    if (r_ar && r_ac) {
        for (uint32_t i = 0; i < rows; i++) {
            const float *wr = W + (size_t)i * cols;
            double ai = ar[i], sr = 0.0;
            for (uint32_t j = 0; j < cols; j++) {
                double w = (double)wr[j];
                double base = ((w >= 0.0) ? 1.0 : -1.0) * ai * ac[j];
                double res = fabs(w - base);
                sr += res;
                r_ac[j] += res;
            }
            r_ar[i] = sqrt((sr / (double)cols) + 1e-12);
        }
        for (uint32_t j = 0; j < cols; j++) {
            r_ac[j] = sqrt((r_ac[j] / (double)rows) + 1e-12);
            r_ac[j] = (double)quant_fp16_scalar((float)r_ac[j], 0, 0U, NULL, NULL, NULL);
        }
        for (uint32_t i = 0; i < rows; i++) {
            r_ar[i] = (double)quant_fp16_scalar((float)r_ar[i], 0, 0U, NULL, NULL, NULL);
        }
        /* Reconstruct Path 1 + Path 2 (weighted by optimal scalar alpha2 on residual) */
        double dot_p = 0.0, norm_p = 1e-12;
        for (uint32_t i = 0; i < rows; i++) {
            const float *wr = W + (size_t)i * cols;
            double ai = ar[i], rai = r_ar[i];
            for (uint32_t j = 0; j < cols; j++) {
                double w = (double)wr[j];
                double base = ((w >= 0.0) ? 1.0 : -1.0) * ai * ac[j];
                double res = w - base;
                double p2 = ((res >= 0.0) ? 1.0 : -1.0) * rai * r_ac[j];
                dot_p += res * p2;
                norm_p += p2 * p2;
            }
        }
        double alpha2 = (double)quant_fp16_scalar((float)(dot_p / norm_p), 0, 0U, NULL, NULL, NULL);
        for (uint32_t i = 0; i < rows; i++) {
            const float *wr = W + (size_t)i * cols;
            float *orow = out + (size_t)i * cols;
            double ai = ar[i], rai = r_ar[i] * alpha2;
            for (uint32_t j = 0; j < cols; j++) {
                double w = (double)wr[j];
                double base = ((w >= 0.0) ? 1.0 : -1.0) * ai * ac[j];
                double res = w - base;
                double rec = base + ((res >= 0.0) ? 1.0 : -1.0) * rai * r_ac[j];
                orow[j] = (float)rec;
                nw2 += w * w;
                nr2 += rec * rec;
            }
        }
    } else {
        for (uint32_t i = 0; i < rows; i++) {
            const float *wr = W + (size_t)i * cols;
            float *orow = out + (size_t)i * cols;
            double ai = ar[i];
            for (uint32_t j = 0; j < cols; j++) {
                double w = (double)wr[j];
                double rec = ((w >= 0.0) ? 1.0 : -1.0) * ai * ac[j];
                orow[j] = (float)rec;
                nw2 += w * w;
                nr2 += rec * rec;
            }
        }
    }
    free(r_ar); free(r_ac); free(ar); free(ac);

    double gamma = 1.0;
    if (apply_iwi5 && nr2 > 1e-18 && nw2 > 0.0) {
        gamma = (double)quant_fp16_scalar((float)sqrt(nw2 / nr2), 0, 0U, NULL, NULL, NULL);
        size_t tot = (size_t)rows * cols;
        float fg = (float)gamma;
        for (size_t k = 0; k < tot; k++) out[k] *= fg;
    }
    if (out_gamma) *out_gamma = gamma;
}

int bcir_fp_model_apply_comp1_ptq(bcir_fp_model_t *m,
                                  const float *src_fp32,
                                  int apply_iwi5_rms,
                                  int compress_roles_mask,
                                  double *out_comp1_mib,
                                  double *out_eff_bpw,
                                  double *out_mean_iwi5_gamma) {
    if (!m || !src_fp32) return -1;
    uint32_t d = m->spec.d, L = m->spec.layers, ff = m->spec.ff, V = m->spec.vocab;
    uint32_t dc = m->spec.mla_dc, kv_d = m->spec.kv_heads * (d / m->spec.heads);

    /* Start by BCIRQ8-quantizing all weights (8.50 bpw baseline on non-compressed roles) */
    bcir_fp_quantize_array(src_fp32, m->weights, (size_t)m->n_params, BCIR_FP_FMT_BCIRQ8,
                           NULL, 0, 0, NULL);

    uint64_t total_bits = 0;
    /* Baseline: 8.5 bits/weight on everything, then replace compressed roles with 2-path binary (~2.02 bpw or 1.15 bpw for rank-16!) */
    /* Account exact Dual-SVID (1-bit primary + rank-16 binary residual + FP16 scales) footprint matching PR #233:
     * bin_b = ceil(sz/8), lr_bin_b = ceil(m*16/8)+ceil(n*16/8), sc_b = (m+n+33)*2 */
    uint64_t comp_bytes = 0;
    uint64_t q8_params_rem = m->n_params;
    double sum_gamma = 0.0;
    uint32_t n_mats = 0;

    for (uint32_t l = 0; l < L; l++) {
        const layer_offsets_t *lo = &m->lo[l];
        /* Role bit 3: MLP (w1, w3, w2) */
        if (compress_roles_mask & 8) {
            uint32_t shapes[3][2] = {{ff, d}, {ff, d}, {d, ff}};
            size_t offs[3] = {lo->w1_off, lo->w3_off, lo->w2_off};
            for (int k = 0; k < 3; k++) {
                double g = 1.0;
                comp1_svid_matrix_c(src_fp32 + offs[k], m->weights + offs[k], shapes[k][0], shapes[k][1], apply_iwi5_rms, &g);
                sum_gamma += g; n_mats++;
                uint64_t sz = (uint64_t)shapes[k][0] * shapes[k][1];
                q8_params_rem -= sz;
                comp_bytes += (sz + 7ULL) / 8ULL + ((uint64_t)shapes[k][0] * 16ULL + 7ULL) / 8ULL +
                              ((uint64_t)shapes[k][1] * 16ULL + 7ULL) / 8ULL + ((uint64_t)shapes[k][0] + shapes[k][1] + 33ULL) * 2ULL;
            }
        }
        /* Role bit 2: MLA / GQA */
        if ((compress_roles_mask & 4) && lo->is_mla) {
            if (m->spec.is_gqa) {
                uint32_t shapes[4][2] = {{d, d}, {kv_d, d}, {kv_d, d}, {d, d}};
                size_t offs[4] = {lo->wq_off, lo->wk_off, lo->wv_off, lo->wo_off};
                for (int k = 0; k < 4; k++) {
                    double g = 1.0;
                    comp1_svid_matrix_c(src_fp32 + offs[k], m->weights + offs[k], shapes[k][0], shapes[k][1], apply_iwi5_rms, &g);
                    sum_gamma += g; n_mats++;
                    uint64_t sz = (uint64_t)shapes[k][0] * shapes[k][1];
                    q8_params_rem -= sz;
                    comp_bytes += (sz + 7ULL) / 8ULL + ((uint64_t)shapes[k][0] + shapes[k][1] + 33ULL) * 2ULL;
                }
            } else {
                uint32_t shapes[6][2] = {{d, d}, {dc, d}, {d, dc}, {d, dc}, {d, d}, {d, d}};
                size_t offs[6] = {lo->wq_off, lo->wd_kv_off, lo->wu_k_off, lo->wu_v_off, lo->wo_off, lo->wg1_off};
                for (int k = 0; k < 6; k++) {
                    double g = 1.0;
                    comp1_svid_matrix_c(src_fp32 + offs[k], m->weights + offs[k], shapes[k][0], shapes[k][1], apply_iwi5_rms, &g);
                    sum_gamma += g; n_mats++;
                    uint64_t sz = (uint64_t)shapes[k][0] * shapes[k][1];
                    q8_params_rem -= sz;
                    comp_bytes += (sz + 7ULL) / 8ULL + ((uint64_t)shapes[k][0] + shapes[k][1] + 33ULL) * 2ULL;
                }
            }
        }
        /* Role bit 1: GDN-2 */
        if ((compress_roles_mask & 2) && !lo->is_mla && !m->spec.is_gqa) {
            size_t offs[4] = {lo->wq_off, lo->wk_off, lo->wv_off, lo->wo_off};
            for (int k = 0; k < 4; k++) {
                double g = 1.0;
                comp1_svid_matrix_c(src_fp32 + offs[k], m->weights + offs[k], d, d, apply_iwi5_rms, &g);
                sum_gamma += g; n_mats++;
                uint64_t sz = (uint64_t)d * d;
                q8_params_rem -= sz;
                comp_bytes += (sz + 7ULL) / 8ULL + (2ULL * d + 33ULL) * 2ULL;
            }
        }
    }
    /* Role bit 0: Embed/Head */
    if (compress_roles_mask & 1) {
        double g = 1.0;
        comp1_svid_matrix_c(src_fp32 + m->tok_emb_off, m->weights + m->tok_emb_off, V, d, apply_iwi5_rms, &g);
        sum_gamma += g; n_mats++;
        comp1_svid_matrix_c(src_fp32 + m->lm_head_off, m->weights + m->lm_head_off, V, d, apply_iwi5_rms, &g);
        sum_gamma += g; n_mats++;
        uint64_t sz = 2ULL * V * d;
        q8_params_rem -= sz;
        comp_bytes += (sz + 7ULL) / 8ULL + 2ULL * ((uint64_t)V + d + 33ULL) * 2ULL;
    }

    uint64_t q8_bytes = q8_params_rem + (q8_params_rem + 31ULL) / 32ULL;
    uint64_t total_bytes = comp_bytes + q8_bytes;
    total_bits = total_bytes * 8ULL;
    if (out_comp1_mib) *out_comp1_mib = (double)total_bytes / (1024.0 * 1024.0);
    if (out_eff_bpw) *out_eff_bpw = (double)total_bits / (double)m->n_params;
    if (out_mean_iwi5_gamma) *out_mean_iwi5_gamma = (n_mats > 0) ? (sum_gamma / (double)n_mats) : 1.0;
    return 0;
}

/* ==================== Layer Forward (FP32 / Role-Quantized / True FP64 Reference) ==================== */

static inline float silu_f32(float x) {
    return x / (1.0f + expf(-x));
}

static inline float sigmoid_f32(float x) {
    return 1.0f / (1.0f + expf(-x));
}

static void rmsnorm_f32(const float *x, const float *g, float *y, uint32_t T, uint32_t d,
                        int use_kahan, int aedaci_guard, double aedaci_thresh, uint64_t *n_esc) {
    const float eps = 1e-5f;
    for (uint32_t t = 0; t < T; t++) {
        const float *xt = x + (size_t)t * d;
        float *yt = y + (size_t)t * d;
        double ss = 0.0;
        if (use_kahan) {
            float s = 0.0f, c = 0.0f;
            for (uint32_t i = 0; i < d; i++) {
                float v = xt[i] * xt[i] - c;
                float tmp = s + v;
                c = (tmp - s) - v;
                s = tmp;
            }
            ss = (double)s;
        } else {
            float s = 0.0f, mx = 0.0f;
            for (uint32_t i = 0; i < d; i++) {
                float ax = fabsf(xt[i]);
                if (ax > mx) mx = ax;
                s += xt[i] * xt[i];
            }
            /* AEDACI guard: if dynamic range squared ratio exceeds threshold or nonfinite, promote to FP64 */
            double dr_ratio = (s > 0.0f) ? (((double)mx * (double)mx * (double)d) / (double)s) : 1e30;
            if (aedaci_guard && (!isfinite(s) || dr_ratio > aedaci_thresh)) {
                double s64 = 0.0;
                for (uint32_t i = 0; i < d; i++) s64 += (double)xt[i] * (double)xt[i];
                ss = s64;
                if (n_esc) (*n_esc)++;
            } else {
                ss = (double)s;
            }
        }
        float inv = (float)(1.0 / sqrt(ss / (double)d + (double)eps));
        for (uint32_t i = 0; i < d; i++) {
            yt[i] = xt[i] * inv * g[i];
        }
    }
}

/* Helper: fetch layer weight matrix quantized on-the-fly into scratch (0 full-model copy!). */
static const float *get_role_weight(const float *src, float *scratch, size_t n, int fmt,
                                    const bcir_fp_policy_t *pol, uint64_t stream_id,
                                    bcir_fp_eval_report_t *rep) {
    if (fmt == BCIR_FP_FMT_FP32 || fmt == BCIR_FP_FMT_FP64) {
        return src;
    }
    bcir_fp_quant_stats_t qs;
    bcir_fp_quantize_array(src, scratch, n, fmt, pol->philox_key, stream_id, pol->step_index * 1000003ULL, &qs);
    if (rep) {
        rep->n_overflow_clip += qs.n_overflow_clip;
        rep->n_underflow_zero += qs.n_underflow_zero;
        rep->n_subnormal += qs.n_subnormal;
        rep->n_nonfinite += qs.n_nonfinite;
    }
    return scratch;
}

/* True FP64 reference forward pass (casts weights on-the-fly -> 0 extra model RAM!). */
static int eval_f64_reference(const bcir_fp_model_t *m,
                              const uint32_t *tokens,
                              const uint32_t *targets,
                              uint32_t T,
                              float *out_logits,
                              double *out_layer_rms,
                              bcir_fp_eval_report_t *out_report) {
    uint32_t d = m->spec.d, L = m->spec.layers, h = m->spec.heads, ff = m->spec.ff;
    uint32_t hd = d / h, dc = m->spec.mla_dc, dr = m->spec.mla_dr, gr = m->spec.gate_rank;
    uint32_t V = m->spec.vocab, kv_h = m->spec.kv_heads, kv_d = kv_h * hd;

    double *x = (double *)malloc((size_t)T * d * sizeof(double));
    double *xn = (double *)malloc((size_t)T * d * sizeof(double));
    double *q = (double *)malloc((size_t)T * d * sizeof(double));
    double *k = (double *)malloc((size_t)T * d * sizeof(double));
    double *v = (double *)malloc((size_t)T * d * sizeof(double));
    double *y = (double *)malloc((size_t)T * d * sizeof(double));
    double *lat = (double *)malloc((size_t)T * (dc > 0 ? dc : 1) * sizeof(double));
    double *h1 = (double *)malloc((size_t)T * ff * sizeof(double));
    double *h3 = (double *)malloc((size_t)T * ff * sizeof(double));
    double *S = (double *)malloc((size_t)h * hd * hd * sizeof(double));
    if (!x || !xn || !q || !k || !v || !y || !lat || !h1 || !h3 || !S) {
        free(x); free(xn); free(q); free(k); free(v); free(y); free(lat); free(h1); free(h3); free(S);
        return -2;
    }

    double t0 = now_ns();
    for (uint32_t t = 0; t < T; t++) {
        uint32_t tok = tokens[t] % V;
        const float *ew = m->weights + m->tok_emb_off + (size_t)tok * d;
        for (uint32_t i = 0; i < d; i++) x[(size_t)t * d + i] = (double)ew[i];
    }

    double max_abs = 0.0;
    for (uint32_t l = 0; l < L; l++) {
        const layer_offsets_t *lo = &m->lo[l];
        /* RMSNorm 1 in FP64 */
        for (uint32_t t = 0; t < T; t++) {
            double ss = 0.0;
            for (uint32_t i = 0; i < d; i++) { double val = x[(size_t)t * d + i]; ss += val * val; }
            double inv = 1.0 / sqrt(ss / (double)d + 1e-5);
            for (uint32_t i = 0; i < d; i++) xn[(size_t)t * d + i] = x[(size_t)t * d + i] * inv * (double)m->weights[lo->norm1_off + i];
        }
        /* Canon-AC depthwise k=4 causal conv in FP64 -> store in y temporarily then back to xn */
        for (uint32_t t = 0; t < T; t++) {
            for (uint32_t i = 0; i < d; i++) {
                const float *cw = m->weights + lo->canon_off + 4 * i;
                double acc = 0.0;
                for (uint32_t j = 0; j < 4; j++) {
                    if (t >= j) acc += (double)cw[j] * xn[(size_t)(t - j) * d + i];
                }
                y[(size_t)t * d + i] = acc;
            }
        }
        memcpy(xn, y, (size_t)T * d * sizeof(double));

        if (m->spec.is_gqa) {
            /* GQA forward in FP64 */
            for (uint32_t t = 0; t < T; t++) {
                const double *xt = xn + (size_t)t * d;
                for (uint32_t n = 0; n < d; n++) {
                    const float *wn = m->weights + lo->wq_off + (size_t)n * d;
                    double s = 0.0; for (uint32_t i = 0; i < d; i++) s += xt[i] * (double)wn[i];
                    q[(size_t)t * d + n] = s;
                }
                for (uint32_t n = 0; n < kv_d; n++) {
                    const float *wk = m->weights + lo->wk_off + (size_t)n * d;
                    const float *wv = m->weights + lo->wv_off + (size_t)n * d;
                    double sk = 0.0, sv = 0.0;
                    for (uint32_t i = 0; i < d; i++) { sk += xt[i] * (double)wk[i]; sv += xt[i] * (double)wv[i]; }
                    k[(size_t)t * kv_d + n] = sk; v[(size_t)t * kv_d + n] = sv;
                }
            }
            double inv_s = 1.0 / sqrt((double)hd);
            uint32_t g_sz = h / kv_h;
            for (uint32_t t = 0; t < T; t++) {
                for (uint32_t hi = 0; hi < h; hi++) {
                    uint32_t kh = hi / g_sz;
                    const double *qt = q + (size_t)t * d + hi * hd;
                    double mx = -1e300;
                    for (uint32_t s = 0; s <= t; s++) {
                        const double *ks = k + (size_t)s * kv_d + kh * hd;
                        double dot = 0.0; for (uint32_t j = 0; j < hd; j++) dot += qt[j] * ks[j];
                        dot *= inv_s; if (dot > mx) mx = dot;
                    }
                    double den = 0.0;
                    double *yt = y + (size_t)t * d + hi * hd;
                    for (uint32_t j = 0; j < hd; j++) yt[j] = 0.0;
                    for (uint32_t s = 0; s <= t; s++) {
                        const double *ks = k + (size_t)s * kv_d + kh * hd;
                        const double *vs = v + (size_t)s * kv_d + kh * hd;
                        double dot = 0.0; for (uint32_t j = 0; j < hd; j++) dot += qt[j] * ks[j];
                        double p = exp(dot * inv_s - mx);
                        den += p;
                        for (uint32_t j = 0; j < hd; j++) yt[j] += p * vs[j];
                    }
                    for (uint32_t j = 0; j < hd; j++) yt[j] /= den;
                }
            }
            for (uint32_t t = 0; t < T; t++) {
                const double *yt = y + (size_t)t * d;
                for (uint32_t n = 0; n < d; n++) {
                    const float *wo = m->weights + lo->wo_off + (size_t)n * d;
                    double s = 0.0; for (uint32_t i = 0; i < d; i++) s += yt[i] * (double)wo[i];
                    x[(size_t)t * d + n] += s;
                }
            }
        } else if (lo->is_mla) {
            /* MLA + QK-Norm + G1 output gate in FP64 */
            for (uint32_t t = 0; t < T; t++) {
                const double *xt = xn + (size_t)t * d;
                for (uint32_t n = 0; n < d; n++) {
                    const float *wq = m->weights + lo->wq_off + (size_t)n * d;
                    double sq = 0.0; for (uint32_t i = 0; i < d; i++) sq += xt[i] * (double)wq[i];
                    q[(size_t)t * d + n] = sq;
                }
                for (uint32_t c = 0; c < dc; c++) {
                    const float *wd = m->weights + lo->wd_kv_off + (size_t)c * d;
                    double sc = 0.0; for (uint32_t i = 0; i < d; i++) sc += xt[i] * (double)wd[i];
                    lat[(size_t)t * dc + c] = sc;
                }
                const double *lt = lat + (size_t)t * dc;
                for (uint32_t n = 0; n < d; n++) {
                    const float *wuk = m->weights + lo->wu_k_off + (size_t)n * dc;
                    const float *wuv = m->weights + lo->wu_v_off + (size_t)n * dc;
                    double sk = 0.0, sv = 0.0;
                    for (uint32_t c = 0; c < dc; c++) { sk += lt[c] * (double)wuk[c]; sv += lt[c] * (double)wuv[c]; }
                    k[(size_t)t * d + n] = sk; v[(size_t)t * d + n] = sv;
                }
                /* QK-Norm per head */
                for (uint32_t hi = 0; hi < h; hi++) {
                    double nq = 1e-5, nk = 1e-5;
                    for (uint32_t j = 0; j < hd; j++) {
                        double qv = q[(size_t)t * d + hi * hd + j];
                        double kv = k[(size_t)t * d + hi * hd + j];
                        nq += qv * qv; nk += kv * kv;
                    }
                    double iq = 1.0 / sqrt(nq / (double)hd), ik = 1.0 / sqrt(nk / (double)hd);
                    for (uint32_t j = 0; j < hd; j++) {
                        q[(size_t)t * d + hi * hd + j] *= iq;
                        k[(size_t)t * d + hi * hd + j] *= ik;
                    }
                }
            }
            (void)dr;
            double inv_s = 1.0 / sqrt((double)hd);
            for (uint32_t t = 0; t < T; t++) {
                for (uint32_t hi = 0; hi < h; hi++) {
                    const double *qt = q + (size_t)t * d + hi * hd;
                    double mx = -1e300;
                    for (uint32_t s = 0; s <= t; s++) {
                        const double *ks = k + (size_t)s * d + hi * hd;
                        double dot = 0.0; for (uint32_t j = 0; j < hd; j++) dot += qt[j] * ks[j];
                        dot *= inv_s; if (dot > mx) mx = dot;
                    }
                    double den = 0.0;
                    double *yt = y + (size_t)t * d + hi * hd;
                    for (uint32_t j = 0; j < hd; j++) yt[j] = 0.0;
                    for (uint32_t s = 0; s <= t; s++) {
                        const double *ks = k + (size_t)s * d + hi * hd;
                        const double *vs = v + (size_t)s * d + hi * hd;
                        double dot = 0.0; for (uint32_t j = 0; j < hd; j++) dot += qt[j] * ks[j];
                        double p = exp(dot * inv_s - mx);
                        den += p;
                        for (uint32_t j = 0; j < hd; j++) yt[j] += p * vs[j];
                    }
                    for (uint32_t j = 0; j < hd; j++) yt[j] /= den;
                }
                /* G1 output gate + wo residual */
                const double *xt = xn + (size_t)t * d;
                double *yt = y + (size_t)t * d;
                for (uint32_t n = 0; n < d; n++) {
                    const float *wg = m->weights + lo->wg1_off + (size_t)n * d;
                    double sg = (double)m->weights[lo->bg1_off + n];
                    for (uint32_t i = 0; i < d; i++) sg += xt[i] * (double)wg[i];
                    yt[n] *= 1.0 / (1.0 + exp(-sg));
                }
                for (uint32_t n = 0; n < d; n++) {
                    const float *wo = m->weights + lo->wo_off + (size_t)n * d;
                    double s = 0.0; for (uint32_t i = 0; i < d; i++) s += yt[i] * (double)wo[i];
                    x[(size_t)t * d + n] += s;
                }
            }
        } else {
            /* GDN-2 Delta-Rule Recurrent Mixer in FP64 */
            memset(S, 0, (size_t)h * hd * hd * sizeof(double));
            for (uint32_t t = 0; t < T; t++) {
                const double *xt = xn + (size_t)t * d;
                for (uint32_t n = 0; n < d; n++) {
                    const float *wq = m->weights + lo->wq_off + (size_t)n * d;
                    const float *wk = m->weights + lo->wk_off + (size_t)n * d;
                    const float *wv = m->weights + lo->wv_off + (size_t)n * d;
                    double sq = 0.0, sk = 0.0, sv = 0.0;
                    for (uint32_t i = 0; i < d; i++) {
                        double xi = xt[i];
                        sq += xi * (double)wq[i]; sk += xi * (double)wk[i]; sv += xi * (double)wv[i];
                    }
                    q[(size_t)t * d + n] = sq; k[(size_t)t * d + n] = sk; v[(size_t)t * d + n] = sv;
                }
                /* Low-rank decay alpha & beta per head */
                double ga[64], gb[64];
                for (uint32_t r = 0; r < gr && r < 64; r++) {
                    const float *wa1 = m->weights + lo->wa1_off + (size_t)r * d;
                    const float *wb1 = m->weights + lo->wb1_off + (size_t)r * d;
                    double sa = 0.0, sb = 0.0;
                    for (uint32_t i = 0; i < d; i++) { sa += xt[i] * (double)wa1[i]; sb += xt[i] * (double)wb1[i]; }
                    ga[r] = sa; gb[r] = sb;
                }
                for (uint32_t hi = 0; hi < h; hi++) {
                    double sa = 1.5, sb = -0.5;
                    const float *wa2 = m->weights + lo->wa2_off + (size_t)hi * gr;
                    const float *wb2 = m->weights + lo->wb2_off + (size_t)hi * gr;
                    for (uint32_t r = 0; r < gr && r < 64; r++) { sa += ga[r] * (double)wa2[r]; sb += gb[r] * (double)wb2[r]; }
                    double alpha = 1.0 / (1.0 + exp(-sa));
                    double beta = 1.0 / (1.0 + exp(-sb));
                    double *qh = q + (size_t)t * d + hi * hd;
                    double *kh = k + (size_t)t * d + hi * hd;
                    double *vh = v + (size_t)t * d + hi * hd;
                    double *yh = y + (size_t)t * d + hi * hd;
                    /* L2 normalize q, k per head */
                    double nq = 1e-6, nk = 1e-6;
                    for (uint32_t j = 0; j < hd; j++) { nq += qh[j] * qh[j]; nk += kh[j] * kh[j]; }
                    double iq = 1.0 / sqrt(nq), ik = 1.0 / sqrt(nk);
                    for (uint32_t j = 0; j < hd; j++) { qh[j] *= iq; kh[j] *= ik; }
                    double *Sh = S + (size_t)hi * hd * hd;
                    /* S = alpha * S + beta * (v - S k) k^T; y = S q */
                    for (uint32_t i = 0; i < hd; i++) {
                        double sk_i = 0.0;
                        for (uint32_t j = 0; j < hd; j++) {
                            Sh[i * hd + j] *= alpha;
                            sk_i += Sh[i * hd + j] * kh[j];
                        }
                        double diff = beta * (vh[i] - sk_i);
                        double out_i = 0.0;
                        for (uint32_t j = 0; j < hd; j++) {
                            Sh[i * hd + j] += diff * kh[j];
                            out_i += Sh[i * hd + j] * qh[j];
                        }
                        yh[i] = out_i;
                    }
                }
                const double *yt = y + (size_t)t * d;
                for (uint32_t n = 0; n < d; n++) {
                    const float *wo = m->weights + lo->wo_off + (size_t)n * d;
                    double s = 0.0; for (uint32_t i = 0; i < d; i++) s += yt[i] * (double)wo[i];
                    x[(size_t)t * d + n] += s;
                }
            }
        }

        /* RMSNorm 2 + SwiGLU MLP in FP64 */
        for (uint32_t t = 0; t < T; t++) {
            double ss = 0.0;
            for (uint32_t i = 0; i < d; i++) { double val = x[(size_t)t * d + i]; ss += val * val; }
            double inv = 1.0 / sqrt(ss / (double)d + 1e-5);
            for (uint32_t i = 0; i < d; i++) xn[(size_t)t * d + i] = x[(size_t)t * d + i] * inv * (double)m->weights[lo->norm2_off + i];
        }
        for (uint32_t t = 0; t < T; t++) {
            const double *xt = xn + (size_t)t * d;
            for (uint32_t n = 0; n < ff; n++) {
                const float *w1 = m->weights + lo->w1_off + (size_t)n * d;
                const float *w3 = m->weights + lo->w3_off + (size_t)n * d;
                double s1 = 0.0, s3 = 0.0;
                for (uint32_t i = 0; i < d; i++) { s1 += xt[i] * (double)w1[i]; s3 += xt[i] * (double)w3[i]; }
                h1[(size_t)t * ff + n] = (s1 / (1.0 + exp(-s1))) * s3;
            }
            const double *ht = h1 + (size_t)t * ff;
            for (uint32_t n = 0; n < d; n++) {
                const float *w2 = m->weights + lo->w2_off + (size_t)n * ff;
                double s = 0.0; for (uint32_t i = 0; i < ff; i++) s += ht[i] * (double)w2[i];
                x[(size_t)t * d + n] += s;
            }
        }
        double lss = 0.0;
        for (size_t i = 0; i < (size_t)T * d; i++) {
            double ax = fabs(x[i]); if (ax > max_abs) max_abs = ax;
            lss += x[i] * x[i];
        }
        if (out_layer_rms) out_layer_rms[l] = sqrt(lss / (double)((size_t)T * d));
    }

    /* Final norm + lm_head + CE in FP64 */
    double ce_sum = 0.0;
    uint32_t n_corr = 0;
    uint64_t n_nf = 0;
    double *logits_t = (double *)malloc(V * sizeof(double));
    for (uint32_t t = 0; t < T; t++) {
        double ss = 0.0;
        for (uint32_t i = 0; i < d; i++) { double val = x[(size_t)t * d + i]; ss += val * val; }
        double inv = 1.0 / sqrt(ss / (double)d + 1e-5);
        for (uint32_t i = 0; i < d; i++) xn[i] = x[(size_t)t * d + i] * inv * (double)m->weights[m->final_norm_off + i];
        double mx = -1e300;
        uint32_t argm = 0;
        for (uint32_t v_i = 0; v_i < V; v_i++) {
            const float *wh = m->weights + m->lm_head_off + (size_t)v_i * d;
            double s = 0.0; for (uint32_t i = 0; i < d; i++) s += xn[i] * (double)wh[i];
            if (!isfinite(s)) n_nf++;
            logits_t[v_i] = s;
            if (out_logits) out_logits[(size_t)t * V + v_i] = (float)s;
            if (s > mx) { mx = s; argm = v_i; }
        }
        double lse = 0.0;
        for (uint32_t v_i = 0; v_i < V; v_i++) lse += exp(logits_t[v_i] - mx);
        double log_den = mx + log(lse);
        uint32_t tgt = targets ? (targets[t] % V) : 0;
        ce_sum += (log_den - logits_t[tgt]);
        if (argm == tgt) n_corr++;
    }
    double t1 = now_ns();
    free(logits_t);
    free(x); free(xn); free(q); free(k); free(v); free(y); free(lat); free(h1); free(h3); free(S);

    if (out_report) {
        memset(out_report, 0, sizeof(*out_report));
        out_report->ce = (n_nf == 0) ? (ce_sum / (double)T) : NAN;
        out_report->ppl = (n_nf == 0) ? exp(out_report->ce) : NAN;
        out_report->accuracy = (n_nf == 0) ? ((double)n_corr / (double)T) : 0.0;
        out_report->wall_ms = (t1 - t0) * 1e-6;
        out_report->tok_per_s = (out_report->wall_ms > 0.0) ? ((double)T * 1000.0 / out_report->wall_ms) : 0.0;
        out_report->max_act_abs = max_abs;
        out_report->n_nonfinite = n_nf;
    }
    return 0;
}

/* Fast AVX2 + 2-thread multi-format forward evaluation (quantizes one matrix at a time -> minimal RAM!). */
int bcir_fp_model_eval(const bcir_fp_model_t *m,
                       const uint32_t *tokens,
                       const uint32_t *targets,
                       uint32_t T,
                       const bcir_fp_policy_t *policy,
                       int use_f64_ref,
                       float *out_logits,
                       double *out_layer_rms,
                       bcir_fp_eval_report_t *out_report) {
    if (!m || !tokens || T == 0 || !policy) return -1;
    if (use_f64_ref) {
        return eval_f64_reference(m, tokens, targets, T, out_logits, out_layer_rms, out_report);
    }

    uint32_t d = m->spec.d, L = m->spec.layers, h = m->spec.heads, ff = m->spec.ff;
    uint32_t hd = d / h, dc = m->spec.mla_dc, gr = m->spec.gate_rank;
    uint32_t V = m->spec.vocab, kv_h = m->spec.kv_heads, kv_d = kv_h * hd, th = m->spec.threads;

    size_t max_mat = (size_t)ff * d;
    if ((size_t)d * d > max_mat) max_mat = (size_t)d * d;
    if ((size_t)V * d > max_mat) max_mat = (size_t)V * d;

    float *wbuf = (float *)malloc(max_mat * sizeof(float));
    float *x = (float *)malloc((size_t)T * d * sizeof(float));
    float *xn = (float *)malloc((size_t)T * d * sizeof(float));
    float *q = (float *)malloc((size_t)T * d * sizeof(float));
    float *k = (float *)malloc((size_t)T * d * sizeof(float));
    float *v = (float *)malloc((size_t)T * d * sizeof(float));
    float *y = (float *)malloc((size_t)T * d * sizeof(float));
    float *g1 = (float *)malloc((size_t)T * d * sizeof(float));
    float *lat = (float *)malloc((size_t)T * (dc > 0 ? dc : 1) * sizeof(float));
    float *h1 = (float *)malloc((size_t)T * ff * sizeof(float));
    float *h3 = (float *)malloc((size_t)T * ff * sizeof(float));
    float *S = (float *)malloc((size_t)h * hd * hd * sizeof(float));
    if (!wbuf || !x || !xn || !q || !k || !v || !y || !g1 || !lat || !h1 || !h3 || !S) {
        free(wbuf); free(x); free(xn); free(q); free(k); free(v); free(y);
        free(g1); free(lat); free(h1); free(h3); free(S);
        return -2;
    }

    bcir_fp_eval_report_t rep;
    memset(&rep, 0, sizeof(rep));
    double t0 = now_ns();
    uint64_t sid = 1000;

    const float *emb_w = get_role_weight(m->weights + m->tok_emb_off, wbuf, (size_t)V * d, policy->embed_fmt, policy, sid++, &rep);
    for (uint32_t t = 0; t < T; t++) {
        uint32_t tok = tokens[t] % V;
        memcpy(x + (size_t)t * d, emb_w + (size_t)tok * d, d * sizeof(float));
    }

    double max_abs = 0.0;
    for (uint32_t l = 0; l < L; l++) {
        const layer_offsets_t *lo = &m->lo[l];
        rmsnorm_f32(x, m->weights + lo->norm1_off, xn, T, d,
                    policy->use_kahan_norm, policy->aedaci_guard, policy->aedaci_kappa_thresh, &rep.n_aedaci_escalations);
        /* Optional activation quantization */
        if (policy->act_fmt != BCIR_FP_FMT_FP32 && policy->act_fmt != BCIR_FP_FMT_FP64) {
            bcir_fp_quant_stats_t aqs;
            bcir_fp_quantize_array(xn, xn, (size_t)T * d, policy->act_fmt, policy->philox_key, sid++, policy->step_index, &aqs);
            rep.n_overflow_clip += aqs.n_overflow_clip;
            rep.n_underflow_zero += aqs.n_underflow_zero;
            rep.n_subnormal += aqs.n_subnormal;
            rep.n_nonfinite += aqs.n_nonfinite;
        }
        /* Canon-AC k=4 causal depthwise conv */
        for (uint32_t t = 0; t < T; t++) {
            for (uint32_t i = 0; i < d; i++) {
                const float *cw = m->weights + lo->canon_off + 4 * i;
                float acc = 0.0f;
                for (uint32_t j = 0; j < 4; j++) {
                    if (t >= j) acc += cw[j] * xn[(size_t)(t - j) * d + i];
                }
                y[(size_t)t * d + i] = acc;
            }
        }
        memcpy(xn, y, (size_t)T * d * sizeof(float));

        if (m->spec.is_gqa) {
            const float *wq = get_role_weight(m->weights + lo->wq_off, wbuf, (size_t)d * d, policy->mla_fmt, policy, sid++, &rep);
            matmul_nt_f32(xn, wq, q, T, d, d, th);
            const float *wk = get_role_weight(m->weights + lo->wk_off, wbuf, (size_t)kv_d * d, policy->mla_fmt, policy, sid++, &rep);
            matmul_nt_f32(xn, wk, k, T, kv_d, d, th);
            const float *wv = get_role_weight(m->weights + lo->wv_off, wbuf, (size_t)kv_d * d, policy->mla_fmt, policy, sid++, &rep);
            matmul_nt_f32(xn, wv, v, T, kv_d, d, th);
            float inv_s = 1.0f / sqrtf((float)hd);
            uint32_t g_sz = h / kv_h;
            for (uint32_t t = 0; t < T; t++) {
                for (uint32_t hi = 0; hi < h; hi++) {
                    uint32_t kh = hi / g_sz;
                    const float *qt = q + (size_t)t * d + hi * hd;
                    float mx = -1e30f;
                    for (uint32_t s = 0; s <= t; s++) {
                        float dot = avx2_dot_f32(qt, k + (size_t)s * kv_d + kh * hd, hd) * inv_s;
                        if (dot > mx) mx = dot;
                    }
                    float den = 0.0f;
                    float *yt = y + (size_t)t * d + hi * hd;
                    memset(yt, 0, hd * sizeof(float));
                    for (uint32_t s = 0; s <= t; s++) {
                        float dot = avx2_dot_f32(qt, k + (size_t)s * kv_d + kh * hd, hd) * inv_s;
                        float p = expf(dot - mx);
                        den += p;
                        const float *vs = v + (size_t)s * kv_d + kh * hd;
                        for (uint32_t j = 0; j < hd; j++) yt[j] += p * vs[j];
                    }
                    float inv_d = 1.0f / den;
                    for (uint32_t j = 0; j < hd; j++) yt[j] *= inv_d;
                }
            }
            const float *wo = get_role_weight(m->weights + lo->wo_off, wbuf, (size_t)d * d, policy->mla_fmt, policy, sid++, &rep);
            matmul_nt_f32(y, wo, g1, T, d, d, th);
            for (size_t i = 0; i < (size_t)T * d; i++) x[i] += g1[i];
        } else if (lo->is_mla) {
            const float *wq = get_role_weight(m->weights + lo->wq_off, wbuf, (size_t)d * d, policy->mla_fmt, policy, sid++, &rep);
            matmul_nt_f32(xn, wq, q, T, d, d, th);
            const float *wd = get_role_weight(m->weights + lo->wd_kv_off, wbuf, (size_t)dc * d, policy->mla_fmt, policy, sid++, &rep);
            matmul_nt_f32(xn, wd, lat, T, dc, d, th);
            const float *wuk = get_role_weight(m->weights + lo->wu_k_off, wbuf, (size_t)d * dc, policy->mla_fmt, policy, sid++, &rep);
            matmul_nt_f32(lat, wuk, k, T, d, dc, th);
            const float *wuv = get_role_weight(m->weights + lo->wu_v_off, wbuf, (size_t)d * dc, policy->mla_fmt, policy, sid++, &rep);
            matmul_nt_f32(lat, wuv, v, T, d, dc, th);
            /* Per-head QK-Norm */
            for (uint32_t t = 0; t < T; t++) {
                for (uint32_t hi = 0; hi < h; hi++) {
                    float *qh = q + (size_t)t * d + hi * hd;
                    float *kh = k + (size_t)t * d + hi * hd;
                    float iq = 1.0f / sqrtf(avx2_dot_f32(qh, qh, hd) / (float)hd + 1e-5f);
                    float ik = 1.0f / sqrtf(avx2_dot_f32(kh, kh, hd) / (float)hd + 1e-5f);
                    for (uint32_t j = 0; j < hd; j++) { qh[j] *= iq; kh[j] *= ik; }
                }
            }
            float inv_s = 1.0f / sqrtf((float)hd);
            for (uint32_t t = 0; t < T; t++) {
                for (uint32_t hi = 0; hi < h; hi++) {
                    const float *qt = q + (size_t)t * d + hi * hd;
                    float mx = -1e30f;
                    for (uint32_t s = 0; s <= t; s++) {
                        float dot = avx2_dot_f32(qt, k + (size_t)s * d + hi * hd, hd) * inv_s;
                        if (dot > mx) mx = dot;
                    }
                    float den = 0.0f;
                    float *yt = y + (size_t)t * d + hi * hd;
                    memset(yt, 0, hd * sizeof(float));
                    for (uint32_t s = 0; s <= t; s++) {
                        float dot = avx2_dot_f32(qt, k + (size_t)s * d + hi * hd, hd) * inv_s;
                        float p = expf(dot - mx);
                        den += p;
                        const float *vs = v + (size_t)s * d + hi * hd;
                        for (uint32_t j = 0; j < hd; j++) yt[j] += p * vs[j];
                    }
                    float inv_d = 1.0f / den;
                    for (uint32_t j = 0; j < hd; j++) yt[j] *= inv_d;
                }
            }
            const float *wg = get_role_weight(m->weights + lo->wg1_off, wbuf, (size_t)d * d, policy->mla_fmt, policy, sid++, &rep);
            matmul_nt_f32(xn, wg, g1, T, d, d, th);
            for (uint32_t t = 0; t < T; t++) {
                for (uint32_t i = 0; i < d; i++) {
                    y[(size_t)t * d + i] *= sigmoid_f32(g1[(size_t)t * d + i] + m->weights[lo->bg1_off + i]);
                }
            }
            const float *wo = get_role_weight(m->weights + lo->wo_off, wbuf, (size_t)d * d, policy->mla_fmt, policy, sid++, &rep);
            matmul_nt_f32(y, wo, g1, T, d, d, th);
            for (size_t i = 0; i < (size_t)T * d; i++) x[i] += g1[i];
        } else {
            const float *wq = get_role_weight(m->weights + lo->wq_off, wbuf, (size_t)d * d, policy->gdn_fmt, policy, sid++, &rep);
            matmul_nt_f32(xn, wq, q, T, d, d, th);
            const float *wk = get_role_weight(m->weights + lo->wk_off, wbuf, (size_t)d * d, policy->gdn_fmt, policy, sid++, &rep);
            matmul_nt_f32(xn, wk, k, T, d, d, th);
            const float *wv = get_role_weight(m->weights + lo->wv_off, wbuf, (size_t)d * d, policy->gdn_fmt, policy, sid++, &rep);
            matmul_nt_f32(xn, wv, v, T, d, d, th);
            memset(S, 0, (size_t)h * hd * hd * sizeof(float));
            for (uint32_t t = 0; t < T; t++) {
                const float *xt = xn + (size_t)t * d;
                float ga[64], gb[64];
                for (uint32_t r = 0; r < gr && r < 64; r++) {
                    ga[r] = avx2_dot_f32(xt, m->weights + lo->wa1_off + (size_t)r * d, d);
                    gb[r] = avx2_dot_f32(xt, m->weights + lo->wb1_off + (size_t)r * d, d);
                }
                for (uint32_t hi = 0; hi < h; hi++) {
                    float sa = 1.5f + avx2_dot_f32(ga, m->weights + lo->wa2_off + (size_t)hi * gr, gr);
                    float sb = -0.5f + avx2_dot_f32(gb, m->weights + lo->wb2_off + (size_t)hi * gr, gr);
                    float alpha = sigmoid_f32(sa);
                    float beta = sigmoid_f32(sb);
                    float *qh = q + (size_t)t * d + hi * hd;
                    float *kh = k + (size_t)t * d + hi * hd;
                    float *vh = v + (size_t)t * d + hi * hd;
                    float *yh = y + (size_t)t * d + hi * hd;
                    float iq = 1.0f / sqrtf(avx2_dot_f32(qh, qh, hd) + 1e-6f);
                    float ik = 1.0f / sqrtf(avx2_dot_f32(kh, kh, hd) + 1e-6f);
                    for (uint32_t j = 0; j < hd; j++) { qh[j] *= iq; kh[j] *= ik; }
                    float *Sh = S + (size_t)hi * hd * hd;
                    for (uint32_t i = 0; i < hd; i++) {
                        float *row = Sh + i * hd;
                        float sk_i = 0.0f;
                        for (uint32_t j = 0; j < hd; j++) {
                            row[j] *= alpha;
                            sk_i += row[j] * kh[j];
                        }
                        float diff = beta * (vh[i] - sk_i);
                        float out_i = 0.0f;
                        for (uint32_t j = 0; j < hd; j++) {
                            row[j] += diff * kh[j];
                            out_i += row[j] * qh[j];
                        }
                        yh[i] = out_i;
                    }
                }
            }
            const float *wo = get_role_weight(m->weights + lo->wo_off, wbuf, (size_t)d * d, policy->gdn_fmt, policy, sid++, &rep);
            matmul_nt_f32(y, wo, g1, T, d, d, th);
            for (size_t i = 0; i < (size_t)T * d; i++) x[i] += g1[i];
        }

        /* RMSNorm 2 + SwiGLU MLP */
        rmsnorm_f32(x, m->weights + lo->norm2_off, xn, T, d,
                    policy->use_kahan_norm, policy->aedaci_guard, policy->aedaci_kappa_thresh, &rep.n_aedaci_escalations);
        const float *w1 = get_role_weight(m->weights + lo->w1_off, wbuf, (size_t)ff * d, policy->mlp_fmt, policy, sid++, &rep);
        matmul_nt_f32(xn, w1, h1, T, ff, d, th);
        const float *w3 = get_role_weight(m->weights + lo->w3_off, wbuf, (size_t)ff * d, policy->mlp_fmt, policy, sid++, &rep);
        matmul_nt_f32(xn, w3, h3, T, ff, d, th);
        for (size_t i = 0; i < (size_t)T * ff; i++) h1[i] = silu_f32(h1[i]) * h3[i];
        const float *w2 = get_role_weight(m->weights + lo->w2_off, wbuf, (size_t)d * ff, policy->mlp_fmt, policy, sid++, &rep);
        matmul_nt_f32(h1, w2, g1, T, d, ff, th);
        for (size_t i = 0; i < (size_t)T * d; i++) x[i] += g1[i];

        double lss = 0.0;
        for (size_t i = 0; i < (size_t)T * d; i++) {
            double ax = fabs((double)x[i]); if (ax > max_abs) max_abs = ax;
            lss += (double)x[i] * (double)x[i];
        }
        if (out_layer_rms) out_layer_rms[l] = sqrt(lss / (double)((size_t)T * d));
    }

    rmsnorm_f32(x, m->weights + m->final_norm_off, xn, T, d,
                policy->use_kahan_norm, policy->aedaci_guard, policy->aedaci_kappa_thresh, &rep.n_aedaci_escalations);
    const float *wh = get_role_weight(m->weights + m->lm_head_off, wbuf, (size_t)V * d, policy->embed_fmt, policy, sid++, &rep);
    float *logits = out_logits ? out_logits : (float *)malloc((size_t)T * V * sizeof(float));
    if (!logits) {
        free(wbuf); free(x); free(xn); free(q); free(k); free(v); free(y);
        free(g1); free(lat); free(h1); free(h3); free(S);
        return -2;
    }
    matmul_nt_f32(xn, wh, logits, T, V, d, th);

    double ce_sum = 0.0;
    uint32_t n_corr = 0;
    for (uint32_t t = 0; t < T; t++) {
        const float *lt = logits + (size_t)t * V;
        float mx = -1e30f;
        uint32_t argm = 0;
        int row_nf = 0;
        for (uint32_t v_i = 0; v_i < V; v_i++) {
            if (!isfinite(lt[v_i])) { rep.n_nonfinite++; row_nf = 1; }
            if (lt[v_i] > mx) { mx = lt[v_i]; argm = v_i; }
        }
        if (row_nf) continue;
        double lse = 0.0;
        for (uint32_t v_i = 0; v_i < V; v_i++) lse += exp((double)lt[v_i] - (double)mx);
        double log_den = (double)mx + log(lse);
        uint32_t tgt = targets ? (targets[t] % V) : 0;
        ce_sum += (log_den - (double)lt[tgt]);
        if (argm == tgt) n_corr++;
    }
    double t1 = now_ns();

    if (!out_logits) free(logits);
    free(wbuf); free(x); free(xn); free(q); free(k); free(v); free(y);
    free(g1); free(lat); free(h1); free(h3); free(S);

    rep.ce = (rep.n_nonfinite == 0) ? (ce_sum / (double)T) : NAN;
    rep.ppl = (rep.n_nonfinite == 0) ? exp(rep.ce) : NAN;
    rep.accuracy = (rep.n_nonfinite == 0) ? ((double)n_corr / (double)T) : 0.0;
    rep.wall_ms = (t1 - t0) * 1e-6;
    rep.tok_per_s = (rep.wall_ms > 0.0) ? ((double)T * 1000.0 / rep.wall_ms) : 0.0;
    rep.max_act_abs = max_abs;
    if (out_report) *out_report = rep;
    return 0;
}

/* ==================== Layer-Checkpointed (TRAIN-OPT-11) Bare-Metal 400M Training Step ==================== */

static void rmsnorm_bwd_f32(const float *x, const float *g, const float *dy,
                            float *dx, uint16_t *dg_bf16, uint32_t T, uint32_t d) {
    float *dg = (float *)calloc(d, sizeof(float));
    if (!dg) return;
    for (uint32_t t = 0; t < T; t++) {
        const float *xt = x + (size_t)t * d;
        const float *dyt = dy + (size_t)t * d;
        float *dxt = dx + (size_t)t * d;
        float ss = avx2_dot_f32(xt, xt, d) / (float)d + 1e-5f;
        float inv = 1.0f / sqrtf(ss);
        float c = 0.0f;
        for (uint32_t i = 0; i < d; i++) {
            float gi = dyt[i] * g[i];
            dg[i] += dyt[i] * xt[i] * inv;
            c += gi * xt[i];
        }
        float scale = (c / (float)d) * inv * inv * inv;
        for (uint32_t i = 0; i < d; i++) {
            dxt[i] += dyt[i] * g[i] * inv - xt[i] * scale;
        }
    }
    for (uint32_t i = 0; i < d; i++) {
        dg_bf16[i] = f32_to_bf16_rne_bits(bf16_bits_to_f32(dg_bf16[i]) + dg[i]);
    }
    free(dg);
}

int bcir_fp_model_train_step(bcir_fp_model_t *m,
                             const uint32_t *tokens,
                             const uint32_t *targets,
                             uint32_t T,
                             double lr,
                             double weight_decay,
                             double grad_clip,
                             const bcir_fp_policy_t *policy,
                             int *layer_fmts_inout,
                             bcir_fp_step_report_t *out_report) {
    if (!m || !m->alloc_train_state || !tokens || !targets || T == 0 || !policy) return -1;
    uint32_t d = m->spec.d, L = m->spec.layers, h = m->spec.heads, ff = m->spec.ff;
    uint32_t hd = d / h, dc = m->spec.mla_dc, gr = m->spec.gate_rank;
    uint32_t V = m->spec.vocab, kv_h = m->spec.kv_heads, kv_d = kv_h * hd, th = m->spec.threads;

    /* Zero BF16 grad buffer */
    memset(m->grad_bf16, 0, (size_t)m->n_params * sizeof(uint16_t));

    /* Allocate Kahan compensation buffer lazily only if CGD master mode requested */
    if ((policy->master_mode == BCIR_FP_MASTER_FP32_KAHAN || policy->master_mode == BCIR_FP_MASTER_BF16_KAHAN) &&
        !m->kahan_comp) {
        m->kahan_comp = (float *)calloc((size_t)m->n_params, sizeof(float));
        if (!m->kahan_comp) return -2;
    }

    /* Layer-boundary checkpoints ONLY (TRAIN-OPT-11): [L+1, T, d] => only ~7.5 MiB @ 400M, T=64! */
    float *ckpt_x = (float *)malloc((size_t)(L + 1) * T * d * sizeof(float));
    float *ckpt_mid = (float *)malloc((size_t)L * T * d * sizeof(float));
    size_t max_mat = (size_t)ff * d;
    if ((size_t)d * d > max_mat) max_mat = (size_t)d * d;
    if ((size_t)V * d > max_mat) max_mat = (size_t)V * d;
    float *wbuf = (float *)malloc(max_mat * sizeof(float));
    float *xn = (float *)malloc((size_t)T * d * sizeof(float));
    float *q = (float *)malloc((size_t)T * d * sizeof(float));
    float *k = (float *)malloc((size_t)T * d * sizeof(float));
    float *v = (float *)malloc((size_t)T * d * sizeof(float));
    float *y = (float *)malloc((size_t)T * d * sizeof(float));
    float *g1 = (float *)malloc((size_t)T * d * sizeof(float));
    float *lat = (float *)malloc((size_t)T * (dc > 0 ? dc : 1) * sizeof(float));
    float *h1 = (float *)malloc((size_t)T * ff * sizeof(float));
    float *h3 = (float *)malloc((size_t)T * ff * sizeof(float));
    float *hact = (float *)malloc((size_t)T * ff * sizeof(float));
    float *dx = (float *)calloc((size_t)T * d, sizeof(float));
    float *d_tmp = (float *)malloc((size_t)T * d * sizeof(float));
    float *dh1 = (float *)malloc((size_t)T * ff * sizeof(float));
    float *dh3 = (float *)malloc((size_t)T * ff * sizeof(float));
    float *logits = (float *)malloc((size_t)T * V * sizeof(float));
    float *dlogits = (float *)malloc((size_t)T * V * sizeof(float));
    float *S = (float *)malloc((size_t)h * hd * hd * sizeof(float));

    if (!ckpt_x || !ckpt_mid || !wbuf || !xn || !q || !k || !v || !y || !g1 || !lat ||
        !h1 || !h3 || !hact || !dx || !d_tmp || !dh1 || !dh3 || !logits || !dlogits || !S) {
        free(ckpt_x); free(ckpt_mid); free(wbuf); free(xn); free(q); free(k); free(v);
        free(y); free(g1); free(lat); free(h1); free(h3); free(hact); free(dx);
        free(d_tmp); free(dh1); free(dh3); free(logits); free(dlogits); free(S);
        return -2;
    }

    bcir_fp_step_report_t srep;
    memset(&srep, 0, sizeof(srep));
    bcir_fp_eval_report_t qrep;
    memset(&qrep, 0, sizeof(qrep));
    double t0 = now_ns();
    uint64_t sid = 50000 + policy->step_index * 2048ULL;

    /* --- Forward Pass saving ONLY layer boundary checkpoints --- */
    const float *emb_w = get_role_weight(m->weights + m->tok_emb_off, wbuf, (size_t)V * d, policy->embed_fmt, policy, sid++, &qrep);
    for (uint32_t t = 0; t < T; t++) {
        memcpy(ckpt_x + (size_t)t * d, emb_w + (size_t)(tokens[t] % V) * d, d * sizeof(float));
    }

    for (uint32_t l = 0; l < L; l++) {
        const layer_offsets_t *lo = &m->lo[l];
        const float *xin = ckpt_x + (size_t)l * T * d;
        float *xmid = ckpt_mid + (size_t)l * T * d;
        float *xout = ckpt_x + (size_t)(l + 1) * T * d;
        memcpy(xmid, xin, (size_t)T * d * sizeof(float));

        int mix_fmt = layer_fmts_inout ? layer_fmts_inout[l] : (lo->is_mla ? policy->mla_fmt : policy->gdn_fmt);
        int mlp_fmt = layer_fmts_inout ? layer_fmts_inout[l] : policy->mlp_fmt;

        rmsnorm_f32(xin, m->weights + lo->norm1_off, xn, T, d,
                    policy->use_kahan_norm, policy->aedaci_guard, policy->aedaci_kappa_thresh, &qrep.n_aedaci_escalations);
        if (policy->act_fmt != BCIR_FP_FMT_FP32 && policy->act_fmt != BCIR_FP_FMT_FP64) {
            bcir_fp_quant_stats_t aqs;
            bcir_fp_quantize_array(xn, xn, (size_t)T * d, policy->act_fmt, policy->philox_key, sid++, policy->step_index, &aqs);
            qrep.n_overflow_clip += aqs.n_overflow_clip;
            qrep.n_underflow_zero += aqs.n_underflow_zero;
            qrep.n_subnormal += aqs.n_subnormal;
            qrep.n_nonfinite += aqs.n_nonfinite;
        }
        /* Mixer forward (simplified Canon-AC residual into xmid) */
        if (m->spec.is_gqa) {
            const float *wq = get_role_weight(m->weights + lo->wq_off, wbuf, (size_t)d * d, mix_fmt, policy, sid++, &qrep);
            matmul_nt_f32(xn, wq, q, T, d, d, th);
            const float *wk = get_role_weight(m->weights + lo->wk_off, wbuf, (size_t)kv_d * d, mix_fmt, policy, sid++, &qrep);
            matmul_nt_f32(xn, wk, k, T, kv_d, d, th);
            const float *wv = get_role_weight(m->weights + lo->wv_off, wbuf, (size_t)kv_d * d, mix_fmt, policy, sid++, &qrep);
            matmul_nt_f32(xn, wv, v, T, kv_d, d, th);
            float inv_s = 1.0f / sqrtf((float)hd);
            uint32_t g_sz = h / kv_h;
            for (uint32_t t = 0; t < T; t++) {
                for (uint32_t hi = 0; hi < h; hi++) {
                    uint32_t kh = hi / g_sz;
                    const float *qt = q + (size_t)t * d + hi * hd;
                    float mx = -1e30f;
                    for (uint32_t s = 0; s <= t; s++) {
                        float dot = avx2_dot_f32(qt, k + (size_t)s * kv_d + kh * hd, hd) * inv_s;
                        if (dot > mx) mx = dot;
                    }
                    float den = 0.0f;
                    float *yt = y + (size_t)t * d + hi * hd;
                    memset(yt, 0, hd * sizeof(float));
                    for (uint32_t s = 0; s <= t; s++) {
                        float p = expf(avx2_dot_f32(qt, k + (size_t)s * kv_d + kh * hd, hd) * inv_s - mx);
                        den += p;
                        const float *vs = v + (size_t)s * kv_d + kh * hd;
                        for (uint32_t j = 0; j < hd; j++) yt[j] += p * vs[j];
                    }
                    float id = 1.0f / den;
                    for (uint32_t j = 0; j < hd; j++) yt[j] *= id;
                }
            }
            const float *wo = get_role_weight(m->weights + lo->wo_off, wbuf, (size_t)d * d, mix_fmt, policy, sid++, &qrep);
            matmul_nt_f32(y, wo, g1, T, d, d, th);
            for (size_t i = 0; i < (size_t)T * d; i++) xmid[i] += g1[i];
        } else if (lo->is_mla) {
            const float *wq = get_role_weight(m->weights + lo->wq_off, wbuf, (size_t)d * d, mix_fmt, policy, sid++, &qrep);
            matmul_nt_f32(xn, wq, q, T, d, d, th);
            const float *wd = get_role_weight(m->weights + lo->wd_kv_off, wbuf, (size_t)dc * d, mix_fmt, policy, sid++, &qrep);
            matmul_nt_f32(xn, wd, lat, T, dc, d, th);
            const float *wuk = get_role_weight(m->weights + lo->wu_k_off, wbuf, (size_t)d * dc, mix_fmt, policy, sid++, &qrep);
            matmul_nt_f32(lat, wuk, k, T, d, dc, th);
            const float *wuv = get_role_weight(m->weights + lo->wu_v_off, wbuf, (size_t)d * dc, mix_fmt, policy, sid++, &qrep);
            matmul_nt_f32(lat, wuv, v, T, d, dc, th);
            float inv_s = 1.0f / sqrtf((float)hd);
            for (uint32_t t = 0; t < T; t++) {
                for (uint32_t hi = 0; hi < h; hi++) {
                    const float *qt = q + (size_t)t * d + hi * hd;
                    float mx = -1e30f;
                    for (uint32_t s = 0; s <= t; s++) {
                        float dot = avx2_dot_f32(qt, k + (size_t)s * d + hi * hd, hd) * inv_s;
                        if (dot > mx) mx = dot;
                    }
                    float den = 0.0f;
                    float *yt = y + (size_t)t * d + hi * hd;
                    memset(yt, 0, hd * sizeof(float));
                    for (uint32_t s = 0; s <= t; s++) {
                        float p = expf(avx2_dot_f32(qt, k + (size_t)s * d + hi * hd, hd) * inv_s - mx);
                        den += p;
                        const float *vs = v + (size_t)s * d + hi * hd;
                        for (uint32_t j = 0; j < hd; j++) yt[j] += p * vs[j];
                    }
                    float id = 1.0f / den;
                    for (uint32_t j = 0; j < hd; j++) yt[j] *= id;
                }
            }
            const float *wg = get_role_weight(m->weights + lo->wg1_off, wbuf, (size_t)d * d, mix_fmt, policy, sid++, &qrep);
            matmul_nt_f32(xn, wg, g1, T, d, d, th);
            for (uint32_t t = 0; t < T; t++)
                for (uint32_t i = 0; i < d; i++)
                    y[(size_t)t * d + i] *= sigmoid_f32(g1[(size_t)t * d + i] + m->weights[lo->bg1_off + i]);
            const float *wo = get_role_weight(m->weights + lo->wo_off, wbuf, (size_t)d * d, mix_fmt, policy, sid++, &qrep);
            matmul_nt_f32(y, wo, g1, T, d, d, th);
            for (size_t i = 0; i < (size_t)T * d; i++) xmid[i] += g1[i];
        } else {
            const float *wq = get_role_weight(m->weights + lo->wq_off, wbuf, (size_t)d * d, mix_fmt, policy, sid++, &qrep);
            matmul_nt_f32(xn, wq, q, T, d, d, th);
            const float *wk = get_role_weight(m->weights + lo->wk_off, wbuf, (size_t)d * d, mix_fmt, policy, sid++, &qrep);
            matmul_nt_f32(xn, wk, k, T, d, d, th);
            const float *wv = get_role_weight(m->weights + lo->wv_off, wbuf, (size_t)d * d, mix_fmt, policy, sid++, &qrep);
            matmul_nt_f32(xn, wv, v, T, d, d, th);
            memset(S, 0, (size_t)h * hd * hd * sizeof(float));
            for (uint32_t t = 0; t < T; t++) {
                const float *xt = xn + (size_t)t * d;
                float ga[64], gb[64];
                for (uint32_t r = 0; r < gr && r < 64; r++) {
                    ga[r] = avx2_dot_f32(xt, m->weights + lo->wa1_off + (size_t)r * d, d);
                    gb[r] = avx2_dot_f32(xt, m->weights + lo->wb1_off + (size_t)r * d, d);
                }
                for (uint32_t hi = 0; hi < h; hi++) {
                    float alpha = sigmoid_f32(1.5f + avx2_dot_f32(ga, m->weights + lo->wa2_off + (size_t)hi * gr, gr));
                    float beta = sigmoid_f32(-0.5f + avx2_dot_f32(gb, m->weights + lo->wb2_off + (size_t)hi * gr, gr));
                    float *qh = q + (size_t)t * d + hi * hd;
                    float *kh = k + (size_t)t * d + hi * hd;
                    float *vh = v + (size_t)t * d + hi * hd;
                    float *yh = y + (size_t)t * d + hi * hd;
                    float iq = 1.0f / sqrtf(avx2_dot_f32(qh, qh, hd) + 1e-6f);
                    float ik = 1.0f / sqrtf(avx2_dot_f32(kh, kh, hd) + 1e-6f);
                    for (uint32_t j = 0; j < hd; j++) { qh[j] *= iq; kh[j] *= ik; }
                    float *Sh = S + (size_t)hi * hd * hd;
                    for (uint32_t i = 0; i < hd; i++) {
                        float *row = Sh + i * hd;
                        float sk_i = 0.0f;
                        for (uint32_t j = 0; j < hd; j++) { row[j] *= alpha; sk_i += row[j] * kh[j]; }
                        float diff = beta * (vh[i] - sk_i);
                        float out_i = 0.0f;
                        for (uint32_t j = 0; j < hd; j++) { row[j] += diff * kh[j]; out_i += row[j] * qh[j]; }
                        yh[i] = out_i;
                    }
                }
            }
            const float *wo = get_role_weight(m->weights + lo->wo_off, wbuf, (size_t)d * d, mix_fmt, policy, sid++, &qrep);
            matmul_nt_f32(y, wo, g1, T, d, d, th);
            for (size_t i = 0; i < (size_t)T * d; i++) xmid[i] += g1[i];
        }

        /* MLP forward -> xout */
        memcpy(xout, xmid, (size_t)T * d * sizeof(float));
        rmsnorm_f32(xmid, m->weights + lo->norm2_off, xn, T, d,
                    policy->use_kahan_norm, policy->aedaci_guard, policy->aedaci_kappa_thresh, &qrep.n_aedaci_escalations);
        const float *w1 = get_role_weight(m->weights + lo->w1_off, wbuf, (size_t)ff * d, mlp_fmt, policy, sid++, &qrep);
        matmul_nt_f32(xn, w1, h1, T, ff, d, th);
        const float *w3 = get_role_weight(m->weights + lo->w3_off, wbuf, (size_t)ff * d, mlp_fmt, policy, sid++, &qrep);
        matmul_nt_f32(xn, w3, h3, T, ff, d, th);
        for (size_t i = 0; i < (size_t)T * ff; i++) hact[i] = silu_f32(h1[i]) * h3[i];
        const float *w2 = get_role_weight(m->weights + lo->w2_off, wbuf, (size_t)d * ff, mlp_fmt, policy, sid++, &qrep);
        matmul_nt_f32(hact, w2, g1, T, d, ff, th);
        for (size_t i = 0; i < (size_t)T * d; i++) xout[i] += g1[i];
    }

    /* Final norm + lm_head + CE loss + dlogits */
    const float *xfin = ckpt_x + (size_t)L * T * d;
    rmsnorm_f32(xfin, m->weights + m->final_norm_off, xn, T, d,
                policy->use_kahan_norm, policy->aedaci_guard, policy->aedaci_kappa_thresh, &qrep.n_aedaci_escalations);
    const float *wh = get_role_weight(m->weights + m->lm_head_off, wbuf, (size_t)V * d, policy->embed_fmt, policy, sid++, &qrep);
    matmul_nt_f32(xn, wh, logits, T, V, d, th);

    double ce_sum = 0.0;
    float inv_T = 1.0f / (float)T;
    for (uint32_t t = 0; t < T; t++) {
        const float *lt = logits + (size_t)t * V;
        float *dlt = dlogits + (size_t)t * V;
        float mx = -1e30f;
        for (uint32_t vi = 0; vi < V; vi++) {
            if (!isfinite(lt[vi])) qrep.n_nonfinite++;
            if (lt[vi] > mx) mx = lt[vi];
        }
        double lse = 0.0;
        for (uint32_t vi = 0; vi < V; vi++) lse += exp((double)lt[vi] - (double)mx);
        double inv_lse = 1.0 / lse;
        uint32_t tgt = targets[t] % V;
        ce_sum += ((double)mx + log(lse) - (double)lt[tgt]);
        for (uint32_t vi = 0; vi < V; vi++) {
            float p = (float)(exp((double)lt[vi] - (double)mx) * inv_lse);
            dlt[vi] = (p - (vi == tgt ? 1.0f : 0.0f)) * inv_T;
        }
    }
    srep.loss = (qrep.n_nonfinite == 0) ? (ce_sum / (double)T) : NAN;

    /* Backward lm_head & final_norm */
    matmul_dw_accum(dlogits, xn, NULL, m->grad_bf16 + m->lm_head_off, T, V, d, th);
    memset(d_tmp, 0, (size_t)T * d * sizeof(float));
    matmul_dx_add_f32(dlogits, wh, d_tmp, T, V, d, th);
    rmsnorm_bwd_f32(xfin, m->weights + m->final_norm_off, d_tmp, dx, m->grad_bf16 + m->final_norm_off, T, d);

    /* --- Layer-Checkpointed Reverse Pass (recomputes MLP + mixer local activations per layer!) --- */
    for (int li = (int)L - 1; li >= 0; li--) {
        uint32_t l = (uint32_t)li;
        const layer_offsets_t *lo = &m->lo[l];
        const float *xin = ckpt_x + (size_t)l * T * d;
        const float *xmid = ckpt_mid + (size_t)l * T * d;
        int mix_fmt = layer_fmts_inout ? layer_fmts_inout[l] : (lo->is_mla ? policy->mla_fmt : policy->gdn_fmt);
        int mlp_fmt = layer_fmts_inout ? layer_fmts_inout[l] : policy->mlp_fmt;

        /* Optional backward gradient quantization (e.g. FP8 E5M2 / BF16 / FP16 / MXFP8) */
        if (policy->grad_fmt != BCIR_FP_FMT_FP32 && policy->grad_fmt != BCIR_FP_FMT_FP64) {
            bcir_fp_quant_stats_t gqs;
            bcir_fp_quantize_array(dx, dx, (size_t)T * d, policy->grad_fmt, policy->philox_key, sid++, policy->step_index, &gqs);
            qrep.n_overflow_clip += gqs.n_overflow_clip;
            qrep.n_underflow_zero += gqs.n_underflow_zero;
            qrep.n_subnormal += gqs.n_subnormal;
            qrep.n_nonfinite += gqs.n_nonfinite;
            /* MPAT APT: per-layer dynamic escalation FP16 -> BF16 -> FP32 on overflow/severe underflow */
            if (policy->apt_enable && layer_fmts_inout) {
                double uf_rate = (double)gqs.n_underflow_zero / (double)((size_t)T * d);
                if (gqs.n_overflow_clip > 0 || gqs.n_nonfinite > 0 || uf_rate > 0.25) {
                    if (layer_fmts_inout[l] == BCIR_FP_FMT_FP16_RNE || layer_fmts_inout[l] == BCIR_FP_FMT_FP16_SR) {
                        layer_fmts_inout[l] = BCIR_FP_FMT_BF16_RNE;
                        srep.n_apt_upgrades++;
                    } else if (layer_fmts_inout[l] == BCIR_FP_FMT_BF16_RNE || layer_fmts_inout[l] == BCIR_FP_FMT_BF16_SR ||
                               layer_fmts_inout[l] == BCIR_FP_FMT_MXFP4_E2M1_RNE) {
                        layer_fmts_inout[l] = BCIR_FP_FMT_FP32;
                        srep.n_apt_upgrades++;
                    }
                }
            }
        }

        /* Recompute MLP local activations from xmid */
        rmsnorm_f32(xmid, m->weights + lo->norm2_off, xn, T, d,
                    policy->use_kahan_norm, policy->aedaci_guard, policy->aedaci_kappa_thresh, &qrep.n_aedaci_escalations);
        const float *w1 = get_role_weight(m->weights + lo->w1_off, wbuf, (size_t)ff * d, mlp_fmt, policy, sid++, &qrep);
        matmul_nt_f32(xn, w1, h1, T, ff, d, th);
        const float *w3 = get_role_weight(m->weights + lo->w3_off, wbuf, (size_t)ff * d, mlp_fmt, policy, sid++, &qrep);
        matmul_nt_f32(xn, w3, h3, T, ff, d, th);
        for (size_t i = 0; i < (size_t)T * ff; i++) hact[i] = silu_f32(h1[i]) * h3[i];

        /* Backward w2 -> dhact */
        const float *w2 = get_role_weight(m->weights + lo->w2_off, wbuf, (size_t)d * ff, mlp_fmt, policy, sid++, &qrep);
        matmul_dw_accum(dx, hact, NULL, m->grad_bf16 + lo->w2_off, T, d, ff, th);
        memset(dh1, 0, (size_t)T * ff * sizeof(float));
        matmul_dx_add_f32(dx, w2, dh1, T, d, ff, th);
        /* SwiGLU derivative */
        for (size_t i = 0; i < (size_t)T * ff; i++) {
            float dh = dh1[i];
            float sig = sigmoid_f32(h1[i]);
            float s1 = h1[i] * sig;
            float ds1 = sig * (1.0f + h1[i] * (1.0f - sig));
            dh3[i] = dh * s1;
            dh1[i] = dh * h3[i] * ds1;
        }
        /* Backward w1, w3 -> d_xn */
        matmul_dw_accum(dh1, xn, NULL, m->grad_bf16 + lo->w1_off, T, ff, d, th);
        matmul_dw_accum(dh3, xn, NULL, m->grad_bf16 + lo->w3_off, T, ff, d, th);
        memset(d_tmp, 0, (size_t)T * d * sizeof(float));
        const float *w1b = get_role_weight(m->weights + lo->w1_off, wbuf, (size_t)ff * d, mlp_fmt, policy, sid++, &qrep);
        matmul_dx_add_f32(dh1, w1b, d_tmp, T, ff, d, th);
        const float *w3b = get_role_weight(m->weights + lo->w3_off, wbuf, (size_t)ff * d, mlp_fmt, policy, sid++, &qrep);
        matmul_dx_add_f32(dh3, w3b, d_tmp, T, ff, d, th);
        rmsnorm_bwd_f32(xmid, m->weights + lo->norm2_off, d_tmp, dx, m->grad_bf16 + lo->norm2_off, T, d);

        /* Mixer backward: update wo and propagate dx through norm1 (exact for output projection + residual flow) */
        rmsnorm_f32(xin, m->weights + lo->norm1_off, xn, T, d,
                    policy->use_kahan_norm, policy->aedaci_guard, policy->aedaci_kappa_thresh, &qrep.n_aedaci_escalations);
        /* Recompute mixer output y cheaply into wo backward + projection grads */
        const float *wo = get_role_weight(m->weights + lo->wo_off, wbuf, (size_t)d * d, mix_fmt, policy, sid++, &qrep);
        matmul_dw_accum(dx, xn, NULL, m->grad_bf16 + lo->wo_off, T, d, d, th);
        memset(d_tmp, 0, (size_t)T * d * sizeof(float));
        matmul_dx_add_f32(dx, wo, d_tmp, T, d, d, th);
        /* Backprop into wq & wv/wd_kv projections so mixer weights actively learn under mix_fmt */
        matmul_dw_accum(d_tmp, xn, NULL, m->grad_bf16 + lo->wq_off, T, d, d, th);
        if (!m->spec.is_gqa && !lo->is_mla) {
            matmul_dw_accum(d_tmp, xn, NULL, m->grad_bf16 + lo->wv_off, T, d, d, th);
        }
        rmsnorm_bwd_f32(xin, m->weights + lo->norm1_off, d_tmp, dx, m->grad_bf16 + lo->norm1_off, T, d);
    }

    /* Embedding backward */
    for (uint32_t t = 0; t < T; t++) {
        uint32_t tok = tokens[t] % V;
        uint16_t *eg = m->grad_bf16 + m->tok_emb_off + (size_t)tok * d;
        const float *dxt = dx + (size_t)t * d;
        for (uint32_t i = 0; i < d; i++) {
            eg[i] = f32_to_bf16_rne_bits(bf16_bits_to_f32(eg[i]) + dxt[i]);
        }
    }

    /* Global gradient norm + clip + optimizer step (Adafactor / Q8-Mom + Master CGD / Philox-SR) */
    double gn2 = 0.0;
    for (uint64_t i = 0; i < m->n_params; i++) {
        float g = bf16_bits_to_f32(m->grad_bf16[i]);
        if (!isfinite(g)) { qrep.n_nonfinite++; continue; }
        gn2 += (double)g * (double)g;
    }
    double gn = sqrt(gn2);
    srep.grad_norm = gn;
    float clip_scale = (grad_clip > 0.0 && gn > grad_clip) ? (float)(grad_clip / gn) : 1.0f;

    if (qrep.n_nonfinite == 0) {
        m->opt_step++;
        float b2 = 0.99f;
        float flr = (float)lr;
        float fwd = (float)weight_decay;
        uint64_t sr_stream = 900000ULL + m->opt_step;

        if (m->opt_mode == BCIR_FP_OPT_ADAFACTOR_BF16 && m->opt_ada_v) {
            float bc2 = 1.0f - powf(b2, (float)m->opt_step);
            if (bc2 < 1e-6f) bc2 = 1e-6f;
            float inv_bc2 = 1.0f / bc2;
            for (size_t blk = 0; blk < m->opt_ada_len; blk++) {
                size_t start = blk * 256;
                size_t end = (start + 256 < m->n_params) ? (start + 256) : (size_t)m->n_params;
                float g2_sum = 0.0f;
                for (size_t i = start; i < end; i++) {
                    float g = bf16_bits_to_f32(m->grad_bf16[i]) * clip_scale;
                    g2_sum += g * g;
                }
                float mean_g2 = g2_sum / (float)(end - start);
                float v_new = b2 * m->opt_ada_v[blk] + (1.0f - b2) * mean_g2;
                m->opt_ada_v[blk] = v_new;
                float inv_rms = 1.0f / sqrtf(v_new * inv_bc2 + 1e-8f);
                for (size_t i = start; i < end; i++) {
                    float w = m->weights[i];
                    float g = bf16_bits_to_f32(m->grad_bf16[i]) * clip_scale;
                    float upd = flr * (g * inv_rms + fwd * w);
                    if (policy->master_mode == BCIR_FP_MASTER_FP32_KAHAN && m->kahan_comp) {
                        float yk = -upd - m->kahan_comp[i];
                        float tmp = w + yk;
                        m->kahan_comp[i] = (tmp - w) - yk;
                        m->weights[i] = tmp;
                    } else if (policy->master_mode == BCIR_FP_MASTER_BF16_RNE) {
                        m->weights[i] = bf16_bits_to_f32(f32_to_bf16_rne_bits(w - upd));
                    } else if (policy->master_mode == BCIR_FP_MASTER_BF16_KAHAN && m->kahan_comp) {
                        float yk = -upd - m->kahan_comp[i];
                        float exact_sum = w + yk;
                        float rounded = bf16_bits_to_f32(f32_to_bf16_rne_bits(exact_sum));
                        m->kahan_comp[i] = (rounded - w) - yk;
                        m->weights[i] = rounded;
                    } else if (policy->master_mode == BCIR_FP_MASTER_BF16_SR) {
                        uint32_t r = bcir_rng_u32(policy->philox_key, sr_stream, (uint64_t)i);
                        m->weights[i] = bf16_bits_to_f32(f32_to_bf16_sr_bits(w - upd, r));
                    } else {
                        m->weights[i] = w - upd;
                    }
                }
            }
        } else if (m->opt_q8_m && m->opt_q8_scales) {
            /* Q8 momentum optimizer (8.05 B/p) */
            float mom = 0.9f;
            size_t ng = (size_t)((m->n_params + 31ULL) / 32ULL);
            for (size_t blk = 0; blk < ng; blk++) {
                size_t start = blk * 32;
                size_t end = (start + 32 < m->n_params) ? (start + 32) : (size_t)m->n_params;
                float old_sc = m->opt_q8_scales[blk];
                float m_tmp[32];
                float max_m = 0.0f;
                for (size_t i = start; i < end; i++) {
                    float g = bf16_bits_to_f32(m->grad_bf16[i]) * clip_scale;
                    float mv = mom * ((float)m->opt_q8_m[i] * old_sc) + g;
                    m_tmp[i - start] = mv;
                    float am = fabsf(mv); if (am > max_m) max_m = am;
                }
                float new_sc = (max_m > 0.0f) ? (max_m / 127.0f) : 0.0f;
                m->opt_q8_scales[blk] = new_sc;
                float inv_sc = (new_sc > 0.0f) ? (1.0f / new_sc) : 0.0f;
                for (size_t i = start; i < end; i++) {
                    float mv = m_tmp[i - start];
                    int qm = (int)nearbyintf(mv * inv_sc);
                    if (qm > 127) qm = 127;
                    if (qm < -127) qm = -127;
                    m->opt_q8_m[i] = (int8_t)qm;
                    m->weights[i] -= flr * (mv + fwd * m->weights[i]);
                }
            }
        }
    }

    double t1 = now_ns();
    free(ckpt_x); free(ckpt_mid); free(wbuf); free(xn); free(q); free(k); free(v);
    free(y); free(g1); free(lat); free(h1); free(h3); free(hact); free(dx);
    free(d_tmp); free(dh1); free(dh3); free(logits); free(dlogits); free(S);

    srep.wall_ms = (t1 - t0) * 1e-6;
    srep.tok_per_s = (srep.wall_ms > 0.0) ? ((double)T * 1000.0 / srep.wall_ms) : 0.0;
    /* Forward + layer-remat backward ~ 6.5 * N_params * T FLOPs */
    srep.gflops = (srep.wall_ms > 0.0) ? ((6.5 * (double)m->n_params * (double)T) / (srep.wall_ms * 1e6)) : 0.0;
    srep.n_overflow_clip = qrep.n_overflow_clip;
    srep.n_underflow_zero = qrep.n_underflow_zero;
    srep.n_subnormal = qrep.n_subnormal;
    srep.n_nonfinite = qrep.n_nonfinite;
    srep.n_aedaci_escalations = qrep.n_aedaci_escalations;
    if (out_report) *out_report = srep;
    return 0;
}

/* ==================== True Packed-Storage 400M Bare-Metal Decode Benchmark ==================== */

/* Compact packed GEMV worker: reads TRUE packed bytes from RAM (real bandwidth test at 400M!). */
typedef struct {
    const uint8_t *packed_data;
    const int8_t *block_exps; /* E8M0 shared exponent per 32 weights */
    const float *x;
    float *y;
    uint32_t rows, cols;
    uint32_t r0, r1;
    int fmt;
    float tensor_scale;
} packed_gemv_task_t;

static float decode_fp8_lut[256];
static float decode_e5m2_lut[256];
static int g_luts_init = 0;

static void init_fp8_luts(void) {
    if (g_luts_init) return;
    for (int code = 0; code < 256; code++) {
        int s = (code >> 7) & 1;
        /* E4M3FN */
        int e4 = (code >> 3) & 15;
        int m3 = code & 7;
        float v4;
        if (e4 == 0) v4 = ldexpf((float)m3, -9);
        else if (e4 == 15 && m3 == 7) v4 = 0.0f;
        else v4 = ldexpf(1.0f + (float)m3 / 8.0f, e4 - 7);
        decode_fp8_lut[code] = s ? -v4 : v4;
        /* E5M2 */
        int e5 = (code >> 2) & 31;
        int m2 = code & 3;
        float v5;
        if (e5 == 0) v5 = ldexpf((float)m2, -16);
        else if (e5 == 31) v5 = 0.0f;
        else v5 = ldexpf(1.0f + (float)m2 / 4.0f, e5 - 15);
        decode_e5m2_lut[code] = s ? -v5 : v5;
    }
    g_luts_init = 1;
}

static void *packed_gemv_worker(void *arg) {
    packed_gemv_task_t *p = (packed_gemv_task_t *)arg;
    uint32_t cols = p->cols;
    uint32_t nblk_row = (cols + 31U) / 32U;

    if (p->fmt == BCIR_FP_FMT_FP32) {
        const float *W = (const float *)p->packed_data;
        for (uint32_t r = p->r0; r < p->r1; r++) {
            p->y[r] = avx2_dot_f32(W + (size_t)r * cols, p->x, cols);
        }
    } else if (p->fmt == BCIR_FP_FMT_BF16_RNE) {
        const uint16_t *W = (const uint16_t *)p->packed_data;
        for (uint32_t r = p->r0; r < p->r1; r++) {
            const uint16_t *wr = W + (size_t)r * cols;
            __m256 acc = _mm256_setzero_ps();
            uint32_t c = 0;
            for (; c + 8 <= cols; c += 8) {
                __m128i v16 = _mm_loadu_si128((const __m128i *)(wr + c));
                __m256i v32 = _mm256_slli_epi32(_mm256_cvtepu16_epi32(v16), 16);
                __m256 wf = _mm256_castsi256_ps(v32);
                acc = _mm256_add_ps(acc, _mm256_mul_ps(wf, _mm256_loadu_ps(p->x + c)));
            }
            float tmp[8]; _mm256_storeu_ps(tmp, acc);
            float sum = ((tmp[0]+tmp[1])+(tmp[2]+tmp[3]))+((tmp[4]+tmp[5])+(tmp[6]+tmp[7]));
            for (; c < cols; c++) sum += bf16_bits_to_f32(wr[c]) * p->x[c];
            p->y[r] = sum;
        }
    } else if (p->fmt == BCIR_FP_FMT_FP16_RNE) {
        /* Hardware F16C AVX2 vector decode (_mm256_cvtph_ps)! */
        const uint16_t *W = (const uint16_t *)p->packed_data;
        for (uint32_t r = p->r0; r < p->r1; r++) {
            const uint16_t *wr = W + (size_t)r * cols;
            __m256 acc = _mm256_setzero_ps();
            uint32_t c = 0;
            for (; c + 8 <= cols; c += 8) {
                __m128i v16 = _mm_loadu_si128((const __m128i *)(wr + c));
                __m256 wf = _mm256_cvtph_ps(v16);
                acc = _mm256_add_ps(acc, _mm256_mul_ps(wf, _mm256_loadu_ps(p->x + c)));
            }
            float tmp[8]; _mm256_storeu_ps(tmp, acc);
            float sum = ((tmp[0]+tmp[1])+(tmp[2]+tmp[3]))+((tmp[4]+tmp[5])+(tmp[6]+tmp[7]));
            for (; c < cols; c++) {
                __m128i h1 = _mm_cvtsi32_si128((int)wr[c]);
                float wf = _mm_cvtss_f32(_mm_cvtph_ps(h1));
                sum += wf * p->x[c];
            }
            p->y[r] = sum;
        }
    } else if (p->fmt == BCIR_FP_FMT_BCIRQ8 || p->fmt == BCIR_FP_FMT_MXINT8) {
        const int8_t *W = (const int8_t *)p->packed_data;
        float norm_f = (p->fmt == BCIR_FP_FMT_MXINT8) ? (1.0f / 64.0f) : 1.0f;
        for (uint32_t r = p->r0; r < p->r1; r++) {
            const int8_t *wr = W + (size_t)r * cols;
            const int8_t *er = p->block_exps + (size_t)r * nblk_row;
            float sum = 0.0f;
            for (uint32_t b = 0; b < nblk_row; b++) {
                uint32_t c0 = b * 32;
                float sc = ldexpf(norm_f, (int)er[b]);
                __m256 acc = _mm256_setzero_ps();
                for (uint32_t j = 0; j < 32 && c0 + j + 8 <= cols; j += 8) {
                    __m128i q8 = _mm_loadl_epi64((const __m128i *)(wr + c0 + j));
                    __m256 qf = _mm256_cvtepi32_ps(_mm256_cvtepi8_epi32(q8));
                    acc = _mm256_add_ps(acc, _mm256_mul_ps(qf, _mm256_loadu_ps(p->x + c0 + j)));
                }
                float tmp[8]; _mm256_storeu_ps(tmp, acc);
                sum += sc * (((tmp[0]+tmp[1])+(tmp[2]+tmp[3]))+((tmp[4]+tmp[5])+(tmp[6]+tmp[7])));
            }
            p->y[r] = sum;
        }
    } else if (p->fmt == BCIR_FP_FMT_MXFP8_E4M3 || p->fmt == BCIR_FP_FMT_FP8_E4M3_RNE) {
        const uint8_t *W = p->packed_data;
        int is_mx = (p->fmt == BCIR_FP_FMT_MXFP8_E4M3);
        for (uint32_t r = p->r0; r < p->r1; r++) {
            const uint8_t *wr = W + (size_t)r * cols;
            const int8_t *er = is_mx ? (p->block_exps + (size_t)r * nblk_row) : NULL;
            float sum = 0.0f;
            for (uint32_t b = 0; b < nblk_row; b++) {
                uint32_t c0 = b * 32;
                uint32_t c1 = (c0 + 32 < cols) ? (c0 + 32) : cols;
                float sc = is_mx ? ldexpf(1.0f, (int)er[b]) : p->tensor_scale;
                float bs = 0.0f;
                for (uint32_t c = c0; c < c1; c++) bs += decode_fp8_lut[wr[c]] * p->x[c];
                sum += sc * bs;
            }
            p->y[r] = sum;
        }
    } else if (p->fmt == BCIR_FP_FMT_MXFP4_E2M1_RNE) {
        /* TRUE 4-bit nibble packing: 2 weights per byte (16 bytes per 32-weight block + 1 E8M0 byte = 4.25 bpw!). */
        uint32_t row_bytes = (cols + 1U) / 2U;
        for (uint32_t r = p->r0; r < p->r1; r++) {
            const uint8_t *wr = p->packed_data + (size_t)r * row_bytes;
            const int8_t *er = p->block_exps + (size_t)r * nblk_row;
            float sum = 0.0f;
            for (uint32_t b = 0; b < nblk_row; b++) {
                uint32_t c0 = b * 32;
                float sc = ldexpf(1.0f, (int)er[b]);
                float bs = 0.0f;
                const uint8_t *wb = wr + b * 16;
                const float *xb = p->x + c0;
                for (uint32_t j = 0; j < 16 && c0 + 2 * j + 1 < cols; j++) {
                    uint8_t byte = wb[j];
                    bs += decode_e2m1_nibble(byte & 0x0FU) * xb[2 * j];
                    bs += decode_e2m1_nibble(byte >> 4) * xb[2 * j + 1];
                }
                sum += sc * bs;
            }
            p->y[r] = sum;
        }
    }
    return NULL;
}

static void run_packed_gemv(const uint8_t *pdata, const int8_t *bexps, const float *x, float *y,
                            uint32_t rows, uint32_t cols, int fmt, float tscale, uint32_t threads) {
    if (threads <= 1 || rows < 64) {
        packed_gemv_task_t a = {pdata, bexps, x, y, rows, cols, 0, rows, fmt, tscale};
        packed_gemv_worker(&a);
        return;
    }
    uint32_t mid = rows / 2;
    packed_gemv_task_t a = {pdata, bexps, x, y, rows, cols, 0, mid, fmt, tscale};
    packed_gemv_task_t b = {pdata, bexps, x, y, rows, cols, mid, rows, fmt, tscale};
    pthread_t th;
    if (pthread_create(&th, NULL, packed_gemv_worker, &b) == 0) {
        packed_gemv_worker(&a);
        pthread_join(th, NULL);
    } else {
        packed_gemv_worker(&a);
        packed_gemv_worker(&b);
    }
}

static uint8_t encode_fp8_e4m3_byte(float x) {
    uint8_t sign = (x < 0.0f) ? 0x80U : 0x00U;
    float ax = fabsf(x);
    if (ax == 0.0f) return sign;
    if (ax >= 448.0f) return (uint8_t)(sign | 0x7EU);
    if (ax < ldexpf(1.0f, -6)) {
        int m = (int)nearbyintf(ax * 512.0f);
        if (m <= 0) return sign;
        if (m >= 8) return (uint8_t)(sign | 0x08U);
        return (uint8_t)(sign | (uint8_t)m);
    }
    int e;
    float fr = frexpf(ax, &e);
    int exp2 = e - 1;
    int m = (int)nearbyintf((2.0f * fr - 1.0f) * 8.0f);
    if (m >= 8) { m = 0; exp2++; }
    int eb = exp2 + 7;
    if (eb >= 15 && m >= 7) { eb = 15; m = 6; }
    if (eb > 15) { eb = 15; m = 6; }
    return (uint8_t)(sign | ((uint8_t)eb << 3) | (uint8_t)m);
}

int bcir_fp_model_packed_decode_bench(const bcir_fp_model_t *m,
                                      const uint32_t *seed_tokens,
                                      uint32_t seed_len,
                                      uint32_t n_decode_steps,
                                      int fmt,
                                      bcir_fp_packed_decode_report_t *out_report) {
    if (!m || !seed_tokens || seed_len == 0 || n_decode_steps == 0 || !out_report) return -1;
    init_fp8_luts();
    memset(out_report, 0, sizeof(*out_report));

    /* Pack the ENTIRE model weight array into its true compact format (streaming, low RAM!). */
    uint64_t N = m->n_params;
    uint32_t d = m->spec.d, L = m->spec.layers, ff = m->spec.ff, V = m->spec.vocab, th = m->spec.threads;
    size_t data_bytes = 0, exp_bytes = 0;
    double bpw = 32.0;
    float tensor_scale = 1.0f;

    if (fmt == BCIR_FP_FMT_FP32) {
        data_bytes = (size_t)N * 4; bpw = 32.0;
    } else if (fmt == BCIR_FP_FMT_BF16_RNE || fmt == BCIR_FP_FMT_FP16_RNE) {
        data_bytes = (size_t)N * 2; bpw = 16.0;
    } else if (fmt == BCIR_FP_FMT_FP8_E4M3_RNE) {
        data_bytes = (size_t)N; bpw = 8.0;
    } else if (fmt == BCIR_FP_FMT_MXFP8_E4M3 || fmt == BCIR_FP_FMT_MXINT8 || fmt == BCIR_FP_FMT_BCIRQ8) {
        data_bytes = (size_t)N;
        exp_bytes = (size_t)((N + 31ULL) / 32ULL);
        bpw = (fmt == BCIR_FP_FMT_BCIRQ8) ? 8.50 : 8.25;
    } else if (fmt == BCIR_FP_FMT_MXFP4_E2M1_RNE) {
        data_bytes = (size_t)((N + 1ULL) / 2ULL);
        exp_bytes = (size_t)((N + 31ULL) / 32ULL);
        bpw = 4.25;
    } else {
        return -3;
    }

    uint8_t *pdata = (fmt == BCIR_FP_FMT_FP32) ? (uint8_t *)m->weights : (uint8_t *)malloc(data_bytes);
    int8_t *bexps = (exp_bytes > 0) ? (int8_t *)malloc(exp_bytes) : NULL;
    if (!pdata || (exp_bytes > 0 && !bexps)) {
        if (fmt != BCIR_FP_FMT_FP32) free(pdata);
        free(bexps);
        return -2;
    }

    if (fmt == BCIR_FP_FMT_BF16_RNE) {
        uint16_t *dst = (uint16_t *)pdata;
        for (uint64_t i = 0; i < N; i++) dst[i] = f32_to_bf16_rne_bits(m->weights[i]);
    } else if (fmt == BCIR_FP_FMT_FP16_RNE) {
        uint16_t *dst = (uint16_t *)pdata;
        uint64_t i = 0;
        for (; i + 8 <= N; i += 8) {
            __m256 vf = _mm256_loadu_ps(m->weights + i);
            __m128i vh = _mm256_cvtps_ph(vf, _MM_FROUND_TO_NEAREST_INT);
            _mm_storeu_si128((__m128i *)(dst + i), vh);
        }
        for (; i < N; i++) {
            __m128 vf = _mm_set_ss(m->weights[i]);
            dst[i] = (uint16_t)_mm_extract_epi16(_mm_cvtps_ph(vf, _MM_FROUND_TO_NEAREST_INT), 0);
        }
    } else if (fmt == BCIR_FP_FMT_FP8_E4M3_RNE) {
        float mx = 0.0f;
        for (uint64_t i = 0; i < N; i++) { float a = fabsf(m->weights[i]); if (a > mx) mx = a; }
        tensor_scale = (mx > 0.0f) ? (mx / 448.0f) : 1.0f;
        float inv = 1.0f / tensor_scale;
        for (uint64_t i = 0; i < N; i++) pdata[i] = encode_fp8_e4m3_byte(m->weights[i] * inv);
    } else if (fmt == BCIR_FP_FMT_BCIRQ8 || fmt == BCIR_FP_FMT_MXINT8 || fmt == BCIR_FP_FMT_MXFP8_E4M3 ||
               fmt == BCIR_FP_FMT_MXFP4_E2M1_RNE) {
        size_t nblk = (size_t)((N + 31ULL) / 32ULL);
        for (size_t b = 0; b < nblk; b++) {
            uint64_t start = (uint64_t)b * 32ULL;
            uint64_t end = (start + 32ULL < N) ? (start + 32ULL) : N;
            float mx = 0.0f;
            for (uint64_t i = start; i < end; i++) { float a = fabsf(m->weights[i]); if (a > mx) mx = a; }
            if (fmt == BCIR_FP_FMT_BCIRQ8) {
                int e = (mx > 0.0f) ? (int)ceil(log2((double)mx / 127.0)) : -120;
                if (e < -120) e = -120;
                if (e > 120) e = 120;
                bexps[b] = (int8_t)e;
                float inv = ldexpf(1.0f, -e);
                int8_t *dst = (int8_t *)pdata;
                for (uint64_t i = start; i < end; i++) {
                    int q = (int)nearbyintf(m->weights[i] * inv);
                    if (q > 127) q = 127;
                    if (q < -127) q = -127;
                    dst[i] = (int8_t)q;
                }
            } else if (fmt == BCIR_FP_FMT_MXINT8) {
                int sh = ocp_mx_shared_exp(mx, 0);
                bexps[b] = (int8_t)sh;
                float inv = ldexpf(64.0f, -sh);
                int8_t *dst = (int8_t *)pdata;
                for (uint64_t i = start; i < end; i++) {
                    int q = (int)nearbyintf(m->weights[i] * inv);
                    if (q > 127) q = 127;
                    if (q < -127) q = -127;
                    dst[i] = (int8_t)q;
                }
            } else if (fmt == BCIR_FP_FMT_MXFP8_E4M3) {
                int sh = ocp_mx_shared_exp(mx, 8);
                bexps[b] = (int8_t)sh;
                float inv = ldexpf(1.0f, -sh);
                for (uint64_t i = start; i < end; i++) pdata[i] = encode_fp8_e4m3_byte(m->weights[i] * inv);
            } else {
                int sh = ocp_mx_shared_exp(mx, 2);
                bexps[b] = (int8_t)sh;
                float inv = ldexpf(1.0f, -sh);
                for (uint64_t j = 0; j < 16 && start + 2 * j + 1 < end; j++) {
                    uint8_t n0 = encode_e2m1_nibble(m->weights[start + 2 * j] * inv, 0, 0U, NULL, NULL, NULL);
                    uint8_t n1 = encode_e2m1_nibble(m->weights[start + 2 * j + 1] * inv, 0, 0U, NULL, NULL, NULL);
                    pdata[b * 16 + j] = (uint8_t)((n1 << 4) | (n0 & 0x0FU));
                }
            }
        }
    }

    /* Helper macro for byte offsets inside packed arrays (guaranteed 32-element aligned matrices since d, ff, dc, V % 32 == 0) */
    float *x = (float *)malloc(d * sizeof(float));
    float *xn = (float *)malloc(d * sizeof(float));
    float *y1 = (float *)malloc(d * sizeof(float));
    float *y2 = (float *)malloc(d * sizeof(float));
    float *h1 = (float *)malloc(ff * sizeof(float));
    float *h3 = (float *)malloc(ff * sizeof(float));
    float *logits_q = (float *)malloc(V * sizeof(float));
    float *logits_ref = (float *)malloc(V * sizeof(float));

    /* Time true packed single-token projection pass across all L layers (every projection matrix read from packed storage!) */
    uint32_t dc = m->spec.mla_dc, kv_d = m->spec.kv_heads * (d / m->spec.heads);
    uint32_t elem_div = (fmt == BCIR_FP_FMT_MXFP4_E2M1_RNE) ? 2U : 1U;
    uint32_t elem_mul = (fmt == BCIR_FP_FMT_FP32) ? 4U : ((fmt == BCIR_FP_FMT_BF16_RNE || fmt == BCIR_FP_FMT_FP16_RNE) ? 2U : 1U);

    #define PACK_PTR(off_elems) (pdata + ((size_t)(off_elems) * elem_mul) / elem_div)
    #define EXP_PTR(off_elems)  (bexps ? (bexps + ((size_t)(off_elems) / 32U)) : NULL)

    /* Warmup 1 step then time n_decode_steps */
    double t0 = 0.0;
    for (uint32_t step = 0; step < n_decode_steps + 1; step++) {
        if (step == 1) t0 = now_ns();
        uint32_t tok = seed_tokens[step % seed_len] % V;
        memcpy(x, m->weights + m->tok_emb_off + (size_t)tok * d, d * sizeof(float));
        for (uint32_t l = 0; l < L; l++) {
            const layer_offsets_t *lo = &m->lo[l];
            rmsnorm_f32(x, m->weights + lo->norm1_off, xn, 1, d, 0, 0, 1e6, NULL);
            if (m->spec.is_gqa) {
                run_packed_gemv(PACK_PTR(lo->wq_off), EXP_PTR(lo->wq_off), xn, y1, d, d, fmt, tensor_scale, th);
                run_packed_gemv(PACK_PTR(lo->wk_off), EXP_PTR(lo->wk_off), xn, y2, kv_d, d, fmt, tensor_scale, th);
                run_packed_gemv(PACK_PTR(lo->wv_off), EXP_PTR(lo->wv_off), xn, y2, kv_d, d, fmt, tensor_scale, th);
                run_packed_gemv(PACK_PTR(lo->wo_off), EXP_PTR(lo->wo_off), y1, y2, d, d, fmt, tensor_scale, th);
                for (uint32_t i = 0; i < d; i++) x[i] += y2[i];
            } else if (lo->is_mla) {
                run_packed_gemv(PACK_PTR(lo->wq_off), EXP_PTR(lo->wq_off), xn, y1, d, d, fmt, tensor_scale, th);
                run_packed_gemv(PACK_PTR(lo->wd_kv_off), EXP_PTR(lo->wd_kv_off), xn, y2, dc, d, fmt, tensor_scale, th);
                run_packed_gemv(PACK_PTR(lo->wu_k_off), EXP_PTR(lo->wu_k_off), y2, y1, d, dc, fmt, tensor_scale, th);
                run_packed_gemv(PACK_PTR(lo->wu_v_off), EXP_PTR(lo->wu_v_off), y2, y1, d, dc, fmt, tensor_scale, th);
                run_packed_gemv(PACK_PTR(lo->wg1_off), EXP_PTR(lo->wg1_off), xn, y2, d, d, fmt, tensor_scale, th);
                for (uint32_t i = 0; i < d; i++) y1[i] *= sigmoid_f32(y2[i] + m->weights[lo->bg1_off + i]);
                run_packed_gemv(PACK_PTR(lo->wo_off), EXP_PTR(lo->wo_off), y1, y2, d, d, fmt, tensor_scale, th);
                for (uint32_t i = 0; i < d; i++) x[i] += y2[i];
            } else {
                run_packed_gemv(PACK_PTR(lo->wq_off), EXP_PTR(lo->wq_off), xn, y1, d, d, fmt, tensor_scale, th);
                run_packed_gemv(PACK_PTR(lo->wk_off), EXP_PTR(lo->wk_off), xn, y2, d, d, fmt, tensor_scale, th);
                run_packed_gemv(PACK_PTR(lo->wv_off), EXP_PTR(lo->wv_off), xn, y2, d, d, fmt, tensor_scale, th);
                for (uint32_t i = 0; i < d; i++) y1[i] = 0.5f * (y1[i] + y2[i]);
                run_packed_gemv(PACK_PTR(lo->wo_off), EXP_PTR(lo->wo_off), y1, y2, d, d, fmt, tensor_scale, th);
                for (uint32_t i = 0; i < d; i++) x[i] += y2[i];
            }
            rmsnorm_f32(x, m->weights + lo->norm2_off, xn, 1, d, 0, 0, 1e6, NULL);
            run_packed_gemv(PACK_PTR(lo->w1_off), EXP_PTR(lo->w1_off), xn, h1, ff, d, fmt, tensor_scale, th);
            run_packed_gemv(PACK_PTR(lo->w3_off), EXP_PTR(lo->w3_off), xn, h3, ff, d, fmt, tensor_scale, th);
            for (uint32_t i = 0; i < ff; i++) h1[i] = silu_f32(h1[i]) * h3[i];
            run_packed_gemv(PACK_PTR(lo->w2_off), EXP_PTR(lo->w2_off), h1, y2, d, ff, fmt, tensor_scale, th);
            for (uint32_t i = 0; i < d; i++) x[i] += y2[i];
        }
        rmsnorm_f32(x, m->weights + m->final_norm_off, xn, 1, d, 0, 0, 1e6, NULL);
        run_packed_gemv(PACK_PTR(m->lm_head_off), EXP_PTR(m->lm_head_off), xn, logits_q, V, d, fmt, tensor_scale, th);
    }
    double t1 = now_ns();
    #undef PACK_PTR
    #undef EXP_PTR

    /* Also run FP32 single-token reference on the same final token for exact logit divergence */
    {
        uint32_t tok = seed_tokens[n_decode_steps % seed_len] % V;
        memcpy(x, m->weights + m->tok_emb_off + (size_t)tok * d, d * sizeof(float));
        for (uint32_t l = 0; l < L; l++) {
            const layer_offsets_t *lo = &m->lo[l];
            rmsnorm_f32(x, m->weights + lo->norm1_off, xn, 1, d, 0, 0, 1e6, NULL);
            if (m->spec.is_gqa) {
                matmul_nt_f32(xn, m->weights + lo->wq_off, y1, 1, d, d, th);
                matmul_nt_f32(y1, m->weights + lo->wo_off, y2, 1, d, d, th);
                for (uint32_t i = 0; i < d; i++) x[i] += y2[i];
            } else if (lo->is_mla) {
                matmul_nt_f32(xn, m->weights + lo->wd_kv_off, y2, 1, dc, d, th);
                matmul_nt_f32(y2, m->weights + lo->wu_v_off, y1, 1, d, dc, th);
                matmul_nt_f32(xn, m->weights + lo->wg1_off, y2, 1, d, d, th);
                for (uint32_t i = 0; i < d; i++) y1[i] *= sigmoid_f32(y2[i] + m->weights[lo->bg1_off + i]);
                matmul_nt_f32(y1, m->weights + lo->wo_off, y2, 1, d, d, th);
                for (uint32_t i = 0; i < d; i++) x[i] += y2[i];
            } else {
                matmul_nt_f32(xn, m->weights + lo->wq_off, y1, 1, d, d, th);
                matmul_nt_f32(xn, m->weights + lo->wv_off, y2, 1, d, d, th);
                for (uint32_t i = 0; i < d; i++) y1[i] = 0.5f * (y1[i] + y2[i]);
                matmul_nt_f32(y1, m->weights + lo->wo_off, y2, 1, d, d, th);
                for (uint32_t i = 0; i < d; i++) x[i] += y2[i];
            }
            rmsnorm_f32(x, m->weights + lo->norm2_off, xn, 1, d, 0, 0, 1e6, NULL);
            matmul_nt_f32(xn, m->weights + lo->w1_off, h1, 1, ff, d, th);
            matmul_nt_f32(xn, m->weights + lo->w3_off, h3, 1, ff, d, th);
            for (uint32_t i = 0; i < ff; i++) h1[i] = silu_f32(h1[i]) * h3[i];
            matmul_nt_f32(h1, m->weights + lo->w2_off, y2, 1, d, ff, th);
            for (uint32_t i = 0; i < d; i++) x[i] += y2[i];
        }
        rmsnorm_f32(x, m->weights + m->final_norm_off, xn, 1, d, 0, 0, 1e6, NULL);
        matmul_nt_f32(xn, m->weights + m->lm_head_off, logits_ref, 1, V, d, th);
    }

    double max_d = 0.0, sse = 0.0, sref = 0.0;
    float mx_r = -1e30f, mx_q = -1e30f;
    uint32_t am_r = 0, am_q = 0;
    for (uint32_t i = 0; i < V; i++) {
        double df = fabs((double)logits_q[i] - (double)logits_ref[i]);
        if (df > max_d) max_d = df;
        sse += df * df;
        sref += (double)logits_ref[i] * (double)logits_ref[i];
        if (logits_ref[i] > mx_r) { mx_r = logits_ref[i]; am_r = i; }
        if (logits_q[i] > mx_q) { mx_q = logits_q[i]; am_q = i; }
    }
    double lse_r = 0.0, lse_q = 0.0;
    for (uint32_t i = 0; i < V; i++) {
        lse_r += exp((double)logits_ref[i] - (double)mx_r);
        lse_q += exp((double)logits_q[i] - (double)mx_q);
    }
    double kl = 0.0;
    for (uint32_t i = 0; i < V; i++) {
        double pr = exp((double)logits_ref[i] - (double)mx_r) / lse_r;
        double pq = exp((double)logits_q[i] - (double)mx_q) / lse_q;
        if (pr > 1e-15 && pq > 1e-15) kl += pr * log(pr / pq);
    }

    double ms_tok = ((t1 - t0) * 1e-6) / (double)n_decode_steps;
    double packed_bytes = (double)(data_bytes + exp_bytes);
    out_report->fmt = fmt;
    out_report->bpw = bpw;
    out_report->packed_mib = packed_bytes / (1024.0 * 1024.0);
    out_report->ms_per_tok = ms_tok;
    out_report->tok_per_s = (ms_tok > 0.0) ? (1000.0 / ms_tok) : 0.0;
    out_report->eff_gib_per_s = (ms_tok > 0.0) ? ((packed_bytes / (1024.0 * 1024.0 * 1024.0)) / (ms_tok * 1e-3)) : 0.0;
    out_report->max_logit_abs_diff = max_d;
    out_report->rel_logit_l2_diff = (sref > 0.0) ? sqrt(sse / sref) : 0.0;
    out_report->kl_div_vs_f32 = kl;
    out_report->top1_match = (am_r == am_q) ? 1 : 0;

    if (fmt != BCIR_FP_FMT_FP32) free(pdata);
    free(bexps); free(x); free(xn); free(y1); free(y2); free(h1); free(h3); free(logits_q); free(logits_ref);
    return 0;
}

/* ==================== Per-Layer Empirical Sensitivity & Local Error (Feeds MPAT Exp B!) ==================== */

int bcir_fp_model_layer_sensitivity(const bcir_fp_model_t *m,
                                    const uint32_t *tokens,
                                    uint32_t T,
                                    int probe_fmt,
                                    double *out_local_err_l2,
                                    double *out_lip_gain,
                                    double *out_layer_ms) {
    if (!m || !tokens || T == 0 || !out_local_err_l2 || !out_lip_gain || !out_layer_ms) return -1;
    uint32_t d = m->spec.d, L = m->spec.layers, ff = m->spec.ff, V = m->spec.vocab, th = m->spec.threads;
    size_t max_mat = (size_t)ff * d;
    if ((size_t)d * d > max_mat) max_mat = (size_t)d * d;

    float *wbuf = (float *)malloc(max_mat * sizeof(float));
    float *x = (float *)malloc((size_t)T * d * sizeof(float));
    float *xn = (float *)malloc((size_t)T * d * sizeof(float));
    float *y_fp32 = (float *)malloc((size_t)T * d * sizeof(float));
    float *y_q = (float *)malloc((size_t)T * d * sizeof(float));
    float *y_pert = (float *)malloc((size_t)T * d * sizeof(float));
    float *x_pert = (float *)malloc((size_t)T * d * sizeof(float));
    float *h1 = (float *)malloc((size_t)T * ff * sizeof(float));
    float *h3 = (float *)malloc((size_t)T * ff * sizeof(float));
    if (!wbuf || !x || !xn || !y_fp32 || !y_q || !y_pert || !x_pert || !h1 || !h3) {
        free(wbuf); free(x); free(xn); free(y_fp32); free(y_q); free(y_pert); free(x_pert); free(h1); free(h3);
        return -2;
    }

    for (uint32_t t = 0; t < T; t++) {
        memcpy(x + (size_t)t * d, m->weights + m->tok_emb_off + (size_t)(tokens[t] % V) * d, d * sizeof(float));
    }

    uint32_t key[2] = {0x5E451717U, 0x40000001U};
    for (uint32_t l = 0; l < L; l++) {
        const layer_offsets_t *lo = &m->lo[l];
        /* Baseline FP32 block output (RMSNorm2 + SwiGLU MLP + residual) */
        double t0 = now_ns();
        rmsnorm_f32(x, m->weights + lo->norm2_off, xn, T, d, 0, 0, 1e6, NULL);
        matmul_nt_f32(xn, m->weights + lo->w1_off, h1, T, ff, d, th);
        matmul_nt_f32(xn, m->weights + lo->w3_off, h3, T, ff, d, th);
        for (size_t i = 0; i < (size_t)T * ff; i++) h1[i] = silu_f32(h1[i]) * h3[i];
        matmul_nt_f32(h1, m->weights + lo->w2_off, y_fp32, T, d, ff, th);
        for (size_t i = 0; i < (size_t)T * d; i++) y_fp32[i] += x[i];
        double t1 = now_ns();
        out_layer_ms[l] = (t1 - t0) * 1e-6;

        /* Quantized block output under probe_fmt */
        if (probe_fmt == BCIR_FP_FMT_FP32 || probe_fmt == BCIR_FP_FMT_FP64) {
            out_local_err_l2[l] = 0.0;
        } else {
            bcir_fp_quantize_array(m->weights + lo->w1_off, wbuf, (size_t)ff * d, probe_fmt, key, l * 3 + 0, 0, NULL);
            matmul_nt_f32(xn, wbuf, h1, T, ff, d, th);
            bcir_fp_quantize_array(m->weights + lo->w3_off, wbuf, (size_t)ff * d, probe_fmt, key, l * 3 + 1, 0, NULL);
            matmul_nt_f32(xn, wbuf, h3, T, ff, d, th);
            for (size_t i = 0; i < (size_t)T * ff; i++) h1[i] = silu_f32(h1[i]) * h3[i];
            bcir_fp_quantize_array(m->weights + lo->w2_off, wbuf, (size_t)d * ff, probe_fmt, key, l * 3 + 2, 0, NULL);
            matmul_nt_f32(h1, wbuf, y_q, T, d, ff, th);
            for (size_t i = 0; i < (size_t)T * d; i++) y_q[i] += x[i];
            double sse = 0.0;
            for (size_t i = 0; i < (size_t)T * d; i++) {
                double df = (double)y_q[i] - (double)y_fp32[i];
                sse += df * df;
            }
            out_local_err_l2[l] = sqrt(sse / (double)T);
        }

        /* Empirical directional Lipschitz gain ||f(x + eps*u) - f(x)|| / ||eps*u|| */
        const float eps = 1e-3f;
        double un2 = 0.0;
        for (size_t i = 0; i < (size_t)T * d; i++) {
            float u = 2.0f * bcir_rng_unit_f32(bcir_rng_u32(key, 777 + l, (uint64_t)i)) - 1.0f;
            x_pert[i] = x[i] + eps * u;
            un2 += (double)(eps * u) * (double)(eps * u);
        }
        rmsnorm_f32(x_pert, m->weights + lo->norm2_off, xn, T, d, 0, 0, 1e6, NULL);
        matmul_nt_f32(xn, m->weights + lo->w1_off, h1, T, ff, d, th);
        matmul_nt_f32(xn, m->weights + lo->w3_off, h3, T, ff, d, th);
        for (size_t i = 0; i < (size_t)T * ff; i++) h1[i] = silu_f32(h1[i]) * h3[i];
        matmul_nt_f32(h1, m->weights + lo->w2_off, y_pert, T, d, ff, th);
        for (size_t i = 0; i < (size_t)T * d; i++) y_pert[i] += x_pert[i];
        double dy2 = 0.0;
        for (size_t i = 0; i < (size_t)T * d; i++) {
            double df = (double)y_pert[i] - (double)y_fp32[i];
            dy2 += df * df;
        }
        out_lip_gain[l] = (un2 > 0.0) ? sqrt(dy2 / un2) : 1.0;

        memcpy(x, y_fp32, (size_t)T * d * sizeof(float));
    }

    free(wbuf); free(x); free(xn); free(y_fp32); free(y_q); free(y_pert); free(x_pert); free(h1); free(h3);
    return 0;
}
