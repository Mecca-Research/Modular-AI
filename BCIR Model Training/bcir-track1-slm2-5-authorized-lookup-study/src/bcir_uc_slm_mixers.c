/*===- bcir_uc_slm_mixers.c - Exact Forward & Analytical Backward Mixers ---===
 * Supports:
 *   - SMIX_GATED_GQA : Gated GQA + QK-Norm + RoPE + optional SLM-8 causal
 *                      UAX #29 clause-word span mask (layers 0..1)
 *   - SMIX_MLA       : NoPE-MLA with compressed KV latent + G1 gate (H1/Hybrid)
 *   - SMIX_GDN2      : Gated DeltaNet + short_conv4 + per-head o_norm + G1 gate
 *
 * Every GEMM uses BCIR's Haswell-EP AVX2+FMA assembly (bcir_asm_avx2_mm_kblock_pool).
 * Every per-head task partitions cleanly by (b, h) -> 0-ULP 1T == 2T determinism.
 *===------------------------------------------------------------------------===*/
#include "bcir_uc_slm.h"
#include <immintrin.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

static inline float sigm_f(float x) {
    if (x >= 0.0f) { float e = expf(-x); return 1.0f / (1.0f + e); }
    float e = expf(x); return e / (1.0f + e);
}

void slm_rms_bwd_exact(const float *x, const float *g, const float *dy,
                       float *dx, float *dg, size_t rows, size_t width, float eps) {
    for (size_t r = 0; r < rows; ++r) {
        const float *xr = x + r * width;
        const float *dyr = dy + r * width;
        float *dxr = dx + r * width;
        double ss = 0.0, dot = 0.0;
        for (size_t c = 0; c < width; ++c) ss += (double)xr[c] * (double)xr[c];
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
            dxr[c] += (float)(((double)dyr[c] * (double)g[c] - xn * coeff) * inv);
        }
    }
}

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

