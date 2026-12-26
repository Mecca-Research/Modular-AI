/*===- bcir_kv_hw_bench.c - Haswell-EP HAM-D0 + K5 KV Hardware x Math Bench ===
 *
 * Pure ISO C11 + x86-64 AVX2/FMA3/F16C/POPCNT benchmark measuring:
 *   Part 0A (HAM-D0 on 2-core Haswell-EP):
 *     - Streaming Read/Write/NT-Write BW across 16 KiB .. 256 MiB (1T & 2T)
 *       comparing AVX2, SSE4.2, and scalar (no auto-vec on reference paths).
 *     - Dependent Random Pointer-Chase Latency (4 KiB vs 2 MiB THP madvise)
 *       and Memory-Level Parallelism (1..24 chains) -> dual tier capacities.
 *     - KV-Append Store Policy (64 B .. 4 KiB regular vs NT + readback).
 *     - Compute & Hardware ISA Ceilings (AVX2+FMA FP32, F16C+FMA, POPCNT64).
 *   Part 0B (K5 End-to-End Single-Sequence Decode Attention, 600M-class layer:
 *            H=24, H_kv=6, d_h=64, d_c=256, d_r=32, T=512..65536, 1T & 2T):
 *     1. GQA_TokenMajor_Scalar_FP32         (baseline)
 *     2. GQA_TokenMajor_AVX2_FP32           (token-major stride cliff)
 *     3. GQA_HeadMajor_AVX2_Online_FP32     (64B head-major + Flash online)
 *     4. GQA_HeadMajor_F16C_FP16            (in-register vcvtph2ps + 2M THP)
 *     5. GQA_HeadMajor_Q8_AffineFold        (per-channel affine fold + AVX2)
 *     6. GQA_HeadMajor_Q4_FWHT_AffineFold   (FWHT + whole-byte 4+4 unpack)
 *     7. MLA_Materialized_AVX2_FP32         (on-the-fly W_uk/W_uv trap)
 *     8. MLA_Absorbed_NaiveLoop_F16C        (head-outer loop: 24x traffic)
 *     9. MLA_Absorbed_L1Pinned_FP32         (token-tile outer, 24Q in L1d)
 *    10. MLA_Absorbed_L1Pinned_F16C         (L1d-pinned + F16C 9-line slab)
 *    11. MLA_Absorbed_L1Pinned_Q8_Affine    (L1d-pinned + 5-line Q8+FP16R)
 *    12. MLA_Absorbed_L1Pinned_Q4_FWHT      (L1d-pinned + 3-line Q4+FP16R)
 *    13. MTLA_s2_Absorbed_L1Pinned_F16C     (temporal s=2 absorbed F16C)
 *    14. MTLA_s2_Absorbed_L1Pinned_Q8       (temporal s=2 absorbed Q8)
 *    15. MTLA_s4_Absorbed_L1Pinned_Q8       (temporal s=4 absorbed Q8)
 *    16. Tiered_L2SinkWin_L3Popcnt_ColdQ8   (L2 exact + L3 POPCNT64 + DRAM)
 *   Part 0C (K2.1 MPK Kalman-Slot Mixer Microbench: Scalar FP64 vs AVX2 FP32
 *            across S in {16, 32, 64, 128} slots, H=4, d_h=64, T=256).
 *
 * Build:
 *   gcc -std=c11 -O3 -march=native -ffp-contract=off -Wall -Wextra -Werror \
 *       bcir_kv_hw_bench.c -o bcir_kv_hw_bench -pthread -lm
 *===------------------------------------------------------------------------===*/
#define _GNU_SOURCE
#include <errno.h>
#include <immintrin.h>
#include <math.h>
#include <pthread.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <time.h>
#include <unistd.h>

