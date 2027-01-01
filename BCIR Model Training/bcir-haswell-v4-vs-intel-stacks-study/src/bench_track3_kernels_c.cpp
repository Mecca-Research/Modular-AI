/*===- bench_track3_kernels_c.cpp - Track 3 Direct C/C++ Microkernel Roofline v3 ===
 * Pure C/C++ microbenchmark harness (ZERO Python in the loop) comparing BCIR
 * Haswell-EP v3 AVX2+FMA+F16C kernels (KERN_0, KERN_8, KERN_13..20) directly against:
 *   - Standalone Intel oneMKL 2026.0.3 (cblas_sgemm, cblas_sgemv, VML vmsExp/vdExp)
 *   - Standalone oneDNN v3.15 (dnnl::matmul, dnnl::softmax_forward/backward,
 *     dnnl::graph fused SDPA)
 * Measures raw C call latency (median ms/us), GFLOP/s & % of Haswell-EP
 * 147.2 GFLOP/s (2T) / 73.6 GFLOP/s (1T) FP32 FMA peak, 1T->2T scaling,
 * 1T==2T bit-exactness (exact uint32 bit diffs), O(T^2) workspace bytes,
 * sharp-attention subnormal stability, KERN_19 Q8_0 / fused SwiGLU GEMV,
 * KERN_20 prepacked GEMM + fused dW+gnorm, 2 MiB THP vs 4 KiB page ablation,
 * and lock-free Dekker spin-barrier latency.
 *===------------------------------------------------------------------------===*/
#define _POSIX_C_SOURCE 200809L
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

extern "C" {
#include "bcir_asm_avx2.h"
#include "bcir_tensor.h"
}

#include <mkl.h>
#include <mkl_cblas.h>
#include <mkl_vml.h>

#include "oneapi/dnnl/dnnl.hpp"
#include "oneapi/dnnl/dnnl_graph.hpp"

#include <omp.h>
#include <sys/mman.h>
#include <sys/resource.h>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <string>
#include <vector>
#include <time.h>

static double now_ms() {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1000.0 + (double)ts.tv_nsec * 1e-6;
}

static double peak_rss_mib() {
    struct rusage ru;
    getrusage(RUSAGE_SELF, &ru);
    return (double)ru.ru_maxrss / 1024.0;
}

static double read_anon_hugepages_mib() {
    FILE *fp = fopen("/proc/self/smaps_rollup", "r");
    if (!fp) return -1.0;
    char line[256];
    double kb = 0.0;
    while (fgets(line, sizeof(line), fp)) {
        if (strncmp(line, "AnonHugePages:", 14) == 0) {
            sscanf(line + 14, "%lf", &kb);
            break;
        }
    }
    fclose(fp);
    return kb / 1024.0;
}

struct ThpBuf {
    void *raw = nullptr;
    size_t bytes = 0;
    int thp_ok = 0;
    explicit ThpBuf(size_t n_bytes, bool want_thp = true) {
        size_t align = (n_bytes >= (2u << 20)) ? (2u << 20) : 64u;
        size_t alloc_sz = ((n_bytes + align - 1u) / align) * align;
        if (alloc_sz == 0) alloc_sz = 64u;
        if (posix_memalign(&raw, align, alloc_sz) != 0) abort();
        bytes = alloc_sz;
        if (want_thp && alloc_sz >= (2u << 20)) {
            thp_ok = (bcir_asm_thp_advise(raw, alloc_sz) == 0) ? 1 : 0;
        } else if (!want_thp && alloc_sz >= (2u << 20)) {
            (void)madvise(raw, alloc_sz, MADV_NOHUGEPAGE);
        }
        memset(raw, 0, alloc_sz);
    }
    ~ThpBuf() { free(raw); }
    ThpBuf(const ThpBuf &) = delete;
    ThpBuf &operator=(const ThpBuf &) = delete;
    float *f32() { return (float *)raw; }
    const float *f32() const { return (const float *)raw; }
};

struct SplitMix {
    uint64_t s;
    explicit SplitMix(uint64_t seed) : s(seed) {}
    uint64_t next_u64() {
        uint64_t z = (s += 0x9E3779B97F4A7C15ULL);
        z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
        z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
        return z ^ (z >> 31);
    }
    float next_f32(float scale = 0.5f) {
        double u = ((double)(next_u64() >> 11) + 0.5) * (1.0 / 9007199254740992.0);
        return (float)((u * 2.0 - 1.0) * (double)scale);
    }
};

static size_t count_bit_diffs_f32(const float *a, const float *b, size_t n) {
    size_t diffs = 0;
    for (size_t i = 0; i < n; ++i) {
        uint32_t ua, ub;
        memcpy(&ua, &a[i], 4);
        memcpy(&ub, &b[i], 4);
        if (ua != ub) ++diffs;
    }
    return diffs;
}

static double rel_l2_f32(const float *a, const float *b, size_t n) {
    double num = 0.0, den = 0.0;
    for (size_t i = 0; i < n; ++i) {
        double d = (double)a[i] - (double)b[i];
        num += d * d;
        den += (double)b[i] * (double)b[i];
    }
    return sqrt(num) / (sqrt(den) + 1e-12);
}

static double median_of(std::vector<double> &v) {
    std::sort(v.begin(), v.end());
    size_t n = v.size();
    return (n % 2 == 1) ? v[n / 2] : 0.5 * (v[n / 2 - 1] + v[n / 2]);
}

static bcir_tensor_pool *make_pool(size_t threads, void **mem_out, bool pin = true) {
    *mem_out = nullptr;
    if (threads <= 1u) return nullptr;
    size_t sz = bcir_tensor_pool_size((unsigned)threads);
    if (sz == 0u) return nullptr;
    void *mem = nullptr;
    if (posix_memalign(&mem, 128, sz) != 0) abort();
    memset(mem, 0, sz);
    bcir_tensor_pool *p = bcir_tensor_pool_init(mem, sz, (unsigned)threads);
    if (p && pin) (void)bcir_tensor_pool_pin(p);
    *mem_out = mem;
    return p;
}

static void free_pool(bcir_tensor_pool *p, void *mem) {
    if (p) bcir_tensor_pool_stop(p);
    free(mem);
}

static void set_omp_mkl_threads(int nt) {
    omp_set_num_threads(nt);
    mkl_set_num_threads(nt);
    mkl_set_dynamic(0);
}

/* ============================================================================
 * 1. KERN_0 & KERN_20 Prepacked SGEMM vs Intel oneMKL vs oneDNN v3.15
 * ============================================================================ */
struct GemmShape {
    const char *name;
    int ta, tb;
    size_t M, N, K;
};

static std::string bench_kern0_kern20_sgemm(int warmup, int iters) {
    const GemmShape shapes[] = {
        {"L1_QKV_NT",     0, 1, 2048,  256,  256},
        {"L1_FFN_NT",     0, 1, 2048,  704,  256},
        {"L1_LMH_NT",     0, 1, 2048, 4096,  256},
        {"L1_dFFN_TN",    1, 0,  704,  256, 2048},
        {"PR869_FFN_NT",  0, 1, 4096, 1024,  384},
    };
    const double peak_1t = 73.6;
    const double peak_2t = 147.2;

    std::string out = "[\n";
    bool first_row = true;
    for (const auto &sh : shapes) {
        size_t a_sz = sh.M * sh.K;
        size_t b_sz = sh.K * sh.N;
        size_t c_sz = sh.M * sh.N;
        size_t bp_sz = bcir_asm_avx2_pack_b_kblock_floats(sh.N, sh.K);
        double flops = 2.0 * (double)sh.M * (double)sh.N * (double)sh.K;
        SplitMix rng(1337ULL + sh.M * 7 + sh.N * 13 + sh.K);
        ThpBuf A(a_sz * 4u, true), B(b_sz * 4u, true), Bp(bp_sz * 4u, true);
        for (size_t i = 0; i < a_sz; ++i) A.f32()[i] = rng.next_f32(0.5f);
        for (size_t i = 0; i < b_sz; ++i) B.f32()[i] = rng.next_f32(0.5f);

        ThpBuf C_sel_1(c_sz * 4u), C_sel_2(c_sz * 4u);
        ThpBuf C_fus_1(c_sz * 4u), C_fus_2(c_sz * 4u);
        ThpBuf C_pre_1(c_sz * 4u), C_pre_2(c_sz * 4u);
        ThpBuf C_dw_1(c_sz * 4u),  C_dw_2(c_sz * 4u);
        ThpBuf C_mkl_1(c_sz * 4u), C_mkl_2(c_sz * 4u);
        ThpBuf C_dnn_1(c_sz * 4u), C_dnn_2(c_sz * 4u);

        double t_sel_1 = 0, t_sel_2 = 0;
        double t_fus_1 = 0, t_fus_2 = 0;
        double t_pre_1 = 0, t_pre_2 = 0, t_pack_2 = 0;
        double t_dw_2 = 0, t_mkl_1 = 0, t_mkl_2 = 0, t_dnn_1 = 0, t_dnn_2 = 0;
        double gnorm_1 = 0.0, gnorm_2 = 0.0;

        for (int nt : {1, 2}) {
            void *pmem = nullptr;
            bcir_tensor_pool *pool = make_pool((size_t)nt, &pmem, true);
            float *C_sel = (nt == 1) ? C_sel_1.f32() : C_sel_2.f32();
            float *C_fus = (nt == 1) ? C_fus_1.f32() : C_fus_2.f32();
            float *C_pre = (nt == 1) ? C_pre_1.f32() : C_pre_2.f32();
            float *C_dw  = (nt == 1) ? C_dw_1.f32()  : C_dw_2.f32();

            for (int w = 0; w < warmup; ++w)
                bcir_asm_avx2_mm_select_pool(pool, sh.ta, sh.tb, sh.M, sh.N, sh.K, 1.0f, A.f32(), B.f32(), 0.0f, C_sel);
            std::vector<double> ts;
            for (int it = 0; it < iters; ++it) {
                double t0 = now_ms();
                bcir_asm_avx2_mm_select_pool(pool, sh.ta, sh.tb, sh.M, sh.N, sh.K, 1.0f, A.f32(), B.f32(), 0.0f, C_sel);
                ts.push_back(now_ms() - t0);
            }
            if (nt == 1) t_sel_1 = median_of(ts); else t_sel_2 = median_of(ts);

            for (int w = 0; w < warmup; ++w)
                bcir_asm_avx2_mm_fused_pool(pool, sh.ta, sh.tb, sh.M, sh.N, sh.K, 1.0f, A.f32(), B.f32(), 0.0f, C_fus);
            ts.clear();
            for (int it = 0; it < iters; ++it) {
                double t0 = now_ms();
                bcir_asm_avx2_mm_fused_pool(pool, sh.ta, sh.tb, sh.M, sh.N, sh.K, 1.0f, A.f32(), B.f32(), 0.0f, C_fus);
                ts.push_back(now_ms() - t0);
            }
            if (nt == 1) t_fus_1 = median_of(ts); else t_fus_2 = median_of(ts);

            /* KERN_20 prepack + prepacked GEMM */
            bcir_asm_avx2_pack_b_kblock_pool(pool, sh.tb, sh.N, sh.K, B.f32(), Bp.f32());
            if (nt == 2) {
                ts.clear();
                for (int it = 0; it < iters; ++it) {
                    double t0 = now_ms();
                    bcir_asm_avx2_pack_b_kblock_pool(pool, sh.tb, sh.N, sh.K, B.f32(), Bp.f32());
                    ts.push_back(now_ms() - t0);
                }
                t_pack_2 = median_of(ts);
            }
            for (int w = 0; w < warmup; ++w)
                bcir_asm_avx2_mm_kblock_prepacked_pool(pool, sh.ta, sh.M, sh.N, sh.K, 1.0f, A.f32(), Bp.f32(), 0.0f, C_pre);
            ts.clear();
            for (int it = 0; it < iters; ++it) {
                double t0 = now_ms();
                bcir_asm_avx2_mm_kblock_prepacked_pool(pool, sh.ta, sh.M, sh.N, sh.K, 1.0f, A.f32(), Bp.f32(), 0.0f, C_pre);
                ts.push_back(now_ms() - t0);
            }
            if (nt == 1) t_pre_1 = median_of(ts); else t_pre_2 = median_of(ts);

            /* KERN_20 fused dW + ||dW||_2^2 */
            double gn = 0.0;
            for (int w = 0; w < warmup; ++w)
                bcir_asm_avx2_mm_kblock_dw_gnorm_pool(pool, sh.ta, sh.tb, sh.M, sh.N, sh.K, 1.0f, A.f32(), B.f32(), 0.0f, C_dw, &gn);
            ts.clear();
            for (int it = 0; it < iters; ++it) {
                double t0 = now_ms();
                bcir_asm_avx2_mm_kblock_dw_gnorm_pool(pool, sh.ta, sh.tb, sh.M, sh.N, sh.K, 1.0f, A.f32(), B.f32(), 0.0f, C_dw, &gn);
                ts.push_back(now_ms() - t0);
            }
            if (nt == 1) gnorm_1 = gn; else { gnorm_2 = gn; t_dw_2 = median_of(ts); }
            free_pool(pool, pmem);

            /* Intel oneMKL cblas_sgemm */
            set_omp_mkl_threads(nt);
            float *C_mkl = (nt == 1) ? C_mkl_1.f32() : C_mkl_2.f32();
            CBLAS_TRANSPOSE cta = sh.ta ? CblasTrans : CblasNoTrans;
            CBLAS_TRANSPOSE ctb = sh.tb ? CblasTrans : CblasNoTrans;
            int lda = (int)(sh.ta ? sh.M : sh.K);
            int ldb = (int)(sh.tb ? sh.K : sh.N);
            int ldc = (int)sh.N;
            for (int w = 0; w < warmup; ++w)
                cblas_sgemm(CblasRowMajor, cta, ctb, (int)sh.M, (int)sh.N, (int)sh.K, 1.0f, A.f32(), lda, B.f32(), ldb, 0.0f, C_mkl, ldc);
            ts.clear();
            for (int it = 0; it < iters; ++it) {
                double t0 = now_ms();
                cblas_sgemm(CblasRowMajor, cta, ctb, (int)sh.M, (int)sh.N, (int)sh.K, 1.0f, A.f32(), lda, B.f32(), ldb, 0.0f, C_mkl, ldc);
                ts.push_back(now_ms() - t0);
            }
            if (nt == 1) t_mkl_1 = median_of(ts); else t_mkl_2 = median_of(ts);

            /* Standalone oneDNN v3.15 dnnl::matmul */
            dnnl::engine eng(dnnl::engine::kind::cpu, 0);
            dnnl::stream strm(eng);
            auto a_tag = sh.ta ? dnnl::memory::format_tag::ba : dnnl::memory::format_tag::ab;
            auto b_tag = sh.tb ? dnnl::memory::format_tag::ba : dnnl::memory::format_tag::ab;
            auto a_md = dnnl::memory::desc({(dnnl::memory::dim)sh.M, (dnnl::memory::dim)sh.K}, dnnl::memory::data_type::f32, a_tag);
            auto b_md = dnnl::memory::desc({(dnnl::memory::dim)sh.K, (dnnl::memory::dim)sh.N}, dnnl::memory::data_type::f32, b_tag);
            auto c_md = dnnl::memory::desc({(dnnl::memory::dim)sh.M, (dnnl::memory::dim)sh.N}, dnnl::memory::data_type::f32, dnnl::memory::format_tag::ab);
            auto pd = dnnl::matmul::primitive_desc(eng, a_md, b_md, c_md);
            auto prim = dnnl::matmul(pd);
            float *C_dnn = (nt == 1) ? C_dnn_1.f32() : C_dnn_2.f32();
            dnnl::memory ma(a_md, eng, (void *)A.f32());
            dnnl::memory mb(b_md, eng, (void *)B.f32());
            dnnl::memory mc(c_md, eng, (void *)C_dnn);
            for (int w = 0; w < warmup; ++w) {
                prim.execute(strm, {{DNNL_ARG_SRC, ma}, {DNNL_ARG_WEIGHTS, mb}, {DNNL_ARG_DST, mc}});
                strm.wait();
            }
            ts.clear();
            for (int it = 0; it < iters; ++it) {
                double t0 = now_ms();
                prim.execute(strm, {{DNNL_ARG_SRC, ma}, {DNNL_ARG_WEIGHTS, mb}, {DNNL_ARG_DST, mc}});
                strm.wait();
                ts.push_back(now_ms() - t0);
            }
            if (nt == 1) t_dnn_1 = median_of(ts); else t_dnn_2 = median_of(ts);
        }

        size_t sel_diffs = count_bit_diffs_f32(C_sel_1.f32(), C_sel_2.f32(), c_sz);
        size_t pre_diffs = count_bit_diffs_f32(C_pre_1.f32(), C_pre_2.f32(), c_sz);
        size_t pre_vs_sel = count_bit_diffs_f32(C_pre_2.f32(), C_sel_2.f32(), c_sz);
        size_t dw_diffs  = count_bit_diffs_f32(C_dw_1.f32(),  C_dw_2.f32(),  c_sz);
        uint64_t g1b = 0, g2b = 0;
        memcpy(&g1b, &gnorm_1, 8);
        memcpy(&g2b, &gnorm_2, 8);
        size_t mkl_diffs = count_bit_diffs_f32(C_mkl_1.f32(), C_mkl_2.f32(), c_sz);
        size_t dnn_diffs = count_bit_diffs_f32(C_dnn_1.f32(), C_dnn_2.f32(), c_sz);
        double rel_pre_mkl = rel_l2_f32(C_pre_2.f32(), C_mkl_2.f32(), c_sz);

        double gf_sel_2 = (flops / (t_sel_2 * 1e-3)) * 1e-9;
        double gf_fus_2 = (flops / (t_fus_2 * 1e-3)) * 1e-9;
        double gf_pre_2 = (flops / (t_pre_2 * 1e-3)) * 1e-9;
        double gf_mkl_2 = (flops / (t_mkl_2 * 1e-3)) * 1e-9;
        double gf_dnn_2 = (flops / (t_dnn_2 * 1e-3)) * 1e-9;

        fprintf(stderr,
                "[KERN_0/20 %12s] 2T ms: sel=%.3f(%.1fGF) prepack=%.3f(%.1fGF,%.1f%%,pack=%.3fms,vs_sel=%.2fx) "
                "MKL=%.3f(%.1fGF) oneDNN=%.3f(%.1fGF) | 0ULP_pre_vs_sel=%zu 1T==2T: pre=%zu dw=%zu/gn=%d MKL=%zu\n",
                sh.name, t_sel_2, gf_sel_2, t_pre_2, gf_pre_2, 100.0 * gf_pre_2 / peak_2t,
                t_pack_2, t_sel_2 / t_pre_2, t_mkl_2, gf_mkl_2, t_dnn_2, gf_dnn_2,
                pre_vs_sel, pre_diffs, dw_diffs, (g1b != g2b), mkl_diffs);

        char buf[2200];
        snprintf(buf, sizeof(buf),
                 "%s  {\"shape\": \"%s\", \"ta\": %d, \"tb\": %d, \"M\": %zu, \"N\": %zu, \"K\": %zu, "
                 "\"bcir_sel_1t_ms\": %.4f, \"bcir_sel_2t_ms\": %.4f, \"bcir_sel_2t_gflops\": %.2f, \"bcir_sel_2t_peak_pct\": %.2f, "
                 "\"bcir_fus_1t_ms\": %.4f, \"bcir_fus_2t_ms\": %.4f, \"bcir_fus_2t_gflops\": %.2f, "
                 "\"bcir_prepack_1t_ms\": %.4f, \"bcir_prepack_2t_ms\": %.4f, \"bcir_prepack_2t_gflops\": %.2f, \"bcir_prepack_2t_peak_pct\": %.2f, "
                 "\"bcir_pack_b_2t_ms\": %.4f, \"bcir_dw_gnorm_2t_ms\": %.4f, "
                 "\"mkl_1t_ms\": %.4f, \"mkl_2t_ms\": %.4f, \"mkl_2t_gflops\": %.2f, \"mkl_2t_peak_pct\": %.2f, "
                 "\"onednn_1t_ms\": %.4f, \"onednn_2t_ms\": %.4f, \"onednn_2t_gflops\": %.2f, \"onednn_2t_peak_pct\": %.2f, "
                 "\"prepack_vs_sel_2t\": %.4f, \"prepack_vs_mkl_2t\": %.4f, \"prepack_vs_onednn_2t\": %.4f, "
                 "\"bit_diffs_1t_2t\": {\"bcir_sel\": %zu, \"bcir_prepack\": %zu, \"bcir_pre_vs_sel\": %zu, \"bcir_dw\": %zu, \"bcir_dw_gnorm\": %d, \"mkl\": %zu, \"onednn\": %zu}, "
                 "\"rel_l2_prepack_vs_mkl\": %.3e, \"peak_1t_gflops\": %.1f, \"peak_2t_gflops\": %.1f}",
                 first_row ? "" : ",\n",
                 sh.name, sh.ta, sh.tb, sh.M, sh.N, sh.K,
                 t_sel_1, t_sel_2, gf_sel_2, 100.0 * gf_sel_2 / peak_2t,
                 t_fus_1, t_fus_2, gf_fus_2,
                 t_pre_1, t_pre_2, gf_pre_2, 100.0 * gf_pre_2 / peak_2t,
                 t_pack_2, t_dw_2,
                 t_mkl_1, t_mkl_2, gf_mkl_2, 100.0 * gf_mkl_2 / peak_2t,
                 t_dnn_1, t_dnn_2, gf_dnn_2, 100.0 * gf_dnn_2 / peak_2t,
                 t_sel_2 / t_pre_2, t_mkl_2 / t_pre_2, t_dnn_2 / t_pre_2,
                 sel_diffs, pre_diffs, pre_vs_sel, dw_diffs, (g1b != g2b), mkl_diffs, dnn_diffs,
                 rel_pre_mkl, peak_1t, peak_2t);
        out += buf;
        first_row = false;
    }
    out += "\n]";
    return out;
}