void slm_rope_apply(float *x, uint32_t B, uint32_t T, uint32_t H, uint32_t hd,
                    float base, int inverse) {
    uint32_t half = hd / 2u;
    double inv_freq[128];
    for (uint32_t j = 0; j < half; ++j) inv_freq[j] = pow((double)base, -2.0 * (double)j / (double)hd);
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

void slm_canon4_fwd(const float *x, const float *w, float *y, uint32_t B, uint32_t T, uint32_t d) {
    for (uint32_t b = 0; b < B; ++b) {
        for (uint32_t t = 0; t < T; ++t) {
            float *yt = y + ((size_t)b * T + t) * d;
            for (uint32_t j = 0; j < d; ++j) {
                float acc = 0.0f;
                const float *wj = w + (size_t)j * 4u;
                for (uint32_t p = 0; p < 4u && p <= t; ++p)
                    acc += wj[p] * x[((size_t)b * T + (t - p)) * d + j];
                yt[j] = acc;
            }
        }
    }
}

void slm_canon4_bwd(const float *x, const float *w, const float *dy, float *dx, float *dw,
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
 * Parallel Causal Attention (with optional SLM-8 causal UAX #29 span mask!)
 * ============================================================================ */
typedef struct {
    const float *q; const float *k; const float *v;
    const uint8_t *span_mask; /* NULL => standard causal; non-NULL => [B * T * T] */
    float *probs; float *out;
    uint32_t B, T, H, H_kv, hd;
} attn_fwd_job;

static void attn_fwd_task(void *ctx, size_t task) {
    const attn_fwd_job *j = (const attn_fwd_job *)ctx;
    uint32_t b = (uint32_t)(task / j->H);
    uint32_t h = (uint32_t)(task % j->H);
    uint32_t kv_h = h / (j->H / j->H_kv);
    float scale = 1.0f / sqrtf((float)j->hd);
    size_t T = j->T, hd = j->hd;
    float *P = j->probs + ((size_t)b * j->H + h) * T * T;
    const uint8_t *M = j->span_mask ? (j->span_mask + (size_t)b * T * T) : NULL;

    for (size_t t = 0; t < T; ++t) {
        const float *qt = j->q + (((size_t)b * T + t) * j->H + h) * hd;
        const uint8_t *mt = M ? (M + t * T) : NULL;
        float *pr = P + t * T;
        float mx = -1e30f;
        for (size_t s = 0; s <= t; ++s) {
            if (mt && !mt[s]) { pr[s] = -1e30f; continue; }
            const float *ks = j->k + (((size_t)b * T + s) * j->H_kv + kv_h) * hd;
            float dot = 0.0f;
            for (size_t d = 0; d < hd; ++d) dot += qt[d] * ks[d];
            float sc = dot * scale;
            pr[s] = sc;
            if (sc > mx) mx = sc;
        }
        double sum = 0.0;
        for (size_t s = 0; s <= t; ++s) {
            if (mt && !mt[s]) { pr[s] = 0.0f; continue; }
            float e = expf(pr[s] - mx);
            pr[s] = e;
            sum += (double)e;
        }
        float inv_s = (float)(1.0 / sum);
        for (size_t s = 0; s <= t; ++s) pr[s] *= inv_s;
        for (size_t s = t + 1u; s < T; ++s) pr[s] = 0.0f;

        float *ot = j->out + (((size_t)b * T + t) * j->H + h) * hd;
        memset(ot, 0, hd * sizeof(float));
        for (size_t s = 0; s <= t; ++s) {
            float w = pr[s];
            if (w == 0.0f) continue;
            const float *vs = j->v + (((size_t)b * T + s) * j->H_kv + kv_h) * hd;
            for (size_t d = 0; d < hd; ++d) ot[d] += w * vs[d];
        }
    }
}

typedef struct {
    const float *q; const float *k; const float *v;
    const uint8_t *span_mask;
    const float *probs; const float *dout;
    float *dq; float *dk_per_qh; float *dv_per_qh;
    uint32_t B, T, H, H_kv, hd;
} attn_bwd_job;

static void attn_bwd_task(void *ctx, size_t task) {
    const attn_bwd_job *j = (const attn_bwd_job *)ctx;
    uint32_t b = (uint32_t)(task / j->H);
    uint32_t h = (uint32_t)(task % j->H);
    uint32_t kv_h = h / (j->H / j->H_kv);
    float scale = 1.0f / sqrtf((float)j->hd);
    size_t T = j->T, hd = j->hd;
    const float *P = j->probs + ((size_t)b * j->H + h) * T * T;
    const uint8_t *M = j->span_mask ? (j->span_mask + (size_t)b * T * T) : NULL;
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
        const uint8_t *mt = M ? (M + t * T) : NULL;
        const float *pr = P + t * T;

        double p_dot_dp = 0.0;
        for (size_t s = 0; s <= t; ++s) {
            if (mt && !mt[s]) { dp[s] = 0.0f; continue; }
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
        for (size_t s = 0; s <= t; ++s) {
            if (mt && !mt[s]) continue;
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
 * Parallel AVX2 GDN-2 Linear Recurrent Forward & Backward (L1d-resident S)
 * ============================================================================ */
static inline float avx2_dot(const float *a, const float *b, uint32_t hd) {
    float s = 0.0f;
    uint32_t j = 0;
#ifdef __AVX2__
    __m256 acc = _mm256_setzero_ps();
    for (; j + 8u <= hd; j += 8u)
        acc = _mm256_fmadd_ps(_mm256_loadu_ps(a + j), _mm256_loadu_ps(b + j), acc);
    float tmp[8]; _mm256_storeu_ps(tmp, acc);
    for (int k = 0; k < 8; ++k) s += tmp[k];
#endif
    for (; j < hd; ++j) s += a[j] * b[j];
    return s;
}

typedef struct {
    const float *q; const float *k; const float *v;
    const float *a; const float *b;
    float *out; float *states;
    uint32_t B, T, H, hd;
    int save_states;
} gdn2_fwd_job;

static void gdn2_fwd_task(void *ctx, size_t task) {
    const gdn2_fwd_job *j = (const gdn2_fwd_job *)ctx;
    uint32_t bi = (uint32_t)(task / j->H);
    uint32_t h  = (uint32_t)(task % j->H);
    uint32_t hd = j->hd, H = j->H, T = j->T;
    size_t st_sz = (size_t)hd * hd;
    float S[64 * 64];
    memset(S, 0, st_sz * sizeof(float));

    for (uint32_t t = 0; t < T; ++t) {
        size_t nt = (size_t)bi * T + t;
        size_t off_h = (nt * H + h) * hd;
        const float *qt = j->q + off_h;
        const float *kt = j->k + off_h;
        const float *vt = j->v + off_h;
        float *ot = j->out + off_h;
        if (j->save_states) memcpy(j->states + ((nt * H + h) * st_sz), S, st_sz * sizeof(float));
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
    }
}

typedef struct {
    const float *q; const float *k; const float *v;
    const float *a; const float *b; const float *states; const float *dout;
    float *dq; float *dk; float *dv; float *da; float *db;
    uint32_t B, T, H, hd;
} gdn2_bwd_job;

static void gdn2_bwd_task(void *ctx, size_t task) {
    const gdn2_bwd_job *j = (const gdn2_bwd_job *)ctx;
    uint32_t bi = (uint32_t)(task / j->H);
    uint32_t h  = (uint32_t)(task % j->H);
    uint32_t hd = j->hd, H = j->H, T = j->T;
    size_t st_sz = (size_t)hd * hd;
    float dS[64 * 64], S_cur[64 * 64];
    memset(dS, 0, st_sz * sizeof(float));

    for (int t = (int)T - 1; t >= 0; --t) {
        size_t nt = (size_t)bi * T + (size_t)t;
        size_t off_h = (nt * H + h) * hd;
        const float *qt = j->q + off_h;
        const float *kt = j->k + off_h;
        const float *vt = j->v + off_h;
        const float *dot_v = j->dout + off_h;
        float *dqt = j->dq + off_h;
        const float *S_prev = j->states + ((nt * H + h) * st_sz);
        float al = j->a[nt * H + h];
        float be = j->b[nt * H + h];
        float r[64], delta[64];

        for (uint32_t i = 0; i < hd; ++i) {
            const float *Sp = S_prev + i * hd;
            float *Sc = S_cur + i * hd;
            r[i] = avx2_dot(Sp, kt, hd);
            delta[i] = vt[i] - al * r[i];
            float u = be * delta[i];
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
            for (uint32_t c = 0; c < hd; ++c) dkt[c] += dSi[c] * u + Sp[c] * dri;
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
    }
}

/* ============================================================================
 * Unified Mixer Forward & Backward Dispatchers
 * ============================================================================ */
void slm_mixer_forward(const slm_model *m, uint32_t l, slm_layer_cache *c,
                       const float *xn, const uint8_t *span_mask, float *out,
                       uint32_t B, uint32_t T, int training) {
    const slm_model_cfg *cfg = &m->cfg;
    const slm_layer_off *lo = &m->lo[l];
    const float *P = m->params;
    size_t N = (size_t)B * T;
    uint32_t d = cfg->d, H = cfg->heads, H_kv = cfg->kv_heads, hd = cfg->hd;
    uint32_t kv_dim = H_kv * hd;
    slm_mixer_kind mk = lo->mix;

    const float *x_src = xn;
    if (mk == SMIX_GDN2) {
        slm_canon4_fwd(xn, P + lo->canon_w, c->xc, B, T, d);
        x_src = c->xc;
    }

    if (mk == SMIX_GATED_GQA) {
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, d, 1.0f, x_src, P + lo->wq, 0.0f, c->q);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, kv_dim, d, 1.0f, x_src, P + lo->wk, 0.0f, c->k);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, kv_dim, d, 1.0f, x_src, P + lo->wv, 0.0f, c->v);
        head_rmsnorm_fwd(c->q, P + lo->q_norm, c->q_normed, c->q_inv, N, H, hd, cfg->rms_eps);
        head_rmsnorm_fwd(c->k, P + lo->k_norm, c->k_normed, c->k_inv, N, H_kv, hd, cfg->rms_eps);
        slm_rope_apply(c->q_normed, B, T, H, hd, cfg->rope_base, 0);
        slm_rope_apply(c->k_normed, B, T, H_kv, hd, cfg->rope_base, 0);

        const uint8_t *layer_mask = (cfg->use_tree_mask && l < 2u) ? span_mask : NULL;
        attn_fwd_job aj = { c->q_normed, c->k_normed, c->v, layer_mask, c->attn_probs, c->mix_pre_gate,
                            B, T, H, H_kv, hd };
        bcir_tensor_pool_run(m->pool, attn_fwd_task, &aj, (size_t)B * H);

        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, d, 1.0f, x_src, P + lo->wg_out, 0.0f, c->out_gate);
        for (size_t i = 0; i < N * d; ++i) {
            float sg = sigm_f(c->out_gate[i]);
            c->out_gate[i] = sg;
            c->mix_post_gate[i] = c->mix_pre_gate[i] * sg;
        }
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, d, 1.0f, c->mix_post_gate, P + lo->wo, 0.0f, out);
    } else if (mk == SMIX_MLA) {
        uint32_t dc = cfg->mla_dc;
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, d, 1.0f, x_src, P + lo->wq, 0.0f, c->q);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, dc, d, 1.0f, x_src, P + lo->w_dkv, 0.0f, c->c_kv_raw);
        bcir_asm_avx2_rmsnorm_fwd_pool(m->pool, N, dc, cfg->rms_eps, c->c_kv_raw, P + lo->kv_norm, c->c_kv);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, dc, 1.0f, c->c_kv, P + lo->w_uk, 0.0f, c->k);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, dc, 1.0f, c->c_kv, P + lo->w_uv, 0.0f, c->v);
        head_rmsnorm_fwd(c->q, P + lo->q_norm, c->q_normed, c->q_inv, N, H, hd, cfg->rms_eps);
        head_rmsnorm_fwd(c->k, P + lo->k_norm, c->k_normed, c->k_inv, N, H, hd, cfg->rms_eps);

        attn_fwd_job aj = { c->q_normed, c->k_normed, c->v, NULL, c->attn_probs, c->mix_pre_gate,
                            B, T, H, H, hd };
        bcir_tensor_pool_run(m->pool, attn_fwd_task, &aj, (size_t)B * H);

        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, d, 1.0f, x_src, P + lo->wg_out, 0.0f, c->out_gate);
        for (size_t i = 0; i < N * d; ++i) {
            float sg = sigm_f(c->out_gate[i]);
            c->out_gate[i] = sg;
            c->mix_post_gate[i] = c->mix_pre_gate[i] * sg;
        }
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, d, 1.0f, c->mix_post_gate, P + lo->wo, 0.0f, out);
    } else {
        /* SMIX_GDN2 */
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, d, 1.0f, x_src, P + lo->wq, 0.0f, c->q);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, d, 1.0f, x_src, P + lo->wk, 0.0f, c->k);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, d, 1.0f, x_src, P + lo->wv, 0.0f, c->v);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, H, d, 1.0f, x_src, P + lo->wa, 0.0f, c->a_gate);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, H, d, 1.0f, x_src, P + lo->wb, 0.0f, c->b_gate);

        const float *ba = P + lo->ba;
        const float *bb = P + lo->bb;
        for (size_t n = 0; n < N; ++n) {
            for (uint32_t h = 0; h < H; ++h) {
                c->a_gate[n * H + h] = sigm_f(c->a_gate[n * H + h] + ba[h]);
                c->b_gate[n * H + h] = sigm_f(c->b_gate[n * H + h] + bb[h]);
            }
        }
        head_l2norm_fwd(c->q, c->q_normed, c->q_inv, N, H, hd);
        head_l2norm_fwd(c->k, c->k_normed, c->k_inv, N, H, hd);

        gdn2_fwd_job rj = { c->q_normed, c->k_normed, c->v, c->a_gate, c->b_gate,
                            c->mix_pre_gate, c->lin_states, B, T, H, hd, training };
        bcir_tensor_pool_run(m->pool, gdn2_fwd_task, &rj, (size_t)B * H);

        head_rmsnorm_fwd(c->mix_pre_gate, P + lo->o_norm, c->mix_normed, c->o_inv, N, H, hd, cfg->rms_eps);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, d, 1.0f, x_src, P + lo->wg_out, 0.0f, c->out_gate);
        for (size_t i = 0; i < N * d; ++i) {
            float sg = sigm_f(c->out_gate[i]);
            c->out_gate[i] = sg;
            c->mix_post_gate[i] = c->mix_normed[i] * sg;
        }
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, d, 1.0f, c->mix_post_gate, P + lo->wo, 0.0f, out);
    }
}

