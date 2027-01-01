/*===- bcir_uc_slm_engine.c - Unified BCIR-Opt vs BCIR-UC-SLM Engine ------===
 * Single SHA-256-pinned C11 executable linked directly against:
 *   - BCIR Haswell-EP AVX2+FMA+F16C assembly (bcir_asm_avx2.c, bcir_tensor.c)
 *   - BCIR native compiled UC-8b Unicode 17 (bcir_unicode.c, bcir_uc_*.c)
 *
 * Modes:
 *   --gradcheck      : Central FD gradient check + 1T==2T 0-ULP determinism +
 *                      B=1 stateful decode parity + byte-exact state check
 *                      across ALL 6 arms (OPT-H1, OPT-B1, SLM-V2-NoFeat,
 *                      SLM-UC-Shuf, SLM-UC, HYBRID-H1-UC).
 *   --mode r0        : Unseen Associative Recall + Zero-Shot Unicode Transfer
 *                      (UTS #10 diacritic, UTS #39 homoglyph, UCD property).
 *   --mode lm        : Equal-raw-byte real-corpus training (R1 ~4.8M / R2 ~11.5M)
 *                      with isolated pre-eval train_rss_mib, SHA-256 checkpoint
 *                      save/reload, 5 held-out raw-byte BPB splits, 2x/4x extrap.
 *   --mode eval-ckpt : Reload verified checkpoint for uncontended B=1 decode
 *                      (FP32 C / FP32 ASM / FP16 F16C ASM) & 5-split BPB.
 *   --mode verify-slm6: SLM-6 UC-8b deterministic decode verifier benchmark
 *                      (IDNA UTS #46, Identifier/Homoglyph UTS #39, NFC/UCD).
 *===------------------------------------------------------------------------===*/
#define _POSIX_C_SOURCE 200809L
#include "bcir_uc_slm.h"
#include "bcir_bpe.h"
#include "bcir_sha256.h"
#include "bcir_uc_bpe.h"
#include "bcir_unicode.h"

#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>
#if defined(__F16C__) && defined(__AVX2__)
#include <immintrin.h>
#endif

static double now_s(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static double peak_rss_mib(void) {
    /* On Linux, ru_maxrss inherits the launching parent's high-water mark across execve().
     * /proc/self/status VmHWM is reset by the kernel on exec and reports true post-exec peak RSS. */
    FILE *sf = fopen("/proc/self/status", "r");
    if (sf) {
        char line[256];
        double hwm_mib = -1.0;
        while (fgets(line, sizeof(line), sf)) {
            if (strncmp(line, "VmHWM:", 6u) == 0) {
                unsigned long kb = 0;
                if (sscanf(line + 6, "%lu", &kb) == 1) {
                    hwm_mib = (double)kb / 1024.0;
                }
                break;
            }
        }
        fclose(sf);
        if (hwm_mib >= 0.0) return hwm_mib;
    }
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) == 0) return (double)ru.ru_maxrss / 1024.0;
    return 0.0;
}

static uint64_t rng_next(uint64_t *st) {
    uint64_t z = (*st += 0x9e3779b97f4a7c15ULL);
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
    return z ^ (z >> 31);
}

static float rng_uniform(uint64_t *st) {
    return (float)((rng_next(st) >> 11) * (1.0 / 9007199254740992.0));
}

static float rng_normal(uint64_t *st) {
    float u1 = rng_uniform(st), u2 = rng_uniform(st);
    if (u1 < 1e-7f) u1 = 1e-7f;
    return sqrtf(-2.0f * logf(u1)) * cosf(6.28318530718f * u2);
}

static inline float sigm_f(float x) {
    if (x >= 0.0f) { float e = expf(-x); return 1.0f / (1.0f + e); }
    float e = expf(x); return e / (1.0f + e);
}

static inline float fp16_to_f32_scalar(uint16_t h) {
    uint32_t s = (uint32_t)(h >> 15) << 31;
    uint32_t e = (uint32_t)((h >> 10) & 0x1fu);
    uint32_t m = (uint32_t)(h & 0x3ffu);
    uint32_t bits;
    if (e == 0u) {
        if (m == 0u) bits = s;
        else { float f = ldexpf((float)m, -24); return (h & 0x8000u) ? -f : f; }
    } else if (e == 31u) bits = s | 0x7f800000u | (m << 13);
    else bits = s | ((e + 112u) << 23) | (m << 13);
    float out; memcpy(&out, &bits, 4u); return out;
}

static void unpack_fp16_buf(size_t n, const uint16_t *src, float *dst) {
    size_t i = 0;
#if defined(__F16C__) && defined(__AVX2__)
    for (; i + 8u <= n; i += 8u) {
        __m128i hv = _mm_loadu_si128((const __m128i *)(src + i));
        _mm256_storeu_ps(dst + i, _mm256_cvtph_ps(hv));
    }
#endif
    for (; i < n; ++i) dst[i] = fp16_to_f32_scalar(src[i]);
}

/* ============================================================================
 * Optional Live UC-8b View for Causal Stream Fallback-Byte Resolution & SLM-6
 * ============================================================================ */
static bcir_uc_view g_uc_view;
static uint8_t *g_uc_img_buf = NULL;
static int g_has_uc_view = 0;

static int parse_hex32_s(const char *s, uint8_t out[32]) {
    if (!s || strlen(s) != 64u) return 0;
    for (int i = 0; i < 32; ++i) {
        unsigned v = 0;
        for (int j = 0; j < 2; ++j) {
            char c = s[2 * i + j];
            v <<= 4;
            if (c >= '0' && c <= '9') v |= (unsigned)(c - '0');
            else if (c >= 'a' && c <= 'f') v |= (unsigned)(c - 'a' + 10);
            else if (c >= 'A' && c <= 'F') v |= (unsigned)(c - 'A' + 10);
            else return 0;
        }
        out[i] = (uint8_t)v;
    }
    return 1;
}

static int load_global_uc_view(const char *img_path, const char *sha_hex) {
    if (!img_path || !img_path[0]) return 0;
    uint8_t dig[32];
    if (!parse_hex32_s(sha_hex, dig)) return 0;
    FILE *f = fopen(img_path, "rb");
    if (!f) return 0;
    fseek(f, 0, SEEK_END); long sz = ftell(f); fseek(f, 0, SEEK_SET);
    if (sz <= 0 || (sz % 4L) != 0L) { fclose(f); return 0; }
    g_uc_img_buf = (uint8_t *)malloc((size_t)sz);
    if (!g_uc_img_buf || fread(g_uc_img_buf, 1, (size_t)sz, f) != (size_t)sz) {
        fclose(f); free(g_uc_img_buf); g_uc_img_buf = NULL; return 0;
    }
    fclose(f);
    if (bcir_uc_open(&g_uc_view, (const uint32_t *)g_uc_img_buf, (size_t)sz / 4u, dig) != BCIR_UC_OK) {
        free(g_uc_img_buf); g_uc_img_buf = NULL; return 0;
    }
    g_has_uc_view = 1;
    return 1;
}

static uint32_t fnv1a_u32_local(const uint32_t *p, size_t n) {
    uint32_t h = 2166136261u;
    for (size_t i = 0; i < n; ++i) {
        uint32_t x = p[i];
        h ^= (x & 0xFFu); h *= 16777619u;
        h ^= ((x >> 8) & 0xFFu); h *= 16777619u;
        h ^= ((x >> 16) & 0xFFu); h *= 16777619u;
        h ^= ((x >> 24) & 0xFFu); h *= 16777619u;
    }
    return h;
}

/* Compute exact causal UC-8b feature for a live completed UTF-8 scalar from fallback bytes */
static void compute_live_scalar_feat(uint32_t cp, const uint8_t *utf8, size_t nbytes,
                                     bcir_uc_tok_feat *f) {
    memset(f, 0, sizeof(*f));
    const uint32_t *r = bcir_uc_lookup(&g_uc_view, cp);
    uint32_t fl = r[1];
    uint64_t pm = ((uint64_t)r[20] << 32) | (uint64_t)r[19];
    /* General category approximation from UC-8b flags */
    if ((fl >> 22) & 1u) f->gc = 0u;
    else if ((fl >> 24) & 1u) f->gc = 1u;
    else if ((pm >> 30) & 1u) f->gc = 2u;
    else if ((pm >> 52) & 1u) f->gc = 6u;
    else if ((pm >> 1) & 1u)  f->gc = 4u;
    else if ((fl & 255u) > 0u) f->gc = 9u;
    else if ((pm >> 32) & 1u) f->gc = 25u;
    else if ((pm >> 11) & 1u) f->gc = 14u;
    else if ((pm >> 54) & 1u) f->gc = 29u;
    else if ((pm >> 50) & 1u || (pm >> 45) & 1u) f->gc = 18u;
    else if (r[9] > 0u) f->gc = 10u;
    else f->gc = 26u;

    uint32_t sidx = r[18];
    f->script = (sidx == 73u) ? 0u : (sidx == 173u) ? 1u : (sidx == 172u) ? 2u :
                (sidx == 45u) ? 3u : (sidx == 28u) ? 4u : (sidx == 3u) ? 5u :
                (sidx == 53u) ? 6u : (sidx == 29u) ? 7u : (sidx == 50u) ? 8u :
                (sidx == 54u || sidx == 62u) ? 9u : (sidx == 49u) ? 10u : 11u;
    f->wb_first = (uint8_t)((fl >> 13) & 31u); if (f->wb_first >= 19u) f->wb_first = 19u;
    f->wb_last  = f->wb_first;
    f->gb_first = (uint8_t)((fl >> 8) & 31u);  if (f->gb_first >= 14u) f->gb_first = 14u;
    f->idna_worst = (uint8_t)(r[8] & 7u);      if (f->idna_worst >= 5u) f->idna_worst = 5u;
    f->n_scalars_bkt = 0u;
    uint16_t pb = 0u;
    if ((fl >> 21) & 1u) pb |= (1u << 0);
    if ((fl >> 22) & 1u) pb |= (1u << 1);
    if ((pm >> 1) & 1u)  pb |= (1u << 2);
    if ((pm >> 30) & 1u) pb |= (1u << 3);
    if ((pm >> 52) & 1u) pb |= (1u << 4);
    if ((pm >> 32) & 1u) pb |= (1u << 5);
    if ((pm >> 11) & 1u) pb |= (1u << 6);
    if ((pm >> 45) & 1u) pb |= (1u << 7);
    if ((pm >> 50) & 1u) pb |= (1u << 8);
    if ((pm >> 43) & 1u) pb |= (1u << 9);
    if ((pm >> 56) & 1u) pb |= (1u << 10);
    if ((pm >> 55) & 1u) pb |= (1u << 11);
    f->prop_bits = pb;
    f->flags = UC_F_NON_ASCII;
    if ((pb & (1u << 2)) || f->wb_first == 8u || f->wb_first == 10u) f->flags |= UC_F_ALNUM_WORD;
    if (r[24] != 0u) f->flags |= UC_F_CONF_MAPPED;
    if (r[2] != 0u)  f->flags |= UC_F_DIACRITIC;
    f->lead_cp = cp;
    f->lead_conf_rep = (r[24] != 0u) ? (r[24] - 1u) : cp;

    /* Exact UCA Level-1 & UTS #39 skeleton -> Level-1 via UC-8b C API */
    uint32_t work[4u * 64u], out_w[64u], sk_sc[64u];
    uint8_t sk_u8[256u];
    size_t klen = 0; unsigned diag = 0;
    if (bcir_uc_apply(&g_uc_view, BCIR_UC_KEY, 0u, utf8, nbytes, work, out_w, 64u, &klen, &diag) == BCIR_UC_OK) {
        size_t l1 = 0; while (l1 < klen && out_w[l1] != 0u) l1++;
        f->uca_l1_code = fnv1a_u32_local(out_w, l1) & 0x00FFFFFFu;
        f->uca_bucket = (uint16_t)((l1 > 0u) ? ((out_w[0] >> 4) & 63u) : 0u);
    }
    size_t sk_n = 0, sk_b = 0;
    if (bcir_uc_apply(&g_uc_view, BCIR_UC_INTERNAL, 0u, utf8, nbytes, work, sk_sc, 64u, &sk_n, &diag) == BCIR_UC_OK &&
        bcir_uc_bytes(sk_sc, sk_n, sk_u8, sizeof(sk_u8), &sk_b) == BCIR_UC_OK && sk_b > 0u &&
        bcir_uc_apply(&g_uc_view, BCIR_UC_KEY, 0u, sk_u8, sk_b, work, out_w, 64u, &klen, &diag) == BCIR_UC_OK) {
        size_t l1 = 0; while (l1 < klen && out_w[l1] != 0u) l1++;
        f->skel_l1_code = fnv1a_u32_local(out_w, l1) & 0x00FFFFFFu;
    } else {
        f->skel_l1_code = f->uca_l1_code;
    }
}

/* Helper: deterministically permute a live-resolved scalar onto a real non-fallback row of `lut`
 * so `SLM-UC-Shuf` exercises the EXACT same live partial-token reconstruction path, runtime cost,
 * and feature distribution as `SLM-UC` while removing true Unicode semantic alignment. */
static inline void permute_live_feat_for_shuffled(
    const bcir_uc_tok_feat *lut, uint32_t vocab, uint32_t cp, uint32_t shuf_seed,
    uint32_t orig_partial, bcir_uc_tok_feat *out) {
    uint64_t z = ((uint64_t)cp * 0x9E3779B97F4A7C15ULL) ^ ((uint64_t)shuf_seed * 0xBF58476D1CE4E5B9ULL);
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
    z ^= (z >> 31);
    uint32_t start = (vocab > 260u) ? (260u + (uint32_t)(z % (uint64_t)(vocab - 260u)))
                                    : (uint32_t)(z % (uint64_t)vocab);
    uint32_t idx = start;
    for (uint32_t probe = 0; probe < vocab; ++probe) {
        if (lut[idx].partial_utf8 == 0u && lut[idx].script != 14u && lut[idx].script != 13u) {
            *out = lut[idx];
            out->partial_utf8 = orig_partial;
            return;
        }
        idx++;
        if (idx >= vocab) idx = (vocab > 260u) ? 260u : 0u;
    }
    *out = lut[start];
    out->partial_utf8 = orig_partial;
}

/* Strictly causal feature resolver over any LUT:
 *  - O(1) LUT lookup for whole-scalar tokens (partial_utf8 == 0).
 *  - For incomplete UTF-8 tokens (raw bytes >=0x80 AND all 34 intra-scalar partial BPE merges
 *    such as token 721 = E2 88), checks ONLY past tokens [t-3..t] to reconstruct a completed
 *    2..4-byte UTF-8 scalar causally via `partial_utf8`!
 *  - When `shuffled != 0`, runs the exact same live reconstruction + UC-8b lookup and maps the
 *    resolved code point through a deterministic seeded permutation of real non-fallback LUT rows. */
static inline const bcir_uc_tok_feat *resolve_causal_feat_from_lut(
    const bcir_uc_tok_feat *lut, uint32_t vocab, uint32_t shuffled, uint32_t shuf_seed,
    const uint32_t *seq_toks, uint32_t t, bcir_uc_tok_feat *scratch) {
    uint32_t tid = seq_toks[t];
    const bcir_uc_tok_feat *base = &lut[tid];
    if (!g_has_uc_view) return base;
    uint32_t pcur = base->partial_utf8;
    uint32_t plen = (pcur >> 24) & 0xFu;
    if (plen == 0u || plen > 3u) return base;
    uint8_t last_b = (uint8_t)((pcur >> ((plen - 1u) * 8u)) & 0xFFu);
    if ((last_b & 0xC0u) != 0x80u) return base; /* lead-only prefix: wait causally for final byte */

    uint8_t buf[4];
    uint32_t tot = 0u;
    for (uint32_t back = 0u; back < 4u && back <= t; ++back) {
        uint32_t tk = seq_toks[t - back];
        if (tk >= vocab) break;
        uint32_t pk = lut[tk].partial_utf8;
        uint32_t lk = (pk >> 24) & 0xFu;
        if (lk == 0u || lk > 3u || tot + lk > 4u) break;
        for (uint32_t bi = lk; bi > 0u; --bi) {
            tot++;
            buf[4u - tot] = (uint8_t)((pk >> ((bi - 1u) * 8u)) & 0xFFu);
        }
        if (tot < 2u) continue;
        const uint8_t *s = buf + (4u - tot);
        uint8_t b0 = s[0];
        uint32_t cp = 0u, min_cp = 0u;
        if (tot == 2u && b0 >= 0xC2u && b0 <= 0xDFu) {
            if ((s[1] & 0xC0u) != 0x80u) continue;
            cp = ((uint32_t)(b0 & 0x1Fu) << 6) | (s[1] & 0x3Fu);
            min_cp = 0x80u;
        } else if (tot == 3u && b0 >= 0xE0u && b0 <= 0xEFu) {
            if ((s[1] & 0xC0u) != 0x80u || (s[2] & 0xC0u) != 0x80u) continue;
            cp = ((uint32_t)(b0 & 0x0Fu) << 12) | ((uint32_t)(s[1] & 0x3Fu) << 6) | (s[2] & 0x3Fu);
            min_cp = 0x800u;
        } else if (tot == 4u && b0 >= 0xF0u && b0 <= 0xF4u) {
            if ((s[1] & 0xC0u) != 0x80u || (s[2] & 0xC0u) != 0x80u || (s[3] & 0xC0u) != 0x80u) continue;
            cp = ((uint32_t)(b0 & 0x07u) << 18) | ((uint32_t)(s[1] & 0x3Fu) << 12) |
                 ((uint32_t)(s[2] & 0x3Fu) << 6) | (s[3] & 0x3Fu);
            min_cp = 0x10000u;
        } else {
            continue;
        }
        if (cp >= min_cp && cp <= 0x10FFFFu && (cp < 0xD800u || cp > 0xDFFFu)) {
            compute_live_scalar_feat(cp, s, tot, scratch);
            scratch->partial_utf8 = pcur;
            if (shuffled) {
                permute_live_feat_for_shuffled(lut, vocab, cp, shuf_seed, pcur, scratch);
            }
            return scratch;
        }
    }
    return base;
}

static inline const bcir_uc_tok_feat *resolve_causal_feat(
    const slm_model *m, const uint32_t *seq_toks, uint32_t t, bcir_uc_tok_feat *scratch) {
    return resolve_causal_feat_from_lut(
        m->uc_lut, m->cfg.vocab, m->uc_hdr.shuffled, m->uc_hdr.shuffle_seed, seq_toks, t, scratch);
}

/* ============================================================================
 * Arm Metadata & Active-Parameter Matching
 * ============================================================================ */
const char *slm_arm_name(slm_arm_id arm) {
    static const char *names[SARM_COUNT] = {
        "OPT-H1", "OPT-B1", "SLM-V2-NoFeat", "SLM-UC-Shuf", "SLM-UC", "HYBRID-H1-UC"
    };
    return ((unsigned)arm < SARM_COUNT) ? names[arm] : "UNKNOWN";
}

slm_arm_id slm_arm_from_name(const char *name) {
    for (int i = 0; i < SARM_COUNT; ++i)
        if (strcmp(name, slm_arm_name((slm_arm_id)i)) == 0) return (slm_arm_id)i;
    return SARM_OPT_H1;
}

int slm_arm_is_h1_backbone(slm_arm_id arm) {
    return (arm == SARM_OPT_H1 || arm == SARM_HYBRID_H1_UC);
}

slm_mixer_kind slm_layer_mixer_kind(slm_arm_id arm, uint32_t layer) {
    if (slm_arm_is_h1_backbone(arm)) return ((layer % 4u) == 3u) ? SMIX_MLA : SMIX_GDN2;
    return SMIX_GATED_GQA;
}

void slm_apply_arm_defaults(slm_model_cfg *cfg) {
    cfg->use_canon    = slm_arm_is_h1_backbone(cfg->arm) ? 1 : 0;
    cfg->use_mhc      = slm_arm_is_h1_backbone(cfg->arm) ? 1 : 0;
    cfg->use_uc_feat  = (cfg->arm == SARM_SLM_UC || cfg->arm == SARM_SLM_UC_SHUF || cfg->arm == SARM_HYBRID_H1_UC) ? 1 : 0;
    cfg->use_tree_mask = (cfg->arm == SARM_SLM_UC || cfg->arm == SARM_SLM_UC_SHUF) ? 1 : 0;
    cfg->use_rec_comp = (cfg->arm == SARM_SLM_UC || cfg->arm == SARM_SLM_UC_SHUF) ? 1 : 0;
    cfg->use_uc_aux   = (cfg->arm == SARM_SLM_UC || cfg->arm == SARM_SLM_UC_SHUF || cfg->arm == SARM_HYBRID_H1_UC) ? 1 : 0;
    if (cfg->aux_weight <= 0.0f) cfg->aux_weight = cfg->use_uc_aux ? 0.05f : 0.0f;
    if (cfg->uc_gate_init <= 0.0f) cfg->uc_gate_init = (cfg->arm == SARM_HYBRID_H1_UC) ? 0.12f : 0.25f;
}

static size_t mixer_param_count(slm_mixer_kind mk, uint32_t d, uint32_t H, uint32_t H_kv,
                                uint32_t hd, uint32_t dc, int use_mhc) {
    size_t kv_dim = (size_t)H_kv * hd;
    size_t p = d; /* norm1 */
    if (mk == SMIX_GDN2) p += (size_t)d * 4u + hd;
    if (use_mhc) p += 2u;
    if (mk == SMIX_GATED_GQA) {
        p += (size_t)d * d + 2u * kv_dim * d + 2u * (size_t)d * d + 2u * hd;
    } else if (mk == SMIX_MLA) {
        p += (size_t)d * d + (size_t)dc * d + dc + 2u * (size_t)d * dc + 2u * (size_t)d * d + 2u * hd;
    } else {
        p += 5u * (size_t)d * d + 2u * (size_t)H * d + 2u * H;
    }
    return p;
}

static size_t uc_extra_param_count(const slm_model_cfg *cfg) {
    size_t p = 0;
    if (cfg->use_uc_feat) {
        p += (size_t)(UC_N_GC + UC_N_SCRIPT + UC_N_WB + UC_N_GB + UC_N_IDNA + UC_N_NLEN + UC_N_PROPS) * cfg->d + 3u;
    }
    if (cfg->use_rec_comp) {
        p += 2u * (size_t)cfg->d * cfg->d + cfg->d + 1u;
    }
    if (cfg->use_uc_aux) {
        p += (size_t)UC_AUX_DIM * cfg->d;
    }
    return p;
}

uint32_t slm_match_ff_for_arm(slm_arm_id arm, uint32_t d, uint32_t heads, uint32_t kv_heads,
                              uint32_t layers, uint32_t target_ff_opt_h1) {
    uint32_t hd = d / heads, dc = d / 2u;
    /* Compute OPT-H1 non-embed target */
    size_t ref_non_emb = d;
    for (uint32_t l = 0; l < layers; ++l) {
        ref_non_emb += mixer_param_count(slm_layer_mixer_kind(SARM_OPT_H1, l), d, heads, kv_heads, hd, dc, 1);
        ref_non_emb += d + 3u * (size_t)target_ff_opt_h1 * d;
    }
    slm_model_cfg tmp;
    memset(&tmp, 0, sizeof(tmp));
    tmp.arm = arm; tmp.d = d; tmp.heads = heads; tmp.kv_heads = kv_heads; tmp.hd = hd; tmp.layers = layers;
    slm_apply_arm_defaults(&tmp);

    size_t arm_non_ff = d + uc_extra_param_count(&tmp);
    for (uint32_t l = 0; l < layers; ++l) {
        arm_non_ff += mixer_param_count(slm_layer_mixer_kind(arm, l), d, heads, kv_heads, hd, dc, tmp.use_mhc) + d;
    }
    if (arm_non_ff >= ref_non_emb) return 128u;
    double ff_exact = (double)(ref_non_emb - arm_non_ff) / (double)(3u * layers * d);
    uint32_t ff = (uint32_t)(((int)(ff_exact + 8.0) / 16) * 16);
    if (ff < 128u) ff = 128u;
    return ff;
}

size_t slm_state_bytes_at_context(const slm_model_cfg *cfg, uint32_t ctx_len) {
    size_t bytes = 0;
    size_t kv_dim = (size_t)cfg->kv_heads * cfg->hd;
    for (uint32_t l = 0; l < cfg->layers; ++l) {
        slm_mixer_kind mk = slm_layer_mixer_kind(cfg->arm, l);
        if (mk == SMIX_GATED_GQA) {
            bytes += 2u * (size_t)ctx_len * kv_dim * 4u;
        } else if (mk == SMIX_MLA) {
            /* Compressed latent c_kv[ctx_len, mla_dc] ONLY (v_cache = NULL!) */
            bytes += (size_t)ctx_len * cfg->mla_dc * 4u;
        } else {
            /* GDN-2 recurrent matrix S[H * hd * hd] + conv4 ring [4 * d] */
            bytes += ((size_t)cfg->heads * cfg->hd * cfg->hd + 4u * cfg->d) * 4u;
        }
    }
    if (cfg->use_rec_comp) bytes += (size_t)cfg->d * 4u; /* h_node_prev[d] */
    return bytes;
}

/* ============================================================================
 * Model Lifecycle, UC-8b LUT Loading & Checkpoint Save/Load
 * ============================================================================ */
int slm_load_uc_lut(slm_model *m, const char *path) {
    if (!path || !path[0]) return 0;
    FILE *f = fopen(path, "rb");
    if (!f) return 0;
    bcir_uc_feat_header hdr;
    if (fread(&hdr, sizeof(hdr), 1u, f) != 1u || hdr.magic != BCIR_UC_FEAT_MAGIC ||
        hdr.vocab_size < m->cfg.vocab) {
        fclose(f);
        return 0;
    }
    free(m->uc_lut);
    m->uc_lut = (bcir_uc_tok_feat *)malloc((size_t)m->cfg.vocab * sizeof(bcir_uc_tok_feat));
    if (!m->uc_lut || fread(m->uc_lut, sizeof(bcir_uc_tok_feat), m->cfg.vocab, f) != m->cfg.vocab) {
        fclose(f); free(m->uc_lut); m->uc_lut = NULL; return 0;
    }
    fclose(f);
    m->uc_hdr = hdr;
    m->has_uc_lut = 1;
    return 1;
}

static int slm_load_aux_lut(slm_model *m, const char *path) {
    if (!path || !path[0]) return 0;
    FILE *f = fopen(path, "rb");
    if (!f) return 0;
    bcir_uc_feat_header hdr;
    if (fread(&hdr, sizeof(hdr), 1u, f) != 1u || hdr.magic != BCIR_UC_FEAT_MAGIC ||
        hdr.vocab_size < m->cfg.vocab || hdr.shuffled != 0u) {
        fclose(f);
        return 0;
    }
    free(m->aux_lut);
    m->aux_lut = (bcir_uc_tok_feat *)malloc((size_t)m->cfg.vocab * sizeof(bcir_uc_tok_feat));
    if (!m->aux_lut || fread(m->aux_lut, sizeof(bcir_uc_tok_feat), m->cfg.vocab, f) != m->cfg.vocab) {
        fclose(f); free(m->aux_lut); m->aux_lut = NULL; return 0;
    }
    fclose(f);
    m->has_aux_lut = 1;
    return 1;
}

static void init_synthetic_uc_lut(slm_model *m, uint32_t vocab, int shuffled) {
    free(m->uc_lut);
    m->uc_lut = (bcir_uc_tok_feat *)calloc(vocab, sizeof(bcir_uc_tok_feat));
    memset(&m->uc_hdr, 0, sizeof(m->uc_hdr));
    m->uc_hdr.magic = BCIR_UC_FEAT_MAGIC;
    m->uc_hdr.vocab_size = vocab;
    m->uc_hdr.shuffled = (uint32_t)shuffled;
    for (uint32_t t = 0; t < vocab; ++t) {
        bcir_uc_tok_feat *f = &m->uc_lut[t];
        f->gc = (uint8_t)(t % 30u);
        f->script = (uint8_t)(t % 12u);
        f->wb_first = (uint8_t)((t % 5u == 0u) ? 7u : 8u);
        f->wb_last  = f->wb_first;
        f->gb_first = (uint8_t)(t % 14u);
        f->idna_worst = (uint8_t)(t % 5u);
        f->n_scalars_bkt = (uint8_t)(t % 8u);
        f->flags = (uint8_t)(((t % 7u == 0u) ? UC_F_CLAUSE_PUNCT : 0u) |
                             ((t % 5u != 0u) ? UC_F_ALNUM_WORD : 0u) |
                             ((t % 3u == 0u) ? UC_F_LEADING_WS : 0u));
        f->prop_bits = (uint16_t)((t * 131u) & 0x0FFFu);
        f->uca_bucket = (uint16_t)(t % UC_N_UCA_BKT);
        f->uca_l1_code = (t * 2654435761u) & 0x00FFFFFFu;
        f->skel_l1_code = ((t ^ 0x5Au) * 2246822519u) & 0x00FFFFFFu;
    }
    m->has_uc_lut = 1;
}

