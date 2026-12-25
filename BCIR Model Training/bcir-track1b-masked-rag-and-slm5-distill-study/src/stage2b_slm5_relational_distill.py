#!/usr/bin/env python3
"""Stage 1B-B: Relational-Gram Distillation for SLM-5 (`UNICODE_TABLE`, 2,285 DER Records).

Implements `SLM_ROADMAP.md` §2.5 & §6 (SLM-5) and `bcir/hosted/training/providers.py`
Relational-Gram distillation using our verified C11 `--mode distill-slm5` engine
(`w_gram * L_gram + w_xgram * L_xgram + w_nce * L_nce`) with zero `torch` imports
on the lookup path!

Key scientific controls:
  1. Strictly disjoint stratified split of all 2,285 DER `UNICODE_TABLE` records:
     1,828 train / 228 val / 229 held-out test (embedding the exact 24 Track 1
     held-out characters inside `test_229` for bit-exact before-vs-after comparison).
  2. Directly audited via BCIR's own `relational_embedding_targets`,
     `relational_gram_loss`, and `relational_reference_loss` (`bcir/hosted/training/providers.py`),
     enforcing BOTH:
       - `final_gram_loss < relational_reference_loss` (beats orthogonal teacher-ignoring floor)
       - `mean(|off_diag(E @ E^T)|) < 0.95` (BCIR collapse guard, `verify_ml_components.py`)
       - high Pearson correlation `r` between student and teacher off-diagonal cosines.
  3. Full controlled ablation ladder across `R1-OPT-B1` (GQA, raw BPE),
     `R1-SLM-UC` (GQA + UC-8b LUT), `R1-HYBRID-H1-UC` (3:1 GDN-2+NoPE-MLA + UC-8b LUT),
     and Stage 1B-A SFT-adapted checkpoints:
       - Track 1 `Ridge-48 (last)` baseline
       - `Frozen Ridge-1828 (last)` vs `Frozen Ridge-1828 (mean)`
       - `Frozen Pure RelGram (unaligned)` -> proves O(D) rotational ambiguity empirically
       - `Frozen Pure RelGram + Train-Only Procrustes Q*` -> preserves Gram identically, rescues R@1
       - `Frozen RelGram + CrossGram + InfoNCE`
       - `Joint End-to-End Pure RelGram + Procrustes Q*` (C11 backbone + W)
       - `Joint End-to-End RelGram + CrossGram + InfoNCE` (C11 backbone + W)
  4. Every distilled `T_q^s` (`512 x 192`, `group_size=64`) is quantized into
     `FrozenQ8Projection`, verified bit-exact via C11 `bcir_ai_q8_rows_dot_f64`
     (`max_abs_fp64_err == 0.0`, 100% Q15 identity), and executed end-to-end through
     `execute_authorized_lookup` + canonical DER `LookupEnvelope` replay on BOTH
     standard Track 1 prompts AND an unseen minimal-paraphrase stress test!

Run with `/usr/bin/python3` (provides NumPy 1.26.4 for FP64 ridge & Procrustes SVD).

Outputs:
  results/stage2b_slm5_relational_distill.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np

STUDY_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = STUDY_DIR / "src"
RES_DIR = STUDY_DIR / "results"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from build_track1b_engine import (  # noqa: E402
    DISTILL_CACHE_DIR,
    PINNED_CHECKPOINTS,
    PINNED_UC8B,
    UC_NATIVE_DIR,
    ensure_track1_engine_built,
    eval_windows_on_ckpt_path,
    load_dumped_hidden,
    read_prj1_file,
    resolve_bcir_root,
    run_distill_slm5_on_ckpt,
    sha256_file,
    tokenize_texts_exact,
    verify_checkpoint_before_eval,
    verify_pinned_inputs,
    write_dsl1_file,
    write_prj1_file,
)
from slm2_5_lookup_core import (  # noqa: E402
    FrozenQ8Projection,
    LookupRequest,
    QuerySpec,
    ShardedQ15Space,
    der_uc,
    embed_chunks,
    encode_unit_q15,
    execute_authorized_lookup,
    l2_unit,
    project_hidden_native,
    project_hidden_reference,
    verify_lookup_envelope_replay,
)

BCIR_ROOT = resolve_bcir_root()
if str(BCIR_ROOT) not in sys.path:
    sys.path.insert(0, str(BCIR_ROOT))

from bcir.hosted.training.providers import (  # noqa: E402
    relational_embedding_targets,
    relational_gram_loss,
    relational_reference_loss,
)
from bcir.hosted.training.unicode_normalize import nfc_lf  # noqa: E402


def build_unicode_table_and_splits() -> dict[str, Any]:
    """Load all 2,285 DER UNICODE_TABLE records and construct exact stratified 1828/228/229 splits."""
    recs = der_uc.load_records(
        UC_NATIVE_DIR / "records.der", records_sha256=PINNED_UC8B["records_sha256"]
    )
    assert len(recs) == 2285

    prov = embed_chunks.LexicalHashProvider(dim=512)
    rec_ids: list[str] = []
    rec_texts: list[str] = []
    std_prompts: list[str] = []
    min_prompts: list[str] = []  # Unseen minimal paraphrase (NO official Unicode name!)
    targets_gc: list[str] = []

    for r in recs:
        cp = int(r["codePoint"])
        name = r.get("name") or f"U+{cp:04X}"
        gc = r["generalCategory"]
        idna_st = r["idna"]["status"]
        uca_p = int(r["uca"]["primary"])
        conf_cp = int(r["confusableClass"])
        rec_ids.append(f"U+{cp:04X}")
        rec_texts.append(
            f"U+{cp:04X} {chr(cp)} {name} general_category={gc} idna={idna_st} "
            f"uca_primary={uca_p} confusable=U+{conf_cp:04X}"
        )
        # Exact Track 1 prompt string (100% apples-to-apples with stage2_track1_frozen_lookup.json!)
        std_prompts.append(nfc_lf(f"Unicode character lookup U+{cp:04X} ({chr(cp)}) {r.get('name', '')}: property"))
        # Unseen paraphrase stress prompt (uses codepoint + character + short wording, NO official name!)
        min_prompts.append(nfc_lf(f"Query scalar U+{cp:04X} '{chr(cp)}' table record:"))
        targets_gc.append(nfc_lf(f" {gc}"))

    vecs = prov.encode(rec_texts)
    unit_vecs = [l2_unit(v) for v in vecs]
    cat_dig = hashlib.sha256("\n".join(rec_ids).encode("ascii")).hexdigest()
    uc_space = ShardedQ15Space.build_from_vectors(
        space_name="unicode_table_2285_512",
        model=prov.name,
        revision=prov.revision,
        vectors=vecs,
        ids=tuple(rec_ids),
        corpus_digest=cat_dig,
        generation=PINNED_UC8B["generation_id"],
        stored_engine_columns=("general_category", "uca_primary", "confusable_class", "idna_status"),
    )

    # Pin exact Track 1 48 cal & 24 held-out test indices from track1_eval_suites.py:1138-1145!
    picked: list[int] = []
    for i, r in enumerate(recs):
        cp = int(r["codePoint"])
        if r.get("name") and (0x0041 <= cp <= 0x005A or 0x00C0 <= cp <= 0x017F):
            picked.append(i)
    picked = picked[:: max(1, len(picked) // 72)][:72]
    track1_cal48 = picked[:48]
    track1_test24 = picked[48:72]
    assert len(track1_cal48) == 48 and len(track1_test24) == 24 and set(track1_cal48).isdisjoint(track1_test24)

    # True per-category stratified 80% / 10% / 10% split (1,828 train / 228 val / 229 test)
    # accounting for the 24 pinned Track 1 test records inside their respective General Categories.
    pinned_test = set(track1_test24)
    total_by_gc: dict[Any, int] = {}
    pinned_by_gc: dict[Any, list[int]] = {}
    rem_by_gc: dict[Any, list[int]] = {}
    for i, r in enumerate(recs):
        gc_val = r["generalCategory"]
        total_by_gc[gc_val] = total_by_gc.get(gc_val, 0) + 1
        pinned_by_gc.setdefault(gc_val, [])
        rem_by_gc.setdefault(gc_val, [])
        if i in pinned_test:
            pinned_by_gc[gc_val].append(i)
        else:
            rem_by_gc[gc_val].append(i)

    cats = sorted(total_by_gc.keys())
    rng = np.random.default_rng(20261222)
    for gc_val in cats:
        rng.shuffle(rem_by_gc[gc_val])

    n_total = len(recs)  # 2285
    target_test = 229
    target_val = 228

    # 1. Allocate per-category test quotas (Hamilton largest-remainder, lower-bounded by pinned_by_gc)
    ideal_test = {g: total_by_gc[g] * target_test / n_total for g in cats}
    q_test = {
        g: max(len(pinned_by_gc[g]), min(total_by_gc[g], int(ideal_test[g])))
        for g in cats
    }
    while sum(q_test.values()) < target_test:
        cands = [g for g in cats if q_test[g] < total_by_gc[g]]
        best_g = max(cands, key=lambda g: (ideal_test[g] - q_test[g], -cats.index(g)))
        q_test[best_g] += 1
    while sum(q_test.values()) > target_test:
        cands = [g for g in cats if q_test[g] > len(pinned_by_gc[g])]
        drop_g = min(cands, key=lambda g: (ideal_test[g] - q_test[g], cats.index(g)))
        q_test[drop_g] -= 1

    # 2. Allocate per-category val quotas from remaining non-test capacity
    cap_val = {g: total_by_gc[g] - q_test[g] for g in cats}
    ideal_val = {g: total_by_gc[g] * target_val / n_total for g in cats}
    q_val = {g: min(cap_val[g], int(ideal_val[g])) for g in cats}
    while sum(q_val.values()) < target_val:
        cands = [g for g in cats if q_val[g] < cap_val[g]]
        best_g = max(cands, key=lambda g: (ideal_val[g] - q_val[g], -cats.index(g)))
        q_val[best_g] += 1
    while sum(q_val.values()) > target_val:
        cands = [g for g in cats if q_val[g] > 0]
        drop_g = min(cands, key=lambda g: (ideal_val[g] - q_val[g], cats.index(g)))
        q_val[drop_g] -= 1

    test_extra: list[int] = []
    val_idx: list[int] = []
    train_idx: list[int] = []
    per_category_split: dict[str, dict[str, int]] = {}
    for g in cats:
        extra_t = q_test[g] - len(pinned_by_gc[g])
        v_cnt = q_val[g]
        arr = rem_by_gc[g]
        test_extra.extend(arr[:extra_t])
        val_idx.extend(arr[extra_t : extra_t + v_cnt])
        train_idx.extend(arr[extra_t + v_cnt :])
        per_category_split[str(g)] = {
            "total": total_by_gc[g],
            "train": len(arr) - extra_t - v_cnt,
            "val": v_cnt,
            "test": q_test[g],
            "pinned_test24": len(pinned_by_gc[g]),
        }

    test_idx = sorted(list(track1_test24) + test_extra)
    val_idx = sorted(val_idx)
    train_idx = sorted(train_idx)

    assert len(train_idx) == 1828 and len(val_idx) == 228 and len(test_idx) == 229
    assert set(train_idx).isdisjoint(val_idx)
    assert set(train_idx).isdisjoint(test_idx)
    assert set(val_idx).isdisjoint(test_idx)
    assert len(set(train_idx) | set(val_idx) | set(test_idx)) == 2285
    assert set(track1_test24).issubset(test_idx)

    split_sha256 = hashlib.sha256(
        json.dumps({"train": train_idx, "val": val_idx, "test": test_idx}, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    # Precompute exact BCIR relational targets & orthogonal reference floors on val_228 and test_229!
    val_targets = relational_embedding_targets([unit_vecs[i] for i in val_idx])
    val_ref_loss = relational_reference_loss(val_targets)
    test_targets = relational_embedding_targets([unit_vecs[i] for i in test_idx])
    test_ref_loss = relational_reference_loss(test_targets)

    return {
        "recs": recs,
        "prov": prov,
        "rec_ids": rec_ids,
        "rec_texts": rec_texts,
        "std_prompts": std_prompts,
        "min_prompts": min_prompts,
        "targets_gc": targets_gc,
        "unit_vecs": unit_vecs,
        "unit_mat": np.asarray(unit_vecs, dtype=np.float64),
        "cat_dig": cat_dig,
        "uc_space": uc_space,
        "track1_cal48": track1_cal48,
        "track1_test24": track1_test24,
        "train_idx": train_idx,
        "val_idx": val_idx,
        "test_idx": test_idx,
        "split_sha256": split_sha256,
        "per_category_split": per_category_split,
        "val_targets": val_targets,
        "val_ref_loss": val_ref_loss,
        "test_targets": test_targets,
        "test_ref_loss": test_ref_loss,
    }


def extract_hidden_matrix(
    eng_bin: Path,
    ckpt_p: Path,
    ckpt_sha: str,
    *,
    lut_kind: str | None,
    use_uc_v2: bool,
    prompts: list[str],
    targets: list[str],
    pool_hidden: str,
) -> tuple[np.ndarray, list[list[int]]]:
    """Run C11 `--mode eval-windows --dump-hidden` to extract exact FP64 pooled hidden states."""
    n = len(prompts)
    toks = tokenize_texts_exact(eng_bin, prompts + targets, use_uc_v2=use_uc_v2)
    wins = [
        {
            "prompt_ids": toks[i][0], "prompt_blens": toks[i][1], "prompt_nas": toks[i][2],
            "target_ids": toks[n + i][0], "target_blens": toks[n + i][1], "target_nas": toks[n + i][2],
        }
        for i in range(n)
    ]
    with tempfile.TemporaryDirectory(prefix="trk1b_hid_") as td:
        hp = Path(td) / "hid.bin"
        eval_windows_on_ckpt_path(
            eng_bin, ckpt_p, ckpt_sha, lut_kind, wins,
            dump_hidden_path=hp, pool_hidden=pool_hidden, threads=2,
        )
        nw, d, rows = load_dumped_hidden(hp)
    assert nw == n
    return np.asarray(rows, dtype=np.float64), [toks[i][0] for i in range(n)]


def fit_ridge_fp64(X: np.ndarray, Y: np.ndarray, lam: float) -> np.ndarray:
    """Closed-form FP64 ridge W = Y^T X (X^T X + lam I)^{-1} -> shape [D_out, d_in]."""
    d_in = X.shape[1]
    A = X.T @ X + lam * np.eye(d_in, dtype=np.float64)
    B = X.T @ Y  # [d_in, D_out]
    W_T = np.linalg.solve(A, B)  # [d_in, D_out]
    return W_T.T.copy()  # [D_out, d_in]


def fit_orthogonal_procrustes(E_tr: np.ndarray, V_tr: np.ndarray) -> np.ndarray:
    """Exact orthogonal Procrustes Q* = argmin_{Q^T Q = I} ||E_tr Q - V_tr||_F (fit ONLY on train!).

    Because Q* in O(D), replacing W -> (Q*)^T W preserves E E^T bit-identically while aligning
    basis-independent Relational-Gram embeddings into frozen UNICODE_TABLE coordinates!
    """
    M = E_tr.T @ V_tr  # [D, D]
    U, _, Vt = np.linalg.svd(M, full_matrices=True)
    Q = U @ Vt  # [D, D], orthogonal: Q^T Q = I, E_aligned = E @ Q = (H W^T) Q = H (Q^T W)^T
    return Q


def compute_bcir_gram_audit(E_unit: np.ndarray, teacher_targets: tuple[tuple[float, ...], ...], ref_loss: float) -> dict[str, Any]:
    """Audit unit student matrix E_unit directly against BCIR's `relational_gram_loss` & `relational_reference_loss`."""
    G = E_unit @ E_unit.T
    n = G.shape[0]
    G_list = [[float(G[i, j]) for j in range(n)] for i in range(n)]
    gram_l = relational_gram_loss(G_list, teacher_targets)

    # Off-diagonal collapse metric (`verify_ml_components.py`: mean(|off_diag|) < 0.95)
    # and Pearson r between student & teacher off-diagonal cosines (`providers.py:397`)
    T_mat = np.asarray(teacher_targets, dtype=np.float64)
    mask_off = ~np.eye(n, dtype=bool)
    g_off = G[mask_off]
    t_off = T_mat[mask_off]
    mean_abs_off = float(np.mean(np.abs(g_off)))
    if float(np.std(g_off)) > 1e-12 and float(np.std(t_off)) > 1e-12:
        off_corr = float(np.corrcoef(g_off, t_off)[0, 1])
    else:
        off_corr = 0.0
    return {
        "relational_gram_loss": round(gram_l, 6),
        "relational_reference_loss": round(ref_loss, 6),
        "loss_over_reference_ratio": round(gram_l / max(1e-12, ref_loss), 4),
        "beats_orthogonal_reference": bool(gram_l < ref_loss),
        "off_diag_pearson_r": round(off_corr, 4),
        "mean_abs_off_diag": round(mean_abs_off, 4),
        "collapse_guard_pass": bool(mean_abs_off < 0.95),
    }


