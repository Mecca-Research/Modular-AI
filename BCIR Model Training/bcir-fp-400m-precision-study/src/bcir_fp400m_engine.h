/*===- bcir_fp400m_engine.h - BCIR-FP 400M Precision & Approximation Engine ---===
 *
 * Pure ISO C11 bare-metal floating-point, OCP MX v1.0 microscaling, Philox4x32-10
 * counter-addressed stochastic rounding, MPAT compensated reductions / Ozaki EFT /
 * CGD swamping / APT dynamic precision, AEDACI conditional FP32->FP64 guards, and
 * 400M-scale BCIR-Arch7d (3:1 GDN-2 + MLA + G1 + QK-Norm + Canon-AC + mHC)
 * layer-checkpointed training & packed-format decode benchmark engine.
 *
 * Links directly against BCIR's freestanding runtime/c/bcir_rng.c (Philox4x32-10)
 * and builds cleanly with -std=c11 -O3 -mavx2 -mfma -mf16c -ffp-contract=off
 * -Wall -Wextra -Wpedantic -Werror as well as Clang 23 ASan+UBSan.
 *===------------------------------------------------------------------------===*/
#ifndef BCIR_FP400M_ENGINE_H
#define BCIR_FP400M_ENGINE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Supported concrete numerical formats (P1/P2 explicit contracts). */
enum {
    BCIR_FP_FMT_FP64           = 0,  /* IEEE 754 binary64 (64.0 bpw) */
    BCIR_FP_FMT_FP32           = 1,  /* IEEE 754 binary32 (32.0 bpw) */
    BCIR_FP_FMT_BF16_RNE       = 2,  /* BF16 (1-8-7), round-to-nearest-even (16.0 bpw) */
    BCIR_FP_FMT_BF16_SR        = 3,  /* BF16 (1-8-7), Philox4x32-10 counter-SR (16.0 bpw) */
    BCIR_FP_FMT_FP16_RNE       = 4,  /* IEEE 754 binary16 (1-5-10), RNE (16.0 bpw) */
    BCIR_FP_FMT_FP16_SR        = 5,  /* IEEE 754 binary16 (1-5-10), Philox4x32-10 SR (16.0 bpw) */
    BCIR_FP_FMT_FP8_E4M3_RNE   = 6,  /* OCP FP8 E4M3FN, per-tensor scale, RNE (8.0 bpw) */
    BCIR_FP_FMT_FP8_E4M3_SR    = 7,  /* OCP FP8 E4M3FN, per-tensor scale, Philox SR (8.0 bpw) */
    BCIR_FP_FMT_FP8_E5M2_RNE   = 8,  /* FP8 E5M2, per-tensor scale, RNE (8.0 bpw) */
    BCIR_FP_FMT_MXFP8_E4M3     = 9,  /* OCP MX v1.0 MXFP8 E4M3 (32-elem + E8M0, 8.25 bpw) */
    BCIR_FP_FMT_MXFP8_E5M2     = 10, /* OCP MX v1.0 MXFP8 E5M2 (32-elem + E8M0, 8.25 bpw) */
    BCIR_FP_FMT_MXFP6_E3M2     = 11, /* OCP MX v1.0 MXFP6 E3M2 (32-elem + E8M0, 6.25 bpw) */
    BCIR_FP_FMT_MXFP6_E2M3     = 12, /* OCP MX v1.0 MXFP6 E2M3 (32-elem + E8M0, 6.25 bpw) */
    BCIR_FP_FMT_MXFP4_E2M1_RNE = 13, /* OCP MX v1.0 MXFP4 E2M1 (32-elem + E8M0, 4.25 bpw) */
    BCIR_FP_FMT_MXFP4_E2M1_SR  = 14, /* OCP MX v1.0 MXFP4 E2M1 + Philox SR (4.25 bpw) */
    BCIR_FP_FMT_MXINT8         = 15, /* OCP MX v1.0 MXINT8 (32-elem + E8M0, 8.25 bpw) */
    BCIR_FP_FMT_BCIRQ8         = 16, /* BCIRQ8 v1 (g=32 signed int8 + pow2 exp, 8.50 bpw) */
    BCIR_FP_FMT_COUNT          = 17
};