int slm_model_init(slm_model *m, const slm_model_cfg *cfg, uint32_t seed, bcir_tensor_pool *pool) {
    memset(m, 0, sizeof(*m));
    m->cfg = *cfg;
    m->pool = pool;
    uint32_t d = cfg->d, H = cfg->heads, H_kv = cfg->kv_heads, hd = cfg->hd, dc = cfg->mla_dc;
    size_t kv_dim = (size_t)H_kv * hd;
    m->lo = (slm_layer_off *)calloc(cfg->layers, sizeof(slm_layer_off));

    size_t off = 0;
    m->off_emb = off; off += (size_t)cfg->vocab * d;
    m->n_embed_params = (size_t)cfg->vocab * d;

    size_t uc_start = off;
    if (cfg->use_uc_feat) {
        m->off_emb_gc   = off; off += (size_t)UC_N_GC * d;
        m->off_emb_sc   = off; off += (size_t)UC_N_SCRIPT * d;
        m->off_emb_wb   = off; off += (size_t)UC_N_WB * d;
        m->off_emb_gb   = off; off += (size_t)UC_N_GB * d;
        m->off_emb_idna = off; off += (size_t)UC_N_IDNA * d;
        m->off_emb_nlen = off; off += (size_t)UC_N_NLEN * d;
        m->off_w_prop   = off; off += (size_t)UC_N_PROPS * d;
        m->off_uc_gates = off; off += 3u;
    }
    if (cfg->use_rec_comp) {
        m->off_rec_wl = off; off += (size_t)d * d;
        m->off_rec_wr = off; off += (size_t)d * d;
        m->off_rec_b  = off; off += d;
        m->off_rec_g  = off; off += 1u;
    }
    m->n_uc_params = off - uc_start;

    for (uint32_t l = 0; l < cfg->layers; ++l) {
        slm_layer_off *lo = &m->lo[l];
        slm_mixer_kind mk = slm_layer_mixer_kind(cfg->arm, l);
        lo->mix = mk;
        lo->norm1 = off; off += d;
        if (mk == SMIX_GDN2) { lo->canon_w = off; off += (size_t)d * 4u; }
        if (cfg->use_mhc) { lo->mhc_logit = off; off += 2u; }

        if (mk == SMIX_GATED_GQA) {
            lo->wq = off; off += (size_t)d * d;
            lo->wk = off; off += kv_dim * d;
            lo->wv = off; off += kv_dim * d;
            lo->wo = off; off += (size_t)d * d;
            lo->wg_out = off; off += (size_t)d * d;
            lo->q_norm = off; off += hd;
            lo->k_norm = off; off += hd;
        } else if (mk == SMIX_MLA) {
            lo->wq = off; off += (size_t)d * d;
            lo->w_dkv = off; off += (size_t)dc * d;
            lo->kv_norm = off; off += dc;
            lo->w_uk = off; off += (size_t)d * dc;
            lo->w_uv = off; off += (size_t)d * dc;
            lo->wo = off; off += (size_t)d * d;
            lo->wg_out = off; off += (size_t)d * d;
            lo->q_norm = off; off += hd;
            lo->k_norm = off; off += hd;
        } else {
            lo->wq = off; off += (size_t)d * d;
            lo->wk = off; off += (size_t)d * d;
            lo->wv = off; off += (size_t)d * d;
            lo->wo = off; off += (size_t)d * d;
            lo->wg_out = off; off += (size_t)d * d;
            lo->o_norm = off; off += hd;
            lo->wa = off; off += (size_t)H * d;
            lo->ba = off; off += H;
            lo->wb = off; off += (size_t)H * d;
            lo->bb = off; off += H;
        }
        lo->norm2 = off; off += d;
        lo->w_gate = off; off += (size_t)cfg->ff * d;
        lo->w_up   = off; off += (size_t)cfg->ff * d;
        lo->w_down = off; off += (size_t)d * cfg->ff;
    }
    m->off_final_n = off; off += d;
    if (cfg->use_uc_aux) {
        m->off_w_aux = off; off += (size_t)UC_AUX_DIM * d;
        m->n_uc_params += (size_t)UC_AUX_DIM * d;
    }

    m->n_params = off;
    m->n_non_embed_params = m->n_params - m->n_embed_params;
    m->n_active_params = m->n_params;

    m->params = (float *)calloc(m->n_params, sizeof(float));
    m->grads  = (float *)calloc(m->n_params, sizeof(float));
    if (cfg->use_f16c_opt) {
        size_t nb = (m->n_params + 63u) / 64u;
        m->m1_q = (uint16_t *)calloc(m->n_params, sizeof(uint16_t));
        m->m1_s = (float *)calloc(nb, sizeof(float));
        m->m2_q = (uint16_t *)calloc(m->n_params, sizeof(uint16_t));
        m->m2_s = (float *)calloc(nb, sizeof(float));
    } else {
        m->m1 = (float *)calloc(m->n_params, sizeof(float));
        m->m2 = (float *)calloc(m->n_params, sizeof(float));
    }

    /* Deterministic Xavier/normal initialization */
    uint64_t rng = 0x51A7BEEF12345678ULL ^ ((uint64_t)seed * 0x9e3779b97f4a7c15ULL);
    float s_emb = 0.02f;
    float s_lin = 1.0f / sqrtf((float)d);
    float s_res = s_lin / sqrtf(2.0f * (float)cfg->layers);
    float *P = m->params;

    for (size_t i = 0; i < (size_t)cfg->vocab * d; ++i) P[m->off_emb + i] = rng_normal(&rng) * s_emb;
    if (cfg->use_uc_feat) {
        float s_f = 0.02f;
        for (size_t i = 0; i < (size_t)UC_N_GC * d; ++i)     P[m->off_emb_gc + i]   = rng_normal(&rng) * s_f;
        for (size_t i = 0; i < (size_t)UC_N_SCRIPT * d; ++i) P[m->off_emb_sc + i]   = rng_normal(&rng) * s_f;
        for (size_t i = 0; i < (size_t)UC_N_WB * d; ++i)     P[m->off_emb_wb + i]   = rng_normal(&rng) * s_f;
        for (size_t i = 0; i < (size_t)UC_N_GB * d; ++i)     P[m->off_emb_gb + i]   = rng_normal(&rng) * s_f;
        for (size_t i = 0; i < (size_t)UC_N_IDNA * d; ++i)   P[m->off_emb_idna + i] = rng_normal(&rng) * s_f;
        for (size_t i = 0; i < (size_t)UC_N_NLEN * d; ++i)   P[m->off_emb_nlen + i] = rng_normal(&rng) * s_f;
        for (size_t i = 0; i < (size_t)UC_N_PROPS * d; ++i)  P[m->off_w_prop + i]   = rng_normal(&rng) * s_f;
        P[m->off_uc_gates + 0u] = cfg->uc_gate_init;
        P[m->off_uc_gates + 1u] = cfg->uc_gate_init * 0.8f;
        P[m->off_uc_gates + 2u] = cfg->uc_gate_init * 0.8f;
    }
    if (cfg->use_rec_comp) {
        float sr = 0.5f / sqrtf((float)d);
        for (size_t i = 0; i < (size_t)d * d; ++i) {
            P[m->off_rec_wl + i] = rng_normal(&rng) * sr;
            P[m->off_rec_wr + i] = rng_normal(&rng) * sr;
        }
        P[m->off_rec_g] = 0.15f;
    }
    for (uint32_t l = 0; l < cfg->layers; ++l) {
        slm_layer_off *lo = &m->lo[l];
        slm_mixer_kind mk = lo->mix;
        for (uint32_t j = 0; j < d; ++j) { P[lo->norm1 + j] = 1.0f; P[lo->norm2 + j] = 1.0f; }
        if (mk == SMIX_GDN2) {
            for (uint32_t j = 0; j < d; ++j) {
                P[lo->canon_w + j * 4u + 0u] = 0.85f;
                P[lo->canon_w + j * 4u + 1u] = 0.10f;
                P[lo->canon_w + j * 4u + 2u] = 0.03f;
                P[lo->canon_w + j * 4u + 3u] = 0.02f;
            }
        }
        if (cfg->use_mhc) { P[lo->mhc_logit + 0u] = 1.5f; P[lo->mhc_logit + 1u] = 1.5f; }
        if (mk == SMIX_GATED_GQA) {
            for (size_t i = 0; i < (size_t)d * d; ++i) {
                P[lo->wq + i] = rng_normal(&rng) * s_lin;
                P[lo->wo + i] = rng_normal(&rng) * s_res;
                P[lo->wg_out + i] = rng_normal(&rng) * s_lin;
            }
            for (size_t i = 0; i < kv_dim * d; ++i) {
                P[lo->wk + i] = rng_normal(&rng) * s_lin;
                P[lo->wv + i] = rng_normal(&rng) * s_lin;
            }
            for (uint32_t j = 0; j < hd; ++j) { P[lo->q_norm + j] = 1.0f; P[lo->k_norm + j] = 1.0f; }
        } else if (mk == SMIX_MLA) {
            float s_dc = 1.0f / sqrtf((float)dc);
            for (size_t i = 0; i < (size_t)d * d; ++i) {
                P[lo->wq + i] = rng_normal(&rng) * s_lin;
                P[lo->wo + i] = rng_normal(&rng) * s_res;
                P[lo->wg_out + i] = rng_normal(&rng) * s_lin;
            }
            for (size_t i = 0; i < (size_t)dc * d; ++i) P[lo->w_dkv + i] = rng_normal(&rng) * s_lin;
            for (uint32_t j = 0; j < dc; ++j) P[lo->kv_norm + j] = 1.0f;
            for (size_t i = 0; i < (size_t)d * dc; ++i) {
                P[lo->w_uk + i] = rng_normal(&rng) * s_dc;
                P[lo->w_uv + i] = rng_normal(&rng) * s_dc;
            }
            for (uint32_t j = 0; j < hd; ++j) { P[lo->q_norm + j] = 1.0f; P[lo->k_norm + j] = 1.0f; }
        } else {
            for (size_t i = 0; i < (size_t)d * d; ++i) {
                P[lo->wq + i] = rng_normal(&rng) * s_lin;
                P[lo->wk + i] = rng_normal(&rng) * s_lin;
                P[lo->wv + i] = rng_normal(&rng) * s_lin;
                P[lo->wo + i] = rng_normal(&rng) * s_res;
                P[lo->wg_out + i] = rng_normal(&rng) * s_lin;
            }
            for (uint32_t j = 0; j < hd; ++j) P[lo->o_norm + j] = 1.0f;
            for (size_t i = 0; i < (size_t)H * d; ++i) {
                P[lo->wa + i] = rng_normal(&rng) * s_lin * 0.5f;
                P[lo->wb + i] = rng_normal(&rng) * s_lin * 0.5f;
            }
            for (uint32_t h = 0; h < H; ++h) { P[lo->ba + h] = 2.0f; P[lo->bb + h] = -1.0f; }
        }
        float s_ff = 1.0f / sqrtf((float)cfg->ff);
        for (size_t i = 0; i < (size_t)cfg->ff * d; ++i) {
            P[lo->w_gate + i] = rng_normal(&rng) * s_lin;
            P[lo->w_up + i]   = rng_normal(&rng) * s_lin;
            P[lo->w_down + i] = rng_normal(&rng) * s_ff / sqrtf(2.0f * (float)cfg->layers);
        }
    }
    for (uint32_t j = 0; j < d; ++j) P[m->off_final_n + j] = 1.0f;
    if (cfg->use_uc_aux) {
        for (size_t i = 0; i < (size_t)UC_AUX_DIM * d; ++i) P[m->off_w_aux + i] = rng_normal(&rng) * s_lin;
    }
    return 1;
}

void slm_model_free(slm_model *m) {
    free(m->lo); free(m->params); free(m->grads);
    free(m->m1); free(m->m2);
    free(m->m1_q); free(m->m1_s); free(m->m2_q); free(m->m2_s);
    free(m->uc_lut);
    free(m->aux_lut);
    memset(m, 0, sizeof(*m));
}

#define SLM_CKPT_MAGIC 0x55435331u /* "UCS1" */
int slm_model_save(const slm_model *m, const char *path) {
    FILE *f = fopen(path, "wb");
    if (!f) return 0;
    uint32_t magic = SLM_CKPT_MAGIC;
    uint64_t np = (uint64_t)m->n_params;
    fwrite(&magic, 4u, 1u, f);
    fwrite(&m->cfg, sizeof(slm_model_cfg), 1u, f);
    fwrite(&m->uc_hdr, sizeof(bcir_uc_feat_header), 1u, f);
    fwrite(&m->has_uc_lut, sizeof(int), 1u, f);
    fwrite(&np, 8u, 1u, f);
    fwrite(&m->step, 8u, 1u, f);
    fwrite(m->params, sizeof(float), m->n_params, f);
    fclose(f);
    return 1;
}

int slm_model_load(slm_model *m, const char *path, bcir_tensor_pool *pool, const char *uc_lut_path) {
    FILE *f = fopen(path, "rb");
    if (!f) return 0;
    uint32_t magic = 0;
    slm_model_cfg cfg;
    bcir_uc_feat_header saved_hdr;
    int saved_has_lut = 0;
    uint64_t np = 0, st = 0;
    if (fread(&magic, 4u, 1u, f) != 1u || magic != SLM_CKPT_MAGIC) { fclose(f); return 0; }
    if (fread(&cfg, sizeof(slm_model_cfg), 1u, f) != 1u) { fclose(f); return 0; }
    if (fread(&saved_hdr, sizeof(bcir_uc_feat_header), 1u, f) != 1u) { fclose(f); return 0; }
    if (fread(&saved_has_lut, sizeof(int), 1u, f) != 1u) { fclose(f); return 0; }
    if (fread(&np, 8u, 1u, f) != 1u || fread(&st, 8u, 1u, f) != 1u) { fclose(f); return 0; }
    if (!slm_model_init(m, &cfg, 0u, pool) || m->n_params != (size_t)np) {
        fclose(f); slm_model_free(m); return 0;
    }
    if (fread(m->params, sizeof(float), m->n_params, f) != m->n_params) {
        fclose(f); slm_model_free(m); return 0;
    }
    fclose(f);
    m->step = st;
    if (saved_has_lut) {
        if (!uc_lut_path || !uc_lut_path[0] || !slm_load_uc_lut(m, uc_lut_path)) {
            fprintf(stderr, "Checkpoint requires bound UC-8b feature LUT\n");
            slm_model_free(m); return 0;
        }
        if (memcmp(m->uc_hdr.generation_sha256, saved_hdr.generation_sha256, 32u) != 0 ||
            memcmp(m->uc_hdr.records_sha256, saved_hdr.records_sha256, 32u) != 0 ||
            memcmp(m->uc_hdr.tokenizer_sha256, saved_hdr.tokenizer_sha256, 32u) != 0 ||
            m->uc_hdr.shuffled != saved_hdr.shuffled) {
            fprintf(stderr, "UC-8b feature LUT provenance mismatch against checkpoint!\n");
            slm_model_free(m); return 0;
        }
    }
    return 1;
}

/* ============================================================================
 * Activation Buffers & Exact Forward / Backward (with SLM-1, SLM-7, SLM-8, SLM-9)
 * ============================================================================ */
typedef struct {
    size_t cap_B, cap_T;
    slm_layer_cache *lc;
    /* Embedding / UC-8b / SLM-9 saved tensors */
    bcir_uc_tok_feat *resolved_feats; /* [N] causally resolved UC-8b feature rows */
    uint8_t *same_word;               /* [N] causal UAX #29 same-word flag */
    uint8_t *span_mask;               /* [B * T * T] causal SLM-8 span mask */
    float *uc_cat_vec;                /* [N, d] summed learned categorical+prop vector */
    float *h_emb;                     /* [N, d] input to SLM-9 recursion */
    float *h_rec_node;                /* [N, d] tanh(W_L h_node[t-1] + W_R h_emb[t] + b) */
    float *x_cur;
    float *x_s1;
    float *mix_out;
    float *ff_out;
    float *final_x;
    float *final_xn;
} act_buf;

static act_buf *alloc_acts(const slm_model *m, uint32_t B, uint32_t T) {
    const slm_model_cfg *cfg = &m->cfg;
    act_buf *ab = (act_buf *)calloc(1u, sizeof(act_buf));
    ab->cap_B = B; ab->cap_T = T;
    size_t N = (size_t)B * T;
    uint32_t d = cfg->d, H = cfg->heads, H_kv = cfg->kv_heads, hd = cfg->hd, dc = cfg->mla_dc;
    size_t kv_dim = (size_t)H_kv * hd;

    ab->resolved_feats = (bcir_uc_tok_feat *)calloc(N, sizeof(bcir_uc_tok_feat));
    ab->same_word      = (uint8_t *)calloc(N, 1u);
    if (cfg->use_tree_mask) ab->span_mask = (uint8_t *)calloc((size_t)B * T * T, 1u);
    if (cfg->use_uc_feat)   ab->uc_cat_vec = (float *)calloc(N * d, 4u);
    if (cfg->use_rec_comp) {
        ab->h_emb      = (float *)calloc(N * d, 4u);
        ab->h_rec_node = (float *)calloc(N * d, 4u);
    }
    ab->x_cur    = (float *)calloc(N * d, 4u);
    ab->x_s1     = cfg->use_mhc ? (float *)calloc(N * d, 4u) : NULL;
    ab->mix_out  = (float *)calloc(N * d, 4u);
    ab->ff_out   = (float *)calloc(N * d, 4u);
    ab->final_x  = (float *)calloc(N * d, 4u);
    ab->final_xn = (float *)calloc(N * d, 4u);

    ab->lc = (slm_layer_cache *)calloc(cfg->layers, sizeof(slm_layer_cache));
    for (uint32_t l = 0; l < cfg->layers; ++l) {
        slm_layer_cache *c = &ab->lc[l];
        slm_mixer_kind mk = m->lo[l].mix;
        c->x_in = (float *)calloc(N * d, 4u);
        if (cfg->use_mhc) {
            c->x_in_s1 = (float *)calloc(N * d, 4u);
            c->x_mix_in = (float *)calloc(N * d, 4u);
            c->h_mid_s1 = (float *)calloc(N * d, 4u);
        }
        c->xn = (float *)calloc(N * d, 4u);
        if (mk == SMIX_GDN2) c->xc = (float *)calloc(N * d, 4u);
        c->q = (float *)calloc(N * d, 4u);
        size_t kd = (mk == SMIX_GATED_GQA) ? kv_dim : d;
        c->k = (float *)calloc(N * kd, 4u);
        c->v = (float *)calloc(N * kd, 4u);
        c->q_normed = (float *)calloc(N * d, 4u);
        c->k_normed = (float *)calloc(N * kd, 4u);
        c->q_inv = (float *)calloc(N * H, 4u);
        c->k_inv = (float *)calloc(N * ((mk == SMIX_GATED_GQA) ? H_kv : H), 4u);
        c->out_gate = (float *)calloc(N * d, 4u);
        c->mix_pre_gate = (float *)calloc(N * d, 4u);
        c->mix_post_gate = (float *)calloc(N * d, 4u);
        if (mk == SMIX_MLA) {
            c->c_kv_raw = (float *)calloc(N * dc, 4u);
            c->c_kv = (float *)calloc(N * dc, 4u);
        }
        if (mk == SMIX_GATED_GQA || mk == SMIX_MLA) {
            c->attn_probs = (float *)calloc((size_t)B * H * T * T, 4u);
        } else {
            c->a_gate = (float *)calloc(N * H, 4u);
            c->b_gate = (float *)calloc(N * H, 4u);
            c->o_inv  = (float *)calloc(N * H, 4u);
            c->mix_normed = (float *)calloc(N * d, 4u);
            c->lin_states = (float *)calloc(N * H * hd * hd, 4u);
        }
        c->h_mid = (float *)calloc(N * d, 4u);
        c->fn = (float *)calloc(N * d, 4u);
        c->ff_gate = (float *)calloc(N * cfg->ff, 4u);
        c->ff_up   = (float *)calloc(N * cfg->ff, 4u);
        c->ff_hid  = (float *)calloc(N * cfg->ff, 4u);
    }
    return ab;
}

static void free_acts(act_buf *ab, uint32_t layers) {
    if (!ab) return;
    for (uint32_t l = 0; l < layers; ++l) {
        slm_layer_cache *c = &ab->lc[l];
        free(c->x_in); free(c->x_in_s1); free(c->x_mix_in); free(c->xn); free(c->xc);
        free(c->q); free(c->k); free(c->v); free(c->q_normed); free(c->k_normed);
        free(c->q_inv); free(c->k_inv); free(c->o_inv); free(c->a_gate); free(c->b_gate);
        free(c->out_gate); free(c->c_kv_raw); free(c->c_kv); free(c->attn_probs);
        free(c->lin_states); free(c->mix_pre_gate); free(c->mix_normed); free(c->mix_post_gate);
        free(c->h_mid); free(c->h_mid_s1); free(c->fn); free(c->ff_gate); free(c->ff_up); free(c->ff_hid);
    }
    free(ab->lc); free(ab->resolved_feats); free(ab->same_word); free(ab->span_mask);
    free(ab->uc_cat_vec); free(ab->h_emb); free(ab->h_rec_node);
    free(ab->x_cur); free(ab->x_s1); free(ab->mix_out); free(ab->ff_out);
    free(ab->final_x); free(ab->final_xn);
    free(ab);
}

typedef struct {
    double lm_loss;
    double aux_loss;
    double total_loss;
    double aux_gc_acc;
    double aux_wb_acc;
    double aux_uca_acc;
    double final_rms;
} fwd_metrics;

typedef struct {
    const float *logits;
    const uint32_t *targets;
    const uint8_t *loss_mask;
    float *dlogits;
    double *row_loss;
    size_t N;
    uint32_t V;
    double inv_valid;
    int do_backward;
} ce_job;

static void ce_row_task(void *ctx, size_t task) {
    const ce_job *j = (const ce_job *)ctx;
    size_t chunk = 16u;
    size_t i0 = task * chunk;
    size_t i1 = i0 + chunk;
    if (i1 > j->N) i1 = j->N;
    uint32_t V = j->V;
    for (size_t i = i0; i < i1; ++i) {
        if (j->loss_mask && !j->loss_mask[i]) {
            j->row_loss[i] = 0.0;
            continue;
        }
        const float *lg = j->logits + i * V;
        float mx = lg[0];
        for (uint32_t v = 1u; v < V; ++v) if (lg[v] > mx) mx = lg[v];
        double sm = 0.0;
        if (j->do_backward) {
            float *dl = j->dlogits + i * V;
            for (uint32_t v = 0u; v < V; ++v) {
                double e = exp((double)lg[v] - (double)mx);
                dl[v] = (float)e;
                sm += e;
            }
            uint32_t tgt = j->targets[i];
            j->row_loss[i] = ((double)mx + log(sm)) - (double)lg[tgt];
            double inv_sm = 1.0 / sm;
            for (uint32_t v = 0u; v < V; ++v) {
                double pr = (double)dl[v] * inv_sm;
                if (v == tgt) pr -= 1.0;
                dl[v] = (float)(pr * j->inv_valid);
            }
        } else {
            for (uint32_t v = 0u; v < V; ++v) sm += exp((double)lg[v] - (double)mx);
            uint32_t tgt = j->targets[i];
            j->row_loss[i] = ((double)mx + log(sm)) - (double)lg[tgt];
        }
    }
}

static fwd_metrics model_forward_backbone(slm_model *m, act_buf *ab,
                                          const uint32_t *tokens, uint32_t B, uint32_t T,
                                          int save_for_backward) {
    fwd_metrics fm;
    memset(&fm, 0, sizeof(fm));
    const slm_model_cfg *cfg = &m->cfg;
    const float *P = m->params;
    size_t N = (size_t)B * T;
    uint32_t d = cfg->d;
    float inv_sqrt_d = 1.0f / sqrtf((float)d);

    /* 0. Resolve strictly causal UC-8b feature rows + causal UAX #29 same_word & SLM-8 span_mask */
    if (m->has_uc_lut) {
        for (uint32_t b = 0; b < B; ++b) {
            const uint32_t *seq = tokens + (size_t)b * T;
            uint32_t clause_id[2048];
            uint8_t is_anchor[2048];
            uint32_t cur_clause = 0u;
            for (uint32_t t = 0; t < T; ++t) {
                size_t idx = (size_t)b * T + t;
                bcir_uc_tok_feat tmp;
                const bcir_uc_tok_feat *rf = resolve_causal_feat(m, seq, t, &tmp);
                ab->resolved_feats[idx] = *rf;
                if (t == 0u) {
                    ab->same_word[idx] = 0u;
                    cur_clause = 0u;
                } else {
                    const bcir_uc_tok_feat *pf = &ab->resolved_feats[idx - 1u];
                    ab->same_word[idx] = (uint8_t)slm_uc_same_word_causal(pf, rf);
                    if (pf->flags & UC_F_CLAUSE_PUNCT) cur_clause++;
                }
                if (t < 2048u) {
                    clause_id[t] = cur_clause;
                    is_anchor[t] = (t == 0u || ((rf->flags & UC_F_CLAUSE_PUNCT) != 0u)) ? 1u : 0u;
                }
            }
            if (cfg->use_tree_mask) {
                uint8_t *M = ab->span_mask + (size_t)b * T * T;
                memset(M, 0, (size_t)T * T);
                for (uint32_t t = 0; t < T; ++t) {
                    uint32_t ct = (t < 2048u) ? clause_id[t] : 0u;
                    uint8_t *mt = M + (size_t)t * T;
                    for (uint32_t s = 0; s <= t; ++s) {
                        uint32_t cs = (s < 2048u) ? clause_id[s] : 0u;
                        uint8_t anc = (s < 2048u) ? is_anchor[s] : 0u;
                        if (s == 0u || cs == ct || anc) mt[s] = 1u;
                    }
                }
            }
        }
    }

    /* 1. Token Embedding + SLM-1/SLM-7 FeatureEmbedding + Frozen +-1 UCA/Confusable Codebooks */
    float g_cat = cfg->use_uc_feat ? P[m->off_uc_gates + 0u] : 0.0f;
    float g_uca = cfg->use_uc_feat ? P[m->off_uc_gates + 1u] : 0.0f;
    float g_cnf = cfg->use_uc_feat ? P[m->off_uc_gates + 2u] : 0.0f;

    for (size_t i = 0; i < N; ++i) {
        uint32_t tok = tokens[i];
        float *dst = ab->x_cur + i * d;
        memcpy(dst, P + m->off_emb + (size_t)tok * d, d * sizeof(float));
        if (cfg->use_uc_feat) {
            const bcir_uc_tok_feat *f = &ab->resolved_feats[i];
            float *cv = ab->uc_cat_vec + i * d;
            const float *egc = P + m->off_emb_gc   + (size_t)f->gc * d;
            const float *esc = P + m->off_emb_sc   + (size_t)f->script * d;
            const float *ewb = P + m->off_emb_wb   + (size_t)f->wb_first * d;
            const float *egb = P + m->off_emb_gb   + (size_t)f->gb_first * d;
            const float *eid = P + m->off_emb_idna + (size_t)f->idna_worst * d;
            const float *enl = P + m->off_emb_nlen + (size_t)f->n_scalars_bkt * d;
            for (uint32_t j = 0; j < d; ++j)
                cv[j] = egc[j] + esc[j] + ewb[j] + egb[j] + eid[j] + enl[j];
            uint16_t pb = f->prop_bits;
            for (uint32_t b = 0; b < UC_N_PROPS; ++b) {
                if ((pb >> b) & 1u) {
                    const float *wp = P + m->off_w_prop + (size_t)b * d;
                    for (uint32_t j = 0; j < d; ++j) cv[j] += wp[j];
                }
            }
            for (uint32_t j = 0; j < d; ++j) {
                float uca_v = slm_frozen_code_val(f->uca_l1_code, j, inv_sqrt_d);
                float cnf_v = slm_frozen_code_val(f->skel_l1_code, j, inv_sqrt_d);
                dst[j] += g_cat * cv[j] + g_uca * uca_v + g_cnf * cnf_v;
            }
        }
    }

    /* 2. SLM-9 Bottom-Up Causal Recursive Word-Span Composition:
     *    h_node[t] = tanh(W_L h_node[t-1]*same_word[t] + W_R h_emb[t] + b)
     *    x_cur[t]  = h_emb[t] + g_rec * h_node[t] */
    if (cfg->use_rec_comp) {
        memcpy(ab->h_emb, ab->x_cur, N * d * sizeof(float));
        float *wr_h = (float *)malloc(N * d * sizeof(float));
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, d, 1.0f, ab->h_emb, P + m->off_rec_wr, 0.0f, wr_h);
        const float *wl = P + m->off_rec_wl;
        const float *rb = P + m->off_rec_b;
        float g_rec = P[m->off_rec_g];
        float tmp_l[512];
        for (uint32_t b = 0; b < B; ++b) {
            for (uint32_t t = 0; t < T; ++t) {
                size_t idx = (size_t)b * T + t;
                const float *wr_t = wr_h + idx * d;
                float *hn = ab->h_rec_node + idx * d;
                if (ab->same_word[idx]) {
                    const float *hp = ab->h_rec_node + (idx - 1u) * d;
                    for (uint32_t r = 0; r < d; ++r) {
                        const float *wlr = wl + (size_t)r * d;
                        float acc = 0.0f;
                        for (uint32_t c = 0; c < d; ++c) acc += wlr[c] * hp[c];
                        tmp_l[r] = acc;
                    }
                    for (uint32_t j = 0; j < d; ++j) hn[j] = tanhf(tmp_l[j] + wr_t[j] + rb[j]);
                } else {
                    for (uint32_t j = 0; j < d; ++j) hn[j] = tanhf(wr_t[j] + rb[j]);
                }
                float *xo = ab->x_cur + idx * d;
                for (uint32_t j = 0; j < d; ++j) xo[j] = ab->h_emb[idx * d + j] + g_rec * hn[j];
            }
        }
        free(wr_h);
    }

    if (cfg->use_mhc) memcpy(ab->x_s1, ab->x_cur, N * d * sizeof(float));

    /* 3. Transformer / Arch-7d Layer Stack */
    for (uint32_t l = 0; l < cfg->layers; ++l) {
        slm_layer_cache *c = &ab->lc[l];
        const slm_layer_off *lo = &m->lo[l];
        memcpy(c->x_in, ab->x_cur, N * d * sizeof(float));

        const float *x_for_norm1 = ab->x_cur;
        if (cfg->use_mhc) {
            memcpy(c->x_in_s1, ab->x_s1, N * d * sizeof(float));
            float p1 = sigm_f(P[lo->mhc_logit + 0u]), q1 = 1.0f - p1;
            for (size_t i = 0; i < N * d; ++i) {
                float a = ab->x_cur[i], b = ab->x_s1[i];
                c->x_mix_in[i] = p1 * a + q1 * b;
                c->h_mid_s1[i] = q1 * a + p1 * b;
            }
            x_for_norm1 = c->x_mix_in;
        }
        bcir_asm_avx2_rmsnorm_fwd_pool(m->pool, N, d, cfg->rms_eps, x_for_norm1, P + lo->norm1, c->xn);
        slm_mixer_forward(m, l, c, c->xn, ab->span_mask, ab->mix_out, B, T, save_for_backward);
        for (size_t i = 0; i < N * d; ++i) c->h_mid[i] = x_for_norm1[i] + ab->mix_out[i];

        const float *x_for_norm2 = c->h_mid;
        if (cfg->use_mhc) {
            float p2 = sigm_f(P[lo->mhc_logit + 1u]), q2 = 1.0f - p2;
            for (size_t i = 0; i < N * d; ++i) {
                float a = c->h_mid[i], b = c->h_mid_s1[i];
                ab->x_cur[i] = p2 * a + q2 * b;
                ab->x_s1[i]  = q2 * a + p2 * b;
            }
            x_for_norm2 = ab->x_cur;
        }
        bcir_asm_avx2_rmsnorm_fwd_pool(m->pool, N, d, cfg->rms_eps, x_for_norm2, P + lo->norm2, c->fn);
        bcir_asm_avx2_fused_swiglu_proj_fwd_pool(m->pool, N, d, cfg->ff, c->fn,
            P + lo->w_gate, P + lo->w_up, c->ff_gate, c->ff_up, c->ff_hid);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, d, cfg->ff, 1.0f, c->ff_hid, P + lo->w_down, 0.0f, ab->ff_out);

        for (size_t i = 0; i < N * d; ++i) ab->x_cur[i] = x_for_norm2[i] + ab->ff_out[i];
    }

    if (cfg->use_mhc) {
        for (size_t i = 0; i < N * d; ++i) ab->final_x[i] = 0.5f * (ab->x_cur[i] + ab->x_s1[i]);
    } else {
        memcpy(ab->final_x, ab->x_cur, N * d * sizeof(float));
    }
    double ss_f = 0.0;
    for (size_t i = 0; i < N * d; ++i) ss_f += (double)ab->final_x[i] * (double)ab->final_x[i];
    fm.final_rms = sqrt(ss_f / (double)(N * d));

    bcir_asm_avx2_rmsnorm_fwd_pool(m->pool, N, d, cfg->rms_eps, ab->final_x, P + m->off_final_n, ab->final_xn);
    return fm;
}

