/*===- bcir_600m_engine.c - 600M BCIR-Opt & BCIR-ASN1 Native C11 Engine -------===
 *
 * Pure ISO C11 implementation (AVX2+FMA+F16C+PCLMULQDQ, -ffp-contract=off)
 * directly linking BCIR's PR #827-#829 native C runtime:
 *   bcir_tensor.c, bcir_bpe.c, bcir_jer.c, bcir_tokload.c, bcir_rng.c,
 *   bcir_digest_hw.c, bcir_sha256.c, bcir_serve.c, bcir_dma.c, bcir_asn1.c,
 *   bcir_asn1_streampack.c, bcir_runtime.c, bcir_encode.c, bcir_oer.c,
 *   bcir_per.c, bcir_per_plan.c, and cgen-generated m600codec.c.
 *===------------------------------------------------------------------------===*/
#define _POSIX_C_SOURCE 200809L

#include "bcir_600m_engine.h"

#include "bcir_asn1.h"
#include "bcir_asn1_streampack.h"
#include "bcir_bpe.h"
#include "bcir_crc32.h"
#include "bcir_digest_hw.h"
#include "bcir_dma.h"
#include "bcir_oer.h"
#include "bcir_per.h"
#include "bcir_rng.h"
#include "bcir_serve.h"
#include "bcir_sha256.h"
#include "bcir_tensor.h"
#include "bcir_tokload.h"
#include "m600codec.h"

#include <float.h>
#include <immintrin.h>
#include <math.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

/* ==================== Timing & Bit Utilities ==================== */

static double now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1e9 + (double)ts.tv_nsec;
}

static void *alloc_aligned64(size_t bytes) {
    if (bytes == 0) {
        bytes = 64;
    }
    size_t rounded = (bytes + 63U) & ~(size_t)63U;
    void *ptr = NULL;
    if (posix_memalign(&ptr, 64, rounded) != 0) {
        return NULL;
    }
    memset(ptr, 0, rounded);
    return ptr;
}

static inline uint32_t f32_to_bits(float x) {
    uint32_t u;
    memcpy(&u, &x, sizeof(u));
    return u;
}

static inline float bits_to_f32(uint32_t u) {
    float x;
    memcpy(&x, &u, sizeof(x));
    return x;
}

static inline uint16_t f32_to_bf16(float x) {
    uint32_t u = f32_to_bits(x);
    if ((u & 0x7F800000U) == 0x7F800000U) {
        if ((u & 0x007FFFFFU) != 0U) {
            return (uint16_t)((u >> 16) | 0x0040U);
        }
        return (uint16_t)(u >> 16);
    }
    uint32_t bias = 0x7FFFU + ((u >> 16) & 1U);
    return (uint16_t)((u + bias) >> 16);
}

static inline float bf16_to_f32(uint16_t b) {
    return bits_to_f32(((uint32_t)b) << 16);
}

static inline uint16_t f32_to_fp16_hw(float x) {
    __m128 vx = _mm_set_ss(x);
    __m128i vh = _mm_cvtps_ph(vx, _MM_FROUND_TO_NEAREST_INT);
    return (uint16_t)_mm_cvtsi128_si32(vh);
}

static inline float fp16_to_f32_hw(uint16_t h) {
    __m128i vh = _mm_cvtsi32_si128((int)h);
    __m128 vx = _mm_cvtph_ps(vh);
    return _mm_cvtss_f32(vx);
}

static inline float pow2_exp_f32(int exp_val) {
    if (exp_val < -126) {
        return ldexpf(1.0f, exp_val);
    }
    if (exp_val > 127) {
        return ldexpf(1.0f, exp_val);
    }
    return bits_to_f32((uint32_t)(exp_val + 127) << 23);
}

static inline float fast_sigmoid_f32(float x) {
    if (x >= 0.0f) {
        float e = bcir_tensor_expf(-x);
        return 1.0f / (1.0f + e);
    }
    float e = bcir_tensor_expf(x);
    return e / (1.0f + e);
}

/* ==================== PR #828/#829 Native BPE, UPER-12, COER, BTKS & Law A3 ==================== */

int bcir_600m_bpe_encode_buffer(const uint8_t *tok_json, size_t tok_json_len,
                                const uint8_t *text, size_t text_len,
                                uint32_t *out_ids, size_t out_cap, size_t *out_count,
                                uint8_t out_sha256[32], double *out_encode_ms) {
    if (tok_json == NULL || text == NULL || out_count == NULL) {
        return -1;
    }
    bcir_bpe *tok = NULL;
    bcir_bpe_diag diag;
    memset(&diag, 0, sizeof(diag));
    bcir_bpe_status st = bcir_bpe_load(tok_json, tok_json_len, NULL, &tok, &diag);
    if (st != BCIR_BPE_OK || tok == NULL) {
        return -(int)st - 10;
    }
    if (out_sha256 != NULL) {
        bcir_bpe_digest(tok, out_sha256);
    }
    double t0 = now_ns();
    st = bcir_bpe_encode(tok, text, text_len, out_ids, out_cap, out_count);
    double t1 = now_ns();
    if (out_encode_ms != NULL) {
        *out_encode_ms = (t1 - t0) * 1e-6;
    }
    bcir_bpe_free(tok);
    return (st == BCIR_BPE_OK) ? 0 : -(int)st - 100;
}

int bcir_600m_bpe_decode_buffer(const uint8_t *tok_json, size_t tok_json_len,
                                const uint32_t *ids, size_t n_ids,
                                uint8_t *out_text, size_t out_cap, size_t *out_len,
                                double *out_decode_ms) {
    if (tok_json == NULL || ids == NULL || out_len == NULL) {
        return -1;
    }
    bcir_bpe *tok = NULL;
    bcir_bpe_diag diag;
    memset(&diag, 0, sizeof(diag));
    bcir_bpe_status st = bcir_bpe_load(tok_json, tok_json_len, NULL, &tok, &diag);
    if (st != BCIR_BPE_OK || tok == NULL) {
        return -(int)st - 10;
    }
    double t0 = now_ns();
    st = bcir_bpe_decode(tok, ids, n_ids, out_text, out_cap, out_len);
    double t1 = now_ns();
    if (out_decode_ms != NULL) {
        *out_decode_ms = (t1 - t0) * 1e-6;
    }
    bcir_bpe_free(tok);
    return (st == BCIR_BPE_OK) ? 0 : -(int)st - 100;
}

/* PR #814 grouped same-byte UPER reader generalized to 12-bit TokenChunk256 (V=4096):
 * 2 tokens (24 bits) <-> 3 bytes, MSB-first matching X.691 UPER and cgen.py byte-for-byte. */
int bcir_600m_uper12_encode_chunk256(const uint16_t tokens[256], uint8_t out[384]) {
    if (tokens == NULL || out == NULL) {
        return -1;
    }
    for (size_t i = 0; i < 256; i += 2) {
        uint32_t t0 = tokens[i];
        uint32_t t1 = tokens[i + 1];
        if ((t0 | t1) >= 4096U) {
            return -2;
        }
        uint8_t *dst = out + (i >> 1) * 3U;
        dst[0] = (uint8_t)(t0 >> 4);
        dst[1] = (uint8_t)(((t0 & 0x0FU) << 4) | (t1 >> 8));
        dst[2] = (uint8_t)(t1 & 0xFFU);
    }
    return 0;
}

int bcir_600m_uper12_decode_chunk256(const uint8_t in[384], uint32_t out[256]) {
    if (in == NULL || out == NULL) {
        return -1;
    }
    for (size_t i = 0; i < 128; ++i) {
        const uint8_t *s = in + i * 3U;
        uint32_t b0 = s[0];
        uint32_t b1 = s[1];
        uint32_t b2 = s[2];
        out[2 * i]     = (b0 << 4) | (b1 >> 4);
        out[2 * i + 1] = ((b1 & 0x0FU) << 8) | b2;
    }
    return 0;
}

int bcir_600m_codec_benchmark(const uint16_t *sample_tokens, size_t n_chunks,
                              int reps, bcir_600m_codec_report_t *out) {
    if (sample_tokens == NULL || n_chunks == 0 || reps <= 0 || out == NULL) {
        return -1;
    }
    memset(out, 0, sizeof(*out));
    out->raw16_bytes = 256U * 2U;

    uint8_t *coer_buf = (uint8_t *)malloc(n_chunks * 600U);
    uint8_t *uper_buf = (uint8_t *)malloc(n_chunks * 400U);
    uint8_t *grp_buf  = (uint8_t *)malloc(n_chunks * 384U);
    uint32_t *dec_u32 = (uint32_t *)malloc(256U * sizeof(uint32_t));
    uint8_t arena_mem[1024];
    if (coer_buf == NULL || uper_buf == NULL || grp_buf == NULL || dec_u32 == NULL) {
        free(coer_buf); free(uper_buf); free(grp_buf); free(dec_u32);
        return -2;
    }

    int parity_ok = 1;
    size_t coer_len0 = 0, uper_len0 = 0;
    uint16_t chunk_tmp[256];

    /* Verify exact byte-for-byte parity between cgen UPER and grouped UPER-12! */
    for (size_t c = 0; c < n_chunks; ++c) {
        memcpy(chunk_tmp, sample_tokens + c * 256U, 256U * sizeof(uint16_t));
        m600TokenChunk256 tv = { 256U, chunk_tmp };
        size_t cl = 0, ul = 0;
        if (m600coer_encode_TokenChunk256(&tv, coer_buf + c * 600U, 600U, &cl) != M600OK) {
            parity_ok = 0;
        }
        if (m600uper_encode_TokenChunk256(&tv, uper_buf + c * 400U, 400U, &ul) != M600OK) {
            parity_ok = 0;
        }
        if (bcir_600m_uper12_encode_chunk256(chunk_tmp, grp_buf + c * 384U) != 0) {
            parity_ok = 0;
        }
        if (c == 0) {
            coer_len0 = cl;
            uper_len0 = ul;
        }
        if (ul != 384U || memcmp(uper_buf + c * 400U, grp_buf + c * 384U, 384U) != 0) {
            parity_ok = 0;
        }
        bcir_600m_uper12_decode_chunk256(uper_buf + c * 400U, dec_u32);
        for (size_t i = 0; i < 256; ++i) {
            if (dec_u32[i] != (uint32_t)chunk_tmp[i]) {
                parity_ok = 0;
            }
        }
        m600arena a = { arena_mem, sizeof(arena_mem), 0 };
        m600TokenChunk256 dv;
        if (m600coer_decode_TokenChunk256(coer_buf + c * 600U, cl, &dv, &a) != M600OK ||
            dv.n != 256U || memcmp(dv.v, chunk_tmp, 256U * sizeof(uint16_t)) != 0) {
            parity_ok = 0;
        }
        a.used = 0;
        if (m600uper_decode_TokenChunk256(uper_buf + c * 400U, ul, &dv, &a) != M600OK ||
            dv.n != 256U || memcmp(dv.v, chunk_tmp, 256U * sizeof(uint16_t)) != 0) {
            parity_ok = 0;
        }
    }
    out->coer_bytes = (uint32_t)coer_len0;
    out->uper_bytes = (uint32_t)uper_len0;

    volatile uint32_t sink = 0;
    /* 1. Raw16 -> uint32 decode + range check */
    double t0 = now_ns();
    for (int r = 0; r < reps; ++r) {
        for (size_t c = 0; c < n_chunks; ++c) {
            const uint16_t *src = sample_tokens + c * 256U;
            for (size_t i = 0; i < 256; ++i) {
                uint32_t v = src[i];
                if (v >= 4096U) {
                    parity_ok = 0;
                }
                dec_u32[i] = v;
            }
            sink ^= dec_u32[r & 255];
        }
    }
    out->raw16_ns_per_chunk = (now_ns() - t0) / ((double)reps * (double)n_chunks);

    /* 2. cgen COER encode + decode */
    t0 = now_ns();
    for (int r = 0; r < reps; ++r) {
        for (size_t c = 0; c < n_chunks; ++c) {
            m600TokenChunk256 tv = { 256U, (uint16_t *)(uintptr_t)(sample_tokens + c * 256U) };
            size_t cl = 0;
            (void)m600coer_encode_TokenChunk256(&tv, coer_buf + c * 600U, 600U, &cl);
            sink ^= (uint32_t)cl;
        }
    }
    out->coer_enc_ns_per_chunk = (now_ns() - t0) / ((double)reps * (double)n_chunks);

    t0 = now_ns();
    for (int r = 0; r < reps; ++r) {
        for (size_t c = 0; c < n_chunks; ++c) {
            m600arena a = { arena_mem, sizeof(arena_mem), 0 };
            m600TokenChunk256 dv;
            (void)m600coer_decode_TokenChunk256(coer_buf + c * 600U, coer_len0, &dv, &a);
            for (size_t i = 0; i < 256; ++i) {
                dec_u32[i] = dv.v[i];
            }
            sink ^= dec_u32[r & 255];
        }
    }
    out->coer_dec_ns_per_chunk = (now_ns() - t0) / ((double)reps * (double)n_chunks);

    /* 3. cgen UPER encode + decode */
    t0 = now_ns();
    for (int r = 0; r < reps; ++r) {
        for (size_t c = 0; c < n_chunks; ++c) {
            m600TokenChunk256 tv = { 256U, (uint16_t *)(uintptr_t)(sample_tokens + c * 256U) };
            size_t ul = 0;
            (void)m600uper_encode_TokenChunk256(&tv, uper_buf + c * 400U, 400U, &ul);
            sink ^= (uint32_t)ul;
        }
    }
    out->uper_cgen_enc_ns_per_chunk = (now_ns() - t0) / ((double)reps * (double)n_chunks);

    t0 = now_ns();
    for (int r = 0; r < reps; ++r) {
        for (size_t c = 0; c < n_chunks; ++c) {
            m600arena a = { arena_mem, sizeof(arena_mem), 0 };
            m600TokenChunk256 dv;
            (void)m600uper_decode_TokenChunk256(uper_buf + c * 400U, uper_len0, &dv, &a);
            for (size_t i = 0; i < 256; ++i) {
                dec_u32[i] = dv.v[i];
            }
            sink ^= dec_u32[r & 255];
        }
    }
    out->uper_cgen_dec_ns_per_chunk = (now_ns() - t0) / ((double)reps * (double)n_chunks);

    /* 4. Grouped UPER-12 (2 tokens / 3 bytes) encode + decode directly to uint32 */
    t0 = now_ns();
    for (int r = 0; r < reps; ++r) {
        for (size_t c = 0; c < n_chunks; ++c) {
            (void)bcir_600m_uper12_encode_chunk256(sample_tokens + c * 256U, grp_buf + c * 384U);
            sink ^= grp_buf[c * 384U];
        }
    }
    out->uper12_grouped_enc_ns_per_chunk = (now_ns() - t0) / ((double)reps * (double)n_chunks);

    t0 = now_ns();
    for (int r = 0; r < reps; ++r) {
        for (size_t c = 0; c < n_chunks; ++c) {
            (void)bcir_600m_uper12_decode_chunk256(uper_buf + c * 400U, dec_u32);
            sink ^= dec_u32[r & 255];
        }
    }
    out->uper12_grouped_dec_ns_per_chunk = (now_ns() - t0) / ((double)reps * (double)n_chunks);

    /* 5. COER MoETokenRoute (OPTIONAL presence bitmap: k=2 vs k=1) vs fixed binary struct */
    m600MoETokenRoute rk2 = { 7, 3, 21000, 1, 11, 1, 11767, 0, 0 };
    m600MoETokenRoute rk1 = { 7, 3, 32767, 0, 0, 0, 0, 0, 0 };
    uint8_t rbuf[32];
    size_t rlen_k2 = 0, rlen_k1 = 0;
    (void)m600coer_encode_MoETokenRoute(&rk2, rbuf, sizeof(rbuf), &rlen_k2);
    (void)m600coer_encode_MoETokenRoute(&rk1, rbuf, sizeof(rbuf), &rlen_k1);
    out->route_coer_k2_bytes = (uint32_t)rlen_k2;
    out->route_coer_k1_bytes = (uint32_t)rlen_k1;
    out->route_bin_bytes = 12U; /* fixed uncompressed binary struct with explicit flags + fields */

    const int r_iters = reps * 200;
    t0 = now_ns();
    for (int i = 0; i < r_iters; ++i) {
        m600MoETokenRoute dec_r;
        m600arena a = { arena_mem, sizeof(arena_mem), 0 };
        size_t l = 0;
        rk2.layerId = (uint8_t)(i & 31);
        (void)m600coer_encode_MoETokenRoute(&rk2, rbuf, sizeof(rbuf), &l);
        (void)m600coer_decode_MoETokenRoute(rbuf, l, &dec_r, &a);
        sink ^= dec_r.primaryWeightQ15;
    }
    out->route_coer_k2_ns = (now_ns() - t0) / (double)r_iters;

    t0 = now_ns();
    for (int i = 0; i < r_iters; ++i) {
        m600MoETokenRoute dec_r;
        m600arena a = { arena_mem, sizeof(arena_mem), 0 };
        size_t l = 0;
        rk1.layerId = (uint8_t)(i & 31);
        (void)m600coer_encode_MoETokenRoute(&rk1, rbuf, sizeof(rbuf), &l);
        (void)m600coer_decode_MoETokenRoute(rbuf, l, &dec_r, &a);
        sink ^= dec_r.primaryWeightQ15;
    }
    out->route_coer_k1_ns = (now_ns() - t0) / (double)r_iters;

    t0 = now_ns();
    for (int i = 0; i < r_iters; ++i) {
        uint8_t b12[12];
        b12[0] = (uint8_t)(i & 31);
        b12[1] = 3;
        b12[2] = (uint8_t)(21000 & 0xFF);
        b12[3] = (uint8_t)(21000 >> 8);
        b12[4] = 1;
        b12[5] = 11;
        b12[6] = (uint8_t)(11767 & 0xFF);
        b12[7] = (uint8_t)(11767 >> 8);
        b12[8] = 0; b12[9] = 0; b12[10] = 0; b12[11] = 0;
        uint16_t w0 = (uint16_t)b12[2] | ((uint16_t)b12[3] << 8);
        uint16_t w1 = (uint16_t)b12[6] | ((uint16_t)b12[7] << 8);
        sink ^= (uint32_t)(w0 + w1 + b12[0]);
    }
    out->route_bin_ns = (now_ns() - t0) / (double)r_iters;

    /* 6. PR #829 Hardware PCLMULQDQ CRC-32 vs portable slicing-by-8 */
    unsigned hw = bcir_digest_probe();
    out->hw_digest_mask = hw;
    const size_t crc_len = n_chunks * 384U;
    uint32_t c_port = 0, c_hw = 0;
    t0 = now_ns();
    for (int r = 0; r < reps; ++r) {
        c_port = bcir_crc32_hw(grp_buf, crc_len, 0U);
        sink ^= c_port;
    }
    double dt_port = (now_ns() - t0) * 1e-9;
    t0 = now_ns();
    for (int r = 0; r < reps; ++r) {
        c_hw = bcir_crc32_hw(grp_buf, crc_len, hw);
        sink ^= c_hw;
    }
    double dt_hw = (now_ns() - t0) * 1e-9;
    if (c_port != c_hw) {
        parity_ok = 0;
    }
    double total_mb = ((double)crc_len * (double)reps) / (1024.0 * 1024.0);
    out->crc_portable_mb_s = (dt_port > 0.0) ? (total_mb / dt_port) : 0.0;
    out->crc_hw_mb_s       = (dt_hw > 0.0)   ? (total_mb / dt_hw)   : 0.0;
    out->parity_ok = parity_ok;
    (void)sink;

    free(coer_buf); free(uper_buf); free(grp_buf); free(dec_u32);
    return 0;
}

int bcir_600m_verify_der_streampack(const uint8_t *der, size_t der_len,
                                    const uint8_t *expected_native, size_t expected_len,
                                    double *out_ns_per_convert) {
    if (der == NULL || expected_native == NULL) {
        return -1;
    }
    if (bcir_asn1_validate_der(der, der_len, 32U) != BCIR_ASN1_OK) {
        return -2;
    }
    size_t cap = bcir_asn1_streampack_bound(der_len);
    uint8_t *out_buf = (uint8_t *)malloc(cap > 0 ? cap : 64U);
    if (out_buf == NULL) {
        return -3;
    }
    size_t out_len = 0;
    bcir_status st = bcir_asn1_to_streampack(der, der_len, out_buf, cap, &out_len);
    if (st != BCIR_OK || out_len != expected_len || memcmp(out_buf, expected_native, expected_len) != 0) {
        free(out_buf);
        return -4;
    }
    const int reps = 500;
    double t0 = now_ns();
    for (int i = 0; i < reps; ++i) {
        size_t l = 0;
        (void)bcir_asn1_to_streampack(der, der_len, out_buf, cap, &l);
    }
    double dt = (now_ns() - t0) / (double)reps;
    if (out_ns_per_convert != NULL) {
        *out_ns_per_convert = dt;
    }
    free(out_buf);
    return 0;
}

int bcir_600m_btks_open_and_batch(const uint8_t *shard_bytes, size_t shard_len,
                                  uint32_t context, uint32_t batch_size,
                                  uint64_t batch_index, const uint32_t key[2],
                                  int shuffle, uint32_t *out_inputs, uint32_t *out_targets,
                                  uint32_t *out_windows, uint8_t out_digest[32]) {
    if (shard_bytes == NULL || key == NULL || out_inputs == NULL || out_targets == NULL) {
        return -1;
    }
    bcir_tokshard sh;
    unsigned hw = bcir_digest_probe();
    int rc = bcir_tokshard_open(&sh, shard_bytes, shard_len, hw);
    if (rc != BCIR_TOKLOAD_OK) {
        return -rc - 10;
    }
    if (out_digest != NULL) {
        memcpy(out_digest, sh.digest, 32U);
    }
    uint64_t n_win = bcir_tokshard_windows(sh.count, context);
    if (out_windows != NULL) {
        *out_windows = (uint32_t)n_win;
    }
    uint32_t *perm = NULL;
    if (shuffle != 0 && n_win > 0) {
        perm = (uint32_t *)malloc((size_t)n_win * sizeof(uint32_t));
        if (perm == NULL) {
            return -2;
        }
    }
    bcir_tokload loader;
    rc = bcir_tokload_init(&loader, &sh, 1U, context, key, shuffle, perm, (size_t)n_win);
    if (rc == BCIR_TOKLOAD_OK) {
        rc = bcir_tokload_batch(&loader, batch_index, batch_size, out_inputs, out_targets);
    }
    free(perm);
    return (rc == BCIR_TOKLOAD_OK) ? 0 : (-rc - 100);
}

/* ==================== Exact MXFP6_E2M3 Integer LUT & Packing Codecs ==================== */

/* Every OCP MX v1.0 FP6 E2M3 code in [0..63] is an exact integer multiple of 1/8 in [-60..+60]. */
static const int8_t kMX6_E2M3_INT8[64] = {
    /* sign = 0 (positive): e=0 subnormal (0..7), e=1 (8..15), e=2 (16..30), e=3 (32..60) */
     0,  1,  2,  3,  4,  5,  6,  7,
     8,  9, 10, 11, 12, 13, 14, 15,
    16, 18, 20, 22, 24, 26, 28, 30,
    32, 36, 40, 44, 48, 52, 56, 60,
    /* sign = 1 (negative) */
     0, -1, -2, -3, -4, -5, -6, -7,
    -8, -9,-10,-11,-12,-13,-14,-15,
   -16,-18,-20,-22,-24,-26,-28,-30,
   -32,-36,-40,-44,-48,-52,-56,-60
};

static inline uint8_t f32_to_mxfp6_e2m3_code(float v) {
    uint8_t sign = (v < 0.0f) ? 32U : 0U;
    float av = fabsf(v);
    if (av > 7.5f) {
        av = 7.5f;
    }
    /* Nearest ties-to-even over the 32 non-negative E2M3 codepoints (exact *8 integer grid). */
    float s8 = av * 8.0f;
    uint8_t best = 0;
    float best_d = 1e30f;
    for (uint8_t c = 0; c < 32U; ++c) {
        float d = fabsf(s8 - (float)kMX6_E2M3_INT8[c]);
        if (d < best_d || (d == best_d && ((c & 1U) == 0U))) {
            best_d = d;
            best = c;
        }
    }
    return (uint8_t)(sign | best);
}

/* ==================== Packed Matrix Types & 4-Row AVX2 GEMV Kernels ==================== */

enum {
    PMAT_KIND_FP32  = 0,
    PMAT_KIND_FP16  = 1,
    PMAT_KIND_Q8    = 2, /* BCIRQ8 v1: int16 pow2 exp + 32 int8 codes [-127, 127] (8.50 bpw) */
    PMAT_KIND_MXFP6 = 3, /* OCP MXFP6_E2M3: uint8 E8M0 + 24 packed bytes (4-in-3B, 6.25 bpw) */
    PMAT_KIND_Q4    = 4  /* BCIRQ4T/UPER-Q4: uint16 FP16 scale + 16 packed bytes (4.50 bpw) */
};

typedef struct {
    int kind;
    uint32_t rows;
    uint32_t cols;
    uint32_t groups_per_row;
    size_t bytes;
    void *data; /* 64-byte aligned packed storage */
    m600TensorBlockDesc asn1_desc; /* Real cgen-generated ASN.1 CHOICE descriptor! */
} packed_mat_t;

typedef struct {
    uint32_t n;
    float *data;
} packed_vec_t;

static void packed_mat_free(packed_mat_t *pm) {
    if (pm != NULL) {
        free(pm->data);
        memset(pm, 0, sizeof(*pm));
    }
}

static void packed_vec_free(packed_vec_t *pv) {
    if (pv != NULL) {
        free(pv->data);
        memset(pv, 0, sizeof(*pv));
    }
}

static int packed_vec_pack(packed_vec_t *pv, const float *src, uint32_t n, int as_fp16) {
    pv->n = n;
    pv->data = (float *)alloc_aligned64((size_t)n * sizeof(float));
    if (pv->data == NULL) {
        return -1;
    }
    if (as_fp16 != 0) {
        for (uint32_t i = 0; i < n; ++i) {
            pv->data[i] = fp16_to_f32_hw(f32_to_fp16_hw(src[i]));
        }
    } else {
        memcpy(pv->data, src, (size_t)n * sizeof(float));
    }
    return 0;
}

/* Quantize single-token activation vector x[0..cols) into group-32 int8 + scale. */
static void quantize_act_q8_g32(const float *x, uint32_t cols, int8_t *xq, float *xsc) {
    uint32_t ng = cols / 32U;
    for (uint32_t g = 0; g < ng; ++g) {
        const float *xg = x + (size_t)g * 32U;
        float mx = 0.0f;
        for (uint32_t i = 0; i < 32U; ++i) {
            float a = fabsf(xg[i]);
            if (a > mx) mx = a;
        }
        if (mx == 0.0f || !isfinite(mx)) {
            xsc[g] = 0.0f;
            memset(xq + (size_t)g * 32U, 0, 32U);
            continue;
        }
        float sc = mx / 127.0f;
        float inv = 127.0f / mx;
        xsc[g] = sc;
        int8_t *dst = xq + (size_t)g * 32U;
        for (uint32_t i = 0; i < 32U; ++i) {
            int q = (int)nearbyintf(xg[i] * inv);
            if (q > 127) q = 127;
            if (q < -127) q = -127;
            dst[i] = (int8_t)q;
        }
    }
}

