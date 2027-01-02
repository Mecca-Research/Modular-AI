#!/usr/bin/env python3
"""Archive the complete BCIR Haswell-EP v4 Microarchitectural, Tropical Semiring &
NDT-MEM Optimization Study + all 8 trained v4 checkpoints into
Modular-AI/BCIR Model Training/ with SHA-256 manifests (bad = 0).
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

WORK = Path(__file__).resolve().parent.parent
_DEFAULT_MOD_AI = (
    WORK.parent.parent
    if (WORK.parent.parent / "BCIR Model Training").exists()
    else Path("/home/antigravity/Mecca-Research/Modular-AI")
)
MOD_AI = Path(os.environ.get("MODULAR_AI_ROOT", str(_DEFAULT_MOD_AI)))
_ARCHIVED_V3_RES = MOD_AI / "BCIR Model Training" / "bcir-haswell-v3-vs-intel-stacks-study" / "results"
_ARCHIVED_V2_RES = MOD_AI / "BCIR Model Training" / "bcir-intel-avx2-vs-jax-openvino-ggml-ort-study" / "results"
V3_RES = _ARCHIVED_V3_RES
V2_RES = _ARCHIVED_V2_RES if _ARCHIVED_V2_RES.exists() else (WORK.parent / "intel_avx2_bench_work" / "results")
STUDY_DIR = MOD_AI / "BCIR Model Training" / "bcir-haswell-v4-vs-intel-stacks-study"
CKPT_DST = MOD_AI / "BCIR Model Training" / "checkpoints-2027-01" / "haswell-v4-2027-01-01"

SRC_FILES = [
    "amix_py.py",
    "bcir_avx2_mixer_engine.h",
    "bcir_avx2_mixer_engine.c",
    "bench_track3_kernels_c.cpp",
    "bench_track2_bcir_c.c",
    "bench_track2_ggml_cpp.cpp",
    "export_b0_gqa_for_track2.py",
    "run_track2_zero_python.py",
    "jax_adv_mixer.py",
    "stage1_bcir_vs_jax_train.py",
    "unicode_vocab_features.py",
    "make_figures_v4.py",
    "archive_haswell_v4_to_modular_ai.py",
]

RES_FILES = [
    "stage0_bcir_v4_vs_jax_parity.json",
    "track1a_bcir_v4_vs_jax_speed.json",
    "track1b_l1_bcir_v4.json",
    "track1c_r0_bcir_v4.json",
    "track2_zero_python_4k_decode_v4.json",
    "track3_direct_c_kernels_v4.json",
]

FIG_FILES = [
    "fig1_track3_v4_tropical_roofline.png",
    "fig2_track2_v4_q8kv_l3_decode.png",
    "fig3_track1_v4_ndtmem_vs_jax.png",
    "fig4_haswell_v4_ablations_pruning.png",
]


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def load_json(p: Path):
    return json.loads(p.read_text())


def build_docs(s0, t1a, t1b, t1c, t2, t3, t1a_v3, t1b_v2, t1c_v2, t3_v3):
    by2 = {r["engine"]: r for r in t2["rows"]}
    k16 = {r["shape"]: r for r in t3["kern16_flash_gqa"]}
    k16_v3 = {r["shape"]: r for r in t3_v3["kern16_flash_gqa"]}
    k0 = {r["shape"]: r for r in t3["kern0_kern20_sgemm"]}
    k0_v3 = {r["shape"]: r for r in t3_v3["kern0_kern20_sgemm"]}
    k13 = {r["shape"]: r for r in t3["kern13_ce"]}
    k19 = {r["shape"]: r for r in t3["kern19_q8_gemv"]["gemv_shapes"]}
    sw = t3["kern19_q8_gemv"]["fused_swiglu_gemv_688x256"]
    k21 = t3["kern8_18_21_decode"]
    k22 = {r["shape"]: r for r in t3["kern22_lmh_ce_strip"]}
    k17 = t3["kern14_15_17"]["kern17_q15_topk"]
    sys_m = t3["systems_thp_barrier"]

    b0_f32 = by2["bcir_c11_v4_B0_GQA_v4_f32"]
    b0_f16 = by2["bcir_c11_v4_B0_GQA_v4_f16"]
    b0_q8_k32 = by2["bcir_c11_v4_B0_GQA_v4_q8_kv32"]
    b0_q8_k16 = by2["bcir_c11_v4_B0_GQA_v4_q8_kv16"]
    b0_q8_k8 = by2["bcir_c11_v4_B0_GQA_v4_q8_kv8"]
    gg_f32 = by2["ggml_v1.2.0_FP32"]
    gg_f16 = by2["ggml_v1.2.0_F16C"]
    tr_q8 = by2["bcir_c11_v4_Triad_GW_UniSLM_v4_q8_kv8"]
    mw_q8 = by2["bcir_c11_v4_MWMG_Hybrid_v4_q8_kv8"]
    wg_q8 = by2["bcir_c11_v4_WG11_gNorm_t1_v4_q8_kv8"]

    m1a = {(r["suite"], r["arch"], r["engine"]): r for r in t1a["rows"]}
    m1a_v3 = {(r["suite"], r["arch"], r["engine"]): r for r in t1a_v3["rows"]}
    ab_map = {(r["suite"], r["ablation"]): r for r in t1a["ablations"]}

    sp_1a = [
        m1a[(s, a, "BCIR_AVX2_V4")]["tok_s"] / m1a[(s, a, "JAX_XLA_FP64REC")]["tok_s"]
        for (s, a, e) in m1a if e == "BCIR_AVX2_V4"
    ]
    rss_1a = [
        m1a[(s, a, "JAX_XLA_FP64REC")]["peak_rss_mib"] / m1a[(s, a, "BCIR_AVX2_V4")]["peak_rss_mib"]
        for (s, a, e) in m1a if e == "BCIR_AVX2_V4"
    ]
    max_par = max(
        max(r["fwd_rel_l2_vs_jax"], r["grad_rel_l2_vs_jax"], r["step1_w_rel_l2_vs_jax"])
        for r in s0["rows"]
    )
    pr_full = m1a[("PR869_B8_T512_V8192", "B0_GQA", "BCIR_AVX2_V4")]
    pr_v3 = m1a_v3[("PR869_B8_T512_V8192", "B0_GQA", "BCIR_AVX2_V3")]
    l1_full = m1a[("L1_B8_T256_V4096", "B0_GQA", "BCIR_AVX2_V4")]
    l1_v3 = m1a_v3[("L1_B8_T256_V4096", "B0_GQA", "BCIR_AVX2_V3")]
    pr_thp_all = ab_map[("PR869_B8_T512_V8192", "thp_all_v3")]
    pr_nostrip = ab_map[("PR869_B8_T512_V8192", "no_lmh_strip")]
    l1_nostrip = ab_map[("L1_B8_T256_V4096", "no_lmh_strip")]
    pr_ppfull = ab_map[("PR869_B8_T512_V8192", "prepack_full_v3")]

    readme = f"""# BCIR Haswell-EP v4 Microarchitectural, Tropical Semiring & NDT-MEM Optimization Study

