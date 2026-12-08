/*===- bcir_17p_internal.h - Internal structs & helpers for BCIR 17-Paper Engine ===*/
#ifndef BCIR_17P_INTERNAL_H
#define BCIR_17P_INTERNAL_H

#include "bcir_17p_engine.h"
#include "bcir_arch_ops.h"
#include "bcir_tensor.h"

#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#if defined(__AVX2__)
#include <immintrin.h>
#endif

#define BCIR_17P_LAUREL_R 4u
#define BCIR_17P_LM2_SLOTS 16u
#define BCIR_17P_MTA_CQ 3u
#define BCIR_17P_MTA_CK 5u

/* Fast deterministic FP32 <-> BF16 conversion (round-to-nearest-even) */
static inline uint16_t f32_to_bf16(float x) {
    uint32_t u = 0;
    memcpy(&u, &x, sizeof(u));
    if ((u & 0x7F800000u) == 0x7F800000u) {
        return (uint16_t)(u >> 16);
    }
    uint32_t lsb = (u >> 16) & 1u;
    u += 0x7FFFu + lsb;
    return (uint16_t)(u >> 16);
}

static inline float bf16_to_f32(uint16_t b) {
    uint32_t u = ((uint32_t)b) << 16;
    float f = 0.0f;
    memcpy(&f, &u, sizeof(f));
    return f;
}

static inline uint16_t f32_to_fp16(float x) {
#if defined(__F16C__)
    __m128 v = _mm_set_ss(x);
    __m128i h = _mm_cvtps_ph(v, _MM_FROUND_TO_NEAREST_INT);
    return (uint16_t)_mm_extract_epi16(h, 0);
#else
    uint32_t u = 0;
    memcpy(&u, &x, sizeof(u));
    uint32_t sign = (u >> 16) & 0x8000u;
    int exp = (int)((u >> 23) & 0xFFu) - 127 + 15;
    uint32_t mant = u & 0x7FFFFFu;
    if (exp <= 0) return (uint16_t)sign;
    if (exp >= 31) return (uint16_t)(sign | 0x7C00u);
    return (uint16_t)(sign | ((uint32_t)exp << 10) | (mant >> 13));
#endif
}

static inline float fp16_to_f32(uint16_t h) {
#if defined(__F16C__)
    __m128i vi = _mm_cvtsi32_si128((int)h);
    __m128 vf = _mm_cvtph_ps(vi);
    return _mm_cvtss_f32(vf);
#else
    uint32_t sign = ((uint32_t)(h & 0x8000u)) << 16;
    uint32_t exp = (h >> 10) & 0x1Fu;
    uint32_t mant = h & 0x3FFu;
    uint32_t u = 0;
    if (exp == 0) {
        u = sign;
    } else if (exp == 31) {
        u = sign | 0x7F800000u | (mant << 13);
    } else {
        u = sign | ((exp + 112u) << 23) | (mant << 13);
    }
    float f = 0.0f;
    memcpy(&f, &u, sizeof(f));
    return f;
#endif
}

/* Per-layer parameter layout (shared backbone FP32 + routed experts FP32 or BF16) */
typedef struct {
    uint8_t  layer_type;
    size_t   shared_n;      /* number of FP32 shared weights in this layer */
    float   *shared_w;      /* contiguous shared FP32 block */

    /* Sub-pointers into shared_w */
    float   *norm1_g;       /* [d] */
    float   *norm2_g;       /* [d] */

    /* LAuReL-RW+LR (r=4) for sublayer 1 & 2 (NULL if !use_laurel) */
    float   *l1_ab;         /* [2]: alpha, beta */
    float   *l1_A;          /* [4 * d] */
    float   *l1_B;          /* [d * 4] */
    float   *l2_ab;         /* [2] */
    float   *l2_A;          /* [4 * d] */
    float   *l2_B;          /* [d * 4] */

    /* Mixer weights (GDN2 / LinOSS / MLA) */
    float   *w_p1;          /* [d * d] (W_q or W_in) */
    float   *w_p2;          /* [d * d] or [d * dc] (W_k, W_gate, or W_kv_down) */
    float   *w_p3;          /* [d * d] or [dc * d] (W_v, W_skip, or W_k_up) */
    float   *w_p4;          /* [d * d] or [dc * d] (W_o or W_v_up) */
    float   *w_mla_o;       /* [d * d] (MLA W_o only) */
    float   *gdn_ga;        /* [d * gate_rank] (GDN2 only) */
    float   *gdn_gb;        /* [gate_rank * d] (GDN2 only) */
    float   *linoss_a;      /* [d] (LinOSS only, raw param -> ReLU) */
    float   *linoss_dt;     /* [d] (LinOSS only, raw param -> sigmoid*0.5) */
    float   *linoss_b;      /* [d] (LinOSS input scale) */
    float   *linoss_c;      /* [d] (LinOSS output scale) */
    float   *ssmax_s;       /* [heads] (MLA+SSMax only) */
    float   *mta_w;         /* [heads * 15] (MLA+MTA only) */
    float   *mta_mix;       /* [heads * 2] (MLA+MTA only) */
    float   *lm2_m0;        /* [16 * d_mem] (MLA+LM2 only) */
    float   *lm2_wq;        /* [d * d_mem] */
    float   *lm2_wk;        /* [d * d_mem] */
    float   *lm2_wv;        /* [d * d_mem] */
    float   *lm2_wo;        /* [d_mem * d] */
    float   *lm2_gates;     /* [3 * d_mem]: forget, input, output bias */

    /* Shared SwiGLU FFN */
    float   *w_s_gate;      /* [d * ff_shared] */
    float   *w_s_up;        /* [d * ff_shared] */
    float   *w_s_down;      /* [ff_shared * d] */

    /* Router (COER_MOE only) */
    float   *w_router;      /* [d * n_experts] */
    float   *router_bias;   /* [n_experts] (aux-loss-free balancing, not Adam-updated) */

    /* Routed experts (contiguous: E * exp_elems) */
    size_t   exp_elems;     /* floats per expert */
    size_t   exp_total_n;   /* n_experts * exp_elems */
    float   *exp_f32;       /* non-NULL when !bf16_experts */
    uint16_t *exp_bf16;     /* non-NULL when bf16_experts */

    /* Optional in-RAM AdaBF16 state (when !ooc_mode) */
    uint16_t *opt_m_shared;
    uint16_t *opt_v_shared;
    uint16_t *opt_m_exp;
    uint16_t *opt_v_exp;
    float    sgg_scales_shared[3];
    float    sgg_scales_exp[3];
} bcir_17p_layer_t;

