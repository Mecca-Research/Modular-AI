/*===- bcir_600m_engine.h - 600M BCIR-Opt & BCIR-ASN1 Native C11/C++23 Engine ===
 *
 * Pure ISO C11 high-throughput 600M-parameter engine linking directly against
 * BCIR's PR #827-#829 native C/C++23 runtime:
 *   - bcir_tensor.c      (NDT-KBLOCK 6x16 AVX2+FMA GEMM, deterministic pool,
 *                         NDT-EXP, ROPE-TABLE, mm_group_pool)
 *   - bcir_bpe.c/jer.c   (PORT-2 O(n log n) native byte-level BPE tokenizer)
 *   - bcir_tokload.c     (CSUB s5 BTKS v0 SHA-256 token shard data loader)
 *   - bcir_rng.c         (Philox4x32-10 counter-based deterministic RNG)
 *   - bcir_digest_hw.c   (PCLMULQDQ hardware CRC-32 & SHA-256 digests)
 *   - bcir_serve.c/dma.c (N10 freestanding PagedKV + TokenDFA serving control)
 *   - bcir_asn1*.c/oer.c/per*.c + cgen-generated m600codec.c (COER/UPER/DER)
 *   - runtime/cpp/bcir_{static_memory,io_bounds,dispatch,joint}.cpp (PORT-6)
 *
 * Implements:
 *   - BCIR-Opt-600M  (607.209M total / 206.653M active: 24L [18 GDN-2 + 6 RoPE-MLA]
 *                     + Canon-AC + G1 + QK-Norm + 1-shared/16-routed SwiGLU MoE)
 *   - BCIR-ASN1-600M (607.209M total / ~182-206M dynamic active: COER OPTIONAL
 *                     presence-bitmap dynamic-K routing, CHOICE MXFP6_E2M3/UPER-Q4
 *                     grouped integer AVX2 kernels, UPER-12 token shards,
 *                     DER->StreamPack v4 Law A3, TokenDFA constrained decode)
 *   - BCIR-Dense-600M (608.381M dense GQA control for architecture isolation)
 *===------------------------------------------------------------------------===*/
#ifndef BCIR_600M_ENGINE_H
#define BCIR_600M_ENGINE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Packed decode execution modes (100% packed, zero m->weights references in hot loop). */
enum {
    BCIR_600M_DECODE_FP32         = 0, /* 4-row unrolled AVX2+FMA FP32 GEMV */
    BCIR_600M_DECODE_FP16_F16C    = 1, /* 4-row unrolled AVX2+FMA+F16C hardware FP16 */
    BCIR_600M_DECODE_BCIRQ8_I8    = 2, /* 4-row AVX2 vpmaddubsw BCIRQ8 g=32 x Q8_act */
    BCIR_600M_DECODE_OPT_HETERO   = 3, /* BCIR-Opt: FP16 Emb/Head + BCIRQ8 Mixers + Q4_LUT4 MoE */
    BCIR_600M_DECODE_ASN1_HETERO  = 4, /* BCIR-ASN1: CHOICE FP16 + BCIRQ8 MLA + MXFP6 GDN2 + UPER-Q4 MoE + COER OPTIONAL dyn-K */
    BCIR_600M_DECODE_COUNT        = 5
};

