/*===- bcir_g5_geo_engine.c - BCIR G5 Graph-Aware Precision, Real BCIR Layer,
 *  Streaming Error Feedback, ODE/PDE Stepping, Shared-Exp Outliers,
 *  Bit-Exact Posit(32,2)+Quire vs Kulisch & Tile-Level AEDACI Fallback
 *
 * Pure ISO C11 (GCC 13 -O3 -mavx2 -mfma -mf16c -ffp-contract=off -Werror;
 * Clang 23 ASan+LSan+UBSan clean). Links against BCIR's freestanding
 * runtime/c/bcir_rng.c and runtime/c/bcir_arch_ops.c.
 *===------------------------------------------------------------------------===*/
#define _POSIX_C_SOURCE 200809L

#include "bcir_g5_geo_engine.h"
#include "bcir_arch_ops.h"
#include "bcir_rng.h"

#include <immintrin.h>
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static double now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1e9 + (double)ts.tv_nsec;
}

static inline uint32_t f32_to_u32(float x) {
    uint32_t u;
    memcpy(&u, &x, sizeof(u));
    return u;
}

static inline float u32_to_f32(uint32_t u) {
    float x;
    memcpy(&x, &u, sizeof(x));
    return x;
}

static inline float f32_to_bf16_rne(float x) {
    uint32_t u = f32_to_u32(x);
    if ((u & 0x7F800000u) == 0x7F800000u) return x; /* inf/nan */
    uint32_t lsb = (u >> 16) & 1u;
    uint32_t rb = 0x7FFFu + lsb;
    u = (u + rb) & 0xFFFF0000u;
    return u32_to_f32(u);
}

static inline float f32_to_bf16_sr(float x, uint32_t rand_u32) {
    uint32_t u = f32_to_u32(x);
    if ((u & 0x7F800000u) == 0x7F800000u) return x;
    /* Add top 16 uniform random bits to low 16 mantissa bits (symmetric sign-mag) */
    uint32_t sign = u & 0x80000000u;
    uint32_t mag = u & 0x7FFFFFFFu;
    uint32_t r16 = rand_u32 >> 16;
    mag = (mag + r16) & 0xFFFF0000u;
    if (mag >= 0x7F800000u) mag = 0x7F7F0000u;
    return u32_to_f32(sign | mag);
}

static inline float f32_to_fp16_rne(float x) {
#if defined(__F16C__)
    __m128 v = _mm_set_ss(x);
    __m128i h = _mm_cvtps_ph(v, _MM_FROUND_TO_NEAREST_INT);
    __m128 out = _mm_cvtph_ps(h);
    return _mm_cvtss_f32(out);
#else
    if (!isfinite(x)) return x;
    float ax = fabsf(x);
    if (ax > 65504.0f) return copysignf(65504.0f, x);
    if (ax < 5.9604645e-8f) return copysignf(0.0f, x);
    int e;
    float m = frexpf(ax, &e);
    if (e < -13) {
        float s = ldexpf(1.0f, -24);
        return copysignf(nearbyintf(ax / s) * s, x);
    }
    float q = nearbyintf(m * 2048.0f) / 2048.0f;
    return copysignf(ldexpf(q, e), x);
#endif
}

static inline float f32_to_fp16_sr(float x, uint32_t rand_u32) {
    if (!isfinite(x)) return x;
    float ax = fabsf(x);
    if (ax == 0.0f) return 0.0f;
    if (ax >= 65504.0f) return copysignf(65504.0f, x);
    int e;
    float m = frexpf(ax, &e);
    /* FP16 normal spacing at [2^(e-1), 2^e) is 2^(e-11); subnormal floor is 2^-24 */
    int step_e = (e - 11 < -24) ? -24 : (e - 11);
    float step = ldexpf(1.0f, step_e);
    float scaled = ax / step;
    float lo = floorf(scaled);
    float frac = scaled - lo;
    float u = bcir_rng_unit_f32(rand_u32);
    float q = (u < frac) ? (lo + 1.0f) : lo;
    float val = q * step;
    if (val > 65504.0f) val = 65504.0f;
    (void)m;
    return copysignf(val, x);
}

static inline double cast_val_fmt(double v, int fmt) {
    if (fmt == G5_FMT_FP64) return v;
    if (fmt == G5_FMT_FP32) return (double)(float)v;
    if (fmt == G5_FMT_BF16) return (double)f32_to_bf16_rne((float)v);
    if (fmt == G5_FMT_FP16) return (double)f32_to_fp16_rne((float)v);
    return (double)(float)v;
}

/* ============================================================================
 * 1. Bit-Exact IEEE-FP32 Kulisch Superaccumulator (1,024-bit signed fixed)
 *    Covers every exact FP32 product m_a*m_b * 2^(e_a+e_b) with base 2^-320
 * ============================================================================*/
typedef struct {
    uint64_t w[16]; /* two's complement 1024-bit fixed point, LSB = 2^-320 */
} kulisch_acc_t;

static void kulisch_zero(kulisch_acc_t *k) {
    memset(k->w, 0, sizeof(k->w));
}

static void kulisch_add_u128_shifted(kulisch_acc_t *k, uint64_t lo, uint64_t hi, int bit_pos, int neg) {
    if (lo == 0 && hi == 0) return;
    int word = bit_pos >> 6;
    int shift = bit_pos & 63;
    if (word < 0 || word >= 15) return;

    uint64_t add[4] = {0, 0, 0, 0};
    if (shift == 0) {
        add[0] = lo;
        add[1] = hi;
    } else {
        add[0] = lo << shift;
        add[1] = (lo >> (64 - shift)) | (hi << shift);
        add[2] = hi >> (64 - shift);
    }

    if (!neg) {
        uint64_t carry = 0;
        for (int i = 0; i < 3 && word + i < 16; ++i) {
            uint64_t a = k->w[word + i];
            uint64_t b = add[i];
            uint64_t s1 = a + b;
            uint64_t c1 = (s1 < a) ? 1u : 0u;
            uint64_t s2 = s1 + carry;
            uint64_t c2 = (s2 < s1) ? 1u : 0u;
            k->w[word + i] = s2;
            carry = c1 + c2;
        }
        for (int j = word + 3; carry && j < 16; ++j) {
            uint64_t a = k->w[j];
            k->w[j] = a + carry;
            carry = (k->w[j] < a) ? 1u : 0u;
        }
    } else {
        uint64_t borrow = 0;
        for (int i = 0; i < 3 && word + i < 16; ++i) {
            uint64_t a = k->w[word + i];
            uint64_t b = add[i];
            uint64_t d1 = a - b;
            uint64_t b1 = (a < b) ? 1u : 0u;
            uint64_t d2 = d1 - borrow;
            uint64_t b2 = (d1 < borrow) ? 1u : 0u;
            k->w[word + i] = d2;
            borrow = b1 + b2;
        }
        for (int j = word + 3; borrow && j < 16; ++j) {
            uint64_t a = k->w[j];
            k->w[j] = a - borrow;
            borrow = (a < borrow) ? 1u : 0u;
        }
    }
}

static inline void decode_f32_exact(float x, int *sign, uint32_t *mant, int *exp2) {
    uint32_t u = f32_to_u32(x);
    *sign = (int)(u >> 31);
    uint32_t e = (u >> 23) & 0xFFu;
    uint32_t f = u & 0x7FFFFFu;
    if (e == 0) {
        *mant = f;
        *exp2 = -149;
    } else {
        *mant = f | 0x800000u;
        *exp2 = (int)e - 127 - 23;
    }
}

static void kulisch_fma_f32(kulisch_acc_t *k, float a, float b) {
    int sa, sb, ea, eb;
    uint32_t ma, mb;
    decode_f32_exact(a, &sa, &ma, &ea);
    decode_f32_exact(b, &sb, &mb, &eb);
    if (ma == 0 || mb == 0) return;
    uint64_t prod = (uint64_t)ma * (uint64_t)mb; /* <= 48 bits */
    int bit_pos = (ea + eb) + 320;
    kulisch_add_u128_shifted(k, prod, 0u, bit_pos, sa ^ sb);
}

static double kulisch_to_f64(const kulisch_acc_t *k) {
    uint64_t mag[16];
    int neg = (k->w[15] >> 63) != 0;
    if (!neg) {
        memcpy(mag, k->w, sizeof(mag));
    } else {
        uint64_t carry = 1u;
        for (int i = 0; i < 16; ++i) {
            uint64_t inv = ~k->w[i];
            mag[i] = inv + carry;
            carry = (mag[i] < inv) ? 1u : 0u;
        }
    }
    int top = 15;
    while (top >= 0 && mag[top] == 0) top--;
    if (top < 0) return 0.0;
    /* Reconstruct from top 3 words (192 bits >> 53 bits of FP64) */
    double val = ldexp((double)mag[top], top * 64 - 320);
    if (top >= 1) val += ldexp((double)mag[top - 1], (top - 1) * 64 - 320);
    if (top >= 2) val += ldexp((double)mag[top - 2], (top - 2) * 64 - 320);
    return neg ? -val : val;
}

/* ============================================================================
 * 2. Bit-Exact Posit(32, es=2) + 512-bit Fixed-Point Quire (Standard Posit-2022)
 *    LSB of 512-bit Quire = 2^-256 (256 frac bits + 256 int bits)
 * ============================================================================*/
typedef uint32_t posit32_t;

typedef struct {
    uint64_t w[8]; /* 512-bit two's complement fixed point, LSB = 2^-256 */
} quire32_t;

static void quire32_zero(quire32_t *q) {
    memset(q->w, 0, sizeof(q->w));
}

static int posit32_decode(posit32_t p, int *sign, uint64_t *mant, int *exp2) {
    if (p == 0u) { *sign = 0; *mant = 0; *exp2 = 0; return 0; }
    if (p == 0x80000000u) { *sign = 0; *mant = 0; *exp2 = 0; return -1; } /* NaR */
    int s = (int)(p >> 31);
    uint32_t u = s ? (0u - p) : p;
    /* Strip sign bit -> shift left by 1 so regime starts at bit 31 */
    uint32_t body = u << 1;
    int rbit = (int)(body >> 31);
    int run = 0;
    while (run < 31 && (int)((body >> (31 - run)) & 1u) == rbit) run++;
    int k = rbit ? (run - 1) : (-run);
    int pos = run + 1; /* bits consumed after sign: run + terminator */
    int rem_bits = 31 - pos;
    int es_val = 0;
    uint32_t frac = 0;
    int fbits = 0;
    if (rem_bits >= 2) {
        es_val = (int)((body >> (32 - pos - 2)) & 3u);
        fbits = rem_bits - 2;
        if (fbits > 0) {
            frac = (body << (pos + 2)) >> (32 - fbits);
        }
    } else if (rem_bits == 1) {
        es_val = (int)(((body >> (32 - pos - 1)) & 1u) << 1);
        fbits = 0;
    }
    *sign = s;
    *mant = ((uint64_t)1u << fbits) | (uint64_t)frac;
    *exp2 = (4 * k + es_val) - fbits;
    return 1;
}

static posit32_t posit32_from_f64(double x) {
    if (x == 0.0) return 0u;
    if (!isfinite(x)) return 0x80000000u;
    int s = (x < 0.0) ? 1 : 0;
    double ax = fabs(x);
    int e_raw;
    double m = frexp(ax, &e_raw); /* ax = m * 2^e_raw, m in [0.5, 1) */
    int scale = e_raw - 1;        /* ax = (2*m) * 2^scale, 2*m in [1, 2) */
    if (scale > 120) return s ? 0x80000001u : 0x7FFFFFFFu;
    if (scale < -120) return s ? 0xFFFFFFFFu : 0x00000001u;
    int k = (scale >= 0) ? (scale >> 2) : -(((-scale) + 3) >> 2);
    int es_val = scale - 4 * k; /* in [0, 3] */
    /* Regime encoding: if k >= 0 -> (k+1) ones then 0; if k < 0 -> (-k) zeros then 1 */
    uint32_t reg_len = (uint32_t)(k >= 0 ? (k + 2) : (-k + 1));
    uint64_t reg_bits = (k >= 0) ? ((((uint64_t)1u << (k + 1)) - 1u) << 1) : 1u;
    if (reg_len > 31u) {
        uint32_t u = (k >= 0) ? 0x7FFFFFFFu : 0x00000001u;
        return s ? (0u - u) : u;
    }
    int rem = 31 - (int)reg_len;
    double frac_d = (2.0 * m) - 1.0; /* in [0, 1) */
    uint32_t u = 0;
    if (rem >= 2) {
        int fbits = rem - 2;
        double scaled = frac_d * (double)((uint64_t)1u << fbits);
        uint64_t f_q = (uint64_t)floor(scaled);
        double rem_f = scaled - (double)f_q;
        uint64_t payload = (reg_bits << rem) | ((uint64_t)es_val << fbits) | f_q;
        if (rem_f > 0.5 || (rem_f == 0.5 && (payload & 1u))) payload += 1u; /* exact RNE */
        if (payload > 0x7FFFFFFFu) payload = 0x7FFFFFFFu;
        u = (uint32_t)payload;
    } else if (rem == 1) {
        uint64_t payload = (reg_bits << 1) | (uint64_t)(es_val >> 1);
        if ((es_val & 1) && (frac_d > 0.0 || (payload & 1u))) payload += 1u;
        if (payload > 0x7FFFFFFFu) payload = 0x7FFFFFFFu;
        u = (uint32_t)payload;
    } else {
        /* rem == 0 (reg_len == 31): representable regime-only values 0x7FFFFFFE (2^116)
         * and 0x00000001 (2^-120). Round to nearest even at geometric midpoint 2^(4k+2). */
        uint64_t payload = reg_bits;
        int round_bit = (es_val >> 1) & 1;
        int sticky = ((es_val & 1) != 0) || (frac_d > 0.0);
        if (round_bit && (sticky || (payload & 1u))) payload += 1u;
        if (payload > 0x7FFFFFFFu) payload = 0x7FFFFFFFu;
        u = (uint32_t)payload;
    }
    return s ? (0u - u) : u;
}

