/* bench.c -- BCIR's SwiGLU block under the bf16 contract: C (BCIR runtime) against hand-written
 * assembly (swiglu_amx.asm), same inputs, same host, outputs compared bit for bit.
 *
 * The block (bcir_decoder_train.c layer_forward / backward with BF16-PANELS):
 *   forward   gate = X Wg^T, up = X Wu^T, hidden = silu2(gate)*up (as bf16 A and B panels),
 *             y = hidden Wd^T
 *   backward  dh = dy Wd, dWd = dy^T hidden, (dg, du) = SwiGLU VJP (bf16 A and A^T panels),
 *             dX = dg Wg + du Wu, dWg = dg^T X, dWu = du^T X
 * X: n x d (the RMSNorm output), Wg, Wu: f x d, Wd: d x f, dy: n x d.
 *
 * Arms
 *   C-trainer   BCIR's entries exactly as the trainer calls them (operands packed per call)
 *   C-prepacked BCIR's entries with every operand handed over as a panel (packs not timed):
 *               isolates BCIR's AMX kernel from its packing
 *   ASM         the assembly kernels: weights packed once per step (timed separately),
 *               activations packed in the block, the SiLU-mul and the VJP fused into the GEMM
 *               epilogues, cache-blocked AMX GEMM
 *
 * usage: bench <d> <f> [n=2048] [threads=4] [reps=20] [kc=16] [tm=256] [tn=256]
 */
#define _GNU_SOURCE
#include "bcir_tensor.h"
#include <immintrin.h>
#include <math.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <linux/futex.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

/* ---- the assembly ---------------------------------------------------------------------------- */
typedef void (*epi_fn)(const void *ctx, size_t i, size_t j, const float *c);
typedef struct garg {
  const void *A, *B; void *C0, *C1; size_t ldc, cs, kt, i0, i1, j0, j1, kc, flags;
  epi_fn epi; const void *ectx;
  const void *P0, *P1; size_t ldp;   /* rows the epilogue reads, prefetched during the last chunk */
} garg;
typedef struct efwd { float *gate, *up; size_t ldf; uint16_t *ha, *hb; size_t f, n; int *bad; } efwd;
typedef struct ebwd {
  size_t lddh; const float *gate, *up; size_t ldf; uint16_t *dga, *dgt, *dua, *dut; size_t f, n;
} ebwd;
void amx_cfg(void);
void amx_rel(void);
void gemm_region(const garg *g);
void pack_a(const float *x, size_t c, uint16_t *panel, size_t r0, size_t r1);
void pack_b(const float *x, size_t r, size_t c, uint16_t *panel, size_t l0, size_t l1);
void pack_bt(const float *w, size_t k, uint16_t *panel, size_t j0, size_t j1);
void pack_at(const float *x, size_t r, size_t c, uint16_t *panel, size_t q0, size_t q1);
void epi_fwd(const void *e, size_t i, size_t j, const float *c);
void epi_bwd(const void *e, size_t i, size_t j, const float *c);

/* ---- utilities -------------------------------------------------------------------------------- */
static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec * 1e-9; }
static int dh_scratch = 1;
static void *al(size_t b) {
  size_t r = (b + 4095) / 4096 * 4096; void *p = aligned_alloc(4096, r);
  if (!p) { perror("alloc"); exit(1); }
  memset(p, 0, r); return p;
}
static uint64_t rng = 88172645463325252ull;
static float urand(void) { rng ^= rng << 13; rng ^= rng >> 7; rng ^= rng << 17; return (float)((rng >> 40) * (1.0 / 16777216.0)) * 2.0f - 1.0f; }
static int amx_perm(void) { return syscall(SYS_arch_prctl, 0x1023 /*ARCH_REQ_XCOMP_PERM*/, 18 /*XTILEDATA*/) == 0; }
static int cmpd(const void *a, const void *b) { double x = *(const double *)a, y = *(const double *)b; return (x > y) - (x < y); }

/* ---- a small task pool (glue: the arithmetic is all in the kernels) -------------------------- */
typedef struct task { void (*fn)(const void *); const void *arg; } task;
static const task *P_tasks; static size_t P_n;
static atomic_size_t P_next, P_done; static atomic_uint P_gen; static int P_T;
static void run_tasks(void) { size_t i; while ((i = atomic_fetch_add(&P_next, 1)) < P_n) P_tasks[i].fn(P_tasks[i].arg); }
static void *worker(void *u) {
  unsigned last = 0; (void)u;
  amx_perm(); amx_cfg();
  for (;;) {
    unsigned g;
    unsigned spin = 0;
    while ((g = atomic_load_explicit(&P_gen, memory_order_acquire)) == last) {
      if (++spin < 200000) _mm_pause();
      else syscall(SYS_futex, &P_gen, 0 /*FUTEX_WAIT*/, last, NULL, NULL, 0);
    }
    last = g;
    if (!P_tasks) break;
    run_tasks();
    atomic_fetch_add(&P_done, 1);
  }
  return NULL;
}
static void phase(const task *t, size_t n) {
  P_tasks = t; P_n = n; atomic_store(&P_next, 0); atomic_store(&P_done, 0);
  atomic_fetch_add_explicit(&P_gen, 1, memory_order_release);
  syscall(SYS_futex, &P_gen, 1 /*FUTEX_WAKE*/, 1 << 30, NULL, NULL, 0);
  run_tasks();
  while (atomic_load(&P_done) < (size_t)(P_T - 1)) _mm_pause();
}
static void pool_start(int T) {
  pthread_t th; int i; P_T = T;
  for (i = 1; i < T; i++) {
    pthread_create(&th, NULL, worker, NULL);
    { cpu_set_t s; CPU_ZERO(&s); CPU_SET(i, &s); pthread_setaffinity_np(th, sizeof s, &s); }
  }
  { cpu_set_t s; CPU_ZERO(&s); CPU_SET(0, &s); pthread_setaffinity_np(pthread_self(), sizeof s, &s); }
}