/* ============================================================================
 * 2. KERN_13 Softmax Cross-Entropy vs oneDNN softmax + MKL VML vmsExp
 * ============================================================================ */
static double mkl_vml_ce_loss_grad(size_t rows, size_t V, const float *logits,
                                   const uint32_t *targets, float *dlogits,
                                   std::vector<float> &tmp_row_buf, int nt) {
    set_omp_mkl_threads(nt);
    double inv_rows = 1.0 / (double)rows;
    std::vector<double> rloss(rows, 0.0);
    #pragma omp parallel num_threads(nt)
    {
        int tid = omp_get_thread_num();
        float *buf = tmp_row_buf.data() + (size_t)tid * V;
        #pragma omp for schedule(static)
        for (size_t r = 0; r < rows; ++r) {
            const float *lr = logits + r * V;
            float *dr = dlogits + r * V;
            float mx = lr[0];
            for (size_t j = 1; j < V; ++j) if (lr[j] > mx) mx = lr[j];
            for (size_t j = 0; j < V; ++j) buf[j] = lr[j] - mx;
            vmsExp((MKL_INT)V, buf, dr, VML_LA);
            double sum = 0.0;
            for (size_t j = 0; j < V; ++j) sum += (double)dr[j];
            float scale = (float)(inv_rows / sum);
            for (size_t j = 0; j < V; ++j) dr[j] *= scale;
            uint32_t tg = targets[r];
            if (tg < V) {
                dr[tg] -= (float)inv_rows;
                rloss[r] = ((double)mx - (double)lr[tg]) + log(sum);
            }
        }
    }
    double tot = 0.0;
    for (size_t r = 0; r < rows; ++r) tot += rloss[r];
    return tot * inv_rows;
}

static std::string bench_kern13_ce(int warmup, int iters) {
    struct CeShape { const char *name; size_t rows, V; };
    const CeShape shapes[] = {
        {"L1_2048x4096",    2048, 4096},
        {"PR869_4096x8192", 4096, 8192},
    };
    std::string out = "[\n";
    bool first = true;
    for (const auto &sh : shapes) {
        size_t n = sh.rows * sh.V;
        SplitMix rng(2026ULL + sh.V);
        ThpBuf logits(n * 4u, true), d_bcir_1(n * 4u, true), d_bcir_2(n * 4u, true);
        ThpBuf d_mkl_1(n * 4u, true), d_mkl_2(n * 4u, true), d_dnn_2(n * 4u, true);
        std::vector<uint32_t> targets(sh.rows);
        for (size_t i = 0; i < n; ++i) logits.f32()[i] = rng.next_f32(4.0f);
        for (size_t r = 0; r < sh.rows; ++r) targets[r] = (uint32_t)(rng.next_u64() % sh.V);
        std::vector<double> rws(sh.rows);
        std::vector<float> mkl_tmp(2 * sh.V);

        double t_bcir_1 = 0, t_bcir_2 = 0, t_mkl_1 = 0, t_mkl_2 = 0, t_dnn_1 = 0, t_dnn_2 = 0;
        double loss_bcir_1 = 0, loss_bcir_2 = 0, loss_mkl = 0, loss_dnn = 0;

        for (int nt : {1, 2}) {
            void *pmem = nullptr;
            bcir_tensor_pool *pool = make_pool((size_t)nt, &pmem, true);
            float *db = (nt == 1) ? d_bcir_1.f32() : d_bcir_2.f32();
            for (int w = 0; w < warmup; ++w)
                bcir_asm_avx2_ce_loss_pool(pool, sh.rows, sh.V, logits.f32(), targets.data(), db, rws.data());
            std::vector<double> ts;
            double lv = 0.0;
            for (int it = 0; it < iters; ++it) {
                double t0 = now_ms();
                lv = bcir_asm_avx2_ce_loss_pool(pool, sh.rows, sh.V, logits.f32(), targets.data(), db, rws.data());
                ts.push_back(now_ms() - t0);
            }
            if (nt == 1) { t_bcir_1 = median_of(ts); loss_bcir_1 = lv; }
            else         { t_bcir_2 = median_of(ts); loss_bcir_2 = lv; }
            free_pool(pool, pmem);

            float *dm = (nt == 1) ? d_mkl_1.f32() : d_mkl_2.f32();
            for (int w = 0; w < warmup; ++w)
                mkl_vml_ce_loss_grad(sh.rows, sh.V, logits.f32(), targets.data(), dm, mkl_tmp, nt);
            ts.clear();
            for (int it = 0; it < iters; ++it) {
                double t0 = now_ms();
                loss_mkl = mkl_vml_ce_loss_grad(sh.rows, sh.V, logits.f32(), targets.data(), dm, mkl_tmp, nt);
                ts.push_back(now_ms() - t0);
            }
            if (nt == 1) t_mkl_1 = median_of(ts); else t_mkl_2 = median_of(ts);

            set_omp_mkl_threads(nt);
            dnnl::engine eng(dnnl::engine::kind::cpu, 0);
            dnnl::stream strm(eng);
            auto md = dnnl::memory::desc({(dnnl::memory::dim)sh.rows, (dnnl::memory::dim)sh.V},
                                         dnnl::memory::data_type::f32, dnnl::memory::format_tag::ab);
            auto sm_pd = dnnl::softmax_forward::primitive_desc(
                eng, dnnl::prop_kind::forward_inference, dnnl::algorithm::softmax_accurate, md, md, 1);
            auto sm_prim = dnnl::softmax_forward(sm_pd);
            dnnl::memory m_in(md, eng, (void *)logits.f32());
            dnnl::memory m_out(md, eng, (void *)d_dnn_2.f32());
            auto run_dnn = [&]() -> double {
                sm_prim.execute(strm, {{DNNL_ARG_SRC, m_in}, {DNNL_ARG_DST, m_out}});
                strm.wait();
                double inv_rows = 1.0 / (double)sh.rows;
                double tot = 0.0;
                #pragma omp parallel for reduction(+:tot) num_threads(nt) schedule(static)
                for (size_t r = 0; r < sh.rows; ++r) {
                    float *p = d_dnn_2.f32() + r * sh.V;
                    uint32_t tg = targets[r];
                    double pt = (double)p[tg];
                    tot += -log(pt > 1e-38 ? pt : 1e-38);
                    float sc = (float)inv_rows;
                    for (size_t j = 0; j < sh.V; ++j) p[j] *= sc;
                    p[tg] -= sc;
                }
                return tot * inv_rows;
            };
            for (int w = 0; w < warmup; ++w) run_dnn();
            ts.clear();
            for (int it = 0; it < iters; ++it) {
                double t0 = now_ms();
                loss_dnn = run_dnn();
                ts.push_back(now_ms() - t0);
            }
            if (nt == 1) t_dnn_1 = median_of(ts); else t_dnn_2 = median_of(ts);
        }

        std::vector<float> big_logits(8 * 16, 1e20f);
        std::vector<uint32_t> big_tg(8, 3u);
        std::vector<float> big_d(8 * 16, 0.0f);
        std::vector<double> big_ws(8, 0.0);
        double big_loss = bcir_asm_avx2_ce_loss_pool(nullptr, 8, 16, big_logits.data(), big_tg.data(), big_d.data(), big_ws.data());
        double big_err = fabs(big_loss - log(16.0));

        size_t bcir_diffs = count_bit_diffs_f32(d_bcir_1.f32(), d_bcir_2.f32(), n);
        uint64_t l1b = 0, l2b = 0;
        memcpy(&l1b, &loss_bcir_1, 8);
        memcpy(&l2b, &loss_bcir_2, 8);
        double rel_d = rel_l2_f32(d_bcir_2.f32(), d_mkl_2.f32(), n);
        double loss_diff = fabs(loss_bcir_2 - loss_mkl);

        fprintf(stderr,
                "[KERN_13 %15s] 2T ms: BCIR=%.3f MKL_VML=%.3f (%.2fx) oneDNN=%.3f (%.2fx) | 1T==2T=%zu/%d | rel_d=%.2e\n",
                sh.name, t_bcir_2, t_mkl_2, t_mkl_2 / t_bcir_2, t_dnn_2, t_dnn_2 / t_bcir_2,
                bcir_diffs, (l1b != l2b), rel_d);

        char buf[1200];
        snprintf(buf, sizeof(buf),
                 "%s  {\"shape\": \"%s\", \"rows\": %zu, \"vocab\": %zu, "
                 "\"bcir_1t_ms\": %.4f, \"bcir_2t_ms\": %.4f, \"mkl_vml_1t_ms\": %.4f, \"mkl_vml_2t_ms\": %.4f, "
                 "\"onednn_1t_ms\": %.4f, \"onednn_2t_ms\": %.4f, "
                 "\"speedup_vs_mkl_2t\": %.4f, \"speedup_vs_onednn_2t\": %.4f, "
                 "\"bcir_1t_2t_grad_bit_diffs\": %zu, \"bcir_1t_2t_loss_bit_diff\": %d, "
                 "\"loss_abs_diff_vs_mkl\": %.3e, \"grad_rel_l2_vs_mkl\": %.3e, \"loss_onednn_diff\": %.3e, \"offset_1e20_err\": %.3e}",
                 first ? "" : ",\n",
                 sh.name, sh.rows, sh.V,
                 t_bcir_1, t_bcir_2, t_mkl_1, t_mkl_2, t_dnn_1, t_dnn_2,
                 t_mkl_2 / t_bcir_2, t_dnn_2 / t_bcir_2,
                 bcir_diffs, (l1b != l2b), loss_diff, rel_d, fabs(loss_bcir_2 - loss_dnn), big_err);
        out += buf;
        first = false;
    }
    out += "\n]";
    return out;
}

/* ============================================================================
 * 3. KERN_16 v3 Causal Flash GQA (exp2 + lazy O + zero-pack strided P@V)
 * ============================================================================ */