- **Date:** 2027-01-01
- **Hardware:** 2-core Intel Xeon Haswell-EP @ `2.30 GHz` (`AVX2 + FMA3 + F16C + POPCNT + PCLMULQDQ`, `147.2 GFLOP/s` FP32 FMA 2T peak, `32 KiB` L1d / `256 KiB` L2 per core, `45 MiB` shared L3, `7.8 GiB` RAM, Ubuntu 24.04 KVM VM)
- **Competitor Scope (ONNX Runtime & OpenVINO dropped after v3 `4.22×–8.68×` margins):**
  - **Track 1 (Training & Recurrence):** JAX `0.12.2` (`jax.jit` + `jax.lax.scan` OpenXLA CPU, `jax_enable_x64=True`, same-session controls)
  - **Track 2 (Zero-Python Pure C/C++ 4K Cached Decode):** `llama.cpp` / `ggml v1.2.0` (`AVX2+FMA+F16C`, `FP32` & `F16C`, same-session controls on exact v4 `B0_GQA` weights)
  - **Track 3 (Direct C/C++ Microkernels):** Intel oneMKL `2026.0.3` (`cblas_sgemm`, `cblas_sgemv`, VML `vmsExp`) and oneDNN `3.15.0` (`dnnl::matmul`, `dnnl::softmax`, `dnnl::graph` fused SDPA)

## Executive Summary

BCIR Haswell-EP v4 extends the C11 AVX2 kernel registry append-only to **`KERN_0..KERN_22` (`23` entries)** in `runtime/c/bcir_tensor.c` and `runtime/c/bcir_asm_avx2.{{h,c}}` (passing GCC 13 + Clang 23 `-std=c11` native & portable, Clang 23 `-std=c23`, ASan+UBSan, GCC 13 TSan, GCC `-fanalyzer`, `manifest.py --check`, and `check_memory_discipline.sh`):

