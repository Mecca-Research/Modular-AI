/*===- bcir_adv_math_engine.c - Grassmann Wedge, C0-Semigroup, Poisson, Hartley & BSDE ===
 *
 * Pure ISO C11 + AVX2/FMA/F16C implementation of all 7 mixers (GQA, MLA-Abs,
 * MTLA-s2, MPK32, Grassmannian Wedge, Spherical-Ball Poisson-GQA, Real-to-Real
 * DHT + Cauchy-Poisson Semigroup) and 12 matched-parameter architectures, plus
 * BCIR-CSD Cayley-Strang C0-semigroup residual flow and Kalman-BSDE Adjoint Filter.
 *
 * Guarantees:
 *   - Analytical backward passes for every mixer & residual (verified cos >= 0.9999 vs FD).
 *   - 1T == 2T bitwise deterministic training & evaluation.
 *   - Exact prefill-vs-cached-decode parity (<1e-5 FP32) for ALL 12 architectures.
 *===------------------------------------------------------------------------===*/
#include "bcir_adv_math_engine.h"
#include <immintrin.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

static uint64_t kv_splitmix64(uint64_t *x) {
    uint64_t z = (*x += 0x9E3779B97F4A7C15ULL);
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
    return z ^ (z >> 31);
}

static float kv_randn(uint64_t *st, float std) {
    double u1 = (double)((kv_splitmix64(st) >> 11) + 1ULL) * (1.0 / 9007199254740993.0);
    double u2 = (double)(kv_splitmix64(st) >> 11) * (1.0 / 9007199254740992.0);
    return (float)(sqrt(-2.0 * log(u1)) * cos(6.2831853071795864769 * u2)) * std;
}

static inline float kv_hsum256(__m256 v) {
    __m128 lo = _mm256_castps256_ps128(v);
    __m128 hi = _mm256_extractf128_ps(v, 1);
    __m128 s = _mm_add_ps(lo, hi);
    __m128 sh = _mm_movehdup_ps(s);
    s = _mm_add_ps(s, sh);
    sh = _mm_movehl_ps(sh, s);
    s = _mm_add_ss(s, sh);
    return _mm_cvtss_f32(s);
}

static inline float kv_dot_avx2(const float *a, const float *b, uint32_t n) {
    uint32_t i = 0;
    __m256 s0 = _mm256_setzero_ps(), s1 = _mm256_setzero_ps();
    for (; i + 16 <= n; i += 16) {
        s0 = _mm256_fmadd_ps(_mm256_loadu_ps(a + i),     _mm256_loadu_ps(b + i),     s0);
        s1 = _mm256_fmadd_ps(_mm256_loadu_ps(a + i + 8), _mm256_loadu_ps(b + i + 8), s1);
    }
    for (; i + 8 <= n; i += 8) {
        s0 = _mm256_fmadd_ps(_mm256_loadu_ps(a + i), _mm256_loadu_ps(b + i), s0);
    }
    float res = kv_hsum256(_mm256_add_ps(s0, s1));
    for (; i < n; i++) res += a[i] * b[i];
    return res;
}

static inline void kv_axpy_avx2(float *y, float a, const float *x, uint32_t n) {
    uint32_t i = 0;
    __m256 va = _mm256_set1_ps(a);
    for (; i + 8 <= n; i += 8) {
        _mm256_storeu_ps(y + i, _mm256_fmadd_ps(va, _mm256_loadu_ps(x + i), _mm256_loadu_ps(y + i)));
    }
    for (; i < n; i++) y[i] += a * x[i];
}

static inline double kv_softplus(double x) {
    if (x > 20.0) return x;
    if (x < -20.0) return exp(x);
    return log1p(exp(x));
}

static inline double kv_sigmoid(double x) {
    if (x >= 0.0) { double z = exp(-x); return 1.0 / (1.0 + z); }
    double z = exp(x); return z / (1.0 + z);
}

/* Exact FP64-summed RMSNorm forward and backward (BCIR Rule P3) */
void kv_rmsnorm_fwd(const float *x, const float *g, float *y, float *inv_out,
                    size_t rows, size_t W, float eps) {
    for (size_t r = 0; r < rows; r++) {
        const float *xr = x + r * W;
        float *yr = y + r * W;
        double s2 = 0.0;
        for (size_t c = 0; c < W; c++) { double v = (double)xr[c]; s2 += v * v; }
        float inv = (float)(1.0 / sqrt(s2 / (double)W + (double)eps));
        if (inv_out) inv_out[r] = inv;
        for (size_t c = 0; c < W; c++) yr[c] = xr[c] * inv * g[c];
    }
}

void kv_rmsnorm_bwd(const float *x, const float *g, const float *dy,
                    float *dx, float *dg, size_t rows, size_t W, float eps) {
    for (size_t r = 0; r < rows; r++) {
        const float *xr = x + r * W;
        const float *dyr = dy + r * W;
        float *dxr = dx + r * W;
        double s2 = 0.0;
        for (size_t c = 0; c < W; c++) { double v = (double)xr[c]; s2 += v * v; }
        double inv = 1.0 / sqrt(s2 / (double)W + (double)eps);
        double dot = 0.0;
        for (size_t c = 0; c < W; c++) {
            double dg_c = (double)dyr[c] * (double)xr[c] * inv;
            dg[c] += (float)dg_c;
            dot += (double)dyr[c] * (double)g[c] * (double)xr[c];
        }
        double coef = inv * inv * inv * (dot / (double)W);
        for (size_t c = 0; c < W; c++) {
            dxr[c] += (float)((double)dyr[c] * (double)g[c] * inv - (double)xr[c] * coef);
        }
    }
}

/* Exact RoPE forward (inv=0) and inverse/backward (inv=1) with cached cos/sin table */
typedef struct {
    uint32_t dim;
    uint32_t max_pos;
    float base;
    float *cos_tab;
    float *sin_tab;
} kv_rope_cache_t;

static kv_rope_cache_t g_rope_caches[8];
static int g_rope_ncaches = 0;

static const kv_rope_cache_t *kv_rope_get_cache(uint32_t dim, uint32_t need_pos, float base) {
    for (int i = 0; i < g_rope_ncaches; i++) {
        if (g_rope_caches[i].dim == dim && g_rope_caches[i].base == base &&
            g_rope_caches[i].max_pos >= need_pos) {
            return &g_rope_caches[i];
        }
    }
    uint32_t half = dim / 2u;
    uint32_t cap = (need_pos < 2048u) ? 2048u : ((need_pos + 1023u) & ~1023u);
    int slot = -1;
    for (int i = 0; i < g_rope_ncaches; i++) {
        if (g_rope_caches[i].dim == dim && g_rope_caches[i].base == base) { slot = i; break; }
    }
    if (slot < 0) {
        slot = (g_rope_ncaches < 8) ? g_rope_ncaches++ : 0;
    }
    free(g_rope_caches[slot].cos_tab);
    free(g_rope_caches[slot].sin_tab);
    g_rope_caches[slot].dim = dim;
    g_rope_caches[slot].max_pos = cap;
    g_rope_caches[slot].base = base;
    g_rope_caches[slot].cos_tab = (float *)malloc((size_t)cap * half * sizeof(float));
    g_rope_caches[slot].sin_tab = (float *)malloc((size_t)cap * half * sizeof(float));
    double freqs[128];
    for (uint32_t k = 0; k < half; k++) freqs[k] = pow((double)base, -2.0 * (double)k / (double)dim);
    for (uint32_t p = 0; p < cap; p++) {
        float *ct = g_rope_caches[slot].cos_tab + (size_t)p * half;
        float *st = g_rope_caches[slot].sin_tab + (size_t)p * half;
        for (uint32_t k = 0; k < half; k++) {
            double ang = (double)p * freqs[k];
            ct[k] = (float)cos(ang);
            st[k] = (float)sin(ang);
        }
    }
    return &g_rope_caches[slot];
}

void kv_rope_apply(float *x, uint32_t B, uint32_t T, uint32_t H, uint32_t dim,
                   uint32_t pos_offset, float base, int inverse) {
    uint32_t half = dim / 2u;
    const kv_rope_cache_t *rc = kv_rope_get_cache(dim, pos_offset + T + 1u, base);
    for (uint32_t b = 0; b < B; b++) {
        for (uint32_t t = 0; t < T; t++) {
            const float *ct = rc->cos_tab + (size_t)(pos_offset + t) * half;
            const float *st = rc->sin_tab + (size_t)(pos_offset + t) * half;
            for (uint32_t h = 0; h < H; h++) {
                float *v = x + (((size_t)b * T + t) * H + h) * dim;
                if (!inverse) {
                    for (uint32_t k = 0; k < half; k++) {
                        float x0 = v[2 * k], x1 = v[2 * k + 1];
                        v[2 * k]     = x0 * ct[k] - x1 * st[k];
                        v[2 * k + 1] = x0 * st[k] + x1 * ct[k];
                    }
                } else {
                    for (uint32_t k = 0; k < half; k++) {
                        float x0 = v[2 * k], x1 = v[2 * k + 1];
                        v[2 * k]     = x0 * ct[k] + x1 * st[k];
                        v[2 * k + 1] = -x0 * st[k] + x1 * ct[k];
                    }
                }
            }
        }
    }
}

/* ============================================================================
 * EXACT ORTHONORMAL INVOLUTORY REAL-TO-REAL DISCRETE HARTLEY TRANSFORM (FHT)
 *   H[k,n] = (1/sqrt(N)) * (cos(2*pi*k*n/N) + sin(2*pi*k*n/N))
 *   Properties: H = H^T, H^2 = I (self-inverse & self-adjoint!)
 * ============================================================================ */
typedef struct {
    uint32_t n;
    float *cos_tab; /* indexed by (m/2 + j) for power-of-2 stage m >= 8, j in [0..m/4] */
    float *sin_tab;
} kv_dht_twiddle_t;

static kv_dht_twiddle_t g_dht_tw[6];
static int g_dht_ntw = 0;

static const kv_dht_twiddle_t *kv_dht_get_twiddle(uint32_t n) {
    for (int i = 0; i < g_dht_ntw; i++) {
        if (g_dht_tw[i].n >= n) return &g_dht_tw[i];
    }
    int slot = (g_dht_ntw < 6) ? g_dht_ntw++ : 0;
    free(g_dht_tw[slot].cos_tab);
    free(g_dht_tw[slot].sin_tab);
    uint32_t cap = (n < 512u) ? 512u : n;
    g_dht_tw[slot].n = cap;
    g_dht_tw[slot].cos_tab = (float *)malloc((size_t)cap * sizeof(float));
    g_dht_tw[slot].sin_tab = (float *)malloc((size_t)cap * sizeof(float));
    for (uint32_t m = 8u; m <= cap; m <<= 1u) {
        uint32_t h = m >> 1u;
        uint32_t q = m >> 2u;
        double ang_step = (2.0 * M_PI) / (double)m;
        for (uint32_t j = 0; j < q; j++) {
            double ang = (double)j * ang_step;
            g_dht_tw[slot].cos_tab[h + j] = (float)cos(ang);
            g_dht_tw[slot].sin_tab[h + j] = (float)sin(ang);
        }
    }
    return &g_dht_tw[slot];
}

void kv_dht_radix2(float *x, uint32_t n) {
    if (n <= 1u || (n & (n - 1u)) != 0u) return;
    /* 1. Bit-reversal permutation */
    for (uint32_t i = 1u, j = 0u; i < n; i++) {
        uint32_t bit = n >> 1u;
        for (; j & bit; bit >>= 1u) j ^= bit;
        j ^= bit;
        if (i < j) { float t = x[i]; x[i] = x[j]; x[j] = t; }
    }
    /* 2. Stage m=2 */
    for (uint32_t i = 0; i < n; i += 2u) {
        float a = x[i], b = x[i + 1u];
        x[i]      = a + b;
        x[i + 1u] = a - b;
    }
    /* 3. Stage m=4 */
    if (n >= 4u) {
        for (uint32_t i = 0; i < n; i += 4u) {
            float e0 = x[i], e1 = x[i + 1u], o0 = x[i + 2u], o1 = x[i + 3u];
            x[i]      = e0 + o0;
            x[i + 2u] = e0 - o0;
            x[i + 1u] = e1 + o1;
            x[i + 3u] = e1 - o1;
        }
    }
    /* 4. Stages m = 8, 16, ..., n using exact Bracewell cas(a+b) butterfly */
    const kv_dht_twiddle_t *tw = (n >= 8u) ? kv_dht_get_twiddle(n) : NULL;
    for (uint32_t m = 8u; m <= n; m <<= 1u) {
        uint32_t h = m >> 1u;
        uint32_t q = m >> 2u;
        const float *ct = tw->cos_tab + h;
        const float *st = tw->sin_tab + h;
        for (uint32_t base = 0; base < n; base += m) {
            float *e = x + base;
            float *o = x + base + h;
            /* j = 0 */
            float e0 = e[0], o0 = o[0];
            e[0] = e0 + o0;
            o[0] = e0 - o0;
            /* j = q (theta = pi/2: c = 0, s = 1) */
            float eq = e[q], oq = o[q];
            e[q] = eq + oq;
            o[q] = eq - oq;
            /* Paired j in [1..q-1] and j2 = h - j */
            for (uint32_t j = 1u; j < q; j++) {
                uint32_t j2 = h - j;
                float c = ct[j], s = st[j];
                float oj = o[j], oj2 = o[j2];
                float t1 = c * oj + s * oj2;
                float t2 = s * oj - c * oj2;
                float ej = e[j], ej2 = e[j2];
                e[j]  = ej  + t1;
                o[j]  = ej  - t1;
                e[j2] = ej2 + t2;
                o[j2] = ej2 - t2;
            }
        }
    }
    /* 5. Orthonormal scaling 1/sqrt(n) so H^2 = I identically */
    float inv_sn = 1.0f / sqrtf((float)n);
    __m256 vsc = _mm256_set1_ps(inv_sn);
    uint32_t i = 0;
    for (; i + 8u <= n; i += 8u) {
        _mm256_storeu_ps(x + i, _mm256_mul_ps(_mm256_loadu_ps(x + i), vsc));
    }
    for (; i < n; i++) x[i] *= inv_sn;
}

/* ============================================================================
 * BCIR CONTRACTIVE SKEW-DISSIPATIVE (C0) SEMIGROUP RESIDUAL FLOW (BCIR-CSD)
 *   Generator A_k = [[-alpha_k, -omega_k], [omega_k, -alpha_k]], alpha_k = softplus(a_k) > 0
 *   Cayley-Strang splitting (dt=1): T_CSD(x)_k = exp(-alpha_k) * C(omega_k) * x_k
 *   where C(omega_k) = ((1-t^2)/(1+t^2), -2t/(1+t^2); 2t/(1+t^2), (1-t^2)/(1+t^2)) in SO(2), t=w/2.
 *   Lumer-Phillips bound: ||T_CSD||_2 = exp(-alpha_min) < 1, zero Kreiss transient blow-up.
 * ============================================================================ */
static void csd_apply_fwd(const float *x, const float *a_par, const float *w_par,
                          float *y, size_t rows, size_t d) {
    size_t half = d >> 1u;
    float gam[256], cv[256], sv[256];
    for (size_t k = 0; k < half; k++) {
        double al = kv_softplus((double)a_par[k]);
        double g  = exp(-al);
        double th = 0.5 * (double)w_par[k];
        double dn = 1.0 / (1.0 + th * th);
        gam[k] = (float)g;
        cv[k]  = (float)((1.0 - th * th) * dn);
        sv[k]  = (float)((2.0 * th) * dn);
    }
    for (size_t r = 0; r < rows; r++) {
        const float *xr = x + r * d;
        float *yr = y + r * d;
        for (size_t k = 0; k < half; k++) {
            float x0 = xr[2u * k], x1 = xr[2u * k + 1u];
            float g = gam[k], c = cv[k], s = sv[k];
            yr[2u * k]      = g * (c * x0 - s * x1);
            yr[2u * k + 1u] = g * (s * x0 + c * x1);
        }
    }
}

static void csd_apply_bwd(const float *x, const float *a_par, const float *w_par,
                          const float *dy, float *dx, float *ga, float *gw,
                          size_t rows, size_t d) {
    size_t half = d >> 1u;
    double gam[256], cv[256], sv[256], sig[256], inv_d[256];
    double acc_a[256], acc_w[256];
    for (size_t k = 0; k < half; k++) {
        double al = kv_softplus((double)a_par[k]);
        gam[k]   = exp(-al);
        sig[k]   = kv_sigmoid((double)a_par[k]);
        double th = 0.5 * (double)w_par[k];
        double dn = 1.0 / (1.0 + th * th);
        inv_d[k] = dn;
        cv[k]    = (1.0 - th * th) * dn;
        sv[k]    = (2.0 * th) * dn;
        acc_a[k] = 0.0;
        acc_w[k] = 0.0;
    }
    for (size_t r = 0; r < rows; r++) {
        const float *xr = x + r * d;
        const float *dyr = dy + r * d;
        float *dxr = dx + r * d;
        for (size_t k = 0; k < half; k++) {
            double x0 = (double)xr[2u * k], x1 = (double)xr[2u * k + 1u];
            double dy0 = (double)dyr[2u * k], dy1 = (double)dyr[2u * k + 1u];
            double g = gam[k], c = cv[k], s = sv[k];
            double z0 = g * (c * x0 - s * x1);
            double z1 = g * (s * x0 + c * x1);
            dxr[2u * k]      += (float)(g * (c * dy0 + s * dy1));
            dxr[2u * k + 1u] += (float)(g * (-s * dy0 + c * dy1));
            acc_a[k] += -(dy0 * z0 + dy1 * z1) * sig[k];
            acc_w[k] += (dy1 * z0 - dy0 * z1) * inv_d[k];
        }
    }
    for (size_t k = 0; k < half; k++) {
        ga[k] += (float)acc_a[k];
        gw[k] += (float)acc_w[k];
    }
}

/* GEMM wrapper using BCIR's 0-ULP-verified Haswell AVX2+FMA assembly selector! */
static inline void kv_gemm(bcir_tensor_pool *pool, int ta, int tb,
                           size_t m, size_t n, size_t k,
                           float alpha, const float *a, const float *b,
                           float beta, float *c) {
    bcir_asm_avx2_mm_select_pool(pool, ta, tb, m, n, k, alpha, a, b, beta, c);
}

/* ---------------- Architecture registry & matched-FF solver ---------------- */

const char *kv_arm_name(kv_arm_id arm) {
    static const char *names[KV_ARM_COUNT] = {
        "A1_GQA_B0",
        "A2_GQA_WideHead",
        "A3_MLA_Absorbed",
        "A4_MTLA_s2",
        "A5_PyramidMLA",
        "A6_MPK32_WideGQA",
        "A7_CoDesign_Hybrid",
        "A6W_IsoKV",
        "A6W_Triad",
        "A6W_CSD_Semigroup",
        "A6W_Poisson_Kernel",
        "A6W_Hartley_Poisson"
    };
    return (arm < KV_ARM_COUNT) ? names[arm] : "UNKNOWN";
}

kv_arm_id kv_arm_from_name(const char *name) {
    for (int i = 0; i < KV_ARM_COUNT; i++) {
        if (strcmp(name, kv_arm_name((kv_arm_id)i)) == 0) return (kv_arm_id)i;
    }
    fprintf(stderr, "Unknown arm name: %s\n", name);
    exit(1);
}

static kv_mixer_kind arm_layer_mixer(kv_arm_id arm, uint32_t l) {
    switch (arm) {
        case KV_ARM_GQA_B0:          return KV_MIX_GQA;
        case KV_ARM_GQA_WIDE:        return KV_MIX_GQA;
        case KV_ARM_MLA_ABS:         return KV_MIX_MLA_ABS;
        case KV_ARM_MTLA_S2:         return KV_MIX_MTLA_S2;
        case KV_ARM_PYRAMID_MLA:     return KV_MIX_MLA_ABS;
        case KV_ARM_MPK_GQA:         return ((l & 1u) == 0u) ? KV_MIX_MPK32 : KV_MIX_GQA;
        case KV_ARM_CODESIGN_HYBRID:
            /* 4L: MPK, AbsMLA, Wedge, AbsMLA; 6L: MPK, AbsMLA, Wedge, AbsMLA, MPK, AbsMLA */
            if ((l & 1u) == 1u) return KV_MIX_MLA_ABS;
            return ((l % 4u) == 0u) ? KV_MIX_MPK32 : KV_MIX_WEDGE;
        case KV_ARM_A6W_ISOKV:
            /* Iso-KV-state control vs A6_MPK32_WideGQA:
             * 4L: MPK32, WideGQA, Wedge, WideGQA
             * 6L: MPK32, WideGQA, Wedge, WideGQA, MPK32, WideGQA */
            if ((l & 1u) == 1u) return KV_MIX_GQA;
            return ((l % 4u) == 0u) ? KV_MIX_MPK32 : KV_MIX_WEDGE;
        case KV_ARM_A6W_TRIAD:
        case KV_ARM_A6W_CSD:
            /* [MPK32, GrassmannWedge, WideGQA] repeating triad (-82.8% KV vs A1, -33.4% vs A6) */
            if ((l % 3u) == 0u) return KV_MIX_MPK32;
            if ((l % 3u) == 1u) return KV_MIX_WEDGE;
            return KV_MIX_GQA;
        case KV_ARM_A6W_POISSON:
            /* [MPK32, GrassmannWedge, Spherical-Ball Poisson-GQA (ZERO expf!)] */
            if ((l % 3u) == 0u) return KV_MIX_MPK32;
            if ((l % 3u) == 1u) return KV_MIX_WEDGE;
            return KV_MIX_POISSON_GQA;
        case KV_ARM_A6W_HARTLEY:
            /* [MPK32, Real-to-Real DHT + Causal Cauchy-Poisson Semigroup, WideGQA] */
            if ((l % 3u) == 0u) return KV_MIX_MPK32;
            if ((l % 3u) == 1u) return KV_MIX_HARTLEY_POISSON;
            return KV_MIX_GQA;
        default: return KV_MIX_GQA;
    }
}

