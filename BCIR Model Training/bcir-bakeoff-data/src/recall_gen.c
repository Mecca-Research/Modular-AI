/* recall_gen.c - deterministic synthetic recall tasks for the BCIR architecture bake-off.
 *
 * One portable C11 file, no dependencies. The same seed gives the same bytes on every host
 * (x86 AVX2, AVX-512/AMX, AMD EPYC, ARM): all randomness is integer xoshiro256** seeded by
 * splitmix64, bounded draws use rejection (no modulo bias, no floating point), and every
 * multi-byte value is written little-endian byte by byte.
 *
 * Tasks (BCIR ARCH-GATE G2/G3 plus Zoology MQAR, 2312.04927):
 *   mqar        P key/value pairs, then the P keys again at random places among filler;
 *               the model must emit each key's value at the key's second occurrence.
 *   kv          P pairs, filler, then "QRY key" for every key at the end (kv_single is P=1,
 *               kv_curriculum is P in {1,2,4,8}).
 *   value_swap  4 pairs, filler, two keys re-bound to new values, filler, 4 queries.
 *               kind 2 = re-bound key (answer is the NEW value), kind 3 = untouched key.
 *   query_change  examples come in pairs with the same context and different query key;
 *               group[] holds the pair id. Both-correct = both members right.
 *   ordered     L symbols from a 16-symbol alphabet, RECALL, then the L symbols again
 *               (teacher forced); every copied symbol is scored. L = (T-2)/2 at eval.
 *   passkey     filler noise with "KEYIS d1..d5" at a stratified depth, then
 *               "ASK KEYIS" and the 5 digits are scored.
 *
 * Vocabulary (V = 512, fits uint16):
 *   0 PAD  1 BOS  2 EOS  3 QRY  4 SEP  5 RECALL  6 KEYIS  7 ASK
 *   8..53 filler (46)   54..63 digits 0-9   64..287 keys (224)   288..511 values (224)
 *   ordered-recall alphabet = values 288..303 (16 symbols)
 *
 * File format (.rcl, all little-endian):
 *   64-byte header: "BCIRRCL1", u32 version=1, u32 vocab, u32 n, u32 seq_len, u32 task,
 *   u32 param_a, u32 param_b, u32 flags, u64 seed, 16 bytes zero.
 *   then u16 input[n*T], u16 target[n*T] (0xFFFF = not scored), u8 kind[n*T], u32 group[n].
 *   kind: 0 not scored, 1 recall answer, 2 re-bound (swap), 3 untouched (swap),
 *         4 query_change answer, 5 ordered copy, 6 passkey digit.
 *   Input positions after the example ends are PAD (0) with target 0xFFFF.
 *
 * Usage:
 *   recall_gen one  TASK T N SEED PARAM OUT.rcl      (PARAM: pairs for mqar/kv, unused otherwise)
 *   recall_gen train T TOKENS SEED OUT.rcl           (R0 training mixture)
 *   recall_gen suite OUTDIR EVAL_SEED N              (the standard eval suite, see main)
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>

enum { PAD = 0, BOS = 1, EOS = 2, QRY = 3, SEP = 4, RECALL = 5, KEYIS = 6, ASK = 7 };
enum { FILL0 = 8, NFILL = 46, DIG0 = 54, KEY0 = 64, NKEY = 224, VAL0 = 288, NVAL = 224, ALPH0 = 288, NALPH = 16 };
enum { VOCAB = 512 };
#define IGN 0xFFFFu

enum { T_MQAR = 1, T_KV = 2, T_SWAP = 3, T_QCHG = 4, T_ORD = 5, T_PASS = 6, T_MIX = 100 };

/* ---------------- deterministic PRNG ---------------- */
typedef struct { uint64_t s[4]; } rng_t;
static uint64_t splitmix64(uint64_t *x) {
  uint64_t z = (*x += 0x9E3779B97F4A7C15ull);
  z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ull;
  z = (z ^ (z >> 27)) * 0x94D049BB133111EBull;
  return z ^ (z >> 31);
}
static uint64_t rotl(uint64_t x, int k) { return (x << k) | (x >> (64 - k)); }
static uint64_t rng_next(rng_t *r) {
  uint64_t *s = r->s, res = rotl(s[1] * 5, 7) * 9, t = s[1] << 17;
  s[2] ^= s[0]; s[3] ^= s[1]; s[1] ^= s[2]; s[0] ^= s[3]; s[2] ^= t; s[3] = rotl(s[3], 45);
  return res;
}
/* stream = (purpose, task, seed, param) -> independent generator */
static void rng_init(rng_t *r, uint64_t seed, uint64_t stream) {
  uint64_t x = seed ^ (stream * 0xD1B54A32D192ED03ull);
  for (int i = 0; i < 4; i++) r->s[i] = splitmix64(&x);
}
/* uniform in [0, n) by rejection; n >= 1 */
static uint32_t rng_below(rng_t *r, uint32_t n) {
  uint64_t lim = UINT64_MAX - (UINT64_MAX % n);
  for (;;) { uint64_t v = rng_next(r); if (v < lim) return (uint32_t)(v % n); }
}
static void shuffle(rng_t *r, uint32_t *a, uint32_t n) {
  for (uint32_t i = n; i > 1; i--) { uint32_t j = rng_below(r, i); uint32_t t = a[i - 1]; a[i - 1] = a[j]; a[j] = t; }
}
/* k distinct values from [0, n) in draw order */
static void distinct(rng_t *r, uint32_t n, uint32_t k, uint32_t *out) {
  for (uint32_t i = 0; i < k; i++) {
    for (;;) { uint32_t c = rng_below(r, n), dup = 0; for (uint32_t j = 0; j < i; j++) dup |= (out[j] == c); if (!dup) { out[i] = c; break; } }
  }
}
/* split F filler tokens into g gaps uniformly (stars and bars) */
static void gaps(rng_t *r, uint32_t F, uint32_t g, uint32_t *out) {
  /* g-1 distinct sorted cut points among m = F+g-1 slots; the slots between cuts are filler */
  uint32_t m = F + g - 1, cuts[512], k = g - 1;
  if (g == 1) { out[0] = F; return; }
  distinct(r, m, k, cuts);
  for (uint32_t i = 1; i < k; i++) { uint32_t v = cuts[i], j = i; while (j > 0 && cuts[j - 1] > v) { cuts[j] = cuts[j - 1]; j--; } cuts[j] = v; }
  out[0] = cuts[0];
  for (uint32_t i = 1; i < k; i++) out[i] = cuts[i] - cuts[i - 1] - 1;
  out[k] = m - 1 - cuts[k - 1];
}

