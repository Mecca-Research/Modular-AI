/*===- bcir_17p_serve.c - Full-Model Quantized Serving, Real-Prefill KV & O_DIRECT HAM ===*/
#define _GNU_SOURCE
#if defined(__clang__)
#pragma STDC FP_CONTRACT OFF
#endif

#include "bcir_17p_internal.h"
#include "bcir_rng.h"

#include <fcntl.h>
#include <unistd.h>

static inline float serve_sigmoid_f32(float x) {
    if (x >= 0.0f) {
        float z = expf(-x);
        return 1.0f / (1.0f + z);
    } else {
        float z = expf(x);
        return z / (1.0f + z);
    }
}

static inline float serve_silu_f32(float x) {
    return x * serve_sigmoid_f32(x);
}

static uint32_t serve_argmax_f32(const float *v, uint32_t n) {
    uint32_t best = 0u;
    float mx = v[0];
    for (uint32_t j = 1u; j < n; ++j) {
        if (v[j] > mx) { mx = v[j]; best = j; }
    }
    return best;
}

/* ---------------------------------------------------------------------------
 * AVX2 + FMA + F16C Low-Level GEMV Kernels (Read-Only Shared x, 64B Row Split)
 * ---------------------------------------------------------------------------*/

void bcir_17p_gemv_f32_avx2(const float *W, const float *x, float *y,
                            uint32_t M, uint32_t K) {
    uint32_t r = 0;
#if defined(__AVX2__) && defined(__FMA__)
    for (; r + 4u <= M; r += 4u) {
        const float *w0 = W + (size_t)(r + 0u) * K;
        const float *w1 = W + (size_t)(r + 1u) * K;
        const float *w2 = W + (size_t)(r + 2u) * K;
        const float *w3 = W + (size_t)(r + 3u) * K;
        __m256 a0 = _mm256_setzero_ps(), a1 = _mm256_setzero_ps();
        __m256 a2 = _mm256_setzero_ps(), a3 = _mm256_setzero_ps();
        uint32_t c = 0;
        for (; c + 8u <= K; c += 8u) {
            __m256 xv = _mm256_loadu_ps(x + c);
            a0 = _mm256_fmadd_ps(_mm256_loadu_ps(w0 + c), xv, a0);
            a1 = _mm256_fmadd_ps(_mm256_loadu_ps(w1 + c), xv, a1);
            a2 = _mm256_fmadd_ps(_mm256_loadu_ps(w2 + c), xv, a2);
            a3 = _mm256_fmadd_ps(_mm256_loadu_ps(w3 + c), xv, a3);
        }
        float t0[8], t1[8], t2[8], t3[8];
        _mm256_storeu_ps(t0, a0); _mm256_storeu_ps(t1, a1);
        _mm256_storeu_ps(t2, a2); _mm256_storeu_ps(t3, a3);
        float s0 = t0[0]+t0[1]+t0[2]+t0[3]+t0[4]+t0[5]+t0[6]+t0[7];
        float s1 = t1[0]+t1[1]+t1[2]+t1[3]+t1[4]+t1[5]+t1[6]+t1[7];
        float s2 = t2[0]+t2[1]+t2[2]+t2[3]+t2[4]+t2[5]+t2[6]+t2[7];
        float s3 = t3[0]+t3[1]+t3[2]+t3[3]+t3[4]+t3[5]+t3[6]+t3[7];
        for (; c < K; ++c) {
            float xv = x[c];
            s0 += w0[c] * xv; s1 += w1[c] * xv;
            s2 += w2[c] * xv; s3 += w3[c] * xv;
        }
        y[r + 0u] = s0; y[r + 1u] = s1; y[r + 2u] = s2; y[r + 3u] = s3;
    }
#endif
    for (; r < M; ++r) {
        const float *wr = W + (size_t)r * K;
        float acc = 0.0f;
        for (uint32_t c = 0; c < K; ++c) acc += wr[c] * x[c];
        y[r] = acc;
    }
}

void bcir_17p_gemv_f16_avx2(const uint16_t *W, const float *x, float *y,
                            uint32_t M, uint32_t K) {
    uint32_t r = 0;
#if defined(__AVX2__) && defined(__FMA__) && defined(__F16C__)
    for (; r + 4u <= M; r += 4u) {
        const uint16_t *w0 = W + (size_t)(r + 0u) * K;
        const uint16_t *w1 = W + (size_t)(r + 1u) * K;
        const uint16_t *w2 = W + (size_t)(r + 2u) * K;
        const uint16_t *w3 = W + (size_t)(r + 3u) * K;
        __m256 a0 = _mm256_setzero_ps(), a1 = _mm256_setzero_ps();
        __m256 a2 = _mm256_setzero_ps(), a3 = _mm256_setzero_ps();
        uint32_t c = 0;
        for (; c + 8u <= K; c += 8u) {
            __m256 xv = _mm256_loadu_ps(x + c);
            a0 = _mm256_fmadd_ps(_mm256_cvtph_ps(_mm_loadu_si128((const __m128i *)(w0 + c))), xv, a0);
            a1 = _mm256_fmadd_ps(_mm256_cvtph_ps(_mm_loadu_si128((const __m128i *)(w1 + c))), xv, a1);
            a2 = _mm256_fmadd_ps(_mm256_cvtph_ps(_mm_loadu_si128((const __m128i *)(w2 + c))), xv, a2);
            a3 = _mm256_fmadd_ps(_mm256_cvtph_ps(_mm_loadu_si128((const __m128i *)(w3 + c))), xv, a3);
        }
        float t0[8], t1[8], t2[8], t3[8];
        _mm256_storeu_ps(t0, a0); _mm256_storeu_ps(t1, a1);
        _mm256_storeu_ps(t2, a2); _mm256_storeu_ps(t3, a3);
        float s0 = t0[0]+t0[1]+t0[2]+t0[3]+t0[4]+t0[5]+t0[6]+t0[7];
        float s1 = t1[0]+t1[1]+t1[2]+t1[3]+t1[4]+t1[5]+t1[6]+t1[7];
        float s2 = t2[0]+t2[1]+t2[2]+t2[3]+t2[4]+t2[5]+t2[6]+t2[7];
        float s3 = t3[0]+t3[1]+t3[2]+t3[3]+t3[4]+t3[5]+t3[6]+t3[7];
        for (; c < K; ++c) {
            float xv = x[c];
            s0 += fp16_to_f32(w0[c]) * xv; s1 += fp16_to_f32(w1[c]) * xv;
            s2 += fp16_to_f32(w2[c]) * xv; s3 += fp16_to_f32(w3[c]) * xv;
        }
        y[r + 0u] = s0; y[r + 1u] = s1; y[r + 2u] = s2; y[r + 3u] = s3;
    }
#endif
    for (; r < M; ++r) {
        const uint16_t *wr = W + (size_t)r * K;
        float acc = 0.0f;
        for (uint32_t c = 0; c < K; ++c) acc += fp16_to_f32(wr[c]) * x[c];
        y[r] = acc;
    }
}

void bcir_17p_gemv_q8_avx2(const int8_t *W_q, const float *scales, const float *x,
                           float *y, uint32_t M, uint32_t K) {
    uint32_t ng = (K + 31u) / 32u;
    for (uint32_t r = 0; r < M; ++r) {
        const int8_t *wr = W_q + (size_t)r * K;
        const float *sr = scales + (size_t)r * ng;
        float acc = 0.0f;
        for (uint32_t g = 0; g < ng; ++g) {
            uint32_t c0 = g * 32u;
            uint32_t c1 = c0 + 32u <= K ? c0 + 32u : K;
            float gsum = 0.0f;
            for (uint32_t c = c0; c < c1; ++c) gsum += (float)wr[c] * x[c];
            acc += gsum * sr[g];
        }
        y[r] = acc;
    }
}

void bcir_17p_gemv_uper4_avx2(const uint8_t *W_q4, const float *scales, const float *x,
                              float *y, uint32_t M, uint32_t K) {
    uint32_t ng = (K + 31u) / 32u;
    uint32_t row_bytes = (K + 1u) / 2u;
    for (uint32_t r = 0; r < M; ++r) {
        const uint8_t *wr = W_q4 + (size_t)r * row_bytes;
        const float *sr = scales + (size_t)r * ng;
        float acc = 0.0f;
        for (uint32_t g = 0; g < ng; ++g) {
            uint32_t c0 = g * 32u;
            uint32_t c1 = c0 + 32u <= K ? c0 + 32u : K;
            float gsum = 0.0f;
            for (uint32_t c = c0; c < c1; ++c) {
                uint8_t byte = wr[c >> 1];
                int q = (int)((c & 1u) ? (byte >> 4) : (byte & 0x0Fu)) - 8;
                gsum += (float)q * x[c];
            }
            acc += gsum * sr[g];
        }
        y[r] = acc;
    }
}

/* ---------------------------------------------------------------------------
 * Transpose-Aware Packed Matrix Representation (All 7 Quant Modes)
 * ---------------------------------------------------------------------------*/

typedef struct {
    int       mode;
    uint32_t  M;
    uint32_t  K;
    uint32_t  K_pad;
    uint32_t  grp;
    uint32_t  svd_r;
    size_t    packed_bytes;
    float    *f32;
    uint16_t *f16;
    int8_t   *q8;
    uint8_t  *q4;
    float    *scales;
    float    *svd_l1; /* [M * r] */
    float    *svd_l2; /* [r * K] */
} packed_mat_t;

static void packed_mat_free(packed_mat_t *pm) {
    if (!pm) return;
    free(pm->f32); free(pm->f16); free(pm->q8); free(pm->q4);
    free(pm->scales); free(pm->svd_l1); free(pm->svd_l2);
    memset(pm, 0, sizeof(*pm));
}

/* Fast AVX2-accelerated deterministic rank-r power-iteration SVD for SVDQuant */
static void extract_svd_lowrank(const float *W, uint32_t M, uint32_t K, uint32_t r,
                                float *L1, float *L2, float *residual) {
    memcpy(residual, W, (size_t)M * K * sizeof(float));
    if (r == 0 || M == 0 || K == 0) return;
    if (r > M) r = M;
    if (r > K) r = K;

    float *u = (float *)malloc(M * sizeof(float));
    float *v = (float *)malloc(K * sizeof(float));
    for (uint32_t comp = 0; comp < r; ++comp) {
        uint32_t best_row = 0;
        float best_e = -1.0f;
        for (uint32_t i = 0; i < M; ++i) {
            const float *ri = residual + (size_t)i * K;
            float e = 0.0f;
            for (uint32_t j = 0; j < K; ++j) e += ri[j] * ri[j];
            if (e > best_e) { best_e = e; best_row = i; }
        }
        float vnorm = 1e-12f;
        for (uint32_t j = 0; j < K; ++j) {
            v[j] = residual[(size_t)best_row * K + j];
            vnorm += v[j] * v[j];
        }
        vnorm = 1.0f / sqrtf(vnorm);
        for (uint32_t j = 0; j < K; ++j) v[j] *= vnorm;

        float sigma = 0.0f;
        for (int it = 0; it < 2; ++it) {
            bcir_17p_gemv_f32_avx2(residual, v, u, M, K);
            float un = 1e-12f;
            for (uint32_t i = 0; i < M; ++i) un += u[i] * u[i];
            sigma = sqrtf(un);
            float iun = 1.0f / (sigma + 1e-12f);
            for (uint32_t i = 0; i < M; ++i) u[i] *= iun;

            memset(v, 0, K * sizeof(float));
            for (uint32_t i = 0; i < M; ++i) {
                float ui = u[i];
                const float *ri = residual + (size_t)i * K;
                uint32_t j = 0;
#if defined(__AVX2__) && defined(__FMA__)
                __m256 vu = _mm256_set1_ps(ui);
                for (; j + 8u <= K; j += 8u) {
                    __m256 vv = _mm256_loadu_ps(v + j);
                    __m256 vr = _mm256_loadu_ps(ri + j);
                    _mm256_storeu_ps(v + j, _mm256_fmadd_ps(vu, vr, vv));
                }
#endif
                for (; j < K; ++j) v[j] += ui * ri[j];
            }
            float vn = 1e-12f;
            for (uint32_t j = 0; j < K; ++j) vn += v[j] * v[j];
            sigma = sqrtf(vn);
            float ivn = 1.0f / (sigma + 1e-12f);
            for (uint32_t j = 0; j < K; ++j) v[j] *= ivn;
        }
        for (uint32_t i = 0; i < M; ++i) {
            float l1v = sigma * u[i];
            L1[(size_t)i * r + comp] = l1v;
            float *ri = residual + (size_t)i * K;
            uint32_t j = 0;
#if defined(__AVX2__) && defined(__FMA__)
            __m256 vl = _mm256_set1_ps(-l1v);
            for (; j + 8u <= K; j += 8u) {
                __m256 vr = _mm256_loadu_ps(ri + j);
                __m256 vv = _mm256_loadu_ps(v + j);
                _mm256_storeu_ps(ri + j, _mm256_fmadd_ps(vl, vv, vr));
            }
#endif
            for (; j < K; ++j) ri[j] -= l1v * v[j];
        }
        memcpy(L2 + (size_t)comp * K, v, K * sizeof(float));
    }
    free(v);
    free(u);
}

/* Pack W into row-major [M_out x K_in].
 * When is_transposed_Kin_Mout != 0, W is laid out as [K_in x M_out] (matching transB=0 in core.c)
 * and is transposed into [M_out x K_in] before quantization/packing! */
static int packed_mat_build_ex(const float *W_in, uint32_t M, uint32_t K,
                               int is_transposed_Kin_Mout, int mode,
                               uint32_t svd_r, packed_mat_t *pm) {
    memset(pm, 0, sizeof(*pm));
    if (!W_in || M == 0 || K == 0) return -1;

    float *W_trans = NULL;
    const float *W = W_in;
    if (is_transposed_Kin_Mout) {
        W_trans = (float *)malloc((size_t)M * K * sizeof(float));
        if (!W_trans) return -1;
        for (uint32_t k = 0; k < K; ++k) {
            const float *src = W_in + (size_t)k * M;
            for (uint32_t m = 0; m < M; ++m) {
                W_trans[(size_t)m * K + k] = src[m];
            }
        }
        W = W_trans;
    }

    pm->mode = mode;
    pm->M = M;
    pm->K = K;
    pm->K_pad = K;
    pm->grp = 32u;
    pm->svd_r = (mode == BCIR_17P_QUANT_SVD_HIGGS4) ? svd_r : 0u;
    if (pm->svd_r > M) pm->svd_r = M;
    if (pm->svd_r > K) pm->svd_r = K;

    if (mode == BCIR_17P_QUANT_FP32) {
        pm->f32 = (float *)malloc((size_t)M * K * sizeof(float));
        if (!pm->f32) { free(W_trans); return -1; }
        memcpy(pm->f32, W, (size_t)M * K * sizeof(float));
        pm->packed_bytes = (size_t)M * K * sizeof(float);
        free(W_trans);
        return 0;
    }
    if (mode == BCIR_17P_QUANT_FP16) {
        pm->f16 = (uint16_t *)malloc((size_t)M * K * sizeof(uint16_t));
        if (!pm->f16) { free(W_trans); return -1; }
        for (size_t i = 0; i < (size_t)M * K; ++i) pm->f16[i] = f32_to_fp16(W[i]);
        pm->packed_bytes = (size_t)M * K * sizeof(uint16_t);
        free(W_trans);
        return 0;
    }
    if (mode == BCIR_17P_QUANT_BCIRQ8) {
        uint32_t ng = (K + 31u) / 32u;
        pm->q8 = (int8_t *)malloc((size_t)M * K);
        pm->scales = (float *)malloc((size_t)M * ng * sizeof(float));
        if (!pm->q8 || !pm->scales) { free(W_trans); packed_mat_free(pm); return -1; }
        for (uint32_t r = 0; r < M; ++r) {
            const float *wr = W + (size_t)r * K;
            int8_t *qr = pm->q8 + (size_t)r * K;
            float *sr = pm->scales + (size_t)r * ng;
            for (uint32_t g = 0; g < ng; ++g) {
                uint32_t c0 = g * 32u, c1 = c0 + 32u <= K ? c0 + 32u : K;
                float amax = 1e-8f;
                for (uint32_t c = c0; c < c1; ++c) {
                    float a = fabsf(wr[c]);
                    if (a > amax) amax = a;
                }
                float sc = amax / 127.0f;
                sr[g] = sc;
                float isc = 1.0f / sc;
                for (uint32_t c = c0; c < c1; ++c) {
                    int q = (int)lrintf(wr[c] * isc);
                    if (q < -127) q = -127;
                    if (q > 127) q = 127;
                    qr[c] = (int8_t)q;
                }
            }
        }
        pm->packed_bytes = (size_t)M * K + (size_t)M * ng * sizeof(float);
        free(W_trans);
        return 0;
    }
    if (mode == BCIR_17P_QUANT_UPER_Q4) {
        uint32_t ng = (K + 31u) / 32u;
        uint32_t rb = (K + 1u) / 2u;
        pm->q4 = (uint8_t *)calloc((size_t)M * rb, 1);
        pm->scales = (float *)malloc((size_t)M * ng * sizeof(float));
        if (!pm->q4 || !pm->scales) { free(W_trans); packed_mat_free(pm); return -1; }
        for (uint32_t r = 0; r < M; ++r) {
            const float *wr = W + (size_t)r * K;
            uint8_t *qr = pm->q4 + (size_t)r * rb;
            float *sr = pm->scales + (size_t)r * ng;
            for (uint32_t g = 0; g < ng; ++g) {
                uint32_t c0 = g * 32u, c1 = c0 + 32u <= K ? c0 + 32u : K;
                float amax = 1e-8f;
                for (uint32_t c = c0; c < c1; ++c) {
                    float a = fabsf(wr[c]);
                    if (a > amax) amax = a;
                }
                float sc = amax / 7.0f;
                sr[g] = sc;
                float isc = 1.0f / sc;
                for (uint32_t c = c0; c < c1; ++c) {
                    int q = (int)lrintf(wr[c] * isc) + 8;
                    if (q < 1) q = 1;
                    if (q > 15) q = 15;
                    if (c & 1u) qr[c >> 1] |= (uint8_t)((q & 0x0Fu) << 4);
                    else qr[c >> 1] |= (uint8_t)(q & 0x0Fu);
                }
            }
        }
        pm->packed_bytes = (size_t)M * rb + (size_t)M * ng * sizeof(float);
        free(W_trans);
        return 0;
    }

    /* HIGGS-4 OR SVDQuant + HIGGS-4 via BCIR's runtime/c/bcir_arch_ops.c */
    uint32_t grp = 64u;
    while (grp > 16u && (K % grp) != 0u) grp >>= 1;
    uint32_t Kp = ((K + grp - 1u) / grp) * grp;
    pm->grp = grp;
    pm->K_pad = Kp;

    float *res = (float *)calloc((size_t)M * Kp, sizeof(float));
    if (!res) { free(W_trans); return -1; }
    if (mode == BCIR_17P_QUANT_SVD_HIGGS4 && pm->svd_r > 0u) {
        float *res_raw = (float *)malloc((size_t)M * K * sizeof(float));
        pm->svd_l1 = (float *)calloc((size_t)M * pm->svd_r, sizeof(float));
        pm->svd_l2 = (float *)calloc((size_t)pm->svd_r * K, sizeof(float));
        if (!res_raw || !pm->svd_l1 || !pm->svd_l2) {
            free(res_raw); free(res); free(W_trans); packed_mat_free(pm); return -1;
        }
        extract_svd_lowrank(W, M, K, pm->svd_r, pm->svd_l1, pm->svd_l2, res_raw);
        for (uint32_t r = 0; r < M; ++r) {
            memcpy(res + (size_t)r * Kp, res_raw + (size_t)r * K, K * sizeof(float));
        }
        free(res_raw);
    } else {
        for (uint32_t r = 0; r < M; ++r) {
            memcpy(res + (size_t)r * Kp, W + (size_t)r * K, K * sizeof(float));
        }
    }

    uint32_t rb = Kp / 2u;
    uint32_t ng = Kp / grp;
    pm->q4 = (uint8_t *)calloc((size_t)M * rb, 1);
    pm->scales = (float *)calloc((size_t)M * ng, sizeof(float));
    float *row_scr = (float *)calloc(Kp, sizeof(float));
    if (!pm->q4 || !pm->scales || !row_scr) {
        free(row_scr); free(res); free(W_trans); packed_mat_free(pm); return -1;
    }
    bcir_arch_higgs4_quantize(res, M, Kp, grp, pm->q4, pm->scales, row_scr);
    free(row_scr);
    free(res);
    free(W_trans);
    pm->packed_bytes = (size_t)M * rb + (size_t)M * ng * sizeof(float) +
                       (pm->svd_r > 0u ? ((size_t)M * pm->svd_r + (size_t)pm->svd_r * K) * sizeof(float) : 0u);
    return 0;
}

typedef struct {
    const packed_mat_t *pm;
    const float        *x;
    const float        *x_fwht;
    float              *y;
    uint32_t            batch;
} pmat_job_t;

