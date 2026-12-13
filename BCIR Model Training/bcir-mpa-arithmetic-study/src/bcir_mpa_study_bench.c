/*===- bcir_mpa_study_bench.c - Native C11/C++23/GMP/MPFR/FLINT/Arb study harness ===*
 *
 * Links BCIR's production C11/C++23 units directly against system reference math
 * libraries for empirical experiments MPA-1 through MPA-8:
 *   - BCIR C11:   runtime/c/bcir_mpa.c, runtime/c/bcir_dma.c
 *   - BCIR C++23: runtime/cpp/bcir_static_memory.cpp (C ABI)
 *   - System ref: GMP 6.3.0, MPFR 4.2.1, FLINT 3.0.1 (fmpz, fmpq, arb, acb)
 *===----------------------------------------------------------------------===*/
#define _GNU_SOURCE
#include "bcir_dma.h"
#include "bcir_mpa.h"
#include "bcir_static_memory.h"

#include <errno.h>
#include <fcntl.h>
#include <flint/acb.h>
#include <flint/acb_dft.h>
#include <flint/arb.h>
#include <flint/arb_mat.h>
#include <flint/flint.h>
#include <flint/fmpq.h>
#include <flint/fmpq_mat.h>
#include <flint/fmpz.h>
#include <flint/fmpz_mat.h>
#include <gmp.h>
#include <math.h>
#include <mpfr.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

static double now_us(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1e6 + (double)ts.tv_nsec * 1e-3;
}

static int cmp_double(const void *a, const void *b) {
    double da = *(const double *)a;
    double db = *(const double *)b;
    return (da < db) ? -1 : ((da > db) ? 1 : 0);
}

static double median_us(double *vals, int n) {
    if (n <= 0) return 0.0;
    qsort(vals, (size_t)n, sizeof(double), cmp_double);
    if (n % 2 == 1) return vals[n / 2];
    return 0.5 * (vals[n / 2 - 1] + vals[n / 2]);
}

static uint32_t xorshift32(uint32_t *s) {
    uint32_t x = *s;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    *s = x;
    return x;
}

/* Convert little-endian u32 limbs to GMP mpz_t */
static void u32_limbs_to_mpz(mpz_t out, const uint32_t *limbs, size_t n) {
    mpz_import(out, n, -1, sizeof(uint32_t), 0, 0, limbs);
}

/* Verify u32 limbs equal GMP mpz_t */
static int u32_limbs_eq_mpz(const uint32_t *limbs, size_t n, const mpz_t ref) {
    mpz_t got;
    mpz_init(got);
    u32_limbs_to_mpz(got, limbs, n);
    int eq = (mpz_cmp(got, ref) == 0);
    mpz_clear(got);
    return eq;
}

/* Convert bcir_mpa_bigint_t to FLINT fmpz_t */
static void bi_to_fmpz(fmpz_t out, const bcir_mpa_bigint_t *x) {
    if (x->len == 0U || x->sign == 0) {
        fmpz_zero(out);
        return;
    }
    mpz_t tmp;
    mpz_init(tmp);
    mpz_import(tmp, x->len, -1, sizeof(uint32_t), 0, 0, x->limbs);
    if (x->sign < 0) mpz_neg(tmp, tmp);
    fmpz_set_mpz(out, tmp);
    mpz_clear(tmp);
}

/* Check bcir_mpa rational vector equals FLINT fmpq_mat column vector */
static int verify_bi_eq_fmpq_col(uint32_t n, const bcir_mpa_bigint_t *xn,
                                 const bcir_mpa_bigint_t *xd, const fmpq_mat_t X) {
    fmpz_t num, den;
    fmpq_t got;
    fmpz_init(num);
    fmpz_init(den);
    fmpq_init(got);
    int all_ok = 1;
    for (uint32_t i = 0; i < n; ++i) {
        bi_to_fmpz(num, &xn[i]);
        bi_to_fmpz(den, &xd[i]);
        fmpq_set_fmpz_frac(got, num, den);
        if (!fmpq_equal(got, fmpq_mat_entry(X, (slong)i, 0))) {
            all_ok = 0;
            break;
        }
    }
    fmpq_clear(got);
    fmpz_clear(den);
    fmpz_clear(num);
    return all_ok;
}

/* --------------------------------------------------------------------------
 * MPA-1: Integer Multiplication & NTT Crossover Benchmark
 * -------------------------------------------------------------------------- */
typedef struct {
    int bit_width;
    int limbs;
    double schoolbook_us;
    double karatsuba_us;
    double toom3_us;
    double ntt_crt_us;
    double gmp_us;
    double flint_us;
    size_t karatsuba_peak_bytes;
    size_t toom3_peak_bytes;
    size_t ntt_peak_bytes;
    double ntt_setup_frac;
    int all_exact_vs_gmp;
    int gmp_eq_flint;
} mpa1_result_t;

