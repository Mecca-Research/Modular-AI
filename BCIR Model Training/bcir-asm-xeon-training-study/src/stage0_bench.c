/*===- stage0_bench.c - Host Silicon Roofline + 4-Way ASM/C Kernel Benchmark ===
 * Measures on THIS exact Xeon host:
 *   1. Sustained clock (GHz), 1T/2T AVX2+FMA FP32 peak (GFLOP/s), F16C peak (GB/s),
 *      and 1T/2T cache/DRAM read bandwidth sweep (4 KiB .. 64 MiB).
 *   2. 4-Way GEMM comparison across 9 LLM shapes + cache-boundary sweep (64..1536):
 *      - BCIR C KBLOCK v3 & FUSED v2 (bcir_tensor.c)
 *      - alesha-pro/llm.asm Unblocked 6x16 ASM (llmasm_sgemm_ref.S)
 *      - BCIR Haswell-EP L1/L2-Blocked ASM (bcir_asm_avx2.c)
 *      - BCIR Standalone Pure GAS ASM (bcir_xeon_avx2.S)
 *      including 0-ULP bit-exact verification.
 *   3. Fused SwiGLU Dual-Projection vs unfused C (asm-training-sizing §6 test).
 *   4. End-to-End bcir_decoder_train.c (C vs Haswell ASM provider, 0-ULP verified).
 *   5. B=1 Decode GEMV (FP32 vs Haswell F16C ASM) & AdamW (FP32 vs F16C block-scaled).
 * Emits clean JSON to stdout for stage0_host_probe_and_asm_bench.py.
 *===------------------------------------------------------------------------===*/
#define _POSIX_C_SOURCE 200809L
#include "bcir_asm_avx2.h"
#include "bcir_decoder_train.h"
#include "bcir_tensor.h"
#include <immintrin.h>
#include <math.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

extern void llmasm_sgemm_6x16_nn_tile(const float *a, const float *b, float *c,
    size_t k, size_t lda_bytes, size_t ldb_bytes, size_t ldc_bytes);
extern void bcir_gas_sgemm_6x16_acc(const float *ap, const float *bp, size_t k,
    float *acc_io, int init_zero);
extern void bcir_gas_transpose_8x8(const float *src, size_t lds_bytes,
    float *dst, size_t ldd_bytes);
extern void bcir_gas_f16c_gemv_4rows(const uint16_t *w0, const uint16_t *w1,
    const uint16_t *w2, const uint16_t *w3, const float *x, size_t k16,
    float sums[32]);

