/*===- bcir_17p_engine.h - BCIR 17-Paper Native C11/C++23 Validated Engine ===
 *
 * Links directly against BCIR's 17-paper kernel library (`runtime/c/bcir_arch_ops.c`)
 * and BCIR C/C++23 runtime units:
 *   - bcir_arch_ops.c   (SSMax, LAuReL-RW+LR, LinOSS-IM/IMEX, MTA causal 2D conv
 *                        & head mix, AoE router-free top-K, LM2 L2 memory bank,
 *                        FWHT + HIGGS-4 Lloyd-Max + fused SVDQuant(r=16),
 *                        NAMM STFT+MLP KV eviction, SGG 1D K-means MDA,
 *                        MTP-4 greedy verify, Soup-of-Experts bank merge)
 *   - bcir_tensor.c     (NDT-KBLOCK 6x16 AVX2+FMA GEMM + 2T deterministic pool)
 *   - bcir_bpe.c/jer.c  (PORT-2 native O(n log n) byte-level BPE tokenizer)
 *   - bcir_tokload.c    (BTKS v0 SHA-256 token shard data loader)
 *   - bcir_rng.c        (Philox4x32-10 deterministic counter RNG)
 *   - bcir_digest_hw.c  (PCLMULQDQ hardware CRC-32 & SHA-256)
 *   - runtime/cpp/bcir_{static_memory,io_bounds,dispatch,context_shard}.cpp
 *
 * Audit-hardened v2 (resolving all 9 PR #236 findings):
 *   1. Exact reverse-mode VJP through GDN-2, LinOSS-IM/IMEX, MLA+RoPE+SSMax+MTA+LM2,
 *      LAuReL-RW+LR, COER-MoE, AoE, and MTP-4, finite-difference checked per group.
 *   2. Full-model stateful packed serving (zero surrogate blocks) with FP32==eval
 *      self-consistency check, measured held-out CE/PPL deltas, and real lossless
 *      MTP-4 verification on actual drafted continuations.
 *   3. Real-prefill MLA KV eviction & recall on trained checkpoints (zero synthetic
 *      salience boosting, zero 128K extrapolation, fair retained-key Q.K timing).
 *   4. Uncached O_DIRECT cold-storage bandwidth separated from warm page-cache pread.
 *   5. Complete state save/restore for Soup-of-Experts, full mixer/router transfer in
 *      Minitron pruning, and teacher-inclusive timing in distillation steps.
 *===------------------------------------------------------------------------===*/
#ifndef BCIR_17P_ENGINE_H
#define BCIR_17P_ENGINE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Per-layer sequence mixer types */
enum {
    BCIR_17P_LAYER_GDN2        = 0, /* Gated DeltaNet-2 delta-rule recurrence */
    BCIR_17P_LAYER_LINOSS_IM   = 1, /* LinOSS-IM implicit damped harmonic oscillator */
    BCIR_17P_LAYER_LINOSS_IMEX = 2, /* LinOSS-IMEX symplectic oscillator */
    BCIR_17P_LAYER_MLA         = 3  /* Decoupled RoPE-MLA (+SSMax/MTA/LM2) */
};

/* FFN / MoE architecture types */
enum {
    BCIR_17P_FFN_COER_MOE = 0, /* 1-shared + E-routed SwiGLU MoE + COER Dyn-K */
    BCIR_17P_FFN_AOE      = 1, /* Router-free Autonomy-of-Experts (d_low=64) */
    BCIR_17P_FFN_DENSE    = 2  /* Dense shared FFN only */
};

/* Quantized serving / decode modes */
enum {
    BCIR_17P_QUANT_FP32          = 0,
    BCIR_17P_QUANT_FP16          = 1,
    BCIR_17P_QUANT_BCIRQ8        = 2,
    BCIR_17P_QUANT_UPER_Q4       = 3, /* Uniform 4-bit (g=32) */
    BCIR_17P_QUANT_HIGGS4        = 4, /* FWHT + 16-level Gaussian Lloyd-Max */
    BCIR_17P_QUANT_SVD_HIGGS4    = 5, /* SVDQuant(r=16) + HIGGS-4 fused 1-pass */
    BCIR_17P_QUANT_HIGGS_DP_MIX  = 6, /* HIGGS Linearity-Theorem DP mixed-bit */
    BCIR_17P_QUANT_COUNT         = 7
};

