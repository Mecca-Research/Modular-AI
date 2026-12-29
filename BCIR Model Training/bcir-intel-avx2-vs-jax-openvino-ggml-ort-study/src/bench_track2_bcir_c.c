/*===- bench_track2_bcir_c.c - Zero-Python BCIR C11 4K Cached Decode Harness ===
 * Pure C11 benchmark (ZERO Python interpreter overhead or RSS) loading trained
 * BCIR .amixckpt checkpoints and measuring:
 *   - Model init + F16C pack time (ms)
 *   - TTFT prefill (T=64 tokens via amix_forward, median of 7)
 *   - Full 4K cached B=1 autoregressive decode (0 -> 4096) with windowed tok/s
 *     at ctx = 64, 256, 1024, 2048, 4096
 *   - 4K KV/recurrent state RAM (MiB) & Peak Process RSS (MiB)
 *   - 1T vs 2T bit-exactness across all V=4096 logits at T=64
 *   - Optional 64-step autoregressive logits dump for cross-engine parity checks
 *===------------------------------------------------------------------------===*/
#define _POSIX_C_SOURCE 200809L

#include "bcir_avx2_mixer_engine.h"

#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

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

typedef struct amix_ckpt_hdr_raw {
    char magic[8];
    uint32_t version;
    uint32_t pad;
    uint64_t n_params;
    amix_spec spec;
} amix_ckpt_hdr_raw;