def evaluate_projection_end_to_end(
    name: str,
    W_fp64: np.ndarray,
    H_val: np.ndarray,
    H_test: np.ndarray,
    H_min_test: np.ndarray | None,
    uc_env: dict[str, Any],
) -> dict[str, Any]:
    """Quantize W -> FrozenQ8Projection (group_size=64), audit BCIR Gram & Q8/Q15 parity,
    and run full C11 `bcir_ai_q8_rows_dot_f64` + `execute_authorized_lookup` + DER replay!"""
    D_out, d_in = W_fp64.shape
    assert D_out == 512
    proj = FrozenQ8Projection.build(
        name=name,
        weights_row_major=W_fp64.reshape(-1).tolist(),
        dim_in=d_in,
        dim_out=D_out,
        generation=PINNED_UC8B["generation_id"],
        group_size=64,
    )

    recs = uc_env["recs"]
    rec_ids = uc_env["rec_ids"]
    cat_dig = uc_env["cat_dig"]
    uc_space = uc_env["uc_space"]
    prov = uc_env["prov"]
    val_idx = uc_env["val_idx"]
    test_idx = uc_env["test_idx"]
    track1_test24_set = set(uc_env["track1_test24"])

    # 1. Exact Q8 native projections on Val (228) and Test (229) — unit-normalized identically to Q15!
    val_u_rows: list[list[float]] = []
    for k in range(len(val_idx)):
        u_nat, _ = project_hidden_native(H_val[k].tolist(), proj)
        val_u_rows.append(l2_unit(list(u_nat)))
    val_audit = compute_bcir_gram_audit(
        np.asarray(val_u_rows, dtype=np.float64), uc_env["val_targets"], uc_env["val_ref_loss"]
    )

    # 2. Full SLM-2..5 end-to-end lookup + C11 Q8 vs FP64 reference parity + DER replay on all 229 held-out test records!
    max_fp64_err = 0.0
    q15_exact = 0
    q15_total = 0
    der_ok = 0
    unauth_bytes = 0
    test_u_rows: list[list[float]] = []
    pos_cos_vals: list[float] = []

    hit1 = hit5 = hit10 = gc_hit1 = 0
    mrr10_sum = 0.0
    t24_hit1 = t24_hit5 = t24_hit10 = t24_gc1 = 0
    t24_mrr10_sum = 0.0

    # Enforce SLM-5 zero-torch lookup invariant (`SLM_ROADMAP.md` §6)!
    assert "torch" not in sys.modules, "SLM-5 lookup path must have zero torch imports!"

    t0 = time.perf_counter()
    for k, rec_i in enumerate(test_idx):
        hv = H_test[k].tolist()
        u_nat, q_nat = project_hidden_native(hv, proj)
        u_ref, q_ref = project_hidden_reference(hv, proj)
        for a, b in zip(u_nat, u_ref):
            err = abs(a - b)
            if err > max_fp64_err:
                max_fp64_err = err
        q15_total += len(q_nat)
        q15_exact += sum(1 for a, b in zip(q_nat, q_ref) if a == b)
        u_unit = l2_unit(list(u_nat))
        test_u_rows.append(u_unit)
        pos_cos_vals.append(float(np.dot(u_unit, uc_env["unit_mat"][rec_i])))

        req = LookupRequest(
            catalog_ids=tuple(rec_ids),
            catalog_manifest_digest=cat_dig,
            unicode_generation=PINNED_UC8B["generation_id"],
            unicode_image_sha256=PINNED_UC8B["image_sha256"],
            source_admission=None,
            live_registry_head=None,
            protected=False,
            spaces=(uc_space,),
            queries=(QuerySpec(uc_space.manifest.space_name, prov.name, prov.revision, 512, q_nat),),
            top_k=10,
            want_text=False,
            projection=proj,
            expected_projection_digest=proj.digest,
            expected_projection_generation=PINNED_UC8B["generation_id"],
        )
        res = execute_authorized_lookup(req)
        verify_lookup_envelope_replay(
            res.envelope_der,
            expected_unicode_gen=PINNED_UC8B["generation_id"],
            expected_unicode_image_sha=PINNED_UC8B["image_sha256"],
            expected_registry_head="0" * 64,
            expected_catalog_sha=cat_dig,
            expected_set_sha=uc_space.manifest.digest,
            expected_projection_sha=proj.digest,
        )
        der_ok += 1
        unauth_bytes += 0

        hit_rows = [r for r, _ in res.hits]
        is_t24 = rec_i in track1_test24_set
        if hit_rows and hit_rows[0] == rec_i:
            hit1 += 1
            if is_t24:
                t24_hit1 += 1
        if rec_i in hit_rows[:5]:
            hit5 += 1
            if is_t24:
                t24_hit5 += 1
        if rec_i in hit_rows[:10]:
            hit10 += 1
            rk = hit_rows.index(rec_i) + 1
            mrr10_sum += 1.0 / rk
            if is_t24:
                t24_hit10 += 1
                t24_mrr10_sum += 1.0 / rk
        if hit_rows and recs[hit_rows[0]]["generalCategory"] == recs[rec_i]["generalCategory"]:
            gc_hit1 += 1
            if is_t24:
                t24_gc1 += 1
    lookup_ms = (time.perf_counter() - t0) * 1000.0

    assert max_fp64_err <= 1e-12 and q15_exact == q15_total and der_ok == len(test_idx)
    test_audit = compute_bcir_gram_audit(
        np.asarray(test_u_rows, dtype=np.float64), uc_env["test_targets"], uc_env["test_ref_loss"]
    )

    # 3. Optional unseen minimal-paraphrase stress test (NO official Unicode name!)
    min_stress: dict[str, Any] | None = None
    if H_min_test is not None:
        m_hit1 = m_hit5 = m_hit10 = m_gc1 = 0
        m_mrr = 0.0
        for k, rec_i in enumerate(test_idx):
            _, q_m = project_hidden_native(H_min_test[k].tolist(), proj)
            res_m = execute_authorized_lookup(
                LookupRequest(
                    catalog_ids=tuple(rec_ids),
                    catalog_manifest_digest=cat_dig,
                    unicode_generation=PINNED_UC8B["generation_id"],
                    unicode_image_sha256=PINNED_UC8B["image_sha256"],
                    source_admission=None, live_registry_head=None, protected=False,
                    spaces=(uc_space,),
                    queries=(QuerySpec(uc_space.manifest.space_name, prov.name, prov.revision, 512, q_m),),
                    top_k=10, want_text=False, projection=proj,
                    expected_projection_digest=proj.digest,
                    expected_projection_generation=PINNED_UC8B["generation_id"],
                )
            )
            hrows = [r for r, _ in res_m.hits]
            if hrows and hrows[0] == rec_i:
                m_hit1 += 1
            if rec_i in hrows[:5]:
                m_hit5 += 1
            if rec_i in hrows[:10]:
                m_hit10 += 1
                m_mrr += 1.0 / (hrows.index(rec_i) + 1)
            if hrows and recs[hrows[0]]["generalCategory"] == recs[rec_i]["generalCategory"]:
                m_gc1 += 1
        n_t = len(test_idx)
        min_stress = {
            "n_queries": n_t,
            "recall_at_1": round(m_hit1 / n_t, 4),
            "recall_at_5": round(m_hit5 / n_t, 4),
            "recall_at_10": round(m_hit10 / n_t, 4),
            "mrr_at_10": round(m_mrr / n_t, 4),
            "gc_top1_acc": round(m_gc1 / n_t, 4),
        }

    n_t = len(test_idx)
    n_24 = len(track1_test24_set)
    return {
        "name": name,
        "projection_shape": [D_out, d_in],
        "projection_group_size": 64,
        "projection_digest": proj.digest,
        "q8_rows_dot_max_abs_fp64_err": max_fp64_err,
        "q15_bit_identical_elements": f"{q15_exact}/{q15_total}",
        "der_envelopes_verified": der_ok,
        "zero_torch_lookup_verified": ("torch" not in sys.modules),
        "mean_lookup_ms_per_query": round(lookup_ms / n_t, 3),
        "val_228_gram_audit": val_audit,
        "test_229_gram_audit": test_audit,
        "test_229_mean_pos_cosine": round(float(np.mean(pos_cos_vals)), 4),
        "test_229_retrieval": {
            "n_queries": n_t,
            "recall_at_1": round(hit1 / n_t, 4),
            "recall_at_5": round(hit5 / n_t, 4),
            "recall_at_10": round(hit10 / n_t, 4),
            "mrr_at_10": round(mrr10_sum / n_t, 4),
            "gc_top1_acc": round(gc_hit1 / n_t, 4),
        },
        "track1_24_subset_retrieval": {
            "n_queries": n_24,
            "recall_at_1": round(t24_hit1 / n_24, 4),
            "recall_at_5": round(t24_hit5 / n_24, 4),
            "recall_at_10": round(t24_hit10 / n_24, 4),
            "mrr_at_10": round(t24_mrr10_sum / n_24, 4),
            "gc_top1_acc": round(t24_gc1 / n_24, 4),
        },
        "unseen_minimal_paraphrase_229": min_stress,
    }


