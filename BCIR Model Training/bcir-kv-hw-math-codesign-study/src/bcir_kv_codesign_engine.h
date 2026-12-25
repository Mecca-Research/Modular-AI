/*===- bcir_kv_codesign_engine.h - Frozen C11 + AVX2/FMA/F16C KV Co-Design Engine ===
 *
 * Single frozen training, analytical gradcheck, cached-decode, and post-hoc KV
 * compression evaluation engine for the 2-core Intel Xeon Haswell-EP study.
 *
 * Links BCIR's verified runtime/c/bcir_tensor.c + runtime/c/bcir_asm_avx2.c
 * for 0-ULP-verified 125+ GFLOP/s Haswell AVX2+FMA GEMM, RMSNorm, SwiGLU, and
 * F16C block-scaled AdamW.
 *
 * 7 Matched-Parameter Architectures:
 *   0: A1_GQA_B0          (Canonical GQA H=4/H_kv=2 control)
 *   1: A2_GQA_WideHead    (K1h2g1 wider-head GQA d_h=64)
 *   2: A3_MLA_Absorbed    (Pre-W_uk K-Norm + 25% decoupled RoPE Absorbed MLA)
 *   3: A4_MTLA_s2         (NeurIPS-2025 Stride-2 Temporal-Merged Absorbed MLA)
 *   4: A5_PyramidMLA      (K3b 8-aligned trained pyramidal per-layer latent MLA)
 *   5: A6_MPK32_WideGQA   (K2.1 AVX2 FP32/FP64 32-slot MPK + WideHead GQA 1:1)
 *   6: A7_CoDesign_Hybrid (MPK32 + Absorbed RoPE-MLA + October Wedge synthesis)
 *===------------------------------------------------------------------------===*/
#ifndef BCIR_KV_CODESIGN_ENGINE_H
#define BCIR_KV_CODESIGN_ENGINE_H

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
    KV_ARM_COUNT = 7
} kv_arm_id;

typedef enum {
    KV_MIX_GQA = 0,
    KV_MIX_MLA_ABS = 1,
    KV_MIX_MTLA_S2 = 2,
    KV_MIX_MPK32 = 3,
    KV_MIX_WEDGE = 4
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
    /* GQA / MPK */
    size_t wq;         /* GQA/MPK: [d, d]; MLA/MTLA: [H*hd, d] (q_nope) */
    size_t wq_rope;    /* MLA/MTLA: [H*dr, d] */
    size_t wk;         /* GQA: [kv_heads*hd, d]; MPK: [d, d] */
    size_t wv;         /* GQA: [kv_heads*hd, d]; MPK: [d, d] */
    size_t wo;         /* [d, d] */
    /* MLA / MTLA */
    size_t w_dkv;      /* [dc, d] */
    size_t kv_norm;    /* [dc] (pre-W_uk RMSNorm -> absorption is 100% legal!) */
    size_t w_kr;       /* [dr, d] (single shared MQA RoPE key head) */
    size_t w_uk;       /* [H*hd, dc] */
    size_t w_uv;       /* [H*hd, dc] */
    size_t mtla_w0;    /* [dc] even-slot merge gate weights */
    size_t mtla_b0;    /* [1] */
    size_t mtla_w1;    /* [dc] odd-slot merge gate weights */
    size_t mtla_b1;    /* [1] */
    /* MPK32 uniform-chain Kalman slots */
    size_t mpk_wr;     /* [H, d] */
    size_t mpk_br;     /* [H] */
    size_t mpk_u;      /* [H, S, hd] */
    size_t mpk_qn;     /* [H] */
    size_t mpk_p0;     /* [H] */
    size_t mpk_onorm;  /* [hd] */
    /* October Wedge (BCIR_MIXER_WEDGE) */
    size_t wedge_wz;   /* [wrank, d] */
    size_t wedge_wp;   /* [d, wbiv] */
    size_t wedge_wc;   /* [d, wrank] */
    size_t wedge_wa;   /* [d, d] */
    size_t wedge_wb;   /* [d, d] */
    /* FFN SwiGLU */
    size_t norm2;      /* [d] */
    size_t w_gate;     /* [ff, d] */
    size_t w_up;       /* [ff, d] */
    size_t w_down;     /* [d, ff] */
} kv_layer_off;

typedef struct {
    kv_model_cfg cfg;
    size_t n_params;
    size_t n_embed_params;
    size_t n_non_embed_params;
    size_t off_emb;      /* [vocab, d] tied with LM head */
    size_t off_final_n;  /* [d] */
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

/* Single-sequence cached decode state (B=1, caller-owned) */
typedef struct {
    uint32_t max_T;
    uint32_t cur_pos;
    kv_cache_mode mode;
    /* Per-layer buffers (allocated according to lo[l].mix) */
    float *k_hm[KV_MAX_LAYERS];     /* GQA: [kv_heads, max_T, hd] */
    float *v_hm[KV_MAX_LAYERS];     /* GQA: [kv_heads, max_T, hd] */
    float *c_kv[KV_MAX_LAYERS];     /* MLA/MTLA: [max_slots, dc] */
    float *k_rope[KV_MAX_LAYERS];   /* MLA/MTLA: [max_slots, dr] */
    uint16_t *k_f16[KV_MAX_LAYERS];
    uint16_t *v_f16[KV_MAX_LAYERS];
    uint16_t *ck_f16[KV_MAX_LAYERS];
    /* MPK recurrent state (L1d resident!) */
    float *mpk_M[KV_MAX_LAYERS];    /* [H, S, hd] */
    double *mpk_P[KV_MAX_LAYERS];   /* [H, S] */
    /* Wedge recurrent prefix sum (R+1 doubles = 184 B!) */
    double *wedge_sum[KV_MAX_LAYERS]; /* [wrank] */
    /* Scratch for decode step */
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
void kv_rmsnorm_fwd(const float *x, const float *g, float *y, float *inv_out,
                    size_t rows, size_t W, float eps);
void kv_rope_apply(float *x, uint32_t B, uint32_t T, uint32_t H, uint32_t dim,
                   uint32_t pos_offset, float base, int inverse);

int kv_decode_state_init(kv_decode_state *st, const kv_model *m, uint32_t max_T, kv_cache_mode mode);
void kv_decode_state_reset(kv_decode_state *st, const kv_model *m);
void kv_decode_state_free(kv_decode_state *st, const kv_model *m);
void kv_decode_step(const kv_model *m, kv_decode_state *st, uint16_t tok_id, float *logits_out);

#endif /* BCIR_KV_CODESIGN_ENGINE_H */