static double posit32_to_f64(posit32_t p) {
    int s, e;
    uint64_t m;
    int st = posit32_decode(p, &s, &m, &e);
    if (st == 0) return 0.0;
    if (st < 0) return NAN;
    double v = ldexp((double)m, e);
    return s ? -v : v;
}

static void quire32_add_u128_shifted(quire32_t *q, uint64_t lo, uint64_t hi, int bit_pos, int neg) {
    if (lo == 0 && hi == 0) return;
    if (bit_pos < 0 || bit_pos >= 512) return;
    int word = bit_pos >> 6;
    int shift = bit_pos & 63;
    uint64_t add[3] = {0, 0, 0};
    if (shift == 0) {
        add[0] = lo; add[1] = hi;
    } else {
        add[0] = lo << shift;
        add[1] = (lo >> (64 - shift)) | (hi << shift);
        add[2] = hi >> (64 - shift);
    }
    if (!neg) {
        uint64_t carry = 0;
        for (int i = 0; i < 3 && word + i < 8; ++i) {
            uint64_t a = q->w[word + i];
            uint64_t b = add[i];
            uint64_t s1 = a + b;
            uint64_t c1 = (s1 < a) ? 1u : 0u;
            uint64_t s2 = s1 + carry;
            uint64_t c2 = (s2 < s1) ? 1u : 0u;
            q->w[word + i] = s2;
            carry = c1 + c2;
        }
        for (int j = word + 3; carry && j < 8; ++j) {
            uint64_t a = q->w[j];
            q->w[j] = a + carry;
            carry = (q->w[j] < a) ? 1u : 0u;
        }
    } else {
        uint64_t borrow = 0;
        for (int i = 0; i < 3 && word + i < 8; ++i) {
            uint64_t a = q->w[word + i];
            uint64_t b = add[i];
            uint64_t d1 = a - b;
            uint64_t b1 = (a < b) ? 1u : 0u;
            uint64_t d2 = d1 - borrow;
            uint64_t b2 = (d1 < borrow) ? 1u : 0u;
            q->w[word + i] = d2;
            borrow = b1 + b2;
        }
        for (int j = word + 3; borrow && j < 8; ++j) {
            uint64_t a = q->w[j];
            q->w[j] = a - borrow;
            borrow = (a < borrow) ? 1u : 0u;
        }
    }
}

static void quire32_fma(quire32_t *q, posit32_t a, posit32_t b) {
    int sa, sb, ea, eb;
    uint64_t ma, mb;
    if (posit32_decode(a, &sa, &ma, &ea) <= 0) return;
    if (posit32_decode(b, &sb, &mb, &eb) <= 0) return;
    /* ma, mb <= 2^28, so product fits in 56 bits (< 64 bits)! */
    uint64_t prod = ma * mb;
    int bit_pos = (ea + eb) + 256;
    if (bit_pos < 0) return;
    quire32_add_u128_shifted(q, prod, 0u, bit_pos, sa ^ sb);
}

static double quire32_to_f64(const quire32_t *q) {
    uint64_t mag[8];
    int neg = (q->w[7] >> 63) != 0;
    if (!neg) {
        memcpy(mag, q->w, sizeof(mag));
    } else {
        uint64_t carry = 1u;
        for (int i = 0; i < 8; ++i) {
            uint64_t inv = ~q->w[i];
            mag[i] = inv + carry;
            carry = (mag[i] < inv) ? 1u : 0u;
        }
    }
    int top = 7;
    while (top >= 0 && mag[top] == 0) top--;
    if (top < 0) return 0.0;
    double val = ldexp((double)mag[top], top * 64 - 256);
    if (top >= 1) val += ldexp((double)mag[top - 1], (top - 1) * 64 - 256);
    if (top >= 2) val += ldexp((double)mag[top - 2], (top - 2) * 64 - 256);
    return neg ? -val : val;
}

/* ============================================================================
 * 3. OCP MX v1.0 Block-32 Quantizers (E8M0 Shared Exponent)
 * ============================================================================*/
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

static inline float quant_elem_mxfp8_e4m3(float v) {
    if (v == 0.0f) return 0.0f;
    float av = fabsf(v);
    if (av >= 448.0f) return copysignf(448.0f, v);
    int e;
    float m = frexpf(av, &e);
    int se = (e - 4 < -9) ? -9 : (e - 4);
    float step = ldexpf(1.0f, se);
    float q = nearbyintf(av / step) * step;
    if (q > 448.0f) q = 448.0f;
    (void)m;
    return copysignf(q, v);
}

static inline float quant_elem_mxfp6_e2m3(float v) {
    if (v == 0.0f) return 0.0f;
    float av = fabsf(v);
    if (av >= 7.5f) return copysignf(7.5f, v);
    int e;
    float m = frexpf(av, &e);
    int se = (e - 4 < -3) ? -3 : (e - 4);
    float step = ldexpf(1.0f, se);
    float q = nearbyintf(av / step) * step;
    if (q > 7.5f) q = 7.5f;
    (void)m;
    return copysignf(q, v);
}

static inline float quant_elem_mxfp4_e2m1(float v) {
    static const float lut[8] = {0.0f, 0.5f, 1.0f, 1.5f, 2.0f, 3.0f, 4.0f, 6.0f};
    float av = fabsf(v);
    int best = 0;
    float bd = fabsf(av - lut[0]);
    for (int i = 1; i < 8; ++i) {
        float d = fabsf(av - lut[i]);
        /* Round-to-nearest-even: on exact midpoint ties, prefer the even code (i & 1) == 0 */
        if (d < bd || (d == bd && (i & 1) == 0)) { bd = d; best = i; }
    }
    return copysignf(lut[best], v);
}

static void mx_quant_block32(const float *src, float *dst, size_t n, int mx_fmt) {
    /* OCP MX v1.0 Section 6.3: shared_exp = floor(log2(amax)) - elem_max_exp */
    int elem_max_exp = 8; /* MXFP8 E4M3: max normal 448 = 1.75 * 2^8 */
    if (mx_fmt == G5_FMT_MXINT8) elem_max_exp = 6;       /* max normal 127 = 1.984375 * 2^6 */
    else if (mx_fmt == G5_FMT_MXFP6_E2M3) elem_max_exp = 2; /* max normal 7.5 = 1.875 * 2^2 */
    else if (mx_fmt == G5_FMT_MXFP4_E2M1) elem_max_exp = 2; /* max normal 6.0 = 1.5 * 2^2 */

    for (size_t base = 0; base < n; base += 32u) {
        size_t len = (base + 32u <= n) ? 32u : (n - base);
        float amax = 0.0f;
        for (size_t i = 0; i < len; ++i) {
            float a = fabsf(src[base + i]);
            if (a > amax) amax = a;
        }
        if (amax == 0.0f) {
            for (size_t i = 0; i < len; ++i) dst[base + i] = 0.0f;
            continue;
        }
        int sh = ocp_mx_shared_exp(amax, elem_max_exp);
        float scale = ldexpf(1.0f, sh);
        float inv = ldexpf(1.0f, -sh);
        for (size_t i = 0; i < len; ++i) {
            float s = src[base + i] * inv;
            float q;
            if (mx_fmt == G5_FMT_MXINT8) {
                q = nearbyintf(s);
                if (q > 127.0f) q = 127.0f;
                if (q < -127.0f) q = -127.0f;
            } else if (mx_fmt == G5_FMT_MXFP8_E4M3) {
                q = quant_elem_mxfp8_e4m3(s);
            } else if (mx_fmt == G5_FMT_MXFP6_E2M3) {
                q = quant_elem_mxfp6_e2m3(s);
            } else {
                q = quant_elem_mxfp4_e2m1(s);
            }
            dst[base + i] = q * scale;
        }
    }
}

int bcir_g5_posit32_selftest(void) {
    const double vals[9] = {0.0, 1.0, -1.0, 0.5, -2.25, 3.14159265, -1e-10, 1e10, 1e20};
    /* Exact Posit(32, es=2) tapered relative precision bounds:
     * near 1.0 (fbits=27) <= 2^-28; at 1e+-10 (fbits=19) <= 2^-20; at 1e20 (fbits=11) <= 2^-12 */
    const double tols[9] = {0.0, 1e-15, 1e-15, 1e-15, 1e-15, 5e-9, 1.5e-6, 1.5e-6, 3e-4};
    for (int i = 0; i < 9; ++i) {
        posit32_t p = posit32_from_f64(vals[i]);
        double r = posit32_to_f64(p);
        double err = (vals[i] == 0.0) ? fabs(r) : fabs(r - vals[i]) / fabs(vals[i]);
        if (err > tols[i]) return -(i + 1);
    }

    /* Regime-only Posit(32, es=2) endpoint round-trip & tie-to-even verification:
     * +2^116 -> 0x7FFFFFFE, -2^116 -> 0x80000002, +2^120 -> 0x7FFFFFFF, -2^120 -> 0x80000001,
     * +2^-120 -> 0x00000001, -2^-120 -> 0xFFFFFFFF, midpoints 2^118 -> 0x7FFFFFFE, 2^-118 -> 0x00000002 */
    if (posit32_from_f64(ldexp(1.0, 116)) != 0x7FFFFFFEu) return -20;
    if (posit32_to_f64(0x7FFFFFFEu) != ldexp(1.0, 116)) return -21;
    if (posit32_from_f64(-ldexp(1.0, 116)) != 0x80000002u) return -22;
    if (posit32_to_f64(0x80000002u) != -ldexp(1.0, 116)) return -23;
    if (posit32_from_f64(ldexp(1.0, 120)) != 0x7FFFFFFFu) return -24;
    if (posit32_to_f64(0x7FFFFFFFu) != ldexp(1.0, 120)) return -25;
    if (posit32_from_f64(-ldexp(1.0, 120)) != 0x80000001u) return -26;
    if (posit32_to_f64(0x80000001u) != -ldexp(1.0, 120)) return -27;
    if (posit32_from_f64(ldexp(1.0, -120)) != 0x00000001u) return -28;
    if (posit32_to_f64(0x00000001u) != ldexp(1.0, -120)) return -29;
    if (posit32_from_f64(-ldexp(1.0, -120)) != 0xFFFFFFFFu) return -30;
    if (posit32_to_f64(0xFFFFFFFFu) != -ldexp(1.0, -120)) return -31;
    if (posit32_from_f64(ldexp(1.0, 118)) != 0x7FFFFFFEu) return -32;
    if (posit32_from_f64(ldexp(1.0, -118)) != 0x00000002u) return -33;

    /* Exact Quire dot on finite regime-only input 2^116 * 1.0 */
    quire32_t q_hi;
    quire32_zero(&q_hi);
    quire32_fma(&q_hi, posit32_from_f64(ldexp(1.0, 116)), posit32_from_f64(1.0));
    if (quire32_to_f64(&q_hi) != ldexp(1.0, 116)) return -34;

    /* Exact Quire cancellation test: 1e12 * 1 + 1 * 1 - 1e12 * 1 == 1.0 */
    quire32_t q;
    quire32_zero(&q);
    posit32_t p_big = posit32_from_f64(1e12);
    posit32_t p_nbig = posit32_from_f64(-1e12);
    posit32_t p_one = posit32_from_f64(1.0);
    quire32_fma(&q, p_big, p_one);
    quire32_fma(&q, p_one, p_one);
    quire32_fma(&q, p_nbig, p_one);
    double qr = quire32_to_f64(&q);
    if (fabs(qr - 1.0) > 1e-12) return -100;

    /* Exact Kulisch cancellation test: 1e12f * 1 + 1 * 1 - 1e12f * 1 == 1.0 */
    kulisch_acc_t ka;
    kulisch_zero(&ka);
    kulisch_fma_f32(&ka, 1e12f, 1.0f);
    kulisch_fma_f32(&ka, 1.0f, 1.0f);
    kulisch_fma_f32(&ka, -1e12f, 1.0f);
    if (fabs(kulisch_to_f64(&ka) - 1.0) > 1e-12) return -101;

    /* MXFP4 midpoint tie-to-even verification (scalar & block32) */
    const float mp_in[7]  = {0.25f, 0.75f, 1.25f, 1.75f, 2.5f, 3.5f, 5.0f};
    const float mp_exp[7] = {0.0f,  1.0f,  1.0f,  2.0f,  2.0f, 4.0f, 4.0f};
    for (int i = 0; i < 7; ++i) {
        if (quant_elem_mxfp4_e2m1(mp_in[i]) != mp_exp[i]) return -(110 + i);
        if (quant_elem_mxfp4_e2m1(-mp_in[i]) != -mp_exp[i]) return -(120 + i);
    }

    /* OCP MX block32 shared-exponent exact round-trip verification (power-of-2 amax/max_code) */
    float blk_in[32], blk_out[32];
    memset(blk_in, 0, sizeof(blk_in));
    blk_in[0] = 6.0f; blk_in[1] = 0.5f;
    mx_quant_block32(blk_in, blk_out, 32u, G5_FMT_MXFP4_E2M1);
    if (blk_out[0] != 6.0f || blk_out[1] != 0.5f) return -130;

    memset(blk_in, 0, sizeof(blk_in));
    blk_in[0] = 4.0f; blk_in[1] = 0.75f; blk_in[2] = 1.75f; blk_in[3] = 3.5f;
    mx_quant_block32(blk_in, blk_out, 32u, G5_FMT_MXFP4_E2M1);
    if (blk_out[0] != 4.0f || blk_out[1] != 1.0f || blk_out[2] != 2.0f || blk_out[3] != 4.0f) return -131;

    memset(blk_in, 0, sizeof(blk_in));
    blk_in[0] = 448.0f; blk_in[1] = ldexpf(1.0f, -9);
    mx_quant_block32(blk_in, blk_out, 32u, G5_FMT_MXFP8_E4M3);
    if (blk_out[0] != 448.0f || blk_out[1] != ldexpf(1.0f, -9)) return -132;

    memset(blk_in, 0, sizeof(blk_in));
    blk_in[0] = 7.5f; blk_in[1] = 0.125f;
    mx_quant_block32(blk_in, blk_out, 32u, G5_FMT_MXFP6_E2M3);
    if (blk_out[0] != 7.5f || blk_out[1] != 0.125f) return -133;

    memset(blk_in, 0, sizeof(blk_in));
    blk_in[0] = 127.0f; blk_in[1] = 1.0f;
    mx_quant_block32(blk_in, blk_out, 32u, G5_FMT_MXINT8);
    if (blk_out[0] != 127.0f || blk_out[1] != 1.0f) return -134;

    return 0;
}