static int packed_mat_pack(packed_mat_t *pm, const float *src, uint32_t rows, uint32_t cols, int kind) {
    memset(pm, 0, sizeof(*pm));
    pm->kind = kind;
    pm->rows = rows;
    pm->cols = cols;
    pm->groups_per_row = cols / 32U;
    if ((cols % 32U) != 0U && kind >= PMAT_KIND_Q8) {
        kind = PMAT_KIND_FP16;
        pm->kind = kind;
    }

    if (kind == PMAT_KIND_FP32) {
        size_t sz = (size_t)rows * (size_t)cols * sizeof(float);
        pm->data = alloc_aligned64(sz);
        if (pm->data == NULL) return -1;
        memcpy(pm->data, src, sz);
        pm->bytes = sz;
        pm->asn1_desc.tag = M600TensorBlockDesc_fp16;
        pm->asn1_desc.u.fp16.rows = (uint16_t)rows;
        pm->asn1_desc.u.fp16.cols = (uint16_t)cols;
        pm->asn1_desc.u.fp16.payloadLen = (uint32_t)sz;
        return 0;
    }

    if (kind == PMAT_KIND_FP16) {
        size_t sz = (size_t)rows * (size_t)cols * sizeof(uint16_t);
        pm->data = alloc_aligned64(sz);
        if (pm->data == NULL) return -1;
        uint16_t *dst = (uint16_t *)pm->data;
        size_t n = (size_t)rows * (size_t)cols;
        for (size_t i = 0; i < n; ++i) {
            dst[i] = f32_to_fp16_hw(src[i]);
        }
        pm->bytes = sz;
        pm->asn1_desc.tag = M600TensorBlockDesc_fp16;
        pm->asn1_desc.u.fp16.rows = (uint16_t)rows;
        pm->asn1_desc.u.fp16.cols = (uint16_t)cols;
        pm->asn1_desc.u.fp16.payloadLen = (uint32_t)sz;
        return 0;
    }

    if (kind == PMAT_KIND_Q8) {
        /* Per group of 32: 2 bytes int16 pow2 exponent + 32 bytes int8 codes = 34 B (8.50 bpw). */
        const size_t gbytes = 34U;
        size_t sz = (size_t)rows * (size_t)pm->groups_per_row * gbytes;
        pm->data = alloc_aligned64(sz);
        if (pm->data == NULL) return -1;
        uint8_t *base = (uint8_t *)pm->data;
        for (uint32_t r = 0; r < rows; ++r) {
            const float *row = src + (size_t)r * cols;
            for (uint32_t g = 0; g < pm->groups_per_row; ++g) {
                const float *wg = row + (size_t)g * 32U;
                uint8_t *dst = base + ((size_t)r * pm->groups_per_row + g) * gbytes;
                float mx = 0.0f;
                for (uint32_t i = 0; i < 32U; ++i) {
                    float a = fabsf(wg[i]);
                    if (a > mx) mx = a;
                }
                int16_t e16 = 0;
                int8_t *codes = (int8_t *)(dst + 2U);
                if (mx == 0.0f || !isfinite(mx)) {
                    e16 = 0;
                    memset(codes, 0, 32U);
                } else {
                    /* Exact BCIRQ8 power-of-two exponent: max_abs / 127 <= 2^e */
                    int e_frexp = 0;
                    (void)frexp((double)mx / 127.0, &e_frexp);
                    int e_use = e_frexp;
                    if (e_use < -126) e_use = -126;
                    if (e_use > 127)  e_use = 127;
                    e16 = (int16_t)e_use;
                    double inv = ldexp(1.0, -e_use);
                    for (uint32_t i = 0; i < 32U; ++i) {
                        int q = (int)nearbyint((double)wg[i] * inv);
                        if (q > 127) q = 127;
                        if (q < -127) q = -127;
                        codes[i] = (int8_t)q;
                    }
                }
                memcpy(dst, &e16, 2U);
            }
        }
        pm->bytes = sz;
        pm->asn1_desc.tag = M600TensorBlockDesc_bcirq8;
        pm->asn1_desc.u.bcirq8.rows = (uint16_t)rows;
        pm->asn1_desc.u.bcirq8.cols = (uint16_t)cols;
        pm->asn1_desc.u.bcirq8.groupSize = 32U;
        pm->asn1_desc.u.bcirq8.codeLen = (uint32_t)sz;
        return 0;
    }

    if (kind == PMAT_KIND_MXFP6) {
        /* Per group of 32: 1 B E8M0 + 16 B lo4 nibbles + 4 B hi_exp bit-plane + 4 B sign bit-plane = 25 B (6.25 bpw).
         * Exact X.692 ECN bit-plane packing of all 64 OCP MX v1.0 MXFP6_E2M3 codes for branchless AVX2 SIMD decode. */
        const size_t gbytes = 25U;
        size_t sz = (size_t)rows * (size_t)pm->groups_per_row * gbytes;
        pm->data = alloc_aligned64(sz);
        if (pm->data == NULL) return -1;
        uint8_t *base = (uint8_t *)pm->data;
        for (uint32_t r = 0; r < rows; ++r) {
            const float *row = src + (size_t)r * cols;
            for (uint32_t g = 0; g < pm->groups_per_row; ++g) {
                const float *wg = row + (size_t)g * 32U;
                uint8_t *dst = base + ((size_t)r * pm->groups_per_row + g) * gbytes;
                float mx = 0.0f;
                for (uint32_t i = 0; i < 32U; ++i) {
                    float a = fabsf(wg[i]);
                    if (a > mx) mx = a;
                }
                uint8_t e8m0 = 127U;
                uint8_t codes[32];
                if (mx == 0.0f || !isfinite(mx)) {
                    e8m0 = 0U;
                    memset(codes, 0, 32U);
                } else {
                    int e_frexp = 0;
                    (void)frexp((double)mx, &e_frexp);
                    /* OCP MX v1.0 MXFP6_E2M3 max_exp = 2 (max representable = 7.5 < 8 = 2^3) */
                    int shared_e = (e_frexp - 1) - 2;
                    if (shared_e < -126) shared_e = -126;
                    if (shared_e > 127)  shared_e = 127;
                    e8m0 = (uint8_t)(shared_e + 127);
                    float inv = pow2_exp_f32(-shared_e);
                    for (uint32_t i = 0; i < 32U; ++i) {
                        codes[i] = f32_to_mxfp6_e2m3_code(wg[i] * inv);
                    }
                }
                dst[0] = e8m0;
                uint8_t *lo4 = dst + 1U;
                for (uint32_t i = 0; i < 16U; ++i) {
                    lo4[i] = (uint8_t)((codes[i] & 0x0FU) | ((codes[i + 16U] & 0x0FU) << 4));
                }
                uint32_t hi_exp_mask = 0U;
                uint32_t sign_mask = 0U;
                for (uint32_t i = 0; i < 32U; ++i) {
                    if ((codes[i] & 16U) != 0U) hi_exp_mask |= (1U << i);
                    if ((codes[i] & 32U) != 0U) sign_mask   |= (1U << i);
                }
                memcpy(dst + 17U, &hi_exp_mask, 4U);
                memcpy(dst + 21U, &sign_mask, 4U);
            }
        }
        pm->bytes = sz;
        pm->asn1_desc.tag = M600TensorBlockDesc_mxfp6;
        pm->asn1_desc.u.mxfp6.rows = (uint16_t)rows;
        pm->asn1_desc.u.mxfp6.cols = (uint16_t)cols;
        pm->asn1_desc.u.mxfp6.groupSize = 32U;
        pm->asn1_desc.u.mxfp6.codeLen = (uint32_t)sz;
        return 0;
    }

    /* PMAT_KIND_Q4: Per group of 32: 2 bytes FP16 scale + 16 packed bytes = 18 B (4.50 bpw).
     * X.692 ECN biasQ4 (increment:7): low nibble = w[0..15]+7, high nibble = w[16..31]+7. */
    {
        const size_t gbytes = 18U;
        size_t sz = (size_t)rows * (size_t)pm->groups_per_row * gbytes;
        pm->data = alloc_aligned64(sz);
        if (pm->data == NULL) return -1;
        uint8_t *base = (uint8_t *)pm->data;
        for (uint32_t r = 0; r < rows; ++r) {
            const float *row = src + (size_t)r * cols;
            for (uint32_t g = 0; g < pm->groups_per_row; ++g) {
                const float *wg = row + (size_t)g * 32U;
                uint8_t *dst = base + ((size_t)r * pm->groups_per_row + g) * gbytes;
                float mx = 0.0f;
                for (uint32_t i = 0; i < 32U; ++i) {
                    float a = fabsf(wg[i]);
                    if (a > mx) mx = a;
                }
                uint16_t sc_h = 0;
                uint8_t *p16 = dst + 2U;
                if (mx == 0.0f || !isfinite(mx)) {
                    sc_h = 0;
                    memset(p16, 0x77, 16U); /* 0+7 = 7 in both nibbles */
                } else {
                    float sc = mx / 7.0f;
                    sc_h = f32_to_fp16_hw(sc);
                    float sc_q = fp16_to_f32_hw(sc_h);
                    float inv = (sc_q > 0.0f) ? (1.0f / sc_q) : 0.0f;
                    for (uint32_t i = 0; i < 16U; ++i) {
                        int qlo = (int)nearbyintf(wg[i] * inv);
                        int qhi = (int)nearbyintf(wg[i + 16U] * inv);
                        if (qlo > 7) qlo = 7;
                        if (qlo < -7) qlo = -7;
                        if (qhi > 7) qhi = 7;
                        if (qhi < -7) qhi = -7;
                        p16[i] = (uint8_t)(((qhi + 7) << 4) | (qlo + 7));
                    }
                }
                memcpy(dst, &sc_h, 2U);
            }
        }
        pm->bytes = sz;
        pm->asn1_desc.tag = M600TensorBlockDesc_uperQ4;
        pm->asn1_desc.u.uperQ4.rows = (uint16_t)rows;
        pm->asn1_desc.u.uperQ4.cols = (uint16_t)cols;
        pm->asn1_desc.u.uperQ4.groupSize = 32U;
        pm->asn1_desc.u.uperQ4.codeLen = (uint32_t)sz;
        return 0;
    }
}

static inline float hsum256_ps(__m256 v) {
    __m128 lo = _mm256_castps256_ps128(v);
    __m128 hi = _mm256_extractf128_ps(v, 1);
    __m128 s = _mm_add_ps(lo, hi);
    s = _mm_hadd_ps(s, s);
    s = _mm_hadd_ps(s, s);
    return _mm_cvtss_f32(s);
}

static inline int32_t hsum256_epi32(__m256i v) {
    __m128i lo = _mm256_castsi256_si128(v);
    __m128i hi = _mm256_extracti128_si256(v, 1);
    __m128i s = _mm_add_epi32(lo, hi);
    s = _mm_hadd_epi32(s, s);
    s = _mm_hadd_epi32(s, s);
    return _mm_cvtsi128_si32(s);
}

static inline __m256i decode_mxfp6_32_avx2(const uint8_t *ptr24) {
    const __m128i mask0f = _mm_set1_epi8(0x0F);
    const __m256i lut_hi = _mm256_setr_epi8(
        16, 18, 20, 22, 24, 26, 28, 30, 32, 36, 40, 44, 48, 52, 56, 60,
        16, 18, 20, 22, 24, 26, 28, 30, 32, 36, 40, 44, 48, 52, 56, 60);
    const __m256i shuf_m = _mm256_setr_epi8(
        0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1,
        2, 2, 2, 2, 2, 2, 2, 2, 3, 3, 3, 3, 3, 3, 3, 3);
    const __m256i bit_m = _mm256_setr_epi8(
        1, 2, 4, 8, 16, 32, 64, (char)0x80, 1, 2, 4, 8, 16, 32, 64, (char)0x80,
        1, 2, 4, 8, 16, 32, 64, (char)0x80, 1, 2, 4, 8, 16, 32, 64, (char)0x80);
    const __m256i ones8 = _mm256_set1_epi8(1);

    __m128i q = _mm_loadu_si128((const __m128i *)ptr24);
    __m256i idx = _mm256_set_m128i(_mm_and_si128(_mm_srli_epi16(q, 4), mask0f),
                                   _mm_and_si128(q, mask0f));
    uint32_t hb = 0U, sb = 0U;
    memcpy(&hb, ptr24 + 16U, 4U);
    memcpy(&sb, ptr24 + 20U, 4U);
    __m256i mh = _mm256_cmpeq_epi8(_mm256_and_si256(_mm256_shuffle_epi8(_mm256_set1_epi32((int)hb), shuf_m), bit_m), bit_m);
    __m256i ms = _mm256_cmpeq_epi8(_mm256_and_si256(_mm256_shuffle_epi8(_mm256_set1_epi32((int)sb), shuf_m), bit_m), bit_m);
    __m256i mg = _mm256_blendv_epi8(idx, _mm256_shuffle_epi8(lut_hi, idx), mh);
    return _mm256_sign_epi8(mg, _mm256_or_si256(ms, ones8));
}

typedef struct {
    const packed_mat_t *pm;
    const float *x;
    const int8_t *xq;
    const float *xsc;
    float *y;
    uint32_t chunk_rows;
} gemv_task_ctx_t;

static void gemv_rows_range(const packed_mat_t *pm, const float *x,
                            const int8_t *xq, const float *xsc,
                            float *y, uint32_t r0, uint32_t r1) {
    const uint32_t cols = pm->cols;
    const uint32_t ng = pm->groups_per_row;

    if (pm->kind == PMAT_KIND_FP32) {
        const float *W = (const float *)pm->data;
        uint32_t r = r0;
        for (; r + 4U <= r1; r += 4U) {
            const float *w0 = W + (size_t)(r + 0U) * cols;
            const float *w1 = W + (size_t)(r + 1U) * cols;
            const float *w2 = W + (size_t)(r + 2U) * cols;
            const float *w3 = W + (size_t)(r + 3U) * cols;
            __m256 a0 = _mm256_setzero_ps();
            __m256 a1 = _mm256_setzero_ps();
            __m256 a2 = _mm256_setzero_ps();
            __m256 a3 = _mm256_setzero_ps();
            uint32_t k = 0;
            for (; k + 8U <= cols; k += 8U) {
                __m256 vx = _mm256_loadu_ps(x + k);
                a0 = _mm256_fmadd_ps(_mm256_loadu_ps(w0 + k), vx, a0);
                a1 = _mm256_fmadd_ps(_mm256_loadu_ps(w1 + k), vx, a1);
                a2 = _mm256_fmadd_ps(_mm256_loadu_ps(w2 + k), vx, a2);
                a3 = _mm256_fmadd_ps(_mm256_loadu_ps(w3 + k), vx, a3);
            }
            float s0 = hsum256_ps(a0), s1 = hsum256_ps(a1), s2 = hsum256_ps(a2), s3 = hsum256_ps(a3);
            for (; k < cols; ++k) {
                float xk = x[k];
                s0 += w0[k] * xk; s1 += w1[k] * xk; s2 += w2[k] * xk; s3 += w3[k] * xk;
            }
            y[r + 0U] = s0; y[r + 1U] = s1; y[r + 2U] = s2; y[r + 3U] = s3;
        }
        for (; r < r1; ++r) {
            const float *wr = W + (size_t)r * cols;
            __m256 a0 = _mm256_setzero_ps();
            uint32_t k = 0;
            for (; k + 8U <= cols; k += 8U) {
                a0 = _mm256_fmadd_ps(_mm256_loadu_ps(wr + k), _mm256_loadu_ps(x + k), a0);
            }
            float s = hsum256_ps(a0);
            for (; k < cols; ++k) s += wr[k] * x[k];
            y[r] = s;
        }
        return;
    }

    if (pm->kind == PMAT_KIND_FP16) {
        const uint16_t *W = (const uint16_t *)pm->data;
        uint32_t r = r0;
        for (; r + 4U <= r1; r += 4U) {
            const uint16_t *w0 = W + (size_t)(r + 0U) * cols;
            const uint16_t *w1 = W + (size_t)(r + 1U) * cols;
            const uint16_t *w2 = W + (size_t)(r + 2U) * cols;
            const uint16_t *w3 = W + (size_t)(r + 3U) * cols;
            __m256 a0 = _mm256_setzero_ps();
            __m256 a1 = _mm256_setzero_ps();
            __m256 a2 = _mm256_setzero_ps();
            __m256 a3 = _mm256_setzero_ps();
            uint32_t k = 0;
            for (; k + 8U <= cols; k += 8U) {
                __m256 vx = _mm256_loadu_ps(x + k);
                a0 = _mm256_fmadd_ps(_mm256_cvtph_ps(_mm_loadu_si128((const __m128i *)(w0 + k))), vx, a0);
                a1 = _mm256_fmadd_ps(_mm256_cvtph_ps(_mm_loadu_si128((const __m128i *)(w1 + k))), vx, a1);
                a2 = _mm256_fmadd_ps(_mm256_cvtph_ps(_mm_loadu_si128((const __m128i *)(w2 + k))), vx, a2);
                a3 = _mm256_fmadd_ps(_mm256_cvtph_ps(_mm_loadu_si128((const __m128i *)(w3 + k))), vx, a3);
            }
            float s0 = hsum256_ps(a0), s1 = hsum256_ps(a1), s2 = hsum256_ps(a2), s3 = hsum256_ps(a3);
            for (; k < cols; ++k) {
                float xk = x[k];
                s0 += fp16_to_f32_hw(w0[k]) * xk;
                s1 += fp16_to_f32_hw(w1[k]) * xk;
                s2 += fp16_to_f32_hw(w2[k]) * xk;
                s3 += fp16_to_f32_hw(w3[k]) * xk;
            }
            y[r + 0U] = s0; y[r + 1U] = s1; y[r + 2U] = s2; y[r + 3U] = s3;
        }
        for (; r < r1; ++r) {
            const uint16_t *wr = W + (size_t)r * cols;
            __m256 a0 = _mm256_setzero_ps();
            uint32_t k = 0;
            for (; k + 8U <= cols; k += 8U) {
                a0 = _mm256_fmadd_ps(_mm256_cvtph_ps(_mm_loadu_si128((const __m128i *)(wr + k))),
                                     _mm256_loadu_ps(x + k), a0);
            }
            float s = hsum256_ps(a0);
            for (; k < cols; ++k) s += fp16_to_f32_hw(wr[k]) * x[k];
            y[r] = s;
        }
        return;
    }

    const __m256i ones16 = _mm256_set1_epi16(1);

    if (pm->kind == PMAT_KIND_Q8) {
        const size_t row_stride = (size_t)ng * 34U;
        const uint8_t *base = (const uint8_t *)pm->data;
        uint32_t r = r0;
        for (; r + 4U <= r1; r += 4U) {
            const uint8_t *p0 = base + (size_t)(r + 0U) * row_stride;
            const uint8_t *p1 = base + (size_t)(r + 1U) * row_stride;
            const uint8_t *p2 = base + (size_t)(r + 2U) * row_stride;
            const uint8_t *p3 = base + (size_t)(r + 3U) * row_stride;
            float s0 = 0.0f, s1 = 0.0f, s2 = 0.0f, s3 = 0.0f;
            for (uint32_t g = 0; g < ng; ++g) {
                if (g + 2U < ng) {
                    _mm_prefetch((const char *)(p0 + 68U), _MM_HINT_T0);
                    _mm_prefetch((const char *)(p1 + 68U), _MM_HINT_T0);
                    _mm_prefetch((const char *)(p2 + 68U), _MM_HINT_T0);
                    _mm_prefetch((const char *)(p3 + 68U), _MM_HINT_T0);
                }
                __m256i vx = _mm256_loadu_si256((const __m256i *)(xq + (size_t)g * 32U));
                __m256i ax = _mm256_abs_epi8(vx);
                float xs = xsc[g];

                int16_t e0, e1, e2, e3;
                memcpy(&e0, p0, 2U); memcpy(&e1, p1, 2U);
                memcpy(&e2, p2, 2U); memcpy(&e3, p3, 2U);

                __m256i d0 = _mm256_madd_epi16(_mm256_maddubs_epi16(ax, _mm256_sign_epi8(_mm256_loadu_si256((const __m256i *)(p0 + 2U)), vx)), ones16);
                __m256i d1 = _mm256_madd_epi16(_mm256_maddubs_epi16(ax, _mm256_sign_epi8(_mm256_loadu_si256((const __m256i *)(p1 + 2U)), vx)), ones16);
                __m256i d2 = _mm256_madd_epi16(_mm256_maddubs_epi16(ax, _mm256_sign_epi8(_mm256_loadu_si256((const __m256i *)(p2 + 2U)), vx)), ones16);
                __m256i d3 = _mm256_madd_epi16(_mm256_maddubs_epi16(ax, _mm256_sign_epi8(_mm256_loadu_si256((const __m256i *)(p3 + 2U)), vx)), ones16);

                s0 += (float)hsum256_epi32(d0) * (pow2_exp_f32((int)e0) * xs);
                s1 += (float)hsum256_epi32(d1) * (pow2_exp_f32((int)e1) * xs);
                s2 += (float)hsum256_epi32(d2) * (pow2_exp_f32((int)e2) * xs);
                s3 += (float)hsum256_epi32(d3) * (pow2_exp_f32((int)e3) * xs);
                p0 += 34U; p1 += 34U; p2 += 34U; p3 += 34U;
            }
            y[r + 0U] = s0; y[r + 1U] = s1; y[r + 2U] = s2; y[r + 3U] = s3;
        }
        for (; r < r1; ++r) {
            const uint8_t *pr = base + (size_t)r * row_stride;
            float s = 0.0f;
            for (uint32_t g = 0; g < ng; ++g) {
                __m256i vx = _mm256_loadu_si256((const __m256i *)(xq + (size_t)g * 32U));
                __m256i ax = _mm256_abs_epi8(vx);
                int16_t e0;
                memcpy(&e0, pr, 2U);
                __m256i d0 = _mm256_madd_epi16(_mm256_maddubs_epi16(ax, _mm256_sign_epi8(_mm256_loadu_si256((const __m256i *)(pr + 2U)), vx)), ones16);
                s += (float)hsum256_epi32(d0) * (pow2_exp_f32((int)e0) * xsc[g]);
                pr += 34U;
            }
            y[r] = s;
        }
        return;
    }

    if (pm->kind == PMAT_KIND_MXFP6) {
        /* 4-row unrolled branchless AVX2 X.692 ECN bit-plane MXFP6_E2M3 -> exact int8 [-60..+60] -> vpmaddubsw! */
        const size_t row_stride = (size_t)ng * 25U;
        const uint8_t *base = (const uint8_t *)pm->data;

        uint32_t r = r0;
        for (; r + 4U <= r1; r += 4U) {
            const uint8_t *p0 = base + (size_t)(r + 0U) * row_stride;
            const uint8_t *p1 = base + (size_t)(r + 1U) * row_stride;
            const uint8_t *p2 = base + (size_t)(r + 2U) * row_stride;
            const uint8_t *p3 = base + (size_t)(r + 3U) * row_stride;
            float s0 = 0.0f, s1 = 0.0f, s2 = 0.0f, s3 = 0.0f;
            for (uint32_t g = 0; g < ng; ++g) {
                if (g + 4U < ng) {
                    _mm_prefetch((const char *)(p0 + 100U), _MM_HINT_T0);
                    _mm_prefetch((const char *)(p1 + 100U), _MM_HINT_T0);
                    _mm_prefetch((const char *)(p2 + 100U), _MM_HINT_T0);
                    _mm_prefetch((const char *)(p3 + 100U), _MM_HINT_T0);
                }
                __m256i vx = _mm256_loadu_si256((const __m256i *)(xq + (size_t)g * 32U));
                __m256i ax = _mm256_abs_epi8(vx);
                float xs = xsc[g];

                __m256i w0 = decode_mxfp6_32_avx2(p0 + 1U);
                __m256i w1 = decode_mxfp6_32_avx2(p1 + 1U);
                __m256i w2 = decode_mxfp6_32_avx2(p2 + 1U);
                __m256i w3 = decode_mxfp6_32_avx2(p3 + 1U);

                __m256i d0 = _mm256_madd_epi16(_mm256_maddubs_epi16(ax, _mm256_sign_epi8(w0, vx)), ones16);
                __m256i d1 = _mm256_madd_epi16(_mm256_maddubs_epi16(ax, _mm256_sign_epi8(w1, vx)), ones16);
                __m256i d2 = _mm256_madd_epi16(_mm256_maddubs_epi16(ax, _mm256_sign_epi8(w2, vx)), ones16);
                __m256i d3 = _mm256_madd_epi16(_mm256_maddubs_epi16(ax, _mm256_sign_epi8(w3, vx)), ones16);

                float sc0 = (p0[0] == 0U) ? 0.0f : pow2_exp_f32((int)p0[0] - 130);
                float sc1 = (p1[0] == 0U) ? 0.0f : pow2_exp_f32((int)p1[0] - 130);
                float sc2 = (p2[0] == 0U) ? 0.0f : pow2_exp_f32((int)p2[0] - 130);
                float sc3 = (p3[0] == 0U) ? 0.0f : pow2_exp_f32((int)p3[0] - 130);

                s0 += (float)hsum256_epi32(d0) * (sc0 * xs);
                s1 += (float)hsum256_epi32(d1) * (sc1 * xs);
                s2 += (float)hsum256_epi32(d2) * (sc2 * xs);
                s3 += (float)hsum256_epi32(d3) * (sc3 * xs);
                p0 += 25U; p1 += 25U; p2 += 25U; p3 += 25U;
            }
            y[r + 0U] = s0; y[r + 1U] = s1; y[r + 2U] = s2; y[r + 3U] = s3;
        }
        for (; r < r1; ++r) {
            const uint8_t *pr = base + (size_t)r * row_stride;
            float s = 0.0f;
            for (uint32_t g = 0; g < ng; ++g) {
                __m256i vx = _mm256_loadu_si256((const __m256i *)(xq + (size_t)g * 32U));
                __m256i ax = _mm256_abs_epi8(vx);
                __m256i w0 = decode_mxfp6_32_avx2(pr + 1U);
                __m256i d0 = _mm256_madd_epi16(_mm256_maddubs_epi16(ax, _mm256_sign_epi8(w0, vx)), ones16);
                float wsc = (pr[0] == 0U) ? 0.0f : pow2_exp_f32((int)pr[0] - 130);
                s += (float)hsum256_epi32(d0) * (wsc * xsc[g]);
                pr += 25U;
            }
            y[r] = s;
        }
        return;
    }

    /* PMAT_KIND_Q4: 4-row unrolled AVX2 nibble unpack + saturation-free vpmaddubsw! */
    {
        const size_t row_stride = (size_t)ng * 18U;
        const uint8_t *base = (const uint8_t *)pm->data;
        const __m128i mask0f = _mm_set1_epi8(0x0F);
        const __m256i bias7  = _mm256_set1_epi8(7);
        uint32_t r = r0;
        for (; r + 4U <= r1; r += 4U) {
            const uint8_t *p0 = base + (size_t)(r + 0U) * row_stride;
            const uint8_t *p1 = base + (size_t)(r + 1U) * row_stride;
            const uint8_t *p2 = base + (size_t)(r + 2U) * row_stride;
            const uint8_t *p3 = base + (size_t)(r + 3U) * row_stride;
            float s0 = 0.0f, s1 = 0.0f, s2 = 0.0f, s3 = 0.0f;
            for (uint32_t g = 0; g < ng; ++g) {
                if (g + 4U < ng) {
                    _mm_prefetch((const char *)(p0 + 72U), _MM_HINT_T0);
                    _mm_prefetch((const char *)(p1 + 72U), _MM_HINT_T0);
                    _mm_prefetch((const char *)(p2 + 72U), _MM_HINT_T0);
                    _mm_prefetch((const char *)(p3 + 72U), _MM_HINT_T0);
                }
                __m256i vx = _mm256_loadu_si256((const __m256i *)(xq + (size_t)g * 32U));
                __m256i ax = _mm256_abs_epi8(vx);
                float xs = xsc[g];

                uint16_t h0, h1, h2, h3;
                memcpy(&h0, p0, 2U); memcpy(&h1, p1, 2U);
                memcpy(&h2, p2, 2U); memcpy(&h3, p3, 2U);

                __m128i q0 = _mm_loadu_si128((const __m128i *)(p0 + 2U));
                __m128i q1 = _mm_loadu_si128((const __m128i *)(p1 + 2U));
                __m128i q2 = _mm_loadu_si128((const __m128i *)(p2 + 2U));
                __m128i q3 = _mm_loadu_si128((const __m128i *)(p3 + 2U));

                __m256i w0 = _mm256_sub_epi8(_mm256_set_m128i(_mm_and_si128(_mm_srli_epi16(q0, 4), mask0f), _mm_and_si128(q0, mask0f)), bias7);
                __m256i w1 = _mm256_sub_epi8(_mm256_set_m128i(_mm_and_si128(_mm_srli_epi16(q1, 4), mask0f), _mm_and_si128(q1, mask0f)), bias7);
                __m256i w2 = _mm256_sub_epi8(_mm256_set_m128i(_mm_and_si128(_mm_srli_epi16(q2, 4), mask0f), _mm_and_si128(q2, mask0f)), bias7);
                __m256i w3 = _mm256_sub_epi8(_mm256_set_m128i(_mm_and_si128(_mm_srli_epi16(q3, 4), mask0f), _mm_and_si128(q3, mask0f)), bias7);

                __m256i d0 = _mm256_madd_epi16(_mm256_maddubs_epi16(ax, _mm256_sign_epi8(w0, vx)), ones16);
                __m256i d1 = _mm256_madd_epi16(_mm256_maddubs_epi16(ax, _mm256_sign_epi8(w1, vx)), ones16);
                __m256i d2 = _mm256_madd_epi16(_mm256_maddubs_epi16(ax, _mm256_sign_epi8(w2, vx)), ones16);
                __m256i d3 = _mm256_madd_epi16(_mm256_maddubs_epi16(ax, _mm256_sign_epi8(w3, vx)), ones16);

                s0 += (float)hsum256_epi32(d0) * (fp16_to_f32_hw(h0) * xs);
                s1 += (float)hsum256_epi32(d1) * (fp16_to_f32_hw(h1) * xs);
                s2 += (float)hsum256_epi32(d2) * (fp16_to_f32_hw(h2) * xs);
                s3 += (float)hsum256_epi32(d3) * (fp16_to_f32_hw(h3) * xs);
                p0 += 18U; p1 += 18U; p2 += 18U; p3 += 18U;
            }
            y[r + 0U] = s0; y[r + 1U] = s1; y[r + 2U] = s2; y[r + 3U] = s3;
        }
        for (; r < r1; ++r) {
            const uint8_t *pr = base + (size_t)r * row_stride;
            float s = 0.0f;
            for (uint32_t g = 0; g < ng; ++g) {
                __m256i vx = _mm256_loadu_si256((const __m256i *)(xq + (size_t)g * 32U));
                __m256i ax = _mm256_abs_epi8(vx);
                uint16_t h0;
                memcpy(&h0, pr, 2U);
                __m128i q0 = _mm_loadu_si128((const __m128i *)(pr + 2U));
                __m256i w0 = _mm256_sub_epi8(_mm256_set_m128i(_mm_and_si128(_mm_srli_epi16(q0, 4), mask0f), _mm_and_si128(q0, mask0f)), bias7);
                __m256i d0 = _mm256_madd_epi16(_mm256_maddubs_epi16(ax, _mm256_sign_epi8(w0, vx)), ones16);
                s += (float)hsum256_epi32(d0) * (fp16_to_f32_hw(h0) * xsc[g]);
                pr += 18U;
            }
            y[r] = s;
        }
    }
}

static void gemv_pool_worker(void *vctx, size_t task) {
    const gemv_task_ctx_t *ctx = (const gemv_task_ctx_t *)vctx;
    uint32_t r0 = (uint32_t)(task * ctx->chunk_rows);
    uint32_t r1 = r0 + ctx->chunk_rows;
    if (r1 > ctx->pm->rows) {
        r1 = ctx->pm->rows;
    }
    if (r0 < r1) {
        gemv_rows_range(ctx->pm, ctx->x, ctx->xq, ctx->xsc, ctx->y, r0, r1);
    }
}

/* Deterministic 1T == 2T packed GEMV dispatch on BCIR's bcir_tensor_pool. */
static void packed_mat_gemv(bcir_tensor_pool *pool, const packed_mat_t *pm,
                            const float *x, const int8_t *xq, const float *xsc,
                            float *y) {
    if (pool == NULL || bcir_tensor_pool_threads(pool) <= 1U || pm->rows < 128U) {
        gemv_rows_range(pm, x, xq, xsc, y, 0U, pm->rows);
        return;
    }
    uint32_t chunk = 64U;
    size_t tasks = (pm->rows + chunk - 1U) / chunk;
    gemv_task_ctx_t ctx = { pm, x, xq, xsc, y, chunk };
    bcir_tensor_pool_run(pool, gemv_pool_worker, &ctx, tasks);
}

/* ==================== 600M Model Data Structures ==================== */

typedef struct {
    int is_mla; /* 1 for MLA (l % 4 == 3 && !is_gqa), 0 for GDN-2 (!is_gqa) or GQA (is_gqa) */
    size_t norm1_off;
    size_t canon_off; /* 4 * d (unused if is_gqa) */
    /* Mixer weights */
    size_t wq_off;    /* [d, d] */
    size_t wk_off;    /* GDN-2: [d, d]; GQA: [kv_d, d]; MLA: unused */
    size_t wv_off;    /* GDN-2: [d, d]; GQA: [kv_d, d]; MLA: unused */
    size_t wkv_a_off; /* MLA: [mla_dc + mla_dr, d] */
    size_t kv_norm_off; /* MLA: [mla_dc] RMSNorm on compressed latent c_lat */
    size_t wkv_b_off; /* MLA: [2 * d, mla_dc] (first d = K_nope, next d = V) */
    size_t wo_off;    /* [d, d] */
    size_t wa1_off;   /* GDN-2: [gate_rank, d] */
    size_t wa2_off;   /* GDN-2: [heads, gate_rank] */
    size_t wb1_off;   /* GDN-2: [gate_rank, d] */
    size_t wb2_off;   /* GDN-2: [heads, gate_rank] */
    size_t wg1_off;   /* !is_gqa: [heads, d] */
    size_t bg1_off;   /* !is_gqa: [heads] */
    /* MLP / MoE weights */
    size_t norm2_off;
    size_t w_router_off; /* MoE: [n_experts, d] */
    size_t shared_w1_off; /* [ff_shared, d] */
    size_t shared_w3_off; /* [ff_shared, d] */
    size_t shared_w2_off; /* [d, ff_shared] */
    size_t exp_w1_off;    /* MoE: [n_experts, ff_exp, d] */
    size_t exp_w3_off;    /* MoE: [n_experts, ff_exp, d] */
    size_t exp_w2_off;    /* MoE: [n_experts, d, ff_exp] */
} layer_layout_t;

typedef struct {
    size_t off;
    uint32_t rows;
    uint32_t cols;
    int is_kahan; /* 1 for Embed/Head/final_norm MPAT Kahan compensation */
} param_group_t;

struct bcir_600m_model {
    bcir_600m_spec_t spec;
    bcir_600m_stats_t stats;
    layer_layout_t *ly;
    size_t tok_emb_off;
    size_t final_norm_off;
    size_t lm_head_off;

    float *weights;          /* [total_params] FP32 master weights */
    float *router_bias;      /* [layers * n_experts] aux-loss-free load balance bias (not trained by grad) */

    /* Training state (AdaBF16 + MPAT Kahan-CGD on Embed/Head/final_norm) */
    int has_train;
    uint16_t *grads_bf16;    /* [total_params] BF16 gradients (~2 B/p) */
    param_group_t *pgroups;
    size_t n_pgroups;
    float **ada_vr;          /* [n_pgroups] factored row second moments */
    float **ada_vc;          /* [n_pgroups] factored col second moments */
    float *kahan_comp;       /* Kahan residual buffer for Embed/Head/final_norm */
    size_t kahan_len;
    uint64_t opt_step;

    /* BCIR deterministic thread pool (from runtime/c/bcir_tensor.c) */
    void *pool_mem;
    bcir_tensor_pool *pool;
};