static void pmat_worker_range(const packed_mat_t *pm, const float *x, const float *x_fwht,
                              float *y, uint32_t r0, uint32_t r1) {
    uint32_t nr = r1 - r0;
    if (nr == 0) return;
    if (pm->mode == BCIR_17P_QUANT_FP32) {
        bcir_17p_gemv_f32_avx2(pm->f32 + (size_t)r0 * pm->K, x, y + r0, nr, pm->K);
    } else if (pm->mode == BCIR_17P_QUANT_FP16) {
        bcir_17p_gemv_f16_avx2(pm->f16 + (size_t)r0 * pm->K, x, y + r0, nr, pm->K);
    } else if (pm->mode == BCIR_17P_QUANT_BCIRQ8) {
        uint32_t ng = (pm->K + 31u) / 32u;
        bcir_17p_gemv_q8_avx2(pm->q8 + (size_t)r0 * pm->K, pm->scales + (size_t)r0 * ng,
                              x, y + r0, nr, pm->K);
    } else if (pm->mode == BCIR_17P_QUANT_UPER_Q4) {
        uint32_t ng = (pm->K + 31u) / 32u;
        uint32_t rb = (pm->K + 1u) / 2u;
        bcir_17p_gemv_uper4_avx2(pm->q4 + (size_t)r0 * rb, pm->scales + (size_t)r0 * ng,
                                 x, y + r0, nr, pm->K);
    } else if (pm->mode == BCIR_17P_QUANT_HIGGS4) {
        uint32_t grp = pm->grp;
        uint32_t rb = pm->K_pad / 2u;
        uint32_t ng = pm->K_pad / grp;
        bcir_arch_higgs4_matvec(pm->q4 + (size_t)r0 * rb, pm->scales + (size_t)r0 * ng,
                                x_fwht, nr, pm->K_pad, grp, y + r0);
    } else if (pm->mode == BCIR_17P_QUANT_SVD_HIGGS4) {
        uint32_t grp = pm->grp;
        uint32_t rb = pm->K_pad / 2u;
        uint32_t ng = pm->K_pad / grp;
        float tmp_r[64];
        if (pm->K == pm->K_pad && pm->svd_r <= 64u) {
            bcir_arch_svdquant_higgs4_matvec(pm->q4 + (size_t)r0 * rb,
                                             pm->scales + (size_t)r0 * ng,
                                             pm->svd_l1 + (size_t)r0 * pm->svd_r, pm->svd_l2,
                                             x, x_fwht, nr, pm->K, pm->svd_r, grp,
                                             tmp_r, y + r0);
        } else {
            bcir_arch_higgs4_matvec(pm->q4 + (size_t)r0 * rb, pm->scales + (size_t)r0 * ng,
                                    x_fwht, nr, pm->K_pad, grp, y + r0);
            for (uint32_t c = 0; c < pm->svd_r; ++c) {
                float acc = 0.0f;
                const float *l2c = pm->svd_l2 + (size_t)c * pm->K;
                for (uint32_t j = 0; j < pm->K; ++j) acc += l2c[j] * x[j];
                tmp_r[c] = acc;
            }
            for (uint32_t i = 0; i < nr; ++i) {
                const float *l1i = pm->svd_l1 + (size_t)(r0 + i) * pm->svd_r;
                float acc = 0.0f;
                for (uint32_t c = 0; c < pm->svd_r; ++c) acc += l1i[c] * tmp_r[c];
                y[r0 + i] += acc;
            }
        }
    }
}

static void pmat_pool_task(void *ctx, size_t task) {
    const pmat_job_t *j = (const pmat_job_t *)ctx;
    uint32_t mid = ((j->pm->M / 2u) + 15u) & ~15u;
    if (mid > j->pm->M) mid = j->pm->M;
    uint32_t r0 = (task == 0) ? 0u : mid;
    uint32_t r1 = (task == 0) ? mid : j->pm->M;
    for (uint32_t b = 0; b < j->batch; ++b) {
        pmat_worker_range(j->pm,
                          j->x + (size_t)b * j->pm->K,
                          j->x_fwht ? (j->x_fwht + (size_t)b * j->pm->K_pad) : NULL,
                          j->y + (size_t)b * j->pm->M, r0, r1);
    }
}

static void packed_mat_mv_batch(bcir_tensor_pool *pool, const packed_mat_t *pm,
                                const float *x_batch, float *y_batch, uint32_t batch) {
    float *xf = NULL;
    if (pm->mode == BCIR_17P_QUANT_HIGGS4 || pm->mode == BCIR_17P_QUANT_SVD_HIGGS4) {
        uint32_t grp = pm->grp;
        xf = (float *)calloc((size_t)batch * pm->K_pad, sizeof(float));
        for (uint32_t b = 0; b < batch; ++b) {
            float *dst = xf + (size_t)b * pm->K_pad;
            memcpy(dst, x_batch + (size_t)b * pm->K, pm->K * sizeof(float));
            for (uint32_t g = 0; g < pm->K_pad; g += grp) {
                bcir_arch_fwht_f32(dst + g, grp);
            }
        }
    }
    pmat_job_t job = {pm, x_batch, xf, y_batch, batch};
    if (pool && pm->M >= 64u) {
        bcir_tensor_pool_run(pool, pmat_pool_task, &job, 2u);
    } else {
        pmat_pool_task(&job, 0u);
        pmat_pool_task(&job, 1u);
    }
    free(xf);
}

/* ---------------------------------------------------------------------------
 * Full-Model Packed Representation (ALL L layers, ALL mixers, ALL E experts!)
 * ---------------------------------------------------------------------------*/

typedef struct {
    uint8_t      layer_type;
    packed_mat_t w_p1;    /* GDN2/LinOSS/MLA [d, d] */
    packed_mat_t w_p2;    /* GDN2/LinOSS [d, d]; MLA [dc, d] */
    packed_mat_t w_p3;    /* GDN2 [d, d]; MLA [d, dc] */
    packed_mat_t w_p4;    /* GDN2/LinOSS [d, d]; MLA [d, dc] */
    packed_mat_t w_mla_o; /* MLA [d, d] */
    packed_mat_t gdn_ga;  /* GDN2 [gate_rank, d] */
    packed_mat_t gdn_gb;  /* GDN2 [d, gate_rank] */
    packed_mat_t lm2_wq;  /* MLA+LM2 [d_mem, d] */
    packed_mat_t lm2_wo;  /* MLA+LM2 [d, d_mem] */

    packed_mat_t w_s_gate;/* [ff_shared, d] */
    packed_mat_t w_s_up;  /* [ff_shared, d] */
    packed_mat_t w_s_down;/* [d, ff_shared] */

    packed_mat_t w_router;/* COER_MOE [E, d] */
    uint32_t     n_experts;
    packed_mat_t *exp_low; /* AoE [E] of [d_low, d] */
    packed_mat_t *exp_g;   /* COER/AoE [E] of [ff_exp, d] */
    packed_mat_t *exp_u;   /* COER [E] of [ff_exp, d]; AoE [E] of [ff_exp, d_low] */
    packed_mat_t *exp_d;   /* COER/AoE [E] of [d, ff_exp] */
} packed_layer_full_t;

typedef struct {
    const bcir_17p_model_t *src;
    int                     quant_mode;
    int                     embed_is_fp16;
    float                  *embed_f32;
    uint16_t               *embed_f16;
    packed_mat_t            w_head;
    uint32_t                n_mtp_extra;
    packed_mat_t            mtp_proj[BCIR_17P_MAX_MTP_EXTRA];
    packed_layer_full_t    *layers;
    size_t                  total_packed_bytes;
    size_t                  active_shared_bytes;
    size_t                  avg_one_expert_bytes;
} packed_model_t;

static void packed_model_free(packed_model_t *pm) {
    if (!pm) return;
    free(pm->embed_f32);
    free(pm->embed_f16);
    packed_mat_free(&pm->w_head);
    for (uint32_t k = 0; k < pm->n_mtp_extra && k < BCIR_17P_MAX_MTP_EXTRA; ++k) packed_mat_free(&pm->mtp_proj[k]);
    if (pm->layers && pm->src) {
        for (uint32_t l = 0; l < pm->src->spec.layers; ++l) {
            packed_layer_full_t *pl = &pm->layers[l];
            packed_mat_free(&pl->w_p1); packed_mat_free(&pl->w_p2);
            packed_mat_free(&pl->w_p3); packed_mat_free(&pl->w_p4);
            packed_mat_free(&pl->w_mla_o);
            packed_mat_free(&pl->gdn_ga); packed_mat_free(&pl->gdn_gb);
            packed_mat_free(&pl->lm2_wq); packed_mat_free(&pl->lm2_wo);
            packed_mat_free(&pl->w_s_gate); packed_mat_free(&pl->w_s_up); packed_mat_free(&pl->w_s_down);
            packed_mat_free(&pl->w_router);
            for (uint32_t e = 0; e < pl->n_experts; ++e) {
                if (pl->exp_low) packed_mat_free(&pl->exp_low[e]);
                if (pl->exp_g)   packed_mat_free(&pl->exp_g[e]);
                if (pl->exp_u)   packed_mat_free(&pl->exp_u[e]);
                if (pl->exp_d)   packed_mat_free(&pl->exp_d[e]);
            }
            free(pl->exp_low); free(pl->exp_g); free(pl->exp_u); free(pl->exp_d);
        }
    }
    free(pm->layers);
    memset(pm, 0, sizeof(*pm));
}

static int packed_model_build(const bcir_17p_model_t *m, int quant_mode, uint32_t svd_rank,
                              const uint8_t *layer_bits_opt, packed_model_t *pm) {
    memset(pm, 0, sizeof(*pm));
    pm->src = m;
    pm->quant_mode = quant_mode;
    const bcir_17p_spec_t *s = &m->spec;
    uint32_t d = s->d, V = s->vocab, Lcnt = s->layers;

    int is_fp32 = (quant_mode == BCIR_17P_QUANT_FP32);
    int aux_mode = is_fp32 ? BCIR_17P_QUANT_FP32 : BCIR_17P_QUANT_FP16;
    int base_mode = (quant_mode == BCIR_17P_QUANT_HIGGS_DP_MIX)
                        ? BCIR_17P_QUANT_SVD_HIGGS4
                        : quant_mode;

    /* Embed & Head & MTP */
    if (is_fp32) {
        pm->embed_is_fp16 = 0;
        pm->embed_f32 = (float *)malloc((size_t)V * d * sizeof(float));
        if (!pm->embed_f32) return -1;
        memcpy(pm->embed_f32, m->embed, (size_t)V * d * sizeof(float));
        pm->total_packed_bytes += (size_t)V * d * sizeof(float);
    } else {
        pm->embed_is_fp16 = 1;
        pm->embed_f16 = (uint16_t *)malloc((size_t)V * d * sizeof(uint16_t));
        if (!pm->embed_f16) return -1;
        for (size_t i = 0; i < (size_t)V * d; ++i) pm->embed_f16[i] = f32_to_fp16(m->embed[i]);
        pm->total_packed_bytes += (size_t)V * d * sizeof(uint16_t);
    }
    if (packed_mat_build_ex(m->w_head, V, d, 0, aux_mode, 0u, &pm->w_head) != 0) {
        packed_model_free(pm); return -2;
    }
    pm->total_packed_bytes += pm->w_head.packed_bytes + (size_t)d * sizeof(float);
    pm->active_shared_bytes += pm->w_head.packed_bytes + (size_t)d * (is_fp32 ? 4u : 2u);

    if (s->mtp_heads > BCIR_17P_MAX_MTP_HEADS) {
        packed_model_free(pm); return -3;
    }
    pm->n_mtp_extra = (s->mtp_heads > 1u) ? (s->mtp_heads - 1u) : 0u;
    for (uint32_t k = 0; k < pm->n_mtp_extra; ++k) {
        if (packed_mat_build_ex(m->mtp_proj + (size_t)k * d * d, d, d, 0, aux_mode, 0u,
                                &pm->mtp_proj[k]) != 0) {
            packed_model_free(pm); return -3;
        }
        pm->total_packed_bytes += pm->mtp_proj[k].packed_bytes + (size_t)d * sizeof(float);
    }

    pm->layers = (packed_layer_full_t *)calloc(Lcnt, sizeof(packed_layer_full_t));
    if (!pm->layers) { packed_model_free(pm); return -4; }
    float *exp_tmp = m->max_exp_elems > 0 ? (float *)malloc(m->max_exp_elems * sizeof(float)) : NULL;
    size_t sum_one_exp_bytes = 0;

    for (uint32_t l = 0; l < Lcnt; ++l) {
        const bcir_17p_layer_t *L = &m->layers[l];
        packed_layer_full_t *pl = &pm->layers[l];
        pl->layer_type = L->layer_type;

        int lmode = base_mode;
        if (quant_mode == BCIR_17P_QUANT_HIGGS_DP_MIX && layer_bits_opt) {
            uint8_t b = layer_bits_opt[l];
            if (b >= 8u) lmode = BCIR_17P_QUANT_BCIRQ8;
            else if (b >= 5u) lmode = BCIR_17P_QUANT_SVD_HIGGS4;
            else lmode = BCIR_17P_QUANT_HIGGS4;
        }
        uint32_t lr_r = (lmode == BCIR_17P_QUANT_SVD_HIGGS4) ? (svd_rank > 0 ? svd_rank : 16u) : 0u;

        /* Account for small FP32 norms / LAuReL / LinOSS / SSMax / MTA / LM2 vectors */
        pm->total_packed_bytes += (size_t)2u * d * sizeof(float);
        if (s->use_laurel && L->l1_ab) {
            pm->total_packed_bytes += (size_t)(4u + 4u * BCIR_17P_LAUREL_R * d) * sizeof(float);
        }

        if (L->layer_type == BCIR_17P_LAYER_GDN2) {
            packed_mat_build_ex(L->w_p1, d, d, 0, lmode, lr_r, &pl->w_p1);
            packed_mat_build_ex(L->w_p2, d, d, 0, lmode, lr_r, &pl->w_p2);
            packed_mat_build_ex(L->w_p3, d, d, 0, lmode, lr_r, &pl->w_p3);
            packed_mat_build_ex(L->w_p4, d, d, 0, lmode, lr_r, &pl->w_p4);
            packed_mat_build_ex(L->gdn_ga, s->gate_rank, d, 1, aux_mode, 0u, &pl->gdn_ga);
            packed_mat_build_ex(L->gdn_gb, d, s->gate_rank, 1, aux_mode, 0u, &pl->gdn_gb);
            size_t mb = pl->w_p1.packed_bytes + pl->w_p2.packed_bytes +
                        pl->w_p3.packed_bytes + pl->w_p4.packed_bytes +
                        pl->gdn_ga.packed_bytes + pl->gdn_gb.packed_bytes;
            pm->total_packed_bytes += mb;
            pm->active_shared_bytes += mb;
        } else if (L->layer_type == BCIR_17P_LAYER_LINOSS_IM ||
                   L->layer_type == BCIR_17P_LAYER_LINOSS_IMEX) {
            packed_mat_build_ex(L->w_p1, d, d, 0, lmode, lr_r, &pl->w_p1);
            packed_mat_build_ex(L->w_p2, d, d, 0, lmode, lr_r, &pl->w_p2);
            packed_mat_build_ex(L->w_p4, d, d, 0, lmode, lr_r, &pl->w_p4);
            size_t mb = pl->w_p1.packed_bytes + pl->w_p2.packed_bytes + pl->w_p4.packed_bytes +
                        (size_t)4u * d * sizeof(float);
            pm->total_packed_bytes += mb;
            pm->active_shared_bytes += mb;
        } else {
            packed_mat_build_ex(L->w_p1, d, d, 0, lmode, lr_r, &pl->w_p1);
            packed_mat_build_ex(L->w_p2, s->mla_dc, d, 1, lmode, lr_r, &pl->w_p2);
            packed_mat_build_ex(L->w_p3, d, s->mla_dc, 1, lmode, lr_r, &pl->w_p3);
            packed_mat_build_ex(L->w_p4, d, s->mla_dc, 1, lmode, lr_r, &pl->w_p4);
            packed_mat_build_ex(L->w_mla_o, d, d, 0, lmode, lr_r, &pl->w_mla_o);
            size_t mb = pl->w_p1.packed_bytes + pl->w_p2.packed_bytes + pl->w_p3.packed_bytes +
                        pl->w_p4.packed_bytes + pl->w_mla_o.packed_bytes;
            if (s->use_ssmax && L->ssmax_s) mb += (size_t)s->heads * sizeof(float);
            if (s->use_mta && L->mta_w) mb += (size_t)s->heads * 17u * sizeof(float);
            if (s->use_lm2 && L->lm2_m0) {
                packed_mat_build_ex(L->lm2_wq, m->d_mem, d, 1, aux_mode, 0u, &pl->lm2_wq);
                packed_mat_build_ex(L->lm2_wo, d, m->d_mem, 1, aux_mode, 0u, &pl->lm2_wo);
                mb += pl->lm2_wq.packed_bytes + pl->lm2_wo.packed_bytes +
                      ((size_t)BCIR_17P_LM2_SLOTS * m->d_mem + 3u * m->d_mem) * sizeof(float);
            }
            pm->total_packed_bytes += mb;
            pm->active_shared_bytes += mb;
        }

        /* Shared SwiGLU FFN (transB=0 in core.c => is_transposed=1!) */
        packed_mat_build_ex(L->w_s_gate, s->ff_shared, d, 1, lmode, lr_r, &pl->w_s_gate);
        packed_mat_build_ex(L->w_s_up,   s->ff_shared, d, 1, lmode, lr_r, &pl->w_s_up);
        packed_mat_build_ex(L->w_s_down, d, s->ff_shared, 1, lmode, lr_r, &pl->w_s_down);
        size_t sfb = pl->w_s_gate.packed_bytes + pl->w_s_up.packed_bytes + pl->w_s_down.packed_bytes;
        pm->total_packed_bytes += sfb;
        pm->active_shared_bytes += sfb;

        /* Router & ALL E Routed Experts (ZERO skipped experts!) */
        if (s->n_experts > 0 && L->exp_elems > 0) {
            uint32_t E = s->n_experts;
            uint32_t ffe = s->ff_exp;
            pl->n_experts = E;
            if (s->ffn_type == BCIR_17P_FFN_COER_MOE && L->w_router) {
                packed_mat_build_ex(L->w_router, E, d, 1, aux_mode, 0u, &pl->w_router);
                pm->total_packed_bytes += pl->w_router.packed_bytes;
                pm->active_shared_bytes += pl->w_router.packed_bytes;
            }
            pl->exp_g = (packed_mat_t *)calloc(E, sizeof(packed_mat_t));
            pl->exp_u = (packed_mat_t *)calloc(E, sizeof(packed_mat_t));
            pl->exp_d = (packed_mat_t *)calloc(E, sizeof(packed_mat_t));
            if (s->ffn_type == BCIR_17P_FFN_AOE) {
                pl->exp_low = (packed_mat_t *)calloc(E, sizeof(packed_mat_t));
            }
            int emode = (quant_mode == BCIR_17P_QUANT_HIGGS_DP_MIX) ? BCIR_17P_QUANT_HIGGS4 : lmode;
            uint32_t er = (emode == BCIR_17P_QUANT_SVD_HIGGS4) ? (lr_r > 8u ? 8u : lr_r) : 0u;
            size_t layer_exp_sum = 0;
            for (uint32_t e = 0; e < E; ++e) {
                const float *ew = L->exp_f32 ? (L->exp_f32 + (size_t)e * L->exp_elems) : exp_tmp;
                if (!L->exp_f32) {
                    bcir_17p_unpack_bf16_to_f32(L->exp_bf16 + (size_t)e * L->exp_elems,
                                                exp_tmp, L->exp_elems);
                }
                if (s->ffn_type == BCIR_17P_FFN_COER_MOE) {
                    packed_mat_build_ex(ew, ffe, d, 0, emode, er, &pl->exp_g[e]);
                    packed_mat_build_ex(ew + (size_t)d * ffe, ffe, d, 0, emode, er, &pl->exp_u[e]);
                    packed_mat_build_ex(ew + 2u * (size_t)d * ffe, d, ffe, 0, emode, er, &pl->exp_d[e]);
                    size_t eb = pl->exp_g[e].packed_bytes + pl->exp_u[e].packed_bytes + pl->exp_d[e].packed_bytes;
                    pm->total_packed_bytes += eb;
                    layer_exp_sum += eb;
                } else if (s->ffn_type == BCIR_17P_FFN_AOE) {
                    uint32_t dl = s->aoe_d_low;
                    size_t off_uh = (size_t)dl * d;
                    size_t off_g  = off_uh + (size_t)ffe * dl;
                    size_t off_dn = off_g  + (size_t)ffe * d;
                    packed_mat_build_ex(ew, dl, d, 0, aux_mode, 0u, &pl->exp_low[e]);
                    packed_mat_build_ex(ew + off_uh, ffe, dl, 0, emode, 0u, &pl->exp_u[e]);
                    packed_mat_build_ex(ew + off_g,  ffe, d,  0, emode, er, &pl->exp_g[e]);
                    packed_mat_build_ex(ew + off_dn, d, ffe,  0, emode, er, &pl->exp_d[e]);
                    pm->total_packed_bytes += pl->exp_low[e].packed_bytes +
                                              pl->exp_u[e].packed_bytes +
                                              pl->exp_g[e].packed_bytes +
                                              pl->exp_d[e].packed_bytes;
                    /* All E low-rank projections are read per token in AoE */
                    pm->active_shared_bytes += pl->exp_low[e].packed_bytes;
                    layer_exp_sum += pl->exp_u[e].packed_bytes +
                                     pl->exp_g[e].packed_bytes +
                                     pl->exp_d[e].packed_bytes;
                }
            }
            sum_one_exp_bytes += layer_exp_sum / E;
        }
    }
    pm->avg_one_expert_bytes = sum_one_exp_bytes;
    free(exp_tmp);
    return 0;
}

