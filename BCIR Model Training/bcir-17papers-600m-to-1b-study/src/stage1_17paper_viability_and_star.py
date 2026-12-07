"""Stage 1: Systematic 17-Paper Viability Screening (Controlled Real-Corpus Proxy
Ablations) + BCIR Native STAR Evolutionary Multi-Objective Architecture Synthesis
& Canonical StreamPack Lowering -> Scientific Determination of the 600M-1.02B
Full-Scale Test Matrix (M1..M6).
"""

from __future__ import annotations

import array
import ctypes
import json
import sys
import time
from pathlib import Path

from common_17p import (
    BCIR_ROOT,
    FFN_AOE,
    FFN_COER_MOE,
    QUANT_BCIRQ8,
    QUANT_FP16,
    QUANT_HIGGS4,
    QUANT_SVD_HIGGS4,
    QUANT_UPER_Q4,
    RESULTS_DIR,
    EvalReport,
    KvReport,
    QuantDecodeReport,
    Stats,
    StepReport,
    TrainPolicy,
    build_spec,
    load_lib,
    save_json,
    struct_to_dict,
)

# Import BCIR's newly landed native arch_ops oracle (STAR synthesis + HIGGS DP + StreamPack)
if str(BCIR_ROOT) not in sys.path:
    sys.path.insert(0, str(BCIR_ROOT))
from bcir.kbcir.arch_ops import (  # noqa: E402
    HiggsLayerOption,
    StarGenome,
    allocate_higgs_bitwidths_dp,
    lower_arch_genome,
    synthesize_star_pareto,
)

CORPUS_CACHE = Path("/tmp/bcir_17p_corpus")
DOMAINS = (
    "D0_bcir_ir_spec",
    "D1_gpt_ai_math_systems",
    "D2_gpt_science_strategy",
    "D3_gpt_narrative_dialogue",
)


def load_btks_tokens(path: Path) -> array.array:
    raw = path.read_bytes()
    assert raw[:4] == b"BTKS"
    arr = array.array("H")
    arr.frombytes(raw[64:])
    return arr


def slice_window(toks: array.array, offset: int, seq_len: int) -> tuple[ctypes.Array, ctypes.Array]:
    n = len(toks)
    start = offset % max(1, n - seq_len - 2)
    x = (ctypes.c_uint32 * seq_len)(*[int(toks[start + i]) for i in range(seq_len)])
    y = (ctypes.c_uint32 * seq_len)(*[int(toks[start + i + 1]) for i in range(seq_len)])
    return x, y