static size_t compute_layer_mixer_params(const kv_model_cfg *cfg, uint32_t l, kv_layer_off *lo_out) {
    kv_layer_off lo;
    memset(&lo, 0, sizeof(lo));
    lo.mix = arm_layer_mixer(cfg->arm, l);
    lo.heads = cfg->heads;
    lo.kv_heads = cfg->kv_heads;
    lo.hd = cfg->hd;
    lo.dc = cfg->mla_dc[l];
    lo.dr = cfg->mla_dr;
    lo.slots = cfg->mpk_slots;
    lo.wrank = cfg->wedge_rank;
    lo.wbiv = (cfg->wedge_rank * (cfg->wedge_rank - 1u)) / 2u;

    size_t d = cfg->d;
    size_t p = 0;
    lo.norm1 = p; p += d;
    if (lo.mix == KV_MIX_GQA || lo.mix == KV_MIX_POISSON_GQA) {
        lo.wq = p; p += d * d;
        lo.wk = p; p += (size_t)(lo.kv_heads * lo.hd) * d;
        lo.wv = p; p += (size_t)(lo.kv_heads * lo.hd) * d;
        lo.wo = p; p += d * d;
        if (lo.mix == KV_MIX_POISSON_GQA) {
            lo.poisson_rho = p; p += lo.heads;
        }
    } else if (lo.mix == KV_MIX_MLA_ABS || lo.mix == KV_MIX_MTLA_S2) {
        lo.wq      = p; p += d * d;
        lo.wq_rope = p; p += (size_t)(lo.heads * lo.dr) * d;
        lo.w_dkv   = p; p += (size_t)lo.dc * d;
        lo.kv_norm = p; p += lo.dc;
        lo.w_kr    = p; p += (size_t)lo.dr * d;
        lo.w_uk    = p; p += d * lo.dc;
        lo.w_uv    = p; p += d * lo.dc;
        lo.wo      = p; p += d * d;
        if (lo.mix == KV_MIX_MTLA_S2) {
            lo.mtla_w0 = p; p += lo.dc;
            lo.mtla_b0 = p; p += 1;
            lo.mtla_w1 = p; p += lo.dc;
            lo.mtla_b1 = p; p += 1;
        }
    } else if (lo.mix == KV_MIX_MPK32) {
        lo.wq        = p; p += d * d;
        lo.wk        = p; p += d * d;
        lo.wv        = p; p += d * d;
        lo.wo        = p; p += d * d;
        lo.mpk_wr    = p; p += (size_t)lo.heads * d;
        lo.mpk_br    = p; p += lo.heads;
        lo.mpk_u     = p; p += (size_t)lo.heads * lo.slots * lo.hd;
        lo.mpk_qn    = p; p += lo.heads;
        lo.mpk_p0    = p; p += lo.heads;
        lo.mpk_onorm = p; p += lo.hd;
    } else if (lo.mix == KV_MIX_WEDGE) {
        lo.wedge_wz = p; p += (size_t)lo.wrank * d;
        lo.wedge_wp = p; p += d * lo.wbiv;
        lo.wedge_wc = p; p += d * lo.wrank;
        lo.wedge_wa = p; p += d * d;
        lo.wedge_wb = p; p += d * d;
        lo.wo       = p; p += d * d;
    } else if (lo.mix == KV_MIX_HARTLEY_POISSON) {
        lo.dht_win  = p; p += d * d;
        lo.dht_tau  = p; p += d;
        lo.dht_gain = p; p += d;
        lo.wo       = p; p += d * d;
    }
    if (cfg->use_csd_semigroup) {
        size_t half = d >> 1u;
        lo.csd_a1 = p; p += half;
        lo.csd_w1 = p; p += half;
        lo.csd_a2 = p; p += half;
        lo.csd_w2 = p; p += half;
    }
    lo.norm2  = p; p += d;
    lo.w_gate = p; p += (size_t)cfg->ff * d;
    lo.w_up   = p; p += (size_t)cfg->ff * d;
    lo.w_down = p; p += d * (size_t)cfg->ff;
    if (lo_out) *lo_out = lo;
    return p;
}

static size_t count_non_embed_params(const kv_model_cfg *cfg) {
    size_t tot = cfg->d; /* final norm */
    for (uint32_t l = 0; l < cfg->layers; l++) tot += compute_layer_mixer_params(cfg, l, NULL);
    return tot;
}

kv_model_cfg kv_build_cfg(kv_arm_id arm, uint32_t vocab, uint32_t d, uint32_t layers,
                          uint32_t base_ff, uint32_t batch, uint32_t seq_len, int use_f16c_opt) {
    /* First compute target non-embedding param count from canonical A1_GQA_B0 */
    kv_model_cfg b0;
    memset(&b0, 0, sizeof(b0));
    b0.arm = KV_ARM_GQA_B0;
    b0.vocab = vocab; b0.d = d; b0.layers = layers;
    b0.heads = 4; b0.kv_heads = 2; b0.hd = d / 4;
    b0.ff = base_ff;
    b0.batch = batch; b0.seq_len = seq_len;
    b0.rms_eps = 1e-5f; b0.rope_base = 10000.0f; b0.use_f16c_opt = use_f16c_opt;
    b0.use_csd_semigroup = 0;
    size_t target_non_emb = count_non_embed_params(&b0);

    kv_model_cfg cfg = b0;
    cfg.arm = arm;
    cfg.mpk_slots = 32;
    cfg.wedge_rank = 22;
    cfg.use_csd_semigroup = (arm == KV_ARM_A6W_CSD) ? 1 : 0;

    if (arm == KV_ARM_GQA_WIDE || arm == KV_ARM_MPK_GQA ||
        arm == KV_ARM_A6W_ISOKV || arm == KV_ARM_A6W_TRIAD ||
        arm == KV_ARM_A6W_CSD || arm == KV_ARM_A6W_POISSON ||
        arm == KV_ARM_A6W_HARTLEY) {
        /* Wider heads (d_h=64): at d=128 -> H=2, HKV=1; at d=256 -> H=4, HKV=1 */
        cfg.hd = 64;
        cfg.heads = d / 64;
        cfg.kv_heads = 1;
    } else {
        cfg.heads = 4;
        cfg.kv_heads = 2;
        cfg.hd = d / 4;
    }
    /* MLA latent defaults: d_c = d / 2, d_r = max(8, hd/4) (>=25% decoupled RoPE!) */
    uint32_t base_dc = d / 2;
    cfg.mla_dr = (cfg.hd / 4u >= 8u) ? (cfg.hd / 4u) : 8u;
    for (uint32_t l = 0; l < layers; l++) cfg.mla_dc[l] = base_dc;

    if (arm == KV_ARM_PYRAMID_MLA) {
        if (layers == 4 && base_dc == 64) {
            uint32_t p4[4] = {88, 72, 56, 40};
            for (uint32_t l = 0; l < 4; l++) cfg.mla_dc[l] = p4[l];
        } else if (layers == 6 && base_dc == 128) {
            uint32_t p6[6] = {184, 160, 144, 112, 96, 72};
            for (uint32_t l = 0; l < 6; l++) cfg.mla_dc[l] = p6[l];
        } else {
            uint32_t sum = 0;
            for (uint32_t l = 0; l < layers; l++) {
                double frac = 1.4 - 0.8 * ((double)l / (double)(layers > 1 ? layers - 1 : 1));
                uint32_t dc = (uint32_t)((lrint((double)base_dc * frac / 8.0)) * 8);
                if (dc < 16) dc = 16;
                cfg.mla_dc[l] = dc;
                sum += dc;
            }
            int diff = (int)(base_dc * layers) - (int)sum;
            cfg.mla_dc[0] = (uint32_t)((int)cfg.mla_dc[0] + diff);
        }
    }

    /* Solve matched_ff (multiple of 16 for AVX2 GEMM cleanliness) within +-1% of B0 */
    cfg.ff = 0;
    size_t non_ff = count_non_embed_params(&cfg);
    if (target_non_emb > non_ff) {
        size_t rem = target_non_emb - non_ff;
        size_t per_ff = (size_t)layers * 3u * d;
        uint32_t ff = (uint32_t)((rem + per_ff / 2u) / per_ff);
        ff = ((ff + 8u) / 16u) * 16u;
        if (ff < 64u) ff = 64u;
        cfg.ff = ff;
    } else {
        cfg.ff = 64u;
    }
    return cfg;
}

size_t kv_decode_state_bytes(const kv_model_cfg *cfg, uint32_t ctx_len, int bytes_per_elem) {
    size_t tot = 0;
    for (uint32_t l = 0; l < cfg->layers; l++) {
        kv_mixer_kind mk = arm_layer_mixer(cfg->arm, l);
        if (mk == KV_MIX_GQA || mk == KV_MIX_POISSON_GQA) {
            tot += 2u * (size_t)cfg->kv_heads * cfg->hd * ctx_len * (size_t)bytes_per_elem;
        } else if (mk == KV_MIX_MLA_ABS) {
            tot += (size_t)(cfg->mla_dc[l] + cfg->mla_dr) * ctx_len * (size_t)bytes_per_elem;
        } else if (mk == KV_MIX_MTLA_S2) {
            size_t slots = (ctx_len + 1u) / 2u;
            tot += (size_t)(cfg->mla_dc[l] + cfg->mla_dr) * slots * (size_t)bytes_per_elem;
        } else if (mk == KV_MIX_MPK32) {
            /* Fixed O(1) L1d state: H * S * (hd*4 + 8) bytes */
            tot += (size_t)cfg->heads * cfg->mpk_slots * (cfg->hd * 4u + 8u);
        } else if (mk == KV_MIX_WEDGE) {
            /* Fixed O(1) state: (wrank + 1) doubles */
            tot += (size_t)(cfg->wedge_rank + 1u) * 8u;
        } else if (mk == KV_MIX_HARTLEY_POISSON) {
            /* Fixed O(1) spectral state: d floats (1 KiB at d=256!) */
            tot += (size_t)cfg->d * 4u;
        }
    }
    return tot;
}

/* ---------------- Model lifecycle (init, free, save, load) ---------------- */

int kv_model_init(kv_model *m, const kv_model_cfg *cfg, uint32_t seed, bcir_tensor_pool *pool) {
    memset(m, 0, sizeof(*m));
    m->cfg = *cfg;
    m->pool = pool;

    size_t off = 0;
    m->off_emb = off;
    off += (size_t)cfg->vocab * cfg->d;
    m->n_embed_params = off;

    for (uint32_t l = 0; l < cfg->layers; l++) {
        kv_layer_off rel;
        size_t lsz = compute_layer_mixer_params(cfg, l, &rel);
        #define SHIFT(field) rel.field += off
        SHIFT(norm1); SHIFT(wq); SHIFT(wq_rope); SHIFT(wk); SHIFT(wv); SHIFT(wo); SHIFT(poisson_rho);
        SHIFT(w_dkv); SHIFT(kv_norm); SHIFT(w_kr); SHIFT(w_uk); SHIFT(w_uv);
        SHIFT(mtla_w0); SHIFT(mtla_b0); SHIFT(mtla_w1); SHIFT(mtla_b1);
        SHIFT(mpk_wr); SHIFT(mpk_br); SHIFT(mpk_u); SHIFT(mpk_qn); SHIFT(mpk_p0); SHIFT(mpk_onorm);
        SHIFT(wedge_wz); SHIFT(wedge_wp); SHIFT(wedge_wc); SHIFT(wedge_wa); SHIFT(wedge_wb);
        SHIFT(dht_tau); SHIFT(dht_gain); SHIFT(dht_win);
        SHIFT(csd_a1); SHIFT(csd_w1); SHIFT(csd_a2); SHIFT(csd_w2);
        SHIFT(norm2); SHIFT(w_gate); SHIFT(w_up); SHIFT(w_down);
        #undef SHIFT
        m->lo[l] = rel;
        off += lsz;
    }
    m->off_final_n = off;
    off += cfg->d;
    m->n_params = off;
    m->n_non_embed_params = off - m->n_embed_params;

    m->params = (float *)calloc(m->n_params, sizeof(float));
    m->grads  = (float *)calloc(m->n_params, sizeof(float));
    if (!m->params || !m->grads) return -1;

    if (cfg->use_f16c_opt) {
        size_t nb = bcir_asm_f16c_blocks(m->n_params);
        m->m1_q = (uint16_t *)calloc(m->n_params, sizeof(uint16_t));
        m->m1_s = (float *)calloc(nb, sizeof(float));
        m->m2_q = (uint16_t *)calloc(m->n_params, sizeof(uint16_t));
        m->m2_s = (float *)calloc(nb, sizeof(float));
    } else {
        m->m1 = (float *)calloc(m->n_params, sizeof(float));
        m->m2 = (float *)calloc(m->n_params, sizeof(float));
    }

    uint64_t rng = 0xBC10998877665544ULL ^ ((uint64_t)seed * 0x9E3779B97F4A7C15ULL);
    float d_std = 1.0f / sqrtf((float)cfg->d);
    float res_std = d_std / sqrtf(2.0f * (float)cfg->layers);

    for (size_t i = 0; i < (size_t)cfg->vocab * cfg->d; i++) m->params[m->off_emb + i] = kv_randn(&rng, 0.02f);
    for (uint32_t i = 0; i < cfg->d; i++) m->params[m->off_final_n + i] = 1.0f;

    for (uint32_t l = 0; l < cfg->layers; l++) {
        const kv_layer_off *lo = &m->lo[l];
        size_t d = cfg->d;
        for (size_t i = 0; i < d; i++) { m->params[lo->norm1 + i] = 1.0f; m->params[lo->norm2 + i] = 1.0f; }
        if (lo->mix == KV_MIX_GQA || lo->mix == KV_MIX_POISSON_GQA) {
            for (size_t i = 0; i < d * d; i++) m->params[lo->wq + i] = kv_randn(&rng, d_std);
            for (size_t i = 0; i < (size_t)(lo->kv_heads * lo->hd) * d; i++) {
                m->params[lo->wk + i] = kv_randn(&rng, d_std);
                m->params[lo->wv + i] = kv_randn(&rng, d_std);
            }
            for (size_t i = 0; i < d * d; i++) m->params[lo->wo + i] = kv_randn(&rng, res_std);
            if (lo->mix == KV_MIX_POISSON_GQA) {
                /* Multi-scale initial radii r_h in ~[0.72, 0.88] via rho_h in [1.0, 2.0] */
                for (size_t h = 0; h < lo->heads; h++) {
                    float frac = (lo->heads > 1) ? ((float)h / (float)(lo->heads - 1u)) : 0.5f;
                    m->params[lo->poisson_rho + h] = 1.0f + 1.0f * frac;
                }
            }
        } else if (lo->mix == KV_MIX_MLA_ABS || lo->mix == KV_MIX_MTLA_S2) {
            float dc_std = 1.0f / sqrtf((float)lo->dc);
            for (size_t i = 0; i < d * d; i++) m->params[lo->wq + i] = kv_randn(&rng, d_std);
            for (size_t i = 0; i < (size_t)(lo->heads * lo->dr) * d; i++) m->params[lo->wq_rope + i] = kv_randn(&rng, d_std);
            for (size_t i = 0; i < (size_t)lo->dc * d; i++) m->params[lo->w_dkv + i] = kv_randn(&rng, d_std);
            for (size_t i = 0; i < lo->dc; i++) m->params[lo->kv_norm + i] = 1.0f;
            for (size_t i = 0; i < (size_t)lo->dr * d; i++) m->params[lo->w_kr + i] = kv_randn(&rng, d_std);
            for (size_t i = 0; i < d * lo->dc; i++) {
                m->params[lo->w_uk + i] = kv_randn(&rng, dc_std);
                m->params[lo->w_uv + i] = kv_randn(&rng, dc_std);
            }
            for (size_t i = 0; i < d * d; i++) m->params[lo->wo + i] = kv_randn(&rng, res_std);
            if (lo->mix == KV_MIX_MTLA_S2) {
                for (size_t i = 0; i < lo->dc; i++) {
                    m->params[lo->mtla_w0 + i] = kv_randn(&rng, dc_std * 0.25f);
                    m->params[lo->mtla_w1 + i] = kv_randn(&rng, dc_std * 0.25f);
                }
                m->params[lo->mtla_b0] = 0.0f;
                m->params[lo->mtla_b1] = 0.0f;
            }
        } else if (lo->mix == KV_MIX_MPK32) {
            float hd_std = 1.0f / sqrtf((float)lo->hd);
            for (size_t i = 0; i < d * d; i++) {
                m->params[lo->wq + i] = kv_randn(&rng, d_std);
                m->params[lo->wk + i] = kv_randn(&rng, d_std);
                m->params[lo->wv + i] = kv_randn(&rng, d_std);
                m->params[lo->wo + i] = kv_randn(&rng, res_std);
            }
            for (size_t i = 0; i < (size_t)lo->heads * d; i++) m->params[lo->mpk_wr + i] = kv_randn(&rng, d_std * 0.2f);
            for (size_t h = 0; h < lo->heads; h++) {
                m->params[lo->mpk_br + h] = -1.0f;
                m->params[lo->mpk_qn + h] = -4.0f;
                m->params[lo->mpk_p0 + h] = 0.5413f;
            }
            for (size_t i = 0; i < (size_t)lo->heads * lo->slots * lo->hd; i++) m->params[lo->mpk_u + i] = kv_randn(&rng, hd_std);
            for (size_t i = 0; i < lo->hd; i++) m->params[lo->mpk_onorm + i] = 1.0f;
        } else if (lo->mix == KV_MIX_WEDGE) {
            float biv_std = 1.0f / sqrtf((float)lo->wbiv);
            float r_std   = 1.0f / sqrtf((float)lo->wrank);
            for (size_t i = 0; i < (size_t)lo->wrank * d; i++) m->params[lo->wedge_wz + i] = kv_randn(&rng, d_std);
            for (size_t i = 0; i < d * lo->wbiv; i++)  m->params[lo->wedge_wp + i] = kv_randn(&rng, biv_std);
            for (size_t i = 0; i < d * lo->wrank; i++) m->params[lo->wedge_wc + i] = kv_randn(&rng, r_std);
            for (size_t i = 0; i < d * d; i++) {
                m->params[lo->wedge_wa + i] = kv_randn(&rng, d_std * 0.5f);
                m->params[lo->wedge_wb + i] = kv_randn(&rng, d_std * 0.5f);
                m->params[lo->wo + i]       = kv_randn(&rng, res_std);
            }
        } else if (lo->mix == KV_MIX_HARTLEY_POISSON) {
            for (size_t i = 0; i < d * d; i++) {
                m->params[lo->dht_win + i] = kv_randn(&rng, d_std);
                m->params[lo->wo + i]      = kv_randn(&rng, res_std);
            }
            for (size_t k = 0; k < d; k++) {
                /* Multi-scale initial decay logits: low-freq long memory, high-freq fast decay */
                float frac = (float)k / (float)(d > 1 ? d - 1u : 1u);
                m->params[lo->dht_tau + k]  = -3.0f + 3.5f * frac;
                m->params[lo->dht_gain + k] = 1.0f;
            }
        }
        if (cfg->use_csd_semigroup) {
            size_t half = d >> 1u;
            for (size_t k = 0; k < half; k++) {
                m->params[lo->csd_a1 + k] = -4.0f; /* alpha ~ 0.01815 -> exp(-alpha) ~ 0.982 < 1 */
                m->params[lo->csd_w1 + k] = kv_randn(&rng, 0.05f);
                m->params[lo->csd_a2 + k] = -4.0f;
                m->params[lo->csd_w2 + k] = kv_randn(&rng, 0.05f);
            }
        }
        float ff_std = 1.0f / sqrtf((float)cfg->ff);
        for (size_t i = 0; i < (size_t)cfg->ff * d; i++) {
            m->params[lo->w_gate + i] = kv_randn(&rng, d_std);
            m->params[lo->w_up + i]   = kv_randn(&rng, d_std);
        }
        for (size_t i = 0; i < d * (size_t)cfg->ff; i++) m->params[lo->w_down + i] = kv_randn(&rng, ff_std / sqrtf(2.0f * (float)cfg->layers));
    }
    return 0;
}