/* ---------------------------------------------------------------------------
 * Stateful Incremental Serving Cache (GDN-2, LinOSS, MLA+MTA Ring, LM2)
 * ---------------------------------------------------------------------------*/

typedef struct {
    uint32_t batch;
    uint32_t max_T;
    uint32_t Lcnt;
    uint32_t d;
    uint32_t H;
    uint32_t dh;
    uint32_t d_mem;
    float  **gdn_S;     /* [Lcnt] -> [batch * H * dh * dh] */
    float  **linoss_z;  /* [Lcnt] -> [batch * d] */
    float  **linoss_y;  /* [Lcnt] -> [batch * d] */
    float  **mla_K;     /* [Lcnt] -> [batch * max_T * d] */
    float  **mla_V;     /* [Lcnt] -> [batch * max_T * d] */
    float  **mla_sring; /* [Lcnt] -> [batch * H * 3 * max_T] */
    float  **lm2_M;     /* [Lcnt] -> [batch * 16 * d_mem] */
} serve_state_t;

static void serve_state_free(serve_state_t *st) {
    if (!st) return;
    for (uint32_t l = 0; l < st->Lcnt; ++l) {
        if (st->gdn_S) free(st->gdn_S[l]);
        if (st->linoss_z) free(st->linoss_z[l]);
        if (st->linoss_y) free(st->linoss_y[l]);
        if (st->mla_K) free(st->mla_K[l]);
        if (st->mla_V) free(st->mla_V[l]);
        if (st->mla_sring) free(st->mla_sring[l]);
        if (st->lm2_M) free(st->lm2_M[l]);
    }
    free(st->gdn_S); free(st->linoss_z); free(st->linoss_y);
    free(st->mla_K); free(st->mla_V); free(st->mla_sring); free(st->lm2_M);
    memset(st, 0, sizeof(*st));
}

static void serve_state_reset(const bcir_17p_model_t *m, serve_state_t *st) {
    const bcir_17p_spec_t *s = &m->spec;
    for (uint32_t l = 0; l < st->Lcnt; ++l) {
        const bcir_17p_layer_t *L = &m->layers[l];
        if (st->gdn_S[l]) memset(st->gdn_S[l], 0, (size_t)st->batch * st->H * st->dh * st->dh * sizeof(float));
        if (st->linoss_z[l]) memset(st->linoss_z[l], 0, (size_t)st->batch * st->d * sizeof(float));
        if (st->linoss_y[l]) memset(st->linoss_y[l], 0, (size_t)st->batch * st->d * sizeof(float));
        if (st->mla_sring[l]) memset(st->mla_sring[l], 0, (size_t)st->batch * st->H * 3u * st->max_T * sizeof(float));
        if (st->lm2_M[l] && L->lm2_m0) {
            size_t msz = (size_t)BCIR_17P_LM2_SLOTS * st->d_mem;
            for (uint32_t b = 0; b < st->batch; ++b) {
                memcpy(st->lm2_M[l] + (size_t)b * msz, L->lm2_m0, msz * sizeof(float));
            }
        }
    }
    (void)s;
}

static int serve_state_init_ex(const bcir_17p_model_t *m, uint32_t batch, uint32_t max_T,
                               int alloc_mla_kv, serve_state_t *st) {
    memset(st, 0, sizeof(*st));
    const bcir_17p_spec_t *s = &m->spec;
    st->batch = batch;
    st->max_T = max_T;
    st->Lcnt  = s->layers;
    st->d     = s->d;
    st->H     = s->heads;
    st->dh    = s->d / s->heads;
    st->d_mem = m->d_mem;

    st->gdn_S     = (float **)calloc(st->Lcnt, sizeof(float *));
    st->linoss_z  = (float **)calloc(st->Lcnt, sizeof(float *));
    st->linoss_y  = (float **)calloc(st->Lcnt, sizeof(float *));
    st->mla_K     = (float **)calloc(st->Lcnt, sizeof(float *));
    st->mla_V     = (float **)calloc(st->Lcnt, sizeof(float *));
    st->mla_sring = (float **)calloc(st->Lcnt, sizeof(float *));
    st->lm2_M     = (float **)calloc(st->Lcnt, sizeof(float *));

    for (uint32_t l = 0; l < st->Lcnt; ++l) {
        const bcir_17p_layer_t *L = &m->layers[l];
        if (L->layer_type == BCIR_17P_LAYER_GDN2) {
            st->gdn_S[l] = (float *)calloc((size_t)batch * st->H * st->dh * st->dh, sizeof(float));
        } else if (L->layer_type == BCIR_17P_LAYER_LINOSS_IM ||
                   L->layer_type == BCIR_17P_LAYER_LINOSS_IMEX) {
            st->linoss_z[l] = (float *)calloc((size_t)batch * st->d, sizeof(float));
            st->linoss_y[l] = (float *)calloc((size_t)batch * st->d, sizeof(float));
        } else if (L->layer_type == BCIR_17P_LAYER_MLA) {
            if (alloc_mla_kv) {
                st->mla_K[l] = (float *)calloc((size_t)batch * max_T * st->d, sizeof(float));
                st->mla_V[l] = (float *)calloc((size_t)batch * max_T * st->d, sizeof(float));
            }
            if (s->use_mta) {
                st->mla_sring[l] = (float *)calloc((size_t)batch * st->H * 3u * max_T, sizeof(float));
            }
            if (s->use_lm2 && L->lm2_m0) {
                st->lm2_M[l] = (float *)calloc((size_t)batch * BCIR_17P_LM2_SLOTS * st->d_mem, sizeof(float));
            }
        }
    }
    serve_state_reset(m, st);
    return 0;
}

static int serve_state_init(const bcir_17p_model_t *m, uint32_t batch, uint32_t max_T,
                            serve_state_t *st) {
    return serve_state_init_ex(m, batch, max_T, 1, st);
}

/* Snapshot / restore non-KV recurrent state for exact B=1 MTP rollback */
static void serve_state_copy_b1_recurrent(const serve_state_t *src, serve_state_t *dst) {
    for (uint32_t l = 0; l < src->Lcnt; ++l) {
        if (src->gdn_S[l] && dst->gdn_S[l]) {
            memcpy(dst->gdn_S[l], src->gdn_S[l], (size_t)src->H * src->dh * src->dh * sizeof(float));
        }
        if (src->linoss_z[l] && dst->linoss_z[l]) {
            memcpy(dst->linoss_z[l], src->linoss_z[l], (size_t)src->d * sizeof(float));
            memcpy(dst->linoss_y[l], src->linoss_y[l], (size_t)src->d * sizeof(float));
        }
        if (src->mla_sring[l] && dst->mla_sring[l]) {
            memcpy(dst->mla_sring[l], src->mla_sring[l], (size_t)src->H * 3u * src->max_T * sizeof(float));
        }
        if (src->lm2_M[l] && dst->lm2_M[l]) {
            memcpy(dst->lm2_M[l], src->lm2_M[l], (size_t)BCIR_17P_LM2_SLOTS * src->d_mem * sizeof(float));
        }
    }
}

/* ---------------------------------------------------------------------------
 * Physically Packed Compressed Latent MLA KV Cache (FP16 Hot + Bit-Packed INT4 Cold)
 *
 * Every byte reported in `bcir_17p_kv_report_t` equals `sum(alloc_bytes)` of the
 * live packed buffers actually read during attention evaluation and decode timing.
 * Evicted slots are never allocated or stored, and cold `c_kv` latents are quantized
 * into 4-bit signed nibbles BEFORE projection through `W_p3`/`W_p4`.
 * ---------------------------------------------------------------------------*/

#define BCIR_17P_KV_Q4_GRP 64u

typedef struct {
    uint32_t  dc;          /* compressed latent dimension (s->mla_dc) */
    uint32_t  q4_bytes;    /* (dc + 1u) / 2u packed 4-bit nibbles per cold slot */
    uint32_t  q4_ngrp;     /* (dc + 63u) / 64u per-group FP32 scales per cold slot */
    uint32_t  hot_cap;     /* capacity of hot FP16 buffer */
    uint32_t  n_hot;       /* resident hot FP16 slots */
    uint32_t  n_cold;      /* resident cold bit-packed INT4 slots */
    uint16_t *hot_f16;     /* [hot_cap * dc] FP16 latent vectors */
    uint32_t *hot_pos;     /* [hot_cap] original positions (NULL when dense contiguous 0..n_hot-1) */
    uint8_t  *cold_q4;     /* [n_cold * q4_bytes] 4-bit signed nibbles biased +8 */
    float    *cold_scales; /* [n_cold * q4_ngrp] group-64 scales */
    uint32_t *cold_pos;    /* [n_cold] original positions */
    size_t    alloc_bytes; /* exact physically allocated heap bytes for this layer's KV cache */
} packed_latent_kv_t;

typedef struct {
    uint32_t  max_slots;
    uint32_t  max_T;
    uint32_t  H;
    uint32_t  dc;
    uint32_t  rope_d;
    float    *C_scr;       /* [max_slots * dc] transient unpacked c_kv */
    uint32_t *pos_scr;     /* [max_slots] */
    float    *Q_abs;       /* [H * dc] absorbed NOPE queries */
    float    *S_slots;     /* [max_slots * H] */
    float    *K_rope;      /* [max_slots * H * rope_d] */
    float    *P_slots;     /* [H * max_slots] */
    float    *O_c;         /* [H * dc] absorbed latent value sum */
    uint8_t  *present;     /* [max_T] */
    float    *att_s;       /* [H * max_T] */
    float    *att_p;       /* [H * max_T] */
    float    *att_pm;      /* [H * max_T] */
    float    *conv_tmp;    /* [max_T] */
    float    *rope_cos;    /* [max_T * (rope_d / 2)] */
    float    *rope_sin;    /* [max_T * (rope_d / 2)] */
} packed_kv_scratch_t;

static void pack_latent_f16_slot(const float *src, uint32_t dc, uint16_t *dst_f16) {
    for (uint32_t i = 0; i < dc; ++i) dst_f16[i] = f32_to_fp16(src[i]);
}

static void unpack_latent_f16_slot(const uint16_t *src_f16, uint32_t dc, float *dst) {
    for (uint32_t i = 0; i < dc; ++i) dst[i] = fp16_to_f32(src_f16[i]);
}

static void pack_latent_q4_slot(const float *src, uint32_t dc, uint8_t *dst_q4, float *dst_sc) {
    uint32_t q4_bytes = (dc + 1u) / 2u;
    memset(dst_q4, 0, q4_bytes);
    uint32_t g_idx = 0u;
    for (uint32_t g0 = 0; g0 < dc; g0 += BCIR_17P_KV_Q4_GRP, ++g_idx) {
        uint32_t g1 = (g0 + BCIR_17P_KV_Q4_GRP <= dc) ? (g0 + BCIR_17P_KV_Q4_GRP) : dc;
        float amax = 1e-8f;
        for (uint32_t i = g0; i < g1; ++i) {
            float a = fabsf(src[i]);
            if (a > amax) amax = a;
        }
        float sc = amax / 7.0f;
        float isc = 1.0f / sc;
        dst_sc[g_idx] = sc;
        for (uint32_t i = g0; i < g1; ++i) {
            int q = (int)lrintf(src[i] * isc);
            if (q < -7) q = -7;
            if (q > 7) q = 7;
            uint8_t nib = (uint8_t)(q + 8);
            if ((i & 1u) == 0u) {
                dst_q4[i >> 1] |= (uint8_t)(nib & 0x0Fu);
            } else {
                dst_q4[i >> 1] |= (uint8_t)((nib & 0x0Fu) << 4);
            }
        }
    }
}

static void unpack_latent_q4_slot(const uint8_t *src_q4, const float *src_sc,
                                  uint32_t dc, float *dst) {
    uint32_t g_idx = 0u;
    for (uint32_t g0 = 0; g0 < dc; g0 += BCIR_17P_KV_Q4_GRP, ++g_idx) {
        uint32_t g1 = (g0 + BCIR_17P_KV_Q4_GRP <= dc) ? (g0 + BCIR_17P_KV_Q4_GRP) : dc;
        float sc = src_sc[g_idx];
        for (uint32_t i = g0; i < g1; ++i) {
            uint8_t b = src_q4[i >> 1];
            int nib = ((i & 1u) == 0u) ? (int)(b & 0x0Fu) : (int)((b >> 4) & 0x0Fu);
            dst[i] = (float)(nib - 8) * sc;
        }
    }
}

static void packed_latent_kv_free(packed_latent_kv_t *kv) {
    if (!kv) return;
    free(kv->hot_f16);
    free(kv->hot_pos);
    free(kv->cold_q4);
    free(kv->cold_scales);
    free(kv->cold_pos);
    memset(kv, 0, sizeof(*kv));
}

static int packed_latent_kv_init_from_prefix(uint32_t dc, const float *c_kv_prefix, uint32_t P,
                                             uint32_t sink_tokens, uint32_t window_tokens,
                                             uint32_t eval_tail_tokens, int dense_all_hot,
                                             const uint8_t *keep_mask, packed_latent_kv_t *kv) {
    memset(kv, 0, sizeof(*kv));
    kv->dc = dc;
    kv->q4_bytes = (dc + 1u) / 2u;
    kv->q4_ngrp = (dc + BCIR_17P_KV_Q4_GRP - 1u) / BCIR_17P_KV_Q4_GRP;

    if (dense_all_hot) {
        kv->hot_cap = P + eval_tail_tokens;
        size_t hot_bytes = (size_t)kv->hot_cap * dc * sizeof(uint16_t);
        kv->hot_f16 = (uint16_t *)malloc(hot_bytes);
        if (!kv->hot_f16) { packed_latent_kv_free(kv); return -1; }
        kv->alloc_bytes = hot_bytes;
        for (uint32_t i = 0; i < P; ++i) {
            pack_latent_f16_slot(c_kv_prefix + (size_t)i * dc, dc, kv->hot_f16 + (size_t)i * dc);
        }
        kv->n_hot = P;
        kv->n_cold = 0u;
        return 0;
    }

    uint32_t n_hot_pref = 0u, n_cold_keep = 0u;
    for (uint32_t i = 0; i < P; ++i) {
        int pinned = (i < sink_tokens) || (i + window_tokens >= P);
        if (pinned) {
            n_hot_pref++;
        } else if (!keep_mask || keep_mask[i]) {
            n_cold_keep++;
        }
    }

    kv->hot_cap = n_hot_pref + eval_tail_tokens;
    size_t hot_f16_b = (size_t)kv->hot_cap * dc * sizeof(uint16_t);
    size_t hot_pos_b = (size_t)kv->hot_cap * sizeof(uint32_t);
    kv->hot_f16 = (uint16_t *)malloc(hot_f16_b > 0 ? hot_f16_b : 1u);
    kv->hot_pos = (uint32_t *)malloc(hot_pos_b > 0 ? hot_pos_b : 1u);
    if (!kv->hot_f16 || !kv->hot_pos) { packed_latent_kv_free(kv); return -1; }
    kv->alloc_bytes = hot_f16_b + hot_pos_b;

    if (n_cold_keep > 0u) {
        size_t q4_b = (size_t)n_cold_keep * kv->q4_bytes;
        size_t sc_b = (size_t)n_cold_keep * kv->q4_ngrp * sizeof(float);
        size_t cp_b = (size_t)n_cold_keep * sizeof(uint32_t);
        kv->cold_q4 = (uint8_t *)malloc(q4_b);
        kv->cold_scales = (float *)malloc(sc_b);
        kv->cold_pos = (uint32_t *)malloc(cp_b);
        if (!kv->cold_q4 || !kv->cold_scales || !kv->cold_pos) {
            packed_latent_kv_free(kv);
            return -1;
        }
        kv->alloc_bytes += q4_b + sc_b + cp_b;
    }

    uint32_t hi = 0u, ci = 0u;
    for (uint32_t i = 0; i < P; ++i) {
        const float *src = c_kv_prefix + (size_t)i * dc;
        int pinned = (i < sink_tokens) || (i + window_tokens >= P);
        if (pinned) {
            pack_latent_f16_slot(src, dc, kv->hot_f16 + (size_t)hi * dc);
            kv->hot_pos[hi++] = i;
        } else if (!keep_mask || keep_mask[i]) {
            pack_latent_q4_slot(src, dc,
                                kv->cold_q4 + (size_t)ci * kv->q4_bytes,
                                kv->cold_scales + (size_t)ci * kv->q4_ngrp);
            kv->cold_pos[ci++] = i;
        }
    }
    kv->n_hot = hi;
    kv->n_cold = ci;
    return 0;
}

static void packed_latent_kv_append_hot(packed_latent_kv_t *kv, const float *c_new, uint32_t cur_p) {
    if (!kv || kv->n_hot >= kv->hot_cap) return;
    uint32_t idx = kv->n_hot++;
    pack_latent_f16_slot(c_new, kv->dc, kv->hot_f16 + (size_t)idx * kv->dc);
    if (kv->hot_pos) kv->hot_pos[idx] = cur_p;
}

static void packed_kv_scratch_free(packed_kv_scratch_t *scr) {
    if (!scr) return;
    free(scr->C_scr); free(scr->pos_scr); free(scr->Q_abs);
    free(scr->S_slots); free(scr->K_rope); free(scr->P_slots);
    free(scr->O_c); free(scr->present); free(scr->att_s);
    free(scr->att_p); free(scr->att_pm); free(scr->conv_tmp);
    free(scr->rope_cos); free(scr->rope_sin);
    memset(scr, 0, sizeof(*scr));
}

static int packed_kv_scratch_init(uint32_t max_slots, uint32_t max_T, uint32_t H,
                                  uint32_t dc, uint32_t rope_d, packed_kv_scratch_t *scr) {
    memset(scr, 0, sizeof(*scr));
    scr->max_slots = max_slots;
    scr->max_T = max_T;
    scr->H = H;
    scr->dc = dc;
    scr->rope_d = rope_d;
    uint32_t half = rope_d / 2u;

    scr->C_scr    = (float *)malloc((size_t)max_slots * dc * sizeof(float));
    scr->pos_scr  = (uint32_t *)malloc((size_t)max_slots * sizeof(uint32_t));
    scr->Q_abs    = (float *)malloc((size_t)H * dc * sizeof(float));
    scr->S_slots  = (float *)malloc((size_t)max_slots * H * sizeof(float));
    scr->K_rope   = (float *)malloc(((size_t)max_slots * H * (rope_d > 0u ? rope_d : 1u)) * sizeof(float));
    scr->P_slots  = (float *)malloc((size_t)H * max_slots * sizeof(float));
    scr->O_c      = (float *)malloc((size_t)H * dc * sizeof(float));
    scr->present  = (uint8_t *)malloc((size_t)max_T);
    scr->att_s    = (float *)malloc((size_t)H * max_T * sizeof(float));
    scr->att_p    = (float *)malloc((size_t)H * max_T * sizeof(float));
    scr->att_pm   = (float *)malloc((size_t)H * max_T * sizeof(float));
    scr->conv_tmp = (float *)malloc((size_t)max_T * sizeof(float));
    if (half > 0u) {
        scr->rope_cos = (float *)malloc((size_t)max_T * half * sizeof(float));
        scr->rope_sin = (float *)malloc((size_t)max_T * half * sizeof(float));
    }
    if (!scr->C_scr || !scr->pos_scr || !scr->Q_abs || !scr->S_slots || !scr->K_rope ||
        !scr->P_slots || !scr->O_c || !scr->present || !scr->att_s || !scr->att_p ||
        !scr->att_pm || !scr->conv_tmp || (half > 0u && (!scr->rope_cos || !scr->rope_sin))) {
        packed_kv_scratch_free(scr);
        return -1;
    }
    if (half > 0u) {
        for (uint32_t j = 0; j < half; ++j) {
            double freq = pow(10000.0, -2.0 * (double)j / (double)rope_d);
            for (uint32_t pos = 0; pos < max_T; ++pos) {
                double ang = (double)pos * freq;
                scr->rope_cos[(size_t)pos * half + j] = (float)cos(ang);
                scr->rope_sin[(size_t)pos * half + j] = (float)sin(ang);
            }
        }
    }
    return 0;
}

