/*===- bcir_avx2_mixer_engine.c - Unified Haswell-EP AVX2 Mixer+SLM Engine --===
 * Wires ALL Haswell-EP AVX2+FMA+F16C kernels (KERN_0..KERN_16) from
 * runtime/c/bcir_asm_avx2.c into a zero-overhead, 0-bit 1T==2T deterministic
 * training & cached B=1 decode runtime for GQA, MPK, Global Wedge, and
 * optional UC-8b/SLM-7 FeatureEmbedding.
 *===------------------------------------------------------------------------===*/
#define _POSIX_C_SOURCE 200809L
#include "bcir_avx2_mixer_engine.h"
#include "bcir_asm_avx2.h"
#include "bcir_tensor.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#if defined(__x86_64__) && defined(__linux__)
#include <immintrin.h>
#define AMIX_X86_AVX2 1
#endif

static double now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1000.0 + (double)ts.tv_nsec * 1e-6;
}

/* ---- Deterministic SplitMix64 + Box-Muller Gaussian PRNG ---- */
typedef struct amix_rng {
    uint64_t state;
    int has_spare;
    double spare;
} amix_rng;

static uint64_t rng_u64(amix_rng *r) {
    uint64_t z = (r->state += 0x9E3779B97F4A7C15ULL);
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
    return z ^ (z >> 31);
}

static double rng_uniform(amix_rng *r) {
    return ((double)(rng_u64(r) >> 11) + 0.5) * (1.0 / 9007199254740992.0);
}

static float rng_normal(amix_rng *r, double sigma) {
    if (r->has_spare) {
        r->has_spare = 0;
        return (float)(r->spare * sigma);
    }
    double u1 = rng_uniform(r);
    double u2 = rng_uniform(r);
    double mag = sqrt(-2.0 * log(u1));
    double ang = 6.28318530717958647692 * u2;
    r->spare = mag * sin(ang);
    r->has_spare = 1;
    return (float)(mag * cos(ang) * sigma);
}

/* ---- Per-layer parameter offsets & activation cache ---- */
typedef struct amix_layer_offs {
    uint32_t kind;
    size_t norm1, wo, norm2, wgate, wup, wdown;
    /* GQA / MPK */
    size_t wq, wk, wv;
    /* MPK specific */
    size_t mpk_wr, mpk_trans, mpk_u, mpk_qn, mpk_p0, mpk_br, o_norm;
    /* WEDGE specific */
    size_t wedge_z, wedge_p, wedge_c, wedge_a, wedge_b;
} amix_layer_offs;

typedef struct amix_layer_acts {
    float *x_in;     /* [BT, D] */
    float *n1;       /* [BT, D] */
    float *ctx;      /* [BT, D] */
    float *x_mid;    /* [BT, D] */
    float *n2;       /* [BT, D] */
    float *gate;     /* [BT, ff] */
    float *up;       /* [BT, ff] */
    float *h;        /* [BT, ff] */
    /* GQA */
    float *q, *k, *v, *lse;
    /* MPK */
    float *rpre, *y_raw;
    /* WEDGE */
    float *wz, *wv, *wp, *wc, *wg, *wa_sig;
} amix_layer_acts;

#define AMIX_MAX_TENSORS (AMIX_MAX_LAYERS * 18u + 8u)

struct amix_model {
    amix_spec spec;
    void *pool_mem;
    bcir_tensor_pool *pool;

    size_t n_params;
    size_t n_tensors;
    amix_tensor_info tensors[AMIX_MAX_TENSORS];
    amix_layer_offs loff[AMIX_MAX_LAYERS];
    size_t off_embed, off_feat_proj, off_final_norm, off_lm_head;

    float *weights;
    float *grads;

    /* Optimizer states: exact FP32 or KERN_5 F16C block-64 */
    float *m1_f32;
    float *m2_f32;
    uint16_t *m1_f16;
    float *m1_sc;
    uint16_t *m2_f16;
    float *m2_sc;
    size_t f16_nblocks;
    uint64_t opt_step_n;
    double b1_pow, b2_pow;

    /* Optional UC-8b / SLM-7 vocab features [V, F] */
    float *vocab_feats;
    float *feat_emb;    /* [V, D] */
    float *d_feat_emb;  /* [V, D] */
    int has_vocab_feats;

    /* RoPE tables [max_T, dh/2] */
    float *rope_cos;
    float *rope_sin;

    /* Forward/backward activation cache & reusable scratch */
    amix_layer_acts *acts;
    float *x_pre_final;   /* [BT, D] */
    float *x_final;       /* [BT, D] */
    float *logits;        /* [BT, V] */
    float *d_logits;      /* [BT, V] */
    double *ce_row_ws;    /* [BT] */
    float *dx;            /* [BT, D] */
    float *dn1;           /* [BT, D] */
    float *dn2;           /* [BT, D] */
    float *dctx;          /* [BT, D] */
    float *dh_buf;        /* [BT, ff] */
    float *dgate_buf;     /* [BT, ff] */
    float *dup_buf;       /* [BT, ff] */
    float *dq_buf;        /* [BT, D] */
    float *dk_buf;        /* [BT, D] */
    float *dv_buf;        /* [BT, D] */
    float *drpre_buf;     /* [BT, H] */
    float *dyraw_buf;     /* [BT, D] */
    float *dg_buf;        /* [BT, D] */
    float *dapre_buf;     /* [BT, D] */
    float *dp_buf;        /* [BT, P] */
    float *dc_buf;        /* [BT, R] */
    float *dz_buf;        /* [BT, R] */
    float *rms_inv_ws;    /* [max(BT, BT*H)] */
    double *mpk_ws;       /* KERN_14 workspace */
    size_t mpk_ws_doubles;
    size_t workspace_bytes;
};

/* ---- GEMM dispatcher (KERN_0) ---- */
static inline void amix_mm(amix_model *m, int ta, int tb, size_t M, size_t N, size_t K,
                           float alpha, const float *A, const float *B, float beta, float *C) {
    if (m->spec.mm_mode == 1u) {
        bcir_asm_avx2_mm_fused_pool(m->pool, ta, tb, M, N, K, alpha, A, B, beta, C);
    } else {
        bcir_asm_avx2_mm_select_pool(m->pool, ta, tb, M, N, K, alpha, A, B, beta, C);
    }
}

/* ---- Vectorized helpers (RoPE, Wedge gate, residual add) ---- */
typedef struct rope_job {
    size_t B, T, H, dh;
    const float *cos_tab, *sin_tab;
    float *x;
    int backward;
} rope_job;

static void rope_apply_task(void *arg, size_t task) {
    const rope_job *j = (const rope_job *)arg;
    size_t b = task / j->T;
    size_t t = task % j->T;
    size_t half = j->dh / 2u;
    const float *ct = j->cos_tab + t * half;
    const float *st = j->sin_tab + t * half;
    float *row = j->x + (b * j->T + t) * j->H * j->dh;
    float sign = j->backward ? -1.0f : 1.0f;
    size_t h, k;
    for (h = 0u; h < j->H; ++h) {
        float *x1 = row + h * j->dh;
        float *x2 = x1 + half;
        for (k = 0u; k < half; ++k) {
            float a = x1[k], b2 = x2[k];
            float c = ct[k], s = st[k] * sign;
            x1[k] = a * c - b2 * s;
            x2[k] = b2 * c + a * s;
        }
    }
}

static void amix_rope_inplace(amix_model *m, float *x, size_t B, size_t T, size_t H, size_t dh, int backward) {
    rope_job j;
    j.B = B; j.T = T; j.H = H; j.dh = dh;
    j.cos_tab = m->rope_cos; j.sin_tab = m->rope_sin;
    j.x = x; j.backward = backward;
    size_t tasks = B * T;
    if (m->pool != NULL && tasks >= 32u) {
        bcir_tensor_pool_run(m->pool, rope_apply_task, &j, tasks);
    } else {
        size_t t;
        for (t = 0u; t < tasks; ++t) rope_apply_task(&j, t);
    }
}

static void wedge_gate_fwd(size_t n, const float *n1, const float *g, const float *a_pre,
                           float *a_sig_out, float *ctx_out) {
    size_t i;
    for (i = 0u; i < n; ++i) {
        float x = a_pre[i];
        float s = (x >= 0.0f) ? (1.0f / (1.0f + expf(-x))) : (expf(x) / (1.0f + expf(x)));
        if (s < 1e-30f) s = 0.0f;
        a_sig_out[i] = s;
        ctx_out[i] = s * n1[i] + (1.0f - s) * g[i];
    }
}

static void wedge_gate_bwd(size_t n, const float *n1, const float *g, const float *a_sig,
                           const float *dctx, float *dn1_out, float *dg_out, float *da_pre_out) {
    size_t i;
    for (i = 0u; i < n; ++i) {
        float s = a_sig[i];
        float oms = 1.0f - s;
        float d = dctx[i];
        float dn1 = d * s;
        float dg = d * oms;
        float da = d * (n1[i] - g[i]) * s * oms;
        if (dn1 > -1e-30f && dn1 < 1e-30f) dn1 = 0.0f;
        if (dg > -1e-30f && dg < 1e-30f) dg = 0.0f;
        if (da > -1e-30f && da < 1e-30f) da = 0.0f;
        dn1_out[i] = dn1;
        dg_out[i] = dg;
        da_pre_out[i] = da;
    }
}

/* ---- Tensor registry helper ---- */
static size_t reg_tensor(amix_model *m, const char *name, size_t rows, size_t cols,
                         int layer, int is_layer_mat, int no_decay) {
    size_t off = m->n_params;
    amix_tensor_info *ti = &m->tensors[m->n_tensors++];
    ti->offset = off;
    ti->rows = rows;
    ti->cols = cols;
    ti->layer = layer;
    ti->is_layer_mat = is_layer_mat;
    ti->no_decay = no_decay;
    snprintf(ti->name, sizeof(ti->name), "%s", name);
    m->n_params += rows * cols;
    return off;
}

static void *xcalloc(size_t n, size_t sz, size_t *track) {
    void *p = calloc(n > 0u ? n : 1u, sz);
    if (track != NULL && p != NULL) *track += n * sz;
    return p;
}

#define AMIX_MAX_MPK_STATES  64u
#define AMIX_MAX_HEAD_DIM   128u
#define AMIX_MAX_WEDGE_RANK  64u
#define AMIX_MAX_WEDGE_PAIRS ((AMIX_MAX_WEDGE_RANK * (AMIX_MAX_WEDGE_RANK - 1u)) / 2u)

static int amix_validate_dims(const amix_spec *sp) {
    if (sp == NULL || sp->vocab == 0u || sp->width == 0u ||
        sp->heads == 0u || sp->kvheads == 0u || sp->layers == 0u ||
        sp->layers > AMIX_MAX_LAYERS || sp->ff == 0u ||
        (sp->width % sp->heads) != 0u || (sp->heads % sp->kvheads) != 0u) {
        return 0;
    }
    size_t dh = sp->width / sp->heads;
    if (dh == 0u || dh > AMIX_MAX_HEAD_DIM) return 0;
    size_t S = (sp->mpk_states == 0u) ? 16u : (size_t)sp->mpk_states;
    size_t R = (sp->wedge_rank == 0u) ? 22u : (size_t)sp->wedge_rank;
    for (size_t l = 0u; l < sp->layers; ++l) {
        uint32_t kind = sp->layer_mixer[l];
        if (kind > AMIX_WEDGE_GNORM) return 0;
        if (kind == AMIX_GQA && (dh % 2u) != 0u) return 0;
        if (kind == AMIX_MPK && (S == 0u || S > AMIX_MAX_MPK_STATES)) return 0;
        if ((kind == AMIX_WEDGE || kind == AMIX_WEDGE_ONORM || kind == AMIX_WEDGE_GNORM) &&
            (R < 2u || R > AMIX_MAX_WEDGE_RANK)) {
            return 0;
        }
    }
    return 1;
}

