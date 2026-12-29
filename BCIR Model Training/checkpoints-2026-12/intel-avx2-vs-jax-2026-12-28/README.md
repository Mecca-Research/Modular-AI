# Trained Checkpoints — BCIR AVX2 v2 vs. JAX 0.12.2 OpenXLA Study (2026-12-28)

Total checkpoints: **14** (`8` L1 real-text 120-step checkpoints + `6` R0 recall/WSD checkpoints, both BCIR AVX2 v2 and JAX 0.12.2 OpenXLA CPU).

Format: `AMIXCKP1` binary checkpoints loadable directly by `amix_load_checkpoint()` and `bench_track2_bcir_c`.

| File | Bytes | SHA-256 (prefix) |
|---|---:|---|
| `l1/L1_BCIR_B0_GQA_s101.amixckpt` | 25,802,104 | `3c2d4c550a687574` |
| `l1/L1_BCIR_MWMG_Hybrid_s101.amixckpt` | 25,765,128 | `302aa98be9228038` |
| `l1/L1_BCIR_Triad_GW_UniSLM_s101.amixckpt` | 25,919,448 | `51b516bced4840b7` |
| `l1/L1_BCIR_WG11_gNorm_t1_s101.amixckpt` | 25,765,240 | `bdd4f39d1d0b33ec` |
| `l1/L1_JAX_B0_GQA_s101.amixckpt` | 25,802,104 | `24a92b6fc4b23b23` |
| `l1/L1_JAX_MWMG_Hybrid_s101.amixckpt` | 25,765,128 | `33a8bada42dbbd19` |
| `l1/L1_JAX_Triad_GW_UniSLM_s101.amixckpt` | 25,919,448 | `8ac8e76ce1c8a8fe` |
| `l1/L1_JAX_WG11_gNorm_t1_s101.amixckpt` | 25,765,240 | `29a60afad93c8053` |
| `r0/R0_BCIR_MWMG_Hybrid_cos_st900_s202.amixckpt` | 3,222,232 | `bb7c06488794c6e4` |
| `r0/R0_BCIR_WG11_gNorm_t1_wsd_st2600_s101.amixckpt` | 3,203,960 | `15cd76dc9da91bfb` |
| `r0/R0_BCIR_WG11_gNorm_t1_wsd_st2600_s202.amixckpt` | 3,203,960 | `c9d16ee04a62b09b` |
| `r0/R0_BCIR_WG11_gNorm_t1_wsd_st2600_s303.amixckpt` | 3,203,960 | `bc9fc0316e09a002` |
| `r0/R0_JAX_MWMG_Hybrid_cos_st900_s202.amixckpt` | 3,222,232 | `d8a9ed1db17e4211` |
| `r0/R0_JAX_WG11_gNorm_t1_wsd_st2600_s202.amixckpt` | 3,203,960 | `e2e2f685f15a41f9` |
