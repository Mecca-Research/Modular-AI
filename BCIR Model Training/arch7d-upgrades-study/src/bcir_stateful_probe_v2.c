/*===- bcir_stateful_probe_v2.c - Output Boundary, FWP-Snapshot & ES/Search ---===
 * Pure ISO C11 (-std=c11 -O3 -ffp-contract=off -fno-math-errno), dynamic vocab
 * buffers, deterministic across threads, linking directly against BCIR ABI 6.
 *===---------------------------------------------------------------------------===*/
#include "bcir_stateful_probe_v2.h"
#include <math.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#if defined(__AVX2__)
#include <immintrin.h>
#endif

#define MHC_SK_ITERS 20
#define FWP_EP_MAGIC 0x4243495246575031ULL /* "BCIRFWP1" */
#define FWP_FW_MAGIC 0x4243495246575331ULL /* "BCIRFWS1" */

static inline uint64_t sp_splitmix64(uint64_t *state) {
  uint64_t z = (*state += 0x9E3779B97F4A7C15ULL);
  z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
  z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
  return z ^ (z >> 31);
}

static inline double sp_u01(uint64_t x) {
  return ((double)(x >> 11) + 0.5) * (1.0 / 9007199254740992.0);
}

static inline float sp_sigmoid_f(float x) {
  if (x >= 0.0f) {
    float z = expf(-x);
    return 1.0f / (1.0f + z);
  }
  float z = expf(x);
  return z / (1.0f + z);
}

static inline double sp_sigmoid_d(double x) {
  if (x >= 0.0) {
    double z = exp(-x);
    return 1.0 / (1.0 + z);
  }
  double z = exp(x);
  return z / (1.0 + z);
}

static void sp_rmsnorm(size_t n, const float *x, const float *g, double eps, float *y) {
  double ss = 0.0;
  for (size_t i = 0; i < n; ++i) ss += (double)x[i] * (double)x[i];
  double inv = 1.0 / sqrt(ss / (double)n + eps);
  for (size_t i = 0; i < n; ++i) y[i] = (float)((double)x[i] * inv * (double)g[i]);
}

static void sp_l2norm(size_t n, const float *x, float *y) {
  double ss = 1e-6;
  for (size_t i = 0; i < n; ++i) ss += (double)x[i] * (double)x[i];
  double inv = 1.0 / sqrt(ss);
  for (size_t i = 0; i < n; ++i) y[i] = (float)((double)x[i] * inv);
}

static void sp_matvec(size_t out_dim, size_t in_dim, const float *W, const float *x, float *y) {
  size_t r = 0;
  for (; r + 3u < out_dim; r += 4u) {
    const float *w0 = W + r * in_dim;
    const float *w1 = w0 + in_dim;
    const float *w2 = w1 + in_dim;
    const float *w3 = w2 + in_dim;
    float s0[8] = {0}, s1[8] = {0}, s2[8] = {0}, s3[8] = {0};
    size_t c = 0;
#if defined(__AVX2__)
    __m256 v0 = _mm256_setzero_ps();
    __m256 v1 = _mm256_setzero_ps();
    __m256 v2 = _mm256_setzero_ps();
    __m256 v3 = _mm256_setzero_ps();
    for (; c + 7u < in_dim; c += 8u) {
      __m256 vx = _mm256_loadu_ps(x + c);
      v0 = _mm256_add_ps(v0, _mm256_mul_ps(_mm256_loadu_ps(w0 + c), vx));
      v1 = _mm256_add_ps(v1, _mm256_mul_ps(_mm256_loadu_ps(w1 + c), vx));
      v2 = _mm256_add_ps(v2, _mm256_mul_ps(_mm256_loadu_ps(w2 + c), vx));
      v3 = _mm256_add_ps(v3, _mm256_mul_ps(_mm256_loadu_ps(w3 + c), vx));
    }
    _mm256_storeu_ps(s0, v0);
    _mm256_storeu_ps(s1, v1);
    _mm256_storeu_ps(s2, v2);
    _mm256_storeu_ps(s3, v3);
#else
    for (; c + 7u < in_dim; c += 8u) {
      for (size_t k = 0; k < 8u; ++k) {
        float xk = x[c + k];
        s0[k] += w0[c + k] * xk;
        s1[k] += w1[c + k] * xk;
        s2[k] += w2[c + k] * xk;
        s3[k] += w3[c + k] * xk;
      }
    }
#endif
    double a0 = (double)s0[0] + s0[1] + s0[2] + s0[3] + s0[4] + s0[5] + s0[6] + s0[7];
    double a1 = (double)s1[0] + s1[1] + s1[2] + s1[3] + s1[4] + s1[5] + s1[6] + s1[7];
    double a2 = (double)s2[0] + s2[1] + s2[2] + s2[3] + s2[4] + s2[5] + s2[6] + s2[7];
    double a3 = (double)s3[0] + s3[1] + s3[2] + s3[3] + s3[4] + s3[5] + s3[6] + s3[7];
    for (; c < in_dim; ++c) {
      double xc = (double)x[c];
      a0 += (double)w0[c] * xc;
      a1 += (double)w1[c] * xc;
      a2 += (double)w2[c] * xc;
      a3 += (double)w3[c] * xc;
    }
    y[r] = (float)a0;
    y[r + 1u] = (float)a1;
    y[r + 2u] = (float)a2;
    y[r + 3u] = (float)a3;
  }
  for (; r < out_dim; ++r) {
    const float *wr = W + r * in_dim;
    double acc = 0.0;
    for (size_t c = 0; c < in_dim; ++c) acc += (double)wr[c] * (double)x[c];
    y[r] = (float)acc;
  }
}

static void sp_mhc_sinkhorn(size_t C, const float *raw, double H[16]) {
  memset(H, 0, sizeof(double) * 16u);
  double mx = -1e30;
  for (size_t i = 0; i < C * C; ++i) {
    double v = (double)raw[i];
    if (v > mx) mx = v;
  }
  for (size_t i = 0; i < C * C; ++i) H[i] = exp((double)raw[i] - mx);
  for (int it = 0; it < MHC_SK_ITERS; ++it) {
    for (size_t r = 0; r < C; ++r) {
      double s = 0.0;
      for (size_t c = 0; c < C; ++c) s += H[r * C + c];
      double inv = 1.0 / (s > 1e-30 ? s : 1e-30);
      for (size_t c = 0; c < C; ++c) H[r * C + c] *= inv;
    }
    for (size_t c = 0; c < C; ++c) {
      double s = 0.0;
      for (size_t r = 0; r < C; ++r) s += H[r * C + c];
      double inv = 1.0 / (s > 1e-30 ? s : 1e-30);
      for (size_t r = 0; r < C; ++r) H[r * C + c] *= inv;
    }
  }
}

static void sp_apply_rope_vec(size_t pos, size_t n_heads, size_t hd, double rope_base, float *x) {
  size_t half = hd / 2u;
  for (size_t h = 0; h < n_heads; ++h) {
    float *xh = x + h * hd;
    for (size_t i = 0; i < half; ++i) {
      double freq = pow(rope_base, -2.0 * (double)i / (double)hd);
      double ang = (double)pos * freq;
      double c = cos(ang), s = sin(ang);
      double x0 = (double)xh[i], x1 = (double)xh[i + half];
      xh[i] = (float)(x0 * c - x1 * s);
      xh[i + half] = (float)(x0 * s + x1 * c);
    }
  }
}

typedef struct layer_offs {
  uint32_t mixer, use_rope;
  size_t norm1, canon_a;
  size_t wq, wk, wv, q_norm, k_norm, wo;
  size_t walpha, balpha, wbeta, bbeta;
  size_t wa1, wa2, ba_chan, we1, we2, be_chan, ww1, ww2, bw_chan, o_norm;
  size_t wq_c, wq_r, w_dkv, norm_kv, w_uk, w_uv, w_kr;
  size_t wg1, wg2, bg;
  size_t mhc_hres1, mhc_hpre1, mhc_hpost1, mhc_hres2, mhc_hpre2, mhc_hpost2;
  size_t norm2, canon_c, wgate, wup, wdown;
} layer_offs;

typedef struct layer_state {
  float *canon_a_hist;
  float *canon_c_hist;
  double *rec_S;
  double *rec_S_prev;
  float *k_cache;
  float *v_cache;
  float *kr_cache;
} layer_state;

struct bcir_stateful_ctx {
  bcir_ext_spec sp;
  uint32_t max_seq;
  uint32_t pos;
  size_t n_params;
  size_t mhc_c;
  size_t gate_rank;
  const float *W;
  size_t off_embed, off_final_norm, off_lm_head;
  layer_offs loff[BCIR_EXT_MAX_LAYERS];
  layer_state lst[BCIR_EXT_MAX_LAYERS];
  uint32_t *tok_hist;
  float *mhc_cur, *mhc_mid;
  float *x_in, *n1_raw, *n1, *x2, *n2_raw, *n2;
  float *q, *k, *v, *q_r, *k_r, *c_raw, *c_hat;
  float *g_mid, *g_val, *a_mid, *a_pre, *e_mid, *e_pre, *w_mid, *w_pre;
  float *alpha_buf, *erase_buf, *write_buf;
  float *ctx_raw, *ctx_buf, *mix_out;
  float *gate_buf, *up_buf, *hid_buf, *mlp_out, *x_final, *norm_final;
  double *scores, *kS_buf;
  float *gen_logits;
  double *sel_logits;
  uint8_t *sel_seen;
};

static int lookup_off(const bcir_ext_model *m, const char *name, size_t *out) {
  size_t cnt = bcir_ext_tensor_count(m);
  bcir_ext_tensor_info ti;
  for (size_t i = 0; i < cnt; ++i) {
    if (bcir_ext_tensor_info_at(m, i, &ti) != 0) return 0;
    if (strcmp(ti.name, name) == 0) {
      *out = ti.offset;
      return 1;
    }
  }
  return 0;
}