amix_model *amix_create(const amix_spec *spec) {
    if (!amix_validate_dims(spec) || spec->batch == 0u || spec->time == 0u) {
        return NULL;
    }
    amix_model *m = (amix_model *)calloc(1u, sizeof(amix_model));
    if (m == NULL) return NULL;
    m->spec = *spec;
    if (m->spec.mpk_states == 0u) m->spec.mpk_states = 16u;
    if (m->spec.wedge_rank == 0u) m->spec.wedge_rank = 22u;
    if (m->spec.rope_base <= 0.0) m->spec.rope_base = 10000.0;
    if (m->spec.rms_eps <= 0.0) m->spec.rms_eps = 1e-5;
    if (m->spec.threads == 0u) m->spec.threads = 1u;

    if (m->spec.threads > 1u) {
        size_t psz = bcir_tensor_pool_size(m->spec.threads);
        m->pool_mem = psz ? calloc(1u, psz) : NULL;
        m->pool = m->pool_mem ? bcir_tensor_pool_init(m->pool_mem, psz, m->spec.threads) : NULL;
    }

    size_t V = m->spec.vocab, D = m->spec.width, H = m->spec.heads, HKV = m->spec.kvheads;
    size_t dh = D / H, L = m->spec.layers, FF = m->spec.ff;
    size_t S = m->spec.mpk_states, R = m->spec.wedge_rank, P = (R * (R - 1u)) / 2u;
    size_t F = m->spec.feat_dim;
    size_t l;
    char nm[48];

    /* 1. Register parameter layout (exact match to torch_adv_mixer.py) */
    m->off_embed = reg_tensor(m, "embed", V, D, -1, 0, 0);
    if (F > 0u) {
        m->off_feat_proj = reg_tensor(m, "feat_proj", F, D, -1, 0, 0);
    }
    for (l = 0u; l < L; ++l) {
        uint32_t kind = m->spec.layer_mixer[l];
        amix_layer_offs *lo = &m->loff[l];
        lo->kind = kind;
        snprintf(nm, sizeof(nm), "L%zu.norm1", l);
        lo->norm1 = reg_tensor(m, nm, 1u, D, (int)l, 0, 1);
        if (kind == AMIX_GQA) {
            snprintf(nm, sizeof(nm), "L%zu.wq", l); lo->wq = reg_tensor(m, nm, H * dh, D, (int)l, 1, 0);
            snprintf(nm, sizeof(nm), "L%zu.wk", l); lo->wk = reg_tensor(m, nm, HKV * dh, D, (int)l, 1, 0);
            snprintf(nm, sizeof(nm), "L%zu.wv", l); lo->wv = reg_tensor(m, nm, HKV * dh, D, (int)l, 1, 0);
        } else if (kind == AMIX_MPK) {
            snprintf(nm, sizeof(nm), "L%zu.wq", l); lo->wq = reg_tensor(m, nm, H * dh, D, (int)l, 1, 0);
            snprintf(nm, sizeof(nm), "L%zu.wk", l); lo->wk = reg_tensor(m, nm, H * dh, D, (int)l, 1, 0);
            snprintf(nm, sizeof(nm), "L%zu.wv", l); lo->wv = reg_tensor(m, nm, H * dh, D, (int)l, 1, 0);
            snprintf(nm, sizeof(nm), "L%zu.mpk_wr", l); lo->mpk_wr = reg_tensor(m, nm, H, D, (int)l, 1, 0);
            snprintf(nm, sizeof(nm), "L%zu.mpk_trans", l); lo->mpk_trans = reg_tensor(m, nm, H, S * S, (int)l, 0, 1);
            snprintf(nm, sizeof(nm), "L%zu.mpk_u", l); lo->mpk_u = reg_tensor(m, nm, H, S * dh, (int)l, 0, 0);
            snprintf(nm, sizeof(nm), "L%zu.mpk_qn", l); lo->mpk_qn = reg_tensor(m, nm, 1u, H, (int)l, 0, 1);
            snprintf(nm, sizeof(nm), "L%zu.mpk_p0", l); lo->mpk_p0 = reg_tensor(m, nm, 1u, H, (int)l, 0, 1);
            snprintf(nm, sizeof(nm), "L%zu.mpk_br", l); lo->mpk_br = reg_tensor(m, nm, 1u, H, (int)l, 0, 1);
            snprintf(nm, sizeof(nm), "L%zu.o_norm", l); lo->o_norm = reg_tensor(m, nm, 1u, dh, (int)l, 0, 1);
        } else if (kind == AMIX_WEDGE || kind == AMIX_WEDGE_ONORM || kind == AMIX_WEDGE_GNORM) {
            snprintf(nm, sizeof(nm), "L%zu.wedge_z", l); lo->wedge_z = reg_tensor(m, nm, R, D, (int)l, 1, 0);
            snprintf(nm, sizeof(nm), "L%zu.wedge_p", l); lo->wedge_p = reg_tensor(m, nm, D, P, (int)l, 1, 0);
            snprintf(nm, sizeof(nm), "L%zu.wedge_c", l); lo->wedge_c = reg_tensor(m, nm, D, R, (int)l, 1, 0);
            snprintf(nm, sizeof(nm), "L%zu.wedge_a", l); lo->wedge_a = reg_tensor(m, nm, D, D, (int)l, 1, 0);
            snprintf(nm, sizeof(nm), "L%zu.wedge_b", l); lo->wedge_b = reg_tensor(m, nm, D, D, (int)l, 1, 0);
            if (kind == AMIX_WEDGE_ONORM || kind == AMIX_WEDGE_GNORM) {
                snprintf(nm, sizeof(nm), "L%zu.o_norm", l); lo->o_norm = reg_tensor(m, nm, 1u, D, (int)l, 0, 1);
            }
        }
        snprintf(nm, sizeof(nm), "L%zu.wo", l);    lo->wo    = reg_tensor(m, nm, D, D, (int)l, 1, 0);
        snprintf(nm, sizeof(nm), "L%zu.norm2", l); lo->norm2 = reg_tensor(m, nm, 1u, D, (int)l, 0, 1);
        snprintf(nm, sizeof(nm), "L%zu.wgate", l); lo->wgate = reg_tensor(m, nm, FF, D, (int)l, 1, 0);
        snprintf(nm, sizeof(nm), "L%zu.wup", l);   lo->wup   = reg_tensor(m, nm, FF, D, (int)l, 1, 0);
        snprintf(nm, sizeof(nm), "L%zu.wdown", l); lo->wdown = reg_tensor(m, nm, D, FF, (int)l, 1, 0);
    }
    m->off_final_norm = reg_tensor(m, "final_norm", 1u, D, -1, 0, 1);
    m->off_lm_head = m->spec.tied ? m->off_embed : reg_tensor(m, "lm_head", V, D, -1, 0, 0);

    /* 2. Allocate weights, grads, and optimizer states */
    m->weights = (float *)calloc(m->n_params, sizeof(float));
    m->grads = (float *)calloc(m->n_params, sizeof(float));
    if (m->spec.use_f16c_adamw) {
        size_t total_blks = 0u;
        for (size_t ti = 0u; ti < m->n_tensors; ++ti) {
            total_blks += bcir_asm_f16c_blocks(m->tensors[ti].rows * m->tensors[ti].cols);
        }
        m->f16_nblocks = total_blks;
        m->m1_f16 = (uint16_t *)calloc(m->n_params, sizeof(uint16_t));
        m->m1_sc = (float *)calloc(m->f16_nblocks, sizeof(float));
        m->m2_f16 = (uint16_t *)calloc(m->n_params, sizeof(uint16_t));
        m->m2_sc = (float *)calloc(m->f16_nblocks, sizeof(float));
    } else {
        m->m1_f32 = (float *)calloc(m->n_params, sizeof(float));
        m->m2_f32 = (float *)calloc(m->n_params, sizeof(float));
    }
    m->b1_pow = 1.0;
    m->b2_pow = 1.0;

    /* 3. Deterministic mup_v1 weight init */
    amix_rng rng = { m->spec.seed ^ 0xA5A55A5AF00DBABEULL, 0, 0.0 };
    double base_std = 0.02;
    double res_scale = 1.0 / sqrt(2.0 * (double)L);
    size_t i, ti;
    for (ti = 0u; ti < m->n_tensors; ++ti) {
        const amix_tensor_info *t = &m->tensors[ti];
        float *w = m->weights + t->offset;
        size_t n = t->rows * t->cols;
        if (strstr(t->name, "norm") != NULL) {
            for (i = 0u; i < n; ++i) w[i] = 1.0f;
        } else if (strstr(t->name, ".mpk_trans") != NULL) {
            for (i = 0u; i < n; ++i) w[i] = 0.0f;
            for (size_t h = 0u; h < H; ++h) {
                for (size_t s = 0u; s < S; ++s) w[h * S * S + s * S + s] = 1.5f;
            }
        } else if (strstr(t->name, ".mpk_qn") != NULL) {
            for (i = 0u; i < n; ++i) w[i] = -4.0f;
        } else if (strstr(t->name, ".mpk_p0") != NULL) {
            for (i = 0u; i < n; ++i) w[i] = -0.5f;
        } else if (strstr(t->name, ".mpk_br") != NULL) {
            for (i = 0u; i < n; ++i) w[i] = -1.0f;
        } else if (strcmp(t->name, "feat_proj") == 0) {
            for (i = 0u; i < n; ++i) w[i] = rng_normal(&rng, 0.01);
        } else if (strstr(t->name, ".wo") != NULL || strstr(t->name, ".wdown") != NULL) {
            double sd = base_std * res_scale;
            for (i = 0u; i < n; ++i) w[i] = rng_normal(&rng, sd);
        } else {
            double sd = (t->is_layer_mat && t->cols > 0u)
                ? (1.0 / sqrt((double)t->cols)) * 0.35
                : base_std;
            if (sd > base_std) sd = base_std;
            for (i = 0u; i < n; ++i) w[i] = rng_normal(&rng, sd);
        }
    }

    /* 4. Optional vocab features */
    if (F > 0u) {
        m->vocab_feats = (float *)xcalloc(V * F, sizeof(float), &m->workspace_bytes);
        m->feat_emb = (float *)xcalloc(V * D, sizeof(float), &m->workspace_bytes);
        m->d_feat_emb = (float *)xcalloc(V * D, sizeof(float), &m->workspace_bytes);
    }

    /* 5. RoPE tables (exact FP64 -> FP32 matching torch_mixer.py) */
    size_t maxT = m->spec.time;
    size_t half = dh / 2u;
    m->rope_cos = (float *)xcalloc(maxT * half, sizeof(float), &m->workspace_bytes);
    m->rope_sin = (float *)xcalloc(maxT * half, sizeof(float), &m->workspace_bytes);
    for (size_t t = 0u; t < maxT; ++t) {
        for (size_t k = 0u; k < half; ++k) {
            double freq = pow(m->spec.rope_base, -2.0 * (double)k / (double)dh);
            double ang = (double)t * freq;
            m->rope_cos[t * half + k] = (float)cos(ang);
            m->rope_sin[t * half + k] = (float)sin(ang);
        }
    }

    /* 6. Activation cache & backward scratch */
    size_t BT = (size_t)m->spec.batch * (size_t)m->spec.time;
    m->acts = (amix_layer_acts *)calloc(L, sizeof(amix_layer_acts));
    int has_mpk = 0, has_wedge = 0, has_wedge_onorm = 0;
    for (l = 0u; l < L; ++l) {
        amix_layer_acts *a = &m->acts[l];
        a->x_in = (float *)xcalloc(BT * D, sizeof(float), &m->workspace_bytes);
        a->n1 = (float *)xcalloc(BT * D, sizeof(float), &m->workspace_bytes);
        a->ctx = (float *)xcalloc(BT * D, sizeof(float), &m->workspace_bytes);
        a->x_mid = (float *)xcalloc(BT * D, sizeof(float), &m->workspace_bytes);
        a->n2 = (float *)xcalloc(BT * D, sizeof(float), &m->workspace_bytes);
        a->gate = (float *)xcalloc(BT * FF, sizeof(float), &m->workspace_bytes);
        a->up = (float *)xcalloc(BT * FF, sizeof(float), &m->workspace_bytes);
        a->h = (float *)xcalloc(BT * FF, sizeof(float), &m->workspace_bytes);
        uint32_t kind = m->spec.layer_mixer[l];
        if (kind == AMIX_GQA) {
            a->q = (float *)xcalloc(BT * H * dh, sizeof(float), &m->workspace_bytes);
            a->k = (float *)xcalloc(BT * HKV * dh, sizeof(float), &m->workspace_bytes);
            a->v = (float *)xcalloc(BT * HKV * dh, sizeof(float), &m->workspace_bytes);
            a->lse = (float *)xcalloc((size_t)m->spec.batch * H * maxT, sizeof(float), &m->workspace_bytes);
        } else if (kind == AMIX_MPK) {
            has_mpk = 1;
            a->q = (float *)xcalloc(BT * H * dh, sizeof(float), &m->workspace_bytes);
            a->k = (float *)xcalloc(BT * H * dh, sizeof(float), &m->workspace_bytes);
            a->v = (float *)xcalloc(BT * H * dh, sizeof(float), &m->workspace_bytes);
            a->rpre = (float *)xcalloc(BT * H, sizeof(float), &m->workspace_bytes);
            a->y_raw = (float *)xcalloc(BT * H * dh, sizeof(float), &m->workspace_bytes);
        } else if (kind == AMIX_WEDGE || kind == AMIX_WEDGE_ONORM || kind == AMIX_WEDGE_GNORM) {
            has_wedge = 1;
            a->wz = (float *)xcalloc(BT * R, sizeof(float), &m->workspace_bytes);
            a->wv = (float *)xcalloc(BT * R, sizeof(float), &m->workspace_bytes);
            a->wp = (float *)xcalloc(BT * P, sizeof(float), &m->workspace_bytes);
            a->wc = (float *)xcalloc(BT * R, sizeof(float), &m->workspace_bytes);
            a->wg = (float *)xcalloc(BT * D, sizeof(float), &m->workspace_bytes);
            a->wa_sig = (float *)xcalloc(BT * D, sizeof(float), &m->workspace_bytes);
            if (kind == AMIX_WEDGE_ONORM || kind == AMIX_WEDGE_GNORM) {
                has_wedge_onorm = 1;
                a->y_raw = (float *)xcalloc(BT * D, sizeof(float), &m->workspace_bytes);
            }
        }
    }
    m->x_pre_final = (float *)xcalloc(BT * D, sizeof(float), &m->workspace_bytes);
    m->x_final = (float *)xcalloc(BT * D, sizeof(float), &m->workspace_bytes);
    m->logits = (float *)xcalloc(BT * V, sizeof(float), &m->workspace_bytes);
    m->d_logits = (float *)xcalloc(BT * V, sizeof(float), &m->workspace_bytes);
    m->ce_row_ws = (double *)xcalloc(BT, sizeof(double), &m->workspace_bytes);
    m->dx = (float *)xcalloc(BT * D, sizeof(float), &m->workspace_bytes);
    m->dn1 = (float *)xcalloc(BT * D, sizeof(float), &m->workspace_bytes);
    m->dn2 = (float *)xcalloc(BT * D, sizeof(float), &m->workspace_bytes);
    m->dctx = (float *)xcalloc(BT * D, sizeof(float), &m->workspace_bytes);
    m->dh_buf = (float *)xcalloc(BT * FF, sizeof(float), &m->workspace_bytes);
    m->dgate_buf = (float *)xcalloc(BT * FF, sizeof(float), &m->workspace_bytes);
    m->dup_buf = (float *)xcalloc(BT * FF, sizeof(float), &m->workspace_bytes);
    m->dq_buf = (float *)xcalloc(BT * D, sizeof(float), &m->workspace_bytes);
    m->dk_buf = (float *)xcalloc(BT * D, sizeof(float), &m->workspace_bytes);
    m->dv_buf = (float *)xcalloc(BT * D, sizeof(float), &m->workspace_bytes);
    m->rms_inv_ws = (float *)xcalloc(BT * H, sizeof(float), &m->workspace_bytes);
    if (has_mpk || has_wedge_onorm) {
        m->dyraw_buf = (float *)xcalloc(BT * D, sizeof(float), &m->workspace_bytes);
    }
    if (has_mpk) {
        m->drpre_buf = (float *)xcalloc(BT * H, sizeof(float), &m->workspace_bytes);
        m->mpk_ws_doubles = bcir_asm_avx2_mpk_scan_ws_doubles(m->spec.batch, maxT, H, S, dh);
        m->mpk_ws = (double *)xcalloc(m->mpk_ws_doubles, sizeof(double), &m->workspace_bytes);
    }
    if (has_wedge) {
        m->dg_buf = (float *)xcalloc(BT * D, sizeof(float), &m->workspace_bytes);
        m->dapre_buf = (float *)xcalloc(BT * D, sizeof(float), &m->workspace_bytes);
        m->dp_buf = (float *)xcalloc(BT * P, sizeof(float), &m->workspace_bytes);
        m->dc_buf = (float *)xcalloc(BT * R, sizeof(float), &m->workspace_bytes);
        m->dz_buf = (float *)xcalloc(BT * R, sizeof(float), &m->workspace_bytes);
    }
    return m;
}