static void transpose_bthd_to_bhtd(const float *src, float *dst, size_t B, size_t T, size_t H, size_t dh) {
    for (size_t b = 0; b < B; ++b)
        for (size_t t = 0; t < T; ++t)
            for (size_t h = 0; h < H; ++h)
                memcpy(dst + ((b * H + h) * T + t) * dh, src + ((b * T + t) * H + h) * dh, dh * sizeof(float));
}

static void expand_kv_bthd_to_bhtd(const float *src, float *dst, size_t B, size_t T, size_t H, size_t HKV, size_t dh) {
    size_t grp = H / HKV;
    for (size_t b = 0; b < B; ++b)
        for (size_t h = 0; h < H; ++h) {
            size_t kvh = h / grp;
            for (size_t t = 0; t < T; ++t)
                memcpy(dst + ((b * H + h) * T + t) * dh, src + ((b * T + t) * HKV + kvh) * dh, dh * sizeof(float));
        }
}

static void transpose_bhtd_to_bthd(const float *src, float *dst, size_t B, size_t T, size_t H, size_t dh) {
    for (size_t b = 0; b < B; ++b)
        for (size_t h = 0; h < H; ++h)
            for (size_t t = 0; t < T; ++t)
                memcpy(dst + ((b * T + t) * H + h) * dh, src + ((b * H + h) * T + t) * dh, dh * sizeof(float));
}

