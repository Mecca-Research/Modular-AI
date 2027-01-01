/*===- bcir_avx2_mixer_engine.c - Unified Haswell-EP v3 AVX2 Mixer+SLM Engine ===
 * Wires ALL Haswell-EP AVX2+FMA+F16C+Q8 kernels (KERN_0..KERN_20) from
 * runtime/c/bcir_asm_avx2.c + lock-free pinned bcir_tensor_pool into a
 * 2 MiB THP-arena, 0-bit 1T==2T deterministic training & L3-resident cached
 * B=1 decode runtime for GQA, MPK, Global Wedge, and UC-8b FeatureEmbedding.
 *
 * Haswell-EP v3 Upgrades:
 *   - 2 MiB Transparent Huge Page bump arenas (posix_memalign(2 MiB) + MADV_HUGEPAGE)
 *     engaging Haswell's 32-entry 2 MiB L1 DTLB (64 MiB zero-EPT-walk reach).
 *   - Optional vCPU pinning via bcir_tensor_pool_pin() + lock-free Dekker barrier.
 *   - Track 1 Training (KERN_20 + KERN_16 v3):
 *       * Pre-packed B panel cache (W_t for fwd, W_n for bwd) refreshed 1x/step
 *       * Single-pack fused QKV fwd, prepacked fused SwiGLU fwd
 *       * Epilogue-fused Residual-Add for W_o & W_down (zero [BT,D] memcpy)
 *       * Fused dW + deterministic 0-bit 1T==2T FP64 ||dW||_2^2 epilogue
 *       * Vectorized AVX2 RoPE, parallel AVX2 Wedge gate, 4-wide FP64 AVX2 AdamW
 *   - Track 2 Decode (KERN_8/18 v3 exp2 + KERN_19 Q8_0 + Fused Decode Epilogues):
 *       * Standalone stream-packing loader amix_serve_open_ckpt() -> true L3 RSS
 *       * Weight modes: FP32, F16C, Q8_0 (KERN_19) x KV modes: FP32 (KERN_18), F16C (KERN_8)
 *       * Fused QKV (+MPK wr), fused SwiGLU GEMV, residual-add W_o/W_down GEMV
 *       * Cuts B0_GQA per-token pool barriers from 49 -> 31 lock-free dispatches
 *===------------------------------------------------------------------------===*/
#define _GNU_SOURCE
#include "bcir_avx2_mixer_engine.h"
#include "bcir_asm_avx2.h"
#include "bcir_tensor.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#if defined(__linux__)
#include <sys/mman.h>
#include <unistd.h>
#endif

#if defined(__x86_64__) && defined(__linux__)
#include <immintrin.h>
#define AMIX_X86_AVX2 1
#endif

#define AMIX_THP_ALIGN     (2u * 1024u * 1024u)
#define AMIX_HOT_THP_LIMIT (64u * 1024u * 1024u)  /* Haswell 32-entry 2 MiB L1 DTLB = 64 MiB */
#define AMIX_PREPACK_L3_CAP (32u * 1024u * 1024u) /* Switch to 1-layer L3 ring above 32 MiB */

static double now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1000.0 + (double)ts.tv_nsec * 1e-6;
}

static int env_flag_set(const char *name) {
    const char *v = getenv(name);
    return (v != NULL && v[0] != '\0' && strcmp(v, "0") != 0);
}

static int env_int_or(const char *name, int def_val) {
    const char *v = getenv(name);
    if (v == NULL || v[0] == '\0') return def_val;
    return atoi(v);
}

/* ---- Tiered 2 MiB Selective Hot-Band THP + MADV_NOHUGEPAGE Cold Tape Arena ----
 * Covers Haswell's 32-entry 2 MiB L1 DTLB (<= 64 MiB hot band) while advising
 * MADV_NOHUGEPAGE on cold saved-activation tapes so khugepaged never stalls init! */
typedef struct amix_arena {
    unsigned char *base;
    size_t capacity;
    size_t offset;
    size_t hot_thp_bytes;
    int thp_enabled;
    int is_mmap;
} amix_arena;

static size_t align_up(size_t n, size_t a) {
    return (n + a - 1u) & ~(a - 1u);
}

static int amix_arena_init_tiered(amix_arena *ar, size_t min_bytes, size_t hot_bytes) {
    memset(ar, 0, sizeof(*ar));
    if (min_bytes == 0u) return 0;
    int disable_thp = env_flag_set("BCIR_NO_THP");
    int force_all_thp = env_flag_set("BCIR_THP_ALL");
    size_t alignment = (!disable_thp && min_bytes >= AMIX_THP_ALIGN) ? AMIX_THP_ALIGN : 64u;
    size_t cap = align_up(min_bytes, alignment);
    unsigned char *mem = NULL;
#if defined(__linux__)
    if (cap >= AMIX_THP_ALIGN) {
        long ps = sysconf(_SC_PAGESIZE);
        size_t page_sz = (ps > 0L) ? (size_t)ps : 4096u;
        cap = align_up(cap, page_sz);
        size_t req = cap + AMIX_THP_ALIGN;
        void *raw = mmap(NULL, req, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
        if (raw == MAP_FAILED) return -1;
        uintptr_t raddr = (uintptr_t)raw;
        uintptr_t aligned = (raddr + (AMIX_THP_ALIGN - 1u)) & ~(uintptr_t)(AMIX_THP_ALIGN - 1u);
        size_t prefix = (size_t)(aligned - raddr);
        size_t suffix = req - prefix - cap;
        if (prefix > 0u) munmap(raw, prefix);
        if (suffix > 0u) munmap((void *)(aligned + cap), suffix);
        mem = (unsigned char *)aligned;
        ar->is_mmap = 1;
    } else
#endif
    {
        void *p = NULL;
        if (posix_memalign(&p, alignment, cap) != 0 || p == NULL) return -1;
        memset(p, 0, cap);
        mem = (unsigned char *)p;
    }
    if (!disable_thp && cap >= AMIX_THP_ALIGN) {
        size_t hot_cap = force_all_thp ? cap : align_up(hot_bytes > 0u ? hot_bytes : cap, AMIX_THP_ALIGN);
        if (!force_all_thp && hot_cap > AMIX_HOT_THP_LIMIT) hot_cap = AMIX_HOT_THP_LIMIT;
        if (hot_cap > cap) hot_cap = cap;
        if (hot_cap > 0u && bcir_asm_thp_advise(mem, hot_cap) == 0) {
            ar->thp_enabled = 1;
            ar->hot_thp_bytes = hot_cap;
        }
        if (hot_cap < cap) {
            (void)bcir_asm_thp_nohuge(mem + hot_cap, cap - hot_cap);
        }
        /* Pre-fault only the hot working band (<= 64 MiB); cold mmap pages stay zero-on-demand! */
        if (ar->is_mmap) {
            if (force_all_thp) memset(mem, 0, cap);
            else if (hot_cap > 0u) memset(mem, 0, hot_cap);
        }
    } else if (disable_thp && ar->is_mmap) {
        (void)bcir_asm_thp_nohuge(mem, cap);
    }
    ar->base = mem;
    ar->capacity = cap;
    ar->offset = 0u;
    return 0;
}

static int amix_arena_init(amix_arena *ar, size_t min_bytes) {
    return amix_arena_init_tiered(ar, min_bytes, min_bytes);
}

static void *amix_arena_alloc(amix_arena *ar, size_t bytes) {
    size_t sz = align_up(bytes > 0u ? bytes : 64u, 64u);
    if (ar->offset + sz > ar->capacity) {
        void *p = NULL;
        if (posix_memalign(&p, 64u, sz) == 0 && p != NULL) memset(p, 0, sz);
        return p;
    }
    void *ptr = ar->base + ar->offset;
    ar->offset += sz;
    return ptr;
}

static void amix_arena_destroy(amix_arena *ar) {
    if (ar && ar->base) {
#if defined(__linux__)
        if (ar->is_mmap) munmap(ar->base, ar->capacity);
        else
#endif
        free(ar->base);
        memset(ar, 0, sizeof(*ar));
    }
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

/* ---- Per-layer parameter offsets, prepacked panels, & activation cache ---- */
typedef struct amix_layer_offs {
    uint32_t kind;
    size_t norm1, wo, norm2, wgate, wup, wdown;
    size_t wq, wk, wv;
    size_t mpk_wr, mpk_trans, mpk_u, mpk_qn, mpk_p0, mpk_br, o_norm;
    size_t wedge_z, wedge_p, wedge_c, wedge_a, wedge_b;
} amix_layer_offs;

typedef struct amix_layer_prepack {
    /* tb=1 packed for forward X @ W^T, tb=0 packed for backward dY @ W */
    float *wq_t, *wk_t, *wv_t, *wo_t, *wgate_t, *wup_t, *wdown_t;
    float *wq_n, *wk_n, *wv_n, *wo_n, *wgate_n, *wup_n, *wdown_n;
    float *mpk_wr_t, *mpk_wr_n;
    float *wz_t, *wp_t, *wc_t, *wa_t, *wb_t;
    float *wz_n, *wp_n, *wc_n, *wa_n, *wb_n;
} amix_layer_prepack;

typedef struct amix_layer_acts {
    float *x_in;     /* [BT, D] */
    float *n1;       /* [BT, D] */
    float *ctx;      /* [BT, D] */
    float *x_mid;    /* [BT, D] */
    float *n2;       /* [BT, D] */
    float *gate;     /* [BT, ff] */
    float *up;       /* [BT, ff] */
    float *h;        /* [BT, ff] */
    float *q, *k, *v, *lse;
    float *rpre, *y_raw;
    float *wz, *wv, *wp, *wc, *wg, *wa_sig;
} amix_layer_acts;

#define AMIX_MAX_TENSORS (AMIX_MAX_LAYERS * 18u + 8u)

struct amix_model {
    amix_spec spec;
    void *pool_mem;
    bcir_tensor_pool *pool;
    amix_arena arena;

    size_t n_params;
    size_t n_tensors;
    amix_tensor_info tensors[AMIX_MAX_TENSORS];
    amix_layer_offs loff[AMIX_MAX_LAYERS];
    size_t off_embed, off_feat_proj, off_final_norm, off_lm_head;

    float *weights;
    float *grads;

    /* Pre-packed KBLOCK v3/v4 weight panels (KERN_20): 0=off, 1=full, 2=1-layer L3 ring */
    int use_prepack;
    int prepack_valid;
    float *lm_head_t;
    float *lm_head_n;
    amix_layer_prepack *lpack;
    amix_layer_prepack ring_pack;

    /* NDT-MEM KERN_22 chunked LM_Head + in-place CE (0=monolithic, >0=strip rows) */
    size_t lmh_strip_rows;
    float *lmh_strip_buf;

    /* Fused dW grad-norm accumulator (from KERN_20 epilogue) */
    int dw_sq_valid;
    double dw_sq_acc;
    uint8_t tensor_sq_done[AMIX_MAX_TENSORS];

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
    float *feat_emb;
    float *d_feat_emb;
    int has_vocab_feats;

    /* RoPE tables [max_T, dh/2] */
    float *rope_cos;
    float *rope_sin;

    /* Forward/backward activation cache & reusable scratch */
    amix_layer_acts *acts;
    float *x_pre_final, *x_final, *logits, *d_logits;
    double *ce_row_ws;
    float *dx, *dn1, *dn2, *dctx, *dh_buf, *dgate_buf, *dup_buf;
    float *dq_buf, *dk_buf, *dv_buf, *drpre_buf, *dyraw_buf;
    float *dg_buf, *dapre_buf, *dp_buf, *dc_buf, *dz_buf;
    float *rms_inv_ws;
    double *mpk_ws;
    size_t mpk_ws_doubles;
    size_t workspace_bytes;
};

static inline void amix_mm(amix_model *m, int ta, int tb, size_t M, size_t N, size_t K,
                           float alpha, const float *A, const float *B, float beta, float *C) {
    if (m->spec.mm_mode == 1u) {
        bcir_asm_avx2_mm_fused_pool(m->pool, ta, tb, M, N, K, alpha, A, B, beta, C);
    } else {
        bcir_asm_avx2_mm_select_pool(m->pool, ta, tb, M, N, K, alpha, A, B, beta, C);
    }
}

static inline void amix_mm_dw(amix_model *m, int ta, int tb, size_t M, size_t N, size_t K,
                              float alpha, const float *A, const float *B, float beta,
                              float *C, int tensor_idx) {
    if (m->spec.mm_mode == 0u && tensor_idx >= 0) {
        double sq = 0.0;
        bcir_asm_avx2_mm_kblock_dw_gnorm_pool(m->pool, ta, tb, M, N, K, alpha, A, B, beta, C, &sq);
        m->dw_sq_acc += sq;
        m->tensor_sq_done[tensor_idx] = 1u;
    } else {
        amix_mm(m, ta, tb, M, N, K, alpha, A, B, beta, C);
    }
}

static void amix_pack_layer_fwd(const amix_model *m, size_t l, amix_layer_prepack *lp) {
    size_t D = m->spec.width, H = m->spec.heads, HKV = m->spec.kvheads;
    size_t dh = D / H, FF = m->spec.ff;
    size_t R = m->spec.wedge_rank, P = (R * (R - 1u)) / 2u;
    const float *W = m->weights;
    const amix_layer_offs *lo = &m->loff[l];
    if (lo->kind == AMIX_GQA) {
        bcir_asm_avx2_pack_b_kblock_pool(m->pool, 1, H * dh, D, W + lo->wq, lp->wq_t);
        bcir_asm_avx2_pack_b_kblock_pool(m->pool, 1, HKV * dh, D, W + lo->wk, lp->wk_t);
        bcir_asm_avx2_pack_b_kblock_pool(m->pool, 1, HKV * dh, D, W + lo->wv, lp->wv_t);
    } else if (lo->kind == AMIX_MPK) {
        bcir_asm_avx2_pack_b_kblock_pool(m->pool, 1, H * dh, D, W + lo->wq, lp->wq_t);
        bcir_asm_avx2_pack_b_kblock_pool(m->pool, 1, H * dh, D, W + lo->wk, lp->wk_t);
        bcir_asm_avx2_pack_b_kblock_pool(m->pool, 1, H * dh, D, W + lo->wv, lp->wv_t);
        bcir_asm_avx2_pack_b_kblock_pool(m->pool, 1, H, D, W + lo->mpk_wr, lp->mpk_wr_t);
    } else {
        bcir_asm_avx2_pack_b_kblock_pool(m->pool, 1, R, D, W + lo->wedge_z, lp->wz_t);
        bcir_asm_avx2_pack_b_kblock_pool(m->pool, 1, D, P, W + lo->wedge_p, lp->wp_t);
        bcir_asm_avx2_pack_b_kblock_pool(m->pool, 1, D, R, W + lo->wedge_c, lp->wc_t);
        bcir_asm_avx2_pack_b_kblock_pool(m->pool, 1, D, D, W + lo->wedge_a, lp->wa_t);
        bcir_asm_avx2_pack_b_kblock_pool(m->pool, 1, D, D, W + lo->wedge_b, lp->wb_t);
    }
    bcir_asm_avx2_pack_b_kblock_pool(m->pool, 1, D, D, W + lo->wo, lp->wo_t);
    bcir_asm_avx2_pack_b_kblock_pool(m->pool, 1, FF, D, W + lo->wgate, lp->wgate_t);
    bcir_asm_avx2_pack_b_kblock_pool(m->pool, 1, FF, D, W + lo->wup, lp->wup_t);
    bcir_asm_avx2_pack_b_kblock_pool(m->pool, 1, D, FF, W + lo->wdown, lp->wdown_t);
}

static void amix_pack_layer_bwd(const amix_model *m, size_t l, amix_layer_prepack *lp) {
    size_t D = m->spec.width, H = m->spec.heads, HKV = m->spec.kvheads;
    size_t dh = D / H, FF = m->spec.ff;
    size_t R = m->spec.wedge_rank, P = (R * (R - 1u)) / 2u;
    const float *W = m->weights;
    const amix_layer_offs *lo = &m->loff[l];
    if (lo->kind == AMIX_GQA) {
        bcir_asm_avx2_pack_b_kblock_pool(m->pool, 0, D, H * dh, W + lo->wq, lp->wq_n);
        bcir_asm_avx2_pack_b_kblock_pool(m->pool, 0, D, HKV * dh, W + lo->wk, lp->wk_n);
        bcir_asm_avx2_pack_b_kblock_pool(m->pool, 0, D, HKV * dh, W + lo->wv, lp->wv_n);
    } else if (lo->kind == AMIX_MPK) {
        bcir_asm_avx2_pack_b_kblock_pool(m->pool, 0, D, H * dh, W + lo->wq, lp->wq_n);
        bcir_asm_avx2_pack_b_kblock_pool(m->pool, 0, D, H * dh, W + lo->wk, lp->wk_n);
        bcir_asm_avx2_pack_b_kblock_pool(m->pool, 0, D, H * dh, W + lo->wv, lp->wv_n);
        bcir_asm_avx2_pack_b_kblock_pool(m->pool, 0, D, H, W + lo->mpk_wr, lp->mpk_wr_n);
    } else {
        bcir_asm_avx2_pack_b_kblock_pool(m->pool, 0, D, R, W + lo->wedge_z, lp->wz_n);
        bcir_asm_avx2_pack_b_kblock_pool(m->pool, 0, P, D, W + lo->wedge_p, lp->wp_n);
        bcir_asm_avx2_pack_b_kblock_pool(m->pool, 0, R, D, W + lo->wedge_c, lp->wc_n);
        bcir_asm_avx2_pack_b_kblock_pool(m->pool, 0, D, D, W + lo->wedge_a, lp->wa_n);
        bcir_asm_avx2_pack_b_kblock_pool(m->pool, 0, D, D, W + lo->wedge_b, lp->wb_n);
    }
    bcir_asm_avx2_pack_b_kblock_pool(m->pool, 0, D, D, W + lo->wo, lp->wo_n);
    bcir_asm_avx2_pack_b_kblock_pool(m->pool, 0, D, FF, W + lo->wgate, lp->wgate_n);
    bcir_asm_avx2_pack_b_kblock_pool(m->pool, 0, D, FF, W + lo->wup, lp->wup_n);
    bcir_asm_avx2_pack_b_kblock_pool(m->pool, 0, FF, D, W + lo->wdown, lp->wdown_n);
}

/* ---- Pre-packed panel cache builder (full <=32 MiB; ring packs lm_head once + layers on demand) ---- */
static void amix_refresh_prepack(amix_model *m) {
    if (!m || !m->use_prepack || m->prepack_valid) return;
    size_t V = m->spec.vocab, D = m->spec.width, L = m->spec.layers;
    const float *W = m->weights;

    bcir_asm_avx2_pack_b_kblock_pool(m->pool, 1, V, D, W + m->off_lm_head, m->lm_head_t);
    bcir_asm_avx2_pack_b_kblock_pool(m->pool, 0, D, V, W + m->off_lm_head, m->lm_head_n);

    if (m->use_prepack == 1) {
        for (size_t l = 0u; l < L; ++l) {
            amix_pack_layer_fwd(m, l, &m->lpack[l]);
            amix_pack_layer_bwd(m, l, &m->lpack[l]);
        }
    }
    m->prepack_valid = 1;
}

void amix_invalidate_prepack(amix_model *m) {
    if (m) m->prepack_valid = 0;
}

int amix_thp_enabled(const amix_model *m) {
    return m ? m->arena.thp_enabled : 0;
}
int amix_prepack_mode(const amix_model *m) {
    return m ? m->use_prepack : 0;
}
size_t amix_lmh_strip_rows(const amix_model *m) {
    return m ? m->lmh_strip_rows : 0u;
}
size_t amix_hot_thp_bytes(const amix_model *m) {
    return m ? m->arena.hot_thp_bytes : 0u;
}

/* ---- Vectorized AVX2 RoPE, Parallel AVX2 Wedge Gate, & Vectorized 1-row RMSNorm ---- */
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
#ifdef AMIX_X86_AVX2
    __m256 vsgn = _mm256_set1_ps(sign);
#endif
    for (size_t h = 0u; h < j->H; ++h) {
        float *x1 = row + h * j->dh;
        float *x2 = x1 + half;
        size_t k = 0u;
#ifdef AMIX_X86_AVX2
        for (; k + 8u <= half; k += 8u) {
            __m256 a = _mm256_loadu_ps(x1 + k);
            __m256 b2 = _mm256_loadu_ps(x2 + k);
            __m256 c = _mm256_loadu_ps(ct + k);
            __m256 s = _mm256_mul_ps(_mm256_loadu_ps(st + k), vsgn);
            _mm256_storeu_ps(x1 + k, _mm256_sub_ps(_mm256_mul_ps(a, c), _mm256_mul_ps(b2, s)));
            _mm256_storeu_ps(x2 + k, _mm256_add_ps(_mm256_mul_ps(b2, c), _mm256_mul_ps(a, s)));
        }
#endif
        for (; k < half; ++k) {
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
        for (size_t t = 0u; t < tasks; ++t) rope_apply_task(&j, t);
    }
}

/* Parallel Wedge gate forward/backward (replaces single-threaded scalar loop!) */
typedef struct wedge_gate_job {
    size_t n;
    const float *n1, *g, *a_pre_or_sig, *dctx;
    float *o0, *o1, *o2;
} wedge_gate_job;

static void wedge_gate_fwd_task(void *arg, size_t task) {
    const wedge_gate_job *j = (const wedge_gate_job *)arg;
    size_t lo = task * 4096u;
    size_t hi = (lo + 4096u < j->n) ? (lo + 4096u) : j->n;
    for (size_t i = lo; i < hi; ++i) {
        float x = j->a_pre_or_sig[i];
        float s = (x >= 0.0f) ? (1.0f / (1.0f + expf(-x))) : (expf(x) / (1.0f + expf(x)));
        if (s < 1e-30f) s = 0.0f;
        j->o0[i] = s;
        j->o1[i] = s * j->n1[i] + (1.0f - s) * j->g[i];
    }
}

static void wedge_gate_bwd_task(void *arg, size_t task) {
    const wedge_gate_job *j = (const wedge_gate_job *)arg;
    size_t lo = task * 4096u;
    size_t hi = (lo + 4096u < j->n) ? (lo + 4096u) : j->n;
    size_t i = lo;
#ifdef AMIX_X86_AVX2
    const __m256 vone = _mm256_set1_ps(1.0f);
    const __m256 vcut = _mm256_set1_ps(1e-30f);
    const __m256 vabs = _mm256_castsi256_ps(_mm256_set1_epi32(0x7FFFFFFF));
    for (; i + 8u <= hi; i += 8u) {
        __m256 s = _mm256_loadu_ps(j->a_pre_or_sig + i);
        __m256 oms = _mm256_sub_ps(vone, s);
        __m256 d = _mm256_loadu_ps(j->dctx + i);
        __m256 n1 = _mm256_loadu_ps(j->n1 + i);
        __m256 g = _mm256_loadu_ps(j->g + i);
        __m256 dn1 = _mm256_mul_ps(d, s);
        __m256 dg = _mm256_mul_ps(d, oms);
        __m256 da = _mm256_mul_ps(_mm256_mul_ps(d, _mm256_sub_ps(n1, g)), _mm256_mul_ps(s, oms));
        dn1 = _mm256_and_ps(dn1, _mm256_cmp_ps(_mm256_and_ps(dn1, vabs), vcut, _CMP_GE_OQ));
        dg  = _mm256_and_ps(dg,  _mm256_cmp_ps(_mm256_and_ps(dg,  vabs), vcut, _CMP_GE_OQ));
        da  = _mm256_and_ps(da,  _mm256_cmp_ps(_mm256_and_ps(da,  vabs), vcut, _CMP_GE_OQ));
        _mm256_storeu_ps(j->o0 + i, dn1);
        _mm256_storeu_ps(j->o1 + i, dg);
        _mm256_storeu_ps(j->o2 + i, da);
    }
#endif
    for (; i < hi; ++i) {
        float s = j->a_pre_or_sig[i];
        float oms = 1.0f - s;
        float d = j->dctx[i];
        float dn1 = d * s;
        float dg = d * oms;
        float da = d * (j->n1[i] - j->g[i]) * s * oms;
        if (dn1 > -1e-30f && dn1 < 1e-30f) dn1 = 0.0f;
        if (dg > -1e-30f && dg < 1e-30f) dg = 0.0f;
        if (da > -1e-30f && da < 1e-30f) da = 0.0f;
        j->o0[i] = dn1;
        j->o1[i] = dg;
        j->o2[i] = da;
    }
}

static void wedge_gate_fwd_pool(bcir_tensor_pool *pool, size_t n, const float *n1, const float *g,
                                const float *a_pre, float *a_sig_out, float *ctx_out) {
    wedge_gate_job j = { n, n1, g, a_pre, NULL, a_sig_out, ctx_out, NULL };
    size_t tasks = (n + 4095u) / 4096u;
    if (pool && tasks > 1u) bcir_tensor_pool_run(pool, wedge_gate_fwd_task, &j, tasks);
    else for (size_t t = 0u; t < tasks; ++t) wedge_gate_fwd_task(&j, t);
}

static void wedge_gate_bwd_pool(bcir_tensor_pool *pool, size_t n, const float *n1, const float *g,
                                const float *a_sig, const float *dctx,
                                float *dn1_out, float *dg_out, float *da_pre_out) {
    wedge_gate_job j = { n, n1, g, a_sig, dctx, dn1_out, dg_out, da_pre_out };
    size_t tasks = (n + 4095u) / 4096u;
    if (pool && tasks > 1u) bcir_tensor_pool_run(pool, wedge_gate_bwd_task, &j, tasks);
    else for (size_t t = 0u; t < tasks; ++t) wedge_gate_bwd_task(&j, t);
}

/* ---- Tensor registry helper ---- */
static size_t reg_tensor(amix_model *m, const char *name, size_t rows, size_t cols,
                         int layer, int is_layer_mat, int no_decay, int *idx_out) {
    size_t off = m->n_params;
    int idx = (int)m->n_tensors;
    amix_tensor_info *ti = &m->tensors[m->n_tensors++];
    ti->offset = off;
    ti->rows = rows;
    ti->cols = cols;
    ti->layer = layer;
    ti->is_layer_mat = is_layer_mat;
    ti->no_decay = no_decay;
    snprintf(ti->name, sizeof(ti->name), "%s", name);
    m->n_params += rows * cols;
    if (idx_out) *idx_out = idx;
    return off;
}

static int find_tensor_by_offset(const amix_model *m, size_t offset) {
    for (size_t i = 0u; i < m->n_tensors; ++i) {
        if (m->tensors[i].offset == offset) return (int)i;
    }
    return -1;
}

#define AMIX_MAX_MPK_STATES  64u
#define AMIX_MAX_HEAD_DIM   128u
#define AMIX_MAX_WEDGE_RANK  64u
#define AMIX_MAX_WEDGE_PAIRS ((AMIX_MAX_WEDGE_RANK * (AMIX_MAX_WEDGE_RANK - 1u)) / 2u)

#define AMIX_IS_WEDGE(k) ((k) == AMIX_WEDGE || (k) == AMIX_WEDGE_ONORM || \
                          (k) == AMIX_WEDGE_GNORM || (k) == AMIX_WEDGE_GNORM_T1)
#define AMIX_WEDGE_HAS_ONORM(k) ((k) == AMIX_WEDGE_ONORM || (k) == AMIX_WEDGE_GNORM || \
                                 (k) == AMIX_WEDGE_GNORM_T1)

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
        if (kind > AMIX_WEDGE_GNORM_T1) return 0;
        if (kind == AMIX_GQA && (dh % 2u) != 0u) return 0;
        if (kind == AMIX_MPK && (S == 0u || S > AMIX_MAX_MPK_STATES)) return 0;
        if (AMIX_IS_WEDGE(kind) && (R < 2u || R > AMIX_MAX_WEDGE_RANK)) return 0;
    }
    return 1;
}