int mpa_study_bench_mul(int bit_width, int repeats, uint32_t seed, mpa1_result_t *res) {
    if (!res || bit_width < 32 || (bit_width % 32) != 0 || repeats < 1) return -1;
    memset(res, 0, sizeof(*res));
    size_t n = (size_t)(bit_width / 32);
    size_t out_n = 2U * n;
    res->bit_width = bit_width;
    res->limbs = (int)n;

    uint32_t *a = (uint32_t *)malloc(n * sizeof(uint32_t));
    uint32_t *b = (uint32_t *)malloc(n * sizeof(uint32_t));
    uint32_t *o_sb = (uint32_t *)malloc(out_n * sizeof(uint32_t));
    uint32_t *o_ka = (uint32_t *)malloc(out_n * sizeof(uint32_t));
    uint32_t *o_t3 = (uint32_t *)malloc(out_n * sizeof(uint32_t));
    uint32_t *o_nt = (uint32_t *)malloc(out_n * sizeof(uint32_t));
    size_t arena_cap = 32U * 1024U * 1024U;
    uint8_t *arena_buf = (uint8_t *)malloc(arena_cap);
    double *ts = (double *)malloc((size_t)repeats * sizeof(double));
    if (!a || !b || !o_sb || !o_ka || !o_t3 || !o_nt || !arena_buf || !ts) {
        free(a); free(b); free(o_sb); free(o_ka); free(o_t3); free(o_nt); free(arena_buf); free(ts);
        return -2;
    }

    uint32_t rng = seed ? seed : 0xA1B2C3D4U;
    for (size_t i = 0; i < n; ++i) {
        a[i] = xorshift32(&rng);
        b[i] = xorshift32(&rng);
    }
    a[n - 1U] |= 0x80000000U;
    b[n - 1U] |= 0x80000000U;

    /* GMP & FLINT setup */
    mpz_t ga, gb, gc;
    mpz_init(ga); mpz_init(gb); mpz_init(gc);
    u32_limbs_to_mpz(ga, a, n);
    u32_limbs_to_mpz(gb, b, n);

    fmpz_t fa, fb, fc;
    fmpz_init(fa); fmpz_init(fb); fmpz_init(fc);
    fmpz_set_mpz(fa, ga);
    fmpz_set_mpz(fb, gb);

    bcir_mpa_arena_t arena;

    /* Batch factor for very fast small multiplications to overcome timer noise */
    int inner = (bit_width <= 256) ? 200 : ((bit_width <= 1024) ? 50 : ((bit_width <= 4096) ? 10 : 1));

    /* 1. GMP */
    mpz_mul(gc, ga, gb);
    for (int r = 0; r < repeats; ++r) {
        double t0 = now_us();
        for (int k = 0; k < inner; ++k) mpz_mul(gc, ga, gb);
        ts[r] = (now_us() - t0) / (double)inner;
    }
    res->gmp_us = median_us(ts, repeats);

    /* 2. FLINT */
    fmpz_mul(fc, fa, fb);
    for (int r = 0; r < repeats; ++r) {
        double t0 = now_us();
        for (int k = 0; k < inner; ++k) fmpz_mul(fc, fa, fb);
        ts[r] = (now_us() - t0) / (double)inner;
    }
    res->flint_us = median_us(ts, repeats);

    mpz_t fc_mpz;
    mpz_init(fc_mpz);
    fmpz_get_mpz(fc_mpz, fc);
    res->gmp_eq_flint = (mpz_cmp(gc, fc_mpz) == 0);
    mpz_clear(fc_mpz);

    /* 3. BCIR Schoolbook */
    int sb_inner = (bit_width >= 16384) ? 1 : inner;
    int sb_reps = (bit_width >= 65536) ? 3 : repeats;
    bcir_mpa_mul_schoolbook(a, n, b, n, o_sb);
    for (int r = 0; r < sb_reps; ++r) {
        double t0 = now_us();
        for (int k = 0; k < sb_inner; ++k) bcir_mpa_mul_schoolbook(a, n, b, n, o_sb);
        ts[r] = (now_us() - t0) / (double)sb_inner;
    }
    res->schoolbook_us = median_us(ts, sb_reps);

    /* 4. BCIR Karatsuba (cutoff = 16 limbs = 512 bits) */
    bcir_mpa_arena_init(&arena, arena_buf, arena_cap);
    bcir_mpa_mul_karatsuba(a, n, b, n, o_ka, 16U, &arena);
    res->karatsuba_peak_bytes = arena.peak;
    for (int r = 0; r < repeats; ++r) {
        double t0 = now_us();
        for (int k = 0; k < sb_inner; ++k) {
            bcir_mpa_arena_init(&arena, arena_buf, arena_cap);
            bcir_mpa_mul_karatsuba(a, n, b, n, o_ka, 16U, &arena);
        }
        ts[r] = (now_us() - t0) / (double)sb_inner;
    }
    res->karatsuba_us = median_us(ts, repeats);

    /* 5. BCIR Toom-3 (cutoff = 24 limbs = 768 bits) */
    bcir_mpa_arena_init(&arena, arena_buf, arena_cap);
    bcir_mpa_mul_toom3(a, n, b, n, o_t3, 24U, &arena);
    res->toom3_peak_bytes = arena.peak;
    for (int r = 0; r < repeats; ++r) {
        double t0 = now_us();
        for (int k = 0; k < sb_inner; ++k) {
            bcir_mpa_arena_init(&arena, arena_buf, arena_cap);
            bcir_mpa_mul_toom3(a, n, b, n, o_t3, 24U, &arena);
        }
        ts[r] = (now_us() - t0) / (double)sb_inner;
    }
    res->toom3_us = median_us(ts, repeats);

    /* 6. BCIR 3-Prime NTT + Garner CRT */
    bcir_mpa_arena_init(&arena, arena_buf, arena_cap);
    int ntt_rc = bcir_mpa_mul_ntt_crt(a, n, b, n, o_nt, &arena);
    res->ntt_peak_bytes = arena.peak;
    if (ntt_rc == BCIR_MPA_OK) {
        for (int r = 0; r < repeats; ++r) {
            double t0 = now_us();
            for (int k = 0; k < sb_inner; ++k) {
                bcir_mpa_arena_init(&arena, arena_buf, arena_cap);
                bcir_mpa_mul_ntt_crt(a, n, b, n, o_nt, &arena);
            }
            ts[r] = (now_us() - t0) / (double)sb_inner;
        }
        res->ntt_crt_us = median_us(ts, repeats);

        /* Measure pure 16-bit digit split + Garner CRT conversion cost vs total NTT+CRT */
        size_t d_len = 2U * n;
        size_t ntt_n = 1U;
        while (ntt_n < 2U * d_len) ntt_n <<= 1;
        uint32_t *u1 = (uint32_t *)malloc(ntt_n * sizeof(uint32_t));
        uint32_t *u2 = (uint32_t *)malloc(ntt_n * sizeof(uint32_t));
        if (u1 && u2) {
            for (size_t i = 0; i < ntt_n; ++i) { u1[i] = (uint32_t)(i & 0xFFFFU); u2[i] = (uint32_t)((i * 3U) & 0xFFFFU); }
            double t0 = now_us();
            for (int k = 0; k < sb_inner; ++k) {
                bcir_mpa_ntt_transform_u32(u1, ntt_n, BCIR_MPA_NTT_P1, 3U, 0);
                bcir_mpa_ntt_transform_u32(u2, ntt_n, BCIR_MPA_NTT_P1, 3U, 0);
                for (size_t i = 0; i < ntt_n; ++i) u1[i] = (uint32_t)(((uint64_t)u1[i] * u2[i]) % BCIR_MPA_NTT_P1);
                bcir_mpa_ntt_transform_u32(u1, ntt_n, BCIR_MPA_NTT_P1, 3U, 1);
            }
            double one_prime_ntt_us = (now_us() - t0) / (double)sb_inner;
            double three_primes = 3.0 * one_prime_ntt_us;
            double conv_frac = (res->ntt_crt_us > 0.0 && res->ntt_crt_us > three_primes)
                                   ? (res->ntt_crt_us - three_primes) / res->ntt_crt_us
                                   : 0.0;
            res->ntt_setup_frac = conv_frac;
        }
        free(u1);
        free(u2);
    }

    int eq_sb = u32_limbs_eq_mpz(o_sb, out_n, gc);
    int eq_ka = u32_limbs_eq_mpz(o_ka, out_n, gc);
    int eq_t3 = u32_limbs_eq_mpz(o_t3, out_n, gc);
    int eq_nt = (ntt_rc == BCIR_MPA_OK) && u32_limbs_eq_mpz(o_nt, out_n, gc);
    res->all_exact_vs_gmp = (eq_sb && eq_ka && eq_t3 && eq_nt && res->gmp_eq_flint);

    fmpz_clear(fa); fmpz_clear(fb); fmpz_clear(fc);
    mpz_clear(ga); mpz_clear(gb); mpz_clear(gc);
    free(a); free(b); free(o_sb); free(o_ka); free(o_t3); free(o_nt); free(arena_buf); free(ts);
    return 0;
}

/* --------------------------------------------------------------------------
 * MPA-4: Cyclic Convolution & Root-of-Unity Benchmark (NTT vs FP64 FFT vs Arb acb vs Cyclotomic)
 * -------------------------------------------------------------------------- */