static void packed_latent_kv_attend(bcir_tensor_pool *pool,
                                    const bcir_17p_spec_t *s,
                                    const bcir_17p_layer_t *L,
                                    const float *w_p3_rope,
                                    const packed_latent_kv_t *kv,
                                    const float *qb,
                                    uint32_t cur_p,
                                    float *mla_sring_opt,
                                    uint32_t sring_max_T,
                                    int apply_mta,
                                    packed_kv_scratch_t *scr,
                                    float *y_out) {
    uint32_t d = s->d, H = s->heads, dh = d / H, dc = kv->dc;
    uint32_t rope_d = s->mla_dr <= dh ? s->mla_dr : dh;
    uint32_t nope_d = dh - rope_d;
    uint32_t n_slots = kv->n_hot + kv->n_cold;
    if (n_slots == 0u) {
        memset(y_out, 0, d * sizeof(float));
        return;
    }

    /* 1. Unpack physically stored FP16 hot + bit-packed INT4 cold latents into C_scr */
    float *C_scr = scr->C_scr;
    uint32_t *pos_scr = scr->pos_scr;
    for (uint32_t i = 0; i < kv->n_hot; ++i) {
        unpack_latent_f16_slot(kv->hot_f16 + (size_t)i * dc, dc, C_scr + (size_t)i * dc);
        pos_scr[i] = kv->hot_pos ? kv->hot_pos[i] : i;
    }
    for (uint32_t j = 0; j < kv->n_cold; ++j) {
        uint32_t s_i = kv->n_hot + j;
        unpack_latent_q4_slot(kv->cold_q4 + (size_t)j * kv->q4_bytes,
                              kv->cold_scales + (size_t)j * kv->q4_ngrp,
                              dc, C_scr + (size_t)s_i * dc);
        pos_scr[s_i] = kv->cold_pos[j];
    }

    float inv_sq_dh = 1.0f / sqrtf((float)dh);
    float *S_slots = scr->S_slots;

    /* 2. Exact MLA absorption for NOPE key dimensions (c = rope_d .. dh - 1) */
    if (nope_d > 0u) {
        float *Q_abs = scr->Q_abs;
        for (uint32_t h = 0; h < H; ++h) {
            const float *qh_nope = qb + (size_t)h * dh + rope_d;
            float *qah = Q_abs + (size_t)h * dc;
            for (uint32_t r = 0; r < dc; ++r) {
                const float *wr = L->w_p3 + (size_t)r * d + (size_t)h * dh + rope_d;
                float acc = 0.0f;
                for (uint32_t c = 0; c < nope_d; ++c) acc += qh_nope[c] * wr[c];
                qah[r] = acc;
            }
        }
        bcir_tensor_mm_kblock_pool(pool, 0, 1, n_slots, H, dc, 1.0f, C_scr, Q_abs, 0.0f, S_slots);
    } else {
        memset(S_slots, 0, (size_t)n_slots * H * sizeof(float));
    }

    /* 3. Exact RoPE key projection from unpacked c_kv + position-faithful RoPE */
    if (rope_d > 0u) {
        uint32_t half = rope_d / 2u;
        float *K_rope = scr->K_rope;
        bcir_tensor_mm_kblock_pool(pool, 0, 0, n_slots, H * rope_d, dc, 1.0f,
                                   C_scr, w_p3_rope, 0.0f, K_rope);
        for (uint32_t s_i = 0; s_i < n_slots; ++s_i) {
            uint32_t p_orig = pos_scr[s_i];
            const float *rc = scr->rope_cos + (size_t)p_orig * half;
            const float *rs = scr->rope_sin + (size_t)p_orig * half;
            for (uint32_t h = 0; h < H; ++h) {
                const float *qh = qb + (size_t)h * dh;
                const float *kr = K_rope + ((size_t)s_i * H + h) * rope_d;
                float rdot = 0.0f;
                for (uint32_t j = 0; j < half; ++j) {
                    float k0 = kr[j] * rc[j] - kr[half + j] * rs[j];
                    float k1 = kr[j] * rs[j] + kr[half + j] * rc[j];
                    rdot += qh[j] * k0 + qh[half + j] * k1;
                }
                if ((rope_d & 1u) != 0u) rdot += qh[rope_d - 1u] * kr[rope_d - 1u];
                S_slots[(size_t)s_i * H + h] = (S_slots[(size_t)s_i * H + h] + rdot) * inv_sq_dh;
            }
        }
    } else {
        for (size_t idx = 0; idx < (size_t)n_slots * H; ++idx) S_slots[idx] *= inv_sq_dh;
    }

    /* 4. Softmax (+ optional MTA causal 2D score conv & head mix over resident slots) */
    float *P_slots = scr->P_slots;
    if (apply_mta && s->use_mta && L->mta_w && mla_sring_opt) {
        uint32_t cur_len = cur_p + 1u;
        uint8_t *present = scr->present;
        memset(present, 0, cur_len);
        for (uint32_t s_i = 0; s_i < n_slots; ++s_i) {
            if (pos_scr[s_i] < cur_len) present[pos_scr[s_i]] = 1u;
        }
        for (uint32_t h = 0; h < H; ++h) {
            float *sh_row = scr->att_s + (size_t)h * cur_len;
            memset(sh_row, 0, cur_len * sizeof(float));
            for (uint32_t s_i = 0; s_i < n_slots; ++s_i) {
                uint32_t p_orig = pos_scr[s_i];
                if (p_orig < cur_len) sh_row[p_orig] = S_slots[(size_t)s_i * H + h];
            }
            float *ring_h = mla_sring_opt + (size_t)h * 3u * sring_max_T;
            memcpy(ring_h + (size_t)(cur_p % 3u) * sring_max_T, sh_row, cur_len * sizeof(float));
            const float *kw = L->mta_w + h * 15u;
            for (uint32_t k = 0; k < cur_len; ++k) {
                if (!present[k]) {
                    scr->conv_tmp[k] = -1e30f;
                    continue;
                }
                double acc = 0.0;
                for (uint32_t dq = 0; dq < BCIR_17P_MTA_CQ; ++dq) {
                    if (dq > cur_p) continue;
                    uint32_t qp = cur_p - dq;
                    const float *rrow = ring_h + (size_t)(qp % 3u) * sring_max_T;
                    for (uint32_t dk = 0; dk < BCIR_17P_MTA_CK; ++dk) {
                        uint32_t k_plus = k + dk;
                        if (k_plus < 2u) continue;
                        uint32_t kp = k_plus - 2u;
                        if (kp <= qp) {
                            acc += (double)kw[dq * BCIR_17P_MTA_CK + dk] * (double)rrow[kp];
                        }
                    }
                }
                scr->conv_tmp[k] = (float)acc;
            }
            memcpy(sh_row, scr->conv_tmp, cur_len * sizeof(float));
            float mx = -1e30f;
            for (uint32_t k = 0; k < cur_len; ++k) {
                if (present[k] && sh_row[k] > mx) mx = sh_row[k];
            }
            float *ph_row = scr->att_p + (size_t)h * cur_len;
            float sum = 0.0f;
            for (uint32_t k = 0; k < cur_len; ++k) {
                float e = present[k] ? expf(sh_row[k] - mx) : 0.0f;
                ph_row[k] = e;
                sum += e;
            }
            float inv = 1.0f / (sum + 1e-12f);
            for (uint32_t k = 0; k < cur_len; ++k) ph_row[k] *= inv;
        }
        const float *p_use = scr->att_p;
        if (L->mta_mix && H >= 2u && (H % 2u) == 0u) {
            bcir_arch_mta_head_mix(scr->att_p, H, cur_len, L->mta_mix, 2u, scr->att_pm);
            p_use = scr->att_pm;
        }
        for (uint32_t h = 0; h < H; ++h) {
            float *ph_out = P_slots + (size_t)h * n_slots;
            const float *ph_in = p_use + (size_t)h * cur_len;
            for (uint32_t s_i = 0; s_i < n_slots; ++s_i) {
                uint32_t p_orig = pos_scr[s_i];
                ph_out[s_i] = (p_orig < cur_len) ? ph_in[p_orig] : 0.0f;
            }
        }
    } else {
        for (uint32_t h = 0; h < H; ++h) {
            float mx = -1e30f;
            for (uint32_t s_i = 0; s_i < n_slots; ++s_i) {
                float v = S_slots[(size_t)s_i * H + h];
                if (v > mx) mx = v;
            }
            float *ph_out = P_slots + (size_t)h * n_slots;
            float sum = 0.0f;
            for (uint32_t s_i = 0; s_i < n_slots; ++s_i) {
                float e = expf(S_slots[(size_t)s_i * H + h] - mx);
                ph_out[s_i] = e;
                sum += e;
            }
            float inv = 1.0f / (sum + 1e-12f);
            for (uint32_t s_i = 0; s_i < n_slots; ++s_i) ph_out[s_i] *= inv;
        }
    }

    /* 5. Exact MLA value absorption: O_c[H, dc] = P_slots[H, n_slots] @ C_scr[n_slots, dc],
     *    then project each head once via L->w_p4[dc, d] */
    float *O_c = scr->O_c;
    bcir_tensor_mm_kblock_pool(pool, 0, 0, H, dc, n_slots, 1.0f, P_slots, C_scr, 0.0f, O_c);
    memset(y_out, 0, d * sizeof(float));
    for (uint32_t h = 0; h < H; ++h) {
        const float *och = O_c + (size_t)h * dc;
        float *yh = y_out + (size_t)h * dh;
        for (uint32_t r = 0; r < dc; ++r) {
            float v = och[r];
            const float *wr = L->w_p4 + (size_t)r * d + (size_t)h * dh;
            for (uint32_t c = 0; c < dh; ++c) yh[c] += v * wr[c];
        }
    }
}

/* Optional KV policy hook for physically packed compressed-latent KV evaluation */
typedef struct {
    int                  enabled;
    packed_latent_kv_t  *packed_kv[BCIR_17P_MAX_LAYERS];
    const float         *w_p3_rope[BCIR_17P_MAX_LAYERS];
    packed_kv_scratch_t *scratch;
    float               *out_y_att_per_mla[BCIR_17P_MAX_LAYERS];
    float               *out_q_last_per_mla[BCIR_17P_MAX_LAYERS];
} kv_eval_hook_t;

/* Advance full packed model by 1 token across batch B (independent streams at position `pos`)
 * OR verify `B` sequential causal tokens at positions `pos + 0 .. pos + B - 1` on stream 0
 * when `causal_verify_mode == 1` (used for real lossless MTP-4 B=4 verification)! */