static size_t arena_add(size_t cur, size_t n, size_t sz) {
    return cur + align_up((n > 0u ? n : 1u) * sz, 64u);
}

amix_model *amix_create(const amix_spec *spec) {
    if (!amix_validate_dims(spec) || spec->batch == 0u || spec->time == 0u) return NULL;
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
        if (m->pool && !env_flag_set("BCIR_NO_PIN")) {
            (void)bcir_tensor_pool_pin(m->pool);
        }
    }

    size_t V = m->spec.vocab, D = m->spec.width, H = m->spec.heads, HKV = m->spec.kvheads;
    size_t dh = D / H, L = m->spec.layers, FF = m->spec.ff;
    size_t S = m->spec.mpk_states, R = m->spec.wedge_rank, P = (R * (R - 1u)) / 2u;
    size_t F = m->spec.feat_dim;
    size_t maxT = m->spec.time;
    size_t BT = (size_t)m->spec.batch * maxT;
    size_t half = dh / 2u;
    char nm[48];

    /* 1. Register parameter layout */
    m->off_embed = reg_tensor(m, "embed", V, D, -1, 0, 0, NULL);
    if (F > 0u) m->off_feat_proj = reg_tensor(m, "feat_proj", F, D, -1, 0, 0, NULL);
    int has_mpk = 0, has_wedge = 0, has_wedge_onorm = 0;
    for (size_t l = 0u; l < L; ++l) {
        uint32_t kind = m->spec.layer_mixer[l];
        amix_layer_offs *lo = &m->loff[l];
        lo->kind = kind;
        snprintf(nm, sizeof(nm), "L%zu.norm1", l); lo->norm1 = reg_tensor(m, nm, 1u, D, (int)l, 0, 1, NULL);
        if (kind == AMIX_GQA) {
            snprintf(nm, sizeof(nm), "L%zu.wq", l); lo->wq = reg_tensor(m, nm, H * dh, D, (int)l, 1, 0, NULL);
            snprintf(nm, sizeof(nm), "L%zu.wk", l); lo->wk = reg_tensor(m, nm, HKV * dh, D, (int)l, 1, 0, NULL);
            snprintf(nm, sizeof(nm), "L%zu.wv", l); lo->wv = reg_tensor(m, nm, HKV * dh, D, (int)l, 1, 0, NULL);
        } else if (kind == AMIX_MPK) {
            has_mpk = 1;
            snprintf(nm, sizeof(nm), "L%zu.wq", l); lo->wq = reg_tensor(m, nm, H * dh, D, (int)l, 1, 0, NULL);
            snprintf(nm, sizeof(nm), "L%zu.wk", l); lo->wk = reg_tensor(m, nm, H * dh, D, (int)l, 1, 0, NULL);
            snprintf(nm, sizeof(nm), "L%zu.wv", l); lo->wv = reg_tensor(m, nm, H * dh, D, (int)l, 1, 0, NULL);
            snprintf(nm, sizeof(nm), "L%zu.mpk_wr", l); lo->mpk_wr = reg_tensor(m, nm, H, D, (int)l, 1, 0, NULL);
            snprintf(nm, sizeof(nm), "L%zu.mpk_trans", l); lo->mpk_trans = reg_tensor(m, nm, H, S * S, (int)l, 0, 1, NULL);
            snprintf(nm, sizeof(nm), "L%zu.mpk_u", l); lo->mpk_u = reg_tensor(m, nm, H, S * dh, (int)l, 0, 0, NULL);
            snprintf(nm, sizeof(nm), "L%zu.mpk_qn", l); lo->mpk_qn = reg_tensor(m, nm, 1u, H, (int)l, 0, 1, NULL);
            snprintf(nm, sizeof(nm), "L%zu.mpk_p0", l); lo->mpk_p0 = reg_tensor(m, nm, 1u, H, (int)l, 0, 1, NULL);
            snprintf(nm, sizeof(nm), "L%zu.mpk_br", l); lo->mpk_br = reg_tensor(m, nm, 1u, H, (int)l, 0, 1, NULL);
            snprintf(nm, sizeof(nm), "L%zu.o_norm", l); lo->o_norm = reg_tensor(m, nm, 1u, dh, (int)l, 0, 1, NULL);
        } else if (AMIX_IS_WEDGE(kind)) {
            has_wedge = 1;
            snprintf(nm, sizeof(nm), "L%zu.wedge_z", l); lo->wedge_z = reg_tensor(m, nm, R, D, (int)l, 1, 0, NULL);
            snprintf(nm, sizeof(nm), "L%zu.wedge_p", l); lo->wedge_p = reg_tensor(m, nm, D, P, (int)l, 1, 0, NULL);
            snprintf(nm, sizeof(nm), "L%zu.wedge_c", l); lo->wedge_c = reg_tensor(m, nm, D, R, (int)l, 1, 0, NULL);
            snprintf(nm, sizeof(nm), "L%zu.wedge_a", l); lo->wedge_a = reg_tensor(m, nm, D, D, (int)l, 1, 0, NULL);
            snprintf(nm, sizeof(nm), "L%zu.wedge_b", l); lo->wedge_b = reg_tensor(m, nm, D, D, (int)l, 1, 0, NULL);
            if (AMIX_WEDGE_HAS_ONORM(kind)) {
                has_wedge_onorm = 1;
                snprintf(nm, sizeof(nm), "L%zu.o_norm", l); lo->o_norm = reg_tensor(m, nm, 1u, D, (int)l, 0, 1, NULL);
            }
        }
        snprintf(nm, sizeof(nm), "L%zu.wo", l);    lo->wo    = reg_tensor(m, nm, D, D, (int)l, 1, 0, NULL);
        snprintf(nm, sizeof(nm), "L%zu.norm2", l); lo->norm2 = reg_tensor(m, nm, 1u, D, (int)l, 0, 1, NULL);
        snprintf(nm, sizeof(nm), "L%zu.wgate", l); lo->wgate = reg_tensor(m, nm, FF, D, (int)l, 1, 0, NULL);
        snprintf(nm, sizeof(nm), "L%zu.wup", l);   lo->wup   = reg_tensor(m, nm, FF, D, (int)l, 1, 0, NULL);
        snprintf(nm, sizeof(nm), "L%zu.wdown", l); lo->wdown = reg_tensor(m, nm, D, FF, (int)l, 1, 0, NULL);
    }
    m->off_final_norm = reg_tensor(m, "final_norm", 1u, D, -1, 0, 1, NULL);
    m->off_lm_head = m->spec.tied ? m->off_embed : reg_tensor(m, "lm_head", V, D, -1, 0, 0, NULL);

    /* v4 Prepack mode: 0=off, 1=full (<=32 MiB L3-resident), 2=1-layer L3 ring (>32 MiB) */
    int env_pm = env_int_or("BCIR_PREPACK_MODE", -1);
    if (m->spec.mm_mode != 0u || env_flag_set("BCIR_NO_PREPACK") || env_pm == 0) {
        m->use_prepack = 0;
    } else {
        size_t full_pp = 0u;
        full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(V, D), sizeof(float));
        full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(D, V), sizeof(float));
        for (size_t l = 0u; l < L; ++l) {
            uint32_t kind = m->spec.layer_mixer[l];
            if (kind == AMIX_GQA) {
                full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(H * dh, D), sizeof(float));
                full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(HKV * dh, D), sizeof(float));
                full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(HKV * dh, D), sizeof(float));
                full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(D, H * dh), sizeof(float));
                full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(D, HKV * dh), sizeof(float));
                full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(D, HKV * dh), sizeof(float));
            } else if (kind == AMIX_MPK) {
                full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(H * dh, D), sizeof(float));
                full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(H * dh, D), sizeof(float));
                full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(H * dh, D), sizeof(float));
                full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(H, D), sizeof(float));
                full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(D, H * dh), sizeof(float));
                full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(D, H * dh), sizeof(float));
                full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(D, H * dh), sizeof(float));
                full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(D, H), sizeof(float));
            } else {
                full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(R, D), sizeof(float));
                full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(D, P), sizeof(float));
                full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(D, R), sizeof(float));
                full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(D, D), sizeof(float));
                full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(D, D), sizeof(float));
                full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(D, R), sizeof(float));
                full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(P, D), sizeof(float));
                full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(R, D), sizeof(float));
                full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(D, D), sizeof(float));
                full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(D, D), sizeof(float));
            }
            full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(D, D), sizeof(float));
            full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(D, D), sizeof(float));
            full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(FF, D), sizeof(float));
            full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(FF, D), sizeof(float));
            full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(D, FF), sizeof(float));
            full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(D, FF), sizeof(float));
            full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(D, FF), sizeof(float));
            full_pp = arena_add(full_pp, bcir_asm_avx2_pack_b_kblock_floats(FF, D), sizeof(float));
        }
        if (env_pm == 1) m->use_prepack = 1;
        else if (env_pm == 2) m->use_prepack = 2;
        else m->use_prepack = (full_pp <= AMIX_PREPACK_L3_CAP) ? 1 : 2;
    }

    /* v4 NDT-MEM KERN_22 chunked LMH+CE (eliminates [BT, V] logits & d_logits -> -58..250 MiB!) */
    int env_strip = env_int_or("BCIR_LMH_STRIP", -1);
    if (m->use_prepack > 0 && BT >= 512u && !env_flag_set("BCIR_NO_LMH_STRIP") && env_strip != 0) {
        size_t def_strip = (V <= 4096u) ? 384u : 192u;
        m->lmh_strip_rows = (env_strip > 0) ? (size_t)env_strip : def_strip;
        if (m->lmh_strip_rows > BT) m->lmh_strip_rows = BT;
    } else {
        m->lmh_strip_rows = 0u;
    }

    /* 2. Compute exact tiered arena capacity: HOT working band first (<= 64 MiB THP),
     *    COLD saved-activation tape second (MADV_NOHUGEPAGE, zero khugepaged stall!) */
    size_t total = 0u;
    total = arena_add(total, m->n_params, sizeof(float)); /* weights */
    total = arena_add(total, m->n_params, sizeof(float)); /* grads */
    if (m->use_prepack == 1) {
        total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(V, D), sizeof(float));
        total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, V), sizeof(float));
        for (size_t l = 0u; l < L; ++l) {
            uint32_t kind = m->spec.layer_mixer[l];
            if (kind == AMIX_GQA) {
                total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(H * dh, D), sizeof(float));
                total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(HKV * dh, D), sizeof(float));
                total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(HKV * dh, D), sizeof(float));
                total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, H * dh), sizeof(float));
                total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, HKV * dh), sizeof(float));
                total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, HKV * dh), sizeof(float));
            } else if (kind == AMIX_MPK) {
                total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(H * dh, D), sizeof(float));
                total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(H * dh, D), sizeof(float));
                total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(H * dh, D), sizeof(float));
                total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(H, D), sizeof(float));
                total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, H * dh), sizeof(float));
                total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, H * dh), sizeof(float));
                total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, H * dh), sizeof(float));
                total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, H), sizeof(float));
            } else {
                total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(R, D), sizeof(float));
                total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, P), sizeof(float));
                total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, R), sizeof(float));
                total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, D), sizeof(float));
                total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, D), sizeof(float));
                total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, R), sizeof(float));
                total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(P, D), sizeof(float));
                total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(R, D), sizeof(float));
                total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, D), sizeof(float));
                total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, D), sizeof(float));
            }
            total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, D), sizeof(float));
            total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, D), sizeof(float));
            total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(FF, D), sizeof(float));
            total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(FF, D), sizeof(float));
            total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, FF), sizeof(float));
            total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, FF), sizeof(float));
            total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, FF), sizeof(float));
            total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(FF, D), sizeof(float));
        }
    } else if (m->use_prepack == 2) {
        /* 1-layer L3-resident ring: lm_head persistent + ONE layer slot (~8 MiB vs ~94 MiB!) */
        total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(V, D), sizeof(float));
        total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, V), sizeof(float));
        size_t qkv_max_t = bcir_asm_avx2_pack_b_kblock_floats(H * dh, D);
        size_t qkv_max_n = bcir_asm_avx2_pack_b_kblock_floats(D, H * dh);
        total = arena_add(total, qkv_max_t, sizeof(float)); /* wq_t */
        total = arena_add(total, qkv_max_t, sizeof(float)); /* wk_t */
        total = arena_add(total, qkv_max_t, sizeof(float)); /* wv_t */
        total = arena_add(total, qkv_max_n, sizeof(float)); /* wq_n */
        total = arena_add(total, qkv_max_n, sizeof(float)); /* wk_n */
        total = arena_add(total, qkv_max_n, sizeof(float)); /* wv_n */
        if (has_mpk) {
            total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(H, D), sizeof(float));
            total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, H), sizeof(float));
        }
        if (has_wedge) {
            total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(R, D), sizeof(float));
            total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, P), sizeof(float));
            total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, R), sizeof(float));
            total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, D), sizeof(float));
            total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, D), sizeof(float));
            total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, R), sizeof(float));
            total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(P, D), sizeof(float));
            total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(R, D), sizeof(float));
            total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, D), sizeof(float));
            total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, D), sizeof(float));
        }
        total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, D), sizeof(float));
        total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, D), sizeof(float));
        total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(FF, D), sizeof(float));
        total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(FF, D), sizeof(float));
        total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, FF), sizeof(float));
        total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, FF), sizeof(float));
        total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(D, FF), sizeof(float));
        total = arena_add(total, bcir_asm_avx2_pack_b_kblock_floats(FF, D), sizeof(float));
    }
    /* Hot reusable scratch (LMH strip + backward scratch + RoPE) placed inside <=64 MiB THP band! */
    size_t ws_start = total;
    total = arena_add(total, maxT * half, sizeof(float));
    total = arena_add(total, maxT * half, sizeof(float));
    total = arena_add(total, BT * D, sizeof(float)); /* x_pre_final */
    total = arena_add(total, BT * D, sizeof(float)); /* x_final */
    if (m->lmh_strip_rows > 0u) {
        total = arena_add(total, m->lmh_strip_rows * V, sizeof(float)); /* lmh_strip_buf (6 MiB!) */
    } else {
        total = arena_add(total, BT * V, sizeof(float)); /* logits */
        total = arena_add(total, BT * V, sizeof(float)); /* d_logits */
    }
    total = arena_add(total, BT, sizeof(double));
    for (int k = 0; k < 4; ++k) total = arena_add(total, BT * D, sizeof(float));
    for (int k = 0; k < 3; ++k) total = arena_add(total, BT * FF, sizeof(float));
    for (int k = 0; k < 3; ++k) total = arena_add(total, BT * D, sizeof(float));
    total = arena_add(total, BT * H, sizeof(float));
    if (has_mpk || has_wedge_onorm) total = arena_add(total, BT * D, sizeof(float));
    if (has_mpk) {
        total = arena_add(total, BT * H, sizeof(float));
        m->mpk_ws_doubles = bcir_asm_avx2_mpk_scan_ws_doubles(m->spec.batch, maxT, H, S, dh);
        total = arena_add(total, m->mpk_ws_doubles, sizeof(double));
    }
    if (has_wedge) {
        total = arena_add(total, BT * D, sizeof(float));
        total = arena_add(total, BT * D, sizeof(float));
        total = arena_add(total, BT * P, sizeof(float));
        total = arena_add(total, BT * R, sizeof(float));
        total = arena_add(total, BT * R, sizeof(float));
    }
    if (F > 0u) {
        total = arena_add(total, V * F, sizeof(float));
        total = arena_add(total, V * D, sizeof(float));
        total = arena_add(total, V * D, sizeof(float));
    }
    size_t hot_bytes = total; /* Everything above lives in the <= 64 MiB 2 MiB THP hot band! */

    /* Cold band (MADV_NOHUGEPAGE): optimizer states (swept 1x/step) + saved layer activation tape */
    size_t opt_start = total;
    if (m->spec.use_f16c_adamw) {
        size_t total_blks = 0u;
        for (size_t ti = 0u; ti < m->n_tensors; ++ti) {
            total_blks += bcir_asm_f16c_blocks(m->tensors[ti].rows * m->tensors[ti].cols);
        }
        m->f16_nblocks = total_blks;
        total = arena_add(total, m->n_params, sizeof(uint16_t));
        total = arena_add(total, m->f16_nblocks, sizeof(float));
        total = arena_add(total, m->n_params, sizeof(uint16_t));
        total = arena_add(total, m->f16_nblocks, sizeof(float));
    } else {
        total = arena_add(total, m->n_params, sizeof(float));
        total = arena_add(total, m->n_params, sizeof(float));
    }
    size_t opt_bytes = total - opt_start;
    for (size_t l = 0u; l < L; ++l) {
        total = arena_add(total, BT * D, sizeof(float)) * 1u;
        for (int k = 0; k < 4; ++k) total = arena_add(total, BT * D, sizeof(float));
        for (int k = 0; k < 3; ++k) total = arena_add(total, BT * FF, sizeof(float));
        uint32_t kind = m->spec.layer_mixer[l];
        if (kind == AMIX_GQA) {
            total = arena_add(total, BT * H * dh, sizeof(float));
            total = arena_add(total, BT * HKV * dh, sizeof(float));
            total = arena_add(total, BT * HKV * dh, sizeof(float));
            total = arena_add(total, (size_t)m->spec.batch * H * maxT, sizeof(float));
        } else if (kind == AMIX_MPK) {
            total = arena_add(total, BT * H * dh, sizeof(float));
            total = arena_add(total, BT * H * dh, sizeof(float));
            total = arena_add(total, BT * H * dh, sizeof(float));
            total = arena_add(total, BT * H, sizeof(float));
            total = arena_add(total, BT * H * dh, sizeof(float));
        } else {
            total = arena_add(total, BT * R, sizeof(float));
            total = arena_add(total, BT * R, sizeof(float));
            total = arena_add(total, BT * P, sizeof(float));
            total = arena_add(total, BT * R, sizeof(float));
            total = arena_add(total, BT * D, sizeof(float));
            total = arena_add(total, BT * D, sizeof(float));
            if (AMIX_WEDGE_HAS_ONORM(kind)) total = arena_add(total, BT * D, sizeof(float));
        }
    }
    m->workspace_bytes = (total - ws_start) - opt_bytes;

    if (amix_arena_init_tiered(&m->arena, total + 4096u, hot_bytes) != 0) {
        amix_destroy(m);
        return NULL;
    }

    /* 3. Carve pointers in exact hot-first -> cold-second order */
    m->weights = (float *)amix_arena_alloc(&m->arena, m->n_params * sizeof(float));
    m->grads   = (float *)amix_arena_alloc(&m->arena, m->n_params * sizeof(float));
    m->b1_pow = 1.0; m->b2_pow = 1.0;

    if (m->use_prepack == 1) {
        m->lpack = (amix_layer_prepack *)calloc(L, sizeof(amix_layer_prepack));
        m->lm_head_t = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(V, D) * sizeof(float));
        m->lm_head_n = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, V) * sizeof(float));
        for (size_t l = 0u; l < L; ++l) {
            uint32_t kind = m->spec.layer_mixer[l];
            amix_layer_prepack *lp = &m->lpack[l];
            if (kind == AMIX_GQA) {
                lp->wq_t = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(H * dh, D) * sizeof(float));
                lp->wk_t = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(HKV * dh, D) * sizeof(float));
                lp->wv_t = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(HKV * dh, D) * sizeof(float));
                lp->wq_n = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, H * dh) * sizeof(float));
                lp->wk_n = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, HKV * dh) * sizeof(float));
                lp->wv_n = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, HKV * dh) * sizeof(float));
            } else if (kind == AMIX_MPK) {
                lp->wq_t = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(H * dh, D) * sizeof(float));
                lp->wk_t = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(H * dh, D) * sizeof(float));
                lp->wv_t = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(H * dh, D) * sizeof(float));
                lp->mpk_wr_t = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(H, D) * sizeof(float));
                lp->wq_n = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, H * dh) * sizeof(float));
                lp->wk_n = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, H * dh) * sizeof(float));
                lp->wv_n = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, H * dh) * sizeof(float));
                lp->mpk_wr_n = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, H) * sizeof(float));
            } else {
                lp->wz_t = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(R, D) * sizeof(float));
                lp->wp_t = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, P) * sizeof(float));
                lp->wc_t = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, R) * sizeof(float));
                lp->wa_t = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, D) * sizeof(float));
                lp->wb_t = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, D) * sizeof(float));
                lp->wz_n = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, R) * sizeof(float));
                lp->wp_n = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(P, D) * sizeof(float));
                lp->wc_n = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(R, D) * sizeof(float));
                lp->wa_n = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, D) * sizeof(float));
                lp->wb_n = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, D) * sizeof(float));
            }
            lp->wo_t    = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, D) * sizeof(float));
            lp->wo_n    = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, D) * sizeof(float));
            lp->wgate_t = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(FF, D) * sizeof(float));
            lp->wup_t   = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(FF, D) * sizeof(float));
            lp->wgate_n = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, FF) * sizeof(float));
            lp->wup_n   = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, FF) * sizeof(float));
            lp->wdown_t = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, FF) * sizeof(float));
            lp->wdown_n = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(FF, D) * sizeof(float));
        }
    } else if (m->use_prepack == 2) {
        amix_layer_prepack *lp = &m->ring_pack;
        m->lm_head_t = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(V, D) * sizeof(float));
        m->lm_head_n = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, V) * sizeof(float));
        size_t qkv_max_t = bcir_asm_avx2_pack_b_kblock_floats(H * dh, D);
        size_t qkv_max_n = bcir_asm_avx2_pack_b_kblock_floats(D, H * dh);
        lp->wq_t = (float *)amix_arena_alloc(&m->arena, qkv_max_t * sizeof(float));
        lp->wk_t = (float *)amix_arena_alloc(&m->arena, qkv_max_t * sizeof(float));
        lp->wv_t = (float *)amix_arena_alloc(&m->arena, qkv_max_t * sizeof(float));
        lp->wq_n = (float *)amix_arena_alloc(&m->arena, qkv_max_n * sizeof(float));
        lp->wk_n = (float *)amix_arena_alloc(&m->arena, qkv_max_n * sizeof(float));
        lp->wv_n = (float *)amix_arena_alloc(&m->arena, qkv_max_n * sizeof(float));
        if (has_mpk) {
            lp->mpk_wr_t = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(H, D) * sizeof(float));
            lp->mpk_wr_n = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, H) * sizeof(float));
        }
        if (has_wedge) {
            lp->wz_t = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(R, D) * sizeof(float));
            lp->wp_t = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, P) * sizeof(float));
            lp->wc_t = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, R) * sizeof(float));
            lp->wa_t = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, D) * sizeof(float));
            lp->wb_t = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, D) * sizeof(float));
            lp->wz_n = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, R) * sizeof(float));
            lp->wp_n = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(P, D) * sizeof(float));
            lp->wc_n = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(R, D) * sizeof(float));
            lp->wa_n = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, D) * sizeof(float));
            lp->wb_n = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, D) * sizeof(float));
        }
        lp->wo_t    = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, D) * sizeof(float));
        lp->wo_n    = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, D) * sizeof(float));
        lp->wgate_t = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(FF, D) * sizeof(float));
        lp->wup_t   = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(FF, D) * sizeof(float));
        lp->wgate_n = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, FF) * sizeof(float));
        lp->wup_n   = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, FF) * sizeof(float));
        lp->wdown_t = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(D, FF) * sizeof(float));
        lp->wdown_n = (float *)amix_arena_alloc(&m->arena, bcir_asm_avx2_pack_b_kblock_floats(FF, D) * sizeof(float));
    }

    /* Hot scratch buffers (inside <=64 MiB THP band) */
    m->rope_cos = (float *)amix_arena_alloc(&m->arena, maxT * half * sizeof(float));
    m->rope_sin = (float *)amix_arena_alloc(&m->arena, maxT * half * sizeof(float));
    for (size_t t = 0u; t < maxT; ++t) {
        for (size_t k = 0u; k < half; ++k) {
            double ang = (double)t * pow(m->spec.rope_base, -2.0 * (double)k / (double)dh);
            m->rope_cos[t * half + k] = (float)cos(ang);
            m->rope_sin[t * half + k] = (float)sin(ang);
        }
    }
    m->x_pre_final = (float *)amix_arena_alloc(&m->arena, BT * D * sizeof(float));
    m->x_final     = (float *)amix_arena_alloc(&m->arena, BT * D * sizeof(float));
    if (m->lmh_strip_rows > 0u) {
        m->lmh_strip_buf = (float *)amix_arena_alloc(&m->arena, m->lmh_strip_rows * V * sizeof(float));
    } else {
        m->logits      = (float *)amix_arena_alloc(&m->arena, BT * V * sizeof(float));
        m->d_logits    = (float *)amix_arena_alloc(&m->arena, BT * V * sizeof(float));
    }
    m->ce_row_ws   = (double *)amix_arena_alloc(&m->arena, BT * sizeof(double));
    m->dx          = (float *)amix_arena_alloc(&m->arena, BT * D * sizeof(float));
    m->dn1         = (float *)amix_arena_alloc(&m->arena, BT * D * sizeof(float));
    m->dn2         = (float *)amix_arena_alloc(&m->arena, BT * D * sizeof(float));
    m->dctx        = (float *)amix_arena_alloc(&m->arena, BT * D * sizeof(float));
    m->dh_buf      = (float *)amix_arena_alloc(&m->arena, BT * FF * sizeof(float));
    m->dgate_buf   = (float *)amix_arena_alloc(&m->arena, BT * FF * sizeof(float));
    m->dup_buf     = (float *)amix_arena_alloc(&m->arena, BT * FF * sizeof(float));
    m->dq_buf      = (float *)amix_arena_alloc(&m->arena, BT * D * sizeof(float));
    m->dk_buf      = (float *)amix_arena_alloc(&m->arena, BT * D * sizeof(float));
    m->dv_buf      = (float *)amix_arena_alloc(&m->arena, BT * D * sizeof(float));
    m->rms_inv_ws  = (float *)amix_arena_alloc(&m->arena, BT * H * sizeof(float));
    if (has_mpk || has_wedge_onorm) m->dyraw_buf = (float *)amix_arena_alloc(&m->arena, BT * D * sizeof(float));
    if (has_mpk) {
        m->drpre_buf = (float *)amix_arena_alloc(&m->arena, BT * H * sizeof(float));
        m->mpk_ws    = (double *)amix_arena_alloc(&m->arena, m->mpk_ws_doubles * sizeof(double));
    }
    if (has_wedge) {
        m->dg_buf    = (float *)amix_arena_alloc(&m->arena, BT * D * sizeof(float));
        m->dapre_buf = (float *)amix_arena_alloc(&m->arena, BT * D * sizeof(float));
        m->dp_buf    = (float *)amix_arena_alloc(&m->arena, BT * P * sizeof(float));
        m->dc_buf    = (float *)amix_arena_alloc(&m->arena, BT * R * sizeof(float));
        m->dz_buf    = (float *)amix_arena_alloc(&m->arena, BT * R * sizeof(float));
    }
    if (F > 0u) {
        m->vocab_feats = (float *)amix_arena_alloc(&m->arena, V * F * sizeof(float));
        m->feat_emb    = (float *)amix_arena_alloc(&m->arena, V * D * sizeof(float));
        m->d_feat_emb  = (float *)amix_arena_alloc(&m->arena, V * D * sizeof(float));
    }

    /* Cold band: optimizer states + saved activation tape */
    if (m->spec.use_f16c_adamw) {
        m->m1_f16 = (uint16_t *)amix_arena_alloc(&m->arena, m->n_params * sizeof(uint16_t));
        m->m1_sc  = (float *)amix_arena_alloc(&m->arena, m->f16_nblocks * sizeof(float));
        m->m2_f16 = (uint16_t *)amix_arena_alloc(&m->arena, m->n_params * sizeof(uint16_t));
        m->m2_sc  = (float *)amix_arena_alloc(&m->arena, m->f16_nblocks * sizeof(float));
    } else {
        m->m1_f32 = (float *)amix_arena_alloc(&m->arena, m->n_params * sizeof(float));
        m->m2_f32 = (float *)amix_arena_alloc(&m->arena, m->n_params * sizeof(float));
    }

    m->acts = (amix_layer_acts *)calloc(L, sizeof(amix_layer_acts));
    for (size_t l = 0u; l < L; ++l) {
        amix_layer_acts *a = &m->acts[l];
        a->x_in  = (float *)amix_arena_alloc(&m->arena, BT * D * sizeof(float));
        a->n1    = (float *)amix_arena_alloc(&m->arena, BT * D * sizeof(float));
        a->ctx   = (float *)amix_arena_alloc(&m->arena, BT * D * sizeof(float));
        a->x_mid = (float *)amix_arena_alloc(&m->arena, BT * D * sizeof(float));
        a->n2    = (float *)amix_arena_alloc(&m->arena, BT * D * sizeof(float));
        a->gate  = (float *)amix_arena_alloc(&m->arena, BT * FF * sizeof(float));
        a->up    = (float *)amix_arena_alloc(&m->arena, BT * FF * sizeof(float));
        a->h     = (float *)amix_arena_alloc(&m->arena, BT * FF * sizeof(float));
        uint32_t kind = m->spec.layer_mixer[l];
        if (kind == AMIX_GQA) {
            a->q   = (float *)amix_arena_alloc(&m->arena, BT * H * dh * sizeof(float));
            a->k   = (float *)amix_arena_alloc(&m->arena, BT * HKV * dh * sizeof(float));
            a->v   = (float *)amix_arena_alloc(&m->arena, BT * HKV * dh * sizeof(float));
            a->lse = (float *)amix_arena_alloc(&m->arena, (size_t)m->spec.batch * H * maxT * sizeof(float));
        } else if (kind == AMIX_MPK) {
            a->q     = (float *)amix_arena_alloc(&m->arena, BT * H * dh * sizeof(float));
            a->k     = (float *)amix_arena_alloc(&m->arena, BT * H * dh * sizeof(float));
            a->v     = (float *)amix_arena_alloc(&m->arena, BT * H * dh * sizeof(float));
            a->rpre  = (float *)amix_arena_alloc(&m->arena, BT * H * sizeof(float));
            a->y_raw = (float *)amix_arena_alloc(&m->arena, BT * H * dh * sizeof(float));
        } else {
            a->wz     = (float *)amix_arena_alloc(&m->arena, BT * R * sizeof(float));
            a->wv     = (float *)amix_arena_alloc(&m->arena, BT * R * sizeof(float));
            a->wp     = (float *)amix_arena_alloc(&m->arena, BT * P * sizeof(float));
            a->wc     = (float *)amix_arena_alloc(&m->arena, BT * R * sizeof(float));
            a->wg     = (float *)amix_arena_alloc(&m->arena, BT * D * sizeof(float));
            a->wa_sig = (float *)amix_arena_alloc(&m->arena, BT * D * sizeof(float));
            if (AMIX_WEDGE_HAS_ONORM(kind)) {
                a->y_raw = (float *)amix_arena_alloc(&m->arena, BT * D * sizeof(float));
            }
        }
    }

    /* 4. Deterministic mup_v1 weight init */
    amix_rng rng = { m->spec.seed ^ 0xA5A55A5AF00DBABEULL, 0, 0.0 };
    double base_std = 0.02;
    double res_scale = 1.0 / sqrt(2.0 * (double)L);
    for (size_t ti = 0u; ti < m->n_tensors; ++ti) {
        const amix_tensor_info *t = &m->tensors[ti];
        float *w = m->weights + t->offset;
        size_t n = t->rows * t->cols;
        if (strstr(t->name, "norm") != NULL) {
            for (size_t i = 0u; i < n; ++i) w[i] = 1.0f;
        } else if (strstr(t->name, ".mpk_trans") != NULL) {
            for (size_t i = 0u; i < n; ++i) w[i] = 0.0f;
            for (size_t h = 0u; h < H; ++h)
                for (size_t s = 0u; s < S; ++s) w[h * S * S + s * S + s] = 1.5f;
        } else if (strstr(t->name, ".mpk_qn") != NULL) {
            for (size_t i = 0u; i < n; ++i) w[i] = -4.0f;
        } else if (strstr(t->name, ".mpk_p0") != NULL) {
            for (size_t i = 0u; i < n; ++i) w[i] = -0.5f;
        } else if (strstr(t->name, ".mpk_br") != NULL) {
            for (size_t i = 0u; i < n; ++i) w[i] = -1.0f;
        } else if (strcmp(t->name, "feat_proj") == 0) {
            for (size_t i = 0u; i < n; ++i) w[i] = rng_normal(&rng, 0.01);
        } else if (strstr(t->name, ".wo") != NULL || strstr(t->name, ".wdown") != NULL) {
            double sd = base_std * res_scale;
            for (size_t i = 0u; i < n; ++i) w[i] = rng_normal(&rng, sd);
        } else {
            double sd = (t->is_layer_mat && t->cols > 0u) ? (1.0 / sqrt((double)t->cols)) * 0.35 : base_std;
            if (sd > base_std) sd = base_std;
            for (size_t i = 0u; i < n; ++i) w[i] = rng_normal(&rng, sd);
        }
    }
    m->prepack_valid = 0;
    return m;
}