static void model_backward_from_final_xn(slm_model *m, act_buf *ab,
                                         const uint32_t *tokens, uint32_t B, uint32_t T,
                                         const float *df_xn_in, int zero_grads) {
    const slm_model_cfg *cfg = &m->cfg;
    const float *P = m->params;
    float *G = m->grads;
    size_t N = (size_t)B * T;
    uint32_t d = cfg->d;
    float inv_sqrt_d = 1.0f / sqrtf((float)d);
    float g_cat = cfg->use_uc_feat ? P[m->off_uc_gates + 0u] : 0.0f;

    if (zero_grads) memset(G, 0, m->n_params * sizeof(float));

    float *dx_cur = (float *)calloc(N * d, 4u);
    float *dx_s1  = cfg->use_mhc ? (float *)calloc(N * d, 4u) : NULL;
    float *df_x   = (float *)calloc(N * d, 4u);
    slm_rms_bwd_exact(ab->final_x, P + m->off_final_n, df_xn_in, df_x, G + m->off_final_n, N, d, cfg->rms_eps);

    if (cfg->use_mhc) {
        for (size_t i = 0; i < N * d; ++i) { dx_cur[i] = 0.5f * df_x[i]; dx_s1[i] = 0.5f * df_x[i]; }
    } else {
        memcpy(dx_cur, df_x, N * d * 4u);
    }
    free(df_x);

    for (int l = (int)cfg->layers - 1; l >= 0; --l) {
        const slm_layer_cache *c = &ab->lc[l];
        const slm_layer_off *lo = &m->lo[l];

        float *dfn  = (float *)calloc(N * d, 4u);
        float *dhid = (float *)malloc(N * cfg->ff * 4u);
        float *dg   = (float *)malloc(N * cfg->ff * 4u);
        float *du   = (float *)malloc(N * cfg->ff * 4u);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, cfg->ff, d, 1.0f, dx_cur, P + lo->w_down, 0.0f, dhid);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, d, cfg->ff, N, 1.0f, dx_cur, c->ff_hid, 1.0f, G + lo->w_down);
        bcir_asm_avx2_swiglu_bwd_pool(m->pool, N * cfg->ff, c->ff_gate, c->ff_up, dhid, dg, du);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, cfg->ff, 1.0f, dg, P + lo->w_gate, 1.0f, dfn);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, cfg->ff, d, N, 1.0f, dg, c->fn, 1.0f, G + lo->w_gate);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, cfg->ff, 1.0f, du, P + lo->w_up, 1.0f, dfn);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, cfg->ff, d, N, 1.0f, du, c->fn, 1.0f, G + lo->w_up);
        free(dhid); free(dg); free(du);

        float *dh_mid = (float *)calloc(N * d, 4u);
        float *dh_s1  = cfg->use_mhc ? (float *)calloc(N * d, 4u) : NULL;
        if (cfg->use_mhc) {
            float p2 = sigm_f(P[lo->mhc_logit + 1u]), q2 = 1.0f - p2;
            float *x_pre_ff = (float *)malloc(N * d * 4u);
            for (size_t i = 0; i < N * d; ++i) x_pre_ff[i] = p2 * c->h_mid[i] + q2 * c->h_mid_s1[i];
            float *dx_pre = (float *)malloc(N * d * 4u);
            memcpy(dx_pre, dx_cur, N * d * 4u);
            slm_rms_bwd_exact(x_pre_ff, P + lo->norm2, dfn, dx_pre, G + lo->norm2, N, d, cfg->rms_eps);
            free(x_pre_ff);
            double dp2 = 0.0;
            for (size_t i = 0; i < N * d; ++i) {
                float g0 = dx_pre[i], g1 = dx_s1[i];
                dh_mid[i] = p2 * g0 + q2 * g1;
                dh_s1[i]  = q2 * g0 + p2 * g1;
                dp2 += (double)g0 * (double)(c->h_mid[i] - c->h_mid_s1[i])
                     + (double)g1 * (double)(c->h_mid_s1[i] - c->h_mid[i]);
            }
            G[lo->mhc_logit + 1u] += (float)(dp2 * (double)p2 * (1.0 - (double)p2));
            free(dx_pre);
        } else {
            memcpy(dh_mid, dx_cur, N * d * 4u);
            slm_rms_bwd_exact(c->h_mid, P + lo->norm2, dfn, dh_mid, G + lo->norm2, N, d, cfg->rms_eps);
        }
        free(dfn);

        float *dxn = (float *)calloc(N * d, 4u);
        slm_mixer_backward(m, (uint32_t)l, c, ab->span_mask, dh_mid, dxn, B, T);
        if (cfg->use_mhc) {
            float *dx_mix = (float *)malloc(N * d * 4u);
            memcpy(dx_mix, dh_mid, N * d * 4u);
            slm_rms_bwd_exact(c->x_mix_in, P + lo->norm1, dxn, dx_mix, G + lo->norm1, N, d, cfg->rms_eps);
            float p1 = sigm_f(P[lo->mhc_logit + 0u]), q1 = 1.0f - p1;
            double dp1 = 0.0;
            for (size_t i = 0; i < N * d; ++i) {
                float g0 = dx_mix[i], g1 = dh_s1[i];
                dx_cur[i] = p1 * g0 + q1 * g1;
                dx_s1[i]  = q1 * g0 + p1 * g1;
                dp1 += (double)g0 * (double)(c->x_in[i] - c->x_in_s1[i])
                     + (double)g1 * (double)(c->x_in_s1[i] - c->x_in[i]);
            }
            G[lo->mhc_logit + 0u] += (float)(dp1 * (double)p1 * (1.0 - (double)p1));
            free(dx_mix); free(dh_s1);
        } else {
            memcpy(dx_cur, dh_mid, N * d * 4u);
            slm_rms_bwd_exact(c->x_in, P + lo->norm1, dxn, dx_cur, G + lo->norm1, N, d, cfg->rms_eps);
        }
        free(dxn); free(dh_mid);
    }

    if (cfg->use_mhc) {
        for (size_t i = 0; i < N * d; ++i) dx_cur[i] += dx_s1[i];
        free(dx_s1);
    }

    /* Backward through SLM-9 Recursive Word-Span Composition (exact BPTT per word span!) */
    if (cfg->use_rec_comp) {
        float g_rec = P[m->off_rec_g];
        const float *wl = P + m->off_rec_wl;
        float *dz_all = (float *)calloc(N * d, 4u);
        float *hp_all = (float *)calloc(N * d, 4u);
        double dg_rec = 0.0;
        double db_acc[512]; memset(db_acc, 0, d * sizeof(double));
        float dh_carry[512];

        for (uint32_t b = 0; b < B; ++b) {
            memset(dh_carry, 0, d * sizeof(float));
            for (int t = (int)T - 1; t >= 0; --t) {
                size_t idx = (size_t)b * T + (size_t)t;
                const float *dy = dx_cur + idx * d;
                const float *hn = ab->h_rec_node + idx * d;
                float *dz = dz_all + idx * d;
                for (uint32_t j = 0; j < d; ++j) {
                    dg_rec += (double)dy[j] * (double)hn[j];
                    float dh = g_rec * dy[j] + dh_carry[j];
                    float dt = dh * (1.0f - hn[j] * hn[j]);
                    dz[j] = dt;
                    db_acc[j] += (double)dt;
                }
                if (ab->same_word[idx]) {
                    memcpy(hp_all + idx * d, ab->h_rec_node + (idx - 1u) * d, d * sizeof(float));
                    for (uint32_t c = 0; c < d; ++c) {
                        double acc = 0.0;
                        for (uint32_t r = 0; r < d; ++r) acc += (double)wl[(size_t)r * d + c] * (double)dz[r];
                        dh_carry[c] = (float)acc;
                    }
                } else {
                    memset(dh_carry, 0, d * sizeof(float));
                }
            }
        }
        G[m->off_rec_g] += (float)dg_rec;
        for (uint32_t j = 0; j < d; ++j) G[m->off_rec_b + j] += (float)db_acc[j];
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, d, d, N, 1.0f, dz_all, hp_all, 1.0f, G + m->off_rec_wl);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, d, d, N, 1.0f, dz_all, ab->h_emb, 1.0f, G + m->off_rec_wr);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, d, 1.0f, dz_all, P + m->off_rec_wr, 1.0f, dx_cur);
        free(dz_all); free(hp_all);
    }

    /* Backward through Token Embedding + SLM-1/SLM-7 FeatureEmbedding & Frozen Code Gates */
    double dg_cat = 0.0, dg_uca = 0.0, dg_cnf = 0.0;
    for (size_t i = 0; i < N; ++i) {
        uint32_t tok = tokens[i];
        const float *dy = dx_cur + i * d;
        float *ge = G + m->off_emb + (size_t)tok * d;
        for (uint32_t j = 0; j < d; ++j) ge[j] += dy[j];

        if (cfg->use_uc_feat) {
            const bcir_uc_tok_feat *f = &ab->resolved_feats[i];
            const float *cv = ab->uc_cat_vec + i * d;
            float *ggc = G + m->off_emb_gc   + (size_t)f->gc * d;
            float *gsc = G + m->off_emb_sc   + (size_t)f->script * d;
            float *gwb = G + m->off_emb_wb   + (size_t)f->wb_first * d;
            float *ggb = G + m->off_emb_gb   + (size_t)f->gb_first * d;
            float *gid = G + m->off_emb_idna + (size_t)f->idna_worst * d;
            float *gnl = G + m->off_emb_nlen + (size_t)f->n_scalars_bkt * d;
            for (uint32_t j = 0; j < d; ++j) {
                float d_j = dy[j];
                dg_cat += (double)d_j * (double)cv[j];
                dg_uca += (double)d_j * (double)slm_frozen_code_val(f->uca_l1_code, j, inv_sqrt_d);
                dg_cnf += (double)d_j * (double)slm_frozen_code_val(f->skel_l1_code, j, inv_sqrt_d);
                float g_c = g_cat * d_j;
                ggc[j] += g_c; gsc[j] += g_c; gwb[j] += g_c;
                ggb[j] += g_c; gid[j] += g_c; gnl[j] += g_c;
            }
            uint16_t pb = f->prop_bits;
            for (uint32_t b = 0; b < UC_N_PROPS; ++b) {
                if ((pb >> b) & 1u) {
                    float *gwp = G + m->off_w_prop + (size_t)b * d;
                    for (uint32_t j = 0; j < d; ++j) gwp[j] += g_cat * dy[j];
                }
            }
        }
    }
    if (cfg->use_uc_feat) {
        G[m->off_uc_gates + 0u] += (float)dg_cat;
        G[m->off_uc_gates + 1u] += (float)dg_uca;
        G[m->off_uc_gates + 2u] += (float)dg_cnf;
    }

    free(dx_cur);
}

static fwd_metrics model_forward_backward(slm_model *m, act_buf *ab,
                                          const uint32_t *tokens, const uint32_t *targets,
                                          const uint8_t *loss_mask, uint32_t B, uint32_t T,
                                          int do_backward, int include_aux_loss,
                                          float *out_logits_opt) {
    fwd_metrics fm = model_forward_backbone(m, ab, tokens, B, T, do_backward);
    const slm_model_cfg *cfg = &m->cfg;
    const float *P = m->params;
    float *G = m->grads;
    size_t N = (size_t)B * T;
    uint32_t d = cfg->d, V = cfg->vocab;

    /* 4. Tied LM Head + Exact Causal Cross-Entropy */
    if (!targets && !out_logits_opt) return fm;
    float *logits = out_logits_opt ? out_logits_opt : (float *)malloc(N * V * sizeof(float));
    bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, V, d, 1.0f, ab->final_xn, P + m->off_emb, 0.0f, logits);
    if (!targets) {
        if (!out_logits_opt) free(logits);
        return fm;
    }

    size_t n_valid = 0;
    for (size_t i = 0; i < N; ++i) if (!loss_mask || loss_mask[i]) n_valid++;
    double inv_valid = n_valid > 0u ? (1.0 / (double)n_valid) : 0.0;

    float *dlogits = do_backward ? (float *)calloc(N * V, sizeof(float)) : NULL;
    double *row_loss = (double *)calloc(N, sizeof(double));
    ce_job cj = { logits, targets, loss_mask, dlogits, row_loss, N, V, inv_valid, do_backward };
    size_t n_ce_tasks = (N + 15u) / 16u;
    bcir_tensor_pool_run(m->pool, ce_row_task, &cj, n_ce_tasks);
    double lm_loss = 0.0;
    for (size_t i = 0; i < N; ++i) lm_loss += row_loss[i];
    free(row_loss);
    lm_loss *= inv_valid;
    fm.lm_loss = lm_loss;
    if (!out_logits_opt) free(logits);

    /* 5. SLM-7 Tabular Pre-Alignment UCD Auxiliary Head (next-token gc, new_word, uca_bucket) */
    float *daux = NULL;
    if (cfg->use_uc_aux && m->has_uc_lut && (include_aux_loss || !do_backward)) {
        float *alog = (float *)malloc(N * UC_AUX_DIM * sizeof(float));
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, N, UC_AUX_DIM, d, 1.0f, ab->final_xn, P + m->off_w_aux, 0.0f, alog);
        if (do_backward && include_aux_loss) daux = (float *)calloc(N * UC_AUX_DIM, sizeof(float));

        double aux_l = 0.0;
        size_t hit_gc = 0, hit_wb = 0, hit_uca = 0;
        double w_term = (double)cfg->aux_weight * inv_valid / 3.0;
        for (size_t i = 0; i < N; ++i) {
            if (loss_mask && !loss_mask[i]) continue;
            uint32_t tgt_tok = targets[i];
            const bcir_uc_tok_feat *tf = NULL;
            const bcir_uc_tok_feat *cf = NULL;
            bcir_uc_tok_feat aux_cf_tmp;
            if (m->has_aux_lut) {
                uint32_t bi = (uint32_t)(i / T), ti = (uint32_t)(i % T);
                tf = &m->aux_lut[tgt_tok];
                cf = resolve_causal_feat_from_lut(m->aux_lut, m->cfg.vocab, 0u, 0u, tokens + (size_t)bi * T, ti, &aux_cf_tmp);
            } else {
                tf = &m->uc_lut[tgt_tok];
                cf = &ab->resolved_feats[i];
            }
            uint32_t y_gc  = tf->gc < UC_N_GC ? tf->gc : 30u;
            uint32_t y_wb  = slm_uc_same_word_causal(cf, tf) ? 0u : 1u; /* 1 = new word boundary */
            uint32_t y_uca = tf->uca_bucket < UC_N_UCA_BKT ? tf->uca_bucket : 0u;

            const float *al = alog + i * UC_AUX_DIM;
            uint32_t offs[3] = { 0u, UC_N_GC, UC_N_GC + 2u };
            uint32_t dims[3] = { UC_N_GC, 2u, UC_N_UCA_BKT };
            uint32_t ys[3]   = { y_gc, y_wb, y_uca };
            for (int k = 0; k < 3; ++k) {
                const float *sl = al + offs[k];
                uint32_t C = dims[k], y = ys[k];
                float mx = sl[0]; uint32_t argm = 0u;
                for (uint32_t c = 1u; c < C; ++c) if (sl[c] > mx) { mx = sl[c]; argm = c; }
                if (argm == y) {
                    if (k == 0) hit_gc++; else if (k == 1) hit_wb++; else hit_uca++;
                }
                double sm = 0.0;
                for (uint32_t c = 0; c < C; ++c) sm += exp((double)sl[c] - (double)mx);
                double lse = (double)mx + log(sm);
                aux_l += (lse - (double)sl[y]) / 3.0;
                if (daux) {
                    float *dal = daux + i * UC_AUX_DIM + offs[k];
                    for (uint32_t c = 0; c < C; ++c) {
                        double pr = exp((double)sl[c] - lse);
                        if (c == y) pr -= 1.0;
                        dal[c] = (float)(pr * w_term);
                    }
                }
            }
        }
        fm.aux_loss = aux_l * inv_valid;
        fm.aux_gc_acc  = (double)hit_gc  * inv_valid;
        fm.aux_wb_acc  = (double)hit_wb  * inv_valid;
        fm.aux_uca_acc = (double)hit_uca * inv_valid;
        free(alog);
    }
    fm.total_loss = fm.lm_loss + (include_aux_loss ? (double)cfg->aux_weight * fm.aux_loss : 0.0);

    if (!do_backward) return fm;

    /* 6. Exact Analytical Reverse-Mode AD Backward */
    memset(G, 0, m->n_params * sizeof(float));
    float *df_xn  = (float *)calloc(N * d, 4u);

    bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, V, 1.0f, dlogits, P + m->off_emb, 0.0f, df_xn);
    bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, V, d, N, 1.0f, dlogits, ab->final_xn, 1.0f, G + m->off_emb);
    free(dlogits);

    if (daux) {
        bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, N, d, UC_AUX_DIM, 1.0f, daux, P + m->off_w_aux, 1.0f, df_xn);
        bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, UC_AUX_DIM, d, N, 1.0f, daux, ab->final_xn, 1.0f, G + m->off_w_aux);
        free(daux);
    }

    model_backward_from_final_xn(m, ab, tokens, B, T, df_xn, 0);
    free(df_xn);
    return fm;
}

/* ============================================================================
 * Track 1B SLM-5 Relational-Gram + Cross-Gram + InfoNCE Forward & Backward
 * Matches BCIR `relational_gram_loss` (bcir/hosted/training/providers.py) in
 * FP64 with exact analytical gradients through L2-norm, projection W, mean/last
 * causal pooling, and (when bwd_backbone!=0) the entire C11 transformer/hybrid.
 * ============================================================================ */
typedef struct {
    double gram_loss;
    double xgram_loss;
    double nce_loss;
    double total_loss;
    double mean_abs_off_diag;
    double mean_pos_cos;
} distill_metrics;

static distill_metrics slm5_distill_fwd_bwd(
    slm_model *m, act_buf *ab,
    const uint32_t *tokens, const uint32_t *item_lens,
    const float *teacher_unit, /* [B, D] pre-L2-normalized unit rows */
    const float *W, float *dW, /* [D, d] row-major projection + optional grad */
    uint32_t B, uint32_t max_T, uint32_t D,
    int pool_mean, int do_backward, int bwd_backbone,
    double w_gram, double w_xgram, double w_nce, double tau) {
    distill_metrics dm;
    memset(&dm, 0, sizeof(dm));
    uint32_t d = m->cfg.d;

    model_forward_backbone(m, ab, tokens, B, max_T, (do_backward && bwd_backbone) ? 1 : 0);

    float *H = (float *)calloc((size_t)B * d, sizeof(float));
    for (uint32_t b = 0; b < B; ++b) {
        uint32_t L = item_lens[b];
        if (L == 0u) L = 1u;
        if (L > max_T) L = max_T;
        float *hb = H + (size_t)b * d;
        if (pool_mean) {
            double inv_L = 1.0 / (double)L;
            double acc[512];
            for (uint32_t j = 0; j < d; ++j) acc[j] = 0.0;
            for (uint32_t t = 0; t < L; ++t) {
                const float *src = ab->final_xn + ((size_t)b * max_T + t) * d;
                for (uint32_t j = 0; j < d; ++j) acc[j] += (double)src[j];
            }
            for (uint32_t j = 0; j < d; ++j) hb[j] = (float)(acc[j] * inv_L);
        } else {
            const float *src = ab->final_xn + ((size_t)b * max_T + (L - 1u)) * d;
            memcpy(hb, src, d * sizeof(float));
        }
    }

    /* Z = H @ W^T ([B, D]) */
    float *Z = (float *)malloc((size_t)B * D * sizeof(float));
    bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, B, D, d, 1.0f, H, W, 0.0f, Z);

    /* Exact FP64 unit normalization E[b] = Z[b] / sqrt(||Z[b]||^2 + eps) */
    const double norm_eps = 1e-12;
    double *E = (double *)malloc((size_t)B * D * sizeof(double));
    double *R = (double *)malloc((size_t)B * sizeof(double));
    for (uint32_t b = 0; b < B; ++b) {
        const float *zb = Z + (size_t)b * D;
        double *eb = E + (size_t)b * D;
        double ss = norm_eps;
        for (uint32_t k = 0; k < D; ++k) ss += (double)zb[k] * (double)zb[k];
        double r = sqrt(ss);
        R[b] = r;
        double inv_r = 1.0 / r;
        for (uint32_t k = 0; k < D; ++k) eb[k] = (double)zb[k] * inv_r;
    }

    /* Compute Gram matrices Gs = E E^T, Gt = V V^T, Cross C = E V^T in FP64 */
    double *Gs = (double *)malloc((size_t)B * B * sizeof(double));
    double *Gt = (double *)malloc((size_t)B * B * sizeof(double));
    double *C  = (double *)malloc((size_t)B * B * sizeof(double));
    double off_abs_sum = 0.0, pos_cos_sum = 0.0;
    for (uint32_t i = 0; i < B; ++i) {
        const double *ei = E + (size_t)i * D;
        const float *vi = teacher_unit + (size_t)i * D;
        for (uint32_t j = 0; j < B; ++j) {
            const double *ej = E + (size_t)j * D;
            const float *vj = teacher_unit + (size_t)j * D;
            double gs = 0.0, gt = 0.0, cs = 0.0;
            for (uint32_t k = 0; k < D; ++k) {
                gs += ei[k] * ej[k];
                gt += (double)vi[k] * (double)vj[k];
                cs += ei[k] * (double)vj[k];
            }
            Gs[(size_t)i * B + j] = gs;
            Gt[(size_t)i * B + j] = gt;
            C[(size_t)i * B + j]  = cs;
            if (i != j) off_abs_sum += fabs(gs);
            if (i == j) pos_cos_sum += cs;
        }
    }
    dm.mean_abs_off_diag = (B > 1u) ? (off_abs_sum / (double)((size_t)B * (B - 1u))) : 0.0;
    dm.mean_pos_cos = B > 0u ? (pos_cos_sum / (double)B) : 0.0;

    double inv_B2 = 1.0 / ((double)B * (double)B);
    double l_gram = 0.0, l_xgram = 0.0, l_nce = 0.0;
    for (size_t idx = 0; idx < (size_t)B * B; ++idx) {
        double dg = Gs[idx] - Gt[idx];
        double dx = C[idx]  - Gt[idx];
        l_gram  += dg * dg;
        l_xgram += dx * dx;
    }
    l_gram  *= inv_B2;
    l_xgram *= inv_B2;

    double *P_nce = (double *)malloc((size_t)B * B * sizeof(double));
    double inv_tau = (tau > 1e-9) ? (1.0 / tau) : 1.0;
    for (uint32_t i = 0; i < B; ++i) {
        const double *ci = C + (size_t)i * B;
        double *pi = P_nce + (size_t)i * B;
        double mx = ci[0] * inv_tau;
        for (uint32_t j = 1u; j < B; ++j) {
            double s = ci[j] * inv_tau;
            if (s > mx) mx = s;
        }
        double sm = 0.0;
        for (uint32_t j = 0; j < B; ++j) {
            double ev = exp(ci[j] * inv_tau - mx);
            pi[j] = ev;
            sm += ev;
        }
        double inv_sm = 1.0 / sm;
        for (uint32_t j = 0; j < B; ++j) pi[j] *= inv_sm;
        l_nce += -log(pi[i] > 1e-300 ? pi[i] : 1e-300);
    }
    l_nce /= (double)B;

    dm.gram_loss  = l_gram;
    dm.xgram_loss = l_xgram;
    dm.nce_loss   = l_nce;
    dm.total_loss = w_gram * l_gram + w_xgram * l_xgram + w_nce * l_nce;

    if (do_backward) {
        float *dZ = (float *)malloc((size_t)B * D * sizeof(float));
        double *ge = (double *)malloc((size_t)D * sizeof(double));
        double c_gram  = w_gram * 4.0 * inv_B2;
        double c_xgram = w_xgram * 2.0 * inv_B2;
        double c_nce   = w_nce * inv_tau / (double)B;

        for (uint32_t i = 0; i < B; ++i) {
            memset(ge, 0, (size_t)D * sizeof(double));
            for (uint32_t j = 0; j < B; ++j) {
                double wg = c_gram * (Gs[(size_t)i * B + j] - Gt[(size_t)i * B + j]);
                double wv = c_xgram * (C[(size_t)i * B + j] - Gt[(size_t)i * B + j])
                          + c_nce * (P_nce[(size_t)i * B + j] - (i == j ? 1.0 : 0.0));
                const double *ej = E + (size_t)j * D;
                const float *vj = teacher_unit + (size_t)j * D;
                if (wg != 0.0) {
                    for (uint32_t k = 0; k < D; ++k) ge[k] += wg * ej[k];
                }
                if (wv != 0.0) {
                    for (uint32_t k = 0; k < D; ++k) ge[k] += wv * (double)vj[k];
                }
            }
            /* Backward through L2 norm: dZ[i] = (ge - (ge . E[i]) * E[i]) / R[i] */
            const double *ei = E + (size_t)i * D;
            double dot = 0.0;
            for (uint32_t k = 0; k < D; ++k) dot += ge[k] * ei[k];
            double inv_r = 1.0 / R[i];
            float *dzi = dZ + (size_t)i * D;
            for (uint32_t k = 0; k < D; ++k) dzi[k] = (float)((ge[k] - dot * ei[k]) * inv_r);
        }
        free(ge);

        if (dW) {
            bcir_asm_avx2_mm_kblock_pool(m->pool, 1, 0, D, d, B, 1.0f, dZ, H, 0.0f, dW);
        }
        if (bwd_backbone) {
            float *dH = (float *)malloc((size_t)B * d * sizeof(float));
            bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 0, B, d, D, 1.0f, dZ, W, 0.0f, dH);
            float *df_xn = (float *)calloc((size_t)B * max_T * d, sizeof(float));
            for (uint32_t b = 0; b < B; ++b) {
                uint32_t L = item_lens[b];
                if (L == 0u) L = 1u;
                if (L > max_T) L = max_T;
                const float *dhb = dH + (size_t)b * d;
                if (pool_mean) {
                    float inv_L = 1.0f / (float)L;
                    for (uint32_t t = 0; t < L; ++t) {
                        float *dst = df_xn + ((size_t)b * max_T + t) * d;
                        for (uint32_t j = 0; j < d; ++j) dst[j] = dhb[j] * inv_L;
                    }
                } else {
                    float *dst = df_xn + ((size_t)b * max_T + (L - 1u)) * d;
                    memcpy(dst, dhb, d * sizeof(float));
                }
            }
            model_backward_from_final_xn(m, ab, tokens, B, max_T, df_xn, 1);
            free(df_xn);
            free(dH);
        }
        free(dZ);
    }

    free(P_nce); free(C); free(Gt); free(Gs); free(R); free(E); free(Z); free(H);
    return dm;
}

/* ============================================================================
 * AdamW & Haswell F16C Block-Scaled AdamW Optimizer Step
 * ============================================================================ */
static double adamw_step(slm_model *m, float lr, float wd, float clip_norm) {
    m->step++;
    double gsq = 0.0;
    for (size_t i = 0; i < m->n_params; ++i) gsq += (double)m->grads[i] * (double)m->grads[i];
    double gnorm = sqrt(gsq);
    float scale = (clip_norm > 0.0f && gnorm > (double)clip_norm) ? (float)((double)clip_norm / gnorm) : 1.0f;
    if (scale != 1.0f) for (size_t i = 0; i < m->n_params; ++i) m->grads[i] *= scale;

    const float b1 = 0.9f, b2 = 0.95f, eps = 1e-8f;
    float inv_bc1 = 1.0f / (1.0f - powf(b1, (float)m->step));
    float inv_bc2 = 1.0f / (1.0f - powf(b2, (float)m->step));

    if (m->cfg.use_f16c_opt) {
        bcir_asm_avx2_f16c_adamw_pool(m->pool, m->n_params, m->params, m->grads,
                                      m->m1_q, m->m1_s, m->m2_q, m->m2_s,
                                      lr, b1, b2, inv_bc1, inv_bc2, eps, wd, 1.0f);
    } else {
        for (size_t i = 0; i < m->n_params; ++i) {
            float g = m->grads[i];
            float m1v = b1 * m->m1[i] + (1.0f - b1) * g;
            float m2v = b2 * m->m2[i] + (1.0f - b2) * g * g;
            m->m1[i] = m1v; m->m2[i] = m2v;
            float mh = m1v * inv_bc1, vh = m2v * inv_bc2;
            m->params[i] -= lr * (mh / (sqrtf(vh) + eps) + wd * m->params[i]);
        }
    }
    return gnorm;
}

/* ============================================================================
 * Real Stateful B=1 Autoregressive Decoder (FP32 C / FP32 ASM / FP16 F16C ASM)
 * Exact parity with full forward (including compressed-latent MLA, UC-8b causal
 * FeatureEmbedding, SLM-8 causal span mask, and SLM-9 word-span recursion!)
 * ============================================================================ */
typedef struct {
    const slm_model *m;
    uint32_t max_T;
    int use_f16c; /* 0 = FP32 C, 1 = FP32 ASM, 2 = FP16 F16C ASM */
    uint16_t *w16;
    float **k_cache;    /* [L]: GQA [max_T, kv_dim] or MLA compressed [max_T, mla_dc] */
    float **v_cache;    /* [L]: GQA [max_T, kv_dim] or NULL for MLA! */
    float **rec_S;      /* [L]: GDN-2 [H * hd * hd] */
    float **conv_ring;  /* [L]: GDN-2 [4 * d] */
    float *h_rec_prev;  /* [d] for SLM-9 word-span recursion */
    uint32_t *hist_toks; /* [max_T] past token IDs for causal byte-fallback resolution */
    bcir_uc_tok_feat prev_feat;
    uint32_t *clause_id; /* [max_T] causal SLM-8 clause IDs */
    uint8_t *is_anchor;  /* [max_T] causal SLM-8 anchors */
    uint32_t cur_clause;
    size_t state_bytes_allocated;
    double uc_feat_time_s;
    uint64_t uc_feat_calls;
} decode_ctx;

static void decode_ctx_init(decode_ctx *dc, const slm_model *m, uint32_t max_T, int alloc_w16) {
    memset(dc, 0, sizeof(*dc));
    dc->m = m; dc->max_T = max_T;
    uint32_t L = m->cfg.layers, d = m->cfg.d, H = m->cfg.heads, hd = m->cfg.hd;
    size_t kv_dim = (size_t)m->cfg.kv_heads * hd;
    if (alloc_w16) {
        dc->w16 = (uint16_t *)malloc(m->n_params * sizeof(uint16_t));
        bcir_asm_avx2_f16c_pack_fp16(m->n_params, m->params, dc->w16);
    }
    dc->k_cache   = (float **)calloc(L, sizeof(float *));
    dc->v_cache   = (float **)calloc(L, sizeof(float *));
    dc->rec_S     = (float **)calloc(L, sizeof(float *));
    dc->conv_ring = (float **)calloc(L, sizeof(float *));
    size_t st_b = 0;
    for (uint32_t l = 0; l < L; ++l) {
        slm_mixer_kind mk = m->lo[l].mix;
        if (mk == SMIX_GATED_GQA) {
            dc->k_cache[l] = (float *)calloc((size_t)max_T * kv_dim, 4u);
            dc->v_cache[l] = (float *)calloc((size_t)max_T * kv_dim, 4u);
            st_b += 2u * (size_t)max_T * kv_dim * 4u;
        } else if (mk == SMIX_MLA) {
            dc->k_cache[l] = (float *)calloc((size_t)max_T * m->cfg.mla_dc, 4u);
            dc->v_cache[l] = NULL;
            st_b += (size_t)max_T * m->cfg.mla_dc * 4u;
        } else {
            dc->rec_S[l]     = (float *)calloc((size_t)H * hd * hd, 4u);
            dc->conv_ring[l] = (float *)calloc(4u * d, 4u);
            st_b += ((size_t)H * hd * hd + 4u * d) * 4u;
        }
    }
    if (m->cfg.use_rec_comp) {
        dc->h_rec_prev = (float *)calloc(d, 4u);
        st_b += (size_t)d * 4u;
    }
    dc->hist_toks = (uint32_t *)calloc(max_T, sizeof(uint32_t));
    dc->clause_id = (uint32_t *)calloc(max_T, sizeof(uint32_t));
    dc->is_anchor = (uint8_t *)calloc(max_T, 1u);
    dc->state_bytes_allocated = st_b;
}

static void decode_ctx_reset(decode_ctx *dc) {
    const slm_model *m = dc->m;
    uint32_t L = m->cfg.layers, d = m->cfg.d, H = m->cfg.heads, hd = m->cfg.hd;
    size_t kv_dim = (size_t)m->cfg.kv_heads * hd;
    for (uint32_t l = 0; l < L; ++l) {
        if (dc->k_cache[l]) {
            size_t kw = (m->lo[l].mix == SMIX_MLA) ? m->cfg.mla_dc : kv_dim;
            memset(dc->k_cache[l], 0, (size_t)dc->max_T * kw * 4u);
        }
        if (dc->v_cache[l]) memset(dc->v_cache[l], 0, (size_t)dc->max_T * kv_dim * 4u);
        if (dc->rec_S[l]) memset(dc->rec_S[l], 0, (size_t)H * hd * hd * 4u);
        if (dc->conv_ring[l]) memset(dc->conv_ring[l], 0, 4u * d * 4u);
    }
    if (dc->h_rec_prev) memset(dc->h_rec_prev, 0, d * 4u);
    dc->cur_clause = 0u;
    memset(&dc->prev_feat, 0, sizeof(dc->prev_feat));
}

static void decode_ctx_free(decode_ctx *dc) {
    for (uint32_t l = 0; l < dc->m->cfg.layers; ++l) {
        free(dc->k_cache[l]); free(dc->v_cache[l]);
        free(dc->rec_S[l]); free(dc->conv_ring[l]);
    }
    free(dc->k_cache); free(dc->v_cache); free(dc->rec_S); free(dc->conv_ring);
    free(dc->h_rec_prev); free(dc->hist_toks); free(dc->clause_id); free(dc->is_anchor);
    free(dc->w16);
}

static void decode_matvec(const decode_ctx *dc, size_t off, size_t M, size_t K,
                          const float *x, float *y) {
    const slm_model *m = dc->m;
    if (dc->use_f16c == 2 && dc->w16) {
        bcir_asm_avx2_f16c_gemv_pool(m->pool, M, K, dc->w16 + off, x, y);
    } else if (dc->use_f16c == 1) {
        bcir_asm_avx2_fp32_gemv_pool(m->pool, M, K, m->params + off, x, y);
    } else {
        bcir_tensor_mm_kblock_pool(m->pool, 0, 1, 1u, M, K, 1.0f, x, m->params + off, 0.0f, y);
    }
}

static void rms_1vec(const float *x, const float *g, float *y, uint32_t d, float eps) {
    double ss = 0.0;
    for (uint32_t j = 0; j < d; ++j) ss += (double)x[j] * (double)x[j];
    float inv = (float)(1.0 / sqrt(ss / (double)d + (double)eps));
    for (uint32_t j = 0; j < d; ++j) y[j] = (x[j] * inv) * g[j];
}