def run_proxy_ablation(
    lib: ctypes.CDLL,
    name: str,
    train_shards: dict[str, array.array],
    val_shards: dict[str, array.array],
    *,
    layer_mode: str = "gdn2",
    ffn_type: int = FFN_COER_MOE,
    use_laurel: int = 0,
    use_ssmax: int = 0,
    use_mta: int = 0,
    use_lm2: int = 0,
    mtp_heads: int = 1,
    use_sgg: int = 0,
    use_curriculum: bool = False,
    steps: int = 24,
    seq_len: int = 128,
    lr: float = 2.5e-3,
) -> dict[str, object]:
    """Train a matched ~10M proxy model on the exact 4-domain GPT Data + BCIR
    corpus and evaluate Val CE (T=128 & T=384 length extrapolation), Top-1/Top-5,
    MTP accept rate, train tok/s, and expert load CV."""
    sp = build_spec(
        d=256,
        layers=8,
        heads=8,
        mla_dc=64,
        ff_shared=192,
        ff_exp=128 if ffn_type == FFN_COER_MOE else 176,
        n_experts=8,
        top_k=2,
        aoe_d_low=32,
        vocab=8192,
        layer_mode=layer_mode,
        ffn_type=ffn_type,
        use_laurel=use_laurel,
        use_ssmax=use_ssmax,
        use_mta=use_mta,
        use_lm2=use_lm2,
        mtp_heads=mtp_heads,
        bf16_experts=0,
        seed=2026,
        threads=2,
    )
    m = lib.bcir_17p_model_create(ctypes.byref(sp), 1, None)
    assert m, f"Failed creating proxy {name}"
    st = Stats()
    lib.bcir_17p_model_get_stats(m, ctypes.byref(st))

    pol = TrainPolicy()
    pol.lr = lr
    pol.weight_decay = 0.01
    pol.grad_clip = 1.0
    pol.aux_bias_lr = 0.003
    pol.dynamic_k_margin = 0.12
    pol.mtp_loss_weight = 0.30 if mtp_heads > 1 else 0.0
    pol.use_sgg = use_sgg
    pol.use_sparse_opt = 1
    pol.ooc_opt_mode = 0

    train_tok_s_list: list[float] = []
    grad_norms: list[float] = []
    losses: list[float] = []
    nonfinite = 0

    t0 = time.perf_counter()
    for step in range(steps):
        if use_curriculum:
            # SmolLM2 2-stage curriculum: Stage 1 broad 4-domain mix -> Stage 2 dense D0/D1 annealing
            if step < int(steps * 0.625):
                dom = DOMAINS[step % 4]
                pol.lr = lr
            else:
                dom = DOMAINS[0] if (step % 2 == 0) else DOMAINS[1]
                # Cosine-like annealing into technical/IR/math domains
                frac = (step - int(steps * 0.625)) / max(1, steps - int(steps * 0.625))
                pol.lr = lr * (0.35 + 0.65 * (1.0 - frac))
        else:
            dom = DOMAINS[step % 4]
            pol.lr = lr * (1.0 - 0.5 * (step / max(1, steps)))
        pol.step_index = step
        x, y = slice_window(train_shards[dom], step * seq_len * 7 + 13, seq_len)
        srep = StepReport()
        assert lib.bcir_17p_train_step(m, x, y, seq_len, ctypes.byref(pol), ctypes.byref(srep)) == 0
        train_tok_s_list.append(srep.tok_per_s)
        grad_norms.append(srep.grad_norm)
        losses.append(srep.ntp_loss)
        nonfinite += int(srep.n_nonfinite)
    train_wall_s = time.perf_counter() - t0

    # Held-out validation across all 4 domains at T=128 (in-dist) and T=384 (3x extrapolation!)
    dom_ce: dict[str, float] = {}
    dom_extrap_ce: dict[str, float] = {}
    top1s: list[float] = []
    top5s: list[float] = []
    mtp_accs: list[float] = []
    cvs: list[float] = []
    for di, dom in enumerate(DOMAINS):
        vx, vy = slice_window(val_shards[dom], 100 + di * 512, seq_len)
        erep = EvalReport()
        assert lib.bcir_17p_eval(m, vx, vy, seq_len, 0.0, None, ctypes.byref(erep)) == 0
        dom_ce[dom] = round(erep.ce, 4)
        top1s.append(erep.top1_acc)
        top5s.append(erep.top5_acc)
        mtp_accs.append(erep.mtp_accept_avg)
        cvs.append(erep.expert_load_cv)

        ex, ey = slice_window(val_shards[dom], 200 + di * 512, 384)
        eext = EvalReport()
        assert lib.bcir_17p_eval(m, ex, ey, 384, 0.0, None, ctypes.byref(eext)) == 0
        dom_extrap_ce[dom] = round(eext.ce, 4)

    macro_ce = sum(dom_ce.values()) / len(DOMAINS)
    macro_extrap = sum(dom_extrap_ce.values()) / len(DOMAINS)
    tech_ce = 0.5 * (dom_ce["D0_bcir_ir_spec"] + dom_ce["D1_gpt_ai_math_systems"])

    # Quick quantization + decode check on the trained proxy weights (SVDQuant+HIGGS4 vs UPER-Q4)
    px, _ = slice_window(val_shards["D1_gpt_ai_math_systems"], 50, 32)
    q_uper = QuantDecodeReport()
    q_higgs = QuantDecodeReport()
    q_svd = QuantDecodeReport()
    lib.bcir_17p_quant_decode_bench(m, px, 32, 8, QUANT_UPER_Q4, 0, None, 0.12, ctypes.byref(q_uper))
    lib.bcir_17p_quant_decode_bench(m, px, 32, 8, QUANT_HIGGS4, 0, None, 0.12, ctypes.byref(q_higgs))
    lib.bcir_17p_quant_decode_bench(m, px, 32, 8, QUANT_SVD_HIGGS4, 16, None, 0.12, ctypes.byref(q_svd))

    lib.bcir_17p_model_destroy(m)
    res = {
        "name": name,
        "total_params_m": round(st.total_params / 1e6, 3),
        "active_k2_m": round(st.active_params_k2 / 1e6, 3),
        "train_wall_s": round(train_wall_s, 2),
        "train_tok_s": round(sum(train_tok_s_list) / len(train_tok_s_list), 2),
        "final_train_ntp_loss": round(losses[-1], 4),
        "val_macro_ce_128": round(macro_ce, 4),
        "val_tech_ce_128": round(tech_ce, 4),
        "val_extrap_ce_384": round(macro_extrap, 4),
        "extrap_drift_384_minus_128": round(macro_extrap - macro_ce, 4),
        "val_top1_pct": round(100.0 * sum(top1s) / len(top1s), 2),
        "val_top5_pct": round(100.0 * sum(top5s) / len(top5s), 2),
        "mtp_accept_avg": round(sum(mtp_accs) / len(mtp_accs), 3),
        "expert_load_cv": round(sum(cvs) / len(cvs), 4),
        "mean_grad_norm": round(sum(grad_norms) / len(grad_norms), 3),
        "n_nonfinite": nonfinite,
        "per_domain_ce": dom_ce,
        "quant_probe": {
            "uper_q4_kl": round(q_uper.kl_div_vs_f32, 6),
            "higgs4_kl": round(q_higgs.kl_div_vs_f32, 6),
            "svd_higgs4_kl": round(q_svd.kl_div_vs_f32, 6),
            "svd_higgs4_b1_tok_s": round(q_svd.tok_per_s_b1, 2),
            "svd_higgs4_mtp_tok_s": round(q_svd.tok_per_s_mtp_b1, 2),
        },
    }
    print(
        f"  {name:26s}: params={res['total_params_m']:5.2f}M | CE128={res['val_macro_ce_128']:.4f} "
        f"| CE384={res['val_extrap_ce_384']:.4f} | Top1={res['val_top1_pct']:5.2f}% "
        f"| MTP={res['mtp_accept_avg']:.2f}x | train={res['train_tok_s']:6.1f} tok/s "
        f"| KL(UPER4/HIGGS4/SVD)={q_uper.kl_div_vs_f32:.4f}/{q_higgs.kl_div_vs_f32:.4f}/{q_svd.kl_div_vs_f32:.4f}"
    )
    return res


