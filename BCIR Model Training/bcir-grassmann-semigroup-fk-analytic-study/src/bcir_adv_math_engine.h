/*===- bcir_adv_math_engine.h - Grassmann Wedge, C0-Semigroup, Poisson, Hartley & BSDE Engine ===
 *
 * Extends the verified C11 + AVX2/FMA/F16C Haswell-EP training & cached-decode
 * engine (linking BCIR runtime/c/bcir_tensor.c + bcir_asm_avx2.c) with:
 *   - A6W_IsoKV:           A6_MPK32_WideGQA + Grassmannian Plucker Wedge (iso-KV 3.06 MiB)
 *   - A6W_Triad:           [MPK32, GrassmannWedge, WideGQA] x 2 triad (2.06 MiB, -82.8% KV)
 *   - A6W_CSD_Semigroup:   A6W_Triad + BCIR Contractive Skew-Dissipative C0-Semigroup
 *                          Cayley-Strang residual flow (certified ||T||_2 <= exp(-alpha) < 1)
 *   - A6W_Poisson_Kernel:  A6W_Triad with Modified Causal Learned-Radius Spherical-Ball
 *                          Poisson Attention (strictly positive rational kernel, ZERO expf!)
 *   - A6W_Hartley_Poisson: [MPK32, Real-to-Real Involutory DHT + Causal Cauchy-Poisson
 *                          Semigroup Spectral Filter, WideGQA] x 2
 *   - Kalman-BSDE Adjoint Filter optimizer (kv_bsde_step): split-microbatch martingale
 *     volatility Z_t vs co-state drift Y_t adaptive variance-optimal gain.
 *===------------------------------------------------------------------------===*/
#ifndef BCIR_ADV_MATH_ENGINE_H
#define BCIR_ADV_MATH_ENGINE_H

#include "bcir_asm_avx2.h"
#include "bcir_tensor.h"
#include <stddef.h>
#include <stdint.h>

#define KV_MAX_LAYERS 12

typedef enum {
    KV_ARM_GQA_B0 = 0,
    KV_ARM_GQA_WIDE = 1,
    KV_ARM_MLA_ABS = 2,
    KV_ARM_MTLA_S2 = 3,
    KV_ARM_PYRAMID_MLA = 4,
    KV_ARM_MPK_GQA = 5,
    KV_ARM_CODESIGN_HYBRID = 6,
    KV_ARM_A6W_ISOKV = 7,
    KV_ARM_A6W_TRIAD = 8,
    KV_ARM_A6W_CSD = 9,
    KV_ARM_A6W_POISSON = 10,
    KV_ARM_A6W_HARTLEY = 11,
    KV_ARM_COUNT = 12
} kv_arm_id;

typedef enum {
    KV_MIX_GQA = 0,
    KV_MIX_MLA_ABS = 1,
    KV_MIX_MTLA_S2 = 2,
    KV_MIX_MPK32 = 3,
    KV_MIX_WEDGE = 4,
    KV_MIX_POISSON_GQA = 5,
    KV_MIX_HARTLEY_POISSON = 6
} kv_mixer_kind;

typedef enum {
    KV_CACHE_FP32 = 0,
    KV_CACHE_F16C = 1,
    KV_CACHE_Q8_AFFINE = 2,
    KV_CACHE_Q4_FWHT = 3,
    KV_CACHE_SINK_WIN_COLDQ4 = 4
} kv_cache_mode;

typedef struct {
    kv_arm_id arm;
    uint32_t vocab;
    uint32_t d;
    uint32_t layers;
    uint32_t heads;
    uint32_t kv_heads;
    uint32_t hd;                       /* d / heads */
    uint32_t ff;                       /* matched SwiGLU width */
    uint32_t mla_dc[KV_MAX_LAYERS];    /* per-layer MLA latent width (multiple of 8) */
    uint32_t mla_dr;                   /* decoupled RoPE dim (>=25% of hd, mult of 8) */
    uint32_t mpk_slots;                /* default 32 */
    uint32_t wedge_rank;               /* default 22 -> 231 bivectors */
    uint32_t batch;
    uint32_t seq_len;
    float rms_eps;
    float rope_base;
    int use_f16c_opt;
    int use_csd_semigroup;             /* 1 -> BCIR-CSD Cayley-Strang C0-semigroup residual */
} kv_model_cfg;