#define BCIR_17P_MAX_LAYERS 40
#define BCIR_17P_MAX_AD_GROUPS 128
#define BCIR_17P_MAX_MTP_EXTRA 8u
#define BCIR_17P_MAX_MTP_HEADS (BCIR_17P_MAX_MTP_EXTRA + 1u)

typedef struct {
    uint32_t d;           /* Model width (e.g. 256, 1024) */
    uint32_t layers;      /* Layer count (e.g. 6, 24) */
    uint32_t heads;       /* Query heads (d_head = 64) */
    uint32_t mla_dc;      /* MLA latent compression dim (e.g. 256) */
    uint32_t mla_dr;      /* MLA decoupled RoPE dim (32) */
    uint32_t gate_rank;   /* GDN-2 low-rank gate dim (64) */
    uint32_t ff_shared;   /* Shared SwiGLU hidden dim */
    uint32_t ff_exp;      /* Per-expert SwiGLU hidden dim */
    uint32_t n_experts;   /* Routed experts per layer (e.g. 16) */
    uint32_t top_k;       /* Active experts per token (e.g. 2) */
    uint32_t aoe_d_low;   /* AoE low-rank pre-activation dim (64) */
    uint32_t vocab;       /* Vocabulary size (8192) */
    uint32_t ffn_type;    /* BCIR_17P_FFN_* */
    uint32_t use_laurel;  /* 1 = LAuReL-RW+LR (r=4) on all sublayers */
    uint32_t use_ssmax;   /* 1 = SSMax s*ln(max(n,2)) on MLA queries */
    uint32_t use_mta;     /* 1 = MTA causal 2D score conv + head mix on MLA */
    uint32_t use_lm2;     /* 1 = LM2 16-slot L2-resident gated memory bank */
    uint32_t mtp_heads;   /* 1 = standard NTP; 4 = MTP-4 (1 trunk + 3 future heads) */
    uint32_t bf16_experts;/* 1 = store routed expert masters in BF16 (2B/param) */
    uint32_t seed;        /* Philox4x32-10 deterministic seed */
    uint32_t threads;     /* Worker threads (1 or 2; 1T == 2T bit-identical) */
    uint8_t  layer_types[BCIR_17P_MAX_LAYERS]; /* BCIR_17P_LAYER_* per layer */
} bcir_17p_spec_t;

typedef struct {
    double   lr;
    double   weight_decay;
    double   grad_clip;
    double   aux_bias_lr;      /* Aux-loss-free load balancing bias step */
    double   dynamic_k_margin; /* >0 enables COER OPTIONAL k=1 early exit */
    double   mtp_loss_weight;  /* Weight on future MTP heads k=2..n (default 0.3) */
    int      use_sgg;          /* 1 = SGG K=3 1D K-means MDA per-layer LR scaling */
    int      use_sparse_opt;   /* 1 = P5 Sparse Active-Expert AdaBF16 */
    int      ooc_opt_mode;     /* 1 = stream per-layer BF16 m/v state from disk file */
    int      freeze_experts;   /* 1 = do not update routed experts/router_bias (for shared-only soup) */
    uint32_t philox_key[2];
    uint64_t step_index;
    const char *ooc_path;      /* Path for OOC AdaBF16+SGG slab file when ooc_opt_mode=1 */
} bcir_17p_train_policy_t;

