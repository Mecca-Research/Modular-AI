"""Stage 1: Controlled 17-Paper Proxy Viability Validation (Exact Reverse-Mode AD,
~14M Proxies on Real 98.9 MiB 4-Domain Corpus) + HIGGS Linearity-Theorem DP
Allocation + BCIR Native STAR Evolutionary Synthesis & StreamPack Lowering.

Audit-hardened v2:
  - Uses exact reverse-mode VJPs across GDN-2, LinOSS-IM/IMEX, MLA+RoPE+SSMax+MTA+LM2,
    LAuReL-RW+LR, COER-MoE, AoE, and MTP-4 (verified by finite differences in Stage 0).
  - Evaluates 16 non-overlapping held-out windows (4x4 domains, 2,048 tokens) at T=128
    plus 4 held-out 3x extrapolation windows at T=384 (1,536 tokens).
  - Measures true held-out CE/PPL quantization deltas and real drafted-continuation
    MTP-4 acceptance (zero surrogate probes, zero KL-derived PPL deltas).
"""

from __future__ import annotations

import array
import ctypes
import math
import sys
import time
from pathlib import Path

from common_17p import (
    BCIR_ROOT,
    FFN_AOE,
    FFN_COER_MOE,
    QUANT_HIGGS4,
    QUANT_SVD_HIGGS4,
    QUANT_UPER_Q4,
    RESULTS_DIR,
    EvalReport,
    QuantDecodeReport,
    Stats,
    StepReport,
    TrainPolicy,
    build_spec,
    load_lib,
    save_json,
)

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