void kv_model_free(kv_model *m) {
    free(m->params); free(m->grads);
    free(m->m1); free(m->m2);
    free(m->m1_q); free(m->m1_s); free(m->m2_q); free(m->m2_s);
    memset(m, 0, sizeof(*m));
}

int kv_model_save(const kv_model *m, const char *path) {
    FILE *f = fopen(path, "wb");
    if (!f) return -1;
    const char magic[8] = {'B','C','I','R','K','V','0','1'};
    fwrite(magic, 1, 8, f);
    fwrite(&m->cfg, sizeof(kv_model_cfg), 1, f);
    uint64_t np = (uint64_t)m->n_params;
    fwrite(&np, sizeof(uint64_t), 1, f);
    fwrite(&m->step, sizeof(uint64_t), 1, f);
    fwrite(m->params, sizeof(float), m->n_params, f);
    int ok = !ferror(f);
    if (fclose(f) != 0) ok = 0;
    return ok ? 0 : -1;
}

int kv_model_load(kv_model *m, const char *path, bcir_tensor_pool *pool) {
    FILE *f = fopen(path, "rb");
    if (!f) return -1;
    char magic[8];
    kv_model_cfg cfg;
    uint64_t np = 0, st = 0;
    if (fread(magic, 1, 8, f) != 8 || memcmp(magic, "BCIRKV01", 8) != 0) { fclose(f); return -1; }
    if (fread(&cfg, sizeof(kv_model_cfg), 1, f) != 1) { fclose(f); return -1; }
    if (fread(&np, sizeof(uint64_t), 1, f) != 1 || fread(&st, sizeof(uint64_t), 1, f) != 1) { fclose(f); return -1; }
    if (kv_model_init(m, &cfg, 1, pool) != 0) { fclose(f); return -1; }
    if (np != m->n_params || fread(m->params, sizeof(float), m->n_params, f) != m->n_params) {
        kv_model_free(m); fclose(f); return -1;
    }
    m->step = st;
    fclose(f);
    return 0;
}

/* ============================================================================
 * TRAINING FORWARD & EXACT ANALYTICAL BACKWARD (ALL 5 MIXERS)
 * ============================================================================ */

void kv_ws_alloc(kv_train_ws *ws, const kv_model *m, uint32_t B, uint32_t T) {
    memset(ws, 0, sizeof(*ws));
    ws->B = B; ws->T = T;
    size_t N = (size_t)B * T, d = m->cfg.d, ff = m->cfg.ff;
    for (uint32_t l = 0; l < m->cfg.layers; l++) {
        const kv_layer_off *lo = &m->lo[l];
        kv_layer_act *a = &ws->la[l];
        a->x_in    = (float *)malloc(N * d * sizeof(float));
        a->xn      = (float *)malloc(N * d * sizeof(float));
        a->h_mid   = (float *)malloc(N * d * sizeof(float));
        a->fn      = (float *)malloc(N * d * sizeof(float));
        a->ff_gate = (float *)malloc(N * ff * sizeof(float));
        a->ff_up   = (float *)malloc(N * ff * sizeof(float));
        a->ff_hid  = (float *)malloc(N * ff * sizeof(float));
        a->ctx     = (float *)malloc(N * d * sizeof(float));
        if (lo->mix == KV_MIX_GQA || lo->mix == KV_MIX_POISSON_GQA) {
            a->q = (float *)malloc(N * d * sizeof(float));
            a->k = (float *)malloc(N * lo->kv_heads * lo->hd * sizeof(float));
            a->v = (float *)malloc(N * lo->kv_heads * lo->hd * sizeof(float));
            a->probs = (float *)malloc((size_t)B * lo->heads * T * T * sizeof(float));
            if (lo->mix == KV_MIX_POISSON_GQA) {
                a->pq_unit = (float *)malloc(N * d * sizeof(float));
                a->pk_unit = (float *)malloc(N * lo->kv_heads * lo->hd * sizeof(float));
                a->pq_invn = (float *)malloc(N * lo->heads * sizeof(float));
                a->pk_invn = (float *)malloc(N * lo->kv_heads * sizeof(float));
                a->p_den   = (float *)malloc((size_t)B * lo->heads * T * T * sizeof(float));
            }
        } else if (lo->mix == KV_MIX_MLA_ABS || lo->mix == KV_MIX_MTLA_S2) {
            a->q      = (float *)malloc(N * d * sizeof(float));
            a->q_rope = (float *)malloc(N * lo->heads * lo->dr * sizeof(float));
            a->k      = (float *)malloc(N * d * sizeof(float));
            a->k_rope = (float *)malloc(N * lo->dr * sizeof(float));
            a->v      = (float *)malloc(N * d * sizeof(float));
            a->c_raw  = (float *)malloc(N * lo->dc * sizeof(float));
            a->c_norm = (float *)malloc(N * lo->dc * sizeof(float));
            if (lo->mix == KV_MIX_MTLA_S2) {
                a->c_hat  = (float *)malloc(N * lo->dc * sizeof(float));
                a->mtla_a = (float *)malloc(N * sizeof(float));
            }
            a->probs  = (float *)malloc((size_t)B * lo->heads * T * T * sizeof(float));
        } else if (lo->mix == KV_MIX_MPK32) {
            a->q = (float *)malloc(N * d * sizeof(float));
            a->k = (float *)malloc(N * d * sizeof(float));
            a->v = (float *)malloc(N * d * sizeof(float));
            a->mpk_r_pre = (float *)malloc(N * lo->heads * sizeof(float));
            a->mpk_raw_y = (float *)malloc(N * d * sizeof(float));
        } else if (lo->mix == KV_MIX_WEDGE) {
            a->w_z  = (float *)malloc(N * lo->wrank * sizeof(float));
            a->w_v  = (float *)malloc(N * lo->wrank * sizeof(float));
            a->w_p  = (float *)malloc(N * lo->wbiv * sizeof(float));
            a->w_c  = (float *)malloc(N * lo->wrank * sizeof(float));
            a->w_g  = (float *)malloc(N * d * sizeof(float));
            a->w_a  = (float *)malloc(N * d * sizeof(float));
            a->w_nw = (float *)malloc(N * sizeof(float));
            a->w_nz = (float *)malloc(N * sizeof(float));
        } else if (lo->mix == KV_MIX_HARTLEY_POISSON) {
            a->dht_in        = (float *)malloc(N * d * sizeof(float));
            a->dht_xhat      = (float *)malloc(N * d * sizeof(float));
            a->dht_state_seq = (float *)malloc(N * d * sizeof(float));
            a->dht_yhat      = (float *)malloc(N * d * sizeof(float));
        }
    }
    ws->x_final  = (float *)malloc(N * d * sizeof(float));
    ws->xn_final = (float *)malloc(N * d * sizeof(float));
    ws->logits   = (float *)malloc(N * m->cfg.vocab * sizeof(float));
}

void kv_ws_free(kv_train_ws *ws, const kv_model *m) {
    for (uint32_t l = 0; l < m->cfg.layers; l++) {
        kv_layer_act *a = &ws->la[l];
        free(a->x_in); free(a->xn); free(a->h_mid); free(a->fn);
        free(a->ff_gate); free(a->ff_up); free(a->ff_hid); free(a->ctx);
        free(a->q); free(a->q_rope); free(a->k); free(a->k_rope); free(a->v);
        free(a->c_raw); free(a->c_norm); free(a->c_hat); free(a->mtla_a); free(a->probs);
        free(a->mpk_r_pre); free(a->mpk_raw_y);
        free(a->w_z); free(a->w_v); free(a->w_p); free(a->w_c);
        free(a->w_g); free(a->w_a); free(a->w_nw); free(a->w_nz);
        free(a->pq_unit); free(a->pk_unit); free(a->pq_invn); free(a->pk_invn); free(a->p_den);
        free(a->dht_in); free(a->dht_xhat); free(a->dht_state_seq); free(a->dht_yhat);
    }
    free(ws->x_final); free(ws->xn_final); free(ws->logits);
}

/* ---- 2-Core Parallel Modified Causal Spherical-Ball Poisson Attention (ZERO expf!) ---- */
typedef struct {
    const float *q_unit, *k_unit, *v, *rho;
    float *probs, *p_den, *ctx;
    uint32_t B, T, H, HKV, hd;
} kv_poisson_fwd_ctx_t;

static void kv_poisson_fwd_task(void *vctx, size_t task) {
    const kv_poisson_fwd_ctx_t *c = (const kv_poisson_fwd_ctx_t *)vctx;
    uint32_t b = (uint32_t)task;
    uint32_t T = c->T, H = c->H, HKV = c->HKV, hd = c->hd;
    uint32_t grp = H / HKV;
    float *qh = (float *)malloc((size_t)T * hd * sizeof(float));
    float *kh = (float *)malloc((size_t)T * hd * sizeof(float));
    float *vh = (float *)malloc((size_t)T * hd * sizeof(float));
    float *ch = (float *)malloc((size_t)T * hd * sizeof(float));

    for (uint32_t h = 0; h < H; h++) {
        uint32_t g = h / grp;
        for (uint32_t t = 0; t < T; t++) {
            memcpy(qh + (size_t)t * hd, c->q_unit + (((size_t)b * T + t) * H + h) * hd, hd * sizeof(float));
            memcpy(kh + (size_t)t * hd, c->k_unit + (((size_t)b * T + t) * HKV + g) * hd, hd * sizeof(float));
            memcpy(vh + (size_t)t * hd, c->v      + (((size_t)b * T + t) * HKV + g) * hd, hd * sizeof(float));
        }
        float *pr  = c->probs + ((size_t)b * H + h) * T * T;
        float *den = c->p_den + ((size_t)b * H + h) * T * T;
        /* Cosine similarity matrix C = Q_unit @ K_unit^T via AVX2+FMA GEMM */
        bcir_asm_avx2_mm_select_pool(NULL, 0, 1, T, T, hd, 1.0f, qh, kh, 0.0f, den);

        double rh = 0.05 + 0.935 * kv_sigmoid((double)c->rho[h]);
        float ah = (float)(1.0 + rh * rh);
        float bh = (float)(2.0 * rh);
        float omr2 = (float)((1.0 - rh) * (1.0 - rh));

        for (uint32_t i = 0; i < T; i++) {
            float *di  = den + (size_t)i * T;
            float *pri = pr  + (size_t)i * T;
            float sum = 0.0f;
            for (uint32_t j = 0; j <= i; j++) {
                float d_ij = ah - bh * di[j];
                if (d_ij < 1e-6f) d_ij = 1e-6f;
                di[j] = d_ij;
                float s = omr2 / d_ij;
                float s2 = s * s;
                float u = s2 * s2; /* exact p=4 harmonic Poisson kernel on B^8, ZERO expf! */
                pri[j] = u;
                sum += u;
            }
            float inv = 1.0f / sum;
            for (uint32_t j = 0; j <= i; j++) pri[j] *= inv;
            for (uint32_t j = i + 1u; j < T; j++) { pri[j] = 0.0f; di[j] = 1.0f; }
        }
        bcir_asm_avx2_mm_select_pool(NULL, 0, 0, T, hd, T, 1.0f, pr, vh, 0.0f, ch);
        for (uint32_t t = 0; t < T; t++) {
            memcpy(c->ctx + (((size_t)b * T + t) * H + h) * hd, ch + (size_t)t * hd, hd * sizeof(float));
        }
    }
    free(qh); free(kh); free(vh); free(ch);
}

typedef struct {
    const float *q_unit, *k_unit, *v, *probs, *p_den, *dctx, *rho;
    float *dq_unit, *dk_unit, *dv, *grho_per_b;
    uint32_t B, T, H, HKV, hd;
} kv_poisson_bwd_ctx_t;

static void kv_poisson_bwd_task(void *vctx, size_t task) {
    const kv_poisson_bwd_ctx_t *c = (const kv_poisson_bwd_ctx_t *)vctx;
    uint32_t b = (uint32_t)task;
    uint32_t T = c->T, H = c->H, HKV = c->HKV, hd = c->hd;
    uint32_t grp = H / HKV;
    float *qh  = (float *)malloc((size_t)T * hd * sizeof(float));
    float *kh  = (float *)malloc((size_t)T * hd * sizeof(float));
    float *vh  = (float *)malloc((size_t)T * hd * sizeof(float));
    float *dch = (float *)malloc((size_t)T * hd * sizeof(float));
    float *dqh = (float *)malloc((size_t)T * hd * sizeof(float));
    float *dkh = (float *)malloc((size_t)T * hd * sizeof(float));
    float *dvh = (float *)malloc((size_t)T * hd * sizeof(float));
    float *ds  = (float *)malloc((size_t)T * T * sizeof(float));

    for (uint32_t h = 0; h < H; h++) {
        uint32_t g = h / grp;
        for (uint32_t t = 0; t < T; t++) {
            memcpy(qh  + (size_t)t * hd, c->q_unit + (((size_t)b * T + t) * H + h) * hd, hd * sizeof(float));
            memcpy(kh  + (size_t)t * hd, c->k_unit + (((size_t)b * T + t) * HKV + g) * hd, hd * sizeof(float));
            memcpy(vh  + (size_t)t * hd, c->v      + (((size_t)b * T + t) * HKV + g) * hd, hd * sizeof(float));
            memcpy(dch + (size_t)t * hd, c->dctx   + (((size_t)b * T + t) * H + h) * hd, hd * sizeof(float));
        }
        const float *pr  = c->probs + ((size_t)b * H + h) * T * T;
        const float *den = c->p_den + ((size_t)b * H + h) * T * T;
        /* dV_h = P_h^T @ dC_h */
        bcir_asm_avx2_mm_select_pool(NULL, 1, 0, T, hd, T, 1.0f, pr, dch, 0.0f, dvh);
        for (uint32_t t = 0; t < T; t++) {
            float *dst = c->dv + (((size_t)b * T + t) * HKV + g) * hd;
            const float *src = dvh + (size_t)t * hd;
            for (uint32_t d0 = 0; d0 < hd; d0++) dst[d0] += src[d0];
        }
        /* dP_h = dC_h @ V_h^T */
        bcir_asm_avx2_mm_select_pool(NULL, 0, 1, T, T, hd, 1.0f, dch, vh, 0.0f, ds);

        double sig = kv_sigmoid((double)c->rho[h]);
        double rh = 0.05 + 0.935 * sig;
        double rh2_m1 = rh * rh - 1.0;
        double inv_rh = 1.0 / rh;
        double dr_h = 0.0;
        for (uint32_t i = 0; i < T; i++) {
            const float *pri = pr  + (size_t)i * T;
            const float *di  = den + (size_t)i * T;
            float *dsi = ds + (size_t)i * T;
            double dot_p = (double)kv_dot_avx2(pri, dsi, i + 1u);
            for (uint32_t j = 0; j <= i; j++) {
                double D = (double)di[j];
                double dD = -4.0 * (double)pri[j] * ((double)dsi[j] - dot_p) / D;
                dr_h += dD * ((rh2_m1 + D) * inv_rh);
                dsi[j] = (float)(-2.0 * rh * dD);
            }
            for (uint32_t j = i + 1u; j < T; j++) dsi[j] = 0.0f;
        }
        c->grho_per_b[(size_t)b * H + h] = (float)(dr_h * 0.935 * sig * (1.0 - sig));

        bcir_asm_avx2_mm_select_pool(NULL, 0, 0, T, hd, T, 1.0f, ds, kh, 0.0f, dqh);
        bcir_asm_avx2_mm_select_pool(NULL, 1, 0, T, hd, T, 1.0f, ds, qh, 0.0f, dkh);
        for (uint32_t t = 0; t < T; t++) {
            memcpy(c->dq_unit + (((size_t)b * T + t) * H + h) * hd, dqh + (size_t)t * hd, hd * sizeof(float));
            float *dst = c->dk_unit + (((size_t)b * T + t) * HKV + g) * hd;
            const float *src = dkh + (size_t)t * hd;
            for (uint32_t d0 = 0; d0 < hd; d0++) dst[d0] += src[d0];
        }
    }
    free(qh); free(kh); free(vh); free(dch); free(dqh); free(dkh); free(dvh); free(ds);
}

/* ---- 2-Core Parallel GEMM-Backed Causal / Stride-2 Attention (GQA, MLA, MTLA) ---- */
typedef struct {
    const float *q, *qr, *k, *kr, *v;
    float *probs, *ctx;
    uint32_t B, T, H, HKV, hd, dr;
    int is_mtla;
    float scale;
} kv_attn_fwd_ctx_t;

static void kv_attn_fwd_task(void *vctx, size_t task) {
    const kv_attn_fwd_ctx_t *c = (const kv_attn_fwd_ctx_t *)vctx;
    uint32_t b = (uint32_t)task;
    uint32_t T = c->T, H = c->H, HKV = c->HKV, hd = c->hd, dr = c->dr;
    uint32_t grp = H / HKV;
    float *qh = (float *)malloc((size_t)T * hd * sizeof(float));
    float *kh = (float *)malloc((size_t)T * hd * sizeof(float));
    float *vh = (float *)malloc((size_t)T * hd * sizeof(float));
    float *ch = (float *)malloc((size_t)T * hd * sizeof(float));
    float *qrh = dr ? (float *)malloc((size_t)T * dr * sizeof(float)) : NULL;
    const float *kr_b = dr ? (c->kr + (size_t)b * T * dr) : NULL;

    for (uint32_t h = 0; h < H; h++) {
        uint32_t g = h / grp;
        for (uint32_t t = 0; t < T; t++) {
            memcpy(qh + (size_t)t * hd, c->q + (((size_t)b * T + t) * H + h) * hd, hd * sizeof(float));
            memcpy(kh + (size_t)t * hd, c->k + (((size_t)b * T + t) * HKV + g) * hd, hd * sizeof(float));
            memcpy(vh + (size_t)t * hd, c->v + (((size_t)b * T + t) * HKV + g) * hd, hd * sizeof(float));
            if (dr) memcpy(qrh + (size_t)t * dr, c->qr + (((size_t)b * T + t) * H + h) * dr, dr * sizeof(float));
        }
        float *pr = c->probs + ((size_t)b * H + h) * T * T;
        /* S = scale * (Q_h @ K_g^T + Q_r @ K_r^T) via Haswell AVX2+FMA assembly GEMM! */
        bcir_asm_avx2_mm_select_pool(NULL, 0, 1, T, T, hd, c->scale, qh, kh, 0.0f, pr);
        if (dr) {
            bcir_asm_avx2_mm_select_pool(NULL, 0, 1, T, T, dr, c->scale, qrh, kr_b, 1.0f, pr);
        }
        for (uint32_t i = 0; i < T; i++) {
            float *pri = pr + (size_t)i * T;
            float mx = -1e30f;
            if (!c->is_mtla) {
                for (uint32_t j = 0; j <= i; j++) if (pri[j] > mx) mx = pri[j];
                float sum = 0.0f;
                for (uint32_t j = 0; j <= i; j++) { pri[j] = expf(pri[j] - mx); sum += pri[j]; }
                float inv = 1.0f / sum;
                for (uint32_t j = 0; j <= i; j++) pri[j] *= inv;
                for (uint32_t j = i + 1; j < T; j++) pri[j] = 0.0f;
            } else {
                for (uint32_t j = 0; j <= i; j++) {
                    if (j < i && ((j & 1u) == 0u)) continue;
                    if (pri[j] > mx) mx = pri[j];
                }
                float sum = 0.0f;
                for (uint32_t j = 0; j < T; j++) {
                    if (j <= i && (j == i || ((j & 1u) == 1u))) {
                        pri[j] = expf(pri[j] - mx); sum += pri[j];
                    } else {
                        pri[j] = 0.0f;
                    }
                }
                float inv = 1.0f / sum;
                for (uint32_t j = 0; j <= i; j++) pri[j] *= inv;
            }
        }
        /* C_h = P_h @ V_g via Haswell AVX2+FMA assembly GEMM! */
        bcir_asm_avx2_mm_select_pool(NULL, 0, 0, T, hd, T, 1.0f, pr, vh, 0.0f, ch);
        for (uint32_t t = 0; t < T; t++) {
            memcpy(c->ctx + (((size_t)b * T + t) * H + h) * hd, ch + (size_t)t * hd, hd * sizeof(float));
        }
    }
    free(qh); free(kh); free(vh); free(ch); free(qrh);
}

typedef struct {
    const float *q, *qr, *k, *kr, *v, *probs, *dctx;
    float *dq, *dqr, *dk, *dkr, *dv;
    uint32_t B, T, H, HKV, hd, dr;
    int is_mtla;
    float scale;
} kv_attn_bwd_ctx_t;