/* Layer role classification for role-heterogeneous precision policies. */
enum {
    BCIR_FP_ROLE_EMBED = 0, /* tok_emb, lm_head, final_norm */
    BCIR_FP_ROLE_GDN   = 1, /* GDN-2 recurrent layers (l % 4 != 3) */
    BCIR_FP_ROLE_MLA   = 2, /* Global anchor MLA / GQA attention layers (l % 4 == 3) */
    BCIR_FP_ROLE_MLP   = 3  /* SwiGLU MLP matrices (w1, w3, w2) */
};

/* Master weight accumulation / update mode for CGD & SR experiments. */
enum {
    BCIR_FP_MASTER_FP32       = 0,
    BCIR_FP_MASTER_FP32_KAHAN = 1,
    BCIR_FP_MASTER_BF16_RNE   = 2,
    BCIR_FP_MASTER_BF16_KAHAN = 3,
    BCIR_FP_MASTER_BF16_SR    = 4
};

/* Optimizer mode for memory-bounded 400M training. */
enum {
    BCIR_FP_OPT_ADAFACTOR_BF16 = 0, /* Factored row/col v + BF16 grad (~6.0 B/p) */
    BCIR_FP_OPT_Q8_BF16        = 1, /* Q8 m,v + BF16 grad (~8.05 B/p) */
    BCIR_FP_OPT_SGDM_BF16      = 2  /* Momentum (BF16) + BF16 grad (~8.0 B/p) */
};

typedef struct {
    double max_abs_err;
    double rmse;
    double rel_l2_err;
    double sqnr_db;
    double max_bound_ratio; /* For BCIRQ8: max |w - w_hat| / 2^(e-1), must be <= 1.0 */
    uint64_t n_elems;
    uint64_t n_overflow_clip;
    uint64_t n_underflow_zero;
    uint64_t n_subnormal;
    uint64_t n_nonfinite;
    double wall_ns;
} bcir_fp_quant_stats_t;

typedef struct {
    double exact_f64;
    double naive_f32;
    double kahan_f32;
    double neumaier_f32;
    double ozaki2_f32;
    double aedaci_guard_val;
    double abs_err_naive;
    double abs_err_kahan;
    double abs_err_neumaier;
    double abs_err_ozaki2;
    double abs_err_aedaci;
    double sum_abs;
    double kappa_est;
    int aedaci_escalated;
    double ns_naive;
    double ns_kahan;
    double ns_neumaier;
    double ns_ozaki2;
    double ns_aedaci;
    double ns_f64;
} bcir_fp_dot_report_t;

typedef struct {
    uint64_t n_trials;
    uint64_t n_escalated;
    double max_res_f32;
    double max_res_f64;
    double max_res_aedaci;
    double mean_res_f32;
    double mean_res_f64;
    double mean_res_aedaci;
    double ns_per_op_f32;
    double ns_per_op_f64;
    double ns_per_op_aedaci;
} bcir_fp_wedge_report_t;

typedef struct {
    double step_ratio;
    double exact_final;
    double f32_err;
    double f32_kahan_err;
    double bf16_rne_err;
    double bf16_kahan_err;
    double bf16_sr_err;
    double bf16_rne_stalled_frac;
    double bf16_sr_stalled_frac;
} bcir_fp_cgd_report_t;

/* Model geometry specification (supports Arch7d-10M, Arch7d-400M, GQA_Full-400M). */
typedef struct {
    uint32_t d;          /* Model width (e.g. 512 or 1536) */
    uint32_t layers;     /* Layer count (e.g. 4 or 20) */
    uint32_t heads;      /* Query heads (e.g. 8 or 24) */
    uint32_t kv_heads;   /* KV heads for GQA (e.g. 4) */
    uint32_t ff;         /* SwiGLU hidden width (e.g. 928 or 2368 or 3200) */
    uint32_t mla_dc;     /* MLA latent dim (e.g. 128 or 256) */
    uint32_t mla_dr;     /* Decoupled RoPE dim (0 = NoPE-MLA, 32 = Decoupled RoPE-MLA) */
    uint32_t gate_rank;  /* GDN-2 low-rank decay/beta rank (e.g. 32 or 64) */
    uint32_t vocab;      /* Vocab size (256 bytes) */
    uint32_t is_gqa;     /* 0 = BCIR-Arch7d (3:1 GDN-2 + MLA + G1 + Canon-AC), 1 = GQA_Full */
    uint32_t seed;       /* Philox4x32-10 init seed */
    uint32_t threads;    /* Worker threads (1 or 2; bit-identical 1T == 2T) */
} bcir_fp_model_spec_t;