/* ---------------- one example ---------------- */
typedef struct { uint16_t *in, *tg; uint8_t *kd; uint32_t T, pos; } ex_t;
static int put(ex_t *e, uint32_t tok) { if (e->pos >= e->T) return 0; e->in[e->pos++] = (uint16_t)tok; return 1; }
static void score_next(ex_t *e, uint32_t target, uint8_t kind) { e->tg[e->pos - 1] = (uint16_t)target; e->kd[e->pos - 1] = kind; }
static void filler(ex_t *e, rng_t *r, uint32_t n) { for (uint32_t i = 0; i < n; i++) put(e, FILL0 + rng_below(r, NFILL)); }

static int gen_mqar(ex_t *e, rng_t *r, uint32_t P) {
  uint32_t T = e->T; if (1 + 4 * P > T || P > NKEY || P > 128) return 0;
  uint32_t k[128], v[128], ord[128], g[129];
  distinct(r, NKEY, P, k);
  for (uint32_t i = 0; i < P; i++) v[i] = rng_below(r, NVAL);
  put(e, BOS);
  for (uint32_t i = 0; i < P; i++) { put(e, KEY0 + k[i]); put(e, VAL0 + v[i]); }
  for (uint32_t i = 0; i < P; i++) ord[i] = i;
  shuffle(r, ord, P);
  gaps(r, T - 1 - 4 * P, P + 1, g);
  for (uint32_t q = 0; q < P; q++) {
    filler(e, r, g[q]);
    put(e, KEY0 + k[ord[q]]); score_next(e, VAL0 + v[ord[q]], 1); put(e, VAL0 + v[ord[q]]);
  }
  filler(e, r, g[P]);
  return 1;
}
static int gen_kv(ex_t *e, rng_t *r, uint32_t P) {
  uint32_t T = e->T; if (1 + 5 * P > T || P > 128) return 0;
  uint32_t k[128], v[128], ord[128];
  distinct(r, NKEY, P, k);
  for (uint32_t i = 0; i < P; i++) v[i] = rng_below(r, NVAL);
  put(e, BOS);
  for (uint32_t i = 0; i < P; i++) { put(e, KEY0 + k[i]); put(e, VAL0 + v[i]); }
  filler(e, r, T - 1 - 5 * P);
  for (uint32_t i = 0; i < P; i++) ord[i] = i;
  shuffle(r, ord, P);
  for (uint32_t q = 0; q < P; q++) { put(e, QRY); put(e, KEY0 + k[ord[q]]); score_next(e, VAL0 + v[ord[q]], 1); put(e, VAL0 + v[ord[q]]); }
  return 1;
}
static int gen_swap(ex_t *e, rng_t *r) {
  uint32_t T = e->T, P = 4; if (1 + 2 * P + 4 + 3 * P + 2 > T) return 0;
  uint32_t k[4], v[4], nv[4], sw[2], ord[4], swapped[4] = {0, 0, 0, 0};
  distinct(r, NKEY, P, k);
  for (uint32_t i = 0; i < P; i++) v[i] = rng_below(r, NVAL);
  distinct(r, P, 2, sw);
  for (uint32_t i = 0; i < 2; i++) { uint32_t s = sw[i]; do nv[s] = rng_below(r, NVAL); while (nv[s] == v[s]); swapped[s] = 1; }
  put(e, BOS);
  for (uint32_t i = 0; i < P; i++) { put(e, KEY0 + k[i]); put(e, VAL0 + v[i]); }
  uint32_t F = T - 1 - 2 * P - 4 - 3 * P, F1 = F / 2;
  filler(e, r, F1);
  for (uint32_t i = 0; i < 2; i++) { put(e, KEY0 + k[sw[i]]); put(e, VAL0 + nv[sw[i]]); }
  filler(e, r, F - F1);
  for (uint32_t i = 0; i < P; i++) ord[i] = i;
  shuffle(r, ord, P);
  for (uint32_t q = 0; q < P; q++) {
    uint32_t i = ord[q], ans = swapped[i] ? nv[i] : v[i];
    put(e, QRY); put(e, KEY0 + k[i]); score_next(e, VAL0 + ans, swapped[i] ? 2 : 3); put(e, VAL0 + ans);
  }
  return 1;
}
/* query_change: writes TWO examples (a, b) sharing one context */
static int gen_qchg(ex_t *a, ex_t *b, rng_t *r) {
  uint32_t T = a->T, P = 4; if (1 + 2 * P + 3 > T) return 0;
  uint32_t k[4], v[4], q[2];
  distinct(r, NKEY, P, k);
  distinct(r, NVAL, P, v); /* distinct values so the answer must change with the query */
  distinct(r, P, 2, q);
  uint32_t F = T - 1 - 2 * P - 3;
  uint64_t fill_state[4]; memcpy(fill_state, r->s, sizeof fill_state);
  for (int m = 0; m < 2; m++) {
    ex_t *e = m ? b : a; memcpy(r->s, fill_state, sizeof fill_state); /* identical filler */
    put(e, BOS);
    for (uint32_t i = 0; i < P; i++) { put(e, KEY0 + k[i]); put(e, VAL0 + v[i]); }
    filler(e, r, F);
    put(e, QRY); put(e, KEY0 + k[q[m]]); score_next(e, VAL0 + v[q[m]], 4); put(e, VAL0 + v[q[m]]);
  }
  return 1;
}
static int gen_ord(ex_t *e, rng_t *r, uint32_t L) {
  if (2 * L + 2 > e->T || L < 1) return 0;
  uint32_t s[4096]; if (L > 4096) return 0;
  put(e, BOS);
  for (uint32_t i = 0; i < L; i++) { s[i] = ALPH0 + rng_below(r, NALPH); put(e, s[i]); }
  put(e, RECALL); score_next(e, s[0], 5);
  for (uint32_t i = 0; i < L; i++) { put(e, s[i]); if (i + 1 < L) score_next(e, s[i + 1], 5); }
  return 1;
}
/* depth in [0, bins): passkey placed in bin `depth` of the filler */
static int gen_pass(ex_t *e, rng_t *r, uint32_t depth, uint32_t bins) {
  uint32_t T = e->T; if (T < 32) return 0;
  uint32_t d[5]; for (int i = 0; i < 5; i++) d[i] = rng_below(r, 10);
  uint32_t F = T - 1 - 6 - 7, lo = (uint32_t)((uint64_t)F * depth / bins), hi = (uint32_t)((uint64_t)F * (depth + 1) / bins);
  uint32_t at = lo + rng_below(r, hi > lo ? hi - lo : 1);
  put(e, BOS); filler(e, r, at);
  put(e, KEYIS); for (int i = 0; i < 5; i++) put(e, DIG0 + d[i]);
  filler(e, r, F - at);
  put(e, ASK); put(e, KEYIS); score_next(e, DIG0 + d[0], 6);
  for (int i = 0; i < 5; i++) { put(e, DIG0 + d[i]); if (i < 4) score_next(e, DIG0 + d[i + 1], 6); }
  return 1;
}

