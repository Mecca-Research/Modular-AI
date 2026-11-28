/*===- bcir_stateful_probe_v2.h - Output Boundary, FWP-Snapshot & ES/Search ---===
 * Study-local ISO C11 companion to BCIR's ABI 6 runtime (bcir_mixer_ext.h).
 * Preserves exact single-token stateful decode parity (< 1.3e-5 vs bcir_ext_forward)
 * with dynamic vocab-sized buffers and adds native C11 support for:
 *   - Upgrade 2: Output-boundary control (final_norm gain scaling + sparse
 *                control-token logit bias vector).
 *   - Upgrade 3: BCIR-FWP-Snapshot (exact binary save/restore of full episode
 *                state and compact GDN-2 fast-weight state S_t, plus backward
 *                delta-rule state revision erasing failure drift modes while
 *                preserving orthogonal prefix bindings).
 *   - Upgrade 6: Deterministic forward-only ES/MeZO perturbation on low-dim Tier 2
 *                weight slices + matched-budget Best-of-K verifier-guided search.
 *===---------------------------------------------------------------------------===*/
#ifndef BCIR_STATEFUL_PROBE_V2_H
#define BCIR_STATEFUL_PROBE_V2_H

#include "bcir_mixer_ext.h"
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define BCIR_PROBE_MAX_HEADS 32u
#define BCIR_PROBE_MAX_CTRL_BIAS 32u

typedef struct bcir_ssp_config {
  /* Tier 1A: Live GDN-2 / DeltaNet recurrent state-space interventions */
  float gdn_alpha_shift;
  float gdn_erase_shift;
  float gdn_write_shift;
  float state_echo_damp;
  uint32_t adaptive_echo_only;
  uint32_t echo_ngram;
  uint32_t echo_window;
  /* Tier 1B: Live Global Attention (NoPE-MLA / GQA) & G1 runtime interventions */
  float mla_repeat_logit_bias;
  float g1_head_bias[BCIR_PROBE_MAX_HEADS];
  uint32_t enable_g1_bias;
  /* Tier 1C: Decoding-harness controls */
  float rep_penalty;
  float presence_penalty;
  float ngram_block_penalty;
  uint32_t rep_window;
  uint32_t max_pos_cap;
  /* Upgrade 2: Output-boundary control (final_norm gain + sparse control-token logit bias) */
  float final_norm_gain; /* 0.0 -> default 1.0 (no-op) */
  uint32_t n_ctrl_biases;
  uint32_t ctrl_apply_always; /* 0 = generation steps only, 1 = every step (for CE/KL eval) */
  uint32_t ctrl_tok_ids[BCIR_PROBE_MAX_CTRL_BIAS];
  float ctrl_tok_bias[BCIR_PROBE_MAX_CTRL_BIAS];
} bcir_ssp_config;

typedef struct bcir_probe_step_out {
  float *resid_post_mlp;
  float *mlp_hidden;
  float *g1_gates;
  float *gdn_alpha;
  float *gdn_erase;
  float *gdn_write;
  float *state_norm;
  float *state_cos_echo;
  float *attn_repeat;
  float *attn_entropy;
} bcir_probe_step_out;

typedef struct bcir_fwp_revision_stats {
  double mean_drift_norm;
  double mean_retain_cos;
  double max_sigma1;
  uint32_t revised_heads;
} bcir_fwp_revision_stats;

typedef struct bcir_stateful_ctx bcir_stateful_ctx;

BCIR_DT_API bcir_stateful_ctx *bcir_stateful_create(const bcir_ext_model *m,
                                                    const bcir_ext_spec *spec,
                                                    uint32_t max_seq);
BCIR_DT_API void bcir_stateful_destroy(bcir_stateful_ctx *ctx);
BCIR_DT_API void bcir_stateful_reset(bcir_stateful_ctx *ctx);
BCIR_DT_API void bcir_stateful_sync_weights(bcir_stateful_ctx *ctx, const bcir_ext_model *m);
BCIR_DT_API uint32_t bcir_stateful_pos(const bcir_stateful_ctx *ctx);

/* Advance one token, writing [vocab] logits and optional layer activation probes. */
BCIR_DT_API int bcir_stateful_step(bcir_stateful_ctx *ctx,
                                   uint32_t token_id,
                                   int in_generation,
                                   const bcir_ssp_config *ssp,
                                   float *out_logits,
                                   bcir_probe_step_out *probe);

