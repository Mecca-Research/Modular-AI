/*===- bcir_adv_math_bench.c - Track B Mathematical Foundations Suite (M1..M5) -===
 *
 * Pure ISO C11 + AVX2/FMA + FP64 exact-reference benchmark & verification suite:
 *   M1: BCIR-CSD C0-Semigroup & Lumer-Phillips vs Non-Normal Kreiss Explosion;
 *       Lie-Trotter O(n^-1) vs Strang O(n^-2) vs Cayley-Strang O(n^-2) Trotter-Kato.
 *   M2: Modified Feynman-Kac PDE<->SDE verification vs Exact Riccati ODE;
 *       NOVEL Hybrid Divergence-Pathwise (SIFK: Stein + BEL) Gradient Theorem
 *       unbiasedness, variance reduction, and live INT4 QAT optimization vs STE & BEL.
 *   M3: Kalman-BSDE Adjoint Filter vs SGD+Mom & AdamW under heteroscedastic
 *       martingale gradient noise (measuring automatic K_clean vs K_noisy separation).
 *   M4: Cauchy's Integral Formula contour quadrature (M=4..48) for exp(tA) & A^(-1/2)
 *       with exact Jacobi FP64 oracle; Nachbin's Exponential-Type Growth Bound Verifier.
 *   M5: Haswell-EP AVX2 DHT vs Complex FFT vs FWHT microbenchmark;
 *       Poisson kernel exact semigroup identity P_{r1}*P_{r2} = P_{r1*r2} and real-to-real
 *       Hartley diagonalization; Zero-expf Poisson vs Softmax inner decode scan speed.
 *===------------------------------------------------------------------------===*/
#define _GNU_SOURCE
#include "bcir_adv_math_engine.h"
#include <immintrin.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

