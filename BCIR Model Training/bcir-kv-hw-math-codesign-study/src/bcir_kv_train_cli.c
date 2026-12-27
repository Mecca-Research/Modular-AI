/*===- bcir_kv_train_cli.c - Stage 1 Verification Gate & Stage 2 Trainers -===
 *
 * Commands:
 *   verify OUT.json
 *     Runs dense central-difference gradcheck (cos >= 0.9999), 1T==2T bitwise
 *     determinism (0.0 diff over 3 AdamW steps), and exact prefill-vs-cached-
 *     decode parity (<1e-5 FP32) across ALL 7 architectures.
 *
 *   train_recall ARM SEED RCL_TRAIN EVAL_DIR STEPS BATCH LR CKPT_OUT JSON_OUT
 *     Trains ARM on canonical R0/K6 .rcl stream, saves checkpoint, evaluates
 *     all held-out recall tasks at T=256 and T=1024 (teacher-forced),
 *     and benchmarks real in-memory FP32 & F16C cached decode tok/s.
 *
 *   train_lm ARM SEED DATA_DIR STEPS BATCH T LR CKPT_OUT JSON_OUT
 *     Trains ARM on real BPE-4096 BCIR+GPT Data corpus with F16C block-scaled
 *     AdamW, evaluates exact per-window UTF-8 BPB on dev, test_bcir, test_gpt,
 *     plus 4x context extrapolation (T=1024) and real cached decode tok/s.
 *===------------------------------------------------------------------------===*/
#define _GNU_SOURCE
#include "bcir_kv_codesign_engine.h"
#include <math.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>

static void require(int ok, const char *what) {
    if (!ok) { fprintf(stderr, "Refusing invalid study run: %s\n", what); exit(EXIT_FAILURE); }
}

static uint32_t number(const char *s, uint32_t lo, uint32_t hi) {
    char *end;
    errno = 0;
    unsigned long n = strtoul(s, &end, 10);
    require(*s >= '0' && *s <= '9' && !*end && !errno && n >= lo && n <= hi, s);
    return (uint32_t)n;
}

static float learning_rate(const char *s) {
    char *end;
    errno = 0;
    float lr = strtof(s, &end);
    require(!errno && !*end && isfinite(lr) && lr > 0, s);
    return lr;
}

static void finish(FILE *f) {
    int bad = ferror(f);
    require(fclose(f) == 0 && !bad, "output write failed");
}
#include <string.h>
#include <time.h>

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

static void rcl_free(rcl_set_t *s);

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
    if (ver != 1 || s->vocab != 512 || !s->n || (s->T != 256 && s->T != 1024) ||
        s->n > (1u << 26) / s->T || ((!s->task || s->task > 6) && s->task != 100)) {
        fclose(f); return -1;
    }
    size_t N = (size_t)s->n * s->T;
    if (fseek(f, 0, SEEK_END) || ftell(f) != (long)(64 + N * 5 + s->n * 4) ||
        fseek(f, 64, SEEK_SET)) { fclose(f); return -1; }
    s->in  = (uint16_t *)malloc(N * 2);
    s->tg  = (uint16_t *)malloc(N * 2);
    s->kd  = (uint8_t *)malloc(N);
    s->grp = (uint32_t *)malloc(s->n * 4);
    if (!s->in || !s->tg || !s->kd || !s->grp) goto invalid;
    if (fread(s->in, 2, N, f) != N || fread(s->tg, 2, N, f) != N ||
        fread(s->kd, 1, N, f) != N || fread(s->grp, 4, s->n, f) != s->n) goto invalid;
    for (uint32_t i = 0; i < s->n; ++i) {
        unsigned scored = 0;
        for (size_t j = (size_t)i * s->T; j < (size_t)(i + 1u) * s->T; ++j) {
            if (s->in[j] >= s->vocab || (s->tg[j] != UINT16_MAX && s->tg[j] >= s->vocab) ||
                s->kd[j] > 6 || (s->tg[j] == UINT16_MAX) != (s->kd[j] == 0)) goto invalid;
            scored += (s->kd[j] != 0);
        }
        if (!scored || (s->task == 5 && scored != s->pa) ||
            (s->task == 4 && (s->n % 2 || s->grp[i] != i / 2))) goto invalid;
    }
    fclose(f);
    return 0;
