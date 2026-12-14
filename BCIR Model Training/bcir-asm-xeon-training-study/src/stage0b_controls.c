/*===- stage0b_controls.c - BCIR-ASM-X86-2026-12-14 (ASM-1..ASM-6) Suite ====
 * Implements the exact controls specified by BCIR-ASM-X86-2026-12-14:
 *   1. ASM-1 / ASM-2: Alternating A/B/B/A shape-topology distribution sweep
 *      (median, p10, p90) across NN, NT, TN, TT, ragged dims, beta=0/1, 1T/2T,
 *      evaluating BCIR C KBLOCK vs Forced ASM vs ASM-1 Auto No-Regret Selector.
 *   2. ASM-5: Matched-Precision 4-Arm B=1 Decode GEMV Control:
 *        (a) FP32 C (bcir_tensor KBLOCK)
 *        (b) FP32 AVX2+FMA ASM (bcir_asm_avx2_fp32_gemv_pool)
 *        (c) FP16 Portable C (2 B/wt without F16C SIMD)
 *        (d) FP16 F16C AVX2+FMA ASM (bcir_asm_avx2_f16c_gemv_pool)
 *      plus normal & heavy-tail outlier numerical error bounds (rel_L2, max_abs).
 *   3. ASM-6: Exact Full-Step Amdahl Wall-Clock Attribution on bcir_decoder_train
 *      (6.45M, 15.7M, 27.4M) via timing-wrapped provider separating NT_fwd,
 *      NN_bwd_dX, TN_bwd_dW, and Non-GEMM (Attn+RMSNorm+RoPE+SwiGLU+AdamW).
 *===------------------------------------------------------------------------===*/
