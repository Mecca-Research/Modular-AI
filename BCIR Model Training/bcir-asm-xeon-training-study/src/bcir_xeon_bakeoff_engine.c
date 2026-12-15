/*===- bcir_xeon_bakeoff_engine.c - Unified Haswell-EP ASM Training Engine ===
 * Single SHA-256-pinned executable for:
 *   1. --gradcheck : Central finite-difference verification of ALL 10 arms + MoE
 *                    + 0-ULP 1T == 2T bit-identity check.
 *   2. --mode r0   : R0 Synthetic Recall Ladder (kv_single, kv_4pair, value_swap,
 *                    MQAR-8, MQAR-16) across all 10 arms.
 *   3. --mode lm   : R1/R2/MoE/F16C Real BPE-8192 LM Training + Saved Checkpoint
 *                    Reload + Exact Val BPB + 2x/4x Extrapolation + 500-Prompt
 *                    Closed-Book Fact Probe + Real B=1 FP32 vs F16C Decode +
 *                    Real Decoded Text Continuations via BCIR runtime/c/bcir_bpe.c.
 *===------------------------------------------------------------------------===*/
#define _POSIX_C_SOURCE 200809L
#include "bcir_xeon_bakeoff.h"
#include "bcir_bpe.h"
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>
#if defined(__F16C__) && defined(__AVX2__)
#include <immintrin.h>
#endif

static inline float fp16_to_f32_scalar(uint16_t h) {
    uint32_t s = (uint32_t)(h >> 15) << 31;
    uint32_t e = (uint32_t)((h >> 10) & 0x1fu);
    uint32_t m = (uint32_t)(h & 0x3ffu);
    uint32_t bits;
    if (e == 0u) {
        if (m == 0u) {
            bits = s;
        } else {
            float f = ldexpf((float)m, -24);
            return (h & 0x8000u) ? -f : f;
        }
    } else if (e == 31u) {
        bits = s | 0x7f800000u | (m << 13);
    } else {
        bits = s | ((e + 112u) << 23) | (m << 13);
    }
    float out;
    memcpy(&out, &bits, 4u);
    return out;
}

static void unpack_fp16_buf(size_t n, const uint16_t *src, float *dst) {
    size_t i = 0;
#if defined(__F16C__) && defined(__AVX2__)
    for (; i + 8u <= n; i += 8u) {
        __m128i hv = _mm_loadu_si128((const __m128i *)(src + i));
        _mm256_storeu_ps(dst + i, _mm256_cvtph_ps(hv));
    }
#endif
    for (; i < n; ++i) dst[i] = fp16_to_f32_scalar(src[i]);
}

static double now_s(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static double peak_rss_mib(void) {
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) == 0) return (double)ru.ru_maxrss / 1024.0;
    return 0.0;
}

static uint64_t rng_next(uint64_t *st) {
    uint64_t z = (*st += 0x9e3779b97f4a7c15ULL);
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
    return z ^ (z >> 31);
}

static float rng_uniform(uint64_t *st) {
    return (float)((rng_next(st) >> 11) * (1.0 / 9007199254740992.0));
}

static float rng_normal(uint64_t *st) {
    float u1 = rng_uniform(st);
    float u2 = rng_uniform(st);
    if (u1 < 1e-7f) u1 = 1e-7f;
    return sqrtf(-2.0f * logf(u1)) * cosf(6.28318530718f * u2);
}

static inline float sigm_f(float x) {
    if (x >= 0.0f) { float e = expf(-x); return 1.0f / (1.0f + e); }
    float e = expf(x); return e / (1.0f + e);
}

const char *bcir_arm_name(bcir_arm_id arm) {
    static const char *names[ARM_COUNT] = {
        "B0", "B1", "R1", "R2", "R3", "H1", "H2", "H3", "G1", "W1"
    };
    return ((unsigned)arm < ARM_COUNT) ? names[arm] : "UNKNOWN";
}

bcir_arm_id bcir_arm_from_name(const char *name) {
    for (int i = 0; i < ARM_COUNT; ++i) {
        if (strcmp(name, bcir_arm_name((bcir_arm_id)i)) == 0) return (bcir_arm_id)i;
    }
    return ARM_B0;
}

bcir_mixer_kind bcir_layer_mixer_kind(bcir_arm_id arm, uint32_t layer, uint32_t n_layers) {
    (void)n_layers;
    switch (arm) {
        case ARM_B0: return MIX_GQA;
        case ARM_B1: return MIX_GATED_GQA;
        case ARM_R1: return MIX_GDN2;
        case ARM_R2: return MIX_KDA;
        case ARM_R3: return MIX_GLA;
        case ARM_G1: return MIX_WEDGE;
        case ARM_W1: return MIX_DPROD2;
        case ARM_H1: return ((layer % 4u) == 3u) ? MIX_MLA : MIX_GDN2;
        case ARM_H2: return ((layer % 4u) == 3u) ? MIX_GATED_GQA : MIX_GDN2;
        case ARM_H3: return ((layer % 4u) == 3u) ? MIX_SWA : MIX_GDN2;
        default:     return MIX_GQA;
    }
}

static size_t mixer_param_count(bcir_mixer_kind mk, uint32_t d, uint32_t H, uint32_t H_kv,
                                uint32_t hd, uint32_t dc, int use_canon, int use_mhc) {
    (void)use_canon;
    size_t kv_dim = (size_t)H_kv * hd;
    size_t p = d; /* norm1 */
    if (mk >= MIX_GDN2) p += (size_t)d * 4u + hd; /* short_conv4 + per-head o_norm */
    if (use_mhc) p += 2u;
    if (mk == MIX_GQA) {
        p += (size_t)d * d + 2u * kv_dim * d + (size_t)d * d;
    } else if (mk == MIX_GATED_GQA || mk == MIX_SWA) {
        p += (size_t)d * d + 2u * kv_dim * d + 2u * (size_t)d * d + 2u * hd;
    } else if (mk == MIX_MLA) {
        p += (size_t)d * d + (size_t)dc * d + dc + 2u * (size_t)d * dc + 2u * (size_t)d * d + 2u * hd;
    } else if (mk == MIX_GDN2 || mk == MIX_GLA) {
        p += 5u * (size_t)d * d + 2u * (size_t)H * d + 2u * H;
    } else if (mk == MIX_KDA) {
        p += 6u * (size_t)d * d + d + (size_t)H * d + H;
    } else if (mk == MIX_WEDGE) {
        p += 5u * (size_t)d * d + 2u * (size_t)H * d + 3u * H;
    } else if (mk == MIX_DPROD2) {
        p += 7u * (size_t)d * d + 3u * (size_t)H * d + 3u * H;
    }
    return p;
}

/* Automatically size dense ff (multiple of 16) so every arm matches B0 non-embed params within +-2%! */
uint32_t bcir_match_ff_for_arm(bcir_arm_id arm, uint32_t d, uint32_t heads, uint32_t kv_heads,
                               uint32_t layers, uint32_t target_ff_b0) {
    uint32_t hd = d / heads;
    uint32_t dc = d / 2u;
    size_t b0_non_emb = d;
    for (uint32_t l = 0; l < layers; ++l) {
        b0_non_emb += mixer_param_count(MIX_GQA, d, heads, kv_heads, hd, dc, 0, 0);
        b0_non_emb += d + 3u * (size_t)target_ff_b0 * d;
    }
    int use_canon = (arm == ARM_H1);
    int use_mhc   = (arm == ARM_H1);
    size_t arm_mix = d;
    for (uint32_t l = 0; l < layers; ++l) {
        arm_mix += mixer_param_count(bcir_layer_mixer_kind(arm, l, layers), d, heads, kv_heads, hd, dc, use_canon, use_mhc);
        arm_mix += d; /* norm2 */
    }
    if (arm_mix >= b0_non_emb) return 64u;
    double rem = (double)(b0_non_emb - arm_mix);
    double ff_exact = rem / (3.0 * (double)layers * (double)d);
    uint32_t ff = (uint32_t)(((size_t)(ff_exact + 8.0) / 16u) * 16u);
    if (ff < 64u) ff = 64u;
    return ff;
}

size_t bcir_state_bytes_at_context(const bcir_model_cfg *cfg, uint32_t ctx_len) {
    size_t bytes = 0;
    for (uint32_t l = 0; l < cfg->layers; ++l) {
        bcir_mixer_kind mk = bcir_layer_mixer_kind(cfg->arm, l, cfg->layers);
        if (mk == MIX_GQA || mk == MIX_GATED_GQA) {
            bytes += 2u * (size_t)ctx_len * cfg->kv_heads * cfg->hd * 4u;
        } else if (mk == MIX_SWA) {
            size_t w = ctx_len < cfg->swa_window ? ctx_len : cfg->swa_window;
            bytes += 2u * w * cfg->kv_heads * cfg->hd * 4u;
        } else if (mk == MIX_MLA) {
            /* MLA caches ONLY the compressed latent c_kv[T, dc]! */
            bytes += (size_t)ctx_len * cfg->mla_dc * 4u;
        } else {
            /* O(1) fixed recurrent state S[H, hd, hd] + 3x d short-conv buffer */
            bytes += (size_t)cfg->heads * cfg->hd * cfg->hd * 4u + 3u * cfg->d * 4u;
        }
    }
    return bytes;
}

/* ============================================================================
 * Model Allocation, Deterministic Initialization & Checkpoint I/O
 * ============================================================================ */
static size_t alloc_off(size_t *cursor, size_t n) {
    size_t o = *cursor;
    *cursor += n;
    return o;
}

int bcir_model_init(bcir_model *m, const bcir_model_cfg *cfg, uint32_t seed, bcir_tensor_pool *pool) {
    memset(m, 0, sizeof(*m));
    m->cfg = *cfg;
    m->cfg.hd = cfg->d / cfg->heads;
    m->cfg.mla_dc = cfg->mla_dc ? cfg->mla_dc : (cfg->d / 2u);
    m->cfg.use_canon = (cfg->arm == ARM_H1);
    m->cfg.use_mhc   = (cfg->arm == ARM_H1);
    if (m->cfg.rms_eps <= 0.0f) m->cfg.rms_eps = 1e-5f;
    if (m->cfg.rope_base <= 0.0f) m->cfg.rope_base = 10000.0f;
    m->pool = pool;
    m->lo = (bcir_layer_off *)calloc(cfg->layers, sizeof(bcir_layer_off));
    if (!m->lo) return 0;

    uint32_t d = m->cfg.d, H = m->cfg.heads, H_kv = m->cfg.kv_heads, hd = m->cfg.hd;
    uint32_t kv_dim = H_kv * hd, dc = m->cfg.mla_dc;
    size_t cur = 0;
    m->off_emb = alloc_off(&cur, (size_t)cfg->vocab * d);
    m->n_embed_params = cur;
    size_t active_non_emb = 0;

    for (uint32_t l = 0; l < cfg->layers; ++l) {
        bcir_layer_off *lo = &m->lo[l];
        bcir_mixer_kind mk = bcir_layer_mixer_kind(cfg->arm, l, cfg->layers);
        lo->mix = mk;
        size_t l_start = cur;
        lo->norm1 = alloc_off(&cur, d);
        if (mk >= MIX_GDN2) lo->canon_w = alloc_off(&cur, (size_t)d * 4u);
        if (m->cfg.use_mhc) lo->mhc_logit = alloc_off(&cur, 2u);

        if (mk == MIX_GQA) {
            lo->wq = alloc_off(&cur, (size_t)d * d);
            lo->wk = alloc_off(&cur, (size_t)kv_dim * d);
            lo->wv = alloc_off(&cur, (size_t)kv_dim * d);
            lo->wo = alloc_off(&cur, (size_t)d * d);
        } else if (mk == MIX_GATED_GQA || mk == MIX_SWA) {
            lo->wq = alloc_off(&cur, (size_t)d * d);
            lo->wk = alloc_off(&cur, (size_t)kv_dim * d);
            lo->wv = alloc_off(&cur, (size_t)kv_dim * d);
            lo->wg_out = alloc_off(&cur, (size_t)d * d);
            lo->wo = alloc_off(&cur, (size_t)d * d);
            lo->q_norm = alloc_off(&cur, hd);
            lo->k_norm = alloc_off(&cur, hd);
        } else if (mk == MIX_MLA) {
            lo->wq = alloc_off(&cur, (size_t)d * d);
            lo->w_dkv = alloc_off(&cur, (size_t)dc * d);
            lo->kv_norm = alloc_off(&cur, dc);
            lo->w_uk = alloc_off(&cur, (size_t)d * dc);
            lo->w_uv = alloc_off(&cur, (size_t)d * dc);
            lo->wg_out = alloc_off(&cur, (size_t)d * d);
            lo->wo = alloc_off(&cur, (size_t)d * d);
            lo->q_norm = alloc_off(&cur, hd);
            lo->k_norm = alloc_off(&cur, hd);
        } else {
            uint32_t k_dim = (mk == MIX_DPROD2) ? (2u * d) : d;
            uint32_t a_dim = (mk == MIX_KDA) ? d : H;
            uint32_t b_dim = (mk == MIX_DPROD2) ? (2u * H) : H;
            lo->wq = alloc_off(&cur, (size_t)d * d);
            lo->wk = alloc_off(&cur, (size_t)k_dim * d);
            lo->wv = alloc_off(&cur, (size_t)k_dim * d);
            lo->wa = alloc_off(&cur, (size_t)a_dim * d);
            lo->ba = alloc_off(&cur, a_dim);
            lo->wb = alloc_off(&cur, (size_t)b_dim * d);
            lo->bb = alloc_off(&cur, b_dim);
            if (mk == MIX_WEDGE) lo->wedge_lam = alloc_off(&cur, H);
            lo->o_norm = alloc_off(&cur, hd);
            lo->wg_out = alloc_off(&cur, (size_t)d * d);
            lo->wo = alloc_off(&cur, (size_t)d * d);
        }
        active_non_emb += (cur - l_start);

        lo->norm2 = alloc_off(&cur, d);
        active_non_emb += d;
        if (!m->cfg.use_moe) {
            lo->w_gate = alloc_off(&cur, (size_t)cfg->ff * d);
            lo->w_up   = alloc_off(&cur, (size_t)cfg->ff * d);
            lo->w_down = alloc_off(&cur, (size_t)d * cfg->ff);
            active_non_emb += 3u * (size_t)cfg->ff * d;
        } else {
            uint32_t E = cfg->moe_experts, de = cfg->moe_d_exp;
            lo->w_gate = alloc_off(&cur, (size_t)de * d);
            lo->w_up   = alloc_off(&cur, (size_t)de * d);
            lo->w_down = alloc_off(&cur, (size_t)d * de);
            lo->moe_router = alloc_off(&cur, (size_t)E * d);
            lo->moe_egate  = alloc_off(&cur, (size_t)E * de * d);
            lo->moe_eup    = alloc_off(&cur, (size_t)E * de * d);
            lo->moe_edown  = alloc_off(&cur, (size_t)E * d * de);
            active_non_emb += (size_t)E * d + (1u + cfg->moe_topk) * 3u * (size_t)de * d;
        }
    }
    m->off_final_n = alloc_off(&cur, d);
    active_non_emb += d;
    m->n_params = cur;
    m->n_non_embed_params = cur - m->n_embed_params;
    m->n_active_params = m->n_embed_params + active_non_emb;

    m->params = (float *)calloc(m->n_params, sizeof(float));
    m->grads  = (float *)calloc(m->n_params, sizeof(float));
    if (!m->params || !m->grads) return 0;

    if (!m->cfg.use_f16c_opt) {
        m->m1 = (float *)calloc(m->n_params, sizeof(float));
        m->m2 = (float *)calloc(m->n_params, sizeof(float));
    } else {
        size_t nb = bcir_asm_f16c_blocks(m->n_params);
        m->m1_q = (uint16_t *)calloc(m->n_params, sizeof(uint16_t));
        m->m2_q = (uint16_t *)calloc(m->n_params, sizeof(uint16_t));
        m->m1_s = (float *)malloc(nb * sizeof(float));
        m->m2_s = (float *)malloc(nb * sizeof(float));
        for (size_t i = 0; i < nb; ++i) { m->m1_s[i] = 1.0f; m->m2_s[i] = 1.0f; }
    }
    if (m->cfg.use_moe) {
        m->moe_bias = (float *)calloc((size_t)cfg->layers * cfg->moe_experts, sizeof(float));
        m->moe_load_ema = (double *)calloc((size_t)cfg->layers * cfg->moe_experts, sizeof(double));
        for (size_t i = 0; i < (size_t)cfg->layers * cfg->moe_experts; ++i)
            m->moe_load_ema[i] = (double)cfg->moe_topk / (double)cfg->moe_experts;
    }

    /* Standard GPT/Llama scaled initialization */
    uint64_t rng = 0x517cc1b727220a95ULL ^ ((uint64_t)seed * 0x9e3779b97f4a7c15ULL);
    float std_base = 0.02f;
    float std_res  = std_base / sqrtf(2.0f * (float)cfg->layers);
    for (size_t i = 0; i < m->n_params; ++i) m->params[i] = rng_normal(&rng) * std_base;

    /* Set norms to 1.0, residual outputs scaled, gate biases & short_conv/mHC cleanly initialized */
    for (uint32_t j = 0; j < d; ++j) m->params[m->off_final_n + j] = 1.0f;
    for (uint32_t l = 0; l < cfg->layers; ++l) {
        const bcir_layer_off *lo = &m->lo[l];
        bcir_mixer_kind mk = lo->mix;
        for (uint32_t j = 0; j < d; ++j) { m->params[lo->norm1 + j] = 1.0f; m->params[lo->norm2 + j] = 1.0f; }
        if (mk >= MIX_GDN2) {
            /* Short causal conv4 initialized with active tap-0 & tap-1 so key_{t-1} + val_t bind immediately */
            for (uint32_t j = 0; j < d; ++j) {
                m->params[lo->canon_w + j * 4u + 0u] = 0.7f;
                m->params[lo->canon_w + j * 4u + 1u] = 0.3f;
                m->params[lo->canon_w + j * 4u + 2u] = 0.0f;
                m->params[lo->canon_w + j * 4u + 3u] = 0.0f;
            }
            for (uint32_t j = 0; j < hd; ++j) m->params[lo->o_norm + j] = 1.0f;
        }
        if (m->cfg.use_mhc) {
            m->params[lo->mhc_logit + 0u] = 1.5f; /* p ~ 0.82 self-stream preservation */
            m->params[lo->mhc_logit + 1u] = 1.5f;
        }
        if (mk == MIX_GATED_GQA || mk == MIX_SWA || mk == MIX_MLA) {
            for (uint32_t j = 0; j < hd; ++j) { m->params[lo->q_norm + j] = 1.0f; m->params[lo->k_norm + j] = 1.0f; }
        }
        if (mk == MIX_MLA) {
            for (uint32_t j = 0; j < dc; ++j) m->params[lo->kv_norm + j] = 1.0f;
        }
        if (mk >= MIX_GDN2) {
            uint32_t a_dim = (mk == MIX_KDA) ? d : H;
            uint32_t b_dim = (mk == MIX_DPROD2) ? (2u * H) : H;
            for (uint32_t j = 0; j < a_dim; ++j) m->params[lo->ba + j] = 2.0f; /* alpha ~ 0.88 */
            for (uint32_t j = 0; j < b_dim; ++j) m->params[lo->bb + j] = 0.0f; /* beta ~ 0.50 */
            if (mk == MIX_WEDGE) {
                for (uint32_t j = 0; j < H; ++j) m->params[lo->wedge_lam + j] = 0.5f;
            }
        }
        /* Residual projection scaling (Wo and W_down) */
        for (size_t i = 0; i < (size_t)d * d; ++i) m->params[lo->wo + i] *= (std_res / std_base);
        if (!m->cfg.use_moe) {
            for (size_t i = 0; i < (size_t)d * cfg->ff; ++i) m->params[lo->w_down + i] *= (std_res / std_base);
        } else {
            for (size_t i = 0; i < (size_t)d * cfg->moe_d_exp; ++i) m->params[lo->w_down + i] *= (std_res / std_base);
            for (size_t i = 0; i < (size_t)cfg->moe_experts * d * cfg->moe_d_exp; ++i)
                m->params[lo->moe_edown + i] *= (std_res / std_base);
        }
    }
    return 1;
}