static std::string bench_kern16_flash_gqa(int warmup, int iters) {
    struct GqaShape { const char *name; size_t B, T, H, HKV, dh; float qk_scale; int clustered; };
    const GqaShape shapes[] = {
        {"L1_B8_T256_H4_KV2",        8, 256, 4, 2, 64, 0.5f, 0},
        {"L1_SHARP_T256_SUBNORM",    8, 256, 4, 2, 64, 6.0f, 0},
        {"L1_TROP_CLUSTER_T256",     8, 256, 4, 2, 64, 0.25f, 1},
        {"PR869_B8_T512_H8_KV2",     8, 512, 8, 2, 64, 0.5f, 0},
    };
    std::string out = "[\n";
    bool first = true;
    for (const auto &sh : shapes) {
        size_t q_sz = sh.B * sh.T * sh.H * sh.dh;
        size_t kv_sz = sh.B * sh.T * sh.HKV * sh.dh;
        size_t lse_sz = sh.B * sh.H * sh.T;
        size_t attn_mat_bytes = sh.B * sh.H * sh.T * sh.T * sizeof(float);
        float scale = 1.0f / sqrtf((float)sh.dh);

        SplitMix rng(777ULL + sh.T * 17 + (uint64_t)(sh.qk_scale * 100) + (uint64_t)sh.clustered * 991ULL);
        ThpBuf Q(q_sz * 4u, true), K(kv_sz * 4u, true), V(kv_sz * 4u, true), dO(q_sz * 4u, true);
        for (size_t i = 0; i < q_sz; ++i)  { Q.f32()[i] = rng.next_f32(sh.qk_scale); dO.f32()[i] = rng.next_f32(0.5f); }
        for (size_t i = 0; i < kv_sz; ++i) { K.f32()[i] = rng.next_f32(sh.qk_scale); V.f32()[i]  = rng.next_f32(0.5f); }
        if (sh.clustered) {
            /* Realistic sharpened local + attention-sink regime: tokens belong to 4 semantic
             * phase regimes across T=256 (orthogonal 16-dim subspaces + sharp local alignment),
             * matching trained L1/PR869 score gaps (-100..-300) without extreme uniform blowup. */
            for (size_t b = 0; b < sh.B; ++b) {
                for (size_t t = 0; t < sh.T; ++t) {
                    size_t blk = t / 64u; /* 4 semantic segments */
                    for (size_t h = 0; h < sh.H; ++h) {
                        float *qt = Q.f32() + ((b * sh.T + t) * sh.H + h) * sh.dh;
                        for (size_t d = 0; d < sh.dh; ++d) {
                            qt[d] += ((d / 16u) == blk) ? 4.5f : -2.5f;
                        }
                    }
                    for (size_t kh = 0; kh < sh.HKV; ++kh) {
                        float *kt = K.f32() + ((b * sh.T + t) * sh.HKV + kh) * sh.dh;
                        for (size_t d = 0; d < sh.dh; ++d) {
                            kt[d] += ((d / 16u) == blk) ? 4.5f : -2.5f;
                        }
                    }
                }
            }
        }

        ThpBuf O1(q_sz * 4u), O2(q_sz * 4u), lse1(lse_sz * 4u), lse2(lse_sz * 4u);
        ThpBuf dQ1(q_sz * 4u), dQ2(q_sz * 4u), dK1(kv_sz * 4u), dK2(kv_sz * 4u), dV1(kv_sz * 4u), dV2(kv_sz * 4u);

        double bcir_f1 = 0, bcir_f2 = 0, bcir_b1 = 0, bcir_b2 = 0;
        uint64_t fwd_tot = 0, fwd_pr = 0, bwd_tot = 0, bwd_pr = 0;
        for (int nt : {1, 2}) {
            void *pmem = nullptr;
            bcir_tensor_pool *pool = make_pool((size_t)nt, &pmem, true);
            float *Oo = (nt == 1) ? O1.f32() : O2.f32();
            float *Lo = (nt == 1) ? lse1.f32() : lse2.f32();
            float *dq = (nt == 1) ? dQ1.f32() : dQ2.f32();
            float *dk = (nt == 1) ? dK1.f32() : dK2.f32();
            float *dv = (nt == 1) ? dV1.f32() : dV2.f32();
            for (int w = 0; w < warmup; ++w) {
                bcir_asm_avx2_flash_gqa_fwd_pool(pool, sh.B, sh.T, sh.H, sh.HKV, sh.dh, scale, Q.f32(), K.f32(), V.f32(), Oo, Lo);
                bcir_asm_avx2_flash_gqa_bwd_pool(pool, sh.B, sh.T, sh.H, sh.HKV, sh.dh, scale, Q.f32(), K.f32(), V.f32(), Oo, Lo, dO.f32(), dq, dk, dv);
            }
            if (nt == 2) bcir_asm_avx2_flash_gqa_prune_stats(nullptr, nullptr, nullptr, nullptr, 1);
            std::vector<double> tf, tb;
            for (int it = 0; it < iters; ++it) {
                double t0 = now_ms();
                bcir_asm_avx2_flash_gqa_fwd_pool(pool, sh.B, sh.T, sh.H, sh.HKV, sh.dh, scale, Q.f32(), K.f32(), V.f32(), Oo, Lo);
                double t1 = now_ms();
                bcir_asm_avx2_flash_gqa_bwd_pool(pool, sh.B, sh.T, sh.H, sh.HKV, sh.dh, scale, Q.f32(), K.f32(), V.f32(), Oo, Lo, dO.f32(), dq, dk, dv);
                double t2 = now_ms();
                tf.push_back(t1 - t0); tb.push_back(t2 - t1);
            }
            if (nt == 2) bcir_asm_avx2_flash_gqa_prune_stats(&fwd_tot, &fwd_pr, &bwd_tot, &bwd_pr, 1);
            if (nt == 1) { bcir_f1 = median_of(tf); bcir_b1 = median_of(tb); }
            else         { bcir_f2 = median_of(tf); bcir_b2 = median_of(tb); }
            free_pool(pool, pmem);
        }

        std::vector<float> Qb(q_sz), Kb(q_sz), Vb(q_sz), dOb(q_sz), Ob(q_sz), Ob_ref(q_sz);
        transpose_bthd_to_bhtd(Q.f32(), Qb.data(), sh.B, sh.T, sh.H, sh.dh);
        expand_kv_bthd_to_bhtd(K.f32(), Kb.data(), sh.B, sh.T, sh.H, sh.HKV, sh.dh);
        expand_kv_bthd_to_bhtd(V.f32(), Vb.data(), sh.B, sh.T, sh.H, sh.HKV, sh.dh);
        transpose_bthd_to_bhtd(dO.f32(), dOb.data(), sh.B, sh.T, sh.H, sh.dh);

        std::vector<float> mask(sh.T * sh.T, 0.0f);
        for (size_t i = 0; i < sh.T; ++i)
            for (size_t j = i + 1; j < sh.T; ++j)
                mask[i * sh.T + j] = -std::numeric_limits<float>::infinity();

        double dnn_graph_f2 = -1.0, rel_o_graph = -1.0;
        {
            set_omp_mkl_threads(2);
            try {
                using namespace dnnl::graph;
                dnnl::engine eng(dnnl::engine::kind::cpu, 0);
                dnnl::stream strm(eng);
                logical_tensor::dims q_dims = {(int64_t)sh.B, (int64_t)sh.H, (int64_t)sh.T, (int64_t)sh.dh};
                logical_tensor::dims s_dims = {(int64_t)sh.B, (int64_t)sh.H, (int64_t)sh.T, (int64_t)sh.T};
                logical_tensor::dims m_dims = {1, 1, (int64_t)sh.T, (int64_t)sh.T};
                logical_tensor::dims sc_dims = {1};
                auto dt = logical_tensor::data_type::f32;
                auto lt = logical_tensor::layout_type::strided;
                size_t id = 0;
                auto lq = logical_tensor(id++, dt, q_dims, lt);
                auto lk = logical_tensor(id++, dt, q_dims, lt);
                auto lsc = logical_tensor(id++, dt, sc_dims, lt);
                auto lmk = logical_tensor(id++, dt, m_dims, lt);
                auto lv = logical_tensor(id++, dt, q_dims, lt);
                auto ls0 = logical_tensor(id++, dt, s_dims, lt);
                auto ls1 = logical_tensor(id++, dt, s_dims, lt);
                auto ls2 = logical_tensor(id++, dt, s_dims, lt);
                auto lp  = logical_tensor(id++, dt, s_dims, lt);
                auto lo  = logical_tensor(id++, dt, q_dims, lt);

                op bmm1(id++, op::kind::MatMul, "bmm1");
                bmm1.set_attr<bool>(op::attr::transpose_b, true);
                bmm1.add_inputs({lq, lk}); bmm1.add_outputs({ls0});
                op mul_sc(id++, op::kind::Multiply, "mul_sc");
                mul_sc.add_inputs({ls0, lsc}); mul_sc.add_outputs({ls1});
                op add_mk(id++, op::kind::Add, "add_mk");
                add_mk.add_inputs({ls1, lmk}); add_mk.add_outputs({ls2});
                op sm(id++, op::kind::SoftMax, "sm");
                sm.set_attr<int64_t>(op::attr::axis, -1);
                sm.set_attr<std::string>(op::attr::mode, "inf_as_zero");
                sm.add_inputs({ls2}); sm.add_outputs({lp});
                op bmm2(id++, op::kind::MatMul, "bmm2");
                bmm2.add_inputs({lp, lv}); bmm2.add_outputs({lo});

                graph g(dnnl::engine::kind::cpu);
                g.add_op(bmm1); g.add_op(mul_sc); g.add_op(add_mk); g.add_op(sm); g.add_op(bmm2);
                g.finalize();
                auto parts = g.get_partitions();
                if (parts.size() == 1) {
                    auto cp = parts[0].compile({lq, lk, lsc, lmk, lv}, {lo}, eng);
                    float sc_val = scale;
                    tensor tq(lq, eng, Qb.data()), tk(lk, eng, Kb.data()), tsc(lsc, eng, &sc_val);
                    tensor tmk(lmk, eng, mask.data()), tv(lv, eng, Vb.data()), to(lo, eng, Ob.data());
                    for (int w = 0; w < warmup; ++w) { cp.execute(strm, {tq, tk, tsc, tmk, tv}, {to}); strm.wait(); }
                    std::vector<double> ts;
                    for (int it = 0; it < iters; ++it) {
                        double t0 = now_ms();
                        cp.execute(strm, {tq, tk, tsc, tmk, tv}, {to});
                        strm.wait();
                        ts.push_back(now_ms() - t0);
                    }
                    dnn_graph_f2 = median_of(ts);
                    transpose_bhtd_to_bthd(Ob.data(), Ob_ref.data(), sh.B, sh.T, sh.H, sh.dh);
                    rel_o_graph = rel_l2_f32(O2.f32(), Ob_ref.data(), q_sz);
                }
            } catch (const std::exception &e) {
                fprintf(stderr, "  [oneDNN graph SDPA note] %s\n", e.what());
            }
        }

        double dnn_prim_f1 = 0, dnn_prim_f2 = 0, dnn_prim_b1 = 0, dnn_prim_b2 = 0;
        double rel_o_prim = 0, rel_dq_prim = 0;
        std::vector<float> S_buf(sh.B * sh.H * sh.T * sh.T), P_buf(sh.B * sh.H * sh.T * sh.T);
        std::vector<float> dP_buf(sh.B * sh.H * sh.T * sh.T), dS_buf(sh.B * sh.H * sh.T * sh.T);
        std::vector<float> dQb(q_sz), dKb(q_sz), dVb(q_sz), dQ_ref(q_sz);
        for (int nt : {1, 2}) {
            set_omp_mkl_threads(nt);
            dnnl::engine eng(dnnl::engine::kind::cpu, 0);
            dnnl::stream strm(eng);
            dnnl::memory::dims qd = {(int64_t)sh.B, (int64_t)sh.H, (int64_t)sh.T, (int64_t)sh.dh};
            dnnl::memory::dims kd_t = {(int64_t)sh.B, (int64_t)sh.H, (int64_t)sh.dh, (int64_t)sh.T};
            dnnl::memory::dims sd = {(int64_t)sh.B, (int64_t)sh.H, (int64_t)sh.T, (int64_t)sh.T};
            dnnl::memory::dims md_mask = {1, 1, (int64_t)sh.T, (int64_t)sh.T};
            dnnl::memory::dims md_sc = {1, 1, 1, 1};

            auto q_md   = dnnl::memory::desc(qd,   dnnl::memory::data_type::f32, dnnl::memory::format_tag::abcd);
            auto kt_md  = dnnl::memory::desc(kd_t, dnnl::memory::data_type::f32, dnnl::memory::format_tag::abdc);
            auto s_md   = dnnl::memory::desc(sd,   dnnl::memory::data_type::f32, dnnl::memory::format_tag::abcd);
            auto pt_md  = dnnl::memory::desc(sd,   dnnl::memory::data_type::f32, dnnl::memory::format_tag::abdc);
            auto mk_md  = dnnl::memory::desc(md_mask, dnnl::memory::data_type::f32, dnnl::memory::format_tag::abcd);
            auto sc_md  = dnnl::memory::desc(md_sc,   dnnl::memory::data_type::f32, dnnl::memory::format_tag::abcd);

            dnnl::primitive_attr bmm1_attr;
            dnnl::post_ops po1;
            po1.append_binary(dnnl::algorithm::binary_mul, sc_md);
            po1.append_binary(dnnl::algorithm::binary_add, mk_md);
            bmm1_attr.set_post_ops(po1);
            auto bmm1_p = dnnl::matmul(dnnl::matmul::primitive_desc(eng, q_md, kt_md, s_md, bmm1_attr));
            auto sm_f_pd = dnnl::softmax_forward::primitive_desc(eng, dnnl::prop_kind::forward_training,
                                                                 dnnl::algorithm::softmax_accurate, s_md, s_md, 3);
            auto sm_f_p = dnnl::softmax_forward(sm_f_pd);
            auto bmm2_p = dnnl::matmul(dnnl::matmul::primitive_desc(eng, s_md, q_md, q_md));

            auto bmm_dv_p = dnnl::matmul(dnnl::matmul::primitive_desc(eng, pt_md, q_md, q_md));
            auto bmm_dp_p = dnnl::matmul(dnnl::matmul::primitive_desc(eng, q_md, kt_md, s_md));
            auto sm_b_p   = dnnl::softmax_backward(dnnl::softmax_backward::primitive_desc(eng, dnnl::algorithm::softmax_accurate,
                                                                                          s_md, s_md, s_md, 3, sm_f_pd));
            dnnl::primitive_attr sc_attr;
            dnnl::post_ops po_sc;
            po_sc.append_binary(dnnl::algorithm::binary_mul, sc_md);
            sc_attr.set_post_ops(po_sc);
            auto bmm_dq_p = dnnl::matmul(dnnl::matmul::primitive_desc(eng, s_md, q_md, q_md, sc_attr));
            auto bmm_dk_p = dnnl::matmul(dnnl::matmul::primitive_desc(eng, pt_md, q_md, q_md, sc_attr));

            float sc_val = scale;
            dnnl::memory mQ(q_md, eng, Qb.data()), mKt(kt_md, eng, Kb.data()), mK(q_md, eng, Kb.data());
            dnnl::memory mV(q_md, eng, Vb.data()), mVt(kt_md, eng, Vb.data()), mO(q_md, eng, Ob.data());
            dnnl::memory mS(s_md, eng, S_buf.data()), mP(s_md, eng, P_buf.data()), mPt(pt_md, eng, P_buf.data());
            dnnl::memory mdO(q_md, eng, dOb.data()), mdP(s_md, eng, dP_buf.data());
            dnnl::memory mdS(s_md, eng, dS_buf.data()), mdSt(pt_md, eng, dS_buf.data());
            dnnl::memory mdQ(q_md, eng, dQb.data()), mdK(q_md, eng, dKb.data()), mdV(q_md, eng, dVb.data());
            dnnl::memory mMk(mk_md, eng, mask.data()), mSc(sc_md, eng, &sc_val);

            auto run_f = [&]() {
                bmm1_p.execute(strm, {{DNNL_ARG_SRC, mQ}, {DNNL_ARG_WEIGHTS, mKt}, {DNNL_ARG_DST, mS},
                                      {DNNL_ARG_ATTR_MULTIPLE_POST_OP(0) | DNNL_ARG_SRC_1, mSc},
                                      {DNNL_ARG_ATTR_MULTIPLE_POST_OP(1) | DNNL_ARG_SRC_1, mMk}});
                sm_f_p.execute(strm, {{DNNL_ARG_SRC, mS}, {DNNL_ARG_DST, mP}});
                bmm2_p.execute(strm, {{DNNL_ARG_SRC, mP}, {DNNL_ARG_WEIGHTS, mV}, {DNNL_ARG_DST, mO}});
                strm.wait();
            };
            auto run_b = [&]() {
                bmm_dv_p.execute(strm, {{DNNL_ARG_SRC, mPt}, {DNNL_ARG_WEIGHTS, mdO}, {DNNL_ARG_DST, mdV}});
                bmm_dp_p.execute(strm, {{DNNL_ARG_SRC, mdO}, {DNNL_ARG_WEIGHTS, mVt}, {DNNL_ARG_DST, mdP}});
                sm_b_p.execute(strm,   {{DNNL_ARG_DST, mP},  {DNNL_ARG_DIFF_DST, mdP}, {DNNL_ARG_DIFF_SRC, mdS}});
                bmm_dq_p.execute(strm, {{DNNL_ARG_SRC, mdS}, {DNNL_ARG_WEIGHTS, mK}, {DNNL_ARG_DST, mdQ},
                                        {DNNL_ARG_ATTR_MULTIPLE_POST_OP(0) | DNNL_ARG_SRC_1, mSc}});
                bmm_dk_p.execute(strm, {{DNNL_ARG_SRC, mdSt}, {DNNL_ARG_WEIGHTS, mQ}, {DNNL_ARG_DST, mdK},
                                        {DNNL_ARG_ATTR_MULTIPLE_POST_OP(0) | DNNL_ARG_SRC_1, mSc}});
                strm.wait();
            };
            for (int w = 0; w < warmup; ++w) { run_f(); run_b(); }
            std::vector<double> tf, tb;
            for (int it = 0; it < iters; ++it) {
                double t0 = now_ms(); run_f(); double t1 = now_ms(); run_b(); double t2 = now_ms();
                tf.push_back(t1 - t0); tb.push_back(t2 - t1);
            }
            if (nt == 1) { dnn_prim_f1 = median_of(tf); dnn_prim_b1 = median_of(tb); }
            else         { dnn_prim_f2 = median_of(tf); dnn_prim_b2 = median_of(tb); }
        }
        transpose_bhtd_to_bthd(Ob.data(), Ob_ref.data(), sh.B, sh.T, sh.H, sh.dh);
        transpose_bhtd_to_bthd(dQb.data(), dQ_ref.data(), sh.B, sh.T, sh.H, sh.dh);
        rel_o_prim = rel_l2_f32(O2.f32(), Ob_ref.data(), q_sz);
        rel_dq_prim = rel_l2_f32(dQ2.f32(), dQ_ref.data(), q_sz);

        double mkl_f2 = 0.0, mkl_b2 = 0.0;
        {
            set_omp_mkl_threads(2);
            size_t BH = sh.B * sh.H;
            auto run_mkl_f = [&]() {
                for (size_t bh = 0; bh < BH; ++bh) {
                    const float *q = Qb.data() + bh * sh.T * sh.dh;
                    const float *k = Kb.data() + bh * sh.T * sh.dh;
                    const float *v = Vb.data() + bh * sh.T * sh.dh;
                    float *s = S_buf.data() + bh * sh.T * sh.T;
                    float *p = P_buf.data() + bh * sh.T * sh.T;
                    float *o = Ob.data() + bh * sh.T * sh.dh;
                    cblas_sgemm(CblasRowMajor, CblasNoTrans, CblasTrans, (int)sh.T, (int)sh.T, (int)sh.dh,
                                scale, q, (int)sh.dh, k, (int)sh.dh, 0.0f, s, (int)sh.T);
                    #pragma omp parallel for num_threads(2) schedule(static)
                    for (size_t i = 0; i < sh.T; ++i) {
                        float *sr = s + i * sh.T, *pr = p + i * sh.T;
                        size_t len = i + 1;
                        float mx = sr[0];
                        for (size_t j = 1; j < len; ++j) if (sr[j] > mx) mx = sr[j];
                        for (size_t j = 0; j < len; ++j) sr[j] -= mx;
                        vmsExp((MKL_INT)len, sr, pr, VML_LA);
                        float sum = 0.0f;
                        for (size_t j = 0; j < len; ++j) sum += pr[j];
                        float inv = 1.0f / sum;
                        for (size_t j = 0; j < len; ++j) pr[j] *= inv;
                        for (size_t j = len; j < sh.T; ++j) pr[j] = 0.0f;
                    }
                    cblas_sgemm(CblasRowMajor, CblasNoTrans, CblasNoTrans, (int)sh.T, (int)sh.dh, (int)sh.T,
                                1.0f, p, (int)sh.T, v, (int)sh.dh, 0.0f, o, (int)sh.dh);
                }
            };
            auto run_mkl_b = [&]() {
                for (size_t bh = 0; bh < BH; ++bh) {
                    const float *q = Qb.data() + bh * sh.T * sh.dh;
                    const float *k = Kb.data() + bh * sh.T * sh.dh;
                    const float *v = Vb.data() + bh * sh.T * sh.dh;
                    const float *p = P_buf.data() + bh * sh.T * sh.T;
                    const float *do_ = dOb.data() + bh * sh.T * sh.dh;
                    float *dp = dP_buf.data() + bh * sh.T * sh.T;
                    float *ds = dS_buf.data() + bh * sh.T * sh.T;
                    float *dq = dQb.data() + bh * sh.T * sh.dh;
                    float *dk = dKb.data() + bh * sh.T * sh.dh;
                    float *dv = dVb.data() + bh * sh.T * sh.dh;
                    cblas_sgemm(CblasRowMajor, CblasTrans, CblasNoTrans, (int)sh.T, (int)sh.dh, (int)sh.T,
                                1.0f, p, (int)sh.T, do_, (int)sh.dh, 0.0f, dv, (int)sh.dh);
                    cblas_sgemm(CblasRowMajor, CblasNoTrans, CblasTrans, (int)sh.T, (int)sh.T, (int)sh.dh,
                                1.0f, do_, (int)sh.dh, v, (int)sh.dh, 0.0f, dp, (int)sh.T);
                    #pragma omp parallel for num_threads(2) schedule(static)
                    for (size_t i = 0; i < sh.T; ++i) {
                        const float *pr = p + i * sh.T, *dpr = dp + i * sh.T;
                        float *dsr = ds + i * sh.T;
                        size_t len = i + 1;
                        float dot = 0.0f;
                        for (size_t j = 0; j < len; ++j) dot += pr[j] * dpr[j];
                        for (size_t j = 0; j < len; ++j) dsr[j] = pr[j] * (dpr[j] - dot) * scale;
                        for (size_t j = len; j < sh.T; ++j) dsr[j] = 0.0f;
                    }
                    cblas_sgemm(CblasRowMajor, CblasNoTrans, CblasNoTrans, (int)sh.T, (int)sh.dh, (int)sh.T,
                                1.0f, ds, (int)sh.T, k, (int)sh.dh, 0.0f, dq, (int)sh.dh);
                    cblas_sgemm(CblasRowMajor, CblasTrans, CblasNoTrans, (int)sh.T, (int)sh.dh, (int)sh.T,
                                1.0f, ds, (int)sh.T, q, (int)sh.dh, 0.0f, dk, (int)sh.dh);
                }
            };
            for (int w = 0; w < warmup; ++w) { run_mkl_f(); run_mkl_b(); }
            std::vector<double> tf, tb;
            for (int it = 0; it < iters; ++it) {
                double t0 = now_ms(); run_mkl_f(); double t1 = now_ms(); run_mkl_b(); double t2 = now_ms();
                tf.push_back(t1 - t0); tb.push_back(t2 - t1);
            }
            mkl_f2 = median_of(tf); mkl_b2 = median_of(tb);
        }

        size_t o_diffs  = count_bit_diffs_f32(O1.f32(),  O2.f32(),  q_sz);
        size_t dq_diffs = count_bit_diffs_f32(dQ1.f32(), dQ2.f32(), q_sz);
        size_t dk_diffs = count_bit_diffs_f32(dK1.f32(), dK2.f32(), kv_sz);
        size_t dv_diffs = count_bit_diffs_f32(dV1.f32(), dV2.f32(), kv_sz);

        double fwd_pr_pct = (fwd_tot > 0u) ? (100.0 * (double)fwd_pr / (double)fwd_tot) : 0.0;
        double bwd_pr_pct = (bwd_tot > 0u) ? (100.0 * (double)bwd_pr / (double)bwd_tot) : 0.0;

        fprintf(stderr,
                "[KERN_16v4 %21s] 2T ms Fwd/Bwd/Tot: BCIR=%.2f/%.2f/%.2f | oneDNN_Graph=%.2f (%.2fx) | "
                "oneDNN_Prim=%.2f/%.2f/%.2f (%.2fx) | MKL=%.2f/%.2f/%.2f (%.2fx) | TropPrune=%.1f%%/%.1f%% | 1T==2T=%zu/%zu/%zu/%zu | relO=%.2e reldQ=%.2e\n",
                sh.name, bcir_f2, bcir_b2, bcir_f2 + bcir_b2,
                dnn_graph_f2, (dnn_graph_f2 > 0.0) ? (dnn_graph_f2 / bcir_f2) : -1.0,
                dnn_prim_f2, dnn_prim_b2, dnn_prim_f2 + dnn_prim_b2,
                (dnn_prim_f2 + dnn_prim_b2) / (bcir_f2 + bcir_b2),
                mkl_f2, mkl_b2, mkl_f2 + mkl_b2,
                (mkl_f2 + mkl_b2) / (bcir_f2 + bcir_b2),
                fwd_pr_pct, bwd_pr_pct,
                o_diffs, dq_diffs, dk_diffs, dv_diffs, rel_o_prim, rel_dq_prim);

        char buf[2200];
        snprintf(buf, sizeof(buf),
                 "%s  {\"shape\": \"%s\", \"B\": %zu, \"T\": %zu, \"H\": %zu, \"HKV\": %zu, \"dh\": %zu, \"qk_scale\": %.2f, \"clustered\": %d, "
                 "\"bcir_fwd_1t_ms\": %.4f, \"bcir_bwd_1t_ms\": %.4f, \"bcir_fwd_2t_ms\": %.4f, \"bcir_bwd_2t_ms\": %.4f, \"bcir_tot_2t_ms\": %.4f, "
                 "\"onednn_graph_fwd_2t_ms\": %.4f, \"onednn_prim_fwd_1t_ms\": %.4f, \"onednn_prim_bwd_1t_ms\": %.4f, "
                 "\"onednn_prim_fwd_2t_ms\": %.4f, \"onednn_prim_bwd_2t_ms\": %.4f, \"onednn_prim_tot_2t_ms\": %.4f, "
                 "\"mkl_fwd_2t_ms\": %.4f, \"mkl_bwd_2t_ms\": %.4f, \"mkl_tot_2t_ms\": %.4f, "
                 "\"speedup_fwd_vs_onednn_graph\": %.4f, \"speedup_tot_vs_onednn_prim\": %.4f, \"speedup_tot_vs_mkl\": %.4f, "
                 "\"tropical_fwd_blocks_total\": %llu, \"tropical_fwd_blocks_pruned\": %llu, \"tropical_fwd_prune_pct\": %.2f, "
                 "\"tropical_bwd_blocks_total\": %llu, \"tropical_bwd_blocks_pruned\": %llu, \"tropical_bwd_prune_pct\": %.2f, "
                 "\"bcir_heap_bytes\": 0, \"bcir_lse_bytes\": %zu, \"onednn_mkl_ot2_bytes\": %zu, "
                 "\"bit_diffs_1t_2t\": {\"O\": %zu, \"dQ\": %zu, \"dK\": %zu, \"dV\": %zu}, "
                 "\"rel_l2_o_vs_onednn\": %.3e, \"rel_l2_o_vs_graph\": %.3e, \"rel_l2_dq_vs_onednn\": %.3e}",
                 first ? "" : ",\n",
                 sh.name, sh.B, sh.T, sh.H, sh.HKV, sh.dh, sh.qk_scale, sh.clustered,
                 bcir_f1, bcir_b1, bcir_f2, bcir_b2, bcir_f2 + bcir_b2,
                 dnn_graph_f2, dnn_prim_f1, dnn_prim_b1,
                 dnn_prim_f2, dnn_prim_b2, dnn_prim_f2 + dnn_prim_b2,
                 mkl_f2, mkl_b2, mkl_f2 + mkl_b2,
                 (dnn_graph_f2 > 0.0) ? (dnn_graph_f2 / bcir_f2) : -1.0,
                 (dnn_prim_f2 + dnn_prim_b2) / (bcir_f2 + bcir_b2),
                 (mkl_f2 + mkl_b2) / (bcir_f2 + bcir_b2),
                 (unsigned long long)fwd_tot, (unsigned long long)fwd_pr, fwd_pr_pct,
                 (unsigned long long)bwd_tot, (unsigned long long)bwd_pr, bwd_pr_pct,
                 lse_sz * sizeof(float), attn_mat_bytes * 4u,
                 o_diffs, dq_diffs, dk_diffs, dv_diffs,
                 rel_o_prim, rel_o_graph, rel_dq_prim);
        out += buf;
        first = false;
    }
    out += "\n]";
    return out;
}

/* ============================================================================
 * 4. KERN_14 (MPK FP64), KERN_15 (Plucker Wedge), KERN_17 (Q15 Top-K vs MKL)
 * ============================================================================ */
