/* Build against the exact historical model definition. Only these
 * read-only observations are exported. The optimizer's own dw_sq_valid
 * flag must survive inspection, which amix_grads_ptr would invalidate. */
#include "bcir_avx2_mixer_engine.c"

__attribute__((visibility("default")))
const float *phase2_gradient(const amix_model *m) {
    return m->grads;
}
__attribute__((visibility("default")))
const float *phase2_wedge_input(const amix_model *m, unsigned layer) {
    if (layer >= m->spec.layers || (layer != 0 && layer != 2 && layer != 4))
        return NULL;
    return m->acts[layer].wg;
}

/* Inspect only after backward on the registered WG11 shape. Layer zero
 * writes the last wedge scratch buffers. Nothing here changes a tensor. */
__attribute__((visibility("default")))
const float *phase2_row(const amix_model *m, unsigned key) {
    if (m->spec.wedge_rank != 22u || m->spec.width != 256u ||
        m->spec.batch != 8u || m->spec.time != 256u)
        return NULL;
    switch (key) {
        case 0: return m->acts[0].n1;
        case 1: return m->acts[0].wz;
        case 2: return m->acts[0].wv;
        case 3: return m->acts[0].wp;
        case 4: return m->dp_buf;
        case 5: return m->dc_buf;
        case 6: return m->dz_buf;
        default: return NULL;
    }
}