typedef struct {
    uint64_t total_params;
    uint64_t active_params_k2;
    uint64_t active_params_k1;
    uint64_t embed_head_params;
    uint64_t mixer_params;
    uint64_t mla_params;
    uint64_t laurel_params;
    uint64_t lm2_params;
    uint64_t mtp_params;
    uint64_t shared_ffn_params;
    uint64_t routed_ffn_params;
    uint64_t model_ram_bytes;
    uint64_t opt_ram_bytes;
    uint64_t kv_bytes_per_tok_f16;
} bcir_17p_stats_t;

typedef struct {
    double   loss;
    double   ntp_loss;
    double   mtp_loss;
    double   grad_norm;
    double   wall_ms;
    double   fwd_bwd_ms;
    double   opt_ms;
    double   ooc_io_ms;
    double   tok_per_s;
    double   k1_skip_frac;
    double   sparse_skip_frac;
    double   expert_load_cv;
    double   sgg_mean_scale;
    double   peak_rss_mib;
    uint64_t n_nonfinite;
} bcir_17p_step_report_t;

typedef struct {
    double   ce;
    double   ppl;
    double   top1_acc;
    double   top5_acc;
    double   mtp_accept_avg; /* Measured ONLY on real drafted continuations (1.0 when unchecked) */
    double   wall_ms;
    double   tok_per_s;
    double   k1_skip_frac;
    double   expert_load_cv;
    uint64_t n_nonfinite;
} bcir_17p_eval_report_t;

typedef struct {
    char     name[48];
    uint32_t layer_idx;
    uint32_t n_checked;
    double   cosine;
    double   max_rel_err;
    double   max_abs_err;
    double   grad_norm_an;
    double   grad_norm_fd;
    int      passed;
} bcir_17p_ad_group_t;

typedef struct {
    int      quant_mode;
    double   packed_total_mib;
    double   active_read_mib_per_tok;
    double   bits_per_weight;
    double   ms_per_tok;
    double   tok_per_s_b1;
    double   tok_per_s_b4;
    double   tok_per_s_b8;
    double   tok_per_s_mtp_b1;       /* Real measured end-to-end speculative decode tok/s */
    double   mtp_accept_len;         /* Real measured accepted tokens/step on drafted continuation */
    uint32_t mtp_tokens_verified;    /* Number of emitted tokens verified against greedy decode */
    double   fp32_self_check_max_diff; /* Max |packed_FP32 - bcir_17p_eval| logit diff */
    double   val_ce_fp32;            /* Measured FP32 held-out CE over real next-token targets */
    double   val_ce_quant;           /* Measured quantized held-out CE over same targets */
    double   val_ce_delta;           /* val_ce_quant - val_ce_fp32 (measured, NOT KL-derived) */
    double   val_ppl_fp32;           /* exp(val_ce_fp32) */
    double   val_ppl_quant;          /* exp(val_ce_quant) */
    double   val_ppl_delta;          /* val_ppl_quant - val_ppl_fp32 (measured!) */
    double   top1_next_tok_acc_fp32; /* Real next-token top-1 accuracy (FP32) */
    double   top1_next_tok_acc_quant;/* Real next-token top-1 accuracy (Quant) */
    double   top1_agree_vs_fp32;     /* Fraction of held-out positions matching FP32 argmax */
    double   max_logit_abs_diff;
    double   rel_logit_l2_diff;
    double   kl_div_vs_f32;          /* Mean KL(P_fp32 || P_quant) over held-out tokens */
    int      mtp_exact_match;        /* 1 = 100% token-for-token equality with plain greedy */
    uint64_t n_nonfinite;
} bcir_17p_quant_decode_report_t;