/* ---------------- dataset buffer and writer ---------------- */
typedef struct { uint32_t n, T, task, pa, pb; uint64_t seed; uint16_t *in, *tg; uint8_t *kd; uint32_t *grp; } set_t;
static int set_alloc(set_t *s, uint32_t n, uint32_t T) {
  s->n = n; s->T = T; size_t N = (size_t)n * T;
  s->in = calloc(N, 2); s->tg = malloc(N * 2); s->kd = calloc(N, 1); s->grp = calloc(n, 4);
  if (!s->in || !s->tg || !s->kd || !s->grp) return 0;
  for (size_t i = 0; i < N; i++) s->tg[i] = IGN;
  return 1;
}
static void set_free(set_t *s) { free(s->in); free(s->tg); free(s->kd); free(s->grp); }
static ex_t ex_at(set_t *s, uint32_t i) { ex_t e = { s->in + (size_t)i * s->T, s->tg + (size_t)i * s->T, s->kd + (size_t)i * s->T, s->T, 0 }; return e; }
static void w32(FILE *f, uint32_t v) { uint8_t b[4] = { (uint8_t)v, (uint8_t)(v >> 8), (uint8_t)(v >> 16), (uint8_t)(v >> 24) }; fwrite(b, 1, 4, f); }
static void w64(FILE *f, uint64_t v) { w32(f, (uint32_t)v); w32(f, (uint32_t)(v >> 32)); }
static int set_write(const set_t *s, const char *path) {
  FILE *f = fopen(path, "wb"); if (!f) { fprintf(stderr, "recall_gen: cannot write %s: %s\n", path, strerror(errno)); return 0; }
  fwrite("BCIRRCL1", 1, 8, f);
  w32(f, 1); w32(f, VOCAB); w32(f, s->n); w32(f, s->T); w32(f, s->task); w32(f, s->pa); w32(f, s->pb); w32(f, 0); w64(f, s->seed);
  uint8_t z[16] = {0}; fwrite(z, 1, 16, f);
  size_t N = (size_t)s->n * s->T;
  for (size_t i = 0; i < N; i++) { uint8_t b[2] = { (uint8_t)s->in[i], (uint8_t)(s->in[i] >> 8) }; fwrite(b, 1, 2, f); }
  for (size_t i = 0; i < N; i++) { uint8_t b[2] = { (uint8_t)s->tg[i], (uint8_t)(s->tg[i] >> 8) }; fwrite(b, 1, 2, f); }
  fwrite(s->kd, 1, N, f);
  for (uint32_t i = 0; i < s->n; i++) w32(f, s->grp[i]);
  int ok = !ferror(f); if (fclose(f) != 0) ok = 0; return ok;
}

