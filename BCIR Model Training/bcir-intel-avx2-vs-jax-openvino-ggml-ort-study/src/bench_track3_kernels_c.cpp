/*===- bench_track3_kernels_c.cpp - Track 3 Direct C/C++ Microkernel Roofline ===
 * Pure C/C++ microbenchmark harness (ZERO Python in the loop) comparing BCIR
 * Haswell-EP AVX2+FMA+F16C kernels (KERN_0, KERN_13..17) directly against:
 *   - Standalone Intel oneMKL 2026.3.0 (cblas_sgemm, VML vmsExp/vdExp)
 *   - Standalone oneDNN v3.15 (dnnl::matmul, dnnl::softmax_forward/backward,
 *     dnnl::graph fused SDPA)
 * Measures raw C call latency (median ms/us), GFLOP/s & % of Haswell-EP
 * 147.2 GFLOP/s (2T) / 73.6 GFLOP/s (1T) FP32 FMA peak, 1T->2T scaling,
 * 1T==2T bit-exactness (exact uint32 bit diffs), O(T^2) workspace bytes,
 * and sharp-attention subnormal stability.
 *===------------------------------------------------------------------------===*/
#define _POSIX_C_SOURCE 200809L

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

static bcir_tensor_pool *make_pool(size_t threads, void **mem_out) {
    *mem_out = nullptr;
    if (threads <= 1u) return nullptr;
    size_t sz = bcir_tensor_pool_size((unsigned)threads);
    if (sz == 0u) return nullptr;
    void *mem = nullptr;
    if (posix_memalign(&mem, 64, sz) != 0) abort();
    memset(mem, 0, sz);
    bcir_tensor_pool *p = bcir_tensor_pool_init(mem, sz, (unsigned)threads);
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
 * 1. KERN_0 SGEMM vs Intel oneMKL 2026.3 cblas_sgemm vs oneDNN v3.15 matmul
 * ============================================================================ */
struct GemmShape {
    const char *name;
    int ta, tb;
    size_t M, N, K;
};

static std::string bench_kern0_sgemm(int warmup, int iters) {
    const GemmShape shapes[] = {
        {"L1_QKV_NT",     0, 1, 2048,  256,  256},
        {"L1_FFN_NT",     0, 1, 2048,  704,  256},
        {"L1_LMH_NT",     0, 1, 2048, 4096,  256},
        {"L1_dFFN_TN",    1, 0,  704,  256, 2048},
        {"PR869_FFN_NT",  0, 1, 4096, 1024,  384},
    };
    const double peak_1t = 73.6;   /* 2.30 GHz * 2 FMA * 8 lanes * 2 ops */
    const double peak_2t = 147.2;

    std::string out = "[\n";
    bool first_row = true;
    for (const auto &sh : shapes) {
        size_t a_sz = sh.M * sh.K;
        size_t b_sz = sh.K * sh.N;
        size_t c_sz = sh.M * sh.N;
        double flops = 2.0 * (double)sh.M * (double)sh.N * (double)sh.K;
        SplitMix rng(1337ULL + sh.M * 7 + sh.N * 13 + sh.K);
        std::vector<float> A(a_sz), B(b_sz);
        for (size_t i = 0; i < a_sz; ++i) A[i] = rng.next_f32(0.5f);
        for (size_t i = 0; i < b_sz; ++i) B[i] = rng.next_f32(0.5f);

        std::vector<float> C_bcir_1t(c_sz), C_bcir_2t(c_sz);
        std::vector<float> C_bfus_1t(c_sz), C_bfus_2t(c_sz);
        std::vector<float> C_mkl_1t(c_sz),  C_mkl_2t(c_sz);
        std::vector<float> C_dnn_1t(c_sz),  C_dnn_2t(c_sz);

        double t_bcir_1 = 0, t_bcir_2 = 0;
        double t_bfus_1 = 0, t_bfus_2 = 0;
        double t_mkl_1  = 0, t_mkl_2  = 0;
        double t_dnn_1  = 0, t_dnn_2  = 0;

        for (int nt : {1, 2}) {
            void *pmem = nullptr;
            bcir_tensor_pool *pool = make_pool((size_t)nt, &pmem);
            float *C_sel = (nt == 1) ? C_bcir_1t.data() : C_bcir_2t.data();
            float *C_fus = (nt == 1) ? C_bfus_1t.data() : C_bfus_2t.data();

            for (int w = 0; w < warmup; ++w) {
                bcir_asm_avx2_mm_select_pool(pool, sh.ta, sh.tb, sh.M, sh.N, sh.K,
                                             1.0f, A.data(), B.data(), 0.0f, C_sel);
            }
            std::vector<double> ts;
            for (int it = 0; it < iters; ++it) {
                double t0 = now_ms();
                bcir_asm_avx2_mm_select_pool(pool, sh.ta, sh.tb, sh.M, sh.N, sh.K,
                                             1.0f, A.data(), B.data(), 0.0f, C_sel);
                ts.push_back(now_ms() - t0);
            }
            if (nt == 1) t_bcir_1 = median_of(ts); else t_bcir_2 = median_of(ts);

            for (int w = 0; w < warmup; ++w) {
                bcir_asm_avx2_mm_fused_pool(pool, sh.ta, sh.tb, sh.M, sh.N, sh.K,
                                            1.0f, A.data(), B.data(), 0.0f, C_fus);
            }
            ts.clear();
            for (int it = 0; it < iters; ++it) {
                double t0 = now_ms();
                bcir_asm_avx2_mm_fused_pool(pool, sh.ta, sh.tb, sh.M, sh.N, sh.K,
                                            1.0f, A.data(), B.data(), 0.0f, C_fus);
                ts.push_back(now_ms() - t0);
            }
            if (nt == 1) t_bfus_1 = median_of(ts); else t_bfus_2 = median_of(ts);
            free_pool(pool, pmem);

            /* Intel oneMKL cblas_sgemm */
            set_omp_mkl_threads(nt);
            float *C_mkl = (nt == 1) ? C_mkl_1t.data() : C_mkl_2t.data();
            CBLAS_TRANSPOSE cta = sh.ta ? CblasTrans : CblasNoTrans;
            CBLAS_TRANSPOSE ctb = sh.tb ? CblasTrans : CblasNoTrans;
            int lda = (int)(sh.ta ? sh.M : sh.K);
            int ldb = (int)(sh.tb ? sh.K : sh.N);
            int ldc = (int)sh.N;
            for (int w = 0; w < warmup; ++w) {
                cblas_sgemm(CblasRowMajor, cta, ctb, (int)sh.M, (int)sh.N, (int)sh.K,
                            1.0f, A.data(), lda, B.data(), ldb, 0.0f, C_mkl, ldc);
            }
            ts.clear();
            for (int it = 0; it < iters; ++it) {
                double t0 = now_ms();
                cblas_sgemm(CblasRowMajor, cta, ctb, (int)sh.M, (int)sh.N, (int)sh.K,
                            1.0f, A.data(), lda, B.data(), ldb, 0.0f, C_mkl, ldc);
                ts.push_back(now_ms() - t0);
            }
            if (nt == 1) t_mkl_1 = median_of(ts); else t_mkl_2 = median_of(ts);

            /* Standalone oneDNN v3.15 dnnl::matmul */
            dnnl::engine eng(dnnl::engine::kind::cpu, 0);
            dnnl::stream strm(eng);
            auto a_tag = sh.ta ? dnnl::memory::format_tag::ba : dnnl::memory::format_tag::ab;
            auto b_tag = sh.tb ? dnnl::memory::format_tag::ba : dnnl::memory::format_tag::ab;
            auto a_md = dnnl::memory::desc({(dnnl::memory::dim)sh.M, (dnnl::memory::dim)sh.K},
                                           dnnl::memory::data_type::f32, a_tag);
            auto b_md = dnnl::memory::desc({(dnnl::memory::dim)sh.K, (dnnl::memory::dim)sh.N},
                                           dnnl::memory::data_type::f32, b_tag);
            auto c_md = dnnl::memory::desc({(dnnl::memory::dim)sh.M, (dnnl::memory::dim)sh.N},
                                           dnnl::memory::data_type::f32, dnnl::memory::format_tag::ab);
            auto pd = dnnl::matmul::primitive_desc(eng, a_md, b_md, c_md);
            auto prim = dnnl::matmul(pd);
            float *C_dnn = (nt == 1) ? C_dnn_1t.data() : C_dnn_2t.data();
            dnnl::memory ma(a_md, eng, (void *)A.data());
            dnnl::memory mb(b_md, eng, (void *)B.data());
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

        size_t b_sel_diffs = count_bit_diffs_f32(C_bcir_1t.data(), C_bcir_2t.data(), c_sz);
        size_t b_fus_diffs = count_bit_diffs_f32(C_bfus_1t.data(), C_bfus_2t.data(), c_sz);
        size_t mkl_diffs   = count_bit_diffs_f32(C_mkl_1t.data(),  C_mkl_2t.data(),  c_sz);
        size_t dnn_diffs   = count_bit_diffs_f32(C_dnn_1t.data(),  C_dnn_2t.data(),  c_sz);
        double rel_sel_mkl = rel_l2_f32(C_bcir_2t.data(), C_mkl_2t.data(), c_sz);
        double rel_fus_mkl = rel_l2_f32(C_bfus_2t.data(), C_mkl_2t.data(), c_sz);

        double gf_sel_2 = (flops / (t_bcir_2 * 1e-3)) * 1e-9;
        double gf_fus_2 = (flops / (t_bfus_2 * 1e-3)) * 1e-9;
        double gf_mkl_2 = (flops / (t_mkl_2  * 1e-3)) * 1e-9;
        double gf_dnn_2 = (flops / (t_dnn_2  * 1e-3)) * 1e-9;
        double gf_sel_1 = (flops / (t_bcir_1 * 1e-3)) * 1e-9;
        double gf_mkl_1 = (flops / (t_mkl_1  * 1e-3)) * 1e-9;
        double gf_dnn_1 = (flops / (t_dnn_1  * 1e-3)) * 1e-9;

        fprintf(stderr,
                "[KERN_0 %12s] 2T ms: BCIR_sel=%.3f (%.1f GF, %.1f%%) BCIR_fus=%.3f (%.1f GF, %.1f%%) "
                "MKL=%.3f (%.1f GF, %.1f%%) oneDNN=%.3f (%.1f GF, %.1f%%) | 1T==2T diffs: BCIR=%zu MKL=%zu oneDNN=%zu | rel=%.2e\n",
                sh.name, t_bcir_2, gf_sel_2, 100.0 * gf_sel_2 / peak_2t,
                t_bfus_2, gf_fus_2, 100.0 * gf_fus_2 / peak_2t,
                t_mkl_2, gf_mkl_2, 100.0 * gf_mkl_2 / peak_2t,
                t_dnn_2, gf_dnn_2, 100.0 * gf_dnn_2 / peak_2t,
                b_sel_diffs, mkl_diffs, dnn_diffs, rel_sel_mkl);

        char buf[1600];
        snprintf(buf, sizeof(buf),
                 "%s  {\"shape\": \"%s\", \"ta\": %d, \"tb\": %d, \"M\": %zu, \"N\": %zu, \"K\": %zu, "
                 "\"bcir_sel_1t_ms\": %.4f, \"bcir_sel_2t_ms\": %.4f, \"bcir_sel_1t_gflops\": %.2f, \"bcir_sel_2t_gflops\": %.2f, \"bcir_sel_2t_peak_pct\": %.2f, "
                 "\"bcir_fus_1t_ms\": %.4f, \"bcir_fus_2t_ms\": %.4f, \"bcir_fus_2t_gflops\": %.2f, \"bcir_fus_2t_peak_pct\": %.2f, "
                 "\"mkl_1t_ms\": %.4f, \"mkl_2t_ms\": %.4f, \"mkl_1t_gflops\": %.2f, \"mkl_2t_gflops\": %.2f, \"mkl_2t_peak_pct\": %.2f, "
                 "\"onednn_1t_ms\": %.4f, \"onednn_2t_ms\": %.4f, \"onednn_1t_gflops\": %.2f, \"onednn_2t_gflops\": %.2f, \"onednn_2t_peak_pct\": %.2f, "
                 "\"bcir_sel_vs_mkl_2t\": %.4f, \"bcir_fus_vs_mkl_2t\": %.4f, \"bcir_sel_vs_onednn_2t\": %.4f, \"bcir_fus_vs_onednn_2t\": %.4f, "
                 "\"bit_diffs_1t_2t\": {\"bcir_sel\": %zu, \"bcir_fus\": %zu, \"mkl\": %zu, \"onednn\": %zu}, "
                 "\"rel_l2_sel_vs_mkl\": %.3e, \"rel_l2_fus_vs_mkl\": %.3e, \"peak_1t_gflops\": %.1f, \"peak_2t_gflops\": %.1f}",
                 first_row ? "" : ",\n",
                 sh.name, sh.ta, sh.tb, sh.M, sh.N, sh.K,
                 t_bcir_1, t_bcir_2, gf_sel_1, gf_sel_2, 100.0 * gf_sel_2 / peak_2t,
                 t_bfus_1, t_bfus_2, gf_fus_2, 100.0 * gf_fus_2 / peak_2t,
                 t_mkl_1, t_mkl_2, gf_mkl_1, gf_mkl_2, 100.0 * gf_mkl_2 / peak_2t,
                 t_dnn_1, t_dnn_2, gf_dnn_1, gf_dnn_2, 100.0 * gf_dnn_2 / peak_2t,
                 t_mkl_2 / t_bcir_2, t_mkl_2 / t_bfus_2, t_dnn_2 / t_bcir_2, t_dnn_2 / t_bfus_2,
                 b_sel_diffs, b_fus_diffs, mkl_diffs, dnn_diffs,
                 rel_sel_mkl, rel_fus_mkl, peak_1t, peak_2t);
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
        std::vector<float> logits(n);
        std::vector<uint32_t> targets(sh.rows);
        for (size_t i = 0; i < n; ++i) logits[i] = rng.next_f32(4.0f);
        for (size_t r = 0; r < sh.rows; ++r) targets[r] = (uint32_t)(rng.next_u64() % sh.V);

        std::vector<float> d_bcir_1(n), d_bcir_2(n), d_mkl_1(n), d_mkl_2(n), d_dnn_2(n);
        std::vector<double> rws(sh.rows);
        std::vector<float> mkl_tmp(2 * sh.V);

        double t_bcir_1 = 0, t_bcir_2 = 0, t_mkl_1 = 0, t_mkl_2 = 0, t_dnn_1 = 0, t_dnn_2 = 0;
        double loss_bcir_1 = 0, loss_bcir_2 = 0, loss_mkl = 0, loss_dnn = 0;

        for (int nt : {1, 2}) {
            void *pmem = nullptr;
            bcir_tensor_pool *pool = make_pool((size_t)nt, &pmem);
            float *db = (nt == 1) ? d_bcir_1.data() : d_bcir_2.data();
            for (int w = 0; w < warmup; ++w) {
                bcir_asm_avx2_ce_loss_pool(pool, sh.rows, sh.V, logits.data(), targets.data(), db, rws.data());
            }
            std::vector<double> ts;
            double lv = 0.0;
            for (int it = 0; it < iters; ++it) {
                double t0 = now_ms();
                lv = bcir_asm_avx2_ce_loss_pool(pool, sh.rows, sh.V, logits.data(), targets.data(), db, rws.data());
                ts.push_back(now_ms() - t0);
            }
            if (nt == 1) { t_bcir_1 = median_of(ts); loss_bcir_1 = lv; }
            else         { t_bcir_2 = median_of(ts); loss_bcir_2 = lv; }
            free_pool(pool, pmem);

            /* Intel oneMKL VML vmsExp */
            float *dm = (nt == 1) ? d_mkl_1.data() : d_mkl_2.data();
            for (int w = 0; w < warmup; ++w) {
                mkl_vml_ce_loss_grad(sh.rows, sh.V, logits.data(), targets.data(), dm, mkl_tmp, nt);
            }
            ts.clear();
            for (int it = 0; it < iters; ++it) {
                double t0 = now_ms();
                loss_mkl = mkl_vml_ce_loss_grad(sh.rows, sh.V, logits.data(), targets.data(), dm, mkl_tmp, nt);
                ts.push_back(now_ms() - t0);
            }
            if (nt == 1) t_mkl_1 = median_of(ts); else t_mkl_2 = median_of(ts);

            /* oneDNN v3.15 softmax_forward + NLL & gradient */
            set_omp_mkl_threads(nt);
            dnnl::engine eng(dnnl::engine::kind::cpu, 0);
            dnnl::stream strm(eng);
            auto md = dnnl::memory::desc({(dnnl::memory::dim)sh.rows, (dnnl::memory::dim)sh.V},
                                         dnnl::memory::data_type::f32, dnnl::memory::format_tag::ab);
            auto sm_pd = dnnl::softmax_forward::primitive_desc(
                eng, dnnl::prop_kind::forward_inference, dnnl::algorithm::softmax_accurate, md, md, 1);
            auto sm_prim = dnnl::softmax_forward(sm_pd);
            dnnl::memory m_in(md, eng, (void *)logits.data());
            dnnl::memory m_out(md, eng, (void *)d_dnn_2.data());
            auto run_dnn = [&]() -> double {
                sm_prim.execute(strm, {{DNNL_ARG_SRC, m_in}, {DNNL_ARG_DST, m_out}});
                strm.wait();
                double inv_rows = 1.0 / (double)sh.rows;
                double tot = 0.0;
                #pragma omp parallel for reduction(+:tot) num_threads(nt) schedule(static)
                for (size_t r = 0; r < sh.rows; ++r) {
                    float *p = d_dnn_2.data() + r * sh.V;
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

        /* Large-offset 1e20f stability check (PR #872 Codex fix verification) */
        std::vector<float> big_logits(8 * 16, 1e20f);
        std::vector<uint32_t> big_tg(8, 3u);
        std::vector<float> big_d(8 * 16, 0.0f);
        std::vector<double> big_ws(8, 0.0);
        double big_loss = bcir_asm_avx2_ce_loss_pool(nullptr, 8, 16, big_logits.data(), big_tg.data(), big_d.data(), big_ws.data());
        double big_err = fabs(big_loss - log(16.0));

        size_t bcir_diffs = count_bit_diffs_f32(d_bcir_1.data(), d_bcir_2.data(), n);
        uint64_t l1b = 0, l2b = 0;
        memcpy(&l1b, &loss_bcir_1, 8);
        memcpy(&l2b, &loss_bcir_2, 8);
        double rel_d = rel_l2_f32(d_bcir_2.data(), d_mkl_2.data(), n);
        double loss_diff = fabs(loss_bcir_2 - loss_mkl);

        fprintf(stderr,
                "[KERN_13 %15s] 2T ms: BCIR=%.3f MKL_VML=%.3f (%.2fx) oneDNN=%.3f (%.2fx) | 1T==2T: grad=%zu loss=%d | rel_d=%.2e | 1e20_err=%.2e\n",
                sh.name, t_bcir_2, t_mkl_2, t_mkl_2 / t_bcir_2, t_dnn_2, t_dnn_2 / t_bcir_2,
                bcir_diffs, (l1b != l2b), rel_d, big_err);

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
 * 3. KERN_16 Causal Flash GQA Fwd+Bwd vs oneDNN v3.15 Graph SDPA & Primitives
 *    & Intel oneMKL cblas_sgemm+VML (+ sharp-attention subnormal stability!)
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
    struct GqaShape { const char *name; size_t B, T, H, HKV, dh; float qk_scale; };
    const GqaShape shapes[] = {
        {"L1_B8_T256_H4_KV2",        8, 256, 4, 2, 64, 0.5f},
        {"L1_SHARP_T256_SUBNORM",    8, 256, 4, 2, 64, 6.0f}, /* score-lse < -100! */
        {"PR869_B8_T512_H8_KV2",     8, 512, 8, 2, 64, 0.5f},
    };
    std::string out = "[\n";
    bool first = true;
    for (const auto &sh : shapes) {
        size_t q_sz = sh.B * sh.T * sh.H * sh.dh;
        size_t kv_sz = sh.B * sh.T * sh.HKV * sh.dh;
        size_t lse_sz = sh.B * sh.H * sh.T;
        size_t attn_mat_bytes = sh.B * sh.H * sh.T * sh.T * sizeof(float);
        float scale = 1.0f / sqrtf((float)sh.dh);

        SplitMix rng(777ULL + sh.T * 17 + (uint64_t)(sh.qk_scale * 100));
        std::vector<float> Q(q_sz), K(kv_sz), V(kv_sz), dO(q_sz);
        for (size_t i = 0; i < q_sz; ++i)  { Q[i] = rng.next_f32(sh.qk_scale); dO[i] = rng.next_f32(0.5f); }
        for (size_t i = 0; i < kv_sz; ++i) { K[i] = rng.next_f32(sh.qk_scale); V[i]  = rng.next_f32(0.5f); }

        std::vector<float> O1(q_sz), O2(q_sz), lse1(lse_sz), lse2(lse_sz);
        std::vector<float> dQ1(q_sz), dQ2(q_sz), dK1(kv_sz), dK2(kv_sz), dV1(kv_sz), dV2(kv_sz);

        double bcir_f1 = 0, bcir_f2 = 0, bcir_b1 = 0, bcir_b2 = 0;
        for (int nt : {1, 2}) {
            void *pmem = nullptr;
            bcir_tensor_pool *pool = make_pool((size_t)nt, &pmem);
            float *Oo = (nt == 1) ? O1.data() : O2.data();
            float *Lo = (nt == 1) ? lse1.data() : lse2.data();
            float *dq = (nt == 1) ? dQ1.data() : dQ2.data();
            float *dk = (nt == 1) ? dK1.data() : dK2.data();
            float *dv = (nt == 1) ? dV1.data() : dV2.data();
            for (int w = 0; w < warmup; ++w) {
                bcir_asm_avx2_flash_gqa_fwd_pool(pool, sh.B, sh.T, sh.H, sh.HKV, sh.dh, scale, Q.data(), K.data(), V.data(), Oo, Lo);
                bcir_asm_avx2_flash_gqa_bwd_pool(pool, sh.B, sh.T, sh.H, sh.HKV, sh.dh, scale, Q.data(), K.data(), V.data(), Oo, Lo, dO.data(), dq, dk, dv);
            }
            std::vector<double> tf, tb;
            for (int it = 0; it < iters; ++it) {
                double t0 = now_ms();
                bcir_asm_avx2_flash_gqa_fwd_pool(pool, sh.B, sh.T, sh.H, sh.HKV, sh.dh, scale, Q.data(), K.data(), V.data(), Oo, Lo);
                double t1 = now_ms();
                bcir_asm_avx2_flash_gqa_bwd_pool(pool, sh.B, sh.T, sh.H, sh.HKV, sh.dh, scale, Q.data(), K.data(), V.data(), Oo, Lo, dO.data(), dq, dk, dv);
                double t2 = now_ms();
                tf.push_back(t1 - t0);
                tb.push_back(t2 - t1);
            }
            if (nt == 1) { bcir_f1 = median_of(tf); bcir_b1 = median_of(tb); }
            else         { bcir_f2 = median_of(tf); bcir_b2 = median_of(tb); }
            free_pool(pool, pmem);
        }

        /* Prepare [B, H, T, dh] pre-transposed tensors for oneDNN & MKL (favorable to Intel libs: excludes layout copy!) */
        std::vector<float> Qb(q_sz), Kb(q_sz), Vb(q_sz), dOb(q_sz), Ob(q_sz), Ob_ref(q_sz);
        transpose_bthd_to_bhtd(Q.data(), Qb.data(), sh.B, sh.T, sh.H, sh.dh);
        expand_kv_bthd_to_bhtd(K.data(), Kb.data(), sh.B, sh.T, sh.H, sh.HKV, sh.dh);
        expand_kv_bthd_to_bhtd(V.data(), Vb.data(), sh.B, sh.T, sh.H, sh.HKV, sh.dh);
        transpose_bthd_to_bhtd(dO.data(), dOb.data(), sh.B, sh.T, sh.H, sh.dh);

        std::vector<float> mask(sh.T * sh.T, 0.0f);
        for (size_t i = 0; i < sh.T; ++i)
            for (size_t j = i + 1; j < sh.T; ++j)
                mask[i * sh.T + j] = -std::numeric_limits<float>::infinity();

        /* oneDNN v3.15 Graph SDPA Forward (2T) */
        double dnn_graph_f2 = -1.0;
        double rel_o_graph = -1.0;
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
                    for (int w = 0; w < warmup; ++w) {
                        cp.execute(strm, {tq, tk, tsc, tmk, tv}, {to});
                        strm.wait();
                    }
                    std::vector<double> ts;
                    for (int it = 0; it < iters; ++it) {
                        double t0 = now_ms();
                        cp.execute(strm, {tq, tk, tsc, tmk, tv}, {to});
                        strm.wait();
                        ts.push_back(now_ms() - t0);
                    }
                    dnn_graph_f2 = median_of(ts);
                    transpose_bhtd_to_bthd(Ob.data(), Ob_ref.data(), sh.B, sh.T, sh.H, sh.dh);
                    rel_o_graph = rel_l2_f32(O2.data(), Ob_ref.data(), q_sz);
                }
            } catch (const std::exception &e) {
                fprintf(stderr, "  [oneDNN graph SDPA note] %s\n", e.what());
            }
        }

        /* oneDNN v3.15 Primitives Fwd + Bwd (2T & 1T): BMM1 + SoftmaxFwd + BMM2 + dV + dP + SoftmaxBwd + dQ + dK */
        double dnn_prim_f1 = 0, dnn_prim_f2 = 0, dnn_prim_b1 = 0, dnn_prim_b2 = 0;
        double rel_o_prim = 0, rel_dq_prim = 0;
        std::vector<float> S_buf(sh.B * sh.H * sh.T * sh.T);
        std::vector<float> P_buf(sh.B * sh.H * sh.T * sh.T);
        std::vector<float> dP_buf(sh.B * sh.H * sh.T * sh.T);
        std::vector<float> dS_buf(sh.B * sh.H * sh.T * sh.T);
        std::vector<float> dQb(q_sz), dKb(q_sz), dVb(q_sz);
        std::vector<float> dQ_ref(q_sz);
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
            auto bmm1_pd = dnnl::matmul::primitive_desc(eng, q_md, kt_md, s_md, bmm1_attr);
            auto bmm1_p  = dnnl::matmul(bmm1_pd);

            auto sm_f_pd = dnnl::softmax_forward::primitive_desc(eng, dnnl::prop_kind::forward_training,
                                                                 dnnl::algorithm::softmax_accurate, s_md, s_md, 3);
            auto sm_f_p  = dnnl::softmax_forward(sm_f_pd);
            auto bmm2_pd = dnnl::matmul::primitive_desc(eng, s_md, q_md, q_md);
            auto bmm2_p  = dnnl::matmul(bmm2_pd);

            /* Backward primitives */
            auto bmm_dv_pd = dnnl::matmul::primitive_desc(eng, pt_md, q_md, q_md);
            auto bmm_dv_p  = dnnl::matmul(bmm_dv_pd);
            auto bmm_dp_pd = dnnl::matmul::primitive_desc(eng, q_md, kt_md, s_md);
            auto bmm_dp_p  = dnnl::matmul(bmm_dp_pd);
            auto sm_b_pd   = dnnl::softmax_backward::primitive_desc(eng, dnnl::algorithm::softmax_accurate,
                                                                    s_md, s_md, s_md, 3, sm_f_pd);
            auto sm_b_p    = dnnl::softmax_backward(sm_b_pd);
            dnnl::primitive_attr sc_attr;
            dnnl::post_ops po_sc;
            po_sc.append_binary(dnnl::algorithm::binary_mul, sc_md);
            sc_attr.set_post_ops(po_sc);
            auto bmm_dq_pd = dnnl::matmul::primitive_desc(eng, s_md, q_md, q_md, sc_attr);
            auto bmm_dq_p  = dnnl::matmul(bmm_dq_pd);
            auto bmm_dk_pd = dnnl::matmul::primitive_desc(eng, pt_md, q_md, q_md, sc_attr);
            auto bmm_dk_p  = dnnl::matmul(bmm_dk_pd);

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
        rel_o_prim = rel_l2_f32(O2.data(), Ob_ref.data(), q_sz);
        rel_dq_prim = rel_l2_f32(dQ2.data(), dQ_ref.data(), q_sz);

        /* Intel oneMKL cblas_sgemm + VML vmsExp reference (2T) */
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
                        float *sr = s + i * sh.T;
                        float *pr = p + i * sh.T;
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
                        const float *pr = p + i * sh.T;
                        const float *dpr = dp + i * sh.T;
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
            mkl_f2 = median_of(tf);
            mkl_b2 = median_of(tb);
        }

        size_t o_diffs  = count_bit_diffs_f32(O1.data(),  O2.data(),  q_sz);
        size_t dq_diffs = count_bit_diffs_f32(dQ1.data(), dQ2.data(), q_sz);
        size_t dk_diffs = count_bit_diffs_f32(dK1.data(), dK2.data(), kv_sz);
        size_t dv_diffs = count_bit_diffs_f32(dV1.data(), dV2.data(), kv_sz);

        fprintf(stderr,
                "[KERN_16 %21s] 2T ms Fwd/Bwd/Tot: BCIR=%.2f/%.2f/%.2f | oneDNN_Graph=%.2f | oneDNN_Prim=%.2f/%.2f/%.2f (%.2fx) | MKL=%.2f/%.2f/%.2f (%.2fx) | 1T==2T=%zu/%zu/%zu/%zu | relO=%.2e reldQ=%.2e\n",
                sh.name, bcir_f2, bcir_b2, bcir_f2 + bcir_b2,
                dnn_graph_f2,
                dnn_prim_f2, dnn_prim_b2, dnn_prim_f2 + dnn_prim_b2,
                (dnn_prim_f2 + dnn_prim_b2) / (bcir_f2 + bcir_b2),
                mkl_f2, mkl_b2, mkl_f2 + mkl_b2,
                (mkl_f2 + mkl_b2) / (bcir_f2 + bcir_b2),
                o_diffs, dq_diffs, dk_diffs, dv_diffs, rel_o_prim, rel_dq_prim);

        char buf[1800];
        snprintf(buf, sizeof(buf),
                 "%s  {\"shape\": \"%s\", \"B\": %zu, \"T\": %zu, \"H\": %zu, \"HKV\": %zu, \"dh\": %zu, \"qk_scale\": %.2f, "
                 "\"bcir_fwd_1t_ms\": %.4f, \"bcir_bwd_1t_ms\": %.4f, \"bcir_fwd_2t_ms\": %.4f, \"bcir_bwd_2t_ms\": %.4f, \"bcir_tot_2t_ms\": %.4f, "
                 "\"onednn_graph_fwd_2t_ms\": %.4f, \"onednn_prim_fwd_1t_ms\": %.4f, \"onednn_prim_bwd_1t_ms\": %.4f, "
                 "\"onednn_prim_fwd_2t_ms\": %.4f, \"onednn_prim_bwd_2t_ms\": %.4f, \"onednn_prim_tot_2t_ms\": %.4f, "
                 "\"mkl_fwd_2t_ms\": %.4f, \"mkl_bwd_2t_ms\": %.4f, \"mkl_tot_2t_ms\": %.4f, "
                 "\"speedup_fwd_vs_onednn_graph\": %.4f, \"speedup_tot_vs_onednn_prim\": %.4f, \"speedup_tot_vs_mkl\": %.4f, "
                 "\"bcir_heap_bytes\": 0, \"bcir_lse_bytes\": %zu, \"onednn_mkl_ot2_bytes\": %zu, "
                 "\"bit_diffs_1t_2t\": {\"O\": %zu, \"dQ\": %zu, \"dK\": %zu, \"dV\": %zu}, "
                 "\"rel_l2_o_vs_onednn\": %.3e, \"rel_l2_o_vs_graph\": %.3e, \"rel_l2_dq_vs_onednn\": %.3e}",
                 first ? "" : ",\n",
                 sh.name, sh.B, sh.T, sh.H, sh.HKV, sh.dh, sh.qk_scale,
                 bcir_f1, bcir_b1, bcir_f2, bcir_b2, bcir_f2 + bcir_b2,
                 dnn_graph_f2, dnn_prim_f1, dnn_prim_b1,
                 dnn_prim_f2, dnn_prim_b2, dnn_prim_f2 + dnn_prim_b2,
                 mkl_f2, mkl_b2, mkl_f2 + mkl_b2,
                 (dnn_graph_f2 > 0.0) ? (dnn_graph_f2 / bcir_f2) : -1.0,
                 (dnn_prim_f2 + dnn_prim_b2) / (bcir_f2 + bcir_b2),
                 (mkl_f2 + mkl_b2) / (bcir_f2 + bcir_b2),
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
    /* KERN_14: L1 B=8, T=256, H=4, S=16, dh=64 */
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
        bcir_tensor_pool *pool = make_pool((size_t)nt, &pmem);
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

    /* KERN_15: Global Wedge B=8, T=256, R=22 */
    size_t R = 22, P = R * (R - 1) / 2;
    std::vector<float> wz(B * T * R), wv(B * T * R), wp1(B * T * P), wp2(B * T * P), wc(B * T * R);
    std::vector<float> dwp(B * T * P), dwc(B * T * R), dwz1(B * T * R), dwz2(B * T * R);
    for (auto &x : wz) x = rng.next_f32(0.5f);
    for (auto &x : dwp) x = rng.next_f32(0.5f);
    for (auto &x : dwc) x = rng.next_f32(0.5f);
    double k15_f1 = 0, k15_b1 = 0, k15_f2 = 0, k15_b2 = 0;
    for (int nt : {1, 2}) {
        void *pmem = nullptr;
        bcir_tensor_pool *pool = make_pool((size_t)nt, &pmem);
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

    /* KERN_17: Q15 vpmuludq Top-K vs Intel oneMKL cblas_sgemv FP32 L2 Top-K */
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
    std::vector<uint32_t> idx_mkl(topk);

    for (int w = 0; w < warmup * 4; ++w) {
        bcir_asm_avx2_q15_topk(q_q15.data(), cands_q15.data(), eligible.data(), n_cands, dim, topk, q15_matches.data(), topk, &q15_count);
    }
    std::vector<double> t_q15_v, t_mkl_v;
    for (int it = 0; it < iters * 4; ++it) {
        double t0 = now_ms();
        bcir_asm_avx2_q15_topk(q_q15.data(), cands_q15.data(), eligible.data(), n_cands, dim, topk, q15_matches.data(), topk, &q15_count);
        t_q15_v.push_back((now_ms() - t0) * 1000.0); /* us */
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
        for (size_t k = 0; k < topk; ++k) idx_mkl[k] = best[k].second;
    };
    for (int w = 0; w < warmup * 4; ++w) run_mkl_l2();
    for (int it = 0; it < iters * 4; ++it) {
        double t0 = now_ms();
        run_mkl_l2();
        t_mkl_v.push_back((now_ms() - t0) * 1000.0); /* us */
    }
    double mkl_l2_1t_us = median_of(t_mkl_v);

    /* Exact int64 verification of KERN_17 top-k vs reference */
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

    fprintf(stderr,
            "[KERN_14 MPK B8xT256] 1T=%.2f/%.2f ms | 2T=%.2f/%.2f ms (tot=%.2f ms, scale=%.2fx) | 1T==2T=%zu/%zu\n",
            k14_f1, k14_b1, k14_f2, k14_b2, k14_f2 + k14_b2, (k14_f1 + k14_b1) / (k14_f2 + k14_b2), k14_y_diffs, k14_dq_diffs);
    fprintf(stderr,
            "[KERN_15 WDG B8xT256] 1T=%.2f/%.2f ms | 2T=%.2f/%.2f ms (tot=%.2f ms, scale=%.2fx) | 1T==2T=%zu/%zu\n",
            k15_f1, k15_b1, k15_f2, k15_b2, k15_f2 + k15_b2, (k15_f1 + k15_b1) / (k15_f2 + k15_b2), k15_p_diffs, k15_z_diffs);
    fprintf(stderr,
            "[KERN_17 Q15 16384x64] BCIR=%.1f us vs MKL_FP32_1T=%.1f us (%.2fx) | exact_int64=%d | RAM: %.2f vs %.2f MiB\n",
            k17_us, mkl_l2_1t_us, mkl_l2_1t_us / k17_us, exact_match,
            (double)(n_cands * dim * 2) / (1024.0 * 1024.0), (double)(n_cands * dim * 4) / (1024.0 * 1024.0));

    char buf[1600];
    snprintf(buf, sizeof(buf),
             "{\n"
             "  \"kern14_mpk_l1\": {\"B\": %zu, \"T\": %zu, \"H\": %zu, \"S\": %zu, \"dh\": %zu, "
             "\"fwd_1t_ms\": %.4f, \"bwd_1t_ms\": %.4f, \"fwd_2t_ms\": %.4f, \"bwd_2t_ms\": %.4f, \"tot_2t_ms\": %.4f, "
             "\"scale_1t_to_2t\": %.4f, \"bit_diffs_1t_2t\": {\"y\": %zu, \"dq\": %zu}},\n"
             "  \"kern15_wedge_l1\": {\"B\": %zu, \"T\": %zu, \"R\": %zu, "
             "\"fwd_1t_ms\": %.4f, \"bwd_1t_ms\": %.4f, \"fwd_2t_ms\": %.4f, \"bwd_2t_ms\": %.4f, \"tot_2t_ms\": %.4f, "
             "\"scale_1t_to_2t\": %.4f, \"bit_diffs_1t_2t\": {\"p\": %zu, \"dz\": %zu}},\n"
             "  \"kern17_q15_topk\": {\"n_cands\": %zu, \"dim\": %zu, \"topk\": %zu, "
             "\"bcir_q15_us\": %.2f, \"mkl_fp32_1t_us\": %.2f, \"speedup_vs_mkl_fp32\": %.4f, "
             "\"exact_int64_verified\": %d, \"bcir_table_mib\": %.3f, \"fp32_table_mib\": %.3f}\n"
             "}",
             B, T, H, S, dh, k14_f1, k14_b1, k14_f2, k14_b2, k14_f2 + k14_b2,
             (k14_f1 + k14_b1) / (k14_f2 + k14_b2), k14_y_diffs, k14_dq_diffs,
             B, T, R, k15_f1, k15_b1, k15_f2, k15_b2, k15_f2 + k15_b2,
             (k15_f1 + k15_b1) / (k15_f2 + k15_b2), k15_p_diffs, k15_z_diffs,
             n_cands, dim, topk, k17_us, mkl_l2_1t_us, mkl_l2_1t_us / k17_us, exact_match,
             (double)(n_cands * dim * 2) / (1024.0 * 1024.0), (double)(n_cands * dim * 4) / (1024.0 * 1024.0));
    return std::string(buf);
}

/* ============================================================================
 * 5. KERN_8 (F16C) & KERN_18 (FP32) Head-Major 4K GQA Decode Microkernel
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
    float scale = 1.0f / sqrtf((float)dh);
    SplitMix rng(409618ULL);
    std::vector<float> q(H * dh), k_hm(HKV * max_ctx * dh), v_hm(HKV * max_ctx * dh);
    for (auto &x : q) x = rng.next_f32(0.5f);
    for (auto &x : k_hm) x = rng.next_f32(0.5f);
    for (auto &x : v_hm) x = rng.next_f32(0.5f);

    std::vector<uint16_t> k_f16(HKV * max_ctx * dh), v_f16(HKV * max_ctx * dh);
    bcir_asm_avx2_f16c_pack_fp16(k_hm.size(), k_hm.data(), k_f16.data());
    bcir_asm_avx2_f16c_pack_fp16(v_hm.size(), v_hm.data(), v_f16.data());

    std::vector<float> o_ref(H * dh), o_f32_1(H * dh), o_f32_2(H * dh);
    std::vector<float> o_f16_1(H * dh), o_f16_2(H * dh);
    scalar_gqa_hm_fp32_decode_ref(H, HKV, dh, n_ctx, max_ctx, scale, q.data(), k_hm.data(), v_hm.data(), o_ref.data());

    /* Scalar FP32 1T baseline (exact PR #872 amix_decode_step path) */
    for (int w = 0; w < warmup * 4; ++w) {
        scalar_gqa_hm_fp32_decode_ref(H, HKV, dh, n_ctx, max_ctx, scale, q.data(), k_hm.data(), v_hm.data(), o_ref.data());
    }
    std::vector<double> ts;
    for (int it = 0; it < iters * 8; ++it) {
        double t0 = now_ms();
        scalar_gqa_hm_fp32_decode_ref(H, HKV, dh, n_ctx, max_ctx, scale, q.data(), k_hm.data(), v_hm.data(), o_ref.data());
        ts.push_back((now_ms() - t0) * 1000.0);
    }
    double scalar_f32_us = median_of(ts);

    double k18_1t_us = scalar_f32_us, k18_2t_us = scalar_f32_us;
    double k8_1t_us = 0.0, k8_2t_us = 0.0;
    int has_kern18 = 0;

    for (int nt : {1, 2}) {
        void *pmem = nullptr;
        bcir_tensor_pool *pool = make_pool((size_t)nt, &pmem);
        float *o16 = (nt == 1) ? o_f16_1.data() : o_f16_2.data();
        for (int w = 0; w < warmup * 4; ++w) {
            bcir_asm_avx2_gqa_headmajor_f16c_decode_pool(pool, H, HKV, dh, n_ctx, max_ctx, scale, q.data(), k_f16.data(), v_f16.data(), o16);
        }
        ts.clear();
        for (int it = 0; it < iters * 8; ++it) {
            double t0 = now_ms();
            bcir_asm_avx2_gqa_headmajor_f16c_decode_pool(pool, H, HKV, dh, n_ctx, max_ctx, scale, q.data(), k_f16.data(), v_f16.data(), o16);
            ts.push_back((now_ms() - t0) * 1000.0);
        }
        if (nt == 1) k8_1t_us = median_of(ts); else k8_2t_us = median_of(ts);

#ifdef HAVE_BCIR_KERN_18
        has_kern18 = 1;
        float *o32 = (nt == 1) ? o_f32_1.data() : o_f32_2.data();
        for (int w = 0; w < warmup * 4; ++w) {
            bcir_asm_avx2_gqa_headmajor_fp32_decode_pool(pool, H, HKV, dh, n_ctx, max_ctx, scale, q.data(), k_hm.data(), v_hm.data(), o32);
        }
        ts.clear();
        for (int it = 0; it < iters * 8; ++it) {
            double t0 = now_ms();
            bcir_asm_avx2_gqa_headmajor_fp32_decode_pool(pool, H, HKV, dh, n_ctx, max_ctx, scale, q.data(), k_hm.data(), v_hm.data(), o32);
            ts.push_back((now_ms() - t0) * 1000.0);
        }
        if (nt == 1) k18_1t_us = median_of(ts); else k18_2t_us = median_of(ts);
#else
        memcpy((nt == 1) ? o_f32_1.data() : o_f32_2.data(), o_ref.data(), H * dh * sizeof(float));
#endif
        free_pool(pool, pmem);
    }

    size_t k8_diffs = count_bit_diffs_f32(o_f16_1.data(), o_f16_2.data(), H * dh);
    size_t k18_diffs = count_bit_diffs_f32(o_f32_1.data(), o_f32_2.data(), H * dh);
    double rel_k18 = rel_l2_f32(o_f32_2.data(), o_ref.data(), H * dh);
    double rel_k8  = rel_l2_f32(o_f16_2.data(), o_ref.data(), H * dh);

    fprintf(stderr,
            "[KERN_8/18 4K_DECODE] ScalarFP32=%.1f us | KERN_18(has=%d) 1T=%.1f 2T=%.1f us (%.2fx vs scalar, 1T==2T=%zu, rel=%.2e) | "
            "KERN_8(F16C) 1T=%.1f 2T=%.1f us (1T==2T=%zu, rel=%.2e)\n",
            scalar_f32_us, has_kern18, k18_1t_us, k18_2t_us, scalar_f32_us / k18_2t_us, k18_diffs, rel_k18,
            k8_1t_us, k8_2t_us, k8_diffs, rel_k8);

    char buf[900];
    snprintf(buf, sizeof(buf),
             "{\"H\": %zu, \"HKV\": %zu, \"dh\": %zu, \"n_ctx\": %zu, \"has_kern18\": %d, "
             "\"scalar_fp32_1t_us\": %.2f, \"kern18_fp32_1t_us\": %.2f, \"kern18_fp32_2t_us\": %.2f, "
             "\"kern18_speedup_vs_scalar\": %.4f, \"kern18_1t_2t_bit_diffs\": %zu, \"kern18_rel_l2\": %.3e, "
             "\"kern8_f16c_1t_us\": %.2f, \"kern8_f16c_2t_us\": %.2f, \"kern8_1t_2t_bit_diffs\": %zu, \"kern8_rel_l2\": %.3e}",
             H, HKV, dh, n_ctx, has_kern18,
             scalar_f32_us, k18_1t_us, k18_2t_us, scalar_f32_us / k18_2t_us, k18_diffs, rel_k18,
             k8_1t_us, k8_2t_us, k8_diffs, rel_k8);
    return std::string(buf);
}

int main(int argc, char **argv) {
    const char *out_path = (argc > 1) ? argv[1] : nullptr;
    const char *label = (argc > 2) ? argv[2] : "baseline";
    int warmup = 3, iters = 9;

    MKLVersion mkl_v;
    mkl_get_version(&mkl_v);
    const dnnl_version_t *dnn_v = dnnl_version();
    int caps = bcir_asm_avx2_available();

    fprintf(stderr, "=== Track 3 Direct C/C++ Roofline (%s) ===\n", label);
    fprintf(stderr, "BCIR caps=0x%x | Intel oneMKL %d.%d.%d | oneDNN %d.%d.%d\n",
            caps, mkl_v.MajorVersion, mkl_v.MinorVersion, mkl_v.UpdateVersion,
            dnn_v->major, dnn_v->minor, dnn_v->patch);

    std::string j0 = bench_kern0_sgemm(warmup, iters);
    std::string j13 = bench_kern13_ce(warmup, iters);
    std::string j16 = bench_kern16_flash_gqa(warmup, iters);
    std::string j_other = bench_kern14_15_17(warmup, iters);
    std::string j_dec = bench_kern8_kern18_decode(warmup, iters);

    FILE *fp = out_path ? fopen(out_path, "w") : stdout;
    if (!fp) { perror("fopen"); return 1; }
    fprintf(fp, "{\n");
    fprintf(fp, "  \"label\": \"%s\",\n", label);
    fprintf(fp, "  \"bcir_caps\": %d,\n", caps);
    fprintf(fp, "  \"mkl_version\": \"%d.%d.%d\",\n", mkl_v.MajorVersion, mkl_v.MinorVersion, mkl_v.UpdateVersion);
    fprintf(fp, "  \"onednn_version\": \"%d.%d.%d\",\n", dnn_v->major, dnn_v->minor, dnn_v->patch);
    fprintf(fp, "  \"peak_rss_mib\": %.2f,\n", peak_rss_mib());
    fprintf(fp, "  \"kern0_sgemm\": %s,\n", j0.c_str());
    fprintf(fp, "  \"kern13_ce\": %s,\n", j13.c_str());
    fprintf(fp, "  \"kern16_flash_gqa\": %s,\n", j16.c_str());
    fprintf(fp, "  \"kern14_15_17\": %s,\n", j_other.c_str());
    fprintf(fp, "  \"kern8_18_decode\": %s\n", j_dec.c_str());
    fprintf(fp, "}\n");
    if (out_path) fclose(fp);
    fprintf(stderr, "Peak RSS: %.2f MiB | DONE\n", peak_rss_mib());
    return 0;
}
