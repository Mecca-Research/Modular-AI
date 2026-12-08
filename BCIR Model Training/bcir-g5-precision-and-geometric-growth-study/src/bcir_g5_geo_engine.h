/*===- bcir_g5_geo_engine.h - BCIR G5 Graph-Aware Precision, Streaming Feedback,
 *  ODE/PDE Stepping, Shared-Exp Outliers, Posit/Quire vs Kulisch & Tile Fallback
 *===------------------------------------------------------------------------===*/
#ifndef BCIR_G5_GEO_ENGINE_H
#define BCIR_G5_GEO_ENGINE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Format IDs */
enum {
    G5_FMT_FP64 = 0,
    G5_FMT_FP32 = 1,
    G5_FMT_BF16 = 2,
    G5_FMT_FP16 = 3,
    G5_FMT_MXFP8_E4M3 = 4,
    G5_FMT_MXINT8 = 5,
    G5_FMT_MXFP6_E2M3 = 6,
    G5_FMT_MXFP4_E2M1 = 7
};

/* Accumulator / Reduction Modes */
enum {
    G5_ACC_BF16 = 0,
    G5_ACC_FP32 = 1,
    G5_ACC_NEUMAIER_F32 = 2,
    G5_ACC_FP64 = 3,
    G5_ACC_KULISCH = 4
};

/* Reduction Orders */
enum {
    G5_ORD_L2R = 0,
    G5_ORD_PAIRWISE = 1,
    G5_ORD_SORTED_MAG_DESC = 2,
    G5_ORD_NEUMAIER = 3
};

/* Stage 1A: Exact-Reference Small DAG Evaluation */
int bcir_g5_eval_dag(uint32_t n_nodes,
                     const uint32_t *pred_offsets,
                     const uint32_t *pred_indices,
                     const double *edge_weights,
                     uint32_t local_m,
                     const double *local_a,
                     const double *local_x,
                     const int *node_fmt,
                     const int *node_acc,
                     int reduction_order,
                     double *out_vals,
                     double *out_exact_f64);

/* Stage 1B: Real BCIR Layer (d=768, h=12, dc=192, ff=2048: RMSNorm1 + MLA(RoPE+SSMax)
 * + Resid1 + RMSNorm2 + SwiGLU + Resid2), 16 explicit sub-graph nodes */
enum { G5_LAYER_NUM_NODES = 16 };

typedef struct {
    double rel_l2_err;
    double max_abs_err;
    double cosine_sim;
    double us_per_token;
    double total_weight_mib;
    double active_bytes_per_tok;
    double node_sens[G5_LAYER_NUM_NODES]; /* empirical output L2 sensitivity per node */
} bcir_g5_real_layer_report_t;

int bcir_g5_real_layer_bench(uint32_t d,
                             uint32_t heads,
                             uint32_t dc,
                             uint32_t ff,
                             uint32_t seq_len,
                             const float *input_x,
                             uint32_t seed,
                             const int node_fmt[G5_LAYER_NUM_NODES],
                             const int node_acc[G5_LAYER_NUM_NODES],
                             int measure_sens,
                             bcir_g5_real_layer_report_t *out,
                             float *out_act_norm1,
                             float *out_act_silu,
                             float *out_mla_k,
                             float *out_mla_v,
                             float *out_mla_q);

/* Stage 2 N1: Stateful Error-Feedback Streaming Quantizer Benchmark */
typedef struct {
    double mean_signed_err;
    double cum_integral_err;
    double rmse;
    double p50_abs_err;
    double p99_abs_err;
    double p999_abs_err;
    double max_abs_err;
    uint64_t clip_events;
    uint64_t post_clip_recovery_steps;
    uint64_t replay_bit_diffs;
    double stateless_restart_drift;
} bcir_g5_streaming_report_t;

/* mode: 0=Det_RNE, 1=Philox_SR, 2=EF_Unclamped, 3=EF_AntiWindup
 * workload: 0=sub_lsb_drift, 1=laplace_tail, 2=clipping_overload, 3=restart_replay */
int bcir_g5_streaming_feedback_bench(uint32_t n_steps,
                                     double quant_step,
                                     double clip_limit,
                                     double anti_windup_max,
                                     int mode,
                                     int workload,
                                     uint32_t seed,
                                     bcir_g5_streaming_report_t *out);

/* Stage 2 N2: Long-Horizon Scientific Stepping (ODE & PDE) */
typedef struct {
    double traj_l2_err;
    double final_pos_err;
    double max_energy_drift;
    double final_energy_drift;
    double mass_drift;
    double stagnation_frac;
    double wall_ms;
} bcir_g5_stepping_report_t;