/* stream ids keep every (purpose, task, T, param) generator independent */
static uint64_t stream_id(uint64_t purpose, uint64_t task, uint64_t T, uint64_t p) { return (purpose << 48) ^ (task << 40) ^ (T << 16) ^ p; }
enum { PURPOSE_EVAL = 1, PURPOSE_TRAIN = 2 };

static int build_one(set_t *s, uint32_t task, uint32_t T, uint32_t n, uint64_t seed, uint32_t param, uint64_t purpose) {
  if (!set_alloc(s, n, T)) return 0;
  s->task = task; s->pa = param; s->pb = 0; s->seed = seed;
  rng_t r; rng_init(&r, seed, stream_id(purpose, task, T, param));
  for (uint32_t i = 0; i < n; i++) {
    ex_t e = ex_at(s, i); int ok = 1;
    switch (task) {
      case T_MQAR: ok = gen_mqar(&e, &r, param); break;
      case T_KV: ok = gen_kv(&e, &r, param); break;
      case T_SWAP: ok = gen_swap(&e, &r); break;
      case T_QCHG: { if (i + 1 >= n) { ok = 0; break; } ex_t b = ex_at(s, i + 1); ok = gen_qchg(&e, &b, &r); s->grp[i] = s->grp[i + 1] = i / 2; i++; break; }
      case T_ORD: ok = gen_ord(&e, &r, param ? param : (T - 2) / 2); break;
      case T_PASS: s->pb = 10; ok = gen_pass(&e, &r, i % 10, 10); break;
      default: ok = 0;
    }
    if (!ok) { fprintf(stderr, "recall_gen: task %u does not fit T=%u param=%u\n", task, T, param); return 0; }
  }
  return 1;
}