void amix_destroy(amix_model *m) {
    if (m == NULL) return;
    if (m->pool != NULL) bcir_tensor_pool_stop(m->pool);
    free(m->pool_mem);
    free(m->weights); free(m->grads);
    free(m->m1_f32); free(m->m2_f32);
    free(m->m1_f16); free(m->m1_sc); free(m->m2_f16); free(m->m2_sc);
    free(m->vocab_feats); free(m->feat_emb); free(m->d_feat_emb);
    free(m->rope_cos); free(m->rope_sin);
    if (m->acts != NULL) {
        for (size_t l = 0u; l < m->spec.layers; ++l) {
            amix_layer_acts *a = &m->acts[l];
            free(a->x_in); free(a->n1); free(a->ctx); free(a->x_mid); free(a->n2);
            free(a->gate); free(a->up); free(a->h);
            free(a->q); free(a->k); free(a->v); free(a->lse);
            free(a->rpre); free(a->y_raw);
            free(a->wz); free(a->wv); free(a->wp); free(a->wc); free(a->wg); free(a->wa_sig);
        }
        free(m->acts);
    }
    free(m->x_pre_final); free(m->x_final); free(m->logits); free(m->d_logits);
    free(m->ce_row_ws); free(m->dx); free(m->dn1); free(m->dn2); free(m->dctx);
    free(m->dh_buf); free(m->dgate_buf); free(m->dup_buf);
    free(m->dq_buf); free(m->dk_buf); free(m->dv_buf);
    free(m->drpre_buf); free(m->dyraw_buf);
    free(m->dg_buf); free(m->dapre_buf); free(m->dp_buf); free(m->dc_buf); free(m->dz_buf);
    free(m->rms_inv_ws); free(m->mpk_ws);
    free(m);
}

int amix_set_vocab_feats(amix_model *m, const float *feats_vf) {
    if (m == NULL || m->spec.feat_dim == 0u || feats_vf == NULL) return -1;
    memcpy(m->vocab_feats, feats_vf, (size_t)m->spec.vocab * m->spec.feat_dim * sizeof(float));
    m->has_vocab_feats = 1;
    return 0;
}

int amix_set_feat_gate(amix_model *m, double gate) {
    if (m == NULL) return -1;
    m->spec.feat_gate = gate;
    return 0;
}

size_t amix_param_count(const amix_model *m) { return m ? m->n_params : 0u; }
size_t amix_tensor_count(const amix_model *m) { return m ? m->n_tensors : 0u; }
int amix_tensor_info_at(const amix_model *m, size_t idx, amix_tensor_info *out) {
    if (!m || !out || idx >= m->n_tensors) return -1;
    *out = m->tensors[idx];
    return 0;
}
float *amix_weights_ptr(amix_model *m) { return m ? m->weights : NULL; }
float *amix_grads_ptr(amix_model *m) { return m ? m->grads : NULL; }
size_t amix_opt_state_bytes(const amix_model *m) {
    if (!m) return 0u;
    if (m->spec.use_f16c_adamw) {
        return 2u * (m->n_params * sizeof(uint16_t) + m->f16_nblocks * sizeof(float));
    }
    return 2u * m->n_params * sizeof(float);
}
size_t amix_workspace_bytes(const amix_model *m) { return m ? m->workspace_bytes : 0u; }

void amix_reset_opt(amix_model *m) {
    if (!m) return;
    if (m->spec.use_f16c_adamw) {
        memset(m->m1_f16, 0, m->n_params * sizeof(uint16_t));
        memset(m->m1_sc, 0, m->f16_nblocks * sizeof(float));
        memset(m->m2_f16, 0, m->n_params * sizeof(uint16_t));
        memset(m->m2_sc, 0, m->f16_nblocks * sizeof(float));
    } else {
        memset(m->m1_f32, 0, m->n_params * sizeof(float));
        memset(m->m2_f32, 0, m->n_params * sizeof(float));
    }
    m->opt_step_n = 0u;
    m->b1_pow = 1.0;
    m->b2_pow = 1.0;
}