static void kv_attn_bwd_task(void *vctx, size_t task) {
    const kv_attn_bwd_ctx_t *c = (const kv_attn_bwd_ctx_t *)vctx;
    uint32_t b = (uint32_t)task;
    uint32_t T = c->T, H = c->H, HKV = c->HKV, hd = c->hd, dr = c->dr;
    uint32_t grp = H / HKV;
    float *qh  = (float *)malloc((size_t)T * hd * sizeof(float));
    float *kh  = (float *)malloc((size_t)T * hd * sizeof(float));
    float *vh  = (float *)malloc((size_t)T * hd * sizeof(float));
    float *dch = (float *)malloc((size_t)T * hd * sizeof(float));
    float *dqh = (float *)malloc((size_t)T * hd * sizeof(float));
    float *dkh = (float *)malloc((size_t)T * hd * sizeof(float));
    float *dvh = (float *)malloc((size_t)T * hd * sizeof(float));
    float *ds  = (float *)malloc((size_t)T * T * sizeof(float));
    float *qrh  = dr ? (float *)malloc((size_t)T * dr * sizeof(float)) : NULL;
    float *dqrh = dr ? (float *)malloc((size_t)T * dr * sizeof(float)) : NULL;
    float *dkrb = dr ? (float *)calloc((size_t)T * dr, sizeof(float)) : NULL;
    const float *kr_b = dr ? (c->kr + (size_t)b * T * dr) : NULL;

    for (uint32_t h = 0; h < H; h++) {
        uint32_t g = h / grp;
        for (uint32_t t = 0; t < T; t++) {
            memcpy(qh  + (size_t)t * hd, c->q    + (((size_t)b * T + t) * H + h) * hd, hd * sizeof(float));
            memcpy(kh  + (size_t)t * hd, c->k    + (((size_t)b * T + t) * HKV + g) * hd, hd * sizeof(float));
            memcpy(vh  + (size_t)t * hd, c->v    + (((size_t)b * T + t) * HKV + g) * hd, hd * sizeof(float));
            memcpy(dch + (size_t)t * hd, c->dctx + (((size_t)b * T + t) * H + h) * hd, hd * sizeof(float));
            if (dr) memcpy(qrh + (size_t)t * dr, c->qr + (((size_t)b * T + t) * H + h) * dr, dr * sizeof(float));
        }
        const float *pr = c->probs + ((size_t)b * H + h) * T * T;
        /* dV_h = P_h^T @ dC_h */
        bcir_asm_avx2_mm_select_pool(NULL, 1, 0, T, hd, T, 1.0f, pr, dch, 0.0f, dvh);
        for (uint32_t t = 0; t < T; t++) {
            float *dst = c->dv + (((size_t)b * T + t) * HKV + g) * hd;
            const float *src = dvh + (size_t)t * hd;
            for (uint32_t d0 = 0; d0 < hd; d0++) dst[d0] += src[d0];
        }
        /* dP_h = dC_h @ V_h^T */
        bcir_asm_avx2_mm_select_pool(NULL, 0, 1, T, T, hd, 1.0f, dch, vh, 0.0f, ds);
        /* Softmax backward in-place: dS = P * (dP - rowdot(P, dP)) * scale */
        for (uint32_t i = 0; i < T; i++) {
            const float *pri = pr + (size_t)i * T;
            float *dsi = ds + (size_t)i * T;
            float dot_p = kv_dot_avx2(pri, dsi, i + 1u);
            for (uint32_t j = 0; j <= i; j++) dsi[j] = pri[j] * (dsi[j] - dot_p) * c->scale;
            for (uint32_t j = i + 1u; j < T; j++) dsi[j] = 0.0f;
        }
        /* dQ_h = dS @ K_h, dK_h = dS^T @ Q_h */
        bcir_asm_avx2_mm_select_pool(NULL, 0, 0, T, hd, T, 1.0f, ds, kh, 0.0f, dqh);
        bcir_asm_avx2_mm_select_pool(NULL, 1, 0, T, hd, T, 1.0f, ds, qh, 0.0f, dkh);
        for (uint32_t t = 0; t < T; t++) {
            memcpy(c->dq + (((size_t)b * T + t) * H + h) * hd, dqh + (size_t)t * hd, hd * sizeof(float));
            float *dst = c->dk + (((size_t)b * T + t) * HKV + g) * hd;
            const float *src = dkh + (size_t)t * hd;
            for (uint32_t d0 = 0; d0 < hd; d0++) dst[d0] += src[d0];
        }
        if (dr) {
            bcir_asm_avx2_mm_select_pool(NULL, 0, 0, T, dr, T, 1.0f, ds, kr_b, 0.0f, dqrh);
            bcir_asm_avx2_mm_select_pool(NULL, 1, 0, T, dr, T, 1.0f, ds, qrh,  1.0f, dkrb);
            for (uint32_t t = 0; t < T; t++) {
                memcpy(c->dqr + (((size_t)b * T + t) * H + h) * dr, dqrh + (size_t)t * dr, dr * sizeof(float));
            }
        }
    }
    if (dr) memcpy(c->dkr + (size_t)b * T * dr, dkrb, (size_t)T * dr * sizeof(float));
    free(qh); free(kh); free(vh); free(dch); free(dqh); free(dkh); free(dvh); free(ds);
    free(qrh); free(dqrh); free(dkrb);
}

/* ---- 2-Core Parallel AVX2 MPK Forward & Backward (0-bit 1T==2T deterministic) ---- */
typedef struct {
    const float *q, *k, *v, *r_pre, *mpk_u, *mpk_qn, *mpk_p0;
    float *raw_y;
    uint32_t T;
    size_t H, S, hd;
} kv_mpk_fwd_ctx_t;

static void kv_mpk_fwd_task(void *vctx, size_t task) {
    const kv_mpk_fwd_ctx_t *c = (const kv_mpk_fwd_ctx_t *)vctx;
    uint32_t b = (uint32_t)task;
    uint32_t T = c->T;
    size_t H = c->H, S = c->S, hd = c->hd;
    float inv_s = 1.0f / sqrtf((float)hd);
    float *M = (float *)malloc(S * hd * sizeof(float));
    double Pv[64], al[64], rw[64];
    for (size_t h = 0; h < H; h++) {
        memset(M, 0, S * hd * sizeof(float));
        double Qv = kv_softplus((double)c->mpk_qn[h]);
        double P0v = kv_softplus((double)c->mpk_p0[h]);
        for (size_t j = 0; j < S; j++) Pv[j] = P0v;
        const float *uh = c->mpk_u + h * S * hd;
        for (uint32_t t = 0; t < T; t++) {
            size_t row = (size_t)b * T + t;
            const float *qt = c->q + (row * H + h) * hd;
            const float *kt = c->k + (row * H + h) * hd;
            const float *vt = c->v + (row * H + h) * hd;
            double Rt = kv_softplus((double)c->r_pre[row * H + h]) + 1e-4;
            double mx = -1e300, rmx = -1e300;
            for (size_t j = 0; j < S; j++) {
                const float *uj = uh + j * hd;
                al[j] = (double)kv_dot_avx2(kt, uj, (uint32_t)hd) * (double)inv_s;
                rw[j] = (double)kv_dot_avx2(qt, uj, (uint32_t)hd) * (double)inv_s;
                if (al[j] > mx) mx = al[j];
                if (rw[j] > rmx) rmx = rw[j];
            }
            double za = 0.0, zr = 0.0;
            for (size_t j = 0; j < S; j++) {
                al[j] = exp(al[j] - mx); za += al[j];
                rw[j] = exp(rw[j] - rmx); zr += rw[j];
            }
            double inv_za = 1.0 / za, inv_zr = 1.0 / zr;
            float *yt = c->raw_y + (row * H + h) * hd;
            memset(yt, 0, hd * sizeof(float));
            for (size_t j = 0; j < S; j++) {
                double aj = al[j] * inv_za;
                double rj = rw[j] * inv_zr;
                double pb = Pv[j] + Qv;
                double kj = (aj * pb) / (aj * pb + Rt);
                Pv[j] = (1.0 - kj) * pb;
                float *mj = M + j * hd;
                float fk = (float)kj, fr = (float)rj;
                uint32_t ci = 0;
                __m256 vk = _mm256_set1_ps(fk), vr = _mm256_set1_ps(fr);
                for (; ci + 8 <= hd; ci += 8) {
                    __m256 vm = _mm256_loadu_ps(mj + ci);
                    __m256 vv = _mm256_loadu_ps(vt + ci);
                    vm = _mm256_fmadd_ps(vk, _mm256_sub_ps(vv, vm), vm);
                    _mm256_storeu_ps(mj + ci, vm);
                    _mm256_storeu_ps(yt + ci, _mm256_fmadd_ps(vr, vm, _mm256_loadu_ps(yt + ci)));
                }
                for (; ci < hd; ci++) {
                    mj[ci] += fk * (vt[ci] - mj[ci]);
                    yt[ci] += fr * mj[ci];
                }
            }
        }
    }
    free(M);
}

typedef struct {
    const float *q, *k, *v, *r_pre, *draw_y, *mpk_u, *mpk_qn, *mpk_p0;
    float *dq, *dk, *dv, *dr_pre;
    float *gu_per_b, *gbr_per_b, *gqn_per_b, *gp0_per_b;
    uint32_t T;
    size_t H, S, hd;
} kv_mpk_bwd_ctx_t;

static void kv_mpk_bwd_task(void *vctx, size_t task) {
    const kv_mpk_bwd_ctx_t *c = (const kv_mpk_bwd_ctx_t *)vctx;
    uint32_t b = (uint32_t)task;
    uint32_t T = c->T;
    size_t H = c->H, S = c->S, hd = c->hd;
    float inv_s = 1.0f / sqrtf((float)hd);

    float  *M_hist  = (float *)malloc((size_t)(T + 1) * S * hd * sizeof(float));
    double *Pb_hist = (double *)malloc((size_t)T * S * sizeof(double));
    double *K_hist  = (double *)malloc((size_t)T * S * sizeof(double));
    double *al_hist = (double *)malloc((size_t)T * S * sizeof(double));
    double *rw_hist = (double *)malloc((size_t)T * S * sizeof(double));
    float  *dM      = (float *)malloc(S * hd * sizeof(float));
    double *dP      = (double *)malloc(S * sizeof(double));

    float *gu_b  = c->gu_per_b  + (size_t)b * H * S * hd;
    float *gbr_b = c->gbr_per_b + (size_t)b * H;
    float *gqn_b = c->gqn_per_b + (size_t)b * H;
    float *gp0_b = c->gp0_per_b + (size_t)b * H;

    for (size_t h = 0; h < H; h++) {
        double Qv  = kv_softplus((double)c->mpk_qn[h]);
        double P0v = kv_softplus((double)c->mpk_p0[h]);
        const float *uh = c->mpk_u + h * S * hd;
        float *guh = gu_b + h * S * hd;

        /* Replay forward for (b, h) using AVX2 for M_hist */
        memset(M_hist, 0, S * hd * sizeof(float));
        double Pv[64];
        for (size_t j = 0; j < S; j++) Pv[j] = P0v;
        for (uint32_t t = 0; t < T; t++) {
            size_t row = (size_t)b * T + t;
            const float *qt = c->q + (row * H + h) * hd;
            const float *kt = c->k + (row * H + h) * hd;
            const float *vt = c->v + (row * H + h) * hd;
            double Rt = kv_softplus((double)c->r_pre[row * H + h]) + 1e-4;
            double *al = al_hist + (size_t)t * S;
            double *rw = rw_hist + (size_t)t * S;
            double *Pb = Pb_hist + (size_t)t * S;
            double *Kg = K_hist  + (size_t)t * S;
            double mx = -1e300, rmx = -1e300;
            for (size_t j = 0; j < S; j++) {
                al[j] = (double)kv_dot_avx2(kt, uh + j * hd, (uint32_t)hd) * (double)inv_s;
                rw[j] = (double)kv_dot_avx2(qt, uh + j * hd, (uint32_t)hd) * (double)inv_s;
                if (al[j] > mx) mx = al[j];
                if (rw[j] > rmx) rmx = rw[j];
            }
            double za = 0.0, zr = 0.0;
            for (size_t j = 0; j < S; j++) {
                al[j] = exp(al[j] - mx); za += al[j];
                rw[j] = exp(rw[j] - rmx); zr += rw[j];
            }
            double inv_za = 1.0 / za, inv_zr = 1.0 / zr;
            for (size_t j = 0; j < S; j++) { al[j] *= inv_za; rw[j] *= inv_zr; }
            const float *Mprev = M_hist + (size_t)t * S * hd;
            float *Mcur = M_hist + (size_t)(t + 1) * S * hd;
            for (size_t j = 0; j < S; j++) {
                Pb[j] = Pv[j] + Qv;
                Kg[j] = (al[j] * Pb[j]) / (al[j] * Pb[j] + Rt);
                Pv[j] = (1.0 - Kg[j]) * Pb[j];
                float fk = (float)Kg[j];
                const float *mp = Mprev + j * hd;
                float *mc = Mcur + j * hd;
                __m256 vk = _mm256_set1_ps(fk);
                size_t ci = 0;
                for (; ci + 8 <= hd; ci += 8) {
                    __m256 vm = _mm256_loadu_ps(mp + ci);
                    __m256 vv = _mm256_loadu_ps(vt + ci);
                    _mm256_storeu_ps(mc + ci, _mm256_fmadd_ps(vk, _mm256_sub_ps(vv, vm), vm));
                }
                for (; ci < hd; ci++) mc[ci] = mp[ci] + fk * (vt[ci] - mp[ci]);
            }
        }

        /* Reverse pass t = T-1 .. 0 with AVX2 vectorization of slot-dim loops */
        memset(dM, 0, S * hd * sizeof(float));
        memset(dP, 0, S * sizeof(double));
        double dQ_acc = 0.0;
        for (int t = (int)T - 1; t >= 0; t--) {
            size_t row = (size_t)b * T + (size_t)t;
            const float *qt = c->q + (row * H + h) * hd;
            const float *kt = c->k + (row * H + h) * hd;
            const float *vt = c->v + (row * H + h) * hd;
            const float *dy = c->draw_y + (row * H + h) * hd;
            float *dqt = c->dq + (row * H + h) * hd;
            float *dkt = c->dk + (row * H + h) * hd;
            float *dvt = c->dv + (row * H + h) * hd;
            double rpre = (double)c->r_pre[row * H + h];
            double Rt = kv_softplus(rpre) + 1e-4;
            const double *al = al_hist + (size_t)t * S;
            const double *rw = rw_hist + (size_t)t * S;
            const double *Pb = Pb_hist + (size_t)t * S;
            const double *Kg = K_hist  + (size_t)t * S;
            const float *Mprev = M_hist + (size_t)t * S * hd;
            const float *Mcur  = M_hist + (size_t)(t + 1) * S * hd;

            double dr_v[64], dot_r = 0.0;
            for (size_t j = 0; j < S; j++) {
                const float *mc = Mcur + j * hd;
                float *dmj = dM + j * hd;
                float fr = (float)rw[j];
                __m256 vfr = _mm256_set1_ps(fr);
                __m256 vs = _mm256_setzero_ps();
                size_t ci = 0;
                for (; ci + 8 <= hd; ci += 8) {
                    __m256 vdy = _mm256_loadu_ps(dy + ci);
                    __m256 vmc = _mm256_loadu_ps(mc + ci);
                    vs = _mm256_fmadd_ps(vdy, vmc, vs);
                    _mm256_storeu_ps(dmj + ci, _mm256_fmadd_ps(vfr, vdy, _mm256_loadu_ps(dmj + ci)));
                }
                double s = (double)kv_hsum256(vs);
                for (; ci < hd; ci++) {
                    s += (double)dy[ci] * (double)mc[ci];
                    dmj[ci] += fr * dy[ci];
                }
                dr_v[j] = s;
                dot_r += rw[j] * s;
            }
            for (size_t j = 0; j < S; j++) {
                float ds = (float)(rw[j] * (dr_v[j] - dot_r) * (double)inv_s);
                kv_axpy_avx2(dqt, ds, uh + j * hd, (uint32_t)hd);
                kv_axpy_avx2(guh + j * hd, ds, qt, (uint32_t)hd);
            }

            double d_al[64], dot_a = 0.0, dRt = 0.0;
            for (size_t j = 0; j < S; j++) {
                double dKj = -dP[j] * Pb[j];
                double kj = Kg[j], omk = 1.0 - kj;
                float fk = (float)kj, fomk = (float)omk;
                const float *mp = Mprev + j * hd;
                float *dmj = dM + j * hd;
                __m256 vfk = _mm256_set1_ps(fk), vfomk = _mm256_set1_ps(fomk);
                __m256 vdk = _mm256_setzero_ps();
                size_t ci = 0;
                for (; ci + 8 <= hd; ci += 8) {
                    __m256 vdm = _mm256_loadu_ps(dmj + ci);
                    __m256 vv  = _mm256_loadu_ps(vt + ci);
                    __m256 vmp = _mm256_loadu_ps(mp + ci);
                    vdk = _mm256_fmadd_ps(vdm, _mm256_sub_ps(vv, vmp), vdk);
                    _mm256_storeu_ps(dvt + ci, _mm256_fmadd_ps(vfk, vdm, _mm256_loadu_ps(dvt + ci)));
                    _mm256_storeu_ps(dmj + ci, _mm256_mul_ps(vfomk, vdm));
                }
                dKj += (double)kv_hsum256(vdk);
                for (; ci < hd; ci++) {
                    float dm = dmj[ci];
                    dKj += (double)dm * ((double)vt[ci] - (double)mp[ci]);
                    dvt[ci] += fk * dm;
                    dmj[ci] = fomk * dm;
                }
                double aPb = al[j] * Pb[j];
                double denom = aPb + Rt;
                double d_aPb = dKj * Rt / (denom * denom);
                dRt += -dKj * aPb / (denom * denom);
                d_al[j] = d_aPb * Pb[j];
                dot_a += al[j] * d_al[j];
                double dPb = dP[j] * omk + d_aPb * al[j];
                dQ_acc += dPb;
                dP[j] = dPb;
            }
            for (size_t j = 0; j < S; j++) {
                float ds = (float)(al[j] * (d_al[j] - dot_a) * (double)inv_s);
                kv_axpy_avx2(dkt, ds, uh + j * hd, (uint32_t)hd);
                kv_axpy_avx2(guh + j * hd, ds, kt, (uint32_t)hd);
            }
            double dr_pre_v = dRt * kv_sigmoid(rpre);
            c->dr_pre[row * H + h] = (float)dr_pre_v;
            gbr_b[h] += (float)dr_pre_v;
        }
        gqn_b[h] += (float)(dQ_acc * kv_sigmoid((double)c->mpk_qn[h]));
        double dP0_acc = 0.0;
        for (size_t j = 0; j < S; j++) dP0_acc += dP[j];
        gp0_b[h] += (float)(dP0_acc * kv_sigmoid((double)c->mpk_p0[h]));
    }
    free(M_hist); free(Pb_hist); free(K_hist); free(al_hist); free(rw_hist);
    free(dM); free(dP);
}