/* ============================================================================
 * 4. Stage 1A: Exact-Reference Small Computation Graphs (G5)
 * ============================================================================*/
static int cmp_abs_desc(const void *pa, const void *pb) {
    double a = fabs(*(const double *)pa);
    double b = fabs(*(const double *)pb);
    return (a < b) ? 1 : ((a > b) ? -1 : 0);
}

static double reduce_terms(const double *terms, uint32_t cnt, int acc_mode, int ord) {
    if (cnt == 0) return 0.0;
    double buf[256];
    double *arr = (cnt <= 256u) ? buf : (double *)malloc(cnt * sizeof(double));
    memcpy(arr, terms, cnt * sizeof(double));

    if (ord == G5_ORD_SORTED_MAG_DESC) {
        qsort(arr, cnt, sizeof(double), cmp_abs_desc);
    }

    double res = 0.0;
    if (acc_mode == G5_ACC_KULISCH) {
        kulisch_acc_t ka;
        kulisch_zero(&ka);
        for (uint32_t i = 0; i < cnt; ++i) kulisch_fma_f32(&ka, (float)arr[i], 1.0f);
        res = kulisch_to_f64(&ka);
    } else if (acc_mode == G5_ACC_FP64) {
        if (ord == G5_ORD_PAIRWISE) {
            uint32_t n = cnt;
            while (n > 1u) {
                uint32_t half = n / 2u;
                for (uint32_t i = 0; i < half; ++i) arr[i] = arr[2u * i] + arr[2u * i + 1u];
                if (n & 1u) arr[half++] = arr[n - 1u];
                n = half;
            }
            res = arr[0];
        } else {
            double s = 0.0;
            for (uint32_t i = 0; i < cnt; ++i) s += arr[i];
            res = s;
        }
    } else if (acc_mode == G5_ACC_NEUMAIER_F32 || ord == G5_ORD_NEUMAIER) {
        float s = 0.0f, c = 0.0f;
        for (uint32_t i = 0; i < cnt; ++i) {
            float x = (float)arr[i];
            float t = s + x;
            if (fabsf(s) >= fabsf(x)) c += (s - t) + x;
            else c += (x - t) + s;
            s = t;
        }
        res = (double)(s + c);
    } else if (acc_mode == G5_ACC_BF16) {
        if (ord == G5_ORD_PAIRWISE) {
            uint32_t n = cnt;
            while (n > 1u) {
                uint32_t half = n / 2u;
                for (uint32_t i = 0; i < half; ++i) {
                    arr[i] = (double)f32_to_bf16_rne(
                        f32_to_bf16_rne((float)arr[2u * i]) + f32_to_bf16_rne((float)arr[2u * i + 1u]));
                }
                if (n & 1u) arr[half++] = (double)f32_to_bf16_rne((float)arr[n - 1u]);
                n = half;
            }
            res = arr[0];
        } else {
            float s = 0.0f;
            for (uint32_t i = 0; i < cnt; ++i) {
                s = f32_to_bf16_rne(s + f32_to_bf16_rne((float)arr[i]));
            }
            res = (double)s;
        }
    } else { /* G5_ACC_FP32 */
        if (ord == G5_ORD_PAIRWISE) {
            uint32_t n = cnt;
            while (n > 1u) {
                uint32_t half = n / 2u;
                for (uint32_t i = 0; i < half; ++i) {
                    arr[i] = (double)((float)arr[2u * i] + (float)arr[2u * i + 1u]);
                }
                if (n & 1u) arr[half++] = (double)(float)arr[n - 1u];
                n = half;
            }
            res = arr[0];
        } else {
            float s = 0.0f;
            for (uint32_t i = 0; i < cnt; ++i) s += (float)arr[i];
            res = (double)s;
        }
    }
    if (arr != buf) free(arr);
    return res;
}

int bcir_g5_eval_dag(uint32_t n_nodes,
                     const uint32_t *pred_offsets,
                     const uint32_t *pred_indices,
                     const double *edge_weights,
                     uint32_t local_m,
                     const double *local_a,
                     const double *local_x,
                     const int *node_fmt,
                     const int *node_acc,
                     int reduction_order,
                     double *out_vals,
                     double *out_exact_f64) {
    if (!pred_offsets || !local_a || !local_x || !node_fmt || !node_acc || !out_vals || !out_exact_f64) {
        return -1;
    }
    double *terms = (double *)malloc((size_t)(local_m + n_nodes + 4u) * sizeof(double));
    double *terms_ex = (double *)malloc((size_t)(local_m + n_nodes + 4u) * sizeof(double));
    if (!terms || !terms_ex) { free(terms); free(terms_ex); return -2; }

    for (uint32_t v = 0; v < n_nodes; ++v) {
        uint32_t p0 = pred_offsets[v];
        uint32_t p1 = pred_offsets[v + 1u];
        int fmt = node_fmt[v];
        int acc = node_acc[v];
        uint32_t cnt = 0;

        for (uint32_t e = p0; e < p1; ++e) {
            uint32_t u = pred_indices[e];
            double w_q = cast_val_fmt(edge_weights[e], fmt);
            double yu_q = cast_val_fmt(out_vals[u], fmt);
            double prod_q = cast_val_fmt(w_q * yu_q, fmt == G5_FMT_BF16 && acc == G5_ACC_BF16 ? G5_FMT_BF16 :
                                                    (fmt == G5_FMT_FP64 ? G5_FMT_FP64 : G5_FMT_FP32));
            terms[cnt] = prod_q;
            terms_ex[cnt] = edge_weights[e] * out_exact_f64[u];
            cnt++;
        }
        for (uint32_t j = 0; j < local_m; ++j) {
            double a_val = local_a[(size_t)v * local_m + j];
            double x_val = local_x[(size_t)v * local_m + j];
            double a_q = cast_val_fmt(a_val, fmt);
            double x_q = cast_val_fmt(x_val, fmt);
            double prod_q = cast_val_fmt(a_q * x_q, fmt == G5_FMT_BF16 && acc == G5_ACC_BF16 ? G5_FMT_BF16 :
                                                    (fmt == G5_FMT_FP64 ? G5_FMT_FP64 : G5_FMT_FP32));
            terms[cnt] = prod_q;
            terms_ex[cnt] = a_val * x_val;
            cnt++;
        }
        double acc_val = reduce_terms(terms, cnt, acc, reduction_order);
        out_vals[v] = cast_val_fmt(acc_val, fmt);

        double ex = 0.0;
        for (uint32_t i = 0; i < cnt; ++i) ex += terms_ex[i];
        out_exact_f64[v] = ex;
    }

    free(terms_ex);
    free(terms);
    return 0;
}

/* ============================================================================
 * 5. Stage 1B: One Real BCIR Layer (RMSNorm1 + MLA(RoPE+SSMax) + Resid1 +
 *    RMSNorm2 + SwiGLU + Resid2) with Per-Node Precision & Exact FP64 Reference
 * ============================================================================*/
static void fill_rand_normal(float *dst, size_t n, uint32_t seed, uint64_t stream, float std) {
    uint32_t key[2] = {seed, seed ^ 0x9E3779B9u};
    for (size_t i = 0; i < n; ++i) {
        float u1 = bcir_rng_unit_f32(bcir_rng_u32(key, stream, (uint64_t)(2u * i))) + 1e-7f;
        float u2 = bcir_rng_unit_f32(bcir_rng_u32(key, stream, (uint64_t)(2u * i + 1u)));
        float z = sqrtf(-2.0f * logf(u1)) * cosf(6.283185307179586f * u2);
        dst[i] = z * std;
    }
}

static void matvec_policy(const float *W, const float *x, float *y,
                          uint32_t rows, uint32_t cols, int fmt, int acc) {
    for (uint32_t r = 0; r < rows; ++r) {
        const float *wr = W + (size_t)r * cols;
        double sum = 0.0;
        if (acc == G5_ACC_FP64) {
            double s = 0.0;
            for (uint32_t c = 0; c < cols; ++c) {
                double wv = cast_val_fmt((double)wr[c], fmt);
                double xv = cast_val_fmt((double)x[c], fmt);
                s += wv * xv;
            }
            sum = s;
        } else if (acc == G5_ACC_NEUMAIER_F32) {
            float s = 0.0f, comp = 0.0f;
            for (uint32_t c = 0; c < cols; ++c) {
                float wv = (float)cast_val_fmt((double)wr[c], fmt);
                float xv = (float)cast_val_fmt((double)x[c], fmt);
                float prod = wv * xv;
                float t = s + prod;
                if (fabsf(s) >= fabsf(prod)) comp += (s - t) + prod;
                else comp += (prod - t) + s;
                s = t;
            }
            sum = (double)(s + comp);
        } else if (acc == G5_ACC_BF16) {
            float s = 0.0f;
            for (uint32_t c = 0; c < cols; ++c) {
                float wv = f32_to_bf16_rne(wr[c]);
                float xv = f32_to_bf16_rne(x[c]);
                s = f32_to_bf16_rne(s + f32_to_bf16_rne(wv * xv));
            }
            sum = (double)s;
        } else { /* G5_ACC_FP32 (AVX2 fast path when fmt==FP32) */
            if (fmt == G5_FMT_FP32) {
                __m256 va = _mm256_setzero_ps();
                uint32_t c = 0;
                for (; c + 8u <= cols; c += 8u) {
                    va = _mm256_fmadd_ps(_mm256_loadu_ps(wr + c), _mm256_loadu_ps(x + c), va);
                }
                float tmp[8];
                _mm256_storeu_ps(tmp, va);
                float s = tmp[0] + tmp[1] + tmp[2] + tmp[3] + tmp[4] + tmp[5] + tmp[6] + tmp[7];
                for (; c < cols; ++c) s += wr[c] * x[c];
                sum = (double)s;
            } else {
                float s = 0.0f;
                for (uint32_t c = 0; c < cols; ++c) {
                    float wv = (float)cast_val_fmt((double)wr[c], fmt);
                    float xv = (float)cast_val_fmt((double)x[c], fmt);
                    s += wv * xv;
                }
                sum = (double)s;
            }
        }
        y[r] = (float)cast_val_fmt(sum, fmt);
    }
}

typedef struct {
    float *g1, *g2;
    float *wq, *wkv_d, *wuk, *wuv, *wo;
    float *wgate, *wup, *wdown;
} real_layer_w_t;