/* ---------------- utilities ---------------- */
static inline double now_sec(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static int cpus[2];

static void pin_core(int core) {
    cpu_set_t set;
    CPU_ZERO(&set);
    CPU_SET(cpus[core], &set);
    if (sched_setaffinity(0, sizeof(set), &set)) { perror("CPU affinity"); exit(1); }
}

static uint64_t splitmix64(uint64_t *x) {
    uint64_t z = (*x += 0x9E3779B97F4A7C15ULL);
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
    return z ^ (z >> 31);
}

static float rand_uniform(uint64_t *st) {
    return (float)((double)(splitmix64(st) >> 11) * (1.0 / 9007199254740992.0)) * 2.0f - 1.0f;
}

/* Box-Muller Gaussian for realistic KV + heavy-tail outlier channels */
static float rand_normal(uint64_t *st) {
    double u1 = (double)((splitmix64(st) >> 11) + 1ULL) * (1.0 / 9007199254740993.0);
    double u2 = (double)(splitmix64(st) >> 11) * (1.0 / 9007199254740992.0);
    return (float)(sqrt(-2.0 * log(u1)) * cos(6.2831853071795864769 * u2));
}

static void *alloc_aligned_mmap(size_t bytes, int use_thp) {
    size_t align = use_thp ? (2u * 1024u * 1024u) : 4096u;
    size_t sz = (bytes + align - 1u) & ~(align - 1u);
    if (sz == 0) sz = align;
    void *p = NULL;
    if (posix_memalign(&p, align, sz) != 0 || !p) {
        fprintf(stderr, "OOM allocating %zu bytes\n", sz);
        exit(1);
    }
    if (use_thp) {
        (void)madvise(p, sz, MADV_HUGEPAGE);
    } else {
        (void)madvise(p, sz, MADV_NOHUGEPAGE);
    }
    memset(p, 0, sz);
    return p;
}

static int cmp_double(const void *a, const void *b) {
    double da = *(const double *)a, db = *(const double *)b;
    return (da < db) ? -1 : (da > db);
}

static double median_d(double *arr, int n) {
    double tmp[32];
    memcpy(tmp, arr, (size_t)n * sizeof(double));
    qsort(tmp, (size_t)n, sizeof(double), cmp_double);
    if (n & 1) return tmp[n / 2];
    return 0.5 * (tmp[n / 2 - 1] + tmp[n / 2]);
}

static size_t read_vmhwm_kb(void) {
    FILE *f = fopen("/proc/self/status", "r");
    if (!f) return 0;
    char line[256];
    size_t kb = 0;
    while (fgets(line, sizeof(line), f)) {
        if (strncmp(line, "VmHWM:", 6) == 0) {
            (void)sscanf(line + 6, "%zu", &kb);
            break;
        }
    }
    fclose(f);
    return kb;
}

/* ============================================================================
 * PART 0A: Haswell-EP Dual-Capacity Tier Probe (HAM-D0)
 * ============================================================================ */

static _Thread_local volatile float g_sink_f = 0.0f;
static _Thread_local volatile uint64_t g_sink_u64 = 0;

__attribute__((noinline, optimize("no-tree-vectorize")))
static float stream_read_scalar(const float *p, size_t n) {
    float s0 = 0.0f, s1 = 0.0f, s2 = 0.0f, s3 = 0.0f;
    for (size_t i = 0; i < n; i += 4) {
        s0 += p[i + 0];
        s1 += p[i + 1];
        s2 += p[i + 2];
        s3 += p[i + 3];
    }
    return s0 + s1 + s2 + s3;
}

__attribute__((noinline, optimize("no-tree-vectorize")))
static float stream_read_sse42(const float *p, size_t n) {
    __m128 a0 = _mm_setzero_ps(), a1 = _mm_setzero_ps();
    __m128 a2 = _mm_setzero_ps(), a3 = _mm_setzero_ps();
    for (size_t i = 0; i < n; i += 16) {
        a0 = _mm_add_ps(a0, _mm_load_ps(p + i));
        a1 = _mm_add_ps(a1, _mm_load_ps(p + i + 4));
        a2 = _mm_add_ps(a2, _mm_load_ps(p + i + 8));
        a3 = _mm_add_ps(a3, _mm_load_ps(p + i + 12));
    }
    a0 = _mm_add_ps(_mm_add_ps(a0, a1), _mm_add_ps(a2, a3));
    float out[4];
    _mm_storeu_ps(out, a0);
    return out[0] + out[1] + out[2] + out[3];
}

__attribute__((noinline))
static float stream_read_avx2(const float *p, size_t n) {
    __m256 a0 = _mm256_setzero_ps(), a1 = _mm256_setzero_ps();
    __m256 a2 = _mm256_setzero_ps(), a3 = _mm256_setzero_ps();
    for (size_t i = 0; i < n; i += 32) {
        a0 = _mm256_add_ps(a0, _mm256_load_ps(p + i));
        a1 = _mm256_add_ps(a1, _mm256_load_ps(p + i + 8));
        a2 = _mm256_add_ps(a2, _mm256_load_ps(p + i + 16));
        a3 = _mm256_add_ps(a3, _mm256_load_ps(p + i + 24));
    }
    a0 = _mm256_add_ps(_mm256_add_ps(a0, a1), _mm256_add_ps(a2, a3));
    float out[8];
    _mm256_storeu_ps(out, a0);
    return out[0] + out[1] + out[2] + out[3] + out[4] + out[5] + out[6] + out[7];
}

__attribute__((noinline))
static void stream_write_avx2(float *p, size_t n, float val) {
    __m256 v = _mm256_set1_ps(val);
    for (size_t i = 0; i < n; i += 32) {
        _mm256_store_ps(p + i, v);
        _mm256_store_ps(p + i + 8, v);
        _mm256_store_ps(p + i + 16, v);
        _mm256_store_ps(p + i + 24, v);
    }
}

__attribute__((noinline))
static void stream_write_nt_avx2(float *p, size_t n, float val) {
    __m256 v = _mm256_set1_ps(val);
    for (size_t i = 0; i < n; i += 32) {
        _mm256_stream_ps(p + i, v);
        _mm256_stream_ps(p + i + 8, v);
        _mm256_stream_ps(p + i + 16, v);
        _mm256_stream_ps(p + i + 24, v);
    }
    _mm_sfence();
}

typedef struct {
    int core;
    int mode; /* 0=avx2_rd, 1=avx2_wr, 2=avx2_ntwr */
    float *buf;
    size_t n;
    int iters;
    pthread_barrier_t *bar;
    double elapsed;
} mt_stream_arg_t;

static void *mt_stream_worker(void *arg) {
    mt_stream_arg_t *a = (mt_stream_arg_t *)arg;
    pin_core(a->core);
    float acc = 0.0f;
    /* warm */
    if (a->mode == 0) acc += stream_read_avx2(a->buf, a->n);
    else if (a->mode == 1) stream_write_avx2(a->buf, a->n, 1.0f);
    else stream_write_nt_avx2(a->buf, a->n, 1.0f);
    pthread_barrier_wait(a->bar);
    double t0 = now_sec();
    for (int it = 0; it < a->iters; it++) {
        __asm__ volatile("" : "+r"(a->buf) : : "memory");
        if (a->mode == 0) acc += stream_read_avx2(a->buf, a->n);
        else if (a->mode == 1) stream_write_avx2(a->buf, a->n, (float)it);
        else stream_write_nt_avx2(a->buf, a->n, (float)it);
    }
    pthread_barrier_wait(a->bar);
    a->elapsed = now_sec() - t0;
    g_sink_f += acc;
    return NULL;
}

static double bench_stream_1t(int kind, float *buf, size_t bytes) {
    size_t n = bytes / sizeof(float);
    int iters = (int)((64ULL * 1024ULL * 1024ULL) / bytes);
    if (iters < 2) iters = 2;
    if (iters > 2048) iters = 2048;
    float acc = 0.0f;
    if (kind == 0) acc += stream_read_avx2(buf, n);
    else if (kind == 1) acc += stream_read_sse42(buf, n);
    else if (kind == 2) acc += stream_read_scalar(buf, n);
    else if (kind == 3) stream_write_avx2(buf, n, 1.0f);
    else stream_write_nt_avx2(buf, n, 1.0f);

    double samples[5];
    for (int s = 0; s < 5; s++) {
        double t0 = now_sec();
        for (int it = 0; it < iters; it++) {
            __asm__ volatile("" : "+r"(buf) : : "memory");
            if (kind == 0) acc += stream_read_avx2(buf, n);
            else if (kind == 1) acc += stream_read_sse42(buf, n);
            else if (kind == 2) acc += stream_read_scalar(buf, n);
            else if (kind == 3) stream_write_avx2(buf, n, (float)it);
            else stream_write_nt_avx2(buf, n, (float)it);
        }
        double dt = now_sec() - t0;
        samples[s] = ((double)bytes * (double)iters) / (dt * 1e9);
    }
    g_sink_f += acc;
    return median_d(samples, 5);
}

static double bench_stream_2t(int mode, float *b0, float *b1, size_t bytes_per_thr) {
    size_t n = bytes_per_thr / sizeof(float);
    int iters = (int)((64ULL * 1024ULL * 1024ULL) / bytes_per_thr);
    if (iters < 2) iters = 2;
    if (iters > 1024) iters = 1024;
    double samples[5];
    pthread_barrier_t bar;
    pthread_barrier_init(&bar, NULL, 2);
    for (int s = 0; s < 5; s++) {
        mt_stream_arg_t a0 = {0, mode, b0, n, iters, &bar, 0.0};
        mt_stream_arg_t a1 = {1, mode, b1, n, iters, &bar, 0.0};
        pthread_t th;
        if (pthread_create(&th, NULL, mt_stream_worker, &a1)) exit(1);
        mt_stream_worker(&a0);
        pthread_join(th, NULL);
        double dt = (a0.elapsed > a1.elapsed) ? a0.elapsed : a1.elapsed;
        samples[s] = (2.0 * (double)bytes_per_thr * (double)iters) / (dt * 1e9);
    }
    pthread_barrier_destroy(&bar);
    return median_d(samples, 5);
}

/* Sattolo single-cycle pointer chase over 64-byte cache lines */
static double bench_pointer_chase(size_t bytes, int use_thp, int chains) {
    size_t nlines = bytes / 64u;
    if (nlines < (size_t)chains * 4u) return 0.0;
    uint64_t *mem = (uint64_t *)alloc_aligned_mmap(bytes, use_thp);
    /* build permutation via Sattolo over indices 0..nlines-1 */
    uint32_t *perm = (uint32_t *)malloc(nlines * sizeof(uint32_t));
    for (size_t i = 0; i < nlines; i++) perm[i] = (uint32_t)i;
    uint64_t rng = 0xCAFEBABE12345678ULL ^ (uint64_t)bytes;
    for (size_t i = nlines - 1; i > 0; i--) {
        size_t j = (size_t)(splitmix64(&rng) % i);
        uint32_t tmp = perm[i]; perm[i] = perm[j]; perm[j] = tmp;
    }
    for (size_t i = 0; i < nlines; i++) {
        size_t cur = perm[i];
        size_t nxt = perm[(i + 1) % nlines];
        mem[cur * 8u] = nxt * 8u;
    }
    free(perm);

    uint64_t idx[32];
    for (int c = 0; c < chains; c++) {
        idx[c] = ((size_t)c * (nlines / (size_t)chains)) * 8u;
    }
    size_t steps = (bytes <= 256u * 1024u) ? 400000u :
                   (bytes <= 8u * 1024u * 1024u) ? 200000u : 80000u;
    steps = (steps / (size_t)chains) * (size_t)chains;
    if (steps < 16000u) steps = 16000u;

    /* warm without restarting chains (preserves full-buffer coverage!) */
    for (size_t i = 0; i < 4096u; i++) {
        for (int c = 0; c < chains; c++) idx[c] = mem[idx[c]];
    }

    double samples[5];
    size_t iters = steps / (size_t)chains;
    for (int s = 0; s < 5; s++) {
        double t0 = now_sec();
        if (chains == 1) {
            uint64_t p0 = idx[0];
            for (size_t i = 0; i < iters; i += 4) {
                p0 = mem[p0]; p0 = mem[p0]; p0 = mem[p0]; p0 = mem[p0];
            }
            idx[0] = p0;
        } else {
            for (size_t i = 0; i < iters; i++) {
                for (int c = 0; c < chains; c++) idx[c] = mem[idx[c]];
            }
        }
        double dt = now_sec() - t0;
        samples[s] = (dt * 1e9) / (double)(iters * (size_t)chains);
    }
    uint64_t sum = 0;
    for (int c = 0; c < chains; c++) sum += idx[c];
    g_sink_u64 ^= sum;
    free(mem);
    return median_d(samples, 5);
}

/* Compute peak probes: AVX2+FMA FP32, F16C+FMA, POPCNT64 */
typedef struct {
    int core;
    int mode; /* 0=fma32, 1=f16c_fma, 2=popcnt */
    size_t iters;
    pthread_barrier_t *bar;
    double elapsed;
    double ops_done;
} peak_arg_t;

static void *peak_worker(void *arg) {
    peak_arg_t *a = (peak_arg_t *)arg;
    pin_core(a->core);
    pthread_barrier_wait(a->bar);
    double t0 = now_sec();
    if (a->mode == 0) {
        __m256 c0 = _mm256_set1_ps(1.0001f), c1 = _mm256_set1_ps(0.9999f);
        __m256 v0=_mm256_set1_ps(0.1f), v1=_mm256_set1_ps(0.2f), v2=_mm256_set1_ps(0.3f), v3=_mm256_set1_ps(0.4f);
        __m256 v4=_mm256_set1_ps(0.5f), v5=_mm256_set1_ps(0.6f), v6=_mm256_set1_ps(0.7f), v7=_mm256_set1_ps(0.8f);
        __m256 v8=_mm256_set1_ps(0.9f), v9=_mm256_set1_ps(1.0f), v10=_mm256_set1_ps(1.1f), v11=_mm256_set1_ps(1.2f);
        for (size_t i = 0; i < a->iters; i++) {
            v0  = _mm256_fmadd_ps(v0,  c0, c1); v1  = _mm256_fmadd_ps(v1,  c0, c1);
            v2  = _mm256_fmadd_ps(v2,  c0, c1); v3  = _mm256_fmadd_ps(v3,  c0, c1);
            v4  = _mm256_fmadd_ps(v4,  c0, c1); v5  = _mm256_fmadd_ps(v5,  c0, c1);
            v6  = _mm256_fmadd_ps(v6,  c0, c1); v7  = _mm256_fmadd_ps(v7,  c0, c1);
            v8  = _mm256_fmadd_ps(v8,  c0, c1); v9  = _mm256_fmadd_ps(v9,  c0, c1);
            v10 = _mm256_fmadd_ps(v10, c0, c1); v11 = _mm256_fmadd_ps(v11, c0, c1);
        }
        __m256 s = _mm256_add_ps(_mm256_add_ps(_mm256_add_ps(v0, v1), _mm256_add_ps(v2, v3)),
                                 _mm256_add_ps(_mm256_add_ps(v4, v5), _mm256_add_ps(v6, v7)));
        s = _mm256_add_ps(s, _mm256_add_ps(_mm256_add_ps(v8, v9), _mm256_add_ps(v10, v11)));
        float tmp[8]; _mm256_storeu_ps(tmp, s);
        g_sink_f += tmp[0];
        a->ops_done = (double)a->iters * 12.0 * 16.0; /* 12 FMAs * 8 lanes * 2 FLOPs */
    } else if (a->mode == 2) {
        /* 64-bit POPCNT screening over 64K-token L3-resident codes (512 KiB) */
        size_t n = 65536u;
        uint64_t *codes = (uint64_t *)alloc_aligned_mmap(n * sizeof(uint64_t), 0);
        uint64_t rng = 0x123456789ULL + (uint64_t)a->core;
        for (size_t i = 0; i < n; i++) codes[i] = splitmix64(&rng);
        uint64_t q = 0xA5A55A5AF0F00F0FULL;
        uint64_t tot = 0;
        t0 = now_sec();
        for (size_t r = 0; r < a->iters; r++) {
            uint64_t c0 = 0, c1 = 0, c2 = 0, c3 = 0;
            for (size_t i = 0; i < n; i += 4) {
                c0 += (uint64_t)__builtin_popcountll(codes[i + 0] ^ q);
                c1 += (uint64_t)__builtin_popcountll(codes[i + 1] ^ q);
                c2 += (uint64_t)__builtin_popcountll(codes[i + 2] ^ q);
                c3 += (uint64_t)__builtin_popcountll(codes[i + 3] ^ q);
            }
            tot += c0 + c1 + c2 + c3;
            q ^= tot;
        }
        a->elapsed = now_sec() - t0;
        a->ops_done = (double)a->iters * (double)n;
        g_sink_u64 ^= tot;
        free(codes);
        pthread_barrier_wait(a->bar);
        return NULL;
    }
    pthread_barrier_wait(a->bar);
    a->elapsed = now_sec() - t0;
    return NULL;
}

static double bench_peak(int mode, int nthr, size_t iters) {
    pthread_barrier_t bar;
    pthread_barrier_init(&bar, NULL, (unsigned)nthr);
    double samples[5];
    for (int s = 0; s < 5; s++) {
        peak_arg_t a[2];
        for (int t = 0; t < nthr; t++) {
            a[t].core = t; a[t].mode = mode; a[t].iters = iters;
            a[t].bar = &bar; a[t].elapsed = 0.0; a[t].ops_done = 0.0;
        }
        pthread_t th;
        if (nthr == 2) if (pthread_create(&th, NULL, peak_worker, &a[1])) exit(1);
        peak_worker(&a[0]);
        if (nthr == 2) pthread_join(th, NULL);
        double dt = (nthr == 2 && a[1].elapsed > a[0].elapsed) ? a[1].elapsed : a[0].elapsed;
        double ops = a[0].ops_done + (nthr == 2 ? a[1].ops_done : 0.0);
        samples[s] = ops / (dt * 1e9);
    }
    pthread_barrier_destroy(&bar);
    return median_d(samples, 5);
}

/* ============================================================================
 * PART 0B: K5 Hardware x Math Single-Sequence KV Decode Kernels
 *   600M-class layer geometry:
 *     H=24 query heads, H_kv=6 KV groups (GQA 4:1), d_h=64
 *     MLA: d_c=256 (shared latent), d_r=32 (shared RoPE) -> 288 dims/tok
 * ============================================================================ */

enum {
    K5_H = 24,
    K5_HKV = 6,
    K5_G = 4,      /* H / H_kv */
    K5_DH = 64,
    K5_DC = 256,
    K5_DR = 32,
    K5_DMLA = 288, /* K5_DC + K5_DR */
    K5_TMAX = 65536
};

/* Fast scalar + AVX2 expf approximation? No - use exact standard expf on
 * scalar softmax weights (only H*T_tile expf calls, or 1 per token per head)
 * so numerical fidelity vs FP64 reference is rock-solid! */

static inline float hsum256_ps(__m256 v) {
    __m128 lo = _mm256_castps256_ps128(v);
    __m128 hi = _mm256_extractf128_ps(v, 1);
    __m128 s = _mm_add_ps(lo, hi);
    __m128 sh = _mm_movehdup_ps(s);
    s = _mm_add_ps(s, sh);
    sh = _mm_movehl_ps(sh, s);
    s = _mm_add_ss(s, sh);
    return _mm_cvtss_f32(s);
}

/* Fast Walsh-Hadamard Transform (orthogonal, normalized by 1/sqrt(n)) for power-of-2 n */
static void fwht_inplace(float *x, int n) {
    for (int len = 1; len < n; len <<= 1) {
        for (int i = 0; i < n; i += (len << 1)) {
            for (int j = 0; j < len; j++) {
                float u = x[i + j];
                float v = x[i + j + len];
                x[i + j] = u + v;
                x[i + j + len] = u - v;
            }
        }
    }
    float inv = 1.0f / sqrtf((float)n);
    for (int i = 0; i < n; i++) x[i] *= inv;
}

/* Exact FP64 GQA reference (single sequence decode, B=1, output [H, DH]) */
static void ref_gqa_fp64(const float *q, const float *k_hm, const float *v_hm,
                         int T, double *out_fp64) {
    double inv_s = 1.0 / sqrt((double)K5_DH);
    double *scores = (double *)malloc((size_t)T * sizeof(double));
    for (int h = 0; h < K5_H; h++) {
        int g = h / K5_G;
        const float *qh = q + (size_t)h * K5_DH;
        const float *kg = k_hm + (size_t)g * (size_t)K5_TMAX * K5_DH;
        const float *vg = v_hm + (size_t)g * (size_t)K5_TMAX * K5_DH;
        double mx = -1e300;
        for (int t = 0; t < T; t++) {
            double dot = 0.0;
            const float *kt = kg + (size_t)t * K5_DH;
            for (int d = 0; d < K5_DH; d++) dot += (double)qh[d] * (double)kt[d];
            dot *= inv_s;
            scores[t] = dot;
            if (dot > mx) mx = dot;
        }
        double sum = 0.0;
        for (int t = 0; t < T; t++) {
            scores[t] = exp(scores[t] - mx);
            sum += scores[t];
        }
        double inv = 1.0 / sum;
        double *oh = out_fp64 + (size_t)h * K5_DH;
        for (int d = 0; d < K5_DH; d++) oh[d] = 0.0;
        for (int t = 0; t < T; t++) {
            double w = scores[t] * inv;
            const float *vt = vg + (size_t)t * K5_DH;
            for (int d = 0; d < K5_DH; d++) oh[d] += w * (double)vt[d];
        }
    }
    free(scores);
}

/* Exact FP64 MLA materialized reference: K_h = C * W_uk[h]^T, V_h = C * W_uv[h]^T */
static void ref_mla_fp64(const float *q_nope, const float *q_rope,
                         const float *c_kv, const float *k_rope,
                         const float *w_uk, const float *w_uv,
                         int T, double *out_fp64) {
    /* w_uk[H][DH][DC], w_uv[H][DH][DC] */
    double inv_s = 1.0 / sqrt((double)(K5_DH + K5_DR));
    double *scores = (double *)malloc((size_t)T * sizeof(double));
    for (int h = 0; h < K5_H; h++) {
        const float *qnh = q_nope + (size_t)h * K5_DH;
        const float *qrh = q_rope + (size_t)h * K5_DR;
        const float *wukh = w_uk + (size_t)h * K5_DH * K5_DC;
        const float *wuvh = w_uv + (size_t)h * K5_DH * K5_DC;
        double mx = -1e300;
        for (int t = 0; t < T; t++) {
            const float *ct = c_kv + (size_t)t * K5_DC;
            const float *krt = k_rope + (size_t)t * K5_DR;
            double dot = 0.0;
            for (int d = 0; d < K5_DH; d++) {
                double kd = 0.0;
                const float *wr = wukh + (size_t)d * K5_DC;
                for (int c = 0; c < K5_DC; c++) kd += (double)ct[c] * (double)wr[c];
                dot += (double)qnh[d] * kd;
            }
            for (int r = 0; r < K5_DR; r++) dot += (double)qrh[r] * (double)krt[r];
            dot *= inv_s;
            scores[t] = dot;
            if (dot > mx) mx = dot;
        }
        double sum = 0.0;
        for (int t = 0; t < T; t++) {
            scores[t] = exp(scores[t] - mx);
            sum += scores[t];
        }
        double inv = 1.0 / sum;
        double *oh = out_fp64 + (size_t)h * K5_DH;
        for (int d = 0; d < K5_DH; d++) oh[d] = 0.0;
        for (int t = 0; t < T; t++) {
            double w = scores[t] * inv;
            const float *ct = c_kv + (size_t)t * K5_DC;
            for (int d = 0; d < K5_DH; d++) {
                double vd = 0.0;
                const float *wr = wuvh + (size_t)d * K5_DC;
                for (int c = 0; c < K5_DC; c++) vd += (double)ct[c] * (double)wr[c];
                oh[d] += w * vd;
            }
        }
    }
    free(scores);
}

static void eval_error(const float *got, const double *ref, int n,
                       double *rel_l2_out, double *cos_out) {
    double err2 = 0.0, ref2 = 0.0, got2 = 0.0, dot = 0.0;
    for (int i = 0; i < n; i++) {
        double g = (double)got[i], r = ref[i];
        double d = g - r;
        err2 += d * d;
        ref2 += r * r;
        got2 += g * g;
        dot += g * r;
    }
    *rel_l2_out = sqrt(err2 / (ref2 + 1e-30));
    *cos_out = dot / (sqrt(ref2 * got2) + 1e-30);
}

/* ---- Kernel 1: GQA Token-Major Scalar FP32 (materialized scores) ---- */
__attribute__((noinline, optimize("no-tree-vectorize")))
static void kern_gqa_tm_scalar(const float *q, const float *k_tm, const float *v_tm,
                               int T, int h0, int h1, float *scores_buf, float *out) {
    float inv_s = 1.0f / sqrtf((float)K5_DH);
    size_t row_stride = (size_t)K5_HKV * K5_DH;
    for (int h = h0; h < h1; h++) {
        int g = h / K5_G;
        const float *qh = q + (size_t)h * K5_DH;
        float mx = -1e30f;
        for (int t = 0; t < T; t++) {
            const float *kt = k_tm + (size_t)t * row_stride + (size_t)g * K5_DH;
            float dot = 0.0f;
            for (int d = 0; d < K5_DH; d++) dot += qh[d] * kt[d];
            dot *= inv_s;
            scores_buf[t] = dot;
            if (dot > mx) mx = dot;
        }
        float sum = 0.0f;
        for (int t = 0; t < T; t++) {
            float e = expf(scores_buf[t] - mx);
            scores_buf[t] = e;
            sum += e;
        }
        float inv = 1.0f / sum;
        float *oh = out + (size_t)h * K5_DH;
        for (int d = 0; d < K5_DH; d++) oh[d] = 0.0f;
        for (int t = 0; t < T; t++) {
            float w = scores_buf[t] * inv;
            const float *vt = v_tm + (size_t)t * row_stride + (size_t)g * K5_DH;
            for (int d = 0; d < K5_DH; d++) oh[d] += w * vt[d];
        }
    }
}

/* ---- Kernel 2: GQA Token-Major AVX2 FP32 ---- */
static void kern_gqa_tm_avx2(const float *q, const float *k_tm, const float *v_tm,
                             int T, int h0, int h1, float *out) {
    float inv_s = 1.0f / sqrtf((float)K5_DH);
    size_t row_stride = (size_t)K5_HKV * K5_DH;
    for (int h = h0; h < h1; h++) {
        int g = h / K5_G;
        const float *qh = q + (size_t)h * K5_DH;
        __m256 q0 = _mm256_loadu_ps(qh + 0),  q1 = _mm256_loadu_ps(qh + 8);
        __m256 q2 = _mm256_loadu_ps(qh + 16), q3 = _mm256_loadu_ps(qh + 24);
        __m256 q4 = _mm256_loadu_ps(qh + 32), q5 = _mm256_loadu_ps(qh + 40);
        __m256 q6 = _mm256_loadu_ps(qh + 48), q7 = _mm256_loadu_ps(qh + 56);
        __m256 o0=_mm256_setzero_ps(), o1=_mm256_setzero_ps(), o2=_mm256_setzero_ps(), o3=_mm256_setzero_ps();
        __m256 o4=_mm256_setzero_ps(), o5=_mm256_setzero_ps(), o6=_mm256_setzero_ps(), o7=_mm256_setzero_ps();
        float m = -1e30f, l = 0.0f;
        for (int t = 0; t < T; t++) {
            const float *kt = k_tm + (size_t)t * row_stride + (size_t)g * K5_DH;
            const float *vt = v_tm + (size_t)t * row_stride + (size_t)g * K5_DH;
            __m256 s0 = _mm256_mul_ps(q0, _mm256_loadu_ps(kt + 0));
            __m256 s1 = _mm256_mul_ps(q1, _mm256_loadu_ps(kt + 8));
            s0 = _mm256_fmadd_ps(q2, _mm256_loadu_ps(kt + 16), s0);
            s1 = _mm256_fmadd_ps(q3, _mm256_loadu_ps(kt + 24), s1);
            s0 = _mm256_fmadd_ps(q4, _mm256_loadu_ps(kt + 32), s0);
            s1 = _mm256_fmadd_ps(q5, _mm256_loadu_ps(kt + 40), s1);
            s0 = _mm256_fmadd_ps(q6, _mm256_loadu_ps(kt + 48), s0);
            s1 = _mm256_fmadd_ps(q7, _mm256_loadu_ps(kt + 56), s1);
            float sc = hsum256_ps(_mm256_add_ps(s0, s1)) * inv_s;
            float m_new = (sc > m) ? sc : m;
            float alpha = expf(m - m_new);
            float p = expf(sc - m_new);
            l = l * alpha + p;
            m = m_new;
            __m256 va = _mm256_set1_ps(alpha);
            __m256 vp = _mm256_set1_ps(p);
            o0 = _mm256_fmadd_ps(vp, _mm256_loadu_ps(vt + 0),  _mm256_mul_ps(o0, va));
            o1 = _mm256_fmadd_ps(vp, _mm256_loadu_ps(vt + 8),  _mm256_mul_ps(o1, va));
            o2 = _mm256_fmadd_ps(vp, _mm256_loadu_ps(vt + 16), _mm256_mul_ps(o2, va));
            o3 = _mm256_fmadd_ps(vp, _mm256_loadu_ps(vt + 24), _mm256_mul_ps(o3, va));
            o4 = _mm256_fmadd_ps(vp, _mm256_loadu_ps(vt + 32), _mm256_mul_ps(o4, va));
            o5 = _mm256_fmadd_ps(vp, _mm256_loadu_ps(vt + 40), _mm256_mul_ps(o5, va));
            o6 = _mm256_fmadd_ps(vp, _mm256_loadu_ps(vt + 48), _mm256_mul_ps(o6, va));
            o7 = _mm256_fmadd_ps(vp, _mm256_loadu_ps(vt + 56), _mm256_mul_ps(o7, va));
        }
        __m256 invl = _mm256_set1_ps(1.0f / l);
        float *oh = out + (size_t)h * K5_DH;
        _mm256_storeu_ps(oh + 0,  _mm256_mul_ps(o0, invl));
        _mm256_storeu_ps(oh + 8,  _mm256_mul_ps(o1, invl));
        _mm256_storeu_ps(oh + 16, _mm256_mul_ps(o2, invl));
        _mm256_storeu_ps(oh + 24, _mm256_mul_ps(o3, invl));
        _mm256_storeu_ps(oh + 32, _mm256_mul_ps(o4, invl));
        _mm256_storeu_ps(oh + 40, _mm256_mul_ps(o5, invl));
        _mm256_storeu_ps(oh + 48, _mm256_mul_ps(o6, invl));
        _mm256_storeu_ps(oh + 56, _mm256_mul_ps(o7, invl));
    }
}

/* ---- Kernel 3: GQA Head-Major Group-Shared 4-Query-at-Once Online AVX2 FP32 ----
 * Processes all G=4 query heads of KV group g simultaneously so K_g and V_g
 * are read ONCE from L3/DRAM (4x KV reuse + 16-token block online softmax!). */
static void kern_gqa_hm_online_fp32(const float *q, const float *k_hm, const float *v_hm,
                                    int T, int g0, int g1, float *out) {
    float inv_s = 1.0f / sqrtf((float)K5_DH);
    enum { TB = 16 };
    for (int g = g0; g < g1; g++) {
        const float *kg = k_hm + (size_t)g * (size_t)K5_TMAX * K5_DH;
        const float *vg = v_hm + (size_t)g * (size_t)K5_TMAX * K5_DH;
        float m[K5_G], l[K5_G];
        float acc[K5_G][K5_DH] __attribute__((aligned(32)));
        float sc[K5_G][TB];
        for (int gi = 0; gi < K5_G; gi++) {
            m[gi] = -1e30f; l[gi] = 0.0f;
            memset(acc[gi], 0, sizeof(acc[gi]));
        }
        const float *qg = q + (size_t)(g * K5_G) * K5_DH;
        for (int tb = 0; tb < T; tb += TB) {
            int tend = (tb + TB < T) ? (tb + TB) : T;
            int n = tend - tb;
            if (tb + 2 * TB < T) {
                _mm_prefetch((const char *)(kg + (size_t)(tb + 2 * TB) * K5_DH), _MM_HINT_T0);
                _mm_prefetch((const char *)(vg + (size_t)(tb + 2 * TB) * K5_DH), _MM_HINT_T0);
            }
            for (int ti = 0; ti < n; ti++) {
                const float *kt = kg + (size_t)(tb + ti) * K5_DH;
                __m256 k0 = _mm256_load_ps(kt + 0),  k1 = _mm256_load_ps(kt + 8);
                __m256 k2 = _mm256_load_ps(kt + 16), k3 = _mm256_load_ps(kt + 24);
                __m256 k4 = _mm256_load_ps(kt + 32), k5 = _mm256_load_ps(kt + 40);
                __m256 k6 = _mm256_load_ps(kt + 48), k7 = _mm256_load_ps(kt + 56);
                for (int gi = 0; gi < K5_G; gi++) {
                    const float *qh = qg + (size_t)gi * K5_DH;
                    __m256 s0 = _mm256_mul_ps(k0, _mm256_load_ps(qh + 0));
                    __m256 s1 = _mm256_mul_ps(k1, _mm256_load_ps(qh + 8));
                    s0 = _mm256_fmadd_ps(k2, _mm256_load_ps(qh + 16), s0);
                    s1 = _mm256_fmadd_ps(k3, _mm256_load_ps(qh + 24), s1);
                    s0 = _mm256_fmadd_ps(k4, _mm256_load_ps(qh + 32), s0);
                    s1 = _mm256_fmadd_ps(k5, _mm256_load_ps(qh + 40), s1);
                    s0 = _mm256_fmadd_ps(k6, _mm256_load_ps(qh + 48), s0);
                    s1 = _mm256_fmadd_ps(k7, _mm256_load_ps(qh + 56), s1);
                    sc[gi][ti] = hsum256_ps(_mm256_add_ps(s0, s1)) * inv_s;
                }
            }
            for (int gi = 0; gi < K5_G; gi++) {
                float mb = m[gi];
                for (int ti = 0; ti < n; ti++) if (sc[gi][ti] > mb) mb = sc[gi][ti];
                float alpha = expf(m[gi] - mb);
                float lb = l[gi] * alpha;
                for (int ti = 0; ti < n; ti++) {
                    sc[gi][ti] = expf(sc[gi][ti] - mb);
                    lb += sc[gi][ti];
                }
                m[gi] = mb; l[gi] = lb;
                __m256 va = _mm256_set1_ps(alpha);
                for (int d = 0; d < K5_DH; d += 8) {
                    _mm256_store_ps(acc[gi] + d, _mm256_mul_ps(_mm256_load_ps(acc[gi] + d), va));
                }
            }
            for (int ti = 0; ti < n; ti++) {
                const float *vt = vg + (size_t)(tb + ti) * K5_DH;
                __m256 v0 = _mm256_load_ps(vt + 0),  v1 = _mm256_load_ps(vt + 8);
                __m256 v2 = _mm256_load_ps(vt + 16), v3 = _mm256_load_ps(vt + 24);
                __m256 v4 = _mm256_load_ps(vt + 32), v5 = _mm256_load_ps(vt + 40);
                __m256 v6 = _mm256_load_ps(vt + 48), v7 = _mm256_load_ps(vt + 56);
                for (int gi = 0; gi < K5_G; gi++) {
                    __m256 vp = _mm256_set1_ps(sc[gi][ti]);
                    float *ag = acc[gi];
                    _mm256_store_ps(ag + 0,  _mm256_fmadd_ps(vp, v0, _mm256_load_ps(ag + 0)));
                    _mm256_store_ps(ag + 8,  _mm256_fmadd_ps(vp, v1, _mm256_load_ps(ag + 8)));
                    _mm256_store_ps(ag + 16, _mm256_fmadd_ps(vp, v2, _mm256_load_ps(ag + 16)));
                    _mm256_store_ps(ag + 24, _mm256_fmadd_ps(vp, v3, _mm256_load_ps(ag + 24)));
                    _mm256_store_ps(ag + 32, _mm256_fmadd_ps(vp, v4, _mm256_load_ps(ag + 32)));
                    _mm256_store_ps(ag + 40, _mm256_fmadd_ps(vp, v5, _mm256_load_ps(ag + 40)));
                    _mm256_store_ps(ag + 48, _mm256_fmadd_ps(vp, v6, _mm256_load_ps(ag + 48)));
                    _mm256_store_ps(ag + 56, _mm256_fmadd_ps(vp, v7, _mm256_load_ps(ag + 56)));
                }
            }
        }
        for (int gi = 0; gi < K5_G; gi++) {
            float inv = 1.0f / l[gi];
            float *oh = out + (size_t)(g * K5_G + gi) * K5_DH;
            for (int d = 0; d < K5_DH; d++) oh[d] = acc[gi][d] * inv;
        }
    }
}

/* ---- Kernel 4: GQA Head-Major Group-Shared F16C FP16 (in-register vcvtph2ps) ---- */
static void kern_gqa_hm_f16c(const float *q, const uint16_t *k_f16, const uint16_t *v_f16,
                             int T, int g0, int g1, float *out) {
    float inv_s = 1.0f / sqrtf((float)K5_DH);
    enum { TB = 16 };
    for (int g = g0; g < g1; g++) {
        const uint16_t *kg = k_f16 + (size_t)g * (size_t)K5_TMAX * K5_DH;
        const uint16_t *vg = v_f16 + (size_t)g * (size_t)K5_TMAX * K5_DH;
        float m[K5_G], l[K5_G];
        float acc[K5_G][K5_DH] __attribute__((aligned(32)));
        float sc[K5_G][TB];
        for (int gi = 0; gi < K5_G; gi++) {
            m[gi] = -1e30f; l[gi] = 0.0f;
            memset(acc[gi], 0, sizeof(acc[gi]));
        }
        const float *qg = q + (size_t)(g * K5_G) * K5_DH;
        for (int tb = 0; tb < T; tb += TB) {
            int tend = (tb + TB < T) ? (tb + TB) : T;
            int n = tend - tb;
            for (int ti = 0; ti < n; ti++) {
                const uint16_t *kt = kg + (size_t)(tb + ti) * K5_DH;
                __m256 k0 = _mm256_cvtph_ps(_mm_load_si128((const __m128i *)(kt + 0)));
                __m256 k1 = _mm256_cvtph_ps(_mm_load_si128((const __m128i *)(kt + 8)));
                __m256 k2 = _mm256_cvtph_ps(_mm_load_si128((const __m128i *)(kt + 16)));
                __m256 k3 = _mm256_cvtph_ps(_mm_load_si128((const __m128i *)(kt + 24)));
                __m256 k4 = _mm256_cvtph_ps(_mm_load_si128((const __m128i *)(kt + 32)));
                __m256 k5 = _mm256_cvtph_ps(_mm_load_si128((const __m128i *)(kt + 40)));
                __m256 k6 = _mm256_cvtph_ps(_mm_load_si128((const __m128i *)(kt + 48)));
                __m256 k7 = _mm256_cvtph_ps(_mm_load_si128((const __m128i *)(kt + 56)));
                for (int gi = 0; gi < K5_G; gi++) {
                    const float *qh = qg + (size_t)gi * K5_DH;
                    __m256 s0 = _mm256_mul_ps(k0, _mm256_load_ps(qh + 0));
                    __m256 s1 = _mm256_mul_ps(k1, _mm256_load_ps(qh + 8));
                    s0 = _mm256_fmadd_ps(k2, _mm256_load_ps(qh + 16), s0);
                    s1 = _mm256_fmadd_ps(k3, _mm256_load_ps(qh + 24), s1);
                    s0 = _mm256_fmadd_ps(k4, _mm256_load_ps(qh + 32), s0);
                    s1 = _mm256_fmadd_ps(k5, _mm256_load_ps(qh + 40), s1);
                    s0 = _mm256_fmadd_ps(k6, _mm256_load_ps(qh + 48), s0);
                    s1 = _mm256_fmadd_ps(k7, _mm256_load_ps(qh + 56), s1);
                    sc[gi][ti] = hsum256_ps(_mm256_add_ps(s0, s1)) * inv_s;
                }
            }
            for (int gi = 0; gi < K5_G; gi++) {
                float mb = m[gi];
                for (int ti = 0; ti < n; ti++) if (sc[gi][ti] > mb) mb = sc[gi][ti];
                float alpha = expf(m[gi] - mb);
                float lb = l[gi] * alpha;
                for (int ti = 0; ti < n; ti++) {
                    sc[gi][ti] = expf(sc[gi][ti] - mb);
                    lb += sc[gi][ti];
                }
                m[gi] = mb; l[gi] = lb;
                __m256 va = _mm256_set1_ps(alpha);
                for (int d = 0; d < K5_DH; d += 8) {
                    _mm256_store_ps(acc[gi] + d, _mm256_mul_ps(_mm256_load_ps(acc[gi] + d), va));
                }
            }
            for (int ti = 0; ti < n; ti++) {
                const uint16_t *vt = vg + (size_t)(tb + ti) * K5_DH;
                __m256 v0 = _mm256_cvtph_ps(_mm_load_si128((const __m128i *)(vt + 0)));
                __m256 v1 = _mm256_cvtph_ps(_mm_load_si128((const __m128i *)(vt + 8)));
                __m256 v2 = _mm256_cvtph_ps(_mm_load_si128((const __m128i *)(vt + 16)));
                __m256 v3 = _mm256_cvtph_ps(_mm_load_si128((const __m128i *)(vt + 24)));
                __m256 v4 = _mm256_cvtph_ps(_mm_load_si128((const __m128i *)(vt + 32)));
                __m256 v5 = _mm256_cvtph_ps(_mm_load_si128((const __m128i *)(vt + 40)));
                __m256 v6 = _mm256_cvtph_ps(_mm_load_si128((const __m128i *)(vt + 48)));
                __m256 v7 = _mm256_cvtph_ps(_mm_load_si128((const __m128i *)(vt + 56)));
                for (int gi = 0; gi < K5_G; gi++) {
                    __m256 vp = _mm256_set1_ps(sc[gi][ti]);
                    float *ag = acc[gi];
                    _mm256_store_ps(ag + 0,  _mm256_fmadd_ps(vp, v0, _mm256_load_ps(ag + 0)));
                    _mm256_store_ps(ag + 8,  _mm256_fmadd_ps(vp, v1, _mm256_load_ps(ag + 8)));
                    _mm256_store_ps(ag + 16, _mm256_fmadd_ps(vp, v2, _mm256_load_ps(ag + 16)));
                    _mm256_store_ps(ag + 24, _mm256_fmadd_ps(vp, v3, _mm256_load_ps(ag + 24)));
                    _mm256_store_ps(ag + 32, _mm256_fmadd_ps(vp, v4, _mm256_load_ps(ag + 32)));
                    _mm256_store_ps(ag + 40, _mm256_fmadd_ps(vp, v5, _mm256_load_ps(ag + 40)));
                    _mm256_store_ps(ag + 48, _mm256_fmadd_ps(vp, v6, _mm256_load_ps(ag + 48)));
                    _mm256_store_ps(ag + 56, _mm256_fmadd_ps(vp, v7, _mm256_load_ps(ag + 56)));
                }
            }
        }
        for (int gi = 0; gi < K5_G; gi++) {
            float inv = 1.0f / l[gi];
            float *oh = out + (size_t)(g * K5_G + gi) * K5_DH;
            for (int d = 0; d < K5_DH; d++) oh[d] = acc[gi][d] * inv;
        }
    }
}

/* ---- Kernel 5: GQA Head-Major Per-Channel Q8 Affine-Fold (RAPID Eq.6 algebra) ----
 * k_hat[g][t][d] = kz[g][d] + ks[g][d] * int8(k_q8[g][t][d])
 * v_hat[g][t][d] = vz[g][d] + vs[g][d] * int8(v_q8[g][t][d])
 * Folds ks into q_tilde = q * ks ONCE, bias = dot(q, kz) ONCE (cancels in softmax!),
 * unpacks int8 via vpmovsxbd+vcvtdq2ps in registers, applies vz + vs*acc ONCE at end! */
static void kern_gqa_hm_q8_affine(const float *q,
                                  const int8_t *k_q8, const float *ks,
                                  const int8_t *v_q8, const float *vz, const float *vs,
                                  int T, int g0, int g1, float *out) {
    float inv_s = 1.0f / sqrtf((float)K5_DH);
    enum { TB = 16 };
    for (int g = g0; g < g1; g++) {
        const int8_t *kg = k_q8 + (size_t)g * (size_t)K5_TMAX * K5_DH;
        const int8_t *vg = v_q8 + (size_t)g * (size_t)K5_TMAX * K5_DH;
        const float *ksg = ks + (size_t)g * K5_DH;
        const float *vzg = vz + (size_t)g * K5_DH;
        const float *vsg = vs + (size_t)g * K5_DH;
        float qt[K5_G][K5_DH] __attribute__((aligned(32)));
        float acc[K5_G][K5_DH] __attribute__((aligned(32)));
        float m[K5_G], l[K5_G], sc[K5_G][TB];
        for (int gi = 0; gi < K5_G; gi++) {
            const float *qh = q + (size_t)(g * K5_G + gi) * K5_DH;
            for (int d = 0; d < K5_DH; d++) qt[gi][d] = qh[d] * ksg[d] * inv_s;
            m[gi] = -1e30f; l[gi] = 0.0f;
            memset(acc[gi], 0, sizeof(acc[gi]));
        }
        for (int tb = 0; tb < T; tb += TB) {
            int tend = (tb + TB < T) ? (tb + TB) : T;
            int n = tend - tb;
            for (int ti = 0; ti < n; ti++) {
                const int8_t *kt = kg + (size_t)(tb + ti) * K5_DH;
                __m256 k0 = _mm256_cvtepi32_ps(_mm256_cvtepi8_epi32(_mm_loadl_epi64((const __m128i *)(kt + 0))));
                __m256 k1 = _mm256_cvtepi32_ps(_mm256_cvtepi8_epi32(_mm_loadl_epi64((const __m128i *)(kt + 8))));
                __m256 k2 = _mm256_cvtepi32_ps(_mm256_cvtepi8_epi32(_mm_loadl_epi64((const __m128i *)(kt + 16))));
                __m256 k3 = _mm256_cvtepi32_ps(_mm256_cvtepi8_epi32(_mm_loadl_epi64((const __m128i *)(kt + 24))));
                __m256 k4 = _mm256_cvtepi32_ps(_mm256_cvtepi8_epi32(_mm_loadl_epi64((const __m128i *)(kt + 32))));
                __m256 k5 = _mm256_cvtepi32_ps(_mm256_cvtepi8_epi32(_mm_loadl_epi64((const __m128i *)(kt + 40))));
                __m256 k6 = _mm256_cvtepi32_ps(_mm256_cvtepi8_epi32(_mm_loadl_epi64((const __m128i *)(kt + 48))));
                __m256 k7 = _mm256_cvtepi32_ps(_mm256_cvtepi8_epi32(_mm_loadl_epi64((const __m128i *)(kt + 56))));
                for (int gi = 0; gi < K5_G; gi++) {
                    const float *qh = qt[gi];
                    __m256 s0 = _mm256_mul_ps(k0, _mm256_load_ps(qh + 0));
                    __m256 s1 = _mm256_mul_ps(k1, _mm256_load_ps(qh + 8));
                    s0 = _mm256_fmadd_ps(k2, _mm256_load_ps(qh + 16), s0);
                    s1 = _mm256_fmadd_ps(k3, _mm256_load_ps(qh + 24), s1);
                    s0 = _mm256_fmadd_ps(k4, _mm256_load_ps(qh + 32), s0);
                    s1 = _mm256_fmadd_ps(k5, _mm256_load_ps(qh + 40), s1);
                    s0 = _mm256_fmadd_ps(k6, _mm256_load_ps(qh + 48), s0);
                    s1 = _mm256_fmadd_ps(k7, _mm256_load_ps(qh + 56), s1);
                    sc[gi][ti] = hsum256_ps(_mm256_add_ps(s0, s1));
                }
            }
            for (int gi = 0; gi < K5_G; gi++) {
                float mb = m[gi];
                for (int ti = 0; ti < n; ti++) if (sc[gi][ti] > mb) mb = sc[gi][ti];
                float alpha = expf(m[gi] - mb);
                float lb = l[gi] * alpha;
                for (int ti = 0; ti < n; ti++) {
                    sc[gi][ti] = expf(sc[gi][ti] - mb);
                    lb += sc[gi][ti];
                }
                m[gi] = mb; l[gi] = lb;
                __m256 va = _mm256_set1_ps(alpha);
                for (int d = 0; d < K5_DH; d += 8) {
                    _mm256_store_ps(acc[gi] + d, _mm256_mul_ps(_mm256_load_ps(acc[gi] + d), va));
                }
            }
            for (int ti = 0; ti < n; ti++) {
                const int8_t *vt = vg + (size_t)(tb + ti) * K5_DH;
                __m256 v0 = _mm256_cvtepi32_ps(_mm256_cvtepi8_epi32(_mm_loadl_epi64((const __m128i *)(vt + 0))));
                __m256 v1 = _mm256_cvtepi32_ps(_mm256_cvtepi8_epi32(_mm_loadl_epi64((const __m128i *)(vt + 8))));
                __m256 v2 = _mm256_cvtepi32_ps(_mm256_cvtepi8_epi32(_mm_loadl_epi64((const __m128i *)(vt + 16))));
                __m256 v3 = _mm256_cvtepi32_ps(_mm256_cvtepi8_epi32(_mm_loadl_epi64((const __m128i *)(vt + 24))));
                __m256 v4 = _mm256_cvtepi32_ps(_mm256_cvtepi8_epi32(_mm_loadl_epi64((const __m128i *)(vt + 32))));
                __m256 v5 = _mm256_cvtepi32_ps(_mm256_cvtepi8_epi32(_mm_loadl_epi64((const __m128i *)(vt + 40))));
                __m256 v6 = _mm256_cvtepi32_ps(_mm256_cvtepi8_epi32(_mm_loadl_epi64((const __m128i *)(vt + 48))));
                __m256 v7 = _mm256_cvtepi32_ps(_mm256_cvtepi8_epi32(_mm_loadl_epi64((const __m128i *)(vt + 56))));
                for (int gi = 0; gi < K5_G; gi++) {
                    __m256 vp = _mm256_set1_ps(sc[gi][ti]);
                    float *ag = acc[gi];
                    _mm256_store_ps(ag + 0,  _mm256_fmadd_ps(vp, v0, _mm256_load_ps(ag + 0)));
                    _mm256_store_ps(ag + 8,  _mm256_fmadd_ps(vp, v1, _mm256_load_ps(ag + 8)));
                    _mm256_store_ps(ag + 16, _mm256_fmadd_ps(vp, v2, _mm256_load_ps(ag + 16)));
                    _mm256_store_ps(ag + 24, _mm256_fmadd_ps(vp, v3, _mm256_load_ps(ag + 24)));
                    _mm256_store_ps(ag + 32, _mm256_fmadd_ps(vp, v4, _mm256_load_ps(ag + 32)));
                    _mm256_store_ps(ag + 40, _mm256_fmadd_ps(vp, v5, _mm256_load_ps(ag + 40)));
                    _mm256_store_ps(ag + 48, _mm256_fmadd_ps(vp, v6, _mm256_load_ps(ag + 48)));
                    _mm256_store_ps(ag + 56, _mm256_fmadd_ps(vp, v7, _mm256_load_ps(ag + 56)));
                }
            }
        }
        for (int gi = 0; gi < K5_G; gi++) {
            float inv = 1.0f / l[gi];
            float *oh = out + (size_t)(g * K5_G + gi) * K5_DH;
            for (int d = 0; d < K5_DH; d++) oh[d] = vzg[d] + vsg[d] * (acc[gi][d] * inv);
        }
    }
}

/* ---- Kernel 6: GQA Head-Major Q4+FWHT Affine-Fold (whole-byte 4+4 unpack) ----
 * Each byte packs lo nibble (even idx) and hi nibble (odd idx) in [0..15].
 * FWHT rotated K & V at write time -> rotate Q ONCE before loop, inverse FWHT
 * output ONCE after loop! */
static inline void unpack_16_u4_to_2ymm(const uint8_t *p8, __m256 *lo_out, __m256 *hi_out) {
    /* p8 points to 8 bytes -> 16 unsigned 4-bit codes:
     * lo nibbles = codes[0..7], hi nibbles = codes[8..15] (split-half packing!) */
    __m128i b8 = _mm_loadl_epi64((const __m128i *)p8);
    __m256i i32 = _mm256_cvtepu8_epi32(b8);
    __m256i mask = _mm256_set1_epi32(0xF);
    *lo_out = _mm256_cvtepi32_ps(_mm256_and_si256(i32, mask));
    *hi_out = _mm256_cvtepi32_ps(_mm256_srli_epi32(i32, 4));
}

static void kern_gqa_hm_q4_fwht(const float *q,
                                const uint8_t *k_q4, const float *ks,
                                const uint8_t *v_q4, const float *vz, const float *vs,
                                int T, int g0, int g1, float *out) {
    float inv_s = 1.0f / sqrtf((float)K5_DH);
    enum { TB = 16 };
    for (int g = g0; g < g1; g++) {
        const uint8_t *kg = k_q4 + (size_t)g * (size_t)K5_TMAX * (K5_DH / 2);
        const uint8_t *vg = v_q4 + (size_t)g * (size_t)K5_TMAX * (K5_DH / 2);
        const float *ksg = ks + (size_t)g * K5_DH;
        const float *vzg = vz + (size_t)g * K5_DH;
        const float *vsg = vs + (size_t)g * K5_DH;
        float qt[K5_G][K5_DH] __attribute__((aligned(32)));
        float acc[K5_G][K5_DH] __attribute__((aligned(32)));
        float m[K5_G], l[K5_G], sc[K5_G][TB];
        for (int gi = 0; gi < K5_G; gi++) {
            memcpy(qt[gi], q + (size_t)(g * K5_G + gi) * K5_DH, K5_DH * sizeof(float));
            fwht_inplace(qt[gi], K5_DH);
            for (int d = 0; d < K5_DH; d++) qt[gi][d] = qt[gi][d] * ksg[d] * inv_s;
            m[gi] = -1e30f; l[gi] = 0.0f;
            memset(acc[gi], 0, sizeof(acc[gi]));
        }
        for (int tb = 0; tb < T; tb += TB) {
            int tend = (tb + TB < T) ? (tb + TB) : T;
            int n = tend - tb;
            for (int ti = 0; ti < n; ti++) {
                const uint8_t *kt = kg + (size_t)(tb + ti) * (K5_DH / 2);
                __m256 k0, k1, k2, k3, k4, k5, k6, k7;
                unpack_16_u4_to_2ymm(kt + 0,  &k0, &k1);
                unpack_16_u4_to_2ymm(kt + 8,  &k2, &k3);
                unpack_16_u4_to_2ymm(kt + 16, &k4, &k5);
                unpack_16_u4_to_2ymm(kt + 24, &k6, &k7);
                for (int gi = 0; gi < K5_G; gi++) {
                    const float *qh = qt[gi];
                    __m256 s0 = _mm256_mul_ps(k0, _mm256_load_ps(qh + 0));
                    __m256 s1 = _mm256_mul_ps(k1, _mm256_load_ps(qh + 8));
                    s0 = _mm256_fmadd_ps(k2, _mm256_load_ps(qh + 16), s0);
                    s1 = _mm256_fmadd_ps(k3, _mm256_load_ps(qh + 24), s1);
                    s0 = _mm256_fmadd_ps(k4, _mm256_load_ps(qh + 32), s0);
                    s1 = _mm256_fmadd_ps(k5, _mm256_load_ps(qh + 40), s1);
                    s0 = _mm256_fmadd_ps(k6, _mm256_load_ps(qh + 48), s0);
                    s1 = _mm256_fmadd_ps(k7, _mm256_load_ps(qh + 56), s1);
                    sc[gi][ti] = hsum256_ps(_mm256_add_ps(s0, s1));
                }
            }
            for (int gi = 0; gi < K5_G; gi++) {
                float mb = m[gi];
                for (int ti = 0; ti < n; ti++) if (sc[gi][ti] > mb) mb = sc[gi][ti];
                float alpha = expf(m[gi] - mb);
                float lb = l[gi] * alpha;
                for (int ti = 0; ti < n; ti++) {
                    sc[gi][ti] = expf(sc[gi][ti] - mb);
                    lb += sc[gi][ti];
                }
                m[gi] = mb; l[gi] = lb;
                __m256 va = _mm256_set1_ps(alpha);
                for (int d = 0; d < K5_DH; d += 8) {
                    _mm256_store_ps(acc[gi] + d, _mm256_mul_ps(_mm256_load_ps(acc[gi] + d), va));
                }
            }
            for (int ti = 0; ti < n; ti++) {
                const uint8_t *vt = vg + (size_t)(tb + ti) * (K5_DH / 2);
                __m256 v0, v1, v2, v3, v4, v5, v6, v7;
                unpack_16_u4_to_2ymm(vt + 0,  &v0, &v1);
                unpack_16_u4_to_2ymm(vt + 8,  &v2, &v3);
                unpack_16_u4_to_2ymm(vt + 16, &v4, &v5);
                unpack_16_u4_to_2ymm(vt + 24, &v6, &v7);
                for (int gi = 0; gi < K5_G; gi++) {
                    __m256 vp = _mm256_set1_ps(sc[gi][ti]);
                    float *ag = acc[gi];
                    _mm256_store_ps(ag + 0,  _mm256_fmadd_ps(vp, v0, _mm256_load_ps(ag + 0)));
                    _mm256_store_ps(ag + 8,  _mm256_fmadd_ps(vp, v1, _mm256_load_ps(ag + 8)));
                    _mm256_store_ps(ag + 16, _mm256_fmadd_ps(vp, v2, _mm256_load_ps(ag + 16)));
                    _mm256_store_ps(ag + 24, _mm256_fmadd_ps(vp, v3, _mm256_load_ps(ag + 24)));
                    _mm256_store_ps(ag + 32, _mm256_fmadd_ps(vp, v4, _mm256_load_ps(ag + 32)));
                    _mm256_store_ps(ag + 40, _mm256_fmadd_ps(vp, v5, _mm256_load_ps(ag + 40)));
                    _mm256_store_ps(ag + 48, _mm256_fmadd_ps(vp, v6, _mm256_load_ps(ag + 48)));
                    _mm256_store_ps(ag + 56, _mm256_fmadd_ps(vp, v7, _mm256_load_ps(ag + 56)));
                }
            }
        }
        for (int gi = 0; gi < K5_G; gi++) {
            float inv = 1.0f / l[gi];
            float *oh = out + (size_t)(g * K5_G + gi) * K5_DH;
            for (int d = 0; d < K5_DH; d++) oh[d] = vzg[d] + vsg[d] * (acc[gi][d] * inv);
            fwht_inplace(oh, K5_DH); /* inverse FWHT = self */
        }
    }
}

/* ---- Kernel 7: MLA Materialized AVX2 FP32 (Arch7d on-the-fly W_uk/W_uv trap) ---- */
static void kern_mla_materialized_avx2(const float *q_nope, const float *q_rope,
                                       const float *c_kv, const float *k_rope,
                                       const float *w_uk, const float *w_uv,
                                       int T, int h0, int h1, float *out) {
    float inv_s = 1.0f / sqrtf((float)(K5_DH + K5_DR));
    float kt[K5_DH] __attribute__((aligned(32)));
    float vt[K5_DH] __attribute__((aligned(32)));
    for (int h = h0; h < h1; h++) {
        const float *qnh = q_nope + (size_t)h * K5_DH;
        const float *qrh = q_rope + (size_t)h * K5_DR;
        const float *wukh = w_uk + (size_t)h * K5_DH * K5_DC;
        const float *wuvh = w_uv + (size_t)h * K5_DH * K5_DC;
        float acc[K5_DH] __attribute__((aligned(32)));
        memset(acc, 0, sizeof(acc));
        float m = -1e30f, l = 0.0f;
        for (int t = 0; t < T; t++) {
            const float *ct = c_kv + (size_t)t * K5_DC;
            const float *krt = k_rope + (size_t)t * K5_DR;
            /* materialize k_t = ct * W_uk[h]^T and v_t = ct * W_uv[h]^T */
            for (int d = 0; d < K5_DH; d++) {
                const float *wk = wukh + (size_t)d * K5_DC;
                const float *wv = wuvh + (size_t)d * K5_DC;
                __m256 sk = _mm256_setzero_ps(), sv = _mm256_setzero_ps();
                for (int c = 0; c < K5_DC; c += 8) {
                    __m256 vc = _mm256_load_ps(ct + c);
                    sk = _mm256_fmadd_ps(vc, _mm256_load_ps(wk + c), sk);
                    sv = _mm256_fmadd_ps(vc, _mm256_load_ps(wv + c), sv);
                }
                kt[d] = hsum256_ps(sk);
                vt[d] = hsum256_ps(sv);
            }
            float dot = 0.0f;
            for (int d = 0; d < K5_DH; d++) dot += qnh[d] * kt[d];
            for (int r = 0; r < K5_DR; r++) dot += qrh[r] * krt[r];
            float sc = dot * inv_s;
            float mn = (sc > m) ? sc : m;
            float alpha = expf(m - mn), p = expf(sc - mn);
            l = l * alpha + p; m = mn;
            for (int d = 0; d < K5_DH; d++) acc[d] = acc[d] * alpha + p * vt[d];
        }
        float inv = 1.0f / l;
        float *oh = out + (size_t)h * K5_DH;
        for (int d = 0; d < K5_DH; d++) oh[d] = acc[d] * inv;
    }
}

/* Helper: two-step runtime query absorption q_abs[h][DC] = q_nope[h] * W_uk[h]
 * ZERO weight bloat! Also computes fused q_full[h][288] = [q_abs[h], q_rope[h]] * inv_s */
static void mla_absorb_queries(const float *q_nope, const float *q_rope, const float *w_uk,
                               int h0, int h1, float *q_full) {
    float inv_s = 1.0f / sqrtf((float)(K5_DH + K5_DR));
    for (int h = h0; h < h1; h++) {
        const float *qnh = q_nope + (size_t)h * K5_DH;
        const float *qrh = q_rope + (size_t)h * K5_DR;
        const float *wukh = w_uk + (size_t)h * K5_DH * K5_DC;
        float *qf = q_full + (size_t)h * K5_DMLA;
        memset(qf, 0, K5_DC * sizeof(float));
        for (int d = 0; d < K5_DH; d++) {
            __m256 vq = _mm256_set1_ps(qnh[d] * inv_s);
            const float *wr = wukh + (size_t)d * K5_DC;
            for (int c = 0; c < K5_DC; c += 8) {
                _mm256_store_ps(qf + c, _mm256_fmadd_ps(vq, _mm256_load_ps(wr + c), _mm256_load_ps(qf + c)));
            }
        }
        for (int r = 0; r < K5_DR; r++) qf[K5_DC + r] = qrh[r] * inv_s;
    }
}

/* Helper: project latent outputs o_lat[h][DC] through W_uv[h] -> out[h][DH] */
static void mla_project_values(const float *o_lat, const float *w_uv, int h0, int h1, float *out) {
    for (int h = h0; h < h1; h++) {
        const float *ol = o_lat + (size_t)h * K5_DC;
        const float *wuvh = w_uv + (size_t)h * K5_DH * K5_DC;
        float *oh = out + (size_t)h * K5_DH;
        for (int d = 0; d < K5_DH; d++) {
            const float *wr = wuvh + (size_t)d * K5_DC;
            __m256 s0 = _mm256_setzero_ps(), s1 = _mm256_setzero_ps();
            for (int c = 0; c < K5_DC; c += 16) {
                s0 = _mm256_fmadd_ps(_mm256_load_ps(ol + c),     _mm256_load_ps(wr + c),     s0);
                s1 = _mm256_fmadd_ps(_mm256_load_ps(ol + c + 8), _mm256_load_ps(wr + c + 8), s1);
            }
            oh[d] = hsum256_ps(_mm256_add_ps(s0, s1));
        }
    }
}

/* ---- Kernel 8: MLA Absorbed NAIVE Loop (head-outer: streams cache H=24 times!) ---- */
static void kern_mla_absorbed_naive_f16c(const float *q_nope, const float *q_rope,
                                         const uint16_t *ck_f16, const float *w_uk,
                                         const float *w_uv, int T, int h0, int h1, float *out) {
    float q_full[K5_H * K5_DMLA] __attribute__((aligned(32)));
    float o_lat[K5_H * K5_DC] __attribute__((aligned(32)));
    mla_absorb_queries(q_nope, q_rope, w_uk, h0, h1, q_full);
    for (int h = h0; h < h1; h++) {
        const float *qf = q_full + (size_t)h * K5_DMLA;
        float *ol = o_lat + (size_t)h * K5_DC;
        memset(ol, 0, K5_DC * sizeof(float));
        float m = -1e30f, l = 0.0f;
        for (int t = 0; t < T; t++) {
            const uint16_t *ck = ck_f16 + (size_t)t * K5_DMLA;
            __m256 s0 = _mm256_setzero_ps(), s1 = _mm256_setzero_ps();
            for (int c = 0; c < K5_DMLA; c += 16) {
                __m256 v0 = _mm256_cvtph_ps(_mm_load_si128((const __m128i *)(ck + c)));
                __m256 v1 = _mm256_cvtph_ps(_mm_load_si128((const __m128i *)(ck + c + 8)));
                s0 = _mm256_fmadd_ps(v0, _mm256_load_ps(qf + c),     s0);
                s1 = _mm256_fmadd_ps(v1, _mm256_load_ps(qf + c + 8), s1);
            }
            float sc = hsum256_ps(_mm256_add_ps(s0, s1));
            float mn = (sc > m) ? sc : m;
            float alpha = expf(m - mn), p = expf(sc - mn);
            l = l * alpha + p; m = mn;
            __m256 va = _mm256_set1_ps(alpha), vp = _mm256_set1_ps(p);
            for (int c = 0; c < K5_DC; c += 8) {
                __m256 vc = _mm256_cvtph_ps(_mm_load_si128((const __m128i *)(ck + c)));
                _mm256_store_ps(ol + c, _mm256_fmadd_ps(vp, vc, _mm256_mul_ps(_mm256_load_ps(ol + c), va)));
            }
        }
        float inv = 1.0f / l;
        for (int c = 0; c < K5_DC; c++) ol[c] *= inv;
    }
    mla_project_values(o_lat, w_uv, h0, h1, out);
}

/* ---- Kernels 9, 10, 11, 12, 13, 14, 15:
 * FLAGSHIP CO-DESIGN: Loop-Inverted L1d-Pinned Multi-Head Absorbed MLA / MTLA!
 *   - Outer loop over TB=8 token tiles (reads each token ONCE from L3/DRAM!)
 *   - Unpacks 8 tokens into L1d scratch tile (8 x 288 x 4 B = 9.0 KiB in 32 KiB L1d!)
 *   - Inner loop multiplies ALL NH (12 per core for 2T, 24 for 1T: 13.8 KiB FP32 in L1d!)
 *     absorbed queries against the L1d tile using 4-head-at-a-time AVX2 FMA micro-tile!
 *   - Amortizes F16C / Q8 / Q4-FWHT unpack across ALL heads & hits 12-24 FLOPs/byte!
 *   - For 2 threads: splits T cleanly across Core 0 [0..T/2) and Core 1 [T/2..T)
 *     using exact Flash-Decoding log-sum-exp merge (ZERO false sharing, 100% shared cache read ONCE)!
 * ---- */
typedef struct {
    float o_lat[K5_H][K5_DC] __attribute__((aligned(64)));
    float m[K5_H] __attribute__((aligned(64)));
    float l[K5_H] __attribute__((aligned(64)));
} mla_partial_t;

static void mla_l1pinned_tile_exec(const float *q_full, /* [H][288] */
                                   const float *tile_ck, /* [n][288] unpacked in L1d */
                                   int n, int nh,
                                   mla_partial_t *st) {
    float sc[K5_H][8];
    /* 1. Scores: 4 heads x 1 token at a time (tile_ck stays in L1d, 4 accumulators) */
    for (int ti = 0; ti < n; ti++) {
        const float *ct = tile_ck + (size_t)ti * K5_DMLA;
        for (int h = 0; h < nh; h += 4) {
            const float *q0 = q_full + (size_t)(h + 0) * K5_DMLA;
            const float *q1 = q_full + (size_t)(h + 1) * K5_DMLA;
            const float *q2 = q_full + (size_t)(h + 2) * K5_DMLA;
            const float *q3 = q_full + (size_t)(h + 3) * K5_DMLA;
            __m256 a0 = _mm256_setzero_ps(), a1 = _mm256_setzero_ps();
            __m256 a2 = _mm256_setzero_ps(), a3 = _mm256_setzero_ps();
            __m256 b0 = _mm256_setzero_ps(), b1 = _mm256_setzero_ps();
            __m256 b2 = _mm256_setzero_ps(), b3 = _mm256_setzero_ps();
            for (int c = 0; c < K5_DMLA; c += 16) {
                __m256 v0 = _mm256_load_ps(ct + c);
                __m256 v1 = _mm256_load_ps(ct + c + 8);
                a0 = _mm256_fmadd_ps(v0, _mm256_load_ps(q0 + c),     a0);
                b0 = _mm256_fmadd_ps(v1, _mm256_load_ps(q0 + c + 8), b0);
                a1 = _mm256_fmadd_ps(v0, _mm256_load_ps(q1 + c),     a1);
                b1 = _mm256_fmadd_ps(v1, _mm256_load_ps(q1 + c + 8), b1);
                a2 = _mm256_fmadd_ps(v0, _mm256_load_ps(q2 + c),     a2);
                b2 = _mm256_fmadd_ps(v1, _mm256_load_ps(q2 + c + 8), b2);
                a3 = _mm256_fmadd_ps(v0, _mm256_load_ps(q3 + c),     a3);
                b3 = _mm256_fmadd_ps(v1, _mm256_load_ps(q3 + c + 8), b3);
            }
            sc[h + 0][ti] = hsum256_ps(_mm256_add_ps(a0, b0));
            sc[h + 1][ti] = hsum256_ps(_mm256_add_ps(a1, b1));
            sc[h + 2][ti] = hsum256_ps(_mm256_add_ps(a2, b2));
            sc[h + 3][ti] = hsum256_ps(_mm256_add_ps(a3, b3));
        }
    }
    /* 2. Online softmax + latent value accumulate (all tile_ck already hot in L1d!) */
    for (int h = 0; h < nh; h++) {
        float mb = st->m[h];
        for (int ti = 0; ti < n; ti++) if (sc[h][ti] > mb) mb = sc[h][ti];
        float alpha = (st->l[h] > 0.0f) ? expf(st->m[h] - mb) : 0.0f;
        float lb = st->l[h] * alpha;
        float p0 = 0, p1 = 0, p2 = 0, p3 = 0, p4 = 0, p5 = 0, p6 = 0, p7 = 0;
        for (int ti = 0; ti < n; ti++) {
            float e = expf(sc[h][ti] - mb);
            sc[h][ti] = e;
            lb += e;
        }
        st->m[h] = mb;
        st->l[h] = lb;
        float *ol = st->o_lat[h];
        __m256 va = _mm256_set1_ps(alpha);
        if (n == 8) {
            p0 = sc[h][0]; p1 = sc[h][1]; p2 = sc[h][2]; p3 = sc[h][3];
            p4 = sc[h][4]; p5 = sc[h][5]; p6 = sc[h][6]; p7 = sc[h][7];
            __m256 vp0 = _mm256_set1_ps(p0), vp1 = _mm256_set1_ps(p1);
            __m256 vp2 = _mm256_set1_ps(p2), vp3 = _mm256_set1_ps(p3);
            __m256 vp4 = _mm256_set1_ps(p4), vp5 = _mm256_set1_ps(p5);
            __m256 vp6 = _mm256_set1_ps(p6), vp7 = _mm256_set1_ps(p7);
            const float *c0 = tile_ck + 0 * K5_DMLA, *c1 = tile_ck + 1 * K5_DMLA;
            const float *c2 = tile_ck + 2 * K5_DMLA, *c3 = tile_ck + 3 * K5_DMLA;
            const float *c4 = tile_ck + 4 * K5_DMLA, *c5 = tile_ck + 5 * K5_DMLA;
            const float *c6 = tile_ck + 6 * K5_DMLA, *c7 = tile_ck + 7 * K5_DMLA;
            for (int c = 0; c < K5_DC; c += 8) {
                __m256 acc = _mm256_mul_ps(_mm256_load_ps(ol + c), va);
                __m256 t0 = _mm256_mul_ps(vp0, _mm256_load_ps(c0 + c));
                __m256 t1 = _mm256_mul_ps(vp1, _mm256_load_ps(c1 + c));
                t0 = _mm256_fmadd_ps(vp2, _mm256_load_ps(c2 + c), t0);
                t1 = _mm256_fmadd_ps(vp3, _mm256_load_ps(c3 + c), t1);
                t0 = _mm256_fmadd_ps(vp4, _mm256_load_ps(c4 + c), t0);
                t1 = _mm256_fmadd_ps(vp5, _mm256_load_ps(c5 + c), t1);
                t0 = _mm256_fmadd_ps(vp6, _mm256_load_ps(c6 + c), t0);
                t1 = _mm256_fmadd_ps(vp7, _mm256_load_ps(c7 + c), t1);
                _mm256_store_ps(ol + c, _mm256_add_ps(acc, _mm256_add_ps(t0, t1)));
            }
        } else {
            for (int c = 0; c < K5_DC; c += 8) {
                __m256 acc = _mm256_mul_ps(_mm256_load_ps(ol + c), va);
                for (int ti = 0; ti < n; ti++) {
                    acc = _mm256_fmadd_ps(_mm256_set1_ps(sc[h][ti]),
                                          _mm256_load_ps(tile_ck + (size_t)ti * K5_DMLA + c), acc);
                }
                _mm256_store_ps(ol + c, acc);
            }
        }
    }
}

/* fmt: 0=FP32, 1=F16C, 2=Q8_Affine, 3=Q4_FWHT_Affine */
static void mla_l1pinned_range(int fmt, const float *q_full,
                               const void *ck_data, const uint16_t *kr_f16,
                               int t0, int t1, mla_partial_t *st) {
    for (int h = 0; h < K5_H; h++) {
        st->m[h] = -1e30f; st->l[h] = 0.0f;
        memset(st->o_lat[h], 0, K5_DC * sizeof(float));
    }
    float tile[8 * K5_DMLA] __attribute__((aligned(64)));
    for (int tb = t0; tb < t1; tb += 8) {
        int n = (tb + 8 <= t1) ? 8 : (t1 - tb);
        if (fmt == 0) {
            const float *src = (const float *)ck_data + (size_t)tb * K5_DMLA;
            if (tb + 16 < t1) _mm_prefetch((const char *)(src + 16 * K5_DMLA), _MM_HINT_T0);
            mla_l1pinned_tile_exec(q_full, src, n, K5_H, st);
            continue;
        } else if (fmt == 1) {
            const uint16_t *src = (const uint16_t *)ck_data + (size_t)tb * K5_DMLA;
            if (tb + 16 < t1) _mm_prefetch((const char *)(src + 16 * K5_DMLA), _MM_HINT_T0);
            for (int ti = 0; ti < n; ti++) {
                const uint16_t *s = src + (size_t)ti * K5_DMLA;
                float *dst = tile + (size_t)ti * K5_DMLA;
                for (int c = 0; c < K5_DMLA; c += 8) {
                    _mm256_store_ps(dst + c, _mm256_cvtph_ps(_mm_load_si128((const __m128i *)(s + c))));
                }
            }
        } else if (fmt == 2) {
            /* Q8 latent (256 B = 4 cache lines) + FP16 RoPE (64 B = 1 cache line) */
            const int8_t *src = (const int8_t *)ck_data + (size_t)tb * K5_DC;
            const uint16_t *rk = kr_f16 + (size_t)tb * K5_DR;
            if (tb + 16 < t1) {
                _mm_prefetch((const char *)(src + 16 * K5_DC), _MM_HINT_T0);
                _mm_prefetch((const char *)(rk + 16 * K5_DR), _MM_HINT_T0);
            }
            for (int ti = 0; ti < n; ti++) {
                const int8_t *s = src + (size_t)ti * K5_DC;
                const uint16_t *r = rk + (size_t)ti * K5_DR;
                float *dst = tile + (size_t)ti * K5_DMLA;
                for (int c = 0; c < K5_DC; c += 8) {
                    _mm256_store_ps(dst + c, _mm256_cvtepi32_ps(_mm256_cvtepi8_epi32(_mm_loadl_epi64((const __m128i *)(s + c)))));
                }
                for (int c = 0; c < K5_DR; c += 8) {
                    _mm256_store_ps(dst + K5_DC + c, _mm256_cvtph_ps(_mm_load_si128((const __m128i *)(r + c))));
                }
            }
        } else {
            /* Q4+FWHT latent (128 B = 2 cache lines) + FP16 RoPE (64 B = 1 cache line) */
            const uint8_t *src = (const uint8_t *)ck_data + (size_t)tb * (K5_DC / 2);
            const uint16_t *rk = kr_f16 + (size_t)tb * K5_DR;
            if (tb + 16 < t1) {
                _mm_prefetch((const char *)(src + 16 * (K5_DC / 2)), _MM_HINT_T0);
                _mm_prefetch((const char *)(rk + 16 * K5_DR), _MM_HINT_T0);
            }
            for (int ti = 0; ti < n; ti++) {
                const uint8_t *s = src + (size_t)ti * (K5_DC / 2);
                const uint16_t *r = rk + (size_t)ti * K5_DR;
                float *dst = tile + (size_t)ti * K5_DMLA;
                for (int c = 0; c < K5_DC; c += 16) {
                    __m256 v0, v1;
                    unpack_16_u4_to_2ymm(s + (c >> 1), &v0, &v1);
                    _mm256_store_ps(dst + c, v0);
                    _mm256_store_ps(dst + c + 8, v1);
                }
                for (int c = 0; c < K5_DR; c += 8) {
                    _mm256_store_ps(dst + K5_DC + c, _mm256_cvtph_ps(_mm_load_si128((const __m128i *)(r + c))));
                }
            }
        }
        mla_l1pinned_tile_exec(q_full, tile, n, K5_H, st);
    }
}

static void mla_finalize_merge(const mla_partial_t *p0, const mla_partial_t *p1,
                               const float *cz, const float *cs, int apply_fwht,
                               const float *w_uv, float *out) {
    float o_lat[K5_H * K5_DC] __attribute__((aligned(64)));
    for (int h = 0; h < K5_H; h++) {
        float *ol = o_lat + (size_t)h * K5_DC;
        if (p1 == NULL) {
            float inv = 1.0f / p0->l[h];
            for (int c = 0; c < K5_DC; c++) ol[c] = p0->o_lat[h][c] * inv;
        } else {
            float mx = (p0->m[h] > p1->m[h]) ? p0->m[h] : p1->m[h];
            float a0 = expf(p0->m[h] - mx), a1 = expf(p1->m[h] - mx);
            float ltot = p0->l[h] * a0 + p1->l[h] * a1;
            float w0 = a0 / ltot, w1 = a1 / ltot;
            for (int c = 0; c < K5_DC; c++) {
                ol[c] = p0->o_lat[h][c] * w0 + p1->o_lat[h][c] * w1;
            }
        }
        if (cz && cs) {
            for (int c = 0; c < K5_DC; c++) ol[c] = cz[c] + cs[c] * ol[c];
        }
        if (apply_fwht) {
            fwht_inplace(ol, K5_DC);
        }
    }
    mla_project_values(o_lat, w_uv, 0, K5_H, out);
}

/* ---- Kernel 16: Tiered L2-Exact (Sink4 + Win256) + L3 POPCNT64 SimHash + Cold Q8 MLA ---- */
static void kern_tiered_popcnt_coldq8(const float *q_full_exact, const float *q_full_q8,
                                      const float *ck_fp32, const int8_t *c_q8,
                                      const uint16_t *kr_f16, const uint64_t *simhash,
                                      uint64_t q_hash, const float *cz, const float *cs,
                                      const float *w_uv, int T, int top_pages,
                                      float *out, int *hits_checked_out) {
    /* Sinks [0..4) + Window [T-256..T) stay exact FP32 in L2.
     * Align sink page to landmarks. Middle [16..T-256) grouped in 16-token pages; 1 POPCNT64 per page landmark! */
    enum { SINK = 16, WIN = 256, PGSZ = 16 };
    mla_partial_t st_hot, st_cold;
    for (int h = 0; h < K5_H; h++) {
        st_hot.m[h] = -1e30f; st_hot.l[h] = 0.0f;
        memset(st_hot.o_lat[h], 0, K5_DC * sizeof(float));
        st_cold.m[h] = -1e30f; st_cold.l[h] = 0.0f;
        memset(st_cold.o_lat[h], 0, K5_DC * sizeof(float));
    }
    if (T <= SINK + WIN + PGSZ) {
        mla_l1pinned_range(0, q_full_exact, ck_fp32, NULL, 0, T, &st_hot);
        mla_finalize_merge(&st_hot, NULL, NULL, NULL, 0, w_uv, out);
        if (hits_checked_out) *hits_checked_out = T;
        return;
    }
    /* Hot L2 pass: sinks + recent window */
    for (int i = 0; i < SINK; i += 8)
        mla_l1pinned_tile_exec(q_full_exact, ck_fp32 + (size_t)i * K5_DMLA, 8, K5_H, &st_hot);
    for (int tb = T - WIN; tb < T; tb += 8) {
        int n = (tb + 8 <= T) ? 8 : (T - tb);
        mla_l1pinned_tile_exec(q_full_exact, ck_fp32 + (size_t)tb * K5_DMLA, n, K5_H, &st_hot);
    }

    /* L3 POPCNT64 screening over middle pages (16 tokens/page -> 8 B/page!) */
    int mid_start = SINK;
    int mid_end = T - WIN;
    int npages = (mid_end - mid_start) / PGSZ;
    int keep = (top_pages < npages) ? top_pages : npages;
    /* Bucket histogram by Hamming distance [0..64] -> O(npages) exact threshold, ZERO sort! */
    int hist[65];
    memset(hist, 0, sizeof(hist));
    uint8_t *dists = (uint8_t *)malloc((size_t)npages);
    for (int p = 0; p < npages; p++) {
        int d = __builtin_popcountll(simhash[p + SINK / PGSZ] ^ q_hash);
        dists[p] = (uint8_t)d;
        hist[d]++;
    }
    int thresh = 64, acc_cnt = 0;
    for (int d = 0; d <= 64; d++) {
        acc_cnt += hist[d];
        if (acc_cnt >= keep) { thresh = d; break; }
    }
    /* Stream surviving contiguous 16-token Q8 pages! */
    float tile[8 * K5_DMLA] __attribute__((aligned(64)));
    int ties = keep;
    for (int d = 0; d < thresh; d++) ties -= hist[d];
    int kept = 0;
    for (int p = 0; p < npages && kept < keep; p++) {
        if (dists[p] > thresh || (dists[p] == thresh && ties-- <= 0)) continue;
        kept++;
        int pt0 = mid_start + p * PGSZ;
        for (int sub = 0; sub < PGSZ; sub += 8) {
            const int8_t *src = c_q8 + (size_t)(pt0 + sub) * K5_DC;
            const uint16_t *rk = kr_f16 + (size_t)(pt0 + sub) * K5_DR;
            for (int ti = 0; ti < 8; ti++) {
                const int8_t *s = src + (size_t)ti * K5_DC;
                const uint16_t *r = rk + (size_t)ti * K5_DR;
                float *dst = tile + (size_t)ti * K5_DMLA;
                for (int c = 0; c < K5_DC; c += 8) {
                    _mm256_store_ps(dst + c, _mm256_cvtepi32_ps(_mm256_cvtepi8_epi32(_mm_loadl_epi64((const __m128i *)(s + c)))));
                }
                for (int c = 0; c < K5_DR; c += 8) {
                    _mm256_store_ps(dst + K5_DC + c, _mm256_cvtph_ps(_mm_load_si128((const __m128i *)(r + c))));
                }
            }
            mla_l1pinned_tile_exec(q_full_q8, tile, 8, K5_H, &st_cold);
        }
    }
    free(dists);
    /* Re-scale cold latent before merging with exact hot latent! */
    float o_lat[K5_H * K5_DC] __attribute__((aligned(64)));
    for (int h = 0; h < K5_H; h++) {
        /* The affine key offset cancels within cold pages, but changes
           the relative normalization of cold and unquantized hot logits. */
        for (int c = 0; c < K5_DC; c++)
            st_cold.m[h] += q_full_exact[(size_t)h * K5_DMLA + c] * cz[c];
        float mx = (st_hot.m[h] > st_cold.m[h]) ? st_hot.m[h] : st_cold.m[h];
        float ah = expf(st_hot.m[h] - mx), ac = (st_cold.l[h] > 0.0f) ? expf(st_cold.m[h] - mx) : 0.0f;
        float ltot = st_hot.l[h] * ah + st_cold.l[h] * ac;
        float wh = ah / ltot;
        float wc_norm = (st_cold.l[h] > 0.0f) ? (ac / ltot) : 0.0f;
        float cold_mass = st_cold.l[h] * wc_norm;
        float *ol = o_lat + (size_t)h * K5_DC;
        for (int c = 0; c < K5_DC; c++) {
            ol[c] = st_hot.o_lat[h][c] * wh + cold_mass * cz[c] + cs[c] * (st_cold.o_lat[h][c] * wc_norm);
        }
    }
    mla_project_values(o_lat, w_uv, 0, K5_H, out);
    if (hits_checked_out) *hits_checked_out = SINK + WIN + kept * PGSZ;
}

/* ============================================================================
 * PART 0C: K2.1 MPK Kalman-Slot Mixer Microbench (Scalar FP64 vs AVX2 FP32/FP64)
 *   Tests S in {16, 32, 64, 128} slots, H=4, d_h=64, T=256 (matching PR #859/#861!)
 * ============================================================================ */

__attribute__((noinline, optimize("no-tree-vectorize")))
static void mpk_forward_scalar_fp64(const float *q, const float *k, const float *v,
                                    const float *r_noise, const float *u_keys,
                                    const float *a_trans, const float *qn, const float *p0,
                                    int T, int H, int S, int DH, float *y_out) {
    double inv_s = 1.0 / sqrt((double)DH);
    double *M = (double *)calloc((size_t)S * DH, sizeof(double));
    double *P = (double *)malloc((size_t)S * sizeof(double));
    double *alpha = (double *)malloc((size_t)S * sizeof(double));
    double *pi = (double *)malloc((size_t)S * sizeof(double));
    double *phi = (double *)malloc((size_t)S * sizeof(double));
    double *rw = (double *)malloc((size_t)S * sizeof(double));

    for (int h = 0; h < H; h++) {
        memset(M, 0, (size_t)S * DH * sizeof(double));
        for (int j = 0; j < S; j++) { P[j] = (double)p0[h]; alpha[j] = 1.0 / (double)S; }
        const float *uh = u_keys + (size_t)h * S * DH;
        const float *ah = a_trans + (size_t)h * S * S;
        double Qval = (double)qn[h];
        for (int t = 0; t < T; t++) {
            const float *qt = q + ((size_t)t * H + h) * DH;
            const float *kt = k + ((size_t)t * H + h) * DH;
            const float *vt = v + ((size_t)t * H + h) * DH;
            double Rt = (double)r_noise[(size_t)t * H + h];
            for (int j = 0; j < S; j++) {
                double s = 0.0;
                for (int i = 0; i < S; i++) s += (double)ah[i * S + j] * alpha[i];
                pi[j] = s;
            }
            double mx = -1e300;
            for (int j = 0; j < S; j++) {
                double d = 0.0;
                const float *uj = uh + (size_t)j * DH;
                for (int c = 0; c < DH; c++) d += (double)kt[c] * (double)uj[c];
                phi[j] = d * inv_s;
                if (phi[j] > mx) mx = phi[j];
            }
            double z = 0.0;
            for (int j = 0; j < S; j++) {
                alpha[j] = pi[j] * exp(phi[j] - mx);
                z += alpha[j];
            }
            double invz = 1.0 / (z + 1e-30);
            for (int j = 0; j < S; j++) {
                alpha[j] *= invz;
                double pb = P[j] + Qval;
                double kj = (alpha[j] * pb) / (alpha[j] * pb + Rt);
                P[j] = (1.0 - kj) * pb;
                double *mj = M + (size_t)j * DH;
                for (int c = 0; c < DH; c++) mj[c] += kj * ((double)vt[c] - mj[c]);
            }
            double rmx = -1e300;
            for (int j = 0; j < S; j++) {
                double d = 0.0;
                const float *uj = uh + (size_t)j * DH;
                for (int c = 0; c < DH; c++) d += (double)qt[c] * (double)uj[c];
                rw[j] = d * inv_s;
                if (rw[j] > rmx) rmx = rw[j];
            }
            double rz = 0.0;
            for (int j = 0; j < S; j++) { rw[j] = exp(rw[j] - rmx); rz += rw[j]; }
            double invrz = 1.0 / rz;
            float *yt = y_out + ((size_t)t * H + h) * DH;
            for (int c = 0; c < DH; c++) {
                double s = 0.0;
                for (int j = 0; j < S; j++) s += (rw[j] * invrz) * M[(size_t)j * DH + c];
                yt[c] = (float)s;
            }
        }
    }
    free(M); free(P); free(alpha); free(pi); free(phi); free(rw);
}

/* L1d-resident AVX2+FMA FP32 slot means + FP64 scalar Kalman variance & log-normalizer
 * (uniform-chain option when a_trans == NULL saves O(S^2) matvec, matching PR #859 finding!) */
static void mpk_forward_avx2_fp32(const float *q, const float *k, const float *v,
                                  const float *r_noise, const float *u_keys,
                                  const float *a_trans, const float *qn, const float *p0,
                                  int T, int H, int S, int DH, int uniform_chain, float *y_out) {
    float inv_s = 1.0f / sqrtf((float)DH);
    float *M = (float *)alloc_aligned_mmap((size_t)S * DH * sizeof(float), 0);
    double P[256], alpha[256], pi[256];
    float phi[256], rw[256];

    for (int h = 0; h < H; h++) {
        memset(M, 0, (size_t)S * DH * sizeof(float));
        for (int j = 0; j < S; j++) { P[j] = (double)p0[h]; alpha[j] = 1.0 / (double)S; }
        const float *uh = u_keys + (size_t)h * S * DH;
        const float *ah = a_trans + (size_t)h * S * S;
        double Qval = (double)qn[h];
        for (int t = 0; t < T; t++) {
            const float *qt = q + ((size_t)t * H + h) * DH;
            const float *kt = k + ((size_t)t * H + h) * DH;
            const float *vt = v + ((size_t)t * H + h) * DH;
            double Rt = (double)r_noise[(size_t)t * H + h];

            if (uniform_chain) {
                double u = 1.0 / (double)S;
                for (int j = 0; j < S; j++) pi[j] = u;
            } else {
                for (int j = 0; j < S; j++) pi[j] = 0.0;
                for (int i = 0; i < S; i++) {
                    double ai = alpha[i];
                    const float *ar = ah + (size_t)i * S;
                    for (int j = 0; j < S; j++) pi[j] += ai * (double)ar[j];
                }
            }
            /* Load kt, qt, vt ONCE into YMM registers (DH=64 -> 8 YMMs, 100% L1d/reg hot!) */
            __m256 k0 = _mm256_loadu_ps(kt + 0),  k1 = _mm256_loadu_ps(kt + 8);
            __m256 k2 = _mm256_loadu_ps(kt + 16), k3 = _mm256_loadu_ps(kt + 24);
            __m256 k4 = _mm256_loadu_ps(kt + 32), k5 = _mm256_loadu_ps(kt + 40);
            __m256 k6 = _mm256_loadu_ps(kt + 48), k7 = _mm256_loadu_ps(kt + 56);
            __m256 q0 = _mm256_loadu_ps(qt + 0),  q1 = _mm256_loadu_ps(qt + 8);
            __m256 q2 = _mm256_loadu_ps(qt + 16), q3 = _mm256_loadu_ps(qt + 24);
            __m256 q4 = _mm256_loadu_ps(qt + 32), q5 = _mm256_loadu_ps(qt + 40);
            __m256 q6 = _mm256_loadu_ps(qt + 48), q7 = _mm256_loadu_ps(qt + 56);
            __m256 v0 = _mm256_loadu_ps(vt + 0),  v1 = _mm256_loadu_ps(vt + 8);
            __m256 v2 = _mm256_loadu_ps(vt + 16), v3 = _mm256_loadu_ps(vt + 24);
            __m256 v4 = _mm256_loadu_ps(vt + 32), v5 = _mm256_loadu_ps(vt + 40);
            __m256 v6 = _mm256_loadu_ps(vt + 48), v7 = _mm256_loadu_ps(vt + 56);

            /* Fused single pass over u_keys[j] computing BOTH k.u_j and q.u_j! */
            float mx = -1e30f, rmx = -1e30f;
            for (int j = 0; j < S; j++) {
                const float *uj = uh + (size_t)j * DH;
                __m256 u0 = _mm256_load_ps(uj + 0),  u1 = _mm256_load_ps(uj + 8);
                __m256 u2 = _mm256_load_ps(uj + 16), u3 = _mm256_load_ps(uj + 24);
                __m256 u4 = _mm256_load_ps(uj + 32), u5 = _mm256_load_ps(uj + 40);
                __m256 u6 = _mm256_load_ps(uj + 48), u7 = _mm256_load_ps(uj + 56);
                __m256 kd0 = _mm256_fmadd_ps(k6, u6, _mm256_fmadd_ps(k4, u4, _mm256_fmadd_ps(k2, u2, _mm256_mul_ps(k0, u0))));
                __m256 kd1 = _mm256_fmadd_ps(k7, u7, _mm256_fmadd_ps(k5, u5, _mm256_fmadd_ps(k3, u3, _mm256_mul_ps(k1, u1))));
                __m256 qd0 = _mm256_fmadd_ps(q6, u6, _mm256_fmadd_ps(q4, u4, _mm256_fmadd_ps(q2, u2, _mm256_mul_ps(q0, u0))));
                __m256 qd1 = _mm256_fmadd_ps(q7, u7, _mm256_fmadd_ps(q5, u5, _mm256_fmadd_ps(q3, u3, _mm256_mul_ps(q1, u1))));
                float pval = hsum256_ps(_mm256_add_ps(kd0, kd1)) * inv_s;
                float rval = hsum256_ps(_mm256_add_ps(qd0, qd1)) * inv_s;
                phi[j] = pval; rw[j] = rval;
                if (pval > mx) mx = pval;
                if (rval > rmx) rmx = rval;
            }
            double z = 0.0, rz = 0.0;
            for (int j = 0; j < S; j++) {
                alpha[j] = pi[j] * exp((double)phi[j] - (double)mx);
                z += alpha[j];
                double er = exp((double)rw[j] - (double)rmx);
                rw[j] = (float)er;
                rz += er;
            }
            double invz = 1.0 / (z + 1e-30);
            float invrz = (float)(1.0 / rz);

            /* Fused Kalman slot update + readback in ONE pass over L1d-hot M[S][64]! */
            __m256 y0=_mm256_setzero_ps(), y1=_mm256_setzero_ps(), y2=_mm256_setzero_ps(), y3=_mm256_setzero_ps();
            __m256 y4=_mm256_setzero_ps(), y5=_mm256_setzero_ps(), y6=_mm256_setzero_ps(), y7=_mm256_setzero_ps();
            for (int j = 0; j < S; j++) {
                alpha[j] *= invz;
                double pb = P[j] + Qval;
                double kj = (alpha[j] * pb) / (alpha[j] * pb + Rt);
                P[j] = (1.0 - kj) * pb;
                __m256 vk = _mm256_set1_ps((float)kj);
                __m256 vr = _mm256_set1_ps(rw[j] * invrz);
                float *mj = M + (size_t)j * DH;
                __m256 m0 = _mm256_load_ps(mj + 0),  m1 = _mm256_load_ps(mj + 8);
                __m256 m2 = _mm256_load_ps(mj + 16), m3 = _mm256_load_ps(mj + 24);
                __m256 m4 = _mm256_load_ps(mj + 32), m5 = _mm256_load_ps(mj + 40);
                __m256 m6 = _mm256_load_ps(mj + 48), m7 = _mm256_load_ps(mj + 56);
                m0 = _mm256_fmadd_ps(vk, _mm256_sub_ps(v0, m0), m0);
                m1 = _mm256_fmadd_ps(vk, _mm256_sub_ps(v1, m1), m1);
                m2 = _mm256_fmadd_ps(vk, _mm256_sub_ps(v2, m2), m2);
                m3 = _mm256_fmadd_ps(vk, _mm256_sub_ps(v3, m3), m3);
                m4 = _mm256_fmadd_ps(vk, _mm256_sub_ps(v4, m4), m4);
                m5 = _mm256_fmadd_ps(vk, _mm256_sub_ps(v5, m5), m5);
                m6 = _mm256_fmadd_ps(vk, _mm256_sub_ps(v6, m6), m6);
                m7 = _mm256_fmadd_ps(vk, _mm256_sub_ps(v7, m7), m7);
                _mm256_store_ps(mj + 0, m0);  _mm256_store_ps(mj + 8, m1);
                _mm256_store_ps(mj + 16, m2); _mm256_store_ps(mj + 24, m3);
                _mm256_store_ps(mj + 32, m4); _mm256_store_ps(mj + 40, m5);
                _mm256_store_ps(mj + 48, m6); _mm256_store_ps(mj + 56, m7);
                y0 = _mm256_fmadd_ps(vr, m0, y0); y1 = _mm256_fmadd_ps(vr, m1, y1);
                y2 = _mm256_fmadd_ps(vr, m2, y2); y3 = _mm256_fmadd_ps(vr, m3, y3);
                y4 = _mm256_fmadd_ps(vr, m4, y4); y5 = _mm256_fmadd_ps(vr, m5, y5);
                y6 = _mm256_fmadd_ps(vr, m6, y6); y7 = _mm256_fmadd_ps(vr, m7, y7);
            }
            float *yt = y_out + ((size_t)t * H + h) * DH;
            _mm256_storeu_ps(yt + 0, y0);  _mm256_storeu_ps(yt + 8, y1);
            _mm256_storeu_ps(yt + 16, y2); _mm256_storeu_ps(yt + 24, y3);
            _mm256_storeu_ps(yt + 32, y4); _mm256_storeu_ps(yt + 40, y5);
            _mm256_storeu_ps(yt + 48, y6); _mm256_storeu_ps(yt + 56, y7);
        }
    }
    free(M);
}

/* ---------------- 2-thread runner for K5 kernels ---------------- */
typedef struct {
    int core;
    int kid;
    int T;
    int iters;
    const float *q, *k_tm, *v_tm, *k_hm, *v_hm;
    const uint16_t *k_f16, *v_f16;
    const int8_t *k_q8, *v_q8;
    const uint8_t *k_q4, *v_q4;
    const float *ks, *vz, *vs, *ks4, *vz4, *vs4;
    const float *q_nope, *q_rope, *c_kv, *k_rope, *w_uk, *w_uv;
    const float *ck_fp32, *q_full, *q_full_q8, *q_full_q4;
    const uint16_t *ck_f16, *kr_f16;
    const int8_t *c_q8;
    const uint8_t *c_q4;
    const float *cz, *cs, *cz4, *cs4;
    float *out;
    mla_partial_t *part;
    pthread_barrier_t *bar;
    double elapsed;
} k5_arg_t;

static void *k5_worker(void *arg) {
    k5_arg_t *a = (k5_arg_t *)arg;
    pin_core(a->core);
    int c = a->core;
    int T = a->T;
    float *scores_tmp = (a->kid == 1) ? (float *)malloc((size_t)T * sizeof(float)) : NULL;
    pthread_barrier_wait(a->bar);
    double t0 = now_sec();
    for (int it = 0; it < a->iters; it++) {
        switch (a->kid) {
            case 1: kern_gqa_tm_scalar(a->q, a->k_tm, a->v_tm, T, c * 12, (c + 1) * 12, scores_tmp, a->out); break;
            case 2: kern_gqa_tm_avx2(a->q, a->k_tm, a->v_tm, T, c * 12, (c + 1) * 12, a->out); break;
            case 3: kern_gqa_hm_online_fp32(a->q, a->k_hm, a->v_hm, T, c * 3, (c + 1) * 3, a->out); break;
            case 4: kern_gqa_hm_f16c(a->q, a->k_f16, a->v_f16, T, c * 3, (c + 1) * 3, a->out); break;
            case 5: kern_gqa_hm_q8_affine(a->q, a->k_q8, a->ks, a->v_q8, a->vz, a->vs, T, c * 3, (c + 1) * 3, a->out); break;
            case 6: kern_gqa_hm_q4_fwht(a->q, a->k_q4, a->ks4, a->v_q4, a->vz4, a->vs4, T, c * 3, (c + 1) * 3, a->out); break;
            case 7: kern_mla_materialized_avx2(a->q_nope, a->q_rope, a->c_kv, a->k_rope, a->w_uk, a->w_uv, T, c * 12, (c + 1) * 12, a->out); break;
            case 8: kern_mla_absorbed_naive_f16c(a->q_nope, a->q_rope, a->ck_f16, a->w_uk, a->w_uv, T, c * 12, (c + 1) * 12, a->out); break;
            case 9: mla_l1pinned_range(0, a->q_full, a->ck_fp32, NULL, c ? T/2 : 0, c ? T : T/2, a->part); break;
            case 10: mla_l1pinned_range(1, a->q_full, a->ck_f16, NULL, c ? T/2 : 0, c ? T : T/2, a->part); break;
            case 11: mla_l1pinned_range(2, a->q_full_q8, a->c_q8, a->kr_f16, c ? T/2 : 0, c ? T : T/2, a->part); break;
            case 12: mla_l1pinned_range(3, a->q_full_q4, a->c_q4, a->kr_f16, c ? T/2 : 0, c ? T : T/2, a->part); break;
            default: break;
        }
    }
    pthread_barrier_wait(a->bar);
    a->elapsed = now_sec() - t0;
    free(scores_tmp);
    return NULL;
}

/* Quantize per-channel [N_rows, D] -> int8 symmetric-shifted affine (z[d], s[d]) */
static void quantize_q8_per_chan(const float *src, int N, int D, int8_t *dst, float *z, float *s) {
    for (int d = 0; d < D; d++) {
        float mn = 1e30f, mx = -1e30f;
        for (int i = 0; i < N; i++) {
            float v = src[(size_t)i * D + d];
            if (v < mn) mn = v;
            if (v > mx) mx = v;
        }
        float mid = 0.5f * (mx + mn);
        float half = 0.5f * (mx - mn);
        float sc = (half > 1e-8f) ? (half / 127.0f) : 1e-8f;
        z[d] = mid; s[d] = sc;
        float inv = 1.0f / sc;
        for (int i = 0; i < N; i++) {
            int q = (int)lrintf((src[(size_t)i * D + d] - mid) * inv);
            if (q < -127) q = -127;
            if (q > 127) q = 127;
            dst[(size_t)i * D + d] = (int8_t)q;
        }
    }
}

/* Quantize per-channel after FWHT -> split-half 4+4 packed uint8 [0..15] */
static void quantize_q4_fwht_per_chan(const float *src, int N, int D, uint8_t *dst, float *z, float *s) {
    float *rot = (float *)malloc((size_t)N * D * sizeof(float));
    for (int i = 0; i < N; i++) {
        memcpy(rot + (size_t)i * D, src + (size_t)i * D, (size_t)D * sizeof(float));
        fwht_inplace(rot + (size_t)i * D, D);
    }
    for (int d = 0; d < D; d++) {
        float mn = 1e30f, mx = -1e30f;
        for (int i = 0; i < N; i++) {
            float v = rot[(size_t)i * D + d];
            if (v < mn) mn = v;
            if (v > mx) mx = v;
        }
        float sc = (mx - mn > 1e-8f) ? ((mx - mn) / 15.0f) : 1e-8f;
        z[d] = mn; s[d] = sc;
    }
    for (int i = 0; i < N; i++) {
        const float *r = rot + (size_t)i * D;
        uint8_t *o = dst + (size_t)i * (D / 2);
        for (int c = 0; c < D; c += 16) {
            for (int j = 0; j < 8; j++) {
                int qlo = (int)lrintf((r[c + j]     - z[c + j])     / s[c + j]);
                int qhi = (int)lrintf((r[c + j + 8] - z[c + j + 8]) / s[c + j + 8]);
                if (qlo < 0) qlo = 0;
                if (qlo > 15) qlo = 15;
                if (qhi < 0) qhi = 0;
                if (qhi > 15) qhi = 15;
                o[(c >> 1) + j] = (uint8_t)((qhi << 4) | qlo);
            }
        }
    }
    free(rot);
}

static void pack_fp16(const float *src, size_t n, uint16_t *dst) {
    size_t i = 0;
    for (; i + 8 <= n; i += 8) {
        __m256 v = _mm256_loadu_ps(src + i);
        __m128i h = _mm256_cvtps_ph(v, _MM_FROUND_TO_NEAREST_INT);
        _mm_storeu_si128((__m128i *)(dst + i), h);
    }
    for (; i < n; i++) {
        __m128 v = _mm_set_ss(src[i]);
        __m128i h = _mm_cvtps_ph(v, _MM_FROUND_TO_NEAREST_INT);
        dst[i] = (uint16_t)_mm_extract_epi16(h, 0);
    }
}

/* ============================================================================
 * MAIN: Outputs strict JSON to stdout or file path argv[1]
 * ============================================================================ */
int main(int argc, char **argv) {
    const char *out_path = (argc > 1) ? argv[1] : NULL;
    FILE *fp = out_path ? fopen(out_path, "w") : stdout;
    if (!fp) { perror("fopen"); return 1; }

    cpu_set_t allowed;
    if (sched_getaffinity(0, sizeof(allowed), &allowed)) return 1;
    int count = 0;
    for (int i = 0; i < CPU_SETSIZE && count < 2; i++)
        if (CPU_ISSET(i, &allowed)) cpus[count++] = i;
    if (count < 2) { fprintf(stderr, "Two CPUs required\n"); return 1; }
    pin_core(0);
    fprintf(fp, "{\n");

    /* ---------------- PART 0A: HAM-D0 Haswell-EP Hardware Envelope ---------------- */
    fprintf(stderr, "[Stage 0A] Running Haswell-EP HAM-D0 tier probe...\n");
    double fma_1t = bench_peak(0, 1, 8000000u);
    double fma_2t = bench_peak(0, 2, 8000000u);
    double pop_1t = bench_peak(2, 1, 2000u);
    double pop_2t = bench_peak(2, 2, 2000u);

    fprintf(fp, "  \"target_profile\": \"Haswell-EP assumptions, timings on local CPU IDs %d,%d\",\n", cpus[0], cpus[1]);
    fprintf(fp, "  \"host_envelope\": {\n");
    fprintf(fp, "    \"isa\": \"x86-64 Haswell-EP AVX2+FMA3+F16C+POPCNT+PCLMULQDQ\",\n");
    fprintf(fp, "    \"cores\": 2,\n");
    fprintf(fp, "    \"l1d_kib\": 32, \"l2_kib\": 256, \"l3_kib\": 46080,\n");
    fprintf(fp, "    \"peak_fp32_fma_gflops_1t\": %.2f,\n", fma_1t);
    fprintf(fp, "    \"peak_fp32_fma_gflops_2t\": %.2f,\n", fma_2t);
    fprintf(fp, "    \"peak_popcnt64_gtok_s_1t\": %.3f,\n", pop_1t);
    fprintf(fp, "    \"peak_popcnt64_gtok_s_2t\": %.3f,\n", pop_2t);

    /* Streaming BW sweep: 16 KiB .. 128 MiB */
    const size_t sz_list[] = {
        16u*1024u, 32u*1024u, 64u*1024u, 256u*1024u,
        1024u*1024u, 4u*1024u*1024u, 16u*1024u*1024u,
        32u*1024u*1024u, 64u*1024u*1024u, 128u*1024u*1024u
    };
    int nsz = (int)(sizeof(sz_list) / sizeof(sz_list[0]));
    size_t max_b = sz_list[nsz - 1];
    float *buf0 = (float *)alloc_aligned_mmap(max_b, 1);
    float *buf1 = (float *)alloc_aligned_mmap(max_b, 1);
    for (size_t i = 0; i < max_b / sizeof(float); i += 1024) {
        buf0[i] = 1.0f; buf1[i] = 1.0f;
    }

    fprintf(fp, "    \"streaming_tiers\": [\n");
    for (int i = 0; i < nsz; i++) {
        size_t b = sz_list[i];
        double rd_avx2 = bench_stream_1t(0, buf0, b);
        double rd_sse  = bench_stream_1t(1, buf0, b);
        double rd_sca  = bench_stream_1t(2, buf0, b);
        double wr_avx2 = bench_stream_1t(3, buf0, b);
        double wr_nt   = bench_stream_1t(4, buf0, b);
        double rd_2t   = bench_stream_2t(0, buf0, buf1, b);
        double wr_2t   = bench_stream_2t(1, buf0, buf1, b);
        double nt_2t   = bench_stream_2t(2, buf0, buf1, b);
        fprintf(fp, "      {\"kib\": %zu, \"rd_avx2_1t_gbs\": %.2f, \"rd_sse_1t_gbs\": %.2f, "
                    "\"rd_scalar_1t_gbs\": %.2f, \"wr_avx2_1t_gbs\": %.2f, \"wr_nt_1t_gbs\": %.2f, "
                    "\"rd_avx2_2t_gbs\": %.2f, \"wr_avx2_2t_gbs\": %.2f, \"wr_nt_2t_gbs\": %.2f}%s\n",
                b / 1024u, rd_avx2, rd_sse, rd_sca, wr_avx2, wr_nt, rd_2t, wr_2t, nt_2t,
                (i + 1 < nsz) ? "," : "");
    }
    fprintf(fp, "    ],\n");
    free(buf0); free(buf1);

    /* Pointer chase latency: 4 KiB vs 2 MiB THP (dual capacity probe!) */
    const size_t lat_sz[] = {
        16u*1024u, 64u*1024u, 256u*1024u, 1024u*1024u, 2u*1024u*1024u,
        4u*1024u*1024u, 8u*1024u*1024u, 16u*1024u*1024u, 32u*1024u*1024u,
        64u*1024u*1024u, 128u*1024u*1024u
    };
    int nlat = (int)(sizeof(lat_sz) / sizeof(lat_sz[0]));
    fprintf(fp, "    \"random_latency_tiers\": [\n");
    for (int i = 0; i < nlat; i++) {
        double ns_4k = bench_pointer_chase(lat_sz[i], 0, 1);
        double ns_2m = (lat_sz[i] >= 2u * 1024u * 1024u) ? bench_pointer_chase(lat_sz[i], 1, 1) : ns_4k;
        fprintf(fp, "      {\"kib\": %zu, \"lat_4k_ns\": %.2f, \"lat_2m_thp_ns\": %.2f}%s\n",
                lat_sz[i] / 1024u, ns_4k, ns_2m, (i + 1 < nlat) ? "," : "");
    }
    fprintf(fp, "    ],\n");

    /* MLP chains at 128 MiB: 4K vs 2M THP */
    const int chain_list[] = {1, 4, 8, 16, 24};
    fprintf(fp, "    \"mlp_128mib\": [\n");
    for (int i = 0; i < 5; i++) {
        double ns_4k = bench_pointer_chase(128u * 1024u * 1024u, 0, chain_list[i]);
        double ns_2m = bench_pointer_chase(128u * 1024u * 1024u, 1, chain_list[i]);
        fprintf(fp, "      {\"chains\": %d, \"ns_per_load_4k\": %.2f, \"ns_per_load_2m_thp\": %.2f}%s\n",
                chain_list[i], ns_4k, ns_2m, (i + 1 < 5) ? "," : "");
    }
    fprintf(fp, "    ],\n");

    /* KV Append regular vs NT store + readback at 128 MiB */
    const size_t app_sz[] = {64, 128, 256, 512, 1024, 2048, 4096};
    float *app_buf = (float *)alloc_aligned_mmap(128u * 1024u * 1024u, 1);
    float *src_row = (float *)alloc_aligned_mmap(4096u, 0);
    for (int i = 0; i < 1024; i++) src_row[i] = (float)(i + 1) * 0.01f;
    fprintf(fp, "    \"kv_append_policy\": [\n");
    for (int i = 0; i < 7; i++) {
        size_t rb = app_sz[i];
        size_t rf = rb / sizeof(float);
        size_t nslots = (64u * 1024u * 1024u) / rb;
        if (nslots > 8192u) nslots = 8192u;
        double reg_s[5], nt_s[5], rb_reg[5], rb_nt[5];
        for (int s = 0; s < 5; s++) {
            double t0 = now_sec();
            for (size_t k = 0; k < nslots; k++) {
                float *dst = app_buf + k * rf;
                for (size_t j = 0; j < rf; j += 8) _mm256_store_ps(dst + j, _mm256_load_ps(src_row + j));
            }
            reg_s[s] = ((now_sec() - t0) * 1e9) / (double)nslots;
            /* readback after regular */
            float acc = 0.0f;
            t0 = now_sec();
            for (size_t k = 0; k < nslots; k++) acc += stream_read_avx2(app_buf + k * rf, rf < 32 ? 32 : rf);
            rb_reg[s] = ((now_sec() - t0) * 1e9) / (double)nslots;
            g_sink_f += acc;

            t0 = now_sec();
            for (size_t k = 0; k < nslots; k++) {
                float *dst = app_buf + k * rf;
                for (size_t j = 0; j < rf; j += 8) _mm256_stream_ps(dst + j, _mm256_load_ps(src_row + j));
            }
            _mm_sfence();
            nt_s[s] = ((now_sec() - t0) * 1e9) / (double)nslots;
            acc = 0.0f;
            t0 = now_sec();
            for (size_t k = 0; k < nslots; k++) acc += stream_read_avx2(app_buf + k * rf, rf < 32 ? 32 : rf);
            rb_nt[s] = ((now_sec() - t0) * 1e9) / (double)nslots;
            g_sink_f += acc;
        }
        fprintf(fp, "      {\"row_bytes\": %zu, \"regular_ns\": %.1f, \"nt_ns\": %.1f, "
                    "\"readback_after_reg_ns\": %.1f, \"readback_after_nt_ns\": %.1f}%s\n",
                rb, median_d(reg_s, 5), median_d(nt_s, 5), median_d(rb_reg, 5), median_d(rb_nt, 5),
                (i + 1 < 7) ? "," : "");
    }
    fprintf(fp, "    ]\n  },\n");
    free(app_buf); free(src_row);

    /* ---------------- PART 0B: K5 600M-Class Layer KV Decode Microbench ---------------- */
    fprintf(stderr, "[Stage 0B] Running K5 600M-class KV Hardware x Math decode sweep...\n");
    const int T_list[] = {512, 2048, 4096, 16384, 32768, 65536};
    const int nT = 6;
    const int TMAX = 65536;
    uint64_t rng = 0xBC10CAFE20261225ULL;

    /* Allocate 2 MiB THP slabs for full TMAX=65536 (total ~720 MiB, comfortably inside 7.8 GiB!) */
    float *q_gqa  = (float *)alloc_aligned_mmap(K5_H * K5_DH * sizeof(float), 0);
    float *k_tm   = (float *)alloc_aligned_mmap((size_t)TMAX * K5_HKV * K5_DH * sizeof(float), 1);
    float *v_tm   = (float *)alloc_aligned_mmap((size_t)TMAX * K5_HKV * K5_DH * sizeof(float), 1);
    float *k_hm   = (float *)alloc_aligned_mmap((size_t)K5_HKV * TMAX * K5_DH * sizeof(float), 1);
    float *v_hm   = (float *)alloc_aligned_mmap((size_t)K5_HKV * TMAX * K5_DH * sizeof(float), 1);
    uint16_t *k_f16 = (uint16_t *)alloc_aligned_mmap((size_t)K5_HKV * TMAX * K5_DH * sizeof(uint16_t), 1);
    uint16_t *v_f16 = (uint16_t *)alloc_aligned_mmap((size_t)K5_HKV * TMAX * K5_DH * sizeof(uint16_t), 1);
    int8_t *k_q8  = (int8_t *)alloc_aligned_mmap((size_t)K5_HKV * TMAX * K5_DH, 1);
    int8_t *v_q8  = (int8_t *)alloc_aligned_mmap((size_t)K5_HKV * TMAX * K5_DH, 1);
    uint8_t *k_q4 = (uint8_t *)alloc_aligned_mmap((size_t)K5_HKV * TMAX * (K5_DH / 2), 1);
    uint8_t *v_q4 = (uint8_t *)alloc_aligned_mmap((size_t)K5_HKV * TMAX * (K5_DH / 2), 1);
    float *kz = (float *)alloc_aligned_mmap(K5_HKV * K5_DH * sizeof(float), 0);
    float *ks = (float *)alloc_aligned_mmap(K5_HKV * K5_DH * sizeof(float), 0);
    float *vz = (float *)alloc_aligned_mmap(K5_HKV * K5_DH * sizeof(float), 0);
    float *vs = (float *)alloc_aligned_mmap(K5_HKV * K5_DH * sizeof(float), 0);
    float *kz4 = (float *)alloc_aligned_mmap(K5_HKV * K5_DH * sizeof(float), 0);
    float *ks4 = (float *)alloc_aligned_mmap(K5_HKV * K5_DH * sizeof(float), 0);
    float *vz4 = (float *)alloc_aligned_mmap(K5_HKV * K5_DH * sizeof(float), 0);
    float *vs4 = (float *)alloc_aligned_mmap(K5_HKV * K5_DH * sizeof(float), 0);

    /* MLA buffers */
    float *q_nope = (float *)alloc_aligned_mmap(K5_H * K5_DH * sizeof(float), 0);
    float *q_rope = (float *)alloc_aligned_mmap(K5_H * K5_DR * sizeof(float), 0);
    float *w_uk   = (float *)alloc_aligned_mmap(K5_H * K5_DH * K5_DC * sizeof(float), 0);
    float *w_uv   = (float *)alloc_aligned_mmap(K5_H * K5_DH * K5_DC * sizeof(float), 0);
    float *c_kv   = (float *)alloc_aligned_mmap((size_t)TMAX * K5_DC * sizeof(float), 1);
    float *k_rope = (float *)alloc_aligned_mmap((size_t)TMAX * K5_DR * sizeof(float), 1);
    float *ck_fp32 = (float *)alloc_aligned_mmap((size_t)TMAX * K5_DMLA * sizeof(float), 1);
    uint16_t *ck_f16 = (uint16_t *)alloc_aligned_mmap((size_t)TMAX * K5_DMLA * sizeof(uint16_t), 1);
    uint16_t *kr_f16 = (uint16_t *)alloc_aligned_mmap((size_t)TMAX * K5_DR * sizeof(uint16_t), 1);
    int8_t *c_q8  = (int8_t *)alloc_aligned_mmap((size_t)TMAX * K5_DC, 1);
    uint8_t *c_q4 = (uint8_t *)alloc_aligned_mmap((size_t)TMAX * (K5_DC / 2), 1);
    float *cz = (float *)alloc_aligned_mmap(K5_DC * sizeof(float), 0);
    float *cs = (float *)alloc_aligned_mmap(K5_DC * sizeof(float), 0);
    float *cz4 = (float *)alloc_aligned_mmap(K5_DC * sizeof(float), 0);
    float *cs4 = (float *)alloc_aligned_mmap(K5_DC * sizeof(float), 0);
    uint64_t *simhash = (uint64_t *)alloc_aligned_mmap((size_t)(TMAX / 16) * sizeof(uint64_t), 0);

    /* Populate realistic heavy-tailed channel distributions (outlier channels 6x + sink tokens 4x) */
    for (int i = 0; i < K5_H * K5_DH; i++) { q_gqa[i] = rand_normal(&rng) * 0.5f; q_nope[i] = rand_normal(&rng) * 0.5f; }
    for (int i = 0; i < K5_H * K5_DR; i++) q_rope[i] = rand_normal(&rng) * 0.5f;
    for (int i = 0; i < K5_H * K5_DH * K5_DC; i++) {
        w_uk[i] = rand_normal(&rng) * (1.0f / sqrtf((float)K5_DC));
        w_uv[i] = rand_normal(&rng) * (1.0f / sqrtf((float)K5_DC));
    }
    /* Channel scales with 2 heavy-tail outlier channels per head (matching real LLM KV!) */
    float ch_scale[K5_DC];
    for (int c = 0; c < K5_DC; c++) ch_scale[c] = ((c % 32) == 0) ? 4.5f : (((c % 16) == 7) ? 2.5f : 0.7f);
    for (int g = 0; g < K5_HKV; g++) {
        for (int t = 0; t < TMAX; t++) {
            float tok_mult = (t < 4) ? 2.2f : 1.0f;
            float *kh = k_hm + ((size_t)g * TMAX + t) * K5_DH;
            float *vh = v_hm + ((size_t)g * TMAX + t) * K5_DH;
            float *kt = k_tm + ((size_t)t * K5_HKV + g) * K5_DH;
            float *vt = v_tm + ((size_t)t * K5_HKV + g) * K5_DH;
            for (int d = 0; d < K5_DH; d++) {
                float kv = rand_normal(&rng) * ch_scale[d] * tok_mult;
                float vv = rand_normal(&rng) * (d == 0 ? 3.5f : 0.65f);
                kh[d] = kv; kt[d] = kv;
                vh[d] = vv; vt[d] = vv;
            }
        }
        pack_fp16(k_hm + (size_t)g * TMAX * K5_DH, (size_t)TMAX * K5_DH, k_f16 + (size_t)g * TMAX * K5_DH);
        pack_fp16(v_hm + (size_t)g * TMAX * K5_DH, (size_t)TMAX * K5_DH, v_f16 + (size_t)g * TMAX * K5_DH);
        quantize_q8_per_chan(k_hm + (size_t)g * TMAX * K5_DH, TMAX, K5_DH,
                             k_q8 + (size_t)g * TMAX * K5_DH, kz + g * K5_DH, ks + g * K5_DH);
        quantize_q8_per_chan(v_hm + (size_t)g * TMAX * K5_DH, TMAX, K5_DH,
                             v_q8 + (size_t)g * TMAX * K5_DH, vz + g * K5_DH, vs + g * K5_DH);
        quantize_q4_fwht_per_chan(k_hm + (size_t)g * TMAX * K5_DH, TMAX, K5_DH,
                                  k_q4 + (size_t)g * TMAX * (K5_DH / 2), kz4 + g * K5_DH, ks4 + g * K5_DH);
        quantize_q4_fwht_per_chan(v_hm + (size_t)g * TMAX * K5_DH, TMAX, K5_DH,
                                  v_q4 + (size_t)g * TMAX * (K5_DH / 2), vz4 + g * K5_DH, vs4 + g * K5_DH);
    }
    /* MLA latent population */
    for (int t = 0; t < TMAX; t++) {
        float tok_mult = (t < 4) ? 2.2f : 1.0f;
        float *ct = c_kv + (size_t)t * K5_DC;
        float *rt = k_rope + (size_t)t * K5_DR;
        float *ck = ck_fp32 + (size_t)t * K5_DMLA;
        for (int c = 0; c < K5_DC; c++) { ct[c] = rand_normal(&rng) * ch_scale[c] * tok_mult; ck[c] = ct[c]; }
        for (int r = 0; r < K5_DR; r++) { rt[r] = rand_normal(&rng) * 0.8f; ck[K5_DC + r] = rt[r]; }
    }
    pack_fp16(ck_fp32, (size_t)TMAX * K5_DMLA, ck_f16);
    pack_fp16(k_rope, (size_t)TMAX * K5_DR, kr_f16);
    quantize_q8_per_chan(c_kv, TMAX, K5_DC, c_q8, cz, cs);
    quantize_q4_fwht_per_chan(c_kv, TMAX, K5_DC, c_q4, cz4, cs4);

    /* Precompute 64-bit SimHash page landmarks (sign of first 64 dims of page mean) */
    for (int p = 0; p < TMAX / 16; p++) {
        uint64_t code = 0;
        for (int b = 0; b < 64; b++) {
            float acc = 0.0f;
            for (int ti = 0; ti < 16; ti++) acc += c_kv[(size_t)(p * 16 + ti) * K5_DC + b];
            if (acc >= 0.0f) code |= (1ULL << b);
        }
        simhash[p] = code;
    }

    /* Precompute absorbed queries for FP32/F16C, Q8 affine-fold, Q4+FWHT affine-fold */
    float *q_full    = (float *)alloc_aligned_mmap(K5_H * K5_DMLA * sizeof(float), 0);
    float *q_full_q8 = (float *)alloc_aligned_mmap(K5_H * K5_DMLA * sizeof(float), 0);
    float *q_full_q4 = (float *)alloc_aligned_mmap(K5_H * K5_DMLA * sizeof(float), 0);
    mla_absorb_queries(q_nope, q_rope, w_uk, 0, K5_H, q_full);
    for (int h = 0; h < K5_H; h++) {
        const float *qf = q_full + (size_t)h * K5_DMLA;
        float *qq8 = q_full_q8 + (size_t)h * K5_DMLA;
        float *qq4 = q_full_q4 + (size_t)h * K5_DMLA;
        for (int c = 0; c < K5_DC; c++) qq8[c] = qf[c] * cs[c];
        for (int r = 0; r < K5_DR; r++) qq8[K5_DC + r] = qf[K5_DC + r];
        memcpy(qq4, qf, K5_DC * sizeof(float));
        fwht_inplace(qq4, K5_DC);
        for (int c = 0; c < K5_DC; c++) qq4[c] *= cs4[c];
        for (int r = 0; r < K5_DR; r++) qq4[K5_DC + r] = qf[K5_DC + r];
    }
    uint64_t q_hash = 0;
    for (int b = 0; b < 64; b++) {
        float acc = 0.0f;
        for (int h = 0; h < K5_H; h++) acc += q_full[(size_t)h * K5_DMLA + b];
        if (acc >= 0.0f) q_hash |= (1ULL << b);
    }

    /* Verify exact numerical fidelity at T=2048 against FP64 reference! */
    const int TV = 2048;
    double *ref_gqa = (double *)malloc(K5_H * K5_DH * sizeof(double));
    double *ref_mla = (double *)malloc(K5_H * K5_DH * sizeof(double));
    float *out_buf  = (float *)alloc_aligned_mmap(K5_H * K5_DH * sizeof(float), 0);
    float *sc_tmp   = (float *)malloc((size_t)TMAX * sizeof(float));
    ref_gqa_fp64(q_gqa, k_hm, v_hm, TV, ref_gqa);
    ref_mla_fp64(q_nope, q_rope, c_kv, k_rope, w_uk, w_uv, TV, ref_mla);

    /* Measure accuracy of each kernel at T=2048 */
    double acc_l2[17], acc_cos[17];
    memset(acc_l2, 0, sizeof(acc_l2)); memset(acc_cos, 0, sizeof(acc_cos));
    kern_gqa_tm_scalar(q_gqa, k_tm, v_tm, TV, 0, K5_H, sc_tmp, out_buf);
    eval_error(out_buf, ref_gqa, K5_H * K5_DH, &acc_l2[1], &acc_cos[1]);
    kern_gqa_tm_avx2(q_gqa, k_tm, v_tm, TV, 0, K5_H, out_buf);
    eval_error(out_buf, ref_gqa, K5_H * K5_DH, &acc_l2[2], &acc_cos[2]);
    kern_gqa_hm_online_fp32(q_gqa, k_hm, v_hm, TV, 0, K5_HKV, out_buf);
    eval_error(out_buf, ref_gqa, K5_H * K5_DH, &acc_l2[3], &acc_cos[3]);
    kern_gqa_hm_f16c(q_gqa, k_f16, v_f16, TV, 0, K5_HKV, out_buf);
    eval_error(out_buf, ref_gqa, K5_H * K5_DH, &acc_l2[4], &acc_cos[4]);
    kern_gqa_hm_q8_affine(q_gqa, k_q8, ks, v_q8, vz, vs, TV, 0, K5_HKV, out_buf);
    eval_error(out_buf, ref_gqa, K5_H * K5_DH, &acc_l2[5], &acc_cos[5]);
    kern_gqa_hm_q4_fwht(q_gqa, k_q4, ks4, v_q4, vz4, vs4, TV, 0, K5_HKV, out_buf);
    eval_error(out_buf, ref_gqa, K5_H * K5_DH, &acc_l2[6], &acc_cos[6]);

    kern_mla_materialized_avx2(q_nope, q_rope, c_kv, k_rope, w_uk, w_uv, TV, 0, K5_H, out_buf);
    eval_error(out_buf, ref_mla, K5_H * K5_DH, &acc_l2[7], &acc_cos[7]);
    kern_mla_absorbed_naive_f16c(q_nope, q_rope, ck_f16, w_uk, w_uv, TV, 0, K5_H, out_buf);
    eval_error(out_buf, ref_mla, K5_H * K5_DH, &acc_l2[8], &acc_cos[8]);
    mla_partial_t mp0, mp1;
    mla_l1pinned_range(0, q_full, ck_fp32, NULL, 0, TV/2, &mp0);
    mla_l1pinned_range(0, q_full, ck_fp32, NULL, TV/2, TV, &mp1);
    mla_finalize_merge(&mp0, &mp1, NULL, NULL, 0, w_uv, out_buf);
    eval_error(out_buf, ref_mla, K5_H * K5_DH, &acc_l2[9], &acc_cos[9]);
    mla_l1pinned_range(1, q_full, ck_f16, NULL, 0, TV/2, &mp0);
    mla_l1pinned_range(1, q_full, ck_f16, NULL, TV/2, TV, &mp1);
    mla_finalize_merge(&mp0, &mp1, NULL, NULL, 0, w_uv, out_buf);
    eval_error(out_buf, ref_mla, K5_H * K5_DH, &acc_l2[10], &acc_cos[10]);
    mla_l1pinned_range(2, q_full_q8, c_q8, kr_f16, 0, TV/2, &mp0);
    mla_l1pinned_range(2, q_full_q8, c_q8, kr_f16, TV/2, TV, &mp1);
    mla_finalize_merge(&mp0, &mp1, cz, cs, 0, w_uv, out_buf);
    eval_error(out_buf, ref_mla, K5_H * K5_DH, &acc_l2[11], &acc_cos[11]);
    mla_l1pinned_range(3, q_full_q4, c_q4, kr_f16, 0, TV/2, &mp0);
    mla_l1pinned_range(3, q_full_q4, c_q4, kr_f16, TV/2, TV, &mp1);
    mla_finalize_merge(&mp0, &mp1, cz4, cs4, 1, w_uv, out_buf);
    eval_error(out_buf, ref_mla, K5_H * K5_DH, &acc_l2[12], &acc_cos[12]);

    /* Verify MLA_Absorbed_L1Pinned_FP32 algebraic exactness vs MLA_Materialized_FP64! */
    fprintf(stderr, "  [Exactness Check T=2048] GQA_HM_FP32 relL2=%.2e, MLA_Abs_L1_FP32 relL2=%.2e, "
                    "MLA_Abs_F16C relL2=%.2e, MLA_Abs_Q8 relL2=%.2e, MLA_Abs_Q4FWHT relL2=%.2e\n",
            acc_l2[3], acc_l2[9], acc_l2[10], acc_l2[11], acc_l2[12]);

    /* Timed K5 sweep across T in {512, 2048, 4096, 16384, 32768, 65536} on 2 cores! */
    const char *knames[17] = {
        "",
        "GQA_TokenMajor_Scalar_FP32",
        "GQA_TokenMajor_AVX2_FP32",
        "GQA_HeadMajor_AVX2_Online_FP32",
        "GQA_HeadMajor_F16C_FP16",
        "GQA_HeadMajor_Q8_AffineFold",
        "GQA_HeadMajor_Q4_FWHT_AffineFold",
        "MLA_Materialized_AVX2_FP32",
        "MLA_Absorbed_NaiveLoop_F16C",
        "MLA_Absorbed_L1Pinned_FP32",
        "MLA_Absorbed_L1Pinned_F16C",
        "MLA_Absorbed_L1Pinned_Q8_Affine",
        "MLA_Absorbed_L1Pinned_Q4_FWHT",
        "MTLA_s2_Absorbed_L1Pinned_F16C",
        "MTLA_s2_Absorbed_L1Pinned_Q8",
        "MTLA_s4_Absorbed_L1Pinned_Q8",
        "Tiered_L2SinkWin_L3Popcnt_ColdQ8"
    };
    const int bytes_per_tok[17] = {
        0, 3072, 3072, 3072, 1536, 768, 384,
        1152, 576, 1152, 576, 320, 192,
        288, 160, 80, 328
    };

    pthread_barrier_t bar2;
    pthread_barrier_init(&bar2, NULL, 2);

    fprintf(fp, "  \"k5_decode_600m_layer\": {\n");
    fprintf(fp, "    \"geometry\": {\"H\": %d, \"H_kv\": %d, \"d_h\": %d, \"d_c\": %d, \"d_r\": %d},\n",
            K5_H, K5_HKV, K5_DH, K5_DC, K5_DR);
    fprintf(fp, "    \"accuracy_T2048_vs_fp64\": {\n");
    for (int kid = 1; kid <= 12; kid++) {
        fprintf(fp, "      \"%s\": {\"rel_l2\": %.6e, \"cos_sim\": %.8f}%s\n",
                knames[kid], acc_l2[kid], acc_cos[kid], (kid < 12) ? "," : "");
    }
    fprintf(fp, "    },\n");

    fprintf(fp, "    \"rows\": [\n");
    int first_row = 1;
    for (int ti = 0; ti < nT; ti++) {
        int T = T_list[ti];
        fprintf(stderr, "  [K5] Sweeping T=%d...\n", T);
        for (int kid = 1; kid <= 16; kid++) {
            /* Skip ultra-slow materialized MLA above T=4096 to keep runtime crisp */
            if (kid == 7 && T > 4096) continue;
            int eff_T = T;
            int run_kid = kid;
            if (kid == 13) { eff_T = T / 2; run_kid = 10; }
            else if (kid == 14) { eff_T = T / 2; run_kid = 11; }
            else if (kid == 15) { eff_T = T / 4; run_kid = 11; }

            int iters = (T <= 512) ? 64 : (T <= 2048) ? 24 : (T <= 4096) ? 12 : (T <= 16384) ? 5 : 3;
            if (kid == 7) iters = (T <= 512) ? 3 : 1;
            if (kid == 1 && T >= 32768) iters = 1;
            if (kid == 8 && T >= 32768) iters = 1;

            double samples_us[5];
            int hits_chk = eff_T;
            for (int s = 0; s < 5; s++) {
                if (kid == 16) {
                    /* Tiered L2 Sink+Win + L3 POPCNT64 + Cold Q8 (keep 32 pages = 512 cold toks) */
                    double t0 = now_sec();
                    for (int it = 0; it < iters; it++) {
                        kern_tiered_popcnt_coldq8(q_full, q_full_q8, ck_fp32, c_q8, kr_f16,
                                                  simhash, q_hash, cz, cs, w_uv, T, 32, out_buf, &hits_chk);
                    }
                    samples_us[s] = ((now_sec() - t0) * 1e6) / (double)iters;
                } else {
                    k5_arg_t a0, a1;
                    memset(&a0, 0, sizeof(a0));
                    a0.kid = run_kid; a0.T = eff_T; a0.iters = iters;
                    a0.q = q_gqa; a0.k_tm = k_tm; a0.v_tm = v_tm; a0.k_hm = k_hm; a0.v_hm = v_hm;
                    a0.k_f16 = k_f16; a0.v_f16 = v_f16; a0.k_q8 = k_q8; a0.v_q8 = v_q8;
                    a0.k_q4 = k_q4; a0.v_q4 = v_q4; a0.ks = ks; a0.vz = vz; a0.vs = vs;
                    a0.ks4 = ks4; a0.vz4 = vz4; a0.vs4 = vs4;
                    a0.q_nope = q_nope; a0.q_rope = q_rope; a0.c_kv = c_kv; a0.k_rope = k_rope;
                    a0.w_uk = w_uk; a0.w_uv = w_uv; a0.ck_fp32 = ck_fp32; a0.ck_f16 = ck_f16;
                    a0.kr_f16 = kr_f16; a0.c_q8 = c_q8; a0.c_q4 = c_q4;
                    a0.q_full = q_full; a0.q_full_q8 = q_full_q8; a0.q_full_q4 = q_full_q4;
                    a0.cz = cz; a0.cs = cs; a0.cz4 = cz4; a0.cs4 = cs4;
                    a0.out = out_buf; a0.bar = &bar2;
                    a1 = a0;
                    a0.core = 0; a0.part = &mp0;
                    a1.core = 1; a1.part = &mp1;

                    /* Include two-step runtime query absorption & value projection overhead for L1Pinned! */
                    double t_pre = 0.0;
                    if (run_kid >= 9 && run_kid <= 12) {
                        double tp0 = now_sec();
                        for (int it = 0; it < iters; it++) {
                            mla_absorb_queries(q_nope, q_rope, w_uk, 0, K5_H, q_full);
                        }
                        t_pre += now_sec() - tp0;
                    }
                    pthread_t th;
                    if (pthread_create(&th, NULL, k5_worker, &a1)) exit(1);
                    k5_worker(&a0);
                    pthread_join(th, NULL);
                    double dt = (a0.elapsed > a1.elapsed) ? a0.elapsed : a1.elapsed;
                    if (run_kid >= 9 && run_kid <= 12) {
                        double tp0 = now_sec();
                        for (int it = 0; it < iters; it++) {
                            mla_finalize_merge(&mp0, &mp1,
                                               (run_kid == 11) ? cz : (run_kid == 12 ? cz4 : NULL),
                                               (run_kid == 11) ? cs : (run_kid == 12 ? cs4 : NULL),
                                               (run_kid == 12), w_uv, out_buf);
                        }
                        t_pre += now_sec() - tp0;
                    }
                    samples_us[s] = ((dt + t_pre) * 1e6) / (double)iters;
                }
            }
            double med_us = median_d(samples_us, 5);
            double layer_kb = ((double)bytes_per_tok[kid] * (double)T) / 1024.0;
            if (kid == 16) layer_kb = (272.0 * 1152 + (T - 272) * 320.5) / 1024.0;
            /* Modeled KV payload bytes (excludes metadata and extra passes) */
            double read_bytes = (kid == 16)
                ? (double)(272 * 1152 + ((T - 272) / 16) * 8 + (hits_chk > 272 ? (hits_chk - 272) * 320 : 0))
                : ((kid == 8) ? (double)K5_H * (double)bytes_per_tok[kid] * (double)T
                              : (double)bytes_per_tok[kid] * (double)T);
            double eff_gbs = read_bytes / (med_us * 1e3);
            /* 24-layer pure-attention KV time projection (ms/tok) */
            double ms_24l = (med_us * 24.0) / 1000.0;
            if (!first_row) fprintf(fp, ",\n");
            first_row = 0;
            fprintf(fp, "      {\"T\": %d, \"kernel\": \"%s\", \"bytes_per_tok\": %.6f, "
                        "\"layer_kv_kib\": %.2f, \"threads\": %d, \"us_per_layer\": %.2f, "
                        "\"eff_bw_gbs\": %.2f, \"kv_only_24l_ms\": %.3f}",
                    T, knames[kid], layer_kb * 1024.0 / T, layer_kb, kid == 16 ? 1 : 2, med_us, eff_gbs, ms_24l);
        }
    }
    fprintf(fp, "\n    ]\n  },\n");
    pthread_barrier_destroy(&bar2);

    /* ---------------- PART 0C: K2.1 MPK Kalman-Slot AVX2 vs Scalar FP64 ---------------- */
    fprintf(stderr, "[Stage 0C] Running K2.1 MPK Kalman-Slot Scalar FP64 vs AVX2 FP32...\n");
    const int S_list[] = {16, 32, 64, 128};
    const int MPK_T = 256, MPK_H = 4, MPK_DH = 64;
    float *mq = (float *)alloc_aligned_mmap((size_t)MPK_T * MPK_H * MPK_DH * sizeof(float), 0);
    float *mk = (float *)alloc_aligned_mmap((size_t)MPK_T * MPK_H * MPK_DH * sizeof(float), 0);
    float *mv = (float *)alloc_aligned_mmap((size_t)MPK_T * MPK_H * MPK_DH * sizeof(float), 0);
    float *mr = (float *)alloc_aligned_mmap((size_t)MPK_T * MPK_H * sizeof(float), 0);
    float *y_sca = (float *)alloc_aligned_mmap((size_t)MPK_T * MPK_H * MPK_DH * sizeof(float), 0);
    float *y_avx = (float *)alloc_aligned_mmap((size_t)MPK_T * MPK_H * MPK_DH * sizeof(float), 0);
    float mqn[4] = {0.018f, 0.018f, 0.018f, 0.018f};
    float mp0v[4] = {1.0f, 1.0f, 1.0f, 1.0f};
    for (int i = 0; i < MPK_T * MPK_H * MPK_DH; i++) {
        mq[i] = rand_normal(&rng) * 0.5f; mk[i] = rand_normal(&rng) * 0.5f; mv[i] = rand_normal(&rng) * 0.5f;
    }
    for (int i = 0; i < MPK_T * MPK_H; i++) mr[i] = 0.25f + 0.5f * fabsf(rand_uniform(&rng));

    fprintf(fp, "  \"k2_mpk_vectorization\": [\n");
    for (int si = 0; si < 4; si++) {
        int S = S_list[si];
        float *mu = (float *)alloc_aligned_mmap((size_t)MPK_H * S * MPK_DH * sizeof(float), 0);
        float *ma = (float *)alloc_aligned_mmap((size_t)MPK_H * S * S * sizeof(float), 0);
        for (int i = 0; i < MPK_H * S * MPK_DH; i++) mu[i] = rand_normal(&rng) * 0.5f;
        for (int h = 0; h < MPK_H; h++) {
            for (int i = 0; i < S; i++) {
                float sum = 0.0f;
                for (int j = 0; j < S; j++) {
                    float e = expf((i == j) ? 3.0f : 0.0f);
                    ma[(h * S + i) * S + j] = e;
                    sum += e;
                }
                for (int j = 0; j < S; j++) ma[(h * S + i) * S + j] /= sum;
            }
        }
        int iters = (S <= 32) ? 20 : 8;
        double s_sca[5], s_avx[5], s_uni[5];
        for (int s = 0; s < 5; s++) {
            double t0 = now_sec();
            for (int it = 0; it < iters; it++)
                mpk_forward_scalar_fp64(mq, mk, mv, mr, mu, ma, mqn, mp0v, MPK_T, MPK_H, S, MPK_DH, y_sca);
            s_sca[s] = ((now_sec() - t0) * 1e3) / (double)iters;

            t0 = now_sec();
            for (int it = 0; it < iters; it++)
                mpk_forward_avx2_fp32(mq, mk, mv, mr, mu, ma, mqn, mp0v, MPK_T, MPK_H, S, MPK_DH, 0, y_avx);
            s_avx[s] = ((now_sec() - t0) * 1e3) / (double)iters;

            t0 = now_sec();
            for (int it = 0; it < iters; it++)
                mpk_forward_avx2_fp32(mq, mk, mv, mr, mu, ma, mqn, mp0v, MPK_T, MPK_H, S, MPK_DH, 1, y_avx);
            s_uni[s] = ((now_sec() - t0) * 1e3) / (double)iters;
        }
        /* Accuracy check: learned-chain AVX2 vs scalar FP64 */
        mpk_forward_scalar_fp64(mq, mk, mv, mr, mu, ma, mqn, mp0v, MPK_T, MPK_H, S, MPK_DH, y_sca);
        mpk_forward_avx2_fp32(mq, mk, mv, mr, mu, ma, mqn, mp0v, MPK_T, MPK_H, S, MPK_DH, 0, y_avx);
        double e2 = 0.0, r2 = 0.0;
        for (int i = 0; i < MPK_T * MPK_H * MPK_DH; i++) {
            double d = (double)y_avx[i] - (double)y_sca[i];
            e2 += d * d; r2 += (double)y_sca[i] * (double)y_sca[i];
        }
        double rel = sqrt(e2 / (r2 + 1e-30));
        double ms_sca = median_d(s_sca, 5), ms_avx = median_d(s_avx, 5), ms_uni = median_d(s_uni, 5);
        double state_kib = (double)(MPK_H * S * (MPK_DH + 2) * 4) / 1024.0;
        fprintf(fp, "    {\"slots\": %d, \"state_kib_fp32\": %.2f, \"scalar_fp64_ms\": %.3f, "
                    "\"avx2_fp32_chain_ms\": %.3f, \"avx2_fp32_uniform_ms\": %.3f, "
                    "\"speedup_chain\": %.2f, \"speedup_uniform\": %.2f, \"rel_l2_vs_fp64\": %.3e}%s\n",
                S, state_kib, ms_sca, ms_avx, ms_uni, ms_sca / ms_avx, ms_sca / ms_uni, rel,
                (si + 1 < 4) ? "," : "");
        free(mu); free(ma);
    }
    fprintf(fp, "  ],\n");

    fprintf(fp, "  \"process_vmhwm_kib\": %zu\n}\n", read_vmhwm_kb());
    if (ferror(fp) || (out_path ? fclose(fp) : fflush(fp))) return 1;

    free(q_gqa); free(k_tm); free(v_tm); free(k_hm); free(v_hm);
    free(k_f16); free(v_f16); free(k_q8); free(v_q8); free(k_q4); free(v_q4);
    free(kz); free(ks); free(vz); free(vs); free(kz4); free(ks4); free(vz4); free(vs4);
    free(q_nope); free(q_rope); free(w_uk); free(w_uv); free(c_kv); free(k_rope);
    free(ck_fp32); free(ck_f16); free(kr_f16); free(c_q8); free(c_q4);
    free(cz); free(cs); free(cz4); free(cs4); free(simhash);
    free(q_full); free(q_full_q8); free(q_full_q4);
    free(ref_gqa); free(ref_mla); free(out_buf); free(sc_tmp);
    free(mq); free(mk); free(mv); free(mr); free(y_sca); free(y_avx);
    return 0;
}
