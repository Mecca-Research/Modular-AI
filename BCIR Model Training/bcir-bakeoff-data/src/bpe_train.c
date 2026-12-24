/* bpe_train.c - deterministic byte-level BPE trainer for BCIR's bcir_bpe.c (tokenizer.json).
 *
 * The words it counts are exactly the words bcir_bpe_encode merges inside: the reference
 * pre-tokenizer splits only on spaces, a word keeps its leading space, and a run of spaces
 * before a word gives all but its last space a word of their own. Training on the same words
 * the encoder sees keeps every learned merge reachable.
 *
 * Ids: 0..255 are the raw bytes (id == byte value), merges take 256..V-2 in rank order, and
 * V-1 is the special <|endoftext|> (the layout of the Dec 15 Haswell bake-off tokenizer).
 *
 * Determinism: the best pair is the one with the highest count; ties go to the smaller
 * (left id, right id). Counts are exact 64-bit integers, so every host learns the same merges.
 *
 * Algorithm: unique words with counts; pair counts in a hash table; for every pair, the list
 * of words that contain it; a max-heap with lazy invalidation. Each merge only revisits the
 * words that contain the merged pair.
 *
 * usage: bpe_train SAMPLE.txt VOCAB OUT.json [MIN_COUNT]
 *   SAMPLE.txt: UTF-8 text, documents separated by NUL bytes (a NUL is never inside a word).
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define MAXW 1024u /* longer "words" are skipped for training (the encoder still handles them) */

static void *xmalloc(size_t n) { void *p = malloc(n ? n : 1); if (!p) { fprintf(stderr, "bpe_train: out of memory\n"); exit(1); } return p; }
static void *xrealloc(void *p, size_t n) { p = realloc(p, n ? n : 1); if (!p) { fprintf(stderr, "bpe_train: out of memory\n"); exit(1); } return p; }

/* ---------- unique words ---------- */
typedef struct { uint32_t off, len; uint64_t cnt; } word_t; /* bytes live in wbytes[off..off+len) */
static word_t *W; static size_t nW, capW;
static uint8_t *wbytes; static size_t nwb, capwb;
static uint32_t *wtab; static size_t wtab_mask; /* index+1, 0 empty */

static uint64_t hash_bytes(const uint8_t *p, size_t n) {
  uint64_t h = 1469598103934665603ull;
  for (size_t i = 0; i < n; i++) { h ^= p[i]; h *= 1099511628211ull; }
  return h ^ (h >> 29);
}
static void wtab_grow(void) {
  size_t ns = (wtab_mask + 1) * 2; uint32_t *nt = calloc(ns, 4); if (!nt) exit(1);
  for (size_t i = 0; i < nW; i++) {
    size_t h = hash_bytes(wbytes + W[i].off, W[i].len) & (ns - 1);
    while (nt[h]) h = (h + 1) & (ns - 1);
    nt[h] = (uint32_t)(i + 1);
  }
  free(wtab); wtab = nt; wtab_mask = ns - 1;
}
static void add_word(const uint8_t *p, size_t n) {
  if (!n || n > MAXW) return;
  size_t h = hash_bytes(p, n) & wtab_mask;
  while (wtab[h]) {
    word_t *w = &W[wtab[h] - 1];
    if (w->len == n && !memcmp(wbytes + w->off, p, n)) { w->cnt++; return; }
    h = (h + 1) & wtab_mask;
  }
  if (nW == capW) { capW = capW ? capW * 2 : 1 << 20; W = xrealloc(W, capW * sizeof *W); }
  if (nwb + n > capwb) { while (nwb + n > capwb) capwb = capwb ? capwb * 2 : 1 << 24; wbytes = xrealloc(wbytes, capwb); }
  memcpy(wbytes + nwb, p, n);
  W[nW].off = (uint32_t)nwb; W[nW].len = (uint32_t)n; W[nW].cnt = 1;
  nwb += n; nW++;
  wtab[h] = (uint32_t)nW;
  if (nW * 2 > wtab_mask) wtab_grow();
}
/* bcir_bpe.c encode_span, verbatim in behaviour */
static void pretokenize(const uint8_t *s, size_t n) {
  size_t start = 0;
  for (size_t i = 0; i < n; i++) {
    if (s[i] == ' ') {
      if (i > start && s[i - 1] != ' ') { add_word(s + start, i - start); start = i; }
    } else if (i - start > 1 && s[i - 1] == ' ') { add_word(s + start, i - 1 - start); start = i - 1; }
  }
  if (n > start) add_word(s + start, n - start);
}