bcir_stateful_ctx *bcir_stateful_create(const bcir_ext_model *m,
                                        const bcir_ext_spec *spec,
                                        uint32_t max_seq) {
  if (!m || !spec || max_seq == 0u || spec->vocab == 0u || spec->layers > BCIR_EXT_MAX_LAYERS) return NULL;
  bcir_stateful_ctx *c = (bcir_stateful_ctx *)calloc(1u, sizeof(*c));
  if (!c) return NULL;
  c->sp = *spec;
  c->max_seq = max_seq;
  c->n_params = bcir_ext_param_count(m);
  c->W = bcir_ext_weights_ptr((bcir_ext_model *)m);
  c->mhc_c = (spec->mhc_streams > 1u) ? spec->mhc_streams : 1u;
  size_t d = spec->width, H = spec->heads, KH = spec->kvheads, dh = d / H;
  size_t kvd = KH * dh, ff = spec->ff, dc = spec->mla_dc ? spec->mla_dc : (d / 4u);
  size_t dr = spec->mla_dr ? spec->mla_dr : (dh / 2u);
  c->sp.mla_dc = (uint32_t)dc;
  c->sp.mla_dr = (uint32_t)dr;
  c->gate_rank = spec->gate_rank ? spec->gate_rank : (dh > 16u ? dh : 16u);

  if (!lookup_off(m, "embed", &c->off_embed) ||
      !lookup_off(m, "final_norm", &c->off_final_norm)) {
    bcir_stateful_destroy(c);
    return NULL;
  }
  if (spec->tied) c->off_lm_head = c->off_embed;
  else if (!lookup_off(m, "lm_head", &c->off_lm_head)) {
    bcir_stateful_destroy(c);
    return NULL;
  }

  char nm[48];
  for (uint32_t l = 0; l < spec->layers; ++l) {
    layer_offs *lo = &c->loff[l];
    layer_state *ls = &c->lst[l];
    lo->mixer = spec->layer_mixer[l];
    lo->use_rope = spec->layer_use_rope[l];
    snprintf(nm, sizeof(nm), "L%u.norm1", l); lookup_off(m, nm, &lo->norm1);
    if (spec->canon_mode >= BCIR_CANON_A) {
      snprintf(nm, sizeof(nm), "L%u.canon_a", l); lookup_off(m, nm, &lo->canon_a);
      ls->canon_a_hist = (float *)calloc(BCIR_EXT_CANON_K * d, sizeof(float));
    }
    if (lo->mixer == BCIR_MIXER_GQA || lo->mixer == BCIR_MIXER_SWA) {
      snprintf(nm, sizeof(nm), "L%u.wq", l); lookup_off(m, nm, &lo->wq);
      snprintf(nm, sizeof(nm), "L%u.wk", l); lookup_off(m, nm, &lo->wk);
      snprintf(nm, sizeof(nm), "L%u.wv", l); lookup_off(m, nm, &lo->wv);
      if (spec->qk_norm) {
        snprintf(nm, sizeof(nm), "L%u.q_norm", l); lookup_off(m, nm, &lo->q_norm);
        snprintf(nm, sizeof(nm), "L%u.k_norm", l); lookup_off(m, nm, &lo->k_norm);
      }
      snprintf(nm, sizeof(nm), "L%u.wo", l); lookup_off(m, nm, &lo->wo);
      ls->k_cache = (float *)calloc((size_t)max_seq * kvd, sizeof(float));
      ls->v_cache = (float *)calloc((size_t)max_seq * kvd, sizeof(float));
    } else if (lo->mixer == BCIR_MIXER_DELTANET) {
      snprintf(nm, sizeof(nm), "L%u.wq", l); lookup_off(m, nm, &lo->wq);
      snprintf(nm, sizeof(nm), "L%u.wk", l); lookup_off(m, nm, &lo->wk);
      snprintf(nm, sizeof(nm), "L%u.wv", l); lookup_off(m, nm, &lo->wv);
      snprintf(nm, sizeof(nm), "L%u.walpha", l); lookup_off(m, nm, &lo->walpha);
      snprintf(nm, sizeof(nm), "L%u.balpha", l); lookup_off(m, nm, &lo->balpha);
      snprintf(nm, sizeof(nm), "L%u.wbeta", l); lookup_off(m, nm, &lo->wbeta);
      snprintf(nm, sizeof(nm), "L%u.bbeta", l); lookup_off(m, nm, &lo->bbeta);
      snprintf(nm, sizeof(nm), "L%u.wo", l); lookup_off(m, nm, &lo->wo);
      ls->rec_S = (double *)calloc(H * dh * dh, sizeof(double));
      ls->rec_S_prev = (double *)calloc(H * dh * dh, sizeof(double));
    } else if (lo->mixer == BCIR_MIXER_KDA || lo->mixer == BCIR_MIXER_GDN2) {
      snprintf(nm, sizeof(nm), "L%u.wq", l); lookup_off(m, nm, &lo->wq);
      snprintf(nm, sizeof(nm), "L%u.wk", l); lookup_off(m, nm, &lo->wk);
      snprintf(nm, sizeof(nm), "L%u.wv", l); lookup_off(m, nm, &lo->wv);
      snprintf(nm, sizeof(nm), "L%u.wa1", l); lookup_off(m, nm, &lo->wa1);
      snprintf(nm, sizeof(nm), "L%u.wa2", l); lookup_off(m, nm, &lo->wa2);
      snprintf(nm, sizeof(nm), "L%u.ba_chan", l); lookup_off(m, nm, &lo->ba_chan);
      if (lo->mixer == BCIR_MIXER_KDA) {
        snprintf(nm, sizeof(nm), "L%u.wbeta", l); lookup_off(m, nm, &lo->wbeta);
        snprintf(nm, sizeof(nm), "L%u.bbeta", l); lookup_off(m, nm, &lo->bbeta);
      } else {
        snprintf(nm, sizeof(nm), "L%u.we1", l); lookup_off(m, nm, &lo->we1);
        snprintf(nm, sizeof(nm), "L%u.we2", l); lookup_off(m, nm, &lo->we2);
        snprintf(nm, sizeof(nm), "L%u.be_chan", l); lookup_off(m, nm, &lo->be_chan);
        snprintf(nm, sizeof(nm), "L%u.ww1", l); lookup_off(m, nm, &lo->ww1);
        snprintf(nm, sizeof(nm), "L%u.ww2", l); lookup_off(m, nm, &lo->ww2);
        snprintf(nm, sizeof(nm), "L%u.bw_chan", l); lookup_off(m, nm, &lo->bw_chan);
      }
      snprintf(nm, sizeof(nm), "L%u.o_norm", l); lookup_off(m, nm, &lo->o_norm);
      snprintf(nm, sizeof(nm), "L%u.wo", l); lookup_off(m, nm, &lo->wo);
      ls->rec_S = (double *)calloc(H * dh * dh, sizeof(double));
      ls->rec_S_prev = (double *)calloc(H * dh * dh, sizeof(double));
    } else if (lo->mixer == BCIR_MIXER_MLA) {
      snprintf(nm, sizeof(nm), "L%u.wq_c", l); lookup_off(m, nm, &lo->wq_c);
      if (spec->qk_norm) {
        snprintf(nm, sizeof(nm), "L%u.q_norm", l); lookup_off(m, nm, &lo->q_norm);
      }
      if (lo->use_rope) {
        snprintf(nm, sizeof(nm), "L%u.wq_r", l); lookup_off(m, nm, &lo->wq_r);
        snprintf(nm, sizeof(nm), "L%u.w_kr", l); lookup_off(m, nm, &lo->w_kr);
        ls->kr_cache = (float *)calloc((size_t)max_seq * dr, sizeof(float));
      }
      snprintf(nm, sizeof(nm), "L%u.w_dkv", l); lookup_off(m, nm, &lo->w_dkv);
      snprintf(nm, sizeof(nm), "L%u.norm_kv", l); lookup_off(m, nm, &lo->norm_kv);
      snprintf(nm, sizeof(nm), "L%u.w_uk", l); lookup_off(m, nm, &lo->w_uk);
      snprintf(nm, sizeof(nm), "L%u.w_uv", l); lookup_off(m, nm, &lo->w_uv);
      snprintf(nm, sizeof(nm), "L%u.wo", l); lookup_off(m, nm, &lo->wo);
      ls->k_cache = (float *)calloc((size_t)max_seq * d, sizeof(float));
      ls->v_cache = (float *)calloc((size_t)max_seq * d, sizeof(float));
    }
    if (spec->gate_mode == BCIR_GATE_G1_HEADWISE) {
      snprintf(nm, sizeof(nm), "L%u.wg1", l); lookup_off(m, nm, &lo->wg1);
      snprintf(nm, sizeof(nm), "L%u.bg", l); lookup_off(m, nm, &lo->bg);
    } else if (spec->gate_mode == BCIR_GATE_G1_LOWRANK) {
      snprintf(nm, sizeof(nm), "L%u.wg1", l); lookup_off(m, nm, &lo->wg1);
      snprintf(nm, sizeof(nm), "L%u.wg2", l); lookup_off(m, nm, &lo->wg2);
      snprintf(nm, sizeof(nm), "L%u.bg", l); lookup_off(m, nm, &lo->bg);
    }
    if (c->mhc_c > 1u) {
      snprintf(nm, sizeof(nm), "L%u.mhc_hres1", l); lookup_off(m, nm, &lo->mhc_hres1);
      snprintf(nm, sizeof(nm), "L%u.mhc_hpre1", l); lookup_off(m, nm, &lo->mhc_hpre1);
      snprintf(nm, sizeof(nm), "L%u.mhc_hpost1", l); lookup_off(m, nm, &lo->mhc_hpost1);
      snprintf(nm, sizeof(nm), "L%u.mhc_hres2", l); lookup_off(m, nm, &lo->mhc_hres2);
      snprintf(nm, sizeof(nm), "L%u.mhc_hpre2", l); lookup_off(m, nm, &lo->mhc_hpre2);
      snprintf(nm, sizeof(nm), "L%u.mhc_hpost2", l); lookup_off(m, nm, &lo->mhc_hpost2);
    }
    snprintf(nm, sizeof(nm), "L%u.norm2", l); lookup_off(m, nm, &lo->norm2);
    if (spec->canon_mode >= BCIR_CANON_AC) {
      snprintf(nm, sizeof(nm), "L%u.canon_c", l); lookup_off(m, nm, &lo->canon_c);
      ls->canon_c_hist = (float *)calloc(BCIR_EXT_CANON_K * d, sizeof(float));
    }
    snprintf(nm, sizeof(nm), "L%u.wgate", l); lookup_off(m, nm, &lo->wgate);
    snprintf(nm, sizeof(nm), "L%u.wup", l); lookup_off(m, nm, &lo->wup);
    snprintf(nm, sizeof(nm), "L%u.wdown", l); lookup_off(m, nm, &lo->wdown);
  }

  c->tok_hist = (uint32_t *)calloc(max_seq, sizeof(uint32_t));
  c->mhc_cur = (float *)calloc(c->mhc_c * d, sizeof(float));
  c->mhc_mid = (float *)calloc(c->mhc_c * d, sizeof(float));
  c->x_in = (float *)calloc(d, sizeof(float));
  c->n1_raw = (float *)calloc(d, sizeof(float));
  c->n1 = (float *)calloc(d, sizeof(float));
  c->x2 = (float *)calloc(d, sizeof(float));
  c->n2_raw = (float *)calloc(d, sizeof(float));
  c->n2 = (float *)calloc(d, sizeof(float));
  c->q = (float *)calloc(d, sizeof(float));
  c->k = (float *)calloc(d, sizeof(float));
  c->v = (float *)calloc(d, sizeof(float));
  c->q_r = (float *)calloc(H * dr + 1u, sizeof(float));
  c->k_r = (float *)calloc(dr + 1u, sizeof(float));
  c->c_raw = (float *)calloc(dc + 1u, sizeof(float));
  c->c_hat = (float *)calloc(dc + 1u, sizeof(float));
  c->g_mid = (float *)calloc(c->gate_rank + 1u, sizeof(float));
  c->g_val = (float *)calloc(d + 1u, sizeof(float));
  c->a_mid = (float *)calloc(c->gate_rank + 1u, sizeof(float));
  c->a_pre = (float *)calloc(d + 1u, sizeof(float));
  c->e_mid = (float *)calloc(c->gate_rank + 1u, sizeof(float));
  c->e_pre = (float *)calloc(d + 1u, sizeof(float));
  c->w_mid = (float *)calloc(c->gate_rank + 1u, sizeof(float));
  c->w_pre = (float *)calloc(d + 1u, sizeof(float));
  c->alpha_buf = (float *)calloc(d + 1u, sizeof(float));
  c->erase_buf = (float *)calloc(d + 1u, sizeof(float));
  c->write_buf = (float *)calloc(d + 1u, sizeof(float));
  c->ctx_raw = (float *)calloc(d, sizeof(float));
  c->ctx_buf = (float *)calloc(d, sizeof(float));
  c->mix_out = (float *)calloc(d, sizeof(float));
  c->gate_buf = (float *)calloc(ff, sizeof(float));
  c->up_buf = (float *)calloc(ff, sizeof(float));
  c->hid_buf = (float *)calloc(ff, sizeof(float));
  c->mlp_out = (float *)calloc(d, sizeof(float));
  c->x_final = (float *)calloc(d, sizeof(float));
  c->norm_final = (float *)calloc(d, sizeof(float));
  c->scores = (double *)calloc(max_seq, sizeof(double));
  c->kS_buf = (double *)calloc(dh, sizeof(double));
  c->gen_logits = (float *)calloc(spec->vocab, sizeof(float));
  c->sel_logits = (double *)calloc(spec->vocab, sizeof(double));
  c->sel_seen = (uint8_t *)calloc(spec->vocab, sizeof(uint8_t));
  if (!c->tok_hist || !c->gen_logits || !c->sel_logits || !c->sel_seen) {
    bcir_stateful_destroy(c);
    return NULL;
  }
  return c;
}

void bcir_stateful_destroy(bcir_stateful_ctx *c) {
  if (!c) return;
  for (uint32_t l = 0; l < c->sp.layers; ++l) {
    free(c->lst[l].canon_a_hist);
    free(c->lst[l].canon_c_hist);
    free(c->lst[l].rec_S);
    free(c->lst[l].rec_S_prev);
    free(c->lst[l].k_cache);
    free(c->lst[l].v_cache);
    free(c->lst[l].kr_cache);
  }
  free(c->tok_hist);
  free(c->mhc_cur); free(c->mhc_mid);
  free(c->x_in); free(c->n1_raw); free(c->n1);
  free(c->x2); free(c->n2_raw); free(c->n2);
  free(c->q); free(c->k); free(c->v);
  free(c->q_r); free(c->k_r); free(c->c_raw); free(c->c_hat);
  free(c->g_mid); free(c->g_val);
  free(c->a_mid); free(c->a_pre); free(c->e_mid); free(c->e_pre);
  free(c->w_mid); free(c->w_pre);
  free(c->alpha_buf); free(c->erase_buf); free(c->write_buf);
  free(c->ctx_raw); free(c->ctx_buf); free(c->mix_out);
  free(c->gate_buf); free(c->up_buf); free(c->hid_buf);
  free(c->mlp_out); free(c->x_final); free(c->norm_final);
  free(c->scores); free(c->kS_buf);
  free(c->gen_logits); free(c->sel_logits); free(c->sel_seen);
  free(c);
}

