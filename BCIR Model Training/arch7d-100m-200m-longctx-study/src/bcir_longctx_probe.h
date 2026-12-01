/*===- bcir_longctx_probe.h - Absorbed-MLA Streaming Long-Context C11 Probe ---===
 * Exact streaming incremental evaluator, absorbed-latent NoPE/RoPE-MLA KV cache,
 * test-time log_n / Scalable-Softmax & NTK-RoPE scaling, natural copy-recall,
 * and needle-in-a-haystack evaluator linking directly against BCIR ABI 6.
 *===---------------------------------------------------------------------------===*/
#ifndef BCIR_LONGCTX_PROBE_H
#define BCIR_LONGCTX_PROBE_H

#include "bcir_mixer_ext.h"
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
  BCIR_LC_LOGN_OFF      = 0, /* exact ABI 6 unscaled 1/sqrt(dh) */
  BCIR_LC_LOGN_LINEAR   = 1, /* (1 + kappa * max(0, ln((pos+1)/train_ctx))) / sqrt(dh) */
  BCIR_LC_LOGN_SQRT     = 2  /* sqrt(ln(pos+1) / ln(train_ctx)) / sqrt(dh) when pos+1 > train_ctx */
};

typedef struct bcir_lc_attn_cfg {
  int nope_logn_mode;       /* BCIR_LC_LOGN_* */
  uint32_t train_ctx;       /* reference training context length (e.g. 512) */
  double logn_kappa;        /* slope for BCIR_LC_LOGN_LINEAR */
  double rope_base_override;/* > 0 overrides spec->rope_base at eval time (e.g. NTK 500000) */
  uint32_t far_dist_thresh; /* distance threshold for far_attn_mass (default 512) */
} bcir_lc_attn_cfg;

typedef struct bcir_lc_stream_metrics {
  double ce;                /* mean cross-entropy (NAN whenever nonfinite > 0) */
  double accuracy;
  double mean_attn_entropy;
  double mean_attn_sink;
  double mean_far_attn_mass;
  double max_gdn_state_norm;
  double final_gdn_state_norm;
  double total_ms;
  double attn_scan_ms;
  double proj_ms;
  size_t state_bytes;
  size_t kv_cache_bytes;
  size_t rec_state_bytes;
  uint64_t evaluated_tokens;
  uint64_t nonfinite;
} bcir_lc_stream_metrics;

typedef struct bcir_lc_ctx bcir_lc_ctx;

BCIR_DT_API void bcir_lc_attn_cfg_default(bcir_lc_attn_cfg *cfg);

BCIR_DT_API bcir_lc_ctx *bcir_lc_create(const bcir_ext_model *m,
                                        const bcir_ext_spec *spec,
                                        uint32_t max_seq,
                                        uint32_t threads);
BCIR_DT_API void bcir_lc_destroy(bcir_lc_ctx *c);
BCIR_DT_API void bcir_lc_reset(bcir_lc_ctx *c);
BCIR_DT_API size_t bcir_lc_state_bytes(const bcir_lc_ctx *c, uint32_t seq_len,
                                       size_t *out_kv_bytes, size_t *out_rec_bytes);

/* Single-token incremental forward (exact absorbed-MLA parity with bcir_ext_forward). */
BCIR_DT_API int bcir_lc_step(bcir_lc_ctx *c, uint32_t token_id,
                             const bcir_lc_attn_cfg *cfg,
                             float *out_logits);

/* Stream n_tokens (up to max_seq) with optional position-bucketed CE & accuracy. */
BCIR_DT_API int bcir_lc_eval_stream(bcir_lc_ctx *c,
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
                                    bcir_lc_stream_metrics *out_metrics);

/* Single-pass natural n-gram copy-recall evaluator over a real byte stream.
 * Whenever tokens[pos - needle_len .. pos - 1] matches an earlier occurrence at
 * distance D = pos - prev_pos >= min_dist, scores prediction of targets[pos - 1]
 * (i.e. tokens[pos]) into distance buckets [bucket_edges[b], bucket_edges[b+1]). */
BCIR_DT_API int bcir_lc_eval_natural_copy_recall(bcir_lc_ctx *c,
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
                                                 bcir_lc_stream_metrics *out_metrics);

/* Single-pass combined continuous position-bucketed stream + natural copy recall. */
BCIR_DT_API int bcir_lc_eval_stream_and_copy(bcir_lc_ctx *c,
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
                                             bcir_lc_stream_metrics *out_metrics);

/* Feed prompt_len tokens, then evaluate both teacher-forced CE and greedy exact-match
 * recall on expected_len continuation tokens (Needle-in-a-Haystack / MQAR). */
BCIR_DT_API int bcir_lc_eval_needle_prompt(bcir_lc_ctx *c,
                                           const uint32_t *prompt_tokens,
                                           uint32_t prompt_len,
                                           const uint32_t *expected_tokens,
                                           uint32_t expected_len,
                                           const bcir_lc_attn_cfg *cfg,
                                           int *out_exact_match,
                                           double *out_char_acc,
                                           double *out_target_ce,
                                           bcir_lc_stream_metrics *out_metrics);

/* Synthetic tiled cache-occupancy decode-latency and state-RAM benchmark at occupancy
 * fill_len (up to max_seq - n_decode_steps). Runs real seed_len warm-up tokens, tiles the
 * resulting cached latent/KV vectors across fill_len slots (without advancing recurrent states
 * through intervening tokens), and times n_decode_steps full-scan decode steps. Measures
 * decode throughput and state footprint at high cache occupancy, NOT fill_len recurrent stability. */
BCIR_DT_API int bcir_lc_bench_decode_at_len(bcir_lc_ctx *c,
                                            const uint32_t *seed_tokens,
                                            uint32_t seed_len,
                                            uint32_t fill_len,
                                            uint32_t n_decode_steps,
                                            const bcir_lc_attn_cfg *cfg,
                                            bcir_lc_stream_metrics *out_metrics);

#ifdef __cplusplus
}
#endif

#endif /* BCIR_LONGCTX_PROBE_H */