/* ---------- pairs ---------- */
typedef struct { uint32_t key; int64_t cnt; uint32_t *occ; uint32_t nocc, capocc, mark; } pair_t;
static pair_t *Pp; static size_t nP, capP;
static uint32_t *ptab; static size_t ptab_mask;
static uint32_t pkey(uint32_t a, uint32_t b) { return (a << 16) | b; }
static size_t phash(uint32_t k) { return (size_t)((k * 0x9E3779B97F4A7C15ull) >> 20); }
static void ptab_grow(void) {
  size_t ns = (ptab_mask + 1) * 2; uint32_t *nt = calloc(ns, 4); if (!nt) exit(1);
  for (size_t i = 0; i < nP; i++) { size_t h = phash(Pp[i].key) & (ns - 1); while (nt[h]) h = (h + 1) & (ns - 1); nt[h] = (uint32_t)(i + 1); }
  free(ptab); ptab = nt; ptab_mask = ns - 1;
}
static pair_t *pair_get(uint32_t k, int create) {
  size_t h = phash(k) & ptab_mask;
  while (ptab[h]) { if (Pp[ptab[h] - 1].key == k) return &Pp[ptab[h] - 1]; h = (h + 1) & ptab_mask; }
  if (!create) return NULL;
  if (nP == capP) { capP = capP ? capP * 2 : 1 << 16; Pp = xrealloc(Pp, capP * sizeof *Pp); }
  memset(&Pp[nP], 0, sizeof *Pp); Pp[nP].key = k; nP++;
  ptab[h] = (uint32_t)nP;
  if (nP * 2 > ptab_mask) ptab_grow();
  return pair_get(k, 0);
}
static void occ_add(pair_t *p, uint32_t w) {
  if (p->nocc && p->occ[p->nocc - 1] == w) return;
  if (p->nocc == p->capocc) { p->capocc = p->capocc ? p->capocc * 2 : 4; p->occ = xrealloc(p->occ, p->capocc * 4); }
  p->occ[p->nocc++] = w;
}

/* ---------- max-heap of (cnt, key), lazy ---------- */
typedef struct { int64_t cnt; uint32_t key; } he_t;
static he_t *H; static size_t nH, capH;
static int he_better(he_t a, he_t b) { return a.cnt != b.cnt ? a.cnt > b.cnt : a.key < b.key; }
static void hpush(int64_t c, uint32_t k) {
  if (nH == capH) { capH = capH ? capH * 2 : 1 << 16; H = xrealloc(H, capH * sizeof *H); }
  size_t i = nH++; H[i].cnt = c; H[i].key = k;
  while (i && he_better(H[i], H[(i - 1) / 2])) { he_t t = H[i]; H[i] = H[(i - 1) / 2]; H[(i - 1) / 2] = t; i = (i - 1) / 2; }
}
static he_t hpop(void) {
  he_t top = H[0]; H[0] = H[--nH]; size_t i = 0;
  for (;;) {
    size_t l = 2 * i + 1, r = l + 1, b = i;
    if (l < nH && he_better(H[l], H[b])) b = l;
    if (r < nH && he_better(H[r], H[b])) b = r;
    if (b == i) break;
    he_t t = H[i]; H[i] = H[b]; H[b] = t; i = b;
  }
  return top;
}

/* ---------- symbols per word ---------- */
static uint16_t *sym; static uint32_t *soff, *slen;