void bcir_stateful_reset(bcir_stateful_ctx *c) {
  if (!c) return;
  c->pos = 0u;
  size_t d = c->sp.width, H = c->sp.heads, dh = d / H;
  for (uint32_t l = 0; l < c->sp.layers; ++l) {
    layer_state *ls = &c->lst[l];
    if (ls->canon_a_hist) memset(ls->canon_a_hist, 0, BCIR_EXT_CANON_K * d * sizeof(float));
    if (ls->canon_c_hist) memset(ls->canon_c_hist, 0, BCIR_EXT_CANON_K * d * sizeof(float));
    if (ls->rec_S) memset(ls->rec_S, 0, H * dh * dh * sizeof(double));
    if (ls->rec_S_prev) memset(ls->rec_S_prev, 0, H * dh * dh * sizeof(double));
  }
}

void bcir_stateful_sync_weights(bcir_stateful_ctx *c, const bcir_ext_model *m) {
  if (!c || !m) return;
  c->W = bcir_ext_weights_ptr((bcir_ext_model *)m);
}

uint32_t bcir_stateful_pos(const bcir_stateful_ctx *c) {
  return c ? c->pos : 0u;
}

static int detect_recent_echo(const uint32_t *hist, uint32_t pos, uint32_t ng, uint32_t win) {
  if (ng < 2u || pos + 1u < ng * 2u) return 0;
  uint32_t start = (pos > win) ? (pos - win) : 0u;
  uint32_t cur_s = pos + 1u - ng;
  for (uint32_t j = start; j + ng <= cur_s; ++j) {
    int match = 1;
    for (uint32_t k = 0; k < ng; ++k) {
      if (hist[j + k] != hist[cur_s + k]) { match = 0; break; }
    }
    if (match) return 1;
  }
  return 0;
}

static void canon_step(size_t d, uint32_t pos, const float *x, const float *w, float *hist, float *y) {
  uint32_t slot = pos % BCIR_EXT_CANON_K;
  memcpy(hist + (size_t)slot * d, x, d * sizeof(float));
  uint32_t kmax = (pos + 1u < BCIR_EXT_CANON_K) ? (pos + 1u) : BCIR_EXT_CANON_K;
  for (size_t j = 0; j < d; ++j) {
    double acc = (double)x[j];
    for (uint32_t k = 0; k < kmax; ++k) {
      uint32_t pslot = (pos - k) % BCIR_EXT_CANON_K;
      acc += (double)w[(size_t)k * d + j] * (double)hist[(size_t)pslot * d + j];
    }
    y[j] = (float)acc;
  }
}