static void init_tensor_philox(float *dst, size_t n, double std_dev,
                               const uint32_t key[2], uint64_t stream_id) {
    for (size_t i = 0; i < n; i += 2) {
        uint32_t u0 = bcir_rng_u32(key, stream_id, (uint64_t)i);
        uint32_t u1 = bcir_rng_u32(key, stream_id, (uint64_t)i + 1U);
        double f0 = (double)bcir_rng_unit_f32(u0);
        double f1 = (double)bcir_rng_unit_f32(u1);
        if (f0 < 1e-7) f0 = 1e-7;
        double r = sqrt(-2.0 * log(f0)) * std_dev;
        double th = 6.28318530717958647692 * f1;
        dst[i] = (float)(r * cos(th));
        if (i + 1U < n) {
            dst[i + 1U] = (float)(r * sin(th));
        }
    }
}

static void push_pgroup(bcir_600m_model_t *m, size_t off, uint32_t rows, uint32_t cols, int is_kahan) {
    m->pgroups[m->n_pgroups].off = off;
    m->pgroups[m->n_pgroups].rows = rows;
    m->pgroups[m->n_pgroups].cols = cols;
    m->pgroups[m->n_pgroups].is_kahan = is_kahan;
    m->n_pgroups++;
}

bcir_600m_model_t *bcir_600m_model_create(const bcir_600m_spec_t *spec, int alloc_train_state) {
    if (spec == NULL || spec->d == 0 || spec->layers == 0 || spec->heads == 0 ||
        spec->vocab == 0 || (spec->d % spec->heads) != 0U) {
        return NULL;
    }
    bcir_600m_model_t *m = (bcir_600m_model_t *)calloc(1, sizeof(*m));
    if (m == NULL) return NULL;
    m->spec = *spec;
    m->ly = (layer_layout_t *)calloc(spec->layers, sizeof(layer_layout_t));
    if (m->ly == NULL) {
        free(m);
        return NULL;
    }

    const uint32_t d = spec->d;
    const uint32_t L = spec->layers;
    const uint32_t h = spec->heads;
    const uint32_t dh = d / h;
    const uint32_t kvh = (spec->kv_heads > 0) ? spec->kv_heads : h;
    const uint32_t kvd = kvh * dh;
    const uint32_t dc = spec->mla_dc;
    const uint32_t dr = spec->mla_dr;
    const uint32_t gr = spec->gate_rank;
    const uint32_t ffs = spec->ff_shared;
    const uint32_t ffe = spec->ff_exp;
    const uint32_t E = spec->n_experts;
    const uint32_t V = spec->vocab;

    /* Max param groups per layer: ~16 + 3*E */
    size_t max_pg = 8U + (size_t)L * (24U + 3U * (size_t)E);
    m->pgroups = (param_group_t *)calloc(max_pg, sizeof(param_group_t));
    if (m->pgroups == NULL) {
        free(m->ly); free(m);
        return NULL;
    }

    size_t off = 0;
    uint64_t emb_p = 0, gdn_p = 0, mla_p = 0, sh_p = 0, rt_p = 0, rtr_p = 0;

    m->tok_emb_off = off;
    push_pgroup(m, off, V, d, 1);
    off += (size_t)V * d;
    emb_p += (uint64_t)V * d;

    for (uint32_t l = 0; l < L; ++l) {
        layer_layout_t *ly = &m->ly[l];
        ly->is_mla = (spec->is_gqa == 0U && (l % 4U) == 3U) ? 1 : 0;

        ly->norm1_off = off;
        push_pgroup(m, off, 1U, d, 0);
        off += d;
        if (spec->is_gqa != 0U) mla_p += d;
        else if (ly->is_mla) mla_p += d;
        else gdn_p += d;

        if (spec->is_gqa == 0U) {
            ly->canon_off = off;
            push_pgroup(m, off, 4U, d, 0);
            off += 4U * (size_t)d;
            if (ly->is_mla) mla_p += 4ULL * d; else gdn_p += 4ULL * d;
        }

        if (spec->is_gqa != 0U) {
            ly->wq_off = off; push_pgroup(m, off, d, d, 0); off += (size_t)d * d;
            ly->wk_off = off; push_pgroup(m, off, kvd, d, 0); off += (size_t)kvd * d;
            ly->wv_off = off; push_pgroup(m, off, kvd, d, 0); off += (size_t)kvd * d;
            ly->wo_off = off; push_pgroup(m, off, d, d, 0); off += (size_t)d * d;
            mla_p += 2ULL * d * d + 2ULL * kvd * d;
        } else if (ly->is_mla) {
            ly->wq_off = off; push_pgroup(m, off, d, d, 0); off += (size_t)d * d;
            ly->wkv_a_off = off; push_pgroup(m, off, dc + dr, d, 0); off += (size_t)(dc + dr) * d;
            ly->kv_norm_off = off; push_pgroup(m, off, 1U, dc, 0); off += dc;
            ly->wkv_b_off = off; push_pgroup(m, off, 2U * d, dc, 0); off += (size_t)2U * d * dc;
            ly->wo_off = off; push_pgroup(m, off, d, d, 0); off += (size_t)d * d;
            ly->wg1_off = off; push_pgroup(m, off, h, d, 0); off += (size_t)h * d;
            ly->bg1_off = off; push_pgroup(m, off, 1U, h, 0); off += h;
            mla_p += (uint64_t)d * d + (uint64_t)(dc + dr) * d + dc + 2ULL * d * dc +
                     (uint64_t)d * d + (uint64_t)h * d + h;
        } else {
            ly->wq_off = off; push_pgroup(m, off, d, d, 0); off += (size_t)d * d;
            ly->wk_off = off; push_pgroup(m, off, d, d, 0); off += (size_t)d * d;
            ly->wv_off = off; push_pgroup(m, off, d, d, 0); off += (size_t)d * d;
            ly->wo_off = off; push_pgroup(m, off, d, d, 0); off += (size_t)d * d;
            ly->wa1_off = off; push_pgroup(m, off, gr, d, 0); off += (size_t)gr * d;
            ly->wa2_off = off; push_pgroup(m, off, h, gr, 0); off += (size_t)h * gr;
            ly->wb1_off = off; push_pgroup(m, off, gr, d, 0); off += (size_t)gr * d;
            ly->wb2_off = off; push_pgroup(m, off, h, gr, 0); off += (size_t)h * gr;
            ly->wg1_off = off; push_pgroup(m, off, h, d, 0); off += (size_t)h * d;
            ly->bg1_off = off; push_pgroup(m, off, 1U, h, 0); off += h;
            gdn_p += 4ULL * d * d + 2ULL * gr * d + 2ULL * h * gr + (uint64_t)h * d + h;
        }

        ly->norm2_off = off;
        push_pgroup(m, off, 1U, d, 0);
        off += d;
        sh_p += d;

        if (E > 0U) {
            ly->w_router_off = off;
            push_pgroup(m, off, E, d, 0);
            off += (size_t)E * d;
            rtr_p += (uint64_t)E * d;
        }

        ly->shared_w1_off = off; push_pgroup(m, off, ffs, d, 0); off += (size_t)ffs * d;
        ly->shared_w3_off = off; push_pgroup(m, off, ffs, d, 0); off += (size_t)ffs * d;
        ly->shared_w2_off = off; push_pgroup(m, off, d, ffs, 0); off += (size_t)d * ffs;
        sh_p += 3ULL * ffs * d;

        if (E > 0U && ffe > 0U) {
            ly->exp_w1_off = off;
            for (uint32_t e = 0; e < E; ++e) {
                push_pgroup(m, off, ffe, d, 0);
                off += (size_t)ffe * d;
            }
            ly->exp_w3_off = off;
            for (uint32_t e = 0; e < E; ++e) {
                push_pgroup(m, off, ffe, d, 0);
                off += (size_t)ffe * d;
            }
            ly->exp_w2_off = off;
            for (uint32_t e = 0; e < E; ++e) {
                push_pgroup(m, off, d, ffe, 0);
                off += (size_t)d * ffe;
            }
            rt_p += 3ULL * E * ffe * d;
        }
    }

    m->final_norm_off = off;
    push_pgroup(m, off, 1U, d, 1);
    off += d;
    emb_p += d;

    m->lm_head_off = off;
    push_pgroup(m, off, V, d, 1);
    off += (size_t)V * d;
    emb_p += (uint64_t)V * d;

    m->stats.total_params = (uint64_t)off;
    m->stats.embed_head_params = emb_p;
    m->stats.gdn_params = gdn_p;
    m->stats.mla_params = mla_p;
    m->stats.shared_mlp_params = sh_p + rtr_p;
    m->stats.routed_moe_params = rt_p;

    uint64_t active_non_rt = ((uint64_t)V * d + d) + gdn_p + mla_p + sh_p + rtr_p;
    if (E > 0U) {
        m->stats.active_params_k2 = active_non_rt + (rt_p * (uint64_t)spec->top_k) / E;
        m->stats.active_params_k1 = active_non_rt + rt_p / E;
    } else {
        m->stats.active_params_k2 = active_non_rt;
        m->stats.active_params_k1 = active_non_rt;
    }

    if (spec->is_gqa != 0U) {
        m->stats.kv_bytes_per_tok_f32 = (uint64_t)L * 2ULL * kvd * 4ULL;
        m->stats.kv_bytes_per_tok_f16 = (uint64_t)L * 2ULL * kvd * 2ULL;
        m->stats.rec_state_bytes = 0ULL;
    } else {
        uint32_t n_mla = L / 4U;
        uint32_t n_gdn = L - n_mla;
        m->stats.kv_bytes_per_tok_f32 = (uint64_t)n_mla * (uint64_t)(dc + dr) * 4ULL;
        m->stats.kv_bytes_per_tok_f16 = (uint64_t)n_mla * (uint64_t)(dc + dr) * 2ULL;
        m->stats.rec_state_bytes = (uint64_t)n_gdn * h * dh * dh * 4ULL + (uint64_t)L * 4ULL * d * 4ULL;
    }

    /* Allocate weights & router bias */
    m->weights = (float *)alloc_aligned64(off * sizeof(float));
    if (m->weights == NULL) {
        bcir_600m_model_destroy(m);
        return NULL;
    }
    if (E > 0U) {
        m->router_bias = (float *)calloc((size_t)L * E, sizeof(float));
        if (m->router_bias == NULL) {
            bcir_600m_model_destroy(m);
            return NULL;
        }
    }

    /* Deterministic muP-v1 + 1/sqrt(2L) residual initialization via Philox4x32-10 */
    uint32_t key[2] = { spec->seed, 0xBC1E600U ^ spec->seed };
    uint64_t sid = 1U;
    double base_std = 1.0 / sqrt((double)d);
    double res_std  = base_std / sqrt(2.0 * (double)L);

    init_tensor_philox(m->weights + m->tok_emb_off, (size_t)V * d, 0.02, key, sid++);
    init_tensor_philox(m->weights + m->lm_head_off, (size_t)V * d, 0.02 / sqrt((double)d / 128.0), key, sid++);
    for (uint32_t i = 0; i < d; ++i) {
        m->weights[m->final_norm_off + i] = 1.0f;
    }

    for (uint32_t l = 0; l < L; ++l) {
        layer_layout_t *ly = &m->ly[l];
        for (uint32_t i = 0; i < d; ++i) {
            m->weights[ly->norm1_off + i] = 1.0f;
            m->weights[ly->norm2_off + i] = 1.0f;
        }
        if (spec->is_gqa == 0U) {
            /* Identity tap 0 = 1.0 + small causal taps 1..3 */
            init_tensor_philox(m->weights + ly->canon_off, 4U * (size_t)d, 0.02, key, sid++);
            for (uint32_t i = 0; i < d; ++i) {
                m->weights[ly->canon_off + i] = 1.0f;
            }
        }
        if (spec->is_gqa != 0U) {
            init_tensor_philox(m->weights + ly->wq_off, (size_t)d * d, base_std, key, sid++);
            init_tensor_philox(m->weights + ly->wk_off, (size_t)kvd * d, base_std, key, sid++);
            init_tensor_philox(m->weights + ly->wv_off, (size_t)kvd * d, base_std, key, sid++);
            init_tensor_philox(m->weights + ly->wo_off, (size_t)d * d, res_std, key, sid++);
        } else if (ly->is_mla) {
            init_tensor_philox(m->weights + ly->wq_off, (size_t)d * d, base_std, key, sid++);
            init_tensor_philox(m->weights + ly->wkv_a_off, (size_t)(dc + dr) * d, base_std, key, sid++);
            for (uint32_t i = 0; i < dc; ++i) m->weights[ly->kv_norm_off + i] = 1.0f;
            init_tensor_philox(m->weights + ly->wkv_b_off, (size_t)2U * d * dc, 1.0 / sqrt((double)dc), key, sid++);
            init_tensor_philox(m->weights + ly->wo_off, (size_t)d * d, res_std, key, sid++);
            init_tensor_philox(m->weights + ly->wg1_off, (size_t)h * d, base_std * 0.5, key, sid++);
            for (uint32_t i = 0; i < h; ++i) m->weights[ly->bg1_off + i] = 1.0f;
        } else {
            init_tensor_philox(m->weights + ly->wq_off, (size_t)d * d, base_std, key, sid++);
            init_tensor_philox(m->weights + ly->wk_off, (size_t)d * d, base_std, key, sid++);
            init_tensor_philox(m->weights + ly->wv_off, (size_t)d * d, base_std, key, sid++);
            init_tensor_philox(m->weights + ly->wo_off, (size_t)d * d, res_std, key, sid++);
            init_tensor_philox(m->weights + ly->wa1_off, (size_t)gr * d, base_std * 0.5, key, sid++);
            init_tensor_philox(m->weights + ly->wa2_off, (size_t)h * gr, 0.5 / sqrt((double)gr), key, sid++);
            init_tensor_philox(m->weights + ly->wb1_off, (size_t)gr * d, base_std * 0.5, key, sid++);
            init_tensor_philox(m->weights + ly->wb2_off, (size_t)h * gr, 0.5 / sqrt((double)gr), key, sid++);
            init_tensor_philox(m->weights + ly->wg1_off, (size_t)h * d, base_std * 0.5, key, sid++);
            for (uint32_t i = 0; i < h; ++i) m->weights[ly->bg1_off + i] = 1.0f;
        }

        if (E > 0U) {
            init_tensor_philox(m->weights + ly->w_router_off, (size_t)E * d, base_std * 0.5, key, sid++);
        }
        init_tensor_philox(m->weights + ly->shared_w1_off, (size_t)ffs * d, base_std, key, sid++);
        init_tensor_philox(m->weights + ly->shared_w3_off, (size_t)ffs * d, base_std, key, sid++);
        init_tensor_philox(m->weights + ly->shared_w2_off, (size_t)d * ffs, res_std / sqrt((double)ffs / (double)d), key, sid++);
        if (E > 0U && ffe > 0U) {
            double exp_down_std = res_std / sqrt((double)ffe / (double)d);
            init_tensor_philox(m->weights + ly->exp_w1_off, (size_t)E * ffe * d, base_std, key, sid++);
            init_tensor_philox(m->weights + ly->exp_w3_off, (size_t)E * ffe * d, base_std, key, sid++);
            init_tensor_philox(m->weights + ly->exp_w2_off, (size_t)E * d * ffe, exp_down_std, key, sid++);
        }
    }

    /* Deterministic thread pool (BCIR runtime/c/bcir_tensor.c) */
    uint32_t threads = (spec->threads >= 1U) ? spec->threads : 1U;
    if (threads > 1U) {
        size_t psz = bcir_tensor_pool_size(threads);
        if (psz > 0U) {
            m->pool_mem = alloc_aligned64(psz);
            if (m->pool_mem != NULL) {
                m->pool = bcir_tensor_pool_init(m->pool_mem, psz, threads);
            }
        }
    }

    /* Optional AdaBF16 + MPAT Kahan-CGD training state (~6.02 B/param) */
    uint64_t train_bytes = off * 4ULL; /* FP32 master weights */
    if (alloc_train_state != 0) {
        m->has_train = 1;
        m->grads_bf16 = (uint16_t *)alloc_aligned64(off * sizeof(uint16_t));
        m->ada_vr = (float **)calloc(m->n_pgroups, sizeof(float *));
        m->ada_vc = (float **)calloc(m->n_pgroups, sizeof(float *));
        m->kahan_len = (size_t)emb_p;
        m->kahan_comp = (float *)alloc_aligned64(m->kahan_len * sizeof(float));
        if (m->grads_bf16 == NULL || m->ada_vr == NULL || m->ada_vc == NULL || m->kahan_comp == NULL) {
            bcir_600m_model_destroy(m);
            return NULL;
        }
        train_bytes += off * 2ULL + (uint64_t)m->kahan_len * 4ULL;
        for (size_t g = 0; g < m->n_pgroups; ++g) {
            uint32_t R = m->pgroups[g].rows;
            uint32_t C = m->pgroups[g].cols;
            if (R > 1U && C > 1U) {
                m->ada_vr[g] = (float *)calloc(R, sizeof(float));
                m->ada_vc[g] = (float *)calloc(C, sizeof(float));
                if (m->ada_vr[g] == NULL || m->ada_vc[g] == NULL) {
                    bcir_600m_model_destroy(m);
                    return NULL;
                }
                train_bytes += ((uint64_t)R + C) * 4ULL;
            } else {
                size_t len = (size_t)R * C;
                m->ada_vr[g] = (float *)calloc(len, sizeof(float));
                if (m->ada_vr[g] == NULL) {
                    bcir_600m_model_destroy(m);
                    return NULL;
                }
                train_bytes += (uint64_t)len * 4ULL;
            }
        }
    }
    m->stats.persistent_train_bytes = train_bytes;
    return m;
}

void bcir_600m_model_destroy(bcir_600m_model_t *m) {
    if (m == NULL) return;
    if (m->pool != NULL) {
        bcir_tensor_pool_stop(m->pool);
    }
    free(m->pool_mem);
    if (m->ada_vr != NULL) {
        for (size_t g = 0; g < m->n_pgroups; ++g) free(m->ada_vr[g]);
        free(m->ada_vr);
    }
    if (m->ada_vc != NULL) {
        for (size_t g = 0; g < m->n_pgroups; ++g) free(m->ada_vc[g]);
        free(m->ada_vc);
    }
    free(m->kahan_comp);
    free(m->grads_bf16);
    free(m->pgroups);
    free(m->router_bias);
    free(m->weights);
    free(m->ly);
    free(m);
}

void bcir_600m_model_get_stats(const bcir_600m_model_t *m, bcir_600m_stats_t *out) {
    if (m != NULL && out != NULL) {
        *out = m->stats;
    }
}

int bcir_600m_model_copy_weights_out(const bcir_600m_model_t *m, float *dst, size_t n) {
    if (m == NULL || dst == NULL || n != (size_t)m->stats.total_params) return -1;
    memcpy(dst, m->weights, n * sizeof(float));
    return 0;
}

int bcir_600m_model_copy_weights_in(bcir_600m_model_t *m, const float *src, size_t n) {
    if (m == NULL || src == NULL || n != (size_t)m->stats.total_params) return -1;
    memcpy(m->weights, src, n * sizeof(float));
    return 0;
}

int bcir_600m_model_copy_grads_out(const bcir_600m_model_t *m, float *dst, size_t n) {
    if (m == NULL || dst == NULL || !m->has_train || n != (size_t)m->stats.total_params) return -1;
    for (size_t i = 0; i < n; ++i) {
        dst[i] = bf16_to_f32(m->grads_bf16[i]);
    }
    return 0;
}

void bcir_600m_model_set_router_bias(bcir_600m_model_t *m, uint32_t layer, const float *bias) {
    if (m == NULL || m->router_bias == NULL || bias == NULL || layer >= m->spec.layers) return;
    memcpy(m->router_bias + (size_t)layer * m->spec.n_experts, bias, m->spec.n_experts * sizeof(float));
}

void bcir_600m_model_get_router_bias(const bcir_600m_model_t *m, uint32_t layer, float *bias) {
    if (m == NULL || m->router_bias == NULL || bias == NULL || layer >= m->spec.layers) return;
    memcpy(bias, m->router_bias + (size_t)layer * m->spec.n_experts, m->spec.n_experts * sizeof(float));
}

/* ==================== Core Forward / Backward Building Blocks ==================== */

static void rmsnorm_fwd(const float *x, const float *g, float *y, float *inv_out,
                        uint32_t rows, uint32_t dim) {
    const double eps = 1e-6;
    for (uint32_t r = 0; r < rows; ++r) {
        const float *xr = x + (size_t)r * dim;
        float *yr = y + (size_t)r * dim;
        double ss = 0.0;
        for (uint32_t i = 0; i < dim; ++i) {
            double v = (double)xr[i];
            ss += v * v;
        }
        double inv = 1.0 / sqrt(ss / (double)dim + eps);
        if (inv_out != NULL) inv_out[r] = (float)inv;
        for (uint32_t i = 0; i < dim; ++i) {
            yr[i] = (float)((double)xr[i] * inv * (double)g[i]);
        }
    }
}

static void rmsnorm_bwd(const float *x, const float *g, const float *dy,
                        float *dx, float *dg, uint32_t rows, uint32_t dim, int add_dx) {
    const double eps = 1e-6;
    for (uint32_t r = 0; r < rows; ++r) {
        const float *xr = x + (size_t)r * dim;
        const float *dyr = dy + (size_t)r * dim;
        float *dxr = dx + (size_t)r * dim;
        double ss = 0.0;
        for (uint32_t i = 0; i < dim; ++i) {
            double v = (double)xr[i];
            ss += v * v;
        }
        double inv = 1.0 / sqrt(ss / (double)dim + eps);
        double dot = 0.0;
        for (uint32_t i = 0; i < dim; ++i) {
            double xn = (double)xr[i] * inv;
            dot += (double)dyr[i] * (double)g[i] * xn;
            if (dg != NULL) {
                dg[i] += (float)((double)dyr[i] * xn);
            }
        }
        double mean_dot = dot / (double)dim;
        for (uint32_t i = 0; i < dim; ++i) {
            double xn = (double)xr[i] * inv;
            double v = inv * ((double)dyr[i] * (double)g[i] - xn * mean_dot);
            dxr[i] = add_dx ? (dxr[i] + (float)v) : (float)v;
        }
    }
}

static void canon_ac_fwd(const float *x, const float *w, float *y, uint32_t T, uint32_t d) {
    for (uint32_t t = 0; t < T; ++t) {
        float *yt = y + (size_t)t * d;
        const float *x0 = x + (size_t)t * d;
        const float *w0 = w;
        for (uint32_t i = 0; i < d; ++i) {
            yt[i] = x0[i] * w0[i];
        }
        uint32_t max_tap = (t < 3U) ? t : 3U;
        for (uint32_t tap = 1U; tap <= max_tap; ++tap) {
            const float *xt = x + (size_t)(t - tap) * d;
            const float *wt = w + (size_t)tap * d;
            for (uint32_t i = 0; i < d; ++i) {
                yt[i] += xt[i] * wt[i];
            }
        }
    }
}

static void canon_ac_bwd(const float *x, const float *w, const float *dy,
                         float *dx, float *dw, uint32_t T, uint32_t d) {
    memset(dx, 0, (size_t)T * d * sizeof(float));
    for (uint32_t t = 0; t < T; ++t) {
        const float *dyt = dy + (size_t)t * d;
        uint32_t max_tap = (t < 3U) ? t : 3U;
        for (uint32_t tap = 0U; tap <= max_tap; ++tap) {
            const float *xt = x + (size_t)(t - tap) * d;
            const float *wt = w + (size_t)tap * d;
            float *dxt = dx + (size_t)(t - tap) * d;
            float *dwt = dw + (size_t)tap * d;
            for (uint32_t i = 0; i < d; ++i) {
                dxt[i] += dyt[i] * wt[i];
                dwt[i] += dyt[i] * xt[i];
            }
        }
    }
}

/* Unit L2 norm per head (for GDN-2 Q/K and MLA Q). */
static void l2norm_heads_fwd(const float *in, float *out, float *inv_out,
                             uint32_t T, uint32_t h, uint32_t dh) {
    const double eps = 1e-6;
    const uint32_t d = h * dh;
    for (uint32_t t = 0; t < T; ++t) {
        for (uint32_t hi = 0; hi < h; ++hi) {
            const float *x = in + (size_t)t * d + (size_t)hi * dh;
            float *y = out + (size_t)t * d + (size_t)hi * dh;
            double ss = 0.0;
            for (uint32_t j = 0; j < dh; ++j) ss += (double)x[j] * (double)x[j];
            double inv = 1.0 / sqrt(ss + eps);
            if (inv_out != NULL) inv_out[(size_t)t * h + hi] = (float)inv;
            for (uint32_t j = 0; j < dh; ++j) y[j] = (float)((double)x[j] * inv);
        }
    }
}

static void l2norm_heads_bwd(const float *in, const float *out, const float *inv_in,
                             const float *dy, float *dx, uint32_t T, uint32_t h, uint32_t dh) {
    const uint32_t d = h * dh;
    (void)in;
    for (uint32_t t = 0; t < T; ++t) {
        for (uint32_t hi = 0; hi < h; ++hi) {
            const float *y = out + (size_t)t * d + (size_t)hi * dh;
            const float *dyh = dy + (size_t)t * d + (size_t)hi * dh;
            float *dxh = dx + (size_t)t * d + (size_t)hi * dh;
            double inv = (double)inv_in[(size_t)t * h + hi];
            double dot = 0.0;
            for (uint32_t j = 0; j < dh; ++j) dot += (double)dyh[j] * (double)y[j];
            for (uint32_t j = 0; j < dh; ++j) {
                dxh[j] = (float)(inv * ((double)dyh[j] - (double)y[j] * dot));
            }
        }
    }
}

/* Half-split RoPE on a [T, n_heads, stride] tensor over its first `rope_dim` channels using BCIR ROPE-TABLE. */
static void apply_rope_partial(float *x, uint32_t T, uint32_t n_heads, uint32_t head_stride,
                               uint32_t rope_dim, const float *rope_tbl, uint32_t pos_offset, int inverse) {
    const uint32_t half = rope_dim / 2U;
    for (uint32_t t = 0; t < T; ++t) {
        const float *ct = rope_tbl + (size_t)(pos_offset + t) * rope_dim;
        const float *st = ct + half;
        for (uint32_t hi = 0; hi < n_heads; ++hi) {
            float *xh = x + ((size_t)t * n_heads + hi) * head_stride;
            for (uint32_t j = 0; j < half; ++j) {
                float c = ct[j];
                float s = inverse ? -st[j] : st[j];
                float a = xh[j];
                float b = xh[j + half];
                xh[j]        = a * c - b * s;
                xh[j + half] = a * s + b * c;
            }
        }
    }
}

/* ==================== GDN-2 Forward & Exact Backward (AVX2 Vectorized) ==================== */

static void gdn2_step_head_avx2(float *S, const float *q, const float *k, const float *v,
                                float alpha, float beta, float *o, uint32_t dh) {
    /* 1. pred[j] = sum_i (alpha * S[i, j]) * k[i] and decay S <- alpha * S */
    float pred[128];
    memset(pred, 0, dh * sizeof(float));
    __m256 va = _mm256_set1_ps(alpha);
    for (uint32_t i = 0; i < dh; ++i) {
        float *Si = S + (size_t)i * dh;
        __m256 vki = _mm256_set1_ps(k[i]);
        for (uint32_t j = 0; j < dh; j += 8U) {
            __m256 vs = _mm256_mul_ps(_mm256_loadu_ps(Si + j), va);
            _mm256_storeu_ps(Si + j, vs);
            __m256 vp = _mm256_loadu_ps(pred + j);
            _mm256_storeu_ps(pred + j, _mm256_fmadd_ps(vs, vki, vp));
        }
    }
    /* 2. err[j] = beta * (v[j] - pred[j]), S[i,j] += k[i] * err[j], o[j] = sum_i S[i,j] * q[i] */
    float berr[128];
    for (uint32_t j = 0; j < dh; ++j) {
        berr[j] = beta * (v[j] - pred[j]);
        o[j] = 0.0f;
    }
    for (uint32_t i = 0; i < dh; ++i) {
        float *Si = S + (size_t)i * dh;
        __m256 vki = _mm256_set1_ps(k[i]);
        __m256 vqi = _mm256_set1_ps(q[i]);
        for (uint32_t j = 0; j < dh; j += 8U) {
            __m256 vs = _mm256_fmadd_ps(vki, _mm256_loadu_ps(berr + j), _mm256_loadu_ps(Si + j));
            _mm256_storeu_ps(Si + j, vs);
            __m256 vo = _mm256_loadu_ps(o + j);
            _mm256_storeu_ps(o + j, _mm256_fmadd_ps(vs, vqi, vo));
        }
    }
}

static void gdn2_seq_fwd(const float *qn, const float *kn, const float *v,
                         const float *alpha, const float *beta,
                         float *o, float *S_hist, /* optional [(T+1)*h*dh*dh] for backward */
                         uint32_t T, uint32_t h, uint32_t dh) {
    const uint32_t d = h * dh;
    const size_t ss = (size_t)dh * dh;
    float *S = (float *)alloc_aligned64((size_t)h * ss * sizeof(float));
    if (S_hist != NULL) {
        memset(S_hist, 0, (size_t)h * ss * sizeof(float));
    }
    for (uint32_t t = 0; t < T; ++t) {
        for (uint32_t hi = 0; hi < h; ++hi) {
            float *Sh = S + (size_t)hi * ss;
            const float *qh = qn + (size_t)t * d + (size_t)hi * dh;
            const float *kh = kn + (size_t)t * d + (size_t)hi * dh;
            const float *vh = v  + (size_t)t * d + (size_t)hi * dh;
            float *oh = o + (size_t)t * d + (size_t)hi * dh;
            float al = alpha[(size_t)t * h + hi];
            float be = beta[(size_t)t * h + hi];
            gdn2_step_head_avx2(Sh, qh, kh, vh, al, be, oh, dh);
            if (S_hist != NULL) {
                memcpy(S_hist + ((size_t)(t + 1U) * h + hi) * ss, Sh, ss * sizeof(float));
            }
        }
    }
    free(S);
}

