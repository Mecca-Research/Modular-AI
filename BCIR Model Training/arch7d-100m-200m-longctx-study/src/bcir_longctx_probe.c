/*===- bcir_longctx_probe.c - Absorbed-MLA Streaming Long-Context C11 Probe ---===
 * Pure ISO C11 (-std=c11 -O3 -mavx2 -ffp-contract=off -fno-math-errno),
 * 0-bit-drift 1T..NT parity, linking directly against BCIR ABI 6.
 *===---------------------------------------------------------------------------===*/
#define _POSIX_C_SOURCE 200809L
#include "bcir_longctx_probe.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#if defined(__AVX2__)
#include <immintrin.h>
#endif

#define MHC_SK_ITERS 20

static double lc_now_ms(void) {
  struct timespec ts;
  clock_gettime(CLOCK_MONOTONIC, &ts);
  return (double)ts.tv_sec * 1000.0 + (double)ts.tv_nsec * 1e-6;
}

static inline float lc_sigmoid_f(float x) {
  if (x >= 0.0f) {
    float z = expf(-x);
    return 1.0f / (1.0f + z);
  }
  float z = expf(x);
  return z / (1.0f + z);
}

static inline double lc_sigmoid_d(double x) {
  if (x >= 0.0) {
    double z = exp(-x);
    return 1.0 / (1.0 + z);
  }
  double z = exp(x);
  return z / (1.0 + z);
}

static void lc_rmsnorm(size_t n, const float *x, const float *g, double eps, float *y) {
  double ss = 0.0;
  for (size_t i = 0; i < n; ++i) ss += (double)x[i] * (double)x[i];
  double inv = 1.0 / sqrt(ss / (double)n + eps);
  for (size_t i = 0; i < n; ++i) y[i] = (float)((double)x[i] * inv * (double)g[i]);
}

static void lc_l2norm(size_t n, const float *x, float *y) {
  double ss = 1e-6;
  for (size_t i = 0; i < n; ++i) ss += (double)x[i] * (double)x[i];
  double inv = 1.0 / sqrt(ss);
  for (size_t i = 0; i < n; ++i) y[i] = (float)((double)x[i] * inv);
}

static inline double lc_dot_f32_avx2(size_t n, const float *a, const float *b) {
  size_t i = 0u;
  double acc = 0.0;
#if defined(__AVX2__)
  __m256d v0 = _mm256_setzero_pd();
  __m256d v1 = _mm256_setzero_pd();
  for (; i + 7u < n; i += 8u) {
    __m128 fa0 = _mm_loadu_ps(a + i);
    __m128 fb0 = _mm_loadu_ps(b + i);
    __m128 fa1 = _mm_loadu_ps(a + i + 4u);
    __m128 fb1 = _mm_loadu_ps(b + i + 4u);
    v0 = _mm256_add_pd(v0, _mm256_mul_pd(_mm256_cvtps_pd(fa0), _mm256_cvtps_pd(fb0)));
    v1 = _mm256_add_pd(v1, _mm256_mul_pd(_mm256_cvtps_pd(fa1), _mm256_cvtps_pd(fb1)));
  }
  double t0[4], t1[4];
  _mm256_storeu_pd(t0, v0);
  _mm256_storeu_pd(t1, v1);
  acc = (t0[0] + t0[1] + t0[2] + t0[3]) + (t1[0] + t1[1] + t1[2] + t1[3]);
#else
  double s[8] = {0};
  for (; i + 7u < n; i += 8u) {
    for (size_t k = 0; k < 8u; ++k) s[k] += (double)a[i + k] * (double)b[i + k];
  }
  acc = (s[0] + s[1] + s[2] + s[3]) + (s[4] + s[5] + s[6] + s[7]);
#endif
  for (; i < n; ++i) acc += (double)a[i] * (double)b[i];
  return acc;
}

static inline void lc_axpy_f32_to_f64(size_t n, double scale, double w,
                                      const float *src, double *dst) {
  size_t i = 0u;
#if defined(__AVX2__)
  __m256d vw = _mm256_set1_pd(w);
  if (scale == 1.0) {
    for (; i + 3u < n; i += 4u) {
      __m256d vd = _mm256_loadu_pd(dst + i);
      __m256d vs = _mm256_cvtps_pd(_mm_loadu_ps(src + i));
      _mm256_storeu_pd(dst + i, _mm256_add_pd(vd, _mm256_mul_pd(vw, vs)));
    }
  } else {
    __m256d vsc = _mm256_set1_pd(scale);
    for (; i + 3u < n; i += 4u) {
      __m256d vd = _mm256_mul_pd(_mm256_loadu_pd(dst + i), vsc);
      __m256d vs = _mm256_cvtps_pd(_mm_loadu_ps(src + i));
      _mm256_storeu_pd(dst + i, _mm256_add_pd(vd, _mm256_mul_pd(vw, vs)));
    }
  }
#endif
  if (scale == 1.0) {
    for (; i < n; ++i) dst[i] += w * (double)src[i];
  } else {
    for (; i < n; ++i) dst[i] = dst[i] * scale + w * (double)src[i];
  }
}

