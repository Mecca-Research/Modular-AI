/*===- bcir_xeon_mixers.c - Exact Forward & Analytical Backward for All 10 Arms ===
 * Implements exact forward + exact reverse-mode AD backward for:
 *   - GQA + RoPE (B0)
 *   - Gated GQA + QK-Norm + RoPE (B1, H2 attn)
 *   - Sliding-Window Gated GQA + QK-Norm (H3 attn)
 *   - NoPE-MLA with compressed KV latent + G1 gate (H1 attn)
 *   - GDN-2 Gated DeltaNet (R1, H1/H2/H3 linear)
 *   - KDA Kimi Delta Attention with vector key decay (R2)
 *   - Decay-Only GLA without delta overwrite (R3)
 *   - Keyed-Wedge Arch-3 symmetric + antisymmetric bilinear memory (G1)
 *   - DeltaProduct 2-step Householder delta rule (W1)
 *   - Canon-A causal depthwise conv4 (H1)
 *
 * Every GEMM dispatches to bcir_asm_avx2_mm_kblock_pool (Haswell-EP assembly).
 * Every per-head attention/recurrent kernel partitions strictly by (b, h) across
 * bcir_tensor_pool_run -> 0-ULP 1T == 2T bit-identical.
 *===------------------------------------------------------------------------===*/
#include "bcir_xeon_bakeoff.h"
#include <immintrin.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

static inline float sigm_f(float x) {
    if (x >= 0.0f) {
        float e = expf(-x);
        return 1.0f / (1.0f + e);
    } else {
        float e = expf(x);
        return e / (1.0f + e);
    }
}

void bcir_rms_bwd_exact(const float *x, const float *g, const float *dy,
                        float *dx, float *dg, size_t rows, size_t width, float eps) {
    for (size_t r = 0; r < rows; ++r) {
        const float *xr = x + r * width;
        const float *dyr = dy + r * width;
        float *dxr = dx + r * width;
        double ss = 0.0, dot = 0.0;
        for (size_t c = 0; c < width; ++c) {
            double xv = (double)xr[c];
            ss += xv * xv;
        }
        double inv = 1.0 / sqrt(ss / (double)width + (double)eps);
        for (size_t c = 0; c < width; ++c) {
            double xn = (double)xr[c] * inv;
            double gv = (double)g[c];
            double dv = (double)dyr[c];
            dot += dv * gv * xn;
            if (dg) dg[c] += (float)(dv * xn);
        }
        double coeff = dot / (double)width;
        for (size_t c = 0; c < width; ++c) {
            double xn = (double)xr[c] * inv;
            double v = ((double)dyr[c] * (double)g[c] - xn * coeff) * inv;
            dxr[c] += (float)v;
        }
    }
}

/* Per-head RMSNorm (QK-Norm) forward & exact backward (deterministic serial dg reduction) */
static void head_rmsnorm_fwd(const float *x, const float *g, float *y, float *inv_out,
                             size_t N, uint32_t H, uint32_t hd, float eps) {
    for (size_t n = 0; n < N; ++n) {
        for (uint32_t h = 0; h < H; ++h) {
            const float *xh = x + (n * H + h) * hd;
            float *yh = y + (n * H + h) * hd;
            double ss = 0.0;
            for (uint32_t j = 0; j < hd; ++j) ss += (double)xh[j] * (double)xh[j];
            float inv = (float)(1.0 / sqrt(ss / (double)hd + (double)eps));
            inv_out[n * H + h] = inv;
            for (uint32_t j = 0; j < hd; ++j) yh[j] = (xh[j] * inv) * g[j];
        }
    }
}

static void head_rmsnorm_bwd(const float *x, const float *g, const float *inv_in,
                             const float *dy, float *dx, float *dg,
                             size_t N, uint32_t H, uint32_t hd) {
    double dg_acc[256];
    memset(dg_acc, 0, hd * sizeof(double));
    for (size_t n = 0; n < N; ++n) {
        for (uint32_t h = 0; h < H; ++h) {
            const float *xh = x + (n * H + h) * hd;
            const float *dyh = dy + (n * H + h) * hd;
            float *dxh = dx + (n * H + h) * hd;
            double inv = (double)inv_in[n * H + h];
            double dot = 0.0;
            for (uint32_t j = 0; j < hd; ++j) {
                double xn = (double)xh[j] * inv;
                dot += (double)dyh[j] * (double)g[j] * xn;
                dg_acc[j] += (double)dyh[j] * xn;
            }
            double coeff = dot / (double)hd;
            for (uint32_t j = 0; j < hd; ++j) {
                double xn = (double)xh[j] * inv;
                dxh[j] = (float)(((double)dyh[j] * (double)g[j] - xn * coeff) * inv);
            }
        }
    }
    for (uint32_t j = 0; j < hd; ++j) dg[j] += (float)dg_acc[j];
}

/* Per-head L2 normalize forward & exact backward (for GDN-2, KDA, GLA, G1, W1) */
static void head_l2norm_fwd(const float *x, float *y, float *inv_out,
                            size_t N, uint32_t H, uint32_t hd) {
    const double eps = 1e-6;
    for (size_t n = 0; n < N; ++n) {
        for (uint32_t h = 0; h < H; ++h) {
            const float *xh = x + (n * H + h) * hd;
            float *yh = y + (n * H + h) * hd;
            double ss = 0.0;
            for (uint32_t j = 0; j < hd; ++j) ss += (double)xh[j] * (double)xh[j];
            float inv = (float)(1.0 / sqrt(ss + eps));
            inv_out[n * H + h] = inv;
            for (uint32_t j = 0; j < hd; ++j) yh[j] = xh[j] * inv;
        }
    }
}

static void head_l2norm_bwd(const float *y, const float *inv_in, const float *dy, float *dx,
                            size_t N, uint32_t H, uint32_t hd) {
    for (size_t n = 0; n < N; ++n) {
        for (uint32_t h = 0; h < H; ++h) {
            const float *yh = y + (n * H + h) * hd;
            const float *dyh = dy + (n * H + h) * hd;
            float *dxh = dx + (n * H + h) * hd;
            double inv = (double)inv_in[n * H + h];
            double dot = 0.0;
            for (uint32_t j = 0; j < hd; ++j) dot += (double)dyh[j] * (double)yh[j];
            for (uint32_t j = 0; j < hd; ++j) {
                dxh[j] = (float)(((double)dyh[j] - (double)yh[j] * dot) * inv);
            }
        }
    }
}

/* Half-split RoPE (exact inverse when inverse=1) */
void bcir_rope_apply(float *x, uint32_t B, uint32_t T, uint32_t H, uint32_t hd,
                     float base, int inverse) {
    uint32_t half = hd / 2u;
    double inv_freq[128];
    for (uint32_t j = 0; j < half; ++j) {
        inv_freq[j] = pow((double)base, -2.0 * (double)j / (double)hd);
    }
    for (uint32_t b = 0; b < B; ++b) {
        for (uint32_t t = 0; t < T; ++t) {
            for (uint32_t h = 0; h < H; ++h) {
                float *v = x + (((size_t)b * T + t) * H + h) * hd;
                for (uint32_t j = 0; j < half; ++j) {
                    double ang = (double)t * inv_freq[j];
                    float cs = (float)cos(ang);
                    float sn = (float)sin(ang);
                    if (inverse) sn = -sn;
                    float a = v[j], c = v[j + half];
                    v[j]        = a * cs - c * sn;
                    v[j + half] = a * sn + c * cs;
                }
            }
        }
    }
}