int bcir_stateful_step(bcir_stateful_ctx *c,
                       uint32_t token_id,
                       int in_generation,
                       const bcir_ssp_config *ssp,
                       float *out_logits,
                       bcir_probe_step_out *probe) {
  if (!c || token_id >= c->sp.vocab || c->pos >= c->max_seq) return 1;
  const uint32_t pos = c->pos;
  c->tok_hist[pos] = token_id;

  const size_t d = c->sp.width, H = c->sp.heads, KH = c->sp.kvheads, dh = d / H;
  const size_t kvd = KH * dh, ff = c->sp.ff, V = c->sp.vocab;
  const size_t dc = c->sp.mla_dc, dr = c->sp.mla_dr, rg = c->gate_rank, mC = c->mhc_c;
  const double eps = c->sp.rms_eps;
  const float *W = c->W;

  int echo_active = 0;
  int apply_ssp = 0;
  if (ssp && in_generation) {
    uint32_t ng = ssp->echo_ngram ? ssp->echo_ngram : 4u;
    uint32_t ew = ssp->echo_window ? ssp->echo_window : 48u;
    echo_active = detect_recent_echo(c->tok_hist, pos, ng, ew);
    apply_ssp = ssp->adaptive_echo_only ? echo_active : 1;
  }

  const float *erow = W + c->off_embed + (size_t)token_id * d;
  if (mC > 1u) {
    for (size_t s = 0; s < mC; ++s) memcpy(c->mhc_cur + s * d, erow, d * sizeof(float));
  } else {
    memcpy(c->x_in, erow, d * sizeof(float));
  }

  for (uint32_t l = 0; l < c->sp.layers; ++l) {
    const layer_offs *lo = &c->loff[l];
    layer_state *ls = &c->lst[l];
    double hres1[16], hpre1[4], hpost1[4], hres2[16], hpre2[4], hpost2[4];

    if (mC > 1u) {
      sp_mhc_sinkhorn(mC, W + lo->mhc_hres1, hres1);
      for (size_t s = 0; s < mC; ++s) {
        hpre1[s] = sp_sigmoid_d((double)W[lo->mhc_hpre1 + s]);
        hpost1[s] = 2.0 * sp_sigmoid_d((double)W[lo->mhc_hpost1 + s]);
      }
      for (size_t j = 0; j < d; ++j) {
        double acc = 0.0;
        for (size_t s = 0; s < mC; ++s) acc += hpre1[s] * (double)c->mhc_cur[s * d + j];
        c->x_in[j] = (float)acc;
      }
    }

    sp_rmsnorm(d, c->x_in, W + lo->norm1, eps, c->n1_raw);
    if (c->sp.canon_mode >= BCIR_CANON_A) {
      canon_step(d, pos, c->n1_raw, W + lo->canon_a, ls->canon_a_hist, c->n1);
    } else {
      memcpy(c->n1, c->n1_raw, d * sizeof(float));
    }

    if (lo->mixer == BCIR_MIXER_GQA || lo->mixer == BCIR_MIXER_SWA) {
      sp_matvec(d, d, W + lo->wq, c->n1, c->q);
      sp_matvec(kvd, d, W + lo->wk, c->n1, c->k);
      sp_matvec(kvd, d, W + lo->wv, c->n1, c->v);
      if (c->sp.qk_norm) {
        for (size_t h = 0; h < H; ++h)
          sp_rmsnorm(dh, c->q + h * dh, W + lo->q_norm, eps, c->q + h * dh);
        for (size_t h = 0; h < KH; ++h)
          sp_rmsnorm(dh, c->k + h * dh, W + lo->k_norm, eps, c->k + h * dh);
      }
      if (lo->use_rope) {
        sp_apply_rope_vec(pos, H, dh, c->sp.rope_base, c->q);
        sp_apply_rope_vec(pos, KH, dh, c->sp.rope_base, c->k);
      }
      memcpy(ls->k_cache + (size_t)pos * kvd, c->k, kvd * sizeof(float));
      memcpy(ls->v_cache + (size_t)pos * kvd, c->v, kvd * sizeof(float));

      uint32_t j0 = 0u;
      if (lo->mixer == BCIR_MIXER_SWA && pos + 1u > c->sp.swa_window)
        j0 = pos + 1u - c->sp.swa_window;
      double scale = 1.0 / sqrt((double)dh);
      size_t ratio = H / KH;
      for (size_t h = 0; h < H; ++h) {
        size_t kh = h / ratio;
        const float *qh = c->q + h * dh;
        double mx = -1e30;
        for (uint32_t j = j0; j <= pos; ++j) {
          const float *kj = ls->k_cache + (size_t)j * kvd + kh * dh;
          double s = 0.0;
          for (size_t a = 0; a < dh; ++a) s += (double)qh[a] * (double)kj[a];
          s *= scale;
          if (apply_ssp && ssp->mla_repeat_logit_bias != 0.0f && j < pos && c->tok_hist[j] == token_id) {
            s += (double)ssp->mla_repeat_logit_bias;
          }
          c->scores[j] = s;
          if (s > mx) mx = s;
        }
        double sum = 0.0;
        for (uint32_t j = j0; j <= pos; ++j) { c->scores[j] = exp(c->scores[j] - mx); sum += c->scores[j]; }
        double inv = 1.0 / sum;
        double rep_mass = 0.0, ent = 0.0;
        for (uint32_t j = j0; j <= pos; ++j) {
          double p = c->scores[j] * inv;
          c->scores[j] = p;
          if (p > 1e-12) ent -= p * log(p);
          if (j < pos && c->tok_hist[j] == token_id) rep_mass += p;
        }
        if (probe) {
          if (probe->attn_repeat) probe->attn_repeat[l * H + h] = (float)rep_mass;
          if (probe->attn_entropy) probe->attn_entropy[l * H + h] = (float)ent;
        }
        float *yh = c->ctx_raw + h * dh;
        for (size_t a = 0; a < dh; ++a) {
          double acc = 0.0;
          for (uint32_t j = j0; j <= pos; ++j)
            acc += c->scores[j] * (double)ls->v_cache[(size_t)j * kvd + kh * dh + a];
          yh[a] = (float)acc;
        }
      }
    } else if (lo->mixer == BCIR_MIXER_DELTANET) {
      sp_matvec(d, d, W + lo->wq, c->n1, c->q);
      sp_matvec(d, d, W + lo->wk, c->n1, c->k);
      sp_matvec(d, d, W + lo->wv, c->n1, c->v);
      for (size_t h = 0; h < H; ++h) {
        sp_l2norm(dh, c->q + h * dh, c->q + h * dh);
        sp_l2norm(dh, c->k + h * dh, c->k + h * dh);
      }
      sp_matvec(H, d, W + lo->walpha, c->n1, c->a_pre);
      sp_matvec(H, d, W + lo->wbeta, c->n1, c->e_pre);
      const float *ba = W + lo->balpha, *bb = W + lo->bbeta;
      float ashift = apply_ssp ? ssp->gdn_alpha_shift : 0.0f;
      float eshift = apply_ssp ? ssp->gdn_erase_shift : 0.0f;
      double damp = (apply_ssp && echo_active && ssp->state_echo_damp > 0.0f)
                        ? (1.0 - (double)ssp->state_echo_damp) : 1.0;
      for (size_t h = 0; h < H; ++h) {
        double al = (double)sp_sigmoid_f(c->a_pre[h] + ba[h] + ashift);
        double be = (double)sp_sigmoid_f(c->e_pre[h] + bb[h] + eshift);
        double *S = ls->rec_S + h * dh * dh;
        double *Sp = ls->rec_S_prev + h * dh * dh;
        memcpy(Sp, S, dh * dh * sizeof(double));
        const float *qh = c->q + h * dh, *kh = c->k + h * dh, *vh = c->v + h * dh;
        for (size_t j = 0; j < dh; ++j) {
          double acc = 0.0;
          for (size_t a = 0; a < dh; ++a) acc += (double)kh[a] * (al * damp * S[a * dh + j]);
          c->kS_buf[j] = acc;
        }
        double sn = 0.0, spn = 0.0, dot = 0.0;
        for (size_t a = 0; a < dh; ++a) {
          for (size_t j = 0; j < dh; ++j) {
            double nv = al * damp * S[a * dh + j] + be * (double)kh[a] * ((double)vh[j] - c->kS_buf[j]);
            S[a * dh + j] = nv;
            sn += nv * nv; spn += Sp[a * dh + j] * Sp[a * dh + j]; dot += nv * Sp[a * dh + j];
          }
        }
        if (probe) {
          if (probe->state_norm) probe->state_norm[l * H + h] = (float)sqrt(sn);
          if (probe->state_cos_echo)
            probe->state_cos_echo[l * H + h] = (float)((sn > 1e-18 && spn > 1e-18) ? (dot / sqrt(sn * spn)) : 0.0);
        }
        float *yh = c->ctx_raw + h * dh;
        for (size_t j = 0; j < dh; ++j) {
          double acc = 0.0;
          for (size_t a = 0; a < dh; ++a) acc += (double)qh[a] * S[a * dh + j];
          yh[j] = (float)acc;
        }
      }
    } else if (lo->mixer == BCIR_MIXER_KDA || lo->mixer == BCIR_MIXER_GDN2) {
      int is_g2 = (lo->mixer == BCIR_MIXER_GDN2);
      sp_matvec(d, d, W + lo->wq, c->n1, c->q);
      sp_matvec(d, d, W + lo->wk, c->n1, c->k);
      sp_matvec(d, d, W + lo->wv, c->n1, c->v);
      for (size_t h = 0; h < H; ++h) {
        sp_l2norm(dh, c->q + h * dh, c->q + h * dh);
        sp_l2norm(dh, c->k + h * dh, c->k + h * dh);
      }
      sp_matvec(rg, d, W + lo->wa1, c->n1, c->a_mid);
      sp_matvec(d, rg, W + lo->wa2, c->a_mid, c->a_pre);
      float ashift = apply_ssp ? ssp->gdn_alpha_shift : 0.0f;
      float eshift = apply_ssp ? ssp->gdn_erase_shift : 0.0f;
      float wshift = apply_ssp ? ssp->gdn_write_shift : 0.0f;
      const float *bac = W + lo->ba_chan;
      for (size_t j = 0; j < d; ++j) c->alpha_buf[j] = sp_sigmoid_f(c->a_pre[j] + bac[j] + ashift);
      if (is_g2) {
        sp_matvec(rg, d, W + lo->we1, c->n1, c->e_mid);
        sp_matvec(d, rg, W + lo->we2, c->e_mid, c->e_pre);
        const float *bec = W + lo->be_chan;
        for (size_t j = 0; j < d; ++j) c->erase_buf[j] = sp_sigmoid_f(c->e_pre[j] + bec[j] + eshift);
        sp_matvec(rg, d, W + lo->ww1, c->n1, c->w_mid);
        sp_matvec(d, rg, W + lo->ww2, c->w_mid, c->w_pre);
        const float *bwc = W + lo->bw_chan;
        for (size_t j = 0; j < d; ++j) c->write_buf[j] = sp_sigmoid_f(c->w_pre[j] + bwc[j] + wshift);
      } else {
        sp_matvec(H, d, W + lo->wbeta, c->n1, c->e_pre);
        const float *bb = W + lo->bbeta;
        for (size_t h = 0; h < H; ++h) c->erase_buf[h] = sp_sigmoid_f(c->e_pre[h] + bb[h] + eshift);
      }
      if (probe) {
        if (probe->gdn_alpha) memcpy(probe->gdn_alpha + l * d, c->alpha_buf, d * sizeof(float));
        if (probe->gdn_erase && is_g2) memcpy(probe->gdn_erase + l * d, c->erase_buf, d * sizeof(float));
        if (probe->gdn_write && is_g2) memcpy(probe->gdn_write + l * d, c->write_buf, d * sizeof(float));
      }
      double damp = (apply_ssp && echo_active && ssp->state_echo_damp > 0.0f)
                        ? (1.0 - (double)ssp->state_echo_damp) : 1.0;
      for (size_t h = 0; h < H; ++h) {
        double *S = ls->rec_S + h * dh * dh;
        double *Sp = ls->rec_S_prev + h * dh * dh;
        memcpy(Sp, S, dh * dh * sizeof(double));
        const float *qh = c->q + h * dh, *kh = c->k + h * dh, *vh = c->v + h * dh;
        const float *alh = c->alpha_buf + h * dh;
        const float *erh = is_g2 ? (c->erase_buf + h * dh) : NULL;
        const float *wrh = is_g2 ? (c->write_buf + h * dh) : NULL;
        double bt_s = is_g2 ? 0.0 : (double)c->erase_buf[h];
        for (size_t j = 0; j < dh; ++j) {
          double acc = 0.0;
          for (size_t a = 0; a < dh; ++a) {
            double ba = is_g2 ? (double)erh[a] : bt_s;
            acc += ba * (double)kh[a] * ((double)alh[a] * damp) * S[a * dh + j];
          }
          c->kS_buf[j] = acc;
        }
        double sn = 0.0, spn = 0.0, dot = 0.0;
        for (size_t a = 0; a < dh; ++a) {
          double ala = (double)alh[a] * damp, ka = (double)kh[a];
          for (size_t j = 0; j < dh; ++j) {
            double wd = is_g2 ? (double)wrh[j] : bt_s;
            double nv = ala * S[a * dh + j] - ka * c->kS_buf[j] + ka * wd * (double)vh[j];
            S[a * dh + j] = nv;
            sn += nv * nv; spn += Sp[a * dh + j] * Sp[a * dh + j]; dot += nv * Sp[a * dh + j];
          }
        }
        if (probe) {
          if (probe->state_norm) probe->state_norm[l * H + h] = (float)sqrt(sn);
          if (probe->state_cos_echo)
            probe->state_cos_echo[l * H + h] = (float)((sn > 1e-18 && spn > 1e-18) ? (dot / sqrt(sn * spn)) : 0.0);
        }
        float *yh = c->ctx_raw + h * dh;
        for (size_t j = 0; j < dh; ++j) {
          double acc = 0.0;
          for (size_t a = 0; a < dh; ++a) acc += (double)qh[a] * S[a * dh + j];
          yh[j] = (float)acc;
        }
        sp_rmsnorm(dh, yh, W + lo->o_norm, eps, yh);
      }
    } else if (lo->mixer == BCIR_MIXER_MLA) {
      sp_matvec(d, d, W + lo->wq_c, c->n1, c->q);
      if (c->sp.qk_norm) {
        for (size_t h = 0; h < H; ++h)
          sp_rmsnorm(dh, c->q + h * dh, W + lo->q_norm, eps, c->q + h * dh);
      }
      sp_matvec(dc, d, W + lo->w_dkv, c->n1, c->c_raw);
      sp_rmsnorm(dc, c->c_raw, W + lo->norm_kv, eps, c->c_hat);
      sp_matvec(d, dc, W + lo->w_uk, c->c_hat, c->k);
      sp_matvec(d, dc, W + lo->w_uv, c->c_hat, c->v);
      memcpy(ls->k_cache + (size_t)pos * d, c->k, d * sizeof(float));
      memcpy(ls->v_cache + (size_t)pos * d, c->v, d * sizeof(float));
      if (lo->use_rope) {
        sp_matvec(H * dr, d, W + lo->wq_r, c->n1, c->q_r);
        sp_matvec(dr, d, W + lo->w_kr, c->n1, c->k_r);
        sp_apply_rope_vec(pos, H, dr, c->sp.rope_base, c->q_r);
        sp_apply_rope_vec(pos, 1u, dr, c->sp.rope_base, c->k_r);
        memcpy(ls->kr_cache + (size_t)pos * dr, c->k_r, dr * sizeof(float));
      }
      double scale = 1.0 / sqrt((double)(dh + (lo->use_rope ? dr : 0u)));
      for (size_t h = 0; h < H; ++h) {
        const float *qh = c->q + h * dh;
        const float *qrh = lo->use_rope ? (c->q_r + h * dr) : NULL;
        double mx = -1e30;
        for (uint32_t j = 0; j <= pos; ++j) {
          const float *kj = ls->k_cache + (size_t)j * d + h * dh;
          double s = 0.0;
          for (size_t a = 0; a < dh; ++a) s += (double)qh[a] * (double)kj[a];
          if (lo->use_rope) {
            const float *krj = ls->kr_cache + (size_t)j * dr;
            for (size_t a = 0; a < dr; ++a) s += (double)qrh[a] * (double)krj[a];
          }
          s *= scale;
          if (apply_ssp && ssp->mla_repeat_logit_bias != 0.0f && j < pos && c->tok_hist[j] == token_id) {
            s += (double)ssp->mla_repeat_logit_bias;
          }
          c->scores[j] = s;
          if (s > mx) mx = s;
        }
        double sum = 0.0;
        for (uint32_t j = 0; j <= pos; ++j) { c->scores[j] = exp(c->scores[j] - mx); sum += c->scores[j]; }
        double inv = 1.0 / sum;
        double rep_mass = 0.0, ent = 0.0;
        for (uint32_t j = 0; j <= pos; ++j) {
          double p = c->scores[j] * inv;
          c->scores[j] = p;
          if (p > 1e-12) ent -= p * log(p);
          if (j < pos && c->tok_hist[j] == token_id) rep_mass += p;
        }
        if (probe) {
          if (probe->attn_repeat) probe->attn_repeat[l * H + h] = (float)rep_mass;
          if (probe->attn_entropy) probe->attn_entropy[l * H + h] = (float)ent;
        }
        float *yh = c->ctx_raw + h * dh;
        for (size_t a = 0; a < dh; ++a) {
          double acc = 0.0;
          for (uint32_t j = 0; j <= pos; ++j)
            acc += c->scores[j] * (double)ls->v_cache[(size_t)j * d + h * dh + a];
          yh[a] = (float)acc;
        }
      }
    }

    if (c->sp.gate_mode == BCIR_GATE_G1_HEADWISE) {
      sp_matvec(H, d, W + lo->wg1, c->n1, c->g_val);
      const float *bg = W + lo->bg;
      for (size_t h = 0; h < H; ++h) {
        float extra = (apply_ssp && ssp->enable_g1_bias && l + 1u == c->sp.layers && h < BCIR_PROBE_MAX_HEADS)
                          ? ssp->g1_head_bias[h] : 0.0f;
        float gv = sp_sigmoid_f(c->g_val[h] + bg[h] + extra);
        if (probe && probe->g1_gates) probe->g1_gates[l * H + h] = gv;
        for (size_t k = 0; k < dh; ++k) c->ctx_buf[h * dh + k] = c->ctx_raw[h * dh + k] * gv;
      }
    } else if (c->sp.gate_mode == BCIR_GATE_G1_LOWRANK) {
      sp_matvec(rg, d, W + lo->wg1, c->n1, c->g_mid);
      sp_matvec(d, rg, W + lo->wg2, c->g_mid, c->g_val);
      const float *bg = W + lo->bg;
      for (size_t j = 0; j < d; ++j) {
        float gv = sp_sigmoid_f(c->g_val[j] + bg[j]);
        c->ctx_buf[j] = c->ctx_raw[j] * gv;
      }
    } else {
      memcpy(c->ctx_buf, c->ctx_raw, d * sizeof(float));
    }

    sp_matvec(d, d, W + lo->wo, c->ctx_buf, c->mix_out);
    if (mC > 1u) {
      sp_mhc_sinkhorn(mC, W + lo->mhc_hres2, hres2);
      for (size_t s = 0; s < mC; ++s) {
        hpre2[s] = sp_sigmoid_d((double)W[lo->mhc_hpre2 + s]);
        hpost2[s] = 2.0 * sp_sigmoid_d((double)W[lo->mhc_hpost2 + s]);
      }
      for (size_t r = 0; r < mC; ++r) {
        for (size_t j = 0; j < d; ++j) {
          double acc = hpost1[r] * (double)c->mix_out[j];
          for (size_t s = 0; s < mC; ++s) acc += hres1[r * mC + s] * (double)c->mhc_cur[s * d + j];
          c->mhc_mid[r * d + j] = (float)acc;
        }
      }
      for (size_t j = 0; j < d; ++j) {
        double acc = 0.0;
        for (size_t s = 0; s < mC; ++s) acc += hpre2[s] * (double)c->mhc_mid[s * d + j];
        c->x2[j] = (float)acc;
      }
    } else {
      for (size_t j = 0; j < d; ++j) c->x2[j] = c->x_in[j] + c->mix_out[j];
    }

    sp_rmsnorm(d, c->x2, W + lo->norm2, eps, c->n2_raw);
    if (c->sp.canon_mode >= BCIR_CANON_AC) {
      canon_step(d, pos, c->n2_raw, W + lo->canon_c, ls->canon_c_hist, c->n2);
    } else {
      memcpy(c->n2, c->n2_raw, d * sizeof(float));
    }
    sp_matvec(ff, d, W + lo->wgate, c->n2, c->gate_buf);
    sp_matvec(ff, d, W + lo->wup, c->n2, c->up_buf);
    for (size_t j = 0; j < ff; ++j) {
      float g = c->gate_buf[j];
      c->hid_buf[j] = (g * sp_sigmoid_f(g)) * c->up_buf[j];
    }
    if (probe && probe->mlp_hidden) memcpy(probe->mlp_hidden + l * ff, c->hid_buf, ff * sizeof(float));
    sp_matvec(d, ff, W + lo->wdown, c->hid_buf, c->mlp_out);

    if (mC > 1u) {
      for (size_t r = 0; r < mC; ++r) {
        for (size_t j = 0; j < d; ++j) {
          double acc = hpost2[r] * (double)c->mlp_out[j];
          for (size_t s = 0; s < mC; ++s) acc += hres2[r * mC + s] * (double)c->mhc_mid[s * d + j];
          c->mhc_cur[r * d + j] = (float)acc;
        }
      }
      if (probe && probe->resid_post_mlp) {
        double inv_c = 1.0 / (double)mC;
        for (size_t j = 0; j < d; ++j) {
          double acc = 0.0;
          for (size_t s = 0; s < mC; ++s) acc += (double)c->mhc_cur[s * d + j];
          probe->resid_post_mlp[l * d + j] = (float)(acc * inv_c);
        }
      }
    } else {
      for (size_t j = 0; j < d; ++j) c->x_in[j] = c->x2[j] + c->mlp_out[j];
      if (probe && probe->resid_post_mlp) memcpy(probe->resid_post_mlp + l * d, c->x_in, d * sizeof(float));
    }
  }

  if (mC > 1u) {
    double inv_c = 1.0 / (double)mC;
    for (size_t j = 0; j < d; ++j) {
      double acc = 0.0;
      for (size_t s = 0; s < mC; ++s) acc += (double)c->mhc_cur[s * d + j];
      c->x_final[j] = (float)(acc * inv_c);
    }
  } else {
    memcpy(c->x_final, c->x_in, d * sizeof(float));
  }
  sp_rmsnorm(d, c->x_final, W + c->off_final_norm, eps, c->norm_final);

  /* Upgrade 2: Output-boundary final_norm gain scaling */
  int apply_boundary = (ssp != NULL) && (in_generation || ssp->ctrl_apply_always);
  if (apply_boundary && ssp->final_norm_gain > 0.0f && ssp->final_norm_gain != 1.0f) {
    float g = ssp->final_norm_gain;
    for (size_t j = 0; j < d; ++j) c->norm_final[j] *= g;
  }

  sp_matvec(V, d, W + c->off_lm_head, c->norm_final, out_logits);

  /* Upgrade 2: Sparse control-token output logit bias */
  if (apply_boundary && ssp->n_ctrl_biases > 0u) {
    uint32_t nb = ssp->n_ctrl_biases < BCIR_PROBE_MAX_CTRL_BIAS ? ssp->n_ctrl_biases : BCIR_PROBE_MAX_CTRL_BIAS;
    for (uint32_t bi = 0; bi < nb; ++bi) {
      uint32_t tid = ssp->ctrl_tok_ids[bi];
      if (tid < V) out_logits[tid] += ssp->ctrl_tok_bias[bi];
    }
  }

  c->pos = pos + 1u;
  return 0;
}

