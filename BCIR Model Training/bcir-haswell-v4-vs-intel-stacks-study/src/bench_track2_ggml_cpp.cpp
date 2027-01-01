/*===- bench_track2_ggml_cpp.cpp - Zero-Python ggml v1.2.0 4K Decode Harness ===
 * Pure C++ llama.cpp/ggml v1.2.0 (AVX2 + FMA + F16C) cached B=1 4K decode &
 * T=64 TTFT prefill benchmark on the EXACT trained BCIR B0_GQA L1 checkpoint
 * (6L, D=256, H=4, HKV=2, dh=64, FF=688, V=4096, tied, rope_base=10000).
 * Supports BOTH exact FP32 (GGML_TYPE_F32 weights + F32 KV) AND F16C
 * (GGML_TYPE_F16 weights + F16 KV) via ggml_flash_attn_ext + GGML_ROPE_TYPE_NEOX.
 *===------------------------------------------------------------------------===*/
#define _POSIX_C_SOURCE 200809L

#include "ggml.h"
#include "ggml-alloc.h"
#include "ggml-backend.h"
#include "ggml-cpu.h"

#include <sys/resource.h>
#include <time.h>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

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

struct B0Config {
    int V = 4096;
    int D = 256;
    int H = 4;
    int HKV = 2;
    int dh = 64;
    int L = 6;
    int FF = 688;
    int tied = 0;
    int max_ctx = 4096;
    float rope_base = 10000.0f;
    float rms_eps = 1e-5f;
};

struct LayerW {
    ggml_tensor *norm1, *wq, *wk, *wv, *wo;
    ggml_tensor *norm2, *wgate, *wup, *wdown;
    ggml_tensor *k_cache, *v_cache; /* [dh, max_ctx, HKV] */
};

struct GgmlB0Model {
    B0Config cfg;
    bool use_f16 = false;
    ggml_context *ctx_w = nullptr;
    ggml_context *ctx_kv = nullptr;
    ggml_tensor *embed = nullptr;
    ggml_tensor *final_norm = nullptr;
    ggml_tensor *lm_head = nullptr;
    std::vector<LayerW> layers;
    size_t kv_bytes = 0;
    size_t max_scratch_used = 0;

    void init(const char *weights_bin, bool f16) {
        use_f16 = f16;
        ggml_type wt = f16 ? GGML_TYPE_F16 : GGML_TYPE_F32;
        size_t w_elem_sz = f16 ? 2u : 4u;
        {
            FILE *fp = fopen(weights_bin, "rb");
            if (!fp) { perror("fopen weights"); abort(); }
            fseek(fp, 0, SEEK_END);
            size_t n_floats = (size_t)ftell(fp) / sizeof(float);
            fseek(fp, 0, SEEK_SET);
            std::vector<float> raw(n_floats);
            if (fread(raw.data(), sizeof(float), n_floats, fp) != n_floats) { perror("fread"); abort(); }
            fclose(fp);

            size_t w_mem = n_floats * w_elem_sz + 1u * 1024u * 1024u;
            ggml_init_params wp = { w_mem, nullptr, false };
            ctx_w = ggml_init(wp);

            size_t cur = 0;
            auto load_1d = [&](int n) -> ggml_tensor * {
                ggml_tensor *t = ggml_new_tensor_1d(ctx_w, GGML_TYPE_F32, n);
                memcpy(t->data, raw.data() + cur, (size_t)n * sizeof(float));
                cur += (size_t)n;
                return t;
            };
            /* BCIR row-major [rows, cols] -> ggml ne0=cols, ne1=rows! */
            auto load_2d = [&](int rows, int cols, ggml_type ttype) -> ggml_tensor * {
                ggml_tensor *t = ggml_new_tensor_2d(ctx_w, ttype, cols, rows);
                size_t n = (size_t)rows * (size_t)cols;
                if (ttype == GGML_TYPE_F32) {
                    memcpy(t->data, raw.data() + cur, n * sizeof(float));
                } else {
                    ggml_fp32_to_fp16_row(raw.data() + cur, (ggml_fp16_t *)t->data, (int64_t)n);
                }
                cur += n;
                return t;
            };

            /* Keep embed F32 for ggml_get_rows, or F16 (ggml_get_rows supports F16 directly!) */
            embed = load_2d(cfg.V, cfg.D, wt);
            layers.resize(cfg.L);
            for (int l = 0; l < cfg.L; ++l) {
                auto &ly = layers[l];
                ly.norm1 = load_1d(cfg.D);
                ly.wq    = load_2d(cfg.H * cfg.dh, cfg.D, wt);
                ly.wk    = load_2d(cfg.HKV * cfg.dh, cfg.D, wt);
                ly.wv    = load_2d(cfg.HKV * cfg.dh, cfg.D, wt);
                ly.wo    = load_2d(cfg.D, cfg.D, wt);
                ly.norm2 = load_1d(cfg.D);
                ly.wgate = load_2d(cfg.FF, cfg.D, wt);
                ly.wup   = load_2d(cfg.FF, cfg.D, wt);
                ly.wdown = load_2d(cfg.D, cfg.FF, wt);
            }
            final_norm = load_1d(cfg.D);
            lm_head = cfg.tied ? embed : load_2d(cfg.V, cfg.D, wt);
            if (cur != n_floats) {
                fprintf(stderr, "ERROR: weight cursor %zu != %zu\n", cur, n_floats);
                abort();
            }
        } /* Release temporary raw FP32 loader buffer before allocating KV cache */

        size_t kv_elem_sz = f16 ? 2u : 4u;
        kv_bytes = (size_t)cfg.L * 2u * (size_t)cfg.HKV * (size_t)cfg.max_ctx * (size_t)cfg.dh * kv_elem_sz;
        ggml_init_params kvp = { kv_bytes + 512u * 1024u, nullptr, false };
        ctx_kv = ggml_init(kvp);
        for (int l = 0; l < cfg.L; ++l) {
            auto &ly = layers[l];
            /* Head-major KV cache [dh, max_ctx, HKV] */
            ly.k_cache = ggml_new_tensor_3d(ctx_kv, wt, cfg.dh, cfg.max_ctx, cfg.HKV);
            ly.v_cache = ggml_new_tensor_3d(ctx_kv, wt, cfg.dh, cfg.max_ctx, cfg.HKV);
            memset(ly.k_cache->data, 0, ggml_nbytes(ly.k_cache));
            memset(ly.v_cache->data, 0, ggml_nbytes(ly.v_cache));
        }
    }