static void fft_fp64_radix2(double *re, double *im, size_t n, int inverse) {
    size_t j = 0;
    for (size_t i = 1; i < n; ++i) {
        size_t bit = n >> 1;
        while (j & bit) { j ^= bit; bit >>= 1; }
        j ^= bit;
        if (i < j) {
            double tr = re[i]; re[i] = re[j]; re[j] = tr;
            double ti = im[i]; im[i] = im[j]; im[j] = ti;
        }
    }
    const double pi = 3.14159265358979323846;
    for (size_t len = 2; len <= n; len <<= 1) {
        double ang = (inverse ? 2.0 : -2.0) * pi / (double)len;
        double wlen_r = cos(ang), wlen_i = sin(ang);
        for (size_t i = 0; i < n; i += len) {
            double wr = 1.0, wi = 0.0;
            for (size_t k = 0; k < (len >> 1); ++k) {
                double ur = re[i + k], ui = im[i + k];
                double vr = re[i + k + (len >> 1)] * wr - im[i + k + (len >> 1)] * wi;
                double vi = re[i + k + (len >> 1)] * wi + im[i + k + (len >> 1)] * wr;
                re[i + k] = ur + vr;
                im[i + k] = ui + vi;
                re[i + k + (len >> 1)] = ur - vr;
                im[i + k + (len >> 1)] = ui - vi;
                double nwr = wr * wlen_r - wi * wlen_i;
                wi = wr * wlen_i + wi * wlen_r;
                wr = nwr;
            }
        }
    }
    if (inverse) {
        double inv = 1.0 / (double)n;
        for (size_t i = 0; i < n; ++i) { re[i] *= inv; im[i] *= inv; }
    }
}

typedef struct {
    int n;
    double ntt_crt_us;
    double cyclotomic_negacyc_us;
    double fp64_fft_us;
    double acb64_dft_us;
    double acb128_dft_us;
    double fp64_max_abs_err;
    double fp64_rounded_wrong_count;
    double acb64_max_rad;
    double acb128_max_rad;
    int ntt_exact_vs_direct;
    int acb128_contains_exact;
} mpa4_result_t;

int mpa_study_bench_conv_mpa4(int n, int coeff_scale_bits, int repeats, uint32_t seed, mpa4_result_t *res) {
    if (!res || n < 4 || (n & (n - 1)) != 0 || repeats < 1) return -1;
    memset(res, 0, sizeof(*res));
    res->n = n;

    int64_t *a = (int64_t *)malloc((size_t)n * sizeof(int64_t));
    int64_t *b = (int64_t *)malloc((size_t)n * sizeof(int64_t));
    int64_t *exact = (int64_t *)calloc((size_t)n, sizeof(int64_t));
    int64_t *ntt_out = (int64_t *)malloc((size_t)n * sizeof(int64_t));
    int64_t *cyc_out = (int64_t *)malloc((size_t)n * sizeof(int64_t));
    double *ar = (double *)malloc((size_t)n * sizeof(double));
    double *ai = (double *)malloc((size_t)n * sizeof(double));
    double *br = (double *)malloc((size_t)n * sizeof(double));
    double *bi = (double *)malloc((size_t)n * sizeof(double));
    uint8_t *abuf = (uint8_t *)malloc(4U * 1024U * 1024U);
    double *ts = (double *)malloc((size_t)repeats * sizeof(double));
    uint32_t rng = seed ? seed : 0xCAFE1234U;
    int64_t mask = (1LL << coeff_scale_bits) - 1LL;

    for (int i = 0; i < n; ++i) {
        int64_t va = (int64_t)(xorshift32(&rng) & (uint32_t)mask);
        int64_t vb = (int64_t)(xorshift32(&rng) & (uint32_t)mask);
        a[i] = (xorshift32(&rng) & 1U) ? va : -va;
        b[i] = (xorshift32(&rng) & 1U) ? vb : -vb;
    }
    for (int i = 0; i < n; ++i) {
        for (int j = 0; j < n; ++j) {
            exact[(i + j) % n] += a[i] * b[j];
        }
    }

    int inner = (n <= 32) ? 100 : ((n <= 128) ? 20 : 5);
    bcir_mpa_arena_t arena;

    /* 1. BCIR 3-Prime NTT+CRT exact cyclic convolution */
    bcir_mpa_arena_init(&arena, abuf, 4U * 1024U * 1024U);
    int ntt_ok = (bcir_mpa_ntt_cyclic_convolve_exact_i64(a, b, (size_t)n, ntt_out, &arena) == BCIR_MPA_OK);
    res->ntt_exact_vs_direct = ntt_ok && (memcmp(ntt_out, exact, (size_t)n * sizeof(int64_t)) == 0);
    for (int r = 0; r < repeats; ++r) {
        double t0 = now_us();
        for (int k = 0; k < inner; ++k) {
            bcir_mpa_arena_init(&arena, abuf, 4U * 1024U * 1024U);
            bcir_mpa_ntt_cyclic_convolve_exact_i64(a, b, (size_t)n, ntt_out, &arena);
        }
        ts[r] = (now_us() - t0) / (double)inner;
    }
    res->ntt_crt_us = median_us(ts, repeats);

    /* 2. BCIR Exact Cyclotomic Negacyclic Q(zeta_{2n}) = Q[x]/(x^n + 1) */
    for (int r = 0; r < repeats; ++r) {
        double t0 = now_us();
        for (int k = 0; k < inner; ++k) {
            bcir_mpa_cyclotomic_mul_pow2_i64(a, b, (size_t)n, cyc_out);
        }
        ts[r] = (now_us() - t0) / (double)inner;
    }
    res->cyclotomic_negacyc_us = median_us(ts, repeats);

    /* 3. Complex FP64 Radix-2 FFT */
    for (int r = 0; r < repeats; ++r) {
        double t0 = now_us();
        for (int k = 0; k < inner; ++k) {
            for (int i = 0; i < n; ++i) { ar[i] = (double)a[i]; ai[i] = 0.0; br[i] = (double)b[i]; bi[i] = 0.0; }
            fft_fp64_radix2(ar, ai, (size_t)n, 0);
            fft_fp64_radix2(br, bi, (size_t)n, 0);
            for (int i = 0; i < n; ++i) {
                double cr = ar[i] * br[i] - ai[i] * bi[i];
                double ci = ar[i] * bi[i] + ai[i] * br[i];
                ar[i] = cr; ai[i] = ci;
            }
            fft_fp64_radix2(ar, ai, (size_t)n, 1);
        }
        ts[r] = (now_us() - t0) / (double)inner;
    }
    res->fp64_fft_us = median_us(ts, repeats);
    double max_err = 0.0;
    int wrong = 0;
    for (int i = 0; i < n; ++i) {
        double err = fabs(ar[i] - (double)exact[i]);
        if (err > max_err) max_err = err;
        if (llround(ar[i]) != exact[i]) ++wrong;
    }
    res->fp64_max_abs_err = max_err;
    res->fp64_rounded_wrong_count = (double)wrong;

    /* 4. FLINT/Arb Complex Ball acb_dft_convol at prec=64 and prec=128 */
    acb_ptr af = _acb_vec_init(n);
    acb_ptr bf = _acb_vec_init(n);
    acb_ptr cf = _acb_vec_init(n);
    for (int i = 0; i < n; ++i) {
        acb_set_si(af + i, a[i]);
        acb_set_si(bf + i, b[i]);
    }
    int acb_inner = (n <= 32) ? 10 : 2;
    for (int r = 0; r < repeats; ++r) {
        double t0 = now_us();
        for (int k = 0; k < acb_inner; ++k) acb_dft_convol(cf, af, bf, n, 64);
        ts[r] = (now_us() - t0) / (double)acb_inner;
    }
    res->acb64_dft_us = median_us(ts, repeats);
    double r64 = 0.0;
    for (int i = 0; i < n; ++i) {
        double rad = mag_get_d(arb_radref(acb_realref(cf + i)));
        if (rad > r64) r64 = rad;
    }
    res->acb64_max_rad = r64;

    for (int r = 0; r < repeats; ++r) {
        double t0 = now_us();
        for (int k = 0; k < acb_inner; ++k) acb_dft_convol(cf, af, bf, n, 128);
        ts[r] = (now_us() - t0) / (double)acb_inner;
    }
    res->acb128_dft_us = median_us(ts, repeats);
    double r128 = 0.0;
    int all_cont = 1;
    fmpz_t fex;
    fmpz_init(fex);
    for (int i = 0; i < n; ++i) {
        double rad = mag_get_d(arb_radref(acb_realref(cf + i)));
        if (rad > r128) r128 = rad;
        fmpz_set_si(fex, exact[i]);
        if (!arb_contains_fmpz(acb_realref(cf + i), fex)) all_cont = 0;
    }
    fmpz_clear(fex);
    res->acb128_max_rad = r128;
    res->acb128_contains_exact = all_cont;

    _acb_vec_clear(af, n);
    _acb_vec_clear(bf, n);
    _acb_vec_clear(cf, n);
    free(a); free(b); free(exact); free(ntt_out); free(cyc_out);
    free(ar); free(ai); free(br); free(bi); free(abuf); free(ts);
    return 0;
}

