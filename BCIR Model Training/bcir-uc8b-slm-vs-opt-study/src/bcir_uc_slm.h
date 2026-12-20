/*===- bcir_uc_slm.h - Unified BCIR-Opt vs BCIR-UC-SLM Study Engine -------===
 * Single SHA-256-hashed C11 engine combining:
 *   1. BCIR Haswell-EP AVX2+FMA+F16C assembly kernels (bcir_asm_avx2.h)
 *   2. BCIR compiled native UC-8b Unicode 17 engine (bcir_unicode.h, bcir_uc_bpe.h)
 *   3. Six matched-parameter architecture arms:
 *        - OPT-H1       : Arch-7d (3:1 GDN-2 + NoPE-MLA + Canon-A + mHC), raw BPE
 *        - OPT-B1       : Gated GQA + QK-Norm + RoPE, raw BPE
 *        - SLM-V2-NoFeat: Gated GQA + QK-Norm + RoPE, UC-8b scalar-aligned BPE v2
 *        - SLM-UC-Shuf  : SLM-UC with seeded shuffled UC-8b feature LUT (control)
 *        - SLM-UC       : Full SLM (UC-8b v2 + FeatureEmbedding + Frozen +-1 UCA/Conf
 *                         + SLM-8 causal UAX #29 span mask + SLM-9 tanh recursion
 *                         + SLM-7 UCD aux pre-alignment head)
 *        - HYBRID-H1-UC : Arch-7d + Haswell ASM + UC-8b v2 + gated FeatureEmbedding
 *                         + Frozen +-1 UCA/Conf + SLM-7 lightweight UCD aux head
 *
 * Every arm shares identical RMSNorm (FP64), SwiGLU, F16C Block-64 AdamW,
 * isolated pre-eval train_rss_mib, central FD --gradcheck, 0-ULP 1T==2T
 * determinism, and byte-exact B=1 decode parity.
 *===------------------------------------------------------------------------===*/
#ifndef BCIR_UC_SLM_H
#define BCIR_UC_SLM_H

#include "bcir_asm_avx2.h"
#include "bcir_tensor.h"
#include "bcir_uc_tok_feat.h"
#include <stddef.h>
#include <stdint.h>

#define UC_AUX_DIM (UC_N_GC + 2u + UC_N_UCA_BKT) /* 31 + 2 + 64 = 97 */

typedef enum {
    SARM_OPT_H1       = 0,
    SARM_OPT_B1       = 1,
    SARM_SLM_V2_NOF   = 2,
    SARM_SLM_UC_SHUF  = 3,
    SARM_SLM_UC       = 4,
    SARM_HYBRID_H1_UC = 5,
    SARM_COUNT        = 6
} slm_arm_id;

typedef enum {
    SMIX_GATED_GQA = 0,
    SMIX_MLA       = 1,
    SMIX_GDN2      = 2
} slm_mixer_kind;

typedef struct {
    slm_arm_id arm;
    uint32_t vocab;
    uint32_t d;
    uint32_t heads;
    uint32_t kv_heads;
    uint32_t hd;
    uint32_t layers;
    uint32_t ff;
    uint32_t mla_dc;
    uint32_t batch;
    uint32_t seq_len;
    int use_f16c_opt;
    int use_canon;
    int use_mhc;
    int use_uc_feat;     /* SLM-1/SLM-7 FeatureEmbedding + Frozen +-1 UCA/Conf codebooks */
    int use_tree_mask;   /* SLM-8 causal UAX #29 clause-word span mask on layers 0..1 */
    int use_rec_comp;    /* SLM-9 bottom-up causal tanh(W_L h_{t-1} + W_R h_t + b) word recursion */
    int use_uc_aux;      /* SLM-7 UCD GeneralCategory + WordBreak + UCA aux head */
    float aux_weight;    /* Default 0.05 during training, 0.0 for pure LM eval */
    float uc_gate_init;  /* Initial residual gate for Unicode feature channels */
    float rms_eps;
    float rope_base;
} slm_model_cfg;

typedef struct {
    slm_mixer_kind mix;
    size_t norm1;
    size_t canon_w;     /* [d * 4] if GDN2 */
    size_t mhc_logit;   /* [2] if use_mhc */
    size_t wq;
    size_t wk;
    size_t wv;
    size_t wo;
    size_t wg_out;
    size_t q_norm;
    size_t k_norm;
    size_t o_norm;
    size_t wa;
    size_t ba;
    size_t wb;
    size_t bb;
    size_t w_dkv;
    size_t kv_norm;
    size_t w_uk;
    size_t w_uv;
    size_t norm2;
    size_t w_gate;
    size_t w_up;
    size_t w_down;
} slm_layer_off;

