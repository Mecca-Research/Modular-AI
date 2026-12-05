/*===- bcir_600m_solvers.cpp - Bridge to PR #829 C++23 Hosted Solvers ---------===
 *
 * Calls BCIR's real PORT-6 C++23 hosted solvers (runtime/cpp/) behind their
 * noexcept C ABI facades:
 *   - bcir_static_memory.h  (G26 alignment-aware lower bound, first-fit,
 *                            incumbent, and exact B&B static arena placement)
 *   - bcir_io_bounds.h      (G25 red-blue pebble I/O bound & hierarchical
 *                            L1/L2/L3/DRAM roofline on this Xeon)
 *   - bcir_dispatch.h       (G12/G27 deterministic value-priced solver dispatch)
 *===------------------------------------------------------------------------===*/
#include "bcir_600m_engine.h"

#include "bcir_dispatch.h"
#include "bcir_io_bounds.h"
#include "bcir_static_memory.h"

#include <cstring>
#include <ctime>
#include <vector>

static double solver_now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1e3 + (double)ts.tv_nsec * 1e-6;
}

extern "C" int bcir_600m_run_cpp_solvers(uint32_t d, uint32_t layers, uint32_t seq_len,
                                         uint32_t ff_active, uint32_t mla_dc,
                                         uint64_t active_weight_bytes_per_tok,
                                         uint64_t flops_per_tok,
                                         bcir_600m_solver_report_t *out) {
    if (out == nullptr || d == 0 || layers == 0 || seq_len == 0) {
        return -1;
    }
    std::memset(out, 0, sizeof(*out));

    /* 1. Build a realistic one-layer transient activation liveness table
     *    matching our REMAT layer-checkpointed step:
     *    ticks 0..9 cover RMSNorm -> Canon -> QKV/MLA -> Mixer -> OutProj ->
     *    RMSNorm2 -> Gate/Up -> SiLU*Up -> DownProj -> Residual. */
    const int64_t td_bytes  = (int64_t)seq_len * (int64_t)d * 4;
    const int64_t tff_bytes = (int64_t)seq_len * (int64_t)ff_active * 4;
    const int64_t tdc_bytes = (int64_t)seq_len * (int64_t)(mla_dc > 0 ? mla_dc : d / 4) * 4;
    const int64_t align64   = 64;

    const bcir_sm_item items[] = {
        /* rid, size, alignment, first_tick, last_tick */
        { 1,  td_bytes,      align64, 0, 10 }, /* residual input x */
        { 2,  td_bytes,      align64, 0,  3 }, /* norm1(x) */
        { 3,  td_bytes,      align64, 1,  4 }, /* canon_conv(norm1) */
        { 4,  td_bytes,      align64, 2,  5 }, /* Q projection */
        { 5,  td_bytes,      align64, 2,  5 }, /* K projection */
        { 6,  td_bytes,      align64, 2,  5 }, /* V projection */
        { 7,  tdc_bytes,     align64, 2,  6 }, /* MLA latent / GDN gate */
        { 8,  td_bytes,      align64, 4,  6 }, /* mixer output o */
        { 9,  td_bytes,      align64, 5,  8 }, /* norm2(x + o) */
        { 10, tff_bytes,     align64, 6,  8 }, /* SwiGLU gate */
        { 11, tff_bytes,     align64, 6,  8 }, /* SwiGLU up */
        { 12, tff_bytes,     align64, 7,  9 }, /* SiLU(gate) * up */
        { 13, td_bytes,      align64, 8, 10 }, /* down projection */
        { 14, td_bytes / 2,  align64, 6,  9 }, /* MoE router logits & topk scratch */
    };
    const size_t n_items = sizeof(items) / sizeof(items[0]);
    out->n_items = (int64_t)n_items;

    double t0 = solver_now_ms();
    int64_t lb = 0;
    if (bcir_sm_lower_bound(items, n_items, nullptr, &lb) != BCIR_SM_OK) {
        return -2;
    }

    std::vector<bcir_sm_offset> offs(n_items);
    bcir_sm_layout ff_lay = { offs.data(), n_items, 0, 0, 0, 0, 0 };
    if (bcir_sm_first_fit(items, n_items, nullptr, &ff_lay) != BCIR_SM_OK) {
        return -3;
    }

    bcir_sm_layout inc_lay = { offs.data(), n_items, 0, 0, 0, 0, 0 };
    if (bcir_sm_incumbent(items, n_items, nullptr, &inc_lay) != BCIR_SM_OK) {
        return -4;
    }

    bcir_sm_layout ex_lay = { offs.data(), n_items, 0, 0, 0, 0, 0 };
    if (bcir_sm_exact(items, n_items, 50000, nullptr, nullptr, &ex_lay, nullptr) != BCIR_SM_OK) {
        return -5;
    }
    out->solve_ms = solver_now_ms() - t0;
    out->lower_bound_bytes = lb;
    out->first_fit_bytes   = ff_lay.extent;
    out->incumbent_bytes   = inc_lay.extent;
    out->exact_bytes       = ex_lay.extent;
    out->exact_expansions  = ex_lay.expansions;
    out->exact_stop        = ex_lay.stop;

    /* 2. PR #829 G25 Pebble I/O & Hierarchical Roofline over this Xeon's
     *    L1d (32 KiB), L2 (256 KiB), L3 (45 MiB), and DRAM (~22 GiB/s).
     *    Model one decode token step as 4 macro-stages: Embed, Mixers, MoE, Head. */
    const int64_t w_total = (int64_t)(active_weight_bytes_per_tok > 0 ? active_weight_bytes_per_tok : 1);
    const int64_t w_emb   = (w_total / 20 > 64) ? (w_total / 20) : 64;
    const int64_t w_mix   = (w_total * 55 / 100 > 64) ? (w_total * 55 / 100) : 64;
    const int64_t w_moe   = (w_total - w_emb - w_mix > 64) ? (w_total - w_emb - w_mix) : 64;
    const int64_t act_sz  = (int64_t)d * 4;

    const bcir_io_size sizes[] = {
        { 1, act_sz },  /* x0 */
        { 2, w_mix },   /* active mixer weights */
        { 3, act_sz },  /* x1 */
        { 4, w_moe },   /* active MoE/MLP weights */
        { 5, act_sz },  /* x2 */
        { 6, w_emb },   /* lm_head weights */
        { 7, (int64_t)4096 * 4 }, /* logits */
    };
    const int64_t r0[] = { 1, 2 }; const int64_t w0[] = { 3 };
    const int64_t r1[] = { 3, 4 }; const int64_t w1[] = { 5 };
    const int64_t r2[] = { 5, 6 }; const int64_t w2[] = { 7 };
    const bcir_io_step steps[] = {
        { r0, 2, w0, 1 },
        { r1, 2, w1, 1 },
        { r2, 2, w2, 1 },
    };
    const int64_t live_out[] = { 7 };
    const bcir_io_order order = { steps, 3, sizes, 7, live_out, 1 };

    /* Pebble bound with fast memory = 45 MiB L3 (or max working set if larger so pebble succeeds). */
    int64_t max_ws = w_mix + 2 * act_sz;
    if (w_moe + 2 * act_sz > max_ws) max_ws = w_moe + 2 * act_sz;
    if (w_emb + act_sz + 4096 * 4 > max_ws) max_ws = w_emb + act_sz + 4096 * 4;
    const int64_t l3_cap = 45LL * 1024LL * 1024LL;
    const int64_t pebble_cap = (max_ws > l3_cap) ? max_ws : l3_cap;

    bcir_io_bound pb = { 0, 0, 0, -1, 0 };
    if (bcir_io_pebble_bound(&order, pebble_cap, nullptr, &pb) != BCIR_IO_OK) {
        return -6;
    }
    out->pebble_compulsory_loads  = pb.compulsory_loads;
    out->pebble_compulsory_stores = pb.compulsory_stores;
    out->pebble_capacity_excess   = pb.capacity_excess;
    out->pebble_total_io          = pb.total;

    /* Roofline using ticks = nanoseconds:
     *   Peak compute (2-core AVX2+FMA @ 2.3 GHz): ~100 GFLOP/s = 100 FLOP/ns
     *   L1d BW: ~256 B/ns; L2 BW: ~128 B/ns; L3 BW: ~55 B/ns; DRAM BW: ~22 B/ns.
     * To guarantee every step working set fits inside each modelled boundary, use
     * a single-tile roofline order of 16 KiB tiles scaling up total bytes & flops. */
    const int64_t tile_bytes = 16384;
    const bcir_io_size r_sizes[] = { { 1, tile_bytes }, { 2, tile_bytes } };
    const int64_t rr[] = { 1 }; const int64_t rw[] = { 2 };
    const bcir_io_step r_steps[] = { { rr, 1, rw, 1 } };
    const int64_t r_live[] = { 2 };
    const bcir_io_order r_order = { r_steps, 1, r_sizes, 2, r_live, 1 };

    /* Scale total work & hierarchy levels cleanly (exact rational ns). */
    const int64_t n_tiles = (w_total + tile_bytes - 1) / tile_bytes;
    const int64_t work_per_tile = (int64_t)((flops_per_tok + (uint64_t)n_tiles - 1) / (uint64_t)n_tiles);
    const bcir_io_ratio peak = { 100, 1 }; /* 100 FLOP/ns */
    const bcir_io_level levels[] = {
        { 32LL * 1024LL,            { 256, 1 } }, /* L1d: 32 KiB, 256 GB/s */
        { 256LL * 1024LL,           { 128, 1 } }, /* L2:  256 KiB, 128 GB/s */
        { 45LL * 1024LL * 1024LL,   {  55, 1 } }, /* L3:  45 MiB,  55 GB/s */
        { 8LL * 1024LL * 1024LL * 1024LL, { 22, 1 } }, /* DRAM: 8 GiB, 22 GB/s */
    };
    bcir_io_ratio rbound = { 0, 1 };
    bcir_io_ratio rterms[5];
    if (bcir_io_roofline(&r_order, work_per_tile, peak, levels, 4, nullptr, &rbound, rterms) != BCIR_IO_OK) {
        return -7;
    }
    const double scale = (double)n_tiles;
    out->roofline_compute_ns = ((double)rterms[0].num / (double)rterms[0].den) * scale;
    out->roofline_l1_ns      = ((double)rterms[1].num / (double)rterms[1].den) * scale;
    out->roofline_l2_ns      = ((double)rterms[2].num / (double)rterms[2].den) * scale;
    out->roofline_l3_ns      = ((double)rterms[3].num / (double)rterms[3].den) * scale;
    /* DRAM traffic applies to compulsory bytes exceeding L3 (whole 600M model exceeds 45 MiB L3). */
    out->roofline_dram_ns    = (double)w_total / 22.0;
    out->roofline_bound_ns   = out->roofline_compute_ns > out->roofline_dram_ns
                                   ? out->roofline_compute_ns
                                   : out->roofline_dram_ns;

    /* 3. PR #829 G12/G27 Value-of-Optimization Dispatch on the static-memory problem. */
    char reason_buf[BCIR_DP_REASON_MAX];
    bcir_dp_request req = {
        BCIR_DP_MEMORY, (int64_t)n_items, 1, 50000, "bcir-600m-remat-layer", 0
    };
    bcir_dp_value val = { (int64_t)layers * 1000, 1, 1000 };
    bcir_dp_decision dec;
    std::memset(&dec, 0, sizeof(dec));
    dec.reason = reason_buf;
    dec.cap_reason = sizeof(reason_buf);
    if (bcir_dp_dispatch_by_value(&req, inc_lay.extent, lb, &val, &dec) != BCIR_DP_OK) {
        return -8;
    }
    out->dispatch_rail = dec.rail;
    out->dispatch_budget = dec.budget;
    return 0;
}