/* ---- Forward Pass (shared by eval & training) ---- */
static int amix_forward_internal(amix_model *m, const uint32_t *tokens, uint32_t B, uint32_t T,
                                 float *logits_dst) {
    if (!m || !tokens || B == 0u || T == 0u || B > m->spec.batch || T > m->spec.time) return -1;
    size_t V = m->spec.vocab, D = m->spec.width, H = m->spec.heads, HKV = m->spec.kvheads;
    size_t dh = D / H, L = m->spec.layers, FF = m->spec.ff;
    size_t S = m->spec.mpk_states, R = m->spec.wedge_rank, P = (R * (R - 1u)) / 2u;
    size_t BT = (size_t)B * (size_t)T;
    float eps = (float)m->spec.rms_eps;
    float scale = 1.0f / sqrtf((float)dh);
    const float *W = m->weights;

    /* 1. Token embedding + optional UC-8b FeatureEmbedding */
    const float *emb = W + m->off_embed;
    int use_feat = (m->spec.feat_dim > 0u && m->has_vocab_feats && m->spec.feat_gate != 0.0);
    if (use_feat) {
        amix_mm(m, 0, 0, V, D, m->spec.feat_dim, 1.0f, m->vocab_feats, W + m->off_feat_proj, 0.0f, m->feat_emb);
    }
    float fg = (float)m->spec.feat_gate;
    float *cur_x = m->acts[0].x_in;
    for (size_t i = 0u; i < BT; ++i) {
        uint32_t tk = tokens[i];
        if ((size_t)tk >= V) return -2;
        const float *er = emb + (size_t)tk * D;
        float *xr = cur_x + i * D;
        if (use_feat) {
            const float *fr = m->feat_emb + (size_t)tk * D;
            for (size_t c = 0u; c < D; ++c) xr[c] = er[c] + fg * fr[c];
        } else {
            memcpy(xr, er, D * sizeof(float));
        }
    }

    /* 2. Transformer / Advanced Mixer Layers */
    for (size_t l = 0u; l < L; ++l) {
        const amix_layer_offs *lo = &m->loff[l];
        amix_layer_acts *a = &m->acts[l];
        float *x_next = (l + 1u < L) ? m->acts[l + 1u].x_in : m->x_pre_final;

        bcir_asm_avx2_rmsnorm_fwd_pool(m->pool, BT, D, eps, a->x_in, W + lo->norm1, a->n1);

        if (lo->kind == AMIX_GQA) {
            amix_mm(m, 0, 1, BT, H * dh, D, 1.0f, a->n1, W + lo->wq, 0.0f, a->q);
            amix_mm(m, 0, 1, BT, HKV * dh, D, 1.0f, a->n1, W + lo->wk, 0.0f, a->k);
            amix_mm(m, 0, 1, BT, HKV * dh, D, 1.0f, a->n1, W + lo->wv, 0.0f, a->v);
            amix_rope_inplace(m, a->q, B, T, H, dh, 0);
            amix_rope_inplace(m, a->k, B, T, HKV, dh, 0);
            bcir_asm_avx2_flash_gqa_fwd_pool(m->pool, B, T, H, HKV, dh, scale,
                                             a->q, a->k, a->v, a->ctx, a->lse);
        } else if (lo->kind == AMIX_MPK) {
            amix_mm(m, 0, 1, BT, H * dh, D, 1.0f, a->n1, W + lo->wq, 0.0f, a->q);
            amix_mm(m, 0, 1, BT, H * dh, D, 1.0f, a->n1, W + lo->wk, 0.0f, a->k);
            amix_mm(m, 0, 1, BT, H * dh, D, 1.0f, a->n1, W + lo->wv, 0.0f, a->v);
            amix_mm(m, 0, 1, BT, H, D, 1.0f, a->n1, W + lo->mpk_wr, 0.0f, a->rpre);
            bcir_asm_avx2_mpk_scan_fwd_pool(m->pool, B, T, H, S, dh,
                                            a->q, a->k, a->v, a->rpre,
                                            W + lo->mpk_trans, W + lo->mpk_u,
                                            W + lo->mpk_qn, W + lo->mpk_p0, W + lo->mpk_br,
                                            a->y_raw, m->mpk_ws);
            bcir_asm_avx2_rmsnorm_fwd_pool(m->pool, BT * H, dh, eps, a->y_raw, W + lo->o_norm, a->ctx);
        } else if (lo->kind == AMIX_WEDGE || lo->kind == AMIX_WEDGE_ONORM || lo->kind == AMIX_WEDGE_GNORM) {
            amix_mm(m, 0, 1, BT, R, D, 1.0f, a->n1, W + lo->wedge_z, 0.0f, a->wz);
            bcir_asm_avx2_wedge_fwd_pool(m->pool, B, T, R, a->wz, a->wv, a->wp, a->wc);
            amix_mm(m, 0, 1, BT, D, P, 1.0f, a->wp, W + lo->wedge_p, 0.0f, a->wg);
            amix_mm(m, 0, 1, BT, D, R, 1.0f, a->wc, W + lo->wedge_c, 1.0f, a->wg);
            const float *g_in = a->wg;
            if (lo->kind == AMIX_WEDGE_GNORM) {
                bcir_asm_avx2_rmsnorm_fwd_pool(m->pool, BT, D, eps, a->wg, W + lo->o_norm, a->y_raw);
                g_in = a->y_raw;
            }
            amix_mm(m, 0, 1, BT, D, D, 1.0f, a->n1, W + lo->wedge_a, 0.0f, m->dapre_buf);
            amix_mm(m, 0, 1, BT, D, D, 1.0f, g_in, W + lo->wedge_b, 1.0f, m->dapre_buf);
            if (lo->kind == AMIX_WEDGE_ONORM) {
                wedge_gate_fwd(BT * D, a->n1, g_in, m->dapre_buf, a->wa_sig, a->y_raw);
                bcir_asm_avx2_rmsnorm_fwd_pool(m->pool, BT, D, eps, a->y_raw, W + lo->o_norm, a->ctx);
            } else {
                wedge_gate_fwd(BT * D, a->n1, g_in, m->dapre_buf, a->wa_sig, a->ctx);
            }
        }

        memcpy(a->x_mid, a->x_in, BT * D * sizeof(float));
        amix_mm(m, 0, 1, BT, D, D, 1.0f, a->ctx, W + lo->wo, 1.0f, a->x_mid);

        bcir_asm_avx2_rmsnorm_fwd_pool(m->pool, BT, D, eps, a->x_mid, W + lo->norm2, a->n2);
        bcir_asm_avx2_fused_swiglu_proj_fwd_pool(m->pool, BT, D, FF, a->n2,
                                                 W + lo->wgate, W + lo->wup,
                                                 a->gate, a->up, a->h);
        memcpy(x_next, a->x_mid, BT * D * sizeof(float));
        amix_mm(m, 0, 1, BT, D, FF, 1.0f, a->h, W + lo->wdown, 1.0f, x_next);
    }

    bcir_asm_avx2_rmsnorm_fwd_pool(m->pool, BT, D, eps, m->x_pre_final, W + m->off_final_norm, m->x_final);
    amix_mm(m, 0, 1, BT, V, D, 1.0f, m->x_final, W + m->off_lm_head, 0.0f, logits_dst);
    return 0;
}

int amix_forward(amix_model *m, const uint32_t *tokens, uint32_t B, uint32_t T, float *logits_out) {
    if (!logits_out) return -1;
    return amix_forward_internal(m, tokens, B, T, logits_out);
}

