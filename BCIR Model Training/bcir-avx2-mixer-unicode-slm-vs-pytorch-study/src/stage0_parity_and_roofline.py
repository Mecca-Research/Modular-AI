"""Stage 0: End-to-End BCIR AVX2 vs PyTorch 2.16 Parity Gate & Haswell-EP Microkernel Roofline."""
from __future__ import annotations

import ctypes
import json
import math
import os
import sys
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F

WORK = Path(
    "/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/"
    "5124d9cd-2278-46fe-b98a-b6c13dc72259/scratch/avx2_mixer_vs_pytorch_work"
)
BCIR_ROOT = Path("/home/antigravity/Mecca-Research/Binary-Correspondence-Intermediate-Representation")
sys.path.insert(0, str(WORK / "src"))

from amix_py import AmixModel, BcirAsmQ15Match, load_lib, make_spec  # noqa: E402
from torch_adv_mixer import TorchAdvMixer, mpk_scan, wedge_head  # noqa: E402


def bench_ms(fn, warmup: int = 3, iters: int = 10) -> float:
    for _ in range(warmup):
        fn()
    ts = []
    for _ in range(iters):
        t0 = time.perf_counter()
        fn()
        ts.append((time.perf_counter() - t0) * 1000.0)
    return float(np.median(ts))