static void decode_step_1tok(decode_ctx *dc, uint32_t tok, uint32_t pos, float *logits_out) {
    const slm_model *m = dc->m;
    const slm_model_cfg *cfg = &m->cfg;
    const float *P = m->params;
    uint32_t d = cfg->d, H = cfg->heads, H_kv = cfg->kv_heads, hd = cfg->hd, dc_dim = cfg->mla_dc;
    size_t kv_dim = (size_t)H_kv * hd;
    float inv_sqrt_d = 1.0f / sqrtf((float)d);

    float x[512], x_s1[512], x_mix[512], xn[512], xc[512], q[512], k[512], v[512];
    float og[512], mo[512], fn[512], fg[2048], fu[2048], fh[2048], fo[512];

    dc->hist_toks[pos] = tok;
    memcpy(x, P + m->off_emb + (size_t)tok * d, d * 4u);

    bcir_uc_tok_feat cur_feat;
    memset(&cur_feat, 0, sizeof(cur_feat));
    int is_same_word = 0;
    if (m->has_uc_lut) {
        double tu0 = now_s();
        bcir_uc_tok_feat tmp;
        cur_feat = *resolve_causal_feat(m, dc->hist_toks, pos, &tmp);
        if (pos == 0u) {
            dc->cur_clause = 0u;
            is_same_word = 0;
        } else {
            is_same_word = slm_uc_same_word_causal(&dc->prev_feat, &cur_feat);
            if (dc->prev_feat.flags & UC_F_CLAUSE_PUNCT) dc->cur_clause++;
        }
        dc->clause_id[pos] = dc->cur_clause;
        dc->is_anchor[pos] = (pos == 0u || ((cur_feat.flags & UC_F_CLAUSE_PUNCT) != 0u)) ? 1u : 0u;
        dc->prev_feat = cur_feat;

        if (cfg->use_uc_feat) {
            float g_cat = P[m->off_uc_gates + 0u];
            float g_uca = P[m->off_uc_gates + 1u];
            float g_cnf = P[m->off_uc_gates + 2u];
            const float *egc = P + m->off_emb_gc   + (size_t)cur_feat.gc * d;
            const float *esc = P + m->off_emb_sc   + (size_t)cur_feat.script * d;
            const float *ewb = P + m->off_emb_wb   + (size_t)cur_feat.wb_first * d;
            const float *egb = P + m->off_emb_gb   + (size_t)cur_feat.gb_first * d;
            const float *eid = P + m->off_emb_idna + (size_t)cur_feat.idna_worst * d;
            const float *enl = P + m->off_emb_nlen + (size_t)cur_feat.n_scalars_bkt * d;
            float cv[512];
            for (uint32_t j = 0; j < d; ++j)
                cv[j] = egc[j] + esc[j] + ewb[j] + egb[j] + eid[j] + enl[j];
            for (uint32_t b = 0; b < UC_N_PROPS; ++b) {
                if ((cur_feat.prop_bits >> b) & 1u) {
                    const float *wp = P + m->off_w_prop + (size_t)b * d;
                    for (uint32_t j = 0; j < d; ++j) cv[j] += wp[j];
                }
            }
            for (uint32_t j = 0; j < d; ++j) {
                x[j] += g_cat * cv[j]
                      + g_uca * slm_frozen_code_val(cur_feat.uca_l1_code, j, inv_sqrt_d)
                      + g_cnf * slm_frozen_code_val(cur_feat.skel_l1_code, j, inv_sqrt_d);
            }
        }
        dc->uc_feat_time_s += (now_s() - tu0);
        dc->uc_feat_calls++;
    }

    if (cfg->use_rec_comp) {
        float wr_x[512], wl_p[512], hn[512];
        decode_matvec(dc, m->off_rec_wr, d, d, x, wr_x);
        const float *rb = P + m->off_rec_b;
        if (is_same_word) {
            decode_matvec(dc, m->off_rec_wl, d, d, dc->h_rec_prev, wl_p);
            for (uint32_t j = 0; j < d; ++j) hn[j] = tanhf(wl_p[j] + wr_x[j] + rb[j]);
        } else {
            for (uint32_t j = 0; j < d; ++j) hn[j] = tanhf(wr_x[j] + rb[j]);
        }
        memcpy(dc->h_rec_prev, hn, d * 4u);
        float g_rec = P[m->off_rec_g];
        for (uint32_t j = 0; j < d; ++j) x[j] += g_rec * hn[j];
    }

    if (cfg->use_mhc) memcpy(x_s1, x, d * 4u);

    for (uint32_t l = 0; l < cfg->layers; ++l) {
        const slm_layer_off *lo = &m->lo[l];
        slm_mixer_kind mk = lo->mix;
        const float *x_in = x;
        float h_s1[512];
        if (cfg->use_mhc) {
            float p1 = sigm_f(P[lo->mhc_logit + 0u]), q1 = 1.0f - p1;
            for (uint32_t j = 0; j < d; ++j) {
                x_mix[j] = p1 * x[j] + q1 * x_s1[j];
                h_s1[j]  = q1 * x[j] + p1 * x_s1[j];
            }
            x_in = x_mix;
        }
        rms_1vec(x_in, P + lo->norm1, xn, d, cfg->rms_eps);
        const float *xs = xn;
        if (mk == SMIX_GDN2) {
            float *ring = dc->conv_ring[l];
            memcpy(ring + (pos & 3u) * d, xn, d * 4u);
            for (uint32_t j = 0; j < d; ++j) {
                float acc = 0.0f;
                const float *wj = P + lo->canon_w + (size_t)j * 4u;
                for (uint32_t p = 0; p < 4u && p <= pos; ++p)
                    acc += wj[p] * ring[((pos - p) & 3u) * d + j];
                xc[j] = acc;
            }
            xs = xc;
        }

        if (mk == SMIX_GATED_GQA) {
            decode_matvec(dc, lo->wq, d, d, xs, q);
            decode_matvec(dc, lo->wk, kv_dim, d, xs, k);
            decode_matvec(dc, lo->wv, kv_dim, d, xs, v);
            for (uint32_t h = 0; h < H; ++h) rms_1vec(q + h * hd, P + lo->q_norm, q + h * hd, hd, cfg->rms_eps);
            for (uint32_t h = 0; h < H_kv; ++h) rms_1vec(k + h * hd, P + lo->k_norm, k + h * hd, hd, cfg->rms_eps);
            uint32_t half = hd / 2u;
            for (uint32_t j = 0; j < half; ++j) {
                double ang = (double)pos * pow((double)cfg->rope_base, -2.0 * (double)j / (double)hd);
                float cs = (float)cos(ang), sn = (float)sin(ang);
                for (uint32_t h = 0; h < H; ++h) {
                    float a = q[h * hd + j], b = q[h * hd + j + half];
                    q[h * hd + j] = a * cs - b * sn; q[h * hd + j + half] = a * sn + b * cs;
                }
                for (uint32_t h = 0; h < H_kv; ++h) {
                    float a = k[h * hd + j], b = k[h * hd + j + half];
                    k[h * hd + j] = a * cs - b * sn; k[h * hd + j + half] = a * sn + b * cs;
                }
            }
            memcpy(dc->k_cache[l] + (size_t)pos * kv_dim, k, kv_dim * 4u);
            memcpy(dc->v_cache[l] + (size_t)pos * kv_dim, v, kv_dim * 4u);

            int use_mask = (cfg->use_tree_mask && l < 2u);
            uint32_t cur_c = dc->clause_id[pos];
            float scale = 1.0f / sqrtf((float)hd);
            float scores[2048];
            for (uint32_t h = 0; h < H; ++h) {
                uint32_t kvh = h / (H / H_kv);
                const float *qh = q + h * hd;
                float mx = -1e30f;
                for (uint32_t s = 0; s <= pos; ++s) {
                    if (use_mask && !(s == 0u || dc->clause_id[s] == cur_c || dc->is_anchor[s])) {
                        scores[s] = -1e30f; continue;
                    }
                    const float *ks = dc->k_cache[l] + (size_t)s * kv_dim + kvh * hd;
                    float dot = 0.0f;
                    for (uint32_t j = 0; j < hd; ++j) dot += qh[j] * ks[j];
                    scores[s] = dot * scale;
                    if (scores[s] > mx) mx = scores[s];
                }
                double sm = 0.0;
                for (uint32_t s = 0; s <= pos; ++s) {
                    if (use_mask && !(s == 0u || dc->clause_id[s] == cur_c || dc->is_anchor[s])) {
                        scores[s] = 0.0f; continue;
                    }
                    scores[s] = expf(scores[s] - mx); sm += scores[s];
                }
                float invs = (float)(1.0 / sm);
                float *oh = mo + h * hd; memset(oh, 0, hd * 4u);
                for (uint32_t s = 0; s <= pos; ++s) {
                    float w = scores[s] * invs;
                    if (w == 0.0f) continue;
                    const float *vs = dc->v_cache[l] + (size_t)s * kv_dim + kvh * hd;
                    for (uint32_t j = 0; j < hd; ++j) oh[j] += w * vs[j];
                }
            }
            decode_matvec(dc, lo->wg_out, d, d, xs, og);
            for (uint32_t j = 0; j < d; ++j) mo[j] *= sigm_f(og[j]);
            decode_matvec(dc, lo->wo, d, d, mo, fo);
        } else if (mk == SMIX_MLA) {
            /* Compressed-latent MLA decode (dc.v_cache = NULL, linear W_uv absorption + 32-pos W_uk) */
            float c_raw[256], c_kv[256];
            decode_matvec(dc, lo->wq, d, d, xs, q);
            decode_matvec(dc, lo->w_dkv, dc_dim, d, xs, c_raw);
            rms_1vec(c_raw, P + lo->kv_norm, c_kv, dc_dim, cfg->rms_eps);
            memcpy(dc->k_cache[l] + (size_t)pos * dc_dim, c_kv, dc_dim * 4u);
            for (uint32_t h = 0; h < H; ++h) rms_1vec(q + h * hd, P + lo->q_norm, q + h * hd, hd, cfg->rms_eps);

            float scale = 1.0f / sqrtf((float)hd);
            float scores[16][2048];
            float mx_h[16];
            for (uint32_t h = 0; h < H; ++h) mx_h[h] = -1e30f;

            float wuk_f32_buf[512 * 256];
            const float *wuk_use = P + lo->w_uk;
            if (dc->use_f16c == 2 && dc->w16) {
                unpack_fp16_buf((size_t)d * dc_dim, dc->w16 + lo->w_uk, wuk_f32_buf);
                wuk_use = wuk_f32_buf;
            }
            float k_blk[32 * 512];
            for (uint32_t s0 = 0; s0 <= pos; s0 += 32u) {
                uint32_t chunk = (pos + 1u - s0 < 32u) ? (pos + 1u - s0) : 32u;
                const float *cs = dc->k_cache[l] + (size_t)s0 * dc_dim;
                if (dc->use_f16c == 0) {
                    bcir_tensor_mm_kblock_pool(m->pool, 0, 1, chunk, d, dc_dim, 1.0f, cs, wuk_use, 0.0f, k_blk);
                } else {
                    bcir_asm_avx2_mm_kblock_pool(m->pool, 0, 1, chunk, d, dc_dim, 1.0f, cs, wuk_use, 0.0f, k_blk);
                }
                for (uint32_t i = 0; i < chunk; ++i) {
                    uint32_t s = s0 + i;
                    float *ks_all = k_blk + (size_t)i * d;
                    for (uint32_t h = 0; h < H; ++h) {
                        float kn[64];
                        rms_1vec(ks_all + h * hd, P + lo->k_norm, kn, hd, cfg->rms_eps);
                        const float *qh = q + h * hd;
                        float dot = 0.0f;
                        for (uint32_t j = 0; j < hd; ++j) dot += qh[j] * kn[j];
                        float sc = dot * scale;
                        scores[h][s] = sc;
                        if (sc > mx_h[h]) mx_h[h] = sc;
                    }
                }
            }
            float wuv_f32_buf[512 * 256];
            const float *wuv_use = P + lo->w_uv;
            if (dc->use_f16c == 2 && dc->w16) {
                unpack_fp16_buf((size_t)d * dc_dim, dc->w16 + lo->w_uv, wuv_f32_buf);
                wuv_use = wuv_f32_buf;
            }
            for (uint32_t h = 0; h < H; ++h) {
                double sm = 0.0;
                for (uint32_t s = 0; s <= pos; ++s) { scores[h][s] = expf(scores[h][s] - mx_h[h]); sm += scores[h][s]; }
                float invs = (float)(1.0 / sm);
                float c_att[256]; memset(c_att, 0, dc_dim * 4u);
                for (uint32_t s = 0; s <= pos; ++s) {
                    float w = scores[h][s] * invs;
                    const float *cs = dc->k_cache[l] + (size_t)s * dc_dim;
                    for (uint32_t r = 0; r < dc_dim; ++r) c_att[r] += w * cs[r];
                }
                float *oh = mo + h * hd;
                const float *wuv_h = wuv_use + (size_t)h * hd * dc_dim;
                for (uint32_t j = 0; j < hd; ++j) {
                    const float *row = wuv_h + (size_t)j * dc_dim;
                    float acc = 0.0f;
                    for (uint32_t r = 0; r < dc_dim; ++r) acc += row[r] * c_att[r];
                    oh[j] = acc;
                }
            }
            decode_matvec(dc, lo->wg_out, d, d, xs, og);
            for (uint32_t j = 0; j < d; ++j) mo[j] *= sigm_f(og[j]);
            decode_matvec(dc, lo->wo, d, d, mo, fo);
        } else {
            /* GDN-2 O(1) recurrent decode */
            float ag[32], bg[32];
            decode_matvec(dc, lo->wq, d, d, xs, q);
            decode_matvec(dc, lo->wk, d, d, xs, k);
            decode_matvec(dc, lo->wv, d, d, xs, v);
            decode_matvec(dc, lo->wa, H, d, xs, ag);
            decode_matvec(dc, lo->wb, H, d, xs, bg);
            for (uint32_t h = 0; h < H; ++h) {
                ag[h] = sigm_f(ag[h] + P[lo->ba + h]);
                bg[h] = sigm_f(bg[h] + P[lo->bb + h]);
                double sq = 0.0, sk = 0.0;
                for (uint32_t j = 0; j < hd; ++j) {
                    sq += (double)q[h * hd + j] * q[h * hd + j];
                    sk += (double)k[h * hd + j] * k[h * hd + j];
                }
                float iq = (float)(1.0 / sqrt(sq + 1e-6)), ik = (float)(1.0 / sqrt(sk + 1e-6));
                for (uint32_t j = 0; j < hd; ++j) { q[h * hd + j] *= iq; k[h * hd + j] *= ik; }
                float *S = dc->rec_S[l] + (size_t)h * hd * hd;
                for (uint32_t i = 0; i < hd; ++i) {
                    float *Si = S + i * hd;
                    float ri = 0.0f;
                    for (uint32_t c = 0; c < hd; ++c) ri += Si[c] * k[h * hd + c];
                    float u = bg[h] * (v[h * hd + i] - ag[h] * ri);
                    float oi = 0.0f;
                    for (uint32_t c = 0; c < hd; ++c) {
                        Si[c] = ag[h] * Si[c] + u * k[h * hd + c];
                        oi += Si[c] * q[h * hd + c];
                    }
                    mo[h * hd + i] = oi;
                }
                rms_1vec(mo + h * hd, P + lo->o_norm, mo + h * hd, hd, cfg->rms_eps);
            }
            decode_matvec(dc, lo->wg_out, d, d, xs, og);
            for (uint32_t j = 0; j < d; ++j) mo[j] *= sigm_f(og[j]);
            decode_matvec(dc, lo->wo, d, d, mo, fo);
        }

        float h_mid[512];
        for (uint32_t j = 0; j < d; ++j) h_mid[j] = x_in[j] + fo[j];
        const float *x_f2 = h_mid;
        if (cfg->use_mhc) {
            float p2 = sigm_f(P[lo->mhc_logit + 1u]), q2 = 1.0f - p2;
            for (uint32_t j = 0; j < d; ++j) {
                x[j]    = p2 * h_mid[j] + q2 * h_s1[j];
                x_s1[j] = q2 * h_mid[j] + p2 * h_s1[j];
            }
            x_f2 = x;
        }
        rms_1vec(x_f2, P + lo->norm2, fn, d, cfg->rms_eps);
        decode_matvec(dc, lo->w_gate, cfg->ff, d, fn, fg);
        decode_matvec(dc, lo->w_up,   cfg->ff, d, fn, fu);
        for (uint32_t j = 0; j < cfg->ff; ++j) fh[j] = (fg[j] * sigm_f(fg[j])) * fu[j];
        decode_matvec(dc, lo->w_down, d, cfg->ff, fh, fo);
        for (uint32_t j = 0; j < d; ++j) x[j] = x_f2[j] + fo[j];
    }

    if (cfg->use_mhc) for (uint32_t j = 0; j < d; ++j) x[j] = 0.5f * (x[j] + x_s1[j]);
    rms_1vec(x, P + m->off_final_n, xn, d, cfg->rms_eps);
    decode_matvec(dc, m->off_emb, cfg->vocab, d, xn, logits_out);
}

/* ============================================================================
 * Mode 1: --gradcheck (Central FD + 1T==2T 0-ULP + B=1 Decode Parity, All 6 Arms)
 * ============================================================================ */
static int run_gradcheck_all(const char *uc_lut_path) {
    size_t pm1 = bcir_tensor_pool_size(1u), pm2 = bcir_tensor_pool_size(2u);
    void *m1 = malloc(pm1), *m2 = malloc(pm2);
    bcir_tensor_pool *p1 = bcir_tensor_pool_init(m1, pm1, 1u);
    bcir_tensor_pool *p2 = bcir_tensor_pool_init(m2, pm2, 2u);

    const uint32_t B = 2u, T = 8u, V = 64u, d = 32u, H = 4u, H_kv = 2u, L = 4u, ff = 64u;
    uint32_t toks[16], tgts[16];
    uint64_t trng = 0x123456789ABCDEF0ULL;
    for (int i = 0; i < 16; ++i) {
        toks[i] = (uint32_t)(4u + (rng_next(&trng) % (V - 4u)));
        tgts[i] = (uint32_t)(4u + (rng_next(&trng) % (V - 4u)));
    }
    (void)uc_lut_path;

    int all_pass = 1;
    printf("{\n  \"gradcheck\": [\n");
    for (int a = 0; a < SARM_COUNT; ++a) {
        slm_model_cfg cfg;
        memset(&cfg, 0, sizeof(cfg));
        cfg.arm = (slm_arm_id)a; cfg.vocab = V; cfg.d = d; cfg.heads = H; cfg.kv_heads = H_kv;
        cfg.hd = d / H; cfg.layers = L; cfg.ff = ff; cfg.mla_dc = d / 2u;
        cfg.batch = B; cfg.seq_len = T; cfg.use_f16c_opt = 1;
        cfg.rms_eps = 1e-5f; cfg.rope_base = 10000.0f;
        slm_apply_arm_defaults(&cfg);

        slm_model m_1t, m_2t;
        slm_model_init(&m_1t, &cfg, 77u + (uint32_t)a, p1);
        /* Scale tiny 0.02 embeddings to ~0.12 during gradcheck so RMSNorm(x_0) stays well away
         * from the 1/rms^3 curvature singularity and FP32 (lp-lm) cancellation (matches PR #240). */
        for (size_t i = 0; i < m_1t.n_embed_params; ++i) m_1t.params[i] *= 6.0f;
        slm_model_init(&m_2t, &cfg, 77u + (uint32_t)a, p2);
        memcpy(m_2t.params, m_1t.params, m_1t.n_params * sizeof(float));
        if (cfg.use_uc_feat || cfg.use_tree_mask || cfg.use_rec_comp || cfg.use_uc_aux) {
            init_synthetic_uc_lut(&m_1t, V, a == SARM_SLM_UC_SHUF);
            init_synthetic_uc_lut(&m_2t, V, a == SARM_SLM_UC_SHUF);
        }

        act_buf *ab1 = alloc_acts(&m_1t, B, T);
        act_buf *ab2 = alloc_acts(&m_2t, B, T);
        fwd_metrics f1 = model_forward_backward(&m_1t, ab1, toks, tgts, NULL, B, T, 1, 1, NULL);
        fwd_metrics f2 = model_forward_backward(&m_2t, ab2, toks, tgts, NULL, B, T, 1, 1, NULL);

        double max_1t2t = fabs(f1.total_loss - f2.total_loss);
        for (size_t i = 0; i < m_1t.n_params; ++i) {
            double df = fabs((double)m_1t.grads[i] - (double)m_2t.grads[i]);
            if (df > max_1t2t) max_1t2t = df;
        }

        /* Central finite-difference check across 72 sampled parameters (including UC gates, rec_wl/wr/g, aux, mixers) */
        const float eps = 1e-3f;
        double dot = 0.0, na = 0.0, nf = 0.0, max_rel = 0.0;
        uint64_t srng = 0xCAFEBABEULL + (uint64_t)a * 17u;
        size_t probes[96]; int np = 0;
        probes[np++] = m_1t.off_emb + 3u;
        if (cfg.use_uc_feat) {
            probes[np++] = m_1t.off_uc_gates + 0u;
            probes[np++] = m_1t.off_uc_gates + 1u;
            probes[np++] = m_1t.off_uc_gates + 2u;
            probes[np++] = m_1t.off_w_prop + 5u;
        }
        if (cfg.use_rec_comp) {
            probes[np++] = m_1t.off_rec_g;
            probes[np++] = m_1t.off_rec_b + 3u;
            probes[np++] = m_1t.off_rec_wl + 7u;
            probes[np++] = m_1t.off_rec_wr + 11u;
        }
        if (cfg.use_uc_aux) probes[np++] = m_1t.off_w_aux + 13u;
        for (uint32_t l = 0; l < L; ++l) {
            const slm_layer_off *lo = &m_1t.lo[l];
            if (cfg.use_mhc) {
                probes[np++] = lo->mhc_logit + 0u;
                probes[np++] = lo->mhc_logit + 1u;
            }
            if (lo->mix == SMIX_GDN2) {
                probes[np++] = lo->canon_w + 5u;
                probes[np++] = lo->wa + 3u;
                probes[np++] = lo->ba + 1u;
                probes[np++] = lo->wb + 3u;
                probes[np++] = lo->bb + 1u;
                probes[np++] = lo->o_norm + 2u;
            } else if (lo->mix == SMIX_MLA) {
                probes[np++] = lo->w_dkv + 3u;
                probes[np++] = lo->kv_norm + 2u;
                probes[np++] = lo->w_uk + 5u;
                probes[np++] = lo->w_uv + 7u;
            }
        }
        while (np < 72) probes[np++] = (size_t)(rng_next(&srng) % m_1t.n_params);

        for (int k = 0; k < np; ++k) {
            size_t idx = probes[k];
            float orig = m_1t.params[idx];
            m_1t.params[idx] = orig + eps;
            double lp = model_forward_backward(&m_1t, ab1, toks, tgts, NULL, B, T, 0, 1, NULL).total_loss;
            m_1t.params[idx] = orig - eps;
            double lm = model_forward_backward(&m_1t, ab1, toks, tgts, NULL, B, T, 0, 1, NULL).total_loss;
            m_1t.params[idx] = orig;
            double num = (lp - lm) / (2.0 * (double)eps);
            double ana = (double)m_1t.grads[idx];
            dot += ana * num; na += ana * ana; nf += num * num;
            double den = fabs(ana) + fabs(num) + 1e-4;
            double rel = fabs(ana - num) / den;
            if (rel > max_rel) max_rel = rel;
        }
        double cos_sim = dot / (sqrt(na) * sqrt(nf) + 1e-30);

        /* B=1 decode vs full forward parity + byte-exact state allocation check */
        float *ref_lg = (float *)malloc(T * V * sizeof(float));
        act_buf *ab_d = alloc_acts(&m_1t, 1u, T);
        model_forward_backward(&m_1t, ab_d, toks, NULL, NULL, 1u, T, 0, 0, ref_lg);
        decode_ctx dc;
        decode_ctx_init(&dc, &m_1t, T, 0);
        int state_exact = (dc.state_bytes_allocated == slm_state_bytes_at_context(&m_1t.cfg, T));
        dc.use_f16c = 1;
        decode_ctx_reset(&dc);
        float lg1[64];
        double dec_max = 0.0;
        for (uint32_t t = 0; t < T; ++t) {
            decode_step_1tok(&dc, toks[t], t, lg1);
            for (uint32_t v = 0; v < V; ++v) {
                double df = fabs((double)lg1[v] - (double)ref_lg[(size_t)t * V + v]);
                if (df > dec_max) dec_max = df;
            }
        }
        decode_ctx_free(&dc);
        free_acts(ab_d, L);
        free(ref_lg);

        int pass = (cos_sim > 0.9999 && max_1t2t == 0.0 && dec_max < 1e-4 && state_exact);
        if (!pass) all_pass = 0;
        printf("    {\"arm\":\"%s\",\"params\":%zu,\"uc_params\":%zu,\"grad_cosine\":%.8f,"
               "\"max_rel_err\":%.6f,\"det_1t_2t_diff\":%.3e,\"decode_max_diff\":%.3e,"
               "\"decode_state_exact\":%s,\"pass\":%s}%s\n",
               slm_arm_name((slm_arm_id)a), m_1t.n_params, m_1t.n_uc_params,
               cos_sim, max_rel, max_1t2t, dec_max,
               state_exact ? "true" : "false", pass ? "true" : "false",
               (a + 1 < SARM_COUNT) ? "," : "");
        free_acts(ab1, L); free_acts(ab2, L);
        slm_model_free(&m_1t); slm_model_free(&m_2t);
    }
    /* Verify partial-BPE live scalar resolution (E2 88 + 89 -> U+2209 '∉') & matched shuffled fallback! */
    int partial_bpe_ok = 1;
    if (g_has_uc_view) {
        bcir_uc_tok_feat tlut[64], slut[64];
        memset(tlut, 0, sizeof(tlut));
        memset(slut, 0, sizeof(slut));
        for (uint32_t i = 0; i < 64u; ++i) {
            tlut[i].gc = (uint8_t)(i % 30u); tlut[i].script = (uint8_t)(i % 12u);
            slut[i] = tlut[(i * 7u + 3u) % 64u];
        }
        /* Token 10 = partial BPE merge E2 88 (len=2); Token 11 = raw byte 89 (len=1) */
        tlut[10].gc = 30u; tlut[10].script = 14u; tlut[10].partial_utf8 = (2u << 24) | 0xE2u | (0x88u << 8);
        tlut[11].gc = 30u; tlut[11].script = 14u; tlut[11].partial_utf8 = (1u << 24) | 0x89u;
        slut[10].gc = 30u; slut[10].script = 14u; slut[10].partial_utf8 = tlut[10].partial_utf8;
        slut[11].gc = 30u; slut[11].script = 14u; slut[11].partial_utf8 = tlut[11].partial_utf8;
        uint32_t seq[3] = { 5u, 10u, 11u };
        bcir_uc_tok_feat sc_true, sc_shuf, sc_mid;
        const bcir_uc_tok_feat *r_mid  = resolve_causal_feat_from_lut(tlut, 64u, 0u, 0u, seq, 1u, &sc_mid);
        const bcir_uc_tok_feat *r_true = resolve_causal_feat_from_lut(tlut, 64u, 0u, 0u, seq, 2u, &sc_true);
        const bcir_uc_tok_feat *r_shuf = resolve_causal_feat_from_lut(slut, 64u, 1u, 0xCAFE1234u, seq, 2u, &sc_shuf);
        /* Causal: at t=1 (incomplete E2 88) stays fallback; at t=2 (E2 88 + 89) resolves U+2209 (Sm, Math)! */
        if (r_mid->script != 14u || r_true->lead_cp != 0x2209u || r_true->gc != 25u ||
            (r_true->prop_bits & (1u << 5)) == 0u || r_shuf->script == 14u) {
            partial_bpe_ok = 0;
            all_pass = 0;
        }
    }
    /* Track 1B Gradcheck 1: Answer-span-masked SFT loss_mask (include_aux_loss=0) on GQA & Hybrid+UC */
    printf("  ],\n  \"sft_masked_gradcheck\": [\n");
    const slm_arm_id t1b_arms[2] = { SARM_OPT_B1, SARM_HYBRID_H1_UC };
    const uint8_t sparse_mask[16] = { 0, 0, 0, 0, 1, 1, 0, 0,  0, 0, 0, 0, 0, 1, 1, 0 };
    for (int ti = 0; ti < 2; ++ti) {
        slm_arm_id a = t1b_arms[ti];
        slm_model_cfg cfg;
        memset(&cfg, 0, sizeof(cfg));
        cfg.arm = a; cfg.vocab = V; cfg.d = d; cfg.heads = H; cfg.kv_heads = H_kv;
        cfg.hd = d / H; cfg.layers = L; cfg.ff = ff; cfg.mla_dc = d / 2u;
        cfg.batch = B; cfg.seq_len = T; cfg.use_f16c_opt = 1;
        cfg.rms_eps = 1e-5f; cfg.rope_base = 10000.0f;
        slm_apply_arm_defaults(&cfg);

        slm_model m1s, m2s;
        slm_model_init(&m1s, &cfg, 177u + (uint32_t)ti, p1);
        for (size_t i = 0; i < m1s.n_embed_params; ++i) m1s.params[i] *= 6.0f;
        slm_model_init(&m2s, &cfg, 177u + (uint32_t)ti, p2);
        memcpy(m2s.params, m1s.params, m1s.n_params * sizeof(float));
        if (cfg.use_uc_feat || cfg.use_tree_mask || cfg.use_rec_comp || cfg.use_uc_aux) {
            init_synthetic_uc_lut(&m1s, V, 0);
            init_synthetic_uc_lut(&m2s, V, 0);
        }
        act_buf *ab1 = alloc_acts(&m1s, B, T);
        act_buf *ab2 = alloc_acts(&m2s, B, T);
        fwd_metrics f1 = model_forward_backward(&m1s, ab1, toks, tgts, sparse_mask, B, T, 1, 0, NULL);
        fwd_metrics f2 = model_forward_backward(&m2s, ab2, toks, tgts, sparse_mask, B, T, 1, 0, NULL);
        double max_1t2t = fabs(f1.total_loss - f2.total_loss);
        for (size_t i = 0; i < m1s.n_params; ++i) {
            double df = fabs((double)m1s.grads[i] - (double)m2s.grads[i]);
            if (df > max_1t2t) max_1t2t = df;
        }
        const float eps = 1e-3f;
        double dot = 0.0, na = 0.0, nf = 0.0;
        uint64_t srng = 0x5F712345ULL + (uint64_t)ti * 31u;
        for (int k = 0; k < 48; ++k) {
            size_t idx = (k == 0) ? (m1s.off_emb + 3u) : (size_t)(rng_next(&srng) % m1s.n_params);
            float orig = m1s.params[idx];
            m1s.params[idx] = orig + eps;
            double lp = model_forward_backward(&m1s, ab1, toks, tgts, sparse_mask, B, T, 0, 0, NULL).total_loss;
            m1s.params[idx] = orig - eps;
            double lm = model_forward_backward(&m1s, ab1, toks, tgts, sparse_mask, B, T, 0, 0, NULL).total_loss;
            m1s.params[idx] = orig;
            double num = (lp - lm) / (2.0 * (double)eps);
            double ana = (double)m1s.grads[idx];
            dot += ana * num; na += ana * ana; nf += num * num;
        }
        double cos_sim = dot / (sqrt(na) * sqrt(nf) + 1e-30);
        int pass = (cos_sim > 0.9999 && max_1t2t == 0.0);
        if (!pass) all_pass = 0;
        printf("    {\"arm\":\"%s\",\"grad_cosine\":%.8f,\"det_1t_2t_diff\":%.3e,\"pass\":%s}%s\n",
               slm_arm_name(a), cos_sim, max_1t2t, pass ? "true" : "false", (ti == 0) ? "," : "");
        free_acts(ab1, L); free_acts(ab2, L);
        slm_model_free(&m1s); slm_model_free(&m2s);
    }

    /* Track 1B Gradcheck 2: End-to-end SLM-5 Relational-Gram + Cross-Gram + InfoNCE (W + Backbone) */
    printf("  ],\n  \"slm5_distill_gradcheck\": [\n");
    const uint32_t dB = 4u, dT = 8u, dOut = 24u;
    uint32_t dtoks[32];
    const uint32_t dlens[4] = { 5u, 8u, 6u, 7u };
    float dteach[4 * 24];
    uint64_t drng = 0x51A50157ULL;
    for (uint32_t i = 0; i < dB * dT; ++i) dtoks[i] = (uint32_t)(4u + (rng_next(&drng) % (V - 4u)));
    for (uint32_t b = 0; b < dB; ++b) {
        double ss = 0.0;
        for (uint32_t k = 0; k < dOut; ++k) {
            float v = rng_normal(&drng);
            dteach[b * dOut + k] = v;
            ss += (double)v * (double)v;
        }
        double inv = 1.0 / sqrt(ss);
        for (uint32_t k = 0; k < dOut; ++k) dteach[b * dOut + k] = (float)((double)dteach[b * dOut + k] * inv);
    }
    for (int ti = 0; ti < 2; ++ti) {
        slm_arm_id a = t1b_arms[ti];
        slm_model_cfg cfg;
        memset(&cfg, 0, sizeof(cfg));
        cfg.arm = a; cfg.vocab = V; cfg.d = d; cfg.heads = H; cfg.kv_heads = H_kv;
        cfg.hd = d / H; cfg.layers = L; cfg.ff = ff; cfg.mla_dc = d / 2u;
        cfg.batch = dB; cfg.seq_len = dT; cfg.use_f16c_opt = 1;
        cfg.rms_eps = 1e-5f; cfg.rope_base = 10000.0f;
        slm_apply_arm_defaults(&cfg);

        slm_model m1d, m2d;
        slm_model_init(&m1d, &cfg, 277u + (uint32_t)ti, p1);
        for (size_t i = 0; i < m1d.n_embed_params; ++i) m1d.params[i] *= 6.0f;
        slm_model_init(&m2d, &cfg, 277u + (uint32_t)ti, p2);
        memcpy(m2d.params, m1d.params, m1d.n_params * sizeof(float));
        if (cfg.use_uc_feat || cfg.use_tree_mask || cfg.use_rec_comp || cfg.use_uc_aux) {
            init_synthetic_uc_lut(&m1d, V, 0);
            init_synthetic_uc_lut(&m2d, V, 0);
        }
        float *W = (float *)malloc((size_t)dOut * d * sizeof(float));
        float *dW1 = (float *)calloc((size_t)dOut * d, sizeof(float));
        float *dW2 = (float *)calloc((size_t)dOut * d, sizeof(float));
        uint64_t wrng = 0xD1571111ULL + (uint64_t)ti;
        for (size_t i = 0; i < (size_t)dOut * d; ++i) W[i] = rng_normal(&wrng) * 0.25f;

        act_buf *ab1 = alloc_acts(&m1d, dB, dT);
        act_buf *ab2 = alloc_acts(&m2d, dB, dT);
        distill_metrics dm1 = slm5_distill_fwd_bwd(&m1d, ab1, dtoks, dlens, dteach, W, dW1,
                                                   dB, dT, dOut, 1, 1, 1, 1.0, 1.0, 0.25, 0.1);
        distill_metrics dm2 = slm5_distill_fwd_bwd(&m2d, ab2, dtoks, dlens, dteach, W, dW2,
                                                   dB, dT, dOut, 1, 1, 1, 1.0, 1.0, 0.25, 0.1);
        double max_1t2t = fabs(dm1.total_loss - dm2.total_loss);
        for (size_t i = 0; i < (size_t)dOut * d; ++i) {
            double df = fabs((double)dW1[i] - (double)dW2[i]);
            if (df > max_1t2t) max_1t2t = df;
        }
        for (size_t i = 0; i < m1d.n_params; ++i) {
            double df = fabs((double)m1d.grads[i] - (double)m2d.grads[i]);
            if (df > max_1t2t) max_1t2t = df;
        }

        const float eps = 1e-3f;
        double w_dot = 0.0, w_na = 0.0, w_nf = 0.0;
        uint64_t srng = 0xBEEF51A5ULL + (uint64_t)ti * 19u;
        for (int k = 0; k < 24; ++k) {
            size_t idx = (size_t)(rng_next(&srng) % ((size_t)dOut * d));
            float orig = W[idx];
            W[idx] = orig + eps;
            double lp = slm5_distill_fwd_bwd(&m1d, ab1, dtoks, dlens, dteach, W, NULL,
                                             dB, dT, dOut, 1, 0, 0, 1.0, 1.0, 0.25, 0.1).total_loss;
            W[idx] = orig - eps;
            double lm = slm5_distill_fwd_bwd(&m1d, ab1, dtoks, dlens, dteach, W, NULL,
                                             dB, dT, dOut, 1, 0, 0, 1.0, 1.0, 0.25, 0.1).total_loss;
            W[idx] = orig;
            double num = (lp - lm) / (2.0 * (double)eps);
            double ana = (double)dW1[idx];
            w_dot += ana * num; w_na += ana * ana; w_nf += num * num;
        }
        double proj_cos = w_dot / (sqrt(w_na) * sqrt(w_nf) + 1e-30);

        double b_dot = 0.0, b_na = 0.0, b_nf = 0.0;
        size_t bprobes[48]; int bp = 0;
        bprobes[bp++] = m1d.off_emb + (size_t)dtoks[0] * d + 2u;
        bprobes[bp++] = m1d.off_final_n + 3u;
        if (cfg.use_uc_feat) {
            bprobes[bp++] = m1d.off_uc_gates + 0u;
            bprobes[bp++] = m1d.off_uc_gates + 1u;
            bprobes[bp++] = m1d.off_uc_gates + 2u;
        }
        while (bp < 48) bprobes[bp++] = (size_t)(rng_next(&srng) % m1d.n_params);
        for (int k = 0; k < bp; ++k) {
            size_t idx = bprobes[k];
            float orig = m1d.params[idx];
            m1d.params[idx] = orig + eps;
            double lp = slm5_distill_fwd_bwd(&m1d, ab1, dtoks, dlens, dteach, W, NULL,
                                             dB, dT, dOut, 1, 0, 0, 1.0, 1.0, 0.25, 0.1).total_loss;
            m1d.params[idx] = orig - eps;
            double lm = slm5_distill_fwd_bwd(&m1d, ab1, dtoks, dlens, dteach, W, NULL,
                                             dB, dT, dOut, 1, 0, 0, 1.0, 1.0, 0.25, 0.1).total_loss;
            m1d.params[idx] = orig;
            double num = (lp - lm) / (2.0 * (double)eps);
            double ana = (double)m1d.grads[idx];
            b_dot += ana * num; b_na += ana * ana; b_nf += num * num;
        }
        double back_cos = b_dot / (sqrt(b_na) * sqrt(b_nf) + 1e-30);
        int pass = (proj_cos > 0.9999 && back_cos > 0.9999 && max_1t2t == 0.0);
        if (!pass) all_pass = 0;
        printf("    {\"arm\":\"%s\",\"proj_grad_cosine\":%.8f,\"backbone_grad_cosine\":%.8f,"
               "\"det_1t_2t_diff\":%.3e,\"pass\":%s}%s\n",
               slm_arm_name(a), proj_cos, back_cos, max_1t2t, pass ? "true" : "false", (ti == 0) ? "," : "");
        free(W); free(dW1); free(dW2);
        free_acts(ab1, L); free_acts(ab2, L);
        slm_model_free(&m1d); slm_model_free(&m2d);
    }

    printf("  ],\n  \"partial_bpe_live_resolve_checked\": %s,\n  \"partial_bpe_live_resolve_pass\": %s,\n  \"all_pass\": %s\n}\n",
           g_has_uc_view ? "true" : "false", partial_bpe_ok ? "true" : "false", all_pass ? "true" : "false");
    bcir_tensor_pool_stop(p1); bcir_tensor_pool_stop(p2);
    free(m1); free(m2);
    return all_pass ? 0 : 1;
}

