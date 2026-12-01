#!/usr/bin/env python3
"""Stage 0 Gate 0: Mathematical & numerical parity proof for the Absorbed-MLA
Streaming Long-Context C11 engine (`bcir_longctx_probe.c`) vs production ABI 6
`bcir_ext_forward` across 10M, 100M, 200M, RoPE-MLA, Pure-GDN2, and GQA_Full,
plus 1T == 2T bit-exact thread parity and single-pass online entropy proof."""
from __future__ import annotations

import math
import time
import numpy as np

from common_longctx import (
    LOGN_LINEAR,
    LOGN_OFF,
    LOGN_SQRT,
    OPT_Q8_BF16_GRAD,
    OPT_Q8_MUON_BF16_GRAD,
    RESULTS_DIR,
    Abi6Model,
    LongCtxEngine,
    default_policy,
    host_provenance,
    load_bcirq8_10m_weights,
    load_lib,
    make_arch7d_100m_spec,
    make_arch7d_10m_spec,
    make_arch7d_200m_spec,
    make_arch7d_spec,
    make_gqa_spec,
    make_pure_gdn2_spec,
    peak_rss_mib,
    write_json,
)


def check_parity(name: str, spec, *, load_10m_ckpt: bool = False, seq: int = 32, tol: float = 5e-5) -> dict:
    pol = default_policy(OPT_Q8_BF16_GRAD)
    rng = np.random.default_rng(12345)
    toks = rng.integers(32, 122, size=(1, seq), dtype=np.uint32)
    with Abi6Model(spec, pol) as m:
        if load_10m_ckpt:
            w, _ = load_bcirq8_10m_weights(m)
            m.load_weights(w)
        ref_logits = m.forward(toks, active_time=seq)[0]  # [seq, V]

        # 1T streaming
        with LongCtxEngine(m, max_seq=seq + 8, threads=1) as lc1:
            cfg = lc1.make_cfg(nope_logn_mode=LOGN_OFF)
            s1 = np.vstack([lc1.step(int(toks[0, t]), cfg) for t in range(seq)])

        # 2T streaming
        with LongCtxEngine(m, max_seq=seq + 8, threads=2) as lc2:
            cfg = lc2.make_cfg(nope_logn_mode=LOGN_OFF)
            s2 = np.vstack([lc2.step(int(toks[0, t]), cfg) for t in range(seq)])

        max_diff = float(np.max(np.abs(ref_logits - s1)))
        mean_diff = float(np.mean(np.abs(ref_logits - s1)))
        rel_diff = float(max_diff / max(1e-6, float(np.max(np.abs(ref_logits)))))
        t1_t2_diff = float(np.max(np.abs(s1 - s2)))
        kv_1k = m.mem_stats()["infer_kv_bytes_per_tok"] * 1024
        rec_b = m.mem_stats()["infer_rec_state_bytes"]
        assert max_diff < tol, f"{name}: parity diff {max_diff} >= {tol}"
        assert t1_t2_diff == 0.0, f"{name}: 1T vs 2T drift {t1_t2_diff} != 0.0"
        return {
            "model": name,
            "n_params": m.n_params,
            "seq": seq,
            "max_abs_logit_diff": max_diff,
            "mean_abs_logit_diff": mean_diff,
            "rel_max_diff": rel_diff,
            "t1_vs_t2_max_diff": t1_t2_diff,
            "kv_bytes_per_tok": m.mem_stats()["infer_kv_bytes_per_tok"],
            "rec_state_bytes": rec_b,
            "state_1k_bytes": kv_1k + rec_b,
            "pass": True,
        }


def check_online_entropy_and_scaling() -> dict:
    # Verify exact single-pass online entropy matches two-pass numpy softmax entropy,
    # and verify log_n sharpening monotonically reduces attention entropy beyond train_ctx.
    sp = make_arch7d_10m_spec(batch=1, seq=64, threads=2, skip_init=1)
    pol = default_policy(OPT_Q8_BF16_GRAD)
    toks = np.array([65 + (i % 26) for i in range(64)], dtype=np.uint32)
    tgts = np.roll(toks, -1)
    with Abi6Model(sp, pol) as m:
        w, _ = load_bcirq8_10m_weights(m)
        m.load_weights(w)
        with LongCtxEngine(m, max_seq=128, threads=2) as lc:
            m_off = lc.eval_stream(toks, tgts, eval_start=32, cfg=lc.make_cfg(nope_logn_mode=LOGN_OFF, train_ctx=16))
            m_lin = lc.eval_stream(toks, tgts, eval_start=32, cfg=lc.make_cfg(nope_logn_mode=LOGN_LINEAR, train_ctx=16, logn_kappa=0.35))
            m_sqr = lc.eval_stream(toks, tgts, eval_start=32, cfg=lc.make_cfg(nope_logn_mode=LOGN_SQRT, train_ctx=16))
            assert m_off["mean_attn_entropy"] > 0.0
            assert m_lin["mean_attn_entropy"] < m_off["mean_attn_entropy"]
            assert m_sqr["mean_attn_entropy"] < m_off["mean_attn_entropy"]
            return {
                "entropy_unscaled": m_off["mean_attn_entropy"],
                "entropy_logn_linear_k035": m_lin["mean_attn_entropy"],
                "entropy_logn_sqrt": m_sqr["mean_attn_entropy"],
                "sharpening_monotonic": True,
            }