/* R0 training mixture at length T: tasks drawn by weight, every example independent.
 * Weights (per mille): mqar 350 (P in {4,8,16,32}, capped to fit), kv 200 (P in {1,2,4,8}),
 * value_swap 100, query_change-style single query 50, ordered 200 (L from {31,63,127} capped,
 * the G3 "variable T in {64,128,256}" recipe), passkey 100 (depth uniform over 10 bins). */
static int build_train(set_t *s, uint32_t T, uint64_t tokens, uint64_t seed) {
  uint32_t n = (uint32_t)((tokens + T - 1) / T);
  if (!set_alloc(s, n, T)) return 0;
  s->task = T_MIX; s->pa = 0; s->pb = 0; s->seed = seed;
  rng_t r; rng_init(&r, seed, stream_id(PURPOSE_TRAIN, T_MIX, T, 0));
  static const uint32_t mq[4] = { 4, 8, 16, 32 }, kvp[4] = { 1, 2, 4, 8 }, ordl[3] = { 31, 63, 127 };
  for (uint32_t i = 0; i < n; i++) {
    ex_t e = ex_at(s, i); uint32_t w = rng_below(&r, 1000); int ok;
    if (w < 350) { uint32_t P = mq[rng_below(&r, 4)]; while (1 + 4 * P > T) P /= 2; ok = gen_mqar(&e, &r, P); s->grp[i] = T_MQAR; }
    else if (w < 550) { uint32_t P = kvp[rng_below(&r, 4)]; while (1 + 5 * P > T) P /= 2; ok = gen_kv(&e, &r, P); s->grp[i] = T_KV; }
    else if (w < 650) { ok = gen_swap(&e, &r); s->grp[i] = T_SWAP; }
    else if (w < 700) { ex_t tmp_b; set_t tmp; if (!set_alloc(&tmp, 1, T)) return 0; tmp_b = ex_at(&tmp, 0); ok = gen_qchg(&e, &tmp_b, &r); set_free(&tmp); s->grp[i] = T_QCHG; }
    else if (w < 900) { uint32_t L = ordl[rng_below(&r, 3)]; while (2 * L + 2 > T) L /= 2; ok = gen_ord(&e, &r, L); s->grp[i] = T_ORD; }
    else { ok = gen_pass(&e, &r, rng_below(&r, 10), 10); s->grp[i] = T_PASS; }
    if (!ok) return 0;
  }
  return 1;
}