invalid:
    fclose(f); rcl_free(s); return -1;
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
    require(pool2 != NULL, "2-thread pool unavailable");
    fprintf(fp, "{\n  \"gate\": \"Stage 1 Analytical Gradcheck + 1T==2T Determinism + Prefill==CachedDecode\",\n");
    fprintf(fp, "  \"arms\": [\n");

    int all_ok = 1;
    uint32_t V = 64, d = 64, L = 4, ff = 128, B = 2, T = 16;
    /* Note: for A2_GQA_WideHead and A6_MPK32_WideGQA at d=64, hd=64 -> H=1, HKV=1;
     * let's use d=128, L=4, ff=256 (exact R0 geometry!) with V=64, B=1, T=12 so ALL
     * heads/groups/MLA/MTLA/MPK/Wedge dimensions match real R0! */
    d = 128; ff = 256; B = 1; T = 12;

    uint16_t in_ids[12], tg_ids[12];
    uint64_t drng = 0x51A6E1001ULL;
    for (uint32_t t = 0; t < T; t++) {
        in_ids[t] = (uint16_t)(sm64(&drng) % V);
        tg_ids[t] = (uint16_t)(sm64(&drng) % V);
    }

    for (int arm = 0; arm < KV_ARM_COUNT; arm++) {
        kv_model_cfg cfg = kv_build_cfg((kv_arm_id)arm, V, d, L, ff, B, T, 0);
        kv_model m;
        require(kv_model_init(&m, &cfg, 777u + (uint32_t)arm, NULL) == 0, "initialization");
        kv_train_ws ws;
        kv_ws_alloc(&ws, &m, B, T);

        /* 1. Analytical gradient pass */
        (void)kv_forward_backward(&m, &ws, in_ids, tg_ids, B, T, 1, NULL, NULL);

        /* 2. Stratified central finite differences across 96 parameter probes */
        const int NPROBES = 96;
        const float eps = 1e-3f;
        double dot = 0.0, na2 = 0.0, nf2 = 0.0, max_abs = 0.0;
        for (int pi = 0; pi < NPROBES; pi++) {
            size_t idx = ((size_t)pi * (m.n_params - 1u)) / (size_t)(NPROBES - 1);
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
        require(kv_decode_state_init(&dst, &m, T, KV_CACHE_FP32) == 0, "initialization");
        float *step_logits = (float *)malloc(V * sizeof(float));
        double max_dec_diff = 0.0;
        for (uint32_t t = 0; t < T; t++) {
            kv_decode_step(&m, &dst, in_ids[t], step_logits);
            const float *pref_lg = ws.logits + (size_t)t * V;
            for (uint32_t v = 0; v < V; v++) {
                double df = fabs((double)step_logits[v] - (double)pref_lg[v]);
                require(isfinite(df), "decode parity");
                if (df > max_dec_diff) max_dec_diff = df;
            }
        }
        kv_decode_state_free(&dst, &m);
        free(step_logits);
        kv_ws_free(&ws, &m);
        kv_model_free(&m);

        /* 4. 1T == 2T bitwise determinism over 3 AdamW steps on B=2 (exercising 2-core
         *    parallel attention, MPK, CE, GEMM, SwiGLU, and F16C AdamW!), using both
         *    dense (st=0,1) and sparse-compacted (st=2) target masks! */
        uint32_t B2 = 2;
        uint16_t in2[24], tg2_dense[24], tg2_sparse[24];
        for (uint32_t i = 0; i < B2 * T; i++) {
            in2[i] = in_ids[i % T];
            tg2_dense[i] = tg_ids[i % T];
            tg2_sparse[i] = ((i % 4u) == 3u) ? tg_ids[i % T] : 0xFFFFu;
        }
        kv_model m1, m2;
        kv_model_cfg cfg_opt = kv_build_cfg((kv_arm_id)arm, V, d, L, ff, B2, T, 1);
        require(kv_model_init(&m1, &cfg_opt, 888u + (uint32_t)arm, NULL) == 0, "initialization");
        require(kv_model_init(&m2, &cfg_opt, 888u + (uint32_t)arm, pool2) == 0, "initialization");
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
            require(isfinite(m1.params[i]) && isfinite(m2.params[i]), "parameter parity");
            if (b1 != b2 || m1.m1_q[i] != m2.m1_q[i] || m1.m2_q[i] != m2.m2_q[i]) bit_diff++;
            double df = fabs((double)m1.params[i] - (double)m2.params[i]);
            if (df > max_1t2t) max_1t2t = df;
        }
        for (size_t i = 0; i < bcir_asm_f16c_blocks(m1.n_params); ++i) {
            require(isfinite(m1.m1_s[i]) && isfinite(m1.m2_s[i]), "optimizer scale");
            if (memcmp(&m1.m1_s[i], &m2.m1_s[i], sizeof(float)) ||
                memcmp(&m1.m2_s[i], &m2.m2_s[i], sizeof(float))) bit_diff++;
        }
        require(isfinite(cos_sim), "gradient cosine");
        int pass = (cos_sim >= 0.9999) && (max_dec_diff < 1e-5) && (bit_diff == 0);
        if (!pass) all_ok = 0;
        fprintf(stderr, "  [VERIFY %-18s] non_emb=%zu ff=%u | grad_cos=%.7f max_fd_abs=%.2e | "
                        "prefill_vs_decode=%.2e | 1T==2T_bit_diff=%zu -> %s\n",
                kv_arm_name((kv_arm_id)arm), m1.n_non_embed_params, cfg_opt.ff,
                cos_sim, max_abs, max_dec_diff, bit_diff, pass ? "PASS" : "FAIL");
        fprintf(fp, "    {\"arm\": \"%s\", \"non_embed_params\": %zu, \"ff\": %u, "
                    "\"gradcheck_cos\": %.8f, \"gradcheck_max_abs\": %.3e, "
                    "\"prefill_vs_decode_max_abs\": %.3e, \"det_1t2t_bit_diff\": %zu, "
                    "\"det_1t2t_max_abs\": %.3e, \"pass\": %s}%s\n",
                kv_arm_name((kv_arm_id)arm), m1.n_non_embed_params, cfg_opt.ff,
                cos_sim, max_abs, max_dec_diff, bit_diff, max_1t2t,
                pass ? "true" : "false", (arm + 1 < KV_ARM_COUNT) ? "," : "");
        kv_ws_free(&w1, &m1); kv_ws_free(&w2, &m2);
        kv_model_free(&m1); kv_model_free(&m2);
    }
    fprintf(fp, "  ],\n  \"all_pass\": %s\n}\n", all_ok ? "true" : "false");
    finish(fp);
    bcir_tensor_pool_destroy(pool2);
    return all_ok ? 0 : 1;
}

