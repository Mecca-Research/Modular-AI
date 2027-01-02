/*===- bench_track2_bcir_c.c - Zero-Python BCIR v3 L3-Resident 4K Decode Harness ===
 * Pure C11 benchmark (ZERO Python interpreter overhead or RSS) using the standalone
 * stream-packing 2 MiB THP serving loader amix_serve_open_ckpt() to measure TRUE
 * single-model L3-resident serving RSS across all Haswell-EP v3 decode modes:
 *   - f32      : FP32 weights + FP32 Head-Major KV (KERN_18 v3)
 *   - f16_kv32 : F16C weights + FP32 Head-Major KV (crosses 45 MiB L3 cliff w/ FP32 KV!)
 *   - f16      : F16C weights + F16C Head-Major KV (~26-33 MiB RSS, 100% L3-resident)
 *   - q8_kv32  : KERN_19 Q8_0 weights + FP32 Head-Major KV
 *   - q8_kv16  : KERN_19 Q8_0 weights + F16C Head-Major KV (~19-24 MiB RSS!)
 *
 * Also measures:
 *   - True standalone serving Peak RSS (ru_maxrss) & AnonHugePages BEFORE validation
 *   - Sequential 64-token prompt ingest TTFT (ttft_64_ms, median of 5)
 *   - Full 4K cached B=1 autoregressive decode (0 -> 4096) with windowed tok/s
 *   - Optional real held-out text next-token CE, Perplexity, and top-1 argmax dump
 *   - Optional 64-step autoregressive logits dump for cross-engine parity
 *   - 1T vs 2T bit-exactness across all V logits at T=64 (measured AFTER Peak RSS!)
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

static double read_anon_hugepages_mib(void) {
    FILE *fp = fopen("/proc/self/smaps_rollup", "r");
    if (!fp) return -1.0;
    char line[256];
    double kb = 0.0;
    while (fgets(line, sizeof(line), fp)) {
        if (strncmp(line, "AnonHugePages:", 14) == 0) {
            (void)sscanf(line + 14, "%lf", &kb);
            break;
        }
    }
    fclose(fp);
    return kb / 1024.0;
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

static int parse_mode(const char *s, int *w_mode, int *kv_mode, const char **prec_str) {
    if (strcmp(s, "f32") == 0) {
        *w_mode = AMIX_DEC_W_FP32; *kv_mode = AMIX_DEC_KV_FP32; *prec_str = "FP32"; return 0;
    }
    if (strcmp(s, "f16_kv32") == 0) {
        *w_mode = AMIX_DEC_W_F16C; *kv_mode = AMIX_DEC_KV_FP32; *prec_str = "F16C_W+FP32_KV"; return 0;
    }
    if (strcmp(s, "f16") == 0) {
        *w_mode = AMIX_DEC_W_F16C; *kv_mode = AMIX_DEC_KV_F16C; *prec_str = "F16C"; return 0;
    }
    if (strcmp(s, "q8_kv32") == 0) {
        *w_mode = AMIX_DEC_W_Q8_0; *kv_mode = AMIX_DEC_KV_FP32; *prec_str = "Q8_0_W+FP32_KV"; return 0;
    }
    if (strcmp(s, "q8_kv16") == 0) {
        *w_mode = AMIX_DEC_W_Q8_0; *kv_mode = AMIX_DEC_KV_F16C; *prec_str = "Q8_0_W+F16C_KV"; return 0;
    }
    if (strcmp(s, "q8_kv8") == 0) {
        *w_mode = AMIX_DEC_W_Q8_0; *kv_mode = AMIX_DEC_KV_Q8_0; *prec_str = "Q8_0_W+Q8_0_KV"; return 0;
    }
    return -1;
}

int main(int argc, char **argv) {
    if (argc < 6) {
        fprintf(stderr,
                "Usage: %s <ckpt.amixckpt> <f32|f16_kv32|f16|q8_kv32|q8_kv16|q8_kv8> <threads> <label> <out.json> "
                "[logits_out.bin|-] [vocab_feats.npy|-] [real_eval_u16.bin|-]\n",
                argv[0]);
        return 1;
    }
    const char *ckpt_path = argv[1];
    int w_mode = 0, kv_mode = 0;
    const char *prec_str = NULL;
    if (parse_mode(argv[2], &w_mode, &kv_mode, &prec_str) != 0) {
        fprintf(stderr, "Unknown mode: %s\n", argv[2]);
        return 1;
    }
    uint32_t n_threads = (uint32_t)atoi(argv[3]);
    const char *label = argv[4];
    const char *out_json = argv[5];
    const char *logits_bin = (argc > 6 && argv[6][0] != '\0' && strcmp(argv[6], "-") != 0) ? argv[6] : NULL;
    const char *feats_path = (argc > 7 && argv[7][0] != '\0' && strcmp(argv[7], "-") != 0) ? argv[7] : NULL;
    const char *eval_bin   = (argc > 8 && argv[8][0] != '\0' && strcmp(argv[8], "-") != 0) ? argv[8] : NULL;

    double t_init0 = now_ms();
    amix_spec sp_hdr;
    if (read_ckpt_spec(ckpt_path, &sp_hdr) != 0) {
        fprintf(stderr, "Failed to read spec from %s\n", ckpt_path);
        return 2;
    }

    float *vf_buf = NULL;
    if (sp_hdr.feat_dim > 0u) {
        if (feats_path == NULL) {
            fprintf(stderr, "Error: checkpoint %s has feat_dim=%u but no vocab_feats path provided\n",
                    ckpt_path, sp_hdr.feat_dim);
            return 5;
        }
        FILE *ff = fopen(feats_path, "rb");
        if (!ff) { perror("fopen feats"); return 5; }
        char hdr[16];
        size_t nr = fread(hdr, 1, 10, ff);
        if (nr == 10 && (unsigned char)hdr[0] == 0x93 && memcmp(hdr + 1, "NUMPY", 5) == 0) {
            uint16_t hlen = (uint16_t)((unsigned char)hdr[8] | ((unsigned char)hdr[9] << 8));
            fseek(ff, 10L + (long)hlen, SEEK_SET);
        } else {
            fseek(ff, 0L, SEEK_SET);
        }
        size_t vf_n = (size_t)sp_hdr.vocab * (size_t)sp_hdr.feat_dim;
        vf_buf = (float *)malloc(vf_n * sizeof(float));
        if (!vf_buf || fread(vf_buf, sizeof(float), vf_n, ff) != vf_n) { perror("fread feats"); return 6; }
        fclose(ff);
    }

    amix_spec sp;
    amix_decode_state *ds = amix_serve_open_ckpt(ckpt_path, 4096u, w_mode, kv_mode, n_threads, vf_buf, &sp);
    if (!ds) { fprintf(stderr, "amix_serve_open_ckpt failed\n"); return 7; }
    double init_ms = now_ms() - t_init0;

    uint32_t V = sp.vocab;
    uint32_t prompt[64];
    for (uint32_t i = 0; i < 64u; ++i) prompt[i] = (i * 37u + 13u) % V;
    float *logits = (float *)malloc((size_t)V * sizeof(float));

    /* 1. Warmup + 64-step autoregressive logits dump */
    amix_decode_reset(ds);
    float *parity_logits = logits_bin ? (float *)malloc(64u * (size_t)V * sizeof(float)) : NULL;
    for (uint32_t t = 0; t < 64u; ++t) {
        amix_decode_step(ds, prompt[t], logits);
        if (parity_logits) memcpy(parity_logits + (size_t)t * V, logits, (size_t)V * sizeof(float));
    }
    if (logits_bin) {
        FILE *lf = fopen(logits_bin, "wb");
        if (lf) {
            fwrite(parity_logits, sizeof(float), 64u * V, lf);
            fclose(lf);
        }
        free(parity_logits);
    }

    /* 2. TTFT (T_prompt = 64 sequential cached ingest, median of 5, zero extra RAM) */
    double ttft_v[5];
    for (int r = 0; r < 5; ++r) {
        amix_decode_reset(ds);
        double t0 = now_ms();
        for (uint32_t t = 0; t < 64u; ++t) amix_decode_step(ds, prompt[t], logits);
        ttft_v[r] = now_ms() - t0;
    }
    qsort(ttft_v, 5, sizeof(double), cmp_double);
    double ttft_64_ms = ttft_v[2];

    /* 3. Optional real held-out text next-token CE & Perplexity (4 x 256-tok windows = 1024 real tokens) */
    int has_real_eval = 0;
    double real_ce = 0.0, real_ppl = 0.0, real_acc = 0.0;
    size_t real_toks = 0u;
    if (eval_bin != NULL) {
        FILE *ef = fopen(eval_bin, "rb");
        if (ef) {
            uint16_t buf_u16[1028];
            size_t got = fread(buf_u16, sizeof(uint16_t), 1028u, ef);
            fclose(ef);
            if (got >= 1025u) {
                double ce_sum = 0.0;
                size_t correct = 0u;
                for (int w = 0; w < 4; ++w) {
                    amix_decode_reset(ds);
                    size_t base = (size_t)w * 256u;
                    for (size_t t = 0; t < 256u; ++t) {
                        uint32_t tok = (uint32_t)buf_u16[base + t] % V;
                        uint32_t tgt = (uint32_t)buf_u16[base + t + 1u] % V;
                        amix_decode_step(ds, tok, logits);
                        float mx = logits[0];
                        uint32_t best = 0u;
                        for (uint32_t v = 1u; v < V; ++v) {
                            if (logits[v] > mx) { mx = logits[v]; best = v; }
                        }
                        if (best == tgt) ++correct;
                        double sum = 0.0;
                        for (uint32_t v = 0u; v < V; ++v) sum += exp((double)logits[v] - (double)mx);
                        ce_sum += ((double)mx - (double)logits[tgt]) + log(sum);
                        ++real_toks;
                    }
                }
                real_ce = ce_sum / (double)real_toks;
                real_ppl = exp(real_ce);
                real_acc = (double)correct / (double)real_toks;
                has_real_eval = 1;
            }
        }
    }

    /* 4. Full 4K cached autoregressive decode sweep (0 -> 4096) */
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
    double arena_mib = (double)amix_decode_arena_bytes(ds) / (1024.0 * 1024.0);
    int thp_on = amix_decode_thp_enabled(ds);

    /* Capture TRUE single-model serving Peak RSS & AnonHugePages BEFORE validation! */
    double rss = peak_rss_mib();
    double huge_mib = read_anon_hugepages_mib();
    amix_decode_destroy(ds);
    ds = NULL;

    /* 5. 1T vs 2T bit determinism check on prompt=64 */
    amix_decode_state *ds1 = amix_serve_open_ckpt(ckpt_path, 256u, w_mode, kv_mode, 1u, vf_buf, NULL);
    amix_decode_state *ds2 = amix_serve_open_ckpt(ckpt_path, 256u, w_mode, kv_mode, 2u, vf_buf, NULL);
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
    amix_decode_destroy(ds1);
    amix_decode_destroy(ds2);
    free(lg1);
    free(lg2);
    free(vf_buf);
    free(logits);

    fprintf(stderr,
            "[BCIR v4 %-20s %-14s %uT] init=%.1fms TTFT64=%.2fms | 4K_mean=%.1f tok/s (at4096=%.1f) | "
            "Arena=%.1fMiB KV=%.1fMiB RSS=%.1fMiB THP=%d(%.0fMiB) | 1T==2T=%zu",
            label, prec_str, n_threads, init_ms, ttft_64_ms, mean_4k_tok_s,
            win_toks[4] / (win_ms[4] * 1e-3), arena_mib, kv_mib, rss, thp_on, huge_mib, bit_diffs_1t_2t);
    if (has_real_eval)
        fprintf(stderr, " | dev_CE=%.4f PPL=%.2f acc=%.1f%%", real_ce, real_ppl, real_acc * 100.0);
    fprintf(stderr, "\n");

    FILE *fp = fopen(out_json, "w");
    fprintf(fp,
            "{\n"
            "  \"engine\": \"bcir_c11_v4_%s_%s\",\n"
            "  \"label\": \"%s\",\n"
            "  \"mode\": \"%s\",\n"
            "  \"precision\": \"%s\",\n"
            "  \"threads\": %u,\n"
            "  \"init_ms\": %.3f,\n"
            "  \"ttft_64_ms\": %.3f,\n"
            "  \"total_4k_s\": %.4f,\n"
            "  \"mean_4k_tok_s\": %.2f,\n"
            "  \"tok_s_at_ctx\": {\"64\": %.2f, \"256\": %.2f, \"1024\": %.2f, \"2048\": %.2f, \"4096\": %.2f},\n"
            "  \"ms_per_tok_at_ctx\": {\"64\": %.4f, \"256\": %.4f, \"1024\": %.4f, \"2048\": %.4f, \"4096\": %.4f},\n"
            "  \"kv_state_4k_mib\": %.3f,\n"
            "  \"serve_arena_mib\": %.3f,\n"
            "  \"peak_rss_mib\": %.2f,\n"
            "  \"thp_enabled\": %d,\n"
            "  \"anon_hugepages_mib\": %.2f,\n"
            "  \"l3_resident_45mib\": %s,\n"
            "  \"bit_diffs_1t_2t_prompt64\": %zu",
            label, argv[2], label, argv[2], prec_str, n_threads,
            init_ms, ttft_64_ms, total_4k_ms * 1e-3, mean_4k_tok_s,
            win_toks[0] / (win_ms[0] * 1e-3), win_toks[1] / (win_ms[1] * 1e-3),
            win_toks[2] / (win_ms[2] * 1e-3), win_toks[3] / (win_ms[3] * 1e-3),
            win_toks[4] / (win_ms[4] * 1e-3),
            win_ms[0] / win_toks[0], win_ms[1] / win_toks[1],
            win_ms[2] / win_toks[2], win_ms[3] / win_toks[3],
            win_ms[4] / win_toks[4],
            kv_mib, arena_mib, rss, thp_on, huge_mib,
            (rss < 45.0) ? "true" : "false", bit_diffs_1t_2t);
    if (has_real_eval) {
        fprintf(fp,
                ",\n  \"real_dev_eval\": {\"n_tokens\": %zu, \"ce\": %.5f, \"ppl\": %.4f, \"top1_acc\": %.5f}\n",
                real_toks, real_ce, real_ppl, real_acc);
    } else {
        fprintf(fp, "\n");
    }
    fprintf(fp, "}\n");
    fclose(fp);
    return 0;
}