def run_parity_gate(lib) -> dict:
    print("=== STAGE 0A: END-TO-END PARITY GATE (BCIR AVX2 vs PyTorch 2.16) ===")
    torch.set_num_threads(2)
    configs = [
        ("B0_GQA", ["gqa", "gqa"], 2, 0, 0.0),
        ("WG11_WedgeGQA", ["wedge", "gqa"], 2, 0, 0.0),
        ("MWMG_Hybrid", ["mpk", "wedge", "mpk", "gqa"], 1, 0, 0.0),
        ("Triad_GW_UniSLM", ["mpk", "wedge", "gqa"], 1, 156, 0.25),
    ]
    B, T, V, D, H, FF = 2, 37, 128, 64, 4, 160
    rng = np.random.default_rng(20261227)
    tokens = rng.integers(0, V, size=(B, T), dtype=np.uint32)
    targets = rng.integers(0, V, size=(B, T), dtype=np.uint32)
    feats = rng.standard_normal((V, 156)).astype(np.float32) * 0.2

    report = {}
    for name, mixers, kvh, fdim, fgate in configs:
        spec1 = make_spec(
            mixers=mixers, vocab=V, width=D, heads=H, kvheads=kvh, ff=FF,
            batch=B, time=T, mpk_states=8, wedge_rank=12,
            feat_dim=fdim, feat_gate=fgate, mup_d_base=128, mm_mode=1, threads=1, seed=101,
        )
        spec2 = make_spec(
            mixers=mixers, vocab=V, width=D, heads=H, kvheads=kvh, ff=FF,
            batch=B, time=T, mpk_states=8, wedge_rank=12,
            feat_dim=fdim, feat_gate=fgate, mup_d_base=128, mm_mode=1, threads=2, seed=101,
        )
        with AmixModel(lib, spec1) as m1, AmixModel(lib, spec2) as m2:
            if fdim > 0:
                m1.set_vocab_feats(feats)
                m2.set_vocab_feats(feats)
            w0 = m1.weights_view().copy()
            lay = m1.layout()

            # 1T vs 2T exact determinism
            lg1 = m1.forward(tokens)
            lg2 = m2.forward(tokens)
            det_fwd_bits = int(np.count_nonzero(lg1.view(np.uint32) != lg2.view(np.uint32)))

            loss1 = m1.loss_backward(tokens, targets)
            loss2 = m2.loss_backward(tokens, targets)
            g1 = m1.grads_view().copy()
            g2 = m2.grads_view().copy()
            det_bwd_bits = int(np.count_nonzero(g1.view(np.uint32) != g2.view(np.uint32)))
            det_loss_eq = (loss1 == loss2)

            # Bit-matched PyTorch 2.16 twin
            pt = TorchAdvMixer(
                lay, mixers, vocab=V, width=D, heads=H, kvheads=kvh, ff=FF, max_t=T,
                mpk_states=8, wedge_rank=12, feat_dim=fdim, feat_gate=fgate, rec_dtype=torch.float64,
            )
            if fdim > 0:
                pt.set_vocab_feats(torch.from_numpy(feats))
            pt.from_bcir(torch.from_numpy(w0))
            pt.zero_grad()
            lg_pt = pt(torch.from_numpy(tokens.astype(np.int64)))
            loss_pt = F.cross_entropy(lg_pt.reshape(-1, V), torch.from_numpy(targets.astype(np.int64)).reshape(-1))
            loss_pt.backward()
            g_pt = pt.grads_to_bcir(m1.n_params).numpy()

            fwd_rel = float(np.linalg.norm(lg1 - lg_pt.detach().numpy()) / (np.linalg.norm(lg_pt.detach().numpy()) + 1e-30))
            loss_abs = abs(loss1 - float(loss_pt.item()))
            grad_rel = float(np.linalg.norm(g1 - g_pt) / (np.linalg.norm(g_pt) + 1e-30))

            # Per-tensor worst gradient relative error
            worst_t, worst_rel = "", 0.0
            for t in lay:
                o, n = t["offset"], t["rows"] * t["cols"]
                r = float(np.linalg.norm(g1[o:o+n] - g_pt[o:o+n]) / (np.linalg.norm(g_pt[o:o+n]) + 1e-12))
                if r > worst_rel:
                    worst_rel, worst_t = r, t["name"]

            # 1-step mup_v1 AdamW parity vs PyTorch fused AdamW
            m2.opt_step(lr=1e-3, beta1=0.9, beta2=0.95, eps=1e-8, wd=0.1, clip=1.0)
            w_bcir_1 = m2.weights_view().copy()
            opt_pt = torch.optim.AdamW(
                pt.mup_param_groups(lr=1e-3, wd=0.1, mup_d_base=128),
                betas=(0.9, 0.95), eps=1e-8, fused=True,
            )
            torch.nn.utils.clip_grad_norm_(pt.parameters(), 1.0)
            opt_pt.step()
            w_pt_1 = pt.to_bcir(m1.n_params).numpy()
            opt_rel = float(np.linalg.norm(w_bcir_1 - w_pt_1) / (np.linalg.norm(w_pt_1) + 1e-30))

            # Prefill vs Cached B=1 Decode parity (FP32 and F16C) on row 0 of m1 (unmodified weights)
            lg_prefill = lg1[0]  # [T, V]
            with m1.create_decoder(T + 4, use_f16c=False) as dec32, m1.create_decoder(T + 4, use_f16c=True) as dec16:
                out32 = np.stack([dec32.step(int(tokens[0, t]), True) for t in range(T)], axis=0)
                out16 = np.stack([dec16.step(int(tokens[0, t]), True) for t in range(T)], axis=0)
            dec32_rel = float(np.linalg.norm(out32 - lg_prefill) / (np.linalg.norm(lg_prefill) + 1e-30))
            dec16_rel = float(np.linalg.norm(out16 - lg_prefill) / (np.linalg.norm(lg_prefill) + 1e-30))

            # PyTorch cached B=1 decode vs PyTorch prefill parity
            pt.from_bcir(torch.from_numpy(w0))
            pt_cache = pt.init_decode_cache(T + 4, dtype=torch.float32)
            out_pt_dec = np.stack([pt.decode_step(int(tokens[0, t]), pt_cache, True).numpy() for t in range(T)], axis=0)
            pt_dec_rel = float(np.linalg.norm(out_pt_dec - lg_pt[0].detach().numpy()) / (np.linalg.norm(lg_pt[0].detach().numpy()) + 1e-30))

            ok = (
                det_fwd_bits == 0 and det_bwd_bits == 0 and det_loss_eq
                and fwd_rel < 2e-5 and loss_abs < 2e-5 and grad_rel < 5e-5
                and opt_rel < 5e-5 and dec32_rel < 2e-5 and dec16_rel < 1e-2 and pt_dec_rel < 2e-5
            )
            row = {
                "n_params": m1.n_params,
                "det_1T_2T_fwd_diff_bits": det_fwd_bits,
                "det_1T_2T_bwd_diff_bits": det_bwd_bits,
                "det_loss_exact": det_loss_eq,
                "fwd_rel_l2_vs_pytorch": fwd_rel,
                "loss_abs_diff_vs_pytorch": loss_abs,
                "grad_rel_l2_vs_pytorch": grad_rel,
                "worst_tensor_grad": {"name": worst_t, "rel_l2": worst_rel},
                "opt_1step_rel_l2_vs_pytorch": opt_rel,
                "decode_fp32_vs_prefill_rel_l2": dec32_rel,
                "decode_f16c_vs_prefill_rel_l2": dec16_rel,
                "pytorch_decode_vs_prefill_rel_l2": pt_dec_rel,
                "passed": ok,
            }
            report[name] = row
            print(
                f"  [{ 'PASS' if ok else 'FAIL' }] {name:16s} | 1T==2T=({det_fwd_bits},{det_bwd_bits}) | "
                f"fwd={fwd_rel:.2e} loss={loss_abs:.2e} grad={grad_rel:.2e} (worst {worst_t}:{worst_rel:.2e}) | "
                f"opt1={opt_rel:.2e} | dec32={dec32_rel:.2e} dec16={dec16_rel:.2e}"
            )
            if not ok:
                raise RuntimeError(f"Parity gate FAILED on {name}: {row}")
    return report


