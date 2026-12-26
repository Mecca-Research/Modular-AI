#define _POSIX_C_SOURCE 200809L
/* decode_bench.c -- reference single-token decode cost for the size-ladder layer stacks.
 *
 * The MIXER-EXT engine has no cached-decode path, so this times one decode step of a reference
 * implementation with each arm's real shapes: per layer an RMS norm, the mixer, the MLP (SwiGLU,
 * three matrices) and the residual adds, then the final norm and the LM head. FP32, one thread,
 * batch 1, a cache already holding T tokens (head-major K and V per key-value group).
 *   G  GQA over all T cached tokens        S  GQA over the last W tokens (windowed)
 *   M  MPK: q/k/v/o projections, S slots per head updated and read (O(H*S*dh) state)
 *   W  wedge: z = Wz x (rank R), running mean, R(R-1)/2 pair coordinates, readout and gate
 *   P  Poisson-kernel attention over all T cached tokens: unit q and k, weights (u_min/u)^2 with
 *      u = 1 + r^2 - 2 r cos (the other platform's p = 4 kernel; no exp); the cache holds unit keys
 * The weights are random; only the work and the bytes moved matter. Each arm's weights and cache are
 * allocated fresh and touched once, then the step is timed over many tokens (the cache does not grow,
 * so every step reads T tokens).
 *
 *   decode_bench PATTERN d heads kvheads ff vocab T [mpk_slots wedge_rank window reps]
 */
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static uint64_t rs = 0x9E3779B97F4A7C15ULL;
static float frand(void) {
  rs ^= rs << 13; rs ^= rs >> 7; rs ^= rs << 17;
  return (float)((rs >> 40) & 0xFFFFFF) / 16777216.0f - 0.5f;
}
static float *mk(size_t n) {
  float *p = (float *)aligned_alloc(64, ((n * sizeof(float)) + 63) / 64 * 64);
  if (!p) { fprintf(stderr, "oom\n"); exit(1); }
  for (size_t i = 0; i < n; i++) p[i] = frand() * 0.02f;
  return p;
}
static void matvec(const float *W, const float *x, float *y, int rows, int cols) {
  for (int r = 0; r < rows; r++) {
    const float *w = W + (size_t)r * cols;
    float s = 0.f;
    for (int c = 0; c < cols; c++) s += w[c] * x[c];
    y[r] = s;
  }
}
static void rmsnorm(const float *x, float *y, int d) {
  float s = 0.f;
  for (int i = 0; i < d; i++) s += x[i] * x[i];
  float r = 1.0f / sqrtf(s / d + 1e-6f);
  for (int i = 0; i < d; i++) y[i] = x[i] * r;
}

typedef struct {
  char kind;
  float *wq, *wk, *wv, *wo, *w1, *w2, *w3;
  float *kc, *vc;          /* G/S: [kv][T][dh] */
  float *slots;            /* M: [H][S][dh] */
  float *wz, *wp, *wc, *wa, *wb, *zsum; /* W */
} layer;

static double now(void) {
  struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t);
  return t.tv_sec + t.tv_nsec * 1e-9;
}

