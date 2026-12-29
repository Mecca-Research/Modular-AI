/*===- bench_track2_ort_c.c - Zero-Python ONNX Runtime 1.32.0 C API 4K Decode ===
 * Pure C ONNX Runtime v1.32.0 C API (OrtApi) cached B=1 4K decode & T=64 TTFT
 * benchmark on the EXACT trained BCIR B0_GQA L1 checkpoint.
 * Ping-pongs OrtValue KV tensors directly in C (zero Python bindings/copies).
 *===------------------------------------------------------------------------===*/
#define _POSIX_C_SOURCE 200809L

#include "onnxruntime_c_api.h"

#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

static const OrtApi *g_ort = NULL;

static void ort_check(OrtStatus *st, const char *where) {
    if (st != NULL) {
        fprintf(stderr, "ORT ERROR at %s: %s\n", where, g_ort->GetErrorMessage(st));
        g_ort->ReleaseStatus(st);
        abort();
    }
}

static double now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1000.0 + (double)ts.tv_nsec * 1e-6;
}

static double peak_rss_mib(void) {
    struct rusage ru;
    getrusage(RUSAGE_SELF, &ru);
    return (double)ru.ru_maxrss / 1024.0;
}

static int cmp_double(const void *a, const void *b) {
    double da = *(const double *)a, db = *(const double *)b;
    return (da > db) - (da < db);
}

#define L_LAYERS 6
#define V_VOCAB  4096
#define HKV_HEAD 2
#define DH_DIM   64
#define HALF_DIM 32
#define MAX_CTX  4096

static void build_rope_tables(float *cos_tab, float *sin_tab) {
    for (int t = 0; t < MAX_CTX; ++t) {
        for (int k = 0; k < HALF_DIM; ++k) {
            double freq = pow(10000.0, -2.0 * (double)k / (double)DH_DIM);
            double ang = (double)t * freq;
            cos_tab[t * HALF_DIM + k] = (float)cos(ang);
            sin_tab[t * HALF_DIM + k] = (float)sin(ang);
        }
    }
}

static OrtSession *create_session(OrtEnv *env, const char *onnx_path, int n_threads, double *ms_out) {
    double t0 = now_ms();
    OrtSessionOptions *opts = NULL;
    ort_check(g_ort->CreateSessionOptions(&opts), "CreateSessionOptions");
    ort_check(g_ort->SetIntraOpNumThreads(opts, n_threads), "SetIntraOpNumThreads");
    ort_check(g_ort->SetInterOpNumThreads(opts, 1), "SetInterOpNumThreads");
    ort_check(g_ort->SetSessionGraphOptimizationLevel(opts, ORT_ENABLE_ALL), "GraphOpt");
    OrtSession *sess = NULL;
    ort_check(g_ort->CreateSession(env, onnx_path, opts, &sess), "CreateSession");
    g_ort->ReleaseSessionOptions(opts);
    if (ms_out) *ms_out = now_ms() - t0;
    return sess;
}

typedef struct OrtKvState {
    OrtValue *k[L_LAYERS];
    OrtValue *v[L_LAYERS];
} OrtKvState;

static void kv_release(OrtKvState *kv) {
    for (int l = 0; l < L_LAYERS; ++l) {
        if (kv->k[l]) { g_ort->ReleaseValue(kv->k[l]); kv->k[l] = NULL; }
        if (kv->v[l]) { g_ort->ReleaseValue(kv->v[l]); kv->v[l] = NULL; }
    }
}

static void kv_init_empty(OrtMemoryInfo *mem, OrtKvState *kv) {
    kv_release(kv);
    static float dummy = 0.0f;
    int64_t dims[4] = {1, HKV_HEAD, 0, DH_DIM};
    for (int l = 0; l < L_LAYERS; ++l) {
        ort_check(g_ort->CreateTensorWithDataAsOrtValue(
            mem, &dummy, 0, dims, 4, ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT, &kv->k[l]), "empty_k");
        ort_check(g_ort->CreateTensorWithDataAsOrtValue(
            mem, &dummy, 0, dims, 4, ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT, &kv->v[l]), "empty_v");
    }
}

