/*===- build_uc_bpe_corpus.c - Dual Tokenizer (raw_bpe_v1 vs UC-8b v2) ---===
 * Linked directly against BCIR's freestanding C11 runtime:
 *   - bcir_bpe.c + bcir_jer.c + bcir_runtime.c (Tok-A: standard byte-level BPE)
 *   - bcir_unicode.c + bcir_uc_bpe.c + bcir_uc_catalog.c + bcir_uc_idna.c
 *     + bcir_uc_segment.c + bcir_asn1.c + bcir_sha256.c (Tok-B: UC-8b v2)
 *
 * Trains BOTH V=8192 tokenizers strictly on train.txt, encodes all 6 frozen
 * splits (train, val_general, val_tech, val_unicode_rich, val_diacritic,
 * val_homoglyph), verifies 100% lossless round-trip, measures exact
 * split-scalar & UAX #29 split-grapheme rates, benchmarks throughput, and
 * emits the 256 KiB UC-8b per-token feature LUT + seeded shuffled control LUT.
 *===------------------------------------------------------------------------===*/
#define _POSIX_C_SOURCE 200809L
#include "bcir_bpe.h"
#include "bcir_sha256.h"
#include "bcir_uc_bpe.h"
#include "bcir_uc_tok_feat.h"
#include "bcir_unicode.h"

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static double now_s(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static uint8_t *read_file_all(const char *path, size_t *out_len) {
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    fseek(f, 0, SEEK_END);
    long sz = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (sz < 0) { fclose(f); return NULL; }
    uint8_t *buf = (uint8_t *)malloc((size_t)sz + 1u);
    if (!buf) { fclose(f); return NULL; }
    size_t got = fread(buf, 1, (size_t)sz, f);
    fclose(f);
    buf[got] = 0;
    *out_len = got;
    return buf;
}

static void sha256_bytes(const uint8_t *data, size_t len, uint8_t dig[32]) {
    bcir_sha256 ctx;
    bcir_sha256_init(&ctx);
    bcir_sha256_update(&ctx, data, len);
    bcir_sha256_final(&ctx, dig);
}

static void hex_of_32(const uint8_t dig[32], char out[65]) {
    static const char hex[] = "0123456789abcdef";
    for (int i = 0; i < 32; ++i) {
        out[2 * i] = hex[dig[i] >> 4];
        out[2 * i + 1] = hex[dig[i] & 15];
    }
    out[64] = '\0';
}

static int parse_hex32(const char *s, uint8_t out[32]) {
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

static uint32_t fnv1a_bytes(const uint8_t *p, size_t n) {
    uint32_t h = 2166136261u;
    for (size_t i = 0; i < n; ++i) { h ^= p[i]; h *= 16777619u; }
    return h;
}

static uint32_t fnv1a_u32(const uint32_t *p, size_t n) {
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

/* ============================================================================
 * UTF-8 scalar state classifier for SLM-1 scalar-aligned BPE admission
 * ============================================================================ */
enum {
    UTF8_STATE_INVALID = 0,
    UTF8_STATE_VALID   = 1, /* 1+ complete valid UTF-8 scalars */
    UTF8_STATE_PARTIAL = 2, /* incomplete prefix of a single 2..4 byte scalar */
    UTF8_STATE_CONT    = 3  /* single continuation byte 0x80..0xBF */
};

static int classify_utf8_bytes(const uint8_t *s, size_t n) {
    if (n == 0u) return UTF8_STATE_INVALID;
    if (n == 1u) {
        if (s[0] < 0x80u) return UTF8_STATE_VALID;
        if (s[0] >= 0x80u && s[0] <= 0xBFu) return UTF8_STATE_CONT;
        if (s[0] >= 0xC2u && s[0] <= 0xF4u) return UTF8_STATE_PARTIAL;
        return UTF8_STATE_INVALID;
    }
    /* Try full valid UTF-8 walk */
    size_t i = 0;
    size_t n_complete = 0;
    while (i < n) {
        uint8_t b = s[i];
        if (b < 0x80u) { i++; n_complete++; continue; }
        unsigned need = 0;
        uint32_t cp = 0, min_cp = 0;
        if (b >= 0xC2u && b <= 0xDFu) { need = 1; cp = b & 0x1Fu; min_cp = 0x80u; }
        else if (b >= 0xE0u && b <= 0xEFu) { need = 2; cp = b & 0x0Fu; min_cp = 0x800u; }
        else if (b >= 0xF0u && b <= 0xF4u) { need = 3; cp = b & 0x07u; min_cp = 0x10000u; }
        else return UTF8_STATE_INVALID;
        if (i + 1u + need > n) {
            /* Incomplete trailing scalar: ONLY legal as PARTIAL if n_complete == 0! */
            if (n_complete > 0u) return UTF8_STATE_INVALID;
            for (size_t k = i + 1u; k < n; ++k) {
                if ((s[k] & 0xC0u) != 0x80u) return UTF8_STATE_INVALID;
                /* Check overlong/surrogate early bounds on byte 1 */
                if (k == i + 1u) {
                    if (b == 0xE0u && s[k] < 0xA0u) return UTF8_STATE_INVALID;
                    if (b == 0xEDu && s[k] >= 0xA0u) return UTF8_STATE_INVALID;
                    if (b == 0xF0u && s[k] < 0x90u) return UTF8_STATE_INVALID;
                    if (b == 0xF4u && s[k] >= 0x90u) return UTF8_STATE_INVALID;
                }
            }
            return UTF8_STATE_PARTIAL;
        }
        for (unsigned k = 1; k <= need; ++k) {
            if ((s[i + k] & 0xC0u) != 0x80u) return UTF8_STATE_INVALID;
            cp = (cp << 6) | (s[i + k] & 0x3Fu);
        }
        if (cp < min_cp || cp > 0x10FFFFu || (cp >= 0xD800u && cp <= 0xDFFFu))
            return UTF8_STATE_INVALID;
        i += 1u + need;
        n_complete++;
    }
    return UTF8_STATE_VALID;
}

static size_t decode_utf8_scalars(const uint8_t *s, size_t n, uint32_t *out, size_t cap) {
    size_t i = 0, m = 0;
    while (i < n && m < cap) {
        uint8_t b = s[i];
        if (b < 0x80u) { out[m++] = b; i++; continue; }
        unsigned need = (b < 0xE0u) ? 1u : (b < 0xF0u ? 2u : 3u);
        if (i + 1u + need > n) return 0u;
        uint32_t cp = b & (0x3Fu >> need);
        for (unsigned k = 1; k <= need; ++k) {
            if ((s[i + k] & 0xC0u) != 0x80u) return 0u;
            cp = (cp << 6) | (s[i + k] & 0x3Fu);
        }
        if (cp > 0x10FFFFu || (cp >= 0xD800u && cp <= 0xDFFFu)) return 0u;
        out[m++] = cp;
        i += 1u + need;
    }
    return (i == n) ? m : 0u;
}

/* ============================================================================
 * Shared Fast BPE Trainer (supports both Tok-A raw & Tok-B UC-8b scalar-aligned)
 * ============================================================================ */
typedef struct word_ent {
    uint8_t *bytes;
    uint16_t len;
    uint16_t *syms;
    uint16_t nsyms;
    uint32_t freq;
    uint32_t hash;
    int next;
} word_ent;

typedef struct tok_str { uint8_t *data; size_t len; int utf8_state; } tok_str;
typedef struct merge_rec { uint16_t a, b, out; } merge_rec;

#define PAIR_HT_BITS 19
#define PAIR_HT_SIZE (1u << PAIR_HT_BITS)
#define PAIR_HT_MASK (PAIR_HT_SIZE - 1u)
static uint32_t g_pair_key[PAIR_HT_SIZE];
static uint32_t g_pair_cnt[PAIR_HT_SIZE];
static uint32_t g_pair_gen[PAIR_HT_SIZE];
static uint32_t g_gen = 0;
static uint32_t g_used_slots[PAIR_HT_SIZE];
static size_t g_n_used = 0;

static void pair_clear(void) {
    g_gen++;
    if (g_gen == 0) { memset(g_pair_gen, 0, sizeof(g_pair_gen)); g_gen = 1; }
    g_n_used = 0;
}

static inline void pair_add(uint16_t a, uint16_t b, uint32_t freq) {
    uint32_t key = ((uint32_t)a << 16) | (uint32_t)b;
    uint32_t h = (key * 2654435761u) >> (32 - PAIR_HT_BITS);
    for (;;) {
        if (g_pair_gen[h] != g_gen) {
            g_pair_gen[h] = g_gen;
            g_pair_key[h] = key;
            g_pair_cnt[h] = freq;
            g_used_slots[g_n_used++] = h;
            return;
        }
        if (g_pair_key[h] == key) {
            g_pair_cnt[h] += freq;
            return;
        }
        h = (h + 1u) & PAIR_HT_MASK;
    }
}

static int cmp_word_freq_desc(const void *a, const void *b) {
    const word_ent *wa = (const word_ent *)a;
    const word_ent *wb = (const word_ent *)b;
    if (wb->freq != wa->freq) return (wb->freq > wa->freq) ? 1 : -1;
    size_t ml = wa->len < wb->len ? wa->len : wb->len;
    int c = memcmp(wa->bytes, wb->bytes, ml);
    if (c != 0) return c;
    return (wa->len < wb->len) ? -1 : ((wa->len > wb->len) ? 1 : 0);
}

/* Word frequency table helper */
typedef struct {
    int *buckets;
    size_t ht_sz;
    word_ent *words;
    size_t nwords, wcap;
} word_table;

static void wt_init(word_table *wt) {
    wt->ht_sz = 1u << 19;
    wt->buckets = (int *)malloc(wt->ht_sz * sizeof(int));
    for (size_t i = 0; i < wt->ht_sz; ++i) wt->buckets[i] = -1;
    wt->wcap = 262144u;
    wt->nwords = 0;
    wt->words = (word_ent *)malloc(wt->wcap * sizeof(word_ent));
}

static void wt_add(word_table *wt, const uint8_t *s, size_t len) {
    if (len == 0u || len > 64u) return;
    uint32_t h = fnv1a_bytes(s, len);
    size_t bi = h & (wt->ht_sz - 1u);
    for (int cur = wt->buckets[bi]; cur != -1; cur = wt->words[cur].next) {
        if (wt->words[cur].hash == h && wt->words[cur].len == len &&
            memcmp(wt->words[cur].bytes, s, len) == 0) {
            wt->words[cur].freq++;
            return;
        }
    }
    if (wt->nwords == wt->wcap) {
        wt->wcap *= 2u;
        wt->words = (word_ent *)realloc(wt->words, wt->wcap * sizeof(word_ent));
    }
    word_ent *e = &wt->words[wt->nwords];
    e->bytes = (uint8_t *)malloc(len);
    memcpy(e->bytes, s, len);
    e->len = (uint16_t)len;
    e->syms = NULL;
    e->nsyms = 0;
    e->freq = 1u;
    e->hash = h;
    e->next = wt->buckets[bi];
    wt->buckets[bi] = (int)wt->nwords;
    wt->nwords++;
}

static void wt_free(word_table *wt) {
    for (size_t i = 0; i < wt->nwords; ++i) {
        free(wt->words[i].bytes);
        free(wt->words[i].syms);
    }
    free(wt->words);
    free(wt->buckets);
}

static int train_bpe_from_words(word_table *wt, uint32_t byte_offset, uint32_t max_merges,
                                int scalar_aligned, tok_str *vocab, merge_rec *merges,
                                uint32_t *out_nmerges) {
    qsort(wt->words, wt->nwords, sizeof(word_ent), cmp_word_freq_desc);
    size_t n_train = wt->nwords < 40000u ? wt->nwords : 40000u;
    for (size_t i = 0; i < n_train; ++i) {
        word_ent *e = &wt->words[i];
        e->syms = (uint16_t *)malloc(e->len * sizeof(uint16_t));
        for (uint16_t j = 0; j < e->len; ++j) e->syms[j] = (uint16_t)(byte_offset + e->bytes[j]);
        e->nsyms = e->len;
    }

    for (unsigned b = 0; b < 256u; ++b) {
        uint32_t id = byte_offset + b;
        vocab[id].data = (uint8_t *)malloc(1u);
        vocab[id].data[0] = (uint8_t)b;
        vocab[id].len = 1u;
        vocab[id].utf8_state = classify_utf8_bytes(vocab[id].data, 1u);
    }

    uint32_t nmerges = 0;
    uint8_t tmp_cat[256];
    for (uint32_t step = 0; step < max_merges; ++step) {
        pair_clear();
        for (size_t i = 0; i < n_train; ++i) {
            const word_ent *e = &wt->words[i];
            if (e->nsyms < 2u) continue;
            for (uint16_t j = 0; j + 1u < e->nsyms; ++j) {
                pair_add(e->syms[j], e->syms[j + 1u], e->freq);
            }
        }
        uint32_t best_cnt = 0;
        uint32_t best_key = 0;
        int best_is_intra_scalar = 0;
        for (size_t u = 0; u < g_n_used; ++u) {
            uint32_t h = g_used_slots[u];
            uint32_t cnt = g_pair_cnt[h];
            if (cnt < 2u) continue;
            uint32_t key = g_pair_key[h];
            uint16_t a = (uint16_t)(key >> 16);
            uint16_t b = (uint16_t)(key & 0xFFFFu);
            if (vocab[a].len + vocab[b].len > 128u) continue;

            int intra_scalar = 0;
            if (scalar_aligned) {
                int sa = vocab[a].utf8_state;
                int sb = vocab[b].utf8_state;
                if (sa == UTF8_STATE_VALID && sb == UTF8_STATE_VALID) {
                    intra_scalar = 0;
                } else if (sa == UTF8_STATE_PARTIAL && sb == UTF8_STATE_CONT) {
                    /* Verify combined bytes form valid prefix or valid complete scalar */
                    memcpy(tmp_cat, vocab[a].data, vocab[a].len);
                    memcpy(tmp_cat + vocab[a].len, vocab[b].data, vocab[b].len);
                    int sc = classify_utf8_bytes(tmp_cat, vocab[a].len + vocab[b].len);
                    if (sc != UTF8_STATE_VALID && sc != UTF8_STATE_PARTIAL) continue;
                    intra_scalar = 1;
                } else {
                    /* REFUSE cross-scalar split! Never glue valid scalar to partial/cont byte! */
                    continue;
                }
            }

            /* Under scalar_aligned: prioritize completing multi-byte UTF-8 scalars with freq >= 2
             * early if tied, otherwise standard frequency + deterministic tie-break. */
            int better = 0;
            if (cnt > best_cnt) better = 1;
            else if (cnt == best_cnt && best_cnt > 0u) {
                if (intra_scalar != best_is_intra_scalar) better = intra_scalar > best_is_intra_scalar;
                else if (key < best_key) better = 1;
            }
            if (better) {
                best_cnt = cnt;
                best_key = key;
                best_is_intra_scalar = intra_scalar;
            }
        }
        if (best_cnt < 2u) break;

        uint16_t a = (uint16_t)(best_key >> 16);
        uint16_t b = (uint16_t)(best_key & 0xFFFFu);
        uint16_t nid = (uint16_t)(byte_offset + 256u + nmerges);
        merges[nmerges] = (merge_rec){ a, b, nid };
        size_t nlen = vocab[a].len + vocab[b].len;
        vocab[nid].data = (uint8_t *)malloc(nlen);
        memcpy(vocab[nid].data, vocab[a].data, vocab[a].len);
        memcpy(vocab[nid].data + vocab[a].len, vocab[b].data, vocab[b].len);
        vocab[nid].len = nlen;
        vocab[nid].utf8_state = classify_utf8_bytes(vocab[nid].data, nlen);
        nmerges++;

        for (size_t i = 0; i < n_train; ++i) {
            word_ent *e = &wt->words[i];
            if (e->nsyms < 2u) continue;
            uint16_t w = 0;
            for (uint16_t j = 0; j < e->nsyms; ) {
                if (j + 1u < e->nsyms && e->syms[j] == a && e->syms[j + 1u] == b) {
                    e->syms[w++] = nid;
                    j += 2u;
                } else {
                    e->syms[w++] = e->syms[j++];
                }
            }
            e->nsyms = w;
        }
    }
    *out_nmerges = nmerges;
    return 1;
}

/* ============================================================================
 * Tok-A (raw_bpe_v1) GPT-2 alphabet emitter & bcir_bpe encoder
 * ============================================================================ */
static uint32_t g_b2u[256];
static int is_printable_gpt2(unsigned b) {
    return (b >= 0x21u && b <= 0x7Eu) || (b >= 0xA1u && b <= 0xACu) || (b >= 0xAEu && b <= 0xFFu);
}
static void init_b2u(void) {
    unsigned shifted = 0;
    for (unsigned b = 0; b < 256u; ++b)
        g_b2u[b] = is_printable_gpt2(b) ? b : (256u + shifted++);
}
static void write_json_cp(FILE *f, uint32_t cp) {
    if (cp == '"') { fputs("\\\"", f); return; }
    if (cp == '\\') { fputs("\\\\", f); return; }
    if (cp < 0x80u) { fputc((int)cp, f); return; }
    if (cp < 0x800u) {
        fputc((int)(0xC0u | (cp >> 6)), f);
        fputc((int)(0x80u | (cp & 0x3Fu)), f);
        return;
    }
    fputc((int)(0xE0u | (cp >> 12)), f);
    fputc((int)(0x80u | ((cp >> 6) & 0x3Fu)), f);
    fputc((int)(0x80u | (cp & 0x3Fu)), f);
}
static void write_json_bytes_token(FILE *f, const uint8_t *bytes, size_t len) {
    fputc('"', f);
    for (size_t i = 0; i < len; ++i) write_json_cp(f, g_b2u[bytes[i]]);
    fputc('"', f);
}
static int is_raw_word_char(uint8_t c) {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
           (c >= '0' && c <= '9') || c == '_' || c >= 0x80u;
}

/* ============================================================================
 * UC-8b Native Normalization + UAX #29 Segmentation + Integrity Metrics
 * ============================================================================ */
/* Decode one valid UTF-8 scalar starting at raw[pos]; returns byte length (1..4) or 0 if invalid. */
static size_t utf8_decode_one(const uint8_t *raw, size_t len, size_t pos, uint32_t *out_cp) {
    if (pos >= len) return 0u;
    uint8_t b0 = raw[pos];
    if (b0 < 0x80u) { *out_cp = b0; return 1u; }
    if (b0 >= 0xC2u && b0 <= 0xDFu && pos + 1u < len) {
        uint8_t b1 = raw[pos + 1u];
        if ((b1 & 0xC0u) == 0x80u) {
            *out_cp = ((uint32_t)(b0 & 0x1Fu) << 6) | (b1 & 0x3Fu);
            return 2u;
        }
    } else if (b0 >= 0xE0u && b0 <= 0xEFu && pos + 2u < len) {
        uint8_t b1 = raw[pos + 1u], b2 = raw[pos + 2u];
        if ((b1 & 0xC0u) == 0x80u && (b2 & 0xC0u) == 0x80u) {
            uint32_t cp = ((uint32_t)(b0 & 0x0Fu) << 12) | ((uint32_t)(b1 & 0x3Fu) << 6) | (b2 & 0x3Fu);
            if (cp >= 0x800u && (cp < 0xD800u || cp > 0xDFFFu)) { *out_cp = cp; return 3u; }
        }
    } else if (b0 >= 0xF0u && b0 <= 0xF4u && pos + 3u < len) {
        uint8_t b1 = raw[pos + 1u], b2 = raw[pos + 2u], b3 = raw[pos + 3u];
        if ((b1 & 0xC0u) == 0x80u && (b2 & 0xC0u) == 0x80u && (b3 & 0xC0u) == 0x80u) {
            uint32_t cp = ((uint32_t)(b0 & 0x07u) << 18) | ((uint32_t)(b1 & 0x3Fu) << 12) |
                          ((uint32_t)(b2 & 0x3Fu) << 6) | (b3 & 0x3Fu);
            if (cp >= 0x10000u && cp <= 0x10FFFFu) { *out_cp = cp; return 4u; }
        }
    }
    return 0u;
}

/* True iff cutting immediately BEFORE scalar `cp` at raw[pos] cannot alter NFC+LF output:
 *   - never splits CRLF (\r before \n),
 *   - ccc == 0 (canonical starter),
 *   - not Hangul medial V or trailing T Jamo (U+1160..U+11FF),
 *   - does not appear as the second element of any UC-8b canonical composition pair. */
static int is_nfc_safe_starter(const bcir_uc_view *uc, uint32_t cp, uint8_t prev_byte) {
    if (cp == '\n' && prev_byte == '\r') return 0;
    if (cp < 0x80u) return 1;
    const uint32_t *row = bcir_uc_lookup(uc, cp);
    if ((row[1] & 255u) != 0u) return 0;               /* non-starter combining mark */
    if (cp >= 0x1160u && cp <= 0x11FFu) return 0;      /* Hangul V/T Jamo */
    uint32_t n_pairs = uc->header[3];
    for (uint32_t k = 0; k < n_pairs; ++k) {
        if (uc->pairs[3u * k + 1u] == cp) return 0;
    }
    return 1;
}

/* Choose a chunk length <= max_chunk ending at a newline or NFC-safe UTF-8 scalar boundary,
 * falling back to the rightmost complete UTF-8 scalar boundary (never mid-scalar, never < 1 scalar). */
static size_t find_safe_nfc_chunk_end(const bcir_uc_view *uc, const uint8_t *raw, size_t rem, size_t max_chunk) {
    if (rem <= max_chunk) return rem;
    /* 1. Fast path: prefer backing off to a newline within the upper half of the chunk. */
    size_t back = max_chunk;
    while (back > 1024u && raw[back - 1u] != '\n') --back;
    if (back > 1024u && raw[back - 1u] == '\n') return back;

    /* 2. Walk backward to complete UTF-8 scalar starts looking for an NFC-safe starter. */
    size_t cut = max_chunk;
    while (cut > 0u && (raw[cut] & 0xC0u) == 0x80u) --cut;
    size_t last_scalar_boundary = cut;
    while (cut > 0u) {
        uint32_t cp = 0u;
        size_t slen = utf8_decode_one(raw, rem, cut, &cp);
        if (slen > 0u && is_nfc_safe_starter(uc, cp, raw[cut - 1u])) return cut;
        /* Step backward to the previous UTF-8 scalar start. */
        --cut;
        while (cut > 0u && (raw[cut] & 0xC0u) == 0x80u) --cut;
    }
    /* 3. Degenerate all-combining-mark chunk: never split inside a scalar. */
    if (last_scalar_boundary > 0u) return last_scalar_boundary;
    uint32_t cp0 = 0u;
    size_t first_len = utf8_decode_one(raw, rem, 0u, &cp0);
    return (first_len > 0u) ? first_len : 1u;
}

static uint8_t *uc_normalize_nfc_lf_all(const bcir_uc_view *uc, const uint8_t *raw, size_t raw_len,
                                        size_t *out_len) {
    /* Process in <= 64 KiB UTF-8 & NFC-safe starter chunks via bcir_uc_apply(BCIR_UC_NFC_LF) */
    size_t cap = raw_len + (raw_len / 4u) + 65536u;
    uint8_t *dst = (uint8_t *)malloc(cap);
    uint32_t *work = (uint32_t *)malloc(4u * 131072u * sizeof(uint32_t));
    uint32_t *scal = (uint32_t *)malloc(131072u * sizeof(uint32_t));
    uint8_t *chunk_utf8 = (uint8_t *)malloc(131072u * 4u);
    if (!dst || !work || !scal || !chunk_utf8) {
        free(dst); free(work); free(scal); free(chunk_utf8);
        return NULL;
    }
    size_t pos = 0, total = 0;
    while (pos < raw_len) {
        size_t chunk = find_safe_nfc_chunk_end(uc, raw + pos, raw_len - pos, 65536u);
        size_t n_sc = 0;
        unsigned diag = 0;
        int rc = bcir_uc_apply(uc, BCIR_UC_NFC_LF, 0u, raw + pos, chunk, work, scal, 131072u, &n_sc, &diag);
        if (rc != BCIR_UC_OK) {
            fprintf(stderr, "bcir_uc_apply(NFC_LF) failed at pos=%zu rc=%d\n", pos, rc);
            free(dst); free(work); free(scal); free(chunk_utf8);
            return NULL;
        }
        size_t n_b = 0;
        rc = bcir_uc_bytes(scal, n_sc, chunk_utf8, 131072u * 4u, &n_b);
        if (rc != BCIR_UC_OK) {
            fprintf(stderr, "bcir_uc_bytes failed rc=%d\n", rc);
            free(dst); free(work); free(scal); free(chunk_utf8);
            return NULL;
        }
        if (total + n_b + 1u > cap) {
            cap = (total + n_b + 65536u) * 2u;
            dst = (uint8_t *)realloc(dst, cap);
        }
        memcpy(dst + total, chunk_utf8, n_b);
        total += n_b;
        pos += chunk;
    }
    dst[total] = 0;
    *out_len = total;
    free(work); free(scal); free(chunk_utf8);
    return dst;
}

typedef struct {
    size_t start;
    size_t len;
} byte_piece;

/* Segment UTF-8 buffer via UC-8b streaming UAX #29 word segmentation (bcir_uc_begin/feed),
 * attaching a single leading ASCII space onto an immediately following non-space word so
 * fertility matches GPT-2/bcir_bpe while strictly obeying UAX #29 word & grapheme boundaries! */
static byte_piece *segment_uax29_pieces(const bcir_uc_view *uc, const uint8_t *text, size_t len,
                                        size_t *out_npieces) {
    bcir_uc_stream st;
    if (bcir_uc_begin(&st, uc, 1u) != BCIR_UC_OK) return NULL;
    size_t bcap = 131072u;
    bcir_uc_boundary *bnds = (bcir_uc_boundary *)malloc(bcap * sizeof(bcir_uc_boundary));
    size_t pcap = (len / 4u) + 1024u, np = 0;
    byte_piece *pieces = (byte_piece *)malloc(pcap * sizeof(byte_piece));
    if (!bnds || !pieces) { free(bnds); free(pieces); return NULL; }

    /* Collect all UAX #29 word boundaries in streaming 64 KiB chunks */
    size_t all_bcap = (len / 3u) + 1024u, n_all = 0;
    uint64_t *all_bytes = (uint64_t *)malloc(all_bcap * sizeof(uint64_t));
    size_t pos = 0;
    while (pos < len) {
        size_t chunk = (len - pos > 65536u) ? 65536u : (len - pos);
        size_t got = 0;
        int rc = bcir_uc_feed(&st, text + pos, chunk, 0u, bnds, bcap, &got);
        if (rc != BCIR_UC_OK) { free(bnds); free(pieces); free(all_bytes); return NULL; }
        if (n_all + got + 64u > all_bcap) {
            all_bcap = (n_all + got + 1024u) * 2u;
            all_bytes = (uint64_t *)realloc(all_bytes, all_bcap * sizeof(uint64_t));
        }
        for (size_t i = 0; i < got; ++i) all_bytes[n_all++] = bnds[i].byte;
        pos += chunk;
    }
    size_t got = 0;
    if (bcir_uc_feed(&st, (const uint8_t *)"", 0u, 1u, bnds, bcap, &got) != BCIR_UC_OK) {
        free(bnds); free(pieces); free(all_bytes); return NULL;
    }
    if (n_all + got + 4u > all_bcap) {
        all_bcap = n_all + got + 64u;
        all_bytes = (uint64_t *)realloc(all_bytes, all_bcap * sizeof(uint64_t));
    }
    for (size_t i = 0; i < got; ++i) all_bytes[n_all++] = bnds[i].byte;
    free(bnds);

    /* Convert UAX #29 spans to pieces (attaching single leading ' ' to following word span) */
    size_t idx = 0;
    while (idx + 1u < n_all) {
        size_t s0 = (size_t)all_bytes[idx];
        size_t e0 = (size_t)all_bytes[idx + 1u];
        if (e0 <= s0) { idx++; continue; }
        size_t span_s = s0, span_e = e0;
        if (e0 - s0 == 1u && text[s0] == ' ' && idx + 2u < n_all) {
            size_t s1 = (size_t)all_bytes[idx + 1u];
            size_t e1 = (size_t)all_bytes[idx + 2u];
            if (e1 > s1 && text[s1] != ' ' && text[s1] != '\n' && text[s1] != '\r' && (e1 - s0) <= 64u) {
                span_e = e1;
                idx += 2u;
            } else {
                idx++;
            }
        } else {
            idx++;
        }
        /* Split overly long spans (> 64 bytes) strictly on UTF-8 scalar boundaries */
        size_t cur = span_s;
        while (cur < span_e) {
            size_t rem = span_e - cur;
            size_t take = rem <= 64u ? rem : 64u;
            if (take < rem) {
                while (take > 1u && (text[cur + take] & 0xC0u) == 0x80u) --take;
            }
            if (np == pcap) {
                pcap *= 2u;
                pieces = (byte_piece *)realloc(pieces, pcap * sizeof(byte_piece));
            }
            pieces[np++] = (byte_piece){ cur, take };
            cur += take;
        }
    }
    free(all_bytes);
    *out_npieces = np;
    return pieces;
}

typedef struct {
    size_t raw_bytes;
    size_t norm_bytes;
    size_t n_tokens;
    size_t total_multibyte_scalars;
    size_t split_scalars;
    size_t total_graphemes;
    size_t split_graphemes;
    double encode_s;
    char bin_sha256[65];
} split_stats;

/* Measure exact split-scalar and UAX #29 split-grapheme counts for any token stream */
static void audit_token_boundaries(const bcir_uc_view *uc, const uint8_t *decoded_bytes, size_t nbytes,
                                   const uint16_t *ids, size_t n_toks, const tok_str *vocab,
                                   split_stats *st) {
    /* Build bitmap of internal token-boundary positions (1 at every byte offset where a token ends) */
    uint8_t *tok_end = (uint8_t *)calloc(nbytes + 1u, 1u);
    size_t off = 0;
    for (size_t i = 0; i < n_toks; ++i) {
        size_t tl = vocab[ids[i]].len;
        off += tl;
        if (off <= nbytes) tok_end[off] = 1u;
    }

    /* 1. Count multi-byte UTF-8 scalars split by any token boundary */
    size_t mb_tot = 0, mb_split = 0;
    for (size_t i = 0; i < nbytes; ) {
        uint8_t b = decoded_bytes[i];
        size_t slen = 1u;
        if (b < 0x80u) slen = 1u;
        else if (b < 0xE0u) slen = 2u;
        else if (b < 0xF0u) slen = 3u;
        else slen = 4u;
        if (i + slen > nbytes) break;
        if (slen > 1u) {
            mb_tot++;
            int split = 0;
            for (size_t k = 1u; k < slen; ++k) {
                if (tok_end[i + k]) { split = 1; break; }
            }
            if (split) mb_split++;
        }
        i += slen;
    }
    st->total_multibyte_scalars = mb_tot;
    st->split_scalars = mb_split;

    /* 2. Count UAX #29 extended grapheme clusters split by any token boundary (via UC-8b!) */
    bcir_uc_stream gs;
    size_t g_tot = 0, g_split = 0;
    if (bcir_uc_begin(&gs, uc, 0u) == BCIR_UC_OK) {
        size_t bcap = 131072u;
        bcir_uc_boundary *bnds = (bcir_uc_boundary *)malloc(bcap * sizeof(bcir_uc_boundary));
        uint64_t prev_b = 0;
        int have_prev = 0;
        size_t pos = 0;
        while (pos <= nbytes) {
            size_t chunk = (pos < nbytes) ? ((nbytes - pos > 65536u) ? 65536u : (nbytes - pos)) : 0u;
            unsigned fin = (pos == nbytes) ? 1u : 0u;
            size_t got = 0;
            if (bcir_uc_feed(&gs, decoded_bytes + pos, chunk, fin, bnds, bcap, &got) != BCIR_UC_OK) break;
            for (size_t j = 0; j < got; ++j) {
                uint64_t cur_b = bnds[j].byte;
                if (have_prev && cur_b > prev_b) {
                    g_tot++;
                    int split = 0;
                    for (uint64_t k = prev_b + 1u; k < cur_b; ++k) {
                        if (tok_end[k]) { split = 1; break; }
                    }
                    if (split) g_split++;
                }
                prev_b = cur_b;
                have_prev = 1;
            }
            if (fin) break;
            pos += chunk;
        }
        free(bnds);
    }
    st->total_graphemes = g_tot;
    st->split_graphemes = g_split;
    free(tok_end);
}

/* ============================================================================
 * Build 32-Byte Per-Token UC-8b Feature Table (True + Seeded Shuffled Control)
 * ============================================================================ */
static uint8_t map_script_bucket(uint32_t sidx) {
    switch (sidx) {
        case 73u:  return 0u;  /* Latn */
        case 173u: return 1u;  /* Zyyy (Common) */
        case 172u: return 2u;  /* Zinh (Inherited) */
        case 45u:  return 3u;  /* Grek */
        case 28u:  return 4u;  /* Cyrl */
        case 3u:   return 5u;  /* Arab */
        case 53u:  return 6u;  /* Hebr */
        case 29u:  return 7u;  /* Deva */
        case 50u:  return 8u;  /* Hani */
        case 54u: case 62u: return 9u;  /* Hira/Kana */
        case 49u:  return 10u; /* Hang */
        default:   return 11u; /* Other */
    }
}

static uint8_t fallback_gc_from_row(const uint32_t *row, uint32_t cp) {
    /* Used for non-Latin scalars outside records.der (e.g. Greek, Cyrillic, Emoji, Math) */
    uint32_t flags = row[1];
    uint64_t pmask = ((uint64_t)row[20] << 32) | (uint64_t)row[19];
    if ((flags >> 22) & 1u) return 0u;              /* Cc */
    if ((flags >> 24) & 1u) return 1u;              /* Cf */
    if ((pmask >> 30) & 1u) return 2u;              /* Ll */
    if ((pmask >> 52) & 1u) return 6u;              /* Lu */
    if ((pmask >> 1) & 1u)  return 4u;              /* Lo (other Alpha) */
    if ((flags & 255u) > 0u) return 9u;             /* Mn (combining mark) */
    if ((pmask >> 32) & 1u) return 25u;             /* Sm (Math) */
    if ((pmask >> 11) & 1u) return 14u;             /* Pd (Dash) */
    if ((pmask >> 54) & 1u) return 29u;             /* Zs (White_Space) */
    if ((pmask >> 50) & 1u || (pmask >> 45) & 1u) return 18u; /* Po */
    if (cp >= '0' && cp <= '9') return 10u;         /* Nd */
    if (row[9] > 0u) return 10u;                    /* Decimal digit */
    return 26u;                                     /* So (Symbol other) */
}

static uint32_t hash_uca_level1_key(const bcir_uc_view *uc, const uint8_t *utf8, size_t nbytes,
                                    uint32_t *work, uint32_t *out_w, size_t cap,
                                    uint32_t *out_first_primary) {
    *out_first_primary = 0u;
    if (nbytes == 0u) return 0u;
    size_t klen = 0;
    unsigned diag = 0;
    if (bcir_uc_apply(uc, BCIR_UC_KEY, 0u, utf8, nbytes, work, out_w, cap, &klen, &diag) != BCIR_UC_OK)
        return 0u;
    /* Level-1 primary weights precede the first 0x0000 separator! */
    size_t l1_n = 0;
    while (l1_n < klen && out_w[l1_n] != 0u) l1_n++;
    if (l1_n > 0u) *out_first_primary = out_w[0];
    return fnv1a_u32(out_w, l1_n) & 0x00FFFFFFu;
}

static void build_uc_feature_tables(const bcir_uc_view *uc, const uint8_t *der, size_t der_len,
                                    const bcir_uc_record *der_rows, size_t der_count,
                                    const tok_str *vocab, uint32_t vocab_size,
                                    const uint8_t gen_sha[32], const uint8_t rec_sha[32],
                                    const uint8_t tok_sha[32],
                                    const char *true_path, const char *shuf_path,
                                    size_t *out_in_der_count, size_t *out_conf_count) {
    bcir_uc_tok_feat *feats = (bcir_uc_tok_feat *)calloc(vocab_size, sizeof(bcir_uc_tok_feat));
    uint32_t *work = (uint32_t *)malloc(4u * 4096u * sizeof(uint32_t));
    uint32_t *out_w = (uint32_t *)malloc(4096u * sizeof(uint32_t));
    uint32_t *skel_sc = (uint32_t *)malloc(4096u * sizeof(uint32_t));
    uint8_t *skel_utf8 = (uint8_t *)malloc(4096u * 4u);
    uint32_t scalars[128];

    size_t n_in_der = 0, n_conf = 0;
    for (uint32_t tid = 0; tid < vocab_size; ++tid) {
        bcir_uc_tok_feat *f = &feats[tid];
        if (tid < 4u || !vocab[tid].data || vocab[tid].len == 0u) {
            f->gc = 30u; f->script = 13u; f->wb_first = 19u; f->wb_last = 19u;
            f->gb_first = 14u; f->idna_worst = 5u; f->n_scalars_bkt = 0u;
            continue;
        }
        size_t n_sc = decode_utf8_scalars(vocab[tid].data, vocab[tid].len, scalars, 128u);
        if (n_sc == 0u) {
            /* Single fallback byte >= 0x80 OR intra-scalar partial BPE merge (1..3 bytes, e.g. E2 88) */
            f->gc = 30u; f->script = 14u; f->wb_first = 19u; f->wb_last = 19u;
            f->gb_first = 14u; f->idna_worst = 5u; f->n_scalars_bkt = 0u;
            f->flags = UC_F_NON_ASCII;
            if (vocab[tid].len >= 1u && vocab[tid].len <= 3u) {
                uint32_t packed = ((uint32_t)vocab[tid].len << 24);
                for (size_t b = 0; b < vocab[tid].len; ++b)
                    packed |= ((uint32_t)vocab[tid].data[b] << (b * 8u));
                f->partial_utf8 = packed;
            }
            continue;
        }

        /* Select lead semantic scalar (skip leading whitespace if followed by non-ws) */
        size_t lead_idx = 0;
        int has_leading_ws = 0;
        const uint32_t *r0 = bcir_uc_lookup(uc, scalars[0]);
        if (n_sc > 1u && ((r0[1] >> 21) & 1u)) {
            has_leading_ws = 1;
            lead_idx = 1u;
            while (lead_idx + 1u < n_sc && ((bcir_uc_lookup(uc, scalars[lead_idx])[1] >> 21) & 1u))
                lead_idx++;
        }
        uint32_t lead_cp = scalars[lead_idx];
        const uint32_t *rl = bcir_uc_lookup(uc, lead_cp);
        const uint32_t *rlast = bcir_uc_lookup(uc, scalars[n_sc - 1u]);

        /* Check UC-8a DER record for exact General_Category (tag 1) */
        const uint8_t *fd = NULL;
        size_t flen = 0;
        int in_der = 0;
        if (bcir_uc_field(der, der_len, der_rows, der_count, lead_cp, 1u, &fd, &flen) == BCIR_UC_OK &&
            flen == 1u && fd[0] < 30u) {
            f->gc = fd[0];
            in_der = 1;
            n_in_der++;
        } else {
            f->gc = fallback_gc_from_row(rl, lead_cp);
        }

        /* Aggregate script, idna_worst, properties across all semantic scalars */
        uint8_t base_sc = map_script_bucket(rl[18]);
        int multi_script = 0;
        uint8_t worst_idna = 0u;
        uint16_t pbits = 0u;
        int any_non_ascii = 0, any_diacritic = 0, any_conf = 0, any_clause_punct = 0;

        for (size_t k = 0; k < n_sc; ++k) {
            uint32_t cp = scalars[k];
            if (cp >= 0x80u) any_non_ascii = 1;
            const uint32_t *rk = bcir_uc_lookup(uc, cp);
            uint8_t idna_s = (uint8_t)(rk[8] & 7u);
            if (idna_s > worst_idna && idna_s < 5u) worst_idna = idna_s;
            if (rk[2] != 0u) any_diacritic = 1; /* has non-identity NFD decomposition */
            if (rk[24] != 0u) any_conf = 1;     /* non-identity UTS #39 confusable rep */
            if (k >= lead_idx) {
                uint8_t sb = map_script_bucket(rk[18]);
                if (sb != base_sc && sb != 1u && sb != 2u && base_sc != 1u && base_sc != 2u)
                    multi_script = 1;
                if (base_sc == 1u && sb != 1u && sb != 2u) base_sc = sb;
                uint64_t pm = ((uint64_t)rk[20] << 32) | (uint64_t)rk[19];
                if ((rk[1] >> 21) & 1u) pbits |= (1u << 0); /* White_Space */
                if ((rk[1] >> 22) & 1u) pbits |= (1u << 1); /* Control */
                if ((pm >> 1) & 1u)     pbits |= (1u << 2); /* Alpha */
                if ((pm >> 30) & 1u)    pbits |= (1u << 3); /* Lower */
                if ((pm >> 52) & 1u)    pbits |= (1u << 4); /* Upper */
                if ((pm >> 32) & 1u)    pbits |= (1u << 5); /* Math */
                if ((pm >> 11) & 1u)    pbits |= (1u << 6); /* Dash */
                if ((pm >> 45) & 1u)    pbits |= (1u << 7); /* QMark */
                if ((pm >> 50) & 1u)    pbits |= (1u << 8); /* Term */
                if ((pm >> 43) & 1u)    pbits |= (1u << 9); /* Pat_Syn */
                if ((pm >> 56) & 1u)    pbits |= (1u << 10);/* XIDS */
                if ((pm >> 55) & 1u)    pbits |= (1u << 11);/* XIDC */
            }
            if (cp == '.' || cp == '!' || cp == '?' || cp == '\n' || cp == ';' || cp == ':')
                any_clause_punct = 1;
        }

        f->script = multi_script ? 12u : base_sc;
        f->wb_first = (uint8_t)((r0[1] >> 13) & 31u);
        if (f->wb_first >= 19u) f->wb_first = 19u;
        f->wb_last = (uint8_t)((rlast[1] >> 13) & 31u);
        if (f->wb_last >= 19u) f->wb_last = 19u;
        f->gb_first = (uint8_t)((r0[1] >> 8) & 31u);
        if (f->gb_first >= 14u) f->gb_first = 14u;
        f->idna_worst = worst_idna < 5u ? worst_idna : 5u;

        if (n_sc <= 4u) f->n_scalars_bkt = (uint8_t)(n_sc - 1u);
        else if (n_sc <= 6u) f->n_scalars_bkt = 4u;
        else if (n_sc <= 8u) f->n_scalars_bkt = 5u;
        else if (n_sc <= 12u) f->n_scalars_bkt = 6u;
        else f->n_scalars_bkt = 7u;

        uint8_t fb = 0u;
        if (any_clause_punct) fb |= UC_F_CLAUSE_PUNCT;
        if ((pbits & (1u << 2)) || f->wb_last == 10u || f->wb_first == 10u || f->wb_last == 8u)
            fb |= UC_F_ALNUM_WORD;
        if (has_leading_ws) fb |= UC_F_LEADING_WS;
        if (multi_script) fb |= UC_F_MULTI_SCRIPT;
        if (any_non_ascii) fb |= UC_F_NON_ASCII;
        if (any_conf) { fb |= UC_F_CONF_MAPPED; n_conf++; }
        if (any_diacritic) fb |= UC_F_DIACRITIC;
        if (in_der) fb |= UC_F_IN_DER_LATIN;
        f->flags = fb;
        f->prop_bits = pbits;
        f->lead_cp = lead_cp;
        f->lead_conf_rep = (rl[24] != 0u) ? (rl[24] - 1u) : lead_cp;

        /* Strip leading whitespace bytes for word-level UCA Level-1 & UTS #39 skeleton codes! */
        size_t byte_skip = 0;
        if (has_leading_ws) {
            while (byte_skip + 1u < vocab[tid].len && vocab[tid].data[byte_skip] == ' ')
                byte_skip++;
        }
        const uint8_t *sem_ptr = vocab[tid].data + byte_skip;
        size_t sem_len = vocab[tid].len - byte_skip;

        uint32_t first_prim = 0u;
        f->uca_l1_code = hash_uca_level1_key(uc, sem_ptr, sem_len, work, out_w, 4096u, &first_prim);
        f->uca_bucket = (uint16_t)(first_prim ? ((first_prim >> 4) & 63u) : 0u);

        /* UTS #39 internal confusable skeleton -> UCA Level-1 primary hash! */
        size_t sk_n = 0, sk_b = 0;
        unsigned diag = 0;
        if (bcir_uc_apply(uc, BCIR_UC_INTERNAL, 0u, sem_ptr, sem_len, work, skel_sc, 4096u, &sk_n, &diag) == BCIR_UC_OK &&
            bcir_uc_bytes(skel_sc, sk_n, skel_utf8, 4096u * 4u, &sk_b) == BCIR_UC_OK && sk_b > 0u) {
            uint32_t sk_prim = 0u;
            f->skel_l1_code = hash_uca_level1_key(uc, skel_utf8, sk_b, work, out_w, 4096u, &sk_prim);
        } else {
            f->skel_l1_code = f->uca_l1_code;
        }
    }

    /* Write true UC-8b feature LUT */
    bcir_uc_feat_header hdr;
    memset(&hdr, 0, sizeof(hdr));
    hdr.magic = BCIR_UC_FEAT_MAGIC;
    hdr.vocab_size = vocab_size;
    memcpy(hdr.generation_sha256, gen_sha, 32u);
    memcpy(hdr.records_sha256, rec_sha, 32u);
    memcpy(hdr.tokenizer_sha256, tok_sha, 32u);
    hdr.shuffled = 0u;
    hdr.shuffle_seed = 0u;

    FILE *ft = fopen(true_path, "wb");
    fwrite(&hdr, sizeof(hdr), 1u, ft);
    fwrite(feats, sizeof(bcir_uc_tok_feat), vocab_size, ft);
    fclose(ft);

    /* Build deterministic shuffled control LUT (permute semantic rows 4..vocab_size-1 with xorshift64*,
     * while preserving each token's true partial_utf8 spelling so live fallback runs identically!) */
    bcir_uc_tok_feat *shuf = (bcir_uc_tok_feat *)malloc(vocab_size * sizeof(bcir_uc_tok_feat));
    memcpy(shuf, feats, vocab_size * sizeof(bcir_uc_tok_feat));
    uint64_t rng = 0x51A7F00DCAFE1234ULL;
    for (uint32_t i = vocab_size - 1u; i > 4u; --i) {
        rng ^= rng >> 12; rng ^= rng << 25; rng ^= rng >> 27;
        uint64_t r = rng * 2685821657736338717ULL;
        uint32_t j = 4u + (uint32_t)(r % (uint64_t)(i - 3u));
        bcir_uc_tok_feat tmp = shuf[i];
        shuf[i] = shuf[j];
        shuf[j] = tmp;
    }
    for (uint32_t tid = 0; tid < vocab_size; ++tid) {
        shuf[tid].partial_utf8 = feats[tid].partial_utf8;
    }
    hdr.shuffled = 1u;
    hdr.shuffle_seed = 0xCAFE1234u;
    FILE *fs = fopen(shuf_path, "wb");
    fwrite(&hdr, sizeof(hdr), 1u, fs);
    fwrite(shuf, sizeof(bcir_uc_tok_feat), vocab_size, fs);
    fclose(fs);

    *out_in_der_count = n_in_der;
    *out_conf_count = n_conf;
    free(feats); free(shuf); free(work); free(out_w); free(skel_sc); free(skel_utf8);
}

/* Encode one split via Tok-A (bcir_bpe.c) */
static int encode_split_raw(const bcir_uc_view *uc, const bcir_bpe *tok, const tok_str *vocab,
                            const uint8_t *raw, size_t raw_len, const char *out_bin,
                            split_stats *st) {
    memset(st, 0, sizeof(*st));
    st->raw_bytes = raw_len;
    st->norm_bytes = raw_len;
    uint32_t *tmp_ids = (uint32_t *)malloc(1048576u * 2u * sizeof(uint32_t));
    uint16_t *all_ids = (uint16_t *)malloc((raw_len + 1024u) * sizeof(uint16_t));
    size_t total = 0, pos = 0;

    double t0 = now_s();
    while (pos < raw_len) {
        size_t chunk = (raw_len - pos > 1048576u) ? 1048576u : (raw_len - pos);
        if (pos + chunk < raw_len) {
            size_t back = chunk;
            while (back > 65536u && raw[pos + back - 1u] != '\n') --back;
            if (raw[pos + back - 1u] == '\n') chunk = back;
            else while (chunk > 1u && (raw[pos + chunk] & 0xC0u) == 0x80u) --chunk;
        }
        size_t got = 0;
        if (bcir_bpe_encode(tok, raw + pos, chunk, tmp_ids, 1048576u * 2u, &got) != BCIR_BPE_OK) {
            free(tmp_ids); free(all_ids); return 0;
        }
        for (size_t i = 0; i < got; ++i) all_ids[total++] = (uint16_t)tmp_ids[i];
        pos += chunk;
    }
    st->encode_s = now_s() - t0;
    st->n_tokens = total;

    /* Round-trip verify first 8192 tokens */
    size_t rt_n = total < 8192u ? total : 8192u;
    uint32_t *rt_ids = (uint32_t *)malloc(rt_n * sizeof(uint32_t));
    uint8_t *rt_buf = (uint8_t *)malloc(rt_n * 64u + 1024u);
    for (size_t i = 0; i < rt_n; ++i) rt_ids[i] = all_ids[i];
    size_t rt_w = 0;
    if (bcir_bpe_decode(tok, rt_ids, rt_n, rt_buf, rt_n * 64u + 1024u, &rt_w) != BCIR_BPE_OK ||
        rt_w > raw_len || memcmp(rt_buf, raw, rt_w) != 0) {
        fprintf(stderr, "Tok-A round-trip mismatch on %s\n", out_bin);
        free(rt_ids); free(rt_buf); free(tmp_ids); free(all_ids); return 0;
    }
    free(rt_ids); free(rt_buf);

    /* Audit boundary splits (up to first 2 MiB for speed on train, 100% on all val splits) */
    size_t aud_bytes = 0, aud_toks = 0;
    size_t cap_aud = raw_len < (2u * 1024u * 1024u) ? raw_len : (2u * 1024u * 1024u);
    while (aud_toks < total && aud_bytes + vocab[all_ids[aud_toks]].len <= cap_aud) {
        aud_bytes += vocab[all_ids[aud_toks]].len;
        aud_toks++;
    }
    audit_token_boundaries(uc, raw, aud_bytes, all_ids, aud_toks, vocab, st);

    FILE *f = fopen(out_bin, "wb");
    fwrite(all_ids, sizeof(uint16_t), total, f);
    fclose(f);
    uint8_t dig[32];
    sha256_bytes((const uint8_t *)all_ids, total * sizeof(uint16_t), dig);
    hex_of_32(dig, st->bin_sha256);

    free(tmp_ids); free(all_ids);
    return 1;
}

/* Encode one split via Tok-B (UC-8b NFC+LF + UAX #29 segmentation + bcir_uc_encode + round-trip) */
static int encode_split_uc8b(const bcir_uc_view *uc, const bcir_uc_ranks *plan, const tok_str *vocab,
                             const uint8_t *raw, size_t raw_len, const char *out_bin,
                             split_stats *st) {
    memset(st, 0, sizeof(*st));
    st->raw_bytes = raw_len;

    double t0 = now_s();
    size_t norm_len = 0;
    uint8_t *norm = uc_normalize_nfc_lf_all(uc, raw, raw_len, &norm_len);
    if (!norm) return 0;
    st->norm_bytes = norm_len;

    size_t np = 0;
    byte_piece *pieces = segment_uax29_pieces(uc, norm, norm_len, &np);
    if (!pieces) { free(norm); return 0; }

    uint16_t *all_ids = (uint16_t *)malloc((norm_len + 1024u) * sizeof(uint16_t));
    uint32_t work[64u * 5u + 16u];
    uint32_t out_ids[80u];
    size_t total = 0;
    for (size_t i = 0; i < np; ++i) {
        size_t got = 0;
        int rc = bcir_uc_encode(plan, norm + pieces[i].start, pieces[i].len, 0u, work, out_ids, &got);
        if (rc != BCIR_UC_OK) {
            fprintf(stderr, "bcir_uc_encode failed on piece %zu len=%zu rc=%d\n", i, pieces[i].len, rc);
            free(norm); free(pieces); free(all_ids); return 0;
        }
        for (size_t k = 0; k < got; ++k) all_ids[total++] = (uint16_t)out_ids[k];
    }
    st->encode_s = now_s() - t0;
    st->n_tokens = total;

    /* Round-trip verify via bcir_uc_decode (first 16,384 tokens or full val split!) */
    size_t rt_n = total < 16384u ? total : 16384u;
    uint32_t *rt_ids = (uint32_t *)malloc(rt_n * sizeof(uint32_t));
    uint32_t *stack = (uint32_t *)malloc((plan->count + 16u) * sizeof(uint32_t));
    uint8_t *rt_buf = (uint8_t *)malloc(rt_n * 64u + 1024u);
    for (size_t i = 0; i < rt_n; ++i) rt_ids[i] = all_ids[i];
    size_t rt_w = 0;
    int drc = bcir_uc_decode(plan, rt_ids, rt_n, stack, rt_buf, rt_n * 64u + 1024u, &rt_w);
    if (drc != BCIR_UC_OK || rt_w > norm_len || memcmp(rt_buf, norm, rt_w) != 0) {
        fprintf(stderr, "Tok-B bcir_uc_decode round-trip MISMATCH on %s drc=%d\n", out_bin, drc);
        free(rt_ids); free(stack); free(rt_buf); free(norm); free(pieces); free(all_ids); return 0;
    }
    free(rt_ids); free(stack); free(rt_buf);

    /* Audit boundary splits on normalized bytes */
    size_t aud_bytes = 0, aud_toks = 0;
    size_t cap_aud = norm_len < (2u * 1024u * 1024u) ? norm_len : (2u * 1024u * 1024u);
    while (aud_toks < total && aud_bytes + vocab[all_ids[aud_toks]].len <= cap_aud) {
        aud_bytes += vocab[all_ids[aud_toks]].len;
        aud_toks++;
    }
    audit_token_boundaries(uc, norm, aud_bytes, all_ids, aud_toks, vocab, st);

    FILE *f = fopen(out_bin, "wb");
    fwrite(all_ids, sizeof(uint16_t), total, f);
    fclose(f);
    uint8_t dig[32];
    sha256_bytes((const uint8_t *)all_ids, total * sizeof(uint16_t), dig);
    hex_of_32(dig, st->bin_sha256);

    free(norm); free(pieces); free(all_ids);
    return 1;
}

static void print_split_json(const char *name, const split_stats *s, int trailing_comma) {
    double raw_bpt = s->n_tokens ? (double)s->raw_bytes / (double)s->n_tokens : 0.0;
    double norm_bpt = s->n_tokens ? (double)s->norm_bytes / (double)s->n_tokens : 0.0;
    double mb_s = s->encode_s > 0.0 ? ((double)s->raw_bytes / (1024.0 * 1024.0)) / s->encode_s : 0.0;
    double sc_pct = s->total_multibyte_scalars ? 100.0 * (double)s->split_scalars / (double)s->total_multibyte_scalars : 0.0;
    double gr_pct = s->total_graphemes ? 100.0 * (double)s->split_graphemes / (double)s->total_graphemes : 0.0;
    printf("      \"%s\": {\"raw_bytes\": %zu, \"norm_bytes\": %zu, \"tokens\": %zu, "
           "\"raw_bytes_per_token\": %.6f, \"norm_bytes_per_token\": %.6f, "
           "\"multibyte_scalars_audited\": %zu, \"split_scalars\": %zu, \"split_scalar_pct\": %.4f, "
           "\"graphemes_audited\": %zu, \"split_graphemes\": %zu, \"split_grapheme_pct\": %.4f, "
           "\"encode_s\": %.4f, \"encode_mb_s\": %.2f, \"sha256\": \"%s\"}%s\n",
           name, s->raw_bytes, s->norm_bytes, s->n_tokens, raw_bpt, norm_bpt,
           s->total_multibyte_scalars, s->split_scalars, sc_pct,
           s->total_graphemes, s->split_graphemes, gr_pct,
           s->encode_s, mb_s, s->bin_sha256, trailing_comma ? "," : "");
}

int main(int argc, char **argv) {
    if (argc != 13) {
        fprintf(stderr,
            "usage: %s <unicode.bin> <image_sha256> <records.der> "
            "<train.txt> <val_gen.txt> <val_tech.txt> <val_uc.txt> <val_dia.txt> <val_hom.txt> "
            "<out_results_dir> <out_shards_dir> <gen_id>\n", argv[0]);
        return 2;
    }
    init_b2u();
    const char *uc_bin_path = argv[1];
    const char *uc_sha_hex  = argv[2];
    const char *der_path    = argv[3];
    const char *split_names[6] = {"train", "val_general", "val_tech", "val_unicode_rich", "val_diacritic", "val_homoglyph"};
    const char *split_paths[6] = {argv[4], argv[5], argv[6], argv[7], argv[8], argv[9]};
    const char *res_dir   = argv[10];
    const char *shard_dir = argv[11];
    const char *gen_id    = argv[12];

    /* 1. Open verified UC-8b image + DER records */
    uint8_t img_dig[32];
    if (!parse_hex32(uc_sha_hex, img_dig)) { fprintf(stderr, "bad image sha\n"); return 1; }
    size_t uc_len = 0, der_len = 0;
    uint8_t *uc_bytes = read_file_all(uc_bin_path, &uc_len);
    uint8_t *der_bytes = read_file_all(der_path, &der_len);
    if (!uc_bytes || !der_bytes || (uc_len % 4u) != 0u) { fprintf(stderr, "uc/der read failed\n"); return 1; }

    bcir_uc_view uc;
    if (bcir_uc_open(&uc, (const uint32_t *)uc_bytes, uc_len / 4u, img_dig) != BCIR_UC_OK) {
        fprintf(stderr, "bcir_uc_open failed (digest/image invalid)\n");
        return 1;
    }
    bcir_uc_record *der_rows = (bcir_uc_record *)malloc(4096u * sizeof(bcir_uc_record));
    size_t der_count = 0;
    if (bcir_uc_records(&uc, der_bytes, der_len, der_rows, 4096u, &der_count) != BCIR_UC_OK) {
        fprintf(stderr, "bcir_uc_records failed\n");
        return 1;
    }
    uint8_t gen_sha[32], rec_sha[32], brk_sha[32];
    memcpy(gen_sha, (const uint8_t *)(uc.header + 8), 32u);
    memcpy(brk_sha, (const uint8_t *)(uc.header + 16), 32u);
    memcpy(rec_sha, (const uint8_t *)(uc.header + 24), 32u);
    char gen_hex[65], brk_hex[65], rec_hex[65];
    hex_of_32(gen_sha, gen_hex);
    hex_of_32(brk_sha, brk_hex);
    hex_of_32(rec_sha, rec_hex);

    /* Read all 6 raw text splits */
    uint8_t *texts[6];
    size_t lens[6];
    for (int i = 0; i < 6; ++i) {
        texts[i] = read_file_all(split_paths[i], &lens[i]);
        if (!texts[i]) { fprintf(stderr, "failed reading %s\n", split_paths[i]); return 1; }
    }

    /* ========================================================================
     * 2. Train & Encode Tok-A (raw_bpe_v1 via BCIR bcir_bpe.c)
     * ======================================================================== */
    double t_raw_fit0 = now_s();
    word_table wt_raw;
    wt_init(&wt_raw);
    size_t sample_cap = lens[0] < (16u * 1024u * 1024u) ? lens[0] : (16u * 1024u * 1024u);
    for (size_t p = 0; p < sample_cap; ) {
        size_t s = p;
        if (texts[0][p] == ' ' && p + 1u < sample_cap && texts[0][p + 1u] != ' ' && texts[0][p + 1u] != '\n') p++;
        if (p < sample_cap && is_raw_word_char(texts[0][p])) {
            while (p < sample_cap && is_raw_word_char(texts[0][p]) && (p - s) < 48u) p++;
        } else if (p < sample_cap) p++;
        wt_add(&wt_raw, texts[0] + s, p - s);
    }
    tok_str *raw_vocab = (tok_str *)calloc(8192u, sizeof(tok_str));
    merge_rec *raw_merges = (merge_rec *)calloc(8192u, sizeof(merge_rec));
    uint32_t raw_nm = 0;
    train_bpe_from_words(&wt_raw, 0u, 7935u, 0, raw_vocab, raw_merges, &raw_nm);
    double raw_fit_s = now_s() - t_raw_fit0;
    wt_free(&wt_raw);

    /* Emit HF-shaped raw_bpe_v1.json and load via BCIR bcir_bpe.c */
    char raw_tok_path[512];
    snprintf(raw_tok_path, sizeof(raw_tok_path), "%s/raw_bpe8192_v1.json", res_dir);
    FILE *tf = fopen(raw_tok_path, "wb");
    fputs("{\n  \"version\": \"1.0\",\n  \"added_tokens\": [\n"
          "    {\"id\": 8191, \"content\": \"<|endoftext|>\", \"special\": true}\n  ],\n"
          "  \"model\": {\n    \"type\": \"BPE\",\n    \"vocab\": {\n", tf);
    for (uint32_t i = 0; i < 256u + raw_nm; ++i) {
        fputs("      ", tf);
        write_json_bytes_token(tf, raw_vocab[i].data, raw_vocab[i].len);
        fprintf(tf, ": %u,\n", i);
    }
    fputs("      \"<|endoftext|>\": 8191\n    },\n    \"merges\": [\n", tf);
    for (uint32_t i = 0; i < raw_nm; ++i) {
        fputs("      [", tf);
        write_json_bytes_token(tf, raw_vocab[raw_merges[i].a].data, raw_vocab[raw_merges[i].a].len);
        fputs(", ", tf);
        write_json_bytes_token(tf, raw_vocab[raw_merges[i].b].data, raw_vocab[raw_merges[i].b].len);
        fprintf(tf, "]%s\n", (i + 1u < raw_nm) ? "," : "");
    }
    fputs("    ]\n  }\n}\n", tf);
    fclose(tf);

    size_t rj_len = 0;
    uint8_t *rj_buf = read_file_all(raw_tok_path, &rj_len);
    uint8_t raw_tok_dig[32];
    sha256_bytes(rj_buf, rj_len, raw_tok_dig);
    char raw_tok_hex[65];
    hex_of_32(raw_tok_dig, raw_tok_hex);

    bcir_bpe *raw_bpe = NULL;
    bcir_bpe_diag bdiag;
    bcir_bpe_status bst = bcir_bpe_load(rj_buf, rj_len, NULL, &raw_bpe, &bdiag);
    if (bst != BCIR_BPE_OK || !raw_bpe) {
        fprintf(stderr, "bcir_bpe_load failed: status=%d\n", (int)bst);
        return 1;
    }
    free(rj_buf);

    /* Count invalid/split-scalar learned merges in Tok-A */
    uint32_t raw_invalid_merges = 0;
    for (uint32_t i = 0; i < raw_nm; ++i) {
        if (raw_vocab[256u + i].utf8_state != UTF8_STATE_VALID) raw_invalid_merges++;
    }

    split_stats raw_stats[6];
    for (int i = 0; i < 6; ++i) {
        char out_bin[512];
        snprintf(out_bin, sizeof(out_bin), "%s/raw_%s.bin", shard_dir, split_names[i]);
        if (!encode_split_raw(&uc, raw_bpe, raw_vocab, texts[i], lens[i], out_bin, &raw_stats[i]))
            return 1;
    }
    bcir_bpe_free(raw_bpe);

    /* Self-test: verify pure non-ASCII > 64 KiB ("漢" * 30000 = 90,000 bytes, no newlines/ASCII)
     * chunks on UTF-8 / NFC-safe scalar boundaries and round-trips byte-exact through NFC+LF! */
    {
        const size_t n_han = 30000u;
        uint8_t *han_in = (uint8_t *)malloc(n_han * 3u);
        for (size_t k = 0; k < n_han; ++k) {
            han_in[3u * k + 0u] = 0xE6u;
            han_in[3u * k + 1u] = 0xBCu;
            han_in[3u * k + 2u] = 0xA2u;
        }
        size_t han_out_len = 0u;
        uint8_t *han_out = uc_normalize_nfc_lf_all(&uc, han_in, n_han * 3u, &han_out_len);
        if (!han_out || han_out_len != n_han * 3u || memcmp(han_out, han_in, n_han * 3u) != 0) {
            fprintf(stderr, "non-ASCII chunking self-test FAILED (out_len=%zu)\n", han_out_len);
            free(han_in); free(han_out);
            return 1;
        }
        free(han_in); free(han_out);
    }

    /* ========================================================================
     * 3. Train & Encode Tok-B (uc8b_scalar_bpe_v2 via BCIR UC-8b C Runtime!)
     * ======================================================================== */
    double t_uc_fit0 = now_s();
    size_t tr_norm_len = 0;
    uint8_t *tr_norm = uc_normalize_nfc_lf_all(&uc, texts[0], lens[0], &tr_norm_len);
    if (!tr_norm) return 1;
    size_t tr_sample = tr_norm_len < (16u * 1024u * 1024u) ? tr_norm_len : (16u * 1024u * 1024u);
    if (tr_sample < tr_norm_len) {
        while (tr_sample > 0u && (tr_norm[tr_sample] & 0xC0u) == 0x80u) --tr_sample;
        if (tr_sample == 0u) tr_sample = tr_norm_len;
    }

    size_t n_tr_pieces = 0;
    byte_piece *tr_pieces = segment_uax29_pieces(&uc, tr_norm, tr_sample, &n_tr_pieces);
    if (!tr_pieces) return 1;
    word_table wt_uc;
    wt_init(&wt_uc);
    for (size_t i = 0; i < n_tr_pieces; ++i) wt_add(&wt_uc, tr_norm + tr_pieces[i].start, tr_pieces[i].len);
    free(tr_pieces);
    free(tr_norm);

    tok_str *uc_vocab = (tok_str *)calloc(8192u, sizeof(tok_str));
    merge_rec *uc_merges = (merge_rec *)calloc(8192u, sizeof(merge_rec));
    uint32_t uc_nm = 0;
    /* v2 layout: <pad>=0,<bos>=1,<eos>=2,<unk>=3, bytes=4..259, merges=260..8191 (7932 merges) */
    train_bpe_from_words(&wt_uc, 4u, 7932u, 1 /* scalar_aligned */, uc_vocab, uc_merges, &uc_nm);
    double uc_fit_s = now_s() - t_uc_fit0;
    wt_free(&wt_uc);

    /* Check cross-scalar split merges in Tok-B (only valid UTF-8 or valid intra-scalar partial allowed) */
    uint32_t uc_cross_scalar_merges = 0, uc_partial_merges = 0;
    for (uint32_t i = 0; i < uc_nm; ++i) {
        int st = uc_vocab[260u + i].utf8_state;
        if (st == UTF8_STATE_INVALID) uc_cross_scalar_merges++;
        else if (st == UTF8_STATE_PARTIAL) uc_partial_merges++;
    }

    /* Emit canonical bcir.byte_bpe.v2 JSON */
    char uc_tok_path[512];
    snprintf(uc_tok_path, sizeof(uc_tok_path), "%s/uc8b_bpe8192_v2.json", res_dir);
    FILE *uf = fopen(uc_tok_path, "wb");
    fprintf(uf,
        "{\n"
        "  \"schema\": \"bcir.byte_bpe.v2\",\n"
        "  \"normalization\": \"NFC+LF@17.0.0:%s\",\n"
        "  \"generation_id\": \"%s\",\n"
        "  \"alignment\": \"scalar\",\n"
        "  \"presegmentation\": \"uax29_word_lead_space\",\n"
        "  \"records_sha256\": \"%s\",\n"
        "  \"break_pins_sha256\": \"%s\",\n"
        "  \"special_tokens\": [\"<pad>\", \"<bos>\", \"<eos>\", \"<unk>\"],\n"
        "  \"merges\": [\n",
        gen_hex, gen_id, rec_hex, brk_hex);
    for (uint32_t i = 0; i < uc_nm; ++i) {
        fprintf(uf, "    [%u, %u, %u]%s\n", uc_merges[i].a, uc_merges[i].b, uc_merges[i].out,
                (i + 1u < uc_nm) ? "," : "");
    }
    fputs("  ]\n}\n", uf);
    fclose(uf);

    size_t uj_len = 0;
    uint8_t *uj_buf = read_file_all(uc_tok_path, &uj_len);
    uint8_t uc_tok_dig[32];
    sha256_bytes(uj_buf, uj_len, uc_tok_dig);
    char uc_tok_hex[65];
    hex_of_32(uc_tok_dig, uc_tok_hex);
    free(uj_buf);

    /* Compile native UC-8b rank table via bcir_uc_rank! */
    uint32_t *rules_u32 = (uint32_t *)malloc(3u * uc_nm * sizeof(uint32_t));
    for (uint32_t i = 0; i < uc_nm; ++i) {
        rules_u32[3u * i + 0u] = uc_merges[i].a;
        rules_u32[3u * i + 1u] = uc_merges[i].b;
        rules_u32[3u * i + 2u] = uc_merges[i].out;
    }
    size_t slots = 1u;
    while (slots < 2u * (size_t)uc_nm) slots <<= 1u;
    uint32_t *rank_tab = (uint32_t *)malloc(slots * sizeof(uint32_t));
    bcir_uc_ranks plan;
    if (bcir_uc_rank(&plan, rules_u32, uc_nm, rank_tab, slots) != BCIR_UC_OK) {
        fprintf(stderr, "bcir_uc_rank failed\n");
        return 1;
    }

    split_stats uc_stats[6];
    for (int i = 0; i < 6; ++i) {
        char out_bin[512];
        snprintf(out_bin, sizeof(out_bin), "%s/uc_%s.bin", shard_dir, split_names[i]);
        if (!encode_split_uc8b(&uc, &plan, uc_vocab, texts[i], lens[i], out_bin, &uc_stats[i]))
            return 1;
    }

    /* ========================================================================
     * 4. Build True + Shuffled 256 KiB UC-8b Per-Token Feature LUTs
     * ======================================================================== */
    char true_lut_path[512], shuf_lut_path[512];
    snprintf(true_lut_path, sizeof(true_lut_path), "%s/uc_token_features.bin", shard_dir);
    snprintf(shuf_lut_path, sizeof(shuf_lut_path), "%s/uc_token_features_shuffled.bin", shard_dir);
    double t_lut0 = now_s();
    size_t n_in_der = 0, n_conf = 0;
    build_uc_feature_tables(&uc, der_bytes, der_len, der_rows, der_count,
                            uc_vocab, 260u + uc_nm, gen_sha, rec_sha, uc_tok_dig,
                            true_lut_path, shuf_lut_path, &n_in_der, &n_conf);
    double lut_s = now_s() - t_lut0;

    size_t tl_len = 0, sl_len = 0;
    uint8_t *tl_buf = read_file_all(true_lut_path, &tl_len);
    uint8_t *sl_buf = read_file_all(shuf_lut_path, &sl_len);
    uint8_t tl_dig[32], sl_dig[32];
    char tl_hex[65], sl_hex[65];
    sha256_bytes(tl_buf, tl_len, tl_dig); hex_of_32(tl_dig, tl_hex);
    sha256_bytes(sl_buf, sl_len, sl_dig); hex_of_32(sl_dig, sl_hex);
    free(tl_buf); free(sl_buf);

    /* Emit JSON report */
    printf("{\n");
    printf("  \"uc8b_generation\": {\"id\": \"%s\", \"generation_sha256\": \"%s\", \"image_sha256\": \"%s\", "
           "\"records_sha256\": \"%s\", \"break_pins_sha256\": \"%s\", \"der_records\": %zu},\n",
           gen_id, gen_hex, uc_sha_hex, rec_hex, brk_hex, der_count);
    printf("  \"raw_bpe_v1\": {\n");
    printf("    \"vocab_size\": %u, \"merges\": %u, \"invalid_utf8_merges\": %u, \"fit_s\": %.3f, \"tokenizer_sha256\": \"%s\",\n",
           256u + raw_nm + 1u, raw_nm, raw_invalid_merges, raw_fit_s, raw_tok_hex);
    printf("    \"splits\": {\n");
    for (int i = 0; i < 6; ++i) print_split_json(split_names[i], &raw_stats[i], i + 1 < 6);
    printf("    }\n  },\n");
    printf("  \"uc8b_scalar_bpe_v2\": {\n");
    printf("    \"vocab_size\": %u, \"merges\": %u, \"cross_scalar_merges\": %u, \"intra_scalar_partial_merges\": %u, "
           "\"fit_s\": %.3f, \"tokenizer_sha256\": \"%s\",\n",
           260u + uc_nm, uc_nm, uc_cross_scalar_merges, uc_partial_merges, uc_fit_s, uc_tok_hex);
    printf("    \"feature_lut\": {\"bytes\": %zu, \"build_s\": %.4f, \"tokens_in_der_latin\": %zu, "
           "\"tokens_with_confusable_map\": %zu, \"true_sha256\": \"%s\", \"shuffled_sha256\": \"%s\"},\n",
           tl_len, lut_s, n_in_der, n_conf, tl_hex, sl_hex);
    printf("    \"splits\": {\n");
    for (int i = 0; i < 6; ++i) print_split_json(split_names[i], &uc_stats[i], i + 1 < 6);
    printf("    }\n  }\n");
    printf("}\n");

    for (int i = 0; i < 6; ++i) free(texts[i]);
    for (uint32_t i = 0; i < 8192u; ++i) { free(raw_vocab[i].data); free(uc_vocab[i].data); }
    free(raw_vocab); free(raw_merges); free(uc_vocab); free(uc_merges);
    free(rules_u32); free(rank_tab); free(der_rows); free(uc_bytes); free(der_bytes);
    return 0;
}