static void lc_matvec_rows(size_t r0, size_t r1, size_t in_dim,
                           const float *W, const float *x, float *y) {
  size_t r = r0;
  for (; r + 3u < r1; r += 4u) {
    const float *w0 = W + r * in_dim;
    const float *w1 = w0 + in_dim;
    const float *w2 = w1 + in_dim;
    const float *w3 = w2 + in_dim;
    float s0[8] = {0}, s1[8] = {0}, s2[8] = {0}, s3[8] = {0};
    size_t c = 0u;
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
  for (; r < r1; ++r) {
    const float *wr = W + r * in_dim;
    double acc = 0.0;
    for (size_t c = 0; c < in_dim; ++c) acc += (double)wr[c] * (double)x[c];
    y[r] = (float)acc;
  }
}

typedef struct mv_task_ctx {
  size_t out_dim, in_dim, chunk;
  const float *W, *x;
  float *y;
} mv_task_ctx;

static void mv_worker(void *vctx, size_t task) {
  const mv_task_ctx *c = (const mv_task_ctx *)vctx;
  size_t r0 = task * c->chunk;
  size_t r1 = (r0 + c->chunk <= c->out_dim) ? (r0 + c->chunk) : c->out_dim;
  if (r0 < r1) lc_matvec_rows(r0, r1, c->in_dim, c->W, c->x, c->y);
}

static void lc_matvec(bcir_tensor_pool *pool, size_t out_dim, size_t in_dim,
                      const float *W, const float *x, float *y) {
  if (!pool || out_dim * in_dim < 262144u || out_dim < 64u) {
    lc_matvec_rows(0u, out_dim, in_dim, W, x, y);
    return;
  }
  size_t nt = 8u;
  size_t chunk = ((out_dim + nt - 1u) / nt);
  chunk = (chunk + 3u) & ~(size_t)3u;
  if (chunk == 0u) chunk = 4u;
  size_t n_tasks = (out_dim + chunk - 1u) / chunk;
  mv_task_ctx ctx = { out_dim, in_dim, chunk, W, x, y };
  bcir_tensor_pool_run(pool, mv_worker, &ctx, n_tasks);
}

static void lc_mhc_sinkhorn(size_t C, const float *raw, double H[16]) {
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

static void lc_apply_rope_vec(size_t pos, size_t n_heads, size_t hd, double rope_base, float *x) {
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

static void lc_canon_step(size_t d, uint32_t pos, const float *x, const float *w, float *hist, float *y) {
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

static double lc_temp_mult(uint32_t pos, const bcir_lc_attn_cfg *cfg) {
  if (!cfg || cfg->nope_logn_mode == BCIR_LC_LOGN_OFF) return 1.0;
  uint32_t tc = cfg->train_ctx > 1u ? cfg->train_ctx : 512u;
  if (pos + 1u <= tc) return 1.0;
  if (cfg->nope_logn_mode == BCIR_LC_LOGN_LINEAR) {
    return 1.0 + cfg->logn_kappa * log((double)(pos + 1u) / (double)tc);
  }
  if (cfg->nope_logn_mode == BCIR_LC_LOGN_SQRT) {
    return sqrt(log((double)(pos + 1u)) / log((double)tc));
  }
  return 1.0;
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
  float *canon_a_hist; /* [CANON_K * d] */
  float *canon_c_hist; /* [CANON_K * d] */
  double *rec_S;       /* [H * dh * dh] */
  float *k_cache;      /* GQA/SWA: [max_seq * kvd] */
  float *v_cache;      /* GQA/SWA: [max_seq * kvd] */
  float *c_hat_cache;  /* MLA absorbed latent: [max_seq * dc] */
  float *kr_cache;     /* RoPE-MLA only: [max_seq * dr] */
} layer_state;

struct bcir_lc_ctx {
  bcir_ext_spec sp;
  uint32_t max_seq;
  uint32_t pos;
  uint32_t threads;
  size_t n_params;
  size_t mhc_c;
  size_t gate_rank;
  const float *W;
  void *pool_mem;
  bcir_tensor_pool *pool;
  size_t off_embed, off_final_norm, off_lm_head;
  layer_offs loff[BCIR_EXT_MAX_LAYERS];
  layer_state lst[BCIR_EXT_MAX_LAYERS];
  /* Scratch buffers */
  float *mhc_cur, *mhc_mid;
  float *x_in, *n1_raw, *n1, *x2, *n2_raw, *n2;
  float *q, *k, *v, *q_r, *k_r, *c_raw, *c_hat;
  float *q_abs;     /* [H * dc] absorbed MLA query */
  double *c_bar_all;/* [H * dc] per-head weighted latent */
  float *c_bar_f;   /* [H * dc] */
  double *v_acc_all;/* [H * dh] per-head GQA/SWA value accumulator */
  double *head_ent; /* [H] */
  double *head_sink;/* [H] */
  double *head_far; /* [H] */
  double *head_sn;  /* [H] GDN-2 state norm */
  float *g_mid, *g_val;
  float *a_mid, *a_pre, *e_mid, *e_pre, *w_mid, *w_pre;
  float *alpha_buf, *erase_buf, *write_buf;
  float *ctx_raw, *ctx_buf, *mix_out;
  float *gate_buf, *up_buf, *hid_buf, *mlp_out;
  float *x_final, *norm_final, *logits_tmp;
  double *kS_buf;   /* [H * dh] */
  /* Per-step telemetry accumulators */
  double last_attn_ent_sum;
  double last_attn_sink_sum;
  double last_attn_far_sum;
  uint64_t last_attn_heads;
  double last_gdn_norm_max;
  double last_gdn_norm_sum;
  uint64_t last_gdn_heads;
  double last_attn_scan_ms;
  double last_proj_ms;
};

static int lc_lookup_off(const bcir_ext_model *m, const char *name, size_t *out) {
  size_t nt = bcir_ext_tensor_count(m);
  bcir_ext_tensor_info ti;
  for (size_t i = 0; i < nt; ++i) {
    if (bcir_ext_tensor_info_at(m, i, &ti) == 0 && strcmp(ti.name, name) == 0) {
      *out = ti.offset;
      return 1;
    }
  }
  return 0;
}

void bcir_lc_attn_cfg_default(bcir_lc_attn_cfg *cfg) {
  if (!cfg) return;
  memset(cfg, 0, sizeof(*cfg));
  cfg->nope_logn_mode = BCIR_LC_LOGN_OFF;
  cfg->train_ctx = 512u;
  cfg->logn_kappa = 0.0;
  cfg->rope_base_override = 0.0;
  cfg->far_dist_thresh = 512u;
}

bcir_lc_ctx *bcir_lc_create(const bcir_ext_model *m,
                            const bcir_ext_spec *spec,
                            uint32_t max_seq,
                            uint32_t threads) {
  if (!m || !spec || max_seq == 0u || spec->vocab == 0u || spec->layers == 0u ||
      spec->layers > BCIR_EXT_MAX_LAYERS || spec->heads == 0u || spec->kvheads == 0u ||
      (spec->width % spec->heads) != 0u || (spec->heads % spec->kvheads) != 0u) {
    return NULL;
  }
  bcir_lc_ctx *c = (bcir_lc_ctx *)calloc(1u, sizeof(*c));
  if (!c) return NULL;
  c->sp = *spec;
  c->max_seq = max_seq;
  c->threads = (threads > 0u) ? threads : 1u;
  c->n_params = bcir_ext_param_count(m);
  c->W = bcir_ext_weights_ptr((bcir_ext_model *)m);
  c->mhc_c = (spec->mhc_streams > 1u) ? spec->mhc_streams : 1u;
  size_t d = spec->width, H = spec->heads, KH = spec->kvheads, dh = d / H;
  size_t kvd = KH * dh, ff = spec->ff;
  size_t dc = spec->mla_dc ? spec->mla_dc : (d / 2u);
  size_t dr = spec->mla_dr ? spec->mla_dr : (dh / 2u);
  if (dr < 2u) dr = 2u;
  if (dr & 1u) dr++;
  c->sp.mla_dc = (uint32_t)dc;
  c->sp.mla_dr = (uint32_t)dr;
  if (c->sp.swa_window == 0u) c->sp.swa_window = 32u;
  c->gate_rank = spec->gate_rank ? spec->gate_rank : (dh > 16u ? dh : 16u);
  if (c->gate_rank > d) c->gate_rank = d;

  if (c->threads > 1u) {
    size_t psz = bcir_tensor_pool_size(c->threads);
    if (psz > 0u) {
      c->pool_mem = bcir_aligned_calloc64(psz, 1u);
      if (c->pool_mem) c->pool = bcir_tensor_pool_init(c->pool_mem, psz, c->threads);
    }
  }

  if (!lc_lookup_off(m, "embed", &c->off_embed) ||
      !lc_lookup_off(m, "final_norm", &c->off_final_norm)) {
    bcir_lc_destroy(c);
    return NULL;
  }
  if (spec->tied) c->off_lm_head = c->off_embed;
  else if (!lc_lookup_off(m, "lm_head", &c->off_lm_head)) {
    bcir_lc_destroy(c);
    return NULL;
  }

  char nm[48];
  for (uint32_t l = 0; l < spec->layers; ++l) {
    layer_offs *lo = &c->loff[l];
    layer_state *ls = &c->lst[l];
    lo->mixer = spec->layer_mixer[l];
    lo->use_rope = spec->layer_use_rope[l];
    snprintf(nm, sizeof(nm), "L%u.norm1", l);
    if (!lc_lookup_off(m, nm, &lo->norm1)) { bcir_lc_destroy(c); return NULL; }
    if (spec->canon_mode >= BCIR_CANON_A) {
      snprintf(nm, sizeof(nm), "L%u.canon_a", l);
      if (!lc_lookup_off(m, nm, &lo->canon_a)) { bcir_lc_destroy(c); return NULL; }
      ls->canon_a_hist = (float *)calloc(BCIR_EXT_CANON_K * d, sizeof(float));
      if (!ls->canon_a_hist) { bcir_lc_destroy(c); return NULL; }
    }
    if (lo->mixer == BCIR_MIXER_GQA || lo->mixer == BCIR_MIXER_SWA) {
      snprintf(nm, sizeof(nm), "L%u.wq", l); lc_lookup_off(m, nm, &lo->wq);
      snprintf(nm, sizeof(nm), "L%u.wk", l); lc_lookup_off(m, nm, &lo->wk);
      snprintf(nm, sizeof(nm), "L%u.wv", l); lc_lookup_off(m, nm, &lo->wv);
      if (spec->qk_norm) {
        snprintf(nm, sizeof(nm), "L%u.q_norm", l); lc_lookup_off(m, nm, &lo->q_norm);
        snprintf(nm, sizeof(nm), "L%u.k_norm", l); lc_lookup_off(m, nm, &lo->k_norm);
      }
      snprintf(nm, sizeof(nm), "L%u.wo", l); lc_lookup_off(m, nm, &lo->wo);
      ls->k_cache = (float *)calloc((size_t)max_seq * kvd, sizeof(float));
      ls->v_cache = (float *)calloc((size_t)max_seq * kvd, sizeof(float));
      if (!ls->k_cache || !ls->v_cache) { bcir_lc_destroy(c); return NULL; }
    } else if (lo->mixer == BCIR_MIXER_DELTANET) {
      snprintf(nm, sizeof(nm), "L%u.wq", l); lc_lookup_off(m, nm, &lo->wq);
      snprintf(nm, sizeof(nm), "L%u.wk", l); lc_lookup_off(m, nm, &lo->wk);
      snprintf(nm, sizeof(nm), "L%u.wv", l); lc_lookup_off(m, nm, &lo->wv);
      snprintf(nm, sizeof(nm), "L%u.walpha", l); lc_lookup_off(m, nm, &lo->walpha);
      snprintf(nm, sizeof(nm), "L%u.balpha", l); lc_lookup_off(m, nm, &lo->balpha);
      snprintf(nm, sizeof(nm), "L%u.wbeta", l); lc_lookup_off(m, nm, &lo->wbeta);
      snprintf(nm, sizeof(nm), "L%u.bbeta", l); lc_lookup_off(m, nm, &lo->bbeta);
      snprintf(nm, sizeof(nm), "L%u.wo", l); lc_lookup_off(m, nm, &lo->wo);
      ls->rec_S = (double *)calloc(H * dh * dh, sizeof(double));
      if (!ls->rec_S) { bcir_lc_destroy(c); return NULL; }
    } else if (lo->mixer == BCIR_MIXER_KDA || lo->mixer == BCIR_MIXER_GDN2) {
      snprintf(nm, sizeof(nm), "L%u.wq", l); lc_lookup_off(m, nm, &lo->wq);
      snprintf(nm, sizeof(nm), "L%u.wk", l); lc_lookup_off(m, nm, &lo->wk);
      snprintf(nm, sizeof(nm), "L%u.wv", l); lc_lookup_off(m, nm, &lo->wv);
      snprintf(nm, sizeof(nm), "L%u.wa1", l); lc_lookup_off(m, nm, &lo->wa1);
      snprintf(nm, sizeof(nm), "L%u.wa2", l); lc_lookup_off(m, nm, &lo->wa2);
      snprintf(nm, sizeof(nm), "L%u.ba_chan", l); lc_lookup_off(m, nm, &lo->ba_chan);
      if (lo->mixer == BCIR_MIXER_KDA) {
        snprintf(nm, sizeof(nm), "L%u.wbeta", l); lc_lookup_off(m, nm, &lo->wbeta);
        snprintf(nm, sizeof(nm), "L%u.bbeta", l); lc_lookup_off(m, nm, &lo->bbeta);
      } else {
        snprintf(nm, sizeof(nm), "L%u.we1", l); lc_lookup_off(m, nm, &lo->we1);
        snprintf(nm, sizeof(nm), "L%u.we2", l); lc_lookup_off(m, nm, &lo->we2);
        snprintf(nm, sizeof(nm), "L%u.be_chan", l); lc_lookup_off(m, nm, &lo->be_chan);
        snprintf(nm, sizeof(nm), "L%u.ww1", l); lc_lookup_off(m, nm, &lo->ww1);
        snprintf(nm, sizeof(nm), "L%u.ww2", l); lc_lookup_off(m, nm, &lo->ww2);
        snprintf(nm, sizeof(nm), "L%u.bw_chan", l); lc_lookup_off(m, nm, &lo->bw_chan);
      }
      snprintf(nm, sizeof(nm), "L%u.o_norm", l); lc_lookup_off(m, nm, &lo->o_norm);
      snprintf(nm, sizeof(nm), "L%u.wo", l); lc_lookup_off(m, nm, &lo->wo);
      ls->rec_S = (double *)calloc(H * dh * dh, sizeof(double));
      if (!ls->rec_S) { bcir_lc_destroy(c); return NULL; }
    } else if (lo->mixer == BCIR_MIXER_MLA) {
      snprintf(nm, sizeof(nm), "L%u.wq_c", l); lc_lookup_off(m, nm, &lo->wq_c);
      if (spec->qk_norm) {
        snprintf(nm, sizeof(nm), "L%u.q_norm", l); lc_lookup_off(m, nm, &lo->q_norm);
      }
      if (lo->use_rope) {
        snprintf(nm, sizeof(nm), "L%u.wq_r", l); lc_lookup_off(m, nm, &lo->wq_r);
        snprintf(nm, sizeof(nm), "L%u.w_kr", l); lc_lookup_off(m, nm, &lo->w_kr);
        ls->kr_cache = (float *)calloc((size_t)max_seq * dr, sizeof(float));
        if (!ls->kr_cache) { bcir_lc_destroy(c); return NULL; }
      }
      snprintf(nm, sizeof(nm), "L%u.w_dkv", l); lc_lookup_off(m, nm, &lo->w_dkv);
      snprintf(nm, sizeof(nm), "L%u.norm_kv", l); lc_lookup_off(m, nm, &lo->norm_kv);
      snprintf(nm, sizeof(nm), "L%u.w_uk", l); lc_lookup_off(m, nm, &lo->w_uk);
      snprintf(nm, sizeof(nm), "L%u.w_uv", l); lc_lookup_off(m, nm, &lo->w_uv);
      snprintf(nm, sizeof(nm), "L%u.wo", l); lc_lookup_off(m, nm, &lo->wo);
      /* Absorbed latent cache: ONLY dc floats per token (8x-12x smaller than 2*d)! */
      ls->c_hat_cache = (float *)calloc((size_t)max_seq * dc, sizeof(float));
      if (!ls->c_hat_cache) { bcir_lc_destroy(c); return NULL; }
    }
    if (spec->gate_mode == BCIR_GATE_G1_HEADWISE) {
      snprintf(nm, sizeof(nm), "L%u.wg1", l); lc_lookup_off(m, nm, &lo->wg1);
      snprintf(nm, sizeof(nm), "L%u.bg", l); lc_lookup_off(m, nm, &lo->bg);
    } else if (spec->gate_mode == BCIR_GATE_G1_LOWRANK) {
      snprintf(nm, sizeof(nm), "L%u.wg1", l); lc_lookup_off(m, nm, &lo->wg1);
      snprintf(nm, sizeof(nm), "L%u.wg2", l); lc_lookup_off(m, nm, &lo->wg2);
      snprintf(nm, sizeof(nm), "L%u.bg", l); lc_lookup_off(m, nm, &lo->bg);
    }
    if (c->mhc_c > 1u) {
      snprintf(nm, sizeof(nm), "L%u.mhc_hres1", l); lc_lookup_off(m, nm, &lo->mhc_hres1);
      snprintf(nm, sizeof(nm), "L%u.mhc_hpre1", l); lc_lookup_off(m, nm, &lo->mhc_hpre1);
      snprintf(nm, sizeof(nm), "L%u.mhc_hpost1", l); lc_lookup_off(m, nm, &lo->mhc_hpost1);
      snprintf(nm, sizeof(nm), "L%u.mhc_hres2", l); lc_lookup_off(m, nm, &lo->mhc_hres2);
      snprintf(nm, sizeof(nm), "L%u.mhc_hpre2", l); lc_lookup_off(m, nm, &lo->mhc_hpre2);
      snprintf(nm, sizeof(nm), "L%u.mhc_hpost2", l); lc_lookup_off(m, nm, &lo->mhc_hpost2);
    }
    snprintf(nm, sizeof(nm), "L%u.norm2", l); lc_lookup_off(m, nm, &lo->norm2);
    if (spec->canon_mode >= BCIR_CANON_AC) {
      snprintf(nm, sizeof(nm), "L%u.canon_c", l); lc_lookup_off(m, nm, &lo->canon_c);
      ls->canon_c_hist = (float *)calloc(BCIR_EXT_CANON_K * d, sizeof(float));
      if (!ls->canon_c_hist) { bcir_lc_destroy(c); return NULL; }
    }
    snprintf(nm, sizeof(nm), "L%u.wgate", l); lc_lookup_off(m, nm, &lo->wgate);
    snprintf(nm, sizeof(nm), "L%u.wup", l); lc_lookup_off(m, nm, &lo->wup);
    snprintf(nm, sizeof(nm), "L%u.wdown", l); lc_lookup_off(m, nm, &lo->wdown);
  }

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
  c->q_abs = (float *)calloc(H * dc + 1u, sizeof(float));
  c->c_bar_all = (double *)calloc(H * dc + 1u, sizeof(double));
  c->c_bar_f = (float *)calloc(H * dc + 1u, sizeof(float));
  c->v_acc_all = (double *)calloc(H * dh + 1u, sizeof(double));
  c->head_ent = (double *)calloc(H, sizeof(double));
  c->head_sink = (double *)calloc(H, sizeof(double));
  c->head_far = (double *)calloc(H, sizeof(double));
  c->head_sn = (double *)calloc(H, sizeof(double));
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
  c->logits_tmp = (float *)calloc(spec->vocab, sizeof(float));
  c->kS_buf = (double *)calloc(H * dh, sizeof(double));
  if (!c->mhc_cur || !c->q_abs || !c->c_bar_all || !c->v_acc_all ||
      !c->gate_buf || !c->logits_tmp || !c->kS_buf) {
    bcir_lc_destroy(c);
    return NULL;
  }
  return c;
}

void bcir_lc_destroy(bcir_lc_ctx *c) {
  if (!c) return;
  if (c->pool) bcir_tensor_pool_stop(c->pool);
  bcir_aligned_free64(c->pool_mem);
  for (uint32_t l = 0; l < c->sp.layers; ++l) {
    free(c->lst[l].canon_a_hist);
    free(c->lst[l].canon_c_hist);
    free(c->lst[l].rec_S);
    free(c->lst[l].k_cache);
    free(c->lst[l].v_cache);
    free(c->lst[l].c_hat_cache);
    free(c->lst[l].kr_cache);
  }
  free(c->mhc_cur); free(c->mhc_mid);
  free(c->x_in); free(c->n1_raw); free(c->n1);
  free(c->x2); free(c->n2_raw); free(c->n2);
  free(c->q); free(c->k); free(c->v);
  free(c->q_r); free(c->k_r); free(c->c_raw); free(c->c_hat);
  free(c->q_abs); free(c->c_bar_all); free(c->c_bar_f); free(c->v_acc_all);
  free(c->head_ent); free(c->head_sink); free(c->head_far); free(c->head_sn);
  free(c->g_mid); free(c->g_val);
  free(c->a_mid); free(c->a_pre); free(c->e_mid); free(c->e_pre);
  free(c->w_mid); free(c->w_pre);
  free(c->alpha_buf); free(c->erase_buf); free(c->write_buf);
  free(c->ctx_raw); free(c->ctx_buf); free(c->mix_out);
  free(c->gate_buf); free(c->up_buf); free(c->hid_buf); free(c->mlp_out);
  free(c->x_final); free(c->norm_final); free(c->logits_tmp); free(c->kS_buf);
  free(c);
}

void bcir_lc_reset(bcir_lc_ctx *c) {
  if (!c) return;
  c->pos = 0u;
  size_t d = c->sp.width, H = c->sp.heads, dh = d / H;
  for (uint32_t l = 0; l < c->sp.layers; ++l) {
    layer_state *ls = &c->lst[l];
    if (ls->canon_a_hist) memset(ls->canon_a_hist, 0, BCIR_EXT_CANON_K * d * sizeof(float));
    if (ls->canon_c_hist) memset(ls->canon_c_hist, 0, BCIR_EXT_CANON_K * d * sizeof(float));
    if (ls->rec_S) memset(ls->rec_S, 0, H * dh * dh * sizeof(double));
  }
}

size_t bcir_lc_state_bytes(const bcir_lc_ctx *c, uint32_t seq_len,
                           size_t *out_kv_bytes, size_t *out_rec_bytes) {
  if (!c) return 0u;
  size_t d = c->sp.width, H = c->sp.heads, KH = c->sp.kvheads, dh = d / H;
  size_t kvd = KH * dh, dc = c->sp.mla_dc, dr = c->sp.mla_dr;
  size_t kv_b = 0u, rec_b = 0u;
  for (uint32_t l = 0; l < c->sp.layers; ++l) {
    uint32_t mx = c->loff[l].mixer;
    if (c->sp.canon_mode >= BCIR_CANON_A) rec_b += BCIR_EXT_CANON_K * d * sizeof(float);
    if (c->sp.canon_mode >= BCIR_CANON_AC) rec_b += BCIR_EXT_CANON_K * d * sizeof(float);
    if (mx == BCIR_MIXER_GQA) {
      kv_b += 2u * (size_t)seq_len * kvd * sizeof(float);
    } else if (mx == BCIR_MIXER_SWA) {
      size_t w = (seq_len < c->sp.swa_window) ? (size_t)seq_len : (size_t)c->sp.swa_window;
      kv_b += 2u * w * kvd * sizeof(float);
    } else if (mx == BCIR_MIXER_MLA) {
      kv_b += (size_t)seq_len * dc * sizeof(float);
      if (c->loff[l].use_rope) kv_b += (size_t)seq_len * dr * sizeof(float);
    } else {
      rec_b += H * dh * dh * sizeof(double);
    }
  }
  if (out_kv_bytes) *out_kv_bytes = kv_b;
  if (out_rec_bytes) *out_rec_bytes = rec_b;
  return kv_b + rec_b;
}

/* ==================== Parallel Head Workers (0-Bit Drift 1T..NT) ==================== */

typedef struct mla_head_ctx {
  const float *q_abs;     /* [H * dc] */
  const float *q_r;       /* [H * dr] or NULL */
  const float *c_hat_all; /* [max_seq * dc] */
  const float *kr_all;    /* [max_seq * dr] or NULL */
  const float *w_uv;      /* [H * dh, dc] */
  double *c_bar_all;      /* [H * dc] */
  float *c_bar_f;         /* [H * dc] */
  float *ctx_raw;         /* [H * dh] */
  double *head_ent;       /* [H] */
  double *head_sink;      /* [H] */
  double *head_far;       /* [H] */
  size_t H, dh, dc, dr;
  uint32_t pos, use_rope, far_cut;
  double scale_eff;
} mla_head_ctx;

static void mla_absorbed_head_worker(void *vctx, size_t task) {
  const mla_head_ctx *c = (const mla_head_ctx *)vctx;
  size_t h = task;
  const size_t dc = c->dc, dr = c->dr, dh = c->dh;
  const float *qh = c->q_abs + h * dc;
  const float *qrh = c->use_rope ? (c->q_r + h * dr) : NULL;
  double *cbar = c->c_bar_all + h * dc;
  float *cbar_f = c->c_bar_f + h * dc;
  const double sc = c->scale_eff;

  /* j = 0 initializes online softmax state cleanly */
  const float *c0 = c->c_hat_all;
  double s0 = lc_dot_f32_avx2(dc, qh, c0);
  if (c->use_rope) s0 += lc_dot_f32_avx2(dr, qrh, c->kr_all);
  s0 *= sc;
  double m = s0, Z = 1.0, W_ent = 0.0, e0 = 1.0;
  double Z_far = (0u < c->far_cut) ? 1.0 : 0.0;
  for (size_t i = 0; i < dc; ++i) cbar[i] = (double)c0[i];

  for (uint32_t j = 1u; j <= c->pos; ++j) {
    const float *cj = c->c_hat_all + (size_t)j * dc;
    double s = lc_dot_f32_avx2(dc, qh, cj);
    if (c->use_rope) s += lc_dot_f32_avx2(dr, qrh, c->kr_all + (size_t)j * dr);
    s *= sc;
    if (s > m) {
      double alpha = exp(m - s);
      W_ent = alpha * (W_ent + Z * (m - s));
      Z = alpha * Z + 1.0;
      e0 *= alpha;
      Z_far = alpha * Z_far + ((j < c->far_cut) ? 1.0 : 0.0);
      lc_axpy_f32_to_f64(dc, alpha, 1.0, cj, cbar);
      m = s;
    } else {
      double w = exp(s - m);
      W_ent += w * (s - m);
      Z += w;
      if (j < c->far_cut) Z_far += w;
      lc_axpy_f32_to_f64(dc, 1.0, w, cj, cbar);
    }
  }
  double invZ = 1.0 / Z;
  double ent = log(Z) - W_ent * invZ;
  if (ent < 0.0) ent = 0.0;
  c->head_ent[h] = ent;
  c->head_sink[h] = e0 * invZ;
  c->head_far[h] = Z_far * invZ;
  for (size_t i = 0; i < dc; ++i) cbar_f[i] = (float)(cbar[i] * invZ);

  /* Project latent expectation back into head value space: y_h = W_UV_h * c_bar_f */
  const float *wuv_h = c->w_uv + (h * dh) * dc;
  float *yh = c->ctx_raw + h * dh;
  lc_matvec_rows(0u, dh, dc, wuv_h, cbar_f, yh);
}

typedef struct gqa_head_ctx {
  const float *q;         /* [H * dh] */
  const float *k_cache;   /* [max_seq * kvd] */
  const float *v_cache;   /* [max_seq * kvd] */
  double *v_acc_all;      /* [H * dh] */
  float *ctx_raw;         /* [H * dh] */
  double *head_ent;
  double *head_sink;
  double *head_far;
  size_t H, KH, dh, kvd;
  uint32_t j0, pos, far_cut;
  double scale_eff;
} gqa_head_ctx;

static void gqa_head_worker(void *vctx, size_t task) {
  const gqa_head_ctx *c = (const gqa_head_ctx *)vctx;
  size_t h = task;
  size_t gsize = c->H / c->KH;
  size_t kh = h / gsize;
  const size_t dh = c->dh, kvd = c->kvd;
  const float *qh = c->q + h * dh;
  double *vacc = c->v_acc_all + h * dh;
  const double sc = c->scale_eff;

  uint32_t j0 = c->j0;
  const float *k0 = c->k_cache + (size_t)j0 * kvd + kh * dh;
  const float *v0 = c->v_cache + (size_t)j0 * kvd + kh * dh;
  double s0 = lc_dot_f32_avx2(dh, qh, k0) * sc;
  double m = s0, Z = 1.0, W_ent = 0.0;
  double e0 = (j0 == 0u) ? 1.0 : 0.0;
  double Z_far = (j0 < c->far_cut) ? 1.0 : 0.0;
  for (size_t a = 0; a < dh; ++a) vacc[a] = (double)v0[a];

  for (uint32_t j = j0 + 1u; j <= c->pos; ++j) {
    const float *kj = c->k_cache + (size_t)j * kvd + kh * dh;
    const float *vj = c->v_cache + (size_t)j * kvd + kh * dh;
    double s = lc_dot_f32_avx2(dh, qh, kj) * sc;
    if (s > m) {
      double alpha = exp(m - s);
      W_ent = alpha * (W_ent + Z * (m - s));
      Z = alpha * Z + 1.0;
      e0 *= alpha;
      Z_far = alpha * Z_far + ((j < c->far_cut) ? 1.0 : 0.0);
      lc_axpy_f32_to_f64(dh, alpha, 1.0, vj, vacc);
      m = s;
    } else {
      double w = exp(s - m);
      W_ent += w * (s - m);
      Z += w;
      if (j < c->far_cut) Z_far += w;
      lc_axpy_f32_to_f64(dh, 1.0, w, vj, vacc);
    }
  }
  double invZ = 1.0 / Z;
  double ent = log(Z) - W_ent * invZ;
  if (ent < 0.0) ent = 0.0;
  c->head_ent[h] = ent;
  c->head_sink[h] = e0 * invZ;
  c->head_far[h] = Z_far * invZ;
  float *yh = c->ctx_raw + h * dh;
  for (size_t a = 0; a < dh; ++a) yh[a] = (float)(vacc[a] * invZ);
}

typedef struct gdn_head_ctx {
  const float *q, *k, *v, *alpha_buf, *erase_buf, *write_buf, *o_norm;
  double *rec_S;
  double *kS_buf;
  float *ctx_raw;
  double *head_sn;
  size_t H, dh;
  double eps;
  int is_g2;
} gdn_head_ctx;

static void gdn_head_worker(void *vctx, size_t task) {
  const gdn_head_ctx *c = (const gdn_head_ctx *)vctx;
  size_t h = task, dh = c->dh;
  double *S = c->rec_S + h * dh * dh;
  double *kS = c->kS_buf + h * dh;
  const float *qh = c->q + h * dh, *kh = c->k + h * dh, *vh = c->v + h * dh;
  const float *alh = c->alpha_buf + h * dh;
  const float *erh = c->is_g2 ? (c->erase_buf + h * dh) : NULL;
  const float *wrh = c->is_g2 ? (c->write_buf + h * dh) : NULL;
  double bt_s = c->is_g2 ? 0.0 : (double)c->erase_buf[h];

  memset(kS, 0, dh * sizeof(double));
  for (size_t a = 0; a < dh; ++a) {
    double coeff = (c->is_g2 ? (double)erh[a] : bt_s) * (double)kh[a] * (double)alh[a];
    const double *Sa = S + a * dh;
    for (size_t j = 0; j < dh; ++j) kS[j] += coeff * Sa[j];
  }

  double sn = 0.0;
  for (size_t a = 0; a < dh; ++a) {
    double ala = (double)alh[a], ka = (double)kh[a];
    double *Sa = S + a * dh;
    for (size_t j = 0; j < dh; ++j) {
      double wd = c->is_g2 ? (double)wrh[j] : bt_s;
      double nv = ala * Sa[j] - ka * kS[j] + ka * wd * (double)vh[j];
      Sa[j] = nv;
      sn += nv * nv;
    }
  }
  c->head_sn[h] = sqrt(sn);

  float *yh = c->ctx_raw + h * dh;
  for (size_t j = 0; j < dh; ++j) {
    double acc = 0.0;
    for (size_t a = 0; a < dh; ++a) acc += (double)qh[a] * S[a * dh + j];
    yh[j] = (float)acc;
  }
  lc_rmsnorm(dh, yh, c->o_norm, c->eps, yh);
}

/* ==================== Core Single-Token Incremental Forward ==================== */

static int bcir_lc_step_internal(bcir_lc_ctx *c, uint32_t token_id,
                                 const bcir_lc_attn_cfg *cfg,
                                 float *out_logits,
                                 int prefix_skip_final_attn) {
  if (!c || token_id >= c->sp.vocab || c->pos >= c->max_seq) return 1;
  const uint32_t pos = c->pos;
  const size_t d = c->sp.width, H = c->sp.heads, KH = c->sp.kvheads, dh = d / H;
  const size_t kvd = KH * dh, ff = c->sp.ff, V = c->sp.vocab;
  const size_t dc = c->sp.mla_dc, dr = c->sp.mla_dr, rg = c->gate_rank, mC = c->mhc_c;
  const double eps = c->sp.rms_eps;
  const float *W = c->W;
  const double rope_base = (cfg && cfg->rope_base_override > 0.0) ? cfg->rope_base_override : c->sp.rope_base;
  const uint32_t far_thresh = (cfg && cfg->far_dist_thresh > 0u) ? cfg->far_dist_thresh : 512u;
  const uint32_t far_cut = (pos > far_thresh) ? (pos - far_thresh) : 0u;
  const double tmult = lc_temp_mult(pos, cfg);

  double t_step0 = lc_now_ms();
  double scan_ms = 0.0;

  c->last_attn_ent_sum = 0.0;
  c->last_attn_sink_sum = 0.0;
  c->last_attn_far_sum = 0.0;
  c->last_attn_heads = 0u;
  c->last_gdn_norm_max = 0.0;
  c->last_gdn_norm_sum = 0.0;
  c->last_gdn_heads = 0u;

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
    int skip_last = (prefix_skip_final_attn != 0 && l + 1u == c->sp.layers &&
                     (lo->mixer == BCIR_MIXER_MLA || lo->mixer == BCIR_MIXER_GQA ||
                      lo->mixer == BCIR_MIXER_SWA));

    if (mC > 1u) {
      lc_mhc_sinkhorn(mC, W + lo->mhc_hres1, hres1);
      for (size_t s = 0; s < mC; ++s) {
        hpre1[s] = lc_sigmoid_d((double)W[lo->mhc_hpre1 + s]);
        hpost1[s] = 2.0 * lc_sigmoid_d((double)W[lo->mhc_hpost1 + s]);
      }
      for (size_t j = 0; j < d; ++j) {
        double acc = 0.0;
        for (size_t s = 0; s < mC; ++s) acc += hpre1[s] * (double)c->mhc_cur[s * d + j];
        c->x_in[j] = (float)acc;
      }
    }

    lc_rmsnorm(d, c->x_in, W + lo->norm1, eps, c->n1_raw);
    if (c->sp.canon_mode >= BCIR_CANON_A) {
      lc_canon_step(d, pos, c->n1_raw, W + lo->canon_a, ls->canon_a_hist, c->n1);
    } else {
      memcpy(c->n1, c->n1_raw, d * sizeof(float));
    }

    if (lo->mixer == BCIR_MIXER_GQA || lo->mixer == BCIR_MIXER_SWA) {
      lc_matvec(c->pool, kvd, d, W + lo->wk, c->n1, c->k);
      lc_matvec(c->pool, kvd, d, W + lo->wv, c->n1, c->v);
      if (c->sp.qk_norm) {
        for (size_t h = 0; h < KH; ++h)
          lc_rmsnorm(dh, c->k + h * dh, W + lo->k_norm, eps, c->k + h * dh);
      }
      if (lo->use_rope) {
        lc_apply_rope_vec(pos, KH, dh, rope_base, c->k);
      }
      memcpy(ls->k_cache + (size_t)pos * kvd, c->k, kvd * sizeof(float));
      memcpy(ls->v_cache + (size_t)pos * kvd, c->v, kvd * sizeof(float));
      if (skip_last) {
        double dt = lc_now_ms() - t_step0;
        c->last_attn_scan_ms = scan_ms;
        c->last_proj_ms = (dt > scan_ms) ? (dt - scan_ms) : 0.0;
        c->pos++;
        return 0;
      }
      lc_matvec(c->pool, d, d, W + lo->wq, c->n1, c->q);
      if (c->sp.qk_norm) {
        for (size_t h = 0; h < H; ++h)
          lc_rmsnorm(dh, c->q + h * dh, W + lo->q_norm, eps, c->q + h * dh);
      }
      if (lo->use_rope) {
        lc_apply_rope_vec(pos, H, dh, rope_base, c->q);
      }
      uint32_t j0 = 0u;
      if (lo->mixer == BCIR_MIXER_SWA && pos + 1u > c->sp.swa_window) {
        j0 = pos + 1u - c->sp.swa_window;
      }
      double ts0 = lc_now_ms();
      gqa_head_ctx gc = {
        c->q, ls->k_cache, ls->v_cache, c->v_acc_all, c->ctx_raw,
        c->head_ent, c->head_sink, c->head_far,
        H, KH, dh, kvd, j0, pos, far_cut,
        (1.0 / sqrt((double)dh)) * (lo->use_rope ? 1.0 : tmult)
      };
      if (c->pool && pos >= 64u) bcir_tensor_pool_run(c->pool, gqa_head_worker, &gc, H);
      else for (size_t h = 0; h < H; ++h) gqa_head_worker(&gc, h);
      scan_ms += lc_now_ms() - ts0;
      for (size_t h = 0; h < H; ++h) {
        c->last_attn_ent_sum += c->head_ent[h];
        c->last_attn_sink_sum += c->head_sink[h];
        c->last_attn_far_sum += c->head_far[h];
      }
      c->last_attn_heads += H;
    } else if (lo->mixer == BCIR_MIXER_DELTANET) {
      lc_matvec(c->pool, d, d, W + lo->wq, c->n1, c->q);
      lc_matvec(c->pool, d, d, W + lo->wk, c->n1, c->k);
      lc_matvec(c->pool, d, d, W + lo->wv, c->n1, c->v);
      for (size_t h = 0; h < H; ++h) {
        lc_l2norm(dh, c->q + h * dh, c->q + h * dh);
        lc_l2norm(dh, c->k + h * dh, c->k + h * dh);
      }
      lc_matvec(NULL, H, d, W + lo->walpha, c->n1, c->a_pre);
      lc_matvec(NULL, H, d, W + lo->wbeta, c->n1, c->e_pre);
      const float *ba = W + lo->balpha, *bb = W + lo->bbeta;
      for (size_t h = 0; h < H; ++h) {
        double al = (double)lc_sigmoid_f(c->a_pre[h] + ba[h]);
        double be = (double)lc_sigmoid_f(c->e_pre[h] + bb[h]);
        double *S = ls->rec_S + h * dh * dh;
        double *kS = c->kS_buf + h * dh;
        const float *qh = c->q + h * dh, *kh = c->k + h * dh, *vh = c->v + h * dh;
        memset(kS, 0, dh * sizeof(double));
        for (size_t a = 0; a < dh; ++a) {
          double c_a = (double)kh[a] * al;
          for (size_t j = 0; j < dh; ++j) kS[j] += c_a * S[a * dh + j];
        }
        double sn = 0.0;
        for (size_t a = 0; a < dh; ++a) {
          double ka = (double)kh[a];
          for (size_t j = 0; j < dh; ++j) {
            double nv = al * S[a * dh + j] + be * ka * ((double)vh[j] - kS[j]);
            S[a * dh + j] = nv;
            sn += nv * nv;
          }
        }
        double rn = sqrt(sn);
        if (rn > c->last_gdn_norm_max) c->last_gdn_norm_max = rn;
        c->last_gdn_norm_sum += rn;
        c->last_gdn_heads++;
        float *yh = c->ctx_raw + h * dh;
        for (size_t j = 0; j < dh; ++j) {
          double acc = 0.0;
          for (size_t a = 0; a < dh; ++a) acc += (double)qh[a] * S[a * dh + j];
          yh[j] = (float)acc;
        }
      }
    } else if (lo->mixer == BCIR_MIXER_KDA || lo->mixer == BCIR_MIXER_GDN2) {
      int is_g2 = (lo->mixer == BCIR_MIXER_GDN2);
      lc_matvec(c->pool, d, d, W + lo->wq, c->n1, c->q);
      lc_matvec(c->pool, d, d, W + lo->wk, c->n1, c->k);
      lc_matvec(c->pool, d, d, W + lo->wv, c->n1, c->v);
      for (size_t h = 0; h < H; ++h) {
        lc_l2norm(dh, c->q + h * dh, c->q + h * dh);
        lc_l2norm(dh, c->k + h * dh, c->k + h * dh);
      }
      lc_matvec(NULL, rg, d, W + lo->wa1, c->n1, c->a_mid);
      lc_matvec(NULL, d, rg, W + lo->wa2, c->a_mid, c->a_pre);
      const float *bac = W + lo->ba_chan;
      for (size_t j = 0; j < d; ++j) c->alpha_buf[j] = lc_sigmoid_f(c->a_pre[j] + bac[j]);
      if (is_g2) {
        lc_matvec(NULL, rg, d, W + lo->we1, c->n1, c->e_mid);
        lc_matvec(NULL, d, rg, W + lo->we2, c->e_mid, c->e_pre);
        const float *bec = W + lo->be_chan;
        for (size_t j = 0; j < d; ++j) c->erase_buf[j] = lc_sigmoid_f(c->e_pre[j] + bec[j]);
        lc_matvec(NULL, rg, d, W + lo->ww1, c->n1, c->w_mid);
        lc_matvec(NULL, d, rg, W + lo->ww2, c->w_mid, c->w_pre);
        const float *bwc = W + lo->bw_chan;
        for (size_t j = 0; j < d; ++j) c->write_buf[j] = lc_sigmoid_f(c->w_pre[j] + bwc[j]);
      } else {
        lc_matvec(NULL, H, d, W + lo->wbeta, c->n1, c->e_pre);
        const float *bb = W + lo->bbeta;
        for (size_t h = 0; h < H; ++h) c->erase_buf[h] = lc_sigmoid_f(c->e_pre[h] + bb[h]);
      }
      gdn_head_ctx gc = {
        c->q, c->k, c->v, c->alpha_buf, c->erase_buf, c->write_buf, W + lo->o_norm,
        ls->rec_S, c->kS_buf, c->ctx_raw, c->head_sn, H, dh, eps, is_g2
      };
      if (c->pool && H >= 8u) bcir_tensor_pool_run(c->pool, gdn_head_worker, &gc, H);
      else for (size_t h = 0; h < H; ++h) gdn_head_worker(&gc, h);
      for (size_t h = 0; h < H; ++h) {
        if (c->head_sn[h] > c->last_gdn_norm_max) c->last_gdn_norm_max = c->head_sn[h];
        c->last_gdn_norm_sum += c->head_sn[h];
      }
      c->last_gdn_heads += H;
    } else if (lo->mixer == BCIR_MIXER_MLA) {
      lc_matvec(NULL, dc, d, W + lo->w_dkv, c->n1, c->c_raw);
      lc_rmsnorm(dc, c->c_raw, W + lo->norm_kv, eps, c->c_hat);
      /* Store ONLY compressed latent c_hat[dc] (8x-12x KV cache reduction!) */
      memcpy(ls->c_hat_cache + (size_t)pos * dc, c->c_hat, dc * sizeof(float));
      if (lo->use_rope) {
        lc_matvec(NULL, dr, d, W + lo->w_kr, c->n1, c->k_r);
        lc_apply_rope_vec(pos, 1u, dr, rope_base, c->k_r);
        memcpy(ls->kr_cache + (size_t)pos * dr, c->k_r, dr * sizeof(float));
      }
      if (skip_last) {
        double dt = lc_now_ms() - t_step0;
        c->last_attn_scan_ms = scan_ms;
        c->last_proj_ms = (dt > scan_ms) ? (dt - scan_ms) : 0.0;
        c->pos++;
        return 0;
      }
      lc_matvec(c->pool, d, d, W + lo->wq_c, c->n1, c->q);
      if (c->sp.qk_norm) {
        for (size_t h = 0; h < H; ++h)
          lc_rmsnorm(dh, c->q + h * dh, W + lo->q_norm, eps, c->q + h * dh);
      }
      if (lo->use_rope) {
        lc_matvec(NULL, H * dr, d, W + lo->wq_r, c->n1, c->q_r);
        lc_apply_rope_vec(pos, H, dr, rope_base, c->q_r);
      }
      /* Absorb W_UK^T into q per head: q_abs[h, c] = sum_a q[h, a] * W_UK[(h*dh+a)*dc + c] */
      const float *w_uk = W + lo->w_uk;
      for (size_t h = 0; h < H; ++h) {
        const float *qh = c->q + h * dh;
        float *qah = c->q_abs + h * dc;
        const float *wuk_h = w_uk + (h * dh) * dc;
        for (size_t k = 0; k < dc; ++k) {
          double acc = 0.0;
          for (size_t a = 0; a < dh; ++a) acc += (double)qh[a] * (double)wuk_h[a * dc + k];
          qah[k] = (float)acc;
        }
      }
      double ts0 = lc_now_ms();
      double scale_eff = (1.0 / sqrt((double)(dh + (lo->use_rope ? dr : 0u)))) *
                         (lo->use_rope ? 1.0 : tmult);
      mla_head_ctx mc = {
        c->q_abs, lo->use_rope ? c->q_r : NULL,
        ls->c_hat_cache, lo->use_rope ? ls->kr_cache : NULL,
        W + lo->w_uv, c->c_bar_all, c->c_bar_f, c->ctx_raw,
        c->head_ent, c->head_sink, c->head_far,
        H, dh, dc, dr, pos, lo->use_rope, far_cut, scale_eff
      };
      if (c->pool && pos >= 64u) bcir_tensor_pool_run(c->pool, mla_absorbed_head_worker, &mc, H);
      else for (size_t h = 0; h < H; ++h) mla_absorbed_head_worker(&mc, h);
      scan_ms += lc_now_ms() - ts0;
      for (size_t h = 0; h < H; ++h) {
        c->last_attn_ent_sum += c->head_ent[h];
        c->last_attn_sink_sum += c->head_sink[h];
        c->last_attn_far_sum += c->head_far[h];
      }
      c->last_attn_heads += H;
    }

    if (c->sp.gate_mode == BCIR_GATE_G1_HEADWISE) {
      lc_matvec(NULL, H, d, W + lo->wg1, c->n1, c->g_val);
      const float *bg = W + lo->bg;
      for (size_t h = 0; h < H; ++h) {
        float gv = lc_sigmoid_f(c->g_val[h] + bg[h]);
        for (size_t k = 0; k < dh; ++k) c->ctx_buf[h * dh + k] = c->ctx_raw[h * dh + k] * gv;
      }
    } else if (c->sp.gate_mode == BCIR_GATE_G1_LOWRANK) {
      lc_matvec(NULL, rg, d, W + lo->wg1, c->n1, c->g_mid);
      lc_matvec(NULL, d, rg, W + lo->wg2, c->g_mid, c->g_val);
      const float *bg = W + lo->bg;
      for (size_t j = 0; j < d; ++j) c->ctx_buf[j] = c->ctx_raw[j] * lc_sigmoid_f(c->g_val[j] + bg[j]);
    } else {
      memcpy(c->ctx_buf, c->ctx_raw, d * sizeof(float));
    }

    lc_matvec(c->pool, d, d, W + lo->wo, c->ctx_buf, c->mix_out);
    if (mC > 1u) {
      lc_mhc_sinkhorn(mC, W + lo->mhc_hres2, hres2);
      for (size_t s = 0; s < mC; ++s) {
        hpre2[s] = lc_sigmoid_d((double)W[lo->mhc_hpre2 + s]);
        hpost2[s] = 2.0 * lc_sigmoid_d((double)W[lo->mhc_hpost2 + s]);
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

    lc_rmsnorm(d, c->x2, W + lo->norm2, eps, c->n2_raw);
    if (c->sp.canon_mode >= BCIR_CANON_AC) {
      lc_canon_step(d, pos, c->n2_raw, W + lo->canon_c, ls->canon_c_hist, c->n2);
    } else {
      memcpy(c->n2, c->n2_raw, d * sizeof(float));
    }
    lc_matvec(c->pool, ff, d, W + lo->wgate, c->n2, c->gate_buf);
    lc_matvec(c->pool, ff, d, W + lo->wup, c->n2, c->up_buf);
    for (size_t j = 0; j < ff; ++j) {
      float g = c->gate_buf[j];
      c->hid_buf[j] = (g * lc_sigmoid_f(g)) * c->up_buf[j];
    }
    lc_matvec(c->pool, d, ff, W + lo->wdown, c->hid_buf, c->mlp_out);

    if (mC > 1u) {
      for (size_t r = 0; r < mC; ++r) {
        for (size_t j = 0; j < d; ++j) {
          double acc = hpost2[r] * (double)c->mlp_out[j];
          for (size_t s = 0; s < mC; ++s) acc += hres2[r * mC + s] * (double)c->mhc_mid[s * d + j];
          c->mhc_cur[r * d + j] = (float)acc;
        }
      }
    } else {
      for (size_t j = 0; j < d; ++j) c->x_in[j] = c->x2[j] + c->mlp_out[j];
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
  lc_rmsnorm(d, c->x_final, W + c->off_final_norm, eps, c->norm_final);
  float *dst_logits = out_logits ? out_logits : c->logits_tmp;
  lc_matvec(c->pool, V, d, W + c->off_lm_head, c->norm_final, dst_logits);

  double dt = lc_now_ms() - t_step0;
  c->last_attn_scan_ms = scan_ms;
  c->last_proj_ms = (dt > scan_ms) ? (dt - scan_ms) : 0.0;
  c->pos++;
  return 0;
}

int bcir_lc_step(bcir_lc_ctx *c, uint32_t token_id,
                 const bcir_lc_attn_cfg *cfg,
                 float *out_logits) {
  return bcir_lc_step_internal(c, token_id, cfg, out_logits, 0);
}

static int lc_score_logits(const float *logits, size_t V, uint32_t target,
                           double *out_ce, double *out_prob, int *out_hit, uint64_t *out_nf) {
  if (target >= V) {
    if (out_nf) (*out_nf)++;
    if (out_ce) *out_ce = (double)NAN;
    if (out_prob) *out_prob = (double)NAN;
    if (out_hit) *out_hit = 0;
    return 1;
  }
  double mx = -INFINITY;
  uint32_t argmax = 0u;
  int bad = 0;
  for (size_t v = 0; v < V; ++v) {
    double lv = (double)logits[v];
    if (!isfinite(lv)) { bad = 1; break; }
    if (lv > mx) { mx = lv; argmax = (uint32_t)v; }
  }
  if (bad || !isfinite(mx)) {
    if (out_nf) (*out_nf)++;
    if (out_ce) *out_ce = (double)NAN;
    if (out_prob) *out_prob = (double)NAN;
    if (out_hit) *out_hit = 0;
    return 1;
  }
  double z = 0.0;
  for (size_t v = 0; v < V; ++v) z += exp((double)logits[v] - mx);
  double lse = mx + log(z);
  double ce = lse - (double)logits[target];
  double prob = exp(-ce);
  if (!isfinite(ce) || !isfinite(prob)) {
    if (out_nf) (*out_nf)++;
    if (out_ce) *out_ce = (double)NAN;
    if (out_prob) *out_prob = (double)NAN;
    if (out_hit) *out_hit = 0;
    return 1;
  }
  if (out_ce) *out_ce = ce;
  if (out_prob) *out_prob = prob;
  if (out_hit) *out_hit = (argmax == target) ? 1 : 0;
  return 0;
}

/* ==================== High-Level Long-Context Evaluators ==================== */

int bcir_lc_eval_stream(bcir_lc_ctx *c,
                        const uint32_t *tokens,
                        const uint32_t *targets,
                        uint32_t n_tokens,
                        uint32_t eval_start,
                        const bcir_lc_attn_cfg *cfg,
                        uint32_t n_buckets,
                        const uint32_t *bucket_edges,
                        double *out_bucket_ce,
                        double *out_bucket_acc,
                        uint64_t *out_bucket_cnt,
                        bcir_lc_stream_metrics *out_metrics) {
  if (!c || !tokens || !targets || n_tokens == 0u || n_tokens > c->max_seq) return 1;
  bcir_lc_reset(c);
  if (n_buckets > 0u && bucket_edges && out_bucket_ce && out_bucket_acc && out_bucket_cnt) {
    memset(out_bucket_ce, 0, n_buckets * sizeof(double));
    memset(out_bucket_acc, 0, n_buckets * sizeof(double));
    memset(out_bucket_cnt, 0, n_buckets * sizeof(uint64_t));
  }
  double ce_sum = 0.0, ent_sum = 0.0, sink_sum = 0.0, far_sum = 0.0;
  double max_sn = 0.0, final_sn = 0.0, scan_ms = 0.0, proj_ms = 0.0;
  uint64_t hits = 0u, ev_cnt = 0u, attn_h_cnt = 0u, nf = 0u;
  double t0 = lc_now_ms();

  for (uint32_t i = 0; i < n_tokens; ++i) {
    int skip_last = (i + BCIR_EXT_CANON_K <= eval_start) ? 1 : 0;
    if (bcir_lc_step_internal(c, tokens[i], cfg, c->logits_tmp, skip_last) != 0) return 2;
    scan_ms += c->last_attn_scan_ms;
    proj_ms += c->last_proj_ms;
    if (c->last_gdn_norm_max > max_sn) max_sn = c->last_gdn_norm_max;
    if (c->last_gdn_heads > 0u) final_sn = c->last_gdn_norm_sum / (double)c->last_gdn_heads;
    if (i >= eval_start && targets[i] != BCIR_EXT_IGNORE && targets[i] < c->sp.vocab) {
      double ce = 0.0;
      int hit = 0;
      (void)lc_score_logits(c->logits_tmp, c->sp.vocab, targets[i], &ce, NULL, &hit, &nf);
      ce_sum += ce;
      hits += (uint64_t)hit;
      ev_cnt++;
      ent_sum += c->last_attn_ent_sum;
      sink_sum += c->last_attn_sink_sum;
      far_sum += c->last_attn_far_sum;
      attn_h_cnt += c->last_attn_heads;
      if (n_buckets > 0u && bucket_edges && out_bucket_ce && out_bucket_acc && out_bucket_cnt) {
        for (uint32_t b = 0; b < n_buckets; ++b) {
          if (i >= bucket_edges[b] && i < bucket_edges[b + 1u]) {
            out_bucket_ce[b] += ce;
            out_bucket_acc[b] += (double)hit;
            out_bucket_cnt[b]++;
            break;
          }
        }
      }
    }
  }
  double total_ms = lc_now_ms() - t0;
  if (n_buckets > 0u && out_bucket_ce && out_bucket_acc && out_bucket_cnt) {
    for (uint32_t b = 0; b < n_buckets; ++b) {
      if (out_bucket_cnt[b] > 0u) {
        out_bucket_ce[b] /= (double)out_bucket_cnt[b];
        out_bucket_acc[b] /= (double)out_bucket_cnt[b];
      }
    }
  }
  if (out_metrics) {
    memset(out_metrics, 0, sizeof(*out_metrics));
    out_metrics->ce = (nf > 0u) ? (double)NAN : (ev_cnt > 0u ? (ce_sum / (double)ev_cnt) : 0.0);
    out_metrics->accuracy = ev_cnt > 0u ? ((double)hits / (double)ev_cnt) : 0.0;
    out_metrics->mean_attn_entropy = attn_h_cnt > 0u ? (ent_sum / (double)attn_h_cnt) : 0.0;
    out_metrics->mean_attn_sink = attn_h_cnt > 0u ? (sink_sum / (double)attn_h_cnt) : 0.0;
    out_metrics->mean_far_attn_mass = attn_h_cnt > 0u ? (far_sum / (double)attn_h_cnt) : 0.0;
    out_metrics->max_gdn_state_norm = max_sn;
    out_metrics->final_gdn_state_norm = final_sn;
    out_metrics->total_ms = total_ms;
    out_metrics->attn_scan_ms = scan_ms;
    out_metrics->proj_ms = proj_ms;
    out_metrics->state_bytes = bcir_lc_state_bytes(c, n_tokens,
                                                   &out_metrics->kv_cache_bytes,
                                                   &out_metrics->rec_state_bytes);
    out_metrics->evaluated_tokens = ev_cnt;
    out_metrics->nonfinite = nf;
  }
  return 0;
}

/* FNV-1a hash table to locate previous exact needle_len-byte n-grams in O(1),
 * optionally scoring continuous position buckets in the same single pass. */
int bcir_lc_eval_stream_and_copy(bcir_lc_ctx *c,
                                 const uint32_t *tokens,
                                 uint32_t n_tokens,
                                 uint32_t needle_len,
                                 uint32_t min_dist,
                                 uint32_t n_dist_buckets,
                                 const uint32_t *dist_edges,
                                 uint32_t n_pos_buckets,
                                 const uint32_t *pos_edges,
                                 const bcir_lc_attn_cfg *cfg,
                                 double *out_dist_acc,
                                 double *out_dist_prob,
                                 double *out_dist_ce,
                                 uint64_t *out_dist_cnt,
                                 double *out_pos_ce,
                                 double *out_pos_acc,
                                 uint64_t *out_pos_cnt,
                                 bcir_lc_stream_metrics *out_metrics) {
  if (!c || !tokens || n_tokens <= needle_len + 1u || n_tokens > c->max_seq ||
      needle_len < 4u || n_dist_buckets == 0u || !dist_edges ||
      !out_dist_acc || !out_dist_prob || !out_dist_ce || !out_dist_cnt) {
    return 1;
  }
  memset(out_dist_acc, 0, n_dist_buckets * sizeof(double));
  memset(out_dist_prob, 0, n_dist_buckets * sizeof(double));
  memset(out_dist_ce, 0, n_dist_buckets * sizeof(double));
  memset(out_dist_cnt, 0, n_dist_buckets * sizeof(uint64_t));
  int do_pos = (n_pos_buckets > 0u && pos_edges && out_pos_ce && out_pos_acc && out_pos_cnt);
  if (do_pos) {
    memset(out_pos_ce, 0, n_pos_buckets * sizeof(double));
    memset(out_pos_acc, 0, n_pos_buckets * sizeof(double));
    memset(out_pos_cnt, 0, n_pos_buckets * sizeof(uint64_t));
  }

  /* Open-addressed hash table storing most recent start index + 1 for each n-gram */
  size_t hcap = 1u;
  while (hcap < (size_t)n_tokens * 4u) hcap <<= 1u;
  uint32_t *ht_pos = (uint32_t *)calloc(hcap, sizeof(uint32_t));
  if (!ht_pos) return 2;

  bcir_lc_reset(c);
  double ce_sum = 0.0, ent_sum = 0.0, sink_sum = 0.0, far_sum = 0.0;
  double max_sn = 0.0, final_sn = 0.0, scan_ms = 0.0, proj_ms = 0.0;
  uint64_t hits = 0u, ev_cnt = 0u, attn_h_cnt = 0u, nf = 0u;
  double t0 = lc_now_ms();

  for (uint32_t i = 0; i + 1u < n_tokens; ++i) {
    if (bcir_lc_step_internal(c, tokens[i], cfg, c->logits_tmp, 0) != 0) { free(ht_pos); return 3; }
    scan_ms += c->last_attn_scan_ms;
    proj_ms += c->last_proj_ms;
    if (c->last_gdn_norm_max > max_sn) max_sn = c->last_gdn_norm_max;
    if (c->last_gdn_heads > 0u) final_sn = c->last_gdn_norm_sum / (double)c->last_gdn_heads;

    uint32_t tgt = tokens[i + 1u];
    double ce = 0.0, prob = 0.0;
    int hit = 0;
    (void)lc_score_logits(c->logits_tmp, c->sp.vocab, tgt, &ce, &prob, &hit, &nf);
    ce_sum += ce;
    hits += (uint64_t)hit;
    ev_cnt++;
    ent_sum += c->last_attn_ent_sum;
    sink_sum += c->last_attn_sink_sum;
    far_sum += c->last_attn_far_sum;
    attn_h_cnt += c->last_attn_heads;

    if (do_pos) {
      for (uint32_t b = 0; b < n_pos_buckets; ++b) {
        if (i >= pos_edges[b] && i < pos_edges[b + 1u]) {
          out_pos_ce[b] += ce;
          out_pos_acc[b] += (double)hit;
          out_pos_cnt[b]++;
          break;
        }
      }
    }

    /* Check whether suffix tokens[i + 1 - needle_len .. i] appeared earlier */
    if (i + 1u >= needle_len) {
      uint32_t st = i + 1u - needle_len;
      uint64_t h = 14695981039346656037ULL;
      for (uint32_t k = 0; k < needle_len; ++k) {
        h ^= (uint64_t)(tokens[st + k] & 0xFFu);
        h *= 1099511628211ULL;
      }
      size_t slot = (size_t)(h & (hcap - 1u));
      uint32_t prev_st_plus1 = 0u;
      for (size_t step = 0; step < hcap; ++step) {
        uint32_t cur = ht_pos[slot];
        if (cur == 0u) {
          ht_pos[slot] = st + 1u;
          break;
        }
        uint32_t pst = cur - 1u;
        int eq = 1;
        for (uint32_t k = 0; k < needle_len; ++k) {
          if (tokens[pst + k] != tokens[st + k]) { eq = 0; break; }
        }
        if (eq) {
          prev_st_plus1 = cur;
          ht_pos[slot] = st + 1u; /* update to most recent occurrence */
          break;
        }
        slot = (slot + 1u) & (hcap - 1u);
      }
      if (prev_st_plus1 > 0u) {
        uint32_t pst = prev_st_plus1 - 1u;
        uint32_t dist = st - pst;
        /* Only score true copy-recall cases where the continuation byte also matched! */
        if (dist >= min_dist && tokens[pst + needle_len] == tgt) {
          for (uint32_t b = 0; b < n_dist_buckets; ++b) {
            if (dist >= dist_edges[b] && dist < dist_edges[b + 1u]) {
              out_dist_acc[b] += (double)hit;
              out_dist_prob[b] += prob;
              out_dist_ce[b] += ce;
              out_dist_cnt[b]++;
              break;
            }
          }
        }
      }
    }
  }
  free(ht_pos);
  double total_ms = lc_now_ms() - t0;
  for (uint32_t b = 0; b < n_dist_buckets; ++b) {
    if (out_dist_cnt[b] > 0u) {
      out_dist_acc[b] /= (double)out_dist_cnt[b];
      out_dist_prob[b] /= (double)out_dist_cnt[b];
      out_dist_ce[b] /= (double)out_dist_cnt[b];
    }
  }
  if (do_pos) {
    for (uint32_t b = 0; b < n_pos_buckets; ++b) {
      if (out_pos_cnt[b] > 0u) {
        out_pos_ce[b] /= (double)out_pos_cnt[b];
        out_pos_acc[b] /= (double)out_pos_cnt[b];
      }
    }
  }
  if (out_metrics) {
    memset(out_metrics, 0, sizeof(*out_metrics));
    out_metrics->ce = (nf > 0u) ? (double)NAN : (ev_cnt > 0u ? (ce_sum / (double)ev_cnt) : 0.0);
    out_metrics->accuracy = ev_cnt > 0u ? ((double)hits / (double)ev_cnt) : 0.0;
    out_metrics->mean_attn_entropy = attn_h_cnt > 0u ? (ent_sum / (double)attn_h_cnt) : 0.0;
    out_metrics->mean_attn_sink = attn_h_cnt > 0u ? (sink_sum / (double)attn_h_cnt) : 0.0;
    out_metrics->mean_far_attn_mass = attn_h_cnt > 0u ? (far_sum / (double)attn_h_cnt) : 0.0;
    out_metrics->max_gdn_state_norm = max_sn;
    out_metrics->final_gdn_state_norm = final_sn;
    out_metrics->total_ms = total_ms;
    out_metrics->attn_scan_ms = scan_ms;
    out_metrics->proj_ms = proj_ms;
    out_metrics->state_bytes = bcir_lc_state_bytes(c, n_tokens - 1u,
                                                   &out_metrics->kv_cache_bytes,
                                                   &out_metrics->rec_state_bytes);
    out_metrics->evaluated_tokens = ev_cnt;
    out_metrics->nonfinite = nf;
  }
  return 0;
}

int bcir_lc_eval_natural_copy_recall(bcir_lc_ctx *c,
                                     const uint32_t *tokens,
                                     uint32_t n_tokens,
                                     uint32_t needle_len,
                                     uint32_t min_dist,
                                     uint32_t n_dist_buckets,
                                     const uint32_t *dist_edges,
                                     const bcir_lc_attn_cfg *cfg,
                                     double *out_bucket_acc,
                                     double *out_bucket_prob,
                                     double *out_bucket_ce,
                                     uint64_t *out_bucket_cnt,
                                     bcir_lc_stream_metrics *out_metrics) {
  return bcir_lc_eval_stream_and_copy(c, tokens, n_tokens, needle_len, min_dist,
                                      n_dist_buckets, dist_edges, 0u, NULL, cfg,
                                      out_bucket_acc, out_bucket_prob, out_bucket_ce,
                                      out_bucket_cnt, NULL, NULL, NULL, out_metrics);
}

int bcir_lc_eval_needle_prompt(bcir_lc_ctx *c,
                               const uint32_t *prompt_tokens,
                               uint32_t prompt_len,
                               const uint32_t *expected_tokens,
                               uint32_t expected_len,
                               const bcir_lc_attn_cfg *cfg,
                               int *out_exact_match,
                               double *out_char_acc,
                               double *out_target_ce,
                               bcir_lc_stream_metrics *out_metrics) {
  if (!c || !prompt_tokens || !expected_tokens || prompt_len == 0u || expected_len == 0u ||
      prompt_len + expected_len > c->max_seq) {
    return 1;
  }
  bcir_lc_reset(c);
  double t0 = lc_now_ms();
  double scan_ms = 0.0, proj_ms = 0.0, max_sn = 0.0, final_sn = 0.0;
  double ent_sum = 0.0, sink_sum = 0.0, far_sum = 0.0;
  uint64_t attn_h_cnt = 0u, nf = 0u;

  for (uint32_t i = 0; i < prompt_len; ++i) {
    int skip_last = (i + BCIR_EXT_CANON_K < prompt_len) ? 1 : 0;
    if (bcir_lc_step_internal(c, prompt_tokens[i], cfg, c->logits_tmp, skip_last) != 0) return 2;
    scan_ms += c->last_attn_scan_ms;
    proj_ms += c->last_proj_ms;
    if (c->last_gdn_norm_max > max_sn) max_sn = c->last_gdn_norm_max;
    if (c->last_gdn_heads > 0u) final_sn = c->last_gdn_norm_sum / (double)c->last_gdn_heads;
  }
  /* Score teacher-forced target CE and exact greedy autoregression over expected_len */
  double ce_sum = 0.0;
  uint32_t hits = 0u;
  int exact = 1;
  for (uint32_t k = 0; k < expected_len; ++k) {
    if (k > 0u) {
      /* Teacher-forced step on previous expected token for clean CE & multi-byte recall */
      if (bcir_lc_step(c, expected_tokens[k - 1u], cfg, c->logits_tmp) != 0) return 3;
      scan_ms += c->last_attn_scan_ms;
      proj_ms += c->last_proj_ms;
    }
    double ce = 0.0;
    int hit = 0;
    int nf_step = lc_score_logits(c->logits_tmp, c->sp.vocab, expected_tokens[k], &ce, NULL, &hit, &nf);
    ce_sum += ce;
    if (!nf_step && hit) hits++;
    else exact = 0;
    ent_sum += c->last_attn_ent_sum;
    sink_sum += c->last_attn_sink_sum;
    far_sum += c->last_attn_far_sum;
    attn_h_cnt += c->last_attn_heads;
  }
  double total_ms = lc_now_ms() - t0;
  double mean_ce = (nf > 0u) ? (double)NAN : (ce_sum / (double)expected_len);
  if (nf > 0u) exact = 0;
  if (out_exact_match) *out_exact_match = exact;
  if (out_char_acc) *out_char_acc = (double)hits / (double)expected_len;
  if (out_target_ce) *out_target_ce = mean_ce;
  if (out_metrics) {
    memset(out_metrics, 0, sizeof(*out_metrics));
    out_metrics->ce = mean_ce;
    out_metrics->accuracy = (double)hits / (double)expected_len;
    out_metrics->mean_attn_entropy = attn_h_cnt > 0u ? (ent_sum / (double)attn_h_cnt) : 0.0;
    out_metrics->mean_attn_sink = attn_h_cnt > 0u ? (sink_sum / (double)attn_h_cnt) : 0.0;
    out_metrics->mean_far_attn_mass = attn_h_cnt > 0u ? (far_sum / (double)attn_h_cnt) : 0.0;
    out_metrics->max_gdn_state_norm = max_sn;
    out_metrics->final_gdn_state_norm = final_sn;
    out_metrics->total_ms = total_ms;
    out_metrics->attn_scan_ms = scan_ms;
    out_metrics->proj_ms = proj_ms;
    out_metrics->state_bytes = bcir_lc_state_bytes(c, prompt_len + expected_len - 1u,
                                                   &out_metrics->kv_cache_bytes,
                                                   &out_metrics->rec_state_bytes);
    out_metrics->evaluated_tokens = expected_len;
    out_metrics->nonfinite = nf;
  }
  return 0;
}

int bcir_lc_bench_decode_at_len(bcir_lc_ctx *c,
                                const uint32_t *seed_tokens,
                                uint32_t seed_len,
                                uint32_t fill_len,
                                uint32_t n_decode_steps,
                                const bcir_lc_attn_cfg *cfg,
                                bcir_lc_stream_metrics *out_metrics) {
  if (!c || !seed_tokens || seed_len == 0u || fill_len == 0u || n_decode_steps == 0u ||
      fill_len + n_decode_steps > c->max_seq) {
    return 1;
  }
  bcir_lc_reset(c);
  uint32_t warm = (seed_len < fill_len) ? seed_len : fill_len;
  for (uint32_t i = 0; i < warm; ++i) {
    if (bcir_lc_step(c, seed_tokens[i], cfg, c->logits_tmp) != 0) return 2;
  }
  /* Populate remaining cache slots [warm .. fill_len - 1] with realistic cached vectors
   * from [0 .. warm - 1] so memory traffic and numerical ranges at fill_len are genuine. */
  if (fill_len > warm) {
    size_t d = c->sp.width, H = c->sp.heads, KH = c->sp.kvheads, dh = d / H;
    size_t kvd = KH * dh, dc = c->sp.mla_dc, dr = c->sp.mla_dr;
    for (uint32_t l = 0; l < c->sp.layers; ++l) {
      layer_state *ls = &c->lst[l];
      uint32_t mx = c->loff[l].mixer;
      if (mx == BCIR_MIXER_MLA) {
        for (uint32_t j = warm; j < fill_len; ++j) {
          uint32_t src = j % warm;
          memcpy(ls->c_hat_cache + (size_t)j * dc, ls->c_hat_cache + (size_t)src * dc, dc * sizeof(float));
          if (ls->kr_cache) {
            memcpy(ls->kr_cache + (size_t)j * dr, ls->kr_cache + (size_t)src * dr, dr * sizeof(float));
          }
        }
      } else if (mx == BCIR_MIXER_GQA || mx == BCIR_MIXER_SWA) {
        for (uint32_t j = warm; j < fill_len; ++j) {
          uint32_t src = j % warm;
          memcpy(ls->k_cache + (size_t)j * kvd, ls->k_cache + (size_t)src * kvd, kvd * sizeof(float));
          memcpy(ls->v_cache + (size_t)j * kvd, ls->v_cache + (size_t)src * kvd, kvd * sizeof(float));
        }
      }
    }
    c->pos = fill_len;
  }

  double t0 = lc_now_ms();
  double scan_ms = 0.0, proj_ms = 0.0, ent_sum = 0.0, sink_sum = 0.0, far_sum = 0.0;
  double max_sn = 0.0, final_sn = 0.0;
  uint64_t attn_h_cnt = 0u, nf = 0u;
  for (uint32_t s = 0; s < n_decode_steps; ++s) {
    uint32_t tok = seed_tokens[s % seed_len];
    if (bcir_lc_step(c, tok, cfg, c->logits_tmp) != 0) return 3;
    scan_ms += c->last_attn_scan_ms;
    proj_ms += c->last_proj_ms;
    ent_sum += c->last_attn_ent_sum;
    sink_sum += c->last_attn_sink_sum;
    far_sum += c->last_attn_far_sum;
    attn_h_cnt += c->last_attn_heads;
    if (c->last_gdn_norm_max > max_sn) max_sn = c->last_gdn_norm_max;
    if (c->last_gdn_heads > 0u) final_sn = c->last_gdn_norm_sum / (double)c->last_gdn_heads;
    for (size_t v = 0; v < c->sp.vocab; ++v) {
      if (!isfinite(c->logits_tmp[v])) { nf++; break; }
    }
  }
  double total_ms = lc_now_ms() - t0;
  if (out_metrics) {
    memset(out_metrics, 0, sizeof(*out_metrics));
    out_metrics->mean_attn_entropy = attn_h_cnt > 0u ? (ent_sum / (double)attn_h_cnt) : 0.0;
    out_metrics->mean_attn_sink = attn_h_cnt > 0u ? (sink_sum / (double)attn_h_cnt) : 0.0;
    out_metrics->mean_far_attn_mass = attn_h_cnt > 0u ? (far_sum / (double)attn_h_cnt) : 0.0;
    out_metrics->max_gdn_state_norm = max_sn;
    out_metrics->final_gdn_state_norm = final_sn;
    out_metrics->total_ms = total_ms;
    out_metrics->attn_scan_ms = scan_ms;
    out_metrics->proj_ms = proj_ms;
    out_metrics->state_bytes = bcir_lc_state_bytes(c, fill_len + n_decode_steps,
                                                   &out_metrics->kv_cache_bytes,
                                                   &out_metrics->rec_state_bytes);
    out_metrics->evaluated_tokens = n_decode_steps;
    out_metrics->nonfinite = nf;
  }
  return 0;
}