void bcir_model_free(bcir_model *m) {
    free(m->lo); free(m->params); free(m->grads);
    free(m->m1); free(m->m2);
    free(m->m1_q); free(m->m1_s); free(m->m2_q); free(m->m2_s);
    free(m->moe_bias); free(m->moe_load_ema);
    memset(m, 0, sizeof(*m));
}

int bcir_model_save(const bcir_model *m, const char *path) {
    FILE *f = fopen(path, "wb");
    if (!f) return 0;
    uint32_t magic = 0x42434952u; /* "BCIR" */
    fwrite(&magic, 4, 1, f);
    fwrite(&m->cfg, sizeof(m->cfg), 1, f);
    fwrite(&m->n_params, sizeof(size_t), 1, f);
    fwrite(&m->step, sizeof(uint64_t), 1, f);
    fwrite(m->params, sizeof(float), m->n_params, f);
    if (m->cfg.use_moe) {
        fwrite(m->moe_bias, sizeof(float), (size_t)m->cfg.layers * m->cfg.moe_experts, f);
    }
    fclose(f);
    return 1;
}

int bcir_model_load(bcir_model *m, const char *path, bcir_tensor_pool *pool) {
    FILE *f = fopen(path, "rb");
    if (!f) return 0;
    uint32_t magic = 0;
    bcir_model_cfg cfg;
    size_t np = 0;
    uint64_t st = 0;
    if (fread(&magic, 4, 1, f) != 1 || magic != 0x42434952u ||
        fread(&cfg, sizeof(cfg), 1, f) != 1 ||
        fread(&np, sizeof(size_t), 1, f) != 1 ||
        fread(&st, sizeof(uint64_t), 1, f) != 1) { fclose(f); return 0; }
    if (!bcir_model_init(m, &cfg, 1u, pool) || m->n_params != np) { fclose(f); return 0; }
    m->step = st;
    if (fread(m->params, sizeof(float), np, f) != np) { fclose(f); return 0; }
    if (cfg.use_moe) {
        if (fread(m->moe_bias, sizeof(float), (size_t)cfg.layers * cfg.moe_experts, f) != (size_t)cfg.layers * cfg.moe_experts) {
            fclose(f); return 0;
        }
    }
    fclose(f);
    return 1;
}

/* ============================================================================
 * Activation Cache Allocation & Full Model Forward / Backward
 * ============================================================================ */
typedef struct {
    uint32_t B, T;
    bcir_layer_cache *lc;
    float *final_x;
    float *final_xn;
    float *logits;
} bcir_act_buf;

static bcir_act_buf *alloc_acts(const bcir_model *m, uint32_t B, uint32_t T, int training) {
    bcir_act_buf *ab = (bcir_act_buf *)calloc(1, sizeof(bcir_act_buf));
    ab->B = B; ab->T = T;
    size_t N = (size_t)B * T;
    uint32_t d = m->cfg.d, H = m->cfg.heads, H_kv = m->cfg.kv_heads, hd = m->cfg.hd;
    ab->lc = (bcir_layer_cache *)calloc(m->cfg.layers, sizeof(bcir_layer_cache));
    for (uint32_t l = 0; l < m->cfg.layers; ++l) {
        bcir_layer_cache *c = &ab->lc[l];
        bcir_mixer_kind mk = m->lo[l].mix;
        c->x_in = (float *)calloc(N * d, 4u);
        if (m->cfg.use_mhc) {
            c->x_in_s1 = (float *)calloc(N * d, 4u);
            c->x_mix_in = (float *)calloc(N * d, 4u);
            c->h_mid_s1 = (float *)calloc(N * d, 4u);
        }
        c->xn = (float *)calloc(N * d, 4u);
        if (mk >= MIX_GDN2) {
            c->xc = (float *)calloc(N * d, 4u);
            c->o_inv = (float *)calloc(N * H, 4u);
            c->mix_normed = (float *)calloc(N * d, 4u);
        }
        uint32_t k_dim = (mk == MIX_GQA || mk == MIX_GATED_GQA || mk == MIX_SWA) ? (H_kv * hd)
                        : ((mk == MIX_DPROD2) ? (2u * d) : d);
        uint32_t k_heads = (mk == MIX_GQA || mk == MIX_GATED_GQA || mk == MIX_SWA) ? H_kv
                        : ((mk == MIX_DPROD2) ? (2u * H) : H);
        c->q = (float *)calloc(N * d, 4u);
        c->k = (float *)calloc(N * k_dim, 4u);
        c->v = (float *)calloc(N * k_dim, 4u);
        if (mk != MIX_GQA) {
            c->q_normed = (float *)calloc(N * d, 4u);
            c->k_normed = (float *)calloc(N * k_dim, 4u);
            c->q_inv = (float *)calloc(N * H, 4u);
            c->k_inv = (float *)calloc(N * k_heads, 4u);
            c->out_gate = (float *)calloc(N * d, 4u);
            c->mix_post_gate = (float *)calloc(N * d, 4u);
        }
        if (mk == MIX_MLA) {
            c->c_kv_raw = (float *)calloc(N * m->cfg.mla_dc, 4u);
            c->c_kv = (float *)calloc(N * m->cfg.mla_dc, 4u);
        }
        if (mk == MIX_GQA || mk == MIX_GATED_GQA || mk == MIX_SWA || mk == MIX_MLA) {
            c->attn_probs = (float *)calloc((size_t)B * H * T * T, 4u);
        } else {
            uint32_t a_dim = (mk == MIX_KDA) ? d : H;
            uint32_t b_dim = (mk == MIX_DPROD2) ? (2u * H) : H;
            c->a_gate = (float *)calloc(N * a_dim, 4u);
            c->b_gate = (float *)calloc(N * b_dim, 4u);
            if (training) {
                c->lin_states = (float *)calloc((size_t)B * T * H * hd * hd, 4u);
                if (mk == MIX_DPROD2) c->lin_states2 = (float *)calloc((size_t)B * T * H * hd * hd, 4u);
            }
        }
        c->mix_pre_gate = (float *)calloc(N * d, 4u);
        c->h_mid = (float *)calloc(N * d, 4u);
        c->fn = (float *)calloc(N * d, 4u);
        uint32_t ffw = m->cfg.use_moe ? m->cfg.moe_d_exp : m->cfg.ff;
        c->ff_gate = (float *)calloc(N * ffw, 4u);
        c->ff_up   = (float *)calloc(N * ffw, 4u);
        c->ff_hid  = (float *)calloc(N * ffw, 4u);
        if (m->cfg.use_moe) {
            uint32_t tk = m->cfg.moe_topk, de = m->cfg.moe_d_exp;
            c->moe_probs = (float *)calloc(N * tk, 4u);
            c->moe_idx   = (int32_t *)calloc(N * tk, sizeof(int32_t));
            c->moe_eg    = (float *)calloc(N * tk * de, 4u);
            c->moe_eu    = (float *)calloc(N * tk * de, 4u);
            c->moe_eh    = (float *)calloc(N * tk * de, 4u);
        }
    }
    ab->final_x  = (float *)calloc(N * d, 4u);
    ab->final_xn = (float *)calloc(N * d, 4u);
    ab->logits   = (float *)calloc(N * m->cfg.vocab, 4u);
    return ab;
}

static void free_acts(bcir_act_buf *ab, uint32_t layers) {
    if (!ab) return;
    for (uint32_t l = 0; l < layers; ++l) {
        bcir_layer_cache *c = &ab->lc[l];
        free(c->x_in); free(c->x_in_s1); free(c->x_mix_in); free(c->xn); free(c->xc);
        free(c->q); free(c->k); free(c->v); free(c->q_normed); free(c->k_normed);
        free(c->q_inv); free(c->k_inv); free(c->o_inv); free(c->a_gate); free(c->b_gate);
        free(c->out_gate); free(c->c_kv_raw); free(c->c_kv);
        free(c->attn_probs); free(c->lin_states); free(c->lin_states2);
        free(c->mix_pre_gate); free(c->mix_normed); free(c->mix_post_gate);
        free(c->h_mid); free(c->h_mid_s1); free(c->fn);
        free(c->ff_gate); free(c->ff_up); free(c->ff_hid);
        free(c->moe_probs); free(c->moe_idx); free(c->moe_eg); free(c->moe_eu); free(c->moe_eh);
    }
    free(ab->lc); free(ab->final_x); free(ab->final_xn); free(ab->logits);
    free(ab);
}

/* Forward + optional exact masked causal CE loss + optional exact analytical backward.
 * If mask != NULL, CE is averaged ONLY over positions where mask[i] != 0 (R0 recall training!). */