/* ============================================================================
 * Mode 2: --mode r0 (Unseen Associative Recall + Zero-Shot Unicode Transfer!)
 * ============================================================================ */
static void make_r0_recall_batch(uint64_t *rng, uint32_t B, uint32_t T, int task_type,
                                 uint32_t *toks, uint32_t *tgts, uint8_t *mask) {
    /* Purely unseen random KV episodes using real ASCII byte token IDs (4 + byte):
     *   keys   = 'a'..'p' (16 Ll), values = 'A'..'P' (16 Lu), filler = '0'..'7' (8 Nd),
     *   sep = '=', query = '>', pad = ' ' (none trigger UC_F_CLAUSE_PUNCT!) */
    const uint32_t TOK_SEP = 4u + (uint32_t)'=';
    const uint32_t TOK_Q   = 4u + (uint32_t)'>';
    const uint32_t TOK_PAD = 4u + (uint32_t)' ';
    memset(mask, 0, (size_t)B * T);
    for (uint32_t b = 0; b < B; ++b) {
        uint32_t *tk = toks + (size_t)b * T;
        uint32_t *tg = tgts + (size_t)b * T;
        uint8_t  *mk = mask + (size_t)b * T;
        for (uint32_t t = 0; t < T; ++t) { tk[t] = TOK_PAD; tg[t] = TOK_PAD; }

        uint32_t np = (task_type == 0) ? 1u : (task_type == 1) ? 4u : (task_type == 2) ? 2u : 8u;
        uint32_t keys[16], vals[16];
        for (uint32_t i = 0; i < np; ++i) {
            uint32_t k;
            for (;;) {
                k = 4u + (uint32_t)'a' + (uint32_t)(rng_next(rng) % 16u);
                int dup = 0;
                for (uint32_t j = 0; j < i; ++j) if (keys[j] == k) dup = 1;
                if (!dup) break;
            }
            keys[i] = k;
            vals[i] = 4u + (uint32_t)'A' + (uint32_t)(rng_next(rng) % 16u);
        }
        uint32_t pos = 0;
        for (uint32_t i = 0; i < np && pos + 3u < T; ++i) {
            tk[pos++] = keys[i]; tk[pos++] = TOK_SEP; tk[pos++] = vals[i];
        }
        if (task_type == 2 && pos + 3u < T) {
            uint32_t nv = 4u + (uint32_t)'A' + (uint32_t)(rng_next(rng) % 16u);
            if (nv == vals[0]) nv = 4u + (uint32_t)'A' + ((nv - (4u + (uint32_t)'A') + 1u) % 16u);
            vals[0] = nv;
            tk[pos++] = keys[0]; tk[pos++] = TOK_SEP; tk[pos++] = nv;
        }
        uint32_t q_count = (task_type == 3) ? 4u : 1u;
        uint32_t fill_end = T - (3u * q_count + 1u);
        while (pos < fill_end) tk[pos++] = 4u + (uint32_t)'0' + (uint32_t)(rng_next(rng) % 8u);
        for (uint32_t q = 0; q < q_count && pos + 2u < T; ++q) {
            uint32_t qi = (task_type == 2) ? 0u : (uint32_t)(rng_next(rng) % np);
            tk[pos] = TOK_Q; tk[pos + 1u] = keys[qi];
            tg[pos + 1u] = vals[qi]; mk[pos + 1u] = 1u;
            tk[pos + 2u] = vals[qi];
            pos += 3u;
        }
        for (uint32_t t = 0; t + 1u < T; ++t) if (!mk[t]) tg[t] = tk[t + 1u];
    }
}

/* Zero-Shot Unicode Transfer Probe (tests SLM_ROADMAP §0 directly!):
 * Classifies 4 semantic structural classes (0=group a-m, 1=group n-z, 2=Math/Op, 3=Digit)
 * Trained ONLY on clean ASCII base tokens [SPACE, tok, ':', label];
 * Evaluated ZERO-SHOT on unseen tokens NEVER seen during training:
 *   - Diacritic/Case variants (exact same UC-8b UCA L1 weight, 1-tok LUT + 2-byte UTF-8 fallback)
 *   - Cyrillic/Greek homoglyphs (exact same UC-8b UTS #39 skeleton, 2-byte UTF-8 fallback via live resolve_causal_feat!)
 *   - Unseen non-ASCII UCD Math/Digit/Letter property tokens */
typedef struct {
    uint32_t train_toks[4][64]; int n_train[4];
    uint32_t dia_pair[2][64][2]; int n_dia[2]; /* [b0_or_space, tok_or_b1] */
    uint32_t hom_pair[2][64][2]; int n_hom[2]; /* [b0_or_space, tok_or_b1] */
    uint32_t prop_pair[4][64][2]; int n_prop[4];
    uint32_t cls_labels[4];
} uc_transfer_bank;

static void add_utf8_pair(uint32_t dst[64][2], int *cnt, uint8_t b0, uint8_t b1) {
    if (*cnt < 64) {
        dst[*cnt][0] = 4u + (uint32_t)b0;
        dst[*cnt][1] = 4u + (uint32_t)b1;
        (*cnt)++;
    }
}

static void build_uc_transfer_bank(const bcir_uc_tok_feat *true_lut, uint32_t V, uc_transfer_bank *bk) {
    memset(bk, 0, sizeof(*bk));
    const uint32_t TOK_SP = 4u + (uint32_t)' ';
    bk->cls_labels[0] = 4u + (uint32_t)'0';
    bk->cls_labels[1] = 4u + (uint32_t)'1';
    bk->cls_labels[2] = 4u + (uint32_t)'2';
    bk->cls_labels[3] = 4u + (uint32_t)'3';

    uint32_t grp0_uca[13], grp1_uca[13];
    for (int i = 0; i < 13; ++i) {
        grp0_uca[i] = true_lut[4u + (uint32_t)('a' + i)].uca_l1_code;
        grp1_uca[i] = true_lut[4u + (uint32_t)('n' + i)].uca_l1_code;
        bk->train_toks[0][bk->n_train[0]++] = 4u + (uint32_t)('a' + i);
        bk->train_toks[1][bk->n_train[1]++] = 4u + (uint32_t)('n' + i);
    }
    const char *ascii_ops = "+-=<>|~^";
    for (size_t i = 0; ascii_ops[i]; ++i) bk->train_toks[2][bk->n_train[2]++] = 4u + (uint32_t)ascii_ops[i];
    for (int i = 0; i < 8; ++i) bk->train_toks[3][bk->n_train[3]++] = 4u + (uint32_t)('0' + i);

    /* 1. Discover unseen single-token variants in real V=8192 vocab */
    for (uint32_t tid = 4u; tid < V; ++tid) {
        const bcir_uc_tok_feat *f = &true_lut[tid];
        if (f->script >= 13u) continue;
        int in_tr = 0;
        for (int c = 0; c < 4; ++c)
            for (int j = 0; j < bk->n_train[c]; ++j) if (bk->train_toks[c][j] == tid) in_tr = 1;
        if (in_tr) continue;

        for (int i = 0; i < 13; ++i) {
            if (f->uca_l1_code == grp0_uca[i] && bk->n_dia[0] < 32) {
                bk->dia_pair[0][bk->n_dia[0]][0] = TOK_SP;
                bk->dia_pair[0][bk->n_dia[0]][1] = tid;
                bk->n_dia[0]++;
                break;
            }
            if (f->uca_l1_code == grp1_uca[i] && bk->n_dia[1] < 32) {
                bk->dia_pair[1][bk->n_dia[1]][0] = TOK_SP;
                bk->dia_pair[1][bk->n_dia[1]][1] = tid;
                bk->n_dia[1]++;
                break;
            }
        }
        if ((f->flags & UC_F_NON_ASCII) && (f->prop_bits & (1u << 5)) && bk->n_prop[2] < 32) {
            bk->prop_pair[2][bk->n_prop[2]][0] = TOK_SP;
            bk->prop_pair[2][bk->n_prop[2]][1] = tid;
            bk->n_prop[2]++;
        }
    }

    /* 2. Real unseen 2-byte UTF-8 accented Latin diacritics (verified UCA-L1 equal to a..m / n..z) */
    const uint8_t dia0[][2] = {
        {0xC3,0xA0},{0xC3,0xA1},{0xC3,0xA2},{0xC3,0xA4},{0xC3,0xA5}, /* à á â ä å -> a */
        {0xC3,0xA7},{0xC3,0xA8},{0xC3,0xA9},{0xC3,0xAA},{0xC3,0xAB}, /* ç è é ê ë -> c,e */
        {0xC3,0xAC},{0xC3,0xAD},{0xC3,0xAE},{0xC3,0xAF}              /* ì í î ï -> i */
    };
    const uint8_t dia1[][2] = {
        {0xC3,0xB1},{0xC3,0xB2},{0xC3,0xB3},{0xC3,0xB4},{0xC3,0xB6}, /* ñ ò ó ô ö -> n,o */
        {0xC3,0xB9},{0xC3,0xBA},{0xC3,0xBB},{0xC3,0xBC},{0xC3,0xBD}, /* ù ú û ü ý -> u,y */
        {0xC5,0xA1},{0xC5,0xBE}                                      /* š ž -> s,z */
    };
    for (size_t i = 0; i < sizeof(dia0) / 2u; ++i) add_utf8_pair(bk->dia_pair[0], &bk->n_dia[0], dia0[i][0], dia0[i][1]);
    for (size_t i = 0; i < sizeof(dia1) / 2u; ++i) add_utf8_pair(bk->dia_pair[1], &bk->n_dia[1], dia1[i][0], dia1[i][1]);

    /* 3. Real unseen 2-byte UTF-8 Cyrillic & Greek UTS #39 confusable homoglyphs!
     *    Group 0 (a..m): а(0430), с(0441), е(0435), і(0456), ј(0458), г(0433->r? skip), һ(04BB->h), ԁ(0501->d), ɡ(0261->g)
     *    Group 1 (n..z): о(043E), р(0440), ѕ(0455), у(0443), х(0445), ν(03BD->v), ο(03BF->o), ρ(03C1->p) */
    const uint8_t hom0[][2] = {
        {0xD0,0xB0},{0xD1,0x81},{0xD0,0xB5},{0xD1,0x96},{0xD1,0x98}, /* Cyrillic а с е і ј -> a c e i j */
        {0xD2,0xBB},{0xD4,0x81},{0xC9,0xA1},{0xCE,0xB1},{0xCE,0xB9}  /* һ ԁ ɡ α ι -> h d g a i */
    };
    const uint8_t hom1[][2] = {
        {0xD0,0xBE},{0xD1,0x80},{0xD1,0x95},{0xD1,0x83},{0xD1,0x85}, /* Cyrillic о р ѕ у х -> o p s y x */
        {0xCE,0xBF},{0xCF,0x81},{0xCE,0xBD},{0xD5,0xB8},{0xD5,0xBD}  /* ο ρ ν ո ս -> o p v n u */
    };
    for (size_t i = 0; i < sizeof(hom0) / 2u; ++i) add_utf8_pair(bk->hom_pair[0], &bk->n_hom[0], hom0[i][0], hom0[i][1]);
    for (size_t i = 0; i < sizeof(hom1) / 2u; ++i) add_utf8_pair(bk->hom_pair[1], &bk->n_hom[1], hom1[i][0], hom1[i][1]);

    /* 4. Unseen UCD Property transfer: Group 0/1 unseen letters (dia0/dia1), Group 2 unseen Math (± × ÷ ¬), Group 3 unseen digits ('8','9',²³¹) */
    for (size_t i = 0; i < 8u; ++i) add_utf8_pair(bk->prop_pair[0], &bk->n_prop[0], dia0[i][0], dia0[i][1]);
    for (size_t i = 0; i < 8u; ++i) add_utf8_pair(bk->prop_pair[1], &bk->n_prop[1], dia1[i][0], dia1[i][1]);
    const uint8_t math_u8[][2] = { {0xC2,0xB1},{0xC3,0x97},{0xC3,0xB7},{0xC2,0xAC} };
    for (size_t i = 0; i < sizeof(math_u8) / 2u; ++i) add_utf8_pair(bk->prop_pair[2], &bk->n_prop[2], math_u8[i][0], math_u8[i][1]);
    bk->prop_pair[3][bk->n_prop[3]][0] = TOK_SP; bk->prop_pair[3][bk->n_prop[3]][1] = 4u + (uint32_t)'8'; bk->n_prop[3]++;
    bk->prop_pair[3][bk->n_prop[3]][0] = TOK_SP; bk->prop_pair[3][bk->n_prop[3]][1] = 4u + (uint32_t)'9'; bk->n_prop[3]++;
}

/* ============================================================================
 * Real-Shard Loader & Held-Out Evaluator
 * ============================================================================ */
static uint16_t *load_u16_shard(const char *path, size_t *out_n) {
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    fseek(f, 0, SEEK_END); long sz = ftell(f); fseek(f, 0, SEEK_SET);
    if (sz <= 0) { fclose(f); return NULL; }
    size_t n = (size_t)sz / sizeof(uint16_t);
    uint16_t *buf = (uint16_t *)malloc(n * sizeof(uint16_t));
    size_t got = fread(buf, sizeof(uint16_t), n, f);
    fclose(f);
    *out_n = got;
    return buf;
}

typedef struct {
    double lm_nll;
    double bpb;
    double aux_gc_acc;
    double aux_wb_acc;
    double aux_uca_acc;
} eval_res;

static eval_res eval_shard(slm_model *m, const uint16_t *shard, size_t n_tok,
                           uint32_t B, uint32_t T, uint32_t n_batches, double raw_bpt,
                           act_buf *reuse_ab) {
    eval_res er; memset(&er, 0, sizeof(er));
    if (!shard || n_tok <= (size_t)T + 2u) return er;
    int owned = (reuse_ab == NULL || reuse_ab->cap_B < B || reuse_ab->cap_T < T);
    act_buf *ab = owned ? alloc_acts(m, B, T) : reuse_ab;
    uint32_t *toks = (uint32_t *)malloc((size_t)B * T * 4u);
    uint32_t *tgts = (uint32_t *)malloc((size_t)B * T * 4u);
    size_t stride = (n_tok - T - 2u) / (size_t)(n_batches * B + 1u);
    if (stride < 1u) stride = 1u;
    double sum_nll = 0.0, sum_gc = 0.0, sum_wb = 0.0, sum_uca = 0.0;
    for (uint32_t nb = 0; nb < n_batches; ++nb) {
        for (uint32_t b = 0; b < B; ++b) {
            size_t off = ((size_t)(nb * B + b) * stride) % (n_tok - T - 1u);
            for (uint32_t t = 0; t < T; ++t) {
                toks[(size_t)b * T + t] = shard[off + t];
                tgts[(size_t)b * T + t] = shard[off + t + 1u];
            }
        }
        fwd_metrics fm = model_forward_backward(m, ab, toks, tgts, NULL, B, T, 0, 0, NULL);
        sum_nll += fm.lm_loss;
        sum_gc  += fm.aux_gc_acc;
        sum_wb  += fm.aux_wb_acc;
        sum_uca += fm.aux_uca_acc;
    }
    er.lm_nll = sum_nll / (double)n_batches;
    er.bpb = raw_bpt > 0.0 ? (er.lm_nll / (log(2.0) * raw_bpt)) : 0.0;
    er.aux_gc_acc  = sum_gc  / (double)n_batches;
    er.aux_wb_acc  = sum_wb  / (double)n_batches;
    er.aux_uca_acc = sum_uca / (double)n_batches;
    free(toks); free(tgts);
    if (owned) free_acts(ab, m->cfg.layers);
    return er;
}

static void run_real_decode_bench(const slm_model *m, const uint16_t *prompt_toks,
                                  uint32_t n_prompt, uint32_t gen_steps,
                                  double *fp32_c_tps, double *fp32_asm_tps, double *f16c_tps,
                                  double *logit_cos, double *uc_feat_us_per_tok) {
    decode_ctx dc;
    decode_ctx_init(&dc, m, n_prompt + gen_steps + 2u, 1);
    float *lg32 = (float *)malloc(m->cfg.vocab * 4u);
    float *lg16 = (float *)malloc(m->cfg.vocab * 4u);

    /* 1. FP32 C KBLOCK */
    dc.use_f16c = 0; decode_ctx_reset(&dc);
    for (uint32_t i = 0; i < n_prompt; ++i) decode_step_1tok(&dc, prompt_toks[i], i, lg32);
    double t0 = now_s();
    for (uint32_t g = 0; g < gen_steps; ++g) {
        uint32_t best = 0;
        for (uint32_t v = 1; v < m->cfg.vocab; ++v) if (lg32[v] > lg32[best]) best = v;
        decode_step_1tok(&dc, best, n_prompt + g, lg32);
    }
    *fp32_c_tps = (double)gen_steps / (now_s() - t0);

    /* 2. FP32 AVX2+FMA ASM */
    dc.use_f16c = 1; decode_ctx_reset(&dc);
    for (uint32_t i = 0; i < n_prompt; ++i) decode_step_1tok(&dc, prompt_toks[i], i, lg32);
    t0 = now_s();
    for (uint32_t g = 0; g < gen_steps; ++g) {
        uint32_t best = 0;
        for (uint32_t v = 1; v < m->cfg.vocab; ++v) if (lg32[v] > lg32[best]) best = v;
        decode_step_1tok(&dc, best, n_prompt + g, lg32);
    }
    *fp32_asm_tps = (double)gen_steps / (now_s() - t0);

    /* Prompt-end logits for exact FP32 vs F16C cosine */
    dc.use_f16c = 1; decode_ctx_reset(&dc);
    for (uint32_t i = 0; i < n_prompt; ++i) decode_step_1tok(&dc, prompt_toks[i], i, lg32);

    /* 3. FP16 F16C ASM */
    dc.use_f16c = 2; decode_ctx_reset(&dc);
    dc.uc_feat_time_s = 0.0; dc.uc_feat_calls = 0u;
    for (uint32_t i = 0; i < n_prompt; ++i) decode_step_1tok(&dc, prompt_toks[i], i, lg16);

    double dot = 0.0, n32 = 0.0, n16 = 0.0;
    for (uint32_t v = 0; v < m->cfg.vocab; ++v) {
        dot += (double)lg32[v] * (double)lg16[v];
        n32 += (double)lg32[v] * (double)lg32[v];
        n16 += (double)lg16[v] * (double)lg16[v];
    }
    *logit_cos = dot / (sqrt(n32) * sqrt(n16) + 1e-30);

    t0 = now_s();
    for (uint32_t g = 0; g < gen_steps; ++g) {
        uint32_t best = 0;
        for (uint32_t v = 1; v < m->cfg.vocab; ++v) if (lg16[v] > lg16[best]) best = v;
        decode_step_1tok(&dc, best, n_prompt + g, lg16);
    }
    *f16c_tps = (double)gen_steps / (now_s() - t0);
    *uc_feat_us_per_tok = dc.uc_feat_calls > 0u ? (dc.uc_feat_time_s * 1e6 / (double)dc.uc_feat_calls) : 0.0;

    decode_ctx_free(&dc);
    free(lg32); free(lg16);
}

/* ============================================================================
 * Mode 5: --mode verify-slm6 (Deterministic UC-8b Constrained Decode Verifier!)
 * Tests top-K (K=16) model proposals verified by BCIR's native UC-8b engines:
 *   - Category 1 (IDNA UTS #46): candidate token must produce a valid IDNA label
 *   - Category 2 (UTS #39 Identifier): candidate token must yield ASCII/single-script
 *     admissible identifier (rejects Cyrillic/Greek homoglyph spoofing!)
 *   - Category 3 (NFC + Scalar Integrity): candidate token must be valid NFC scalar
 *     (rejects broken UTF-8 fallback byte splits and unnormalized sequences!)
 * ============================================================================ */
static int run_verify_slm6(const slm_model *m, const uint16_t *val_toks, size_t n_val,
                           const char *tok_json_path, int is_uc_v2) {
    if (!g_has_uc_view) { fprintf(stderr, "verify-slm6 requires --uc-image and --uc-sha\n"); return 1; }
    /* Load token spellings for decoding candidate tokens */
    uint8_t *tok_bytes[8192];
    size_t tok_lens[8192];
    memset(tok_bytes, 0, sizeof(tok_bytes));
    memset(tok_lens, 0, sizeof(tok_lens));

    FILE *tf = fopen(tok_json_path, "rb");
    if (!tf) { fprintf(stderr, "cannot open tokenizer %s\n", tok_json_path); return 1; }
    fseek(tf, 0, SEEK_END); long tsz = ftell(tf); fseek(tf, 0, SEEK_SET);
    uint8_t *tbuf = (uint8_t *)malloc((size_t)tsz + 1u);
    if (fread(tbuf, 1, (size_t)tsz, tf) != (size_t)tsz) { fclose(tf); free(tbuf); return 1; }
    tbuf[tsz] = 0; fclose(tf);

    if (!is_uc_v2) {
        bcir_bpe *bpe = NULL; bcir_bpe_diag diag;
        if (bcir_bpe_load(tbuf, (size_t)tsz, NULL, &bpe, &diag) != BCIR_BPE_OK || !bpe) {
            free(tbuf); return 1;
        }
        uint8_t tmp[128];
        for (uint32_t v = 0; v < m->cfg.vocab; ++v) {
            uint32_t id = v; size_t wr = 0;
            if (bcir_bpe_decode(bpe, &id, 1u, tmp, sizeof(tmp), &wr) == BCIR_BPE_OK && wr > 0u) {
                tok_bytes[v] = (uint8_t *)malloc(wr);
                memcpy(tok_bytes[v], tmp, wr);
                tok_lens[v] = wr;
            }
        }
        bcir_bpe_free(bpe);
    } else {
        /* Parse bcir.byte_bpe.v2 merges array [a, b, out] */
        for (unsigned b = 0; b < 256u; ++b) {
            tok_bytes[4u + b] = (uint8_t *)malloc(1u);
            tok_bytes[4u + b][0] = (uint8_t)b;
            tok_lens[4u + b] = 1u;
        }
        const char *p = strstr((const char *)tbuf, "\"merges\"");
        if (p) {
            while ((p = strchr(p, '[')) != NULL) {
                unsigned a = 0, b = 0, o = 0;
                if (sscanf(p, "[%u, %u, %u]", &a, &b, &o) == 3 && o < 8192u && a < 8192u && b < 8192u &&
                    tok_bytes[a] && tok_bytes[b]) {
                    size_t nl = tok_lens[a] + tok_lens[b];
                    tok_bytes[o] = (uint8_t *)malloc(nl);
                    memcpy(tok_bytes[o], tok_bytes[a], tok_lens[a]);
                    memcpy(tok_bytes[o] + tok_lens[a], tok_bytes[b], tok_lens[b]);
                    tok_lens[o] = nl;
                }
                p++;
            }
        }
    }
    free(tbuf);

    /* Run 150 unseen prompts (50 IDNA domain label, 50 UTS #39 identifier, 50 strict NFC scalar) */
    decode_ctx dc;
    decode_ctx_init(&dc, m, 48u, 1);
    dc.use_f16c = 2;
    float *lg = (float *)malloc(m->cfg.vocab * 4u);
    uint32_t work[4u * 256u], out_w[256u];

    int greedy_valid = 0, slm6_valid = 0, slm6_rescued = 0, total_prompts = 150;
    int cat_greedy[3] = {0, 0, 0}, cat_slm6[3] = {0, 0, 0};
    double verify_s_total = 0.0;
    uint64_t verify_calls = 0u;

    for (int pi = 0; pi < total_prompts; ++pi) {
        int cat = pi % 3; /* 0=IDNA label, 1=UTS #39 identifier, 2=strict NFC valid UTF-8 */
        size_t off = ((size_t)pi * 977u) % (n_val - 40u);
        decode_ctx_reset(&dc);
        for (uint32_t t = 0; t < 24u; ++t) decode_step_1tok(&dc, val_toks[off + t], t, lg);

        /* Find top-16 candidates by logit */
        uint32_t top_id[16]; float top_v[16];
        for (int k = 0; k < 16; ++k) { top_id[k] = 0u; top_v[k] = -1e30f; }
        for (uint32_t v = 0; v < m->cfg.vocab; ++v) {
            if (!tok_bytes[v] || tok_lens[v] == 0u) continue;
            float lv = lg[v];
            if (lv > top_v[15]) {
                int j = 15;
                while (j > 0 && lv > top_v[j - 1]) {
                    top_v[j] = top_v[j - 1]; top_id[j] = top_id[j - 1]; j--;
                }
                top_v[j] = lv; top_id[j] = v;
            }
        }

        double tv0 = now_s();
        int g_ok = 0, v_ok = 0;
        for (int k = 0; k < 16; ++k) {
            uint32_t cid = top_id[k];
            const uint8_t *bs = tok_bytes[cid];
            size_t bl = tok_lens[cid];
            /* Strip single leading ASCII space for word-continuation verification */
            if (bl > 1u && bs[0] == ' ') { bs++; bl--; }
            size_t olen = 0; unsigned diag = 0;
            int ok = 0;
            verify_calls++;
            if (cat == 0) {
                /* UTS #46 IDNA ToASCII validity check on candidate label */
                int rc = bcir_uc_apply(&g_uc_view, BCIR_UC_TO_ASCII, BCIR_UC_STD3 | BCIR_UC_HYPHENS,
                                       bs, bl, work, out_w, 256u, &olen, &diag);
                ok = (rc == BCIR_UC_OK && diag == 0u && olen > 0u);
            } else if (cat == 1) {
                /* UTS #39 Identifier restriction level (ASCII-only or single-script admissible) */
                int rc = bcir_uc_apply(&g_uc_view, BCIR_UC_IDENTIFIER, 0u, bs, bl, work, out_w, 256u, &olen, &diag);
                /* out_w = [level(1..6), mixed_nums, mixed_script, admissible] */
                ok = (rc == BCIR_UC_OK && olen >= 4u && out_w[0] <= 2u && out_w[3] == 1u);
            } else {
                /* Strict UTF-8 + NFC quick-check == Y(0) */
                int rc = bcir_uc_apply(&g_uc_view, BCIR_UC_QUICK, 0u, bs, bl, work, out_w, 256u, &olen, &diag);
                ok = (rc == BCIR_UC_OK && olen >= 1u && out_w[0] == 0u);
            }
            if (k == 0) g_ok = ok;
            if (ok) { v_ok = 1; break; }
        }
        verify_s_total += (now_s() - tv0);
        if (g_ok) { greedy_valid++; cat_greedy[cat]++; }
        if (v_ok) { slm6_valid++; cat_slm6[cat]++; if (!g_ok) slm6_rescued++; }
    }

    printf("{\n  \"mode\":\"verify-slm6\",\"arm\":\"%s\",\"prompts\":%d,\"top_k\":16,\n"
           "  \"greedy_valid_pct\":%.2f,\"slm6_verified_valid_pct\":%.2f,\"slm6_rescued\":%d,\n"
           "  \"idna_greedy_pct\":%.2f,\"idna_slm6_pct\":%.2f,\n"
           "  \"ident_greedy_pct\":%.2f,\"ident_slm6_pct\":%.2f,\n"
           "  \"nfc_greedy_pct\":%.2f,\"nfc_slm6_pct\":%.2f,\n"
           "  \"verify_calls\":%llu,\"verify_us_per_prompt\":%.2f\n}\n",
           slm_arm_name(m->cfg.arm), total_prompts,
           100.0 * greedy_valid / total_prompts, 100.0 * slm6_valid / total_prompts, slm6_rescued,
           100.0 * cat_greedy[0] / 50.0, 100.0 * cat_slm6[0] / 50.0,
           100.0 * cat_greedy[1] / 50.0, 100.0 * cat_slm6[1] / 50.0,
           100.0 * cat_greedy[2] / 50.0, 100.0 * cat_slm6[2] / 50.0,
           (unsigned long long)verify_calls, (verify_s_total * 1e6) / (double)total_prompts);

    for (uint32_t v = 0; v < 8192u; ++v) free(tok_bytes[v]);
    decode_ctx_free(&dc);
    free(lg);
    return 0;
}