typedef struct {
    slm_model_cfg cfg;
    size_t n_params;
    size_t n_embed_params;
    size_t n_uc_params;
    size_t n_non_embed_params;
    size_t n_active_params;

    size_t off_emb;       /* [vocab, d] (tied with LM head) */
    /* SLM-1/SLM-7 UC-8b FeatureEmbedding offsets (when use_uc_feat) */
    size_t off_emb_gc;    /* [UC_N_GC, d] */
    size_t off_emb_sc;    /* [UC_N_SCRIPT, d] */
    size_t off_emb_wb;    /* [UC_N_WB, d] */
    size_t off_emb_gb;    /* [UC_N_GB, d] */
    size_t off_emb_idna;  /* [UC_N_IDNA, d] */
    size_t off_emb_nlen;  /* [UC_N_NLEN, d] */
    size_t off_w_prop;    /* [UC_N_PROPS, d] */
    size_t off_uc_gates;  /* [3]: g_cat, g_uca, g_conf */
    /* SLM-9 Recursive Span Composition offsets (when use_rec_comp) */
    size_t off_rec_wl;    /* [d, d] */
    size_t off_rec_wr;    /* [d, d] */
    size_t off_rec_b;     /* [d] */
    size_t off_rec_g;     /* [1] scalar residual gate */
    /* Final norm & SLM-7 UCD aux head */
    size_t off_final_n;   /* [d] */
    size_t off_w_aux;     /* [UC_AUX_DIM, d] (when use_uc_aux) */

    slm_layer_off *lo;
    float *params;
    float *grads;
    /* FP32 AdamW */
    float *m1;
    float *m2;
    /* Haswell F16C block-64 AdamW */
    uint16_t *m1_q;
    float *m1_s;
    uint16_t *m2_q;
    float *m2_s;

    /* Bound immutable UC-8b per-token feature LUT (256 KiB, NULL if !use_uc_feat && !use_tree_mask && !use_rec_comp && !use_uc_aux) */
    bcir_uc_feat_header uc_hdr;
    bcir_uc_tok_feat *uc_lut;
    int has_uc_lut;
    /* Optional true UC-8b LUT for SLM-7 auxiliary targets (allows SLM-UC-Shuf to hold true aux supervision fixed!) */
    bcir_uc_tok_feat *aux_lut;
    int has_aux_lut;

    uint64_t step;
    bcir_tensor_pool *pool;
} slm_model;

typedef struct {
    float *x_in;
    float *x_in_s1;
    float *x_mix_in;
    float *xn;
    float *xc;
    float *q;
    float *k;
    float *v;
    float *q_normed;
    float *k_normed;
    float *q_inv;
    float *k_inv;
    float *o_inv;
    float *a_gate;
    float *b_gate;
    float *out_gate;
    float *c_kv_raw;
    float *c_kv;
    float *attn_probs;
    float *lin_states;
    float *mix_pre_gate;
    float *mix_normed;
    float *mix_post_gate;
    float *h_mid;
    float *h_mid_s1;
    float *fn;
    float *ff_gate;
    float *ff_up;
    float *ff_hid;
} slm_layer_cache;

const char *slm_arm_name(slm_arm_id arm);
slm_arm_id slm_arm_from_name(const char *name);
slm_mixer_kind slm_layer_mixer_kind(slm_arm_id arm, uint32_t layer);
int slm_arm_is_h1_backbone(slm_arm_id arm);
void slm_apply_arm_defaults(slm_model_cfg *cfg);
uint32_t slm_match_ff_for_arm(slm_arm_id arm, uint32_t d, uint32_t heads, uint32_t kv_heads,
                              uint32_t layers, uint32_t target_ff_opt_h1);
size_t slm_state_bytes_at_context(const slm_model_cfg *cfg, uint32_t ctx_len);

/* Causal UAX #29 word-continuation & clause-id helpers (100% causal, zero future lookahead!) */
static inline int slm_uc_same_word_causal(const bcir_uc_tok_feat *prev, const bcir_uc_tok_feat *cur) {
    if (!prev || !cur) return 0;
    if (cur->flags & UC_F_LEADING_WS) return 0;
    if (!(prev->flags & UC_F_ALNUM_WORD) || !(cur->flags & UC_F_ALNUM_WORD)) return 0;
    /* Connect ALetter(8)/Hebrew(9)/Numeric(10)/Katakana(11)/ExtendNumLet(12) across subword tokens */
    uint8_t a = prev->wb_last, b = cur->wb_first;
    int a_ok = (a >= 8u && a <= 12u);
    int b_ok = (b >= 8u && b <= 12u);
    return a_ok && b_ok;
}

static inline float slm_frozen_code_val(uint32_t code24, uint32_t j, float inv_sqrt_d) {
    return ((code24 >> (j % 24u)) & 1u) ? inv_sqrt_d : -inv_sqrt_d;
}

void slm_rope_apply(float *x, uint32_t B, uint32_t T, uint32_t H, uint32_t hd, float base, int inverse);
void slm_rms_bwd_exact(const float *x, const float *g, const float *dy, float *dx, float *dg,
                       size_t rows, size_t width, float eps);
void slm_canon4_fwd(const float *x, const float *w, float *y, uint32_t B, uint32_t T, uint32_t d);
void slm_canon4_bwd(const float *x, const float *w, const float *dy, float *dx, float *dw,
                    uint32_t B, uint32_t T, uint32_t d);

/* Mixer forward/backward (with optional causal SLM-8 span_mask [B*T*T]) */
void slm_mixer_forward(const slm_model *m, uint32_t l, slm_layer_cache *c,
                       const float *xn, const uint8_t *span_mask, float *out,
                       uint32_t B, uint32_t T, int training);
void slm_mixer_backward(const slm_model *m, uint32_t l, const slm_layer_cache *c,
                        const uint8_t *span_mask, const float *dout, float *dxn,
                        uint32_t B, uint32_t T);

int slm_load_uc_lut(slm_model *m, const char *path);
int slm_model_init(slm_model *m, const slm_model_cfg *cfg, uint32_t seed, bcir_tensor_pool *pool);
void slm_model_free(slm_model *m);
int slm_model_save(const slm_model *m, const char *path);
int slm_model_load(slm_model *m, const char *path, bcir_tensor_pool *pool, const char *uc_lut_path);

#endif /* BCIR_UC_SLM_H */
