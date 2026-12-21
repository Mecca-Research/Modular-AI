#!/usr/bin/env python3
"""Stage 2B: Track 1 Retrieval-Conditioned Continuation & Transfer Topology Evaluation
(Strictly Before Staged Pre-Alignment).

Tests why Stage 2A's 160-step frozen LM checkpoints failed zero-shot RAG copying (0–6% flip,
ΔBPB vs shuffled ≈ 0.000) by running a matched, strictly-disjoint 102,400-token retrieval-
conditioned causal LM continuation (160 steps, B=4, T=160, lr=2.5e-3, ZERO prealign stages,
ZERO SLM-1 control tokens) across ALL 6 R1 topologies (`OPT-B1`, `OPT-H1`, `SLM-V2-NoFeat`,
`SLM-UC-Shuf`, `SLM-UC`, `HYBRID-H1-UC`), then re-evaluating every SHA-256-verified checkpoint
under the EXACT SAME Stage 2A controls:
  1. Unseen 48-query multi-source RAG (`no_lookup` vs `exact_lookup` vs `shuffled_lookup`,
     ASCII vs non-ASCII target subgroups, exact UTF-8 byte BPB).
  2. Unseen 16-fact fixed-weight update (`H1 -> H2`, zero weight changes between H1 & H2).
  3. Held-out `val_general` retention check (before vs after continuation).
  4. SLM-5 frozen `BCIRQ8` projection on `R1-OPT-B1-RAG` into `2,285` DER `UNICODE_TABLE`.

Outputs:
  results/stage2b_track1_retrieval_transfer.json
"""

from __future__ import annotations

import hashlib
import json
import random
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

STUDY_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = STUDY_DIR / "src"
RES_DIR = STUDY_DIR / "results"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from build_track1_engine import (  # noqa: E402
    PINNED_CHECKPOINTS,
    PINNED_UC8B,
    SHARD_DIR,
    TRACK1_CACHE,
    UC_NATIVE_DIR,
    ensure_track1_engine_built,
    eval_windows_on_ckpt_path,
    load_dumped_hidden,
    resolve_bcir_root,
    sha256_file,
    tokenize_texts_exact,
    verify_checkpoint_before_eval,
    verify_pinned_inputs,
)
from slm2_5_lookup_core import (  # noqa: E402
    FrozenQ8Projection,
    LookupRequest,
    QuerySpec,
    ShardedQ15Space,
    der_uc,
    embed_chunks,
    execute_authorized_lookup,
    l2_unit,
    load_der_latin_codepoints,
    project_hidden_native,
    project_hidden_reference,
    verify_lookup_envelope_replay,
)
from stage2_frozen_b1_and_topology_rag import (  # noqa: E402
    _clean_excerpt,
    _solve_ridge_projection,
    build_eval_windows_for_tokenizer,
    build_rag_dataset_and_catalog,
    execute_rag_retrieval_trace,
    make_chunk_row,
)

BCIR_ROOT = resolve_bcir_root()
BCIR_TOOLS = BCIR_ROOT / "training" / "tools"
if str(BCIR_TOOLS) not in sys.path:
    sys.path.insert(0, str(BCIR_TOOLS))

import catalog as bcir_catalog  # noqa: E402
from bcir.hosted.training.unicode_normalize import nfc_lf  # noqa: E402
from db import sources as bcir_sources  # noqa: E402

R1_CKPTS = [
    "R1-OPT-B1",
    "R1-OPT-H1",
    "R1-SLM-V2-NoFeat",
    "R1-SLM-UC-Shuf",
    "R1-SLM-UC",
    "R1-HYBRID-H1-UC",
]
RAG_CONT_CKPT_DIR = TRACK1_CACHE / "checkpoints_rag_cont"

# Verified canonical continuation digests (+160 steps, B=4, T=160, lr=2.5e-3, wd=0.05, seed=101)
PINNED_POST_CONT_CKPTS: dict[str, dict[str, str]] = {
    "R1-OPT-B1": {
        "post_cont_checkpoint_sha256": "e085d3d0e15e630fe6977b64eba6353aee529acfa46c82ce4d421320dce2c57b",
        "train_shard_sha256": "5a8666957c953a869a9b035e147e751abdb2ff9d086e43e2eeca32e50b591a9a",
    },
    "R1-OPT-H1": {
        "post_cont_checkpoint_sha256": "53cf44d7bc25c012ba5f60b32678fd93ac92dd6fc27c4a056fce6b0588b0bdc3",
        "train_shard_sha256": "5a8666957c953a869a9b035e147e751abdb2ff9d086e43e2eeca32e50b591a9a",
    },
    "R1-SLM-V2-NoFeat": {
        "post_cont_checkpoint_sha256": "c1d14e4dc015d4904e2fb662932421972363f4d416f642f068b5776571ad4f27",
        "train_shard_sha256": "4f000683e77b56f9417e9d40bc7ea070eed1b1bc899625ead33e4e197f0efca6",
    },
    "R1-SLM-UC-Shuf": {
        "post_cont_checkpoint_sha256": "de3481515c9c3c3ed58dcb6d5576e5fdacb1bc2a83fa4bccb0a95a872548f640",
        "train_shard_sha256": "4f000683e77b56f9417e9d40bc7ea070eed1b1bc899625ead33e4e197f0efca6",
    },
    "R1-SLM-UC": {
        "post_cont_checkpoint_sha256": "3f824b4dd130871633d3461b7fe31c43ebd681f56f8601670aa8566d1b9103e7",
        "train_shard_sha256": "4f000683e77b56f9417e9d40bc7ea070eed1b1bc899625ead33e4e197f0efca6",
    },
    "R1-HYBRID-H1-UC": {
        "post_cont_checkpoint_sha256": "d80f638ccdb1d6331a0b5737afea11eefee85f5d7297074eeb156961ab60ce00",
        "train_shard_sha256": "4f000683e77b56f9417e9d40bc7ea070eed1b1bc899625ead33e4e197f0efca6",
    },
}