static inline double now_sec(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static uint64_t rng_sm64(uint64_t *x) {
    uint64_t z = (*x += 0x9E3779B97F4A7C15ULL);
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
    return z ^ (z >> 31);
}

static double rng_normal(uint64_t *st) {
    double u1 = (double)((rng_sm64(st) >> 11) + 1ULL) * (1.0 / 9007199254740993.0);
    double u2 = (double)(rng_sm64(st) >> 11) * (1.0 / 9007199254740992.0);
    return sqrt(-2.0 * log(u1)) * cos(2.0 * M_PI * u2);
}

/* ============================================================================
 * Small Dense FP64 Linear Algebra Helpers (Exact Oracles for M1 & M4)
 * ============================================================================ */
static void mat_zero(double *A, int n) { memset(A, 0, (size_t)n * n * sizeof(double)); }
static void mat_eye(double *A, int n) {
    mat_zero(A, n);
    for (int i = 0; i < n; i++) A[i * n + i] = 1.0;
}
static void mat_mul(const double *A, const double *B, double *C, int n) {
    double tmp[256];
    for (int i = 0; i < n; i++) {
        for (int j = 0; j < n; j++) {
            double s = 0.0;
            for (int k = 0; k < n; k++) s += A[i * n + k] * B[k * n + j];
            tmp[i * n + j] = s;
        }
    }
    memcpy(C, tmp, (size_t)n * n * sizeof(double));
}
static double mat_frob_diff(const double *A, const double *B, int n) {
    double s = 0.0;
    for (int i = 0; i < n * n; i++) { double d = A[i] - B[i]; s += d * d; }
    return sqrt(s);
}
static double mat_frob(const double *A, int n) {
    double s = 0.0;
    for (int i = 0; i < n * n; i++) s += A[i] * A[i];
    return sqrt(s);
}

/* Exact spectral 2-norm ||A||_2 = sqrt(lambda_max(A^T A)) via Jacobi symmetric eigensolver */
static void jacobi_sym_eig(const double *S_in, double *evals, double *evecs, int n) {
    double A[256], V[256];
    memcpy(A, S_in, (size_t)n * n * sizeof(double));
    mat_eye(V, n);
    for (int iter = 0; iter < 120; iter++) {
        int p = 0, q = 1;
        double mx = 0.0;
        for (int i = 0; i < n; i++) {
            for (int j = i + 1; j < n; j++) {
                double v = fabs(A[i * n + j]);
                if (v > mx) { mx = v; p = i; q = j; }
            }
        }
        if (mx < 1e-15) break;
        double app = A[p * n + p], aqq = A[q * n + q], apq = A[p * n + q];
        double tau = (aqq - app) / (2.0 * apq);
        double t = (tau >= 0.0) ? (1.0 / (tau + sqrt(1.0 + tau * tau)))
                                : (-1.0 / (-tau + sqrt(1.0 + tau * tau)));
        double c = 1.0 / sqrt(1.0 + t * t);
        double s = t * c;
        for (int k = 0; k < n; k++) {
            if (k != p && k != q) {
                double akp = A[k * n + p], akq = A[k * n + q];
                A[k * n + p] = A[p * n + k] = c * akp - s * akq;
                A[k * n + q] = A[q * n + k] = s * akp + c * akq;
            }
        }
        A[p * n + p] = c * c * app - 2.0 * s * c * apq + s * s * aqq;
        A[q * n + q] = s * s * app + 2.0 * s * c * apq + c * c * aqq;
        A[p * n + q] = A[q * n + p] = 0.0;
        for (int k = 0; k < n; k++) {
            double vkp = V[k * n + p], vkq = V[k * n + q];
            V[k * n + p] = c * vkp - s * vkq;
            V[k * n + q] = s * vkp + c * vkq;
        }
    }
    for (int i = 0; i < n; i++) evals[i] = A[i * n + i];
    if (evecs) memcpy(evecs, V, (size_t)n * n * sizeof(double));
}

static double mat_op_norm2(const double *M, int n) {
    double MtM[256], ev[16];
    for (int i = 0; i < n; i++) {
        for (int j = 0; j < n; j++) {
            double s = 0.0;
            for (int k = 0; k < n; k++) s += M[k * n + i] * M[k * n + j];
            MtM[i * n + j] = s;
        }
    }
    jacobi_sym_eig(MtM, ev, NULL, n);
    double mx = 0.0;
    for (int i = 0; i < n; i++) if (ev[i] > mx) mx = ev[i];
    return sqrt(mx);
}

/* Exact FP64 matrix exponential via scaling & squaring + 24-term Taylor (<1e-15 accuracy) */
static void mat_expm(const double *A, double *E, int n) {
    double nrm = mat_frob(A, n);
    int s = 0;
    while (nrm > 0.25) { nrm *= 0.5; s++; }
    double scale = ldexp(1.0, -s);
    double As[256], term[256], sum[256];
    for (int i = 0; i < n * n; i++) As[i] = A[i] * scale;
    mat_eye(sum, n);
    mat_eye(term, n);
    for (int k = 1; k <= 24; k++) {
        mat_mul(term, As, term, n);
        double invk = 1.0 / (double)k;
        for (int i = 0; i < n * n; i++) { term[i] *= invk; sum[i] += term[i]; }
        if (mat_frob(term, n) < 1e-16) break;
    }
    for (int i = 0; i < s; i++) mat_mul(sum, sum, sum, n);
    memcpy(E, sum, (size_t)n * n * sizeof(double));
}

/* Solve real dense linear system A X = B (Gaussian elimination with partial pivoting) */
static int mat_solve_real(const double *A_in, const double *B_in, double *X_out, int n) {
    double A[256], B[256];
    memcpy(A, A_in, (size_t)n * n * sizeof(double));
    memcpy(B, B_in, (size_t)n * n * sizeof(double));
    for (int col = 0; col < n; col++) {
        int piv = col;
        double mx = fabs(A[col * n + col]);
        for (int r = col + 1; r < n; r++) {
            double v = fabs(A[r * n + col]);
            if (v > mx) { mx = v; piv = r; }
        }
        if (mx < 1e-15) return -1;
        if (piv != col) {
            for (int c = 0; c < n; c++) {
                double t = A[col * n + c]; A[col * n + c] = A[piv * n + c]; A[piv * n + c] = t;
                double u = B[col * n + c]; B[col * n + c] = B[piv * n + c]; B[piv * n + c] = u;
            }
        }
        double invd = 1.0 / A[col * n + col];
        for (int c = 0; c < n; c++) { A[col * n + c] *= invd; B[col * n + c] *= invd; }
        for (int r = 0; r < n; r++) {
            if (r == col) continue;
            double f = A[r * n + col];
            if (f == 0.0) continue;
            for (int c = 0; c < n; c++) {
                A[r * n + c] -= f * A[col * n + c];
                B[r * n + c] -= f * B[col * n + c];
            }
        }
    }
    memcpy(X_out, B, (size_t)n * n * sizeof(double));
    return 0;
}

/* Cayley transform (I - 0.5*dt*C)^(-1) (I + 0.5*dt*C) for skew-symmetric C (exact SO(n)!) */
static void mat_cayley(const double *C, double dt, double *Q, int n) {
    double L[256], R[256];
    for (int i = 0; i < n; i++) {
        for (int j = 0; j < n; j++) {
            double id = (i == j) ? 1.0 : 0.0;
            L[i * n + j] = id - 0.5 * dt * C[i * n + j];
            R[i * n + j] = id + 0.5 * dt * C[i * n + j];
        }
    }
    (void)mat_solve_real(L, R, Q, n);
}

/* Complex (zI - A)^(-1) via Gauss-Jordan with partial pivoting (for Cauchy contour M4) */
static int cmat_inv_zI_minus_A(double zr, double zi, const double *A,
                               double *inv_r, double *inv_i, int n) {
    double Mr[256], Mi[256], Br[256], Bi[256];
    for (int i = 0; i < n; i++) {
        for (int j = 0; j < n; j++) {
            Mr[i * n + j] = ((i == j) ? zr : 0.0) - A[i * n + j];
            Mi[i * n + j] = ((i == j) ? zi : 0.0);
            Br[i * n + j] = (i == j) ? 1.0 : 0.0;
            Bi[i * n + j] = 0.0;
        }
    }
    for (int col = 0; col < n; col++) {
        int piv = col;
        double mx = hypot(Mr[col * n + col], Mi[col * n + col]);
        for (int r = col + 1; r < n; r++) {
            double v = hypot(Mr[r * n + col], Mi[r * n + col]);
            if (v > mx) { mx = v; piv = r; }
        }
        if (mx < 1e-15) return -1;
        if (piv != col) {
            for (int c = 0; c < n; c++) {
                double t;
                t = Mr[col * n + c]; Mr[col * n + c] = Mr[piv * n + c]; Mr[piv * n + c] = t;
                t = Mi[col * n + c]; Mi[col * n + c] = Mi[piv * n + c]; Mi[piv * n + c] = t;
                t = Br[col * n + c]; Br[col * n + c] = Br[piv * n + c]; Br[piv * n + c] = t;
                t = Bi[col * n + c]; Bi[col * n + c] = Bi[piv * n + c]; Bi[piv * n + c] = t;
            }
        }
        double dr = Mr[col * n + col], di = Mi[col * n + col];
        double dn = dr * dr + di * di;
        double ir = dr / dn, ii = -di / dn;
        for (int c = 0; c < n; c++) {
            double xr = Mr[col * n + c], xi = Mi[col * n + c];
            Mr[col * n + c] = xr * ir - xi * ii;
            Mi[col * n + c] = xr * ii + xi * ir;
            xr = Br[col * n + c]; xi = Bi[col * n + c];
            Br[col * n + c] = xr * ir - xi * ii;
            Bi[col * n + c] = xr * ii + xi * ir;
        }
        for (int r = 0; r < n; r++) {
            if (r == col) continue;
            double fr = Mr[r * n + col], fi = Mi[r * n + col];
            if (fr == 0.0 && fi == 0.0) continue;
            for (int c = 0; c < n; c++) {
                Mr[r * n + c] -= fr * Mr[col * n + c] - fi * Mi[col * n + c];
                Mi[r * n + c] -= fr * Mi[col * n + c] + fi * Mr[col * n + c];
                Br[r * n + c] -= fr * Br[col * n + c] - fi * Bi[col * n + c];
                Bi[r * n + c] -= fr * Bi[col * n + c] + fi * Br[col * n + c];
            }
        }
    }
    memcpy(inv_r, Br, (size_t)n * n * sizeof(double));
    memcpy(inv_i, Bi, (size_t)n * n * sizeof(double));
    return 0;
}

/* ============================================================================
 * M1: C0-SEMIGROUP GENERATION, KREISS NON-NORMAL PARADOX & TROTTER-KATO SPLITTING
 * ============================================================================ */
static void run_m1(FILE *fp) {
    const int N = 8;
    double M_nn[64], M_csd[64], A_csd[64];
    mat_zero(M_nn, N);
    mat_zero(A_csd, N);
    double rho = 0.95;
    double alpha = -log(rho);
    for (int i = 0; i < N; i++) {
        M_nn[i * N + i] = rho;
        if (i + 1 < N) M_nn[i * N + (i + 1)] = 1.8; /* non-normal Jordan coupling, rho STILL 0.95! */
    }
    const double omegas[4] = {0.4, 0.9, 1.4, 1.9};
    for (int k = 0; k < N / 2; k++) {
        int i = 2 * k;
        A_csd[i * N + i] = -alpha;
        A_csd[(i + 1) * N + (i + 1)] = -alpha;
        A_csd[i * N + (i + 1)] = -omegas[k];
        A_csd[(i + 1) * N + i] = +omegas[k];
    }
    mat_expm(A_csd, M_csd, N);

    /* Lumer-Phillips logarithmic norm mu_2(A_csd) = lambda_max((A + A^T)/2) */
    double symA[64], evA[8];
    for (int i = 0; i < N; i++)
        for (int j = 0; j < N; j++)
            symA[i * N + j] = 0.5 * (A_csd[i * N + j] + A_csd[j * N + i]);
    jacobi_sym_eig(symA, evA, NULL, N);
    double mu2_csd = evA[0];
    for (int i = 1; i < N; i++) if (evA[i] > mu2_csd) mu2_csd = evA[i];

    /* Track ||M^t||_2 for t = 0..64 */
    double P_nn[64], P_csd[64];
    mat_eye(P_nn, N);
    mat_eye(P_csd, N);
    double peak_nn = 1.0, peak_csd = 1.0;
    int peak_nn_t = 0;
    double nn_norm[65], csd_norm[65], lp_bound[65];
    for (int t = 0; t <= 64; t++) {
        nn_norm[t] = mat_op_norm2(P_nn, N);
        csd_norm[t] = mat_op_norm2(P_csd, N);
        lp_bound[t] = exp(mu2_csd * (double)t);
        if (nn_norm[t] > peak_nn) { peak_nn = nn_norm[t]; peak_nn_t = t; }
        if (csd_norm[t] > peak_csd) peak_csd = csd_norm[t];
        mat_mul(P_nn, M_nn, P_nn, N);
        mat_mul(P_csd, M_csd, P_csd, N);
    }

    /* Non-commuting Lie-Trotter vs Strang vs Cayley-Strang on A = B + C (t = 1.0) */
    double B[64], C[64], Ap[64], E_exact[64];
    mat_zero(B, N); mat_zero(C, N);
    uint64_t rng = 0x1111ABCDULL;
    for (int i = 0; i < N; i++) {
        B[i * N + i] = -(0.15 + 0.08 * (double)i); /* dissipative diagonal + symmetric coupling */
        for (int j = i + 1; j < N; j++) {
            double s = 0.06 * rng_normal(&rng);
            B[i * N + j] = B[j * N + i] = s;
            double w = 0.45 * rng_normal(&rng);
            C[i * N + j] = -w;
            C[j * N + i] = +w;
        }
    }
    /* Ensure B is strictly negative-definite (dissipative) */
    double evB[8];
    jacobi_sym_eig(B, evB, NULL, N);
    double max_evB = evB[0];
    for (int i = 1; i < N; i++) if (evB[i] > max_evB) max_evB = evB[i];
    if (max_evB > -0.1) {
        for (int i = 0; i < N; i++) B[i * N + i] -= (max_evB + 0.15);
    }
    for (int i = 0; i < N * N; i++) Ap[i] = B[i] + C[i];
    mat_expm(Ap, E_exact, N);
    double exact_nrm = mat_frob(E_exact, N);

    /* Verify commutator [B, C] != 0 */
    double BC[64], CB[64];
    mat_mul(B, C, BC, N); mat_mul(C, B, CB, N);
    double comm_norm = mat_frob_diff(BC, CB, N);

    const int ns[8] = {1, 2, 4, 8, 16, 32, 64, 128};
    double err_lt[8], err_st[8], err_cs[8], cs_ortho_err = 0.0;
    for (int k = 0; k < 8; k++) {
        int steps = ns[k];
        double dt = 1.0 / (double)steps;
        double eB[64], eB2[64], eC[64], qC[64], stepM[64], acc[64];
        double dtB[64], dtB2[64], dtC[64];
        for (int i = 0; i < N * N; i++) {
            dtB[i] = dt * B[i]; dtB2[i] = 0.5 * dt * B[i]; dtC[i] = dt * C[i];
        }
        mat_expm(dtB, eB, N);
        mat_expm(dtB2, eB2, N);
        mat_expm(dtC, eC, N);
        mat_cayley(C, dt, qC, N);
        if (k == 0) {
            double qtq[64], id[64];
            mat_eye(id, N);
            for (int i = 0; i < N; i++)
                for (int j = 0; j < N; j++) {
                    double s = 0.0;
                    for (int r = 0; r < N; r++) s += qC[r * N + i] * qC[r * N + j];
                    qtq[i * N + j] = s;
                }
            cs_ortho_err = mat_frob_diff(qtq, id, N);
        }
        /* Lie-Trotter: (e^(dt B) e^(dt C))^steps */
        mat_mul(eB, eC, stepM, N);
        mat_eye(acc, N);
        for (int s = 0; s < steps; s++) mat_mul(acc, stepM, acc, N);
        err_lt[k] = mat_frob_diff(acc, E_exact, N) / exact_nrm;

        /* Strang: (e^(dt/2 B) e^(dt C) e^(dt/2 B))^steps */
        mat_mul(eB2, eC, stepM, N);
        mat_mul(stepM, eB2, stepM, N);
        mat_eye(acc, N);
        for (int s = 0; s < steps; s++) mat_mul(acc, stepM, acc, N);
        err_st[k] = mat_frob_diff(acc, E_exact, N) / exact_nrm;

        /* BCIR Cayley-Strang: (e^(dt/2 B) Cayley(dt C) e^(dt/2 B))^steps */
        mat_mul(eB2, qC, stepM, N);
        mat_mul(stepM, eB2, stepM, N);
        mat_eye(acc, N);
        for (int s = 0; s < steps; s++) mat_mul(acc, stepM, acc, N);
        err_cs[k] = mat_frob_diff(acc, E_exact, N) / exact_nrm;
    }
    double slope_lt = log2(err_lt[5] / err_lt[7]) / 2.0;
    double slope_st = log2(err_st[5] / err_st[7]) / 2.0;
    double slope_cs = log2(err_cs[5] / err_cs[7]) / 2.0;

    fprintf(stderr, "  [M1 C0-SEMIGROUP] rho=0.95: NonNormal peak ||M^t||_2 = %.2f (at t=%d) vs BCIR-CSD peak = %.4f | "
                    "Trotter slopes: LT=%.2f Strang=%.2f Cayley-Strang=%.2f\n",
            peak_nn, peak_nn_t, peak_csd, slope_lt, slope_st, slope_cs);

    fprintf(fp, "  \"M1_c0_semigroup_trotter_kato\": {\n");
    fprintf(fp, "    \"spectral_radius\": %.4f, \"lumer_phillips_mu2_csd\": %.6f,\n", rho, mu2_csd);
    fprintf(fp, "    \"non_normal_peak_op_norm\": %.4f, \"non_normal_peak_t\": %d,\n", peak_nn, peak_nn_t);
    fprintf(fp, "    \"bcir_csd_peak_op_norm\": %.6f, \"commutator_norm\": %.5f, \"cayley_ortho_err\": %.3e,\n",
            peak_csd, comm_norm, cs_ortho_err);
    fprintf(fp, "    \"trotter_order_slopes\": {\"lie_trotter\": %.3f, \"strang\": %.3f, \"cayley_strang\": %.3f},\n",
            slope_lt, slope_st, slope_cs);
    fprintf(fp, "    \"transient_curve\": [");
    const int ts[13] = {0, 1, 2, 4, 6, 8, 12, 16, 20, 28, 36, 48, 64};
    for (int i = 0; i < 13; i++) {
        int t = ts[i];
        fprintf(fp, "{\"t\": %d, \"non_normal_norm\": %.5f, \"csd_norm\": %.6f, \"lp_bound\": %.6f}%s",
                t, nn_norm[t], csd_norm[t], lp_bound[t], (i + 1 < 13) ? ", " : "");
    }
    fprintf(fp, "],\n    \"splitting_convergence\": [");
    for (int k = 0; k < 8; k++) {
        fprintf(fp, "{\"n\": %d, \"lie_trotter_rel_err\": %.4e, \"strang_rel_err\": %.4e, \"cayley_strang_rel_err\": %.4e}%s",
                ns[k], err_lt[k], err_st[k], err_cs[k], (k + 1 < 8) ? ", " : "");
    }
    fprintf(fp, "]\n  },\n");
}

/* ============================================================================
 * M2: MODIFIED FEYNMAN-KAC PDE<->SDE & NOVEL HYBRID DIVERGENCE-PATHWISE (SIFK) THEOREM
 * ============================================================================ */
static double q4_scalar(double x, double step) {
    double q = floor(x / step + 0.5);
    if (q > 7.0) q = 7.0;
    if (q < -8.0) q = -8.0;
    return q * step;
}

static void run_m2(FILE *fp) {
    /* Part A: Modified Feynman-Kac PDE vs Exact 4th-order RK Riccati Solution (d=4, T=1.0) */
    const int d_fk = 4;
    const double T_fk = 1.0, lam = 0.6, sig = 0.8, kap = 0.5, c_term = 0.4;
    const double x0[4] = {0.7, -0.5, 0.4, -0.8};
    double x0_sq = 0.0;
    for (int i = 0; i < d_fk; i++) x0_sq += x0[i] * x0[i];

    /* Exact Riccati ODE integration on [0, T_fk] with 10000 RK4 steps */
    double B_r = c_term, logA = 0.0;
    int rk_steps = 10000;
    double h = T_fk / (double)rk_steps;
    for (int s = 0; s < rk_steps; s++) {
        double k1b = kap - 2.0 * lam * B_r - sig * sig * B_r * B_r;
        double b2 = B_r + 0.5 * h * k1b;
        double k2b = kap - 2.0 * lam * b2 - sig * sig * b2 * b2;
        double b3 = B_r + 0.5 * h * k2b;
        double k3b = kap - 2.0 * lam * b3 - sig * sig * b3 * b3;
        double b4 = B_r + h * k3b;
        double k4b = kap - 2.0 * lam * b4 - sig * sig * b4 * b4;
        double k1a = -0.5 * (double)d_fk * sig * sig * B_r;
        double k2a = -0.5 * (double)d_fk * sig * sig * b2;
        double k3a = -0.5 * (double)d_fk * sig * sig * b3;
        double k4a = -0.5 * (double)d_fk * sig * sig * b4;
        B_r  += (h / 6.0) * (k1b + 2.0 * k2b + 2.0 * k3b + k4b);
        logA += (h / 6.0) * (k1a + 2.0 * k2a + 2.0 * k3a + k4a);
    }
    double u_exact = exp(logA - 0.5 * B_r * x0_sq);

    /* Exact OU transition step for SDE (dt = 1/128, antithetic pairing) */
    const int n_steps = 128;
    const double dt = T_fk / (double)n_steps;
    const double decay = exp(-lam * dt);
    const double ou_std = sig * sqrt((1.0 - exp(-2.0 * lam * dt)) / (2.0 * lam));
    const int fk_ns[4] = {1024, 4096, 16384, 65536};
    double fk_est[4], fk_err[4];
    uint64_t rng = 0x2222FECAULL;
    for (int ni = 0; ni < 4; ni++) {
        int pairs = fk_ns[ni] / 2;
        double acc = 0.0;
        for (int p = 0; p < pairs; p++) {
            double xp[4], xm[4];
            memcpy(xp, x0, sizeof(xp));
            memcpy(xm, x0, sizeof(xm));
            double int_p = 0.0, int_m = 0.0;
            for (int s = 0; s < n_steps; s++) {
                double sqp = 0.0, sqm = 0.0;
                for (int i = 0; i < d_fk; i++) { sqp += xp[i] * xp[i]; sqm += xm[i] * xm[i]; }
                int_p += 0.25 * kap * sqp * dt;
                int_m += 0.25 * kap * sqm * dt;
                for (int i = 0; i < d_fk; i++) {
                    double z = rng_normal(&rng);
                    xp[i] = decay * xp[i] + ou_std * z;
                    xm[i] = decay * xm[i] - ou_std * z;
                }
                sqp = 0.0; sqm = 0.0;
                for (int i = 0; i < d_fk; i++) { sqp += xp[i] * xp[i]; sqm += xm[i] * xm[i]; }
                int_p += 0.25 * kap * sqp * dt;
                int_m += 0.25 * kap * sqm * dt;
            }
            double sqp = 0.0, sqm = 0.0;
            for (int i = 0; i < d_fk; i++) { sqp += xp[i] * xp[i]; sqm += xm[i] * xm[i]; }
            acc += 0.5 * (exp(-0.5 * c_term * sqp - int_p) + exp(-0.5 * c_term * sqm - int_m));
        }
        fk_est[ni] = acc / (double)pairs;
        fk_err[ni] = fabs(fk_est[ni] - u_exact);
    }

    /* Part B: NOVEL Hybrid Divergence-Pathwise (SIFK = Stein + BEL) Gradient Theorem on INT4 Loss!
     * Non-differentiable objective: g(theta) = 0.5 * ||Q4(A * theta) - y_star||^2 (dim D=32)
     * Smooth control variate:       g_sm(theta) = 0.5 * ||A * theta - y_star||^2
     * Compare: STE (biased!), Pure Antithetic BEL (unbiased, high var), SIFK (unbiased, ultra-low var!) */
    const int D = 32, M_out = 32;
    double A[32 * 32], y_star[32], th0[32];
    for (int i = 0; i < M_out * D; i++) A[i] = rng_normal(&rng) / sqrt((double)D);
    for (int i = 0; i < D; i++) th0[i] = 0.5 * rng_normal(&rng);
    for (int i = 0; i < M_out; i++) {
        double s = 0.0;
        for (int j = 0; j < D; j++) s += A[i * D + j] * (th0[j] + 0.4 * rng_normal(&rng));
        y_star[i] = s;
    }
    const double q_step = 0.14;
    const double sigma = 0.08;

    /* 1. Ultra-high-precision ground truth gradient of smoothed E[g(th + sigma*xi)] via 400K antithetic SIFK samples */
    double g_true[32];
    memset(g_true, 0, sizeof(g_true));
    const int N_TRUTH = 250000;
    for (int s = 0; s < N_TRUTH; s++) {
        double xi[32], tp[32], tm[32], rp[32], rm[32], qp[32], qm[32];
        for (int j = 0; j < D; j++) {
            xi[j] = rng_normal(&rng);
            tp[j] = th0[j] + sigma * xi[j];
            tm[j] = th0[j] - sigma * xi[j];
        }
        double gq_p = 0.0, gq_m = 0.0, gs_p = 0.0, gs_m = 0.0;
        for (int i = 0; i < M_out; i++) {
            double vp = 0.0, vm = 0.0;
            for (int j = 0; j < D; j++) { vp += A[i * D + j] * tp[j]; vm += A[i * D + j] * tm[j]; }
            rp[i] = vp - y_star[i]; rm[i] = vm - y_star[i];
            qp[i] = q4_scalar(vp, q_step) - y_star[i];
            qm[i] = q4_scalar(vm, q_step) - y_star[i];
            gs_p += 0.5 * rp[i] * rp[i]; gs_m += 0.5 * rm[i] * rm[i];
            gq_p += 0.5 * qp[i] * qp[i]; gq_m += 0.5 * qm[i] * qm[i];
        }
        double d_diff = ((gq_p - gs_p) - (gq_m - gs_m)) / (2.0 * sigma);
        for (int j = 0; j < D; j++) {
            double g_sm = 0.0;
            for (int i = 0; i < M_out; i++) g_sm += A[i * D + j] * 0.5 * (rp[i] + rm[i]);
            g_true[j] += g_sm + d_diff * xi[j];
        }
    }
    double g_true_nrm = 0.0;
    for (int j = 0; j < D; j++) { g_true[j] /= (double)N_TRUTH; g_true_nrm += g_true[j] * g_true[j]; }
    g_true_nrm = sqrt(g_true_nrm);

    /* 2. Measure exact Bias & Single-Sample Variance over 32,768 independent trials for STE, BEL, SIFK */
    const int N_TRIALS = 32768;
    double mean_ste[32], mean_bel[32], mean_sifk[32];
    double sq_ste[32], sq_bel[32], sq_sifk[32];
    memset(mean_ste, 0, sizeof(mean_ste)); memset(sq_ste, 0, sizeof(sq_ste));
    memset(mean_bel, 0, sizeof(mean_bel)); memset(sq_bel, 0, sizeof(sq_bel));
    memset(mean_sifk, 0, sizeof(mean_sifk)); memset(sq_sifk, 0, sizeof(sq_sifk));

    for (int s = 0; s < N_TRIALS; s++) {
        double xi[32], tp[32], tm[32], rp[32], rm[32], qp[32], qm[32];
        for (int j = 0; j < D; j++) {
            xi[j] = rng_normal(&rng);
            tp[j] = th0[j] + sigma * xi[j];
            tm[j] = th0[j] - sigma * xi[j];
        }
        double gq_p = 0.0, gq_m = 0.0, gs_p = 0.0, gs_m = 0.0;
        for (int i = 0; i < M_out; i++) {
            double vp = 0.0, vm = 0.0;
            for (int j = 0; j < D; j++) { vp += A[i * D + j] * tp[j]; vm += A[i * D + j] * tm[j]; }
            rp[i] = vp - y_star[i]; rm[i] = vm - y_star[i];
            qp[i] = q4_scalar(vp, q_step) - y_star[i];
            qm[i] = q4_scalar(vm, q_step) - y_star[i];
            gs_p += 0.5 * rp[i] * rp[i]; gs_m += 0.5 * rm[i] * rm[i];
            gq_p += 0.5 * qp[i] * qp[i]; gq_m += 0.5 * qm[i] * qm[i];
        }
        double bel_c  = (gq_p - gq_m) / (2.0 * sigma);
        double sifk_c = ((gq_p - gs_p) - (gq_m - gs_m)) / (2.0 * sigma);
        for (int j = 0; j < D; j++) {
            double v_ste = 0.0, g_sm = 0.0;
            for (int i = 0; i < M_out; i++) {
                v_ste += A[i * D + j] * 0.5 * (qp[i] + qm[i]);
                g_sm  += A[i * D + j] * 0.5 * (rp[i] + rm[i]);
            }
            double v_bel  = bel_c * xi[j];
            double v_sifk = g_sm + sifk_c * xi[j];
            mean_ste[j]  += v_ste;  sq_ste[j]  += v_ste * v_ste;
            mean_bel[j]  += v_bel;  sq_bel[j]  += v_bel * v_bel;
            mean_sifk[j] += v_sifk; sq_sifk[j] += v_sifk * v_sifk;
        }
    }
    double bias_ste = 0.0, bias_bel = 0.0, bias_sifk = 0.0;
    double var_ste = 0.0, var_bel = 0.0, var_sifk = 0.0;
    for (int j = 0; j < D; j++) {
        double ms = mean_ste[j] / N_TRIALS, mb = mean_bel[j] / N_TRIALS, mf = mean_sifk[j] / N_TRIALS;
        bias_ste  += (ms - g_true[j]) * (ms - g_true[j]);
        bias_bel  += (mb - g_true[j]) * (mb - g_true[j]);
        bias_sifk += (mf - g_true[j]) * (mf - g_true[j]);
        var_ste   += (sq_ste[j] / N_TRIALS)  - ms * ms;
        var_bel   += (sq_bel[j] / N_TRIALS)  - mb * mb;
        var_sifk  += (sq_sifk[j] / N_TRIALS) - mf * mf;
    }
    double rel_bias_ste  = sqrt(bias_ste)  / g_true_nrm;
    double rel_bias_bel  = sqrt(bias_bel)  / g_true_nrm;
    double rel_bias_sifk = sqrt(bias_sifk) / g_true_nrm;
    double var_reduction = var_bel / (var_sifk + 1e-30);

    /* 3. Live 300-step INT4 QAT Optimization: STE vs Pure BEL vs SIFK (matched 4 antithetic samples/step) */
    double w_ste[32], w_bel[32], w_sifk[32];
    memcpy(w_ste, th0, sizeof(w_ste));
    memcpy(w_bel, th0, sizeof(w_bel));
    memcpy(w_sifk, th0, sizeof(w_sifk));
    const int QAT_STEPS = 300;
    const double qat_lr = 0.08;
    double qat_ste_loss = 0.0, qat_bel_loss = 0.0, qat_sifk_loss = 0.0;
    for (int step = 0; step < QAT_STEPS; step++) {
        double gs_ste[32], gs_bel[32], gs_sifk[32];
        memset(gs_ste, 0, sizeof(gs_ste));
        memset(gs_bel, 0, sizeof(gs_bel));
        memset(gs_sifk, 0, sizeof(gs_sifk));
        for (int k = 0; k < 4; k++) {
            double xi[32];
            for (int j = 0; j < D; j++) xi[j] = rng_normal(&rng);
            for (int i = 0; i < M_out; i++) {
                double vp = 0.0;
                for (int j = 0; j < D; j++) vp += A[i * D + j] * w_ste[j];
                double qerr = q4_scalar(vp, q_step) - y_star[i];
                for (int j = 0; j < D; j++) gs_ste[j] += 0.25 * A[i * D + j] * qerr;
            }
            double bp = 0.0, bm = 0.0;
            for (int i = 0; i < M_out; i++) {
                double vp = 0.0, vm = 0.0;
                for (int j = 0; j < D; j++) {
                    vp += A[i * D + j] * (w_bel[j] + sigma * xi[j]);
                    vm += A[i * D + j] * (w_bel[j] - sigma * xi[j]);
                }
                double ep = q4_scalar(vp, q_step) - y_star[i];
                double em = q4_scalar(vm, q_step) - y_star[i];
                bp += 0.5 * ep * ep; bm += 0.5 * em * em;
            }
            double bc = (bp - bm) / (2.0 * sigma);
            for (int j = 0; j < D; j++) gs_bel[j] += 0.25 * bc * xi[j];

            double sp = 0.0, sm = 0.0, qp = 0.0, qm = 0.0, rp[32], rm[32];
            for (int i = 0; i < M_out; i++) {
                double vp = 0.0, vm = 0.0;
                for (int j = 0; j < D; j++) {
                    vp += A[i * D + j] * (w_sifk[j] + sigma * xi[j]);
                    vm += A[i * D + j] * (w_sifk[j] - sigma * xi[j]);
                }
                rp[i] = vp - y_star[i]; rm[i] = vm - y_star[i];
                double ep = q4_scalar(vp, q_step) - y_star[i];
                double em = q4_scalar(vm, q_step) - y_star[i];
                sp += 0.5 * rp[i] * rp[i]; sm += 0.5 * rm[i] * rm[i];
                qp += 0.5 * ep * ep;       qm += 0.5 * em * em;
            }
            double sc = ((qp - sp) - (qm - sm)) / (2.0 * sigma);
            for (int j = 0; j < D; j++) {
                double gsm = 0.0;
                for (int i = 0; i < M_out; i++) gsm += A[i * D + j] * 0.5 * (rp[i] + rm[i]);
                gs_sifk[j] += 0.25 * (gsm + sc * xi[j]);
            }
        }
        for (int j = 0; j < D; j++) {
            w_ste[j]  -= qat_lr * gs_ste[j];
            w_bel[j]  -= (qat_lr * 0.15) * gs_bel[j];
            w_sifk[j] -= qat_lr * gs_sifk[j];
        }
    }
    for (int i = 0; i < M_out; i++) {
        double vs = 0.0, vb = 0.0, vf = 0.0;
        for (int j = 0; j < D; j++) {
            vs += A[i * D + j] * w_ste[j];
            vb += A[i * D + j] * w_bel[j];
            vf += A[i * D + j] * w_sifk[j];
        }
        double es = q4_scalar(vs, q_step) - y_star[i];
        double eb = q4_scalar(vb, q_step) - y_star[i];
        double ef = q4_scalar(vf, q_step) - y_star[i];
        qat_ste_loss  += 0.5 * es * es;
        qat_bel_loss  += 0.5 * eb * eb;
        qat_sifk_loss += 0.5 * ef * ef;
    }

    fprintf(stderr, "  [M2 FK + SIFK   ] FK_64K err=%.3e | SIFK var_reduction=%.1fx vs BEL | "
                    "RelBias: STE=%.4f BEL=%.4f SIFK=%.4f | Q4 Loss: STE=%.4f BEL=%.4f SIFK=%.4f\n",
            fk_err[3], var_reduction, rel_bias_ste, rel_bias_bel, rel_bias_sifk,
            qat_ste_loss, qat_bel_loss, qat_sifk_loss);

    fprintf(fp, "  \"M2_feynman_kac_and_sifk_theorem\": {\n");
    fprintf(fp, "    \"feynman_kac_riccati_exact\": %.8f,\n", u_exact);
    fprintf(fp, "    \"feynman_kac_mc\": [");
    for (int i = 0; i < 4; i++) {
        fprintf(fp, "{\"N\": %d, \"estimate\": %.8f, \"abs_err\": %.4e}%s",
                fk_ns[i], fk_est[i], fk_err[i], (i + 1 < 4) ? ", " : "");
    }
    fprintf(fp, "],\n    \"sifk_int4_gradient_theorem\": {\n");
    fprintf(fp, "      \"dim\": %d, \"q_step\": %.3f, \"sigma\": %.3f, \"trials\": %d,\n", D, q_step, sigma, N_TRIALS);
    fprintf(fp, "      \"rel_bias\": {\"STE\": %.5f, \"BEL_FK\": %.5f, \"SIFK_Hybrid\": %.5f},\n",
            rel_bias_ste, rel_bias_bel, rel_bias_sifk);
    fprintf(fp, "      \"trace_variance\": {\"STE\": %.5f, \"BEL_FK\": %.5f, \"SIFK_Hybrid\": %.5f},\n",
            var_ste, var_bel, var_sifk);
    fprintf(fp, "      \"sifk_vs_bel_variance_reduction_x\": %.2f,\n", var_reduction);
    fprintf(fp, "      \"qat_300step_final_int4_loss\": {\"STE\": %.5f, \"BEL_FK\": %.5f, \"SIFK_Hybrid\": %.5f}\n",
            qat_ste_loss, qat_bel_loss, qat_sifk_loss);
    fprintf(fp, "    }\n  },\n");
}

/* ============================================================================
 * M3: KALMAN-BSDE ADJOINT FILTER UNDER HETEROSCEDASTIC MARTINGALE NOISE
 * ============================================================================ */
static void run_m3(FILE *fp) {
    const int D = 64, STEPS = 400;
    double eig[64], sig_noise[64], w_star[64];
    uint64_t rng = 0x3333B5DEULL;
    for (int i = 0; i < D; i++) {
        eig[i] = pow(100.0, (double)i / (double)(D - 1)) * 0.1;
        sig_noise[i] = (i < D / 2) ? 0.03 : 3.0;
        w_star[i] = rng_normal(&rng);
    }
    double w_sgd[64], v_sgd[64];
    double w_adam[64], m1_a[64], m2_a[64];
    double w_bsde[64], y_b[64], p_b[64], r_b[64], m2_b[64];
    memset(w_sgd, 0, sizeof(w_sgd)); memset(v_sgd, 0, sizeof(v_sgd));
    memset(w_adam, 0, sizeof(w_adam)); memset(m1_a, 0, sizeof(m1_a)); memset(m2_a, 0, sizeof(m2_a));
    memset(w_bsde, 0, sizeof(w_bsde)); memset(y_b, 0, sizeof(y_b)); memset(p_b, 0, sizeof(p_b));
    memset(r_b, 0, sizeof(r_b)); memset(m2_b, 0, sizeof(m2_b));

    double K_clean_sum = 0.0, K_noisy_sum = 0.0;
    double curve_sgd[21], curve_adam[21], curve_bsde[21];
    int c_steps[21], nc = 0;

    for (int st = 0; st <= STEPS; st++) {
        if (st % 20 == 0 && nc < 21) {
            double ls = 0.0, la = 0.0, lb = 0.0;
            for (int i = 0; i < D; i++) {
                double ds = w_sgd[i] - w_star[i], da = w_adam[i] - w_star[i], db = w_bsde[i] - w_star[i];
                ls += 0.5 * eig[i] * ds * ds;
                la += 0.5 * eig[i] * da * da;
                lb += 0.5 * eig[i] * db * db;
            }
            c_steps[nc] = st; curve_sgd[nc] = ls; curve_adam[nc] = la; curve_bsde[nc] = lb; nc++;
        }
        if (st == STEPS) break;
        double b1 = 0.9, b2 = 0.95, br = 0.95, lr = 0.05;
        double ib1 = 1.0 / (1.0 - pow(b1, (double)(st + 1)));
        double ib2 = 1.0 / (1.0 - pow(b2, (double)(st + 1)));
        double ibr = 1.0 / (1.0 - pow(br, (double)(st + 1)));
        for (int i = 0; i < D; i++) {
            double z1 = sig_noise[i] * rng_normal(&rng);
            double z2 = sig_noise[i] * rng_normal(&rng);
            double zbar = 0.5 * (z1 + z2);

            /* 1. SGD + Momentum (fixed beta=0.9) */
            double gs = eig[i] * (w_sgd[i] - w_star[i]) + zbar;
            v_sgd[i] = 0.9 * v_sgd[i] + 0.1 * gs;
            w_sgd[i] -= 0.03 * v_sgd[i];

            /* 2. AdamW (fixed beta1=0.9, beta2=0.95) */
            double ga = eig[i] * (w_adam[i] - w_star[i]) + zbar;
            m1_a[i] = b1 * m1_a[i] + (1.0 - b1) * ga;
            m2_a[i] = b2 * m2_a[i] + (1.0 - b2) * ga * ga;
            w_adam[i] -= lr * (m1_a[i] * ib1) / (sqrt(m2_a[i] * ib2) + 1e-8);

            /* 3. Kalman-BSDE Adjoint Filter (EMA R_t + denoised signal Q_t = q * Y^2) */
            double g1 = eig[i] * (w_bsde[i] - w_star[i]) + z1;
            double g2 = eig[i] * (w_bsde[i] - w_star[i]) + z2;
            double gb = 0.5 * (g1 + g2);
            double diff = 0.5 * (g1 - g2);
            double z_var = diff * diff;
            m2_b[i] = b2 * m2_b[i] + (1.0 - b2) * gb * gb;
            double vhat = m2_b[i] * ib2;
            r_b[i] = br * r_b[i] + (1.0 - br) * z_var;
            double rhat = r_b[i] * ibr + 1e-12;
            double sig_pow = y_b[i] * y_b[i] + 1e-12;
            double p_pred = (st == 0) ? rhat : (p_b[i] + 0.05 * sig_pow);
            double K = p_pred / (p_pred + rhat);
            if (K < 0.02) K = 0.02;
            if (K > 0.90) K = 0.90;
            y_b[i] = (st == 0) ? gb : ((1.0 - K) * y_b[i] + K * gb);
            p_b[i] = (1.0 - K) * p_pred;
            w_bsde[i] -= lr * y_b[i] / (sqrt(vhat) + 1e-8);
            if (st >= 40) {
                if (i < D / 2) K_clean_sum += K;
                else K_noisy_sum += K;
            }
        }
    }
    double K_clean = K_clean_sum / (double)(360 * (D / 2));
    double K_noisy = K_noisy_sum / (double)(360 * (D / 2));

    fprintf(stderr, "  [M3 KALMAN-BSDE ] Final loss: SGD=%.4f AdamW=%.4f BSDE=%.4f | Auto-Gain K_clean=%.3f vs K_noisy=%.3f (%.1fx)\n",
            curve_sgd[nc - 1], curve_adam[nc - 1], curve_bsde[nc - 1], K_clean, K_noisy, K_clean / (K_noisy + 1e-12));

    fprintf(fp, "  \"M3_bsde_adjoint_filter_synth\": {\n");
    fprintf(fp, "    \"dim\": %d, \"kappa\": 100.0, \"steps\": %d,\n", D, STEPS);
    fprintf(fp, "    \"final_loss\": {\"SGD_Mom\": %.6f, \"AdamW\": %.6f, \"Kalman_BSDE\": %.6f},\n",
            curve_sgd[nc - 1], curve_adam[nc - 1], curve_bsde[nc - 1]);
    fprintf(fp, "    \"auto_kalman_gain\": {\"clean_coords\": %.5f, \"noisy_coords\": %.5f, \"ratio\": %.2f},\n",
            K_clean, K_noisy, K_clean / (K_noisy + 1e-12));
    fprintf(fp, "    \"curve\": [");
    for (int i = 0; i < nc; i++) {
        fprintf(fp, "{\"step\": %d, \"sgd\": %.5f, \"adamw\": %.5f, \"bsde\": %.5f}%s",
                c_steps[i], curve_sgd[i], curve_adam[i], curve_bsde[i], (i + 1 < nc) ? ", " : "");
    }
    fprintf(fp, "]\n  },\n");
}

/* ============================================================================
 * M4: CAUCHY'S INTEGRAL FORMULA CONTOUR QUADRATURE & NACHBIN'S THEOREM
 * ============================================================================ */
static void run_m4(FILE *fp) {
    /* Part A: Cauchy Contour Quadrature for f(A) = A^(-1/2) and exp(-0.5*A) on 8x8 SPD matrix
     * Demonstrates BOTH:
     *   (1) Naive circular contour in z-plane (trapped near branch cut z=0, slow ratio 0.949^M!)
     *   (2) Conformal w=sqrt(z) elliptical contour A^(-1/2) = (1/(pi*i)) oint (w^2 I - A)^(-1) dw
     *       and wide entire contour for exp(-0.5*A) -> geometric O(e^{-cM}) convergence to <1e-12! */
    const int N = 8;
    double Q[64], ev[8], A[64], inv_sqrt_exact[64], exp_exact[64];
    double S[64];
    uint64_t rng = 0x4444C4C4ULL;
    for (int i = 0; i < N; i++) {
        for (int j = i; j < N; j++) {
            double v = rng_normal(&rng);
            S[i * N + j] = S[j * N + i] = v;
        }
    }
    jacobi_sym_eig(S, ev, Q, N);
    const double spec[8] = {0.25, 0.45, 0.75, 1.15, 1.70, 2.35, 3.10, 4.00};
    mat_zero(A, N); mat_zero(inv_sqrt_exact, N); mat_zero(exp_exact, N);
    for (int i = 0; i < N; i++) {
        for (int j = 0; j < N; j++) {
            double sa = 0.0, si = 0.0, se = 0.0;
            for (int k = 0; k < N; k++) {
                double qik_qjk = Q[i * N + k] * Q[j * N + k];
                sa += spec[k] * qik_qjk;
                si += (1.0 / sqrt(spec[k])) * qik_qjk;
                se += exp(-0.5 * spec[k]) * qik_qjk;
            }
            A[i * N + j] = sa;
            inv_sqrt_exact[i * N + j] = si;
            exp_exact[i * N + j] = se;
        }
    }
    double nrm_isq = mat_frob(inv_sqrt_exact, N);
    double nrm_exp = mat_frob(exp_exact, N);

    const int Ms[7] = {4, 8, 12, 16, 24, 32, 48};
    double err_isq_naive[7], err_isq_conf[7], err_exp[7];
    for (int mi = 0; mi < 7; mi++) {
        int M = Ms[mi];
        double acc_naive[64], acc_conf[64], acc_exp[64];
        mat_zero(acc_naive, N); mat_zero(acc_conf, N); mat_zero(acc_exp, N);
        for (int m = 0; m < M; m++) {
            double th = (2.0 * M_PI * (double)m) / (double)M;
            double cth = cos(th), sth = sin(th);

            /* (1) Naive z-circle c=2.125, R=1.975 (pole ratio 0.9494!) */
            {
                double er = 1.975 * cth, ei = 1.975 * sth;
                double zr = 2.125 + er, zi = ei;
                double rr[64], ri[64];
                (void)cmat_inv_zI_minus_A(zr, zi, A, rr, ri, N);
                double r_z = hypot(zr, zi), phi = atan2(zi, zr);
                double fm = 1.0 / sqrt(r_z);
                double fr = fm * cos(-0.5 * phi), fi = fm * sin(-0.5 * phi);
                double wr = (er * fr - ei * fi) / (double)M;
                double wi = (er * fi + ei * fr) / (double)M;
                for (int k = 0; k < N * N; k++) acc_naive[k] += wr * rr[k] - wi * ri[k];
            }
            /* (2) Conformal w=sqrt(z) ellipse enclosing sqrt(spec)=[0.5, 2.0]:
             *     w(th) = 1.25 + 1.05*cos(th) + i*0.65*sin(th), dw/dth = -1.05*sin(th) + i*0.65*cos(th)
             *     A^(-1/2) = (1/(pi*i)) oint (w^2 I - A)^(-1) dw = (2/M) sum (dw/dth / i) (w^2 I - A)^(-1) */
            {
                double wr_w = 1.25 + 1.05 * cth, wi_w = 0.65 * sth;
                double z2r = wr_w * wr_w - wi_w * wi_w;
                double z2i = 2.0 * wr_w * wi_w;
                double rr[64], ri[64];
                (void)cmat_inv_zI_minus_A(z2r, z2i, A, rr, ri, N);
                /* (dw/dth) / (pi * i) * (2*pi / M) = (2/M) * (0.65*cos(th) + i*1.05*sin(th)) */
                double coef_r = (2.0 / (double)M) * (0.65 * cth);
                double coef_i = (2.0 / (double)M) * (1.05 * sth);
                for (int k = 0; k < N * N; k++) acc_conf[k] += coef_r * rr[k] - coef_i * ri[k];
            }
            /* (3) Wide circle for entire exp(-0.5*A): c=2.125, R=3.5 (pole ratio 0.536!) */
            {
                double er = 3.5 * cth, ei = 3.5 * sth;
                double zr = 2.125 + er, zi = ei;
                double rr[64], ri[64];
                (void)cmat_inv_zI_minus_A(zr, zi, A, rr, ri, N);
                double fm = exp(-0.5 * zr);
                double fr = fm * cos(-0.5 * zi), fi = fm * sin(-0.5 * zi);
                double wr = (er * fr - ei * fi) / (double)M;
                double wi = (er * fi + ei * fr) / (double)M;
                for (int k = 0; k < N * N; k++) acc_exp[k] += wr * rr[k] - wi * ri[k];
            }
        }
        err_isq_naive[mi] = mat_frob_diff(acc_naive, inv_sqrt_exact, N) / nrm_isq;
        err_isq_conf[mi]  = mat_frob_diff(acc_conf,  inv_sqrt_exact, N) / nrm_isq;
        err_exp[mi]       = mat_frob_diff(acc_exp,   exp_exact,      N) / nrm_exp;
    }

    /* Part B: Nachbin's Theorem (Exponential-Type Growth Verifier via Cauchy Contour Taylor Coefficients) */
    const int M_c = 64;
    const double R_c = 1.5;
    const char *fn_names[4] = {"BCIR_CSD_exp", "Cosine_oscillator", "Unstable_exp_2.5", "Meromorphic_pole_R2"};
    const double tau_true[4] = {hypot(0.15, 0.80), 1.50, 2.50, -1.0};
    double tau_est[4], max_env_ratio[4], pole_rad_est[4];

    for (int fi = 0; fi < 4; fi++) {
        double c_mag[17];
        for (int n = 0; n <= 16; n++) {
            double sr = 0.0, si = 0.0;
            for (int m = 0; m < M_c; m++) {
                double th = (2.0 * M_PI * (double)m) / (double)M_c;
                double zr = R_c * cos(th), zi = R_c * sin(th);
                double fr = 0.0, fi_v = 0.0;
                if (fi == 0) {
                    double ar = -0.15 * zr - 0.80 * zi;
                    double ai = -0.15 * zi + 0.80 * zr;
                    double em = exp(ar);
                    fr = em * cos(ai); fi_v = em * sin(ai);
                } else if (fi == 1) {
                    double e1 = exp(-1.5 * zi), e2 = exp(1.5 * zi);
                    fr   = 0.5 * (e1 + e2) * cos(1.5 * zr);
                    fi_v = 0.5 * (e1 - e2) * sin(1.5 * zr);
                } else if (fi == 2) {
                    double em = exp(2.5 * zr);
                    fr = em * cos(2.5 * zi); fi_v = em * sin(2.5 * zi);
                } else {
                    double dr = 1.0 - 0.5 * zr, di = -0.5 * zi;
                    double dn = dr * dr + di * di;
                    fr = dr / dn; fi_v = -di / dn;
                }
                double cn = cos(-(double)n * th), sn = sin(-(double)n * th);
                sr += (fr * cn - fi_v * sn);
                si += (fr * sn + fi_v * cn);
            }
            c_mag[n] = hypot(sr, si) / ((double)M_c * pow(R_c, (double)n));
        }
        double best_tau = 0.0;
        double log_fact = 0.0;
        for (int n = 1; n <= 14; n++) {
            log_fact += log((double)n);
            if (n >= 10 && c_mag[n] > 1e-14) {
                double est = exp((log_fact + log(c_mag[n])) / (double)n);
                if (est > best_tau) best_tau = est;
            }
        }
        tau_est[fi] = best_tau;
        pole_rad_est[fi] = (c_mag[14] > 1e-15) ? pow(c_mag[14], -1.0 / 14.0) : 1e9;
        double mx_rat = 0.0;
        if (fi < 3) {
            for (int m = 0; m < 64; m++) {
                double th = (2.0 * M_PI * (double)m) / 64.0;
                double zr = 3.0 * cos(th), zi = 3.0 * sin(th), mag = 0.0;
                if (fi == 0) mag = exp(-0.15 * zr - 0.80 * zi);
                else if (fi == 1) {
                    double e1 = exp(-1.5 * zi), e2 = exp(1.5 * zi);
                    mag = hypot(0.5 * (e1 + e2) * cos(1.5 * zr), 0.5 * (e1 - e2) * sin(1.5 * zr));
                } else mag = exp(2.5 * zr);
                double rat = mag / exp(tau_est[fi] * 3.0);
                if (rat > mx_rat) mx_rat = rat;
            }
        } else {
            mx_rat = -1.0;
        }
        max_env_ratio[fi] = mx_rat;
    }

    fprintf(stderr, "  [M4 CAUCHY+NACHB] M=32 err: A^(-1/2) naive=%.2e conformal=%.2e | exp(-0.5A)=%.2e | "
                    "Nachbin tau(CSD)=%.5f (exact=%.5f), pole_R=%.4f\n",
            err_isq_naive[5], err_isq_conf[5], err_exp[5], tau_est[0], tau_true[0], pole_rad_est[3]);

    fprintf(fp, "  \"M4_cauchy_contour_and_nachbin\": {\n");
    fprintf(fp, "    \"quadrature_convergence\": [");
    for (int i = 0; i < 7; i++) {
        fprintf(fp, "{\"M\": %d, \"inv_sqrt_naive_err\": %.4e, \"inv_sqrt_conformal_err\": %.4e, \"exp_rel_err\": %.4e}%s",
                Ms[i], err_isq_naive[i], err_isq_conf[i], err_exp[i], (i + 1 < 7) ? ", " : "");
    }
    fprintf(fp, "],\n    \"nachbin_verifier\": [");
    for (int fi = 0; fi < 4; fi++) {
        fprintf(fp, "{\"fn\": \"%s\", \"tau_exact\": %.5f, \"tau_estimated\": %.5f, "
                    "\"pole_radius_est\": %.4f, \"max_envelope_ratio_at_r3\": %.5f}%s",
                fn_names[fi], tau_true[fi], tau_est[fi], pole_rad_est[fi],
                max_env_ratio[fi], (fi + 1 < 4) ? ", " : "");
    }
    fprintf(fp, "]\n  },\n");
}

/* ============================================================================
 * M5: REAL-TO-REAL DHT vs COMPLEX FFT vs FWHT & MODIFIED POISSON KERNEL SEMIGROUP
 * ============================================================================ */
static void fwht_radix2(float *x, uint32_t n) {
    for (uint32_t len = 1u; len < n; len <<= 1u) {
        for (uint32_t i = 0; i < n; i += (len << 1u)) {
            for (uint32_t j = 0; j < len; j++) {
                float u = x[i + j], v = x[i + j + len];
                x[i + j] = u + v;
                x[i + j + len] = u - v;
            }
        }
    }
    float inv = 1.0f / sqrtf((float)n);
    for (uint32_t i = 0; i < n; i++) x[i] *= inv;
}

static void cfft_radix2(float *re, float *im, uint32_t n) {
    for (uint32_t i = 1u, j = 0u; i < n; i++) {
        uint32_t bit = n >> 1u;
        for (; j & bit; bit >>= 1u) j ^= bit;
        j ^= bit;
        if (i < j) {
            float t = re[i]; re[i] = re[j]; re[j] = t;
            t = im[i]; im[i] = im[j]; im[j] = t;
        }
    }
    for (uint32_t len = 2u; len <= n; len <<= 1u) {
        double ang = -2.0 * M_PI / (double)len;
        float wr0 = (float)cos(ang), wi0 = (float)sin(ang);
        uint32_t half = len >> 1u;
        for (uint32_t i = 0; i < n; i += len) {
            float wr = 1.0f, wi = 0.0f;
            for (uint32_t j = 0; j < half; j++) {
                float ur = re[i + j], ui = im[i + j];
                float vr = re[i + j + half] * wr - im[i + j + half] * wi;
                float vi = re[i + j + half] * wi + im[i + j + half] * wr;
                re[i + j] = ur + vr; im[i + j] = ui + vi;
                re[i + j + half] = ur - vr; im[i + j + half] = ui - vi;
                float nwr = wr * wr0 - wi * wi0;
                wi = wr * wi0 + wi * wr0;
                wr = nwr;
            }
        }
    }
}

static inline float dot_avx2_local(const float *a, const float *b, uint32_t n) {
    __m256 s0 = _mm256_setzero_ps(), s1 = _mm256_setzero_ps();
    uint32_t i = 0;
    for (; i + 16u <= n; i += 16u) {
        s0 = _mm256_fmadd_ps(_mm256_loadu_ps(a + i), _mm256_loadu_ps(b + i), s0);
        s1 = _mm256_fmadd_ps(_mm256_loadu_ps(a + i + 8), _mm256_loadu_ps(b + i + 8), s1);
    }
    __m256 s = _mm256_add_ps(s0, s1);
    __m128 lo = _mm256_castps256_ps128(s), hi = _mm256_extractf128_ps(s, 1);
    __m128 r = _mm_add_ps(lo, hi);
    __m128 sh = _mm_movehdup_ps(r);
    r = _mm_add_ps(r, sh);
    sh = _mm_movehl_ps(sh, r);
    return _mm_cvtss_f32(_mm_add_ss(r, sh));
}

static void run_m5(FILE *fp) {
    /* 1. Haswell-EP Transform Speed: FWHT vs Real-to-Real DHT vs Complex FFT */
    const uint32_t ns[4] = {64u, 128u, 256u, 512u};
    double ns_fwht[4], ns_dht[4], ns_cfft[4];
    float buf[512], re[512], im[512];
    uint64_t rng = 0x5555D117ULL;
    for (int ni = 0; ni < 4; ni++) {
        uint32_t n = ns[ni];
        int reps = (n <= 128u) ? 40000 : 15000;
        for (uint32_t i = 0; i < n; i++) buf[i] = (float)rng_normal(&rng);
        kv_dht_radix2(buf, n); fwht_radix2(buf, n);
        double t0 = now_sec();
        for (int r = 0; r < reps; r++) fwht_radix2(buf, n);
        ns_fwht[ni] = (now_sec() - t0) * 1e9 / (double)reps;

        t0 = now_sec();
        for (int r = 0; r < reps; r++) kv_dht_radix2(buf, n);
        ns_dht[ni] = (now_sec() - t0) * 1e9 / (double)reps;

        for (uint32_t i = 0; i < n; i++) { re[i] = buf[i]; im[i] = 0.0f; }
        t0 = now_sec();
        for (int r = 0; r < reps; r++) {
            memset(im, 0, n * sizeof(float));
            cfft_radix2(re, im, n);
        }
        ns_cfft[ni] = (now_sec() - t0) * 1e9 / (double)reps;
    }

    /* 2. Exact Poisson Kernel Semigroup Identity & Real-to-Real Hartley Diagonalization (N=128, FP64) */
    const int P_N = 128;
    double r1 = 0.60, r2 = 0.75, r12 = r1 * r2;
    double p1[128], p2[128], p12[128], conv[128];
    for (int k = 0; k < P_N; k++) {
        double th = (2.0 * M_PI * (double)k) / (double)P_N;
        p1[k]  = (1.0 - r1 * r1)   / (1.0 - 2.0 * r1 * cos(th)  + r1 * r1)   / (double)P_N;
        p2[k]  = (1.0 - r2 * r2)   / (1.0 - 2.0 * r2 * cos(th)  + r2 * r2)   / (double)P_N;
        p12[k] = (1.0 - r12 * r12) / (1.0 - 2.0 * r12 * cos(th) + r12 * r12) / (double)P_N;
    }
    double semigroup_max_err = 0.0;
    for (int k = 0; k < P_N; k++) {
        double s = 0.0;
        for (int j = 0; j < P_N; j++) s += p1[j] * p2[(k - j + P_N) % P_N];
        conv[k] = s;
        double e = fabs(conv[k] - p12[k]);
        if (e > semigroup_max_err) semigroup_max_err = e;
    }
    double x_sig[128], y_conv[128], hx[128], hy[128];
    for (int k = 0; k < P_N; k++) x_sig[k] = rng_normal(&rng);
    for (int k = 0; k < P_N; k++) {
        double s = 0.0;
        for (int j = 0; j < P_N; j++) s += p1[j] * x_sig[(k - j + P_N) % P_N];
        y_conv[k] = s;
    }
    double hartley_diag_err = 0.0;
    double inv_sn = 1.0 / sqrt((double)P_N);
    for (int k = 0; k < P_N; k++) {
        double sx = 0.0, sy = 0.0;
        for (int n = 0; n < P_N; n++) {
            double ang = (2.0 * M_PI * (double)(k * n)) / (double)P_N;
            double cas = cos(ang) + sin(ang);
            sx += x_sig[n] * cas;
            sy += y_conv[n] * cas;
        }
        hx[k] = sx * inv_sn; hy[k] = sy * inv_sn;
        int f = (k <= P_N / 2) ? k : (P_N - k);
        double eig_exact = (pow(r1, (double)f) + pow(r1, (double)(P_N - f))) / (1.0 - pow(r1, (double)P_N));
        if (f == 0) eig_exact = (1.0 + pow(r1, (double)P_N)) / (1.0 - pow(r1, (double)P_N));
        double e = fabs(hy[k] - eig_exact * hx[k]);
        if (e > hartley_diag_err) hartley_diag_err = e;
    }

    /* 3. Isolated Haswell-EP Decode Scan: Zero-expf Poisson-GQA vs Online-Softmax-GQA (H=4, HKV=1, hd=64) */
    const uint32_t Ts[3] = {256u, 1024u, 4096u};
    const uint32_t hd = 64u, H = 4u;
    float *K_buf = (float *)malloc(4096u * hd * sizeof(float));
    float *V_buf = (float *)malloc(4096u * hd * sizeof(float));
    float Q_buf[4 * 64];
    for (uint32_t i = 0; i < 4096u * hd; i++) {
        K_buf[i] = (float)(rng_normal(&rng) * 0.125);
        V_buf[i] = (float)(rng_normal(&rng) * 0.125);
    }
    for (uint32_t i = 0; i < H * hd; i++) Q_buf[i] = (float)(rng_normal(&rng) * 0.125);

    double us_soft[3], us_pois[3];
    volatile float sink = 0.0f;
    for (int ti = 0; ti < 3; ti++) {
        uint32_t T = Ts[ti];
        int reps = (T == 256u) ? 4000 : ((T == 1024u) ? 1000 : 250);
        float inv_s = 1.0f / sqrtf((float)hd);

        double t0 = now_sec();
        for (int r = 0; r < reps; r++) {
            float mx[4] = {-1e30f,-1e30f,-1e30f,-1e30f}, lv[4] = {0,0,0,0}, acc[4][64];
            memset(acc, 0, sizeof(acc));
            for (uint32_t j = 0; j < T; j++) {
                const float *kj = K_buf + (size_t)j * hd;
                const float *vj = V_buf + (size_t)j * hd;
                for (uint32_t h = 0; h < H; h++) {
                    float s = dot_avx2_local(Q_buf + h * hd, kj, hd) * inv_s;
                    float mn = (s > mx[h]) ? s : mx[h];
                    float al = expf(mx[h] - mn), pw = expf(s - mn);
                    lv[h] = lv[h] * al + pw;
                    mx[h] = mn;
                    __m256 val = _mm256_set1_ps(al), vpw = _mm256_set1_ps(pw);
                    for (uint32_t c = 0; c < hd; c += 8) {
                        __m256 va = _mm256_loadu_ps(acc[h] + c);
                        __m256 vv = _mm256_loadu_ps(vj + c);
                        _mm256_storeu_ps(acc[h] + c, _mm256_fmadd_ps(vpw, vv, _mm256_mul_ps(val, va)));
                    }
                }
            }
            /* Consume every head and output channel so the compiler cannot drop
             * any of the H x hd accumulation (both timed kernels do the same). */
            {
                float tot = 0.0f;
                for (uint32_t h = 0; h < H; h++) {
                    float inv = 1.0f / lv[h];
                    for (uint32_t c = 0; c < hd; c++) tot += acc[h][c] * inv;
                }
                sink += tot;
            }
        }
        us_soft[ti] = (now_sec() - t0) * 1e6 / (double)reps;

        float ah[4] = {1.64f, 1.67f, 1.71f, 1.76f};
        float bh[4] = {1.60f, 1.64f, 1.68f, 1.74f};
        float omr2[4] = {0.04f, 0.0324f, 0.0256f, 0.0169f};
        t0 = now_sec();
        for (int r = 0; r < reps; r++) {
            float lv[4] = {0,0,0,0}, acc[4][64];
            memset(acc, 0, sizeof(acc));
            for (uint32_t j = 0; j < T; j++) {
                const float *kj = K_buf + (size_t)j * hd;
                const float *vj = V_buf + (size_t)j * hd;
                for (uint32_t h = 0; h < H; h++) {
                    float cv = dot_avx2_local(Q_buf + h * hd, kj, hd);
                    float d_ij = ah[h] - bh[h] * cv;
                    float s = omr2[h] / d_ij;
                    float s2 = s * s;
                    float u = s2 * s2;
                    lv[h] += u;
                    __m256 vu = _mm256_set1_ps(u);
                    for (uint32_t c = 0; c < hd; c += 8) {
                        _mm256_storeu_ps(acc[h] + c, _mm256_fmadd_ps(vu, _mm256_loadu_ps(vj + c), _mm256_loadu_ps(acc[h] + c)));
                    }
                }
            }
            /* Consume every head and output channel so the compiler cannot drop
             * any of the H x hd accumulation (both timed kernels do the same). */
            {
                float tot = 0.0f;
                for (uint32_t h = 0; h < H; h++) {
                    float inv = 1.0f / lv[h];
                    for (uint32_t c = 0; c < hd; c++) tot += acc[h][c] * inv;
                }
                sink += tot;
            }
        }
        us_pois[ti] = (now_sec() - t0) * 1e6 / (double)reps;
    }
    (void)sink;
    free(K_buf); free(V_buf);

    fprintf(stderr, "  [M5 DHT+POISSON ] N=256: FWHT=%.0fns DHT=%.0fns CFFT=%.0fns (DHT %.2fx vs CFFT) | "
                    "Poisson semigroup_err=%.2e hartley_diag_err=%.2e | 4K scan: Softmax=%.1fus vs Poisson=%.1fus (%.2fx)\n",
            ns_fwht[2], ns_dht[2], ns_cfft[2], ns_cfft[2] / ns_dht[2],
            semigroup_max_err, hartley_diag_err, us_soft[2], us_pois[2], us_soft[2] / us_pois[2]);

    fprintf(fp, "  \"M5_hartley_and_poisson_transforms\": {\n");
    fprintf(fp, "    \"poisson_semigroup_max_err\": %.4e,\n", semigroup_max_err);
    fprintf(fp, "    \"poisson_hartley_diag_max_err\": %.4e,\n", hartley_diag_err);
    fprintf(fp, "    \"transform_bench_ns\": [");
    for (int i = 0; i < 4; i++) {
        fprintf(fp, "{\"N\": %u, \"fwht_ns\": %.1f, \"dht_ns\": %.1f, \"cfft_ns\": %.1f, \"dht_vs_cfft_speedup\": %.3f}%s",
                ns[i], ns_fwht[i], ns_dht[i], ns_cfft[i], ns_cfft[i] / ns_dht[i], (i + 1 < 4) ? ", " : "");
    }
    fprintf(fp, "],\n    \"decode_scan_us\": [");
    for (int i = 0; i < 3; i++) {
        fprintf(fp, "{\"T\": %u, \"softmax_gqa_us\": %.2f, \"poisson_gqa_us\": %.2f, \"poisson_speedup\": %.3f}%s",
                Ts[i], us_soft[i], us_pois[i], us_soft[i] / us_pois[i], (i + 1 < 3) ? ", " : "");
    }
    fprintf(fp, "]\n  }\n");
}

int main(int argc, char **argv) {
    const char *out_path = (argc > 1) ? argv[1] : "stage0_math_foundations_m1_m5.json";
    FILE *fp = fopen(out_path, "w");
    if (!fp) { perror("fopen"); return 1; }
    fprintf(fp, "{\n");
    fprintf(fp, "  \"suite\": \"BCIR Advanced Mathematical Foundations M1..M5 (Haswell-EP C11+AVX2+FP64)\",\n");
    run_m1(fp);
    run_m2(fp);
    run_m3(fp);
    run_m4(fp);
    run_m5(fp);
    fprintf(fp, "}\n");
    fclose(fp);
    return 0;
}