void slm_mixer_backward(const slm_model *m, uint32_t l, const slm_layer_cache *c,
                        const uint8_t *span_mask, const float *dout, float *dxn,
                        uint32_t B, uint32_t T) {
    const slm_model_cfg *cfg = &m->cfg;
    const slm_layer_off *lo = &m->lo[l];
    const float *P = m->params;
    float *G = m->grads;
    size_t N = (size_t)B * T;
    uint32_t d = cfg->d, H = cfg->heads, H_kv = cfg->kv_heads, hd = cfg->hd;
    uint32_t kv_dim = H_kv * hd;
    slm_mixer_kind mk = lo->mix;

    int has_canon = (mk == SMIX_GDN2);
    const float *x_src = has_canon ? c->xc : c->xn;
    float *dx_src = has_canon ? (float *)calloc(N * d, sizeof(float)) : dxn;

    /* Backward through Wo, G1 output gate, and o_norm (GDN2) */
    const float *gate_in = (mk == SMIX_GDN2) ? c->mix_normed : c->mix_pre_gate;
    float *d_pre_gate = (float *)calloc(N * d, sizeof(float));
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

    if (mk == SMIX_GDN2) {
        float *d_raw_o = (float *)malloc(N * d * sizeof(float));
        head_rmsnorm_bwd(c->mix_pre_gate, P + lo->o_norm, c->o_inv, d_pre_gate, d_raw_o, G + lo->o_norm, N, H, hd);
        memcpy(d_pre_gate, d_raw_o, N * d * sizeof(float));
        free(d_raw_o);
    }

    if (mk == SMIX_GATED_GQA) {
        float *dq_use = (float *)malloc(N * d * sizeof(float));
        float *dk_per_qh = (float *)malloc((size_t)B * H * T * hd * sizeof(float));
        float *dv_per_qh = (float *)malloc((size_t)B * H * T * hd * sizeof(float));
        float *dk_use = (float *)calloc(N * kv_dim, sizeof(float));
        float *dv = (float *)calloc(N * kv_dim, sizeof(float));

        const uint8_t *layer_mask = (cfg->use_tree_mask && l < 2u) ? span_mask : NULL;
        attn_bwd_job bj = { c->q_normed, c->k_normed, c->v, layer_mask, c->attn_probs, d_pre_gate,
                            dq_use, dk_per_qh, dv_per_qh, B, T, H, H_kv, hd };
        bcir_tensor_pool_run(m->pool, attn_bwd_task, &bj, (size_t)B * H);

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

        slm_rope_apply(dq_use, B, T, H, hd, cfg->rope_base, 1);
        slm_rope_apply(dk_use, B, T, H_kv, hd, cfg->rope_base, 1);

        float *dq = (float *)malloc(N * d * sizeof(float));
        float *dk = (float *)malloc(N * kv_dim * sizeof(float));
        head_rmsnorm_bwd(c->q, P + lo->q_norm, c->q_inv, dq_use, dq, G + lo->q_norm, N, H, hd);
        head_rmsnorm_bwd(c->k, P + lo->k_norm, c->k_inv, dk_use, dk, G + lo->k_norm, N, H_kv, hd);
        free(dq_use); free(dk_use);

        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, d, 1.0f, dq, P + lo->wq, 1.0f, dx_src);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, d, d, N, 1.0f, dq, x_src, 1.0f, G + lo->wq);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, kv_dim, 1.0f, dk, P + lo->wk, 1.0f, dx_src);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, kv_dim, d, N, 1.0f, dk, x_src, 1.0f, G + lo->wk);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, kv_dim, 1.0f, dv, P + lo->wv, 1.0f, dx_src);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, kv_dim, d, N, 1.0f, dv, x_src, 1.0f, G + lo->wv);
        free(dq); free(dk); free(dv);
    } else if (mk == SMIX_MLA) {
        uint32_t dc = cfg->mla_dc;
        float *dq_n = (float *)malloc(N * d * sizeof(float));
        float *dk_per_qh = (float *)malloc((size_t)B * H * T * hd * sizeof(float));
        float *dv_per_qh = (float *)malloc((size_t)B * H * T * hd * sizeof(float));
        attn_bwd_job bj = { c->q_normed, c->k_normed, c->v, NULL, c->attn_probs, d_pre_gate,
                            dq_n, dk_per_qh, dv_per_qh, B, T, H, H, hd };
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
        slm_rms_bwd_exact(c->c_kv_raw, P + lo->kv_norm, dc_kv, dc_raw, G + lo->kv_norm, N, dc, cfg->rms_eps);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, dc, 1.0f, dc_raw, P + lo->w_dkv, 1.0f, dx_src);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, dc, d, N, 1.0f, dc_raw, x_src, 1.0f, G + lo->w_dkv);
        free(dq); free(dk); free(dv); free(dc_kv); free(dc_raw);
    } else {
        /* SMIX_GDN2 */
        float *dq_n = (float *)malloc(N * d * sizeof(float));
        float *dk_n = (float *)malloc(N * d * sizeof(float));
        float *dv   = (float *)malloc(N * d * sizeof(float));
        float *da   = (float *)malloc(N * H * sizeof(float));
        float *db   = (float *)malloc(N * H * sizeof(float));

        gdn2_bwd_job rj = { c->q_normed, c->k_normed, c->v, c->a_gate, c->b_gate, c->lin_states,
                            d_pre_gate, dq_n, dk_n, dv, da, db, B, T, H, hd };
        bcir_tensor_pool_run(m->pool, gdn2_bwd_task, &rj, (size_t)B * H);

        float *dq = (float *)malloc(N * d * sizeof(float));
        float *dk = (float *)malloc(N * d * sizeof(float));
        head_l2norm_bwd(c->q_normed, c->q_inv, dq_n, dq, N, H, hd);
        head_l2norm_bwd(c->k_normed, c->k_inv, dk_n, dk, N, H, hd);
        free(dq_n); free(dk_n);

        for (size_t n = 0; n < N; ++n) {
            for (uint32_t h = 0; h < H; ++h) {
                float a = c->a_gate[n * H + h];
                float b = c->b_gate[n * H + h];
                float g_a = da[n * H + h] * a * (1.0f - a);
                float g_b = db[n * H + h] * b * (1.0f - b);
                da[n * H + h] = g_a;
                db[n * H + h] = g_b;
                G[lo->ba + h] += g_a;
                G[lo->bb + h] += g_b;
            }
        }
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, d, 1.0f, dq, P + lo->wq, 1.0f, dx_src);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, d, d, N, 1.0f, dq, x_src, 1.0f, G + lo->wq);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, d, 1.0f, dk, P + lo->wk, 1.0f, dx_src);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, d, d, N, 1.0f, dk, x_src, 1.0f, G + lo->wk);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, d, 1.0f, dv, P + lo->wv, 1.0f, dx_src);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, d, d, N, 1.0f, dv, x_src, 1.0f, G + lo->wv);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, H, 1.0f, da, P + lo->wa, 1.0f, dx_src);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, H, d, N, 1.0f, da, x_src, 1.0f, G + lo->wa);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, H, 1.0f, db, P + lo->wb, 1.0f, dx_src);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, H, d, N, 1.0f, db, x_src, 1.0f, G + lo->wb);
        free(dq); free(dk); free(dv); free(da); free(db);
    }

    free(d_pre_gate);
    if (has_canon) {
        slm_canon4_bwd(c->xn, P + lo->canon_w, dx_src, dxn, G + lo->canon_w, B, T, d);
        free(dx_src);
    }
}