/* ---- reference packs (scalar C, the layouts of bcir_tensor.c) -------------------------------- */
static size_t pa_at(size_t depth, size_t i, size_t l) { return ((i / 16) * (depth / 32) + l / 32) * 512 + (i % 16) * 32 + l % 32; }
static size_t pb_at(size_t depth, size_t l, size_t j) { return ((j / 16) * (depth / 32) + l / 32) * 512 + ((l % 32) / 2) * 32 + 2 * (j % 16) + l % 2; }
static void ref_pack_a(const float *x, size_t r, size_t c, uint16_t *p) {
  for (size_t i = 0; i < r; i++) for (size_t l = 0; l < c; l++) p[pa_at(c, i, l)] = (uint16_t)bcir_tensor_bf16_bits(x[i * c + l]);
}
static void ref_pack_b(const float *x, size_t r, size_t c, uint16_t *p) {
  for (size_t l = 0; l < r; l++) for (size_t j = 0; j < c; j++) p[pb_at(r, l, j)] = (uint16_t)bcir_tensor_bf16_bits(x[l * c + j]);
}
static void ref_pack_bt(const float *w, size_t nc, size_t k, uint16_t *p) {
  for (size_t j = 0; j < nc; j++) for (size_t l = 0; l < k; l++) p[pb_at(k, l, j)] = (uint16_t)bcir_tensor_bf16_bits(w[j * k + l]);
}
static void ref_pack_at(const float *x, size_t r, size_t c, uint16_t *p) {
  for (size_t l = 0; l < r; l++) for (size_t j = 0; j < c; j++) p[pa_at(r, j, l)] = (uint16_t)bcir_tensor_bf16_bits(x[l * c + j]);
}

/* ---- the problem ------------------------------------------------------------------------------ */
typedef struct prob {
  size_t n, d, f;
  float *X, *Wg, *Wu, *Wd, *dy;
} prob;
typedef struct outs {
  float *gate, *up, *y, *dh, *dn, *dWg, *dWu, *dWd;     /* dWg and dWu contiguous (f x d each) */
  uint16_t *ha, *hb, *dga, *dgt, *dua, *dut;            /* dgt and dut contiguous */
  int bad;
} outs;
static void outs_alloc(outs *o, const prob *p) {
  size_t nd = p->n * p->d, nf = p->n * p->f, fd = p->f * p->d;
  memset(o, 0, sizeof *o);
  o->gate = al(nf * 4); o->up = al(nf * 4); o->y = al(nd * 4); o->dh = al(nf * 4); o->dn = al(nd * 4);
  o->dWg = al(2 * fd * 4); o->dWu = o->dWg + fd; o->dWd = al(fd * 4);
  o->ha = al(nf * 2); o->hb = al(nf * 2); o->dga = al(nf * 2); o->dua = al(nf * 2);
  o->dgt = al(2 * nf * 2); o->dut = o->dgt + nf;
}