static double model_forward_backward(bcir_model *m, bcir_act_buf *ab,
                                     const uint32_t *tokens, const uint32_t *targets,
                                     const uint8_t *mask, uint32_t B, uint32_t T,
                                     int do_backward, int update_moe_bias,
                                     double *out_act_rms) {
    const bcir_model_cfg *cfg = &m->cfg;
    const float *P = m->params;
    float *G = m->grads;
    size_t N = (size_t)B * T;
    uint32_t d = cfg->d, V = cfg->vocab;

    float *x_cur = (float *)malloc(N * d * 4u);
    float *x_s1  = cfg->use_mhc ? (float *)malloc(N * d * 4u) : NULL;
    float *tmp_o = (float *)malloc(N * d * 4u);

    /* Token embedding lookup */
    for (size_t i = 0; i < N; ++i) {
        memcpy(x_cur + i * d, P + m->off_emb + (size_t)tokens[i] * d, d * 4u);
        if (cfg->use_mhc) memcpy(x_s1 + i * d, x_cur + i * d, d * 4u);
    }

    for (uint32_t l = 0; l < cfg->layers; ++l) {
        bcir_layer_cache *c = &ab->lc[l];
        const bcir_layer_off *lo = &m->lo[l];
        memcpy(c->x_in, x_cur, N * d * 4u);
        if (cfg->use_mhc) {
            memcpy(c->x_in_s1, x_s1, N * d * 4u);
            /* 2-Stream mHC doubly-stochastic Birkhoff mixing: p = sigmoid(logit0) */
            float p = sigm_f(P[lo->mhc_logit + 0u]), q = 1.0f - p;
            for (size_t i = 0; i < N * d; ++i) {
                float a = c->x_in[i], b = c->x_in_s1[i];
                c->x_mix_in[i] = p * a + q * b;
                c->h_mid_s1[i] = q * a + p * b;
            }
            bcir_asm_avx2_rmsnorm_fwd_pool(m->pool, N, d, cfg->rms_eps, c->x_mix_in, P + lo->norm1, c->xn);
        } else {
            bcir_asm_avx2_rmsnorm_fwd_pool(m->pool, N, d, cfg->rms_eps, c->x_in, P + lo->norm1, c->xn);
        }

        bcir_mixer_forward(m, l, c, c->xn, tmp_o, B, T, do_backward);

        if (cfg->use_mhc) {
            for (size_t i = 0; i < N * d; ++i) c->h_mid[i] = c->x_mix_in[i] + tmp_o[i];
            float p2 = sigm_f(P[lo->mhc_logit + 1u]), q2 = 1.0f - p2;
            for (size_t i = 0; i < N * d; ++i) {
                float a = c->h_mid[i], b = c->h_mid_s1[i];
                x_cur[i] = p2 * a + q2 * b;
                x_s1[i]  = q2 * a + p2 * b;
            }
            bcir_asm_avx2_rmsnorm_fwd_pool(m->pool, N, d, cfg->rms_eps, x_cur, P + lo->norm2, c->fn);
        } else {
            for (size_t i = 0; i < N * d; ++i) c->h_mid[i] = c->x_in[i] + tmp_o[i];
            bcir_asm_avx2_rmsnorm_fwd_pool(m->pool, N, d, cfg->rms_eps, c->h_mid, P + lo->norm2, c->fn);
        }

        if (!cfg->use_moe) {
            /* Fused Haswell-EP L1-hot SwiGLU Dual-Projection! */
            bcir_asm_avx2_fused_swiglu_proj_fwd_pool(m->pool, N, d, cfg->ff, c->fn,
                P + lo->w_gate, P + lo->w_up, c->ff_gate, c->ff_up, c->ff_hid);
            bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, cfg->ff, 1.0f, c->ff_hid, P + lo->w_down, 0.0f, tmp_o);
        } else {
            /* 1 Shared Expert + E Routed Top-K with Auxiliary-Loss-Free Bias Balancing (2408.15664) */
            uint32_t E = cfg->moe_experts, tk = cfg->moe_topk, de = cfg->moe_d_exp;
            bcir_asm_avx2_fused_swiglu_proj_fwd_pool(m->pool, N, d, de, c->fn,
                P + lo->w_gate, P + lo->w_up, c->ff_gate, c->ff_up, c->ff_hid);
            bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, de, 1.0f, c->ff_hid, P + lo->w_down, 0.0f, tmp_o);

            float *rlog = (float *)malloc(N * E * 4u);
            bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, E, d, 1.0f, c->fn, P + lo->moe_router, 0.0f, rlog);
            const float *bias = m->moe_bias + (size_t)l * E;
            double counts[32]; memset(counts, 0, sizeof(counts));

            /* Select top-k using (rlog + bias), compute weights using unbiased softmax(rlog_topk) */
            for (size_t n = 0; n < N; ++n) {
                const float *rn = rlog + n * E;
                int best_idx[4] = {0, 0, 0, 0};
                float best_sc[4] = {-1e30f, -1e30f, -1e30f, -1e30f};
                for (uint32_t e = 0; e < E; ++e) {
                    float sc = rn[e] + bias[e];
                    for (uint32_t k = 0; k < tk; ++k) {
                        if (sc > best_sc[k]) {
                            for (uint32_t s = tk - 1u; s > k; --s) {
                                best_sc[s] = best_sc[s - 1u]; best_idx[s] = best_idx[s - 1u];
                            }
                            best_sc[k] = sc; best_idx[k] = (int)e; break;
                        }
                    }
                }
                float mx = -1e30f;
                for (uint32_t k = 0; k < tk; ++k) if (rn[best_idx[k]] > mx) mx = rn[best_idx[k]];
                float sm = 0.0f;
                for (uint32_t k = 0; k < tk; ++k) {
                    c->moe_idx[n * tk + k] = best_idx[k];
                    float ex = expf(rn[best_idx[k]] - mx);
                    c->moe_probs[n * tk + k] = ex;
                    sm += ex;
                    counts[best_idx[k]] += 1.0;
                }
                for (uint32_t k = 0; k < tk; ++k) c->moe_probs[n * tk + k] /= sm;
            }
            free(rlog);

            /* Batched expert forward (groups tokens by expert -> dense AVX2 GEMM per expert!) */
            size_t *e_cnt = (size_t *)calloc(E, sizeof(size_t));
            for (size_t i = 0; i < N * tk; ++i) e_cnt[c->moe_idx[i]]++;
            size_t *e_off = (size_t *)calloc(E + 1u, sizeof(size_t));
            for (uint32_t e = 0; e < E; ++e) e_off[e + 1u] = e_off[e] + e_cnt[e];
            size_t *e_tok = (size_t *)malloc(N * tk * sizeof(size_t));
            size_t *e_slot = (size_t *)malloc(N * tk * sizeof(size_t));
            size_t *e_cur = (size_t *)calloc(E, sizeof(size_t));
            for (size_t n = 0; n < N; ++n) {
                for (uint32_t k = 0; k < tk; ++k) {
                    int e = c->moe_idx[n * tk + k];
                    size_t pos = e_off[e] + e_cur[e]++;
                    e_tok[pos] = n; e_slot[pos] = n * tk + k;
                }
            }
            for (uint32_t e = 0; e < E; ++e) {
                size_t cnt = e_cnt[e];
                if (cnt == 0u) continue;
                float *ex_in = (float *)malloc(cnt * d * 4u);
                float *ex_g  = (float *)malloc(cnt * de * 4u);
                float *ex_u  = (float *)malloc(cnt * de * 4u);
                float *ex_h  = (float *)malloc(cnt * de * 4u);
                float *ex_o  = (float *)malloc(cnt * d * 4u);
                for (size_t r = 0; r < cnt; ++r)
                    memcpy(ex_in + r * d, c->fn + e_tok[e_off[e] + r] * d, d * 4u);
                const float *wg = P + lo->moe_egate + (size_t)e * de * d;
                const float *wu = P + lo->moe_eup   + (size_t)e * de * d;
                const float *wd = P + lo->moe_edown + (size_t)e * d * de;
                bcir_asm_avx2_fused_swiglu_proj_fwd_pool(m->pool, cnt, d, de, ex_in, wg, wu, ex_g, ex_u, ex_h);
                bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, cnt, d, de, 1.0f, ex_h, wd, 0.0f, ex_o);
                for (size_t r = 0; r < cnt; ++r) {
                    size_t n = e_tok[e_off[e] + r];
                    size_t sl = e_slot[e_off[e] + r];
                    float pr = c->moe_probs[sl];
                    memcpy(c->moe_eg + sl * de, ex_g + r * de, de * 4u);
                    memcpy(c->moe_eu + sl * de, ex_u + r * de, de * 4u);
                    memcpy(c->moe_eh + sl * de, ex_h + r * de, de * 4u);
                    float *dst = tmp_o + n * d;
                    const float *src = ex_o + r * d;
                    for (uint32_t j = 0; j < d; ++j) dst[j] += pr * src[j];
                }
                free(ex_in); free(ex_g); free(ex_u); free(ex_h); free(ex_o);
            }
            if (update_moe_bias) {
                float *wb = m->moe_bias + (size_t)l * E;
                double *ema = m->moe_load_ema + (size_t)l * E;
                double target = (double)tk / (double)E;
                for (uint32_t e = 0; e < E; ++e) {
                    double frac = counts[e] / (double)N;
                    ema[e] = 0.95 * ema[e] + 0.05 * frac;
                    if (frac < target) wb[e] += 0.002f;
                    else if (frac > target) wb[e] -= 0.002f;
                }
            }
            free(e_cnt); free(e_off); free(e_tok); free(e_slot); free(e_cur);
        }

        if (cfg->use_mhc) {
            for (size_t i = 0; i < N * d; ++i) x_cur[i] = x_cur[i] + tmp_o[i];
        } else {
            for (size_t i = 0; i < N * d; ++i) x_cur[i] = c->h_mid[i] + tmp_o[i];
        }
    }

    if (cfg->use_mhc) {
        for (size_t i = 0; i < N * d; ++i) ab->final_x[i] = 0.5f * (x_cur[i] + x_s1[i]);
    } else {
        memcpy(ab->final_x, x_cur, N * d * 4u);
    }
    if (out_act_rms) {
        double ss = 0.0;
        for (size_t i = 0; i < N * d; ++i) ss += (double)ab->final_x[i] * (double)ab->final_x[i];
        *out_act_rms = sqrt(ss / (double)(N * d));
    }

    bcir_asm_avx2_rmsnorm_fwd_pool(m->pool, N, d, cfg->rms_eps, ab->final_x, P + m->off_final_n, ab->final_xn);
    bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, V, d, 1.0f, ab->final_xn, P + m->off_emb, 0.0f, ab->logits);

    double loss = 0.0;
    size_t n_valid = 0;
    if (targets) {
        for (size_t i = 0; i < N; ++i) if (!mask || mask[i]) n_valid++;
        double inv_valid = (n_valid > 0u) ? (1.0 / (double)n_valid) : 0.0;
        float *dlogits = do_backward ? (float *)calloc(N * V, 4u) : NULL;
        for (size_t i = 0; i < N; ++i) {
            if (mask && !mask[i]) continue;
            const float *lg = ab->logits + i * V;
            float mx = lg[0];
            for (uint32_t v = 1; v < V; ++v) if (lg[v] > mx) mx = lg[v];
            double sm = 0.0;
            for (uint32_t v = 0; v < V; ++v) sm += exp((double)lg[v] - (double)mx);
            double lse = (double)mx + log(sm);
            uint32_t tgt = targets[i];
            loss += lse - (double)lg[tgt];
            if (do_backward) {
                float *dl = dlogits + i * V;
                for (uint32_t v = 0; v < V; ++v) {
                    double pr = exp((double)lg[v] - lse);
                    if (v == tgt) pr -= 1.0;
                    dl[v] = (float)(pr * inv_valid);
                }
            }
        }
        loss *= inv_valid;

        if (do_backward) {
            memset(G, 0, m->n_params * 4u);
            float *dx_cur = (float *)calloc(N * d, 4u);
            float *dx_s1  = cfg->use_mhc ? (float *)calloc(N * d, 4u) : NULL;
            float *df_xn  = (float *)calloc(N * d, 4u);
            /* LM head backward (tied with off_emb) */
            bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, V, 1.0f, dlogits, P + m->off_emb, 0.0f, df_xn);
            bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, V, d, N, 1.0f, dlogits, ab->final_xn, 1.0f, G + m->off_emb);
            free(dlogits);

            float *df_x = (float *)calloc(N * d, 4u);
            bcir_rms_bwd_exact(ab->final_x, P + m->off_final_n, df_xn, df_x, G + m->off_final_n, N, d, cfg->rms_eps);
            free(df_xn);

            if (cfg->use_mhc) {
                for (size_t i = 0; i < N * d; ++i) { dx_cur[i] = 0.5f * df_x[i]; dx_s1[i] = 0.5f * df_x[i]; }
            } else {
                memcpy(dx_cur, df_x, N * d * 4u);
            }
            free(df_x);

            for (int l = (int)cfg->layers - 1; l >= 0; --l) {
                const bcir_layer_cache *c = &ab->lc[l];
                const bcir_layer_off *lo = &m->lo[l];
                /* Backward through FFN/MoE */
                float *dfn = (float *)calloc(N * d, 4u);
                if (!cfg->use_moe) {
                    float *dhid = (float *)malloc(N * cfg->ff * 4u);
                    float *dg   = (float *)malloc(N * cfg->ff * 4u);
                    float *du   = (float *)malloc(N * cfg->ff * 4u);
                    bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, cfg->ff, d, 1.0f, dx_cur, P + lo->w_down, 0.0f, dhid);
                    bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, d, cfg->ff, N, 1.0f, dx_cur, c->ff_hid, 1.0f, G + lo->w_down);
                    bcir_asm_avx2_swiglu_bwd_pool(m->pool, N * cfg->ff, c->ff_gate, c->ff_up, dhid, dg, du);
                    bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, cfg->ff, 1.0f, dg, P + lo->w_gate, 1.0f, dfn);
                    bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, cfg->ff, d, N, 1.0f, dg, c->fn, 1.0f, G + lo->w_gate);
                    bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, cfg->ff, 1.0f, du, P + lo->w_up, 1.0f, dfn);
                    bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, cfg->ff, d, N, 1.0f, du, c->fn, 1.0f, G + lo->w_up);
                    free(dhid); free(dg); free(du);
                } else {
                    uint32_t E = cfg->moe_experts, tk = cfg->moe_topk, de = cfg->moe_d_exp;
                    /* Shared expert backward */
                    float *dhid = (float *)malloc(N * de * 4u);
                    float *dg   = (float *)malloc(N * de * 4u);
                    float *du   = (float *)malloc(N * de * 4u);
                    bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, de, d, 1.0f, dx_cur, P + lo->w_down, 0.0f, dhid);
                    bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, d, de, N, 1.0f, dx_cur, c->ff_hid, 1.0f, G + lo->w_down);
                    bcir_asm_avx2_swiglu_bwd_pool(m->pool, N * de, c->ff_gate, c->ff_up, dhid, dg, du);
                    bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, de, 1.0f, dg, P + lo->w_gate, 1.0f, dfn);
                    bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, de, d, N, 1.0f, dg, c->fn, 1.0f, G + lo->w_gate);
                    bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, de, 1.0f, du, P + lo->w_up, 1.0f, dfn);
                    bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, de, d, N, 1.0f, du, c->fn, 1.0f, G + lo->w_up);
                    free(dhid); free(dg); free(du);

                    /* Routed experts backward + exact top-k softmax router gradient */
                    float *dprobs = (float *)calloc(N * tk, 4u);
                    size_t *e_cnt = (size_t *)calloc(E, sizeof(size_t));
                    for (size_t i = 0; i < N * tk; ++i) e_cnt[c->moe_idx[i]]++;
                    size_t *e_off = (size_t *)calloc(E + 1u, sizeof(size_t));
                    for (uint32_t e = 0; e < E; ++e) e_off[e + 1u] = e_off[e] + e_cnt[e];
                    size_t *e_tok = (size_t *)malloc(N * tk * sizeof(size_t));
                    size_t *e_slot = (size_t *)malloc(N * tk * sizeof(size_t));
                    size_t *e_cur = (size_t *)calloc(E, sizeof(size_t));
                    for (size_t n = 0; n < N; ++n) {
                        for (uint32_t k = 0; k < tk; ++k) {
                            int e = c->moe_idx[n * tk + k];
                            size_t pos = e_off[e] + e_cur[e]++;
                            e_tok[pos] = n; e_slot[pos] = n * tk + k;
                        }
                    }
                    for (uint32_t e = 0; e < E; ++e) {
                        size_t cnt = e_cnt[e];
                        if (cnt == 0u) continue;
                        float *ex_fn = (float *)malloc(cnt * d * 4u);
                        float *ex_do = (float *)malloc(cnt * d * 4u);
                        float *ex_eg = (float *)malloc(cnt * de * 4u);
                        float *ex_eu = (float *)malloc(cnt * de * 4u);
                        float *ex_eh = (float *)malloc(cnt * de * 4u);
                        float *ex_o  = (float *)malloc(cnt * d * 4u);
                        const float *wg = P + lo->moe_egate + (size_t)e * de * d;
                        const float *wu = P + lo->moe_eup   + (size_t)e * de * d;
                        const float *wd = P + lo->moe_edown + (size_t)e * d * de;
                        for (size_t r = 0; r < cnt; ++r) {
                            size_t n = e_tok[e_off[e] + r], sl = e_slot[e_off[e] + r];
                            memcpy(ex_fn + r * d, c->fn + n * d, d * 4u);
                            memcpy(ex_eg + r * de, c->moe_eg + sl * de, de * 4u);
                            memcpy(ex_eu + r * de, c->moe_eu + sl * de, de * 4u);
                            memcpy(ex_eh + r * de, c->moe_eh + sl * de, de * 4u);
                        }
                        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, cnt, d, de, 1.0f, ex_eh, wd, 0.0f, ex_o);
                        for (size_t r = 0; r < cnt; ++r) {
                            size_t n = e_tok[e_off[e] + r], sl = e_slot[e_off[e] + r];
                            float pr = c->moe_probs[sl];
                            const float *dy = dx_cur + n * d;
                            double dp_acc = 0.0;
                            for (uint32_t j = 0; j < d; ++j) {
                                dp_acc += (double)dy[j] * (double)ex_o[r * d + j];
                                ex_do[r * d + j] = pr * dy[j];
                            }
                            dprobs[sl] = (float)dp_acc;
                        }
                        float *ex_dh = (float *)malloc(cnt * de * 4u);
                        float *ex_dg = (float *)malloc(cnt * de * 4u);
                        float *ex_du = (float *)malloc(cnt * de * 4u);
                        float *ex_dfn = (float *)calloc(cnt * d, 4u);
                        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, cnt, de, d, 1.0f, ex_do, wd, 0.0f, ex_dh);
                        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, d, de, cnt, 1.0f, ex_do, ex_eh, 1.0f,
                                                     G + lo->moe_edown + (size_t)e * d * de);
                        bcir_asm_avx2_swiglu_bwd_pool(m->pool, cnt * de, ex_eg, ex_eu, ex_dh, ex_dg, ex_du);
                        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, cnt, d, de, 1.0f, ex_dg, wg, 1.0f, ex_dfn);
                        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, de, d, cnt, 1.0f, ex_dg, ex_fn, 1.0f,
                                                     G + lo->moe_egate + (size_t)e * de * d);
                        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, cnt, d, de, 1.0f, ex_du, wu, 1.0f, ex_dfn);
                        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, de, d, cnt, 1.0f, ex_du, ex_fn, 1.0f,
                                                     G + lo->moe_eup + (size_t)e * de * d);
                        for (size_t r = 0; r < cnt; ++r) {
                            size_t n = e_tok[e_off[e] + r];
                            for (uint32_t j = 0; j < d; ++j) dfn[n * d + j] += ex_dfn[r * d + j];
                        }
                        free(ex_fn); free(ex_do); free(ex_eg); free(ex_eu); free(ex_eh);
                        free(ex_o); free(ex_dh); free(ex_dg); free(ex_du); free(ex_dfn);
                    }
                    float *drlog = (float *)calloc(N * E, 4u);
                    for (size_t n = 0; n < N; ++n) {
                        double p_dp = 0.0;
                        for (uint32_t k = 0; k < tk; ++k)
                            p_dp += (double)c->moe_probs[n * tk + k] * (double)dprobs[n * tk + k];
                        for (uint32_t k = 0; k < tk; ++k) {
                            int e = c->moe_idx[n * tk + k];
                            drlog[n * E + e] += c->moe_probs[n * tk + k] * (dprobs[n * tk + k] - (float)p_dp);
                        }
                    }
                    bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, E, 1.0f, drlog, P + lo->moe_router, 1.0f, dfn);
                    bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, E, d, N, 1.0f, drlog, c->fn, 1.0f, G + lo->moe_router);
                    free(drlog); free(dprobs); free(e_cnt); free(e_off); free(e_tok); free(e_slot); free(e_cur);
                }

                /* Backward through RMSNorm2 + residual (+ mHC2 if H1) */
                float *dh_mid = (float *)calloc(N * d, 4u);
                float *dh_s1  = cfg->use_mhc ? (float *)calloc(N * d, 4u) : NULL;
                if (cfg->use_mhc) {
                    float p2 = sigm_f(P[lo->mhc_logit + 1u]), q2 = 1.0f - p2;
                    /* Reconstruct x_pre_ffn = p2*h_mid + q2*h_mid_s1 */
                    float *x_pre_ff = (float *)malloc(N * d * 4u);
                    for (size_t i = 0; i < N * d; ++i) x_pre_ff[i] = p2 * c->h_mid[i] + q2 * c->h_mid_s1[i];
                    float *dx_pre = (float *)malloc(N * d * 4u);
                    memcpy(dx_pre, dx_cur, N * d * 4u);
                    bcir_rms_bwd_exact(x_pre_ff, P + lo->norm2, dfn, dx_pre, G + lo->norm2, N, d, cfg->rms_eps);
                    free(x_pre_ff);
                    double dp2 = 0.0;
                    for (size_t i = 0; i < N * d; ++i) {
                        float g0 = dx_pre[i], g1 = dx_s1[i];
                        float a = c->h_mid[i], b = c->h_mid_s1[i];
                        dh_mid[i] = p2 * g0 + q2 * g1;
                        dh_s1[i]  = q2 * g0 + p2 * g1;
                        dp2 += (double)g0 * (double)(a - b) + (double)g1 * (double)(b - a);
                    }
                    G[lo->mhc_logit + 1u] += (float)(dp2 * (double)p2 * (1.0 - (double)p2));
                    free(dx_pre);
                } else {
                    memcpy(dh_mid, dx_cur, N * d * 4u);
                    bcir_rms_bwd_exact(c->h_mid, P + lo->norm2, dfn, dh_mid, G + lo->norm2, N, d, cfg->rms_eps);
                }
                free(dfn);

                /* Backward through Mixer + RMSNorm1 + residual (+ mHC1 if H1) */
                float *dxn = (float *)calloc(N * d, 4u);
                bcir_mixer_backward(m, (uint32_t)l, c, dh_mid, dxn, B, T);
                if (cfg->use_mhc) {
                    float *dx_mix = (float *)malloc(N * d * 4u);
                    memcpy(dx_mix, dh_mid, N * d * 4u);
                    bcir_rms_bwd_exact(c->x_mix_in, P + lo->norm1, dxn, dx_mix, G + lo->norm1, N, d, cfg->rms_eps);
                    float p1 = sigm_f(P[lo->mhc_logit + 0u]), q1 = 1.0f - p1;
                    double dp1 = 0.0;
                    for (size_t i = 0; i < N * d; ++i) {
                        float g0 = dx_mix[i], g1 = dh_s1[i];
                        float a = c->x_in[i], b = c->x_in_s1[i];
                        dx_cur[i] = p1 * g0 + q1 * g1;
                        dx_s1[i]  = q1 * g0 + p1 * g1;
                        dp1 += (double)g0 * (double)(a - b) + (double)g1 * (double)(b - a);
                    }
                    G[lo->mhc_logit + 0u] += (float)(dp1 * (double)p1 * (1.0 - (double)p1));
                    free(dx_mix); free(dh_s1);
                } else {
                    memcpy(dx_cur, dh_mid, N * d * 4u);
                    bcir_rms_bwd_exact(c->x_in, P + lo->norm1, dxn, dx_cur, G + lo->norm1, N, d, cfg->rms_eps);
                }
                free(dxn); free(dh_mid);
            }

            /* Embedding scatter (deterministic serial order) */
            for (size_t i = 0; i < N; ++i) {
                float *ge = G + m->off_emb + (size_t)tokens[i] * d;
                const float *dx0 = dx_cur + i * d;
                if (cfg->use_mhc) {
                    const float *dxs = dx_s1 + i * d;
                    for (uint32_t j = 0; j < d; ++j) ge[j] += dx0[j] + dxs[j];
                } else {
                    for (uint32_t j = 0; j < d; ++j) ge[j] += dx0[j];
                }
            }
            free(dx_cur); free(dx_s1);
        }
    }
    free(x_cur); free(x_s1); free(tmp_o);
    return loss;
}