static void ort_step(OrtSession *sess, OrtMemoryInfo *mem, OrtKvState *kv,
                     const int64_t *toks, int n_tok, int n_past,
                     const float *cos_tab, const float *sin_tab,
                     float *mask_buf, float *logits_out) {
    static const char *in_names[4 + 2 * L_LAYERS] = {
        "input_ids", "cos", "sin", "attn_mask",
        "past_k_0", "past_v_0", "past_k_1", "past_v_1", "past_k_2", "past_v_2",
        "past_k_3", "past_v_3", "past_k_4", "past_v_4", "past_k_5", "past_v_5"
    };
    static const char *out_names[1 + 2 * L_LAYERS] = {
        "logits",
        "present_k_0", "present_v_0", "present_k_1", "present_v_1", "present_k_2", "present_v_2",
        "present_k_3", "present_v_3", "present_k_4", "present_v_4", "present_k_5", "present_v_5"
    };

    int n_tot = n_past + n_tok;
    if (n_tok == 1) {
        memset(mask_buf, 0, (size_t)n_tot * sizeof(float));
    } else {
        for (int r = 0; r < n_tok; ++r) {
            for (int c = 0; c < n_tot; ++c) {
                mask_buf[(size_t)r * (size_t)n_tot + (size_t)c] = (c <= n_past + r) ? 0.0f : -1e9f;
            }
        }
    }

    int64_t id_dims[2]   = {1, n_tok};
    int64_t cs_dims[4]   = {1, 1, n_tok, HALF_DIM};
    int64_t mk_dims[4]   = {1, 1, n_tok, n_tot};
    OrtValue *t_ids = NULL, *t_cos = NULL, *t_sin = NULL, *t_mk = NULL;

    ort_check(g_ort->CreateTensorWithDataAsOrtValue(
        mem, (void *)toks, (size_t)n_tok * sizeof(int64_t), id_dims, 2,
        ONNX_TENSOR_ELEMENT_DATA_TYPE_INT64, &t_ids), "t_ids");
    ort_check(g_ort->CreateTensorWithDataAsOrtValue(
        mem, (void *)(cos_tab + (size_t)n_past * HALF_DIM), (size_t)n_tok * HALF_DIM * sizeof(float),
        cs_dims, 4, ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT, &t_cos), "t_cos");
    ort_check(g_ort->CreateTensorWithDataAsOrtValue(
        mem, (void *)(sin_tab + (size_t)n_past * HALF_DIM), (size_t)n_tok * HALF_DIM * sizeof(float),
        cs_dims, 4, ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT, &t_sin), "t_sin");
    ort_check(g_ort->CreateTensorWithDataAsOrtValue(
        mem, (void *)mask_buf, (size_t)n_tok * (size_t)n_tot * sizeof(float),
        mk_dims, 4, ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT, &t_mk), "t_mk");

    const OrtValue *in_vals[4 + 2 * L_LAYERS];
    in_vals[0] = t_ids; in_vals[1] = t_cos; in_vals[2] = t_sin; in_vals[3] = t_mk;
    for (int l = 0; l < L_LAYERS; ++l) {
        in_vals[4 + 2 * l]     = kv->k[l];
        in_vals[4 + 2 * l + 1] = kv->v[l];
    }

    OrtValue *out_vals[1 + 2 * L_LAYERS];
    memset(out_vals, 0, sizeof(out_vals));
    ort_check(g_ort->Run(sess, NULL, in_names, in_vals, 4 + 2 * L_LAYERS,
                         out_names, 1 + 2 * L_LAYERS, out_vals), "Run");

    g_ort->ReleaseValue(t_ids);
    g_ort->ReleaseValue(t_cos);
    g_ort->ReleaseValue(t_sin);
    g_ort->ReleaseValue(t_mk);

    if (logits_out) {
        float *lptr = NULL;
        ort_check(g_ort->GetTensorMutableData(out_vals[0], (void **)&lptr), "GetLogits");
        memcpy(logits_out, lptr + (size_t)(n_tok - 1) * V_VOCAB, V_VOCAB * sizeof(float));
    }
    g_ort->ReleaseValue(out_vals[0]);

    /* Swap present KV directly into kv state without copying! */
    kv_release(kv);
    for (int l = 0; l < L_LAYERS; ++l) {
        kv->k[l] = out_vals[1 + 2 * l];
        kv->v[l] = out_vals[1 + 2 * l + 1];
    }
}