static std::string bench_kern14_15_17(int warmup, int iters) {
    size_t B = 8, T = 256, H = 4, S = 16, dh = 64;
    size_t qsz = B * T * H * dh;
    SplitMix rng(9001);
    std::vector<float> q(qsz), k(qsz), v(qsz), rpre(B * T * H), dy(qsz);
    std::vector<float> tr(H * S * S), u(H * S * dh), qn(H), p0(H), br(H);
    for (auto &x : q) x = rng.next_f32(0.5f);
    for (auto &x : k) x = rng.next_f32(0.5f);
    for (auto &x : v) x = rng.next_f32(0.5f);
    for (auto &x : rpre) x = rng.next_f32(0.5f);
    for (auto &x : dy) x = rng.next_f32(0.5f);
    for (auto &x : tr) x = rng.next_f32(0.2f);
    for (auto &x : u) x = rng.next_f32(0.2f);
    for (auto &x : qn) x = -2.0f;
    for (auto &x : p0) x = -1.0f;
    for (auto &x : br) x = -1.0f;

    size_t ws_d = bcir_asm_avx2_mpk_scan_ws_doubles(B, T, H, S, dh);
    std::vector<double> ws(ws_d);
    std::vector<float> y1(qsz), y2(qsz), dq1(qsz), dq2(qsz), dk(qsz), dv(qsz), dr(B * T * H);
    std::vector<float> dtr(H * S * S), du(H * S * dh), dqn(H), dp0(H), dbr(H);
    double k14_f1 = 0, k14_b1 = 0, k14_f2 = 0, k14_b2 = 0;
    for (int nt : {1, 2}) {
        void *pmem = nullptr;
        bcir_tensor_pool *pool = make_pool((size_t)nt, &pmem, true);
        float *yo = (nt == 1) ? y1.data() : y2.data();
        float *dqo = (nt == 1) ? dq1.data() : dq2.data();
        for (int w = 0; w < warmup; ++w) {
            bcir_asm_avx2_mpk_scan_fwd_pool(pool, B, T, H, S, dh, q.data(), k.data(), v.data(), rpre.data(),
                                            tr.data(), u.data(), qn.data(), p0.data(), br.data(), yo, ws.data());
            memset(dtr.data(), 0, dtr.size() * 4); memset(du.data(), 0, du.size() * 4);
            memset(dqn.data(), 0, dqn.size() * 4); memset(dp0.data(), 0, dp0.size() * 4); memset(dbr.data(), 0, dbr.size() * 4);
            bcir_asm_avx2_mpk_scan_bwd_pool(pool, B, T, H, S, dh, q.data(), k.data(), v.data(), rpre.data(),
                                            tr.data(), u.data(), qn.data(), p0.data(), br.data(), dy.data(),
                                            dqo, dk.data(), dv.data(), dr.data(),
                                            dtr.data(), du.data(), dqn.data(), dp0.data(), dbr.data(), ws.data());
        }
        std::vector<double> tf, tb;
        for (int it = 0; it < iters; ++it) {
            double t0 = now_ms();
            bcir_asm_avx2_mpk_scan_fwd_pool(pool, B, T, H, S, dh, q.data(), k.data(), v.data(), rpre.data(),
                                            tr.data(), u.data(), qn.data(), p0.data(), br.data(), yo, ws.data());
            double t1 = now_ms();
            memset(dtr.data(), 0, dtr.size() * 4); memset(du.data(), 0, du.size() * 4);
            memset(dqn.data(), 0, dqn.size() * 4); memset(dp0.data(), 0, dp0.size() * 4); memset(dbr.data(), 0, dbr.size() * 4);
            bcir_asm_avx2_mpk_scan_bwd_pool(pool, B, T, H, S, dh, q.data(), k.data(), v.data(), rpre.data(),
                                            tr.data(), u.data(), qn.data(), p0.data(), br.data(), dy.data(),
                                            dqo, dk.data(), dv.data(), dr.data(),
                                            dtr.data(), du.data(), dqn.data(), dp0.data(), dbr.data(), ws.data());
            double t2 = now_ms();
            tf.push_back(t1 - t0); tb.push_back(t2 - t1);
        }
        if (nt == 1) { k14_f1 = median_of(tf); k14_b1 = median_of(tb); }
        else         { k14_f2 = median_of(tf); k14_b2 = median_of(tb); }
        free_pool(pool, pmem);
    }
    size_t k14_y_diffs = count_bit_diffs_f32(y1.data(), y2.data(), qsz);
    size_t k14_dq_diffs = count_bit_diffs_f32(dq1.data(), dq2.data(), qsz);

    size_t R = 22, P = R * (R - 1) / 2;
    std::vector<float> wz(B * T * R), wv(B * T * R), wp1(B * T * P), wp2(B * T * P), wc(B * T * R);
    std::vector<float> dwp(B * T * P), dwc(B * T * R), dwz1(B * T * R), dwz2(B * T * R);
    for (auto &x : wz) x = rng.next_f32(0.5f);
    for (auto &x : dwp) x = rng.next_f32(0.5f);
    for (auto &x : dwc) x = rng.next_f32(0.5f);
    double k15_f1 = 0, k15_b1 = 0, k15_f2 = 0, k15_b2 = 0;
    for (int nt : {1, 2}) {
        void *pmem = nullptr;
        bcir_tensor_pool *pool = make_pool((size_t)nt, &pmem, true);
        float *wpo = (nt == 1) ? wp1.data() : wp2.data();
        float *dzo = (nt == 1) ? dwz1.data() : dwz2.data();
        for (int w = 0; w < warmup; ++w) {
            bcir_asm_avx2_wedge_fwd_pool(pool, B, T, R, wz.data(), wv.data(), wpo, wc.data());
            bcir_asm_avx2_wedge_bwd_pool(pool, B, T, R, wz.data(), wv.data(), wpo, dwp.data(), dwc.data(), dzo);
        }
        std::vector<double> tf, tb;
        for (int it = 0; it < iters; ++it) {
            double t0 = now_ms();
            bcir_asm_avx2_wedge_fwd_pool(pool, B, T, R, wz.data(), wv.data(), wpo, wc.data());
            double t1 = now_ms();
            bcir_asm_avx2_wedge_bwd_pool(pool, B, T, R, wz.data(), wv.data(), wpo, dwp.data(), dwc.data(), dzo);
            double t2 = now_ms();
            tf.push_back(t1 - t0); tb.push_back(t2 - t1);
        }
        if (nt == 1) { k15_f1 = median_of(tf); k15_b1 = median_of(tb); }
        else         { k15_f2 = median_of(tf); k15_b2 = median_of(tb); }
        free_pool(pool, pmem);
    }
    size_t k15_p_diffs = count_bit_diffs_f32(wp1.data(), wp2.data(), B * T * P);
    size_t k15_z_diffs = count_bit_diffs_f32(dwz1.data(), dwz2.data(), B * T * R);

    size_t n_cands = 16384, dim = 64, topk = 8;
    std::vector<int16_t> cands_q15(n_cands * dim), q_q15(dim);
    std::vector<uint8_t> eligible(n_cands, 1u);
    std::vector<float> cands_f32(n_cands * dim), q_f32(dim), c_norm2(n_cands), dots(n_cands);
    for (size_t i = 0; i < n_cands * dim; ++i) {
        int16_t v16 = (int16_t)((int)(rng.next_u64() % 20001) - 10000);
        cands_q15[i] = v16;
        cands_f32[i] = (float)v16;
    }
    for (size_t c = 0; c < n_cands; ++c) {
        double s2 = 0.0;
        for (size_t d = 0; d < dim; ++d) { double x = cands_f32[c * dim + d]; s2 += x * x; }
        c_norm2[c] = (float)s2;
    }
    for (size_t d = 0; d < dim; ++d) {
        int16_t v16 = (int16_t)((int)(rng.next_u64() % 20001) - 10000);
        q_q15[d] = v16;
        q_f32[d] = (float)v16;
    }
    std::vector<bcir_asm_q15_match> q15_matches(topk);
    size_t q15_count = 0;
    for (int w = 0; w < warmup * 4; ++w)
        bcir_asm_avx2_q15_topk(q_q15.data(), cands_q15.data(), eligible.data(), n_cands, dim, topk, q15_matches.data(), topk, &q15_count);
    std::vector<double> t_q15_v, t_mkl_v;
    for (int it = 0; it < iters * 4; ++it) {
        double t0 = now_ms();
        bcir_asm_avx2_q15_topk(q_q15.data(), cands_q15.data(), eligible.data(), n_cands, dim, topk, q15_matches.data(), topk, &q15_count);
        t_q15_v.push_back((now_ms() - t0) * 1000.0);
    }
    double k17_us = median_of(t_q15_v);

    set_omp_mkl_threads(1);
    auto run_mkl_l2 = [&]() {
        cblas_sgemv(CblasRowMajor, CblasNoTrans, (int)n_cands, (int)dim, -2.0f,
                    cands_f32.data(), (int)dim, q_f32.data(), 1, 0.0f, dots.data(), 1);
        float qn2 = 0.0f;
        for (size_t d = 0; d < dim; ++d) qn2 += q_f32[d] * q_f32[d];
        std::vector<std::pair<float, uint32_t>> best;
        best.reserve(topk + 1);
        for (size_t c = 0; c < n_cands; ++c) {
            float dist = c_norm2[c] + qn2 + dots[c];
            if (best.size() < topk || dist < best.back().first) {
                best.push_back({dist, (uint32_t)c});
                size_t k = best.size() - 1;
                while (k > 0 && best[k].first < best[k - 1].first) { std::swap(best[k], best[k - 1]); --k; }
                if (best.size() > topk) best.pop_back();
            }
        }
    };
    for (int w = 0; w < warmup * 4; ++w) run_mkl_l2();
    for (int it = 0; it < iters * 4; ++it) {
        double t0 = now_ms();
        run_mkl_l2();
        t_mkl_v.push_back((now_ms() - t0) * 1000.0);
    }
    double mkl_l2_1t_us = median_of(t_mkl_v);

    int exact_match = (q15_count == topk) ? 1 : 0;
    for (size_t k = 0; k < q15_count; ++k) {
        uint64_t ref_d = 0;
        const int16_t *cand = cands_q15.data() + (size_t)q15_matches[k].index * dim;
        for (size_t d = 0; d < dim; ++d) {
            int64_t diff = (int64_t)q_q15[d] - (int64_t)cand[d];
            ref_d += (uint64_t)(diff * diff);
        }
        if (ref_d != q15_matches[k].squared_distance) exact_match = 0;
    }

    /* KERN_14 v4 sharp Tropical (max,+) FP64 regime (gap > 42 bypass) */
    std::vector<float> tr_trop(H * S * S), u_trop(H * S * dh);
    for (size_t i = 0; i < tr_trop.size(); ++i) tr_trop[i] = tr[i] * 300.0f;
    for (size_t i = 0; i < u_trop.size(); ++i)  u_trop[i]  = u[i] * 25.0f;
    double k14_trop_f2 = 0.0, k14_trop_b2 = 0.0;
    {
        void *pmem2 = nullptr;
        bcir_tensor_pool *pool2 = make_pool(2, &pmem2, true);
        for (int w = 0; w < warmup; ++w) {
            bcir_asm_avx2_mpk_scan_fwd_pool(pool2, B, T, H, S, dh, q.data(), k.data(), v.data(), rpre.data(),
                tr_trop.data(), u_trop.data(), qn.data(), p0.data(), br.data(), y2.data(), ws.data());
            bcir_asm_avx2_mpk_scan_bwd_pool(pool2, B, T, H, S, dh, q.data(), k.data(), v.data(), rpre.data(),
                tr_trop.data(), u_trop.data(), qn.data(), p0.data(), br.data(), dy.data(),
                dq2.data(), dk.data(), dv.data(), dr.data(), dtr.data(), du.data(), dqn.data(), dp0.data(), dbr.data(), ws.data());
        }
        std::vector<double> tf, tb;
        for (int it = 0; it < iters; ++it) {
            double t0 = now_ms();
            bcir_asm_avx2_mpk_scan_fwd_pool(pool2, B, T, H, S, dh, q.data(), k.data(), v.data(), rpre.data(),
                tr_trop.data(), u_trop.data(), qn.data(), p0.data(), br.data(), y2.data(), ws.data());
            double t1 = now_ms();
            bcir_asm_avx2_mpk_scan_bwd_pool(pool2, B, T, H, S, dh, q.data(), k.data(), v.data(), rpre.data(),
                tr_trop.data(), u_trop.data(), qn.data(), p0.data(), br.data(), dy.data(),
                dq2.data(), dk.data(), dv.data(), dr.data(), dtr.data(), du.data(), dqn.data(), dp0.data(), dbr.data(), ws.data());
            double t2 = now_ms();
            tf.push_back(t1 - t0); tb.push_back(t2 - t1);
        }
        k14_trop_f2 = median_of(tf); k14_trop_b2 = median_of(tb);
        free_pool(pool2, pmem2);
    }

    /* KERN_17 v4 monotonic partial-sum early-exit at dim = 256 (> 64 chunk) */
    size_t dim256 = 256;
    std::vector<int16_t> q_q15_256(dim256), cands_q15_256(n_cands * dim256);
    std::vector<float> q_f32_256(dim256), cands_f32_256(n_cands * dim256), c_norm2_256(n_cands);
    for (size_t d = 0; d < dim256; ++d) {
        q_q15_256[d] = (int16_t)(rng.next_f32(16000.0f));
        q_f32_256[d] = (float)q_q15_256[d];
    }
    for (size_t c = 0; c < n_cands; ++c) {
        float n2 = 0.0f;
        for (size_t d = 0; d < dim256; ++d) {
            int16_t val = (c < 16u) ? (int16_t)(q_q15_256[d] + (int16_t)rng.next_f32(250.0f))
                                    : (int16_t)(rng.next_f32(16000.0f));
            cands_q15_256[c * dim256 + d] = val;
            float fv = (float)val;
            cands_f32_256[c * dim256 + d] = fv;
            n2 += fv * fv;
        }
        c_norm2_256[c] = n2;
    }
    for (int w = 0; w < warmup * 4; ++w)
        bcir_asm_avx2_q15_topk(q_q15_256.data(), cands_q15_256.data(), eligible.data(), n_cands, dim256, topk, q15_matches.data(), topk, &q15_count);
    std::vector<double> t_q15_256_v, t_mkl_256_v;
    for (int it = 0; it < iters * 4; ++it) {
        double t0 = now_ms();
        bcir_asm_avx2_q15_topk(q_q15_256.data(), cands_q15_256.data(), eligible.data(), n_cands, dim256, topk, q15_matches.data(), topk, &q15_count);
        t_q15_256_v.push_back((now_ms() - t0) * 1000.0);
    }
    double k17_256_us = median_of(t_q15_256_v);
    set_omp_mkl_threads(1);
    auto run_mkl_l2_256 = [&]() {
        cblas_sgemv(CblasRowMajor, CblasNoTrans, (int)n_cands, (int)dim256, -2.0f,
                    cands_f32_256.data(), (int)dim256, q_f32_256.data(), 1, 0.0f, dots.data(), 1);
        float qn2 = 0.0f;
        for (size_t d = 0; d < dim256; ++d) qn2 += q_f32_256[d] * q_f32_256[d];
        std::vector<std::pair<float, uint32_t>> best;
        best.reserve(topk + 1);
        for (size_t c = 0; c < n_cands; ++c) {
            float dist = c_norm2_256[c] + qn2 + dots[c];
            if (best.size() < topk || dist < best.back().first) {
                best.push_back({dist, (uint32_t)c});
                size_t k = best.size() - 1;
                while (k > 0 && best[k].first < best[k - 1].first) { std::swap(best[k], best[k - 1]); --k; }
                if (best.size() > topk) best.pop_back();
            }
        }
    };
    for (int w = 0; w < warmup * 4; ++w) run_mkl_l2_256();
    for (int it = 0; it < iters * 4; ++it) {
        double t0 = now_ms();
        run_mkl_l2_256();
        t_mkl_256_v.push_back((now_ms() - t0) * 1000.0);
    }
    double mkl_l2_256_us = median_of(t_mkl_256_v);

    fprintf(stderr,
            "[KERN_14 MPK B8xT256] dense=%.2f/%.2f (%.2f) trop=%.2f/%.2f (%.2f, %.2fx) | [KERN_15 WDG] %.2f/%.2f (%.2f) | [KERN_17] d64=%.1f vs %.1f us, d256=%.1f vs %.1f us (%.2fx)\n",
            k14_f2, k14_b2, k14_f2 + k14_b2, k14_trop_f2, k14_trop_b2, k14_trop_f2 + k14_trop_b2,
            (k14_f2 + k14_b2) / (k14_trop_f2 + k14_trop_b2),
            k15_f2, k15_b2, k15_f2 + k15_b2, k17_us, mkl_l2_1t_us, k17_256_us, mkl_l2_256_us, mkl_l2_256_us / k17_256_us);

    char buf[2200];
    snprintf(buf, sizeof(buf),
             "{\n"
             "  \"kern14_mpk_l1\": {\"B\": %zu, \"T\": %zu, \"H\": %zu, \"S\": %zu, \"dh\": %zu, "
             "\"fwd_1t_ms\": %.4f, \"bwd_1t_ms\": %.4f, \"fwd_2t_ms\": %.4f, \"bwd_2t_ms\": %.4f, \"tot_2t_ms\": %.4f, "
             "\"trop_fwd_2t_ms\": %.4f, \"trop_bwd_2t_ms\": %.4f, \"trop_tot_2t_ms\": %.4f, \"trop_speedup_vs_dense\": %.4f, "
             "\"scale_1t_to_2t\": %.4f, \"bit_diffs_1t_2t\": {\"y\": %zu, \"dq\": %zu}},\n"
             "  \"kern15_wedge_l1\": {\"B\": %zu, \"T\": %zu, \"R\": %zu, "
             "\"fwd_1t_ms\": %.4f, \"bwd_1t_ms\": %.4f, \"fwd_2t_ms\": %.4f, \"bwd_2t_ms\": %.4f, \"tot_2t_ms\": %.4f, "
             "\"scale_1t_to_2t\": %.4f, \"bit_diffs_1t_2t\": {\"p\": %zu, \"dz\": %zu}},\n"
             "  \"kern17_q15_topk\": {\"n_cands\": %zu, \"dim\": %zu, \"topk\": %zu, "
             "\"bcir_q15_us\": %.2f, \"mkl_fp32_1t_us\": %.2f, \"speedup_vs_mkl_fp32\": %.4f, "
             "\"dim256_bcir_q15_us\": %.2f, \"dim256_mkl_fp32_1t_us\": %.2f, \"dim256_speedup_vs_mkl_fp32\": %.4f, "
             "\"exact_int64_verified\": %d, \"bcir_table_mib\": %.3f, \"fp32_table_mib\": %.3f}\n"
             "}",
             B, T, H, S, dh, k14_f1, k14_b1, k14_f2, k14_b2, k14_f2 + k14_b2,
             k14_trop_f2, k14_trop_b2, k14_trop_f2 + k14_trop_b2, (k14_f2 + k14_b2) / (k14_trop_f2 + k14_trop_b2),
             (k14_f1 + k14_b1) / (k14_f2 + k14_b2), k14_y_diffs, k14_dq_diffs,
             B, T, R, k15_f1, k15_b1, k15_f2, k15_b2, k15_f2 + k15_b2,
             (k15_f1 + k15_b1) / (k15_f2 + k15_b2), k15_p_diffs, k15_z_diffs,
             n_cands, dim, topk, k17_us, mkl_l2_1t_us, mkl_l2_1t_us / k17_us,
             k17_256_us, mkl_l2_256_us, mkl_l2_256_us / k17_256_us, exact_match,
             (double)(n_cands * dim * 2) / (1024.0 * 1024.0), (double)(n_cands * dim * 4) / (1024.0 * 1024.0));
    return std::string(buf);
}