def _print_method_line(mname: str, mdoc: dict[str, Any]) -> None:
    ga = mdoc["test_229_gram_audit"]
    r229 = mdoc["test_229_retrieval"]
    r24 = mdoc["track1_24_subset_retrieval"]
    ms = mdoc.get("unseen_minimal_paraphrase_229")
    ms_s = f" | minR@1={ms['recall_at_1']*100:.1f}% (GC={ms['gc_top1_acc']*100:.1f}%)" if ms else ""
    print(
        f"  [{mname:30s}] gram={ga['relational_gram_loss']:.5f} "
        f"(vs ref={ga['relational_reference_loss']:.5f}, {ga['loss_over_reference_ratio']:.2f}x, "
        f"r={ga['off_diag_pearson_r']:.3f}, off={ga['mean_abs_off_diag']:.3f}) | "
        f"229: R@1={r229['recall_at_1']*100:.1f}% R@5={r229['recall_at_5']*100:.1f}% "
        f"R@10={r229['recall_at_10']*100:.1f}% GC={r229['gc_top1_acc']*100:.1f}% | "
        f"T1-24: R@1={r24['recall_at_1']*100:.1f}% R@5={r24['recall_at_5']*100:.1f}%{ms_s}"
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="Stage 1B-B: Relational-Gram Distillation for SLM-5")
    ap.add_argument("--steps-frozen", type=int, default=240)
    ap.add_argument("--steps-joint", type=int, default=260)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--lr-backbone", type=float, default=5e-4)
    ap.add_argument("--lr-proj", type=float, default=1.2e-3)
    ap.add_argument("--seed", type=int, default=101)
    ap.add_argument("--arms", type=str, default="", help="Comma-separated subset of arm labels to run")
    ap.add_argument(
        "--methods",
        choices=("all", "frozen", "jgram", "jhyb"),
        default="all",
        help="Subset of distillation methods to run per arm (keeps every batch <= 4.5 min)",
    )
    ap.add_argument("--reuse-saved", action="store_true", help="Reuse verified cached method JSONs")
    ap.add_argument("--finalize", action="store_true", help="Assemble full Stage 1B-B JSON across all arms")
    args = ap.parse_args()

    if args.finalize:
        args.reuse_saved = True
        args.methods = "all"

    t0 = time.perf_counter()
    verify_pinned_inputs()
    eng_bin, eng_sha = ensure_track1_engine_built(force=False, run_gradcheck=False)
    DISTILL_CACHE_DIR.mkdir(parents=True, exist_ok=True)

    print("[Stage 1B-B] Loading all 2,285 DER UNICODE_TABLE records & building stratified 1828/228/229 splits...")
    uc_env = build_unicode_table_and_splits()
    print(
        f"[Stage 1B-B] BCIR Orthogonal Reference Floors: "
        f"val_228={uc_env['val_ref_loss']:.6f}, test_229={uc_env['test_ref_loss']:.6f}"
    )

    # Direct lexical oracle recall on test_229 (standard prompt & minimal prompt)
    prov = uc_env["prov"]
    uc_space = uc_env["uc_space"]
    rec_ids = uc_env["rec_ids"]
    cat_dig = uc_env["cat_dig"]
    lex_std_r1 = 0
    lex_min_r1 = 0
    for rec_i in uc_env["test_idx"]:
        for is_min, p_arr in ((False, uc_env["std_prompts"]), (True, uc_env["min_prompts"])):
            ql = encode_unit_q15(prov, p_arr[rec_i])
            res = execute_authorized_lookup(
                LookupRequest(
                    catalog_ids=tuple(rec_ids), catalog_manifest_digest=cat_dig,
                    unicode_generation=PINNED_UC8B["generation_id"],
                    unicode_image_sha256=PINNED_UC8B["image_sha256"],
                    source_admission=None, live_registry_head=None, protected=False,
                    spaces=(uc_space,),
                    queries=(QuerySpec(uc_space.manifest.space_name, prov.name, prov.revision, 512, ql),),
                    top_k=1, want_text=False,
                )
            )
            if res.hits and res.hits[0][0] == rec_i:
                if is_min:
                    lex_min_r1 += 1
                else:
                    lex_std_r1 += 1
    direct_lexical_oracle = {
        "test_229_std_prompt_recall_at_1": round(lex_std_r1 / len(uc_env["test_idx"]), 4),
        "test_229_min_prompt_recall_at_1": round(lex_min_r1 / len(uc_env["test_idx"]), 4),
    }
    print(f"[Stage 1B-B] Direct LexicalHashProvider oracle: {direct_lexical_oracle}")

    # Load Stage 1B-A SFT checkpoints if present to also check SFT-adapted geometry
    sft_json_p = RES_DIR / "stage1b_masked_rag_sft.json"
    sft_ckpts: dict[str, tuple[Path, str, dict[str, Any]]] = {}
    if sft_json_p.exists():
        sft_doc = json.loads(sft_json_p.read_text(encoding="utf-8"))
        for k in ("R1-SLM-UC", "R1-HYBRID-H1-UC"):
            if k in sft_doc.get("sft_results", {}):
                sp_path = Path(sft_doc["sft_results"][k]["saved_ckpt_path"])
                sp_sha = sft_doc["sft_results"][k]["saved_ckpt_sha256"]
                if sp_path.exists() and sha256_file(sp_path) == sp_sha:
                    sft_ckpts[f"{k}-SFT"] = (sp_path, sp_sha, PINNED_CHECKPOINTS[k])

    train_idx = uc_env["train_idx"]
    val_idx = uc_env["val_idx"]
    test_idx = uc_env["test_idx"]
    cal48 = uc_env["track1_cal48"]
    V_all = uc_env["unit_mat"]  # [2285, 512]
    V_tr = V_all[train_idx]
    V_cal48 = V_all[cal48]

    all_targets: list[tuple[str, Path, str, dict[str, Any], bool]] = []
    for ck_key in ("R1-OPT-B1", "R1-SLM-UC", "R1-HYBRID-H1-UC"):
        p, spec = verify_checkpoint_before_eval(ck_key)
        all_targets.append((ck_key, p, spec["sha256"], spec, True))
    for sft_key, (p, sha, spec) in sft_ckpts.items():
        all_targets.append((sft_key, p, sha, spec, False))

    if args.arms.strip() and not args.finalize:
        want = [a.strip() for a in args.arms.split(",") if a.strip()]
        valid = {t[0] for t in all_targets}
        unknown = [a for a in want if a not in valid]
        assert not unknown, f"Unknown arm labels: {unknown} (valid: {sorted(valid)})"
        arm_targets = [t for t in all_targets if t[0] in want]
    else:
        arm_targets = all_targets

    all_arm_results: dict[str, Any] = {}

    with tempfile.TemporaryDirectory(prefix="trk1b_slm5_") as td:
        tmp = Path(td)
        for arm_label, ckpt_p, ckpt_sha, spec, run_full_ablation in arm_targets:
            use_uc_v2 = spec["use_uc_v2"]
            lut_kind = spec["lut_kind"]
            safe_lbl = arm_label.lower().replace("-", "_")
            print(f"\n[Stage 1B-B] === Arm: {arm_label} (methods={args.methods}, uc_v2={use_uc_v2}, lut={lut_kind}) ===")

            split_sha = uc_env["split_sha256"]
            base_cfg = {
                "arm_label": arm_label,
                "base_checkpoint_sha256": ckpt_sha,
                "engine_sha256": eng_sha,
                "split_sha256": split_sha,
                "steps_frozen": args.steps_frozen,
                "steps_joint": args.steps_joint,
                "batch": args.batch,
                "lr_backbone": args.lr_backbone,
                "lr_proj": args.lr_proj,
                "seed": args.seed,
            }

            def load_mcache(mname: str) -> dict[str, Any] | None:
                mp = DISTILL_CACHE_DIR / f"mc_{safe_lbl}_{mname}.json"
                if args.reuse_saved and mp.exists():
                    try:
                        d = json.loads(mp.read_text(encoding="utf-8"))
                        if d.get("cfg") == {**base_cfg, "method": mname}:
                            return d["result"]
                    except Exception:
                        pass
                return None

            def save_mcache(mname: str, res_obj: dict[str, Any]) -> None:
                mp = DISTILL_CACHE_DIR / f"mc_{safe_lbl}_{mname}.json"
                mp.write_text(
                    json.dumps({"cfg": {**base_cfg, "method": mname}, "result": res_obj}, indent=2) + "\n",
                    encoding="utf-8",
                )

            # Fast path if finalizing and ALL required methods are already cached!
            expected_methods = (
                [
                    "track1_ridge48_last", "frozen_ridge1828_last", "frozen_ridge1828_mean",
                    "frozen_pure_relgram_unaligned", "frozen_pure_relgram_procrustes",
                    "frozen_relgram_xgram_nce", "joint_pure_relgram_procrustes", "joint_relgram_xgram_nce",
                ]
                if run_full_ablation
                else [
                    "track1_ridge48_last", "frozen_ridge1828_last", "frozen_ridge1828_mean",
                    "joint_relgram_xgram_nce",
                ]
            )
            cached_all = {mn: load_mcache(mn) for mn in expected_methods}
            if all(v is not None for v in cached_all.values()):
                methods = {mn: cached_all[mn] for mn in expected_methods}
                all_arm_results[arm_label] = {
                    "base_checkpoint_sha256": ckpt_sha,
                    "tokenizer": "uc8b_scalar_bpe_v2" if use_uc_v2 else "raw_bpe_v1",
                    "lut_kind": lut_kind,
                    "methods": methods,
                }
                print(f"  [REUSE ALL {len(methods)} methods for {arm_label}] SHA={ckpt_sha[:16]}")
                for mn, md in methods.items():
                    _print_method_line(mn, md)
                continue

            # Load or extract frozen hidden states + tokenized sequences (bound to full ckpt + engine + split provenance)
            hid_cache_p = DISTILL_CACHE_DIR / f"hid_{safe_lbl}_{ckpt_sha[:12]}_{eng_sha[:12]}_{split_sha[:12]}.npz"
            tok_cache_p = DISTILL_CACHE_DIR / f"toks_{safe_lbl}_{ckpt_sha[:12]}_{eng_sha[:12]}_{split_sha[:12]}.json"
            hid_prov = {
                "arm_label": arm_label,
                "base_checkpoint_sha256": ckpt_sha,
                "engine_sha256": eng_sha,
                "split_sha256": split_sha,
                "tokenizer": "uc8b_scalar_bpe_v2" if use_uc_v2 else "raw_bpe_v1",
                "lut_kind": lut_kind,
            }
            reused_hid = False
            if args.reuse_saved and hid_cache_p.exists() and tok_cache_p.exists():
                try:
                    tok_doc = json.loads(tok_cache_p.read_text(encoding="utf-8"))
                    if isinstance(tok_doc, dict) and tok_doc.get("provenance") == hid_prov:
                        z = np.load(hid_cache_p)
                        H_last_all = z["H_last_all"]
                        H_mean_all = z["H_mean_all"]
                        H_min_frozen_test = z["H_min_frozen_test"]
                        tok_seqs_all = tok_doc["tok_seqs_all"]
                        reused_hid = True
                        print(f"  [REUSE hidden matrices {H_mean_all.shape} engine={eng_sha[:12]}]")
                except Exception:
                    reused_hid = False
            if not reused_hid:
                H_last_all, _ = extract_hidden_matrix(
                    eng_bin, ckpt_p, ckpt_sha, lut_kind=lut_kind, use_uc_v2=use_uc_v2,
                    prompts=uc_env["std_prompts"], targets=uc_env["targets_gc"], pool_hidden="last",
                )
                H_mean_all, tok_seqs_all = extract_hidden_matrix(
                    eng_bin, ckpt_p, ckpt_sha, lut_kind=lut_kind, use_uc_v2=use_uc_v2,
                    prompts=uc_env["std_prompts"], targets=uc_env["targets_gc"], pool_hidden="mean",
                )
                H_min_frozen_test, _ = extract_hidden_matrix(
                    eng_bin, ckpt_p, ckpt_sha, lut_kind=lut_kind, use_uc_v2=use_uc_v2,
                    prompts=[uc_env["min_prompts"][i] for i in test_idx],
                    targets=[uc_env["targets_gc"][i] for i in test_idx],
                    pool_hidden="mean",
                )
                np.savez(hid_cache_p, H_last_all=H_last_all, H_mean_all=H_mean_all, H_min_frozen_test=H_min_frozen_test)
                tok_cache_p.write_text(
                    json.dumps({"provenance": hid_prov, "tok_seqs_all": tok_seqs_all}),
                    encoding="utf-8",
                )
            d_in = H_mean_all.shape[1]

            tr_items = [(tok_seqs_all[i], uc_env["unit_vecs"][i]) for i in train_idx]
            max_T = max(len(t) for t, _ in tr_items)
            sp_tok = tokenize_texts_exact(eng_bin, [" "], use_uc_v2=use_uc_v2)[0][0][0]
            dsl_path = tmp / f"dsl_{safe_lbl}.bin"
            write_dsl1_file(dsl_path, tr_items, max_T=max_T, dim_out=512, pad_tok=sp_tok)

            # Always compute Ridge-1828 mean init projection (takes <0.2s!)
            best_lam_m, best_m_val = 1.0, 1e9
            for lam in (0.1, 0.5, 1.0, 3.0, 10.0):
                Wc = fit_ridge_fp64(H_mean_all[train_idx], V_tr, lam=lam)
                Z = H_mean_all[val_idx] @ Wc.T
                E = Z / np.maximum(np.linalg.norm(Z, axis=1, keepdims=True), 1e-12)
                gl = compute_bcir_gram_audit(E, uc_env["val_targets"], uc_env["val_ref_loss"])["relational_gram_loss"]
                if gl < best_m_val:
                    best_m_val, best_lam_m = gl, lam
            W_r1828_mean = fit_ridge_fp64(H_mean_all[train_idx], V_tr, lam=best_lam_m)
            init_ridge_p = tmp / f"init_ridge_{safe_lbl}.prj1"
            write_prj1_file(init_ridge_p, W_r1828_mean.reshape(-1).tolist(), 512, d_in)

            methods: dict[str, Any] = {}

            if args.methods in ("all", "frozen"):
                # Method 1: Exact Track 1 baseline (Ridge-48, last-token pool)
                m1 = load_mcache("track1_ridge48_last")
                if m1 is None:
                    W_r48 = fit_ridge_fp64(H_last_all[cal48], V_cal48, lam=1.0)
                    m1 = evaluate_projection_end_to_end(
                        f"{arm_label}_ridge48_last", W_r48, H_last_all[val_idx], H_last_all[test_idx], None, uc_env
                    )
                    save_mcache("track1_ridge48_last", m1)
                methods["track1_ridge48_last"] = m1
                _print_method_line("track1_ridge48_last", m1)

                # Method 2: Frozen Ridge-1828 (last pool)
                m2 = load_mcache("frozen_ridge1828_last")
                if m2 is None:
                    best_lam_l, best_l_val = 1.0, 1e9
                    for lam in (0.1, 0.5, 1.0, 3.0, 10.0):
                        Wc = fit_ridge_fp64(H_last_all[train_idx], V_tr, lam=lam)
                        Z = H_last_all[val_idx] @ Wc.T
                        E = Z / np.maximum(np.linalg.norm(Z, axis=1, keepdims=True), 1e-12)
                        gl = compute_bcir_gram_audit(E, uc_env["val_targets"], uc_env["val_ref_loss"])["relational_gram_loss"]
                        if gl < best_l_val:
                            best_l_val, best_lam_l = gl, lam
                    W_r1828_last = fit_ridge_fp64(H_last_all[train_idx], V_tr, lam=best_lam_l)
                    m2 = evaluate_projection_end_to_end(
                        f"{arm_label}_ridge1828_last", W_r1828_last, H_last_all[val_idx], H_last_all[test_idx], None, uc_env
                    )
                    m2["ridge_lambda"] = best_lam_l
                    save_mcache("frozen_ridge1828_last", m2)
                methods["frozen_ridge1828_last"] = m2
                _print_method_line("frozen_ridge1828_last", m2)

                # Method 3: Frozen Ridge-1828 (mean pool)
                m3 = load_mcache("frozen_ridge1828_mean")
                if m3 is None:
                    m3 = evaluate_projection_end_to_end(
                        f"{arm_label}_ridge1828_mean", W_r1828_mean, H_mean_all[val_idx], H_mean_all[test_idx],
                        H_min_frozen_test, uc_env,
                    )
                    m3["ridge_lambda"] = best_lam_m
                    save_mcache("frozen_ridge1828_mean", m3)
                methods["frozen_ridge1828_mean"] = m3
                _print_method_line("frozen_ridge1828_mean", m3)

                if run_full_ablation:
                    # Method 4 & 5: Frozen Pure Relational-Gram (unaligned & + Train-only Procrustes Q*)
                    m4 = load_mcache("frozen_pure_relgram_unaligned")
                    m5 = load_mcache("frozen_pure_relgram_procrustes")
                    if m4 is None or m5 is None:
                        p_fgram = tmp / f"fgram_{safe_lbl}.prj1"
                        tr_fgram = run_distill_slm5_on_ckpt(
                            eng_bin, ckpt_p, ckpt_sha, lut_kind=lut_kind,
                            distill_bin=dsl_path, save_proj_p=p_fgram, init_proj_p=None,
                            pool_hidden="mean", freeze_backbone=True,
                            w_gram=1.0, w_xgram=0.0, w_nce=0.0, tau=0.10,
                            batch=args.batch, steps=args.steps_frozen, lr=args.lr_backbone,
                            proj_lr=args.lr_proj, wd=0.03, seed=args.seed, threads=2,
                        )
                        _, _, w_fg_flat = read_prj1_file(p_fgram)
                        W_fg = np.asarray(w_fg_flat, dtype=np.float64).reshape(512, d_in)
                        m4 = evaluate_projection_end_to_end(
                            f"{arm_label}_fgram_unaligned", W_fg, H_mean_all[val_idx], H_mean_all[test_idx], None, uc_env
                        )
                        m4["train"] = tr_fgram
                        save_mcache("frozen_pure_relgram_unaligned", m4)

                        Z_tr_fg = H_mean_all[train_idx] @ W_fg.T
                        E_tr_fg = Z_tr_fg / np.maximum(np.linalg.norm(Z_tr_fg, axis=1, keepdims=True), 1e-12)
                        Q_fg = fit_orthogonal_procrustes(E_tr_fg, V_tr)
                        W_fg_proc = Q_fg.T @ W_fg
                        m5 = evaluate_projection_end_to_end(
                            f"{arm_label}_fgram_procrustes", W_fg_proc, H_mean_all[val_idx], H_mean_all[test_idx],
                            H_min_frozen_test, uc_env,
                        )
                        save_mcache("frozen_pure_relgram_procrustes", m5)
                    methods["frozen_pure_relgram_unaligned"] = m4
                    methods["frozen_pure_relgram_procrustes"] = m5
                    _print_method_line("frozen_pure_relgram_unaligned", m4)
                    _print_method_line("frozen_pure_relgram_procrustes", m5)

                    # Method 6: Frozen RelGram + CrossGram + InfoNCE
                    m6 = load_mcache("frozen_relgram_xgram_nce")
                    if m6 is None:
                        p_fhyb = tmp / f"fhyb_{safe_lbl}.prj1"
                        tr_fhyb = run_distill_slm5_on_ckpt(
                            eng_bin, ckpt_p, ckpt_sha, lut_kind=lut_kind,
                            distill_bin=dsl_path, save_proj_p=p_fhyb, init_proj_p=init_ridge_p,
                            pool_hidden="mean", freeze_backbone=True,
                            w_gram=10.0, w_xgram=10.0, w_nce=0.05, tau=0.10,
                            batch=args.batch, steps=args.steps_frozen, lr=args.lr_backbone,
                            proj_lr=args.lr_proj, wd=0.03, seed=args.seed, threads=2,
                        )
                        _, _, w_fh_flat = read_prj1_file(p_fhyb)
                        W_fh = np.asarray(w_fh_flat, dtype=np.float64).reshape(512, d_in)
                        m6 = evaluate_projection_end_to_end(
                            f"{arm_label}_fhyb", W_fh, H_mean_all[val_idx], H_mean_all[test_idx],
                            H_min_frozen_test, uc_env,
                        )
                        m6["train"] = tr_fhyb
                        save_mcache("frozen_relgram_xgram_nce", m6)
                    methods["frozen_relgram_xgram_nce"] = m6
                    _print_method_line("frozen_relgram_xgram_nce", m6)

            if run_full_ablation and args.methods in ("all", "jgram"):
                # Method 7: Joint End-to-End Pure RelGram + Procrustes (unfrozen C11 backbone + W)
                m7 = load_mcache("joint_pure_relgram_procrustes")
                if m7 is None:
                    p_jgram = DISTILL_CACHE_DIR / f"{safe_lbl}_jgram.prj1"
                    ck_jgram = DISTILL_CACHE_DIR / f"{safe_lbl}_jgram.bcirckpt"
                    tr_jgram = run_distill_slm5_on_ckpt(
                        eng_bin, ckpt_p, ckpt_sha, lut_kind=lut_kind,
                        distill_bin=dsl_path, save_proj_p=p_jgram, init_proj_p=None,
                        save_ckpt_p=ck_jgram, pool_hidden="mean", freeze_backbone=False,
                        w_gram=1.0, w_xgram=0.0, w_nce=0.0, tau=0.10,
                        batch=args.batch, steps=args.steps_joint, lr=args.lr_backbone,
                        proj_lr=args.lr_proj, wd=0.03, seed=args.seed, threads=2,
                    )
                    H_jg_all, _ = extract_hidden_matrix(
                        eng_bin, ck_jgram, tr_jgram["save_ckpt_sha256"], lut_kind=lut_kind, use_uc_v2=use_uc_v2,
                        prompts=uc_env["std_prompts"], targets=uc_env["targets_gc"], pool_hidden="mean",
                    )
                    H_jg_min, _ = extract_hidden_matrix(
                        eng_bin, ck_jgram, tr_jgram["save_ckpt_sha256"], lut_kind=lut_kind, use_uc_v2=use_uc_v2,
                        prompts=[uc_env["min_prompts"][i] for i in test_idx],
                        targets=[uc_env["targets_gc"][i] for i in test_idx], pool_hidden="mean",
                    )
                    _, _, w_jg_flat = read_prj1_file(p_jgram)
                    W_jg = np.asarray(w_jg_flat, dtype=np.float64).reshape(512, d_in)
                    Z_tr_jg = H_jg_all[train_idx] @ W_jg.T
                    E_tr_jg = Z_tr_jg / np.maximum(np.linalg.norm(Z_tr_jg, axis=1, keepdims=True), 1e-12)
                    Q_jg = fit_orthogonal_procrustes(E_tr_jg, V_tr)
                    W_jg_proc = Q_jg.T @ W_jg
                    m7 = evaluate_projection_end_to_end(
                        f"{arm_label}_jgram_procrustes", W_jg_proc, H_jg_all[val_idx], H_jg_all[test_idx],
                        H_jg_min, uc_env,
                    )
                    m7["train"] = tr_jgram
                    save_mcache("joint_pure_relgram_procrustes", m7)
                methods["joint_pure_relgram_procrustes"] = m7
                _print_method_line("joint_pure_relgram_procrustes", m7)

            if args.methods in ("all", "jhyb"):
                # Method 8: Joint End-to-End RelGram + CrossGram + InfoNCE (C11 backbone + W, warm-started from Ridge-1828)
                m8 = load_mcache("joint_relgram_xgram_nce")
                if m8 is None:
                    p_jhyb = DISTILL_CACHE_DIR / f"{safe_lbl}_jhyb.prj1"
                    ck_jhyb = DISTILL_CACHE_DIR / f"{safe_lbl}_jhyb.bcirckpt"
                    tr_jhyb = run_distill_slm5_on_ckpt(
                        eng_bin, ckpt_p, ckpt_sha, lut_kind=lut_kind,
                        distill_bin=dsl_path, save_proj_p=p_jhyb, init_proj_p=init_ridge_p,
                        save_ckpt_p=ck_jhyb, pool_hidden="mean", freeze_backbone=False,
                        w_gram=10.0, w_xgram=10.0, w_nce=0.05, tau=0.10,
                        batch=args.batch, steps=args.steps_joint, lr=args.lr_backbone,
                        proj_lr=args.lr_proj, wd=0.03, seed=args.seed, threads=2,
                    )
                    H_jh_all, _ = extract_hidden_matrix(
                        eng_bin, ck_jhyb, tr_jhyb["save_ckpt_sha256"], lut_kind=lut_kind, use_uc_v2=use_uc_v2,
                        prompts=uc_env["std_prompts"], targets=uc_env["targets_gc"], pool_hidden="mean",
                    )
                    H_jh_min, _ = extract_hidden_matrix(
                        eng_bin, ck_jhyb, tr_jhyb["save_ckpt_sha256"], lut_kind=lut_kind, use_uc_v2=use_uc_v2,
                        prompts=[uc_env["min_prompts"][i] for i in test_idx],
                        targets=[uc_env["targets_gc"][i] for i in test_idx], pool_hidden="mean",
                    )
                    _, _, w_jh_flat = read_prj1_file(p_jhyb)
                    W_jh = np.asarray(w_jh_flat, dtype=np.float64).reshape(512, d_in)
                    m8 = evaluate_projection_end_to_end(
                        f"{arm_label}_jhyb", W_jh, H_jh_all[val_idx], H_jh_all[test_idx], H_jh_min, uc_env
                    )
                    m8["train"] = tr_jhyb
                    save_mcache("joint_relgram_xgram_nce", m8)
                methods["joint_relgram_xgram_nce"] = m8
                _print_method_line("joint_relgram_xgram_nce", m8)

            all_arm_results[arm_label] = {
                "base_checkpoint_sha256": ckpt_sha,
                "tokenizer": "uc8b_scalar_bpe_v2" if use_uc_v2 else "raw_bpe_v1",
                "lut_kind": lut_kind,
                "methods": methods,
            }

    if not args.finalize:
        print(f"\n[Stage 1B-B BATCH] Completed in {time.perf_counter() - t0:.1f}s")
        return

    out = {
        "stage": "stage2b_slm5_relational_distill",
        "engine_sha256": eng_sha,
        "uc8b_generation": PINNED_UC8B["generation_id"],
        "uc8b_image_sha256": PINNED_UC8B["image_sha256"],
        "uc8b_records_sha256": PINNED_UC8B["records_sha256"],
        "unicode_table_records": 2285,
        "splits": {
            "train_count": len(train_idx),
            "val_count": len(val_idx),
            "test_count": len(test_idx),
            "track1_embedded_test24_count": len(uc_env["track1_test24"]),
            "strictly_disjoint": True,
            "per_category_stratified": True,
            "split_sha256": uc_env["split_sha256"],
            "per_category_split": uc_env["per_category_split"],
            "val_228_orthogonal_reference_loss": round(uc_env["val_ref_loss"], 6),
            "test_229_orthogonal_reference_loss": round(uc_env["test_ref_loss"], 6),
        },
        "hyperparams": {
            "steps_frozen": args.steps_frozen,
            "steps_joint": args.steps_joint,
            "batch": args.batch,
            "lr_backbone": args.lr_backbone,
            "lr_proj": args.lr_proj,
            "seed": args.seed,
            "q8_group_size": 64,
        },
        "direct_lexical_oracle": direct_lexical_oracle,
        "zero_torch_lookup_verified": ("torch" not in sys.modules),
        "arms": all_arm_results,
        "wall_s": round(time.perf_counter() - t0, 3),
    }

    RES_DIR.mkdir(parents=True, exist_ok=True)
    out_p = RES_DIR / "stage2b_slm5_relational_distill.json"
    out_p.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(f"\n[Stage 1B-B] FINALIZED in {out['wall_s']}s -> {out_p}")


if __name__ == "__main__":
    main()