int main(int argc, char **argv) {
  if (argc < 8) { fprintf(stderr, "usage: %s PATTERN d heads kv ff vocab T [S R W reps]\n", argv[0]); return 2; }
  const char *pat = argv[1];
  int d = atoi(argv[2]), H = atoi(argv[3]), KV = atoi(argv[4]), ff = atoi(argv[5]), V = atoi(argv[6]);
  int T = atoi(argv[7]);
  int S = argc > 8 ? atoi(argv[8]) : 16, R = argc > 9 ? atoi(argv[9]) : 22, Wn = argc > 10 ? atoi(argv[10]) : 32;
  int reps = argc > 11 ? atoi(argv[11]) : 200;
  int L = (int)strlen(pat), dh = d / H, P = R * (R - 1) / 2;
  layer *ly = (layer *)calloc((size_t)L, sizeof(layer));
  double bytes_w = 0, bytes_state = 0;
  for (int l = 0; l < L; l++) {
    layer *a = &ly[l]; a->kind = pat[l];
    a->w1 = mk((size_t)ff * d); a->w3 = mk((size_t)ff * d); a->w2 = mk((size_t)d * ff);
    bytes_w += 3.0 * ff * d * 4;
    if (a->kind == 'G' || a->kind == 'S' || a->kind == 'P') {
      int Tc = a->kind == 'S' ? Wn : T;
      a->wq = mk((size_t)d * d); a->wk = mk((size_t)KV * dh * d); a->wv = mk((size_t)KV * dh * d); a->wo = mk((size_t)d * d);
      a->kc = mk((size_t)KV * Tc * dh); a->vc = mk((size_t)KV * Tc * dh);
      bytes_w += (2.0 * d * d + 2.0 * KV * dh * d) * 4; bytes_state += 2.0 * KV * Tc * dh * 4;
    } else if (a->kind == 'M') {
      a->wq = mk((size_t)d * d); a->wk = mk((size_t)d * d); a->wv = mk((size_t)d * d); a->wo = mk((size_t)d * d);
      a->slots = mk((size_t)H * S * dh);
      bytes_w += 4.0 * d * d * 4; bytes_state += (double)H * S * dh * 4;
    } else if (a->kind == 'W') {
      a->wz = mk((size_t)R * d); a->wp = mk((size_t)d * P); a->wc = mk((size_t)d * R);
      a->wa = mk((size_t)d * d); a->wb = mk((size_t)d * d); a->wo = mk((size_t)d * d); a->zsum = mk((size_t)R);
      bytes_w += ((double)R * d + (double)d * P + (double)d * R + 3.0 * d * d) * 4; bytes_state += (R + 1) * 8.0;
    } else { fprintf(stderr, "bad kind %c\n", a->kind); return 2; }
  }
  float *emb = mk((size_t)V * d), *head = mk((size_t)V * d);
  bytes_w += (double)V * d * 4; /* the LM head is read every step; one embedding row is negligible */
  float *x = mk(d), *n = mk(d), *q = mk(d), *k = mk(d), *v = mk(d), *o = mk(d), *att = mk(d);
  float *h1 = mk(ff), *h3 = mk(ff), *sc = mk(T > Wn ? T : Wn), *logits = mk(V), *z = mk(R), *pp = mk(P), *g = mk(d);
  double best = 1e30;
  for (int rep = 0; rep < reps; rep++) {
    double t0 = now();
    memcpy(x, emb + (size_t)(rep % V) * d, (size_t)d * 4);
    for (int l = 0; l < L; l++) {
      layer *a = &ly[l];
      rmsnorm(x, n, d);
      if (a->kind == 'P') {
        matvec(a->wq, n, q, d, d); matvec(a->wk, n, k, KV * dh, d); matvec(a->wv, n, v, KV * dh, d);
        int gsz = H / KV; const float r = 0.6f, a0 = 1.0f + r * r, a1 = 2.0f * r;
        for (int h = 0; h < H; h++) {
          const float *K = a->kc + (size_t)(h / gsz) * T * dh, *Vv = a->vc + (size_t)(h / gsz) * T * dh;
          const float *qh = q + h * dh; float qq = 0.f, umin = 1e30f, den = 0.f;
          for (int i = 0; i < dh; i++) qq += qh[i] * qh[i];
          float qi = 1.0f / sqrtf(qq + 1e-12f);
          for (int t = 0; t < T; t++) {
            float s = 0.f; const float *kt = K + (size_t)t * dh;
            for (int i = 0; i < dh; i++) s += qh[i] * kt[i];
            float u = a0 - a1 * (s * qi * 0.05f); /* keys are random, not unit: scale into range */
            sc[t] = u; if (u < umin) umin = u;
          }
          float *oh = att + h * dh; memset(oh, 0, (size_t)dh * 4);
          for (int t = 0; t < T; t++) {
            float w = umin / sc[t];
            w *= w;   /* (umin/u)^2 */
            den += w; const float *vt = Vv + (size_t)t * dh;
            for (int i = 0; i < dh; i++) oh[i] += w * vt[i];
          }
          for (int i = 0; i < dh; i++) oh[i] /= den;
        }
        matvec(a->wo, att, o, d, d);
      } else if (a->kind == 'G' || a->kind == 'S') {
        int Tc = a->kind == 'G' ? T : Wn;
        matvec(a->wq, n, q, d, d); matvec(a->wk, n, k, KV * dh, d); matvec(a->wv, n, v, KV * dh, d);
        int gsz = H / KV;
        for (int h = 0; h < H; h++) {
          const float *K = a->kc + (size_t)(h / gsz) * Tc * dh, *Vv = a->vc + (size_t)(h / gsz) * Tc * dh;
          const float *qh = q + h * dh; float mx = -1e30f, den = 0.f;
          for (int t = 0; t < Tc; t++) {
            float s = 0.f; const float *kt = K + (size_t)t * dh;
            for (int i = 0; i < dh; i++) s += qh[i] * kt[i];
            sc[t] = s; if (s > mx) mx = s;
          }
          float *oh = att + h * dh; memset(oh, 0, (size_t)dh * 4);
          for (int t = 0; t < Tc; t++) {
            float w = expf(sc[t] - mx); den += w; const float *vt = Vv + (size_t)t * dh;
            for (int i = 0; i < dh; i++) oh[i] += w * vt[i];
          }
          for (int i = 0; i < dh; i++) oh[i] /= den;
        }
        matvec(a->wo, att, o, d, d);
      } else if (a->kind == 'M') {
        matvec(a->wq, n, q, d, d); matvec(a->wk, n, k, d, d); matvec(a->wv, n, v, d, d);
        for (int h = 0; h < H; h++) {
          float *M = a->slots + (size_t)h * S * dh; const float *kh = k + h * dh, *vh = v + h * dh, *qh = q + h * dh;
          float *oh = att + h * dh; memset(oh, 0, (size_t)dh * 4);
          for (int s = 0; s < S; s++) {            /* gain from key match, slot update, readout */
            float *m = M + (size_t)s * dh, gk = 0.f, gq = 0.f;
            for (int i = 0; i < dh; i++) { gk += kh[i] * m[i]; gq += qh[i] * m[i]; }
            float gain = 1.0f / (1.0f + expf(-gk));
            for (int i = 0; i < dh; i++) { m[i] += gain * (vh[i] - m[i]) * 0.01f; oh[i] += gq * m[i]; }
          }
        }
        matvec(a->wo, att, o, d, d);
      } else { /* wedge */
        matvec(a->wz, n, z, R, d);
        double nz = 0, nv = 0, dot = 0;
        for (int i = 0; i < R; i++) { a->zsum[i] += z[i]; }
        for (int i = 0; i < R; i++) { double vi = a->zsum[i] / 64.0; nz += z[i] * z[i]; nv += vi * vi; dot += z[i] * vi; }
        int c = 0;
        for (int i = 0; i < R; i++)
          for (int j = i + 1; j < R; j++) pp[c++] = z[i] * (a->zsum[j] / 64.f) - z[j] * (a->zsum[i] / 64.f);
        float inv = 1.0f / (float)sqrt(nz * nv - dot * dot + 1e-12);
        for (int i = 0; i < P; i++) pp[i] *= inv;
        matvec(a->wp, pp, g, d, P);
        matvec(a->wc, z, q, d, R);
        for (int i = 0; i < d; i++) g[i] += q[i];
        matvec(a->wa, n, k, d, d); matvec(a->wb, g, v, d, d);
        for (int i = 0; i < d; i++) { float s = 1.0f / (1.0f + expf(-(k[i] + v[i]))); att[i] = s * n[i] + (1 - s) * g[i]; }
        matvec(a->wo, att, o, d, d);
      }
      for (int i = 0; i < d; i++) x[i] += o[i];
      rmsnorm(x, n, d);
      matvec(a->w1, n, h1, ff, d); matvec(a->w3, n, h3, ff, d);
      for (int i = 0; i < ff; i++) h1[i] = h1[i] / (1.0f + expf(-h1[i])) * h3[i];
      matvec(a->w2, h1, o, d, ff);
      for (int i = 0; i < d; i++) x[i] += o[i];
    }
    rmsnorm(x, n, d);
    matvec(head, n, logits, V, d);
    double dt = now() - t0;
    if (dt < best) best = dt;
  }
  printf("{\"pattern\":\"%s\",\"d\":%d,\"heads\":%d,\"kv\":%d,\"ff\":%d,\"T\":%d,\"mpk_slots\":%d,\"wedge_rank\":%d,"
         "\"window\":%d,\"weight_mib\":%.3f,\"state_mib\":%.3f,\"step_ms\":%.4f,\"tok_s\":%.1f,\"sink\":%g}\n",
         pat, d, H, KV, ff, T, S, R, Wn, bytes_w / 1048576.0, bytes_state / 1048576.0, best * 1e3, 1.0 / best,
         (double)logits[0]);
  return 0;
}