static uint32_t task_code(const char *n) {
  static const char *names[6] = { "mqar", "kv", "value_swap", "query_change", "ordered", "passkey" };
  static const uint32_t codes[6] = { T_MQAR, T_KV, T_SWAP, T_QCHG, T_ORD, T_PASS };
  for (int i = 0; i < 6; i++) if (!strcmp(n, names[i])) return codes[i];
  return 0;
}

static int emit(uint32_t task, uint32_t T, uint32_t n, uint64_t seed, uint32_t param, const char *dir, const char *name) {
  char path[1024]; snprintf(path, sizeof path, "%s/%s.rcl", dir, name);
  set_t s; memset(&s, 0, sizeof s);
  int ok = build_one(&s, task, T, n, seed, param, PURPOSE_EVAL) && set_write(&s, path);
  if (ok) printf("%s\t%u\t%u\t%u\t%u\n", name, task, T, n, param);
  set_free(&s); return ok;
}

int main(int argc, char **argv) {
  if (argc == 8 && !strcmp(argv[1], "one")) {
    uint32_t task = task_code(argv[2]); if (!task) { fprintf(stderr, "unknown task %s\n", argv[2]); return 2; }
    set_t s; memset(&s, 0, sizeof s);
    int ok = build_one(&s, task, (uint32_t)atoi(argv[3]), (uint32_t)atoi(argv[4]), strtoull(argv[5], 0, 10), (uint32_t)atoi(argv[6]), PURPOSE_EVAL) && set_write(&s, argv[7]);
    set_free(&s); return ok ? 0 : 1;
  }
  if (argc == 6 && !strcmp(argv[1], "train")) {
    set_t s; memset(&s, 0, sizeof s);
    int ok = build_train(&s, (uint32_t)atoi(argv[2]), strtoull(argv[3], 0, 10), strtoull(argv[4], 0, 10)) && set_write(&s, argv[5]);
    set_free(&s); return ok ? 0 : 1;
  }
  if (argc == 5 && !strcmp(argv[1], "suite")) {
    const char *d = argv[2]; uint64_t seed = strtoull(argv[3], 0, 10); uint32_t n = (uint32_t)atoi(argv[4]); int ok = 1; char nm[128];
    static const uint32_t Ts[2] = { 256, 512 }, mq[3] = { 8, 16, 32 }, kvp[4] = { 1, 2, 4, 8 }, kvT[4] = { 128, 256, 512, 1024 };
    for (int a = 0; a < 2; a++) for (int b = 0; b < 3; b++) { snprintf(nm, sizeof nm, "mqar%u_T%u", mq[b], Ts[a]); ok &= emit(T_MQAR, Ts[a], n, seed, mq[b], d, nm); }
    for (int a = 0; a < 4; a++) for (int b = 0; b < 4; b++) { snprintf(nm, sizeof nm, "kv%u_T%u", kvp[b], kvT[a]); ok &= emit(T_KV, kvT[a], n, seed, kvp[b], d, nm); }
    for (int a = 0; a < 4; a++) { snprintf(nm, sizeof nm, "value_swap_T%u", kvT[a]); ok &= emit(T_SWAP, kvT[a], n, seed, 0, d, nm); }
    for (int a = 0; a < 4; a++) { snprintf(nm, sizeof nm, "query_change_T%u", kvT[a]); ok &= emit(T_QCHG, kvT[a], n & ~1u, seed, 0, d, nm); }
    static const uint32_t oT[5] = { 256, 512, 1024, 2048, 4096 };
    for (int a = 0; a < 5; a++) { uint32_t nn = oT[a] >= 2048 ? n / 4 : n; snprintf(nm, sizeof nm, "ordered_T%u", oT[a]); ok &= emit(T_ORD, oT[a], nn, seed, 0, d, nm); }
    for (int a = 0; a < 5; a++) { uint32_t nn = oT[a] >= 2048 ? n / 4 : n; snprintf(nm, sizeof nm, "passkey_T%u", oT[a]); ok &= emit(T_PASS, oT[a], nn, seed, 0, d, nm); }
    return ok ? 0 : 1;
  }
  fprintf(stderr, "usage: recall_gen one TASK T N SEED PARAM OUT | train T TOKENS SEED OUT | suite OUTDIR EVAL_SEED N\n");
  return 2;
}