static void run_real_layer_f64_ref(const real_layer_w_t *W, const float *X,
                                   uint32_t T, uint32_t d, uint32_t H, uint32_t dc, uint32_t ff,
                                   double *Y_out) {
    uint32_t dh = d / H;
    double *n1 = (double *)calloc((size_t)T * d, sizeof(double));
    double *Q  = (double *)calloc((size_t)T * d, sizeof(double));
    double *C  = (double *)calloc((size_t)T * dc, sizeof(double));
    double *K  = (double *)calloc((size_t)T * d, sizeof(double));
    double *V  = (double *)calloc((size_t)T * d, sizeof(double));
    double *A  = (double *)calloc((size_t)T * d, sizeof(double));
    double *H1 = (double *)calloc((size_t)T * d, sizeof(double));
    double *n2 = (double *)calloc((size_t)T * d, sizeof(double));
    double *sc = (double *)calloc(T, sizeof(double));
    double *fg = (double *)calloc(ff, sizeof(double));
    double *fu = (double *)calloc(ff, sizeof(double));

    for (uint32_t t = 0; t < T; ++t) {
        double ss = 0.0;
        for (uint32_t i = 0; i < d; ++i) { double v = (double)X[(size_t)t * d + i]; ss += v * v; }
        double inv = 1.0 / sqrt(ss / (double)d + 1e-5);
        for (uint32_t i = 0; i < d; ++i) n1[(size_t)t * d + i] = (double)X[(size_t)t * d + i] * inv * (double)W->g1[i];

        for (uint32_t r = 0; r < d; ++r) {
            double s = 0.0;
            for (uint32_t c = 0; c < d; ++c) s += (double)W->wq[(size_t)r * d + c] * n1[(size_t)t * d + c];
            Q[(size_t)t * d + r] = s;
        }
        for (uint32_t r = 0; r < dc; ++r) {
            double s = 0.0;
            for (uint32_t c = 0; c < d; ++c) s += (double)W->wkv_d[(size_t)r * d + c] * n1[(size_t)t * d + c];
            C[(size_t)t * dc + r] = s;
        }
        for (uint32_t r = 0; r < d; ++r) {
            double sk = 0.0, sv = 0.0;
            for (uint32_t c = 0; c < dc; ++c) {
                sk += (double)W->wuk[(size_t)r * dc + c] * C[(size_t)t * dc + c];
                sv += (double)W->wuv[(size_t)r * dc + c] * C[(size_t)t * dc + c];
            }
            K[(size_t)t * d + r] = sk;
            V[(size_t)t * d + r] = sv;
        }
        /* RoPE on Q, K */
        for (uint32_t h = 0; h < H; ++h) {
            for (uint32_t p = 0; p + 1u < dh; p += 2u) {
                double ang = (double)t * pow(10000.0, -(double)p / (double)dh);
                double cs = cos(ang), sn = sin(ang);
                size_t idx = (size_t)t * d + h * dh + p;
                double q0 = Q[idx], q1 = Q[idx + 1u];
                Q[idx] = q0 * cs - q1 * sn; Q[idx + 1u] = q0 * sn + q1 * cs;
                double k0 = K[idx], k1 = K[idx + 1u];
                K[idx] = k0 * cs - k1 * sn; K[idx + 1u] = k0 * sn + k1 * cs;
            }
        }
        /* Causal SSMax MLA attention */
        double ssm = 0.35 * log((double)(t + 1u >= 2u ? t + 1u : 2u));
        double inv_sq = 1.0 / sqrt((double)dh);
        for (uint32_t h = 0; h < H; ++h) {
            double mx = -1e300;
            for (uint32_t j = 0; j <= t; ++j) {
                double dot = 0.0;
                for (uint32_t c = 0; c < dh; ++c) {
                    dot += (Q[(size_t)t * d + h * dh + c] * ssm) * K[(size_t)j * d + h * dh + c];
                }
                sc[j] = dot * inv_sq;
                if (sc[j] > mx) mx = sc[j];
            }
            double sum = 0.0;
            for (uint32_t j = 0; j <= t; ++j) { sc[j] = exp(sc[j] - mx); sum += sc[j]; }
            for (uint32_t c = 0; c < dh; ++c) {
                double acc = 0.0;
                for (uint32_t j = 0; j <= t; ++j) acc += (sc[j] / sum) * V[(size_t)j * d + h * dh + c];
                A[(size_t)t * d + h * dh + c] = acc;
            }
        }
        for (uint32_t r = 0; r < d; ++r) {
            double s = 0.0;
            for (uint32_t c = 0; c < d; ++c) s += (double)W->wo[(size_t)r * d + c] * A[(size_t)t * d + c];
            H1[(size_t)t * d + r] = (double)X[(size_t)t * d + r] + s;
        }
        /* Norm2 + SwiGLU + Resid2 */
        double ss2 = 0.0;
        for (uint32_t i = 0; i < d; ++i) ss2 += H1[(size_t)t * d + i] * H1[(size_t)t * d + i];
        double inv2 = 1.0 / sqrt(ss2 / (double)d + 1e-5);
        for (uint32_t i = 0; i < d; ++i) n2[(size_t)t * d + i] = H1[(size_t)t * d + i] * inv2 * (double)W->g2[i];

        for (uint32_t r = 0; r < ff; ++r) {
            double sg = 0.0, su = 0.0;
            for (uint32_t c = 0; c < d; ++c) {
                sg += (double)W->wgate[(size_t)r * d + c] * n2[(size_t)t * d + c];
                su += (double)W->wup[(size_t)r * d + c] * n2[(size_t)t * d + c];
            }
            fg[r] = (sg / (1.0 + exp(-sg))) * su;
        }
        for (uint32_t r = 0; r < d; ++r) {
            double s = 0.0;
            for (uint32_t c = 0; c < ff; ++c) s += (double)W->wdown[(size_t)r * ff + c] * fg[c];
            Y_out[(size_t)t * d + r] = H1[(size_t)t * d + r] + s;
        }
    }

    free(fu); free(fg); free(sc); free(n2); free(H1); free(A); free(V); free(K); free(C); free(Q); free(n1);
}

static void run_real_layer_policy(const real_layer_w_t *W, const float *X,
                                  uint32_t T, uint32_t d, uint32_t H, uint32_t dc, uint32_t ff,
                                  const int nfmt[G5_LAYER_NUM_NODES],
                                  const int nacc[G5_LAYER_NUM_NODES],
                                  int perturb_node, float perturb_eps,
                                  float *Y_out,
                                  float *out_norm1, float *out_silu,
                                  float *out_k, float *out_v, float *out_q) {
    uint32_t dh = d / H;
    float *n1 = (float *)calloc((size_t)T * d, sizeof(float));
    float *Q  = (float *)calloc((size_t)T * d, sizeof(float));
    float *C  = (float *)calloc((size_t)T * dc, sizeof(float));
    float *K  = (float *)calloc((size_t)T * d, sizeof(float));
    float *V  = (float *)calloc((size_t)T * d, sizeof(float));
    float *A  = (float *)calloc((size_t)T * d, sizeof(float));
    float *O  = (float *)calloc(d, sizeof(float));
    float *H1 = (float *)calloc((size_t)T * d, sizeof(float));
    float *n2 = (float *)calloc((size_t)T * d, sizeof(float));
    float *fg = (float *)calloc(ff, sizeof(float));
    float *fu = (float *)calloc(ff, sizeof(float));
    float *fm = (float *)calloc(ff, sizeof(float));
    float *fd = (float *)calloc(d, sizeof(float));
    double *sc = (double *)calloc(T, sizeof(double));

    for (uint32_t t = 0; t < T; ++t) {
        /* Node 0: norm1 */
        const float *xt = X + (size_t)t * d;
        float *n1t = n1 + (size_t)t * d;
        double ss = 0.0;
        if (nacc[0] == G5_ACC_BF16) {
            float s = 0.0f;
            for (uint32_t i = 0; i < d; ++i) {
                float v = f32_to_bf16_rne(xt[i]);
                s = f32_to_bf16_rne(s + f32_to_bf16_rne(v * v));
            }
            ss = (double)s;
        } else if (nacc[0] == G5_ACC_FP64) {
            for (uint32_t i = 0; i < d; ++i) { double v = (double)xt[i]; ss += v * v; }
        } else if (nacc[0] == G5_ACC_NEUMAIER_F32) {
            float s = 0.0f, c = 0.0f;
            for (uint32_t i = 0; i < d; ++i) {
                float v = (float)cast_val_fmt((double)xt[i], nfmt[0]);
                float p = v * v; float tmp = s + p;
                c += (fabsf(s) >= fabsf(p)) ? ((s - tmp) + p) : ((p - tmp) + s);
                s = tmp;
            }
            ss = (double)(s + c);
        } else {
            float s = 0.0f;
            for (uint32_t i = 0; i < d; ++i) { float v = (float)cast_val_fmt((double)xt[i], nfmt[0]); s += v * v; }
            ss = (double)s;
        }
        double inv = 1.0 / sqrt(ss / (double)d + 1e-5);
        for (uint32_t i = 0; i < d; ++i) {
            double v = cast_val_fmt((double)xt[i], nfmt[0]) * inv * cast_val_fmt((double)W->g1[i], nfmt[0]);
            if (perturb_node == 0) v += (double)perturb_eps * ((i & 1u) ? 1.0 : -1.0);
            n1t[i] = (float)cast_val_fmt(v, nfmt[0]);
        }
        if (out_norm1) memcpy(out_norm1 + (size_t)t * d, n1t, d * sizeof(float));

        /* Node 1: q_proj, Node 2: kv_down */
        float *qt = Q + (size_t)t * d;
        float *ct = C + (size_t)t * dc;
        matvec_policy(W->wq, n1t, qt, d, d, nfmt[1], nacc[1]);
        if (perturb_node == 1) for (uint32_t i = 0; i < d; ++i) qt[i] += perturb_eps * ((i & 1u) ? 1.0f : -1.0f);
        matvec_policy(W->wkv_d, n1t, ct, dc, d, nfmt[2], nacc[2]);
        if (perturb_node == 2) for (uint32_t i = 0; i < dc; ++i) ct[i] += perturb_eps * ((i & 1u) ? 1.0f : -1.0f);

        /* Node 3: kv_up_k, Node 4: kv_up_v */
        float *kt = K + (size_t)t * d;
        float *vt = V + (size_t)t * d;
        matvec_policy(W->wuk, ct, kt, d, dc, nfmt[3], nacc[3]);
        if (perturb_node == 3) for (uint32_t i = 0; i < d; ++i) kt[i] += perturb_eps * ((i & 1u) ? 1.0f : -1.0f);
        matvec_policy(W->wuv, ct, vt, d, dc, nfmt[4], nacc[4]);
        if (perturb_node == 4) for (uint32_t i = 0; i < d; ++i) vt[i] += perturb_eps * ((i & 1u) ? 1.0f : -1.0f);

        /* RoPE */
        for (uint32_t h = 0; h < H; ++h) {
            for (uint32_t p = 0; p + 1u < dh; p += 2u) {
                float ang = (float)t * powf(10000.0f, -(float)p / (float)dh);
                float cs = cosf(ang), sn = sinf(ang);
                uint32_t idx = h * dh + p;
                float q0 = qt[idx], q1 = qt[idx + 1u];
                qt[idx] = (float)cast_val_fmt((double)(q0 * cs - q1 * sn), nfmt[1]);
                qt[idx + 1u] = (float)cast_val_fmt((double)(q0 * sn + q1 * cs), nfmt[1]);
                float k0 = kt[idx], k1 = kt[idx + 1u];
                kt[idx] = (float)cast_val_fmt((double)(k0 * cs - k1 * sn), nfmt[3]);
                kt[idx + 1u] = (float)cast_val_fmt((double)(k0 * sn + k1 * cs), nfmt[3]);
            }
        }
        if (out_k) memcpy(out_k + (size_t)t * d, kt, d * sizeof(float));
        if (out_v) memcpy(out_v + (size_t)t * d, vt, d * sizeof(float));
        if (out_q) memcpy(out_q + (size_t)t * d, qt, d * sizeof(float));

        /* Nodes 5, 6, 7: attn_scores (SSMax), softmax, attn_pv */
        double ssm = 0.35 * log((double)(t + 1u >= 2u ? t + 1u : 2u));
        double inv_sq = 1.0 / sqrt((double)dh);
        float *at = A + (size_t)t * d;
        for (uint32_t h = 0; h < H; ++h) {
            double mx = -1e300;
            for (uint32_t j = 0; j <= t; ++j) {
                double dot = 0.0;
                if (nacc[5] == G5_ACC_BF16) {
                    float s = 0.0f;
                    for (uint32_t c = 0; c < dh; ++c) {
                        float qv = f32_to_bf16_rne(qt[h * dh + c] * (float)ssm);
                        float kv = f32_to_bf16_rne(K[(size_t)j * d + h * dh + c]);
                        s = f32_to_bf16_rne(s + f32_to_bf16_rne(qv * kv));
                    }
                    dot = (double)s;
                } else if (nacc[5] == G5_ACC_FP64) {
                    for (uint32_t c = 0; c < dh; ++c) {
                        dot += ((double)qt[h * dh + c] * ssm) * (double)K[(size_t)j * d + h * dh + c];
                    }
                } else {
                    float s = 0.0f;
                    for (uint32_t c = 0; c < dh; ++c) {
                        float qv = (float)cast_val_fmt((double)qt[h * dh + c] * ssm, nfmt[5]);
                        float kv = (float)cast_val_fmt((double)K[(size_t)j * d + h * dh + c], nfmt[5]);
                        s += qv * kv;
                    }
                    dot = (double)s;
                }
                double sv = cast_val_fmt(dot * inv_sq, nfmt[5]);
                if (perturb_node == 5) sv += (double)perturb_eps * ((j & 1u) ? 1.0 : -1.0);
                sc[j] = sv;
                if (sv > mx) mx = sv;
            }
            double sum = 0.0;
            for (uint32_t j = 0; j <= t; ++j) {
                double e = cast_val_fmt(exp(sc[j] - mx), nfmt[6]);
                sc[j] = e;
                sum = (nacc[6] == G5_ACC_BF16) ? (double)f32_to_bf16_rne((float)sum + (float)e) : (sum + e);
            }
            for (uint32_t j = 0; j <= t; ++j) {
                sc[j] = cast_val_fmt(sc[j] / (sum + 1e-12), nfmt[6]);
                if (perturb_node == 6) sc[j] += (double)perturb_eps * ((j & 1u) ? 1.0 : -1.0);
            }
            for (uint32_t c = 0; c < dh; ++c) {
                double acc_v = 0.0;
                if (nacc[7] == G5_ACC_BF16) {
                    float s = 0.0f;
                    for (uint32_t j = 0; j <= t; ++j) {
                        s = f32_to_bf16_rne(s + f32_to_bf16_rne((float)sc[j] * f32_to_bf16_rne(V[(size_t)j * d + h * dh + c])));
                    }
                    acc_v = (double)s;
                } else if (nacc[7] == G5_ACC_FP64) {
                    for (uint32_t j = 0; j <= t; ++j) acc_v += sc[j] * (double)V[(size_t)j * d + h * dh + c];
                } else {
                    float s = 0.0f;
                    for (uint32_t j = 0; j <= t; ++j) s += (float)sc[j] * (float)cast_val_fmt((double)V[(size_t)j * d + h * dh + c], nfmt[7]);
                    acc_v = (double)s;
                }
                if (perturb_node == 7) acc_v += (double)perturb_eps * ((c & 1u) ? 1.0 : -1.0);
                at[h * dh + c] = (float)cast_val_fmt(acc_v, nfmt[7]);
            }
        }

        /* Node 8: o_proj, Node 9: resid1 */
        matvec_policy(W->wo, at, O, d, d, nfmt[8], nacc[8]);
        if (perturb_node == 8) for (uint32_t i = 0; i < d; ++i) O[i] += perturb_eps * ((i & 1u) ? 1.0f : -1.0f);
        float *h1t = H1 + (size_t)t * d;
        for (uint32_t i = 0; i < d; ++i) {
            double v = cast_val_fmt((double)xt[i], nfmt[9]) + cast_val_fmt((double)O[i], nfmt[9]);
            if (perturb_node == 9) v += (double)perturb_eps * ((i & 1u) ? 1.0 : -1.0);
            h1t[i] = (float)cast_val_fmt(v, nfmt[9]);
        }

        /* Node 10: norm2 */
        float *n2t = n2 + (size_t)t * d;
        double ss2 = 0.0;
        if (nacc[10] == G5_ACC_BF16) {
            float s = 0.0f;
            for (uint32_t i = 0; i < d; ++i) { float v = f32_to_bf16_rne(h1t[i]); s = f32_to_bf16_rne(s + f32_to_bf16_rne(v * v)); }
            ss2 = (double)s;
        } else if (nacc[10] == G5_ACC_FP64) {
            for (uint32_t i = 0; i < d; ++i) { double v = (double)h1t[i]; ss2 += v * v; }
        } else {
            float s = 0.0f;
            for (uint32_t i = 0; i < d; ++i) { float v = (float)cast_val_fmt((double)h1t[i], nfmt[10]); s += v * v; }
            ss2 = (double)s;
        }
        double inv2 = 1.0 / sqrt(ss2 / (double)d + 1e-5);
        for (uint32_t i = 0; i < d; ++i) {
            double v = cast_val_fmt((double)h1t[i], nfmt[10]) * inv2 * cast_val_fmt((double)W->g2[i], nfmt[10]);
            if (perturb_node == 10) v += (double)perturb_eps * ((i & 1u) ? 1.0 : -1.0);
            n2t[i] = (float)cast_val_fmt(v, nfmt[10]);
        }

        /* Nodes 11, 12, 13: ffn_gate, ffn_up, silu_mul */
        matvec_policy(W->wgate, n2t, fg, ff, d, nfmt[11], nacc[11]);
        if (perturb_node == 11) for (uint32_t i = 0; i < ff; ++i) fg[i] += perturb_eps * ((i & 1u) ? 1.0f : -1.0f);
        matvec_policy(W->wup, n2t, fu, ff, d, nfmt[12], nacc[12]);
        if (perturb_node == 12) for (uint32_t i = 0; i < ff; ++i) fu[i] += perturb_eps * ((i & 1u) ? 1.0f : -1.0f);
        for (uint32_t i = 0; i < ff; ++i) {
            double g = cast_val_fmt((double)fg[i], nfmt[13]);
            double u = cast_val_fmt((double)fu[i], nfmt[13]);
            double v = (g / (1.0 + exp(-g))) * u;
            if (perturb_node == 13) v += (double)perturb_eps * ((i & 1u) ? 1.0 : -1.0);
            fm[i] = (float)cast_val_fmt(v, nfmt[13]);
        }
        if (out_silu) memcpy(out_silu + (size_t)t * ff, fm, ff * sizeof(float));

        /* Nodes 14, 15: ffn_down, resid2 */
        matvec_policy(W->wdown, fm, fd, d, ff, nfmt[14], nacc[14]);
        if (perturb_node == 14) for (uint32_t i = 0; i < d; ++i) fd[i] += perturb_eps * ((i & 1u) ? 1.0f : -1.0f);
        float *yt = Y_out + (size_t)t * d;
        for (uint32_t i = 0; i < d; ++i) {
            double v = cast_val_fmt((double)h1t[i], nfmt[15]) + cast_val_fmt((double)fd[i], nfmt[15]);
            if (perturb_node == 15) v += (double)perturb_eps * ((i & 1u) ? 1.0 : -1.0);
            yt[i] = (float)cast_val_fmt(v, nfmt[15]);
        }
    }

    free(sc); free(fd); free(fm); free(fu); free(fg); free(n2); free(H1);
    free(O); free(A); free(V); free(K); free(C); free(Q); free(n1);
}

