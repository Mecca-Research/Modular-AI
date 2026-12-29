/*===- bench_track2_openvino_cpp.cpp - Zero-Python OpenVINO 2026.5.1 C++ 4K ==
 * Pure C++ OpenVINO 2026.5.1 runtime benchmark on the EXACT trained BCIR B0_GQA
 * L1 checkpoint exported via ONNX:
 *   - Uses ov::pass::MakeStateful to convert past_k/v -> present_k/v pairs into
 *     native OpenVINO ReadValue/Assign internal stateful KV-cache buffers.
 *   - Forces ov::hint::inference_precision(ov::element::f32) so OpenVINO never
 *     attempts Haswell BF16 emulation.
 *   - Measures model load+compile time, TTFT (T=64), cached B=1 4K decode
 *     throughput (ctx 64..4096), Peak RSS, 1T==2T determinism, and 64-step logits.
 *===------------------------------------------------------------------------===*/
#define _POSIX_C_SOURCE 200809L

#include "openvino/openvino.hpp"
#include "openvino/pass/make_stateful.hpp"
#include "openvino/pass/manager.hpp"

#include <sys/resource.h>
#include <time.h>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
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

static void build_rope_tables(int max_ctx, int dh, double rope_base,
                              std::vector<float> &cos_tab, std::vector<float> &sin_tab) {
    int half = dh / 2;
    cos_tab.resize((size_t)max_ctx * (size_t)half);
    sin_tab.resize((size_t)max_ctx * (size_t)half);
    for (int t = 0; t < max_ctx; ++t) {
        for (int k = 0; k < half; ++k) {
            double freq = pow(rope_base, -2.0 * (double)k / (double)dh);
            double ang = (double)t * freq;
            cos_tab[(size_t)t * (size_t)half + (size_t)k] = (float)cos(ang);
            sin_tab[(size_t)t * (size_t)half + (size_t)k] = (float)sin(ang);
        }
    }
}

static ov::CompiledModel compile_b0_stateful(ov::Core &core, const char *onnx_path,
                                             int n_threads, int L, bool kv_f16,
                                             bool *has_beam_out, double *compile_ms_out) {
    double t0 = now_ms();
    auto model = core.read_model(onnx_path);
    bool has_beam = false;
    for (const auto &inp : model->inputs()) {
        if (inp.get_any_name() == "beam_idx") has_beam = true;
    }
    if (has_beam_out) *has_beam_out = has_beam;
    std::map<std::string, std::string> pairs;
    for (int l = 0; l < L; ++l) {
        pairs["past_k_" + std::to_string(l)] = "present_k_" + std::to_string(l);
        pairs["past_v_" + std::to_string(l)] = "present_v_" + std::to_string(l);
    }
    ov::pass::Manager pm;
    pm.register_pass<ov::pass::MakeStateful>(pairs);
    pm.run_passes(model);
    /* Force explicit FP32 compute precision + fixed thread count + 1 stream (latency mode) */
    ov::AnyMap cfg = {
        ov::hint::inference_precision(ov::element::f32),
        ov::hint::performance_mode(ov::hint::PerformanceMode::LATENCY),
        ov::inference_num_threads(n_threads),
        ov::streams::num(1),
        ov::hint::kv_cache_precision(kv_f16 ? ov::element::f16 : ov::element::f32),
    };
    auto compiled = core.compile_model(model, "CPU", cfg);
    if (compile_ms_out) *compile_ms_out = now_ms() - t0;
    return compiled;
}

static void run_step(ov::InferRequest &req, bool has_beam, const int64_t *toks, int n_tok, int n_past,
                     int half, const std::vector<float> &cos_tab, const std::vector<float> &sin_tab,
                     int V, float *logits_out) {
    int n_tot = n_past + n_tok;
    ov::Tensor t_ids(ov::element::i64, {1, (size_t)n_tok});
    memcpy(t_ids.data<int64_t>(), toks, (size_t)n_tok * sizeof(int64_t));

    ov::Tensor t_cos(ov::element::f32, {1, 1, (size_t)n_tok, (size_t)half});
    ov::Tensor t_sin(ov::element::f32, {1, 1, (size_t)n_tok, (size_t)half});
    memcpy(t_cos.data<float>(), cos_tab.data() + (size_t)n_past * (size_t)half,
           (size_t)n_tok * (size_t)half * sizeof(float));
    memcpy(t_sin.data<float>(), sin_tab.data() + (size_t)n_past * (size_t)half,
           (size_t)n_tok * (size_t)half * sizeof(float));

    ov::Tensor t_mask(ov::element::f32, {1, 1, (size_t)n_tok, (size_t)n_tot});
    float *mp = t_mask.data<float>();
    if (n_tok == 1) {
        memset(mp, 0, (size_t)n_tot * sizeof(float));
    } else {
        for (int r = 0; r < n_tok; ++r) {
            for (int c = 0; c < n_tot; ++c) {
                mp[(size_t)r * (size_t)n_tot + (size_t)c] = (c <= n_past + r) ? 0.0f : -1e9f;
            }
        }
    }

    req.set_tensor("input_ids", t_ids);
    req.set_tensor("cos", t_cos);
    req.set_tensor("sin", t_sin);
    req.set_tensor("attn_mask", t_mask);
    if (has_beam) {
        ov::Tensor t_beam(ov::element::i32, {1});
        t_beam.data<int32_t>()[0] = 0;
        req.set_tensor("beam_idx", t_beam);
    }
    req.infer();

    if (logits_out) {
        auto out = req.get_tensor("logits");
        const float *src = out.data<const float>() + (size_t)(n_tok - 1) * (size_t)V;
        memcpy(logits_out, src, (size_t)V * sizeof(float));
    }
}