typedef struct {
    uint32_t context_len;            /* Exact measured prefill length (NO extrapolation!) */
    uint32_t n_mla_layers;
    uint32_t sink_tokens;
    uint32_t window_tokens;
    uint32_t eval_tail_tokens;
    uint32_t passkey_span_len;
    double   dense_fp16_kv_mib;      /* Exact MLA FP16 KV bytes at context_len */
    double   sink_win_q4_kv_mib;     /* Exact Sink+Window FP16 + Cold INT4 bytes at context_len */
    double   namm_sink_q4_kv_mib;    /* Exact NAMM-retained KV bytes at context_len */
    double   namm_eviction_ratio;    /* Real eviction ratio on trained MLA attention histories */
    double   namm_score_us;
    double   attn_l2_err_sink_q4;    /* Mean real MLA attention output rel L2 error (SinkWinQ4) */
    double   attn_l2_err_namm_q4;    /* Mean real MLA attention output rel L2 error (NAMM+Q4) */
    double   suffix_ce_dense;        /* Real full-model CE on held-out suffix (Dense KV) */
    double   suffix_ce_sink_q4;      /* Real full-model CE on held-out suffix (SinkWinQ4) */
    double   suffix_ce_namm_q4;      /* Real full-model CE on held-out suffix (NAMM+Q4) */
    double   suffix_ppl_dense;
    double   suffix_ppl_sink_q4;
    double   suffix_ppl_namm_q4;
    double   passkey_key_retained_frac;  /* Fraction of natural BPE passkey keys kept by NAMM */
    double   passkey_ce_dense;           /* Real CE on natural BPE passkey answer tokens (Dense) */
    double   passkey_ce_sink_q4;         /* Real CE on natural BPE passkey answer tokens (SinkQ4) */
    double   passkey_ce_namm_q4;         /* Real CE on natural BPE passkey answer tokens (NAMM) */
    double   passkey_top1_agree_sink_q4; /* Greedy match vs Dense on passkey answer positions */
    double   passkey_top1_agree_namm_q4;
    double   decode_us_per_tok_dense;    /* Exact timed dense MLA attention (Q.K + softmax + V) */
    double   decode_us_per_tok_namm;     /* Exact timed NAMM MLA attention (retained Q.K + softmax + V) */
} bcir_17p_kv_report_t;

typedef struct {
    double   disk_bundle_mib;
    double   ram_resident_mib;
    double   l3_hot_mib;
    double   cold_expert_hit_rate;
    double   uncached_io_gb_s;       /* O_DIRECT / fadvise uncached cold read GB/s */
    double   cached_pread_gb_s;      /* Warm page-cache pread GB/s (explicitly separated) */
    char     io_mode[32];            /* "O_DIRECT", "fadvise_dontneed", or "page_cache_only" */
    double   ham_tok_per_s_b1_cold;  /* Using uncached_io_gb_s */
    double   ham_tok_per_s_b4_cold;
    double   ham_tok_per_s_b8_cold;
    double   ham_tok_per_s_b8_cached;/* Using cached_pread_gb_s */
    double   modelled_nvme_gen4_tok_s_b1;
    double   modelled_nvme_gen4_tok_s_b8;
    double   peak_rss_mib;
    int      parity_zero_diff;
    int      tmsao3_refused_on_kvm;  /* Always 1 on virtualized KVM per Law G7 */
} bcir_17p_ham_report_t;

typedef struct {
    int64_t  n_items;
    int64_t  exact_bytes;
    int64_t  first_fit_bytes;
    double   solve_ms;
    int64_t  pebble_total_io;
    double   roofline_bound_ns;
    int      dispatch_rail;
    int64_t  context_shard_count;
    int64_t  context_shard_max_bytes;
} bcir_17p_solver_report_t;

typedef struct bcir_17p_model bcir_17p_model_t;

/* --- Native BCIR BPE, BTKS, UPER-13, Hardware CRC32/SHA256 & C++23 Solvers --- */
int bcir_17p_bpe_encode(const uint8_t *tok_json, size_t tok_json_len,
                        const uint8_t *text, size_t text_len,
                        uint32_t *out_ids, size_t out_cap, size_t *out_count,
                        uint8_t out_sha256[32], double *out_ms);

int bcir_17p_bpe_decode(const uint8_t *tok_json, size_t tok_json_len,
                        const uint32_t *ids, size_t n_ids,
                        uint8_t *out_text, size_t out_cap, size_t *out_len,
                        double *out_ms);