/* Explicit P1/P2 execution policy per computational role. */
typedef struct {
    int embed_fmt;      /* Format for tok_emb / lm_head weights */
    int gdn_fmt;        /* Format for GDN-2 projections */
    int mla_fmt;        /* Format for MLA / GQA projections */
    int mlp_fmt;        /* Format for SwiGLU MLP projections */
    int act_fmt;        /* Format for inter-layer activations (FP32 / BF16 / FP16 / MXFP8) */
    int grad_fmt;       /* Format for backward activation gradients */
    int master_mode;    /* BCIR_FP_MASTER_* */
    int opt_mode;       /* BCIR_FP_OPT_* */
    int use_kahan_norm; /* 1 = compensated norm/loss reductions */
    int apt_enable;     /* 1 = MPAT APT per-layer dynamic precision escalation */
    int aedaci_guard;   /* 1 = AEDACI conditional FP32->FP64 guard on ill-conditioned norms/softmax */
    double aedaci_kappa_thresh;
    uint32_t philox_key[2];
    uint64_t step_index;
} bcir_fp_policy_t;

typedef struct {
    double ce;
    double ppl;
    double accuracy;
    double wall_ms;
    double tok_per_s;
    double max_act_abs;
    uint64_t n_overflow_clip;
    uint64_t n_underflow_zero;
    uint64_t n_subnormal;
    uint64_t n_nonfinite;
    uint64_t n_aedaci_escalations;
} bcir_fp_eval_report_t;

typedef struct {
    double loss;
    double grad_norm;
    double wall_ms;
    double tok_per_s;
    double gflops;
    uint64_t n_overflow_clip;
    uint64_t n_underflow_zero;
    uint64_t n_subnormal;
    uint64_t n_nonfinite;
    uint64_t n_apt_upgrades;
    uint64_t n_aedaci_escalations;
} bcir_fp_step_report_t;

typedef struct {
    int fmt;
    double bpw;
    double packed_mib;
    double ms_per_tok;
    double tok_per_s;
    double eff_gib_per_s;
    double max_logit_abs_diff;
    double rel_logit_l2_diff;
    double kl_div_vs_f32;
    int top1_match;
    uint64_t kv_cache_bytes_per_tok;
    uint64_t rec_state_bytes;
} bcir_fp_packed_decode_report_t;

typedef struct bcir_fp_model bcir_fp_model_t;

/* --- Bit-level format & microkernel APIs --- */
int bcir_fp_quantize_array(const float *src,
                           float *dst,
                           size_t n,
                           int fmt,
                           const uint32_t philox_key[2],
                           uint64_t stream_id,
                           uint64_t base_elem_idx,
                           bcir_fp_quant_stats_t *out_stats);

/* Deployed 2-bitmap Dual-SVID COMP-1 matrix reconstruction (+ optional FP16 IWI5 Frobenius scale). */
int bcir_fp_comp1_svid_matrix(const float *W,
                              float *out,
                              uint32_t rows,
                              uint32_t cols,
                              int apply_iwi5,
                              double *out_gamma);

int bcir_fp_dot_suite(const float *a,
                      const float *b,
                      size_t n,
                      double aedaci_kappa_thresh,
                      int reps,
                      bcir_fp_dot_report_t *out);

int bcir_fp_wedge_guard_suite(uint64_t n_trials,
                              double ill_cond_frac,
                              double scale_c,
                              double gram_thresh,
                              uint32_t seed,
                              bcir_fp_wedge_report_t *out);

int bcir_fp_cgd_swamping_suite(double w0,
                               double step_ratio,
                               uint64_t n_steps,
                               uint32_t seed,
                               bcir_fp_cgd_report_t *out);

/* --- Full-scale 10M / 400M model APIs --- */
bcir_fp_model_t *bcir_fp_model_create(const bcir_fp_model_spec_t *spec,
                                      int alloc_train_state,
                                      int opt_mode);
void bcir_fp_model_destroy(bcir_fp_model_t *m);

uint64_t bcir_fp_model_n_params(const bcir_fp_model_t *m);
uint64_t bcir_fp_model_mlp_params(const bcir_fp_model_t *m);
uint64_t bcir_fp_model_gdn_params(const bcir_fp_model_t *m);
uint64_t bcir_fp_model_mla_params(const bcir_fp_model_t *m);
uint64_t bcir_fp_model_embed_params(const bcir_fp_model_t *m);
uint64_t bcir_fp_model_kv_bytes_per_tok(const bcir_fp_model_t *m);
uint64_t bcir_fp_model_rec_state_bytes(const bcir_fp_model_t *m);
uint64_t bcir_fp_model_persistent_train_bytes(const bcir_fp_model_t *m);