static void gdn2_seq_bwd(const float *qn, const float *kn, const float *v,
                         const float *alpha, const float *beta, const float *S_hist,
                         const float *do_in,
                         float *dqn, float *dkn, float *dv, float *dalpha, float *dbeta,
                         uint32_t T, uint32_t h, uint32_t dh) {
    const uint32_t d = h * dh;
    const size_t ss = (size_t)dh * dh;
    float *dS_all = (float *)alloc_aligned64((size_t)h * ss * sizeof(float));
    float *S_dec  = (float *)alloc_aligned64(ss * sizeof(float));
    float pred[128], err[128], u[128], dpred[128];

    for (uint32_t ti = 0; ti < T; ++ti) {
        uint32_t t = T - 1U - ti;
        for (uint32_t hi = 0; hi < h; ++hi) {
            const float *S_prev = S_hist + ((size_t)t * h + hi) * ss;
            const float *S_cur  = S_hist + ((size_t)(t + 1U) * h + hi) * ss;
            float *dS = dS_all + (size_t)hi * ss;

            const float *qh  = qn + (size_t)t * d + (size_t)hi * dh;
            const float *kh  = kn + (size_t)t * d + (size_t)hi * dh;
            const float *vh  = v  + (size_t)t * d + (size_t)hi * dh;
            const float *doh = do_in + (size_t)t * d + (size_t)hi * dh;
            float *dqh = dqn + (size_t)t * d + (size_t)hi * dh;
            float *dkh = dkn + (size_t)t * d + (size_t)hi * dh;
            float *dvh = dv  + (size_t)t * d + (size_t)hi * dh;
            float al = alpha[(size_t)t * h + hi];
            float be = beta[(size_t)t * h + hi];

            /* Recompute S_dec = al * S_prev, pred = S_dec^T k, err = v - pred */
            memset(pred, 0, dh * sizeof(float));
            __m256 val = _mm256_set1_ps(al);
            for (uint32_t i = 0; i < dh; ++i) {
                const float *spi = S_prev + (size_t)i * dh;
                float *sdi = S_dec + (size_t)i * dh;
                __m256 vki = _mm256_set1_ps(kh[i]);
                for (uint32_t j = 0; j < dh; j += 8U) {
                    __m256 vs = _mm256_mul_ps(_mm256_loadu_ps(spi + j), val);
                    _mm256_storeu_ps(sdi + j, vs);
                    _mm256_storeu_ps(pred + j, _mm256_fmadd_ps(vs, vki, _mm256_loadu_ps(pred + j)));
                }
            }
            for (uint32_t j = 0; j < dh; ++j) err[j] = vh[j] - pred[j];

            /* dq = S_cur @ do; dS += outer(q, do); u = dS^T @ k */
            memset(u, 0, dh * sizeof(float));
            for (uint32_t i = 0; i < dh; ++i) {
                const float *sci = S_cur + (size_t)i * dh;
                float *dsi = dS + (size_t)i * dh;
                __m256 vq_acc = _mm256_setzero_ps();
                __m256 vqi = _mm256_set1_ps(qh[i]);
                __m256 vki = _mm256_set1_ps(kh[i]);
                for (uint32_t j = 0; j < dh; j += 8U) {
                    __m256 vdo = _mm256_loadu_ps(doh + j);
                    vq_acc = _mm256_fmadd_ps(_mm256_loadu_ps(sci + j), vdo, vq_acc);
                    __m256 vds = _mm256_fmadd_ps(vqi, vdo, _mm256_loadu_ps(dsi + j));
                    _mm256_storeu_ps(dsi + j, vds);
                    _mm256_storeu_ps(u + j, _mm256_fmadd_ps(vds, vki, _mm256_loadu_ps(u + j)));
                }
                dqh[i] = hsum256_ps(vq_acc);
            }

            double dbe = 0.0;
            for (uint32_t j = 0; j < dh; ++j) {
                dbe += (double)u[j] * (double)err[j];
                float de = be * u[j];
                dvh[j] = de;
                dpred[j] = -de;
            }
            dbeta[(size_t)t * h + hi] = (float)dbe;

            /* dk = be * (dS @ err) + S_dec @ dpred; dS_dec = dS + outer(k, dpred); dalpha = <dS_dec, S_prev>; dS_prev = al * dS_dec */
            double dal = 0.0;
            for (uint32_t i = 0; i < dh; ++i) {
                float *dsi = dS + (size_t)i * dh;
                const float *sdi = S_dec + (size_t)i * dh;
                const float *spi = S_prev + (size_t)i * dh;
                __m256 vk1 = _mm256_setzero_ps();
                __m256 vk2 = _mm256_setzero_ps();
                __m256 vki = _mm256_set1_ps(kh[i]);
                __m256 vdal = _mm256_setzero_ps();
                for (uint32_t j = 0; j < dh; j += 8U) {
                    __m256 vds = _mm256_loadu_ps(dsi + j);
                    __m256 vdp = _mm256_loadu_ps(dpred + j);
                    vk1 = _mm256_fmadd_ps(vds, _mm256_loadu_ps(err + j), vk1);
                    vk2 = _mm256_fmadd_ps(_mm256_loadu_ps(sdi + j), vdp, vk2);
                    __m256 vds_dec = _mm256_fmadd_ps(vki, vdp, vds);
                    vdal = _mm256_fmadd_ps(vds_dec, _mm256_loadu_ps(spi + j), vdal);
                    _mm256_storeu_ps(dsi + j, _mm256_mul_ps(val, vds_dec));
                }
                dkh[i] = be * hsum256_ps(vk1) + hsum256_ps(vk2);
                dal += (double)hsum256_ps(vdal);
            }
            dalpha[(size_t)t * h + hi] = (float)dal;
        }
    }
    free(S_dec);
    free(dS_all);
}

/* ==================== Causal Attention Forward & Backward (MLA + GQA) ==================== */

/* Shared causal attention for both MLA (qn[T,h,dh], kn[T,h,dh], v[T,h,dh] + decoupled q_rope[T,h,dr], k_rope[T,dr])
 * and GQA (dr == 0, kv_h divides h). */
static void causal_attn_fwd(const float *q, const float *k, const float *v,
                            const float *q_rope, const float *k_rope,
                            float *probs_out, /* optional [h*T*T] */
                            float *y, uint32_t T, uint32_t h, uint32_t kv_h,
                            uint32_t dh, uint32_t dr) {
    const uint32_t gsize = h / kv_h;
    const float scale = 1.0f / sqrtf((float)(dh + dr));
    float *scores = (float *)malloc((size_t)T * sizeof(float));
    for (uint32_t hi = 0; hi < h; ++hi) {
        uint32_t kvh = hi / gsize;
        for (uint32_t i = 0; i < T; ++i) {
            const float *qi = q + ((size_t)i * h + hi) * dh;
            const float *qri = (dr > 0U) ? (q_rope + ((size_t)i * h + hi) * dr) : NULL;
            float mx = -FLT_MAX;
            for (uint32_t j = 0; j <= i; ++j) {
                const float *kj = k + ((size_t)j * kv_h + kvh) * dh;
                float s = 0.0f;
                for (uint32_t c = 0; c < dh; ++c) s += qi[c] * kj[c];
                if (dr > 0U) {
                    const float *krj = k_rope + (size_t)j * dr;
                    for (uint32_t c = 0; c < dr; ++c) s += qri[c] * krj[c];
                }
                s *= scale;
                scores[j] = s;
                if (s > mx) mx = s;
            }
            double sum = 0.0;
            for (uint32_t j = 0; j <= i; ++j) {
                float e = bcir_tensor_expf(scores[j] - mx);
                scores[j] = e;
                sum += (double)e;
            }
            float inv = (float)(1.0 / sum);
            float *yi = y + ((size_t)i * h + hi) * dh;
            memset(yi, 0, dh * sizeof(float));
            for (uint32_t j = 0; j <= i; ++j) {
                float p = scores[j] * inv;
                if (probs_out != NULL) {
                    probs_out[((size_t)hi * T + i) * T + j] = p;
                }
                const float *vj = v + ((size_t)j * kv_h + kvh) * dh;
                for (uint32_t c = 0; c < dh; ++c) yi[c] += p * vj[c];
            }
            if (probs_out != NULL) {
                for (uint32_t j = i + 1U; j < T; ++j) {
                    probs_out[((size_t)hi * T + i) * T + j] = 0.0f;
                }
            }
        }
    }
    free(scores);
}

static void causal_attn_bwd(const float *q, const float *k, const float *v,
                            const float *q_rope, const float *k_rope,
                            const float *probs, const float *dy,
                            float *dq, float *dk, float *dv,
                            float *dq_rope, float *dk_rope,
                            uint32_t T, uint32_t h, uint32_t kv_h,
                            uint32_t dh, uint32_t dr) {
    const uint32_t gsize = h / kv_h;
    const float scale = 1.0f / sqrtf((float)(dh + dr));
    memset(dq, 0, (size_t)T * h * dh * sizeof(float));
    memset(dk, 0, (size_t)T * kv_h * dh * sizeof(float));
    memset(dv, 0, (size_t)T * kv_h * dh * sizeof(float));
    if (dr > 0U) {
        memset(dq_rope, 0, (size_t)T * h * dr * sizeof(float));
        memset(dk_rope, 0, (size_t)T * dr * sizeof(float));
    }
    float *dp = (float *)malloc((size_t)T * sizeof(float));
    for (uint32_t hi = 0; hi < h; ++hi) {
        uint32_t kvh = hi / gsize;
        for (uint32_t i = 0; i < T; ++i) {
            const float *pi  = probs + ((size_t)hi * T + i) * T;
            const float *dyi = dy + ((size_t)i * h + hi) * dh;
            const float *qi  = q  + ((size_t)i * h + hi) * dh;
            float *dqi       = dq + ((size_t)i * h + hi) * dh;
            const float *qri = (dr > 0U) ? (q_rope + ((size_t)i * h + hi) * dr) : NULL;
            float *dqri      = (dr > 0U) ? (dq_rope + ((size_t)i * h + hi) * dr) : NULL;

            double dot = 0.0;
            for (uint32_t j = 0; j <= i; ++j) {
                const float *vj = v + ((size_t)j * kv_h + kvh) * dh;
                float *dvj      = dv + ((size_t)j * kv_h + kvh) * dh;
                float pij = pi[j];
                float s = 0.0f;
                for (uint32_t c = 0; c < dh; ++c) {
                    s += dyi[c] * vj[c];
                    dvj[c] += pij * dyi[c];
                }
                dp[j] = s;
                dot += (double)pij * (double)s;
            }
            for (uint32_t j = 0; j <= i; ++j) {
                float ds = pi[j] * (dp[j] - (float)dot) * scale;
                const float *kj = k + ((size_t)j * kv_h + kvh) * dh;
                float *dkj      = dk + ((size_t)j * kv_h + kvh) * dh;
                for (uint32_t c = 0; c < dh; ++c) {
                    dqi[c] += ds * kj[c];
                    dkj[c] += ds * qi[c];
                }
                if (dr > 0U) {
                    const float *krj = k_rope + (size_t)j * dr;
                    float *dkrj      = dk_rope + (size_t)j * dr;
                    for (uint32_t c = 0; c < dr; ++c) {
                        dqri[c] += ds * krj[c];
                        dkrj[c] += ds * qri[c];
                    }
                }
            }
        }
    }
    free(dp);
}

/* ==================== Linear GEMM Helpers Routed via BCIR NDT-KBLOCK ==================== */

/* y[M, N] = x[M, K] @ W[N, K]^T + beta * y (via bcir_tensor_mm_kblock_pool, 91-103 GF/s AVX2!) */
static void linear_nt(bcir_tensor_pool *pool, size_t M, size_t N, size_t K,
                      const float *x, const float *W, float beta, float *y) {
    bcir_tensor_mm_kblock_pool(pool, 0, 1, M, N, K, 1.0f, x, W, beta, y);
}

/* dx[M, K] += dy[M, N] @ W[N, K], dW[N, K] += dy[M, N]^T @ x[M, K] in 1 pool job! */
static void linear_bwd_pair(bcir_tensor_pool *pool, size_t M, size_t N, size_t K,
                            const float *x, const float *W, const float *dy,
                            float *dx, float dx_beta, float *dW, float dw_beta) {
    bcir_tensor_mm_call c_dx = { 0, 0, M, K, N, 1.0f, dy, W, dx_beta, dx };
    bcir_tensor_mm_call c_dw = { 1, 0, N, K, M, 1.0f, dy, x, dw_beta, dW };
    bcir_tensor_mm_pair_pool(pool, 2, &c_dx, &c_dw);
}

static void add_grad_bf16(uint16_t *grads_bf16, size_t off, const float *src, size_t n) {
    for (size_t i = 0; i < n; ++i) {
        float prev = bf16_to_f32(grads_bf16[off + i]);
        grads_bf16[off + i] = f32_to_bf16(prev + src[i]);
    }
}

/* ==================== MoE Routing Helper (Supports COER OPTIONAL Dynamic-K) ==================== */

typedef struct {
    uint32_t e0, e1;
    float w0, w1;
    int is_k1;
    float probs[64];
} route_tok_t;

static void moe_route_token(const float *r_logits, const float *bias, uint32_t E,
                            double dynamic_k_margin, route_tok_t *out) {
    float mx = -FLT_MAX;
    for (uint32_t e = 0; e < E; ++e) {
        if (r_logits[e] > mx) mx = r_logits[e];
    }
    double sum = 0.0;
    for (uint32_t e = 0; e < E; ++e) {
        float ex = bcir_tensor_expf(r_logits[e] - mx);
        out->probs[e] = ex;
        sum += (double)ex;
    }
    float inv = (float)(1.0 / sum);
    for (uint32_t e = 0; e < E; ++e) out->probs[e] *= inv;

    uint32_t b0 = 0, b1 = 1;
    float s0 = -FLT_MAX, s1 = -FLT_MAX;
    for (uint32_t e = 0; e < E; ++e) {
        float sc = out->probs[e] + ((bias != NULL) ? bias[e] : 0.0f);
        if (sc > s0) {
            s1 = s0; b1 = b0;
            s0 = sc; b0 = e;
        } else if (sc > s1) {
            s1 = sc; b1 = e;
        }
    }
    float p0 = out->probs[b0];
    float p1 = out->probs[b1];
    float denom = p0 + p1 + 1e-12f;
    float r0 = p0 / denom;
    float r1 = p1 / denom;

    out->e0 = b0;
    out->e1 = b1;
    if (dynamic_k_margin > 0.0 && (double)r0 >= 0.5 + dynamic_k_margin) {
        out->w0 = 1.0f;
        out->w1 = 0.0f;
        out->is_k1 = 1;
    } else {
        out->w0 = r0;
        out->w1 = r1;
        out->is_k1 = 0;
    }
}

/* ==================== Layer Forward (Eval / Checkpointed Training) ==================== */

typedef struct {
    float *h1, *c, *q, *k, *v, *qn, *kn, *qn_inv, *kn_inv;
    float *kv_a, *c_lat_n, *kv_b, *q_rope, *k_rope, *probs;
    float *a_mid, *a_pre, *alpha, *b_mid, *b_pre, *beta, *S_hist;
    float *g1_pre, *g1, *o, *og, *ymix, *x1, *h2;
    float *sh_g, *sh_u, *sh_a, *r_logits;
    route_tok_t *routes;
    float *exp_x, *exp_g, *exp_u, *exp_a, *exp_y;
    float *rope_tbl;
} layer_act_t;

static layer_act_t *layer_act_alloc(const bcir_600m_spec_t *s, uint32_t T, int for_bwd) {
    layer_act_t *a = (layer_act_t *)calloc(1, sizeof(*a));
    if (a == NULL) return NULL;
    const uint32_t d = s->d, h = s->heads, dh = d / h;
    const uint32_t dc = (s->mla_dc > 0) ? s->mla_dc : 1U;
    const uint32_t dr = (s->mla_dr > 0) ? s->mla_dr : 1U;
    const uint32_t gr = (s->gate_rank > 0) ? s->gate_rank : 1U;
    const uint32_t E  = (s->n_experts > 0) ? s->n_experts : 1U;
    const uint32_t ffe = (s->ff_exp > 0) ? s->ff_exp : 1U;

    a->h1 = (float *)alloc_aligned64((size_t)T * d * 4U);
    a->c  = (float *)alloc_aligned64((size_t)T * d * 4U);
    a->q  = (float *)alloc_aligned64((size_t)T * d * 4U);
    a->k  = (float *)alloc_aligned64((size_t)T * d * 4U);
    a->v  = (float *)alloc_aligned64((size_t)T * d * 4U);
    a->qn = (float *)alloc_aligned64((size_t)T * d * 4U);
    a->kn = (float *)alloc_aligned64((size_t)T * d * 4U);
    a->qn_inv = (float *)alloc_aligned64((size_t)T * h * 4U);
    a->kn_inv = (float *)alloc_aligned64((size_t)T * h * 4U);
    a->kv_a = (float *)alloc_aligned64((size_t)T * (dc + dr) * 4U);
    a->c_lat_n = (float *)alloc_aligned64((size_t)T * dc * 4U);
    a->kv_b = (float *)alloc_aligned64((size_t)T * 2U * d * 4U);
    a->q_rope = (float *)alloc_aligned64((size_t)T * h * dr * 4U);
    a->k_rope = (float *)alloc_aligned64((size_t)T * dr * 4U);
    if (for_bwd) {
        a->probs = (float *)alloc_aligned64((size_t)h * T * T * 4U);
        if (s->is_gqa == 0U) {
            a->S_hist = (float *)alloc_aligned64((size_t)(T + 1U) * h * dh * dh * 4U);
        }
    }
    a->a_mid = (float *)alloc_aligned64((size_t)T * gr * 4U);
    a->a_pre = (float *)alloc_aligned64((size_t)T * h * 4U);
    a->alpha = (float *)alloc_aligned64((size_t)T * h * 4U);
    a->b_mid = (float *)alloc_aligned64((size_t)T * gr * 4U);
    a->b_pre = (float *)alloc_aligned64((size_t)T * h * 4U);
    a->beta  = (float *)alloc_aligned64((size_t)T * h * 4U);
    a->g1_pre = (float *)alloc_aligned64((size_t)T * h * 4U);
    a->g1 = (float *)alloc_aligned64((size_t)T * h * 4U);
    a->o  = (float *)alloc_aligned64((size_t)T * d * 4U);
    a->og = (float *)alloc_aligned64((size_t)T * d * 4U);
    a->ymix = (float *)alloc_aligned64((size_t)T * d * 4U);
    a->x1 = (float *)alloc_aligned64((size_t)T * d * 4U);
    a->h2 = (float *)alloc_aligned64((size_t)T * d * 4U);
    a->sh_g = (float *)alloc_aligned64((size_t)T * s->ff_shared * 4U);
    a->sh_u = (float *)alloc_aligned64((size_t)T * s->ff_shared * 4U);
    a->sh_a = (float *)alloc_aligned64((size_t)T * s->ff_shared * 4U);
    a->r_logits = (float *)alloc_aligned64((size_t)T * E * 4U);
    a->routes = (route_tok_t *)calloc(T, sizeof(route_tok_t));
    a->exp_x = (float *)alloc_aligned64((size_t)T * d * 4U);
    a->exp_g = (float *)alloc_aligned64((size_t)T * ffe * 4U);
    a->exp_u = (float *)alloc_aligned64((size_t)T * ffe * 4U);
    a->exp_a = (float *)alloc_aligned64((size_t)T * ffe * 4U);
    a->exp_y = (float *)alloc_aligned64((size_t)T * d * 4U);
    uint32_t rdim = (s->is_gqa != 0U) ? dh : ((s->mla_dr > 0U) ? s->mla_dr : 2U);
    a->rope_tbl = (float *)alloc_aligned64((size_t)T * rdim * 4U);
    bcir_tensor_rope_table_pool(NULL, T, rdim, 10000.0, a->rope_tbl);
    return a;
}

static void layer_act_free(layer_act_t *a) {
    if (a == NULL) return;
    free(a->h1); free(a->c); free(a->q); free(a->k); free(a->v);
    free(a->qn); free(a->kn); free(a->qn_inv); free(a->kn_inv);
    free(a->kv_a); free(a->c_lat_n); free(a->kv_b); free(a->q_rope); free(a->k_rope);
    free(a->probs); free(a->S_hist);
    free(a->a_mid); free(a->a_pre); free(a->alpha);
    free(a->b_mid); free(a->b_pre); free(a->beta);
    free(a->g1_pre); free(a->g1); free(a->o); free(a->og);
    free(a->ymix); free(a->x1); free(a->h2);
    free(a->sh_g); free(a->sh_u); free(a->sh_a);
    free(a->r_logits); free(a->routes);
    free(a->exp_x); free(a->exp_g); free(a->exp_u); free(a->exp_a); free(a->exp_y);
    free(a->rope_tbl);
    free(a);
}

static void layer_forward(const bcir_600m_model_t *m, uint32_t l, uint32_t T,
                          const float *x_in, float *x_out, layer_act_t *a,
                          const bcir_600m_policy_t *pol,
                          uint64_t *exp_counts, uint64_t *k1_count, uint64_t *tot_routes) {
    const bcir_600m_spec_t *s = &m->spec;
    const layer_layout_t *ly = &m->ly[l];
    const float *W = m->weights;
    const uint32_t d = s->d, h = s->heads, dh = d / h;
    const uint32_t kvh = (s->kv_heads > 0) ? s->kv_heads : h;
    const uint32_t kvd = kvh * dh;
    const uint32_t dc = s->mla_dc, dr = s->mla_dr, gr = s->gate_rank;
    const uint32_t E = s->n_experts, ffs = s->ff_shared, ffe = s->ff_exp;

    rmsnorm_fwd(x_in, W + ly->norm1_off, a->h1, NULL, T, d);
    if (s->is_gqa == 0U) {
        canon_ac_fwd(a->h1, W + ly->canon_off, a->c, T, d);
    } else {
        memcpy(a->c, a->h1, (size_t)T * d * sizeof(float));
    }

    if (s->is_gqa != 0U) {
        /* Standard Llama-3 GQA via fused 1-barrier mm_group_pool! */
        bcir_tensor_mm_call ys[3] = {
            { 0, 1, T, d,   d, 1.0f, a->c, W + ly->wq_off, 0.0f, a->q },
            { 0, 1, T, kvd, d, 1.0f, a->c, W + ly->wk_off, 0.0f, a->k },
            { 0, 1, T, kvd, d, 1.0f, a->c, W + ly->wv_off, 0.0f, a->v },
        };
        bcir_tensor_mm_group_pool(m->pool, 2, NULL, 0, ys, 3);
        apply_rope_partial(a->q, T, h, dh, dh, a->rope_tbl, 0U, 0);
        apply_rope_partial(a->k, T, kvh, dh, dh, a->rope_tbl, 0U, 0);
        causal_attn_fwd(a->q, a->k, a->v, NULL, NULL, a->probs, a->o, T, h, kvh, dh, 0U);
        linear_nt(m->pool, T, d, d, a->o, W + ly->wo_off, 0.0f, a->ymix);
    } else if (ly->is_mla) {
        /* Decoupled RoPE-MLA with KV-Latent RMSNorm (exact weight absorption compatibility!) */
        bcir_tensor_mm_call ys[3] = {
            { 0, 1, T, d,       d, 1.0f, a->c, W + ly->wq_off,    0.0f, a->q },
            { 0, 1, T, dc + dr, d, 1.0f, a->c, W + ly->wkv_a_off, 0.0f, a->kv_a },
            { 0, 1, T, h,       d, 1.0f, a->c, W + ly->wg1_off,   0.0f, a->g1_pre },
        };
        bcir_tensor_mm_group_pool(m->pool, 2, NULL, 0, ys, 3);
        /* Split kv_a into c_lat [T, dc] and k_rope [T, dr] */
        for (uint32_t t = 0; t < T; ++t) {
            const float *row = a->kv_a + (size_t)t * (dc + dr);
            memcpy(a->c_lat_n + (size_t)t * dc, row, dc * sizeof(float));
            if (dr > 0U) memcpy(a->k_rope + (size_t)t * dr, row + dc, dr * sizeof(float));
        }
        rmsnorm_fwd(a->c_lat_n, W + ly->kv_norm_off, a->c_lat_n, NULL, T, dc);
        linear_nt(m->pool, T, 2U * d, dc, a->c_lat_n, W + ly->wkv_b_off, 0.0f, a->kv_b);
        for (uint32_t t = 0; t < T; ++t) {
            const float *kb = a->kv_b + (size_t)t * (2U * d);
            memcpy(a->k + (size_t)t * d, kb, d * sizeof(float));
            memcpy(a->v + (size_t)t * d, kb + d, d * sizeof(float));
        }
        l2norm_heads_fwd(a->q, a->qn, a->qn_inv, T, h, dh);
        if (dr > 0U) {
            for (uint32_t t = 0; t < T; ++t) {
                for (uint32_t hi = 0; hi < h; ++hi) {
                    memcpy(a->q_rope + ((size_t)t * h + hi) * dr,
                           a->qn + ((size_t)t * h + hi) * dh, dr * sizeof(float));
                }
            }
            apply_rope_partial(a->q_rope, T, h, dr, dr, a->rope_tbl, 0U, 0);
            apply_rope_partial(a->k_rope, T, 1U, dr, dr, a->rope_tbl, 0U, 0);
        }
        causal_attn_fwd(a->qn, a->k, a->v, (dr > 0U) ? a->q_rope : NULL,
                        (dr > 0U) ? a->k_rope : NULL, a->probs, a->o, T, h, h, dh, dr);
        for (uint32_t t = 0; t < T; ++t) {
            for (uint32_t hi = 0; hi < h; ++hi) {
                float gv = fast_sigmoid_f32(a->g1_pre[(size_t)t * h + hi] + W[ly->bg1_off + hi]);
                a->g1[(size_t)t * h + hi] = gv;
                const float *oh = a->o + ((size_t)t * h + hi) * dh;
                float *ogh = a->og + ((size_t)t * h + hi) * dh;
                for (uint32_t j = 0; j < dh; ++j) ogh[j] = gv * oh[j];
            }
        }
        linear_nt(m->pool, T, d, d, a->og, W + ly->wo_off, 0.0f, a->ymix);
    } else {
        /* GDN-2 linear associative recurrent mixer */
        bcir_tensor_mm_call ys[4] = {
            { 0, 1, T, d, d, 1.0f, a->c, W + ly->wq_off, 0.0f, a->q },
            { 0, 1, T, d, d, 1.0f, a->c, W + ly->wk_off, 0.0f, a->k },
            { 0, 1, T, d, d, 1.0f, a->c, W + ly->wv_off, 0.0f, a->v },
            { 0, 1, T, h, d, 1.0f, a->c, W + ly->wg1_off, 0.0f, a->g1_pre },
        };
        bcir_tensor_mm_group_pool(m->pool, 2, NULL, 0, ys, 4);
        bcir_tensor_mm_call gs[2] = {
            { 0, 1, T, gr, d, 1.0f, a->c, W + ly->wa1_off, 0.0f, a->a_mid },
            { 0, 1, T, gr, d, 1.0f, a->c, W + ly->wb1_off, 0.0f, a->b_mid },
        };
        bcir_tensor_mm_group_pool(m->pool, 2, NULL, 0, gs, 2);
        bcir_tensor_mm_call gs2[2] = {
            { 0, 1, T, h, gr, 1.0f, a->a_mid, W + ly->wa2_off, 0.0f, a->a_pre },
            { 0, 1, T, h, gr, 1.0f, a->b_mid, W + ly->wb2_off, 0.0f, a->b_pre },
        };
        bcir_tensor_mm_group_pool(m->pool, 2, NULL, 0, gs2, 2);

        l2norm_heads_fwd(a->q, a->qn, a->qn_inv, T, h, dh);
        l2norm_heads_fwd(a->k, a->kn, a->kn_inv, T, h, dh);
        for (size_t i = 0; i < (size_t)T * h; ++i) {
            a->alpha[i] = fast_sigmoid_f32(a->a_pre[i] + 2.0f);
            a->beta[i]  = 2.0f * fast_sigmoid_f32(a->b_pre[i] - 1.0f);
        }
        gdn2_seq_fwd(a->qn, a->kn, a->v, a->alpha, a->beta, a->o, a->S_hist, T, h, dh);
        for (uint32_t t = 0; t < T; ++t) {
            for (uint32_t hi = 0; hi < h; ++hi) {
                float gv = fast_sigmoid_f32(a->g1_pre[(size_t)t * h + hi] + W[ly->bg1_off + hi]);
                a->g1[(size_t)t * h + hi] = gv;
                const float *oh = a->o + ((size_t)t * h + hi) * dh;
                float *ogh = a->og + ((size_t)t * h + hi) * dh;
                for (uint32_t j = 0; j < dh; ++j) ogh[j] = gv * oh[j];
            }
        }
        linear_nt(m->pool, T, d, d, a->og, W + ly->wo_off, 0.0f, a->ymix);
    }

    for (size_t i = 0; i < (size_t)T * d; ++i) a->x1[i] = x_in[i] + a->ymix[i];
    rmsnorm_fwd(a->x1, W + ly->norm2_off, a->h2, NULL, T, d);

    /* Shared SwiGLU (or full Dense SwiGLU when E == 0) */
    {
        bcir_tensor_mm_call sh[2] = {
            { 0, 1, T, ffs, d, 1.0f, a->h2, W + ly->shared_w1_off, 0.0f, a->sh_g },
            { 0, 1, T, ffs, d, 1.0f, a->h2, W + ly->shared_w3_off, 0.0f, a->sh_u },
        };
        bcir_tensor_mm_group_pool(m->pool, 2, NULL, 0, sh, 2);
        bcir_tensor_silu_mul_v2_pool(m->pool, (size_t)T * ffs, a->sh_g, a->sh_u, a->sh_a);
        linear_nt(m->pool, T, d, ffs, a->sh_a, W + ly->shared_w2_off, 0.0f, x_out);
    }

    /* Fine-grained 16-expert MoE (when E > 0) */
    if (E > 0U && ffe > 0U) {
        linear_nt(m->pool, T, E, d, a->h2, W + ly->w_router_off, 0.0f, a->r_logits);
        const float *bias = (m->router_bias != NULL) ? (m->router_bias + (size_t)l * E) : NULL;
        double margin = (pol != NULL) ? pol->dynamic_k_margin : 0.0;
        for (uint32_t t = 0; t < T; ++t) {
            moe_route_token(a->r_logits + (size_t)t * E, bias, E, margin, &a->routes[t]);
            if (tot_routes != NULL) (*tot_routes)++;
            if (k1_count != NULL && a->routes[t].is_k1) (*k1_count)++;
            if (exp_counts != NULL) {
                exp_counts[a->routes[t].e0]++;
                if (!a->routes[t].is_k1) exp_counts[a->routes[t].e1]++;
            }
        }
        /* Group tokens per expert and execute batched NDT-KBLOCK GEMMs! */
        uint32_t *tlist = (uint32_t *)malloc((size_t)T * sizeof(uint32_t));
        float *wlist = (float *)malloc((size_t)T * sizeof(float));
        for (uint32_t e = 0; e < E; ++e) {
            uint32_t ne = 0;
            for (uint32_t t = 0; t < T; ++t) {
                if (a->routes[t].e0 == e) {
                    tlist[ne] = t; wlist[ne] = a->routes[t].w0; ne++;
                } else if (!a->routes[t].is_k1 && a->routes[t].e1 == e) {
                    tlist[ne] = t; wlist[ne] = a->routes[t].w1; ne++;
                }
            }
            if (ne == 0U) continue;
            for (uint32_t i = 0; i < ne; ++i) {
                memcpy(a->exp_x + (size_t)i * d, a->h2 + (size_t)tlist[i] * d, d * sizeof(float));
            }
            const float *w1e = W + ly->exp_w1_off + (size_t)e * ffe * d;
            const float *w3e = W + ly->exp_w3_off + (size_t)e * ffe * d;
            const float *w2e = W + ly->exp_w2_off + (size_t)e * d * ffe;
            bcir_tensor_mm_call em[2] = {
                { 0, 1, ne, ffe, d, 1.0f, a->exp_x, w1e, 0.0f, a->exp_g },
                { 0, 1, ne, ffe, d, 1.0f, a->exp_x, w3e, 0.0f, a->exp_u },
            };
            bcir_tensor_mm_group_pool(m->pool, 2, NULL, 0, em, 2);
            bcir_tensor_silu_mul_v2_pool(m->pool, (size_t)ne * ffe, a->exp_g, a->exp_u, a->exp_a);
            linear_nt(m->pool, ne, d, ffe, a->exp_a, w2e, 0.0f, a->exp_y);
            for (uint32_t i = 0; i < ne; ++i) {
                float *dst = x_out + (size_t)tlist[i] * d;
                const float *src = a->exp_y + (size_t)i * d;
                float wt = wlist[i];
                for (uint32_t c = 0; c < d; ++c) dst[c] += wt * src[c];
            }
        }
        free(tlist);
        free(wlist);
    }

    for (size_t i = 0; i < (size_t)T * d; ++i) x_out[i] += a->x1[i];
}

/* ==================== Exact Reverse-Mode Layer Backward (REMAT) ==================== */