typedef struct {
    uint32_t d;           /* Model width (1024 for Arch7d-MoE, 1536 for Dense GQA) */
    uint32_t layers;      /* Layer count (24) */
    uint32_t heads;       /* Query heads (16 or 24, d_head = 64) */
    uint32_t kv_heads;    /* KV heads for GQA control (4) */
    uint32_t mla_dc;      /* MLA compressed latent dim (256) */
    uint32_t mla_dr;      /* MLA decoupled RoPE dim (32) */
    uint32_t gate_rank;   /* GDN-2 low-rank decay/beta rank (64) */
    uint32_t ff_shared;   /* Shared SwiGLU hidden width (640 for MoE; 4192 for Dense) */
    uint32_t ff_exp;      /* Per-routed-expert SwiGLU hidden width (384 for MoE; 0 for Dense) */
    uint32_t n_experts;   /* Routed experts per layer (16 for MoE; 0 for Dense) */
    uint32_t top_k;       /* Max active routed experts per token (2 for MoE; 0 for Dense) */
    uint32_t vocab;       /* Vocabulary size (4096 via native bcir_bpe.c) */
    uint32_t is_gqa;      /* 0 = 3:1 GDN-2 + Decoupled RoPE-MLA, 1 = Dense GQA */
    uint32_t seed;        /* Philox4x32-10 deterministic seed */
    uint32_t threads;     /* Deterministic pool workers (1 or 2; 1T == 2T bit-identical) */
} bcir_600m_spec_t;

typedef struct {
    int decode_mode;           /* BCIR_600M_DECODE_* */
    double dynamic_k_margin;   /* 0.0 = static top_k; >0 = COER OPTIONAL dynamic k=1 when p1/(p1+p2) >= 0.5+margin */
    int use_asn1_coer_route;   /* 1 = live COER MoETokenRoute encode/decode per layer/token */
    int use_kv_fp16;           /* 1 = store MLA/GQA KV cache in F16C FP16 (halves context RAM) */
    int use_paged_kv;          /* 1 = track pages via PR #829 bcir_serve.c PagedKV */
    int use_kahan_cgd;         /* 1 = MPAT Kahan compensation on Embed/Head/final_norm updates */
    double aux_bias_lr;        /* Aux-loss-free MoE load-balancing bias step (e.g. 0.002) */
    uint32_t philox_key[2];
    uint64_t step_index;
    int force_serial_prefill;  /* 0 = Chunkwise WY GDN-2 + Tiled GEMM Attn + Parallel MoE; 1 = legacy serial */
    int opt_mode;              /* 0 = 2T AVX2 Sparse Active-Expert AdaBF16; 1 = 2T AVX2 Dense; 2 = Legacy Scalar Dense */
} bcir_600m_policy_t;

typedef struct {
    uint64_t total_params;
    uint64_t active_params_k2;
    uint64_t active_params_k1;
    uint64_t embed_head_params;
    uint64_t gdn_params;
    uint64_t mla_params;
    uint64_t shared_mlp_params;
    uint64_t routed_moe_params;
    uint64_t kv_bytes_per_tok_f32;
    uint64_t kv_bytes_per_tok_f16;
    uint64_t rec_state_bytes;
    uint64_t persistent_train_bytes;
} bcir_600m_stats_t;

typedef struct {
    double ce;
    double ppl;
    double top1_acc;
    double top5_acc;
    double wall_ms;
    double tok_per_s;
    double gflops;
    double k1_skip_frac;
    double expert_load_cv; /* Coefficient of variation across 16 experts (0 = perfect balance) */
    uint64_t n_nonfinite;
} bcir_600m_eval_report_t;

typedef struct {
    double loss;
    double grad_norm;
    double wall_ms;
    double tok_per_s;
    double gflops;
    double k1_skip_frac;
    double expert_load_cv;
    uint64_t n_nonfinite;
    double fwd_bwd_ms;
    double opt_ms;
    double sparse_skip_frac;
} bcir_600m_step_report_t;

typedef struct {
    int decode_mode;
    double packed_total_mib;
    double active_read_mib_per_tok;
    double kv_state_mib;
    double rec_state_mib;
    double ms_per_tok;
    double tok_per_s;
    double eff_gib_per_s;
    double max_logit_abs_diff;
    double rel_logit_l2_diff;
    double kl_div_vs_f32;
    int top1_match;
    double k1_skip_frac;
    double coer_route_bytes_per_tok;
    double dfa_overhead_us_per_tok;
    uint32_t paged_kv_pages_used;
    uint32_t paged_kv_data_gen;
    uint64_t n_nonfinite;
} bcir_600m_decode_report_t;