static uint32_t select_next_token(const float *raw_logits,
                                  size_t V,
                                  double *logits,
                                  uint8_t *seen,
                                  const uint32_t *hist,
                                  uint32_t hist_len,
                                  const bcir_ssp_config *ssp,
                                  float *out_ent,
                                  uint8_t *out_echo) {
  for (size_t v = 0; v < V; ++v) logits[v] = (double)raw_logits[v];

  if (ssp) {
    uint32_t w = ssp->rep_window ? ssp->rep_window : 32u;
    uint32_t start = (hist_len > w) ? (hist_len - w) : 0u;
    if (ssp->rep_penalty > 1.0f || ssp->presence_penalty > 0.0f) {
      memset(seen, 0, V);
      for (uint32_t i = start; i < hist_len; ++i) {
        if (hist[i] < V) seen[hist[i]] = 1u;
      }
      for (size_t v = 0; v < V; ++v) {
        if (!seen[v]) continue;
        if (ssp->rep_penalty > 1.0f) {
          if (logits[v] > 0.0) logits[v] /= (double)ssp->rep_penalty;
          else logits[v] *= (double)ssp->rep_penalty;
        }
        if (ssp->presence_penalty > 0.0f) logits[v] -= (double)ssp->presence_penalty;
      }
    }
    if (ssp->ngram_block_penalty > 0.0f) {
      uint32_t ng = ssp->echo_ngram ? ssp->echo_ngram : 4u;
      if (ng >= 2u && hist_len >= ng) {
        uint32_t ew = ssp->echo_window ? ssp->echo_window : 64u;
        uint32_t es = (hist_len > ew) ? (hist_len - ew) : 0u;
        uint32_t tail = hist_len - (ng - 1u);
        for (uint32_t j = es; j + ng <= hist_len; ++j) {
          int match = 1;
          for (uint32_t k = 0; k + 1u < ng; ++k) {
            if (hist[j + k] != hist[tail + k]) { match = 0; break; }
          }
          if (match) {
            uint32_t banned = hist[j + ng - 1u];
            if (banned < V) logits[banned] -= (double)ssp->ngram_block_penalty;
          }
        }
      }
    }
  }

  double mx = -1e30;
  uint32_t best = 0u;
  for (size_t v = 0; v < V; ++v) {
    if (logits[v] > mx) { mx = logits[v]; best = (uint32_t)v; }
  }
  if (out_ent) {
    double s = 0.0, ent = 0.0;
    for (size_t v = 0; v < V; ++v) s += exp(logits[v] - mx);
    for (size_t v = 0; v < V; ++v) {
      double p = exp(logits[v] - mx) / s;
      if (p > 1e-12) ent -= p * log(p);
    }
    *out_ent = (float)ent;
  }
  if (out_echo) {
    uint32_t ng = (ssp && ssp->echo_ngram) ? ssp->echo_ngram : 4u;
    uint32_t ew = (ssp && ssp->echo_window) ? ssp->echo_window : 48u;
    int found = 0;
    if (ng >= 2u && hist_len >= ng) {
      uint32_t es = (hist_len > ew) ? (hist_len - ew) : 0u;
      uint32_t tail = hist_len - (ng - 1u);
      for (uint32_t j = es; j + ng <= hist_len; ++j) {
        int match = (hist[j + ng - 1u] == best);
        for (uint32_t k = 0; match && k + 1u < ng; ++k) {
          if (hist[j + k] != hist[tail + k]) match = 0;
        }
        if (match) { found = 1; break; }
      }
    }
    *out_echo = (uint8_t)found;
  }
  return best;
}

static bcir_stateful_ctx *bcir_stateful_clone(const bcir_stateful_ctx *src) {
  bcir_stateful_ctx *c = (bcir_stateful_ctx *)calloc(1u, sizeof(*c));
  if (!c) return NULL;
  c->sp = src->sp;
  c->max_seq = src->max_seq;
  c->n_params = src->n_params;
  c->mhc_c = src->mhc_c;
  c->gate_rank = src->gate_rank;
  c->W = src->W;
  c->off_embed = src->off_embed;
  c->off_final_norm = src->off_final_norm;
  c->off_lm_head = src->off_lm_head;
  memcpy(c->loff, src->loff, sizeof(c->loff));

  size_t d = c->sp.width, H = c->sp.heads, KH = c->sp.kvheads, dh = d / H;
  size_t kvd = KH * dh, ff = c->sp.ff, dc = c->sp.mla_dc, dr = c->sp.mla_dr;
  uint32_t max_seq = c->max_seq;
  for (uint32_t l = 0; l < c->sp.layers; ++l) {
    const layer_offs *lo = &c->loff[l];
    layer_state *ls = &c->lst[l];
    if (c->sp.canon_mode >= BCIR_CANON_A) ls->canon_a_hist = (float *)calloc(BCIR_EXT_CANON_K * d, sizeof(float));
    if (c->sp.canon_mode >= BCIR_CANON_AC) ls->canon_c_hist = (float *)calloc(BCIR_EXT_CANON_K * d, sizeof(float));
    if (lo->mixer == BCIR_MIXER_GQA || lo->mixer == BCIR_MIXER_SWA) {
      ls->k_cache = (float *)calloc((size_t)max_seq * kvd, sizeof(float));
      ls->v_cache = (float *)calloc((size_t)max_seq * kvd, sizeof(float));
    } else if (lo->mixer == BCIR_MIXER_DELTANET || lo->mixer == BCIR_MIXER_KDA || lo->mixer == BCIR_MIXER_GDN2) {
      ls->rec_S = (double *)calloc(H * dh * dh, sizeof(double));
      ls->rec_S_prev = (double *)calloc(H * dh * dh, sizeof(double));
    } else if (lo->mixer == BCIR_MIXER_MLA) {
      ls->k_cache = (float *)calloc((size_t)max_seq * d, sizeof(float));
      ls->v_cache = (float *)calloc((size_t)max_seq * d, sizeof(float));
      if (lo->use_rope) ls->kr_cache = (float *)calloc((size_t)max_seq * dr, sizeof(float));
    }
  }
  c->tok_hist = (uint32_t *)calloc(max_seq, sizeof(uint32_t));
  c->mhc_cur = (float *)calloc(c->mhc_c * d, sizeof(float));
  c->mhc_mid = (float *)calloc(c->mhc_c * d, sizeof(float));
  c->x_in = (float *)calloc(d, sizeof(float));
  c->n1_raw = (float *)calloc(d, sizeof(float));
  c->n1 = (float *)calloc(d, sizeof(float));
  c->x2 = (float *)calloc(d, sizeof(float));
  c->n2_raw = (float *)calloc(d, sizeof(float));
  c->n2 = (float *)calloc(d, sizeof(float));
  c->q = (float *)calloc(d, sizeof(float));
  c->k = (float *)calloc(d, sizeof(float));
  c->v = (float *)calloc(d, sizeof(float));
  c->q_r = (float *)calloc(H * dr + 1u, sizeof(float));
  c->k_r = (float *)calloc(dr + 1u, sizeof(float));
  c->c_raw = (float *)calloc(dc + 1u, sizeof(float));
  c->c_hat = (float *)calloc(dc + 1u, sizeof(float));
  c->g_mid = (float *)calloc(c->gate_rank + 1u, sizeof(float));
  c->g_val = (float *)calloc(d + 1u, sizeof(float));
  c->a_mid = (float *)calloc(c->gate_rank + 1u, sizeof(float));
  c->a_pre = (float *)calloc(d + 1u, sizeof(float));
  c->e_mid = (float *)calloc(c->gate_rank + 1u, sizeof(float));
  c->e_pre = (float *)calloc(d + 1u, sizeof(float));
  c->w_mid = (float *)calloc(c->gate_rank + 1u, sizeof(float));
  c->w_pre = (float *)calloc(d + 1u, sizeof(float));
  c->alpha_buf = (float *)calloc(d + 1u, sizeof(float));
  c->erase_buf = (float *)calloc(d + 1u, sizeof(float));
  c->write_buf = (float *)calloc(d + 1u, sizeof(float));
  c->ctx_raw = (float *)calloc(d, sizeof(float));
  c->ctx_buf = (float *)calloc(d, sizeof(float));
  c->mix_out = (float *)calloc(d, sizeof(float));
  c->gate_buf = (float *)calloc(ff, sizeof(float));
  c->up_buf = (float *)calloc(ff, sizeof(float));
  c->hid_buf = (float *)calloc(ff, sizeof(float));
  c->mlp_out = (float *)calloc(d, sizeof(float));
  c->x_final = (float *)calloc(d, sizeof(float));
  c->norm_final = (float *)calloc(d, sizeof(float));
  c->scores = (double *)calloc(max_seq, sizeof(double));
  c->kS_buf = (double *)calloc(dh, sizeof(double));
  c->gen_logits = (float *)calloc(c->sp.vocab, sizeof(float));
  c->sel_logits = (double *)calloc(c->sp.vocab, sizeof(double));
  c->sel_seen = (uint8_t *)calloc(c->sp.vocab, sizeof(uint8_t));
  if (!c->tok_hist || !c->gen_logits || !c->sel_logits || !c->sel_seen) {
    bcir_stateful_destroy(c);
    return NULL;
  }
  return c;
}

typedef struct gen_worker_arg {
  bcir_stateful_ctx *ctx;
  const uint32_t *prompts;
  size_t p_begin, p_end;
  uint32_t prompt_len, gen_len;
  const bcir_ssp_config *ssp;
  uint32_t *out_tokens;
  float *out_entropy;
  uint8_t *out_echo;
  int rc;
} gen_worker_arg;

static void *gen_worker_fn(void *vp) {
  gen_worker_arg *a = (gen_worker_arg *)vp;
  float *logits = a->ctx->gen_logits;
  size_t V = a->ctx->sp.vocab;
  uint32_t total = a->prompt_len + a->gen_len;
  a->rc = 0;
  for (size_t p = a->p_begin; p < a->p_end; ++p) {
    bcir_stateful_reset(a->ctx);
    const uint32_t *pr = a->prompts + p * a->prompt_len;
    uint32_t *ot = a->out_tokens + p * total;
    for (uint32_t t = 0; t < a->prompt_len; ++t) {
      ot[t] = pr[t];
      const bcir_ssp_config *p_ssp = (t + 1u == a->prompt_len) ? a->ssp : NULL;
      int p_gen = (t + 1u == a->prompt_len && a->ssp != NULL) ? 1 : 0;
      if (bcir_stateful_step(a->ctx, pr[t], p_gen, p_ssp, logits, NULL) != 0) { a->rc = 2; return NULL; }
    }
    for (uint32_t g = 0; g < a->gen_len; ++g) {
      float ent = 0.0f;
      uint8_t ec = 0u;
      uint32_t nxt = select_next_token(logits, V, a->ctx->sel_logits, a->ctx->sel_seen,
                                       ot, a->prompt_len + g, a->ssp, &ent, &ec);
      ot[a->prompt_len + g] = nxt;
      if (a->out_entropy) a->out_entropy[p * a->gen_len + g] = ent;
      if (a->out_echo) a->out_echo[p * a->gen_len + g] = ec;
      if (g + 1u < a->gen_len) {
        if (bcir_stateful_step(a->ctx, nxt, 1, a->ssp, logits, NULL) != 0) { a->rc = 3; return NULL; }
      }
    }
  }
  return NULL;
}