/* --------------------------------------------------------------------------
 * MPA-2 & MPA-5: Exact Rational vs FP64/MPFR/Arb Linear System Benchmark
 * -------------------------------------------------------------------------- */
static int fp64_lu_solve(uint32_t n, const int64_t *A_in, const int64_t *b_in, double *x_out) {
    double *M = (double *)malloc((size_t)n * (size_t)(n + 1U) * sizeof(double));
    if (!M) return -1;
    for (uint32_t i = 0; i < n; ++i) {
        for (uint32_t j = 0; j < n; ++j) M[(size_t)i * (n + 1U) + j] = (double)A_in[(size_t)i * n + j];
        M[(size_t)i * (n + 1U) + n] = (double)b_in[i];
    }
    for (uint32_t col = 0; col < n; ++col) {
        uint32_t piv = col;
        double best = fabs(M[(size_t)col * (n + 1U) + col]);
        for (uint32_t r = col + 1U; r < n; ++r) {
            double v = fabs(M[(size_t)r * (n + 1U) + col]);
            if (v > best) { best = v; piv = r; }
        }
        if (best == 0.0) { free(M); return -2; }
        if (piv != col) {
            for (uint32_t c = col; c <= n; ++c) {
                double t = M[(size_t)col * (n + 1U) + c];
                M[(size_t)col * (n + 1U) + c] = M[(size_t)piv * (n + 1U) + c];
                M[(size_t)piv * (n + 1U) + c] = t;
            }
        }
        double pv = M[(size_t)col * (n + 1U) + col];
        for (uint32_t r = col + 1U; r < n; ++r) {
            double f = M[(size_t)r * (n + 1U) + col] / pv;
            for (uint32_t c = col + 1U; c <= n; ++c) {
                M[(size_t)r * (n + 1U) + c] -= f * M[(size_t)col * (n + 1U) + c];
            }
        }
    }
    for (int i = (int)n - 1; i >= 0; --i) {
        double s = M[(size_t)i * (n + 1U) + n];
        for (uint32_t j = (uint32_t)i + 1U; j < n; ++j) s -= M[(size_t)i * (n + 1U) + j] * x_out[j];
        x_out[i] = s / M[(size_t)i * (n + 1U) + (uint32_t)i];
    }
    free(M);
    return 0;
}

static int mpfr_lu_solve(uint32_t n, const int64_t *A_in, const int64_t *b_in, mpfr_prec_t prec, double *x_out_d) {
    size_t cols = (size_t)n + 1U;
    mpfr_t *M = (mpfr_t *)malloc((size_t)n * cols * sizeof(mpfr_t));
    mpfr_t *X = (mpfr_t *)malloc((size_t)n * sizeof(mpfr_t));
    if (!M || !X) { free(M); free(X); return -1; }
    for (size_t k = 0; k < (size_t)n * cols; ++k) mpfr_init2(M[k], prec);
    for (uint32_t i = 0; i < n; ++i) {
        mpfr_init2(X[i], prec);
        for (uint32_t j = 0; j < n; ++j) mpfr_set_sj(M[(size_t)i * cols + j], A_in[(size_t)i * n + j], MPFR_RNDN);
        mpfr_set_sj(M[(size_t)i * cols + n], b_in[i], MPFR_RNDN);
    }
    mpfr_t tmp, f, a1, a2;
    mpfr_init2(tmp, prec); mpfr_init2(f, prec); mpfr_init2(a1, prec); mpfr_init2(a2, prec);

    int ok = 0;
    for (uint32_t col = 0; col < n; ++col) {
        uint32_t piv = col;
        mpfr_abs(a1, M[(size_t)col * cols + col], MPFR_RNDN);
        for (uint32_t r = col + 1U; r < n; ++r) {
            mpfr_abs(a2, M[(size_t)r * cols + col], MPFR_RNDN);
            if (mpfr_greater_p(a2, a1)) { mpfr_set(a1, a2, MPFR_RNDN); piv = r; }
        }
        if (mpfr_zero_p(a1)) { ok = -2; break; }
        if (piv != col) {
            for (uint32_t c = col; c <= n; ++c) mpfr_swap(M[(size_t)col * cols + c], M[(size_t)piv * cols + c]);
        }
        for (uint32_t r = col + 1U; r < n; ++r) {
            mpfr_div(f, M[(size_t)r * cols + col], M[(size_t)col * cols + col], MPFR_RNDN);
            for (uint32_t c = col + 1U; c <= n; ++c) {
                mpfr_mul(tmp, f, M[(size_t)col * cols + c], MPFR_RNDN);
                mpfr_sub(M[(size_t)r * cols + c], M[(size_t)r * cols + c], tmp, MPFR_RNDN);
            }
        }
    }
    if (ok == 0) {
        for (int i = (int)n - 1; i >= 0; --i) {
            mpfr_set(tmp, M[(size_t)i * cols + n], MPFR_RNDN);
            for (uint32_t j = (uint32_t)i + 1U; j < n; ++j) {
                mpfr_mul(f, M[(size_t)i * cols + j], X[j], MPFR_RNDN);
                mpfr_sub(tmp, tmp, f, MPFR_RNDN);
            }
            mpfr_div(X[i], tmp, M[(size_t)i * cols + (uint32_t)i], MPFR_RNDN);
            x_out_d[i] = mpfr_get_d(X[i], MPFR_RNDN);
        }
    }
    mpfr_clear(tmp); mpfr_clear(f); mpfr_clear(a1); mpfr_clear(a2);
    for (size_t k = 0; k < (size_t)n * cols; ++k) mpfr_clear(M[k]);
    for (uint32_t i = 0; i < n; ++i) mpfr_clear(X[i]);
    free(M); free(X);
    return ok;
}