void amix_destroy(amix_model *m) {
    if (m == NULL) return;
    if (m->pool != NULL) bcir_tensor_pool_stop(m->pool);
    free(m->pool_mem);
    free(m->acts);
    free(m->lpack);
    amix_arena_destroy(&m->arena);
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
float *amix_weights_ptr(amix_model *m) {
    if (m) m->prepack_valid = 0; /* conservative: caller may mutate weights directly */
    return m ? m->weights : NULL;
}
float *amix_grads_ptr(amix_model *m) {
    if (m) m->dw_sq_valid = 0; /* conservative: caller may mutate grads directly */
    return m ? m->grads : NULL;
}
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

/* ---- Forward Pass (KERN_20 Prepacked + Fused QKV/SwiGLU/Residual + KERN_16 v3) ---- */
static int amix_forward_internal(amix_model *m, const uint32_t *tokens, uint32_t B, uint32_t T,
                                 float *logits_dst) {
    if (!m || !tokens || B == 0u || T == 0u || B > m->spec.batch || T > m->spec.time) return -1;
    if (m->use_prepack && !m->prepack_valid) amix_refresh_prepack(m);

    size_t V = m->spec.vocab, D = m->spec.width, H = m->spec.heads, HKV = m->spec.kvheads;
    size_t dh = D / H, L = m->spec.layers, FF = m->spec.ff;
    size_t S = m->spec.mpk_states, R = m->spec.wedge_rank, P = (R * (R - 1u)) / 2u;
    size_t BT = (size_t)B * (size_t)T;
    float eps = (float)m->spec.rms_eps;
    float scale = 1.0f / sqrtf((float)dh);
    const float *W = m->weights;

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

    for (size_t l = 0u; l < L; ++l) {
        const amix_layer_offs *lo = &m->loff[l];
        const amix_layer_prepack *lp = NULL;
        if (m->use_prepack == 1) {
            lp = &m->lpack[l];
        } else if (m->use_prepack == 2) {
            amix_pack_layer_fwd(m, l, &m->ring_pack);
            lp = &m->ring_pack;
        }
        amix_layer_acts *a = &m->acts[l];
        float *x_next = (l + 1u < L) ? m->acts[l + 1u].x_in : m->x_pre_final;

        bcir_asm_avx2_rmsnorm_fwd_pool(m->pool, BT, D, eps, a->x_in, W + lo->norm1, a->n1);

        if (lo->kind == AMIX_GQA) {
            if (lp) {
                bcir_asm_avx2_qkv_prepacked_fwd_pool(m->pool, BT, D, H * dh, HKV * dh, HKV * dh,
                                                     a->n1, lp->wq_t, lp->wk_t, lp->wv_t,
                                                     a->q, a->k, a->v);
            } else {
                amix_mm(m, 0, 1, BT, H * dh, D, 1.0f, a->n1, W + lo->wq, 0.0f, a->q);
                amix_mm(m, 0, 1, BT, HKV * dh, D, 1.0f, a->n1, W + lo->wk, 0.0f, a->k);
                amix_mm(m, 0, 1, BT, HKV * dh, D, 1.0f, a->n1, W + lo->wv, 0.0f, a->v);
            }
            amix_rope_inplace(m, a->q, B, T, H, dh, 0);
            amix_rope_inplace(m, a->k, B, T, HKV, dh, 0);
            bcir_asm_avx2_flash_gqa_fwd_pool(m->pool, B, T, H, HKV, dh, scale,
                                             a->q, a->k, a->v, a->ctx, a->lse);
        } else if (lo->kind == AMIX_MPK) {
            if (lp) {
                bcir_asm_avx2_qkv_prepacked_fwd_pool(m->pool, BT, D, H * dh, H * dh, H * dh,
                                                     a->n1, lp->wq_t, lp->wk_t, lp->wv_t,
                                                     a->q, a->k, a->v);
                bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, H, D, 1.0f, a->n1, lp->mpk_wr_t, 0.0f, a->rpre);
            } else {
                amix_mm(m, 0, 1, BT, H * dh, D, 1.0f, a->n1, W + lo->wq, 0.0f, a->q);
                amix_mm(m, 0, 1, BT, H * dh, D, 1.0f, a->n1, W + lo->wk, 0.0f, a->k);
                amix_mm(m, 0, 1, BT, H * dh, D, 1.0f, a->n1, W + lo->wv, 0.0f, a->v);
                amix_mm(m, 0, 1, BT, H, D, 1.0f, a->n1, W + lo->mpk_wr, 0.0f, a->rpre);
            }
            bcir_asm_avx2_mpk_scan_fwd_pool(m->pool, B, T, H, S, dh,
                                            a->q, a->k, a->v, a->rpre,
                                            W + lo->mpk_trans, W + lo->mpk_u,
                                            W + lo->mpk_qn, W + lo->mpk_p0, W + lo->mpk_br,
                                            a->y_raw, m->mpk_ws);
            bcir_asm_avx2_rmsnorm_fwd_pool(m->pool, BT * H, dh, eps, a->y_raw, W + lo->o_norm, a->ctx);
        } else if (AMIX_IS_WEDGE(lo->kind)) {
            if (lp) {
                bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, R, D, 1.0f, a->n1, lp->wz_t, 0.0f, a->wz);
                bcir_asm_avx2_wedge_fwd_pool(m->pool, B, T, R, a->wz, a->wv, a->wp, a->wc);
                bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, D, P, 1.0f, a->wp, lp->wp_t, 0.0f, a->wg);
                bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, D, R, 1.0f, a->wc, lp->wc_t, 1.0f, a->wg);
            } else {
                amix_mm(m, 0, 1, BT, R, D, 1.0f, a->n1, W + lo->wedge_z, 0.0f, a->wz);
                bcir_asm_avx2_wedge_fwd_pool(m->pool, B, T, R, a->wz, a->wv, a->wp, a->wc);
                amix_mm(m, 0, 1, BT, D, P, 1.0f, a->wp, W + lo->wedge_p, 0.0f, a->wg);
                amix_mm(m, 0, 1, BT, D, R, 1.0f, a->wc, W + lo->wedge_c, 1.0f, a->wg);
            }
            const float *g_in = a->wg;
            if (lo->kind == AMIX_WEDGE_GNORM || lo->kind == AMIX_WEDGE_GNORM_T1) {
                bcir_asm_avx2_rmsnorm_fwd_pool(m->pool, BT, D, eps, a->wg, W + lo->o_norm, a->y_raw);
                if (lo->kind == AMIX_WEDGE_GNORM_T1) {
                    for (size_t b = 0u; b < B; ++b) memset(a->y_raw + (b * T) * D, 0, D * sizeof(float));
                }
                g_in = a->y_raw;
            }
            if (lp) {
                bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, D, D, 1.0f, a->n1, lp->wa_t, 0.0f, m->dapre_buf);
                bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, D, D, 1.0f, g_in,  lp->wb_t, 1.0f, m->dapre_buf);
            } else {
                amix_mm(m, 0, 1, BT, D, D, 1.0f, a->n1, W + lo->wedge_a, 0.0f, m->dapre_buf);
                amix_mm(m, 0, 1, BT, D, D, 1.0f, g_in,  W + lo->wedge_b, 1.0f, m->dapre_buf);
            }
            if (lo->kind == AMIX_WEDGE_ONORM) {
                wedge_gate_fwd_pool(m->pool, BT * D, a->n1, g_in, m->dapre_buf, a->wa_sig, a->y_raw);
                bcir_asm_avx2_rmsnorm_fwd_pool(m->pool, BT, D, eps, a->y_raw, W + lo->o_norm, a->ctx);
            } else {
                wedge_gate_fwd_pool(m->pool, BT * D, a->n1, g_in, m->dapre_buf, a->wa_sig, a->ctx);
            }
        }

        if (lp) {
            /* Epilogue-fused Residual-Add (ZERO [BT, D] memcpy!) */
            bcir_asm_avx2_mm_kblock_prepacked_res_add_pool(m->pool, 0, BT, D, D, 1.0f,
                                                           a->ctx, lp->wo_t, a->x_in, a->x_mid);
            bcir_asm_avx2_rmsnorm_fwd_pool(m->pool, BT, D, eps, a->x_mid, W + lo->norm2, a->n2);
            bcir_asm_avx2_fused_swiglu_proj_prepacked_fwd_pool(m->pool, BT, D, FF, a->n2,
                                                               lp->wgate_t, lp->wup_t,
                                                               a->gate, a->up, a->h);
            bcir_asm_avx2_mm_kblock_prepacked_res_add_pool(m->pool, 0, BT, D, FF, 1.0f,
                                                           a->h, lp->wdown_t, a->x_mid, x_next);
        } else {
            memcpy(a->x_mid, a->x_in, BT * D * sizeof(float));
            amix_mm(m, 0, 1, BT, D, D, 1.0f, a->ctx, W + lo->wo, 1.0f, a->x_mid);
            bcir_asm_avx2_rmsnorm_fwd_pool(m->pool, BT, D, eps, a->x_mid, W + lo->norm2, a->n2);
            bcir_asm_avx2_fused_swiglu_proj_fwd_pool(m->pool, BT, D, FF, a->n2,
                                                     W + lo->wgate, W + lo->wup,
                                                     a->gate, a->up, a->h);
            memcpy(x_next, a->x_mid, BT * D * sizeof(float));
            amix_mm(m, 0, 1, BT, D, FF, 1.0f, a->h, W + lo->wdown, 1.0f, x_next);
        }
    }

    bcir_asm_avx2_rmsnorm_fwd_pool(m->pool, BT, D, eps, m->x_pre_final, W + m->off_final_norm, m->x_final);
    if (logits_dst != NULL) {
        if (m->use_prepack) {
            bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, V, D, 1.0f, m->x_final, m->lm_head_t, 0.0f, logits_dst);
        } else {
            amix_mm(m, 0, 1, BT, V, D, 1.0f, m->x_final, W + m->off_lm_head, 0.0f, logits_dst);
        }
    }
    return 0;
}