int bcir_stateful_generate_batch(bcir_stateful_ctx *c,
                                 const uint32_t *prompts,
                                 size_t n_prompts,
                                 uint32_t prompt_len,
                                 uint32_t gen_len,
                                 const bcir_ssp_config *ssp,
                                 uint32_t *out_tokens,
                                 float *out_entropy,
                                 uint8_t *out_echo) {
  if (!c || !prompts || !out_tokens || prompt_len == 0u || prompt_len + gen_len > c->max_seq)
    return 1;
  if (n_prompts >= 4u && c->sp.threads >= 2u) {
    size_t mid = n_prompts / 2u;
    bcir_stateful_ctx *c2 = bcir_stateful_clone(c);
    if (c2) {
      gen_worker_arg a1 = { c, prompts, 0u, mid, prompt_len, gen_len, ssp, out_tokens, out_entropy, out_echo, 0 };
      gen_worker_arg a2 = { c2, prompts, mid, n_prompts, prompt_len, gen_len, ssp, out_tokens, out_entropy, out_echo, 0 };
      pthread_t th;
      pthread_create(&th, NULL, gen_worker_fn, &a2);
      gen_worker_fn(&a1);
      pthread_join(th, NULL);
      bcir_stateful_destroy(c2);
      return (a1.rc != 0) ? a1.rc : a2.rc;
    }
  }
  gen_worker_arg a = { c, prompts, 0u, n_prompts, prompt_len, gen_len, ssp, out_tokens, out_entropy, out_echo, 0 };
  gen_worker_fn(&a);
  return a.rc;
}

int bcir_stateful_eval_ce_kl(bcir_stateful_ctx *c,
                             const uint32_t *seqs,
                             size_t n_seqs,
                             uint32_t seq_len,
                             const bcir_ssp_config *ssp_test,
                             double *out_ce_base,
                             double *out_ce_test,
                             double *out_kl) {
  if (!c || !seqs || n_seqs == 0u || seq_len < 2u || seq_len > c->max_seq) return 1;
  size_t V = c->sp.vocab;
  float *lb = (float *)calloc(V, sizeof(float));
  float *lt = (float *)calloc(V, sizeof(float));
  double *pb = (double *)calloc(V, sizeof(double));
  if (!lb || !lt || !pb) { free(lb); free(lt); free(pb); return 2; }
  bcir_ssp_config cfg_t;
  memset(&cfg_t, 0, sizeof(cfg_t));
  if (ssp_test) { cfg_t = *ssp_test; cfg_t.ctrl_apply_always = 1u; }
  bcir_stateful_ctx *ct_ctx = bcir_stateful_clone(c);
  if (!ct_ctx) { free(lb); free(lt); free(pb); return 2; }

  double ce_b = 0.0, ce_t = 0.0, kl_s = 0.0;
  uint64_t cnt = 0u;
  for (size_t i = 0; i < n_seqs; ++i) {
    bcir_stateful_reset(c);
    bcir_stateful_reset(ct_ctx);
    const uint32_t *sq = seqs + i * seq_len;
    for (uint32_t t = 0; t + 1u < seq_len; ++t) {
      uint32_t y = sq[t + 1u];
      if (bcir_stateful_step(c, sq[t], 0, NULL, lb, NULL) != 0 ||
          bcir_stateful_step(ct_ctx, sq[t], 1, ssp_test ? &cfg_t : NULL, lt, NULL) != 0) {
        bcir_stateful_destroy(ct_ctx); free(lb); free(lt); free(pb);
        return 3;
      }
      double mb = -1e30, mt = -1e30;
      for (size_t v = 0; v < V; ++v) {
        if ((double)lb[v] > mb) mb = (double)lb[v];
        if ((double)lt[v] > mt) mt = (double)lt[v];
      }
      double sb = 0.0, st = 0.0;
      for (size_t v = 0; v < V; ++v) { sb += exp((double)lb[v] - mb); st += exp((double)lt[v] - mt); }
      double lseb = mb + log(sb), lset = mt + log(st);
      ce_b += lseb - (double)lb[y];
      ce_t += lset - (double)lt[y];
      double kl = 0.0;
      for (size_t v = 0; v < V; ++v) {
        double log_pb = (double)lb[v] - lseb;
        double log_pt = (double)lt[v] - lset;
        double pv = exp(log_pb);
        if (pv > 1e-15) kl += pv * (log_pb - log_pt);
      }
      kl_s += kl;
      cnt++;
    }
  }
  bcir_stateful_destroy(ct_ctx);
  free(lb); free(lt); free(pb);
  if (out_ce_base) *out_ce_base = ce_b / (double)cnt;
  if (out_ce_test) *out_ce_test = ce_t / (double)cnt;
  if (out_kl) *out_kl = kl_s / (double)cnt;
  return 0;
}

/* ==================== Upgrade 3: BCIR-FWP-Snapshot & Backward Revision ==================== */
static size_t count_rec_layers(const bcir_stateful_ctx *c) {
  size_t n = 0u;
  for (uint32_t l = 0; l < c->sp.layers; ++l) {
    if (c->lst[l].rec_S) n++;
  }
  return n;
}

size_t bcir_fwp_fast_weight_bytes(const bcir_stateful_ctx *c, int fp32_compress) {
  if (!c) return 0u;
  size_t d = c->sp.width, H = c->sp.heads, dh = d / H;
  size_t n_rec = count_rec_layers(c);
  size_t elem_b = fp32_compress ? sizeof(float) : sizeof(double);
  return 4u * sizeof(uint64_t) + n_rec * H * dh * dh * elem_b;
}

int bcir_fwp_fast_weight_save(const bcir_stateful_ctx *c, int fp32_compress, void *dst, size_t dst_bytes) {
  if (!c || !dst) return 1;
  size_t need = bcir_fwp_fast_weight_bytes(c, fp32_compress);
  if (dst_bytes != need) return 2;
  unsigned char *p = (unsigned char *)dst;
  size_t d = c->sp.width, H = c->sp.heads, dh = d / H, sz = H * dh * dh;
  uint64_t hdr[4] = { FWP_FW_MAGIC, (uint64_t)(fp32_compress ? 1u : 0u), (uint64_t)count_rec_layers(c), (uint64_t)sz };
  memcpy(p, hdr, sizeof(hdr)); p += sizeof(hdr);
  for (uint32_t l = 0; l < c->sp.layers; ++l) {
    if (!c->lst[l].rec_S) continue;
    if (!fp32_compress) {
      memcpy(p, c->lst[l].rec_S, sz * sizeof(double));
      p += sz * sizeof(double);
    } else {
      float *fp = (float *)p;
      for (size_t i = 0; i < sz; ++i) fp[i] = (float)c->lst[l].rec_S[i];
      p += sz * sizeof(float);
    }
  }
  return ((size_t)(p - (unsigned char *)dst) == need) ? 0 : 3;
}

int bcir_fwp_fast_weight_restore(bcir_stateful_ctx *c, int fp32_compress, const void *src, size_t src_bytes) {
  if (!c || !src) return 1;
  size_t need = bcir_fwp_fast_weight_bytes(c, fp32_compress);
  if (src_bytes != need) return 2;
  const unsigned char *p = (const unsigned char *)src;
  size_t d = c->sp.width, H = c->sp.heads, dh = d / H, sz = H * dh * dh;
  uint64_t hdr[4];
  memcpy(hdr, p, sizeof(hdr)); p += sizeof(hdr);
  if (hdr[0] != FWP_FW_MAGIC || hdr[1] != (uint64_t)(fp32_compress ? 1u : 0u) ||
      hdr[2] != (uint64_t)count_rec_layers(c) || hdr[3] != (uint64_t)sz) return 3;
  for (uint32_t l = 0; l < c->sp.layers; ++l) {
    if (!c->lst[l].rec_S) continue;
    if (!fp32_compress) {
      memcpy(c->lst[l].rec_S, p, sz * sizeof(double));
      p += sz * sizeof(double);
    } else {
      const float *fp = (const float *)p;
      for (size_t i = 0; i < sz; ++i) c->lst[l].rec_S[i] = (double)fp[i];
      p += sz * sizeof(float);
    }
  }
  return 0;
}

static uint64_t stateful_layout_fingerprint(const bcir_stateful_ctx *c) {
  uint64_t h = 14695981039346656037ULL;
  uint64_t fields[9] = {
    (uint64_t)c->sp.vocab,
    (uint64_t)c->sp.width,
    (uint64_t)c->sp.heads,
    (uint64_t)c->sp.kvheads,
    (uint64_t)c->sp.layers,
    (uint64_t)c->sp.mla_dc,
    (uint64_t)c->sp.mla_dr,
    (uint64_t)c->sp.canon_mode,
    (uint64_t)c->sp.mhc_streams,
  };
  for (size_t i = 0; i < 9u; ++i) {
    h ^= fields[i];
    h *= 1099511628211ULL;
  }
  for (uint32_t l = 0; l < c->sp.layers; ++l) {
    uint64_t lf = ((uint64_t)c->loff[l].mixer << 8) | (uint64_t)(c->loff[l].use_rope ? 1u : 0u);
    h ^= lf;
    h *= 1099511628211ULL;
  }
  return h;
}

static size_t episode_serialized_bytes(const bcir_stateful_ctx *c, uint32_t pos) {
  size_t d = c->sp.width, H = c->sp.heads, KH = c->sp.kvheads, dh = d / H;
  size_t kvd = KH * dh, dr = c->sp.mla_dr;
  size_t need = 5u * sizeof(uint64_t) + (size_t)pos * sizeof(uint32_t);
  for (uint32_t l = 0; l < c->sp.layers; ++l) {
    const layer_offs *lo = &c->loff[l];
    if (c->lst[l].canon_a_hist) need += BCIR_EXT_CANON_K * d * sizeof(float);
    if (c->lst[l].canon_c_hist) need += BCIR_EXT_CANON_K * d * sizeof(float);
    if (c->lst[l].rec_S) need += 2u * H * dh * dh * sizeof(double);
    if (lo->mixer == BCIR_MIXER_GQA || lo->mixer == BCIR_MIXER_SWA) {
      need += 2u * (size_t)pos * kvd * sizeof(float);
    } else if (lo->mixer == BCIR_MIXER_MLA) {
      need += 2u * (size_t)pos * d * sizeof(float);
      if (lo->use_rope) need += (size_t)pos * dr * sizeof(float);
    }
  }
  return need;
}

size_t bcir_fwp_episode_max_bytes(const bcir_stateful_ctx *c) {
  if (!c) return 0u;
  return episode_serialized_bytes(c, c->max_seq);
}

int bcir_fwp_episode_save(const bcir_stateful_ctx *c, void *dst, size_t dst_cap, size_t *out_written) {
  if (!c || !dst) return 1;
  size_t d = c->sp.width, H = c->sp.heads, KH = c->sp.kvheads, dh = d / H;
  size_t kvd = KH * dh, dr = c->sp.mla_dr, pos = c->pos;
  size_t need = episode_serialized_bytes(c, c->pos);
  if (dst_cap < need) return 2;
  unsigned char *p = (unsigned char *)dst;
  uint64_t hdr[5] = {
    FWP_EP_MAGIC,
    (uint64_t)pos,
    (uint64_t)c->sp.layers,
    (uint64_t)need,
    stateful_layout_fingerprint(c),
  };
  memcpy(p, hdr, sizeof(hdr)); p += sizeof(hdr);
  if (pos > 0u) { memcpy(p, c->tok_hist, pos * sizeof(uint32_t)); p += pos * sizeof(uint32_t); }
  for (uint32_t l = 0; l < c->sp.layers; ++l) {
    const layer_offs *lo = &c->loff[l];
    const layer_state *ls = &c->lst[l];
    if (ls->canon_a_hist) { memcpy(p, ls->canon_a_hist, BCIR_EXT_CANON_K * d * sizeof(float)); p += BCIR_EXT_CANON_K * d * sizeof(float); }
    if (ls->canon_c_hist) { memcpy(p, ls->canon_c_hist, BCIR_EXT_CANON_K * d * sizeof(float)); p += BCIR_EXT_CANON_K * d * sizeof(float); }
    if (ls->rec_S) {
      size_t rb = H * dh * dh * sizeof(double);
      memcpy(p, ls->rec_S, rb); p += rb;
      memcpy(p, ls->rec_S_prev, rb); p += rb;
    }
    if (pos > 0u) {
      if (lo->mixer == BCIR_MIXER_GQA || lo->mixer == BCIR_MIXER_SWA) {
        size_t kb = pos * kvd * sizeof(float);
        memcpy(p, ls->k_cache, kb); p += kb;
        memcpy(p, ls->v_cache, kb); p += kb;
      } else if (lo->mixer == BCIR_MIXER_MLA) {
        size_t kb = pos * d * sizeof(float);
        memcpy(p, ls->k_cache, kb); p += kb;
        memcpy(p, ls->v_cache, kb); p += kb;
        if (lo->use_rope) { memcpy(p, ls->kr_cache, pos * dr * sizeof(float)); p += pos * dr * sizeof(float); }
      }
    }
  }
  if (out_written) *out_written = (size_t)(p - (unsigned char *)dst);
  return ((size_t)(p - (unsigned char *)dst) == need) ? 0 : 3;
}