typedef struct {
    int n;
    double bcir_bareiss_us;
    double bcir_multimod_us;
    double bcir_dixon_us;
    double flint_fflu_us;
    double flint_multimod_us;
    double flint_dixon_us;
    double flint_auto_us;
    double fp64_lu_us;
    double mpfr128_lu_us;
    double arb64_us;
    double arb128_us;
    double arb256_us;
    int bcir_bareiss_ok;
    int bcir_multimod_ok;
    int bcir_dixon_ok;
    int arb64_ok;
    int arb128_ok;
    int arb256_ok;
    size_t multimod_primes_used;
    size_t multimod_unlucky_skipped;
    size_t multimod_arena_peak;
    uint64_t multimod_arena_resets;
    uint32_t dixon_steps_used;
    size_t dixon_arena_peak;
    size_t bareiss_arena_peak;
    double fp64_rel_residual;
    double fp64_rel_forward_err;
    double mpfr128_rel_forward_err;
    double arb64_max_rad;
    double arb128_max_rad;
    double arb256_max_rad;
    int max_exact_den_bits;
} mpa2_result_t;

int mpa_study_bench_linalg_mpa2(uint32_t n, const int64_t *A, const int64_t *b,
                                const uint32_t *primes, size_t n_primes,
                                int run_bareiss, int run_multimod, int run_dixon,
                                int repeats, mpa2_result_t *res) {
    if (!A || !b || !primes || !res || n == 0U || repeats < 1) return -1;
    memset(res, 0, sizeof(*res));
    res->n = (int)n;
    double *ts = (double *)malloc((size_t)repeats * sizeof(double));
    size_t arena_cap = 64U * 1024U * 1024U;
    uint8_t *arena_buf = (uint8_t *)malloc(arena_cap);
    if (!ts || !arena_buf) { free(ts); free(arena_buf); return -2; }

    /* Build FLINT fmpz_mat A & B */
    fmpz_mat_t fA, fB;
    fmpq_mat_t fX_auto, fX_fflu, fX_mm, fX_dix;
    fmpz_mat_init(fA, (slong)n, (slong)n);
    fmpz_mat_init(fB, (slong)n, 1);
    fmpq_mat_init(fX_auto, (slong)n, 1);
    fmpq_mat_init(fX_fflu, (slong)n, 1);
    fmpq_mat_init(fX_mm, (slong)n, 1);
    fmpq_mat_init(fX_dix, (slong)n, 1);

    for (uint32_t i = 0; i < n; ++i) {
        fmpz_set_si(fmpz_mat_entry(fB, (slong)i, 0), b[i]);
        for (uint32_t j = 0; j < n; ++j) {
            fmpz_set_si(fmpz_mat_entry(fA, (slong)i, (slong)j), A[(size_t)i * n + j]);
        }
    }

    /* 1. FLINT exact reference solvers */
    int fl_ok = fmpq_mat_solve_fmpz_mat(fX_auto, fA, fB);
    if (!fl_ok) {
        fmpz_mat_clear(fA); fmpz_mat_clear(fB);
        fmpq_mat_clear(fX_auto); fmpq_mat_clear(fX_fflu); fmpq_mat_clear(fX_mm); fmpq_mat_clear(fX_dix);
        free(ts); free(arena_buf);
        return -3;
    }
    int max_den_bits = 0;
    double *x_exact_d = (double *)malloc((size_t)n * sizeof(double));
    double norm_x = 0.0, norm_b = 0.0;
    for (uint32_t i = 0; i < n; ++i) {
        int db = (int)fmpz_bits(fmpq_denref(fmpq_mat_entry(fX_auto, (slong)i, 0)));
        if (db > max_den_bits) max_den_bits = db;
        x_exact_d[i] = fmpq_get_d(fmpq_mat_entry(fX_auto, (slong)i, 0));
        norm_x += x_exact_d[i] * x_exact_d[i];
        norm_b += (double)b[i] * (double)b[i];
    }
    norm_x = sqrt(norm_x);
    norm_b = sqrt(norm_b);
    res->max_exact_den_bits = max_den_bits;

    for (int r = 0; r < repeats; ++r) {
        double t0 = now_us();
        fmpq_mat_solve_fmpz_mat(fX_auto, fA, fB);
        ts[r] = now_us() - t0;
    }
    res->flint_auto_us = median_us(ts, repeats);

    for (int r = 0; r < repeats; ++r) {
        double t0 = now_us();
        fmpq_mat_solve_fmpz_mat_fraction_free(fX_fflu, fA, fB);
        ts[r] = now_us() - t0;
    }
    res->flint_fflu_us = median_us(ts, repeats);

    for (int r = 0; r < repeats; ++r) {
        double t0 = now_us();
        fmpq_mat_solve_fmpz_mat_multi_mod(fX_mm, fA, fB);
        ts[r] = now_us() - t0;
    }
    res->flint_multimod_us = median_us(ts, repeats);

    for (int r = 0; r < repeats; ++r) {
        double t0 = now_us();
        fmpq_mat_solve_fmpz_mat_dixon(fX_dix, fA, fB);
        ts[r] = now_us() - t0;
    }
    res->flint_dixon_us = median_us(ts, repeats);

    /* Allocate BCIR output bigint vectors */
    size_t limb_cap = (size_t)(max_den_bits / 32 + 64);
    if (limb_cap < 64U) limb_cap = 64U;
    bcir_mpa_bigint_t *xn = (bcir_mpa_bigint_t *)malloc((size_t)n * sizeof(bcir_mpa_bigint_t));
    bcir_mpa_bigint_t *xd = (bcir_mpa_bigint_t *)malloc((size_t)n * sizeof(bcir_mpa_bigint_t));
    uint32_t *out_limbs = (uint32_t *)malloc(2U * (size_t)n * limb_cap * sizeof(uint32_t));
    for (uint32_t i = 0; i < n; ++i) {
        bcir_mpa_bi_init(&xn[i], out_limbs + (2U * (size_t)i) * limb_cap, limb_cap);
        bcir_mpa_bi_init(&xd[i], out_limbs + (2U * (size_t)i + 1U) * limb_cap, limb_cap);
    }

    bcir_mpa_arena_t arena;

    /* 2. BCIR Bareiss */
    if (run_bareiss) {
        bcir_mpa_arena_init(&arena, arena_buf, arena_cap);
        int rc = bcir_mpa_solve_bareiss_exact(n, A, b, xn, xd, &arena);
        res->bcir_bareiss_ok = (rc == BCIR_MPA_OK) && verify_bi_eq_fmpq_col(n, xn, xd, fX_auto);
        res->bareiss_arena_peak = arena.peak;
        if (res->bcir_bareiss_ok) {
            for (int r = 0; r < repeats; ++r) {
                bcir_mpa_arena_init(&arena, arena_buf, arena_cap);
                double t0 = now_us();
                bcir_mpa_solve_bareiss_exact(n, A, b, xn, xd, &arena);
                ts[r] = now_us() - t0;
            }
            res->bcir_bareiss_us = median_us(ts, repeats);
        }
    }

    /* 3. BCIR Multi-Prime CRT + Farey */
    if (run_multimod) {
        size_t used = 0U, unl = 0U;
        bcir_mpa_arena_init(&arena, arena_buf, arena_cap);
        int rc = bcir_mpa_solve_multimodular_exact(n, A, b, primes, n_primes, xn, xd, &used, &unl, &arena);
        res->bcir_multimod_ok = (rc == BCIR_MPA_OK) && verify_bi_eq_fmpq_col(n, xn, xd, fX_auto);
        res->multimod_primes_used = used;
        res->multimod_unlucky_skipped = unl;
        res->multimod_arena_peak = arena.peak;
        res->multimod_arena_resets = arena.resets;
        if (res->bcir_multimod_ok) {
            for (int r = 0; r < repeats; ++r) {
                bcir_mpa_arena_init(&arena, arena_buf, arena_cap);
                double t0 = now_us();
                bcir_mpa_solve_multimodular_exact(n, A, b, primes, n_primes, xn, xd, &used, &unl, &arena);
                ts[r] = now_us() - t0;
            }
            res->bcir_multimod_us = median_us(ts, repeats);
        }
    }

    /* 4. BCIR Dixon p-adic lifting */
    if (run_dixon) {
        uint32_t steps = 0U;
        uint32_t dixon_p = primes[0];
        /* Pick first non-singular prime for Dixon */
        bcir_mpa_arena_init(&arena, arena_buf, arena_cap);
        int rc = BCIR_MPA_ERR_SINGULAR;
        for (size_t pi = 0; pi < n_primes && pi < 8U; ++pi) {
            dixon_p = primes[pi];
            bcir_mpa_arena_init(&arena, arena_buf, arena_cap);
            rc = bcir_mpa_solve_dixon_exact(n, A, b, dixon_p, (uint32_t)n_primes + 16U, xn, xd, &steps, &arena);
            if (rc != BCIR_MPA_ERR_SINGULAR) break;
        }
        res->bcir_dixon_ok = (rc == BCIR_MPA_OK) && verify_bi_eq_fmpq_col(n, xn, xd, fX_auto);
        res->dixon_steps_used = steps;
        res->dixon_arena_peak = arena.peak;
        if (res->bcir_dixon_ok) {
            for (int r = 0; r < repeats; ++r) {
                bcir_mpa_arena_init(&arena, arena_buf, arena_cap);
                double t0 = now_us();
                bcir_mpa_solve_dixon_exact(n, A, b, dixon_p, (uint32_t)n_primes + 16U, xn, xd, &steps, &arena);
                ts[r] = now_us() - t0;
            }
            res->bcir_dixon_us = median_us(ts, repeats);
        }
    }

    /* 5. FP64 Pivoted LU: Wilkinson backward residual vs true forward error */
    double *x_fp64 = (double *)calloc((size_t)n, sizeof(double));
    int fp_rc = fp64_lu_solve(n, A, b, x_fp64);
    if (fp_rc == 0) {
        for (int r = 0; r < repeats; ++r) {
            double t0 = now_us();
            fp64_lu_solve(n, A, b, x_fp64);
            ts[r] = now_us() - t0;
        }
        res->fp64_lu_us = median_us(ts, repeats);
        double res_sq = 0.0, err_sq = 0.0, norm_xf = 0.0, norm_A = 0.0;
        for (uint32_t i = 0; i < n; ++i) {
            double ax = 0.0;
            for (uint32_t j = 0; j < n; ++j) {
                double aij = (double)A[(size_t)i * n + j];
                ax += aij * x_fp64[j];
                norm_A += aij * aij;
            }
            double ri = ax - (double)b[i];
            res_sq += ri * ri;
            norm_xf += x_fp64[i] * x_fp64[i];
            double ei = x_fp64[i] - x_exact_d[i];
            err_sq += ei * ei;
        }
        double denom_wilk = sqrt(norm_A) * sqrt(norm_xf) + norm_b;
        res->fp64_rel_residual = (denom_wilk > 0.0) ? sqrt(res_sq) / denom_wilk : sqrt(res_sq);
        res->fp64_rel_forward_err = (norm_x > 0.0) ? sqrt(err_sq) / norm_x : sqrt(err_sq);
    }

    /* 6. MPFR 128-bit Pivoted LU */
    double *x_mpfr = (double *)calloc((size_t)n, sizeof(double));
    if (mpfr_lu_solve(n, A, b, 128, x_mpfr) == 0) {
        int m_reps = (n > 32U) ? 1 : repeats;
        for (int r = 0; r < m_reps; ++r) {
            double t0 = now_us();
            mpfr_lu_solve(n, A, b, 128, x_mpfr);
            ts[r] = now_us() - t0;
        }
        res->mpfr128_lu_us = median_us(ts, m_reps);
        double err_sq = 0.0;
        for (uint32_t i = 0; i < n; ++i) {
            double ei = x_mpfr[i] - x_exact_d[i];
            err_sq += ei * ei;
        }
        res->mpfr128_rel_forward_err = (norm_x > 0.0) ? sqrt(err_sq) / norm_x : sqrt(err_sq);
    }

    /* 7. FLINT/Arb Certified Real Ball arb_mat_solve_lu at prec = 64, 128, 256 */
    arb_mat_t aA, aB, aX;
    arb_mat_init(aA, (slong)n, (slong)n);
    arb_mat_init(aB, (slong)n, 1);
    arb_mat_init(aX, (slong)n, 1);
    const slong precs[3] = {64, 128, 256};
    for (int p_idx = 0; p_idx < 3; ++p_idx) {
        slong prec = precs[p_idx];
        arb_mat_set_fmpz_mat(aA, fA);
        arb_mat_set_fmpz_mat(aB, fB);
        int ok = arb_mat_solve_lu(aX, aA, aB, prec);
        double t_med = 0.0;
        double max_rel_rad = -1.0;
        if (ok) {
            for (int r = 0; r < repeats; ++r) {
                double t0 = now_us();
                arb_mat_solve_lu(aX, aA, aB, prec);
                ts[r] = now_us() - t0;
            }
            t_med = median_us(ts, repeats);
            double max_rad = 0.0;
            for (uint32_t i = 0; i < n; ++i) {
                arb_srcptr ent = arb_mat_entry(aX, (slong)i, 0);
                if (!arb_is_finite(ent) || !arb_contains_fmpq(ent, fmpq_mat_entry(fX_auto, (slong)i, 0))) {
                    ok = 0;
                    break;
                }
                double rad = mag_get_d(arb_radref(ent));
                if (rad > max_rad) max_rad = rad;
            }
            max_rel_rad = (ok && norm_x > 0.0) ? (max_rad / norm_x) : (ok ? max_rad : -1.0);
        }
        if (p_idx == 0) { res->arb64_ok = ok; res->arb64_us = t_med; res->arb64_max_rad = max_rel_rad; }
        if (p_idx == 1) { res->arb128_ok = ok; res->arb128_us = t_med; res->arb128_max_rad = max_rel_rad; }
        if (p_idx == 2) { res->arb256_ok = ok; res->arb256_us = t_med; res->arb256_max_rad = max_rel_rad; }
    }

    arb_mat_clear(aA); arb_mat_clear(aB); arb_mat_clear(aX);
    fmpz_mat_clear(fA); fmpz_mat_clear(fB);
    fmpq_mat_clear(fX_auto); fmpq_mat_clear(fX_fflu); fmpq_mat_clear(fX_mm); fmpq_mat_clear(fX_dix);
    free(x_exact_d); free(x_fp64); free(x_mpfr);
    free(xn); free(xd); free(out_limbs); free(ts); free(arena_buf);
    return 0;
}