    ~GgmlB0Model() {
        if (ctx_kv) ggml_free(ctx_kv);
        if (ctx_w) ggml_free(ctx_w);
    }

    void reset_kv() {
        for (auto &ly : layers) {
            memset(ly.k_cache->data, 0, ggml_nbytes(ly.k_cache));
            memset(ly.v_cache->data, 0, ggml_nbytes(ly.v_cache));
        }
    }

    /* Run n_tok tokens starting at n_past using ggml_graph_compute_with_ctx */
    void forward(const int32_t *tokens, int n_tok, int n_past, int n_threads,
                 void *scratch_buf, size_t scratch_bytes, float *logits_out) {
        ggml_init_params gp = { scratch_bytes, scratch_buf, false };
        ggml_context *ctx = ggml_init(gp);
        ggml_cgraph *gf = ggml_new_graph_custom(ctx, 2048, false);

        ggml_tensor *inp_tok = ggml_new_tensor_1d(ctx, GGML_TYPE_I32, n_tok);
        memcpy(inp_tok->data, tokens, (size_t)n_tok * sizeof(int32_t));
        ggml_tensor *inp_pos = ggml_new_tensor_1d(ctx, GGML_TYPE_I32, n_tok);
        int32_t *pos_ptr = (int32_t *)inp_pos->data;
        for (int i = 0; i < n_tok; ++i) pos_ptr[i] = n_past + i;

        int n_kv = n_past + n_tok;
        ggml_tensor *kq_mask = nullptr;
        if (n_tok > 1) {
            /* Causal mask [n_kv, n_tok] in F16 as required by ggml_flash_attn_ext */
            kq_mask = ggml_new_tensor_2d(ctx, GGML_TYPE_F16, n_kv, n_tok);
            ggml_fp16_t *mp = (ggml_fp16_t *)kq_mask->data;
            ggml_fp16_t z0 = ggml_fp32_to_fp16(0.0f);
            ggml_fp16_t ninf = ggml_fp32_to_fp16(-INFINITY);
            for (int r = 0; r < n_tok; ++r) {
                for (int c = 0; c < n_kv; ++c) {
                    mp[r * n_kv + c] = (c <= n_past + r) ? z0 : ninf;
                }
            }
        }

        ggml_tensor *cur = ggml_get_rows(ctx, embed, inp_tok); /* [D, n_tok] */
        float scale = 1.0f / sqrtf((float)cfg.dh);

        for (int l = 0; l < cfg.L; ++l) {
            auto &ly = layers[l];
            ggml_tensor *n1 = ggml_mul(ctx, ggml_rms_norm(ctx, cur, cfg.rms_eps), ly.norm1);

            ggml_tensor *q = ggml_mul_mat(ctx, ly.wq, n1); /* [H*dh, n_tok] */
            ggml_tensor *k = ggml_mul_mat(ctx, ly.wk, n1); /* [HKV*dh, n_tok] */
            ggml_tensor *v = ggml_mul_mat(ctx, ly.wv, n1); /* [HKV*dh, n_tok] */

            q = ggml_reshape_3d(ctx, q, cfg.dh, cfg.H, n_tok);
            k = ggml_reshape_3d(ctx, k, cfg.dh, cfg.HKV, n_tok);
            v = ggml_reshape_3d(ctx, v, cfg.dh, cfg.HKV, n_tok);

            /* Half-split NeoX RoPE matching BCIR exact formula */
            q = ggml_rope_ext(ctx, q, inp_pos, nullptr, cfg.dh, GGML_ROPE_TYPE_NEOX,
                              0, cfg.rope_base, 1.0f, 0.0f, 1.0f, 0.0f, 0.0f);
            k = ggml_rope_ext(ctx, k, inp_pos, nullptr, cfg.dh, GGML_ROPE_TYPE_NEOX,
                              0, cfg.rope_base, 1.0f, 0.0f, 1.0f, 0.0f, 0.0f);

            /* Permute to [dh, n_tok, HKV] and copy into head-major KV cache [dh, max_ctx, HKV] */
            ggml_tensor *k_p = ggml_permute(ctx, k, 0, 2, 1, 3); /* [dh, n_tok, HKV] */
            ggml_tensor *v_p = ggml_permute(ctx, v, 0, 2, 1, 3); /* [dh, n_tok, HKV] */

            size_t kv_off = (size_t)n_past * ly.k_cache->nb[1];
            ggml_tensor *k_dst = ggml_view_3d(ctx, ly.k_cache, cfg.dh, n_tok, cfg.HKV,
                                              ly.k_cache->nb[1], ly.k_cache->nb[2], kv_off);
            ggml_tensor *v_dst = ggml_view_3d(ctx, ly.v_cache, cfg.dh, n_tok, cfg.HKV,
                                              ly.v_cache->nb[1], ly.v_cache->nb[2], kv_off);
            ggml_build_forward_expand(gf, ggml_cpy(ctx, k_p, k_dst));
            ggml_build_forward_expand(gf, ggml_cpy(ctx, v_p, v_dst));

            ggml_tensor *k_view = ggml_view_3d(ctx, ly.k_cache, cfg.dh, n_kv, cfg.HKV,
                                               ly.k_cache->nb[1], ly.k_cache->nb[2], 0);
            ggml_tensor *v_view = ggml_view_3d(ctx, ly.v_cache, cfg.dh, n_kv, cfg.HKV,
                                               ly.v_cache->nb[1], ly.v_cache->nb[2], 0);

            /* q for flash_attn_ext: [dh, n_tok, H, 1] */
            ggml_tensor *q_p = ggml_permute(ctx, q, 0, 2, 1, 3);
            ggml_tensor *att = ggml_flash_attn_ext(ctx, q_p, k_view, v_view, kq_mask, scale, 0.0f, 0.0f);
            /* att is already [dh, H, n_tok, 1] -> reshape to [D, n_tok] */
            ggml_tensor *att_flat = ggml_reshape_2d(ctx, ggml_cont(ctx, att), cfg.D, n_tok);

            ggml_tensor *x_mid = ggml_add(ctx, cur, ggml_mul_mat(ctx, ly.wo, att_flat));

            ggml_tensor *n2 = ggml_mul(ctx, ggml_rms_norm(ctx, x_mid, cfg.rms_eps), ly.norm2);
            ggml_tensor *gate = ggml_silu(ctx, ggml_mul_mat(ctx, ly.wgate, n2));
            ggml_tensor *up   = ggml_mul_mat(ctx, ly.wup, n2);
            ggml_tensor *h    = ggml_mul(ctx, gate, up);
            cur = ggml_add(ctx, x_mid, ggml_mul_mat(ctx, ly.wdown, h));
        }

        ggml_tensor *xf = ggml_mul(ctx, ggml_rms_norm(ctx, cur, cfg.rms_eps), final_norm);
        ggml_tensor *logits = ggml_mul_mat(ctx, lm_head, xf); /* [V, n_tok] */
        ggml_build_forward_expand(gf, logits);

        ggml_graph_compute_with_ctx(ctx, gf, n_threads);
        size_t used = ggml_used_mem(ctx);
        if (used > max_scratch_used) max_scratch_used = used;

        if (logits_out) {
            /* Copy last token logits */
            const float *src = (const float *)logits->data + (size_t)(n_tok - 1) * (size_t)cfg.V;
            memcpy(logits_out, src, (size_t)cfg.V * sizeof(float));
        }
        ggml_free(ctx);
    }
};

