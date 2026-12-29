"""Track 2: True Cached B=1 Autoregressive Decode at T=256, 1024, 4096 on Trained L1 Checkpoints.

Compares BCIR AVX2 (KERN_7 F16C GEMV + KERN_8 Head-Major F16C GQA + exact MPK/Wedge,
and KERN_6 FP32 GEMV) against PyTorch 2.16 (FP32 and BF16 cached decode) on the exact
same saved L1 trained weights across B0_GQA, WG11_WedgeGQA, MWMG_Hybrid, and Triad_GW_UniSLM.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np
import torch

WORK = Path(
    "/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/"
    "5124d9cd-2278-46fe-b98a-b6c13dc72259/scratch/avx2_mixer_vs_pytorch_work"
)
DATA_BASE = Path(
    "/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/"
    "5124d9cd-2278-46fe-b98a-b6c13dc72259/scratch/kv_study_work/data"
)
sys.path.insert(0, str(WORK / "src"))

from amix_py import AmixModel, load_lib, make_spec  # noqa: E402
from torch_adv_mixer import TorchAdvMixer  # noqa: E402
from unicode_vocab_features import F_DIM, build_bpe4096_uc8b_features  # noqa: E402


def bench_decode_bcir(dec, prompt_tokens: np.ndarray, contexts: tuple[int, ...], n_gen: int = 32):
    dec.reset()
    res = {}
    pos = 0
    for ctx in contexts:
        while pos < ctx:
            dec.step(int(prompt_tokens[pos]), return_logits=False)
            pos += 1
        # Warmup 4 tokens, then time n_gen tokens with full lm_head logits
        for w in range(4):
            dec.step(int(prompt_tokens[pos + w]), return_logits=True)
        pos += 4
        t0 = time.perf_counter()
        last_logits = None
        for g in range(n_gen):
            last_logits = dec.step(int(prompt_tokens[pos + g]), return_logits=True)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        pos += n_gen
        ms_tok = dt_ms / n_gen
        res[f"T{ctx}"] = {
            "ms_per_tok": round(ms_tok, 3),
            "tok_s": round(1000.0 / ms_tok, 1),
            "last_logits": last_logits,
        }
    return res


def bench_decode_pytorch(pt: TorchAdvMixer, max_ctx: int, dtype: torch.dtype,
                         prompt_tokens: np.ndarray, contexts: tuple[int, ...], n_gen: int = 32):
    cache = pt.init_decode_cache(max_ctx, dtype=dtype)
    res = {}
    pos = 0
    for ctx in contexts:
        while pos < ctx:
            pt.decode_step(int(prompt_tokens[pos]), cache, return_logits=False)
            pos += 1
        for w in range(4):
            pt.decode_step(int(prompt_tokens[pos + w]), cache, return_logits=True)
        pos += 4
        t0 = time.perf_counter()
        last_logits = None
        for g in range(n_gen):
            last_logits = pt.decode_step(int(prompt_tokens[pos + g]), cache, return_logits=True)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        pos += n_gen
        ms_tok = dt_ms / n_gen
        res[f"T{ctx}"] = {
            "ms_per_tok": round(ms_tok, 3),
            "tok_s": round(1000.0 / ms_tok, 1),
            "last_logits": last_logits.numpy(),
        }
    return res


def main():
    print("=== TRACK 2: CACHED B=1 DECODE AT T=256, 1024, 4096 ON TRAINED L1 CHECKPOINTS ===")
    torch.set_num_threads(2)
    lib = load_lib(WORK / "lib/libbcir_avx2_mixer.so")
    uc8b_feats = build_bpe4096_uc8b_features(
        DATA_BASE / "corpus/tokenizer_bpe4096.json", 4096, WORK / "data/bpe4096_uc8b_f156.npy"
    )
    prompt = np.fromfile(DATA_BASE / "corpus/test_bcir.bin", dtype=np.uint16)[:4300].astype(np.uint32)
    t1b = json.loads((WORK / "results/track1b_l1_training.json").read_text())
    contexts = (256, 1024, 4096)
    max_ctx = 4200

    # Pick seed 101 BCIR trained checkpoint for each of the 4 core architectures
    target_arms = ["B0_GQA", "WG11_WedgeGQA", "MWMG_Hybrid", "Triad_GW_UniSLM"]
    by_arm = {
        r["arm"]: r
        for r in t1b["runs"]
        if r["engine"] == "BCIR_AVX2" and r["seed"] == 101 and r["arm"] in target_arms
    }

    rows = []
    for aname in target_arms:
        r = by_arm[aname]
        sp = make_spec(
            mixers=r["mixers"], vocab=4096, width=256, heads=4, kvheads=r["kvheads"],
            ff=r["ff"], batch=1, time=16, feat_dim=r["feat_dim"], feat_gate=r["feat_gate"],
            threads=2, seed=101,
        )
        with AmixModel(lib, sp) as m:
            if r["feat_dim"] > 0:
                m.set_vocab_feats(uc8b_feats)
            m.load_checkpoint(r["checkpoint"])
            lay = m.layout()
            w_flat = m.weights_view().copy()

            with m.create_decoder(max_ctx, use_f16c=True) as d16, m.create_decoder(max_ctx, use_f16c=False) as d32:
                state_f16_mib = d16.kv_state_bytes() / (1024**2)
                state_f32_mib = d32.kv_state_bytes() / (1024**2)
                # Compute exact 4096-token KV+rec state payload cleanly
                res_b16 = bench_decode_bcir(d16, prompt, contexts, n_gen=32)
                res_b32 = bench_decode_bcir(d32, prompt, contexts, n_gen=32)

        pt = TorchAdvMixer(
            lay, r["mixers"], vocab=4096, width=256, heads=4, kvheads=r["kvheads"],
            ff=r["ff"], max_t=16, feat_dim=r["feat_dim"], feat_gate=r["feat_gate"],
            rec_dtype=torch.float64,
        )
        if r["feat_dim"] > 0:
            pt.set_vocab_feats(torch.from_numpy(uc8b_feats))
        pt.from_bcir(torch.from_numpy(w_flat))
        res_pt32 = bench_decode_pytorch(pt, max_ctx, torch.float32, prompt, contexts, n_gen=32)
        res_pt16 = bench_decode_pytorch(pt, max_ctx, torch.bfloat16, prompt, contexts, n_gen=32)

        # Fidelity & top-1 agreement at T=4096 vs FP32 exact reference
        ref_lg = res_pt32["T4096"]["last_logits"]
        b32_rel = float(np.linalg.norm(res_b32["T4096"]["last_logits"] - ref_lg) / (np.linalg.norm(ref_lg) + 1e-30))
        b16_rel = float(np.linalg.norm(res_b16["T4096"]["last_logits"] - ref_lg) / (np.linalg.norm(ref_lg) + 1e-30))
        pt16_rel = float(np.linalg.norm(res_pt16["T4096"]["last_logits"] - ref_lg) / (np.linalg.norm(ref_lg) + 1e-30))
        b16_top1_eq = int(np.argmax(res_b16["T4096"]["last_logits"]) == np.argmax(ref_lg))
        b32_top1_eq = int(np.argmax(res_b32["T4096"]["last_logits"]) == np.argmax(ref_lg))

        def strip_lg(d):
            return {k: {kk: vv for kk, vv in v.items() if kk != "last_logits"} for k, v in d.items()}

        row = {
            "arm": aname,
            "checkpoint": r["checkpoint"],
            "n_params": r["n_params"],
            "kvheads": r["kvheads"],
            "mixers": r["mixers"],
            "state_4k_f16_mib": round(state_f16_mib * (4096.0 / max_ctx), 3),
            "state_4k_fp32_mib": round(state_f32_mib * (4096.0 / max_ctx), 3),
            "bcir_f16c": strip_lg(res_b16),
            "bcir_fp32": strip_lg(res_b32),
            "pytorch_fp32": strip_lg(res_pt32),
            "pytorch_bf16": strip_lg(res_pt16),
            "speedup_bcir_f16c_vs_pt_fp32_T4096": round(res_b16["T4096"]["tok_s"] / res_pt32["T4096"]["tok_s"], 2),
            "speedup_bcir_f16c_vs_pt_bf16_T4096": round(res_b16["T4096"]["tok_s"] / res_pt16["T4096"]["tok_s"], 2),
            "speedup_bcir_fp32_vs_pt_fp32_T4096": round(res_b32["T4096"]["tok_s"] / res_pt32["T4096"]["tok_s"], 2),
            "T4096_logit_rel_l2_bcir_fp32_vs_pt_fp32": round(b32_rel, 6),
            "T4096_logit_rel_l2_bcir_f16c_vs_pt_fp32": round(b16_rel, 5),
            "T4096_logit_rel_l2_pt_bf16_vs_pt_fp32": round(pt16_rel, 5),
            "T4096_top1_match_bcir_fp32": bool(b32_top1_eq),
            "T4096_top1_match_bcir_f16c": bool(b16_top1_eq),
        }
        rows.append(row)
        print(
            f"  {aname:16s} | 4K F16={row['state_4k_f16_mib']:5.2f} MiB | "
            f"T4096: BCIR-F16C={row['bcir_f16c']['T4096']['tok_s']:6.1f} tok/s | "
            f"BCIR-FP32={row['bcir_fp32']['T4096']['tok_s']:6.1f} | "
            f"PT-FP32={row['pytorch_fp32']['T4096']['tok_s']:5.1f} ({row['speedup_bcir_f16c_vs_pt_fp32_T4096']:.2f}x) | "
            f"PT-BF16={row['pytorch_bf16']['T4096']['tok_s']:5.1f} ({row['speedup_bcir_f16c_vs_pt_bf16_T4096']:.2f}x) | "
            f"rel32={b32_rel:.2e} rel16={b16_rel:.2e} top1={bool(b16_top1_eq)}"
        )

    out_p = WORK / "results/track2_cached_decode_4k.json"
    out_p.write_text(json.dumps({"contexts": list(contexts), "n_gen": 32, "rows": rows}, indent=2) + "\n")
    print(f"Saved {out_p}")


if __name__ == "__main__":
    main()
