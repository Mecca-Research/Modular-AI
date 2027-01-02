// One B0 model, one calling thread, two CPU workers. All caches are
// session-local. The inference contract freezes weights before first use.
#include "bcir_asm_avx2.h"
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <immintrin.h>
#include <map>
#include <memory>
#include <tuple>
#ifdef USE_DNNL
#include <oneapi/dnnl/dnnl.hpp>
#include <oneapi/tbb/global_control.h>
#else
#include <mkl.h>
#endif

namespace {
using Shape = std::tuple<int, int, int, bool, bool, bool>;
enum { FORWARD, DX, DW, PLANS, HITS, PACKS, PACK_BYTES, LIVE_BYTES, REUSES, COUNT };

struct Session {
    bool train;
    size_t counts[COUNT] = {};
#ifdef USE_DNNL
    using Mem = dnnl::memory;
    using Matmul = dnnl::matmul;
    using Tag = Mem::format_tag;
    using Dims = Mem::dims;
    tbb::global_control limit{tbb::global_control::max_allowed_parallelism, 2};
    dnnl::engine cpu{dnnl::engine::kind::cpu, 0};
    dnnl::stream queue{cpu};
    struct Plan {
        Matmul op;
        Mem x, w, y;
        Mem::desc expected;
        std::map<const float *, Mem> packed;
    };
    std::map<Shape, Plan> plans;

    void run(int m, int n, int k, bool ta, bool tb, const float *a,
             const float *b, float beta, float *c) {
        auto [it, fresh] = plans.try_emplace({m, n, k, ta, tb, beta != 0});
        Plan &p = it->second;
        if (fresh) {
            ++counts[PLANS];
            constexpr auto fp = Mem::data_type::f32;
            Mem::desc src({m, k}, fp, ta ? Tag::ba : Tag::ab);
            Mem::desc weights({k, n}, fp, tb ? Tag::ba : Tag::ab);
            Mem::desc dst({m, n}, fp, Tag::ab);
            dnnl::primitive_attr attr;
            attr.set_fpmath_mode(dnnl::fpmath_mode::strict);
            if (beta) {
                dnnl::post_ops ops;
                ops.append_sum(beta);
                attr.set_post_ops(ops);
            }
            // Give the library a choice of weight layout only where the
            // matrix is immutable. Training always rebinds current buffers.
            auto requested = train ? weights : Mem::desc({k, n}, fp, Tag::any);
            Matmul::primitive_desc pd(cpu, src, requested, dst, attr);
            p.op = Matmul(pd);
            p.expected = pd.weights_desc();
            p.x = Mem(src, cpu, DNNL_MEMORY_NONE);
            p.w = Mem(weights, cpu, DNNL_MEMORY_NONE);
            p.y = Mem(dst, cpu, DNNL_MEMORY_NONE);
        } else ++counts[HITS];
        p.x.set_data_handle(const_cast<float *>(a));
        p.w.set_data_handle(const_cast<float *>(b));
        p.y.set_data_handle(c);
        Mem weight = p.w;
        if (!train && p.expected != p.w.get_desc()) {
            auto [wi, missing] = p.packed.try_emplace(b);
            if (missing) {
                wi->second = Mem(p.expected, cpu);
                dnnl::reorder(p.w, wi->second).execute(queue, p.w, wi->second);
                ++counts[PACKS];
                counts[LIVE_BYTES] += p.expected.get_size();
                counts[PACK_BYTES] += p.expected.get_size();
            } else ++counts[REUSES];
            weight = wi->second;
        }
        p.op.execute(queue, {{DNNL_ARG_SRC, p.x}, {DNNL_ARG_WEIGHTS, weight},
                             {DNNL_ARG_DST, p.y}});
        queue.wait();
    }
#else
#ifdef RAW_MKL
    void run(int m, int n, int k, bool ta, bool tb, const float *a,
             const float *b, float beta, float *c) {
        cblas_sgemm(CblasRowMajor, ta ? CblasTrans : CblasNoTrans,
                    tb ? CblasTrans : CblasNoTrans, m, n, k, 1,
                    a, ta ? m : k, b, tb ? k : n, beta, c, n);
    }
#else
    struct Storage {
        float *data = nullptr;
        size_t bytes = 0;
        ~Storage() { mkl_free(data); }
    };
    // Per shape in training. Per constant matrix and shape in inference.
    std::map<std::pair<Shape, const float *>, Storage> slots;

