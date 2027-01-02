/* Isolated observer against the same C model definition as the trainer.
 * Hidden engine symbols and section GC leave only the exports below.
 * No direct model writes. Only the explicit public gradient view is mutable. */
#include "bcir_avx2_mixer_engine.c"
#include <float.h>
#include <fenv.h>
#include <immintrin.h>
#include <math.h>
#include <string.h>

#define EXPORT __attribute__((visibility("default")))

enum { FP32, FP16, BF16, Q8_8 };
enum { ZERO, BEFORE_BAD, AFTER_BAD, CHANGED, LOST, ABOVE, TINY, DENORMAL };
enum { MOVED, INTENDED, LOST_STEP, G_ZERO_MOVED, G_LIVE_STILL, M1_ZERO, M2_ZERO };

EXPORT unsigned fp4_mode(void) { return _mm_getcsr(); }
EXPORT int fp4_cached(const amix_model *m) { return m->dw_sq_valid; }

static float bfloat(float x) {
    uint32_t u;
    memcpy(&u, &x, sizeof(u));
    u += 0x7fffu + ((u >> 16) & 1u);
    u &= 0xffff0000u;
    memcpy(&x, &u, sizeof(u));
    return x;
}

static float quantize(int format, float x) {
    switch (format) {
    case FP16: return _cvtsh_ss(_cvtss_sh(x, _MM_FROUND_TO_NEAREST_INT | _MM_FROUND_NO_EXC));
    case BF16: return bfloat(x);
    case Q8_8: return (int)nearbyintf(x * 256.0f) / 256.0f;
    default: return x;
    }
}

/* Inputs outside the finite representable interval saturate and are counted.
 * Nonfinite inputs pass through for detection. No such value enters AdamW. */
EXPORT int fp4_round(int format, size_t n, const float *source, float *dest,
                     uint64_t *counts, double *norms) {
    static const float lo[] = {-FLT_MAX, -65504.f, -0x1.fep127f, -128.f};
    static const float hi[] = { FLT_MAX, 65504.f, 0x1.fep127f, 32767.f / 256};
    static const float least[] = {FLT_TRUE_MIN, 0x1p-24f, 0x1p-133f, 0x1p-8f};
    static const float normal[] = {FLT_MIN, 0x1p-14f, FLT_MIN, 0.f};
    if (format < FP32 || format > Q8_8 || (!dest && format != FP32)) return -1;
    if (fegetround() != FE_TONEAREST || (fp4_mode() & 0xe040u)) return -2;
    double original = 0, rounded = 0, residual = 0, largest = 0;
    for (size_t i = 0; i < n; i++) {
        float x = source[i];
        if (!isfinite(x)) {
            counts[BEFORE_BAD]++;
            counts[AFTER_BAD]++;
            if (dest) dest[i] = x;
            continue;
        }
        int overflow = x < lo[format] || x > hi[format];
        float z = x < lo[format] ? lo[format] : (x > hi[format] ? hi[format] : x);
        float y = quantize(format, z);
        if (dest) dest[i] = y;
        counts[ZERO] += x == 0;
        counts[AFTER_BAD] += !isfinite(y);
        counts[CHANGED] += x != y;
        counts[LOST] += x != 0 && y == 0;
        counts[ABOVE] += overflow;
        counts[TINY] += x != 0 && fabsf(x) < least[format];
        counts[DENORMAL] += y != 0 && fabsf(y) < normal[format];
        original += (double)x * x;
        rounded += (double)y * y;
        double diff = (double)y - x;
        residual += diff * diff;
        if (fabsf(x) > largest) largest = fabsf(x);
    }
    norms[0] = sqrt(original);
    norms[1] = sqrt(rounded);
    norms[2] = sqrt(residual);
    norms[3] = largest;
    return 0;
}

EXPORT int fp4_save(const amix_model *m, size_t n, float *out) {
    if (n != m->n_params || m->spec.use_f16c_adamw) return -1;
    memcpy(out, m->weights, n * sizeof(float));
    memcpy(out + n, m->m1_f32, n * sizeof(float));
    memcpy(out + 2*n, m->m2_f32, n * sizeof(float));
    return 0;
}

/* The reference uses scalar C fma and FP64 sqrt, independently of the AVX2
 * AdamW update. Reconstruct from the pre-step state, post-step beta powers,
 * actual gradient storage and the norm returned by the live optimizer.
 * This is a check of the existing FP64 operation order, not a real-number
 * oracle or a simulation of an all-half optimizer. */
EXPORT int fp4_audit(const amix_model *m, size_t n, const float *saved,
                     double learning_rate, double norm, uint64_t *counts, double *example) {
    if (n != m->n_params || m->spec.use_f16c_adamw || m->spec.width != 256 ||
        m->spec.mup_d_base != 128 || m->dw_sq_valid) return -1;
    const double cs = norm > 1 ? 1 / norm : 1;
    const double ib1 = 1.0 / (1.0 - m->b1_pow), ib2 = 1.0 / (1.0 - m->b2_pow);
    size_t visited = 0;
    double largest = 0;
    for (size_t t = 0; t < m->n_tensors; t++) {
        const amix_tensor_info *tensor = &m->tensors[t];
        size_t size = tensor->rows * tensor->cols;
        if (tensor->offset != visited || size % 4 != 0 || size > n - visited) return -2;
        const double lr = learning_rate * (tensor->is_layer_mat ? 0.5 : 1);
        const double fac = tensor->no_decay ? 1.0 : 1.0 - lr * 0.02;
        for (size_t i = visited; i < visited + size; i++) {
            const double w = saved[i];
            const double g = m->grads[i] * cs;
            const double a = fma(0.9, saved[n+i], (1.0 - 0.9) * g);
            const double b = fma(0.95, saved[2*n+i], (1.0 - 0.95) * (g*g));
            const double proposal = fma(-lr * ib1, a / (sqrt(b * ib2) + 1e-8), w * fac);
            if (!isfinite(proposal) || !isfinite(m->weights[i]) ||
                !isfinite(m->m1_f32[i]) || !isfinite(m->m2_f32[i])) return -3;
            if ((float)a != m->m1_f32[i] || (float)b != m->m2_f32[i]) return -4;
            if ((float)proposal != m->weights[i]) return -5;
            const int moved = w != m->weights[i];
            counts[MOVED] += moved;
            counts[INTENDED] += proposal != w;
            counts[LOST_STEP] += proposal != w && !moved;
            if (!moved && fabs(proposal - w) > largest) {
                largest = fabs(proposal - w);
                example[0] = i;
                example[1] = m->grads[i];
                example[2] = w;
                example[3] = proposal;
                example[4] = nextafterf((float)w, proposal > w ? INFINITY : -INFINITY);
            }
            counts[G_ZERO_MOVED] += g == 0 && moved;
            counts[G_LIVE_STILL] += g != 0 && !moved;
            counts[M1_ZERO] += a != 0 && m->m1_f32[i] == 0;
            counts[M2_ZERO] += b != 0 && m->m2_f32[i] == 0;
        }
        visited += size;
    }
    return visited == n ? 0 : -6;
}