/* ============================================================================
 * Optimizer Step (Decoupled FP32 AdamW OR Haswell F16C Block-Scaled AdamW)
 * ============================================================================ */
static double adamw_step(bcir_model *m, float lr, float wd, float clip_norm) {
    m->step++;
    double g2 = 0.0;
    for (size_t i = 0; i < m->n_params; ++i) g2 += (double)m->grads[i] * (double)m->grads[i];
    double gnorm = sqrt(g2);
    float gscale = (clip_norm > 0.0f && gnorm > (double)clip_norm) ? (float)((double)clip_norm / gnorm) : 1.0f;
    float b1 = 0.9f, b2 = 0.95f, eps = 1e-8f;
    float inv_bc1 = (float)(1.0 / (1.0 - pow((double)b1, (double)m->step)));
    float inv_bc2 = (float)(1.0 / (1.0 - pow((double)b2, (double)m->step)));

    if (m->cfg.use_f16c_opt) {
        bcir_asm_avx2_f16c_adamw_pool(m->pool, m->n_params, m->params, m->grads,
            m->m1_q, m->m1_s, m->m2_q, m->m2_s, lr, b1, b2, inv_bc1, inv_bc2, eps, wd, gscale);
    } else {
        float wd_keep = 1.0f - lr * wd;
        for (size_t i = 0; i < m->n_params; ++i) {
            float gv = m->grads[i] * gscale;
            float m1 = b1 * m->m1[i] + (1.0f - b1) * gv;
            float m2 = b2 * m->m2[i] + (1.0f - b2) * gv * gv;
            m->m1[i] = m1; m->m2[i] = m2;
            m->params[i] = m->params[i] * wd_keep - lr * ((m1 * inv_bc1) / (sqrtf(m2 * inv_bc2) + eps));
        }
    }
    return gnorm;
}

/* Forward declarations for decode parity check inside run_gradcheck_all */
static void verify_decode_parity(const bcir_model *m, const uint32_t *seq_toks, uint32_t T,
                                 const float *ref_logits, double *out_max_diff, int *out_state_exact);

/* ============================================================================
 * 1. Exact Central Finite-Difference Gradient Check (ALL 10 Arms + MoE + 1T==2T)
 * ============================================================================ */
static int run_gradcheck_all(void) {
    size_t psz = bcir_tensor_pool_size(2u);
    void *pmem = calloc(1u, psz);
    bcir_tensor_pool *pool2 = bcir_tensor_pool_init(pmem, psz, 2u);

    uint32_t toks[12] = {3, 7, 2, 11, 5, 1, 9, 4, 6, 8, 2, 10};
    uint32_t tgts[12] = {7, 2, 11, 5, 1, 9, 4, 6, 8, 2, 10, 3};
    int all_ok = 1;
    printf("{\n  \"gradcheck\": [\n");

    for (int test_idx = 0; test_idx < ARM_COUNT + 1; ++test_idx) {
        int is_moe = (test_idx == ARM_COUNT);
        bcir_arm_id arm = is_moe ? ARM_H1 : (bcir_arm_id)test_idx;
        bcir_model_cfg cfg;
        memset(&cfg, 0, sizeof(cfg));
        cfg.arm = arm;
        cfg.vocab = 16; cfg.d = 16; cfg.heads = 2; cfg.kv_heads = 1;
        cfg.layers = 4; cfg.ff = 32; cfg.swa_window = 3; cfg.mla_dc = 8;
        cfg.batch = 2; cfg.seq_len = 6;
        cfg.use_moe = is_moe; cfg.moe_experts = 4; cfg.moe_topk = 2; cfg.moe_d_exp = 16;
        cfg.rms_eps = 1e-5f; cfg.rope_base = 10000.0f;

        bcir_model m1, m2;
        bcir_model_init(&m1, &cfg, 777u + (uint32_t)test_idx, NULL);
        /* Scale non-norm weights so gradients are O(1e-2..1e-1) well above FP32 (lp-lm) cancellation */
        for (size_t i = 0; i < m1.n_params; ++i) {
            if (fabsf(m1.params[i]) < 0.25f) m1.params[i] *= 6.0f;
        }
        bcir_model_init(&m2, &cfg, 777u + (uint32_t)test_idx, pool2);
        memcpy(m2.params, m1.params, m1.n_params * 4u);
        bcir_act_buf *a1 = alloc_acts(&m1, 2, 6, 1);
        bcir_act_buf *a2 = alloc_acts(&m2, 2, 6, 1);

        double loss1 = model_forward_backward(&m1, a1, toks, tgts, NULL, 2, 6, 1, 0, NULL);
        double loss2 = model_forward_backward(&m2, a2, toks, tgts, NULL, 2, 6, 1, 0, NULL);
        int bit_1t_2t = (memcmp(&loss1, &loss2, 8u) == 0) &&
                        (memcmp(m1.grads, m2.grads, m1.n_params * 4u) == 0);

        /* Verify B=1 autoregressive decode (compressed MLA cache, SWA ring, recurrent)
         * matches batched forward logits and bcir_state_bytes_at_context byte-for-byte! */
        double dec_max_diff = 0.0;
        int dec_state_exact = 0;
        verify_decode_parity(&m1, toks, 6u, a1->logits, &dec_max_diff, &dec_state_exact);

        /* Sample parameters evenly across EVERY tensor + explicit architectural params */
        double max_rel = 0.0, max_abs = 0.0;
        double dot_ag = 0.0, na2 = 0.0, nn2 = 0.0;
        const float eps = 1e-3f;
        uint64_t rng = 0xDEADBEEFULL + (uint64_t)test_idx;
        int n_checked = 0;
        size_t idxs[80];
        for (int k = 0; k < 48; ++k) {
            idxs[n_checked++] = (k < 24) ? (((size_t)k * m1.n_params) / 24u)
                                         : (size_t)(rng_next(&rng) % m1.n_params);
        }
        if (arm == ARM_G1) { idxs[n_checked++] = m1.lo[0].wedge_lam; idxs[n_checked++] = m1.lo[1].wedge_lam + 1u; }
        if (arm == ARM_H1) {
            idxs[n_checked++] = m1.lo[0].canon_w; idxs[n_checked++] = m1.lo[0].canon_w + 1u;
            idxs[n_checked++] = m1.lo[0].mhc_logit; idxs[n_checked++] = m1.lo[3].mhc_logit + 1u;
            idxs[n_checked++] = m1.lo[3].w_dkv; idxs[n_checked++] = m1.lo[3].kv_norm;
        }
        if (is_moe) {
            idxs[n_checked++] = m1.lo[0].moe_router;
            idxs[n_checked++] = m1.lo[0].moe_egate;
        }
        int allclose_ok = 1;
        for (int k = 0; k < n_checked; ++k) {
            size_t idx = idxs[k];
            float orig = m1.params[idx];
            double ana = (double)m1.grads[idx];
            m1.params[idx] = orig + eps;
            double lp = model_forward_backward(&m1, a1, toks, tgts, NULL, 2, 6, 0, 0, NULL);
            m1.params[idx] = orig - eps;
            double lm = model_forward_backward(&m1, a1, toks, tgts, NULL, 2, 6, 0, 0, NULL);
            m1.params[idx] = orig;
            double num = (lp - lm) / (2.0 * (double)eps);
            double ad = fabs(ana - num);
            double rd = ad / (fabs(ana) + fabs(num) + 1e-3);
            double scale = fabs(ana) > fabs(num) ? fabs(ana) : fabs(num);
            if (ad > 5e-4 + 1e-2 * scale) allclose_ok = 0;
            if (rd > max_rel) max_rel = rd;
            if (ad > max_abs) max_abs = ad;
            dot_ag += ana * num; na2 += ana * ana; nn2 += num * num;
        }
        double cos_sim = dot_ag / (sqrt(na2) * sqrt(nn2) + 1e-30);
        int pass = (allclose_ok && cos_sim > 0.99999 && bit_1t_2t && isfinite(loss1) &&
                    dec_state_exact && dec_max_diff < 1e-4);
        if (!pass) all_ok = 0;
        printf("    {\"arm\":\"%s%s\",\"params\":%zu,\"loss\":%.6f,\"checked\":%d,"
               "\"max_rel_err\":%.6e,\"max_abs_err\":%.6e,\"grad_cosine\":%.8f,"
               "\"bit_exact_1t_2t\":%s,\"decode_logit_max_diff\":%.6e,\"decode_state_exact\":%s,\"pass\":%s}%s\n",
               bcir_arm_name(arm), is_moe ? "+MoE" : "", m1.n_params, loss1, n_checked,
               max_rel, max_abs, cos_sim, bit_1t_2t ? "true" : "false",
               dec_max_diff, dec_state_exact ? "true" : "false",
               pass ? "true" : "false",
               (test_idx < ARM_COUNT) ? "," : "");

        free_acts(a1, cfg.layers); free_acts(a2, cfg.layers);
        bcir_model_free(&m1); bcir_model_free(&m2);
    }
    printf("  ],\n  \"all_pass\": %s\n}\n", all_ok ? "true" : "false");
    bcir_tensor_pool_stop(pool2);
    free(pmem);
    return all_ok ? 0 : 1;
}

/* ============================================================================
 * 2. R0 Synthetic Recall Ladder Generator & Runner (Zoology MQAR Formulation)
 * Tasks: 0=kv_single, 1=kv_4pair, 2=value_swap, 3=mqar_8, 4=mqar_16
 * Vocab=64: 0=PAD, 1=BOS, 2=QUERY, 3=SEP, 4..11=DISTRACTORS (8),
 *           12..35=KEYS (24), 36..59=VALS (24)
 * ============================================================================ */
