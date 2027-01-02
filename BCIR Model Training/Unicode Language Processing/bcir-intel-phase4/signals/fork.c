/* Same engine definition as the measured trainer. Restrict state copies
 * to two live instances of the same FP32 model in the same process. */
#include "bcir_avx2_mixer_engine.c"
#include "../rounding/rescue.c"
#include <string.h>

#define VISIBLE __attribute__((visibility("default")))

VISIBLE int branch_state(amix_model *dst, const amix_model *src) {
    if (!src || !dst || src == dst || src->spec.use_f16c_adamw ||
        memcmp(&src->spec,&dst->spec,sizeof(src->spec)) ||
        src->n_params != dst->n_params || src->opt_step_n != 90 ||
        dst->opt_step_n || src->n_params > SIZE_MAX/sizeof(float)) return -1;
    size_t size=src->n_params*sizeof(float);
    memcpy(dst->weights,src->weights,size);
    memcpy(dst->m1_f32,src->m1_f32,size);
    memcpy(dst->m2_f32,src->m2_f32,size);
    dst->opt_step_n=src->opt_step_n;
    dst->b1_pow=src->b1_pow;
    dst->b2_pow=src->b2_pow;
    dst->prepack_valid=0;
    return 0;
}

VISIBLE int recover(size_t n, float *g, const size_t *rows, size_t count,
                    float *carry,size_t capacity) {
    if (!g || n%8 || (count && !rows)) return -1;
    if (!count && capacity==n)
        return round_vector(FEEDBACK,n,g,g,carry);
    if (capacity/256 != count || (count && !carry)) return -2;
    size_t start=0;
    for (size_t j=0;j<count;j++) {
        size_t idx=rows[j];
        if(idx<start || idx%8 || idx>n || n-idx<256) return -3;
        if(idx>start && round_vector(FIXED,idx-start,g+start,g+start,NULL)) return -4;
        if(round_vector(FEEDBACK,256,g+idx,g+idx,carry+j*256)) return -5;
        start=idx+256;
    }
    return start<n ? round_vector(FIXED,n-start,g+start,g+start,NULL) : 0;
}