/* ---- C arms (BCIR's own entries, as bcir_decoder_train.c calls them) ------------------------- */
static double CT[8]; static bcir_tensor_pool *cpool; static void *cws; static size_t cwsb;
static void c_need(size_t b) { if (b > cwsb) cwsb = b; }
static void c_fwd(const prob *p, outs *o, const uint16_t *const *pk) {
  /* pk NULL: the trainer's calls; else panels: pk[0] X as A, pk[1] Wg^T as B, pk[2] Wu^T as B,
     pk[3] Wd^T as B */
  bcir_tensor_mm_call c[2], dn; bcir_tensor_bf16_panels pre[2];
  size_t n = p->n, d = p->d, f = p->f; int bad = 0;
  for (int q = 0; q < 2; q++) {
    c[q].ta = 0; c[q].tb = 1; c[q].m = n; c[q].n = f; c[q].k = d; c[q].alpha = 1.0f; c[q].a = p->X;
    c[q].b = q ? p->Wu : p->Wg; c[q].beta = 0.0f; c[q].c = q ? o->up : o->gate;
    pre[q].a = pk ? pk[0] : NULL; pre[q].b = pk ? pk[1 + q] : NULL;
    if (pk) { c[q].a = NULL; c[q].b = NULL; }
  }
  double t0 = now();
  if (!bcir_tensor_mm_group_variant_pool(cpool, 3, 0, NULL, 0, c, 2, pk ? pre : NULL, cws, cwsb)) { fprintf(stderr, "c gate/up refused\n"); exit(1); }
  double t1 = now(); CT[0] += t1 - t0;
  if (!bcir_tensor_silu_mul_panels_pool(cpool, 1, n, f, o->gate, o->up, o->ha, o->hb, &bad)) { fprintf(stderr, "silu panels refused\n"); exit(1); }
  dn.ta = 0; dn.tb = 1; dn.m = n; dn.n = d; dn.k = f; dn.alpha = 1.0f; dn.a = NULL; dn.b = pk ? NULL : p->Wd; dn.beta = 0.0f; dn.c = o->y;
  pre[0].a = o->ha; pre[0].b = pk ? pk[3] : NULL;
  double t2 = now(); CT[1] += t2 - t1;
  if (!bcir_tensor_mm_group_variant_pool(cpool, 3, 0, NULL, 0, &dn, 1, pre, cws, cwsb)) { fprintf(stderr, "c down refused\n"); exit(1); }
  CT[2] += now() - t2;
  o->bad = bad;
}
static void c_bwd(const prob *p, outs *o, const uint16_t *const *pk) {
  /* pk: [4] dy as A, [5] dy^T as A, [6] Wd as B (depth d), [7] Wg as B (depth f), [8] Wu as B,
     [9] X as B (depth n) */
  bcir_tensor_mm_call cx, cw, cx2[2], cw2[2]; bcir_tensor_bf16_panels pre[4];
  size_t n = p->n, d = p->d, f = p->f;
  cx.ta = 0; cx.tb = 0; cx.m = n; cx.n = f; cx.k = d; cx.alpha = 1.0f; cx.a = pk ? NULL : p->dy; cx.b = pk ? NULL : p->Wd; cx.beta = 0.0f; cx.c = o->dh;
  cw.ta = 1; cw.tb = 0; cw.m = d; cw.n = f; cw.k = n; cw.alpha = 1.0f; cw.a = pk ? NULL : p->dy; cw.b = NULL; cw.beta = 0.0f; cw.c = o->dWd;
  pre[0].a = pk ? pk[4] : NULL; pre[0].b = pk ? pk[6] : NULL; pre[1].a = pk ? pk[5] : NULL; pre[1].b = o->hb;
  double t0 = now();
  if (!bcir_tensor_mm_group_variant_pool(cpool, 3, 0, &cx, 1, &cw, 1, pre, cws, cwsb)) { fprintf(stderr, "c dh refused\n"); exit(1); }
  double t1 = now(); CT[3] += t1 - t0;
  if (!bcir_tensor_swiglu_backward_panels_pool(cpool, 1, n, f, o->gate, o->up, o->dh, o->dga, o->dgt, o->dua, o->dut)) { fprintf(stderr, "vjp panels refused\n"); exit(1); }
  double t2 = now(); CT[4] += t2 - t1;
  for (int q = 0; q < 2; q++) {
    uint16_t *ga = q ? o->dua : o->dga, *gt = q ? o->dut : o->dgt;
    cx2[q].ta = 0; cx2[q].tb = 0; cx2[q].m = n; cx2[q].n = d; cx2[q].k = f; cx2[q].alpha = 1.0f; cx2[q].a = NULL;
    cx2[q].b = pk ? NULL : (q ? p->Wu : p->Wg); cx2[q].beta = q ? 1.0f : 0.0f; cx2[q].c = o->dn;
    cw2[q].ta = 1; cw2[q].tb = 0; cw2[q].m = f; cw2[q].n = d; cw2[q].k = n; cw2[q].alpha = 1.0f; cw2[q].a = NULL;
    cw2[q].b = pk ? NULL : p->X; cw2[q].beta = 0.0f; cw2[q].c = q ? o->dWu : o->dWg;
    pre[q].a = ga; pre[q].b = pk ? pk[7 + q] : NULL; pre[2 + q].a = gt; pre[2 + q].b = pk ? pk[9] : NULL;
  }
  if (!bcir_tensor_mm_group_variant_pool(cpool, 3, 0, cx2, 2, cw2, 2, pre, cws, cwsb)) { fprintf(stderr, "c dX refused\n"); exit(1); }
  CT[5] += now() - t2;
}