static void gen_r0_batch(uint64_t *rng, int task_id, uint32_t B, uint32_t T,
                         uint32_t *toks, uint32_t *tgts, uint8_t *mask) {
    memset(toks, 0, (size_t)B * T * 4u);
    memset(tgts, 0, (size_t)B * T * 4u);
    memset(mask, 0, (size_t)B * T);
    for (uint32_t b = 0; b < B; ++b) {
        uint32_t *s = toks + (size_t)b * T;
        uint32_t *y = tgts + (size_t)b * T;
        uint8_t  *m = mask + (size_t)b * T;
        int tk = (task_id < 0) ? (int)(rng_next(rng) % 5u) : task_id;
        uint32_t keys[16], vals[16];
        int npairs = (tk == 0) ? 1 : ((tk == 1) ? 4 : ((tk == 2) ? 4 : ((tk == 3) ? 8 : 16)));
        int nq     = (tk == 0) ? 1 : ((tk == 1) ? 4 : ((tk == 2) ? 4 : ((tk == 3) ? 8 : 12)));
        for (int i = 0; i < npairs; ++i) {
            for (;;) {
                uint32_t cand = 12u + (uint32_t)(rng_next(rng) % 24u);
                int dup = 0;
                for (int j = 0; j < i; ++j) if (keys[j] == cand) dup = 1;
                if (!dup) { keys[i] = cand; break; }
            }
            vals[i] = 36u + (uint32_t)(rng_next(rng) % 24u);
        }
        uint32_t pos = 0;
        s[pos++] = 1u; /* BOS */
        for (int i = 0; i < npairs && pos + 2u < T; ++i) {
            s[pos++] = keys[i];
            s[pos++] = vals[i];
        }
        if (tk == 2) {
            /* value_swap: overwrite 2 of the 4 keys with NEW values after distractors! */
            for (uint32_t d = 0; d < 6u && pos + 16u < T; ++d) s[pos++] = 4u + (uint32_t)(rng_next(rng) % 8u);
            for (int sw = 0; sw < 2; ++sw) {
                uint32_t nv = 36u + (uint32_t)(rng_next(rng) % 24u);
                if (nv == vals[sw]) nv = 36u + ((nv - 36u + 1u) % 24u);
                vals[sw] = nv;
                s[pos++] = keys[sw]; s[pos++] = vals[sw];
            }
            for (uint32_t d = 0; d < 6u && pos + 10u < T; ++d) s[pos++] = 4u + (uint32_t)(rng_next(rng) % 8u);
        } else {
            uint32_t dist = (tk == 0) ? 16u : ((tk == 1) ? 12u : ((tk == 3) ? 8u : 4u));
            for (uint32_t d = 0; d < dist && pos + (uint32_t)(2 * nq + 2) < T; ++d)
                s[pos++] = 4u + (uint32_t)(rng_next(rng) % 8u);
        }
        /* Shuffled query order over the stored keys */
        int order[16];
        for (int i = 0; i < npairs; ++i) order[i] = i;
        for (int i = npairs - 1; i > 0; --i) {
            int j = (int)(rng_next(rng) % (uint64_t)(i + 1));
            int tmp = order[i]; order[i] = order[j]; order[j] = tmp;
        }
        for (int qi = 0; qi < nq && pos + 2u < T; ++qi) {
            int pick = (tk == 2) ? qi : order[qi % npairs];
            s[pos++] = 2u; /* QUERY */
            s[pos] = keys[pick];
            y[pos] = vals[pick];
            m[pos] = 1u;
            pos++;
        }
        for (uint32_t t = 0; t + 1u < T; ++t) if (!m[t]) y[t] = s[t + 1u];
    }
}

static double eval_r0_task(bcir_model *m, bcir_act_buf *ab, int task_id, int batches, uint32_t B, uint32_t T) {
    uint64_t rng = 0x9988776655443322ULL + (uint64_t)task_id * 10007ULL;
    size_t N = (size_t)B * T;
    uint32_t *toks = (uint32_t *)malloc(N * 4u);
    uint32_t *tgts = (uint32_t *)malloc(N * 4u);
    uint8_t  *mask = (uint8_t *)malloc(N);
    size_t correct = 0, total = 0;
    for (int bi = 0; bi < batches; ++bi) {
        gen_r0_batch(&rng, task_id, B, T, toks, tgts, mask);
        model_forward_backward(m, ab, toks, tgts, mask, B, T, 0, 0, NULL);
        for (size_t i = 0; i < N; ++i) {
            if (!mask[i]) continue;
            const float *lg = ab->logits + i * m->cfg.vocab;
            uint32_t best = 0;
            for (uint32_t v = 1; v < m->cfg.vocab; ++v) if (lg[v] > lg[best]) best = v;
            if (best == tgts[i]) correct++;
            total++;
        }
    }
    free(toks); free(tgts); free(mask);
    return total ? ((double)correct / (double)total) : 0.0;
}

/* ============================================================================
 * 3. Real B=1 Autoregressive Decode (FP32 vs Haswell F16C Assembly GEMV)
 * ============================================================================ */
typedef struct {
    const bcir_model *m;
    uint16_t **w16_layers; /* packed FP16 weight slices matching lo offsets */
    uint16_t *w16_emb;
    int use_f16c;          /* 0 = FP32 C KBLOCK, 1 = FP32 AVX2+FMA ASM GEMV, 2 = FP16 F16C ASM GEMV */
    /* Per-layer persistent state for B=1 decoding (exact match to bcir_state_bytes_at_context):
     *   - GQA / GATED_GQA: k_cache[max_T * kv_dim], v_cache[max_T * kv_dim]
     *   - SWA:             k_cache[min(max_T, swa_window) * kv_dim], v_cache[same] (ring buffer)
     *   - MLA:             k_cache[max_T * mla_dc] ONLY (compressed c_kv latent), v_cache = NULL
     *   - Recurrent:       k_cache = NULL, v_cache = NULL, s_rec[H * hd * hd], conv_hist[3 * d] */
    float **k_cache;
    float **v_cache;
    float **s_rec;
    float **conv_hist;
    /* Shared ephemeral O(1)-depth scratch buffers (reused across layers, NOT persistent KV state) */
    float *mla_k_blk;      /* [32 * d] chunked on-the-fly key reconstruction scratch */
    float *mla_wuk_tmp;    /* [d * mla_dc] FP16->FP32 unpack scratch for W_uk in F16C mode */
    float *mla_scores;     /* [H * max_T] per-step attention score scratch */
    uint32_t max_T;
    size_t state_bytes_allocated;
} decode_ctx;

static void gemv_proj(bcir_tensor_pool *pool, int decode_mode, size_t out_r, size_t in_c,
                      const float *w_f32, const uint16_t *w_f16, const float *x, float *y) {
    if (decode_mode == 2) {
        bcir_asm_avx2_f16c_gemv_pool(pool, out_r, in_c, w_f16, x, y);
    } else if (decode_mode == 1) {
        bcir_asm_avx2_fp32_gemv_pool(pool, out_r, in_c, w_f32, x, y);
    } else {
        bcir_tensor_mm_kblock_pool(pool, 0, 1, 1u, out_r, in_c, 1.0f, x, w_f32, 0.0f, y);
    }
}

static void rms_vec(const float *x, const float *g, float *y, uint32_t n, float eps) {
    double ss = 0.0;
    for (uint32_t i = 0; i < n; ++i) ss += (double)x[i] * (double)x[i];
    float inv = (float)(1.0 / sqrt(ss / (double)n + (double)eps));
    for (uint32_t i = 0; i < n; ++i) y[i] = x[i] * inv * g[i];
}

static void rope_vec(float *x, uint32_t pos, uint32_t H, uint32_t hd, float base) {
    uint32_t half = hd / 2u;
    for (uint32_t h = 0; h < H; ++h) {
        float *v = x + h * hd;
        for (uint32_t j = 0; j < half; ++j) {
            double ang = (double)pos * pow((double)base, -2.0 * (double)j / (double)hd);
            float cs = (float)cos(ang), sn = (float)sin(ang);
            float a = v[j], c = v[j + half];
            v[j] = a * cs - c * sn; v[j + half] = a * sn + c * cs;
        }
    }
}

static void decode_ctx_init(decode_ctx *dc, const bcir_model *m, uint32_t max_T, int pack_fp16) {
    memset(dc, 0, sizeof(*dc));
    dc->m = m;
    dc->max_T = max_T;
    dc->k_cache = (float **)calloc(m->cfg.layers, sizeof(float *));
    dc->v_cache = (float **)calloc(m->cfg.layers, sizeof(float *));
    dc->s_rec   = (float **)calloc(m->cfg.layers, sizeof(float *));
    dc->conv_hist = (float **)calloc(m->cfg.layers, sizeof(float *));
    if (pack_fp16) {
        dc->w16_layers = (uint16_t **)calloc(m->cfg.layers, sizeof(uint16_t *));
        dc->w16_emb = (uint16_t *)malloc((size_t)m->cfg.vocab * m->cfg.d * sizeof(uint16_t));
        bcir_asm_avx2_f16c_pack_fp16((size_t)m->cfg.vocab * m->cfg.d, m->params + m->off_emb, dc->w16_emb);
    }

    int has_mla = 0;
    uint32_t kv_dim = m->cfg.kv_heads * m->cfg.hd;
    size_t st_bytes = 0u;
    for (uint32_t l = 0; l < m->cfg.layers; ++l) {
        bcir_mixer_kind mk = m->lo[l].mix;
        if (pack_fp16) {
            size_t l0 = m->lo[l].norm1;
            size_t l1 = (l + 1u < m->cfg.layers) ? m->lo[l + 1u].norm1 : m->off_final_n;
            dc->w16_layers[l] = (uint16_t *)malloc((l1 - l0) * sizeof(uint16_t));
            bcir_asm_avx2_f16c_pack_fp16(l1 - l0, m->params + l0, dc->w16_layers[l]);
        }
        if (mk == MIX_GQA || mk == MIX_GATED_GQA) {
            size_t elems = (size_t)max_T * kv_dim;
            dc->k_cache[l] = (float *)calloc(elems, 4u);
            dc->v_cache[l] = (float *)calloc(elems, 4u);
            st_bytes += 2u * elems * 4u;
        } else if (mk == MIX_SWA) {
            uint32_t w = (max_T < m->cfg.swa_window) ? max_T : m->cfg.swa_window;
            size_t elems = (size_t)w * kv_dim;
            dc->k_cache[l] = (float *)calloc(elems, 4u);
            dc->v_cache[l] = (float *)calloc(elems, 4u);
            st_bytes += 2u * elems * 4u;
        } else if (mk == MIX_MLA) {
            /* True MLA compressed latent cache: ONLY c_kv[max_T, mla_dc], ZERO v_cache! */
            size_t elems = (size_t)max_T * m->cfg.mla_dc;
            dc->k_cache[l] = (float *)calloc(elems, 4u);
            dc->v_cache[l] = NULL;
            st_bytes += elems * 4u;
            has_mla = 1;
        } else {
            /* O(1) fixed recurrent state S[H, hd, hd] + 3*d causal conv4 prior history */
            size_t s_elems = (size_t)m->cfg.heads * m->cfg.hd * m->cfg.hd;
            size_t c_elems = 3u * (size_t)m->cfg.d;
            dc->s_rec[l] = (float *)calloc(s_elems, 4u);
            dc->conv_hist[l] = (float *)calloc(c_elems, 4u);
            st_bytes += (s_elems + c_elems) * 4u;
        }
    }
    dc->state_bytes_allocated = st_bytes;
    if (has_mla) {
        dc->mla_k_blk = (float *)malloc(32u * (size_t)m->cfg.d * 4u);
        dc->mla_wuk_tmp = (float *)malloc((size_t)m->cfg.d * m->cfg.mla_dc * 4u);
        dc->mla_scores = (float *)malloc((size_t)m->cfg.heads * max_T * 4u);
    }
}

static void decode_ctx_reset(decode_ctx *dc) {
    const bcir_model *m = dc->m;
    uint32_t kv_dim = m->cfg.kv_heads * m->cfg.hd;
    for (uint32_t l = 0; l < m->cfg.layers; ++l) {
        bcir_mixer_kind mk = m->lo[l].mix;
        if (mk == MIX_GQA || mk == MIX_GATED_GQA) {
            memset(dc->k_cache[l], 0, (size_t)dc->max_T * kv_dim * 4u);
            memset(dc->v_cache[l], 0, (size_t)dc->max_T * kv_dim * 4u);
        } else if (mk == MIX_SWA) {
            uint32_t w = (dc->max_T < m->cfg.swa_window) ? dc->max_T : m->cfg.swa_window;
            memset(dc->k_cache[l], 0, (size_t)w * kv_dim * 4u);
            memset(dc->v_cache[l], 0, (size_t)w * kv_dim * 4u);
        } else if (mk == MIX_MLA) {
            memset(dc->k_cache[l], 0, (size_t)dc->max_T * m->cfg.mla_dc * 4u);
        } else {
            memset(dc->s_rec[l], 0, (size_t)m->cfg.heads * m->cfg.hd * m->cfg.hd * 4u);
            memset(dc->conv_hist[l], 0, 3u * (size_t)m->cfg.d * 4u);
        }
    }
}

static void decode_ctx_free(decode_ctx *dc) {
    const bcir_model *m = dc->m;
    for (uint32_t l = 0; l < m->cfg.layers; ++l) {
        free(dc->k_cache[l]);
        free(dc->v_cache[l]);
        free(dc->s_rec[l]);
        free(dc->conv_hist[l]);
        if (dc->w16_layers) free(dc->w16_layers[l]);
    }
    free(dc->k_cache); free(dc->v_cache); free(dc->s_rec); free(dc->conv_hist);
    free(dc->w16_layers); free(dc->w16_emb);
    free(dc->mla_k_blk); free(dc->mla_wuk_tmp); free(dc->mla_scores);
    memset(dc, 0, sizeof(*dc));
}