def verify_saved_continuation_ckpt(
    ck: str,
    ckpt_path: Path,
    expected_cfg: dict[str, Any],
) -> tuple[bool, str]:
    """Validate saved continuation checkpoint digest & config BEFORE its first load.

    Refuses missing files, untrained copies of the base checkpoint, sidecar config drift,
    or SHA-256 mismatch against the persisted sidecar / canonical continuation pin.
    """
    if not ckpt_path.exists():
        return False, "missing checkpoint"
    actual_sha = sha256_file(ckpt_path)
    if actual_sha == expected_cfg["base_checkpoint_sha256"]:
        return False, "checkpoint SHA-256 matches untrained base checkpoint"

    meta_path = ckpt_path.with_suffix(".meta.json")
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception as exc:
            return False, f"unreadable sidecar metadata: {exc}"
        for k, v in expected_cfg.items():
            if meta.get(k) != v:
                return False, f"sidecar config mismatch on {k}: {meta.get(k)!r} != {v!r}"
        if meta.get("post_cont_checkpoint_sha256") != actual_sha:
            return False, "on-disk checkpoint SHA-256 disagrees with persisted sidecar"
        return True, actual_sha

    pinned = PINNED_POST_CONT_CKPTS.get(ck)
    canonical_match = (
        pinned is not None
        and expected_cfg["steps"] == 160
        and expected_cfg["batch"] == 4
        and expected_cfg["seq_len"] == 160
        and expected_cfg["lr"] == 2.5e-3
        and expected_cfg["wd"] == 0.05
        and expected_cfg["seed"] == 101
        and expected_cfg["train_shard_sha256"] == pinned["train_shard_sha256"]
        and actual_sha == pinned["post_cont_checkpoint_sha256"]
    )
    if canonical_match:
        # Persist verified sidecar metadata for subsequent audits
        meta_path.write_text(
            json.dumps({**expected_cfg, "post_cont_checkpoint_sha256": actual_sha}, indent=2) + "\n",
            encoding="utf-8",
        )
        return True, actual_sha
    return False, "missing sidecar metadata and on-disk SHA-256 does not match pinned continuation"


