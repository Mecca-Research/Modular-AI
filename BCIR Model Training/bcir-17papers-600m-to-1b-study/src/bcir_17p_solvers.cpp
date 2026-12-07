/*===- bcir_17p_solvers.cpp - C++23 Bridge to BCIR PORT-6 & PORT-8 Solvers ===
 *
 * Calls BCIR's verified C++23 hosted solver facades directly:
 *   - bcir_static_memory.cpp (G5/G26 exact branch-and-bound arena layout)
 *   - bcir_io_bounds.cpp     (G25 red-blue pebble bound & hierarchical roofline)
 *   - bcir_dispatch.cpp      (G12/G27 dispatch_by_value rail selection)
 *   - bcir_context_shard.cpp (PORT-8 quiescent context-shard manifest & activation)
 *===------------------------------------------------------------------------===*/
#include "bcir_17p_engine.h"

#include <chrono>
#include <cstring>
#include <vector>

#include "bcir_context_shard.h"
#include "bcir_dispatch.h"
#include "bcir_io_bounds.h"
#include "bcir_static_memory.h"

extern "C" int bcir_17p_run_cpp_solvers(uint32_t d, uint32_t layers, uint32_t seq_len,
                                        uint32_t ff_active, uint32_t mla_dc,
                                        uint64_t active_weight_bytes_per_tok,
                                        uint64_t flops_per_tok,
                                        uint32_t long_ctx_tokens,
                                        bcir_17p_solver_report_t *out) {
    if (!out || d == 0 || layers == 0 || seq_len == 0) return -1;
    std::memset(out, 0, sizeof(*out));

    auto t0 = std::chrono::steady_clock::now();

    /* 1. Exact Static Memory Arena Layout (bcir_static_memory.cpp) for one layer's hot buffers */
    const int64_t d64 = static_cast<int64_t>(d);
    const int64_t s64 = static_cast<int64_t>(seq_len);
    const int64_t ff64 = static_cast<int64_t>(ff_active > 0 ? ff_active : d * 2);
    const int64_t dc64 = static_cast<int64_t>(mla_dc > 0 ? mla_dc : d / 4);

    bcir_sm_item items[8] = {
        {1, s64 * d64 * 4,        64, 0, 5}, /* hidden residual stream */
        {2, s64 * d64 * 4,        64, 0, 3}, /* mixer input / LAuReL scratch */
        {3, s64 * dc64 * 4,       64, 1, 4}, /* MLA compressed latent / LinOSS state */
        {4, s64 * d64 * 4,        64, 2, 4}, /* mixer output */
        {5, s64 * ff64 * 4,       64, 3, 6}, /* FFN / MoE gate proj */
        {6, s64 * ff64 * 4,       64, 4, 6}, /* FFN / MoE up proj */
        {7, 16 * (d64 / 4) * 4,   64, 1, 6}, /* LM2 L2-resident memory bank */
        {8, s64 * d64 * 4,        64, 5, 7}, /* post-FFN output */
    };
    bcir_sm_offset ff_off[8] = {};
    bcir_sm_layout ff_lay = {};
    ff_lay.offsets = ff_off;
    ff_lay.cap_offsets = 8;
    if (bcir_sm_first_fit(items, 8, nullptr, &ff_lay) != BCIR_SM_OK) return -2;

    bcir_sm_offset ex_off[8] = {};
    bcir_sm_layout ex_lay = {};
    ex_lay.offsets = ex_off;
    ex_lay.cap_offsets = 8;
    if (bcir_sm_exact(items, 8, 50000, nullptr, nullptr, &ex_lay, nullptr) != BCIR_SM_OK) return -3;

    out->n_items = 8;
    out->first_fit_bytes = ff_lay.extent;
    out->exact_bytes = ex_lay.extent;

    /* 2. Red-Blue Pebble I/O Bound & Hierarchical Roofline (bcir_io_bounds.cpp)
     *    Host Xeon Haswell-EP: L1d=32KiB (~250 GB/s), L2=256KiB (~100 GB/s),
     *    L3=45MiB (~45 GB/s), RAM (~18 GB/s), 2-core AVX2+FMA peak (~70 GFLOP/s). */
    const int64_t w_per_stage = static_cast<int64_t>(active_weight_bytes_per_tok / 4 > 64
                                                         ? active_weight_bytes_per_tok / 4
                                                         : 64);
    const int64_t act_b = d64 * 4;
    bcir_io_size io_sizes[6] = {
        {1, act_b},       /* activation x (L1/L3 shared read-only) */
        {2, w_per_stage}, /* stage 1 weights (mixer) */
        {3, w_per_stage}, /* stage 2 weights (MLA/LM2) */
        {4, w_per_stage}, /* stage 3 weights (shared FFN) */
        {5, w_per_stage}, /* stage 4 weights (routed MoE/AoE) */
        {6, act_b},       /* output activation y */
    };
    const int64_t r0[2] = {1, 2}, w0[1] = {6};
    const int64_t r1[2] = {6, 3}, w1[1] = {1};
    const int64_t r2[2] = {1, 4}, w2[1] = {6};
    const int64_t r3[2] = {6, 5}, w3[1] = {1};
    bcir_io_step io_steps[4] = {
        {r0, 2, w0, 1},
        {r1, 2, w1, 1},
        {r2, 2, w2, 1},
        {r3, 2, w3, 1},
    };
    const int64_t live_out[1] = {1};
    bcir_io_order io_ord = {io_steps, 4, io_sizes, 6, live_out, 1};

    const int64_t l3_cap = 45LL * 1024LL * 1024LL;
    bcir_io_bound pbound = {};
    /* Ensure step working set fits fast cap if huge model; otherwise price against L3/RAM cap */
    int64_t fast_cap = l3_cap;
    if (w_per_stage + 2 * act_b > fast_cap) fast_cap = w_per_stage + 2 * act_b;
    if (bcir_io_pebble_bound(&io_ord, fast_cap, nullptr, &pbound) != BCIR_IO_OK) return -4;
    out->pebble_total_io = pbound.total;

    /* 1-level RAM boundary roofline in nanoseconds (bandwidth in B/ns = GB/s) */
    bcir_io_level levels[1] = {
        {fast_cap, {18, 1}} /* 18 B/ns measured Haswell-EP DDR4 DRAM */
    };
    bcir_io_ratio roof_bound = {0, 1};
    bcir_io_ratio roof_terms[2] = {};
    int64_t work_ops = static_cast<int64_t>(flops_per_tok > 1 ? flops_per_tok : 1);
    bcir_io_ratio peak_ops_per_ns = {70, 1}; /* 70 GFLOP/s = 70 ops/ns */
    if (bcir_io_roofline(&io_ord, work_ops, peak_ops_per_ns, levels, 1, nullptr,
                         &roof_bound, roof_terms) != BCIR_IO_OK) {
        return -5;
    }
    out->roofline_bound_ns = static_cast<double>(roof_bound.num) / static_cast<double>(roof_bound.den);

    /* 3. Value-of-Optimization Dispatch Law (bcir_dispatch.cpp) */
    bcir_dp_request dreq = {};
    dreq.kind = BCIR_DP_MEMORY;
    dreq.size = 8;
    dreq.requested = 2;
    dreq.budget = 50000;
    dreq.workload = nullptr;
    dreq.evidence = 0;
    bcir_dp_value dval = {1000, 1, 1};
    char reason_buf[BCIR_DP_REASON_MAX] = {};
    bcir_dp_decision ddec = {};
    ddec.reason = reason_buf;
    ddec.cap_reason = sizeof(reason_buf);
    if (bcir_dp_dispatch_by_value(&dreq, ff_lay.extent, ex_lay.lower_bound, &dval, &ddec) != BCIR_DP_OK) {
        return -6;
    }
    out->dispatch_rail = ddec.rail;

    /* 4. Context-Shard Certification (bcir_context_shard.cpp) for long-context KV sharding */
    const uint32_t shard_tokens = 16384u;
    const uint32_t n_shards = (long_ctx_tokens + shard_tokens - 1u) / shard_tokens;
    const int64_t bytes_per_shard = static_cast<int64_t>(shard_tokens) *
                                    static_cast<int64_t>(layers / 4 > 0 ? layers / 4 : 1) *
                                    static_cast<int64_t>(mla_dc + 32) / 2; /* Q4 compressed KV */
    bcir_cs_manifest man = {};
    std::strcpy(man.shard_kind, "bcirq8");
    std::strcpy(man.tensor_format, "bcirq8-v1");
    std::strcpy(man.classification, "quantized");
    std::memset(man.payload_sha256, 'a', 64); man.payload_sha256[64] = '\0';
    man.payload_bytes = bytes_per_shard > 0 ? bytes_per_shard : 1024;
    std::memset(man.base_model_sha256, 'b', 64); man.base_model_sha256[64] = '\0';
    std::memset(man.target_hardware_sha256, 'c', 64); man.target_hardware_sha256[64] = '\0';
    std::memset(man.selector_sha256, 'd', 64); man.selector_sha256[64] = '\0';
    std::memset(man.provenance_sha256, 'e', 64); man.provenance_sha256[64] = '\0';
    std::memset(man.certificate_sha256, 'f', 64); man.certificate_sha256[64] = '\0';
    std::strcpy(man.source_revision, "bcir-17p-study-v1");
    man.generation = 1;
    man.lora_rank = 0;

    char m_hex[65] = {};
    if (bcir_cs_manifest_digest(&man, nullptr, m_hex) != BCIR_CS_OK) return -7;
    out->context_shard_count = static_cast<int64_t>(n_shards > 0 ? n_shards : 1);
    out->context_shard_max_bytes = man.payload_bytes;

    auto t1 = std::chrono::steady_clock::now();
    out->solve_ms = std::chrono::duration<double, std::milli>(t1 - t0).count();
    return 0;
}