/* --------------------------------------------------------------------------
 * MPA-6: Memory-Aware & HAM-Tiered Elimination (bcir_static_memory + bcir_dma + O_DIRECT)
 * -------------------------------------------------------------------------- */
typedef struct {
    int n;
    int primes_used;
    int64_t sm_lower_bound_bytes;
    int64_t sm_first_fit_bytes;
    int64_t sm_incumbent_bytes;
    size_t unrestricted_peak_bytes;
    size_t arena_reuse_peak_bytes;
    size_t ham_dram_peak_bytes;
    size_t ham_checkpoint_bytes;
    size_t ham_total_io_bytes;
    size_t dma_desc_count;
    int dma_admitted;
    int used_o_direct;
    double unrestricted_us;
    double arena_reuse_us;
    double ham_total_us;
    double ham_io_us;
    double ham_compute_us;
    int all_modes_exact_match;
} mpa6_result_t;

int mpa_study_bench_ham_mpa6(uint32_t n, const int64_t *A, const int64_t *b,
                             const uint32_t *primes, size_t n_primes,
                             const char *ham_backing_path, mpa6_result_t *res) {
    if (!A || !b || !primes || !ham_backing_path || !res || n == 0U || n_primes < 2U) return -1;
    memset(res, 0, sizeof(*res));
    res->n = (int)n;

    /* Determine exact primes_used and reference solution via bcir_mpa_solve_multimodular_exact */
    size_t arena_cap = 64U * 1024U * 1024U;
    uint8_t *abuf = (uint8_t *)malloc(arena_cap);
    size_t limb_cap = n_primes + 16U;
    bcir_mpa_bigint_t *ref_n = (bcir_mpa_bigint_t *)malloc((size_t)n * sizeof(bcir_mpa_bigint_t));
    bcir_mpa_bigint_t *ref_d = (bcir_mpa_bigint_t *)malloc((size_t)n * sizeof(bcir_mpa_bigint_t));
    uint32_t *ref_limbs = (uint32_t *)malloc(2U * (size_t)n * limb_cap * sizeof(uint32_t));
    for (uint32_t i = 0; i < n; ++i) {
        bcir_mpa_bi_init(&ref_n[i], ref_limbs + (2U * (size_t)i) * limb_cap, limb_cap);
        bcir_mpa_bi_init(&ref_d[i], ref_limbs + (2U * (size_t)i + 1U) * limb_cap, limb_cap);
    }

    bcir_mpa_arena_t arena;
    size_t primes_used = 0U, unl = 0U;
    bcir_mpa_arena_init(&arena, abuf, arena_cap);
    double t0 = now_us();
    int rc_seq = bcir_mpa_solve_multimodular_exact(n, A, b, primes, n_primes, ref_n, ref_d, &primes_used, &unl, &arena);
    res->arena_reuse_us = now_us() - t0;
    if (rc_seq != BCIR_MPA_OK || primes_used == 0U) {
        free(abuf); free(ref_n); free(ref_d); free(ref_limbs);
        return -2;
    }
    res->primes_used = (int)primes_used;
    res->arena_reuse_peak_bytes = arena.peak;

    /* 1. Plan exact lifetimes using REAL BCIR C++23 runtime/cpp/bcir_static_memory.cpp!
     * Items:
     *   - rid 0: persistent CRT accumulator vector R[n] + M (live [0, 2*P + 2])
     *   - rid 1: persistent proof/solution certificate (x_num, x_den) (live [2*P, 2*P + 2])
     *   - rid 2..P+1: per-prime modular elimination matrix A_mod + b_mod + LU scratch (live [2*k, 2*k+2])
     */
    size_t P = primes_used;
    size_t n_items = P + 2U;
    bcir_sm_item *items = (bcir_sm_item *)malloc(n_items * sizeof(bcir_sm_item));
    bcir_sm_offset *offs = (bcir_sm_offset *)malloc(n_items * sizeof(bcir_sm_offset));
    int64_t crt_bytes = (int64_t)((n + 2U) * (P + 4U) * sizeof(uint32_t));
    int64_t prime_mat_bytes = (int64_t)((size_t)n * (size_t)(n + 2U) * sizeof(uint32_t) * 2U);
    int64_t cert_bytes = (int64_t)(2U * (size_t)n * (P + 4U) * sizeof(uint32_t));
    items[0] = (bcir_sm_item){0, crt_bytes, 64, 0, (int64_t)(2U * P + 2U)};
    items[1] = (bcir_sm_item){1, cert_bytes, 64, (int64_t)(2U * P), (int64_t)(2U * P + 2U)};
    for (size_t k = 0; k < P; ++k) {
        items[2U + k] = (bcir_sm_item){(int64_t)(2U + k), prime_mat_bytes, 64, (int64_t)(2U * k), (int64_t)(2U * k + 2U)};
    }
    bcir_host_allocator alloc = bcir_host_allocator_default();
    int64_t lb = 0;
    bcir_sm_lower_bound(items, n_items, &alloc, &lb);
    res->sm_lower_bound_bytes = lb;

    bcir_sm_layout lay_ff = {offs, n_items, 0, 0, 0, 0, 0};
    bcir_sm_first_fit(items, n_items, &alloc, &lay_ff);
    res->sm_first_fit_bytes = lay_ff.extent;

    bcir_sm_layout lay_inc = {offs, n_items, 0, 0, 0, 0, 0};
    bcir_sm_incumbent(items, n_items, &alloc, &lay_inc);
    res->sm_incumbent_bytes = lay_inc.extent;
    free(items); free(offs);

    /* 2. Compile REAL BCIR C11 DMA descriptors (runtime/c/bcir_dma.c) for DRAM <-> HAM staging */
    size_t mat_bytes = (size_t)n * (size_t)n * sizeof(uint32_t);
    size_t aligned_slot = ((mat_bytes + 4095U) / 4096U) * 4096U;
    bcir_dma_bank banks[2] = {
        { (uint64_t)aligned_slot * 4U, 1U, 4096U },              /* Bank 0: DRAM staging window */
        { (uint64_t)aligned_slot * (uint64_t)(P + 4U), 1U, 4096U } /* Bank 1: HAM NVMe/file backing */
    };
    bcir_dma_view src_v;
    memset(&src_v, 0, sizeof(src_v));
    src_v.bank = 0U; src_v.ndim = 2U; src_v.nstrides = 2U; src_v.offset = 0U; src_v.elem_bytes = 4U;
    src_v.shape[0] = n; src_v.shape[1] = n; src_v.strides[0] = n; src_v.strides[1] = 1U;
    bcir_dma_view dst_v = src_v;
    dst_v.bank = 1U;
    dst_v.offset = (uint64_t)aligned_slot;
    unsigned ref_bits = 0U;
    size_t desc_cnt = 0U;
    bcir_dma_desc descs[16];
    int dma_rc = bcir_dma_descriptors(&src_v, &dst_v, banks, 2U, descs, 16U, &desc_cnt, &ref_bits);
    res->dma_admitted = (dma_rc == BCIR_DMA_OK && ref_bits == 0U);
    res->dma_desc_count = desc_cnt;

    /* 3. Mode A: Unrestricted (retains all P modular matrices + per-prime solutions simultaneously) */
    uint32_t **all_Amod = (uint32_t **)calloc(P, sizeof(uint32_t *));
    uint32_t **all_bmod = (uint32_t **)calloc(P, sizeof(uint32_t *));
    uint32_t **all_xmod = (uint32_t **)calloc(P, sizeof(uint32_t *));
    uint32_t *used_p = (uint32_t *)malloc(P * sizeof(uint32_t));
    size_t unres_bytes = 0U;
    t0 = now_us();
    size_t got_p = 0U;
    for (size_t pi = 0; pi < n_primes && got_p < P; ++pi) {
        uint32_t p = primes[pi];
        uint32_t *Am = (uint32_t *)malloc((size_t)n * (size_t)n * sizeof(uint32_t));
        uint32_t *bm = (uint32_t *)malloc((size_t)n * sizeof(uint32_t));
        uint32_t *xm = (uint32_t *)malloc((size_t)n * sizeof(uint32_t));
        unres_bytes += ((size_t)n * (size_t)n + 2U * (size_t)n) * sizeof(uint32_t);
        for (uint32_t i = 0; i < n; ++i) {
            int64_t bv = b[i] % (int64_t)p;
            bm[i] = (uint32_t)(bv < 0 ? bv + (int64_t)p : bv);
            for (uint32_t j = 0; j < n; ++j) {
                int64_t av = A[(size_t)i * n + j] % (int64_t)p;
                Am[(size_t)i * n + j] = (uint32_t)(av < 0 ? av + (int64_t)p : av);
            }
        }
        uint32_t detm = 0U;
        bcir_mpa_arena_init(&arena, abuf, arena_cap);
        if (bcir_mpa_mod_lu_solve_u32(n, Am, bm, p, xm, &detm, &arena) == BCIR_MPA_OK) {
            all_Amod[got_p] = Am;
            all_bmod[got_p] = bm;
            all_xmod[got_p] = xm;
            used_p[got_p] = p;
            ++got_p;
        } else {
            free(Am); free(bm); free(xm);
        }
    }
    res->unrestricted_us = now_us() - t0;
    /* Add arena scratch of the last prime + CRT state */
    res->unrestricted_peak_bytes = unres_bytes + (size_t)crt_bytes + (size_t)n * (size_t)n * sizeof(uint32_t);

    /* 4. Mode C: HAM O_DIRECT streamed staging (write aligned prime matrix + read back + checkpoint CRT) */
    size_t io_buf_sz = aligned_slot;
    void *io_buf = NULL;
    if (posix_memalign(&io_buf, 4096U, io_buf_sz) != 0) io_buf = NULL;
    int fd = open(ham_backing_path, O_CREAT | O_RDWR | O_TRUNC | O_DIRECT, 0600);
    int used_direct = 1;
    if (fd < 0) {
        used_direct = 0;
        fd = open(ham_backing_path, O_CREAT | O_RDWR | O_TRUNC | O_SYNC, 0600);
    }
    res->used_o_direct = used_direct;

    double io_us = 0.0, comp_us = 0.0;
    size_t total_io = 0U;
    size_t ckpt_bytes = 0U;
    int ham_match = 1;
    if (fd >= 0 && io_buf) {
        uint32_t *bm_s = (uint32_t *)malloc((size_t)n * sizeof(uint32_t));
        uint32_t *xm_s = (uint32_t *)malloc((size_t)n * sizeof(uint32_t));
        size_t ham_arena_cap = (size_t)n * (size_t)(n + 2U) * sizeof(uint32_t) * 2U + 65536U;
        uint8_t *ham_abuf = (uint8_t *)malloc(ham_arena_cap);
        for (size_t k = 0; k < got_p; ++k) {
            uint32_t p = used_p[k];
            double tc0 = now_us();
            memset(io_buf, 0, io_buf_sz);
            uint32_t *Am = (uint32_t *)io_buf;
            for (uint32_t i = 0; i < n; ++i) {
                int64_t bv = b[i] % (int64_t)p;
                bm_s[i] = (uint32_t)(bv < 0 ? bv + (int64_t)p : bv);
                for (uint32_t j = 0; j < n; ++j) {
                    int64_t av = A[(size_t)i * n + j] % (int64_t)p;
                    Am[(size_t)i * n + j] = (uint32_t)(av < 0 ? av + (int64_t)p : av);
                }
            }
            comp_us += (now_us() - tc0);

            /* Stage prime matrix out to HAM and read back into single DRAM tile */
            double ti0 = now_us();
            off_t off = (off_t)(k * io_buf_sz);
            ssize_t w = pwrite(fd, io_buf, io_buf_sz, off);
            ssize_t r = pread(fd, io_buf, io_buf_sz, off);
            io_us += (now_us() - ti0);
            if (w > 0) total_io += (size_t)w;
            if (r > 0) total_io += (size_t)r;

            tc0 = now_us();
            uint32_t detm = 0U;
            bcir_mpa_arena_init(&arena, ham_abuf, ham_arena_cap);
            int r_lu = bcir_mpa_mod_lu_solve_u32(n, (const uint32_t *)io_buf, bm_s, p, xm_s, &detm, &arena);
            comp_us += (now_us() - tc0);
            if (r_lu != BCIR_MPA_OK || memcmp(xm_s, all_xmod[k], (size_t)n * sizeof(uint32_t)) != 0) {
                ham_match = 0;
            }
        }
        /* Write final CRT checkpoint block (4096-aligned) */
        size_t ck_sz = (((size_t)cert_bytes + 4095U) / 4096U) * 4096U;
        void *ck_buf = NULL;
        if (posix_memalign(&ck_buf, 4096U, ck_sz) == 0 && ck_buf) {
            memset(ck_buf, 0, ck_sz);
            memcpy(ck_buf, ref_limbs, (size_t)n * sizeof(uint32_t));
            double ti0 = now_us();
            ssize_t w = pwrite(fd, ck_buf, ck_sz, (off_t)(got_p * io_buf_sz));
            io_us += (now_us() - ti0);
            if (w > 0) { total_io += (size_t)w; ckpt_bytes = (size_t)w; }
            free(ck_buf);
        }
        res->ham_dram_peak_bytes = io_buf_sz + ham_arena_cap + (size_t)crt_bytes;
        free(bm_s); free(xm_s); free(ham_abuf);
        close(fd);
        unlink(ham_backing_path);
    } else {
        ham_match = 0;
    }
    res->ham_io_us = io_us;
    res->ham_compute_us = comp_us;
    res->ham_total_us = io_us + comp_us;
    res->ham_total_io_bytes = total_io;
    res->ham_checkpoint_bytes = ckpt_bytes;
    res->all_modes_exact_match = ham_match && (got_p == P);

    free(io_buf);
    for (size_t k = 0; k < got_p; ++k) { free(all_Amod[k]); free(all_bmod[k]); free(all_xmod[k]); }
    free(all_Amod); free(all_bmod); free(all_xmod); free(used_p);
    free(abuf); free(ref_n); free(ref_d); free(ref_limbs);
    return 0;
}

/* --------------------------------------------------------------------------
 * MPA-3: Thin timed wrapper around C11 bcir_mpa_f4_reduce_modp for Modular F4
 * -------------------------------------------------------------------------- */
int mpa_study_f4_rref_modp(uint32_t n_rows, uint32_t n_cols, uint32_t *mat,
                           uint32_t prime, uint32_t *out_rank,
                           uint64_t *out_row_ops, double *out_us) {
    bcir_mpa_arena_t arena;
    size_t need = (size_t)(n_rows + n_cols + 64U) * 16U;
    if (need < 65536U) need = 65536U;
    uint8_t *buf = (uint8_t *)malloc(need);
    if (!buf) return BCIR_MPA_ERR_OOM;
    bcir_mpa_arena_init(&arena, buf, need);
    double t0 = now_us();
    int rc = bcir_mpa_f4_reduce_modp(n_rows, n_cols, mat, prime, out_rank, out_row_ops, &arena);
    if (out_us) *out_us = now_us() - t0;
    free(buf);
    return rc;
}
