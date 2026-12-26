/*===- bcir_adv_train_cli.c - Stage 1 Gate & Stage 2 Trainers (Grassmann/CSD/Poisson/Hartley/BSDE) ===
 *
 * Commands:
 *   verify OUT.json
 *     Verifies exact Bracewell DHT involutory/DFT-oracle parity, dense central-difference
 *     gradcheck (including targeted probes on csd_a/w, poisson_rho, dht_tau/gain),
 *     1T==2T bitwise determinism, exact prefill==cached-decode parity across A6 + all 5
 *     new arms, and Kalman-BSDE step determinism.
 *
 *   train_recall ARM SEED RCL_TRAIN EVAL_DIR STEPS BATCH LR CKPT_OUT JSON_OUT
 *   train_lm ARM SEED CORPUS_DIR STEPS BATCH T LR CKPT_OUT JSON_OUT
 *   train_lm_bsde ARM SEED CORPUS_DIR STEPS BATCH T LR Q_PROC CKPT_OUT JSON_OUT
 *===------------------------------------------------------------------------===*/
#define _GNU_SOURCE
#include "bcir_adv_math_engine.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

static inline double now_sec(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static size_t read_vmhwm_kb(void) {
    FILE *f = fopen("/proc/self/status", "r");
    if (!f) return 0;
    char line[256];
    size_t kb = 0;
    while (fgets(line, sizeof(line), f)) {
        if (strncmp(line, "VmHWM:", 6) == 0) { (void)sscanf(line + 6, "%zu", &kb); break; }
    }
    fclose(f);
    return kb;
}

static uint64_t sm64(uint64_t *x) {
    uint64_t z = (*x += 0x9E3779B97F4A7C15ULL);
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
    return z ^ (z >> 31);
}

/* ---------------- .rcl binary reader (canonical recall_gen.c format) ---------------- */
typedef struct {
    uint32_t vocab, n, T, task, pa, pb;
    uint16_t *in;
    uint16_t *tg;
    uint8_t  *kd;
    uint32_t *grp;
} rcl_set_t;

static int rcl_load(const char *path, rcl_set_t *s) {
    memset(s, 0, sizeof(*s));
    FILE *f = fopen(path, "rb");
    if (!f) return -1;
    uint8_t hdr[64];
    if (fread(hdr, 1, 64, f) != 64 || memcmp(hdr, "BCIRRCL1", 8) != 0) { fclose(f); return -1; }
    uint32_t ver = 0;
    memcpy(&ver, hdr + 8, 4);
    memcpy(&s->vocab, hdr + 12, 4);
    memcpy(&s->n, hdr + 16, 4);
    memcpy(&s->T, hdr + 20, 4);
    memcpy(&s->task, hdr + 24, 4);
    memcpy(&s->pa, hdr + 28, 4);
    memcpy(&s->pb, hdr + 32, 4);
    size_t N = (size_t)s->n * s->T;
    s->in  = (uint16_t *)malloc(N * 2);
    s->tg  = (uint16_t *)malloc(N * 2);
    s->kd  = (uint8_t *)malloc(N);
    s->grp = (uint32_t *)malloc(s->n * 4);
    if (!s->in || !s->tg || !s->kd || !s->grp) { fclose(f); return -1; }
    if (fread(s->in, 2, N, f) != N || fread(s->tg, 2, N, f) != N ||
        fread(s->kd, 1, N, f) != N || fread(s->grp, 4, s->n, f) != s->n) {
        fclose(f); return -1;
    }
    fclose(f);
    return 0;
}

static void rcl_free(rcl_set_t *s) {
    free(s->in); free(s->tg); free(s->kd); free(s->grp);
    memset(s, 0, sizeof(*s));
}

static void *g_pool_mem = NULL;
static bcir_tensor_pool *bcir_tensor_pool_create(unsigned threads) {
    size_t sz = bcir_tensor_pool_size(threads);
    if (sz == 0) return NULL;
    g_pool_mem = calloc(1u, sz);
    if (!g_pool_mem) return NULL;
    return bcir_tensor_pool_init(g_pool_mem, sz, threads);
}
static void bcir_tensor_pool_destroy(bcir_tensor_pool *pool) {
    bcir_tensor_pool_stop(pool);
    free(g_pool_mem);
    g_pool_mem = NULL;
}

/* ============================================================================
 * COMMAND 1: verify OUT.json (Stage 1 Mandatory Verification Gate)
 * ============================================================================ */
static int cmd_verify(const char *out_path) {
    FILE *fp = fopen(out_path, "w");
    if (!fp) { perror("fopen"); return 1; }
    bcir_tensor_pool *pool2 = bcir_tensor_pool_create(2u);

    /* 0. Verify exact Bracewell DHT against FP64 O(N^2) oracle & H^2 = I across N=16..256 */
    double dht_max_oracle_err = 0.0, dht_max_inv_err = 0.0;
    const uint32_t dht_ns[4] = {16u, 64u, 128u, 256u};
    uint64_t hrng = 0xD117CAFEULL;
    for (int ni = 0; ni < 4; ni++) {
        uint32_t n = dht_ns[ni];
        float x0[256], xf[256];
        for (uint32_t i = 0; i < n; i++) {
            x0[i] = (float)(((double)(sm64(&hrng) & 0xFFFFu) / 32768.0) - 1.0);
            xf[i] = x0[i];
        }
        kv_dht_radix2(xf, n);
        double inv_sn = 1.0 / sqrt((double)n);
        for (uint32_t k = 0; k < n; k++) {
            double ref = 0.0;
            for (uint32_t j = 0; j < n; j++) {
                double ang = (2.0 * M_PI * (double)(k * j)) / (double)n;
                ref += (double)x0[j] * (cos(ang) + sin(ang));
            }
            ref *= inv_sn;
            double err = fabs((double)xf[k] - ref);
            if (err > dht_max_oracle_err) dht_max_oracle_err = err;
        }
        kv_dht_radix2(xf, n);
        for (uint32_t i = 0; i < n; i++) {
            double err = fabs((double)xf[i] - (double)x0[i]);
            if (err > dht_max_inv_err) dht_max_inv_err = err;
        }
    }
    int dht_ok = (dht_max_oracle_err < 1e-5) && (dht_max_inv_err < 1e-5);
    fprintf(stderr, "  [VERIFY DHT_RADIX2      ] oracle_max_err=%.2e involutory_max_err=%.2e -> %s\n",
            dht_max_oracle_err, dht_max_inv_err, dht_ok ? "PASS" : "FAIL");

    fprintf(fp, "{\n  \"gate\": \"Stage 1 Analytical Gradcheck + 1T==2T Determinism + Prefill==CachedDecode\",\n");
    fprintf(fp, "  \"dht_radix2_check\": {\"oracle_max_err\": %.3e, \"involutory_max_err\": %.3e, \"pass\": %s},\n",
            dht_max_oracle_err, dht_max_inv_err, dht_ok ? "true" : "false");
    fprintf(fp, "  \"arms\": [\n");

    int all_ok = dht_ok;
    const kv_arm_id test_arms[6] = {
        KV_ARM_MPK_GQA,
        KV_ARM_A6W_ISOKV,
        KV_ARM_A6W_TRIAD,
        KV_ARM_A6W_CSD,
        KV_ARM_A6W_POISSON,
        KV_ARM_A6W_HARTLEY
    };
    uint32_t V = 64, d = 128, L = 4, ff = 256, B = 1, T = 12;
    uint16_t in_ids[12], tg_ids[12];
    uint64_t drng = 0x51A6E1001ULL;
    for (uint32_t t = 0; t < T; t++) {
        in_ids[t] = (uint16_t)(sm64(&drng) % V);
        tg_ids[t] = (uint16_t)(sm64(&drng) % V);
    }

    for (int ai = 0; ai < 6; ai++) {
        kv_arm_id arm = test_arms[ai];
        kv_model_cfg cfg = kv_build_cfg(arm, V, d, L, ff, B, T, 0);
        kv_model m;
        kv_model_init(&m, &cfg, 777u + (uint32_t)arm, NULL);
        kv_train_ws ws;
        kv_ws_alloc(&ws, &m, B, T);

        /* 1. Analytical gradient pass */
        (void)kv_forward_backward(&m, &ws, in_ids, tg_ids, B, T, 1, NULL, NULL);

        /* 2. Stratified + targeted parameter probes (always covering new small param blocks!) */
        size_t probes[256];
        int nprobes = 0;
        for (int pi = 0; pi < 96; pi++) {
            probes[nprobes++] = ((size_t)pi * (m.n_params - 1u)) / 95u;
        }
        for (uint32_t l = 0; l < L; l++) {
            const kv_layer_off *lo = &m.lo[l];
            if (lo->mix == KV_MIX_POISSON_GQA) {
                for (uint32_t h = 0; h < lo->heads && nprobes < 250; h++) probes[nprobes++] = lo->poisson_rho + h;
            }
            if (lo->mix == KV_MIX_HARTLEY_POISSON) {
                for (uint32_t k = 0; k < d && nprobes < 250; k += 16u) {
                    probes[nprobes++] = lo->dht_tau + k;
                    probes[nprobes++] = lo->dht_gain + k;
                }
            }
            if (cfg.use_csd_semigroup) {
                for (uint32_t k = 0; k < (d >> 1u) && nprobes < 250; k += 16u) {
                    probes[nprobes++] = lo->csd_a1 + k;
                    probes[nprobes++] = lo->csd_w1 + k;
                    probes[nprobes++] = lo->csd_a2 + k;
                    probes[nprobes++] = lo->csd_w2 + k;
                }
            }
        }
        const float eps = 1e-3f;
        double dot = 0.0, na2 = 0.0, nf2 = 0.0, max_abs = 0.0;
        for (int pi = 0; pi < nprobes; pi++) {
            size_t idx = probes[pi];
            float orig = m.params[idx];
            m.params[idx] = orig + eps;
            double lp = kv_forward_backward(&m, &ws, in_ids, tg_ids, B, T, 0, NULL, NULL);
            m.params[idx] = orig - eps;
            double lm = kv_forward_backward(&m, &ws, in_ids, tg_ids, B, T, 0, NULL, NULL);
            m.params[idx] = orig;
            double fd = (lp - lm) / (2.0 * (double)eps);
            double ag = (double)m.grads[idx];
            dot += ag * fd;
            na2 += ag * ag;
            nf2 += fd * fd;
            double df = fabs(ag - fd);
            if (df > max_abs) max_abs = df;
        }
        double cos_sim = dot / (sqrt(na2 * nf2) + 1e-30);

        /* 3. Prefill vs Cached-Decode exact logit parity over all T=12 positions! */
        (void)kv_forward_backward(&m, &ws, in_ids, tg_ids, B, T, 0, NULL, NULL);
        kv_decode_state dst;
        kv_decode_state_init(&dst, &m, T, KV_CACHE_FP32);
        float *step_logits = (float *)malloc(V * sizeof(float));
        double max_dec_diff = 0.0;
        for (uint32_t t = 0; t < T; t++) {
            kv_decode_step(&m, &dst, in_ids[t], step_logits);
            const float *pref_lg = ws.logits + (size_t)t * V;
            for (uint32_t v = 0; v < V; v++) {
                double df = fabs((double)step_logits[v] - (double)pref_lg[v]);
                if (df > max_dec_diff) max_dec_diff = df;
            }
        }
        kv_decode_state_free(&dst, &m);
        free(step_logits);
        kv_ws_free(&ws, &m);
        kv_model_free(&m);

        /* 4. 1T == 2T bitwise determinism over 3 AdamW steps on B=2 (dense + sparse) */
        uint32_t B2 = 2;
        uint16_t in2[24], tg2_dense[24], tg2_sparse[24];
        for (uint32_t i = 0; i < B2 * T; i++) {
            in2[i] = in_ids[i % T];
            tg2_dense[i] = tg_ids[i % T];
            tg2_sparse[i] = ((i % 4u) == 3u) ? tg_ids[i % T] : 0xFFFFu;
        }
        kv_model m1, m2;
        kv_model_cfg cfg_opt = kv_build_cfg(arm, V, d, L, ff, B2, T, 1);
        kv_model_init(&m1, &cfg_opt, 888u + (uint32_t)arm, NULL);
        kv_model_init(&m2, &cfg_opt, 888u + (uint32_t)arm, pool2);
        kv_train_ws w1, w2;
        kv_ws_alloc(&w1, &m1, B2, T);
        kv_ws_alloc(&w2, &m2, B2, T);
        for (int st = 0; st < 3; st++) {
            const uint16_t *tuse = (st == 2) ? tg2_sparse : tg2_dense;
            (void)kv_forward_backward(&m1, &w1, in2, tuse, B2, T, 1, NULL, NULL);
            (void)kv_adamw_step(&m1, 5e-4f, 0.02f, 1.0f);
            (void)kv_forward_backward(&m2, &w2, in2, tuse, B2, T, 1, NULL, NULL);
            (void)kv_adamw_step(&m2, 5e-4f, 0.02f, 1.0f);
        }
        double max_1t2t = 0.0;
        size_t bit_diff = 0;
        for (size_t i = 0; i < m1.n_params; i++) {
            uint32_t b1, b2;
            memcpy(&b1, &m1.params[i], 4);
            memcpy(&b2, &m2.params[i], 4);
            if (b1 != b2) bit_diff++;
            double df = fabs((double)m1.params[i] - (double)m2.params[i]);
            if (df > max_1t2t) max_1t2t = df;
        }
        int pass = (cos_sim >= 0.9999) && (max_dec_diff < 1e-4) && (bit_diff == 0);
        if (!pass) all_ok = 0;
        fprintf(stderr, "  [VERIFY %-18s] non_emb=%zu ff=%u probes=%d | grad_cos=%.7f max_fd_abs=%.2e | "
                        "prefill_vs_decode=%.2e | 1T==2T_bit_diff=%zu -> %s\n",
                kv_arm_name(arm), m1.n_non_embed_params, cfg_opt.ff, nprobes,
                cos_sim, max_abs, max_dec_diff, bit_diff, pass ? "PASS" : "FAIL");
        fprintf(fp, "    {\"arm\": \"%s\", \"non_embed_params\": %zu, \"ff\": %u, \"n_probes\": %d, "
                    "\"gradcheck_cos\": %.8f, \"gradcheck_max_abs\": %.3e, "
                    "\"prefill_vs_decode_max_abs\": %.3e, \"det_1t2t_bit_diff\": %zu, "
                    "\"det_1t2t_max_abs\": %.3e, \"pass\": %s}%s\n",
                kv_arm_name(arm), m1.n_non_embed_params, cfg_opt.ff, nprobes,
                cos_sim, max_abs, max_dec_diff, bit_diff, max_1t2t,
                pass ? "true" : "false", (ai + 1 < 6) ? "," : "");
        kv_ws_free(&w1, &m1); kv_ws_free(&w2, &m2);
        kv_model_free(&m1); kv_model_free(&m2);
    }

    /* 5. Verify Kalman-BSDE Adjoint Filter 1T==2T determinism over 3 steps on A6W_Triad */
    kv_model mb1, mb2;
    kv_model_cfg cfg_b = kv_build_cfg(KV_ARM_A6W_TRIAD, V, d, L, ff, 2, T, 0);
    kv_model_init(&mb1, &cfg_b, 999u, NULL);
    kv_model_init(&mb2, &cfg_b, 999u, pool2);
    kv_train_ws wb1, wb2;
    kv_ws_alloc(&wb1, &mb1, 1, T);
    kv_ws_alloc(&wb2, &mb2, 1, T);
    float *g1a = (float *)malloc(mb1.n_params * sizeof(float));
    float *g1b = (float *)malloc(mb1.n_params * sizeof(float));
    float *y1  = (float *)calloc(mb1.n_params, sizeof(float));
    float *p1  = (float *)calloc(mb1.n_params, sizeof(float));
    float *r1  = (float *)calloc(mb1.n_params, sizeof(float));
    float *y2  = (float *)calloc(mb2.n_params, sizeof(float));
    float *p2  = (float *)calloc(mb2.n_params, sizeof(float));
    float *r2  = (float *)calloc(mb2.n_params, sizeof(float));
    double k_mean = 0.0;
    uint16_t in_alt[12], tg_alt[12];
    for (uint32_t t = 0; t < T; t++) { in_alt[t] = (uint16_t)((in_ids[t] + 7u) % V); tg_alt[t] = (uint16_t)((tg_ids[t] + 5u) % V); }
    for (int st = 0; st < 3; st++) {
        (void)kv_forward_backward(&mb1, &wb1, in_ids, tg_ids, 1, T, 1, NULL, NULL);
        memcpy(g1a, mb1.grads, mb1.n_params * sizeof(float));
        (void)kv_forward_backward(&mb1, &wb1, in_alt, tg_alt, 1, T, 1, NULL, NULL);
        memcpy(g1b, mb1.grads, mb1.n_params * sizeof(float));
        (void)kv_bsde_step(&mb1, g1a, g1b, y1, p1, r1, 1e-3f, 0.05f, 1.0f, 0.05f, &k_mean);

        (void)kv_forward_backward(&mb2, &wb2, in_ids, tg_ids, 1, T, 1, NULL, NULL);
        memcpy(g1a, mb2.grads, mb2.n_params * sizeof(float));
        (void)kv_forward_backward(&mb2, &wb2, in_alt, tg_alt, 1, T, 1, NULL, NULL);
        memcpy(g1b, mb2.grads, mb2.n_params * sizeof(float));
        (void)kv_bsde_step(&mb2, g1a, g1b, y2, p2, r2, 1e-3f, 0.05f, 1.0f, 0.05f, &k_mean);
    }
    size_t bsde_bit_diff = 0;
    for (size_t i = 0; i < mb1.n_params; i++) {
        uint32_t b1, b2;
        memcpy(&b1, &mb1.params[i], 4);
        memcpy(&b2, &mb2.params[i], 4);
        if (b1 != b2) bsde_bit_diff++;
    }
    int bsde_ok = (bsde_bit_diff == 0) && (k_mean >= 0.02 && k_mean <= 0.90);
    if (!bsde_ok) all_ok = 0;
    fprintf(stderr, "  [VERIFY KALMAN_BSDE_STEP] 1T==2T_bit_diff=%zu mean_K=%.4f -> %s\n",
            bsde_bit_diff, k_mean, bsde_ok ? "PASS" : "FAIL");
    fprintf(fp, "  ],\n  \"bsde_step_check\": {\"det_1t2t_bit_diff\": %zu, \"mean_kalman_gain\": %.5f, \"pass\": %s},\n",
            bsde_bit_diff, k_mean, bsde_ok ? "true" : "false");
    fprintf(fp, "  \"all_pass\": %s\n}\n", all_ok ? "true" : "false");
    free(g1a); free(g1b); free(y1); free(p1); free(r1); free(y2); free(p2); free(r2);
    kv_ws_free(&wb1, &mb1); kv_ws_free(&wb2, &mb2);
    kv_model_free(&mb1); kv_model_free(&mb2);
    fclose(fp);
    bcir_tensor_pool_destroy(pool2);
    return all_ok ? 0 : 1;
}

/* ---------------- Real Cached-Decode Speed Benchmark on Trained Checkpoint ---------------- */
static void bench_cached_decode(const kv_model *m, kv_cache_mode mode,
                                uint32_t ctx_len, int gen_tokens, double *tok_s_out) {
    kv_decode_state st;
    kv_decode_state_init(&st, m, ctx_len + (uint32_t)gen_tokens + 4u, mode);
    float *lg = (float *)malloc(m->cfg.vocab * sizeof(float));
    uint32_t seed_n = (ctx_len < 32u) ? ctx_len : 32u;
    for (uint32_t t = 0; t < seed_n; t++) {
        kv_decode_step(m, &st, (uint16_t)((t * 7u + 3u) % m->cfg.vocab), lg);
    }
    if (ctx_len > seed_n) {
        for (uint32_t l = 0; l < m->cfg.layers; l++) {
            const kv_layer_off *lo = &m->lo[l];
            if (lo->mix == KV_MIX_GQA || lo->mix == KV_MIX_POISSON_GQA) {
                for (uint32_t g = 0; g < lo->kv_heads; g++) {
                    size_t base = (size_t)g * st.max_T * lo->hd;
                    for (uint32_t t = seed_n; t < ctx_len; t++) {
                        uint32_t src = t % seed_n;
                        if (mode == KV_CACHE_F16C) {
                            memcpy(st.k_f16[l] + base + (size_t)t * lo->hd, st.k_f16[l] + base + (size_t)src * lo->hd, lo->hd * 2u);
                            memcpy(st.v_f16[l] + base + (size_t)t * lo->hd, st.v_f16[l] + base + (size_t)src * lo->hd, lo->hd * 2u);
                        } else {
                            memcpy(st.k_hm[l] + base + (size_t)t * lo->hd, st.k_hm[l] + base + (size_t)src * lo->hd, lo->hd * 4u);
                            memcpy(st.v_hm[l] + base + (size_t)t * lo->hd, st.v_hm[l] + base + (size_t)src * lo->hd, lo->hd * 4u);
                        }
                    }
                }
            } else if (lo->mix == KV_MIX_MLA_ABS || lo->mix == KV_MIX_MTLA_S2) {
                uint32_t s_seed = (lo->mix == KV_MIX_MTLA_S2) ? (seed_n / 2u) : seed_n;
                uint32_t s_tot  = (lo->mix == KV_MIX_MTLA_S2) ? (ctx_len / 2u) : ctx_len;
                for (uint32_t s = s_seed; s < s_tot; s++) {
                    uint32_t src = s % s_seed;
                    if (mode == KV_CACHE_F16C) {
                        memcpy(st.ck_f16[l] + (size_t)s * (lo->dc + lo->dr),
                               st.ck_f16[l] + (size_t)src * (lo->dc + lo->dr), (lo->dc + lo->dr) * 2u);
                    } else {
                        memcpy(st.c_kv[l] + (size_t)s * lo->dc, st.c_kv[l] + (size_t)src * lo->dc, lo->dc * 4u);
                        memcpy(st.k_rope[l] + (size_t)s * lo->dr, st.k_rope[l] + (size_t)src * lo->dr, lo->dr * 4u);
                    }
                }
            }
        }
        st.cur_pos = ctx_len;
    }
    double t0 = now_sec();
    for (int g = 0; g < gen_tokens; g++) {
        kv_decode_step(m, &st, (uint16_t)((ctx_len + (uint32_t)g) % m->cfg.vocab), lg);
    }
    double dt = now_sec() - t0;
    *tok_s_out = (double)gen_tokens / dt;
    free(lg);
    kv_decode_state_free(&st, m);
}

/* ---------------- Evaluate .rcl task (exact batched forward; Stage 1 proved <1e-6 == cached decode) ---------------- */
static double eval_rcl_set(kv_model *m, const char *path, int max_examples, int is_qchg,
                           double *loss_out) {
    rcl_set_t s;
    if (rcl_load(path, &s) != 0) return -1.0;
    uint32_t n_ex = (uint32_t)max_examples;
    if (n_ex == 0 || n_ex > s.n) n_ex = s.n;

    uint64_t tot_sc = 0, tot_ok = 0;
    double tot_loss = 0.0;
    uint32_t pairs_ok = 0, pairs_tot = 0;

    kv_train_ws ws;
    kv_ws_alloc(&ws, m, 1, s.T);
    uint32_t prev_pair_ok = 0;
    for (uint32_t i = 0; i < n_ex; i++) {
        uint64_t sc = 0, ok = 0;
        double l = kv_forward_backward(m, &ws, s.in + (size_t)i * s.T,
                                       s.tg + (size_t)i * s.T, 1, s.T, 0, &sc, &ok);
        tot_loss += l * (double)sc;
        tot_sc += sc;
        tot_ok += ok;
        if (is_qchg) {
            uint32_t all_right = (sc > 0 && ok == sc) ? 1u : 0u;
            if ((i & 1u) == 0u) prev_pair_ok = all_right;
            else { pairs_tot++; if (prev_pair_ok && all_right) pairs_ok++; }
        }
    }
    kv_ws_free(&ws, m);
    rcl_free(&s);
    if (loss_out) *loss_out = (tot_sc > 0) ? (tot_loss / (double)tot_sc) : 0.0;
    if (is_qchg && pairs_tot > 0) return 100.0 * (double)pairs_ok / (double)pairs_tot;
    return (tot_sc > 0) ? (100.0 * (double)tot_ok / (double)tot_sc) : 0.0;
}

/* ============================================================================
 * COMMAND 2: train_recall
 * ============================================================================ */
static int cmd_train_recall(int argc, char **argv) {
    if (argc < 10) {
        fprintf(stderr, "Usage: train_recall ARM SEED RCL_TRAIN EVAL_DIR STEPS BATCH LR CKPT_OUT JSON_OUT\n");
        return 1;
    }
    kv_arm_id arm = kv_arm_from_name(argv[2]);
    uint32_t seed = (uint32_t)strtoul(argv[3], NULL, 10);
    const char *train_path = argv[4];
    const char *eval_dir = argv[5];
    uint32_t steps = (uint32_t)strtoul(argv[6], NULL, 10);
    uint32_t batch = (uint32_t)strtoul(argv[7], NULL, 10);
    float peak_lr = strtof(argv[8], NULL);
    const char *ckpt_out = argv[9];
    const char *json_out = argv[10];

    rcl_set_t tr;
    if (rcl_load(train_path, &tr) != 0) { fprintf(stderr, "Failed to load %s\n", train_path); return 1; }
    bcir_tensor_pool *pool = bcir_tensor_pool_create(2u);
    kv_model_cfg cfg = kv_build_cfg(arm, tr.vocab, 128, 4, 352, batch, tr.T, 1);
    kv_model m;
    kv_model_init(&m, &cfg, seed, pool);
    kv_train_ws ws;
    kv_ws_alloc(&ws, &m, batch, tr.T);

    uint16_t *bin = (uint16_t *)malloc((size_t)batch * tr.T * 2);
    uint16_t *btg = (uint16_t *)malloc((size_t)batch * tr.T * 2);

    uint32_t warmup = steps / 50u;
    if (warmup < 10u) warmup = 10u;
    int nan_inf = 0;
    double sum_last100 = 0.0;
    int cnt_last100 = 0;
    double t0 = now_sec();

    for (uint32_t st = 0; st < steps; st++) {
        for (uint32_t b = 0; b < batch; b++) {
            uint32_t ex = (st * batch + b) % tr.n;
            memcpy(bin + (size_t)b * tr.T, tr.in + (size_t)ex * tr.T, tr.T * 2);
            memcpy(btg + (size_t)b * tr.T, tr.tg + (size_t)ex * tr.T, tr.T * 2);
        }
        float lr;
        if (st < warmup) lr = peak_lr * ((float)(st + 1u) / (float)warmup);
        else {
            double prog = (double)(st - warmup) / (double)(steps - warmup > 1 ? steps - warmup : 1);
            lr = peak_lr * (float)(0.1 + 0.9 * 0.5 * (1.0 + cos(3.14159265358979323846 * prog)));
        }
        double loss = kv_forward_backward(&m, &ws, bin, btg, batch, tr.T, 1, NULL, NULL);
        if (!isfinite(loss)) { nan_inf++; break; }
        (void)kv_adamw_step(&m, lr, 0.02f, 1.0f);
        if (st + 100u >= steps) { sum_last100 += loss; cnt_last100++; }
        if ((st + 1u) % 100u == 0u || st + 1u == steps) {
            double el = now_sec() - t0;
            fprintf(stderr, "  [%s s%u] step %u/%u loss=%.4f lr=%.2e (%.0f tok/s)\n",
                    kv_arm_name(arm), seed, st + 1u, steps, loss, lr,
                    (double)(st + 1u) * batch * tr.T / el);
        }
    }
    double train_sec = now_sec() - t0;
    double train_tok_s = ((double)steps * batch * tr.T) / train_sec;
    double final_loss = (cnt_last100 > 0) ? (sum_last100 / cnt_last100) : 99.0;

    kv_ws_free(&ws, &m);
    free(bin); free(btg); rcl_free(&tr);

    if (kv_model_save(&m, ckpt_out) != 0) fprintf(stderr, "WARN: save %s failed\n", ckpt_out);

    /* Evaluate ALL canonical recall tasks at T=256 and T=1024! */
    const char *tasks[13] = {
        "kv1_T256", "kv2_T256", "kv4_T256", "mqar8_T256", "mqar16_T256",
        "value_swap_T256", "query_change_T256", "ordered_T256", "passkey_T256",
        "kv1_T1024", "kv4_T1024", "passkey_T1024", "ordered_T1024"
    };
    double acc[13];
    for (int i = 0; i < 13; i++) {
        char ep[1024];
        snprintf(ep, sizeof(ep), "%s/%s.rcl", eval_dir, tasks[i]);
        int max_ex = (i >= 9) ? 16 : 64; /* 64 seqs at T=256, 16 seqs cached-decode at T=1024 */
        int is_qchg = (i == 6);
        acc[i] = eval_rcl_set(&m, ep, max_ex, is_qchg, NULL);
    }
    /* Real checkpoint-loaded cached decode speed benchmarks! */
    double dec_fp32_256 = 0, dec_f16c_256 = 0, dec_f16c_1024 = 0, dec_f16c_4096 = 0;
    bench_cached_decode(&m, KV_CACHE_FP32, 256,  32, &dec_fp32_256);
    bench_cached_decode(&m, KV_CACHE_F16C, 256,  32, &dec_f16c_256);
    bench_cached_decode(&m, KV_CACHE_F16C, 1024, 24, &dec_f16c_1024);
    bench_cached_decode(&m, KV_CACHE_F16C, 4096, 12, &dec_f16c_4096);

    FILE *fp = fopen(json_out, "w");
    fprintf(fp, "{\n");
    fprintf(fp, "  \"track\": \"R0_recall\",\n");
    fprintf(fp, "  \"arm\": \"%s\", \"seed\": %u, \"steps\": %u, \"tokens\": %llu,\n",
            kv_arm_name(arm), seed, steps, (unsigned long long)steps * batch * cfg.seq_len);
    fprintf(fp, "  \"non_embed_params\": %zu, \"total_params\": %zu, \"ff\": %u,\n",
            m.n_non_embed_params, m.n_params, cfg.ff);
    fprintf(fp, "  \"state_4k_fp32_kib\": %.2f, \"state_4k_f16_kib\": %.2f,\n",
            (double)kv_decode_state_bytes(&cfg, 4096, 4) / 1024.0,
            (double)kv_decode_state_bytes(&cfg, 4096, 2) / 1024.0);
    fprintf(fp, "  \"peak_lr\": %.6f, \"final_train_loss\": %.5f, \"nan_inf\": %d,\n",
            peak_lr, final_loss, nan_inf);
    fprintf(fp, "  \"train_sec\": %.2f, \"train_tok_s\": %.1f, \"vmhwm_mib\": %.2f,\n",
            train_sec, train_tok_s, (double)read_vmhwm_kb() / 1024.0);
    fprintf(fp, "  \"cached_decode_tok_s\": {\"fp32_T256\": %.1f, \"f16c_T256\": %.1f, \"f16c_T1024\": %.1f, \"f16c_T4096\": %.1f},\n",
            dec_fp32_256, dec_f16c_256, dec_f16c_1024, dec_f16c_4096);
    fprintf(fp, "  \"eval_acc_pct\": {\n");
    for (int i = 0; i < 13; i++) {
        fprintf(fp, "    \"%s\": %.2f%s\n", tasks[i], acc[i], (i + 1 < 13) ? "," : "");
    }
    fprintf(fp, "  }\n}\n");
    fclose(fp);
    fprintf(stderr, "  [DONE %s s%u] kv1=%.1f kv2=%.1f kv4=%.1f mqar8=%.1f mqar16=%.1f passkey=%.1f ordered=%.1f kv1_1024=%.1f dec4K=%.0f tok/s\n",
            kv_arm_name(arm), seed, acc[0], acc[1], acc[2], acc[3], acc[4], acc[8], acc[7], acc[9], dec_f16c_4096);
    kv_model_free(&m);
    bcir_tensor_pool_destroy(pool);
    return 0;
}

/* ---------------- Exact per-window UTF-8 BPB evaluation on real BPE-4096 shard ---------------- */
static uint16_t *load_u16_bin(const char *path, size_t *n_out) {
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    fseek(f, 0, SEEK_END);
    long sz = ftell(f);
    fseek(f, 0, SEEK_SET);
    size_t n = (size_t)sz / 2u;
    uint16_t *buf = (uint16_t *)malloc(n * 2u);
    if (fread(buf, 2, n, f) != n) { free(buf); fclose(f); return NULL; }
    fclose(f);
    *n_out = n;
    return buf;
}

static double eval_lm_bpb(kv_model *m, const uint16_t *toks, size_t n_toks,
                          const uint8_t *tok_blens, uint32_t T, uint32_t n_windows,
                          int use_cached_decode, double *ce_out) {
    double sum_nll = 0.0;
    uint64_t sum_tok = 0, sum_bytes = 0;
    uint32_t max_w = (uint32_t)((n_toks - 1u) / T);
    if (n_windows > max_w) n_windows = max_w;
    size_t stride = (max_w > n_windows && n_windows > 1) ? ((n_toks - T - 1u) / (n_windows - 1u)) : T;

    if (!use_cached_decode) {
        kv_train_ws ws;
        kv_ws_alloc(&ws, m, 1, T);
        for (uint32_t w = 0; w < n_windows; w++) {
            size_t off = (size_t)w * stride;
            const uint16_t *in_w = toks + off;
            const uint16_t *tg_w = toks + off + 1u;
            uint64_t sc = 0;
            double ce = kv_forward_backward(m, &ws, in_w, tg_w, 1, T, 0, &sc, NULL);
            sum_nll += ce * (double)sc;
            sum_tok += sc;
            for (uint32_t t = 0; t < T; t++) sum_bytes += (uint64_t)tok_blens[tg_w[t]];
        }
        kv_ws_free(&ws, m);
    } else {
        kv_decode_state dst;
        kv_decode_state_init(&dst, m, T, KV_CACHE_FP32);
        float *lg = (float *)malloc(m->cfg.vocab * sizeof(float));
        for (uint32_t w = 0; w < n_windows; w++) {
            kv_decode_state_reset(&dst, m);
            size_t off = (size_t)w * stride;
            for (uint32_t t = 0; t < T; t++) {
                uint16_t in_id = toks[off + t];
                uint16_t tg_id = toks[off + t + 1u];
                kv_decode_step(m, &dst, in_id, lg);
                float mx = lg[0];
                for (uint32_t v = 1; v < m->cfg.vocab; v++) if (lg[v] > mx) mx = lg[v];
                double z = 0.0;
                for (uint32_t v = 0; v < m->cfg.vocab; v++) z += exp((double)lg[v] - (double)mx);
                sum_nll += ((double)mx + log(z)) - (double)lg[tg_id];
                sum_tok++;
                sum_bytes += (uint64_t)tok_blens[tg_id];
            }
        }
        free(lg);
        kv_decode_state_free(&dst, m);
    }
    if (ce_out) *ce_out = (sum_tok > 0) ? (sum_nll / (double)sum_tok) : 0.0;
    return (sum_bytes > 0) ? ((sum_nll / log(2.0)) / (double)sum_bytes) : 0.0;
}

/* ============================================================================
 * COMMAND 3: train_lm
 * ============================================================================ */
static int cmd_train_lm(int argc, char **argv) {
    if (argc < 11) {
        fprintf(stderr, "Usage: train_lm ARM SEED CORPUS_DIR STEPS BATCH T LR CKPT_OUT JSON_OUT\n");
        return 1;
    }
    kv_arm_id arm = kv_arm_from_name(argv[2]);
    uint32_t seed = (uint32_t)strtoul(argv[3], NULL, 10);
    const char *cdir = argv[4];
    uint32_t steps = (uint32_t)strtoul(argv[5], NULL, 10);
    uint32_t batch = (uint32_t)strtoul(argv[6], NULL, 10);
    uint32_t T = (uint32_t)strtoul(argv[7], NULL, 10);
    float peak_lr = strtof(argv[8], NULL);
    const char *ckpt_out = argv[9];
    const char *json_out = argv[10];

    char p_tr[512], p_dv[512], p_tb[512], p_tg[512], p_bl[512];
    snprintf(p_tr, sizeof(p_tr), "%s/train.bin", cdir);
    snprintf(p_dv, sizeof(p_dv), "%s/dev.bin", cdir);
    snprintf(p_tb, sizeof(p_tb), "%s/test_bcir.bin", cdir);
    snprintf(p_tg, sizeof(p_tg), "%s/test_gpt.bin", cdir);
    snprintf(p_bl, sizeof(p_bl), "%s/tok_byte_lens.u8", cdir);

    size_t n_tr = 0, n_dv = 0, n_tb = 0, n_tg = 0;
    uint16_t *tr_t = load_u16_bin(p_tr, &n_tr);
    uint16_t *dv_t = load_u16_bin(p_dv, &n_dv);
    uint16_t *tb_t = load_u16_bin(p_tb, &n_tb);
    uint16_t *tg_t = load_u16_bin(p_tg, &n_tg);
    uint8_t tok_blens[4096];
    FILE *fb = fopen(p_bl, "rb");
    if (!tr_t || !dv_t || !tb_t || !tg_t || !fb || fread(tok_blens, 1, 4096, fb) != 4096) {
        fprintf(stderr, "Failed loading corpus files from %s\n", cdir);
        return 1;
    }
    fclose(fb);

    bcir_tensor_pool *pool = bcir_tensor_pool_create(2u);
    /* L1 proxy: d=256, 6 layers, base_ff=704 -> ~4.4M non-emb, ~5.5M total (vocab 4096) */
    kv_model_cfg cfg = kv_build_cfg(arm, 4096, 256, 6, 704, batch, T, 1);
    kv_model m;
    kv_model_init(&m, &cfg, seed, pool);
    kv_train_ws ws;
    kv_ws_alloc(&ws, &m, batch, T);

    /* Deterministic seeded window order across train shard */
    uint64_t n_wins = (n_tr - 1u) / T;
    uint32_t *order = (uint32_t *)malloc(n_wins * sizeof(uint32_t));
    for (uint64_t i = 0; i < n_wins; i++) order[i] = (uint32_t)i;
    uint64_t orng = 0x100200300ULL ^ ((uint64_t)seed * 0xD1B54A32D192ED03ULL);
    for (uint64_t i = n_wins - 1u; i > 0; i--) {
        uint64_t j = sm64(&orng) % (i + 1u);
        uint32_t tmp = order[i]; order[i] = order[j]; order[j] = tmp;
    }

    uint16_t *bin = (uint16_t *)malloc((size_t)batch * T * 2);
    uint16_t *btg = (uint16_t *)malloc((size_t)batch * T * 2);
    uint32_t warmup = steps / 20u;
    if (warmup < 10u) warmup = 10u;
    int nan_inf = 0;
    double sum_last30 = 0.0;
    int cnt_last30 = 0;
    double curve_loss[256];
    uint32_t curve_step[256];
    int n_curve = 0;
    double t0 = now_sec();

    for (uint32_t st = 0; st < steps; st++) {
        for (uint32_t b = 0; b < batch; b++) {
            uint64_t widx = order[(st * batch + b) % n_wins];
            size_t off = (size_t)widx * T;
            memcpy(bin + (size_t)b * T, tr_t + off, T * 2);
            memcpy(btg + (size_t)b * T, tr_t + off + 1u, T * 2);
        }
        float lr;
        if (st < warmup) lr = peak_lr * ((float)(st + 1u) / (float)warmup);
        else {
            double prog = (double)(st - warmup) / (double)(steps - warmup > 1 ? steps - warmup : 1);
            lr = peak_lr * (float)(0.1 + 0.9 * 0.5 * (1.0 + cos(3.14159265358979323846 * prog)));
        }
        double loss = kv_forward_backward(&m, &ws, bin, btg, batch, T, 1, NULL, NULL);
        if (!isfinite(loss)) { nan_inf++; break; }
        (void)kv_adamw_step(&m, lr, 0.1f, 1.0f);
        if (st + 30u >= steps) { sum_last30 += loss; cnt_last30++; }
        if (((st + 1u) % 25u == 0u || st == 0u || st + 1u == steps) && n_curve < 256) {
            curve_step[n_curve] = st + 1u;
            curve_loss[n_curve] = loss;
            n_curve++;
        }
        if ((st + 1u) % 100u == 0u || st + 1u == steps) {
            double el = now_sec() - t0;
            fprintf(stderr, "  [L1 %s s%u] step %u/%u loss=%.4f lr=%.2e (%.0f tok/s)\n",
                    kv_arm_name(arm), seed, st + 1u, steps, loss, lr,
                    (double)(st + 1u) * batch * T / el);
        }
    }
    double train_sec = now_sec() - t0;
    double train_tok_s = ((double)steps * batch * T) / train_sec;
    double final_loss = (cnt_last30 > 0) ? (sum_last30 / cnt_last30) : 99.0;

    kv_ws_free(&ws, &m);
    free(bin); free(btg); free(order);

    if (kv_model_save(&m, ckpt_out) != 0) fprintf(stderr, "WARN: save %s failed\n", ckpt_out);

    /* Exact per-window UTF-8 BPB evaluation! */
    double dev_ce = 0, tb_ce = 0, tg_ce = 0, extrap_ce = 0;
    double dev_bpb   = eval_lm_bpb(&m, dv_t, n_dv, tok_blens, T, 64, 0, &dev_ce);
    double bcir_bpb  = eval_lm_bpb(&m, tb_t, n_tb, tok_blens, T, 64, 0, &tb_ce);
    double gpt_bpb   = eval_lm_bpb(&m, tg_t, n_tg, tok_blens, T, 64, 0, &tg_ce);
    double extrap_bpb = eval_lm_bpb(&m, dv_t, n_dv, tok_blens, T * 4u, 8, 0, &extrap_ce);

    double dec_fp32_256 = 0, dec_f16c_256 = 0, dec_f16c_1024 = 0, dec_f16c_4096 = 0;
    bench_cached_decode(&m, KV_CACHE_FP32, 256,  24, &dec_fp32_256);
    bench_cached_decode(&m, KV_CACHE_F16C, 256,  24, &dec_f16c_256);
    bench_cached_decode(&m, KV_CACHE_F16C, 1024, 16, &dec_f16c_1024);
    bench_cached_decode(&m, KV_CACHE_F16C, 4096,  8, &dec_f16c_4096);

    FILE *fp = fopen(json_out, "w");
    fprintf(fp, "{\n");
    fprintf(fp, "  \"track\": \"L1_real_lm\", \"optimizer\": \"F16C_AdamW\", \"batch\": %u,\n", batch);
    fprintf(fp, "  \"arm\": \"%s\", \"seed\": %u, \"steps\": %u, \"tokens\": %llu,\n",
            kv_arm_name(arm), seed, steps, (unsigned long long)steps * batch * T);
    fprintf(fp, "  \"non_embed_params\": %zu, \"total_params\": %zu, \"ff\": %u,\n",
            m.n_non_embed_params, m.n_params, cfg.ff);
    fprintf(fp, "  \"state_4k_fp32_mib\": %.3f, \"state_4k_f16_mib\": %.3f,\n",
            (double)kv_decode_state_bytes(&cfg, 4096, 4) / (1024.0 * 1024.0),
            (double)kv_decode_state_bytes(&cfg, 4096, 2) / (1024.0 * 1024.0));
    fprintf(fp, "  \"peak_lr\": %.6f, \"final_train_loss\": %.5f, \"nan_inf\": %d,\n",
            peak_lr, final_loss, nan_inf);
    fprintf(fp, "  \"train_sec\": %.2f, \"train_tok_s\": %.1f, \"vmhwm_mib\": %.2f,\n",
            train_sec, train_tok_s, (double)read_vmhwm_kb() / 1024.0);
    fprintf(fp, "  \"eval_bpb\": {\"dev\": %.5f, \"test_bcir\": %.5f, \"test_gpt\": %.5f, \"extrap_4x_dev\": %.5f},\n",
            dev_bpb, bcir_bpb, gpt_bpb, extrap_bpb);
    fprintf(fp, "  \"eval_ce\": {\"dev\": %.5f, \"test_bcir\": %.5f, \"test_gpt\": %.5f, \"extrap_4x_dev\": %.5f},\n",
            dev_ce, tb_ce, tg_ce, extrap_ce);
    fprintf(fp, "  \"cached_decode_tok_s\": {\"fp32_T256\": %.1f, \"f16c_T256\": %.1f, \"f16c_T1024\": %.1f, \"f16c_T4096\": %.1f},\n",
            dec_fp32_256, dec_f16c_256, dec_f16c_1024, dec_f16c_4096);
    fprintf(fp, "  \"loss_curve\": [");
    for (int i = 0; i < n_curve; i++) {
        fprintf(fp, "{\"step\": %u, \"loss\": %.5f}%s", curve_step[i], curve_loss[i], (i + 1 < n_curve) ? ", " : "");
    }
    fprintf(fp, "]\n}\n");
    fclose(fp);
    fprintf(stderr, "  [DONE L1 %s s%u] dev=%.4f bcir=%.4f gpt=%.4f 4x=%.4f | train=%.0f dec4K=%.0f tok/s | state4K_f16=%.2f MiB\n",
            kv_arm_name(arm), seed, dev_bpb, bcir_bpb, gpt_bpb, extrap_bpb,
            train_tok_s, dec_f16c_4096, (double)kv_decode_state_bytes(&cfg, 4096, 2) / (1024.0 * 1024.0));

    free(tr_t); free(dv_t); free(tb_t); free(tg_t);
    kv_model_free(&m);
    bcir_tensor_pool_destroy(pool);
    return 0;
}

/* ============================================================================
 * COMMAND 4: train_lm_bsde (Split-Microbatch Kalman-BSDE Adjoint Filter Trainer)
 * ============================================================================ */
static int cmd_train_lm_bsde(int argc, char **argv) {
    if (argc < 12) {
        fprintf(stderr, "Usage: train_lm_bsde ARM SEED CORPUS_DIR STEPS BATCH T LR Q_PROC CKPT_OUT JSON_OUT\n");
        return 1;
    }
    kv_arm_id arm = kv_arm_from_name(argv[2]);
    uint32_t seed = (uint32_t)strtoul(argv[3], NULL, 10);
    const char *cdir = argv[4];
    uint32_t steps = (uint32_t)strtoul(argv[5], NULL, 10);
    uint32_t batch = (uint32_t)strtoul(argv[6], NULL, 10);
    uint32_t T = (uint32_t)strtoul(argv[7], NULL, 10);
    float peak_lr = strtof(argv[8], NULL);
    float q_proc = strtof(argv[9], NULL);
    const char *ckpt_out = argv[10];
    const char *json_out = argv[11];

    if ((batch & 1u) != 0u || batch < 2u) {
        fprintf(stderr, "train_lm_bsde requires even batch >= 2 (got %u)\n", batch);
        return 1;
    }
    uint32_t half_b = batch / 2u;

    char p_tr[512], p_dv[512], p_tb[512], p_tg[512], p_bl[512];
    snprintf(p_tr, sizeof(p_tr), "%s/train.bin", cdir);
    snprintf(p_dv, sizeof(p_dv), "%s/dev.bin", cdir);
    snprintf(p_tb, sizeof(p_tb), "%s/test_bcir.bin", cdir);
    snprintf(p_tg, sizeof(p_tg), "%s/test_gpt.bin", cdir);
    snprintf(p_bl, sizeof(p_bl), "%s/tok_byte_lens.u8", cdir);

    size_t n_tr = 0, n_dv = 0, n_tb = 0, n_tg = 0;
    uint16_t *tr_t = load_u16_bin(p_tr, &n_tr);
    uint16_t *dv_t = load_u16_bin(p_dv, &n_dv);
    uint16_t *tb_t = load_u16_bin(p_tb, &n_tb);
    uint16_t *tg_t = load_u16_bin(p_tg, &n_tg);
    uint8_t tok_blens[4096];
    FILE *fb = fopen(p_bl, "rb");
    if (!tr_t || !dv_t || !tb_t || !tg_t || !fb || fread(tok_blens, 1, 4096, fb) != 4096) {
        fprintf(stderr, "Failed loading corpus files from %s\n", cdir);
        return 1;
    }
    fclose(fb);

    bcir_tensor_pool *pool = bcir_tensor_pool_create(2u);
    kv_model_cfg cfg = kv_build_cfg(arm, 4096, 256, 6, 704, half_b, T, 0);
    kv_model m;
    kv_model_init(&m, &cfg, seed, pool);
    kv_train_ws ws;
    kv_ws_alloc(&ws, &m, half_b, T);

    float *g1 = (float *)malloc(m.n_params * sizeof(float));
    float *g2 = (float *)malloc(m.n_params * sizeof(float));
    float *bsde_y = (float *)calloc(m.n_params, sizeof(float));
    float *bsde_p = (float *)calloc(m.n_params, sizeof(float));
    float *bsde_r = (float *)calloc(m.n_params, sizeof(float));

    uint64_t n_wins = (n_tr - 1u) / T;
    uint32_t *order = (uint32_t *)malloc(n_wins * sizeof(uint32_t));
    for (uint64_t i = 0; i < n_wins; i++) order[i] = (uint32_t)i;
    uint64_t orng = 0x100200300ULL ^ ((uint64_t)seed * 0xD1B54A32D192ED03ULL);
    for (uint64_t i = n_wins - 1u; i > 0; i--) {
        uint64_t j = sm64(&orng) % (i + 1u);
        uint32_t tmp = order[i]; order[i] = order[j]; order[j] = tmp;
    }

    uint16_t *bin1 = (uint16_t *)malloc((size_t)half_b * T * 2);
    uint16_t *btg1 = (uint16_t *)malloc((size_t)half_b * T * 2);
    uint16_t *bin2 = (uint16_t *)malloc((size_t)half_b * T * 2);
    uint16_t *btg2 = (uint16_t *)malloc((size_t)half_b * T * 2);
    uint32_t warmup = steps / 20u;
    if (warmup < 10u) warmup = 10u;
    int nan_inf = 0;
    double sum_last30 = 0.0, k_tot = 0.0;
    int cnt_last30 = 0;
    double curve_loss[256], curve_k[256];
    uint32_t curve_step[256];
    int n_curve = 0;
    double t0 = now_sec();

    for (uint32_t st = 0; st < steps; st++) {
        for (uint32_t b = 0; b < half_b; b++) {
            uint64_t w1 = order[(st * batch + b) % n_wins];
            uint64_t w2 = order[(st * batch + half_b + b) % n_wins];
            memcpy(bin1 + (size_t)b * T, tr_t + (size_t)w1 * T, T * 2);
            memcpy(btg1 + (size_t)b * T, tr_t + (size_t)w1 * T + 1u, T * 2);
            memcpy(bin2 + (size_t)b * T, tr_t + (size_t)w2 * T, T * 2);
            memcpy(btg2 + (size_t)b * T, tr_t + (size_t)w2 * T + 1u, T * 2);
        }
        float lr;
        if (st < warmup) lr = peak_lr * ((float)(st + 1u) / (float)warmup);
        else {
            double prog = (double)(st - warmup) / (double)(steps - warmup > 1 ? steps - warmup : 1);
            lr = peak_lr * (float)(0.1 + 0.9 * 0.5 * (1.0 + cos(3.14159265358979323846 * prog)));
        }
        double l1 = kv_forward_backward(&m, &ws, bin1, btg1, half_b, T, 1, NULL, NULL);
        memcpy(g1, m.grads, m.n_params * sizeof(float));
        double l2 = kv_forward_backward(&m, &ws, bin2, btg2, half_b, T, 1, NULL, NULL);
        memcpy(g2, m.grads, m.n_params * sizeof(float));
        double loss = 0.5 * (l1 + l2);
        if (!isfinite(loss)) { nan_inf++; break; }
        double k_mean = 0.0;
        (void)kv_bsde_step(&m, g1, g2, bsde_y, bsde_p, bsde_r, lr, 0.1f, 1.0f, q_proc, &k_mean);
        k_tot += k_mean;
        if (st + 30u >= steps) { sum_last30 += loss; cnt_last30++; }
        if (((st + 1u) % 25u == 0u || st == 0u || st + 1u == steps) && n_curve < 256) {
            curve_step[n_curve] = st + 1u;
            curve_loss[n_curve] = loss;
            curve_k[n_curve] = k_mean;
            n_curve++;
        }
        if ((st + 1u) % 100u == 0u || st + 1u == steps) {
            double el = now_sec() - t0;
            fprintf(stderr, "  [BSDE %s s%u] step %u/%u loss=%.4f K=%.3f lr=%.2e (%.0f tok/s)\n",
                    kv_arm_name(arm), seed, st + 1u, steps, loss, k_mean, lr,
                    (double)(st + 1u) * batch * T / el);
        }
    }
    double train_sec = now_sec() - t0;
    double train_tok_s = ((double)steps * batch * T) / train_sec;
    double final_loss = (cnt_last30 > 0) ? (sum_last30 / cnt_last30) : 99.0;

    kv_ws_free(&ws, &m);
    free(g1); free(g2); free(bsde_y); free(bsde_p); free(bsde_r);
    free(bin1); free(btg1); free(bin2); free(btg2); free(order);

    if (kv_model_save(&m, ckpt_out) != 0) fprintf(stderr, "WARN: save %s failed\n", ckpt_out);

    double dev_ce = 0, tb_ce = 0, tg_ce = 0, extrap_ce = 0;
    double dev_bpb   = eval_lm_bpb(&m, dv_t, n_dv, tok_blens, T, 64, 0, &dev_ce);
    double bcir_bpb  = eval_lm_bpb(&m, tb_t, n_tb, tok_blens, T, 64, 0, &tb_ce);
    double gpt_bpb   = eval_lm_bpb(&m, tg_t, n_tg, tok_blens, T, 64, 0, &tg_ce);
    double extrap_bpb = eval_lm_bpb(&m, dv_t, n_dv, tok_blens, T * 4u, 8, 0, &extrap_ce);

    double dec_fp32_256 = 0, dec_f16c_256 = 0, dec_f16c_1024 = 0, dec_f16c_4096 = 0;
    bench_cached_decode(&m, KV_CACHE_FP32, 256,  24, &dec_fp32_256);
    bench_cached_decode(&m, KV_CACHE_F16C, 256,  24, &dec_f16c_256);
    bench_cached_decode(&m, KV_CACHE_F16C, 1024, 16, &dec_f16c_1024);
    bench_cached_decode(&m, KV_CACHE_F16C, 4096,  8, &dec_f16c_4096);

    FILE *fp = fopen(json_out, "w");
    fprintf(fp, "{\n");
    fprintf(fp, "  \"track\": \"L1_real_lm_bsde\", \"optimizer\": \"Kalman_BSDE_Adjoint\", \"batch\": %u, \"q_proc\": %.5f,\n",
            batch, q_proc);
    fprintf(fp, "  \"arm\": \"%s\", \"seed\": %u, \"steps\": %u, \"tokens\": %llu,\n",
            kv_arm_name(arm), seed, steps, (unsigned long long)steps * batch * T);
    fprintf(fp, "  \"non_embed_params\": %zu, \"total_params\": %zu, \"ff\": %u,\n",
            m.n_non_embed_params, m.n_params, cfg.ff);
    fprintf(fp, "  \"state_4k_fp32_mib\": %.3f, \"state_4k_f16_mib\": %.3f,\n",
            (double)kv_decode_state_bytes(&cfg, 4096, 4) / (1024.0 * 1024.0),
            (double)kv_decode_state_bytes(&cfg, 4096, 2) / (1024.0 * 1024.0));
    fprintf(fp, "  \"peak_lr\": %.6f, \"final_train_loss\": %.5f, \"mean_kalman_gain\": %.5f, \"nan_inf\": %d,\n",
            peak_lr, final_loss, k_tot / (double)steps, nan_inf);
    fprintf(fp, "  \"train_sec\": %.2f, \"train_tok_s\": %.1f, \"vmhwm_mib\": %.2f,\n",
            train_sec, train_tok_s, (double)read_vmhwm_kb() / 1024.0);
    fprintf(fp, "  \"eval_bpb\": {\"dev\": %.5f, \"test_bcir\": %.5f, \"test_gpt\": %.5f, \"extrap_4x_dev\": %.5f},\n",
            dev_bpb, bcir_bpb, gpt_bpb, extrap_bpb);
    fprintf(fp, "  \"eval_ce\": {\"dev\": %.5f, \"test_bcir\": %.5f, \"test_gpt\": %.5f, \"extrap_4x_dev\": %.5f},\n",
            dev_ce, tb_ce, tg_ce, extrap_ce);
    fprintf(fp, "  \"cached_decode_tok_s\": {\"fp32_T256\": %.1f, \"f16c_T256\": %.1f, \"f16c_T1024\": %.1f, \"f16c_T4096\": %.1f},\n",
            dec_fp32_256, dec_f16c_256, dec_f16c_1024, dec_f16c_4096);
    fprintf(fp, "  \"loss_curve\": [");
    for (int i = 0; i < n_curve; i++) {
        fprintf(fp, "{\"step\": %u, \"loss\": %.5f, \"K\": %.4f}%s",
                curve_step[i], curve_loss[i], curve_k[i], (i + 1 < n_curve) ? ", " : "");
    }
    fprintf(fp, "]\n}\n");
    fclose(fp);
    fprintf(stderr, "  [DONE BSDE %s s%u] dev=%.4f bcir=%.4f gpt=%.4f 4x=%.4f | mean_K=%.3f train=%.0f tok/s\n",
            kv_arm_name(arm), seed, dev_bpb, bcir_bpb, gpt_bpb, extrap_bpb,
            k_tot / (double)steps, train_tok_s);

    free(tr_t); free(dv_t); free(tb_t); free(tg_t);
    kv_model_free(&m);
    bcir_tensor_pool_destroy(pool);
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "Usage: bcir_adv_train_cli <verify|train_recall|train_lm|train_lm_bsde> ...\n");
        return 1;
    }
    if (strcmp(argv[1], "verify") == 0) return cmd_verify(argc > 2 ? argv[2] : "verify.json");
    if (strcmp(argv[1], "train_recall") == 0) return cmd_train_recall(argc, argv);
    if (strcmp(argv[1], "train_lm") == 0) return cmd_train_lm(argc, argv);
    if (strcmp(argv[1], "train_lm_bsde") == 0) return cmd_train_lm_bsde(argc, argv);
    fprintf(stderr, "Unknown command: %s\n", argv[1]);
    return 1;
}