/* ---- the assembly arm ------------------------------------------------------------------------- */
typedef struct asm_state {
  const prob *p; outs *o;
  uint16_t *xa, *xb, *dya, *dyt;          /* activation panels */
  uint16_t *gu, *wdt, *wdb, *wgb, *wub;   /* weight panels: [Wg;Wu] interleaved as B (fwd), Wd^T as B,
                                             Wd as B (depth d), Wg and Wu as B (depth f) */
  efwd ef; ebwd eb;
  size_t kc, tm, tn;
  task *tw, *tf0, *tf1, *tf2, *tb0, *tb1, *tb2; size_t nw, nf0, nf1, nf2, nb0, nb1, nb2;
  garg *g; size_t ng;
  struct pk { int kind; const float *x; size_t r, c; uint16_t *p; size_t a0, a1; } *pk; size_t npk;
} asm_state;
static void t_pack(const void *u) {
  const struct pk *k = u;
  switch (k->kind) {
    case 0: pack_a(k->x, k->c, k->p, k->a0, k->a1); break;
    case 1: pack_b(k->x, k->r, k->c, k->p, k->a0, k->a1); break;
    case 2: pack_bt(k->x, k->c, k->p, k->a0, k->a1); break;
    case 3: pack_at(k->x, k->r, k->c, k->p, k->a0, k->a1); break;
  }
}
static void t_gemm(const void *u) { gemm_region((const garg *)u); }
static void t_gemm2(const void *u) { const garg *g = u; gemm_region(g); gemm_region(g + 1); }
/* [Wg; Wu] interleaved by 16 columns as one B of 2f columns: block 2c = Wg's columns 16c.., block
   2c+1 = Wu's. Packed as two separate Wg^T / Wu^T panels whose column-block tiles are placed at
   the interleaved block index -- pack_bt writes block jb at panel + jb*kt*1024, so pack each 16-
   column block into its own place. */