typedef struct {
    kv_mixer_kind mix;
    uint32_t heads;
    uint32_t kv_heads;
    uint32_t hd;
    uint32_t dc;
    uint32_t dr;
    uint32_t slots;
    uint32_t wrank;
    uint32_t wbiv;     /* wrank * (wrank - 1) / 2 */
    size_t norm1;      /* [d] */
    /* GQA / Poisson-GQA / MPK */
    size_t wq;
    size_t wq_rope;
    size_t wk;
    size_t wv;
    size_t wo;
    size_t poisson_rho; /* [H] learned radius logits -> r_h = 0.05 + 0.935*sigmoid(rho_h) */
    /* MLA / MTLA */
    size_t w_dkv;
    size_t kv_norm;
    size_t w_kr;
    size_t w_uk;
    size_t w_uv;
    size_t mtla_w0;
    size_t mtla_b0;
    size_t mtla_w1;
    size_t mtla_b1;
    /* MPK32 uniform-chain Kalman slots */
    size_t mpk_wr;
    size_t mpk_br;
    size_t mpk_u;
    size_t mpk_qn;
    size_t mpk_p0;
    size_t mpk_onorm;
    /* Grassmannian / Plucker Bivector Wedge (BCIR_MIXER_WEDGE) */
    size_t wedge_wz;
    size_t wedge_wp;
    size_t wedge_wc;
    size_t wedge_wa;
    size_t wedge_wb;
    /* Real-to-Real Discrete Hartley + Causal Cauchy-Poisson Semigroup */
    size_t dht_tau;    /* [d] log-decay pre-activations */
    size_t dht_gain;   /* [d] spectral channel gains */
    size_t dht_win;    /* [d, d] input channel mix before DHT */
    /* Optional BCIR-CSD Cayley-Strang C0-Semigroup Residual Params */
    size_t csd_a1;     /* [d/2] dissipative damping logit before mixer residual */
    size_t csd_w1;     /* [d/2] skew generator omega before mixer residual */
    size_t csd_a2;     /* [d/2] dissipative damping logit before FFN residual */
    size_t csd_w2;     /* [d/2] skew generator omega before FFN residual */
    /* FFN SwiGLU */
    size_t norm2;
    size_t w_gate;
    size_t w_up;
    size_t w_down;
} kv_layer_off;

typedef struct {
    kv_model_cfg cfg;
    size_t n_params;
    size_t n_embed_params;
    size_t n_non_embed_params;
    size_t off_emb;
    size_t off_final_n;
    kv_layer_off lo[KV_MAX_LAYERS];
    float *params;
    float *grads;
    /* FP32 AdamW */
    float *m1;
    float *m2;
    /* F16C block-scaled AdamW */
    uint16_t *m1_q;
    float *m1_s;
    uint16_t *m2_q;
    float *m2_s;
    uint64_t step;
    bcir_tensor_pool *pool;
} kv_model;

typedef struct {
    uint32_t max_T;
    uint32_t cur_pos;
    kv_cache_mode mode;
    float *k_hm[KV_MAX_LAYERS];
    float *v_hm[KV_MAX_LAYERS];
    float *c_kv[KV_MAX_LAYERS];
    float *k_rope[KV_MAX_LAYERS];
    uint16_t *k_f16[KV_MAX_LAYERS];
    uint16_t *v_f16[KV_MAX_LAYERS];
    uint16_t *ck_f16[KV_MAX_LAYERS];
    float *mpk_M[KV_MAX_LAYERS];
    double *mpk_P[KV_MAX_LAYERS];
    double *wedge_sum[KV_MAX_LAYERS];
    float *dht_state[KV_MAX_LAYERS]; /* [d] causal Hartley-Poisson state (1 KiB!) */
    float *scratch;
} kv_decode_state;