static void reset_kv_state(ov::InferRequest &req, bool has_beam) {
    req.reset_state();
    if (has_beam) {
        for (auto &&st : req.query_state()) {
            auto cur = st.get_state();
            auto sh = cur.get_shape();
            if (sh.size() == 4 && sh[0] == 0) {
                sh[0] = 1;
                sh[2] = 0;
                st.set_state(ov::Tensor(cur.get_element_type(), sh));
            }
        }
    }
}

int main(int argc, char **argv) {
    if (argc < 4) {
        fprintf(stderr, "Usage: %s <model.onnx|xml> <threads> <out.json> [logits_out.bin] [kv_f32|kv_f16]\n", argv[0]);
        return 1;
    }
    const char *onnx_path = argv[1];
    int n_threads = atoi(argv[2]);
    const char *out_json = argv[3];
    const char *logits_bin = (argc > 4 && argv[4][0] != '\0' && strcmp(argv[4], "-") != 0) ? argv[4] : nullptr;
    bool kv_f16 = (argc > 5 && strcmp(argv[5], "kv_f16") == 0);

    const int V = 4096, dh = 64, half = 32, L = 6, HKV = 2, max_ctx = 4096;
    std::vector<float> cos_tab, sin_tab;
    build_rope_tables(max_ctx, dh, 10000.0, cos_tab, sin_tab);

    ov::Core core;
    auto ov_ver = ov::get_openvino_version();
    double compile_ms = 0.0;
    bool has_beam = false;
    auto compiled = compile_b0_stateful(core, onnx_path, n_threads, L, kv_f16, &has_beam, &compile_ms);
    auto req = compiled.create_infer_request();

    std::vector<int64_t> prompt(64);
    for (int i = 0; i < 64; ++i) prompt[i] = (i * 37 + 13) % V;
    std::vector<float> logits(V);

    /* 1. Warmup + 64-step parity logits dump (1-token autoregressive) */
    reset_kv_state(req, has_beam);
    std::vector<float> parity_logits;
    if (logits_bin) parity_logits.resize(64u * (size_t)V);
    for (int t = 0; t < 64; ++t) {
        int64_t tk = prompt[t];
        run_step(req, has_beam, &tk, 1, t, half, cos_tab, sin_tab, V, logits.data());
        if (logits_bin) memcpy(parity_logits.data() + (size_t)t * (size_t)V, logits.data(), (size_t)V * sizeof(float));
    }
    if (logits_bin) {
        FILE *lf = fopen(logits_bin, "wb");
        fwrite(parity_logits.data(), sizeof(float), parity_logits.size(), lf);
        fclose(lf);
    }

    /* 2. TTFT prefill benchmark (T_prompt = 64, median of 7 runs) */
    std::vector<double> ttft_ms_v;
    for (int r = 0; r < 7; ++r) {
        reset_kv_state(req, has_beam);
        double t0 = now_ms();
        run_step(req, has_beam, prompt.data(), 64, 0, half, cos_tab, sin_tab, V, logits.data());
        ttft_ms_v.push_back(now_ms() - t0);
    }
    std::sort(ttft_ms_v.begin(), ttft_ms_v.end());
    double ttft_64_ms = ttft_ms_v[3];

    /* 3. Full 4K cached autoregressive decode sweep (0 -> 4096) */
    reset_kv_state(req, has_beam);
    const int checkpoints[] = {64, 256, 1024, 2048, 4096};
    double win_ms[5] = {0}, win_toks[5] = {0};
    int64_t cur_tok = prompt[0];
    double t_all0 = now_ms();
    for (int pos = 0; pos < 4096; ++pos) {
        double ts0 = now_ms();
        run_step(req, has_beam, &cur_tok, 1, pos, half, cos_tab, sin_tab, V, logits.data());
        double dt = now_ms() - ts0;
        for (int ci = 0; ci < 5; ++ci) {
            int cp = checkpoints[ci];
            if (pos >= cp - 32 && pos < cp) {
                win_ms[ci] += dt;
                win_toks[ci] += 1.0;
            }
        }
        int best = 0;
        float bv = logits[0];
        for (int v = 1; v < V; ++v) if (logits[v] > bv) { bv = logits[v]; best = v; }
        cur_tok = best;
    }
    double total_4k_ms = now_ms() - t_all0;
    double mean_4k_tok_s = 4096.0 / (total_4k_ms * 1e-3);

    /* Capture single-model serving Peak RSS before determinism allocations */
    double rss = peak_rss_mib();

    /* 4. 1T vs 2T bit determinism check on prompt=64 */
    double dummy_c = 0.0;
    bool hb1 = false, hb2 = false;
    auto c1 = compile_b0_stateful(core, onnx_path, 1, L, kv_f16, &hb1, &dummy_c);
    auto r1 = c1.create_infer_request();
    std::vector<float> lg_1t(V), lg_2t(V);
    reset_kv_state(r1, hb1);
    run_step(r1, hb1, prompt.data(), 64, 0, half, cos_tab, sin_tab, V, lg_1t.data());
    auto c2 = compile_b0_stateful(core, onnx_path, 2, L, kv_f16, &hb2, &dummy_c);
    auto r2 = c2.create_infer_request();
    reset_kv_state(r2, hb2);
    run_step(r2, hb2, prompt.data(), 64, 0, half, cos_tab, sin_tab, V, lg_2t.data());
    size_t bit_diffs_1t_2t = 0;
    for (int v = 0; v < V; ++v) {
        uint32_t a, b;
        memcpy(&a, &lg_1t[v], 4);
        memcpy(&b, &lg_2t[v], 4);
        if (a != b) ++bit_diffs_1t_2t;
    }

    const char *eng_name = !has_beam
        ? "openvino_2026.5.1_cpp_f32"
        : (kv_f16 ? "openvino_2026.5.1_cpp_stateful_sdpa_f16kv" : "openvino_2026.5.1_cpp_stateful_sdpa_f32");
    const char *prec_str = !has_beam
        ? "FP32 (INFERENCE_PRECISION_HINT=f32, MakeStateful)"
        : (kv_f16 ? "FP32 compute + F16 KV (StatefulSDPA)" : "FP32 (StatefulSDPA, f32 KV)");

    double kv_mib = (double)((size_t)L * 2u * (size_t)HKV * (size_t)max_ctx * (size_t)dh * (kv_f16 ? 2u : 4u)) / (1024.0 * 1024.0);
    fprintf(stderr,
            "[OpenVINO %s C++ %s %dT] compile=%.1fms TTFT64=%.2fms | 4K_mean=%.1f tok/s (%.2fs) | "
            "at64=%.1f at256=%.1f at1024=%.1f at2048=%.1f at4096=%.1f tok/s | KV=%.2fMiB RSS=%.1fMiB | 1T==2T_diffs=%zu\n",
            ov_ver.buildNumber, eng_name, n_threads, compile_ms, ttft_64_ms, mean_4k_tok_s, total_4k_ms * 1e-3,
            win_toks[0] / (win_ms[0] * 1e-3), win_toks[1] / (win_ms[1] * 1e-3),
            win_toks[2] / (win_ms[2] * 1e-3), win_toks[3] / (win_ms[3] * 1e-3),
            win_toks[4] / (win_ms[4] * 1e-3), kv_mib, rss, bit_diffs_1t_2t);

    FILE *fp = fopen(out_json, "w");
    fprintf(fp,
            "{\n"
            "  \"engine\": \"%s\",\n"
            "  \"version\": \"%s\",\n"
            "  \"precision\": \"%s\",\n"
            "  \"threads\": %d,\n"
            "  \"init_compile_ms\": %.3f,\n"
            "  \"ttft_64_ms\": %.3f,\n"
            "  \"total_4k_s\": %.4f,\n"
            "  \"mean_4k_tok_s\": %.2f,\n"
            "  \"tok_s_at_ctx\": {\"64\": %.2f, \"256\": %.2f, \"1024\": %.2f, \"2048\": %.2f, \"4096\": %.2f},\n"
            "  \"ms_per_tok_at_ctx\": {\"64\": %.4f, \"256\": %.4f, \"1024\": %.4f, \"2048\": %.4f, \"4096\": %.4f},\n"
            "  \"kv_state_4k_mib\": %.3f,\n"
            "  \"peak_rss_mib\": %.2f,\n"
            "  \"bit_diffs_1t_2t_prompt64\": %zu\n"
            "}\n",
            eng_name, ov_ver.buildNumber, prec_str, n_threads,
            compile_ms, ttft_64_ms, total_4k_ms * 1e-3, mean_4k_tok_s,
            win_toks[0] / (win_ms[0] * 1e-3), win_toks[1] / (win_ms[1] * 1e-3),
            win_toks[2] / (win_ms[2] * 1e-3), win_toks[3] / (win_ms[3] * 1e-3),
            win_toks[4] / (win_ms[4] * 1e-3),
            win_ms[0] / win_toks[0], win_ms[1] / win_toks[1],
            win_ms[2] / win_toks[2], win_ms[3] / win_toks[3],
            win_ms[4] / win_toks[4],
            kv_mib, rss, bit_diffs_1t_2t);
    fclose(fp);
    return 0;
}