/* ============================================================================
 * Mode 6: --mode eval-windows (Track 1 Frozen-Checkpoint Exact-Byte RAG Eval)
 * Binary format (`TRK2` = 0x54524B32u):
 *   Header: [magic, n_windows, max_seq_len, flags] (4 x uint32_t)
 *   Per window:
 *     [seq_len, score_start, score_end, hidden_pos, win_group] (5 x uint32_t)
 *       win_group: 0 = ascii query group, 1 = non_ascii query group
 *     toks[seq_len]          (uint32_t)
 *     tgts[seq_len]          (uint32_t)
 *     tgt_bytes[seq_len]     (uint8_t, exact UTF-8 byte count of target token)
 * Computes FP64 exact-byte BPB, top-1/top-5 accuracy, query-group ASCII vs
 * non-ASCII subgroups (identical UTF-8 target byte denominators across
 * tokenizers), per-window first-target rank/prob, and optional FP64 hidden dump.
 * ============================================================================ */
static int run_eval_windows(slm_model *m, const char *win_path, const char *hidden_out_path, int pool_mean) {
    FILE *f = fopen(win_path, "rb");
    if (!f) {
        fprintf(stderr, "Failed to open windows file %s\n", win_path);
        return 1;
    }
    uint32_t hdr[4] = {0, 0, 0, 0};
    if (fread(hdr, sizeof(uint32_t), 4u, f) != 4u || hdr[0] != 0x54524B32u || hdr[1] == 0u || hdr[2] == 0u) {
        fprintf(stderr, "Invalid TRK2 header in %s\n", win_path);
        fclose(f);
        return 1;
    }
    uint32_t n_win = hdr[1], max_T = hdr[2];
    uint32_t V = m->cfg.vocab, d = m->cfg.d;

    act_buf *ab = alloc_acts(m, 1u, max_T);
    float *logits = (float *)malloc((size_t)max_T * V * sizeof(float));
    uint32_t *toks = (uint32_t *)malloc((size_t)max_T * sizeof(uint32_t));
    uint32_t *tgts = (uint32_t *)malloc((size_t)max_T * sizeof(uint32_t));
    uint8_t *tbytes = (uint8_t *)malloc((size_t)max_T);
    double *h_dump = (hidden_out_path && hidden_out_path[0])
        ? (double *)calloc((size_t)n_win * d, sizeof(double))
        : NULL;

    typedef struct {
        double nll_sum;
        uint64_t exact_bytes;
        uint32_t scored_toks;
        uint32_t prompt_toks;
        uint32_t top1_hits;
        uint32_t top5_hits;
        uint32_t first_rank;
        uint32_t win_group;
        double first_prob;
    } win_stat;
    win_stat *wstats = (win_stat *)calloc(n_win, sizeof(win_stat));

    double tot_nll = 0.0, asc_nll = 0.0, non_nll = 0.0;
    uint64_t tot_bytes = 0, asc_bytes = 0, non_bytes = 0;
    uint64_t tot_toks = 0, asc_toks = 0, non_toks = 0, tot_prompt = 0;
    uint64_t tot_top1 = 0, tot_top5 = 0, asc_top1 = 0, asc_top5 = 0, non_top1 = 0, non_top5 = 0;

    double t0 = now_s();
    for (uint32_t w = 0; w < n_win; ++w) {
        uint32_t wh[5] = {0, 0, 0, 0, 0};
        if (fread(wh, sizeof(uint32_t), 5u, f) != 5u) {
            fprintf(stderr, "Truncated window header %u\n", w);
            fclose(f); return 1;
        }
        uint32_t T = wh[0], s0 = wh[1], s1 = wh[2], hpos = wh[3], wgroup = wh[4];
        if (T == 0u || T > max_T || s0 >= s1 || s1 > T || hpos >= T) {
            fprintf(stderr, "Invalid window bounds %u: T=%u s=[%u,%u) h=%u\n", w, T, s0, s1, hpos);
            fclose(f); return 1;
        }
        if (fread(toks, sizeof(uint32_t), T, f) != T ||
            fread(tgts, sizeof(uint32_t), T, f) != T ||
            fread(tbytes, 1u, T, f) != T) {
            fprintf(stderr, "Truncated window payload %u\n", w);
            fclose(f); return 1;
        }
        for (uint32_t t = 0; t < T; ++t) {
            if (toks[t] >= V || tgts[t] >= V) {
                fprintf(stderr, "Token ID out of vocab range in window %u\n", w);
                fclose(f); return 1;
            }
        }
        model_forward_backward(m, ab, toks, NULL, NULL, 1u, T, 0, 0, logits);
        if (h_dump) {
            double *hdst = h_dump + (size_t)w * d;
            if (pool_mean) {
                double inv_c = 1.0 / (double)(hpos + 1u);
                for (uint32_t j = 0; j < d; ++j) hdst[j] = 0.0;
                for (uint32_t t = 0; t <= hpos; ++t) {
                    const float *hsrc = ab->final_xn + (size_t)t * d;
                    for (uint32_t j = 0; j < d; ++j) hdst[j] += (double)hsrc[j];
                }
                for (uint32_t j = 0; j < d; ++j) hdst[j] *= inv_c;
            } else {
                const float *hsrc = ab->final_xn + (size_t)hpos * d;
                for (uint32_t j = 0; j < d; ++j) hdst[j] = (double)hsrc[j];
            }
        }

        win_stat *ws = &wstats[w];
        ws->prompt_toks = s0;
        ws->win_group = (wgroup != 0u) ? 1u : 0u;
        int win_is_na = (ws->win_group != 0u);
        tot_prompt += (uint64_t)s0;
        for (uint32_t t = s0; t < s1; ++t) {
            const float *row = logits + (size_t)t * V;
            uint32_t y = tgts[t];
            float my = row[0];
            for (uint32_t v = 1u; v < V; ++v) if (row[v] > my) my = row[v];
            double se = 0.0;
            for (uint32_t v = 0u; v < V; ++v) se += exp((double)row[v] - (double)my);
            double lse = (double)my + log(se);
            double ly = (double)row[y];
            double nll = lse - ly;
            uint32_t higher = 0u;
            for (uint32_t v = 0u; v < V; ++v) {
                if (v != y && (row[v] > row[y] || (row[v] == row[y] && v < y))) higher++;
            }
            uint32_t rank = higher + 1u;
            uint32_t tb = (uint32_t)tbytes[t];

            ws->nll_sum += nll;
            ws->exact_bytes += (uint64_t)tb;
            ws->scored_toks++;
            if (rank == 1u) ws->top1_hits++;
            if (rank <= 5u) ws->top5_hits++;
            if (t == s0) {
                ws->first_rank = rank;
                ws->first_prob = exp(-nll);
            }

            tot_nll += nll; tot_bytes += (uint64_t)tb; tot_toks++;
            if (rank == 1u) tot_top1++;
            if (rank <= 5u) tot_top5++;
            if (win_is_na) {
                non_nll += nll; non_bytes += (uint64_t)tb; non_toks++;
                if (rank == 1u) non_top1++;
                if (rank <= 5u) non_top5++;
            } else {
                asc_nll += nll; asc_bytes += (uint64_t)tb; asc_toks++;
                if (rank == 1u) asc_top1++;
                if (rank <= 5u) asc_top5++;
            }
        }
    }
    double wall_s = now_s() - t0;
    fclose(f);

    if (h_dump) {
        FILE *hf = fopen(hidden_out_path, "wb");
        if (!hf) {
            fprintf(stderr, "Failed to open hidden dump output %s\n", hidden_out_path);
            return 1;
        }
        uint32_t hhdr[4] = { 0x48494431u, n_win, d, 0u };
        fwrite(hhdr, sizeof(uint32_t), 4u, hf);
        fwrite(h_dump, sizeof(double), (size_t)n_win * d, hf);
        fclose(hf);
    }

    const double inv_ln2 = 1.4426950408889634;
    double tot_bpb = tot_bytes ? (tot_nll * inv_ln2) / (double)tot_bytes : 0.0;
    double asc_bpb = asc_bytes ? (asc_nll * inv_ln2) / (double)asc_bytes : 0.0;
    double non_bpb = non_bytes ? (non_nll * inv_ln2) / (double)non_bytes : 0.0;
    double tot_mean_nll = tot_toks ? tot_nll / (double)tot_toks : 0.0;
    double asc_mean_nll = asc_toks ? asc_nll / (double)asc_toks : 0.0;
    double non_mean_nll = non_toks ? non_nll / (double)non_toks : 0.0;

    printf("{\n"
           "  \"mode\":\"eval-windows\",\"arm\":\"%s\",\"params\":%zu,\"uc_params\":%zu,\"d\":%u,\"layers\":%u,\n"
           "  \"n_windows\":%u,\"prompt_tokens\":%llu,\"scored_tokens\":%llu,\"exact_bytes\":%llu,\n"
           "  \"mean_nll\":%.6f,\"exact_bpb\":%.6f,\"top1_pct\":%.4f,\"top5_pct\":%.4f,\n"
           "  \"ascii\":{\"tokens\":%llu,\"exact_bytes\":%llu,\"mean_nll\":%.6f,\"exact_bpb\":%.6f,\"top1_hits\":%llu,\"top5_hits\":%llu,\"top1_pct\":%.4f,\"top5_pct\":%.4f},\n"
           "  \"non_ascii\":{\"tokens\":%llu,\"exact_bytes\":%llu,\"mean_nll\":%.6f,\"exact_bpb\":%.6f,\"top1_hits\":%llu,\"top5_hits\":%llu,\"top1_pct\":%.4f,\"top5_pct\":%.4f},\n"
           "  \"eval_wall_s\":%.6f,\"scored_tok_s\":%.2f,\"exact_bytes_s\":%.2f,\"peak_rss_mib\":%.2f,\"state_bytes_4k\":%zu,\n"
           "  \"windows\":[",
           slm_arm_name(m->cfg.arm), m->n_params, m->n_uc_params, d, m->cfg.layers,
           n_win, (unsigned long long)tot_prompt, (unsigned long long)tot_toks, (unsigned long long)tot_bytes,
           tot_mean_nll, tot_bpb,
           tot_toks ? (100.0 * (double)tot_top1 / (double)tot_toks) : 0.0,
           tot_toks ? (100.0 * (double)tot_top5 / (double)tot_toks) : 0.0,
           (unsigned long long)asc_toks, (unsigned long long)asc_bytes, asc_mean_nll, asc_bpb,
           (unsigned long long)asc_top1, (unsigned long long)asc_top5,
           asc_toks ? (100.0 * (double)asc_top1 / (double)asc_toks) : 0.0,
           asc_toks ? (100.0 * (double)asc_top5 / (double)asc_toks) : 0.0,
           (unsigned long long)non_toks, (unsigned long long)non_bytes, non_mean_nll, non_bpb,
           (unsigned long long)non_top1, (unsigned long long)non_top5,
           non_toks ? (100.0 * (double)non_top1 / (double)non_toks) : 0.0,
           non_toks ? (100.0 * (double)non_top5 / (double)non_toks) : 0.0,
           wall_s, wall_s > 0.0 ? (double)tot_toks / wall_s : 0.0,
           wall_s > 0.0 ? (double)tot_bytes / wall_s : 0.0,
           peak_rss_mib(), slm_state_bytes_at_context(&m->cfg, 4096u));
    for (uint32_t w = 0; w < n_win; ++w) {
        const win_stat *ws = &wstats[w];
        double wbpb = ws->exact_bytes ? (ws->nll_sum * inv_ln2) / (double)ws->exact_bytes : 0.0;
        double wnll = ws->scored_toks ? ws->nll_sum / (double)ws->scored_toks : 0.0;
        printf("{\"w\":%u,\"group\":\"%s\",\"prompt_toks\":%u,\"scored_toks\":%u,\"exact_bytes\":%llu,"
               "\"mean_nll\":%.6f,\"exact_bpb\":%.6f,\"top1_hits\":%u,\"top5_hits\":%u,"
               "\"first_rank\":%u,\"first_prob\":%.6e}%s",
               w, ws->win_group ? "non_ascii" : "ascii",
               ws->prompt_toks, ws->scored_toks, (unsigned long long)ws->exact_bytes,
               wnll, wbpb, ws->top1_hits, ws->top5_hits, ws->first_rank, ws->first_prob,
               (w + 1u < n_win) ? "," : "");
    }
    printf("]\n}\n");

    free(wstats); free(h_dump); free(tbytes); free(tgts); free(toks);
    free(logits); free_acts(ab, m->cfg.layers);
    return 0;
}

/* ============================================================================
 * Mode 7: --mode tokenize-batch (Exact C11 Tokenizer + Per-Token UTF-8 Metadata)
 * Input (`--text-in`):  [n_items (u32)], then n_items x [byte_len (u32), utf8_bytes]
 * Output (`--tok-out`): [n_items (u32)], then n_items x
 *   [n_toks (u32), ids[n_toks] (u32), tok_bytes[n_toks] (u8), tok_non_ascii[n_toks] (u8)]
 * ============================================================================ */
static int run_tokenize_batch(const char *tok_json, int is_uc_v2,
                              const char *in_path, const char *out_path) {
    FILE *tf = fopen(tok_json, "rb");
    if (!tf) { fprintf(stderr, "Cannot open tokenizer %s\n", tok_json); return 1; }
    fseek(tf, 0, SEEK_END); long tsz = ftell(tf); fseek(tf, 0, SEEK_SET);
    uint8_t *tbuf = (uint8_t *)malloc((size_t)tsz + 1u);
    if (!tbuf || fread(tbuf, 1u, (size_t)tsz, tf) != (size_t)tsz) {
        fprintf(stderr, "Failed reading tokenizer %s\n", tok_json);
        free(tbuf); fclose(tf); return 1;
    }
    tbuf[tsz] = 0; fclose(tf);

    uint8_t tok_blen[8192];
    uint8_t tok_na[8192];
    memset(tok_blen, 0, sizeof(tok_blen));
    memset(tok_na, 0, sizeof(tok_na));

    bcir_bpe *bpe = NULL;
    uint32_t *rules = NULL, *rtab = NULL;
    bcir_uc_ranks uc_plan;
    memset(&uc_plan, 0, sizeof(uc_plan));

    if (!is_uc_v2) {
        if (bcir_bpe_load(tbuf, (size_t)tsz, NULL, &bpe, NULL) != BCIR_BPE_OK) {
            fprintf(stderr, "bcir_bpe_load failed\n");
            free(tbuf);
            return 1;
        }
        uint8_t tmp[128];
        for (uint32_t v = 0; v < 8192u; ++v) {
            uint32_t id = v;
            size_t wr = 0;
            bcir_bpe_status st = bcir_bpe_decode(bpe, &id, 1u, tmp, sizeof(tmp), &wr);
            if (st == BCIR_BPE_OK && wr > 0u) {
                tok_blen[v] = (uint8_t)(wr > 255u ? 255u : wr);
                uint8_t na = 0u;
                for (size_t j = 0; j < wr; ++j) {
                    if (tmp[j] >= 0x80u) na = 1u;
                }
                tok_na[v] = na;
            } else if (st == BCIR_BPE_ERR_NOT_UTF8) {
                /* Partial UTF-8 byte/merge token: exact byte length resolved from tokenizer vocab */
                tok_blen[v] = 0u;
                tok_na[v] = 1u;
            }
        }
    } else {
        if (!g_has_uc_view) {
            fprintf(stderr, "UC-8b image required for --is-uc-v2 tokenize-batch\n");
            free(tbuf);
            return 1;
        }
        uint8_t *tb[8192];
        size_t tl[8192];
        memset(tb, 0, sizeof(tb));
        memset(tl, 0, sizeof(tl));
        for (unsigned b = 0; b < 256u; ++b) {
            tb[4u + b] = (uint8_t *)malloc(1u);
            tb[4u + b][0] = (uint8_t)b;
            tl[4u + b] = 1u;
            tok_blen[4u + b] = 1u;
            tok_na[4u + b] = (b >= 0x80u) ? 1u : 0u;
        }
        rules = (uint32_t *)malloc(8192u * 3u * sizeof(uint32_t));
        size_t n_rules = 0;
        const char *p = strstr((const char *)tbuf, "\"merges\"");
        if (p) {
            while ((p = strchr(p, '[')) != NULL) {
                unsigned a = 0, b = 0, o = 0;
                if (sscanf(p, "[%u, %u, %u]", &a, &b, &o) == 3 && o < 8192u && a < 8192u && b < 8192u &&
                    tb[a] && tb[b]) {
                    rules[3u * n_rules + 0u] = a;
                    rules[3u * n_rules + 1u] = b;
                    rules[3u * n_rules + 2u] = o;
                    n_rules++;
                    size_t nl = tl[a] + tl[b];
                    tb[o] = (uint8_t *)malloc(nl);
                    memcpy(tb[o], tb[a], tl[a]);
                    memcpy(tb[o] + tl[a], tb[b], tl[b]);
                    tl[o] = nl;
                    tok_blen[o] = (uint8_t)(nl > 255u ? 255u : nl);
                    uint8_t na = 0u;
                    for (size_t j = 0; j < nl; ++j) {
                        if (tb[o][j] >= 0x80u) na = 1u;
                    }
                    tok_na[o] = na;
                }
                p++;
            }
        }
        for (uint32_t v = 0; v < 8192u; ++v) free(tb[v]);
        size_t slots = 1u;
        while (slots < n_rules * 2u) slots <<= 1u;
        rtab = (uint32_t *)calloc(slots, sizeof(uint32_t));
        if (bcir_uc_rank(&uc_plan, rules, n_rules, rtab, slots) != BCIR_UC_OK) {
            fprintf(stderr, "bcir_uc_rank failed\n");
            free(rules);
            free(rtab);
            free(tbuf);
            return 1;
        }
    }
    free(tbuf);

    FILE *fi = fopen(in_path, "rb");
    FILE *fo = fopen(out_path, "wb");
    if (!fi || !fo) {
        fprintf(stderr, "Cannot open tokenize-batch I/O files\n");
        if (fi) { fclose(fi); }
        if (fo) { fclose(fo); }
        if (bpe) { bcir_bpe_free(bpe); }
        free(rules);
        free(rtab);
        return 1;
    }
    uint32_t n_items = 0;
    if (fread(&n_items, sizeof(uint32_t), 1u, fi) != 1u) {
        fprintf(stderr, "Empty tokenize-batch input\n");
        fclose(fi);
        fclose(fo);
        if (bpe) { bcir_bpe_free(bpe); }
        free(rules);
        free(rtab);
        return 1;
    }
    fwrite(&n_items, sizeof(uint32_t), 1u, fo);

    uint32_t *u_work = (uint32_t *)malloc(4u * 65536u * sizeof(uint32_t));
    uint32_t *u_scal = (uint32_t *)malloc(65536u * sizeof(uint32_t));
    uint8_t  *u_norm = (uint8_t *)malloc(65536u * 4u);
    bcir_uc_boundary *bnds = (bcir_uc_boundary *)malloc(65536u * sizeof(bcir_uc_boundary));
    uint32_t *ids_out = (uint32_t *)malloc(65536u * sizeof(uint32_t));
    uint8_t  *bl_out  = (uint8_t *)malloc(65536u);
    uint8_t  *na_out  = (uint8_t *)malloc(65536u);
    uint8_t  *rt_buf  = (uint8_t *)malloc(65536u * 4u);
    uint32_t *dec_stk = (uint32_t *)malloc(16384u * sizeof(uint32_t));
    size_t total_toks = 0, total_bytes = 0;

    for (uint32_t it = 0; it < n_items; ++it) {
        uint32_t blen = 0;
        if (fread(&blen, sizeof(uint32_t), 1u, fi) != 1u || blen > 65536u) {
            fprintf(stderr, "Invalid item length at %u\n", it);
            return 1;
        }
        uint8_t *raw = (uint8_t *)malloc(blen + 1u);
        if (blen > 0u && fread(raw, 1u, blen, fi) != blen) {
            fprintf(stderr, "Truncated item %u\n", it);
            free(raw); return 1;
        }
        raw[blen] = 0;
        size_t n_tok = 0;

        if (!is_uc_v2) {
            if (blen > 0u) {
                if (bcir_bpe_encode(bpe, raw, blen, ids_out, 65536u, &n_tok) != BCIR_BPE_OK) {
                    fprintf(stderr, "bcir_bpe_encode failed on item %u\n", it);
                    free(raw); return 1;
                }
                size_t rtw = 0;
                if (bcir_bpe_decode(bpe, ids_out, n_tok, rt_buf, 65536u * 4u, &rtw) != BCIR_BPE_OK ||
                    rtw != blen || memcmp(rt_buf, raw, blen) != 0) {
                    fprintf(stderr, "raw_bpe_v1 round-trip mismatch on item %u\n", it);
                    free(raw); return 1;
                }
            }
        } else {
            if (blen > 0u) {
                size_t nsc = 0, nnb = 0; unsigned diag = 0;
                if (bcir_uc_apply(&g_uc_view, BCIR_UC_NFC_LF, 0u, raw, blen, u_work, u_scal, 65536u, &nsc, &diag) != BCIR_UC_OK ||
                    bcir_uc_bytes(u_scal, nsc, u_norm, 65536u * 4u, &nnb) != BCIR_UC_OK) {
                    fprintf(stderr, "UC-8b NFC+LF failed on item %u\n", it);
                    free(raw); return 1;
                }
                bcir_uc_stream st;
                if (bcir_uc_begin(&st, &g_uc_view, 1u) != BCIR_UC_OK) { free(raw); return 1; }
                size_t g1 = 0, g2 = 0;
                if (bcir_uc_feed(&st, u_norm, nnb, 0u, bnds, 65536u, &g1) != BCIR_UC_OK ||
                    bcir_uc_feed(&st, (const uint8_t *)"", 0u, 1u, bnds + g1, 65536u - g1, &g2) != BCIR_UC_OK) {
                    fprintf(stderr, "UC-8b UAX#29 failed on item %u\n", it);
                    free(raw); return 1;
                }
                size_t nb = g1 + g2, idx = 0;
                uint32_t ework[64u * 5u + 16u], eout[80u];
                while (idx + 1u < nb) {
                    size_t s0 = (size_t)bnds[idx].byte, e0 = (size_t)bnds[idx + 1u].byte;
                    if (e0 <= s0) { idx++; continue; }
                    size_t span_s = s0, span_e = e0;
                    if (e0 - s0 == 1u && u_norm[s0] == ' ' && idx + 2u < nb) {
                        size_t s1 = (size_t)bnds[idx + 1u].byte, e1 = (size_t)bnds[idx + 2u].byte;
                        if (e1 > s1 && u_norm[s1] != ' ' && u_norm[s1] != '\n' && u_norm[s1] != '\r' && (e1 - s0) <= 64u) {
                            span_e = e1; idx += 2u;
                        } else idx++;
                    } else idx++;
                    size_t cur = span_s;
                    while (cur < span_e) {
                        size_t rem = span_e - cur;
                        size_t take = rem <= 64u ? rem : 64u;
                        if (take < rem) while (take > 1u && (u_norm[cur + take] & 0xC0u) == 0x80u) --take;
                        size_t got = 0;
                        if (bcir_uc_encode(&uc_plan, u_norm + cur, take, 0u, ework, eout, &got) != BCIR_UC_OK) {
                            fprintf(stderr, "bcir_uc_encode failed on item %u\n", it);
                            free(raw); return 1;
                        }
                        for (size_t k = 0; k < got; ++k) ids_out[n_tok++] = eout[k];
                        cur += take;
                    }
                }
                size_t rtw = 0;
                if (bcir_uc_decode(&uc_plan, ids_out, n_tok, dec_stk, rt_buf, 65536u * 4u, &rtw) != BCIR_UC_OK ||
                    rtw != nnb || memcmp(rt_buf, u_norm, nnb) != 0) {
                    fprintf(stderr, "uc8b_v2 round-trip mismatch on item %u\n", it);
                    free(raw); return 1;
                }
            }
        }

        uint32_t nt32 = (uint32_t)n_tok;
        for (size_t k = 0; k < n_tok; ++k) {
            bl_out[k] = tok_blen[ids_out[k]];
            na_out[k] = tok_na[ids_out[k]];
            total_bytes += bl_out[k];
        }
        total_toks += n_tok;
        fwrite(&nt32, sizeof(uint32_t), 1u, fo);
        if (n_tok > 0u) {
            fwrite(ids_out, sizeof(uint32_t), n_tok, fo);
            fwrite(bl_out, 1u, n_tok, fo);
            fwrite(na_out, 1u, n_tok, fo);
        }
        free(raw);
    }

    fclose(fi); fclose(fo);
    if (bpe) bcir_bpe_free(bpe);
    free(rules); free(rtab); free(u_work); free(u_scal); free(u_norm);
    free(bnds); free(ids_out); free(bl_out); free(na_out); free(rt_buf); free(dec_stk);
    printf("{\"mode\":\"tokenize-batch\",\"is_uc_v2\":%d,\"items\":%u,\"tokens\":%zu,\"exact_bytes\":%zu,\"roundtrip_verified\":true}\n",
           is_uc_v2, n_items, total_toks, total_bytes);
    return 0;
}

/* ============================================================================
 * Mode 8: --mode sft-windows (Track 1B Answer-Span-Masked Retrieval SFT)
 * Binary format (`SFT1` = 0x53465431u):
 *   Header: [magic, n_win, seq_len, flags] (4 x uint32_t)
 *   Per window: toks[seq_len] (u32), tgts[seq_len] (u32), mask[seq_len] (u8)
 * Strictly pre-`prealign` (`include_aux_loss = 0`), zero mid-record truncation,
 * Fisher-Yates epoch shuffle, and unified 12/8/8/8/8 5-split validation retention.
 * ============================================================================ */
static void fy_shuffle_u32(uint32_t *arr, uint32_t n, uint64_t *rng) {
    for (uint32_t i = n; i > 1u; --i) {
        uint32_t j = (uint32_t)(rng_next(rng) % (uint64_t)i);
        uint32_t tmp = arr[i - 1u];
        arr[i - 1u] = arr[j];
        arr[j] = tmp;
    }
}