/* Canon-A causal depthwise conv4 */
void bcir_canon4_fwd(const float *x, const float *w, float *y, uint32_t B, uint32_t T, uint32_t d) {
    for (uint32_t b = 0; b < B; ++b) {
        for (uint32_t t = 0; t < T; ++t) {
            float *yt = y + ((size_t)b * T + t) * d;
            for (uint32_t j = 0; j < d; ++j) {
                float acc = 0.0f;
                const float *wj = w + (size_t)j * 4u;
                for (uint32_t p = 0; p < 4u && p <= t; ++p) {
                    acc += wj[p] * x[((size_t)b * T + (t - p)) * d + j];
                }
                yt[j] = acc;
            }
        }
    }
}

void bcir_canon4_bwd(const float *x, const float *w, const float *dy, float *dx, float *dw,
                     uint32_t B, uint32_t T, uint32_t d) {
    for (uint32_t b = 0; b < B; ++b) {
        for (uint32_t t = 0; t < T; ++t) {
            const float *dyt = dy + ((size_t)b * T + t) * d;
            for (uint32_t j = 0; j < d; ++j) {
                float *dwj = dw + (size_t)j * 4u;
                const float *wj = w + (size_t)j * 4u;
                float g = dyt[j];
                for (uint32_t p = 0; p < 4u && p <= t; ++p) {
                    size_t idx = ((size_t)b * T + (t - p)) * d + j;
                    dwj[p] += g * x[idx];
                    dx[idx] += g * wj[p];
                }
            }
        }
    }
}

/* ============================================================================
 * Parallel Causal / SWA Attention Forward & Backward (Disjoint per (b, h))
 * ============================================================================ */
typedef struct {
    const float *q; const float *k; const float *v;
    float *probs; float *out;
    uint32_t B, T, H, H_kv, hd, window;
} attn_fwd_job;

static void attn_fwd_task(void *ctx, size_t task) {
    const attn_fwd_job *j = (const attn_fwd_job *)ctx;
    uint32_t b = (uint32_t)(task / j->H);
    uint32_t h = (uint32_t)(task % j->H);
    uint32_t kv_h = h / (j->H / j->H_kv);
    float scale = 1.0f / sqrtf((float)j->hd);
    size_t T = j->T, hd = j->hd;
    float *P = j->probs + ((size_t)b * j->H + h) * T * T;

    for (size_t t = 0; t < T; ++t) {
        const float *qt = j->q + (((size_t)b * T + t) * j->H + h) * hd;
        size_t s0 = (j->window > 0u && t + 1u > j->window) ? (t + 1u - j->window) : 0u;
        float *pr = P + t * T;
        float mx = -1e30f;
        for (size_t s = 0; s < s0; ++s) pr[s] = 0.0f;
        for (size_t s = s0; s <= t; ++s) {
            const float *ks = j->k + (((size_t)b * T + s) * j->H_kv + kv_h) * hd;
            float dot = 0.0f;
            for (size_t d = 0; d < hd; ++d) dot += qt[d] * ks[d];
            float sc = dot * scale;
            pr[s] = sc;
            if (sc > mx) mx = sc;
        }
        double sum = 0.0;
        for (size_t s = s0; s <= t; ++s) {
            float e = expf(pr[s] - mx);
            pr[s] = e;
            sum += (double)e;
        }
        float inv_s = (float)(1.0 / sum);
        for (size_t s = s0; s <= t; ++s) pr[s] *= inv_s;
        for (size_t s = t + 1u; s < T; ++s) pr[s] = 0.0f;

        float *ot = j->out + (((size_t)b * T + t) * j->H + h) * hd;
        memset(ot, 0, hd * sizeof(float));
        for (size_t s = s0; s <= t; ++s) {
            float w = pr[s];
            const float *vs = j->v + (((size_t)b * T + s) * j->H_kv + kv_h) * hd;
            for (size_t d = 0; d < hd; ++d) ot[d] += w * vs[d];
        }
    }
}

typedef struct {
    const float *q; const float *k; const float *v;
    const float *probs; const float *dout;
    float *dq; float *dk_per_qh; float *dv_per_qh; /* per query head -> zero race -> deterministic reduction! */
    uint32_t B, T, H, H_kv, hd, window;
} attn_bwd_job;

static void attn_bwd_task(void *ctx, size_t task) {
    const attn_bwd_job *j = (const attn_bwd_job *)ctx;
    uint32_t b = (uint32_t)(task / j->H);
    uint32_t h = (uint32_t)(task % j->H);
    uint32_t kv_h = h / (j->H / j->H_kv);
    float scale = 1.0f / sqrtf((float)j->hd);
    size_t T = j->T, hd = j->hd;
    const float *P = j->probs + ((size_t)b * j->H + h) * T * T;
    float *dk_h = j->dk_per_qh + ((size_t)b * j->H + h) * T * hd;
    float *dv_h = j->dv_per_qh + ((size_t)b * j->H + h) * T * hd;
    memset(dk_h, 0, T * hd * sizeof(float));
    memset(dv_h, 0, T * hd * sizeof(float));

    float *dp = (float *)malloc(T * sizeof(float));
    for (size_t t = 0; t < T; ++t) {
        const float *qt = j->q + (((size_t)b * T + t) * j->H + h) * hd;
        const float *dot_v = j->dout + (((size_t)b * T + t) * j->H + h) * hd;
        float *dqt = j->dq + (((size_t)b * T + t) * j->H + h) * hd;
        memset(dqt, 0, hd * sizeof(float));
        size_t s0 = (j->window > 0u && t + 1u > j->window) ? (t + 1u - j->window) : 0u;
        const float *pr = P + t * T;

        double p_dot_dp = 0.0;
        for (size_t s = s0; s <= t; ++s) {
            const float *vs = j->v + (((size_t)b * T + s) * j->H_kv + kv_h) * hd;
            float w = pr[s];
            float *dvs = dv_h + s * hd;
            float g = 0.0f;
            for (size_t d = 0; d < hd; ++d) {
                g += dot_v[d] * vs[d];
                dvs[d] += w * dot_v[d];
            }
            dp[s] = g;
            p_dot_dp += (double)w * (double)g;
        }
        for (size_t s = s0; s <= t; ++s) {
            float ds = pr[s] * (dp[s] - (float)p_dot_dp) * scale;
            const float *ks = j->k + (((size_t)b * T + s) * j->H_kv + kv_h) * hd;
            float *dks = dk_h + s * hd;
            for (size_t d = 0; d < hd; ++d) {
                dqt[d] += ds * ks[d];
                dks[d] += ds * qt[d];
            }
        }
    }
    free(dp);
}

/* ============================================================================
 * Parallel AVX2-Accelerated Linear-Recurrent Kernels: GDN-2, KDA, GLA, G1, W1
 * Each head has state S[hd x hd] (32x32 = 4 KiB -> 100% resident in Haswell L1d!)
 * Disjoint per (b, h) -> 0-ULP 1T == 2T bit-identical!
 * ============================================================================ */
