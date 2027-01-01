/*===- bcir_avx2_mixer_engine.h - Unified Haswell-EP AVX2 Mixer+SLM Engine --===
 * Production-grade C11 training & B=1 cached-decode engine wiring ALL
 * Haswell-EP AVX2+FMA+F16C kernels (KERN_0..KERN_16) in runtime/c/bcir_asm_avx2.c:
 *   - GEMM:       KERN_0 (6x16 inline-ASM SGEMM: mm_select / mm_fused KC=256)
 *   - SwiGLU:     KERN_3 (L1-hot fused dual-proj + SwiGLU fwd) & KERN_2 (bwd)
 *   - RMSNorm:    KERN_4 (FP64-accum AVX2 RMSNorm fwd + bwd)
 *   - CE Loss:    KERN_13 (single-pass AVX2 exp256 + FP64 row sum)
 *   - MPK:        KERN_14 (FP64 4-wide AVX2 full-Markov Kalman-slot fwd + bwd)
 *   - Wedge:      KERN_15 (Global Query-Aware Plucker Wedge fwd + bwd)
 *   - GQA:        KERN_16 (L1d-tiled Flash GQA fwd + bwd) & KERN_8 (HM F16C decode)
 *   - Optimizer:  Exact mup_v1 FP32/FP64 AdamW + KERN_5 F16C block-64 mup_v1 AdamW
 *   - Decode:     KERN_6 (FP32) / KERN_7 (F16C) 4-row cache-line-aligned GEMV
 *   - Unicode:    Optional UC-8b/SLM-7 FeatureEmbedding (vocab_feats[V,F] @ feat_proj[F,D])
 *
 * Pure ISO C11, -ffp-contract=off, 0-bit 1T==2T determinism, bit-matched
 * parameter layout & mup_v1 optimizer against torch_adv_mixer.py (PyTorch 2.16).
 *===------------------------------------------------------------------------===*/
#ifndef BCIR_AVX2_MIXER_ENGINE_H
#define BCIR_AVX2_MIXER_ENGINE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define AMIX_MAX_LAYERS 64u

enum {
    AMIX_GQA         = 0,
    AMIX_MPK         = 1,
    AMIX_WEDGE       = 2,
    AMIX_WEDGE_ONORM    = 3,
    AMIX_WEDGE_GNORM    = 4,
    AMIX_WEDGE_GNORM_T1 = 5
};

typedef struct amix_spec {
    uint32_t vocab;
    uint32_t width;
    uint32_t heads;
    uint32_t kvheads;
    uint32_t layers;
    uint32_t ff;
    uint32_t batch;
    uint32_t time;
    uint32_t layer_mixer[AMIX_MAX_LAYERS];
    uint32_t mpk_states;     /* default 16 */
    uint32_t wedge_rank;     /* default 22 */
    double rope_base;        /* default 10000.0 */
    double rms_eps;          /* default 1e-5 */
    uint32_t feat_dim;       /* 0 = off, >0 = UC-8b/SLM-7 vocab feature dim (e.g. 156) */
    uint32_t tied;           /* 0 = untied lm_head, 1 = tied lm_head == embed (fills alignment pad) */
    double feat_gate;        /* residual scale on FeatureEmbedding (e.g. 0.25) */
    uint32_t mup_d_base;     /* 128 for mup_v1 (0.5x on layer mats at d=256), 0 = off */
    uint32_t mm_mode;        /* 0 = mm_select_pool, 1 = mm_fused_pool (KC=256) */
    uint32_t use_f16c_adamw; /* 0 = exact FP32/FP64 AdamW, 1 = KERN_5 F16C block-64 AdamW */
    uint32_t threads;        /* 1 or 2 */
    uint64_t seed;
} amix_spec;

typedef struct amix_tensor_info {
    size_t offset;
    size_t rows;
    size_t cols;
    int layer;
    int is_layer_mat;
    int no_decay;
    char name[48];
} amix_tensor_info;

typedef struct amix_model amix_model;
typedef struct amix_decode_state amix_decode_state;

amix_model *amix_create(const amix_spec *spec);
void amix_destroy(amix_model *m);