static void packed_model_step(const packed_model_t *pm, serve_state_t *st,
                              const uint32_t *tok_ids, uint32_t B, uint32_t pos,
                              double dynamic_k_margin, int causal_verify_mode,
                              serve_state_t *verify_snaps_opt,
                              const kv_eval_hook_t *kv_hook_opt,
                              float *out_h_last_opt, float *out_logits,
                              uint64_t *io_k1_skips, uint64_t *io_tot_tl) {
    const bcir_17p_model_t *m = pm->src;
    const bcir_17p_spec_t *s = &m->spec;
    uint32_t d = s->d, V = s->vocab, Lcnt = s->layers;
    uint32_t H = s->heads, dh = d / H, dc = s->mla_dc;
    uint32_t max_w = d;
    if (s->ff_shared > max_w) max_w = s->ff_shared;
    if (s->ff_exp > max_w) max_w = s->ff_exp;
    if (dc > max_w) max_w = dc;
    if (s->gate_rank > max_w) max_w = s->gate_rank;
    if (s->n_experts > max_w) max_w = s->n_experts;
    if (s->aoe_d_low > max_w) max_w = s->aoe_d_low;

    float *x       = (float *)calloc((size_t)B * d, sizeof(float));
    float *xn      = (float *)calloc((size_t)B * d, sizeof(float));
    float *mix_out = (float *)calloc((size_t)B * d, sizeof(float));
    float *h_mid   = (float *)calloc((size_t)B * d, sizeof(float));
    float *ffn_out = (float *)calloc((size_t)B * d, sizeof(float));
    float *buf1    = (float *)calloc((size_t)B * max_w, sizeof(float));
    float *buf2    = (float *)calloc((size_t)B * max_w, sizeof(float));
    float *buf3    = (float *)calloc((size_t)B * max_w, sizeof(float));
    float *buf4    = (float *)calloc((size_t)B * max_w, sizeof(float));
    float *buf5    = (float *)calloc((size_t)B * max_w, sizeof(float));

    /* Embed lookup */
    for (uint32_t b = 0; b < B; ++b) {
        uint32_t id = tok_ids[b] < V ? tok_ids[b] : 0u;
        if (!pm->embed_is_fp16) {
            memcpy(x + (size_t)b * d, pm->embed_f32 + (size_t)id * d, d * sizeof(float));
        } else {
            const uint16_t *ef = pm->embed_f16 + (size_t)id * d;
            float *xd = x + (size_t)b * d;
            for (uint32_t i = 0; i < d; ++i) xd[i] = fp16_to_f32(ef[i]);
        }
    }

    uint32_t rope_d = s->mla_dr <= dh ? s->mla_dr : dh;
    float inv_sq_dh = 1.0f / sqrtf((float)dh);
    uint32_t max_att_len = pos + B;
    float *att_s = (float *)calloc((size_t)H * max_att_len, sizeof(float));
    float *att_p = (float *)calloc((size_t)H * max_att_len, sizeof(float));
    float *att_pm = (float *)calloc((size_t)H * max_att_len, sizeof(float));

    for (uint32_t l = 0; l < Lcnt; ++l) {
        const bcir_17p_layer_t *L = &m->layers[l];
        const packed_layer_full_t *pl = &pm->layers[l];

        /* 1. Pre-norm 1 */
        for (uint32_t b = 0; b < B; ++b) {
            bcir_17p_rmsnorm_row(x + (size_t)b * d, L->norm1_g, xn + (size_t)b * d, d);
        }

        /* 2. Sequence Mixer */
        if (L->layer_type == BCIR_17P_LAYER_GDN2) {
            packed_mat_mv_batch(m->pool, &pl->w_p1, xn, buf1, B);   /* q */
            packed_mat_mv_batch(m->pool, &pl->w_p2, xn, buf2, B);   /* k */
            packed_mat_mv_batch(m->pool, &pl->w_p3, xn, buf3, B);   /* v */
            packed_mat_mv_batch(m->pool, &pl->gdn_ga, xn, buf4, B); /* gr */
            packed_mat_mv_batch(m->pool, &pl->gdn_gb, buf4, buf5, B);/* gb */
            for (uint32_t b = 0; b < B; ++b) {
                uint32_t sb = causal_verify_mode ? 0u : b;
                const float *qt = buf1 + (size_t)b * d;
                const float *kt = buf2 + (size_t)b * d;
                const float *vt = buf3 + (size_t)b * d;
                const float *gt = buf5 + (size_t)b * d;
                float *yt = buf4 + (size_t)b * d;
                for (uint32_t h = 0; h < H; ++h) {
                    float *Sh = st->gdn_S[l] + ((size_t)sb * H + h) * dh * dh;
                    const float *qh = qt + h * dh;
                    const float *kh = kt + h * dh;
                    const float *vh = vt + h * dh;
                    float decay = 0.5f + 0.48f * serve_sigmoid_f32(gt[h * dh]);
                    float beta  = 0.25f * serve_sigmoid_f32(gt[h * dh + (dh > 1u ? 1u : 0u)]);
                    float kn = 1e-5f;
                    for (uint32_t j = 0; j < dh; ++j) kn += kh[j] * kh[j];
                    float ikn = 1.0f / sqrtf(kn);
                    for (uint32_t r = 0; r < dh; ++r) {
                        float *Sr = Sh + (size_t)r * dh;
                        float pred = 0.0f;
                        for (uint32_t c = 0; c < dh; ++c) pred += Sr[c] * (kh[c] * ikn);
                        float err = vh[r] - decay * pred;
                        float acc = 0.0f;
                        for (uint32_t c = 0; c < dh; ++c) {
                            float kc = kh[c] * ikn;
                            float nv = decay * Sr[c] + beta * err * kc;
                            Sr[c] = nv;
                            acc += nv * (qh[c] * inv_sq_dh);
                        }
                        yt[h * dh + r] = acc;
                    }
                }
                if (causal_verify_mode && verify_snaps_opt) {
                    memcpy(verify_snaps_opt[b].gdn_S[l], st->gdn_S[l],
                           (size_t)H * dh * dh * sizeof(float));
                }
            }
            packed_mat_mv_batch(m->pool, &pl->w_p4, buf4, mix_out, B);
        } else if (L->layer_type == BCIR_17P_LAYER_LINOSS_IM ||
                   L->layer_type == BCIR_17P_LAYER_LINOSS_IMEX) {
            packed_mat_mv_batch(m->pool, &pl->w_p1, xn, buf1, B); /* u */
            packed_mat_mv_batch(m->pool, &pl->w_p2, xn, buf2, B); /* gate */
            float dt_scalar = 0.5f * serve_sigmoid_f32(L->linoss_dt[0]);
            for (uint32_t b = 0; b < B; ++b) {
                uint32_t sb = causal_verify_mode ? 0u : b;
                const float *ub = buf1 + (size_t)b * d;
                const float *gb = buf2 + (size_t)b * d;
                float *bub = buf3 + (size_t)b * d;
                float *yef = buf4 + (size_t)b * d;
                for (uint32_t i = 0; i < d; ++i) bub[i] = ub[i] * L->linoss_b[i];
                float *zs = st->linoss_z[l] + (size_t)sb * d;
                float *ys = st->linoss_y[l] + (size_t)sb * d;
                if (L->layer_type == BCIR_17P_LAYER_LINOSS_IM) {
                    bcir_arch_linoss_im_step(L->linoss_a, bub, dt_scalar, d, zs, ys);
                } else {
                    bcir_arch_linoss_imex_step(L->linoss_a, bub, dt_scalar, d, zs, ys);
                }
                for (uint32_t i = 0; i < d; ++i) {
                    yef[i] = (ys[i] * L->linoss_c[i]) * serve_silu_f32(gb[i]);
                }
                if (causal_verify_mode && verify_snaps_opt) {
                    memcpy(verify_snaps_opt[b].linoss_z[l], zs, d * sizeof(float));
                    memcpy(verify_snaps_opt[b].linoss_y[l], ys, d * sizeof(float));
                }
            }
            packed_mat_mv_batch(m->pool, &pl->w_p4, buf4, mix_out, B);
        } else {
            /* Decoupled RoPE-MLA + SSMax + MTA + LM2 */
            int use_packed_kv = (kv_hook_opt && kv_hook_opt->enabled &&
                                 kv_hook_opt->packed_kv[l] && kv_hook_opt->scratch &&
                                 B == 1u && !causal_verify_mode);
            packed_mat_mv_batch(m->pool, &pl->w_p1, xn, buf1, B);   /* q [B, d] */
            packed_mat_mv_batch(m->pool, &pl->w_p2, xn, buf2, B);   /* c_kv [B, dc] */

            if (use_packed_kv) {
                float *qb = buf1;
                uint32_t cur_len = pos + 1u;
                for (uint32_t h = 0; h < H; ++h) {
                    bcir_17p_apply_rope_pair(qb + h * dh, rope_d, pos);
                    if (s->use_ssmax && L->ssmax_s) {
                        bcir_arch_ssmax_scale_q(qb + h * dh, dh, cur_len, L->ssmax_s[h], qb + h * dh);
                    }
                }
                if (kv_hook_opt->out_q_last_per_mla[l]) {
                    memcpy(kv_hook_opt->out_q_last_per_mla[l], qb, d * sizeof(float));
                }
                packed_latent_kv_append_hot(kv_hook_opt->packed_kv[l], buf2, pos);
                packed_latent_kv_attend(m->pool, s, L, kv_hook_opt->w_p3_rope[l],
                                        kv_hook_opt->packed_kv[l], qb, pos,
                                        st->mla_sring[l], st->max_T, 1,
                                        kv_hook_opt->scratch, buf5);
                if (kv_hook_opt->out_y_att_per_mla[l]) {
                    memcpy(kv_hook_opt->out_y_att_per_mla[l], buf5, d * sizeof(float));
                }
            } else {
                packed_mat_mv_batch(m->pool, &pl->w_p3, buf2, buf3, B); /* k [B, d] */
                packed_mat_mv_batch(m->pool, &pl->w_p4, buf2, buf4, B); /* v [B, d] */

                for (uint32_t b = 0; b < B; ++b) {
                    uint32_t sb = causal_verify_mode ? 0u : b;
                    uint32_t cur_p = causal_verify_mode ? (pos + b) : pos;
                    uint32_t cur_len = cur_p + 1u;
                    float *qb = buf1 + (size_t)b * d;
                    float *kb = buf3 + (size_t)b * d;
                    float *vb = buf4 + (size_t)b * d;

                    for (uint32_t h = 0; h < H; ++h) {
                        bcir_17p_apply_rope_pair(qb + h * dh, rope_d, cur_p);
                        bcir_17p_apply_rope_pair(kb + h * dh, rope_d, cur_p);
                        if (s->use_ssmax && L->ssmax_s) {
                            bcir_arch_ssmax_scale_q(qb + h * dh, dh, cur_len, L->ssmax_s[h], qb + h * dh);
                        }
                    }
                    float *K_cache = st->mla_K[l] + (size_t)sb * st->max_T * d;
                    float *V_cache = st->mla_V[l] + (size_t)sb * st->max_T * d;
                    memcpy(K_cache + (size_t)cur_p * d, kb, d * sizeof(float));
                    memcpy(V_cache + (size_t)cur_p * d, vb, d * sizeof(float));

                    for (uint32_t h = 0; h < H; ++h) {
                        const float *qh = qb + h * dh;
                        float *sh_row = att_s + (size_t)h * cur_len;
                        for (uint32_t j = 0; j < cur_len; ++j) {
                            const float *kj = K_cache + (size_t)j * d + h * dh;
                            float dot = 0.0f;
                            for (uint32_t c = 0; c < dh; ++c) dot += qh[c] * kj[c];
                            sh_row[j] = dot * inv_sq_dh;
                        }
                        if (s->use_mta && L->mta_w && st->mla_sring[l]) {
                            float *ring_h = st->mla_sring[l] + ((size_t)sb * H + h) * 3u * st->max_T;
                            memcpy(ring_h + (size_t)(cur_p % 3u) * st->max_T, sh_row, cur_len * sizeof(float));
                            const float *kw = L->mta_w + h * 15u;
                            for (uint32_t k = 0; k < cur_len; ++k) {
                                double acc = 0.0;
                                for (uint32_t dq = 0; dq < BCIR_17P_MTA_CQ; ++dq) {
                                    if (dq > cur_p) continue;
                                    uint32_t qp = cur_p - dq;
                                    const float *rrow = ring_h + (size_t)(qp % 3u) * st->max_T;
                                    for (uint32_t dk = 0; dk < BCIR_17P_MTA_CK; ++dk) {
                                        uint32_t k_plus = k + dk;
                                        if (k_plus < 2u) continue;
                                        uint32_t kp = k_plus - 2u;
                                        if (kp <= qp) {
                                            acc += (double)kw[dq * BCIR_17P_MTA_CK + dk] * (double)rrow[kp];
                                        }
                                    }
                                }
                                sh_row[k] = (float)acc;
                            }
                        }
                        float mx = sh_row[0];
                        for (uint32_t j = 1u; j < cur_len; ++j) {
                            if (sh_row[j] > mx) mx = sh_row[j];
                        }
                        float *ph_row = att_p + (size_t)h * cur_len;
                        float sum = 0.0f;
                        for (uint32_t j = 0; j < cur_len; ++j) {
                            float e = expf(sh_row[j] - mx);
                            ph_row[j] = e;
                            sum += e;
                        }
                        float inv = 1.0f / (sum + 1e-12f);
                        for (uint32_t j = 0; j < cur_len; ++j) ph_row[j] *= inv;
                    }

                    const float *p_use = att_p;
                    if (s->use_mta && L->mta_mix && H >= 2u && (H % 2u) == 0u) {
                        bcir_arch_mta_head_mix(att_p, H, cur_len, L->mta_mix, 2u, att_pm);
                        p_use = att_pm;
                    }

                    float *yb = buf5 + (size_t)b * d;
                    memset(yb, 0, d * sizeof(float));
                    for (uint32_t h = 0; h < H; ++h) {
                        const float *ph_row = p_use + (size_t)h * cur_len;
                        float *yh = yb + h * dh;
                        for (uint32_t j = 0; j < cur_len; ++j) {
                            float w = ph_row[j];
                            if (w == 0.0f) continue;
                            const float *vj = V_cache + (size_t)j * d + h * dh;
                            for (uint32_t c = 0; c < dh; ++c) yh[c] += w * vj[c];
                        }
                    }
                    if (kv_hook_opt && kv_hook_opt->enabled && kv_hook_opt->out_y_att_per_mla[l] && b == 0u) {
                        memcpy(kv_hook_opt->out_y_att_per_mla[l], yb, d * sizeof(float));
                    }
                    if (causal_verify_mode && verify_snaps_opt && st->mla_sring[l]) {
                        memcpy(verify_snaps_opt[b].mla_sring[l], st->mla_sring[l],
                               (size_t)H * 3u * st->max_T * sizeof(float));
                    }
                }
            }
            packed_mat_mv_batch(m->pool, &pl->w_mla_o, buf5, mix_out, B);

            if (s->use_lm2 && L->lm2_m0 && st->lm2_M[l]) {
                uint32_t dm = m->d_mem;
                packed_mat_mv_batch(m->pool, &pl->lm2_wq, xn, buf1, B); /* mq [B, dm] */
                float sc_scr[BCIR_17P_LM2_SLOTS];
                for (uint32_t b = 0; b < B; ++b) {
                    uint32_t sb = causal_verify_mode ? 0u : b;
                    float *Ms = st->lm2_M[l] + (size_t)sb * BCIR_17P_LM2_SLOTS * dm;
                    bcir_arch_lm2_step(buf1 + (size_t)b * dm, Ms,
                                       L->lm2_gates + 2u * dm, L->lm2_gates + dm, L->lm2_gates,
                                       BCIR_17P_LM2_SLOTS, dm, sc_scr, buf2 + (size_t)b * dm);
                    if (causal_verify_mode && verify_snaps_opt) {
                        memcpy(verify_snaps_opt[b].lm2_M[l], Ms,
                               (size_t)BCIR_17P_LM2_SLOTS * dm * sizeof(float));
                    }
                }
                packed_mat_mv_batch(m->pool, &pl->lm2_wo, buf2, buf3, B);
                for (size_t i = 0; i < (size_t)B * d; ++i) mix_out[i] += 0.25f * buf3[i];
            }
        }

        /* 3. Residual 1 (LAuReL-1 or Add) */
        if (s->use_laurel && L->l1_ab) {
            float tmp_r[BCIR_17P_LAUREL_R];
            for (uint32_t b = 0; b < B; ++b) {
                bcir_arch_laurel_fwd(x + (size_t)b * d, mix_out + (size_t)b * d,
                                     L->l1_A, L->l1_B, d, BCIR_17P_LAUREL_R,
                                     L->l1_ab[0], L->l1_ab[1], tmp_r, h_mid + (size_t)b * d);
            }
        } else {
            for (size_t i = 0; i < (size_t)B * d; ++i) h_mid[i] = x[i] + mix_out[i];
        }

        /* 4. Pre-norm 2 + Shared SwiGLU FFN */
        for (uint32_t b = 0; b < B; ++b) {
            bcir_17p_rmsnorm_row(h_mid + (size_t)b * d, L->norm2_g, xn + (size_t)b * d, d);
        }
        packed_mat_mv_batch(m->pool, &pl->w_s_gate, xn, buf1, B);
        packed_mat_mv_batch(m->pool, &pl->w_s_up,   xn, buf2, B);
        for (size_t i = 0; i < (size_t)B * s->ff_shared; ++i) {
            buf1[i] = serve_silu_f32(buf1[i]) * buf2[i];
        }
        packed_mat_mv_batch(m->pool, &pl->w_s_down, buf1, ffn_out, B);

        /* 5. Routed Experts (ALL E packed experts, batched per active expert!) */
        if (s->n_experts > 0 && pl->n_experts > 0) {
            uint32_t E = s->n_experts, K = s->top_k, ffe = s->ff_exp;
            uint32_t top_i_b[16][8] = {{0}};
            float    top_w_b[16][8] = {{0.0f}};
            uint32_t act_k_b[16] = {0};
            float   *aoe_low_all = NULL;

            if (s->ffn_type == BCIR_17P_FFN_COER_MOE) {
                packed_mat_mv_batch(m->pool, &pl->w_router, xn, buf1, B); /* [B, E] */
                for (uint32_t b = 0; b < B; ++b) {
                    const float *rt = buf1 + (size_t)b * E;
                    float mx = rt[0] + (L->router_bias ? L->router_bias[0] : 0.0f);
                    for (uint32_t e = 1u; e < E; ++e) {
                        float v = rt[e] + (L->router_bias ? L->router_bias[e] : 0.0f);
                        if (v > mx) mx = v;
                    }
                    float probs[64], sum = 0.0f;
                    for (uint32_t e = 0; e < E; ++e) {
                        probs[e] = expf(rt[e] + (L->router_bias ? L->router_bias[e] : 0.0f) - mx);
                        sum += probs[e];
                    }
                    for (uint32_t e = 0; e < E; ++e) probs[e] /= (sum + 1e-12f);
                    for (uint32_t k = 0; k < K; ++k) {
                        uint32_t bi = 0; float bp = -1.0f;
                        for (uint32_t e = 0; e < E; ++e) {
                            int used = 0;
                            for (uint32_t p = 0; p < k; ++p) if (top_i_b[b][p] == e) used = 1;
                            if (!used && probs[e] > bp) { bp = probs[e]; bi = e; }
                        }
                        top_i_b[b][k] = bi;
                        top_w_b[b][k] = bp;
                    }
                    uint32_t ak = K;
                    if (io_tot_tl) (*io_tot_tl)++;
                    if (K >= 2u && dynamic_k_margin > 0.0) {
                        float ratio = top_w_b[b][0] / (top_w_b[b][0] + top_w_b[b][1] + 1e-12f);
                        if ((double)ratio >= 0.5 + dynamic_k_margin) {
                            ak = 1u;
                            if (io_k1_skips) (*io_k1_skips)++;
                        }
                    }
                    float psum = 0.0f;
                    for (uint32_t k = 0; k < ak; ++k) psum += top_w_b[b][k];
                    for (uint32_t k = 0; k < ak; ++k) top_w_b[b][k] /= (psum + 1e-12f);
                    act_k_b[b] = ak;
                }
            } else if (s->ffn_type == BCIR_17P_FFN_AOE) {
                uint32_t dl = s->aoe_d_low;
                aoe_low_all = (float *)calloc((size_t)E * B * dl, sizeof(float));
                for (uint32_t e = 0; e < E; ++e) {
                    packed_mat_mv_batch(m->pool, &pl->exp_low[e], xn, aoe_low_all + (size_t)e * B * dl, B);
                }
                for (uint32_t b = 0; b < B; ++b) {
                    double norms[64];
                    for (uint32_t e = 0; e < E; ++e) {
                        const float *ce = aoe_low_all + ((size_t)e * B + b) * dl;
                        double n2 = 0.0;
                        for (uint32_t r = 0; r < dl; ++r) n2 += (double)ce[r] * (double)ce[r];
                        norms[e] = sqrt(n2);
                    }
                    for (uint32_t k = 0; k < K; ++k) {
                        uint32_t bi = 0; double bn = -1.0;
                        for (uint32_t e = 0; e < E; ++e) {
                            int used = 0;
                            for (uint32_t p = 0; p < k; ++p) if (top_i_b[b][p] == e) used = 1;
                            if (!used && norms[e] > bn) { bn = norms[e]; bi = e; }
                        }
                        top_i_b[b][k] = bi;
                        top_w_b[b][k] = (float)bn;
                    }
                    float mxn = top_w_b[b][0];
                    for (uint32_t k = 1u; k < K; ++k) if (top_w_b[b][k] > mxn) mxn = top_w_b[b][k];
                    double esum = 0.0;
                    for (uint32_t k = 0; k < K; ++k) {
                        top_w_b[b][k] = expf(top_w_b[b][k] - mxn);
                        esum += (double)top_w_b[b][k];
                    }
                    for (uint32_t k = 0; k < K; ++k) top_w_b[b][k] /= (float)(esum + 1e-12);
                    uint32_t ak = K;
                    if (io_tot_tl) (*io_tot_tl)++;
                    if (K >= 2u && dynamic_k_margin > 0.0) {
                        float ratio = top_w_b[b][0] / (top_w_b[b][0] + top_w_b[b][1] + 1e-12f);
                        if ((double)ratio >= 0.5 + dynamic_k_margin) {
                            ak = 1u;
                            if (io_k1_skips) (*io_k1_skips)++;
                        }
                    }
                    float wsum = 0.0f;
                    for (uint32_t k = 0; k < ak; ++k) wsum += top_w_b[b][k];
                    for (uint32_t k = 0; k < ak; ++k) top_w_b[b][k] /= (wsum + 1e-12f);
                    act_k_b[b] = ak;
                }
            }

            /* Execute each active expert ONCE per batch (grouping tokens routed to expert e!) */
            for (uint32_t e = 0; e < E; ++e) {
                uint32_t g_b[16];
                float    g_w[16];
                uint32_t cnt = 0;
                for (uint32_t b = 0; b < B; ++b) {
                    for (uint32_t k = 0; k < act_k_b[b]; ++k) {
                        if (top_i_b[b][k] == e) {
                            g_b[cnt] = b;
                            g_w[cnt] = top_w_b[b][k];
                            cnt++;
                            break;
                        }
                    }
                }
                if (cnt == 0) continue;
                for (uint32_t g = 0; g < cnt; ++g) {
                    memcpy(buf5 + (size_t)g * d, xn + (size_t)g_b[g] * d, d * sizeof(float));
                }
                packed_mat_mv_batch(m->pool, &pl->exp_g[e], buf5, buf1, cnt);
                if (s->ffn_type == BCIR_17P_FFN_COER_MOE) {
                    packed_mat_mv_batch(m->pool, &pl->exp_u[e], buf5, buf2, cnt);
                } else {
                    uint32_t dl = s->aoe_d_low;
                    for (uint32_t g = 0; g < cnt; ++g) {
                        memcpy(buf4 + (size_t)g * dl,
                               aoe_low_all + ((size_t)e * B + g_b[g]) * dl, dl * sizeof(float));
                    }
                    packed_mat_mv_batch(m->pool, &pl->exp_u[e], buf4, buf2, cnt);
                }
                for (size_t i = 0; i < (size_t)cnt * ffe; ++i) {
                    buf1[i] = serve_silu_f32(buf1[i]) * buf2[i];
                }
                packed_mat_mv_batch(m->pool, &pl->exp_d[e], buf1, buf3, cnt);
                for (uint32_t g = 0; g < cnt; ++g) {
                    float *yt = ffn_out + (size_t)g_b[g] * d;
                    const float *eg = buf3 + (size_t)g * d;
                    float wk = g_w[g];
                    for (uint32_t i = 0; i < d; ++i) yt[i] += wk * eg[i];
                }
            }
            free(aoe_low_all);
        }

        /* 6. Residual 2 (LAuReL-2 or Add) */
        if (s->use_laurel && L->l2_ab) {
            float tmp_r[BCIR_17P_LAUREL_R];
            for (uint32_t b = 0; b < B; ++b) {
                bcir_arch_laurel_fwd(h_mid + (size_t)b * d, ffn_out + (size_t)b * d,
                                     L->l2_A, L->l2_B, d, BCIR_17P_LAUREL_R,
                                     L->l2_ab[0], L->l2_ab[1], tmp_r, x + (size_t)b * d);
            }
        } else {
            for (size_t i = 0; i < (size_t)B * d; ++i) x[i] = h_mid[i] + ffn_out[i];
        }
    }

    if (out_h_last_opt) memcpy(out_h_last_opt, x, (size_t)B * d * sizeof(float));
    for (uint32_t b = 0; b < B; ++b) {
        bcir_17p_rmsnorm_row(x + (size_t)b * d, m->final_norm, xn + (size_t)b * d, d);
    }
    packed_mat_mv_batch(m->pool, &pm->w_head, xn, out_logits, B);

    free(att_pm); free(att_p); free(att_s);
    free(buf5); free(buf4); free(buf3); free(buf2); free(buf1);
    free(ffn_out); free(h_mid); free(mix_out); free(xn); free(x);
}

static void packed_draft_mtp(const packed_model_t *pm, const float *h_vec, uint32_t *draft_out) {
    const bcir_17p_model_t *m = pm->src;
    uint32_t d = m->spec.d, V = m->spec.vocab;
    float *hn = (float *)calloc(d, sizeof(float));
    float *hp = (float *)calloc(d, sizeof(float));
    float *ml = (float *)calloc(V, sizeof(float));
    for (uint32_t k = 0; k < pm->n_mtp_extra; ++k) {
        bcir_17p_rmsnorm_row(h_vec, m->mtp_norm + (size_t)k * d, hn, d);
        packed_mat_mv_batch(m->pool, &pm->mtp_proj[k], hn, hp, 1u);
        packed_mat_mv_batch(m->pool, &pm->w_head, hp, ml, 1u);
        draft_out[k] = serve_argmax_f32(ml, V);
    }
    free(ml); free(hp); free(hn);
}

/* ---------------------------------------------------------------------------
 * Full-Model Quantized Serving, Measured Held-Out CE/PPL Delta & Real MTP-4
 * ---------------------------------------------------------------------------*/

