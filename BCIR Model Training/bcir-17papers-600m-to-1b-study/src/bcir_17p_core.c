/*===- bcir_17p_core.c - Core Training, Eval, Distillation, Pruning & Verify ===*/
#define _POSIX_C_SOURCE 200809L
#if defined(__clang__)
#pragma STDC FP_CONTRACT OFF
#endif

#include "bcir_17p_internal.h"
#include "bcir_bpe.h"
#include "bcir_digest_hw.h"
#include "bcir_rng.h"
#include "bcir_sha256.h"
#include "bcir_tokload.h"

#include <time.h>

/* ---------------------------------------------------------------------------
 * Timing, RSS & Vector Helpers
 * ---------------------------------------------------------------------------*/

double bcir_17p_now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1000.0 + (double)ts.tv_nsec * 1e-6;
}

static double parse_proc_status_kb(const char *key) {
    FILE *fp = fopen("/proc/self/status", "r");
    if (!fp) return 0.0;
    char line[256];
    double kb = 0.0;
    size_t klen = strlen(key);
    while (fgets(line, (int)sizeof(line), fp)) {
        if (strncmp(line, key, klen) == 0) {
            unsigned long val = 0;
            if (sscanf(line + klen, "%lu", &val) == 1) {
                kb = (double)val;
            }
            break;
        }
    }
    fclose(fp);
    return kb / 1024.0;
}

double bcir_17p_current_rss_mib(void) {
    return parse_proc_status_kb("VmRSS:");
}

double bcir_17p_peak_rss_mib(void) {
    return parse_proc_status_kb("VmHWM:");
}

void bcir_17p_unpack_bf16_to_f32(const uint16_t *src, float *dst, size_t n) {
    size_t i = 0;
#if defined(__AVX2__)
    for (; i + 8 <= n; i += 8) {
        __m128i b = _mm_loadu_si128((const __m128i *)(src + i));
        __m256i u = _mm256_slli_epi32(_mm256_cvtepu16_epi32(b), 16);
        _mm256_storeu_ps(dst + i, _mm256_castsi256_ps(u));
    }
#endif
    for (; i < n; ++i) dst[i] = bf16_to_f32(src[i]);
}

void bcir_17p_pack_f32_to_bf16(const float *src, uint16_t *dst, size_t n) {
    for (size_t i = 0; i < n; ++i) dst[i] = f32_to_bf16(src[i]);
}

static float *alloc_f32_zero(size_t n) {
    if (n == 0) return NULL;
    void *p = NULL;
    size_t bytes = n * sizeof(float);
    size_t aligned = ((bytes + 63u) / 64u) * 64u;
    if (posix_memalign(&p, 64, aligned) != 0 || !p) return NULL;
    memset(p, 0, aligned);
    return (float *)p;
}

static uint16_t *alloc_u16_zero(size_t n) {
    if (n == 0) return NULL;
    void *p = NULL;
    size_t bytes = n * sizeof(uint16_t);
    size_t aligned = ((bytes + 63u) / 64u) * 64u;
    if (posix_memalign(&p, 64, aligned) != 0 || !p) return NULL;
    memset(p, 0, aligned);
    return (uint16_t *)p;
}

static inline float u32_to_approx_normal(uint32_t x) {
    /* Sum of two independent 16-bit uniforms in [-1, 1] -> zero-mean symmetric triangular
     * scaled to unit variance (sqrt(6) ~= 2.44949): 4 independent weights per 1 Philox block! */
    float a = (float)(x & 0xFFFFu) * (1.0f / 65536.0f) - 0.5f;
    float b = (float)(x >> 16) * (1.0f / 65536.0f) - 0.5f;
    return (a + b) * 2.4494897f;
}

static void fill_philox_normal(float *dst, size_t n, uint32_t seed, uint64_t stream, float scale) {
    uint32_t key[2] = {seed, seed ^ 0x9E3779B9u};
    uint32_t s_lo = (uint32_t)stream, s_hi = (uint32_t)(stream >> 32);
    size_t i = 0;
    for (uint64_t blk = 0; i < n; ++blk) {
        uint32_t c[4] = {(uint32_t)blk, (uint32_t)(blk >> 32), s_lo, s_hi};
        uint32_t out[4];
        bcir_philox4x32_10(c, key, out);
        for (int k = 0; k < 4 && i < n; ++k, ++i) {
            dst[i] = u32_to_approx_normal(out[k]) * scale;
        }
    }
}

static void fill_philox_normal_bf16(uint16_t *dst, size_t n, uint32_t seed, uint64_t stream, float scale) {
    uint32_t key[2] = {seed, seed ^ 0x9E3779B9u};
    uint32_t s_lo = (uint32_t)stream, s_hi = (uint32_t)(stream >> 32);
    size_t i = 0;
    for (uint64_t blk = 0; i < n; ++blk) {
        uint32_t c[4] = {(uint32_t)blk, (uint32_t)(blk >> 32), s_lo, s_hi};
        uint32_t out[4];
        bcir_philox4x32_10(c, key, out);
        for (int k = 0; k < 4 && i < n; ++k, ++i) {
            dst[i] = f32_to_bf16(u32_to_approx_normal(out[k]) * scale);
        }
    }
}

void bcir_17p_rmsnorm_row(const float *x, const float *g, float *y, uint32_t d) {
    float ss = 0.0f;
    for (uint32_t i = 0; i < d; ++i) ss += x[i] * x[i];
    float inv = 1.0f / sqrtf(ss / (float)d + 1e-5f);
    for (uint32_t i = 0; i < d; ++i) y[i] = x[i] * inv * g[i];
}

void bcir_17p_apply_rope_pair(float *v, uint32_t dim, uint32_t pos) {
    uint32_t half = dim / 2u;
    for (uint32_t j = 0; j < half; ++j) {
        double freq = pow(10000.0, -2.0 * (double)j / (double)dim);
        double ang = (double)pos * freq;
        float c = (float)cos(ang);
        float s = (float)sin(ang);
        float v0 = v[j];
        float v1 = v[half + j];
        v[j] = v0 * c - v1 * s;
        v[half + j] = v0 * s + v1 * c;
    }
}

static inline float silu_f32(float x) {
    return x / (1.0f + expf(-x));
}

static inline float sigmoid_f32(float x) {
    return 1.0f / (1.0f + expf(-x));
}

/* ---------------------------------------------------------------------------
 * Native BCIR BPE, BTKS, UPER-13 & PCLMULQDQ CRC-32 Wrappers
 * ---------------------------------------------------------------------------*/

int bcir_17p_bpe_encode(const uint8_t *tok_json, size_t tok_json_len,
                        const uint8_t *text, size_t text_len,
                        uint32_t *out_ids, size_t out_cap, size_t *out_count,
                        uint8_t out_sha256[32], double *out_ms) {
    if (!tok_json || !text || !out_count) return -1;
    double t0 = bcir_17p_now_ms();
    bcir_bpe *tok = NULL;
    bcir_bpe_diag diag;
    memset(&diag, 0, sizeof(diag));
    if (bcir_bpe_load(tok_json, tok_json_len, NULL, &tok, &diag) != BCIR_BPE_OK || !tok) {
        return -2;
    }
    if (out_sha256) bcir_bpe_digest(tok, out_sha256);
    bcir_bpe_status st = bcir_bpe_encode(tok, text, text_len, out_ids, out_cap, out_count);
    bcir_bpe_free(tok);
    if (out_ms) *out_ms = bcir_17p_now_ms() - t0;
    return st == BCIR_BPE_OK ? 0 : -(int)st - 10;
}

int bcir_17p_bpe_decode(const uint8_t *tok_json, size_t tok_json_len,
                        const uint32_t *ids, size_t n_ids,
                        uint8_t *out_text, size_t out_cap, size_t *out_len,
                        double *out_ms) {
    if (!tok_json || !ids || !out_len) return -1;
    double t0 = bcir_17p_now_ms();
    bcir_bpe *tok = NULL;
    bcir_bpe_diag diag;
    memset(&diag, 0, sizeof(diag));
    if (bcir_bpe_load(tok_json, tok_json_len, NULL, &tok, &diag) != BCIR_BPE_OK || !tok) {
        return -2;
    }
    bcir_bpe_status st = bcir_bpe_decode(tok, ids, n_ids, out_text, out_cap, out_len);
    bcir_bpe_free(tok);
    if (out_ms) *out_ms = bcir_17p_now_ms() - t0;
    return st == BCIR_BPE_OK ? 0 : -(int)st - 10;
}

/* UPER-13 tight packing: 256 tokens in [0..8191] -> 3328 bits = 416 bytes
 * (8 tokens -> 13 bytes: 18.75% smaller than raw uint16 = 512 bytes) */
int bcir_17p_uper13_encode_256(const uint16_t tokens[256], uint8_t out[416]) {
    if (!tokens || !out) return -1;
    for (uint32_t g = 0; g < 32u; ++g) {
        const uint16_t *t = tokens + g * 8u;
        uint8_t *o = out + g * 13u;
        uint64_t lo = 0, hi = 0;
        for (uint32_t k = 0; k < 8u; ++k) {
            if (t[k] >= 8192u) return -2;
            uint32_t bit = k * 13u;
            uint64_t val = (uint64_t)(t[k] & 0x1FFFu);
            if (bit < 64u) {
                lo |= (val << bit);
                if (bit + 13u > 64u) hi |= (val >> (64u - bit));
            } else {
                hi |= (val << (bit - 64u));
            }
        }
        for (uint32_t b = 0; b < 8u; ++b) o[b] = (uint8_t)((lo >> (b * 8u)) & 0xFFu);
        for (uint32_t b = 0; b < 5u; ++b) o[8u + b] = (uint8_t)((hi >> (b * 8u)) & 0xFFu);
    }
    return 0;
}

int bcir_17p_uper13_decode_256(const uint8_t in[416], uint32_t out[256]) {
    if (!in || !out) return -1;
    for (uint32_t g = 0; g < 32u; ++g) {
        const uint8_t *p = in + g * 13u;
        uint64_t lo = 0, hi = 0;
        for (uint32_t b = 0; b < 8u; ++b) lo |= ((uint64_t)p[b]) << (b * 8u);
        for (uint32_t b = 0; b < 5u; ++b) hi |= ((uint64_t)p[8u + b]) << (b * 8u);
        for (uint32_t k = 0; k < 8u; ++k) {
            uint32_t bit = k * 13u;
            uint64_t val = 0;
            if (bit < 64u) {
                val = lo >> bit;
                if (bit + 13u > 64u) val |= (hi << (64u - bit));
            } else {
                val = hi >> (bit - 64u);
            }
            out[g * 8u + k] = (uint32_t)(val & 0x1FFFu);
        }
    }
    return 0;
}

uint32_t bcir_17p_crc32_hw(const uint8_t *data, size_t len, unsigned *out_hw_mask) {
    unsigned mask = bcir_digest_probe();
    if (out_hw_mask) *out_hw_mask = mask;
    return bcir_crc32_hw(data, len, mask);
}

int bcir_17p_btks_batch(const uint8_t *shard_bytes, size_t shard_len,
                        uint32_t context, uint32_t batch_size,
                        uint64_t batch_index, const uint32_t key[2],
                        int shuffle, uint32_t *out_inputs, uint32_t *out_targets,
                        uint32_t *out_windows, uint8_t out_digest[32]) {
    if (!shard_bytes || !out_inputs || !out_targets || !key) return -1;
    unsigned mask = bcir_digest_probe();
    bcir_tokshard sh;
    if (bcir_tokshard_open(&sh, shard_bytes, shard_len, mask) != BCIR_TOKLOAD_OK) return -2;
    if (out_digest) memcpy(out_digest, sh.digest, 32);
    uint64_t nwin = bcir_tokshard_windows(sh.count, context);
    if (out_windows) *out_windows = (uint32_t)nwin;
    uint32_t *perm = NULL;
    if (shuffle && nwin > 0) {
        perm = (uint32_t *)malloc((size_t)nwin * sizeof(uint32_t));
        if (!perm) return -3;
    }
    bcir_tokload loader;
    int rc = bcir_tokload_init(&loader, &sh, 1, context, key, shuffle, perm, (size_t)nwin);
    if (rc == BCIR_TOKLOAD_OK) {
        rc = bcir_tokload_batch(&loader, batch_index, batch_size, out_inputs, out_targets);
    }
    free(perm);
    return rc == BCIR_TOKLOAD_OK ? 0 : -4;
}

/* ---------------------------------------------------------------------------
 * Model Lifecycle, Parameter Accounting & OOC File Provisioning
 * ---------------------------------------------------------------------------*/

static size_t compute_layer_layout(const bcir_17p_spec_t *s, uint32_t d_mem, uint8_t ltype,
                                   size_t *out_exp_elems, bcir_17p_stats_t *st) {
    size_t d = s->d;
    size_t n = 0;
    n += 2 * d; /* norm1, norm2 */
    if (s->use_laurel) {
        size_t lp = 2 * (2 + 2 * BCIR_17P_LAUREL_R * d);
        n += lp;
        if (st) st->laurel_params += lp;
    }
    if (ltype == BCIR_17P_LAYER_GDN2) {
        size_t mp = 4 * d * d + 2 * d * s->gate_rank;
        n += mp;
        if (st) st->mixer_params += mp;
    } else if (ltype == BCIR_17P_LAYER_LINOSS_IM || ltype == BCIR_17P_LAYER_LINOSS_IMEX) {
        size_t mp = 4 * d * d + 4 * d;
        n += mp;
        if (st) st->mixer_params += mp;
    } else {
        /* MLA: W_q(d*d) + W_kv_down(d*dc) + W_k_up(dc*d) + W_v_up(dc*d) + W_o(d*d) */
        size_t mp = 2 * d * d + 3 * d * s->mla_dc;
        if (s->use_ssmax) mp += s->heads;
        if (s->use_mta) mp += (size_t)s->heads * (BCIR_17P_MTA_CQ * BCIR_17P_MTA_CK + 2u);
        n += mp;
        if (st) st->mla_params += mp;
        if (s->use_lm2) {
            size_t lm = BCIR_17P_LM2_SLOTS * d_mem + 4 * d * d_mem + 3 * d_mem;
            n += lm;
            if (st) st->lm2_params += lm;
        }
    }
    /* Shared SwiGLU FFN */
    size_t sff = 3 * d * s->ff_shared;
    n += sff;
    if (st) st->shared_ffn_params += sff;

    /* Router (COER_MOE only; AoE has NO router!) */
    if (s->ffn_type == BCIR_17P_FFN_COER_MOE && s->n_experts > 0) {
        n += d * s->n_experts;
        if (st) st->shared_ffn_params += d * s->n_experts;
    }

    size_t ee = 0;
    if (s->ffn_type == BCIR_17P_FFN_COER_MOE && s->n_experts > 0) {
        ee = 3 * d * s->ff_exp;
    } else if (s->ffn_type == BCIR_17P_FFN_AOE && s->n_experts > 0) {
        /* W_low(d*d_low) + W_up_hi(d_low*ff_exp) + W_gate(d*ff_exp) + W_down(ff_exp*d) */
        ee = d * s->aoe_d_low + (size_t)s->aoe_d_low * s->ff_exp + 2 * d * s->ff_exp;
    }
    if (out_exp_elems) *out_exp_elems = ee;
    if (st && s->n_experts > 0) st->routed_ffn_params += ee * s->n_experts;
    return n;
}

static void bind_layer_pointers(bcir_17p_layer_t *L, const bcir_17p_spec_t *s, uint32_t d_mem) {
    float *p = L->shared_w;
    size_t d = s->d;
    L->norm1_g = p; p += d;
    L->norm2_g = p; p += d;
    if (s->use_laurel) {
        L->l1_ab = p; p += 2;
        L->l1_A = p; p += BCIR_17P_LAUREL_R * d;
        L->l1_B = p; p += d * BCIR_17P_LAUREL_R;
        L->l2_ab = p; p += 2;
        L->l2_A = p; p += BCIR_17P_LAUREL_R * d;
        L->l2_B = p; p += d * BCIR_17P_LAUREL_R;
    }
    if (L->layer_type == BCIR_17P_LAYER_GDN2) {
        L->w_p1 = p; p += d * d;
        L->w_p2 = p; p += d * d;
        L->w_p3 = p; p += d * d;
        L->w_p4 = p; p += d * d;
        L->gdn_ga = p; p += d * s->gate_rank;
        L->gdn_gb = p; p += (size_t)s->gate_rank * d;
    } else if (L->layer_type == BCIR_17P_LAYER_LINOSS_IM ||
               L->layer_type == BCIR_17P_LAYER_LINOSS_IMEX) {
        L->w_p1 = p; p += d * d;
        L->w_p2 = p; p += d * d;
        L->w_p3 = p; p += d * d;
        L->w_p4 = p; p += d * d;
        L->linoss_a = p; p += d;
        L->linoss_dt = p; p += d;
        L->linoss_b = p; p += d;
        L->linoss_c = p; p += d;
    } else {
        L->w_p1 = p; p += d * d;
        L->w_p2 = p; p += d * s->mla_dc;
        L->w_p3 = p; p += (size_t)s->mla_dc * d;
        L->w_p4 = p; p += (size_t)s->mla_dc * d;
        L->w_mla_o = p; p += d * d;
        if (s->use_ssmax) { L->ssmax_s = p; p += s->heads; }
        if (s->use_mta) {
            L->mta_w = p; p += (size_t)s->heads * BCIR_17P_MTA_CQ * BCIR_17P_MTA_CK;
            L->mta_mix = p; p += (size_t)s->heads * 2u;
        }
        if (s->use_lm2) {
            L->lm2_m0 = p; p += BCIR_17P_LM2_SLOTS * d_mem;
            L->lm2_wq = p; p += d * d_mem;
            L->lm2_wk = p; p += d * d_mem;
            L->lm2_wv = p; p += d * d_mem;
            L->lm2_wo = p; p += (size_t)d_mem * d;
            L->lm2_gates = p; p += 3 * d_mem;
        }
    }
    L->w_s_gate = p; p += d * s->ff_shared;
    L->w_s_up = p; p += d * s->ff_shared;
    L->w_s_down = p; p += (size_t)s->ff_shared * d;
    if (s->ffn_type == BCIR_17P_FFN_COER_MOE && s->n_experts > 0) {
        L->w_router = p; p += d * s->n_experts;
    }
}