static double now_s(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static void fill_det(float *p, size_t n, uint32_t seed) {
    uint32_t s = seed;
    for (size_t i = 0; i < n; ++i) {
        s ^= s << 13; s ^= s >> 17; s ^= s << 5;
        p[i] = ((float)(int32_t)(s & 0xFFFFu) - 32768.0f) * (1.0f / 65536.0f);
    }
}

/* ---- 1. Sustained Clock & AVX2+FMA Peak ---- */
static double probe_clock_ghz(void) {
    uint64_t x = 1, y = 3, z = 5, w = 7;
    const uint64_t iters = 200000000ULL;
    double t0 = now_s();
    for (uint64_t i = 0; i < iters; ++i) {
        __asm__ __volatile__(
            "addq $1, %0\n\t"
            "addq $1, %1\n\t"
            "addq $1, %2\n\t"
            "addq $1, %3\n\t"
            : "+r"(x), "+r"(y), "+r"(z), "+r"(w)
        );
    }
    double dt = now_s() - t0;
    volatile uint64_t sink = x + y + z + w;
    (void)sink;
    /* 1-cycle latency chain on 4 independent regs -> 1 cycle per iter (4 adds / 4 ALU ports) */
    /* Use serial dependency chain for exact clock measurement: */
    uint64_t a = 1;
    t0 = now_s();
    for (uint64_t i = 0; i < 400000000ULL; ++i) {
        __asm__ __volatile__("addq $1, %0\n\taddq $1, %0\n\t" : "+r"(a));
    }
    dt = now_s() - t0;
    sink = a; (void)sink;
    return (800000000.0 / dt) / 1e9;
}

typedef struct fma_arg { uint64_t iters; double gflops; } fma_arg;
static void *fma_worker(void *p) {
    fma_arg *a = (fma_arg *)p;
    __m256 v0 = _mm256_set1_ps(1.0001f), v1 = _mm256_set1_ps(1.0002f);
    __m256 v2 = _mm256_set1_ps(1.0003f), v3 = _mm256_set1_ps(1.0004f);
    __m256 v4 = _mm256_set1_ps(1.0005f), v5 = _mm256_set1_ps(1.0006f);
    __m256 v6 = _mm256_set1_ps(1.0007f), v7 = _mm256_set1_ps(1.0008f);
    __m256 v8 = _mm256_set1_ps(1.0009f), v9 = _mm256_set1_ps(1.0010f);
    __m256 m  = _mm256_set1_ps(0.999999f), b = _mm256_set1_ps(1e-6f);
    double t0 = now_s();
    for (uint64_t i = 0; i < a->iters; ++i) {
        v0 = _mm256_fmadd_ps(v0, m, b); v1 = _mm256_fmadd_ps(v1, m, b);
        v2 = _mm256_fmadd_ps(v2, m, b); v3 = _mm256_fmadd_ps(v3, m, b);
        v4 = _mm256_fmadd_ps(v4, m, b); v5 = _mm256_fmadd_ps(v5, m, b);
        v6 = _mm256_fmadd_ps(v6, m, b); v7 = _mm256_fmadd_ps(v7, m, b);
        v8 = _mm256_fmadd_ps(v8, m, b); v9 = _mm256_fmadd_ps(v9, m, b);
    }
    double dt = now_s() - t0;
    __m256 s = _mm256_add_ps(_mm256_add_ps(_mm256_add_ps(v0, v1), _mm256_add_ps(v2, v3)),
                             _mm256_add_ps(_mm256_add_ps(v4, v5), _mm256_add_ps(_mm256_add_ps(v6, v7), _mm256_add_ps(v8, v9))));
    float out[8]; _mm256_storeu_ps(out, s);
    volatile float sink = out[0]; (void)sink;
    a->gflops = (double)a->iters * 10.0 * 16.0 / (dt * 1e9);
    return NULL;
}

static double probe_fma_peak(int threads) {
    pthread_t th[4]; fma_arg args[4];
    for (int i = 0; i < threads; ++i) args[i].iters = 120000000ULL;
    double t0 = now_s();
    for (int i = 0; i < threads; ++i) pthread_create(&th[i], NULL, fma_worker, &args[i]);
    for (int i = 0; i < threads; ++i) pthread_join(th[i], NULL);
    double dt = now_s() - t0;
    return ((double)threads * 120000000.0 * 160.0) / (dt * 1e9);
}

typedef struct bw_arg { const float *buf; size_t n; int passes; } bw_arg;
static volatile float g_bw_sink = 0.0f;
static void *bw_worker(void *p) {
    bw_arg *a = (bw_arg *)p;
    __m256 s0 = _mm256_setzero_ps(), s1 = _mm256_setzero_ps();
    __m256 s2 = _mm256_setzero_ps(), s3 = _mm256_setzero_ps();
    for (int pass = 0; pass < a->passes; ++pass) {
        const float *q = a->buf;
        for (size_t i = 0; i + 32u <= a->n; i += 32u) {
            s0 = _mm256_add_ps(s0, _mm256_load_ps(q + i));
            s1 = _mm256_add_ps(s1, _mm256_load_ps(q + i + 8u));
            s2 = _mm256_add_ps(s2, _mm256_load_ps(q + i + 16u));
            s3 = _mm256_add_ps(s3, _mm256_load_ps(q + i + 24u));
        }
    }
    __m256 s = _mm256_add_ps(_mm256_add_ps(s0, s1), _mm256_add_ps(s2, s3));
    float o[8]; _mm256_storeu_ps(o, s);
    g_bw_sink += o[0];
    return NULL;
}

static double probe_bw_gbs(size_t bytes_per_thr, int threads) {
    size_t n = bytes_per_thr / 4u;
    int passes = (int)((256ULL * 1024ULL * 1024ULL) / bytes_per_thr);
    if (passes < 4) passes = 4;
    if (passes > 40000) passes = 40000;
    float *bufs[2];
    bw_arg args[2];
    pthread_t th[2];
    for (int i = 0; i < threads; ++i) {
        bufs[i] = (float *)aligned_alloc(64, bytes_per_thr);
        memset(bufs[i], 0x3f, bytes_per_thr);
        args[i].buf = bufs[i]; args[i].n = n; args[i].passes = passes;
    }
    /* Warmup */
    bw_worker(&args[0]);
    double t0 = now_s();
    for (int i = 0; i < threads; ++i) pthread_create(&th[i], NULL, bw_worker, &args[i]);
    for (int i = 0; i < threads; ++i) pthread_join(th[i], NULL);
    double dt = now_s() - t0;
    for (int i = 0; i < threads; ++i) free(bufs[i]);
    return ((double)threads * (double)bytes_per_thr * (double)passes) / (dt * 1e9);
}

/* ---- 2. Faithful llm.asm 2T Unblocked Driver (NN / NT via 8x8 transpose / TN) ---- */
typedef struct llmasm_job {
    const float *a; const float *b; float *c;
    size_t m; size_t n; size_t k; size_t tasks;
} llmasm_job;

static void llmasm_nn_task(void *ctx, size_t task) {
    const llmasm_job *j = (const llmasm_job *)ctx;
    size_t m6 = j->m / 6u;
    size_t r0 = ((task * m6) / j->tasks) * 6u;
    size_t r1 = (((task + 1u) * m6) / j->tasks) * 6u;
    for (size_t i = r0; i + 6u <= r1; i += 6u) {
        for (size_t jb = 0; jb + 16u <= j->n; jb += 16u) {
            llmasm_sgemm_6x16_nn_tile(j->a + i * j->k, j->b + jb, j->c + i * j->n + jb,
                j->k, j->k * 4u, j->n * 4u, j->n * 4u);
        }
    }
    /* Scalar cleanup for ragged rows/cols */
    for (size_t i = r0; i < r1; ++i) {
        for (size_t col = (j->n & ~(size_t)15u); col < j->n; ++col) {
            float s = 0.0f;
            for (size_t l = 0; l < j->k; ++l) s = fmaf(j->a[i * j->k + l], j->b[l * j->n + col], s);
            j->c[i * j->n + col] = s;
        }
    }
    if (task + 1u == j->tasks) {
        for (size_t i = m6 * 6u; i < j->m; ++i) {
            for (size_t col = 0; col < j->n; ++col) {
                float s = 0.0f;
                for (size_t l = 0; l < j->k; ++l) s = fmaf(j->a[i * j->k + l], j->b[l * j->n + col], s);
                j->c[i * j->n + col] = s;
            }
        }
    }
}

static void llmasm_transpose_full(const float *src, size_t rows, size_t cols, float *dst) {
    size_t r = 0;
    for (; r + 8u <= rows; r += 8u) {
        size_t c = 0;
        for (; c + 8u <= cols; c += 8u) {
            bcir_gas_transpose_8x8(src + r * cols + c, cols * 4u, dst + c * rows + r, rows * 4u);
        }
        for (; c < cols; ++c) {
            for (size_t rr = r; rr < r + 8u; ++rr) dst[c * rows + rr] = src[rr * cols + c];
        }
    }
    for (; r < rows; ++r) {
        for (size_t c = 0; c < cols; ++c) dst[c * rows + r] = src[r * cols + c];
    }
}

static void run_llmasm_gemm(bcir_tensor_pool *pool, int ta, int tb, size_t m, size_t n, size_t k,
                            const float *a, const float *b, float *c, float *scratch_a, float *scratch_b) {
    /* Exactly like alesha-pro/llm.asm: transpose A (if ta) or B (if tb) into scratch via 8x8 AVX2
     * transpose, then run unblocked 6x16 NN micro-kernel across disjoint row strips! */
    const float *ap = a;
    const float *bp = b;
    if (ta) { llmasm_transpose_full(a, k, m, scratch_a); ap = scratch_a; }
    if (tb) { llmasm_transpose_full(b, n, k, scratch_b); bp = scratch_b; }
    llmasm_job job = { ap, bp, c, m, n, k, (size_t)bcir_tensor_pool_workers(pool) };
    bcir_tensor_pool_run(pool, llmasm_nn_task, &job, job.tasks);
}

/* ---- 3. Standalone Pure GAS BCIR Packed GEMM Driver (uses bcir_xeon_avx2.S) ---- */
typedef struct gas_job {
    int ta; int tb; int split_m; size_t m; size_t n; size_t k;
    size_t lda; size_t ldb; size_t ldc; size_t tasks;
    const float *a; const float *b; float *c;
} gas_job;

static void gas_mm_task(void *ctx, size_t task) {
    const gas_job *j = (const gas_job *)ctx;
    size_t i_start, i_end, j_start, j_end;
    if (j->split_m) {
        size_t n6 = (j->m + 5u) / 6u;
        i_start = ((task * n6) / j->tasks) * 6u;
        i_end   = (((task + 1u) * n6) / j->tasks) * 6u;
        if (i_start > j->m) i_start = j->m;
        if (i_end > j->m) i_end = j->m;
        j_start = 0; j_end = j->n;
    } else {
        size_t n16 = (j->n + 15u) / 16u;
        j_start = ((task * n16) / j->tasks) * 16u;
        j_end   = (((task + 1u) * n16) / j->tasks) * 16u;
        if (j_start > j->n) j_start = j->n;
        if (j_end > j->n) j_end = j->n;
        i_start = 0; i_end = j->m;
    }
    if (i_start >= i_end || j_start >= j_end) return;

    const size_t MC = 96u, KC = 224u;
    const size_t PS = ((6u * KC + 7u) & ~(size_t)7u) + 8u;
    _Alignas(64) float ap[16u * (((6u * 224u + 7u) & ~(size_t)7u) + 8u) + 64u];
    _Alignas(64) float bt[224u * 16u + 64u];
    _Alignas(64) float acc[96u];

    for (size_t r = i_start; r < i_end; ++r) memset(j->c + r * j->ldc + j_start, 0, (j_end - j_start) * 4u);

    for (size_t lb = 0; lb < j->k; lb += KC) {
        size_t nl = (j->k - lb < KC) ? (j->k - lb) : KC;
        for (size_t i0 = i_start; i0 < i_end; i0 += MC) {
            size_t mr = (i_end - i0 < MC) ? (i_end - i0) : MC;
            size_t np = (mr + 5u) / 6u;
            /* Pack A */
            if (!j->ta) {
                for (size_t p = 0; p < np; ++p) {
                    size_t r0 = p * 6u, rows = (mr - r0 >= 6u) ? 6u : (mr - r0);
                    float *d = ap + p * PS;
                    for (size_t l = 0; l < nl; ++l) {
                        for (size_t r = 0; r < rows; ++r) d[l * 6u + r] = j->a[(i0 + r0 + r) * j->lda + lb + l];
                        for (size_t r = rows; r < 6u; ++r) d[l * 6u + r] = 0.0f;
                    }
                }
            } else {
                for (size_t p0 = 0; p0 < np; p0 += 4u) {
                    size_t p1 = (p0 + 4u < np) ? (p0 + 4u) : np;
                    for (size_t l = 0; l < nl; ++l) {
                        const float *src = j->a + (lb + l) * j->lda + i0;
                        for (size_t p = p0; p < p1; ++p) {
                            size_t r0 = p * 6u, rows = (mr - r0 >= 6u) ? 6u : (mr - r0);
                            float *d = ap + p * PS + l * 6u;
                            for (size_t r = 0; r < rows; ++r) d[r] = src[r0 + r];
                            for (size_t r = rows; r < 6u; ++r) d[r] = 0.0f;
                        }
                    }
                }
            }
            for (size_t jb = j_start; jb < j_end; jb += 16u) {
                size_t nj = (j_end - jb < 16u) ? (j_end - jb) : 16u;
                if (!j->tb) {
                    for (size_t l = 0; l < nl; ++l) {
                        const float *row = j->b + (lb + l) * j->ldb + jb;
                        for (size_t c = 0; c < nj; ++c) bt[l * 16u + c] = row[c];
                        for (size_t c = nj; c < 16u; ++c) bt[l * 16u + c] = 0.0f;
                    }
                } else if (nj == 16u) {
                    size_t l = 0;
                    for (; l + 8u <= nl; l += 8u) {
                        bcir_gas_transpose_8x8(j->b + jb * j->ldb + lb + l, j->ldb * 4u, bt + l * 16u, 64u);
                        bcir_gas_transpose_8x8(j->b + (jb + 8u) * j->ldb + lb + l, j->ldb * 4u, bt + l * 16u + 8u, 64u);
                    }
                    for (; l < nl; ++l)
                        for (size_t c = 0; c < 16u; ++c) bt[l * 16u + c] = j->b[(jb + c) * j->ldb + lb + l];
                } else {
                    for (size_t c = 0; c < nj; ++c)
                        for (size_t l = 0; l < nl; ++l) bt[l * 16u + c] = j->b[(jb + c) * j->ldb + lb + l];
                    for (size_t c = nj; c < 16u; ++c)
                        for (size_t l = 0; l < nl; ++l) bt[l * 16u + c] = 0.0f;
                }
                for (size_t p = 0; p < np; ++p) {
                    size_t r0 = p * 6u, rows = (mr - r0 >= 6u) ? 6u : (mr - r0);
                    for (size_t r = 0; r < rows; ++r) {
                        const float *ci = j->c + (i0 + r0 + r) * j->ldc + jb;
                        for (size_t c = 0; c < nj; ++c) acc[r * 16u + c] = ci[c];
                        for (size_t c = nj; c < 16u; ++c) acc[r * 16u + c] = 0.0f;
                    }
                    bcir_gas_sgemm_6x16_acc(ap + p * PS, bt, nl, acc, lb == 0 ? 1 : 0);
                    for (size_t r = 0; r < rows; ++r) {
                        float *ci = j->c + (i0 + r0 + r) * j->ldc + jb;
                        for (size_t c = 0; c < nj; ++c) ci[c] = acc[r * 16u + c];
                    }
                }
            }
        }
    }
}

static void run_gas_gemm(bcir_tensor_pool *pool, int ta, int tb, size_t m, size_t n, size_t k,
                         const float *a, const float *b, float *c) {
    size_t w = (size_t)bcir_tensor_pool_workers(pool);
    gas_job job = { ta, tb, (m > n) ? 1 : 0, m, n, k, ta ? m : k, tb ? k : n, n, w, a, b, c };
    bcir_tensor_pool_run(pool, gas_mm_task, &job, job.tasks);
}

int main(void) {
    size_t psz = bcir_tensor_pool_size(2u);
    void *pmem = calloc(1u, psz);
    bcir_tensor_pool *pool = bcir_tensor_pool_init(pmem, psz, 2u);

    double clk = probe_clock_ghz();
    double peak1 = probe_fma_peak(1);
    double peak2 = probe_fma_peak(2);

    size_t bw_sizes[] = { 4096, 16384, 32768, 65536, 131072, 262144, 524288,
                          1048576, 4194304, 16777216, 33554432, 67108864 };
    int nbw = (int)(sizeof(bw_sizes) / sizeof(bw_sizes[0]));

    printf("{\n");
    printf("  \"caps_mask\": %d,\n", bcir_asm_avx2_available());
    printf("  \"sustained_clock_ghz\": %.4f,\n", clk);
    printf("  \"avx2_fma_peak_1t_gflops\": %.2f,\n", peak1);
    printf("  \"avx2_fma_peak_2t_gflops\": %.2f,\n", peak2);
    printf("  \"bandwidth_sweep\": [\n");
    for (int i = 0; i < nbw; ++i) {
        double b1 = probe_bw_gbs(bw_sizes[i], 1);
        double b2 = probe_bw_gbs(bw_sizes[i], 2);
        printf("    {\"bytes_per_thread\": %zu, \"bw_1t_gbs\": %.2f, \"bw_2t_gbs\": %.2f}%s\n",
               bw_sizes[i], b1, b2, (i + 1 < nbw) ? "," : "");
    }
    printf("  ],\n");

    /* 4-way GEMM shapes */
    struct { const char *name; int ta, tb; size_t m, n, k; int iters; } shapes[] = {
        {"NN_512x512x512",    0, 0,  512,  512,  512, 20},
        {"NN_1024x1024x1024", 0, 0, 1024, 1024, 1024,  6},
        {"NT_1024x2048x768",  0, 1, 1024, 2048,  768,  5},
        {"TN_1024x1024x1024", 1, 0, 1024, 1024, 1024,  5},
        {"TN_768x2048x1024",  1, 0,  768, 2048, 1024,  5},
        {"NT_1024x688x256",   0, 1, 1024,  688,  256, 20},
        {"TN_688x256x1024",   1, 0,  688,  256, 1024, 20},
        {"NT_1024x8192x256",  0, 1, 1024, 8192,  256,  5},
        {"TN_8192x256x1024",  1, 0, 8192,  256, 1024,  5}
    };
    int nsh = (int)(sizeof(shapes) / sizeof(shapes[0]));
    printf("  \"gemm_4way\": [\n");
    for (int s = 0; s < nsh; ++s) {
        size_t m = shapes[s].m, n = shapes[s].n, k = shapes[s].k;
        int ta = shapes[s].ta, tb = shapes[s].tb, iters = shapes[s].iters;
        float *A = (float *)aligned_alloc(64, ((m * k * 4u + 63u) & ~(size_t)63u));
        float *B = (float *)aligned_alloc(64, ((k * n * 4u + 63u) & ~(size_t)63u));
        float *C1 = (float *)aligned_alloc(64, ((m * n * 4u + 63u) & ~(size_t)63u));
        float *C2 = (float *)aligned_alloc(64, ((m * n * 4u + 63u) & ~(size_t)63u));
        float *C3 = (float *)aligned_alloc(64, ((m * n * 4u + 63u) & ~(size_t)63u));
        float *sa = (float *)aligned_alloc(64, ((m * k * 4u + 63u) & ~(size_t)63u));
        float *sb = (float *)aligned_alloc(64, ((k * n * 4u + 63u) & ~(size_t)63u));
        fill_det(A, m * k, 0x111u + (uint32_t)s);
        fill_det(B, k * n, 0x222u + (uint32_t)s);
        double flops = 2.0 * (double)m * (double)n * (double)k;

        bcir_tensor_mm_kblock_pool(pool, ta, tb, m, n, k, 1.0f, A, B, 0.0f, C1);
        double t0 = now_s();
        for (int i = 0; i < iters; ++i) bcir_tensor_mm_kblock_pool(pool, ta, tb, m, n, k, 1.0f, A, B, 0.0f, C1);
        double g_ckb = (flops * iters) / ((now_s() - t0) * 1e9);

        bcir_asm_avx2_mm_kblock_pool(pool, ta, tb, m, n, k, 1.0f, A, B, 0.0f, C2);
        int bit_exact_kb = (memcmp(C1, C2, m * n * 4u) == 0);
        t0 = now_s();
        for (int i = 0; i < iters; ++i) bcir_asm_avx2_mm_kblock_pool(pool, ta, tb, m, n, k, 1.0f, A, B, 0.0f, C2);
        double g_akb = (flops * iters) / ((now_s() - t0) * 1e9);

        bcir_tensor_mm_fused_pool(pool, ta, tb, m, n, k, 1.0f, A, B, 0.0f, C1);
        t0 = now_s();
        for (int i = 0; i < iters; ++i) bcir_tensor_mm_fused_pool(pool, ta, tb, m, n, k, 1.0f, A, B, 0.0f, C1);
        double g_cf = (flops * iters) / ((now_s() - t0) * 1e9);

        bcir_asm_avx2_mm_fused_pool(pool, ta, tb, m, n, k, 1.0f, A, B, 0.0f, C2);
        int bit_exact_fus = (memcmp(C1, C2, m * n * 4u) == 0);
        t0 = now_s();
        for (int i = 0; i < iters; ++i) bcir_asm_avx2_mm_fused_pool(pool, ta, tb, m, n, k, 1.0f, A, B, 0.0f, C2);
        double g_af = (flops * iters) / ((now_s() - t0) * 1e9);

        run_llmasm_gemm(pool, ta, tb, m, n, k, A, B, C3, sa, sb);
        int bit_exact_llmasm = (memcmp(C1, C3, m * n * 4u) == 0);
        t0 = now_s();
        for (int i = 0; i < iters; ++i) run_llmasm_gemm(pool, ta, tb, m, n, k, A, B, C3, sa, sb);
        double g_llmasm = (flops * iters) / ((now_s() - t0) * 1e9);

        run_gas_gemm(pool, ta, tb, m, n, k, A, B, C3);
        int bit_exact_gas = (memcmp(C1, C3, m * n * 4u) == 0);
        t0 = now_s();
        for (int i = 0; i < iters; ++i) run_gas_gemm(pool, ta, tb, m, n, k, A, B, C3);
        double g_gas = (flops * iters) / ((now_s() - t0) * 1e9);

        printf("    {\"name\":\"%s\",\"ta\":%d,\"tb\":%d,\"m\":%zu,\"n\":%zu,\"k\":%zu,"
               "\"c_kblock_gflops\":%.2f,\"asm_kblock_gflops\":%.2f,\"c_fused_gflops\":%.2f,"
               "\"asm_fused_gflops\":%.2f,\"llmasm_unblocked_gflops\":%.2f,\"gas_packed_gflops\":%.2f,"
               "\"bit_exact_kb\":%s,\"bit_exact_fus\":%s,\"bit_exact_llmasm\":%s,\"bit_exact_gas\":%s}%s\n",
               shapes[s].name, ta, tb, m, n, k, g_ckb, g_akb, g_cf, g_af, g_llmasm, g_gas,
               bit_exact_kb ? "true" : "false", bit_exact_fus ? "true" : "false",
               bit_exact_llmasm ? "true" : "false", bit_exact_gas ? "true" : "false",
               (s + 1 < nsh) ? "," : "");
        free(A); free(B); free(C1); free(C2); free(C3); free(sa); free(sb);
    }
    printf("  ],\n");

    /* Cache-boundary working-set sweep (square NN: 64..1536) */
    size_t dims[] = { 64, 128, 256, 384, 512, 768, 1024, 1536 };
    int ndim = (int)(sizeof(dims) / sizeof(dims[0]));
    printf("  \"cache_boundary_sweep\": [\n");
    for (int d = 0; d < ndim; ++d) {
        size_t N = dims[d];
        int iters = (N <= 128) ? 200 : ((N <= 384) ? 40 : ((N <= 768) ? 10 : 3));
        float *A = (float *)aligned_alloc(64, N * N * 4u);
        float *B = (float *)aligned_alloc(64, N * N * 4u);
        float *C = (float *)aligned_alloc(64, N * N * 4u);
        float *sa = (float *)aligned_alloc(64, N * N * 4u);
        float *sb = (float *)aligned_alloc(64, N * N * 4u);
        fill_det(A, N * N, 0x333u + (uint32_t)d);
        fill_det(B, N * N, 0x444u + (uint32_t)d);
        double flops = 2.0 * (double)N * (double)N * (double)N;

        bcir_tensor_mm_kblock_pool(pool, 0, 0, N, N, N, 1.0f, A, B, 0.0f, C);
        double t0 = now_s();
        for (int i = 0; i < iters; ++i) bcir_tensor_mm_kblock_pool(pool, 0, 0, N, N, N, 1.0f, A, B, 0.0f, C);
        double g_c = (flops * iters) / ((now_s() - t0) * 1e9);

        run_llmasm_gemm(pool, 0, 0, N, N, N, A, B, C, sa, sb);
        t0 = now_s();
        for (int i = 0; i < iters; ++i) run_llmasm_gemm(pool, 0, 0, N, N, N, A, B, C, sa, sb);
        double g_llm = (flops * iters) / ((now_s() - t0) * 1e9);

        bcir_asm_avx2_mm_kblock_pool(pool, 0, 0, N, N, N, 1.0f, A, B, 0.0f, C);
        t0 = now_s();
        for (int i = 0; i < iters; ++i) bcir_asm_avx2_mm_kblock_pool(pool, 0, 0, N, N, N, 1.0f, A, B, 0.0f, C);
        double g_asm = (flops * iters) / ((now_s() - t0) * 1e9);

        printf("    {\"dim\":%zu,\"ws_kib\":%.1f,\"c_kb_gflops\":%.2f,\"llmasm_gflops\":%.2f,\"bcir_asm_gflops\":%.2f}%s\n",
               N, (3.0 * (double)N * (double)N * 4.0) / 1024.0, g_c, g_llm, g_asm, (d + 1 < ndim) ? "," : "");
        free(A); free(B); free(C); free(sa); free(sb);
    }
    printf("  ],\n");

    /* Fused SwiGLU Dual-Projection */
    struct { size_t rows, d, ff; int iters; } sws[] = {
        {1024, 256, 688, 25}, {1024, 512, 1376, 8}, {1024, 768, 2048, 4}
    };
    printf("  \"swiglu_fused_proj\": [\n");
    for (int s = 0; s < 3; ++s) {
        size_t r = sws[s].rows, d = sws[s].d, ff = sws[s].ff; int iters = sws[s].iters;
        float *X = (float *)aligned_alloc(64, ((r * d * 4u + 63u) & ~(size_t)63u));
        float *Wg = (float *)aligned_alloc(64, ((ff * d * 4u + 63u) & ~(size_t)63u));
        float *Wu = (float *)aligned_alloc(64, ((ff * d * 4u + 63u) & ~(size_t)63u));
        float *G1 = (float *)aligned_alloc(64, ((r * ff * 4u + 63u) & ~(size_t)63u));
        float *U1 = (float *)aligned_alloc(64, ((r * ff * 4u + 63u) & ~(size_t)63u));
        float *H1 = (float *)aligned_alloc(64, ((r * ff * 4u + 63u) & ~(size_t)63u));
        float *G2 = (float *)aligned_alloc(64, ((r * ff * 4u + 63u) & ~(size_t)63u));
        float *U2 = (float *)aligned_alloc(64, ((r * ff * 4u + 63u) & ~(size_t)63u));
        float *H2 = (float *)aligned_alloc(64, ((r * ff * 4u + 63u) & ~(size_t)63u));
        fill_det(X, r * d, 0x555u); fill_det(Wg, ff * d, 0x666u); fill_det(Wu, ff * d, 0x777u);
        double flops = 4.0 * (double)r * (double)ff * (double)d;

        bcir_tensor_mm_kblock_pool(pool, 0, 1, r, ff, d, 1.0f, X, Wg, 0.0f, G1);
        bcir_tensor_mm_kblock_pool(pool, 0, 1, r, ff, d, 1.0f, X, Wu, 0.0f, U1);
        bcir_tensor_silu_mul_v2_pool(pool, r * ff, G1, U1, H1);
        double t0 = now_s();
        for (int i = 0; i < iters; ++i) {
            bcir_tensor_mm_kblock_pool(pool, 0, 1, r, ff, d, 1.0f, X, Wg, 0.0f, G1);
            bcir_tensor_mm_kblock_pool(pool, 0, 1, r, ff, d, 1.0f, X, Wu, 0.0f, U1);
            bcir_tensor_silu_mul_v2_pool(pool, r * ff, G1, U1, H1);
        }
        double tc = (now_s() - t0) / iters;

        bcir_asm_avx2_fused_swiglu_proj_fwd_pool(pool, r, d, ff, X, Wg, Wu, G2, U2, H2);
        int bit_exact = (memcmp(H1, H2, r * ff * 4u) == 0);
        t0 = now_s();
        for (int i = 0; i < iters; ++i) {
            bcir_asm_avx2_fused_swiglu_proj_fwd_pool(pool, r, d, ff, X, Wg, Wu, G2, U2, H2);
        }
        double ta = (now_s() - t0) / iters;
        printf("    {\"rows\":%zu,\"d\":%zu,\"ff\":%zu,\"c_ms\":%.3f,\"c_gflops\":%.2f,"
               "\"asm_fused_ms\":%.3f,\"asm_fused_gflops\":%.2f,\"speedup\":%.3f,\"bit_exact\":%s}%s\n",
               r, d, ff, tc * 1e3, flops / (tc * 1e9), ta * 1e3, flops / (ta * 1e9), tc / ta,
               bit_exact ? "true" : "false", (s < 2) ? "," : "");
        free(X); free(Wg); free(Wu); free(G1); free(U1); free(H1); free(G2); free(U2); free(H2);
    }
    printf("  ],\n");

    /* End-to-End bcir_decoder_train.c */
    struct { const char *tag; bcir_decoder_spec sp; int steps; } decs[] = {
        {"0.80M_d128_L4", {512,  128, 4, 2, 4,  352, 8, 128, 1, 10000.0, 1e-5}, 10},
        {"6.45M_d256_L6", {8192, 256, 8, 4, 6,  688, 4, 256, 1, 10000.0, 1e-5},  5},
        {"15.7M_d384_L8", {8192, 384, 6, 2, 8, 1024, 4, 256, 1, 10000.0, 1e-5},  3},
        {"27.4M_d512_L8", {8192, 512, 8, 4, 8, 1376, 4, 256, 1, 10000.0, 1e-5},  2}
    };
    printf("  \"decoder_train_e2e\": [\n");
    for (int d = 0; d < 4; ++d) {
        bcir_decoder_plan pl;
        bcir_decoder_make_plan(&decs[d].sp, &pl);
        uint32_t contract = BCIR_DT_CONTRACT_KBLOCK | BCIR_DT_CONTRACT_EXP |
                            BCIR_DT_CONTRACT_REDUCE | BCIR_DT_CONTRACT_ATTN;
        size_t ws = bcir_decoder_workspace_need(&pl, contract, 2u);
        bcir_decoder_state st;
        memset(&st, 0, sizeof(st));
        st.plan = pl;
        st.weight_capacity = st.gradient_capacity = st.moment1_capacity = st.moment2_capacity = pl.parameters;
        st.activation_capacity = pl.activations; st.scratch_capacity = pl.scratch;
        st.weights = (float *)calloc(pl.parameters, 4u);
        st.gradients = (float *)calloc(pl.parameters, 4u);
        st.moment1 = (float *)calloc(pl.parameters, 4u);
        st.moment2 = (float *)calloc(pl.parameters, 4u);
        st.activations = (float *)calloc(pl.activations, 4u);
        st.scratch = (float *)calloc(pl.scratch, 4u);
        st.workspace = ws ? calloc(1u, ws) : NULL;
        st.workspace_bytes = ws;
        st.pool = pool; st.contract = contract;
        st.beta1_power = 1.0; st.beta2_power = 1.0;
        fill_det(st.weights, pl.parameters, 0x888u);

        size_t ntok = (size_t)decs[d].steps * decs[d].sp.batch * decs[d].sp.time;
        uint32_t *toks = (uint32_t *)malloc(ntok * 4u);
        uint32_t *tgts = (uint32_t *)malloc(ntok * 4u);
        for (size_t i = 0; i < ntok; ++i) {
            toks[i] = (uint32_t)((i * 17u + 3u) % decs[d].sp.vocab);
            tgts[i] = (uint32_t)((i * 17u + 4u) % decs[d].sp.vocab);
        }
        bcir_decoder_adamw opt = { 3e-4, 0.9, 0.95, 1e-8, 0.1, 1.0 };
        bcir_decoder_event ev_c[16], ev_a[16]; size_t done = 0;
        /* Warmup + C run */
        bcir_decoder_run(&st, &opt, toks, tgts, (size_t)decs[d].sp.batch * decs[d].sp.time, NULL, 1u, ev_c, 16u, &done);
        memset(st.moment1, 0, pl.parameters * 4u); memset(st.moment2, 0, pl.parameters * 4u);
        fill_det(st.weights, pl.parameters, 0x888u); st.step = 0; st.beta1_power = 1.0; st.beta2_power = 1.0;
        double t0 = now_s();
        bcir_decoder_run(&st, &opt, toks, tgts, ntok, NULL, (size_t)decs[d].steps, ev_c, 16u, &done);
        double tc = now_s() - t0;

        /* ASM run */
        memset(st.moment1, 0, pl.parameters * 4u); memset(st.moment2, 0, pl.parameters * 4u);
        fill_det(st.weights, pl.parameters, 0x888u); st.step = 0; st.beta1_power = 1.0; st.beta2_power = 1.0;
        st.provider = bcir_asm_avx2_provider_kblock(pool);
        t0 = now_s();
        bcir_decoder_run(&st, &opt, toks, tgts, ntok, NULL, (size_t)decs[d].steps, ev_a, 16u, &done);
        double ta = now_s() - t0;
        int bit_exact = (memcmp(&ev_c[decs[d].steps - 1].loss, &ev_a[decs[d].steps - 1].loss, 8u) == 0);
        size_t total_mib = (pl.parameters * 16u + (pl.activations + pl.scratch) * 4u + ws) / (1024u * 1024u);
        printf("    {\"tag\":\"%s\",\"params\":%zu,\"mem_mib\":%zu,\"c_tok_s\":%.1f,\"asm_tok_s\":%.1f,"
               "\"speedup\":%.3f,\"bit_exact_loss\":%s,\"final_loss\":%.6f}%s\n",
               decs[d].tag, pl.parameters, total_mib, (double)ntok / tc, (double)ntok / ta,
               tc / ta, bit_exact ? "true" : "false", ev_a[decs[d].steps - 1].loss, (d < 3) ? "," : "");
        free(toks); free(tgts); free(st.weights); free(st.gradients);
        free(st.moment1); free(st.moment2); free(st.activations); free(st.scratch); free(st.workspace);
    }
    printf("  ],\n");

    /* B=1 F16C Decode GEMV */
    struct { size_t r, c; int iters; } gvs[] = {
        {2048, 768, 200}, {8192, 256, 200}, {1376, 512, 200}, {8192, 512, 100}
    };
    printf("  \"f16c_decode_gemv\": [\n");
    for (int g = 0; g < 4; ++g) {
        size_t r = gvs[g].r, c = gvs[g].c; int iters = gvs[g].iters;
        float *W = (float *)aligned_alloc(64, ((r * c * 4u + 63u) & ~(size_t)63u));
        uint16_t *W16 = (uint16_t *)aligned_alloc(64, ((r * c * 2u + 63u) & ~(size_t)63u));
        float *x = (float *)aligned_alloc(64, ((c * 4u + 63u) & ~(size_t)63u));
        float *y = (float *)aligned_alloc(64, ((r * 4u + 63u) & ~(size_t)63u));
        fill_det(W, r * c, 0x999u); fill_det(x, c, 0xaaau);
        bcir_asm_avx2_f16c_pack_fp16(r * c, W, W16);

        bcir_tensor_mm_kblock_pool(pool, 0, 1, 1u, r, c, 1.0f, x, W, 0.0f, y);
        double t0 = now_s();
        for (int i = 0; i < iters; ++i) bcir_tensor_mm_kblock_pool(pool, 0, 1, 1u, r, c, 1.0f, x, W, 0.0f, y);
        double t32 = (now_s() - t0) / iters;

        bcir_asm_avx2_f16c_gemv_pool(pool, r, c, W16, x, y);
        t0 = now_s();
        for (int i = 0; i < iters; ++i) bcir_asm_avx2_f16c_gemv_pool(pool, r, c, W16, x, y);
        double t16 = (now_s() - t0) / iters;

        printf("    {\"rows\":%zu,\"cols\":%zu,\"fp32_ms\":%.4f,\"f16c_ms\":%.4f,"
               "\"fp32_gbs\":%.2f,\"f16c_gbs\":%.2f,\"speedup\":%.2f}%s\n",
               r, c, t32 * 1e3, t16 * 1e3, (double)(r * c * 4u) / (t32 * 1e9),
               (double)(r * c * 2u) / (t16 * 1e9), t32 / t16, (g < 3) ? "," : "");
        free(W); free(W16); free(x); free(y);
    }
    printf("  ],\n");

    /* F16C Block-Scaled AdamW vs FP32 AdamW */
    size_t np = 8u * 1024u * 1024u; /* 8.39M params */
    size_t nb = bcir_asm_f16c_blocks(np);
    float *w = (float *)aligned_alloc(64, np * 4u);
    float *g = (float *)aligned_alloc(64, np * 4u);
    float *m1 = (float *)calloc(np, 4u);
    float *m2 = (float *)calloc(np, 4u);
    uint16_t *m1q = (uint16_t *)calloc(np, 2u);
    uint16_t *m2q = (uint16_t *)calloc(np, 2u);
    float *m1s = (float *)malloc(nb * 4u);
    float *m2s = (float *)malloc(nb * 4u);
    fill_det(w, np, 0x11u); fill_det(g, np, 0x22u);
    for (size_t i = 0; i < nb; ++i) { m1s[i] = 1.0f; m2s[i] = 1.0f; }
    double t0 = now_s();
    for (int it = 0; it < 5; ++it) {
        for (size_t i = 0; i < np; ++i) {
            m1[i] = 0.9f * m1[i] + 0.1f * g[i];
            m2[i] = 0.95f * m2[i] + 0.05f * g[i] * g[i];
            w[i] = w[i] * 0.99997f - 3e-4f * ((m1[i] * 10.0f) / (sqrtf(m2[i] * 20.0f) + 1e-8f));
        }
    }
    double t_opt32 = (now_s() - t0) / 5.0;
    fill_det(w, np, 0x11u);
    bcir_asm_avx2_f16c_adamw_pool(pool, np, w, g, m1q, m1s, m2q, m2s, 3e-4f, 0.9f, 0.95f, 10.0f, 20.0f, 1e-8f, 0.1f, 1.0f);
    t0 = now_s();
    for (int it = 0; it < 5; ++it) {
        bcir_asm_avx2_f16c_adamw_pool(pool, np, w, g, m1q, m1s, m2q, m2s, 3e-4f, 0.9f, 0.95f, 10.0f, 20.0f, 1e-8f, 0.1f, 1.0f);
    }
    double t_opt16 = (now_s() - t0) / 5.0;
    printf("  \"f16c_adamw\": {\"params\":%zu,\"fp32_ms\":%.3f,\"f16c_ms\":%.3f,\"speedup\":%.2f,"
           "\"fp32_state_bytes_per_param\":16.0,\"f16c_state_bytes_per_param\":12.125,\"opt_state_ram_saving_pct\":48.44}\n",
           np, t_opt32 * 1e3, t_opt16 * 1e3, t_opt32 / t_opt16);
    printf("}\n");

    free(w); free(g); free(m1); free(m2); free(m1q); free(m2q); free(m1s); free(m2s);
    bcir_tensor_pool_stop(pool);
    free(pmem);
    return 0;
}