int main(int argc, char **argv) {
    if (argc < 4) {
        fprintf(stderr, "Usage: %s <model.onnx> <threads> <out.json> [logits_out.bin]\n", argv[0]);
        return 1;
    }
    const char *onnx_path = argv[1];
    int n_threads = atoi(argv[2]);
    const char *out_json = argv[3];
    const char *logits_bin = (argc > 4) ? argv[4] : NULL;

    g_ort = OrtGetApiBase()->GetApi(ORT_API_VERSION);
    const char *ver_str = OrtGetApiBase()->GetVersionString();

    OrtEnv *env = NULL;
    ort_check(g_ort->CreateEnv(ORT_LOGGING_LEVEL_WARNING, "bcir_ort_track2", &env), "CreateEnv");
    OrtMemoryInfo *mem = NULL;
    ort_check(g_ort->CreateCpuMemoryInfo(OrtArenaAllocator, OrtMemTypeDefault, &mem), "CreateMemInfo");

    double init_ms = 0.0;
    OrtSession *sess = create_session(env, onnx_path, n_threads, &init_ms);

    float *cos_tab = (float *)malloc((size_t)MAX_CTX * HALF_DIM * sizeof(float));
    float *sin_tab = (float *)malloc((size_t)MAX_CTX * HALF_DIM * sizeof(float));
    float *mask_buf = (float *)malloc((size_t)64 * MAX_CTX * sizeof(float));
    float *logits = (float *)malloc(V_VOCAB * sizeof(float));
    build_rope_tables(cos_tab, sin_tab);

    int64_t prompt[64];
    for (int i = 0; i < 64; ++i) prompt[i] = (i * 37 + 13) % V_VOCAB;

    OrtKvState kv;
    memset(&kv, 0, sizeof(kv));

    /* 1. Warmup + 64-step parity logits dump */
    kv_init_empty(mem, &kv);
    float *parity_logits = logits_bin ? (float *)malloc(64u * V_VOCAB * sizeof(float)) : NULL;
    for (int t = 0; t < 64; ++t) {
        int64_t tk = prompt[t];
        ort_step(sess, mem, &kv, &tk, 1, t, cos_tab, sin_tab, mask_buf, logits);
        if (parity_logits) memcpy(parity_logits + (size_t)t * V_VOCAB, logits, V_VOCAB * sizeof(float));
    }
    if (logits_bin) {
        FILE *lf = fopen(logits_bin, "wb");
        fwrite(parity_logits, sizeof(float), 64u * V_VOCAB, lf);
        fclose(lf);
        free(parity_logits);
    }

    /* 2. TTFT prefill (T=64, median of 7) */
    double ttft_v[7];
    for (int r = 0; r < 7; ++r) {
        kv_init_empty(mem, &kv);
        double t0 = now_ms();
        ort_step(sess, mem, &kv, prompt, 64, 0, cos_tab, sin_tab, mask_buf, logits);
        ttft_v[r] = now_ms() - t0;
    }
    qsort(ttft_v, 7, sizeof(double), cmp_double);
    double ttft_64_ms = ttft_v[3];

    /* 3. Full 4K cached decode sweep (0 -> 4096) */
    kv_init_empty(mem, &kv);
    const int checkpoints[5] = {64, 256, 1024, 2048, 4096};
    double win_ms[5] = {0}, win_toks[5] = {0};
    int64_t cur_tok = prompt[0];
    double t_all0 = now_ms();
    for (int pos = 0; pos < 4096; ++pos) {
        double ts0 = now_ms();
        ort_step(sess, mem, &kv, &cur_tok, 1, pos, cos_tab, sin_tab, mask_buf, logits);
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
        for (int v = 1; v < V_VOCAB; ++v) if (logits[v] > bv) { bv = logits[v]; best = v; }
        cur_tok = best;
    }
    double total_4k_ms = now_ms() - t_all0;
    double mean_4k_tok_s = 4096.0 / (total_4k_ms * 1e-3);
    /* Capture single-model serving Peak RSS before validation session allocations */
    double rss = peak_rss_mib();
    kv_release(&kv);

    /* 4. 1T vs 2T bit determinism check on prompt=64 */
    double dummy_ms = 0.0;
    OrtSession *s1 = create_session(env, onnx_path, 1, &dummy_ms);
    OrtSession *s2 = create_session(env, onnx_path, 2, &dummy_ms);
    float *lg1 = (float *)malloc(V_VOCAB * sizeof(float));
    float *lg2 = (float *)malloc(V_VOCAB * sizeof(float));
    kv_init_empty(mem, &kv);
    ort_step(s1, mem, &kv, prompt, 64, 0, cos_tab, sin_tab, mask_buf, lg1);
    kv_init_empty(mem, &kv);
    ort_step(s2, mem, &kv, prompt, 64, 0, cos_tab, sin_tab, mask_buf, lg2);
    kv_release(&kv);
    size_t bit_diffs_1t_2t = 0;
    for (int v = 0; v < V_VOCAB; ++v) {
        uint32_t a, b;
        memcpy(&a, &lg1[v], 4);
        memcpy(&b, &lg2[v], 4);
        if (a != b) ++bit_diffs_1t_2t;
    }
    free(lg1); free(lg2);
    g_ort->ReleaseSession(s1);
    g_ort->ReleaseSession(s2);

    double kv_mib = (double)((size_t)L_LAYERS * 2u * HKV_HEAD * MAX_CTX * DH_DIM * sizeof(float)) / (1024.0 * 1024.0);
    fprintf(stderr,
            "[ORT C API v%s CPU_EP %dT] init=%.1fms TTFT64=%.2fms | 4K_mean=%.1f tok/s (%.2fs) | "
            "at64=%.1f at256=%.1f at1024=%.1f at2048=%.1f at4096=%.1f tok/s | KV=%.2fMiB RSS=%.1fMiB | 1T==2T_diffs=%zu\n",
            ver_str, n_threads, init_ms, ttft_64_ms, mean_4k_tok_s, total_4k_ms * 1e-3,
            win_toks[0] / (win_ms[0] * 1e-3), win_toks[1] / (win_ms[1] * 1e-3),
            win_toks[2] / (win_ms[2] * 1e-3), win_toks[3] / (win_ms[3] * 1e-3),
            win_toks[4] / (win_ms[4] * 1e-3), kv_mib, rss, bit_diffs_1t_2t);

    FILE *fp = fopen(out_json, "w");
    fprintf(fp,
            "{\n"
            "  \"engine\": \"onnxruntime_c_api_cpu_ep\",\n"
            "  \"version\": \"%s\",\n"
            "  \"precision\": \"FP32 (CPUExecutionProvider MLAS AVX2/FMA)\",\n"
            "  \"threads\": %d,\n"
            "  \"init_ms\": %.3f,\n"
            "  \"ttft_64_ms\": %.3f,\n"
            "  \"total_4k_s\": %.4f,\n"
            "  \"mean_4k_tok_s\": %.2f,\n"
            "  \"tok_s_at_ctx\": {\"64\": %.2f, \"256\": %.2f, \"1024\": %.2f, \"2048\": %.2f, \"4096\": %.2f},\n"
            "  \"ms_per_tok_at_ctx\": {\"64\": %.4f, \"256\": %.4f, \"1024\": %.4f, \"2048\": %.4f, \"4096\": %.4f},\n"
            "  \"kv_state_4k_mib\": %.3f,\n"
            "  \"peak_rss_mib\": %.2f,\n"
            "  \"bit_diffs_1t_2t_prompt64\": %zu\n"
            "}\n",
            ver_str, n_threads,
            init_ms, ttft_64_ms, total_4k_ms * 1e-3, mean_4k_tok_s,
            win_toks[0] / (win_ms[0] * 1e-3), win_toks[1] / (win_ms[1] * 1e-3),
            win_toks[2] / (win_ms[2] * 1e-3), win_toks[3] / (win_ms[3] * 1e-3),
            win_toks[4] / (win_ms[4] * 1e-3),
            win_ms[0] / win_toks[0], win_ms[1] / win_toks[1],
            win_ms[2] / win_toks[2], win_ms[3] / win_toks[3],
            win_ms[4] / win_toks[4],
            kv_mib, rss, bit_diffs_1t_2t);
    fclose(fp);

    g_ort->ReleaseSession(sess);
    g_ort->ReleaseMemoryInfo(mem);
    g_ort->ReleaseEnv(env);
    free(cos_tab); free(sin_tab); free(mask_buf); free(logits);
    return 0;
}