/* Copy flat FP32 weights in/out (for checkpointing, COMP-1, and IWI5 tests), and copy BF16 grads out. */
int bcir_fp_model_copy_weights_out(const bcir_fp_model_t *m, float *dst, size_t n);
int bcir_fp_model_copy_weights_in(bcir_fp_model_t *m, const float *src, size_t n);
int bcir_fp_model_copy_grads_out(const bcir_fp_model_t *m, float *dst, size_t n);

/* Apply COMP-1 2-bitmap SVID (+ optional IWI5 Frobenius RMS restoration) on roles in compress_roles_mask
 * and quantize non-selected roles to other_roles_fmt (e.g., BCIRQ8 for hybrid deploy or FP32 for isolated
 * per-role sensitivity ablations), returning exact byte footprint matching the reconstructed representation. */
int bcir_fp_model_apply_comp1_ptq(bcir_fp_model_t *m,
                                  const float *src_fp32,
                                  int apply_iwi5_rms,
                                  int compress_roles_mask, /* bit0=embed, bit1=gdn, bit2=mla, bit3=mlp */
                                  int other_roles_fmt,
                                  double *out_comp1_mib,
                                  double *out_eff_bpw,
                                  double *out_mean_iwi5_gamma);

/* Quantize 100% of model weights (all linear matrices + norms, Canon-AC, MLA bg1, GDN wa1/wa2/wb1/wb2)
 * per-tensor from src_fp32 into m->weights according to policy's per-role formats so Stage 3 PTQ evaluation
 * matches its exact accounted storage footprint parameter-for-parameter. */
int bcir_fp_model_quantize_weights_by_role(bcir_fp_model_t *m,
                                           const float *src_fp32,
                                           const bcir_fp_policy_t *policy,
                                           bcir_fp_quant_stats_t *out_stats);

/* Evaluate sequence [0..seq_len-1] predicting targets [0..seq_len-1] under policy.
 * If out_logits != NULL, writes seq_len * vocab logits (FP32).
 * If use_f64_ref != 0, executes every op in true IEEE binary64 (on-the-fly weight promotion, 0 extra weight RAM!). */
int bcir_fp_model_eval(const bcir_fp_model_t *m,
                       const uint32_t *tokens,
                       const uint32_t *targets,
                       uint32_t seq_len,
                       const bcir_fp_policy_t *policy,
                       int use_f64_ref,
                       float *out_logits,
                       double *out_layer_rms, /* optional [layers] */
                       bcir_fp_eval_report_t *out_report);

/* Execute one layer-checkpointed (TRAIN-OPT-11) forward + backward + optimizer step. */
int bcir_fp_model_train_step(bcir_fp_model_t *m,
                             const uint32_t *tokens,
                             const uint32_t *targets,
                             uint32_t seq_len,
                             double lr,
                             double weight_decay,
                             double grad_clip,
                             const bcir_fp_policy_t *policy,
                             int *layer_fmts_inout, /* optional [layers] for APT escalation */
                             bcir_fp_step_report_t *out_report);

/* Pack all model weights into true compact memory representation for `fmt` and benchmark
 * real single-token autoregressive decode latency (n_steps steps after 16-tok warmup),
 * plus logit divergence vs FP32 baseline on the final token. */
int bcir_fp_model_packed_decode_bench(const bcir_fp_model_t *m,
                                      const uint32_t *seed_tokens,
                                      uint32_t seed_len,
                                      uint32_t n_decode_steps,
                                      int fmt,
                                      bcir_fp_packed_decode_report_t *out_report);

/* Measure per-layer Lipschitz gain and local format error on a real calibration sequence
 * (feeds directly into bcir.kbcir.precision_contracts Experiment B!). */
int bcir_fp_model_layer_sensitivity(const bcir_fp_model_t *m,
                                    const uint32_t *tokens,
                                    uint32_t seq_len,
                                    int probe_fmt,
                                    double *out_local_err_l2,  /* [layers] */
                                    double *out_lip_gain,      /* [layers] */
                                    double *out_layer_ms);     /* [layers] */

#ifdef __cplusplus
}
#endif

#endif /* BCIR_FP400M_ENGINE_H */
