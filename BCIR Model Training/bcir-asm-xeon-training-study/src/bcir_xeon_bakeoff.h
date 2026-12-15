/*===- bcir_xeon_bakeoff.h - Unified Haswell-EP ASM Architecture Bake-Off ===
 * Single fixed, SHA-256-hashed training & evaluation engine accelerated by
 * BCIR's Haswell-EP AVX2+FMA+F16C assembly kernels (bcir_asm_avx2.h).
 *
 * Implements all 10 architecture arms from BCIR_architecture_bake-off_plan.PDF
 * plus the composable MoE (1 shared + 8 routed top-2, Aux-Loss-Free Bias
 * Balancing) and Haswell F16C Block-Scaled AdamW axes:
 *   B0: Dense GQA + RoPE + SwiGLU
 *   B1: Gated GQA + QK-Norm + RoPE + SwiGLU (G1 output gate)
 *   R1: GDN-2 (Gated DeltaNet, pure linear recurrent)
 *   R2: KDA (Kimi Delta Attention, per-channel key decay)
 *   R3: Decay-Only GLA (GDN-2 without delta overwrite — direct R1 ablation)
 *   H1: Arch-7d (3:1 GDN-2 : NoPE-MLA + Canon-A Conv4 + 2-Stream mHC)
 *   H2: 3:1 GDN-2 : Gated-GQA + QK-Norm Hybrid
 *   H3: 3:1 GDN-2 : Sliding-Window Attention (SWA) Hybrid
 *   G1: Keyed-Wedge / Arch-3 (write-gated symmetric + antisymmetric bilinear)
 *   W1: DeltaProduct (2-step Householder delta update per token)
 *
 * All arms share identical RMSNorm, SwiGLU/MoE FFN, exact causal CE loss,
 * AdamW/F16C-AdamW, cosine LR, gradient clipping, and 1T==2T determinism.
 *===------------------------------------------------------------------------===*/
#ifndef BCIR_XEON_BAKEOFF_H
#define BCIR_XEON_BAKEOFF_H

#include "bcir_asm_avx2.h"
#include "bcir_tensor.h"
#include <stddef.h>
#include <stdint.h>

typedef enum {
    ARM_B0 = 0,  /* Dense GQA + RoPE */
    ARM_B1 = 1,  /* Gated GQA + QK-Norm + RoPE */
    ARM_R1 = 2,  /* GDN-2 (Gated DeltaNet) */
    ARM_R2 = 3,  /* KDA (Kimi Delta Attention) */
    ARM_R3 = 4,  /* Decay-Only GLA (no delta rule) */
    ARM_H1 = 5,  /* Arch-7d: 3:1 GDN-2:NoPE-MLA + Canon-A + 2-stream mHC */
    ARM_H2 = 6,  /* 3:1 GDN-2 : Gated-GQA+QK-Norm */
    ARM_H3 = 7,  /* 3:1 GDN-2 : SWA (window=64/128) */
    ARM_G1 = 8,  /* Keyed-Wedge (Arch-3 sym + antisym bilinear) */
    ARM_W1 = 9,  /* DeltaProduct (2-step Householder delta) */
    ARM_COUNT = 10
} bcir_arm_id;

typedef enum {
    MIX_GQA       = 0,
    MIX_GATED_GQA = 1,
    MIX_SWA       = 2,
    MIX_MLA       = 3,
    MIX_GDN2      = 4,
    MIX_KDA       = 5,
    MIX_GLA       = 6,
    MIX_WEDGE     = 7,
    MIX_DPROD2    = 8
} bcir_mixer_kind;

typedef struct {
    bcir_arm_id arm;
    uint32_t vocab;
    uint32_t d;
    uint32_t heads;
    uint32_t kv_heads;
    uint32_t hd;         /* d / heads (32 for all Haswell AVX2 runs) */
    uint32_t layers;
    uint32_t ff;         /* Dense SwiGLU hidden width */
    uint32_t swa_window; /* Sliding window for H3 (64 at R0/R1, 128 at R2) */
    uint32_t mla_dc;     /* MLA latent dim for H1 (d / 2) */
    uint32_t batch;
    uint32_t seq_len;
    int use_moe;         /* 0: Dense SwiGLU; 1: 1 shared + 8 routed top-2 MoE */
    uint32_t moe_experts;
    uint32_t moe_topk;
    uint32_t moe_d_exp;  /* per-expert SwiGLU width */
    int use_f16c_opt;    /* 0: FP32 AdamW; 1: Haswell F16C block-scaled AdamW */
    int use_canon;       /* 1 for H1 (causal conv4 on mixer input) */
    int use_mhc;         /* 1 for H1 (2-stream doubly-stochastic residual) */
    float rms_eps;
    float rope_base;
} bcir_model_cfg;