int main(int argc, char **argv) {
    if (argc < 5) {
        fprintf(stderr, "Usage: %s <weights.bin> <f32|f16> <threads> <out.json> [logits_out.bin]\n", argv[0]);
        return 1;
    }
    const char *wpath = argv[1];
    bool use_f16 = (strcmp(argv[2], "f16") == 0);
    int n_threads = atoi(argv[3]);
    const char *out_json = argv[4];
    const char *logits_bin = (argc > 5) ? argv[5] : nullptr;

    double t_init0 = now_ms();
    GgmlB0Model m;
    m.init(wpath, use_f16);
    double init_ms = now_ms() - t_init0;

    /* Uninitialized 64B-aligned graph arena so unused pages are never prefaulted into RSS */
    const size_t scratch_cap = 16u * 1024u * 1024u;
    void *scratch_buf = nullptr;
    if (posix_memalign(&scratch_buf, 64u, scratch_cap) != 0 || !scratch_buf) {
        perror("posix_memalign scratch");
        return 1;
    }
    std::vector<float> logits(m.cfg.V);

    /* Deterministic prompt & decode stream matching BCIR Track 2 */
    std::vector<int32_t> prompt(64);
    for (int i = 0; i < 64; ++i) prompt[i] = (i * 37 + 13) % m.cfg.V;

    /* 1. Warmup + 64-step parity logits dump (1-token autoregressive matching amix_decode_step) */
    m.reset_kv();
    std::vector<float> parity_logits;
    if (logits_bin) parity_logits.resize(64u * (size_t)m.cfg.V);
    for (int t = 0; t < 64; ++t) {
        int32_t tk = prompt[t];
        m.forward(&tk, 1, t, n_threads, scratch_buf, scratch_cap, logits.data());
        if (logits_bin) memcpy(parity_logits.data() + (size_t)t * (size_t)m.cfg.V, logits.data(), (size_t)m.cfg.V * sizeof(float));
    }
    if (logits_bin) {
        FILE *lf = fopen(logits_bin, "wb");
        fwrite(parity_logits.data(), sizeof(float), parity_logits.size(), lf);
        fclose(lf);
    }

    /* 2. TTFT prefill benchmark (T_prompt = 64, median of 7 runs) */
    std::vector<double> ttft_ms_v;
    for (int r = 0; r < 7; ++r) {
        m.reset_kv();
        double t0 = now_ms();
        m.forward(prompt.data(), 64, 0, n_threads, scratch_buf, scratch_cap, logits.data());
        ttft_ms_v.push_back(now_ms() - t0);
    }
    std::sort(ttft_ms_v.begin(), ttft_ms_v.end());
    double ttft_64_ms = ttft_ms_v[3];

    /* 3. Full 4K cached autoregressive decode sweep (0 -> 4096) with windowed tok/s */
    m.reset_kv();
    const int checkpoints[] = {64, 256, 1024, 2048, 4096};
    double win_ms[5] = {0}, win_toks[5] = {0};
    double total_4k_ms = 0.0;
    int cur_tok = prompt[0];
    double t_all0 = now_ms();
    for (int pos = 0; pos < 4096; ++pos) {
        double ts0 = now_ms();
        m.forward(&cur_tok, 1, pos, n_threads, scratch_buf, scratch_cap, logits.data());
        double dt = now_ms() - ts0;
        /* Sample windows: 32 steps immediately preceding each checkpoint */
        for (int ci = 0; ci < 5; ++ci) {
            int cp = checkpoints[ci];
            if (pos >= cp - 32 && pos < cp) {
                win_ms[ci] += dt;
                win_toks[ci] += 1.0;
            }
        }
        /* Greedy next token */
        int best = 0;
        float bv = logits[0];
        for (int v = 1; v < m.cfg.V; ++v) if (logits[v] > bv) { bv = logits[v]; best = v; }
        cur_tok = best;
    }
    total_4k_ms = now_ms() - t_all0;
    double mean_4k_tok_s = 4096.0 / (total_4k_ms * 1e-3);

    /* Capture single-model serving Peak RSS before determinism check */
    double rss = peak_rss_mib();

    /* 4. 1T vs 2T bit determinism check on prompt=64 */
    std::vector<float> lg_1t(m.cfg.V), lg_2t(m.cfg.V);
    m.reset_kv();
    m.forward(prompt.data(), 64, 0, 1, scratch_buf, scratch_cap, lg_1t.data());
    m.reset_kv();
    m.forward(prompt.data(), 64, 0, 2, scratch_buf, scratch_cap, lg_2t.data());
    size_t bit_diffs_1t_2t = 0;
    for (int v = 0; v < m.cfg.V; ++v) {
        uint32_t a, b;
        memcpy(&a, &lg_1t[v], 4);
        memcpy(&b, &lg_2t[v], 4);
        if (a != b) ++bit_diffs_1t_2t;
    }

    double kv_mib = (double)m.kv_bytes / (1024.0 * 1024.0);
    double scratch_used_mib = (double)m.max_scratch_used / (1024.0 * 1024.0);
    fprintf(stderr,
            "[ggml v1.2.0 %s %dT] init=%.1fms TTFT64=%.2fms | 4K_mean=%.1f tok/s (%.2fs) | "
            "at64=%.1f at256=%.1f at1024=%.1f at2048=%.1f at4096=%.1f tok/s | "
            "KV=%.2fMiB scratch=%.2fMiB RSS=%.1fMiB | 1T==2T_diffs=%zu\n",
            use_f16 ? "F16C" : "FP32", n_threads, init_ms, ttft_64_ms, mean_4k_tok_s, total_4k_ms * 1e-3,
            win_toks[0] / (win_ms[0] * 1e-3), win_toks[1] / (win_ms[1] * 1e-3),
            win_toks[2] / (win_ms[2] * 1e-3), win_toks[3] / (win_ms[3] * 1e-3),
            win_toks[4] / (win_ms[4] * 1e-3), kv_mib, scratch_used_mib, rss, bit_diffs_1t_2t);

    FILE *fp = fopen(out_json, "w");
    fprintf(fp,
            "{\n"
            "  \"engine\": \"ggml_v1.2.0_%s\",\n"
            "  \"version\": \"1.2.0 (commit 4b32604)\",\n"
            "  \"precision\": \"%s\",\n"
            "  \"threads\": %d,\n"
            "  \"init_ms\": %.3f,\n"
            "  \"ttft_64_ms\": %.3f,\n"
            "  \"total_4k_s\": %.4f,\n"
            "  \"mean_4k_tok_s\": %.2f,\n"
            "  \"tok_s_at_ctx\": {\"64\": %.2f, \"256\": %.2f, \"1024\": %.2f, \"2048\": %.2f, \"4096\": %.2f},\n"
            "  \"ms_per_tok_at_ctx\": {\"64\": %.4f, \"256\": %.4f, \"1024\": %.4f, \"2048\": %.4f, \"4096\": %.4f},\n"
            "  \"kv_state_4k_mib\": %.3f,\n"
            "  \"max_scratch_used_mib\": %.3f,\n"
            "  \"peak_rss_mib\": %.2f,\n"
            "  \"bit_diffs_1t_2t_prompt64\": %zu\n"
            "}\n",
            use_f16 ? "F16C" : "FP32", use_f16 ? "F16C" : "FP32", n_threads,
            init_ms, ttft_64_ms, total_4k_ms * 1e-3, mean_4k_tok_s,
            win_toks[0] / (win_ms[0] * 1e-3), win_toks[1] / (win_ms[1] * 1e-3),
            win_toks[2] / (win_ms[2] * 1e-3), win_toks[3] / (win_ms[3] * 1e-3),
            win_toks[4] / (win_ms[4] * 1e-3),
            win_ms[0] / win_toks[0], win_ms[1] / win_toks[1],
            win_ms[2] / win_toks[2], win_ms[3] / win_toks[3],
            win_ms[4] / win_toks[4],
            kv_mib, scratch_used_mib, rss, bit_diffs_1t_2t);
    fclose(fp);
    free(scratch_buf);
    return 0;
}