/* ---- Forward for one layer's mixer ---- */
static void mixer_forward(const kv_model *m, uint32_t l, kv_layer_act *a,
                          uint32_t B, uint32_t T, float *out) {
    const kv_layer_off *lo = &m->lo[l];
    const float *P = m->params;
    size_t N = (size_t)B * T, d = m->cfg.d;

    if (lo->mix == KV_MIX_GQA) {
        size_t kv_dim = (size_t)lo->kv_heads * lo->hd;
        kv_gemm(m->pool, 0, 1, N, d, d, 1.0f, a->xn, P + lo->wq, 0.0f, a->q);
        kv_gemm(m->pool, 0, 1, N, kv_dim, d, 1.0f, a->xn, P + lo->wk, 0.0f, a->k);
        kv_gemm(m->pool, 0, 1, N, kv_dim, d, 1.0f, a->xn, P + lo->wv, 0.0f, a->v);
        kv_rope_apply(a->q, B, T, lo->heads, lo->hd, 0, m->cfg.rope_base, 0);
        kv_rope_apply(a->k, B, T, lo->kv_heads, lo->hd, 0, m->cfg.rope_base, 0);

        kv_attn_fwd_ctx_t actx = {
            a->q, NULL, a->k, NULL, a->v, a->probs, a->ctx,
            B, T, lo->heads, lo->kv_heads, lo->hd, 0u, 0, 1.0f / sqrtf((float)lo->hd)
        };
        bcir_tensor_pool_run(m->pool, kv_attn_fwd_task, &actx, B);
        kv_gemm(m->pool, 0, 1, N, d, d, 1.0f, a->ctx, P + lo->wo, 0.0f, out);
    } else if (lo->mix == KV_MIX_MLA_ABS || lo->mix == KV_MIX_MTLA_S2) {
        size_t dc = lo->dc, dr = lo->dr, H = lo->heads, hd = lo->hd;
        kv_gemm(m->pool, 0, 1, N, d, d, 1.0f, a->xn, P + lo->wq, 0.0f, a->q);
        kv_gemm(m->pool, 0, 1, N, H * dr, d, 1.0f, a->xn, P + lo->wq_rope, 0.0f, a->q_rope);
        kv_gemm(m->pool, 0, 1, N, dc, d, 1.0f, a->xn, P + lo->w_dkv, 0.0f, a->c_raw);
        kv_rmsnorm_fwd(a->c_raw, P + lo->kv_norm, a->c_norm, NULL, N, dc, m->cfg.rms_eps);
        kv_gemm(m->pool, 0, 1, N, dr, d, 1.0f, a->xn, P + lo->w_kr, 0.0f, a->k_rope);
        kv_rope_apply(a->q_rope, B, T, (uint32_t)H, (uint32_t)dr, 0, m->cfg.rope_base, 0);
        kv_rope_apply(a->k_rope, B, T, 1, (uint32_t)dr, 0, m->cfg.rope_base, 0);

        const float *c_src = a->c_norm;
        if (lo->mix == KV_MIX_MTLA_S2) {
            const float *w0 = P + lo->mtla_w0, *w1 = P + lo->mtla_w1;
            float b0 = P[lo->mtla_b0], b1 = P[lo->mtla_b1];
            for (uint32_t b = 0; b < B; b++) {
                for (uint32_t t = 0; t < T; t++) {
                    size_t row = (size_t)b * T + t;
                    const float *ct = a->c_norm + row * dc;
                    float *ch = a->c_hat + row * dc;
                    if ((t & 1u) == 0u) {
                        float lg = kv_dot_avx2(ct, w0, (uint32_t)dc) + b0;
                        float al = (float)kv_sigmoid(lg);
                        a->mtla_a[row] = al;
                        for (size_t c = 0; c < dc; c++) ch[c] = al * ct[c];
                    } else {
                        float lg = kv_dot_avx2(ct, w1, (uint32_t)dc) + b1;
                        float al = (float)kv_sigmoid(lg);
                        a->mtla_a[row] = al;
                        const float *ch_prev = a->c_hat + (row - 1u) * dc;
                        for (size_t c = 0; c < dc; c++) ch[c] = ch_prev[c] + al * ct[c];
                    }
                }
            }
            c_src = a->c_hat;
        }
        kv_gemm(m->pool, 0, 1, N, d, dc, 1.0f, c_src, P + lo->w_uk, 0.0f, a->k);
        kv_gemm(m->pool, 0, 1, N, d, dc, 1.0f, c_src, P + lo->w_uv, 0.0f, a->v);

        kv_attn_fwd_ctx_t actx = {
            a->q, a->q_rope, a->k, a->k_rope, a->v, a->probs, a->ctx,
            B, T, (uint32_t)H, (uint32_t)H, (uint32_t)hd, (uint32_t)dr,
            (lo->mix == KV_MIX_MTLA_S2), 1.0f / sqrtf((float)(hd + dr))
        };
        bcir_tensor_pool_run(m->pool, kv_attn_fwd_task, &actx, B);
        kv_gemm(m->pool, 0, 1, N, d, d, 1.0f, a->ctx, P + lo->wo, 0.0f, out);
    } else if (lo->mix == KV_MIX_MPK32) {
        size_t H = lo->heads, S = lo->slots, hd = lo->hd;
        kv_gemm(m->pool, 0, 1, N, d, d, 1.0f, a->xn, P + lo->wq, 0.0f, a->q);
        kv_gemm(m->pool, 0, 1, N, d, d, 1.0f, a->xn, P + lo->wk, 0.0f, a->k);
        kv_gemm(m->pool, 0, 1, N, d, d, 1.0f, a->xn, P + lo->wv, 0.0f, a->v);
        kv_gemm(m->pool, 0, 1, N, H, d, 1.0f, a->xn, P + lo->mpk_wr, 0.0f, a->mpk_r_pre);
        for (size_t n = 0; n < N; n++) {
            for (size_t h = 0; h < H; h++) a->mpk_r_pre[n * H + h] += P[lo->mpk_br + h];
        }
        kv_mpk_fwd_ctx_t mctx = {
            a->q, a->k, a->v, a->mpk_r_pre, P + lo->mpk_u, P + lo->mpk_qn, P + lo->mpk_p0,
            a->mpk_raw_y, T, H, S, hd
        };
        bcir_tensor_pool_run(m->pool, kv_mpk_fwd_task, &mctx, B);
        kv_rmsnorm_fwd(a->mpk_raw_y, P + lo->mpk_onorm, a->ctx, NULL, N * H, hd, m->cfg.rms_eps);
        kv_gemm(m->pool, 0, 1, N, d, d, 1.0f, a->ctx, P + lo->wo, 0.0f, out);
    } else if (lo->mix == KV_MIX_WEDGE) {
        size_t R = lo->wrank, BIV = lo->wbiv;
        kv_gemm(m->pool, 0, 1, N, R, d, 1.0f, a->xn, P + lo->wedge_wz, 0.0f, a->w_z);
        double pref[64];
        for (uint32_t b = 0; b < B; b++) {
            memset(pref, 0, R * sizeof(double));
            for (uint32_t t = 0; t < T; t++) {
                size_t row = (size_t)b * T + t;
                const float *zt = a->w_z + row * R;
                float *vt = a->w_v + row * R;
                float *pt = a->w_p + row * BIV;
                float *ct = a->w_c + row * R;
                if (t == 0) {
                    memset(vt, 0, R * sizeof(float));
                } else {
                    double inv_st = 1.0 / sqrt((double)t);
                    for (size_t r = 0; r < R; r++) vt[r] = (float)(pref[r] * inv_st);
                }
                for (size_t r = 0; r < R; r++) pref[r] += (double)zt[r];

                double nw2 = 0.0;
                size_t idx = 0;
                for (size_t i = 0; i < R; i++) {
                    for (size_t j = i + 1; j < R; j++) {
                        double wv = (double)zt[i] * (double)vt[j] - (double)zt[j] * (double)vt[i];
                        pt[idx++] = (float)wv;
                        nw2 += wv * wv;
                    }
                }
                float nw = (float)sqrt(nw2);
                float dw = (nw > 1e-6f) ? nw : 1e-6f;
                a->w_nw[row] = nw;
                float inv_dw = 1.0f / dw;
                for (size_t k = 0; k < BIV; k++) pt[k] *= inv_dw;

                double nz2 = 0.0;
                for (size_t r = 0; r < R; r++) nz2 += (double)zt[r] * (double)zt[r];
                float nz = (float)sqrt(nz2);
                float dz = (nz > 1e-6f) ? nz : 1e-6f;
                a->w_nz[row] = nz;
                float inv_dz = 1.0f / dz;
                float qt[64];
                for (size_t r = 0; r < R; r++) { qt[r] = zt[r] * inv_dz; ct[r] = 0.0f; }

                idx = 0;
                for (size_t i = 0; i < R; i++) {
                    for (size_t j = i + 1; j < R; j++) {
                        float pij = pt[idx++];
                        ct[j] += qt[i] * pij;
                        ct[i] -= qt[j] * pij;
                    }
                }
            }
        }
        kv_gemm(m->pool, 0, 1, N, d, BIV, 1.0f, a->w_p, P + lo->wedge_wp, 0.0f, a->w_g);
        kv_gemm(m->pool, 0, 1, N, d, R,   1.0f, a->w_c, P + lo->wedge_wc, 1.0f, a->w_g);
        kv_gemm(m->pool, 0, 1, N, d, d,   1.0f, a->xn,  P + lo->wedge_wa, 0.0f, a->w_a);
        kv_gemm(m->pool, 0, 1, N, d, d,   1.0f, a->w_g, P + lo->wedge_wb, 1.0f, a->w_a);
        for (size_t i = 0; i < N * d; i++) {
            float al = (float)kv_sigmoid((double)a->w_a[i]);
            a->w_a[i] = al;
            a->ctx[i] = al * a->xn[i] + (1.0f - al) * a->w_g[i];
        }
        kv_gemm(m->pool, 0, 1, N, d, d, 1.0f, a->ctx, P + lo->wo, 0.0f, out);
    } else if (lo->mix == KV_MIX_POISSON_GQA) {
        size_t kv_dim = (size_t)lo->kv_heads * lo->hd;
        kv_gemm(m->pool, 0, 1, N, d, d, 1.0f, a->xn, P + lo->wq, 0.0f, a->q);
        kv_gemm(m->pool, 0, 1, N, kv_dim, d, 1.0f, a->xn, P + lo->wk, 0.0f, a->k);
        kv_gemm(m->pool, 0, 1, N, kv_dim, d, 1.0f, a->xn, P + lo->wv, 0.0f, a->v);
        kv_rope_apply(a->q, B, T, lo->heads, lo->hd, 0, m->cfg.rope_base, 0);
        kv_rope_apply(a->k, B, T, lo->kv_heads, lo->hd, 0, m->cfg.rope_base, 0);

        /* Normalize q and k onto unit sphere S^(hd-1) */
        size_t n_qh = N * lo->heads, n_kh = N * lo->kv_heads, hd = lo->hd;
        for (size_t r = 0; r < n_qh; r++) {
            const float *src = a->q + r * hd;
            float *dst = a->pq_unit + r * hd;
            double s2 = 1e-6;
            for (size_t c = 0; c < hd; c++) { double v = (double)src[c]; s2 += v * v; }
            float inv = (float)(1.0 / sqrt(s2));
            a->pq_invn[r] = inv;
            for (size_t c = 0; c < hd; c++) dst[c] = src[c] * inv;
        }
        for (size_t r = 0; r < n_kh; r++) {
            const float *src = a->k + r * hd;
            float *dst = a->pk_unit + r * hd;
            double s2 = 1e-6;
            for (size_t c = 0; c < hd; c++) { double v = (double)src[c]; s2 += v * v; }
            float inv = (float)(1.0 / sqrt(s2));
            a->pk_invn[r] = inv;
            for (size_t c = 0; c < hd; c++) dst[c] = src[c] * inv;
        }
        kv_poisson_fwd_ctx_t pctx = {
            a->pq_unit, a->pk_unit, a->v, P + lo->poisson_rho,
            a->probs, a->p_den, a->ctx,
            B, T, lo->heads, lo->kv_heads, lo->hd
        };
        bcir_tensor_pool_run(m->pool, kv_poisson_fwd_task, &pctx, B);
        kv_gemm(m->pool, 0, 1, N, d, d, 1.0f, a->ctx, P + lo->wo, 0.0f, out);
    } else if (lo->mix == KV_MIX_HARTLEY_POISSON) {
        kv_gemm(m->pool, 0, 1, N, d, d, 1.0f, a->xn, P + lo->dht_win, 0.0f, a->dht_in);
        memcpy(a->dht_xhat, a->dht_in, N * d * sizeof(float));
        for (size_t r = 0; r < N; r++) kv_dht_radix2(a->dht_xhat + r * d, (uint32_t)d);

        float lam[512], oml[512];
        const float *tau_p = P + lo->dht_tau;
        const float *gain_p = P + lo->dht_gain;
        size_t half = d >> 1u;
        for (size_t k = 0; k < d; k++) {
            size_t km = (k <= half) ? k : (d - k);
            double fw = 1.0 + (double)km / (double)half;
            double lv = exp(-kv_softplus((double)tau_p[k]) * fw);
            lam[k] = (float)lv;
            oml[k] = (float)(1.0 - lv);
        }
        for (uint32_t b = 0; b < B; b++) {
            for (uint32_t t = 0; t < T; t++) {
                size_t row = (size_t)b * T + t;
                const float *xh = a->dht_xhat + row * d;
                float *sc = a->dht_state_seq + row * d;
                float *yh = a->dht_yhat + row * d;
                if (t == 0) {
                    for (size_t k = 0; k < d; k++) {
                        float sv = oml[k] * xh[k];
                        sc[k] = sv;
                        yh[k] = gain_p[k] * sv;
                    }
                } else {
                    const float *sp = a->dht_state_seq + (row - 1u) * d;
                    for (size_t k = 0; k < d; k++) {
                        float sv = lam[k] * sp[k] + oml[k] * xh[k];
                        sc[k] = sv;
                        yh[k] = gain_p[k] * sv;
                    }
                }
            }
        }
        memcpy(a->ctx, a->dht_yhat, N * d * sizeof(float));
        for (size_t r = 0; r < N; r++) kv_dht_radix2(a->ctx + r * d, (uint32_t)d);
        kv_gemm(m->pool, 0, 1, N, d, d, 1.0f, a->ctx, P + lo->wo, 0.0f, out);
    }
}