/* ============================================================================
 * 5. KERN_8 v4 (F16C), KERN_18 v4 (FP32) & KERN_21 (Q8_0) 4K GQA Decode
 * ============================================================================ */
static void scalar_gqa_hm_fp32_decode_ref(
    size_t H, size_t HKV, size_t dh, size_t n_ctx, size_t max_ctx, float scale,
    const float *q, const float *k_hm, const float *v_hm, float *out) {
    size_t grp = H / HKV;
    for (size_t h = 0; h < H; ++h) {
        size_t kvh = h / grp;
        const float *qh = q + h * dh;
        const float *kh = k_hm + kvh * max_ctx * dh;
        const float *vh = v_hm + kvh * max_ctx * dh;
        float *oh = out + h * dh;
        memset(oh, 0, dh * sizeof(float));
        float m = -1e30f, l = 0.0f;
        for (size_t t = 0; t < n_ctx; ++t) {
            const float *kt = kh + t * dh;
            const float *vt = vh + t * dh;
            float dot = 0.0f;
            for (size_t c = 0; c < dh; ++c) dot += qh[c] * kt[c];
            float s = dot * scale;
            float mn = (s > m) ? s : m;
            float alpha = (t == 0u) ? 0.0f : expf(m - mn);
            float p = expf(s - mn);
            for (size_t c = 0; c < dh; ++c) oh[c] = oh[c] * alpha + p * vt[c];
            l = l * alpha + p;
            m = mn;
        }
        float inv = 1.0f / l;
        for (size_t c = 0; c < dh; ++c) oh[c] *= inv;
    }
}

static std::string bench_kern8_kern18_decode(int warmup, int iters) {
    size_t H = 4, HKV = 2, dh = 64, max_ctx = 4096, n_ctx = 4096;
    size_t nb = bcir_asm_q8_blocks_per_row(dh);
    float scale = 1.0f / sqrtf((float)dh);
    SplitMix rng(409618ULL);
    std::vector<float> q(H * dh);
    ThpBuf k_hm(HKV * max_ctx * dh * 4u, true), v_hm(HKV * max_ctx * dh * 4u, true);
    for (auto &x : q) x = rng.next_f32(0.5f);
    for (size_t i = 0; i < HKV * max_ctx * dh; ++i) {
        k_hm.f32()[i] = rng.next_f32(0.5f);
        v_hm.f32()[i] = rng.next_f32(0.5f);
    }

    std::vector<uint16_t> k_f16(HKV * max_ctx * dh), v_f16(HKV * max_ctx * dh);
    bcir_asm_avx2_f16c_pack_fp16(k_f16.size(), k_hm.f32(), k_f16.data());
    bcir_asm_avx2_f16c_pack_fp16(v_f16.size(), v_hm.f32(), v_f16.data());

    std::vector<int8_t> k_q8(HKV * max_ctx * nb * BCIR_ASM_Q8_BLK), v_q8(HKV * max_ctx * nb * BCIR_ASM_Q8_BLK);
    std::vector<float> k_sc(HKV * max_ctx * nb), v_sc(HKV * max_ctx * nb);
    for (size_t h = 0; h < HKV; ++h) {
        for (size_t t = 0; t < max_ctx; ++t) {
            size_t row = h * max_ctx + t;
            bcir_asm_avx2_q8_kv_pack_row(dh, k_hm.f32() + row * dh, k_q8.data() + row * nb * BCIR_ASM_Q8_BLK, k_sc.data() + row * nb);
            bcir_asm_avx2_q8_kv_pack_row(dh, v_hm.f32() + row * dh, v_q8.data() + row * nb * BCIR_ASM_Q8_BLK, v_sc.data() + row * nb);
        }
    }

    std::vector<float> o_ref(H * dh), o_f32_1(H * dh), o_f32_2(H * dh);
    std::vector<float> o_f16_1(H * dh), o_f16_2(H * dh);
    std::vector<float> o_q8_1(H * dh),  o_q8_2(H * dh);
    scalar_gqa_hm_fp32_decode_ref(H, HKV, dh, n_ctx, max_ctx, scale, q.data(), k_hm.f32(), v_hm.f32(), o_ref.data());

    for (int w = 0; w < warmup * 4; ++w)
        scalar_gqa_hm_fp32_decode_ref(H, HKV, dh, n_ctx, max_ctx, scale, q.data(), k_hm.f32(), v_hm.f32(), o_ref.data());
    std::vector<double> ts;
    for (int it = 0; it < iters * 8; ++it) {
        double t0 = now_ms();
        scalar_gqa_hm_fp32_decode_ref(H, HKV, dh, n_ctx, max_ctx, scale, q.data(), k_hm.f32(), v_hm.f32(), o_ref.data());
        ts.push_back((now_ms() - t0) * 1000.0);
    }
    double scalar_f32_us = median_of(ts);

    double k18_1t_us = 0.0, k18_2t_us = 0.0, k8_1t_us = 0.0, k8_2t_us = 0.0, k21_1t_us = 0.0, k21_2t_us = 0.0;
    for (int nt : {1, 2}) {
        void *pmem = nullptr;
        bcir_tensor_pool *pool = make_pool((size_t)nt, &pmem, true);
        float *o16 = (nt == 1) ? o_f16_1.data() : o_f16_2.data();
        for (int w = 0; w < warmup * 4; ++w)
            bcir_asm_avx2_gqa_headmajor_f16c_decode_pool(pool, H, HKV, dh, n_ctx, max_ctx, scale, q.data(), k_f16.data(), v_f16.data(), o16);
        ts.clear();
        for (int it = 0; it < iters * 8; ++it) {
            double t0 = now_ms();
            bcir_asm_avx2_gqa_headmajor_f16c_decode_pool(pool, H, HKV, dh, n_ctx, max_ctx, scale, q.data(), k_f16.data(), v_f16.data(), o16);
            ts.push_back((now_ms() - t0) * 1000.0);
        }
        if (nt == 1) k8_1t_us = median_of(ts); else k8_2t_us = median_of(ts);

        float *o32 = (nt == 1) ? o_f32_1.data() : o_f32_2.data();
        for (int w = 0; w < warmup * 4; ++w)
            bcir_asm_avx2_gqa_headmajor_fp32_decode_pool(pool, H, HKV, dh, n_ctx, max_ctx, scale, q.data(), k_hm.f32(), v_hm.f32(), o32);
        ts.clear();
        for (int it = 0; it < iters * 8; ++it) {
            double t0 = now_ms();
            bcir_asm_avx2_gqa_headmajor_fp32_decode_pool(pool, H, HKV, dh, n_ctx, max_ctx, scale, q.data(), k_hm.f32(), v_hm.f32(), o32);
            ts.push_back((now_ms() - t0) * 1000.0);
        }
        if (nt == 1) k18_1t_us = median_of(ts); else k18_2t_us = median_of(ts);

        float *oq8 = (nt == 1) ? o_q8_1.data() : o_q8_2.data();
        for (int w = 0; w < warmup * 4; ++w)
            bcir_asm_avx2_gqa_headmajor_q8_decode_pool(pool, H, HKV, dh, n_ctx, max_ctx, scale, q.data(), k_q8.data(), k_sc.data(), v_q8.data(), v_sc.data(), oq8);
        ts.clear();
        for (int it = 0; it < iters * 8; ++it) {
            double t0 = now_ms();
            bcir_asm_avx2_gqa_headmajor_q8_decode_pool(pool, H, HKV, dh, n_ctx, max_ctx, scale, q.data(), k_q8.data(), k_sc.data(), v_q8.data(), v_sc.data(), oq8);
            ts.push_back((now_ms() - t0) * 1000.0);
        }
        if (nt == 1) k21_1t_us = median_of(ts); else k21_2t_us = median_of(ts);
        free_pool(pool, pmem);
    }

    size_t k8_diffs  = count_bit_diffs_f32(o_f16_1.data(), o_f16_2.data(), H * dh);
    size_t k18_diffs = count_bit_diffs_f32(o_f32_1.data(), o_f32_2.data(), H * dh);
    size_t k21_diffs = count_bit_diffs_f32(o_q8_1.data(),  o_q8_2.data(),  H * dh);
    double rel_k18 = rel_l2_f32(o_f32_2.data(), o_ref.data(), H * dh);
    double rel_k8  = rel_l2_f32(o_f16_2.data(), o_ref.data(), H * dh);
    double rel_k21 = rel_l2_f32(o_q8_2.data(),  o_ref.data(), H * dh);

    fprintf(stderr,
            "[KERN_8/18/21v4 4K_DEC] Scalar=%.1f us | KERN_18 FP32 2T=%.1f us (%.2fx, rel=%.2e) | "
            "KERN_8 F16C 2T=%.1f us (%.2fx, rel=%.2e) | KERN_21 Q8_0 1T=%.1f 2T=%.1f us (%.2fx vs scalar, 1T==2T=%zu, rel=%.2e)\n",
            scalar_f32_us, k18_2t_us, scalar_f32_us / k18_2t_us, rel_k18,
            k8_2t_us, scalar_f32_us / k8_2t_us, rel_k8,
            k21_1t_us, k21_2t_us, scalar_f32_us / k21_2t_us, k21_diffs, rel_k21);

    char buf[1400];
    snprintf(buf, sizeof(buf),
             "{\"H\": %zu, \"HKV\": %zu, \"dh\": %zu, \"n_ctx\": %zu, \"has_kern18\": 1, \"has_kern21\": 1, "
             "\"scalar_fp32_1t_us\": %.2f, \"kern18_fp32_1t_us\": %.2f, \"kern18_fp32_2t_us\": %.2f, "
             "\"kern18_speedup_vs_scalar\": %.4f, \"kern18_1t_2t_bit_diffs\": %zu, \"kern18_rel_l2\": %.3e, "
             "\"kern8_f16c_1t_us\": %.2f, \"kern8_f16c_2t_us\": %.2f, \"kern8_1t_2t_bit_diffs\": %zu, \"kern8_rel_l2\": %.3e, "
             "\"kern21_q8_1t_us\": %.2f, \"kern21_q8_2t_us\": %.2f, \"kern21_speedup_vs_scalar\": %.4f, "
             "\"kern21_speedup_vs_fp32\": %.4f, \"kern21_1t_2t_bit_diffs\": %zu, \"kern21_rel_l2\": %.3e, "
             "\"kv_layer_fp32_mib\": %.3f, \"kv_layer_f16c_mib\": %.3f, \"kv_layer_q8_mib\": %.3f}",
             H, HKV, dh, n_ctx, scalar_f32_us, k18_1t_us, k18_2t_us, scalar_f32_us / k18_2t_us, k18_diffs, rel_k18,
             k8_1t_us, k8_2t_us, k8_diffs, rel_k8,
             k21_1t_us, k21_2t_us, scalar_f32_us / k21_2t_us, k18_2t_us / k21_2t_us, k21_diffs, rel_k21,
             (double)(2u * HKV * max_ctx * dh * 4u) / (1024.0 * 1024.0),
             (double)(2u * HKV * max_ctx * dh * 2u) / (1024.0 * 1024.0),
             (double)(2u * HKV * max_ctx * nb * 36u) / (1024.0 * 1024.0));
    return std::string(buf);
}

/* ============================================================================
 * 6. KERN_19 Q8_0 (vpmaddubsw+vpmaddwd) vs KERN_7 F16C vs KERN_6 FP32 vs MKL
 *    + Fused SwiGLU Decode GEMV (FP32 / F16C / Q8_0)
 * ============================================================================ */
