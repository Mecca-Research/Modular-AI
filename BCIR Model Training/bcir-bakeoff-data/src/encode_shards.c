/* encode_shards.c - encode NUL-separated documents with BCIR's own BPE encoder (bcir_bpe.c).
 *
 *   encode_shards TOKENIZER.json DOCS.txt OUT_PREFIX [THREADS]
 *
 * Writes OUT_PREFIX.bin: uint16 little-endian token ids, every document followed by the
 * end-of-text id (the tokenizer's single added token); and OUT_PREFIX.idx: uint64 LE token
 * offsets of each document start, plus one final entry (the total). Every document is decoded
 * again and compared byte for byte; any mismatch is a hard failure. Prints a JSON line of counts.
 *
 * Output is identical for any THREADS value (documents are encoded in parallel, written in order).
 * Build: see build_all.sh (links runtime/c/bcir_bpe.c, bcir_jer.c, bcir_sha256.c from BCIR). */
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "bcir_bpe.h"

typedef struct { const uint8_t *p; size_t n; uint32_t *ids; size_t nid; int err; } doc_t;

static bcir_bpe *T;
static doc_t *D;
static size_t ND;
static uint32_t EOT;
static size_t next_doc;
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;

static void *work(void *arg) {
  (void)arg;
  uint8_t *back = NULL; size_t backcap = 0;
  for (;;) {
    pthread_mutex_lock(&mu);
    size_t i = next_doc++;
    pthread_mutex_unlock(&mu);
    if (i >= ND) break;
    doc_t *d = &D[i];
    size_t cap = d->n + 16, cnt = 0;
    d->ids = malloc(cap * sizeof *d->ids);
    if (!d->ids) { d->err = 3; continue; }
    bcir_bpe_status st = bcir_bpe_encode(T, d->p, d->n, d->ids, cap, &cnt);
    if (st != BCIR_BPE_OK) { d->err = 10 + (int)st; continue; }
    d->nid = cnt;
    for (size_t k = 0; k < cnt; k++) if (d->ids[k] == EOT || d->ids[k] > 0xFFFFu) { d->err = 4; break; }
    if (d->err) continue;
    if (backcap < d->n + 64) { free(back); backcap = d->n + 64; back = malloc(backcap); if (!back) { d->err = 3; continue; } }
    size_t w = 0;
    st = bcir_bpe_decode(T, d->ids, cnt, back, backcap, &w);
    if (st != BCIR_BPE_OK || w != d->n || memcmp(back, d->p, d->n) != 0) d->err = 5;
  }
  free(back);
  return NULL;
}

static uint8_t *slurp(const char *path, size_t *n) {
  FILE *f = fopen(path, "rb");
  if (!f) { perror(path); exit(1); }
  fseek(f, 0, SEEK_END); long sz = ftell(f); fseek(f, 0, SEEK_SET);
  uint8_t *b = malloc((size_t)sz + 1);
  if (!b || fread(b, 1, (size_t)sz, f) != (size_t)sz) { fprintf(stderr, "read %s failed\n", path); exit(1); }
  fclose(f); b[sz] = 0; *n = (size_t)sz; return b;
}

static void put_u16(FILE *f, uint32_t v) { uint8_t b[2] = {(uint8_t)v, (uint8_t)(v >> 8)}; fwrite(b, 1, 2, f); }
static void put_u64(FILE *f, uint64_t v) { uint8_t b[8]; for (int i = 0; i < 8; i++) b[i] = (uint8_t)(v >> (8 * i)); fwrite(b, 1, 8, f); }

int main(int argc, char **argv) {
  if (argc < 4 || argc > 5) { fprintf(stderr, "usage: %s TOKENIZER.json DOCS.txt OUT_PREFIX [THREADS]\n", argv[0]); return 2; }
  int nth = argc == 5 ? atoi(argv[4]) : 4; if (nth < 1) nth = 1; if (nth > 64) nth = 64;
  size_t jn, tn;
  uint8_t *json = slurp(argv[1], &jn);
  bcir_bpe_diag diag;
  if (bcir_bpe_load(json, jn, NULL, &T, &diag) != BCIR_BPE_OK) { fprintf(stderr, "tokenizer refused: status %d law %d at %zu\n", (int)diag.status, (int)diag.law, diag.offset); return 1; }
  if (bcir_bpe_special_count(T) != 1) { fprintf(stderr, "expected exactly one added token (end of text)\n"); return 1; }
  { /* the end-of-text id is whatever single id the added token encodes to */
    uint32_t ids[4]; size_t c = 0;
    if (bcir_bpe_encode(T, (const uint8_t *)"<|endoftext|>", 13, ids, 4, &c) != BCIR_BPE_OK || c != 1) { fprintf(stderr, "end-of-text id check failed\n"); return 1; }
    EOT = ids[0];
  }
  uint8_t *txt = slurp(argv[2], &tn);
  size_t cap = 1024; D = calloc(cap, sizeof *D);
  size_t ds = 0;
  for (size_t i = 0; i <= tn; i++) if (i == tn || txt[i] == 0) {
    if (i > ds) { if (ND == cap) { cap *= 2; D = realloc(D, cap * sizeof *D); } memset(&D[ND], 0, sizeof *D); D[ND].p = txt + ds; D[ND].n = i - ds; ND++; }
    ds = i + 1;
  }
  pthread_t th[64];
  for (int i = 0; i < nth; i++) pthread_create(&th[i], NULL, work, NULL);
  for (int i = 0; i < nth; i++) pthread_join(th[i], NULL);
  char path[4096];
  snprintf(path, sizeof path, "%s.bin", argv[3]); FILE *fb = fopen(path, "wb");
  snprintf(path, sizeof path, "%s.idx", argv[3]); FILE *fi = fopen(path, "wb");
  if (!fb || !fi) { perror("open output"); return 1; }
  uint64_t tot = 0, bytes = 0, maxdoc = 0;
  for (size_t i = 0; i < ND; i++) {
    if (D[i].err) { fprintf(stderr, "document %zu failed (code %d)\n", i, D[i].err); return 1; }
    put_u64(fi, tot);
    for (size_t k = 0; k < D[i].nid; k++) put_u16(fb, D[i].ids[k]);
    put_u16(fb, EOT);
    tot += D[i].nid + 1; bytes += D[i].n;
    if (D[i].nid > maxdoc) maxdoc = D[i].nid;
    free(D[i].ids);
  }
  put_u64(fi, tot);
  if (fclose(fb) || fclose(fi)) { perror("close output"); return 1; }
  printf("{\"docs\": %zu, \"tokens\": %llu, \"text_bytes\": %llu, \"bytes_per_token\": %.4f, \"longest_doc_tokens\": %llu, \"eot_id\": %u, \"roundtrip\": \"ok\"}\n",
         ND, (unsigned long long)tot, (unsigned long long)bytes, tot > ND ? (double)bytes / (double)(tot - ND) : 0.0, (unsigned long long)maxdoc, EOT);
  bcir_bpe_free(T);
  return 0;
}