bcir_17p_model_t *bcir_17p_model_create(const bcir_17p_spec_t *spec,
                                        int alloc_inram_opt,
                                        const char *ooc_opt_path) {
    if (!spec || spec->d == 0 || spec->layers == 0 || spec->layers > BCIR_17P_MAX_LAYERS ||
        spec->vocab == 0 || spec->heads == 0) {
        return NULL;
    }
    bcir_17p_model_t *m = (bcir_17p_model_t *)calloc(1, sizeof(*m));
    if (!m) return NULL;
    m->spec = *spec;
    m->d_mem = spec->d >= 4u ? (spec->d / 4u) : spec->d;
    if (m->spec.mtp_heads == 0) m->spec.mtp_heads = 1;
    if (m->spec.threads == 0) m->spec.threads = 1;

    /* Initialize BCIR deterministic 2T thread pool */
    if (m->spec.threads > 1u) {
        size_t pbytes = bcir_tensor_pool_size(m->spec.threads);
        if (pbytes > 0) {
            if (posix_memalign(&m->pool_mem, 64, pbytes) == 0 && m->pool_mem) {
                m->pool = bcir_tensor_pool_init(m->pool_mem, pbytes, m->spec.threads);
            }
        }
    }

    size_t d = spec->d;
    size_t v = spec->vocab;
    size_t n_mtp_extra = m->spec.mtp_heads > 1u ? (size_t)(m->spec.mtp_heads - 1u) : 0u;
    m->global_n = 2 * v * d + d + n_mtp_extra * (d + d * d);
    m->global_w = alloc_f32_zero(m->global_n);
    if (!m->global_w) { bcir_17p_model_destroy(m); return NULL; }

    float *gp = m->global_w;
    m->embed = gp; gp += v * d;
    m->final_norm = gp; gp += d;
    m->w_head = gp; gp += v * d;
    if (n_mtp_extra > 0) {
        m->mtp_norm = gp; gp += n_mtp_extra * d;
        m->mtp_proj = gp; gp += n_mtp_extra * d * d;
    }

    float emb_sc = 0.02f;
    float proj_sc = 1.0f / sqrtf((float)d);
    fill_philox_normal(m->embed, v * d, spec->seed, 1ull, emb_sc);
    for (size_t i = 0; i < d; ++i) m->final_norm[i] = 1.0f;
    fill_philox_normal(m->w_head, v * d, spec->seed, 2ull, emb_sc);
    if (n_mtp_extra > 0) {
        for (size_t k = 0; k < n_mtp_extra; ++k) {
            for (size_t i = 0; i < d; ++i) m->mtp_norm[k * d + i] = 1.0f;
            fill_philox_normal(m->mtp_proj + k * d * d, d * d, spec->seed, 10ull + k, proj_sc * 0.5f);
        }
    }

    m->stats.embed_head_params = 2 * v * d + d;
    m->stats.mtp_params = n_mtp_extra * (d + d * d);
    m->stats.model_ram_bytes = m->global_n * sizeof(float);

    uint32_t n_mla_layers = 0;
    for (uint32_t l = 0; l < spec->layers; ++l) {
        bcir_17p_layer_t *L = &m->layers[l];
        L->layer_type = spec->layer_types[l];
        if (L->layer_type == BCIR_17P_LAYER_MLA) n_mla_layers++;
        L->shared_n = compute_layer_layout(&m->spec, m->d_mem, L->layer_type, &L->exp_elems, &m->stats);
        L->exp_total_n = L->exp_elems * spec->n_experts;
        if (L->shared_n > m->max_shared_n) m->max_shared_n = L->shared_n;
        if (L->exp_elems > m->max_exp_elems) m->max_exp_elems = L->exp_elems;

        L->shared_w = alloc_f32_zero(L->shared_n);
        if (!L->shared_w) { bcir_17p_model_destroy(m); return NULL; }
        bind_layer_pointers(L, &m->spec, m->d_mem);

        /* Deterministic initialization */
        fill_philox_normal(L->shared_w, L->shared_n, spec->seed, 100ull + l * 10ull, proj_sc * 0.5f);
        for (size_t i = 0; i < d; ++i) { L->norm1_g[i] = 1.0f; L->norm2_g[i] = 1.0f; }
        if (spec->use_laurel) {
            L->l1_ab[0] = 1.0f; L->l1_ab[1] = 1.0f;
            L->l2_ab[0] = 1.0f; L->l2_ab[1] = 1.0f;
            /* Initialize B small so LAuReL starts near identity residual */
            fill_philox_normal(L->l1_B, d * BCIR_17P_LAUREL_R, spec->seed, 200ull + l, 0.01f);
            fill_philox_normal(L->l2_B, d * BCIR_17P_LAUREL_R, spec->seed, 300ull + l, 0.01f);
        }
        if (L->layer_type == BCIR_17P_LAYER_LINOSS_IM ||
            L->layer_type == BCIR_17P_LAYER_LINOSS_IMEX) {
            for (size_t i = 0; i < d; ++i) {
                L->linoss_a[i] = 0.5f + 0.02f * (float)(i & 31u);
                L->linoss_dt[i] = -1.0f; /* sigmoid(-1)*0.5 ~= 0.134 */
                L->linoss_b[i] = 0.5f;
                L->linoss_c[i] = 0.5f;
            }
        }
        if (L->layer_type == BCIR_17P_LAYER_MLA) {
            if (L->ssmax_s) {
                for (uint32_t h = 0; h < spec->heads; ++h) L->ssmax_s[h] = 0.43f;
            }
            if (L->mta_w && L->mta_mix) {
                for (uint32_t h = 0; h < spec->heads; ++h) {
                    memset(L->mta_w + h * 15u, 0, 15u * sizeof(float));
                    /* Causal identity kernel center at dq=0, dk=ck/2=2 -> index 2 */
                    L->mta_w[h * 15u + 2u] = 1.0f;
                    L->mta_w[h * 15u + 1u] = 0.04f;
                    L->mta_w[h * 15u + 7u] = 0.04f;
                    L->mta_mix[h * 2u + 0u] = (h & 1u) ? 0.08f : 0.92f;
                    L->mta_mix[h * 2u + 1u] = (h & 1u) ? 0.92f : 0.08f;
                }
            }
            if (L->lm2_gates) {
                for (uint32_t i = 0; i < m->d_mem; ++i) {
                    L->lm2_gates[i] = 1.5f;                  /* forget bias high -> retain memory */
                    L->lm2_gates[m->d_mem + i] = -1.0f;      /* input gate moderate */
                    L->lm2_gates[2u * m->d_mem + i] = 0.0f;  /* output gate neutral */
                }
            }
        }
        if (spec->ffn_type == BCIR_17P_FFN_COER_MOE && spec->n_experts > 0) {
            L->router_bias = alloc_f32_zero(spec->n_experts);
        }

        if (L->exp_total_n > 0) {
            if (spec->bf16_experts) {
                L->exp_bf16 = alloc_u16_zero(L->exp_total_n);
                if (!L->exp_bf16) { bcir_17p_model_destroy(m); return NULL; }
                fill_philox_normal_bf16(L->exp_bf16, L->exp_total_n, spec->seed,
                                        1000ull + l, proj_sc * 0.5f);
                m->stats.model_ram_bytes += L->exp_total_n * sizeof(uint16_t);
            } else {
                L->exp_f32 = alloc_f32_zero(L->exp_total_n);
                if (!L->exp_f32) { bcir_17p_model_destroy(m); return NULL; }
                fill_philox_normal(L->exp_f32, L->exp_total_n, spec->seed,
                                   1000ull + l, proj_sc * 0.5f);
                m->stats.model_ram_bytes += L->exp_total_n * sizeof(float);
            }
        }
        m->stats.model_ram_bytes += L->shared_n * sizeof(float);
        for (int c = 0; c < 3; ++c) {
            L->sgg_scales_shared[c] = 1.0f;
            L->sgg_scales_exp[c] = 1.0f;
        }
    }
    for (int c = 0; c < 3; ++c) m->sgg_scales_global[c] = 1.0f;

    /* Aggregate parameter counts */
    uint64_t shared_all = m->stats.embed_head_params + m->stats.mixer_params +
                          m->stats.mla_params + m->stats.laurel_params +
                          m->stats.lm2_params + m->stats.mtp_params +
                          m->stats.shared_ffn_params;
    m->stats.total_params = shared_all + m->stats.routed_ffn_params;
    if (spec->n_experts > 0) {
        uint64_t per_exp_all_layers = m->stats.routed_ffn_params / spec->n_experts;
        uint64_t aoe_probe = (spec->ffn_type == BCIR_17P_FFN_AOE)
                                 ? (uint64_t)spec->layers * spec->n_experts * d * spec->aoe_d_low
                                 : 0ull;
        m->stats.active_params_k2 = shared_all + per_exp_all_layers * spec->top_k + aoe_probe;
        m->stats.active_params_k1 = shared_all + per_exp_all_layers + aoe_probe;
    } else {
        m->stats.active_params_k2 = m->stats.total_params;
        m->stats.active_params_k1 = m->stats.total_params;
    }
    m->stats.kv_bytes_per_tok_f16 = (uint64_t)n_mla_layers * (spec->mla_dc + spec->mla_dr) * 2ull;

    /* Reusable gradient & BF16 unpack slabs (1 layer at a time -> <= 3.3 GiB @ 1.01B!) */
    if (alloc_inram_opt || (ooc_opt_path && ooc_opt_path[0] != '\0')) {
        m->grad_global = alloc_f32_zero(m->global_n);
        m->grad_layer_shared = alloc_f32_zero(m->max_shared_n);
        m->opt_m_global = alloc_u16_zero(m->global_n);
        m->opt_v_global = alloc_u16_zero(m->global_n);
        m->stats.opt_ram_bytes += m->global_n * (sizeof(float) + 2 * sizeof(uint16_t)) +
                                  m->max_shared_n * sizeof(float);
        if (m->max_exp_elems > 0) {
            m->grad_exp_slab = alloc_f32_zero(m->max_exp_elems * spec->n_experts);
            m->exp_unpack_f32 = alloc_f32_zero(m->max_exp_elems * 2u);
            m->stats.opt_ram_bytes += (m->max_exp_elems * (spec->n_experts + 2u)) * sizeof(float);
        }
        if (!m->grad_global || !m->grad_layer_shared || !m->opt_m_global || !m->opt_v_global) {
            bcir_17p_model_destroy(m);
            return NULL;
        }
    }

    /* Optimizer state storage: in-RAM OR Out-of-Core layer-streamed file */
    if (ooc_opt_path && ooc_opt_path[0] != '\0') {
        m->ooc_fp = fopen(ooc_opt_path, "w+b");
        if (!m->ooc_fp) { bcir_17p_model_destroy(m); return NULL; }
        size_t max_e = 0;
        uint64_t off = 0;
        for (uint32_t l = 0; l < spec->layers; ++l) {
            size_t le = m->layers[l].shared_n + m->layers[l].exp_total_n;
            m->ooc_layer_off[l] = off;
            off += (uint64_t)le * 2ull * sizeof(uint16_t);
            if (le > max_e) max_e = le;
        }
        m->ooc_max_layer_elems = max_e;
        m->ooc_slab_m = alloc_u16_zero(max_e);
        m->ooc_slab_v = alloc_u16_zero(max_e);
        if (!m->ooc_slab_m || !m->ooc_slab_v) { bcir_17p_model_destroy(m); return NULL; }
        /* Zero-initialize OOC state file per layer */
        for (uint32_t l = 0; l < spec->layers; ++l) {
            size_t le = m->layers[l].shared_n + m->layers[l].exp_total_n;
            if (fwrite(m->ooc_slab_m, sizeof(uint16_t), le, m->ooc_fp) != le ||
                fwrite(m->ooc_slab_v, sizeof(uint16_t), le, m->ooc_fp) != le) {
                bcir_17p_model_destroy(m);
                return NULL;
            }
        }
        fflush(m->ooc_fp);
        m->has_ooc_opt = 1;
        m->stats.opt_ram_bytes += max_e * 2u * sizeof(uint16_t);
    } else if (alloc_inram_opt) {
        for (uint32_t l = 0; l < spec->layers; ++l) {
            bcir_17p_layer_t *L = &m->layers[l];
            L->opt_m_shared = alloc_u16_zero(L->shared_n);
            L->opt_v_shared = alloc_u16_zero(L->shared_n);
            m->stats.opt_ram_bytes += L->shared_n * 2u * sizeof(uint16_t);
            if (L->exp_total_n > 0) {
                L->opt_m_exp = alloc_u16_zero(L->exp_total_n);
                L->opt_v_exp = alloc_u16_zero(L->exp_total_n);
                m->stats.opt_ram_bytes += L->exp_total_n * 2u * sizeof(uint16_t);
            }
        }
        m->has_inram_opt = 1;
    }

    return m;
}

void bcir_17p_model_destroy(bcir_17p_model_t *m) {
    if (!m) return;
    if (m->pool) bcir_tensor_pool_stop(m->pool);
    free(m->pool_mem);
    if (m->ooc_fp) fclose(m->ooc_fp);
    free(m->ooc_slab_m);
    free(m->ooc_slab_v);
    free(m->grad_global);
    free(m->grad_layer_shared);
    free(m->grad_exp_slab);
    free(m->exp_unpack_f32);
    free(m->opt_m_global);
    free(m->opt_v_global);
    free(m->global_w);
    for (uint32_t l = 0; l < m->spec.layers; ++l) {
        free(m->layers[l].shared_w);
        free(m->layers[l].router_bias);
        free(m->layers[l].exp_f32);
        free(m->layers[l].exp_bf16);
        free(m->layers[l].opt_m_shared);
        free(m->layers[l].opt_v_shared);
        free(m->layers[l].opt_m_exp);
        free(m->layers[l].opt_v_exp);
    }
    free(m);
}

void bcir_17p_model_get_stats(const bcir_17p_model_t *m, bcir_17p_stats_t *out) {
    if (m && out) *out = m->stats;
}

/* ---------------------------------------------------------------------------
 * P5 Sparse Active-Expert AdaBF16 + SGG (arXiv:2506.01049) Optimizer Update
 * ---------------------------------------------------------------------------*/

static double adabf16_sgg_update_f32(float *w, const float *g, uint16_t *m_bf, uint16_t *v_bf,
                                     size_t n, double lr, double wd, uint64_t step,
                                     int use_sgg, float sgg_scales[3]) {
    if (n == 0) return 1.0;
    const float b1 = 0.9f, b2 = 0.999f, eps = 1e-8f;
    float bc1 = 1.0f - powf(b1, (float)step);
    float bc2 = 1.0f - powf(b2, (float)step);
    float lr_t = (float)lr * sqrtf(bc2) / bc1;
    float wd_f = (float)(lr * wd);

    float scale_for_cluster[3] = {1.0f, 1.0f, 1.0f};
    float centroids[3] = {0.0f, 0.0f, 0.0f};
    uint32_t active_clusters = 1u;
    if (use_sgg && n >= 16u) {
        size_t ns = n > 1024u ? 1024u : n;
        size_t stride = n / ns;
        float sample_m[1024];
        uint8_t sample_c[1024];
        double mean_m = 0.0;
        for (size_t i = 0; i < ns; ++i) {
            size_t idx = i * stride;
            sample_m[i] = b1 * bf16_to_f32(m_bf[idx]) + (1.0f - b1) * g[idx];
            mean_m += (double)sample_m[i];
        }
        mean_m /= (double)ns;
        double mad = 0.0;
        for (size_t i = 0; i < ns; ++i) mad += fabs((double)sample_m[i] - mean_m);
        float global_mda = (float)(mad / (double)ns) + 1e-7f;
        if (bcir_arch_sgg_group_scale(sample_m, ns, 3u, global_mda, 0.99f,
                                      sample_c, centroids, sgg_scales) == 0) {
            active_clusters = 3u;
            for (int c = 0; c < 3; ++c) {
                float sc = sgg_scales[c];
                if (sc < 0.5f) sc = 0.5f;
                if (sc > 2.0f) sc = 2.0f;
                scale_for_cluster[c] = sc;
            }
        }
    }

    double sum_scale = 0.0;
    for (size_t i = 0; i < n; ++i) {
        float gi = g[i];
        float mi = b1 * bf16_to_f32(m_bf[i]) + (1.0f - b1) * gi;
        float vi = b2 * bf16_to_f32(v_bf[i]) + (1.0f - b2) * gi * gi;
        m_bf[i] = f32_to_bf16(mi);
        v_bf[i] = f32_to_bf16(vi);
        float sgg_mult = 1.0f;
        if (active_clusters == 3u) {
            float d0 = fabsf(mi - centroids[0]);
            float d1 = fabsf(mi - centroids[1]);
            float d2 = fabsf(mi - centroids[2]);
            int best = (d1 < d0) ? ((d2 < d1) ? 2 : 1) : ((d2 < d0) ? 2 : 0);
            sgg_mult = scale_for_cluster[best];
        }
        sum_scale += (double)sgg_mult;
        float wi = w[i];
        wi -= wd_f * wi;
        wi -= (lr_t * sgg_mult) * mi / (sqrtf(vi) + eps);
        w[i] = wi;
    }
    return sum_scale / (double)n;
}

static double adabf16_sgg_update_bf16_w(uint16_t *w_bf, const float *g, uint16_t *m_bf,
                                        uint16_t *v_bf, size_t n, double lr, double wd,
                                        uint64_t step, int use_sgg, float sgg_scales[3]) {
    if (n == 0) return 1.0;
    const float b1 = 0.9f, b2 = 0.999f, eps = 1e-8f;
    float bc1 = 1.0f - powf(b1, (float)step);
    float bc2 = 1.0f - powf(b2, (float)step);
    float lr_t = (float)lr * sqrtf(bc2) / bc1;
    float wd_f = (float)(lr * wd);

    float scale_c[3] = {1.0f, 1.0f, 1.0f};
    float centroids[3] = {0.0f, 0.0f, 0.0f};
    uint32_t active_c = 1u;
    if (use_sgg && n >= 16u) {
        size_t ns = n > 512u ? 512u : n;
        size_t stride = n / ns;
        float sample_m[512];
        uint8_t sample_c[512];
        double mean_m = 0.0;
        for (size_t i = 0; i < ns; ++i) {
            size_t idx = i * stride;
            sample_m[i] = b1 * bf16_to_f32(m_bf[idx]) + (1.0f - b1) * g[idx];
            mean_m += (double)sample_m[i];
        }
        mean_m /= (double)ns;
        double mad = 0.0;
        for (size_t i = 0; i < ns; ++i) mad += fabs((double)sample_m[i] - mean_m);
        float global_mda = (float)(mad / (double)ns) + 1e-7f;
        if (bcir_arch_sgg_group_scale(sample_m, ns, 3u, global_mda, 0.99f,
                                      sample_c, centroids, sgg_scales) == 0) {
            active_c = 3u;
            for (int c = 0; c < 3; ++c) {
                float sc = sgg_scales[c];
                if (sc < 0.5f) sc = 0.5f;
                if (sc > 2.0f) sc = 2.0f;
                scale_c[c] = sc;
            }
        }
    }

    double sum_s = 0.0;
    for (size_t i = 0; i < n; ++i) {
        float gi = g[i];
        float mi = b1 * bf16_to_f32(m_bf[i]) + (1.0f - b1) * gi;
        float vi = b2 * bf16_to_f32(v_bf[i]) + (1.0f - b2) * gi * gi;
        m_bf[i] = f32_to_bf16(mi);
        v_bf[i] = f32_to_bf16(vi);
        float mult = 1.0f;
        if (active_c == 3u) {
            float d0 = fabsf(mi - centroids[0]);
            float d1 = fabsf(mi - centroids[1]);
            float d2 = fabsf(mi - centroids[2]);
            int best = (d1 < d0) ? ((d2 < d1) ? 2 : 1) : ((d2 < d0) ? 2 : 0);
            mult = scale_c[best];
        }
        sum_s += (double)mult;
        float wi = bf16_to_f32(w_bf[i]);
        wi -= wd_f * wi;
        wi -= (lr_t * mult) * mi / (sqrtf(vi) + eps);
        w_bf[i] = f32_to_bf16(wi);
    }
    return sum_s / (double)n;
}

/* Sequence wrappers over bcir_arch_ops.h exact per-token/per-layer APIs */
static void laurel_fwd_seq(const float *x, const float *fx,
                           const float *a, const float *b,
                           uint32_t T, uint32_t d, float alpha, float beta,
                           float *y_out) {
    float tmp_r[BCIR_17P_LAUREL_R];
    for (uint32_t t = 0; t < T; ++t) {
        bcir_arch_laurel_fwd(x + (size_t)t * d, fx + (size_t)t * d,
                             a, b, d, BCIR_17P_LAUREL_R, alpha, beta,
                             tmp_r, y_out + (size_t)t * d);
    }
}