static inline float avx2_dot(const float *a, const float *b, uint32_t hd) {
    float s = 0.0f;
    uint32_t j = 0;
#ifdef __AVX2__
    __m256 acc = _mm256_setzero_ps();
    for (; j + 8u <= hd; j += 8u) {
        acc = _mm256_fmadd_ps(_mm256_loadu_ps(a + j), _mm256_loadu_ps(b + j), acc);
    }
    float tmp[8]; _mm256_storeu_ps(tmp, acc);
    for (int k = 0; k < 8; ++k) s += tmp[k];
#endif
    for (; j < hd; ++j) s += a[j] * b[j];
    return s;
}

typedef struct {
    bcir_mixer_kind kind;
    const float *q; const float *k; const float *v;
    const float *a; const float *b; const float *wedge_lam;
    float *out; float *states; float *states2;
    uint32_t B, T, H, hd;
    int save_states;
} rec_fwd_job;

static void rec_fwd_task(void *ctx, size_t task) {
    const rec_fwd_job *j = (const rec_fwd_job *)ctx;
    uint32_t bi = (uint32_t)(task / j->H);
    uint32_t h  = (uint32_t)(task % j->H);
    uint32_t hd = j->hd, H = j->H, T = j->T;
    size_t st_sz = (size_t)hd * hd;
    float S[64 * 64]; /* up to hd=64 -> 16 KiB stack, fits in L1d */
    memset(S, 0, st_sz * sizeof(float));
    float lam = (j->kind == MIX_WEDGE) ? tanhf(j->wedge_lam[h]) : 0.0f;

    for (uint32_t t = 0; t < T; ++t) {
        size_t nt = (size_t)bi * T + t;
        size_t off_h = (nt * H + h) * hd;
        const float *qt = j->q + off_h;
        float *ot = j->out + off_h;
        if (j->save_states) {
            memcpy(j->states + ((nt * H + h) * st_sz), S, st_sz * sizeof(float));
        }

        if (j->kind == MIX_GDN2) {
            const float *kt = j->k + off_h;
            const float *vt = j->v + off_h;
            float al = j->a[nt * H + h];
            float be = j->b[nt * H + h];
            for (uint32_t i = 0; i < hd; ++i) {
                float *Si = S + i * hd;
                float ri = avx2_dot(Si, kt, hd);
                float u = be * (vt[i] - al * ri);
                uint32_t c = 0;
#ifdef __AVX2__
                __m256 val = _mm256_set1_ps(al), vu = _mm256_set1_ps(u);
                for (; c + 8u <= hd; c += 8u) {
                    __m256 sv = _mm256_mul_ps(val, _mm256_loadu_ps(Si + c));
                    sv = _mm256_fmadd_ps(vu, _mm256_loadu_ps(kt + c), sv);
                    _mm256_storeu_ps(Si + c, sv);
                }
#endif
                for (; c < hd; ++c) Si[c] = al * Si[c] + u * kt[c];
                ot[i] = avx2_dot(Si, qt, hd);
            }
        } else if (j->kind == MIX_GLA) {
            const float *kt = j->k + off_h;
            const float *vt = j->v + off_h;
            float al = j->a[nt * H + h];
            float be = j->b[nt * H + h];
            for (uint32_t i = 0; i < hd; ++i) {
                float *Si = S + i * hd;
                float u = be * vt[i];
                uint32_t c = 0;
#ifdef __AVX2__
                __m256 val = _mm256_set1_ps(al), vu = _mm256_set1_ps(u);
                for (; c + 8u <= hd; c += 8u) {
                    __m256 sv = _mm256_mul_ps(val, _mm256_loadu_ps(Si + c));
                    sv = _mm256_fmadd_ps(vu, _mm256_loadu_ps(kt + c), sv);
                    _mm256_storeu_ps(Si + c, sv);
                }
#endif
                for (; c < hd; ++c) Si[c] = al * Si[c] + u * kt[c];
                ot[i] = avx2_dot(Si, qt, hd);
            }
        } else if (j->kind == MIX_KDA) {
            const float *kt = j->k + off_h;
            const float *vt = j->v + off_h;
            const float *al = j->a + off_h; /* vector decay [hd] */
            float be = j->b[nt * H + h];
            float ak[64];
            for (uint32_t c = 0; c < hd; ++c) ak[c] = al[c] * kt[c];
            for (uint32_t i = 0; i < hd; ++i) {
                float *Si = S + i * hd;
                float ri = avx2_dot(Si, ak, hd);
                float u = be * (vt[i] - ri);
                uint32_t c = 0;
#ifdef __AVX2__
                __m256 vu = _mm256_set1_ps(u);
                for (; c + 8u <= hd; c += 8u) {
                    __m256 sv = _mm256_mul_ps(_mm256_loadu_ps(Si + c), _mm256_loadu_ps(al + c));
                    sv = _mm256_fmadd_ps(vu, _mm256_loadu_ps(kt + c), sv);
                    _mm256_storeu_ps(Si + c, sv);
                }
#endif
                for (; c < hd; ++c) Si[c] = Si[c] * al[c] + u * kt[c];
                ot[i] = avx2_dot(Si, qt, hd);
            }
        } else if (j->kind == MIX_WEDGE) {
            const float *kt = j->k + off_h;
            const float *vt = j->v + off_h;
            float al = j->a[nt * H + h];
            float be = j->b[nt * H + h];
            float u[64];
            for (uint32_t i = 0; i < hd; ++i) {
                float ri = avx2_dot(S + i * hd, kt, hd);
                u[i] = be * (vt[i] - al * ri);
            }
            for (uint32_t i = 0; i < hd; ++i) {
                float *Si = S + i * hd;
                float ui = u[i], lki = -lam * kt[i];
                for (uint32_t c = 0; c < hd; ++c) {
                    Si[c] = al * Si[c] + ui * kt[c] + lki * u[c];
                }
                ot[i] = avx2_dot(Si, qt, hd);
            }
        } else if (j->kind == MIX_DPROD2) {
            /* 2 sequential Householder delta steps per token */
            size_t off_k1 = (nt * (2u * H) + h) * hd;
            size_t off_k2 = (nt * (2u * H) + H + h) * hd;
            const float *k1 = j->k + off_k1, *k2 = j->k + off_k2;
            const float *v1 = j->v + off_k1, *v2 = j->v + off_k2;
            float al = j->a[nt * H + h];
            float b1 = j->b[nt * (2u * H) + h];
            float b2 = j->b[nt * (2u * H) + H + h];
            for (uint32_t i = 0; i < hd; ++i) {
                float *Si = S + i * hd;
                float r1 = avx2_dot(Si, k1, hd);
                float u1 = b1 * (v1[i] - al * r1);
                for (uint32_t c = 0; c < hd; ++c) Si[c] = al * Si[c] + u1 * k1[c];
            }
            if (j->save_states) {
                memcpy(j->states2 + ((nt * H + h) * st_sz), S, st_sz * sizeof(float));
            }
            for (uint32_t i = 0; i < hd; ++i) {
                float *Si = S + i * hd;
                float r2 = avx2_dot(Si, k2, hd);
                float u2 = b2 * (v2[i] - r2);
                for (uint32_t c = 0; c < hd; ++c) Si[c] = Si[c] + u2 * k2[c];
                ot[i] = avx2_dot(Si, qt, hd);
            }
        }
    }
}