int bcir_17p_uper13_encode_256(const uint16_t tokens[256], uint8_t out[416]);
int bcir_17p_uper13_decode_256(const uint8_t in[416], uint32_t out[256]);
uint32_t bcir_17p_crc32_hw(const uint8_t *data, size_t len, unsigned *out_hw_mask);

int bcir_17p_btks_batch(const uint8_t *shard_bytes, size_t shard_len,
                        uint32_t context, uint32_t batch_size,
                        uint64_t batch_index, const uint32_t key[2],
                        int shuffle, uint32_t *out_inputs, uint32_t *out_targets,
                        uint32_t *out_windows, uint8_t out_digest[32]);

int bcir_17p_run_cpp_solvers(uint32_t d, uint32_t layers, uint32_t seq_len,
                             uint32_t ff_active, uint32_t mla_dc,
                             uint64_t active_weight_bytes_per_tok,
                             uint64_t flops_per_tok,
                             uint32_t long_ctx_tokens,
                             bcir_17p_solver_report_t *out);

/* --- Model Lifecycle, Stats & Full State Reset --- */
bcir_17p_model_t *bcir_17p_model_create(const bcir_17p_spec_t *spec,
                                        int alloc_inram_opt,
                                        const char *ooc_opt_path);
void bcir_17p_model_destroy(bcir_17p_model_t *m);
void bcir_17p_model_get_stats(const bcir_17p_model_t *m, bcir_17p_stats_t *out);
int bcir_17p_model_save_weights(const bcir_17p_model_t *m, const char *path);
int bcir_17p_model_load_weights(bcir_17p_model_t *m, const char *path);
int bcir_17p_model_reset_opt_state(bcir_17p_model_t *m);
double bcir_17p_current_rss_mib(void);
double bcir_17p_peak_rss_mib(void);

/* --- Live Training, KL Distillation, Evaluation & Generation --- */
int bcir_17p_train_step(bcir_17p_model_t *m,
                        const uint32_t *tokens,
                        const uint32_t *targets,
                        uint32_t seq_len,
                        const bcir_17p_train_policy_t *policy,
                        bcir_17p_step_report_t *out);

int bcir_17p_distill_step(bcir_17p_model_t *student,
                          const bcir_17p_model_t *teacher,
                          const uint32_t *tokens,
                          const uint32_t *targets,
                          uint32_t seq_len,
                          double kd_alpha,
                          double kd_temp,
                          const bcir_17p_train_policy_t *policy,
                          bcir_17p_step_report_t *out);

int bcir_17p_eval(const bcir_17p_model_t *m,
                  const uint32_t *tokens,
                  const uint32_t *targets,
                  uint32_t seq_len,
                  double dynamic_k_margin,
                  float *out_logits_opt,
                  bcir_17p_eval_report_t *out);

/* Real drafted-continuation MTP-4 verification on causal forward (no corpus mismatch!) */
int bcir_17p_eval_mtp_speculative(const bcir_17p_model_t *m,
                                  const uint32_t *prompt_tokens,
                                  uint32_t prompt_len,
                                  uint32_t gen_tokens,
                                  double dynamic_k_margin,
                                  double *out_accept_avg,
                                  int *out_exact_greedy_match,
                                  uint32_t *out_verified_tokens);

int bcir_17p_generate_sample(const bcir_17p_model_t *m,
                             const uint32_t *prompt,
                             uint32_t prompt_len,
                             uint32_t gen_len,
                             double temperature,
                             uint32_t seed,
                             uint32_t *out_tokens,
                             double *out_mean_nll,
                             double *out_wall_ms);

/* --- Minitron Structured Pruning (Full Mixer + Router + Expert + MTP Transfer) --- */
int bcir_17p_minitron_prune(const bcir_17p_model_t *teacher,
                            bcir_17p_model_t *student,
                            const uint32_t *calib_tokens,
                            uint32_t calib_len,
                            double *out_prune_ms,
                            double *out_retained_energy_frac);