int amix_forward(amix_model *m, const uint32_t *tokens, uint32_t B, uint32_t T, float *logits_out) {
    if (!logits_out) return -1;
    return amix_forward_internal(m, tokens, B, T, logits_out);
}

int amix_loss_backward(amix_model *m, const uint32_t *tokens, const uint32_t *targets,
                       uint32_t B, uint32_t T, double *loss_out) {
    if (!m || !tokens || !targets || B == 0u || T == 0u || B > m->spec.batch || T > m->spec.time) return -1;
    int use_strip = (m->lmh_strip_rows > 0u && m->lmh_strip_buf != NULL && m->use_prepack > 0);
    int rc = amix_forward_internal(m, tokens, B, T, use_strip ? NULL : m->logits);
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
    memset(m->tensor_sq_done, 0, m->n_tensors);
    m->dw_sq_acc = 0.0;
    m->dw_sq_valid = (m->spec.mm_mode == 0u) ? 1 : 0;

    int lm_tid = m->spec.tied ? -1 : find_tensor_by_offset(m, m->off_lm_head);
    if (use_strip) {
        /* 1+2. KERN_22 NDT-MEM L3-pinned chunked LM_Head + in-place CE + dH + dW + ||dW||^2! */
        double lm_sq = 0.0;
        double loss = bcir_asm_avx2_lmh_ce_strip_pool(
            m->pool, BT, D, V, m->lmh_strip_rows,
            m->x_final, m->lm_head_t, m->lm_head_n, targets,
            m->lmh_strip_buf, m->ce_row_ws,
            m->dctx, G + m->off_lm_head, (lm_tid >= 0) ? &lm_sq : NULL);
        if (loss_out != NULL) *loss_out = loss;
        if (lm_tid >= 0 && m->spec.mm_mode == 0u) {
            m->dw_sq_acc += lm_sq;
            m->tensor_sq_done[lm_tid] = 1u;
        }
    } else {
        /* 1. Single-pass AVX2+FMA CE Loss & d_logits (KERN_13) */
        double loss = bcir_asm_avx2_ce_loss_pool(m->pool, BT, V, m->logits, targets,
                                                 m->d_logits, m->ce_row_ws);
        if (loss_out != NULL) *loss_out = loss;

        /* 2. LM Head backward */
        amix_mm_dw(m, 1, 0, V, D, BT, 1.0f, m->d_logits, m->x_final, 1.0f, G + m->off_lm_head, lm_tid);
        if (m->use_prepack) {
            bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, D, V, 1.0f, m->d_logits, m->lm_head_n, 0.0f, m->dctx);
        } else {
            amix_mm(m, 0, 0, BT, D, V, 1.0f, m->d_logits, W + m->off_lm_head, 0.0f, m->dctx);
        }
    }
    bcir_asm_avx2_rmsnorm_bwd_pool(m->pool, BT, D, eps, m->x_pre_final, W + m->off_final_norm,
                                   m->dctx, m->dx, G + m->off_final_norm, m->rms_inv_ws,
                                   BCIR_TENSOR_RMSB_FIRST);

    /* 3. Layers backward */
    for (size_t ll = L; ll > 0u; --ll) {
        size_t l = ll - 1u;
        const amix_layer_offs *lo = &m->loff[l];
        const amix_layer_prepack *lp = NULL;
        if (m->use_prepack == 1) {
            lp = &m->lpack[l];
        } else if (m->use_prepack == 2) {
            amix_pack_layer_bwd(m, l, &m->ring_pack);
            lp = &m->ring_pack;
        }
        const amix_layer_acts *a = &m->acts[l];

        /* FFN backward */
        amix_mm_dw(m, 1, 0, D, FF, BT, 1.0f, m->dx, a->h, 1.0f, G + lo->wdown, find_tensor_by_offset(m, lo->wdown));
        if (lp) {
            bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, FF, D, 1.0f, m->dx, lp->wdown_n, 0.0f, m->dh_buf);
        } else {
            amix_mm(m, 0, 0, BT, FF, D, 1.0f, m->dx, W + lo->wdown, 0.0f, m->dh_buf);
        }
        bcir_asm_avx2_swiglu_bwd_pool(m->pool, BT * FF, a->gate, a->up, m->dh_buf,
                                      m->dgate_buf, m->dup_buf);
        amix_mm_dw(m, 1, 0, FF, D, BT, 1.0f, m->dgate_buf, a->n2, 1.0f, G + lo->wgate, find_tensor_by_offset(m, lo->wgate));
        amix_mm_dw(m, 1, 0, FF, D, BT, 1.0f, m->dup_buf,   a->n2, 1.0f, G + lo->wup,   find_tensor_by_offset(m, lo->wup));
        if (lp) {
            bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, D, FF, 1.0f, m->dgate_buf, lp->wgate_n, 0.0f, m->dn2);
            bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, D, FF, 1.0f, m->dup_buf,   lp->wup_n,   1.0f, m->dn2);
        } else {
            amix_mm(m, 0, 0, BT, D, FF, 1.0f, m->dgate_buf, W + lo->wgate, 0.0f, m->dn2);
            amix_mm(m, 0, 0, BT, D, FF, 1.0f, m->dup_buf,   W + lo->wup,   1.0f, m->dn2);
        }
        bcir_asm_avx2_rmsnorm_bwd_pool(m->pool, BT, D, eps, a->x_mid, W + lo->norm2,
                                       m->dn2, m->dx, G + lo->norm2, m->rms_inv_ws,
                                       BCIR_TENSOR_RMSB_FIRST | BCIR_TENSOR_RMSB_ADD);

        /* Mixer output projection backward */
        amix_mm_dw(m, 1, 0, D, D, BT, 1.0f, m->dx, a->ctx, 1.0f, G + lo->wo, find_tensor_by_offset(m, lo->wo));
        if (lp) {
            bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, D, D, 1.0f, m->dx, lp->wo_n, 0.0f, m->dctx);
        } else {
            amix_mm(m, 0, 0, BT, D, D, 1.0f, m->dx, W + lo->wo, 0.0f, m->dctx);
        }

        if (lo->kind == AMIX_GQA) {
            bcir_asm_avx2_flash_gqa_bwd_pool(m->pool, B, T, H, HKV, dh, scale,
                                             a->q, a->k, a->v, a->ctx, a->lse, m->dctx,
                                             m->dq_buf, m->dk_buf, m->dv_buf);
            amix_rope_inplace(m, m->dq_buf, B, T, H, dh, 1);
            amix_rope_inplace(m, m->dk_buf, B, T, HKV, dh, 1);
            amix_mm_dw(m, 1, 0, H * dh,   D, BT, 1.0f, m->dq_buf, a->n1, 1.0f, G + lo->wq, find_tensor_by_offset(m, lo->wq));
            amix_mm_dw(m, 1, 0, HKV * dh, D, BT, 1.0f, m->dk_buf, a->n1, 1.0f, G + lo->wk, find_tensor_by_offset(m, lo->wk));
            amix_mm_dw(m, 1, 0, HKV * dh, D, BT, 1.0f, m->dv_buf, a->n1, 1.0f, G + lo->wv, find_tensor_by_offset(m, lo->wv));
            if (lp) {
                bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, D, H * dh,   1.0f, m->dq_buf, lp->wq_n, 0.0f, m->dn1);
                bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, D, HKV * dh, 1.0f, m->dk_buf, lp->wk_n, 1.0f, m->dn1);
                bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, D, HKV * dh, 1.0f, m->dv_buf, lp->wv_n, 1.0f, m->dn1);
            } else {
                amix_mm(m, 0, 0, BT, D, H * dh,   1.0f, m->dq_buf, W + lo->wq, 0.0f, m->dn1);
                amix_mm(m, 0, 0, BT, D, HKV * dh, 1.0f, m->dk_buf, W + lo->wk, 1.0f, m->dn1);
                amix_mm(m, 0, 0, BT, D, HKV * dh, 1.0f, m->dv_buf, W + lo->wv, 1.0f, m->dn1);
            }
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
            amix_mm_dw(m, 1, 0, H * dh, D, BT, 1.0f, m->dq_buf,    a->n1, 1.0f, G + lo->wq,     find_tensor_by_offset(m, lo->wq));
            amix_mm_dw(m, 1, 0, H * dh, D, BT, 1.0f, m->dk_buf,    a->n1, 1.0f, G + lo->wk,     find_tensor_by_offset(m, lo->wk));
            amix_mm_dw(m, 1, 0, H * dh, D, BT, 1.0f, m->dv_buf,    a->n1, 1.0f, G + lo->wv,     find_tensor_by_offset(m, lo->wv));
            amix_mm_dw(m, 1, 0, H,      D, BT, 1.0f, m->drpre_buf, a->n1, 1.0f, G + lo->mpk_wr, find_tensor_by_offset(m, lo->mpk_wr));
            if (lp) {
                bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, D, H * dh, 1.0f, m->dq_buf,    lp->wq_n,     0.0f, m->dn1);
                bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, D, H * dh, 1.0f, m->dk_buf,    lp->wk_n,     1.0f, m->dn1);
                bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, D, H * dh, 1.0f, m->dv_buf,    lp->wv_n,     1.0f, m->dn1);
                bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, D, H,      1.0f, m->drpre_buf, lp->mpk_wr_n, 1.0f, m->dn1);
            } else {
                amix_mm(m, 0, 0, BT, D, H * dh, 1.0f, m->dq_buf,    W + lo->wq,     0.0f, m->dn1);
                amix_mm(m, 0, 0, BT, D, H * dh, 1.0f, m->dk_buf,    W + lo->wk,     1.0f, m->dn1);
                amix_mm(m, 0, 0, BT, D, H * dh, 1.0f, m->dv_buf,    W + lo->wv,     1.0f, m->dn1);
                amix_mm(m, 0, 0, BT, D, H,      1.0f, m->drpre_buf, W + lo->mpk_wr, 1.0f, m->dn1);
            }
        } else if (AMIX_IS_WEDGE(lo->kind)) {
            if (lo->kind == AMIX_WEDGE_GNORM || lo->kind == AMIX_WEDGE_GNORM_T1) {
                wedge_gate_bwd_pool(m->pool, BT * D, a->n1, a->y_raw, a->wa_sig, m->dctx,
                                    m->dn1, m->dyraw_buf, m->dapre_buf);
                amix_mm_dw(m, 1, 0, D, D, BT, 1.0f, m->dapre_buf, a->n1,    1.0f, G + lo->wedge_a, find_tensor_by_offset(m, lo->wedge_a));
                amix_mm_dw(m, 1, 0, D, D, BT, 1.0f, m->dapre_buf, a->y_raw, 1.0f, G + lo->wedge_b, find_tensor_by_offset(m, lo->wedge_b));
                if (lp) {
                    bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, D, D, 1.0f, m->dapre_buf, lp->wa_n, 1.0f, m->dn1);
                    bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, D, D, 1.0f, m->dapre_buf, lp->wb_n, 1.0f, m->dyraw_buf);
                } else {
                    amix_mm(m, 0, 0, BT, D, D, 1.0f, m->dapre_buf, W + lo->wedge_a, 1.0f, m->dn1);
                    amix_mm(m, 0, 0, BT, D, D, 1.0f, m->dapre_buf, W + lo->wedge_b, 1.0f, m->dyraw_buf);
                }
                if (lo->kind == AMIX_WEDGE_GNORM_T1) {
                    for (size_t b = 0u; b < B; ++b) memset(m->dyraw_buf + (b * T) * D, 0, D * sizeof(float));
                }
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
                wedge_gate_bwd_pool(m->pool, BT * D, a->n1, a->wg, a->wa_sig, d_gated,
                                    m->dn1, m->dg_buf, m->dapre_buf);
                amix_mm_dw(m, 1, 0, D, D, BT, 1.0f, m->dapre_buf, a->n1, 1.0f, G + lo->wedge_a, find_tensor_by_offset(m, lo->wedge_a));
                amix_mm_dw(m, 1, 0, D, D, BT, 1.0f, m->dapre_buf, a->wg, 1.0f, G + lo->wedge_b, find_tensor_by_offset(m, lo->wedge_b));
                if (lp) {
                    bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, D, D, 1.0f, m->dapre_buf, lp->wa_n, 1.0f, m->dn1);
                    bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, D, D, 1.0f, m->dapre_buf, lp->wb_n, 1.0f, m->dg_buf);
                } else {
                    amix_mm(m, 0, 0, BT, D, D, 1.0f, m->dapre_buf, W + lo->wedge_a, 1.0f, m->dn1);
                    amix_mm(m, 0, 0, BT, D, D, 1.0f, m->dapre_buf, W + lo->wedge_b, 1.0f, m->dg_buf);
                }
            }
            amix_mm_dw(m, 1, 0, D, P, BT, 1.0f, m->dg_buf, a->wp, 1.0f, G + lo->wedge_p, find_tensor_by_offset(m, lo->wedge_p));
            amix_mm_dw(m, 1, 0, D, R, BT, 1.0f, m->dg_buf, a->wc, 1.0f, G + lo->wedge_c, find_tensor_by_offset(m, lo->wedge_c));
            if (lp) {
                bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, P, D, 1.0f, m->dg_buf, lp->wp_n, 0.0f, m->dp_buf);
                bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, R, D, 1.0f, m->dg_buf, lp->wc_n, 0.0f, m->dc_buf);
            } else {
                amix_mm(m, 0, 0, BT, P, D, 1.0f, m->dg_buf, W + lo->wedge_p, 0.0f, m->dp_buf);
                amix_mm(m, 0, 0, BT, R, D, 1.0f, m->dg_buf, W + lo->wedge_c, 0.0f, m->dc_buf);
            }
            bcir_asm_avx2_wedge_bwd_pool(m->pool, B, T, R, a->wz, a->wv, a->wp,
                                         m->dp_buf, m->dc_buf, m->dz_buf);
            amix_mm_dw(m, 1, 0, R, D, BT, 1.0f, m->dz_buf, a->n1, 1.0f, G + lo->wedge_z, find_tensor_by_offset(m, lo->wedge_z));
            if (lp) {
                bcir_asm_avx2_mm_kblock_prepacked_pool(m->pool, 0, BT, D, R, 1.0f, m->dz_buf, lp->wz_n, 1.0f, m->dn1);
            } else {
                amix_mm(m, 0, 0, BT, D, R, 1.0f, m->dz_buf, W + lo->wedge_z, 1.0f, m->dn1);
            }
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
        amix_mm_dw(m, 1, 0, m->spec.feat_dim, D, V, 1.0f, m->vocab_feats, m->d_feat_emb,
                   1.0f, G + m->off_feat_proj, find_tensor_by_offset(m, m->off_feat_proj));
    }
    return 0;
}