/* ---- Exact Analytical Backward for one layer's mixer ---- */
static void mixer_backward(kv_model *m, uint32_t l, const kv_layer_act *a,
                           uint32_t B, uint32_t T, const float *dout, float *dxn) {
    const kv_layer_off *lo = &m->lo[l];
    const float *P = m->params;
    float *G = m->grads;
    size_t N = (size_t)B * T, d = m->cfg.d;

    float *dctx = (float *)calloc(N * d, sizeof(float));
    kv_gemm(m->pool, 0, 0, N, d, d, 1.0f, dout, P + lo->wo, 0.0f, dctx);
    kv_gemm(m->pool, 1, 0, d, d, N, 1.0f, dout, a->ctx, 1.0f, G + lo->wo);

    if (lo->mix == KV_MIX_GQA) {
        size_t kv_dim = (size_t)lo->kv_heads * lo->hd;
        float *dq = (float *)calloc(N * d, sizeof(float));
        float *dk = (float *)calloc(N * kv_dim, sizeof(float));
        float *dv = (float *)calloc(N * kv_dim, sizeof(float));
        kv_attn_bwd_ctx_t bctx = {
            a->q, NULL, a->k, NULL, a->v, a->probs, dctx,
            dq, NULL, dk, NULL, dv,
            B, T, lo->heads, lo->kv_heads, lo->hd, 0u, 0, 1.0f / sqrtf((float)lo->hd)
        };
        bcir_tensor_pool_run(m->pool, kv_attn_bwd_task, &bctx, B);
        kv_rope_apply(dq, B, T, lo->heads, lo->hd, 0, m->cfg.rope_base, 1);
        kv_rope_apply(dk, B, T, lo->kv_heads, lo->hd, 0, m->cfg.rope_base, 1);
        kv_gemm(m->pool, 0, 0, N, d, d,      1.0f, dq, P + lo->wq, 1.0f, dxn);
        kv_gemm(m->pool, 0, 0, N, d, kv_dim, 1.0f, dk, P + lo->wk, 1.0f, dxn);
        kv_gemm(m->pool, 0, 0, N, d, kv_dim, 1.0f, dv, P + lo->wv, 1.0f, dxn);
        kv_gemm(m->pool, 1, 0, d,      d, N, 1.0f, dq, a->xn, 1.0f, G + lo->wq);
        kv_gemm(m->pool, 1, 0, kv_dim, d, N, 1.0f, dk, a->xn, 1.0f, G + lo->wk);
        kv_gemm(m->pool, 1, 0, kv_dim, d, N, 1.0f, dv, a->xn, 1.0f, G + lo->wv);
        free(dq); free(dk); free(dv);
    } else if (lo->mix == KV_MIX_MLA_ABS || lo->mix == KV_MIX_MTLA_S2) {
        size_t dc = lo->dc, dr = lo->dr, H = lo->heads, hd = lo->hd;
        int is_mtla = (lo->mix == KV_MIX_MTLA_S2);
        float *dqn = (float *)calloc(N * d, sizeof(float));
        float *dqr = (float *)calloc(N * H * dr, sizeof(float));
        float *dkn = (float *)calloc(N * d, sizeof(float));
        float *dkr = (float *)calloc(N * dr, sizeof(float));
        float *dv  = (float *)calloc(N * d, sizeof(float));
        kv_attn_bwd_ctx_t bctx = {
            a->q, a->q_rope, a->k, a->k_rope, a->v, a->probs, dctx,
            dqn, dqr, dkn, dkr, dv,
            B, T, (uint32_t)H, (uint32_t)H, (uint32_t)hd, (uint32_t)dr,
            is_mtla, 1.0f / sqrtf((float)(hd + dr))
        };
        bcir_tensor_pool_run(m->pool, kv_attn_bwd_task, &bctx, B);
        kv_rope_apply(dqr, B, T, (uint32_t)H, (uint32_t)dr, 0, m->cfg.rope_base, 1);
        kv_rope_apply(dkr, B, T, 1, (uint32_t)dr, 0, m->cfg.rope_base, 1);

        const float *c_src = is_mtla ? a->c_hat : a->c_norm;
        float *dc_src = (float *)calloc(N * dc, sizeof(float));
        kv_gemm(m->pool, 0, 0, N, dc, d, 1.0f, dkn, P + lo->w_uk, 0.0f, dc_src);
        kv_gemm(m->pool, 0, 0, N, dc, d, 1.0f, dv,  P + lo->w_uv, 1.0f, dc_src);
        kv_gemm(m->pool, 1, 0, d, dc, N, 1.0f, dkn, c_src, 1.0f, G + lo->w_uk);
        kv_gemm(m->pool, 1, 0, d, dc, N, 1.0f, dv,  c_src, 1.0f, G + lo->w_uv);

        float *dc_norm = dc_src;
        float *dc_norm_buf = NULL;
        if (is_mtla) {
            dc_norm_buf = (float *)calloc(N * dc, sizeof(float));
            dc_norm = dc_norm_buf;
            const float *w0 = P + lo->mtla_w0, *w1 = P + lo->mtla_w1;
            float *gw0 = G + lo->mtla_w0, *gw1 = G + lo->mtla_w1;
            for (uint32_t b = 0; b < B; b++) {
                for (uint32_t t = 0; t < T; t += 2) {
                    size_t r0 = (size_t)b * T + t;
                    const float *c0 = a->c_norm + r0 * dc;
                    float al0 = a->mtla_a[r0];
                    float dch0[512];
                    const float *g0 = dc_src + r0 * dc;
                    if (t + 1 < T) {
                        size_t r1 = r0 + 1u;
                        const float *c1 = a->c_norm + r1 * dc;
                        const float *g1 = dc_src + r1 * dc;
                        float al1 = a->mtla_a[r1];
                        for (size_t c = 0; c < dc; c++) dch0[c] = g0[c] + g1[c];
                        /* odd slot r1 */
                        float d_al1 = kv_dot_avx2(g1, c1, (uint32_t)dc) * al1 * (1.0f - al1);
                        G[lo->mtla_b1] += d_al1;
                        kv_axpy_avx2(gw1, d_al1, c1, (uint32_t)dc);
                        float *dcn1 = dc_norm + r1 * dc;
                        for (size_t c = 0; c < dc; c++) dcn1[c] = g1[c] * al1 + d_al1 * w1[c];
                    } else {
                        for (size_t c = 0; c < dc; c++) dch0[c] = g0[c];
                    }
                    /* even slot r0 */
                    float d_al0 = kv_dot_avx2(dch0, c0, (uint32_t)dc) * al0 * (1.0f - al0);
                    G[lo->mtla_b0] += d_al0;
                    kv_axpy_avx2(gw0, d_al0, c0, (uint32_t)dc);
                    float *dcn0 = dc_norm + r0 * dc;
                    for (size_t c = 0; c < dc; c++) dcn0[c] = dch0[c] * al0 + d_al0 * w0[c];
                }
            }
        }
        float *dc_raw = (float *)calloc(N * dc, sizeof(float));
        kv_rmsnorm_bwd(a->c_raw, P + lo->kv_norm, dc_norm, dc_raw, G + lo->kv_norm, N, dc, m->cfg.rms_eps);

        kv_gemm(m->pool, 0, 0, N, d, d,      1.0f, dqn,    P + lo->wq,      1.0f, dxn);
        kv_gemm(m->pool, 0, 0, N, d, H * dr, 1.0f, dqr,    P + lo->wq_rope, 1.0f, dxn);
        kv_gemm(m->pool, 0, 0, N, d, dc,     1.0f, dc_raw, P + lo->w_dkv,   1.0f, dxn);
        kv_gemm(m->pool, 0, 0, N, d, dr,     1.0f, dkr,    P + lo->w_kr,    1.0f, dxn);

        kv_gemm(m->pool, 1, 0, d,      d, N, 1.0f, dqn,    a->xn, 1.0f, G + lo->wq);
        kv_gemm(m->pool, 1, 0, H * dr, d, N, 1.0f, dqr,    a->xn, 1.0f, G + lo->wq_rope);
        kv_gemm(m->pool, 1, 0, dc,     d, N, 1.0f, dc_raw, a->xn, 1.0f, G + lo->w_dkv);
        kv_gemm(m->pool, 1, 0, dr,     d, N, 1.0f, dkr,    a->xn, 1.0f, G + lo->w_kr);

        free(dqn); free(dqr); free(dkn); free(dkr); free(dv);
        free(dc_src); free(dc_norm_buf); free(dc_raw);
    } else if (lo->mix == KV_MIX_MPK32) {
        size_t H = lo->heads, S = lo->slots, hd = lo->hd;
        float *draw_y = (float *)calloc(N * d, sizeof(float));
        kv_rmsnorm_bwd(a->mpk_raw_y, P + lo->mpk_onorm, dctx, draw_y, G + lo->mpk_onorm, N * H, hd, m->cfg.rms_eps);

        float *dq = (float *)calloc(N * d, sizeof(float));
        float *dk = (float *)calloc(N * d, sizeof(float));
        float *dv = (float *)calloc(N * d, sizeof(float));
        float *dr_pre = (float *)calloc(N * H, sizeof(float));
        float *gu_per_b  = (float *)calloc((size_t)B * H * S * hd, sizeof(float));
        float *gbr_per_b = (float *)calloc((size_t)B * H, sizeof(float));
        float *gqn_per_b = (float *)calloc((size_t)B * H, sizeof(float));
        float *gp0_per_b = (float *)calloc((size_t)B * H, sizeof(float));

        kv_mpk_bwd_ctx_t bctx = {
            a->q, a->k, a->v, a->mpk_r_pre, draw_y, P + lo->mpk_u, P + lo->mpk_qn, P + lo->mpk_p0,
            dq, dk, dv, dr_pre, gu_per_b, gbr_per_b, gqn_per_b, gp0_per_b,
            T, H, S, hd
        };
        bcir_tensor_pool_run(m->pool, kv_mpk_bwd_task, &bctx, B);

        /* Strict b=0..B-1 deterministic reduction (1T == 2T 0-bit identical!) */
        for (uint32_t b = 0; b < B; b++) {
            const float *gu_b = gu_per_b + (size_t)b * H * S * hd;
            for (size_t i = 0; i < H * S * hd; i++) G[lo->mpk_u + i] += gu_b[i];
            for (size_t h = 0; h < H; h++) {
                G[lo->mpk_br + h] += gbr_per_b[(size_t)b * H + h];
                G[lo->mpk_qn + h] += gqn_per_b[(size_t)b * H + h];
                G[lo->mpk_p0 + h] += gp0_per_b[(size_t)b * H + h];
            }
        }
        kv_gemm(m->pool, 0, 0, N, d, d, 1.0f, dq,     P + lo->wq,     1.0f, dxn);
        kv_gemm(m->pool, 0, 0, N, d, d, 1.0f, dk,     P + lo->wk,     1.0f, dxn);
        kv_gemm(m->pool, 0, 0, N, d, d, 1.0f, dv,     P + lo->wv,     1.0f, dxn);
        kv_gemm(m->pool, 0, 0, N, d, H, 1.0f, dr_pre, P + lo->mpk_wr, 1.0f, dxn);
        kv_gemm(m->pool, 1, 0, d, d, N, 1.0f, dq,     a->xn, 1.0f, G + lo->wq);
        kv_gemm(m->pool, 1, 0, d, d, N, 1.0f, dk,     a->xn, 1.0f, G + lo->wk);
        kv_gemm(m->pool, 1, 0, d, d, N, 1.0f, dv,     a->xn, 1.0f, G + lo->wv);
        kv_gemm(m->pool, 1, 0, H, d, N, 1.0f, dr_pre, a->xn, 1.0f, G + lo->mpk_wr);

        free(draw_y); free(dq); free(dk); free(dv); free(dr_pre);
        free(gu_per_b); free(gbr_per_b); free(gqn_per_b); free(gp0_per_b);
    } else if (lo->mix == KV_MIX_WEDGE) {
        size_t R = lo->wrank, BIV = lo->wbiv;
        float *dg  = (float *)calloc(N * d, sizeof(float));
        float *da  = (float *)calloc(N * d, sizeof(float));
        float *dp  = (float *)calloc(N * BIV, sizeof(float));
        float *dc  = (float *)calloc(N * R, sizeof(float));
        float *dz  = (float *)calloc(N * R, sizeof(float));
        for (size_t i = 0; i < N * d; i++) {
            float al = a->w_a[i];
            float dy = dctx[i];
            dxn[i] += dy * al;
            dg[i]  += dy * (1.0f - al);
            da[i]   = dy * (a->xn[i] - a->w_g[i]) * al * (1.0f - al);
        }
        kv_gemm(m->pool, 0, 0, N, d, d, 1.0f, da, P + lo->wedge_wa, 1.0f, dxn);
        kv_gemm(m->pool, 0, 0, N, d, d, 1.0f, da, P + lo->wedge_wb, 1.0f, dg);
        kv_gemm(m->pool, 1, 0, d, d, N, 1.0f, da, a->xn,  1.0f, G + lo->wedge_wa);
        kv_gemm(m->pool, 1, 0, d, d, N, 1.0f, da, a->w_g, 1.0f, G + lo->wedge_wb);

        kv_gemm(m->pool, 0, 0, N, BIV, d, 1.0f, dg, P + lo->wedge_wp, 0.0f, dp);
        kv_gemm(m->pool, 0, 0, N, R,   d, 1.0f, dg, P + lo->wedge_wc, 0.0f, dc);
        kv_gemm(m->pool, 1, 0, d, BIV, N, 1.0f, dg, a->w_p, 1.0f, G + lo->wedge_wp);
        kv_gemm(m->pool, 1, 0, d, R,   N, 1.0f, dg, a->w_c, 1.0f, G + lo->wedge_wc);

        double dv_acc[64];
        for (uint32_t b = 0; b < B; b++) {
            memset(dv_acc, 0, R * sizeof(double));
            for (int t = (int)T - 1; t >= 0; t--) {
                size_t row = (size_t)b * T + (size_t)t;
                const float *zt = a->w_z + row * R;
                const float *vt = a->w_v + row * R;
                const float *pt = a->w_p + row * BIV;
                const float *dct = dc + row * R;
                float *dpt = dp + row * BIV;
                float *dzt = dz + row * R;

                /* Reverse prefix sum contribution from future tokens */
                for (size_t r = 0; r < R; r++) dzt[r] += (float)dv_acc[r];

                float nz = a->w_nz[row];
                float dz_den = (nz > 1e-6f) ? nz : 1e-6f;
                float inv_dz = 1.0f / dz_den;
                float qt[64], dqt[64];
                for (size_t r = 0; r < R; r++) { qt[r] = zt[r] * inv_dz; dqt[r] = 0.0f; }

                /* Backward through contraction c[j] += q[i]*p[ij], c[i] -= q[j]*p[ij] */
                size_t idx = 0;
                for (size_t i = 0; i < R; i++) {
                    for (size_t j = i + 1; j < R; j++) {
                        float pij = pt[idx];
                        dqt[i] += dct[j] * pij;
                        dqt[j] -= dct[i] * pij;
                        dpt[idx] += dct[j] * qt[i] - dct[i] * qt[j];
                        idx++;
                    }
                }
                /* Unit-norm backward on q = z / max(||z||, 1e-6) */
                if (nz > 1e-6f) {
                    double dot = 0.0;
                    for (size_t r = 0; r < R; r++) dot += (double)dqt[r] * (double)qt[r];
                    for (size_t r = 0; r < R; r++) dzt[r] += (float)(((double)dqt[r] - dot * (double)qt[r]) * (double)inv_dz);
                } else {
                    for (size_t r = 0; r < R; r++) dzt[r] += dqt[r] * inv_dz;
                }

                /* Unit-norm backward on p = w_raw / max(||w_raw||, 1e-6) */
                float nw = a->w_nw[row];
                float dw_den = (nw > 1e-6f) ? nw : 1e-6f;
                float inv_dw = 1.0f / dw_den;
                double dw_raw[512];
                if (nw > 1e-6f) {
                    double dot = 0.0;
                    for (size_t k = 0; k < BIV; k++) dot += (double)dpt[k] * (double)pt[k];
                    for (size_t k = 0; k < BIV; k++) dw_raw[k] = ((double)dpt[k] - dot * (double)pt[k]) * (double)inv_dw;
                } else {
                    for (size_t k = 0; k < BIV; k++) dw_raw[k] = (double)dpt[k] * (double)inv_dw;
                }

                /* Backward through w_raw[i,j] = z[i]*v[j] - z[j]*v[i] */
                double dvt[64];
                memset(dvt, 0, R * sizeof(double));
                idx = 0;
                for (size_t i = 0; i < R; i++) {
                    for (size_t j = i + 1; j < R; j++) {
                        double gij = dw_raw[idx++];
                        dzt[i] += (float)(gij * (double)vt[j]);
                        dvt[j] += gij * (double)zt[i];
                        dzt[j] -= (float)(gij * (double)vt[i]);
                        dvt[i] -= gij * (double)zt[j];
                    }
                }
                if (t > 0) {
                    double inv_st = 1.0 / sqrt((double)t);
                    for (size_t r = 0; r < R; r++) dv_acc[r] += dvt[r] * inv_st;
                }
            }
        }
        kv_gemm(m->pool, 0, 0, N, d, R, 1.0f, dz, P + lo->wedge_wz, 1.0f, dxn);
        kv_gemm(m->pool, 1, 0, R, d, N, 1.0f, dz, a->xn, 1.0f, G + lo->wedge_wz);
        free(dg); free(da); free(dp); free(dc); free(dz);
    } else if (lo->mix == KV_MIX_POISSON_GQA) {
        size_t kv_dim = (size_t)lo->kv_heads * lo->hd, hd = lo->hd;
        float *dq_u = (float *)calloc(N * d, sizeof(float));
        float *dk_u = (float *)calloc(N * kv_dim, sizeof(float));
        float *dv   = (float *)calloc(N * kv_dim, sizeof(float));
        float *grho = (float *)calloc((size_t)B * lo->heads, sizeof(float));
        kv_poisson_bwd_ctx_t bctx = {
            a->pq_unit, a->pk_unit, a->v, a->probs, a->p_den, dctx, P + lo->poisson_rho,
            dq_u, dk_u, dv, grho, B, T, lo->heads, lo->kv_heads, lo->hd
        };
        bcir_tensor_pool_run(m->pool, kv_poisson_bwd_task, &bctx, B);
        /* Deterministic b=0..B-1 reduction of poisson_rho gradient (1T==2T 0-bit!) */
        for (uint32_t b = 0; b < B; b++) {
            for (uint32_t h = 0; h < lo->heads; h++) G[lo->poisson_rho + h] += grho[(size_t)b * lo->heads + h];
        }
        /* Exact unit-sphere projection backward: du = (du_hat - (u_hat.du_hat)*u_hat) * invn */
        size_t n_qh = N * lo->heads, n_kh = N * lo->kv_heads;
        for (size_t r = 0; r < n_qh; r++) {
            const float *uh = a->pq_unit + r * hd;
            float *du = dq_u + r * hd;
            double dot = 0.0;
            for (size_t c = 0; c < hd; c++) dot += (double)uh[c] * (double)du[c];
            double inv = (double)a->pq_invn[r];
            for (size_t c = 0; c < hd; c++) du[c] = (float)(((double)du[c] - dot * (double)uh[c]) * inv);
        }
        for (size_t r = 0; r < n_kh; r++) {
            const float *uh = a->pk_unit + r * hd;
            float *du = dk_u + r * hd;
            double dot = 0.0;
            for (size_t c = 0; c < hd; c++) dot += (double)uh[c] * (double)du[c];
            double inv = (double)a->pk_invn[r];
            for (size_t c = 0; c < hd; c++) du[c] = (float)(((double)du[c] - dot * (double)uh[c]) * inv);
        }
        kv_rope_apply(dq_u, B, T, lo->heads, lo->hd, 0, m->cfg.rope_base, 1);
        kv_rope_apply(dk_u, B, T, lo->kv_heads, lo->hd, 0, m->cfg.rope_base, 1);
        kv_gemm(m->pool, 0, 0, N, d, d,      1.0f, dq_u, P + lo->wq, 1.0f, dxn);
        kv_gemm(m->pool, 0, 0, N, d, kv_dim, 1.0f, dk_u, P + lo->wk, 1.0f, dxn);
        kv_gemm(m->pool, 0, 0, N, d, kv_dim, 1.0f, dv,   P + lo->wv, 1.0f, dxn);
        kv_gemm(m->pool, 1, 0, d,      d, N, 1.0f, dq_u, a->xn, 1.0f, G + lo->wq);
        kv_gemm(m->pool, 1, 0, kv_dim, d, N, 1.0f, dk_u, a->xn, 1.0f, G + lo->wk);
        kv_gemm(m->pool, 1, 0, kv_dim, d, N, 1.0f, dv,   a->xn, 1.0f, G + lo->wv);
        free(dq_u); free(dk_u); free(dv); free(grho);
    } else if (lo->mix == KV_MIX_HARTLEY_POISSON) {
        /* Adjoint of orthonormal involutory DHT is DHT itself: dyhat = H(dctx) */
        float *dyhat = (float *)malloc(N * d * sizeof(float));
        float *dxhat = (float *)malloc(N * d * sizeof(float));
        memcpy(dyhat, dctx, N * d * sizeof(float));
        for (size_t r = 0; r < N; r++) kv_dht_radix2(dyhat + r * d, (uint32_t)d);

        double lam[512], oml[512], fw_v[512], sig_v[512];
        double g_gain[512], g_lam[512];
        const float *tau_p = P + lo->dht_tau;
        const float *gain_p = P + lo->dht_gain;
        size_t half = d >> 1u;
        for (size_t k = 0; k < d; k++) {
            size_t km = (k <= half) ? k : (d - k);
            fw_v[k] = 1.0 + (double)km / (double)half;
            sig_v[k] = kv_sigmoid((double)tau_p[k]);
            lam[k] = exp(-kv_softplus((double)tau_p[k]) * fw_v[k]);
            oml[k] = 1.0 - lam[k];
            g_gain[k] = 0.0;
            g_lam[k] = 0.0;
        }
        double ds_next[512];
        for (uint32_t b = 0; b < B; b++) {
            memset(ds_next, 0, d * sizeof(double));
            for (int t = (int)T - 1; t >= 0; t--) {
                size_t row = (size_t)b * T + (size_t)t;
                const float *dyr = dyhat + row * d;
                const float *sc  = a->dht_state_seq + row * d;
                const float *xh  = a->dht_xhat + row * d;
                const float *sp  = (t > 0) ? (a->dht_state_seq + (row - 1u) * d) : NULL;
                float *dxr = dxhat + row * d;
                for (size_t k = 0; k < d; k++) {
                    double dyv = (double)dyr[k];
                    g_gain[k] += dyv * (double)sc[k];
                    double ds = dyv * (double)gain_p[k] + ds_next[k];
                    double spv = sp ? (double)sp[k] : 0.0;
                    dxr[k] = (float)(oml[k] * ds);
                    g_lam[k] += ds * (spv - (double)xh[k]);
                    ds_next[k] = lam[k] * ds;
                }
            }
        }
        for (size_t k = 0; k < d; k++) {
            G[lo->dht_gain + k] += (float)g_gain[k];
            G[lo->dht_tau  + k] += (float)(g_lam[k] * (-lam[k] * fw_v[k] * sig_v[k]));
        }
        /* Adjoint of forward DHT: din = H(dxhat) */
        for (size_t r = 0; r < N; r++) kv_dht_radix2(dxhat + r * d, (uint32_t)d);
        kv_gemm(m->pool, 0, 0, N, d, d, 1.0f, dxhat, P + lo->dht_win, 1.0f, dxn);
        kv_gemm(m->pool, 1, 0, d, d, N, 1.0f, dxhat, a->xn, 1.0f, G + lo->dht_win);
        free(dyhat); free(dxhat);
    }
    free(dctx);
}

typedef struct {
    const float *logits;
    const uint16_t *tg_ids;
    float *dlogits;
    uint32_t T;
    size_t V;
    float inv_sc;
    int do_backward;
    double *loss_b;   /* [B] per-batch-row loss, sized by the caller */
    uint64_t *ok_b;   /* [B] per-batch-row argmax hits, sized by the caller */
} kv_ce_ctx_t;

static void kv_ce_task(void *vctx, size_t task) {
    kv_ce_ctx_t *c = (kv_ce_ctx_t *)vctx;
    uint32_t b = (uint32_t)task;
    double lsum = 0.0;
    uint64_t ok = 0;
    size_t V = c->V;
    float *tmp_e = c->do_backward ? NULL : (float *)malloc(V * sizeof(float));
    for (uint32_t t = 0; t < c->T; t++) {
        size_t i = (size_t)b * c->T + t;
        uint16_t tg = c->tg_ids[i];
        if (tg == 0xFFFFu) continue;
        const float *lg = c->logits + i * V;
        float mx = lg[0];
        uint32_t argm = 0;
        for (size_t v = 1; v < V; v++) {
            if (lg[v] > mx) { mx = lg[v]; argm = (uint32_t)v; }
        }
        if (argm == (uint32_t)tg) ok++;
        float *ev = c->do_backward ? (c->dlogits + i * V) : tmp_e;
        double sum = 0.0;
        for (size_t v = 0; v < V; v++) {
            float e = expf(lg[v] - mx);
            ev[v] = e;
            sum += (double)e;
        }
        lsum += ((double)mx + log(sum)) - (double)lg[tg];
        if (c->do_backward) {
            float sc = (float)(1.0 / sum) * c->inv_sc;
            __m256 vsc = _mm256_set1_ps(sc);
            size_t v = 0;
            for (; v + 8 <= V; v += 8) _mm256_storeu_ps(ev + v, _mm256_mul_ps(_mm256_loadu_ps(ev + v), vsc));
            for (; v < V; v++) ev[v] *= sc;
            ev[tg] -= c->inv_sc;
        }
    }
    free(tmp_e);
    c->loss_b[b] = lsum;
    c->ok_b[b] = ok;
}