int bcir_g5_real_layer_bench(uint32_t d,
                             uint32_t heads,
                             uint32_t dc,
                             uint32_t ff,
                             uint32_t seq_len,
                             const float *input_x,
                             uint32_t seed,
                             const int node_fmt[G5_LAYER_NUM_NODES],
                             const int node_acc[G5_LAYER_NUM_NODES],
                             int measure_sens,
                             bcir_g5_real_layer_report_t *out,
                             float *out_act_norm1,
                             float *out_act_silu,
                             float *out_mla_k,
                             float *out_mla_v,
                             float *out_mla_q) {
    if (!input_x || !node_fmt || !node_acc || !out || d == 0 || heads == 0 || (d % heads) != 0) return -1;
    memset(out, 0, sizeof(*out));

    real_layer_w_t W;
    W.g1    = (float *)malloc(d * sizeof(float));
    W.g2    = (float *)malloc(d * sizeof(float));
    W.wq    = (float *)malloc((size_t)d * d * sizeof(float));
    W.wkv_d = (float *)malloc((size_t)dc * d * sizeof(float));
    W.wuk   = (float *)malloc((size_t)d * dc * sizeof(float));
    W.wuv   = (float *)malloc((size_t)d * dc * sizeof(float));
    W.wo    = (float *)malloc((size_t)d * d * sizeof(float));
    W.wgate = (float *)malloc((size_t)ff * d * sizeof(float));
    W.wup   = (float *)malloc((size_t)ff * d * sizeof(float));
    W.wdown = (float *)malloc((size_t)d * ff * sizeof(float));

    for (uint32_t i = 0; i < d; ++i) { W.g1[i] = 1.0f; W.g2[i] = 1.0f; }
    /* Realistic trained outlier channels on norm/projection scales */
    for (uint32_t i = 0; i < d; i += 64u) { W.g1[i] = 4.2f; W.g2[i] = 3.6f; }
    float sd = 1.0f / sqrtf((float)d);
    float sdc = 1.0f / sqrtf((float)dc);
    float sff = 1.0f / sqrtf((float)ff);
    fill_rand_normal(W.wq,    (size_t)d * d,  seed, 1u, sd);
    fill_rand_normal(W.wkv_d, (size_t)dc * d, seed, 2u, sd);
    fill_rand_normal(W.wuk,   (size_t)d * dc, seed, 3u, sdc);
    fill_rand_normal(W.wuv,   (size_t)d * dc, seed, 4u, sdc);
    fill_rand_normal(W.wo,    (size_t)d * d,  seed, 5u, sd * 0.7f);
    fill_rand_normal(W.wgate, (size_t)ff * d, seed, 6u, sd);
    fill_rand_normal(W.wup,   (size_t)ff * d, seed, 7u, sd);
    fill_rand_normal(W.wdown, (size_t)d * ff, seed, 8u, sff * 0.7f);

    double *Y_ref = (double *)calloc((size_t)seq_len * d, sizeof(double));
    float  *Y_pol = (float *)calloc((size_t)seq_len * d, sizeof(float));

    run_real_layer_f64_ref(&W, input_x, seq_len, d, heads, dc, ff, Y_ref);

    double t0 = now_ns();
    run_real_layer_policy(&W, input_x, seq_len, d, heads, dc, ff,
                          node_fmt, node_acc, -1, 0.0f,
                          Y_pol, out_act_norm1, out_act_silu, out_mla_k, out_mla_v, out_mla_q);
    double dt_ns = now_ns() - t0;

    double diff2 = 0.0, ref2 = 0.0, dot = 0.0, pol2 = 0.0, maxe = 0.0;
    size_t ntot = (size_t)seq_len * d;
    for (size_t i = 0; i < ntot; ++i) {
        double r = Y_ref[i], p = (double)Y_pol[i];
        double e = fabs(p - r);
        if (e > maxe) maxe = e;
        diff2 += (p - r) * (p - r);
        ref2 += r * r;
        pol2 += p * p;
        dot += p * r;
    }
    out->rel_l2_err = sqrt(diff2) / (sqrt(ref2) + 1e-18);
    out->max_abs_err = maxe;
    out->cosine_sim = dot / (sqrt(ref2 * pol2) + 1e-18);
    out->us_per_token = (dt_ns * 1e-3) / (double)seq_len;

    /* Compute exact weight & activation byte budget for this policy */
    double bpe[16];
    for (int i = 0; i < G5_LAYER_NUM_NODES; ++i) {
        bpe[i] = (node_fmt[i] == G5_FMT_FP64) ? 8.0 :
                 (node_fmt[i] == G5_FMT_FP32 ? 4.0 : 2.0);
    }
    double wbytes =
        (double)d * bpe[0] + (double)d * d * bpe[1] + (double)dc * d * bpe[2] +
        (double)d * dc * bpe[3] + (double)d * dc * bpe[4] + (double)d * d * bpe[8] +
        (double)d * bpe[10] + (double)ff * d * bpe[11] + (double)ff * d * bpe[12] +
        (double)d * ff * bpe[14];
    out->total_weight_mib = wbytes / (1024.0 * 1024.0);
    out->active_bytes_per_tok = wbytes + (double)d * (bpe[0] + bpe[1] + bpe[3] + bpe[4] + bpe[7] + bpe[8] + bpe[9] + bpe[10] + bpe[14] + bpe[15]) + (double)dc * bpe[2] + (double)ff * (bpe[11] + bpe[12] + bpe[13]);

    if (measure_sens) {
        /* Measure empirical output RMS sensitivity to a uniform perturbation eps=1e-3 at each node */
        int f32_fmt[G5_LAYER_NUM_NODES], f32_acc[G5_LAYER_NUM_NODES];
        for (int i = 0; i < G5_LAYER_NUM_NODES; ++i) { f32_fmt[i] = G5_FMT_FP32; f32_acc[i] = G5_ACC_FP64; }
        float *Y_base = (float *)calloc(ntot, sizeof(float));
        float *Y_pert = (float *)calloc(ntot, sizeof(float));
        run_real_layer_policy(&W, input_x, seq_len, d, heads, dc, ff,
                              f32_fmt, f32_acc, -1, 0.0f, Y_base, NULL, NULL, NULL, NULL, NULL);
        const float eps = 1e-3f;
        for (int node = 0; node < G5_LAYER_NUM_NODES; ++node) {
            run_real_layer_policy(&W, input_x, seq_len, d, heads, dc, ff,
                                  f32_fmt, f32_acc, node, eps, Y_pert, NULL, NULL, NULL, NULL, NULL);
            double d2 = 0.0;
            for (size_t i = 0; i < ntot; ++i) {
                double df = (double)Y_pert[i] - (double)Y_base[i];
                d2 += df * df;
            }
            out->node_sens[node] = sqrt(d2 / (double)ntot) / (double)eps;
        }
        free(Y_pert);
        free(Y_base);
    }

    free(Y_pol); free(Y_ref);
    free(W.wdown); free(W.wup); free(W.wgate); free(W.wo);
    free(W.wuv); free(W.wuk); free(W.wkv_d); free(W.wq); free(W.g2); free(W.g1);
    return 0;
}

/* ============================================================================
 * 6. Stage 2 N1: Stateful Error-Feedback Streaming Quantizer Benchmark
 * ============================================================================*/
static int cmp_double_asc(const void *pa, const void *pb) {
    double a = *(const double *)pa, b = *(const double *)pb;
    return (a < b) ? -1 : ((a > b) ? 1 : 0);
}

static double quant_stream_step(double x, double step, double clip, double aw_max,
                                int mode, double *resid, uint32_t rand_u32, uint64_t *clip_cnt) {
    double inp = x + ((mode == 2 || mode == 3) ? *resid : 0.0);
    double clamped = inp;
    if (clamped > clip) { clamped = clip; (*clip_cnt)++; }
    else if (clamped < -clip) { clamped = -clip; (*clip_cnt)++; }

    double q;
    if (mode == 1) { /* Philox_SR */
        double s = clamped / step;
        double lo = floor(s);
        double frac = s - lo;
        double u = (double)bcir_rng_unit_f32(rand_u32);
        q = ((u < frac) ? (lo + 1.0) : lo) * step;
    } else {
        q = nearbyint(clamped / step) * step;
    }
    if (q > clip) q = clip;
    if (q < -clip) q = -clip;

    if (mode == 2) {
        *resid = inp - q; /* Unclamped error feedback -> suffers windup under clipping! */
    } else if (mode == 3) {
        double nr = inp - q;
        if (nr > aw_max) nr = aw_max;
        if (nr < -aw_max) nr = -aw_max;
        *resid = nr;
    }
    return q;
}