static std::string bench_kern19_q8_gemv(int warmup, int iters) {
    struct GemvShape { const char *name; size_t rows, cols; };
    const GemvShape shapes[] = {
        {"L1_WO_256x256",       256, 256},
        {"L1_QKV_512x256",      512, 256},
        {"L1_FFN_688x256",      688, 256},
        {"L1_GU_1376x256",     1376, 256},
        {"L1_LMH_4096x256",    4096, 256},
    };
    std::string out = "{\n  \"gemv_shapes\": [\n";
    bool first = true;
    for (const auto &sh : shapes) {
        SplitMix rng(19000ULL + sh.rows * 31 + sh.cols);
        std::vector<float> W(sh.rows * sh.cols), x(sh.cols);
        for (auto &v : W) v = rng.next_f32(0.4f);
        for (auto &v : x) v = rng.next_f32(0.8f);

        std::vector<uint16_t> W16(sh.rows * sh.cols);
        bcir_asm_avx2_f16c_pack_fp16(W.size(), W.data(), W16.data());
        size_t nb = bcir_asm_q8_blocks_per_row(sh.cols);
        std::vector<int8_t> Wq8(sh.rows * nb * 32u);
        std::vector<float> Wsc(sh.rows * nb);
        bcir_asm_avx2_q8_pack_weights(sh.rows, sh.cols, W.data(), Wq8.data(), Wsc.data());

        std::vector<float> y_f32_1(sh.rows), y_f32_2(sh.rows);
        std::vector<float> y_f16_1(sh.rows), y_f16_2(sh.rows);
        std::vector<float> y_q8_1(sh.rows),  y_q8_2(sh.rows), y_mkl(sh.rows);

        int n_rep = (sh.rows <= 1024) ? (iters * 40) : (iters * 12);
        auto bench_us = [&](auto fn) -> double {
            for (int w = 0; w < warmup * 10; ++w) fn();
            std::vector<double> ts;
            for (int it = 0; it < n_rep; ++it) {
                double t0 = now_ms();
                fn();
                ts.push_back((now_ms() - t0) * 1000.0);
            }
            return median_of(ts);
        };

        bcir_asm_avx2_fp32_gemv_pool(nullptr, sh.rows, sh.cols, W.data(), x.data(), y_f32_1.data());
        bcir_asm_avx2_f16c_gemv_pool(nullptr, sh.rows, sh.cols, W16.data(), x.data(), y_f16_1.data());
        bcir_asm_avx2_q8_gemv_pool(nullptr, sh.rows, sh.cols, Wq8.data(), Wsc.data(), x.data(), y_q8_1.data());

        void *pmem2 = nullptr;
        bcir_tensor_pool *pool2 = make_pool(2, &pmem2, true);
        double t_f32_2 = bench_us([&]() { bcir_asm_avx2_fp32_gemv_pool(pool2, sh.rows, sh.cols, W.data(), x.data(), y_f32_2.data()); });
        double t_f16_2 = bench_us([&]() { bcir_asm_avx2_f16c_gemv_pool(pool2, sh.rows, sh.cols, W16.data(), x.data(), y_f16_2.data()); });
        double t_q8_2  = bench_us([&]() { bcir_asm_avx2_q8_gemv_pool(pool2, sh.rows, sh.cols, Wq8.data(), Wsc.data(), x.data(), y_q8_2.data()); });
        free_pool(pool2, pmem2);

        set_omp_mkl_threads(2);
        double t_mkl_2 = bench_us([&]() {
            cblas_sgemv(CblasRowMajor, CblasNoTrans, (int)sh.rows, (int)sh.cols, 1.0f,
                        W.data(), (int)sh.cols, x.data(), 1, 0.0f, y_mkl.data(), 1);
        });

        size_t q8_diffs = count_bit_diffs_f32(y_q8_1.data(), y_q8_2.data(), sh.rows);
        double rel_f16 = rel_l2_f32(y_f16_2.data(), y_f32_2.data(), sh.rows);
        double rel_q8  = rel_l2_f32(y_q8_2.data(),  y_f32_2.data(), sh.rows);
        double q8_kib  = (double)(sh.rows * nb * 36u) / 1024.0;
        double f16_kib = (double)(sh.rows * sh.cols * 2u) / 1024.0;
        double f32_kib = (double)(sh.rows * sh.cols * 4u) / 1024.0;

        fprintf(stderr,
                "[KERN_19 %16s] 2T us: FP32=%.2f F16C=%.2f Q8_0=%.2f MKL=%.2f | Q8_vs_FP32=%.2fx Q8_vs_MKL=%.2fx | "
                "1T==2T=%zu rel_q8=%.2e | KiB: %.0f/%.0f/%.0f\n",
                sh.name, t_f32_2, t_f16_2, t_q8_2, t_mkl_2, t_f32_2 / t_q8_2, t_mkl_2 / t_q8_2,
                q8_diffs, rel_q8, f32_kib, f16_kib, q8_kib);

        char buf[900];
        snprintf(buf, sizeof(buf),
                 "%s    {\"shape\": \"%s\", \"rows\": %zu, \"cols\": %zu, "
                 "\"kern6_fp32_2t_us\": %.3f, \"kern7_f16c_2t_us\": %.3f, \"kern19_q8_2t_us\": %.3f, \"mkl_sgemv_2t_us\": %.3f, "
                 "\"q8_vs_fp32\": %.4f, \"q8_vs_f16c\": %.4f, \"q8_vs_mkl\": %.4f, \"f16c_vs_mkl\": %.4f, "
                 "\"q8_1t_2t_bit_diffs\": %zu, \"rel_l2_f16c\": %.3e, \"rel_l2_q8\": %.3e, "
                 "\"fp32_kib\": %.1f, \"f16c_kib\": %.1f, \"q8_kib\": %.1f}",
                 first ? "" : ",\n",
                 sh.name, sh.rows, sh.cols, t_f32_2, t_f16_2, t_q8_2, t_mkl_2,
                 t_f32_2 / t_q8_2, t_f16_2 / t_q8_2, t_mkl_2 / t_q8_2, t_mkl_2 / t_f16_2,
                 q8_diffs, rel_f16, rel_q8, f32_kib, f16_kib, q8_kib);
        out += buf;
        first = false;
    }

    /* Fused SwiGLU decode GEMV (FF=688, D=256) vs 2x separate GEMVs + scalar SiLU */
    size_t FF = 688, D = 256;
    SplitMix rng(19555ULL);
    std::vector<float> wg(FF * D), wu(FF * D), x(D), g(FF), u(FF), h_sep(FF), h_fus32(FF), h_fus16(FF), h_fus8(FF);
    for (auto &v : wg) v = rng.next_f32(0.4f);
    for (auto &v : wu) v = rng.next_f32(0.4f);
    for (auto &v : x)  v = rng.next_f32(0.8f);
    std::vector<uint16_t> wg16(FF * D), wu16(FF * D);
    bcir_asm_avx2_f16c_pack_fp16(wg.size(), wg.data(), wg16.data());
    bcir_asm_avx2_f16c_pack_fp16(wu.size(), wu.data(), wu16.data());
    size_t nb = bcir_asm_q8_blocks_per_row(D);
    std::vector<int8_t> wg8(FF * nb * 32u), wu8(FF * nb * 32u);
    std::vector<float> wg_sc(FF * nb), wu_sc(FF * nb);
    bcir_asm_avx2_q8_pack_weights(FF, D, wg.data(), wg8.data(), wg_sc.data());
    bcir_asm_avx2_q8_pack_weights(FF, D, wu.data(), wu8.data(), wu_sc.data());

    void *pmem2 = nullptr;
    bcir_tensor_pool *pool2 = make_pool(2, &pmem2, true);
    auto bench_swiglu = [&](auto fn) -> double {
        for (int w = 0; w < warmup * 10; ++w) fn();
        std::vector<double> ts;
        for (int it = 0; it < iters * 25; ++it) {
            double t0 = now_ms();
            fn();
            ts.push_back((now_ms() - t0) * 1000.0);
        }
        return median_of(ts);
    };
    double t_sep32 = bench_swiglu([&]() {
        bcir_asm_avx2_fp32_gemv_pool(pool2, FF, D, wg.data(), x.data(), g.data());
        bcir_asm_avx2_fp32_gemv_pool(pool2, FF, D, wu.data(), x.data(), u.data());
        for (size_t i = 0; i < FF; ++i) h_sep[i] = (g[i] / (1.0f + expf(-g[i]))) * u[i];
    });
    double t_fus32 = bench_swiglu([&]() { bcir_asm_avx2_fp32_swiglu_gemv_pool(pool2, FF, D, wg.data(), wu.data(), x.data(), h_fus32.data()); });
    double t_fus16 = bench_swiglu([&]() { bcir_asm_avx2_f16c_swiglu_gemv_pool(pool2, FF, D, wg16.data(), wu16.data(), x.data(), h_fus16.data()); });
    double t_fus8  = bench_swiglu([&]() { bcir_asm_avx2_q8_swiglu_gemv_pool(pool2, FF, D, wg8.data(), wg_sc.data(), wu8.data(), wu_sc.data(), x.data(), h_fus8.data()); });

    fprintf(stderr,
            "[SWIGLU_GEMV 688x256] sep_FP32=%.2f us | fused_FP32=%.2f (%.2fx) | fused_F16C=%.2f (%.2fx) | fused_Q8=%.2f (%.2fx) | rel_f32=%.2e\n",
            t_sep32, t_fus32, t_sep32 / t_fus32, t_fus16, t_sep32 / t_fus16, t_fus8, t_sep32 / t_fus8,
            rel_l2_f32(h_fus32.data(), h_sep.data(), FF));

    char sbuf[700];
    snprintf(sbuf, sizeof(sbuf),
             "\n  ],\n  \"fused_swiglu_gemv_688x256\": {\"sep_fp32_2t_us\": %.3f, \"fused_fp32_2t_us\": %.3f, "
             "\"fused_f16c_2t_us\": %.3f, \"fused_q8_2t_us\": %.3f, "
             "\"speedup_fused_fp32\": %.4f, \"speedup_fused_f16c\": %.4f, \"speedup_fused_q8\": %.4f, "
             "\"rel_l2_fused_fp32\": %.3e, \"rel_l2_fused_q8\": %.3e}\n}",
             t_sep32, t_fus32, t_fus16, t_fus8,
             t_sep32 / t_fus32, t_sep32 / t_fus16, t_sep32 / t_fus8,
             rel_l2_f32(h_fus32.data(), h_sep.data(), FF),
             rel_l2_f32(h_fus8.data(), h_sep.data(), FF));
    out += sbuf;
    free_pool(pool2, pmem2);
    return out;
}

/* ============================================================================
 * 7. OS/Systems Microbenchmarks: Lock-Free Dekker Spin-Barrier + 2 MiB THP
 * ============================================================================ */
static void empty_pool_task(void *ctx, size_t task_idx) {
    volatile size_t *sink = (volatile size_t *)ctx;
    sink[task_idx * 16u] += 1u;
}

static std::string bench_systems_thp_barrier(int warmup, int iters) {
    /* 1. Lock-free Dekker spin-barrier latency (2T empty dispatch) */
    void *pmem = nullptr;
    bcir_tensor_pool *pool = make_pool(2, &pmem, true);
    alignas(128) size_t sink[64] = {0};
    for (int w = 0; w < 1000; ++w) bcir_tensor_pool_run(pool, empty_pool_task, sink, 2u);
    std::vector<double> b_ns;
    for (int rep = 0; rep < 15; ++rep) {
        const int N_BAR = 4000;
        double t0 = now_ms();
        for (int i = 0; i < N_BAR; ++i) bcir_tensor_pool_run(pool, empty_pool_task, sink, 2u);
        double dt_ns = ((now_ms() - t0) * 1e6) / (double)N_BAR;
        b_ns.push_back(dt_ns);
    }
    double barrier_ns = median_of(b_ns);

    /* 2. 2 MiB THP vs 4 KiB page ablation on large GEMM (M=4096, N=1024, K=384 -> 32 MiB) */
    size_t M = 4096, N = 1024, K = 384;
    size_t bp_sz = bcir_asm_avx2_pack_b_kblock_floats(N, K);
    auto run_thp_case = [&](bool want_thp, double *huge_mib_out) -> double {
        ThpBuf A(M * K * 4u, want_thp), B(K * N * 4u, want_thp), Bp(bp_sz * 4u, want_thp), C(M * N * 4u, want_thp);
        SplitMix rng(202600ULL);
        for (size_t i = 0; i < M * K; ++i) A.f32()[i] = rng.next_f32(0.5f);
        for (size_t i = 0; i < K * N; ++i) B.f32()[i] = rng.next_f32(0.5f);
        bcir_asm_avx2_pack_b_kblock_pool(pool, 1, N, K, B.f32(), Bp.f32());
        for (int w = 0; w < warmup; ++w)
            bcir_asm_avx2_mm_kblock_prepacked_pool(pool, 0, M, N, K, 1.0f, A.f32(), Bp.f32(), 0.0f, C.f32());
        *huge_mib_out = read_anon_hugepages_mib();
        std::vector<double> ts;
        for (int it = 0; it < iters; ++it) {
            double t0 = now_ms();
            bcir_asm_avx2_mm_kblock_prepacked_pool(pool, 0, M, N, K, 1.0f, A.f32(), Bp.f32(), 0.0f, C.f32());
            ts.push_back(now_ms() - t0);
        }
        return median_of(ts);
    };
    double huge_4k = 0.0, huge_2m = 0.0;
    double ms_4k = run_thp_case(false, &huge_4k);
    double ms_2m = run_thp_case(true,  &huge_2m);

    free_pool(pool, pmem);

    fprintf(stderr,
            "[SYSTEMS] Lock-free 2T barrier=%.1f ns | PR869 prepacked GEMM: 4KiB=%.3f ms (AnonHuge=%.1f MiB) vs 2MiB_THP=%.3f ms (AnonHuge=%.1f MiB, %.3fx)\n",
            barrier_ns, ms_4k, huge_4k, ms_2m, huge_2m, ms_4k / ms_2m);

    char buf[700];
    snprintf(buf, sizeof(buf),
             "{\"lockfree_2t_barrier_ns\": %.2f, \"pr869_gemm_4kib_ms\": %.4f, \"pr869_gemm_2mib_thp_ms\": %.4f, "
             "\"thp_speedup\": %.4f, \"anon_hugepages_4k_mib\": %.2f, \"anon_hugepages_2m_mib\": %.2f}",
             barrier_ns, ms_4k, ms_2m, ms_4k / ms_2m, huge_4k, huge_2m);
    return std::string(buf);
}

/* ============================================================================
 * 8. KERN_22 NDT-MEM M_strip=96 L3-Pinned Chunked LM_Head + In-Place CE + dH + dW
 *    vs Monolithic BCIR, Standalone Intel oneDNN 3.15, and Intel oneMKL 2026
 * ============================================================================ */