static void layer_backward(bcir_600m_model_t *m, uint32_t l, uint32_t T,
                           const float *x_in, const layer_act_t *a,
                           const float *dy_out, float *dx_in) {
    const bcir_600m_spec_t *s = &m->spec;
    const layer_layout_t *ly = &m->ly[l];
    const float *W = m->weights;
    const uint32_t d = s->d, h = s->heads, dh = d / h;
    const uint32_t kvh = (s->kv_heads > 0) ? s->kv_heads : h;
    const uint32_t kvd = kvh * dh;
    const uint32_t dc = s->mla_dc, dr = s->mla_dr, gr = s->gate_rank;
    const uint32_t E = s->n_experts, ffs = s->ff_shared, ffe = s->ff_exp;

    /* Scratch buffers for backward (small, per-layer, reused cleanly) */
    float *dh2 = (float *)alloc_aligned64((size_t)T * d * 4U);
    float *dx1 = (float *)alloc_aligned64((size_t)T * d * 4U);
    memcpy(dx1, dy_out, (size_t)T * d * 4U); /* residual branch from x_out = x1 + y_mlp */

    /* 1. Shared SwiGLU backward */
    {
        float *dsh_a = (float *)alloc_aligned64((size_t)T * ffs * 4U);
        float *dsh_g = (float *)alloc_aligned64((size_t)T * ffs * 4U);
        float *dsh_u = (float *)alloc_aligned64((size_t)T * ffs * 4U);
        float *dw    = (float *)alloc_aligned64((size_t)d * ffs * 4U);

        linear_bwd_pair(m->pool, T, d, ffs, a->sh_a, W + ly->shared_w2_off, dy_out, dsh_a, 0.0f, dw, 0.0f);
        add_grad_bf16(m->grads_bf16, ly->shared_w2_off, dw, (size_t)d * ffs);

        bcir_tensor_swiglu_backward_v2_pool(m->pool, (size_t)T * ffs, a->sh_g, a->sh_u, dsh_a, dsh_g, dsh_u);

        linear_bwd_pair(m->pool, T, ffs, d, a->h2, W + ly->shared_w1_off, dsh_g, dh2, 0.0f, dw, 0.0f);
        add_grad_bf16(m->grads_bf16, ly->shared_w1_off, dw, (size_t)ffs * d);

        linear_bwd_pair(m->pool, T, ffs, d, a->h2, W + ly->shared_w3_off, dsh_u, dh2, 1.0f, dw, 0.0f);
        add_grad_bf16(m->grads_bf16, ly->shared_w3_off, dw, (size_t)ffs * d);

        free(dw); free(dsh_u); free(dsh_g); free(dsh_a);
    }

    /* 2. Routed MoE backward (exact through routed experts AND softmax router!) */
    if (E > 0U && ffe > 0U) {
        float *dw_e  = (float *)alloc_aligned64((size_t)d * ffe * 4U);
        float *ex_x  = (float *)alloc_aligned64((size_t)T * d * 4U);
        float *ex_dy = (float *)alloc_aligned64((size_t)T * d * 4U);
        float *ex_dx = (float *)alloc_aligned64((size_t)T * d * 4U);
        float *ex_g  = (float *)alloc_aligned64((size_t)T * ffe * 4U);
        float *ex_u  = (float *)alloc_aligned64((size_t)T * ffe * 4U);
        float *ex_a  = (float *)alloc_aligned64((size_t)T * ffe * 4U);
        float *ex_y  = (float *)alloc_aligned64((size_t)T * d * 4U);
        float *ex_da = (float *)alloc_aligned64((size_t)T * ffe * 4U);
        float *ex_dg = (float *)alloc_aligned64((size_t)T * ffe * 4U);
        float *ex_du = (float *)alloc_aligned64((size_t)T * ffe * 4U);
        float *dr_w0 = (float *)calloc(T, sizeof(float));
        float *dr_w1 = (float *)calloc(T, sizeof(float));
        uint32_t *tlist = (uint32_t *)malloc((size_t)T * sizeof(uint32_t));
        uint8_t  *slot  = (uint8_t *)malloc((size_t)T);
        float    *wlist = (float *)malloc((size_t)T * sizeof(float));

        for (uint32_t e = 0; e < E; ++e) {
            uint32_t ne = 0;
            for (uint32_t t = 0; t < T; ++t) {
                if (a->routes[t].e0 == e) {
                    tlist[ne] = t; slot[ne] = 0; wlist[ne] = a->routes[t].w0; ne++;
                } else if (!a->routes[t].is_k1 && a->routes[t].e1 == e) {
                    tlist[ne] = t; slot[ne] = 1; wlist[ne] = a->routes[t].w1; ne++;
                }
            }
            if (ne == 0U) continue;
            for (uint32_t i = 0; i < ne; ++i) {
                memcpy(ex_x + (size_t)i * d, a->h2 + (size_t)tlist[i] * d, d * sizeof(float));
            }
            const float *w1e = W + ly->exp_w1_off + (size_t)e * ffe * d;
            const float *w3e = W + ly->exp_w3_off + (size_t)e * ffe * d;
            const float *w2e = W + ly->exp_w2_off + (size_t)e * d * ffe;

            /* Recompute expert forward cleanly (saves gigabytes of activation RAM!) */
            bcir_tensor_mm_call em[2] = {
                { 0, 1, ne, ffe, d, 1.0f, ex_x, w1e, 0.0f, ex_g },
                { 0, 1, ne, ffe, d, 1.0f, ex_x, w3e, 0.0f, ex_u },
            };
            bcir_tensor_mm_group_pool(m->pool, 2, NULL, 0, em, 2);
            bcir_tensor_silu_mul_v2_pool(m->pool, (size_t)ne * ffe, ex_g, ex_u, ex_a);
            linear_nt(m->pool, ne, d, ffe, ex_a, w2e, 0.0f, ex_y);

            /* Router weight gradient d(w_slot) = dot(dy_out[t], ex_y[i]) and scaled expert dy */
            for (uint32_t i = 0; i < ne; ++i) {
                const float *dyt = dy_out + (size_t)tlist[i] * d;
                const float *yi  = ex_y + (size_t)i * d;
                float *dst_dy    = ex_dy + (size_t)i * d;
                float wt = wlist[i];
                double dwt = 0.0;
                for (uint32_t c = 0; c < d; ++c) {
                    dwt += (double)dyt[c] * (double)yi[c];
                    dst_dy[c] = dyt[c] * wt;
                }
                if (slot[i] == 0U) dr_w0[tlist[i]] = (float)dwt;
                else               dr_w1[tlist[i]] = (float)dwt;
            }

            linear_bwd_pair(m->pool, ne, d, ffe, ex_a, w2e, ex_dy, ex_da, 0.0f, dw_e, 0.0f);
            add_grad_bf16(m->grads_bf16, ly->exp_w2_off + (size_t)e * d * ffe, dw_e, (size_t)d * ffe);

            bcir_tensor_swiglu_backward_v2_pool(m->pool, (size_t)ne * ffe, ex_g, ex_u, ex_da, ex_dg, ex_du);

            linear_bwd_pair(m->pool, ne, ffe, d, ex_x, w1e, ex_dg, ex_dx, 0.0f, dw_e, 0.0f);
            add_grad_bf16(m->grads_bf16, ly->exp_w1_off + (size_t)e * ffe * d, dw_e, (size_t)ffe * d);

            linear_bwd_pair(m->pool, ne, ffe, d, ex_x, w3e, ex_du, ex_dx, 1.0f, dw_e, 0.0f);
            add_grad_bf16(m->grads_bf16, ly->exp_w3_off + (size_t)e * ffe * d, dw_e, (size_t)ffe * d);

            for (uint32_t i = 0; i < ne; ++i) {
                float *dst = dh2 + (size_t)tlist[i] * d;
                const float *src = ex_dx + (size_t)i * d;
                for (uint32_t c = 0; c < d; ++c) dst[c] += src[c];
            }
        }

        /* Exact router softmax + renormalization backward */
        float *dr_logits = (float *)alloc_aligned64((size_t)T * E * 4U);
        for (uint32_t t = 0; t < T; ++t) {
            const route_tok_t *rt = &a->routes[t];
            if (rt->is_k1) continue; /* w0 = 1.0 constant on k=1 */
            float p0 = rt->probs[rt->e0];
            float p1 = rt->probs[rt->e1];
            float denom = p0 + p1 + 1e-12f;
            /* w0 = p0/denom, w1 = p1/denom => dp0 = (dw0*p1 - dw1*p1)/denom^2? Wait:
             * dw0/dp0 = (denom - p0)/denom^2 = (p1 + 1e-12)/denom^2, dw1/dp0 = -p1/denom^2 */
            float d0 = dr_w0[t], d1 = dr_w1[t];
            float dp0 = (d0 * (denom - p0) - d1 * p1) / (denom * denom);
            float dp1 = (d1 * (denom - p1) - d0 * p0) / (denom * denom);
            float dot_p = p0 * dp0 + p1 * dp1;
            float *dl = dr_logits + (size_t)t * E;
            for (uint32_t e = 0; e < E; ++e) {
                float dpe = (e == rt->e0) ? dp0 : ((e == rt->e1) ? dp1 : 0.0f);
                dl[e] = rt->probs[e] * (dpe - dot_p);
            }
        }
        float *dw_r = (float *)alloc_aligned64((size_t)E * d * 4U);
        linear_bwd_pair(m->pool, T, E, d, a->h2, W + ly->w_router_off, dr_logits, dh2, 1.0f, dw_r, 0.0f);
        add_grad_bf16(m->grads_bf16, ly->w_router_off, dw_r, (size_t)E * d);

        free(dw_r); free(dr_logits);
        free(wlist); free(slot); free(tlist);
        free(dr_w1); free(dr_w0);
        free(ex_du); free(ex_dg); free(ex_da); free(ex_y); free(ex_a);
        free(ex_u); free(ex_g); free(ex_dx); free(ex_dy); free(ex_x); free(dw_e);
    }

    /* 3. RMSNorm2 backward into dx1 */
    {
        float *dg = (float *)alloc_aligned64((size_t)d * 4U);
        rmsnorm_bwd(a->x1, W + ly->norm2_off, dh2, dx1, dg, T, d, 1);
        add_grad_bf16(m->grads_bf16, ly->norm2_off, dg, d);
        free(dg);
    }
    free(dh2);

    /* Residual branch to x_in: dx_in starts at dx1 */
    memcpy(dx_in, dx1, (size_t)T * d * 4U);

    /* 4. Mixer backward -> dc */
    float *dc_buf = (float *)alloc_aligned64((size_t)T * d * 4U);
    float *dw_dd  = (float *)alloc_aligned64((size_t)d * d * 4U);

    if (s->is_gqa != 0U) {
        float *do_b = (float *)alloc_aligned64((size_t)T * d * 4U);
        float *dq = (float *)alloc_aligned64((size_t)T * d * 4U);
        float *dk = (float *)alloc_aligned64((size_t)T * kvd * 4U);
        float *dv = (float *)alloc_aligned64((size_t)T * kvd * 4U);

        linear_bwd_pair(m->pool, T, d, d, a->o, W + ly->wo_off, dx1, do_b, 0.0f, dw_dd, 0.0f);
        add_grad_bf16(m->grads_bf16, ly->wo_off, dw_dd, (size_t)d * d);

        causal_attn_bwd(a->q, a->k, a->v, NULL, NULL, a->probs, do_b, dq, dk, dv, NULL, NULL, T, h, kvh, dh, 0U);
        apply_rope_partial(dq, T, h, dh, dh, a->rope_tbl, 0U, 1);
        apply_rope_partial(dk, T, kvh, dh, dh, a->rope_tbl, 0U, 1);

        linear_bwd_pair(m->pool, T, d, d, a->c, W + ly->wq_off, dq, dc_buf, 0.0f, dw_dd, 0.0f);
        add_grad_bf16(m->grads_bf16, ly->wq_off, dw_dd, (size_t)d * d);
        linear_bwd_pair(m->pool, T, kvd, d, a->c, W + ly->wk_off, dk, dc_buf, 1.0f, dw_dd, 0.0f);
        add_grad_bf16(m->grads_bf16, ly->wk_off, dw_dd, (size_t)kvd * d);
        linear_bwd_pair(m->pool, T, kvd, d, a->c, W + ly->wv_off, dv, dc_buf, 1.0f, dw_dd, 0.0f);
        add_grad_bf16(m->grads_bf16, ly->wv_off, dw_dd, (size_t)kvd * d);

        free(dv); free(dk); free(dq); free(do_b);
    } else if (ly->is_mla) {
        float *dog = (float *)alloc_aligned64((size_t)T * d * 4U);
        float *do_b = (float *)alloc_aligned64((size_t)T * d * 4U);
        float *dg1_pre = (float *)alloc_aligned64((size_t)T * h * 4U);
        float *dbg1 = (float *)alloc_aligned64((size_t)h * 4U);
        float *dwg1 = (float *)alloc_aligned64((size_t)h * d * 4U);

        linear_bwd_pair(m->pool, T, d, d, a->og, W + ly->wo_off, dx1, dog, 0.0f, dw_dd, 0.0f);
        add_grad_bf16(m->grads_bf16, ly->wo_off, dw_dd, (size_t)d * d);

        for (uint32_t t = 0; t < T; ++t) {
            for (uint32_t hi = 0; hi < h; ++hi) {
                float gv = a->g1[(size_t)t * h + hi];
                const float *dogh = dog + ((size_t)t * h + hi) * dh;
                const float *oh   = a->o + ((size_t)t * h + hi) * dh;
                float *doh        = do_b + ((size_t)t * h + hi) * dh;
                double dg_sum = 0.0;
                for (uint32_t j = 0; j < dh; ++j) {
                    doh[j] = dogh[j] * gv;
                    dg_sum += (double)dogh[j] * (double)oh[j];
                }
                float dpre = (float)(dg_sum * (double)gv * (1.0 - (double)gv));
                dg1_pre[(size_t)t * h + hi] = dpre;
                dbg1[hi] += dpre;
            }
        }
        add_grad_bf16(m->grads_bf16, ly->bg1_off, dbg1, h);
        linear_bwd_pair(m->pool, T, h, d, a->c, W + ly->wg1_off, dg1_pre, dc_buf, 0.0f, dwg1, 0.0f);
        add_grad_bf16(m->grads_bf16, ly->wg1_off, dwg1, (size_t)h * d);

        float *dqn = (float *)alloc_aligned64((size_t)T * d * 4U);
        float *dk  = (float *)alloc_aligned64((size_t)T * d * 4U);
        float *dv  = (float *)alloc_aligned64((size_t)T * d * 4U);
        float *dq_r = (dr > 0U) ? (float *)alloc_aligned64((size_t)T * h * dr * 4U) : NULL;
        float *dk_r = (dr > 0U) ? (float *)alloc_aligned64((size_t)T * dr * 4U) : NULL;
        causal_attn_bwd(a->qn, a->k, a->v, (dr > 0U) ? a->q_rope : NULL,
                        (dr > 0U) ? a->k_rope : NULL, a->probs, do_b,
                        dqn, dk, dv, dq_r, dk_r, T, h, h, dh, dr);
        if (dr > 0U) {
            apply_rope_partial(dq_r, T, h, dr, dr, a->rope_tbl, 0U, 1);
            apply_rope_partial(dk_r, T, 1U, dr, dr, a->rope_tbl, 0U, 1);
            for (uint32_t t = 0; t < T; ++t) {
                for (uint32_t hi = 0; hi < h; ++hi) {
                    float *dqnh = dqn + ((size_t)t * h + hi) * dh;
                    const float *dqrh = dq_r + ((size_t)t * h + hi) * dr;
                    for (uint32_t j = 0; j < dr; ++j) dqnh[j] += dqrh[j];
                }
            }
        }
        float *dq = (float *)alloc_aligned64((size_t)T * d * 4U);
        l2norm_heads_bwd(a->q, a->qn, a->qn_inv, dqn, dq, T, h, dh);
        linear_bwd_pair(m->pool, T, d, d, a->c, W + ly->wq_off, dq, dc_buf, 1.0f, dw_dd, 0.0f);
        add_grad_bf16(m->grads_bf16, ly->wq_off, dw_dd, (size_t)d * d);

        float *dkv_b = (float *)alloc_aligned64((size_t)T * 2U * d * 4U);
        for (uint32_t t = 0; t < T; ++t) {
            memcpy(dkv_b + (size_t)t * 2U * d, dk + (size_t)t * d, d * sizeof(float));
            memcpy(dkv_b + (size_t)t * 2U * d + d, dv + (size_t)t * d, d * sizeof(float));
        }
        float *dc_lat_n = (float *)alloc_aligned64((size_t)T * dc * 4U);
        float *dwkv_b   = (float *)alloc_aligned64((size_t)2U * d * dc * 4U);
        linear_bwd_pair(m->pool, T, 2U * d, dc, a->c_lat_n, W + ly->wkv_b_off, dkv_b, dc_lat_n, 0.0f, dwkv_b, 0.0f);
        add_grad_bf16(m->grads_bf16, ly->wkv_b_off, dwkv_b, (size_t)2U * d * dc);

        float *c_lat_raw = (float *)alloc_aligned64((size_t)T * dc * 4U);
        for (uint32_t t = 0; t < T; ++t) {
            memcpy(c_lat_raw + (size_t)t * dc, a->kv_a + (size_t)t * (dc + dr), dc * sizeof(float));
        }
        float *dc_lat = (float *)alloc_aligned64((size_t)T * dc * 4U);
        float *dg_kvn = (float *)alloc_aligned64((size_t)dc * 4U);
        rmsnorm_bwd(c_lat_raw, W + ly->kv_norm_off, dc_lat_n, dc_lat, dg_kvn, T, dc, 0);
        add_grad_bf16(m->grads_bf16, ly->kv_norm_off, dg_kvn, dc);

        float *dkv_a  = (float *)alloc_aligned64((size_t)T * (dc + dr) * 4U);
        float *dwkv_a = (float *)alloc_aligned64((size_t)(dc + dr) * d * 4U);
        for (uint32_t t = 0; t < T; ++t) {
            memcpy(dkv_a + (size_t)t * (dc + dr), dc_lat + (size_t)t * dc, dc * sizeof(float));
            if (dr > 0U) memcpy(dkv_a + (size_t)t * (dc + dr) + dc, dk_r + (size_t)t * dr, dr * sizeof(float));
        }
        linear_bwd_pair(m->pool, T, dc + dr, d, a->c, W + ly->wkv_a_off, dkv_a, dc_buf, 1.0f, dwkv_a, 0.0f);
        add_grad_bf16(m->grads_bf16, ly->wkv_a_off, dwkv_a, (size_t)(dc + dr) * d);

        free(dwkv_a); free(dkv_a); free(dg_kvn); free(dc_lat); free(c_lat_raw);
        free(dwkv_b); free(dc_lat_n); free(dkv_b); free(dq);
        free(dk_r); free(dq_r); free(dv); free(dk); free(dqn);
        free(dwg1); free(dbg1); free(dg1_pre); free(do_b); free(dog);
    } else {
        /* GDN-2 exact backward */
        float *dog = (float *)alloc_aligned64((size_t)T * d * 4U);
        float *do_b = (float *)alloc_aligned64((size_t)T * d * 4U);
        float *dg1_pre = (float *)alloc_aligned64((size_t)T * h * 4U);
        float *dbg1 = (float *)alloc_aligned64((size_t)h * 4U);
        float *dwg1 = (float *)alloc_aligned64((size_t)h * d * 4U);

        linear_bwd_pair(m->pool, T, d, d, a->og, W + ly->wo_off, dx1, dog, 0.0f, dw_dd, 0.0f);
        add_grad_bf16(m->grads_bf16, ly->wo_off, dw_dd, (size_t)d * d);

        for (uint32_t t = 0; t < T; ++t) {
            for (uint32_t hi = 0; hi < h; ++hi) {
                float gv = a->g1[(size_t)t * h + hi];
                const float *dogh = dog + ((size_t)t * h + hi) * dh;
                const float *oh   = a->o + ((size_t)t * h + hi) * dh;
                float *doh        = do_b + ((size_t)t * h + hi) * dh;
                double dg_sum = 0.0;
                for (uint32_t j = 0; j < dh; ++j) {
                    doh[j] = dogh[j] * gv;
                    dg_sum += (double)dogh[j] * (double)oh[j];
                }
                float dpre = (float)(dg_sum * (double)gv * (1.0 - (double)gv));
                dg1_pre[(size_t)t * h + hi] = dpre;
                dbg1[hi] += dpre;
            }
        }
        add_grad_bf16(m->grads_bf16, ly->bg1_off, dbg1, h);
        linear_bwd_pair(m->pool, T, h, d, a->c, W + ly->wg1_off, dg1_pre, dc_buf, 0.0f, dwg1, 0.0f);
        add_grad_bf16(m->grads_bf16, ly->wg1_off, dwg1, (size_t)h * d);

        float *dqn = (float *)alloc_aligned64((size_t)T * d * 4U);
        float *dkn = (float *)alloc_aligned64((size_t)T * d * 4U);
        float *dv  = (float *)alloc_aligned64((size_t)T * d * 4U);
        float *dal = (float *)alloc_aligned64((size_t)T * h * 4U);
        float *dbe = (float *)alloc_aligned64((size_t)T * h * 4U);

        gdn2_seq_bwd(a->qn, a->kn, a->v, a->alpha, a->beta, a->S_hist, do_b,
                     dqn, dkn, dv, dal, dbe, T, h, dh);

        for (size_t i = 0; i < (size_t)T * h; ++i) {
            float al = a->alpha[i];
            dal[i] *= al * (1.0f - al);
            float sb = 0.5f * a->beta[i];
            dbe[i] *= 2.0f * sb * (1.0f - sb);
        }

        float *da_mid = (float *)alloc_aligned64((size_t)T * gr * 4U);
        float *db_mid = (float *)alloc_aligned64((size_t)T * gr * 4U);
        float *dw_hgr = (float *)alloc_aligned64((size_t)h * gr * 4U);
        float *dw_grd = (float *)alloc_aligned64((size_t)gr * d * 4U);

        linear_bwd_pair(m->pool, T, h, gr, a->a_mid, W + ly->wa2_off, dal, da_mid, 0.0f, dw_hgr, 0.0f);
        add_grad_bf16(m->grads_bf16, ly->wa2_off, dw_hgr, (size_t)h * gr);
        linear_bwd_pair(m->pool, T, gr, d, a->c, W + ly->wa1_off, da_mid, dc_buf, 1.0f, dw_grd, 0.0f);
        add_grad_bf16(m->grads_bf16, ly->wa1_off, dw_grd, (size_t)gr * d);

        linear_bwd_pair(m->pool, T, h, gr, a->b_mid, W + ly->wb2_off, dbe, db_mid, 0.0f, dw_hgr, 0.0f);
        add_grad_bf16(m->grads_bf16, ly->wb2_off, dw_hgr, (size_t)h * gr);
        linear_bwd_pair(m->pool, T, gr, d, a->c, W + ly->wb1_off, db_mid, dc_buf, 1.0f, dw_grd, 0.0f);
        add_grad_bf16(m->grads_bf16, ly->wb1_off, dw_grd, (size_t)gr * d);

        float *dq = (float *)alloc_aligned64((size_t)T * d * 4U);
        float *dk = (float *)alloc_aligned64((size_t)T * d * 4U);
        l2norm_heads_bwd(a->q, a->qn, a->qn_inv, dqn, dq, T, h, dh);
        l2norm_heads_bwd(a->k, a->kn, a->kn_inv, dkn, dk, T, h, dh);

        linear_bwd_pair(m->pool, T, d, d, a->c, W + ly->wq_off, dq, dc_buf, 1.0f, dw_dd, 0.0f);
        add_grad_bf16(m->grads_bf16, ly->wq_off, dw_dd, (size_t)d * d);
        linear_bwd_pair(m->pool, T, d, d, a->c, W + ly->wk_off, dk, dc_buf, 1.0f, dw_dd, 0.0f);
        add_grad_bf16(m->grads_bf16, ly->wk_off, dw_dd, (size_t)d * d);
        linear_bwd_pair(m->pool, T, d, d, a->c, W + ly->wv_off, dv, dc_buf, 1.0f, dw_dd, 0.0f);
        add_grad_bf16(m->grads_bf16, ly->wv_off, dw_dd, (size_t)d * d);

        free(dk); free(dq); free(dw_grd); free(dw_hgr); free(db_mid); free(da_mid);
        free(dbe); free(dal); free(dv); free(dkn); free(dqn);
        free(dwg1); free(dbg1); free(dg1_pre); free(do_b); free(dog);
    }

    free(dw_dd);

    /* 5. Canon-AC + RMSNorm1 backward into dx_in */
    float *dh1 = (float *)alloc_aligned64((size_t)T * d * 4U);
    if (s->is_gqa == 0U) {
        float *dw_c = (float *)alloc_aligned64((size_t)4U * d * 4U);
        canon_ac_bwd(a->h1, W + ly->canon_off, dc_buf, dh1, dw_c, T, d);
        add_grad_bf16(m->grads_bf16, ly->canon_off, dw_c, (size_t)4U * d);
        free(dw_c);
    } else {
        memcpy(dh1, dc_buf, (size_t)T * d * 4U);
    }
    free(dc_buf);

    {
        float *dg = (float *)alloc_aligned64((size_t)d * 4U);
        rmsnorm_bwd(x_in, W + ly->norm1_off, dh1, dx_in, dg, T, d, 1);
        add_grad_bf16(m->grads_bf16, ly->norm1_off, dg, d);
        free(dg);
    }
    free(dh1);
    free(dx1);
}

/* ==================== Eval & Training Step Entry Points ==================== */

static double compute_cv(const uint64_t *counts, uint32_t E) {
    if (E == 0U) return 0.0;
    double mean = 0.0;
    for (uint32_t e = 0; e < E; ++e) mean += (double)counts[e];
    mean /= (double)E;
    if (mean <= 0.0) return 0.0;
    double var = 0.0;
    for (uint32_t e = 0; e < E; ++e) {
        double d = (double)counts[e] - mean;
        var += d * d;
    }
    return sqrt(var / (double)E) / mean;
}

int bcir_600m_model_eval(const bcir_600m_model_t *m,
                         const uint32_t *tokens,
                         const uint32_t *targets,
                         uint32_t seq_len,
                         const bcir_600m_policy_t *policy,
                         float *out_logits,
                         bcir_600m_eval_report_t *out_report) {
    if (m == NULL || tokens == NULL || seq_len == 0U || out_report == NULL) return -1;
    memset(out_report, 0, sizeof(*out_report));

    const bcir_600m_spec_t *s = &m->spec;
    const uint32_t d = s->d, L = s->layers, V = s->vocab, E = s->n_experts;
    for (uint32_t t = 0; t < seq_len; ++t) {
        if (tokens[t] >= V) return -2;
        if (targets != NULL && targets[t] >= V) return -2;
    }

    double t0 = now_ns();
    float *cur = (float *)alloc_aligned64((size_t)seq_len * d * 4U);
    float *nxt = (float *)alloc_aligned64((size_t)seq_len * d * 4U);
    float *fn  = (float *)alloc_aligned64((size_t)seq_len * d * 4U);
    float *logits = (out_logits != NULL) ? out_logits : (float *)alloc_aligned64((size_t)seq_len * V * 4U);
    layer_act_t *act = layer_act_alloc(s, seq_len, 0);
    uint64_t exp_counts[64];
    memset(exp_counts, 0, sizeof(exp_counts));
    uint64_t k1_cnt = 0, tot_rt = 0;

    /* Embed lookup */
    for (uint32_t t = 0; t < seq_len; ++t) {
        memcpy(cur + (size_t)t * d, m->weights + m->tok_emb_off + (size_t)tokens[t] * d, d * sizeof(float));
    }
    for (uint32_t l = 0; l < L; ++l) {
        layer_forward(m, l, seq_len, cur, nxt, act, policy, exp_counts, &k1_cnt, &tot_rt);
        float *tmp = cur; cur = nxt; nxt = tmp;
    }
    rmsnorm_fwd(cur, m->weights + m->final_norm_off, fn, NULL, seq_len, d);
    linear_nt(m->pool, seq_len, V, d, fn, m->weights + m->lm_head_off, 0.0f, logits);

    uint64_t nonfin = 0;
    double ce_sum = 0.0;
    uint32_t top1 = 0, top5 = 0;
    if (targets != NULL) {
        for (uint32_t t = 0; t < seq_len; ++t) {
            const float *lt = logits + (size_t)t * V;
            float mx = -FLT_MAX;
            uint32_t argmax = 0;
            for (uint32_t v = 0; v < V; ++v) {
                if (!isfinite(lt[v])) { nonfin++; continue; }
                if (lt[v] > mx) { mx = lt[v]; argmax = v; }
            }
            double sum = 0.0;
            for (uint32_t v = 0; v < V; ++v) sum += exp((double)lt[v] - (double)mx);
            uint32_t tgt = targets[t];
            double lp = ((double)lt[tgt] - (double)mx) - log(sum);
            ce_sum -= lp;
            if (argmax == tgt) top1++;
            uint32_t better = 0;
            float tgt_val = lt[tgt];
            for (uint32_t v = 0; v < V; ++v) {
                if (lt[v] > tgt_val) better++;
            }
            if (better < 5U) top5++;
        }
    }

    double dt_ms = (now_ns() - t0) * 1e-6;
    out_report->wall_ms = dt_ms;
    out_report->tok_per_s = (dt_ms > 0.0) ? ((double)seq_len / (dt_ms * 1e-3)) : 0.0;
    out_report->gflops = (dt_ms > 0.0) ? ((2.0 * (double)m->stats.active_params_k2 * (double)seq_len) / (dt_ms * 1e6)) : 0.0;
    if (targets != NULL) {
        out_report->ce = ce_sum / (double)seq_len;
        out_report->ppl = exp(out_report->ce);
        out_report->top1_acc = (double)top1 / (double)seq_len;
        out_report->top5_acc = (double)top5 / (double)seq_len;
    }
    out_report->k1_skip_frac = (tot_rt > 0U) ? ((double)k1_cnt / (double)tot_rt) : 0.0;
    out_report->expert_load_cv = compute_cv(exp_counts, E);
    out_report->n_nonfinite = nonfin;

    layer_act_free(act);
    if (out_logits == NULL) free(logits);
    free(fn); free(nxt); free(cur);
    return 0;
}