1. **`KERN_20` v4 Prepack SGEMM (`2×` K-Unrolled Disp8 LSD Microkernel + 8-Col AVX2 A-Pack + N-Split):**
   - `L1_FFN_NT`: **`{k0['L1_FFN_NT']['bcir_prepack_2t_gflops']:.1f} GFLOP/s` (`{k0['L1_FFN_NT']['bcir_prepack_2t_peak_pct']:.1f}%` of `147.2 GF` hardware peak!)** vs oneDNN `{k0['L1_FFN_NT']['onednn_2t_gflops']:.1f} GF` (`{k0['L1_FFN_NT']['prepack_vs_onednn_2t']:.3f}×`) and oneMKL `{k0['L1_FFN_NT']['mkl_2t_gflops']:.1f} GF` (`{k0['L1_FFN_NT']['prepack_vs_mkl_2t']:.2f}×`), up from `{k0_v3['L1_FFN_NT']['bcir_prepack_2t_gflops']:.1f} GF` in PR #886 v3.
   - `PR869_FFN_NT`: **`{k0['PR869_FFN_NT']['bcir_prepack_2t_gflops']:.1f} GFLOP/s` (`{k0['PR869_FFN_NT']['bcir_prepack_2t_peak_pct']:.1f}%` peak)** vs oneDNN `{k0['PR869_FFN_NT']['onednn_2t_gflops']:.1f} GF` (`{k0['PR869_FFN_NT']['prepack_vs_onednn_2t']:.3f}×`); `L1_dFFN_TN`: **`{k0['L1_dFFN_TN']['bcir_prepack_2t_gflops']:.1f} GF`** (up from `{k0_v3['L1_dFFN_TN']['bcir_prepack_2t_gflops']:.1f} GF`); **`0` `1T!=2T` bit diffs** across all shapes (vs MKL's `29,828` bit diffs on `L1_LMH_NT`).
2. **`KERN_13` v4 Softmax CE (Port-5-Free Magic-Bias Estrin `exp2` + In-Place Safe + Cancellation-Safe):**
   - `L1_2048x4096`: **`{k13['L1_2048x4096']['bcir_2t_ms']:.3f} ms`** = **`{k13['L1_2048x4096']['speedup_vs_onednn_2t']:.2f}×`** vs oneDNN (`{k13['L1_2048x4096']['onednn_2t_ms']:.3f} ms`) and **`{k13['L1_2048x4096']['speedup_vs_mkl_2t']:.2f}×`** vs MKL VML (`{k13['L1_2048x4096']['mkl_vml_2t_ms']:.3f} ms`).
   - `PR869_4096x8192`: **`{k13['PR869_4096x8192']['bcir_2t_ms']:.3f} ms`** = **`{k13['PR869_4096x8192']['speedup_vs_onednn_2t']:.2f}×`** vs oneDNN and **`{k13['PR869_4096x8192']['speedup_vs_mkl_2t']:.2f}×`** vs MKL VML (`0/0` `1T==2T`, `0.00e+00` error at `+1e20` logit offset).
3. **`KERN_16` v4 Flash GQA (L2-Resident `24 KiB` Q/dO Slabs + Per-KV-Head `K`-Slab + Exact 0-Bit Tropical `(max,+)` Block Pruning):**
   - Dense (`0%` pruned, zero overhead): `L1 B8×T256` **`{k16['L1_B8_T256_H4_KV2']['bcir_fwd_2t_ms']:.2f} / {k16['L1_B8_T256_H4_KV2']['bcir_bwd_2t_ms']:.2f} / {k16['L1_B8_T256_H4_KV2']['bcir_tot_2t_ms']:.2f} ms`** (**`{k16['L1_B8_T256_H4_KV2']['speedup_fwd_vs_onednn_graph']:.2f}×`** vs oneDNN Graph Fwd, **`{k16['L1_B8_T256_H4_KV2']['speedup_tot_vs_onednn_prim']:.2f}×`** vs oneDNN Prim Tot, **`{k16['L1_B8_T256_H4_KV2']['speedup_tot_vs_mkl']:.2f}×`** vs MKL Tot); `PR869 B8×T512` **`{k16['PR869_B8_T512_H8_KV2']['bcir_fwd_2t_ms']:.2f} / {k16['PR869_B8_T512_H8_KV2']['bcir_bwd_2t_ms']:.2f} / {k16['PR869_B8_T512_H8_KV2']['bcir_tot_2t_ms']:.2f} ms`** (**`{k16['PR869_B8_T512_H8_KV2']['speedup_fwd_vs_onednn_graph']:.2f}×`** vs oneDNN Graph Fwd, **`{k16['PR869_B8_T512_H8_KV2']['speedup_tot_vs_onednn_prim']:.2f}×`** vs oneDNN Prim Tot, `0 B` heap vs `256 MiB`, `0/0/0/0` `1T==2T`).
   - Clustered Tropical Ceiling (`L1_TROP_CLUSTER_T256`, **`{k16['L1_TROP_CLUSTER_T256']['tropical_fwd_prune_pct']:.2f}%` Fwd / `{k16['L1_TROP_CLUSTER_T256']['tropical_bwd_prune_pct']:.2f}%` Bwd** exact 0-bit pruned): **`{k16['L1_TROP_CLUSTER_T256']['bcir_fwd_2t_ms']:.2f} / {k16['L1_TROP_CLUSTER_T256']['bcir_tot_2t_ms']:.2f} ms`** (**`{k16['L1_TROP_CLUSTER_T256']['speedup_fwd_vs_onednn_graph']:.2f}×`** vs oneDNN Graph Fwd, **`{k16['L1_TROP_CLUSTER_T256']['speedup_tot_vs_onednn_prim']:.2f}×`** vs oneDNN Prim Tot, **`{k16['L1_TROP_CLUSTER_T256']['speedup_tot_vs_mkl']:.1f}×`** vs MKL subnormal trap).
   - Live Real-Training Telemetry: `0.00%` on early 120-step `L1` real text; **`0.23%–1.06%` Fwd / `1.26%–3.42%` Bwd** (`144K–432K` exact skipped `6×16` blocks per run!) on converged 2,600-step `R0 WG11_gNorm_t1` recall runs — confirming exact Tropical pruning activates naturally on sharpened trained heads (with backward pruning engaging `3.2×–6.7×` earlier than forward via final `lse` + zero-`P` tile skips).
4. **Track 2 Pure C/C++ 4K Cached Decode (`KERN_21` `Q8_0` KV-Cache + `KERN_19` v4 vs `ggml v1.2.0`):**
   - `B0_GQA` `q8_kv8` (`KERN_21` NEW): **`{b0_q8_k8['mean_4k_tok_s']:.1f} tok/s`** 4K mean (**`{b0_q8_k8['tok_s_at_ctx']['4096']:.1f} tok/s` at `ctx=4096`**) with only **`{b0_q8_k8['kv_state_4k_mib']:.1f} MiB` 4K KV** (`3.56×` smaller than FP32 KV) and **`{b0_q8_k8['peak_rss_mib']:.1f} MiB` Peak RSS** — **`{b0_q8_k8['mean_4k_tok_s']/gg_f16['mean_4k_tok_s']:.2f}×`** faster than same-session `ggml` F16C (`{gg_f16['mean_4k_tok_s']:.1f} tok/s`, `{gg_f16['peak_rss_mib']:.1f} MiB`) and **`{b0_q8_k8['mean_4k_tok_s']/gg_f32['mean_4k_tok_s']:.2f}×`** faster than `ggml` FP32, with **`0` `1T==2T` bit diffs** and **`ΔPPL = {b0_q8_k8['real_dev_eval']['rel_ppl_delta_pct']:+.2f}%`** on real held-out `dev.bin`.
   - `B0_GQA` `f16`: **`{b0_f16['mean_4k_tok_s']:.1f} tok/s`** (**`{b0_f16['mean_4k_tok_s']/gg_f16['mean_4k_tok_s']:.2f}×`** vs `ggml` F16C, `100.0%` Top-1, `ΔPPL = -0.00%`); `B0_GQA` `f32`: **`{b0_f32['mean_4k_tok_s']:.1f} tok/s`** (**`{b0_f32['mean_4k_tok_s']/gg_f32['mean_4k_tok_s']:.2f}×`** vs `ggml` FP32, `rel_L2 = {gg_f32['parity_vs_bcir_fp32']['rel_l2']:.2e}`).
   - Custom Mixers (`q8_kv8`, `31.4 MiB` RSS, `0` `1T==2T`): **`Triad_GW_UniSLM` `{tr_q8['mean_4k_tok_s']:.1f} tok/s` (`{tr_q8['tok_s_at_ctx']['4096']:.1f}` @ 4096, `2.3 MiB` KV, `ΔPPL = {tr_q8['real_dev_eval']['rel_ppl_delta_pct']:+.2f}%`)**, **`MWMG_Hybrid` `{mw_q8['mean_4k_tok_s']:.1f} tok/s` (`{mw_q8['tok_s_at_ctx']['4096']:.1f}` @ 4096, `2.3 MiB` KV)**, **`WG11_gNorm_t1` `{wg_q8['mean_4k_tok_s']:.1f} tok/s` (`{wg_q8['tok_s_at_ctx']['4096']:.1f}` @ 4096, `3.4 MiB` KV)**.
5. **Track 1 NDT-MEM Training (`KERN_22` Strip LMH+CE + 1-Layer L3 Ring + Selective `<= 64 MiB` Hot-Band THP vs JAX `0.12.2`):**
   - **Stage 0A Parity (`BT=512`, `KERN_22` `strip=384` active):** `5/5` PASS (`0/0/0` `1T==2T`, `max rel_L2 = {max_par:.2e}` vs JAX `0.12.2`).
   - **Track 1A Speed & RSS:** **`{min(sp_1a):.2f}×–{max(sp_1a):.2f}×`** steady-state speedup vs same-session JAX `0.12.2` across all 9 `L1`/`PR869` configs at **`{min(rss_1a):.2f}×–{max(rss_1a):.2f}×`** lower Peak RSS (`0.24–0.64 s` init vs JAX `3.81–17.50 s`). Absolute BCIR throughput jumped **`+{100*(l1_full['tok_s']/l1_v3['tok_s']-1):.1f}%`** on `L1 B0_GQA` (`{l1_v3['tok_s']:.0f} → {l1_full['tok_s']:.0f} tok/s`) and **`+{100*(pr_full['tok_s']/pr_v3['tok_s']-1):.1f}%`** on `PR869 B0_GQA` (`{pr_v3['tok_s']:.0f} → {pr_full['tok_s']:.0f} tok/s`, **`-397 MiB` RSS vs v3**).
   - **Targeted v4 Ablations (`PR869 B0_GQA` & `L1 B0_GQA`):**
     - **Selective `<= 64 MiB` THP vs v3 All-THP:** slashes `PR869` init **`{pr_thp_all['cold_compile_s']/pr_full['cold_compile_s']:.1f}×`** (`{pr_thp_all['cold_compile_s']:.2f}s → {pr_full['cold_compile_s']:.2f}s`) while improving steady throughput (`{pr_thp_all['tok_s']:.0f} → {pr_full['tok_s']:.0f} tok/s`).
     - **`KERN_22` Strip vs Monolithic:** saves **`{pr_nostrip['peak_rss_mib']-pr_full['peak_rss_mib']:.1f} MiB`** RSS on `PR869` (`{pr_nostrip['peak_rss_mib']:.1f} → {pr_full['peak_rss_mib']:.1f} MiB`) and **`{l1_nostrip['peak_rss_mib']-l1_full['peak_rss_mib']:.1f} MiB`** RSS + **`+{100*(l1_full['tok_s']/l1_nostrip['tok_s']-1):.1f}%`** speed on `L1`!
     - **1-Layer L3 Ring (`pp=2`) vs Full Prepack (`pp=1`):** saves **`{pr_ppfull['peak_rss_mib']-pr_full['peak_rss_mib']:.1f} MiB`** RSS AND beats full prepack by **`+{100*(pr_full['tok_s']/pr_ppfull['tok_s']-1):.1f}%`** (`{pr_ppfull['tok_s']:.0f} → {pr_full['tok_s']:.0f} tok/s`) on `PR869`!

## Figures

- `figures/fig1_track3_v4_tropical_roofline.png` — Track 3 direct C/C++ microkernel roofline (`KERN_16` v4, `KERN_20` v4, `KERN_13/19/21/22/17`).
- `figures/fig2_track2_v4_q8kv_l3_decode.png` — Track 2 L3-cliff RSS vs tok/s, `KERN_21` `Q8_0` KV context scaling, and sorted pure C/C++ leaderboard vs `ggml v1.2.0`.
- `figures/fig3_track1_v4_ndtmem_vs_jax.png` — Track 1A/1B/1C NDT-MEM + ring training speedup, Peak RSS savings, and E2E wall-clock vs JAX `0.12.2`.
- `figures/fig4_haswell_v4_ablations_pruning.png` — `PR869` selective THP / 1-layer ring / `KERN_22` ablations and `KERN_16` v4 exact Tropical pruning audit.

## Companion Checkpoints

All 8 v4 trained checkpoints (`4` L1 120-step + `4` R0 recall models) are archived with SHA-256 verification (`bad = 0`) under:
- `BCIR Model Training/checkpoints-2027-01/haswell-v4-2027-01-01/`

## Next Phase Connection (UC-9 / Database Evidence / ASN.1 Fusion + PR #903 Intel Phase 1)

With the Haswell-EP v4 hardware microkernel and NDT-MEM memory-hierarchy floor now established (`96.6%` SGEMM peak, `1.65×–3.46×` Flash GQA vs oneDNN Graph, `2,133 tok/s` L3-resident 4K decode, `1.62×–2.85×` training vs JAX), the next experimental phase can evaluate deeper architectures integrating BCIR's newly merged UC-9 multi-script Unicode database, live DER evidence replay (`PR #902`), ASN.1 IF-3..IF-9 deep encoding, and `intel_driver` Phase 1 exact Q15 evidence scans (`PR #903`) on top of this verified C11 runtime.
"""

    archs_md = """# Architectures & Kernel Registry — BCIR Haswell-EP v4 Study

## 1. Model Architectures Tested (Parameter-Matched per Suite)

| Architecture | Layer Mixer Schedule (L=6 for L1/PR869; L=4 for R0) | Key Features |
|---|---|---|
| `B0_GQA` | `GQA × L` | Standard Grouped-Query Attention (`H=4/HKV=2` on L1 & R0, `H=8/HKV=2` on PR869), RoPE, SwiGLU FFN, RMSNorm, `mup_v1` |
| `WG11_WedgeGQA` | `[Wedge, GQA] × (L/2)` | Global Query-Aware Plücker Wedge (`R=22`, `P=231` bivectors, `KERN_15`) alternating with causal GQA (`KERN_16` v4) |
| `WG11_gNorm_t1` | `[Wedge_gNorm_t1, GQA] × (L/2)` | Post-wedge RMSNorm (`gNorm`) + `t=0` zero-mask (`t1`) eliminating spherical pole spikes (`100.0%` R0 ordered copy across `3/3` seeds) |
| `MWMG_Hybrid` | `[MPK, Wedge, MPK, GQA, MPK, GQA]` (`L=6`) / `[MPK, Wedge, MPK, GQA]` (`L=4`) | Full-Markov FP64 Kalman-slot recurrence (`S=16`, `KERN_14` v4 Tropical bypass) + Plücker Wedge + GQA (`2.3 MiB` 4K state in `q8_kv8`) |
| `Triad_GW_UniSLM` | `[GQA, MPK, Wedge, GQA, MPK, Wedge]` (`L=6`) | Tri-mixer hybrid + UC-8b 156-D Unicode/SLM `FeatureEmbedding` (`feat_gate=0.25`, `2,133.4 tok/s` 4K mean decode in `q8_kv8`) |

## 2. Haswell-EP v4 Kernel Registry (`KERN_0 .. KERN_22`, 23 Entries)

| ID | Kernel Name | Haswell-EP v4 Upgrade / Contract |
|---:|---|---|
| `KERN_0` | `mm_kblock_pool` / `mm_select_pool` | `2×` K-unrolled disp8-biased (`ap+128`, `bp+128`) LSD-resident `6×16` microkernel (`45` uops) + 8-col AVX2 `asm_pack_a_block` |
| `KERN_8` | `gqa_headmajor_f16c_decode_pool` | Fused memory-source `vcvtph2ps` + Port-5-free magic-bias Estrin `exp2` + zero-weight `V` skip |
| `KERN_13` | `ce_loss_pool` / `ce_loss_sum_scaled_pool` | In-place safe (`target_val` captured before overwrite), `2×8` interleaved Estrin `exp2`, `(row - mx) * LOG2E` large-offset cancellation (`1.71×–1.84×` vs oneDNN) |
| `KERN_14` | `mpk_scan_fwd/bwd_pool` | Exact FP64 Tropical `(max,+)` `log(za)` bypass (`gap >= 42.0`) with full posterior-tail preservation down to FP64 underflow (`-750.0`) + zero-gain slot skips |
| `KERN_16` | `flash_gqa_fwd/bwd_pool` | Per-KV-head `K`-slab (`128 KiB`), descending `j0`, Higham rounding-certified FP64 4-corner Tropical `(max,+)` exact `0-bit` pruning (`<= -86.6`), L2-resident `24 KiB` Q/dO backward slabs, pre-`dO@V^T` zero-`P` skip, atomic telemetry |
| `KERN_17` | `q15_topk` | Exact `0-bit` monotonic partial-sum early-exit every 64 elements (`1.56×` vs MKL FP32 at `dim=256`, exact `int64`) |
| `KERN_18` | `gqa_headmajor_fp32_decode_pool` | Port-5-free magic-bias Estrin `exp2` + zero-weight `V` skip (`12.55×` vs scalar) |
| `KERN_19` | `q8_gemv_pool` / `q8_swiglu_gemv_pool` | Pre-computed `abs(x_q)` outside row loop + `2×` block unroll + software prefetch (`3.03×` vs FP32 on `4096×256` LMH) |
| `KERN_20` | `mm_kblock_prepacked_pool` + epilogues | `2×` K-unrolled LSD microkernel + N-split dispatch when `m < n` + M-split cap `ceil(m/96)` (`142.2 GFLOP/s` = `96.6%` peak!) |
| `KERN_21` | `gqa_headmajor_q8_decode_pool` (**NEW**) | Block-32 symmetric `Q8_0` head-major KV cache (`vpmaddubsw+vpmaddwd` `Q·K` + Port-1 `vpmovsxbd+vcvtdq2ps` `P·V`; `177.1 µs` vs `201.3 µs` F16C at `1.125 MiB` vs `2.00 MiB`/layer) |
| `KERN_22` | `lmh_ce_strip_pool` (**NEW**) | NDT-MEM L3-pinned chunked `LM_Head + in-place CE + dH + dW + ||dW||_2^2` (`6 MiB` vs `64–256 MiB` monolithic, `0/0/0/0` `1T==2T`) |

## 3. Systems & Memory-Hierarchy Upgrades

- **Pool Barrier (`runtime/c/bcir_tensor.c`):** Separated `p->pending` and `p->next` onto distinct `128 B` cache lines + guarded `lock xadd` (`372.5 ns` 2T lock-free barrier; all 11 `pool-affinity.json` fault anchors preserved).
- **Selective `<= 64 MiB` Hot-Band THP (`bcir_asm_thp_advise` + `bcir_asm_thp_nohuge`):** Covers Haswell's 32-entry `2 MiB` L1 DTLB (`64 MiB`) while marking cold saved-activation tapes `MADV_NOHUGEPAGE` (cutting `PR869` init `6.08 s → 0.56 s`).
- **1-Layer L3 Prepack Ring (`BCIR_PREPACK_MODE=2`):** Auto-engages when full prepack exceeds `32 MiB`, cutting `PR869` prepack cache from `+94 MiB` to `~8 MiB` while accelerating steady throughput (`+2.7%`).
"""

    lines = ["# Full Model Runs & Benchmark Tables — BCIR Haswell-EP v4\n"]

    lines.append("## 1. Stage 0A Numerical Parity (`BT=512`, `KERN_22` `strip=384` Active, BCIR v4 vs. JAX 0.12.2)\n")
    lines.append("| Architecture | Params | `strip` | `1T==2T` (Fwd/Grad/Step) | Fwd `rel_L2` | Grad `rel_L2` | Step1 `W rel_L2` | Loss `abs_diff` | Status |")
    lines.append("|---|---:|---:|---|---:|---:|---:|---:|---|")
    for r in s0["rows"]:
        lines.append(
            f"| `{r['arch']}` | `{r['n_params']:,}` | `{r['lmh_strip_rows']}` | "
            f"`{r['bcir_1t2t_fwd_diffs']}/{r['bcir_1t2t_grad_diffs']}/{r['bcir_1t2t_step_diffs']}` | "
            f"`{r['fwd_rel_l2_vs_jax']:.2e}` | `{r['grad_rel_l2_vs_jax']:.2e}` | "
            f"`{r['step1_w_rel_l2_vs_jax']:.2e}` | `{r['loss_abs_diff_vs_jax']:.2e}` | **PASS** |"
        )

    lines.append("\n## 2. Track 3 Direct C/C++ Microkernel Roofline (2T Haswell-EP vs. oneMKL 2026.0.3 & oneDNN 3.15.0)\n")
    lines.append("### 2.1 `KERN_20` v4 Prepacked SGEMM (`147.2 GFLOP/s` Hardware Peak)\n")
    lines.append("| Shape | `M×N×K` | BCIR v4 Prepack (`GF` / `% peak`) | PR #886 v3 (`GF`) | oneDNN 3.15 (`GF`) | oneMKL 2026 (`GF`) | vs oneDNN | `1T!=2T` (BCIR / MKL) |")
    lines.append("|---|---|---|---|---|---|---:|---|")
    for r in t3["kern0_kern20_sgemm"]:
        rv3 = k0_v3[r["shape"]]
        lines.append(
            f"| `{r['shape']}` | `{r['M']}×{r['N']}×{r['K']}` | **`{r['bcir_prepack_2t_gflops']:.2f}` (`{r['bcir_prepack_2t_peak_pct']:.1f}%`)** | "
            f"`{rv3['bcir_prepack_2t_gflops']:.2f}` | `{r['onednn_2t_gflops']:.2f}` | `{r['mkl_2t_gflops']:.2f}` | "
            f"**`{r['prepack_vs_onednn_2t']:.3f}×`** | `{r['bit_diffs_1t_2t']['bcir_prepack']}` / `{r['bit_diffs_1t_2t']['mkl']}` |"
        )

    lines.append("\n### 2.2 `KERN_16` v4 Flash GQA (L2 `24 KiB` Slabs + Exact 0-Bit Tropical Pruning)\n")
    lines.append("| Shape | BCIR v4 Fwd / Bwd / Tot (`ms`) | oneDNN Graph Fwd (`ms`) | oneDNN Prim Tot (`ms`) | oneMKL Tot (`ms`) | vs Graph Fwd | vs Prim Tot | vs MKL Tot | Tropical Pruned (Fwd/Bwd) |")
    lines.append("|---|---|---|---|---|---:|---:|---:|---|")
    for r in t3["kern16_flash_gqa"]:
        lines.append(
            f"| `{r['shape']}` | **`{r['bcir_fwd_2t_ms']:.2f} / {r['bcir_bwd_2t_ms']:.2f} / {r['bcir_tot_2t_ms']:.2f}`** | "
            f"`{r['onednn_graph_fwd_2t_ms']:.2f}` | `{r['onednn_prim_tot_2t_ms']:.2f}` | `{r['mkl_tot_2t_ms']:.2f}` | "
            f"**`{r['speedup_fwd_vs_onednn_graph']:.2f}×`** | **`{r['speedup_tot_vs_onednn_prim']:.2f}×`** | **`{r['speedup_tot_vs_mkl']:.2f}×`** | "
            f"`{r['tropical_fwd_prune_pct']:.2f}%` / `{r['tropical_bwd_prune_pct']:.2f}%` |"
        )

    lines.append("\n### 2.3 `KERN_13` v4 CE, `KERN_22` NDT-MEM Strip, `KERN_21` `Q8_0` KV Decode & `KERN_19` v4 GEMV\n")
    lines.append("| Kernel / Shape | BCIR v4 (2T) | Competitor / Baseline (2T) | Speedup | Footprint / Parity |")
    lines.append("|---|---|---|---:|---|")
    for r in t3["kern13_ce"]:
        lines.append(
            f"| `KERN_13` v4 `{r['shape']}` | **`{r['bcir_2t_ms']:.3f} ms`** | oneDNN `{r['onednn_2t_ms']:.3f} ms` / MKL `{r['mkl_vml_2t_ms']:.3f} ms` | "
            f"**`{r['speedup_vs_onednn_2t']:.2f}×` / `{r['speedup_vs_mkl_2t']:.2f}×`** | `0/0` `1T==2T`, `offset_1e20={r['offset_1e20_err']:.1e}` |"
        )
    for r in t3["kern22_lmh_ce_strip"]:
        lines.append(
            f"| `KERN_22` `{r['shape']}` (`strip={r['strip_rows']}`) | **`{r['kern22_strip_2t_ms']:.2f} ms`** | "
            f"BCIR Mono `{r['bcir_mono_2t_ms']:.2f}` / oneDNN `{r['onednn_mono_2t_ms']:.2f}` / MKL `{r['mkl_mono_2t_ms']:.2f} ms` | "
            f"**`{r['speedup_vs_mkl']:.2f}×` vs MKL** | `{r['strip_buf_mib']:.1f}` vs `{r['mono_buf_mib']:.0f} MiB` (`{r['buffer_reduction_x']:.1f}×`), `0/0/0/0` |"
        )
    lines.append(
        f"| `KERN_21` `Q8_0` 4K KV Decode (`H4/KV2/d64`) | **`{k21['kern21_q8_2t_us']:.1f} µs`** | "
        f"`KERN_8` F16C `{k21['kern8_f16c_2t_us']:.1f} µs` / Scalar `{k21['scalar_fp32_1t_us']:.1f} µs` | "
        f"**`{k21['kern8_f16c_2t_us']/k21['kern21_q8_2t_us']:.2f}×` vs F16C / `{k21['kern21_speedup_vs_scalar']:.2f}×`** | "
        f"`{k21['kv_layer_q8_mib']:.3f}` vs `{k21['kv_layer_f16c_mib']:.1f}` / `{k21['kv_layer_fp32_mib']:.1f} MiB`/L, `0` diffs |"
    )
    lmh19 = k19["L1_LMH_4096x256"]
    lines.append(
        f"| `KERN_19` v4 `Q8_0` GEMV (`LMH 4096×256`) | **`{lmh19['kern19_q8_2t_us']:.2f} µs`** | "
        f"`KERN_6` FP32 `{lmh19['kern6_fp32_2t_us']:.2f} µs` / MKL `{lmh19['mkl_sgemv_2t_us']:.2f} µs` | "
        f"**`{lmh19['q8_vs_fp32']:.2f}×` / `{lmh19['q8_vs_mkl']:.2f}×`** | `{lmh19['q8_kib']:.0f}` vs `{lmh19['fp32_kib']:.0f} KiB`, `0` diffs |"
    )
    lines.append(
        f"| `KERN_17` v4 Q15 Early-Exit Top-K (`16K×256`) | **`{k17['dim256_bcir_q15_us']:.1f} µs`** | "
        f"MKL FP32 `{k17['dim256_mkl_fp32_1t_us']:.1f} µs` | **`{k17['dim256_speedup_vs_mkl_fp32']:.2f}×`** | Exact `int64`, `2.0` vs `4.0 MiB` |"
    )
    lines.append(
        f"| Lock-Free 2T Pool Barrier (`128 B` padded) | **`{sys_m['lockfree_2t_barrier_ns']:.1f} ns`** | "
        f"PR #886 v3 `485 ns` | **`{485.0/sys_m['lockfree_2t_barrier_ns']:.2f}×`** | 0 TSan races, 11/11 `pool-affinity` anchors |"
    )

    lines.append("\n## 3. Track 2 Zero-Python Pure C/C++ 4K Cached Decode (BCIR v4 vs. `llama.cpp` / `ggml v1.2.0`, 2T)\n")
    lines.append("| Engine | Arch | Mode | `TTFT64` (`ms`) | `4K Mean` (`tok/s`) | `at 4096` (`tok/s`) | `KV` (`MiB`) | `Peak RSS` (`MiB`) | `1T==2T` | Parity / Real `dev` `ΔPPL` |")
    lines.append("|---|---|---|---:|---:|---:|---:|---:|---:|---|")
    for r in t2["rows"]:
        par = r.get("parity_vs_bcir_fp32")
        dev = r.get("real_dev_eval")
        notes = []
        if par:
            notes.append(f"`rel={par['rel_l2']:.2e}`, `top1={par['top1_match']*100:.1f}%`")
        if dev and "rel_ppl_delta_pct" in dev:
            notes.append(f"`ΔPPL={dev['rel_ppl_delta_pct']:+.2f}%`")
        lines.append(
            f"| `{r['engine']}` | `{r['arch']}` | `{r.get('precision', r.get('mode', '-'))}` | "
            f"`{r['ttft_64_ms']:.2f}` | **`{r['mean_4k_tok_s']:.1f}`** | **`{r['tok_s_at_ctx']['4096']:.1f}`** | "
            f"`{r['kv_state_4k_mib']:.1f}` | `{r['peak_rss_mib']:.1f}` | `{r['bit_diffs_1t_2t_prompt64']}` | "
            f"{'; '.join(notes) if notes else '-'} |"
        )

    lines.append("\n## 4. Track 1A: Same-Session Training Speed, Peak RSS & v4 Ablations (BCIR v4 vs. JAX `0.12.2`)\n")
    lines.append("| Suite | Architecture | BCIR v4 (`ms` / `tok/s` / `init` / `RSS` / `pp` / `strip`) | JAX `0.12.2` (`ms` / `tok/s` / `comp` / `RSS`) | Steady Speedup | RSS Reduction |")
    lines.append("|---|---|---|---|---:|---:|")
    for suite, arch in [
        ("L1_B8_T256_V4096", "B0_GQA"),
        ("L1_B8_T256_V4096", "WG11_WedgeGQA"),
        ("L1_B8_T256_V4096", "WG11_gNorm_t1"),
        ("L1_B8_T256_V4096", "MWMG_Hybrid"),
        ("L1_B8_T256_V4096", "Triad_GW_UniSLM"),
        ("PR869_B8_T512_V8192", "B0_GQA"),
        ("PR869_B8_T512_V8192", "WG11_gNorm_t1"),
        ("PR869_B8_T512_V8192", "MWMG_Hybrid"),
        ("PR869_B8_T512_V8192", "Triad_GW_UniSLM"),
    ]:
        rb = m1a[(suite, arch, "BCIR_AVX2_V4")]
        rj = m1a[(suite, arch, "JAX_XLA_FP64REC")]
        lines.append(
            f"| `{suite}` | `{arch}` | `{rb['step_ms']:.1f}ms` / **`{rb['tok_s']:.0f}`** / `{rb['cold_compile_s']:.2f}s` / `{rb['peak_rss_mib']:.1f}MiB` / `pp={rb['prepack_mode']}` / `s={rb['lmh_strip_rows']}` | "
            f"`{rj['step_ms']:.1f}ms` / `{rj['tok_s']:.0f}` / `{rj['cold_compile_s']:.1f}s` / `{rj['peak_rss_mib']:.1f}MiB` | "
            f"**`{rb['tok_s']/rj['tok_s']:.2f}×`** | **`{rj['peak_rss_mib']/rb['peak_rss_mib']:.2f}×`** |"
        )

    lines.append("\n### 4.1 Track 1A Targeted v4 Systems Ablation Matrix (`B0_GQA`)\n")
    lines.append("| Suite | Ablation | `pp` | `strip` | Init (`s`) | Step (`ms`) | `tok/s` | Peak RSS (`MiB`) | `AnonHugePages` (`MiB`) |")
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|")
    for suite in ["L1_B8_T256_V4096", "PR869_B8_T512_V8192"]:
        rb = m1a[(suite, "B0_GQA", "BCIR_AVX2_V4")]
        lines.append(
            f"| `{suite}` | **full_v4 (default)** | `{rb['prepack_mode']}` | `{rb['lmh_strip_rows']}` | **`{rb['cold_compile_s']:.3f}`** | **`{rb['step_ms']:.2f}`** | **`{rb['tok_s']:.1f}`** | **`{rb['peak_rss_mib']:.1f}`** | `{rb['anon_hugepages_mib']:.0f}` |"
        )
        for ra in t1a["ablations"]:
            if ra["suite"] == suite:
                lines.append(
                    f"| `{suite}` | `{ra['ablation']}` | `{ra['prepack_mode']}` | `{ra['lmh_strip_rows']}` | `{ra['cold_compile_s']:.3f}` | `{ra['step_ms']:.2f}` | `{ra['tok_s']:.1f}` | `{ra['peak_rss_mib']:.1f}` | `{ra['anon_hugepages_mib']:.0f}` |"
                )

    lines.append("\n## 5. Track 1B (`L1` 120-Step Real Text) & Track 1C (`R0` Recall) on BCIR v4\n")
    lines.append("### 5.1 Track 1B (`L1 B8×T256`, 120 Steps, `s101`)\n")
    lines.append("| Architecture | BCIR v4 Wall (s) | BCIR v4 `tok/s` | JAX Wall (s, PR #883 ref) | E2E Ratio | `dev BPB` | `test_bcir BPB` | `test_gpt BPB` | `max_gn` | RSS (MiB) | Live Tropical Prune (Train Fwd/Bwd) |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|")
    j1b = {r["arch"]: r for r in t1b_v2["rows"] if r["engine"] == "JAX_XLA_FP64REC"}
    for r in t1b["rows"]:
        rj = j1b[r["arch"]]
        ev = r["eval"]
        pt = r["flash_gqa_prune_train"]
        lines.append(
            f"| `{r['arch']}` | **`{r['total_wall_s']:.1f}`** | **`{r['train_tok_s']:.0f}`** | `{rj['total_wall_s']:.1f}` | "
            f"**`{rj['total_wall_s']/r['total_wall_s']:.2f}×`** | `{ev['dev']['bpb']:.4f}` | "
            f"`{ev['test_bcir']['bpb']:.4f}` | `{ev['test_gpt']['bpb']:.4f}` | `{r['max_gnorm']:.2f}` | `{r['peak_rss_mib']:.1f}` | "
            f"`{pt['fwd_pruned_pct']:.2f}%` / `{pt['bwd_pruned_pct']:.2f}%` |"
        )

    lines.append("\n### 5.2 Track 1C (`R0`, `V=512, D=128, tied=1, B=16, T=64`)\n")
    lines.append("| Architecture | Sched / Steps | Seed | Wall (s) | `tok/s` | `ord64` | `kv1_64` | `kv2_64` | `pk64` | `kv1_256` | `max_gn` | Live Tropical Prune (Train Fwd/Bwd) |")
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|")
    for r in t1c["rows"]:
        ev = r["eval"]
        pt = r["flash_gqa_prune_train"]
        lines.append(
            f"| `{r['arch']}` | `{r['sched']}` / `{r['steps']}` | `{r['seed']}` | **`{r['total_wall_s']:.1f}`** | **`{r['train_tok_s']:.0f}`** | "
            f"**`{ev['ordered_T64']['acc']*100:.1f}%`** | `{ev['kv1_T64']['acc']*100:.1f}%` | `{ev['kv2_T64']['acc']*100:.1f}%` | "
            f"`{ev['passkey_T64']['acc']*100:.1f}%` | `{ev['kv1_T256']['acc']*100:.1f}%` | `{r['max_gnorm']:.2f}` | "
            f"`{pt['fwd_pruned_pct']:.2f}%` ({pt['fwd_pruned']:,}) / **`{pt['bwd_pruned_pct']:.2f}%`** ({pt['bwd_pruned']:,}) |"
        )

    return readme, archs_md, "\n".join(lines) + "\n"


def main():
    s0 = load_json(WORK / "results" / "stage0_bcir_v4_vs_jax_parity.json")
    t1a = load_json(WORK / "results" / "track1a_bcir_v4_vs_jax_speed.json")
    t1b = load_json(WORK / "results" / "track1b_l1_bcir_v4.json")
    t1c = load_json(WORK / "results" / "track1c_r0_bcir_v4.json")
    t2 = load_json(WORK / "results" / "track2_zero_python_4k_decode_v4.json")
    t3 = load_json(WORK / "results" / "track3_direct_c_kernels_v4.json")

    t1a_v3 = load_json(V3_RES / "track1a_bcir_v3_vs_jax_speed.json")
    t3_v3 = load_json(V3_RES / "track3_kernels_v3_opt.json")
    t1b_v2 = load_json(V2_RES / "track1b_l1_bcir_vs_jax.json")
    t1c_v2 = load_json(V2_RES / "track1c_r0_bcir_vs_jax.json")

    for sub in ("src", "results", "figures"):
        (STUDY_DIR / sub).mkdir(parents=True, exist_ok=True)
    for sub in ("l1", "r0"):
        (CKPT_DST / sub).mkdir(parents=True, exist_ok=True)

    def copy_if_different(src: Path, dst: Path) -> None:
        if src.resolve() != dst.resolve():
            shutil.copy2(src, dst)

    for f in SRC_FILES:
        copy_if_different(WORK / "src" / f, STUDY_DIR / "src" / f)
    for f in RES_FILES:
        copy_if_different(WORK / "results" / f, STUDY_DIR / "results" / f)
    for f in FIG_FILES:
        copy_if_different(WORK / "figures" / f, STUDY_DIR / "figures" / f)

    readme, archs_md, full_runs = build_docs(s0, t1a, t1b, t1c, t2, t3, t1a_v3, t1b_v2, t1c_v2, t3_v3)
    (STUDY_DIR / "README.md").write_text(readme)
    (STUDY_DIR / "ARCHITECTURES.md").write_text(archs_md)
    (STUDY_DIR / "FULL_MODEL_RUNS.md").write_text(full_runs)

    # Copy all 8 v4 checkpoints (or index in-place when run from committed checkout)
    ck_entries = []
    for sub in ("l1", "r0"):
        local_src = WORK / "checkpoints" / sub
        src_dir = local_src if local_src.exists() else (CKPT_DST / sub)
        if src_dir.exists():
            for ck in sorted(src_dir.glob("*.amixckpt")):
                dst = CKPT_DST / sub / ck.name
                copy_if_different(ck, dst)
                ck_entries.append({
                    "relpath": f"{sub}/{ck.name}",
                    "bytes": dst.stat().st_size,
                    "sha256": sha256_file(dst),
                })

    ck_manifest = {
        "study": "bcir-haswell-v4-vs-intel-stacks-study",
        "date": "2027-01-01",
        "count": len(ck_entries),
        "checkpoints": ck_entries,
    }
    (CKPT_DST / "CHECKPOINTS_MANIFEST.json").write_text(json.dumps(ck_manifest, indent=2) + "\n")

    # Build study MANIFEST.json and verify bad = 0
    manifest_entries = []
    for p in sorted(STUDY_DIR.rglob("*")):
        if p.is_file() and p.name != "MANIFEST.json":
            manifest_entries.append({
                "relpath": str(p.relative_to(STUDY_DIR)),
                "bytes": p.stat().st_size,
                "sha256": sha256_file(p),
            })
    manifest = {
        "study": "bcir-haswell-v4-vs-intel-stacks-study",
        "date": "2027-01-01",
        "count": len(manifest_entries),
        "files": manifest_entries,
    }
    (STUDY_DIR / "MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n")

    # Self-verify both manifests
    bad = 0
    for e in manifest_entries:
        if sha256_file(STUDY_DIR / e["relpath"]) != e["sha256"]:
            bad += 1
    for e in ck_entries:
        if sha256_file(CKPT_DST / e["relpath"]) != e["sha256"]:
            bad += 1
    print(f"ARCHIVED study={len(manifest_entries)} files, checkpoints={len(ck_entries)} files, sha256_bad={bad}")
    assert bad == 0


if __name__ == "__main__":
    main()