/* ---------------- Real Cached-Decode Speed Benchmark on Trained Checkpoint ---------------- */
static void bench_cached_decode(const kv_model *m, kv_cache_mode mode,
                                uint32_t ctx_len, int gen_tokens, double *tok_s_out, double *prefill_ms) {
    kv_decode_state st;
    require(kv_decode_state_init(&st, m, ctx_len + (uint32_t)gen_tokens + 4u, mode) == 0, "initialization");
    float *lg = (float *)malloc(m->cfg.vocab * sizeof(float));
    require(lg != NULL, "decode allocation");
    double start = now_sec();
    for (uint32_t t = 0; t < ctx_len; t++)
        kv_decode_step(m, &st, (uint16_t)((t * 7u + 3u) % m->cfg.vocab), lg);
    *prefill_ms = 1000.0 * (now_sec() - start);
    double t0 = now_sec();
    for (int g = 0; g < gen_tokens; g++) {
        uint32_t best = 0;
        for (uint32_t v = 0; v < m->cfg.vocab; ++v) {
            require(isfinite(lg[v]), "decode logits");
            if (lg[v] > lg[best]) best = v;
        }
        kv_decode_step(m, &st, (uint16_t)best, lg);
    }
    double dt = now_sec() - t0;
    require(dt > 0, "decode timing");
    *tok_s_out = (double)gen_tokens / dt;
    free(lg);
    kv_decode_state_free(&st, m);
}