int bcir_fwp_episode_restore(bcir_stateful_ctx *c, const void *src, size_t src_bytes) {
  if (!c || !src || src_bytes < 5u * sizeof(uint64_t)) return 1;
  const unsigned char *p = (const unsigned char *)src;
  uint64_t hdr[5];
  memcpy(hdr, p, sizeof(hdr)); p += sizeof(hdr);
  if (hdr[0] != FWP_EP_MAGIC || hdr[2] != (uint64_t)c->sp.layers ||
      hdr[4] != stateful_layout_fingerprint(c)) {
    return 2;
  }
  if (hdr[1] > (uint64_t)c->max_seq) return 3;
  uint32_t pos = (uint32_t)hdr[1];
  size_t expected = episode_serialized_bytes(c, pos);
  if (hdr[3] != (uint64_t)expected || src_bytes != expected) return 4;
  size_t d = c->sp.width, H = c->sp.heads, KH = c->sp.kvheads, dh = d / H;
  size_t kvd = KH * dh, dr = c->sp.mla_dr;
  c->pos = pos;
  if (pos > 0u) { memcpy(c->tok_hist, p, pos * sizeof(uint32_t)); p += pos * sizeof(uint32_t); }
  for (uint32_t l = 0; l < c->sp.layers; ++l) {
    const layer_offs *lo = &c->loff[l];
    layer_state *ls = &c->lst[l];
    if (ls->canon_a_hist) { memcpy(ls->canon_a_hist, p, BCIR_EXT_CANON_K * d * sizeof(float)); p += BCIR_EXT_CANON_K * d * sizeof(float); }
    if (ls->canon_c_hist) { memcpy(ls->canon_c_hist, p, BCIR_EXT_CANON_K * d * sizeof(float)); p += BCIR_EXT_CANON_K * d * sizeof(float); }
    if (ls->rec_S) {
      size_t rb = H * dh * dh * sizeof(double);
      memcpy(ls->rec_S, p, rb); p += rb;
      memcpy(ls->rec_S_prev, p, rb); p += rb;
    }
    if (pos > 0u) {
      if (lo->mixer == BCIR_MIXER_GQA || lo->mixer == BCIR_MIXER_SWA) {
        size_t kb = pos * kvd * sizeof(float);
        memcpy(ls->k_cache, p, kb); p += kb;
        memcpy(ls->v_cache, p, kb); p += kb;
      } else if (lo->mixer == BCIR_MIXER_MLA) {
        size_t kb = pos * d * sizeof(float);
        memcpy(ls->k_cache, p, kb); p += kb;
        memcpy(ls->v_cache, p, kb); p += kb;
        if (lo->use_rope) { memcpy(ls->kr_cache, p, pos * dr * sizeof(float)); p += pos * dr * sizeof(float); }
      }
    }
  }
  return ((size_t)(p - (const unsigned char *)src) == expected) ? 0 : 5;
}

int bcir_fwp_revise_state(bcir_stateful_ctx *c,
                          const void *snap_fw_fp64,
                          const void *fail_fw_fp64,
                          size_t fw_bytes,
                          double eta_erase,
                          double gamma_anti,
                          bcir_fwp_revision_stats *out_stats) {
  if (!c || !snap_fw_fp64 || !fail_fw_fp64) return 1;
  size_t need = bcir_fwp_fast_weight_bytes(c, 0);
  if (fw_bytes != need) return 2;
  const unsigned char *ps = (const unsigned char *)snap_fw_fp64;
  const unsigned char *pf = (const unsigned char *)fail_fw_fp64;
  uint64_t hs[4], hf[4];
  memcpy(hs, ps, sizeof(hs)); memcpy(hf, pf, sizeof(hf));
  if (hs[0] != FWP_FW_MAGIC || hf[0] != FWP_FW_MAGIC || hs[1] != 0u || hf[1] != 0u) return 3;
  ps += sizeof(hs); pf += sizeof(hf);

  size_t d = c->sp.width, H = c->sp.heads, dh = d / H, sz = H * dh * dh;
  double *D = (double *)calloc(dh * dh, sizeof(double));
  double *u = (double *)calloc(dh, sizeof(double));
  double *v = (double *)calloc(dh, sizeof(double));
  double *uS = (double *)calloc(dh, sizeof(double));
  if (!D || !u || !v || !uS) { free(D); free(u); free(v); free(uS); return 4; }

  double sum_drift = 0.0, sum_cos = 0.0, max_s1 = 0.0;
  uint32_t rev_heads = 0u;

  for (uint32_t l = 0; l < c->sp.layers; ++l) {
    if (!c->lst[l].rec_S) continue;
    const double *S_snap_l = (const double *)ps;
    const double *S_fail_l = (const double *)pf;
    for (size_t h = 0; h < H; ++h) {
      double *S_dst = c->lst[l].rec_S + h * dh * dh;
      const double *Ss = S_snap_l + h * dh * dh;
      const double *Sf = S_fail_l + h * dh * dh;
      double d2 = 0.0, ss2 = 0.0;
      for (size_t i = 0; i < dh * dh; ++i) {
        D[i] = Sf[i] - Ss[i];
        d2 += D[i] * D[i];
        ss2 += Ss[i] * Ss[i];
      }
      double dn = sqrt(d2);
      sum_drift += dn;
      if (dn < 1e-12) {
        sum_cos += 1.0;
        rev_heads++;
        continue;
      }
      /* Deterministic 6-step power iteration for dominant rank-1 drift mode sigma1 * u * v^T */
      double inv_rt = 1.0 / sqrt((double)dh);
      for (size_t j = 0; j < dh; ++j) v[j] = ((j & 1u) ? -inv_rt : inv_rt);
      double sig1 = 0.0;
      for (int it = 0; it < 6; ++it) {
        double un = 0.0;
        for (size_t a = 0; a < dh; ++a) {
          double acc = 0.0;
          for (size_t j = 0; j < dh; ++j) acc += D[a * dh + j] * v[j];
          u[a] = acc; un += acc * acc;
        }
        un = sqrt(un);
        if (un < 1e-15) break;
        for (size_t a = 0; a < dh; ++a) u[a] /= un;
        double vn = 0.0;
        for (size_t j = 0; j < dh; ++j) {
          double acc = 0.0;
          for (size_t a = 0; a < dh; ++a) acc += D[a * dh + j] * u[a];
          v[j] = acc; vn += acc * acc;
        }
        vn = sqrt(vn);
        sig1 = vn;
        if (vn < 1e-15) break;
        for (size_t j = 0; j < dh; ++j) v[j] /= vn;
      }
      if (sig1 > max_s1) max_s1 = sig1;

      /* Compute u^T S_snap for delta-rule orthogonal erasure */
      for (size_t j = 0; j < dh; ++j) {
        double acc = 0.0;
        for (size_t a = 0; a < dh; ++a) acc += u[a] * Ss[a * dh + j];
        uS[j] = acc;
      }
      double dot_ret = 0.0, sr2 = 0.0;
      for (size_t a = 0; a < dh; ++a) {
        for (size_t j = 0; j < dh; ++j) {
          double nv = Ss[a * dh + j] - eta_erase * u[a] * uS[j] - gamma_anti * sig1 * u[a] * v[j];
          S_dst[a * dh + j] = nv;
          sr2 += nv * nv;
          dot_ret += nv * Ss[a * dh + j];
        }
      }
      double rcos = (ss2 > 1e-18 && sr2 > 1e-18) ? (dot_ret / sqrt(ss2 * sr2)) : 1.0;
      sum_cos += rcos;
      rev_heads++;
    }
    ps += sz * sizeof(double);
    pf += sz * sizeof(double);
  }
  free(D); free(u); free(v); free(uS);
  if (out_stats) {
    out_stats->revised_heads = rev_heads;
    out_stats->mean_drift_norm = rev_heads ? (sum_drift / (double)rev_heads) : 0.0;
    out_stats->mean_retain_cos = rev_heads ? (sum_cos / (double)rev_heads) : 1.0;
    out_stats->max_sigma1 = max_s1;
  }
  return 0;
}

int bcir_stateful_generate_fwp_episode(bcir_stateful_ctx *c,
                                       const uint32_t *prompts,
                                       size_t n_prompts,
                                       uint32_t prompt_len,
                                       uint32_t gen_len,
                                       int mode,
                                       uint32_t snap_interval,
                                       uint32_t max_rollbacks,
                                       double eta_erase,
                                       double gamma_anti,
                                       uint32_t *out_tokens,
                                       uint32_t *out_rollbacks,
                                       double *out_avg_retain_cos) {
  if (!c || !prompts || !out_tokens || prompt_len < 2u || prompt_len + gen_len > c->max_seq) return 1;
  if (snap_interval == 0u) snap_interval = 8u;
  size_t V = c->sp.vocab;
  size_t ep_cap = bcir_fwp_episode_max_bytes(c);
  size_t fw_bytes = bcir_fwp_fast_weight_bytes(c, 0);
  unsigned char *snap_ep = (unsigned char *)calloc(ep_cap, 1u);
  unsigned char *snap_fw = (unsigned char *)calloc(fw_bytes, 1u);
  unsigned char *fail_fw = (unsigned char *)calloc(fw_bytes, 1u);
  uint8_t *banned_at_snap = (uint8_t *)calloc(V, 1u);
  if (!snap_ep || !snap_fw || !fail_fw || !banned_at_snap) {
    free(snap_ep); free(snap_fw); free(fail_fw); free(banned_at_snap);
    return 2;
  }

  double total_rcos = 0.0;
  uint64_t total_rev = 0u;
  uint32_t total = prompt_len + gen_len;

  for (size_t p = 0; p < n_prompts; ++p) {
    bcir_stateful_reset(c);
    const uint32_t *pr = prompts + p * prompt_len;
    uint32_t *ot = out_tokens + p * total;
    size_t snap_ep_len = 0u;
    uint32_t snap_g = 0u;
    uint32_t snap_last_tok = pr[prompt_len - 1u];
    memset(banned_at_snap, 0, V);

    for (uint32_t t = 0; t + 1u < prompt_len; ++t) {
      ot[t] = pr[t];
      if (bcir_stateful_step(c, pr[t], 0, NULL, c->gen_logits, NULL) != 0) {
        free(snap_ep); free(snap_fw); free(fail_fw); free(banned_at_snap); return 3;
      }
    }
    /* Save clean pre-final-prompt snapshot so revision immediately governs g=0 logits */
    if (bcir_fwp_episode_save(c, snap_ep, ep_cap, &snap_ep_len) != 0 ||
        bcir_fwp_fast_weight_save(c, 0, snap_fw, fw_bytes) != 0) {
      free(snap_ep); free(snap_fw); free(fail_fw); free(banned_at_snap); return 4;
    }
    ot[prompt_len - 1u] = pr[prompt_len - 1u];
    if (bcir_stateful_step(c, pr[prompt_len - 1u], 0, NULL, c->gen_logits, NULL) != 0) {
      free(snap_ep); free(snap_fw); free(fail_fw); free(banned_at_snap); return 3;
    }

    uint32_t g = 0u, rbs = 0u;
    while (g < gen_len) {
      /* Pick argmax skipping any tokens banned at current branch point */
      double mx = -1e30;
      uint32_t nxt = 0u;
      for (size_t v = 0; v < V; ++v) {
        double lv = (double)c->gen_logits[v];
        if (g == snap_g && banned_at_snap[v]) lv -= 1e6;
        if (lv > mx) { mx = lv; nxt = (uint32_t)v; }
      }
      ot[prompt_len + g] = nxt;

      /* Detect 4-gram echo/stall on newly chosen token */
      int echo = detect_recent_echo(ot, prompt_len + g, 4u, 48u);
      if (echo && mode > 0 && rbs < max_rollbacks) {
        rbs++;
        if (mode == 1) {
          /* Blind full reset: wipes all prefix state S_t and KV cache! */
          bcir_stateful_reset(c);
          uint32_t seed_tok = (g > 0u) ? ot[prompt_len + g - 1u] : pr[prompt_len - 1u];
          if (bcir_stateful_step(c, seed_tok, 1, NULL, c->gen_logits, NULL) != 0) {
            free(snap_ep); free(snap_fw); free(fail_fw); free(banned_at_snap); return 3;
          }
          /* Pick non-banned alternative after blind reset */
          double mx2 = -1e30; uint32_t alt = 0u;
          for (size_t v = 0; v < V; ++v) {
            double lv = (double)c->gen_logits[v];
            if (v == nxt) lv -= 1e6;
            if (lv > mx2) { mx2 = lv; alt = (uint32_t)v; }
          }
          ot[prompt_len + g] = alt;
          if (g + 1u < gen_len) {
            if (bcir_stateful_step(c, alt, 1, NULL, c->gen_logits, NULL) != 0) {
              free(snap_ep); free(snap_fw); free(fail_fw); free(banned_at_snap); return 3;
            }
          }
          g++;
          continue;
        } else {
          /* Mode 2 (FWP-Snapshot Rollback) & Mode 3 (Rollback + Backward State Revision) */
          uint32_t bad_branch_tok = ot[prompt_len + snap_g];
          if (bad_branch_tok < V) banned_at_snap[bad_branch_tok] = 1u;
          if (mode == 3) {
            bcir_fwp_fast_weight_save(c, 0, fail_fw, fw_bytes);
          }
          if (bcir_fwp_episode_restore(c, snap_ep, snap_ep_len) != 0) {
            free(snap_ep); free(snap_fw); free(fail_fw); free(banned_at_snap); return 5;
          }
          if (mode == 3) {
            bcir_fwp_revision_stats rst;
            if (bcir_fwp_revise_state(c, snap_fw, fail_fw, fw_bytes, eta_erase, gamma_anti, &rst) == 0) {
              total_rcos += rst.mean_retain_cos;
              total_rev++;
            }
          }
          /* Re-step snap_last_tok through restored/revised state to compute fresh branch logits */
          if (bcir_stateful_step(c, snap_last_tok, 1, NULL, c->gen_logits, NULL) != 0) {
            free(snap_ep); free(snap_fw); free(fail_fw); free(banned_at_snap); return 3;
          }
          g = snap_g;
          continue;
        }
      }

      if (g + 1u < gen_len) {
        /* If clean and due for next checkpoint, snapshot state right BEFORE feeding nxt */
        if (mode >= 2 && !echo && (g + 1u - snap_g) >= snap_interval) {
          if (bcir_fwp_episode_save(c, snap_ep, ep_cap, &snap_ep_len) == 0 &&
              bcir_fwp_fast_weight_save(c, 0, snap_fw, fw_bytes) == 0) {
            snap_g = g + 1u;
            snap_last_tok = nxt;
            memset(banned_at_snap, 0, V);
          }
        }
        if (bcir_stateful_step(c, nxt, 1, NULL, c->gen_logits, NULL) != 0) {
          free(snap_ep); free(snap_fw); free(fail_fw); free(banned_at_snap); return 3;
        }
      }
      g++;
    }
    if (out_rollbacks) out_rollbacks[p] = rbs;
  }

  if (out_avg_retain_cos) *out_avg_retain_cos = total_rev ? (total_rcos / (double)total_rev) : 1.0;
  free(snap_ep); free(snap_fw); free(fail_fw); free(banned_at_snap);
  return 0;
}