int amix_set_vocab_feats(amix_model *m, const float *feats_vf);
int amix_set_feat_gate(amix_model *m, double gate);

size_t amix_param_count(const amix_model *m);
size_t amix_tensor_count(const amix_model *m);
int amix_tensor_info_at(const amix_model *m, size_t idx, amix_tensor_info *out);
float *amix_weights_ptr(amix_model *m);
float *amix_grads_ptr(amix_model *m);
size_t amix_opt_state_bytes(const amix_model *m);
size_t amix_workspace_bytes(const amix_model *m);
void amix_reset_opt(amix_model *m);

int amix_forward(amix_model *m, const uint32_t *tokens, uint32_t B, uint32_t T,
                 float *logits_out);
int amix_loss_backward(amix_model *m, const uint32_t *tokens, const uint32_t *targets,
                       uint32_t B, uint32_t T, double *loss_out);
int amix_opt_step(amix_model *m, double lr, double beta1, double beta2, double eps,
                  double wd, double clip, double *grad_norm_out);

int amix_train_steps(amix_model *m, const uint32_t *tokens_seq, const uint32_t *targets_seq,
                     const double *lrs, size_t n_steps, double beta1, double beta2,
                     double eps, double wd, double clip,
                     double *losses_out, double *step_ms_out, double *gnorms_out);

int amix_eval_dataset(amix_model *m, const uint32_t *tokens_seq, const uint32_t *targets_seq,
                      size_t n_batches, uint32_t B, uint32_t T,
                      const uint8_t *tok_byte_lens_or_null,
                      double *mean_ce_out, double *acc_out, double *bpb_out);

/* Cached B=1 autoregressive decode (FP32 / F16C / Q8_0 weights + FP32 / F16C Head-Major KV + MPK + Wedge) */
enum {
    AMIX_DEC_W_FP32 = 0,
    AMIX_DEC_W_F16C = 1,
    AMIX_DEC_W_Q8_0 = 2
};
enum {
    AMIX_DEC_KV_FP32 = 0,
    AMIX_DEC_KV_F16C = 1,
    AMIX_DEC_KV_Q8_0 = 2
};

amix_decode_state *amix_decode_create(amix_model *m, uint32_t max_ctx, int use_f16c);
amix_decode_state *amix_decode_create_ex(amix_model *m, uint32_t max_ctx, int weight_mode, int kv_mode);
/* Standalone serve-only loader: streams weights from .amixckpt directly into a single
 * 2 MiB THP arena (MADV_HUGEPAGE) without retaining uncompressed FP32 weights or training
 * buffers, keeping Peak RSS at the true L3-resident serving working set. */
amix_decode_state *amix_serve_open_ckpt(const char *ckpt_path, uint32_t max_ctx,
                                        int weight_mode, int kv_mode, uint32_t threads,
                                        const float *vocab_feats_or_null, amix_spec *spec_out);
void amix_decode_destroy(amix_decode_state *ds);
void amix_decode_reset(amix_decode_state *ds);
int amix_decode_step(amix_decode_state *ds, uint32_t token, float *logits_out);
size_t amix_decode_kv_state_bytes(const amix_decode_state *ds);
size_t amix_decode_arena_bytes(const amix_decode_state *ds);
int amix_decode_thp_enabled(const amix_decode_state *ds);

/* Explicit prepack cache invalidation (also triggered automatically by amix_weights_ptr) */
void amix_invalidate_prepack(amix_model *m);
int amix_thp_enabled(const amix_model *m);
int amix_prepack_mode(const amix_model *m);      /* 0=off, 1=full, 2=1-layer L3 ring */
size_t amix_lmh_strip_rows(const amix_model *m); /* 0=monolithic, >0=KERN_22 strip rows */
size_t amix_hot_thp_bytes(const amix_model *m);  /* Selective hot-band THP bytes (<=64 MiB) */

/* Binary checkpoint save/load */
int amix_save_checkpoint(const amix_model *m, const char *path);
int amix_load_checkpoint(amix_model *m, const char *path);

#ifdef __cplusplus
}
#endif

#endif /* BCIR_AVX2_MIXER_ENGINE_H */