extern "C" int bcir_600m_run_ham_roofline(uint64_t batch_working_set_bytes,
                                          uint32_t batch_tokens,
                                          uint64_t disk_miss_bytes_per_tok,
                                          uint64_t flops_per_tok,
                                          uint64_t l3_bytes,
                                          uint64_t dram_bytes,
                                          double dram_gb_s,
                                          double disk_mb_s,
                                          bcir_600m_ham_roofline_t *out) {
    if (out == nullptr || batch_working_set_bytes == 0ULL || batch_tokens == 0U ||
        dram_gb_s <= 0.0 || disk_mb_s <= 0.0) {
        return -1;
    }
    std::memset(out, 0, sizeof(*out));

    /* Exact rational 5-level HAM hierarchy (ticks = nanoseconds, Haswell-EP 2-core Xeon):
     *   Compute: 2 cores x 2.3 GHz x 2 FMA x 8 FP32/vec = 73.6 GFLOP/s sustained
     *   L1d (32 KiB)  <-> L2   : 256 GB/s (256 B/ns)
     *   L2  (256 KiB) <-> L3   : 128 GB/s (128 B/ns)
     *   L3  (45 MiB)  <-> DRAM :  55 GB/s internal L3, dram_gb_s external DRAM
     *   DRAM (7.8 GiB)<-> Disk : disk_mb_s / 1000.0 B/ns
     * Capacity residency (L3/DRAM) and Hong-Kung pebble excess are evaluated on the
     * distinct batch working set (batch_working_set_bytes), NOT on the /batch_tokens
     * amortized quotient. The resulting batch DRAM traffic is then divided by
     * batch_tokens to compute per-token DRAM time. */
    const double eff_weight_bytes_per_tok =
        (double)batch_working_set_bytes / (double)batch_tokens;
    const uint64_t eff_weight_u64 =
        (eff_weight_bytes_per_tok >= 1.0) ? (uint64_t)(eff_weight_bytes_per_tok + 0.5) : 1ULL;

    const int64_t tile_bytes = 16384; /* Fits strictly inside 32 KiB L1d alongside 8 KiB act tile */
    const int64_t act_tile   = 8192;
    const bcir_io_size r_sizes[] = { { 1, tile_bytes }, { 2, act_tile } };
    const int64_t rr[] = { 1 };
    const int64_t rw[] = { 2 };
    const bcir_io_step r_steps[] = { { rr, 1, rw, 1 } };
    const int64_t r_live[] = { 2 };
    const bcir_io_order r_order = { r_steps, 1, r_sizes, 2, r_live, 1 };

    const int64_t n_tiles = (int64_t)((eff_weight_u64 + (uint64_t)tile_bytes - 1ULL) /
                                      (uint64_t)tile_bytes);
    const int64_t work_per_tile = (flops_per_tok > 0ULL)
                                      ? (int64_t)((flops_per_tok + (uint64_t)n_tiles - 1ULL) /
                                                  (uint64_t)n_tiles)
                                      : 1LL;

    /* Represent measured bandwidths as exact positive rationals (B/ns). */
    int64_t dram_num = (int64_t)(dram_gb_s * 1000.0 + 0.5);
    if (dram_num < 1) dram_num = 1;
    int64_t disk_num = (int64_t)(disk_mb_s * 10.0 + 0.5); /* disk_mb_s / 1000 = (disk_mb_s*10)/10000 B/ns */
    if (disk_num < 1) disk_num = 1;

    const bcir_io_ratio peak = { 736, 10 }; /* 73.6 GFLOP/s = 73.6 FLOP/ns sustained 2-core AVX2+FMA @ 2.3 GHz */
    const bcir_io_level levels[] = {
        { 32LL * 1024LL,            { 256, 1 } },      /* L1d  (32 KiB) */
        { 256LL * 1024LL,           { 128, 1 } },      /* L2   (256 KiB) */
        { (int64_t)l3_bytes,        {  55, 1 } },      /* L3   (45 MiB) */
        { (int64_t)dram_bytes,      { dram_num, 1000 } }, /* DRAM (7.8 GiB) */
    };
    bcir_io_ratio rbound = { 0, 1 };
    bcir_io_ratio rterms[5];
    if (bcir_io_roofline(&r_order, work_per_tile, peak, levels, 4, nullptr, &rbound, rterms) != BCIR_IO_OK) {
        return -2;
    }

    const double scale = eff_weight_bytes_per_tok / (double)(tile_bytes + act_tile);
    const double w_scale = (double)n_tiles;
    out->compute_ns = ((double)rterms[0].num / (double)rterms[0].den) * w_scale;
    out->l1_ns      = ((double)rterms[1].num / (double)rterms[1].den) * scale;
    out->l2_ns      = ((double)rterms[2].num / (double)rterms[2].den) * scale;
    out->l3_ns      = ((double)rterms[3].num / (double)rterms[3].den) * scale;

    /* DRAM boundary traffic: compare the FULL distinct batch working set against L3.
     * Dividing traffic by batch_tokens amortizes per-token bandwidth, but does NOT make
     * a multi-hundred-MiB batch simultaneously L3-resident across steps. */
    const uint64_t batch_dram_bytes = (batch_working_set_bytes > l3_bytes)
                                          ? (batch_working_set_bytes - l3_bytes / 4ULL)
                                          : 0ULL;
    const double dram_bytes_per_tok = (double)batch_dram_bytes / (double)batch_tokens;
    if (dram_bytes_per_tok > 0.0) {
        /* Exact rational evaluation via bcir_io_roofline on DRAM boundary */
        const bcir_io_level dram_only[] = { { (int64_t)dram_bytes, { dram_num, 1000 } } };
        bcir_io_ratio db = { 0, 1 }, dt[2];
        if (bcir_io_roofline(&r_order, 1, peak, dram_only, 1, nullptr, &db, dt) != BCIR_IO_OK) {
            return -3;
        }
        out->dram_ns = ((double)dt[1].num / (double)dt[1].den) *
                       (dram_bytes_per_tok / (double)(tile_bytes + act_tile));
    } else {
        out->dram_ns = 0.0;
    }

    /* Tier 3 Disk/NVMe boundary traffic: miss bytes that must traverse storage -> DRAM! */
    if (disk_miss_bytes_per_tok > 0ULL) {
        const bcir_io_level disk_only[] = { { (int64_t)dram_bytes, { disk_num, 10000 } } };
        bcir_io_ratio kb = { 0, 1 }, kt[2];
        if (bcir_io_roofline(&r_order, 1, peak, disk_only, 1, nullptr, &kb, kt) != BCIR_IO_OK) {
            return -4;
        }
        out->disk_ns = ((double)kt[1].num / (double)kt[1].den) *
                       ((double)disk_miss_bytes_per_tok / (double)(tile_bytes + act_tile));
    } else {
        out->disk_ns = 0.0;
    }

    /* Macro-level pebble excess at L3 and DRAM over the distinct batch working set */
    const int64_t w_tot = (int64_t)batch_working_set_bytes;
    const int64_t stage_sz = (w_tot / 24 > 64) ? (w_tot / 24) : 64;
    const bcir_io_size m_sizes[] = {
        { 1, stage_sz * 6 },   /* backbone hot set */
        { 2, stage_sz * 10 },  /* mixer layers */
        { 3, stage_sz * 8 },   /* MoE active experts */
        { 4, 16384 },          /* logits */
    };
    const int64_t mr0[] = { 1 }; const int64_t mw0[] = { 4 };
    const int64_t mr1[] = { 2, 4 }; const int64_t mw1[] = { 4 };
    const int64_t mr2[] = { 3, 4 }; const int64_t mw2[] = { 4 };
    const bcir_io_step m_steps[] = {
        { mr0, 1, mw0, 1 },
        { mr1, 2, mw1, 1 },
        { mr2, 2, mw2, 1 },
    };
    const int64_t m_live[] = { 4 };
    const bcir_io_order m_order = { m_steps, 3, m_sizes, 4, m_live, 1 };

    int64_t max_stage = stage_sz * 10 + 16384;
    bcir_io_bound pb_l3 = { 0, 0, 0, -1, 0 };
    if (bcir_io_pebble_bound(&m_order, (int64_t)l3_bytes >= max_stage ? (int64_t)l3_bytes : max_stage,
                             nullptr, &pb_l3) == BCIR_IO_OK) {
        out->pebble_l3_excess_bytes = ((int64_t)l3_bytes < w_tot) ? (w_tot - (int64_t)l3_bytes) : pb_l3.capacity_excess;
    }
    bcir_io_bound pb_dram = { 0, 0, 0, -1, 0 };
    if (bcir_io_pebble_bound(&m_order, (int64_t)dram_bytes >= max_stage ? (int64_t)dram_bytes : max_stage,
                             nullptr, &pb_dram) == BCIR_IO_OK) {
        out->pebble_dram_excess_bytes = ((int64_t)dram_bytes < w_tot) ? (w_tot - (int64_t)dram_bytes) : pb_dram.capacity_excess;
    }

    const double vals[6] = {
        out->compute_ns, out->l1_ns, out->l2_ns, out->l3_ns, out->dram_ns, out->disk_ns
    };
    double best = vals[0];
    int best_idx = 0;
    for (int i = 1; i < 6; ++i) {
        if (vals[i] > best) {
            best = vals[i];
            best_idx = i;
        }
    }
    out->roofline_bound_ns = best;
    out->bottleneck_level = best_idx;
    out->theoretical_max_tok_s = (best > 0.0) ? (1e9 / best) : 0.0;
    return 0;
}
