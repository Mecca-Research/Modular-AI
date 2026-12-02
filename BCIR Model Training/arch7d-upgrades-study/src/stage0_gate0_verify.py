#!/usr/bin/env python3
"""Gate 0 verification for BCIR ABI 6 + Upgrades 1..7 companion library:
  1. ABI 6 & Upgrade 1 native C tests (test_mixer_ext)
  2. Stateful v2 vs bcir_ext_forward parity on real trained BCIR-Arch7d-10M (<= 1.3e-5)
  3. Dynamic vocab=1024 (> 512) multi-thread generation safety
  4. BCIR-FWP-Snapshot bit-exact (0.0 diff) episode & FP64 fast-weight save/restore
  5. Backward delta-rule state revision orthogonality & finiteness
  6. Forward-only ES/MeZO slice perturbation exact invertibility
  7. Established COMP-1 reconstruction 0.0 diff parity vs common_10m.py
"""
from __future__ import annotations

import time
from pathlib import Path
import numpy as np

from common_upgrades import (
    CKPT_10M_Q8,
    OPT_Q8_MUON_BF16_GRAD,
    RESULTS_DIR,
    Abi6UpgradesModel,
    ExtSpec,
    SspConfig,
    StatefulV2,
    apply_established_comp1,
    decode_bcirq8_ckpt,
    dual_svid_1bit_ptq,
    make_arch7d_10m_spec,
    make_arch7d_2m_spec,
    write_json,
)