typedef struct {
    double raw16_ns_per_chunk;
    double coer_enc_ns_per_chunk;
    double coer_dec_ns_per_chunk;
    double uper_cgen_enc_ns_per_chunk;
    double uper_cgen_dec_ns_per_chunk;
    double uper12_grouped_enc_ns_per_chunk;
    double uper12_grouped_dec_ns_per_chunk;
    uint32_t raw16_bytes;
    uint32_t coer_bytes;
    uint32_t uper_bytes;
    double route_coer_k2_ns;
    double route_coer_k1_ns;
    double route_bin_ns;
    uint32_t route_coer_k2_bytes;
    uint32_t route_coer_k1_bytes;
    uint32_t route_bin_bytes;
    double crc_portable_mb_s;
    double crc_hw_mb_s;
    unsigned hw_digest_mask;
    int parity_ok;
} bcir_600m_codec_report_t;

typedef struct {
    int64_t n_items;
    int64_t lower_bound_bytes;
    int64_t first_fit_bytes;
    int64_t incumbent_bytes;
    int64_t exact_bytes;
    uint64_t exact_expansions;
    int exact_stop;
    double solve_ms;
    int64_t pebble_compulsory_loads;
    int64_t pebble_compulsory_stores;
    int64_t pebble_capacity_excess;
    int64_t pebble_total_io;
    double roofline_bound_ns;
    double roofline_compute_ns;
    double roofline_l1_ns;
    double roofline_l2_ns;
    double roofline_l3_ns;
    double roofline_dram_ns;
    int dispatch_rail;
    int64_t dispatch_budget;
} bcir_600m_solver_report_t;

typedef struct bcir_600m_model bcir_600m_model_t;

/* --- PR #828/#829 Native BPE, BTKS, ASN.1 Codec, Law A3 & C++23 Solvers --- */
int bcir_600m_bpe_encode_buffer(const uint8_t *tok_json, size_t tok_json_len,
                                const uint8_t *text, size_t text_len,
                                uint32_t *out_ids, size_t out_cap, size_t *out_count,
                                uint8_t out_sha256[32], double *out_encode_ms);

int bcir_600m_bpe_decode_buffer(const uint8_t *tok_json, size_t tok_json_len,
                                const uint32_t *ids, size_t n_ids,
                                uint8_t *out_text, size_t out_cap, size_t *out_len,
                                double *out_decode_ms);

int bcir_600m_uper12_encode_chunk256(const uint16_t tokens[256], uint8_t out[384]);
int bcir_600m_uper12_decode_chunk256(const uint8_t in[384], uint32_t out[256]);

int bcir_600m_codec_benchmark(const uint16_t *sample_tokens, size_t n_chunks,
                              int reps, bcir_600m_codec_report_t *out);

int bcir_600m_verify_der_streampack(const uint8_t *der, size_t der_len,
                                    const uint8_t *expected_native, size_t expected_len,
                                    double *out_ns_per_convert);

int bcir_600m_btks_open_and_batch(const uint8_t *shard_bytes, size_t shard_len,
                                  uint32_t context, uint32_t batch_size,
                                  uint64_t batch_index, const uint32_t key[2],
                                  int shuffle, uint32_t *out_inputs, uint32_t *out_targets,
                                  uint32_t *out_windows, uint8_t out_digest[32]);

int bcir_600m_run_cpp_solvers(uint32_t d, uint32_t layers, uint32_t seq_len,
                              uint32_t ff_active, uint32_t mla_dc,
                              uint64_t active_weight_bytes_per_tok,
                              uint64_t flops_per_tok,
                              bcir_600m_solver_report_t *out);

/* --- 600M Model Lifecycle, Training, Prefill, Decode & Sensitivity --- */
bcir_600m_model_t *bcir_600m_model_create(const bcir_600m_spec_t *spec, int alloc_train_state);
void bcir_600m_model_destroy(bcir_600m_model_t *m);