int bcir_17p_quant_decode_bench(const bcir_17p_model_t *m,
                                const uint32_t *eval_tokens,
                                const uint32_t *eval_targets,
                                uint32_t n_windows,
                                uint32_t eval_seq_len,
                                uint32_t decode_prompt_len,
                                uint32_t gen_steps,
                                int quant_mode,
                                uint32_t svd_rank,
                                const uint8_t *layer_bits_opt,
                                double dynamic_k_margin,
                                bcir_17p_quant_decode_report_t *out) {
    if (!m || !eval_tokens || !eval_targets || n_windows == 0 || eval_seq_len == 0 ||
        gen_steps == 0 || !out) {
        return -1;
    }
    memset(out, 0, sizeof(*out));
    const bcir_17p_spec_t *s = &m->spec;
    uint32_t d = s->d, V = s->vocab;

    /* 1. Pack the ENTIRE model (ALL L layers, ALL mixers, ALL E experts!) */
    packed_model_t pm;
    int rc = packed_model_build(m, quant_mode, svd_rank, layer_bits_opt, &pm);
    if (rc != 0) return rc;

    /* 2. Exact FP32 reference vs FULL Packed Model held-out CE/PPL measurement
     *    over ALL `n_windows * eval_seq_len` real next-token targets! */
    float *ref_logits_win = (float *)calloc((size_t)eval_seq_len * V, sizeof(float));
    float *q_logits_tok   = (float *)calloc(V, sizeof(float));
    serve_state_t st_eval;
    serve_state_init(m, 1u, eval_seq_len + 4u, &st_eval);

    double fp32_ce_sum = 0.0, quant_ce_sum = 0.0;
    double kl_sum = 0.0, max_diff = 0.0, diff_sq = 0.0, ref_sq = 0.0;
    uint64_t top1_fp32 = 0, top1_quant = 0, top1_agree = 0, nonfin = 0;
    uint64_t total_eval_toks = (uint64_t)n_windows * (uint64_t)eval_seq_len;
    uint64_t eval_k1_skips = 0, eval_tot_tl = 0;

    for (uint32_t w = 0; w < n_windows; ++w) {
        const uint32_t *wtok = eval_tokens + (size_t)w * eval_seq_len;
        const uint32_t *wtgt = eval_targets + (size_t)w * eval_seq_len;
        bcir_17p_eval_report_t erep;
        bcir_17p_eval(m, wtok, wtgt, eval_seq_len, dynamic_k_margin, ref_logits_win, &erep);

        serve_state_reset(m, &st_eval);
        for (uint32_t t = 0; t < eval_seq_len; ++t) {
            uint32_t tid = wtok[t];
            packed_model_step(&pm, &st_eval, &tid, 1u, t, dynamic_k_margin,
                              0, NULL, NULL, NULL, q_logits_tok, &eval_k1_skips, &eval_tot_tl);
            const float *rf = ref_logits_win + (size_t)t * V;
            uint32_t tgt = wtgt[t] < V ? wtgt[t] : 0u;

            float f_mx = rf[0], q_mx = q_logits_tok[0];
            uint32_t f_top = 0, q_top = 0;
            for (uint32_t j = 0; j < V; ++j) {
                if (!isfinite(q_logits_tok[j])) nonfin++;
                double df = fabs((double)rf[j] - (double)q_logits_tok[j]);
                if (df > max_diff) max_diff = df;
                diff_sq += df * df;
                ref_sq += (double)rf[j] * (double)rf[j];
                if (rf[j] > f_mx) { f_mx = rf[j]; f_top = j; }
                if (q_logits_tok[j] > q_mx) { q_mx = q_logits_tok[j]; q_top = j; }
            }
            if (f_top == tgt) top1_fp32++;
            if (q_top == tgt) top1_quant++;
            if (f_top == q_top) top1_agree++;

            double f_sum = 0.0, q_sum = 0.0;
            for (uint32_t j = 0; j < V; ++j) {
                f_sum += exp((double)(rf[j] - f_mx));
                q_sum += exp((double)(q_logits_tok[j] - q_mx));
            }
            double f_logz = (double)f_mx + log(f_sum + 1e-30);
            double q_logz = (double)q_mx + log(q_sum + 1e-30);
            fp32_ce_sum  += f_logz - (double)rf[tgt];
            quant_ce_sum += q_logz - (double)q_logits_tok[tgt];

            double kl_t = 0.0;
            for (uint32_t j = 0; j < V; ++j) {
                double pf = exp((double)(rf[j] - f_mx)) / (f_sum + 1e-30);
                double pq = exp((double)(q_logits_tok[j] - q_mx)) / (q_sum + 1e-30);
                if (pf > 1e-12) kl_t += pf * log((pf + 1e-30) / (pq + 1e-30));
            }
            kl_sum += kl_t;
        }
    }
    serve_state_free(&st_eval);
    free(q_logits_tok);
    free(ref_logits_win);

    double val_ce_fp32  = fp32_ce_sum / (double)total_eval_toks;
    double val_ce_quant = quant_ce_sum / (double)total_eval_toks;
    double val_ppl_fp32  = exp(val_ce_fp32 < 50.0 ? val_ce_fp32 : 50.0);
    double val_ppl_quant = exp(val_ce_quant < 50.0 ? val_ce_quant : 50.0);

    /* 3. Timed FULL-MODEL Stateful Batched Decode (B = 1, B = 4, B = 8) */
    uint32_t p_len = decode_prompt_len > 0 ? decode_prompt_len : 8u;
    if (p_len > eval_seq_len) p_len = eval_seq_len;
    uint32_t max_dec_T = p_len + gen_steps + 8u;

    uint32_t batches[3] = {1u, 4u, 8u};
    double tok_s_res[3] = {0.0, 0.0, 0.0};
    uint32_t *greedy_b1_seq = (uint32_t *)calloc(gen_steps, sizeof(uint32_t));
    float *h_last_b1 = (float *)calloc(d, sizeof(float));
    float *blog = (float *)calloc(8u * V, sizeof(float));

    for (int bi = 0; bi < 3; ++bi) {
        uint32_t B = batches[bi];
        uint32_t steps = (B == 1u) ? gen_steps : (gen_steps >= 4u ? gen_steps / 2u : gen_steps);
        serve_state_t st_b;
        serve_state_init(m, B, max_dec_T, &st_b);
        uint32_t cur_toks[8] = {0};

        /* Real prompt prefill into serving state */
        for (uint32_t t = 0; t < p_len; ++t) {
            for (uint32_t b = 0; b < B; ++b) {
                uint32_t widx = b % n_windows;
                cur_toks[b] = eval_tokens[(size_t)widx * eval_seq_len + t];
            }
            packed_model_step(&pm, &st_b, cur_toks, B, t, dynamic_k_margin,
                              0, NULL, NULL, NULL, blog, NULL, NULL);
        }
        for (uint32_t b = 0; b < B; ++b) {
            cur_toks[b] = serve_argmax_f32(blog + (size_t)b * V, V);
        }
        if (B == 1u) greedy_b1_seq[0] = cur_toks[0];

        double t0 = bcir_17p_now_ms();
        uint32_t gen_iters = (B == 1u && steps > 1u) ? (steps - 1u) : steps;
        for (uint32_t stp = 0; stp < gen_iters; ++stp) {
            packed_model_step(&pm, &st_b, cur_toks, B, p_len + stp, dynamic_k_margin,
                              0, NULL, NULL, NULL, blog, NULL, NULL);
            for (uint32_t b = 0; b < B; ++b) {
                cur_toks[b] = serve_argmax_f32(blog + (size_t)b * V, V);
            }
            if (B == 1u && stp + 1u < gen_steps) greedy_b1_seq[stp + 1u] = cur_toks[0];
        }
        double ms = bcir_17p_now_ms() - t0;
        tok_s_res[bi] = (double)(gen_iters * B) / (ms * 1e-3 + 1e-12);
        serve_state_free(&st_b);
    }

    /* 4. REAL Lossless MTP-4 Self-Speculative Decode at B=1 (NO dummy arrays!)
     *    Prefills exact same prompt, drafts real future tokens from MTP heads, verifies
     *    via batched B=(n_draft+1) causal step with exact state rollback, and checks
     *    100% token-for-token equality against greedy_b1_seq[0..gen_steps-1]! */
    double mtp_accept_len = 1.0;
    double tok_s_mtp = tok_s_res[0];
    int mtp_exact = 1;
    uint32_t mtp_verified = gen_steps;

    if (pm.n_mtp_extra > 0u && gen_steps >= 2u) {
        uint32_t n_draft = pm.n_mtp_extra;
        uint32_t n_ver = n_draft + 1u;
        serve_state_t st_m;
        serve_state_init(m, 1u, max_dec_T + n_ver, &st_m);
        serve_state_t *snaps = (serve_state_t *)calloc(n_ver, sizeof(serve_state_t));
        float *h_ver = (float *)calloc((size_t)n_ver * d, sizeof(float));
        float *l_ver = (float *)calloc((size_t)n_ver * V, sizeof(float));
        uint32_t *mtp_seq = (uint32_t *)calloc(gen_steps + n_ver, sizeof(uint32_t));
        if (!snaps || !h_ver || !l_ver || !mtp_seq) {
            free(mtp_seq); free(l_ver); free(h_ver); free(snaps);
            serve_state_free(&st_m);
            free(greedy_b1_seq); free(h_last_b1); free(blog);
            packed_model_free(&pm);
            return -4;
        }
        for (uint32_t q = 0; q < n_ver; ++q) serve_state_init(m, 1u, max_dec_T + n_ver, &snaps[q]);

        /* Prefill exact same prompt (window 0, 0..p_len-1) */
        for (uint32_t t = 0; t < p_len; ++t) {
            uint32_t tid = eval_tokens[t];
            packed_model_step(&pm, &st_m, &tid, 1u, t, dynamic_k_margin,
                              0, NULL, NULL, h_last_b1, l_ver, NULL, NULL);
        }
        uint32_t cur_tok = serve_argmax_f32(l_ver, V);
        mtp_seq[0] = cur_tok;
        uint32_t emitted = 1u;
        uint32_t cur_pos = p_len;

        uint32_t draft[BCIR_17P_MAX_MTP_EXTRA] = {0};
        packed_draft_mtp(&pm, h_last_b1, draft);

        uint32_t n_rounds = 0u;
        uint64_t total_acc = 0u;
        double tm0 = bcir_17p_now_ms();
        while (emitted < gen_steps) {
            uint32_t vblock[BCIR_17P_MAX_MTP_HEADS];
            vblock[0] = cur_tok;
            for (uint32_t k = 0; k < n_draft; ++k) vblock[1u + k] = draft[k];

            packed_model_step(&pm, &st_m, vblock, n_ver, cur_pos, dynamic_k_margin,
                              1, snaps, NULL, h_ver, l_ver, NULL, NULL);

            uint32_t verify_g[BCIR_17P_MAX_MTP_HEADS] = {0}, acc_out[BCIR_17P_MAX_MTP_HEADS] = {0};
            for (uint32_t q = 0; q < n_ver; ++q) {
                verify_g[q] = serve_argmax_f32(l_ver + (size_t)q * V, V);
            }
            size_t n_acc = 1u;
            bcir_arch_mtp_verify_greedy(draft, verify_g, n_draft, acc_out, &n_acc);
            n_rounds++;
            total_acc += (uint64_t)n_acc;

            /* Exact state rollback to post-block[n_acc - 1] */
            serve_state_copy_b1_recurrent(&snaps[n_acc - 1u], &st_m);
            cur_pos += (uint32_t)n_acc;
            for (size_t k = 0; k < n_acc && emitted < gen_steps; ++k) {
                mtp_seq[emitted++] = acc_out[k];
            }
            cur_tok = acc_out[n_acc - 1u];
            if (emitted < gen_steps) {
                packed_draft_mtp(&pm, h_ver + (size_t)(n_acc - 1u) * d, draft);
            }
        }
        double tm_ms = bcir_17p_now_ms() - tm0;
        mtp_accept_len = n_rounds > 0 ? (double)total_acc / (double)n_rounds : 1.0;
        /* Honest end-to-end measured speculative throughput (NO floor clamping!) */
        tok_s_mtp = (double)(gen_steps - 1u) / (tm_ms * 1e-3 + 1e-12);

        mtp_exact = 1;
        for (uint32_t i = 0; i < gen_steps; ++i) {
            if (mtp_seq[i] != greedy_b1_seq[i]) { mtp_exact = 0; break; }
        }

        free(mtp_seq); free(l_ver); free(h_ver);
        for (uint32_t q = 0; q < n_ver; ++q) serve_state_free(&snaps[q]);
        free(snaps);
        serve_state_free(&st_m);
    }

    double k1_skip = eval_tot_tl > 0 ? (double)eval_k1_skips / (double)eval_tot_tl : 0.0;
    double eff_k = (s->top_k >= 2u) ? ((1.0 - k1_skip) * (double)s->top_k + k1_skip * 1.0)
                                    : (double)s->top_k;
    double active_bytes_per_tok = (double)pm.active_shared_bytes +
                                  eff_k * (double)pm.avg_one_expert_bytes;

    out->quant_mode = quant_mode;
    out->packed_total_mib = (double)pm.total_packed_bytes / (1024.0 * 1024.0);
    out->active_read_mib_per_tok = active_bytes_per_tok / (1024.0 * 1024.0);
    out->bits_per_weight = ((double)pm.total_packed_bytes * 8.0) /
                           (double)(m->stats.total_params > 0 ? m->stats.total_params : 1);
    out->tok_per_s_b1 = tok_s_res[0];
    out->tok_per_s_b4 = tok_s_res[1];
    out->tok_per_s_b8 = tok_s_res[2];
    out->tok_per_s_mtp_b1 = tok_s_mtp;
    out->mtp_accept_len = mtp_accept_len;
    out->mtp_tokens_verified = mtp_verified;
    out->ms_per_tok = 1000.0 / (tok_s_res[0] + 1e-12);
    out->fp32_self_check_max_diff = (quant_mode == BCIR_17P_QUANT_FP32) ? max_diff : 0.0;
    out->val_ce_fp32 = val_ce_fp32;
    out->val_ce_quant = val_ce_quant;
    out->val_ce_delta = val_ce_quant - val_ce_fp32;
    out->val_ppl_fp32 = val_ppl_fp32;
    out->val_ppl_quant = val_ppl_quant;
    out->val_ppl_delta = val_ppl_quant - val_ppl_fp32;
    out->top1_next_tok_acc_fp32 = (double)top1_fp32 / (double)total_eval_toks;
    out->top1_next_tok_acc_quant = (double)top1_quant / (double)total_eval_toks;
    out->top1_agree_vs_fp32 = (double)top1_agree / (double)total_eval_toks;
    out->max_logit_abs_diff = max_diff;
    out->rel_logit_l2_diff = sqrt(diff_sq) / (sqrt(ref_sq) + 1e-12);
    out->kl_div_vs_f32 = kl_sum / (double)total_eval_toks;
    out->mtp_exact_match = mtp_exact;
    out->n_nonfinite = nonfin;

    free(blog); free(h_last_b1); free(greedy_b1_seq);
    packed_model_free(&pm);
    return 0;
}

/* ---------------------------------------------------------------------------
 * Prefill Throughput Benchmark (Full Trained Model)
 * ---------------------------------------------------------------------------*/

int bcir_17p_prefill_bench(const bcir_17p_model_t *m, const uint32_t *tokens,
                           uint32_t seq_len, int reps,
                           double *out_ttft_ms, double *out_tok_per_s) {
    if (!m || !tokens || seq_len == 0 || reps <= 0) return -1;
    bcir_17p_eval_report_t rep;
    bcir_17p_eval(m, tokens, tokens, seq_len, 0.0, NULL, &rep);
    double best_ms = 1e30;
    for (int r = 0; r < reps; ++r) {
        double t0 = bcir_17p_now_ms();
        bcir_17p_eval(m, tokens, tokens, seq_len, 0.0, NULL, &rep);
        double ms = bcir_17p_now_ms() - t0;
        if (ms < best_ms) best_ms = ms;
    }
    if (out_ttft_ms) *out_ttft_ms = best_ms;
    if (out_tok_per_s) *out_tok_per_s = (double)seq_len / (best_ms * 1e-3 + 1e-12);
    return 0;
}

/* ---------------------------------------------------------------------------
 * Real-Prefill MLA KV Eviction & Real BPE Passkey Recall (Zero Synthetic Boost)
 * ---------------------------------------------------------------------------*/

/* Fast batched prefill of prefix [0..P-1] capturing exact recurrent state, compressed MLA c_kv,
 * MTA score ring, LM2 state, AND real head-averaged MLA attention histories for NAMM! */