/* solver_mode: 0=FP64, 1=FP32_RNE, 2=FP16_RNE, 3=FP16_SR, 4=BF16_RNE, 5=BF16_SR, 6=BF16_KAHAN */
int bcir_g5_ode_verlet_bench(uint32_t n_steps,
                             double dt,
                             double duffing_beta,
                             int solver_mode,
                             uint32_t seed,
                             bcir_g5_stepping_report_t *out);

int bcir_g5_pde_heat_bench(uint32_t grid_m,
                           uint32_t n_steps,
                           double r_courant,
                           int solver_mode,
                           uint32_t seed,
                           bcir_g5_stepping_report_t *out);

/* Stage 2 N3: Shared-Exponent Outlier Handling on Real Activations & Real-Prefill KV */
/* strategy: 0=Plain_Block32, 1=Outlier_Split_1p56pct, 2=Outlier_Split_3p12pct, 3=Hadamard_FWHT */
typedef struct {
    double rel_l2_err;
    double max_abs_err;
    double sqnr_db;
    double attn_out_rel_l2;
    double total_bytes;
    double eff_bpw;
    double encode_decode_us;
    double total_pipeline_us;
} bcir_g5_outlier_report_t;

int bcir_g5_outlier_shared_exp_bench(const float *tensor_k,
                                     const float *tensor_v,
                                     const float *query_q,
                                     uint32_t seq_len,
                                     uint32_t d,
                                     uint32_t heads,
                                     int mx_fmt,
                                     int strategy,
                                     int is_kv_attn,
                                     bcir_g5_outlier_report_t *out);

/* Stage 2 N4A: Native Fixed-Width Signed Integer Interval Fault Injection */
typedef struct {
    int64_t exact_sum;
    int64_t i16_wrap_sum;
    int64_t i16_sat_sum;
    int64_t i32_exact_sum;
    int64_t q8_naive_shift_sum;
    int64_t q8_comp_shift_sum;
    int64_t q8_exact_shift_sum;
    int wrap_fault_detected;
    int sat_fault_detected;
    int shift_drift_ulp;
    int64_t dep_interval_width;
    int64_t dep_true_range;
} bcir_g5_fixed_fault_report_t;

int bcir_g5_fixed_interval_fault_bench(uint32_t count,
                                       uint32_t seed,
                                       bcir_g5_fixed_fault_report_t *out);

/* Stage 2 N4C: Bit-Exact Posit(32, es=2) + 512-bit Quire vs IEEE-FP32 Kulisch Superaccumulator */
typedef struct {
    double exact_ref;
    double f32_naive;
    double f32_neumaier;
    double f64_val;
    double kulisch_val;
    double posit32_naive_val;
    double posit32_quire_val;
    double rel_err_f32_naive;
    double rel_err_f32_neumaier;
    double rel_err_f64;
    double rel_err_kulisch;
    double rel_err_posit32_naive;
    double rel_err_posit32_quire;
    double ns_per_elem_f32;
    double ns_per_elem_neumaier;
    double ns_per_elem_f64;
    double ns_per_elem_kulisch;
    double ns_per_elem_posit_quire;
} bcir_g5_quire_report_t;

int bcir_g5_posit_quire_vs_kulisch_bench(const float *a,
                                         const float *b,
                                         uint32_t n,
                                         double exact_ref,
                                         int reps,
                                         bcir_g5_quire_report_t *out);

/* Stage 2 N4D: Tile-Level AEDACI Fallback Crossover Benchmark (AVX2 FP32 vs FP64 vs Tiled Guard) */
typedef struct {
    uint32_t tile_size;
    double ill_frac;
    uint64_t n_tiles;
    uint64_t n_escalated_tiles;
    double max_err_f32;
    double max_err_f64;
    double max_err_tile_aedaci;
    double ns_per_dot_f32;
    double ns_per_dot_f64;
    double ns_per_dot_scalar_aedaci;
    double ns_per_dot_tile_aedaci;
    double speedup_tile_vs_f64;
} bcir_g5_tile_fallback_report_t;

int bcir_g5_tile_fallback_bench(uint32_t tile_size,
                                uint32_t n_tiles,
                                uint32_t dot_len,
                                double ill_frac,
                                double kappa_thresh,
                                uint32_t seed,
                                bcir_g5_tile_fallback_report_t *out);

/* Utility: Bit-exact Posit(32, es=2) encode/decode self-test */
int bcir_g5_posit32_selftest(void);

#ifdef __cplusplus
}
#endif
#endif