int amix_loss_backward(amix_model *m, const uint32_t *tokens, const uint32_t *targets,
                       uint32_t B, uint32_t T, double *loss_out) {
    if (!m || !tokens || !targets || B == 0u || T == 0u || B > m->spec.batch || T > m->spec.time) return -1;
    int rc = amix_forward_internal(m, tokens, B, T, m->logits);
    if (rc != 0) return rc;

    size_t V = m->spec.vocab, D = m->spec.width, H = m->spec.heads, HKV = m->spec.kvheads;
    size_t dh = D / H, L = m->spec.layers, FF = m->spec.ff;
    size_t S = m->spec.mpk_states, R = m->spec.wedge_rank, P = (R * (R - 1u)) / 2u;
    size_t BT = (size_t)B * (size_t)T;
    float eps = (float)m->spec.rms_eps;
    float scale = 1.0f / sqrtf((float)dh);
    const float *W = m->weights;
    float *G = m->grads;

    memset(G, 0, m->n_params * sizeof(float));

    /* 1. Single-pass AVX2+FMA CE Loss & d_logits (KERN_13) */
    double loss = bcir_asm_avx2_ce_loss_pool(m->pool, BT, V, m->logits, targets,
                                             m->d_logits, m->ce_row_ws);
    if (loss_out != NULL) *loss_out = loss;

    /* 2. LM Head & Final RMSNorm backward */
    amix_mm(m, 1, 0, V, D, BT, 1.0f, m->d_logits, m->x_final, 1.0f, G + m->off_lm_head);
    amix_mm(m, 0, 0, BT, D, V, 1.0f, m->d_logits, W + m->off_lm_head, 0.0f, m->dctx);
    bcir_asm_avx2_rmsnorm_bwd_pool(m->pool, BT, D, eps, m->x_pre_final, W + m->off_final_norm,
                                   m->dctx, m->dx, G + m->off_final_norm, m->rms_inv_ws,
                                   BCIR_TENSOR_RMSB_FIRST);

    /* 3. Layers backward */
    for (size_t ll = L; ll > 0u; --ll) {
        size_t l = ll - 1u;
        const amix_layer_offs *lo = &m->loff[l];
        const amix_layer_acts *a = &m->acts[l];

        /* FFN backward */
        amix_mm(m, 1, 0, D, FF, BT, 1.0f, m->dx, a->h, 1.0f, G + lo->wdown);
        amix_mm(m, 0, 0, BT, FF, D, 1.0f, m->dx, W + lo->wdown, 0.0f, m->dh_buf);
        bcir_asm_avx2_swiglu_bwd_pool(m->pool, BT * FF, a->gate, a->up, m->dh_buf,
                                      m->dgate_buf, m->dup_buf);
        amix_mm(m, 1, 0, FF, D, BT, 1.0f, m->dgate_buf, a->n2, 1.0f, G + lo->wgate);
        amix_mm(m, 1, 0, FF, D, BT, 1.0f, m->dup_buf, a->n2, 1.0f, G + lo->wup);
        amix_mm(m, 0, 0, BT, D, FF, 1.0f, m->dgate_buf, W + lo->wgate, 0.0f, m->dn2);
        amix_mm(m, 0, 0, BT, D, FF, 1.0f, m->dup_buf, W + lo->wup, 1.0f, m->dn2);
        bcir_asm_avx2_rmsnorm_bwd_pool(m->pool, BT, D, eps, a->x_mid, W + lo->norm2,
                                       m->dn2, m->dx, G + lo->norm2, m->rms_inv_ws,
                                       BCIR_TENSOR_RMSB_FIRST | BCIR_TENSOR_RMSB_ADD);

        /* Mixer output projection backward */
        amix_mm(m, 1, 0, D, D, BT, 1.0f, m->dx, a->ctx, 1.0f, G + lo->wo);
        amix_mm(m, 0, 0, BT, D, D, 1.0f, m->dx, W + lo->wo, 0.0f, m->dctx);

        /* Mixer core backward -> m->dn1 */
        if (lo->kind == AMIX_GQA) {
            bcir_asm_avx2_flash_gqa_bwd_pool(m->pool, B, T, H, HKV, dh, scale,
                                             a->q, a->k, a->v, a->ctx, a->lse, m->dctx,
                                             m->dq_buf, m->dk_buf, m->dv_buf);
            amix_rope_inplace(m, m->dq_buf, B, T, H, dh, 1);
            amix_rope_inplace(m, m->dk_buf, B, T, HKV, dh, 1);
            amix_mm(m, 1, 0, H * dh, D, BT, 1.0f, m->dq_buf, a->n1, 1.0f, G + lo->wq);
            amix_mm(m, 1, 0, HKV * dh, D, BT, 1.0f, m->dk_buf, a->n1, 1.0f, G + lo->wk);
            amix_mm(m, 1, 0, HKV * dh, D, BT, 1.0f, m->dv_buf, a->n1, 1.0f, G + lo->wv);
            amix_mm(m, 0, 0, BT, D, H * dh, 1.0f, m->dq_buf, W + lo->wq, 0.0f, m->dn1);
            amix_mm(m, 0, 0, BT, D, HKV * dh, 1.0f, m->dk_buf, W + lo->wk, 1.0f, m->dn1);
            amix_mm(m, 0, 0, BT, D, HKV * dh, 1.0f, m->dv_buf, W + lo->wv, 1.0f, m->dn1);
        } else if (lo->kind == AMIX_MPK) {
            bcir_asm_avx2_rmsnorm_bwd_pool(m->pool, BT * H, dh, eps, a->y_raw, W + lo->o_norm,
                                           m->dctx, m->dyraw_buf, G + lo->o_norm, m->rms_inv_ws,
                                           BCIR_TENSOR_RMSB_FIRST);
            bcir_asm_avx2_mpk_scan_bwd_pool(m->pool, B, T, H, S, dh,
                                            a->q, a->k, a->v, a->rpre,
                                            W + lo->mpk_trans, W + lo->mpk_u,
                                            W + lo->mpk_qn, W + lo->mpk_p0, W + lo->mpk_br,
                                            m->dyraw_buf,
                                            m->dq_buf, m->dk_buf, m->dv_buf, m->drpre_buf,
                                            G + lo->mpk_trans, G + lo->mpk_u,
                                            G + lo->mpk_qn, G + lo->mpk_p0, G + lo->mpk_br,
                                            m->mpk_ws);
            amix_mm(m, 1, 0, H * dh, D, BT, 1.0f, m->dq_buf, a->n1, 1.0f, G + lo->wq);
            amix_mm(m, 1, 0, H * dh, D, BT, 1.0f, m->dk_buf, a->n1, 1.0f, G + lo->wk);
            amix_mm(m, 1, 0, H * dh, D, BT, 1.0f, m->dv_buf, a->n1, 1.0f, G + lo->wv);
            amix_mm(m, 1, 0, H, D, BT, 1.0f, m->drpre_buf, a->n1, 1.0f, G + lo->mpk_wr);
            amix_mm(m, 0, 0, BT, D, H * dh, 1.0f, m->dq_buf, W + lo->wq, 0.0f, m->dn1);
            amix_mm(m, 0, 0, BT, D, H * dh, 1.0f, m->dk_buf, W + lo->wk, 1.0f, m->dn1);
            amix_mm(m, 0, 0, BT, D, H * dh, 1.0f, m->dv_buf, W + lo->wv, 1.0f, m->dn1);
            amix_mm(m, 0, 0, BT, D, H, 1.0f, m->drpre_buf, W + lo->mpk_wr, 1.0f, m->dn1);
        } else if (lo->kind == AMIX_WEDGE || lo->kind == AMIX_WEDGE_ONORM || lo->kind == AMIX_WEDGE_GNORM) {
            if (lo->kind == AMIX_WEDGE_GNORM) {
                wedge_gate_bwd(BT * D, a->n1, a->y_raw, a->wa_sig, m->dctx,
                               m->dn1, m->dyraw_buf, m->dapre_buf);
                amix_mm(m, 1, 0, D, D, BT, 1.0f, m->dapre_buf, a->n1, 1.0f, G + lo->wedge_a);
                amix_mm(m, 1, 0, D, D, BT, 1.0f, m->dapre_buf, a->y_raw, 1.0f, G + lo->wedge_b);
                amix_mm(m, 0, 0, BT, D, D, 1.0f, m->dapre_buf, W + lo->wedge_a, 1.0f, m->dn1);
                amix_mm(m, 0, 0, BT, D, D, 1.0f, m->dapre_buf, W + lo->wedge_b, 1.0f, m->dyraw_buf);
                bcir_asm_avx2_rmsnorm_bwd_pool(m->pool, BT, D, eps, a->wg, W + lo->o_norm,
                                               m->dyraw_buf, m->dg_buf, G + lo->o_norm, m->rms_inv_ws,
                                               BCIR_TENSOR_RMSB_FIRST);
            } else {
                const float *d_gated = m->dctx;
                if (lo->kind == AMIX_WEDGE_ONORM) {
                    bcir_asm_avx2_rmsnorm_bwd_pool(m->pool, BT, D, eps, a->y_raw, W + lo->o_norm,
                                                   m->dctx, m->dyraw_buf, G + lo->o_norm, m->rms_inv_ws,
                                                   BCIR_TENSOR_RMSB_FIRST);
                    d_gated = m->dyraw_buf;
                }
                wedge_gate_bwd(BT * D, a->n1, a->wg, a->wa_sig, d_gated,
                               m->dn1, m->dg_buf, m->dapre_buf);
                amix_mm(m, 1, 0, D, D, BT, 1.0f, m->dapre_buf, a->n1, 1.0f, G + lo->wedge_a);
                amix_mm(m, 1, 0, D, D, BT, 1.0f, m->dapre_buf, a->wg, 1.0f, G + lo->wedge_b);
                amix_mm(m, 0, 0, BT, D, D, 1.0f, m->dapre_buf, W + lo->wedge_a, 1.0f, m->dn1);
                amix_mm(m, 0, 0, BT, D, D, 1.0f, m->dapre_buf, W + lo->wedge_b, 1.0f, m->dg_buf);
            }
            amix_mm(m, 1, 0, D, P, BT, 1.0f, m->dg_buf, a->wp, 1.0f, G + lo->wedge_p);
            amix_mm(m, 1, 0, D, R, BT, 1.0f, m->dg_buf, a->wc, 1.0f, G + lo->wedge_c);
            amix_mm(m, 0, 0, BT, P, D, 1.0f, m->dg_buf, W + lo->wedge_p, 0.0f, m->dp_buf);
            amix_mm(m, 0, 0, BT, R, D, 1.0f, m->dg_buf, W + lo->wedge_c, 0.0f, m->dc_buf);
            bcir_asm_avx2_wedge_bwd_pool(m->pool, B, T, R, a->wz, a->wv, a->wp,
                                         m->dp_buf, m->dc_buf, m->dz_buf);
            amix_mm(m, 1, 0, R, D, BT, 1.0f, m->dz_buf, a->n1, 1.0f, G + lo->wedge_z);
            amix_mm(m, 0, 0, BT, D, R, 1.0f, m->dz_buf, W + lo->wedge_z, 1.0f, m->dn1);
        }

        bcir_asm_avx2_rmsnorm_bwd_pool(m->pool, BT, D, eps, a->x_in, W + lo->norm1,
                                       m->dn1, m->dx, G + lo->norm1, m->rms_inv_ws,
                                       BCIR_TENSOR_RMSB_FIRST | BCIR_TENSOR_RMSB_ADD);
    }

    /* 4. Embedding + optional UC-8b FeatureEmbedding backward */
    float *g_emb = G + m->off_embed;
    int use_feat = (m->spec.feat_dim > 0u && m->has_vocab_feats && m->spec.feat_gate != 0.0);
    if (use_feat) memset(m->d_feat_emb, 0, V * D * sizeof(float));
    float fg = (float)m->spec.feat_gate;
    for (size_t i = 0u; i < BT; ++i) {
        size_t tk = (size_t)tokens[i];
        const float *dxr = m->dx + i * D;
        float *ge = g_emb + tk * D;
        for (size_t c = 0u; c < D; ++c) ge[c] += dxr[c];
        if (use_feat) {
            float *dfe = m->d_feat_emb + tk * D;
            for (size_t c = 0u; c < D; ++c) dfe[c] += fg * dxr[c];
        }
    }
    if (use_feat) {
        amix_mm(m, 1, 0, m->spec.feat_dim, D, V, 1.0f, m->vocab_feats, m->d_feat_emb,
                1.0f, G + m->off_feat_proj);
    }
    return 0;
}

/* ---- Exact mup_v1 FP32/FP64 AdamW + KERN_5 F16C block-64 AdamW ---- */
typedef struct adamw_fp32_job {
    float *w, *m1, *m2;
    const float *g;
    size_t n;
    double lr, b1, b2, inv_bc1, inv_bc2, eps, wd, clip_scale;
} adamw_fp32_job;

static void adamw_fp32_task(void *arg, size_t task) {
    const adamw_fp32_job *j = (const adamw_fp32_job *)arg;
    size_t lo = task * 4096u;
    size_t hi = (lo + 4096u < j->n) ? (lo + 4096u) : j->n;
    double b1 = j->b1, omb1 = 1.0 - b1;
    double b2 = j->b2, omb2 = 1.0 - b2;
    double lr_bc1 = j->lr * j->inv_bc1;
    double inv_bc2 = j->inv_bc2;
    double fac = (j->wd > 0.0) ? (1.0 - j->lr * j->wd) : 1.0;
    double eps = j->eps, cs = j->clip_scale;
    for (size_t i = lo; i < hi; ++i) {
        double gv = (double)j->g[i] * cs;
        double m1v = b1 * (double)j->m1[i] + omb1 * gv;
        double m2v = b2 * (double)j->m2[i] + omb2 * gv * gv;
        j->m1[i] = (float)m1v;
        j->m2[i] = (float)m2v;
        j->w[i] = (float)((double)j->w[i] * fac - lr_bc1 * m1v / (sqrt(m2v * inv_bc2) + eps));
    }
}

int amix_opt_step(amix_model *m, double lr, double beta1, double beta2, double eps,
                  double wd, double clip, double *grad_norm_out) {
    if (!m) return -1;
    double sq = 0.0;
    for (size_t i = 0u; i < m->n_params; ++i) {
        double g = (double)m->grads[i];
        sq += g * g;
    }
    double gnorm = sqrt(sq);
    if (grad_norm_out != NULL) *grad_norm_out = gnorm;
    double cs = (clip > 0.0 && gnorm > clip) ? (clip / gnorm) : 1.0;

    m->b1_pow *= beta1;
    m->b2_pow *= beta2;
    double inv_bc1 = 1.0 / (1.0 - m->b1_pow);
    double inv_bc2 = 1.0 / (1.0 - m->b2_pow);
    double mup_mult = (m->spec.mup_d_base > 0u)
        ? ((double)m->spec.mup_d_base / (double)m->spec.width) : 1.0;
    if (mup_mult > 1.0) mup_mult = 1.0;

    if (m->spec.use_f16c_adamw) {
        size_t blk_cursor = 0u;
        for (size_t ti = 0u; ti < m->n_tensors; ++ti) {
            const amix_tensor_info *t = &m->tensors[ti];
            size_t n = t->rows * t->cols;
            size_t nb = bcir_asm_f16c_blocks(n);
            size_t off = t->offset;
            double t_lr = lr * (t->is_layer_mat ? mup_mult : 1.0);
            double t_wd = t->no_decay ? 0.0 : wd;
            bcir_asm_avx2_f16c_adamw_pool(
                m->pool, n, m->weights + off, m->grads + off,
                m->m1_f16 + off, m->m1_sc + blk_cursor,
                m->m2_f16 + off, m->m2_sc + blk_cursor,
                (float)t_lr, (float)beta1, (float)beta2,
                (float)inv_bc1, (float)inv_bc2, (float)eps,
                (float)t_wd, (float)cs);
            blk_cursor += nb;
        }
    } else {
        for (size_t ti = 0u; ti < m->n_tensors; ++ti) {
            const amix_tensor_info *t = &m->tensors[ti];
            size_t n = t->rows * t->cols;
            size_t off = t->offset;
            double t_lr = lr * (t->is_layer_mat ? mup_mult : 1.0);
            double t_wd = t->no_decay ? 0.0 : wd;
            adamw_fp32_job job;
            job.w = m->weights + off;
            job.g = m->grads + off;
            job.m1 = m->m1_f32 + off;
            job.m2 = m->m2_f32 + off;
            job.n = n;
            job.lr = t_lr; job.b1 = beta1; job.b2 = beta2;
            job.inv_bc1 = inv_bc1; job.inv_bc2 = inv_bc2;
            job.eps = eps; job.wd = t_wd; job.clip_scale = cs;
            size_t tasks = (n + 4095u) / 4096u;
            if (m->pool != NULL && tasks > 1u) {
                bcir_tensor_pool_run(m->pool, adamw_fp32_task, &job, tasks);
            } else {
                for (size_t k = 0u; k < tasks; ++k) adamw_fp32_task(&job, k);
            }
        }
    }

    m->opt_step_n++;
    return 0;
}