static void t_pack_gu(const void *u) {
  const struct pk *k = u; size_t kt = k->c / 32;
  /* k->x: Wg or Wu (f x d), k->r: 0 gate / 1 up, columns [a0, a1) of f in 16s */
  for (size_t j = k->a0; j < k->a1; j += 16)
    pack_bt(k->x + j * k->c, k->c, k->p + ((2 * (j / 16) + k->r) * kt) * 512, 0, 16);
}
static size_t add_pack(asm_state *s, int kind, const float *x, size_t r, size_t c, uint16_t *p, size_t a0, size_t a1) {
  struct pk *k = &s->pk[s->npk++]; k->kind = kind; k->x = x; k->r = r; k->c = c; k->p = p; k->a0 = a0; k->a1 = a1;
  return s->npk - 1;
}
static void split_pack(asm_state *s, task *t, size_t *nt, int kind, const float *x, size_t r, size_t c,
                       uint16_t *p, size_t total, size_t step, void (*fn)(const void *)) {
  for (size_t a = 0; a < total; a += step) {
    size_t i = add_pack(s, kind, x, r, c, p, a, a + step < total ? a + step : total);
    t[(*nt)].fn = fn ? fn : t_pack; t[(*nt)++].arg = &s->pk[i];
  }
}
static garg *new_g(asm_state *s) { return &s->g[s->ng++]; }
static void gemm_tasks(asm_state *s, task *t, size_t *nt, const garg *base, size_t M, size_t N, size_t TM, size_t TN, const garg *second) {
  for (size_t i = 0; i < M; i += TM) for (size_t j = 0; j < N; j += TN) {
    garg *g = new_g(s); *g = *base; g->i0 = i; g->i1 = i + TM < M ? i + TM : M; g->j0 = j; g->j1 = j + TN < N ? j + TN : N;
    if (second) { garg *h = new_g(s); *h = *second; h->i0 = g->i0; h->i1 = g->i1; h->j0 = g->j0; h->j1 = g->j1; }
    t[*nt].fn = second ? t_gemm2 : t_gemm; t[(*nt)++].arg = g;
  }
}
static void asm_setup(asm_state *s, const prob *p, outs *o, size_t kc, size_t tm, size_t tn) {
  size_t n = p->n, d = p->d, f = p->f, nd = n * d, nf = n * f, fd = f * d;
  memset(s, 0, sizeof *s); s->p = p; s->o = o; s->kc = kc; s->tm = tm; s->tn = tn;
  s->xa = al(nd * 2); s->xb = al(nd * 2); s->dya = al(nd * 2); s->dyt = al(nd * 2);
  s->gu = al(2 * fd * 2); s->wdt = al(fd * 2); s->wdb = al(fd * 2); s->wgb = al(fd * 2); s->wub = al(fd * 2);
  s->tw = calloc(4096, sizeof(task)); s->tf0 = calloc(4096, sizeof(task)); s->tf1 = calloc(4096, sizeof(task));
  s->tf2 = calloc(4096, sizeof(task)); s->tb0 = calloc(4096, sizeof(task)); s->tb1 = calloc(4096, sizeof(task));
  s->tb2 = calloc(4096, sizeof(task)); s->g = calloc(16384, sizeof(garg)); s->pk = calloc(16384, sizeof(struct pk));
  /* weights, once per step */
  for (int q = 0; q < 2; q++) {
    for (size_t a = 0; a < f; a += 64) {
      size_t i = add_pack(s, 0, q ? p->Wu : p->Wg, (size_t)q, d, s->gu, a, a + 64 < f ? a + 64 : f);
      s->tw[s->nw].fn = t_pack_gu; s->tw[s->nw++].arg = &s->pk[i];
    }
  }
  split_pack(s, s->tw, &s->nw, 2, p->Wd, d, f, s->wdt, d, 64, NULL);   /* Wd^T as B: B(l,j)=Wd[j][l], depth f */
  split_pack(s, s->tw, &s->nw, 1, p->Wd, d, f, s->wdb, d, 64, NULL);   /* Wd as B, depth d */
  split_pack(s, s->tw, &s->nw, 1, p->Wg, f, d, s->wgb, f, 64, NULL);   /* Wg as B, depth f */
  split_pack(s, s->tw, &s->nw, 1, p->Wu, f, d, s->wub, f, 64, NULL);
  /* forward: pack X as A (and as B for the backward's weight adjoints) */
  split_pack(s, s->tf0, &s->nf0, 0, p->X, n, d, s->xa, n, 64, NULL);
  split_pack(s, s->tf0, &s->nf0, 1, p->X, n, d, s->xb, n, 64, NULL);
  s->ef.gate = o->gate; s->ef.up = o->up; s->ef.ldf = f * 4; s->ef.ha = o->ha; s->ef.hb = o->hb; s->ef.f = f; s->ef.n = n; s->ef.bad = &o->bad;
  {
    garg b; memset(&b, 0, sizeof b);
    b.A = s->xa; b.B = s->gu; b.C0 = o->gate; b.C1 = o->up; b.ldc = f * 4; b.cs = 2; b.kt = d / 32; b.kc = kc;
    b.epi = getenv("NO_EPI_F") ? NULL : epi_fwd; b.ectx = &s->ef;
    gemm_tasks(s, s->tf1, &s->nf1, &b, n, 2 * f, tm, 2 * tn, NULL);
    memset(&b, 0, sizeof b);
    b.A = o->ha; b.B = s->wdt; b.C0 = o->y; b.C1 = (char *)o->y + 64; b.ldc = d * 4; b.cs = 4; b.kt = f / 32; b.kc = kc;
    gemm_tasks(s, s->tf2, &s->nf2, &b, n, d, tm, tn, NULL);
  }
  /* backward: pack dy as A and as A^T */
  split_pack(s, s->tb0, &s->nb0, 0, p->dy, n, d, s->dya, n, 64, NULL);
  split_pack(s, s->tb0, &s->nb0, 3, p->dy, n, d, s->dyt, n / 32, 2, NULL);
  s->eb.lddh = f * 4; s->eb.gate = o->gate; s->eb.up = o->up; s->eb.ldf = f * 4; s->eb.dga = o->dga; s->eb.dgt = o->dgt;
  s->eb.dua = o->dua; s->eb.dut = o->dut; s->eb.f = f; s->eb.n = n;
  {
    garg b; memset(&b, 0, sizeof b);
    /* dh = dy Wd with the VJP in its epilogue */
    b.A = s->dya; b.B = s->wdb; b.C0 = o->dh; b.C1 = (char *)o->dh + 64; b.ldc = f * 4; b.cs = 4; b.kt = d / 32; b.kc = kc;
    b.epi = epi_bwd; b.ectx = &s->eb;
    if (getenv("NO_EPI_B")) b.epi = NULL;
    if (!getenv("NO_PF")) { b.P0 = o->gate; b.P1 = o->up; b.ldp = f * 4; }
    if (dh_scratch) { b.flags = 2; b.kc = b.kt; s->eb.lddh = 128; }  /* dh stays in a 32x32 scratch per block (one chunk) */
    gemm_tasks(s, s->tb1, &s->nb1, &b, n, f, tm, tn, NULL);
    /* dWd = dy^T hidden */
    memset(&b, 0, sizeof b);
    b.A = s->dyt; b.B = o->hb; b.C0 = o->dWd; b.C1 = (char *)o->dWd + 64; b.ldc = f * 4; b.cs = 4; b.kt = n / 32; b.kc = kc;
    gemm_tasks(s, s->tb1, &s->nb1, &b, d, f, tm, tn, NULL);
    /* dX = dg Wg + du Wu (one chain: the second call adds onto the first's C) */
    {
      garg b2; memset(&b, 0, sizeof b);
      b.A = o->dga; b.B = s->wgb; b.C0 = o->dn; b.C1 = (char *)o->dn + 64; b.ldc = d * 4; b.cs = 4; b.kt = f / 32; b.kc = kc;
      b2 = b; b2.A = o->dua; b2.B = s->wub; b2.flags = 1;
      gemm_tasks(s, s->tb2, &s->nb2, &b, n, d, tm, tn, &b2);
    }
    /* [dWg; dWu] = [dg^T; du^T] X  (stacked: 2f rows) */
    memset(&b, 0, sizeof b);
    b.A = o->dgt; b.B = s->xb; b.C0 = o->dWg; b.C1 = (char *)o->dWg + 64; b.ldc = d * 4; b.cs = 4; b.kt = n / 32; b.kc = kc;
    gemm_tasks(s, s->tb2, &s->nb2, &b, 2 * f, d, tm, tn, NULL);
  }
}
static void asm_weights(asm_state *s) { phase(s->tw, s->nw); }
static double AT[6];
static void asm_fwd(asm_state *s) { double t0 = now(), t1, t2; s->o->bad = 0; phase(s->tf0, s->nf0); t1 = now(); phase(s->tf1, s->nf1); t2 = now(); phase(s->tf2, s->nf2); AT[0] += t1 - t0; AT[1] += t2 - t1; AT[2] += now() - t2; }
static void asm_bwd(asm_state *s) { double t0 = now(), t1, t2; phase(s->tb0, s->nb0); t1 = now(); phase(s->tb1, s->nb1); t2 = now(); phase(s->tb2, s->nb2); AT[3] += t1 - t0; AT[4] += t2 - t1; AT[5] += now() - t2; }

