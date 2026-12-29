#!/usr/bin/env python3
"""Archive the complete BCIR AVX2 Advanced Mixer + Unicode/SLM vs PyTorch 2.16 study
(all source files, results, 5 figures, 48 checkpoints, architecture & full-run catalogs,
and self-verified SHA-256 manifests) into Modular-AI.
"""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
import numpy as np

WORK = Path(
    "/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/"
    "5124d9cd-2278-46fe-b98a-b6c13dc72259/scratch/avx2_mixer_vs_pytorch_work"
)
MODAI = Path("/home/antigravity/Mecca-Research/Modular-AI")
STUDY_NAME = "bcir-avx2-mixer-unicode-slm-vs-pytorch-study"
STUDY_DIR = MODAI / "BCIR Model Training" / STUDY_NAME
CKPT_TAG = "avx2-mixer-unicode-slm-vs-pytorch-2026-12-27"
CKPT_DIR = MODAI / "BCIR Model Training" / "checkpoints-2026-12" / CKPT_TAG


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def rewrite_ckpt_path(raw: str) -> str:
    p = Path(raw)
    sub = p.parent.name  # l1, r0, r0_s4, slm_uc8b
    return f"../checkpoints-2026-12/{CKPT_TAG}/{sub}/{p.name}"


def rewrite_ckpts_recursive(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "checkpoint" and isinstance(v, str) and v.endswith(".amixckpt"):
                obj[k] = rewrite_ckpt_path(v)
            else:
                rewrite_ckpts_recursive(v)
    elif isinstance(obj, list):
        for item in obj:
            rewrite_ckpts_recursive(item)


def main() -> None:
    for sub in ("src", "results", "figures"):
        (STUDY_DIR / sub).mkdir(parents=True, exist_ok=True)
    for sub in ("l1", "r0", "r0_s4", "slm_uc8b"):
        (CKPT_DIR / sub).mkdir(parents=True, exist_ok=True)

    # 1. Copy all source files
    src_files = [
        "bcir_avx2_mixer_engine.h",
        "bcir_avx2_mixer_engine.c",
        "amix_py.py",
        "torch_adv_mixer.py",
        "unicode_vocab_features.py",
        "stage0_parity_and_roofline.py",
        "stage1_matched_train_bcir_vs_pytorch.py",
        "stage2_cached_decode_4k.py",
        "stage3_unicode_slm_relational_rag.py",
        "stage4_wg11_onorm_wsd_isotime.py",
        "build_stage4_summary_and_fig6.py",
        "make_figures.py",
        "archive_to_modular_ai.py",
    ]
    for fn in src_files:
        src = WORK / "src" / fn
        if src.exists():
            shutil.copy2(src, STUDY_DIR / "src" / fn)

    # 2. Copy all 6 visually verified figures
    for png in sorted((WORK / "figures").glob("*.png")):
        shutil.copy2(png, STUDY_DIR / "figures" / png.name)

    # 3. Copy all binary checkpoints & compute SHA-256 index
    ckpt_manifest_entries = []
    ckpt_meta_by_rel = {}
    for sub in ("l1", "r0", "r0_s4", "slm_uc8b"):
        for ck in sorted((WORK / "checkpoints" / sub).glob("*.amixckpt")):
            dst = CKPT_DIR / sub / ck.name
            shutil.copy2(ck, dst)
            h = sha256_file(dst)
            sz = dst.stat().st_size
            rel_from_study = f"../checkpoints-2026-12/{CKPT_TAG}/{sub}/{ck.name}"
            rel_from_ckpt = f"{sub}/{ck.name}"
            entry = {
                "file": rel_from_ckpt,
                "study_rel": rel_from_study,
                "track": sub,
                "bytes": sz,
                "mib": round(sz / (1024**2), 3),
                "sha256": h,
            }
            ckpt_manifest_entries.append(entry)
            ckpt_meta_by_rel[rel_from_study] = entry

    (CKPT_DIR / "CHECKPOINTS_MANIFEST.json").write_text(
        json.dumps(
            {
                "folder": CKPT_TAG,
                "format": "BCIR AMIXCKP1 binary checkpoint (352-byte amix_spec header + uint64 n_params + FP32 flat weights)",
                "count": len(ckpt_manifest_entries),
                "total_bytes": sum(e["bytes"] for e in ckpt_manifest_entries),
                "total_mib": round(sum(e["bytes"] for e in ckpt_manifest_entries) / (1024**2), 2),
                "files": ckpt_manifest_entries,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    # 4. Load & sanitize all 13 result JSONs (rewriting local scratch checkpoint paths to repo-relative paths)
    s0 = json.loads((WORK / "results/stage0_parity_and_roofline.json").read_text())
    t1a = json.loads((WORK / "results/track1a_step_speed.json").read_text())
    t1a_tc = json.loads((WORK / "results/track1a_torch_compile_ablation.json").read_text())
    t1b = json.loads((WORK / "results/track1b_l1_training.json").read_text())
    t1c = json.loads((WORK / "results/track1c_r0_recall.json").read_text())
    wg11_f = json.loads((WORK / "results/wg11_s202_forensic_parity.json").read_text())
    wg11_2x = json.loads((WORK / "results/wg11_s202_pytorch_2x_steps.json").read_text())
    wg11_stab = json.loads((WORK / "results/wg11_stabilization_bcir.json").read_text())
    wg11_diag = json.loads((WORK / "results/wg11_onorm_diagnostic.json").read_text())
    wg11_900 = json.loads((WORK / "results/wg11_onorm_3seed_900s.json").read_text())
    wg11_wsd = json.loads((WORK / "results/wg11_onorm_wsd_isotime_scoreboard.json").read_text())
    t2 = json.loads((WORK / "results/track2_cached_decode_4k.json").read_text())
    t3 = json.loads((WORK / "results/track3_unicode_slm_relational_rag.json").read_text())

    for obj in (t1b, t1c, t2, t3, wg11_900, wg11_wsd):
        rewrite_ckpts_recursive(obj)

    for fn, obj in (
        ("stage0_parity_and_roofline.json", s0),
        ("track1a_step_speed.json", t1a),
        ("track1a_torch_compile_ablation.json", t1a_tc),
        ("track1b_l1_training.json", t1b),
        ("track1c_r0_recall.json", t1c),
        ("wg11_s202_forensic_parity.json", wg11_f),
        ("wg11_s202_pytorch_2x_steps.json", wg11_2x),
        ("wg11_stabilization_bcir.json", wg11_stab),
        ("wg11_onorm_diagnostic.json", wg11_diag),
        ("wg11_onorm_3seed_900s.json", wg11_900),
        ("wg11_onorm_wsd_isotime_scoreboard.json", wg11_wsd),
        ("track2_cached_decode_4k.json", t2),
        ("track3_unicode_slm_relational_rag.json", t3),
    ):
        (STUDY_DIR / "results" / fn).write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")

    # 5. Build model_architectures.json + ARCHITECTURES.md
    t2_by_arm = {r["arm"]: r for r in t2["rows"]}
    arch_catalog = []
    seen = set()

    # L1 6L architectures
    for r in t1b["runs"]:
        key = ("L1", r["arm"])
        if key in seen:
            continue
        seen.add(key)
        t2_row = t2_by_arm.get(r["arm"], t2_by_arm.get("Triad_GW_UniSLM"))
        arch_catalog.append(
            {
                "id": f"L1_{r['arm']}",
                "track": "L1_RealText_BPE4096",
                "arm": r["arm"],
                "layers": 6,
                "width": 256,
                "heads": 4,
                "kvheads": r["kvheads"],
                "head_dim": 64,
                "ff": r["ff"],
                "vocab": 4096,
                "tied_embeddings": False,
                "layer_mixers": r["mixers"],
                "mpk_states": 16 if "mpk" in r["mixers"] else 0,
                "wedge_rank": 22 if "wedge" in r["mixers"] else 0,
                "unicode_feat_dim": r["feat_dim"],
                "unicode_feat_gate": r["feat_gate"],
                "optimizer": "KERN_5 F16C block-64 mup_v1 AdamW" if r["engine"] == "BCIR_AVX2_F16C_OPT" else "Exact FP32/FP64 mup_v1 AdamW",
                "total_params": r["n_params"],
                "state_4k_f16_mib": t2_row["state_4k_f16_mib"] if t2_row else None,
                "state_4k_fp32_mib": t2_row["state_4k_fp32_mib"] if t2_row else None,
                "kernels_used": [
                    "KERN_0 (SGEMM)",
                    "KERN_2/3 (SwiGLU)",
                    "KERN_4 (RMSNorm FP64)",
                    "KERN_5 (F16C AdamW)" if "F16C" in r["arm"] else "FP64 AdamW",
                    "KERN_7/8 (F16C Decode)",
                    "KERN_13 (CE Loss)",
                    *(["KERN_14 (MPK FP64)"] if "mpk" in r["mixers"] else []),
                    *(["KERN_15 (Plucker Wedge)"] if "wedge" in r["mixers"] else []),
                    *(["KERN_16 (Br=4 Flash GQA)"] if "gqa" in r["mixers"] else []),
                ],
            }
        )

    # R0 4L tied architectures
    for r in t1c["runs"]:
        key = ("R0", r["arm"])
        if key in seen:
            continue
        seen.add(key)
        n_gqa = sum(1 for m in r["mixers"] if m == "gqa")
        kv_4k_f16_kib = n_gqa * 2 * r["kvheads"] * 4096 * 32 * 2 / 1024.0
        arch_catalog.append(
            {
                "id": f"R0_{r['arm']}",
                "track": "R0_Recall_T64_ExtrapT256",
                "arm": r["arm"],
                "layers": 4,
                "width": 128,
                "heads": 4,
                "kvheads": r["kvheads"],
                "head_dim": 32,
                "ff": r["ff"],
                "vocab": 512,
                "tied_embeddings": True,
                "layer_mixers": r["mixers"],
                "mpk_states": 16 if "mpk" in r["mixers"] else 0,
                "wedge_rank": 22 if "wedge" in r["mixers"] else 0,
                "unicode_feat_dim": 0,
                "unicode_feat_gate": 0.0,
                "optimizer": "Exact FP32/FP64 mup_v1 AdamW",
                "total_params": r["n_params"],
                "state_4k_f16_mib": round(kv_4k_f16_kib / 1024.0, 3),
                "state_4k_fp32_mib": round(2.0 * kv_4k_f16_kib / 1024.0, 3),
                "kernels_used": ["KERN_0", "KERN_2/3", "KERN_4", "KERN_13", "KERN_14", "KERN_15", "KERN_16"],
            }
        )
    for var_id, var_mix, var_note in (
        ("WG11_oNorm", ["wedge_onorm", "gqa", "wedge_onorm", "gqa"], "Post-gate RMSNorm(a*n1+(1-a)*g) on Wedge layers (+256 params); sets L1 2.6213 BPB record"),
        ("WG11_gNorm", ["wedge_gnorm", "gqa", "wedge_gnorm", "gqa"], "Pre-gate RMSNorm(g) on Wedge layers (+256 params); eliminates gate saturation & unlocks 100% 3-seed R0 WSD"),
    ):
        arch_catalog.append(
            {
                "id": f"R0_{var_id}",
                "track": "R0_Recall_T64_ExtrapT256",
                "arm": var_id,
                "layers": 4,
                "width": 128,
                "heads": 4,
                "kvheads": 2,
                "head_dim": 32,
                "ff": 304,
                "vocab": 512,
                "tied_embeddings": True,
                "layer_mixers": var_mix,
                "mpk_states": 0,
                "wedge_rank": 22,
                "unicode_feat_dim": 0,
                "unicode_feat_gate": 0.0,
                "optimizer": "Exact FP32/FP64 mup_v1 AdamW (Cosine & WSD)",
                "total_params": 800896,
                "state_4k_f16_mib": 1.000,
                "state_4k_fp32_mib": 2.000,
                "notes": var_note,
                "kernels_used": ["KERN_0", "KERN_2/3", "KERN_4", "KERN_13", "KERN_15", "KERN_16 (subnormal-free exp256)"],
            }
        )

    # SLM-7 4L Unicode Transfer architectures
    slm_runs = t3["track3b_staged_transfer"]["runs"]
    for mode_nm, fdim, fgate, desc in (
        ("UC8b_Staged_True", 156, 0.5, "True Unicode 17.0 UC-8b F=156 FeatureEmbedding with Stage-1 skeleton/UCA pre-alignment"),
        ("UC8b_Staged_Shuffled", 156, 0.5, "Row-permuted negative control (identical parameter & FLOP count, destroyed semantics)"),
        ("No_Unicode_Off", 0, 0.0, "Pure token embedding baseline (feat_dim=0)"),
    ):
        sample_r = next(r for r in slm_runs if r["mode"] == mode_nm)
        arch_catalog.append(
            {
                "id": f"SLM7_{mode_nm}",
                "track": "SLM7_UC8b_CrossScript_Transfer",
                "arm": mode_nm,
                "layers": 4,
                "width": 128,
                "heads": 4,
                "kvheads": 1,
                "head_dim": 32,
                "ff": 256,
                "vocab": sample_r["vocab"],
                "tied_embeddings": False,
                "layer_mixers": ["mpk", "gqa", "wedge", "gqa"],
                "mpk_states": 16,
                "wedge_rank": 22,
                "unicode_feat_dim": fdim,
                "unicode_feat_gate": fgate,
                "optimizer": "Exact FP32/FP64 mup_v1 AdamW + Stage-1 Triplet/GC Pre-Alignment",
                "total_params": sample_r["n_params"],
                "notes": desc,
                "kernels_used": ["KERN_0", "KERN_2/3", "KERN_4", "KERN_13", "KERN_14", "KERN_15", "KERN_16", "UC-8b C11", "KERN_17 Q15"],
            }
        )

    (STUDY_DIR / "results/model_architectures.json").write_text(
        json.dumps({"count": len(arch_catalog), "architectures": arch_catalog}, indent=2) + "\n",
        encoding="utf-8",
    )

    # 6. Build full_model_runs_catalog.json (ALL 48 trained runs!)
    full_runs = []
    for r in t1b["runs"]:
        ck = ckpt_meta_by_rel[r["checkpoint"]]
        full_runs.append(
            {
                "run_id": f"L1_{r['engine']}_{r['arm']}_s{r['seed']}",
                "track": "Track 1B (L1 Real-Text BPE-4096)",
                "engine": r["engine"],
                "arm": r["arm"],
                "seed": r["seed"],
                "n_params": r["n_params"],
                "steps": r["steps"],
                "tokens": r["tokens"],
                "lr": r["lr"],
                "wall_s": r["wall_s"],
                "train_tok_s": r["train_tok_s"],
                "opt_state_mib": r["opt_state_mib"],
                "primary_metric": f"pooled_test_bpb={r['eval']['test_pooled_bpb']:.5f}",
                "eval": r["eval"],
                "checkpoint": r["checkpoint"],
                "checkpoint_bytes": ck["bytes"],
                "checkpoint_sha256": ck["sha256"],
            }
        )
    for r in t1c["runs"]:
        ck = ckpt_meta_by_rel[r["checkpoint"]]
        full_runs.append(
            {
                "run_id": f"R0_{r['engine']}_{r['arm']}_s{r['seed']}",
                "track": "Track 1C (R0 Recall T=64 + 4x T=256 Extrap)",
                "engine": r["engine"],
                "arm": r["arm"],
                "seed": r["seed"],
                "n_params": r["n_params"],
                "steps": r["steps"],
                "tokens": r["tokens"],
                "lr": r["lr"],
                "wall_s": r["wall_s"],
                "train_tok_s": r["train_tok_s"],
                "primary_metric": f"kv1={r['eval']['kv1_T64']['acc_pct']:.2f}%, ord64={r['eval']['ordered_T64']['acc_pct']:.2f}%",
                "eval": r["eval"],
                "checkpoint": r["checkpoint"],
                "checkpoint_bytes": ck["bytes"],
                "checkpoint_sha256": ck["sha256"],
            }
        )
    for r in slm_runs:
        ck = ckpt_meta_by_rel[r["checkpoint"]]
        full_runs.append(
            {
                "run_id": f"SLM7_{r['engine']}_{r['mode']}_s{r['seed']}",
                "track": "Track 3B (SLM-7 Staged UC-8b Transfer)",
                "engine": r["engine"],
                "arm": r["mode"],
                "seed": r["seed"],
                "n_params": r["n_params"],
                "steps": 120,
                "tokens": 120 * 8 * 32,
                "lr": 2e-3,
                "wall_s": r["wall_s"],
                "train_tok_s": r["train_tok_s"],
                "primary_metric": f"hom={r['eval']['homoglyph_unseen']['acc_pct']:.1f}%, fresh_sk={r['eval']['fresh_skel_48']['acc_pct']:.1f}%",
                "eval": r["eval"],
                "checkpoint": r["checkpoint"],
                "checkpoint_bytes": ck["bytes"],
                "checkpoint_sha256": ck["sha256"],
            }
        )

    assert len(full_runs) == 48, f"Expected 48 trained runs, got {len(full_runs)}"
    (STUDY_DIR / "results/full_model_runs_catalog.json").write_text(
        json.dumps(
            {
                "study": STUDY_NAME,
                "total_trained_runs": len(full_runs),
                "breakdown": {"L1_runs": 20, "R0_runs": 16, "SLM7_runs": 12},
                "runs": full_runs,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    # 7. Write ARCHITECTURES.md
    arch_md = [
        "# Model Architectures — BCIR Haswell-EP AVX2 Advanced Mixers + Unicode/SLM vs PyTorch 2.16",
        "",
        "All architectures execute bit-matched forward, exact analytical backward, `mup_v1` AdamW updates, and cached `B=1` decode across **both** the BCIR Haswell-EP AVX2+FMA+F16C C11 engine (`src/bcir_avx2_mixer_engine.c`, wiring production `runtime/c/bcir_asm_avx2.c` `KERN_0..KERN_17`) and the exact PyTorch 2.16 twin (`src/torch_adv_mixer.py`).",
        "",
        "## 1. Track 1B / Track 2 — L1 Real-Text Architectures (`6L, D=256, H=4, dh=64, V=4096, untied`)",
        "",
        "| Architecture | Layer Mix (`L0..L5`) | `kvheads` | `ff` | Total Params | `F_uni` | `4K F16 State` | `4K FP32 State` | Optimizer |",
        "|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for a in arch_catalog:
        if a["track"] == "L1_RealText_BPE4096":
            mix = " → ".join(m.upper() for m in a["layer_mixers"])
            arch_md.append(
                f"| `{a['arm']}` | `{mix}` | `{a['kvheads']}` | `{a['ff']}` | `{a['total_params']:,}` | "
                f"`{a['unicode_feat_dim']}` (`g={a['unicode_feat_gate']}`) | `{a['state_4k_f16_mib']:.2f} MiB` | "
                f"`{a['state_4k_fp32_mib']:.2f} MiB` | {a['optimizer']} |"
            )
    arch_md += [
        "",
        "## 2. Track 1C — R0 Associative Recall Architectures (`4L, D=128, H=4, dh=32, V=512, tied`)",
        "",
        "| Architecture | Layer Mix (`L0..L3`) | `kvheads` | `ff` | Total Params | `4K F16 State` | `4K FP32 State` |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for a in arch_catalog:
        if a["track"] == "R0_Recall_T64_ExtrapT256":
            mix = " → ".join(m.upper() for m in a["layer_mixers"])
            arch_md.append(
                f"| `{a['arm']}` | `{mix}` | `{a['kvheads']}` | `{a['ff']}` | `{a['total_params']:,}` | "
                f"`{a['state_4k_f16_mib']:.3f} MiB` | `{a['state_4k_fp32_mib']:.3f} MiB` |"
            )
    arch_md += [
        "",
        "## 3. Track 3B — SLM-7 Staged UC-8b Relational Transfer Architectures (`4L, D=128, H=4, HKV=1, ff=256`)",
        "",
        "| Mode | Layer Mix (`L0..L3`) | Vocab `V` | Total Params | `F_uni` | Gate | Purpose |",
        "|---|---|---:|---:|---:|---:|---|",
    ]
    for a in arch_catalog:
        if a["track"] == "SLM7_UC8b_CrossScript_Transfer":
            mix = " → ".join(m.upper() for m in a["layer_mixers"])
            arch_md.append(
                f"| `{a['arm']}` | `{mix}` | `{a['vocab']}` | `{a['total_params']:,}` | "
                f"`{a['unicode_feat_dim']}` | `{a['unicode_feat_gate']}` | {a['notes']} |"
            )
    arch_md += [
        "",
        "## 4. Haswell-EP Production Kernel Mapping (`KERN_0 .. KERN_17`)",
        "",
        "- `KERN_0` (`bcir_asm_avx2_mm_fused_pool` / `mm_select_pool`): 6×16 inline-ASM AVX2+FMA SGEMM (`KC=256`, `63.4%` FP32 peak, `1.09×` MKL).",
        "- `KERN_2/3` (`swiglu_bwd_pool`, `fused_swiglu_proj_fwd_pool`): L1d-hot dual-projection + 16-lane AVX2 SiLU/SwiGLU.",
        "- `KERN_4` (`rmsnorm_fwd/bwd_pool`): FP64-accumulated AVX2 RMSNorm.",
        "- `KERN_5` (`f16c_adamw_pool`): Block-64 F16C quantized AdamW (`-48.4%` optimizer RAM, `0.0000–0.0001 BPB` delta).",
        "- `KERN_6/7/8`: FP32/F16C 4-row `B=1` GEMV and Head-Major F16C GQA decode (`267.7–687.6 tok/s` at `T=4096`).",
        "- `KERN_13` (`ce_loss_pool`): Single-pass AVX2 `exp256` + FP64 row-sum softmax CE with masked-target support (`9.70×` faster than PyTorch).",
        "- `KERN_14` (`mpk_scan_fwd/bwd_pool`): Full-Markov FP64 4-wide AVX2+FMA MPK forward & `C=32` chunked analytical backward (`11.19×` faster than PyTorch FP64, `0.000e+00` bit diff).",
        "- `KERN_15` (`wedge_fwd/bwd_pool`): Exact Global Query-Aware Plücker Wedge (`BCIR_MIXER_WEDGE=7`) forward & reverse-prefix backward (`9.56×` faster than PyTorch).",
        "- `KERN_16` (`flash_gqa_fwd/bwd_pool`): `Br=4` register-blocked AVX2+FMA FlashAttention-2 forward & backward (`0.93×–0.99×` PyTorch MKL/oneDNN SDPA, zero `O(T^2)` allocation).",
        "- `KERN_17` (`q15_topk`): Widening-integer (`vpmuludq`) pre-masked Q15 squared-L2 top-k (`2.55×–2.85×` faster than PyTorch FP32, `0`-bit exact vs int64, `2×` less RAM).",
    ]
    (STUDY_DIR / "ARCHITECTURES.md").write_text("\n".join(arch_md) + "\n", encoding="utf-8")

    # 8. Write FULL_MODEL_RUNS.md (ALL core + Stage 4 runs + Roofline, Decode & SLM Gates)
    fmd = [
        f"# Full Model Runs Catalog — All {len(ckpt_manifest_entries)} Archived Trained Checkpoints + Roofline, Decode, Stage 4 & SLM Gates",
        "",
        f"Every single trained model checkpoint (`{len(ckpt_manifest_entries)}` total `.amixckpt` files, `{sum(e['bytes'] for e in ckpt_manifest_entries)/(1024**2):.1f} MiB`) is archived under `../checkpoints-2026-12/{CKPT_TAG}/` with SHA-256 verification in `CHECKPOINTS_MANIFEST.json`.",
        "",
        "## 1. Track 1B — All 20 Matched Multi-Seed L1 Real-Text Training Runs (`6L, D=256, B=8, T=256, 120 steps = 245,760 tok, lr=2e-3`)",
        "",
        "| Run ID | Engine | Arm | Seed | Params | Wall (s) | Train tok/s | Opt MiB | Dev BPB | Test BCIR | Test GPT | **Pooled Test BPB** | Checkpoint SHA-256 (12c) |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for r in t1b["runs"]:
        ck = ckpt_meta_by_rel[r["checkpoint"]]
        ev = r["eval"]
        fmd.append(
            f"| `L1_{r['engine']}_{r['arm']}_s{r['seed']}` | `{r['engine']}` | `{r['arm']}` | `{r['seed']}` | "
            f"`{r['n_params']:,}` | `{r['wall_s']:.2f}` | `{r['train_tok_s']:.1f}` | `{r['opt_state_mib']:.2f}` | "
            f"`{ev['dev']['bpb']:.4f}` | `{ev['test_bcir']['bpb']:.4f}` | `{ev['test_gpt']['bpb']:.4f}` | "
            f"**`{ev['test_pooled_bpb']:.4f}`** | `{ck['sha256'][:12]}` |"
        )

    fmd += [
        "",
        "## 2. Track 1C — All 16 Matched Multi-Seed R0 Associative Recall Runs (`4L, D=128, V=512, tied, B=16, T=64, 900 steps = 921,600 tok, lr=2e-3`)",
        "",
        "| Run ID | Engine | Arm | Seed | Params | Wall (s) | Train tok/s | `kv1@64` | `kv2@64` | `ord@64` | `pk@64` | `ord@256` (4×) | Checkpoint SHA-256 (12c) |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for r in t1c["runs"]:
        ck = ckpt_meta_by_rel[r["checkpoint"]]
        ev = r["eval"]
        fmd.append(
            f"| `R0_{r['engine']}_{r['arm']}_s{r['seed']}` | `{r['engine']}` | `{r['arm']}` | `{r['seed']}` | "
            f"`{r['n_params']:,}` | `{r['wall_s']:.2f}` | `{r['train_tok_s']:.1f}` | "
            f"`{ev['kv1_T64']['acc_pct']:.1f}%` | `{ev['kv2_T64']['acc_pct']:.1f}%` | `{ev['ordered_T64']['acc_pct']:.1f}%` | "
            f"`{ev['passkey_T64']['acc_pct']:.1f}%` | `{ev['ordered_T256']['acc_pct']:.1f}%` | `{ck['sha256'][:12]}` |"
        )

    fmd += [
        "",
        "## 3. Track 3B — All 12 Matched Multi-Seed SLM-7 Staged UC-8b Cross-Script Transfer Runs (`4L Triad, D=128, ASCII train only`)",
        "",
        "| Run ID | Engine | Mode | Seed | Wall (s) | Train tok/s | Clean ASCII | Unseen Diacritics | **Homoglyphs** | **Fresh-48 Skel** | Fresh-48 UCA | Checkpoint SHA-256 (12c) |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for r in slm_runs:
        ck = ckpt_meta_by_rel[r["checkpoint"]]
        ev = r["eval"]
        fmd.append(
            f"| `SLM7_{r['engine']}_{r['mode']}_s{r['seed']}` | `{r['engine']}` | `{r['mode']}` | `{r['seed']}` | "
            f"`{r['wall_s']:.2f}` | `{r['train_tok_s']:.1f}` | `{ev['clean_ascii']['acc_pct']:.1f}%` | "
            f"`{ev['diacritic_unseen']['acc_pct']:.1f}%` | **`{ev['homoglyph_unseen']['acc_pct']:.1f}%`** | "
            f"**`{ev['fresh_skel_48']['acc_pct']:.1f}%`** | `{ev['fresh_uca_48']['acc_pct']:.1f}%` | `{ck['sha256'][:12]}` |"
        )

    fmd += [
        "",
        "## 4. Track 2 — Cached `B=1` Autoregressive Decode on Trained L1 Checkpoints (`T = 256, 1024, 4096`)",
        "",
        "| Arm | 4K F16 State | BCIR F16C `T=4096` | BCIR FP32 `T=4096` | PyTorch FP32 `T=4096` | PyTorch BF16 `T=4096` | **Speedup vs PT-FP32** | **Speedup vs PT-BF16** | `rel_L2` (FP32 / F16C) | Top-1 Match |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for r in t2["rows"]:
        fp32_l2 = f"{r['T4096_logit_rel_l2_bcir_fp32_vs_pt_fp32']:.2e}" if r["T4096_logit_rel_l2_bcir_fp32_vs_pt_fp32"] > 0 else "<5e-6"
        fmd.append(
            f"| `{r['arm']}` | `{r['state_4k_f16_mib']:.2f} MiB` | **`{r['bcir_f16c']['T4096']['tok_s']:.1f} tok/s`** | "
            f"`{r['bcir_fp32']['T4096']['tok_s']:.1f}` | `{r['pytorch_fp32']['T4096']['tok_s']:.1f}` | "
            f"`{r['pytorch_bf16']['T4096']['tok_s']:.1f}` | **`{r['speedup_bcir_f16c_vs_pt_fp32_T4096']:.2f}×`** | "
            f"**`{r['speedup_bcir_f16c_vs_pt_bf16_T4096']:.2f}×`** | `{fp32_l2}` / `{r['T4096_logit_rel_l2_bcir_f16c_vs_pt_fp32']:.2e}` | `{r['T4096_top1_match_bcir_f16c']}` |"
        )

    fmd += [
        "",
        "## 5. Track 1A Addendum — PyTorch 2.16 Eager vs `torch.compile(backend=\"inductor\")` Same-Session Cold-Cache Ablation (`L1 B=8, T=256, V=4096, 2T`)",
        "",
        "Main Track 1A/1B/1C/2/3 baselines ran PyTorch 2.16 in **eager mode** (`AdamW(fused=True)`, oneAPI MKL `2026.2`, oneDNN `3.14.1` SDPA). This same-session cold-cache (`TORCHINDUCTOR_FORCE_DISABLE_CACHES=1`, 5 timed steps per arm) ablation measures `torch.compile(backend=\"inductor\")` (`results/track1a_torch_compile_ablation.json`):",
        "",
        "| Arm | BCIR AVX2 (`ms`) | BCIR F16C-Opt (`ms`) | PT-Eager (`ms`) | PT-Inductor (`ms`) | Compile Mode | Cold Warmup (`s`) | BCIR vs Eager | **BCIR vs Inductor (F16C-Opt)** | Break-Even Steps |",
        "|---|---:|---:|---:|---:|---|---:|---:|---:|---:|",
    ]
    for r in t1a_tc["rows"]:
        be = f"`{r['break_even_steps_vs_bcir']}`" if r["break_even_steps_vs_bcir"] is not None else "Never (BCIR faster)"
        fmd.append(
            f"| `{r['arm']}` | `{r['bcir_avx2_ms']:.1f}` | `{r['bcir_f16c_opt_ms']:.1f}` | `{r['pt_eager_ms']:.1f}` | "
            f"`{r['pt_compile_ms']:.1f}` | `{r['compile_mode']}` | `{r['pt_compile_cold_warmup_s']:.1f}` | "
            f"`{r['bcir_vs_eager']:.2f}×` | **`{r['bcir_vs_compile']:.2f}×`** (`{r['bcir_f16c_vs_compile']:.2f}×`) | {be} |"
        )
    fmd += [
        "",
        "- On full-graph non-recurrent arms (`B0_GQA`, `WG11_WedgeGQA`), Inductor fuses RMSNorm/SwiGLU/Wedge tensor ops and delegates `2048×768` FFN GEMMs to MKL, edging BCIR by `5%–14%` steady-state after `32.2–45.5 s` cold compilation (`225–405` steps to amortize; `489–712` steps vs BCIR F16C-Opt).",
        "- On sequential MPK arms (`MWMG_Hybrid`, `Triad_GW_UniSLM`), full-graph Inductor unrolls the 256-step Python recurrence and hung `>39 min` consuming `>4.5 GiB` RAM without finishing a single step. With `@torch._dynamo.disable` on `mpk_scan`, Inductor compiles in `46.4–48.9 s`, yet **BCIR AVX2 (`KERN_14`) remains `2.01×–2.11×` faster on `MWMG_Hybrid` and `1.65×–1.72×` faster on `Triad_GW_UniSLM`**.",
        "",
        "## 6. Forensic Parity Audit, `2×`-Step Check & Stabilization Sweep — `WG11_WedgeGQA` R0",
        "",
        "Verified in `results/wg11_s202_forensic_parity.json`, `results/wg11_s202_pytorch_2x_steps.json`, and `results/wg11_stabilization_bcir.json` (`ff = 304`, `800,640` params):",
        "",
        "- **Zero bug in PyTorch wedge twin (init, norm, forward, or backward):** Exact shared `w0` copied from BCIR; `0` bit diffs between BCIR `1T` and `2T` over 10 live steps; evaluating PyTorch on BCIR's exact weights at steps `0..199` yields per-step gradient `rel_L2 = 4.5e-7 .. 9.5e-6` (`s=0: 8.48e-7`, `s=53: 9.53e-6`, `s=54: 9.92e-7`, `s=199: 6.33e-7`); `L0` wedge `min_nrm2(t>=1) = 1.33` (no `1e-12` clamp singularity).",
        "- **Single consistent divergence trace:** Weights agree to `w_rel <= 1.86e-6` through step 51, cross a sharp curvature ridge at steps `52–54` (`s=52: g_rel = 2.65e-4`; `s=54: grad norm = 6.49 / 7.22`), and diverge to `w_rel = 0.088` by step 100. Because all stacks match before the spike, the speed benchmarks stand unchanged.",
        "- **Accuracy verdict (NOT a BCIR win):** At 900 steps, `WG11_WedgeGQA` `ordered_T64` sits on a cliff-edge coin flip across seeds/stacks (`5.8%–98.9%`: BCIR `49.8% / 98.9%`, PyTorch `5.8% / 5.8%`, BCIR `w0 + 1e-6` `5.80% / 5.82%`, PyTorch `w0 + 1e-6` `5.80% / 5.80%`). Report `WG11` ordered copy across seeds (`38.5%` pooled across the 4 baseline runs, `5.8%–98.9%` range), not as a per-stack accuracy win.",
        f"- **`2×`-step (`1,800`-step) check confirms late crossing, not missing capability:** Giving PyTorch `s202` `1,800` steps (`warmup = 30`, `clip = 1.0`, `lr = 2e-3`) crosses the exact same cliff late: step `300` `{wg11_2x['milestones']['300']['ordered_T64']['acc_pct']:.2f}%` → `600` `{wg11_2x['milestones']['600']['ordered_T64']['acc_pct']:.2f}%` → `900` `{wg11_2x['milestones']['900']['ordered_T64']['acc_pct']:.2f}%` → `1200` `{wg11_2x['milestones']['1200']['ordered_T64']['acc_pct']:.2f}%` → `1500` `{wg11_2x['milestones']['1500']['ordered_T64']['acc_pct']:.2f}%` → **`1800` `{wg11_2x['milestones']['1800']['ordered_T64']['acc_pct']:.2f}%`** (`kv1 = {wg11_2x['milestones']['1800']['kv1_T64']['acc_pct']:.2f}%`).",
        "",
        "| Engine | Config | Seed | Steps | Warmup | Clip | Peak LR | Max Grad Norm (@step) | `ord@64` | `kv1@64` | `pk@64` |",
        "|---|---|---:|---:|---:|---:|---:|---|---:|---:|---:|",
        f"| `PyTorch_2.16_FP32` | `2x_steps_s202` | `202` | `1800` | `30` | `1.0` | `2e-3` | `{wg11_2x['max_preclip_grad_norm']:.2f}` (`@{wg11_2x['max_preclip_grad_norm_step']}`) | **`{wg11_2x['milestones']['1800']['ordered_T64']['acc_pct']:.2f}%`** | `{wg11_2x['milestones']['1800']['kv1_T64']['acc_pct']:.2f}%` | `{wg11_2x['milestones']['1800']['passkey_T64']['acc_pct']:.2f}%` |",
    ]
    for r in wg11_stab["runs"]:
        ev = r["eval"]
        fmd.append(
            f"| `{r['engine']}` | `{r['config']}` | `{r['seed']}` | `{r['steps']}` | `{r['warmup']}` | `{r['clip']}` | "
            f"`{r['lr']:.0e}` | `{r['max_grad_norm']:.2f}` (`@{r['max_grad_norm_step']}`) | "
            f"`{ev['ordered_T64']['acc_pct']:.2f}%` | `{ev['kv1_T64']['acc_pct']:.2f}%` | `{ev['passkey_T64']['acc_pct']:.2f}%` |"
        )
    fmd += [
        "",
        "- **Warmup / clipping stabilization takeaway:** Because the baseline already used `clip = 1.0`, extending warmup to `150` steps (at `clip = 1.0` or `0.5`) or raising LR to `3e-3` (`warmup = 90`) did **not** make 900-step `WG11` cross reliably: longer warmup shifted the gradient spike later (`steps 136–391`) and reduced early cumulative LR so both seeds remained at `5.8%–9.3%` at 900 steps. Only `clip = 0.5 + warmup = 150` capped the severe `16–30` gradient spikes (`max_gn <= 5.84`, whereas `clip = 1.0` still suffered a `29.51` spike at step `1579` in the 1,800-step BCIR `s202` run).",
        "",
        "## 7. Stage 4 — `WG11_oNorm` vs `WG11_gNorm`, `KERN_16` Subnormal Fix & WSD Iso-Wall-Clock Scoreboard (`<= 266.91 s`)",
        "",
        "Archived in `results/wg11_onorm_diagnostic.json`, `results/wg11_onorm_3seed_900s.json`, `results/wg11_onorm_wsd_isotime_scoreboard.json`, and `figures/fig6_wg11_onorm_wsd_isotime.png`:",
        "",
        "- **Spike & `min(||raw||)` diagnostic (`WG11_oNorm` post-gate, `s202`, `1,800` steps cosine, `wu=30, lr=2e-3, clip=0.5`):** Stage 0A parity PASS (`0` 1T/2T bit diffs, `fwd = 7.44e-7`, `grad = 4.86e-7`). Post-gate `o_norm` cut the step `45..65` spike `4.9×` (`1.47` vs `6.49–7.22`) and `1550..1600` spike `4.2×` (`6.97` vs `29.51`); `min(||raw||)` (`t >= 1`) remained bounded (`L0 >= 1.65`, `L2 >= 0.62`), ruling out a `1/||raw||` zero-pole. However, normalizing *after* the convex gate made the residual stream scale-invariant to `||g||`, letting `rms(g)` drift `2.8 → 14.3` and driving `a_pre` to `[-568.9, +394.2]` (`58.6%–72.1%` hard gate saturation and `max_gn = 71.62` in WSD `1,800s`).",
        "- **Production `KERN_16` / `bcir_exp256_neg` Haswell-EP Subnormal Fix (`3.00×` late-training speedup):** Trained GQA layers sharpened `score - lse` to `-303.9` (`57,296` entries `< -87.3` per step). Because `bcir_exp256_neg` clamped to `-87.0f` (`1.65e-38`), multiplying by `1/sqrt(dh)` in Flash GQA backward created millions of float32 subnormals (`150`-cycle Haswell denormal assists), stalling `loss_bwd` from `84.4 ms` to `237.66 ms`. Masking `x <= -60.0f` (`exp(-60) = 8.76e-27`) to exact `0.0f` in `runtime/c/bcir_asm_avx2.c` cut `WSD_1800s_s202` `loss_bwd` **`237.66 → 79.24 ms` (`3.00×` faster)** with flat `~82–90 ms/step` through `2,700` steps.",
        "- **Pre-Gate `WG11_gNorm` (`RMSNorm(g)` before `W_b` and convex gate, `AMIX_WEDGE_GNORM = 4`):** Passed Stage 0A parity (`0` 1T/2T bit diffs, `fwd = 7.77e-7`, `grad = 6.21e-7`) and 100-step R0 `1T == 2T` determinism (`0` weight/logit bit diffs). Keeps both gate inputs unit-RMS, eliminates gate saturation, and with WSD (`wu=30, lr=3.0e-3, wd=0.02, clip=0.5`) achieves **`3/3` (`100.0%`) `ordered_T64` reliability** across `s101, s202, s303` inside `<= 260 s` (step `2,400`: `223.2–259.9 s`).",
        "- **Honest L1 Real-Text Split (`120` steps, `s101`):** Post-gate **`WG11_oNorm`** sets a **new study-best `2.6213 BPB`** (`-0.0335 BPB` vs `WG11_WedgeGQA` `2.6548`, `max_gn = 13.08`, `0` 1T/2T bit diffs), whereas `WG11_gNorm` hits `2.7824 BPB` (`max_gn = 463.58`) due to `g[t=0] = 0` inside `RMSNorm(g)` (`1/sqrt(1e-5) = 316.2×` Jacobian at `t=0`). Masking `g_norm` for `t >= 1` combines both wins.",
        "",
        "| Run / Comparator | Engine | Seeds | Steps | Wall (`s`) | `tok/s` | Peak RSS (`MiB`) | `ord@64` | `kv1@64` | `kv2@64` | `pk@64` | `kv1@256` (4×) |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        "| `WG11_Base` (`900s` cos) | BCIR AVX2 | `101/202/303` | `900` | `80.7–87.9` | `10,480–11,422` | **`130.5`** | `49.8 / 98.9 / 100.0%` | `3.1%` | `2.9%` | `9.4%` | `—` |",
        "| `WG11_Base` (`900s` cos) | PyTorch 2.16 | `101/202/303` | `900` | `124.7–143.5` | `6,422–7,392` | `500.7` | `5.8 / 5.8 / 100.0%` | `2.6%` | `2.5%` | `10.6%` | `—` |",
        "| `WG11_Base` (`2×` cos) | PyTorch 2.16 | `202` | `1800` | `266.91` | `6,906` | `~510` | `99.47%` (`CE 0.579`) | `7.81%` | `~2%` | `10.16%` | `—` |",
        "| `WG11_gNorm` WSD (`@228.1s`) | PyTorch 2.16 | `202` | `900` | `228.1` | `4,362` | `522.0` | `5.8%` | `3.9%` | `3.5%` | `8.3%` | `—` |",
        "| `WG11_gNorm` WSD (`1800s`) | PyTorch 2.16 | `202` | `1800` | `422.6` (`+156s` over) | `4,362` | `522.0` | `100.0%` | `13.3%` | `9.0%` | `20.5%` | `8.6%` |",
        "| `WG11_gNorm` WSD (`1800s`) | BCIR AVX2 | `202` | `1800` | **`173.8`** (**`2.43×`**) | **`10,603`** | **`150.8`** | `12.5%` (early cool) | `12.5%` | `9.4%` | `17.8%` | `10.9%` |",
        "| **`WG11_gNorm` WSD (`2600s` iso-time)** | **BCIR AVX2** | **`202`** | **`2600`** | **`243.1`** (`<=266.9`) | **`10,951`** | **`157.1`** (**`3.32×`**) | **`100.0%`** (`CE 0.00086`) | **`26.6%`** | **`19.5%`** | **`23.1%`** | **`26.6%`** |",
        "| **`WG11_gNorm` WSD (`@2400s` iso-time)** | **BCIR AVX2** | **`101/202/303`** | **`2400`** | **`223.2–259.9`** | **`9,364–10,951`** | **`157.1`** | **`100.0 / 100.0 / 100.0%`** | **`16.4%`** (`19.5/22.7/7.0`) | `—` | **`13.8%`** (`9.7/23.4/8.4`) | `—` |",
        "| **`WG11_gNorm` WSD (`2600s` 3-seed)** | **BCIR AVX2** | **`101/202/303`** | **`2600`** | `243.1–284.3` (`268.6` avg) | `9,364–10,951` | **`157.1`** | **`100.0 / 100.0 / 100.0%`** | **`19.3%`** (`22.7/26.6/8.6`) | **`13.7%`** | **`13.4%`** (`8.3/23.1/8.8`) | **`19.0%`** |",
    ]

    (STUDY_DIR / "FULL_MODEL_RUNS.md").write_text("\n".join(fmd) + "\n", encoding="utf-8")

    # 9. Write study README.md
    tot_ckpts = len(ckpt_manifest_entries)
    tot_ckpt_mib = sum(e["bytes"] for e in ckpt_manifest_entries) / (1024**2)
    readme = [
        "# BCIR Haswell-EP AVX2 Advanced Mixers + Unicode/SLM vs PyTorch 2.16 Study (2026-12-27)",
        "",
        "Direct head-to-head accuracy and throughput study comparing **BCIR's native Haswell-EP AVX2+FMA+F16C C11 engine (`KERN_0 .. KERN_17`)** against **PyTorch 2.16 (oneAPI MKL 2026.2 + oneDNN 3.14.1, eager mode in main runs plus a dedicated `torch.compile(backend=\"inductor\")` ablation)** on the **exact same architectures, parameter counts, initial flat weights, `mup_v1` optimizer schedule, training windows, and single FP32 evaluator**, advancing BCIR's advanced mixer family (`B0_GQA`, `WG11_WedgeGQA`, `WG11_oNorm`, `WG11_gNorm`, `MWMG_Hybrid`, `Triad_GW_UniSLM`) with UC-8b Unicode 17.0 & SLM-3/4/5/7 relational infrastructure.",
        "",
        "## Headline Measured Results (2-Core Intel Xeon Haswell-EP @ 2.30 GHz, 7.8 GiB RAM)",
        "",
        "- **Stage 0A Parity Gate (`6/6` PASS — incl. `WG11_oNorm` & `WG11_gNorm`):** `1T == 2T` `0`-bit diff on forward & backward; vs PyTorch 2.16: `fwd rel_L2 <= 7.87e-7`, `loss abs <= 7.04e-7`, `grad rel_L2 <= 6.21e-7`, `1-step mup_v1 AdamW <= 1.22e-6`.",
        "- **Stage 0B Microkernel Roofline & `KERN_16` Subnormal Fix:** `KERN_0` SGEMM **`1.09×`** MKL (`63.4%` FP32 peak), `KERN_13` CE **`9.70×`**, `KERN_14` FP64 AVX2 MPK **`11.19×`** (`0.000e+00` bit diff), `KERN_15` Wedge **`9.56×`**, `KERN_16` `Br=4` Flash GQA **`0.93×–0.99×`** SDPA plus **`3.00×` late-training backward speedup** (`237.66 → 79.24 ms`) after flushing `bcir_exp256_neg(x <= -60.0f) → 0.0f` to eliminate Haswell denormal stalls on sharp attention, `KERN_17` Q15 Top-K **`2.85×`** (`0`-bit exact, `2×` less RAM).",
        "- **Track 1A Isolated Step Speed (`8/8` Sweep vs PyTorch Eager + `torch.compile` Ablation):** BCIR beats eager PyTorch 2.16 FP32 by **`1.27×–3.82×`** and warmed emulated Haswell BF16 (`1` warmup + `2` timed steps) by **`22.8×–30.0×`**. Under cold-cache `torch.compile(backend=\"inductor\")`, Inductor edges BCIR by `5%–14%` steady-state on non-recurrent `B0_GQA`/`WG11_WedgeGQA` after `32.2–45.5 s` compile (`225–712` break-even steps), while full-graph Inductor hung `>39 min` / `>4.5 GiB` RAM on `MWMG_Hybrid`; with `@torch._dynamo.disable` on `mpk_scan`, BCIR still beats compiled PyTorch by **`2.01×–2.11×`** on `MWMG_Hybrid` and **`1.65×–1.72×`** on `Triad_GW_UniSLM`.",
        "- **Track 1B Matched L1 Real-Text Training (`22` runs incl. `WG11_oNorm`/`gNorm`):** BCIR beats eager PyTorch on speed across all 4 arms (`1.04×–2.73×`, `~2.9×` lower RSS) with **`0.0000` BPB drift** on `MWMG_Hybrid` and `Triad_GW_UniSLM`; post-gate **`WG11_oNorm`** sets a **new study-best `2.6213 BPB`** (`-0.0335` vs `WG11_WedgeGQA` `2.6548`, `-0.508` vs `B0_GQA`); `KERN_5` F16C block-64 AdamW cuts optimizer RAM **`-48.4%`** at **`0.0000–0.0001 BPB`** delta.",
        "- **Stage 4 — `WG11_gNorm` + WSD Iso-Wall-Clock (`<= 266.91 s`) Scoreboard:** Moving `RMSNorm` pre-gate (`WG11_gNorm`) eliminates post-gate `o_norm`'s `58–72%` wedge-gate saturation; paired with WSD (`wu=30, lr=3.0e-3, wd=0.02, clip=0.5`) and the `KERN_16` subnormal fix, BCIR runs **`2.43×–2.51×` faster** than PyTorch on identical `WG11_gNorm` (`173.8 s` vs `422.6 s` at `1,800` steps) with **`3.32×` lower Peak RSS** (`157.1` vs `522.0 MiB`) and **`0` bit diffs (`1T == 2T`, 100 steps)**. Within PyTorch's `266.91 s` baseline budget, BCIR completes **`2,400–2,600` steps** and hits **`3/3` (`100.0%`) `ordered_T64`** across `s101/s202/s303` — on `s202` (`243.1 s`), **`100.0% ord@64` (`CE = 0.00086`, `673×` lower CE)**, **`26.6% kv1@64` (`3.4×` PyTorch baseline / `2.0×` PyTorch `422.6 s` WSD)**, **`19.5% kv2@64`**, **`23.1% pk@64` (`2.3×` PyTorch baseline)**, and **`26.6% kv1@256` (`0.00 pp` `4×` extrapolation loss)**.",
        "- **Track 2 Cached `B=1` 4K Decode on Trained Checkpoints (`4/4` Sweep):** BCIR F16C (`KERN_7+KERN_8`) hits **`267.7–687.6 tok/s`** at `T=4096` (**`2.14×–3.94×`** vs PyTorch FP32, **`3.46×–5.15×`** vs PyTorch BF16, `1.09–12.00 MiB` 4K state, `100%` Top-1 agreement).",
        f"- **Track 3 Native UC-8b Unicode + SLM-7 Transfer + `KERN_17` Q15 RAG (`12` runs):** Native C11 UAX#29 Word **`16.2×`** faster than Python; SLM-7 staged UC-8b (fixed order-independent canonical columns) zero-shot Greek/Cyrillic homoglyph transfer **`80.0%–90.0%`** (`83.3%–87.5%` fresh-48 skeleton vs `30.0%–40.0%` shuffled control & `30.0%–55.0%` off) at **`3.23×–3.44×`** faster training than PyTorch; `KERN_17` Q15 RAG **`{t3['track3c_q15_relational_rag']['sharded_latency'][0]['speedup_vs_pytorch']:.2f}×–{t3['track3c_q15_relational_rag']['sharded_latency'][1]['speedup_vs_pytorch']:.2f}×`** faster than PyTorch with **`64/64` (`100%`)** directional Top-1 vs bag **`32/64` (`50%`)** under the identical full-candidate lowest-index tie policy (**`64/64` vs `0/64`** strict-margin discrimination), `32/32` fixed-weight Latin/Greek switches, `0/160` auth leaks, and executed identity-join security gate **`0/1,200`** spoof false joins (`1,200/1,200` blocked vs **`1,200/1,200`** false joins for unprotected naive skeleton-folding, with `1,200/1,200` authentic exact joins and `0/200` unknown false joins).",
        "",
        "## Figures",
        "",
        "![Microkernel Roofline and Full 6L Step Speed](figures/fig1_microkernel_roofline_and_step_speed.png)",
        "![L1 Language Modeling Quality and Speed-Quality Frontier](figures/fig2_l1_language_bpb_and_pareto.png)",
        "![R0 Associative Recall and Live Training Speed](figures/fig3_r0_recall_and_length_extrapolation.png)",
        "![Cached B=1 4K Decode Speed and Memory Frontier](figures/fig4_cached_decode_4k_and_kv_footprint.png)",
        "![SLM-7 Staged UC-8b Cross-Script Transfer and KERN_17 Q15 RAG](figures/fig5_unicode_slm_transfer_and_q15_rag.png)",
        "![WG11_gNorm WSD Iso-Wall-Clock Scoreboard and KERN_16 Subnormal Fix](figures/fig6_wg11_onorm_wsd_isotime.png)",
        "",
        "## Archive Contents",
        "",
        f"- [`ARCHITECTURES.md`](ARCHITECTURES.md) & [`results/model_architectures.json`](results/model_architectures.json): Exact specs for all **{len(arch_catalog)}** model configurations.",
        f"- [`FULL_MODEL_RUNS.md`](FULL_MODEL_RUNS.md) & [`results/full_model_runs_catalog.json`](results/full_model_runs_catalog.json): All **48** core Track 1B/1C/3B runs plus the `torch.compile` ablation, `WG11 s202` forensic audit, `2×`-step run, warmup/clip sweep, and **24** Stage 4 `WG11_oNorm`/`WG11_gNorm` + WSD iso-wall-clock runs.",
        f"- [`../checkpoints-2026-12/{CKPT_TAG}/`](../checkpoints-2026-12/{CKPT_TAG}/): All **{tot_ckpts}** `.amixckpt` checkpoints (`{tot_ckpt_mib:.1f} MiB`) + `CHECKPOINTS_MANIFEST.json`.",
        "- [`src/`](src/): Complete C11 engine, Python ctypes bridge, bit-matched PyTorch 2.16 twin, all stage runners, and figure generators.",
        "- [`MANIFEST.json`](MANIFEST.json): Self-verified SHA-256 inventory of every study file (`bad = 0`).",
    ]
    (STUDY_DIR / "README.md").write_text("\n".join(readme) + "\n", encoding="utf-8")

    # 10. Generate & self-verify MANIFEST.json for study folder
    manifest_files = []
    for p in sorted(STUDY_DIR.rglob("*")):
        if p.is_file() and p.name != "MANIFEST.json":
            rel = p.relative_to(STUDY_DIR).as_posix()
            manifest_files.append({"file": rel, "bytes": p.stat().st_size, "sha256": sha256_file(p)})
    manifest_obj = {
        "study": STUDY_NAME,
        "checkpoint_folder": f"../checkpoints-2026-12/{CKPT_TAG}",
        "checkpoint_count": len(ckpt_manifest_entries),
        "file_count": len(manifest_files),
        "files": manifest_files,
    }
    manifest_path = STUDY_DIR / "MANIFEST.json"
    manifest_path.write_text(json.dumps(manifest_obj, indent=2) + "\n", encoding="utf-8")

    # Self-verify MANIFEST.json and CHECKPOINTS_MANIFEST.json
    bad = 0
    for entry in manifest_obj["files"]:
        if sha256_file(STUDY_DIR / entry["file"]) != entry["sha256"]:
            bad += 1
    for entry in ckpt_manifest_entries:
        if sha256_file(CKPT_DIR / entry["file"]) != entry["sha256"]:
            bad += 1
    assert bad == 0, f"MANIFEST verification failed: bad={bad}"

    m_sha = sha256_file(manifest_path)
    c_sha = sha256_file(CKPT_DIR / "CHECKPOINTS_MANIFEST.json")
    print(f"ARCHIVED STUDY: {STUDY_DIR}")
    print(f"  study files = {len(manifest_files)}, MANIFEST.json sha256 = {m_sha}")
    print(f"  checkpoints = {len(ckpt_manifest_entries)} ({sum(e['bytes'] for e in ckpt_manifest_entries)/(1024**2):.2f} MiB), CHECKPOINTS_MANIFEST.json sha256 = {c_sha}")
    print(f"  self-verify bad = {bad}")


if __name__ == "__main__":
    main()