typedef struct {
    bcir_mixer_kind kind;
    const float *q; const float *k; const float *v;
    const float *a; const float *b; const float *wedge_lam;
    const float *states; const float *states2;
    const float *dout;
    float *dq; float *dk; float *dv; float *da; float *db;
    float *dwedge_lam_per_bh; /* [B * H] -> reduced deterministically after pool */
    uint32_t B, T, H, hd;
} rec_bwd_job;

static void rec_bwd_task(void *ctx, size_t task) {
    const rec_bwd_job *j = (const rec_bwd_job *)ctx;
    uint32_t bi = (uint32_t)(task / j->H);
    uint32_t h  = (uint32_t)(task % j->H);
    uint32_t hd = j->hd, H = j->H, T = j->T;
    size_t st_sz = (size_t)hd * hd;
    float dS[64 * 64], S_cur[64 * 64];
    memset(dS, 0, st_sz * sizeof(float));
    float lam = (j->kind == MIX_WEDGE) ? tanhf(j->wedge_lam[h]) : 0.0f;
    double dlam_acc = 0.0;

    for (int t = (int)T - 1; t >= 0; --t) {
        size_t nt = (size_t)bi * T + (size_t)t;
        size_t off_h = (nt * H + h) * hd;
        const float *qt = j->q + off_h;
        const float *dot_v = j->dout + off_h;
        float *dqt = j->dq + off_h;
        const float *S_prev = j->states + ((nt * H + h) * st_sz);

        if (j->kind == MIX_GDN2) {
            const float *kt = j->k + off_h;
            const float *vt = j->v + off_h;
            float al = j->a[nt * H + h];
            float be = j->b[nt * H + h];
            float r[64], delta[64];
            /* Reconstruct S_cur in L1d */
            for (uint32_t i = 0; i < hd; ++i) {
                const float *Sp = S_prev + i * hd;
                float *Sc = S_cur + i * hd;
                r[i] = avx2_dot(Sp, kt, hd);
                delta[i] = vt[i] - al * r[i];
                float u = be * delta[i];
                for (uint32_t c = 0; c < hd; ++c) Sc[c] = al * Sp[c] + u * kt[c];
            }
            /* dS += dout (x) q, dq = S_cur^T @ dout */
            memset(dqt, 0, hd * sizeof(float));
            for (uint32_t i = 0; i < hd; ++i) {
                float di = dot_v[i];
                float *dSi = dS + i * hd;
                const float *Sc = S_cur + i * hd;
                for (uint32_t c = 0; c < hd; ++c) {
                    dSi[c] += di * qt[c];
                    dqt[c] += Sc[c] * di;
                }
            }
            float w[64], ddelta[64], dr[64];
            float db_val = 0.0f, da_val = 0.0f;
            float *dkt = j->dk + off_h;
            float *dvt = j->dv + off_h;
            memset(dkt, 0, hd * sizeof(float));
            for (uint32_t i = 0; i < hd; ++i) {
                const float *dSi = dS + i * hd;
                const float *Sp = S_prev + i * hd;
                w[i] = avx2_dot(dSi, kt, hd);
                db_val += w[i] * delta[i];
                ddelta[i] = be * w[i];
                dvt[i] = ddelta[i];
                dr[i] = -al * ddelta[i];
                da_val += avx2_dot(dSi, Sp, hd) - ddelta[i] * r[i];
                float u = be * delta[i], dri = dr[i];
                for (uint32_t c = 0; c < hd; ++c) {
                    dkt[c] += dSi[c] * u + Sp[c] * dri;
                }
            }
            j->da[nt * H + h] = da_val;
            j->db[nt * H + h] = db_val;
            for (uint32_t i = 0; i < hd; ++i) {
                float *dSi = dS + i * hd;
                float dri = dr[i];
                uint32_t c = 0;
#ifdef __AVX2__
                __m256 val = _mm256_set1_ps(al), vdr = _mm256_set1_ps(dri);
                for (; c + 8u <= hd; c += 8u) {
                    __m256 v = _mm256_mul_ps(val, _mm256_loadu_ps(dSi + c));
                    v = _mm256_fmadd_ps(vdr, _mm256_loadu_ps(kt + c), v);
                    _mm256_storeu_ps(dSi + c, v);
                }
#endif
                for (; c < hd; ++c) dSi[c] = al * dSi[c] + dri * kt[c];
            }
        } else if (j->kind == MIX_GLA) {
            const float *kt = j->k + off_h;
            const float *vt = j->v + off_h;
            float al = j->a[nt * H + h];
            float be = j->b[nt * H + h];
            for (uint32_t i = 0; i < hd; ++i) {
                const float *Sp = S_prev + i * hd;
                float *Sc = S_cur + i * hd;
                float u = be * vt[i];
                for (uint32_t c = 0; c < hd; ++c) Sc[c] = al * Sp[c] + u * kt[c];
            }
            memset(dqt, 0, hd * sizeof(float));
            for (uint32_t i = 0; i < hd; ++i) {
                float di = dot_v[i];
                float *dSi = dS + i * hd;
                const float *Sc = S_cur + i * hd;
                for (uint32_t c = 0; c < hd; ++c) {
                    dSi[c] += di * qt[c];
                    dqt[c] += Sc[c] * di;
                }
            }
            float db_val = 0.0f, da_val = 0.0f;
            float *dkt = j->dk + off_h;
            float *dvt = j->dv + off_h;
            memset(dkt, 0, hd * sizeof(float));
            for (uint32_t i = 0; i < hd; ++i) {
                float *dSi = dS + i * hd;
                const float *Sp = S_prev + i * hd;
                float wi = avx2_dot(dSi, kt, hd);
                db_val += wi * vt[i];
                dvt[i] = be * wi;
                da_val += avx2_dot(dSi, Sp, hd);
                float u = be * vt[i];
                for (uint32_t c = 0; c < hd; ++c) {
                    dkt[c] += dSi[c] * u;
                    dSi[c] *= al;
                }
            }
            j->da[nt * H + h] = da_val;
            j->db[nt * H + h] = db_val;
        } else if (j->kind == MIX_KDA) {
            const float *kt = j->k + off_h;
            const float *vt = j->v + off_h;
            const float *al = j->a + off_h;
            float be = j->b[nt * H + h];
            float ak[64], delta[64];
            for (uint32_t c = 0; c < hd; ++c) ak[c] = al[c] * kt[c];
            for (uint32_t i = 0; i < hd; ++i) {
                const float *Sp = S_prev + i * hd;
                float *Sc = S_cur + i * hd;
                float ri = avx2_dot(Sp, ak, hd);
                delta[i] = vt[i] - ri;
                float u = be * delta[i];
                for (uint32_t c = 0; c < hd; ++c) Sc[c] = Sp[c] * al[c] + u * kt[c];
            }
            memset(dqt, 0, hd * sizeof(float));
            for (uint32_t i = 0; i < hd; ++i) {
                float di = dot_v[i];
                float *dSi = dS + i * hd;
                const float *Sc = S_cur + i * hd;
                for (uint32_t c = 0; c < hd; ++c) {
                    dSi[c] += di * qt[c];
                    dqt[c] += Sc[c] * di;
                }
            }
            float db_val = 0.0f, dr[64], g_col[64];
            float *dkt = j->dk + off_h;
            float *dvt = j->dv + off_h;
            float *dat = j->da + off_h;
            memset(dkt, 0, hd * sizeof(float));
            memset(dat, 0, hd * sizeof(float));
            memset(g_col, 0, hd * sizeof(float));
            for (uint32_t i = 0; i < hd; ++i) {
                const float *dSi = dS + i * hd;
                const float *Sp = S_prev + i * hd;
                float wi = avx2_dot(dSi, kt, hd);
                db_val += wi * delta[i];
                float dd = be * wi;
                dvt[i] = dd;
                dr[i] = -dd;
                float u = be * delta[i], dri = dr[i];
                for (uint32_t c = 0; c < hd; ++c) {
                    dat[c] += dSi[c] * Sp[c];
                    dkt[c] += dSi[c] * u;
                    g_col[c] += Sp[c] * dri;
                }
            }
            for (uint32_t c = 0; c < hd; ++c) {
                dat[c] += g_col[c] * kt[c];
                dkt[c] += g_col[c] * al[c];
            }
            j->db[nt * H + h] = db_val;
            for (uint32_t i = 0; i < hd; ++i) {
                float *dSi = dS + i * hd;
                float dri = dr[i];
                for (uint32_t c = 0; c < hd; ++c) dSi[c] = dSi[c] * al[c] + dri * ak[c];
            }
        } else if (j->kind == MIX_WEDGE) {
            const float *kt = j->k + off_h;
            const float *vt = j->v + off_h;
            float al = j->a[nt * H + h];
            float be = j->b[nt * H + h];
            float r[64], delta[64], u[64];
            for (uint32_t i = 0; i < hd; ++i) {
                r[i] = avx2_dot(S_prev + i * hd, kt, hd);
                delta[i] = vt[i] - al * r[i];
                u[i] = be * delta[i];
            }
            for (uint32_t i = 0; i < hd; ++i) {
                const float *Sp = S_prev + i * hd;
                float *Sc = S_cur + i * hd;
                float ui = u[i], lki = -lam * kt[i];
                for (uint32_t c = 0; c < hd; ++c) Sc[c] = al * Sp[c] + ui * kt[c] + lki * u[c];
            }
            memset(dqt, 0, hd * sizeof(float));
            for (uint32_t i = 0; i < hd; ++i) {
                float di = dot_v[i];
                float *dSi = dS + i * hd;
                const float *Sc = S_cur + i * hd;
                for (uint32_t c = 0; c < hd; ++c) {
                    dSi[c] += di * qt[c];
                    dqt[c] += Sc[c] * di;
                }
            }
            float w1[64], w2[64], dsu[64], dstu[64], dr[64];
            memset(w2, 0, hd * sizeof(float));
            memset(dstu, 0, hd * sizeof(float));
            for (uint32_t i = 0; i < hd; ++i) {
                const float *dSi = dS + i * hd;
                w1[i] = avx2_dot(dSi, kt, hd);
                dsu[i] = avx2_dot(dSi, u, hd);
                float ki = kt[i], ui = u[i];
                for (uint32_t c = 0; c < hd; ++c) {
                    w2[c] += dSi[c] * ki;
                    dstu[c] += dSi[c] * ui;
                }
            }
            float db_val = 0.0f, da_val = 0.0f;
            float *dkt = j->dk + off_h;
            float *dvt = j->dv + off_h;
            memset(dkt, 0, hd * sizeof(float));
            for (uint32_t i = 0; i < hd; ++i) {
                dlam_acc -= (double)w2[i] * (double)u[i];
                float dui = w1[i] - lam * w2[i];
                db_val += dui * delta[i];
                float dd = be * dui;
                dvt[i] = dd;
                dr[i] = -al * dd;
                da_val += avx2_dot(dS + i * hd, S_prev + i * hd, hd) - dd * r[i];
                const float *Sp = S_prev + i * hd;
                float dri = dr[i];
                for (uint32_t c = 0; c < hd; ++c) dkt[c] += Sp[c] * dri;
            }
            for (uint32_t c = 0; c < hd; ++c) dkt[c] += dstu[c] - lam * dsu[c];
            j->da[nt * H + h] = da_val;
            j->db[nt * H + h] = db_val;
            for (uint32_t i = 0; i < hd; ++i) {
                float *dSi = dS + i * hd;
                float dri = dr[i];
                for (uint32_t c = 0; c < hd; ++c) dSi[c] = al * dSi[c] + dri * kt[c];
            }
        } else if (j->kind == MIX_DPROD2) {
            size_t off_k1 = (nt * (2u * H) + h) * hd;
            size_t off_k2 = (nt * (2u * H) + H + h) * hd;
            const float *k1 = j->k + off_k1, *k2 = j->k + off_k2;
            const float *v1 = j->v + off_k1, *v2 = j->v + off_k2;
            float al = j->a[nt * H + h];
            float b1 = j->b[nt * (2u * H) + h];
            float b2 = j->b[nt * (2u * H) + H + h];
            const float *S_mid = j->states2 + ((nt * H + h) * st_sz);

            /* Reconstruct S_cur from S_mid */
            float r2[64], del2[64];
            for (uint32_t i = 0; i < hd; ++i) {
                const float *Sm = S_mid + i * hd;
                float *Sc = S_cur + i * hd;
                r2[i] = avx2_dot(Sm, k2, hd);
                del2[i] = v2[i] - r2[i];
                float u2 = b2 * del2[i];
                for (uint32_t c = 0; c < hd; ++c) Sc[c] = Sm[c] + u2 * k2[c];
            }
            memset(dqt, 0, hd * sizeof(float));
            for (uint32_t i = 0; i < hd; ++i) {
                float di = dot_v[i];
                float *dSi = dS + i * hd;
                const float *Sc = S_cur + i * hd;
                for (uint32_t c = 0; c < hd; ++c) {
                    dSi[c] += di * qt[c];
                    dqt[c] += Sc[c] * di;
                }
            }
            /* Reverse substep 2 (alpha = 1.0) */
            float db2_val = 0.0f, dr2[64];
            float *dk2 = j->dk + off_k2, *dv2 = j->dv + off_k2;
            memset(dk2, 0, hd * sizeof(float));
            for (uint32_t i = 0; i < hd; ++i) {
                const float *dSi = dS + i * hd;
                const float *Sm = S_mid + i * hd;
                float wi = avx2_dot(dSi, k2, hd);
                db2_val += wi * del2[i];
                float dd = b2 * wi;
                dv2[i] = dd;
                dr2[i] = -dd;
                float u2 = b2 * del2[i], dri = dr2[i];
                for (uint32_t c = 0; c < hd; ++c) dk2[c] += dSi[c] * u2 + Sm[c] * dri;
            }
            j->db[nt * (2u * H) + H + h] = db2_val;
            for (uint32_t i = 0; i < hd; ++i) {
                float *dSi = dS + i * hd;
                float dri = dr2[i];
                for (uint32_t c = 0; c < hd; ++c) dSi[c] = dSi[c] + dri * k2[c];
            }
            /* Reverse substep 1 (alpha = al, S_prev -> S_mid) */
            float r1[64], del1[64], dr1[64];
            float db1_val = 0.0f, da_val = 0.0f;
            float *dk1 = j->dk + off_k1, *dv1 = j->dv + off_k1;
            memset(dk1, 0, hd * sizeof(float));
            for (uint32_t i = 0; i < hd; ++i) {
                const float *Sp = S_prev + i * hd;
                const float *dSi = dS + i * hd;
                r1[i] = avx2_dot(Sp, k1, hd);
                del1[i] = v1[i] - al * r1[i];
                float wi = avx2_dot(dSi, k1, hd);
                db1_val += wi * del1[i];
                float dd = b1 * wi;
                dv1[i] = dd;
                dr1[i] = -al * dd;
                da_val += avx2_dot(dSi, Sp, hd) - dd * r1[i];
                float u1 = b1 * del1[i], dri = dr1[i];
                for (uint32_t c = 0; c < hd; ++c) dk1[c] += dSi[c] * u1 + Sp[c] * dri;
            }
            j->da[nt * H + h] = da_val;
            j->db[nt * (2u * H) + h] = db1_val;
            for (uint32_t i = 0; i < hd; ++i) {
                float *dSi = dS + i * hd;
                float dri = dr1[i];
                for (uint32_t c = 0; c < hd; ++c) dSi[c] = al * dSi[c] + dri * k1[c];
            }
        }
    }
    if (j->kind == MIX_WEDGE) {
        j->dwedge_lam_per_bh[bi * H + h] = (float)(dlam_acc * (1.0 - (double)lam * (double)lam));
    }
}