int amix_train_steps(amix_model *m, const uint32_t *tokens_seq, const uint32_t *targets_seq,
                     const double *lrs, size_t n_steps, double beta1, double beta2,
                     double eps, double wd, double clip,
                     double *losses_out, double *step_ms_out, double *gnorms_out) {
    if (!m || !tokens_seq || !targets_seq || !lrs) return -1;
    size_t BT = (size_t)m->spec.batch * (size_t)m->spec.time;
    for (size_t s = 0u; s < n_steps; ++s) {
        double t0 = now_ms();
        double loss = 0.0, gnorm = 0.0;
        int rc = amix_loss_backward(m, tokens_seq + s * BT, targets_seq + s * BT,
                                    m->spec.batch, m->spec.time, &loss);
        if (rc != 0) return rc;
        rc = amix_opt_step(m, lrs[s], beta1, beta2, eps, wd, clip, &gnorm);
        if (rc != 0) return rc;
        double dt = now_ms() - t0;
        if (losses_out) losses_out[s] = loss;
        if (step_ms_out) step_ms_out[s] = dt;
        if (gnorms_out) gnorms_out[s] = gnorm;
    }
    return 0;
}

int amix_eval_dataset(amix_model *m, const uint32_t *tokens_seq, const uint32_t *targets_seq,
                      size_t n_batches, uint32_t B, uint32_t T,
                      const uint8_t *tok_byte_lens_or_null,
                      double *mean_ce_out, double *acc_out, double *bpb_out) {
    if (!m || !tokens_seq || !targets_seq || n_batches == 0u) return -1;
    size_t BT = (size_t)B * (size_t)T;
    size_t V = m->spec.vocab;
    double tot_nll = 0.0;
    uint64_t tot_tok = 0u, tot_cor = 0u, tot_bytes = 0u;
    for (size_t bi = 0u; bi < n_batches; ++bi) {
        const uint32_t *tk = tokens_seq + bi * BT;
        const uint32_t *tg = targets_seq + bi * BT;
        int rc = amix_forward_internal(m, tk, B, T, m->logits);
        if (rc != 0) return rc;
        double batch_ce = bcir_asm_avx2_ce_loss_pool(m->pool, BT, V, m->logits, tg,
                                                     NULL, m->ce_row_ws);
        uint64_t batch_valid = 0u;
        for (size_t i = 0u; i < BT; ++i) {
            uint32_t t = tg[i];
            if ((size_t)t >= V) continue;
            batch_valid++;
            if (tok_byte_lens_or_null) tot_bytes += (uint64_t)tok_byte_lens_or_null[t];
            const float *row = m->logits + i * V;
            uint32_t best = 0u;
            float best_v = row[0];
            for (size_t j = 1u; j < V; ++j) {
                if (row[j] > best_v) { best_v = row[j]; best = (uint32_t)j; }
            }
            if (best == t) tot_cor++;
        }
        tot_nll += batch_ce * (double)batch_valid;
        tot_tok += batch_valid;
    }
    double mean_ce = tot_tok ? (tot_nll / (double)tot_tok) : 0.0;
    if (mean_ce_out) *mean_ce_out = mean_ce;
    if (acc_out) *acc_out = tot_tok ? ((double)tot_cor / (double)tot_tok) : 0.0;
    if (bpb_out) {
        *bpb_out = (tot_bytes > 0u) ? (tot_nll / (log(2.0) * (double)tot_bytes)) : (mean_ce / log(2.0));
    }
    return 0;
}

/* ============================================================================
 * Cached B=1 Autoregressive Decode (KERN_6 / KERN_7 GEMV + KERN_8 HM F16C GQA
 * + exact FP64 MPK slot memory + exact O(R) Global Wedge prefix sum)
 * ============================================================================ */
typedef struct amix_dec_layer {
    uint32_t kind;
    /* Packed FP16 weight copies (when use_f16c=1) */
    uint16_t *wq16, *wk16, *wv16, *wo16, *wgate16, *wup16, *wdown16;
    uint16_t *mpk_wr16, *wz16, *wp16, *wc16, *wa16, *wb16;
    /* GQA Head-Major KV cache: [HKV][max_ctx][dh] */
    uint16_t *k_f16, *v_f16;
    float *k_f32, *v_f32;
    /* MPK recurrent state & precomputed A/U/Q/P0 */
    double *mpk_A;     /* [H, S, S] */
    double *mpk_U;     /* [H, S, dh] */
    double *mpk_Q;     /* [H] */
    double *mpk_P0;    /* [H] */
    double *mpk_alpha; /* [H, S] */
    double *mpk_M;     /* [H, S, dh] */
    double *mpk_P;     /* [H, S] */
    /* WEDGE recurrent state */
    double *wedge_psum; /* [R] */
} amix_dec_layer;

struct amix_decode_state {
    amix_model *m;
    uint32_t max_ctx;
    uint32_t pos;
    int use_f16c;
    size_t kv_state_bytes;

    uint16_t *lm_head16;
    float *rope_cos;  /* [max_ctx, dh/2] */
    float *rope_sin;  /* [max_ctx, dh/2] */
    float *feat_emb;  /* [V, D] precomputed if feat_dim > 0 */

    amix_dec_layer *layers;
    /* Scratch 1-token buffers */
    float *x, *n1, *q, *k, *v, *ctx, *n2, *gate, *up, *h, *x_tmp;
    float *rpre, *wz, *wv, *wp, *wc, *wg, *wa;
};

static uint16_t *pack_w16(const float *src, size_t n) {
    uint16_t *dst = (uint16_t *)malloc(n * sizeof(uint16_t));
    if (dst) bcir_asm_avx2_f16c_pack_fp16(n, src, dst);
    return dst;
}

static void rms_1row(size_t n, float eps, const float *x, const float *g, float *y) {
    double ss = 0.0;
    for (size_t i = 0u; i < n; ++i) ss += (double)x[i] * (double)x[i];
    double inv = 1.0 / sqrt(ss / (double)n + (double)eps);
    for (size_t i = 0u; i < n; ++i) y[i] = (float)((double)x[i] * inv * (double)g[i]);
}

static inline void dec_gemv(amix_decode_state *ds, size_t out_r, size_t in_c,
                            const float *w32, const uint16_t *w16, const float *x, float *y) {
    if (ds->use_f16c) {
        bcir_asm_avx2_f16c_gemv_pool(ds->m->pool, out_r, in_c, w16, x, y);
    } else {
        bcir_asm_avx2_fp32_gemv_pool(ds->m->pool, out_r, in_c, w32, x, y);
    }
}

amix_decode_state *amix_decode_create(amix_model *m, uint32_t max_ctx, int use_f16c) {
    if (!m || max_ctx == 0u || !amix_validate_dims(&m->spec)) return NULL;
    amix_decode_state *ds = (amix_decode_state *)calloc(1u, sizeof(amix_decode_state));
    if (!ds) return NULL;
    ds->m = m;
    ds->max_ctx = max_ctx;
    ds->use_f16c = use_f16c ? 1 : 0;

    size_t V = m->spec.vocab, D = m->spec.width, H = m->spec.heads, HKV = m->spec.kvheads;
    size_t dh = D / H, L = m->spec.layers, FF = m->spec.ff;
    size_t S = m->spec.mpk_states, R = m->spec.wedge_rank, P = (R * (R - 1u)) / 2u;
    const float *W = m->weights;

    if (ds->use_f16c) ds->lm_head16 = pack_w16(W + m->off_lm_head, V * D);
    if (m->spec.feat_dim > 0u && m->has_vocab_feats) {
        ds->feat_emb = (float *)calloc(V * D, sizeof(float));
        amix_mm(m, 0, 0, V, D, m->spec.feat_dim, 1.0f, m->vocab_feats, W + m->off_feat_proj, 0.0f, ds->feat_emb);
    }

    size_t half = dh / 2u;
    ds->rope_cos = (float *)malloc((size_t)max_ctx * half * sizeof(float));
    ds->rope_sin = (float *)malloc((size_t)max_ctx * half * sizeof(float));
    for (size_t t = 0u; t < max_ctx; ++t) {
        for (size_t k = 0u; k < half; ++k) {
            double ang = (double)t * pow(m->spec.rope_base, -2.0 * (double)k / (double)dh);
            ds->rope_cos[t * half + k] = (float)cos(ang);
            ds->rope_sin[t * half + k] = (float)sin(ang);
        }
    }

    ds->layers = (amix_dec_layer *)calloc(L, sizeof(amix_dec_layer));
    ds->kv_state_bytes = 0u;
    for (size_t l = 0u; l < L; ++l) {
        const amix_layer_offs *lo = &m->loff[l];
        amix_dec_layer *dl = &ds->layers[l];
        dl->kind = lo->kind;
        if (ds->use_f16c) {
            dl->wo16 = pack_w16(W + lo->wo, D * D);
            dl->wgate16 = pack_w16(W + lo->wgate, FF * D);
            dl->wup16 = pack_w16(W + lo->wup, FF * D);
            dl->wdown16 = pack_w16(W + lo->wdown, D * FF);
        }
        if (lo->kind == AMIX_GQA) {
            if (ds->use_f16c) {
                dl->wq16 = pack_w16(W + lo->wq, H * dh * D);
                dl->wk16 = pack_w16(W + lo->wk, HKV * dh * D);
                dl->wv16 = pack_w16(W + lo->wv, HKV * dh * D);
                dl->k_f16 = (uint16_t *)calloc(HKV * max_ctx * dh, sizeof(uint16_t));
                dl->v_f16 = (uint16_t *)calloc(HKV * max_ctx * dh, sizeof(uint16_t));
                ds->kv_state_bytes += 2u * HKV * max_ctx * dh * sizeof(uint16_t);
            } else {
                dl->k_f32 = (float *)calloc(HKV * max_ctx * dh, sizeof(float));
                dl->v_f32 = (float *)calloc(HKV * max_ctx * dh, sizeof(float));
                ds->kv_state_bytes += 2u * HKV * max_ctx * dh * sizeof(float);
            }
        } else if (lo->kind == AMIX_MPK) {
            if (ds->use_f16c) {
                dl->wq16 = pack_w16(W + lo->wq, H * dh * D);
                dl->wk16 = pack_w16(W + lo->wk, H * dh * D);
                dl->wv16 = pack_w16(W + lo->wv, H * dh * D);
                dl->mpk_wr16 = pack_w16(W + lo->mpk_wr, H * D);
            }
            dl->mpk_A = (double *)calloc(H * S * S, sizeof(double));
            dl->mpk_U = (double *)calloc(H * S * dh, sizeof(double));
            dl->mpk_Q = (double *)calloc(H, sizeof(double));
            dl->mpk_P0 = (double *)calloc(H, sizeof(double));
            dl->mpk_alpha = (double *)calloc(H * S, sizeof(double));
            dl->mpk_M = (double *)calloc(H * S * dh, sizeof(double));
            dl->mpk_P = (double *)calloc(H * S, sizeof(double));
            ds->kv_state_bytes += H * (S * dh + 2u * S) * sizeof(double);
            /* Precompute A = softmax(trans), U, Q, P0 */
            for (size_t h = 0u; h < H; ++h) {
                const float *tr = W + lo->mpk_trans + h * S * S;
                double *Ah = dl->mpk_A + h * S * S;
                for (size_t i = 0u; i < S; ++i) {
                    double mx = (double)tr[i * S];
                    for (size_t j = 1u; j < S; ++j) if ((double)tr[i * S + j] > mx) mx = (double)tr[i * S + j];
                    double z = 0.0;
                    for (size_t j = 0u; j < S; ++j) { Ah[i * S + j] = exp((double)tr[i * S + j] - mx); z += Ah[i * S + j]; }
                    for (size_t j = 0u; j < S; ++j) Ah[i * S + j] /= z;
                }
                const float *uh = W + lo->mpk_u + h * S * dh;
                for (size_t i = 0u; i < S * dh; ++i) dl->mpk_U[h * S * dh + i] = (double)uh[i];
                double qv = (double)W[lo->mpk_qn + h];
                double pv = (double)W[lo->mpk_p0 + h];
                dl->mpk_Q[h] = qv > 30.0 ? qv : log1p(exp(qv));
                dl->mpk_P0[h] = pv > 30.0 ? pv : log1p(exp(pv));
            }
        } else if (lo->kind == AMIX_WEDGE || lo->kind == AMIX_WEDGE_ONORM || lo->kind == AMIX_WEDGE_GNORM) {
            if (ds->use_f16c) {
                dl->wz16 = pack_w16(W + lo->wedge_z, R * D);
                dl->wp16 = pack_w16(W + lo->wedge_p, D * P);
                dl->wc16 = pack_w16(W + lo->wedge_c, D * R);
                dl->wa16 = pack_w16(W + lo->wedge_a, D * D);
                dl->wb16 = pack_w16(W + lo->wedge_b, D * D);
            }
            dl->wedge_psum = (double *)calloc(R, sizeof(double));
            ds->kv_state_bytes += R * sizeof(double);
        }
    }

    ds->x = (float *)calloc(D, sizeof(float));
    ds->n1 = (float *)calloc(D, sizeof(float));
    ds->q = (float *)calloc(D, sizeof(float));
    ds->k = (float *)calloc(D, sizeof(float));
    ds->v = (float *)calloc(D, sizeof(float));
    ds->ctx = (float *)calloc(D, sizeof(float));
    ds->n2 = (float *)calloc(D, sizeof(float));
    ds->gate = (float *)calloc(FF, sizeof(float));
    ds->up = (float *)calloc(FF, sizeof(float));
    ds->h = (float *)calloc(FF, sizeof(float));
    ds->x_tmp = (float *)calloc(D, sizeof(float));
    ds->rpre = (float *)calloc(H, sizeof(float));
    ds->wz = (float *)calloc(R, sizeof(float));
    ds->wv = (float *)calloc(R, sizeof(float));
    ds->wp = (float *)calloc(P, sizeof(float));
    ds->wc = (float *)calloc(R, sizeof(float));
    ds->wg = (float *)calloc(D, sizeof(float));
    ds->wa = (float *)calloc(D, sizeof(float));

    amix_decode_reset(ds);
    return ds;
}