def build_disjoint_retrieval_train_corpus(
    test_queries: list[dict[str, Any]],
    test_fact_entities: set[str],
    test_fact_values: set[str],
) -> tuple[str, dict[str, Any]]:
    """Build a strictly disjoint ~220 KB retrieval-grounded causal LM continuation corpus.

    Composition:
      - 40% Disjoint real BCIR docs + GPT Data `SRC / Q / A` verbatim copy spans
      - 40% Disjoint synthetic ASCII + Unicode (diacritic, Greek, math) key-value records
            (including 2-record distractor prompts so the model must attend to the matching key!)
      - 20% General `train.txt` retention text
    """
    forbidden_targets = {q["target"].strip() for q in test_queries if len(q["target"].strip()) >= 8}
    forbidden_entities = set(test_fact_entities) | set(test_fact_values)

    def is_clean_train_text(s: str) -> bool:
        for ft in forbidden_targets:
            if ft in s:
                return False
        for fe in forbidden_entities:
            if fe in s:
                return False
        return True

    # 1. Harvest disjoint BCIR docs paragraphs (strictly skipping first 80 ASCII & 48 Unicode!)
    bcir_files = sorted((BCIR_ROOT / "docs").rglob("*.md"))
    all_paras: list[tuple[str, str]] = []
    seen: set[str] = set()
    for fp in bcir_files:
        try:
            raw = fp.read_text(encoding="utf-8", errors="strict")
        except UnicodeDecodeError:
            continue
        for para in nfc_lf(raw).split("\n\n"):
            p = " ".join(para.split())
            if not (130 <= len(p) <= 380):
                continue
            if p.startswith("|") or p.startswith("```") or p.startswith("#") or "http" in p:
                continue
            k = p[:60]
            if k in seen:
                continue
            seen.add(k)
            if is_clean_train_text(p):
                all_paras.append((fp.name, p))
    # Skip initial prefix slice used by Stage 2A test set and take disjoint tail
    disjoint_paras = all_paras[120:420]
    rng = random.Random(20261221)
    rng.shuffle(disjoint_paras)

    copy_blocks: list[str] = []
    for idx, (fname, para) in enumerate(disjoint_paras):
        clean_p = _clean_excerpt(para, 300)
        words = clean_p.split()
        if len(words) < 16:
            continue
        mid = rng.randint(6, max(7, len(words) - 8))
        tlen = min(8, len(words) - mid)
        prefix = " ".join(words[:mid])
        suffix = " ".join(words[mid : mid + tlen])
        tag = f"TRN-D{idx:03d}"
        blk = f"SRC: [{tag} | {fname}] {clean_p}\nQ: [{tag}] Continue verbatim: {prefix}\nA: {suffix}\n"
        if is_clean_train_text(blk):
            copy_blocks.append(blk)

    # 2. Disjoint synthetic key-value grounded facts (ASCII + Latin diacritics + Greek + Math!)
    #    Half single-record, half 2-record distractor context so attention MUST match the key!
    train_attrs = [
        "buffer stride", "digest tag", "route policy", "cache budget",
        "codec label", "locale code", "spectral cap", "bound formula",
        "scalar norm", "table index", "epoch marker", "arena limit",
    ]
    ascii_vals = [
        "KBLOCK-32B", "AVX2-FMA3", "RING-4096", "Q15-EXACT", "DER-STRICT",
        "SHA256-V4", "L3-PINNED", "PAGE-64K", "HASH-512D", "SLAB-256K",
        "ZERO-COPY", "TILE-16X8", "POOL-2THR", "MASK-LIVE", "HEAD-SYNC",
        "ARENA-16M", "CHECK-OK7", "FAST-SEEK", "CANON-V9", "BOUND-1K",
    ]
    unicode_vals = [
        "Montréal-NFC", "Zürich-umlaut", "Kraków-L1", "Crème-brûlée",
        "Göttingen-ß", "Tromsø-north", "Brno-český", "Belém-tilde",
        "α+β=γ", "λ₁≤λ₂", "∑xᵢ²→0", "θ=256·κ", "Δt≥1/n", "ω∈Ω",
        "μ=√(σ²)", "Φ(x)≠Ψ(x)", "Πₖ(1−ε)", "ζ₄=exp(iπ/2)",
        "Prague-řeka", "Malmö-åker", "Sevilla-ñ", "Cluj-ș/ț",
        "İzmir-case", "Đà-Nẵng", "Κόσμος-Grek", "Киев-Cyrl",
    ]
    kv_blocks: list[str] = []
    for idx in range(420):
        ent = f"TRN-Node-{idx:03d}"
        attr = train_attrs[idx % len(train_attrs)]
        val_pool = unicode_vals if (idx % 2 == 1) else ascii_vals
        val = f"{val_pool[idx % len(val_pool)]}-{10 + (idx % 89)}"
        if idx % 2 == 0:
            blk = (
                f"SRC: RECORD {ent} | {attr} = {val}. Verified training entry for {ent} {attr}: {val}.\n"
                f"RECORD {ent} | {attr} = {val}\n"
            )
        else:
            ent2 = f"TRN-Node-{(idx + 173) % 420:03d}"
            attr2 = train_attrs[(idx + 5) % len(train_attrs)]
            val2 = f"{val_pool[(idx + 7) % len(val_pool)]}-{10 + ((idx + 13) % 89)}"
            if idx % 4 == 1:
                blk = (
                    f"SRC: RECORD {ent} | {attr} = {val}. RECORD {ent2} | {attr2} = {val2}.\n"
                    f"RECORD {ent} | {attr} = {val}\n"
                )
            else:
                blk = (
                    f"SRC: RECORD {ent2} | {attr2} = {val2}. RECORD {ent} | {attr} = {val}.\n"
                    f"RECORD {ent} | {attr} = {val}\n"
                )
        assert is_clean_train_text(blk)
        kv_blocks.append(blk)

    # 3. 20% general retention slices from train.txt
    train_txt_p = SHARD_DIR / "train.txt"
    gen_blocks: list[str] = []
    if train_txt_p.exists():
        raw_tr = train_txt_p.read_text(encoding="utf-8", errors="replace")[:180_000]
        for para in raw_tr.split("\n\n"):
            p = " ".join(para.split())
            if 120 <= len(p) <= 360 and is_clean_train_text(p):
                gen_blocks.append(p + "\n")
                if len(gen_blocks) >= 160:
                    break

    # Interleave deterministically (~40% copy, ~40% KV, ~20% general)
    mixed: list[str] = []
    max_n = max(len(copy_blocks), len(kv_blocks), len(gen_blocks))
    for i in range(max_n):
        if copy_blocks:
            mixed.append(copy_blocks[i % len(copy_blocks)])
        if kv_blocks:
            mixed.append(kv_blocks[i % len(kv_blocks)])
        if gen_blocks and (i % 2 == 0):
            mixed.append(gen_blocks[(i // 2) % len(gen_blocks)])

    full_text = "\n".join(mixed)
    # Final hard zero-leakage verification!
    for ft in forbidden_targets:
        assert ft not in full_text, f"Leakage detected: {ft!r}"
    for fe in forbidden_entities:
        assert fe not in full_text, f"Entity/value leakage detected: {fe!r}"

    stats = {
        "copy_blocks": len(copy_blocks),
        "kv_blocks": len(kv_blocks),
        "general_retention_blocks": len(gen_blocks),
        "total_utf8_bytes": len(full_text.encode("utf-8")),
        "zero_test_overlap_verified": True,
        "corpus_sha256": hashlib.sha256(full_text.encode("utf-8")).hexdigest(),
    }
    return full_text, stats


def write_u16_shard_from_text(eng_bin: Path, text: str, out_path: Path, *, use_uc_v2: bool) -> dict[str, Any]:
    """Tokenize text in 4KB chunks via exact C11 tokenizer and write uint16 shard."""
    chunks = [chunk for chunk in text.split("\n") if chunk.strip()]
    tok_out = tokenize_texts_exact(eng_bin, [c + "\n" for c in chunks], use_uc_v2=use_uc_v2)
    ids_flat: list[int] = []
    tot_bytes = 0
    for ids, blens, _ in tok_out:
        ids_flat.extend(ids)
        tot_bytes += sum(blens)
    out_path.write_bytes(struct.pack(f"<{len(ids_flat)}H", *ids_flat))
    return {
        "tokens": len(ids_flat),
        "exact_bytes": tot_bytes,
        "bpt": round(tot_bytes / max(1, len(ids_flat)), 5),
        "sha256": sha256_file(out_path),
    }


def eval_facts_on_ckpt(
    eng_bin: Path,
    ckpt_p: Path,
    ckpt_sha: str,
    lut_kind: str | None,
    fw: dict[str, list[dict[str, Any]]],
    n_facts: int,
    ckpt_key: str,
) -> dict[str, Any]:
    ev = {
        k: eval_windows_on_ckpt_path(eng_bin, ckpt_p, ckpt_sha, lut_kind, fw[k], ckpt_key=ckpt_key, threads=2)
        for k in fw
    }
    raw_flip = 0
    cal_flip = 0
    h1_pref_v1 = 0
    h2_pref_v2 = 0
    for i in range(n_facts):
        n_v1 = ev["no_v1"]["windows"][i]["exact_bpb"]
        n_v2 = ev["no_v2"]["windows"][i]["exact_bpb"]
        h1_v1 = ev["h1_v1"]["windows"][i]["exact_bpb"]
        h1_v2 = ev["h1_v2"]["windows"][i]["exact_bpb"]
        h2_v1 = ev["h2_v1"]["windows"][i]["exact_bpb"]
        h2_v2 = ev["h2_v2"]["windows"][i]["exact_bpb"]
        p1_raw = h1_v1 < h1_v2
        p2_raw = h2_v2 < h2_v1
        if p1_raw:
            h1_pref_v1 += 1
        if p2_raw:
            h2_pref_v2 += 1
        if p1_raw and p2_raw:
            raw_flip += 1
        # Base-rate-calibrated flip: H1 reduces V1 relative to no_lookup more than V2,
        # AND H2 reduces V2 relative to no_lookup more than V1!
        p1_cal = (h1_v1 - n_v1) < (h1_v2 - n_v2)
        p2_cal = (h2_v2 - n_v2) < (h2_v1 - n_v1)
        if p1_cal and p2_cal:
            cal_flip += 1

    delta_v1_copy = ev["h2_v1"]["exact_bpb"] - ev["h1_v1"]["exact_bpb"]
    delta_v2_copy = ev["h1_v2"]["exact_bpb"] - ev["h2_v2"]["exact_bpb"]
    return {
        "checkpoint_sha256": ckpt_sha,
        "no_lookup_v1_bpb": ev["no_v1"]["exact_bpb"],
        "no_lookup_v2_bpb": ev["no_v2"]["exact_bpb"],
        "h1_lookup_v1_bpb": ev["h1_v1"]["exact_bpb"],
        "h1_lookup_v2_bpb": ev["h1_v2"]["exact_bpb"],
        "h2_lookup_v1_bpb": ev["h2_v1"]["exact_bpb"],
        "h2_lookup_v2_bpb": ev["h2_v2"]["exact_bpb"],
        "h1_v1_top1_pct": ev["h1_v1"]["top1_pct"],
        "h2_v2_top1_pct": ev["h2_v2"]["top1_pct"],
        "no_v1_top1_pct": ev["no_v1"]["top1_pct"],
        "no_v2_top1_pct": ev["no_v2"]["top1_pct"],
        "h1_prefers_v1_count": h1_pref_v1,
        "h2_prefers_v2_count": h2_pref_v2,
        "raw_fixed_weight_flip_count": raw_flip,
        "raw_fixed_weight_flip_rate": round(raw_flip / n_facts, 4),
        "calibrated_fixed_weight_flip_count": cal_flip,
        "calibrated_fixed_weight_flip_rate": round(cal_flip / n_facts, 4),
        "signed_copy_shift_v1_bpb": round(delta_v1_copy, 4),
        "signed_copy_shift_v2_bpb": round(delta_v2_copy, 4),
        "mean_signed_copy_shift_bpb": round(0.5 * (delta_v1_copy + delta_v2_copy), 4),
    }


def eval_slm5_on_ckpt(eng_bin: Path, ckpt_p: Path, ckpt_sha: str, ckpt_key: str) -> dict[str, Any]:
    """Run SLM-5 frozen Q8 hidden-state projection on `ckpt_p` -> 2,285 DER UNICODE_TABLE."""
    recs = der_uc.load_records(
        UC_NATIVE_DIR / "records.der", records_sha256=PINNED_UC8B["records_sha256"]
    )
    prov = embed_chunks.LexicalHashProvider(dim=512)
    rec_ids = []
    rec_texts = []
    for r in recs:
        cp = int(r["codePoint"])
        name = r.get("name") or f"U+{cp:04X}"
        rec_ids.append(f"U+{cp:04X}")
        rec_texts.append(
            f"U+{cp:04X} {chr(cp)} {name} general_category={r['generalCategory']} "
            f"idna={r['idna']['status']} uca_primary={int(r['uca']['primary'])} "
            f"confusable=U+{int(r['confusableClass']):04X}"
        )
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
    picked = [
        i for i, r in enumerate(recs)
        if r.get("name") and (0x0041 <= int(r["codePoint"]) <= 0x005A or 0x00C0 <= int(r["codePoint"]) <= 0x017F)
    ]
    picked = picked[:: max(1, len(picked) // 72)][:72]
    cal_idx, test_idx = picked[:48], picked[48:72]
    all_idx = cal_idx + test_idx
    p_texts = [
        f"Unicode character lookup U+{int(recs[i]['codePoint']):04X} ({chr(int(recs[i]['codePoint']))}) {recs[i].get('name', '')}: property"
        for i in all_idx
    ]
    t_texts = [f" {recs[i]['generalCategory']}" for i in all_idx]
    toks = tokenize_texts_exact(eng_bin, p_texts + t_texts, use_uc_v2=False)
    m = len(all_idx)
    wins = [
        {
            "prompt_ids": toks[i][0], "prompt_blens": toks[i][1], "prompt_nas": toks[i][2],
            "target_ids": toks[m + i][0], "target_blens": toks[m + i][1], "target_nas": toks[m + i][2],
        }
        for i in range(m)
    ]
    with tempfile.TemporaryDirectory(prefix="trk1_slm5b_") as td:
        hid_p = Path(td) / "hid.bin"
        eval_windows_on_ckpt_path(
            eng_bin, ckpt_p, ckpt_sha, None, wins, ckpt_key=ckpt_key, dump_hidden_path=hid_p, threads=2
        )
        n_w, d_in, h_all = load_dumped_hidden(hid_p)
    assert n_w == m and d_in == 192
    W = _solve_ridge_projection(h_all[:48], [unit_vecs[i] for i in cal_idx], lam=1.0)
    proj = FrozenQ8Projection.build(
        name=f"{ckpt_key}_to_unicode_table",
        weights_row_major=W,
        dim_in=d_in,
        dim_out=512,
        generation=PINNED_UC8B["generation_id"],
        group_size=64,
    )
    max_err = 0.0
    q15_ok = 0
    q15_tot = 0
    h1 = h5 = h10 = gc1 = der_ok = 0
    for k, rec_i in enumerate(test_idx):
        u_n, q_n = project_hidden_native(h_all[48 + k], proj)
        u_r, q_r = project_hidden_reference(h_all[48 + k], proj)
        for a, b in zip(u_n, u_r):
            max_err = max(max_err, abs(a - b))
        q15_tot += len(q_n)
        q15_ok += sum(1 for a, b in zip(q_n, q_r) if a == b)
        res = execute_authorized_lookup(
            LookupRequest(
                catalog_ids=tuple(rec_ids),
                catalog_manifest_digest=cat_dig,
                unicode_generation=PINNED_UC8B["generation_id"],
                unicode_image_sha256=PINNED_UC8B["image_sha256"],
                source_admission=None,
                live_registry_head=None,
                protected=False,
                spaces=(uc_space,),
                queries=(QuerySpec(uc_space.manifest.space_name, prov.name, prov.revision, 512, q_n),),
                top_k=10,
                want_text=False,
                projection=proj,
                expected_projection_digest=proj.digest,
                expected_projection_generation=PINNED_UC8B["generation_id"],
            )
        )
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
        rows = [r for r, _ in res.hits]
        if rows and rows[0] == rec_i:
            h1 += 1
        if rec_i in rows[:5]:
            h5 += 1
        if rec_i in rows[:10]:
            h10 += 1
        if rows and recs[rows[0]]["generalCategory"] == recs[rec_i]["generalCategory"]:
            gc1 += 1
    assert max_err <= 1e-12 and q15_ok == q15_tot and der_ok == 24
    return {
        "checkpoint": ckpt_key,
        "checkpoint_sha256": ckpt_sha,
        "projection_digest": proj.digest,
        "max_abs_fp64_err": max_err,
        "q15_bit_identical": f"{q15_ok}/{q15_tot}",
        "der_envelopes_verified": der_ok,
        "recall_at_1": round(h1 / 24.0, 4),
        "recall_at_5": round(h5 / 24.0, 4),
        "recall_at_10": round(h10 / 24.0, 4),
        "gc_top1_acc": round(gc1 / 24.0, 4),
    }


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser(description="Stage 2B: Track 1 retrieval-conditioned transfer study.")
    ap.add_argument(
        "--reuse-saved",
        action="store_true",
        help="Reuse already-trained checkpoints in checkpoints_rag_cont/ and evaluate via --mode eval-ckpt.",
    )
    args = ap.parse_args()

    t0 = time.perf_counter()
    verify_pinned_inputs()
    eng_bin, eng_sha = ensure_track1_engine_built(force=False, run_gradcheck=False)
    admitted_cps = load_der_latin_codepoints(
        UC_NATIVE_DIR / "records.der", PINNED_UC8B["records_sha256"]
    )
    RAG_CONT_CKPT_DIR.mkdir(parents=True, exist_ok=True)

    # Exact Stage 2A fact table (for strict disjointness verification & identical evaluation!)
    test_facts = [
        ("f01", "file", "BCIR-Arena-V7", "checksum mode", "CRC32C-Castagnoli", "SHA256-DER-Strict"),
        ("f02", "file", "BCIR-Arena-V7", "scratch alignment", "64-byte-line", "128-byte-page"),
        ("f03", "file", "UC-8b-Stream", "normalization profile", "NFC+LF-v17", "NFC+LF-v17-strict"),
        ("f04", "file", "SLM-2-Planner", "cost coupling scale", "Q8-256-unit", "Q8-512-thermal"),
        ("f05", "file", "SLM-3-Shard", "max shard rows", "65536-rows", "32768-rows"),
        ("f06", "file", "SLM-4-Envelope", "canonical format", "DER-X690-v1", "DER-X690-strict"),
        ("f07", "download", "RFC-BCIR-401", "diacritic token", "café-naïve", "résumé-façade"),
        ("f08", "download", "RFC-BCIR-402", "Polish city key", "Łódź-north", "Gdańsk-port"),
        ("f09", "download", "RFC-BCIR-403", "Greek slope pair", "α=2,β=3", "α=4,β=6"),
        ("f10", "download", "RFC-BCIR-404", "math bound law", "∀x∈ℝ", "∃y∉∅"),
        ("f11", "download", "RFC-BCIR-405", "Nordic unit key", "Ångström-A", "Øresund-B"),
        ("f12", "link", "Snap-Net-01", "active host tier", "Haswell-EP-2C", "Zen4-AVX512"),
        ("f13", "link", "Snap-Net-02", "fusion policy", "cascade-b8", "exact-sum-1024"),
        ("f14", "link", "Snap-Net-03", "KV budget cap", "5.26-MiB-4K", "40.00-MiB-4K"),
        ("f15", "link", "Snap-Net-04", "Spanish locale", "España-mañana", "São-Paulo-NFC"),
        ("f16", "link", "Snap-Net-05", "audit threshold", "zero-byte-leak", "strict-abstain"),
    ]
    fact_ents = {f[2] for f in test_facts}
    fact_vals = {f[4] for f in test_facts} | {f[5] for f in test_facts}

    with tempfile.TemporaryDirectory(prefix="trk1_stage2b_") as td:
        tmp = Path(td)
        rag_env = build_rag_dataset_and_catalog(tmp, admitted_cps)
        trace = execute_rag_retrieval_trace(rag_env)
        wins_by_tok = {
            "raw_v1": build_eval_windows_for_tokenizer(eng_bin, rag_env["queries"], trace, use_uc_v2=False),
            "uc_v2": build_eval_windows_for_tokenizer(eng_bin, rag_env["queries"], trace, use_uc_v2=True),
        }

        docs_h1 = [
            f"RECORD {ent} | {attr} = {v1}. Verified source ({kind}) entry for {ent} {attr}: {v1}."
            for _, kind, ent, attr, v1, _ in test_facts
        ]
        docs_h2 = [
            f"RECORD {ent} | {attr} = {v2}. Verified source ({kind}) entry for {ent} {attr}: {v2}."
            for _, kind, ent, attr, _, v2 in test_facts
        ]

        def build_fw(use_uc_v2: bool) -> dict[str, list[dict[str, Any]]]:
            m = len(test_facts)
            p_no = [f"RECORD {ent} | {attr} =" for _, _, ent, attr, _, _ in test_facts]
            p_h1 = [f"SRC: {docs_h1[i]}\nRECORD {test_facts[i][2]} | {test_facts[i][3]} =" for i in range(m)]
            p_h2 = [f"SRC: {docs_h2[i]}\nRECORD {test_facts[i][2]} | {test_facts[i][3]} =" for i in range(m)]
            t_v1 = [f" {v1}" for _, _, _, _, v1, _ in test_facts]
            t_v2 = [f" {v2}" for _, _, _, _, _, v2 in test_facts]
            toks = tokenize_texts_exact(eng_bin, p_no + p_h1 + p_h2 + t_v1 + t_v2, use_uc_v2=use_uc_v2)
            tn, th1, th2, tv1, tv2 = toks[0:m], toks[m : 2 * m], toks[2 * m : 3 * m], toks[3 * m : 4 * m], toks[4 * m : 5 * m]

            def pair(ps, ts):
                return [
                    {
                        "prompt_ids": ps[i][0], "prompt_blens": ps[i][1], "prompt_nas": ps[i][2],
                        "target_ids": ts[i][0], "target_blens": ts[i][1], "target_nas": ts[i][2],
                    }
                    for i in range(m)
                ]

            return {
                "no_v1": pair(tn, tv1), "no_v2": pair(tn, tv2),
                "h1_v1": pair(th1, tv1), "h1_v2": pair(th1, tv2),
                "h2_v1": pair(th2, tv1), "h2_v2": pair(th2, tv2),
            }

        fw_raw = build_fw(use_uc_v2=False)
        fw_uc = build_fw(use_uc_v2=True)

        print("[Stage 2B] Building strictly disjoint retrieval-conditioned continuation corpus...", flush=True)
        tr_text, tr_stats = build_disjoint_retrieval_train_corpus(rag_env["queries"], fact_ents, fact_vals)
        raw_shard = tmp / "rag_cont_raw.bin"
        uc_shard = tmp / "rag_cont_uc.bin"
        raw_meta = write_u16_shard_from_text(eng_bin, tr_text, raw_shard, use_uc_v2=False)
        uc_meta = write_u16_shard_from_text(eng_bin, tr_text, uc_shard, use_uc_v2=True)
        print(
            f"[Stage 2B] Disjoint shards built (zero test overlap verified): "
            f"raw={raw_meta['tokens']} toks ({raw_meta['bpt']} B/tok), "
            f"uc={uc_meta['tokens']} toks ({uc_meta['bpt']} B/tok)",
            flush=True,
        )

        cont_steps = 160
        cont_batch = 4
        cont_seq = 160
        cont_lr = 2.5e-3
        cont_wd = 0.05
        cont_seed = 101

        results_by_arm: dict[str, Any] = {}
        opt_b1_rag_path: Path | None = None
        opt_b1_rag_sha: str | None = None

        for ck in R1_CKPTS:
            base_ckpt_p, spec = verify_checkpoint_before_eval(ck)
            use_uc = spec["use_uc_v2"]
            lut_kind = spec["lut_kind"]
            out_ckpt_p = RAG_CONT_CKPT_DIR / f"{ck.lower().replace('-', '_')}_rag_s{cont_seed}.bcirckpt"

            val_args = [
                "--val-gen-bin", str(SHARD_DIR / ("uc_val_general.bin" if use_uc else "raw_val_general.bin")),
                "--val-tech-bin", str(SHARD_DIR / ("uc_val_tech.bin" if use_uc else "raw_val_tech.bin")),
                "--val-uc-bin", str(SHARD_DIR / ("uc_val_unicode_rich.bin" if use_uc else "raw_val_unicode_rich.bin")),
                "--val-dia-bin", str(SHARD_DIR / ("uc_val_diacritic.bin" if use_uc else "raw_val_diacritic.bin")),
                "--val-hom-bin", str(SHARD_DIR / ("uc_val_homoglyph.bin" if use_uc else "raw_val_homoglyph.bin")),
                "--bpt-gen", "3.2359" if use_uc else "3.1709",
                "--bpt-tech", "2.9122" if use_uc else "2.8498",
                "--bpt-uc", "3.1456" if use_uc else "3.0218",
                "--bpt-dia", "2.2752" if use_uc else "2.1869",
                "--bpt-hom", "2.1981" if use_uc else "2.1544",
                "--uc-image", str(UC_NATIVE_DIR / "unicode.bin"),
                "--uc-sha", PINNED_UC8B["image_sha256"],
            ]
            lut_args: list[str] = []
            if lut_kind == "true":
                lut_args = ["--uc-lut", str(SHARD_DIR / "uc_token_features.bin")]
            elif lut_kind == "shuffled":
                lut_args = [
                    "--uc-lut", str(SHARD_DIR / "uc_token_features_shuffled.bin"),
                    "--true-lut", str(SHARD_DIR / "uc_token_features.bin"),
                ]

            expected_meta = {
                "checkpoint_key": ck,
                "arm": spec["arm"],
                "tokenizer": "uc8b_scalar_bpe_v2" if use_uc else "raw_bpe_v1",
                "lut_kind": lut_kind,
                "base_checkpoint_sha256": spec["sha256"],
                "steps": cont_steps,
                "batch": cont_batch,
                "seq_len": cont_seq,
                "lr": cont_lr,
                "wd": cont_wd,
                "seed": cont_seed,
                "train_shard_sha256": uc_meta["sha256"] if use_uc else raw_meta["sha256"],
            }
            can_reuse = False
            rag_sha = ""
            if args.reuse_saved:
                can_reuse, reuse_info = verify_saved_continuation_ckpt(ck, out_ckpt_p, expected_meta)
                if can_reuse:
                    rag_sha = reuse_info
                elif out_ckpt_p.exists():
                    print(
                        f"[Stage 2B] Refusing cached {ck} ({reuse_info}); retraining from verified base checkpoint...",
                        flush=True,
                    )

            if can_reuse:
                print(
                    f"[Stage 2B] Verified saved continuation {ck} (SHA={rag_sha[:12]}) -> --mode eval-ckpt...",
                    flush=True,
                )
                ev_cmd = [
                    str(eng_bin), "--mode", "eval-ckpt",
                    "--load-ckpt", str(out_ckpt_p),
                    "--threads", "2",
                    *val_args, *lut_args,
                ]
                ev_json = json.loads(subprocess.check_output(ev_cmd, text=True))
                tr_summary = {
                    "steps": cont_steps,
                    "tokens": cont_steps * cont_batch * cont_seq,
                    "reused_saved_checkpoint": True,
                    "reused_checkpoint_verified": True,
                    "post_val_general_bpb": ev_json["val_general"]["bpb"],
                    "post_val_tech_bpb": ev_json["val_tech"]["bpb"],
                    "post_val_unicode_rich_bpb": ev_json["val_unicode_rich"]["bpb"],
                    "post_val_diacritic_bpb": ev_json["val_diacritic"]["bpb"],
                    "post_val_homoglyph_bpb": ev_json["val_homoglyph"]["bpb"],
                    "state_bytes_4k": ev_json["decode"]["state_bytes_4k"],
                }
            else:
                cmd = [
                    str(eng_bin),
                    "--mode", "lm",
                    "--load-ckpt", str(base_ckpt_p),
                    "--save-ckpt", str(out_ckpt_p),
                    "--arm", spec["arm"],
                    "--batch", str(cont_batch),
                    "--seq-len", str(cont_seq),
                    "--steps", str(cont_steps),
                    "--lr", str(cont_lr),
                    "--wd", str(cont_wd),
                    "--seed", str(cont_seed),
                    "--threads", "2",
                    "--curve-points", "4",
                    "--train-bin", str(uc_shard if use_uc else raw_shard),
                    *val_args, *lut_args,
                ]
                print(f"[Stage 2B] Continuing {ck} (+{cont_steps} steps = {cont_steps*cont_batch*cont_seq} toks)...", flush=True)
                tr_json = json.loads(subprocess.check_output(cmd, text=True))
                rag_sha = sha256_file(out_ckpt_p)
                assert rag_sha != spec["sha256"], f"Post-continuation checkpoint {ck} unchanged from base!"
                out_ckpt_p.with_suffix(".meta.json").write_text(
                    json.dumps({**expected_meta, "post_cont_checkpoint_sha256": rag_sha}, indent=2) + "\n",
                    encoding="utf-8",
                )
                tr_summary = {
                    "steps": tr_json["steps"],
                    "tokens": tr_json["tokens"],
                    "reused_saved_checkpoint": False,
                    "train_wall_s": tr_json["train_wall_s"],
                    "train_tok_s": tr_json["train_tok_s"],
                    "train_rss_mib": tr_json["health"]["train_rss_mib"],
                    "nan_inf": tr_json["health"]["nan_inf"],
                    "post_val_general_bpb": tr_json["val_general"]["bpb"],
                    "post_val_tech_bpb": tr_json["val_tech"]["bpb"],
                    "post_val_unicode_rich_bpb": tr_json["val_unicode_rich"]["bpb"],
                    "post_val_diacritic_bpb": tr_json["val_diacritic"]["bpb"],
                    "post_val_homoglyph_bpb": tr_json["val_homoglyph"]["bpb"],
                    "state_bytes_4k": tr_json["health"]["state_bytes_4k"],
                }

            if ck == "R1-OPT-B1":
                opt_b1_rag_path = out_ckpt_p
                opt_b1_rag_sha = rag_sha

            wset = wins_by_tok["uc_v2" if use_uc else "raw_v1"]
            rag_conds = {}
            for cond in ("no_lookup", "exact_lookup", "shuffled_lookup"):
                ev = eval_windows_on_ckpt_path(
                    eng_bin, out_ckpt_p, rag_sha, lut_kind, wset[cond], ckpt_key=f"{ck}-RAG", threads=2
                )
                rag_conds[cond] = {k: v for k, v in ev.items() if k != "windows"}

            fw = fw_uc if use_uc else fw_raw
            fact_ev = eval_facts_on_ckpt(eng_bin, out_ckpt_p, rag_sha, lut_kind, fw, len(test_facts), f"{ck}-RAG")

            no_b = rag_conds["no_lookup"]["exact_bpb"]
            sh_b = rag_conds["shuffled_lookup"]["exact_bpb"]
            ex_b = rag_conds["exact_lookup"]["exact_bpb"]

            results_by_arm[ck] = {
                "base_checkpoint_sha256": spec["sha256"],
                "post_cont_checkpoint_sha256": rag_sha,
                "arm": spec["arm"],
                "tokenizer": "uc8b_scalar_bpe_v2" if use_uc else "raw_bpe_v1",
                "lut_kind": lut_kind,
                "continuation_train": tr_summary,
                "rag_48q": {
                    "conditions": rag_conds,
                    "deltas": {
                        "exact_vs_no_lookup_bpb": round(ex_b - no_b, 4),
                        "exact_vs_shuffled_bpb": round(ex_b - sh_b, 4),
                        "shuffled_vs_no_lookup_bpb": round(sh_b - no_b, 4),
                        "exact_vs_no_lookup_top1_pp": round(
                            rag_conds["exact_lookup"]["top1_pct"] - rag_conds["no_lookup"]["top1_pct"], 2
                        ),
                        "exact_vs_shuffled_top1_pp": round(
                            rag_conds["exact_lookup"]["top1_pct"] - rag_conds["shuffled_lookup"]["top1_pct"], 2
                        ),
                        "exact_vs_shuffled_top5_pp": round(
                            rag_conds["exact_lookup"]["top5_pct"] - rag_conds["shuffled_lookup"]["top5_pct"], 2
                        ),
                        "ascii_exact_vs_shuffled_bpb": round(
                            rag_conds["exact_lookup"]["ascii"]["exact_bpb"] - rag_conds["shuffled_lookup"]["ascii"]["exact_bpb"], 4
                        ),
                        "non_ascii_exact_vs_shuffled_bpb": round(
                            rag_conds["exact_lookup"]["non_ascii"]["exact_bpb"] - rag_conds["shuffled_lookup"]["non_ascii"]["exact_bpb"], 4
                        ),
                        "ascii_exact_vs_shuffled_top1_pp": round(
                            rag_conds["exact_lookup"]["ascii"]["top1_pct"] - rag_conds["shuffled_lookup"]["ascii"]["top1_pct"], 2
                        ),
                        "non_ascii_exact_vs_shuffled_top1_pp": round(
                            rag_conds["exact_lookup"]["non_ascii"]["top1_pct"] - rag_conds["shuffled_lookup"]["non_ascii"]["top1_pct"], 2
                        ),
                    },
                },
                "fact_update_16q_fixed_weights": fact_ev,
            }
            print(
                f"  [{ck}-RAG] RAG no={no_b:.3f} | shuf={sh_b:.3f} | exact={ex_b:.3f} BPB "
                f"(Δ vs shuf={ex_b - sh_b:+.3f}, top1: {rag_conds['shuffled_lookup']['top1_pct']:.1f}% -> "
                f"{rag_conds['exact_lookup']['top1_pct']:.1f}% | "
                f"non-ASCII: {rag_conds['shuffled_lookup']['non_ascii']['exact_bpb']:.3f} -> "
                f"{rag_conds['exact_lookup']['non_ascii']['exact_bpb']:.3f}) | "
                f"Facts raw_flip={fact_ev['raw_fixed_weight_flip_count']}/16 "
                f"cal_flip={fact_ev['calibrated_fixed_weight_flip_count']}/16 "
                f"(copy_shift={fact_ev['mean_signed_copy_shift_bpb']:+.3f} BPB, "
                f"H1 top1={fact_ev['h1_v1_top1_pct']:.1f}%, H2 top1={fact_ev['h2_v2_top1_pct']:.1f}%)",
                flush=True,
            )

        # Verify identical query-group UTF-8 byte denominators across all 6 R1 arms (raw_v1 & uc_v2)
        arm_keys = list(results_by_arm.keys())
        ref_2b = results_by_arm[arm_keys[0]]["rag_48q"]["conditions"]["exact_lookup"]
        for ck in arm_keys:
            for cond in ("no_lookup", "exact_lookup", "shuffled_lookup"):
                c_ev = results_by_arm[ck]["rag_48q"]["conditions"][cond]
                assert c_ev["exact_bytes"] == ref_2b["exact_bytes"], f"Stage 2B total byte mismatch on {ck}/{cond}"
                assert c_ev["ascii"]["exact_bytes"] == ref_2b["ascii"]["exact_bytes"], f"Stage 2B ASCII byte mismatch on {ck}/{cond}"
                assert c_ev["non_ascii"]["exact_bytes"] == ref_2b["non_ascii"]["exact_bytes"], f"Stage 2B non-ASCII byte mismatch on {ck}/{cond}"

        assert opt_b1_rag_path is not None and opt_b1_rag_sha is not None
        print("[Stage 2B] Running SLM-5 frozen Q8 projection on post-continuation R1-OPT-B1-RAG...", flush=True)
        slm5_post = eval_slm5_on_ckpt(eng_bin, opt_b1_rag_path, opt_b1_rag_sha, "R1-OPT-B1-RAG")
        print(
            f"  [SLM-5 R1-OPT-B1-RAG] max_err={slm5_post['max_abs_fp64_err']:.2e}, "
            f"R@1={slm5_post['recall_at_1']*100:.1f}%, R@5={slm5_post['recall_at_5']*100:.1f}%, "
            f"GC-Top1={slm5_post['gc_top1_acc']*100:.1f}%",
            flush=True,
        )

    out = {
        "stage": "stage2b_track1_retrieval_transfer",
        "engine_sha256": eng_sha,
        "uc8b_generation": PINNED_UC8B["generation_id"],
        "uc8b_image_sha256": PINNED_UC8B["image_sha256"],
        "uc8b_records_sha256": PINNED_UC8B["records_sha256"],
        "continuation_config": {
            "steps": cont_steps,
            "batch": cont_batch,
            "seq_len": cont_seq,
            "tokens_per_arm": cont_steps * cont_batch * cont_seq,
            "lr": cont_lr,
            "wd": cont_wd,
            "seed": cont_seed,
            "prealign_applied": False,
            "slm1_control_tokens_applied": False,
            "corpus_stats": tr_stats,
            "raw_shard": raw_meta,
            "uc_shard": uc_meta,
        },
        "arms": results_by_arm,
        "slm5_post_cont_opt_b1": slm5_post,
        "wall_s": round(time.perf_counter() - t0, 3),
    }

    RES_DIR.mkdir(parents=True, exist_ok=True)
    out_p = RES_DIR / "stage2b_track1_retrieval_transfer.json"
    out_p.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(f"[Stage 2B] DONE in {out['wall_s']}s -> {out_p}", flush=True)


if __name__ == "__main__":
    main()