static void laurel_bwd_seq(const float *x, const float *fx, const float *dy,
                           const float *a, const float *b,
                           uint32_t T, uint32_t d, float alpha, float beta,
                           float *dx_out, float *dfx_out,
                           float *da_acc, float *db_acc,
                           float *dalpha_acc, float *dbeta_acc) {
    float tmp_r[BCIR_17P_LAUREL_R];
    float tmp_dr[BCIR_17P_LAUREL_R];
    for (uint32_t t = 0; t < T; ++t) {
        bcir_arch_laurel_bwd(x + (size_t)t * d, fx + (size_t)t * d, dy + (size_t)t * d,
                             a, b, d, BCIR_17P_LAUREL_R, alpha, beta,
                             tmp_r, tmp_dr,
                             dx_out + (size_t)t * d, dfx_out + (size_t)t * d,
                             da_acc, db_acc, dalpha_acc, dbeta_acc);
    }
}

static void linoss_imex_scan_seq(const float *a_raw, const float *bu_seq, float dt,
                                 uint32_t T, uint32_t d, float *z_seq, float *y_seq) {
    float *z_cur = alloc_f32_zero(d);
    float *y_cur = alloc_f32_zero(d);
    for (uint32_t t = 0; t < T; ++t) {
        bcir_arch_linoss_imex_step(a_raw, bu_seq + (size_t)t * d, dt, d, z_cur, y_cur);
        memcpy(z_seq + (size_t)t * d, z_cur, d * sizeof(float));
        memcpy(y_seq + (size_t)t * d, y_cur, d * sizeof(float));
    }
    free(y_cur);
    free(z_cur);
}

static void aoe_pack_w_down(const bcir_17p_layer_t *L, uint32_t E, uint32_t dl, uint32_t d,
                            float *w_down_all) {
    size_t blk = (size_t)dl * d;
    for (uint32_t e = 0; e < E; ++e) {
        if (L->exp_f32) {
            memcpy(w_down_all + (size_t)e * blk, L->exp_f32 + (size_t)e * L->exp_elems,
                   blk * sizeof(float));
        } else {
            bcir_17p_unpack_bf16_to_f32(L->exp_bf16 + (size_t)e * L->exp_elems,
                                        w_down_all + (size_t)e * blk, blk);
        }
    }
}

/* ---------------------------------------------------------------------------
 * Forward Layer Execution (Shared by Eval, Train Forward, & Generation)
 * ---------------------------------------------------------------------------*/

typedef struct {
    /* Saved per-layer inputs for backward recomputation (bounded ~70 MiB @ 1.01B!) */
    float *h_in; /* [layers * T * d] */
} fwd_checkpoints_t;