/* ==================== Upgrade 6: Forward-Only ES/MeZO & Best-of-K Search ==================== */
int bcir_es_perturb_slices(float *weights,
                           size_t n_params,
                           const size_t *offsets,
                           const size_t *lengths,
                           size_t n_slices,
                           uint64_t seed,
                           float scale,
                           int gaussian) {
  if (!weights || !offsets || !lengths || n_slices == 0u) return 1;
  uint64_t rng = seed ^ 0xA5A5A5A55A5A5A5AULL;
  for (size_t s = 0; s < n_slices; ++s) {
    size_t off = offsets[s], len = lengths[s];
    if (off + len > n_params) return 2;
    if (!gaussian) {
      for (size_t i = 0; i < len; ++i) {
        uint64_t r = sp_splitmix64(&rng);
        float z = (r & 1ULL) ? 1.0f : -1.0f;
        weights[off + i] = (float)((double)weights[off + i] + (double)scale * (double)z);
      }
    } else {
      for (size_t i = 0; i < len; i += 2u) {
        double u1 = sp_u01(sp_splitmix64(&rng));
        double u2 = sp_u01(sp_splitmix64(&rng));
        double r = sqrt(-2.0 * log(u1 > 1e-15 ? u1 : 1e-15));
        double th = 6.28318530717958647692 * u2;
        double z0 = r * cos(th), z1 = r * sin(th);
        weights[off + i] = (float)((double)weights[off + i] + (double)scale * z0);
        if (i + 1u < len) {
          weights[off + i + 1u] = (float)((double)weights[off + i + 1u] + (double)scale * z1);
        }
      }
    }
  }
  return 0;
}

static uint32_t sample_top_k_temp(const float *raw_logits,
                                  size_t V,
                                  double *work_logits,
                                  float temperature,
                                  uint32_t top_k,
                                  uint64_t *rng,
                                  double *out_logp) {
  if (temperature <= 1e-5f || top_k <= 1u) {
    double mx = -1e30; uint32_t best = 0u;
    for (size_t v = 0; v < V; ++v) {
      double lv = (double)raw_logits[v];
      if (lv > mx) { mx = lv; best = (uint32_t)v; }
    }
    if (out_logp) {
      double s = 0.0;
      for (size_t v = 0; v < V; ++v) s += exp((double)raw_logits[v] - mx);
      *out_logp = -log(s);
    }
    return best;
  }
  double inv_t = 1.0 / (double)temperature;
  double mx = -1e30;
  for (size_t v = 0; v < V; ++v) {
    double lv = (double)raw_logits[v] * inv_t;
    work_logits[v] = lv;
    if (lv > mx) mx = lv;
  }
  /* Find top_k indices deterministically */
  uint32_t k = (top_k < V) ? top_k : (uint32_t)V;
  uint32_t top_idx[64];
  double top_val[64];
  if (k > 64u) k = 64u;
  for (uint32_t i = 0; i < k; ++i) { top_idx[i] = 0u; top_val[i] = -1e30; }
  for (size_t v = 0; v < V; ++v) {
    double lv = work_logits[v];
    if (lv > top_val[k - 1u]) {
      uint32_t pos = k - 1u;
      while (pos > 0u && lv > top_val[pos - 1u]) {
        top_val[pos] = top_val[pos - 1u];
        top_idx[pos] = top_idx[pos - 1u];
        pos--;
      }
      top_val[pos] = lv;
      top_idx[pos] = (uint32_t)v;
    }
  }
  double top_max = top_val[0];
  double sum_p = 0.0;
  for (uint32_t i = 0; i < k; ++i) { top_val[i] = exp(top_val[i] - top_max); sum_p += top_val[i]; }
  double u = sp_u01(sp_splitmix64(rng)) * sum_p;
  double acc = 0.0;
  uint32_t chosen = top_idx[k - 1u];
  for (uint32_t i = 0; i < k; ++i) {
    acc += top_val[i];
    if (u <= acc) { chosen = top_idx[i]; break; }
  }
  if (out_logp) {
    double s_full = 0.0;
    double mx_raw = -1e30;
    for (size_t v = 0; v < V; ++v) if ((double)raw_logits[v] > mx_raw) mx_raw = (double)raw_logits[v];
    for (size_t v = 0; v < V; ++v) s_full += exp((double)raw_logits[v] - mx_raw);
    *out_logp = ((double)raw_logits[chosen] - mx_raw) - log(s_full);
  }
  return chosen;
}

/* Lightweight zero-oracle candidate verifier score for Best-of-K decoding:
 * Combines online non-repetition (1 - rep4), distinct-4 ratio, and normalized model log-prob. */
static double verifier_score_candidate(const uint32_t *gen, uint32_t gen_len, double mean_logp) {
  if (gen_len < 4u) return mean_logp;
  uint32_t n_ng = gen_len - 3u;
  uint32_t dup = 0u, uniq = 0u;
  for (uint32_t i = 0; i < n_ng; ++i) {
    int seen_before = 0;
    for (uint32_t j = 0; j < i; ++j) {
      if (gen[i] == gen[j] && gen[i + 1u] == gen[j + 1u] &&
          gen[i + 2u] == gen[j + 2u] && gen[i + 3u] == gen[j + 3u]) {
        seen_before = 1;
        break;
      }
    }
    if (seen_before) dup++;
    else uniq++;
  }
  double rep4 = (double)dup / (double)n_ng;
  double dist4 = (double)uniq / (double)n_ng;
  /* Bonus for avoiding high-repetition limit cycles + keeping fluent log-prob */
  double loop_pen = (rep4 > 0.25) ? 45.0 : 0.0;
  return 55.0 * dist4 + 45.0 * (1.0 - rep4) - loop_pen + 3.0 * mean_logp;
}

int bcir_stateful_generate_best_of_k(bcir_stateful_ctx *c,
                                     const uint32_t *prompts,
                                     size_t n_prompts,
                                     uint32_t prompt_len,
                                     uint32_t gen_len,
                                     uint32_t k_candidates,
                                     float temperature,
                                     uint32_t top_k,
                                     uint64_t seed,
                                     const bcir_ssp_config *ssp,
                                     uint32_t *out_tokens,
                                     float *out_best_vscore) {
  if (!c || !prompts || !out_tokens || prompt_len == 0u || prompt_len + gen_len > c->max_seq || k_candidates == 0u)
    return 1;
  size_t V = c->sp.vocab;
  size_t ep_cap = bcir_fwp_episode_max_bytes(c);
  unsigned char *prompt_snap = (unsigned char *)calloc(ep_cap, 1u);
  float *prompt_logits = (float *)calloc(V, sizeof(float));
  uint32_t *cand_buf = (uint32_t *)calloc(prompt_len + gen_len, sizeof(uint32_t));
  if (!prompt_snap || !prompt_logits || !cand_buf) {
    free(prompt_snap); free(prompt_logits); free(cand_buf);
    return 2;
  }

  uint32_t total = prompt_len + gen_len;
  for (size_t p = 0; p < n_prompts; ++p) {
    bcir_stateful_reset(c);
    const uint32_t *pr = prompts + p * prompt_len;
    for (uint32_t t = 0; t < prompt_len; ++t) {
      cand_buf[t] = pr[t];
      const bcir_ssp_config *p_ssp = (t + 1u == prompt_len) ? ssp : NULL;
      int p_gen = (t + 1u == prompt_len && ssp != NULL) ? 1 : 0;
      if (bcir_stateful_step(c, pr[t], p_gen, p_ssp, prompt_logits, NULL) != 0) {
        free(prompt_snap); free(prompt_logits); free(cand_buf); return 3;
      }
    }
    size_t snap_len = 0u;
    if (bcir_fwp_episode_save(c, prompt_snap, ep_cap, &snap_len) != 0) {
      free(prompt_snap); free(prompt_logits); free(cand_buf); return 4;
    }

    double best_sc = -1e30;
    uint32_t *ot = out_tokens + p * total;
    for (uint32_t k = 0; k < k_candidates; ++k) {
      if (bcir_fwp_episode_restore(c, prompt_snap, snap_len) != 0) {
        free(prompt_snap); free(prompt_logits); free(cand_buf); return 5;
      }
      memcpy(c->gen_logits, prompt_logits, V * sizeof(float));
      uint64_t rng = seed ^ ((uint64_t)(p + 1u) * 0x9E3779B97F4A7C15ULL) ^ ((uint64_t)(k + 1u) * 0xBF58476D1CE4E5B9ULL);
      double sum_lp = 0.0;
      /* Candidate 0 = greedy reference; candidates 1..K-1 = stochastic temperature/top-k */
      float cur_temp = (k == 0u) ? 0.0f : temperature;
      for (uint32_t g = 0; g < gen_len; ++g) {
        double lp = 0.0;
        uint32_t nxt = sample_top_k_temp(c->gen_logits, V, c->sel_logits, cur_temp, top_k, &rng, &lp);
        cand_buf[prompt_len + g] = nxt;
        sum_lp += lp;
        if (g + 1u < gen_len) {
          if (bcir_stateful_step(c, nxt, 1, ssp, c->gen_logits, NULL) != 0) {
            free(prompt_snap); free(prompt_logits); free(cand_buf); return 3;
          }
        }
      }
      double vsc = verifier_score_candidate(cand_buf + prompt_len, gen_len, sum_lp / (double)gen_len);
      if (vsc > best_sc) {
        best_sc = vsc;
        memcpy(ot, cand_buf, total * sizeof(uint32_t));
      }
    }
    if (out_best_vscore) out_best_vscore[p] = (float)best_sc;
  }

  free(prompt_snap); free(prompt_logits); free(cand_buf);
  return 0;
}