static std::string bench_kern22_lmh_ce_strip(int warmup, int iters) {
    struct LmhShape { const char *name; size_t rows, D, V, strip; };
    const LmhShape shapes[] = {
        {"L1_M2048_D256_V4096",    2048, 256, 4096, 384},
        {"PR869_M4096_D512_V4096", 4096, 512, 4096, 384},
    };
    std::string out = "[\n";
    bool first = true;
    for (const auto &sh : shapes) {
        SplitMix rng(22000ULL + sh.rows * 13 + sh.D);
        ThpBuf H(sh.rows * sh.D * 4u, true), W(sh.V * sh.D * 4u, true);
        ThpBuf Wp_t(bcir_asm_avx2_pack_b_kblock_floats(sh.V, sh.D) * 4u, true);
        ThpBuf Wp_n(bcir_asm_avx2_pack_b_kblock_floats(sh.D, sh.V) * 4u, true);
        ThpBuf sbuf(sh.strip * sh.V * 4u, true);
        ThpBuf logits(sh.rows * sh.V * 4u, true), dlogits(sh.rows * sh.V * 4u, true);
        ThpBuf dH_s1(sh.rows * sh.D * 4u, true), dH_s2(sh.rows * sh.D * 4u, true);
        ThpBuf dW_s1(sh.V * sh.D * 4u, true),    dW_s2(sh.V * sh.D * 4u, true);
        ThpBuf dH_mono(sh.rows * sh.D * 4u, true), dW_mono(sh.V * sh.D * 4u, true);
        ThpBuf dH_mkl(sh.rows * sh.D * 4u, true),  dW_mkl(sh.V * sh.D * 4u, true);
        ThpBuf dH_dnn(sh.rows * sh.D * 4u, true),  dW_dnn(sh.V * sh.D * 4u, true);
        std::vector<uint32_t> targets(sh.rows);
        std::vector<double> rloss(sh.rows, 0.0);
        for (size_t i = 0; i < sh.rows * sh.D; ++i) H.f32()[i] = rng.next_f32(0.5f);
        for (size_t i = 0; i < sh.V * sh.D; ++i)    W.f32()[i] = rng.next_f32(0.25f);
        for (size_t i = 0; i < sh.rows; ++i)        targets[i] = (uint32_t)(rng.next_u64() % sh.V);

        void *pmem = nullptr;
        bcir_tensor_pool *pool2 = make_pool(2, &pmem, true);
        bcir_asm_avx2_pack_b_kblock_pool(pool2, 1, sh.V, sh.D, W.f32(), Wp_t.f32());
        bcir_asm_avx2_pack_b_kblock_pool(pool2, 0, sh.D, sh.V, W.f32(), Wp_n.f32());

        double sq1 = 0.0, sq2 = 0.0;
        double loss_s1 = bcir_asm_avx2_lmh_ce_strip_pool(
            nullptr, sh.rows, sh.D, sh.V, sh.strip, H.f32(), Wp_t.f32(), Wp_n.f32(),
            targets.data(), sbuf.f32(), rloss.data(), dH_s1.f32(), dW_s1.f32(), &sq1);

        double loss_s2 = 0.0;
        for (int w = 0; w < warmup; ++w)
            loss_s2 = bcir_asm_avx2_lmh_ce_strip_pool(
                pool2, sh.rows, sh.D, sh.V, sh.strip, H.f32(), Wp_t.f32(), Wp_n.f32(),
                targets.data(), sbuf.f32(), rloss.data(), dH_s2.f32(), dW_s2.f32(), &sq2);
        std::vector<double> ts;
        for (int it = 0; it < iters; ++it) {
            double t0 = now_ms();
            loss_s2 = bcir_asm_avx2_lmh_ce_strip_pool(
                pool2, sh.rows, sh.D, sh.V, sh.strip, H.f32(), Wp_t.f32(), Wp_n.f32(),
                targets.data(), sbuf.f32(), rloss.data(), dH_s2.f32(), dW_s2.f32(), &sq2);
            ts.push_back(now_ms() - t0);
        }
        double t_k22_2t = median_of(ts);

        /* Monolithic BCIR: KERN_20 fwd + KERN_13 CE + KERN_20 dH + KERN_0 dW+gnorm */
        auto run_bcir_mono = [&]() -> double {
            double sq_m = 0.0;
            bcir_asm_avx2_mm_kblock_prepacked_pool(pool2, 0, sh.rows, sh.V, sh.D, 1.0f, H.f32(), Wp_t.f32(), 0.0f, logits.f32());
            double lv = bcir_asm_avx2_ce_loss_pool(pool2, sh.rows, sh.V, logits.f32(), targets.data(), dlogits.f32(), rloss.data());
            bcir_asm_avx2_mm_kblock_prepacked_pool(pool2, 0, sh.rows, sh.D, sh.V, 1.0f, dlogits.f32(), Wp_n.f32(), 0.0f, dH_mono.f32());
            bcir_asm_avx2_mm_kblock_dw_gnorm_pool(pool2, 1, 0, sh.V, sh.D, sh.rows, 1.0f, dlogits.f32(), H.f32(), 0.0f, dW_mono.f32(), &sq_m);
            return lv;
        };
        for (int w = 0; w < warmup; ++w) run_bcir_mono();
        ts.clear();
        for (int it = 0; it < iters; ++it) {
            double t0 = now_ms();
            run_bcir_mono();
            ts.push_back(now_ms() - t0);
        }
        double t_mono_2t = median_of(ts);
        free_pool(pool2, pmem);

        /* Standalone Intel oneMKL 2026 monolithic: SGEMM fwd + VML CE + SGEMM dH + SGEMM dW */
        set_omp_mkl_threads(2);
        std::vector<float> mkl_tmp(sh.V * 2u);
        auto run_mkl_mono = [&]() {
            cblas_sgemm(CblasRowMajor, CblasNoTrans, CblasTrans, (int)sh.rows, (int)sh.V, (int)sh.D,
                        1.0f, H.f32(), (int)sh.D, W.f32(), (int)sh.D, 0.0f, logits.f32(), (int)sh.V);
            (void)mkl_vml_ce_loss_grad(sh.rows, sh.V, logits.f32(), targets.data(), dlogits.f32(), mkl_tmp, 2);
            cblas_sgemm(CblasRowMajor, CblasNoTrans, CblasNoTrans, (int)sh.rows, (int)sh.D, (int)sh.V,
                        1.0f, dlogits.f32(), (int)sh.V, W.f32(), (int)sh.D, 0.0f, dH_mkl.f32(), (int)sh.D);
            cblas_sgemm(CblasRowMajor, CblasTrans, CblasNoTrans, (int)sh.V, (int)sh.D, (int)sh.rows,
                        1.0f, dlogits.f32(), (int)sh.V, H.f32(), (int)sh.D, 0.0f, dW_mkl.f32(), (int)sh.D);
        };
        for (int w = 0; w < warmup; ++w) run_mkl_mono();
        ts.clear();
        for (int it = 0; it < iters; ++it) {
            double t0 = now_ms();
            run_mkl_mono();
            ts.push_back(now_ms() - t0);
        }
        double t_mkl_2t = median_of(ts);

        /* Standalone Intel oneDNN 3.15 monolithic: matmul fwd + softmax+CE + matmul dH + matmul dW */
        double t_dnn_2t = 0.0;
        {
            set_omp_mkl_threads(2);
            dnnl::engine eng(dnnl::engine::kind::cpu, 0);
            dnnl::stream strm(eng);
            auto h_md   = dnnl::memory::desc({(dnnl::memory::dim)sh.rows, (dnnl::memory::dim)sh.D}, dnnl::memory::data_type::f32, dnnl::memory::format_tag::ab);
            auto wt_md  = dnnl::memory::desc({(dnnl::memory::dim)sh.D, (dnnl::memory::dim)sh.V},    dnnl::memory::data_type::f32, dnnl::memory::format_tag::ba);
            auto wn_md  = dnnl::memory::desc({(dnnl::memory::dim)sh.V, (dnnl::memory::dim)sh.D},    dnnl::memory::data_type::f32, dnnl::memory::format_tag::ab);
            auto lg_md  = dnnl::memory::desc({(dnnl::memory::dim)sh.rows, (dnnl::memory::dim)sh.V}, dnnl::memory::data_type::f32, dnnl::memory::format_tag::ab);
            auto lgt_md = dnnl::memory::desc({(dnnl::memory::dim)sh.V, (dnnl::memory::dim)sh.rows}, dnnl::memory::data_type::f32, dnnl::memory::format_tag::ba);
            auto mm_fwd = dnnl::matmul(dnnl::matmul::primitive_desc(eng, h_md, wt_md, lg_md));
            auto sm_prim = dnnl::softmax_forward(dnnl::softmax_forward::primitive_desc(
                eng, dnnl::prop_kind::forward_inference, dnnl::algorithm::softmax_accurate, lg_md, lg_md, 1));
            auto mm_dh  = dnnl::matmul(dnnl::matmul::primitive_desc(eng, lg_md, wn_md, h_md));
            auto mm_dw  = dnnl::matmul(dnnl::matmul::primitive_desc(eng, lgt_md, h_md, wn_md));

            dnnl::memory m_h(h_md, eng, H.f32());
            dnnl::memory m_wt(wt_md, eng, W.f32());
            dnnl::memory m_wn(wn_md, eng, W.f32());
            dnnl::memory m_lg(lg_md, eng, logits.f32());
            dnnl::memory m_dl(lg_md, eng, dlogits.f32());
            dnnl::memory m_dlt(lgt_md, eng, dlogits.f32());
            dnnl::memory m_dh(h_md, eng, dH_dnn.f32());
            dnnl::memory m_dw(wn_md, eng, dW_dnn.f32());

            auto run_dnn_mono = [&]() {
                mm_fwd.execute(strm, {{DNNL_ARG_SRC, m_h}, {DNNL_ARG_WEIGHTS, m_wt}, {DNNL_ARG_DST, m_lg}});
                sm_prim.execute(strm, {{DNNL_ARG_SRC, m_lg}, {DNNL_ARG_DST, m_dl}});
                strm.wait();
                double inv_rows = 1.0 / (double)sh.rows;
                float sc = (float)inv_rows;
                double tot = 0.0;
                #pragma omp parallel for reduction(+:tot) num_threads(2) schedule(static)
                for (size_t r = 0; r < sh.rows; ++r) {
                    float *p = dlogits.f32() + r * sh.V;
                    uint32_t tg = targets[r];
                    double pt = (double)p[tg];
                    tot += -log(pt > 1e-38 ? pt : 1e-38);
                    for (size_t j = 0; j < sh.V; ++j) p[j] *= sc;
                    p[tg] -= sc;
                }
                (void)tot;
                mm_dh.execute(strm, {{DNNL_ARG_SRC, m_dl}, {DNNL_ARG_WEIGHTS, m_wn}, {DNNL_ARG_DST, m_dh}});
                mm_dw.execute(strm, {{DNNL_ARG_SRC, m_dlt}, {DNNL_ARG_WEIGHTS, m_h}, {DNNL_ARG_DST, m_dw}});
                strm.wait();
            };
            for (int w = 0; w < warmup; ++w) run_dnn_mono();
            ts.clear();
            for (int it = 0; it < iters; ++it) {
                double t0 = now_ms();
                run_dnn_mono();
                ts.push_back(now_ms() - t0);
            }
            t_dnn_2t = median_of(ts);
        }

        size_t dh_diffs = count_bit_diffs_f32(dH_s1.f32(), dH_s2.f32(), sh.rows * sh.D);
        size_t dw_diffs = count_bit_diffs_f32(dW_s1.f32(), dW_s2.f32(), sh.V * sh.D);
        int sq_diff = (memcmp(&sq1, &sq2, sizeof(double)) != 0);
        int ls_diff = (memcmp(&loss_s1, &loss_s2, sizeof(double)) != 0);
        double rel_dh = rel_l2_f32(dH_s2.f32(), dH_mono.f32(), sh.rows * sh.D);
        double rel_dw = rel_l2_f32(dW_s2.f32(), dW_mono.f32(), sh.V * sh.D);
        double strip_mib = (double)(sh.strip * sh.V * 4u) / (1024.0 * 1024.0);
        double mono_mib  = (double)(2u * sh.rows * sh.V * 4u) / (1024.0 * 1024.0);

        fprintf(stderr,
                "[KERN_22 %22s] 2T ms: Strip%zu=%.2f (%.2f MiB) | BCIR_Mono=%.2f (%.2fx, %.0f MiB) | "
                "oneDNN=%.2f (%.2fx) | MKL=%.2f (%.2fx) | 1T==2T=%zu/%zu/%d/%d | rel=%.2e/%.2e\n",
                sh.name, sh.strip, t_k22_2t, strip_mib, t_mono_2t, t_mono_2t / t_k22_2t, mono_mib,
                t_dnn_2t, t_dnn_2t / t_k22_2t, t_mkl_2t, t_mkl_2t / t_k22_2t,
                dh_diffs, dw_diffs, sq_diff, ls_diff, rel_dh, rel_dw);

        char buf[1400];
        snprintf(buf, sizeof(buf),
                 "%s  {\"shape\": \"%s\", \"rows\": %zu, \"D\": %zu, \"V\": %zu, \"strip_rows\": %zu, "
                 "\"kern22_strip_2t_ms\": %.4f, \"bcir_mono_2t_ms\": %.4f, \"onednn_mono_2t_ms\": %.4f, \"mkl_mono_2t_ms\": %.4f, "
                 "\"speedup_vs_bcir_mono\": %.4f, \"speedup_vs_onednn\": %.4f, \"speedup_vs_mkl\": %.4f, "
                 "\"strip_buf_mib\": %.3f, \"mono_buf_mib\": %.3f, \"buffer_reduction_x\": %.2f, "
                 "\"bit_diffs_1t_2t\": {\"dH\": %zu, \"dW\": %zu, \"sq_norm\": %d, \"loss\": %d}, "
                 "\"rel_l2_dh\": %.3e, \"rel_l2_dw\": %.3e}",
                 first ? "" : ",\n",
                 sh.name, sh.rows, sh.D, sh.V, sh.strip,
                 t_k22_2t, t_mono_2t, t_dnn_2t, t_mkl_2t,
                 t_mono_2t / t_k22_2t, t_dnn_2t / t_k22_2t, t_mkl_2t / t_k22_2t,
                 strip_mib, mono_mib, mono_mib / strip_mib,
                 dh_diffs, dw_diffs, sq_diff, ls_diff, rel_dh, rel_dw);
        out += buf;
        first = false;
    }
    out += "\n]";
    return out;
}

int main(int argc, char **argv) {
    const char *out_path = (argc > 1) ? argv[1] : nullptr;
    const char *label = (argc > 2) ? argv[2] : "bcir_v4_haswell";
    int warmup = 3, iters = 9;

    MKLVersion mkl_v;
    mkl_get_version(&mkl_v);
    const dnnl_version_t *dnn_v = dnnl_version();
    int caps = bcir_asm_avx2_available();

    fprintf(stderr, "=== Track 3 Direct C/C++ Roofline v4 (%s) ===\n", label);
    fprintf(stderr, "BCIR caps=0x%x | Intel oneMKL %d.%d.%d | oneDNN %d.%d.%d | Registry kernels=%u\n",
            caps, mkl_v.MajorVersion, mkl_v.MinorVersion, mkl_v.UpdateVersion,
            dnn_v->major, dnn_v->minor, dnn_v->patch, (unsigned)BCIR_ASM_KERN_COUNT);

    std::string j0 = bench_kern0_kern20_sgemm(warmup, iters);
    std::string j13 = bench_kern13_ce(warmup, iters);
    std::string j16 = bench_kern16_flash_gqa(warmup, iters);
    std::string j_other = bench_kern14_15_17(warmup, iters);
    std::string j_dec = bench_kern8_kern18_decode(warmup, iters);
    std::string j19 = bench_kern19_q8_gemv(warmup, iters);
    std::string j22 = bench_kern22_lmh_ce_strip(warmup, iters);
    std::string j_sys = bench_systems_thp_barrier(warmup, iters);

    FILE *fp = out_path ? fopen(out_path, "w") : stdout;
    if (!fp) { perror("fopen"); return 1; }
    fprintf(fp, "{\n");
    fprintf(fp, "  \"label\": \"%s\",\n", label);
    fprintf(fp, "  \"bcir_caps\": %d,\n", caps);
    fprintf(fp, "  \"registry_kernel_count\": %u,\n", (unsigned)BCIR_ASM_KERN_COUNT);
    fprintf(fp, "  \"mkl_version\": \"%d.%d.%d\",\n", mkl_v.MajorVersion, mkl_v.MinorVersion, mkl_v.UpdateVersion);
    fprintf(fp, "  \"onednn_version\": \"%d.%d.%d\",\n", dnn_v->major, dnn_v->minor, dnn_v->patch);
    fprintf(fp, "  \"peak_rss_mib\": %.2f,\n", peak_rss_mib());
    fprintf(fp, "  \"anon_hugepages_mib\": %.2f,\n", read_anon_hugepages_mib());
    fprintf(fp, "  \"kern0_kern20_sgemm\": %s,\n", j0.c_str());
    fprintf(fp, "  \"kern13_ce\": %s,\n", j13.c_str());
    fprintf(fp, "  \"kern16_flash_gqa\": %s,\n", j16.c_str());
    fprintf(fp, "  \"kern14_15_17\": %s,\n", j_other.c_str());
    fprintf(fp, "  \"kern8_18_21_decode\": %s,\n", j_dec.c_str());
    fprintf(fp, "  \"kern19_q8_gemv\": %s,\n", j19.c_str());
    fprintf(fp, "  \"kern22_lmh_ce_strip\": %s,\n", j22.c_str());
    fprintf(fp, "  \"systems_thp_barrier\": %s\n", j_sys.c_str());
    fprintf(fp, "}\n");
    if (out_path) fclose(fp);
    fprintf(stderr, "Peak RSS: %.2f MiB | AnonHugePages: %.2f MiB | DONE\n",
            peak_rss_mib(), read_anon_hugepages_mib());
    return 0;
}