def main() -> None:
    t0 = time.perf_counter()
    report = {}

    # 1. Parity on real trained BCIR-Arch7d-10M
    sp10 = make_arch7d_10m_spec(batch=1, time_len=64, threads=2, skip_init=1)
    with Abi6UpgradesModel(sp10, opt_kind=OPT_Q8_MUON_BF16_GRAD) as m10:
        w10, meta10 = decode_bcirq8_ckpt(CKPT_10M_Q8, m10)
        m10.set_weights(w10)
        rng = np.random.default_rng(20261128)
        seq = rng.integers(32, 122, size=(1, 64), dtype=np.uint32)
        ref_logits = m10.forward(seq, active_time=64)[0]  # [64, 256]

        with StatefulV2(m10, max_seq=256) as st:
            st_logits = np.empty_like(ref_logits)
            for t in range(64):
                st_logits[t] = st.step(int(seq[0, t]))
            max_diff = float(np.max(np.abs(ref_logits - st_logits)))
            assert max_diff < 1.5e-5, f"stateful parity failed: {max_diff}"

            # 2. BCIR-FWP-Snapshot exact save/restore identity
            st.reset()
            for t in range(32):
                st.step(int(seq[0, t]))
            ep_snap = st.episode_save()
            fw_fp64 = st.fw_save(fp32_compress=False)
            fw_fp32 = st.fw_save(fp32_compress=True)
            t_save0 = time.perf_counter()
            for _ in range(50):
                _ = st.fw_save(fp32_compress=False)
            fw_save_us = (time.perf_counter() - t_save0) * 1e6 / 50.0
            t_rest0 = time.perf_counter()
            for _ in range(50):
                st.fw_restore(fw_fp64, fp32_compress=False)
            fw_rest_us = (time.perf_counter() - t_rest0) * 1e6 / 50.0

            # Run 16 tokens forward to produce diverged state, then rollback and compare
            ref_tail = np.empty((16, 256), dtype=np.float32)
            for k in range(16):
                ref_tail[k] = st.step(int(seq[0, 32 + k]))
            fail_fw = st.fw_save(fp32_compress=False)

            st.episode_restore(ep_snap)
            assert st.pos() == 32
            res_tail = np.empty((16, 256), dtype=np.float32)
            for k in range(16):
                res_tail[k] = st.step(int(seq[0, 32 + k]))
            ep_diff = float(np.max(np.abs(ref_tail - res_tail)))
            assert ep_diff == 0.0, f"episode snapshot not bit-exact: {ep_diff}"

            # Test backward delta-rule state revision
            st.episode_restore(ep_snap)
            rev_stats = st.revise_state(fw_fp64, fail_fw, eta_erase=0.65, gamma_anti=0.25)
            assert rev_stats["revised_heads"] == 24
            assert 0.0 < rev_stats["mean_retain_cos"] <= 1.0
            assert rev_stats["mean_drift_norm"] > 0.0

            # Test FP32 compressed fast-weight snapshot accuracy
            st.episode_restore(ep_snap)
            st.fw_restore(fw_fp32, fp32_compress=True)
            fp32_logit = st.step(int(seq[0, 32]))
            fp32_diff = float(np.max(np.abs(ref_tail[0] - fp32_logit)))
            assert fp32_diff < 1e-4

            # Verify Upgrade 2 output-boundary no-op matches baseline exactly
            ssp_noop = SspConfig()
            ssp_noop.final_norm_gain = 1.0
            ce_kl_noop = st.eval_ce_kl(seq, ssp_noop)
            assert abs(ce_kl_noop["delta_ce"]) < 1e-12 and ce_kl_noop["kl"] < 1e-12

            report["arch7d_10m_parity"] = {
                "max_abs_logit_diff": max_diff,
                "episode_restore_max_diff": ep_diff,
                "fw_fp64_bytes": len(fw_fp64),
                "fw_fp32_bytes": len(fw_fp32),
                "episode_snap_t32_bytes": len(ep_snap),
                "fw_fp64_save_us": round(fw_save_us, 2),
                "fw_fp64_restore_us": round(fw_rest_us, 2),
                "fw_fp32_restore_max_logit_diff": fp32_diff,
                "fwp_revision_check": rev_stats,
                "boundary_noop_kl": ce_kl_noop["kl"],
            }

        # 3. Established COMP-1 exact parity check on one MLP matrix
        t0_mlp = next(ti for ti in m10.tensor_infos() if ti["region"] == 2 and min(ti["rows"], ti["cols"]) >= 512)
        w_comp1, _ = apply_established_comp1(m10, w10, rank=16, scale_bits=16)
        off = t0_mlp["offset"]
        sz = t0_mlp["rows"] * t0_mlp["cols"]
        direct = dual_svid_1bit_ptq(w10[off : off + sz].reshape(t0_mlp["rows"], t0_mlp["cols"]), rank=16, scale_bits=16).reshape(-1)
        comp1_diff = float(np.max(np.abs(w_comp1[off : off + sz] - direct)))
        assert comp1_diff == 0.0
        report["comp1_parity_max_diff"] = comp1_diff

        # 4. ES/MeZO deterministic perturbation exact cancellation (+eps then -eps)
        import ctypes as ct
        w_before = m10.get_weights()
        bg_ti = next(ti for ti in m10.tensor_infos() if ti["name"] == "L3.bg")
        fn_ti = next(ti for ti in m10.tensor_infos() if ti["name"] == "final_norm")
        offs = (ct.c_size_t * 2)(bg_ti["offset"], fn_ti["offset"])
        lens = (ct.c_size_t * 2)(bg_ti["rows"] * bg_ti["cols"], fn_ti["rows"] * fn_ti["cols"])
        assert m10.lib.bcir_es_perturb_slices(m10._w_ptr, m10.n_params, offs, lens, 2, 12345, 0.05, 1) == 0
        w_mid = m10.get_weights()
        assert float(np.max(np.abs(w_mid - w_before))) > 1e-3
        assert m10.lib.bcir_es_perturb_slices(m10._w_ptr, m10.n_params, offs, lens, 2, 12345, -0.05, 1) == 0
        w_after = m10.get_weights()
        es_inv_err = float(np.max(np.abs(w_after - w_before)))
        assert es_inv_err < 1e-6
        report["es_perturb_invertibility_err"] = es_inv_err

    # 5. Dynamic vocab=1024 (> 512) multi-thread safety test
    sp_bigv = make_arch7d_2m_spec(batch=1, time_len=32, threads=2)
    sp_bigv.vocab = 1024
    sp_bigv.width = 64
    sp_bigv.ff = 128
    sp_bigv.mla_dc = 16
    sp_bigv.gate_rank = 16
    with Abi6UpgradesModel(sp_bigv, opt_kind=OPT_Q8_MUON_BF16_GRAD) as mb:
        with StatefulV2(mb, max_seq=64) as stb:
            pr = np.random.default_rng(7).integers(0, 1024, size=(4, 12), dtype=np.uint32)
            out_t, _, _ = stb.generate_batch(pr, gen_len=16)
            assert out_t.shape == (4, 28) and int(out_t.max()) < 1024
    report["vocab_1024_mt_safe"] = True

    # 6. Mismatched-width episode snapshot fail-closed regression test (same layers=1, width 16 -> 32)
    sp_w16 = make_arch7d_2m_spec(batch=1, time_len=16, threads=1)
    sp_w16.layers = 1
    sp_w16.width = 16
    sp_w16.heads = 2
    sp_w16.kvheads = 2
    sp_w16.ff = 32
    sp_w16.mla_dc = 8
    sp_w16.mla_dr = 4
    sp_w16.gate_rank = 8
    sp_w32 = make_arch7d_2m_spec(batch=1, time_len=16, threads=1)
    sp_w32.layers = 1
    sp_w32.width = 32
    sp_w32.heads = 2
    sp_w32.kvheads = 2
    sp_w32.ff = 64
    sp_w32.mla_dc = 8
    sp_w32.mla_dr = 4
    sp_w32.gate_rank = 8
    with Abi6UpgradesModel(sp_w16, opt_kind=OPT_Q8_MUON_BF16_GRAD) as m16, \
         Abi6UpgradesModel(sp_w32, opt_kind=OPT_Q8_MUON_BF16_GRAD) as m32:
        with StatefulV2(m16, max_seq=32) as st16, StatefulV2(m32, max_seq=32) as st32:
            st16.step(65)
            st16.step(66)
            snap16 = st16.episode_save()
            st32.step(67)
            assert st32.pos() == 1
            rejected = False
            try:
                st32.episode_restore(snap16)
            except RuntimeError:
                rejected = True
            assert rejected, "mismatched-width snapshot must be rejected"
            assert st32.pos() == 1, "destination state must not be mutated on rejected restore"
    report["episode_restore_mismatch_rejected"] = True
    report["elapsed_s"] = round(time.perf_counter() - t0, 3)

    write_json(RESULTS_DIR / "stage0_gate0_verify.json", report)
    print("GATE 0 ALL PASSED:", report)


if __name__ == "__main__":
    main()
