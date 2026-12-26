#include "bcir_mixer_ext.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static void fill(uint32_t *t, uint32_t *g, size_t n, uint32_t v, unsigned long long s) {
  for (size_t i = 0; i < n; ++i) { s = s * 6364136223846793005ULL + 1442695040888963407ULL; t[i] = (uint32_t)((s >> 33) % v); }
  for (size_t i = 0; i < n; ++i) g[i] = t[(i + 1) % n];
}
int main(int argc, char **argv) {
  uint32_t mix = argc > 1 ? (uint32_t)atoi(argv[1]) : 7u;
  bcir_ext_spec sp; memset(&sp, 0, sizeof sp);
  sp.vocab = 19u; sp.width = 16u; sp.heads = 2u; sp.kvheads = 1u; sp.layers = 1u; sp.ff = 24u; sp.batch = 2u; sp.time = 13u;
  sp.rope_base = 10000.0; sp.rms_eps = 1e-5; sp.swa_window = 5u; sp.delta_chunk = 4u; sp.mla_dc = 8u; sp.mla_dr = 4u;
  sp.init_policy = BCIR_INIT_MUP_V1; sp.mup_d_base = 16u; sp.seed = 42ULL; sp.threads = 1u; sp.gate_rank = 8u; sp.wedge_rank = 5u;
  sp.layer_mixer[0] = mix; sp.layer_use_rope[0] = 1u;
  bcir_prec_policy pol; bcir_prec_policy_default(&pol); pol.fp64_guard_mode = BCIR_FP64_GUARD_ALWAYS; pol.opt_kind = BCIR_OPT_FP32;
  bcir_ext_model *m = bcir_ext_create(&sp, &pol);
  size_t N = 26; uint32_t tok[26], tgt[26]; if (argc > 2) { for (size_t i = 0; i < N; ++i) { tok[i] = (uint32_t)((i * 7u + 3u + (i / 13u) * 5u) % sp.vocab); } for (size_t i = 0; i < N; ++i) tgt[i] = tok[(i + 1) % N]; } else fill(tok, tgt, N, sp.vocab, 0xA1B2C3D4ULL);
  double l0; uint64_t sup; bcir_ext_loss_backward(m, tok, tgt, sp.time, 0, &l0, &sup);
  float *W = bcir_ext_weights_ptr(m), *G = bcir_ext_grads_fp32_ptr(m);
  double epss[3] = {1e-2, 3e-3, 1e-3};
  for (size_t ti = 0; ti < bcir_ext_tensor_count(m); ++ti) {
    bcir_ext_tensor_info info; bcir_ext_tensor_info_at(m, ti, &info);
    size_t len = info.rows * info.cols; double worst[3] = {0,0,0};
    for (size_t p = 0; p < len; p += (len > 40 ? len / 40 : 1)) {
      size_t idx = info.offset + p; float o = W[idx];
      for (int e = 0; e < 3; ++e) {
        bcir_ext_eval_result a, b;
        W[idx] = (float)(o + epss[e]); bcir_ext_evaluate(m, tok, tgt, 1u, sp.time, &a);
        W[idx] = (float)(o - epss[e]); bcir_ext_evaluate(m, tok, tgt, 1u, sp.time, &b); W[idx] = o;
        double fd = (a.ce - b.ce) / (2 * epss[e]), ag = G[idx];
        double r = fabs(fd - ag) / fmax(fabs(fd), fmax(fabs(ag), 1e-3)); if (r > worst[e]) worst[e] = r;
      }
    }
    printf("%-14s eps1e-2 %.2e  eps3e-3 %.2e  eps1e-3 %.2e\n", info.name, worst[0], worst[1], worst[2]);
  }
  bcir_ext_destroy(m); return 0;
}