def build_eval_pack(
    val_shards: dict[str, array.array], n_per_dom: int, seq_len: int
) -> tuple[ctypes.Array, ctypes.Array, int]:
    """Pack non-overlapping held-out windows across all 4 domains."""
    n_win = n_per_dom * len(DOMAINS)
    xs = (ctypes.c_uint32 * (n_win * seq_len))()
    ys = (ctypes.c_uint32 * (n_win * seq_len))()
    widx = 0
    for di, dom in enumerate(DOMAINS):
        toks = val_shards[dom]
        n = len(toks)
        stride = max(seq_len + 8, (n - seq_len - 16) // max(1, n_per_dom + 1))
        for k in range(n_per_dom):
            start = (128 + di * 64 + k * stride) % max(1, n - seq_len - 2)
            base = widx * seq_len
            for i in range(seq_len):
                xs[base + i] = int(toks[start + i])
                ys[base + i] = int(toks[start + i + 1])
            widx += 1
    return xs, ys, n_win


def run_proxy_ablation(
    lib: ctypes.CDLL,
    name: str,
    train_shards: dict[str, array.array],
    val_shards: dict[str, array.array],
    quant_xs: ctypes.Array,
    quant_ys: ctypes.Array,
    quant_nwin: int,
    quant_seq: int,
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
    run_quant_probe: bool = False,
) -> dict[str, object]:
    """Train a matched ~14M proxy model with exact AD on the 4-domain corpus and
    evaluate on 16 held-out T=128 windows + 4 T=384 extrapolation windows."""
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
    pol.freeze_experts = 0

    train_tok_s_list: list[float] = []
    grad_norms: list[float] = []
    losses: list[float] = []
    nonfinite = 0

    t0 = time.perf_counter()
    for step in range(steps):
        if use_curriculum:
            if step < int(steps * 0.625):
                dom = DOMAINS[step % 4]
                pol.lr = lr
            else:
                dom = DOMAINS[0] if (step % 2 == 0) else DOMAINS[1]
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

    # Held-out validation across 16 non-overlapping T=128 windows (4 per domain) + 4 T=384 windows
    dom_ce: dict[str, float] = {}
    dom_extrap_ce: dict[str, float] = {}
    top1s: list[float] = []
    top5s: list[float] = []
    cvs: list[float] = []
    for di, dom in enumerate(DOMAINS):
        toks = val_shards[dom]
        n = len(toks)
        stride = max(seq_len + 16, (n - seq_len - 32) // 5)
        dce_list: list[float] = []
        for wk in range(4):
            vx, vy = slice_window(toks, 100 + di * 128 + wk * stride, seq_len)
            erep = EvalReport()
            assert lib.bcir_17p_eval(m, vx, vy, seq_len, 0.0, None, ctypes.byref(erep)) == 0
            dce_list.append(erep.ce)
            top1s.append(erep.top1_acc)
            top5s.append(erep.top5_acc)
            cvs.append(erep.expert_load_cv)
        dom_ce[dom] = round(sum(dce_list) / len(dce_list), 4)

        ex, ey = slice_window(toks, 200 + di * 512, 384)
        eext = EvalReport()
        assert lib.bcir_17p_eval(m, ex, ey, 384, 0.0, None, ctypes.byref(eext)) == 0
        dom_extrap_ce[dom] = round(eext.ce, 4)

    # Real drafted-continuation MTP-4 verification when mtp_heads > 1
    mtp_accept_real = 1.0
    mtp_exact_match = 1
    if mtp_heads > 1:
        px, _ = slice_window(val_shards["D1_gpt_ai_math_systems"], 256, 16)
        acc_v = ctypes.c_double(0.0)
        eq_v = ctypes.c_int(0)
        ver_v = ctypes.c_uint32(0)
        assert lib.bcir_17p_eval_mtp_speculative(
            m, px, 16, 12, 0.0, ctypes.byref(acc_v), ctypes.byref(eq_v), ctypes.byref(ver_v)
        ) == 0
        assert eq_v.value == 1, f"MTP exact greedy mismatch on {name}"
        mtp_accept_real = acc_v.value
        mtp_exact_match = int(eq_v.value)

    macro_ce = sum(dom_ce.values()) / len(DOMAINS)
    macro_extrap = sum(dom_extrap_ce.values()) / len(DOMAINS)
    tech_ce = 0.5 * (dom_ce["D0_bcir_ir_spec"] + dom_ce["D1_gpt_ai_math_systems"])

    # Full-model packed quantization probe on selected key configs (measured CE/PPL delta!)
    quant_probe: dict[str, object] | None = None
    if run_quant_probe:
        q_uper = QuantDecodeReport()
        q_higgs = QuantDecodeReport()
        q_svd = QuantDecodeReport()
        assert lib.bcir_17p_quant_decode_bench(
            m, quant_xs, quant_ys, quant_nwin, quant_seq, 12, 6,
            QUANT_UPER_Q4, 0, None, 0.12, ctypes.byref(q_uper),
        ) == 0
        assert lib.bcir_17p_quant_decode_bench(
            m, quant_xs, quant_ys, quant_nwin, quant_seq, 12, 6,
            QUANT_HIGGS4, 0, None, 0.12, ctypes.byref(q_higgs),
        ) == 0
        assert lib.bcir_17p_quant_decode_bench(
            m, quant_xs, quant_ys, quant_nwin, quant_seq, 12, 6,
            QUANT_SVD_HIGGS4, 16, None, 0.12, ctypes.byref(q_svd),
        ) == 0
        assert q_uper.mtp_exact_match == 1 and q_higgs.mtp_exact_match == 1 and q_svd.mtp_exact_match == 1
        quant_probe = {
            "val_ce_fp32": round(q_uper.val_ce_fp32, 4),
            "uper_q4_ce_delta": round(q_uper.val_ce_delta, 4),
            "uper_q4_ppl_delta": round(q_uper.val_ppl_delta, 2),
            "uper_q4_kl": round(q_uper.kl_div_vs_f32, 6),
            "higgs4_ce_delta": round(q_higgs.val_ce_delta, 4),
            "higgs4_ppl_delta": round(q_higgs.val_ppl_delta, 2),
            "higgs4_kl": round(q_higgs.kl_div_vs_f32, 6),
            "svd_higgs4_ce_delta": round(q_svd.val_ce_delta, 4),
            "svd_higgs4_ppl_delta": round(q_svd.val_ppl_delta, 2),
            "svd_higgs4_kl": round(q_svd.kl_div_vs_f32, 6),
            "svd_higgs4_b1_tok_s": round(q_svd.tok_per_s_b1, 2),
            "svd_higgs4_mtp_tok_s": round(q_svd.tok_per_s_mtp_b1, 2),
        }

    lib.bcir_17p_model_destroy(m)
    res: dict[str, object] = {
        "name": name,
        "total_params_m": round(st.total_params / 1e6, 3),
        "active_k2_m": round(st.active_params_k2 / 1e6, 3),
        "train_wall_s": round(train_wall_s, 2),
        "train_tok_s": round(sum(train_tok_s_list) / len(train_tok_s_list), 2),
        "final_train_ntp_loss": round(losses[-1], 4),
        "val_macro_ce_128": round(macro_ce, 4),
        "val_macro_ppl_128": round(math.exp(min(macro_ce, 50.0)), 2),
        "val_tech_ce_128": round(tech_ce, 4),
        "val_extrap_ce_384": round(macro_extrap, 4),
        "extrap_drift_384_minus_128": round(macro_extrap - macro_ce, 4),
        "val_top1_pct": round(100.0 * sum(top1s) / len(top1s), 2),
        "val_top5_pct": round(100.0 * sum(top5s) / len(top5s), 2),
        "mtp_accept_avg_real": round(mtp_accept_real, 3),
        "mtp_exact_greedy_match": mtp_exact_match,
        "expert_load_cv": round(sum(cvs) / len(cvs), 4),
        "mean_grad_norm": round(sum(grad_norms) / len(grad_norms), 3),
        "n_nonfinite": nonfinite,
        "per_domain_ce": dom_ce,
        "quant_probe": quant_probe,
    }
    q_str = ""
    if quant_probe:
        q_str = (
            f" | dCE(U4/H4/SVD)={quant_probe['uper_q4_ce_delta']:+.4f}/"
            f"{quant_probe['higgs4_ce_delta']:+.4f}/{quant_probe['svd_higgs4_ce_delta']:+.4f}"
        )
    print(
        f"  {name:26s}: params={res['total_params_m']:5.2f}M | CE128={res['val_macro_ce_128']:.4f} "
        f"| CE384={res['val_extrap_ce_384']:.4f} | Top1={res['val_top1_pct']:5.2f}% "
        f"| MTP={res['mtp_accept_avg_real']:.2f}x | train={res['train_tok_s']:6.1f} tok/s{q_str}"
    )
    return res


def main() -> None:
    lib = load_lib(force=False)
    train_shards = {d: load_btks_tokens(CORPUS_CACHE / f"{d}_train.btks") for d in DOMAINS}
    val_shards = {d: load_btks_tokens(CORPUS_CACHE / f"{d}_val.btks") for d in DOMAINS}
    quant_xs, quant_ys, quant_nwin = build_eval_pack(val_shards, n_per_dom=1, seq_len=32)

    print("=== STAGE 1.1: Controlled Exact-AD 17-Paper Proxy Screen (~14M, 16 Held-Out Windows) ===")
    configs = [
        ("P0_Baseline_GDN2_MLA", dict(layer_mode="gdn2", run_quant_probe=True)),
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
            mtp_heads=4, use_sgg=1, use_curriculum=True, run_quant_probe=True,
        )),
        ("A13_Combined_AoE_LinOSS", dict(
            layer_mode="linoss_im", ffn_type=FFN_AOE,
            use_laurel=1, use_ssmax=1, use_mta=1, use_lm2=1,
            mtp_heads=4, use_sgg=1, use_curriculum=True, run_quant_probe=True,
        )),
    ]

    ablations: list[dict[str, object]] = []
    for name, kwargs in configs:
        ablations.append(
            run_proxy_ablation(
                lib, name, train_shards, val_shards, quant_xs, quant_ys, quant_nwin, 32, **kwargs
            )
        )

    print("\n=== STAGE 1.2: HIGGS Linearity-Theorem DP Allocation (600M 24L) ===")
    higgs_dp_results: dict[str, object] = {}
    for label, nl, target_bpw in (("600M_24L", 24, 4.30),):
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
        print(f"  HIGGS-DP {label:8s}: avg_bits={alloc.avg_bits:.3f}, weighted_mse={alloc.total_weighted_mse:.5f}")

    print("\n=== STAGE 1.3: BCIR Native STAR Pareto Synthesis & StreamPack Lowering (600M) ===")
    star_fronts: dict[str, object] = {}
    for scale_label, d_val, l_val in (("600M", 1024, 24),):
        seeds = [
            StarGenome(l_val, d_val, 16, 2, 8192, "gdn2", "mla_softmax", "standard", "moe_coer", "none", "single", "uper_q4", "l3_cold_q4", "adabf16_sparse"),
            StarGenome(l_val, d_val, 16, 2, 8192, "hybrid_gdn2_linoss", "mla_ssmax_mta", "laurel_rw_lr", "moe_coer", "lm2", "mtp4", "svdquant_higgs4", "l3_cold_q4_namm", "adabf16_sparse_sgg"),
            StarGenome(l_val, d_val, 16, 2, 8192, "linoss_im", "mla_ssmax_mta", "laurel_rw_lr", "aoe", "lm2", "mtp4", "higgs4", "l3_cold_q4_namm", "adabf16_sparse_sgg"),
            StarGenome(l_val, d_val, 16, 2, 8192, "hybrid_gdn2_linoss", "mla_ssmax", "laurel_rw_lr", "soup_experts", "lm2", "mtp4", "svdquant_higgs4", "l3_cold_q4_namm", "adabf16_sparse"),
        ]
        front = synthesize_star_pareto(seeds, generations=8, population_size=12, seed=20261206 + l_val)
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
                "proxy_quality_score": round(top_ev.proxy_quality_score, 4),
                "est_decode_tok_s": round(top_ev.est_decode_tok_s, 2),
                "streampack_sha256": lowered.digest,
                "streampack_bytes": len(lowered.encoded_bytes),
                "module_hash": lowered.module_hash,
            },
        }
        tg = star_fronts[scale_label]["top_genome"]
        print(
            f"  STAR {scale_label}: {tg['mixer']}+{tg['attention']}+{tg['residual']}+{tg['ffn']}"
            f"+{tg['memory']}+{tg['head']}+{tg['quant']} | StreamPack={tg['streampack_bytes']}B sha={tg['streampack_sha256'][:12]}"
        )

    p0 = ablations[0]
    by_name = {str(r["name"]): r for r in ablations}

    def delta_ce(k: str) -> float:
        return round(float(by_name[k]["val_macro_ce_128"]) - float(p0["val_macro_ce_128"]), 4)

    summary_deltas = {
        k: {
            "val_macro_ce_128": by_name[k]["val_macro_ce_128"],
            "delta_ce_vs_p0": delta_ce(k),
            "val_extrap_ce_384": by_name[k]["val_extrap_ce_384"],
            "extrap_drift": by_name[k]["extrap_drift_384_minus_128"],
            "train_tok_s": by_name[k]["train_tok_s"],
        }
        for k in by_name
    }

    report = {
        "stage": "stage1_17paper_viability_and_star",
        "audit_version": "v2_exact_ad_16win",
        "eval_protocol": {
            "in_dist_windows": 16,
            "in_dist_seq_len": 128,
            "in_dist_tokens": 2048,
            "extrap_windows": 4,
            "extrap_seq_len": 384,
            "extrap_tokens": 1536,
        },
        "proxy_ablations": ablations,
        "summary_deltas_vs_p0": summary_deltas,
        "higgs_dp_allocations": higgs_dp_results,
        "star_pareto_fronts": star_fronts,
    }
    save_json(RESULTS_DIR / "stage1_17paper_viability_and_star.json", report)
    print(f"\n[stage1] DONE -> {RESULTS_DIR / 'stage1_17paper_viability_and_star.json'}")


if __name__ == "__main__":
    main()
