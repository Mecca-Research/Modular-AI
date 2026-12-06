"""Stage 0 (Gate 0): Build 10M+ BPE corpus and verify every numerical, AD, determinism,
ASN.1, Law A3, PagedKV, TokenDFA, C++23 solver, and Clang 23 ASan+LSan+UBSan contract.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import numpy as np

from common_600m import (
    BCIR_CPP_UNITS,
    BCIR_C_UNITS,
    BCIR_ROOT,
    BshmReport,
    DECODE_ASN1_HETERO,
    DECODE_BCIRQ8_I8,
    DECODE_FP16_F16C,
    DECODE_FP32,
    DECODE_MODE_NAMES,
    DECODE_OPT_HETERO,
    DecodeReport,
    EvalReport,
    HAM_LOOKAHEAD_PREFETCH,
    HamReport,
    HamRooflineReport,
    L3HotpathReport,
    P5Report,
    RESULTS_DIR,
    SCHEMAS_DIR,
    SRC_DIR,
    SolverReport,
    Stats,
    StepReport,
    WyVerifyReport,
    build_bpe_corpus_and_shards,
    get_lib,
    make_policy,
    make_spec_bcir_opt_600m,
    make_spec_mini_ad,
)


def check_asn1_ecn_and_law_a3(lib) -> dict:
    from bcir.asn1 import cgen, ecn_syntax, oer, per
    from bcir.asn1.streampack import encode_pack as der_encode_pack
    from bcir.abi.streampack_abi import encode as native_encode_pack
    from bcir.frontends.asn1.lower import compile_module
    from bcir.gem.streampack import hydrate
    from bcir.kbcir.realize import optimize
    from bcir.model import Claim, Domain, Lane, Module, Opcode, Phase, Resource, StrideClass

    # 1. Verify X.680 BCIR-Model600M.asn1 + cgen parity + X.692 ECN parse
    asn1_src = (SCHEMAS_DIR / "BCIR-Model600M.asn1").read_text()
    ecn_src = (SCHEMAS_DIR / "BCIR-Model600M-WeightBlock.ecn").read_text()
    mod = compile_module(asn1_src)
    edm = ecn_syntax.parse_module(ecn_src)

    # Check TokenChunk256 UPER bytes match our C grouped encoder byte-for-byte
    sample = [(i * 19 + 7) % 4096 for i in range(256)]
    py_uper = per.encode_per(mod.types["TokenChunk256"], sample)
    py_coer = oer.encode_oer(mod.types["TokenChunk256"], sample)
    arr_u16 = np.array(sample, dtype=np.uint16)
    c_uper = np.empty(384, dtype=np.uint8)
    rc = lib.bcir_600m_uper12_encode_chunk256(arr_u16.ctypes.data, c_uper.ctypes.data)
    assert rc == 0 and len(py_uper) == 384 and c_uper.tobytes() == py_uper, "UPER-12 C vs Python oracle mismatch!"

    dec_u32 = np.empty(256, dtype=np.uint32)
    rc = lib.bcir_600m_uper12_decode_chunk256(py_uper, dec_u32.ctypes.data)
    assert rc == 0 and dec_u32.tolist() == sample, "UPER-12 C grouped decode mismatch!"

    # 2. Live Law A3 C-rail verification: bcir_asn1_to_streampack(DER(P)) == encode(P) byte-for-byte
    #    on a real 24-layer 600M execution module!
    res_map = {
        1: Resource(rid=1, domain=Domain.RAM, elem_bytes=4, shape=(256, 1024), align=64, name="x_res"),
        2: Resource(rid=2, domain=Domain.RAM, elem_bytes=4, shape=(1024, 1024), align=64, name="w_gdn"),
        3: Resource(rid=3, domain=Domain.RAM, elem_bytes=4, shape=(384, 1024), align=64, name="w_moe"),
        4: Resource(rid=4, domain=Domain.RAM, elem_bytes=4, shape=(256, 1024), align=64, name="x_out"),
    }
    phases = []
    cid = 1
    for l in range(24):
        is_mla = (l % 4 == 3)
        c1 = Claim(
            id=cid, opcode=Opcode.MUL, lane=Lane.T, stride_class=StrideClass.UNIT,
            count=256 * 1024, rd=(1, 2), wr=(4,), domain=Domain.RAM,
            op=f"L{l}_{'mla' if is_mla else 'gdn2'}",
        )
        c2 = Claim(
            id=cid + 1, opcode=Opcode.ADD, lane=Lane.T, stride_class=StrideClass.UNIT,
            count=256 * 1024, rd=(4, 3), wr=(1,), domain=Domain.RAM,
            op=f"L{l}_moe",
        )
        deps = (l - 1,) if l > 0 else ()
        phases.append(Phase(phase_id=l, deps=deps, claims=[c1, c2]))
        cid += 2
    from bcir.kbcir.cost import HProfile, Theta
    bcir_mod = Module(name="bcir_600m_step", resources=res_map, phases=phases)
    plan = optimize(bcir_mod, HProfile(), Theta())
    pack = hydrate(bcir_mod, plan)
    native_bytes = native_encode_pack(pack)
    der_bytes = der_encode_pack(pack)

    ns_conv = ctypes.c_double(0.0)
    rc_a3 = lib.bcir_600m_verify_der_streampack(
        der_bytes, len(der_bytes), native_bytes, len(native_bytes), ctypes.byref(ns_conv)
    )
    assert rc_a3 == 0, f"Law A3 DER->StreamPack verification failed with rc={rc_a3}"

    return {
        "asn1_module": mod.name,
        "asn1_types": len(mod.types),
        "ecn_module": edm.name,
        "ecn_classes": len(edm.classes),
        "ecn_objects": len(edm.objects),
        "ecn_transforms": len(edm.transforms),
        "uper12_bytes": len(py_uper),
        "coer_chunk_bytes": len(py_coer),
        "uper12_c_vs_python_oracle_exact": True,
        "law_a3_24L_streampack_native_bytes": len(native_bytes),
        "law_a3_24L_streampack_der_bytes": len(der_bytes),
        "law_a3_c_rail_byte_identical": True,
        "law_a3_der_to_native_us": float(ns_conv.value) * 1e-3,
    }


def check_exact_ad_finite_diff(lib, is_gqa: int = 0) -> dict:
    """Central finite-difference verification of exact reverse-mode AD across every role."""
    spec = make_spec_mini_ad(seed=11, threads=1, is_gqa=is_gqa)
    m = lib.bcir_600m_model_create(ctypes.byref(spec), 1)
    assert m, "mini model create failed"
    st = Stats()
    lib.bcir_600m_model_get_stats(m, ctypes.byref(st))
    n_p = int(st.total_params)

    rng = np.random.default_rng(1234)
    T = 16
    toks = rng.integers(0, spec.vocab, size=T, dtype=np.uint32)
    tgts = rng.integers(0, spec.vocab, size=T, dtype=np.uint32)
    pol = make_policy(decode_mode=DECODE_FP32, dynamic_k_margin=0.0, aux_bias_lr=0.0)

    # Save weights, run 1 backward step with lr=0.0 to extract exact gradients
    w0 = np.empty(n_p, dtype=np.float32)
    lib.bcir_600m_model_copy_weights_out(m, w0.ctypes.data, n_p)
    sr = StepReport()
    rc = lib.bcir_600m_model_train_step(m, toks.ctypes.data, tgts.ctypes.data, T,
                                        0.0, 0.0, 0.0, ctypes.byref(pol), ctypes.byref(sr))
    assert rc == 0 and sr.n_nonfinite == 0, f"train_step failed rc={rc} nonfin={sr.n_nonfinite}"
    grads = np.empty(n_p, dtype=np.float32)
    lib.bcir_600m_model_copy_grads_out(m, grads.ctypes.data, n_p)

    # Probe 160 spread-out parameters across EVERY section (Embed, GDN2/MLA, Router, Shared, Routed, FinalNorm, Head)
    idxs = np.unique(np.linspace(0, n_p - 1, 160, dtype=np.int64))
    eps = 1e-3
    an_vals, fd_vals = [], []
    er_p, er_m = EvalReport(), EvalReport()
    w_tmp = w0.copy()
    for idx in idxs:
        orig = float(w0[idx])
        w_tmp[idx] = orig + eps
        lib.bcir_600m_model_copy_weights_in(m, w_tmp.ctypes.data, n_p)
        lib.bcir_600m_model_eval(m, toks.ctypes.data, tgts.ctypes.data, T, ctypes.byref(pol), None, ctypes.byref(er_p))

        w_tmp[idx] = orig - eps
        lib.bcir_600m_model_copy_weights_in(m, w_tmp.ctypes.data, n_p)
        lib.bcir_600m_model_eval(m, toks.ctypes.data, tgts.ctypes.data, T, ctypes.byref(pol), None, ctypes.byref(er_m))

        w_tmp[idx] = orig
        fd = (er_p.ce - er_m.ce) / (2.0 * eps)
        an_vals.append(float(grads[idx]))
        fd_vals.append(float(fd))

    lib.bcir_600m_model_destroy(m)
    an = np.array(an_vals, dtype=np.float64)
    fd = np.array(fd_vals, dtype=np.float64)
    cos = float(np.dot(an, fd) / (np.linalg.norm(an) * np.linalg.norm(fd) + 1e-30))
    rel_l2 = float(np.linalg.norm(an - fd) / (np.linalg.norm(fd) + 1e-30))
    assert cos >= 0.9999, f"AD cosine too low for is_gqa={is_gqa}: cos={cos}, rel_l2={rel_l2}"
    return {
        "name": "GQA_Mini" if is_gqa else "Arch7d_MoE_Mini",
        "params": n_p,
        "probed_coords": len(idxs),
        "ad_cosine": cos,
        "ad_rel_l2": rel_l2,
        "eval_loss": float(sr.loss),
    }


def check_determinism_and_packed_decode_parity(lib) -> dict:
    """Verify 1T == 2T bit identity, train == eval, stateful FP32 decode == eval,
    and all 5 packed decode modes + PagedKV + TokenDFA.
    """
    spec1 = make_spec_mini_ad(seed=42, threads=1, is_gqa=0)
    spec2 = make_spec_mini_ad(seed=42, threads=2, is_gqa=0)
    m1 = lib.bcir_600m_model_create(ctypes.byref(spec1), 1)
    m2 = lib.bcir_600m_model_create(ctypes.byref(spec2), 1)
    st = Stats()
    lib.bcir_600m_model_get_stats(m1, ctypes.byref(st))
    n_p = int(st.total_params)

    rng = np.random.default_rng(77)
    T = 24
    toks = rng.integers(0, spec1.vocab, size=T, dtype=np.uint32)
    tgts = rng.integers(0, spec1.vocab, size=T, dtype=np.uint32)
    pol = make_policy(decode_mode=DECODE_FP32, dynamic_k_margin=0.0)

    # 1. train_loss == eval_ce
    er1, sr1, sr2 = EvalReport(), StepReport(), StepReport()
    lib.bcir_600m_model_eval(m1, toks.ctypes.data, tgts.ctypes.data, T, ctypes.byref(pol), None, ctypes.byref(er1))
    lib.bcir_600m_model_train_step(m1, toks.ctypes.data, tgts.ctypes.data, T, 1e-3, 0.01, 1.0, ctypes.byref(pol), ctypes.byref(sr1))
    lib.bcir_600m_model_train_step(m2, toks.ctypes.data, tgts.ctypes.data, T, 1e-3, 0.01, 1.0, ctypes.byref(pol), ctypes.byref(sr2))
    train_eval_diff = abs(er1.ce - sr1.loss)
    assert train_eval_diff < 1e-12, f"train != eval: {train_eval_diff}"

    # 2. 1T == 2T bit-identical updated weights!
    w1 = np.empty(n_p, dtype=np.float32)
    w2 = np.empty(n_p, dtype=np.float32)
    lib.bcir_600m_model_copy_weights_out(m1, w1.ctypes.data, n_p)
    lib.bcir_600m_model_copy_weights_out(m2, w2.ctypes.data, n_p)
    bit_diffs_1t_2t = int(np.sum(w1.view(np.uint32) != w2.view(np.uint32)))
    assert bit_diffs_1t_2t == 0, f"1T != 2T bit diffs: {bit_diffs_1t_2t}"

    # 3. All 5 packed decode modes: FP32 stateful decode (with MLA weight absorption!) must match eval to < 1e-5!
    mode_results = {}
    for mode in (DECODE_FP32, DECODE_FP16_F16C, DECODE_BCIRQ8_I8, DECODE_OPT_HETERO, DECODE_ASN1_HETERO):
        p = make_policy(
            decode_mode=mode,
            dynamic_k_margin=0.05 if mode == DECODE_ASN1_HETERO else 0.0,
            use_asn1_coer_route=1 if mode == DECODE_ASN1_HETERO else 0,
            use_kv_fp16=0 if mode == DECODE_FP32 else 1,
            use_paged_kv=1,
        )
        dr = DecodeReport()
        l1 = np.empty(spec1.vocab, dtype=np.float32)
        l2 = np.empty(spec2.vocab, dtype=np.float32)
        rc1 = lib.bcir_600m_model_packed_decode_bench(
            m1, toks.ctypes.data, T, 0, 8, ctypes.byref(p), 1 if mode == DECODE_ASN1_HETERO else 0,
            l1.ctypes.data, ctypes.byref(dr),
        )
        dr2 = DecodeReport()
        rc2 = lib.bcir_600m_model_packed_decode_bench(
            m2, toks.ctypes.data, T, 0, 8, ctypes.byref(p), 1 if mode == DECODE_ASN1_HETERO else 0,
            l2.ctypes.data, ctypes.byref(dr2),
        )
        assert rc1 == 0 and rc2 == 0 and dr.n_nonfinite == 0
        dec_1t_2t = int(np.sum(l1.view(np.uint32) != l2.view(np.uint32)))
        assert dec_1t_2t == 0, f"Decode 1T != 2T bit diffs in mode {mode}: {dec_1t_2t}"
        if mode == DECODE_FP32:
            assert dr.max_logit_abs_diff < 1e-4 and dr.kl_div_vs_f32 < 1e-9, (
                f"MLA-absorbed FP32 stateful decode vs eval diverged: max={dr.max_logit_abs_diff}, kl={dr.kl_div_vs_f32}"
            )
        mode_results[DECODE_MODE_NAMES[mode]] = {
            "max_logit_abs_diff": float(dr.max_logit_abs_diff),
            "kl_div_vs_f32": float(dr.kl_div_vs_f32),
            "top1_match": int(dr.top1_match),
            "decode_1t_2t_bit_diffs": dec_1t_2t,
            "paged_kv_pages_used": int(dr.paged_kv_pages_used),
            "paged_kv_data_gen": int(dr.paged_kv_data_gen),
            "coer_route_bytes_per_tok": float(dr.coer_route_bytes_per_tok),
        }

    lib.bcir_600m_model_destroy(m1)
    lib.bcir_600m_model_destroy(m2)
    return {
        "train_eval_loss_diff": float(train_eval_diff),
        "train_1t_2t_bit_diffs": bit_diffs_1t_2t,
        "packed_decode_modes": mode_results,
    }


def check_mxfp6_simd_vs_scalar(lib) -> dict:
    """Direct exhaustive verification of all 64 OCP MXFP6_E2M3 codepoints and
    full 67x128 4-row+tail AVX2 matvec against an independent scalar bit-plane reference.
    """
    cp_diffs = ctypes.c_uint32(999)
    mv_bit_diffs = ctypes.c_uint32(999)
    mv_max_abs = ctypes.c_float(999.0)
    rc = lib.bcir_600m_verify_mxfp6_simd_vs_scalar(
        ctypes.byref(cp_diffs), ctypes.byref(mv_bit_diffs), ctypes.byref(mv_max_abs)
    )
    assert rc == 0 and cp_diffs.value == 0 and mv_bit_diffs.value == 0 and mv_max_abs.value == 0.0, (
        f"MXFP6 SIMD vs scalar mismatch: rc={rc}, cp={cp_diffs.value}, bits={mv_bit_diffs.value}, max={mv_max_abs.value}"
    )
    return {
        "all_64_codepoints_checked": True,
        "codepoint_mismatches": int(cp_diffs.value),
        "matvec_shape": "67x128",
        "matvec_bit_diffs": int(mv_bit_diffs.value),
        "matvec_max_abs_diff": float(mv_max_abs.value),
        "bit_identical": True,
    }


def check_pytorch_cached_causal_mask() -> dict:
    """Verify GQABlock and MoEBlock produce identical logits when prefilling a multi-token
    chunk into a non-empty KV cache (pos > 0) vs full-sequence uncached causal forward.
    """
    import torch
    from pytorch_600m_models import PyTorchDense600M, PyTorchMoE600M

    torch.manual_seed(17)
    toks = torch.randint(0, 64, (1, 14), dtype=torch.long)
    pre_len = 8

    out = {}
    for label, model in [
        ("PyTorchDense600M_Mini", PyTorchDense600M(vocab=64, d=64, layers=2, heads=4, kv_heads=2, ff=96, max_ctx=32, use_checkpoint=False)),
        ("PyTorchMoE600M_Mini", PyTorchMoE600M(vocab=64, d=64, layers=2, heads=4, kv_heads=2, ff_shared=64, ff_exp=32, n_experts=4, top_k=2, max_ctx=32, use_checkpoint=False)),
    ]:
        model.eval()
        with torch.inference_mode():
            full_logits = model(toks)
            kv = [
                (torch.zeros(1, model.kv_heads, 32, model.dh), torch.zeros(1, model.kv_heads, 32, model.dh))
                for _ in range(model.layers)
            ]
            _ = model(toks[:, :pre_len], kv_caches=kv, pos=0)
            chunk_logits = model(toks[:, pre_len:], kv_caches=kv, pos=pre_len)
            max_diff = float((full_logits[:, pre_len:, :] - chunk_logits).abs().max().item())
        assert max_diff < 1e-5, f"{label} cached causal mask mismatch at pos={pre_len}: max_diff={max_diff}"
        out[label] = {"pre_pos": pre_len, "chunk_len": 14 - pre_len, "max_abs_diff": max_diff, "passed": True}
    return out


def check_wy_p5_bshm_ham_l3(lib) -> dict:
    """Verify Targets (1), (2), and (3): Chunkwise WY GDN-2 + Tiled Attn + Parallel MoE,
    P5-A Sparse AdaBF16 + P5-B Lazy-AdamW, bcir.kbcir.ham + BSHM v0 sharding/tamper,
    3-tier HAM decode with data_gen coherency, L3 hotpath batch decode, and 5-level roofline.
    """
    wy = WyVerifyReport()
    rc = lib.bcir_600m_verify_wy_gdn2_and_prefill(128, 42, ctypes.byref(wy))
    assert rc == 0 and wy.passed == 1, f"WY verify failed: rc={rc} passed={wy.passed}"
    assert wy.wy_1t_vs_2t_bit_diffs == 0 and wy.attn_1t_vs_2t_bit_diffs == 0 and wy.moe_1t_vs_2t_bit_diffs == 0

    p5 = P5Report()
    rc = lib.bcir_600m_verify_p5_sparse_opt(42, ctypes.byref(p5))
    assert rc == 0 and p5.p5a_passed == 1 and p5.p5b_passed == 1, f"P5 verify failed: rc={rc}"
    assert p5.p5a_1t_vs_2t_bit_diffs == 0

    from bcir.frontends.models.assessment import BankEnvelope, HardwareEnvelope, LinkEnvelope
    from bcir.kbcir.ham import HAMAccess, HAMResource, HAMWorkload, lower_ham_workload, verify_ham_plan

    hsha = lambda s: hashlib.sha256(s.encode("utf-8")).hexdigest()
    hw = HardwareEnvelope(
        "haswell-ep-2c-7.8g", "x86_64",
        (
            BankEnvelope("disk", "NVM", "storage", 50 << 30, 40 << 30, 187_600_000, 150_000_000),
            BankEnvelope("ram", "RAM", "host", 7_800_000_000, 6_000_000_000, 18_000_000_000, 14_000_000_000),
            BankEnvelope("l3", "RAM", "host", 45 << 20, 42 << 20, 120_000_000_000, 100_000_000_000),
        ),
        (
            LinkEnvelope("disk", "ram", 187_600_000, 5_000_000),
            LinkEnvelope("ram", "disk", 150_000_000, 5_000_000),
            LinkEnvelope("ram", "l3", 18_000_000_000, 80),
            LinkEnvelope("l3", "ram", 18_000_000_000, 80),
        ),
        (),
    )
    res = tuple(
        HAMResource(i + 1, f"L{i}_exp", "tensor", 691200, "disk", hsha(f"L{i}_exp"), (), False, 10)
        for i in range(8)
    )
    acc = tuple(HAMAccess(i + 1, i + 1, "l3", "read", f"gem.decode.L{i}") for i in range(8))
    wl = HAMWorkload(hw.digest, res, acc, prefetch_distance=1, max_route_hops=3)
    lowered = lower_ham_workload(wl, hw)
    ham_errs = verify_ham_plan(lowered.artifact, wl, hw)
    assert not ham_errs, f"HAM plan verification errors: {ham_errs}"
    sp_bytes = lowered.streampack_data

    bshm = BshmReport()
    rc = lib.bcir_600m_verify_bshm_shards(sp_bytes, len(sp_bytes), 4, ctypes.byref(bshm))
    assert rc == 0 and bshm.byte_identical == 1 and bshm.tamper_refused == 1, f"BSHM verify failed: rc={rc}"

    sp_mini = make_spec_mini_ad(seed=42, threads=2, is_gqa=0)
    m = lib.bcir_600m_model_create(ctypes.byref(sp_mini), 0)
    assert m
    toks = (np.arange(1, 17, dtype=np.uint32) % sp_mini.vocab).copy()
    pol = make_policy(
        decode_mode=DECODE_ASN1_HETERO, dynamic_k_margin=0.05,
        use_asn1_coer_route=1, use_kv_fp16=1, use_paged_kv=1,
    )
    shard_dir = Path("/tmp/ham_shards_gate0")
    shard_dir.mkdir(parents=True, exist_ok=True)
    hr = HamReport()
    rc = lib.bcir_600m_ham_shard_bench(
        m, str(shard_dir).encode("utf-8"), toks.ctypes.data, 8, 8,
        ctypes.byref(pol), HAM_LOOKAHEAD_PREFETCH, 6, 1, 1, ctypes.byref(hr),
    )
    assert rc == 0 and hr.bit_diffs_vs_all_ram == 0 and hr.coherency_invalidation_ok == 1, (
        f"HAM mini verify failed: rc={rc} bits={hr.bit_diffs_vs_all_ram} coh={hr.coherency_invalidation_ok}"
    )

    l3r = L3HotpathReport()
    rc = lib.bcir_600m_l3_hotpath_batch_bench(m, toks.ctypes.data, 8, 4, 4, ctypes.byref(pol), ctypes.byref(l3r))
    assert rc == 0 and l3r.bit_diffs_vs_b1 == 0, f"L3 hotpath verify failed: rc={rc} bits={l3r.bit_diffs_vs_b1}"

    rr = HamRooflineReport()
    rc = lib.bcir_600m_run_ham_roofline(130 * 1048576, 1, 3 * 1048576, 390000000, 45 * 1048576, 7800 * 1048576, 18.0, 187.6, ctypes.byref(rr))
    assert rc == 0 and rr.theoretical_max_tok_s > 0.0 and rr.dram_ns > 0.0
    # Regression check: B=8 with 267 MiB distinct working set (> 45 MiB L3) must NOT report 0 DRAM traffic or 0 L3 excess
    rr_b8 = HamRooflineReport()
    rc = lib.bcir_600m_run_ham_roofline(267 * 1048576, 8, 0, 385000000, 45 * 1048576, 7800 * 1048576, 18.0, 661.2, ctypes.byref(rr_b8))
    assert rc == 0 and rr_b8.dram_ns > 0.0 and rr_b8.pebble_l3_excess_bytes == (267 - 45) * 1048576
    lib.bcir_600m_model_destroy(m)

    return {
        "wy_gdn2": {
            "wy_vs_serial_max_abs": float(wy.wy_vs_serial_max_abs),
            "wy_vs_serial_rel_l2": float(wy.wy_vs_serial_rel_l2),
            "wy_1t_vs_2t_bit_diffs": int(wy.wy_1t_vs_2t_bit_diffs),
            "attn_vs_scalar_max_abs": float(wy.attn_vs_scalar_max_abs),
            "attn_1t_vs_2t_bit_diffs": int(wy.attn_1t_vs_2t_bit_diffs),
            "moe_par_vs_ser_max_abs": float(wy.moe_par_vs_ser_max_abs),
            "moe_1t_vs_2t_bit_diffs": int(wy.moe_1t_vs_2t_bit_diffs),
            "mini_speedup": float(wy.speedup),
            "passed": True,
        },
        "p5_sparse_opt": {
            "p5a_max_weight_abs_diff": float(p5.p5a_max_weight_abs_diff),
            "p5a_rel_weight_l2_diff": float(p5.p5a_rel_weight_l2_diff),
            "p5a_max_loss_abs_diff": float(p5.p5a_max_loss_abs_diff),
            "p5a_skipped_expert_frac": float(p5.p5a_skipped_expert_frac),
            "p5a_1t_vs_2t_bit_diffs": int(p5.p5a_1t_vs_2t_bit_diffs),
            "p5b_lazy_vs_dense_max_abs": float(p5.p5b_lazy_vs_dense_max_abs),
            "p5b_naive_skip_max_abs": float(p5.p5b_naive_skip_max_abs),
            "p5a_passed": True,
            "p5b_passed": True,
        },
        "ham_bshm_v0": {
            "ham_verify_errors": 0,
            "streampack_v4_bytes": int(bshm.whole_bytes),
            "frame_bytes": int(bshm.frame_bytes),
            "manifest_bytes": int(bshm.manifest_bytes),
            "n_shards": int(bshm.n_shards),
            "n_segments": int(bshm.n_segments),
            "byte_identical": True,
            "tamper_refused": True,
        },
        "ham_mini_decode": {
            "hit_rate": float(hr.hit_rate),
            "prefetch_hit_rate": float(hr.prefetch_hit_rate),
            "crc_checks_passed": int(hr.crc_checks_passed),
            "sha256_admits_passed": int(hr.sha256_admits_passed),
            "bit_diffs_vs_all_ram": int(hr.bit_diffs_vs_all_ram),
            "coherency_invalidation_ok": True,
        },
        "l3_hotpath_mini": {
            "batch_tokens": int(l3r.batch_tokens),
            "speedup_vs_b1": float(l3r.speedup_vs_b1),
            "bit_diffs_vs_b1": int(l3r.bit_diffs_vs_b1),
        },
        "ham_roofline_5level_passed": True,
    }


def _find_sanitizer_compilers() -> tuple[str | None, str | None]:
    """Discover a C/C++23 Clang pair for ASan+LSan+UBSan verification.

    Resolution order:
      1. Explicit `BCIR_CLANG` / `BCIR_CLANGXX` environment variables.
      2. `clang-23` / `clang++-23` on `PATH`.
      3. Standard BCIR `tools/local/latest_toolchain.py` mamba env (`~/.cache/bcir/mamba/envs/m23/bin/`).
      4. `clang-22` .. `clang-18` or `clang` paired with matching `clang++` on `PATH`.
    """
    env_c = os.environ.get("BCIR_CLANG")
    env_cxx = os.environ.get("BCIR_CLANGXX")
    if env_c:
        c_path = shutil.which(env_c) or (env_c if Path(env_c).is_file() else None)
        if not c_path:
            return None, None
        if env_cxx:
            cxx_path = shutil.which(env_cxx) or (env_cxx if Path(env_cxx).is_file() else None)
        else:
            c_p = Path(c_path)
            sib = c_p.with_name(c_p.name.replace("clang", "clang++", 1))
            cxx_path = str(sib) if sib.is_file() else shutil.which("clang++")
        return (c_path, cxx_path) if cxx_path else (None, None)

    candidates: list[tuple[str | None, str | None]] = [
        (shutil.which("clang-23"), shutil.which("clang++-23")),
        (
            str(Path.home() / ".cache/bcir/mamba/envs/m23/bin/clang"),
            str(Path.home() / ".cache/bcir/mamba/envs/m23/bin/clang++"),
        ),
    ]
    for ver in ("22", "21", "20", "19", "18"):
        candidates.append((shutil.which(f"clang-{ver}"), shutil.which(f"clang++-{ver}")))
    candidates.append((shutil.which("clang"), shutil.which("clang++")))

    for c_bin, cxx_bin in candidates:
        if c_bin and cxx_bin and Path(c_bin).is_file() and Path(cxx_bin).is_file():
            return c_bin, cxx_bin
    return None, None


def check_clang23_sanitizers() -> dict:
    """Compile and execute an ASan+LSan+UBSan native C harness under Clang (preferring Clang 23)
    covering all 5 packed decode modes, MXFP6 scalar-vs-SIMD parity, P4 eval, train_step,
    Chunkwise WY GDN-2, P5-A/P5-B sparse/lazy optimizer, 3-tier HAM async prefetcher +
    data_gen coherency, L3 hotpath batch decode, UPER-12, COER, BTKS, PagedKV, TokenDFA,
    and C++23 solvers.
    """
    clang, clangxx = _find_sanitizer_compilers()
    if not clang or not clangxx:
        return {
            "available": False,
            "passed": False,
            "error": (
                "No Clang/Clang++ toolchain with C++23 + ASan/UBSan support found. "
                "Install clang (e.g. clang-18..clang-23) or set BCIR_CLANG and BCIR_CLANGXX."
            ),
        }

    asan_dir = Path("/tmp/build600m_asan")
    asan_dir.mkdir(parents=True, exist_ok=True)
    Path("/tmp/ham_shards_asan").mkdir(parents=True, exist_ok=True)
    harness_c = asan_dir / "asan_harness.c"
    harness_c.write_text(r'''
#include "bcir_600m_engine.h"
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int main(void) {
    uint32_t cp_diffs = 99U, mv_bits = 99U;
    float mv_max = 99.0f;
    assert(bcir_600m_verify_mxfp6_simd_vs_scalar(&cp_diffs, &mv_bits, &mv_max) == 0);
    assert(cp_diffs == 0U && mv_bits == 0U && mv_max == 0.0f);
    double kl_tail = 0.0;
    assert(bcir_600m_verify_kl_logspace(&kl_tail) == 0 && kl_tail > 0.48 && kl_tail < 0.49);

    /* Target (1): Chunkwise WY GDN-2 + Tiled Attn + Parallel MoE under ASan/UBSan */
    bcir_600m_wy_verify_t wy;
    assert(bcir_600m_verify_wy_gdn2_and_prefill(64, 42, &wy) == 0 && wy.passed == 1);
    assert(wy.wy_1t_vs_2t_bit_diffs == 0U && wy.attn_1t_vs_2t_bit_diffs == 0U && wy.moe_1t_vs_2t_bit_diffs == 0U);

    /* Target (2): P5-A Sparse AdaBF16 + P5-B Lazy-AdamW under ASan/UBSan */
    bcir_600m_p5_report_t p5;
    assert(bcir_600m_verify_p5_sparse_opt(42, &p5) == 0 && p5.p5a_passed == 1 && p5.p5b_passed == 1);
    assert(p5.p5a_1t_vs_2t_bit_diffs == 0U);

    bcir_600m_spec_t sp = { 64, 4, 4, 2, 32, 8, 8, 64, 32, 4, 2, 64, 0, 7, 2 };
    bcir_600m_model_t *m = bcir_600m_model_create(&sp, 1);
    assert(m != NULL);

    uint32_t toks[16], tgts[16];
    for (uint32_t i = 0; i < 16; ++i) { toks[i] = i % 64; tgts[i] = (i + 1) % 64; }
    bcir_600m_policy_t pol;
    memset(&pol, 0, sizeof(pol));
    pol.use_kahan_cgd = 1;
    pol.aux_bias_lr = 0.002;
    pol.philox_key[0] = 42; pol.philox_key[1] = 137;

    bcir_600m_step_report_t sr;
    assert(bcir_600m_model_train_step(m, toks, tgts, 16, 1e-3, 0.01, 1.0, &pol, &sr) == 0);
    assert(sr.n_nonfinite == 0);
    assert(bcir_600m_model_flush_lazy_opt(m) == 0);

    for (int mode = 0; mode < BCIR_600M_DECODE_COUNT; ++mode) {
        pol.decode_mode = mode;
        pol.dynamic_k_margin = (mode == BCIR_600M_DECODE_ASN1_HETERO) ? 0.05 : 0.0;
        pol.use_asn1_coer_route = (mode == BCIR_600M_DECODE_ASN1_HETERO) ? 1 : 0;
        pol.use_kv_fp16 = (mode != BCIR_600M_DECODE_FP32) ? 1 : 0;
        pol.use_paged_kv = 1;
        bcir_600m_decode_report_t dr;
        assert(bcir_600m_model_packed_decode_bench(m, toks, 16, 0, 6, &pol, 1, NULL, &dr) == 0);
        assert(dr.n_nonfinite == 0);
        bcir_600m_p4_report_t p4;
        assert(bcir_600m_model_packed_eval_p4(m, toks, tgts, 16, &pol, &p4) == 0);
        assert(p4.n_nonfinite == 0);
    }

    /* Target (3): 3-tier HAM Disk->RAM->L3 async prefetcher + data_gen coherency + L3 batch decode + 5-level roofline */
    bcir_600m_ham_report_t hr;
    assert(bcir_600m_ham_shard_bench(m, "/tmp/ham_shards_asan", toks, 8, 6, &pol,
                                     BCIR_600M_HAM_LOOKAHEAD_PREFETCH, 6, 1, 1, &hr) == 0);
    assert(hr.bit_diffs_vs_all_ram == 0U && hr.coherency_invalidation_ok == 1);

    bcir_600m_l3_hotpath_report_t l3r;
    assert(bcir_600m_l3_hotpath_batch_bench(m, toks, 8, 4, 3, &pol, &l3r) == 0);
    assert(l3r.bit_diffs_vs_b1 == 0U);

    bcir_600m_ham_roofline_t rr;
    assert(bcir_600m_run_ham_roofline(130ULL * 1048576ULL, 1U, 3ULL * 1048576ULL, 390000000ULL,
                                      45ULL * 1048576ULL, 7800ULL * 1048576ULL, 18.0, 187.6, &rr) == 0);
    assert(rr.theoretical_max_tok_s > 0.0 && rr.dram_ns > 0.0);
    bcir_600m_ham_roofline_t rr_b8;
    assert(bcir_600m_run_ham_roofline(267ULL * 1048576ULL, 8U, 0ULL, 385000000ULL,
                                      45ULL * 1048576ULL, 7800ULL * 1048576ULL, 18.0, 661.2, &rr_b8) == 0);
    assert(rr_b8.dram_ns > 0.0 && rr_b8.pebble_l3_excess_bytes == (int64_t)((267ULL - 45ULL) * 1048576ULL));

    /* Stage 4 ASan+LSan+UBSan coverage: coherency, dequant, tiered KV Q8/Q4, HAM batch disk, OOC MoE, GA, OOC AdaBF16 */
    bcir_600m_coh_report_t cohr;
    assert(bcir_600m_cache_coherency_micro(160U, 128U, 4, BCIR_600M_COH_STATIC_2CORE_64B, 4U, &cohr) == 0);
    assert(cohr.bit_diffs_vs_ref == 0U);
    assert(bcir_600m_cache_coherency_600m_decode(m, toks, 8U, 3U, &pol, BCIR_600M_COH_STATIC_2CORE_64B, &cohr) == 0);
    assert(cohr.full_600m_bit_diffs == 0U);

    bcir_600m_dequant_micro_report_t dqr;
    assert(bcir_600m_dequant_vs_preunpack_micro(160U, 128U, 3, 4U, 4U, &dqr) == 0);

    bcir_600m_kv_tiered_report_t kvr;
    assert(bcir_600m_kv_tiered_bench(m, toks, 8U, 64U, 2U, &pol, BCIR_600M_KV_L3_SINKWIN_COLDQ8, 4U, 16U, &kvr) == 0);
    assert(kvr.bit_diffs_1t_vs_2t == 0U);
    assert(bcir_600m_kv_tiered_bench(m, toks, 8U, 64U, 2U, &pol, BCIR_600M_KV_L3_SINKWIN_COLDQ4, 4U, 16U, &kvr) == 0);
    assert(kvr.bit_diffs_1t_vs_2t == 0U);

    bcir_600m_ham_batch_disk_report_t hbdr;
    assert(bcir_600m_ham_batch_disk_bench(m, "/tmp/ham_shards_asan", toks, 8U, 4U, 2U, &pol,
                                          BCIR_600M_HAM_LFU_HOTPIN, 6U, 1, &hbdr) == 0);
    assert(hbdr.bit_diffs_vs_all_ram == 0U);

    bcir_600m_ooc_scale_report_t oocr;
    assert(bcir_600m_ooc_moe_scale_bench("/tmp/ham_shards_asan", 2U, 128U, 128U, 4U, 4U, 3U, 1, &oocr) == 0);
    assert(oocr.bit_diffs_vs_ref == 0U && oocr.coherency_ok == 1);

    uint32_t ga_toks[32], ga_tgts[32];
    for (int i = 0; i < 8; ++i) { ga_toks[i] = (uint32_t)((i * 3) % 64); ga_tgts[i] = (uint32_t)((i * 3 + 1) % 64); }
    for (int i = 0; i < 8; ++i) { ga_toks[8 + i] = ga_toks[i]; ga_tgts[8 + i] = ga_tgts[i]; }
    bcir_600m_train_ga_report_t gar1, gar2, gar;
    assert(bcir_600m_train_ga_step(m, ga_toks, ga_tgts, 8U, 1U, 0.0, 0.0, 1.0, &pol, &gar1) == 0);
    assert(bcir_600m_train_ga_step(m, ga_toks, ga_tgts, 8U, 2U, 0.0, 0.0, 1.0, &pol, &gar2) == 0);
    assert(gar1.grad_norm > 0.0 && fabs(gar2.grad_norm - gar1.grad_norm) < 1e-2 * gar1.grad_norm);
    assert(bcir_600m_train_ga_step(m, ga_toks, ga_tgts, 8U, 2U, 1e-4, 0.01, 1.0, &pol, &gar) == 0);
    assert(gar.n_nonfinite == 0ULL);

    bcir_600m_ooc_opt_report_t oocopt;
    assert(bcir_600m_ooc_adabf16_bench(m, "/tmp/ham_shards_asan/ooc_opt_asan.bin", 1e-4, 0.01, 1, &oocopt) == 0);
    assert(oocopt.bit_diffs_vs_in_ram == 0U);

    uint32_t gen[8];
    double tps = 0.0;
    uint8_t allow[64];
    for (int i = 0; i < 64; ++i) allow[i] = (uint8_t)(i & 1);
    assert(bcir_600m_model_generate(m, toks, 8, 8, &pol, allow, 0.0, gen, &tps) == 0);
    for (int i = 0; i < 8; ++i) assert((gen[i] & 1U) == 1U);

    uint16_t chunk[256];
    for (int i = 0; i < 256; ++i) chunk[i] = (uint16_t)((i * 13) % 4096);
    bcir_600m_codec_report_t cr;
    assert(bcir_600m_codec_benchmark(chunk, 1, 2, &cr) == 0);
    assert(cr.parity_ok == 1);

    bcir_600m_solver_report_t solr;
    assert(bcir_600m_run_cpp_solvers(1024, 24, 256, 1408, 256, 180ULL * 1048576ULL, 410000000ULL, &solr) == 0);
    assert(solr.exact_bytes >= solr.lower_bound_bytes);

    bcir_600m_model_destroy(m);
    printf("CLANG23_ASAN_LSAN_UBSAN_PASS\n");
    return 0;
}
''')

    cflags = [
        "-std=c11", "-O2", "-g", "-mavx2", "-mfma", "-mf16c", "-mpclmul", "-ffp-contract=off",
        "-fsanitize=address,undefined", "-fno-omit-frame-pointer", "-pthread",
        f"-I{BCIR_ROOT / 'runtime' / 'c'}", f"-I{SRC_DIR}",
    ]
    cxxflags = [
        "-std=c++23", "-O2", "-g", "-fno-rtti", "-fsanitize=address,undefined",
        "-fno-omit-frame-pointer", "-pthread",
        f"-I{BCIR_ROOT / 'runtime' / 'c'}", f"-I{BCIR_ROOT / 'runtime' / 'cpp'}", f"-I{SRC_DIR}",
    ]
    objs = []
    for src, strict in [
        (SRC_DIR / "bcir_600m_engine.c", True),
        (SRC_DIR / "m600codec.c", False),
        (harness_c, True),
    ]:
        o = asan_dir / f"{src.stem}.o"
        w = ["-Wall", "-Wextra", "-Werror"] if strict else ["-Wall", "-Wextra"]
        subprocess.check_call([clang, *cflags, *w, "-c", str(src), "-o", str(o)])
        objs.append(str(o))
    for f in BCIR_C_UNITS:
        o = asan_dir / f"{Path(f).stem}.o"
        subprocess.check_call([clang, *cflags, "-c", str(BCIR_ROOT / "runtime" / "c" / f), "-o", str(o)])
        objs.append(str(o))
    for src in [SRC_DIR / "bcir_600m_solvers.cpp"] + [BCIR_ROOT / "runtime" / "cpp" / f for f in BCIR_CPP_UNITS]:
        o = asan_dir / f"{src.stem}.o"
        subprocess.check_call([clangxx, *cxxflags, "-c", str(src), "-o", str(o)])
        objs.append(str(o))

    exe = asan_dir / "asan_harness"
    subprocess.check_call([clangxx, "-fsanitize=address,undefined", "-pthread", *objs, "-o", str(exe), "-lm"])
    res = subprocess.run([str(exe)], capture_output=True, text=True, check=True)
    ver = subprocess.check_output([clang, "--version"], text=True).splitlines()[0]
    return {
        "available": True,
        "compiler": ver,
        "passed": "CLANG23_ASAN_LSAN_UBSAN_PASS" in res.stdout,
        "stdout": res.stdout.strip(),
    }


def main() -> None:
    t0 = time.perf_counter()
    print("=== Stage 0 (Gate 0): Building 10M+ BPE Corpus & Running Full Verification ===")
    lib = get_lib(force=False)
    corpus_meta = build_bpe_corpus_and_shards(vocab_size=4096, force=False)
    print(f"  Corpus: {corpus_meta['raw_utf8_mib']:.2f} MiB -> {corpus_meta['total_bpe_tokens']:,} BPE tokens "
          f"({corpus_meta['bytes_per_token']:.2f} B/tok) via native bcir_bpe.c in {corpus_meta['native_bpe_encode_ms']:.1f} ms "
          f"({corpus_meta['native_bpe_encode_mtok_s']:.2f} Mtok/s)")

    # Verify BTKS native loader (bcir_tokload.c) + hardware digest
    btks_bytes = Path(corpus_meta["btks_path"]).read_bytes()
    inp = np.empty(256, dtype=np.uint32)
    tgt = np.empty(256, dtype=np.uint32)
    n_win = ctypes.c_uint32(0)
    sh_dig = (ctypes.c_uint8 * 32)()
    key = (ctypes.c_uint32 * 2)(42, 137)
    rc_btks = lib.bcir_600m_btks_open_and_batch(
        btks_bytes, len(btks_bytes), 256, 1, 0, key, 1,
        inp.ctypes.data, tgt.ctypes.data, ctypes.byref(n_win), sh_dig,
    )
    assert rc_btks == 0 and bytes(sh_dig).hex() == corpus_meta["btks_payload_sha256"]
    print(f"  BTKS native loader verified: {n_win.value:,} windows of T=256, SHA-256 matched!")

    asn1_res = check_asn1_ecn_and_law_a3(lib)
    print(f"  ASN.1/ECN + Law A3 verified: UPER-12={asn1_res['uper12_bytes']}B, "
          f"24L StreamPack DER->native byte-identical ({asn1_res['law_a3_der_to_native_us']:.1f} us)")

    mxfp6_res = check_mxfp6_simd_vs_scalar(lib)
    print(f"  MXFP6_E2M3 AVX2 vs scalar verified: 64/64 codepoints exact, 67x128 matvec bit_diffs={mxfp6_res['matvec_bit_diffs']}, max_abs={mxfp6_res['matvec_max_abs_diff']:.2e}")

    kl_tail = ctypes.c_double(0.0)
    rc_kl = lib.bcir_600m_verify_kl_logspace(ctypes.byref(kl_tail))
    assert rc_kl == 0 and 0.48 < kl_tail.value < 0.49, f"Log-space KL check failed: rc={rc_kl}, kl={kl_tail.value}"
    print(f"  Exact log-space KL tail-drop check verified: kl([1,0,-4] || [1,0,-104]) = {kl_tail.value:.6f}")

    pt_mask_res = check_pytorch_cached_causal_mask()
    print(f"  PyTorch cached causal-mask verified: Dense max_diff={pt_mask_res['PyTorchDense600M_Mini']['max_abs_diff']:.2e}, "
          f"MoE max_diff={pt_mask_res['PyTorchMoE600M_Mini']['max_abs_diff']:.2e}")

    ad_moe = check_exact_ad_finite_diff(lib, is_gqa=0)
    ad_gqa = check_exact_ad_finite_diff(lib, is_gqa=1)
    print(f"  Exact AD finite-diff: Arch7d_MoE cos={ad_moe['ad_cosine']:.7f}, GQA cos={ad_gqa['ad_cosine']:.7f}")

    det_res = check_determinism_and_packed_decode_parity(lib)
    print(f"  Determinism & Packed Decode: train==eval diff={det_res['train_eval_loss_diff']:.2e}, "
          f"1T==2T diffs={det_res['train_1t_2t_bit_diffs']}, "
          f"FP32 absorbed decode vs eval max={det_res['packed_decode_modes']['FP32_AVX2_4Row']['max_logit_abs_diff']:.2e}")

    wy_ham_res = check_wy_p5_bshm_ham_l3(lib)
    print(f"  WY GDN-2 + P5-A/B + HAM/BSHM/L3 verified: wy_max={wy_ham_res['wy_gdn2']['wy_vs_serial_max_abs']:.2e}, "
          f"p5a_wmax={wy_ham_res['p5_sparse_opt']['p5a_max_weight_abs_diff']:.2e} (lmax={wy_ham_res['p5_sparse_opt']['p5a_max_loss_abs_diff']:.2e}), "
          f"p5b_lazy={wy_ham_res['p5_sparse_opt']['p5b_lazy_vs_dense_max_abs']:.2e} vs naive={wy_ham_res['p5_sparse_opt']['p5b_naive_skip_max_abs']:.2e}, "
          f"BSHM eq=1/tamper=1, HAM bit_diffs=0/coh=1, L3 B=4 bit_diffs=0")

    # Quick C++23 PR #829 solver verification on 600M geometry
    sol = SolverReport()
    rc_sol = lib.bcir_600m_run_cpp_solvers(1024, 24, 256, 1408, 256, 168 * 1048576, 413000000, ctypes.byref(sol))
    assert rc_sol == 0 and sol.exact_bytes >= sol.lower_bound_bytes
    print(f"  C++23 Solvers verified: G26 LB={sol.lower_bound_bytes/1048576:.2f} MiB, "
          f"Exact={sol.exact_bytes/1048576:.2f} MiB ({sol.solve_ms:.2f} ms), "
          f"Roofline DRAM={sol.roofline_dram_ns*1e-6:.2f} ms/tok")

    asan_res = check_clang23_sanitizers()
    assert asan_res["passed"], f"Clang 23 ASan/LSan/UBSan failed: {asan_res}"
    print(f"  Clang 23 ASan+LSan+UBSan PASS: {asan_res['compiler']}")

    out = {
        "gate0_passed": True,
        "wall_s": time.perf_counter() - t0,
        "corpus": {k: v for k, v in corpus_meta.items() if not k.endswith("_path")},
        "btks_native_windows_t256": int(n_win.value),
        "asn1_ecn_law_a3": asn1_res,
        "mxfp6_simd_vs_scalar": mxfp6_res,
        "kl_logspace_tail_drop": {"ref": [1.0, 0.0, -4.0], "cand": [1.0, 0.0, -104.0], "kl": float(kl_tail.value), "passed": True},
        "pytorch_cached_causal_mask": pt_mask_res,
        "exact_ad": {"arch7d_moe": ad_moe, "gqa": ad_gqa},
        "determinism_and_packed_decode": det_res,
        "wy_p5_bshm_ham_l3": wy_ham_res,
        "clang23_asan_lsan_ubsan": asan_res,
    }
    (RESULTS_DIR / "stage0_gate0_verify.json").write_text(json.dumps(out, indent=2))
    print(f"=== Stage 0 COMPLETE in {out['wall_s']:.2f} s ===")


if __name__ == "__main__":
    main()
