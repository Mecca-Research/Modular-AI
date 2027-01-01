/* Build against the exact historical model definition. Only these two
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