    void run(int m, int n, int k, bool ta, bool tb, const float *a,
             const float *b, float beta, float *c) {
        if (ta) {
            // dW = error^T * activation. Neither operand is a parameter.
            cblas_sgemm(CblasRowMajor, CblasTrans, CblasNoTrans,
                        m, n, k, 1, a, m, b, n, beta, c, n);
            return;
        }
        auto [it, fresh] = slots.try_emplace(
            std::make_pair(Shape{m, n, k, ta, tb, false}, train ? nullptr : b));
        Storage &s = it->second;
        if (fresh) {
            ++counts[PLANS];
            s.bytes = cblas_sgemm_pack_get_size(CblasBMatrix, m, n, k);
            s.data = static_cast<float *>(mkl_malloc(s.bytes, 64));
            if (!s.bytes || !s.data) std::abort();
            counts[LIVE_BYTES] += s.bytes;
        } else ++counts[HITS];
        if (train || fresh) {
            cblas_sgemm_pack(CblasRowMajor, CblasBMatrix, tb ? CblasTrans : CblasNoTrans,
                             m, n, k, 1, b, tb ? k : n, s.data);
            ++counts[PACKS];
            counts[PACK_BYTES] += s.bytes;
        } else ++counts[REUSES];
        cblas_sgemm_compute(CblasRowMajor, CblasNoTrans, CblasPacked, m, n, k,
                            a, k, s.data, tb ? k : n, beta, c, n);
    }
#endif
#endif
};

std::unique_ptr<Session> state;

void project(int ta, int tb, size_t m, size_t n, size_t k, float alpha,
             const float *a, const float *b, float beta, float *c) {
    if (!state || (ta && tb) || (!state->train && !tb) || alpha != 1 ||
        (beta != 0 && beta != 1) || !m || !n || !k || std::max({m, n, k}) > 4096)
        std::abort();
    state->run(int(m), int(n), int(k), ta, tb, a, b, beta, c);
    ++state->counts[ta ? DW : tb ? FORWARD : DX];
}

// Same deterministic FP64 epilogue as Phase 3 native.c. Pay the cost of
// reading back vendor dW rather than omitting it from clipping.
struct Norm {
    const float *data;
    size_t m, n, tasks;
    double partial[16];
};

void sum_tiles(void *ctx, size_t t) {
    auto &r = *static_cast<Norm *>(ctx);
    size_t groups = (r.m + 5) / 6;
    size_t lo = 6 * (t * groups / r.tasks);
    size_t hi = std::min(r.m, 6 * ((t + 1) * groups / r.tasks));
    double total = 0;
    for (size_t block = lo; block < hi; block += 96) {
        size_t end = std::min(hi, block + 96);
        for (size_t col = 0; col < r.n; col += 16) {
            for (size_t row = block; row < end; row += 6) {
                __m256d s0 = _mm256_setzero_pd(), s1 = s0;
                for (size_t i = row; i < std::min(row + 6, end); ++i) {
                    for (size_t j = 0; j < 16; j += 8) {
                        const float *p = r.data + i * r.n + col + j;
                        __m256d a = _mm256_cvtps_pd(_mm_loadu_ps(p));
                        __m256d b = _mm256_cvtps_pd(_mm_loadu_ps(p + 4));
                        s0 = _mm256_fmadd_pd(a, a, s0);
                        s1 = _mm256_fmadd_pd(b, b, s1);
                    }
                }
                __m256d v = _mm256_add_pd(s0, s1);
                __m128d p = _mm_add_pd(_mm256_castpd256_pd128(v), _mm256_extractf128_pd(v, 1));
                total += _mm_cvtsd_f64(_mm_add_sd(p, _mm_unpackhi_pd(p, p)));
            }
        }
    }
    r.partial[t] = total;
}
} // namespace

extern "C" const char *vendor_start(int training) {
    if (state) return nullptr;
    state = std::make_unique<Session>();
    state->train = training;
    static char text[256];
#ifdef USE_DNNL
    auto v = dnnl_version();
    std::snprintf(text, sizeof text, "%d.%d.%d", v->major, v->minor, v->patch);
#else
    mkl_set_num_threads(2);
    mkl_get_version_string(text, sizeof text);
#endif
    return text;
}
extern "C" void vendor_end() { state.reset(); }
extern "C" size_t vendor_count(size_t field) {
    if (!state || field >= COUNT) std::abort();
    return state->counts[field];
}
extern "C" void __wrap_bcir_asm_avx2_mm_select_pool(
        bcir_tensor_pool *, int ta, int tb, size_t m, size_t n, size_t k, float alpha,
        const float *a, const float *b, float beta, float *c) {
    project(ta, tb, m, n, k, alpha, a, b, beta, c);
}
extern "C" void __wrap_bcir_asm_avx2_fused_swiglu_proj_fwd_pool(
        bcir_tensor_pool *pool, size_t m, size_t k, size_t n, const float *a,
        const float *g, const float *u, float *go, float *uo, float *hidden) {
    project(0, 1, m, n, k, 1, a, g, 0, go);
    project(0, 1, m, n, k, 1, a, u, 0, uo);
    bcir_asm_avx2_swiglu_fwd_pool(pool, m * n, go, uo, hidden);
}
extern "C" void __wrap_bcir_asm_avx2_mm_kblock_dw_gnorm_pool(
        bcir_tensor_pool *pool, int ta, int tb, size_t m, size_t n, size_t k, float alpha,
        const float *a, const float *b, float beta, float *c, double *sq) {
    if (!ta || tb || n % 16 || !sq) std::abort();
    project(ta, tb, m, n, k, alpha, a, b, beta, c);
    Norm norm{c, m, n, std::clamp<size_t>((m + 95) / 96, 2, 16), {}};
    bcir_tensor_pool_run(pool, sum_tiles, &norm, norm.tasks);
    *sq = 0;
    for (size_t i = 0; i < norm.tasks; ++i) *sq += norm.partial[i];
}