int bcir_g5_streaming_feedback_bench(uint32_t n_steps,
                                     double quant_step,
                                     double clip_limit,
                                     double anti_windup_max,
                                     int mode,
                                     int workload,
                                     uint32_t seed,
                                     bcir_g5_streaming_report_t *out) {
    if (!out || n_steps < 100u || quant_step <= 0.0) return -1;
    memset(out, 0, sizeof(*out));

    double *stream_x = (double *)malloc(n_steps * sizeof(double));
    double *abs_errs = (double *)malloc(n_steps * sizeof(double));
    double *y_full   = (double *)malloc(n_steps * sizeof(double));
    uint32_t key[2] = {seed, seed ^ 0x517CC1B7u};

    for (uint32_t t = 0; t < n_steps; ++t) {
        double u = bcir_rng_unit_f64(bcir_rng_u32(key, 10u, 2u * t), bcir_rng_u32(key, 10u, 2u * t + 1u));
        if (workload == 0) {
            /* Sub-LSB positive drift: 0.27 * step + tiny zero-mean jitter */
            stream_x[t] = 0.27 * quant_step + 0.08 * quant_step * (u - 0.5);
        } else if (workload == 1) {
            /* Heavy-tailed Laplace bursty telemetry with small positive bias */
            double sgn = (u >= 0.5) ? 1.0 : -1.0;
            double v = fabs(2.0 * u - 1.0);
            if (v > 0.999999) v = 0.999999;
            double lap = -sgn * 0.18 * log(1.0 - v);
            stream_x[t] = 0.15 * quant_step + lap;
        } else if (workload == 2) {
            /* Clipping / saturation overload: 10x burst during [2000..2200), then quiet 0.25*step */
            if (t >= 2000u && t < 2200u) stream_x[t] = 10.0 * clip_limit;
            else stream_x[t] = 0.25 * quant_step * sin(0.01 * (double)t);
        } else {
            /* Continuous mixed telemetry stream for checkpoint restart replay test */
            stream_x[t] = 0.31 * quant_step + 0.45 * sin(0.005 * (double)t) + 0.15 * (u - 0.5);
        }
    }

    double resid = 0.0;
    double signed_sum = 0.0, sq_sum = 0.0, max_e = 0.0;
    uint64_t clips = 0;
    for (uint32_t t = 0; t < n_steps; ++t) {
        uint32_t r32 = bcir_rng_u32(key, 20u, (uint64_t)t);
        double q = quant_stream_step(stream_x[t], quant_step, clip_limit, anti_windup_max,
                                     mode, &resid, r32, &clips);
        y_full[t] = q;
        double e = q - stream_x[t];
        signed_sum += e;
        sq_sum += e * e;
        double ae = fabs(e);
        abs_errs[t] = ae;
        if (ae > max_e) max_e = ae;
    }

    /* Post-clip recovery measurement (workload 2): steps after t=2200 until |q - x| <= 2*step */
    uint64_t rec_steps = 0;
    if (workload == 2) {
        for (uint32_t t = 2200u; t < n_steps; ++t) {
            if (fabs(y_full[t] - stream_x[t]) <= 2.0 * quant_step) break;
            rec_steps++;
        }
    }

    /* Checkpoint split replay at t_split = 7320 (bit-exact with state vs drift if reset) */
    uint32_t t_split = (n_steps > 7320u) ? 7320u : (n_steps / 2u);
    double r_save = 0.0;
    uint64_t dummy_c = 0;
    for (uint32_t t = 0; t < t_split; ++t) {
        (void)quant_stream_step(stream_x[t], quant_step, clip_limit, anti_windup_max,
                                mode, &r_save, bcir_rng_u32(key, 20u, (uint64_t)t), &dummy_c);
    }
    double r_restored = r_save;
    double r_dropped = 0.0;
    uint64_t bit_diffs = 0;
    double drop_sum = 0.0, full_sum_tail = 0.0;
    for (uint32_t t = t_split; t < n_steps; ++t) {
        uint32_t r32 = bcir_rng_u32(key, 20u, (uint64_t)t);
        double q_re = quant_stream_step(stream_x[t], quant_step, clip_limit, anti_windup_max,
                                        mode, &r_restored, r32, &dummy_c);
        double q_dr = quant_stream_step(stream_x[t], quant_step, clip_limit, anti_windup_max,
                                        mode, &r_dropped, r32, &dummy_c);
        if (memcmp(&q_re, &y_full[t], sizeof(double)) != 0) bit_diffs++;
        drop_sum += q_dr;
        full_sum_tail += y_full[t];
    }

    qsort(abs_errs, n_steps, sizeof(double), cmp_double_asc);
    out->mean_signed_err = signed_sum / (double)n_steps;
    out->cum_integral_err = signed_sum;
    out->rmse = sqrt(sq_sum / (double)n_steps);
    out->p50_abs_err = abs_errs[(size_t)(0.50 * (double)(n_steps - 1u))];
    out->p99_abs_err = abs_errs[(size_t)(0.99 * (double)(n_steps - 1u))];
    out->p999_abs_err = abs_errs[(size_t)(0.999 * (double)(n_steps - 1u))];
    out->max_abs_err = max_e;
    out->clip_events = clips;
    out->post_clip_recovery_steps = rec_steps;
    out->replay_bit_diffs = bit_diffs;
    out->stateless_restart_drift = fabs(drop_sum - full_sum_tail);

    free(y_full); free(abs_errs); free(stream_x);
    return 0;
}

/* ============================================================================
 * 7. Stage 2 N2: Long-Horizon Scientific Stepping (ODE Verlet + 1D Heat PDE)
 * ============================================================================*/
static inline double step_round_state(double val, int solver_mode, const uint32_t key[2],
                                      uint64_t stream, uint64_t idx) {
    if (solver_mode == 0) return val;
    if (solver_mode == 1) return (double)(float)val;
    if (solver_mode == 2) return (double)f32_to_fp16_rne((float)val);
    if (solver_mode == 3) return (double)f32_to_fp16_sr((float)val, bcir_rng_u32(key, stream, idx));
    if (solver_mode == 4) return (double)f32_to_bf16_rne((float)val);
    if (solver_mode == 5) return (double)f32_to_bf16_sr((float)val, bcir_rng_u32(key, stream, idx));
    return (double)f32_to_bf16_rne((float)val);
}

int bcir_g5_ode_verlet_bench(uint32_t n_steps,
                             double dt,
                             double duffing_beta,
                             int solver_mode,
                             uint32_t seed,
                             bcir_g5_stepping_report_t *out) {
    if (!out || n_steps < 10u || dt <= 0.0) return -1;
    memset(out, 0, sizeof(*out));
    uint32_t key[2] = {seed, seed ^ 0xA5A51234u};

    /* Reference FP64 trajectory (Hamiltonian H = 0.5*v^2 + 0.5*q^2 + 0.25*beta*q^4) */
    double q_ref = 1.0, v_ref = 0.0;
    double H0 = 0.5 * v_ref * v_ref + 0.5 * q_ref * q_ref + 0.25 * duffing_beta * q_ref * q_ref * q_ref * q_ref;

    double q = 1.0, v = 0.0;
    double cq = 0.0, cv = 0.0; /* Kahan compensators for solver_mode==6 */
    double traj_sq = 0.0, ref_sq = 0.0, max_ed = 0.0;
    uint64_t stag_cnt = 0;

    double t0 = now_ns();
    for (uint32_t s = 0; s < n_steps; ++s) {
        /* FP64 reference step (symplectic Velocity Verlet) */
        double a_ref = -q_ref - duffing_beta * q_ref * q_ref * q_ref;
        double vh_ref = v_ref + 0.5 * dt * a_ref;
        q_ref += dt * vh_ref;
        double a_ref2 = -q_ref - duffing_beta * q_ref * q_ref * q_ref;
        v_ref = vh_ref + 0.5 * dt * a_ref2;

        /* Candidate precision step */
        double q_prev = q;
        double a1 = -q - duffing_beta * q * q * q;
        if (solver_mode == 6) {
            /* BF16 state + FP32 Kahan residual compensation */
            double dv1 = 0.5 * dt * a1 - cv;
            double v_new = (double)f32_to_bf16_rne((float)(v + dv1));
            cv = (v_new - v) - dv1;
            v = v_new;

            double dq = dt * v - cq;
            double q_new = (double)f32_to_bf16_rne((float)(q + dq));
            cq = (q_new - q) - dq;
            q = q_new;

            double a2 = -q - duffing_beta * q * q * q;
            double dv2 = 0.5 * dt * a2 - cv;
            v_new = (double)f32_to_bf16_rne((float)(v + dv2));
            cv = (v_new - v) - dv2;
            v = v_new;
        } else {
            double vh = step_round_state(v + 0.5 * dt * a1, solver_mode, key, 100u, (uint64_t)s * 3u);
            q = step_round_state(q + dt * vh, solver_mode, key, 100u, (uint64_t)s * 3u + 1u);
            double a2 = -q - duffing_beta * q * q * q;
            v = step_round_state(vh + 0.5 * dt * a2, solver_mode, key, 100u, (uint64_t)s * 3u + 2u);
        }
        if (q == q_prev) stag_cnt++;

        double dq_e = q - q_ref, dv_e = v - v_ref;
        traj_sq += dq_e * dq_e + dv_e * dv_e;
        ref_sq += q_ref * q_ref + v_ref * v_ref;
        double H = 0.5 * v * v + 0.5 * q * q + 0.25 * duffing_beta * q * q * q * q;
        double ed = fabs(H - H0);
        if (ed > max_ed) max_ed = ed;
    }
    double H_end = 0.5 * v * v + 0.5 * q * q + 0.25 * duffing_beta * q * q * q * q;
    out->wall_ms = (now_ns() - t0) * 1e-6;
    out->traj_l2_err = sqrt(traj_sq) / (sqrt(ref_sq) + 1e-18);
    out->final_pos_err = fabs(q - q_ref);
    out->max_energy_drift = max_ed;
    out->final_energy_drift = fabs(H_end - H0);
    out->stagnation_frac = (double)stag_cnt / (double)n_steps;
    return 0;
}

int bcir_g5_pde_heat_bench(uint32_t grid_m,
                           uint32_t n_steps,
                           double r_courant,
                           int solver_mode,
                           uint32_t seed,
                           bcir_g5_stepping_report_t *out) {
    if (!out || grid_m < 8u || n_steps < 10u || r_courant <= 0.0 || r_courant > 0.45) return -1;
    memset(out, 0, sizeof(*out));
    uint32_t key[2] = {seed, seed ^ 0x3C6EF372u};

    double *u_ref  = (double *)calloc(grid_m, sizeof(double));
    double *u_ref2 = (double *)calloc(grid_m, sizeof(double));
    double *u      = (double *)calloc(grid_m, sizeof(double));
    double *u2     = (double *)calloc(grid_m, sizeof(double));
    double *comp   = (double *)calloc(grid_m, sizeof(double));

    /* Periodic 1D Heat PDE: u(x,0) = 1.0 + 0.5*sin(2*pi*x) + 0.25*cos(4*pi*x)
     * Exact mass (mean) is strictly conserved at 1.0; modes decay exponentially! */
    double mass0 = 0.0;
    for (uint32_t i = 0; i < grid_m; ++i) {
        double x = (double)i / (double)grid_m;
        double v = 1.0 + 0.5 * sin(6.283185307179586 * x) + 0.25 * cos(12.566370614359172 * x);
        u_ref[i] = v;
        u[i] = step_round_state(v, solver_mode, key, 200u, (uint64_t)i);
        mass0 += v;
    }

    uint64_t stag_cells = 0;
    double t0 = now_ns();
    for (uint32_t s = 0; s < n_steps; ++s) {
        for (uint32_t i = 0; i < grid_m; ++i) {
            uint32_t im = (i == 0) ? (grid_m - 1u) : (i - 1u);
            uint32_t ip = (i + 1u == grid_m) ? 0u : (i + 1u);
            u_ref2[i] = u_ref[i] + r_courant * (u_ref[im] - 2.0 * u_ref[i] + u_ref[ip]);

            double du = r_courant * (u[im] - 2.0 * u[i] + u[ip]);
            if (solver_mode == 6) {
                double y = du - comp[i];
                double un = (double)f32_to_bf16_rne((float)(u[i] + y));
                comp[i] = (un - u[i]) - y;
                u2[i] = un;
            } else {
                u2[i] = step_round_state(u[i] + du, solver_mode, key, 201u + (uint64_t)s, (uint64_t)i);
            }
            if (u2[i] == u[i]) stag_cells++;
        }
        double *tr = u_ref; u_ref = u_ref2; u_ref2 = tr;
        double *tu = u; u = u2; u2 = tu;
    }
    out->wall_ms = (now_ns() - t0) * 1e-6;

    double e2 = 0.0, r2 = 0.0, max_e = 0.0, mass_end = 0.0;
    for (uint32_t i = 0; i < grid_m; ++i) {
        double d = u[i] - u_ref[i];
        e2 += d * d;
        r2 += u_ref[i] * u_ref[i];
        if (fabs(d) > max_e) max_e = fabs(d);
        mass_end += u[i];
    }
    out->traj_l2_err = sqrt(e2) / (sqrt(r2) + 1e-18);
    out->final_pos_err = max_e;
    out->mass_drift = fabs(mass_end - mass0) / (double)grid_m;
    out->stagnation_frac = (double)stag_cells / ((double)n_steps * (double)grid_m);

    free(comp); free(u2); free(u); free(u_ref2); free(u_ref);
    return 0;
}

/* ============================================================================
 * 8. Stage 2 N3: Shared-Exponent Outlier Handling (Plain vs Channel-Split vs FWHT)
 * ============================================================================*/
static void compute_attn_out(const float *q, const float *K, const float *V,
                             uint32_t T, uint32_t d, uint32_t H, double *out_y) {
    uint32_t dh = d / H;
    double ssm = 0.35 * log((double)(T >= 2u ? T : 2u));
    double inv_sq = 1.0 / sqrt((double)dh);
    double *sc = (double *)malloc(T * sizeof(double));
    for (uint32_t h = 0; h < H; ++h) {
        double mx = -1e300;
        for (uint32_t t = 0; t < T; ++t) {
            double dot = 0.0;
            for (uint32_t c = 0; c < dh; ++c) {
                dot += ((double)q[h * dh + c] * ssm) * (double)K[(size_t)t * d + h * dh + c];
            }
            sc[t] = dot * inv_sq;
            if (sc[t] > mx) mx = sc[t];
        }
        double sum = 0.0;
        for (uint32_t t = 0; t < T; ++t) { sc[t] = exp(sc[t] - mx); sum += sc[t]; }
        for (uint32_t c = 0; c < dh; ++c) {
            double acc = 0.0;
            for (uint32_t t = 0; t < T; ++t) acc += (sc[t] / sum) * (double)V[(size_t)t * d + h * dh + c];
            out_y[h * dh + c] = acc;
        }
    }
    free(sc);
}

static void apply_fwht_rows(float *buf, uint32_t rows, uint32_t cols, uint32_t blk) {
    for (uint32_t r = 0; r < rows; ++r) {
        float *row = buf + (size_t)r * cols;
        for (uint32_t c = 0; c + blk <= cols; c += blk) {
            (void)bcir_arch_fwht_f32(row + c, blk);
        }
    }
}

static double mx_base_bpw(int mx_fmt) {
    if (mx_fmt == G5_FMT_MXFP8_E4M3 || mx_fmt == G5_FMT_MXINT8) return 8.25;
    if (mx_fmt == G5_FMT_MXFP6_E2M3) return 6.25;
    return 4.25; /* MXFP4_E2M1 */
}