/* ============================================================================
 * Unified Mixer Forward & Backward Dispatchers
 * ============================================================================ */
void bcir_mixer_forward(const bcir_model *m, uint32_t l, bcir_layer_cache *c,
                        const float *xn, float *out, uint32_t B, uint32_t T,
                        int training) {
    const bcir_model_cfg *cfg = &m->cfg;
    const bcir_layer_off *lo = &m->lo[l];
    const float *P = m->params;
    size_t N = (size_t)B * T;
    uint32_t d = cfg->d, H = cfg->heads, H_kv = cfg->kv_heads, hd = cfg->hd;
    uint32_t kv_dim = H_kv * hd;
    bcir_mixer_kind mk = lo->mix;

    /* Short causal depthwise conv4 on all recurrent linear mixers (canonical GDN-2/KDA/GLA/G1/W1)
     * plus H1 Canon-A */
    const float *x_src = xn;
    int has_conv = (mk >= MIX_GDN2);
    if (has_conv) {
        bcir_canon4_fwd(xn, P + lo->canon_w, c->xc, B, T, d);
        x_src = c->xc;
    }

    if (mk == MIX_GQA || mk == MIX_GATED_GQA || mk == MIX_SWA) {
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, d, 1.0f, x_src, P + lo->wq, 0.0f, c->q);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, kv_dim, d, 1.0f, x_src, P + lo->wk, 0.0f, c->k);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, kv_dim, d, 1.0f, x_src, P + lo->wv, 0.0f, c->v);

        float *q_use = c->q;
        float *k_use = c->k;
        if (mk == MIX_GATED_GQA || mk == MIX_SWA) {
            head_rmsnorm_fwd(c->q, P + lo->q_norm, c->q_normed, c->q_inv, N, H, hd, cfg->rms_eps);
            head_rmsnorm_fwd(c->k, P + lo->k_norm, c->k_normed, c->k_inv, N, H_kv, hd, cfg->rms_eps);
            q_use = c->q_normed;
            k_use = c->k_normed;
        }
        bcir_rope_apply(q_use, B, T, H, hd, cfg->rope_base, 0);
        bcir_rope_apply(k_use, B, T, H_kv, hd, cfg->rope_base, 0);

        attn_fwd_job aj = { q_use, k_use, c->v, c->attn_probs, c->mix_pre_gate,
                            B, T, H, H_kv, hd, (mk == MIX_SWA) ? cfg->swa_window : 0u };
        bcir_tensor_pool_run(m->pool, attn_fwd_task, &aj, (size_t)B * H);

        if (mk == MIX_GATED_GQA || mk == MIX_SWA) {
            bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, d, 1.0f, x_src, P + lo->wg_out, 0.0f, c->out_gate);
            for (size_t i = 0; i < N * d; ++i) {
                float sg = sigm_f(c->out_gate[i]);
                c->out_gate[i] = sg;
                c->mix_post_gate[i] = c->mix_pre_gate[i] * sg;
            }
            bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, d, 1.0f, c->mix_post_gate, P + lo->wo, 0.0f, out);
        } else {
            bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, d, 1.0f, c->mix_pre_gate, P + lo->wo, 0.0f, out);
        }
    } else if (mk == MIX_MLA) {
        /* NoPE-MLA: compressed KV latent + RMSNorm + up-proj K/V + full causal attention + G1 gate */
        uint32_t dc = cfg->mla_dc;
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, d, 1.0f, x_src, P + lo->wq, 0.0f, c->q);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, dc, d, 1.0f, x_src, P + lo->w_dkv, 0.0f, c->c_kv_raw);
        bcir_asm_avx2_rmsnorm_fwd_pool(m->pool, N, dc, cfg->rms_eps, c->c_kv_raw, P + lo->kv_norm, c->c_kv);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, dc, 1.0f, c->c_kv, P + lo->w_uk, 0.0f, c->k);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, dc, 1.0f, c->c_kv, P + lo->w_uv, 0.0f, c->v);
        head_rmsnorm_fwd(c->q, P + lo->q_norm, c->q_normed, c->q_inv, N, H, hd, cfg->rms_eps);
        head_rmsnorm_fwd(c->k, P + lo->k_norm, c->k_normed, c->k_inv, N, H, hd, cfg->rms_eps);

        /* NoPE: zero positional encoding on MLA layer per Arch-7d! */
        attn_fwd_job aj = { c->q_normed, c->k_normed, c->v, c->attn_probs, c->mix_pre_gate,
                            B, T, H, H, hd, 0u };
        bcir_tensor_pool_run(m->pool, attn_fwd_task, &aj, (size_t)B * H);

        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, d, 1.0f, x_src, P + lo->wg_out, 0.0f, c->out_gate);
        for (size_t i = 0; i < N * d; ++i) {
            float sg = sigm_f(c->out_gate[i]);
            c->out_gate[i] = sg;
            c->mix_post_gate[i] = c->mix_pre_gate[i] * sg;
        }
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, d, 1.0f, c->mix_post_gate, P + lo->wo, 0.0f, out);
    } else {
        /* Recurrent linear mixers: GDN2, KDA, GLA, WEDGE, DPROD2 */
        uint32_t k_dim = (mk == MIX_DPROD2) ? (2u * d) : d;
        uint32_t k_heads = (mk == MIX_DPROD2) ? (2u * H) : H;
        uint32_t a_dim = (mk == MIX_KDA) ? d : H;
        uint32_t b_dim = (mk == MIX_DPROD2) ? (2u * H) : H;

        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, d, 1.0f, x_src, P + lo->wq, 0.0f, c->q);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, k_dim, d, 1.0f, x_src, P + lo->wk, 0.0f, c->k);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, k_dim, d, 1.0f, x_src, P + lo->wv, 0.0f, c->v);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, a_dim, d, 1.0f, x_src, P + lo->wa, 0.0f, c->a_gate);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, b_dim, d, 1.0f, x_src, P + lo->wb, 0.0f, c->b_gate);

        const float *ba = P + lo->ba;
        const float *bb = P + lo->bb;
        for (size_t n = 0; n < N; ++n) {
            for (uint32_t j = 0; j < a_dim; ++j) c->a_gate[n * a_dim + j] = sigm_f(c->a_gate[n * a_dim + j] + ba[j]);
            for (uint32_t j = 0; j < b_dim; ++j) c->b_gate[n * b_dim + j] = sigm_f(c->b_gate[n * b_dim + j] + bb[j]);
        }

        head_l2norm_fwd(c->q, c->q_normed, c->q_inv, N, H, hd);
        head_l2norm_fwd(c->k, c->k_normed, c->k_inv, N, k_heads, hd);

        rec_fwd_job rj = {
            mk, c->q_normed, c->k_normed, c->v, c->a_gate, c->b_gate,
            (mk == MIX_WEDGE) ? (P + lo->wedge_lam) : NULL,
            c->mix_pre_gate, c->lin_states, c->lin_states2,
            B, T, H, hd, training
        };
        bcir_tensor_pool_run(m->pool, rec_fwd_task, &rj, (size_t)B * H);

        /* Canonical per-head RMSNorm (o_norm) BEFORE G1 output gate (prevents O(T) scale growth!) */
        head_rmsnorm_fwd(c->mix_pre_gate, P + lo->o_norm, c->mix_normed, c->o_inv, N, H, hd, cfg->rms_eps);

        /* Output G1 gate + Wo */
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, d, 1.0f, x_src, P + lo->wg_out, 0.0f, c->out_gate);
        for (size_t i = 0; i < N * d; ++i) {
            float sg = sigm_f(c->out_gate[i]);
            c->out_gate[i] = sg;
            c->mix_post_gate[i] = c->mix_normed[i] * sg;
        }
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, d, 1.0f, c->mix_post_gate, P + lo->wo, 0.0f, out);
    }
}