const char *kv_arm_name(kv_arm_id arm);
kv_arm_id kv_arm_from_name(const char *name);
size_t kv_decode_state_bytes(const kv_model_cfg *cfg, uint32_t ctx_len, int bytes_per_elem);
kv_model_cfg kv_build_cfg(kv_arm_id arm, uint32_t vocab, uint32_t d, uint32_t layers,
                          uint32_t base_ff, uint32_t batch, uint32_t seq_len, int use_f16c_opt);

int kv_model_init(kv_model *m, const kv_model_cfg *cfg, uint32_t seed, bcir_tensor_pool *pool);
void kv_model_free(kv_model *m);
int kv_model_save(const kv_model *m, const char *path);
int kv_model_load(kv_model *m, const char *path, bcir_tensor_pool *pool);

typedef struct {
    float *x_in, *xn, *h_mid, *fn, *ff_gate, *ff_up, *ff_hid;
    float *q, *q_rope, *k, *k_rope, *v, *c_raw, *c_norm, *c_hat, *mtla_a, *probs, *ctx;
    float *mpk_r_pre, *mpk_raw_y;
    float *w_z, *w_v, *w_p, *w_c, *w_g, *w_a, *w_nw, *w_nz;
    /* Poisson-GQA caches */
    float *pq_unit, *pk_unit, *pq_invn, *pk_invn, *p_den;
    /* Hartley-Poisson caches */
    float *dht_in, *dht_xhat, *dht_state_seq, *dht_yhat;
} kv_layer_act;

typedef struct {
    uint32_t B, T;
    kv_layer_act la[KV_MAX_LAYERS];
    float *x_final;
    float *xn_final;
    float *logits;
} kv_train_ws;

void kv_ws_alloc(kv_train_ws *ws, const kv_model *m, uint32_t B, uint32_t T);
void kv_ws_free(kv_train_ws *ws, const kv_model *m);
double kv_forward_backward(kv_model *m, kv_train_ws *ws,
                           const uint16_t *in_ids, const uint16_t *tg_ids,
                           uint32_t B, uint32_t T, int do_backward,
                           uint64_t *n_scored_out, uint64_t *n_correct_out);
double kv_adamw_step(kv_model *m, float lr, float wd, float clip_norm);

/* Kalman-BSDE Adjoint Filter step using split-microbatch gradients (g1, g2) */
double kv_bsde_step(kv_model *m, const float *g1, const float *g2,
                    float *bsde_y, float *bsde_p, float *bsde_r,
                    float lr, float wd, float clip_norm, float q_proc,
                    double *mean_kalman_gain_out);

/* Exact orthogonal involutory real-to-real Discrete Hartley Transform (radix-2 FHT) */
void kv_dht_radix2(float *x, uint32_t n);

void kv_rmsnorm_fwd(const float *x, const float *g, float *y, float *inv_out,
                    size_t rows, size_t W, float eps);
void kv_rope_apply(float *x, uint32_t B, uint32_t T, uint32_t H, uint32_t dim,
                   uint32_t pos_offset, float base, int inverse);

int kv_decode_state_init(kv_decode_state *st, const kv_model *m, uint32_t max_T, kv_cache_mode mode);
void kv_decode_state_reset(kv_decode_state *st, const kv_model *m);
void kv_decode_state_free(kv_decode_state *st, const kv_model *m);
void kv_decode_step(const kv_model *m, kv_decode_state *st, uint16_t tok_id, float *logits_out);

#endif /* BCIR_ADV_MATH_ENGINE_H */