static void decode_step_1tok(decode_ctx *dc, uint32_t tok, uint32_t pos, float *logits_out) {
    const bcir_model *m = dc->m;
    const bcir_model_cfg *cfg = &m->cfg;
    const float *P = m->params;
    uint32_t d = cfg->d, H = cfg->heads, H_kv = cfg->kv_heads, hd = cfg->hd, kv_dim = H_kv * hd;
    uint32_t ffw = cfg->use_moe ? cfg->moe_d_exp : cfg->ff;

    float x[1024], xs1[1024], xn[1024], xc[1024], mix_o[1024], fn[1024], ff_o[1024];
    float q[1024], k[2048], v[2048], gate_o[1024], ctx_o[1024];
    float fg[4096], fu[4096], fh[4096];

    memcpy(x, P + m->off_emb + (size_t)tok * d, d * 4u);
    if (cfg->use_mhc) memcpy(xs1, x, d * 4u);

    for (uint32_t l = 0; l < cfg->layers; ++l) {
        const bcir_layer_off *lo = &m->lo[l];
        bcir_mixer_kind mk = lo->mix;
        const uint16_t *w16 = dc->w16_layers ? dc->w16_layers[l] : NULL;
        /* Offsets inside w16 match (lo->field - lo->norm1) */
        #define W16(field) (w16 ? (w16 + (lo->field - lo->norm1)) : NULL)

        float h_s1[1024];
        if (cfg->use_mhc) {
            float p1 = sigm_f(P[lo->mhc_logit + 0u]), q1 = 1.0f - p1;
            for (uint32_t j = 0; j < d; ++j) {
                float a = x[j], b = xs1[j];
                x[j] = p1 * a + q1 * b;
                h_s1[j] = q1 * a + p1 * b;
            }
        }
        rms_vec(x, P + lo->norm1, xn, d, cfg->rms_eps);
        const float *xsrc = xn;
        if (mk >= MIX_GDN2) {
            float *ch = dc->conv_hist[l];
            for (uint32_t j = 0; j < d; ++j) {
                const float *w = P + lo->canon_w + j * 4u;
                float x0 = xn[j];
                float h1 = ch[j * 3u + 0u];
                float h2 = ch[j * 3u + 1u];
                float h3 = ch[j * 3u + 2u];
                xc[j] = w[0] * x0 + w[1] * h1 + w[2] * h2 + w[3] * h3;
                ch[j * 3u + 2u] = h2;
                ch[j * 3u + 1u] = h1;
                ch[j * 3u + 0u] = x0;
            }
            xsrc = xc;
        }

        if (mk == MIX_GQA || mk == MIX_GATED_GQA || mk == MIX_SWA) {
            gemv_proj(m->pool, dc->use_f16c, d, d, P + lo->wq, W16(wq), xsrc, q);
            gemv_proj(m->pool, dc->use_f16c, kv_dim, d, P + lo->wk, W16(wk), xsrc, k);
            gemv_proj(m->pool, dc->use_f16c, kv_dim, d, P + lo->wv, W16(wv), xsrc, v);
            if (mk != MIX_GQA) {
                for (uint32_t h = 0; h < H; ++h) rms_vec(q + h*hd, P + lo->q_norm, q + h*hd, hd, cfg->rms_eps);
                for (uint32_t h = 0; h < H_kv; ++h) rms_vec(k + h*hd, P + lo->k_norm, k + h*hd, hd, cfg->rms_eps);
            }
            rope_vec(q, pos, H, hd, cfg->rope_base);
            rope_vec(k, pos, H_kv, hd, cfg->rope_base);
            uint32_t swa_cap = (mk == MIX_SWA && dc->max_T > cfg->swa_window) ? cfg->swa_window : dc->max_T;
            uint32_t wslot = (mk == MIX_SWA) ? (pos % swa_cap) : pos;
            memcpy(dc->k_cache[l] + (size_t)wslot * kv_dim, k, kv_dim * 4u);
            memcpy(dc->v_cache[l] + (size_t)wslot * kv_dim, v, kv_dim * 4u);

            uint32_t s0 = (mk == MIX_SWA && pos + 1u > cfg->swa_window) ? (pos + 1u - cfg->swa_window) : 0u;
            float sc = 1.0f / sqrtf((float)hd);
            for (uint32_t h = 0; h < H; ++h) {
                uint32_t kvh = h / (H / H_kv);
                const float *qh = q + h * hd;
                float scores[2048], mx = -1e30f;
                for (uint32_t s = s0; s <= pos; ++s) {
                    uint32_t rslot = (mk == MIX_SWA) ? (s % swa_cap) : s;
                    const float *ks = dc->k_cache[l] + (size_t)rslot * kv_dim + kvh * hd;
                    float dot = 0.0f;
                    for (uint32_t j = 0; j < hd; ++j) dot += qh[j] * ks[j];
                    scores[s - s0] = dot * sc;
                    if (scores[s - s0] > mx) mx = scores[s - s0];
                }
                double sm = 0.0;
                for (uint32_t s = s0; s <= pos; ++s) { scores[s - s0] = expf(scores[s - s0] - mx); sm += scores[s - s0]; }
                float inv = (float)(1.0 / sm);
                float *oh = ctx_o + h * hd; memset(oh, 0, hd * 4u);
                for (uint32_t s = s0; s <= pos; ++s) {
                    float w = scores[s - s0] * inv;
                    uint32_t rslot = (mk == MIX_SWA) ? (s % swa_cap) : s;
                    const float *vs = dc->v_cache[l] + (size_t)rslot * kv_dim + kvh * hd;
                    for (uint32_t j = 0; j < hd; ++j) oh[j] += w * vs[j];
                }
            }
            if (mk != MIX_GQA) {
                gemv_proj(m->pool, dc->use_f16c, d, d, P + lo->wg_out, W16(wg_out), xsrc, gate_o);
                for (uint32_t j = 0; j < d; ++j) ctx_o[j] *= sigm_f(gate_o[j]);
            }
            gemv_proj(m->pool, dc->use_f16c, d, d, P + lo->wo, W16(wo), ctx_o, mix_o);
        } else if (mk == MIX_MLA) {
            /* True Compressed-Latent MLA Decode:
             *   1. Store ONLY the compressed latent c_kv[pos, ldc] in dc->k_cache[l]
             *      (dc->v_cache[l] == NULL), matching bcir_state_bytes_at_context byte-for-byte.
             *   2. Reconstruct K on the fly in fixed 32-token scratch blocks via W_uk + k_norm.
             *   3. Apply exact linear matrix absorption on V: aggregate compressed latents
             *      c_agg_h = sum_s w[h, s] * c_kv[s], then project ONCE per head via W_uv_h. */
            uint32_t ldc = cfg->mla_dc;
            float ck_raw[512], ck[512];
            gemv_proj(m->pool, dc->use_f16c, d, d, P + lo->wq, W16(wq), xsrc, q);
            gemv_proj(m->pool, dc->use_f16c, ldc, d, P + lo->w_dkv, W16(w_dkv), xsrc, ck_raw);
            rms_vec(ck_raw, P + lo->kv_norm, ck, ldc, cfg->rms_eps);
            for (uint32_t h = 0; h < H; ++h) {
                rms_vec(q + h * hd, P + lo->q_norm, q + h * hd, hd, cfg->rms_eps);
            }
            memcpy(dc->k_cache[l] + (size_t)pos * ldc, ck, (size_t)ldc * 4u);

            const float *w_uk_use = P + lo->w_uk;
            if (dc->use_f16c == 2) {
                unpack_fp16_buf((size_t)d * ldc, W16(w_uk), dc->mla_wuk_tmp);
                w_uk_use = dc->mla_wuk_tmp;
            }

            float mx_h[64];
            for (uint32_t h = 0; h < H; ++h) mx_h[h] = -1e30f;
            float sc = 1.0f / sqrtf((float)hd);

            for (uint32_t sb = 0; sb <= pos; sb += 32u) {
                uint32_t nb = (pos + 1u - sb < 32u) ? (pos + 1u - sb) : 32u;
                const float *c_blk = dc->k_cache[l] + (size_t)sb * ldc;
                if (dc->use_f16c == 0) {
                    bcir_tensor_mm_kblock_pool(m->pool, 0, 1, nb, d, ldc, 1.0f, c_blk, w_uk_use, 0.0f, dc->mla_k_blk);
                } else {
                    bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, nb, d, ldc, 1.0f, c_blk, w_uk_use, 0.0f, dc->mla_k_blk);
                }
                for (uint32_t r = 0; r < nb; ++r) {
                    const float *kr = dc->mla_k_blk + (size_t)r * d;
                    for (uint32_t h = 0; h < H; ++h) {
                        float kh_norm[64];
                        rms_vec(kr + h * hd, P + lo->k_norm, kh_norm, hd, cfg->rms_eps);
                        const float *qh = q + h * hd;
                        float dot = 0.0f;
                        for (uint32_t j = 0; j < hd; ++j) dot += qh[j] * kh_norm[j];
                        float sv = dot * sc;
                        dc->mla_scores[(size_t)h * dc->max_T + (sb + r)] = sv;
                        if (sv > mx_h[h]) mx_h[h] = sv;
                    }
                }
            }

            for (uint32_t h = 0; h < H; ++h) {
                float *sh = dc->mla_scores + (size_t)h * dc->max_T;
                double sm = 0.0;
                for (uint32_t s = 0; s <= pos; ++s) {
                    sh[s] = expf(sh[s] - mx_h[h]);
                    sm += (double)sh[s];
                }
                float inv = (float)(1.0 / sm);
                float c_agg[512];
                memset(c_agg, 0, (size_t)ldc * 4u);
                for (uint32_t s = 0; s <= pos; ++s) {
                    float w = sh[s] * inv;
                    const float *cs = dc->k_cache[l] + (size_t)s * ldc;
                    for (uint32_t j = 0; j < ldc; ++j) c_agg[j] += w * cs[j];
                }
                const float *wuv_h = P + lo->w_uv + (size_t)h * hd * ldc;
                const uint16_t *wuv16_h = w16 ? (W16(w_uv) + (size_t)h * hd * ldc) : NULL;
                gemv_proj(NULL, dc->use_f16c, hd, ldc, wuv_h, wuv16_h, c_agg, ctx_o + (size_t)h * hd);
            }
            gemv_proj(m->pool, dc->use_f16c, d, d, P + lo->wg_out, W16(wg_out), xsrc, gate_o);
            for (uint32_t j = 0; j < d; ++j) ctx_o[j] *= sigm_f(gate_o[j]);
            gemv_proj(m->pool, dc->use_f16c, d, d, P + lo->wo, W16(wo), ctx_o, mix_o);
        } else {
            /* O(1)-state recurrent step */
            uint32_t k_dim = (mk == MIX_DPROD2) ? (2u * d) : d;
            uint32_t a_dim = (mk == MIX_KDA) ? d : H;
            uint32_t b_dim = (mk == MIX_DPROD2) ? (2u * H) : H;
            float ag[1024], bg[64];
            gemv_proj(m->pool, dc->use_f16c, d, d, P + lo->wq, W16(wq), xsrc, q);
            gemv_proj(m->pool, dc->use_f16c, k_dim, d, P + lo->wk, W16(wk), xsrc, k);
            gemv_proj(m->pool, dc->use_f16c, k_dim, d, P + lo->wv, W16(wv), xsrc, v);
            gemv_proj(m->pool, dc->use_f16c, a_dim, d, P + lo->wa, W16(wa), xsrc, ag);
            gemv_proj(m->pool, dc->use_f16c, b_dim, d, P + lo->wb, W16(wb), xsrc, bg);
            for (uint32_t j = 0; j < a_dim; ++j) ag[j] = sigm_f(ag[j] + P[lo->ba + j]);
            for (uint32_t j = 0; j < b_dim; ++j) bg[j] = sigm_f(bg[j] + P[lo->bb + j]);
            for (uint32_t h = 0; h < H; ++h) {
                double sq = 1e-6; for (uint32_t j = 0; j < hd; ++j) sq += (double)q[h*hd+j]*q[h*hd+j];
                float iq = (float)(1.0 / sqrt(sq)); for (uint32_t j = 0; j < hd; ++j) q[h*hd+j] *= iq;
            }
            uint32_t kh = (mk == MIX_DPROD2) ? (2u * H) : H;
            for (uint32_t h = 0; h < kh; ++h) {
                double sk = 1e-6; for (uint32_t j = 0; j < hd; ++j) sk += (double)k[h*hd+j]*k[h*hd+j];
                float ik = (float)(1.0 / sqrt(sk)); for (uint32_t j = 0; j < hd; ++j) k[h*hd+j] *= ik;
            }
            for (uint32_t h = 0; h < H; ++h) {
                float *S = dc->s_rec[l] + (size_t)h * hd * hd;
                const float *qh = q + h * hd;
                float *oh = ctx_o + h * hd;
                if (mk == MIX_GDN2 || mk == MIX_GLA) {
                    const float *khh = k + h * hd, *vhh = v + h * hd;
                    float al = ag[h], be = bg[h];
                    for (uint32_t i = 0; i < hd; ++i) {
                        float *Si = S + i * hd;
                        float ri = 0.0f;
                        if (mk == MIX_GDN2) for (uint32_t c = 0; c < hd; ++c) ri += Si[c] * khh[c];
                        float u = be * (vhh[i] - al * ri);
                        float oi = 0.0f;
                        for (uint32_t c = 0; c < hd; ++c) { Si[c] = al * Si[c] + u * khh[c]; oi += Si[c] * qh[c]; }
                        oh[i] = oi;
                    }
                } else if (mk == MIX_KDA) {
                    const float *khh = k + h * hd, *vhh = v + h * hd, *al = ag + h * hd;
                    float be = bg[h];
                    for (uint32_t i = 0; i < hd; ++i) {
                        float *Si = S + i * hd;
                        float ri = 0.0f; for (uint32_t c = 0; c < hd; ++c) ri += Si[c] * al[c] * khh[c];
                        float u = be * (vhh[i] - ri), oi = 0.0f;
                        for (uint32_t c = 0; c < hd; ++c) { Si[c] = Si[c] * al[c] + u * khh[c]; oi += Si[c] * qh[c]; }
                        oh[i] = oi;
                    }
                } else if (mk == MIX_WEDGE) {
                    const float *khh = k + h * hd, *vhh = v + h * hd;
                    float al = ag[h], be = bg[h], lam = tanhf(P[lo->wedge_lam + h]), u[64];
                    for (uint32_t i = 0; i < hd; ++i) {
                        float ri = 0.0f; for (uint32_t c = 0; c < hd; ++c) ri += S[i*hd+c] * khh[c];
                        u[i] = be * (vhh[i] - al * ri);
                    }
                    for (uint32_t i = 0; i < hd; ++i) {
                        float *Si = S + i * hd, oi = 0.0f;
                        for (uint32_t c = 0; c < hd; ++c) {
                            Si[c] = al * Si[c] + u[i] * khh[c] - lam * khh[i] * u[c];
                            oi += Si[c] * qh[c];
                        }
                        oh[i] = oi;
                    }
                } else if (mk == MIX_DPROD2) {
                    const float *k1 = k + h*hd, *k2 = k + (H+h)*hd, *v1 = v + h*hd, *v2 = v + (H+h)*hd;
                    float al = ag[h], b1 = bg[h], b2 = bg[H+h];
                    for (uint32_t i = 0; i < hd; ++i) {
                        float *Si = S + i * hd, r1 = 0.0f;
                        for (uint32_t c = 0; c < hd; ++c) r1 += Si[c] * k1[c];
                        float u1 = b1 * (v1[i] - al * r1);
                        for (uint32_t c = 0; c < hd; ++c) Si[c] = al * Si[c] + u1 * k1[c];
                    }
                    for (uint32_t i = 0; i < hd; ++i) {
                        float *Si = S + i * hd, r2 = 0.0f, oi = 0.0f;
                        for (uint32_t c = 0; c < hd; ++c) r2 += Si[c] * k2[c];
                        float u2 = b2 * (v2[i] - r2);
                        for (uint32_t c = 0; c < hd; ++c) { Si[c] += u2 * k2[c]; oi += Si[c] * qh[c]; }
                        oh[i] = oi;
                    }
                }
            }
            for (uint32_t h = 0; h < H; ++h) {
                rms_vec(ctx_o + h * hd, P + lo->o_norm, ctx_o + h * hd, hd, cfg->rms_eps);
            }
            gemv_proj(m->pool, dc->use_f16c, d, d, P + lo->wg_out, W16(wg_out), xsrc, gate_o);
            for (uint32_t j = 0; j < d; ++j) ctx_o[j] *= sigm_f(gate_o[j]);
            gemv_proj(m->pool, dc->use_f16c, d, d, P + lo->wo, W16(wo), ctx_o, mix_o);
        }

        for (uint32_t j = 0; j < d; ++j) x[j] += mix_o[j];
        if (cfg->use_mhc) {
            float p2 = sigm_f(P[lo->mhc_logit + 1u]), q2 = 1.0f - p2;
            for (uint32_t j = 0; j < d; ++j) {
                float a = x[j], b = h_s1[j];
                x[j] = p2 * a + q2 * b; xs1[j] = q2 * a + p2 * b;
            }
        }
        rms_vec(x, P + lo->norm2, fn, d, cfg->rms_eps);
        gemv_proj(m->pool, dc->use_f16c, ffw, d, P + lo->w_gate, W16(w_gate), fn, fg);
        gemv_proj(m->pool, dc->use_f16c, ffw, d, P + lo->w_up,   W16(w_up),   fn, fu);
        for (uint32_t j = 0; j < ffw; ++j) fh[j] = (fg[j] * sigm_f(fg[j])) * fu[j];
        gemv_proj(m->pool, dc->use_f16c, d, ffw, P + lo->w_down, W16(w_down), fh, ff_o);
        if (cfg->use_moe) {
            uint32_t E = cfg->moe_experts, tk = cfg->moe_topk, de = cfg->moe_d_exp;
            float rl[32];
            gemv_proj(m->pool, dc->use_f16c, E, d, P + lo->moe_router, W16(moe_router), fn, rl);
            const float *bias = m->moe_bias + (size_t)l * E;
            int bi[4] = {0}; float bs[4] = {-1e30f, -1e30f, -1e30f, -1e30f};
            for (uint32_t e = 0; e < E; ++e) {
                float sc = rl[e] + bias[e];
                for (uint32_t kk = 0; kk < tk; ++kk) if (sc > bs[kk]) {
                    for (uint32_t s = tk - 1u; s > kk; --s) { bs[s] = bs[s-1u]; bi[s] = bi[s-1u]; }
                    bs[kk] = sc; bi[kk] = (int)e; break;
                }
            }
            float mx = -1e30f, pr[4], sm = 0.0f;
            for (uint32_t kk = 0; kk < tk; ++kk) if (rl[bi[kk]] > mx) mx = rl[bi[kk]];
            for (uint32_t kk = 0; kk < tk; ++kk) { pr[kk] = expf(rl[bi[kk]] - mx); sm += pr[kk]; }
            for (uint32_t kk = 0; kk < tk; ++kk) {
                int e = bi[kk]; float w = pr[kk] / sm, eo[1024];
                gemv_proj(m->pool, dc->use_f16c, de, d, P + lo->moe_egate + (size_t)e*de*d,
                          w16 ? (W16(moe_egate) + (size_t)e*de*d) : NULL, fn, fg);
                gemv_proj(m->pool, dc->use_f16c, de, d, P + lo->moe_eup + (size_t)e*de*d,
                          w16 ? (W16(moe_eup) + (size_t)e*de*d) : NULL, fn, fu);
                for (uint32_t j = 0; j < de; ++j) fh[j] = (fg[j] * sigm_f(fg[j])) * fu[j];
                gemv_proj(m->pool, dc->use_f16c, d, de, P + lo->moe_edown + (size_t)e*d*de,
                          w16 ? (W16(moe_edown) + (size_t)e*d*de) : NULL, fh, eo);
                for (uint32_t j = 0; j < d; ++j) ff_o[j] += w * eo[j];
            }
        }
        for (uint32_t j = 0; j < d; ++j) x[j] += ff_o[j];
        #undef W16
    }

    if (cfg->use_mhc) for (uint32_t j = 0; j < d; ++j) x[j] = 0.5f * (x[j] + xs1[j]);
    rms_vec(x, P + m->off_final_n, xn, d, cfg->rms_eps);
    gemv_proj(m->pool, dc->use_f16c, cfg->vocab, d, P + m->off_emb, dc->w16_emb, xn, logits_out);
}