void bcir_mixer_backward(const bcir_model *m, uint32_t l, const bcir_layer_cache *c,
                         const float *dout, float *dxn, uint32_t B, uint32_t T) {
    const bcir_model_cfg *cfg = &m->cfg;
    const bcir_layer_off *lo = &m->lo[l];
    const float *P = m->params;
    float *G = m->grads;
    size_t N = (size_t)B * T;
    uint32_t d = cfg->d, H = cfg->heads, H_kv = cfg->kv_heads, hd = cfg->hd;
    uint32_t kv_dim = H_kv * hd;
    bcir_mixer_kind mk = lo->mix;

    int has_canon = (mk >= MIX_GDN2);
    const float *x_src = has_canon ? c->xc : c->xn;
    float *dx_src = has_canon ? (float *)calloc(N * d, sizeof(float)) : dxn;

    /* Backward through Wo, optional G1 output gate, and per-head o_norm (recurrent layers) */
    float *d_pre_gate = (float *)calloc(N * d, sizeof(float));
    if (mk != MIX_GQA) {
        const float *gate_in = (mk >= MIX_GDN2) ? c->mix_normed : c->mix_pre_gate;
        float *d_post = (float *)malloc(N * d * sizeof(float));
        float *d_graw = (float *)malloc(N * d * sizeof(float));
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, d, 1.0f, dout, P + lo->wo, 0.0f, d_post);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, d, d, N, 1.0f, dout, c->mix_post_gate, 1.0f, G + lo->wo);
        for (size_t i = 0; i < N * d; ++i) {
            float sg = c->out_gate[i];
            d_pre_gate[i] = d_post[i] * sg;
            d_graw[i] = d_post[i] * gate_in[i] * sg * (1.0f - sg);
        }
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, d, 1.0f, d_graw, P + lo->wg_out, 1.0f, dx_src);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, d, d, N, 1.0f, d_graw, x_src, 1.0f, G + lo->wg_out);
        free(d_post); free(d_graw);
        if (mk >= MIX_GDN2) {
            float *d_raw_o = (float *)malloc(N * d * sizeof(float));
            head_rmsnorm_bwd(c->mix_pre_gate, P + lo->o_norm, c->o_inv, d_pre_gate, d_raw_o, G + lo->o_norm, N, H, hd);
            memcpy(d_pre_gate, d_raw_o, N * d * sizeof(float));
            free(d_raw_o);
        }
    } else {
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, d, 1.0f, dout, P + lo->wo, 0.0f, d_pre_gate);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, d, d, N, 1.0f, dout, c->mix_pre_gate, 1.0f, G + lo->wo);
    }

    if (mk == MIX_GQA || mk == MIX_GATED_GQA || mk == MIX_SWA) {
        const float *q_use = (mk == MIX_GQA) ? c->q : c->q_normed;
        const float *k_use = (mk == MIX_GQA) ? c->k : c->k_normed;
        float *dq_use = (float *)malloc(N * d * sizeof(float));
        float *dk_per_qh = (float *)malloc((size_t)B * H * T * hd * sizeof(float));
        float *dv_per_qh = (float *)malloc((size_t)B * H * T * hd * sizeof(float));
        float *dk_use = (float *)calloc(N * kv_dim, sizeof(float));
        float *dv = (float *)calloc(N * kv_dim, sizeof(float));

        attn_bwd_job bj = { q_use, k_use, c->v, c->attn_probs, d_pre_gate,
                            dq_use, dk_per_qh, dv_per_qh,
                            B, T, H, H_kv, hd, (mk == MIX_SWA) ? cfg->swa_window : 0u };
        bcir_tensor_pool_run(m->pool, attn_bwd_task, &bj, (size_t)B * H);

        /* Deterministic GQA reduction across query heads into kv_heads */
        uint32_t grp = H / H_kv;
        for (uint32_t bi = 0; bi < B; ++bi) {
            for (uint32_t t = 0; t < T; ++t) {
                for (uint32_t kvh = 0; kvh < H_kv; ++kvh) {
                    float *dk_dst = dk_use + (((size_t)bi * T + t) * H_kv + kvh) * hd;
                    float *dv_dst = dv + (((size_t)bi * T + t) * H_kv + kvh) * hd;
                    for (uint32_t g = 0; g < grp; ++g) {
                        uint32_t qh = kvh * grp + g;
                        const float *dk_src = dk_per_qh + (((size_t)bi * H + qh) * T + t) * hd;
                        const float *dv_src = dv_per_qh + (((size_t)bi * H + qh) * T + t) * hd;
                        for (uint32_t j = 0; j < hd; ++j) {
                            dk_dst[j] += dk_src[j];
                            dv_dst[j] += dv_src[j];
                        }
                    }
                }
            }
        }
        free(dk_per_qh); free(dv_per_qh);

        /* Inverse RoPE on dq_use and dk_use */
        bcir_rope_apply(dq_use, B, T, H, hd, cfg->rope_base, 1);
        bcir_rope_apply(dk_use, B, T, H_kv, hd, cfg->rope_base, 1);

        float *dq = dq_use, *dk = dk_use;
        if (mk == MIX_GATED_GQA || mk == MIX_SWA) {
            dq = (float *)malloc(N * d * sizeof(float));
            dk = (float *)malloc(N * kv_dim * sizeof(float));
            head_rmsnorm_bwd(c->q, P + lo->q_norm, c->q_inv, dq_use, dq, G + lo->q_norm, N, H, hd);
            head_rmsnorm_bwd(c->k, P + lo->k_norm, c->k_inv, dk_use, dk, G + lo->k_norm, N, H_kv, hd);
            free(dq_use); free(dk_use);
        }

        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, d, 1.0f, dq, P + lo->wq, 1.0f, dx_src);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, d, d, N, 1.0f, dq, x_src, 1.0f, G + lo->wq);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, kv_dim, 1.0f, dk, P + lo->wk, 1.0f, dx_src);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, kv_dim, d, N, 1.0f, dk, x_src, 1.0f, G + lo->wk);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, kv_dim, 1.0f, dv, P + lo->wv, 1.0f, dx_src);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, kv_dim, d, N, 1.0f, dv, x_src, 1.0f, G + lo->wv);
        free(dq); free(dk); free(dv);
    } else if (mk == MIX_MLA) {
        uint32_t dc = cfg->mla_dc;
        float *dq_n = (float *)malloc(N * d * sizeof(float));
        float *dk_per_qh = (float *)malloc((size_t)B * H * T * hd * sizeof(float));
        float *dv_per_qh = (float *)malloc((size_t)B * H * T * hd * sizeof(float));
        attn_bwd_job bj = { c->q_normed, c->k_normed, c->v, c->attn_probs, d_pre_gate,
                            dq_n, dk_per_qh, dv_per_qh, B, T, H, H, hd, 0u };
        bcir_tensor_pool_run(m->pool, attn_bwd_task, &bj, (size_t)B * H);

        float *dk_n = (float *)malloc(N * d * sizeof(float));
        float *dv   = (float *)malloc(N * d * sizeof(float));
        for (uint32_t bi = 0; bi < B; ++bi) {
            for (uint32_t t = 0; t < T; ++t) {
                for (uint32_t h = 0; h < H; ++h) {
                    memcpy(dk_n + (((size_t)bi * T + t) * H + h) * hd,
                           dk_per_qh + (((size_t)bi * H + h) * T + t) * hd, hd * sizeof(float));
                    memcpy(dv + (((size_t)bi * T + t) * H + h) * hd,
                           dv_per_qh + (((size_t)bi * H + h) * T + t) * hd, hd * sizeof(float));
                }
            }
        }
        free(dk_per_qh); free(dv_per_qh);

        float *dq = (float *)malloc(N * d * sizeof(float));
        float *dk = (float *)malloc(N * d * sizeof(float));
        head_rmsnorm_bwd(c->q, P + lo->q_norm, c->q_inv, dq_n, dq, G + lo->q_norm, N, H, hd);
        head_rmsnorm_bwd(c->k, P + lo->k_norm, c->k_inv, dk_n, dk, G + lo->k_norm, N, H, hd);
        free(dq_n); free(dk_n);

        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, d, 1.0f, dq, P + lo->wq, 1.0f, dx_src);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, d, d, N, 1.0f, dq, x_src, 1.0f, G + lo->wq);

        float *dc_kv = (float *)calloc(N * dc, sizeof(float));
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, dc, d, 1.0f, dk, P + lo->w_uk, 1.0f, dc_kv);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, d, dc, N, 1.0f, dk, c->c_kv, 1.0f, G + lo->w_uk);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, dc, d, 1.0f, dv, P + lo->w_uv, 1.0f, dc_kv);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, d, dc, N, 1.0f, dv, c->c_kv, 1.0f, G + lo->w_uv);

        float *dc_raw = (float *)calloc(N * dc, sizeof(float));
        bcir_rms_bwd_exact(c->c_kv_raw, P + lo->kv_norm, dc_kv, dc_raw, G + lo->kv_norm, N, dc, cfg->rms_eps);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, dc, 1.0f, dc_raw, P + lo->w_dkv, 1.0f, dx_src);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, dc, d, N, 1.0f, dc_raw, x_src, 1.0f, G + lo->w_dkv);
        free(dq); free(dk); free(dv); free(dc_kv); free(dc_raw);
    } else {
        uint32_t k_dim = (mk == MIX_DPROD2) ? (2u * d) : d;
        uint32_t k_heads = (mk == MIX_DPROD2) ? (2u * H) : H;
        uint32_t a_dim = (mk == MIX_KDA) ? d : H;
        uint32_t b_dim = (mk == MIX_DPROD2) ? (2u * H) : H;

        float *dq_n = (float *)malloc(N * d * sizeof(float));
        float *dk_n = (float *)malloc(N * k_dim * sizeof(float));
        float *dv   = (float *)malloc(N * k_dim * sizeof(float));
        float *da   = (float *)malloc(N * a_dim * sizeof(float));
        float *db   = (float *)malloc(N * b_dim * sizeof(float));
        float *dlam_bh = (mk == MIX_WEDGE) ? (float *)calloc((size_t)B * H, sizeof(float)) : NULL;

        rec_bwd_job rj = {
            mk, c->q_normed, c->k_normed, c->v, c->a_gate, c->b_gate,
            (mk == MIX_WEDGE) ? (P + lo->wedge_lam) : NULL,
            c->lin_states, c->lin_states2, d_pre_gate,
            dq_n, dk_n, dv, da, db, dlam_bh, B, T, H, hd
        };
        bcir_tensor_pool_run(m->pool, rec_bwd_task, &rj, (size_t)B * H);

        if (mk == MIX_WEDGE) {
            for (uint32_t bi = 0; bi < B; ++bi)
                for (uint32_t h = 0; h < H; ++h)
                    G[lo->wedge_lam + h] += dlam_bh[bi * H + h];
            free(dlam_bh);
        }

        /* Sigmoid backward + bias gradients for a_gate and b_gate */
        for (size_t n = 0; n < N; ++n) {
            for (uint32_t j = 0; j < a_dim; ++j) {
                float s = c->a_gate[n * a_dim + j];
                float g = da[n * a_dim + j] * s * (1.0f - s);
                da[n * a_dim + j] = g;
                G[lo->ba + j] += g;
            }
            for (uint32_t j = 0; j < b_dim; ++j) {
                float s = c->b_gate[n * b_dim + j];
                float g = db[n * b_dim + j] * s * (1.0f - s);
                db[n * b_dim + j] = g;
                G[lo->bb + j] += g;
            }
        }

        float *dq = (float *)malloc(N * d * sizeof(float));
        float *dk = (float *)malloc(N * k_dim * sizeof(float));
        head_l2norm_bwd(c->q_normed, c->q_inv, dq_n, dq, N, H, hd);
        head_l2norm_bwd(c->k_normed, c->k_inv, dk_n, dk, N, k_heads, hd);
        free(dq_n); free(dk_n);

        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, d, 1.0f, dq, P + lo->wq, 1.0f, dx_src);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, d, d, N, 1.0f, dq, x_src, 1.0f, G + lo->wq);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, k_dim, 1.0f, dk, P + lo->wk, 1.0f, dx_src);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, k_dim, d, N, 1.0f, dk, x_src, 1.0f, G + lo->wk);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, k_dim, 1.0f, dv, P + lo->wv, 1.0f, dx_src);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, k_dim, d, N, 1.0f, dv, x_src, 1.0f, G + lo->wv);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, a_dim, 1.0f, da, P + lo->wa, 1.0f, dx_src);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, a_dim, d, N, 1.0f, da, x_src, 1.0f, G + lo->wa);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, b_dim, 1.0f, db, P + lo->wb, 1.0f, dx_src);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, b_dim, d, N, 1.0f, db, x_src, 1.0f, G + lo->wb);
        free(dq); free(dk); free(dv); free(da); free(db);
    }

    if (has_canon) {
        bcir_canon4_bwd(c->xn, P + lo->canon_w, dx_src, dxn, G + lo->canon_w, B, T, d);
        free(dx_src);
    }
    free(d_pre_gate);
}