/* ---- 4-Wide AVX2 FP64 mup_v1 AdamW + KERN_5 F16C Block-64 AdamW ---- */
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
    size_t i = lo;
#ifdef AMIX_X86_AVX2
    __m256d vb1 = _mm256_set1_pd(b1), vomb1 = _mm256_set1_pd(omb1);
    __m256d vb2 = _mm256_set1_pd(b2), vomb2 = _mm256_set1_pd(omb2);
    __m256d vlrb1 = _mm256_set1_pd(lr_bc1), vib2 = _mm256_set1_pd(inv_bc2);
    __m256d vfac = _mm256_set1_pd(fac), veps = _mm256_set1_pd(eps), vcs = _mm256_set1_pd(cs);
    for (; i + 4u <= hi; i += 4u) {
        __m256d gv = _mm256_mul_pd(_mm256_cvtps_pd(_mm_loadu_ps(j->g + i)), vcs);
        __m256d m1v = _mm256_fmadd_pd(vb1, _mm256_cvtps_pd(_mm_loadu_ps(j->m1 + i)), _mm256_mul_pd(vomb1, gv));
        __m256d m2v = _mm256_fmadd_pd(vb2, _mm256_cvtps_pd(_mm_loadu_ps(j->m2 + i)), _mm256_mul_pd(vomb2, _mm256_mul_pd(gv, gv)));
        _mm_storeu_ps(j->m1 + i, _mm256_cvtpd_ps(m1v));
        _mm_storeu_ps(j->m2 + i, _mm256_cvtpd_ps(m2v));
        __m256d denom = _mm256_add_pd(_mm256_sqrt_pd(_mm256_mul_pd(m2v, vib2)), veps);
        __m256d wv = _mm256_cvtps_pd(_mm_loadu_ps(j->w + i));
        __m256d nw = _mm256_fnmadd_pd(vlrb1, _mm256_div_pd(m1v, denom), _mm256_mul_pd(wv, vfac));
        _mm_storeu_ps(j->w + i, _mm256_cvtpd_ps(nw));
    }