/* Full model forward + cross-entropy loss (ignoring targets == 0xFFFF) + exact backward */
double kv_forward_backward(kv_model *m, kv_train_ws *ws,
                           const uint16_t *in_ids, const uint16_t *tg_ids,
                           uint32_t B, uint32_t T, int do_backward,
                           uint64_t *n_scored_out, uint64_t *n_correct_out) {
    size_t N = (size_t)B * T, d = m->cfg.d, ff = m->cfg.ff, V = m->cfg.vocab;
    const float *P = m->params;

    /* 1. Embedding lookup */
    float *cur = ws->la[0].x_in;
    for (size_t i = 0; i < N; i++) {
        memcpy(cur + i * d, P + m->off_emb + (size_t)in_ids[i] * d, d * sizeof(float));
    }

    float *tmp_out = (float *)malloc(N * d * sizeof(float));
    for (uint32_t l = 0; l < m->cfg.layers; l++) {
        const kv_layer_off *lo = &m->lo[l];
        kv_layer_act *a = &ws->la[l];
        kv_rmsnorm_fwd(a->x_in, P + lo->norm1, a->xn, NULL, N, d, m->cfg.rms_eps);
        mixer_forward(m, l, a, B, T, tmp_out);
        if (m->cfg.use_csd_semigroup) {
            csd_apply_fwd(a->x_in, P + lo->csd_a1, P + lo->csd_w1, a->h_mid, N, d);
            for (size_t i = 0; i < N * d; i++) a->h_mid[i] += tmp_out[i];
        } else {
            for (size_t i = 0; i < N * d; i++) a->h_mid[i] = a->x_in[i] + tmp_out[i];
        }

        kv_rmsnorm_fwd(a->h_mid, P + lo->norm2, a->fn, NULL, N, d, m->cfg.rms_eps);
        kv_gemm(m->pool, 0, 1, N, ff, d, 1.0f, a->fn, P + lo->w_gate, 0.0f, a->ff_gate);
        kv_gemm(m->pool, 0, 1, N, ff, d, 1.0f, a->fn, P + lo->w_up,   0.0f, a->ff_up);
        bcir_asm_avx2_swiglu_fwd_pool(m->pool, N * ff, a->ff_gate, a->ff_up, a->ff_hid);
        float *next_x = (l + 1 < m->cfg.layers) ? ws->la[l + 1].x_in : ws->x_final;
        kv_gemm(m->pool, 0, 1, N, d, ff, 1.0f, a->ff_hid, P + lo->w_down, 0.0f, next_x);
        if (m->cfg.use_csd_semigroup) {
            csd_apply_fwd(a->h_mid, P + lo->csd_a2, P + lo->csd_w2, tmp_out, N, d);
            for (size_t i = 0; i < N * d; i++) next_x[i] += tmp_out[i];
        } else {
            for (size_t i = 0; i < N * d; i++) next_x[i] += a->h_mid[i];
        }
    }
    kv_rmsnorm_fwd(ws->x_final, P + m->off_final_n, ws->xn_final, NULL, N, d, m->cfg.rms_eps);

    uint64_t n_sc = 0, n_ok = 0;
    for (size_t i = 0; i < N; i++) if (tg_ids[i] != 0xFFFFu) n_sc++;
    float inv_sc = (n_sc > 0) ? (1.0f / (float)n_sc) : 0.0f;
    double total_loss = 0.0;
    float *dlogits = NULL;

    /* Exact scored-row compaction for sparse recall supervision (e.g. R0: ~8% scored):
     * mathematically identical to full-N LM head while cutting LM-head GEMM ~11x! */
    int use_compact = (n_sc > 0 && n_sc * 2u < N);
    size_t   *sc_idx = NULL;
    uint16_t *sc_tg  = NULL;
    float    *sc_xn  = NULL;
    float    *sc_lg  = NULL;
    float    *sc_dlg = NULL;

    if (use_compact) {
        sc_idx = (size_t *)malloc((size_t)n_sc * sizeof(size_t));
        sc_tg  = (uint16_t *)malloc((size_t)n_sc * sizeof(uint16_t));
        sc_xn  = (float *)malloc((size_t)n_sc * d * sizeof(float));
        sc_lg  = (float *)malloc((size_t)n_sc * V * sizeof(float));
        sc_dlg = do_backward ? (float *)calloc((size_t)n_sc * V, sizeof(float)) : NULL;
        size_t k = 0;
        for (size_t i = 0; i < N; i++) {
            if (tg_ids[i] != 0xFFFFu) {
                sc_idx[k] = i;
                sc_tg[k]  = tg_ids[i];
                memcpy(sc_xn + k * d, ws->xn_final + i * d, d * sizeof(float));
                k++;
            }
        }
        kv_gemm(m->pool, 0, 1, (size_t)n_sc, V, d, 1.0f, sc_xn, P + m->off_emb, 0.0f, sc_lg);
        float *tmp_e = do_backward ? NULL : (float *)malloc(V * sizeof(float));
        for (size_t r = 0; r < (size_t)n_sc; r++) {
            uint16_t tg = sc_tg[r];
            const float *lg = sc_lg + r * V;
            float mx = lg[0];
            uint32_t argm = 0;
            for (size_t v = 1; v < V; v++) {
                if (lg[v] > mx) { mx = lg[v]; argm = (uint32_t)v; }
            }
            if (argm == (uint32_t)tg) n_ok++;
            float *ev = do_backward ? (sc_dlg + r * V) : tmp_e;
            double sum = 0.0;
            for (size_t v = 0; v < V; v++) {
                float e = expf(lg[v] - mx);
                ev[v] = e;
                sum += (double)e;
            }
            total_loss += ((double)mx + log(sum)) - (double)lg[tg];
            if (do_backward) {
                float sc = (float)(1.0 / sum) * inv_sc;
                __m256 vsc = _mm256_set1_ps(sc);
                size_t v = 0;
                for (; v + 8 <= V; v += 8) _mm256_storeu_ps(ev + v, _mm256_mul_ps(_mm256_loadu_ps(ev + v), vsc));
                for (; v < V; v++) ev[v] *= sc;
                ev[tg] -= inv_sc;
            }
        }
        free(tmp_e);
    } else {
        kv_gemm(m->pool, 0, 1, N, V, d, 1.0f, ws->xn_final, P + m->off_emb, 0.0f, ws->logits);
        dlogits = do_backward ? (float *)calloc(N * V, sizeof(float)) : NULL;
        kv_ce_ctx_t ce_ctx;
        memset(&ce_ctx, 0, sizeof(ce_ctx));
        ce_ctx.logits = ws->logits; ce_ctx.tg_ids = tg_ids; ce_ctx.dlogits = dlogits;
        ce_ctx.T = T; ce_ctx.V = V; ce_ctx.inv_sc = inv_sc; ce_ctx.do_backward = do_backward;
        /* One reduction slot per batch row: B is caller-controlled (train_lm --batch),
         * so the buffers are sized from it instead of a fixed 64-entry array. */
        ce_ctx.loss_b = (double *)calloc(B ? B : 1u, sizeof(double));
        ce_ctx.ok_b = (uint64_t *)calloc(B ? B : 1u, sizeof(uint64_t));
        if (!ce_ctx.loss_b || !ce_ctx.ok_b) {
            fprintf(stderr, "kv_forward_backward: out of memory for %u CE reduction slots\n", (unsigned)B);
            abort();
        }
        bcir_tensor_pool_run(m->pool, kv_ce_task, &ce_ctx, B);
        for (uint32_t b = 0; b < B; b++) { total_loss += ce_ctx.loss_b[b]; n_ok += ce_ctx.ok_b[b]; }
        free(ce_ctx.loss_b); free(ce_ctx.ok_b);
    }
    if (n_scored_out) *n_scored_out = n_sc;
    if (n_correct_out) *n_correct_out = n_ok;

    if (do_backward && n_sc > 0) {
        memset(m->grads, 0, m->n_params * sizeof(float));
        float *dx = (float *)calloc(N * d, sizeof(float));
        float *dx_next = (float *)calloc(N * d, sizeof(float));
        float *dx_res  = m->cfg.use_csd_semigroup ? (float *)calloc(N * d, sizeof(float)) : NULL;
        float *dhid = (float *)malloc(N * ff * sizeof(float));
        float *dg_ff = (float *)malloc(N * ff * sizeof(float));
        float *du_ff = (float *)malloc(N * ff * sizeof(float));

        if (use_compact) {
            float *dx_sc = (float *)malloc((size_t)n_sc * d * sizeof(float));
            kv_gemm(m->pool, 0, 0, (size_t)n_sc, d, V, 1.0f, sc_dlg, P + m->off_emb, 0.0f, dx_sc);
            kv_gemm(m->pool, 1, 0, V, d, (size_t)n_sc, 1.0f, sc_dlg, sc_xn, 1.0f, m->grads + m->off_emb);
            for (size_t r = 0; r < (size_t)n_sc; r++) {
                size_t i = sc_idx[r];
                kv_rmsnorm_bwd(ws->x_final + i * d, P + m->off_final_n,
                               dx_sc + r * d, dx + i * d, m->grads + m->off_final_n,
                               1, d, m->cfg.rms_eps);
            }
            free(dx_sc);
        } else {
            kv_gemm(m->pool, 0, 0, N, d, V, 1.0f, dlogits, P + m->off_emb, 0.0f, dx_next);
            kv_gemm(m->pool, 1, 0, V, d, N, 1.0f, dlogits, ws->xn_final, 1.0f, m->grads + m->off_emb);
            kv_rmsnorm_bwd(ws->x_final, P + m->off_final_n, dx_next, dx, m->grads + m->off_final_n, N, d, m->cfg.rms_eps);
        }

        for (int l = (int)m->cfg.layers - 1; l >= 0; l--) {
            const kv_layer_off *lo = &m->lo[l];
            const kv_layer_act *a = &ws->la[l];
            /* FFN backward */
            kv_gemm(m->pool, 0, 0, N, ff, d, 1.0f, dx, P + lo->w_down, 0.0f, dhid);
            kv_gemm(m->pool, 1, 0, d, ff, N, 1.0f, dx, a->ff_hid, 1.0f, m->grads + lo->w_down);
            bcir_asm_avx2_swiglu_bwd_pool(m->pool, N * ff, a->ff_gate, a->ff_up, dhid, dg_ff, du_ff);
            memset(dx_next, 0, N * d * sizeof(float));
            kv_gemm(m->pool, 0, 0, N, d, ff, 1.0f, dg_ff, P + lo->w_gate, 1.0f, dx_next);
            kv_gemm(m->pool, 0, 0, N, d, ff, 1.0f, du_ff, P + lo->w_up,   1.0f, dx_next);
            kv_gemm(m->pool, 1, 0, ff, d, N, 1.0f, dg_ff, a->fn, 1.0f, m->grads + lo->w_gate);
            kv_gemm(m->pool, 1, 0, ff, d, N, 1.0f, du_ff, a->fn, 1.0f, m->grads + lo->w_up);
            /* Residual + norm2 backward -> dx becomes d_h_mid */
            if (m->cfg.use_csd_semigroup) {
                memset(dx_res, 0, N * d * sizeof(float));
                csd_apply_bwd(a->h_mid, P + lo->csd_a2, P + lo->csd_w2, dx, dx_res,
                              m->grads + lo->csd_a2, m->grads + lo->csd_w2, N, d);
                kv_rmsnorm_bwd(a->h_mid, P + lo->norm2, dx_next, dx_res, m->grads + lo->norm2, N, d, m->cfg.rms_eps);
                memcpy(dx, dx_res, N * d * sizeof(float));
            } else {
                kv_rmsnorm_bwd(a->h_mid, P + lo->norm2, dx_next, dx, m->grads + lo->norm2, N, d, m->cfg.rms_eps);
            }

            /* Mixer backward */
            memset(dx_next, 0, N * d * sizeof(float));
            mixer_backward(m, (uint32_t)l, a, B, T, dx, dx_next);
            /* Residual + norm1 backward -> dx now becomes d_x_in */
            if (m->cfg.use_csd_semigroup) {
                memset(dx_res, 0, N * d * sizeof(float));
                csd_apply_bwd(a->x_in, P + lo->csd_a1, P + lo->csd_w1, dx, dx_res,
                              m->grads + lo->csd_a1, m->grads + lo->csd_w1, N, d);
                kv_rmsnorm_bwd(a->x_in, P + lo->norm1, dx_next, dx_res, m->grads + lo->norm1, N, d, m->cfg.rms_eps);
                memcpy(dx, dx_res, N * d * sizeof(float));
            } else {
                kv_rmsnorm_bwd(a->x_in, P + lo->norm1, dx_next, dx, m->grads + lo->norm1, N, d, m->cfg.rms_eps);
            }
        }
        /* Embedding scatter backward */
        for (size_t i = 0; i < N; i++) {
            float *ge = m->grads + m->off_emb + (size_t)in_ids[i] * d;
            const float *dxi = dx + i * d;
            for (size_t c = 0; c < d; c++) ge[c] += dxi[c];
        }
        free(dx); free(dx_next); free(dx_res); free(dhid); free(dg_ff); free(du_ff);
    }
    free(sc_idx); free(sc_tg); free(sc_xn); free(sc_lg); free(sc_dlg);
    free(tmp_out);
    free(dlogits);
    return (n_sc > 0) ? (total_loss / (double)n_sc) : 0.0;
}

/* ============================================================================
 * REAL SINGLE-SEQUENCE CACHED DECODE (EXACT PARITY WITH PREFILL!)
 * ============================================================================ */

static void kv_pack_fp16(const float *src, size_t n, uint16_t *dst) {
    size_t i = 0;
    for (; i + 8 <= n; i += 8) {
        _mm_storeu_si128((__m128i *)(dst + i), _mm256_cvtps_ph(_mm256_loadu_ps(src + i), _MM_FROUND_TO_NEAREST_INT));
    }
    for (; i < n; i++) {
        dst[i] = (uint16_t)_mm_extract_epi16(_mm_cvtps_ph(_mm_set_ss(src[i]), _MM_FROUND_TO_NEAREST_INT), 0);
    }
}

static void kv_unpack_fp16(const uint16_t *src, size_t n, float *dst) {
    size_t i = 0;
    for (; i + 8 <= n; i += 8) {
        _mm256_storeu_ps(dst + i, _mm256_cvtph_ps(_mm_loadu_si128((const __m128i *)(src + i))));
    }
    for (; i < n; i++) {
        dst[i] = _mm_cvtss_f32(_mm_cvtph_ps(_mm_cvtsi32_si128((int)src[i])));
    }
}

int kv_decode_state_init(kv_decode_state *st, const kv_model *m, uint32_t max_T, kv_cache_mode mode) {
    memset(st, 0, sizeof(*st));
    st->max_T = max_T;
    st->mode = mode;
    for (uint32_t l = 0; l < m->cfg.layers; l++) {
        const kv_layer_off *lo = &m->lo[l];
        if (lo->mix == KV_MIX_GQA || lo->mix == KV_MIX_POISSON_GQA) {
            size_t elems = (size_t)lo->kv_heads * max_T * lo->hd;
            if (mode == KV_CACHE_F16C) {
                st->k_f16[l] = (uint16_t *)calloc(elems, sizeof(uint16_t));
                st->v_f16[l] = (uint16_t *)calloc(elems, sizeof(uint16_t));
            } else {
                st->k_hm[l] = (float *)calloc(elems, sizeof(float));
                st->v_hm[l] = (float *)calloc(elems, sizeof(float));
            }
        } else if (lo->mix == KV_MIX_MLA_ABS || lo->mix == KV_MIX_MTLA_S2) {
            size_t slots = (lo->mix == KV_MIX_MTLA_S2) ? ((max_T + 1u) / 2u) : max_T;
            if (mode == KV_CACHE_F16C) {
                st->ck_f16[l] = (uint16_t *)calloc(slots * (lo->dc + lo->dr), sizeof(uint16_t));
            } else {
                st->c_kv[l]   = (float *)calloc(slots * lo->dc, sizeof(float));
                st->k_rope[l] = (float *)calloc(slots * lo->dr, sizeof(float));
            }
        } else if (lo->mix == KV_MIX_MPK32) {
            st->mpk_M[l] = (float *)calloc((size_t)lo->heads * lo->slots * lo->hd, sizeof(float));
            st->mpk_P[l] = (double *)calloc((size_t)lo->heads * lo->slots, sizeof(double));
        } else if (lo->mix == KV_MIX_WEDGE) {
            st->wedge_sum[l] = (double *)calloc(lo->wrank, sizeof(double));
        } else if (lo->mix == KV_MIX_HARTLEY_POISSON) {
            st->dht_state[l] = (float *)calloc(m->cfg.d, sizeof(float));
        }
    }
    st->scratch = (float *)calloc((size_t)(m->cfg.d * 8u + m->cfg.ff * 4u + 4096u), sizeof(float));
    kv_decode_state_reset(st, m);
    return 0;
}

void kv_decode_state_reset(kv_decode_state *st, const kv_model *m) {
    st->cur_pos = 0;
    for (uint32_t l = 0; l < m->cfg.layers; l++) {
        const kv_layer_off *lo = &m->lo[l];
        if (lo->mix == KV_MIX_MPK32) {
            memset(st->mpk_M[l], 0, (size_t)lo->heads * lo->slots * lo->hd * sizeof(float));
            for (uint32_t h = 0; h < lo->heads; h++) {
                double p0 = kv_softplus((double)m->params[lo->mpk_p0 + h]);
                for (uint32_t j = 0; j < lo->slots; j++) st->mpk_P[l][h * lo->slots + j] = p0;
            }
        } else if (lo->mix == KV_MIX_WEDGE) {
            memset(st->wedge_sum[l], 0, lo->wrank * sizeof(double));
        } else if (lo->mix == KV_MIX_HARTLEY_POISSON) {
            memset(st->dht_state[l], 0, m->cfg.d * sizeof(float));
        }
    }
}

void kv_decode_state_free(kv_decode_state *st, const kv_model *m) {
    for (uint32_t l = 0; l < m->cfg.layers; l++) {
        free(st->k_hm[l]); free(st->v_hm[l]); free(st->c_kv[l]); free(st->k_rope[l]);
        free(st->k_f16[l]); free(st->v_f16[l]); free(st->ck_f16[l]);
        free(st->mpk_M[l]); free(st->mpk_P[l]); free(st->wedge_sum[l]);
        free(st->dht_state[l]);
    }
    free(st->scratch);
    memset(st, 0, sizeof(*st));
}

static inline void gemv_row(const float *W, const float *x, float *y, size_t out_rows, size_t in_cols) {
    bcir_asm_avx2_fp32_gemv_pool(NULL, out_rows, in_cols, W, x, y);
}