int bcir_g5_outlier_shared_exp_bench(const float *tensor_k,
                                     const float *tensor_v,
                                     const float *query_q,
                                     uint32_t seq_len,
                                     uint32_t d,
                                     uint32_t heads,
                                     int mx_fmt,
                                     int strategy,
                                     int is_kv_attn,
                                     bcir_g5_outlier_report_t *out) {
    if (!tensor_k || !out || seq_len == 0 || d == 0 || (d % 64u) != 0) return -1;
    memset(out, 0, sizeof(*out));
    size_t n = (size_t)seq_len * d;
    float *k_hat = (float *)malloc(n * sizeof(float));
    float *v_hat = is_kv_attn ? (float *)malloc(n * sizeof(float)) : NULL;
    float *tmp_k = (float *)malloc(n * sizeof(float));
    float *tmp_v = is_kv_attn ? (float *)malloc(n * sizeof(float)) : NULL;
    uint8_t *is_out = (uint8_t *)calloc(d, 1);

    uint32_t n_outlier_ch = 0;
    if (strategy == 1) n_outlier_ch = d / 64u;       /* 1.5625% */
    else if (strategy == 2) n_outlier_ch = d / 32u;  /* 3.1250% */

    double t0 = now_ns();
    if (strategy == 0) {
        /* Plain OCP MX block-32 */
        mx_quant_block32(tensor_k, k_hat, n, mx_fmt);
        if (is_kv_attn) mx_quant_block32(tensor_v, v_hat, n, mx_fmt);
    } else if (strategy == 1 || strategy == 2) {
        /* Outlier-channel splitting: detect top-k max-abs channels, store those in FP16,
         * pack remaining (d - k) channels contiguously into block-32 MX! */
        double *ch_max = (double *)calloc(d, sizeof(double));
        for (uint32_t t = 0; t < seq_len; ++t) {
            const float *rk = tensor_k + (size_t)t * d;
            for (uint32_t c = 0; c < d; ++c) {
                double a = fabs((double)rk[c]);
                if (a > ch_max[c]) ch_max[c] = a;
            }
        }
        for (uint32_t k = 0; k < n_outlier_ch; ++k) {
            uint32_t best = 0; double bv = -1.0;
            for (uint32_t c = 0; c < d; ++c) {
                if (!is_out[c] && ch_max[c] > bv) { bv = ch_max[c]; best = c; }
            }
            is_out[best] = 1u;
        }
        free(ch_max);

        uint32_t rem_d = d - n_outlier_ch;
        float *body_in  = (float *)malloc((size_t)seq_len * rem_d * sizeof(float));
        float *body_out = (float *)malloc((size_t)seq_len * rem_d * sizeof(float));
        for (uint32_t t = 0; t < seq_len; ++t) {
            const float *rk = tensor_k + (size_t)t * d;
            float *bi = body_in + (size_t)t * rem_d;
            uint32_t p = 0;
            for (uint32_t c = 0; c < d; ++c) if (!is_out[c]) bi[p++] = rk[c];
        }
        mx_quant_block32(body_in, body_out, (size_t)seq_len * rem_d, mx_fmt);
        for (uint32_t t = 0; t < seq_len; ++t) {
            const float *rk = tensor_k + (size_t)t * d;
            const float *bo = body_out + (size_t)t * rem_d;
            float *ok = k_hat + (size_t)t * d;
            uint32_t p = 0;
            for (uint32_t c = 0; c < d; ++c) {
                ok[c] = is_out[c] ? f32_to_fp16_rne(rk[c]) : bo[p++];
            }
        }
        if (is_kv_attn) {
            uint8_t *is_out_v = (uint8_t *)calloc(d, 1);
            double *ch_max_v = (double *)calloc(d, sizeof(double));
            for (uint32_t t = 0; t < seq_len; ++t) {
                const float *rv = tensor_v + (size_t)t * d;
                for (uint32_t c = 0; c < d; ++c) {
                    double a = fabs((double)rv[c]);
                    if (a > ch_max_v[c]) ch_max_v[c] = a;
                }
            }
            for (uint32_t k = 0; k < n_outlier_ch; ++k) {
                uint32_t best = 0; double bv = -1.0;
                for (uint32_t c = 0; c < d; ++c) {
                    if (!is_out_v[c] && ch_max_v[c] > bv) { bv = ch_max_v[c]; best = c; }
                }
                is_out_v[best] = 1u;
            }
            free(ch_max_v);
            for (uint32_t t = 0; t < seq_len; ++t) {
                const float *rv = tensor_v + (size_t)t * d;
                float *bi = body_in + (size_t)t * rem_d;
                uint32_t p = 0;
                for (uint32_t c = 0; c < d; ++c) if (!is_out_v[c]) bi[p++] = rv[c];
            }
            mx_quant_block32(body_in, body_out, (size_t)seq_len * rem_d, mx_fmt);
            for (uint32_t t = 0; t < seq_len; ++t) {
                const float *rv = tensor_v + (size_t)t * d;
                const float *bo = body_out + (size_t)t * rem_d;
                float *ov = v_hat + (size_t)t * d;
                uint32_t p = 0;
                for (uint32_t c = 0; c < d; ++c) {
                    ov[c] = is_out_v[c] ? f32_to_fp16_rne(rv[c]) : bo[p++];
                }
            }
            free(is_out_v);
        }
        free(body_out); free(body_in);
    } else {
        /* Hadamard FWHT Rotation (64-wide orthogonal blocks, zero extra metadata bytes!) */
        memcpy(tmp_k, tensor_k, n * sizeof(float));
        apply_fwht_rows(tmp_k, seq_len, d, 64u);
        mx_quant_block32(tmp_k, k_hat, n, mx_fmt);
        apply_fwht_rows(k_hat, seq_len, d, 64u);
        if (is_kv_attn) {
            memcpy(tmp_v, tensor_v, n * sizeof(float));
            apply_fwht_rows(tmp_v, seq_len, d, 64u);
            mx_quant_block32(tmp_v, v_hat, n, mx_fmt);
            apply_fwht_rows(v_hat, seq_len, d, 64u);
        }
    }
    double enc_dec_ns = now_ns() - t0;

    /* Tensor fidelity */
    double d2 = 0.0, r2 = 0.0, maxe = 0.0;
    for (size_t i = 0; i < n; ++i) {
        double e = fabs((double)k_hat[i] - (double)tensor_k[i]);
        if (e > maxe) maxe = e;
        d2 += e * e;
        r2 += (double)tensor_k[i] * (double)tensor_k[i];
    }
    out->rel_l2_err = sqrt(d2) / (sqrt(r2) + 1e-18);
    out->max_abs_err = maxe;
    out->sqnr_db = 10.0 * log10((r2 + 1e-18) / (d2 + 1e-18));

    double attn_ns = 0.0;
    if (is_kv_attn && query_q && tensor_v) {
        double *y_ref = (double *)calloc(d, sizeof(double));
        double *y_hat = (double *)calloc(d, sizeof(double));
        compute_attn_out(query_q, tensor_k, tensor_v, seq_len, d, heads, y_ref);
        double ta0 = now_ns();
        compute_attn_out(query_q, k_hat, v_hat, seq_len, d, heads, y_hat);
        attn_ns = now_ns() - ta0;
        double ad2 = 0.0, ar2 = 0.0;
        for (uint32_t i = 0; i < d; ++i) {
            double e = y_hat[i] - y_ref[i];
            ad2 += e * e; ar2 += y_ref[i] * y_ref[i];
        }
        out->attn_out_rel_l2 = sqrt(ad2) / (sqrt(ar2) + 1e-18);
        free(y_hat); free(y_ref);
    }

    /* Exact physical bytes accounting (including FP16 outlier channels + 2B index table!) */
    double bpw = mx_base_bpw(mx_fmt);
    double n_tensors = is_kv_attn ? 2.0 : 1.0;
    double bytes;
    if (strategy == 1 || strategy == 2) {
        double rem_d = (double)(d - n_outlier_ch);
        double body_bytes = (double)seq_len * rem_d * (bpw / 8.0);
        double out_bytes  = (double)seq_len * (double)n_outlier_ch * 2.0; /* FP16 */
        double idx_bytes  = (double)n_outlier_ch * 2.0; /* uint16 channel indices */
        bytes = n_tensors * (body_bytes + out_bytes + idx_bytes);
    } else {
        bytes = n_tensors * (double)n * (bpw / 8.0);
    }
    out->total_bytes = bytes;
    out->eff_bpw = (bytes * 8.0) / (n_tensors * (double)n);
    out->encode_decode_us = enc_dec_ns * 1e-3;
    out->total_pipeline_us = (enc_dec_ns + attn_ns) * 1e-3;

    free(is_out); free(tmp_v); free(tmp_k); free(v_hat); free(k_hat);
    return 0;
}

/* ============================================================================
 * 9. Stage 2 N4A: Native Fixed-Width Signed Integer Interval Fault Injection
 * ============================================================================*/
int bcir_g5_fixed_interval_fault_bench(uint32_t count,
                                       uint32_t seed,
                                       bcir_g5_fixed_fault_report_t *out) {
    if (!out || count == 0) return -1;
    memset(out, 0, sizeof(*out));
    uint32_t key[2] = {seed, seed ^ 0x13579BDFu};

    int64_t exact = 0;
    int16_t i16_wrap = 0;
    int16_t i16_sat = 0;
    int32_t i32_acc = 0;
    int64_t q8_naive = 0, q8_comp = 0, q8_resid = 0;

    for (uint32_t i = 0; i < count; ++i) {
        int32_t a = (int32_t)(bcir_rng_u32(key, 300u, 2u * i) % 100u) + 27; /* [27, 126] */
        int32_t b = (int32_t)(bcir_rng_u32(key, 300u, 2u * i + 1u) % 100u) + 27;
        int32_t prod = a * b; /* positive -> guarantees wraparound in int16 when count >= 16 */
        exact += (int64_t)prod;
        /* Deliberate int16 wraparound fault (performed via uint16 to avoid C signed-overflow UB!) */
        i16_wrap = (int16_t)((uint16_t)i16_wrap + (uint16_t)prod);
        int64_t sat_tmp = (int64_t)i16_sat + (int64_t)prod;
        if (sat_tmp > 32767) sat_tmp = 32767;
        if (sat_tmp < -32768) sat_tmp = -32768;
        i16_sat = (int16_t)sat_tmp;
        i32_acc += prod;

        /* Q8 shift truncation drift vs residual-carry compensated Q8 reduction */
        q8_naive += (int64_t)(prod >> 8);
        int64_t full = (int64_t)prod + q8_resid;
        q8_comp += full >> 8;
        q8_resid = full & 255;
    }

    out->exact_sum = exact;
    out->i16_wrap_sum = (int64_t)i16_wrap;
    out->i16_sat_sum = (int64_t)i16_sat;
    out->i32_exact_sum = (int64_t)i32_acc;
    out->q8_naive_shift_sum = q8_naive;
    out->q8_comp_shift_sum = q8_comp;
    out->q8_exact_shift_sum = exact >> 8;
    out->wrap_fault_detected = (out->i16_wrap_sum != exact) ? 1 : 0;
    out->sat_fault_detected = (out->i16_sat_sum != exact) ? 1 : 0;
    out->shift_drift_ulp = (int)(out->q8_exact_shift_sum - out->q8_naive_shift_sum);
    /* Dependency overestimation witness: X in [-127, 127], naive interval(X - X) = [-254, 254] (width 508), true = 0! */
    out->dep_interval_width = 508;
    out->dep_true_range = 0;
    return 0;
}

/* ============================================================================
 * 10. Stage 2 N4C: Bit-Exact Posit(32,es=2)+Quire vs IEEE-FP32 Kulisch Bench
 * ============================================================================*/