#endif
    for (; i < hi; ++i) {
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
    if (m->dw_sq_valid) {
        /* Use fused KERN_20 ||dW||_2^2 partial norm + only sum small remaining tensors! */
        sq = m->dw_sq_acc;
        for (size_t ti = 0u; ti < m->n_tensors; ++ti) {
            if (m->tensor_sq_done[ti]) continue;
            const amix_tensor_info *t = &m->tensors[ti];
            const float *gp = m->grads + t->offset;
            size_t n = t->rows * t->cols;
            size_t i = 0u;
#ifdef AMIX_X86_AVX2
            __m256d s0 = _mm256_setzero_pd(), s1 = _mm256_setzero_pd();
            for (; i + 8u <= n; i += 8u) {
                __m256d d0 = _mm256_cvtps_pd(_mm_loadu_ps(gp + i));
                __m256d d1 = _mm256_cvtps_pd(_mm_loadu_ps(gp + i + 4u));
                s0 = _mm256_fmadd_pd(d0, d0, s0);
                s1 = _mm256_fmadd_pd(d1, d1, s1);
            }
            double tmp[4];
            _mm256_storeu_pd(tmp, _mm256_add_pd(s0, s1));
            sq += (tmp[0] + tmp[1]) + (tmp[2] + tmp[3]);
#endif
            for (; i < n; ++i) sq += (double)gp[i] * (double)gp[i];
        }
        m->dw_sq_valid = 0;
    } else {
        for (size_t i = 0u; i < m->n_params; ++i) {
            double g = (double)m->grads[i];
            sq += g * g;
        }
    }
    double gnorm = sqrt(sq);
    if (grad_norm_out != NULL) *grad_norm_out = gnorm;
    double cs = (clip > 0.0 && gnorm > clip) ? (clip / gnorm) : 1.0;

    m->b1_pow *= beta1;
    m->b2_pow *= beta2;
    double inv_bc1 = 1.0 / (1.0 - m->b1_pow);
    double inv_bc2 = 1.0 / (1.0 - m->b2_pow);
    double mup_mult = (m->spec.mup_d_base > 0u) ? ((double)m->spec.mup_d_base / (double)m->spec.width) : 1.0;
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
            adamw_fp32_job job = {
                m->weights + off, m->m1_f32 + off, m->m2_f32 + off, m->grads + off,
                n, t_lr, beta1, beta2, inv_bc1, inv_bc2, eps, t_wd, cs
            };
            size_t tasks = (n + 4095u) / 4096u;
            if (m->pool != NULL && tasks > 1u) {
                bcir_tensor_pool_run(m->pool, adamw_fp32_task, &job, tasks);
            } else {
                for (size_t k = 0u; k < tasks; ++k) adamw_fp32_task(&job, k);
            }
        }
    }

    m->opt_step_n++;
    m->prepack_valid = 0;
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
    size_t V = m->spec.vocab, D = m->spec.width;
    int use_strip = (m->lmh_strip_rows > 0u && m->lmh_strip_buf != NULL && m->use_prepack > 0);
    double tot_nll = 0.0;
    uint64_t tot_tok = 0u, tot_cor = 0u, tot_bytes = 0u;
    for (size_t bi = 0u; bi < n_batches; ++bi) {
        const uint32_t *tk = tokens_seq + bi * BT;
        const uint32_t *tg = targets_seq + bi * BT;
        int rc = amix_forward_internal(m, tk, B, T, use_strip ? NULL : m->logits);
        if (rc != 0) return rc;
        if (use_strip) {
            for (size_t r0 = 0u; r0 < BT; r0 += m->lmh_strip_rows) {
                size_t nr = (r0 + m->lmh_strip_rows <= BT) ? m->lmh_strip_rows : (BT - r0);
                bcir_asm_avx2_mm_kblock_prepacked_pool(
                    m->pool, 0, nr, V, D, 1.0f,
                    m->x_final + r0 * D, m->lm_head_t, 0.0f, m->lmh_strip_buf);
                tot_nll += bcir_asm_avx2_ce_loss_sum_scaled_pool(
                    m->pool, nr, V, m->lmh_strip_buf, tg + r0, 0u, NULL, m->ce_row_ws);
                for (size_t i = 0u; i < nr; ++i) {
                    uint32_t t = tg[r0 + i];
                    if ((size_t)t >= V) continue;
                    tot_tok++;
                    if (tok_byte_lens_or_null) tot_bytes += (uint64_t)tok_byte_lens_or_null[t];
                    const float *row = m->lmh_strip_buf + i * V;
                    uint32_t best = 0u;
                    float best_v = row[0];
                    for (size_t j = 1u; j < V; ++j) {
                        if (row[j] > best_v) { best_v = row[j]; best = (uint32_t)j; }
                    }
                    if (best == t) tot_cor++;
                }
            }
        } else {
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
 * Haswell-EP v4 L3-Resident Cached B=1 Autoregressive Decode
 *   - 2 MiB THP single-arena layout (embed + norms + packed weights + KV)
 *   - Supports standalone stream-packing from .amixckpt (amix_serve_open_ckpt)
 *   - Weight modes: FP32 (KERN_6), F16C (KERN_7), Q8_0 (KERN_19 v4)
 *   - KV modes: FP32 (KERN_18 v4 exp2), F16C (KERN_8 v4 exp2), Q8_0 (KERN_21)
 *   - Fused QKV (+MPK wr), Fused SwiGLU GEMV, Residual-Add W_o & W_down GEMV
 * ============================================================================ */
typedef struct amix_dec_mat {
    const float *f32;
    uint16_t *f16;
    int8_t *q8;
    float *q8_sc;
} amix_dec_mat;

typedef struct amix_dec_layer {
    uint32_t kind;
    const float *norm1, *norm2, *o_norm, *mpk_br;
    /* Fused QKV (+wr for MPK) + Wo + Wgate + Wup + Wdown + Wedge mats */
    amix_dec_mat wqkv, wo, wgate, wup, wdown;
    amix_dec_mat wz, wp, wc, wa, wb;
    /* GQA Head-Major KV cache: [HKV][max_ctx][dh] */
    uint16_t *k_f16, *v_f16;
    float *k_f32, *v_f32;
    int8_t *k_q8, *v_q8;
    float *k_q8_sc, *v_q8_sc;
    /* MPK recurrent state & precomputed A/U/Q/P0 */
    double *mpk_A, *mpk_U, *mpk_Q, *mpk_P0, *mpk_alpha, *mpk_M, *mpk_P;
    /* WEDGE recurrent state */
    double *wedge_psum;
} amix_dec_layer;

struct amix_decode_state {
    amix_spec spec;
    amix_model *borrowed_model; /* non-NULL only for legacy amix_decode_create */
    void *own_pool_mem;
    bcir_tensor_pool *pool;
    amix_arena arena;

    uint32_t max_ctx;
    uint32_t pos;
    int weight_mode;
    int kv_mode;
    size_t kv_state_bytes;

    const float *embed;      /* [V, D] */
    const float *final_norm; /* [D] */
    float *feat_emb;         /* [V, D] if feat_dim > 0 */
    amix_dec_mat lm_head;

    float *rope_cos;         /* [max_ctx, dh/2] */
    float *rope_sin;         /* [max_ctx, dh/2] */

    amix_dec_layer *layers;
    /* 1-token scratch buffers */
    float *x, *n1, *qkv, *ctx, *n2, *h, *x_tmp;
    float *wz, *wv, *wp, *wc, *wg, *wa;
};

static void rms_1row_avx2(size_t n, float eps, const float *x, const float *g, float *y) {
    double ss = 0.0;
    size_t i = 0u;
#ifdef AMIX_X86_AVX2
    __m256d s0 = _mm256_setzero_pd(), s1 = _mm256_setzero_pd();
    for (; i + 8u <= n; i += 8u) {
        __m256d d0 = _mm256_cvtps_pd(_mm_loadu_ps(x + i));
        __m256d d1 = _mm256_cvtps_pd(_mm_loadu_ps(x + i + 4u));
        s0 = _mm256_fmadd_pd(d0, d0, s0);
        s1 = _mm256_fmadd_pd(d1, d1, s1);
    }
    double tmp[4];
    _mm256_storeu_pd(tmp, _mm256_add_pd(s0, s1));
    ss = (tmp[0] + tmp[1]) + (tmp[2] + tmp[3]);
#endif
    for (; i < n; ++i) ss += (double)x[i] * (double)x[i];
    float inv = (float)(1.0 / sqrt(ss / (double)n + (double)eps));
    i = 0u;
#ifdef AMIX_X86_AVX2
    __m256 vinv = _mm256_set1_ps(inv);
    for (; i + 8u <= n; i += 8u) {
        __m256 xv = _mm256_loadu_ps(x + i);
        __m256 gv = _mm256_loadu_ps(g + i);
        _mm256_storeu_ps(y + i, _mm256_mul_ps(_mm256_mul_ps(xv, vinv), gv));
    }
#endif
    for (; i < n; ++i) y[i] = (x[i] * inv) * g[i];
}

static size_t dec_mat_bytes(int wmode, size_t rows, size_t cols, int copy_f32) {
    if (wmode == AMIX_DEC_W_F16C) return align_up(rows * cols * sizeof(uint16_t), 64u);
    if (wmode == AMIX_DEC_W_Q8_0) {
        size_t nb = bcir_asm_q8_blocks_per_row(cols);
        return align_up(rows * nb * BCIR_ASM_Q8_BLK * sizeof(int8_t), 64u) +
               align_up(rows * nb * sizeof(float), 64u);
    }
    return copy_f32 ? align_up(rows * cols * sizeof(float), 64u) : 0u;
}

static void dec_mat_pack(amix_arena *ar, int wmode, size_t rows, size_t cols,
                         const float *src, int copy_f32, amix_dec_mat *dst) {
    memset(dst, 0, sizeof(*dst));
    if (wmode == AMIX_DEC_W_F16C) {
        dst->f16 = (uint16_t *)amix_arena_alloc(ar, rows * cols * sizeof(uint16_t));
        bcir_asm_avx2_f16c_pack_fp16(rows * cols, src, dst->f16);
    } else if (wmode == AMIX_DEC_W_Q8_0) {
        size_t nb = bcir_asm_q8_blocks_per_row(cols);
        dst->q8    = (int8_t *)amix_arena_alloc(ar, rows * nb * BCIR_ASM_Q8_BLK * sizeof(int8_t));
        dst->q8_sc = (float *)amix_arena_alloc(ar, rows * nb * sizeof(float));
        bcir_asm_avx2_q8_pack_weights(rows, cols, src, dst->q8, dst->q8_sc);
    } else if (copy_f32) {
        float *p = (float *)amix_arena_alloc(ar, rows * cols * sizeof(float));
        memcpy(p, src, rows * cols * sizeof(float));
        dst->f32 = p;
    } else {
        dst->f32 = src;
    }
}

static inline void dec_gemv(amix_decode_state *ds, size_t out_r, size_t in_c,
                            const amix_dec_mat *w, const float *x, float *y) {
    if (ds->weight_mode == AMIX_DEC_W_F16C) {
        bcir_asm_avx2_f16c_gemv_pool(ds->pool, out_r, in_c, w->f16, x, y);
    } else if (ds->weight_mode == AMIX_DEC_W_Q8_0) {
        bcir_asm_avx2_q8_gemv_pool(ds->pool, out_r, in_c, w->q8, w->q8_sc, x, y);
    } else {
        bcir_asm_avx2_fp32_gemv_pool(ds->pool, out_r, in_c, w->f32, x, y);
    }
}

static inline void dec_gemv_add(amix_decode_state *ds, size_t out_r, size_t in_c,
                                const amix_dec_mat *w, const float *x, float *y_io) {
    if (ds->weight_mode == AMIX_DEC_W_F16C) {
        bcir_asm_avx2_f16c_gemv_add_pool(ds->pool, out_r, in_c, w->f16, x, y_io);
    } else if (ds->weight_mode == AMIX_DEC_W_Q8_0) {
        bcir_asm_avx2_q8_gemv_add_pool(ds->pool, out_r, in_c, w->q8, w->q8_sc, x, y_io);
    } else {
        bcir_asm_avx2_fp32_gemv_add_pool(ds->pool, out_r, in_c, w->f32, x, y_io);
    }
}

static inline void dec_swiglu_gemv(amix_decode_state *ds, size_t ff_r, size_t d_c,
                                   const amix_dec_mat *wg, const amix_dec_mat *wu,
                                   const float *x, float *h_out) {
    if (ds->weight_mode == AMIX_DEC_W_F16C) {
        bcir_asm_avx2_f16c_swiglu_gemv_pool(ds->pool, ff_r, d_c, wg->f16, wu->f16, x, h_out);
    } else if (ds->weight_mode == AMIX_DEC_W_Q8_0) {
        bcir_asm_avx2_q8_swiglu_gemv_pool(ds->pool, ff_r, d_c, wg->q8, wg->q8_sc, wu->q8, wu->q8_sc, x, h_out);
    } else {
        bcir_asm_avx2_fp32_swiglu_gemv_pool(ds->pool, ff_r, d_c, wg->f32, wu->f32, x, h_out);
    }
}

static void dec_init_mpk_precomp(amix_dec_layer *dl, size_t H, size_t S, size_t dh,
                                 const float *trans, const float *u, const float *qn, const float *p0) {
    for (size_t h = 0u; h < H; ++h) {
        const float *tr = trans + h * S * S;
        double *Ah = dl->mpk_A + h * S * S;
        for (size_t i = 0u; i < S; ++i) {
            double mx = (double)tr[i * S];
            for (size_t j = 1u; j < S; ++j) if ((double)tr[i * S + j] > mx) mx = (double)tr[i * S + j];
            double z = 0.0;
            for (size_t j = 0u; j < S; ++j) { Ah[i * S + j] = exp((double)tr[i * S + j] - mx); z += Ah[i * S + j]; }
            for (size_t j = 0u; j < S; ++j) Ah[i * S + j] /= z;
        }
        const float *uh = u + h * S * dh;
        for (size_t i = 0u; i < S * dh; ++i) dl->mpk_U[h * S * dh + i] = (double)uh[i];
        double qv = (double)qn[h], pv = (double)p0[h];
        dl->mpk_Q[h]  = qv > 30.0 ? qv : log1p(exp(qv));
        dl->mpk_P0[h] = pv > 30.0 ? pv : log1p(exp(pv));
    }
}

static size_t dec_calc_arena_bytes(const amix_spec *sp, uint32_t max_ctx,
                                   int wmode, int kvmode, int own_weights, int has_feats) {
    size_t V = sp->vocab, D = sp->width, H = sp->heads, HKV = sp->kvheads;
    size_t dh = D / H, L = sp->layers, FF = sp->ff;
    size_t S = sp->mpk_states, R = sp->wedge_rank, P = (R * (R - 1u)) / 2u;
    size_t half = dh / 2u;
    size_t tot = 0u;

    if (own_weights) {
        tot = arena_add(tot, V * D, sizeof(float)); /* embed */
        tot = arena_add(tot, D, sizeof(float));     /* final_norm */
    }
    if (has_feats) tot = arena_add(tot, V * D, sizeof(float));
    tot += dec_mat_bytes(wmode, V, D, own_weights && !sp->tied);
    tot = arena_add(tot, (size_t)max_ctx * half, sizeof(float));
    tot = arena_add(tot, (size_t)max_ctx * half, sizeof(float));

    for (size_t l = 0u; l < L; ++l) {
        uint32_t kind = sp->layer_mixer[l];
        if (own_weights) {
            tot = arena_add(tot, D, sizeof(float)); /* norm1 */
            tot = arena_add(tot, D, sizeof(float)); /* norm2 */
        }
        tot += dec_mat_bytes(wmode, D, D, own_weights);  /* wo */
        tot += dec_mat_bytes(wmode, FF, D, own_weights); /* wgate */
        tot += dec_mat_bytes(wmode, FF, D, own_weights); /* wup */
        tot += dec_mat_bytes(wmode, D, FF, own_weights); /* wdown */
        if (kind == AMIX_GQA) {
            tot += dec_mat_bytes(wmode, (H + 2u * HKV) * dh, D, own_weights);
            if (kvmode == AMIX_DEC_KV_Q8_0) {
                size_t nb = bcir_asm_q8_blocks_per_row(dh);
                size_t q8_row = nb * BCIR_ASM_Q8_BLK;
                tot = arena_add(tot, HKV * max_ctx * q8_row, sizeof(int8_t));
                tot = arena_add(tot, HKV * max_ctx * q8_row, sizeof(int8_t));
                tot = arena_add(tot, HKV * max_ctx * nb, sizeof(float));
                tot = arena_add(tot, HKV * max_ctx * nb, sizeof(float));
            } else {
                size_t esz = (kvmode == AMIX_DEC_KV_F16C) ? sizeof(uint16_t) : sizeof(float);
                tot = arena_add(tot, HKV * max_ctx * dh, esz);
                tot = arena_add(tot, HKV * max_ctx * dh, esz);
            }
        } else if (kind == AMIX_MPK) {
            tot += dec_mat_bytes(wmode, 3u * H * dh + H, D, own_weights);
            if (own_weights) {
                tot = arena_add(tot, H, sizeof(float));  /* mpk_br */
                tot = arena_add(tot, dh, sizeof(float)); /* o_norm */
            }
            tot = arena_add(tot, H * S * S, sizeof(double));
            tot = arena_add(tot, H * S * dh, sizeof(double));
            tot = arena_add(tot, H, sizeof(double));
            tot = arena_add(tot, H, sizeof(double));
            tot = arena_add(tot, H * S, sizeof(double));
            tot = arena_add(tot, H * S * dh, sizeof(double));
            tot = arena_add(tot, H * S, sizeof(double));
        } else {
            tot += dec_mat_bytes(wmode, R, D, own_weights);
            tot += dec_mat_bytes(wmode, D, P, own_weights);
            tot += dec_mat_bytes(wmode, D, R, own_weights);
            tot += dec_mat_bytes(wmode, D, D, own_weights);
            tot += dec_mat_bytes(wmode, D, D, own_weights);
            if (own_weights && AMIX_WEDGE_HAS_ONORM(kind)) tot = arena_add(tot, D, sizeof(float));
            tot = arena_add(tot, R, sizeof(double));
        }
    }
    /* 1-token scratch */
    tot = arena_add(tot, D, sizeof(float)) * 1u;
    tot = arena_add(tot, D, sizeof(float));
    tot = arena_add(tot, 3u * H * dh + H, sizeof(float)); /* qkv */
    tot = arena_add(tot, D, sizeof(float));
    tot = arena_add(tot, D, sizeof(float));
    tot = arena_add(tot, FF, sizeof(float));
    tot = arena_add(tot, D, sizeof(float));
    tot = arena_add(tot, R, sizeof(float));
    tot = arena_add(tot, R, sizeof(float));
    tot = arena_add(tot, P, sizeof(float));
    tot = arena_add(tot, R, sizeof(float));
    tot = arena_add(tot, D, sizeof(float));
    tot = arena_add(tot, D, sizeof(float));
    return tot + 4096u;
}

static void dec_init_common_tables_and_scratch(amix_decode_state *ds) {
    size_t D = ds->spec.width, H = ds->spec.heads, dh = D / H, half = dh / 2u, FF = ds->spec.ff;
    size_t R = ds->spec.wedge_rank, P = (R * (R - 1u)) / 2u;
    ds->rope_cos = (float *)amix_arena_alloc(&ds->arena, (size_t)ds->max_ctx * half * sizeof(float));
    ds->rope_sin = (float *)amix_arena_alloc(&ds->arena, (size_t)ds->max_ctx * half * sizeof(float));
    for (size_t t = 0u; t < ds->max_ctx; ++t) {
        for (size_t k = 0u; k < half; ++k) {
            double ang = (double)t * pow(ds->spec.rope_base, -2.0 * (double)k / (double)dh);
            ds->rope_cos[t * half + k] = (float)cos(ang);
            ds->rope_sin[t * half + k] = (float)sin(ang);
        }
    }
    ds->x     = (float *)amix_arena_alloc(&ds->arena, D * sizeof(float));
    ds->n1    = (float *)amix_arena_alloc(&ds->arena, D * sizeof(float));
    ds->qkv   = (float *)amix_arena_alloc(&ds->arena, (3u * H * dh + H) * sizeof(float));
    ds->ctx   = (float *)amix_arena_alloc(&ds->arena, D * sizeof(float));
    ds->n2    = (float *)amix_arena_alloc(&ds->arena, D * sizeof(float));
    ds->h     = (float *)amix_arena_alloc(&ds->arena, FF * sizeof(float));
    ds->x_tmp = (float *)amix_arena_alloc(&ds->arena, D * sizeof(float));
    ds->wz    = (float *)amix_arena_alloc(&ds->arena, R * sizeof(float));
    ds->wv    = (float *)amix_arena_alloc(&ds->arena, R * sizeof(float));
    ds->wp    = (float *)amix_arena_alloc(&ds->arena, P * sizeof(float));
    ds->wc    = (float *)amix_arena_alloc(&ds->arena, R * sizeof(float));
    ds->wg    = (float *)amix_arena_alloc(&ds->arena, D * sizeof(float));
    ds->wa    = (float *)amix_arena_alloc(&ds->arena, D * sizeof(float));
}

amix_decode_state *amix_decode_create_ex(amix_model *m, uint32_t max_ctx,
                                         int weight_mode, int kv_mode) {
    if (!m || max_ctx == 0u || !amix_validate_dims(&m->spec)) return NULL;
    amix_decode_state *ds = (amix_decode_state *)calloc(1u, sizeof(amix_decode_state));
    if (!ds) return NULL;
    ds->spec = m->spec;
    ds->borrowed_model = m;
    ds->pool = m->pool;
    ds->max_ctx = max_ctx;
    ds->weight_mode = weight_mode;
    ds->kv_mode = kv_mode;

    int has_feats = (m->spec.feat_dim > 0u && m->has_vocab_feats) ? 1 : 0;
    size_t cap = dec_calc_arena_bytes(&m->spec, max_ctx, weight_mode, kv_mode, 0, has_feats);
    if (amix_arena_init(&ds->arena, cap) != 0) { free(ds); return NULL; }

    size_t V = m->spec.vocab, D = m->spec.width, H = m->spec.heads, HKV = m->spec.kvheads;
    size_t dh = D / H, L = m->spec.layers, FF = m->spec.ff;
    size_t S = m->spec.mpk_states, R = m->spec.wedge_rank, P = (R * (R - 1u)) / 2u;
    const float *W = m->weights;

    ds->embed = W + m->off_embed;
    ds->final_norm = W + m->off_final_norm;
    dec_mat_pack(&ds->arena, weight_mode, V, D, W + m->off_lm_head, 0, &ds->lm_head);
    if (has_feats) {
        ds->feat_emb = (float *)amix_arena_alloc(&ds->arena, V * D * sizeof(float));
        amix_mm(m, 0, 0, V, D, m->spec.feat_dim, 1.0f, m->vocab_feats, W + m->off_feat_proj, 0.0f, ds->feat_emb);
    }

    dec_init_common_tables_and_scratch(ds);
    ds->layers = (amix_dec_layer *)calloc(L, sizeof(amix_dec_layer));
    ds->kv_state_bytes = 0u;

    for (size_t l = 0u; l < L; ++l) {
        const amix_layer_offs *lo = &m->loff[l];
        amix_dec_layer *dl = &ds->layers[l];
        dl->kind = lo->kind;
        dl->norm1 = W + lo->norm1;
        dl->norm2 = W + lo->norm2;
        dec_mat_pack(&ds->arena, weight_mode, D, D,  W + lo->wo,    0, &dl->wo);
        dec_mat_pack(&ds->arena, weight_mode, FF, D, W + lo->wgate, 0, &dl->wgate);
        dec_mat_pack(&ds->arena, weight_mode, FF, D, W + lo->wup,   0, &dl->wup);
        dec_mat_pack(&ds->arena, weight_mode, D, FF, W + lo->wdown, 0, &dl->wdown);
        if (lo->kind == AMIX_GQA) {
            /* wq, wk, wv are contiguous in m->weights -> pack as ONE fused W_QKV! */
            dec_mat_pack(&ds->arena, weight_mode, (H + 2u * HKV) * dh, D, W + lo->wq, 0, &dl->wqkv);
            if (kv_mode == AMIX_DEC_KV_Q8_0) {
                size_t nb = bcir_asm_q8_blocks_per_row(dh);
                size_t q8_row = nb * BCIR_ASM_Q8_BLK;
                dl->k_q8    = (int8_t *)amix_arena_alloc(&ds->arena, HKV * max_ctx * q8_row * sizeof(int8_t));
                dl->v_q8    = (int8_t *)amix_arena_alloc(&ds->arena, HKV * max_ctx * q8_row * sizeof(int8_t));
                dl->k_q8_sc = (float *)amix_arena_alloc(&ds->arena, HKV * max_ctx * nb * sizeof(float));
                dl->v_q8_sc = (float *)amix_arena_alloc(&ds->arena, HKV * max_ctx * nb * sizeof(float));
                ds->kv_state_bytes += 2u * HKV * max_ctx * (q8_row * sizeof(int8_t) + nb * sizeof(float));
            } else if (kv_mode == AMIX_DEC_KV_F16C) {
                dl->k_f16 = (uint16_t *)amix_arena_alloc(&ds->arena, HKV * max_ctx * dh * sizeof(uint16_t));
                dl->v_f16 = (uint16_t *)amix_arena_alloc(&ds->arena, HKV * max_ctx * dh * sizeof(uint16_t));
                ds->kv_state_bytes += 2u * HKV * max_ctx * dh * sizeof(uint16_t);
            } else {
                dl->k_f32 = (float *)amix_arena_alloc(&ds->arena, HKV * max_ctx * dh * sizeof(float));
                dl->v_f32 = (float *)amix_arena_alloc(&ds->arena, HKV * max_ctx * dh * sizeof(float));
                ds->kv_state_bytes += 2u * HKV * max_ctx * dh * sizeof(float);
            }
        } else if (lo->kind == AMIX_MPK) {
            /* wq, wk, wv, mpk_wr are contiguous in m->weights -> ONE fused GEMV! */
            dec_mat_pack(&ds->arena, weight_mode, 3u * H * dh + H, D, W + lo->wq, 0, &dl->wqkv);
            dl->mpk_br = W + lo->mpk_br;
            dl->o_norm = W + lo->o_norm;
            dl->mpk_A     = (double *)amix_arena_alloc(&ds->arena, H * S * S * sizeof(double));
            dl->mpk_U     = (double *)amix_arena_alloc(&ds->arena, H * S * dh * sizeof(double));
            dl->mpk_Q     = (double *)amix_arena_alloc(&ds->arena, H * sizeof(double));
            dl->mpk_P0    = (double *)amix_arena_alloc(&ds->arena, H * sizeof(double));
            dl->mpk_alpha = (double *)amix_arena_alloc(&ds->arena, H * S * sizeof(double));
            dl->mpk_M     = (double *)amix_arena_alloc(&ds->arena, H * S * dh * sizeof(double));
            dl->mpk_P     = (double *)amix_arena_alloc(&ds->arena, H * S * sizeof(double));
            ds->kv_state_bytes += H * (S * dh + 2u * S) * sizeof(double);
            dec_init_mpk_precomp(dl, H, S, dh, W + lo->mpk_trans, W + lo->mpk_u, W + lo->mpk_qn, W + lo->mpk_p0);
        } else {
            dec_mat_pack(&ds->arena, weight_mode, R, D, W + lo->wedge_z, 0, &dl->wz);
            dec_mat_pack(&ds->arena, weight_mode, D, P, W + lo->wedge_p, 0, &dl->wp);
            dec_mat_pack(&ds->arena, weight_mode, D, R, W + lo->wedge_c, 0, &dl->wc);
            dec_mat_pack(&ds->arena, weight_mode, D, D, W + lo->wedge_a, 0, &dl->wa);
            dec_mat_pack(&ds->arena, weight_mode, D, D, W + lo->wedge_b, 0, &dl->wb);
            if (AMIX_WEDGE_HAS_ONORM(lo->kind)) dl->o_norm = W + lo->o_norm;
            dl->wedge_psum = (double *)amix_arena_alloc(&ds->arena, R * sizeof(double));
            ds->kv_state_bytes += R * sizeof(double);
        }
    }

    amix_decode_reset(ds);
    return ds;
}

amix_decode_state *amix_decode_create(amix_model *m, uint32_t max_ctx, int use_f16c) {
    return amix_decode_create_ex(m, max_ctx,
                                 use_f16c ? AMIX_DEC_W_F16C : AMIX_DEC_W_FP32,
                                 use_f16c ? AMIX_DEC_KV_F16C : AMIX_DEC_KV_FP32);
}

/* ---- Binary Checkpoint Header ---- */
typedef struct amix_ckpt_hdr {
    char magic[8];
    uint32_t version;
    uint32_t pad;
    uint64_t n_params;
    amix_spec spec;
} amix_ckpt_hdr;

/* Standalone serve-only loader: streams weights tensor-by-tensor straight from
 * .amixckpt into ONE 2 MiB THP arena without EVER holding uncompressed FP32 weights
 * or training buffers! Cuts B0_GQA F16C/Q8_0 Peak RSS from 57.3 MiB -> ~25-33 MiB! */
amix_decode_state *amix_serve_open_ckpt(const char *ckpt_path, uint32_t max_ctx,
                                        int weight_mode, int kv_mode, uint32_t threads,
                                        const float *vocab_feats_or_null, amix_spec *spec_out) {
    if (!ckpt_path || max_ctx == 0u) return NULL;
    FILE *fp = fopen(ckpt_path, "rb");
    if (!fp) return NULL;
    amix_ckpt_hdr hdr;
    if (fread(&hdr, sizeof(hdr), 1u, fp) != 1u ||
        memcmp(hdr.magic, "AMIXCKP1", 8u) != 0 ||
        hdr.version != 1u || !amix_validate_dims(&hdr.spec)) {
        fclose(fp);
        return NULL;
    }
    amix_spec sp = hdr.spec;
    if (sp.mpk_states == 0u) sp.mpk_states = 16u;
    if (sp.wedge_rank == 0u) sp.wedge_rank = 22u;
    if (sp.rope_base <= 0.0) sp.rope_base = 10000.0;
    if (sp.rms_eps <= 0.0) sp.rms_eps = 1e-5;
    sp.threads = (threads > 0u) ? threads : 1u;
    if (spec_out) *spec_out = sp;

    size_t V = sp.vocab, D = sp.width, H = sp.heads, HKV = sp.kvheads;
    size_t dh = D / H, L = sp.layers, FF = sp.ff;
    size_t S = sp.mpk_states, R = sp.wedge_rank, P = (R * (R - 1u)) / 2u;
    size_t F = sp.feat_dim;
    if (F > 0u && vocab_feats_or_null == NULL) { fclose(fp); return NULL; }

    amix_decode_state *ds = (amix_decode_state *)calloc(1u, sizeof(amix_decode_state));
    if (!ds) { fclose(fp); return NULL; }
    ds->spec = sp;
    ds->max_ctx = max_ctx;
    ds->weight_mode = weight_mode;
    ds->kv_mode = kv_mode;

    if (sp.threads > 1u) {
        size_t psz = bcir_tensor_pool_size(sp.threads);
        ds->own_pool_mem = psz ? calloc(1u, psz) : NULL;
        ds->pool = ds->own_pool_mem ? bcir_tensor_pool_init(ds->own_pool_mem, psz, sp.threads) : NULL;
        if (ds->pool && !env_flag_set("BCIR_NO_PIN")) (void)bcir_tensor_pool_pin(ds->pool);
    }

    int has_feats = (F > 0u && vocab_feats_or_null != NULL) ? 1 : 0;
    size_t cap = dec_calc_arena_bytes(&sp, max_ctx, weight_mode, kv_mode, 1, has_feats);
    if (amix_arena_init(&ds->arena, cap) != 0) {
        fclose(fp);
        amix_decode_destroy(ds);
        return NULL;
    }

    /* Reusable streaming read buffer (sized to largest single matrix, e.g. V*D = 4 MiB) */
    size_t max_buf = V * D;
    if (FF * D > max_buf) max_buf = FF * D;
    if ((3u * H * dh + H) * D > max_buf) max_buf = (3u * H * dh + H) * D;
    if (F * D > max_buf) max_buf = F * D;
    if (H * S * S > max_buf) max_buf = H * S * S;
    if (H * S * dh > max_buf) max_buf = H * S * dh;
    if (D * P > max_buf) max_buf = D * P;
    float *tmp = (float *)malloc(max_buf * sizeof(float));
    if (!tmp) { fclose(fp); amix_decode_destroy(ds); return NULL; }

    /* 1. embed [V, D] */
    float *emb_dst = (float *)amix_arena_alloc(&ds->arena, V * D * sizeof(float));
    if (fread(emb_dst, sizeof(float), V * D, fp) != V * D) goto fail;
    ds->embed = emb_dst;

    /* 2. optional feat_proj [F, D] -> precompute feat_emb [V, D] */
    if (F > 0u) {
        if (fread(tmp, sizeof(float), F * D, fp) != F * D) goto fail;
        ds->feat_emb = (float *)amix_arena_alloc(&ds->arena, V * D * sizeof(float));
        bcir_asm_avx2_mm_select_pool(ds->pool, 0, 0, V, D, F, 1.0f, vocab_feats_or_null, tmp, 0.0f, ds->feat_emb);
    }

    dec_init_common_tables_and_scratch(ds);
    ds->layers = (amix_dec_layer *)calloc(L, sizeof(amix_dec_layer));
    ds->kv_state_bytes = 0u;

    /* 3. Layers (in exact checkpoint tensor registration order!) */
    for (size_t l = 0u; l < L; ++l) {
        amix_dec_layer *dl = &ds->layers[l];
        uint32_t kind = sp.layer_mixer[l];
        dl->kind = kind;

        float *n1 = (float *)amix_arena_alloc(&ds->arena, D * sizeof(float));
        if (fread(n1, sizeof(float), D, fp) != D) goto fail;
        dl->norm1 = n1;

        if (kind == AMIX_GQA) {
            size_t qkv_r = (H + 2u * HKV) * dh;
            if (fread(tmp, sizeof(float), qkv_r * D, fp) != qkv_r * D) goto fail;
            dec_mat_pack(&ds->arena, weight_mode, qkv_r, D, tmp, 1, &dl->wqkv);
            if (kv_mode == AMIX_DEC_KV_Q8_0) {
                size_t nb = bcir_asm_q8_blocks_per_row(dh);
                size_t q8_row = nb * BCIR_ASM_Q8_BLK;
                dl->k_q8    = (int8_t *)amix_arena_alloc(&ds->arena, HKV * max_ctx * q8_row * sizeof(int8_t));
                dl->v_q8    = (int8_t *)amix_arena_alloc(&ds->arena, HKV * max_ctx * q8_row * sizeof(int8_t));
                dl->k_q8_sc = (float *)amix_arena_alloc(&ds->arena, HKV * max_ctx * nb * sizeof(float));
                dl->v_q8_sc = (float *)amix_arena_alloc(&ds->arena, HKV * max_ctx * nb * sizeof(float));
                ds->kv_state_bytes += 2u * HKV * max_ctx * (q8_row * sizeof(int8_t) + nb * sizeof(float));
            } else if (kv_mode == AMIX_DEC_KV_F16C) {
                dl->k_f16 = (uint16_t *)amix_arena_alloc(&ds->arena, HKV * max_ctx * dh * sizeof(uint16_t));
                dl->v_f16 = (uint16_t *)amix_arena_alloc(&ds->arena, HKV * max_ctx * dh * sizeof(uint16_t));
                ds->kv_state_bytes += 2u * HKV * max_ctx * dh * sizeof(uint16_t);
            } else {
                dl->k_f32 = (float *)amix_arena_alloc(&ds->arena, HKV * max_ctx * dh * sizeof(float));
                dl->v_f32 = (float *)amix_arena_alloc(&ds->arena, HKV * max_ctx * dh * sizeof(float));
                ds->kv_state_bytes += 2u * HKV * max_ctx * dh * sizeof(float);
            }
        } else if (kind == AMIX_MPK) {
            size_t qkv_r = 3u * H * dh + H;
            if (fread(tmp, sizeof(float), qkv_r * D, fp) != qkv_r * D) goto fail;
            dec_mat_pack(&ds->arena, weight_mode, qkv_r, D, tmp, 1, &dl->wqkv);
            float *tr_buf = (float *)malloc(H * S * S * sizeof(float));
            float *u_buf  = (float *)malloc(H * S * dh * sizeof(float));
            float *qn_buf = (float *)malloc(H * sizeof(float));
            float *p0_buf = (float *)malloc(H * sizeof(float));
            float *br_dst = (float *)amix_arena_alloc(&ds->arena, H * sizeof(float));
            float *on_dst = (float *)amix_arena_alloc(&ds->arena, dh * sizeof(float));
            if (!tr_buf || !u_buf || !qn_buf || !p0_buf ||
                fread(tr_buf, sizeof(float), H * S * S, fp) != H * S * S ||
                fread(u_buf, sizeof(float), H * S * dh, fp) != H * S * dh ||
                fread(qn_buf, sizeof(float), H, fp) != H ||
                fread(p0_buf, sizeof(float), H, fp) != H ||
                fread(br_dst, sizeof(float), H, fp) != H ||
                fread(on_dst, sizeof(float), dh, fp) != dh) {
                free(tr_buf); free(u_buf); free(qn_buf); free(p0_buf); goto fail;
            }
            dl->mpk_br = br_dst;
            dl->o_norm = on_dst;
            dl->mpk_A     = (double *)amix_arena_alloc(&ds->arena, H * S * S * sizeof(double));
            dl->mpk_U     = (double *)amix_arena_alloc(&ds->arena, H * S * dh * sizeof(double));
            dl->mpk_Q     = (double *)amix_arena_alloc(&ds->arena, H * sizeof(double));
            dl->mpk_P0    = (double *)amix_arena_alloc(&ds->arena, H * sizeof(double));
            dl->mpk_alpha = (double *)amix_arena_alloc(&ds->arena, H * S * sizeof(double));
            dl->mpk_M     = (double *)amix_arena_alloc(&ds->arena, H * S * dh * sizeof(double));
            dl->mpk_P     = (double *)amix_arena_alloc(&ds->arena, H * S * sizeof(double));
            ds->kv_state_bytes += H * (S * dh + 2u * S) * sizeof(double);
            dec_init_mpk_precomp(dl, H, S, dh, tr_buf, u_buf, qn_buf, p0_buf);
            free(tr_buf); free(u_buf); free(qn_buf); free(p0_buf);
        } else {
            if (fread(tmp, sizeof(float), R * D, fp) != R * D) goto fail;
            dec_mat_pack(&ds->arena, weight_mode, R, D, tmp, 1, &dl->wz);
            if (fread(tmp, sizeof(float), D * P, fp) != D * P) goto fail;
            dec_mat_pack(&ds->arena, weight_mode, D, P, tmp, 1, &dl->wp);
            if (fread(tmp, sizeof(float), D * R, fp) != D * R) goto fail;
            dec_mat_pack(&ds->arena, weight_mode, D, R, tmp, 1, &dl->wc);
            if (fread(tmp, sizeof(float), D * D, fp) != D * D) goto fail;
            dec_mat_pack(&ds->arena, weight_mode, D, D, tmp, 1, &dl->wa);
            if (fread(tmp, sizeof(float), D * D, fp) != D * D) goto fail;
            dec_mat_pack(&ds->arena, weight_mode, D, D, tmp, 1, &dl->wb);
            if (AMIX_WEDGE_HAS_ONORM(kind)) {
                float *on = (float *)amix_arena_alloc(&ds->arena, D * sizeof(float));
                if (fread(on, sizeof(float), D, fp) != D) goto fail;
                dl->o_norm = on;
            }
            dl->wedge_psum = (double *)amix_arena_alloc(&ds->arena, R * sizeof(double));
            ds->kv_state_bytes += R * sizeof(double);
        }

        if (fread(tmp, sizeof(float), D * D, fp) != D * D) goto fail;
        dec_mat_pack(&ds->arena, weight_mode, D, D, tmp, 1, &dl->wo);

        float *n2 = (float *)amix_arena_alloc(&ds->arena, D * sizeof(float));
        if (fread(n2, sizeof(float), D, fp) != D) goto fail;
        dl->norm2 = n2;

        if (fread(tmp, sizeof(float), FF * D, fp) != FF * D) goto fail;
        dec_mat_pack(&ds->arena, weight_mode, FF, D, tmp, 1, &dl->wgate);
        if (fread(tmp, sizeof(float), FF * D, fp) != FF * D) goto fail;
        dec_mat_pack(&ds->arena, weight_mode, FF, D, tmp, 1, &dl->wup);
        if (fread(tmp, sizeof(float), D * FF, fp) != D * FF) goto fail;
        dec_mat_pack(&ds->arena, weight_mode, D, FF, tmp, 1, &dl->wdown);
    }

    /* 4. final_norm [D] + lm_head [V, D] (or tied == embed) */
    float *fn = (float *)amix_arena_alloc(&ds->arena, D * sizeof(float));
    if (fread(fn, sizeof(float), D, fp) != D) goto fail;
    ds->final_norm = fn;

    if (sp.tied) {
        dec_mat_pack(&ds->arena, weight_mode, V, D, ds->embed, 0, &ds->lm_head);
    } else {
        if (fread(tmp, sizeof(float), V * D, fp) != V * D) goto fail;
        dec_mat_pack(&ds->arena, weight_mode, V, D, tmp, 1, &ds->lm_head);
    }

    free(tmp);
    fclose(fp);
    amix_decode_reset(ds);
    return ds;

fail:
    free(tmp);
    fclose(fp);
    amix_decode_destroy(ds);
    return NULL;
}

void amix_decode_reset(amix_decode_state *ds) {
    if (!ds) return;
    size_t H = ds->spec.heads, dh = ds->spec.width / H, S = ds->spec.mpk_states, R = ds->spec.wedge_rank;
    ds->pos = 0u;
    for (size_t l = 0u; l < ds->spec.layers; ++l) {
        amix_dec_layer *dl = &ds->layers[l];
        if (dl->kind == AMIX_MPK) {
            memset(dl->mpk_M, 0, H * S * dh * sizeof(double));
            for (size_t h = 0u; h < H; ++h) {
                for (size_t s = 0u; s < S; ++s) {
                    dl->mpk_alpha[h * S + s] = 1.0 / (double)S;
                    dl->mpk_P[h * S + s] = dl->mpk_P0[h];
                }
            }
        } else if (AMIX_IS_WEDGE(dl->kind)) {
            memset(dl->wedge_psum, 0, R * sizeof(double));
        }
    }
}

void amix_decode_destroy(amix_decode_state *ds) {
    if (!ds) return;
    if (ds->own_pool_mem != NULL) {
        if (ds->pool != NULL) bcir_tensor_pool_stop(ds->pool);
        free(ds->own_pool_mem);
    }
    free(ds->layers);
    amix_arena_destroy(&ds->arena);
    free(ds);
}

size_t amix_decode_kv_state_bytes(const amix_decode_state *ds) { return ds ? ds->kv_state_bytes : 0u; }
size_t amix_decode_arena_bytes(const amix_decode_state *ds) { return ds ? ds->arena.capacity : 0u; }
int amix_decode_thp_enabled(const amix_decode_state *ds) { return ds ? ds->arena.thp_enabled : 0; }

int amix_decode_step(amix_decode_state *ds, uint32_t token, float *logits_out) {
    if (!ds || ds->pos >= ds->max_ctx) return -1;
    size_t V = ds->spec.vocab, D = ds->spec.width, H = ds->spec.heads, HKV = ds->spec.kvheads;
    size_t dh = D / H, half = dh / 2u, FF = ds->spec.ff;
    size_t S = ds->spec.mpk_states, R = ds->spec.wedge_rank, P = (R * (R - 1u)) / 2u;
    if ((size_t)token >= V) return -2;
    float eps = (float)ds->spec.rms_eps;
    float scale = 1.0f / sqrtf((float)dh);
    size_t pos = ds->pos;

    const float *er = ds->embed + (size_t)token * D;
    if (ds->feat_emb && ds->spec.feat_gate != 0.0) {
        float fg = (float)ds->spec.feat_gate;
        const float *fr = ds->feat_emb + (size_t)token * D;
        for (size_t c = 0u; c < D; ++c) ds->x[c] = er[c] + fg * fr[c];
    } else {
        memcpy(ds->x, er, D * sizeof(float));
    }

    const float *ct = ds->rope_cos + pos * half;
    const float *st = ds->rope_sin + pos * half;

    for (size_t l = 0u; l < ds->spec.layers; ++l) {
        amix_dec_layer *dl = &ds->layers[l];
        rms_1row_avx2(D, eps, ds->x, dl->norm1, ds->n1);

        if (dl->kind == AMIX_GQA) {
            /* Single fused QKV GEMV dispatch (reads n1 ONCE, 1 barrier instead of 3!) */
            dec_gemv(ds, (H + 2u * HKV) * dh, D, &dl->wqkv, ds->n1, ds->qkv);
            float *dq = ds->qkv;
            float *dk = dq + H * dh;
            float *dv = dk + HKV * dh;
            for (size_t h = 0u; h < H; ++h) {
                float *x1 = dq + h * dh, *x2 = x1 + half;
                size_t k = 0u;
#ifdef AMIX_X86_AVX2
                for (; k + 8u <= half; k += 8u) {
                    __m256 a = _mm256_loadu_ps(x1 + k), b2 = _mm256_loadu_ps(x2 + k);
                    __m256 c = _mm256_loadu_ps(ct + k), s  = _mm256_loadu_ps(st + k);
                    _mm256_storeu_ps(x1 + k, _mm256_sub_ps(_mm256_mul_ps(a, c), _mm256_mul_ps(b2, s)));
                    _mm256_storeu_ps(x2 + k, _mm256_add_ps(_mm256_mul_ps(b2, c), _mm256_mul_ps(a, s)));
                }
#endif
                for (; k < half; ++k) {
                    float a = x1[k], b2 = x2[k];
                    x1[k] = a * ct[k] - b2 * st[k];
                    x2[k] = b2 * ct[k] + a * st[k];
                }
            }
            for (size_t kh = 0u; kh < HKV; ++kh) {
                float *x1 = dk + kh * dh, *x2 = x1 + half;
                size_t k = 0u;
#ifdef AMIX_X86_AVX2
                for (; k + 8u <= half; k += 8u) {
                    __m256 a = _mm256_loadu_ps(x1 + k), b2 = _mm256_loadu_ps(x2 + k);
                    __m256 c = _mm256_loadu_ps(ct + k), s  = _mm256_loadu_ps(st + k);
                    _mm256_storeu_ps(x1 + k, _mm256_sub_ps(_mm256_mul_ps(a, c), _mm256_mul_ps(b2, s)));
                    _mm256_storeu_ps(x2 + k, _mm256_add_ps(_mm256_mul_ps(b2, c), _mm256_mul_ps(a, s)));
                }
#endif
                for (; k < half; ++k) {
                    float a = x1[k], b2 = x2[k];
                    x1[k] = a * ct[k] - b2 * st[k];
                    x2[k] = b2 * ct[k] + a * st[k];
                }
            }
            if (ds->kv_mode == AMIX_DEC_KV_Q8_0) {
                size_t nb = bcir_asm_q8_blocks_per_row(dh);
                size_t q8_row = nb * BCIR_ASM_Q8_BLK;
                for (size_t kh = 0u; kh < HKV; ++kh) {
                    size_t slot = kh * ds->max_ctx + pos;
                    bcir_asm_avx2_q8_kv_pack_row(dh, dk + kh * dh, dl->k_q8 + slot * q8_row, dl->k_q8_sc + slot * nb);
                    bcir_asm_avx2_q8_kv_pack_row(dh, dv + kh * dh, dl->v_q8 + slot * q8_row, dl->v_q8_sc + slot * nb);
                }
                bcir_asm_avx2_gqa_headmajor_q8_decode_pool(
                    ds->pool, H, HKV, dh, pos + 1u, ds->max_ctx, scale,
                    dq, dl->k_q8, dl->k_q8_sc, dl->v_q8, dl->v_q8_sc, ds->ctx);
            } else if (ds->kv_mode == AMIX_DEC_KV_F16C) {
                for (size_t kh = 0u; kh < HKV; ++kh) {
                    bcir_asm_avx2_f16c_pack_fp16(dh, dk + kh * dh, dl->k_f16 + (kh * ds->max_ctx + pos) * dh);
                    bcir_asm_avx2_f16c_pack_fp16(dh, dv + kh * dh, dl->v_f16 + (kh * ds->max_ctx + pos) * dh);
                }
                bcir_asm_avx2_gqa_headmajor_f16c_decode_pool(
                    ds->pool, H, HKV, dh, pos + 1u, ds->max_ctx, scale,
                    dq, dl->k_f16, dl->v_f16, ds->ctx);
            } else {
                for (size_t kh = 0u; kh < HKV; ++kh) {
                    memcpy(dl->k_f32 + (kh * ds->max_ctx + pos) * dh, dk + kh * dh, dh * sizeof(float));
                    memcpy(dl->v_f32 + (kh * ds->max_ctx + pos) * dh, dv + kh * dh, dh * sizeof(float));
                }
                bcir_asm_avx2_gqa_headmajor_fp32_decode_pool(
                    ds->pool, H, HKV, dh, pos + 1u, ds->max_ctx, scale,
                    dq, dl->k_f32, dl->v_f32, ds->ctx);
            }
        } else if (dl->kind == AMIX_MPK) {
            /* Single fused QKV+wr GEMV dispatch (1 barrier instead of 4!) */
            dec_gemv(ds, 3u * H * dh + H, D, &dl->wqkv, ds->n1, ds->qkv);
            const float *dq = ds->qkv;
            const float *dk = dq + H * dh;
            const float *dv = dk + H * dh;
            const float *drpre = dv + H * dh;
            double sc = 1.0 / sqrt((double)dh);
            for (size_t h = 0u; h < H; ++h) {
                const float *qh = dq + h * dh, *kh = dk + h * dh, *vh = dv + h * dh;
                const double *Ah = dl->mpk_A + h * S * S;
                const double *Uh = dl->mpk_U + h * S * dh;
                double *alp = dl->mpk_alpha + h * S;
                double *Mh = dl->mpk_M + h * S * dh;
                double *Ph = dl->mpk_P + h * S;
                double rv = (double)drpre[h] + (double)dl->mpk_br[h];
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
                for (size_t j = 0u; j < S; ++j) lp[j] = (pi[j] > 0.0) ? (log(pi[j]) + phi[j]) : -1e300;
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
                rms_1row_avx2(dh, eps, y_raw, dl->o_norm, ds->ctx + h * dh);
            }
        } else if (AMIX_IS_WEDGE(dl->kind)) {
            dec_gemv(ds, R, D, &dl->wz, ds->n1, ds->wz);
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
            dec_gemv(ds, D, P, &dl->wp, ds->wp, ds->wg);
            dec_gemv_add(ds, D, R, &dl->wc, ds->wc, ds->wg);
            if (dl->kind == AMIX_WEDGE_GNORM || dl->kind == AMIX_WEDGE_GNORM_T1) {
                if (dl->kind == AMIX_WEDGE_GNORM_T1 && pos == 0u) {
                    memset(ds->wg, 0, D * sizeof(float));
                } else {
                    rms_1row_avx2(D, eps, ds->wg, dl->o_norm, ds->x_tmp);
                    memcpy(ds->wg, ds->x_tmp, D * sizeof(float));
                }
            }
            dec_gemv(ds, D, D, &dl->wa, ds->n1, ds->wa);
            dec_gemv_add(ds, D, D, &dl->wb, ds->wg, ds->wa);
            if (dl->kind == AMIX_WEDGE_ONORM) {
                for (size_t c = 0u; c < D; ++c) {
                    float ap = ds->wa[c];
                    float al = (ap >= 0.0f) ? (1.0f / (1.0f + expf(-ap))) : (expf(ap) / (1.0f + expf(ap)));
                    ds->x_tmp[c] = al * ds->n1[c] + (1.0f - al) * ds->wg[c];
                }
                rms_1row_avx2(D, eps, ds->x_tmp, dl->o_norm, ds->ctx);
            } else {
                for (size_t c = 0u; c < D; ++c) {
                    float ap = ds->wa[c];
                    float al = (ap >= 0.0f) ? (1.0f / (1.0f + expf(-ap))) : (expf(ap) / (1.0f + expf(ap)));
                    ds->ctx[c] = al * ds->n1[c] + (1.0f - al) * ds->wg[c];
                }
            }
        }

        /* Residual-accumulating Wo GEMV (zero x_tmp copy!) */
        dec_gemv_add(ds, D, D, &dl->wo, ds->ctx, ds->x);

        /* AVX2 RMSNorm + Fused SwiGLU GEMV (1 barrier, zero scalar expf!) + Residual-Add Wdown */
        rms_1row_avx2(D, eps, ds->x, dl->norm2, ds->n2);
        dec_swiglu_gemv(ds, FF, D, &dl->wgate, &dl->wup, ds->n2, ds->h);
        dec_gemv_add(ds, D, FF, &dl->wdown, ds->h, ds->x);
    }

    rms_1row_avx2(D, eps, ds->x, ds->final_norm, ds->x_tmp);
    if (logits_out != NULL) {
        dec_gemv(ds, V, D, &ds->lm_head, ds->x_tmp, logits_out);
    }
    ds->pos++;
    return 0;
}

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
        if (AMIX_IS_WEDGE(kind)) has_wedge = 1;
    }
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
    m->prepack_valid = 0;
    return (ok == m->n_params) ? 0 : -4;
}