void bcir_600m_model_get_stats(const bcir_600m_model_t *m, bcir_600m_stats_t *out);
int bcir_600m_model_copy_weights_out(const bcir_600m_model_t *m, float *dst, size_t n);
int bcir_600m_model_copy_weights_in(bcir_600m_model_t *m, const float *src, size_t n);
int bcir_600m_model_copy_grads_out(const bcir_600m_model_t *m, float *dst, size_t n);
void bcir_600m_model_set_router_bias(bcir_600m_model_t *m, uint32_t layer, const float *bias);
void bcir_600m_model_get_router_bias(const bcir_600m_model_t *m, uint32_t layer, float *bias);

int bcir_600m_model_eval(const bcir_600m_model_t *m,
                         const uint32_t *tokens,
                         const uint32_t *targets,
                         uint32_t seq_len,
                         const bcir_600m_policy_t *policy,
                         float *out_logits,
                         bcir_600m_eval_report_t *out_report);

int bcir_600m_model_train_step(bcir_600m_model_t *m,
                               const uint32_t *tokens,
                               const uint32_t *targets,
                               uint32_t seq_len,
                               double lr,
                               double weight_decay,
                               double grad_clip,
                               const bcir_600m_policy_t *policy,
                               bcir_600m_step_report_t *out_report);

int bcir_600m_model_packed_decode_bench(const bcir_600m_model_t *m,
                                        const uint32_t *seed_tokens,
                                        uint32_t seed_len,
                                        uint32_t simulated_kv_ctx,
                                        uint32_t n_decode_steps,
                                        const bcir_600m_policy_t *policy,
                                        int test_tokendfa,
                                        float *out_final_logits,
                                        bcir_600m_decode_report_t *out_report);

int bcir_600m_model_generate(const bcir_600m_model_t *m,
                             const uint32_t *prompt_tokens,
                             uint32_t prompt_len,
                             uint32_t max_new_tokens,
                             const bcir_600m_policy_t *policy,
                             const uint8_t *dfa_allow_mask, /* optional [vocab] 0/1 mask via TokenDFA */
                             double temperature,
                             uint32_t *out_tokens,
                             double *out_tok_per_s);

typedef struct {
    double ref_ce;
    double cand_ce;
    double delta_ce;
    double mean_kl_vs_f32;
    double max_logit_abs_diff;
    double top1_agree;
    uint64_t n_nonfinite;
} bcir_600m_p4_report_t;

int bcir_600m_verify_mxfp6_simd_vs_scalar(uint32_t *out_codepoint_diffs,
                                          uint32_t *out_matvec_bit_diffs,
                                          float *out_matvec_max_abs_diff);

int bcir_600m_verify_kl_logspace(double *out_kl);

int bcir_600m_model_packed_eval_p4(const bcir_600m_model_t *m,
                                   const uint32_t *tokens,
                                   const uint32_t *targets,
                                   uint32_t seq_len,
                                   const bcir_600m_policy_t *policy,
                                   bcir_600m_p4_report_t *out_report);

int bcir_600m_model_layer_sensitivity(const bcir_600m_model_t *m,
                                      const uint32_t *tokens,
                                      uint32_t seq_len,
                                      int probe_decode_mode,
                                      double *out_local_err_l2, /* [layers] */
                                      double *out_lip_gain,     /* [layers] */
                                      double *out_layer_ms);    /* [layers] */

/* --- Target (1), Target (2) & Target (3): Chunkwise WY GDN-2, P5 Sparse AdaBF16/Lazy-AdamW,
 *     BSHM v0 Sharding, 3-Tier HAM Decode, L3 Hotpath & 5-Level Roofline --- */

int bcir_600m_model_flush_lazy_opt(bcir_600m_model_t *m);

typedef struct {
    double wy_vs_serial_max_abs;
    double wy_vs_serial_rel_l2;
    uint32_t wy_1t_vs_2t_bit_diffs;
    double attn_vs_scalar_max_abs;
    double attn_vs_scalar_rel_l2;
    uint32_t attn_1t_vs_2t_bit_diffs;
    double moe_par_vs_ser_max_abs;
    uint32_t moe_1t_vs_2t_bit_diffs;
    double serial_prefill_ms;
    double wy_prefill_ms;
    double speedup;
    int passed;
} bcir_600m_wy_verify_t;