def run_microkernel_roofline(lib) -> dict:
    print("\n=== STAGE 0B: HASWELL-EP MICROKERNEL ROOFLINE (2 THREADS, 147.2 GFLOP/s PEAK) ===")
    torch.set_num_threads(2)
    psz = lib.bcir_tensor_pool_size(2)
    pmem = ctypes.create_string_buffer(psz)
    pool = lib.bcir_tensor_pool_init(pmem, psz, 2)
    fp = ctypes.POINTER(ctypes.c_float)
    dp = ctypes.POINTER(ctypes.c_double)
    u32p = ctypes.POINTER(ctypes.c_uint32)
    u8p = ctypes.POINTER(ctypes.c_uint8)
    i16p = ctypes.POINTER(ctypes.c_int16)
    res = {"host_peak_fp32_gflops": 147.2, "cpu_caps_mask": int(lib.bcir_asm_avx2_available()), "kernels": {}}

    try:
        # 1. KERN_0 SGEMM vs PyTorch MKL SGEMM
        gemm_rows = []
        for M, N, K in [(2048, 768, 256), (2048, 4096, 256), (4096, 8192, 256)]:
            A = np.random.randn(M, K).astype(np.float32)
            B = np.random.randn(N, K).astype(np.float32)
            C = np.zeros((M, N), dtype=np.float32)
            At, Bt = torch.from_numpy(A), torch.from_numpy(B)
            t_bcir = bench_ms(lambda: lib.bcir_asm_avx2_mm_fused_pool(
                pool, 0, 1, M, N, K, 1.0, A.ctypes.data_as(fp), B.ctypes.data_as(fp), 0.0, C.ctypes.data_as(fp)), 3, 10)
            t_pt = bench_ms(lambda: F.linear(At, Bt), 3, 10)
            flops = 2.0 * M * N * K
            g_bcir = flops / (t_bcir * 1e6)
            g_pt = flops / (t_pt * 1e6)
            gemm_rows.append({
                "shape": f"{M}x{N}x{K}", "bcir_ms": round(t_bcir, 3), "pt_ms": round(t_pt, 3),
                "bcir_gflops": round(g_bcir, 2), "pt_gflops": round(g_pt, 2),
                "bcir_pct_peak": round(100.0 * g_bcir / 147.2, 1),
                "speedup_vs_pt": round(t_pt / t_bcir, 3),
            })
            print(f"  KERN_0  SGEMM {M}x{N}x{K:3d}: BCIR={t_bcir:6.2f} ms ({g_bcir:5.1f} GF/s, {100*g_bcir/147.2:4.1f}%) | PT={t_pt:6.2f} ms ({g_pt:5.1f} GF/s) | {t_pt/t_bcir:.2f}x")
        res["kernels"]["KERN_0_SGEMM"] = gemm_rows

        # 2. KERN_13 CE Loss (PR #869 shape 4096x8192 & study shape 2048x4096)
        ce_rows = []
        for N, V in [(2048, 4096), (4096, 8192)]:
            lg = np.random.randn(N, V).astype(np.float32)
            tg = np.random.randint(0, V, size=(N,), dtype=np.uint32)
            dl = np.empty_like(lg)
            ws = np.empty(N, dtype=np.float64)
            lgt = torch.from_numpy(lg).requires_grad_(True)
            tgt = torch.from_numpy(tg.astype(np.int64))
            t_bcir = bench_ms(lambda: lib.bcir_asm_avx2_ce_loss_pool(
                pool, N, V, lg.ctypes.data_as(fp), tg.ctypes.data_as(u32p), dl.ctypes.data_as(fp), ws.ctypes.data_as(dp)), 2, 8)
            def pt_ce():
                lgt.grad = None
                F.cross_entropy(lgt, tgt).backward()
            t_pt = bench_ms(pt_ce, 2, 8)
            ce_rows.append({"shape": f"{N}x{V}", "bcir_ms": round(t_bcir, 3), "pt_ms": round(t_pt, 3), "speedup_vs_pt": round(t_pt / t_bcir, 2)})
            print(f"  KERN_13 CE    {N}x{V:4d}: BCIR={t_bcir:6.2f} ms | PT={t_pt:6.2f} ms | BCIR {t_pt/t_bcir:.2f}x faster")
        res["kernels"]["KERN_13_CE_LOSS"] = ce_rows

        # 3. KERN_14 MPK Scan Fwd+Bwd (PR #869 shape B=8,T=512,H=4,S=16,dh=64 & B=8,T=256)
        mpk_rows = []
        for B, T in [(8, 256), (8, 512)]:
            H, S, dh = 4, 16, 64
            ws_n = lib.bcir_asm_avx2_mpk_scan_ws_doubles(B, T, H, S, dh)
            ws = np.zeros(ws_n, dtype=np.float64)
            q = np.random.randn(B, T, H, dh).astype(np.float32)
            k = np.random.randn(B, T, H, dh).astype(np.float32)
            v = np.random.randn(B, T, H, dh).astype(np.float32)
            rp = np.random.randn(B, T, H).astype(np.float32)
            tr = np.random.randn(H, S * S).astype(np.float32)
            u = np.random.randn(H, S * dh).astype(np.float32)
            qn = np.full(H, -4.0, dtype=np.float32)
            p0 = np.full(H, -0.5, dtype=np.float32)
            br = np.full(H, -1.0, dtype=np.float32)
            y = np.zeros_like(q); dy = np.random.randn(B, T, H, dh).astype(np.float32)
            dq, dk, dv, dr = np.zeros_like(q), np.zeros_like(k), np.zeros_like(v), np.zeros_like(rp)
            dt, du, dqn, dp0, dbr = np.zeros_like(tr), np.zeros_like(u), np.zeros_like(qn), np.zeros_like(p0), np.zeros_like(br)
            def bcir_mpk():
                lib.bcir_asm_avx2_mpk_scan_fwd_pool(pool, B, T, H, S, dh,
                    q.ctypes.data_as(fp), k.ctypes.data_as(fp), v.ctypes.data_as(fp), rp.ctypes.data_as(fp),
                    tr.ctypes.data_as(fp), u.ctypes.data_as(fp), qn.ctypes.data_as(fp), p0.ctypes.data_as(fp), br.ctypes.data_as(fp),
                    y.ctypes.data_as(fp), ws.ctypes.data_as(dp))
                lib.bcir_asm_avx2_mpk_scan_bwd_pool(pool, B, T, H, S, dh,
                    q.ctypes.data_as(fp), k.ctypes.data_as(fp), v.ctypes.data_as(fp), rp.ctypes.data_as(fp),
                    tr.ctypes.data_as(fp), u.ctypes.data_as(fp), qn.ctypes.data_as(fp), p0.ctypes.data_as(fp), br.ctypes.data_as(fp),
                    dy.ctypes.data_as(fp), dq.ctypes.data_as(fp), dk.ctypes.data_as(fp), dv.ctypes.data_as(fp), dr.ctypes.data_as(fp),
                    dt.ctypes.data_as(fp), du.ctypes.data_as(fp), dqn.ctypes.data_as(fp), dp0.ctypes.data_as(fp), dbr.ctypes.data_as(fp),
                    ws.ctypes.data_as(dp))
            t_bcir = bench_ms(bcir_mpk, 1, 5)
            qt, kt, vt, rpt = [torch.from_numpy(a.copy()).requires_grad_(True) for a in (q, k, v, rp)]
            trt, ut, qnt, p0t, brt = [torch.from_numpy(a.copy()).requires_grad_(True) for a in (tr, u, qn, p0, br)]
            dyt = torch.from_numpy(dy)
            def pt_mpk(rec_dt):
                for x in (qt, kt, vt, rpt, trt, ut, qnt, p0t, brt):
                    x.grad = None
                out = mpk_scan(qt, kt, vt, rpt, trt, ut, qnt, p0t, brt, S, rec_dt)
                out.backward(dyt)
            t_pt64 = bench_ms(lambda: pt_mpk(torch.float64), 1, 3)
            t_pt32 = bench_ms(lambda: pt_mpk(torch.float32), 1, 3)
            mpk_rows.append({
                "shape": f"B{B}_T{T}_H{H}_S{S}_dh{dh}",
                "bcir_fp64_ms": round(t_bcir, 2), "pt_fp64_ms": round(t_pt64, 2), "pt_fp32_ms": round(t_pt32, 2),
                "speedup_vs_pt64": round(t_pt64 / t_bcir, 2), "speedup_vs_pt32": round(t_pt32 / t_bcir, 2),
            })
            print(f"  KERN_14 MPK   B{B}xT{T}: BCIR(FP64)={t_bcir:6.2f} ms | PT(FP64)={t_pt64:7.2f} ms ({t_pt64/t_bcir:.2f}x) | PT(FP32)={t_pt32:6.2f} ms ({t_pt32/t_bcir:.2f}x)")
        res["kernels"]["KERN_14_MPK_SCAN"] = mpk_rows

        # 4. KERN_15 Global Plucker Wedge R=22 Fwd+Bwd
        B, T, R = 8, 512, 22
        P = R * (R - 1) // 2
        z = np.random.randn(B, T, R).astype(np.float32)
        vc = np.zeros_like(z); pout = np.zeros((B, T, P), dtype=np.float32); cout = np.zeros_like(z)
        dp_in = np.random.randn(B, T, P).astype(np.float32); dc_in = np.random.randn(B, T, R).astype(np.float32)
        dz = np.zeros_like(z)
        def bcir_wedge():
            lib.bcir_asm_avx2_wedge_fwd_pool(pool, B, T, R, z.ctypes.data_as(fp), vc.ctypes.data_as(fp), pout.ctypes.data_as(fp), cout.ctypes.data_as(fp))
            lib.bcir_asm_avx2_wedge_bwd_pool(pool, B, T, R, z.ctypes.data_as(fp), vc.ctypes.data_as(fp), pout.ctypes.data_as(fp), dp_in.ctypes.data_as(fp), dc_in.ctypes.data_as(fp), dz.ctypes.data_as(fp))
        t_bcir = bench_ms(bcir_wedge, 2, 8)
        zt = torch.from_numpy(z.copy()).requires_grad_(True)
        dpt, dct = torch.from_numpy(dp_in), torch.from_numpy(dc_in)
        def pt_wedge():
            zt.grad = None
            po, co = wedge_head(zt, torch.float64)
            (po * dpt).sum().add((co * dct).sum()).backward()
        t_pt = bench_ms(pt_wedge, 2, 8)
        res["kernels"]["KERN_15_WEDGE"] = {"shape": f"B{B}_T{T}_R{R}", "bcir_ms": round(t_bcir, 3), "pt_ms": round(t_pt, 3), "speedup_vs_pt": round(t_pt / t_bcir, 2)}
        print(f"  KERN_15 WEDGE B{B}xT{T} R{R}: BCIR={t_bcir:6.2f} ms | PT={t_pt:6.2f} ms | BCIR {t_pt/t_bcir:.2f}x faster")

        # 5. KERN_16 Flash GQA Fwd+Bwd
        gqa_rows = []
        for B, T, H, HKV, dh in [(8, 256, 4, 2, 64), (8, 512, 4, 2, 64), (8, 512, 4, 1, 64)]:
            sc = 1.0 / math.sqrt(dh)
            q = np.random.randn(B, T, H, dh).astype(np.float32)
            k = np.random.randn(B, T, HKV, dh).astype(np.float32)
            v = np.random.randn(B, T, HKV, dh).astype(np.float32)
            o = np.zeros_like(q); lse = np.zeros((B, H, T), dtype=np.float32)
            do = np.random.randn(B, T, H, dh).astype(np.float32)
            dq, dk, dv = np.zeros_like(q), np.zeros_like(k), np.zeros_like(v)
            def bcir_gqa():
                lib.bcir_asm_avx2_flash_gqa_fwd_pool(pool, B, T, H, HKV, dh, sc, q.ctypes.data_as(fp), k.ctypes.data_as(fp), v.ctypes.data_as(fp), o.ctypes.data_as(fp), lse.ctypes.data_as(fp))
                lib.bcir_asm_avx2_flash_gqa_bwd_pool(pool, B, T, H, HKV, dh, sc, q.ctypes.data_as(fp), k.ctypes.data_as(fp), v.ctypes.data_as(fp), o.ctypes.data_as(fp), lse.ctypes.data_as(fp), do.ctypes.data_as(fp), dq.ctypes.data_as(fp), dk.ctypes.data_as(fp), dv.ctypes.data_as(fp))
            t_bcir = bench_ms(bcir_gqa, 2, 6)
            qt = torch.from_numpy(q.transpose(0, 2, 1, 3).copy()).requires_grad_(True)
            kt = torch.from_numpy(k.transpose(0, 2, 1, 3).copy()).requires_grad_(True)
            vt = torch.from_numpy(v.transpose(0, 2, 1, 3).copy()).requires_grad_(True)
            dot = torch.from_numpy(do.transpose(0, 2, 1, 3).copy())
            def pt_gqa():
                qt.grad = kt.grad = vt.grad = None
                out = F.scaled_dot_product_attention(qt, kt, vt, is_causal=True, enable_gqa=(HKV != H))
                out.backward(dot)
            t_pt = bench_ms(pt_gqa, 2, 6)
            gqa_rows.append({"shape": f"B{B}_T{T}_H{H}_KV{HKV}_dh{dh}", "bcir_ms": round(t_bcir, 2), "pt_ms": round(t_pt, 2), "speedup_vs_pt": round(t_pt / t_bcir, 2)})
            print(f"  KERN_16 FGQA  B{B}xT{T} KV{HKV}: BCIR={t_bcir:6.2f} ms | PT={t_pt:6.2f} ms | BCIR {t_pt/t_bcir:.2f}x faster")
        res["kernels"]["KERN_16_FLASH_GQA"] = gqa_rows

        # 6. KERN_17 Exact Q15 Top-K vs PyTorch FP32 cdist+topk
        NP, DIM, K = 8192, 64, 8
        q15 = np.random.randint(-30000, 30000, size=(DIM,), dtype=np.int16)
        p15 = np.random.randint(-30000, 30000, size=(NP, DIM), dtype=np.int16)
        elig = (np.random.rand(NP) > 0.25).astype(np.uint8)
        matches = (BcirAsmQ15Match * K)()
        mcount = ctypes.c_size_t(0)
        t_bcir_us = bench_ms(lambda: lib.bcir_asm_avx2_q15_topk(
            q15.ctypes.data_as(i16p), p15.ctypes.data_as(i16p), elig.ctypes.data_as(u8p),
            NP, DIM, K, matches, K, ctypes.byref(mcount)), 5, 40) * 1000.0
        qf = torch.from_numpy(q15.astype(np.float32)).unsqueeze(0)
        pf = torch.from_numpy(p15.astype(np.float32))
        em = torch.from_numpy(elig.astype(bool))
        def pt_q15():
            d2 = (pf - qf).pow(2).sum(dim=-1)
            d2 = d2.masked_fill(~em, float("inf"))
            return torch.topk(d2, K, largest=False)
        t_pt_us = bench_ms(pt_q15, 5, 40) * 1000.0
        res["kernels"]["KERN_17_Q15_TOPK"] = {
            "shape": f"N{NP}_D{DIM}_K{K}", "bcir_us": round(t_bcir_us, 1),
            "pt_fp32_us": round(t_pt_us, 1), "speedup_vs_pt": round(t_pt_us / t_bcir_us, 2),
        }
        print(f"  KERN_17 Q15TK N{NP}xD{DIM}: BCIR={t_bcir_us:6.1f} us | PT(FP32)={t_pt_us:6.1f} us | BCIR {t_pt_us/t_bcir_us:.2f}x faster")
    finally:
        lib.bcir_tensor_pool_stop(pool)
    return res


def main():
    lib = load_lib(WORK / "lib/libbcir_avx2_mixer.so")
    out_dir = WORK / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    parity = run_parity_gate(lib)
    roof = run_microkernel_roofline(lib)
    payload = {"stage0a_parity": parity, "stage0b_roofline": roof}
    (out_dir / "stage0_parity_and_roofline.json").write_text(json.dumps(payload, indent=2) + "\n")
    print(f"\nSaved {out_dir / 'stage0_parity_and_roofline.json'}")


if __name__ == "__main__":
    main()