/* ---- comparison --------------------------------------------------------------------------------- */
typedef struct diff { size_t n, mism; double maxabs, maxrel; } diff;
static diff cmp_f(const float *a, const float *b, size_t n) {
  diff r = {n, 0, 0, 0};
  for (size_t i = 0; i < n; i++) {
    uint32_t x, y; memcpy(&x, a + i, 4); memcpy(&y, b + i, 4);
    if (x != y) {
      double e = fabs((double)a[i] - b[i]), m = fabs((double)b[i]);
      r.mism++; if (e > r.maxabs) r.maxabs = e; if (m > 0 && e / m > r.maxrel) r.maxrel = e / m;
    }
  }
  return r;
}
static diff cmp_h(const uint16_t *a, const uint16_t *b, size_t n) {
  diff r = {n, 0, 0, 0};
  for (size_t i = 0; i < n; i++) if (a[i] != b[i]) {
    uint32_t x = (uint32_t)a[i] << 16, y = (uint32_t)b[i] << 16; float fx, fy; memcpy(&fx, &x, 4); memcpy(&fy, &y, 4);
    double e = fabs((double)fx - fy); r.mism++; if (e > r.maxabs) r.maxabs = e;
  }
  return r;
}
static int show(const char *name, diff r) {
  printf("    %-6s %10zu elements  %s", name, r.n, r.mism ? "DIFFER" : "bit-exact");
  if (r.mism) printf("  (%zu differ, max abs %.3g, max rel %.3g)", r.mism, r.maxabs, r.maxrel);
  printf("\n"); return r.mism == 0;
}

/* ---- unit checks of the packs and the kernel against scalar references ------------------------- */
static int unit_tests(void) {
  size_t r = 64, c = 96; int ok = 1;
  float *x = al(r * c * 4); uint16_t *p1 = al(r * c * 2), *p2 = al(r * c * 2);
  for (size_t i = 0; i < r * c; i++) x[i] = urand() * 3.0f;
  x[5] = 1e-40f; x[6] = -1e-40f; x[7] = NAN; x[8] = INFINITY; x[9] = 3.4e38f;
  ref_pack_a(x, r, c, p1); pack_a(x, c, p2, 0, r); ok &= show("pack_a", cmp_h(p2, p1, r * c));
  ref_pack_b(x, r, c, p1); pack_b(x, r, c, p2, 0, r); ok &= show("pack_b", cmp_h(p2, p1, r * c));
  ref_pack_bt(x, r, c, p1); pack_bt(x, c, p2, 0, r); ok &= show("packbt", cmp_h(p2, p1, r * c));
  ref_pack_at(x, r, c, p1); pack_at(x, r, c, p2, 0, r / 32); ok &= show("pack_t", cmp_h(p2, p1, r * c));
  free(x); free(p1); free(p2);
  return ok;
}

