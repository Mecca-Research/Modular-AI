#!/usr/bin/env python3
"""Export complete architecture catalog (ARCHITECTURES.md + model_architectures.json)
and full per-run/per-seed model training catalog (FULL_MODEL_RUNS.md +
full_model_runs_catalog.json) covering all 12 architectures and all 40 trained runs
across the KV Hardware-Math Co-Design (PR #257) and Grassmannian Wedge / C0-Semigroup /
Feynman-Kac / Cauchy-Nachbin / Hartley-Poisson (PR #258) studies.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

STUDY_DIR = Path(__file__).resolve().parent.parent
TRAINING_ROOT = STUDY_DIR.parent
KV_STUDY_DIR = TRAINING_ROOT / "bcir-kv-hw-math-codesign-study"
CKPT_ROOT = TRAINING_ROOT / "checkpoints-2026-12"
ADV_CKPT_DIR = CKPT_ROOT / "grassmann-semigroup-fk-2026-12-25"
KV_CKPT_DIR = CKPT_ROOT / "kv-hw-math-codesign-2026-12-25"


ARCHITECTURES_SPEC: list[dict[str, Any]] = [
    {
        "arm": "A1_GQA_B0",
        "study": "PR #257 (KV Co-Design Baseline)",
        "family": "Pure GQA Transformer",
        "r0_layers": ["GQA", "GQA", "GQA", "GQA"],
        "l1_layers": ["GQA", "GQA", "GQA", "GQA", "GQA", "GQA"],
        "r0_heads": {"H": 4, "HKV": 2, "hd": 32},
        "l1_heads": {"H": 4, "HKV": 2, "hd": 64},
        "extra": "Standard RoPE (base=10000), SwiGLU FFN, Pre-RMSNorm FP64 (Rule P3)",
    },
    {
        "arm": "A2_GQA_WideHead",
        "study": "PR #257 (KV Co-Design)",
        "family": "Wide-Head MQA/GQA",
        "r0_layers": ["WideGQA", "WideGQA", "WideGQA", "WideGQA"],
        "l1_layers": ["WideGQA", "WideGQA", "WideGQA", "WideGQA", "WideGQA", "WideGQA"],
        "r0_heads": {"H": 2, "HKV": 1, "hd": 64},
        "l1_heads": {"H": 4, "HKV": 1, "hd": 64},
        "extra": "Single KV head (HKV=1, hd=64) halves L1 KV cache vs A1 while widening R0 head dim 2x (iso-KV at R0)",
    },
    {
        "arm": "A3_MLA_Absorbed",
        "study": "PR #257 (KV Co-Design)",
        "family": "Absorbed Multi-Head Latent Attention",
        "r0_layers": ["MLA_Abs", "MLA_Abs", "MLA_Abs", "MLA_Abs"],
        "l1_layers": ["MLA_Abs", "MLA_Abs", "MLA_Abs", "MLA_Abs", "MLA_Abs", "MLA_Abs"],
        "r0_heads": {"H": 4, "HKV": 2, "hd": 32, "dc": 64, "dr": 8},
        "l1_heads": {"H": 4, "HKV": 2, "hd": 64, "dc": 128, "dr": 16},
        "extra": "Uniform latent KV compression (dc=d/2) + decoupled RoPE key (dr=max(8, hd/4)), L1d-pinned absorbed decode",
    },
    {
        "arm": "A4_MTLA_s2",
        "study": "PR #257 (KV Co-Design)",
        "family": "Multi-Token Stride-2 Latent Attention",
        "r0_layers": ["MTLA_s2", "MTLA_s2", "MTLA_s2", "MTLA_s2"],
        "l1_layers": ["MTLA_s2", "MTLA_s2", "MTLA_s2", "MTLA_s2", "MTLA_s2", "MTLA_s2"],
        "r0_heads": {"H": 4, "HKV": 2, "hd": 32, "dc": 64, "dr": 8, "stride": 2},
        "l1_heads": {"H": 4, "HKV": 2, "hd": 64, "dc": 128, "dr": 16, "stride": 2},
        "extra": "Merges consecutive token pairs into 1/2 latent slots via learned gating w0",
    },
    {
        "arm": "A5_PyramidMLA",
        "study": "PR #257 (KV Co-Design)",
        "family": "Pyramid-Rank Absorbed MLA",
        "r0_layers": ["MLA(dc=88)", "MLA(dc=72)", "MLA(dc=56)", "MLA(dc=40)"],
        "l1_layers": ["MLA(184)", "MLA(160)", "MLA(144)", "MLA(112)", "MLA(96)", "MLA(72)"],
        "r0_heads": {"H": 4, "HKV": 2, "hd": 32, "dc_pyr": [88, 72, 56, 40], "dr": 8},
        "l1_heads": {"H": 4, "HKV": 2, "hd": 64, "dc_pyr": [184, 160, 144, 112, 96, 72], "dr": 16},
        "extra": "Funnel latent rank across depth (mean dc=d/2), higher capacity in early layers",
    },
    {
        "arm": "A6_MPK32_WideGQA",
        "study": "PR #257 (KV Co-Design)",
        "family": "Kalman-Memory + WideGQA Hybrid",
        "r0_layers": ["MPK32", "WideGQA", "MPK32", "WideGQA"],
        "l1_layers": ["MPK32", "WideGQA", "MPK32", "WideGQA", "MPK32", "WideGQA"],
        "r0_heads": {"H": 2, "HKV": 1, "hd": 64, "mpk_slots": 32},
        "l1_heads": {"H": 4, "HKV": 1, "hd": 64, "mpk_slots": 32},
        "extra": "Alternating O(1)-state 32-slot FP64-belief Kalman memory (KERN_11) + WideGQA",
    },
    {
        "arm": "A7_CoDesign_Hybrid",
        "study": "PR #257 (KV Co-Design)",
        "family": "MPK32 + GrassmannWedge + Absorbed MLA Hybrid",
        "r0_layers": ["MPK32", "MLA_Abs", "GrassmannWedge(R=22)", "MLA_Abs"],
        "l1_layers": ["MPK32", "MLA_Abs", "GrassmannWedge(R=22)", "MLA_Abs", "MPK32", "MLA_Abs"],
        "r0_heads": {"H": 4, "HKV": 2, "hd": 32, "dc": 64, "dr": 8, "mpk_slots": 32, "wedge_rank": 22, "bivectors": 231},
        "l1_heads": {"H": 4, "HKV": 2, "hd": 64, "dc": 128, "dr": 16, "mpk_slots": 32, "wedge_rank": 22, "bivectors": 231},
        "extra": "O(1) MPK32 + GrassmannWedge (R=22) + Absorbed MLA (KERN_9/10); 68.8% R0 KV1-1K extrapolation",
    },
    {
        "arm": "A6W_IsoKV",
        "study": "PR #258 (Grassmannian A6W)",
        "family": "Iso-KV Grassmannian Wedge + A6 Hybrid",
        "r0_layers": ["MPK32", "WideGQA", "GrassmannWedge(R=22)", "WideGQA"],
        "l1_layers": ["MPK32", "WideGQA", "GrassmannWedge(R=22)", "WideGQA", "MPK32", "WideGQA"],
        "r0_heads": {"H": 2, "HKV": 1, "hd": 64, "mpk_slots": 32, "wedge_rank": 22, "bivectors": 231},
        "l1_heads": {"H": 4, "HKV": 1, "hd": 64, "mpk_slots": 32, "wedge_rank": 22, "bivectors": 231},
        "extra": "Iso-KV vs A6; preserves >=2 WideGQA layers at 4L (beats A6 across kv2/kv4/mqar8/mqar16/kv1_1024)",
    },
    {
        "arm": "A6W_Triad",
        "study": "PR #258 (Grassmannian A6W)",
        "family": "Balanced 3-Way Triad (New L1 Overall #1)",
        "r0_layers": ["MPK32", "GrassmannWedge(R=22)", "WideGQA", "MPK32"],
        "l1_layers": ["MPK32", "GrassmannWedge(R=22)", "WideGQA", "MPK32", "GrassmannWedge(R=22)", "WideGQA"],
        "r0_heads": {"H": 2, "HKV": 1, "hd": 64, "mpk_slots": 32, "wedge_rank": 22, "bivectors": 231},
        "l1_heads": {"H": 4, "HKV": 1, "hd": 64, "mpk_slots": 32, "wedge_rank": 22, "bivectors": 231},
        "extra": "Repeating [MPK32, GrassmannWedge, WideGQA] triad (l%3); 2.065 MiB 4K F16 (-82.8% vs A1), 0.377 MiB Q2_DHT (31.8x vs A1 F16)",
    },
    {
        "arm": "A6W_CSD_Semigroup",
        "study": "PR #258 (C0-Semigroup / Trotter-Kato)",
        "family": "BCIR-CSD Lumer-Phillips Contractive Triad",
        "r0_layers": ["MPK32+CSD", "Wedge+CSD", "WideGQA+CSD", "MPK32+CSD"],
        "l1_layers": ["MPK32+CSD", "Wedge+CSD", "WideGQA+CSD", "MPK32+CSD", "Wedge+CSD", "WideGQA+CSD"],
        "r0_heads": {"H": 2, "HKV": 1, "hd": 64, "mpk_slots": 32, "wedge_rank": 22, "csd_pairs": 64},
        "l1_heads": {"H": 4, "HKV": 1, "hd": 64, "mpk_slots": 32, "wedge_rank": 22, "csd_pairs": 128},
        "extra": "Cayley-Strang C0-semigroup A=B+C (B<=-mu0*I, C=-C^T) on every residual block (l%3 triad); ||S(dt)||_2 <= 1 certified",
    },
    {
        "arm": "A6W_Poisson_Kernel",
        "study": "PR #258 (Zero-expf Spherical-Ball Poisson)",
        "family": "Zero-expf Harmonic Poisson Attention Triad",
        "r0_layers": ["MPK32", "GrassmannWedge(R=22)", "PoissonGQA(p=4)", "MPK32"],
        "l1_layers": ["MPK32", "GrassmannWedge(R=22)", "PoissonGQA(p=4)", "MPK32", "GrassmannWedge(R=22)", "PoissonGQA(p=4)"],
        "r0_heads": {"H": 2, "HKV": 1, "hd": 64, "mpk_slots": 32, "wedge_rank": 22, "poisson_p": 4},
        "l1_heads": {"H": 4, "HKV": 1, "hd": 64, "mpk_slots": 32, "wedge_rank": 22, "poisson_p": 4},
        "extra": "Zero-expf B^8 harmonic Poisson kernel P_r(q,k) proportional to ((1-r)^2 / (1+r^2-2r<q,k>))^4 (l%3 triad); 266.2 tok/s 4K decode (2.54x vs A1)",
    },
    {
        "arm": "A6W_Hartley_Poisson",
        "study": "PR #258 (Real-to-Real Hartley DHT + Cauchy-Poisson)",
        "family": "Spectral Hartley-Poisson Semigroup Triad",
        "r0_layers": ["MPK32", "HartleyPoisson(DHT)", "WideGQA", "MPK32"],
        "l1_layers": ["MPK32", "HartleyPoisson(DHT)", "WideGQA", "MPK32", "HartleyPoisson(DHT)", "WideGQA"],
        "r0_heads": {"H": 2, "HKV": 1, "hd": 64, "mpk_slots": 32, "dht_len": 128},
        "l1_heads": {"H": 4, "HKV": 1, "hd": 64, "mpk_slots": 32, "dht_len": 256},
        "extra": "Replaces GrassmannWedge (l%3==1) with involutory real-to-real Bracewell DHT + causal Cauchy-Poisson filter (1 KiB state/layer); best s101 test_bcir=2.9343 BPB",
    },
]


def sha256_file(path: Path) -> tuple[int, str] | tuple[None, None]:
    if not path.is_file():
        return None, None
    h = hashlib.sha256()
    n = 0
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
            n += len(chunk)
    return n, h.hexdigest()


def collect_runs() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    sources = [
        ("PR #257 (KV Co-Design)", KV_STUDY_DIR / "results" / "r0_runs", "R0", KV_CKPT_DIR),
        ("PR #257 (KV Co-Design)", KV_STUDY_DIR / "results" / "k6_mqar_runs", "K6", KV_CKPT_DIR),
        ("PR #257 (KV Co-Design)", KV_STUDY_DIR / "results" / "l1_runs", "L1", KV_CKPT_DIR),
        ("PR #258 (Grassmann/Semigroup/Analytic)", STUDY_DIR / "results" / "r0_runs", "R0", ADV_CKPT_DIR),
        ("PR #258 (Grassmann/Semigroup/Analytic)", STUDY_DIR / "results" / "l1_runs", "L1", ADV_CKPT_DIR),
    ]
    for study_name, rdir, track, ckpt_dir in sources:
        if not rdir.is_dir():
            continue
        for p in sorted(rdir.glob("*.json")):
            d = json.loads(p.read_text(encoding="utf-8"))
            run_id = p.stem
            ckpt_path = ckpt_dir / f"{run_id}.kvckpt"
            ckpt_bytes, ckpt_sha = sha256_file(ckpt_path)
            rel_ckpt = (
                ckpt_path.relative_to(TRAINING_ROOT).as_posix()
                if ckpt_bytes is not None
                else None
            )
            rel_json = p.relative_to(TRAINING_ROOT).as_posix()
            rows.append({
                "run_id": run_id,
                "study": study_name,
                "track": track,
                "arm": d["arm"],
                "optimizer": d.get("optimizer", "F16C_AdamW"),
                "seed": d["seed"],
                "batch": d.get("batch", 8 if track == "L1" else 16),
                "steps": d["steps"],
                "tokens": d["tokens"],
                "peak_lr": d["peak_lr"],
                "ff": d["ff"],
                "non_embed_params": d["non_embed_params"],
                "total_params": d["total_params"],
                "final_train_loss": d["final_train_loss"],
                "eval_bpb": d.get("eval_bpb"),
                "eval_acc_pct": d.get("eval_acc_pct"),
                "train_tok_s": d["train_tok_s"],
                "train_sec": d.get("train_sec"),
                "cached_decode_tok_s": d.get("cached_decode_tok_s", {}),
                "state_4k_f16_mib": d.get("state_4k_f16_mib"),
                "state_4k_f16_kib": d.get("state_4k_f16_kib"),
                "state_4k_fp32_mib": d.get("state_4k_fp32_mib"),
                "state_4k_fp32_kib": d.get("state_4k_fp32_kib"),
                "vmhwm_mib": d.get("vmhwm_mib"),
                "mean_kalman_gain": d.get("mean_kalman_gain"),
                "nan_inf": d.get("nan_inf", 0),
                "result_json": rel_json,
                "checkpoint_rel_path": rel_ckpt,
                "checkpoint_bytes": ckpt_bytes,
                "checkpoint_sha256": ckpt_sha,
            })
    return rows


def build_architectures_md(runs: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    by_arm_r0 = {r["arm"]: r for r in runs if r["track"] == "R0"}
    by_arm_l1 = {r["arm"]: r for r in runs if r["track"] == "L1" and "_B4_" not in r["run_id"]}

    reg_path = KV_STUDY_DIR / "results" / "haswell_asm_registry_schema.json"
    registry = json.loads(reg_path.read_text(encoding="utf-8")) if reg_path.is_file() else {}

    catalog_arms: list[dict[str, Any]] = []
    for spec in ARCHITECTURES_SPEC:
        arm = spec["arm"]
        r0 = by_arm_r0.get(arm, {})
        l1 = by_arm_l1.get(arm, {})
        entry = dict(spec)
        entry["r0_measured"] = {
            "ff": r0.get("ff"),
            "non_embed_params": r0.get("non_embed_params"),
            "total_params": r0.get("total_params"),
            "state_4k_f16_kib": r0.get("state_4k_f16_kib"),
            "state_4k_fp32_kib": r0.get("state_4k_fp32_kib"),
        }
        entry["l1_measured"] = {
            "ff": l1.get("ff"),
            "non_embed_params": l1.get("non_embed_params"),
            "total_params": l1.get("total_params"),
            "state_4k_f16_mib": l1.get("state_4k_f16_mib"),
            "state_4k_fp32_mib": l1.get("state_4k_fp32_mib"),
        }
        catalog_arms.append(entry)

    lines: list[str] = [
        "# BCIR Model Architectures Catalog (PR #257 KV Co-Design + PR #258 Grassmann / C0-Semigroup / Poisson / Hartley)",
        "",
        "Complete architectural specifications, layer-by-layer mixer stacks, matched parameter counts, context-state byte budgets, mathematical equations, and Intel Xeon Haswell-EP macro-assembly registry bindings for all **12 model architectures** tested across `bcir-kv-hw-math-codesign-study` (PR #257) and `bcir-grassmann-semigroup-fk-analytic-study` (PR #258).",
        "",
        "## 1. Summary Table Across All 12 Architectures",
        "",
        "| Architecture | Study | Family | R0 Non-Emb (`4L, d=128`) | R0 `ff` | R0 4K F16 (KiB) | L1 Non-Emb (`6L, d=256`) | L1 Total (`V=4096`) | L1 `ff` | L1 4K F16 (MiB) | L1 4K FP32 (MiB) |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for e in catalog_arms:
        r0m, l1m = e["r0_measured"], e["l1_measured"]
        r0_p = f"{r0m['non_embed_params']:,}" if r0m.get("non_embed_params") else "—"
        l1_p = f"{l1m['non_embed_params']:,}" if l1m.get("non_embed_params") else "—"
        l1_t = f"{l1m['total_params']:,}" if l1m.get("total_params") else "—"
        r0_s = f"{r0m['state_4k_f16_kib']:.1f}" if r0m.get("state_4k_f16_kib") is not None else "—"
        l1_f16 = f"{l1m['state_4k_f16_mib']:.3f}" if l1m.get("state_4k_f16_mib") is not None else "—"
        l1_f32 = f"{l1m['state_4k_fp32_mib']:.3f}" if l1m.get("state_4k_fp32_mib") is not None else "—"
        lines.append(
            f"| `{e['arm']}` | {e['study']} | {e['family']} | {r0_p} | {r0m.get('ff', '—')} | {r0_s} | "
            f"{l1_p} | {l1_t} | {l1m.get('ff', '—')} | {l1_f16} | {l1_f32} |"
        )

    lines += [
        "",
        "## 2. Exact Layer-by-Layer Topologies & Head Geometry",
        "",
        "| Architecture | R0 Layer Stack (`L=4, d=128`) | L1 Layer Stack (`L=6, d=256`) | Attention / State Geometry | Key Architectural Property |",
        "|---|---|---|---|---|",
    ]
    for e in catalog_arms:
        r0_st = " -> ".join(e["r0_layers"])
        l1_st = " -> ".join(e["l1_layers"])
        l1h = ", ".join(f"`{k}={v}`" for k, v in e["l1_heads"].items())
        lines.append(f"| `{e['arm']}` | `{r0_st}` | `{l1_st}` | {l1h} | {e['extra']} |")

    lines += [
        "",
        "## 3. Exact Mathematical Definitions of New Mixers (PR #258)",
        "",
        "1. **Grassmannian Plücker Exterior Wedge (`GrassmannWedge`, rank `R=22`, `231` bivectors):** Projects normalized tokens into $u_t, v_t \\in \\mathbb{R}^{22}$ across multi-scale causal offsets $\\Delta \\in \\{1, 2, 4, 8\\}$ and forms antisymmetric 2-forms $B_{ij}(t) = u_i(t) v_j(t-\\Delta) - u_j(t) v_i(t-\\Delta)$ ($\\binom{22}{2} = 231$ Plücker coordinates) with $O(1)$ recurrent state (`(R+1) * 8 = 184 B`/layer).",
        "2. **BCIR Contractive Symmetric–Skew $C_0$-Semigroup (`BCIR-CSD`, `A6W_CSD_Semigroup`):** Applies Cayley–Strang operator splitting $S_{\\mathrm{CS}}(\\Delta t) = e^{\\frac{\\Delta t}{2} B} (I - \\frac{\\Delta t}{2} C)^{-1}(I + \\frac{\\Delta t}{2} C) e^{\\frac{\\Delta t}{2} B}$ where $B = \\mathrm{diag}(-\\mathrm{softplus}(a_k)) \\preceq -\\mu_0 I$ and $C = -C^T$ consists of $d/2$ learned $2\\times 2$ skew rotations, certifying Lumer–Phillips contraction $\\mu_2(A) < 0 \\implies \\|S_{\\mathrm{CS}}\\|_2 \\le 1$.",
        "3. **Zero-`expf` Spherical-Ball Harmonic Poisson Attention (`A6W_Poisson_Kernel`, `p=4` on $B^8$):** Normalizes queries and keys onto $S^{d_h-1}$ and computes strictly positive rational attention weights:",
        "   $$P_r(\\hat{q}, \\hat{k}) = \\frac{1 - r^2}{(1 + r^2 - 2 r \\langle \\hat{q}, \\hat{k} \\rangle)^4} \\propto \\left(\\frac{(1 - r)^2}{1 + r^2 - 2 r \\langle \\hat{q}, \\hat{k} \\rangle}\\right)^4, \\quad r = 0.05 + 0.935\\,\\sigma(\\rho) \\in (0.05, 0.985)$$",
        "   Eliminating all `expf()` calls and online softmax rescaling in decode.",
        "4. **Real-to-Real Involutory Hartley (`DHT`) + Causal Cauchy–Poisson Semigroup (`A6W_Hartley_Poisson`):** Transforms tokens via orthonormal Bracewell radix-2 DHT ($H = H^T = H^{-1}$), applies per-frequency causal contraction $h_t(k) = e^{-\\tau_k} h_{t-1}(k) + (1 - e^{-\\tau_k}) (H x_t)_k$, and inverts via $H$, requiring `1 KiB` state/layer at `d=256`.",
        "",
        "## 4. Exact 4K Context State Byte Accounting (`L=6, d=256, T=4096`)",
        "",
        "| Configuration | KV Layers | KV Payload | Per-Token Metadata | Unquantized `O(1)` Recurrent State | Total 4K State | Ratio vs `A1` F16 (`12.00 MiB`) | Ratio vs `A1` FP32 (`24.00 MiB`) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
        "| `A1_GQA_B0` (FP32) | 6 (`HKV=2, hd=64`) | 24.000 MiB | — | 0 B | **24.000 MiB** | 0.50x | 1.00x |",
        "| `A1_GQA_B0` (F16) | 6 (`HKV=2, hd=64`) | 12.000 MiB | — | 0 B | **12.000 MiB** | 1.00x | 2.00x |",
        "| `A6W_Triad` / `A6W_Poisson_Kernel` (F16) | 2 (`HKV=1, hd=64`) | 2.000 MiB | — | 0.065 MiB (`67,952 B`) | **2.065 MiB** | **5.81x** | **11.62x** |",
        "| `A6W_Triad` / `A6W_Poisson_Kernel` (`Q2_DHT`, FP16 `(min,scale)`) | 2 (`HKV=1, hd=64`) | 0.250 MiB | 0.0625 MiB | 0.065 MiB (`67,952 B`) | **0.377 MiB** | **31.80x** | **63.61x** |",
        "| `A6W_Triad` / `A6W_Poisson_Kernel` (`Q2_DHT`, FP32 `(min,scale)`) | 2 (`HKV=1, hd=64`) | 0.250 MiB | 0.1250 MiB | 0.065 MiB (`67,952 B`) | **0.440 MiB** | **27.28x** | **54.57x** |",
        "",
    ]

    if registry:
        lines += [
            "## 5. Intel Xeon Haswell-EP 7-Layer Macro-Assembly Registry (`bcir.haswell-ep.asm-registry/1`)",
            "",
            f"- **Source:** `{registry.get('source_header')}` / `{registry.get('source_impl')}` (merged in BCIR PR #863).",
            f"- **Host Capability Bitmask:** `{registry.get('host_cap_hex')}` (`{', '.join(registry.get('host_caps', []))}`).",
            f"- **Dispatch Policies:** `BCIR_ASM_DISPATCH_C_KBLOCK = 0`, `BCIR_ASM_DISPATCH_ASM_KBLOCK = 1`.",
            "",
            "| ID | Kernel Name | Caps Mask | Live YMM | LSD uops | Align (B) | L1d (B) | Contract |",
            "|---:|---|---:|---:|---:|---:|---:|---|",
        ]
        for k in registry.get("kernels", []):
            lines.append(
                f"| `{k['id']}` | `{k['name']}` | `{k['req_caps_hex']}` | {k['ymm_live']} | {k['lsd_uops']} | "
                f"{k['align_bytes']} | {k['l1d_bytes']:,} | {k['contract']} |"
            )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n", {"schema": "bcir.model-architectures-catalog/1", "architectures": catalog_arms, "haswell_registry": registry}


def build_full_runs_md(runs: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    l1_runs = [r for r in runs if r["track"] == "L1"]
    r0_runs = [r for r in runs if r["track"] == "R0"]
    k6_runs = [r for r in runs if r["track"] == "K6"]
    lines: list[str] = [
        "# Full Per-Run & Per-Seed Model Training Archive (40 Complete Runs Across 12 Architectures)",
        "",
        "Every individual model training run, seed, hyperparameter setting, evaluation score, throughput measurement, peak RSS (`VmHWM`), and reloadable `.kvckpt` weight checkpoint SHA-256 across `bcir-kv-hw-math-codesign-study` (PR #257, 24 runs) and `bcir-grassmann-semigroup-fk-analytic-study` (PR #258, 16 runs).",
        "",
        f"- **Total Archived Runs:** `{len(runs)}` (`{len(l1_runs)}` L1 real-text BPE-4096 runs, `{len(r0_runs)}` R0 associative recall runs, `{len(k6_runs)}` K6 MQAR stress runs).",
        f"- **Checkpoints Verified on Disk:** `{sum(1 for r in runs if r['checkpoint_sha256'])}` / `{len(runs)}` (`BCIR Model Training/checkpoints-2026-12/`).",
        "",
        "## 1. All L1 Real-Text BPE-4096 Runs (`6L, d=256`, Individual Seeds)",
        "",
        "| Run ID | Study | Architecture | Opt | Seed | B | Steps | Tokens | Non-Emb | FF | Final Loss | Dev BPB | Test BCIR | Test GPT | 4x Extrap | Train tok/s | 4K Dec tok/s | 4K F16 (MiB) | VmHWM (MiB) | Checkpoint SHA-256 (12) |",
        "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for r in l1_runs:
        eb = r["eval_bpb"] or {}
        dec4k = r["cached_decode_tok_s"].get("f16c_T4096", 0.0)
        csha = r["checkpoint_sha256"][:12] if r["checkpoint_sha256"] else "—"
        lines.append(
            f"| `{r['run_id']}` | {r['study'].split(' ')[1]} | `{r['arm']}` | `{r['optimizer']}` | {r['seed']} | "
            f"{r['batch']} | {r['steps']} | {r['tokens']:,} | {r['non_embed_params']:,} | {r['ff']} | "
            f"{r['final_train_loss']:.4f} | **{eb.get('dev', 0.0):.4f}** | {eb.get('test_bcir', 0.0):.4f} | "
            f"{eb.get('test_gpt', 0.0):.4f} | {eb.get('extrap_4x_dev', 0.0):.4f} | {r['train_tok_s']:.0f} | "
            f"{dec4k:.1f} | {r['state_4k_f16_mib']:.3f} | {r.get('vmhwm_mib', 0.0):.1f} | `{csha}` |"
        )

    lines += [
        "",
        "## 2. All R0 Associative Recall Runs (`4L, d=128`, Individual Seeds)",
        "",
        "| Run ID | Study | Architecture | Seed | Steps | Tokens | Non-Emb | FF | Final Loss | KV-1 | KV-2 | KV-4 | MQAR-8 | MQAR-16 | Passkey | Ordered | KV1-1K | Train tok/s | 4K Dec tok/s | 4K F16 (KiB) | Checkpoint SHA-256 (12) |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for r in r0_runs:
        ac = r["eval_acc_pct"] or {}
        dec4k = r["cached_decode_tok_s"].get("f16c_T4096", 0.0)
        csha = r["checkpoint_sha256"][:12] if r["checkpoint_sha256"] else "—"
        lines.append(
            f"| `{r['run_id']}` | {r['study'].split(' ')[1]} | `{r['arm']}` | {r['seed']} | {r['steps']} | {r['tokens']:,} | "
            f"{r['non_embed_params']:,} | {r['ff']} | {r['final_train_loss']:.4f} | "
            f"{ac.get('kv1_T256', 0.0):.1f}% | {ac.get('kv2_T256', 0.0):.1f}% | {ac.get('kv4_T256', 0.0):.1f}% | "
            f"{ac.get('mqar8_T256', 0.0):.1f}% | {ac.get('mqar16_T256', 0.0):.1f}% | {ac.get('passkey_T256', 0.0):.1f}% | "
            f"{ac.get('ordered_T256', 0.0):.1f}% | {ac.get('kv1_T1024', 0.0):.1f}% | {r['train_tok_s']:.0f} | "
            f"{dec4k:.0f} | {r['state_4k_f16_kib']:.1f} | `{csha}` |"
        )

    if k6_runs:
        lines += [
            "",
            "## 3. All K6 MQAR Long-Horizon Stress Runs (`4L, d=128`, PR #257)",
            "",
            "| Run ID | Architecture | Seed | Steps | Tokens | Non-Emb | Final Loss | MQAR-8 | MQAR-16 | Train tok/s | 4K Dec tok/s | Checkpoint SHA-256 (12) |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
        ]
        for r in k6_runs:
            ac = r["eval_acc_pct"] or {}
            dec4k = r["cached_decode_tok_s"].get("f16c_T4096", 0.0)
            csha = r["checkpoint_sha256"][:12] if r["checkpoint_sha256"] else "—"
            lines.append(
                f"| `{r['run_id']}` | `{r['arm']}` | {r['seed']} | {r['steps']} | {r['tokens']:,} | "
                f"{r['non_embed_params']:,} | {r['final_train_loss']:.4f} | {ac.get('mqar8_T256', 0.0):.1f}% | "
                f"{ac.get('mqar16_T256', 0.0):.1f}% | {r['train_tok_s']:.0f} | {dec4k:.0f} | `{csha}` |"
            )

    lines += [
        "",
        "## 4. Reloading Archived Checkpoints",
        "",
        "All 40 trained `.kvckpt` weight files are stored under `BCIR Model Training/checkpoints-2026-12/` and can be reloaded without retraining:",
        "- **Python (all 40 checkpoints):** `src/stage3_q4_dht_vs_fwht.py::load_kvckpt` automatically detects both the 112-byte PR #257 `kv_model_cfg` header and the 116-byte PR #258 `kv_model_cfg` header (`use_csd_semigroup`).",
        "- **Native C11 (`kv-hw-math-codesign-2026-12-25/`, 24 PR #257 baseline checkpoints, 112-byte header):** `BCIR Model Training/bcir-kv-hw-math-codesign-study/src/bcir_kv_codesign_engine.c::kv_model_load` (and `stage3_posthoc_kv_and_transmla.py`).",
        "- **Native C11 (`grassmann-semigroup-fk-2026-12-25/`, 16 PR #258 checkpoints, 116-byte header):** `BCIR Model Training/bcir-grassmann-semigroup-fk-analytic-study/src/bcir_adv_math_engine.c::kv_model_load`.",
        "",
    ]
    return "\n".join(lines).rstrip() + "\n", {"schema": "bcir.full-model-runs-catalog/1", "run_count": len(runs), "runs": runs}


def main() -> None:
    runs = collect_runs()
    arch_md, arch_json = build_architectures_md(runs)
    runs_md, runs_json = build_full_runs_md(runs)
    (STUDY_DIR / "ARCHITECTURES.md").write_text(arch_md, encoding="utf-8")
    (STUDY_DIR / "results" / "model_architectures.json").write_text(
        json.dumps(arch_json, indent=2) + "\n", encoding="utf-8"
    )
    (STUDY_DIR / "FULL_MODEL_RUNS.md").write_text(runs_md, encoding="utf-8")
    (STUDY_DIR / "results" / "full_model_runs_catalog.json").write_text(
        json.dumps(runs_json, indent=2) + "\n", encoding="utf-8"
    )
    n_ckpts = sum(1 for r in runs if r["checkpoint_sha256"])
    print(f"Exported {len(ARCHITECTURES_SPEC)} architectures and {len(runs)} full model runs ({n_ckpts} verified checkpoints).")


if __name__ == "__main__":
    main()