static void run_real_decode_bench(const bcir_model *m, const uint16_t *prompt_toks, size_t n_prompt,
                                  uint32_t gen_steps, const char *tok_json_path,
                                  double *fp32_c_tps, double *fp32_asm_tps, double *f16c_tps,
                                  double *logit_cos, char *sample_out, size_t sample_cap) {
    uint32_t max_T = (uint32_t)(n_prompt + gen_steps + 8u);
    decode_ctx dc;
    decode_ctx_init(&dc, m, max_T, 1);

    /* Enforce byte-exact contract between allocated decode state and bcir_state_bytes_at_context */
    size_t expected_state = bcir_state_bytes_at_context(&m->cfg, max_T);
    if (dc.state_bytes_allocated != expected_state) {
        fprintf(stderr, "FATAL: decode state mismatch (%zu allocated vs %zu reported at T=%u)\n",
                dc.state_bytes_allocated, expected_state, max_T);
        decode_ctx_free(&dc);
        exit(1);
    }

    float *lg32 = (float *)malloc(m->cfg.vocab * 4u);
    float *lg16 = (float *)malloc(m->cfg.vocab * 4u);
    uint32_t *gen_ids = (uint32_t *)malloc((n_prompt + gen_steps) * 4u);

    /* 1. FP32 C KBLOCK decode (baseline) */
    dc.use_f16c = 0;
    decode_ctx_reset(&dc);
    for (size_t i = 0; i < n_prompt; ++i) {
        gen_ids[i] = prompt_toks[i];
        decode_step_1tok(&dc, prompt_toks[i], (uint32_t)i, lg32);
    }
    double t0 = now_s();
    for (uint32_t g = 0; g < gen_steps; ++g) {
        uint32_t best = 0;
        for (uint32_t v = 1; v < m->cfg.vocab; ++v) if (lg32[v] > lg32[best]) best = v;
        gen_ids[n_prompt + g] = best;
        decode_step_1tok(&dc, best, (uint32_t)(n_prompt + g), lg32);
    }
    *fp32_c_tps = (double)gen_steps / (now_s() - t0);

    /* 2. Matched-precision FP32 AVX2+FMA ASM GEMV decode (pure assembly gain at 4 B/wt) */
    dc.use_f16c = 1;
    decode_ctx_reset(&dc);
    for (size_t i = 0; i < n_prompt; ++i) decode_step_1tok(&dc, prompt_toks[i], (uint32_t)i, lg32);
    t0 = now_s();
    for (uint32_t g = 0; g < gen_steps; ++g) {
        uint32_t best = 0;
        for (uint32_t v = 1; v < m->cfg.vocab; ++v) if (lg32[v] > lg32[best]) best = v;
        decode_step_1tok(&dc, best, (uint32_t)(n_prompt + g), lg32);
    }
    *fp32_asm_tps = (double)gen_steps / (now_s() - t0);

    /* Capture exact matched prompt-end logits for FP32 ASM vs FP16 F16C ASM cosine */
    dc.use_f16c = 1;
    decode_ctx_reset(&dc);
    for (size_t i = 0; i < n_prompt; ++i) decode_step_1tok(&dc, prompt_toks[i], (uint32_t)i, lg32);

    /* 3. FP16 F16C AVX2+FMA ASM GEMV decode (2x byte reduction + F16C SIMD) */
    dc.use_f16c = 2;
    decode_ctx_reset(&dc);
    for (size_t i = 0; i < n_prompt; ++i) decode_step_1tok(&dc, prompt_toks[i], (uint32_t)i, lg16);

    double dot = 0.0, n32 = 0.0, n16 = 0.0;
    for (uint32_t v = 0; v < m->cfg.vocab; ++v) {
        dot += (double)lg32[v] * (double)lg16[v];
        n32 += (double)lg32[v] * (double)lg32[v];
        n16 += (double)lg16[v] * (double)lg16[v];
    }
    *logit_cos = dot / (sqrt(n32) * sqrt(n16) + 1e-30);

    t0 = now_s();
    for (uint32_t g = 0; g < gen_steps; ++g) {
        uint32_t best = 0;
        for (uint32_t v = 1; v < m->cfg.vocab; ++v) if (lg16[v] > lg16[best]) best = v;
        decode_step_1tok(&dc, best, (uint32_t)(n_prompt + g), lg16);
    }
    *f16c_tps = (double)gen_steps / (now_s() - t0);

    /* Decode generated sample text through BCIR's runtime/c/bcir_bpe.c */
    sample_out[0] = '\0';
    if (tok_json_path && tok_json_path[0]) {
        FILE *tf = fopen(tok_json_path, "rb");
        if (tf) {
            fseek(tf, 0, SEEK_END); long sz = ftell(tf); fseek(tf, 0, SEEK_SET);
            uint8_t *jb = (uint8_t *)malloc((size_t)sz);
            if (jb && fread(jb, 1, (size_t)sz, tf) == (size_t)sz) {
                bcir_bpe *tok = NULL; bcir_bpe_diag diag;
                if (bcir_bpe_load(jb, (size_t)sz, NULL, &tok, &diag) == BCIR_BPE_OK && tok) {
                    size_t wr = 0;
                    if (bcir_bpe_decode(tok, gen_ids, n_prompt + gen_steps, (uint8_t *)sample_out, sample_cap - 1u, &wr) == BCIR_BPE_OK) {
                        sample_out[wr] = '\0';
                    }
                    bcir_bpe_free(tok);
                }
            }
            free(jb); fclose(tf);
        }
    }

    decode_ctx_free(&dc);
    free(lg32); free(lg16); free(gen_ids);
}

static void verify_decode_parity(const bcir_model *m, const uint32_t *seq_toks, uint32_t T,
                                 const float *ref_logits, double *out_max_diff, int *out_state_exact) {
    decode_ctx dc;
    decode_ctx_init(&dc, m, T, 0);
    *out_state_exact = (dc.state_bytes_allocated == bcir_state_bytes_at_context(&m->cfg, T));
    dc.use_f16c = 1; /* FP32 AVX2+FMA ASM decode path */
    decode_ctx_reset(&dc);
    float *lg = (float *)malloc((size_t)m->cfg.vocab * 4u);
    double max_diff = 0.0;
    for (uint32_t t = 0; t < T; ++t) {
        decode_step_1tok(&dc, seq_toks[t], t, lg);
        const float *ref = ref_logits + (size_t)t * m->cfg.vocab;
        for (uint32_t v = 0; v < m->cfg.vocab; ++v) {
            double df = fabs((double)lg[v] - (double)ref[v]);
            if (df > max_diff) max_diff = df;
        }
    }
    *out_max_diff = max_diff;
    free(lg);
    decode_ctx_free(&dc);
}

/* ============================================================================
 * Shard Loader & Evaluation Helpers
 * ============================================================================ */
static uint16_t *load_u16_shard(const char *path, size_t *out_n) {
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    fseek(f, 0, SEEK_END);
    long sz = ftell(f);
    fseek(f, 0, SEEK_SET);
    size_t n = (size_t)sz / 2u;
    uint16_t *buf = (uint16_t *)malloc(n * 2u);
    if (!buf || fread(buf, 2u, n, f) != n) { free(buf); fclose(f); return NULL; }
    fclose(f);
    *out_n = n;
    return buf;
}

static double eval_shard_nll(bcir_model *m, const uint16_t *shard, size_t n_toks,
                             uint32_t B, uint32_t T, int max_batches) {
    bcir_act_buf *ab = alloc_acts(m, B, T, 0);
    size_t N = (size_t)B * T;
    uint32_t *x = (uint32_t *)malloc(N * 4u);
    uint32_t *y = (uint32_t *)malloc(N * 4u);
    size_t stride = (n_toks - (size_t)T - 1u) / (size_t)(max_batches * (int)B);
    if (stride < 1u) stride = 1u;
    double tot = 0.0;
    int done = 0;
    for (int bi = 0; bi < max_batches; ++bi) {
        for (uint32_t b = 0; b < B; ++b) {
            size_t off = ((size_t)(bi * (int)B + (int)b) * stride) % (n_toks - T - 1u);
            for (uint32_t t = 0; t < T; ++t) {
                x[(size_t)b * T + t] = shard[off + t];
                y[(size_t)b * T + t] = shard[off + t + 1u];
            }
        }
        tot += model_forward_backward(m, ab, x, y, NULL, B, T, 0, 0, NULL);
        done++;
    }
    free(x); free(y); free_acts(ab, m->cfg.layers);
    return tot / (double)done;
}

/* Closed-book fact probe evaluator (pre-tokenized prompt+target pairs in binary/text file) */
static void eval_fact_probe(bcir_model *m, const char *probe_tok_path,
                            double *top1_acc, double *top5_acc, double *mean_nll, int *n_eval) {
    *top1_acc = 0.0; *top5_acc = 0.0; *mean_nll = 0.0; *n_eval = 0;
    if (!probe_tok_path || !probe_tok_path[0]) return;
    FILE *f = fopen(probe_tok_path, "r");
    if (!f) return;
    uint32_t T_cap = 128u;
    bcir_act_buf *ab = alloc_acts(m, 1, T_cap, 0);
    uint32_t toks[128], tgts[128];
    uint8_t mask[128];
    int n_tot = 0, c1 = 0, c5 = 0;
    double nll_sum = 0.0;
    char line[4096];
    while (fgets(line, sizeof(line), f)) {
        /* Format: <target_tok_id> <n_prefix> <p0> <p1> ... */
        char *p = line;
        uint32_t tgt = (uint32_t)strtoul(p, &p, 10);
        uint32_t np = (uint32_t)strtoul(p, &p, 10);
        if (np == 0u || np >= T_cap) continue;
        memset(toks, 0, sizeof(toks)); memset(tgts, 0, sizeof(tgts)); memset(mask, 0, sizeof(mask));
        for (uint32_t i = 0; i < np; ++i) toks[i] = (uint32_t)strtoul(p, &p, 10);
        tgts[np - 1u] = tgt; mask[np - 1u] = 1u;
        double nll = model_forward_backward(m, ab, toks, tgts, mask, 1, T_cap, 0, 0, NULL);
        const float *lg = ab->logits + (size_t)(np - 1u) * m->cfg.vocab;
        float tv = lg[tgt];
        int higher = 0;
        for (uint32_t v = 0; v < m->cfg.vocab; ++v) if (lg[v] > tv) higher++;
        if (higher == 0) c1++;
        if (higher < 5) c5++;
        nll_sum += nll;
        n_tot++;
    }
    fclose(f); free_acts(ab, m->cfg.layers);
    if (n_tot > 0) {
        *top1_acc = (double)c1 / (double)n_tot;
        *top5_acc = (double)c5 / (double)n_tot;
        *mean_nll = nll_sum / (double)n_tot;
        *n_eval = n_tot;
    }
}

static void print_json_escaped(const char *s) {
    putchar('"');
    for (; *s; ++s) {
        unsigned char c = (unsigned char)*s;
        if (c == '"') fputs("\\\"", stdout);
        else if (c == '\\') fputs("\\\\", stdout);
        else if (c == '\n') fputs("\\n", stdout);
        else if (c == '\r') fputs("\\r", stdout);
        else if (c == '\t') fputs("\\t", stdout);
        else if (c >= 0x20 && c < 0x7f) putchar((int)c);
    }
    putchar('"');
}

/* ============================================================================
 * Main CLI Entrypoint
 * ============================================================================ */