static int run_sft_windows(
    slm_model *m, const char *sft_path, uint32_t batch, uint32_t steps,
    float lr, float wd, float clip, uint32_t seed, uint32_t curve_pts,
    const char *save_ckpt, const char *uc_lut_path, const char *true_lut_path,
    const char *vg_bin, const char *vt_bin, const char *vu_bin,
    const char *vd_bin, const char *vh_bin,
    double bpt_g, double bpt_t, double bpt_u, double bpt_d, double bpt_h) {
    FILE *f = fopen(sft_path, "rb");
    if (!f) { fprintf(stderr, "Failed to open SFT1 file %s\n", sft_path); return 1; }
    uint32_t hdr[4] = {0, 0, 0, 0};
    if (fread(hdr, sizeof(uint32_t), 4u, f) != 4u || hdr[0] != 0x53465431u || hdr[1] == 0u || hdr[2] < 2u) {
        fprintf(stderr, "Invalid SFT1 header in %s\n", sft_path);
        fclose(f); return 1;
    }
    uint32_t n_win = hdr[1], win_T = hdr[2], V = m->cfg.vocab;
    size_t total_cells = (size_t)n_win * (size_t)win_T;
    uint32_t *all_toks = (uint32_t *)malloc(total_cells * sizeof(uint32_t));
    uint32_t *all_tgts = (uint32_t *)malloc(total_cells * sizeof(uint32_t));
    uint8_t  *all_mask = (uint8_t *)malloc(total_cells);
    if (!all_toks || !all_tgts || !all_mask) {
        fprintf(stderr, "OOM loading SFT1 windows\n");
        free(all_toks); free(all_tgts); free(all_mask); fclose(f); return 1;
    }
    size_t tot_masked_in_file = 0;
    for (uint32_t w = 0; w < n_win; ++w) {
        uint32_t *wt = all_toks + (size_t)w * win_T;
        uint32_t *wg = all_tgts + (size_t)w * win_T;
        uint8_t  *wm = all_mask + (size_t)w * win_T;
        if (fread(wt, sizeof(uint32_t), win_T, f) != win_T ||
            fread(wg, sizeof(uint32_t), win_T, f) != win_T ||
            fread(wm, 1u, win_T, f) != win_T) {
            fprintf(stderr, "Truncated SFT1 payload at window %u\n", w);
            free(all_toks); free(all_tgts); free(all_mask); fclose(f); return 1;
        }
        size_t wm_cnt = 0;
        for (uint32_t t = 0; t < win_T; ++t) {
            if (wt[t] >= V || wg[t] >= V) {
                fprintf(stderr, "SFT1 token out of vocab range at w=%u t=%u\n", w, t);
                free(all_toks); free(all_tgts); free(all_mask); fclose(f); return 1;
            }
            if (wm[t]) wm_cnt++;
        }
        if (wm_cnt == 0u) {
            fprintf(stderr, "SFT1 window %u has 0 masked positions\n", w);
            free(all_toks); free(all_tgts); free(all_mask); fclose(f); return 1;
        }
        tot_masked_in_file += wm_cnt;
    }
    fclose(f);

    uint32_t orig_batch = m->cfg.batch, orig_seq_len = m->cfg.seq_len;
    m->step = 0u;
    size_t n_vg = 0, n_vt = 0, n_vu = 0, n_vd = 0, n_vh = 0;
    uint16_t *vg = vg_bin[0] ? load_u16_shard(vg_bin, &n_vg) : NULL;
    uint16_t *vt = vt_bin[0] ? load_u16_shard(vt_bin, &n_vt) : NULL;
    uint16_t *vu = vu_bin[0] ? load_u16_shard(vu_bin, &n_vu) : NULL;
    uint16_t *vd = vd_bin[0] ? load_u16_shard(vd_bin, &n_vd) : NULL;
    uint16_t *vh = vh_bin[0] ? load_u16_shard(vh_bin, &n_vh) : NULL;

    act_buf *ab = alloc_acts(m, batch, win_T);
    size_t N = (size_t)batch * (size_t)win_T;
    uint32_t *b_toks = (uint32_t *)malloc(N * sizeof(uint32_t));
    uint32_t *b_tgts = (uint32_t *)malloc(N * sizeof(uint32_t));
    uint8_t  *b_mask = (uint8_t *)malloc(N);
    uint32_t *perm = (uint32_t *)malloc(n_win * sizeof(uint32_t));
    for (uint32_t w = 0; w < n_win; ++w) perm[w] = w;
    uint64_t rng = 0x5F71B001ULL ^ ((uint64_t)seed * 0x9e3779b97f4a7c15ULL);
    fy_shuffle_u32(perm, n_win, &rng);

    /* Measure initial masked NLL on first min(4, ceil(n_win/batch)) batches before updates */
    uint32_t probe_b = (n_win >= batch * 4u) ? 4u : 1u;
    double init_nll_sum = 0.0;
    for (uint32_t pb = 0; pb < probe_b; ++pb) {
        for (uint32_t b = 0; b < batch; ++b) {
            uint32_t wi = (pb * batch + b) % n_win;
            memcpy(b_toks + (size_t)b * win_T, all_toks + (size_t)wi * win_T, win_T * sizeof(uint32_t));
            memcpy(b_tgts + (size_t)b * win_T, all_tgts + (size_t)wi * win_T, win_T * sizeof(uint32_t));
            memcpy(b_mask + (size_t)b * win_T, all_mask + (size_t)wi * win_T, win_T);
        }
        init_nll_sum += model_forward_backward(m, ab, b_toks, b_tgts, b_mask, batch, win_T, 0, 0, NULL).lm_loss;
    }
    double init_masked_nll = init_nll_sum / (double)probe_b;

    typedef struct { uint32_t step; size_t masked_toks; double wall_s; double tr_nll; double vg_bpb; } sft_pt;
    sft_pt curve[64];
    int n_curve = 0;
    uint32_t warm = steps / 10u + 1u;
    uint32_t log_every = (curve_pts > 0u) ? ((steps >= curve_pts) ? (steps / curve_pts) : 1u) : 0u;

    uint32_t cursor = 0u;
    size_t masked_toks_seen = 0u;
    double t0 = now_s(), eval_wall_acc = 0.0, max_gn = 0.0, last_rms = 0.0;
    int nan_inf = 0;

    for (uint32_t st = 0; st < steps; ++st) {
        float cur_lr = (st < warm) ? (lr * (float)(st + 1u) / (float)warm)
            : (lr * (0.1f + 0.9f * 0.5f * (1.0f + cosf(3.14159265f * (float)(st - warm) / (float)(steps > warm ? (steps - warm) : 1u)))));
        for (uint32_t b = 0; b < batch; ++b) {
            if (cursor >= n_win) {
                fy_shuffle_u32(perm, n_win, &rng);
                cursor = 0u;
            }
            uint32_t wi = perm[cursor++];
            memcpy(b_toks + (size_t)b * win_T, all_toks + (size_t)wi * win_T, win_T * sizeof(uint32_t));
            memcpy(b_tgts + (size_t)b * win_T, all_tgts + (size_t)wi * win_T, win_T * sizeof(uint32_t));
            memcpy(b_mask + (size_t)b * win_T, all_mask + (size_t)wi * win_T, win_T);
        }
        for (size_t i = 0; i < N; ++i) if (b_mask[i]) masked_toks_seen++;

        /* Strictly pre-prealign: include_aux_loss = 0 */
        fwd_metrics fm = model_forward_backward(m, ab, b_toks, b_tgts, b_mask, batch, win_T, 1, 0, NULL);
        double gn = adamw_step(m, cur_lr, wd, clip);
        last_rms = fm.final_rms;
        if (!isfinite(fm.lm_loss) || !isfinite(gn)) nan_inf++;
        if (gn > max_gn) max_gn = gn;

        if (log_every > 0u && ((st + 1u) % log_every == 0u || st + 1u == steps) && n_curve < 64) {
            double te0 = now_s();
            double wn = te0 - t0 - eval_wall_acc;
            eval_res cg = vg ? eval_shard(m, vg, n_vg, orig_batch, orig_seq_len, 4u, bpt_g, NULL) : (eval_res){0};
            eval_wall_acc += (now_s() - te0);
            curve[n_curve++] = (sft_pt){ st + 1u, masked_toks_seen, wn, fm.lm_loss, cg.bpb };
        }
    }
    double train_wall = now_s() - t0 - eval_wall_acc;
    double train_rss_mib = peak_rss_mib();

    /* Measure final masked NLL on exact same probe batches */
    double final_nll_sum = 0.0;
    for (uint32_t pb = 0; pb < probe_b; ++pb) {
        for (uint32_t b = 0; b < batch; ++b) {
            uint32_t wi = (pb * batch + b) % n_win;
            memcpy(b_toks + (size_t)b * win_T, all_toks + (size_t)wi * win_T, win_T * sizeof(uint32_t));
            memcpy(b_tgts + (size_t)b * win_T, all_tgts + (size_t)wi * win_T, win_T * sizeof(uint32_t));
            memcpy(b_mask + (size_t)b * win_T, all_mask + (size_t)wi * win_T, win_T);
        }
        final_nll_sum += model_forward_backward(m, ab, b_toks, b_tgts, b_mask, batch, win_T, 0, 0, NULL).lm_loss;
    }
    double final_masked_nll = final_nll_sum / (double)probe_b;

    free_acts(ab, m->cfg.layers);
    free(b_toks); free(b_tgts); free(b_mask); free(perm);
    free(all_toks); free(all_tgts); free(all_mask);

    /* Restore original eval batch/seq_len before saving & running unified 12/8/8/8/8 eval */
    m->cfg.batch = orig_batch;
    m->cfg.seq_len = orig_seq_len;
    if (save_ckpt[0]) {
        if (!slm_model_save(m, save_ckpt)) {
            fprintf(stderr, "Failed saving SFT checkpoint %s\n", save_ckpt);
            free(vg); free(vt); free(vu); free(vd); free(vh); return 1;
        }
    }
    slm_model m_eval;
    slm_model *me = m;
    if (save_ckpt[0]) {
        if (!slm_model_load(&m_eval, save_ckpt, m->pool, uc_lut_path)) {
            fprintf(stderr, "SFT checkpoint reload verification failed!\n");
            free(vg); free(vt); free(vu); free(vd); free(vh); return 1;
        }
        if (m_eval.cfg.use_uc_aux && true_lut_path[0]) {
            if (!slm_load_aux_lut(&m_eval, true_lut_path)) {
                fprintf(stderr, "SFT reload true aux LUT failed!\n");
                slm_model_free(&m_eval);
                free(vg); free(vt); free(vu); free(vd); free(vh); return 1;
            }
        }
        me = &m_eval;
    }

    act_buf *ab_e = alloc_acts(me, orig_batch, orig_seq_len);
    eval_res eg = vg ? eval_shard(me, vg, n_vg, orig_batch, orig_seq_len, 12u, bpt_g, ab_e) : (eval_res){0};
    eval_res et = vt ? eval_shard(me, vt, n_vt, orig_batch, orig_seq_len, 8u, bpt_t, ab_e) : (eval_res){0};
    eval_res eu = vu ? eval_shard(me, vu, n_vu, orig_batch, orig_seq_len, 8u, bpt_u, ab_e) : (eval_res){0};
    eval_res ed = vd ? eval_shard(me, vd, n_vd, orig_batch, orig_seq_len, 8u, bpt_d, ab_e) : (eval_res){0};
    eval_res eh = vh ? eval_shard(me, vh, n_vh, orig_batch, orig_seq_len, 8u, bpt_h, ab_e) : (eval_res){0};
    free_acts(ab_e, me->cfg.layers);
    if (me == &m_eval) slm_model_free(&m_eval);
    free(vg); free(vt); free(vu); free(vd); free(vh);

    size_t total_toks_seen = (size_t)steps * N;
    printf("{\n  \"mode\":\"sft-windows\",\"arm\":\"%s\",\"seed\":%u,\"lr\":%.6g,\"f16c_opt\":%s,\n",
           slm_arm_name(m->cfg.arm), seed, lr, m->cfg.use_f16c_opt ? "true" : "false");
    printf("  \"params\":%zu,\"uc_params\":%zu,\"n_windows\":%u,\"win_seq_len\":%u,\"batch\":%u,\"steps\":%u,\n",
           m->n_params, m->n_uc_params, n_win, win_T, batch, steps);
    printf("  \"file_masked_fraction\":%.4f,\"total_tokens_trained\":%zu,\"masked_tokens_trained\":%zu,\n",
           (double)tot_masked_in_file / (double)total_cells, total_toks_seen, masked_toks_seen);
    printf("  \"train_wall_s\":%.3f,\"train_tok_s\":%.1f,\"init_masked_nll\":%.5f,\"final_masked_nll\":%.5f,\n",
           train_wall, train_wall > 0.0 ? (double)total_toks_seen / train_wall : 0.0,
           init_masked_nll, final_masked_nll);
    printf("  \"val_general\":{\"nll\":%.5f,\"bpb\":%.5f,\"aux_gc_acc\":%.4f,\"aux_wb_acc\":%.4f,\"aux_uca_acc\":%.4f},\n",
           eg.lm_nll, eg.bpb, eg.aux_gc_acc, eg.aux_wb_acc, eg.aux_uca_acc);
    printf("  \"val_tech\":{\"nll\":%.5f,\"bpb\":%.5f},\n", et.lm_nll, et.bpb);
    printf("  \"val_unicode_rich\":{\"nll\":%.5f,\"bpb\":%.5f},\n", eu.lm_nll, eu.bpb);
    printf("  \"val_diacritic\":{\"nll\":%.5f,\"bpb\":%.5f},\n", ed.lm_nll, ed.bpb);
    printf("  \"val_homoglyph\":{\"nll\":%.5f,\"bpb\":%.5f},\n", eh.lm_nll, eh.bpb);
    printf("  \"health\":{\"max_grad_norm\":%.4f,\"final_act_rms\":%.4f,\"nan_inf\":%d,"
           "\"train_rss_mib\":%.1f,\"rss_mib\":%.1f,\"state_bytes_4k\":%zu},\n",
           max_gn, last_rms, nan_inf, train_rss_mib, peak_rss_mib(), slm_state_bytes_at_context(&m->cfg, 4096u));
    printf("  \"curve\":[\n");
    for (int c = 0; c < n_curve; ++c) {
        printf("    {\"step\":%u,\"masked_toks\":%zu,\"wall_s\":%.2f,\"tr_nll\":%.5f,\"vg_bpb\":%.5f}%s\n",
               curve[c].step, curve[c].masked_toks, curve[c].wall_s, curve[c].tr_nll, curve[c].vg_bpb,
               (c + 1 < n_curve) ? "," : "");
    }
    printf("  ]\n}\n");
    return (nan_inf == 0) ? 0 : 1;
}

/* ============================================================================
 * Mode 9: --mode distill-slm5 (Track 1B SLM-5 Relational-Gram Distillation)
 * Binary format (`DSL1` = 0x44534C31u):
 *   Header: [magic, n_items, max_T, dim_out] (4 x uint32_t)
 *   Per item: item_len (u32), toks[max_T] (u32), teacher_unit[dim_out] (f32)
 * Projection binary (`PRJ1` = 0x50524A31u):
 *   Header: [magic, dim_out, d, 0] (4 x uint32_t), then W[dim_out * d] (f32)
 * ============================================================================ */
static double adamw_step_dense(float *P, float *G, float *m1, float *m2, size_t n,
                               uint64_t step, float lr, float wd, float clip_norm) {
    double gsq = 0.0;
    for (size_t i = 0; i < n; ++i) gsq += (double)G[i] * (double)G[i];
    double gnorm = sqrt(gsq);
    float scale = (clip_norm > 0.0f && gnorm > (double)clip_norm) ? (float)((double)clip_norm / gnorm) : 1.0f;
    const float b1 = 0.9f, b2 = 0.95f, eps = 1e-8f;
    float inv_bc1 = 1.0f / (1.0f - powf(b1, (float)step));
    float inv_bc2 = 1.0f / (1.0f - powf(b2, (float)step));
    for (size_t i = 0; i < n; ++i) {
        float g = G[i] * scale;
        float v1 = b1 * m1[i] + (1.0f - b1) * g;
        float v2 = b2 * m2[i] + (1.0f - b2) * g * g;
        m1[i] = v1; m2[i] = v2;
        float mhat = v1 * inv_bc1;
        float vhat = v2 * inv_bc2;
        P[i] = P[i] * (1.0f - lr * wd) - lr * mhat / (sqrtf(vhat) + eps);
    }
    return gnorm;
}

static int run_distill_slm5(
    slm_model *m, const char *distill_path, uint32_t batch, uint32_t steps,
    float lr, float proj_lr, float wd, float clip, uint32_t seed,
    int pool_mean, int freeze_backbone,
    double w_gram, double w_xgram, double w_nce, double tau,
    const char *init_proj_path, const char *save_proj_path, const char *save_ckpt) {
    FILE *f = fopen(distill_path, "rb");
    if (!f) { fprintf(stderr, "Failed to open DSL1 file %s\n", distill_path); return 1; }
    uint32_t hdr[4] = {0, 0, 0, 0};
    if (fread(hdr, sizeof(uint32_t), 4u, f) != 4u || hdr[0] != 0x44534C31u ||
        hdr[1] == 0u || hdr[2] == 0u || hdr[3] == 0u) {
        fprintf(stderr, "Invalid DSL1 header in %s\n", distill_path);
        fclose(f); return 1;
    }
    uint32_t n_items = hdr[1], max_T = hdr[2], D = hdr[3];
    uint32_t V = m->cfg.vocab, d = m->cfg.d;
    if (batch > n_items) batch = n_items;

    uint32_t *all_lens = (uint32_t *)malloc(n_items * sizeof(uint32_t));
    uint32_t *all_toks = (uint32_t *)malloc((size_t)n_items * max_T * sizeof(uint32_t));
    float *all_teach   = (float *)malloc((size_t)n_items * D * sizeof(float));
    if (!all_lens || !all_toks || !all_teach) {
        fprintf(stderr, "OOM loading DSL1 dataset\n");
        free(all_lens); free(all_toks); free(all_teach); fclose(f); return 1;
    }
    for (uint32_t i = 0; i < n_items; ++i) {
        uint32_t L = 0u;
        uint32_t *it = all_toks + (size_t)i * max_T;
        float *tv = all_teach + (size_t)i * D;
        if (fread(&L, sizeof(uint32_t), 1u, f) != 1u || L == 0u || L > max_T ||
            fread(it, sizeof(uint32_t), max_T, f) != max_T ||
            fread(tv, sizeof(float), D, f) != D) {
            fprintf(stderr, "Truncated/invalid DSL1 record %u\n", i);
            free(all_lens); free(all_toks); free(all_teach); fclose(f); return 1;
        }
        all_lens[i] = L;
        for (uint32_t t = 0; t < max_T; ++t) {
            if (it[t] >= V) {
                fprintf(stderr, "DSL1 token out of vocab range at item=%u t=%u\n", i, t);
                free(all_lens); free(all_toks); free(all_teach); fclose(f); return 1;
            }
        }
        /* Re-normalize teacher row in FP64 to unit length */
        double ss = 0.0;
        for (uint32_t k = 0; k < D; ++k) ss += (double)tv[k] * (double)tv[k];
        if (ss > 0.0) {
            double inv = 1.0 / sqrt(ss);
            for (uint32_t k = 0; k < D; ++k) tv[k] = (float)((double)tv[k] * inv);
        }
    }
    fclose(f);

    size_t n_w = (size_t)D * (size_t)d;
    float *W  = (float *)malloc(n_w * sizeof(float));
    float *dW = (float *)calloc(n_w, sizeof(float));
    float *m1W = (float *)calloc(n_w, sizeof(float));
    float *m2W = (float *)calloc(n_w, sizeof(float));
    uint64_t rng = 0xD15751A5ULL ^ ((uint64_t)seed * 0x9e3779b97f4a7c15ULL);

    if (init_proj_path && init_proj_path[0]) {
        FILE *pf = fopen(init_proj_path, "rb");
        uint32_t ph[4] = {0, 0, 0, 0};
        if (!pf || fread(ph, sizeof(uint32_t), 4u, pf) != 4u ||
            ph[0] != 0x50524A31u || ph[1] != D || ph[2] != d ||
            fread(W, sizeof(float), n_w, pf) != n_w) {
            fprintf(stderr, "Failed loading PRJ1 init projection %s\n", init_proj_path);
            if (pf) fclose(pf);
            free(W); free(dW); free(m1W); free(m2W);
            free(all_lens); free(all_toks); free(all_teach); return 1;
        }
        fclose(pf);
    } else {
        float sc = 1.0f / sqrtf((float)d);
        for (size_t i = 0; i < n_w; ++i) W[i] = rng_normal(&rng) * sc;
    }

    uint32_t orig_batch = m->cfg.batch, orig_seq_len = m->cfg.seq_len;
    m->step = 0u;
    act_buf *ab = alloc_acts(m, batch, max_T);
    uint32_t *b_toks = (uint32_t *)malloc((size_t)batch * max_T * sizeof(uint32_t));
    uint32_t *b_lens = (uint32_t *)malloc((size_t)batch * sizeof(uint32_t));
    float *b_teach   = (float *)malloc((size_t)batch * D * sizeof(float));
    uint32_t *perm   = (uint32_t *)malloc(n_items * sizeof(uint32_t));
    for (uint32_t i = 0; i < n_items; ++i) perm[i] = i;
    fy_shuffle_u32(perm, n_items, &rng);

    /* Probe initial metrics on 4 fixed batches */
    uint32_t n_probe = (n_items >= batch * 4u) ? 4u : 1u;
    distill_metrics dm_init;
    memset(&dm_init, 0, sizeof(dm_init));
    for (uint32_t pb = 0; pb < n_probe; ++pb) {
        for (uint32_t b = 0; b < batch; ++b) {
            uint32_t idx = (pb * batch + b) % n_items;
            b_lens[b] = all_lens[idx];
            memcpy(b_toks + (size_t)b * max_T, all_toks + (size_t)idx * max_T, max_T * sizeof(uint32_t));
            memcpy(b_teach + (size_t)b * D, all_teach + (size_t)idx * D, D * sizeof(float));
        }
        distill_metrics dmp = slm5_distill_fwd_bwd(m, ab, b_toks, b_lens, b_teach, W, NULL,
                                                   batch, max_T, D, pool_mean, 0, 0,
                                                   w_gram, w_xgram, w_nce, tau);
        dm_init.gram_loss  += dmp.gram_loss / (double)n_probe;
        dm_init.xgram_loss += dmp.xgram_loss / (double)n_probe;
        dm_init.nce_loss   += dmp.nce_loss / (double)n_probe;
        dm_init.total_loss += dmp.total_loss / (double)n_probe;
        dm_init.mean_abs_off_diag += dmp.mean_abs_off_diag / (double)n_probe;
        dm_init.mean_pos_cos      += dmp.mean_pos_cos / (double)n_probe;
    }

    float eff_proj_lr = (proj_lr > 0.0f) ? proj_lr : lr;
    uint32_t warm = steps / 10u + 1u;
    uint32_t cursor = 0u;
    int nan_inf = 0;
    double max_gn_w = 0.0, max_gn_b = 0.0;
    typedef struct { uint32_t step; double gram; double xgram; double nce; double total; double off_abs; double pos_cos; } dpt;
    dpt curve[32]; int n_curve = 0;
    uint32_t log_every = (steps >= 8u) ? (steps / 8u) : 1u;

    double t0 = now_s();
    for (uint32_t st = 0; st < steps; ++st) {
        float mul = (st < warm) ? ((float)(st + 1u) / (float)warm)
            : (0.1f + 0.9f * 0.5f * (1.0f + cosf(3.14159265f * (float)(st - warm) / (float)(steps > warm ? (steps - warm) : 1u))));
        if (cursor + batch > n_items) {
            fy_shuffle_u32(perm, n_items, &rng);
            cursor = 0u;
        }
        for (uint32_t b = 0; b < batch; ++b) {
            uint32_t idx = perm[cursor++];
            b_lens[b] = all_lens[idx];
            memcpy(b_toks + (size_t)b * max_T, all_toks + (size_t)idx * max_T, max_T * sizeof(uint32_t));
            memcpy(b_teach + (size_t)b * D, all_teach + (size_t)idx * D, D * sizeof(float));
        }
        distill_metrics dm = slm5_distill_fwd_bwd(m, ab, b_toks, b_lens, b_teach, W, dW,
                                                  batch, max_T, D, pool_mean, 1,
                                                  freeze_backbone ? 0 : 1,
                                                  w_gram, w_xgram, w_nce, tau);
        double gnw = adamw_step_dense(W, dW, m1W, m2W, n_w, (uint64_t)(st + 1u), eff_proj_lr * mul, wd, clip);
        double gnb = 0.0;
        if (!freeze_backbone) gnb = adamw_step(m, lr * mul, wd, clip);
        if (!isfinite(dm.total_loss) || !isfinite(gnw) || !isfinite(gnb)) nan_inf++;
        if (gnw > max_gn_w) max_gn_w = gnw;
        if (gnb > max_gn_b) max_gn_b = gnb;
        if (((st + 1u) % log_every == 0u || st + 1u == steps) && n_curve < 32) {
            curve[n_curve++] = (dpt){ st + 1u, dm.gram_loss, dm.xgram_loss, dm.nce_loss,
                                      dm.total_loss, dm.mean_abs_off_diag, dm.mean_pos_cos };
        }
    }
    double wall_s = now_s() - t0;

    /* Probe final metrics on exact same 4 fixed batches */
    distill_metrics dm_fin;
    memset(&dm_fin, 0, sizeof(dm_fin));
    for (uint32_t pb = 0; pb < n_probe; ++pb) {
        for (uint32_t b = 0; b < batch; ++b) {
            uint32_t idx = (pb * batch + b) % n_items;
            b_lens[b] = all_lens[idx];
            memcpy(b_toks + (size_t)b * max_T, all_toks + (size_t)idx * max_T, max_T * sizeof(uint32_t));
            memcpy(b_teach + (size_t)b * D, all_teach + (size_t)idx * D, D * sizeof(float));
        }
        distill_metrics dmp = slm5_distill_fwd_bwd(m, ab, b_toks, b_lens, b_teach, W, NULL,
                                                   batch, max_T, D, pool_mean, 0, 0,
                                                   w_gram, w_xgram, w_nce, tau);
        dm_fin.gram_loss  += dmp.gram_loss / (double)n_probe;
        dm_fin.xgram_loss += dmp.xgram_loss / (double)n_probe;
        dm_fin.nce_loss   += dmp.nce_loss / (double)n_probe;
        dm_fin.total_loss += dmp.total_loss / (double)n_probe;
        dm_fin.mean_abs_off_diag += dmp.mean_abs_off_diag / (double)n_probe;
        dm_fin.mean_pos_cos      += dmp.mean_pos_cos / (double)n_probe;
    }

    if (save_proj_path && save_proj_path[0]) {
        FILE *pf = fopen(save_proj_path, "wb");
        if (!pf) {
            fprintf(stderr, "Failed opening PRJ1 output %s\n", save_proj_path);
            free_acts(ab, m->cfg.layers);
            free(W); free(dW); free(m1W); free(m2W);
            free(b_toks); free(b_lens); free(b_teach); free(perm);
            free(all_lens); free(all_toks); free(all_teach); return 1;
        }
        uint32_t ph[4] = { 0x50524A31u, D, d, 0u };
        fwrite(ph, sizeof(uint32_t), 4u, pf);
        fwrite(W, sizeof(float), n_w, pf);
        fclose(pf);
    }

    m->cfg.batch = orig_batch;
    m->cfg.seq_len = orig_seq_len;
    if (!freeze_backbone && save_ckpt && save_ckpt[0]) {
        if (!slm_model_save(m, save_ckpt)) {
            fprintf(stderr, "Failed saving distilled backbone ckpt %s\n", save_ckpt);
            free_acts(ab, m->cfg.layers);
            free(W); free(dW); free(m1W); free(m2W);
            free(b_toks); free(b_lens); free(b_teach); free(perm);
            free(all_lens); free(all_toks); free(all_teach); return 1;
        }
    }

    printf("{\n  \"mode\":\"distill-slm5\",\"arm\":\"%s\",\"seed\":%u,\"pool\":\"%s\",\"freeze_backbone\":%s,\n",
           slm_arm_name(m->cfg.arm), seed, pool_mean ? "mean" : "last", freeze_backbone ? "true" : "false");
    printf("  \"n_items\":%u,\"max_T\":%u,\"dim_in\":%u,\"dim_out\":%u,\"batch\":%u,\"steps\":%u,\n",
           n_items, max_T, d, D, batch, steps);
    printf("  \"weights\":{\"w_gram\":%.4f,\"w_xgram\":%.4f,\"w_nce\":%.4f,\"tau\":%.4f},\n",
           w_gram, w_xgram, w_nce, tau);
    printf("  \"lr\":%.6g,\"proj_lr\":%.6g,\"wall_s\":%.3f,\"peak_rss_mib\":%.1f,\n",
           lr, eff_proj_lr, wall_s, peak_rss_mib());
    printf("  \"init\":{\"gram_loss\":%.6f,\"xgram_loss\":%.6f,\"nce_loss\":%.6f,\"total_loss\":%.6f,\"mean_abs_off_diag\":%.6f,\"mean_pos_cos\":%.6f},\n",
           dm_init.gram_loss, dm_init.xgram_loss, dm_init.nce_loss, dm_init.total_loss, dm_init.mean_abs_off_diag, dm_init.mean_pos_cos);
    printf("  \"final\":{\"gram_loss\":%.6f,\"xgram_loss\":%.6f,\"nce_loss\":%.6f,\"total_loss\":%.6f,\"mean_abs_off_diag\":%.6f,\"mean_pos_cos\":%.6f},\n",
           dm_fin.gram_loss, dm_fin.xgram_loss, dm_fin.nce_loss, dm_fin.total_loss, dm_fin.mean_abs_off_diag, dm_fin.mean_pos_cos);
    printf("  \"health\":{\"max_grad_norm_w\":%.4f,\"max_grad_norm_backbone\":%.4f,\"nan_inf\":%d},\n",
           max_gn_w, max_gn_b, nan_inf);
    printf("  \"curve\":[\n");
    for (int c = 0; c < n_curve; ++c) {
        printf("    {\"step\":%u,\"gram\":%.6f,\"xgram\":%.6f,\"nce\":%.6f,\"total\":%.6f,\"off_abs\":%.6f,\"pos_cos\":%.6f}%s\n",
               curve[c].step, curve[c].gram, curve[c].xgram, curve[c].nce, curve[c].total,
               curve[c].off_abs, curve[c].pos_cos, (c + 1 < n_curve) ? "," : "");
    }
    printf("  ]\n}\n");

    free_acts(ab, m->cfg.layers);
    free(W); free(dW); free(m1W); free(m2W);
    free(b_toks); free(b_lens); free(b_teach); free(perm);
    free(all_lens); free(all_toks); free(all_teach);
    return (nan_inf == 0) ? 0 : 1;
}

/* ============================================================================
 * Main CLI Entrypoint
 * ============================================================================ */