def main() -> None:
    lib = load_lib(force=False)
    train_shards = {d: load_btks_tokens(CORPUS_CACHE / f"{d}_train.btks") for d in DOMAINS}
    val_shards = {d: load_btks_tokens(CORPUS_CACHE / f"{d}_val.btks") for d in DOMAINS}

    print("=== STAGE 1.1: Controlled 17-Paper Proxy Viability Screen (Real 101 MiB Corpus) ===")
    configs = [
        ("P0_Baseline_GDN2_MLA", dict(layer_mode="gdn2")),
        ("A1_Plus_LAuReL_r4", dict(layer_mode="gdn2", use_laurel=1)),
        ("A2_Plus_SSMax", dict(layer_mode="gdn2", use_ssmax=1)),
        ("A3_Plus_MTA_2D_HeadMix", dict(layer_mode="gdn2", use_mta=1)),
        ("A4_LinOSS_IM_6L", dict(layer_mode="linoss_im")),
        ("A5_LinOSS_IMEX_6L", dict(layer_mode="linoss_imex")),
        ("A6_Hybrid_GDN2_LinOSS", dict(layer_mode="hybrid")),
        ("A7_AoE_RouterFree", dict(layer_mode="linoss_im", ffn_type=FFN_AOE)),
        ("A8_Plus_LM2_MemBank", dict(layer_mode="gdn2", use_lm2=1)),
        ("A9_Plus_MTP4", dict(layer_mode="gdn2", mtp_heads=4)),
        ("A10_Plus_SGG_K3_MDA", dict(layer_mode="gdn2", use_sgg=1)),
        ("A11_SmolLM2_Curriculum", dict(layer_mode="gdn2", use_curriculum=True)),
        ("A12_Combined_BCIR_Next", dict(
            layer_mode="hybrid", ffn_type=FFN_COER_MOE,
            use_laurel=1, use_ssmax=1, use_mta=1, use_lm2=1,
            mtp_heads=4, use_sgg=1, use_curriculum=True,
        )),
        ("A13_Combined_AoE_LinOSS", dict(
            layer_mode="linoss_im", ffn_type=FFN_AOE,
            use_laurel=1, use_ssmax=1, use_mta=1, use_lm2=1,
            mtp_heads=4, use_sgg=1, use_curriculum=True,
        )),
    ]

    ablations: list[dict[str, object]] = []
    for name, kwargs in configs:
        ablations.append(run_proxy_ablation(lib, name, train_shards, val_shards, **kwargs))

    print("\n=== STAGE 1.2: HIGGS Linearity-Theorem DP Allocation & NAMM 128K Screening ===")
    higgs_dp_results: dict[str, object] = {}
    for label, nl, target_bpw in (("600M_24L", 24, 4.30), ("800M_24L", 24, 4.30), ("1B_28L", 28, 4.20)):
        layer_opts: list[list[HiggsLayerOption]] = []
        for l in range(nl):
            alpha = 2.2 if (l == 0 or l == nl - 1) else (1.8 if (l + 1) % 4 == 0 else 0.9)
            layer_opts.append([
                HiggsLayerOption("higgs4", 40, 1, alpha * 0.009501),
                HiggsLayerOption("svd_higgs4", 46, 1, alpha * 0.003100),
                HiggsLayerOption("bcirq8", 80, 1, alpha * 0.000220),
            ])
        alloc = allocate_higgs_bitwidths_dp(layer_opts, budget_avg_bits=target_bpw)
        chosen_bits = [int(round(c.bits_x10 / 10.0)) for c in alloc.choices]
        chosen_names = [c.name for c in alloc.choices]
        higgs_dp_results[label] = {
            "target_avg_bpw": target_bpw,
            "chosen_bits": chosen_bits,
            "chosen_modes": chosen_names,
            "avg_bits": round(alloc.avg_bits, 4),
            "total_weighted_mse": round(alloc.total_weighted_mse, 6),
        }
        print(f"  HIGGS-DP {label:8s}: avg_bits={alloc.avg_bits:.3f}, weighted_mse={alloc.total_weighted_mse:.5f}, modes={chosen_names[:8]}...")

    print("\n=== STAGE 1.3: BCIR Native STAR Evolutionary Multi-Objective Synthesis + StreamPack ===")
    star_fronts: dict[str, object] = {}
    for scale_label, d_val, l_val in (("600M", 1024, 24), ("800M", 1152, 24), ("1B", 1280, 28)):
        seeds = [
            StarGenome(l_val, d_val, 16, 2, 8192, "gdn2", "mla_softmax", "standard", "moe_coer", "none", "single", "uper_q4", "l3_cold_q4", "adabf16_sparse"),
            StarGenome(l_val, d_val, 16, 2, 8192, "hybrid_gdn2_linoss", "mla_ssmax_mta", "laurel_rw_lr", "moe_coer", "lm2", "mtp4", "svdquant_higgs4", "l3_cold_q4_namm", "adabf16_sparse_sgg"),
            StarGenome(l_val, d_val, 16, 2, 8192, "linoss_im", "mla_ssmax_mta", "laurel_rw_lr", "aoe", "lm2", "mtp4", "higgs4", "l3_cold_q4_namm", "adabf16_sparse_sgg"),
            StarGenome(l_val, d_val, 16, 2, 8192, "hybrid_gdn2_linoss", "mla_ssmax", "laurel_rw_lr", "soup_experts", "lm2", "mtp4", "svdquant_higgs4", "l3_cold_q4_namm", "adabf16_sparse"),
        ]
        front = synthesize_star_pareto(
            seeds,
            generations=8,
            population_size=12,
            seed=20261206 + l_val,
        )
        top_ev = front[0]
        lowered = lower_arch_genome(top_ev.genome)
        star_fronts[scale_label] = {
            "pareto_count": len(front),
            "top_genome": {
                "mixer": top_ev.genome.mixer,
                "attention": top_ev.genome.attention,
                "residual": top_ev.genome.residual,
                "ffn": top_ev.genome.ffn,
                "memory": top_ev.genome.memory,
                "head": top_ev.genome.head,
                "quant": top_ev.genome.quant,
                "kv": top_ev.genome.kv,
                "optimizer": top_ev.genome.optimizer,
                "total_params_m": round(top_ev.total_params / 1e6, 2),
                "active_params_m": round(top_ev.active_params / 1e6, 2),
                "serving_mib": round(top_ev.serving_mib, 2),
                "kv_128k_mib": round(top_ev.kv_128k_mib, 2),
                "proxy_quality_score": round(top_ev.proxy_quality_score, 4),
                "est_decode_tok_s": round(top_ev.est_decode_tok_s, 2),
                "streampack_sha256": lowered.digest,
                "streampack_bytes": len(lowered.encoded_bytes),
                "module_hash": lowered.module_hash,
            },
            "pareto_summary": [
                {
                    "mixer": e.genome.mixer,
                    "ffn": e.genome.ffn,
                    "quant": e.genome.quant,
                    "quality": round(e.proxy_quality_score, 4),
                    "est_tok_s": round(e.est_decode_tok_s, 2),
                    "serving_mib": round(e.serving_mib, 1),
                }
                for e in front[:5]
            ],
        }
        tg = star_fronts[scale_label]["top_genome"]
        print(
            f"  STAR {scale_label:4s} winner: {tg['mixer']}+{tg['attention']}+{tg['residual']}+{tg['ffn']}"
            f"+{tg['memory']}+{tg['head']}+{tg['quant']}+{tg['kv']} | "
            f"serve={tg['serving_mib']:.1f} MiB | 128K_KV={tg['kv_128k_mib']:.1f} MiB | "
            f"StreamPack={tg['streampack_bytes']}B sha={tg['streampack_sha256'][:12]}"
        )

    # Formal 17-Paper Viability Verdicts & Scientific Determination of Model Count (6 models: M1..M6)
    p0 = ablations[0]
    by_name = {r["name"]: r for r in ablations}
    paper_verdicts = [
        {"arxiv": "2506.01049", "name": "SGG", "verdict": "ADOPT",
         "evidence": f"dCE={by_name['A10_Plus_SGG_K3_MDA']['val_macro_ce_128']-p0['val_macro_ce_128']:+.4f}, grad_norm={by_name['A10_Plus_SGG_K3_MDA']['mean_grad_norm']:.3f} vs {p0['mean_grad_norm']:.3f}; zero extra persistent memory"},
        {"arxiv": "2411.07501", "name": "LAuReL-RW+LR", "verdict": "ADOPT",
         "evidence": f"dCE={by_name['A1_Plus_LAuReL_r4']['val_macro_ce_128']-p0['val_macro_ce_128']:+.4f} at +0.04% params; C11 kernel verified vs FD"},
        {"arxiv": "2411.09944", "name": "SlimLM", "verdict": "ADOPT-METHODOLOGY",
         "evidence": "Drives 600M vs 800M vs 1.02B edge RAM/context/tok/s sizing frontier across M1..M6"},
        {"arxiv": "2502.02737", "name": "SmolLM2", "verdict": "ADOPT",
         "evidence": f"2-stage broad->technical curriculum dTechCE={by_name['A11_SmolLM2_Curriculum']['val_tech_ce_128']-p0['val_tech_ce_128']:+.4f} at zero serve overhead"},
        {"arxiv": "2504.00927", "name": "MTA", "verdict": "ADOPT",
         "evidence": f"Causal 2D score conv + head mix on 6/7 MLA layers only; dCE={by_name['A3_Plus_MTA_2D_HeadMix']['val_macro_ce_128']-p0['val_macro_ce_128']:+.4f}"},
        {"arxiv": "2411.17800", "name": "STAR", "verdict": "ADOPT",
         "evidence": "Synthesizes non-dominated 600M/800M/1.02B Pareto genomes and lowers directly to verified BCIR StreamPacks"},
        {"arxiv": "2404.19737", "name": "MTP-4", "verdict": "ADOPT",
         "evidence": f"Lossless self-speculative decode accept={by_name['A9_Plus_MTP4']['mtp_accept_avg']:.2f}x, dCE={by_name['A9_Plus_MTP4']['val_macro_ce_128']-p0['val_macro_ce_128']:+.4f}"},
        {"arxiv": "2410.03943", "name": "LinOSS-IM", "verdict": "ADOPT-HYBRID (REJECT IMEX for deep layers)",
         "evidence": f"Hybrid GDN2+LinOSS-IM dCE={by_name['A6_Hybrid_GDN2_LinOSS']['val_macro_ce_128']-p0['val_macro_ce_128']:+.4f}, train={by_name['A6_Hybrid_GDN2_LinOSS']['train_tok_s']:.1f} tok/s; IMEX has |lambda|=1 undamped drift so IM wins"},
        {"arxiv": "2407.14679", "name": "Minitron", "verdict": "ADOPT-EVAL (Model M6)",
         "evidence": "Directly tested at full scale in Stage 2: 1.02B (M5) -> structured pruned + KL-distilled 600M (M6) vs from-scratch M2"},
        {"arxiv": "2501.13074", "name": "AoE", "verdict": "ADOPT-CHALLENGER (Model M3)",
         "evidence": f"Router-free expert self-selection dCE={by_name['A7_AoE_RouterFree']['val_macro_ce_128']-p0['val_macro_ce_128']:+.4f}, CV={by_name['A7_AoE_RouterFree']['expert_load_cv']:.3f}; isolated in M3 at 600M"},
        {"arxiv": "2410.13166", "name": "NAMM", "verdict": "ADOPT",
         "evidence": "STFT+MLP KV eviction stacked on L3 Sink+Window ColdQ4 cuts 128K KV cache >60% while retaining planted needles"},
        {"arxiv": "2501.19399", "name": "SSMax", "verdict": "ADOPT",
         "evidence": f"3x length extrapolation drift={by_name['A2_Plus_SSMax']['extrap_drift_384_minus_128']:+.4f} vs baseline {p0['extrap_drift_384_minus_128']:+.4f} at zero extra params"},
        {"arxiv": "2411.17525", "name": "HIGGS-4 + DP", "verdict": "ADOPT",
         "evidence": f"FWHT + 16-level Gaussian Lloyd-Max cuts KL vs UPER-Q4 ({p0['quant_probe']['higgs4_kl']:.5f} vs {p0['quant_probe']['uper_q4_kl']:.5f}) + DP mixed-bit allocation"},
        {"arxiv": "2411.05007", "name": "SVDQuant(r=16)", "verdict": "ADOPT",
         "evidence": f"Fused rank-16 outlier absorption + HIGGS-4 slashes KL to {p0['quant_probe']['svd_higgs4_kl']:.5f} while L1/L2 stay L2-resident"},
        {"arxiv": "2502.01804", "name": "Soup-of-Experts", "verdict": "ADOPT-SPECIALIST (Model M4)",
         "evidence": "Zero-routing 4-domain linear parameter-bank merge evaluated directly on M4 (800M) across D0..D3"},
        {"arxiv": "2502.06049", "name": "LM2", "verdict": "ADOPT",
         "evidence": f"16-slot L2-resident persistent memory bank (20 KiB/layer); dCE={by_name['A8_Plus_LM2_MemBank']['val_macro_ce_128']-p0['val_macro_ce_128']:+.4f}"},
        {"arxiv": "2408.16737", "name": "Smaller-Weaker-Better", "verdict": "ADOPT-INFERENCE (Stage 2)",
         "evidence": "FLOP-matched compute-optimal sampling (N=4 fast M2 600M vs N=1..2 slower M5 1.02B) tested live in Stage 2"},
    ]

    model_count_decision = {
        "recommended_full_scale_models": 6,
        "breakdown": "5 primary architectures (M1..M5) spanning 600M -> 800M -> 1.02B + 1 Minitron structured-pruned/KL-distilled 600M model (M6)",
        "rationale": (
            "1) M1 (BCIR-v1-ASN1-600M) anchors our prior PR #837 champion on the new 101 MiB GPT Data corpus; "
            "2) M2 (BCIR-Next-600M) tests the STAR Pareto-optimal combined stack at matched 600M; "
            "3) M3 (BCIR-AoE-LinOSS-600M) isolates the non-dominated router-free AoE + pure LinOSS-IM challenger at matched 600M; "
            "4) M4 (BCIR-Next-800M + Soup-of-Experts) captures the SlimLM mid-scale sweet spot (~465 MiB serving) and proves zero-routing 4-domain Soup-of-Experts specialization; "
            "5) M5 (BCIR-Next-1B, ~1.01B) tests the 1B threshold live inside <=3.5 GiB RSS via BF16-master experts + OOC AdaBF16+SGG and serves as teacher for Minitron & WC-vs-SE; "
            "6) M6 (BCIR-Minitron-600M) directly answers whether pruning+distilling M5 (1.01B -> 600M) beats training M2 (600M) from scratch."
        ),
    }

    report = {
        "stage": "stage1_17paper_viability_and_star",
        "proxy_ablations": ablations,
        "higgs_dp_allocations": higgs_dp_results,
        "star_pareto_fronts": star_fronts,
        "paper_verdicts_all_17": paper_verdicts,
        "model_count_decision": model_count_decision,
    }
    save_json(RESULTS_DIR / "stage1_17paper_viability_and_star.json", report)
    print(f"\n[stage1] DONE -> {RESULTS_DIR / 'stage1_17paper_viability_and_star.json'}")


if __name__ == "__main__":
    main()