/* Per-layer parameter offsets into the flat params[] / grads[] buffer */
typedef struct {
    bcir_mixer_kind mix;
    size_t norm1;        /* [d] */
    size_t canon_w;      /* [d * 4] if use_canon */
    size_t mhc_logit;    /* [2] (attn + ffn mixing logits) if use_mhc */
    /* Mixer weights (allocated according to mix kind) */
    size_t wq;           /* [d, d] */
    size_t wk;           /* [kv_dim, d] or [d, d] (for DPROD2: [2*d, d]) */
    size_t wv;           /* [kv_dim, d] or [d, d] (for DPROD2: [2*d, d]) */
    size_t wo;           /* [d, d] */
    size_t wg_out;       /* [d, d] output gate for B1/R1/R2/R3/H1/H2/H3/G1/W1 */
    size_t q_norm;       /* [hd] for QK-Norm */
    size_t k_norm;       /* [hd] for QK-Norm */
    size_t o_norm;       /* [hd] per-head output RMSNorm for recurrent mixers (GDN-2 Eq.11) */
    /* Linear recurrent gate projections */
    size_t wa;           /* [heads, d] (GDN2/GLA/WEDGE/DPROD2) or [d, d] (KDA) */
    size_t ba;           /* [heads] or [d] */
    size_t wb;           /* [heads, d] (or [2*heads, d] for DPROD2) */
    size_t bb;           /* [heads] or [2*heads] */
    size_t wedge_lam;    /* [heads] antisymmetric wedge coupling for G1 */
    /* MLA latent projections for H1 */
    size_t w_dkv;        /* [mla_dc, d] */
    size_t kv_norm;      /* [mla_dc] */
    size_t w_uk;         /* [d, mla_dc] */
    size_t w_uv;         /* [d, mla_dc] */
    /* FFN / MoE weights */
    size_t norm2;        /* [d] */
    size_t w_gate;       /* Dense: [ff, d]; MoE shared: [moe_d_exp, d] */
    size_t w_up;         /* Dense: [ff, d]; MoE shared: [moe_d_exp, d] */
    size_t w_down;       /* Dense: [d, ff]; MoE shared: [d, moe_d_exp] */
    size_t moe_router;   /* [moe_experts, d] */
    size_t moe_egate;    /* [moe_experts, moe_d_exp, d] */
    size_t moe_eup;      /* [moe_experts, moe_d_exp, d] */
    size_t moe_edown;    /* [moe_experts, d, moe_d_exp] */
} bcir_layer_off;

typedef struct {
    bcir_model_cfg cfg;
    size_t n_params;
    size_t n_embed_params;
    size_t n_non_embed_params;
    size_t n_active_params;
    size_t off_emb;      /* [vocab, d] (tied with LM head!) */
    size_t off_final_n;  /* [d] */
    bcir_layer_off *lo;  /* [layers] */
    float *params;       /* [n_params] */
    float *grads;        /* [n_params] */
    /* FP32 AdamW state (when !use_f16c_opt) */
    float *m1;
    float *m2;
    /* Haswell F16C block-scaled AdamW state (when use_f16c_opt) */
    uint16_t *m1_q;
    float *m1_s;
    uint16_t *m2_q;
    float *m2_s;
    /* Loss-Free-Balanced MoE router biases [layers * moe_experts] (non-grad) */
    float *moe_bias;
    double *moe_load_ema;
    uint64_t step;
    bcir_tensor_pool *pool;
} bcir_model;

/* Helpers */
const char *bcir_arm_name(bcir_arm_id arm);
bcir_arm_id bcir_arm_from_name(const char *name);
bcir_mixer_kind bcir_layer_mixer_kind(bcir_arm_id arm, uint32_t layer, uint32_t n_layers);
uint32_t bcir_match_ff_for_arm(bcir_arm_id arm, uint32_t d, uint32_t heads, uint32_t kv_heads,
                               uint32_t layers, uint32_t target_ff_b0);