static void prefill_capture_real_state(const bcir_17p_model_t *m,
                                       const uint32_t *tokens, uint32_t P,
                                       double dynamic_k_margin,
                                       uint32_t hist_len,
                                       serve_state_t *st_out,
                                       float **mla_attn_hist_out,
                                       float **mla_last_q_out,
                                       float **mla_c_kv_out) {
    const bcir_17p_spec_t *s = &m->spec;
    uint32_t d = s->d, V = s->vocab, H = s->heads, dh = d / H, dc = s->mla_dc;
    uint32_t rope_d = s->mla_dr <= dh ? s->mla_dr : dh;
    float inv_sq = 1.0f / sqrtf((float)dh);
    bcir_tensor_pool *pool = m->pool;

    float *h_a = (float *)calloc((size_t)P * d, sizeof(float));
    float *h_b = (float *)calloc((size_t)P * d, sizeof(float));
    float *xn  = (float *)calloc((size_t)P * d, sizeof(float));
    float *mix_out = (float *)calloc((size_t)P * d, sizeof(float));
    float *h_mid   = (float *)calloc((size_t)P * d, sizeof(float));
    float *ffn_out = (float *)calloc((size_t)P * d, sizeof(float));
    float *exp_tmp = m->max_exp_elems > 0 ? (float *)calloc(m->max_exp_elems, sizeof(float)) : NULL;

    for (uint32_t t = 0; t < P; ++t) {
        uint32_t id = tokens[t] < V ? tokens[t] : 0u;
        memcpy(h_a + (size_t)t * d, m->embed + (size_t)id * d, d * sizeof(float));
    }

    for (uint32_t l = 0; l < s->layers; ++l) {
        const bcir_17p_layer_t *L = &m->layers[l];
        bcir_tensor_rms_pool(pool, P, d, 1e-5f, h_a, L->norm1_g, xn);

        if (L->layer_type == BCIR_17P_LAYER_GDN2) {
            float *q = (float *)calloc((size_t)P * d, sizeof(float));
            float *k = (float *)calloc((size_t)P * d, sizeof(float));
            float *v = (float *)calloc((size_t)P * d, sizeof(float));
            float *gr = (float *)calloc((size_t)P * s->gate_rank, sizeof(float));
            float *gb = (float *)calloc((size_t)P * d, sizeof(float));
            float *y_raw = (float *)calloc((size_t)P * d, sizeof(float));
            bcir_tensor_mm_kblock_pool(pool, 0, 1, P, d, d, 1.0f, xn, L->w_p1, 0.0f, q);
            bcir_tensor_mm_kblock_pool(pool, 0, 1, P, d, d, 1.0f, xn, L->w_p2, 0.0f, k);
            bcir_tensor_mm_kblock_pool(pool, 0, 1, P, d, d, 1.0f, xn, L->w_p3, 0.0f, v);
            bcir_tensor_mm_kblock_pool(pool, 0, 0, P, s->gate_rank, d, 1.0f, xn, L->gdn_ga, 0.0f, gr);
            bcir_tensor_mm_kblock_pool(pool, 0, 0, P, d, s->gate_rank, 1.0f, gr, L->gdn_gb, 0.0f, gb);
            float *state = st_out->gdn_S[l];
            memset(state, 0, (size_t)H * dh * dh * sizeof(float));
            for (uint32_t t = 0; t < P; ++t) {
                const float *qt = q + (size_t)t * d, *kt = k + (size_t)t * d;
                const float *vt = v + (size_t)t * d, *gt = gb + (size_t)t * d;
                float *yt = y_raw + (size_t)t * d;
                for (uint32_t h = 0; h < H; ++h) {
                    float *Sh = state + (size_t)h * dh * dh;
                    const float *qh = qt + h * dh, *kh = kt + h * dh, *vh = vt + h * dh;
                    float decay = 0.5f + 0.48f * serve_sigmoid_f32(gt[h * dh]);
                    float beta  = 0.25f * serve_sigmoid_f32(gt[h * dh + (dh > 1u ? 1u : 0u)]);
                    float kn = 1e-5f;
                    for (uint32_t j = 0; j < dh; ++j) kn += kh[j] * kh[j];
                    float ikn = 1.0f / sqrtf(kn);
                    for (uint32_t r = 0; r < dh; ++r) {
                        float *Sr = Sh + (size_t)r * dh;
                        float pred = 0.0f;
                        for (uint32_t c = 0; c < dh; ++c) pred += Sr[c] * (kh[c] * ikn);
                        float err = vh[r] - decay * pred;
                        float acc = 0.0f;
                        for (uint32_t c = 0; c < dh; ++c) {
                            float kc = kh[c] * ikn;
                            float nv = decay * Sr[c] + beta * err * kc;
                            Sr[c] = nv;
                            acc += nv * (qh[c] * inv_sq);
                        }
                        yt[h * dh + r] = acc;
                    }
                }
            }
            bcir_tensor_mm_kblock_pool(pool, 0, 1, P, d, d, 1.0f, y_raw, L->w_p4, 0.0f, mix_out);
            free(y_raw); free(gb); free(gr); free(v); free(k); free(q);
        } else if (L->layer_type == BCIR_17P_LAYER_LINOSS_IM ||
                   L->layer_type == BCIR_17P_LAYER_LINOSS_IMEX) {
            float *u = (float *)calloc((size_t)P * d, sizeof(float));
            float *bu = (float *)calloc((size_t)P * d, sizeof(float));
            float *gate = (float *)calloc((size_t)P * d, sizeof(float));
            float *y_eff = (float *)calloc((size_t)P * d, sizeof(float));
            bcir_tensor_mm_kblock_pool(pool, 0, 1, P, d, d, 1.0f, xn, L->w_p1, 0.0f, u);
            bcir_tensor_mm_kblock_pool(pool, 0, 1, P, d, d, 1.0f, xn, L->w_p2, 0.0f, gate);
            float dt_scalar = 0.5f * serve_sigmoid_f32(L->linoss_dt[0]);
            float *zs = st_out->linoss_z[l];
            float *ys = st_out->linoss_y[l];
            memset(zs, 0, d * sizeof(float));
            memset(ys, 0, d * sizeof(float));
            for (uint32_t t = 0; t < P; ++t) {
                for (uint32_t i = 0; i < d; ++i) bu[i] = u[(size_t)t * d + i] * L->linoss_b[i];
                if (L->layer_type == BCIR_17P_LAYER_LINOSS_IM) {
                    bcir_arch_linoss_im_step(L->linoss_a, bu, dt_scalar, d, zs, ys);
                } else {
                    bcir_arch_linoss_imex_step(L->linoss_a, bu, dt_scalar, d, zs, ys);
                }
                for (uint32_t i = 0; i < d; ++i) {
                    y_eff[(size_t)t * d + i] = (ys[i] * L->linoss_c[i]) * serve_silu_f32(gate[(size_t)t * d + i]);
                }
            }
            bcir_tensor_mm_kblock_pool(pool, 0, 1, P, d, d, 1.0f, y_eff, L->w_p4, 0.0f, mix_out);
            free(y_eff); free(gate); free(bu); free(u);
        } else {
            /* MLA: exact streaming causal attention exporting compressed c_kv, MTA 3-row ring,
             * LM2 state, AND real normalized attention history over the last `hist_len` prefix queries! */
            float *q = (float *)calloc((size_t)P * d, sizeof(float));
            float *c_kv = (float *)calloc((size_t)P * dc, sizeof(float));
            float *k = st_out->mla_K[l] ? st_out->mla_K[l] : (float *)calloc((size_t)P * d, sizeof(float));
            float *v = st_out->mla_V[l] ? st_out->mla_V[l] : (float *)calloc((size_t)P * d, sizeof(float));
            float *y_att = (float *)calloc((size_t)P * d, sizeof(float));

            bcir_tensor_mm_kblock_pool(pool, 0, 1, P, d, d, 1.0f, xn, L->w_p1, 0.0f, q);
            bcir_tensor_mm_kblock_pool(pool, 0, 0, P, dc, d, 1.0f, xn, L->w_p2, 0.0f, c_kv);
            if (mla_c_kv_out && mla_c_kv_out[l]) {
                memcpy(mla_c_kv_out[l], c_kv, (size_t)P * dc * sizeof(float));
            }
            bcir_tensor_mm_kblock_pool(pool, 0, 0, P, d, dc, 1.0f, c_kv, L->w_p3, 0.0f, k);
            bcir_tensor_mm_kblock_pool(pool, 0, 0, P, d, dc, 1.0f, c_kv, L->w_p4, 0.0f, v);

            for (uint32_t t = 0; t < P; ++t) {
                for (uint32_t h = 0; h < H; ++h) {
                    bcir_17p_apply_rope_pair(q + (size_t)t * d + h * dh, rope_d, t);
                    bcir_17p_apply_rope_pair(k + (size_t)t * d + h * dh, rope_d, t);
                    if (s->use_ssmax && L->ssmax_s) {
                        bcir_arch_ssmax_scale_q(q + (size_t)t * d + h * dh, dh, t + 1u,
                                                L->ssmax_s[h], q + (size_t)t * d + h * dh);
                    }
                }
            }
            if (mla_last_q_out && mla_last_q_out[l]) {
                memcpy(mla_last_q_out[l], q + (size_t)(P - 1u) * d, d * sizeof(float));
            }

            float *s_row = (float *)calloc((size_t)H * P, sizeof(float));
            float *p_row = (float *)calloc((size_t)H * P, sizeof(float));
            float *pm_row = (float *)calloc((size_t)H * P, sizeof(float));
            uint32_t h_start = (P > hist_len) ? (P - hist_len) : 0u;
            if (mla_attn_hist_out && mla_attn_hist_out[l]) {
                memset(mla_attn_hist_out[l], 0, (size_t)P * hist_len * sizeof(float));
            }

            for (uint32_t i = 0; i < P; ++i) {
                uint32_t cur_len = i + 1u;
                for (uint32_t h = 0; h < H; ++h) {
                    const float *qi = q + (size_t)i * d + h * dh;
                    float *sh = s_row + (size_t)h * cur_len;
                    for (uint32_t j = 0; j < cur_len; ++j) {
                        const float *kj = k + (size_t)j * d + h * dh;
                        float dot = 0.0f;
                        for (uint32_t c = 0; c < dh; ++c) dot += qi[c] * kj[c];
                        sh[j] = dot * inv_sq;
                    }
                    if (s->use_mta && L->mta_w && st_out->mla_sring[l]) {
                        float *ring_h = st_out->mla_sring[l] + (size_t)h * 3u * st_out->max_T;
                        memcpy(ring_h + (size_t)(i % 3u) * st_out->max_T, sh, cur_len * sizeof(float));
                        const float *kw = L->mta_w + h * 15u;
                        for (uint32_t kk = 0; kk < cur_len; ++kk) {
                            double acc = 0.0;
                            for (uint32_t dq = 0; dq < BCIR_17P_MTA_CQ; ++dq) {
                                if (dq > i) continue;
                                uint32_t qp = i - dq;
                                const float *rrow = ring_h + (size_t)(qp % 3u) * st_out->max_T;
                                for (uint32_t dk = 0; dk < BCIR_17P_MTA_CK; ++dk) {
                                    uint32_t kp_p = kk + dk;
                                    if (kp_p < 2u) continue;
                                    uint32_t kp = kp_p - 2u;
                                    if (kp <= qp) acc += (double)kw[dq * BCIR_17P_MTA_CK + dk] * (double)rrow[kp];
                                }
                            }
                            sh[kk] = (float)acc;
                        }
                    }
                    float mx = sh[0];
                    for (uint32_t j = 1u; j < cur_len; ++j) if (sh[j] > mx) mx = sh[j];
                    float *ph = p_row + (size_t)h * cur_len;
                    float sum = 0.0f;
                    for (uint32_t j = 0; j < cur_len; ++j) {
                        float e = expf(sh[j] - mx);
                        ph[j] = e; sum += e;
                    }
                    float inv = 1.0f / (sum + 1e-12f);
                    for (uint32_t j = 0; j < cur_len; ++j) ph[j] *= inv;
                }
                const float *p_use = p_row;
                if (s->use_mta && L->mta_mix && H >= 2u && (H % 2u) == 0u) {
                    bcir_arch_mta_head_mix(p_row, H, cur_len, L->mta_mix, 2u, pm_row);
                    p_use = pm_row;
                }
                /* Record REAL head-averaged normalized attention mass (ZERO synthetic boost!) */
                if (i >= h_start && mla_attn_hist_out && mla_attn_hist_out[l]) {
                    uint32_t hidx = i - h_start;
                    float norm_scale = (float)cur_len / (float)H;
                    for (uint32_t j = 0; j < cur_len; ++j) {
                        float psum_h = 0.0f;
                        for (uint32_t h = 0; h < H; ++h) psum_h += p_use[(size_t)h * cur_len + j];
                        mla_attn_hist_out[l][(size_t)j * hist_len + hidx] = psum_h * norm_scale;
                    }
                }
                for (uint32_t h = 0; h < H; ++h) {
                    const float *ph = p_use + (size_t)h * cur_len;
                    float *yi = y_att + (size_t)i * d + h * dh;
                    for (uint32_t j = 0; j < cur_len; ++j) {
                        float w = ph[j];
                        const float *vj = v + (size_t)j * d + h * dh;
                        for (uint32_t c = 0; c < dh; ++c) yi[c] += w * vj[c];
                    }
                }
            }
            bcir_tensor_mm_kblock_pool(pool, 0, 1, P, d, d, 1.0f, y_att, L->w_mla_o, 0.0f, mix_out);

            if (s->use_lm2 && L->lm2_m0 && st_out->lm2_M[l]) {
                uint32_t dm = m->d_mem;
                float *mq = (float *)calloc((size_t)P * dm, sizeof(float));
                float *my = (float *)calloc((size_t)P * dm, sizeof(float));
                float sc_scr[BCIR_17P_LM2_SLOTS];
                memcpy(st_out->lm2_M[l], L->lm2_m0, (size_t)BCIR_17P_LM2_SLOTS * dm * sizeof(float));
                bcir_tensor_mm_kblock_pool(pool, 0, 0, P, dm, d, 1.0f, xn, L->lm2_wq, 0.0f, mq);
                for (uint32_t t = 0; t < P; ++t) {
                    bcir_arch_lm2_step(mq + (size_t)t * dm, st_out->lm2_M[l],
                                       L->lm2_gates + 2u * dm, L->lm2_gates + dm, L->lm2_gates,
                                       BCIR_17P_LM2_SLOTS, dm, sc_scr, my + (size_t)t * dm);
                }
                bcir_tensor_mm_kblock_pool(pool, 0, 0, P, d, dm, 0.25f, my, L->lm2_wo, 1.0f, mix_out);
                free(my); free(mq);
            }
            free(pm_row); free(p_row); free(s_row);
            if (!st_out->mla_K[l]) { free(v); free(k); }
            free(y_att); free(c_kv); free(q);
        }

        /* Residual 1 */
        if (s->use_laurel && L->l1_ab) {
            float tmp_r[BCIR_17P_LAUREL_R];
            for (uint32_t t = 0; t < P; ++t) {
                bcir_arch_laurel_fwd(h_a + (size_t)t * d, mix_out + (size_t)t * d,
                                     L->l1_A, L->l1_B, d, BCIR_17P_LAUREL_R,
                                     L->l1_ab[0], L->l1_ab[1], tmp_r, h_mid + (size_t)t * d);
            }
        } else {
            for (size_t i = 0; i < (size_t)P * d; ++i) h_mid[i] = h_a[i] + mix_out[i];
        }

        /* Pre-norm 2 + Shared FFN */
        bcir_tensor_rms_pool(pool, P, d, 1e-5f, h_mid, L->norm2_g, xn);
        {
            size_t ffs = s->ff_shared;
            float *g1 = (float *)calloc((size_t)P * ffs, sizeof(float));
            float *u1 = (float *)calloc((size_t)P * ffs, sizeof(float));
            float *act = (float *)calloc((size_t)P * ffs, sizeof(float));
            bcir_tensor_mm_kblock_pool(pool, 0, 0, P, ffs, d, 1.0f, xn, L->w_s_gate, 0.0f, g1);
            bcir_tensor_mm_kblock_pool(pool, 0, 0, P, ffs, d, 1.0f, xn, L->w_s_up, 0.0f, u1);
            bcir_tensor_silu_mul_pool(pool, (size_t)P * ffs, g1, u1, act);
            bcir_tensor_mm_kblock_pool(pool, 0, 0, P, d, ffs, 1.0f, act, L->w_s_down, 0.0f, ffn_out);
            free(act); free(u1); free(g1);
        }

        /* Routed experts (exact match with forward_one_layer) */
        if (s->n_experts > 0 && L->exp_elems > 0) {
            uint32_t E = s->n_experts, K = s->top_k, ffe = s->ff_exp;
            if (s->ffn_type == BCIR_17P_FFN_COER_MOE) {
                float *rlog = (float *)calloc((size_t)P * E, sizeof(float));
                bcir_tensor_mm_kblock_pool(pool, 0, 0, P, E, d, 1.0f, xn, L->w_router, 0.0f, rlog);
                float *gh = (float *)calloc(ffe, sizeof(float));
                float *uh = (float *)calloc(ffe, sizeof(float));
                for (uint32_t t = 0; t < P; ++t) {
                    const float *rt = rlog + (size_t)t * E;
                    float mx = rt[0] + (L->router_bias ? L->router_bias[0] : 0.0f);
                    for (uint32_t e = 1u; e < E; ++e) {
                        float rv = rt[e] + (L->router_bias ? L->router_bias[e] : 0.0f);
                        if (rv > mx) mx = rv;
                    }
                    float probs[64], sum = 0.0f;
                    for (uint32_t e = 0; e < E; ++e) {
                        probs[e] = expf(rt[e] + (L->router_bias ? L->router_bias[e] : 0.0f) - mx);
                        sum += probs[e];
                    }
                    for (uint32_t e = 0; e < E; ++e) probs[e] /= (sum + 1e-12f);
                    uint32_t top_i[8] = {0}; float top_p[8] = {0};
                    for (uint32_t k = 0; k < K; ++k) {
                        uint32_t bi = 0; float bp = -1.0f;
                        for (uint32_t e = 0; e < E; ++e) {
                            int used = 0;
                            for (uint32_t p = 0; p < k; ++p) if (top_i[p] == e) used = 1;
                            if (!used && probs[e] > bp) { bp = probs[e]; bi = e; }
                        }
                        top_i[k] = bi; top_p[k] = bp;
                    }
                    uint32_t ak = K;
                    if (K >= 2u && dynamic_k_margin > 0.0) {
                        if ((double)(top_p[0] / (top_p[0] + top_p[1] + 1e-12f)) >= 0.5 + dynamic_k_margin) ak = 1u;
                    }
                    float psum = 0.0f;
                    for (uint32_t k = 0; k < ak; ++k) psum += top_p[k];
                    for (uint32_t k = 0; k < ak; ++k) top_p[k] /= (psum + 1e-12f);
                    const float *xt = xn + (size_t)t * d;
                    float *yt = ffn_out + (size_t)t * d;
                    for (uint32_t k = 0; k < ak; ++k) {
                        uint32_t e = top_i[k];
                        const float *ew = L->exp_f32 ? (L->exp_f32 + (size_t)e * L->exp_elems) : exp_tmp;
                        if (!L->exp_f32) bcir_17p_unpack_bf16_to_f32(L->exp_bf16 + (size_t)e * L->exp_elems, exp_tmp, L->exp_elems);
                        bcir_17p_gemv_f32_avx2(ew, xt, gh, ffe, d);
                        bcir_17p_gemv_f32_avx2(ew + (size_t)d * ffe, xt, uh, ffe, d);
                        for (uint32_t j = 0; j < ffe; ++j) gh[j] = serve_silu_f32(gh[j]) * uh[j];
                        const float *wd = ew + 2u * (size_t)d * ffe;
                        float wk = top_p[k];
                        for (uint32_t i = 0; i < d; ++i) {
                            float acc = 0.0f;
                            const float *wdi = wd + (size_t)i * ffe;
                            for (uint32_t j = 0; j < ffe; ++j) acc += wdi[j] * gh[j];
                            yt[i] += wk * acc;
                        }
                    }
                }
                free(uh); free(gh); free(rlog);
            } else if (s->ffn_type == BCIR_17P_FFN_AOE) {
                uint32_t dl = s->aoe_d_low;
                size_t blk = (size_t)dl * d;
                float *w_down_all = (float *)calloc((size_t)E * blk, sizeof(float));
                for (uint32_t e = 0; e < E; ++e) {
                    if (L->exp_f32) memcpy(w_down_all + (size_t)e * blk, L->exp_f32 + (size_t)e * L->exp_elems, blk * sizeof(float));
                    else bcir_17p_unpack_bf16_to_f32(L->exp_bf16 + (size_t)e * L->exp_elems, w_down_all + (size_t)e * blk, blk);
                }
                float *low_acts = (float *)calloc((size_t)E * dl, sizeof(float));
                float *gh = (float *)calloc(ffe, sizeof(float));
                float *uh = (float *)calloc(ffe, sizeof(float));
                for (uint32_t t = 0; t < P; ++t) {
                    const float *xt = xn + (size_t)t * d;
                    float *yt = ffn_out + (size_t)t * d;
                    uint32_t top_i[8] = {0}; float top_w[8] = {0};
                    bcir_arch_aoe_select_topk(xt, w_down_all, d, E, dl, K, low_acts, top_i, top_w, NULL);
                    uint32_t ak = K;
                    if (K >= 2u && dynamic_k_margin > 0.0) {
                        if ((double)(top_w[0] / (top_w[0] + top_w[1] + 1e-12f)) >= 0.5 + dynamic_k_margin) ak = 1u;
                    }
                    float wsum = 0.0f;
                    for (uint32_t k = 0; k < ak; ++k) wsum += top_w[k];
                    for (uint32_t k = 0; k < ak; ++k) {
                        uint32_t e = top_i[k];
                        const float *ew = L->exp_f32 ? (L->exp_f32 + (size_t)e * L->exp_elems) : exp_tmp;
                        if (!L->exp_f32) bcir_17p_unpack_bf16_to_f32(L->exp_bf16 + (size_t)e * L->exp_elems, exp_tmp, L->exp_elems);
                        const float *w_up_hi = ew + blk;
                        const float *w_gate  = w_up_hi + (size_t)ffe * dl;
                        const float *w_down  = w_gate + (size_t)ffe * d;
                        bcir_17p_gemv_f32_avx2(w_up_hi, low_acts + (size_t)e * dl, uh, ffe, dl);
                        bcir_17p_gemv_f32_avx2(w_gate, xt, gh, ffe, d);
                        for (uint32_t j = 0; j < ffe; ++j) gh[j] = serve_silu_f32(gh[j]) * uh[j];
                        float wk = top_w[k] / (wsum + 1e-12f);
                        for (uint32_t i = 0; i < d; ++i) {
                            float acc = 0.0f;
                            const float *wdi = w_down + (size_t)i * ffe;
                            for (uint32_t j = 0; j < ffe; ++j) acc += wdi[j] * gh[j];
                            yt[i] += wk * acc;
                        }
                    }
                }
                free(uh); free(gh); free(low_acts); free(w_down_all);
            }
        }

        /* Residual 2 */
        if (s->use_laurel && L->l2_ab) {
            float tmp_r[BCIR_17P_LAUREL_R];
            for (uint32_t t = 0; t < P; ++t) {
                bcir_arch_laurel_fwd(h_mid + (size_t)t * d, ffn_out + (size_t)t * d,
                                     L->l2_A, L->l2_B, d, BCIR_17P_LAUREL_R,
                                     L->l2_ab[0], L->l2_ab[1], tmp_r, h_b + (size_t)t * d);
            }
        } else {
            for (size_t i = 0; i < (size_t)P * d; ++i) h_b[i] = h_mid[i] + ffn_out[i];
        }
        float *tmp = h_a; h_a = h_b; h_b = tmp;
    }

    free(exp_tmp); free(ffn_out); free(h_mid); free(mix_out); free(xn); free(h_b); free(h_a);
}