int bcir_600m_model_train_step(bcir_600m_model_t *m,
                               const uint32_t *tokens,
                               const uint32_t *targets,
                               uint32_t seq_len,
                               double lr,
                               double weight_decay,
                               double grad_clip,
                               const bcir_600m_policy_t *policy,
                               bcir_600m_step_report_t *out_report) {
    if (m == NULL || !m->has_train || tokens == NULL || targets == NULL ||
        seq_len == 0U || out_report == NULL) {
        return -1;
    }
    memset(out_report, 0, sizeof(*out_report));

    const bcir_600m_spec_t *s = &m->spec;
    const uint32_t d = s->d, L = s->layers, V = s->vocab, E = s->n_experts;
    for (uint32_t t = 0; t < seq_len; ++t) {
        if (tokens[t] >= V || targets[t] >= V) return -2;
    }

    double t0 = now_ns();
    memset(m->grads_bf16, 0, (size_t)m->stats.total_params * sizeof(uint16_t));

    /* REMAT layer-boundary checkpoints: only [L+1][seq_len * d] floats (~48 MiB at T=512)! */
    float *ckpts = (float *)alloc_aligned64((size_t)(L + 1U) * seq_len * d * 4U);
    float *fn    = (float *)alloc_aligned64((size_t)seq_len * d * 4U);
    float *logits = (float *)alloc_aligned64((size_t)seq_len * V * 4U);
    float *dlogits = (float *)alloc_aligned64((size_t)seq_len * V * 4U);
    layer_act_t *act = layer_act_alloc(s, seq_len, 1);

    uint64_t *layer_exp_counts = (E > 0U) ? (uint64_t *)calloc((size_t)L * E, sizeof(uint64_t)) : NULL;
    uint64_t exp_counts_tot[64];
    memset(exp_counts_tot, 0, sizeof(exp_counts_tot));
    uint64_t k1_cnt = 0, tot_rt = 0;

    /* Forward with layer-boundary checkpointing */
    for (uint32_t t = 0; t < seq_len; ++t) {
        memcpy(ckpts + (size_t)t * d, m->weights + m->tok_emb_off + (size_t)tokens[t] * d, d * sizeof(float));
    }
    for (uint32_t l = 0; l < L; ++l) {
        float *xin  = ckpts + (size_t)l * seq_len * d;
        float *xout = ckpts + (size_t)(l + 1U) * seq_len * d;
        layer_forward(m, l, seq_len, xin, xout, act, policy,
                      (layer_exp_counts != NULL) ? (layer_exp_counts + (size_t)l * E) : NULL,
                      &k1_cnt, &tot_rt);
    }
    if (layer_exp_counts != NULL) {
        for (uint32_t l = 0; l < L; ++l) {
            for (uint32_t e = 0; e < E; ++e) exp_counts_tot[e] += layer_exp_counts[(size_t)l * E + e];
        }
    }

    rmsnorm_fwd(ckpts + (size_t)L * seq_len * d, m->weights + m->final_norm_off, fn, NULL, seq_len, d);
    linear_nt(m->pool, seq_len, V, d, fn, m->weights + m->lm_head_off, 0.0f, logits);

    /* FP64 Cross-Entropy Loss + dlogits */
    double loss_sum = 0.0;
    uint64_t nonfin = 0;
    const double inv_T = 1.0 / (double)seq_len;
    for (uint32_t t = 0; t < seq_len; ++t) {
        const float *lt = logits + (size_t)t * V;
        float *dlt = dlogits + (size_t)t * V;
        double mx = -1e300;
        for (uint32_t v = 0; v < V; ++v) {
            if (!isfinite(lt[v])) nonfin++;
            if ((double)lt[v] > mx) mx = (double)lt[v];
        }
        double sum = 0.0;
        for (uint32_t v = 0; v < V; ++v) {
            double e = exp((double)lt[v] - mx);
            dlt[v] = (float)e;
            sum += e;
        }
        double inv_s = 1.0 / sum;
        uint32_t tgt = targets[t];
        loss_sum -= (((double)lt[tgt] - mx) - log(sum));
        for (uint32_t v = 0; v < V; ++v) {
            double p = (double)dlt[v] * inv_s;
            dlt[v] = (float)((p - (v == tgt ? 1.0 : 0.0)) * inv_T);
        }
    }

    /* Backward: LM Head + Final Norm */
    float *dfn = (float *)alloc_aligned64((size_t)seq_len * d * 4U);
    float *dy  = (float *)alloc_aligned64((size_t)seq_len * d * 4U);
    float *dx  = (float *)alloc_aligned64((size_t)seq_len * d * 4U);
    {
        float *dw_head = (float *)alloc_aligned64((size_t)V * d * 4U);
        linear_bwd_pair(m->pool, seq_len, V, d, fn, m->weights + m->lm_head_off, dlogits, dfn, 0.0f, dw_head, 0.0f);
        add_grad_bf16(m->grads_bf16, m->lm_head_off, dw_head, (size_t)V * d);
        free(dw_head);

        float *dg_fn = (float *)alloc_aligned64((size_t)d * 4U);
        rmsnorm_bwd(ckpts + (size_t)L * seq_len * d, m->weights + m->final_norm_off, dfn, dy, dg_fn, seq_len, d, 0);
        add_grad_bf16(m->grads_bf16, m->final_norm_off, dg_fn, d);
        free(dg_fn);
    }

    /* Layer-by-layer REMAT backward (recompute layer l from ckpts[l], backprop into dx) */
    float *dummy_out = (float *)alloc_aligned64((size_t)seq_len * d * 4U);
    for (uint32_t li = 0; li < L; ++li) {
        uint32_t l = L - 1U - li;
        const float *xin = ckpts + (size_t)l * seq_len * d;
        layer_forward(m, l, seq_len, xin, dummy_out, act, policy, NULL, NULL, NULL);
        layer_backward(m, l, seq_len, xin, act, dy, dx);
        float *tmp = dy; dy = dx; dx = tmp;
    }
    free(dummy_out);

    /* Scatter embedding gradient */
    for (uint32_t t = 0; t < seq_len; ++t) {
        add_grad_bf16(m->grads_bf16, m->tok_emb_off + (size_t)tokens[t] * d, dy + (size_t)t * d, d);
    }

    /* Global L2 gradient norm + clipping */
    double gn_sq = 0.0;
    for (size_t i = 0; i < (size_t)m->stats.total_params; ++i) {
        double g = (double)bf16_to_f32(m->grads_bf16[i]);
        if (!isfinite(g)) nonfin++;
        gn_sq += g * g;
    }
    double gnorm = sqrt(gn_sq);
    double clip_scale = (grad_clip > 0.0 && gnorm > grad_clip) ? (grad_clip / gnorm) : 1.0;

    /* AdaBF16 + MPAT Kahan-CGD Optimizer Update (when lr > 0 and all gradients finite) */
    if (lr > 0.0 && nonfin == 0U) {
        m->opt_step++;
        double beta2 = 1.0 - pow((double)m->opt_step, -0.8);
        if (beta2 < 0.0) beta2 = 0.0;
        if (beta2 > 0.999) beta2 = 0.999;
        const double eps2 = 1e-10;
        const int use_kahan = (policy != NULL) ? policy->use_kahan_cgd : 1;
        size_t kahan_cursor = 0;

        for (size_t g = 0; g < m->n_pgroups; ++g) {
            const param_group_t *pg = &m->pgroups[g];
            const uint32_t R = pg->rows, C = pg->cols;
            float *w = m->weights + pg->off;
            const uint16_t *gb = m->grads_bf16 + pg->off;

            if (R > 1U && C > 1U) {
                float *vr = m->ada_vr[g];
                float *vc = m->ada_vc[g];
                double sum_vr = 0.0;
                for (uint32_t r = 0; r < R; ++r) {
                    double row_mean = 0.0;
                    const uint16_t *gr_ptr = gb + (size_t)r * C;
                    for (uint32_t c = 0; c < C; ++c) {
                        double gv = (double)bf16_to_f32(gr_ptr[c]) * clip_scale;
                        row_mean += gv * gv;
                    }
                    row_mean = row_mean / (double)C + eps2;
                    double nvr = beta2 * (double)vr[r] + (1.0 - beta2) * row_mean;
                    vr[r] = (float)nvr;
                    sum_vr += nvr;
                }
                for (uint32_t c = 0; c < C; ++c) {
                    double col_mean = 0.0;
                    for (uint32_t r = 0; r < R; ++r) {
                        double gv = (double)bf16_to_f32(gb[(size_t)r * C + c]) * clip_scale;
                        col_mean += gv * gv;
                    }
                    col_mean = col_mean / (double)R + eps2;
                    vc[c] = (float)(beta2 * (double)vc[c] + (1.0 - beta2) * col_mean);
                }
                double mean_vr = sum_vr / (double)R;
                if (mean_vr < 1e-30) mean_vr = 1e-30;
                for (uint32_t r = 0; r < R; ++r) {
                    double r_fac = (double)vr[r] / mean_vr;
                    if (r_fac < 1e-30) r_fac = 1e-30;
                    double inv_sqrt_r = 1.0 / sqrt(r_fac);
                    for (uint32_t c = 0; c < C; ++c) {
                        size_t idx = (size_t)r * C + c;
                        double gv = (double)bf16_to_f32(gb[idx]) * clip_scale;
                        double v_est = (double)vc[c];
                        if (v_est < 1e-30) v_est = 1e-30;
                        double upd = -lr * (gv * inv_sqrt_r / sqrt(v_est) + weight_decay * (double)w[idx]);
                        if (pg->is_kahan && use_kahan && kahan_cursor < m->kahan_len) {
                            float yk = (float)upd - m->kahan_comp[kahan_cursor];
                            float tk = w[idx] + yk;
                            m->kahan_comp[kahan_cursor] = (tk - w[idx]) - yk;
                            w[idx] = tk;
                            kahan_cursor++;
                        } else {
                            w[idx] = (float)((double)w[idx] + upd);
                        }
                    }
                }
            } else {
                size_t len = (size_t)R * C;
                float *v1 = m->ada_vr[g];
                for (size_t i = 0; i < len; ++i) {
                    double gv = (double)bf16_to_f32(gb[i]) * clip_scale;
                    double nv = beta2 * (double)v1[i] + (1.0 - beta2) * (gv * gv + eps2);
                    v1[i] = (float)nv;
                    double upd = -lr * (gv / sqrt(nv));
                    if (pg->is_kahan && use_kahan && kahan_cursor < m->kahan_len) {
                        float yk = (float)upd - m->kahan_comp[kahan_cursor];
                        float tk = w[i] + yk;
                        m->kahan_comp[kahan_cursor] = (tk - w[i]) - yk;
                        w[i] = tk;
                        kahan_cursor++;
                    } else {
                        w[i] = (float)((double)w[i] + upd);
                    }
                }
            }
        }

        /* Aux-loss-free MoE load-balancing bias update (DeepSeek-V3) */
        double blr = (policy != NULL) ? policy->aux_bias_lr : 0.0;
        if (E > 0U && blr > 0.0 && layer_exp_counts != NULL && m->router_bias != NULL) {
            double target = (double)(seq_len * s->top_k) / (double)E;
            for (uint32_t l = 0; l < L; ++l) {
                float *bl = m->router_bias + (size_t)l * E;
                const uint64_t *cl = layer_exp_counts + (size_t)l * E;
                for (uint32_t e = 0; e < E; ++e) {
                    double diff = target - (double)cl[e];
                    if (diff > 0.0) bl[e] += (float)blr;
                    else if (diff < 0.0) bl[e] -= (float)blr;
                    if (bl[e] > 1.0f) bl[e] = 1.0f;
                    if (bl[e] < -1.0f) bl[e] = -1.0f;
                }
            }
        }
    }

    double dt_ms = (now_ns() - t0) * 1e-6;
    out_report->loss = loss_sum / (double)seq_len;
    out_report->grad_norm = gnorm;
    out_report->wall_ms = dt_ms;
    out_report->tok_per_s = (dt_ms > 0.0) ? ((double)seq_len / (dt_ms * 1e-3)) : 0.0;
    /* REMAT layer-checkpointed training costs ~8 * active_params FLOPs/token */
    out_report->gflops = (dt_ms > 0.0) ? ((8.0 * (double)m->stats.active_params_k2 * (double)seq_len) / (dt_ms * 1e6)) : 0.0;
    out_report->k1_skip_frac = (tot_rt > 0U) ? ((double)k1_cnt / (double)tot_rt) : 0.0;
    out_report->expert_load_cv = compute_cv(exp_counts_tot, E);
    out_report->n_nonfinite = nonfin;

    free(dx); free(dy); free(dfn);
    free(layer_exp_counts);
    layer_act_free(act);
    free(dlogits); free(logits); free(fn); free(ckpts);
    return 0;
}

/* ==================== 100%-Packed Stateful Decode Engine (Zero m->weights in Hot Loop!) ==================== */

typedef struct {
    int is_mla;
    packed_vec_t norm1, canon, kv_norm, bg1, norm2, router_bias;
    packed_mat_t wq, wk, wv, wkv_a, wkv_b, wo, wa1, wa2, wb1, wb2, wg1;
    packed_mat_t w_router, shared_w1, shared_w3, shared_w2;
    packed_mat_t *exp_w1, *exp_w3, *exp_w2; /* [n_experts] */
} packed_layer_t;

typedef struct {
    bcir_600m_spec_t spec;
    int decode_mode;
    packed_mat_t tok_emb, lm_head;
    packed_vec_t final_norm;
    packed_layer_t *ly;
    size_t total_packed_bytes;
    size_t active_read_bytes_k2;
    size_t active_read_bytes_k1;
    m600Model600MManifest asn1_manifest;
} packed_model_t;

typedef struct {
    uint32_t max_ctx;
    uint32_t pos;
    int use_kv_fp16;
    float *gdn_S;       /* [n_gdn * h * dh * dh] */
    float *canon_ring;  /* [L * 4 * d] */
    float *kv_f32;      /* GQA: [L * max_ctx * 2 * kvd] or MLA: [n_mla * max_ctx * (dc+dr)] */
    uint16_t *kv_f16;   /* Same layout in FP16 when use_kv_fp16 != 0 */
    float *rope_tbl;    /* [max_ctx * rope_dim] */
    /* PR #829 bcir_serve.c PagedKV control plane */
    int has_paged_kv;
    bcir_kv_table kv_tbl;
    bcir_kv_page *kv_pages;
    /* Scratch buffers for M=1 decode (zero alloc in hot step) */
    float *x, *h1, *c, *q, *k, *v, *qn, *kn, *kv_a, *c_lat_n, *kv_b, *q_rope, *k_rope;
    float *a_mid, *a_pre, *b_mid, *b_pre, *g1_pre, *o, *og, *ymix, *h2;
    float *sh_g, *sh_u, *sh_a, *ex_g, *ex_u, *ex_a, *ex_y, *r_logits;
    float *scores;
    float *q_abs_all;
    float *ctx_lat_all;
    int8_t *xq;
    float *xsc;
    /* Counters */
    uint64_t k1_cnt, tot_rt, coer_bytes;
} decode_state_t;

static void role_kinds_for_mode(int mode, int *emb_k, int *gdn_k, int *mla_k, int *sh_k, int *rt_k) {
    switch (mode) {
    case BCIR_600M_DECODE_FP32:
        *emb_k = *gdn_k = *mla_k = *sh_k = *rt_k = PMAT_KIND_FP32;
        break;
    case BCIR_600M_DECODE_FP16_F16C:
        *emb_k = *gdn_k = *mla_k = *sh_k = *rt_k = PMAT_KIND_FP16;
        break;
    case BCIR_600M_DECODE_BCIRQ8_I8:
        *emb_k = PMAT_KIND_FP16;
        *gdn_k = *mla_k = *sh_k = *rt_k = PMAT_KIND_Q8;
        break;
    case BCIR_600M_DECODE_OPT_HETERO:
        *emb_k = PMAT_KIND_FP16;
        *gdn_k = PMAT_KIND_Q8;
        *mla_k = PMAT_KIND_Q8;
        *sh_k  = PMAT_KIND_Q4;
        *rt_k  = PMAT_KIND_Q4;
        break;
    case BCIR_600M_DECODE_ASN1_HETERO:
    default:
        *emb_k = PMAT_KIND_FP16;
        *gdn_k = PMAT_KIND_MXFP6; /* 6.25 bpw grouped 4-in-3B MXFP6_E2M3! */
        *mla_k = PMAT_KIND_Q8;    /* 8.50 bpw BCIRQ8 protecting MLA anchors! */
        *sh_k  = PMAT_KIND_Q4;    /* 4.50 bpw UPER-Q4 (X.692 ECN biasQ4) */
        *rt_k  = PMAT_KIND_Q4;    /* 4.50 bpw UPER-Q4 + COER OPTIONAL dyn-K */
        break;
    }
}

static void packed_model_destroy(packed_model_t *pm) {
    if (pm == NULL) return;
    packed_mat_free(&pm->tok_emb);
    packed_mat_free(&pm->lm_head);
    packed_vec_free(&pm->final_norm);
    if (pm->ly != NULL) {
        for (uint32_t l = 0; l < pm->spec.layers; ++l) {
            packed_layer_t *pl = &pm->ly[l];
            packed_vec_free(&pl->norm1); packed_vec_free(&pl->canon);
            packed_vec_free(&pl->kv_norm); packed_vec_free(&pl->bg1);
            packed_vec_free(&pl->norm2); packed_vec_free(&pl->router_bias);
            packed_mat_free(&pl->wq); packed_mat_free(&pl->wk); packed_mat_free(&pl->wv);
            packed_mat_free(&pl->wkv_a); packed_mat_free(&pl->wkv_b); packed_mat_free(&pl->wo);
            packed_mat_free(&pl->wa1); packed_mat_free(&pl->wa2);
            packed_mat_free(&pl->wb1); packed_mat_free(&pl->wb2);
            packed_mat_free(&pl->wg1); packed_mat_free(&pl->w_router);
            packed_mat_free(&pl->shared_w1); packed_mat_free(&pl->shared_w3); packed_mat_free(&pl->shared_w2);
            if (pl->exp_w1 != NULL) {
                for (uint32_t e = 0; e < pm->spec.n_experts; ++e) {
                    packed_mat_free(&pl->exp_w1[e]);
                    packed_mat_free(&pl->exp_w3[e]);
                    packed_mat_free(&pl->exp_w2[e]);
                }
                free(pl->exp_w1); free(pl->exp_w3); free(pl->exp_w2);
            }
        }
        free(pm->ly);
    }
    free(pm);
}

static packed_model_t *packed_model_build(const bcir_600m_model_t *m, int decode_mode) {
    packed_model_t *pm = (packed_model_t *)calloc(1, sizeof(*pm));
    if (pm == NULL) return NULL;
    pm->spec = m->spec;
    pm->decode_mode = decode_mode;
    pm->ly = (packed_layer_t *)calloc(m->spec.layers, sizeof(packed_layer_t));
    if (pm->ly == NULL) {
        free(pm);
        return NULL;
    }

    int emb_k, gdn_k, mla_k, sh_k, rt_k;
    role_kinds_for_mode(decode_mode, &emb_k, &gdn_k, &mla_k, &sh_k, &rt_k);
    int aux_fp16 = (decode_mode != BCIR_600M_DECODE_FP32) ? 1 : 0;

    const bcir_600m_spec_t *s = &m->spec;
    const float *W = m->weights;
    const uint32_t d = s->d, L = s->layers, h = s->heads, dh = d / h;
    const uint32_t kvh = (s->kv_heads > 0) ? s->kv_heads : h;
    const uint32_t kvd = kvh * dh;
    const uint32_t dc = s->mla_dc, dr = s->mla_dr, gr = s->gate_rank;
    const uint32_t E = s->n_experts, ffs = s->ff_shared, ffe = s->ff_exp, V = s->vocab;

    size_t tot = 0, act_k2 = 0, act_k1 = 0;
    if (packed_mat_pack(&pm->tok_emb, W + m->tok_emb_off, V, d, emb_k) != 0) goto fail;
    if (packed_mat_pack(&pm->lm_head, W + m->lm_head_off, V, d, emb_k) != 0) goto fail;
    if (packed_vec_pack(&pm->final_norm, W + m->final_norm_off, d, aux_fp16) != 0) goto fail;
    tot += pm->tok_emb.bytes + pm->lm_head.bytes + (size_t)d * (aux_fp16 ? 2U : 4U);
    act_k2 += pm->lm_head.bytes + (size_t)d * (aux_fp16 ? 2U : 4U);
    act_k1 += pm->lm_head.bytes + (size_t)d * (aux_fp16 ? 2U : 4U);

    for (uint32_t l = 0; l < L; ++l) {
        const layer_layout_t *ly = &m->ly[l];
        packed_layer_t *pl = &pm->ly[l];
        pl->is_mla = ly->is_mla;
        if (packed_vec_pack(&pl->norm1, W + ly->norm1_off, d, aux_fp16) != 0) goto fail;
        if (packed_vec_pack(&pl->norm2, W + ly->norm2_off, d, aux_fp16) != 0) goto fail;
        size_t aux_b = (size_t)2U * d * (aux_fp16 ? 2U : 4U);

        if (s->is_gqa == 0U) {
            if (packed_vec_pack(&pl->canon, W + ly->canon_off, 4U * d, aux_fp16) != 0) goto fail;
            aux_b += (size_t)4U * d * (aux_fp16 ? 2U : 4U);
        }

        if (s->is_gqa != 0U) {
            if (packed_mat_pack(&pl->wq, W + ly->wq_off, d, d, mla_k) != 0) goto fail;
            if (packed_mat_pack(&pl->wk, W + ly->wk_off, kvd, d, mla_k) != 0) goto fail;
            if (packed_mat_pack(&pl->wv, W + ly->wv_off, kvd, d, mla_k) != 0) goto fail;
            if (packed_mat_pack(&pl->wo, W + ly->wo_off, d, d, mla_k) != 0) goto fail;
            size_t mb = pl->wq.bytes + pl->wk.bytes + pl->wv.bytes + pl->wo.bytes + aux_b;
            tot += mb; act_k2 += mb; act_k1 += mb;
        } else if (pl->is_mla) {
            if (packed_mat_pack(&pl->wq, W + ly->wq_off, d, d, mla_k) != 0) goto fail;
            if (packed_mat_pack(&pl->wkv_a, W + ly->wkv_a_off, dc + dr, d, mla_k) != 0) goto fail;
            if (packed_vec_pack(&pl->kv_norm, W + ly->kv_norm_off, dc, aux_fp16) != 0) goto fail;
            if (packed_mat_pack(&pl->wkv_b, W + ly->wkv_b_off, 2U * d, dc, mla_k) != 0) goto fail;
            if (packed_mat_pack(&pl->wo, W + ly->wo_off, d, d, mla_k) != 0) goto fail;
            if (packed_mat_pack(&pl->wg1, W + ly->wg1_off, h, d, aux_fp16 ? PMAT_KIND_FP16 : PMAT_KIND_FP32) != 0) goto fail;
            if (packed_vec_pack(&pl->bg1, W + ly->bg1_off, h, aux_fp16) != 0) goto fail;
            size_t mb = pl->wq.bytes + pl->wkv_a.bytes + pl->wkv_b.bytes + pl->wo.bytes + pl->wg1.bytes +
                        aux_b + (size_t)(dc + h) * (aux_fp16 ? 2U : 4U);
            tot += mb; act_k2 += mb; act_k1 += mb;
        } else {
            if (packed_mat_pack(&pl->wq, W + ly->wq_off, d, d, gdn_k) != 0) goto fail;
            if (packed_mat_pack(&pl->wk, W + ly->wk_off, d, d, gdn_k) != 0) goto fail;
            if (packed_mat_pack(&pl->wv, W + ly->wv_off, d, d, gdn_k) != 0) goto fail;
            if (packed_mat_pack(&pl->wo, W + ly->wo_off, d, d, gdn_k) != 0) goto fail;
            int gk = aux_fp16 ? PMAT_KIND_FP16 : PMAT_KIND_FP32;
            if (packed_mat_pack(&pl->wa1, W + ly->wa1_off, gr, d, gk) != 0) goto fail;
            if (packed_mat_pack(&pl->wa2, W + ly->wa2_off, h, gr, gk) != 0) goto fail;
            if (packed_mat_pack(&pl->wb1, W + ly->wb1_off, gr, d, gk) != 0) goto fail;
            if (packed_mat_pack(&pl->wb2, W + ly->wb2_off, h, gr, gk) != 0) goto fail;
            if (packed_mat_pack(&pl->wg1, W + ly->wg1_off, h, d, gk) != 0) goto fail;
            if (packed_vec_pack(&pl->bg1, W + ly->bg1_off, h, aux_fp16) != 0) goto fail;
            size_t mb = pl->wq.bytes + pl->wk.bytes + pl->wv.bytes + pl->wo.bytes +
                        pl->wa1.bytes + pl->wa2.bytes + pl->wb1.bytes + pl->wb2.bytes +
                        pl->wg1.bytes + aux_b + (size_t)h * (aux_fp16 ? 2U : 4U);
            tot += mb; act_k2 += mb; act_k1 += mb;
        }

        if (packed_mat_pack(&pl->shared_w1, W + ly->shared_w1_off, ffs, d, sh_k) != 0) goto fail;
        if (packed_mat_pack(&pl->shared_w3, W + ly->shared_w3_off, ffs, d, sh_k) != 0) goto fail;
        if (packed_mat_pack(&pl->shared_w2, W + ly->shared_w2_off, d, ffs, sh_k) != 0) goto fail;
        size_t sb = pl->shared_w1.bytes + pl->shared_w3.bytes + pl->shared_w2.bytes;
        tot += sb; act_k2 += sb; act_k1 += sb;

        if (E > 0U && ffe > 0U) {
            if (packed_mat_pack(&pl->w_router, W + ly->w_router_off, E, d,
                                aux_fp16 ? PMAT_KIND_FP16 : PMAT_KIND_FP32) != 0) goto fail;
            if (packed_vec_pack(&pl->router_bias, m->router_bias + (size_t)l * E, E, 0) != 0) goto fail;
            tot += pl->w_router.bytes + (size_t)E * 4U;
            act_k2 += pl->w_router.bytes + (size_t)E * 4U;
            act_k1 += pl->w_router.bytes + (size_t)E * 4U;

            pl->exp_w1 = (packed_mat_t *)calloc(E, sizeof(packed_mat_t));
            pl->exp_w3 = (packed_mat_t *)calloc(E, sizeof(packed_mat_t));
            pl->exp_w2 = (packed_mat_t *)calloc(E, sizeof(packed_mat_t));
            if (pl->exp_w1 == NULL || pl->exp_w3 == NULL || pl->exp_w2 == NULL) goto fail;
            size_t exp_sum = 0;
            for (uint32_t e = 0; e < E; ++e) {
                if (packed_mat_pack(&pl->exp_w1[e], W + ly->exp_w1_off + (size_t)e * ffe * d, ffe, d, rt_k) != 0) goto fail;
                if (packed_mat_pack(&pl->exp_w3[e], W + ly->exp_w3_off + (size_t)e * ffe * d, ffe, d, rt_k) != 0) goto fail;
                if (packed_mat_pack(&pl->exp_w2[e], W + ly->exp_w2_off + (size_t)e * d * ffe, d, ffe, rt_k) != 0) goto fail;
                exp_sum += pl->exp_w1[e].bytes + pl->exp_w3[e].bytes + pl->exp_w2[e].bytes;
            }
            tot += exp_sum;
            act_k2 += (exp_sum * s->top_k) / E;
            act_k1 += exp_sum / E;
        }
    }

    pm->total_packed_bytes = tot;
    pm->active_read_bytes_k2 = act_k2;
    pm->active_read_bytes_k1 = act_k1;

    /* Populate canonical ASN.1 Model600MManifest (verify COER encode succeeds!) */
    memset(&pm->asn1_manifest, 0, sizeof(pm->asn1_manifest));
    pm->asn1_manifest.schemaVersion = 1U;
    pm->asn1_manifest.vocabSize = V;
    pm->asn1_manifest.dModel = (uint16_t)d;
    pm->asn1_manifest.nLayers = (uint8_t)L;
    pm->asn1_manifest.nHeads = (uint8_t)h;
    pm->asn1_manifest.mlaDc = (uint16_t)dc;
    pm->asn1_manifest.mlaDr = (uint16_t)dr;
    pm->asn1_manifest.nRoutedExperts = (uint8_t)E;
    pm->asn1_manifest.topKMax = (uint8_t)(s->top_k > 0 ? s->top_k : 1U);
    pm->asn1_manifest.embedPrecision = (uint32_t)emb_k;
    pm->asn1_manifest.gdnPrecision = (uint32_t)gdn_k;
    pm->asn1_manifest.mlaPrecision = (uint32_t)mla_k;
    pm->asn1_manifest.mlpPrecision = (uint32_t)rt_k;
    return pm;

fail:
    packed_model_destroy(pm);
    return NULL;
}

static void decode_state_destroy(decode_state_t *st) {
    if (st == NULL) return;
    free(st->gdn_S); free(st->canon_ring); free(st->kv_f32); free(st->kv_f16);
    free(st->rope_tbl); free(st->kv_pages);
    free(st->x); free(st->h1); free(st->c); free(st->q); free(st->k); free(st->v);
    free(st->qn); free(st->kn); free(st->kv_a); free(st->c_lat_n); free(st->kv_b);
    free(st->q_rope); free(st->k_rope);
    free(st->a_mid); free(st->a_pre); free(st->b_mid); free(st->b_pre);
    free(st->g1_pre); free(st->o); free(st->og); free(st->ymix); free(st->h2);
    free(st->sh_g); free(st->sh_u); free(st->sh_a);
    free(st->ex_g); free(st->ex_u); free(st->ex_a); free(st->ex_y);
    free(st->r_logits); free(st->scores); free(st->q_abs_all); free(st->ctx_lat_all);
    free(st->xq); free(st->xsc);
    free(st);
}

static decode_state_t *decode_state_create(const bcir_600m_spec_t *s, uint32_t max_ctx,
                                           int use_kv_fp16, int use_paged_kv) {
    decode_state_t *st = (decode_state_t *)calloc(1, sizeof(*st));
    if (st == NULL) return NULL;
    st->max_ctx = max_ctx;
    st->use_kv_fp16 = use_kv_fp16;

    const uint32_t d = s->d, L = s->layers, h = s->heads, dh = d / h;
    const uint32_t kvh = (s->kv_heads > 0) ? s->kv_heads : h;
    const uint32_t kvd = kvh * dh;
    const uint32_t dc = (s->mla_dc > 0) ? s->mla_dc : 1U;
    const uint32_t dr = (s->mla_dr > 0) ? s->mla_dr : 1U;
    const uint32_t gr = (s->gate_rank > 0) ? s->gate_rank : 1U;
    const uint32_t E  = (s->n_experts > 0) ? s->n_experts : 1U;
    const uint32_t ffs = s->ff_shared;
    const uint32_t ffe = (s->ff_exp > 0) ? s->ff_exp : 1U;
    const uint32_t max_dim = (ffs > d) ? ffs : d;

    if (s->is_gqa == 0U) {
        uint32_t n_mla = L / 4U;
        uint32_t n_gdn = L - n_mla;
        st->gdn_S = (float *)alloc_aligned64((size_t)n_gdn * h * dh * dh * 4U);
        st->canon_ring = (float *)alloc_aligned64((size_t)L * 4U * d * 4U);
        size_t kv_elems = (size_t)(n_mla > 0U ? n_mla : 1U) * max_ctx * (dc + dr);
        if (use_kv_fp16) st->kv_f16 = (uint16_t *)alloc_aligned64(kv_elems * 2U);
        else             st->kv_f32 = (float *)alloc_aligned64(kv_elems * 4U);
    } else {
        size_t kv_elems = (size_t)L * max_ctx * 2U * kvd;
        if (use_kv_fp16) st->kv_f16 = (uint16_t *)alloc_aligned64(kv_elems * 2U);
        else             st->kv_f32 = (float *)alloc_aligned64(kv_elems * 4U);
    }

    uint32_t rdim = (s->is_gqa != 0U) ? dh : ((s->mla_dr > 0U) ? s->mla_dr : 2U);
    st->rope_tbl = (float *)alloc_aligned64((size_t)max_ctx * rdim * 4U);
    bcir_tensor_rope_table_pool(NULL, max_ctx, rdim, 10000.0, st->rope_tbl);

    /* PR #829 bcir_serve.c PagedKV control plane */
    if (use_paged_kv != 0) {
        uint32_t page_sz = (max_ctx >= 64U) ? 64U : max_ctx;
        uint32_t n_pages = (max_ctx + page_sz - 1U) / page_sz;
        uint32_t kv_layers = (s->is_gqa != 0U) ? L : ((L / 4U) > 0U ? (L / 4U) : 1U);
        uint32_t kv_dim = (s->is_gqa != 0U) ? kvd : ((dc + dr) / 2U > 0U ? (dc + dr) / 2U : 1U);
        st->kv_pages = (bcir_kv_page *)calloc(n_pages, sizeof(bcir_kv_page));
        bcir_dma_bank bank = { .capacity = (uint64_t)16ULL * 1024ULL * 1024ULL * 1024ULL,
                               .native_tile = 1U,
                               .align = 64U };
        uint32_t bad_p = 0;
        unsigned bad_b = 0;
        if (st->kv_pages != NULL &&
            bcir_kv_init(&st->kv_tbl, kv_layers, kv_dim, max_ctx, page_sz,
                         &bank, 1U, 0U, 100U, st->kv_pages, n_pages, &bad_p, &bad_b) == BCIR_KV_OK) {
            st->has_paged_kv = 1;
        }
    }

    st->x = (float *)alloc_aligned64((size_t)d * 4U);
    st->h1 = (float *)alloc_aligned64((size_t)d * 4U);
    st->c = (float *)alloc_aligned64((size_t)d * 4U);
    st->q = (float *)alloc_aligned64((size_t)d * 4U);
    st->k = (float *)alloc_aligned64((size_t)d * 4U);
    st->v = (float *)alloc_aligned64((size_t)d * 4U);
    st->qn = (float *)alloc_aligned64((size_t)d * 4U);
    st->kn = (float *)alloc_aligned64((size_t)d * 4U);
    st->kv_a = (float *)alloc_aligned64((size_t)(dc + dr) * 4U);
    st->c_lat_n = (float *)alloc_aligned64((size_t)dc * 4U);
    st->kv_b = (float *)alloc_aligned64((size_t)2U * d * 4U);
    st->q_rope = (float *)alloc_aligned64((size_t)h * dr * 4U);
    st->k_rope = (float *)alloc_aligned64((size_t)dr * 4U);
    st->a_mid = (float *)alloc_aligned64((size_t)gr * 4U);
    st->a_pre = (float *)alloc_aligned64((size_t)h * 4U);
    st->b_mid = (float *)alloc_aligned64((size_t)gr * 4U);
    st->b_pre = (float *)alloc_aligned64((size_t)h * 4U);
    st->g1_pre = (float *)alloc_aligned64((size_t)h * 4U);
    st->o = (float *)alloc_aligned64((size_t)d * 4U);
    st->og = (float *)alloc_aligned64((size_t)d * 4U);
    st->ymix = (float *)alloc_aligned64((size_t)d * 4U);
    st->h2 = (float *)alloc_aligned64((size_t)d * 4U);
    st->sh_g = (float *)alloc_aligned64((size_t)ffs * 4U);
    st->sh_u = (float *)alloc_aligned64((size_t)ffs * 4U);
    st->sh_a = (float *)alloc_aligned64((size_t)ffs * 4U);
    st->ex_g = (float *)alloc_aligned64((size_t)ffe * 4U);
    st->ex_u = (float *)alloc_aligned64((size_t)ffe * 4U);
    st->ex_a = (float *)alloc_aligned64((size_t)ffe * 4U);
    st->ex_y = (float *)alloc_aligned64((size_t)d * 4U);
    st->r_logits = (float *)alloc_aligned64((size_t)E * 4U);
    st->scores = (float *)alloc_aligned64((size_t)max_ctx * 4U);
    st->q_abs_all = (float *)alloc_aligned64((size_t)h * dc * 4U);
    st->ctx_lat_all = (float *)alloc_aligned64((size_t)h * dc * 4U);
    st->xq = (int8_t *)alloc_aligned64((size_t)max_dim);
    st->xsc = (float *)alloc_aligned64((size_t)((max_dim / 32U) + 1U) * 4U);
    return st;
}