/* ---------------- Evaluate .rcl task (exact batched forward; teacher-forced) ---------------- */
static double eval_rcl_set(kv_model *m, const char *path, int max_examples, int index,
                           double *loss_out) {
    rcl_set_t s;
    if (rcl_load(path, &s) != 0) return -1.0;
    static const unsigned tasks[] = {2,2,2,1,1,3,4,5,6,2,2,6,5,5};
    static const unsigned params[] = {1,2,4,8,16,0,0,127,0,1,4,0,511,127};
    require(s.T == (index < 9 ? 256u : 1024u) && s.task == tasks[index] &&
            s.pa == params[index] && s.n >= (uint32_t)max_examples, path);
    int is_qchg = (s.task == 4);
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
        require(sc && isfinite(l), path);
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
    if (argc != 11) {
        fprintf(stderr, "Usage: train_recall ARM SEED RCL_TRAIN EVAL_DIR STEPS BATCH LR CKPT_OUT JSON_OUT\n");
        return 1;
    }
    kv_arm_id arm = kv_arm_from_name(argv[2]);
    uint32_t seed = number(argv[3], 0, UINT32_MAX);
    const char *train_path = argv[4];
    const char *eval_dir = argv[5];
    require(strlen(eval_dir) < 980, "evaluation path");
    uint32_t steps = number(argv[6], 1, 10000000);
    uint32_t batch = number(argv[7], 1, 64);
    float peak_lr = learning_rate(argv[8]);
    const char *ckpt_out = argv[9];
    const char *json_out = argv[10];
    require(strcmp(ckpt_out, json_out) != 0, "aliased outputs");

    rcl_set_t tr;
    if (rcl_load(train_path, &tr) != 0) { fprintf(stderr, "Failed to load %s\n", train_path); return 1; }
    bcir_tensor_pool *pool = bcir_tensor_pool_create(2u);
    require(pool != NULL, "2-thread pool unavailable");
    require(tr.T == 256 && (tr.task == 100 || tr.task == 1), train_path);
    kv_model_cfg cfg = kv_build_cfg(arm, tr.vocab, 128, 4, 352, batch, tr.T, 1);
    kv_model m;
    require(kv_model_init(&m, &cfg, seed, pool) == 0, "initialization");
    kv_train_ws ws;
    kv_ws_alloc(&ws, &m, batch, tr.T);

    uint16_t *bin = (uint16_t *)malloc((size_t)batch * tr.T * 2);
    uint16_t *btg = (uint16_t *)malloc((size_t)batch * tr.T * 2);

    require(bin && btg, "batch buffers");
    uint32_t warmup = steps / 50u;
    if (warmup < 10u) warmup = 10u;
    int nan_inf = 0;
    double sum_last100 = 0.0;
    int cnt_last100 = 0;
    double t0 = now_sec();

    for (uint32_t st = 0; st < steps; st++) {
        for (uint32_t b = 0; b < batch; b++) {
            uint32_t ex = ((uint64_t)st * batch + b) % tr.n;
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
        require(isfinite(loss), "nonfinite training loss");
        require(isfinite(kv_adamw_step(&m, lr, 0.02f, 1.0f)), "gradient norm");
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

    require(kv_model_save(&m, ckpt_out) == 0, ckpt_out);

    /* Evaluate ALL canonical recall tasks at T=256 and T=1024! */
    const char *tasks[14] = {
        "kv1_T256", "kv2_T256", "kv4_T256", "mqar8_T256", "mqar16_T256",
        "value_swap_T256", "query_change_T256", "ordered_T256", "passkey_T256",
        "kv1_T1024", "kv4_T1024", "passkey_T1024", "ordered_T1024", "fixed127_T1024"
    };
    double acc[14];
    for (int i = 0; i < 14; i++) {
        char ep[1024];
        snprintf(ep, sizeof(ep), "%s/%s.rcl", eval_dir, tasks[i]);
        int max_ex = (i >= 9) ? 16 : 64; /* 64 seqs at T=256, 16 seqs teacher-forced at T=1024 */
        acc[i] = eval_rcl_set(&m, ep, max_ex, i, NULL);
        require(isfinite(acc[i]) && acc[i] >= 0, ep);
    }
    /* Real in-memory cached decode speed benchmarks! */
    double ms[4];
    double dec_fp32_256 = 0, dec_f16c_256 = 0, dec_f16c_1024 = 0, dec_f16c_4096 = 0;
    bench_cached_decode(&m, KV_CACHE_FP32, 256,  32, &dec_fp32_256, &ms[0]);
    bench_cached_decode(&m, KV_CACHE_F16C, 256,  32, &dec_f16c_256, &ms[1]);
    bench_cached_decode(&m, KV_CACHE_F16C, 1024, 24, &dec_f16c_1024, &ms[2]);
    bench_cached_decode(&m, KV_CACHE_F16C, 4096, 12, &dec_f16c_4096, &ms[3]);

    FILE *fp = fopen(json_out, "w");
    require(fp != NULL, json_out);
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
    fprintf(fp, "  \"protocol\": \"serial_full_prefix_greedy_b1_v2\",\n");
    fprintf(fp, "  \"prefill_ms\": {\"fp32_T256\": %.4f, \"f16c_T256\": %.4f, \"f16c_T1024\": %.4f, \"f16c_T4096\": %.4f},\n",
            ms[0], ms[1], ms[2], ms[3]);
    fprintf(fp, "  \"cached_decode_tok_s\": {\"fp32_T256\": %.1f, \"f16c_T256\": %.1f, \"f16c_T1024\": %.1f, \"f16c_T4096\": %.1f},\n",
            dec_fp32_256, dec_f16c_256, dec_f16c_1024, dec_f16c_4096);
    fprintf(fp, "  \"eval_acc_pct\": {\n");
    for (int i = 0; i < 14; i++) {
        fprintf(fp, "    \"%s\": %.2f%s\n", tasks[i], acc[i], (i + 1 < 14) ? "," : "");
    }
    fprintf(fp, "  }\n}\n");
    finish(fp);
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
    if (fseek(f, 0, SEEK_END)) { fclose(f); return NULL; }
    long sz = ftell(f);
    if (sz <= 0 || sz % 2 || sz / 2 > UINT32_MAX || fseek(f, 0, SEEK_SET)) { fclose(f); return NULL; }
    size_t n = (size_t)sz / 2u;
    uint16_t *buf = (uint16_t *)malloc(n * 2u);
    if (!buf || fread(buf, 2, n, f) != n) { free(buf); fclose(f); return NULL; }
    fclose(f);
    for (size_t i = 0; i < n; ++i) if (buf[i] >= 4096) { free(buf); return NULL; }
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
        require(kv_decode_state_init(&dst, m, T, KV_CACHE_FP32) == 0, "initialization");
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
    require(sum_bytes && sum_tok && isfinite(sum_nll), "invalid BPB coverage");
    if (ce_out) *ce_out = (sum_tok > 0) ? (sum_nll / (double)sum_tok) : 0.0;
    return (sum_bytes > 0) ? ((sum_nll / log(2.0)) / (double)sum_bytes) : 0.0;
}

/* ============================================================================
 * COMMAND 3: train_lm
 * ============================================================================ */
static int cmd_train_lm(int argc, char **argv) {
    if (argc != 11) {
        fprintf(stderr, "Usage: train_lm ARM SEED CORPUS_DIR STEPS BATCH T LR CKPT_OUT JSON_OUT\n");
        return 1;
    }
    kv_arm_id arm = kv_arm_from_name(argv[2]);
    uint32_t seed = number(argv[3], 0, UINT32_MAX);
    const char *cdir = argv[4];
    uint32_t steps = number(argv[5], 1, 10000000);
    uint32_t batch = number(argv[6], 1, 64);
    uint32_t T = number(argv[7], 2, 1024);
    float peak_lr = learning_rate(argv[8]);
    const char *ckpt_out = argv[9];
    const char *json_out = argv[10];
    require(strcmp(ckpt_out, json_out) != 0, "aliased outputs");

    require(strlen(cdir) < 480 && batch * T <= 16384, "corpus path or batch geometry");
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
    require(fgetc(fb) == EOF && !ferror(fb) && n_tr > T && n_dv > 4u*T && n_tb > T && n_tg > T, "incomplete corpus");
    fclose(fb);

    bcir_tensor_pool *pool = bcir_tensor_pool_create(2u);
    require(pool != NULL, "2-thread pool unavailable");
    /* L1 proxy: d=256, 6 layers, base_ff=704 -> ~4.4M non-emb, ~5.5M total (vocab 4096) */
    kv_model_cfg cfg = kv_build_cfg(arm, 4096, 256, 6, 704, batch, T, 1);
    kv_model m;
    require(kv_model_init(&m, &cfg, seed, pool) == 0, "initialization");
    kv_train_ws ws;
    kv_ws_alloc(&ws, &m, batch, T);

    /* Deterministic seeded window order across train shard */
    uint64_t n_wins = (n_tr - 1u) / T;
    uint32_t *order = (uint32_t *)malloc(n_wins * sizeof(uint32_t));
    require(order != NULL, "shuffle order");
    for (uint64_t i = 0; i < n_wins; i++) order[i] = (uint32_t)i;
    uint64_t orng = 0x100200300ULL ^ ((uint64_t)seed * 0xD1B54A32D192ED03ULL);
    for (uint64_t i = n_wins - 1u; i > 0; i--) {
        uint64_t j = sm64(&orng) % (i + 1u);
        uint32_t tmp = order[i]; order[i] = order[j]; order[j] = tmp;
    }

    uint16_t *bin = (uint16_t *)malloc((size_t)batch * T * 2);
    uint16_t *btg = (uint16_t *)malloc((size_t)batch * T * 2);
    require(bin && btg, "batch buffers");
    uint32_t warmup = steps / 20u;
    if (warmup < 10u) warmup = 10u;
    int nan_inf = 0;
    double sum_last30 = 0.0;
    int cnt_last30 = 0;
    double t0 = now_sec();

    for (uint32_t st = 0; st < steps; st++) {
        for (uint32_t b = 0; b < batch; b++) {
            uint64_t widx = order[((uint64_t)st * batch + b) % n_wins];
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
        require(isfinite(loss), "nonfinite training loss");
        require(isfinite(kv_adamw_step(&m, lr, 0.1f, 1.0f)), "gradient norm");
        if (st + 30u >= steps) { sum_last30 += loss; cnt_last30++; }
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

    require(kv_model_save(&m, ckpt_out) == 0, ckpt_out);

    /* Exact per-window UTF-8 BPB evaluation! */
    double dev_ce = 0, tb_ce = 0, tg_ce = 0, extrap_ce = 0;
    double dev_bpb   = eval_lm_bpb(&m, dv_t, n_dv, tok_blens, T, 64, 0, &dev_ce);
    double bcir_bpb  = eval_lm_bpb(&m, tb_t, n_tb, tok_blens, T, 64, 0, &tb_ce);
    double gpt_bpb   = eval_lm_bpb(&m, tg_t, n_tg, tok_blens, T, 64, 0, &tg_ce);
    /* 4x context extrapolation (T_ext = 4*T = 1024) */
    double extrap_bpb = eval_lm_bpb(&m, dv_t, n_dv, tok_blens, T * 4u, 8, 0, &extrap_ce);

    double ms[4];
    double dec_fp32_256 = 0, dec_f16c_256 = 0, dec_f16c_1024 = 0, dec_f16c_4096 = 0;
    bench_cached_decode(&m, KV_CACHE_FP32, 256,  24, &dec_fp32_256, &ms[0]);
    bench_cached_decode(&m, KV_CACHE_F16C, 256,  24, &dec_f16c_256, &ms[1]);
    bench_cached_decode(&m, KV_CACHE_F16C, 1024, 16, &dec_f16c_1024, &ms[2]);
    bench_cached_decode(&m, KV_CACHE_F16C, 4096,  8, &dec_f16c_4096, &ms[3]);

    FILE *fp = fopen(json_out, "w");
    require(fp != NULL, json_out);
    fprintf(fp, "{\n");
    fprintf(fp, "  \"track\": \"L1_real_lm\",\n");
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
    fprintf(fp, "  \"protocol\": \"serial_full_prefix_greedy_b1_v2\",\n");
    fprintf(fp, "  \"prefill_ms\": {\"fp32_T256\": %.4f, \"f16c_T256\": %.4f, \"f16c_T1024\": %.4f, \"f16c_T4096\": %.4f},\n",
            ms[0], ms[1], ms[2], ms[3]);
    fprintf(fp, "  \"cached_decode_tok_s\": {\"fp32_T256\": %.1f, \"f16c_T256\": %.1f, \"f16c_T1024\": %.1f, \"f16c_T4096\": %.1f}\n",
            dec_fp32_256, dec_f16c_256, dec_f16c_1024, dec_f16c_4096);
    fprintf(fp, "}\n");
    finish(fp);
    fprintf(stderr, "  [DONE L1 %s s%u] dev=%.4f bcir=%.4f gpt=%.4f 4x=%.4f | train=%.0f dec4K=%.0f tok/s | state4K_f16=%.2f MiB\n",
            kv_arm_name(arm), seed, dev_bpb, bcir_bpb, gpt_bpb, extrap_bpb,
            train_tok_s, dec_f16c_4096, (double)kv_decode_state_bytes(&cfg, 4096, 2) / (1024.0 * 1024.0));

    free(tr_t); free(dv_t); free(tb_t); free(tg_t);
    kv_model_free(&m);
    bcir_tensor_pool_destroy(pool);
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "Usage: bcir_kv_train_cli <verify|train_recall|train_lm> ...\n");
        return 1;
    }
    if (strcmp(argv[1], "verify") == 0) return cmd_verify(argc > 2 ? argv[2] : "verify.json");
    if (strcmp(argv[1], "train_recall") == 0) return cmd_train_recall(argc, argv);
    if (strcmp(argv[1], "train_lm") == 0) return cmd_train_lm(argc, argv);
    fprintf(stderr, "Unknown command: %s\n", argv[1]);
    return 1;
}