int bcir_600m_verify_wy_gdn2_and_prefill(uint32_t seq_len, uint32_t seed,
                                         bcir_600m_wy_verify_t *out);

typedef struct {
    /* P5-A: Multi-step Sparse Active-Expert AdaBF16 vs Dense AdaBF16 on 16-expert Arch7d-MoE */
    double p5a_max_weight_abs_diff;
    double p5a_rel_weight_l2_diff;
    double p5a_max_loss_abs_diff;
    double p5a_skipped_expert_frac;
    uint32_t p5a_1t_vs_2t_bit_diffs;
    /* P5-B: Full AdamW (m_t, v_t) Closed-Form Geometric Catch-Up vs Dense vs Naive Skip */
    double p5b_lazy_vs_dense_max_abs;
    double p5b_lazy_vs_dense_rel_l2;
    double p5b_naive_skip_max_abs;
    double p5b_naive_skip_rel_l2;
    int p5a_passed;
    int p5b_passed;
} bcir_600m_p5_report_t;

int bcir_600m_verify_p5_sparse_opt(uint32_t seed, bcir_600m_p5_report_t *out);

typedef struct {
    uint32_t whole_bytes;
    uint32_t frame_bytes;
    uint32_t manifest_bytes;
    uint32_t n_shards;
    uint32_t n_segments;
    double shard_cut_us;
    double reassemble_us;
    int byte_identical;
    int tamper_refused;
} bcir_600m_bshm_report_t;

int bcir_600m_verify_bshm_shards(const uint8_t *streampack_v4, size_t len,
                                 uint32_t world_size,
                                 bcir_600m_bshm_report_t *out);

enum {
    BCIR_600M_HAM_NOCACHE_COLD_DISK  = 0,
    BCIR_600M_HAM_LRU                = 1,
    BCIR_600M_HAM_LFU_HOTPIN         = 2,
    BCIR_600M_HAM_LOOKAHEAD_PREFETCH = 3,
    BCIR_600M_HAM_ALL_IN_RAM         = 4
};

typedef struct {
    int ham_policy;
    uint32_t cache_slots;
    uint32_t total_disk_experts;
    double disk_pool_mib;
    double ram_cache_mib;
    double backbone_l3_mib;
    double hit_rate;
    double prefetch_hit_rate;
    uint64_t cache_hits;
    uint64_t cache_misses;
    uint64_t disk_bytes_read;
    uint64_t crc_checks_passed;
    uint64_t sha256_admits_passed;
    double avg_disk_miss_ms;
    double ms_per_tok;
    double tok_per_s;
    double compute_ms_per_tok;
    double io_stall_ms_per_tok;
    uint32_t bit_diffs_vs_all_ram;
    double max_abs_diff_vs_all_ram;
    uint32_t data_gen_epoch;
    int coherency_invalidation_ok;
} bcir_600m_ham_report_t;

int bcir_600m_ham_shard_bench(const bcir_600m_model_t *m,
                              const char *shard_dir,
                              const uint32_t *seed_tokens,
                              uint32_t seed_len,
                              uint32_t n_decode_steps,
                              const bcir_600m_policy_t *policy,
                              int ham_policy,
                              uint32_t cache_slots,
                              int cold_disk_evict,
                              int zipf_domain_trace,
                              bcir_600m_ham_report_t *out);

typedef struct {
    uint32_t batch_tokens;
    double active_weight_mib;
    double eff_mib_per_tok;
    double ms_per_batch;
    double tok_per_s;
    double speedup_vs_b1;
    uint32_t bit_diffs_vs_b1;
} bcir_600m_l3_hotpath_report_t;

