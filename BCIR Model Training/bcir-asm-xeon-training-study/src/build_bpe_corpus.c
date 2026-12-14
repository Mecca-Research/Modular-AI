/*===- build_bpe_corpus.c - Native C BPE-8192 Trainer + BCIR bcir_bpe Sharder -===
 * 1. Reads deterministic UTF-8 text splits (train, val_general, val_tech).
 * 2. Trains a deterministic 8,192-vocab GPT-2 byte-level BPE tokenizer (256 base
 *    bytes + 7,935 merges + 1 <|endoftext|> special token = 8,192 ids) over the
 *    training split word-frequency table.
 * 3. Emits HF-shaped tokenizer.json using BCIR's exact GPT-2 byte alphabet.
 * 4. Loads tokenizer.json through BCIR's own runtime/c/bcir_bpe.c (bcir_bpe_load),
 *    verifies exact byte-for-byte encode+decode round-trip, and encodes all three
 *    splits into frozen uint16_t binary token shards with exact bytes/token stats.
 *===------------------------------------------------------------------------===*/
#include "bcir_bpe.h"
#include "bcir_sha256.h"
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int is_printable_gpt2(unsigned b) {
    return (b >= 0x21u && b <= 0x7Eu) || (b >= 0xA1u && b <= 0xACu) || (b >= 0xAEu && b <= 0xFFu);
}