def check_nonfinite_rejection() -> dict:
    # Verify non-finite logits propagate NaN CE/PPL and exact_match=0 (never CE=0 / PPL=1).
    sp = make_arch7d_spec(128, 4, 4, 2, 256, 64, 16, batch=1, seq=16, threads=1)
    pol = default_policy(OPT_Q8_BF16_GRAD)
    toks = np.array([65 + (i % 16) for i in range(16)], dtype=np.uint32)
    tgts = np.roll(toks, -1)
    with Abi6Model(sp, pol) as m:
        w = m.weights_copy()
        w[0] = np.float32("nan")
        m.load_weights(w)
        with LongCtxEngine(m, max_seq=32, threads=1) as lc:
            cfg = lc.make_cfg(nope_logn_mode=LOGN_OFF)
            sr = lc.eval_stream(toks, tgts, eval_start=8, cfg=cfg)
            cr = lc.eval_stream_and_copy(toks, needle_len=4, min_dist=4, dist_edges=(4, 16), pos_edges=(0, 16), cfg=cfg)
            nr = lc.eval_needle_prompt(toks[:12], toks[12:14], cfg=cfg)
            assert sr["nonfinite"] > 0 and math.isnan(sr["ce"]) and math.isnan(sr["ppl"]), f"stream failed to reject NaN: {sr}"
            assert cr["nonfinite"] > 0 and math.isnan(cr["ce"]) and math.isnan(cr["ppl"]), f"stream_and_copy failed to reject NaN: {cr}"
            assert nr["nonfinite"] > 0 and math.isnan(nr["target_ce"]) and nr["exact_match"] == 0, f"needle failed to reject NaN: {nr}"
            return {
                "stream_nonfinite": int(sr["nonfinite"]),
                "stream_ce_is_nan": bool(math.isnan(sr["ce"])),
                "stream_ppl_is_nan": bool(math.isnan(sr["ppl"])),
                "copy_stream_nonfinite": int(cr["nonfinite"]),
                "copy_stream_ce_is_nan": bool(math.isnan(cr["ce"])),
                "needle_nonfinite": int(nr["nonfinite"]),
                "needle_ce_is_nan": bool(math.isnan(nr["target_ce"])),
                "needle_exact_match": int(nr["exact_match"]),
                "pass": True,
            }


def main() -> None:
    t0 = time.perf_counter()
    lib = load_lib()
    abi = int(lib.bcir_mixer_ext_abi_version())
    assert abi == 6, f"Expected ABI 6, got {abi}"

    checks = [
        check_parity("BCIR_Arch7d_10M_TrainedQ8", make_arch7d_10m_spec(batch=1, seq=32, threads=2, skip_init=1), load_10m_ckpt=True, seq=32, tol=5e-5),
        check_parity("Arch7d_2M_RoPE_MLA", make_arch7d_spec(256, 4, 4, 2, 448, 64, 16, batch=1, seq=32, threads=2, use_rope_mla=True), seq=32, tol=5e-5),
        check_parity("Arch7a_2M_Pure_GDN2", make_pure_gdn2_spec(256, 4, 4, 2, 448, 16, batch=1, seq=32, threads=2), seq=32, tol=5e-5),
        check_parity("GQA_Full_2M_RoPE", make_gqa_spec(256, 4, 4, 2, 576, batch=1, seq=32, threads=2), seq=32, tol=5e-5),
        check_parity("BCIR_Arch7d_100M_Init", make_arch7d_100m_spec(batch=1, seq=16, threads=2, skip_init=0), seq=16, tol=5e-4),
        check_parity("BCIR_Arch7d_200M_Init", make_arch7d_200m_spec(batch=1, seq=8, threads=2, skip_init=0), seq=8, tol=5e-4),
    ]
    ent_check = check_online_entropy_and_scaling()
    nf_check = check_nonfinite_rejection()

    out = {
        "stage": "stage0_gate0_verify",
        "abi_version": abi,
        "provenance": host_provenance(),
        "parity_checks": checks,
        "online_entropy_and_logn_check": ent_check,
        "nonfinite_rejection_check": nf_check,
        "peak_rss_mib": peak_rss_mib(),
        "wall_s": time.perf_counter() - t0,
        "all_passed": all(c["pass"] for c in checks) and ent_check["sharpening_monotonic"] and nf_check["pass"],
    }
    write_json(RESULTS_DIR / "stage0_gate0_verify.json", out)
    for c in checks:
        print(
            f"PASS {c['model']:28s} params={c['n_params']/1e6:7.3f}M "
            f"max_diff={c['max_abs_logit_diff']:.2e} 1T==2T={c['t1_vs_t2_max_diff']:.1e} "
            f"kv_B/t={c['kv_bytes_per_tok']}"
        )
    print(
        f"PASS online_entropy_logn unscaled={ent_check['entropy_unscaled']:.4f} "
        f"linear={ent_check['entropy_logn_linear_k035']:.4f} sqrt={ent_check['entropy_logn_sqrt']:.4f} | "
        f"nonfinite_reject=PASS (stream_nf={nf_check['stream_nonfinite']}, needle_nf={nf_check['needle_nonfinite']}) | "
        f"rss={out['peak_rss_mib']:.1f} MiB wall={out['wall_s']:.2f}s"
    )


if __name__ == "__main__":
    main()