int bcir_600m_l3_hotpath_batch_bench(const bcir_600m_model_t *m,
                                     const uint32_t *seed_tokens,
                                     uint32_t seed_len,
                                     uint32_t batch_tokens,
                                     uint32_t n_batches,
                                     const bcir_600m_policy_t *policy,
                                     bcir_600m_l3_hotpath_report_t *out);

typedef struct {
    double compute_ns;
    double l1_ns;
    double l2_ns;
    double l3_ns;
    double dram_ns;
    double disk_ns;
    double roofline_bound_ns;
    double theoretical_max_tok_s;
    int bottleneck_level; /* 0=compute, 1=L1, 2=L2, 3=L3, 4=DRAM, 5=Disk */
    int64_t pebble_l3_excess_bytes;
    int64_t pebble_dram_excess_bytes;
} bcir_600m_ham_roofline_t;

int bcir_600m_run_ham_roofline(uint64_t batch_working_set_bytes,
                               uint32_t batch_tokens,
                               uint64_t disk_miss_bytes_per_tok,
                               uint64_t flops_per_tok,
                               uint64_t l3_bytes,
                               uint64_t dram_bytes,
                               double dram_gb_s,
                               double disk_mb_s,
                               bcir_600m_ham_roofline_t *out);

/* ==================== Stage 4: HAM Systems & Microarchitecture Deep-Dive ==================== */

enum {
    BCIR_600M_COH_INTERLEAVED_FALSE_SHARE = 0,
    BCIR_600M_COH_UNALIGNED_HALF_SPLIT    = 1,
    BCIR_600M_COH_DYNAMIC_CHUNK64         = 2,
    BCIR_600M_COH_STATIC_2CORE_64B        = 3
};

typedef struct {
    int mode;
    uint32_t rows;
    uint32_t cols;
    int mat_kind;
    double us_per_gemv;
    double gflops;
    double eff_gb_s;
    uint32_t bit_diffs_vs_ref;
    double full_600m_ms_per_tok;
    double full_600m_tok_per_s;
    uint32_t full_600m_bit_diffs;
} bcir_600m_coh_report_t;

int bcir_600m_cache_coherency_micro(uint32_t rows, uint32_t cols, int mat_kind,
                                    int coh_mode, uint32_t n_iters,
                                    bcir_600m_coh_report_t *out);

int bcir_600m_cache_coherency_600m_decode(const bcir_600m_model_t *m,
                                          const uint32_t *seed_tokens,
                                          uint32_t seed_len,
                                          uint32_t n_steps,
                                          const bcir_600m_policy_t *policy,
                                          int coh_mode,
                                          bcir_600m_coh_report_t *out);

typedef struct {
    int mat_kind;
    uint32_t batch_tokens;
    uint32_t rows;
    uint32_t cols;
    double weight_mib;
    double us_per_batch;
    double tok_per_s_mat;
    double eff_gb_s;
    double gflops;
    double max_abs_diff_vs_fp32;
} bcir_600m_dequant_micro_report_t;

int bcir_600m_dequant_vs_preunpack_micro(uint32_t rows, uint32_t cols, int mat_kind,
                                         uint32_t batch_tokens, uint32_t n_iters,
                                         bcir_600m_dequant_micro_report_t *out);

enum {
    BCIR_600M_KV_FP32              = 0,
    BCIR_600M_KV_FP16              = 1,
    BCIR_600M_KV_L3_SINKWIN_COLDQ8 = 2,
    BCIR_600M_KV_L3_SINKWIN_COLDQ4 = 3
};

typedef struct {
    int kv_mode;
    uint32_t ctx_len;
    uint32_t sink_tokens;
    uint32_t window_tokens;
    double kv_l3_hot_mib;
    double kv_ram_cold_mib;
    double kv_total_mib;
    double total_serving_mib;
    double attn_ms_per_tok;
    double full_ms_per_tok;
    double tok_per_s;
    double max_abs_logit_diff;
    double kl_f64_vs_fp32;
    int top1_match;
    uint32_t bit_diffs_1t_vs_2t;
} bcir_600m_kv_tiered_report_t;