int main(int argc, char **argv) {
    const char *mode = "lm";
    const char *arm_s = "OPT-H1";
    const char *train_bin = "", *vg_bin = "", *vt_bin = "", *vu_bin = "", *vd_bin = "", *vh_bin = "";
    const char *uc_lut_path = "", *true_lut_path = "", *uc_img_path = "", *uc_sha_hex = "";
    const char *save_ckpt = "", *load_ckpt = "", *tok_json = "";
    const char *windows_bin = "", *dump_hidden = "", *text_in = "", *tok_out = "";
    const char *sft_bin = "", *distill_bin = "", *init_proj = "", *save_proj = "";
    const char *pool_hidden = "last";
    uint32_t vocab = 8192u, d = 192u, heads = 6u, kv_heads = 3u, layers = 8u, match_ff = 512u;
    uint32_t batch = 4u, seq_len = 256u, steps = 160u, seed = 101u, threads = 2u, curve_pts = 5u;
    int use_f16c = 1, eval_extrap = 0, bench_dec = 0, is_uc_v2 = 0, sweep_eval = 0, freeze_backbone = 0;
    float lr = 2e-3f, proj_lr = -1.0f, wd = 0.1f, clip = 1.0f, aux_w = -1.0f, uc_gate = -1.0f;
    double bpt_g = 3.2, bpt_t = 2.8, bpt_u = 3.0, bpt_d = 2.2, bpt_h = 2.15;
    double w_gram = 1.0, w_xgram = 0.0, w_nce = 0.0, tau = 0.07;

    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--gradcheck") == 0) mode = "gradcheck";
        else if (strcmp(argv[i], "--mode") == 0 && i + 1 < argc) mode = argv[++i];
        else if (strcmp(argv[i], "--arm") == 0 && i + 1 < argc) arm_s = argv[++i];
        else if (strcmp(argv[i], "--vocab") == 0 && i + 1 < argc) vocab = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--d") == 0 && i + 1 < argc) d = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--heads") == 0 && i + 1 < argc) heads = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--kv-heads") == 0 && i + 1 < argc) kv_heads = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--layers") == 0 && i + 1 < argc) layers = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--match-ff") == 0 && i + 1 < argc) match_ff = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--batch") == 0 && i + 1 < argc) batch = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--seq-len") == 0 && i + 1 < argc) seq_len = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--steps") == 0 && i + 1 < argc) steps = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--curve-points") == 0 && i + 1 < argc) curve_pts = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--lr") == 0 && i + 1 < argc) lr = (float)atof(argv[++i]);
        else if (strcmp(argv[i], "--proj-lr") == 0 && i + 1 < argc) proj_lr = (float)atof(argv[++i]);
        else if (strcmp(argv[i], "--wd") == 0 && i + 1 < argc) wd = (float)atof(argv[++i]);
        else if (strcmp(argv[i], "--aux-w") == 0 && i + 1 < argc) aux_w = (float)atof(argv[++i]);
        else if (strcmp(argv[i], "--uc-gate") == 0 && i + 1 < argc) uc_gate = (float)atof(argv[++i]);
        else if (strcmp(argv[i], "--seed") == 0 && i + 1 < argc) seed = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--threads") == 0 && i + 1 < argc) threads = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--fp32-opt") == 0) use_f16c = 0;
        else if (strcmp(argv[i], "--f16c-opt") == 0) use_f16c = 1;
        else if (strcmp(argv[i], "--eval-extrap") == 0) eval_extrap = 1;
        else if (strcmp(argv[i], "--bench-decode") == 0) bench_dec = 1;
        else if (strcmp(argv[i], "--is-uc-v2") == 0) is_uc_v2 = 1;
        else if (strcmp(argv[i], "--sweep-eval") == 0) sweep_eval = 1;
        else if (strcmp(argv[i], "--freeze-backbone") == 0 && i + 1 < argc) freeze_backbone = atoi(argv[++i]);
        else if (strcmp(argv[i], "--pool-hidden") == 0 && i + 1 < argc) pool_hidden = argv[++i];
        else if (strcmp(argv[i], "--w-gram") == 0 && i + 1 < argc) w_gram = atof(argv[++i]);
        else if (strcmp(argv[i], "--w-xgram") == 0 && i + 1 < argc) w_xgram = atof(argv[++i]);
        else if (strcmp(argv[i], "--w-nce") == 0 && i + 1 < argc) w_nce = atof(argv[++i]);
        else if (strcmp(argv[i], "--tau") == 0 && i + 1 < argc) tau = atof(argv[++i]);
        else if (strcmp(argv[i], "--train-bin") == 0 && i + 1 < argc) train_bin = argv[++i];
        else if (strcmp(argv[i], "--val-gen-bin") == 0 && i + 1 < argc) vg_bin = argv[++i];
        else if (strcmp(argv[i], "--val-tech-bin") == 0 && i + 1 < argc) vt_bin = argv[++i];
        else if (strcmp(argv[i], "--val-uc-bin") == 0 && i + 1 < argc) vu_bin = argv[++i];
        else if (strcmp(argv[i], "--val-dia-bin") == 0 && i + 1 < argc) vd_bin = argv[++i];
        else if (strcmp(argv[i], "--val-hom-bin") == 0 && i + 1 < argc) vh_bin = argv[++i];
        else if (strcmp(argv[i], "--bpt-gen") == 0 && i + 1 < argc) bpt_g = atof(argv[++i]);
        else if (strcmp(argv[i], "--bpt-tech") == 0 && i + 1 < argc) bpt_t = atof(argv[++i]);
        else if (strcmp(argv[i], "--bpt-uc") == 0 && i + 1 < argc) bpt_u = atof(argv[++i]);
        else if (strcmp(argv[i], "--bpt-dia") == 0 && i + 1 < argc) bpt_d = atof(argv[++i]);
        else if (strcmp(argv[i], "--bpt-hom") == 0 && i + 1 < argc) bpt_h = atof(argv[++i]);
        else if (strcmp(argv[i], "--uc-lut") == 0 && i + 1 < argc) uc_lut_path = argv[++i];
        else if (strcmp(argv[i], "--true-lut") == 0 && i + 1 < argc) true_lut_path = argv[++i];
        else if (strcmp(argv[i], "--uc-image") == 0 && i + 1 < argc) uc_img_path = argv[++i];
        else if (strcmp(argv[i], "--uc-sha") == 0 && i + 1 < argc) uc_sha_hex = argv[++i];
        else if (strcmp(argv[i], "--save-ckpt") == 0 && i + 1 < argc) save_ckpt = argv[++i];
        else if (strcmp(argv[i], "--load-ckpt") == 0 && i + 1 < argc) load_ckpt = argv[++i];
        else if (strcmp(argv[i], "--tokenizer") == 0 && i + 1 < argc) tok_json = argv[++i];
        else if (strcmp(argv[i], "--windows-bin") == 0 && i + 1 < argc) windows_bin = argv[++i];
        else if (strcmp(argv[i], "--dump-hidden") == 0 && i + 1 < argc) dump_hidden = argv[++i];
        else if (strcmp(argv[i], "--text-in") == 0 && i + 1 < argc) text_in = argv[++i];
        else if (strcmp(argv[i], "--tok-out") == 0 && i + 1 < argc) tok_out = argv[++i];
        else if (strcmp(argv[i], "--sft-bin") == 0 && i + 1 < argc) sft_bin = argv[++i];
        else if (strcmp(argv[i], "--distill-bin") == 0 && i + 1 < argc) distill_bin = argv[++i];
        else if (strcmp(argv[i], "--init-proj") == 0 && i + 1 < argc) init_proj = argv[++i];
        else if (strcmp(argv[i], "--save-proj") == 0 && i + 1 < argc) save_proj = argv[++i];
    }

    if (uc_img_path[0] && uc_sha_hex[0]) {
        if (!load_global_uc_view(uc_img_path, uc_sha_hex)) {
            fprintf(stderr, "Failed to open UC-8b image %s\n", uc_img_path);
            return 1;
        }
    }

    if (strcmp(mode, "gradcheck") == 0) return run_gradcheck_all(uc_lut_path);
    if (strcmp(mode, "tokenize-batch") == 0) return run_tokenize_batch(tok_json, is_uc_v2, text_in, tok_out);

    size_t pbytes = bcir_tensor_pool_size(threads);
    void *pmem = malloc(pbytes);
    bcir_tensor_pool *pool = bcir_tensor_pool_init(pmem, pbytes, threads);
    int pool_mean = (strcmp(pool_hidden, "mean") == 0) ? 1 : 0;

    /* Mode: eval-ckpt, verify-slm6, eval-windows, sft-windows, or distill-slm5 */
    if (strcmp(mode, "eval-ckpt") == 0 || strcmp(mode, "verify-slm6") == 0 ||
        strcmp(mode, "eval-windows") == 0 || strcmp(mode, "sft-windows") == 0 ||
        strcmp(mode, "distill-slm5") == 0) {
        slm_model m;
        if (!slm_model_load(&m, load_ckpt, pool, uc_lut_path)) {
            fprintf(stderr, "Failed loading checkpoint %s\n", load_ckpt);
            bcir_tensor_pool_stop(pool); free(pmem); return 1;
        }
        if (m.cfg.use_uc_aux && true_lut_path[0]) {
            if (!slm_load_aux_lut(&m, true_lut_path)) {
                fprintf(stderr, "Failed loading true aux LUT %s\n", true_lut_path);
                slm_model_free(&m); bcir_tensor_pool_stop(pool); free(pmem); return 1;
            }
        }
        if (strcmp(mode, "sft-windows") == 0) {
            if (m.cfg.use_f16c_opt != use_f16c) {
                fprintf(stderr, "Error: sft-windows optimizer precision mismatch (ckpt=%d vs requested=%d)\n",
                        m.cfg.use_f16c_opt, use_f16c);
                slm_model_free(&m); bcir_tensor_pool_stop(pool); free(pmem); return 1;
            }
            int rc = run_sft_windows(&m, sft_bin, batch, steps, lr, wd, clip, seed, curve_pts,
                                     save_ckpt, uc_lut_path, true_lut_path,
                                     vg_bin, vt_bin, vu_bin, vd_bin, vh_bin,
                                     bpt_g, bpt_t, bpt_u, bpt_d, bpt_h);
            slm_model_free(&m); bcir_tensor_pool_stop(pool); free(pmem);
            return rc;
        }
        if (strcmp(mode, "distill-slm5") == 0) {
            if (!freeze_backbone && m.cfg.use_f16c_opt != use_f16c) {
                fprintf(stderr, "Error: distill-slm5 optimizer precision mismatch (ckpt=%d vs requested=%d)\n",
                        m.cfg.use_f16c_opt, use_f16c);
                slm_model_free(&m); bcir_tensor_pool_stop(pool); free(pmem); return 1;
            }
            int distill_pool_mean = (strcmp(pool_hidden, "last") == 0) ? 0 : 1;
            int rc = run_distill_slm5(&m, distill_bin, batch, steps, lr, proj_lr, wd, clip, seed,
                                      distill_pool_mean, freeze_backbone,
                                      w_gram, w_xgram, w_nce, tau,
                                      init_proj, save_proj, save_ckpt);
            slm_model_free(&m); bcir_tensor_pool_stop(pool); free(pmem);
            return rc;
        }
        if (strcmp(mode, "eval-windows") == 0) {
            int rc = run_eval_windows(&m, windows_bin, dump_hidden, pool_mean);
            slm_model_free(&m); bcir_tensor_pool_stop(pool); free(pmem);
            return rc;
        }
        if (strcmp(mode, "verify-slm6") == 0) {
            size_t nv = 0; uint16_t *vg = load_u16_shard(vg_bin, &nv);
            int rc = run_verify_slm6(&m, vg, nv, tok_json, is_uc_v2);
            free(vg); slm_model_free(&m); bcir_tensor_pool_stop(pool); free(pmem);
            return rc;
        }
        size_t ng = 0, nt = 0, nu = 0, nd = 0, nh = 0;
        uint16_t *vg = vg_bin[0] ? load_u16_shard(vg_bin, &ng) : NULL;
        uint16_t *vt = vt_bin[0] ? load_u16_shard(vt_bin, &nt) : NULL;
        uint16_t *vu = vu_bin[0] ? load_u16_shard(vu_bin, &nu) : NULL;
        uint16_t *vd = vd_bin[0] ? load_u16_shard(vd_bin, &nd) : NULL;
        uint16_t *vh = vh_bin[0] ? load_u16_shard(vh_bin, &nh) : NULL;

        act_buf *ab_e = alloc_acts(&m, m.cfg.batch, m.cfg.seq_len);
        eval_res eg = eval_shard(&m, vg, ng, m.cfg.batch, m.cfg.seq_len, 12u, bpt_g, ab_e);
        eval_res et = eval_shard(&m, vt, nt, m.cfg.batch, m.cfg.seq_len, 8u, bpt_t, ab_e);
        eval_res eu = eval_shard(&m, vu, nu, m.cfg.batch, m.cfg.seq_len, 8u, bpt_u, ab_e);
        eval_res ed = eval_shard(&m, vd, nd, m.cfg.batch, m.cfg.seq_len, 8u, bpt_d, ab_e);
        eval_res eh = eval_shard(&m, vh, nh, m.cfg.batch, m.cfg.seq_len, 8u, bpt_h, ab_e);
        free_acts(ab_e, m.cfg.layers);

        double dc_c = 0.0, dc_asm = 0.0, dc_f16 = 0.0, dc_cos = 0.0, uc_us = 0.0;
        if (bench_dec && vg && ng > 128u) {
            run_real_decode_bench(&m, vg, 32u, 48u, &dc_c, &dc_asm, &dc_f16, &dc_cos, &uc_us);
        }
        printf("{\n  \"mode\":\"eval-ckpt\",\"arm\":\"%s\",\"params\":%zu,\"uc_params\":%zu,\n"
               "  \"val_general\":{\"nll\":%.5f,\"bpb\":%.5f,\"aux_gc_acc\":%.4f,\"aux_wb_acc\":%.4f,\"aux_uca_acc\":%.4f},\n"
               "  \"val_tech\":{\"nll\":%.5f,\"bpb\":%.5f},\n"
               "  \"val_unicode_rich\":{\"nll\":%.5f,\"bpb\":%.5f},\n"
               "  \"val_diacritic\":{\"nll\":%.5f,\"bpb\":%.5f},\n"
               "  \"val_homoglyph\":{\"nll\":%.5f,\"bpb\":%.5f},\n"
               "  \"decode\":{\"fp32_c_tok_s\":%.2f,\"fp32_asm_tok_s\":%.2f,\"f16c_tok_s\":%.2f,"
               "\"logit_cosine\":%.6f,\"uc_feat_us_per_tok\":%.3f,\"state_bytes_4k\":%zu}\n}\n",
               slm_arm_name(m.cfg.arm), m.n_params, m.n_uc_params,
               eg.lm_nll, eg.bpb, eg.aux_gc_acc, eg.aux_wb_acc, eg.aux_uca_acc,
               et.lm_nll, et.bpb, eu.lm_nll, eu.bpb, ed.lm_nll, ed.bpb, eh.lm_nll, eh.bpb,
               dc_c, dc_asm, dc_f16, dc_cos, uc_us, slm_state_bytes_at_context(&m.cfg, 4096u));
        free(vg); free(vt); free(vu); free(vd); free(vh);
        slm_model_free(&m); bcir_tensor_pool_stop(pool); free(pmem);
        return 0;
    }

    /* Configure model for r0 or lm */
    slm_arm_id arm = slm_arm_from_name(arm_s);
    uint32_t ff = slm_match_ff_for_arm(arm, d, heads, kv_heads, layers, match_ff);
    slm_model_cfg cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.arm = arm; cfg.vocab = vocab; cfg.d = d; cfg.heads = heads; cfg.kv_heads = kv_heads;
    cfg.hd = d / heads; cfg.layers = layers; cfg.ff = ff; cfg.mla_dc = d / 2u;
    cfg.batch = batch; cfg.seq_len = seq_len; cfg.use_f16c_opt = use_f16c;
    cfg.aux_weight = aux_w; cfg.uc_gate_init = uc_gate;
    cfg.rms_eps = 1e-5f; cfg.rope_base = 10000.0f;
    slm_apply_arm_defaults(&cfg);

    slm_model m;
    if (strcmp(mode, "lm") == 0 && load_ckpt[0]) {
        if (!slm_model_load(&m, load_ckpt, pool, uc_lut_path)) {
            fprintf(stderr, "Failed loading warm-start checkpoint %s\n", load_ckpt);
            bcir_tensor_pool_stop(pool); free(pmem); return 1;
        }
        if (m.cfg.use_f16c_opt != use_f16c) {
            fprintf(stderr,
                    "Error: warm-start optimizer precision mismatch (ckpt use_f16c_opt=%d vs requested %d)\n",
                    m.cfg.use_f16c_opt, use_f16c);
            slm_model_free(&m); bcir_tensor_pool_stop(pool); free(pmem); return 1;
        }
        m.step = 0u;
        m.cfg.batch = batch;
        m.cfg.seq_len = seq_len;
        cfg = m.cfg;
        arm = cfg.arm;
        layers = cfg.layers;
        ff = cfg.ff;
        if (cfg.use_uc_aux && true_lut_path[0]) {
            if (!slm_load_aux_lut(&m, true_lut_path)) {
                fprintf(stderr, "Failed to load true aux LUT %s\n", true_lut_path);
                slm_model_free(&m); bcir_tensor_pool_stop(pool); free(pmem); return 1;
            }
        }
    } else {
        slm_model_init(&m, &cfg, seed, pool);
        if (cfg.use_uc_feat || cfg.use_tree_mask || cfg.use_rec_comp || cfg.use_uc_aux) {
            if (uc_lut_path[0]) {
                if (!slm_load_uc_lut(&m, uc_lut_path)) {
                    fprintf(stderr, "Failed to load UC-8b LUT %s\n", uc_lut_path);
                    return 1;
                }
            } else {
                init_synthetic_uc_lut(&m, vocab, arm == SARM_SLM_UC_SHUF);
            }
            if (cfg.use_uc_aux && true_lut_path[0]) {
                if (!slm_load_aux_lut(&m, true_lut_path)) {
                    fprintf(stderr, "Failed to load true aux LUT %s\n", true_lut_path);
                    return 1;
                }
            }
        }
    }

    /* Mode: r0 (Dual Diagnostic: Associative Recall + Zero-Shot Unicode Transfer!) */
    if (strcmp(mode, "r0") == 0) {
        /* 1. Standard unseen Associative Recall (kv_single, kv_4pair, value_swap, mqar_8) */
        act_buf *ab = alloc_acts(&m, batch, seq_len);
        size_t N = (size_t)batch * seq_len;
        uint32_t *toks = (uint32_t *)malloc(N * 4u);
        uint32_t *tgts = (uint32_t *)malloc(N * 4u);
        uint8_t  *msk  = (uint8_t *)malloc(N);
        float *lg = (float *)malloc(N * vocab * 4u);
        uint64_t rng = 0xA1B2C3D4ULL ^ ((uint64_t)seed * 0x100000001b3ULL);
        double t0 = now_s();
        uint32_t warm = steps / 10u + 1u;
        for (uint32_t st = 0; st < steps; ++st) {
            float cur_lr = (st < warm) ? (lr * (float)(st + 1u) / (float)warm)
                : (lr * (0.1f + 0.9f * 0.5f * (1.0f + cosf(3.14159265f * (float)(st - warm) / (float)(steps - warm)))));
            make_r0_recall_batch(&rng, batch, seq_len, (int)(st % 4u), toks, tgts, msk);
            model_forward_backward(&m, ab, toks, tgts, msk, batch, seq_len, 1, 0, NULL);
            adamw_step(&m, cur_lr, wd, clip);
        }
        double recall_wall = now_s() - t0;
        double rec_acc[4] = {0, 0, 0, 0};
        uint64_t erng = 0xDEADBEEF9999ULL ^ (uint64_t)seed;
        for (int tt = 0; tt < 4; ++tt) {
            size_t corr = 0, tot = 0;
            for (int eb = 0; eb < 12; ++eb) {
                make_r0_recall_batch(&erng, batch, seq_len, tt, toks, tgts, msk);
                model_forward_backward(&m, ab, toks, NULL, NULL, batch, seq_len, 0, 0, lg);
                for (size_t i = 0; i < N; ++i) if (msk[i]) {
                    const float *r = lg + i * vocab;
                    uint32_t best = 0;
                    for (uint32_t v = 1; v < vocab; ++v) if (r[v] > r[best]) best = v;
                    if (best == tgts[i]) corr++;
                    tot++;
                }
            }
            rec_acc[tt] = tot ? (double)corr / (double)tot : 0.0;
        }
        free(toks); free(tgts); free(msk); free(lg); free_acts(ab, layers);

        /* 2. Zero-Shot Unicode Transfer Probe (fresh 4-layer model preserving each arm's full mixer
         *    composition — 3 GDN-2 + 1 NoPE-MLA at layer 3 for OPT-H1 & HYBRID-H1-UC — trained ONLY
         *    on clean ASCII classes, evaluated ZERO-SHOT on unseen Diacritic/Case, Homoglyph, & UCD Math!
         *    Every item uses 4-token framing [lead_or_space, tok_or_b1, ':', label] so live causal
         *    2-byte UTF-8 resolution on unseen Cyrillic/Greek homoglyphs & accented Latin fires at p+1!) */
        double uc_acc_clean = 0.0, uc_acc_dia = 0.0, uc_acc_hom = 0.0, uc_acc_prop = 0.0;
        if (true_lut_path[0]) {
            slm_model m_u;
            slm_model_cfg c_u = cfg;
            c_u.vocab = 8192u; c_u.seq_len = 16u; c_u.batch = 8u; c_u.layers = 4u;
            c_u.ff = slm_match_ff_for_arm(arm, c_u.d, c_u.heads, c_u.kv_heads, c_u.layers, 128u);
            slm_model_init(&m_u, &c_u, seed + 500u, pool);
            if (c_u.use_uc_feat || c_u.use_tree_mask || c_u.use_rec_comp || c_u.use_uc_aux) {
                slm_load_uc_lut(&m_u, uc_lut_path);
                if (c_u.use_uc_aux) slm_load_aux_lut(&m_u, true_lut_path);
            }
            slm_model tmp_m; memset(&tmp_m, 0, sizeof(tmp_m)); tmp_m.cfg.vocab = 8192u;
            slm_load_uc_lut(&tmp_m, true_lut_path);
            uc_transfer_bank bk;
            build_uc_transfer_bank(tmp_m.uc_lut, 8192u, &bk);
            free(tmp_m.uc_lut);

            act_buf *abu = alloc_acts(&m_u, 8u, 16u);
            uint32_t utoks[128], utgts[128]; uint8_t umsk[128];
            float *ulg = (float *)malloc(128u * 8192u * 4u);
            uint64_t urng = 0x77778888ULL ^ (uint64_t)seed;
            const uint32_t U_SP = 4u + (uint32_t)' ';
            const uint32_t U_SEP = 4u + (uint32_t)':';
            for (uint32_t st = 0; st < 80u; ++st) {
                memset(umsk, 0, 128u);
                for (uint32_t b = 0; b < 8u; ++b) {
                    for (uint32_t k = 0; k < 4u; ++k) {
                        uint32_t cls = (uint32_t)(rng_next(&urng) % 4u);
                        uint32_t tok = bk.train_toks[cls][rng_next(&urng) % (uint32_t)bk.n_train[cls]];
                        uint32_t p = k * 4u;
                        utoks[b * 16u + p + 0u] = U_SP;
                        utoks[b * 16u + p + 1u] = tok;
                        utoks[b * 16u + p + 2u] = U_SEP;
                        utoks[b * 16u + p + 3u] = bk.cls_labels[cls];
                        utgts[b * 16u + p + 2u] = bk.cls_labels[cls];
                        umsk[b * 16u + p + 2u] = 1u;
                    }
                }
                model_forward_backward(&m_u, abu, utoks, utgts, umsk, 8u, 16u, 1, 0, NULL);
                adamw_step(&m_u, 3e-3f, 0.01f, 1.0f);
            }
            for (int mode_e = 0; mode_e < 4; ++mode_e) {
                size_t corr = 0, tot = 0;
                for (int eb = 0; eb < 10; ++eb) {
                    memset(umsk, 0, 128u);
                    for (uint32_t b = 0; b < 8u; ++b) {
                        for (uint32_t k = 0; k < 4u; ++k) {
                            uint32_t cls = 0u, t0_id = U_SP, t1_id = U_SP;
                            if (mode_e == 0) {
                                cls = (uint32_t)(rng_next(&urng) % 4u);
                                t0_id = U_SP;
                                t1_id = bk.train_toks[cls][rng_next(&urng) % (uint32_t)bk.n_train[cls]];
                            } else if (mode_e == 1) {
                                cls = (uint32_t)(rng_next(&urng) % 2u);
                                uint32_t idx = (uint32_t)(rng_next(&urng) % (uint32_t)bk.n_dia[cls]);
                                t0_id = bk.dia_pair[cls][idx][0];
                                t1_id = bk.dia_pair[cls][idx][1];
                            } else if (mode_e == 2) {
                                cls = (uint32_t)(rng_next(&urng) % 2u);
                                uint32_t idx = (uint32_t)(rng_next(&urng) % (uint32_t)bk.n_hom[cls]);
                                t0_id = bk.hom_pair[cls][idx][0];
                                t1_id = bk.hom_pair[cls][idx][1];
                            } else {
                                cls = (uint32_t)(rng_next(&urng) % 4u);
                                uint32_t idx = (uint32_t)(rng_next(&urng) % (uint32_t)bk.n_prop[cls]);
                                t0_id = bk.prop_pair[cls][idx][0];
                                t1_id = bk.prop_pair[cls][idx][1];
                            }
                            uint32_t p = k * 4u;
                            utoks[b * 16u + p + 0u] = t0_id;
                            utoks[b * 16u + p + 1u] = t1_id;
                            utoks[b * 16u + p + 2u] = U_SEP;
                            utoks[b * 16u + p + 3u] = bk.cls_labels[cls];
                            utgts[b * 16u + p + 2u] = bk.cls_labels[cls];
                            umsk[b * 16u + p + 2u] = 1u;
                        }
                    }
                    model_forward_backward(&m_u, abu, utoks, NULL, NULL, 8u, 16u, 0, 0, ulg);
                    for (size_t i = 0; i < 128u; ++i) if (umsk[i]) {
                        const float *r = ulg + i * 8192u;
                        uint32_t best_c = 0; float bv = -1e30f;
                        uint32_t n_cls = (mode_e == 1 || mode_e == 2) ? 2u : 4u;
                        for (uint32_t c = 0; c < n_cls; ++c) {
                            if (r[bk.cls_labels[c]] > bv) { bv = r[bk.cls_labels[c]]; best_c = c; }
                        }
                        if (bk.cls_labels[best_c] == utgts[i]) corr++;
                        tot++;
                    }
                }
                double acc = tot ? (double)corr / (double)tot : 0.0;
                if (mode_e == 0) uc_acc_clean = acc;
                else if (mode_e == 1) uc_acc_dia = acc;
                else if (mode_e == 2) uc_acc_hom = acc;
                else uc_acc_prop = acc;
            }
            free(ulg); free_acts(abu, c_u.layers); slm_model_free(&m_u);
        }

        printf("{\n  \"mode\":\"r0\",\"arm\":\"%s\",\"seed\":%u,\"params\":%zu,\"non_embed_params\":%zu,\"uc_params\":%zu,\"ff\":%u,\n"
               "  \"recall_tok_s\":%.1f,\"elapsed_s\":%.2f,\n"
               "  \"recall\":{\"kv_single\":%.4f,\"kv_4pair\":%.4f,\"value_swap\":%.4f,\"mqar_8\":%.4f,\"mean\":%.4f},\n"
               "  \"uc_zeroshot_transfer\":{\"clean_ascii\":%.4f,\"diacritic_uca_l1\":%.4f,\"homoglyph_uts39\":%.4f,\"ucd_property\":%.4f}\n}\n",
               slm_arm_name(arm), seed, m.n_params, m.n_non_embed_params, m.n_uc_params, ff,
               ((double)steps * batch * seq_len) / recall_wall, recall_wall,
               rec_acc[0], rec_acc[1], rec_acc[2], rec_acc[3],
               0.25 * (rec_acc[0] + rec_acc[1] + rec_acc[2] + rec_acc[3]),
               uc_acc_clean, uc_acc_dia, uc_acc_hom, uc_acc_prop);
        slm_model_free(&m); bcir_tensor_pool_stop(pool); free(pmem);
        return 0;
    }

    /* Mode: lm (Real-Corpus Training + Isolated Pre-Eval train_rss_mib + 5-Split Held-Out Eval!) */
    size_t n_tr = 0, n_vg = 0, n_vt = 0, n_vu = 0, n_vd = 0, n_vh = 0;
    uint16_t *tr = load_u16_shard(train_bin, &n_tr);
    uint16_t *vg = load_u16_shard(vg_bin, &n_vg);
    uint16_t *vt = load_u16_shard(vt_bin, &n_vt);
    uint16_t *vu = vu_bin[0] ? load_u16_shard(vu_bin, &n_vu) : NULL;
    uint16_t *vd = vd_bin[0] ? load_u16_shard(vd_bin, &n_vd) : NULL;
    uint16_t *vh = vh_bin[0] ? load_u16_shard(vh_bin, &n_vh) : NULL;
    if (!tr || !vg || !vt) { fprintf(stderr, "failed to load shards\n"); return 1; }

    act_buf *ab = alloc_acts(&m, batch, seq_len);
    size_t N = (size_t)batch * seq_len;
    uint32_t *toks = (uint32_t *)malloc(N * 4u);
    uint32_t *tgts = (uint32_t *)malloc(N * 4u);
    uint64_t rng = 0x55AA33CC11223344ULL ^ ((uint64_t)seed * 0x9e3779b97f4a7c15ULL);
    uint32_t warm = steps / 10u + 1u;
    uint32_t log_every = (curve_pts > 0u) ? ((steps >= curve_pts) ? (steps / curve_pts) : 1u) : 0u;

    typedef struct { uint32_t step; size_t tokens; double wall_s; double tr_lm; double vg_bpb; double vt_bpb; double vu_bpb; } pt_t;
    pt_t curve[64]; int n_curve = 0;

    double t0 = now_s(), eval_wall_acc = 0.0, max_gn = 0.0, last_rms = 0.0;
    int nan_inf = 0;
    for (uint32_t st = 0; st < steps; ++st) {
        float cur_lr = (st < warm) ? (lr * (float)(st + 1u) / (float)warm)
            : (lr * (0.1f + 0.9f * 0.5f * (1.0f + cosf(3.14159265f * (float)(st - warm) / (float)(steps - warm)))));
        for (uint32_t b = 0; b < batch; ++b) {
            size_t off = (size_t)(rng_next(&rng) % (n_tr - seq_len - 1u));
            for (uint32_t t = 0; t < seq_len; ++t) {
                toks[(size_t)b * seq_len + t] = tr[off + t];
                tgts[(size_t)b * seq_len + t] = tr[off + t + 1u];
            }
        }
        fwd_metrics fm = model_forward_backward(&m, ab, toks, tgts, NULL, batch, seq_len, 1, 1, NULL);
        double gn = adamw_step(&m, cur_lr, wd, clip);
        last_rms = fm.final_rms;
        if (!isfinite(fm.total_loss) || !isfinite(gn)) nan_inf++;
        if (gn > max_gn) max_gn = gn;

        if (log_every > 0u && ((st + 1u) % log_every == 0u || st + 1u == steps) && n_curve < 64) {
            double te0 = now_s();
            double wn = te0 - t0 - eval_wall_acc;
            eval_res cg = eval_shard(&m, vg, n_vg, batch, seq_len, 4u, bpt_g, ab);
            eval_res ct = eval_shard(&m, vt, n_vt, batch, seq_len, 2u, bpt_t, ab);
            eval_res cu = vu ? eval_shard(&m, vu, n_vu, batch, seq_len, 2u, bpt_u, ab) : (eval_res){0};
            eval_wall_acc += (now_s() - te0);
            curve[n_curve++] = (pt_t){ st + 1u, (size_t)(st + 1u) * N, wn, fm.lm_loss, cg.bpb, ct.bpb, cu.bpb };
        }
    }
    double train_wall = now_s() - t0 - eval_wall_acc;
    /* Capture isolated training peak RSS BEFORE checkpoint save/reload, extrapolation & decode! */
    double train_rss_mib = peak_rss_mib();

    if (save_ckpt[0]) slm_model_save(&m, save_ckpt);
    slm_model m_eval;
    slm_model *me = &m;
    if (save_ckpt[0]) {
        if (!slm_model_load(&m_eval, save_ckpt, pool, uc_lut_path)) {
            fprintf(stderr, "checkpoint reload verification failed!\n");
            return 1;
        }
        if (m_eval.cfg.use_uc_aux && true_lut_path[0]) {
            if (!slm_load_aux_lut(&m_eval, true_lut_path)) {
                fprintf(stderr, "checkpoint reload true aux LUT failed!\n");
                return 1;
            }
        }
        me = &m_eval;
    }

    eval_res eg = eval_shard(me, vg, n_vg, batch, seq_len, sweep_eval ? 8u : 12u, bpt_g, ab);
    eval_res et = sweep_eval ? (eval_res){0} : eval_shard(me, vt, n_vt, batch, seq_len, 8u, bpt_t, ab);
    eval_res eu = eval_shard(me, vu, n_vu, batch, seq_len, sweep_eval ? 4u : 8u, bpt_u, ab);
    eval_res ed = sweep_eval ? (eval_res){0} : eval_shard(me, vd, n_vd, batch, seq_len, 8u, bpt_d, ab);
    eval_res eh = sweep_eval ? (eval_res){0} : eval_shard(me, vh, n_vh, batch, seq_len, 8u, bpt_h, ab);

    eval_res ex2 = {0}, ex4 = {0};
    if (eval_extrap) {
        ex2 = eval_shard(me, vg, n_vg, 2u, seq_len * 2u, 6u, bpt_g, NULL);
        ex4 = eval_shard(me, vg, n_vg, 1u, seq_len * 4u, 4u, bpt_g, NULL);
    }
    double dc_c = 0.0, dc_asm = 0.0, dc_f16 = 0.0, dc_cos = 0.0, uc_us = 0.0;
    if (bench_dec) {
        run_real_decode_bench(me, vg, 32u, 48u, &dc_c, &dc_asm, &dc_f16, &dc_cos, &uc_us);
    }

    double train_tok_s = ((double)steps * (double)N) / train_wall;
    printf("{\n  \"mode\":\"lm\",\"arm\":\"%s\",\"seed\":%u,\"lr\":%.6g,\"f16c_opt\":%s,\n",
           slm_arm_name(arm), seed, lr, use_f16c ? "true" : "false");
    printf("  \"params\":%zu,\"non_embed_params\":%zu,\"uc_params\":%zu,\"active_params\":%zu,\"ff\":%u,\n",
           m.n_params, m.n_non_embed_params, m.n_uc_params, m.n_active_params, ff);
    printf("  \"steps\":%u,\"tokens\":%zu,\"train_wall_s\":%.3f,\"train_tok_s\":%.1f,\n",
           steps, (size_t)steps * N, train_wall, train_tok_s);
    printf("  \"val_general\":{\"nll\":%.5f,\"bpb\":%.5f,\"aux_gc_acc\":%.4f,\"aux_wb_acc\":%.4f,\"aux_uca_acc\":%.4f},\n",
           eg.lm_nll, eg.bpb, eg.aux_gc_acc, eg.aux_wb_acc, eg.aux_uca_acc);
    printf("  \"val_tech\":{\"nll\":%.5f,\"bpb\":%.5f},\n", et.lm_nll, et.bpb);
    printf("  \"val_unicode_rich\":{\"nll\":%.5f,\"bpb\":%.5f},\n", eu.lm_nll, eu.bpb);
    printf("  \"val_diacritic\":{\"nll\":%.5f,\"bpb\":%.5f},\n", ed.lm_nll, ed.bpb);
    printf("  \"val_homoglyph\":{\"nll\":%.5f,\"bpb\":%.5f},\n", eh.lm_nll, eh.bpb);
    printf("  \"extrap_2x_nll\":%.5f,\"extrap_2x_bpb\":%.5f,\"extrap_4x_nll\":%.5f,\"extrap_4x_bpb\":%.5f,\n",
           ex2.lm_nll, ex2.bpb, ex4.lm_nll, ex4.bpb);
    printf("  \"decode\":{\"fp32_c_tok_s\":%.2f,\"fp32_asm_tok_s\":%.2f,\"f16c_tok_s\":%.2f,"
           "\"logit_cosine\":%.6f,\"uc_feat_us_per_tok\":%.3f},\n",
           dc_c, dc_asm, dc_f16, dc_cos, uc_us);
    printf("  \"health\":{\"max_grad_norm\":%.4f,\"final_act_rms\":%.4f,\"nan_inf\":%d,"
           "\"train_rss_mib\":%.1f,\"rss_mib\":%.1f,\"state_bytes_4k\":%zu},\n",
           max_gn, last_rms, nan_inf, train_rss_mib, peak_rss_mib(), slm_state_bytes_at_context(&m.cfg, 4096u));
    printf("  \"curve\":[\n");
    for (int c = 0; c < n_curve; ++c) {
        printf("    {\"step\":%u,\"tokens\":%zu,\"wall_s\":%.2f,\"tr_lm\":%.5f,\"vg_bpb\":%.5f,\"vt_bpb\":%.5f,\"vu_bpb\":%.5f}%s\n",
               curve[c].step, curve[c].tokens, curve[c].wall_s, curve[c].tr_lm,
               curve[c].vg_bpb, curve[c].vt_bpb, curve[c].vu_bpb, (c + 1 < n_curve) ? "," : "");
    }
    printf("  ]\n}\n");

    if (me == &m_eval) slm_model_free(&m_eval);
    free(toks); free(tgts); free(tr); free(vg); free(vt); free(vu); free(vd); free(vh);
    free_acts(ab, layers); slm_model_free(&m); bcir_tensor_pool_stop(pool); free(pmem);
    free(g_uc_img_buf);
    return 0;
}