int bcir_g5_posit_quire_vs_kulisch_bench(const float *a,
                                         const float *b,
                                         uint32_t n,
                                         double exact_ref,
                                         int reps,
                                         bcir_g5_quire_report_t *out) {
    if (!a || !b || !out || n == 0 || reps < 1) return -1;
    memset(out, 0, sizeof(*out));

    posit32_t *pa = (posit32_t *)malloc(n * sizeof(posit32_t));
    posit32_t *pb = (posit32_t *)malloc(n * sizeof(posit32_t));
    for (uint32_t i = 0; i < n; ++i) {
        pa[i] = posit32_from_f64((double)a[i]);
        pb[i] = posit32_from_f64((double)b[i]);
    }

    volatile double guard = 0.0;

    /* 1. FP32 Naive */
    double t0 = now_ns();
    float s_f32 = 0.0f;
    for (int r = 0; r < reps; ++r) {
        s_f32 = 0.0f;
        for (uint32_t i = 0; i < n; ++i) s_f32 += a[i] * b[i];
        guard += (double)s_f32;
    }
    double ns_f32 = (now_ns() - t0) / ((double)reps * (double)n);

    /* 2. FP32 Neumaier */
    t0 = now_ns();
    float s_neu = 0.0f;
    for (int r = 0; r < reps; ++r) {
        float s = 0.0f, c = 0.0f;
        for (uint32_t i = 0; i < n; ++i) {
            float p = a[i] * b[i];
            float t = s + p;
            if (fabsf(s) >= fabsf(p)) c += (s - t) + p;
            else c += (p - t) + s;
            s = t;
        }
        s_neu = s + c;
        guard += (double)s_neu;
    }
    double ns_neu = (now_ns() - t0) / ((double)reps * (double)n);

    /* 3. FP64 */
    t0 = now_ns();
    double s_f64 = 0.0;
    for (int r = 0; r < reps; ++r) {
        s_f64 = 0.0;
        for (uint32_t i = 0; i < n; ++i) s_f64 += (double)a[i] * (double)b[i];
        guard += s_f64;
    }
    double ns_f64 = (now_ns() - t0) / ((double)reps * (double)n);

    /* 4. IEEE-FP32 Kulisch Exact Superaccumulator */
    t0 = now_ns();
    double s_kul = 0.0;
    for (int r = 0; r < reps; ++r) {
        kulisch_acc_t ka;
        kulisch_zero(&ka);
        for (uint32_t i = 0; i < n; ++i) kulisch_fma_f32(&ka, a[i], b[i]);
        s_kul = kulisch_to_f64(&ka);
        guard += s_kul;
    }
    double ns_kul = (now_ns() - t0) / ((double)reps * (double)n);

    /* 5. Posit32 Naive (no Quire) */
    double s_p32_naive = 0.0;
    {
        posit32_t acc = 0u;
        for (uint32_t i = 0; i < n; ++i) {
            double prod = posit32_to_f64(pa[i]) * posit32_to_f64(pb[i]);
            acc = posit32_from_f64(posit32_to_f64(acc) + posit32_to_f64(posit32_from_f64(prod)));
        }
        s_p32_naive = posit32_to_f64(acc);
    }

    /* 6. Posit(32, es=2) + 512-bit Exact Quire */
    t0 = now_ns();
    double s_pq = 0.0;
    for (int r = 0; r < reps; ++r) {
        quire32_t q;
        quire32_zero(&q);
        for (uint32_t i = 0; i < n; ++i) quire32_fma(&q, pa[i], pb[i]);
        s_pq = posit32_to_f64(posit32_from_f64(quire32_to_f64(&q)));
        guard += s_pq;
    }
    double ns_pq = (now_ns() - t0) / ((double)reps * (double)n);
    (void)guard;

    double denom = fabs(exact_ref) > 1e-30 ? fabs(exact_ref) : 1.0;
    out->exact_ref = exact_ref;
    out->f32_naive = (double)s_f32;
    out->f32_neumaier = (double)s_neu;
    out->f64_val = s_f64;
    out->kulisch_val = s_kul;
    out->posit32_naive_val = s_p32_naive;
    out->posit32_quire_val = s_pq;
    out->rel_err_f32_naive = fabs((double)s_f32 - exact_ref) / denom;
    out->rel_err_f32_neumaier = fabs((double)s_neu - exact_ref) / denom;
    out->rel_err_f64 = fabs(s_f64 - exact_ref) / denom;
    out->rel_err_kulisch = fabs(s_kul - exact_ref) / denom;
    out->rel_err_posit32_naive = fabs(s_p32_naive - exact_ref) / denom;
    out->rel_err_posit32_quire = fabs(s_pq - exact_ref) / denom;
    out->ns_per_elem_f32 = ns_f32;
    out->ns_per_elem_neumaier = ns_neu;
    out->ns_per_elem_f64 = ns_f64;
    out->ns_per_elem_kulisch = ns_kul;
    out->ns_per_elem_posit_quire = ns_pq;

    free(pb); free(pa);
    return 0;
}

/* ============================================================================
 * 11. Stage 2 N4D: Tile-Level AEDACI Fallback Crossover (AVX2 FP32 vs FP64)
 * ============================================================================*/
static inline float dot_f32_avx2(const float *a, const float *b, uint32_t n) {
    __m256 vs = _mm256_setzero_ps();
    for (uint32_t i = 0; i < n; i += 8u) {
        vs = _mm256_fmadd_ps(_mm256_loadu_ps(a + i), _mm256_loadu_ps(b + i), vs);
    }
    float tmp[8];
    _mm256_storeu_ps(tmp, vs);
    return (tmp[0] + tmp[1]) + (tmp[2] + tmp[3]) + (tmp[4] + tmp[5]) + (tmp[6] + tmp[7]);
}

static inline float dot_f32_avx2_with_abs(const float *a, const float *b, uint32_t n, float *out_abs) {
    __m256 vs = _mm256_setzero_ps();
    __m256 va = _mm256_setzero_ps();
    __m256 signmask = _mm256_set1_ps(-0.0f);
    for (uint32_t i = 0; i < n; i += 8u) {
        __m256 p = _mm256_mul_ps(_mm256_loadu_ps(a + i), _mm256_loadu_ps(b + i));
        vs = _mm256_add_ps(vs, p);
        va = _mm256_add_ps(va, _mm256_andnot_ps(signmask, p));
    }
    float ts[8], ta[8];
    _mm256_storeu_ps(ts, vs);
    _mm256_storeu_ps(ta, va);
    *out_abs = (ta[0] + ta[1]) + (ta[2] + ta[3]) + (ta[4] + ta[5]) + (ta[6] + ta[7]);
    return (ts[0] + ts[1]) + (ts[2] + ts[3]) + (ts[4] + ts[5]) + (ts[6] + ts[7]);
}

static inline double dot_f64_avx2(const float *a, const float *b, uint32_t n) {
    __m256d vs = _mm256_setzero_pd();
    for (uint32_t i = 0; i < n; i += 4u) {
        __m256d da = _mm256_cvtps_pd(_mm_loadu_ps(a + i));
        __m256d db = _mm256_cvtps_pd(_mm_loadu_ps(b + i));
        vs = _mm256_fmadd_pd(da, db, vs);
    }
    double tmp[4];
    _mm256_storeu_pd(tmp, vs);
    return (tmp[0] + tmp[1]) + (tmp[2] + tmp[3]);
}

int bcir_g5_tile_fallback_bench(uint32_t tile_size,
                                uint32_t n_tiles,
                                uint32_t dot_len,
                                double ill_frac,
                                double kappa_thresh,
                                uint32_t seed,
                                bcir_g5_tile_fallback_report_t *out) {
    if (!out || tile_size == 0 || n_tiles == 0 || (dot_len % 8u) != 0 || dot_len < 24u) return -1;
    memset(out, 0, sizeof(*out));

    uint64_t total_dots = (uint64_t)n_tiles * (uint64_t)tile_size;
    float *A = (float *)malloc(total_dots * dot_len * sizeof(float));
    float *B = (float *)malloc(total_dots * dot_len * sizeof(float));
    double *ref = (double *)malloc(total_dots * sizeof(double));
    double *res_f32 = (double *)malloc(total_dots * sizeof(double));
    double *res_f64 = (double *)malloc(total_dots * sizeof(double));
    double *res_tile = (double *)malloc(total_dots * sizeof(double));
    uint8_t *tile_ill = (uint8_t *)calloc(n_tiles, 1);
    uint32_t key[2] = {seed, seed ^ 0xCAFEBABEu};

    /* Exact deterministic ill-tile count so every ill_frac > 0 escalates the declared fraction */
    uint32_t n_ill_tiles = 0u;
    if (ill_frac >= 1.0) {
        n_ill_tiles = n_tiles;
    } else if (ill_frac > 0.0) {
        long long cnt = llround(ill_frac * (double)n_tiles);
        if (cnt < 1) cnt = 1;
        if (cnt > (long long)n_tiles) cnt = (long long)n_tiles;
        n_ill_tiles = (uint32_t)cnt;
    }
    uint32_t *perm = (uint32_t *)malloc(n_tiles * sizeof(uint32_t));
    for (uint32_t t = 0; t < n_tiles; ++t) perm[t] = t;
    for (uint32_t t = n_tiles; t > 1u; --t) {
        uint32_t j = bcir_rng_u32(key, 400u, t) % t;
        uint32_t tmp = perm[t - 1u];
        perm[t - 1u] = perm[j];
        perm[j] = tmp;
    }
    for (uint32_t k = 0; k < n_ill_tiles; ++k) tile_ill[perm[k]] = 1u;
    free(perm);

    uint32_t n_chunks = dot_len / 8u;
    uint32_t half_big = (n_chunks - 1u) / 2u; /* >= 1 since dot_len >= 24; 7 chunks for dot_len=128 */
    uint32_t pos_end = half_big * 8u;
    uint32_t sig_end = pos_end + 8u;
    uint32_t neg_end = sig_end + half_big * 8u;

    for (uint32_t t = 0; t < n_tiles; ++t) {
        int is_ill = (int)tile_ill[t];
        for (uint32_t j = 0; j < tile_size; ++j) {
            uint64_t d_idx = (uint64_t)t * tile_size + j;
            float *ai = A + d_idx * dot_len;
            float *bi = B + d_idx * dot_len;
            if (is_ill && (j == 0 || tile_size == 1u || (j % 4u == 0u))) {
                /* Truly ill-conditioned balanced dot (kappa ~ 1.5e9 for dot_len=128):
                 * exact +2^24 / -2^24 pairs flanking a 1.25 signal so AVX2 FP32 loses 100%
                 * of the signal while FP64 recovers exact 1.25. */
                for (uint32_t c = 0; c < dot_len; ++c) {
                    if (c < pos_end) {
                        ai[c] = 4096.0f; bi[c] = 4096.0f;
                    } else if (c < sig_end) {
                        ai[c] = 0.5f; bi[c] = 0.3125f; /* 8 * 0.15625 = 1.25 exact */
                    } else if (c < neg_end) {
                        ai[c] = -4096.0f; bi[c] = 4096.0f;
                    } else {
                        ai[c] = 0.0f; bi[c] = 0.0f;
                    }
                }
            } else {
                /* Well-conditioned positive-biased dot (kappa ~ 2) */
                for (uint32_t c = 0; c < dot_len; ++c) {
                    float r1 = bcir_rng_unit_f32(bcir_rng_u32(key, 401u, d_idx * dot_len + c));
                    ai[c] = 0.5f + r1;
                    bi[c] = 0.5f + (1.0f - 0.5f * r1);
                }
            }
            ref[d_idx] = dot_f64_avx2(ai, bi, dot_len);
        }
    }
    free(tile_ill);

    const int reps = (total_dots < 4096u) ? 40 : 12;
    volatile double guard = 0.0;

    /* 1. Always FP32 AVX2 */
    double t0 = now_ns();
    for (int r = 0; r < reps; ++r) {
        for (uint64_t i = 0; i < total_dots; ++i) {
            res_f32[i] = (double)dot_f32_avx2(A + i * dot_len, B + i * dot_len, dot_len);
        }
        guard += res_f32[0];
    }
    double ns_f32 = (now_ns() - t0) / ((double)reps * (double)total_dots);

    /* 2. Always FP64 AVX2 */
    t0 = now_ns();
    for (int r = 0; r < reps; ++r) {
        for (uint64_t i = 0; i < total_dots; ++i) {
            res_f64[i] = dot_f64_avx2(A + i * dot_len, B + i * dot_len, dot_len);
        }
        guard += res_f64[0];
    }
    double ns_f64 = (now_ns() - t0) / ((double)reps * (double)total_dots);

    /* 3. Per-Dot Scalar Branched AEDACI */
    t0 = now_ns();
    for (int r = 0; r < reps; ++r) {
        for (uint64_t i = 0; i < total_dots; ++i) {
            float sa = 0.0f;
            float s = dot_f32_avx2_with_abs(A + i * dot_len, B + i * dot_len, dot_len, &sa);
            if ((double)sa > kappa_thresh * (fabs((double)s) + 1e-12)) {
                guard += dot_f64_avx2(A + i * dot_len, B + i * dot_len, dot_len);
            } else {
                guard += (double)s;
            }
        }
    }
    double ns_scalar = (now_ns() - t0) / ((double)reps * (double)total_dots);

    /* 4. Tile-Amortized AEDACI: vector FP32 pass + branchless tile max-kappa reduction -> 1 branch per tile! */
    uint64_t esc_tiles = 0;
    t0 = now_ns();
    for (int r = 0; r < reps; ++r) {
        esc_tiles = 0;
        for (uint32_t t = 0; t < n_tiles; ++t) {
            uint64_t base = (uint64_t)t * tile_size;
            /* Fast tile probe: track worst condition ratio across the tile without inner branch */
            double worst_k = 0.0;
            for (uint32_t j = 0; j < tile_size; ++j) {
                uint64_t idx = base + j;
                float sa = 0.0f;
                float s = dot_f32_avx2_with_abs(A + idx * dot_len, B + idx * dot_len, dot_len, &sa);
                res_tile[idx] = (double)s;
                double k = (double)sa / (fabs((double)s) + 1e-12);
                if (k > worst_k) worst_k = k;
            }
            if (worst_k > kappa_thresh) {
                esc_tiles++;
                for (uint32_t j = 0; j < tile_size; ++j) {
                    uint64_t idx = base + j;
                    res_tile[idx] = dot_f64_avx2(A + idx * dot_len, B + idx * dot_len, dot_len);
                }
            }
        }
        guard += res_tile[0];
    }
    double ns_tile = (now_ns() - t0) / ((double)reps * (double)total_dots);
    (void)guard;

    double me32 = 0.0, me64 = 0.0, met = 0.0;
    for (uint64_t i = 0; i < total_dots; ++i) {
        double dn = fabs(ref[i]) > 1e-12 ? fabs(ref[i]) : 1.0;
        double e32 = fabs(res_f32[i] - ref[i]) / dn;
        double e64 = fabs(res_f64[i] - ref[i]) / dn;
        double et  = fabs(res_tile[i] - ref[i]) / dn;
        if (e32 > me32) me32 = e32;
        if (e64 > me64) me64 = e64;
        if (et  > met)  met  = et;
    }

    out->tile_size = tile_size;
    out->ill_frac = ill_frac;
    out->n_tiles = n_tiles;
    out->n_escalated_tiles = esc_tiles;
    out->max_err_f32 = me32;
    out->max_err_f64 = me64;
    out->max_err_tile_aedaci = met;
    out->ns_per_dot_f32 = ns_f32;
    out->ns_per_dot_f64 = ns_f64;
    out->ns_per_dot_scalar_aedaci = ns_scalar;
    out->ns_per_dot_tile_aedaci = ns_tile;
    out->speedup_tile_vs_f64 = ns_f64 / (ns_tile + 1e-12);

    free(res_tile); free(res_f64); free(res_f32); free(ref); free(B); free(A);
    return 0;
}