void kv_decode_step(const kv_model *m, kv_decode_state *st, uint16_t tok_id, float *logits_out) {
    const float *P = m->params;
    size_t d = m->cfg.d, ff = m->cfg.ff, V = m->cfg.vocab;
    uint32_t pos = st->cur_pos;

    float *x   = st->scratch;
    float *xn  = x + d;
    float *ctx = xn + d;
    float *out = ctx + d;
    float *fg  = out + d;
    float *fu  = fg + ff;
    float *fh  = fu + ff;

    memcpy(x, P + m->off_emb + (size_t)tok_id * d, d * sizeof(float));

    for (uint32_t l = 0; l < m->cfg.layers; l++) {
        const kv_layer_off *lo = &m->lo[l];
        kv_rmsnorm_fwd(x, P + lo->norm1, xn, NULL, 1, d, m->cfg.rms_eps);

        if (lo->mix == KV_MIX_GQA) {
            float q[512], k[512], v[512];
            size_t kv_dim = (size_t)lo->kv_heads * lo->hd;
            gemv_row(P + lo->wq, xn, q, d, d);
            gemv_row(P + lo->wk, xn, k, kv_dim, d);
            gemv_row(P + lo->wv, xn, v, kv_dim, d);
            kv_rope_apply(q, 1, 1, lo->heads, lo->hd, pos, m->cfg.rope_base, 0);
            kv_rope_apply(k, 1, 1, lo->kv_heads, lo->hd, pos, m->cfg.rope_base, 0);
            for (uint32_t g = 0; g < lo->kv_heads; g++) {
                size_t off = ((size_t)g * st->max_T + pos) * lo->hd;
                if (st->mode == KV_CACHE_F16C) {
                    kv_pack_fp16(k + g * lo->hd, lo->hd, st->k_f16[l] + off);
                    kv_pack_fp16(v + g * lo->hd, lo->hd, st->v_f16[l] + off);
                } else {
                    memcpy(st->k_hm[l] + off, k + g * lo->hd, lo->hd * sizeof(float));
                    memcpy(st->v_hm[l] + off, v + g * lo->hd, lo->hd * sizeof(float));
                }
            }
            /* Head-major group-shared online softmax */
            float inv_s = 1.0f / sqrtf((float)lo->hd);
            uint32_t grp = lo->heads / lo->kv_heads;
            float tmp_k[128], tmp_v[128];
            for (uint32_t g = 0; g < lo->kv_heads; g++) {
                float mx[16], lv[16], acc[16][128];
                for (uint32_t gi = 0; gi < grp; gi++) {
                    mx[gi] = -1e30f; lv[gi] = 0.0f;
                    memset(acc[gi], 0, lo->hd * sizeof(float));
                }
                size_t gbase = (size_t)g * st->max_T * lo->hd;
                for (uint32_t j = 0; j <= pos; j++) {
                    const float *kj, *vj;
                    if (st->mode == KV_CACHE_F16C) {
                        kv_unpack_fp16(st->k_f16[l] + gbase + (size_t)j * lo->hd, lo->hd, tmp_k);
                        kv_unpack_fp16(st->v_f16[l] + gbase + (size_t)j * lo->hd, lo->hd, tmp_v);
                        kj = tmp_k; vj = tmp_v;
                    } else {
                        kj = st->k_hm[l] + gbase + (size_t)j * lo->hd;
                        vj = st->v_hm[l] + gbase + (size_t)j * lo->hd;
                    }
                    for (uint32_t gi = 0; gi < grp; gi++) {
                        uint32_t h = g * grp + gi;
                        float s = kv_dot_avx2(q + h * lo->hd, kj, lo->hd) * inv_s;
                        float mn = (s > mx[gi]) ? s : mx[gi];
                        float al = expf(mx[gi] - mn), pw = expf(s - mn);
                        lv[gi] = lv[gi] * al + pw;
                        mx[gi] = mn;
                        for (uint32_t c = 0; c < lo->hd; c++) acc[gi][c] = acc[gi][c] * al + pw * vj[c];
                    }
                }
                for (uint32_t gi = 0; gi < grp; gi++) {
                    float invl = 1.0f / lv[gi];
                    float *ch = ctx + (g * grp + gi) * lo->hd;
                    for (uint32_t c = 0; c < lo->hd; c++) ch[c] = acc[gi][c] * invl;
                }
            }
            gemv_row(P + lo->wo, ctx, out, d, d);
        } else if (lo->mix == KV_MIX_MLA_ABS || lo->mix == KV_MIX_MTLA_S2) {
            /* TWO-STEP RUNTIME FACTORED ABSORPTION + L1d-PINNED MULTI-HEAD DECODE! */
            size_t dc = lo->dc, dr = lo->dr, H = lo->heads, hd = lo->hd;
            float q_nope[512], q_r[256], c_raw[512], c_cur[512], k_r[64];
            gemv_row(P + lo->wq,      xn, q_nope, d, d);
            gemv_row(P + lo->wq_rope, xn, q_r,    H * dr, d);
            gemv_row(P + lo->w_dkv,   xn, c_raw,  dc, d);
            kv_rmsnorm_fwd(c_raw, P + lo->kv_norm, c_cur, NULL, 1, dc, m->cfg.rms_eps);
            gemv_row(P + lo->w_kr,    xn, k_r,    dr, d);
            kv_rope_apply(q_r, 1, 1, (uint32_t)H, (uint32_t)dr, pos, m->cfg.rope_base, 0);
            kv_rope_apply(k_r, 1, 1, 1, (uint32_t)dr, pos, m->cfg.rope_base, 0);

            uint32_t nslots = pos + 1u;
            uint32_t slot = pos;
            if (lo->mix == KV_MIX_MTLA_S2) {
                slot = pos / 2u;
                nslots = slot + 1u;
                if ((pos & 1u) == 0u) {
                    float al = (float)kv_sigmoid(kv_dot_avx2(c_cur, P + lo->mtla_w0, (uint32_t)dc) + P[lo->mtla_b0]);
                    for (size_t c = 0; c < dc; c++) c_cur[c] *= al;
                } else {
                    float al = (float)kv_sigmoid(kv_dot_avx2(c_cur, P + lo->mtla_w1, (uint32_t)dc) + P[lo->mtla_b1]);
                    float prev[512];
                    if (st->mode == KV_CACHE_F16C) kv_unpack_fp16(st->ck_f16[l] + (size_t)slot * (dc + dr), dc, prev);
                    else memcpy(prev, st->c_kv[l] + (size_t)slot * dc, dc * sizeof(float));
                    for (size_t c = 0; c < dc; c++) c_cur[c] = prev[c] + al * c_cur[c];
                }
            }
            if (st->mode == KV_CACHE_F16C) {
                kv_pack_fp16(c_cur, dc, st->ck_f16[l] + (size_t)slot * (dc + dr));
                kv_pack_fp16(k_r,   dr, st->ck_f16[l] + (size_t)slot * (dc + dr) + dc);
            } else {
                memcpy(st->c_kv[l] + (size_t)slot * dc, c_cur, dc * sizeof(float));
                memcpy(st->k_rope[l] + (size_t)slot * dr, k_r, dr * sizeof(float));
            }

            /* Two-step runtime query absorption: q_abs[h][dc] = q_nope[h] @ W_uk[h] */
            float inv_s = 1.0f / sqrtf((float)(hd + dr));
            float q_abs[16][512];
            for (size_t h = 0; h < H; h++) {
                memset(q_abs[h], 0, dc * sizeof(float));
                const float *wukh = P + lo->w_uk + h * hd * dc;
                for (size_t r = 0; r < hd; r++) {
                    kv_axpy_avx2(q_abs[h], q_nope[h * hd + r] * inv_s, wukh + r * dc, (uint32_t)dc);
                }
                for (size_t r = 0; r < dr; r++) q_r[h * dr + r] *= inv_s;
            }
            /* L1d-pinned outer-over-slots / inner-over-H-heads scan! */
            float mx[16], lv[16], o_lat[16][512], tmp_ck[576];
            for (size_t h = 0; h < H; h++) {
                mx[h] = -1e30f; lv[h] = 0.0f;
                memset(o_lat[h], 0, dc * sizeof(float));
            }
            for (uint32_t j = 0; j < nslots; j++) {
                const float *cj, *krj;
                if (st->mode == KV_CACHE_F16C) {
                    kv_unpack_fp16(st->ck_f16[l] + (size_t)j * (dc + dr), dc + dr, tmp_ck);
                    cj = tmp_ck; krj = tmp_ck + dc;
                } else {
                    cj = st->c_kv[l] + (size_t)j * dc;
                    krj = st->k_rope[l] + (size_t)j * dr;
                }
                for (size_t h = 0; h < H; h++) {
                    float s = kv_dot_avx2(q_abs[h], cj, (uint32_t)dc) + kv_dot_avx2(q_r + h * dr, krj, (uint32_t)dr);
                    float mn = (s > mx[h]) ? s : mx[h];
                    float al = expf(mx[h] - mn), pw = expf(s - mn);
                    lv[h] = lv[h] * al + pw;
                    mx[h] = mn;
                    for (size_t c = 0; c < dc; c++) o_lat[h][c] = o_lat[h][c] * al + pw * cj[c];
                }
            }
            for (size_t h = 0; h < H; h++) {
                float invl = 1.0f / lv[h];
                for (size_t c = 0; c < dc; c++) o_lat[h][c] *= invl;
                gemv_row(P + lo->w_uv + h * hd * dc, o_lat[h], ctx + h * hd, hd, dc);
            }
            gemv_row(P + lo->wo, ctx, out, d, d);
        } else if (lo->mix == KV_MIX_MPK32) {
            size_t H = lo->heads, S = lo->slots, hd = lo->hd;
            float q[512], k[512], v[512], rpre[16], raw_y[512];
            gemv_row(P + lo->wq, xn, q, d, d);
            gemv_row(P + lo->wk, xn, k, d, d);
            gemv_row(P + lo->wv, xn, v, d, d);
            gemv_row(P + lo->mpk_wr, xn, rpre, H, d);
            float inv_s = 1.0f / sqrtf((float)hd);
            for (size_t h = 0; h < H; h++) {
                double Qv = kv_softplus((double)P[lo->mpk_qn + h]);
                double Rt = kv_softplus((double)(rpre[h] + P[lo->mpk_br + h])) + 1e-4;
                const float *uh = P + lo->mpk_u + h * S * hd;
                float *Mh = st->mpk_M[l] + h * S * hd;
                double *Ph = st->mpk_P[l] + h * S;
                double al[64], rw[64], mx = -1e300, rmx = -1e300;
                for (size_t j = 0; j < S; j++) {
                    al[j] = (double)kv_dot_avx2(k + h * hd, uh + j * hd, (uint32_t)hd) * (double)inv_s;
                    rw[j] = (double)kv_dot_avx2(q + h * hd, uh + j * hd, (uint32_t)hd) * (double)inv_s;
                    if (al[j] > mx) mx = al[j];
                    if (rw[j] > rmx) rmx = rw[j];
                }
                double za = 0.0, zr = 0.0;
                for (size_t j = 0; j < S; j++) { al[j] = exp(al[j] - mx); za += al[j]; rw[j] = exp(rw[j] - rmx); zr += rw[j]; }
                float *yh = raw_y + h * hd;
                memset(yh, 0, hd * sizeof(float));
                for (size_t j = 0; j < S; j++) {
                    double pb = Ph[j] + Qv;
                    double kj = ((al[j] / za) * pb) / ((al[j] / za) * pb + Rt);
                    Ph[j] = (1.0 - kj) * pb;
                    float *mj = Mh + j * hd;
                    float fk = (float)kj, fr = (float)(rw[j] / zr);
                    for (size_t c = 0; c < hd; c++) {
                        mj[c] += fk * (v[h * hd + c] - mj[c]);
                        yh[c] += fr * mj[c];
                    }
                }
            }
            kv_rmsnorm_fwd(raw_y, P + lo->mpk_onorm, ctx, NULL, H, hd, m->cfg.rms_eps);
            gemv_row(P + lo->wo, ctx, out, d, d);
        } else if (lo->mix == KV_MIX_WEDGE) {
            size_t R = lo->wrank, BIV = lo->wbiv;
            float zt[64], vt[64], pt[512], ct[64], qt[64], gt[512], at[512];
            gemv_row(P + lo->wedge_wz, xn, zt, R, d);
            if (pos == 0) memset(vt, 0, R * sizeof(float));
            else {
                double inv_st = 1.0 / sqrt((double)pos);
                for (size_t r = 0; r < R; r++) vt[r] = (float)(st->wedge_sum[l][r] * inv_st);
            }
            for (size_t r = 0; r < R; r++) st->wedge_sum[l][r] += (double)zt[r];
            double nw2 = 0.0;
            size_t idx = 0;
            for (size_t i = 0; i < R; i++) {
                for (size_t j = i + 1; j < R; j++) {
                    double wv = (double)zt[i] * (double)vt[j] - (double)zt[j] * (double)vt[i];
                    pt[idx++] = (float)wv; nw2 += wv * wv;
                }
            }
            float inv_dw = 1.0f / ((sqrt(nw2) > 1e-6) ? (float)sqrt(nw2) : 1e-6f);
            for (size_t k = 0; k < BIV; k++) pt[k] *= inv_dw;
            double nz2 = 0.0;
            for (size_t r = 0; r < R; r++) nz2 += (double)zt[r] * (double)zt[r];
            float inv_dz = 1.0f / ((sqrt(nz2) > 1e-6) ? (float)sqrt(nz2) : 1e-6f);
            for (size_t r = 0; r < R; r++) { qt[r] = zt[r] * inv_dz; ct[r] = 0.0f; }
            idx = 0;
            for (size_t i = 0; i < R; i++) {
                for (size_t j = i + 1; j < R; j++) {
                    ct[j] += qt[i] * pt[idx]; ct[i] -= qt[j] * pt[idx]; idx++;
                }
            }
            gemv_row(P + lo->wedge_wp, pt, gt, d, BIV);
            float gc[512]; gemv_row(P + lo->wedge_wc, ct, gc, d, R);
            for (size_t i = 0; i < d; i++) gt[i] += gc[i];
            gemv_row(P + lo->wedge_wa, xn, at, d, d);
            float ab[512]; gemv_row(P + lo->wedge_wb, gt, ab, d, d);
            for (size_t i = 0; i < d; i++) {
                float al = (float)kv_sigmoid((double)(at[i] + ab[i]));
                ctx[i] = al * xn[i] + (1.0f - al) * gt[i];
            }
            gemv_row(P + lo->wo, ctx, out, d, d);
        } else if (lo->mix == KV_MIX_POISSON_GQA) {
            float q[512], k[512], v[512];
            size_t kv_dim = (size_t)lo->kv_heads * lo->hd;
            gemv_row(P + lo->wq, xn, q, d, d);
            gemv_row(P + lo->wk, xn, k, kv_dim, d);
            gemv_row(P + lo->wv, xn, v, kv_dim, d);
            kv_rope_apply(q, 1, 1, lo->heads, lo->hd, pos, m->cfg.rope_base, 0);
            kv_rope_apply(k, 1, 1, lo->kv_heads, lo->hd, pos, m->cfg.rope_base, 0);
            /* Unit-sphere normalization on q and k (cached already normalized!) */
            for (uint32_t h = 0; h < lo->heads; h++) {
                float *qh = q + (size_t)h * lo->hd;
                double s2 = 1e-6;
                for (uint32_t c = 0; c < lo->hd; c++) { double uv = (double)qh[c]; s2 += uv * uv; }
                float inv = (float)(1.0 / sqrt(s2));
                for (uint32_t c = 0; c < lo->hd; c++) qh[c] *= inv;
            }
            for (uint32_t g = 0; g < lo->kv_heads; g++) {
                float *kg = k + (size_t)g * lo->hd;
                double s2 = 1e-6;
                for (uint32_t c = 0; c < lo->hd; c++) { double uv = (double)kg[c]; s2 += uv * uv; }
                float inv = (float)(1.0 / sqrt(s2));
                for (uint32_t c = 0; c < lo->hd; c++) kg[c] *= inv;
                size_t off = ((size_t)g * st->max_T + pos) * lo->hd;
                if (st->mode == KV_CACHE_F16C) {
                    kv_pack_fp16(kg, lo->hd, st->k_f16[l] + off);
                    kv_pack_fp16(v + g * lo->hd, lo->hd, st->v_f16[l] + off);
                } else {
                    memcpy(st->k_hm[l] + off, kg, lo->hd * sizeof(float));
                    memcpy(st->v_hm[l] + off, v + g * lo->hd, lo->hd * sizeof(float));
                }
            }
            /* ZERO-expf, ZERO-rescaling single-pass rational Poisson kernel decode! */
            uint32_t grp = lo->heads / lo->kv_heads;
            float tmp_k[128], tmp_v[128];
            for (uint32_t g = 0; g < lo->kv_heads; g++) {
                float ah[16], bh[16], omr2[16], lv[16], acc[16][128];
                for (uint32_t gi = 0; gi < grp; gi++) {
                    uint32_t h = g * grp + gi;
                    double rh = 0.05 + 0.935 * kv_sigmoid((double)P[lo->poisson_rho + h]);
                    ah[gi]   = (float)(1.0 + rh * rh);
                    bh[gi]   = (float)(2.0 * rh);
                    omr2[gi] = (float)((1.0 - rh) * (1.0 - rh));
                    lv[gi]   = 0.0f;
                    memset(acc[gi], 0, lo->hd * sizeof(float));
                }
                size_t gbase = (size_t)g * st->max_T * lo->hd;
                for (uint32_t j = 0; j <= pos; j++) {
                    const float *kj, *vj;
                    if (st->mode == KV_CACHE_F16C) {
                        kv_unpack_fp16(st->k_f16[l] + gbase + (size_t)j * lo->hd, lo->hd, tmp_k);
                        kv_unpack_fp16(st->v_f16[l] + gbase + (size_t)j * lo->hd, lo->hd, tmp_v);
                        kj = tmp_k; vj = tmp_v;
                    } else {
                        kj = st->k_hm[l] + gbase + (size_t)j * lo->hd;
                        vj = st->v_hm[l] + gbase + (size_t)j * lo->hd;
                    }
                    for (uint32_t gi = 0; gi < grp; gi++) {
                        uint32_t h = g * grp + gi;
                        float cv = kv_dot_avx2(q + h * lo->hd, kj, lo->hd);
                        float d_ij = ah[gi] - bh[gi] * cv;
                        if (d_ij < 1e-6f) d_ij = 1e-6f;
                        float s = omr2[gi] / d_ij;
                        float s2 = s * s;
                        float u = s2 * s2;
                        lv[gi] += u;
                        kv_axpy_avx2(acc[gi], u, vj, lo->hd);
                    }
                }
                for (uint32_t gi = 0; gi < grp; gi++) {
                    float invl = 1.0f / lv[gi];
                    float *ch = ctx + (g * grp + gi) * lo->hd;
                    for (uint32_t c = 0; c < lo->hd; c++) ch[c] = acc[gi][c] * invl;
                }
            }
            gemv_row(P + lo->wo, ctx, out, d, d);
        } else if (lo->mix == KV_MIX_HARTLEY_POISSON) {
            float buf[512];
            gemv_row(P + lo->dht_win, xn, buf, d, d);
            kv_dht_radix2(buf, (uint32_t)d);
            float *sc = st->dht_state[l];
            const float *tau_p = P + lo->dht_tau;
            const float *gain_p = P + lo->dht_gain;
            size_t half = d >> 1u;
            for (size_t k = 0; k < d; k++) {
                size_t km = (k <= half) ? k : (d - k);
                double fw = 1.0 + (double)km / (double)half;
                float lam = (float)exp(-kv_softplus((double)tau_p[k]) * fw);
                sc[k] = lam * sc[k] + (1.0f - lam) * buf[k];
                ctx[k] = gain_p[k] * sc[k];
            }
            kv_dht_radix2(ctx, (uint32_t)d);
            gemv_row(P + lo->wo, ctx, out, d, d);
        }

        if (m->cfg.use_csd_semigroup) {
            float csd_tmp[512];
            csd_apply_fwd(x, P + lo->csd_a1, P + lo->csd_w1, csd_tmp, 1, d);
            for (size_t i = 0; i < d; i++) x[i] = csd_tmp[i] + out[i];
        } else {
            for (size_t i = 0; i < d; i++) x[i] += out[i];
        }
        kv_rmsnorm_fwd(x, P + lo->norm2, xn, NULL, 1, d, m->cfg.rms_eps);
        gemv_row(P + lo->w_gate, xn, fg, ff, d);
        gemv_row(P + lo->w_up,   xn, fu, ff, d);
        bcir_asm_avx2_swiglu_fwd_pool(NULL, ff, fg, fu, fh);
        gemv_row(P + lo->w_down, fh, out, d, ff);
        if (m->cfg.use_csd_semigroup) {
            float csd_tmp[512];
            csd_apply_fwd(x, P + lo->csd_a2, P + lo->csd_w2, csd_tmp, 1, d);
            for (size_t i = 0; i < d; i++) x[i] = csd_tmp[i] + out[i];
        } else {
            for (size_t i = 0; i < d; i++) x[i] += out[i];
        }
    }

    kv_rmsnorm_fwd(x, P + m->off_final_n, xn, NULL, 1, d, m->cfg.rms_eps);
    gemv_row(P + m->off_emb, xn, logits_out, V, d);
    st->cur_pos++;
}

/* ---------------- Optimizer step (FP32 AdamW or Haswell F16C Block-Scaled AdamW) ---------------- */

double kv_adamw_step(kv_model *m, float lr, float wd, float clip_norm) {
    m->step++;
    double gn2 = 0.0;
    for (size_t i = 0; i < m->n_params; i++) {
        double g = (double)m->grads[i];
        gn2 += g * g;
    }
    double gnorm = sqrt(gn2);
    float gscale = (gnorm > (double)clip_norm && gnorm > 0.0) ? (float)((double)clip_norm / gnorm) : 1.0f;
    float b1 = 0.9f, b2 = 0.95f, eps = 1e-8f;
    float inv_bc1 = 1.0f / (1.0f - powf(b1, (float)m->step));
    float inv_bc2 = 1.0f / (1.0f - powf(b2, (float)m->step));

    if (m->cfg.use_f16c_opt) {
        bcir_asm_avx2_f16c_adamw_pool(m->pool, m->n_params, m->params, m->grads,
                                      m->m1_q, m->m1_s, m->m2_q, m->m2_s,
                                      lr, b1, b2, inv_bc1, inv_bc2, eps, wd, gscale);
    } else {
        for (size_t i = 0; i < m->n_params; i++) {
            float g = m->grads[i] * gscale;
            float m1 = b1 * m->m1[i] + (1.0f - b1) * g;
            float m2 = b2 * m->m2[i] + (1.0f - b2) * g * g;
            m->m1[i] = m1; m->m2[i] = m2;
            float w = m->params[i];
            w -= lr * wd * w;
            w -= lr * (m1 * inv_bc1) / (sqrtf(m2 * inv_bc2) + eps);
            m->params[i] = w;
        }
    }
    return gnorm;
}

/* ============================================================================
 * KALMAN-BSDE ADJOINT FILTER STEP (Split-Microbatch Martingale Volatility Z_t)
 *   Given two independent half-batch unbiased gradient observations (g1, g2):
 *     g_bar   = 0.5 * (g1 + g2)
 *     z_var   = 0.25 * (g1 - g2)^2                  (exact unbiased 1-step Var(g_bar))
 *     R_t     = b_r * R_{t-1} + (1 - b_r) * z_var   (bias-corrected high-df EMA of sigma_Z^2)
 *     Q_t     = q_proc * (Y_{t-1}^2 + 1e-12)        (denoised co-state signal drift variance!)
 *     P^-     = P_{t-1} + Q_t
 *     K_t     = clamp(P^- / (P^- + R_hat), 0.02, 0.90)
 *     Y_t     = (1 - K_t) * Y_{t-1} + K_t * g_bar,  P_t = (1 - K_t) * P^-
 *     w      -= lr * wd * w + lr * Y_t / (sqrt(v_hat) + 1e-8)
 * ============================================================================ */
double kv_bsde_step(kv_model *m, const float *g1, const float *g2,
                    float *bsde_y, float *bsde_p, float *bsde_r,
                    float lr, float wd, float clip_norm, float q_proc,
                    double *mean_kalman_gain_out) {
    m->step++;
    if (!m->m2) m->m2 = (float *)calloc(m->n_params, sizeof(float));

    double gn2 = 0.0;
    for (size_t i = 0; i < m->n_params; i++) {
        double gb = 0.5 * ((double)g1[i] + (double)g2[i]);
        gn2 += gb * gb;
    }
    double gnorm = sqrt(gn2);
    float gscale = (gnorm > (double)clip_norm && gnorm > 0.0) ? (float)((double)clip_norm / gnorm) : 1.0f;

    float b2 = 0.95f, br = 0.95f, eps = 1e-8f;
    float inv_bc2 = 1.0f / (1.0f - powf(b2, (float)m->step));
    float inv_bcr = 1.0f / (1.0f - powf(br, (float)m->step));
    double k_sum = 0.0;
    int first = (m->step == 1u);

    for (size_t i = 0; i < m->n_params; i++) {
        float ga = g1[i] * gscale;
        float gb = g2[i] * gscale;
        float gbar = 0.5f * (ga + gb);
        float diff = 0.5f * (ga - gb);
        float z_var = diff * diff;

        float m2 = b2 * m->m2[i] + (1.0f - b2) * gbar * gbar;
        m->m2[i] = m2;
        float vhat = m2 * inv_bc2;

        float rm = br * bsde_r[i] + (1.0f - br) * z_var;
        bsde_r[i] = rm;
        float rhat = rm * inv_bcr + 1e-12f;

        float y_prev = bsde_y[i];
        float sig_pow = y_prev * y_prev + 1e-12f;
        float p_pred = first ? rhat : (bsde_p[i] + q_proc * sig_pow);
        float K = p_pred / (p_pred + rhat);
        if (K < 0.02f) K = 0.02f;
        if (K > 0.90f) K = 0.90f;
        float y_new = first ? gbar : ((1.0f - K) * y_prev + K * gbar);
        bsde_y[i] = y_new;
        bsde_p[i] = (1.0f - K) * p_pred;
        k_sum += (double)K;

        float w = m->params[i];
        w -= lr * wd * w;
        w -= lr * y_new / (sqrtf(vhat) + eps);
        m->params[i] = w;
    }
    if (mean_kalman_gain_out) *mean_kalman_gain_out = k_sum / (double)m->n_params;
    return gnorm;
}