void amix_decode_reset(amix_decode_state *ds) {
    if (!ds) return;
    amix_model *m = ds->m;
    size_t H = m->spec.heads, dh = m->spec.width / H, S = m->spec.mpk_states, R = m->spec.wedge_rank;
    ds->pos = 0u;
    for (size_t l = 0u; l < m->spec.layers; ++l) {
        amix_dec_layer *dl = &ds->layers[l];
        if (dl->kind == AMIX_MPK) {
            memset(dl->mpk_M, 0, H * S * dh * sizeof(double));
            for (size_t h = 0u; h < H; ++h) {
                for (size_t s = 0u; s < S; ++s) {
                    dl->mpk_alpha[h * S + s] = 1.0 / (double)S;
                    dl->mpk_P[h * S + s] = dl->mpk_P0[h];
                }
            }
        } else if (dl->kind == AMIX_WEDGE || dl->kind == AMIX_WEDGE_ONORM || dl->kind == AMIX_WEDGE_GNORM) {
            memset(dl->wedge_psum, 0, R * sizeof(double));
        }
    }
}

void amix_decode_destroy(amix_decode_state *ds) {
    if (!ds) return;
    free(ds->lm_head16); free(ds->rope_cos); free(ds->rope_sin); free(ds->feat_emb);
    if (ds->layers) {
        for (size_t l = 0u; l < ds->m->spec.layers; ++l) {
            amix_dec_layer *dl = &ds->layers[l];
            free(dl->wq16); free(dl->wk16); free(dl->wv16); free(dl->wo16);
            free(dl->wgate16); free(dl->wup16); free(dl->wdown16);
            free(dl->mpk_wr16); free(dl->wz16); free(dl->wp16); free(dl->wc16); free(dl->wa16); free(dl->wb16);
            free(dl->k_f16); free(dl->v_f16); free(dl->k_f32); free(dl->v_f32);
            free(dl->mpk_A); free(dl->mpk_U); free(dl->mpk_Q); free(dl->mpk_P0);
            free(dl->mpk_alpha); free(dl->mpk_M); free(dl->mpk_P); free(dl->wedge_psum);
        }
        free(ds->layers);
    }
    free(ds->x); free(ds->n1); free(ds->q); free(ds->k); free(ds->v); free(ds->ctx);
    free(ds->n2); free(ds->gate); free(ds->up); free(ds->h); free(ds->x_tmp);
    free(ds->rpre); free(ds->wz); free(ds->wv); free(ds->wp); free(ds->wc); free(ds->wg); free(ds->wa);
    free(ds);
}

size_t amix_decode_kv_state_bytes(const amix_decode_state *ds) { return ds ? ds->kv_state_bytes : 0u; }

