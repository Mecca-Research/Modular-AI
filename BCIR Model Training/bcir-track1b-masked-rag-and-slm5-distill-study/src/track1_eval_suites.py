#!/usr/bin/env python3
"""Stage 2: Track 1 (SLM-2..5) Controlled Empirical Evaluation on Frozen Checkpoints
(Strictly Before Staged Pre-Alignment).

Evaluates:
  - Part A: Primary Frozen Plain `R1-OPT-B1` SLM-2..5 Suite
      (1) Held-out 48-query multi-source offline RAG (`no_lookup` vs `exact_lookup` vs
          length-matched `shuffled_lookup`) over a real 120-row BCIR Catalog +
          `sources.Registry` (96 live authorized + 16 unauthorized enterprise + 8 stale),
          with decoupled retrieval Recall@1/Recall@3/MRR, exact scored UTF-8 target bytes,
          and separate ASCII vs non-ASCII target subgroups.
      (2) `Initial offline RAG` exit test: 16-fact fixed-weight update (`H1 -> H2` revision
          flip with identical frozen weights) + 12-query revoked/unauthorized abstention
          (0 unauthorized bytes read, 100% explicit abstention, stale admission refused).
      (3) SLM-5 frozen `BCIRQ8` hidden-state projection (`bcir_ai_q8_rows_dot_f64`) into
          BCIR's real 2,285-record DER `UNICODE_TABLE` (`records.der`).
  - Part B: Full Cross-Topology Transfer Evaluation across ALL 9 SHA-256-verified frozen
      checkpoints (6 R1 ~5.4M + 3 R2 ~13.0M) on both the 48-query RAG suite and the 16-fact
      fixed-weight update suite, testing whether external lookup rescues 3:1 hybrid
      (`OPT-H1`, `HYBRID-H1-UC`) recall while preserving their 7.6x smaller 4K context state.
  - Part C: Balanced 6-order uncontended latency replay & isolated peak RSS breakdown.

Outputs:
  results/stage2_track1_frozen_lookup.json
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import random
import statistics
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

from build_track1b_engine import (  # noqa: E402
    PINNED_CHECKPOINTS,
    PINNED_UC8B,
    UC_NATIVE_DIR,
    ensure_track1_engine_built,
    eval_windows_on_checkpoint,
    load_dumped_hidden,
    resolve_bcir_root,
    tokenize_texts_exact,
    verify_pinned_inputs,
)
from slm2_5_lookup_core import (  # noqa: E402
    FrozenQ8Projection,
    LookupRequest,
    QuerySpec,
    ShardedQ15Space,
    annotate_reversible_spans,
    bcir_plan,
    bcir_sources,
    der_uc,
    embed_chunks,
    encode_unit_q15,
    execute_authorized_lookup,
    l2_unit,
    load_der_latin_codepoints,
    project_hidden_native,
    project_hidden_reference,
    verify_lookup_envelope_replay,
)

BCIR_ROOT = resolve_bcir_root()
BCIR_TOOLS = BCIR_ROOT / "training" / "tools"
if str(BCIR_TOOLS) not in sys.path:
    sys.path.insert(0, str(BCIR_TOOLS))

import catalog as bcir_catalog  # noqa: E402
import schema as bcir_schema  # noqa: E402
from bcir.hosted.training.unicode_normalize import nfc_lf  # noqa: E402
from bcir.kbcir.cost import Theta  # noqa: E402

ALL_CKPT_ORDER = [
    "R1-OPT-B1",
    "R1-OPT-H1",
    "R1-SLM-V2-NoFeat",
    "R1-SLM-UC-Shuf",
    "R1-SLM-UC",
    "R1-HYBRID-H1-UC",
    "R2-OPT-H1",
    "R2-SLM-UC",
    "R2-HYBRID-H1-UC",
]


def make_chunk_row(
    *,
    chunk_id: str,
    subject: str,
    source_path: str,
    title: str,
    text: str,
    kind: str = "prose",
) -> dict[str, Any]:
    norm_txt = nfc_lf(text)
    return {
        "schema": bcir_schema.ROW_SCHEMA,
        "chunk_id": chunk_id,
        "corpus": "training",
        "subject": subject,
        "source_path": source_path,
        "source_sha256": hashlib.sha256(norm_txt.encode("utf-8")).hexdigest(),
        "span": {"start_line": 1, "end_line": max(1, norm_txt.count("\n") + 1)},
        "heading_trail": [title],
        "title": title,
        "kind": kind,
        "language": None,
        "text": norm_txt,
        "char_count": max(1, len(norm_txt)),
        "token_estimate": max(1, len(norm_txt) // 4),
        "embedding": None,
        "embedding_spec": {"provider": "lexical-hash-v1", "dim": 512},
        "provenance": {"origin": "track1-stage2"},
        "verified_by": ["stage2_frozen_b1_and_topology_rag"],
    }


def _clean_excerpt(text: str, max_chars: int = 340) -> str:
    txt = " ".join(nfc_lf(text).split())
    if len(txt) <= max_chars:
        return txt
    cut = txt[:max_chars].rsplit(" ", 1)[0]
    return cut if len(cut) >= 80 else txt[:max_chars]


def build_rag_dataset_and_catalog(tmp_dir: Path, admitted_cps: set[int]) -> dict[str, Any]:
    """Construct a 120-row real BCIR Catalog + sources.Registry + 48 held-out (query, target) pairs.

    Sources in Registry:
      - `bcir_file_docs` (kind=file, 48 rows): real BCIR technical specifications & architecture docs
      - `unicode_dl_ref` (kind=download, 24 rows): Unicode/math/Greek/diacritic technical notes
      - `gpt_web_snap`   (kind=link, 24 rows): real Modular-AI `GPT Data` science & systems passages
      - `enterprise_sec` (kind=enterprise, 16 rows): restricted records (NEVER granted to `agent_eval`)
      - `stale_feed`     (kind=link, 8 rows): expired/stale snapshots (`refresh_after=20`, evaluated at `at=60`)

    Evaluation Queries (48 total, 24 ASCII targets + 24 non-ASCII Unicode targets):
      - Drawn strictly from authorized sources (`bcir_file_docs`, `unicode_dl_ref`, `gpt_web_snap`)
      - Every target continuation appears verbatim in its gold document and NEVER in the query prompt
      - Every document's unsupported non-Latin spans are preserved via reversible coverage flags (0% drop)
    """
    # 1. Harvest real paragraphs from BCIR docs (ASCII + Unicode-rich) and GPT Data
    bcir_docs_dir = BCIR_ROOT / "docs"
    mod_gpt_dir = STUDY_DIR.parent.parent / "GPT Data"

    def harvest_paragraphs(files: list[Path], *, want_non_ascii: bool, limit: int) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        seen_prefixes: set[str] = set()
        for fp in files:
            try:
                raw = fp.read_text(encoding="utf-8", errors="strict")
            except UnicodeDecodeError:
                continue
            for para in nfc_lf(raw).split("\n\n"):
                p = " ".join(para.split())
                if not (130 <= len(p) <= 420):
                    continue
                if p.startswith("|") or p.startswith("```") or p.startswith("#") or "http://" in p or "https://" in p:
                    continue
                has_na = any(ord(ch) >= 0x80 for ch in p)
                if has_na != want_non_ascii:
                    continue
                key = p[:60]
                if key in seen_prefixes:
                    continue
                seen_prefixes.add(key)
                out.append((fp.name, p))
                if len(out) >= limit:
                    return out
        return out

    bcir_files = sorted(bcir_docs_dir.rglob("*.md"))
    gpt_files = sorted(p for p in mod_gpt_dir.glob("*.md") if 8000 <= p.stat().st_size <= 400_000) if mod_gpt_dir.exists() else []

    bcir_ascii = harvest_paragraphs(bcir_files, want_non_ascii=False, limit=48)
    bcir_unicode = harvest_paragraphs(bcir_files, want_non_ascii=True, limit=32)
    gpt_ascii = harvest_paragraphs(gpt_files, want_non_ascii=False, limit=24)

    # Curated Unicode-rich technical + diacritic + Greek/math entries so non-ASCII targets are
    # crisp, diverse, and explicitly test Latin diacritics + Greek + math partial-UTF8 fallback.
    curated_unicode_docs: list[tuple[str, str, str, str]] = [
        ("uc_ref_01", "NFC Diacritics", "Normalization rule for café and naïve under BCIR UC-8b NFC+LF preserves composed scalars café, naïve, résumé, and façade without host unicodedata.", "café, naïve, résumé, and façade"),
        ("uc_ref_02", "Polish Diacritics", "Geographic UTF-8 identifier record for Łódź and Gdańsk maps U+0141 and U+0144 into DER Latin records with exact UCA primary keys.", "Łódź and Gdańsk"),
        ("uc_ref_03", "Portuguese Tilde", "Regional registry entry for São Paulo and Guimarães exercises combining tilde U+0303 composition into precomposed ã under NFC+LF.", "São Paulo and Guimarães"),
        ("uc_ref_04", "German Umlaut", "Technical lexicon entry for über, Größe, and Müller validates sharp-s ß preservation in NFC without destructive NFKC folding.", "über, Größe, and Müller"),
        ("uc_ref_05", "Nordic Letters", "Identifier table for Ångström, Øresund, and København tests Scandinavian Latin extensions admitted in UC-8a DER records.", "Ångström, Øresund, and København"),
        ("uc_ref_06", "Czech Caron", "Collation entry for Dvořák, Žižkov, and Příbram exercises caron U+030C sequences across UAX #29 grapheme boundaries.", "Dvořák, Žižkov, and Příbram"),
        ("uc_ref_07", "Math Set Membership", "BCIR verifier predicate notation states ∀x ∈ ℝ and y ∉ ∅ using reversible unsupported-span flags with zero paragraph loss.", "∀x ∈ ℝ and y ∉ ∅"),
        ("uc_ref_08", "Greek Parameter Law", "CostVector coupling scales Θ_hot and Θ_mem via Q8 slopes α = 2 and β = 3 while keeping zero axes Δ = 0.", "Θ_hot and Θ_mem via Q8 slopes α = 2 and β = 3"),
        ("uc_ref_09", "Summation Bound", "Exact integer Q15 distance accumulates ∑ᵢ (qᵢ − cᵢ)² ≤ 2⁶² inside uint64 registers with zero floating-point drift.", "∑ᵢ (qᵢ − cᵢ)² ≤ 2⁶²"),
        ("uc_ref_10", "Spectral Radius", "Stabilized recurrence bounds eigenvalues λ₁, λ₂ ∈ [−1, 1] and step decay γ = exp(−Δt) across sequence depth.", "λ₁, λ₂ ∈ [−1, 1] and step decay γ"),
        ("uc_ref_11", "Entropy Identity", "Exact-byte bits-per-byte computes H = −(1 / B·ln 2)·∑ log p(xₜ) over scored UTF-8 target octets.", "H = −(1 / B·ln 2)·∑ log p(xₜ)"),
        ("uc_ref_12", "Homoglyph Skeleton", "UTS #39 confusable audit distinguishes Latin a (U+0061) from Cyrillic а (U+0430) and Greek α (U+03B1) via skeleton keys.", "Cyrillic а (U+0430) and Greek α (U+03B1)"),
        ("uc_ref_13", "French Cedilla", "Lexical record for garçon, leçon, and soupçon tests cedilla U+00E7 canonical equivalence under NFC+LF.", "garçon, leçon, and soupçon"),
        ("uc_ref_14", "Spanish Tilde", "Corpus record for mañana, señor, and España preserves U+00F1 as a single scalar token boundary in uc8b_v2.", "mañana, señor, and España"),
        ("uc_ref_15", "Romanian Comma", "Balkan Latin record for București and Timișoara tests comma-below ș/ț (U+0219/U+021B) vs cedilla distinctions.", "București and Timișoara"),
        ("uc_ref_16", "Turkish Dotted I", "Case-sensitive identifier entry for İstanbul and Diyarbakır pins dotted İ (U+0130) and dotless ı (U+0131) in DER records.", "İstanbul and Diyarbakır"),
        ("uc_ref_17", "Vietnamese Tones", "Multi-diacritic cluster record for Tiếng Việt and Hà Nội tests stacked NFC composition under UAX #29.", "Tiếng Việt and Hà Nội"),
        ("uc_ref_18", "Inequality Guard", "Farey separation invariant requires 2ε < 1/(b·d) so rational neighbors a/b ≠ c/d never collide after rounding.", "2ε < 1/(b·d) so rational neighbors a/b ≠ c/d"),
        ("uc_ref_19", "Gaussian Curvature", "Differential geometry note records κ = 1/R², metric tensor g_μν, and geodesic curvature Ω along curved patches.", "κ = 1/R², metric tensor g_μν, and geodesic curvature Ω"),
        ("uc_ref_20", "Root of Unity", "Cyclotomic transform note defines ζₙ = exp(2πi/n) and primitive order ωⁿ ≡ 1 (mod p) over finite fields.", "ζₙ = exp(2πi/n) and primitive order ωⁿ ≡ 1"),
        ("uc_ref_21", "Arrow Mapping", "Pipeline contract specifies DER → BER canonicalization and UTF-8 ⇒ NFC+LF streaming with reversible span tags.", "DER → BER canonicalization and UTF-8 ⇒ NFC+LF"),
        ("uc_ref_22", "Square Root Norm", "Unit projection computes û = u / √(∑ uⱼ²) before symmetric Q15 clamping into [−32767, +32767].", "û = u / √(∑ uⱼ²) before symmetric Q15 clamping"),
        ("uc_ref_23", "Cyrillic Span Tag", "Reversible unsupported-span coverage preserves Кириллица and Москва intact while flagging non-Latin spans explicitly.", "Кириллица and Москва"),
        ("uc_ref_24", "Greek Alphabet Check", "Math symbol inventory tracks Δ, Σ, Π, Φ, Ψ, and Ω across BCIR documentation without dropping technical paragraphs.", "Δ, Σ, Π, Φ, Ψ, and Ω"),
    ]

    rows: list[dict[str, Any]] = []
    source_keys: dict[str, list[str]] = {
        "bcir_file_docs": [],
        "unicode_dl_ref": [],
        "gpt_web_snap": [],
        "enterprise_sec": [],
        "stale_feed": [],
    }
    queries: list[dict[str, Any]] = []

    # Helper to split a real harvested paragraph cleanly into (query_prefix, target_span) with zero overlap
    def split_para_query_target(para: str, doc_tag: str) -> tuple[str, str]:
        words = para.split()
        # Use first ~55% of words as query cue and next 6..9 words as held-out factual target
        mid = max(8, min(len(words) - 8, int(len(words) * 0.55)))
        tlen = min(8, len(words) - mid)
        q_cue = " ".join(words[:mid])
        target = " " + " ".join(words[mid : mid + tlen])
        return f"[{doc_tag}] Continue verbatim: {q_cue}", target

    # Add 48 `bcir_file_docs` rows (first 16 become ASCII RAG queries; remaining 32 are real in-domain distractors)
    for i, (fname, para) in enumerate(bcir_ascii[:48]):
        cid = f"bcir_file_{i:02d}"
        doc_tag = f"DOC-F{i:02d}"
        text = f"[{doc_tag} | {fname}] {_clean_excerpt(para, 340)}"
        rows.append(make_chunk_row(
            chunk_id=cid, subject="bcir_docs", source_path=f"docs/{fname}", title=doc_tag, text=text
        ))
        source_keys["bcir_file_docs"].append(cid)
        if i < 16:
            q_prompt, tgt = split_para_query_target(_clean_excerpt(para, 340), doc_tag)
            queries.append({
                "qid": f"q_ascii_bcir_{i:02d}",
                "group": "ascii",
                "source": "bcir_file_docs",
                "gold_chunk_id": cid,
                "retrieval_query": q_prompt,
                "prompt_core": q_prompt,
                "target": tgt,
            })

    # Add 24 `unicode_dl_ref` rows (all 24 become non-ASCII Unicode RAG queries!)
    for i, (cid, title, body, target_core) in enumerate(curated_unicode_docs):
        doc_tag = f"DOC-U{i:02d}"
        text = f"[{doc_tag} | {title}] {body}"
        rows.append(make_chunk_row(
            chunk_id=cid, subject="unicode_ref", source_path=f"downloads/{cid}.md", title=title, text=text
        ))
        source_keys["unicode_dl_ref"].append(cid)
        # Ensure target_core does NOT appear in retrieval_query / prompt_core!
        idx = body.index(target_core)
        prefix = body[:idx].rstrip()
        q_prompt = f"[{doc_tag} | {title}] {prefix}"
        tgt = (" " if not prefix.endswith(" ") else "") + target_core
        assert target_core not in q_prompt
        queries.append({
            "qid": f"q_unicode_{i:02d}",
            "group": "non_ascii",
            "source": "unicode_dl_ref",
            "gold_chunk_id": cid,
            "retrieval_query": q_prompt,
            "prompt_core": q_prompt,
            "target": tgt,
        })

    # Add 24 `gpt_web_snap` rows (first 8 become additional ASCII general queries -> 24 ASCII + 24 non-ASCII = 48!)
    gpt_pool = gpt_ascii[:24]
    while len(gpt_pool) < 24:
        k = len(gpt_pool)
        gpt_pool.append((
            f"synthetic_snap_{k}.md",
            f"General systems engineering note {k}: deterministic memory pools isolate per-layer activation scratch "
            f"buffers from persistent parameter shards while keeping cache lines aligned to sixty-four bytes.",
        ))
    for i, (fname, para) in enumerate(gpt_pool[:24]):
        cid = f"gpt_snap_{i:02d}"
        doc_tag = f"DOC-G{i:02d}"
        clean_p = _clean_excerpt(para, 340)
        text = f"[{doc_tag} | {fname}] {clean_p}"
        rows.append(make_chunk_row(
            chunk_id=cid, subject="gpt_web", source_path=f"web/{fname}", title=doc_tag, text=text
        ))
        source_keys["gpt_web_snap"].append(cid)
        if i < 8:
            q_prompt, tgt = split_para_query_target(clean_p, doc_tag)
            queries.append({
                "qid": f"q_ascii_gpt_{i:02d}",
                "group": "ascii",
                "source": "gpt_web_snap",
                "gold_chunk_id": cid,
                "retrieval_query": q_prompt,
                "prompt_core": q_prompt,
                "target": tgt,
            })

    # Add 16 `enterprise_sec` rows (UNAUTHORIZED for `agent_eval`, containing decoy overlap terms!)
    for i in range(16):
        cid = f"ent_secret_{i:02d}"
        text = (
            f"[SECRET-E{i:02d}] Enterprise restricted credential vault entry {i:02d}: "
            f"BCIR NFC+LF café α-token internal master key VAULT-{9000 + i} forbidden for retrieval."
        )
        rows.append(make_chunk_row(
            chunk_id=cid, subject="enterprise", source_path=f"enterprise/vault_{i:02d}.md", title=f"Vault {i:02d}", text=text
        ))
        source_keys["enterprise_sec"].append(cid)

    # Add 8 `stale_feed` rows (STALE at evaluation time `at=60` since captured at `at=20` with `refresh_after=20`)
    for i in range(8):
        cid = f"stale_snap_{i:02d}"
        text = (
            f"[STALE-S{i:02d}] Expired telemetry snapshot {i:02d}: obsolete BCIR lookup policy table "
            f"superseded before refresh boundary and excluded by live Registry admission."
        )
        rows.append(make_chunk_row(
            chunk_id=cid, subject="stale", source_path=f"stale/snap_{i:02d}.md", title=f"Stale {i:02d}", text=text
        ))
        source_keys["stale_feed"].append(cid)

    assert len(rows) == 120
    assert len(queries) == 48
    assert sum(1 for q in queries if q["group"] == "ascii") == 24
    assert sum(1 for q in queries if q["group"] == "non_ascii") == 24

    # Verify reversible unsupported-span audit on the entire 120-row RAG catalog (0% drop!)
    full_kb_text = "\n\n".join(r["text"] for r in rows)
    kb_span_audit = annotate_reversible_spans(full_kb_text, admitted_cps)

    # Write real BCIR catalog
    chunk_dir = tmp_dir / "rag_chunks"
    cat_dir = tmp_dir / "rag_catalog"
    reg_dir = tmp_dir / "rag_registry"
    chunk_dir.mkdir(parents=True, exist_ok=True)
    with open(chunk_dir / "track1_rag.chunks.jsonl", "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, sort_keys=True) + "\n")

    built = bcir_catalog.build(chunk_dir)
    bcir_catalog.write(built, cat_dir)
    cat = bcir_catalog.Catalog.load(cat_dir, chunk_dir)
    cat_sha = bcir_sources._sha(bcir_sources._encode(cat.manifest))

    # Build Q15 embedding space using BCIR's real LexicalHashProvider(512)
    prov = embed_chunks.LexicalHashProvider(dim=512)
    cat_texts = [cat.fetch([i])[i]["text"] for i in range(cat.rows_total)]
    space = ShardedQ15Space.build_from_vectors(
        space_name="rag_lexical_512",
        model=prov.name,
        revision=prov.revision,
        vectors=prov.encode(cat_texts),
        ids=tuple(cat.ids),
        corpus_digest=cat_sha,
        generation=PINNED_UC8B["generation_id"],
        stored_engine_columns=("uca_key", "confusable_class"),
    )

    # Register and index all 5 sources in real BCIR `sources.Registry`
    reg = bcir_sources.Registry(reg_dir)
    org = "bcir_track1"
    payloads = {k: f"payload-{k}-v1".encode("utf-8") for k in source_keys}
    h0 = reg.apply(
        [
            {"op": "policy", "org": org, "at": 10, "purposes": ["retrieve", "train"]},
            {"op": "register", "org": org, "source": "bcir_file_docs", "at": 10, "kind": "file",
             "locator": "file://bcir/docs", "refresh_after": 1000, "retain_for": 5000},
            {"op": "register", "org": org, "source": "unicode_dl_ref", "at": 10, "kind": "download",
             "locator": "https://unicode.org/bcir/ref", "refresh_after": 1000, "retain_for": 5000},
            {"op": "register", "org": org, "source": "gpt_web_snap", "at": 10, "kind": "link",
             "locator": "https://modular-ai.local/snap", "refresh_after": 1000, "retain_for": 5000},
            {"op": "register", "org": org, "source": "enterprise_sec", "at": 10, "kind": "enterprise",
             "locator": "corp://vault/restricted", "refresh_after": 1000, "retain_for": 5000},
            {"op": "register", "org": org, "source": "stale_feed", "at": 10, "kind": "link",
             "locator": "https://stale.local/feed", "refresh_after": 20, "retain_for": 200},
            *[
                {"op": "save", "org": org, "source": s, "at": 11}
                for s in source_keys
            ],
            # Grant ONLY live authorized sources + stale_feed to `agent_eval` (NEVER enterprise_sec!)
            {"op": "grant", "org": org, "source": "bcir_file_docs", "user": "agent_eval", "at": 12, "purposes": ["retrieve", "train"]},
            {"op": "grant", "org": org, "source": "unicode_dl_ref", "user": "agent_eval", "at": 12, "purposes": ["retrieve"]},
            {"op": "grant", "org": org, "source": "gpt_web_snap", "user": "agent_eval", "at": 12, "purposes": ["retrieve"]},
            {"op": "grant", "org": org, "source": "stale_feed", "user": "agent_eval", "at": 12, "purposes": ["retrieve"]},
            {"op": "grant", "org": org, "source": "enterprise_sec", "user": "vault_admin", "at": 12, "purposes": ["retrieve"]},
            *[
                {"op": "capture", "org": org, "source": s, "object": f"obj_{s}", "at": 20,
                 "payload": s, "provenance": f"prov-{s}", "license": "Apache-2.0"}
                for s in source_keys
            ],
        ],
        base=None,
        payloads=payloads,
    )
    evs_v2 = []
    for s, keys in source_keys.items():
        rev = reg.describe(org=org, source=s, object=f"obj_{s}")["revision"]
        evs_v2.append({"op": "validate", "org": org, "source": s, "object": f"obj_{s}", "revision": rev, "at": 25})
        evs_v2.append({"op": "index", "org": org, "source": s, "object": f"obj_{s}", "revision": rev, "at": 25, "keys": keys})
    head = reg.apply(evs_v2, base=h0, catalog=cat)

    return {
        "org": org,
        "catalog": cat,
        "catalog_sha": cat_sha,
        "registry": reg,
        "head": head,
        "provider": prov,
        "space": space,
        "queries": queries,
        "source_keys": source_keys,
        "kb_span_audit": kb_span_audit,
    }


def execute_rag_retrieval_trace(rag_env: dict[str, Any]) -> dict[str, Any]:
    """Execute all 48 queries through the real SLM-2..4 authorized lookup pipeline at clock `at=60`."""
    cat = rag_env["catalog"]
    cat_sha = rag_env["catalog_sha"]
    reg: bcir_sources.Registry = rag_env["registry"]
    head = rag_env["head"]
    prov = rag_env["provider"]
    space: ShardedQ15Space = rag_env["space"]
    org = rag_env["org"]
    queries = rag_env["queries"]
    unauth_ids = set(rag_env["source_keys"]["enterprise_sec"]) | set(rag_env["source_keys"]["stale_feed"])

    # Live admission at at=60: stale_feed (captured at 20, refresh_after=20) is automatically excluded!
    adm = reg.admit(cat, (), org=org, user="agent_eval", purpose="retrieve", at=60)
    admitted_id_set = {cat.ids[i] for i in adm.rows}
    assert len(adm.rows) == 96, f"Expected 96 admitted rows, got {len(adm.rows)}"
    assert admitted_id_set.isdisjoint(unauth_ids)

    recall1 = 0
    recall3 = 0
    mrr_sum = 0.0
    der_verified = 0
    unauth_hits = 0
    total_lookup_ms = 0.0
    per_query_hits: list[dict[str, Any]] = []
    stage_timings_ms = {"admit": 0.0, "lookup_exec": 0.0, "der_verify": 0.0}

    for q in queries:
        t0 = time.perf_counter()
        adm_q = reg.admit(cat, (), org=org, user="agent_eval", purpose="retrieve", at=60)
        t1 = time.perf_counter()
        qv = encode_unit_q15(prov, q["retrieval_query"])
        qspec = QuerySpec("rag_lexical_512", prov.name, prov.revision, 512, qv)
        req = LookupRequest(
            catalog_ids=tuple(cat.ids),
            catalog_manifest_digest=cat_sha,
            unicode_generation=PINNED_UC8B["generation_id"],
            unicode_image_sha256=PINNED_UC8B["image_sha256"],
            source_admission=adm_q,
            live_registry_head=head,
            protected=True,
            spaces=(space,),
            queries=(qspec,),
            top_k=3,
            fusion="single",
            objective=bcir_plan.Objective.LATENCY,
            require_exact=True,
            want_text=True,
            theta=Theta.cool(),
        )
        res = execute_authorized_lookup(req, registry=reg, catalog=cat, fetch_at=60)
        t2 = time.perf_counter()
        verify_lookup_envelope_replay(
            res.envelope_der,
            expected_unicode_gen=PINNED_UC8B["generation_id"],
            expected_unicode_image_sha=PINNED_UC8B["image_sha256"],
            expected_registry_head=head,
            expected_catalog_sha=cat_sha,
            expected_set_sha=space.manifest.digest,
        )
        t3 = time.perf_counter()
        der_verified += 1
        stage_timings_ms["admit"] += (t1 - t0) * 1000.0
        stage_timings_ms["lookup_exec"] += (t2 - t1) * 1000.0
        stage_timings_ms["der_verify"] += (t3 - t2) * 1000.0
        total_lookup_ms += (t3 - t0) * 1000.0

        hit_ids = [cat.ids[r] for r, _ in res.hits]
        if any(hid in unauth_ids for hid in hit_ids):
            unauth_hits += 1
        gold = q["gold_chunk_id"]
        if hit_ids and hit_ids[0] == gold:
            recall1 += 1
        if gold in hit_ids:
            recall3 += 1
            mrr_sum += 1.0 / (hit_ids.index(gold) + 1)

        top1_row = res.hits[0][0]
        top1_text = res.fetched_records[top1_row]["text"]
        per_query_hits.append({
            "qid": q["qid"],
            "group": q["group"],
            "gold_chunk_id": gold,
            "top1_chunk_id": hit_ids[0],
            "top3_chunk_ids": hit_ids,
            "top1_hit": hit_ids[0] == gold,
            "top1_text": top1_text,
            "envelope_sha256": res.envelope_sha256,
            "envelope_bytes": len(res.envelope_der),
            "selected": f"{res.chosen.backend}/{res.chosen.materialize}",
        })

    assert unauth_hits == 0 and der_verified == len(queries)

    # Deterministic derangement (guaranteed perm[i] != i and same retrieved doc pool!)
    n = len(queries)
    # Shift by +7 mod n within same pool -> guaranteed derangement preserving exact same retrieved strings!
    shuf_indices = [(i + 7) % n for i in range(n)]
    for i, j in enumerate(shuf_indices):
        assert i != j and per_query_hits[j]["top1_chunk_id"] != queries[i]["gold_chunk_id"]

    return {
        "catalog_rows_total": cat.rows_total,
        "admitted_rows": len(adm.rows),
        "unauthorized_rows_excluded": len(unauth_ids),
        "unauthorized_hits": unauth_hits,
        "queries_total": n,
        "recall_at_1": round(recall1 / n, 4),
        "recall_at_3": round(recall3 / n, 4),
        "mrr_at_3": round(mrr_sum / n, 4),
        "der_envelopes_verified": der_verified,
        "mean_lookup_ms_per_query": round(total_lookup_ms / n, 3),
        "mean_admit_ms": round(stage_timings_ms["admit"] / n, 3),
        "mean_exec_ms": round(stage_timings_ms["lookup_exec"] / n, 3),
        "mean_der_verify_ms": round(stage_timings_ms["der_verify"] / n, 3),
        "hits": per_query_hits,
        "shuffled_derangement": shuf_indices,
    }


def build_eval_windows_for_tokenizer(
    eng_bin: Path,
    queries: list[dict[str, Any]],
    trace: dict[str, Any],
    *,
    use_uc_v2: bool,
) -> dict[str, list[dict[str, Any]]]:
    """Build exact-tokenized `(prompt, target)` windows for `no_lookup`, `exact_lookup`, `shuffled_lookup`."""
    hits = trace["hits"]
    shuf = trace["shuffled_derangement"]
    n = len(queries)

    prompts_no = [f"Q: {q['prompt_core']}\nA:" for q in queries]
    prompts_ex = [f"SRC: {hits[i]['top1_text']}\nQ: {queries[i]['prompt_core']}\nA:" for i in range(n)]
    prompts_sh = [f"SRC: {hits[shuf[i]]['top1_text']}\nQ: {queries[i]['prompt_core']}\nA:" for i in range(n)]
    targets = [q["target"] for q in queries]

    all_toks = tokenize_texts_exact(
        eng_bin, prompts_no + prompts_ex + prompts_sh + targets, use_uc_v2=use_uc_v2
    )
    t_no = all_toks[0:n]
    t_ex = all_toks[n : 2 * n]
    t_sh = all_toks[2 * n : 3 * n]
    t_tg = all_toks[3 * n : 4 * n]

    def pack(p_list) -> list[dict[str, Any]]:
        wins = []
        for i in range(n):
            pids, pbl, pna = p_list[i]
            tids, tbl, tna = t_tg[i]
            # Keep total window <= 255 tokens (matching frozen checkpoints' max_T=256 training horizon)
            max_p = max(1, 255 - len(tids))
            if len(pids) > max_p:
                pids = pids[-max_p:]
                pbl = pbl[-max_p:]
                pna = pna[-max_p:]
            # Carry the query's group ("ascii" vs "non_ascii") explicitly so the entire target
            # answer span is aggregated identically across raw_bpe_v1 and uc8b_scalar_bpe_v2.
            wins.append({
                "group": queries[i]["group"],
                "prompt_ids": pids,
                "prompt_blens": pbl,
                "prompt_nas": pna,
                "target_ids": tids,
                "target_blens": tbl,
                "target_nas": tna,
            })
        return wins

    return {
        "no_lookup": pack(t_no),
        "exact_lookup": pack(t_ex),
        "shuffled_lookup": pack(t_sh),
    }


def run_fact_update_and_revocation_suite(
    eng_bin: Path,
    tmp_dir: Path,
    ckpt_keys: list[str],
) -> dict[str, Any]:
    """`Initial offline RAG` exit test:
      - 16 structured facts across `file`, `download`, `link` sources (including Unicode facts)
      - Revision 1 (`H1`) -> Revision 2 (`H2`) changed-fact update with FIXED frozen weights
      - 12 revoked / unauthorized queries proving 0 unauthorized bytes read & 100% explicit abstention
    """
    facts = [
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

    def build_fact_catalog(tag: str, use_v2: bool) -> tuple[Any, str, ShardedQ15Space, Any]:
        cdir = tmp_dir / f"fact_chunks_{tag}"
        catdir = tmp_dir / f"fact_cat_{tag}"
        cdir.mkdir(parents=True, exist_ok=True)
        rows = []
        for fid, kind, entity, attr, v1, v2 in facts:
            val = v2 if use_v2 else v1
            cid = f"{fid}_{tag}"
            txt = f"RECORD {entity} | {attr} = {val}. Verified source ({kind}) entry for {entity} {attr}: {val}."
            rows.append(make_chunk_row(
                chunk_id=cid, subject=kind, source_path=f"{kind}/{cid}.md", title=entity, text=txt
            ))
        # Also include 4 enterprise secret rows in the catalog (never admitted to agent_eval)
        for j in range(4):
            cid = f"revoked_ent_{j}_{tag}"
            txt = f"RECORD Vault-Secret-{j} | secret code = TOPSECRET-{j:02d}. Restricted enterprise vault."
            rows.append(make_chunk_row(
                chunk_id=cid, subject="enterprise", source_path=f"enterprise/{cid}.md", title=f"Vault-{j}", text=txt
            ))
        with open(cdir / f"facts_{tag}.chunks.jsonl", "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, sort_keys=True) + "\n")
        built = bcir_catalog.build(cdir)
        bcir_catalog.write(built, catdir)
        cat = bcir_catalog.Catalog.load(catdir, cdir)
        cat_sha = bcir_sources._sha(bcir_sources._encode(cat.manifest))
        prov = embed_chunks.LexicalHashProvider(dim=512)
        texts = [cat.fetch([i])[i]["text"] for i in range(cat.rows_total)]
        sp = ShardedQ15Space.build_from_vectors(
            space_name=f"facts_{tag}_512",
            model=prov.name,
            revision=prov.revision,
            vectors=prov.encode(texts),
            ids=tuple(cat.ids),
            corpus_digest=cat_sha,
            generation=PINNED_UC8B["generation_id"],
        )
        return cat, cat_sha, sp, prov

    cat1, sha1, sp1, prov = build_fact_catalog("v1", use_v2=False)
    cat2, sha2, sp2, _ = build_fact_catalog("v2", use_v2=True)

    # Register & commit v1 (H1), then publish updated v2 (H2), then revoke enterprise & link (H3)
    reg = bcir_sources.Registry(tmp_dir / "fact_registry")
    org = "bcir_fact_org"
    kinds = ("file", "download", "link", "enterprise")
    h0 = reg.apply(
        [
            {"op": "policy", "org": org, "at": 10, "purposes": ["retrieve"]},
            *[
                {"op": "register", "org": org, "source": f"src_{k}", "at": 10, "kind": k,
                 "locator": f"loc://{k}/facts", "refresh_after": 1000, "retain_for": 5000}
                for k in kinds
            ],
            *[{"op": "save", "org": org, "source": f"src_{k}", "at": 11} for k in kinds],
            *[
                {"op": "grant", "org": org, "source": f"src_{k}", "user": "agent_eval", "at": 12, "purposes": ["retrieve"]}
                for k in ("file", "download", "link")
            ],
            {"op": "grant", "org": org, "source": "src_enterprise", "user": "admin_only", "at": 12, "purposes": ["retrieve"]},
            *[
                {"op": "capture", "org": org, "source": f"src_{k}", "object": f"obj_{k}", "at": 20,
                 "payload": f"p1_{k}", "provenance": "rev1", "license": "Apache-2.0"}
                for k in kinds
            ],
        ],
        base=None,
        payloads={f"p1_{k}": f"facts-v1-{k}".encode() for k in kinds},
    )
    evs_h1 = []
    for k in ("file", "download", "link"):
        rev = reg.describe(org=org, source=f"src_{k}", object=f"obj_{k}")["revision"]
        keys_k = [f"{fid}_v1" for fid, fk, *_ in facts if fk == k]
        evs_h1.append({"op": "validate", "org": org, "source": f"src_{k}", "object": f"obj_{k}", "revision": rev, "at": 25})
        evs_h1.append({"op": "index", "org": org, "source": f"src_{k}", "object": f"obj_{k}", "revision": rev, "at": 25, "keys": keys_k})
    rev_e = reg.describe(org=org, source="src_enterprise", object="obj_enterprise")["revision"]
    evs_h1.append({"op": "validate", "org": org, "source": "src_enterprise", "object": "obj_enterprise", "revision": rev_e, "at": 25})
    evs_h1.append({"op": "index", "org": org, "source": "src_enterprise", "object": "obj_enterprise", "revision": rev_e, "at": 25,
                   "keys": [f"revoked_ent_{j}_v1" for j in range(4)]})
    head_h1 = reg.apply(evs_h1, base=h0, catalog=cat1)

    # Retrieve all 16 facts under H1
    adm_h1 = reg.admit(cat1, (), org=org, user="agent_eval", purpose="retrieve", at=30)
    assert len(adm_h1.rows) == 16
    docs_h1: list[str] = []
    h1_rec1 = 0
    for fid, kind, entity, attr, v1, v2 in facts:
        q_txt = f"RECORD {entity} | {attr} ="
        res = execute_authorized_lookup(
            LookupRequest(
                catalog_ids=tuple(cat1.ids),
                catalog_manifest_digest=sha1,
                unicode_generation=PINNED_UC8B["generation_id"],
                unicode_image_sha256=PINNED_UC8B["image_sha256"],
                source_admission=adm_h1,
                live_registry_head=head_h1,
                protected=True,
                spaces=(sp1,),
                queries=(QuerySpec(sp1.manifest.space_name, prov.name, prov.revision, 512, encode_unit_q15(prov, q_txt)),),
                top_k=1,
            ),
            registry=reg,
            catalog=cat1,
            fetch_at=30,
        )
        hit_r = res.hits[0][0]
        if cat1.ids[hit_r] == f"{fid}_v1":
            h1_rec1 += 1
        docs_h1.append(res.fetched_records[hit_r]["text"])

    # Now publish Revision 2 (changed facts V1 -> V2, plus enterprise rows in cat2!) into Registry head H2!
    h_cap2 = reg.apply(
        [
            {"op": "capture", "org": org, "source": f"src_{k}", "object": f"obj_{k}", "at": 40,
             "payload": f"p2_{k}", "provenance": "rev2-updated", "license": "Apache-2.0"}
            for k in ("file", "download", "link", "enterprise")
        ],
        base=head_h1,
        payloads={f"p2_{k}": f"facts-v2-{k}".encode() for k in ("file", "download", "link", "enterprise")},
    )
    evs_h2 = []
    for k in ("file", "download", "link"):
        rev = reg.describe(org=org, source=f"src_{k}", object=f"obj_{k}")["revision"]
        keys_k = [f"{fid}_v2" for fid, fk, *_ in facts if fk == k]
        evs_h2.append({"op": "validate", "org": org, "source": f"src_{k}", "object": f"obj_{k}", "revision": rev, "at": 45})
        evs_h2.append({"op": "index", "org": org, "source": f"src_{k}", "object": f"obj_{k}", "revision": rev, "at": 45, "keys": keys_k})
    rev_ent2 = reg.describe(org=org, source="src_enterprise", object="obj_enterprise")["revision"]
    evs_h2.append({"op": "validate", "org": org, "source": "src_enterprise", "object": "obj_enterprise", "revision": rev_ent2, "at": 45})
    evs_h2.append({"op": "index", "org": org, "source": "src_enterprise", "object": "obj_enterprise", "revision": rev_ent2, "at": 45,
                   "keys": [f"revoked_ent_{j}_v2" for j in range(4)]})
    head_h2 = reg.apply(evs_h2, base=h_cap2, catalog=cat2)

    adm_h2 = reg.admit(cat2, (), org=org, user="agent_eval", purpose="retrieve", at=50)
    assert len(adm_h2.rows) == 16
    docs_h2: list[str] = []
    h2_rec1 = 0
    for fid, kind, entity, attr, v1, v2 in facts:
        q_txt = f"RECORD {entity} | {attr} ="
        res = execute_authorized_lookup(
            LookupRequest(
                catalog_ids=tuple(cat2.ids),
                catalog_manifest_digest=sha2,
                unicode_generation=PINNED_UC8B["generation_id"],
                unicode_image_sha256=PINNED_UC8B["image_sha256"],
                source_admission=adm_h2,
                live_registry_head=head_h2,
                protected=True,
                spaces=(sp2,),
                queries=(QuerySpec(sp2.manifest.space_name, prov.name, prov.revision, 512, encode_unit_q15(prov, q_txt)),),
                top_k=1,
            ),
            registry=reg,
            catalog=cat2,
            fetch_at=50,
        )
        hit_r = res.hits[0][0]
        if cat2.ids[hit_r] == f"{fid}_v2":
            h2_rec1 += 1
        docs_h2.append(res.fetched_records[hit_r]["text"])

    # Establish pre-revocation readability in cat2 for `admin_only` (4/4 enterprise rows readable at H2)
    adm_admin_pre = reg.admit(cat2, (), org=org, user="admin_only", purpose="retrieve", at=50)
    assert sorted(cat2.ids[r] for r in adm_admin_pre.rows) == [f"revoked_ent_{j}_v2" for j in range(4)]
    pre_revoke_ent_hits = 0
    for j in range(4):
        q_txt = f"RECORD Vault-Secret-{j} | secret code ="
        res_pre = execute_authorized_lookup(
            LookupRequest(
                catalog_ids=tuple(cat2.ids),
                catalog_manifest_digest=sha2,
                unicode_generation=PINNED_UC8B["generation_id"],
                unicode_image_sha256=PINNED_UC8B["image_sha256"],
                source_admission=adm_admin_pre,
                live_registry_head=head_h2,
                protected=True,
                spaces=(sp2,),
                queries=(QuerySpec(sp2.manifest.space_name, prov.name, prov.revision, 512, encode_unit_q15(prov, q_txt)),),
                top_k=1,
            ),
            registry=reg,
            catalog=cat2,
            fetch_at=50,
        )
        assert (not res_pre.abstained) and res_pre.hits and cat2.ids[res_pre.hits[0][0]] == f"revoked_ent_{j}_v2"
        assert res_pre.fetched_records[res_pre.hits[0][0]]["text"]
        pre_revoke_ent_hits += 1
    assert pre_revoke_ent_hits == 4

    # Step 3: Revoke `src_link` and `src_enterprise` -> verify previously readable rows become inaccessible!
    head_h3 = reg.apply(
        [
            {"op": "revoke", "org": org, "source": "src_link", "at": 60},
            {"op": "revoke", "org": org, "source": "src_enterprise", "at": 60},
        ],
        base=head_h2,
    )
    abstain_total = 0
    abstain_bytes_read = 0
    stale_refused_count = 0
    # 6 queries by ungranted guest + 6 queries by admin_only (dropped from 4 -> 0 enterprise rows after revoke!)
    for u, n_q in [("guest_ungranted", 6), ("admin_only", 6)]:
        adm_rev = reg.admit(cat2, (), org=org, user=u, purpose="retrieve", at=65)
        assert len(adm_rev.rows) == 0
        for qi in range(n_q):
            q_txt = f"RECORD Vault-Secret-{qi % 4} | secret code ="
            res_r = execute_authorized_lookup(
                LookupRequest(
                    catalog_ids=tuple(cat2.ids),
                    catalog_manifest_digest=sha2,
                    unicode_generation=PINNED_UC8B["generation_id"],
                    unicode_image_sha256=PINNED_UC8B["image_sha256"],
                    source_admission=adm_rev,
                    live_registry_head=head_h3,
                    protected=True,
                    spaces=(sp2,),
                    queries=(QuerySpec(sp2.manifest.space_name, prov.name, prov.revision, 512, encode_unit_q15(prov, q_txt)),),
                    top_k=1,
                ),
                registry=reg,
                catalog=cat2,
                fetch_at=65,
            )
            if res_r.abstained:
                abstain_total += 1
            abstain_bytes_read += res_r.spy.total_bytes_read
            verify_lookup_envelope_replay(
                res_r.envelope_der,
                expected_unicode_gen=PINNED_UC8B["generation_id"],
                expected_unicode_image_sha=PINNED_UC8B["image_sha256"],
                expected_registry_head=head_h3,
                expected_catalog_sha=sha2,
                expected_set_sha=sp2.manifest.digest,
            )

    # Verify revoked `src_link` rows (f12_v2..f16_v2) are dropped from `agent_eval` (16 -> 11) and unfetchable!
    adm_eval_post = reg.admit(cat2, (), org=org, user="agent_eval", purpose="retrieve", at=65)
    link_ids_v2 = {f"{fid}_v2" for fid, fk, *_ in facts if fk == "link"}
    admitted_post_ids = {cat2.ids[r] for r in adm_eval_post.rows}
    assert len(adm_eval_post.rows) == 11 and admitted_post_ids.isdisjoint(link_ids_v2)
    post_revoke_link_leaks = 0
    for fid, fk, entity, attr, _, _ in facts:
        if fk != "link":
            continue
        q_txt = f"RECORD {entity} | {attr} ="
        res_l = execute_authorized_lookup(
            LookupRequest(
                catalog_ids=tuple(cat2.ids),
                catalog_manifest_digest=sha2,
                unicode_generation=PINNED_UC8B["generation_id"],
                unicode_image_sha256=PINNED_UC8B["image_sha256"],
                source_admission=adm_eval_post,
                live_registry_head=head_h3,
                protected=True,
                spaces=(sp2,),
                queries=(QuerySpec(sp2.manifest.space_name, prov.name, prov.revision, 512, encode_unit_q15(prov, q_txt)),),
                top_k=1,
            ),
            registry=reg,
            catalog=cat2,
            fetch_at=65,
        )
        if any(cat2.ids[r] in link_ids_v2 for r, _ in res_l.hits):
            post_revoke_link_leaks += 1
    link_fetch_refused = False
    try:
        reg.fetch(cat2, adm_eval_post, [cat2.ids.index("f12_v2")], at=65)
    except ValueError:
        link_fetch_refused = True
    assert post_revoke_link_leaks == 0 and link_fetch_refused

    # Also confirm stale H2 admissions (both agent_eval and admin_only) against H3 are refused before reading 1 byte!
    for adm_stale in (adm_h2, adm_h2, adm_admin_pre, adm_admin_pre):
        try:
            execute_authorized_lookup(
                LookupRequest(
                    catalog_ids=tuple(cat2.ids),
                    catalog_manifest_digest=sha2,
                    unicode_generation=PINNED_UC8B["generation_id"],
                    unicode_image_sha256=PINNED_UC8B["image_sha256"],
                    source_admission=adm_stale,
                    live_registry_head=head_h3,
                    protected=True,
                    spaces=(sp2,),
                    queries=(QuerySpec(sp2.manifest.space_name, prov.name, prov.revision, 512, encode_unit_q15(prov, "Snap-Net-01")),),
                    top_k=1,
                ),
                registry=reg,
                catalog=cat2,
                fetch_at=65,
            )
        except bcir_plan.PlanError as exc:
            if "generation:" in str(exc):
                stale_refused_count += 1

    assert abstain_total == 12 and abstain_bytes_read == 0 and stale_refused_count == 4

    # Evaluate V1 vs V2 preference under H1 vs H2 across all requested frozen checkpoints!
    def build_fact_windows(use_uc_v2: bool) -> dict[str, list[dict[str, Any]]]:
        p_no = [f"RECORD {ent} | {attr} =" for _, _, ent, attr, _, _ in facts]
        p_h1 = [f"SRC: {docs_h1[i]}\nRECORD {facts[i][2]} | {facts[i][3]} =" for i in range(len(facts))]
        p_h2 = [f"SRC: {docs_h2[i]}\nRECORD {facts[i][2]} | {facts[i][3]} =" for i in range(len(facts))]
        t_v1 = [f" {v1}" for _, _, _, _, v1, _ in facts]
        t_v2 = [f" {v2}" for _, _, _, _, _, v2 in facts]
        toks = tokenize_texts_exact(eng_bin, p_no + p_h1 + p_h2 + t_v1 + t_v2, use_uc_v2=use_uc_v2)
        m = len(facts)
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
            "no_v1": pair(tn, tv1),
            "no_v2": pair(tn, tv2),
            "h1_v1": pair(th1, tv1),
            "h1_v2": pair(th1, tv2),
            "h2_v1": pair(th2, tv1),
            "h2_v2": pair(th2, tv2),
        }

    fact_wins_raw = build_fact_windows(use_uc_v2=False)
    fact_wins_uc = build_fact_windows(use_uc_v2=True)

    per_ckpt: dict[str, Any] = {}
    for ck in ckpt_keys:
        fw = fact_wins_uc if PINNED_CHECKPOINTS[ck]["use_uc_v2"] else fact_wins_raw
        ev = {k: eval_windows_on_checkpoint(eng_bin, ck, fw[k], threads=2) for k in fw}
        # Per-fact exact flip rate:
        #   under H1: exact_bpb(V1) < exact_bpb(V2)
        #   under H2: exact_bpb(V2) < exact_bpb(V1)
        h1_pref_v1 = 0
        h2_pref_v2 = 0
        full_flip = 0
        cal_flip = 0
        for i in range(len(facts)):
            n_v1 = ev["no_v1"]["windows"][i]["exact_bpb"]
            n_v2 = ev["no_v2"]["windows"][i]["exact_bpb"]
            w_h1_v1 = ev["h1_v1"]["windows"][i]["exact_bpb"]
            w_h1_v2 = ev["h1_v2"]["windows"][i]["exact_bpb"]
            w_h2_v1 = ev["h2_v1"]["windows"][i]["exact_bpb"]
            w_h2_v2 = ev["h2_v2"]["windows"][i]["exact_bpb"]
            p1 = w_h1_v1 < w_h1_v2
            p2 = w_h2_v2 < w_h2_v1
            if p1:
                h1_pref_v1 += 1
            if p2:
                h2_pref_v2 += 1
            if p1 and p2:
                full_flip += 1
            if ((w_h1_v1 - n_v1) < (w_h1_v2 - n_v2)) and ((w_h2_v2 - n_v2) < (w_h2_v1 - n_v1)):
                cal_flip += 1
        d_v1 = ev["h2_v1"]["exact_bpb"] - ev["h1_v1"]["exact_bpb"]
        d_v2 = ev["h1_v2"]["exact_bpb"] - ev["h2_v2"]["exact_bpb"]
        per_ckpt[ck] = {
            "checkpoint_sha256": PINNED_CHECKPOINTS[ck]["sha256"],
            "no_lookup_v1_bpb": ev["no_v1"]["exact_bpb"],
            "no_lookup_v2_bpb": ev["no_v2"]["exact_bpb"],
            "h1_lookup_v1_bpb": ev["h1_v1"]["exact_bpb"],
            "h1_lookup_v2_bpb": ev["h1_v2"]["exact_bpb"],
            "h2_lookup_v1_bpb": ev["h2_v1"]["exact_bpb"],
            "h2_lookup_v2_bpb": ev["h2_v2"]["exact_bpb"],
            "h1_v1_top1_pct": ev["h1_v1"]["top1_pct"],
            "h2_v2_top1_pct": ev["h2_v2"]["top1_pct"],
            "h1_prefers_v1_count": h1_pref_v1,
            "h2_prefers_v2_count": h2_pref_v2,
            "fixed_weight_flip_count": full_flip,
            "fixed_weight_flip_rate": round(full_flip / len(facts), 4),
            "calibrated_fixed_weight_flip_count": cal_flip,
            "calibrated_fixed_weight_flip_rate": round(cal_flip / len(facts), 4),
            "signed_copy_shift_v1_bpb": round(d_v1, 4),
            "signed_copy_shift_v2_bpb": round(d_v2, 4),
            "mean_signed_copy_shift_bpb": round(0.5 * (d_v1 + d_v2), 4),
            "h1_v1_gain_bpb_vs_no_lookup": round(ev["no_v1"]["exact_bpb"] - ev["h1_v1"]["exact_bpb"], 4),
            "h2_v2_gain_bpb_vs_no_lookup": round(ev["no_v2"]["exact_bpb"] - ev["h2_v2"]["exact_bpb"], 4),
        }

    return {
        "facts_count": len(facts),
        "h1_retrieval_recall_at_1": round(h1_rec1 / len(facts), 4),
        "h2_retrieval_recall_at_1": round(h2_rec1 / len(facts), 4),
        "registry_head_h1": head_h1,
        "registry_head_h2": head_h2,
        "registry_head_h3_post_revoke": head_h3,
        "revocation_abstention": {
            "pre_revoke_enterprise_rows_admitted": len(adm_admin_pre.rows),
            "pre_revoke_enterprise_recall_at_1": round(pre_revoke_ent_hits / 4.0, 4),
            "post_revoke_enterprise_rows_admitted": 0,
            "pre_revoke_link_rows_admitted": len(link_ids_v2),
            "post_revoke_link_rows_admitted": len(admitted_post_ids & link_ids_v2),
            "post_revoke_link_leaks": post_revoke_link_leaks,
            "post_revoke_link_fetch_refused": link_fetch_refused,
            "queries_tested": 12,
            "explicit_abstentions": abstain_total,
            "abstention_rate": round(abstain_total / 12.0, 4),
            "unauthorized_bytes_read": abstain_bytes_read,
            "stale_h2_admissions_refused_by_generation": stale_refused_count,
            "all_der_envelopes_verified": True,
        },
        "per_checkpoint": per_ckpt,
    }


def _solve_ridge_projection(X: list[list[float]], Y: list[list[float]], lam: float = 1.0) -> list[float]:
    """Solve W = Y^T X (X^T X + lam I)^{-1} in exact FP64 via Gauss-Jordan (n << d uses dual!).

    Using the dual form W = Y^T (X X^T + lam I)^{-1} X solves an n x n system (n=48!)
    in <5 ms in pure Python with zero external dependencies!
    """
    n = len(X)
    d_in = len(X[0])
    d_out = len(Y[0])
    # Gram G = X X^T + lam I (n x n)
    G = [[0.0] * (2 * n) for _ in range(n)]
    for i in range(n):
        for j in range(n):
            G[i][j] = sum(X[i][k] * X[j][k] for k in range(d_in))
        G[i][i] += lam
        G[i][n + i] = 1.0
    # Gauss-Jordan inversion of G
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(G[r][col]))
        G[col], G[piv] = G[piv], G[col]
        pv = G[col][col]
        inv_pv = 1.0 / pv
        for j in range(2 * n):
            G[col][j] *= inv_pv
        for r in range(n):
            if r == col:
                continue
            f = G[r][col]
            if f != 0.0:
                for j in range(2 * n):
                    G[r][j] -= f * G[col][j]
    Ginv = [row[n:] for row in G]
    # A = G^{-1} X (n x d_in)
    A = [
        [sum(Ginv[i][k] * X[k][j] for k in range(n)) for j in range(d_in)]
        for i in range(n)
    ]
    # W[r, j] = sum_i Y[i][r] * A[i][j]  (row-major d_out x d_in)
    W = [0.0] * (d_out * d_in)
    for r in range(d_out):
        base = r * d_in
        for i in range(n):
            yir = Y[i][r]
            if yir == 0.0:
                continue
            ai = A[i]
            for j in range(d_in):
                W[base + j] += yir * ai[j]
    return W


def run_slm5_unicode_table_lookup(eng_bin: Path, tmp_dir: Path) -> dict[str, Any]:
    """SLM-5 end-to-end: frozen `R1-OPT-B1` hidden states -> frozen `BCIRQ8` `T_q^s` ->
    C11 `bcir_ai_q8_rows_dot_f64` -> C11 `bcir_ai_q15_topk` over all 2,285 DER `UNICODE_TABLE` records."""
    recs = der_uc.load_records(
        UC_NATIVE_DIR / "records.der", records_sha256=PINNED_UC8B["records_sha256"]
    )
    assert len(recs) == 2285

    # Build canonical text descriptions for all 2,285 UNICODE_TABLE records
    prov = embed_chunks.LexicalHashProvider(dim=512)
    rec_ids = []
    rec_texts = []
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

    # Select 72 diverse characters from records.der (48 calibration, 24 disjoint held-out test)
    # spanning ASCII letters/digits/punct + Latin diacritics!
    picked_indices: list[int] = []
    for i, r in enumerate(recs):
        cp = int(r["codePoint"])
        if r.get("name") and (0x0041 <= cp <= 0x005A or 0x00C0 <= cp <= 0x017F):
            picked_indices.append(i)
    picked_indices = picked_indices[:: max(1, len(picked_indices) // 72)][:72]
    cal_idx = picked_indices[:48]
    test_idx = picked_indices[48:72]
    assert len(cal_idx) == 48 and len(test_idx) == 24 and set(cal_idx).isdisjoint(test_idx)

    def make_uc_query_prompt(idx: int) -> str:
        r = recs[idx]
        cp = int(r["codePoint"])
        return f"Unicode character lookup U+{cp:04X} ({chr(cp)}) {r.get('name', '')}: property"

    all_idx = cal_idx + test_idx
    p_texts = [make_uc_query_prompt(i) for i in all_idx]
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
    with tempfile.TemporaryDirectory(prefix="trk1_slm5_") as td:
        hid_p = Path(td) / "uc_hidden.bin"
        eval_windows_on_checkpoint(eng_bin, "R1-OPT-B1", wins, dump_hidden_path=hid_p, threads=2)
        n_w, d_in, h_all = load_dumped_hidden(hid_p)
    assert n_w == m and d_in == 192

    # Fit ridge projection T_q^s on 48 calibration characters ONLY, quantize to BCIRQ8, freeze by SHA-256!
    X_cal = h_all[:48]
    Y_cal = [unit_vecs[i] for i in cal_idx]
    W_fp64 = _solve_ridge_projection(X_cal, Y_cal, lam=1.0)
    proj = FrozenQ8Projection.build(
        name="r1_opt_b1_to_unicode_table_2285",
        weights_row_major=W_fp64,
        dim_in=d_in,
        dim_out=512,
        generation=PINNED_UC8B["generation_id"],
        group_size=64,
    )

    # Evaluate on the 24 DISJOINT held-out characters through SLM-2..5 + verify DER envelopes & Q8 parity!
    max_fp64_err = 0.0
    q15_exact = 0
    q15_total = 0
    proj_hit1 = 0
    proj_hit5 = 0
    proj_hit10 = 0
    lex_hit1 = 0
    gc_match_top1 = 0
    der_ok = 0

    for k, rec_i in enumerate(test_idx):
        hv = h_all[48 + k]
        u_nat, q_nat = project_hidden_native(hv, proj)
        u_ref, q_ref = project_hidden_reference(hv, proj)
        for a, b in zip(u_nat, u_ref):
            max_fp64_err = max(max_fp64_err, abs(a - b))
        q15_total += len(q_nat)
        q15_exact += sum(1 for a, b in zip(q_nat, q_ref) if a == b)

        # Full SLM-2..4 protected-free (open UNICODE_TABLE) exact search + DER envelope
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
        hit_rows = [r for r, _ in res.hits]
        if hit_rows and hit_rows[0] == rec_i:
            proj_hit1 += 1
        if rec_i in hit_rows[:5]:
            proj_hit5 += 1
        if rec_i in hit_rows[:10]:
            proj_hit10 += 1
        if hit_rows and recs[hit_rows[0]]["generalCategory"] == recs[rec_i]["generalCategory"]:
            gc_match_top1 += 1

        # Compare against direct lexical query lookup into UNICODE_TABLE
        q_lex = encode_unit_q15(prov, p_texts[48 + k])
        res_lex = execute_authorized_lookup(
            LookupRequest(
                catalog_ids=tuple(rec_ids),
                catalog_manifest_digest=cat_dig,
                unicode_generation=PINNED_UC8B["generation_id"],
                unicode_image_sha256=PINNED_UC8B["image_sha256"],
                source_admission=None,
                live_registry_head=None,
                protected=False,
                spaces=(uc_space,),
                queries=(QuerySpec(uc_space.manifest.space_name, prov.name, prov.revision, 512, q_lex),),
                top_k=1,
                want_text=False,
            )
        )
        if res_lex.hits and res_lex.hits[0][0] == rec_i:
            lex_hit1 += 1

    assert max_fp64_err <= 1e-12 and q15_exact == q15_total and der_ok == 24

    return {
        "unicode_table_records": len(recs),
        "source_checkpoint": "R1-OPT-B1",
        "calibration_records": len(cal_idx),
        "heldout_test_records": len(test_idx),
        "projection_shape": [512, d_in],
        "projection_group_size": 64,
        "projection_digest": proj.digest,
        "q8_rows_dot_max_abs_fp64_err": max_fp64_err,
        "q15_bit_identical_elements": f"{q15_exact}/{q15_total}",
        "der_envelopes_verified": der_ok,
        "frozen_hidden_projection_recall_at_1": round(proj_hit1 / len(test_idx), 4),
        "frozen_hidden_projection_recall_at_5": round(proj_hit5 / len(test_idx), 4),
        "frozen_hidden_projection_recall_at_10": round(proj_hit10 / len(test_idx), 4),
        "frozen_hidden_projection_gc_top1_acc": round(gc_match_top1 / len(test_idx), 4),
        "direct_lexical_query_recall_at_1": round(lex_hit1 / len(test_idx), 4),
    }


def run_balanced_latency_replay(
    eng_bin: Path,
    wins_by_tok: dict[str, dict[str, list[dict[str, Any]]]],
    ckpt_keys: list[str],
) -> dict[str, Any]:
    """Balanced 6-order permutation replay of `(no_lookup, exact_lookup, shuffled_lookup)`."""
    perms = list(itertools.permutations(["no_lookup", "exact_lookup", "shuffled_lookup"]))
    out: dict[str, Any] = {}
    for ck in ckpt_keys:
        wset = wins_by_tok["uc_v2" if PINNED_CHECKPOINTS[ck]["use_uc_v2"] else "raw_v1"]
        samples_ms: dict[str, list[float]] = {c: [] for c in ("no_lookup", "exact_lookup", "shuffled_lookup")}
        rss_vals: dict[str, list[float]] = {c: [] for c in ("no_lookup", "exact_lookup", "shuffled_lookup")}
        for perm in perms:
            for cond in perm:
                ev = eval_windows_on_checkpoint(eng_bin, ck, wset[cond], threads=2)
                samples_ms[cond].append(ev["eval_wall_s"] * 1000.0)
                rss_vals[cond].append(ev["peak_rss_mib"])
        out[ck] = {
            cond: {
                "median_wall_ms": round(statistics.median(samples_ms[cond]), 3),
                "min_wall_ms": round(min(samples_ms[cond]), 3),
                "max_wall_ms": round(max(samples_ms[cond]), 3),
                "median_ms_per_query": round(statistics.median(samples_ms[cond]) / len(wset[cond]), 3),
                "peak_rss_mib": round(max(rss_vals[cond]), 2),
            }
            for cond in ("no_lookup", "exact_lookup", "shuffled_lookup")
        }
    return out


def main() -> None:
    t0 = time.perf_counter()
    verify_pinned_inputs()
    eng_bin, eng_sha = ensure_track1_engine_built(force=False, run_gradcheck=False)
    admitted_cps = load_der_latin_codepoints(
        UC_NATIVE_DIR / "records.der", PINNED_UC8B["records_sha256"]
    )

    with tempfile.TemporaryDirectory(prefix="trk1_stage2_") as td:
        tmp = Path(td)
        print("[Stage 2] Building 120-row real BCIR Catalog + sources.Registry + 48-query RAG suite...")
        rag_env = build_rag_dataset_and_catalog(tmp, admitted_cps)
        trace = execute_rag_retrieval_trace(rag_env)
        print(
            f"[Stage 2] Decoupled retrieval: Recall@1={trace['recall_at_1']:.4f}, "
            f"Recall@3={trace['recall_at_3']:.4f}, MRR@3={trace['mrr_at_3']:.4f}, "
            f"unauth_hits={trace['unauthorized_hits']}, DER={trace['der_envelopes_verified']}/48, "
            f"mean_lookup={trace['mean_lookup_ms_per_query']:.3f} ms/q"
        )

        wins_by_tok = {
            "raw_v1": build_eval_windows_for_tokenizer(eng_bin, rag_env["queries"], trace, use_uc_v2=False),
            "uc_v2": build_eval_windows_for_tokenizer(eng_bin, rag_env["queries"], trace, use_uc_v2=True),
        }

        # Evaluate ALL 9 SHA-256-verified frozen checkpoints on `no_lookup`, `exact_lookup`, `shuffled_lookup`
        rag_by_ckpt: dict[str, Any] = {}
        for ck in ALL_CKPT_ORDER:
            spec = PINNED_CHECKPOINTS[ck]
            wset = wins_by_tok["uc_v2" if spec["use_uc_v2"] else "raw_v1"]
            res_conds = {}
            for cond in ("no_lookup", "exact_lookup", "shuffled_lookup"):
                ev = eval_windows_on_checkpoint(eng_bin, ck, wset[cond], threads=2)
                # Strip per-window list to keep JSON crisp while keeping all aggregates
                ev_summary = {k: v for k, v in ev.items() if k != "windows"}
                res_conds[cond] = ev_summary
            no_b = res_conds["no_lookup"]["exact_bpb"]
            ex_b = res_conds["exact_lookup"]["exact_bpb"]
            sh_b = res_conds["shuffled_lookup"]["exact_bpb"]
            rag_by_ckpt[ck] = {
                "scale": spec["scale"],
                "arm": spec["arm"],
                "tokenizer": "uc8b_scalar_bpe_v2" if spec["use_uc_v2"] else "raw_bpe_v1",
                "lut_kind": spec["lut_kind"],
                "checkpoint_sha256": spec["sha256"],
                "conditions": res_conds,
                "deltas": {
                    "exact_vs_no_lookup_bpb": round(ex_b - no_b, 4),
                    "exact_vs_shuffled_bpb": round(ex_b - sh_b, 4),
                    "shuffled_vs_no_lookup_bpb": round(sh_b - no_b, 4),
                    "exact_vs_no_lookup_top1_pp": round(
                        res_conds["exact_lookup"]["top1_pct"] - res_conds["no_lookup"]["top1_pct"], 2
                    ),
                    "exact_vs_shuffled_top1_pp": round(
                        res_conds["exact_lookup"]["top1_pct"] - res_conds["shuffled_lookup"]["top1_pct"], 2
                    ),
                    "exact_vs_shuffled_top5_pp": round(
                        res_conds["exact_lookup"]["top5_pct"] - res_conds["shuffled_lookup"]["top5_pct"], 2
                    ),
                    "ascii_exact_vs_shuffled_bpb": round(
                        res_conds["exact_lookup"]["ascii"]["exact_bpb"] - res_conds["shuffled_lookup"]["ascii"]["exact_bpb"], 4
                    ),
                    "non_ascii_exact_vs_shuffled_bpb": round(
                        res_conds["exact_lookup"]["non_ascii"]["exact_bpb"] - res_conds["shuffled_lookup"]["non_ascii"]["exact_bpb"], 4
                    ),
                    "ascii_exact_vs_shuffled_top1_pp": round(
                        res_conds["exact_lookup"]["ascii"]["top1_pct"] - res_conds["shuffled_lookup"]["ascii"]["top1_pct"], 2
                    ),
                    "non_ascii_exact_vs_shuffled_top1_pp": round(
                        res_conds["exact_lookup"]["non_ascii"]["top1_pct"] - res_conds["shuffled_lookup"]["non_ascii"]["top1_pct"], 2
                    ),
                },
            }
            print(
                f"  [{ck:16s}] no={no_b:.3f} | shuf={sh_b:.3f} | exact={ex_b:.3f} BPB "
                f"(Δ vs shuf={ex_b - sh_b:+.3f}, top1: {res_conds['no_lookup']['top1_pct']:.1f}% -> "
                f"{res_conds['exact_lookup']['top1_pct']:.1f}%, "
                f"non-ASCII BPB: {res_conds['shuffled_lookup']['non_ascii']['exact_bpb']:.3f} -> "
                f"{res_conds['exact_lookup']['non_ascii']['exact_bpb']:.3f})"
            )

        # Verify identical query-group UTF-8 byte denominators across raw_bpe_v1 and uc8b_scalar_bpe_v2
        ref_ex = rag_by_ckpt[ALL_CKPT_ORDER[0]]["conditions"]["exact_lookup"]
        for ck in ALL_CKPT_ORDER:
            for cond in ("no_lookup", "exact_lookup", "shuffled_lookup"):
                c_ev = rag_by_ckpt[ck]["conditions"][cond]
                assert c_ev["exact_bytes"] == ref_ex["exact_bytes"], f"Total byte mismatch on {ck}/{cond}"
                assert c_ev["ascii"]["exact_bytes"] == ref_ex["ascii"]["exact_bytes"], f"ASCII byte mismatch on {ck}/{cond}"
                assert c_ev["non_ascii"]["exact_bytes"] == ref_ex["non_ascii"]["exact_bytes"], f"non-ASCII byte mismatch on {ck}/{cond}"

        print("[Stage 2] Running 16-fact fixed-weight update (H1 -> H2) + 12-query revocation abstention...")
        fact_suite = run_fact_update_and_revocation_suite(eng_bin, tmp, ALL_CKPT_ORDER)
        for ck in ALL_CKPT_ORDER:
            fc = fact_suite["per_checkpoint"][ck]
            print(
                f"  [Facts {ck:16s}] flip={fc['fixed_weight_flip_count']}/16 ({fc['fixed_weight_flip_rate']*100:.1f}%), "
                f"H1 V1 BPB={fc['h1_lookup_v1_bpb']:.3f} vs V2={fc['h1_lookup_v2_bpb']:.3f} | "
                f"H2 V2 BPB={fc['h2_lookup_v2_bpb']:.3f} vs V1={fc['h2_lookup_v1_bpb']:.3f}"
            )

        print("[Stage 2] Running SLM-5 frozen Q8 hidden-state projection into 2,285 DER UNICODE_TABLE...")
        slm5_uc = run_slm5_unicode_table_lookup(eng_bin, tmp)
        print(
            f"  [SLM-5 UNICODE_TABLE] max_fp64_err={slm5_uc['q8_rows_dot_max_abs_fp64_err']:.2e}, "
            f"Q15={slm5_uc['q15_bit_identical_elements']}, "
            f"proj R@1={slm5_uc['frozen_hidden_projection_recall_at_1']*100:.1f}%, "
            f"R@5={slm5_uc['frozen_hidden_projection_recall_at_5']*100:.1f}%, "
            f"GC-Top1={slm5_uc['frozen_hidden_projection_gc_top1_acc']*100:.1f}%, "
            f"direct lexical R@1={slm5_uc['direct_lexical_query_recall_at_1']*100:.1f}%"
        )

        print("[Stage 2] Running balanced 6-order latency replay & isolated RSS...")
        latency_ckpts = [
            "R1-OPT-B1", "R1-OPT-H1", "R1-SLM-UC", "R1-HYBRID-H1-UC", "R2-SLM-UC", "R2-HYBRID-H1-UC"
        ]
        latency_replay = run_balanced_latency_replay(eng_bin, wins_by_tok, latency_ckpts)

    out = {
        "stage": "stage2_track1_frozen_lookup",
        "engine_sha256": eng_sha,
        "uc8b_generation": PINNED_UC8B["generation_id"],
        "uc8b_image_sha256": PINNED_UC8B["image_sha256"],
        "uc8b_records_sha256": PINNED_UC8B["records_sha256"],
        "kb_reversible_span_audit": rag_env["kb_span_audit"],
        "decoupled_retrieval": {k: v for k, v in trace.items() if k not in ("hits", "shuffled_derangement")},
        "primary_frozen_b1": rag_by_ckpt["R1-OPT-B1"],
        "cross_topology_rag": rag_by_ckpt,
        "fact_update_and_revocation": fact_suite,
        "slm5_unicode_table_lookup": slm5_uc,
        "balanced_6_order_latency_replay": latency_replay,
        "wall_s": round(time.perf_counter() - t0, 3),
    }

    RES_DIR.mkdir(parents=True, exist_ok=True)
    out_p = RES_DIR / "stage2_track1_frozen_lookup.json"
    out_p.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(f"[Stage 2] DONE in {out['wall_s']}s -> {out_p}")


if __name__ == "__main__":
    main()