static uint8_t *tokb[65536]; static uint32_t tokl[65536];
static void put_cp(FILE *f, uint32_t cp) {
  if (cp == '"') { fputs("\\\"", f); return; }
  if (cp == '\\') { fputs("\\\\", f); return; }
  if (cp < 0x80) { fputc((int)cp, f); return; }
  if (cp < 0x800) { fputc((int)(0xC0 | (cp >> 6)), f); fputc((int)(0x80 | (cp & 0x3F)), f); return; }
  fputc((int)(0xE0 | (cp >> 12)), f); fputc((int)(0x80 | ((cp >> 6) & 0x3F)), f); fputc((int)(0x80 | (cp & 0x3F)), f);
}
static uint32_t b2u[256];
static void init_b2u(void) { /* GPT-2 bytes_to_unicode, the alphabet bcir_bpe.c reads */
  unsigned shifted = 0;
  for (unsigned b = 0; b < 256; b++) {
    int printable = (b >= 0x21 && b <= 0x7E) || (b >= 0xA1 && b <= 0xAC) || (b >= 0xAE && b <= 0xFF);
    b2u[b] = printable ? b : 256 + shifted++;
  }
}
static void put_tok(FILE *f, uint32_t id) { fputc('"', f); for (uint32_t i = 0; i < tokl[id]; i++) put_cp(f, b2u[tokb[id][i]]); fputc('"', f); }