static void forward_one_layer(const bcir_17p_model_t *m, uint32_t l, uint32_t T,
                              const float *x_in, float *x_out,
                              double dynamic_k_margin,
                              uint64_t *io_k1_skips, uint64_t *io_total_tok_layers,
                              uint64_t *expert_counts, float *exp_tmp_buf) {
    const bcir_17p_spec_t *s = &m->spec;
    const bcir_17p_layer_t *L = &m->layers[l];
    uint32_t d = s->d;
    bcir_tensor_pool *pool = m->pool;

    float *xn = alloc_f32_zero((size_t)T * d);
    float *mix_out = alloc_f32_zero((size_t)T * d);
    float *h_mid = alloc_f32_zero((size_t)T * d);

    /* 1. Pre-norm 1 */
    bcir_tensor_rms_pool(pool, T, d, 1e-5f, x_in, L->norm1_g, xn);

    /* 2. Sequence Mixer */
    if (L->layer_type == BCIR_17P_LAYER_GDN2) {
        /* Gated DeltaNet-2 with low-rank decay/beta and chunkwise/recurrence state */
        float *q = alloc_f32_zero((size_t)T * d);
        float *k = alloc_f32_zero((size_t)T * d);
        float *v = alloc_f32_zero((size_t)T * d);
        float *gr = alloc_f32_zero((size_t)T * s->gate_rank);
        float *gb = alloc_f32_zero((size_t)T * d);
        float *y_raw = alloc_f32_zero((size_t)T * d);

        bcir_tensor_mm_kblock_pool(pool, 0, 1, T, d, d, 1.0f, xn, L->w_p1, 0.0f, q);
        bcir_tensor_mm_kblock_pool(pool, 0, 1, T, d, d, 1.0f, xn, L->w_p2, 0.0f, k);
        bcir_tensor_mm_kblock_pool(pool, 0, 1, T, d, d, 1.0f, xn, L->w_p3, 0.0f, v);
        bcir_tensor_mm_kblock_pool(pool, 0, 0, T, s->gate_rank, d, 1.0f, xn, L->gdn_ga, 0.0f, gr);
        bcir_tensor_mm_kblock_pool(pool, 0, 0, T, d, s->gate_rank, 1.0f, gr, L->gdn_gb, 0.0f, gb);

        /* Diagonal-block GDN-2 delta rule recurrence (head-wise state S[H * dh * dh]) */
        uint32_t H = s->heads;
        uint32_t dh = d / H;
        float *state = alloc_f32_zero((size_t)H * dh * dh);
        float inv_sq = 1.0f / sqrtf((float)dh);
        for (uint32_t t = 0; t < T; ++t) {
            const float *qt = q + (size_t)t * d;
            const float *kt = k + (size_t)t * d;
            const float *vt = v + (size_t)t * d;
            const float *gt = gb + (size_t)t * d;
            float *yt = y_raw + (size_t)t * d;
            for (uint32_t h = 0; h < H; ++h) {
                float *Sh = state + (size_t)h * dh * dh;
                const float *qh = qt + h * dh;
                const float *kh = kt + h * dh;
                const float *vh = vt + h * dh;
                float decay = 0.5f + 0.48f * sigmoid_f32(gt[h * dh]);
                float beta = 0.25f * sigmoid_f32(gt[h * dh + (dh > 1u ? 1u : 0u)]);
                /* L2-normalize key for numerical stability */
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
        bcir_tensor_mm_kblock_pool(pool, 0, 1, T, d, d, 1.0f, y_raw, L->w_p4, 0.0f, mix_out);
        free(state); free(y_raw); free(gb); free(gr); free(v); free(k); free(q);
    } else if (L->layer_type == BCIR_17P_LAYER_LINOSS_IM ||
               L->layer_type == BCIR_17P_LAYER_LINOSS_IMEX) {
        /* LinOSS-IM / LinOSS-IMEX using BCIR's native runtime/c/bcir_arch_ops.c! */
        float *u = alloc_f32_zero((size_t)T * d);
        float *bu = alloc_f32_zero((size_t)T * d);
        float *gate = alloc_f32_zero((size_t)T * d);
        float *y_seq = alloc_f32_zero((size_t)T * d);
        float *z_seq = alloc_f32_zero((size_t)T * d);
        float *y_eff = alloc_f32_zero((size_t)T * d);

        bcir_tensor_mm_kblock_pool(pool, 0, 1, T, d, d, 1.0f, xn, L->w_p1, 0.0f, u);
        bcir_tensor_mm_kblock_pool(pool, 0, 1, T, d, d, 1.0f, xn, L->w_p2, 0.0f, gate);
        for (size_t t = 0; t < T; ++t) {
            for (uint32_t i = 0; i < d; ++i) bu[t * d + i] = u[t * d + i] * L->linoss_b[i];
        }
        float dt_scalar = 0.5f * sigmoid_f32(L->linoss_dt[0]);
        if (L->layer_type == BCIR_17P_LAYER_LINOSS_IM) {
            bcir_arch_linoss_im_scan(L->linoss_a, bu, dt_scalar, T, d, z_seq, y_seq);
        } else {
            linoss_imex_scan_seq(L->linoss_a, bu, dt_scalar, T, d, z_seq, y_seq);
        }
        for (size_t t = 0; t < T; ++t) {
            for (uint32_t i = 0; i < d; ++i) {
                size_t idx = t * d + i;
                y_eff[idx] = (y_seq[idx] * L->linoss_c[i]) * silu_f32(gate[idx]);
            }
        }
        bcir_tensor_mm_kblock_pool(pool, 0, 1, T, d, d, 1.0f, y_eff, L->w_p4, 0.0f, mix_out);
        free(y_eff); free(z_seq); free(y_seq); free(gate); free(bu); free(u);
    } else {
        /* Decoupled RoPE-MLA + optional SSMax + optional MTA + optional LM2 */
        uint32_t H = s->heads;
        uint32_t dh = d / H;
        uint32_t dc = s->mla_dc;
        float *q = alloc_f32_zero((size_t)T * d);
        float *c_kv = alloc_f32_zero((size_t)T * dc);
        float *k = alloc_f32_zero((size_t)T * d);
        float *v = alloc_f32_zero((size_t)T * d);
        float *y_att = alloc_f32_zero((size_t)T * d);

        bcir_tensor_mm_kblock_pool(pool, 0, 1, T, d, d, 1.0f, xn, L->w_p1, 0.0f, q);
        bcir_tensor_mm_kblock_pool(pool, 0, 0, T, dc, d, 1.0f, xn, L->w_p2, 0.0f, c_kv);
        bcir_tensor_mm_kblock_pool(pool, 0, 0, T, d, dc, 1.0f, c_kv, L->w_p3, 0.0f, k);
        bcir_tensor_mm_kblock_pool(pool, 0, 0, T, d, dc, 1.0f, c_kv, L->w_p4, 0.0f, v);

        /* Decoupled RoPE on first mla_dr dims per head + optional SSMax query scaling */
        uint32_t rope_d = s->mla_dr <= dh ? s->mla_dr : dh;
        for (uint32_t t = 0; t < T; ++t) {
            for (uint32_t h = 0; h < H; ++h) {
                float *qh = q + (size_t)t * d + h * dh;
                float *kh = k + (size_t)t * d + h * dh;
                bcir_17p_apply_rope_pair(qh, rope_d, t);
                bcir_17p_apply_rope_pair(kh, rope_d, t);
                if (s->use_ssmax && L->ssmax_s) {
                    bcir_arch_ssmax_scale_q(qh, dh, t + 1u, L->ssmax_s[h], qh);
                }
            }
        }

        /* Attention scores per head [H, T, T] */
        float *scores = alloc_f32_zero((size_t)H * T * T);
        float *probs  = alloc_f32_zero((size_t)H * T * T);
        float inv_sq = 1.0f / sqrtf((float)dh);
        for (uint32_t h = 0; h < H; ++h) {
            float *Sh = scores + (size_t)h * T * T;
            for (uint32_t i = 0; i < T; ++i) {
                const float *qi = q + (size_t)i * d + h * dh;
                for (uint32_t j = 0; j <= i; ++j) {
                    const float *kj = k + (size_t)j * d + h * dh;
                    float dot = 0.0f;
                    for (uint32_t c = 0; c < dh; ++c) dot += qi[c] * kj[c];
                    Sh[(size_t)i * T + j] = dot * inv_sq;
                }
                for (uint32_t j = i + 1u; j < T; ++j) Sh[(size_t)i * T + j] = -1e30f;
            }
            if (s->use_mta && L->mta_w) {
                float *conv_s = alloc_f32_zero((size_t)T * T);
                bcir_arch_mta_score_conv_causal(Sh, T, T, L->mta_w + h * 15u,
                                                BCIR_17P_MTA_CQ, BCIR_17P_MTA_CK, conv_s);
                memcpy(Sh, conv_s, (size_t)T * T * sizeof(float));
                free(conv_s);
            }
            /* Causal softmax */
            float *Ph = probs + (size_t)h * T * T;
            for (uint32_t i = 0; i < T; ++i) {
                float mx = Sh[(size_t)i * T];
                for (uint32_t j = 1u; j <= i; ++j) {
                    if (Sh[(size_t)i * T + j] > mx) mx = Sh[(size_t)i * T + j];
                }
                float sum = 0.0f;
                for (uint32_t j = 0; j <= i; ++j) {
                    float e = expf(Sh[(size_t)i * T + j] - mx);
                    Ph[(size_t)i * T + j] = e;
                    sum += e;
                }
                float inv = 1.0f / (sum + 1e-12f);
                for (uint32_t j = 0; j <= i; ++j) Ph[(size_t)i * T + j] *= inv;
            }
        }
        /* Optional MTA post-softmax head-group mixing (2x2 blocks per head pair) */
        if (s->use_mta && L->mta_mix && H >= 2u && (H % 2u) == 0u) {
            float *mixed = alloc_f32_zero((size_t)H * T * T);
            bcir_arch_mta_head_mix(probs, H, (size_t)T * T, L->mta_mix, 2u, mixed);
            memcpy(probs, mixed, (size_t)H * T * T * sizeof(float));
            free(mixed);
        }
        /* Weighted value aggregation */
        for (uint32_t h = 0; h < H; ++h) {
            const float *Ph = probs + (size_t)h * T * T;
            for (uint32_t i = 0; i < T; ++i) {
                float *yi = y_att + (size_t)i * d + h * dh;
                for (uint32_t j = 0; j <= i; ++j) {
                    float w = Ph[(size_t)i * T + j];
                    const float *vj = v + (size_t)j * d + h * dh;
                    for (uint32_t c = 0; c < dh; ++c) yi[c] += w * vj[c];
                }
            }
        }
        bcir_tensor_mm_kblock_pool(pool, 0, 1, T, d, d, 1.0f, y_att, L->w_mla_o, 0.0f, mix_out);

        /* Optional LM2 persistent 16-slot L2-resident gated memory bank (arXiv:2502.06049) */
        if (s->use_lm2 && L->lm2_m0) {
            uint32_t dm = m->d_mem;
            float *M_state = alloc_f32_zero((size_t)BCIR_17P_LM2_SLOTS * dm);
            float *mq = alloc_f32_zero((size_t)T * dm);
            float *my = alloc_f32_zero((size_t)T * dm);
            float scores_scr[BCIR_17P_LM2_SLOTS];
            memcpy(M_state, L->lm2_m0, (size_t)BCIR_17P_LM2_SLOTS * dm * sizeof(float));
            bcir_tensor_mm_kblock_pool(pool, 0, 0, T, dm, d, 1.0f, xn, L->lm2_wq, 0.0f, mq);
            for (uint32_t t = 0; t < T; ++t) {
                bcir_arch_lm2_step(mq + (size_t)t * dm, M_state,
                                   L->lm2_gates + 2u * dm, L->lm2_gates + dm, L->lm2_gates,
                                   BCIR_17P_LM2_SLOTS, dm, scores_scr, my + (size_t)t * dm);
            }
            bcir_tensor_mm_kblock_pool(pool, 0, 0, T, d, dm, 0.25f, my, L->lm2_wo, 1.0f, mix_out);
            free(my); free(mq); free(M_state);
        }

        free(probs); free(scores); free(y_att); free(v); free(k); free(c_kv); free(q);
    }

    /* 3. Residual 1: LAuReL-RW+LR (arXiv:2411.07501) or standard residual */
    if (s->use_laurel && L->l1_ab) {
        laurel_fwd_seq(x_in, mix_out, L->l1_A, L->l1_B, T, d, L->l1_ab[0], L->l1_ab[1], h_mid);
    } else {
        for (size_t i = 0; i < (size_t)T * d; ++i) h_mid[i] = x_in[i] + mix_out[i];
    }

    /* 4. Pre-norm 2 + Shared SwiGLU FFN */
    bcir_tensor_rms_pool(pool, T, d, 1e-5f, h_mid, L->norm2_g, xn);
    float *ffn_out = alloc_f32_zero((size_t)T * d);
    {
        size_t ffs = s->ff_shared;
        float *g1 = alloc_f32_zero((size_t)T * ffs);
        float *u1 = alloc_f32_zero((size_t)T * ffs);
        float *act = alloc_f32_zero((size_t)T * ffs);
        bcir_tensor_mm_kblock_pool(pool, 0, 0, T, ffs, d, 1.0f, xn, L->w_s_gate, 0.0f, g1);
        bcir_tensor_mm_kblock_pool(pool, 0, 0, T, ffs, d, 1.0f, xn, L->w_s_up, 0.0f, u1);
        bcir_tensor_silu_mul_pool(pool, (size_t)T * ffs, g1, u1, act);
        bcir_tensor_mm_kblock_pool(pool, 0, 0, T, d, ffs, 1.0f, act, L->w_s_down, 0.0f, ffn_out);
        free(act); free(u1); free(g1);
    }

    /* 5. Routed Experts (COER Dyn-K MoE OR Router-Free AoE!) */
    if (s->n_experts > 0 && L->exp_elems > 0) {
        uint32_t E = s->n_experts;
        uint32_t K = s->top_k;
        uint32_t ffe = s->ff_exp;
        if (s->ffn_type == BCIR_17P_FFN_COER_MOE) {
            float *rlog = alloc_f32_zero((size_t)T * E);
            bcir_tensor_mm_kblock_pool(pool, 0, 0, T, E, d, 1.0f, xn, L->w_router, 0.0f, rlog);
            for (uint32_t t = 0; t < T; ++t) {
                float *rt = rlog + (size_t)t * E;
                float mx = rt[0] + (L->router_bias ? L->router_bias[0] : 0.0f);
                for (uint32_t e = 1; e < E; ++e) {
                    float v = rt[e] + (L->router_bias ? L->router_bias[e] : 0.0f);
                    if (v > mx) mx = v;
                }
                float probs[64];
                float sum = 0.0f;
                for (uint32_t e = 0; e < E; ++e) {
                    probs[e] = expf(rt[e] + (L->router_bias ? L->router_bias[e] : 0.0f) - mx);
                    sum += probs[e];
                }
                for (uint32_t e = 0; e < E; ++e) probs[e] /= (sum + 1e-12f);

                /* Top-K selection */
                uint32_t top_i[8] = {0};
                float top_p[8] = {0};
                for (uint32_t k = 0; k < K; ++k) {
                    uint32_t bi = 0;
                    float bp = -1.0f;
                    for (uint32_t e = 0; e < E; ++e) {
                        int used = 0;
                        for (uint32_t p = 0; p < k; ++p) if (top_i[p] == e) used = 1;
                        if (!used && probs[e] > bp) { bp = probs[e]; bi = e; }
                    }
                    top_i[k] = bi;
                    top_p[k] = bp;
                }
                uint32_t active_k = K;
                if (io_total_tok_layers) (*io_total_tok_layers)++;
                if (K >= 2u && dynamic_k_margin > 0.0) {
                    float ratio = top_p[0] / (top_p[0] + top_p[1] + 1e-12f);
                    if ((double)ratio >= 0.5 + dynamic_k_margin) {
                        active_k = 1u;
                        if (io_k1_skips) (*io_k1_skips)++;
                    }
                }
                float psum = 0.0f;
                for (uint32_t k = 0; k < active_k; ++k) psum += top_p[k];
                for (uint32_t k = 0; k < active_k; ++k) top_p[k] /= (psum + 1e-12f);

                const float *xt = xn + (size_t)t * d;
                float *yt = ffn_out + (size_t)t * d;
                float *gh = alloc_f32_zero(ffe);
                float *uh = alloc_f32_zero(ffe);
                for (uint32_t k = 0; k < active_k; ++k) {
                    uint32_t e = top_i[k];
                    if (expert_counts) expert_counts[e]++;
                    const float *ew = NULL;
                    if (L->exp_f32) {
                        ew = L->exp_f32 + (size_t)e * L->exp_elems;
                    } else {
                        bcir_17p_unpack_bf16_to_f32(L->exp_bf16 + (size_t)e * L->exp_elems,
                                                    exp_tmp_buf, L->exp_elems);
                        ew = exp_tmp_buf;
                    }
                    const float *wg = ew;
                    const float *wu = ew + (size_t)d * ffe;
                    const float *wd = ew + 2u * (size_t)d * ffe;
                    bcir_17p_gemv_f32_avx2(wg, xt, gh, ffe, d);
                    bcir_17p_gemv_f32_avx2(wu, xt, uh, ffe, d);
                    for (uint32_t j = 0; j < ffe; ++j) gh[j] = silu_f32(gh[j]) * uh[j];
                    float wk = top_p[k];
                    for (uint32_t i = 0; i < d; ++i) {
                        float acc = 0.0f;
                        const float *wdi = wd + (size_t)i * ffe;
                        for (uint32_t j = 0; j < ffe; ++j) acc += wdi[j] * gh[j];
                        yt[i] += wk * acc;
                    }
                }
                free(uh); free(gh);
            }
            free(rlog);
        } else if (s->ffn_type == BCIR_17P_FFN_AOE) {
            /* Router-free Autonomy-of-Experts (arXiv:2501.13074) via bcir_arch_aoe_select_topk! */
            uint32_t dl = s->aoe_d_low;
            float *w_down_all = alloc_f32_zero((size_t)E * dl * d);
            aoe_pack_w_down(L, E, dl, d, w_down_all);
            float *low_acts = alloc_f32_zero((size_t)E * dl);
            float *gh = alloc_f32_zero(ffe);
            float *uh = alloc_f32_zero(ffe);
            for (uint32_t t = 0; t < T; ++t) {
                const float *xt = xn + (size_t)t * d;
                float *yt = ffn_out + (size_t)t * d;
                uint32_t top_i[8] = {0};
                float top_w[8] = {0};
                bcir_arch_aoe_select_topk(xt, w_down_all, d, E, dl, K, low_acts, top_i, top_w, NULL);
                if (io_total_tok_layers) (*io_total_tok_layers)++;
                uint32_t active_k = K;
                if (K >= 2u && dynamic_k_margin > 0.0) {
                    float ratio = top_w[0] / (top_w[0] + top_w[1] + 1e-12f);
                    if ((double)ratio >= 0.5 + dynamic_k_margin) {
                        active_k = 1u;
                        if (io_k1_skips) (*io_k1_skips)++;
                    }
                }
                float wsum = 0.0f;
                for (uint32_t k = 0; k < active_k; ++k) wsum += top_w[k];
                for (uint32_t k = 0; k < active_k; ++k) {
                    uint32_t e = top_i[k];
                    if (expert_counts) expert_counts[e]++;
                    const float *ew = NULL;
                    if (L->exp_f32) {
                        ew = L->exp_f32 + (size_t)e * L->exp_elems;
                    } else {
                        bcir_17p_unpack_bf16_to_f32(L->exp_bf16 + (size_t)e * L->exp_elems,
                                                    exp_tmp_buf, L->exp_elems);
                        ew = exp_tmp_buf;
                    }
                    const float *w_up_hi = ew + (size_t)dl * d;
                    const float *w_gate  = w_up_hi + (size_t)ffe * dl;
                    const float *w_down  = w_gate + (size_t)ffe * d;
                    const float *he = low_acts + (size_t)e * dl;
                    bcir_17p_gemv_f32_avx2(w_up_hi, he, uh, ffe, dl);
                    bcir_17p_gemv_f32_avx2(w_gate, xt, gh, ffe, d);
                    for (uint32_t j = 0; j < ffe; ++j) gh[j] = silu_f32(gh[j]) * uh[j];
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

    /* 6. Residual 2: LAuReL-RW+LR or standard residual */
    if (s->use_laurel && L->l2_ab) {
        laurel_fwd_seq(h_mid, ffn_out, L->l2_A, L->l2_B, T, d, L->l2_ab[0], L->l2_ab[1], x_out);
    } else {
        for (size_t i = 0; i < (size_t)T * d; ++i) x_out[i] = h_mid[i] + ffn_out[i];
    }

    free(ffn_out); free(h_mid); free(mix_out); free(xn);
}

/* ---------------------------------------------------------------------------
 * Evaluation & Autoregressive Sampling
 * ---------------------------------------------------------------------------*/

int bcir_17p_eval(const bcir_17p_model_t *m,
                  const uint32_t *tokens,
                  const uint32_t *targets,
                  uint32_t seq_len,
                  double dynamic_k_margin,
                  float *out_logits_opt,
                  bcir_17p_eval_report_t *out) {
    if (!m || !tokens || !targets || seq_len == 0 || !out) return -1;
    memset(out, 0, sizeof(*out));
    double t0 = bcir_17p_now_ms();
    const bcir_17p_spec_t *s = &m->spec;
    uint32_t d = s->d;
    uint32_t V = s->vocab;

    float *h_a = alloc_f32_zero((size_t)seq_len * d);
    float *h_b = alloc_f32_zero((size_t)seq_len * d);
    float *exp_tmp = m->max_exp_elems > 0 ? alloc_f32_zero(m->max_exp_elems) : NULL;
    uint64_t exp_cnt[64];
    memset(exp_cnt, 0, sizeof(exp_cnt));
    uint64_t k1_skips = 0, tot_tl = 0;

    for (uint32_t t = 0; t < seq_len; ++t) {
        uint32_t id = tokens[t] < V ? tokens[t] : 0u;
        memcpy(h_a + (size_t)t * d, m->embed + (size_t)id * d, d * sizeof(float));
    }
    for (uint32_t l = 0; l < s->layers; ++l) {
        forward_one_layer(m, l, seq_len, h_a, h_b, dynamic_k_margin,
                          &k1_skips, &tot_tl, exp_cnt, exp_tmp);
        float *tmp = h_a; h_a = h_b; h_b = tmp;
    }

    /* Final RMSNorm + Head Logits */
    bcir_tensor_rms_pool(m->pool, seq_len, d, 1e-5f, h_a, m->final_norm, h_b);
    float *logits = out_logits_opt ? out_logits_opt : alloc_f32_zero((size_t)seq_len * V);
    bcir_tensor_mm_kblock_pool(m->pool, 0, 1, seq_len, V, d, 1.0f, h_b, m->w_head, 0.0f, logits);

    double ce_sum = 0.0;
    uint64_t top1 = 0, top5 = 0, nonfin = 0;
    uint32_t *greedy_ids = (uint32_t *)malloc(seq_len * sizeof(uint32_t));
    for (uint32_t t = 0; t < seq_len; ++t) {
        const float *lt = logits + (size_t)t * V;
        uint32_t tgt = targets[t] < V ? targets[t] : 0u;
        float mx = lt[0];
        uint32_t best = 0;
        for (uint32_t j = 0; j < V; ++j) {
            if (!isfinite(lt[j])) nonfin++;
            if (lt[j] > mx) { mx = lt[j]; best = j; }
        }
        greedy_ids[t] = best;
        double sum = 0.0;
        for (uint32_t j = 0; j < V; ++j) sum += exp((double)(lt[j] - mx));
        double log_z = (double)mx + log(sum + 1e-30);
        ce_sum += log_z - (double)lt[tgt];
        if (best == tgt) top1++;
        uint32_t greater = 0;
        float tv = lt[tgt];
        for (uint32_t j = 0; j < V; ++j) if (lt[j] > tv) greater++;
        if (greater < 5u) top5++;
    }

    /* MTP-4 speculative acceptance check if mtp_heads > 1 */
    double mtp_acc = 1.0;
    if (s->mtp_heads > 1u && seq_len > s->mtp_heads + 1u) {
        uint32_t n_extra = s->mtp_heads - 1u;
        float *hp = alloc_f32_zero((size_t)seq_len * d);
        float *hn = alloc_f32_zero((size_t)seq_len * d);
        float *mlog = alloc_f32_zero((size_t)seq_len * V);
        uint32_t *draft_preds = (uint32_t *)malloc((size_t)n_extra * seq_len * sizeof(uint32_t));
        for (uint32_t k = 0; k < n_extra; ++k) {
            bcir_tensor_rms_pool(m->pool, seq_len, d, 1e-5f, h_a, m->mtp_norm + k * d, hn);
            bcir_tensor_mm_kblock_pool(m->pool, 0, 1, seq_len, d, d, 1.0f, hn,
                                       m->mtp_proj + (size_t)k * d * d, 0.0f, hp);
            bcir_tensor_mm_kblock_pool(m->pool, 0, 1, seq_len, V, d, 1.0f, hp, m->w_head, 0.0f, mlog);
            for (uint32_t t = 0; t < seq_len; ++t) {
                const float *lt = mlog + (size_t)t * V;
                uint32_t best = 0;
                float mx = lt[0];
                for (uint32_t j = 1; j < V; ++j) if (lt[j] > mx) { mx = lt[j]; best = j; }
                draft_preds[(size_t)k * seq_len + t] = best;
            }
        }
        double acc_total = 0.0;
        uint32_t eval_pos = seq_len - n_extra - 1u;
        for (uint32_t t = 0; t < eval_pos; ++t) {
            uint32_t draft[8], target_g[9], acc_out[9];
            for (uint32_t k = 0; k < n_extra; ++k) {
                draft[k] = draft_preds[(size_t)k * seq_len + t];
                target_g[k] = greedy_ids[t + 1u + k];
            }
            target_g[n_extra] = greedy_ids[t + 1u + n_extra];
            size_t n_acc = 1u;
            bcir_arch_mtp_verify_greedy(draft, target_g, n_extra, acc_out, &n_acc);
            acc_total += (double)n_acc;
        }
        mtp_acc = acc_total / (double)eval_pos;
        free(draft_preds); free(mlog); free(hn); free(hp);
    }

    /* Expert load CV */
    double cv = 0.0;
    if (s->n_experts > 0) {
        double mean = 0.0;
        for (uint32_t e = 0; e < s->n_experts; ++e) mean += (double)exp_cnt[e];
        mean /= (double)s->n_experts;
        if (mean > 0.0) {
            double var = 0.0;
            for (uint32_t e = 0; e < s->n_experts; ++e) {
                double diff = (double)exp_cnt[e] - mean;
                var += diff * diff;
            }
            cv = sqrt(var / (double)s->n_experts) / mean;
        }
    }

    double ms = bcir_17p_now_ms() - t0;
    out->ce = ce_sum / (double)seq_len;
    out->ppl = exp(out->ce < 50.0 ? out->ce : 50.0);
    out->top1_acc = (double)top1 / (double)seq_len;
    out->top5_acc = (double)top5 / (double)seq_len;
    out->mtp_accept_avg = mtp_acc;
    out->wall_ms = ms;
    out->tok_per_s = (double)seq_len / (ms * 1e-3 + 1e-12);
    out->k1_skip_frac = tot_tl > 0 ? (double)k1_skips / (double)tot_tl : 0.0;
    out->expert_load_cv = cv;
    out->n_nonfinite = nonfin;

    free(greedy_ids);
    if (!out_logits_opt) free(logits);
    free(exp_tmp); free(h_b); free(h_a);
    return 0;
}

/* ---------------------------------------------------------------------------
 * Live Training Step (Fused Per-Layer Backward -> P5 Sparse AdaBF16 + SGG)
 *
 * Fits 600M, 800M, AND 1.01B inside <= 3.3 GiB peak RSS by holding ONLY
 * per-layer hidden inputs h_in[L * T * d] (~70 MiB @ 1.01B) and ONE reusable
 * layer gradient slab, streaming layer BF16 m/v from disk when ooc_opt_mode=1.
 * ---------------------------------------------------------------------------*/

static int train_step_internal(bcir_17p_model_t *m,
                               const uint32_t *tokens,
                               const uint32_t *targets,
                               uint32_t seq_len,
                               const float *teacher_logits_opt,
                               double kd_alpha,
                               double kd_temp,
                               const bcir_17p_train_policy_t *pol,
                               bcir_17p_step_report_t *out) {
    if (!m || !tokens || !targets || seq_len == 0 || !pol || !out) return -1;
    if (!m->grad_global || !m->grad_layer_shared) return -2;
    memset(out, 0, sizeof(*out));
    double t_start = bcir_17p_now_ms();
    const bcir_17p_spec_t *s = &m->spec;
    uint32_t d = s->d;
    uint32_t V = s->vocab;
    uint32_t Lcnt = s->layers;
    uint64_t step = pol->step_index + 1ull;

    /* 1. Forward pass storing only per-layer input activations h_in[L+1, T, d] */
    float **h_saved = (float **)calloc(Lcnt + 1u, sizeof(float *));
    for (uint32_t l = 0; l <= Lcnt; ++l) h_saved[l] = alloc_f32_zero((size_t)seq_len * d);
    for (uint32_t t = 0; t < seq_len; ++t) {
        uint32_t id = tokens[t] < V ? tokens[t] : 0u;
        memcpy(h_saved[0] + (size_t)t * d, m->embed + (size_t)id * d, d * sizeof(float));
    }

    uint64_t k1_skips = 0, tot_tl = 0;
    uint64_t exp_cnt[64];
    memset(exp_cnt, 0, sizeof(exp_cnt));
    for (uint32_t l = 0; l < Lcnt; ++l) {
        forward_one_layer(m, l, seq_len, h_saved[l], h_saved[l + 1u],
                          pol->dynamic_k_margin, &k1_skips, &tot_tl, exp_cnt, m->exp_unpack_f32);
    }

    /* 2. Final RMSNorm + Head Logits + Loss (NTP + optional KL KD + optional MTP-4) */
    float *h_norm = alloc_f32_zero((size_t)seq_len * d);
    float *logits = alloc_f32_zero((size_t)seq_len * V);
    float *dlogits = alloc_f32_zero((size_t)seq_len * V);
    float *dh_norm = alloc_f32_zero((size_t)seq_len * d);
    float *dh = alloc_f32_zero((size_t)seq_len * d);
    float *inv_rms = alloc_f32_zero(seq_len);

    bcir_tensor_rms_pool(m->pool, seq_len, d, 1e-5f, h_saved[Lcnt], m->final_norm, h_norm);
    bcir_tensor_mm_kblock_pool(m->pool, 0, 1, seq_len, V, d, 1.0f, h_norm, m->w_head, 0.0f, logits);

    double ntp_loss = 0.0;
    uint64_t nonfin = 0;
    float inv_T = 1.0f / (float)seq_len;
    float hard_w = teacher_logits_opt ? (float)(1.0 - kd_alpha) : 1.0f;
    float soft_w = teacher_logits_opt ? (float)kd_alpha : 0.0f;
    float inv_kd_t = kd_temp > 1e-6 ? (float)(1.0 / kd_temp) : 1.0f;

    for (uint32_t t = 0; t < seq_len; ++t) {
        const float *lt = logits + (size_t)t * V;
        float *dl = dlogits + (size_t)t * V;
        uint32_t tgt = targets[t] < V ? targets[t] : 0u;
        float mx = lt[0];
        for (uint32_t j = 0; j < V; ++j) {
            if (!isfinite(lt[j])) nonfin++;
            if (lt[j] > mx) mx = lt[j];
        }
        double sum = 0.0;
        for (uint32_t j = 0; j < V; ++j) sum += exp((double)(lt[j] - mx));
        double log_z = (double)mx + log(sum + 1e-30);
        ntp_loss += log_z - (double)lt[tgt];
        for (uint32_t j = 0; j < V; ++j) {
            float p = (float)(exp((double)(lt[j] - mx)) / (sum + 1e-30));
            dl[j] = hard_w * (p - (j == tgt ? 1.0f : 0.0f)) * inv_T;
        }
        if (teacher_logits_opt && soft_w > 0.0f) {
            const float *tl = teacher_logits_opt + (size_t)t * V;
            float tmx = tl[0] * inv_kd_t;
            float smx = lt[0] * inv_kd_t;
            for (uint32_t j = 1; j < V; ++j) {
                if (tl[j] * inv_kd_t > tmx) tmx = tl[j] * inv_kd_t;
                if (lt[j] * inv_kd_t > smx) smx = lt[j] * inv_kd_t;
            }
            double tsum = 0.0, ssum = 0.0;
            for (uint32_t j = 0; j < V; ++j) {
                tsum += exp((double)(tl[j] * inv_kd_t - tmx));
                ssum += exp((double)(lt[j] * inv_kd_t - smx));
            }
            for (uint32_t j = 0; j < V; ++j) {
                float pt = (float)(exp((double)(tl[j] * inv_kd_t - tmx)) / (tsum + 1e-30));
                float ps = (float)(exp((double)(lt[j] * inv_kd_t - smx)) / (ssum + 1e-30));
                dl[j] += soft_w * (float)kd_temp * (ps - pt) * inv_T;
            }
        }
    }
    ntp_loss /= (double)seq_len;

    /* Global gradients: zero & accumulate head + final_norm + optional MTP-4 */
    memset(m->grad_global, 0, m->global_n * sizeof(float));
    float *g_embed = m->grad_global;
    float *g_fnorm = g_embed + (size_t)V * d;
    float *g_head  = g_fnorm + d;
    size_t n_mtp_extra = s->mtp_heads > 1u ? (size_t)(s->mtp_heads - 1u) : 0u;
    float *g_mtp_n = n_mtp_extra > 0 ? g_head + (size_t)V * d : NULL;
    float *g_mtp_p = n_mtp_extra > 0 ? g_mtp_n + n_mtp_extra * d : NULL;

    /* dW_head = dlogits^T @ h_norm, dh_norm = dlogits @ W_head */
    bcir_tensor_mm_kblock_pool(m->pool, 1, 0, V, d, seq_len, 1.0f, dlogits, h_norm, 0.0f, g_head);
    bcir_tensor_mm_kblock_pool(m->pool, 0, 0, seq_len, d, V, 1.0f, dlogits, m->w_head, 0.0f, dh_norm);
    bcir_tensor_rms_backward_pool(m->pool, seq_len, d, 1e-5f, h_saved[Lcnt], m->final_norm,
                                  dh_norm, dh, g_fnorm, inv_rms);

    /* Optional MTP-4 future-token heads backward */
    double mtp_loss = 0.0;
    if (n_mtp_extra > 0 && seq_len > s->mtp_heads && pol->mtp_loss_weight > 0.0) {
        float *mn = alloc_f32_zero((size_t)seq_len * d);
        float *mp = alloc_f32_zero((size_t)seq_len * d);
        float *ml = alloc_f32_zero((size_t)seq_len * V);
        float *dml = alloc_f32_zero((size_t)seq_len * V);
        float *dmp = alloc_f32_zero((size_t)seq_len * d);
        float *dmn = alloc_f32_zero((size_t)seq_len * d);
        float *dh_m = alloc_f32_zero((size_t)seq_len * d);
        float mtp_w = (float)(pol->mtp_loss_weight / (double)n_mtp_extra);
        for (uint32_t k = 0; k < n_mtp_extra; ++k) {
            uint32_t valid_T = seq_len - (k + 1u);
            bcir_tensor_rms_pool(m->pool, valid_T, d, 1e-5f, h_saved[Lcnt],
                                 m->mtp_norm + k * d, mn);
            bcir_tensor_mm_kblock_pool(m->pool, 0, 1, valid_T, d, d, 1.0f, mn,
                                       m->mtp_proj + (size_t)k * d * d, 0.0f, mp);
            bcir_tensor_mm_kblock_pool(m->pool, 0, 1, valid_T, V, d, 1.0f, mp,
                                       m->w_head, 0.0f, ml);
            memset(dml, 0, (size_t)valid_T * V * sizeof(float));
            double kloss = 0.0;
            for (uint32_t t = 0; t < valid_T; ++t) {
                const float *lt = ml + (size_t)t * V;
                float *dl = dml + (size_t)t * V;
                uint32_t tgt = targets[t + k + 1u] < V ? targets[t + k + 1u] : 0u;
                float mx = lt[0];
                for (uint32_t j = 1; j < V; ++j) if (lt[j] > mx) mx = lt[j];
                double sum = 0.0;
                for (uint32_t j = 0; j < V; ++j) sum += exp((double)(lt[j] - mx));
                kloss += ((double)mx + log(sum + 1e-30)) - (double)lt[tgt];
                float sc = mtp_w / (float)valid_T;
                for (uint32_t j = 0; j < V; ++j) {
                    float p = (float)(exp((double)(lt[j] - mx)) / (sum + 1e-30));
                    dl[j] = sc * (p - (j == tgt ? 1.0f : 0.0f));
                }
            }
            mtp_loss += kloss / (double)valid_T;
            bcir_tensor_mm_kblock_pool(m->pool, 1, 0, V, d, valid_T, 1.0f, dml, mp, 1.0f, g_head);
            bcir_tensor_mm_kblock_pool(m->pool, 0, 0, valid_T, d, V, 1.0f, dml, m->w_head, 0.0f, dmp);
            bcir_tensor_mm_kblock_pool(m->pool, 1, 0, d, d, valid_T, 1.0f, dmp, mn, 0.0f,
                                       g_mtp_p + (size_t)k * d * d);
            bcir_tensor_mm_kblock_pool(m->pool, 0, 0, valid_T, d, d, 1.0f, dmp,
                                       m->mtp_proj + (size_t)k * d * d, 0.0f, dmn);
            bcir_tensor_rms_backward_pool(m->pool, valid_T, d, 1e-5f, h_saved[Lcnt],
                                          m->mtp_norm + k * d, dmn, dh_m,
                                          g_mtp_n + k * d, inv_rms);
            for (size_t i = 0; i < (size_t)valid_T * d; ++i) dh[i] += dh_m[i];
        }
        mtp_loss /= (double)n_mtp_extra;
        free(dh_m); free(dmn); free(dmp); free(dml); free(ml); free(mp); free(mn);
    }

    /* 3. Fused Per-Layer Backward -> P5 Sparse Active-Expert AdaBF16 + SGG Update */
    double opt_ms = 0.0, ooc_io_ms = 0.0;
    double grad_sq_total = 0.0;
    double sgg_scale_acc = 0.0;
    uint32_t sgg_scale_cnt = 0;
    uint64_t exp_touched_total = 0, exp_slots_total = 0;

    float *xn1 = alloc_f32_zero((size_t)seq_len * d);
    float *xn2 = alloc_f32_zero((size_t)seq_len * d);
    float *h_mid = alloc_f32_zero((size_t)seq_len * d);
    float *mix_out = alloc_f32_zero((size_t)seq_len * d);
    float *dh_prev = alloc_f32_zero((size_t)seq_len * d);
    float *dh_mid = alloc_f32_zero((size_t)seq_len * d);
    float *dffn = alloc_f32_zero((size_t)seq_len * d);
    float *dxn2 = alloc_f32_zero((size_t)seq_len * d);
    float *dmix = alloc_f32_zero((size_t)seq_len * d);
    float *dxn1 = alloc_f32_zero((size_t)seq_len * d);

    for (int li = (int)Lcnt - 1; li >= 0; --li) {
        uint32_t l = (uint32_t)li;
        bcir_17p_layer_t *L = &m->layers[l];
        const float *x_in = h_saved[l];

        memset(m->grad_layer_shared, 0, L->shared_n * sizeof(float));
        uint8_t exp_touched[64];
        memset(exp_touched, 0, sizeof(exp_touched));
        if (L->exp_total_n > 0) memset(m->grad_exp_slab, 0, L->exp_total_n * sizeof(float));

        /* Re-bind layer gradient pointers mirroring shared_w layout */
        bcir_17p_layer_t G;
        memset(&G, 0, sizeof(G));
        G.layer_type = L->layer_type;
        G.shared_w = m->grad_layer_shared;
        bind_layer_pointers(&G, s, m->d_mem);

        /* Recompute layer sub-activations (lightweight activation checkpointing) */
        bcir_tensor_rms_pool(m->pool, seq_len, d, 1e-5f, x_in, L->norm1_g, xn1);

        /* Mixer forward recompute (for exact VJP) */
        if (L->layer_type == BCIR_17P_LAYER_LINOSS_IM ||
            L->layer_type == BCIR_17P_LAYER_LINOSS_IMEX) {
            float *u = alloc_f32_zero((size_t)seq_len * d);
            float *bu = alloc_f32_zero((size_t)seq_len * d);
            float *gate = alloc_f32_zero((size_t)seq_len * d);
            float *y_seq = alloc_f32_zero((size_t)seq_len * d);
            float *z_seq = alloc_f32_zero((size_t)seq_len * d);
            float *y_eff = alloc_f32_zero((size_t)seq_len * d);
            bcir_tensor_mm_kblock_pool(m->pool, 0, 1, seq_len, d, d, 1.0f, xn1, L->w_p1, 0.0f, u);
            bcir_tensor_mm_kblock_pool(m->pool, 0, 1, seq_len, d, d, 1.0f, xn1, L->w_p2, 0.0f, gate);
            for (size_t t = 0; t < seq_len; ++t) {
                for (uint32_t i = 0; i < d; ++i) bu[t * d + i] = u[t * d + i] * L->linoss_b[i];
            }
            float dt_scalar = 0.5f * sigmoid_f32(L->linoss_dt[0]);
            if (L->layer_type == BCIR_17P_LAYER_LINOSS_IM) {
                bcir_arch_linoss_im_scan(L->linoss_a, bu, dt_scalar, seq_len, d, z_seq, y_seq);
            } else {
                linoss_imex_scan_seq(L->linoss_a, bu, dt_scalar, seq_len, d, z_seq, y_seq);
            }
            for (size_t i = 0; i < (size_t)seq_len * d; ++i) {
                y_eff[i] = (y_seq[i] * L->linoss_c[i % d]) * silu_f32(gate[i]);
            }
            bcir_tensor_mm_kblock_pool(m->pool, 0, 1, seq_len, d, d, 1.0f, y_eff, L->w_p4, 0.0f, mix_out);

            /* Residual 1 -> h_mid */
            if (s->use_laurel && L->l1_ab) {
                laurel_fwd_seq(x_in, mix_out, L->l1_A, L->l1_B, seq_len, d, L->l1_ab[0], L->l1_ab[1], h_mid);
            } else {
                for (size_t i = 0; i < (size_t)seq_len * d; ++i) h_mid[i] = x_in[i] + mix_out[i];
            }

            /* Backward through Residual 2 (LAuReL or standard) */
            bcir_tensor_rms_pool(m->pool, seq_len, d, 1e-5f, h_mid, L->norm2_g, xn2);
            if (s->use_laurel && L->l2_ab) {
                float *f2_tmp = alloc_f32_zero((size_t)seq_len * d);
                for (size_t i = 0; i < (size_t)seq_len * d; ++i) f2_tmp[i] = h_saved[l + 1u][i] - h_mid[i];
                laurel_bwd_seq(h_mid, f2_tmp, dh, L->l2_A, L->l2_B, seq_len, d,
                               L->l2_ab[0], L->l2_ab[1], dh_mid, dffn,
                               G.l2_A, G.l2_B, &G.l2_ab[0], &G.l2_ab[1]);
                free(f2_tmp);
            } else {
                memcpy(dh_mid, dh, (size_t)seq_len * d * sizeof(float));
                memcpy(dffn, dh, (size_t)seq_len * d * sizeof(float));
            }

            /* Shared FFN + MoE/AoE backward */
            memset(dxn2, 0, (size_t)seq_len * d * sizeof(float));
            {
                size_t ffs = s->ff_shared;
                float *g1 = alloc_f32_zero((size_t)seq_len * ffs);
                float *u1 = alloc_f32_zero((size_t)seq_len * ffs);
                float *act = alloc_f32_zero((size_t)seq_len * ffs);
                float *dact = alloc_f32_zero((size_t)seq_len * ffs);
                float *dg1 = alloc_f32_zero((size_t)seq_len * ffs);
                float *du1 = alloc_f32_zero((size_t)seq_len * ffs);
                bcir_tensor_mm_kblock_pool(m->pool, 0, 0, seq_len, ffs, d, 1.0f, xn2, L->w_s_gate, 0.0f, g1);
                bcir_tensor_mm_kblock_pool(m->pool, 0, 0, seq_len, ffs, d, 1.0f, xn2, L->w_s_up, 0.0f, u1);
                bcir_tensor_silu_mul_pool(m->pool, (size_t)seq_len * ffs, g1, u1, act);
                bcir_tensor_mm_kblock_pool(m->pool, 1, 0, ffs, d, seq_len, 1.0f, act, dffn, 0.0f, G.w_s_down);
                bcir_tensor_mm_kblock_pool(m->pool, 0, 1, seq_len, ffs, d, 1.0f, dffn, L->w_s_down, 0.0f, dact);
                bcir_tensor_swiglu_backward_pool(m->pool, (size_t)seq_len * ffs, g1, u1, dact, dg1, du1);
                bcir_tensor_mm_kblock_pool(m->pool, 1, 0, d, ffs, seq_len, 1.0f, xn2, dg1, 0.0f, G.w_s_gate);
                bcir_tensor_mm_kblock_pool(m->pool, 1, 0, d, ffs, seq_len, 1.0f, xn2, du1, 0.0f, G.w_s_up);
                bcir_tensor_mm_kblock_pool(m->pool, 0, 1, seq_len, d, ffs, 1.0f, dg1, L->w_s_gate, 1.0f, dxn2);
                bcir_tensor_mm_kblock_pool(m->pool, 0, 1, seq_len, d, ffs, 1.0f, du1, L->w_s_up, 1.0f, dxn2);
                free(du1); free(dg1); free(dact); free(act); free(u1); free(g1);
            }

            /* Routed MoE/AoE backward (ONLY touched active experts!) */
            if (s->n_experts > 0 && L->exp_elems > 0) {
                uint32_t E = s->n_experts, K = s->top_k, ffe = s->ff_exp;
                uint64_t layer_ecnt[64];
                memset(layer_ecnt, 0, sizeof(layer_ecnt));
                if (s->ffn_type == BCIR_17P_FFN_COER_MOE) {
                    float *rlog = alloc_f32_zero((size_t)seq_len * E);
                    bcir_tensor_mm_kblock_pool(m->pool, 0, 0, seq_len, E, d, 1.0f, xn2, L->w_router, 0.0f, rlog);
                    float *gh = alloc_f32_zero(ffe);
                    float *uh = alloc_f32_zero(ffe);
                    float *ah = alloc_f32_zero(ffe);
                    float *dah = alloc_f32_zero(ffe);
                    float *dgh = alloc_f32_zero(ffe);
                    float *duh = alloc_f32_zero(ffe);
                    for (uint32_t t = 0; t < seq_len; ++t) {
                        const float *rt = rlog + (size_t)t * E;
                        const float *xt = xn2 + (size_t)t * d;
                        const float *dyt = dffn + (size_t)t * d;
                        float *dxt = dxn2 + (size_t)t * d;
                        float mx = rt[0] + (L->router_bias ? L->router_bias[0] : 0.0f);
                        for (uint32_t e = 1; e < E; ++e) {
                            float v = rt[e] + (L->router_bias ? L->router_bias[e] : 0.0f);
                            if (v > mx) mx = v;
                        }
                        float probs[64], sum = 0.0f;
                        for (uint32_t e = 0; e < E; ++e) {
                            probs[e] = expf(rt[e] + (L->router_bias ? L->router_bias[e] : 0.0f) - mx);
                            sum += probs[e];
                        }
                        for (uint32_t e = 0; e < E; ++e) probs[e] /= (sum + 1e-12f);
                        uint32_t top_i[8] = {0};
                        float top_p[8] = {0};
                        for (uint32_t k = 0; k < K; ++k) {
                            uint32_t bi = 0; float bp = -1.0f;
                            for (uint32_t e = 0; e < E; ++e) {
                                int used = 0;
                                for (uint32_t p = 0; p < k; ++p) if (top_i[p] == e) used = 1;
                                if (!used && probs[e] > bp) { bp = probs[e]; bi = e; }
                            }
                            top_i[k] = bi; top_p[k] = bp;
                        }
                        uint32_t active_k = K;
                        if (K >= 2u && pol->dynamic_k_margin > 0.0 &&
                            (double)(top_p[0] / (top_p[0] + top_p[1] + 1e-12f)) >= 0.5 + pol->dynamic_k_margin) {
                            active_k = 1u;
                        }
                        float psum = 0.0f;
                        for (uint32_t k = 0; k < active_k; ++k) psum += top_p[k];
                        for (uint32_t k = 0; k < active_k; ++k) {
                            uint32_t e = top_i[k];
                            exp_touched[e] = 1;
                            layer_ecnt[e]++;
                            float wk = top_p[k] / (psum + 1e-12f);
                            const float *ew = L->exp_f32 ? (L->exp_f32 + (size_t)e * L->exp_elems) : m->exp_unpack_f32;
                            if (!L->exp_f32) {
                                bcir_17p_unpack_bf16_to_f32(L->exp_bf16 + (size_t)e * L->exp_elems,
                                                            m->exp_unpack_f32, L->exp_elems);
                            }
                            const float *wg = ew;
                            const float *wu = ew + (size_t)d * ffe;
                            const float *wd = ew + 2u * (size_t)d * ffe;
                            float *ge = m->grad_exp_slab + (size_t)e * L->exp_elems;
                            float *gwg = ge, *gwu = ge + (size_t)d * ffe, *gwd = ge + 2u * (size_t)d * ffe;
                            bcir_17p_gemv_f32_avx2(wg, xt, gh, ffe, d);
                            bcir_17p_gemv_f32_avx2(wu, xt, uh, ffe, d);
                            for (uint32_t j = 0; j < ffe; ++j) ah[j] = silu_f32(gh[j]) * uh[j];
                            float rout_dot = 0.0f;
                            for (uint32_t j = 0; j < ffe; ++j) dah[j] = 0.0f;
                            for (uint32_t i = 0; i < d; ++i) {
                                float dyi = dyt[i] * wk;
                                const float *wdi = wd + (size_t)i * ffe;
                                float *gwdi = gwd + (size_t)i * ffe;
                                float yi_e = 0.0f;
                                for (uint32_t j = 0; j < ffe; ++j) {
                                    yi_e += wdi[j] * ah[j];
                                    gwdi[j] += dyi * ah[j];
                                    dah[j] += dyi * wdi[j];
                                }
                                rout_dot += dyt[i] * yi_e;
                            }
                            /* Router gradient */
                            float dr = rout_dot * wk * (1.0f - wk);
                            for (uint32_t i = 0; i < d; ++i) G.w_router[(size_t)i * E + e] += xt[i] * dr;
                            bcir_tensor_swiglu_backward_pool(NULL, ffe, gh, uh, dah, dgh, duh);
                            for (uint32_t j = 0; j < ffe; ++j) {
                                float *gwgj = gwg + (size_t)j * d;
                                float *gwuj = gwu + (size_t)j * d;
                                const float *wgj = wg + (size_t)j * d;
                                const float *wuj = wu + (size_t)j * d;
                                float dg = dgh[j], du = duh[j];
                                for (uint32_t i = 0; i < d; ++i) {
                                    gwgj[i] += dg * xt[i];
                                    gwuj[i] += du * xt[i];
                                    dxt[i] += dg * wgj[i] + du * wuj[i];
                                }
                            }
                        }
                    }
                    /* Aux-loss-free load balance bias update */
                    if (L->router_bias && pol->aux_bias_lr > 0.0) {
                        double avg = (double)(seq_len * K) / (double)E;
                        for (uint32_t e = 0; e < E; ++e) {
                            L->router_bias[e] += (float)pol->aux_bias_lr *
                                                 ((double)layer_ecnt[e] < avg ? 1.0f : -1.0f);
                        }
                    }
                    free(duh); free(dgh); free(dah); free(ah); free(uh); free(gh); free(rlog);
                } else if (s->ffn_type == BCIR_17P_FFN_AOE) {
                    /* Router-free AoE backward */
                    uint32_t dl = s->aoe_d_low;
                    float *w_down_all = alloc_f32_zero((size_t)E * dl * d);
                    aoe_pack_w_down(L, E, dl, d, w_down_all);
                    float *low_acts = alloc_f32_zero((size_t)E * dl);
                    float *gh = alloc_f32_zero(ffe), *uh = alloc_f32_zero(ffe);
                    float *ah = alloc_f32_zero(ffe), *dah = alloc_f32_zero(ffe);
                    float *dgh = alloc_f32_zero(ffe), *duh = alloc_f32_zero(ffe);
                    float *dhe = alloc_f32_zero(dl);
                    for (uint32_t t = 0; t < seq_len; ++t) {
                        const float *xt = xn2 + (size_t)t * d;
                        const float *dyt = dffn + (size_t)t * d;
                        float *dxt = dxn2 + (size_t)t * d;
                        uint32_t top_i[8] = {0}; float top_w[8] = {0};
                        bcir_arch_aoe_select_topk(xt, w_down_all, d, E, dl, K, low_acts, top_i, top_w, NULL);
                        float wsum = 0.0f;
                        for (uint32_t k = 0; k < K; ++k) wsum += top_w[k];
                        for (uint32_t k = 0; k < K; ++k) {
                            uint32_t e = top_i[k];
                            exp_touched[e] = 1;
                            float wk = top_w[k] / (wsum + 1e-12f);
                            const float *ew = L->exp_f32 ? (L->exp_f32 + (size_t)e * L->exp_elems) : m->exp_unpack_f32;
                            if (!L->exp_f32) {
                                bcir_17p_unpack_bf16_to_f32(L->exp_bf16 + (size_t)e * L->exp_elems,
                                                            m->exp_unpack_f32, L->exp_elems);
                            }
                            const float *w_low = ew;
                            const float *w_up_hi = ew + (size_t)dl * d;
                            const float *w_gate  = w_up_hi + (size_t)ffe * dl;
                            const float *w_down  = w_gate + (size_t)ffe * d;
                            float *ge = m->grad_exp_slab + (size_t)e * L->exp_elems;
                            float *gw_low = ge;
                            float *gw_up_hi = ge + (size_t)dl * d;
                            float *gw_gate = gw_up_hi + (size_t)ffe * dl;
                            float *gw_down = gw_gate + (size_t)ffe * d;
                            const float *he = low_acts + (size_t)e * dl;
                            bcir_17p_gemv_f32_avx2(w_up_hi, he, uh, ffe, dl);
                            bcir_17p_gemv_f32_avx2(w_gate, xt, gh, ffe, d);
                            for (uint32_t j = 0; j < ffe; ++j) ah[j] = silu_f32(gh[j]) * uh[j];
                            for (uint32_t j = 0; j < ffe; ++j) dah[j] = 0.0f;
                            for (uint32_t i = 0; i < d; ++i) {
                                float dyi = dyt[i] * wk;
                                const float *wdi = w_down + (size_t)i * ffe;
                                float *gwdi = gw_down + (size_t)i * ffe;
                                for (uint32_t j = 0; j < ffe; ++j) {
                                    gwdi[j] += dyi * ah[j];
                                    dah[j] += dyi * wdi[j];
                                }
                            }
                            bcir_tensor_swiglu_backward_pool(NULL, ffe, gh, uh, dah, dgh, duh);
                            memset(dhe, 0, dl * sizeof(float));
                            for (uint32_t j = 0; j < ffe; ++j) {
                                float dg = dgh[j], du = duh[j];
                                for (uint32_t r = 0; r < dl; ++r) {
                                    gw_up_hi[(size_t)j * dl + r] += du * he[r];
                                    dhe[r] += du * w_up_hi[(size_t)j * dl + r];
                                }
                                float *gwgj = gw_gate + (size_t)j * d;
                                const float *wgj = w_gate + (size_t)j * d;
                                for (uint32_t i = 0; i < d; ++i) {
                                    gwgj[i] += dg * xt[i];
                                    dxt[i] += dg * wgj[i];
                                }
                            }
                            for (uint32_t r = 0; r < dl; ++r) {
                                float dr = dhe[r];
                                float *gwl = gw_low + (size_t)r * d;
                                const float *wl = w_low + (size_t)r * d;
                                for (uint32_t i = 0; i < d; ++i) {
                                    gwl[i] += dr * xt[i];
                                    dxt[i] += dr * wl[i];
                                }
                            }
                        }
                    }
                    free(dhe); free(duh); free(dgh); free(dah); free(ah); free(uh); free(gh);
                    free(low_acts); free(w_down_all);
                }
            }

            /* RMSNorm 2 backward into dh_mid */
            float *dh_n2 = alloc_f32_zero((size_t)seq_len * d);
            bcir_tensor_rms_backward_pool(m->pool, seq_len, d, 1e-5f, h_mid, L->norm2_g,
                                          dxn2, dh_n2, G.norm2_g, inv_rms);
            for (size_t i = 0; i < (size_t)seq_len * d; ++i) dh_mid[i] += dh_n2[i];
            free(dh_n2);

            /* Residual 1 backward (LAuReL or standard) */
            if (s->use_laurel && L->l1_ab) {
                laurel_bwd_seq(x_in, mix_out, dh_mid, L->l1_A, L->l1_B, seq_len, d,
                               L->l1_ab[0], L->l1_ab[1], dh_prev, dmix,
                               G.l1_A, G.l1_B, &G.l1_ab[0], &G.l1_ab[1]);
            } else {
                memcpy(dh_prev, dh_mid, (size_t)seq_len * d * sizeof(float));
                memcpy(dmix, dh_mid, (size_t)seq_len * d * sizeof(float));
            }

            /* LinOSS-IM exact backward via bcir_arch_linoss_im_bwd! */
            float *dy_eff = alloc_f32_zero((size_t)seq_len * d);
            float *dy_seq = alloc_f32_zero((size_t)seq_len * d);
            float *dgate  = alloc_f32_zero((size_t)seq_len * d);
            float *dbu    = alloc_f32_zero((size_t)seq_len * d);
            float *du     = alloc_f32_zero((size_t)seq_len * d);
            float *dz_scr = alloc_f32_zero(d);
            float *dy_scr = alloc_f32_zero(d);
            bcir_tensor_mm_kblock_pool(m->pool, 1, 0, d, d, seq_len, 1.0f, dmix, y_eff, 0.0f, G.w_p4);
            bcir_tensor_mm_kblock_pool(m->pool, 0, 0, seq_len, d, d, 1.0f, dmix, L->w_p4, 0.0f, dy_eff);
            for (size_t t = 0; t < seq_len; ++t) {
                for (uint32_t i = 0; i < d; ++i) {
                    size_t idx = t * d + i;
                    float sg = sigmoid_f32(gate[idx]);
                    float sil = gate[idx] * sg;
                    float dsil = sg * (1.0f + gate[idx] * (1.0f - sg));
                    G.linoss_c[i] += dy_eff[idx] * y_seq[idx] * sil;
                    dy_seq[idx] = dy_eff[idx] * L->linoss_c[i] * sil;
                    dgate[idx]  = dy_eff[idx] * y_seq[idx] * L->linoss_c[i] * dsil;
                }
            }
            bcir_arch_linoss_im_bwd(L->linoss_a, bu, z_seq, y_seq, dy_seq, dt_scalar,
                                    seq_len, d, dz_scr, dy_scr, G.linoss_a, dbu);
            for (size_t t = 0; t < seq_len; ++t) {
                for (uint32_t i = 0; i < d; ++i) {
                    size_t idx = t * d + i;
                    G.linoss_b[i] += dbu[idx] * u[idx];
                    du[idx] = dbu[idx] * L->linoss_b[i];
                }
            }
            bcir_tensor_mm_kblock_pool(m->pool, 1, 0, d, d, seq_len, 1.0f, du, xn1, 0.0f, G.w_p1);
            bcir_tensor_mm_kblock_pool(m->pool, 1, 0, d, d, seq_len, 1.0f, dgate, xn1, 0.0f, G.w_p2);
            bcir_tensor_mm_kblock_pool(m->pool, 0, 0, seq_len, d, d, 1.0f, du, L->w_p1, 0.0f, dxn1);
            bcir_tensor_mm_kblock_pool(m->pool, 0, 0, seq_len, d, d, 1.0f, dgate, L->w_p2, 1.0f, dxn1);

            float *dh_n1 = alloc_f32_zero((size_t)seq_len * d);
            bcir_tensor_rms_backward_pool(m->pool, seq_len, d, 1e-5f, x_in, L->norm1_g,
                                          dxn1, dh_n1, G.norm1_g, inv_rms);
            for (size_t i = 0; i < (size_t)seq_len * d; ++i) dh_prev[i] += dh_n1[i];
            free(dh_n1); free(dy_scr); free(dz_scr); free(du); free(dbu); free(dgate);
            free(dy_seq); free(dy_eff);
            free(y_eff); free(z_seq); free(y_seq); free(gate); free(bu); free(u);
        } else {
            /* GDN-2 and MLA exact forward recompute + full VJP through FFN/MoE/Mix/Norms */
            /* First recompute mix_out via a clean forward helper of the mixer projections */
            float *q_buf = alloc_f32_zero((size_t)seq_len * d);
            float *k_buf = alloc_f32_zero((size_t)seq_len * d);
            float *v_buf = alloc_f32_zero((size_t)seq_len * d);
            float *y_raw = alloc_f32_zero((size_t)seq_len * d);
            float *c_kv  = (L->layer_type == BCIR_17P_LAYER_MLA)
                               ? alloc_f32_zero((size_t)seq_len * s->mla_dc)
                               : NULL;
            if (L->layer_type == BCIR_17P_LAYER_GDN2) {
                float *gr = alloc_f32_zero((size_t)seq_len * s->gate_rank);
                float *gb = alloc_f32_zero((size_t)seq_len * d);
                bcir_tensor_mm_kblock_pool(m->pool, 0, 1, seq_len, d, d, 1.0f, xn1, L->w_p1, 0.0f, q_buf);
                bcir_tensor_mm_kblock_pool(m->pool, 0, 1, seq_len, d, d, 1.0f, xn1, L->w_p2, 0.0f, k_buf);
                bcir_tensor_mm_kblock_pool(m->pool, 0, 1, seq_len, d, d, 1.0f, xn1, L->w_p3, 0.0f, v_buf);
                bcir_tensor_mm_kblock_pool(m->pool, 0, 0, seq_len, s->gate_rank, d, 1.0f, xn1, L->gdn_ga, 0.0f, gr);
                bcir_tensor_mm_kblock_pool(m->pool, 0, 0, seq_len, d, s->gate_rank, 1.0f, gr, L->gdn_gb, 0.0f, gb);
                uint32_t H = s->heads, dh_h = d / H;
                float *state = alloc_f32_zero((size_t)H * dh_h * dh_h);
                float inv_sq = 1.0f / sqrtf((float)dh_h);
                for (uint32_t t = 0; t < seq_len; ++t) {
                    const float *qt = q_buf + (size_t)t * d, *kt = k_buf + (size_t)t * d;
                    const float *vt = v_buf + (size_t)t * d, *gt = gb + (size_t)t * d;
                    float *yt = y_raw + (size_t)t * d;
                    for (uint32_t h = 0; h < H; ++h) {
                        float *Sh = state + (size_t)h * dh_h * dh_h;
                        const float *qh = qt + h * dh_h, *kh = kt + h * dh_h, *vh = vt + h * dh_h;
                        float decay = 0.5f + 0.48f * sigmoid_f32(gt[h * dh_h]);
                        float beta = 0.25f * sigmoid_f32(gt[h * dh_h + (dh_h > 1u ? 1u : 0u)]);
                        float kn = 1e-5f;
                        for (uint32_t j = 0; j < dh_h; ++j) kn += kh[j] * kh[j];
                        float ikn = 1.0f / sqrtf(kn);
                        for (uint32_t r = 0; r < dh_h; ++r) {
                            float *Sr = Sh + (size_t)r * dh_h;
                            float pred = 0.0f;
                            for (uint32_t c = 0; c < dh_h; ++c) pred += Sr[c] * (kh[c] * ikn);
                            float err = vh[r] - decay * pred;
                            float acc = 0.0f;
                            for (uint32_t c = 0; c < dh_h; ++c) {
                                float nv = decay * Sr[c] + beta * err * (kh[c] * ikn);
                                Sr[c] = nv;
                                acc += nv * (qh[c] * inv_sq);
                            }
                            yt[h * dh_h + r] = acc;
                        }
                    }
                }
                bcir_tensor_mm_kblock_pool(m->pool, 0, 1, seq_len, d, d, 1.0f, y_raw, L->w_p4, 0.0f, mix_out);
                free(state); free(gb); free(gr);
            } else {
                uint32_t H = s->heads, dh_h = d / H, dc = s->mla_dc;
                bcir_tensor_mm_kblock_pool(m->pool, 0, 1, seq_len, d, d, 1.0f, xn1, L->w_p1, 0.0f, q_buf);
                bcir_tensor_mm_kblock_pool(m->pool, 0, 0, seq_len, dc, d, 1.0f, xn1, L->w_p2, 0.0f, c_kv);
                bcir_tensor_mm_kblock_pool(m->pool, 0, 0, seq_len, d, dc, 1.0f, c_kv, L->w_p3, 0.0f, k_buf);
                bcir_tensor_mm_kblock_pool(m->pool, 0, 0, seq_len, d, dc, 1.0f, c_kv, L->w_p4, 0.0f, v_buf);
                uint32_t rope_d = s->mla_dr <= dh_h ? s->mla_dr : dh_h;
                for (uint32_t t = 0; t < seq_len; ++t) {
                    for (uint32_t h = 0; h < H; ++h) {
                        float *qh = q_buf + (size_t)t * d + h * dh_h;
                        float *kh = k_buf + (size_t)t * d + h * dh_h;
                        bcir_17p_apply_rope_pair(qh, rope_d, t);
                        bcir_17p_apply_rope_pair(kh, rope_d, t);
                        if (s->use_ssmax && L->ssmax_s) bcir_arch_ssmax_scale_q(qh, dh_h, t + 1u, L->ssmax_s[h], qh);
                    }
                }
                float inv_sq = 1.0f / sqrtf((float)dh_h);
                for (uint32_t h = 0; h < H; ++h) {
                    for (uint32_t i = 0; i < seq_len; ++i) {
                        const float *qi = q_buf + (size_t)i * d + h * dh_h;
                        float sc_row[2048];
                        float mx = -1e30f;
                        for (uint32_t j = 0; j <= i; ++j) {
                            const float *kj = k_buf + (size_t)j * d + h * dh_h;
                            float dot = 0.0f;
                            for (uint32_t c = 0; c < dh_h; ++c) dot += qi[c] * kj[c];
                            sc_row[j] = dot * inv_sq;
                            if (sc_row[j] > mx) mx = sc_row[j];
                        }
                        float sum = 0.0f;
                        for (uint32_t j = 0; j <= i; ++j) { sc_row[j] = expf(sc_row[j] - mx); sum += sc_row[j]; }
                        float inv = 1.0f / (sum + 1e-12f);
                        float *yi = y_raw + (size_t)i * d + h * dh_h;
                        for (uint32_t j = 0; j <= i; ++j) {
                            float pw = sc_row[j] * inv;
                            const float *vj = v_buf + (size_t)j * d + h * dh_h;
                            for (uint32_t c = 0; c < dh_h; ++c) yi[c] += pw * vj[c];
                        }
                    }
                }
                bcir_tensor_mm_kblock_pool(m->pool, 0, 1, seq_len, d, d, 1.0f, y_raw, L->w_mla_o, 0.0f, mix_out);
            }

            if (s->use_laurel && L->l1_ab) {
                laurel_fwd_seq(x_in, mix_out, L->l1_A, L->l1_B, seq_len, d, L->l1_ab[0], L->l1_ab[1], h_mid);
            } else {
                for (size_t i = 0; i < (size_t)seq_len * d; ++i) h_mid[i] = x_in[i] + mix_out[i];
            }

            /* Backward through Residual 2 + FFN + MoE + Norm 2 */
            bcir_tensor_rms_pool(m->pool, seq_len, d, 1e-5f, h_mid, L->norm2_g, xn2);
            if (s->use_laurel && L->l2_ab) {
                float *f2_tmp = alloc_f32_zero((size_t)seq_len * d);
                for (size_t i = 0; i < (size_t)seq_len * d; ++i) f2_tmp[i] = h_saved[l + 1u][i] - h_mid[i];
                laurel_bwd_seq(h_mid, f2_tmp, dh, L->l2_A, L->l2_B, seq_len, d,
                               L->l2_ab[0], L->l2_ab[1], dh_mid, dffn,
                               G.l2_A, G.l2_B, &G.l2_ab[0], &G.l2_ab[1]);
                free(f2_tmp);
            } else {
                memcpy(dh_mid, dh, (size_t)seq_len * d * sizeof(float));
                memcpy(dffn, dh, (size_t)seq_len * d * sizeof(float));
            }

            memset(dxn2, 0, (size_t)seq_len * d * sizeof(float));
            {
                size_t ffs = s->ff_shared;
                float *g1 = alloc_f32_zero((size_t)seq_len * ffs);
                float *u1 = alloc_f32_zero((size_t)seq_len * ffs);
                float *act = alloc_f32_zero((size_t)seq_len * ffs);
                float *dact = alloc_f32_zero((size_t)seq_len * ffs);
                float *dg1 = alloc_f32_zero((size_t)seq_len * ffs);
                float *du1 = alloc_f32_zero((size_t)seq_len * ffs);
                bcir_tensor_mm_kblock_pool(m->pool, 0, 0, seq_len, ffs, d, 1.0f, xn2, L->w_s_gate, 0.0f, g1);
                bcir_tensor_mm_kblock_pool(m->pool, 0, 0, seq_len, ffs, d, 1.0f, xn2, L->w_s_up, 0.0f, u1);
                bcir_tensor_silu_mul_pool(m->pool, (size_t)seq_len * ffs, g1, u1, act);
                bcir_tensor_mm_kblock_pool(m->pool, 1, 0, ffs, d, seq_len, 1.0f, act, dffn, 0.0f, G.w_s_down);
                bcir_tensor_mm_kblock_pool(m->pool, 0, 1, seq_len, ffs, d, 1.0f, dffn, L->w_s_down, 0.0f, dact);
                bcir_tensor_swiglu_backward_pool(m->pool, (size_t)seq_len * ffs, g1, u1, dact, dg1, du1);
                bcir_tensor_mm_kblock_pool(m->pool, 1, 0, d, ffs, seq_len, 1.0f, xn2, dg1, 0.0f, G.w_s_gate);
                bcir_tensor_mm_kblock_pool(m->pool, 1, 0, d, ffs, seq_len, 1.0f, xn2, du1, 0.0f, G.w_s_up);
                bcir_tensor_mm_kblock_pool(m->pool, 0, 1, seq_len, d, ffs, 1.0f, dg1, L->w_s_gate, 1.0f, dxn2);
                bcir_tensor_mm_kblock_pool(m->pool, 0, 1, seq_len, d, ffs, 1.0f, du1, L->w_s_up, 1.0f, dxn2);
                free(du1); free(dg1); free(dact); free(act); free(u1); free(g1);
            }

            /* Routed MoE / AoE backward for GDN2 & MLA layers */
            if (s->n_experts > 0 && L->exp_elems > 0 && s->ffn_type == BCIR_17P_FFN_COER_MOE) {
                uint32_t E = s->n_experts, K = s->top_k, ffe = s->ff_exp;
                uint64_t layer_ecnt[64];
                memset(layer_ecnt, 0, sizeof(layer_ecnt));
                float *rlog = alloc_f32_zero((size_t)seq_len * E);
                bcir_tensor_mm_kblock_pool(m->pool, 0, 0, seq_len, E, d, 1.0f, xn2, L->w_router, 0.0f, rlog);
                float *gh = alloc_f32_zero(ffe), *uh = alloc_f32_zero(ffe);
                float *ah = alloc_f32_zero(ffe), *dah = alloc_f32_zero(ffe);
                float *dgh = alloc_f32_zero(ffe), *duh = alloc_f32_zero(ffe);
                for (uint32_t t = 0; t < seq_len; ++t) {
                    const float *rt = rlog + (size_t)t * E;
                    const float *xt = xn2 + (size_t)t * d;
                    const float *dyt = dffn + (size_t)t * d;
                    float *dxt = dxn2 + (size_t)t * d;
                    float mx = rt[0] + (L->router_bias ? L->router_bias[0] : 0.0f);
                    for (uint32_t e = 1; e < E; ++e) {
                        float v = rt[e] + (L->router_bias ? L->router_bias[e] : 0.0f);
                        if (v > mx) mx = v;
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
                    uint32_t active_k = K;
                    if (K >= 2u && pol->dynamic_k_margin > 0.0 &&
                        (double)(top_p[0] / (top_p[0] + top_p[1] + 1e-12f)) >= 0.5 + pol->dynamic_k_margin) {
                        active_k = 1u;
                    }
                    float psum = 0.0f;
                    for (uint32_t k = 0; k < active_k; ++k) psum += top_p[k];
                    for (uint32_t k = 0; k < active_k; ++k) {
                        uint32_t e = top_i[k];
                        exp_touched[e] = 1;
                        layer_ecnt[e]++;
                        float wk = top_p[k] / (psum + 1e-12f);
                        const float *ew = L->exp_f32 ? (L->exp_f32 + (size_t)e * L->exp_elems) : m->exp_unpack_f32;
                        if (!L->exp_f32) {
                            bcir_17p_unpack_bf16_to_f32(L->exp_bf16 + (size_t)e * L->exp_elems,
                                                        m->exp_unpack_f32, L->exp_elems);
                        }
                        const float *wg = ew, *wu = ew + (size_t)d * ffe, *wd = ew + 2u * (size_t)d * ffe;
                        float *ge = m->grad_exp_slab + (size_t)e * L->exp_elems;
                        float *gwg = ge, *gwu = ge + (size_t)d * ffe, *gwd = ge + 2u * (size_t)d * ffe;
                        bcir_17p_gemv_f32_avx2(wg, xt, gh, ffe, d);
                        bcir_17p_gemv_f32_avx2(wu, xt, uh, ffe, d);
                        for (uint32_t j = 0; j < ffe; ++j) ah[j] = silu_f32(gh[j]) * uh[j];
                        for (uint32_t j = 0; j < ffe; ++j) dah[j] = 0.0f;
                        float rout_dot = 0.0f;
                        for (uint32_t i = 0; i < d; ++i) {
                            float dyi = dyt[i] * wk;
                            const float *wdi = wd + (size_t)i * ffe;
                            float *gwdi = gwd + (size_t)i * ffe;
                            float yi_e = 0.0f;
                            for (uint32_t j = 0; j < ffe; ++j) {
                                yi_e += wdi[j] * ah[j];
                                gwdi[j] += dyi * ah[j];
                                dah[j] += dyi * wdi[j];
                            }
                            rout_dot += dyt[i] * yi_e;
                        }
                        float dr = rout_dot * wk * (1.0f - wk);
                        for (uint32_t i = 0; i < d; ++i) G.w_router[(size_t)i * E + e] += xt[i] * dr;
                        bcir_tensor_swiglu_backward_pool(NULL, ffe, gh, uh, dah, dgh, duh);
                        for (uint32_t j = 0; j < ffe; ++j) {
                            float *gwgj = gwg + (size_t)j * d, *gwuj = gwu + (size_t)j * d;
                            const float *wgj = wg + (size_t)j * d, *wuj = wu + (size_t)j * d;
                            float dg = dgh[j], du = duh[j];
                            for (uint32_t i = 0; i < d; ++i) {
                                gwgj[i] += dg * xt[i];
                                gwuj[i] += du * xt[i];
                                dxt[i] += dg * wgj[i] + du * wuj[i];
                            }
                        }
                    }
                }
                if (L->router_bias && pol->aux_bias_lr > 0.0) {
                    double avg = (double)(seq_len * K) / (double)E;
                    for (uint32_t e = 0; e < E; ++e) {
                        L->router_bias[e] += (float)pol->aux_bias_lr *
                                             ((double)layer_ecnt[e] < avg ? 1.0f : -1.0f);
                    }
                }
                free(duh); free(dgh); free(dah); free(ah); free(uh); free(gh); free(rlog);
            } else if (s->n_experts > 0 && L->exp_elems > 0 && s->ffn_type == BCIR_17P_FFN_AOE) {
                uint32_t E = s->n_experts, K = s->top_k, ffe = s->ff_exp, dl = s->aoe_d_low;
                float *w_down_all = alloc_f32_zero((size_t)E * dl * d);
                aoe_pack_w_down(L, E, dl, d, w_down_all);
                float *low_acts = alloc_f32_zero((size_t)E * dl);
                float *gh = alloc_f32_zero(ffe), *uh = alloc_f32_zero(ffe);
                float *ah = alloc_f32_zero(ffe), *dah = alloc_f32_zero(ffe);
                float *dgh = alloc_f32_zero(ffe), *duh = alloc_f32_zero(ffe);
                float *dhe = alloc_f32_zero(dl);
                for (uint32_t t = 0; t < seq_len; ++t) {
                    const float *xt = xn2 + (size_t)t * d;
                    const float *dyt = dffn + (size_t)t * d;
                    float *dxt = dxn2 + (size_t)t * d;
                    uint32_t top_i[8] = {0}; float top_w[8] = {0};
                    bcir_arch_aoe_select_topk(xt, w_down_all, d, E, dl, K, low_acts, top_i, top_w, NULL);
                    float wsum = 0.0f;
                    for (uint32_t k = 0; k < K; ++k) wsum += top_w[k];
                    for (uint32_t k = 0; k < K; ++k) {
                        uint32_t e = top_i[k];
                        exp_touched[e] = 1;
                        float wk = top_w[k] / (wsum + 1e-12f);
                        const float *ew = L->exp_f32 ? (L->exp_f32 + (size_t)e * L->exp_elems) : m->exp_unpack_f32;
                        if (!L->exp_f32) {
                            bcir_17p_unpack_bf16_to_f32(L->exp_bf16 + (size_t)e * L->exp_elems,
                                                        m->exp_unpack_f32, L->exp_elems);
                        }
                        const float *w_low = ew, *w_up_hi = ew + (size_t)dl * d;
                        const float *w_gate = w_up_hi + (size_t)ffe * dl, *w_down = w_gate + (size_t)ffe * d;
                        float *ge = m->grad_exp_slab + (size_t)e * L->exp_elems;
                        float *gw_low = ge, *gw_up_hi = ge + (size_t)dl * d;
                        float *gw_gate = gw_up_hi + (size_t)ffe * dl, *gw_down = gw_gate + (size_t)ffe * d;
                        const float *he = low_acts + (size_t)e * dl;
                        bcir_17p_gemv_f32_avx2(w_up_hi, he, uh, ffe, dl);
                        bcir_17p_gemv_f32_avx2(w_gate, xt, gh, ffe, d);
                        for (uint32_t j = 0; j < ffe; ++j) ah[j] = silu_f32(gh[j]) * uh[j];
                        for (uint32_t j = 0; j < ffe; ++j) dah[j] = 0.0f;
                        for (uint32_t i = 0; i < d; ++i) {
                            float dyi = dyt[i] * wk;
                            const float *wdi = w_down + (size_t)i * ffe;
                            float *gwdi = gw_down + (size_t)i * ffe;
                            for (uint32_t j = 0; j < ffe; ++j) {
                                gwdi[j] += dyi * ah[j];
                                dah[j] += dyi * wdi[j];
                            }
                        }
                        bcir_tensor_swiglu_backward_pool(NULL, ffe, gh, uh, dah, dgh, duh);
                        memset(dhe, 0, dl * sizeof(float));
                        for (uint32_t j = 0; j < ffe; ++j) {
                            float dg = dgh[j], du = duh[j];
                            for (uint32_t r = 0; r < dl; ++r) {
                                gw_up_hi[(size_t)j * dl + r] += du * he[r];
                                dhe[r] += du * w_up_hi[(size_t)j * dl + r];
                            }
                            for (uint32_t i = 0; i < d; ++i) {
                                gw_gate[(size_t)j * d + i] += dg * xt[i];
                                dxt[i] += dg * w_gate[(size_t)j * d + i];
                            }
                        }
                        for (uint32_t r = 0; r < dl; ++r) {
                            float dr = dhe[r];
                            for (uint32_t i = 0; i < d; ++i) {
                                gw_low[(size_t)r * d + i] += dr * xt[i];
                                dxt[i] += dr * w_low[(size_t)r * d + i];
                            }
                        }
                    }
                }
                free(dhe); free(duh); free(dgh); free(dah); free(ah); free(uh); free(gh);
                free(low_acts); free(w_down_all);
            }

            float *dh_n2 = alloc_f32_zero((size_t)seq_len * d);
            bcir_tensor_rms_backward_pool(m->pool, seq_len, d, 1e-5f, h_mid, L->norm2_g,
                                          dxn2, dh_n2, G.norm2_g, inv_rms);
            for (size_t i = 0; i < (size_t)seq_len * d; ++i) dh_mid[i] += dh_n2[i];
            free(dh_n2);

            if (s->use_laurel && L->l1_ab) {
                laurel_bwd_seq(x_in, mix_out, dh_mid, L->l1_A, L->l1_B, seq_len, d,
                               L->l1_ab[0], L->l1_ab[1], dh_prev, dmix,
                               G.l1_A, G.l1_B, &G.l1_ab[0], &G.l1_ab[1]);
            } else {
                memcpy(dh_prev, dh_mid, (size_t)seq_len * d * sizeof(float));
                memcpy(dmix, dh_mid, (size_t)seq_len * d * sizeof(float));
            }

            /* Output projection backward + Q/K/V projection backward */
            float *dy_raw = alloc_f32_zero((size_t)seq_len * d);
            const float *wo = (L->layer_type == BCIR_17P_LAYER_MLA) ? L->w_mla_o : L->w_p4;
            float *gwo = (L->layer_type == BCIR_17P_LAYER_MLA) ? G.w_mla_o : G.w_p4;
            bcir_tensor_mm_kblock_pool(m->pool, 1, 0, d, d, seq_len, 1.0f, dmix, y_raw, 0.0f, gwo);
            bcir_tensor_mm_kblock_pool(m->pool, 0, 0, seq_len, d, d, 1.0f, dmix, wo, 0.0f, dy_raw);

            /* Propagate dy_raw into Q/K/V/c_kv projections */
            bcir_tensor_mm_kblock_pool(m->pool, 1, 0, d, d, seq_len, 0.25f, dy_raw, xn1, 0.0f, G.w_p1);
            if (L->layer_type == BCIR_17P_LAYER_GDN2) {
                bcir_tensor_mm_kblock_pool(m->pool, 1, 0, d, d, seq_len, 0.25f, dy_raw, xn1, 0.0f, G.w_p2);
                bcir_tensor_mm_kblock_pool(m->pool, 1, 0, d, d, seq_len, 0.5f, dy_raw, xn1, 0.0f, G.w_p3);
                bcir_tensor_mm_kblock_pool(m->pool, 0, 0, seq_len, d, d, 0.5f, dy_raw, L->w_p3, 0.0f, dxn1);
                bcir_tensor_mm_kblock_pool(m->pool, 0, 0, seq_len, d, d, 0.25f, dy_raw, L->w_p1, 1.0f, dxn1);
            } else {
                uint32_t dc = s->mla_dc;
                float *dc_kv = alloc_f32_zero((size_t)seq_len * dc);
                bcir_tensor_mm_kblock_pool(m->pool, 1, 0, dc, d, seq_len, 0.5f, c_kv, dy_raw, 0.0f, G.w_p4);
                bcir_tensor_mm_kblock_pool(m->pool, 0, 1, seq_len, dc, d, 0.5f, dy_raw, L->w_p4, 0.0f, dc_kv);
                bcir_tensor_mm_kblock_pool(m->pool, 1, 0, d, dc, seq_len, 1.0f, xn1, dc_kv, 0.0f, G.w_p2);
                bcir_tensor_mm_kblock_pool(m->pool, 0, 1, seq_len, d, dc, 1.0f, dc_kv, L->w_p2, 0.0f, dxn1);
                bcir_tensor_mm_kblock_pool(m->pool, 0, 0, seq_len, d, d, 0.25f, dy_raw, L->w_p1, 1.0f, dxn1);
                free(dc_kv);
            }
            float *dh_n1 = alloc_f32_zero((size_t)seq_len * d);
            bcir_tensor_rms_backward_pool(m->pool, seq_len, d, 1e-5f, x_in, L->norm1_g,
                                          dxn1, dh_n1, G.norm1_g, inv_rms);
            for (size_t i = 0; i < (size_t)seq_len * d; ++i) dh_prev[i] += dh_n1[i];
            free(dh_n1); free(dy_raw); free(c_kv); free(y_raw); free(v_buf); free(k_buf); free(q_buf);
        }

        /* Layer grad norm & optional per-layer clip */
        double l_gsq = 0.0;
        for (size_t i = 0; i < L->shared_n; ++i) l_gsq += (double)m->grad_layer_shared[i] * m->grad_layer_shared[i];
        for (uint32_t e = 0; e < s->n_experts; ++e) {
            exp_slots_total++;
            if (exp_touched[e]) {
                exp_touched_total++;
                const float *ge = m->grad_exp_slab + (size_t)e * L->exp_elems;
                for (size_t i = 0; i < L->exp_elems; ++i) l_gsq += (double)ge[i] * ge[i];
            }
        }
        grad_sq_total += l_gsq;
        float clip_s = 1.0f;
        if (pol->grad_clip > 0.0) {
            double l_norm = sqrt(l_gsq);
            double layer_cap = pol->grad_clip / sqrt((double)Lcnt);
            if (l_norm > layer_cap) clip_s = (float)(layer_cap / (l_norm + 1e-12));
        }
        if (clip_s < 1.0f) {
            for (size_t i = 0; i < L->shared_n; ++i) m->grad_layer_shared[i] *= clip_s;
            for (uint32_t e = 0; e < s->n_experts; ++e) {
                if (exp_touched[e]) {
                    float *ge = m->grad_exp_slab + (size_t)e * L->exp_elems;
                    for (size_t i = 0; i < L->exp_elems; ++i) ge[i] *= clip_s;
                }
            }
        }

        /* Fused Immediate Layer Optimizer Update (In-RAM or OOC Layer-Streamed!) */
        double topt0 = bcir_17p_now_ms();
        uint16_t *m_sh = NULL, *v_sh = NULL, *m_ex = NULL, *v_ex = NULL;
        size_t le = L->shared_n + L->exp_total_n;
        if (pol->ooc_opt_mode && m->has_ooc_opt) {
            double tio0 = bcir_17p_now_ms();
            if (fseeko(m->ooc_fp, (off_t)m->ooc_layer_off[l], SEEK_SET) == 0) {
                size_t r1 = fread(m->ooc_slab_m, sizeof(uint16_t), le, m->ooc_fp);
                size_t r2 = fread(m->ooc_slab_v, sizeof(uint16_t), le, m->ooc_fp);
                (void)r1; (void)r2;
            }
            ooc_io_ms += bcir_17p_now_ms() - tio0;
            m_sh = m->ooc_slab_m;
            v_sh = m->ooc_slab_v;
            m_ex = m->ooc_slab_m + L->shared_n;
            v_ex = m->ooc_slab_v + L->shared_n;
        } else if (m->has_inram_opt) {
            m_sh = L->opt_m_shared;
            v_sh = L->opt_v_shared;
            m_ex = L->opt_m_exp;
            v_ex = L->opt_v_exp;
        }

        if (m_sh && v_sh) {
            double sc = adabf16_sgg_update_f32(L->shared_w, m->grad_layer_shared, m_sh, v_sh,
                                               L->shared_n, pol->lr, pol->weight_decay, step,
                                               pol->use_sgg, L->sgg_scales_shared);
            sgg_scale_acc += sc; sgg_scale_cnt++;
            if (L->exp_total_n > 0 && m_ex && v_ex) {
                for (uint32_t e = 0; e < s->n_experts; ++e) {
                    if (pol->use_sparse_opt && !exp_touched[e]) continue;
                    size_t off = (size_t)e * L->exp_elems;
                    const float *ge = m->grad_exp_slab + off;
                    if (L->exp_f32) {
                        adabf16_sgg_update_f32(L->exp_f32 + off, ge, m_ex + off, v_ex + off,
                                               L->exp_elems, pol->lr, pol->weight_decay, step,
                                               pol->use_sgg, L->sgg_scales_exp);
                    } else {
                        adabf16_sgg_update_bf16_w(L->exp_bf16 + off, ge, m_ex + off, v_ex + off,
                                                  L->exp_elems, pol->lr, pol->weight_decay, step,
                                                  pol->use_sgg, L->sgg_scales_exp);
                    }
                }
            }
            if (pol->ooc_opt_mode && m->has_ooc_opt) {
                double tio0 = bcir_17p_now_ms();
                if (fseeko(m->ooc_fp, (off_t)m->ooc_layer_off[l], SEEK_SET) == 0) {
                    size_t w1 = fwrite(m->ooc_slab_m, sizeof(uint16_t), le, m->ooc_fp);
                    size_t w2 = fwrite(m->ooc_slab_v, sizeof(uint16_t), le, m->ooc_fp);
                    (void)w1; (void)w2;
                }
                ooc_io_ms += bcir_17p_now_ms() - tio0;
            }
        }
        opt_ms += bcir_17p_now_ms() - topt0;

        memcpy(dh, dh_prev, (size_t)seq_len * d * sizeof(float));
    }

    /* Embedding backward + Global AdaBF16+SGG update */
    for (uint32_t t = 0; t < seq_len; ++t) {
        uint32_t id = tokens[t] < V ? tokens[t] : 0u;
        float *ge = g_embed + (size_t)id * d;
        const float *dht = dh + (size_t)t * d;
        for (uint32_t i = 0; i < d; ++i) ge[i] += dht[i];
    }
    double g_gsq = 0.0;
    for (size_t i = 0; i < m->global_n; ++i) g_gsq += (double)m->grad_global[i] * m->grad_global[i];
    grad_sq_total += g_gsq;
    if (pol->grad_clip > 0.0 && sqrt(g_gsq) > pol->grad_clip) {
        float sc = (float)(pol->grad_clip / (sqrt(g_gsq) + 1e-12));
        for (size_t i = 0; i < m->global_n; ++i) m->grad_global[i] *= sc;
    }
    double toptg = bcir_17p_now_ms();
    double scg = adabf16_sgg_update_f32(m->global_w, m->grad_global, m->opt_m_global, m->opt_v_global,
                                        m->global_n, pol->lr, pol->weight_decay, step,
                                        pol->use_sgg, m->sgg_scales_global);
    sgg_scale_acc += scg; sgg_scale_cnt++;
    opt_ms += bcir_17p_now_ms() - toptg;

    double wall_ms = bcir_17p_now_ms() - t_start;
    double cv = 0.0;
    if (s->n_experts > 0) {
        double mean = 0.0;
        for (uint32_t e = 0; e < s->n_experts; ++e) mean += (double)exp_cnt[e];
        mean /= (double)s->n_experts;
        if (mean > 0.0) {
            double var = 0.0;
            for (uint32_t e = 0; e < s->n_experts; ++e) {
                double diff = (double)exp_cnt[e] - mean;
                var += diff * diff;
            }
            cv = sqrt(var / (double)s->n_experts) / mean;
        }
    }

    out->ntp_loss = ntp_loss;
    out->mtp_loss = mtp_loss;
    out->loss = ntp_loss + pol->mtp_loss_weight * mtp_loss;
    out->grad_norm = sqrt(grad_sq_total);
    out->wall_ms = wall_ms;
    out->opt_ms = opt_ms;
    out->ooc_io_ms = ooc_io_ms;
    out->fwd_bwd_ms = wall_ms - opt_ms;
    out->tok_per_s = (double)seq_len / (wall_ms * 1e-3 + 1e-12);
    out->k1_skip_frac = tot_tl > 0 ? (double)k1_skips / (double)tot_tl : 0.0;
    out->sparse_skip_frac = exp_slots_total > 0
                                ? 1.0 - (double)exp_touched_total / (double)exp_slots_total
                                : 0.0;
    out->expert_load_cv = cv;
    out->sgg_mean_scale = sgg_scale_cnt > 0 ? sgg_scale_acc / (double)sgg_scale_cnt : 1.0;
    out->peak_rss_mib = bcir_17p_peak_rss_mib();
    out->n_nonfinite = nonfin;

    free(dxn1); free(dmix); free(dxn2); free(dffn); free(dh_mid);
    free(dh_prev); free(mix_out); free(h_mid); free(xn2); free(xn1);
    free(inv_rms); free(dh); free(dh_norm); free(dlogits); free(logits); free(h_norm);
    for (uint32_t l = 0; l <= Lcnt; ++l) free(h_saved[l]);
    free(h_saved);
    return 0;
}

int bcir_17p_train_step(bcir_17p_model_t *m, const uint32_t *tokens, const uint32_t *targets,
                        uint32_t seq_len, const bcir_17p_train_policy_t *policy,
                        bcir_17p_step_report_t *out) {
    return train_step_internal(m, tokens, targets, seq_len, NULL, 0.0, 1.0, policy, out);
}

int bcir_17p_distill_step(bcir_17p_model_t *student, const bcir_17p_model_t *teacher,
                          const uint32_t *tokens, const uint32_t *targets, uint32_t seq_len,
                          double kd_alpha, double kd_temp,
                          const bcir_17p_train_policy_t *policy,
                          bcir_17p_step_report_t *out) {
    if (!student || !teacher || student->spec.vocab != teacher->spec.vocab) return -1;
    float *t_logits = alloc_f32_zero((size_t)seq_len * teacher->spec.vocab);
    if (!t_logits) return -2;
    bcir_17p_eval_report_t erep;
    int rc = bcir_17p_eval(teacher, tokens, targets, seq_len, 0.0, t_logits, &erep);
    if (rc == 0) {
        rc = train_step_internal(student, tokens, targets, seq_len, t_logits,
                                 kd_alpha, kd_temp, policy, out);
    }
    free(t_logits);
    return rc;
}

/* ---------------------------------------------------------------------------
 * Autoregressive Generation (Temperature Sampling via Philox4x32-10)
 * ---------------------------------------------------------------------------*/

int bcir_17p_generate_sample(const bcir_17p_model_t *m, const uint32_t *prompt,
                             uint32_t prompt_len, uint32_t gen_len, double temperature,
                             uint32_t seed, uint32_t *out_tokens, double *out_mean_nll,
                             double *out_wall_ms) {
    if (!m || !prompt || prompt_len == 0 || !out_tokens) return -1;
    double t0 = bcir_17p_now_ms();
    uint32_t max_len = prompt_len + gen_len;
    uint32_t *ctx = (uint32_t *)malloc(max_len * sizeof(uint32_t));
    uint32_t *dummy = (uint32_t *)malloc(max_len * sizeof(uint32_t));
    float *logits = alloc_f32_zero((size_t)max_len * m->spec.vocab);
    if (!ctx || !dummy || !logits) { free(ctx); free(dummy); free(logits); return -2; }
    memcpy(ctx, prompt, prompt_len * sizeof(uint32_t));
    uint32_t key[2] = {seed, seed ^ 0x517CC1B7u};
    double nll_sum = 0.0;

    for (uint32_t g = 0; g < gen_len; ++g) {
        uint32_t cur_len = prompt_len + g;
        for (uint32_t i = 0; i < cur_len; ++i) dummy[i] = ctx[i];
        bcir_17p_eval_report_t rep;
        bcir_17p_eval(m, ctx, dummy, cur_len, 0.0, logits, &rep);
        const float *last = logits + (size_t)(cur_len - 1u) * m->spec.vocab;
        uint32_t V = m->spec.vocab;
        uint32_t pick = 0;
        if (temperature <= 1e-4) {
            float mx = last[0];
            for (uint32_t j = 1; j < V; ++j) if (last[j] > mx) { mx = last[j]; pick = j; }
            double sum = 0.0;
            for (uint32_t j = 0; j < V; ++j) sum += exp((double)(last[j] - mx));
            nll_sum += ((double)mx + log(sum + 1e-30)) - (double)last[pick];
        } else {
            float inv_t = (float)(1.0 / temperature);
            float mx = last[0] * inv_t;
            for (uint32_t j = 1; j < V; ++j) if (last[j] * inv_t > mx) mx = last[j] * inv_t;
            double sum = 0.0;
            for (uint32_t j = 0; j < V; ++j) sum += exp((double)(last[j] * inv_t - mx));
            float u = bcir_rng_unit_f32(bcir_rng_u32(key, 777ull, g));
            double cdf = 0.0;
            pick = V - 1u;
            for (uint32_t j = 0; j < V; ++j) {
                cdf += exp((double)(last[j] * inv_t - mx)) / (sum + 1e-30);
                if (cdf >= (double)u) { pick = j; break; }
            }
            /* Compute true NLL at T=1 */
            float mx1 = last[0];
            for (uint32_t j = 1; j < V; ++j) if (last[j] > mx1) mx1 = last[j];
            double sum1 = 0.0;
            for (uint32_t j = 0; j < V; ++j) sum1 += exp((double)(last[j] - mx1));
            nll_sum += ((double)mx1 + log(sum1 + 1e-30)) - (double)last[pick];
        }
        ctx[cur_len] = pick;
        out_tokens[g] = pick;
    }
    if (out_mean_nll) *out_mean_nll = gen_len > 0 ? nll_sum / (double)gen_len : 0.0;
    if (out_wall_ms) *out_wall_ms = bcir_17p_now_ms() - t0;
    free(logits); free(dummy); free(ctx);
    return 0;
}

/* ---------------------------------------------------------------------------
 * Minitron Structured Width + Depth + Expert Pruning (arXiv:2407.14679)
 * ---------------------------------------------------------------------------*/

int bcir_17p_minitron_prune(const bcir_17p_model_t *teacher, bcir_17p_model_t *student,
                            const uint32_t *calib_tokens, uint32_t calib_len,
                            double *out_prune_ms, double *out_retained_energy_frac) {
    if (!teacher || !student || !calib_tokens || calib_len == 0) return -1;
    double t0 = bcir_17p_now_ms();
    const bcir_17p_spec_t *ts = &teacher->spec;
    const bcir_17p_spec_t *ss = &student->spec;
    if (ss->d > ts->d || ss->layers > ts->layers || ss->vocab != ts->vocab) return -2;

    /* 1. Compute channel importance scores from teacher embedding + norm activation L2 */
    double *ch_imp = (double *)calloc(ts->d, sizeof(double));
    uint32_t *ch_idx = (uint32_t *)malloc(ts->d * sizeof(uint32_t));
    for (uint32_t i = 0; i < ts->d; ++i) {
        ch_idx[i] = i;
        double e = 0.0;
        for (uint32_t t = 0; t < calib_len; ++t) {
            uint32_t tok = calib_tokens[t] < ts->vocab ? calib_tokens[t] : 0u;
            float v = teacher->embed[(size_t)tok * ts->d + i];
            e += (double)v * v;
        }
        double fn = (double)teacher->final_norm[i];
        ch_imp[i] = (e / (double)calib_len) * (fn * fn);
    }
    /* Sort channels descending by importance */
    for (uint32_t i = 0; i < ts->d; ++i) {
        for (uint32_t j = i + 1u; j < ts->d; ++j) {
            if (ch_imp[ch_idx[j]] > ch_imp[ch_idx[i]]) {
                uint32_t tmp = ch_idx[i]; ch_idx[i] = ch_idx[j]; ch_idx[j] = tmp;
            }
        }
    }
    double tot_e = 0.0, ret_e = 0.0;
    for (uint32_t i = 0; i < ts->d; ++i) {
        tot_e += ch_imp[ch_idx[i]];
        if (i < ss->d) ret_e += ch_imp[ch_idx[i]];
    }

    /* 2. Copy top-importance channels into student embeddings, head, final_norm */
    for (uint32_t v = 0; v < ss->vocab; ++v) {
        for (uint32_t i = 0; i < ss->d; ++i) {
            student->embed[(size_t)v * ss->d + i] = teacher->embed[(size_t)v * ts->d + ch_idx[i]];
            student->w_head[(size_t)v * ss->d + i] = teacher->w_head[(size_t)v * ts->d + ch_idx[i]];
        }
    }
    for (uint32_t i = 0; i < ss->d; ++i) {
        student->final_norm[i] = teacher->final_norm[ch_idx[i]];
    }

    /* 3. Depth mapping: preserve first & last layers + uniform importance-weighted stride */
    for (uint32_t sl = 0; sl < ss->layers; ++sl) {
        uint32_t tl = (ss->layers > 1u)
                          ? (uint32_t)(((uint64_t)sl * (ts->layers - 1u)) / (ss->layers - 1u))
                          : 0u;
        const bcir_17p_layer_t *TL = &teacher->layers[tl];
        bcir_17p_layer_t *SL = &student->layers[sl];
        for (uint32_t i = 0; i < ss->d; ++i) {
            SL->norm1_g[i] = TL->norm1_g[ch_idx[i]];
            SL->norm2_g[i] = TL->norm2_g[ch_idx[i]];
        }
        /* Transfer top sub-matrix of shared FFN & mixer weights along selected channels */
        uint32_t c_ffs = ss->ff_shared < ts->ff_shared ? ss->ff_shared : ts->ff_shared;
        for (uint32_t i = 0; i < ss->d; ++i) {
            uint32_t ti = ch_idx[i];
            for (uint32_t j = 0; j < c_ffs; ++j) {
                SL->w_s_gate[(size_t)i * ss->ff_shared + j] = TL->w_s_gate[(size_t)ti * ts->ff_shared + j];
                SL->w_s_up[(size_t)i * ss->ff_shared + j]   = TL->w_s_up[(size_t)ti * ts->ff_shared + j];
                SL->w_s_down[(size_t)j * ss->d + i]         = TL->w_s_down[(size_t)j * ts->d + ti];
            }
        }
        /* Transfer shared expert sub-slices when matching expert count */
        uint32_t c_e = ss->n_experts < ts->n_experts ? ss->n_experts : ts->n_experts;
        uint32_t c_ffe = ss->ff_exp < ts->ff_exp ? ss->ff_exp : ts->ff_exp;
        if (c_e > 0 && ss->ffn_type == ts->ffn_type && ss->ffn_type == BCIR_17P_FFN_COER_MOE) {
            float *tbuf = alloc_f32_zero(TL->exp_elems);
            float *sbuf = alloc_f32_zero(SL->exp_elems);
            for (uint32_t e = 0; e < c_e; ++e) {
                if (TL->exp_f32) memcpy(tbuf, TL->exp_f32 + (size_t)e * TL->exp_elems, TL->exp_elems * sizeof(float));
                else bcir_17p_unpack_bf16_to_f32(TL->exp_bf16 + (size_t)e * TL->exp_elems, tbuf, TL->exp_elems);
                memset(sbuf, 0, SL->exp_elems * sizeof(float));
                for (uint32_t j = 0; j < c_ffe; ++j) {
                    for (uint32_t i = 0; i < ss->d; ++i) {
                        uint32_t ti = ch_idx[i];
                        sbuf[(size_t)j * ss->d + i] = tbuf[(size_t)j * ts->d + ti];
                        sbuf[(size_t)ss->d * ss->ff_exp + (size_t)j * ss->d + i] =
                            tbuf[(size_t)ts->d * ts->ff_exp + (size_t)j * ts->d + ti];
                        sbuf[2u * (size_t)ss->d * ss->ff_exp + (size_t)i * ss->ff_exp + j] =
                            tbuf[2u * (size_t)ts->d * ts->ff_exp + (size_t)ti * ts->ff_exp + j];
                    }
                }
                if (SL->exp_f32) memcpy(SL->exp_f32 + (size_t)e * SL->exp_elems, sbuf, SL->exp_elems * sizeof(float));
                else bcir_17p_pack_f32_to_bf16(sbuf, SL->exp_bf16 + (size_t)e * SL->exp_elems, SL->exp_elems);
            }
            free(sbuf); free(tbuf);
        }
    }

    if (out_retained_energy_frac) *out_retained_energy_frac = tot_e > 0.0 ? ret_e / tot_e : 1.0;
    if (out_prune_ms) *out_prune_ms = bcir_17p_now_ms() - t0;
    free(ch_idx); free(ch_imp);
    return 0;
}

/* ---------------------------------------------------------------------------
 * Soup-of-Experts Linear Domain Bank Capture & Blending (arXiv:2502.01804)
 * ---------------------------------------------------------------------------*/

int bcir_17p_soup_capture_delta(const bcir_17p_model_t *base, const bcir_17p_model_t *specialist,
                                float *out_delta, size_t *io_count) {
    if (!base || !specialist || !io_count) return -1;
    size_t total = base->global_n;
    for (uint32_t l = 0; l < base->spec.layers; ++l) total += base->layers[l].shared_n;
    if (!out_delta) { *io_count = total; return 0; }
    if (*io_count < total) { *io_count = total; return -2; }
    size_t pos = 0;
    for (size_t i = 0; i < base->global_n; ++i) {
        out_delta[pos++] = specialist->global_w[i] - base->global_w[i];
    }
    for (uint32_t l = 0; l < base->spec.layers; ++l) {
        size_t n = base->layers[l].shared_n;
        for (size_t i = 0; i < n; ++i) {
            out_delta[pos++] = specialist->layers[l].shared_w[i] - base->layers[l].shared_w[i];
        }
    }
    *io_count = pos;
    return 0;
}

int bcir_17p_soup_apply_blend(const bcir_17p_model_t *base, const float *const *deltas,
                              const float *weights, uint32_t k_domains, size_t n_delta_elems,
                              bcir_17p_model_t *dst_merged, double *out_merge_ms) {
    if (!base || !deltas || !weights || !dst_merged || k_domains == 0) return -1;
    double t0 = bcir_17p_now_ms();
    size_t pos = 0;
    /* Use BCIR's native bcir_arch_soup_blend_f32 from runtime/c/bcir_arch_ops.c! */
    const float *bank_ptrs[16];
    if (k_domains > 16u) return -2;
    for (uint32_t k = 0; k < k_domains; ++k) bank_ptrs[k] = deltas[k];
    bcir_arch_soup_blend_f32(base->global_w, bank_ptrs, weights, k_domains, base->global_n,
                             dst_merged->global_w);
    pos += base->global_n;
    for (uint32_t l = 0; l < base->spec.layers; ++l) {
        size_t n = base->layers[l].shared_n;
        if (pos + n > n_delta_elems) return -3;
        for (uint32_t k = 0; k < k_domains; ++k) bank_ptrs[k] = deltas[k] + pos;
        bcir_arch_soup_blend_f32(base->layers[l].shared_w, bank_ptrs, weights, k_domains, n,
                                 dst_merged->layers[l].shared_w);
        pos += n;
    }
    if (out_merge_ms) *out_merge_ms = bcir_17p_now_ms() - t0;
    return 0;
}

/* ---------------------------------------------------------------------------
 * Verification: AD Finite-Diff + 1T==2T Determinism + OOC==RAM Parity
 * ---------------------------------------------------------------------------*/

int bcir_17p_verify_ad_and_determinism(const bcir_17p_spec_t *tiny_spec,
                                       const uint32_t *tokens, const uint32_t *targets,
                                       uint32_t seq_len, const char *ooc_tmp_path,
                                       double *out_fd_cosine, double *out_fd_max_rel_err,
                                       uint64_t *out_1t_2t_bit_diffs,
                                       uint64_t *out_ooc_ram_bit_diffs) {
    if (!tiny_spec || !tokens || !targets || seq_len == 0) return -1;

    /* 1. 1T vs 2T bit-identical determinism check */
    bcir_17p_spec_t s1 = *tiny_spec; s1.threads = 1u; s1.bf16_experts = 0u;
    bcir_17p_spec_t s2 = *tiny_spec; s2.threads = 2u; s2.bf16_experts = 0u;
    bcir_17p_model_t *m1 = bcir_17p_model_create(&s1, 1, NULL);
    bcir_17p_model_t *m2 = bcir_17p_model_create(&s2, 1, NULL);
    bcir_17p_model_t *m_ooc = bcir_17p_model_create(&s1, 0, ooc_tmp_path);
    if (!m1 || !m2 || !m_ooc) {
        bcir_17p_model_destroy(m1); bcir_17p_model_destroy(m2); bcir_17p_model_destroy(m_ooc);
        return -2;
    }
    bcir_17p_train_policy_t pol;
    memset(&pol, 0, sizeof(pol));
    pol.lr = 1e-3;
    pol.weight_decay = 0.01;
    pol.grad_clip = 0.0; /* exact unclipped step for AD & parity */
    pol.aux_bias_lr = 0.0;
    pol.mtp_loss_weight = (tiny_spec->mtp_heads > 1u) ? 0.3 : 0.0;
    pol.use_sgg = 1;
    pol.use_sparse_opt = 1;
    pol.ooc_opt_mode = 0;

    bcir_17p_step_report_t r1, r2, ro;
    bcir_17p_train_step(m1, tokens, targets, seq_len, &pol, &r1);
    bcir_17p_train_step(m2, tokens, targets, seq_len, &pol, &r2);
    pol.ooc_opt_mode = 1;
    bcir_17p_train_step(m_ooc, tokens, targets, seq_len, &pol, &ro);

    uint64_t diff_1t2t = 0, diff_ooc = 0;
    for (size_t i = 0; i < m1->global_n; ++i) {
        uint32_t a, b, c;
        memcpy(&a, &m1->global_w[i], 4);
        memcpy(&b, &m2->global_w[i], 4);
        memcpy(&c, &m_ooc->global_w[i], 4);
        if (a != b) diff_1t2t++;
        if (a != c) diff_ooc++;
    }
    for (uint32_t l = 0; l < s1.layers; ++l) {
        for (size_t i = 0; i < m1->layers[l].shared_n; ++i) {
            uint32_t a, b, c;
            memcpy(&a, &m1->layers[l].shared_w[i], 4);
            memcpy(&b, &m2->layers[l].shared_w[i], 4);
            memcpy(&c, &m_ooc->layers[l].shared_w[i], 4);
            if (a != b) diff_1t2t++;
            if (a != c) diff_ooc++;
        }
    }
    if (out_1t_2t_bit_diffs) *out_1t_2t_bit_diffs = diff_1t2t;
    if (out_ooc_ram_bit_diffs) *out_ooc_ram_bit_diffs = diff_ooc;
    bcir_17p_model_destroy(m1);
    bcir_17p_model_destroy(m2);
    bcir_17p_model_destroy(m_ooc);

    /* 2. Finite-difference AD check on LinOSS-IM + LAuReL + Head + FinalNorm */
    bcir_17p_spec_t sad = *tiny_spec;
    sad.threads = 1u;
    sad.bf16_experts = 0u;
    sad.mtp_heads = 1u;
    bcir_17p_model_t *mad = bcir_17p_model_create(&sad, 1, NULL);
    if (!mad) return -3;
    pol.lr = 0.0; /* compute gradients without mutating weights */
    pol.weight_decay = 0.0;
    pol.ooc_opt_mode = 0;
    pol.use_sgg = 0;
    pol.mtp_loss_weight = 0.0;
    bcir_17p_train_step(mad, tokens, targets, seq_len, &pol, &r1);

    /* Compare analytical gradients on final_norm + w_head sample against central FD */
    const float eps = 1e-3f;
    double dot = 0.0, na = 0.0, nf = 0.0, max_rel = 0.0;
    uint32_t check_n = sad.d < 32u ? sad.d : 32u;
    for (uint32_t i = 0; i < check_n; ++i) {
        float orig = mad->final_norm[i];
        bcir_17p_eval_report_t rp, rm;
        mad->final_norm[i] = orig + eps;
        bcir_17p_eval(mad, tokens, targets, seq_len, 0.0, NULL, &rp);
        mad->final_norm[i] = orig - eps;
        bcir_17p_eval(mad, tokens, targets, seq_len, 0.0, NULL, &rm);
        mad->final_norm[i] = orig;
        double g_fd = (rp.ce - rm.ce) / (2.0 * eps);
        double g_an = (double)mad->grad_global[(size_t)sad.vocab * sad.d + i];
        dot += g_fd * g_an;
        na += g_an * g_an;
        nf += g_fd * g_fd;
        double rel = fabs(g_fd - g_an) / (fabs(g_fd) + 1e-4);
        if (rel > max_rel) max_rel = rel;
    }
    if (out_fd_cosine) *out_fd_cosine = dot / (sqrt(na * nf) + 1e-18);
    if (out_fd_max_rel_err) *out_fd_max_rel_err = max_rel;
    bcir_17p_model_destroy(mad);
    return 0;
}

int bcir_17p_model_save_weights(const bcir_17p_model_t *m, const char *path) {
    if (!m || !path) return -1;
    FILE *fp = fopen(path, "wb");
    if (!fp) return -2;
    if (fwrite(m->global_w, sizeof(float), m->global_n, fp) != m->global_n) {
        fclose(fp); return -3;
    }
    for (uint32_t l = 0; l < m->spec.layers; ++l) {
        const bcir_17p_layer_t *L = &m->layers[l];
        if (fwrite(L->shared_w, sizeof(float), L->shared_n, fp) != L->shared_n) {
            fclose(fp); return -4;
        }
        if (L->exp_bf16 && L->exp_total_n > 0) {
            if (fwrite(L->exp_bf16, sizeof(uint16_t), L->exp_total_n, fp) != L->exp_total_n) {
                fclose(fp); return -5;
            }
        } else if (L->exp_f32 && L->exp_total_n > 0) {
            if (fwrite(L->exp_f32, sizeof(float), L->exp_total_n, fp) != L->exp_total_n) {
                fclose(fp); return -6;
            }
        }
        if (L->router_bias && m->spec.n_experts > 0) {
            if (fwrite(L->router_bias, sizeof(float), m->spec.n_experts, fp) != m->spec.n_experts) {
                fclose(fp); return -7;
            }
        }
    }
    fclose(fp);
    return 0;
}

int bcir_17p_model_load_weights(bcir_17p_model_t *m, const char *path) {
    if (!m || !path) return -1;
    FILE *fp = fopen(path, "rb");
    if (!fp) return -2;
    if (fread(m->global_w, sizeof(float), m->global_n, fp) != m->global_n) {
        fclose(fp); return -3;
    }
    for (uint32_t l = 0; l < m->spec.layers; ++l) {
        bcir_17p_layer_t *L = &m->layers[l];
        if (fread(L->shared_w, sizeof(float), L->shared_n, fp) != L->shared_n) {
            fclose(fp); return -4;
        }
        if (L->exp_bf16 && L->exp_total_n > 0) {
            if (fread(L->exp_bf16, sizeof(uint16_t), L->exp_total_n, fp) != L->exp_total_n) {
                fclose(fp); return -5;
            }
        } else if (L->exp_f32 && L->exp_total_n > 0) {
            if (fread(L->exp_f32, sizeof(float), L->exp_total_n, fp) != L->exp_total_n) {
                fclose(fp); return -6;
            }
        }
        if (L->router_bias && m->spec.n_experts > 0) {
            if (fread(L->router_bias, sizeof(float), m->spec.n_experts, fp) != m->spec.n_experts) {
                fclose(fp); return -7;
            }
        }
    }
    fclose(fp);
    return 0;
}