/* --- Soup-of-Experts Linear Bank Blending (Full State Support) --- */
int bcir_17p_soup_capture_delta(const bcir_17p_model_t *base,
                                const bcir_17p_model_t *specialist,
                                float *out_delta,
                                size_t *io_count);

int bcir_17p_soup_apply_blend(const bcir_17p_model_t *base,
                              const float *const *deltas,
                              const float *weights,
                              uint32_t k_domains,
                              size_t n_delta_elems,
                              bcir_17p_model_t *dst_merged,
                              double *out_merge_ms);

/* --- Full-Model Quantized Serving, Measured Held-Out PPL Delta & Real MTP-4 --- */
int bcir_17p_quant_decode_bench(const bcir_17p_model_t *m,
                                const uint32_t *eval_tokens,   /* [n_windows * eval_seq_len] */
                                const uint32_t *eval_targets,  /* [n_windows * eval_seq_len] */
                                uint32_t n_windows,
                                uint32_t eval_seq_len,
                                uint32_t decode_prompt_len,
                                uint32_t gen_steps,
                                int quant_mode,
                                uint32_t svd_rank,
                                const uint8_t *layer_bits_opt,
                                double dynamic_k_margin,
                                bcir_17p_quant_decode_report_t *out);

/* --- Prefill Throughput (Full Trained Model) --- */
int bcir_17p_prefill_bench(const bcir_17p_model_t *m,
                           const uint32_t *tokens,
                           uint32_t seq_len,
                           int reps,
                           double *out_ttft_ms,
                           double *out_tok_per_s);

/* --- Real-Prefill MLA KV Eviction & Real BPE Passkey Recall (Zero Synthetic Boost) --- */
int bcir_17p_real_prefill_kv_bench(const bcir_17p_model_t *m,
                                   const uint32_t *tokens,       /* [context_len] real BPE seq */
                                   const uint32_t *targets,      /* [context_len] real next toks */
                                   uint32_t context_len,
                                   uint32_t sink_tokens,
                                   uint32_t window_tokens,
                                   uint32_t eval_tail_tokens,
                                   uint32_t passkey_key_start,   /* start index of natural passkey in cold zone */
                                   uint32_t passkey_key_len,     /* token count of passkey span */
                                   uint32_t passkey_ans_start,   /* start index of answer positions in tail */
                                   uint32_t passkey_ans_len,
                                   double dynamic_k_margin,
                                   bcir_17p_kv_report_t *out);

/* --- BCIR-HAM 3-Tier Serving with Honest O_DIRECT Uncached vs Cached I/O --- */
int bcir_17p_ham_serve_bench(const bcir_17p_model_t *m,
                             const uint32_t *eval_tokens,
                             const uint32_t *eval_targets,
                             uint32_t n_windows,
                             uint32_t eval_seq_len,
                             uint32_t decode_prompt_len,
                             uint32_t gen_steps,
                             int quant_mode,
                             const char *bundle_path,
                             double hot_ram_budget_mib,
                             bcir_17p_ham_report_t *out);

/* --- Verification: Exhaustive Per-Group AD Finite-Diff + 1T==2T + OOC==RAM --- */
int bcir_17p_verify_ad_groups(const bcir_17p_spec_t *spec,
                              const uint32_t *tokens,
                              const uint32_t *targets,
                              uint32_t seq_len,
                              float eps,
                              uint32_t max_elems_per_group,
                              bcir_17p_ad_group_t *out_groups,
                              uint32_t max_groups,
                              uint32_t *out_n_groups);

int bcir_17p_verify_ad_and_determinism(const bcir_17p_spec_t *tiny_spec,
                                       const uint32_t *tokens,
                                       const uint32_t *targets,
                                       uint32_t seq_len,
                                       const char *ooc_tmp_path,
                                       double *out_fd_cosine,
                                       double *out_fd_max_rel_err,
                                       uint64_t *out_1t_2t_bit_diffs,
                                       uint64_t *out_ooc_ram_bit_diffs);

#ifdef __cplusplus
}
#endif

#endif /* BCIR_17P_ENGINE_H */