int amix_decode_step(amix_decode_state *ds, uint32_t token, float *logits_out) {
    if (!ds || ds->pos >= ds->max_ctx) return -1;
    amix_model *m = ds->m;
    size_t V = m->spec.vocab, D = m->spec.width, H = m->spec.heads, HKV = m->spec.kvheads;
    size_t dh = D / H, half = dh / 2u, FF = m->spec.ff;
    size_t S = m->spec.mpk_states, R = m->spec.wedge_rank, P = (R * (R - 1u)) / 2u;
    if ((size_t)token >= V) return -2;
    const float *W = m->weights;
    float eps = (float)m->spec.rms_eps;
    float scale = 1.0f / sqrtf((float)dh);
    size_t pos = ds->pos;

    const float *er = W + m->off_embed + (size_t)token * D;
    if (ds->feat_emb && m->spec.feat_gate != 0.0) {
        float fg = (float)m->spec.feat_gate;
        const float *fr = ds->feat_emb + (size_t)token * D;
        for (size_t c = 0u; c < D; ++c) ds->x[c] = er[c] + fg * fr[c];
    } else {
        memcpy(ds->x, er, D * sizeof(float));
    }

    const float *ct = ds->rope_cos + pos * half;
    const float *st = ds->rope_sin + pos * half;

    for (size_t l = 0u; l < m->spec.layers; ++l) {
        const amix_layer_offs *lo = &m->loff[l];
        amix_dec_layer *dl = &ds->layers[l];
        rms_1row(D, eps, ds->x, W + lo->norm1, ds->n1);

        if (lo->kind == AMIX_GQA) {
            dec_gemv(ds, H * dh, D, W + lo->wq, dl->wq16, ds->n1, ds->q);
            dec_gemv(ds, HKV * dh, D, W + lo->wk, dl->wk16, ds->n1, ds->k);
            dec_gemv(ds, HKV * dh, D, W + lo->wv, dl->wv16, ds->n1, ds->v);
            for (size_t h = 0u; h < H; ++h) {
                float *x1 = ds->q + h * dh, *x2 = x1 + half;
                for (size_t k = 0u; k < half; ++k) {
                    float a = x1[k], b2 = x2[k];
                    x1[k] = a * ct[k] - b2 * st[k];
                    x2[k] = b2 * ct[k] + a * st[k];
                }
            }
            for (size_t kh = 0u; kh < HKV; ++kh) {
                float *x1 = ds->k + kh * dh, *x2 = x1 + half;
                for (size_t k = 0u; k < half; ++k) {
                    float a = x1[k], b2 = x2[k];
                    x1[k] = a * ct[k] - b2 * st[k];
                    x2[k] = b2 * ct[k] + a * st[k];
                }
            }
            if (ds->use_f16c) {
                for (size_t kh = 0u; kh < HKV; ++kh) {
                    bcir_asm_avx2_f16c_pack_fp16(dh, ds->k + kh * dh, dl->k_f16 + (kh * ds->max_ctx + pos) * dh);
                    bcir_asm_avx2_f16c_pack_fp16(dh, ds->v + kh * dh, dl->v_f16 + (kh * ds->max_ctx + pos) * dh);
                }
                bcir_asm_avx2_gqa_headmajor_f16c_decode_pool(
                    m->pool, H, HKV, dh, pos + 1u, ds->max_ctx, scale,
                    ds->q, dl->k_f16, dl->v_f16, ds->ctx);
            } else {
                for (size_t kh = 0u; kh < HKV; ++kh) {
                    memcpy(dl->k_f32 + (kh * ds->max_ctx + pos) * dh, ds->k + kh * dh, dh * sizeof(float));
                    memcpy(dl->v_f32 + (kh * ds->max_ctx + pos) * dh, ds->v + kh * dh, dh * sizeof(float));
                }
                size_t grp = H / HKV;
                for (size_t h = 0u; h < H; ++h) {
                    size_t kh = h / grp;
                    const float *qh = ds->q + h * dh;
                    const float *kb = dl->k_f32 + kh * ds->max_ctx * dh;
                    const float *vb = dl->v_f32 + kh * ds->max_ctx * dh;
                    float *oh = ds->ctx + h * dh;
                    float mx = -1e30f, lv = 0.0f;
                    memset(oh, 0, dh * sizeof(float));
                    for (size_t t = 0u; t <= pos; ++t) {
                        const float *kt = kb + t * dh, *vt = vb + t * dh;
                        float dot = 0.0f;
                        for (size_t c = 0u; c < dh; ++c) dot += qh[c] * kt[c];
                        float sc = dot * scale;
                        float nm = sc > mx ? sc : mx;
                        float ef = expf(mx - nm), ep = expf(sc - nm);
                        lv = lv * ef + ep;
                        for (size_t c = 0u; c < dh; ++c) oh[c] = oh[c] * ef + ep * vt[c];
                        mx = nm;
                    }
                    float inv = 1.0f / lv;
                    for (size_t c = 0u; c < dh; ++c) oh[c] *= inv;
                }
            }
        } else if (lo->kind == AMIX_MPK) {
            dec_gemv(ds, H * dh, D, W + lo->wq, dl->wq16, ds->n1, ds->q);
            dec_gemv(ds, H * dh, D, W + lo->wk, dl->wk16, ds->n1, ds->k);
            dec_gemv(ds, H * dh, D, W + lo->wv, dl->wv16, ds->n1, ds->v);
            dec_gemv(ds, H, D, W + lo->mpk_wr, dl->mpk_wr16, ds->n1, ds->rpre);
            double sc = 1.0 / sqrt((double)dh);
            for (size_t h = 0u; h < H; ++h) {
                const float *qh = ds->q + h * dh, *kh = ds->k + h * dh, *vh = ds->v + h * dh;
                const double *Ah = dl->mpk_A + h * S * S;
                const double *Uh = dl->mpk_U + h * S * dh;
                double *alp = dl->mpk_alpha + h * S;
                double *Mh = dl->mpk_M + h * S * dh;
                double *Ph = dl->mpk_P + h * S;
                double rv = (double)ds->rpre[h] + (double)W[lo->mpk_br + h];
                double Rval = (rv > 30.0 ? rv : log1p(exp(rv))) + 1e-4;
                double Qval = dl->mpk_Q[h];
                double pi[AMIX_MAX_MPK_STATES], phi[AMIX_MAX_MPK_STATES], wq[AMIX_MAX_MPK_STATES], K[AMIX_MAX_MPK_STATES];
                for (size_t j = 0u; j < S; ++j) {
                    double s = 0.0;
                    for (size_t i = 0u; i < S; ++i) s += alp[i] * Ah[i * S + j];
                    pi[j] = s;
                    double pk = 0.0, pq = 0.0;
                    for (size_t c = 0u; c < dh; ++c) {
                        pk += (double)kh[c] * Uh[j * dh + c];
                        pq += (double)qh[c] * Uh[j * dh + c];
                    }
                    phi[j] = pk * sc;
                    wq[j] = pq * sc;
                }
                double lp[AMIX_MAX_MPK_STATES];
                for (size_t j = 0u; j < S; ++j) {
                    lp[j] = (pi[j] > 0.0) ? (log(pi[j]) + phi[j]) : -1e300;
                }
                double mx = lp[0], qmx = wq[0];
                for (size_t j = 1u; j < S; ++j) {
                    if (lp[j] > mx) mx = lp[j];
                    if (wq[j] > qmx) qmx = wq[j];
                }
                double za = 0.0, zq = 0.0;
                for (size_t j = 0u; j < S; ++j) {
                    alp[j] = exp(lp[j] - mx); za += alp[j];
                    wq[j] = exp(wq[j] - qmx); zq += wq[j];
                }
                for (size_t j = 0u; j < S; ++j) {
                    alp[j] /= za; wq[j] /= zq;
                    double Pb = Ph[j] + Qval;
                    double num = alp[j] * Pb;
                    K[j] = num / (num + Rval);
                    Ph[j] = (1.0 - K[j]) * Pb;
                }
                float y_raw[AMIX_MAX_HEAD_DIM];
                double yv[AMIX_MAX_HEAD_DIM];
                memset(yv, 0, dh * sizeof(double));
                for (size_t j = 0u; j < S; ++j) {
                    double kj = K[j], wqj = wq[j];
                    double *mj = Mh + j * dh;
                    for (size_t c = 0u; c < dh; ++c) {
                        mj[c] += kj * ((double)vh[c] - mj[c]);
                        yv[c] += wqj * mj[c];
                    }
                }
                for (size_t c = 0u; c < dh; ++c) y_raw[c] = (float)yv[c];
                rms_1row(dh, eps, y_raw, W + lo->o_norm, ds->ctx + h * dh);
            }
        } else if (lo->kind == AMIX_WEDGE || lo->kind == AMIX_WEDGE_ONORM || lo->kind == AMIX_WEDGE_GNORM) {
            dec_gemv(ds, R, D, W + lo->wedge_z, dl->wz16, ds->n1, ds->wz);
            double inv_sq = (pos > 0u) ? (1.0 / sqrt((double)pos)) : 0.0;
            double v_d[AMIX_MAX_WEDGE_RANK], qv[AMIX_MAX_WEDGE_RANK];
            double raw[AMIX_MAX_WEDGE_PAIRS], c_d[AMIX_MAX_WEDGE_RANK];
            double zn2 = 0.0;
            for (size_t i = 0u; i < R; ++i) {
                float vf = (float)(dl->wedge_psum[i] * inv_sq);
                v_d[i] = (double)vf;
                double zi = (double)ds->wz[i];
                dl->wedge_psum[i] += zi;
                zn2 += zi * zi;
                c_d[i] = 0.0;
            }
            double inv_zn = 1.0 / sqrt(zn2 > 1e-12 ? zn2 : 1e-12);
            for (size_t i = 0u; i < R; ++i) qv[i] = (double)(float)((double)ds->wz[i] * inv_zn);
            size_t idx = 0u;
            double nrm2 = 0.0;
            for (size_t i = 0u; i + 1u < R; ++i) {
                for (size_t k = i + 1u; k < R; ++k) {
                    double rval = (double)ds->wz[i] * v_d[k] - (double)ds->wz[k] * v_d[i];
                    raw[idx++] = rval;
                    nrm2 += rval * rval;
                }
            }
            double inv_nrm = 1.0 / sqrt(nrm2 > 1e-12 ? nrm2 : 1e-12);
            idx = 0u;
            for (size_t i = 0u; i + 1u < R; ++i) {
                for (size_t k = i + 1u; k < R; ++k) {
                    float pf = (float)(raw[idx] * inv_nrm);
                    ds->wp[idx] = pf;
                    double pd = (double)pf;
                    c_d[k] += qv[i] * pd;
                    c_d[i] -= qv[k] * pd;
                    ++idx;
                }
            }
            for (size_t i = 0u; i < R; ++i) ds->wc[i] = (float)c_d[i];
            dec_gemv(ds, D, P, W + lo->wedge_p, dl->wp16, ds->wp, ds->wg);
            dec_gemv(ds, D, R, W + lo->wedge_c, dl->wc16, ds->wc, ds->x_tmp);
            for (size_t c = 0u; c < D; ++c) ds->wg[c] += ds->x_tmp[c];
            if (lo->kind == AMIX_WEDGE_GNORM) {
                rms_1row(D, eps, ds->wg, W + lo->o_norm, ds->x_tmp);
                memcpy(ds->wg, ds->x_tmp, D * sizeof(float));
            }
            dec_gemv(ds, D, D, W + lo->wedge_a, dl->wa16, ds->n1, ds->wa);
            dec_gemv(ds, D, D, W + lo->wedge_b, dl->wb16, ds->wg, ds->x_tmp);
            if (lo->kind == AMIX_WEDGE_ONORM) {
                for (size_t c = 0u; c < D; ++c) {
                    float ap = ds->wa[c] + ds->x_tmp[c];
                    float al = (ap >= 0.0f) ? (1.0f / (1.0f + expf(-ap))) : (expf(ap) / (1.0f + expf(ap)));
                    ds->x_tmp[c] = al * ds->n1[c] + (1.0f - al) * ds->wg[c];
                }
                rms_1row(D, eps, ds->x_tmp, W + lo->o_norm, ds->ctx);
            } else {
                for (size_t c = 0u; c < D; ++c) {
                    float ap = ds->wa[c] + ds->x_tmp[c];
                    float al = (ap >= 0.0f) ? (1.0f / (1.0f + expf(-ap))) : (expf(ap) / (1.0f + expf(ap)));
                    ds->ctx[c] = al * ds->n1[c] + (1.0f - al) * ds->wg[c];
                }
            }
        }

        dec_gemv(ds, D, D, W + lo->wo, dl->wo16, ds->ctx, ds->x_tmp);
        for (size_t c = 0u; c < D; ++c) ds->x[c] += ds->x_tmp[c];

        rms_1row(D, eps, ds->x, W + lo->norm2, ds->n2);
        dec_gemv(ds, FF, D, W + lo->wgate, dl->wgate16, ds->n2, ds->gate);
        dec_gemv(ds, FF, D, W + lo->wup, dl->wup16, ds->n2, ds->up);
        for (size_t c = 0u; c < FF; ++c) {
            float gv = ds->gate[c];
            float sg = (gv >= 0.0f) ? (1.0f / (1.0f + expf(-gv))) : (expf(gv) / (1.0f + expf(gv)));
            ds->h[c] = (gv * sg) * ds->up[c];
        }
        dec_gemv(ds, D, FF, W + lo->wdown, dl->wdown16, ds->h, ds->x_tmp);
        for (size_t c = 0u; c < D; ++c) ds->x[c] += ds->x_tmp[c];
    }

    rms_1row(D, eps, ds->x, W + m->off_final_norm, ds->x_tmp);
    if (logits_out != NULL) {
        dec_gemv(ds, V, D, W + m->off_lm_head, ds->lm_head16, ds->x_tmp, logits_out);
    }
    ds->pos++;
    return 0;
}

/* ---- Binary Checkpoint I/O ---- */
typedef struct amix_ckpt_hdr {
    char magic[8];
    uint32_t version;
    uint32_t pad;
    uint64_t n_params;
    amix_spec spec;
} amix_ckpt_hdr;

int amix_save_checkpoint(const amix_model *m, const char *path) {
    if (!m || !path) return -1;
    FILE *fp = fopen(path, "wb");
    if (!fp) return -2;
    amix_ckpt_hdr hdr;
    memset(&hdr, 0, sizeof(hdr));
    memcpy(hdr.magic, "AMIXCKP1", 8u);
    hdr.version = 1u;
    hdr.n_params = (uint64_t)m->n_params;
    hdr.spec = m->spec;
    size_t ok1 = fwrite(&hdr, sizeof(hdr), 1u, fp);
    size_t ok2 = fwrite(m->weights, sizeof(float), m->n_params, fp);
    fclose(fp);
    return (ok1 == 1u && ok2 == m->n_params) ? 0 : -3;
}

static int amix_specs_compatible_for_load(const amix_spec *ckpt, const amix_spec *dst) {
    if (ckpt->vocab != dst->vocab ||
        ckpt->width != dst->width ||
        ckpt->heads != dst->heads ||
        ckpt->kvheads != dst->kvheads ||
        ckpt->layers != dst->layers ||
        ckpt->ff != dst->ff ||
        ckpt->tied != dst->tied ||
        ckpt->feat_dim != dst->feat_dim ||
        fabs(ckpt->rms_eps - dst->rms_eps) > 1e-12) {
        return 0;
    }
    if (ckpt->layers > AMIX_MAX_LAYERS) return 0;
    int has_gqa = 0, has_mpk = 0, has_wedge = 0;
    for (size_t l = 0u; l < dst->layers; ++l) {
        if (ckpt->layer_mixer[l] != dst->layer_mixer[l]) return 0;
        uint32_t kind = dst->layer_mixer[l];
        if (kind == AMIX_GQA) has_gqa = 1;
        if (kind == AMIX_MPK) has_mpk = 1;
        if (kind == AMIX_WEDGE || kind == AMIX_WEDGE_ONORM || kind == AMIX_WEDGE_GNORM) has_wedge = 1;
    }
    if (dst->feat_dim > 0u && fabs(ckpt->feat_gate - dst->feat_gate) > 1e-12) return 0;
    if (has_gqa && fabs(ckpt->rope_base - dst->rope_base) > 1e-9) return 0;
    if (has_mpk && ckpt->mpk_states != dst->mpk_states) return 0;
    if (has_wedge && ckpt->wedge_rank != dst->wedge_rank) return 0;
    return 1;
}

int amix_load_checkpoint(amix_model *m, const char *path) {
    if (!m || !path) return -1;
    FILE *fp = fopen(path, "rb");
    if (!fp) return -2;
    amix_ckpt_hdr hdr;
    if (fread(&hdr, sizeof(hdr), 1u, fp) != 1u ||
        memcmp(hdr.magic, "AMIXCKP1", 8u) != 0 ||
        hdr.version != 1u ||
        hdr.n_params != (uint64_t)m->n_params) {
        fclose(fp);
        return -3;
    }
    if (!amix_specs_compatible_for_load(&hdr.spec, &m->spec)) {
        fclose(fp);
        return -5;
    }
    size_t ok = fread(m->weights, sizeof(float), m->n_params, fp);
    fclose(fp);
    return (ok == m->n_params) ? 0 : -4;
}