size_t bcir_state_bytes_at_context(const bcir_model_cfg *cfg, uint32_t ctx_len);

/* Mixer forward/backward interfaces (defined in bcir_xeon_mixers.c) */
typedef struct {
    /* Saved activations per layer for exact analytical backward */
    float *x_in;         /* [N, d] (or [2*N, d] for mHC stream 0 & 1) */
    float *x_in_s1;      /* [N, d] stream 1 input for mHC */
    float *x_mix_in;     /* [N, d] pre-norm input to mixer (combined stream for mHC) */
    float *xn;           /* [N, d] post-RMSNorm1 */
    float *xc;           /* [N, d] post-short-conv4 (all recurrent layers) */
    float *q;            /* [N, d] */
    float *k;            /* [N, kv_or_2d] */
    float *v;            /* [N, kv_or_2d] */
    float *q_normed;     /* [N, d] (post QK-Norm or L2-norm) */
    float *k_normed;     /* [N, kv_or_2d] */
    float *q_inv;        /* [N * heads] (inv norm for L2/QK-norm bwd) */
    float *k_inv;        /* [N * kv_or_2h] */
    float *o_inv;        /* [N * heads] (inv norm for per-head o_norm bwd) */
    float *a_gate;       /* [N * a_dim] (sigmoid decay alpha) */
    float *b_gate;       /* [N * b_dim] (sigmoid beta) */
    float *out_gate;     /* [N, d] (sigmoid G1 gate) */
    float *c_kv_raw;     /* [N, mla_dc] for MLA */
    float *c_kv;         /* [N, mla_dc] normed latent for MLA */
    float *attn_probs;   /* [B * heads * T * T] for attention layers */
    float *lin_states;   /* [B * T * heads * hd * hd] S_{t-1} for recurrent layers */
    float *lin_states2;  /* [B * T * heads * hd * hd] S_{t,mid} for DPROD2 */
    float *mix_pre_gate; /* [N, d] raw recurrent/attn output */
    float *mix_normed;   /* [N, d] post-o_norm recurrent output before G1 gate */
    float *mix_post_gate;/* [N, d] post-G1-gate before Wo */
    float *h_mid;        /* [N, d] residual after mixer */
    float *h_mid_s1;     /* [N, d] stream 1 after mixer for mHC */
    float *fn;           /* [N, d] post-RMSNorm2 */
    float *ff_gate;      /* [N, ff] (or shared expert) */
    float *ff_up;        /* [N, ff] */
    float *ff_hid;       /* [N, ff] */
    /* MoE saved routing */
    float *moe_probs;    /* [N, topk] */
    int32_t *moe_idx;    /* [N, topk] */
    float *moe_eg;       /* [N * topk * moe_d_exp] */
    float *moe_eu;       /* [N * topk * moe_d_exp] */
    float *moe_eh;       /* [N * topk * moe_d_exp] */
} bcir_layer_cache;

void bcir_rope_apply(float *x, uint32_t B, uint32_t T, uint32_t H, uint32_t hd,
                     float base, int inverse);

void bcir_mixer_forward(const bcir_model *m, uint32_t l, bcir_layer_cache *c,
                        const float *xn, float *out, uint32_t B, uint32_t T,
                        int training);
void bcir_mixer_backward(const bcir_model *m, uint32_t l, const bcir_layer_cache *c,
                         const float *dout, float *dxn, uint32_t B, uint32_t T);

void bcir_canon4_fwd(const float *x, const float *w, float *y, uint32_t B, uint32_t T, uint32_t d);
void bcir_canon4_bwd(const float *x, const float *w, const float *dy, float *dx, float *dw,
                     uint32_t B, uint32_t T, uint32_t d);

/* Fast AVX2 RMSNorm backward with exact FP64 sums */
void bcir_rms_bwd_exact(const float *x, const float *g, const float *dy, float *dx, float *dg,
                        size_t rows, size_t width, float eps);

/* Model lifecycle */
int bcir_model_init(bcir_model *m, const bcir_model_cfg *cfg, uint32_t seed, bcir_tensor_pool *pool);
void bcir_model_free(bcir_model *m);
int bcir_model_save(const bcir_model *m, const char *path);
int bcir_model_load(bcir_model *m, const char *path, bcir_tensor_pool *pool);

#endif /* BCIR_XEON_BAKEOFF_H */