int bcir_600m_kv_tiered_bench(const bcir_600m_model_t *m,
                              const uint32_t *seed_tokens,
                              uint32_t seed_len,
                              uint32_t target_ctx_len,
                              uint32_t n_decode_steps,
                              const bcir_600m_policy_t *policy,
                              int kv_mode,
                              uint32_t sink_tokens,
                              uint32_t window_tokens,
                              bcir_600m_kv_tiered_report_t *out);

typedef struct {
    uint32_t batch_tokens;
    int ham_policy;
    uint32_t cache_slots;
    double hit_rate;
    double disk_mib_per_tok;
    double io_stall_ms_per_tok;
    double compute_ms_per_tok;
    double ms_per_tok;
    double tok_per_s;
    uint32_t bit_diffs_vs_all_ram;
} bcir_600m_ham_batch_disk_report_t;

int bcir_600m_ham_batch_disk_bench(const bcir_600m_model_t *m,
                                   const char *shard_dir,
                                   const uint32_t *seed_tokens,
                                   uint32_t seed_len,
                                   uint32_t batch_tokens,
                                   uint32_t n_batches,
                                   const bcir_600m_policy_t *policy,
                                   int ham_policy,
                                   uint32_t cache_slots,
                                   int cold_disk_evict,
                                   bcir_600m_ham_batch_disk_report_t *out);

typedef struct {
    uint64_t virtual_total_params;
    uint32_t n_layers;
    uint32_t n_experts;
    uint32_t ff_exp;
    uint32_t cache_slots;
    double disk_pool_mib;
    double ram_cache_mib;
    double pinned_backbone_mib;
    double projected_serving_mib;
    double hit_rate;
    double disk_mib_read_per_tok;
    double io_ms_per_tok;
    double compute_ms_per_tok;
    double ms_per_tok;
    double tok_per_s;
    uint64_t crc_checks_passed;
    uint32_t bit_diffs_vs_ref;
    int coherency_ok;
} bcir_600m_ooc_scale_report_t;

int bcir_600m_ooc_moe_scale_bench(const char *shard_dir,
                                  uint32_t n_layers,
                                  uint32_t d,
                                  uint32_t ff_exp,
                                  uint32_t n_experts,
                                  uint32_t cache_slots,
                                  uint32_t n_decode_steps,
                                  int cold_disk_evict,
                                  bcir_600m_ooc_scale_report_t *out);

typedef struct {
    uint32_t seq_len;
    uint32_t ga_steps;
    uint32_t eff_tokens;
    double loss_mean;
    double grad_norm;
    double fwd_bwd_ms;
    double opt_ms;
    double wall_ms;
    double tok_per_s;
    double opt_frac;
    double arith_intensity_flops_per_byte;
    uint64_t n_nonfinite;
} bcir_600m_train_ga_report_t;

int bcir_600m_train_ga_step(bcir_600m_model_t *m,
                            const uint32_t *tokens,
                            const uint32_t *targets,
                            uint32_t seq_len,
                            uint32_t ga_steps,
                            double lr,
                            double weight_decay,
                            double grad_clip,
                            const bcir_600m_policy_t *policy,
                            bcir_600m_train_ga_report_t *out);

typedef struct {
    uint64_t total_params;
    double in_ram_opt_state_mib;
    double ooc_staging_buf_mib;
    double ram_saved_mib;
    double disk_state_mib;
    double in_ram_opt_ms;
    double ooc_disk_opt_ms;
    double ooc_io_ms;
    double ooc_compute_ms;
    uint32_t bit_diffs_vs_in_ram;
    double max_abs_diff_vs_in_ram;
} bcir_600m_ooc_opt_report_t;

int bcir_600m_ooc_adabf16_bench(const bcir_600m_model_t *m,
                                const char *offload_path,
                                double lr,
                                double weight_decay,
                                int cold_disk_evict,
                                bcir_600m_ooc_opt_report_t *out);

#ifdef __cplusplus
}
#endif

#endif /* BCIR_600M_ENGINE_H */