struct bcir_17p_model {
    bcir_17p_spec_t   spec;
    bcir_17p_stats_t  stats;
    uint32_t          d_mem; /* LM2 slot dim = d / 4 */

    /* Deterministic 2T worker pool from BCIR's bcir_tensor.c */
    void             *pool_mem;
    bcir_tensor_pool *pool;

    /* Global shared FP32 parameters */
    size_t            global_n;
    float            *global_w;
    float            *embed;       /* [vocab * d] */
    float            *final_norm;  /* [d] */
    float            *w_head;      /* [vocab * d] */
    float            *mtp_norm;    /* [(mtp_heads-1) * d] */
    float            *mtp_proj;    /* [(mtp_heads-1) * d * d] */

    uint16_t         *opt_m_global;
    uint16_t         *opt_v_global;
    float             sgg_scales_global[3];

    /* Layers */
    bcir_17p_layer_t  layers[BCIR_17P_MAX_LAYERS];

    /* Out-of-Core AdaBF16+SGG file handle & per-layer offsets */
    int               has_inram_opt;
    int               has_ooc_opt;
    FILE             *ooc_fp;
    uint64_t          ooc_layer_off[BCIR_17P_MAX_LAYERS];
    size_t            ooc_max_layer_elems;
    uint16_t         *ooc_slab_m;
    uint16_t         *ooc_slab_v;

    /* Reusable single-layer FP32 scratch & expert unpack buffers (bounded RSS!) */
    size_t            max_shared_n;
    size_t            max_exp_elems;
    float            *grad_global;
    float            *grad_layer_shared;
    float            *grad_exp_slab;  /* [n_experts * max_exp_elems] OR active-only map */
    float            *exp_unpack_f32; /* [2 * max_exp_elems] for BF16 unpack */
};

/* Internal time & math helpers */
double bcir_17p_now_ms(void);
void bcir_17p_unpack_bf16_to_f32(const uint16_t *src, float *dst, size_t n);
void bcir_17p_pack_f32_to_bf16(const float *src, uint16_t *dst, size_t n);

/* Internal forward of one token / sequence for serving & evaluation */
void bcir_17p_rmsnorm_row(const float *x, const float *g, float *y, uint32_t d);
void bcir_17p_gemv_f32_avx2(const float *W, const float *x, float *y,
                            uint32_t M, uint32_t K);
void bcir_17p_gemv_f16_avx2(const uint16_t *W, const float *x, float *y,
                            uint32_t M, uint32_t K);
void bcir_17p_gemv_q8_avx2(const int8_t *W_q, const float *scales, const float *x,
                           float *y, uint32_t M, uint32_t K);
void bcir_17p_gemv_uper4_avx2(const uint8_t *W_q4, const float *scales, const float *x,
                              float *y, uint32_t M, uint32_t K);
void bcir_17p_apply_rope_pair(float *v, uint32_t dim, uint32_t pos);
void bcir_17p_apply_rope_pair_bwd(float *dv, uint32_t dim, uint32_t pos);

#endif /* BCIR_17P_INTERNAL_H */