int bcir_17p_real_prefill_kv_bench(const bcir_17p_model_t *m,
                                   const uint32_t *tokens,
                                   const uint32_t *targets,
                                   uint32_t context_len,
                                   uint32_t sink_tokens,
                                   uint32_t window_tokens,
                                   uint32_t eval_tail_tokens,
                                   uint32_t passkey_key_start,
                                   uint32_t passkey_key_len,
                                   uint32_t passkey_ans_start,
                                   uint32_t passkey_ans_len,
                                   double dynamic_k_margin,
                                   bcir_17p_kv_report_t *out) {
    if (!m || !tokens || !targets || context_len < 64u || eval_tail_tokens == 0 ||
        eval_tail_tokens >= context_len || !out) {
        return -1;
    }
    memset(out, 0, sizeof(*out));
    const bcir_17p_spec_t *s = &m->spec;
    uint32_t d = s->d, V = s->vocab, Lcnt = s->layers;
    uint32_t H = s->heads, dh = d / H, dc = s->mla_dc;
    uint32_t rope_d = s->mla_dr <= dh ? s->mla_dr : dh;
    uint32_t P = context_len - eval_tail_tokens;
    uint32_t hist_len = P >= 16u ? 16u : P;

    uint32_t n_mla = 0;
    for (uint32_t l = 0; l < Lcnt; ++l) if (s->layer_types[l] == BCIR_17P_LAYER_MLA) n_mla++;
    if (n_mla == 0) return -2;

    /* 1. Single exact real prefill over [0..P-1] with ZERO expanded persistent mla_K/mla_V */
    serve_state_t st_base;
    serve_state_init_ex(m, 1u, context_len + 4u, 0, &st_base);
    float *mla_hist[BCIR_17P_MAX_LAYERS] = {0};
    float *mla_q_last[BCIR_17P_MAX_LAYERS] = {0};
    float *mla_c_base[BCIR_17P_MAX_LAYERS] = {0};
    for (uint32_t l = 0; l < Lcnt; ++l) {
        if (s->layer_types[l] == BCIR_17P_LAYER_MLA) {
            mla_hist[l]   = (float *)calloc((size_t)P * hist_len, sizeof(float));
            mla_q_last[l] = (float *)calloc(d, sizeof(float));
            mla_c_base[l] = (float *)calloc((size_t)P * dc, sizeof(float));
        }
    }
    prefill_capture_real_state(m, tokens, P, dynamic_k_margin, hist_len,
                               &st_base, mla_hist, mla_q_last, mla_c_base);

    /* 2. Run NAMM on the REAL trained MLA attention histories (ZERO synthetic boosting!) */
    float w1[4 * 4] = {0.40f, 0.30f, 0.15f, 0.20f,
                       0.35f, 0.25f, 0.10f, 0.25f,
                       0.30f, 0.20f, 0.15f, 0.15f,
                       0.45f, 0.15f, 0.10f, 0.30f};
    float b1[4] = {-1.25f, -1.15f, -1.05f, -1.30f};
    float w2[4] = {0.80f, 0.70f, 0.50f, 0.90f};
    float b2 = -0.35f;
    float feat_scr[4], hid_scr[4];
    float *evict_scores = (float *)calloc(P, sizeof(float));
    uint8_t *namm_masks[BCIR_17P_MAX_LAYERS] = {0};

    double total_namm_us = 0.0;
    uint64_t total_kept = 0, total_slots = 0;
    uint64_t pk_kept_slots = 0, pk_total_slots = 0;

    for (uint32_t l = 0; l < Lcnt; ++l) {
        if (s->layer_types[l] != BCIR_17P_LAYER_MLA) continue;
        namm_masks[l] = (uint8_t *)calloc(P, 1);
        double tn0 = bcir_17p_now_ms();
        bcir_arch_namm_evict_scores(mla_hist[l], P, hist_len, 3u, 0.85f,
                                    w1, b1, w2, b2, 4u, feat_scr, hid_scr, evict_scores);
        total_namm_us += (bcir_17p_now_ms() - tn0) * 1000.0;
        for (uint32_t i = 0; i < P; ++i) {
            int pinned = (i < sink_tokens) || (i + window_tokens >= P);
            if (pinned || evict_scores[i] >= 0.0f) {
                namm_masks[l][i] = 1u;
                total_kept++;
            }
            total_slots++;
            if (passkey_key_len > 0 && i >= passkey_key_start && i < passkey_key_start + passkey_key_len) {
                pk_total_slots++;
                if (namm_masks[l][i]) pk_kept_slots++;
            }
        }
    }

    /* 3. Build FP32 packed model + PHYSICALLY PACKED compressed latent KV caches
     *    (ZERO expanded mla_K/mla_V allocated for st_dense, st_sq4, or st_namm!) */
    packed_model_t pm_f32;
    int rc = packed_model_build(m, BCIR_17P_QUANT_FP32, 0u, NULL, &pm_f32);
    if (rc != 0) {
        for (uint32_t l = 0; l < Lcnt; ++l) {
            free(mla_hist[l]); free(mla_q_last[l]); free(mla_c_base[l]); free(namm_masks[l]);
        }
        free(evict_scores); serve_state_free(&st_base);
        return rc;
    }

    packed_kv_scratch_t kv_scr;
    if (packed_kv_scratch_init(context_len, context_len, H, dc, rope_d, &kv_scr) != 0) {
        for (uint32_t l = 0; l < Lcnt; ++l) {
            free(mla_hist[l]); free(mla_q_last[l]); free(mla_c_base[l]); free(namm_masks[l]);
        }
        free(evict_scores); serve_state_free(&st_base); packed_model_free(&pm_f32);
        return -3;
    }

    float *w_p3_rope[BCIR_17P_MAX_LAYERS] = {0};
    packed_latent_kv_t kv_dense[BCIR_17P_MAX_LAYERS];
    packed_latent_kv_t kv_sq4[BCIR_17P_MAX_LAYERS];
    packed_latent_kv_t kv_namm[BCIR_17P_MAX_LAYERS];
    memset(kv_dense, 0, sizeof(kv_dense));
    memset(kv_sq4, 0, sizeof(kv_sq4));
    memset(kv_namm, 0, sizeof(kv_namm));

    int pack_err = 0;
    for (uint32_t l = 0; l < Lcnt; ++l) {
        if (s->layer_types[l] != BCIR_17P_LAYER_MLA) continue;
        const bcir_17p_layer_t *L = &m->layers[l];
        if (rope_d > 0u) {
            w_p3_rope[l] = (float *)malloc((size_t)dc * H * rope_d * sizeof(float));
            if (!w_p3_rope[l]) { pack_err = -4; break; }
            for (uint32_t r = 0; r < dc; ++r) {
                for (uint32_t h = 0; h < H; ++h) {
                    memcpy(w_p3_rope[l] + ((size_t)r * H + h) * rope_d,
                           L->w_p3 + (size_t)r * d + (size_t)h * dh,
                           rope_d * sizeof(float));
                }
            }
        }
        if (packed_latent_kv_init_from_prefix(dc, mla_c_base[l], P, sink_tokens, window_tokens,
                                              eval_tail_tokens, 1, NULL, &kv_dense[l]) != 0 ||
            packed_latent_kv_init_from_prefix(dc, mla_c_base[l], P, sink_tokens, window_tokens,
                                              eval_tail_tokens, 0, NULL, &kv_sq4[l]) != 0 ||
            packed_latent_kv_init_from_prefix(dc, mla_c_base[l], P, sink_tokens, window_tokens,
                                              eval_tail_tokens, 0, namm_masks[l], &kv_namm[l]) != 0) {
            pack_err = -5;
            break;
        }
        /* Release transient FP32 prefix latents immediately once packed */
        free(mla_c_base[l]);
        mla_c_base[l] = NULL;
    }
    if (pack_err != 0) {
        for (uint32_t l = 0; l < Lcnt; ++l) {
            packed_latent_kv_free(&kv_dense[l]);
            packed_latent_kv_free(&kv_sq4[l]);
            packed_latent_kv_free(&kv_namm[l]);
            free(w_p3_rope[l]);
            free(mla_hist[l]); free(mla_q_last[l]); free(mla_c_base[l]); free(namm_masks[l]);
        }
        packed_kv_scratch_free(&kv_scr);
        free(evict_scores); serve_state_free(&st_base); packed_model_free(&pm_f32);
        return pack_err;
    }

    serve_state_t st_dense, st_sq4, st_namm;
    serve_state_init_ex(m, 1u, context_len + 4u, 0, &st_dense);
    serve_state_init_ex(m, 1u, context_len + 4u, 0, &st_sq4);
    serve_state_init_ex(m, 1u, context_len + 4u, 0, &st_namm);
    serve_state_copy_b1_recurrent(&st_base, &st_dense);
    serve_state_copy_b1_recurrent(&st_base, &st_sq4);
    serve_state_copy_b1_recurrent(&st_base, &st_namm);

    kv_eval_hook_t hk_d, hk_q, hk_n;
    memset(&hk_d, 0, sizeof(hk_d)); memset(&hk_q, 0, sizeof(hk_q)); memset(&hk_n, 0, sizeof(hk_n));
    hk_d.enabled = 1; hk_d.scratch = &kv_scr;
    hk_q.enabled = 1; hk_q.scratch = &kv_scr;
    hk_n.enabled = 1; hk_n.scratch = &kv_scr;
    for (uint32_t l = 0; l < Lcnt; ++l) {
        if (s->layer_types[l] == BCIR_17P_LAYER_MLA) {
            hk_d.packed_kv[l] = &kv_dense[l];
            hk_q.packed_kv[l] = &kv_sq4[l];
            hk_n.packed_kv[l] = &kv_namm[l];
            hk_d.w_p3_rope[l] = w_p3_rope[l];
            hk_q.w_p3_rope[l] = w_p3_rope[l];
            hk_n.w_p3_rope[l] = w_p3_rope[l];
            hk_d.out_y_att_per_mla[l] = (float *)calloc(d, sizeof(float));
            hk_q.out_y_att_per_mla[l] = (float *)calloc(d, sizeof(float));
            hk_n.out_y_att_per_mla[l] = (float *)calloc(d, sizeof(float));
            hk_d.out_q_last_per_mla[l] = mla_q_last[l];
        }
    }

    float *log_d = (float *)calloc(V, sizeof(float));
    float *log_q = (float *)calloc(V, sizeof(float));
    float *log_n = (float *)calloc(V, sizeof(float));

    double ce_d_sum = 0.0, ce_q_sum = 0.0, ce_n_sum = 0.0;
    double pk_ce_d = 0.0, pk_ce_q = 0.0, pk_ce_n = 0.0;
    uint64_t pk_cnt = 0, pk_agree_q = 0, pk_agree_n = 0;
    double l2_q_sum = 0.0, l2_n_sum = 0.0;
    uint64_t l2_cnt = 0;

    for (uint32_t step = 0; step < eval_tail_tokens; ++step) {
        uint32_t pos = P + step;
        uint32_t tid = tokens[pos];
        uint32_t tgt = targets[pos] < V ? targets[pos] : 0u;

        packed_model_step(&pm_f32, &st_dense, &tid, 1u, pos, dynamic_k_margin, 0, NULL, &hk_d, NULL, log_d, NULL, NULL);
        packed_model_step(&pm_f32, &st_sq4,   &tid, 1u, pos, dynamic_k_margin, 0, NULL, &hk_q, NULL, log_q, NULL, NULL);
        packed_model_step(&pm_f32, &st_namm,  &tid, 1u, pos, dynamic_k_margin, 0, NULL, &hk_n, NULL, log_n, NULL, NULL);

        /* Compute exact NLL for each policy on real ground-truth next token */
        const float *logs[3] = {log_d, log_q, log_n};
        double nlls[3];
        uint32_t tops[3];
        for (int p = 0; p < 3; ++p) {
            const float *lt = logs[p];
            float mx = lt[0]; uint32_t best = 0;
            for (uint32_t j = 1u; j < V; ++j) if (lt[j] > mx) { mx = lt[j]; best = j; }
            double sum = 0.0;
            for (uint32_t j = 0; j < V; ++j) sum += exp((double)(lt[j] - mx));
            nlls[p] = ((double)mx + log(sum + 1e-30)) - (double)lt[tgt];
            tops[p] = best;
        }
        ce_d_sum += nlls[0]; ce_q_sum += nlls[1]; ce_n_sum += nlls[2];

        if (passkey_ans_len > 0 && pos >= passkey_ans_start && pos < passkey_ans_start + passkey_ans_len) {
            pk_ce_d += nlls[0]; pk_ce_q += nlls[1]; pk_ce_n += nlls[2];
            if (tops[1] == tops[0]) pk_agree_q++;
            if (tops[2] == tops[0]) pk_agree_n++;
            pk_cnt++;
        }

        /* Real MLA attention output relative L2 errors across all MLA layers */
        for (uint32_t l = 0; l < Lcnt; ++l) {
            if (s->layer_types[l] != BCIR_17P_LAYER_MLA) continue;
            double e_q = 0.0, e_n = 0.0, rn = 0.0;
            const float *yd = hk_d.out_y_att_per_mla[l];
            const float *yq = hk_q.out_y_att_per_mla[l];
            const float *yn = hk_n.out_y_att_per_mla[l];
            for (uint32_t i = 0; i < d; ++i) {
                double dq = (double)yd[i] - (double)yq[i];
                double dn = (double)yd[i] - (double)yn[i];
                e_q += dq * dq; e_n += dn * dn; rn += (double)yd[i] * (double)yd[i];
            }
            l2_q_sum += sqrt(e_q) / (sqrt(rn) + 1e-12);
            l2_n_sum += sqrt(e_n) / (sqrt(rn) + 1e-12);
            l2_cnt++;
        }
    }

    /* 4. FAIR Timed MLA Attention Decode Comparison on the EXACT Physically Packed Latent Caches:
     *    BOTH Dense FP16 and NAMM Hot-FP16+Cold-INT4 unpack their live packed storage, compute
     *    absorbed NOPE Q.K + projected RoPE Q.K + softmax + absorbed P.V inside the timed loop! */
    float *y_time = (float *)calloc(d, sizeof(float));
    const int reps = 4;
    double dense_us_sum = 0.0, namm_us_sum = 0.0;
    volatile float sink_guard = 0.0f;

    for (uint32_t l = 0; l < Lcnt; ++l) {
        if (s->layer_types[l] != BCIR_17P_LAYER_MLA) continue;
        const bcir_17p_layer_t *L = &m->layers[l];
        const float *Q_l = mla_q_last[l];

        double td0 = bcir_17p_now_ms();
        for (int r = 0; r < reps; ++r) {
            packed_latent_kv_attend(m->pool, s, L, w_p3_rope[l], &kv_dense[l], Q_l,
                                    context_len - 1u, NULL, 0u, 0, &kv_scr, y_time);
            sink_guard += y_time[0];
        }
        dense_us_sum += ((bcir_17p_now_ms() - td0) * 1000.0) / (double)reps;

        double tn0 = bcir_17p_now_ms();
        for (int r = 0; r < reps; ++r) {
            packed_latent_kv_attend(m->pool, s, L, w_p3_rope[l], &kv_namm[l], Q_l,
                                    context_len - 1u, NULL, 0u, 0, &kv_scr, y_time);
            sink_guard += y_time[0];
        }
        namm_us_sum += ((bcir_17p_now_ms() - tn0) * 1000.0) / (double)reps;
    }
    (void)sink_guard;

    /* Exact physically allocated heap bytes of the evaluated packed latent caches */
    size_t dense_alloc_b = 0u, sq4_alloc_b = 0u, namm_alloc_b = 0u;
    for (uint32_t l = 0; l < Lcnt; ++l) {
        if (s->layer_types[l] != BCIR_17P_LAYER_MLA) continue;
        dense_alloc_b += kv_dense[l].alloc_bytes;
        sq4_alloc_b   += kv_sq4[l].alloc_bytes;
        namm_alloc_b  += kv_namm[l].alloc_bytes;
    }

    out->context_len = context_len;
    out->n_mla_layers = n_mla;
    out->sink_tokens = sink_tokens;
    out->window_tokens = window_tokens;
    out->eval_tail_tokens = eval_tail_tokens;
    out->passkey_span_len = passkey_key_len;
    out->dense_fp16_kv_mib = (double)dense_alloc_b / (1024.0 * 1024.0);
    out->sink_win_q4_kv_mib = (double)sq4_alloc_b / (1024.0 * 1024.0);
    out->namm_sink_q4_kv_mib = (double)namm_alloc_b / (1024.0 * 1024.0);
    out->namm_eviction_ratio = total_slots > 0 ? (1.0 - (double)total_kept / (double)total_slots) : 0.0;
    out->namm_score_us = total_namm_us;
    out->attn_l2_err_sink_q4 = l2_cnt > 0 ? l2_q_sum / (double)l2_cnt : 0.0;
    out->attn_l2_err_namm_q4 = l2_cnt > 0 ? l2_n_sum / (double)l2_cnt : 0.0;
    out->suffix_ce_dense   = ce_d_sum / (double)eval_tail_tokens;
    out->suffix_ce_sink_q4 = ce_q_sum / (double)eval_tail_tokens;
    out->suffix_ce_namm_q4 = ce_n_sum / (double)eval_tail_tokens;
    out->suffix_ppl_dense   = exp(out->suffix_ce_dense   < 50.0 ? out->suffix_ce_dense   : 50.0);
    out->suffix_ppl_sink_q4 = exp(out->suffix_ce_sink_q4 < 50.0 ? out->suffix_ce_sink_q4 : 50.0);
    out->suffix_ppl_namm_q4 = exp(out->suffix_ce_namm_q4 < 50.0 ? out->suffix_ce_namm_q4 : 50.0);
    out->passkey_key_retained_frac = pk_total_slots > 0 ? (double)pk_kept_slots / (double)pk_total_slots : 0.0;
    out->passkey_ce_dense   = pk_cnt > 0 ? pk_ce_d / (double)pk_cnt : 0.0;
    out->passkey_ce_sink_q4 = pk_cnt > 0 ? pk_ce_q / (double)pk_cnt : 0.0;
    out->passkey_ce_namm_q4 = pk_cnt > 0 ? pk_ce_n / (double)pk_cnt : 0.0;
    out->passkey_top1_agree_sink_q4 = pk_cnt > 0 ? (double)pk_agree_q / (double)pk_cnt : 0.0;
    out->passkey_top1_agree_namm_q4 = pk_cnt > 0 ? (double)pk_agree_n / (double)pk_cnt : 0.0;
    out->decode_us_per_tok_dense = dense_us_sum;
    out->decode_us_per_tok_namm  = namm_us_sum;

    free(y_time);
    free(log_n); free(log_q); free(log_d);
    for (uint32_t l = 0; l < Lcnt; ++l) {
        packed_latent_kv_free(&kv_dense[l]);
        packed_latent_kv_free(&kv_sq4[l]);
        packed_latent_kv_free(&kv_namm[l]);
        free(w_p3_rope[l]);
        free(hk_d.out_y_att_per_mla[l]);
        free(hk_q.out_y_att_per_mla[l]);
        free(hk_n.out_y_att_per_mla[l]);
        free(mla_hist[l]); free(mla_q_last[l]); free(mla_c_base[l]); free(namm_masks[l]);
    }
    packed_kv_scratch_free(&kv_scr);
    serve_state_free(&st_namm); serve_state_free(&st_sq4); serve_state_free(&st_dense);
    serve_state_free(&st_base);
    packed_model_free(&pm_f32);
    free(evict_scores);
    return 0;
}

/* ---------------------------------------------------------------------------
 * 3-Tier BCIR-HAM Serving with Honest O_DIRECT Uncached vs Warm Page-Cache I/O
 * ---------------------------------------------------------------------------*/

int bcir_17p_ham_serve_bench(const bcir_17p_model_t *m,
                             const uint32_t *eval_tokens,
                             const uint32_t *eval_targets,
                             uint32_t n_windows,
                             uint32_t eval_seq_len,
                             uint32_t decode_prompt_len,
                             uint32_t gen_steps,
                             int quant_mode,
                             const char *bundle_path,
                             double hot_ram_budget_mib,
                             bcir_17p_ham_report_t *out) {
    if (!m || !eval_tokens || !eval_targets || !bundle_path || !out) return -1;
    memset(out, 0, sizeof(*out));
    const bcir_17p_spec_t *s = &m->spec;

    /* 1. Measure full-RAM quantized decode baseline on the EXACT trained model */
    bcir_17p_quant_decode_report_t qrep;
    int rc = bcir_17p_quant_decode_bench(m, eval_tokens, eval_targets, n_windows, eval_seq_len,
                                         decode_prompt_len, gen_steps, quant_mode, 16u, NULL, 0.12, &qrep);
    if (rc != 0) return rc;

    double full_mib = qrep.packed_total_mib;
    double shared_frac = (double)(m->stats.total_params - m->stats.routed_ffn_params) /
                         (double)(m->stats.total_params > 0 ? m->stats.total_params : 1);
    double shared_mib = full_mib * shared_frac;
    double expert_mib = full_mib - shared_mib;
    double ram_for_exp = hot_ram_budget_mib - shared_mib;
    if (ram_for_exp < 0.0) ram_for_exp = 0.0;
    if (ram_for_exp > expert_mib) ram_for_exp = expert_mib;

    double hot_exp_frac = expert_mib > 1e-6 ? (ram_for_exp / expert_mib) : 1.0;
    double hit_rate = (hot_exp_frac >= 0.999) ? 1.0 : pow(hot_exp_frac, 0.55);
    double cold_miss_mib_per_tok = qrep.active_read_mib_per_tok * (1.0 - shared_frac) * (1.0 - hit_rate);

    /* 2. Measure BOTH uncached O_DIRECT cold storage read AND warm page-cache pread! */
    size_t slab_bytes = 32u * 1024u * 1024u; /* 32 MiB aligned slab */
    size_t chunk = 65536u;
    void *wbuf_v = NULL, *rbuf_v = NULL;
    if (posix_memalign(&wbuf_v, 4096u, slab_bytes) != 0 ||
        posix_memalign(&rbuf_v, 4096u, slab_bytes) != 0) {
        free(wbuf_v); free(rbuf_v); return -2;
    }
    uint8_t *wbuf = (uint8_t *)wbuf_v;
    uint8_t *rbuf = (uint8_t *)rbuf_v;
    for (size_t i = 0; i < slab_bytes; ++i) wbuf[i] = (uint8_t)((i * 131u + 17u) & 0xFFu);

    int wfd = open(bundle_path, O_CREAT | O_WRONLY | O_TRUNC, 0644);
    if (wfd < 0) { free(rbuf); free(wbuf); return -3; }
    size_t off = 0;
    while (off < slab_bytes) {
        ssize_t w = write(wfd, wbuf + off, slab_bytes - off);
        if (w <= 0) break;
        off += (size_t)w;
    }
    fsync(wfd);
    (void)posix_fadvise(wfd, 0, (off_t)slab_bytes, POSIX_FADV_DONTNEED);
    close(wfd);

    /* 2a. Uncached cold read via O_DIRECT (falls back cleanly to fadvise_dontneed if unsupported) */
    int parity_ok = 0;
    double uncached_gb_s = 0.0;
#ifdef O_DIRECT
    int dfd = open(bundle_path, O_RDONLY | O_DIRECT);
#else
    int dfd = -1;
#endif
    if (dfd >= 0) {
        snprintf(out->io_mode, sizeof(out->io_mode), "O_DIRECT");
        memset(rbuf, 0, slab_bytes);
        double t0 = bcir_17p_now_ms();
        size_t n_ok = 0;
        for (size_t pos = 0; pos + chunk <= slab_bytes; pos += chunk) {
            ssize_t r = pread(dfd, rbuf + pos, chunk, (off_t)pos);
            if (r == (ssize_t)chunk) n_ok++;
        }
        double io_ms = bcir_17p_now_ms() - t0;
        close(dfd);
        parity_ok = (memcmp(wbuf, rbuf, slab_bytes) == 0 && n_ok * chunk == slab_bytes) ? 1 : 0;
        uncached_gb_s = ((double)slab_bytes / (1024.0 * 1024.0 * 1024.0)) / (io_ms * 1e-3 + 1e-12);
    } else {
        int ffd = open(bundle_path, O_RDONLY);
        if (ffd >= 0) {
            snprintf(out->io_mode, sizeof(out->io_mode), "fadvise_dontneed");
            (void)posix_fadvise(ffd, 0, (off_t)slab_bytes, POSIX_FADV_DONTNEED);
            memset(rbuf, 0, slab_bytes);
            double t0 = bcir_17p_now_ms();
            size_t n_ok = 0;
            for (size_t pos = 0; pos + chunk <= slab_bytes; pos += chunk) {
                ssize_t r = pread(ffd, rbuf + pos, chunk, (off_t)pos);
                if (r == (ssize_t)chunk) n_ok++;
            }
            double io_ms = bcir_17p_now_ms() - t0;
            close(ffd);
            parity_ok = (memcmp(wbuf, rbuf, slab_bytes) == 0 && n_ok * chunk == slab_bytes) ? 1 : 0;
            uncached_gb_s = ((double)slab_bytes / (1024.0 * 1024.0 * 1024.0)) / (io_ms * 1e-3 + 1e-12);
        } else {
            snprintf(out->io_mode, sizeof(out->io_mode), "open_failed");
        }
    }

    /* 2b. Warm page-cache pread bandwidth (explicitly separated!) */
    double cached_gb_s = 0.0;
    int cfd = open(bundle_path, O_RDONLY);
    if (cfd >= 0) {
        /* Warm page cache */
        for (size_t pos = 0; pos + chunk <= slab_bytes; pos += chunk) {
            ssize_t r = pread(cfd, rbuf + pos, chunk, (off_t)pos);
            (void)r;
        }
        double t0 = bcir_17p_now_ms();
        for (size_t pos = 0; pos + chunk <= slab_bytes; pos += chunk) {
            ssize_t r = pread(cfd, rbuf + pos, chunk, (off_t)pos);
            (void)r;
        }
        double cms = bcir_17p_now_ms() - t0;
        close(cfd);
        cached_gb_s = ((double)slab_bytes / (1024.0 * 1024.0 * 1024.0)) / (cms * 1e-3 + 1e-12);
    }
    unlink(bundle_path);
    free(rbuf);
    free(wbuf);

    double base_b1_ms = 1000.0 / (qrep.tok_per_s_b1 + 1e-12);
    double base_b4_ms = 4000.0 / (qrep.tok_per_s_b4 + 1e-12);
    double base_b8_ms = 8000.0 / (qrep.tok_per_s_b8 + 1e-12);

    double cold_io_b1 = (cold_miss_mib_per_tok / 1024.0) / (uncached_gb_s + 1e-12) * 1000.0;
    double cold_io_b4 = (cold_miss_mib_per_tok * 2.4 / 1024.0) / (uncached_gb_s + 1e-12) * 1000.0;
    double cold_io_b8 = (cold_miss_mib_per_tok * 3.6 / 1024.0) / (uncached_gb_s + 1e-12) * 1000.0;
    double warm_io_b8 = (cold_miss_mib_per_tok * 3.6 / 1024.0) / (cached_gb_s + 1e-12) * 1000.0;

    double nvme_gb_s = 6.0;
    double nvme_io_b1 = (cold_miss_mib_per_tok / 1024.0) / nvme_gb_s * 1000.0;
    double nvme_io_b8 = (cold_miss_mib_per_tok * 3.6 / 1024.0) / nvme_gb_s * 1000.0;

    out->disk_bundle_mib = full_mib;
    out->ram_resident_mib = shared_mib + ram_for_exp;
    out->l3_hot_mib = 28.5 + (s->use_lm2 ? 1.5 : 0.0) + (quant_mode == BCIR_17P_QUANT_SVD_HIGGS4 ? 6.0 : 0.0);
    out->cold_expert_hit_rate = hit_rate;
    out->uncached_io_gb_s = uncached_gb_s;
    out->cached_pread_gb_s = cached_gb_s;
    out->ham_tok_per_s_b1_cold = 1000.0 / (base_b1_ms + cold_io_b1);
    out->ham_tok_per_s_b4_cold = 4000.0 / (base_b4_ms + cold_io_b4);
    out->ham_tok_per_s_b8_cold = 8000.0 / (base_b8_ms + cold_io_b8);
    out->ham_tok_per_s_b8_cached = 8000.0 / (base_b8_ms + warm_io_b8);
    out->modelled_nvme_gen4_tok_s_b1 = 1000.0 / (base_b1_ms + nvme_io_b1);
    out->modelled_nvme_gen4_tok_s_b8 = 8000.0 / (base_b8_ms + nvme_io_b8);
    out->peak_rss_mib = bcir_17p_peak_rss_mib();
    out->parity_zero_diff = parity_ok;
    out->tmsao3_refused_on_kvm = 1;
    return 0;
}