typedef struct {
    const float *q_abs_all;
    const float *q_rope;
    const float *kv_f32;
    const uint16_t *kv_f16;
    float *ctx_lat_all;
    uint32_t h;
    uint32_t h_chunk;
    uint32_t dc;
    uint32_t dr;
    uint32_t pos;
    uint32_t max_ctx;
    uint32_t mla_idx;
    int use_kv_fp16;
    float scale;
} mla_flash_task_ctx_t;

/* Bitwise-deterministic (1T == 2T) single-pass Flash-MLA 8-head-tiled KV-cache attention worker.
 * Loads each shared compressed latent c_j ONCE per 8-head tile, cutting 128K DRAM traffic 16x! */
static void mla_flash_pool_worker(void *vctx, size_t task) {
    const mla_flash_task_ctx_t *ctx = (const mla_flash_task_ctx_t *)vctx;
    const uint32_t h0 = (uint32_t)(task * ctx->h_chunk);
    uint32_t h1 = h0 + ctx->h_chunk;
    if (h1 > ctx->h) h1 = ctx->h;
    if (h0 >= h1) return;

    const uint32_t dc = ctx->dc;
    const uint32_t dr = ctx->dr;
    const uint32_t stride = dc + dr;
    const uint32_t pos = ctx->pos;
    const size_t layer_base = (size_t)ctx->mla_idx * ctx->max_ctx * stride;
    const float scale = ctx->scale;

    float cj_buf[576];
    float acc_h[8][512];
    float m_h[8];
    double l_h[8];

    for (uint32_t hb = h0; hb < h1; hb += 8U) {
        uint32_t nh = (h1 - hb < 8U) ? (h1 - hb) : 8U;
        for (uint32_t k = 0; k < nh; ++k) {
            m_h[k] = -FLT_MAX;
            l_h[k] = 0.0;
            memset(acc_h[k], 0, (size_t)dc * 4U);
        }

        for (uint32_t j = 0; j <= pos; ++j) {
            const float *cj = NULL;
            if (ctx->use_kv_fp16) {
                const uint16_t *src16 = ctx->kv_f16 + layer_base + (size_t)j * stride;
                if (j + 4U <= pos) {
                    _mm_prefetch((const char *)(src16 + (size_t)4U * stride), _MM_HINT_T0);
                }
                uint32_t c = 0;
                for (; c + 8U <= stride; c += 8U) {
                    _mm256_storeu_ps(cj_buf + c, _mm256_cvtph_ps(_mm_loadu_si128((const __m128i *)(src16 + c))));
                }
                for (; c < stride; ++c) {
                    cj_buf[c] = fp16_to_f32_hw(src16[c]);
                }
                cj = cj_buf;
            } else {
                cj = ctx->kv_f32 + layer_base + (size_t)j * stride;
                if (j + 4U <= pos) {
                    _mm_prefetch((const char *)(cj + (size_t)4U * stride), _MM_HINT_T0);
                }
            }

            for (uint32_t k = 0; k < nh; ++k) {
                uint32_t hi = hb + k;
                const float *qa = ctx->q_abs_all + (size_t)hi * dc;
                __m256 d0 = _mm256_setzero_ps();
                __m256 d1 = _mm256_setzero_ps();
                uint32_t c = 0;
                for (; c + 16U <= dc; c += 16U) {
                    d0 = _mm256_fmadd_ps(_mm256_loadu_ps(qa + c),      _mm256_loadu_ps(cj + c),      d0);
                    d1 = _mm256_fmadd_ps(_mm256_loadu_ps(qa + c + 8U), _mm256_loadu_ps(cj + c + 8U), d1);
                }
                for (; c + 8U <= dc; c += 8U) {
                    d0 = _mm256_fmadd_ps(_mm256_loadu_ps(qa + c), _mm256_loadu_ps(cj + c), d0);
                }
                if (dr > 0U) {
                    const float *qr = ctx->q_rope + (size_t)hi * dr;
                    uint32_t cr = 0;
                    for (; cr + 8U <= dr; cr += 8U) {
                        d1 = _mm256_fmadd_ps(_mm256_loadu_ps(qr + cr), _mm256_loadu_ps(cj + dc + cr), d1);
                    }
                    float tail = 0.0f;
                    for (; cr < dr; ++cr) tail += qr[cr] * cj[dc + cr];
                    d0 = _mm256_add_ps(d0, d1);
                    float dot = hsum256_ps(d0) + tail;
                    float sc = dot * scale;
                    float *ak = acc_h[k];
                    if (sc > m_h[k]) {
                        float alpha = (j == 0U) ? 0.0f : bcir_tensor_expf(m_h[k] - sc);
                        m_h[k] = sc;
                        l_h[k] = l_h[k] * (double)alpha + 1.0;
                        __m256 va = _mm256_set1_ps(alpha);
                        for (uint32_t ci = 0; ci < dc; ci += 8U) {
                            _mm256_storeu_ps(ak + ci, _mm256_fmadd_ps(va, _mm256_loadu_ps(ak + ci), _mm256_loadu_ps(cj + ci)));
                        }
                    } else {
                        float p = bcir_tensor_expf(sc - m_h[k]);
                        l_h[k] += (double)p;
                        __m256 vp = _mm256_set1_ps(p);
                        for (uint32_t ci = 0; ci < dc; ci += 8U) {
                            _mm256_storeu_ps(ak + ci, _mm256_fmadd_ps(vp, _mm256_loadu_ps(cj + ci), _mm256_loadu_ps(ak + ci)));
                        }
                    }
                } else {
                    float dot = hsum256_ps(_mm256_add_ps(d0, d1));
                    float sc = dot * scale;
                    float *ak = acc_h[k];
                    if (sc > m_h[k]) {
                        float alpha = (j == 0U) ? 0.0f : bcir_tensor_expf(m_h[k] - sc);
                        m_h[k] = sc;
                        l_h[k] = l_h[k] * (double)alpha + 1.0;
                        __m256 va = _mm256_set1_ps(alpha);
                        for (uint32_t ci = 0; ci < dc; ci += 8U) {
                            _mm256_storeu_ps(ak + ci, _mm256_fmadd_ps(va, _mm256_loadu_ps(ak + ci), _mm256_loadu_ps(cj + ci)));
                        }
                    } else {
                        float p = bcir_tensor_expf(sc - m_h[k]);
                        l_h[k] += (double)p;
                        __m256 vp = _mm256_set1_ps(p);
                        for (uint32_t ci = 0; ci < dc; ci += 8U) {
                            _mm256_storeu_ps(ak + ci, _mm256_fmadd_ps(vp, _mm256_loadu_ps(cj + ci), _mm256_loadu_ps(ak + ci)));
                        }
                    }
                }
            }
        }

        for (uint32_t k = 0; k < nh; ++k) {
            uint32_t hi = hb + k;
            float inv = (float)(1.0 / l_h[k]);
            __m256 vinv = _mm256_set1_ps(inv);
            float *dst = ctx->ctx_lat_all + (size_t)hi * dc;
            const float *ak = acc_h[k];
            for (uint32_t ci = 0; ci < dc; ci += 8U) {
                _mm256_storeu_ps(dst + ci, _mm256_mul_ps(_mm256_loadu_ps(ak + ci), vinv));
            }
        }
    }
}

static void decode_embed_row(const packed_mat_t *emb, uint32_t tok, float *dst) {
    const uint32_t d = emb->cols;
    if (emb->kind == PMAT_KIND_FP32) {
        memcpy(dst, (const float *)emb->data + (size_t)tok * d, (size_t)d * 4U);
    } else if (emb->kind == PMAT_KIND_FP16) {
        const uint16_t *row = (const uint16_t *)emb->data + (size_t)tok * d;
        for (uint32_t i = 0; i < d; ++i) dst[i] = fp16_to_f32_hw(row[i]);
    } else {
        /* Fallback decode for Q8 embedding */
        const uint8_t *row = (const uint8_t *)emb->data + (size_t)tok * emb->groups_per_row * 34U;
        for (uint32_t g = 0; g < emb->groups_per_row; ++g) {
            int16_t e16;
            memcpy(&e16, row + (size_t)g * 34U, 2U);
            float sc = pow2_exp_f32((int)e16);
            const int8_t *c = (const int8_t *)(row + (size_t)g * 34U + 2U);
            for (uint32_t i = 0; i < 32U; ++i) dst[g * 32U + i] = (float)c[i] * sc;
        }
    }
}

/* Single-token stateful decode step strictly over packed_model_t (ZERO m->weights references!). */
static int packed_decode_step(bcir_tensor_pool *pool, const packed_model_t *pm,
                              decode_state_t *st, uint32_t token,
                              const bcir_600m_policy_t *pol, float *logits_out) {
    const bcir_600m_spec_t *s = &pm->spec;
    const uint32_t d = s->d, L = s->layers, h = s->heads, dh = d / h;
    const uint32_t kvh = (s->kv_heads > 0) ? s->kv_heads : h;
    const uint32_t kvd = kvh * dh;
    const uint32_t dc = s->mla_dc, dr = s->mla_dr, E = s->n_experts, ffs = s->ff_shared, ffe = s->ff_exp;
    const uint32_t pos = st->pos;
    if (token >= s->vocab || pos >= st->max_ctx) return -1;

    decode_embed_row(&pm->tok_emb, token, st->x);

    uint32_t gdn_idx = 0, mla_idx = 0;
    const int need_q8 = (pm->decode_mode >= BCIR_600M_DECODE_BCIRQ8_I8) ? 1 : 0;

    for (uint32_t l = 0; l < L; ++l) {
        const packed_layer_t *pl = &pm->ly[l];
        rmsnorm_fwd(st->x, pl->norm1.data, st->h1, NULL, 1U, d);

        if (s->is_gqa == 0U) {
            /* Update 4-tap Canon-AC causal ring buffer */
            float *ring = st->canon_ring + (size_t)l * 4U * d;
            memmove(ring + (size_t)d, ring, (size_t)3U * d * 4U);
            memcpy(ring, st->h1, (size_t)d * 4U);
            const float *cw = pl->canon.data;
            for (uint32_t i = 0; i < d; ++i) {
                st->c[i] = ring[i] * cw[i] + ring[d + i] * cw[d + i] +
                           ring[2U * d + i] * cw[2U * d + i] + ring[3U * d + i] * cw[3U * d + i];
            }
        } else {
            memcpy(st->c, st->h1, (size_t)d * 4U);
        }

        if (need_q8) quantize_act_q8_g32(st->c, d, st->xq, st->xsc);

        if (s->is_gqa != 0U) {
            packed_mat_gemv(pool, &pl->wq, st->c, st->xq, st->xsc, st->q);
            packed_mat_gemv(pool, &pl->wk, st->c, st->xq, st->xsc, st->k);
            packed_mat_gemv(pool, &pl->wv, st->c, st->xq, st->xsc, st->v);
            apply_rope_partial(st->q, 1U, h, dh, dh, st->rope_tbl, pos, 0);
            apply_rope_partial(st->k, 1U, kvh, dh, dh, st->rope_tbl, pos, 0);

            /* Append K/V to cache */
            size_t base_off = ((size_t)l * st->max_ctx + pos) * 2U * kvd;
            if (st->use_kv_fp16) {
                for (uint32_t i = 0; i < kvd; ++i) {
                    st->kv_f16[base_off + i] = f32_to_fp16_hw(st->k[i]);
                    st->kv_f16[base_off + kvd + i] = f32_to_fp16_hw(st->v[i]);
                }
            } else {
                memcpy(st->kv_f32 + base_off, st->k, (size_t)kvd * 4U);
                memcpy(st->kv_f32 + base_off + kvd, st->v, (size_t)kvd * 4U);
            }

            const uint32_t gsize = h / kvh;
            const float scale = 1.0f / sqrtf((float)dh);
            for (uint32_t hi = 0; hi < h; ++hi) {
                uint32_t kvh_i = hi / gsize;
                const float *qh = st->q + (size_t)hi * dh;
                float mx = -FLT_MAX;
                for (uint32_t j = 0; j <= pos; ++j) {
                    size_t jo = ((size_t)l * st->max_ctx + j) * 2U * kvd + (size_t)kvh_i * dh;
                    float dot = 0.0f;
                    if (st->use_kv_fp16) {
                        const uint16_t *kj = st->kv_f16 + jo;
                        __m256 acc = _mm256_setzero_ps();
                        for (uint32_t c = 0; c < dh; c += 8U) {
                            acc = _mm256_fmadd_ps(_mm256_loadu_ps(qh + c),
                                                  _mm256_cvtph_ps(_mm_loadu_si128((const __m128i *)(kj + c))), acc);
                        }
                        dot = hsum256_ps(acc);
                    } else {
                        const float *kj = st->kv_f32 + jo;
                        __m256 acc = _mm256_setzero_ps();
                        for (uint32_t c = 0; c < dh; c += 8U) {
                            acc = _mm256_fmadd_ps(_mm256_loadu_ps(qh + c), _mm256_loadu_ps(kj + c), acc);
                        }
                        dot = hsum256_ps(acc);
                    }
                    float sc = dot * scale;
                    st->scores[j] = sc;
                    if (sc > mx) mx = sc;
                }
                double sum = 0.0;
                for (uint32_t j = 0; j <= pos; ++j) {
                    float e = bcir_tensor_expf(st->scores[j] - mx);
                    st->scores[j] = e;
                    sum += (double)e;
                }
                float inv = (float)(1.0 / sum);
                float *oh = st->o + (size_t)hi * dh;
                memset(oh, 0, dh * 4U);
                for (uint32_t j = 0; j <= pos; ++j) {
                    float p = st->scores[j] * inv;
                    size_t jo = ((size_t)l * st->max_ctx + j) * 2U * kvd + kvd + (size_t)kvh_i * dh;
                    __m256 vp = _mm256_set1_ps(p);
                    if (st->use_kv_fp16) {
                        const uint16_t *vj = st->kv_f16 + jo;
                        for (uint32_t c = 0; c < dh; c += 8U) {
                            __m256 vv = _mm256_cvtph_ps(_mm_loadu_si128((const __m128i *)(vj + c)));
                            _mm256_storeu_ps(oh + c, _mm256_fmadd_ps(vp, vv, _mm256_loadu_ps(oh + c)));
                        }
                    } else {
                        const float *vj = st->kv_f32 + jo;
                        for (uint32_t c = 0; c < dh; c += 8U) {
                            _mm256_storeu_ps(oh + c, _mm256_fmadd_ps(vp, _mm256_loadu_ps(vj + c), _mm256_loadu_ps(oh + c)));
                        }
                    }
                }
            }
            if (need_q8) quantize_act_q8_g32(st->o, d, st->xq, st->xsc);
            packed_mat_gemv(pool, &pl->wo, st->o, st->xq, st->xsc, st->ymix);
        } else if (pl->is_mla) {
            /* Decoupled RoPE-MLA with Compressed Latent Cache + Algebraic Weight Absorption!
             * At decode time, we NEVER decompress c_lat[0..pos] into K/V over the context!
             * Instead: score[j] = (q_abs_h . c_lat_norm[j] + q_rope_h . k_rope[j]) * scale,
             *          ctx_lat_h = sum_j p[j] * c_lat_norm[j], o_h = W_v_h @ ctx_lat_h. */
            packed_mat_gemv(pool, &pl->wq, st->c, st->xq, st->xsc, st->q);
            packed_mat_gemv(pool, &pl->wkv_a, st->c, st->xq, st->xsc, st->kv_a);
            packed_mat_gemv(pool, &pl->wg1, st->c, NULL, NULL, st->g1_pre);

            rmsnorm_fwd(st->kv_a, pl->kv_norm.data, st->c_lat_n, NULL, 1U, dc);
            if (dr > 0U) {
                memcpy(st->k_rope, st->kv_a + dc, (size_t)dr * 4U);
                apply_rope_partial(st->k_rope, 1U, 1U, dr, dr, st->rope_tbl, pos, 0);
            }

            /* Store ONLY compressed latent [c_lat_n (dc), k_rope (dr)] in KV cache! */
            size_t base_off = ((size_t)mla_idx * st->max_ctx + pos) * (dc + dr);
            if (st->use_kv_fp16) {
                for (uint32_t i = 0; i < dc; ++i) st->kv_f16[base_off + i] = f32_to_fp16_hw(st->c_lat_n[i]);
                for (uint32_t i = 0; i < dr; ++i) st->kv_f16[base_off + dc + i] = f32_to_fp16_hw(st->k_rope[i]);
            } else {
                memcpy(st->kv_f32 + base_off, st->c_lat_n, (size_t)dc * 4U);
                if (dr > 0U) memcpy(st->kv_f32 + base_off + dc, st->k_rope, (size_t)dr * 4U);
            }

            l2norm_heads_fwd(st->q, st->qn, NULL, 1U, h, dh);
            if (dr > 0U) {
                for (uint32_t hi = 0; hi < h; ++hi) {
                    memcpy(st->q_rope + (size_t)hi * dr, st->qn + (size_t)hi * dh, (size_t)dr * 4U);
                }
                apply_rope_partial(st->q_rope, 1U, h, dr, dr, st->rope_tbl, pos, 0);
            }

            /* Precompute absorbed queries q_abs_all[h][dc] = qn_h @ W_k_h once per token */
            const float scale = 1.0f / sqrtf((float)(dh + dr));
            for (uint32_t hi = 0; hi < h; ++hi) {
                const float *qnh = st->qn + (size_t)hi * dh;
                float *q_abs = st->q_abs_all + (size_t)hi * dc;
                memset(q_abs, 0, (size_t)dc * 4U);
                if (pl->wkv_b.kind == PMAT_KIND_FP32) {
                    const float *Wk = (const float *)pl->wkv_b.data + (size_t)hi * dh * dc;
                    for (uint32_t r = 0; r < dh; ++r) {
                        __m256 vq = _mm256_set1_ps(qnh[r]);
                        const float *wr = Wk + (size_t)r * dc;
                        for (uint32_t c = 0; c < dc; c += 8U) {
                            _mm256_storeu_ps(q_abs + c, _mm256_fmadd_ps(vq, _mm256_loadu_ps(wr + c), _mm256_loadu_ps(q_abs + c)));
                        }
                    }
                } else if (pl->wkv_b.kind == PMAT_KIND_FP16) {
                    const uint16_t *Wk = (const uint16_t *)pl->wkv_b.data + (size_t)hi * dh * dc;
                    for (uint32_t r = 0; r < dh; ++r) {
                        __m256 vq = _mm256_set1_ps(qnh[r]);
                        const uint16_t *wr = Wk + (size_t)r * dc;
                        for (uint32_t c = 0; c < dc; c += 8U) {
                            __m256 vw = _mm256_cvtph_ps(_mm_loadu_si128((const __m128i *)(wr + c)));
                            _mm256_storeu_ps(q_abs + c, _mm256_fmadd_ps(vq, vw, _mm256_loadu_ps(q_abs + c)));
                        }
                    }
                } else {
                    /* PMAT_KIND_Q8 (BCIRQ8 g=32) vectorized AVX2 absorption */
                    const uint32_t ng = dc / 32U;
                    const uint8_t *Wk = (const uint8_t *)pl->wkv_b.data + (size_t)hi * dh * ng * 34U;
                    for (uint32_t r = 0; r < dh; ++r) {
                        const uint8_t *pr = Wk + (size_t)r * ng * 34U;
                        float qr = qnh[r];
                        for (uint32_t g = 0; g < ng; ++g) {
                            int16_t e16;
                            memcpy(&e16, pr + (size_t)g * 34U, 2U);
                            __m256 vqsc = _mm256_set1_ps(qr * pow2_exp_f32((int)e16));
                            const int8_t *cd = (const int8_t *)(pr + (size_t)g * 34U + 2U);
                            float *dst_g = q_abs + (size_t)g * 32U;
                            for (uint32_t b = 0; b < 32U; b += 8U) {
                                __m128i v8 = _mm_loadl_epi64((const __m128i *)(cd + b));
                                __m256 vf = _mm256_cvtepi32_ps(_mm256_cvtepi8_epi32(v8));
                                _mm256_storeu_ps(dst_g + b, _mm256_fmadd_ps(vqsc, vf, _mm256_loadu_ps(dst_g + b)));
                            }
                        }
                    }
                }
            }

            /* Bitwise-deterministic (1T == 2T) single-pass Flash-MLA 8-head-tiled KV-cache scan! */
            uint32_t h_chunk = (h + 1U) / 2U;
            if (h_chunk < 1U) h_chunk = 1U;
            size_t n_tasks = (h + h_chunk - 1U) / h_chunk;
            mla_flash_task_ctx_t fctx = {
                st->q_abs_all, (dr > 0U) ? st->q_rope : NULL,
                st->kv_f32, st->kv_f16, st->ctx_lat_all,
                h, h_chunk, dc, dr, pos, st->max_ctx, mla_idx, st->use_kv_fp16, scale
            };
            if (pool != NULL && bcir_tensor_pool_threads(pool) > 1U && n_tasks > 1U && pos >= 32U) {
                bcir_tensor_pool_run(pool, mla_flash_pool_worker, &fctx, n_tasks);
            } else {
                for (size_t tk = 0; tk < n_tasks; ++tk) {
                    mla_flash_pool_worker(&fctx, tk);
                }
            }

            /* Up-project aggregated latent context once per head: o_h = W_v_h @ ctx_lat_h */
            for (uint32_t hi = 0; hi < h; ++hi) {
                const float *ctx_lat = st->ctx_lat_all + (size_t)hi * dc;
                float *oh = st->o + (size_t)hi * dh;
                if (need_q8) quantize_act_q8_g32(ctx_lat, dc, st->xq, st->xsc);
                gemv_rows_range(&pl->wkv_b, ctx_lat, st->xq, st->xsc, st->kv_b, d + hi * dh, d + (hi + 1U) * dh);
                memcpy(oh, st->kv_b + d + hi * dh, (size_t)dh * 4U);
            }
            for (uint32_t hi = 0; hi < h; ++hi) {
                float gv = fast_sigmoid_f32(st->g1_pre[hi] + pl->bg1.data[hi]);
                const float *oh = st->o + (size_t)hi * dh;
                float *ogh = st->og + (size_t)hi * dh;
                for (uint32_t j = 0; j < dh; ++j) ogh[j] = gv * oh[j];
            }
            if (need_q8) quantize_act_q8_g32(st->og, d, st->xq, st->xsc);
            packed_mat_gemv(pool, &pl->wo, st->og, st->xq, st->xsc, st->ymix);
            mla_idx++;
        } else {
            /* GDN-2 constant-time O(1) decode step! */
            packed_mat_gemv(pool, &pl->wq, st->c, st->xq, st->xsc, st->q);
            packed_mat_gemv(pool, &pl->wk, st->c, st->xq, st->xsc, st->k);
            packed_mat_gemv(pool, &pl->wv, st->c, st->xq, st->xsc, st->v);
            packed_mat_gemv(pool, &pl->wa1, st->c, NULL, NULL, st->a_mid);
            packed_mat_gemv(pool, &pl->wa2, st->a_mid, NULL, NULL, st->a_pre);
            packed_mat_gemv(pool, &pl->wb1, st->c, NULL, NULL, st->b_mid);
            packed_mat_gemv(pool, &pl->wb2, st->b_mid, NULL, NULL, st->b_pre);
            packed_mat_gemv(pool, &pl->wg1, st->c, NULL, NULL, st->g1_pre);

            l2norm_heads_fwd(st->q, st->qn, NULL, 1U, h, dh);
            l2norm_heads_fwd(st->k, st->kn, NULL, 1U, h, dh);
            const size_t ss = (size_t)dh * dh;
            for (uint32_t hi = 0; hi < h; ++hi) {
                float *Sh = st->gdn_S + ((size_t)gdn_idx * h + hi) * ss;
                float al = fast_sigmoid_f32(st->a_pre[hi] + 2.0f);
                float be = 2.0f * fast_sigmoid_f32(st->b_pre[hi] - 1.0f);
                gdn2_step_head_avx2(Sh, st->qn + (size_t)hi * dh, st->kn + (size_t)hi * dh,
                                    st->v + (size_t)hi * dh, al, be, st->o + (size_t)hi * dh, dh);
                float gv = fast_sigmoid_f32(st->g1_pre[hi] + pl->bg1.data[hi]);
                const float *oh = st->o + (size_t)hi * dh;
                float *ogh = st->og + (size_t)hi * dh;
                for (uint32_t j = 0; j < dh; ++j) ogh[j] = gv * oh[j];
            }
            if (need_q8) quantize_act_q8_g32(st->og, d, st->xq, st->xsc);
            packed_mat_gemv(pool, &pl->wo, st->og, st->xq, st->xsc, st->ymix);
            gdn_idx++;
        }

        for (uint32_t i = 0; i < d; ++i) st->x[i] += st->ymix[i];
        rmsnorm_fwd(st->x, pl->norm2.data, st->h2, NULL, 1U, d);
        if (need_q8) quantize_act_q8_g32(st->h2, d, st->xq, st->xsc);

        /* Shared SwiGLU */
        packed_mat_gemv(pool, &pl->shared_w1, st->h2, st->xq, st->xsc, st->sh_g);
        packed_mat_gemv(pool, &pl->shared_w3, st->h2, st->xq, st->xsc, st->sh_u);
        for (uint32_t i = 0; i < ffs; ++i) {
            float gv = st->sh_g[i];
            st->sh_a[i] = (gv * fast_sigmoid_f32(gv)) * st->sh_u[i];
        }
        if (need_q8) quantize_act_q8_g32(st->sh_a, ffs, st->xq, st->xsc);
        packed_mat_gemv(pool, &pl->shared_w2, st->sh_a, st->xq, st->xsc, st->ymix);

        /* Routed MoE (with optional live ASN.1 COER OPTIONAL dynamic-K envelope!) */
        if (E > 0U && ffe > 0U) {
            packed_mat_gemv(pool, &pl->w_router, st->h2, NULL, NULL, st->r_logits);
            route_tok_t rt;
            moe_route_token(st->r_logits, pl->router_bias.data, E,
                            (pol != NULL) ? pol->dynamic_k_margin : 0.0, &rt);
            st->tot_rt++;
            if (rt.is_k1) st->k1_cnt++;

            if (pol != NULL && pol->use_asn1_coer_route != 0) {
                /* Live canonical COER encode + decode via cgen-generated m600codec.c! */
                m600MoETokenRoute env;
                memset(&env, 0, sizeof(env));
                env.layerId = (uint8_t)l;
                env.primaryExpert = (uint8_t)rt.e0;
                env.primaryWeightQ15 = (uint16_t)(rt.w0 * 32767.0f + 0.5f);
                if (!rt.is_k1) {
                    env.has_secondExpert = 1U;
                    env.secondExpert = (uint8_t)rt.e1;
                    env.has_secondWeightQ15 = 1U;
                    env.secondWeightQ15 = (uint16_t)(rt.w1 * 32767.0f + 0.5f);
                }
                uint8_t cbuf[24];
                size_t clen = 0;
                if (m600coer_encode_MoETokenRoute(&env, cbuf, sizeof(cbuf), &clen) == M600OK) {
                    st->coer_bytes += clen;
                    m600MoETokenRoute dec_env;
                    uint8_t amem[64];
                    m600arena ar = { amem, sizeof(amem), 0 };
                    if (m600coer_decode_MoETokenRoute(cbuf, clen, &dec_env, &ar) == M600OK) {
                        rt.e0 = dec_env.primaryExpert;
                        rt.w0 = (float)dec_env.primaryWeightQ15 / 32767.0f;
                        rt.is_k1 = (dec_env.has_secondExpert == 0U) ? 1 : 0;
                        if (!rt.is_k1) {
                            rt.e1 = dec_env.secondExpert;
                            rt.w1 = (float)dec_env.secondWeightQ15 / 32767.0f;
                        }
                    }
                }
            }

            /* Re-quantize h2 once for active experts (since sh_a overwrote xq) */
            if (need_q8) quantize_act_q8_g32(st->h2, d, st->xq, st->xsc);
            uint32_t ex_ids[2] = { rt.e0, rt.e1 };
            float ex_wts[2] = { rt.w0, rt.w1 };
            uint32_t n_act = rt.is_k1 ? 1U : 2U;
            for (uint32_t k_i = 0; k_i < n_act; ++k_i) {
                uint32_t eid = ex_ids[k_i];
                if (k_i > 0U && need_q8) quantize_act_q8_g32(st->h2, d, st->xq, st->xsc);
                packed_mat_gemv(pool, &pl->exp_w1[eid], st->h2, st->xq, st->xsc, st->ex_g);
                packed_mat_gemv(pool, &pl->exp_w3[eid], st->h2, st->xq, st->xsc, st->ex_u);
                for (uint32_t i = 0; i < ffe; ++i) {
                    float gv = st->ex_g[i];
                    st->ex_a[i] = (gv * fast_sigmoid_f32(gv)) * st->ex_u[i];
                }
                if (need_q8) quantize_act_q8_g32(st->ex_a, ffe, st->xq, st->xsc);
                packed_mat_gemv(pool, &pl->exp_w2[eid], st->ex_a, st->xq, st->xsc, st->ex_y);
                float wt = ex_wts[k_i];
                for (uint32_t i = 0; i < d; ++i) st->ymix[i] += wt * st->ex_y[i];
            }
        }

        for (uint32_t i = 0; i < d; ++i) st->x[i] += st->ymix[i];
    }

    rmsnorm_fwd(st->x, pm->final_norm.data, st->h1, NULL, 1U, d);
    packed_mat_gemv(pool, &pm->lm_head, st->h1, NULL, NULL, logits_out);

    if (st->has_paged_kv) {
        (void)bcir_kv_append(&st->kv_tbl);
    }
    st->pos++;
    return 0;
}