static int read_ckpt_spec(const char *path, amix_spec *out) {
    FILE *fp = fopen(path, "rb");
    if (!fp) return -1;
    amix_ckpt_hdr_raw h;
    if (fread(&h, sizeof(h), 1u, fp) != 1u || memcmp(h.magic, "AMIXCKP1", 8u) != 0) {
        fclose(fp);
        return -2;
    }
    fclose(fp);
    *out = h.spec;
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 6) {
        fprintf(stderr,
                "Usage: %s <ckpt.amixckpt> <f32|f16> <threads> <label> <out.json> [logits_out.bin] [vocab_feats.npy_raw]\n",
                argv[0]);
        return 1;
    }
    const char *ckpt_path = argv[1];
    int use_f16c = (strcmp(argv[2], "f16") == 0) ? 1 : 0;
    uint32_t n_threads = (uint32_t)atoi(argv[3]);
    const char *label = argv[4];
    const char *out_json = argv[5];
    const char *logits_bin = (argc > 6 && argv[6][0] != '\0' && strcmp(argv[6], "-") != 0) ? argv[6] : NULL;
    const char *feats_path = (argc > 7 && argv[7][0] != '\0' && strcmp(argv[7], "-") != 0) ? argv[7] : NULL;

    double t_init0 = now_ms();
    amix_spec sp;
    if (read_ckpt_spec(ckpt_path, &sp) != 0) {
        fprintf(stderr, "Failed to read spec from %s\n", ckpt_path);
        return 2;
    }
    sp.batch = 1u;
    sp.time = 64u;
    sp.threads = n_threads;

    amix_model *m = amix_create(&sp);
    if (!m) { fprintf(stderr, "amix_create failed\n"); return 3; }
    int lrc = amix_load_checkpoint(m, ckpt_path);
    if (lrc != 0) { fprintf(stderr, "amix_load_checkpoint rc=%d\n", lrc); return 4; }

    if (sp.feat_dim > 0u && feats_path != NULL) {
        FILE *ff = fopen(feats_path, "rb");
        if (!ff) { perror("fopen feats"); return 5; }
        /* Handle either raw float32 or .npy header */
        char hdr[16];
        size_t nr = fread(hdr, 1, 10, ff);
        if (nr == 10 && (unsigned char)hdr[0] == 0x93 && memcmp(hdr + 1, "NUMPY", 5) == 0) {
            uint16_t hlen = (uint16_t)((unsigned char)hdr[8] | ((unsigned char)hdr[9] << 8));
            fseek(ff, 10L + (long)hlen, SEEK_SET);
        } else {
            fseek(ff, 0L, SEEK_SET);
        }
        size_t vf_n = (size_t)sp.vocab * (size_t)sp.feat_dim;
        float *vf = (float *)malloc(vf_n * sizeof(float));
        if (fread(vf, sizeof(float), vf_n, ff) != vf_n) { perror("fread feats"); return 6; }
        fclose(ff);
        amix_set_vocab_feats(m, vf);
        free(vf);
    }

    amix_decode_state *ds = amix_decode_create(m, 4096u, use_f16c);
    if (!ds) { fprintf(stderr, "amix_decode_create failed\n"); return 7; }
    double init_ms = now_ms() - t_init0;

    uint32_t V = sp.vocab;
    uint32_t prompt[64];
    for (uint32_t i = 0; i < 64u; ++i) prompt[i] = (i * 37u + 13u) % V;
    float *logits = (float *)malloc((size_t)V * sizeof(float));
    float *prefill_logits = (float *)malloc(64u * (size_t)V * sizeof(float));

    /* 1. Warmup + 64-step autoregressive logits dump */
    amix_decode_reset(ds);
    float *parity_logits = logits_bin ? (float *)malloc(64u * (size_t)V * sizeof(float)) : NULL;
    for (uint32_t t = 0; t < 64u; ++t) {
        amix_decode_step(ds, prompt[t], logits);
        if (parity_logits) memcpy(parity_logits + (size_t)t * V, logits, (size_t)V * sizeof(float));
    }
    if (logits_bin) {
        FILE *lf = fopen(logits_bin, "wb");
        fwrite(parity_logits, sizeof(float), 64u * V, lf);
        fclose(lf);
        free(parity_logits);
    }

    /* 2. TTFT prefill benchmark (T_prompt = 64 via amix_forward, median of 7) */
    double ttft_v[7];
    for (int r = 0; r < 7; ++r) {
        double t0 = now_ms();
        amix_forward(m, prompt, 1u, 64u, prefill_logits);
        ttft_v[r] = now_ms() - t0;
    }
    qsort(ttft_v, 7, sizeof(double), cmp_double);
    double ttft_64_ms = ttft_v[3];

    /* 3. Full 4K cached autoregressive decode sweep (0 -> 4096) */
    amix_decode_reset(ds);
    const int checkpoints[5] = {64, 256, 1024, 2048, 4096};
    double win_ms[5] = {0}, win_toks[5] = {0};
    uint32_t cur_tok = prompt[0];
    double t_all0 = now_ms();
    for (int pos = 0; pos < 4096; ++pos) {
        double ts0 = now_ms();
        amix_decode_step(ds, cur_tok, logits);
        double dt = now_ms() - ts0;
        for (int ci = 0; ci < 5; ++ci) {
            int cp = checkpoints[ci];
            if (pos >= cp - 32 && pos < cp) {
                win_ms[ci] += dt;
                win_toks[ci] += 1.0;
            }
        }
        uint32_t best = 0u;
        float bv = logits[0];
        for (uint32_t v = 1u; v < V; ++v) if (logits[v] > bv) { bv = logits[v]; best = v; }
        cur_tok = best;
    }
    double total_4k_ms = now_ms() - t_all0;
    double mean_4k_tok_s = 4096.0 / (total_4k_ms * 1e-3);
    double kv_mib = (double)amix_decode_kv_state_bytes(ds) / (1024.0 * 1024.0);

    /* 4. 1T vs 2T bit determinism check on prompt=64 */
    amix_spec sp1 = sp, sp2 = sp;
    sp1.threads = 1u; sp2.threads = 2u;
    amix_model *m1 = amix_create(&sp1); amix_load_checkpoint(m1, ckpt_path);
    amix_model *m2 = amix_create(&sp2); amix_load_checkpoint(m2, ckpt_path);
    if (sp.feat_dim > 0u && feats_path != NULL) {
        /* reuse m->vocab_feats? just reload cleanly */
        FILE *ff = fopen(feats_path, "rb");
        char hdr[16];
        size_t nr = fread(hdr, 1, 10, ff);
        if (nr == 10 && (unsigned char)hdr[0] == 0x93 && memcmp(hdr + 1, "NUMPY", 5) == 0) {
            uint16_t hlen = (uint16_t)((unsigned char)hdr[8] | ((unsigned char)hdr[9] << 8));
            fseek(ff, 10L + (long)hlen, SEEK_SET);
        } else fseek(ff, 0L, SEEK_SET);
        size_t vf_n = (size_t)sp.vocab * (size_t)sp.feat_dim;
        float *vf = (float *)malloc(vf_n * sizeof(float));
        if (fread(vf, sizeof(float), vf_n, ff) == vf_n) {
            amix_set_vocab_feats(m1, vf);
            amix_set_vocab_feats(m2, vf);
        }
        fclose(ff);
        free(vf);
    }
    amix_decode_state *ds1 = amix_decode_create(m1, 256u, use_f16c);
    amix_decode_state *ds2 = amix_decode_create(m2, 256u, use_f16c);
    float *lg1 = (float *)malloc((size_t)V * sizeof(float));
    float *lg2 = (float *)malloc((size_t)V * sizeof(float));
    for (uint32_t t = 0; t < 64u; ++t) {
        amix_decode_step(ds1, prompt[t], lg1);
        amix_decode_step(ds2, prompt[t], lg2);
    }
    size_t bit_diffs_1t_2t = 0u;
    for (uint32_t v = 0; v < V; ++v) {
        uint32_t a, b;
        memcpy(&a, &lg1[v], 4);
        memcpy(&b, &lg2[v], 4);
        if (a != b) ++bit_diffs_1t_2t;
    }
    amix_decode_destroy(ds1); amix_decode_destroy(ds2);
    amix_destroy(m1); amix_destroy(m2);
    free(lg1); free(lg2);

    double rss = peak_rss_mib();
    fprintf(stderr,
            "[BCIR C11 %-24s %s %uT] init=%.1fms TTFT64=%.2fms | 4K_mean=%.1f tok/s (%.2fs) | "
            "at64=%.1f at256=%.1f at1024=%.1f at2048=%.1f at4096=%.1f tok/s | KV=%.2fMiB RSS=%.1fMiB | 1T==2T_diffs=%zu\n",
            label, use_f16c ? "F16C" : "FP32", n_threads, init_ms, ttft_64_ms, mean_4k_tok_s, total_4k_ms * 1e-3,
            win_toks[0] / (win_ms[0] * 1e-3), win_toks[1] / (win_ms[1] * 1e-3),
            win_toks[2] / (win_ms[2] * 1e-3), win_toks[3] / (win_ms[3] * 1e-3),
            win_toks[4] / (win_ms[4] * 1e-3), kv_mib, rss, bit_diffs_1t_2t);

    FILE *fp = fopen(out_json, "w");
    fprintf(fp,
            "{\n"
            "  \"engine\": \"bcir_c11_%s_%s\",\n"
            "  \"label\": \"%s\",\n"
            "  \"precision\": \"%s\",\n"
            "  \"threads\": %u,\n"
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
            label, use_f16c ? "F16C" : "FP32", label, use_f16c ? "F16C" : "FP32", n_threads,
            init_ms, ttft_64_ms, total_4k_ms * 1e-3, mean_4k_tok_s,
            win_toks[0] / (win_ms[0] * 1e-3), win_toks[1] / (win_ms[1] * 1e-3),
            win_toks[2] / (win_ms[2] * 1e-3), win_toks[3] / (win_ms[3] * 1e-3),
            win_toks[4] / (win_ms[4] * 1e-3),
            win_ms[0] / win_toks[0], win_ms[1] / win_toks[1],
            win_ms[2] / win_toks[2], win_ms[3] / win_toks[3],
            win_ms[4] / win_toks[4],
            kv_mib, rss, bit_diffs_1t_2t);
    fclose(fp);

    amix_decode_destroy(ds);
    amix_destroy(m);
    free(logits);
    free(prefill_logits);
    return 0;
}