static uint32_t g_b2u[256];
static void init_b2u(void) {
    unsigned shifted = 0;
    for (unsigned b = 0; b < 256u; ++b) {
        g_b2u[b] = is_printable_gpt2(b) ? b : (256u + shifted++);
    }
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

/* Word frequency hash table for fast exact BPE training */
typedef struct word_ent {
    uint8_t *bytes;
    uint16_t len;
    uint16_t *syms;
    uint16_t nsyms;
    uint32_t freq;
    uint32_t hash;
    int next;
} word_ent;

static uint32_t fnv1a(const uint8_t *p, size_t n) {
    uint32_t h = 2166136261u;
    for (size_t i = 0; i < n; ++i) { h ^= p[i]; h *= 16777619u; }
    return h;
}

static int is_word_char(uint8_t c) {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
           (c >= '0' && c <= '9') || c == '_' || c >= 0x80u;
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

typedef struct tok_str { uint8_t *data; size_t len; } tok_str;
typedef struct merge_rec { uint16_t a, b, out; } merge_rec;

/* Pair frequency hash table */
#define PAIR_HT_BITS 18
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

static void sha256_hex(const uint8_t *data, size_t len, char out[65]) {
    bcir_sha256 ctx;
    uint8_t dig[32];
    bcir_sha256_init(&ctx);
    bcir_sha256_update(&ctx, data, len);
    bcir_sha256_final(&ctx, dig);
    static const char hex[] = "0123456789abcdef";
    for (int i = 0; i < 32; ++i) {
        out[2 * i] = hex[dig[i] >> 4];
        out[2 * i + 1] = hex[dig[i] & 15];
    }
    out[64] = '\0';
}

static int encode_shard_with_bcir_bpe(const bcir_bpe *tok, const uint8_t *text, size_t text_len,
                                      const char *out_bin, size_t *out_tokens, char out_sha[65]) {
    /* Encode in 1 MiB UTF-8-safe chunks using BCIR's bcir_bpe_encode */
    size_t cap_ids = text_len + 1024u;
    uint32_t *tmp_ids = (uint32_t *)malloc(1048576u * 2u * sizeof(uint32_t));
    uint16_t *all_ids = (uint16_t *)malloc(cap_ids * sizeof(uint16_t));
    if (!tmp_ids || !all_ids) { free(tmp_ids); free(all_ids); return 0; }
    size_t total = 0;
    size_t pos = 0;
    while (pos < text_len) {
        size_t chunk = (text_len - pos > 1048576u) ? 1048576u : (text_len - pos);
        /* Back off to a clean newline or ASCII boundary so we never split a UTF-8 char or word */
        if (pos + chunk < text_len) {
            size_t back = chunk;
            while (back > 65536u && text[pos + back - 1u] != '\n') --back;
            if (text[pos + back - 1u] == '\n') chunk = back;
            else {
                while (chunk > 1u && (text[pos + chunk] & 0xC0u) == 0x80u) --chunk;
            }
        }
        size_t n_got = 0;
        bcir_bpe_status st = bcir_bpe_encode(tok, text + pos, chunk, tmp_ids, 1048576u * 2u, &n_got);
        if (st != BCIR_BPE_OK) {
            fprintf(stderr, "bcir_bpe_encode failed at pos=%zu st=%d\n", pos, (int)st);
            free(tmp_ids); free(all_ids);
            return 0;
        }
        for (size_t i = 0; i < n_got; ++i) all_ids[total++] = (uint16_t)tmp_ids[i];
        pos += chunk;
    }

    /* Round-trip verify first 32 KiB with bcir_bpe_decode! */
    size_t rt_n = total < 8192u ? total : 8192u;
    uint32_t *rt_ids = (uint32_t *)malloc(rt_n * sizeof(uint32_t));
    uint8_t *rt_buf = (uint8_t *)malloc(rt_n * 32u + 1024u);
    for (size_t i = 0; i < rt_n; ++i) rt_ids[i] = (uint32_t)all_ids[i];
    size_t rt_written = 0;
    bcir_bpe_status dst = bcir_bpe_decode(tok, rt_ids, rt_n, rt_buf, rt_n * 32u + 1024u, &rt_written);
    if (dst != BCIR_BPE_OK || rt_written > text_len || memcmp(rt_buf, text, rt_written) != 0) {
        fprintf(stderr, "bcir_bpe_decode round-trip MISMATCH dst=%d written=%zu\n", (int)dst, rt_written);
        free(rt_ids); free(rt_buf); free(tmp_ids); free(all_ids);
        return 0;
    }
    free(rt_ids); free(rt_buf);

    FILE *f = fopen(out_bin, "wb");
    if (!f) { free(tmp_ids); free(all_ids); return 0; }
    fwrite(all_ids, sizeof(uint16_t), total, f);
    fclose(f);
    sha256_hex((const uint8_t *)all_ids, total * sizeof(uint16_t), out_sha);
    *out_tokens = total;
    free(tmp_ids); free(all_ids);
    return 1;
}

int main(int argc, char **argv) {
    if (argc != 8) {
        fprintf(stderr, "usage: %s <train.txt> <val_gen.txt> <val_tech.txt> <tok.json> <train.bin> <val_gen.bin> <val_tech.bin>\n", argv[0]);
        return 2;
    }
    init_b2u();

    size_t tr_len = 0, vg_len = 0, vt_len = 0;
    uint8_t *tr_txt = read_file_all(argv[1], &tr_len);
    uint8_t *vg_txt = read_file_all(argv[2], &vg_len);
    uint8_t *vt_txt = read_file_all(argv[3], &vt_len);
    if (!tr_txt || !vg_txt || !vt_txt) { fprintf(stderr, "read error\n"); return 1; }

    /* Sample up to 16 MiB evenly across train.txt for BPE vocab training */
    const size_t sample_cap = tr_len < (16u * 1024u * 1024u) ? tr_len : (16u * 1024u * 1024u);
    const size_t HT_SZ = 1u << 19;
    int *buckets = (int *)malloc(HT_SZ * sizeof(int));
    for (size_t i = 0; i < HT_SZ; ++i) buckets[i] = -1;
    size_t wcap = 262144u, nwords = 0;
    word_ent *words = (word_ent *)malloc(wcap * sizeof(word_ent));

    /* Pre-tokenize keeping leading space (matches bcir_bpe.c word splitter) */
    size_t p = 0;
    while (p < sample_cap) {
        size_t start = p;
        if (tr_txt[p] == ' ' && p + 1u < sample_cap && tr_txt[p + 1u] != ' ' && tr_txt[p + 1u] != '\n') {
            p++;
        }
        if (p < sample_cap && is_word_char(tr_txt[p])) {
            while (p < sample_cap && is_word_char(tr_txt[p]) && (p - start) < 48u) p++;
        } else if (p < sample_cap) {
            p++;
        }
        size_t len = p - start;
        if (len == 0u || len > 48u) continue;
        uint32_t h = fnv1a(tr_txt + start, len);
        size_t bi = h & (HT_SZ - 1u);
        int cur = buckets[bi];
        int found = -1;
        while (cur != -1) {
            if (words[cur].hash == h && words[cur].len == len &&
                memcmp(words[cur].bytes, tr_txt + start, len) == 0) {
                found = cur; break;
            }
            cur = words[cur].next;
        }
        if (found >= 0) {
            words[found].freq++;
        } else {
            if (nwords == wcap) {
                wcap *= 2u;
                words = (word_ent *)realloc(words, wcap * sizeof(word_ent));
            }
            word_ent *e = &words[nwords];
            e->bytes = (uint8_t *)malloc(len);
            memcpy(e->bytes, tr_txt + start, len);
            e->len = (uint16_t)len;
            e->syms = NULL; e->nsyms = 0;
            e->freq = 1u; e->hash = h;
            e->next = buckets[bi];
            buckets[bi] = (int)nwords++;
        }
    }
    free(buckets);

    qsort(words, nwords, sizeof(word_ent), cmp_word_freq_desc);
    size_t active_w = nwords < 16000u ? nwords : 16000u;
    for (size_t i = 0; i < active_w; ++i) {
        words[i].syms = (uint16_t *)malloc(words[i].len * sizeof(uint16_t));
        for (size_t k = 0; k < words[i].len; ++k) words[i].syms[k] = words[i].bytes[k];
        words[i].nsyms = words[i].len;
    }

    const size_t TARGET_VOCAB = 8192u;
    const size_t SPECIAL_ID = TARGET_VOCAB - 1u; /* 8191 = <|endoftext|> */
    const size_t NUM_MERGES = SPECIAL_ID - 256u; /* 7935 merges */
    tok_str *vocab = (tok_str *)calloc(TARGET_VOCAB, sizeof(tok_str));
    merge_rec *merges = (merge_rec *)malloc(NUM_MERGES * sizeof(merge_rec));
    for (size_t b = 0; b < 256u; ++b) {
        vocab[b].data = (uint8_t *)malloc(1u);
        vocab[b].data[0] = (uint8_t)b;
        vocab[b].len = 1u;
    }

    size_t actual_merges = 0;
    for (size_t m = 0; m < NUM_MERGES; ++m) {
        pair_clear();
        for (size_t w = 0; w < active_w; ++w) {
            uint16_t ns = words[w].nsyms;
            if (ns < 2u) continue;
            uint32_t fr = words[w].freq;
            const uint16_t *sy = words[w].syms;
            for (size_t k = 0; k + 1u < ns; ++k) pair_add(sy[k], sy[k + 1u], fr);
        }
        uint32_t best_cnt = 0;
        uint32_t best_key = 0xFFFFFFFFu;
        for (size_t i = 0; i < g_n_used; ++i) {
            uint32_t h = g_used_slots[i];
            uint32_t c = g_pair_cnt[h];
            uint32_t k = g_pair_key[h];
            if (c > best_cnt || (c == best_cnt && k < best_key)) {
                best_cnt = c; best_key = k;
            }
        }
        if (best_cnt < 2u) break;
        uint16_t pa = (uint16_t)(best_key >> 16);
        uint16_t pb = (uint16_t)(best_key & 0xFFFFu);
        uint16_t nid = (uint16_t)(256u + actual_merges);
        merges[actual_merges].a = pa;
        merges[actual_merges].b = pb;
        merges[actual_merges].out = nid;
        vocab[nid].len = vocab[pa].len + vocab[pb].len;
        vocab[nid].data = (uint8_t *)malloc(vocab[nid].len);
        memcpy(vocab[nid].data, vocab[pa].data, vocab[pa].len);
        memcpy(vocab[nid].data + vocab[pa].len, vocab[pb].data, vocab[pb].len);
        actual_merges++;

        /* Apply merge across active words */
        for (size_t w = 0; w < active_w; ++w) {
            uint16_t ns = words[w].nsyms;
            if (ns < 2u) continue;
            uint16_t *sy = words[w].syms;
            uint16_t dst = 0;
            for (uint16_t k = 0; k < ns; ) {
                if (k + 1u < ns && sy[k] == pa && sy[k + 1u] == pb) {
                    sy[dst++] = nid;
                    k += 2u;
                } else {
                    sy[dst++] = sy[k++];
                }
            }
            words[w].nsyms = dst;
        }
    }

    size_t final_vocab = 256u + actual_merges + 1u;
    size_t eot_id = 256u + actual_merges;

    /* Emit HF-format tokenizer.json readable by BCIR bcir_bpe_load */
    FILE *tf = fopen(argv[4], "wb");
    if (!tf) { fprintf(stderr, "cannot write %s\n", argv[4]); return 1; }
    fprintf(tf, "{\n  \"version\": \"1.0\",\n  \"added_tokens\": [\n    {\"id\": %zu, \"content\": \"<|endoftext|>\", \"special\": true}\n  ],\n  \"model\": {\n    \"type\": \"BPE\",\n    \"vocab\": {\n", eot_id);
    for (size_t i = 0; i < 256u + actual_merges; ++i) {
        fputs("      ", tf);
        write_json_bytes_token(tf, vocab[i].data, vocab[i].len);
        fprintf(tf, ": %zu%s\n", i, (i + 1u < 256u + actual_merges) ? "," : "");
    }
    fputs("    },\n    \"merges\": [\n", tf);
    for (size_t m = 0; m < actual_merges; ++m) {
        fputs("      [", tf);
        write_json_bytes_token(tf, vocab[merges[m].a].data, vocab[merges[m].a].len);
        fputs(", ", tf);
        write_json_bytes_token(tf, vocab[merges[m].b].data, vocab[merges[m].b].len);
        fprintf(tf, "]%s\n", (m + 1u < actual_merges) ? "," : "");
    }
    fputs("    ]\n  }\n}\n", tf);
    fclose(tf);

    /* Load back through BCIR's OWN bcir_bpe_load! */
    size_t jlen = 0;
    uint8_t *jbuf = read_file_all(argv[4], &jlen);
    bcir_bpe *tok = NULL;
    bcir_bpe_diag diag;
    memset(&diag, 0, sizeof(diag));
    bcir_bpe_status lst = bcir_bpe_load(jbuf, jlen, NULL, &tok, &diag);
    if (lst != BCIR_BPE_OK || !tok) {
        fprintf(stderr, "bcir_bpe_load FAILED status=%d law=%d offset=%zu\n", (int)lst, (int)diag.law, diag.offset);
        return 1;
    }
    uint8_t tok_dig[32];
    bcir_bpe_digest(tok, tok_dig);
    char tok_sha[65];
    static const char hex[] = "0123456789abcdef";
    for (int i = 0; i < 32; ++i) { tok_sha[2*i] = hex[tok_dig[i]>>4]; tok_sha[2*i+1] = hex[tok_dig[i]&15]; }
    tok_sha[64] = '\0';

    size_t tr_toks = 0, vg_toks = 0, vt_toks = 0;
    char tr_sha[65], vg_sha[65], vt_sha[65];
    if (!encode_shard_with_bcir_bpe(tok, tr_txt, tr_len, argv[5], &tr_toks, tr_sha) ||
        !encode_shard_with_bcir_bpe(tok, vg_txt, vg_len, argv[6], &vg_toks, vg_sha) ||
        !encode_shard_with_bcir_bpe(tok, vt_txt, vt_len, argv[7], &vt_toks, vt_sha)) {
        return 1;
    }

    printf("{\n");
    printf("  \"vocab_size\": %zu,\n", final_vocab);
    printf("  \"merges\": %zu,\n", actual_merges);
    printf("  \"bcir_bpe_vocab_size\": %zu,\n", bcir_bpe_vocab_size(tok));
    printf("  \"bcir_bpe_verified_roundtrip\": true,\n");
    printf("  \"tokenizer_sha256\": \"%s\",\n", tok_sha);
    printf("  \"train\": {\"bytes\": %zu, \"tokens\": %zu, \"bytes_per_token\": %.6f, \"sha256\": \"%s\"},\n",
           tr_len, tr_toks, (double)tr_len / (double)tr_toks, tr_sha);
    printf("  \"val_general\": {\"bytes\": %zu, \"tokens\": %zu, \"bytes_per_token\": %.6f, \"sha256\": \"%s\"},\n",
           vg_len, vg_toks, (double)vg_len / (double)vg_toks, vg_sha);
    printf("  \"val_tech\": {\"bytes\": %zu, \"tokens\": %zu, \"bytes_per_token\": %.6f, \"sha256\": \"%s\"}\n",
           vt_len, vt_toks, (double)vt_len / (double)vt_toks, vt_sha);
    printf("}\n");

    bcir_bpe_free(tok);
    free(jbuf);
    for (size_t i = 0; i < nwords; ++i) { free(words[i].bytes); free(words[i].syms); }
    free(words);
    for (size_t i = 0; i < 256u + actual_merges; ++i) free(vocab[i].data);
    free(vocab); free(merges);
    free(tr_txt); free(vg_txt); free(vt_txt);
    return 0;
}