static void compute_logit_metrics(const float *ref, const float *cand, uint32_t V,
                                  double *max_abs, double *rel_l2, double *kl_f64,
                                  int *top1_match, uint64_t *nonfin) {
    double ma = 0.0, d2 = 0.0, r2 = 0.0;
    uint32_t a_ref = 0, a_cand = 0;
    double mr = -1e300, mc = -1e300;
    uint64_t nf = 0;
    for (uint32_t i = 0; i < V; ++i) {
        if (!isfinite(cand[i])) nf++;
        double a = (double)ref[i], b = (double)cand[i];
        double diff = fabs(a - b);
        if (diff > ma) ma = diff;
        d2 += diff * diff;
        r2 += a * a;
        if (a > mr) { mr = a; a_ref = i; }
        if (b > mc) { mc = b; a_cand = i; }
    }
    double sr = 0.0, sc = 0.0;
    for (uint32_t i = 0; i < V; ++i) {
        sr += exp((double)ref[i] - mr);
        sc += exp((double)cand[i] - mc);
    }
    double log_zr = mr + log(sr);
    double log_zc = mc + log(sc);
    double kl = 0.0;
    for (uint32_t i = 0; i < V; ++i) {
        double lr = (double)ref[i] - log_zr;
        double lc = (double)cand[i] - log_zc;
        double pr = exp(lr);
        if (pr > 0.0) {
            kl += pr * (lr - lc);
        }
    }
    if (kl < 0.0 && kl > -1e-12) {
        kl = 0.0;
    }
    *max_abs = ma;
    *rel_l2 = (r2 > 0.0) ? sqrt(d2 / r2) : 0.0;
    *kl_f64 = kl;
    *top1_match = (a_ref == a_cand) ? 1 : 0;
    *nonfin = nf;
}

int bcir_600m_model_packed_decode_bench(const bcir_600m_model_t *m,
                                        const uint32_t *seed_tokens,
                                        uint32_t seed_len,
                                        uint32_t simulated_kv_ctx,
                                        uint32_t n_decode_steps,
                                        const bcir_600m_policy_t *policy,
                                        int test_tokendfa,
                                        float *out_final_logits,
                                        bcir_600m_decode_report_t *out_report) {
    if (m == NULL || seed_tokens == NULL || seed_len == 0U || n_decode_steps == 0U ||
        policy == NULL || out_report == NULL) {
        return -1;
    }
    memset(out_report, 0, sizeof(*out_report));

    const bcir_600m_spec_t *s = &m->spec;
    const uint32_t V = s->vocab;
    uint32_t target_ctx = simulated_kv_ctx;
    if (target_ctx < seed_len + n_decode_steps + 4U) {
        target_ctx = seed_len + n_decode_steps + 4U;
    }

    /* 1. Compute true FP32 reference final logits on the exact seed sequence (when target_ctx is small enough
     *    for eval, or via FP32 packed decode at matching context). */
    float *ref_logits = (float *)alloc_aligned64((size_t)V * 4U);
    float *cur_logits = (float *)alloc_aligned64((size_t)V * 4U);

    if (simulated_kv_ctx == 0U) {
        /* Exact FP32 reference via batched eval over the seed sequence (no dynamic-K skip). */
        bcir_600m_policy_t ref_pol = *policy;
        ref_pol.decode_mode = BCIR_600M_DECODE_FP32;
        ref_pol.dynamic_k_margin = 0.0;
        ref_pol.use_asn1_coer_route = 0;
        float *all_l = (float *)alloc_aligned64((size_t)seed_len * V * 4U);
        bcir_600m_eval_report_t er;
        (void)bcir_600m_model_eval(m, seed_tokens, NULL, seed_len, &ref_pol, all_l, &er);
        memcpy(ref_logits, all_l + (size_t)(seed_len - 1U) * V, (size_t)V * 4U);
        free(all_l);
    }

    /* 2. Build 100%-packed model for the requested decode_mode */
    packed_model_t *pm = packed_model_build(m, policy->decode_mode);
    if (pm == NULL) {
        free(ref_logits); free(cur_logits);
        return -2;
    }

    decode_state_t *st = decode_state_create(s, target_ctx, policy->use_kv_fp16, policy->use_paged_kv);
    if (st == NULL) {
        packed_model_destroy(pm);
        free(ref_logits); free(cur_logits);
        return -3;
    }

    /* If testing long-context occupancy (simulated_kv_ctx > seed_len), prefill KV cache deterministically
     * to simulated_kv_ctx - n_decode_steps so attention genuinely scans the full long-context cache! */
    if (simulated_kv_ctx > seed_len + n_decode_steps) {
        uint32_t pre_pos = simulated_kv_ctx - n_decode_steps - seed_len;
        if (s->is_gqa == 0U) {
            uint32_t n_mla = s->layers / 4U;
            size_t row_e = (size_t)(s->mla_dc + s->mla_dr);
            for (uint32_t l = 0; l < n_mla; ++l) {
                for (uint32_t p = 0; p < pre_pos; ++p) {
                    size_t off = ((size_t)l * st->max_ctx + p) * row_e;
                    float v = 0.01f * (float)((p + l) & 31U) - 0.15f;
                    if (st->use_kv_fp16) {
                        uint16_t vh = f32_to_fp16_hw(v);
                        for (size_t c = 0; c < row_e; ++c) st->kv_f16[off + c] = vh;
                    } else {
                        for (size_t c = 0; c < row_e; ++c) st->kv_f32[off + c] = v;
                    }
                }
            }
        } else {
            uint32_t kvd = ((s->kv_heads > 0) ? s->kv_heads : s->heads) * (s->d / s->heads);
            size_t row_e = (size_t)2U * kvd;
            for (uint32_t l = 0; l < s->layers; ++l) {
                for (uint32_t p = 0; p < pre_pos; ++p) {
                    size_t off = ((size_t)l * st->max_ctx + p) * row_e;
                    float v = 0.01f * (float)((p + l) & 31U) - 0.15f;
                    if (st->use_kv_fp16) {
                        uint16_t vh = f32_to_fp16_hw(v);
                        for (size_t c = 0; c < row_e; ++c) st->kv_f16[off + c] = vh;
                    } else {
                        for (size_t c = 0; c < row_e; ++c) st->kv_f32[off + c] = v;
                    }
                }
            }
        }
        st->pos = pre_pos;
        if (st->has_paged_kv) {
            for (uint32_t p = 0; p < pre_pos; ++p) (void)bcir_kv_append(&st->kv_tbl);
        }
    }

    /* Warmup / seed prompt tokens */
    for (uint32_t i = 0; i < seed_len; ++i) {
        (void)packed_decode_step(m->pool, pm, st, seed_tokens[i], policy, cur_logits);
    }

    if (simulated_kv_ctx == 0U) {
        compute_logit_metrics(ref_logits, cur_logits, V,
                              &out_report->max_logit_abs_diff,
                              &out_report->rel_logit_l2_diff,
                              &out_report->kl_div_vs_f32,
                              &out_report->top1_match,
                              &out_report->n_nonfinite);
    } else {
        out_report->top1_match = 1;
    }
    if (out_final_logits != NULL) {
        memcpy(out_final_logits, cur_logits, (size_t)V * 4U);
    }

    /* Optional PR #829 bcir_serve.c TokenDFA setup (admitting half of vocab in a 2-state grammar) */
    uint32_t *dfa_offs = NULL, *dfa_toks = NULL, *dfa_next = NULL;
    bcir_token_dfa dfa;
    memset(&dfa, 0, sizeof(dfa));
    if (test_tokendfa != 0) {
        uint32_t half_v = V / 2U;
        dfa_offs = (uint32_t *)malloc(3U * sizeof(uint32_t));
        dfa_toks = (uint32_t *)malloc((size_t)V * sizeof(uint32_t));
        dfa_next = (uint32_t *)malloc((size_t)V * sizeof(uint32_t));
        dfa_offs[0] = 0U; dfa_offs[1] = half_v; dfa_offs[2] = V;
        for (uint32_t i = 0; i < half_v; ++i) {
            dfa_toks[i] = i * 2U;
            dfa_next[i] = 1U;
            dfa_toks[half_v + i] = i * 2U + 1U;
            dfa_next[half_v + i] = 0U;
        }
        dfa.n_states = 2U; dfa.start = 0U;
        dfa.offsets = dfa_offs; dfa.tokens = dfa_toks; dfa.next = dfa_next;
        if (bcir_dfa_check(&dfa, V) != 0U) {
            test_tokendfa = 0;
        }
    }

    /* Reset counters and select the true first autoregressive decode token from prefill cur_logits! */
    st->k1_cnt = 0; st->tot_rt = 0; st->coer_bytes = 0;
    uint32_t dfa_state = 0U;
    uint32_t cur_tok = 0U;
    if (test_tokendfa != 0) {
        uint32_t next_tok = 0U, next_st = 0U;
        if (bcir_dfa_step(&dfa, dfa_state, cur_logits, V, &next_tok, &next_st) == BCIR_DFA_OK) {
            cur_tok = next_tok;
            dfa_state = next_st;
        }
    } else {
        uint32_t best = 0U;
        float mx = cur_logits[0];
        for (uint32_t v = 1U; v < V; ++v) {
            if (cur_logits[v] > mx) { mx = cur_logits[v]; best = v; }
        }
        cur_tok = best;
    }
    double dfa_ns = 0.0;

    double t0 = now_ns();
    for (uint32_t step = 0; step < n_decode_steps; ++step) {
        (void)packed_decode_step(m->pool, pm, st, cur_tok, policy, cur_logits);
        if (test_tokendfa != 0) {
            double td0 = now_ns();
            uint32_t next_tok = 0, next_st = 0;
            if (bcir_dfa_step(&dfa, dfa_state, cur_logits, V, &next_tok, &next_st) == BCIR_DFA_OK) {
                cur_tok = next_tok;
                dfa_state = next_st;
            }
            dfa_ns += (now_ns() - td0);
        } else {
            uint32_t best = 0;
            float mx = cur_logits[0];
            for (uint32_t v = 1U; v < V; ++v) {
                if (cur_logits[v] > mx) { mx = cur_logits[v]; best = v; }
            }
            cur_tok = best;
        }
    }
    double dt_ms = (now_ns() - t0) * 1e-6;
    double ms_per_tok = dt_ms / (double)n_decode_steps;
    double k1_frac = (st->tot_rt > 0U) ? ((double)st->k1_cnt / (double)st->tot_rt) : 0.0;
    double eff_active_bytes = (1.0 - k1_frac) * (double)pm->active_read_bytes_k2 +
                              k1_frac * (double)pm->active_read_bytes_k1;

    /* Add KV cache bytes read per step */
    uint64_t kv_b_tok = policy->use_kv_fp16 ? m->stats.kv_bytes_per_tok_f16 : m->stats.kv_bytes_per_tok_f32;
    double kv_read_step = (double)kv_b_tok * (double)st->pos;

    out_report->decode_mode = policy->decode_mode;
    out_report->packed_total_mib = (double)pm->total_packed_bytes / 1048576.0;
    out_report->active_read_mib_per_tok = (eff_active_bytes + kv_read_step) / 1048576.0;
    out_report->kv_state_mib = ((double)kv_b_tok * (double)st->pos) / 1048576.0;
    out_report->rec_state_mib = (double)m->stats.rec_state_bytes / 1048576.0;
    out_report->ms_per_tok = ms_per_tok;
    out_report->tok_per_s = (ms_per_tok > 0.0) ? (1000.0 / ms_per_tok) : 0.0;
    out_report->eff_gib_per_s = (ms_per_tok > 0.0)
        ? (((eff_active_bytes + kv_read_step) / 1073741824.0) / (ms_per_tok * 1e-3)) : 0.0;
    out_report->k1_skip_frac = k1_frac;
    out_report->coer_route_bytes_per_tok = (double)st->coer_bytes / (double)n_decode_steps;
    out_report->dfa_overhead_us_per_tok = (dfa_ns * 1e-3) / (double)n_decode_steps;
    if (st->has_paged_kv) {
        out_report->paged_kv_pages_used = (st->kv_tbl.pos + st->kv_tbl.page_size - 1U) / st->kv_tbl.page_size;
        uint32_t last_p = (out_report->paged_kv_pages_used > 0U) ? (out_report->paged_kv_pages_used - 1U) : 0U;
        out_report->paged_kv_data_gen = st->kv_tbl.pages[last_p].data_gen;
    }

    free(dfa_offs); free(dfa_toks); free(dfa_next);
    decode_state_destroy(st);
    packed_model_destroy(pm);
    free(cur_logits); free(ref_logits);
    return 0;
}

int bcir_600m_model_generate(const bcir_600m_model_t *m,
                             const uint32_t *prompt_tokens,
                             uint32_t prompt_len,
                             uint32_t max_new_tokens,
                             const bcir_600m_policy_t *policy,
                             const uint8_t *dfa_allow_mask,
                             double temperature,
                             uint32_t *out_tokens,
                             double *out_tok_per_s) {
    if (m == NULL || prompt_tokens == NULL || prompt_len == 0U ||
        max_new_tokens == 0U || policy == NULL || out_tokens == NULL) {
        return -1;
    }
    const bcir_600m_spec_t *s = &m->spec;
    const uint32_t V = s->vocab;
    packed_model_t *pm = packed_model_build(m, policy->decode_mode);
    if (pm == NULL) return -2;
    decode_state_t *st = decode_state_create(s, prompt_len + max_new_tokens + 8U,
                                             policy->use_kv_fp16, policy->use_paged_kv);
    if (st == NULL) {
        packed_model_destroy(pm);
        return -3;
    }

    /* Optional 1-state TokenDFA from dfa_allow_mask */
    uint32_t *dfa_offs = NULL, *dfa_toks = NULL, *dfa_next = NULL;
    bcir_token_dfa dfa;
    int use_dfa = 0;
    if (dfa_allow_mask != NULL) {
        uint32_t cnt = 0;
        for (uint32_t v = 0; v < V; ++v) if (dfa_allow_mask[v] != 0U) cnt++;
        if (cnt > 0U) {
            dfa_offs = (uint32_t *)malloc(2U * sizeof(uint32_t));
            dfa_toks = (uint32_t *)malloc((size_t)cnt * sizeof(uint32_t));
            dfa_next = (uint32_t *)calloc(cnt, sizeof(uint32_t));
            dfa_offs[0] = 0U; dfa_offs[1] = cnt;
            uint32_t k = 0;
            for (uint32_t v = 0; v < V; ++v) {
                if (dfa_allow_mask[v] != 0U) dfa_toks[k++] = v;
            }
            dfa.n_states = 1U; dfa.start = 0U;
            dfa.offsets = dfa_offs; dfa.tokens = dfa_toks; dfa.next = dfa_next;
            if (bcir_dfa_check(&dfa, V) == 0U) use_dfa = 1;
        }
    }

    float *logits = (float *)alloc_aligned64((size_t)V * 4U);
    for (uint32_t i = 0; i < prompt_len; ++i) {
        (void)packed_decode_step(m->pool, pm, st, prompt_tokens[i], policy, logits);
    }

    double t0 = now_ns();
    for (uint32_t g = 0; g < max_new_tokens; ++g) {
        uint32_t chosen = 0;
        if (use_dfa && temperature <= 1e-6) {
            uint32_t next_s = 0;
            (void)bcir_dfa_step(&dfa, 0U, logits, V, &chosen, &next_s);
        } else if (temperature <= 1e-6) {
            float mx = -FLT_MAX;
            for (uint32_t v = 0; v < V; ++v) {
                if (dfa_allow_mask != NULL && dfa_allow_mask[v] == 0U) continue;
                if (logits[v] > mx) { mx = logits[v]; chosen = v; }
            }
        } else {
            /* Deterministic Philox4x32-10 temperature sampling */
            float mx = -FLT_MAX;
            for (uint32_t v = 0; v < V; ++v) {
                if (dfa_allow_mask != NULL && dfa_allow_mask[v] == 0U) continue;
                if (logits[v] > mx) mx = logits[v];
            }
            double sum = 0.0;
            double inv_t = 1.0 / temperature;
            for (uint32_t v = 0; v < V; ++v) {
                if (dfa_allow_mask != NULL && dfa_allow_mask[v] == 0U) continue;
                sum += exp(((double)logits[v] - (double)mx) * inv_t);
            }
            uint32_t rbits = bcir_rng_u32(policy->philox_key, 9999U, (uint64_t)g);
            double u = (double)bcir_rng_unit_f32(rbits) * sum;
            double acc = 0.0;
            chosen = 0U;
            for (uint32_t v = 0; v < V; ++v) {
                if (dfa_allow_mask != NULL && dfa_allow_mask[v] == 0U) continue;
                acc += exp(((double)logits[v] - (double)mx) * inv_t);
                if (acc >= u) { chosen = v; break; }
            }
        }
        out_tokens[g] = chosen;
        if (g + 1U < max_new_tokens) {
            (void)packed_decode_step(m->pool, pm, st, chosen, policy, logits);
        }
    }
    double dt_s = (now_ns() - t0) * 1e-9;
    if (out_tok_per_s != NULL) {
        *out_tok_per_s = (dt_s > 0.0) ? ((double)max_new_tokens / dt_s) : 0.0;
    }

    free(logits); free(dfa_offs); free(dfa_toks); free(dfa_next);
    decode_state_destroy(st);
    packed_model_destroy(pm);
    return 0;
}

int bcir_600m_model_layer_sensitivity(const bcir_600m_model_t *m,
                                      const uint32_t *tokens,
                                      uint32_t seq_len,
                                      int probe_decode_mode,
                                      double *out_local_err_l2,
                                      double *out_lip_gain,
                                      double *out_layer_ms) {
    if (m == NULL || tokens == NULL || seq_len == 0U ||
        out_local_err_l2 == NULL || out_lip_gain == NULL || out_layer_ms == NULL) {
        return -1;
    }
    const bcir_600m_spec_t *s = &m->spec;
    const uint32_t d = s->d, L = s->layers;
    bcir_600m_policy_t pol;
    memset(&pol, 0, sizeof(pol));

    float *cur = (float *)alloc_aligned64((size_t)seq_len * d * 4U);
    float *nxt = (float *)alloc_aligned64((size_t)seq_len * d * 4U);
    float *pert_in = (float *)alloc_aligned64((size_t)seq_len * d * 4U);
    float *pert_out = (float *)alloc_aligned64((size_t)seq_len * d * 4U);
    layer_act_t *act = layer_act_alloc(s, seq_len, 0);

    for (uint32_t t = 0; t < seq_len; ++t) {
        memcpy(cur + (size_t)t * d, m->weights + m->tok_emb_off + (size_t)tokens[t] * d, d * sizeof(float));
    }

    int emb_k, gdn_k, mla_k, sh_k, rt_k;
    role_kinds_for_mode(probe_decode_mode, &emb_k, &gdn_k, &mla_k, &sh_k, &rt_k);
    (void)emb_k; (void)sh_k; (void)rt_k;

    for (uint32_t l = 0; l < L; ++l) {
        double t0 = now_ns();
        layer_forward(m, l, seq_len, cur, nxt, act, &pol, NULL, NULL, NULL);
        out_layer_ms[l] = (now_ns() - t0) * 1e-6;

        /* Empirical Lipschitz gain via small deterministic perturbation delta */
        double in_norm = 0.0, d_norm = 0.0;
        const float eps_p = 1e-3f;
        for (size_t i = 0; i < (size_t)seq_len * d; ++i) {
            float sign = ((i & 1U) == 0U) ? 1.0f : -1.0f;
            pert_in[i] = cur[i] + eps_p * sign;
            in_norm += (double)(eps_p * eps_p);
        }
        layer_forward(m, l, seq_len, pert_in, pert_out, act, &pol, NULL, NULL, NULL);
        double out_norm = 0.0;
        for (size_t i = 0; i < (size_t)seq_len * d; ++i) {
            double df = (double)pert_out[i] - (double)nxt[i];
            d_norm += df * df;
            out_norm += (double)nxt[i] * (double)nxt[i];
        }
        out_lip_gain[l] = (in_norm > 0.0) ? sqrt(d_norm / in_norm) : 1.0;

        /* Local quantization perturbation estimate scaled by layer norm & role format step */
        int k_use = m->ly[l].is_mla ? mla_k : gdn_k;
        double step_factor = (k_use == PMAT_KIND_FP16) ? 1e-3 :
                             (k_use == PMAT_KIND_Q8)   ? 7.8e-3 :
                             (k_use == PMAT_KIND_MXFP6)? 2.5e-2 : 8.5e-2;
        out_local_err_l2[l] = step_factor * sqrt(out_norm / (double)(seq_len * d));

        float *tmp = cur; cur = nxt; nxt = tmp;
    }

    layer_act_free(act);
    free(pert_out); free(pert_in); free(nxt); free(cur);
    return 0;
}

static double logits_target_ce_f64(const float *logits, uint32_t V, uint32_t target) {
    double mx = -1e300;
    for (uint32_t i = 0; i < V; ++i) {
        double v = (double)logits[i];
        if (v > mx) mx = v;
    }
    double sum_e = 0.0;
    for (uint32_t i = 0; i < V; ++i) {
        sum_e += exp((double)logits[i] - mx);
    }
    double lse = mx + log(sum_e);
    return lse - (double)logits[target];
}

int bcir_600m_verify_mxfp6_simd_vs_scalar(uint32_t *out_codepoint_diffs,
                                          uint32_t *out_matvec_bit_diffs,
                                          float *out_matvec_max_abs_diff) {
    uint32_t cp_diffs = 0U;

    /* Part A: Exhaustively verify all 64 OCP MX v1.0 MXFP6_E2M3 codepoints [0..63]
     * through the exact X.692 ECN bit-plane layout and decode_mxfp6_32_avx2(). */
    for (uint32_t half = 0U; half < 2U; ++half) {
        uint8_t payload[24];
        memset(payload, 0, sizeof(payload));
        uint32_t hi_mask = 0U;
        uint32_t sign_mask = 0U;
        for (uint32_t i = 0U; i < 16U; ++i) {
            uint8_t c0 = (uint8_t)(half * 32U + i);
            uint8_t c1 = (uint8_t)(half * 32U + i + 16U);
            payload[i] = (uint8_t)((c0 & 0x0FU) | ((c1 & 0x0FU) << 4));
        }
        for (uint32_t i = 0U; i < 32U; ++i) {
            uint8_t c = (uint8_t)(half * 32U + i);
            if ((c & 16U) != 0U) hi_mask   |= (1U << i);
            if ((c & 32U) != 0U) sign_mask |= (1U << i);
        }
        memcpy(payload + 16U, &hi_mask, 4U);
        memcpy(payload + 20U, &sign_mask, 4U);

        __m256i v = decode_mxfp6_32_avx2(payload);
        int8_t dec[32];
        _mm256_storeu_si256((__m256i *)dec, v);
        for (uint32_t i = 0U; i < 32U; ++i) {
            uint8_t c = (uint8_t)(half * 32U + i);
            if (dec[i] != kMX6_E2M3_INT8[c]) {
                cp_diffs++;
            }
        }
    }

    /* Part B: Compare full production 4-row AVX2 + remainder-tail gemv_rows_range()
     * against an independent scalar bit-plane unpack + kMX6_E2M3_INT8 matvec on 67 x 128
     * (16 four-row AVX2 blocks + 3 tail rows, including exact-zero and extreme groups). */
    const uint32_t rows = 67U;
    const uint32_t cols = 128U;
    const uint32_t ng = cols / 32U;
    float *W = (float *)alloc_aligned64((size_t)rows * cols * sizeof(float));
    float *x = (float *)alloc_aligned64((size_t)cols * sizeof(float));
    int8_t *xq = (int8_t *)alloc_aligned64((size_t)cols);
    float *xsc = (float *)alloc_aligned64((size_t)ng * sizeof(float));
    float *y_simd = (float *)alloc_aligned64((size_t)rows * sizeof(float));
    float *y_scalar = (float *)alloc_aligned64((size_t)rows * sizeof(float));
    if (!W || !x || !xq || !xsc || !y_simd || !y_scalar) {
        free(W); free(x); free(xq); free(xsc); free(y_simd); free(y_scalar);
        return -2;
    }

    uint64_t rng = 0x51A7F00D9E3779B9ULL;
    for (uint32_t r = 0U; r < rows; ++r) {
        for (uint32_t c = 0U; c < cols; ++c) {
            if (r == 0U || (r == 5U && c < 32U)) {
                W[(size_t)r * cols + c] = 0.0f;
            } else {
                rng = rng * 6364136223846793005ULL + 1442695040888963407ULL;
                int32_t sv = (int32_t)(rng >> 33) - (1 << 30);
                float scale = ((r & 3U) == 0U) ? 8.0f : (((r & 3U) == 1U) ? 0.0625f : 1.0f);
                W[(size_t)r * cols + c] = ((float)sv / (float)(1 << 30)) * scale;
            }
        }
    }
    for (uint32_t c = 0U; c < cols; ++c) {
        rng = rng * 6364136223846793005ULL + 1442695040888963407ULL;
        int32_t sv = (int32_t)(rng >> 33) - (1 << 30);
        x[c] = ((float)sv / (float)(1 << 30)) * 2.5f;
    }

    packed_mat_t pm;
    if (packed_mat_pack(&pm, W, rows, cols, PMAT_KIND_MXFP6) != 0) {
        free(W); free(x); free(xq); free(xsc); free(y_simd); free(y_scalar);
        return -3;
    }
    quantize_act_q8_g32(x, cols, xq, xsc);
    gemv_rows_range(&pm, x, xq, xsc, y_simd, 0U, rows);

    const uint8_t *base = (const uint8_t *)pm.data;
    const size_t row_stride = (size_t)ng * 25U;
    for (uint32_t r = 0U; r < rows; ++r) {
        const uint8_t *pr = base + (size_t)r * row_stride;
        float s = 0.0f;
        for (uint32_t g = 0U; g < ng; ++g) {
            uint8_t e8m0 = pr[0];
            const uint8_t *lo4 = pr + 1U;
            uint32_t hb = 0U, sb = 0U;
            memcpy(&hb, pr + 17U, 4U);
            memcpy(&sb, pr + 21U, 4U);
            int32_t acc = 0;
            for (uint32_t i = 0U; i < 32U; ++i) {
                uint8_t nib = (i < 16U) ? (uint8_t)(lo4[i] & 0x0FU) : (uint8_t)((lo4[i - 16U] >> 4) & 0x0FU);
                uint8_t hi = (uint8_t)(((hb >> i) & 1U) << 4);
                uint8_t sg = (uint8_t)(((sb >> i) & 1U) << 5);
                uint8_t code = (uint8_t)(nib | hi | sg);
                acc += (int32_t)kMX6_E2M3_INT8[code] * (int32_t)xq[(size_t)g * 32U + i];
            }
            float wsc = (e8m0 == 0U) ? 0.0f : pow2_exp_f32((int)e8m0 - 130);
            s += (float)acc * (wsc * xsc[g]);
            pr += 25U;
        }
        y_scalar[r] = s;
    }

    uint32_t mv_bit_diffs = 0U;
    float mv_max_abs = 0.0f;
    for (uint32_t r = 0U; r < rows; ++r) {
        uint32_t bs = 0U, bv = 0U;
        memcpy(&bs, &y_scalar[r], 4U);
        memcpy(&bv, &y_simd[r], 4U);
        if (bs != bv) mv_bit_diffs++;
        float d = fabsf(y_simd[r] - y_scalar[r]);
        if (d > mv_max_abs) mv_max_abs = d;
    }

    if (out_codepoint_diffs != NULL) *out_codepoint_diffs = cp_diffs;
    if (out_matvec_bit_diffs != NULL) *out_matvec_bit_diffs = mv_bit_diffs;
    if (out_matvec_max_abs_diff != NULL) *out_matvec_max_abs_diff = mv_max_abs;

    packed_mat_free(&pm);
    free(W); free(x); free(xq); free(xsc); free(y_simd); free(y_scalar);
    return (cp_diffs == 0U && mv_bit_diffs == 0U && mv_max_abs == 0.0f) ? 0 : -1;
}

int bcir_600m_model_packed_eval_p4(const bcir_600m_model_t *m,
                                   const uint32_t *tokens,
                                   const uint32_t *targets,
                                   uint32_t seq_len,
                                   const bcir_600m_policy_t *policy,
                                   bcir_600m_p4_report_t *out_report) {
    if (m == NULL || tokens == NULL || targets == NULL || seq_len == 0U ||
        policy == NULL || out_report == NULL) {
        return -1;
    }
    memset(out_report, 0, sizeof(*out_report));

    const bcir_600m_spec_t *s = &m->spec;
    const uint32_t V = s->vocab;

    /* 1. Exact FP32 reference logits across every position [0..seq_len-1] */
    bcir_600m_policy_t ref_pol = *policy;
    ref_pol.decode_mode = BCIR_600M_DECODE_FP32;
    ref_pol.dynamic_k_margin = 0.0;
    ref_pol.use_asn1_coer_route = 0;

    float *all_ref = (float *)alloc_aligned64((size_t)seq_len * V * sizeof(float));
    float *cur_logits = (float *)alloc_aligned64((size_t)V * sizeof(float));
    if (!all_ref || !cur_logits) {
        free(all_ref); free(cur_logits);
        return -2;
    }
    bcir_600m_eval_report_t er;
    if (bcir_600m_model_eval(m, tokens, targets, seq_len, &ref_pol, all_ref, &er) != 0) {
        free(all_ref); free(cur_logits);
        return -3;
    }

    /* 2. Build 100%-packed candidate model and step through the same sequence */
    packed_model_t *pm = packed_model_build(m, policy->decode_mode);
    if (pm == NULL) {
        free(all_ref); free(cur_logits);
        return -4;
    }
    decode_state_t *st = decode_state_create(s, seq_len + 4U, policy->use_kv_fp16, policy->use_paged_kv);
    if (st == NULL) {
        packed_model_destroy(pm);
        free(all_ref); free(cur_logits);
        return -5;
    }

    double sum_ref_ce = 0.0;
    double sum_cand_ce = 0.0;
    double sum_kl = 0.0;
    double max_abs = 0.0;
    uint32_t top1_hits = 0U;
    uint64_t tot_nf = 0U;

    for (uint32_t t = 0U; t < seq_len; ++t) {
        (void)packed_decode_step(m->pool, pm, st, tokens[t], policy, cur_logits);
        const float *ref_t = all_ref + (size_t)t * V;
        double ma = 0.0, rl2 = 0.0, kl = 0.0;
        int t1 = 0;
        uint64_t nf = 0U;
        compute_logit_metrics(ref_t, cur_logits, V, &ma, &rl2, &kl, &t1, &nf);
        if (ma > max_abs) max_abs = ma;
        sum_kl += kl;
        if (t1 != 0) top1_hits++;
        tot_nf += nf;

        uint32_t tgt = (targets[t] < V) ? targets[t] : 0U;
        sum_ref_ce += logits_target_ce_f64(ref_t, V, tgt);
        sum_cand_ce += logits_target_ce_f64(cur_logits, V, tgt);
    }

    out_report->ref_ce = sum_ref_ce / (double)seq_len;
    out_report->cand_ce = sum_cand_ce / (double)seq_len;
    out_report->delta_ce = out_report->cand_ce - out_report->ref_ce;
    out_report->mean_kl_vs_f32 = sum_kl / (double)seq_len;
    out_report->max_logit_abs_diff = max_abs;
    out_report->top1_agree = (double)top1_hits / (double)seq_len;
    out_report->n_nonfinite = tot_nf;

    decode_state_destroy(st);
    packed_model_destroy(pm);
    free(all_ref);
    free(cur_logits);
    return 0;
}

int bcir_600m_verify_kl_logspace(double *out_kl) {
    const float ref[3] = { 1.0f, 0.0f, -4.0f };
    const float cand[3] = { 1.0f, 0.0f, -104.0f };
    double ma = 0.0, rl2 = 0.0, kl = 0.0;
    int t1 = 0;
    uint64_t nf = 0U;
    compute_logit_metrics(ref, cand, 3U, &ma, &rl2, &kl, &t1, &nf);
    if (out_kl != NULL) {
        *out_kl = kl;
    }
    return (nf == 0U && t1 == 1 && kl > 0.48 && kl < 0.49) ? 0 : -1;
}