/* Fast C greedy/SSP batch rollout */
BCIR_DT_API int bcir_stateful_generate_batch(bcir_stateful_ctx *ctx,
                                             const uint32_t *prompts,
                                             size_t n_prompts,
                                             uint32_t prompt_len,
                                             uint32_t gen_len,
                                             const bcir_ssp_config *ssp,
                                             uint32_t *out_tokens,
                                             float *out_entropy,
                                             uint8_t *out_echo);

/* Exact teacher-forced CE & KL evaluation with optional Upgrade 2 output-boundary config */
BCIR_DT_API int bcir_stateful_eval_ce_kl(bcir_stateful_ctx *ctx,
                                         const uint32_t *seqs,
                                         size_t n_seqs,
                                         uint32_t seq_len,
                                         const bcir_ssp_config *ssp_test,
                                         double *out_ce_base,
                                         double *out_ce_test,
                                         double *out_kl);

/* ==================== Upgrade 3: BCIR-FWP-Snapshot & Backward Revision ==================== */
/* Compact recurrent fast-weight state (GDN-2 / KDA / DeltaNet S_t only) byte count & save/restore */
BCIR_DT_API size_t bcir_fwp_fast_weight_bytes(const bcir_stateful_ctx *ctx, int fp32_compress);
BCIR_DT_API int bcir_fwp_fast_weight_save(const bcir_stateful_ctx *ctx,
                                          int fp32_compress,
                                          void *dst,
                                          size_t dst_bytes);
BCIR_DT_API int bcir_fwp_fast_weight_restore(bcir_stateful_ctx *ctx,
                                             int fp32_compress,
                                             const void *src,
                                             size_t src_bytes);

/* Full exact episode snapshot (pos + tok_hist + Canon + GDN-2 S_t + MLA/GQA KV up to pos) */
BCIR_DT_API size_t bcir_fwp_episode_max_bytes(const bcir_stateful_ctx *ctx);
BCIR_DT_API int bcir_fwp_episode_save(const bcir_stateful_ctx *ctx,
                                      void *dst,
                                      size_t dst_cap,
                                      size_t *out_written);
BCIR_DT_API int bcir_fwp_episode_restore(bcir_stateful_ctx *ctx,
                                         const void *src,
                                         size_t src_bytes);

/* Backward delta-rule state revision:
 * Given ctx currently restored to snap_ep, extracts the dominant rank-1 drift mode
 * (sigma1 * u * v^T) of (S_fail - S_snap) per GDN-2 layer/head and projects it out:
 *   S <- S_snap - eta_erase * u * (u^T S_snap) - gamma_anti * sigma1 * u * v^T
 * preserving orthogonal earlier factual bindings while breaking echo attractors. */
BCIR_DT_API int bcir_fwp_revise_state(bcir_stateful_ctx *ctx,
                                      const void *snap_fw_fp64,
                                      const void *fail_fw_fp64,
                                      size_t fw_bytes,
                                      double eta_erase,
                                      double gamma_anti,
                                      bcir_fwp_revision_stats *out_stats);

/* Rollout with online stall/loop detection & FWP-Snapshot rollback + backward revision:
 * mode = 0: forward-only (no rollback)
 * mode = 1: blind full reset on stall (forgets prefix!)
 * mode = 2: FWP-Snapshot rollback to pre-stall checkpoint + banned next token
 * mode = 3: FWP-Snapshot rollback + backward delta-rule state revision + banned next token */
BCIR_DT_API int bcir_stateful_generate_fwp_episode(bcir_stateful_ctx *ctx,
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
                                                   double *out_avg_retain_cos);

/* ==================== Upgrade 6: Forward-Only ES/MeZO & Best-of-K Search ==================== */
/* Deterministic SplitMix64 Rademacher/Gaussian in-place perturbation on arbitrary slices */
BCIR_DT_API int bcir_es_perturb_slices(float *weights,
                                       size_t n_params,
                                       const size_t *offsets,
                                       const size_t *lengths,
                                       size_t n_slices,
                                       uint64_t seed,
                                       float scale,
                                       int gaussian);

/* Matched-budget Best-of-K stochastic sampling with online self-verifier (zero oracle leakage) */
BCIR_DT_API int bcir_stateful_generate_best_of_k(bcir_stateful_ctx *ctx,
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
                                                 float *out_best_vscore);

#ifdef __cplusplus
}
#endif
#endif