int main(int argc, char **argv) {
  size_t d = argc > 1 ? strtoul(argv[1], 0, 0) : 768, f = argc > 2 ? strtoul(argv[2], 0, 0) : 2048;
  size_t n = argc > 3 ? strtoul(argv[3], 0, 0) : 2048; int T = argc > 4 ? atoi(argv[4]) : 4;
  int reps = argc > 5 ? atoi(argv[5]) : 20; size_t kc = argc > 6 ? strtoul(argv[6], 0, 0) : 16;
  size_t tm = argc > 7 ? strtoul(argv[7], 0, 0) : 256, tn = argc > 8 ? strtoul(argv[8], 0, 0) : 256;
  int only = argc > 9 ? atoi(argv[9]) : 0;  /* 1: asm arm only, 2: C arms only */
  if (getenv("DH_FULL")) dh_scratch = 0;
  prob p; outs oc, op, oa; asm_state s;
  if (!amx_perm()) { fprintf(stderr, "no AMX permission\n"); return 1; }
  amx_cfg();
  { size_t ps = bcir_tensor_pool_size((unsigned)T); cpool = bcir_tensor_pool_init(al(ps), ps, (unsigned)T); }
  pool_start(only == 2 ? 1 : T);
  printf("SwiGLU block  n=%zu d=%zu f=%zu  threads=%d reps=%d  kc=%zu tm=%zu tn=%zu\n", n, d, f, T, reps, kc, tm, tn);
  if (!unit_tests()) { printf("unit tests FAILED\n"); return 1; }
  p.n = n; p.d = d; p.f = f;
  p.X = al(n * d * 4); p.Wg = al(f * d * 4); p.Wu = al(f * d * 4); p.Wd = al(d * f * 4); p.dy = al(n * d * 4);
  for (size_t i = 0; i < n * d; i++) p.X[i] = urand() * 2.0f;
  for (size_t i = 0; i < f * d; i++) { p.Wg[i] = urand() * 0.05f; p.Wu[i] = urand() * 0.05f; p.Wd[i] = urand() * 0.05f; }
  for (size_t i = 0; i < n * d; i++) p.dy[i] = urand() * 0.01f;
  outs_alloc(&oc, &p); outs_alloc(&op, &p); outs_alloc(&oa, &p);

  /* C: pool, workspace */
  /* (BCIR's pool is made before the asm pool pins this thread to CPU 0, so its workers do not inherit that pin) */
  {
    bcir_tensor_mm_call c[2]; memset(c, 0, sizeof c);
    c[0].m = n; c[0].n = f; c[0].k = d; c[0].tb = 1; c[1] = c[0];
    c_need(bcir_tensor_mm_bf16_group_workspace(NULL, 0, c, 2));
    c[0].m = n; c[0].n = d; c[0].k = f; c_need(bcir_tensor_mm_bf16_group_workspace(NULL, 0, c, 1));
    {
      bcir_tensor_mm_call x, w; memset(&x, 0, sizeof x); memset(&w, 0, sizeof w);
      x.m = n; x.n = f; x.k = d; w.ta = 1; w.m = d; w.n = f; w.k = n;
      c_need(bcir_tensor_mm_bf16_group_workspace(&x, 1, &w, 1));
      bcir_tensor_mm_call x2[2], w2[2]; memset(x2, 0, sizeof x2); memset(w2, 0, sizeof w2);
      for (int q = 0; q < 2; q++) { x2[q].m = n; x2[q].n = d; x2[q].k = f; w2[q].ta = 1; w2[q].m = f; w2[q].n = d; w2[q].k = n; }
      c_need(bcir_tensor_mm_bf16_group_workspace(x2, 2, w2, 2));
    }
    cwsb = cwsb * 2 + 4096; cws = al(cwsb);
  }
  printf("  C bf16 instance: %d (8 = AMX)\n", bcir_tensor_mm_bf16_variants());

  asm_setup(&s, &p, &oa, kc, tm, tn);
  /* prepacked operands for the C-prepacked arm: the asm packs (checked against the C refs above) */
  const uint16_t *pk[10];
  {
    uint16_t *wgt = al(f * d * 2), *wut = al(f * d * 2), *wdt = al(f * d * 2);
    pack_bt(p.Wg, d, wgt, 0, f); pack_bt(p.Wu, d, wut, 0, f); pack_bt(p.Wd, f, wdt, 0, d);
    asm_weights(&s); phase(s.tf0, s.nf0); phase(s.tb0, s.nb0);
    pk[0] = s.xa; pk[1] = wgt; pk[2] = wut; pk[3] = wdt; pk[4] = s.dya; pk[5] = s.dyt; pk[6] = s.wdb; pk[7] = s.wgb; pk[8] = s.wub; pk[9] = s.xb;
  }

  /* correctness: one pass of each, compare against C-trainer */
  c_fwd(&p, &oc, NULL); c_bwd(&p, &oc, NULL);
  if (only != 1) { c_fwd(&p, &op, pk); c_bwd(&p, &op, pk); }
  asm_weights(&s); asm_fwd(&s); asm_bwd(&s);
  size_t nd = n * d, nf = n * f, fd = f * d;
  int ok = 1;
  printf("  check ASM against C-trainer:\n");
  ok &= show("gate", cmp_f(oa.gate, oc.gate, nf)); ok &= show("up", cmp_f(oa.up, oc.up, nf));
  ok &= show("hidA", cmp_h(oa.ha, oc.ha, nf)); ok &= show("hidB", cmp_h(oa.hb, oc.hb, nf));
  ok &= show("y", cmp_f(oa.y, oc.y, nd));
  ok &= show("dgA", cmp_h(oa.dga, oc.dga, nf)); ok &= show("dgT", cmp_h(oa.dgt, oc.dgt, nf));
  ok &= show("duA", cmp_h(oa.dua, oc.dua, nf)); ok &= show("duT", cmp_h(oa.dut, oc.dut, nf));
  ok &= show("dX", cmp_f(oa.dn, oc.dn, nd)); ok &= show("dWg", cmp_f(oa.dWg, oc.dWg, fd));
  ok &= show("dWu", cmp_f(oa.dWu, oc.dWu, fd)); ok &= show("dWd", cmp_f(oa.dWd, oc.dWd, fd));
  if (!only) {
    printf("  check C-prepacked against C-trainer: ");
    int pk_ok = cmp_f(op.y, oc.y, nd).mism == 0 && cmp_f(op.dn, oc.dn, nd).mism == 0 && cmp_f(op.dWg, oc.dWg, 2 * fd).mism == 0 && cmp_f(op.dWd, oc.dWd, fd).mism == 0;
    printf("%s\n", pk_ok ? "bit-exact" : "DIFFER");
  }
  printf("  verdict: %s\n", ok ? "ASM output is bit-identical to BCIR's C on every output" : "MISMATCH");

  memset(CT, 0, sizeof CT); memset(AT, 0, sizeof AT);
  /* timing */
  double *tf = calloc(reps, 8), *tb = calloc(reps, 8), *tw = calloc(reps, 8);
  double flf = 6.0 * n * d * f, flb = 12.0 * n * d * f;
  struct { const char *name; int arm; } arms[3] = {{"C-trainer", 0}, {"C-prepacked", 1}, {"ASM", 2}};
  double med[3][3];
  for (int a = only == 1 ? 2 : 0; a < (only == 2 ? 2 : 3); a++) {
    for (int r = -2; r < reps; r++) {
      double t0 = now(), t1, t2, t3;
      if (a == 2) { asm_weights(&s); }
      t1 = now();
      if (a == 0) c_fwd(&p, &oc, NULL); else if (a == 1) c_fwd(&p, &op, pk); else asm_fwd(&s);
      t2 = now();
      if (a == 0) c_bwd(&p, &oc, NULL); else if (a == 1) c_bwd(&p, &op, pk); else asm_bwd(&s);
      t3 = now();
      if (r >= 0) { tw[r] = t1 - t0; tf[r] = t2 - t1; tb[r] = t3 - t2; }
    }
    if (a < 2) { double fl1 = 2.0 * n * d * f; printf("  %s stages (mean ms, GF/s): gate+up %.2f (%.0f)  silu-panels %.2f  down %.2f (%.0f) | dh+dWd %.2f (%.0f)  vjp-panels %.2f  dX+dWg+dWu %.2f (%.0f)\n", arms[a].name,
      CT[0]/(reps+2)*1e3, 2*fl1/(CT[0]/(reps+2))/1e9, CT[1]/(reps+2)*1e3, CT[2]/(reps+2)*1e3, fl1/(CT[2]/(reps+2))/1e9, CT[3]/(reps+2)*1e3, 2*fl1/(CT[3]/(reps+2))/1e9, CT[4]/(reps+2)*1e3, CT[5]/(reps+2)*1e3, 4*fl1/(CT[5]/(reps+2))/1e9); memset(CT, 0, sizeof CT); }
    qsort(tf, reps, 8, cmpd); qsort(tb, reps, 8, cmpd); qsort(tw, reps, 8, cmpd);
    med[a][0] = tf[reps / 2]; med[a][1] = tb[reps / 2]; med[a][2] = tw[reps / 2];
    printf("  %-12s fwd %7.3f ms (%6.0f GF/s, p10-p90 %.3f-%.3f)  bwd %7.3f ms (%6.0f GF/s, p10-p90 %.3f-%.3f)",
           arms[a].name, tf[reps / 2] * 1e3, flf / tf[reps / 2] / 1e9, tf[reps / 10] * 1e3, tf[reps * 9 / 10] * 1e3,
           tb[reps / 2] * 1e3, flb / tb[reps / 2] / 1e9, tb[reps / 10] * 1e3, tb[reps * 9 / 10] * 1e3);
    if (a == 2) { double fl1 = 2.0 * n * d * f, R = reps + 2; printf("  weight packs %.3f ms\n  ASM stages (mean ms, GF/s): pack X %.2f  gate+up+silu %.2f (%.0f)  down %.2f (%.0f) | pack dy %.2f  dh+vjp & dWd %.2f (%.0f)  dX+dWg+dWu %.2f (%.0f)", tw[reps / 2] * 1e3,
      AT[0]/R*1e3, AT[1]/R*1e3, 2*fl1/(AT[1]/R)/1e9, AT[2]/R*1e3, fl1/(AT[2]/R)/1e9, AT[3]/R*1e3, AT[4]/R*1e3, 2*fl1/(AT[4]/R)/1e9, AT[5]/R*1e3, 4*fl1/(AT[5]/R)/1e9); }
    printf("\n");
  }
  if (!only) {
    double c = med[0][0] + med[0][1], a2 = med[2][0] + med[2][1] + med[2][2];
    printf("  step (fwd+bwd): C-trainer %.3f ms, C-prepacked %.3f ms (+ packs not counted), ASM %.3f ms incl. weight packs\n",
           c * 1e3, (med[1][0] + med[1][1]) * 1e3, a2 * 1e3);
    printf("  speedup ASM vs C-trainer: fwd %.2fx  bwd %.2fx  step %.2fx (incl. weight packs)\n",
           med[0][0] / med[2][0], med[0][1] / med[2][1], c / a2);
  }
  return ok ? 0 : 2;
}