int main(int argc, char **argv) {
  if (argc < 4) { fprintf(stderr, "usage: bpe_train SAMPLE.txt VOCAB OUT.json [MIN_COUNT]\n"); return 2; }
  uint32_t V = (uint32_t)atoi(argv[2]); int64_t minc = argc > 4 ? atoll(argv[4]) : 2;
  if (V < 258 || V > 65536) { fprintf(stderr, "bad vocab\n"); return 2; }
  FILE *f = fopen(argv[1], "rb"); if (!f) { perror(argv[1]); return 1; }
  fseek(f, 0, SEEK_END); long sz = ftell(f); fseek(f, 0, SEEK_SET);
  uint8_t *txt = xmalloc((size_t)sz); if (fread(txt, 1, (size_t)sz, f) != (size_t)sz) return 1; fclose(f);
  wtab_mask = (1u << 20) - 1; wtab = calloc(wtab_mask + 1, 4);
  size_t ds = 0, ndocs = 0;
  for (size_t i = 0; i <= (size_t)sz; i++) if (i == (size_t)sz || txt[i] == 0) { if (i > ds) { pretokenize(txt + ds, i - ds); ndocs++; } ds = i + 1; }
  free(txt);
  uint64_t total_words = 0; for (size_t i = 0; i < nW; i++) total_words += W[i].cnt;
  fprintf(stderr, "bpe_train: %zu docs, %llu words, %zu unique, %ld bytes\n", ndocs, (unsigned long long)total_words, nW, sz);

  /* symbols */
  sym = xmalloc(nwb * 2); soff = xmalloc(nW * 4); slen = xmalloc(nW * 4);
  for (size_t i = 0; i < nW; i++) { soff[i] = W[i].off; slen[i] = W[i].len; for (uint32_t k = 0; k < W[i].len; k++) sym[W[i].off + k] = wbytes[W[i].off + k]; }
  ptab_mask = (1u << 16) - 1; ptab = calloc(ptab_mask + 1, 4);
  for (size_t i = 0; i < nW; i++) {
    uint16_t *s = sym + soff[i];
    for (uint32_t k = 0; k + 1 < slen[i]; k++) { pair_t *p = pair_get(pkey(s[k], s[k + 1]), 1); p->cnt += (int64_t)W[i].cnt; occ_add(p, (uint32_t)i); }
  }
  for (size_t i = 0; i < nP; i++) hpush(Pp[i].cnt, Pp[i].key);
  for (uint32_t b = 0; b < 256; b++) { tokb[b] = xmalloc(1); tokb[b][0] = (uint8_t)b; tokl[b] = 1; }

  uint32_t nmerge_target = V - 1 - 256, nm = 0;
  uint32_t (*merges)[2] = xmalloc(sizeof(uint32_t[2]) * nmerge_target);
  uint16_t tmp[MAXW]; uint32_t oldp[MAXW], newp[MAXW];
  uint32_t *zl = NULL; size_t nz = 0, capz = 0; int64_t last_cnt = 0;
  while (nm < nmerge_target && nH) {
    he_t t = hpop();
    pair_t *bp = pair_get(t.key, 0);
    if (!bp || bp->cnt != t.cnt) { if (bp && bp->cnt > 0) hpush(bp->cnt, bp->key); continue; }
    if (t.cnt < minc) break;
    last_cnt = t.cnt;
    uint32_t a = t.key >> 16, b = t.key & 0xFFFF, z = 256 + nm;
    merges[nm][0] = a; merges[nm][1] = b;
    tokl[z] = tokl[a] + tokl[b]; tokb[z] = xmalloc(tokl[z]); memcpy(tokb[z], tokb[a], tokl[a]); memcpy(tokb[z] + tokl[a], tokb[b], tokl[b]);
    nm++;
    /* take the occurrence list (merges below can grow other lists, never this one's key again) */
    uint32_t nocc = bp->nocc, *occ = bp->occ; bp->occ = NULL; bp->nocc = bp->capocc = 0;
    for (uint32_t oi = 0; oi < nocc; oi++) {
      uint32_t w = occ[oi]; uint16_t *s = sym + soff[w]; uint32_t L = slen[w];
      int found = 0; for (uint32_t k = 0; k + 1 < L; k++) if (s[k] == a && s[k + 1] == b) { found = 1; break; }
      if (!found) continue;
      int64_t c = (int64_t)W[w].cnt;
      uint32_t no = 0, nn = 0, M = 0;
      for (uint32_t k = 0; k + 1 < L; k++) oldp[no++] = pkey(s[k], s[k + 1]);
      for (uint32_t k = 0; k < L;) { if (k + 1 < L && s[k] == a && s[k + 1] == b) { tmp[M++] = (uint16_t)z; k += 2; } else tmp[M++] = s[k++]; }
      memcpy(s, tmp, M * 2); slen[w] = M;
      for (uint32_t k = 0; k + 1 < M; k++) newp[nn++] = pkey(tmp[k], tmp[k + 1]);
      for (uint32_t k = 0; k < no; k++) pair_get(oldp[k], 0)->cnt -= c;
      for (uint32_t k = 0; k < nn; k++) { pair_t *p = pair_get(newp[k], 1); p->cnt += c; }
      for (uint32_t k = 0; k < nn; k++) {
        uint32_t hi = newp[k] >> 16, lo = newp[k] & 0xFFFF;
        if (hi == z || lo == z) {
          pair_t *p = pair_get(newp[k], 0); occ_add(p, w);
          if (!p->mark) { p->mark = 1; if (nz == capz) { capz = capz ? capz * 2 : 1024; zl = xrealloc(zl, capz * 4); } zl[nz++] = (uint32_t)(p - Pp); }
        }
      }
    }
    free(occ);
    /* only pairs that contain z gained count this round; push each with its final count */
    for (uint32_t k = 0; k < nz; k++) { pair_t *p = &Pp[zl[k]]; p->mark = 0; if (p->cnt > 0) hpush(p->cnt, p->key); }
    nz = 0;
    if (nm % 1000 == 0) fprintf(stderr, "bpe_train: %u merges, last count %lld\n", nm, (long long)t.cnt);
  }
  fprintf(stderr, "bpe_train: %u merges learned\n", nm);
  /* tokenizer.json: bcir_bpe.c reads model.vocab, model.merges, added_tokens */
  init_b2u();
  FILE *o = fopen(argv[3], "wb"); if (!o) { perror(argv[3]); return 1; }
  uint32_t eot = 256 + nm;
  fprintf(o, "{\n  \"version\": \"1.0\",\n  \"added_tokens\": [\n    {\"id\": %u, \"content\": \"<|endoftext|>\", \"special\": true}\n  ],\n", eot);
  fprintf(o, "  \"model\": {\n    \"type\": \"BPE\",\n    \"vocab\": {\n");
  for (uint32_t i = 0; i < eot; i++) { fputs("      ", o); put_tok(o, i); fprintf(o, ": %u%s\n", i, i + 1 < eot ? "," : ""); }
  fputs("    },\n    \"merges\": [\n", o);
  for (uint32_t m = 0; m < nm; m++) { fputs("      [", o); put_tok(o, merges[m][0]); fputs(", ", o); put_tok(o, merges[m][1]); fprintf(o, "]%s\n", m + 1 < nm ? "," : ""); }
  fputs("    ]\n  }\n}\n", o);
  if (fclose(o) != 0) return 1;
  printf("{\"docs\": %zu, \"sample_bytes\": %ld, \"words\": %llu, \"unique_words\": %zu, \"merges\": %u, \"vocab\": %u, \"eot_id\": %u, \"last_merge_count\": %lld}\n",
         ndocs, sz, (unsigned long long)total_words, nW, nm, eot + 1, eot, (long long)last_cnt);
  free(merges); return 0;
}