int main(int argc, char **argv) {
    const char *mode = "r0";
    const char *arm_str = "B0";
    const char *train_path = "", *val_gen_path = "", *val_tech_path = "";
    const char *save_ckpt = "", *load_ckpt = "", *tok_json = "", *fact_toks = "";
    uint32_t vocab = 256, d = 128, heads = 4, kv_heads = 2, layers = 4, ff = 0, match_ff_b0 = 288;
    uint32_t batch = 8, seq_len = 128, swa_win = 64, steps = 200, seed = 101, threads = 2;
    int use_moe = 0, use_f16c = 0, eval_extrap = 0, bench_dec = 0;
    uint32_t moe_e = 8, moe_tk = 2, moe_de = 0;
    float lr = 2e-3f, wd = 0.1f, clip = 1.0f;
    double bpt_gen = 3.213, bpt_tech = 3.213;

    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--gradcheck") == 0) return run_gradcheck_all();
        else if (strcmp(argv[i], "--mode") == 0 && i + 1 < argc) mode = argv[++i];
        else if (strcmp(argv[i], "--arm") == 0 && i + 1 < argc) arm_str = argv[++i];
        else if (strcmp(argv[i], "--vocab") == 0 && i + 1 < argc) vocab = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--d") == 0 && i + 1 < argc) d = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--heads") == 0 && i + 1 < argc) heads = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--kv-heads") == 0 && i + 1 < argc) kv_heads = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--layers") == 0 && i + 1 < argc) layers = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--ff") == 0 && i + 1 < argc) ff = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--match-ff-b0") == 0 && i + 1 < argc) match_ff_b0 = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--batch") == 0 && i + 1 < argc) batch = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--seq-len") == 0 && i + 1 < argc) seq_len = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--swa-win") == 0 && i + 1 < argc) swa_win = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--steps") == 0 && i + 1 < argc) steps = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--seed") == 0 && i + 1 < argc) seed = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--threads") == 0 && i + 1 < argc) threads = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--lr") == 0 && i + 1 < argc) lr = (float)atof(argv[++i]);
        else if (strcmp(argv[i], "--wd") == 0 && i + 1 < argc) wd = (float)atof(argv[++i]);
        else if (strcmp(argv[i], "--moe") == 0) use_moe = 1;
        else if (strcmp(argv[i], "--moe-experts") == 0 && i + 1 < argc) moe_e = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--moe-topk") == 0 && i + 1 < argc) moe_tk = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--moe-de") == 0 && i + 1 < argc) moe_de = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--f16c-opt") == 0) use_f16c = 1;
        else if (strcmp(argv[i], "--train-bin") == 0 && i + 1 < argc) train_path = argv[++i];
        else if (strcmp(argv[i], "--val-gen-bin") == 0 && i + 1 < argc) val_gen_path = argv[++i];
        else if (strcmp(argv[i], "--val-tech-bin") == 0 && i + 1 < argc) val_tech_path = argv[++i];
        else if (strcmp(argv[i], "--bpt-gen") == 0 && i + 1 < argc) bpt_gen = atof(argv[++i]);
        else if (strcmp(argv[i], "--bpt-tech") == 0 && i + 1 < argc) bpt_tech = atof(argv[++i]);
        else if (strcmp(argv[i], "--save-ckpt") == 0 && i + 1 < argc) save_ckpt = argv[++i];
        else if (strcmp(argv[i], "--load-ckpt") == 0 && i + 1 < argc) load_ckpt = argv[++i];
        else if (strcmp(argv[i], "--tokenizer") == 0 && i + 1 < argc) tok_json = argv[++i];
        else if (strcmp(argv[i], "--fact-toks") == 0 && i + 1 < argc) fact_toks = argv[++i];
        else if (strcmp(argv[i], "--eval-extrap") == 0) eval_extrap = 1;
        else if (strcmp(argv[i], "--bench-decode") == 0) bench_dec = 1;
    }

    size_t psz = (threads > 1u) ? bcir_tensor_pool_size(threads) : 0u;
    void *pmem = psz ? calloc(1u, psz) : NULL;
    bcir_tensor_pool *pool = pmem ? bcir_tensor_pool_init(pmem, psz, threads) : NULL;

    if (strcmp(mode, "eval-ckpt") == 0) {
        if (!load_ckpt[0]) { fprintf(stderr, "--load-ckpt required for --mode eval-ckpt\n"); return 2; }
        bcir_model me;
        if (!bcir_model_load(&me, load_ckpt, pool)) {
            fprintf(stderr, "failed to load checkpoint: %s\n", load_ckpt);
            return 1;
        }
        double fp_top1 = 0.0, fp_top5 = 0.0, fp_nll = 0.0; int fp_n = 0;
        if (fact_toks[0]) eval_fact_probe(&me, fact_toks, &fp_top1, &fp_top5, &fp_nll, &fp_n);

        double dec_fp32_c = 0.0, dec_fp32_asm = 0.0, dec_f16c = 0.0, dec_cos = 0.0;
        char sample_txt[2048]; sample_txt[0] = '\0';
        if (bench_dec) {
            size_t n_vg = 0;
            uint16_t *vg = load_u16_shard(val_gen_path, &n_vg);
            if (!vg) { fprintf(stderr, "val_gen_bin load error: %s\n", val_gen_path); return 1; }
            run_real_decode_bench(&me, vg, 32u, 48u, tok_json,
                                  &dec_fp32_c, &dec_fp32_asm, &dec_f16c, &dec_cos,
                                  sample_txt, sizeof(sample_txt));
            free(vg);
        }

        printf("{\n  \"mode\":\"eval-ckpt\",\"arm\":\"%s\",\"moe\":%s,\"params\":%zu,\"step\":%llu,\n",
               bcir_arm_name(me.cfg.arm), me.cfg.use_moe ? "true" : "false",
               me.n_params, (unsigned long long)me.step);
        printf("  \"state_bytes_4k\":%zu,\n", bcir_state_bytes_at_context(&me.cfg, 4096u));
        printf("  \"fact_probe\":{\"n\":%d,\"top1\":%.4f,\"top5\":%.4f,\"nll\":%.5f},\n",
               fp_n, fp_top1, fp_top5, fp_nll);
        printf("  \"decode\":{\"fp32_c_tok_s\":%.2f,\"fp32_asm_tok_s\":%.2f,\"f16c_tok_s\":%.2f,"
               "\"pure_asm_speedup\":%.3f,\"f16c_vs_fp32_asm\":%.3f,\"f16c_vs_fp32_c\":%.3f,"
               "\"logit_cosine\":%.6f,\"sample\":",
               dec_fp32_c, dec_fp32_asm, dec_f16c,
               dec_fp32_c > 0 ? (dec_fp32_asm / dec_fp32_c) : 0.0,
               dec_fp32_asm > 0 ? (dec_f16c / dec_fp32_asm) : 0.0,
               dec_fp32_c > 0 ? (dec_f16c / dec_fp32_c) : 0.0, dec_cos);
        print_json_escaped(sample_txt);
        printf("}\n}\n");

        bcir_model_free(&me);
        bcir_tensor_pool_stop(pool);
        free(pmem);
        return 0;
    }

    bcir_arm_id arm = bcir_arm_from_name(arm_str);
    if (ff == 0u) ff = bcir_match_ff_for_arm(arm, d, heads, kv_heads, layers, match_ff_b0);
    if (use_moe && moe_de == 0u) {
        /* Match active FFN width: (1 shared + topk routed) * moe_de ~= ff */
        moe_de = ((ff / (1u + moe_tk) + 8u) / 16u) * 16u;
        if (moe_de < 32u) moe_de = 32u;
    }

    bcir_model_cfg cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.arm = arm; cfg.vocab = vocab; cfg.d = d; cfg.heads = heads; cfg.kv_heads = kv_heads;
    cfg.layers = layers; cfg.ff = ff; cfg.swa_window = swa_win; cfg.mla_dc = d / 2u;
    cfg.batch = batch; cfg.seq_len = seq_len;
    cfg.use_moe = use_moe; cfg.moe_experts = moe_e; cfg.moe_topk = moe_tk; cfg.moe_d_exp = moe_de;
    cfg.use_f16c_opt = use_f16c; cfg.rms_eps = 1e-5f; cfg.rope_base = 10000.0f;

    bcir_model m;
    if (!bcir_model_init(&m, &cfg, seed, pool)) { fprintf(stderr, "init failed\n"); return 1; }
    bcir_act_buf *ab = alloc_acts(&m, batch, seq_len, 1);

    if (strcmp(mode, "r0") == 0) {
        size_t N = (size_t)batch * seq_len;
        uint32_t *toks = (uint32_t *)malloc(N * 4u);
        uint32_t *tgts = (uint32_t *)malloc(N * 4u);
        uint8_t  *mask = (uint8_t *)malloc(N);
        uint64_t rng = 0x123456789ABCDEF0ULL ^ ((uint64_t)seed * 6364136223846793005ULL);
        uint32_t warm = steps / 10u; if (warm < 5u) warm = 5u;
        double t0 = now_s();
        double last_loss = 0.0, max_gn = 0.0, last_rms = 0.0;
        int nan_inf = 0;

        for (uint32_t st = 0; st < steps; ++st) {
            float cur_lr = (st < warm) ? (lr * (float)(st + 1u) / (float)warm)
                : (lr * (0.1f + 0.9f * 0.5f * (1.0f + cosf(3.14159265f * (float)(st - warm) / (float)(steps - warm)))));
            gen_r0_batch(&rng, -1, batch, seq_len, toks, tgts, mask);
            last_loss = model_forward_backward(&m, ab, toks, tgts, mask, batch, seq_len, 1, 1, &last_rms);
            double gn = adamw_step(&m, cur_lr, wd, clip);
            if (!isfinite(last_loss) || !isfinite(gn)) nan_inf++;
            if (gn > max_gn) max_gn = gn;
        }
        double elapsed = now_s() - t0;
        double acc_single = eval_r0_task(&m, ab, 0, 12, batch, seq_len);
        double acc_4pair  = eval_r0_task(&m, ab, 1, 12, batch, seq_len);
        double acc_swap   = eval_r0_task(&m, ab, 2, 12, batch, seq_len);
        double acc_mqar8  = eval_r0_task(&m, ab, 3, 12, batch, seq_len);
        double acc_mqar16 = eval_r0_task(&m, ab, 4, 12, batch, seq_len);

        printf("{\n  \"mode\":\"r0\",\"arm\":\"%s\",\"seed\":%u,\"params\":%zu,\"non_embed_params\":%zu,"
               "\"ff\":%u,\"steps\":%u,\"tokens\":%zu,\"elapsed_s\":%.3f,\"tok_s\":%.1f,"
               "\"final_train_loss\":%.5f,\"max_grad_norm\":%.4f,\"final_act_rms\":%.4f,\"nan_inf\":%d,"
               "\"state_bytes_4k\":%zu,\"rss_mib\":%.1f,"
               "\"acc\":{\"kv_single\":%.4f,\"kv_4pair\":%.4f,\"value_swap\":%.4f,\"mqar_8\":%.4f,\"mqar_16\":%.4f}\n}\n",
               bcir_arm_name(arm), seed, m.n_params, m.n_non_embed_params, ff, steps,
               (size_t)steps * N, elapsed, ((double)steps * (double)N) / elapsed,
               last_loss, max_gn, last_rms, nan_inf, bcir_state_bytes_at_context(&m.cfg, 4096u),
               peak_rss_mib(), acc_single, acc_4pair, acc_swap, acc_mqar8, acc_mqar16);
        free(toks); free(tgts); free(mask);
    } else if (strcmp(mode, "lm") == 0) {
        size_t n_tr = 0, n_vg = 0, n_vt = 0;
        uint16_t *tr = load_u16_shard(train_path, &n_tr);
        uint16_t *vg = load_u16_shard(val_gen_path, &n_vg);
        uint16_t *vt = load_u16_shard(val_tech_path, &n_vt);
        if (!tr || !vg || !vt) { fprintf(stderr, "shard load error\n"); return 1; }

        size_t N = (size_t)batch * seq_len;
        uint32_t *toks = (uint32_t *)malloc(N * 4u);
        uint32_t *tgts = (uint32_t *)malloc(N * 4u);
        uint64_t rng = 0xCAFEBABE12345678ULL ^ ((uint64_t)seed * 6364136223846793005ULL);
        uint32_t warm = steps / 15u; if (warm < 4u) warm = 4u;
        uint32_t log_every = steps / 10u; if (log_every < 1u) log_every = 1u;

        /* Pre-allocate curve buffer */
        typedef struct { uint32_t step; size_t tokens; double wall_s; double tr_loss; double vg_nll; double vt_nll; double gn; } pt_t;
        pt_t curve[64]; int n_curve = 0;

        double t0 = now_s();
        double last_loss = 0.0, max_gn = 0.0, last_rms = 0.0;
        int nan_inf = 0;

        for (uint32_t st = 0; st < steps; ++st) {
            float cur_lr = (st < warm) ? (lr * (float)(st + 1u) / (float)warm)
                : (lr * (0.1f + 0.9f * 0.5f * (1.0f + cosf(3.14159265f * (float)(st - warm) / (float)(steps - warm)))));
            for (uint32_t b = 0; b < batch; ++b) {
                size_t off = (size_t)(rng_next(&rng) % (n_tr - seq_len - 1u));
                for (uint32_t t = 0; t < seq_len; ++t) {
                    toks[(size_t)b * seq_len + t] = tr[off + t];
                    tgts[(size_t)b * seq_len + t] = tr[off + t + 1u];
                }
            }
            last_loss = model_forward_backward(&m, ab, toks, tgts, NULL, batch, seq_len, 1, 1, &last_rms);
            double gn = adamw_step(&m, cur_lr, wd, clip);
            if (!isfinite(last_loss) || !isfinite(gn)) nan_inf++;
            if (gn > max_gn) max_gn = gn;

            if (((st + 1u) % log_every == 0u || st + 1u == steps) && n_curve < 64) {
                double w_now = now_s() - t0;
                double l_vg = eval_shard_nll(&m, vg, n_vg, batch, seq_len, 6);
                double l_vt = eval_shard_nll(&m, vt, n_vt, batch, seq_len, 4);
                curve[n_curve++] = (pt_t){ st + 1u, (size_t)(st + 1u) * N, w_now, last_loss, l_vg, l_vt, gn };
            }
        }
        double train_wall = now_s() - t0;
        /* Capture isolated training peak RSS BEFORE checkpoint reload, 2x/4x extrapolation,
         * fact-probe evaluation, and B=1 decode benchmarking so memory comparisons across
         * optimizers (FP32 vs F16C) reflect training working set only! */
        double train_rss_mib = peak_rss_mib();

        if (save_ckpt[0]) bcir_model_save(&m, save_ckpt);

        /* Reload exact saved checkpoint if saved (proving exact checkpoint parity!) */
        bcir_model m_eval;
        bcir_model *me = &m;
        if (save_ckpt[0]) {
            if (!bcir_model_load(&m_eval, save_ckpt, pool)) { fprintf(stderr, "ckpt reload failed\n"); return 1; }
            me = &m_eval;
        }

        double final_vg = eval_shard_nll(me, vg, n_vg, batch, seq_len, 16);
        double final_vt = eval_shard_nll(me, vt, n_vt, batch, seq_len, 10);
        double bpb_vg = final_vg / (log(2.0) * bpt_gen);
        double bpb_vt = final_vt / (log(2.0) * bpt_tech);

        double extrap_2x = 0.0, extrap_4x = 0.0;
        if (eval_extrap) {
            extrap_2x = eval_shard_nll(me, vg, n_vg, 2u, seq_len * 2u, 6);
            extrap_4x = eval_shard_nll(me, vg, n_vg, 1u, seq_len * 4u, 4);
        }

        double fp_top1 = 0.0, fp_top5 = 0.0, fp_nll = 0.0; int fp_n = 0;
        if (fact_toks[0]) eval_fact_probe(me, fact_toks, &fp_top1, &fp_top5, &fp_nll, &fp_n);

        double dec_fp32_c = 0.0, dec_fp32_asm = 0.0, dec_f16c = 0.0, dec_cos = 0.0;
        char sample_txt[2048]; sample_txt[0] = '\0';
        if (bench_dec) {
            run_real_decode_bench(me, vg, 32u, 48u, tok_json, &dec_fp32_c, &dec_fp32_asm, &dec_f16c, &dec_cos, sample_txt, sizeof(sample_txt));
        }

        /* Effective FLOP/s: ~6 * N_active * tokens */
        double train_tok_s = ((double)steps * (double)N) / train_wall;
        double est_gflops = (6.0 * (double)m.n_active_params * train_tok_s) / 1e9;

        printf("{\n  \"mode\":\"lm\",\"arm\":\"%s\",\"moe\":%s,\"f16c_opt\":%s,\"seed\":%u,\"lr\":%.6g,\n",
               bcir_arm_name(arm), use_moe ? "true" : "false", use_f16c ? "true" : "false", seed, lr);
        printf("  \"params\":%zu,\"non_embed_params\":%zu,\"active_params\":%zu,\"ff\":%u,\"moe_de\":%u,\n",
               m.n_params, m.n_non_embed_params, m.n_active_params, ff, moe_de);
        printf("  \"steps\":%u,\"tokens\":%zu,\"train_wall_s\":%.3f,\"train_tok_s\":%.1f,\"est_gflops\":%.2f,\n",
               steps, (size_t)steps * N, train_wall, train_tok_s, est_gflops);
        printf("  \"val_general_nll\":%.5f,\"val_general_bpb\":%.5f,\"val_tech_nll\":%.5f,\"val_tech_bpb\":%.5f,\n",
               final_vg, bpb_vg, final_vt, bpb_vt);
        printf("  \"extrap_2x_nll\":%.5f,\"extrap_4x_nll\":%.5f,\n", extrap_2x, extrap_4x);
        printf("  \"fact_probe\":{\"n\":%d,\"top1\":%.4f,\"top5\":%.4f,\"nll\":%.5f},\n", fp_n, fp_top1, fp_top5, fp_nll);
        printf("  \"decode\":{\"fp32_c_tok_s\":%.2f,\"fp32_asm_tok_s\":%.2f,\"f16c_tok_s\":%.2f,"
               "\"pure_asm_speedup\":%.3f,\"f16c_vs_fp32_asm\":%.3f,\"f16c_vs_fp32_c\":%.3f,\"logit_cosine\":%.6f,\"sample\":",
               dec_fp32_c, dec_fp32_asm, dec_f16c,
               dec_fp32_c > 0 ? (dec_fp32_asm / dec_fp32_c) : 0.0,
               dec_fp32_asm > 0 ? (dec_f16c / dec_fp32_asm) : 0.0,
               dec_fp32_c > 0 ? (dec_f16c / dec_fp32_c) : 0.0, dec_cos);
        print_json_escaped(sample_txt);
        printf("},\n");
        printf("  \"health\":{\"max_grad_norm\":%.4f,\"final_act_rms\":%.4f,\"nan_inf\":%d,\"train_rss_mib\":%.1f,\"rss_mib\":%.1f,\"state_bytes_4k\":%zu},\n",
               max_gn, last_rms, nan_inf, train_rss_mib, peak_rss_mib(), bcir_state_bytes_at_context(&m.cfg, 4096u));
        printf("  \"curve\":[\n");
        for (int c = 0; c < n_curve; ++c) {
            printf("    {\"step\":%u,\"tokens\":%zu,\"wall_s\":%.2f,\"tr_loss\":%.5f,\"vg_nll\":%.5f,\"vg_bpb\":%.5f,\"vt_nll\":%.5f,\"gn\":%.4f}%s\n",
                   curve[c].step, curve[c].tokens, curve[c].wall_s, curve[c].tr_loss,
                   curve[c].vg_nll, curve[c].vg_nll / (log(2.0) * bpt_gen), curve[c].vt_nll, curve[c].gn,
                   (c + 1 < n_curve) ? "," : "");
        }
        printf("  ]\n}\n");

        if (me == &m_eval) bcir_model_free(&m_eval);
        free(toks); free(tgts); free(tr); free(vg); free(vt);
    }

    free_acts(ab, cfg.layers);
    bcir_model_free(&m);
    bcir_tensor_pool_stop(pool);
    free(pmem);
    return 0;
}