#define _POSIX_C_SOURCE 200809L
#include "bcir_asm_avx2.h"
#include "bcir_decoder_train.h"
#include "bcir_tensor.h"
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static double now_s(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static void fill_det(float *p, size_t n, uint32_t seed, float scale) {
    uint32_t s = seed;
    for (size_t i = 0; i < n; ++i) {
        s ^= s << 13; s ^= s >> 17; s ^= s << 5;
        p[i] = ((float)(int32_t)(s & 0xFFFFu) - 32768.0f) * (scale / 32768.0f);
    }
}

static int cmp_dbl(const void *a, const void *b) {
    double da = *(const double *)a, db = *(const double *)b;
    return (da < db) ? -1 : ((da > db) ? 1 : 0);
}

typedef struct dist_stats {
    double median;
    double p10;
    double p90;
    double mean;
} dist_stats;

static dist_stats compute_stats(const double *vals, size_t n) {
    double *tmp = (double *)malloc(n * sizeof(double));
    memcpy(tmp, vals, n * sizeof(double));
    qsort(tmp, n, sizeof(double), cmp_dbl);
    double sum = 0.0;
    for (size_t i = 0; i < n; ++i) sum += tmp[i];
    dist_stats s;
    s.mean = sum / (double)n;
    s.median = (n & 1u) ? tmp[n / 2u] : 0.5 * (tmp[n / 2u - 1u] + tmp[n / 2u]);
    size_t i10 = (size_t)floor(0.10 * (double)(n - 1u));
    size_t i90 = (size_t)ceil(0.90 * (double)(n - 1u));
    s.p10 = tmp[i10];
    s.p90 = tmp[i90];
    free(tmp);
    return s;
}

static int bit_exact(const float *a, const float *b, size_t n) {
    return memcmp(a, b, n * sizeof(float)) == 0;
}

/* Portable IEEE-754 binary16 decode for Arm 3 (FP16 C scalar without F16C SIMD) */
static inline float f16_to_f32_scalar(uint16_t h) {
    uint32_t sign = ((uint32_t)h & 0x8000u) << 16;
    uint32_t exp  = ((uint32_t)h >> 10) & 0x1Fu;
    uint32_t mant = (uint32_t)h & 0x03FFu;
    uint32_t bits = 0u;
    if (exp == 0u) {
        if (mant == 0u) bits = sign;
        else {
            uint32_t e = 127u - 14u;
            while ((mant & 0x0400u) == 0u) { mant <<= 1; e -= 1u; }
            bits = sign | (e << 23) | ((mant & 0x03FFu) << 13);
        }
    } else if (exp == 31u) {
        bits = sign | 0x7F800000u | (mant << 13);
    } else {
        bits = sign | ((exp + (127u - 15u)) << 23) | (mant << 13);
    }
    float out;
    memcpy(&out, &bits, sizeof(out));
    return out;
}

typedef struct fp16_c_job {
    size_t out_rows;
    size_t in_cols;
    size_t chunk;
    const uint16_t *w16;
    const float *x;
    float *y;
} fp16_c_job;

static void fp16_c_gemv_task(void *ctx, size_t task) {
    const fp16_c_job *j = (const fp16_c_job *)ctx;
    size_t r0 = task * j->chunk;
    size_t r1 = (r0 + j->chunk < j->out_rows) ? (r0 + j->chunk) : j->out_rows;
    for (size_t r = r0; r < r1; ++r) {
        const uint16_t *wr = j->w16 + r * j->in_cols;
        double acc = 0.0;
        for (size_t c = 0; c < j->in_cols; ++c) {
            acc += (double)f16_to_f32_scalar(wr[c]) * (double)j->x[c];
        }
        j->y[r] = (float)acc;
    }
}

static void fp16_c_gemv_pool(bcir_tensor_pool *pool, size_t out_rows, size_t in_cols,
                             const uint16_t *w16, const float *x, float *y) {
    size_t chunk = (out_rows < 128u) ? 16u : 64u;
    fp16_c_job job = { out_rows, in_cols, chunk, w16, x, y };
    bcir_tensor_pool_run(pool, fp16_c_gemv_task, &job, (out_rows + chunk - 1u) / chunk);
}

/* ---- ASM-6 Timing-Wrapped Provider for Exact Step Attribution ---- */
typedef struct timed_provider_ctx {
    bcir_tensor_pool *pool;
    int use_asm_auto; /* 0 = C KBLOCK, 1 = ASM-1 AUTO SELECT */
    double t_nt_s;    /* Forward linear projections (ta=0, tb=1) */
    double t_nn_s;    /* Backward dX projections (ta=0, tb=0) */
    double t_tn_s;    /* Backward dW weight adjoints (ta=1, tb=0) */
    double t_tt_s;    /* Any TT calls */
    uint64_t calls_nt;
    uint64_t calls_nn;
    uint64_t calls_tn;
    uint64_t calls_tt;
    uint64_t calls_fallback_c;
    double flops_nt;
    double flops_nn;
    double flops_tn;
} timed_provider_ctx;

static void timed_mm_cb(void *vctx, int ta, int tb, size_t m, size_t n, size_t k,
                        float alpha, const float *a, const float *b, float beta,
                        float *c) {
    timed_provider_ctx *ctx = (timed_provider_ctx *)vctx;
    double t0 = now_s();
    if (ctx->use_asm_auto) {
        bcir_asm_shape_desc desc = { ta ? 1 : 0, tb ? 1 : 0, m, n, k,
            (size_t)bcir_tensor_pool_workers(ctx->pool) };
        if (bcir_asm_avx2_select_kblock(&desc) == BCIR_ASM_DISPATCH_C_KBLOCK) {
            ctx->calls_fallback_c++;
            bcir_tensor_mm_kblock_pool(ctx->pool, ta, tb, m, n, k, alpha, a, b, beta, c);
        } else {
            bcir_asm_avx2_mm_kblock_pool(ctx->pool, ta, tb, m, n, k, alpha, a, b, beta, c);
        }
    } else {
        bcir_tensor_mm_kblock_pool(ctx->pool, ta, tb, m, n, k, alpha, a, b, beta, c);
    }
    double dt = now_s() - t0;
    double fl = 2.0 * (double)m * (double)n * (double)k;
    if (!ta && tb) { ctx->t_nt_s += dt; ctx->calls_nt++; ctx->flops_nt += fl; }
    else if (!ta && !tb) { ctx->t_nn_s += dt; ctx->calls_nn++; ctx->flops_nn += fl; }
    else if (ta && !tb) { ctx->t_tn_s += dt; ctx->calls_tn++; ctx->flops_tn += fl; }
    else { ctx->t_tt_s += dt; ctx->calls_tt++; }
}

static void run_decoder_attribution(bcir_tensor_pool *pool, const char *name,
                                    uint32_t vocab, uint32_t d, uint32_t heads,
                                    uint32_t kv_heads, uint32_t layers, uint32_t ff,
                                    uint32_t batch, uint32_t seq_len, int steps, int first) {
    bcir_decoder_spec sp = { vocab, d, heads, kv_heads, layers, ff, batch, seq_len, 0u, 10000.0, 1e-5 };
    bcir_decoder_plan pl;
    if (bcir_decoder_make_plan(&sp, &pl) != BCIR_DT_OK) return;
    uint32_t contract = BCIR_DT_CONTRACT_KBLOCK | BCIR_DT_CONTRACT_EXP |
                        BCIR_DT_CONTRACT_REDUCE | BCIR_DT_CONTRACT_ATTN;
    size_t ws_bytes = bcir_decoder_workspace_need(&pl, contract, 2u);

    size_t ntok = (size_t)(steps + 1) * batch * seq_len;
    uint32_t *toks = (uint32_t *)malloc(ntok * sizeof(uint32_t));
    uint32_t *tgts = (uint32_t *)malloc(ntok * sizeof(uint32_t));
    for (size_t i = 0; i < ntok; ++i) {
        toks[i] = (uint32_t)((i * 131u + 17u) % vocab);
        tgts[i] = (uint32_t)((i * 131u + 18u) % vocab);
    }

    float *w_init = (float *)malloc(pl.parameters * sizeof(float));
    fill_det(w_init, pl.parameters, 0x77771234u, 0.04f);

    double step_ms[2] = {0.0, 0.0};
    double nt_ms[2] = {0.0, 0.0}, nn_ms[2] = {0.0, 0.0}, tn_ms[2] = {0.0, 0.0}, nongemm_ms[2] = {0.0, 0.0};
    uint64_t fb_calls = 0;
    double last_loss[2] = {0.0, 0.0};
    float *w_final[2] = {NULL, NULL};

    for (int mode = 0; mode < 2; ++mode) {
        bcir_decoder_state st;
        memset(&st, 0, sizeof(st));
        st.plan = pl;
        st.weight_capacity = st.gradient_capacity = st.moment1_capacity = st.moment2_capacity = pl.parameters;
        st.activation_capacity = pl.activations;
        st.scratch_capacity = pl.scratch;
        st.weights = (float *)malloc(pl.parameters * sizeof(float));
        memcpy(st.weights, w_init, pl.parameters * sizeof(float));
        st.gradients = (float *)calloc(pl.parameters, sizeof(float));
        st.moment1 = (float *)calloc(pl.parameters, sizeof(float));
        st.moment2 = (float *)calloc(pl.parameters, sizeof(float));
        st.activations = (float *)calloc(pl.activations, sizeof(float));
        st.scratch = (float *)calloc(pl.scratch, sizeof(float));
        st.pool = pool;
        st.contract = contract;
        st.beta1_power = 1.0; st.beta2_power = 1.0;
        st.workspace_bytes = ws_bytes;
        st.workspace = ws_bytes ? calloc(1u, ws_bytes) : NULL;

        timed_provider_ctx tctx;
        memset(&tctx, 0, sizeof(tctx));
        tctx.pool = pool;
        tctx.use_asm_auto = mode;
        st.provider.ctx = &tctx;
        st.provider.mm = timed_mm_cb;
        st.provider.silu = NULL;

        bcir_decoder_adamw opt = { 1e-3, 0.9, 0.95, 1e-8, 0.1, 1.0 };
        bcir_decoder_event ev_warm;
        size_t done = 0;
        /* 1 warmup step (excluded from attribution) */
        bcir_decoder_run(&st, &opt, toks, tgts, (size_t)batch * seq_len, NULL, 1u, &ev_warm, 1u, &done);
        memset(&tctx, 0, sizeof(tctx));
        tctx.pool = pool;
        tctx.use_asm_auto = mode;

        bcir_decoder_event *evs = (bcir_decoder_event *)calloc((size_t)steps, sizeof(bcir_decoder_event));
        double t0 = now_s();
        bcir_decoder_run(&st, &opt, toks + (size_t)batch * seq_len, tgts + (size_t)batch * seq_len,
                         (size_t)steps * batch * seq_len, NULL, (size_t)steps, evs, (size_t)steps, &done);
        double dt = now_s() - t0;

        step_ms[mode] = (dt * 1000.0) / (double)steps;
        nt_ms[mode] = (tctx.t_nt_s * 1000.0) / (double)steps;
        nn_ms[mode] = (tctx.t_nn_s * 1000.0) / (double)steps;
        tn_ms[mode] = (tctx.t_tn_s * 1000.0) / (double)steps;
        double gemm_s = tctx.t_nt_s + tctx.t_nn_s + tctx.t_tn_s + tctx.t_tt_s;
        nongemm_ms[mode] = ((dt - gemm_s) * 1000.0) / (double)steps;
        if (mode == 1) fb_calls = tctx.calls_fallback_c / (uint64_t)steps;
        last_loss[mode] = evs[steps - 1].loss;
        w_final[mode] = st.weights;

        free(evs); free(st.gradients); free(st.moment1); free(st.moment2);
        free(st.activations); free(st.scratch); free(st.workspace);
    }

    int exact = bit_exact(w_final[0], w_final[1], pl.parameters) &&
                (memcmp(&last_loss[0], &last_loss[1], sizeof(double)) == 0);
    double gemm_c = nt_ms[0] + nn_ms[0] + tn_ms[0];
    double gemm_a = nt_ms[1] + nn_ms[1] + tn_ms[1];
    double p_gemm = gemm_c / step_ms[0];
    double s_gemm = gemm_c / gemm_a;
    double amdahls_pred = 1.0 / ((1.0 - p_gemm) + p_gemm / s_gemm);
    double measured_sp = step_ms[0] / step_ms[1];
    double tok_c = (double)(batch * seq_len) / (step_ms[0] / 1000.0);
    double tok_a = (double)(batch * seq_len) / (step_ms[1] / 1000.0);

    if (!first) printf(",\n");
    printf("    {\"name\":\"%s\",\"params\":%zu,\"tokens_per_step\":%u,\"bit_exact\":%s,"
           "\"c_step_ms\":%.3f,\"asm_auto_step_ms\":%.3f,"
           "\"c_tok_s\":%.2f,\"asm_auto_tok_s\":%.2f,"
           "\"measured_speedup\":%.4f,\"amdahl_predicted_speedup\":%.4f,"
           "\"gemm_share_c_pct\":%.2f,\"gemm_speedup\":%.4f,"
           "\"phase_ms_c\":{\"nt_fwd\":%.3f,\"nn_bwd_dx\":%.3f,\"tn_bwd_dw\":%.3f,\"non_gemm\":%.3f},"
           "\"phase_ms_asm\":{\"nt_fwd\":%.3f,\"nn_bwd_dx\":%.3f,\"tn_bwd_dw\":%.3f,\"non_gemm\":%.3f},"
           "\"phase_speedup\":{\"nt_fwd\":%.3f,\"nn_bwd_dx\":%.3f,\"tn_bwd_dw\":%.3f,\"non_gemm\":%.3f},"
           "\"auto_fallback_c_calls_per_step\":%llu}",
           name, pl.parameters, batch * seq_len, exact ? "true" : "false",
           step_ms[0], step_ms[1], tok_c, tok_a,
           measured_sp, amdahls_pred, 100.0 * p_gemm, s_gemm,
           nt_ms[0], nn_ms[0], tn_ms[0], nongemm_ms[0],
           nt_ms[1], nn_ms[1], tn_ms[1], nongemm_ms[1],
           nt_ms[0] / (nt_ms[1] + 1e-9), nn_ms[0] / (nn_ms[1] + 1e-9),
           tn_ms[0] / (tn_ms[1] + 1e-9), nongemm_ms[0] / (nongemm_ms[1] + 1e-9),
           (unsigned long long)fb_calls);

    free(w_final[0]); free(w_final[1]); free(w_init); free(toks); free(tgts);
}

int main(void) {
    size_t psize2 = bcir_tensor_pool_size(2u);
    void *pmem2 = calloc(1u, psize2);
    bcir_tensor_pool *pool2 = bcir_tensor_pool_init(pmem2, psize2, 2u);

    printf("{\n");
    /* ========================================================================
     * Part 1: ASM-1 / ASM-2 Alternating A/B/B/A Shape-Topology Distribution
     * ======================================================================== */
    printf("  \"asm1_2_shape_topology\": [\n");
    struct {
        const char *label;
        int ta; int tb;
        size_t m; size_t n; size_t k;
        float beta;
        int threads;
        int inner_reps;
    } shapes[] = {
        {"NN_256_sq_2T",       0, 0,  256,  256,  256, 0.0f, 2, 16},
        {"NN_512_sq_2T",       0, 0,  512,  512,  512, 0.0f, 2,  4},
        {"NN_512_beta1_2T",    0, 0,  512,  512,  512, 1.0f, 2,  4},
        {"NN_1024_sq_2T",      0, 0, 1024, 1024, 1024, 0.0f, 2,  1},
        {"NN_1024_sq_1T",      0, 0, 1024, 1024, 1024, 0.0f, 1,  1},
        {"NT_1024x2048x768_2T",0, 1, 1024, 2048,  768, 0.0f, 2,  1},
        {"NT_1024x8192x256_2T",0, 1, 1024, 8192,  256, 0.0f, 2,  1},
        {"TN_1024_sq_2T",      1, 0, 1024, 1024, 1024, 0.0f, 2,  1},
        {"TN_1024_sq_1T",      1, 0, 1024, 1024, 1024, 0.0f, 1,  1},
        {"TN_8192x256x1024_2T",1, 0, 8192,  256, 1024, 0.0f, 2,  1},
        {"TT_512_sq_2T",       1, 1,  512,  512,  512, 0.0f, 2,  4},
        {"Ragged_NN_257x259x261", 0, 0, 257, 259, 261, 0.0f, 2, 12},
        {"Ragged_NT_769x513x385", 0, 1, 769, 513, 385, 0.0f, 2,  4},
        {"Ragged_TN_1025x513x513",1, 0, 1025, 513, 513, 1.0f, 2, 2}
    };
    const size_t n_shapes = sizeof(shapes) / sizeof(shapes[0]);
    const size_t n_samples = 16u; /* 8 alternating A/B/C + C/B/A mirrored blocks = 16 samples/arm */

    for (size_t si = 0; si < n_shapes; ++si) {
        size_t m = shapes[si].m, n = shapes[si].n, k = shapes[si].k;
        int ta = shapes[si].ta, tb = shapes[si].tb;
        float beta = shapes[si].beta;
        bcir_tensor_pool *pl = (shapes[si].threads == 2) ? pool2 : NULL;
        int reps = shapes[si].inner_reps;

        float *A = (float *)aligned_alloc(64, ((m * k * 4u + 63u) & ~(size_t)63u));
        float *B = (float *)aligned_alloc(64, ((k * n * 4u + 63u) & ~(size_t)63u));
        float *C_init = (float *)aligned_alloc(64, ((m * n * 4u + 63u) & ~(size_t)63u));
        float *C_c = (float *)aligned_alloc(64, ((m * n * 4u + 63u) & ~(size_t)63u));
        float *C_asm = (float *)aligned_alloc(64, ((m * n * 4u + 63u) & ~(size_t)63u));
        float *C_sel = (float *)aligned_alloc(64, ((m * n * 4u + 63u) & ~(size_t)63u));
        fill_det(A, m * k, 1001u + (uint32_t)si, 1.0f);
        fill_det(B, k * n, 2002u + (uint32_t)si, 1.0f);
        fill_det(C_init, m * n, 3003u + (uint32_t)si, 0.5f);

        /* Exactness check first */
        memcpy(C_c, C_init, m * n * 4u);
        memcpy(C_asm, C_init, m * n * 4u);
        memcpy(C_sel, C_init, m * n * 4u);
        bcir_tensor_mm_kblock_pool(pl, ta, tb, m, n, k, 1.0f, A, B, beta, C_c);
        bcir_asm_avx2_mm_kblock_pool(pl, ta, tb, m, n, k, 1.0f, A, B, beta, C_asm);
        bcir_asm_avx2_mm_select_pool(pl, ta, tb, m, n, k, 1.0f, A, B, beta, C_sel);
        int ok_asm = bit_exact(C_asm, C_c, m * n);
        int ok_sel = bit_exact(C_sel, C_c, m * n);

        bcir_asm_shape_desc desc = { ta, tb, m, n, k, (size_t)shapes[si].threads };
        const char *pol = (bcir_asm_avx2_select_kblock(&desc) == BCIR_ASM_DISPATCH_ASM_KBLOCK)
                          ? "ASM_KBLOCK" : "C_KBLOCK";

        double g_c[16], g_asm[16], g_sel[16];
        double flops = 2.0 * (double)m * (double)n * (double)k * (double)reps;
        for (size_t s = 0; s < n_samples; ++s) {
            int rev = (int)(s & 1u); /* Alternate A,B,C then C,B,A to cancel thermal/turbo drift */
            for (int step = 0; step < 3; ++step) {
                int arm = rev ? (2 - step) : step;
                double t0 = now_s();
                for (int r = 0; r < reps; ++r) {
                    if (arm == 0) bcir_tensor_mm_kblock_pool(pl, ta, tb, m, n, k, 1.0f, A, B, beta, C_c);
                    else if (arm == 1) bcir_asm_avx2_mm_kblock_pool(pl, ta, tb, m, n, k, 1.0f, A, B, beta, C_asm);
                    else bcir_asm_avx2_mm_select_pool(pl, ta, tb, m, n, k, 1.0f, A, B, beta, C_sel);
                }
                double gf = flops / ((now_s() - t0) * 1e9);
                if (arm == 0) g_c[s] = gf;
                else if (arm == 1) g_asm[s] = gf;
                else g_sel[s] = gf;
            }
        }
        dist_stats sc = compute_stats(g_c, n_samples);
        dist_stats sa = compute_stats(g_asm, n_samples);
        dist_stats ss = compute_stats(g_sel, n_samples);

        printf("    {\"label\":\"%s\",\"ta\":%d,\"tb\":%d,\"m\":%zu,\"n\":%zu,\"k\":%zu,"
               "\"beta\":%.1f,\"threads\":%d,\"samples\":%zu,"
               "\"policy\":\"%s\",\"bit_exact_asm\":%s,\"bit_exact_auto\":%s,"
               "\"c_gflops\":{\"median\":%.2f,\"p10\":%.2f,\"p90\":%.2f},"
               "\"asm_gflops\":{\"median\":%.2f,\"p10\":%.2f,\"p90\":%.2f},"
               "\"auto_gflops\":{\"median\":%.2f,\"p10\":%.2f,\"p90\":%.2f},"
               "\"speedup_asm_vs_c\":%.3f,\"speedup_auto_vs_c\":%.3f}%s\n",
               shapes[si].label, ta, tb, m, n, k, (double)beta, shapes[si].threads, n_samples,
               pol, ok_asm ? "true" : "false", ok_sel ? "true" : "false",
               sc.median, sc.p10, sc.p90,
               sa.median, sa.p10, sa.p90,
               ss.median, ss.p10, ss.p90,
               sa.median / sc.median, ss.median / sc.median,
               (si + 1u < n_shapes) ? "," : "");
        free(A); free(B); free(C_init); free(C_c); free(C_asm); free(C_sel);
    }
    printf("  ],\n");

    /* ========================================================================
     * Part 2: ASM-5 Matched-Precision 4-Arm B=1 Decode GEMV Control
     * ======================================================================== */
    printf("  \"asm5_gemv_4arm_matched\": [\n");
    struct { const char *label; size_t out_r; size_t in_c; int outlier_stress; int reps; } gshapes[] = {
        {"FFN_2048x768_normal",   2048, 768, 0, 24},
        {"LMHead_8192x256_normal",8192, 256, 0, 18},
        {"FFN_1376x512_normal",   1376, 512, 0, 48},
        {"LMHead_8192x512_normal",8192, 512, 0, 10},
        {"FFN_2048x768_outliers", 2048, 768, 1, 24}
    };
    const size_t n_g = sizeof(gshapes) / sizeof(gshapes[0]);
    for (size_t gi = 0; gi < n_g; ++gi) {
        size_t R = gshapes[gi].out_r, C = gshapes[gi].in_c;
        int reps = gshapes[gi].reps;
        float *W32 = (float *)aligned_alloc(64, ((R * C * 4u + 63u) & ~(size_t)63u));
        uint16_t *W16 = (uint16_t *)aligned_alloc(64, ((R * C * 2u + 63u) & ~(size_t)63u));
        float *x = (float *)aligned_alloc(64, ((C * 4u + 63u) & ~(size_t)63u));
        float *y_f32c = (float *)aligned_alloc(64, ((R * 4u + 63u) & ~(size_t)63u));
        float *y_f32a = (float *)aligned_alloc(64, ((R * 4u + 63u) & ~(size_t)63u));
        float *y_f16c = (float *)aligned_alloc(64, ((R * 4u + 63u) & ~(size_t)63u));
        float *y_f16a = (float *)aligned_alloc(64, ((R * 4u + 63u) & ~(size_t)63u));
        fill_det(W32, R * C, 4001u + (uint32_t)gi, 0.25f);
        fill_det(x, C, 5001u + (uint32_t)gi, 1.0f);
        if (gshapes[gi].outlier_stress) {
            /* Inject 1% heavy-tail outliers (100x magnitude) to test FP16 dynamic range / error */
            for (size_t i = 0; i < R * C; i += 101u) W32[i] *= 100.0f;
        }
        bcir_asm_avx2_f16c_pack_fp16(R * C, W32, W16);

        /* Warmup & compute numerical error bounds against FP64 reference */
        bcir_tensor_mm_kblock_pool(pool2, 0, 1, 1, R, C, 1.0f, x, W32, 0.0f, y_f32c);
        bcir_asm_avx2_fp32_gemv_pool(pool2, R, C, W32, x, y_f32a);
        fp16_c_gemv_pool(pool2, R, C, W16, x, y_f16c);
        bcir_asm_avx2_f16c_gemv_pool(pool2, R, C, W16, x, y_f16a);

        double ref2 = 0.0, e_f32a = 0.0, e_f16c = 0.0, e_f16a = 0.0;
        double max_f32a = 0.0, max_f16a = 0.0;
        for (size_t r = 0; r < R; ++r) {
            double acc = 0.0;
            for (size_t c = 0; c < C; ++c) acc += (double)W32[r * C + c] * (double)x[c];
            ref2 += acc * acc;
            double d32 = fabs((double)y_f32a[r] - acc);
            double d16c = fabs((double)y_f16c[r] - acc);
            double d16a = fabs((double)y_f16a[r] - acc);
            e_f32a += d32 * d32;
            e_f16c += d16c * d16c;
            e_f16a += d16a * d16a;
            if (d32 > max_f32a) max_f32a = d32;
            if (d16a > max_f16a) max_f16a = d16a;
        }
        double rel_f32a = sqrt(e_f32a / (ref2 + 1e-30));
        double rel_f16c = sqrt(e_f16c / (ref2 + 1e-30));
        double rel_f16a = sqrt(e_f16a / (ref2 + 1e-30));

        double us[4][16];
        for (size_t s = 0; s < n_samples; ++s) {
            int rev = (int)(s & 1u);
            for (int step = 0; step < 4; ++step) {
                int arm = rev ? (3 - step) : step;
                double t0 = now_s();
                for (int r = 0; r < reps; ++r) {
                    if (arm == 0) bcir_tensor_mm_kblock_pool(pool2, 0, 1, 1, R, C, 1.0f, x, W32, 0.0f, y_f32c);
                    else if (arm == 1) bcir_asm_avx2_fp32_gemv_pool(pool2, R, C, W32, x, y_f32a);
                    else if (arm == 2) fp16_c_gemv_pool(pool2, R, C, W16, x, y_f16c);
                    else bcir_asm_avx2_f16c_gemv_pool(pool2, R, C, W16, x, y_f16a);
                }
                us[arm][s] = ((now_s() - t0) * 1e6) / (double)reps;
            }
        }
        dist_stats s0 = compute_stats(us[0], n_samples);
        dist_stats s1 = compute_stats(us[1], n_samples);
        dist_stats s2 = compute_stats(us[2], n_samples);
        dist_stats s3 = compute_stats(us[3], n_samples);

        double bytes_fp32 = (double)(R * C * 4u);
        double bytes_fp16 = (double)(R * C * 2u);
        printf("    {\"label\":\"%s\",\"out_rows\":%zu,\"in_cols\":%zu,\"outlier_stress\":%s,\"samples\":%zu,"
               "\"fp32_c_us\":{\"median\":%.2f,\"p10\":%.2f,\"p90\":%.2f,\"bw_gbs\":%.2f},"
               "\"fp32_asm_us\":{\"median\":%.2f,\"p10\":%.2f,\"p90\":%.2f,\"bw_gbs\":%.2f},"
               "\"fp16_c_us\":{\"median\":%.2f,\"p10\":%.2f,\"p90\":%.2f,\"bw_gbs\":%.2f},"
               "\"fp16_f16c_asm_us\":{\"median\":%.2f,\"p10\":%.2f,\"p90\":%.2f,\"bw_gbs\":%.2f},"
               "\"speedup_fp32_asm_vs_fp32_c\":%.3f,"
               "\"speedup_fp16_asm_vs_fp32_asm\":%.3f,"
               "\"speedup_fp16_asm_vs_fp16_c\":%.3f,"
               "\"speedup_fp16_asm_vs_fp32_c\":%.3f,"
               "\"rel_l2_fp32_asm\":%.3e,\"max_abs_fp32_asm\":%.3e,"
               "\"rel_l2_fp16_c\":%.3e,\"rel_l2_fp16_asm\":%.3e,\"max_abs_fp16_asm\":%.3e}%s\n",
               gshapes[gi].label, R, C, gshapes[gi].outlier_stress ? "true" : "false", n_samples,
               s0.median, s0.p10, s0.p90, bytes_fp32 / (s0.median * 1e3),
               s1.median, s1.p10, s1.p90, bytes_fp32 / (s1.median * 1e3),
               s2.median, s2.p10, s2.p90, bytes_fp16 / (s2.median * 1e3),
               s3.median, s3.p10, s3.p90, bytes_fp16 / (s3.median * 1e3),
               s0.median / s1.median,
               s1.median / s3.median,
               s2.median / s3.median,
               s0.median / s3.median,
               rel_f32a, max_f32a, rel_f16c, rel_f16a, max_f16a,
               (gi + 1u < n_g) ? "," : "");

        free(W32); free(W16); free(x); free(y_f32c); free(y_f32a); free(y_f16c); free(y_f16a);
    }
    printf("  ],\n");

    /* ========================================================================
     * Part 3: ASM-6 Exact Full-Step Amdahl Wall-Clock Attribution
     * ======================================================================== */
    printf("  \"asm6_decoder_amdahl_attribution\": [\n");
    run_decoder_attribution(pool2, "6.45M_d256_L6_V8192",  8192, 256, 4, 2, 6,  688, 4, 256, 6, 1);
    run_decoder_attribution(pool2, "15.7M_d384_L8_V8192",  8192, 384, 6, 3, 8, 1024, 4, 256, 4, 0);
    run_decoder_attribution(pool2, "27.4M_d512_L8_V8192",  8192, 512, 8, 4, 8, 1376, 4, 256, 3, 0);
    printf("\n  ]\n}\n");

    bcir_tensor_pool_stop(pool2);
    free(pmem2);
    return 0;
}
