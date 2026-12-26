#!/usr/bin/env python3
"""Stage 1B-A: Answer-Span-Masked Retrieval-Augmented SFT (Strictly Pre-Prealign).

Implements `SLM_ROADMAP.md` §5 phase 3 retrieval-augmented loss on complete,
zero-truncation `(SRC, Q, A)` windows backed by real SLM-2..4 authorized lookups
and verified canonical DER `LookupEnvelope`s, strictly without UCD auxiliary
supervision (`include_aux_loss = 0`).

Controlled Matrix (all warm-started from SHA-256-verified PR #243 checkpoints):
  - All 6 R1 (~5.4M, L=4) topologies with answer-span masking:
      R1-OPT-B1, R1-OPT-H1, R1-SLM-V2-NoFeat, R1-SLM-UC-Shuf, R1-SLM-UC, R1-HYBRID-H1-UC
  - 2 matched unmasked-window controls (exact same complete windows, mask=1 on prompt+answer):
      R1-OPT-B1-UnmaskedWin, R1-HYBRID-H1-UC-UnmaskedWin
  - All 3 R2 (~13.0M, L=8) topologies with answer-span masking (tests 2 MLA vs 1 MLA layer):
      R2-OPT-H1, R2-SLM-UC, R2-HYBRID-H1-UC

Evaluated apples-to-apples against frozen base checkpoints on:
  1. Track 1 48-query multi-source offline RAG (`1,182 B` ASCII + `890 B` non-ASCII = `2,072 B`)
     under exact counterfactual controls (`no_lookup` vs `exact_lookup` vs `shuffled_lookup`).
  2. Track 1 16-fact fixed-weight `H1 -> H2` update suite + 12-query revocation abstention.
  3. NEW 12-fact unseen format-shift OOD fixed-weight `H1 -> H2` probe (held-out framing format
     + unseen entities/keys/values never present in SFT data).
  4. Unified 12/8/8/8/8 5-split validation retention (`seq_len=256`).
  5. Balanced 6-order latency replay & isolated peak RSS (`VmHWM`).

Outputs:
  results/stage1b_masked_rag_sft.json
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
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
    SFT_CKPT_DIR,
    SHARD_DIR,
    UC_NATIVE_DIR,
    ensure_track1_engine_built,
    eval_ckpt_5splits,
    eval_windows_on_ckpt_path,
    get_val_shard_args,
    resolve_bcir_root,
    run_sft_windows_on_ckpt,
    sha256_file,
    tokenize_texts_exact,
    verify_checkpoint_before_eval,
    verify_pinned_inputs,
    write_sft1_file,
)
from slm2_5_lookup_core import (  # noqa: E402
    LookupRequest,
    QuerySpec,
    ShardedQ15Space,
    bcir_sources,
    embed_chunks,
    encode_unit_q15,
    execute_authorized_lookup,
    load_der_latin_codepoints,
    verify_lookup_envelope_replay,
)
from track1_eval_suites import (  # noqa: E402
    ALL_CKPT_ORDER,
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

WIN_SEQ_LEN = 112

# Exact 16 Track 1 facts (imported verbatim for bit-exact apples-to-apples H1->H2 evaluation)
TRACK1_FACTS: list[tuple[str, str, str, str, str, str]] = [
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

# NEW 12-Fact Unseen Format-Shift OOD Probe (6 ASCII + 6 Unicode).
# Uses completely unseen entities, attributes, values, AND a held-out prompt template
# ("MEMO [Document]: ... \nQUERY: What is ...?\nANS:") that NEVER appears in SFT data!
OOD_FORMAT_SHIFT_FACTS: list[tuple[str, str, str, str, str, str]] = [
    ("ood01", "ascii", "Helios-Bus-9", "bus clock", "480-MHz-sync", "640-MHz-async"),
    ("ood02", "ascii", "Kestrel-Node-4", "queue depth", "depth-192-fifo", "depth-512-lifo"),
    ("ood03", "ascii", "Vortex-Tile-7", "cache stripe", "stride-32k-l2", "stride-96k-l3"),
    ("ood04", "ascii", "Meridian-IO-3", "frame tag", "tag-0x7A4C", "tag-0x9E2B"),
    ("ood05", "ascii", "Polaris-Mux-8", "retry policy", "backoff-15ms", "backoff-80ms"),
    ("ood06", "ascii", "Cobalt-Gate-2", "parity bit", "even-hamming7", "odd-hamming15"),
    ("ood07", "non_ascii", "Atelier-Nord-1", "accent code", "château-crème", "éclair-protégé"),
    ("ood08", "non_ascii", "Danube-Rail-5", "station key", "Košice-east", "Plzeň-west"),
    ("ood09", "non_ascii", "Fjord-Grid-6", "nordic tag", "Tromsø-bay", "Malmö-pier"),
    ("ood10", "non_ascii", "Spectral-Lab-2", "phase ratio", "θ=π/3,ω=5", "θ=π/6,ω=9"),
    ("ood11", "non_ascii", "Algebra-Core-4", "order bound", "λ≤μ+δ", "λ≥ν−ε"),
    ("ood12", "non_ascii", "Iberia-Hub-7", "region key", "Cádiz-port", "Málaga-dock"),
]

SFT_ARM_SPECS: list[dict[str, Any]] = [
    {"key": "R1-OPT-B1", "base": "R1-OPT-B1", "masked": True, "kind": "r1_masked"},
    {"key": "R1-OPT-H1", "base": "R1-OPT-H1", "masked": True, "kind": "r1_masked"},
    {"key": "R1-SLM-V2-NoFeat", "base": "R1-SLM-V2-NoFeat", "masked": True, "kind": "r1_masked"},
    {"key": "R1-SLM-UC-Shuf", "base": "R1-SLM-UC-Shuf", "masked": True, "kind": "r1_masked"},
    {"key": "R1-SLM-UC", "base": "R1-SLM-UC", "masked": True, "kind": "r1_masked"},
    {"key": "R1-HYBRID-H1-UC", "base": "R1-HYBRID-H1-UC", "masked": True, "kind": "r1_masked"},
    {"key": "R1-OPT-B1-UnmaskedWin", "base": "R1-OPT-B1", "masked": False, "kind": "r1_unmasked_ctrl"},
    {"key": "R1-HYBRID-H1-UC-UnmaskedWin", "base": "R1-HYBRID-H1-UC", "masked": False, "kind": "r1_unmasked_ctrl"},
    {"key": "R2-OPT-H1", "base": "R2-OPT-H1", "masked": True, "kind": "r2_masked"},
    {"key": "R2-SLM-UC", "base": "R2-SLM-UC", "masked": True, "kind": "r2_masked"},
    {"key": "R2-HYBRID-H1-UC", "base": "R2-HYBRID-H1-UC", "masked": True, "kind": "r2_masked"},
]


def _clean_excerpt(text: str, max_chars: int = 165) -> str:
    txt = " ".join(nfc_lf(text).split())
    if len(txt) <= max_chars and len(txt.encode("utf-8")) <= max_chars:
        return txt
    words = txt.split()
    out: list[str] = []
    for w in words:
        cand = " ".join(out + [w])
        if len(cand) > max_chars or len(cand.encode("utf-8")) > max_chars:
            break
        out.append(w)
    return " ".join(out) if out else txt[:max_chars]


def _collect_forbidden_eval_fingerprints(rag_env: dict[str, Any]) -> dict[str, Any]:
    """Build strict forbidden substrings/entities from all 3 eval suites to prove 0 leakage."""
    forbidden_exact: set[str] = set()
    forbidden_prefixes: set[str] = set()
    for q in rag_env["queries"]:
        tgt = nfc_lf(q["target"]).strip()
        if len(tgt) >= 12:
            forbidden_exact.add(tgt)
        forbidden_prefixes.add(nfc_lf(q["prompt_core"])[:50])
    for fid, kind, ent, attr, v1, v2 in TRACK1_FACTS:
        for s in (ent, attr, v1, v2):
            forbidden_exact.add(nfc_lf(s))
    for fid, grp, ent, attr, v1, v2 in OOD_FORMAT_SHIFT_FACTS:
        for s in (ent, attr, v1, v2):
            forbidden_exact.add(nfc_lf(s))
    return {
        "forbidden_exact": sorted(forbidden_exact),
        "forbidden_prefixes": sorted(forbidden_prefixes),
        "forbidden_ood_marker": "MEMO [Document]:",
    }


def build_disjoint_sft_examples(
    tmp_dir: Path,
    rag_env: dict[str, Any],
    seed: int = 20261222,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Build 1,800 strictly disjoint training windows packed cleanly into `T=96` with
    zero mid-record truncation across 4 grounded families:
      - Family 1 (500): Real SLM-2..4 authorized corpus verbatim-copy windows backed by
        verified canonical DER `LookupEnvelope`s (`SLM_ROADMAP.md` §5 phase 3).
      - Family 2 (600): Open-vocabulary repeated-span induction-copy windows (ASCII +
        disjoint Unicode/diacritic/Greek/math spans from `train.txt` and disjoint corpus,
        driving ~36 pure copy tokens/window to cross the ~60K-token induction-head cliff!).
      - Family 3 (500): Open-vocabulary multi-slot counterfactual KV copy windows
        (2 distinct records in `SRC:` queried in shuffled order, values sampled from >2,000
        disjoint `train.txt` words + random codes + disjoint Unicode stems).
      - Family 4 (200): General LM retention windows drawn strictly from `train.txt`
        (masking only the last 10 words to preserve 5-split validation BPB).
    """
    rng = random.Random(seed)
    forb = _collect_forbidden_eval_fingerprints(rag_env)
    forb_exact = set(forb["forbidden_exact"])
    forb_prefixes = set(forb["forbidden_prefixes"])

    def is_clean_text(s: str) -> bool:
        ns = nfc_lf(s)
        if forb["forbidden_ood_marker"] in ns:
            return False
        for tok in forb_exact:
            if tok in ns:
                return False
        return True

    train_txt_path = SHARD_DIR / "train.txt"
    train_raw = nfc_lf(train_txt_path.read_text(encoding="utf-8", errors="ignore"))
    eval_cat = rag_env["catalog"]
    eval_fetched = eval_cat.fetch(list(range(eval_cat.rows_total)))
    eval_doc_prefixes = {nfc_lf(eval_fetched[i]["text"])[:80] for i in range(eval_cat.rows_total)}

    # Open-vocabulary word bank strictly from `train.txt` (filtered disjoint from eval!)
    raw_words: list[str] = []
    seen_w: set[str] = set()
    for tok in train_raw[:1_500_000].split():
        w = tok.strip(".,;:()[]{}\"'`<>!?")
        if 4 <= len(w) <= 14 and w.isascii() and w.isalpha():
            wl = w.lower()
            if wl not in seen_w and is_clean_text(w):
                seen_w.add(wl)
                raw_words.append(w)
                if len(raw_words) >= 2400:
                    break
    rng.shuffle(raw_words)
    assert len(raw_words) >= 1200

    # -----------------------------------------------------------------------
    # Family 1 (500): Disjoint Real BCIR Docs + GPT Data + Disjoint Unicode Technical Notes
    #                 indexed into a REAL training Catalog + sources.Registry + ShardedQ15Space!
    # -----------------------------------------------------------------------
    bcir_docs_dir = BCIR_ROOT / "docs"
    mod_gpt_dir = STUDY_DIR.parent.parent / "GPT Data"

    def harvest_disjoint_paragraphs(
        files: list[Path], *, want_non_ascii: bool, skip_first: int, limit: int
    ) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        seen: set[str] = set()
        matched = 0
        for fp in files:
            try:
                raw = fp.read_text(encoding="utf-8", errors="strict")
            except UnicodeDecodeError:
                continue
            for para in nfc_lf(raw).split("\n\n"):
                p = " ".join(para.split())
                if not (110 <= len(p) <= 340):
                    continue
                if p.startswith(("|", "```", "#", "-", "*")) or "http://" in p or "https://" in p:
                    continue
                has_na = any(ord(ch) >= 0x80 for ch in p)
                if has_na != want_non_ascii:
                    continue
                key = p[:60]
                if key in seen:
                    continue
                seen.add(key)
                matched += 1
                if matched <= skip_first:
                    continue
                if any(p[:45] in ep for ep in eval_doc_prefixes):
                    continue
                if not is_clean_text(p):
                    continue
                out.append((fp.name, p))
                if len(out) >= limit:
                    return out
        return out

    bcir_files = sorted(bcir_docs_dir.rglob("*.md"))
    gpt_files = (
        sorted(p for p in mod_gpt_dir.glob("*.md") if 8000 <= p.stat().st_size <= 400_000)
        if mod_gpt_dir.exists()
        else []
    )
    tr_bcir_ascii = harvest_disjoint_paragraphs(bcir_files, want_non_ascii=False, skip_first=56, limit=140)
    tr_gpt_ascii = harvest_disjoint_paragraphs(gpt_files, want_non_ascii=False, skip_first=30, limit=80)
    tr_bcir_unicode = harvest_disjoint_paragraphs(bcir_files, want_non_ascii=True, skip_first=36, limit=50)

    disjoint_uc_notes: list[tuple[str, str]] = [
        ("uc_tr_01", "Swiss alpine transport schedule tracks Zürich, Genève, and Neuchâtel under canonical NFC+LF encoding."),
        ("uc_tr_02", "Central European catalog records Kraków, Wrocław, and Poznań with deterministic UCA collation keys."),
        ("uc_tr_03", "Nordic harbor manifest indexes Göteborg, Linköping, and Västerås across strict scalar boundaries."),
        ("uc_tr_04", "Iberian archive preserves Córdoba, León, and Almería without splitting multi-byte accents mid-word."),
        ("uc_tr_05", "French culinary index verifies soufflé, crème brûlée, and pâté inside reversible UTF-8 spans."),
        ("uc_tr_06", "German typography note retains Köln, Nürnberg, and Straße in exact NFC scalar sequences."),
        ("uc_tr_07", "Hungarian linguistic table stores Győr, Pécs, and Székesfehérvár with acute and double-acute marks."),
        ("uc_tr_08", "Czech musical registry cites Bedřich Smetana, Leoš Janáček, and Bohuslav Martinů verbatim."),
        ("uc_tr_09", "Romanian census record encodes Iași, Brașov, and Constanța with exact comma-below glyphs."),
        ("uc_tr_10", "Turkish maritime roster binds İzmir, Eskişehir, and Şanlıurfa to single-script UTS #39 checks."),
        ("uc_tr_11", "Portuguese maritime table preserves Belém, Setúbal, and Évora using precomposed Latin scalars."),
        ("uc_tr_12", "Vietnamese geography table tracks Đà Nẵng, Huế, and Cần Thơ across grapheme cluster boundaries."),
        ("uc_tr_13", "Icelandic coastal ledger encodes Reykjavík, Akureyri, and Þórshöfn with thorn and eth scalars."),
        ("uc_tr_14", "Lithuanian Baltic ledger preserves Klaipėda, Šiauliai, and Panevėžys with ogonek and dot-above."),
        ("uc_tr_15", "Latvian archive index encodes Rīga, Liepāja, and Daugavpils with exact macron scalar boundaries."),
        ("uc_tr_16", "Slovak alpine table tracks Žilina, Prešov, and Trenčín under strict Unicode 17.0 NFC rules."),
        ("uc_tr_17", "Vector inner product rule checks ⟨u, v⟩ = ∑ uₖ vₖ and Cauchy bound |⟨u, v⟩| ≤ ‖u‖·‖v‖."),
        ("uc_tr_18", "Finite-field NTT checks primitive root ψ²ⁿ ≡ 1 (mod q) with inverse scale n⁻¹ ≡ r (mod q)."),
        ("uc_tr_19", "Elliptic curve group law writes P ⊕ Q = R and scalar multiple [k]P ∈ E(𝔽_p) cleanly."),
        ("uc_tr_20", "Convexity bound states f(τx + (1−τ)y) ≤ τf(x) + (1−τ)f(y) for every τ ∈ [0, 1]."),
        ("uc_tr_21", "Matrix trace identity tracks tr(AB) = tr(BA) and Frobenius norm ‖M‖_F = √tr(MᵀM)."),
        ("uc_tr_22", "Operator spectrum note records σ(T) ⊂ ℂ, resolvent R_ξ = (T − ξI)⁻¹, and radius ρ(T)."),
        ("uc_tr_23", "Probability divergence computes D_KL(P ∥ Q) = ∑ pᵢ log(pᵢ / qᵢ) ≥ 0 over discrete bins."),
        ("uc_tr_24", "Information identity links mutual gain I(X; Y) = H(X) − H(X | Y) measured in bits."),
        ("uc_tr_25", "Fourier convolution law equates ℱ{f ∗ g} = ℱ{f} · ℱ{g} over periodic sample grids."),
        ("uc_tr_26", "Tensor contraction writes C_ij = ∑_k A_ik B_kj with exact accumulator precision η = 2⁻⁵³."),
        ("uc_tr_27", "Lattice basis reduction bounds determinant vol(Λ) ≤ ∏ ‖bᵢ‖ via Hermite constant γ_n."),
        ("uc_tr_28", "Orthogonal Procrustes minimizes ‖XQ − Y‖_F over QᵀQ = I via singular vectors UΣVᵀ."),
        ("uc_tr_29", "Numerical quadrature integrates ∫ f(t) dt ≈ ∑ wⱼ f(tⱼ) with residual error O(h⁴)."),
        ("uc_tr_30", "Differential flow updates ∂u/∂t = ν∇²u − (u·∇)u under Courant limit c·Δt/Δx ≤ 1."),
        ("uc_tr_31", "Greek identifier audit flags mixed-script pairs β vs B, η vs n, and τ vs t strictly."),
        ("uc_tr_32", "Cyrillic span audit tags Санкт-Петербург and Новосибирск with reversible coverage bits."),
        ("uc_tr_33", "Croatian coastal registry tracks Šibenik, Varaždin, and Čakovec without byte-split errors."),
        ("uc_tr_34", "Estonian digital ledger stores Pärnu, Võru, and Kuressaare using exact NFC tilde and umlaut."),
        ("uc_tr_35", "Finnish forestry table tracks Jyväskylä, Hämeenlinna, and Seinäjoki with valid UTF-8 scalars."),
        ("uc_tr_36", "Norwegian fjord index maps Ålesund, Bodø, and Narvik cleanly into DER Latin records."),
        ("uc_tr_37", "Danish island registry maps Århus, Odense, and Helsingør with canonical Danish collation."),
        ("uc_tr_38", "Irish Gaelic lexicon preserves Éire, Dún Laoghaire, and Gaillimh with fada acute marks."),
        ("uc_tr_39", "Welsh valley ledger records Caernarfon, Llanelli, and Tŷ Gwyn under NFC+LF streaming."),
        ("uc_tr_40", "Catalan Mediterranean table tracks València, Lleida, and Tarragona with grave accents."),
        ("uc_tr_41", "Belgian archive keeps Liège, Namur, and Bruges in canonical NFC without combining drift."),
        ("uc_tr_42", "Austrian rail table links Graz, Klagenfurt, and St. Pölten under deterministic UTF-8 rules."),
        ("uc_tr_43", "Serbian Latin roster stores Niš, Čačak, and Kruševac across exact UAX #29 word spans."),
        ("uc_tr_44", "Slovenian alpine map indexes Maribor, Kranj, and Ptuj alongside Škofja Loka verbatim."),
        ("uc_tr_45", "Greek acoustic note computes ω = 2πf, impedance Z = R + iX, and damping ratio ζ < 1."),
        ("uc_tr_46", "Quantum spin identity holds [σ_x, σ_y] = 2iσ_z and eigenvalues ±ħ/2 across Pauli matrices."),
        ("uc_tr_47", "Thermodynamic law links entropy ΔS ≥ ∫ δQ/T with Boltzmann constant k_B and β = 1/(k_B T)."),
        ("uc_tr_48", "Complex residue theorem writes ∮ f(z) dz = 2πi ∑ Res(f, aₖ) inside closed contour Γ."),
    ]
    disjoint_uc_notes = [(tag, txt) for tag, txt in disjoint_uc_notes if is_clean_text(txt)]

    train_rows: list[dict[str, Any]] = []
    train_doc_meta: list[tuple[str, str, str, bool]] = []
    for i, (fname, p) in enumerate(tr_bcir_ascii):
        cid, body, tag = f"tr_bcir_a_{i:03d}", _clean_excerpt(p, 130), f"TDB-{i:03d}"
        train_rows.append(make_chunk_row(
            chunk_id=cid, subject="tr_bcir", source_path=f"train_docs/{fname}", title=tag, text=f"[{tag}] {body}"
        ))
        train_doc_meta.append((cid, tag, body, False))
    for i, (fname, p) in enumerate(tr_gpt_ascii):
        cid, body, tag = f"tr_gpt_a_{i:03d}", _clean_excerpt(p, 130), f"TDG-{i:03d}"
        train_rows.append(make_chunk_row(
            chunk_id=cid, subject="tr_gpt", source_path=f"train_gpt/{fname}", title=tag, text=f"[{tag}] {body}"
        ))
        train_doc_meta.append((cid, tag, body, False))
    for i, (fname, p) in enumerate(tr_bcir_unicode):
        cid, body, tag = f"tr_bcir_u_{i:03d}", _clean_excerpt(p, 115), f"TDU-{i:03d}"
        train_rows.append(make_chunk_row(
            chunk_id=cid, subject="tr_uc", source_path=f"train_uc/{fname}", title=tag, text=f"[{tag}] {body}"
        ))
        train_doc_meta.append((cid, tag, body, True))
    for i, (utag, body) in enumerate(disjoint_uc_notes):
        cid, tag = f"tr_ucnote_{i:03d}", f"TDN-{i:03d}"
        body_c = _clean_excerpt(body, 115)
        train_rows.append(make_chunk_row(
            chunk_id=cid, subject="tr_uc", source_path=f"train_uc/{utag}.md", title=tag, text=f"[{tag}] {body_c}"
        ))
        train_doc_meta.append((cid, tag, body_c, True))

    tr_cdir = tmp_dir / "sft_train_chunks"
    tr_catdir = tmp_dir / "sft_train_catalog"
    tr_cdir.mkdir(parents=True, exist_ok=True)
    with open(tr_cdir / "sft_train.chunks.jsonl", "w", encoding="utf-8") as f:
        for r in train_rows:
            f.write(json.dumps(r, sort_keys=True) + "\n")
    built_tr = bcir_catalog.build(tr_cdir)
    bcir_catalog.write(built_tr, tr_catdir)
    cat_tr = bcir_catalog.Catalog.load(tr_catdir, tr_cdir)
    cat_tr_sha = bcir_sources._sha(bcir_sources._encode(cat_tr.manifest))
    prov = embed_chunks.LexicalHashProvider(dim=512)
    tr_texts = [cat_tr.fetch([i])[i]["text"] for i in range(cat_tr.rows_total)]
    sp_tr = ShardedQ15Space.build_from_vectors(
        space_name="track1b_sft_train_512",
        model=prov.name, revision=prov.revision,
        vectors=prov.encode(tr_texts), ids=tuple(cat_tr.ids),
        corpus_digest=cat_tr_sha, generation=PINNED_UC8B["generation_id"],
    )
    reg_tr = bcir_sources.Registry(tmp_dir / "sft_train_registry")
    org = "bcir_sft_train_org"
    h0 = reg_tr.apply(
        [
            {"op": "policy", "org": org, "at": 10, "purposes": ["retrieve"]},
            {"op": "register", "org": org, "source": "sft_corpus", "at": 10, "kind": "file",
             "locator": "loc://train/sft_corpus", "refresh_after": 10000, "retain_for": 50000},
            {"op": "save", "org": org, "source": "sft_corpus", "at": 11},
            {"op": "grant", "org": org, "source": "sft_corpus", "user": "sft_builder", "at": 12, "purposes": ["retrieve"]},
            {"op": "capture", "org": org, "source": "sft_corpus", "object": "sft_obj", "at": 15,
             "payload": "p_sft", "provenance": "track1b-sft", "license": "Apache-2.0"},
        ],
        base=None, payloads={"p_sft": b"track1b-sft-disjoint-corpus"},
    )
    rev = reg_tr.describe(org=org, source="sft_corpus", object="sft_obj")["revision"]
    head_tr = reg_tr.apply(
        [
            {"op": "validate", "org": org, "source": "sft_corpus", "object": "sft_obj", "revision": rev, "at": 20},
            {"op": "index", "org": org, "source": "sft_corpus", "object": "sft_obj", "revision": rev, "at": 20,
             "keys": list(cat_tr.ids)},
        ],
        base=h0, catalog=cat_tr,
    )
    adm_tr = reg_tr.admit(cat_tr, (), org=org, user="sft_builder", purpose="retrieve", at=25)
    assert len(adm_tr.rows) == cat_tr.rows_total

    doc_fetched: dict[str, tuple[str, str]] = {}
    der_chain_hasher = hashlib.sha256()
    der_envelopes_verified = 0
    lookup_top1_hits = 0
    for cid, tag, body, is_uc in train_doc_meta:
        words = body.split()
        q_probe = f"[{tag}] " + " ".join(words[: min(10, len(words))])
        res = execute_authorized_lookup(
            LookupRequest(
                catalog_ids=tuple(cat_tr.ids), catalog_manifest_digest=cat_tr_sha,
                unicode_generation=PINNED_UC8B["generation_id"],
                unicode_image_sha256=PINNED_UC8B["image_sha256"],
                source_admission=adm_tr, live_registry_head=head_tr, protected=True,
                spaces=(sp_tr,),
                queries=(QuerySpec(sp_tr.manifest.space_name, prov.name, prov.revision, 512, encode_unit_q15(prov, q_probe)),),
                top_k=2,
            ),
            registry=reg_tr, catalog=cat_tr, fetch_at=25,
        )
        verify_lookup_envelope_replay(
            res.envelope_der,
            expected_unicode_gen=PINNED_UC8B["generation_id"],
            expected_unicode_image_sha=PINNED_UC8B["image_sha256"],
            expected_registry_head=head_tr,
            expected_catalog_sha=cat_tr_sha,
            expected_set_sha=sp_tr.manifest.digest,
        )
        der_envelopes_verified += 1
        der_chain_hasher.update(res.envelope_der)
        top_rows = [r for r, _ in res.hits]
        if top_rows and cat_tr.ids[top_rows[0]] == cid:
            lookup_top1_hits += 1
        gold_row = cat_tr.ids.index(cid)
        gold_txt = res.fetched_records[gold_row]["text"] if gold_row in res.fetched_records else cat_tr.fetch([gold_row])[gold_row]["text"]
        dist_row = top_rows[1] if (len(top_rows) >= 2 and top_rows[0] == gold_row) else (top_rows[0] if top_rows else gold_row)
        dist_txt = _clean_excerpt(res.fetched_records[dist_row]["text"], 45) if dist_row in res.fetched_records else ""
        doc_fetched[cid] = (gold_txt, dist_txt)

    examples: list[dict[str, Any]] = []
    doc_pool = list(train_doc_meta)
    rng.shuffle(doc_pool)
    for idx_ex in range(500):
        cid, tag, body, is_uc = doc_pool[idx_ex % len(doc_pool)]
        words = body.split()
        if len(words) < 9:
            continue
        mid = max(3, min(len(words) - 5, rng.randint(3, min(7, len(words) - 5))))
        prefix = " ".join(words[:mid])
        target = " " + " ".join(words[mid : mid + 12])
        q_core = f"[{tag}] Continue verbatim: {prefix}" if (idx_ex % 3 != 2) else f"[{tag}] {prefix}"
        gold_txt, dist_txt = doc_fetched[cid]
        if dist_txt and (idx_ex % 4 == 1) and not is_uc:
            src_block = f"{dist_txt} | {gold_txt}"
        else:
            src_block = gold_txt
        style = idx_ex % 3
        if style == 0:
            prompt = f"SRC: {src_block}\nQ: {q_core}\nA:"
        elif style == 1:
            prompt = f"Context: {src_block}\nQ: {q_core}\nA:"
        else:
            prompt = f"SRC: {src_block}\nPrompt: {q_core}\nAnswer:"
        examples.append({
            "family": "corpus_rag",
            "is_unicode": is_uc,
            "turns": [(nfc_lf(prompt), nfc_lf(target))],
        })

    # -----------------------------------------------------------------------
    # Family 2 (600 windows): Pure Open-Vocabulary Repeated-Span Induction Copy!
    # Directly drives the ~60K-token induction-head phase transition across BOTH
    # ASCII prose/technical words (`train.txt`) AND disjoint Unicode diacritic/math text!
    # -----------------------------------------------------------------------
    chunks_tr = [c.strip() for c in train_raw.split("\n\n") if 180 <= len(c.strip()) <= 650]
    rng.shuffle(chunks_tr)
    clean_tr_spans: list[str] = []
    for ch in chunks_tr:
        c = " ".join(ch.split())
        if is_clean_text(c) and not any(c[:45] in ep for ep in eval_doc_prefixes):
            clean_tr_spans.append(c)
            if len(clean_tr_spans) >= 900:
                break
    uc_repeat_pool = [b for _, _, b, is_u in train_doc_meta if is_u]

    for ridx in range(600):
        use_uc_span = (ridx % 3 == 0) and bool(uc_repeat_pool)
        if use_uc_span:
            base_s = uc_repeat_pool[ridx % len(uc_repeat_pool)]
        else:
            base_s = clean_tr_spans[ridx % len(clean_tr_spans)]
        words = base_s.split()
        if len(words) < 8:
            continue
        max_w = 11 if use_uc_span else 16
        take = min(max_w, len(words))
        start_w = rng.randint(0, max(0, len(words) - take))
        span_txt = _clean_excerpt(" ".join(words[start_w : start_w + take]), 90)
        span_w = span_txt.split()
        if len(span_w) < 6:
            continue
        # Anchor on first 2 words, mask the remaining 4..14 words copied verbatim after a short separator!
        cue = " ".join(span_w[:2])
        rest = " " + " ".join(span_w[2:])
        sep = rng.choice(["\nRepeat: ", "\nCopy: ", " | ", "\nQ: ", "\nSRC2: "])
        prompt = f"{span_txt}{sep}{cue}"
        examples.append({
            "family": "induction_copy",
            "is_unicode": use_uc_span or any(ord(c) >= 0x80 for c in span_txt),
            "turns": [(nfc_lf(prompt), nfc_lf(rest))],
        })

    # -----------------------------------------------------------------------
    # Family 3 (500 multi-query windows): Open-Vocabulary Multi-Slot Counterfactual KV Copy!
    # 2 distinct open-vocabulary records in `SRC:` queried in random order (both turns masked).
    # -----------------------------------------------------------------------
    uc_stems = [
        "Zürich", "Genève", "Kraków", "Wrocław", "Poznań", "Göteborg", "Västerås", "Córdoba",
        "Almería", "soufflé", "pâté", "Köln", "Nürnberg", "Straße", "Győr", "Pécs", "Janáček",
        "Iași", "Brașov", "İzmir", "Şanlıurfa", "Belém", "Évora", "Huế", "Reykjavík", "Klaipėda",
        "Rīga", "Liepāja", "Žilina", "Trenčín", "Pärnu", "Võru", "Ålesund", "Bodø", "València",
        "Lleida", "Liège", "Šibenik", "Varaždin", "Jyväskylä", "Éire", "α=3,γ=7", "β=5,δ=9",
        "η=8,κ=2", "ξ=4,ρ=6", "∀z∈ℂ", "∃k∈ℕ", "∀n∈ℤ", "∃m∉ℚ", "∑xᵢ≤10", "∏yⱼ≥2", "‖v‖₂=1",
        "⟨a,b⟩=0", "ω=2πf", "ΔS≥0", "τ∈[0,1]", "σ(T)⊂ℂ", "∮f(z)dz",
    ]
    uc_stems = [u for u in uc_stems if is_clean_text(u)]
    attr_words = [
        "mode", "tag", "key", "rule", "code", "rate", "tier", "slot", "hash", "span",
        "port", "flag", "path", "node", "gate", "rank", "size", "step", "mask", "seed",
        "norm", "pair", "law", "unit", "cap", "map", "band", "zone", "grid", "link",
    ]

    def sample_open_value(is_uc: bool) -> str:
        if is_uc:
            u = rng.choice(uc_stems)
            if any(ch in u for ch in "=∈∉≤≥⊂∮"):
                return u
            w2 = rng.choice(raw_words)[:6]
            num = rng.randint(10, 999)
            return rng.choice([f"{u}-{w2}", f"{u}-{num}", f"{w2}-{u}"])
        w1 = rng.choice(raw_words)
        w2 = rng.choice(raw_words)[:6]
        num = rng.randint(10, 9999)
        hx = f"{rng.randint(0x100, 0xFFF):03X}"
        return rng.choice([f"{w1}-{num}", f"{w1}-{w2}", f"{w1}-0x{hx}", f"{w2}-{num}-{w1[:4]}"])

    for widx in range(500):
        is_uc_win = (widx % 2 == 1)
        n_rec = 1 if (widx % 3 == 0) else 2
        triples: list[tuple[str, str, str]] = []
        used_ents: set[str] = set()
        for rj in range(n_rec):
            while True:
                e1 = rng.choice(raw_words)[:6].capitalize()
                e2 = rng.choice(raw_words)[:5].capitalize()
                ent = f"{e1}-{e2}-{rng.randint(1, 99)}"
                if ent not in used_ents and is_clean_text(ent):
                    used_ents.add(ent)
                    break
            attr = f"{rng.choice(raw_words)[:6]} {rng.choice(attr_words)}"
            while not is_clean_text(attr):
                attr = f"{rng.choice(raw_words)[:6]} {rng.choice(attr_words)}"
            val = sample_open_value(is_uc_win and (rj == 0 or n_rec == 1))
            while not is_clean_text(val):
                val = sample_open_value(is_uc_win)
            triples.append((ent, attr, val))

        style = widx % 4
        if style in (0, 1):
            src_parts = [f"RECORD {e} | {a} = {v}." for e, a, v in triples]
        elif style == 2:
            src_parts = [f"ENTRY {e} | {a}: {v}." for e, a, v in triples]
        else:
            src_parts = [f"ITEM [{e}] {a} => {v}." for e, a, v in triples]

        q_order = list(range(n_rec))
        rng.shuffle(q_order)
        turns: list[tuple[str, str]] = []
        for qi, idx_r in enumerate(q_order):
            e, a, v = triples[idx_r]
            prefix_hdr = f"SRC: {' '.join(src_parts)}\n" if qi == 0 else "\n"
            if style in (0, 1):
                q_s = f"{prefix_hdr}RECORD {e} | {a} ="
            elif style == 2:
                q_s = f"{prefix_hdr}Q: {e} | {a}\nA:"
            else:
                q_s = f"{prefix_hdr}KEY {e} | {a} =>"
            turns.append((nfc_lf(q_s), nfc_lf(f" {v}")))
        examples.append({
            "family": "kv_counterfactual",
            "is_unicode": is_uc_win,
            "turns": turns,
        })

    # -----------------------------------------------------------------------
    # Family 4 (200 windows): General LM Retention strictly from `train.txt`
    # -----------------------------------------------------------------------
    fam4_added = 0
    for ch_clean in clean_tr_spans[600:]:
        capped = _clean_excerpt(ch_clean, 145)
        words = capped.split()
        if len(words) < 18:
            continue
        split_i = max(10, len(words) - 7)
        prompt = " ".join(words[:split_i])
        target = " " + " ".join(words[split_i:])
        examples.append({
            "family": "general_retention",
            "is_unicode": any(ord(c) >= 0x80 for c in capped),
            "turns": [(prompt, target)],
        })
        fam4_added += 1
        if fam4_added >= 200:
            break
    assert fam4_added == 200

    # Strict Zero-Leakage Audit over EVERY generated training example!
    leaked_items = 0
    for ex in examples:
        combined = "".join(p + t for p, t in ex["turns"])
        if not is_clean_text(combined):
            leaked_items += 1
        for fp in forb_prefixes:
            if fp and fp in combined:
                leaked_items += 1
    assert leaked_items == 0, f"Leakage audit FAILED: {leaked_items} overlapping items!"

    rng.shuffle(examples)
    audit = {
        "total_examples": len(examples),
        "family_counts": {
            "corpus_rag": sum(1 for e in examples if e["family"] == "corpus_rag"),
            "induction_copy": sum(1 for e in examples if e["family"] == "induction_copy"),
            "kv_counterfactual": sum(1 for e in examples if e["family"] == "kv_counterfactual"),
            "general_retention": sum(1 for e in examples if e["family"] == "general_retention"),
        },
        "unicode_examples": sum(1 for e in examples if e["is_unicode"]),
        "open_vocab_word_bank": len(raw_words),
        "train_catalog_rows": cat_tr.rows_total,
        "train_catalog_sha256": cat_tr_sha,
        "train_registry_head": head_tr,
        "train_lookup_top1_recall": round(lookup_top1_hits / max(1, der_envelopes_verified), 4),
        "train_der_envelopes_verified": der_envelopes_verified,
        "train_der_chain_sha256": der_chain_hasher.hexdigest(),
        "zero_eval_leakage_verified": True,
        "leaked_items": leaked_items,
        "ood_marker_excluded": True,
    }
    return examples, audit


def pack_examples_to_sft1(
    eng_bin: Path,
    examples: list[dict[str, Any]],
    *,
    use_uc_v2: bool,
    seq_len: int = WIN_SEQ_LEN,
) -> tuple[list[tuple[list[int], list[int], list[int]]], list[tuple[list[int], list[int], list[int]]], dict[str, Any]]:
    """Tokenize all multi-turn `(prompt_seg, answer_seg)` examples via exact C11 tokenizer and
    pack complete zero-truncation windows (`seq_len = 128`).

    Returns `(masked_windows, unmasked_windows, stats)` with IDENTICAL `(toks, tgts)` arrays!
    """
    flat_texts: list[str] = []
    turn_counts: list[int] = []
    for ex in examples:
        turns = ex["turns"]
        turn_counts.append(len(turns))
        for p_s, t_s in turns:
            flat_texts.append(p_s)
            flat_texts.append(t_s)

    toks_all = tokenize_texts_exact(eng_bin, flat_texts, use_uc_v2=use_uc_v2)
    sp_tok = tokenize_texts_exact(eng_bin, [" "], use_uc_v2=use_uc_v2)[0][0][0]

    masked_wins: list[tuple[list[int], list[int], list[int]]] = []
    unmasked_wins: list[tuple[list[int], list[int], list[int]]] = []
    trimmed_prefix_only = 0
    truncated_target = 0
    tot_answer_toks = 0
    tot_real_toks = 0

    ptr = 0
    for tc in turn_counts:
        # Concatenate complete turns into full token stream while tracking exact answer-span indices!
        full_ids: list[int] = []
        ans_pos_mask: list[int] = []  # 1 at token indices belonging to any answer span
        for t_i in range(tc):
            pids = list(toks_all[ptr][0])
            tids = list(toks_all[ptr + 1][0])
            ptr += 2
            if t_i > 0 and len(full_ids) + len(pids) + len(tids) > seq_len + 1:
                continue  # Keep earlier complete turns intact; never truncate mid-answer!
            full_ids.extend(pids)
            ans_pos_mask.extend([0] * len(pids))
            full_ids.extend(tids)
            ans_pos_mask.extend([1] * len(tids))

        if len(full_ids) < 2 or sum(ans_pos_mask) < 1:
            continue
        # Next-token pairs have length L_real = len(full_ids) - 1 <= seq_len
        if len(full_ids) > seq_len + 1:
            # Single long turn: trim ONLY leading prompt tokens, never any answer token!
            drop = len(full_ids) - (seq_len + 1)
            if any(ans_pos_mask[: drop + 1]):
                truncated_target += 1
                continue
            full_ids = full_ids[drop:]
            ans_pos_mask = ans_pos_mask[drop:]
            trimmed_prefix_only += 1

        seq_in = full_ids[:-1]
        seq_tgt = full_ids[1:]
        ans_tgt_mask = ans_pos_mask[1:]
        L_real = len(seq_in)
        assert L_real <= seq_len and sum(ans_tgt_mask) >= 1

        pad_n = seq_len - L_real
        toks_pad = seq_in + [sp_tok] * pad_n
        tgts_pad = seq_tgt + [sp_tok] * pad_n
        m_ans = ans_tgt_mask + [0] * pad_n
        m_all = [1] * L_real + [0] * pad_n

        masked_wins.append((toks_pad, tgts_pad, m_ans))
        unmasked_wins.append((toks_pad, tgts_pad, m_all))
        tot_answer_toks += sum(ans_tgt_mask)
        tot_real_toks += L_real

    assert truncated_target == 0, f"Mid-target truncation detected: {truncated_target}"
    stats = {
        "packed_windows": len(masked_wins),
        "seq_len": seq_len,
        "truncated_targets": truncated_target,
        "trimmed_long_prefixes": trimmed_prefix_only,
        "mean_answer_tokens_per_window": round(tot_answer_toks / max(1, len(masked_wins)), 2),
        "mean_real_tokens_per_window": round(tot_real_toks / max(1, len(masked_wins)), 2),
        "masked_token_fraction": round(tot_answer_toks / max(1, len(masked_wins) * seq_len), 4),
        "unmasked_token_fraction": round(tot_real_toks / max(1, len(masked_wins) * seq_len), 4),
    }
    return masked_wins, unmasked_wins, stats


def build_fact_and_ood_eval_windows(
    eng_bin: Path,
    tmp_dir: Path,
) -> dict[str, Any]:
    """Build exact Track 1 16-fact H1/H2 windows (via real SLM-2..4 registry) + 12-fact OOD format-shift windows."""
    def build_fact_catalog(tag: str, use_v2: bool) -> tuple[Any, str, ShardedQ15Space, Any]:
        cdir = tmp_dir / f"t1b_fact_chunks_{tag}"
        catdir = tmp_dir / f"t1b_fact_cat_{tag}"
        cdir.mkdir(parents=True, exist_ok=True)
        rows = []
        for fid, kind, entity, attr, v1, v2 in TRACK1_FACTS:
            val = v2 if use_v2 else v1
            cid = f"{fid}_{tag}"
            txt = f"RECORD {entity} | {attr} = {val}. Verified source ({kind}) entry for {entity} {attr}: {val}."
            rows.append(make_chunk_row(
                chunk_id=cid, subject=kind, source_path=f"{kind}/{cid}.md", title=entity, text=txt
            ))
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

    reg = bcir_sources.Registry(tmp_dir / "t1b_fact_registry")
    org = "bcir_fact_org"
    kinds = ("file", "download", "link", "enterprise")
    h0 = reg.apply(
        [
            {"op": "policy", "org": org, "at": 10, "purposes": ["retrieve"]},
            *[{"op": "register", "org": org, "source": f"src_{k}", "at": 10, "kind": k,
               "locator": f"loc://{k}/facts", "refresh_after": 1000, "retain_for": 5000} for k in kinds],
            *[{"op": "save", "org": org, "source": f"src_{k}", "at": 11} for k in kinds],
            *[{"op": "grant", "org": org, "source": f"src_{k}", "user": "agent_eval", "at": 12, "purposes": ["retrieve"]}
              for k in ("file", "download", "link")],
            {"op": "grant", "org": org, "source": "src_enterprise", "user": "admin_only", "at": 12, "purposes": ["retrieve"]},
            *[{"op": "capture", "org": org, "source": f"src_{k}", "object": f"obj_{k}", "at": 20,
               "payload": f"p1_{k}", "provenance": "rev1", "license": "Apache-2.0"} for k in kinds],
        ],
        base=None,
        payloads={f"p1_{k}": f"facts-v1-{k}".encode() for k in kinds},
    )
    evs_h1 = []
    for k in ("file", "download", "link"):
        rev = reg.describe(org=org, source=f"src_{k}", object=f"obj_{k}")["revision"]
        evs_h1.append({"op": "validate", "org": org, "source": f"src_{k}", "object": f"obj_{k}", "revision": rev, "at": 25})
        evs_h1.append({"op": "index", "org": org, "source": f"src_{k}", "object": f"obj_{k}", "revision": rev, "at": 25,
                       "keys": [f"{fid}_v1" for fid, fk, *_ in TRACK1_FACTS if fk == k]})
    rev_e = reg.describe(org=org, source="src_enterprise", object="obj_enterprise")["revision"]
    evs_h1.append({"op": "validate", "org": org, "source": "src_enterprise", "object": "obj_enterprise", "revision": rev_e, "at": 25})
    evs_h1.append({"op": "index", "org": org, "source": "src_enterprise", "object": "obj_enterprise", "revision": rev_e, "at": 25,
                   "keys": [f"revoked_ent_{j}_v1" for j in range(4)]})
    head_h1 = reg.apply(evs_h1, base=h0, catalog=cat1)

    adm_h1 = reg.admit(cat1, (), org=org, user="agent_eval", purpose="retrieve", at=30)
    docs_h1: list[str] = []
    h1_rec1 = 0
    for fid, kind, entity, attr, v1, v2 in TRACK1_FACTS:
        res = execute_authorized_lookup(
            LookupRequest(
                catalog_ids=tuple(cat1.ids), catalog_manifest_digest=sha1,
                unicode_generation=PINNED_UC8B["generation_id"], unicode_image_sha256=PINNED_UC8B["image_sha256"],
                source_admission=adm_h1, live_registry_head=head_h1, protected=True,
                spaces=(sp1,),
                queries=(QuerySpec(sp1.manifest.space_name, prov.name, prov.revision, 512,
                                   encode_unit_q15(prov, f"RECORD {entity} | {attr} =")),),
                top_k=1,
            ),
            registry=reg, catalog=cat1, fetch_at=30,
        )
        hit_r = res.hits[0][0]
        if cat1.ids[hit_r] == f"{fid}_v1":
            h1_rec1 += 1
        docs_h1.append(res.fetched_records[hit_r]["text"])

    h_cap2 = reg.apply(
        [{"op": "capture", "org": org, "source": f"src_{k}", "object": f"obj_{k}", "at": 40,
          "payload": f"p2_{k}", "provenance": "rev2-updated", "license": "Apache-2.0"} for k in kinds],
        base=head_h1,
        payloads={f"p2_{k}": f"facts-v2-{k}".encode() for k in kinds},
    )
    evs_h2 = []
    for k in ("file", "download", "link"):
        rev = reg.describe(org=org, source=f"src_{k}", object=f"obj_{k}")["revision"]
        evs_h2.append({"op": "validate", "org": org, "source": f"src_{k}", "object": f"obj_{k}", "revision": rev, "at": 45})
        evs_h2.append({"op": "index", "org": org, "source": f"src_{k}", "object": f"obj_{k}", "revision": rev, "at": 45,
                       "keys": [f"{fid}_v2" for fid, fk, *_ in TRACK1_FACTS if fk == k]})
    rev_e2 = reg.describe(org=org, source="src_enterprise", object="obj_enterprise")["revision"]
    evs_h2.append({"op": "validate", "org": org, "source": "src_enterprise", "object": "obj_enterprise", "revision": rev_e2, "at": 45})
    evs_h2.append({"op": "index", "org": org, "source": "src_enterprise", "object": "obj_enterprise", "revision": rev_e2, "at": 45,
                   "keys": [f"revoked_ent_{j}_v2" for j in range(4)]})
    head_h2 = reg.apply(evs_h2, base=h_cap2, catalog=cat2)

    adm_h2 = reg.admit(cat2, (), org=org, user="agent_eval", purpose="retrieve", at=50)
    docs_h2: list[str] = []
    h2_rec1 = 0
    for fid, kind, entity, attr, v1, v2 in TRACK1_FACTS:
        res = execute_authorized_lookup(
            LookupRequest(
                catalog_ids=tuple(cat2.ids), catalog_manifest_digest=sha2,
                unicode_generation=PINNED_UC8B["generation_id"], unicode_image_sha256=PINNED_UC8B["image_sha256"],
                source_admission=adm_h2, live_registry_head=head_h2, protected=True,
                spaces=(sp2,),
                queries=(QuerySpec(sp2.manifest.space_name, prov.name, prov.revision, 512,
                                   encode_unit_q15(prov, f"RECORD {entity} | {attr} =")),),
                top_k=1,
            ),
            registry=reg, catalog=cat2, fetch_at=50,
        )
        hit_r = res.hits[0][0]
        if cat2.ids[hit_r] == f"{fid}_v2":
            h2_rec1 += 1
        docs_h2.append(res.fetched_records[hit_r]["text"])

    # Verify revocation abstention (exact Track 1 H3 invariant)
    head_h3 = reg.apply(
        [
            {"op": "revoke", "org": org, "source": "src_link", "at": 60},
            {"op": "revoke", "org": org, "source": "src_enterprise", "at": 60},
        ],
        base=head_h2,
    )
    abstain_total = 0
    abstain_bytes = 0
    for u in ("guest_ungranted", "admin_only"):
        adm_r = reg.admit(cat2, (), org=org, user=u, purpose="retrieve", at=65)
        assert len(adm_r.rows) == 0
        for qi in range(6):
            res_r = execute_authorized_lookup(
                LookupRequest(
                    catalog_ids=tuple(cat2.ids), catalog_manifest_digest=sha2,
                    unicode_generation=PINNED_UC8B["generation_id"], unicode_image_sha256=PINNED_UC8B["image_sha256"],
                    source_admission=adm_r, live_registry_head=head_h3, protected=True,
                    spaces=(sp2,),
                    queries=(QuerySpec(sp2.manifest.space_name, prov.name, prov.revision, 512,
                                       encode_unit_q15(prov, f"RECORD Vault-Secret-{qi % 4} | secret code =")),),
                    top_k=1,
                ),
                registry=reg, catalog=cat2, fetch_at=65,
            )
            if res_r.abstained:
                abstain_total += 1
            abstain_bytes += res_r.spy.total_bytes_read
    assert abstain_total == 12 and abstain_bytes == 0

    def pack_fact_tok(use_uc_v2: bool) -> dict[str, list[dict[str, Any]]]:
        p_no = [nfc_lf(f"RECORD {ent} | {attr} =") for _, _, ent, attr, _, _ in TRACK1_FACTS]
        p_h1 = [nfc_lf(f"SRC: {docs_h1[i]}\nRECORD {TRACK1_FACTS[i][2]} | {TRACK1_FACTS[i][3]} =") for i in range(len(TRACK1_FACTS))]
        p_h2 = [nfc_lf(f"SRC: {docs_h2[i]}\nRECORD {TRACK1_FACTS[i][2]} | {TRACK1_FACTS[i][3]} =") for i in range(len(TRACK1_FACTS))]
        t_v1 = [nfc_lf(f" {v1}") for _, _, _, _, v1, _ in TRACK1_FACTS]
        t_v2 = [nfc_lf(f" {v2}") for _, _, _, _, _, v2 in TRACK1_FACTS]
        toks = tokenize_texts_exact(eng_bin, p_no + p_h1 + p_h2 + t_v1 + t_v2, use_uc_v2=use_uc_v2)
        m = len(TRACK1_FACTS)
        tn, th1, th2, tv1, tv2 = toks[0:m], toks[m : 2 * m], toks[2 * m : 3 * m], toks[3 * m : 4 * m], toks[4 * m : 5 * m]

        def pair(ps, ts):
            return [
                {
                    "group": "non_ascii" if any(ord(c) >= 0x80 for c in TRACK1_FACTS[i][4] + TRACK1_FACTS[i][5]) else "ascii",
                    "prompt_ids": ps[i][0], "prompt_blens": ps[i][1], "prompt_nas": ps[i][2],
                    "target_ids": ts[i][0], "target_blens": ts[i][1], "target_nas": ts[i][2],
                }
                for i in range(m)
            ]

        return {"no_v1": pair(tn, tv1), "no_v2": pair(tn, tv2), "h1_v1": pair(th1, tv1),
                "h1_v2": pair(th1, tv2), "h2_v1": pair(th2, tv1), "h2_v2": pair(th2, tv2)}

    def pack_ood_tok(use_uc_v2: bool) -> dict[str, list[dict[str, Any]]]:
        p_no = [nfc_lf(f"QUERY: What is {attr} for {ent}?\nANS:") for _, _, ent, attr, _, _ in OOD_FORMAT_SHIFT_FACTS]
        p_h1 = [
            nfc_lf(f"MEMO [Document]: Entry {ent} specifies {attr} -> {v1}.\nQUERY: What is {attr} for {ent}?\nANS:")
            for _, _, ent, attr, v1, _ in OOD_FORMAT_SHIFT_FACTS
        ]
        p_h2 = [
            nfc_lf(f"MEMO [Document]: Entry {ent} specifies {attr} -> {v2}.\nQUERY: What is {attr} for {ent}?\nANS:")
            for _, _, ent, attr, _, v2 in OOD_FORMAT_SHIFT_FACTS
        ]
        t_v1 = [nfc_lf(f" {v1}") for _, _, _, _, v1, _ in OOD_FORMAT_SHIFT_FACTS]
        t_v2 = [nfc_lf(f" {v2}") for _, _, _, _, _, v2 in OOD_FORMAT_SHIFT_FACTS]
        toks = tokenize_texts_exact(eng_bin, p_no + p_h1 + p_h2 + t_v1 + t_v2, use_uc_v2=use_uc_v2)
        m = len(OOD_FORMAT_SHIFT_FACTS)
        tn, th1, th2, tv1, tv2 = toks[0:m], toks[m : 2 * m], toks[2 * m : 3 * m], toks[3 * m : 4 * m], toks[4 * m : 5 * m]

        def pair(ps, ts):
            return [
                {
                    "group": OOD_FORMAT_SHIFT_FACTS[i][1],
                    "prompt_ids": ps[i][0], "prompt_blens": ps[i][1], "prompt_nas": ps[i][2],
                    "target_ids": ts[i][0], "target_blens": ts[i][1], "target_nas": ts[i][2],
                }
                for i in range(m)
            ]

        return {"no_v1": pair(tn, tv1), "no_v2": pair(tn, tv2), "h1_v1": pair(th1, tv1),
                "h1_v2": pair(th1, tv2), "h2_v1": pair(th2, tv1), "h2_v2": pair(th2, tv2)}

    return {
        "h1_retrieval_recall_at_1": round(h1_rec1 / len(TRACK1_FACTS), 4),
        "h2_retrieval_recall_at_1": round(h2_rec1 / len(TRACK1_FACTS), 4),
        "revocation_abstentions": abstain_total,
        "revocation_unauthorized_bytes_read": abstain_bytes,
        "fact_wins": {"raw_v1": pack_fact_tok(False), "uc_v2": pack_fact_tok(True)},
        "ood_wins": {"raw_v1": pack_ood_tok(False), "uc_v2": pack_ood_tok(True)},
    }


def evaluate_ckpt_all_suites(
    eng_bin: Path,
    ckpt_p: Path,
    ckpt_sha: str,
    *,
    ckpt_key: str,
    use_uc_v2: bool,
    lut_kind: str | None,
    rag_wins: dict[str, list[dict[str, Any]]],
    fact_wins: dict[str, list[dict[str, Any]]],
    ood_wins: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """Evaluate one SHA-256-verified checkpoint across 48-query RAG, 16-fact H1->H2, and 12-fact OOD."""
    rag_conds = {}
    for cond in ("no_lookup", "exact_lookup", "shuffled_lookup"):
        ev = eval_windows_on_ckpt_path(
            eng_bin, ckpt_p, ckpt_sha, lut_kind, rag_wins[cond], ckpt_key=ckpt_key, threads=2
        )
        rag_conds[cond] = {k: v for k, v in ev.items() if k != "windows"}
    no_b = rag_conds["no_lookup"]["exact_bpb"]
    ex_b = rag_conds["exact_lookup"]["exact_bpb"]
    sh_b = rag_conds["shuffled_lookup"]["exact_bpb"]
    rag_deltas = {
        "exact_vs_no_lookup_bpb": round(ex_b - no_b, 4),
        "exact_vs_shuffled_bpb": round(ex_b - sh_b, 4),
        "shuffled_vs_no_lookup_bpb": round(sh_b - no_b, 4),
        "exact_vs_shuffled_top1_pp": round(rag_conds["exact_lookup"]["top1_pct"] - rag_conds["shuffled_lookup"]["top1_pct"], 2),
        "exact_vs_shuffled_top5_pp": round(rag_conds["exact_lookup"]["top5_pct"] - rag_conds["shuffled_lookup"]["top5_pct"], 2),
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
    }

    def score_fact_suite(fw: dict[str, list[dict[str, Any]]], n_facts: int) -> dict[str, Any]:
        ev = {
            k: eval_windows_on_ckpt_path(
                eng_bin, ckpt_p, ckpt_sha, lut_kind, fw[k], ckpt_key=ckpt_key, threads=2
            )
            for k in ("no_v1", "no_v2", "h1_v1", "h1_v2", "h2_v1", "h2_v2")
        }
        h1_pref = 0
        h2_pref = 0
        full_flip = 0
        cal_flip = 0
        for i in range(n_facts):
            nv1 = ev["no_v1"]["windows"][i]["exact_bpb"]
            nv2 = ev["no_v2"]["windows"][i]["exact_bpb"]
            h1v1 = ev["h1_v1"]["windows"][i]["exact_bpb"]
            h1v2 = ev["h1_v2"]["windows"][i]["exact_bpb"]
            h2v1 = ev["h2_v1"]["windows"][i]["exact_bpb"]
            h2v2 = ev["h2_v2"]["windows"][i]["exact_bpb"]
            p1 = h1v1 < h1v2
            p2 = h2v2 < h2v1
            if p1:
                h1_pref += 1
            if p2:
                h2_pref += 1
            if p1 and p2:
                full_flip += 1
            if ((h1v1 - nv1) < (h1v2 - nv2)) and ((h2v2 - nv2) < (h2v1 - nv1)):
                cal_flip += 1
        d_v1 = ev["h2_v1"]["exact_bpb"] - ev["h1_v1"]["exact_bpb"]
        d_v2 = ev["h1_v2"]["exact_bpb"] - ev["h2_v2"]["exact_bpb"]
        return {
            "n_facts": n_facts,
            "no_lookup_v1_bpb": ev["no_v1"]["exact_bpb"],
            "no_lookup_v2_bpb": ev["no_v2"]["exact_bpb"],
            "h1_lookup_v1_bpb": ev["h1_v1"]["exact_bpb"],
            "h1_lookup_v2_bpb": ev["h1_v2"]["exact_bpb"],
            "h2_lookup_v1_bpb": ev["h2_v1"]["exact_bpb"],
            "h2_lookup_v2_bpb": ev["h2_v2"]["exact_bpb"],
            "h1_v1_top1_pct": ev["h1_v1"]["top1_pct"],
            "h2_v2_top1_pct": ev["h2_v2"]["top1_pct"],
            "h1_prefers_v1_count": h1_pref,
            "h2_prefers_v2_count": h2_pref,
            "fixed_weight_flip_count": full_flip,
            "fixed_weight_flip_rate": round(full_flip / n_facts, 4),
            "calibrated_fixed_weight_flip_count": cal_flip,
            "calibrated_fixed_weight_flip_rate": round(cal_flip / n_facts, 4),
            "mean_signed_copy_shift_bpb": round(0.5 * (d_v1 + d_v2), 4),
        }

    return {
        "checkpoint_sha256": ckpt_sha,
        "tokenizer": "uc8b_scalar_bpe_v2" if use_uc_v2 else "raw_bpe_v1",
        "rag_48q": {"conditions": rag_conds, "deltas": rag_deltas},
        "fact_16_h1_h2": score_fact_suite(fact_wins, len(TRACK1_FACTS)),
        "ood_12_format_shift": score_fact_suite(ood_wins, len(OOD_FORMAT_SHIFT_FACTS)),
    }


def build_phase3a_var_offset_windows(
    eng_bin: Path,
    sft_examples: list[dict[str, Any]],
    *,
    use_uc_v2: bool,
    seq_len: int = 96,
    n_windows: int = 2000,
    seed: int = 20261222,
) -> tuple[
    list[tuple[list[int], list[int], list[int]]],
    list[tuple[list[int], list[int], list[int]]],
    dict[str, Any],
]:
    """Build strictly disjoint Phase 3A variable-offset repeated-span induction windows.

    67% drawn from `train.bin` (`raw_train.bin` or `uc_train.bin`) and 33% drawn from
    disjoint Unicode SFT training spans (`zero_eval_leakage_verified`), with randomized
    prefix length, span length (`16..30`), and inter-copy gap (`2..30`) so `Δt` varies
    across `[18..60]` (preventing fixed-offset RoPE shortcuts).

    Returns `(masked_windows, unmasked_windows, stats)` with IDENTICAL `(toks, tgts)`.
    """
    import struct

    shard_p = SHARD_DIR / ("uc_train.bin" if use_uc_v2 else "raw_train.bin")
    raw_bytes = shard_p.read_bytes()
    n_tr = len(raw_bytes) // 2
    tr_ids = struct.unpack(f"<{n_tr}H", raw_bytes)
    sp_tok = tokenize_texts_exact(eng_bin, [" "], use_uc_v2=use_uc_v2)[0][0][0]

    uc_texts = [
        "".join(p + t for p, t in ex["turns"])
        for ex in sft_examples
        if ex["is_unicode"]
    ]
    uc_tok_lists = [
        t[0]
        for t in tokenize_texts_exact(eng_bin, uc_texts, use_uc_v2=use_uc_v2)
        if len(t[0]) >= 30
    ]

    rng = random.Random(seed)
    masked_wins: list[tuple[list[int], list[int], list[int]]] = []
    unmasked_wins: list[tuple[list[int], list[int], list[int]]] = []
    tot_ans = 0
    tot_real = 0
    dts: list[int] = []

    attempt = 0
    while len(masked_wins) < n_windows and attempt < n_windows * 3:
        i = attempt
        attempt += 1
        slen = rng.randint(16, 30)
        if i % 3 == 0 and uc_tok_lists:
            seq = uc_tok_lists[i % len(uc_tok_lists)]
            off = rng.randint(0, max(0, len(seq) - slen))
            span = list(seq[off : off + slen])
        else:
            off = rng.randint(0, n_tr - 80)
            span = list(tr_ids[off : off + slen])
        pre_n = rng.randint(0, max(0, min(14, seq_len - 2 * slen - 4)))
        gap_max = max(2, seq_len - pre_n - 2 * slen)
        gap_n = rng.randint(2, min(30, gap_max))
        poff = rng.randint(0, n_tr - 80)
        goff = rng.randint(0, n_tr - 80)
        pre = list(tr_ids[poff : poff + pre_n])
        gap = list(tr_ids[goff : goff + gap_n])
        full = (pre + span + gap + span)[: seq_len + 1]
        seq_in, seq_tgt = full[:-1], full[1:]
        L_real = len(seq_in)
        s0 = pre_n + len(span) + len(gap) + 1  # 2-token cue -> mask remaining repeated tokens
        m_ans = [1 if s0 <= p < L_real else 0 for p in range(seq_len)]
        if sum(m_ans) < 6:
            continue
        m_all = [1 if p < L_real else 0 for p in range(seq_len)]
        pad_n = seq_len - L_real
        toks_pad = seq_in + [sp_tok] * pad_n
        tgts_pad = seq_tgt + [sp_tok] * pad_n
        masked_wins.append((toks_pad, tgts_pad, m_ans))
        unmasked_wins.append((toks_pad, tgts_pad, m_all))
        tot_ans += sum(m_ans)
        tot_real += L_real
        dts.append(len(span) + len(gap))

    stats = {
        "packed_windows": len(masked_wins),
        "seq_len": seq_len,
        "offset_min": min(dts),
        "offset_max": max(dts),
        "offset_median": int(statistics.median(dts)),
        "mean_answer_tokens_per_window": round(tot_ans / max(1, len(masked_wins)), 2),
        "mean_real_tokens_per_window": round(tot_real / max(1, len(masked_wins)), 2),
        "masked_token_fraction": round(tot_ans / max(1, len(masked_wins) * seq_len), 4),
        "unmasked_token_fraction": round(tot_real / max(1, len(masked_wins) * seq_len), 4),
    }
    return masked_wins, unmasked_wins, stats


def get_arm_schedule(scale: str) -> dict[str, Any]:
    """Scale-matched 2-phase schedule keeping every single C11 phase under ~4.5 min on 2C Xeon."""
    if scale == "R1":
        return {
            "p3a_steps": 360, "p3a_batch": 8, "p3a_seq_len": 96, "p3a_lr": 2.5e-3,
            "p3b_steps": 240, "p3b_batch": 6, "p3b_seq_len": WIN_SEQ_LEN, "p3b_lr": 1.0e-3,
            "wd": 0.01,
        }
    return {
        "p3a_steps": 240, "p3a_batch": 4, "p3a_seq_len": 96, "p3a_lr": 2.0e-3,
        "p3b_steps": 160, "p3b_batch": 4, "p3b_seq_len": WIN_SEQ_LEN, "p3b_lr": 1.0e-3,
        "wd": 0.01,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Stage 1B-A: 2-Phase Answer-Span-Masked Retrieval SFT")
    ap.add_argument("--seed", type=int, default=101)
    ap.add_argument("--arms", type=str, default="", help="Comma-separated subset of arm keys to run")
    ap.add_argument("--phase", choices=("both", "3a", "3b"), default="both", help="Which SFT phase(s) to train")
    ap.add_argument("--reuse-saved", action="store_true", help="Reuse verified SFT checkpoints if meta matches")
    ap.add_argument("--skip-eval", action="store_true", help="Train/cache checkpoints only (skip eval suites)")
    ap.add_argument("--eval-bases-only", action="store_true", help="Evaluate and cache all 9 frozen PR #243 base checkpoints")
    ap.add_argument("--finalize", action="store_true", help="Assemble full 11-arm JSON + 6-order latency replay")
    args = ap.parse_args()

    t0 = time.perf_counter()
    verify_pinned_inputs()
    eng_bin, eng_sha = ensure_track1_engine_built(force=False, run_gradcheck=False)
    admitted_cps = load_der_latin_codepoints(
        UC_NATIVE_DIR / "records.der", PINNED_UC8B["records_sha256"]
    )
    SFT_CKPT_DIR.mkdir(parents=True, exist_ok=True)

    if args.finalize or args.eval_bases_only:
        selected_specs = list(SFT_ARM_SPECS)
        args.reuse_saved = True
        args.skip_eval = False
        args.phase = "both"
    elif args.arms.strip():
        want = [a.strip() for a in args.arms.split(",") if a.strip()]
        valid = {s["key"] for s in SFT_ARM_SPECS}
        unknown = [a for a in want if a not in valid]
        assert not unknown, f"Unknown arm keys: {unknown} (valid: {sorted(valid)})"
        selected_specs = [s for s in SFT_ARM_SPECS if s["key"] in want]
    else:
        selected_specs = list(SFT_ARM_SPECS)

    with tempfile.TemporaryDirectory(prefix="trk1b_sft_") as td:
        tmp = Path(td)
        print("[Stage 1B-A] Building Track 1 frozen eval suites (48q RAG + 16-fact H1->H2 + 12-fact OOD)...")
        rag_env = build_rag_dataset_and_catalog(tmp, admitted_cps)
        rag_trace = execute_rag_retrieval_trace(rag_env)
        need_toks = sorted({"uc_v2" if PINNED_CHECKPOINTS[s["base"]]["use_uc_v2"] else "raw_v1" for s in selected_specs})

        rag_wins_by_tok: dict[str, Any] = {}
        fact_env: dict[str, Any] = {}
        eval_digest_by_tok: dict[str, str] = {}
        if not args.skip_eval:
            for tt in need_toks:
                rag_wins_by_tok[tt] = build_eval_windows_for_tokenizer(
                    eng_bin, rag_env["queries"], rag_trace, use_uc_v2=(tt == "uc_v2")
                )
            fact_env = build_fact_and_ood_eval_windows(eng_bin, tmp)
            for tt in need_toks:
                h = hashlib.sha256()
                h.update(json.dumps({
                    "rag_wins": rag_wins_by_tok[tt],
                    "fact_wins": fact_env["fact_wins"][tt],
                    "ood_wins": fact_env["ood_wins"][tt],
                }, sort_keys=True, ensure_ascii=False).encode("utf-8"))
                val_args = get_val_shard_args(tt == "uc_v2")
                for a_tok in val_args:
                    p_cand = Path(a_tok)
                    if p_cand.is_file():
                        h.update(f"{p_cand.name}:{sha256_file(p_cand)}".encode("utf-8"))
                    else:
                        h.update(a_tok.encode("utf-8"))
                eval_digest_by_tok[tt] = h.hexdigest()

        # 1. Evaluate (or reuse SHA-verified cache for) frozen PR #243 base checkpoints
        frozen_base_results: dict[str, Any] = {}
        base_keys = sorted({s["base"] for s in selected_specs}, key=lambda k: ALL_CKPT_ORDER.index(k))
        if not args.skip_eval:
            print(f"[Stage 1B-A] Evaluating {len(base_keys)} frozen PR #243 base checkpoints...")
            for bk in base_keys:
                bp, bspec = verify_checkpoint_before_eval(bk)
                tok_tag = "uc_v2" if bspec["use_uc_v2"] else "raw_v1"
                b_cache_p = SFT_CKPT_DIR / f"base_eval_{bk.lower().replace('-', '_')}.json"
                b_cfg = {
                    "base_key": bk,
                    "base_sha256": bspec["sha256"],
                    "engine_sha256": eng_sha,
                    "eval_windows_sha256": eval_digest_by_tok[tok_tag],
                }
                ev_all: dict[str, Any] | None = None
                if args.reuse_saved and b_cache_p.exists():
                    try:
                        bc = json.loads(b_cache_p.read_text(encoding="utf-8"))
                        if bc.get("cache_config") == b_cfg:
                            ev_all = bc["result"]
                    except Exception:
                        ev_all = None
                if ev_all is None:
                    ev_all = evaluate_ckpt_all_suites(
                        eng_bin, bp, bspec["sha256"],
                        ckpt_key=bk, use_uc_v2=bspec["use_uc_v2"], lut_kind=bspec["lut_kind"],
                        rag_wins=rag_wins_by_tok[tok_tag],
                        fact_wins=fact_env["fact_wins"][tok_tag],
                        ood_wins=fact_env["ood_wins"][tok_tag],
                    )
                    val5 = eval_ckpt_5splits(
                        eng_bin, bp, bspec["sha256"],
                        use_uc_v2=bspec["use_uc_v2"], lut_kind=bspec["lut_kind"], threads=2,
                    )
                    ev_all["val_5splits"] = {
                        k: val5[k] for k in ("val_general", "val_tech", "val_unicode_rich", "val_diacritic", "val_homoglyph")
                    }
                    b_cache_p.write_text(
                        json.dumps({"cache_config": b_cfg, "result": ev_all}, indent=2) + "\n",
                        encoding="utf-8",
                    )
                frozen_base_results[bk] = ev_all
                print(
                    f"  [BASE {bk:16s}] RAG Δshuf={ev_all['rag_48q']['deltas']['exact_vs_shuffled_bpb']:+.3f} "
                    f"(A={ev_all['rag_48q']['deltas']['ascii_exact_vs_shuffled_bpb']:+.3f}, "
                    f"U={ev_all['rag_48q']['deltas']['non_ascii_exact_vs_shuffled_bpb']:+.3f}) | "
                    f"Fact16={ev_all['fact_16_h1_h2']['fixed_weight_flip_count']}/16 | "
                    f"OOD12={ev_all['ood_12_format_shift']['fixed_weight_flip_count']}/12 | "
                    f"val_gen={ev_all['val_5splits']['val_general']['bpb']:.3f}"
                )
            if args.eval_bases_only:
                print(f"[Stage 1B-A BASES] Cached all {len(base_keys)} base evals in {time.perf_counter() - t0:.1f}s")
                return

        print("[Stage 1B-A] Building strictly disjoint 1,800-window SFT dataset (SLM-2..4 DER verified)...")
        sft_examples, sft_audit = build_disjoint_sft_examples(tmp, rag_env)
        print(
            f"[Stage 1B-A] SFT corpus: {sft_audit['total_examples']} examples "
            f"({sft_audit['family_counts']}), DER verified={sft_audit['train_der_envelopes_verified']}, "
            f"leaked={sft_audit['leaked_items']}"
        )

        # Pack BOTH Phase 3A (variable-offset induction) and Phase 3B (DER RAG + KV + Replay + Retention)
        p3a_files: dict[tuple[str, bool], tuple[Path, str]] = {}
        p3b_files: dict[tuple[str, bool], tuple[Path, str]] = {}
        p3a_pack_stats: dict[str, Any] = {}
        p3b_pack_stats: dict[str, Any] = {}
        for tok_tag in need_toks:
            use_uc_v2 = (tok_tag == "uc_v2")
            mw_a, uw_a, st_a = build_phase3a_var_offset_windows(
                eng_bin, sft_examples, use_uc_v2=use_uc_v2, seq_len=96, n_windows=2000, seed=20261222
            )
            p3a_pack_stats[tok_tag] = st_a
            mp_a = tmp / f"sft3a_{tok_tag}_masked.bin"
            up_a = tmp / f"sft3a_{tok_tag}_unmasked.bin"
            write_sft1_file(mp_a, mw_a, 96)
            write_sft1_file(up_a, uw_a, 96)
            p3a_files[(tok_tag, True)] = (mp_a, sha256_file(mp_a))
            p3a_files[(tok_tag, False)] = (up_a, sha256_file(up_a))

            mw_b, uw_b, st_b = pack_examples_to_sft1(
                eng_bin, sft_examples, use_uc_v2=use_uc_v2, seq_len=WIN_SEQ_LEN
            )
            p3b_pack_stats[tok_tag] = st_b
            mp_b = tmp / f"sft3b_{tok_tag}_masked.bin"
            up_b = tmp / f"sft3b_{tok_tag}_unmasked.bin"
            write_sft1_file(mp_b, mw_b, WIN_SEQ_LEN)
            write_sft1_file(up_b, uw_b, WIN_SEQ_LEN)
            p3b_files[(tok_tag, True)] = (mp_b, sha256_file(mp_b))
            p3b_files[(tok_tag, False)] = (up_b, sha256_file(up_b))
            print(
                f"  [Pack {tok_tag}] 3A: {st_a['packed_windows']}x96 (Δt={st_a['offset_min']}..{st_a['offset_max']}, "
                f"ans={st_a['mean_answer_tokens_per_window']}) | "
                f"3B: {st_b['packed_windows']}x{WIN_SEQ_LEN} (ans={st_b['mean_answer_tokens_per_window']}, trunc={st_b['truncated_targets']})"
            )

        # 2. Train & evaluate each selected SFT arm sequentially (Phase 3A -> Phase 3B)
        sft_results: dict[str, Any] = {}
        saved_ckpt_map: dict[str, tuple[Path, str, dict[str, Any]]] = {}
        print(f"[Stage 1B-A] Processing {len(selected_specs)} SFT arm(s) (phase={args.phase}, reuse={args.reuse_saved})...")
        for spec in selected_specs:
            akey = spec["key"]
            bk = spec["base"]
            bspec = PINNED_CHECKPOINTS[bk]
            bp, _ = verify_checkpoint_before_eval(bk)
            tok_tag = "uc_v2" if bspec["use_uc_v2"] else "raw_v1"
            sched = get_arm_schedule(bspec["scale"])

            sft3a_p, sft3a_sha = p3a_files[(tok_tag, spec["masked"])]
            sft3b_p, sft3b_sha = p3b_files[(tok_tag, spec["masked"])]

            safe_name = akey.lower().replace("-", "_")
            ck3a_p = SFT_CKPT_DIR / f"{safe_name}_p3a_s{args.seed}.bcirckpt"
            meta3a_p = SFT_CKPT_DIR / f"{safe_name}_p3a_s{args.seed}.meta.json"
            ck3b_p = SFT_CKPT_DIR / f"{safe_name}_p3b_s{args.seed}.bcirckpt"
            meta3b_p = SFT_CKPT_DIR / f"{safe_name}_p3b_s{args.seed}.meta.json"

            cfg_3a = {
                "phase": "3a", "arm_key": akey, "base_key": bk, "base_sha256": bspec["sha256"],
                "engine_sha256": eng_sha, "sft_bin_sha256": sft3a_sha, "masked": spec["masked"],
                "steps": sched["p3a_steps"], "lr": sched["p3a_lr"], "wd": sched["wd"],
                "batch": sched["p3a_batch"], "seq_len": sched["p3a_seq_len"], "seed": args.seed,
            }

            tr_3a: dict[str, Any] | None = None
            if args.reuse_saved and ck3a_p.exists() and meta3a_p.exists():
                try:
                    m3a = json.loads(meta3a_p.read_text(encoding="utf-8"))
                    if (
                        m3a.get("config") == cfg_3a
                        and sha256_file(ck3a_p) == m3a.get("saved_ckpt_sha256")
                        and m3a.get("saved_ckpt_sha256") != bspec["sha256"]
                    ):
                        tr_3a = m3a["train_rec"]
                        print(f"  [REUSE 3A {akey:27s}] SHA={m3a['saved_ckpt_sha256'][:16]}")
                except Exception:
                    tr_3a = None

            if tr_3a is None:
                if args.phase == "3b":
                    raise RuntimeError(f"Phase 3A checkpoint missing or mismatched for {akey}; run --phase 3a first!")
                print(
                    f"  [TRAIN 3A {akey:27s}] steps={sched['p3a_steps']} B={sched['p3a_batch']} "
                    f"T={sched['p3a_seq_len']} lr={sched['p3a_lr']} masked={spec['masked']}..."
                )
                tr_3a = run_sft_windows_on_ckpt(
                    eng_bin, bp, bspec["sha256"],
                    use_uc_v2=bspec["use_uc_v2"], lut_kind=bspec["lut_kind"],
                    sft_bin=sft3a_p, save_ckpt_p=ck3a_p,
                    batch=sched["p3a_batch"], steps=sched["p3a_steps"], lr=sched["p3a_lr"],
                    wd=sched["wd"], seed=args.seed, curve_pts=6, use_f16c=True, threads=2,
                )
                assert tr_3a["saved_ckpt_sha256"] != bspec["sha256"], "Phase 3A checkpoint unchanged!"
                meta3a_p.write_text(
                    json.dumps({
                        "config": cfg_3a,
                        "saved_ckpt_sha256": tr_3a["saved_ckpt_sha256"],
                        "train_rec": tr_3a,
                    }, indent=2) + "\n",
                    encoding="utf-8",
                )
                print(
                    f"  [DONE  3A {akey:27s}] {tr_3a['train_wall_s']:.1f}s | "
                    f"nll {tr_3a['init_masked_nll']:.2f}->{tr_3a['final_masked_nll']:.2f} | "
                    f"vg={tr_3a['val_general']['bpb']:.3f} | SHA={tr_3a['saved_ckpt_sha256'][:16]}"
                )

            if args.phase == "3a":
                continue

            sha_3a = tr_3a["saved_ckpt_sha256"]
            cfg_3b = {
                "phase": "3b", "arm_key": akey, "base_key": bk, "p3a_sha256": sha_3a,
                "engine_sha256": eng_sha, "sft_bin_sha256": sft3b_sha, "masked": spec["masked"],
                "steps": sched["p3b_steps"], "lr": sched["p3b_lr"], "wd": sched["wd"],
                "batch": sched["p3b_batch"], "seq_len": sched["p3b_seq_len"], "seed": args.seed + 101,
            }

            tr_3b: dict[str, Any] | None = None
            if args.reuse_saved and ck3b_p.exists() and meta3b_p.exists():
                try:
                    m3b = json.loads(meta3b_p.read_text(encoding="utf-8"))
                    if (
                        m3b.get("config") == cfg_3b
                        and sha256_file(ck3b_p) == m3b.get("saved_ckpt_sha256")
                        and m3b.get("saved_ckpt_sha256") != sha_3a
                    ):
                        tr_3b = m3b["train_rec"]
                        print(f"  [REUSE 3B {akey:27s}] SHA={m3b['saved_ckpt_sha256'][:16]}")
                except Exception:
                    tr_3b = None

            if tr_3b is None:
                print(
                    f"  [TRAIN 3B {akey:27s}] steps={sched['p3b_steps']} B={sched['p3b_batch']} "
                    f"T={sched['p3b_seq_len']} lr={sched['p3b_lr']} masked={spec['masked']}..."
                )
                tr_3b = run_sft_windows_on_ckpt(
                    eng_bin, ck3a_p, sha_3a,
                    use_uc_v2=bspec["use_uc_v2"], lut_kind=bspec["lut_kind"],
                    sft_bin=sft3b_p, save_ckpt_p=ck3b_p,
                    batch=sched["p3b_batch"], steps=sched["p3b_steps"], lr=sched["p3b_lr"],
                    wd=sched["wd"], seed=args.seed + 101, curve_pts=5, use_f16c=True, threads=2,
                )
                assert tr_3b["saved_ckpt_sha256"] != sha_3a, "Phase 3B checkpoint unchanged!"
                meta3b_p.write_text(
                    json.dumps({
                        "config": cfg_3b,
                        "saved_ckpt_sha256": tr_3b["saved_ckpt_sha256"],
                        "train_rec": tr_3b,
                    }, indent=2) + "\n",
                    encoding="utf-8",
                )
                print(
                    f"  [DONE  3B {akey:27s}] {tr_3b['train_wall_s']:.1f}s | "
                    f"nll {tr_3b['init_masked_nll']:.2f}->{tr_3b['final_masked_nll']:.2f} | "
                    f"vg={tr_3b['val_general']['bpb']:.3f} | SHA={tr_3b['saved_ckpt_sha256'][:16]}"
                )

            if args.skip_eval:
                continue

            saved_sha = tr_3b["saved_ckpt_sha256"]
            saved_ckpt_map[akey] = (ck3b_p, saved_sha, bspec)

            ev_all = evaluate_ckpt_all_suites(
                eng_bin, ck3b_p, saved_sha,
                ckpt_key=akey, use_uc_v2=bspec["use_uc_v2"], lut_kind=bspec["lut_kind"],
                rag_wins=rag_wins_by_tok[tok_tag],
                fact_wins=fact_env["fact_wins"][tok_tag],
                ood_wins=fact_env["ood_wins"][tok_tag],
            )
            sft_val5_raw = eval_ckpt_5splits(
                eng_bin, ck3b_p, saved_sha,
                use_uc_v2=bspec["use_uc_v2"], lut_kind=bspec["lut_kind"], threads=2,
            )
            val5 = {
                k: sft_val5_raw[k] for k in ("val_general", "val_tech", "val_unicode_rich", "val_diacritic", "val_homoglyph")
            }
            base_val5 = frozen_base_results[bk]["val_5splits"]
            val_deltas = {
                k: round(val5[k]["bpb"] - base_val5[k]["bpb"], 4)
                for k in ("val_general", "val_tech", "val_unicode_rich", "val_diacritic", "val_homoglyph")
            }

            sft_results[akey] = {
                "base_key": bk,
                "scale": bspec["scale"],
                "arm": bspec["arm"],
                "kind": spec["kind"],
                "masked": spec["masked"],
                "phase3a": {
                    "steps": tr_3a["steps"], "batch": tr_3a["batch"], "win_seq_len": tr_3a["win_seq_len"],
                    "lr": tr_3a["lr"], "total_tokens_trained": tr_3a["total_tokens_trained"],
                    "masked_tokens_trained": tr_3a["masked_tokens_trained"],
                    "train_wall_s": tr_3a["train_wall_s"], "train_tok_s": tr_3a["train_tok_s"],
                    "init_masked_nll": tr_3a["init_masked_nll"], "final_masked_nll": tr_3a["final_masked_nll"],
                    "val_general_bpb": tr_3a["val_general"]["bpb"],
                    "health": tr_3a["health"], "curve": tr_3a["curve"],
                    "ckpt_sha256": sha_3a,
                },
                "phase3b": {
                    "steps": tr_3b["steps"], "batch": tr_3b["batch"], "win_seq_len": tr_3b["win_seq_len"],
                    "lr": tr_3b["lr"], "total_tokens_trained": tr_3b["total_tokens_trained"],
                    "masked_tokens_trained": tr_3b["masked_tokens_trained"],
                    "train_wall_s": tr_3b["train_wall_s"], "train_tok_s": tr_3b["train_tok_s"],
                    "init_masked_nll": tr_3b["init_masked_nll"], "final_masked_nll": tr_3b["final_masked_nll"],
                    "health": tr_3b["health"], "curve": tr_3b["curve"],
                },
                "train_summary": {
                    "total_steps": tr_3a["steps"] + tr_3b["steps"],
                    "total_tokens_trained": tr_3a["total_tokens_trained"] + tr_3b["total_tokens_trained"],
                    "total_masked_tokens_trained": tr_3a["masked_tokens_trained"] + tr_3b["masked_tokens_trained"],
                    "total_train_wall_s": round(tr_3a["train_wall_s"] + tr_3b["train_wall_s"], 3),
                    "peak_train_rss_mib": round(max(tr_3a["health"]["train_rss_mib"], tr_3b["health"]["train_rss_mib"]), 1),
                    "nan_inf_total": int(tr_3a["health"]["nan_inf"]) + int(tr_3b["health"]["nan_inf"]),
                },
                "eval": ev_all,
                "val_5splits": val5,
                "val_5splits_delta_bpb_vs_base": val_deltas,
                "saved_ckpt_path": str(ck3b_p),
                "saved_ckpt_sha256": saved_sha,
            }
            d_rag = ev_all["rag_48q"]["deltas"]
            f16 = ev_all["fact_16_h1_h2"]
            o12 = ev_all["ood_12_format_shift"]
            print(
                f"  [EVAL  {akey:27s}] RAG Δshuf={d_rag['exact_vs_shuffled_bpb']:+.3f} "
                f"(A={d_rag['ascii_exact_vs_shuffled_bpb']:+.3f}, U={d_rag['non_ascii_exact_vs_shuffled_bpb']:+.3f}, "
                f"top1={ev_all['rag_48q']['conditions']['exact_lookup']['top1_pct']:.1f}%) | "
                f"Fact16={f16['fixed_weight_flip_count']}/16 (cal={f16['calibrated_fixed_weight_flip_count']}/16, "
                f"shift={f16['mean_signed_copy_shift_bpb']:+.2f}, top1={f16['h1_v1_top1_pct']:.1f}%) | "
                f"OOD12={o12['fixed_weight_flip_count']}/12 (cal={o12['calibrated_fixed_weight_flip_count']}/12) | "
                f"Δval_gen={val_deltas['val_general']:+.3f}"
            )

        if not args.finalize:
            print(f"[Stage 1B-A BATCH] Completed in {time.perf_counter() - t0:.1f}s")
            return

        # 3. Verify identical UTF-8 target byte denominators across ALL 9 base + 11 SFT models & all 3 conditions
        ref_ex = frozen_base_results[base_keys[0]]["rag_48q"]["conditions"]["exact_lookup"]
        for coll in (frozen_base_results, {k: v["eval"] for k, v in sft_results.items()}):
            for ck, doc in coll.items():
                for cond in ("no_lookup", "exact_lookup", "shuffled_lookup"):
                    ce = doc["rag_48q"]["conditions"][cond]
                    assert ce["exact_bytes"] == ref_ex["exact_bytes"], f"Total byte mismatch {ck}/{cond}"
                    assert ce["ascii"]["exact_bytes"] == ref_ex["ascii"]["exact_bytes"], f"ASCII byte mismatch {ck}/{cond}"
                    assert ce["non_ascii"]["exact_bytes"] == ref_ex["non_ascii"]["exact_bytes"], f"non-ASCII byte mismatch {ck}/{cond}"

        # 4. Balanced 6-order latency replay on 6 key SFT checkpoints
        latency_replay: dict[str, Any] = {}
        print("[Stage 1B-A] Running balanced 6-order latency replay on 6 key SFT checkpoints...")
        perms = list(itertools.permutations(["no_lookup", "exact_lookup", "shuffled_lookup"]))
        lat_keys = [
            "R1-OPT-B1", "R1-OPT-H1", "R1-SLM-UC", "R1-HYBRID-H1-UC", "R2-SLM-UC", "R2-HYBRID-H1-UC"
        ]
        for lk in lat_keys:
            ck_p, ck_sha, bspec = saved_ckpt_map[lk]
            tok_tag = "uc_v2" if bspec["use_uc_v2"] else "raw_v1"
            wset = rag_wins_by_tok[tok_tag]
            samples_ms = {c: [] for c in ("no_lookup", "exact_lookup", "shuffled_lookup")}
            rss_vals = {c: [] for c in ("no_lookup", "exact_lookup", "shuffled_lookup")}
            for perm in perms:
                for cond in perm:
                    ev = eval_windows_on_ckpt_path(
                        eng_bin, ck_p, ck_sha, bspec["lut_kind"], wset[cond], ckpt_key=lk, threads=2
                    )
                    samples_ms[cond].append(ev["eval_wall_s"] * 1000.0)
                    rss_vals[cond].append(ev["peak_rss_mib"])
            latency_replay[lk] = {
                cond: {
                    "median_wall_ms": round(statistics.median(samples_ms[cond]), 3),
                    "min_wall_ms": round(min(samples_ms[cond]), 3),
                    "max_wall_ms": round(max(samples_ms[cond]), 3),
                    "median_ms_per_query": round(statistics.median(samples_ms[cond]) / len(wset[cond]), 3),
                    "peak_rss_mib": round(max(rss_vals[cond]), 2),
                }
                for cond in ("no_lookup", "exact_lookup", "shuffled_lookup")
            }

        # 5. Compute honest pre-prealign gate summary
        best_rag_arm = min(sft_results.keys(), key=lambda k: sft_results[k]["eval"]["rag_48q"]["deltas"]["exact_vs_shuffled_bpb"])
        best_fact_arm = max(sft_results.keys(), key=lambda k: (
            sft_results[k]["eval"]["fact_16_h1_h2"]["fixed_weight_flip_count"],
            sft_results[k]["eval"]["fact_16_h1_h2"]["calibrated_fixed_weight_flip_count"],
        ))
        gate_summary = {
            "any_arm_negative_rag_both_ascii_and_non_ascii": any(
                v["eval"]["rag_48q"]["deltas"]["ascii_exact_vs_shuffled_bpb"] < 0.0
                and v["eval"]["rag_48q"]["deltas"]["non_ascii_exact_vs_shuffled_bpb"] < 0.0
                for v in sft_results.values()
            ),
            "arms_with_negative_rag_both_groups": [
                k for k, v in sft_results.items()
                if v["eval"]["rag_48q"]["deltas"]["ascii_exact_vs_shuffled_bpb"] < 0.0
                and v["eval"]["rag_48q"]["deltas"]["non_ascii_exact_vs_shuffled_bpb"] < 0.0
            ],
            "best_rag_arm": best_rag_arm,
            "best_rag_exact_vs_shuffled_bpb": sft_results[best_rag_arm]["eval"]["rag_48q"]["deltas"]["exact_vs_shuffled_bpb"],
            "best_fact_arm": best_fact_arm,
            "best_fact_uncalibrated_flips": sft_results[best_fact_arm]["eval"]["fact_16_h1_h2"]["fixed_weight_flip_count"],
            "best_fact_calibrated_flips": sft_results[best_fact_arm]["eval"]["fact_16_h1_h2"]["calibrated_fixed_weight_flip_count"],
            "fact16_ge_12_of_16_met": any(
                v["eval"]["fact_16_h1_h2"]["fixed_weight_flip_count"] >= 12 for v in sft_results.values()
            ),
            "masked_beats_unmasked_opt_b1": (
                sft_results["R1-OPT-B1"]["eval"]["rag_48q"]["deltas"]["exact_vs_shuffled_bpb"]
                < sft_results["R1-OPT-B1-UnmaskedWin"]["eval"]["rag_48q"]["deltas"]["exact_vs_shuffled_bpb"]
            ),
            "masked_beats_unmasked_hybrid": (
                sft_results["R1-HYBRID-H1-UC"]["eval"]["rag_48q"]["deltas"]["exact_vs_shuffled_bpb"]
                < sft_results["R1-HYBRID-H1-UC-UnmaskedWin"]["eval"]["rag_48q"]["deltas"]["exact_vs_shuffled_bpb"]
            ),
        }

    out = {
        "stage": "stage1b_masked_rag_sft",
        "engine_sha256": eng_sha,
        "uc8b_generation": PINNED_UC8B["generation_id"],
        "uc8b_image_sha256": PINNED_UC8B["image_sha256"],
        "uc8b_records_sha256": PINNED_UC8B["records_sha256"],
        "sft_schedules": {
            "R1": get_arm_schedule("R1"),
            "R2": get_arm_schedule("R2"),
            "seed": args.seed,
            "include_aux_loss": 0,
            "strictly_pre_prealign": True,
        },
        "sft_dataset_audit": sft_audit,
        "phase3a_pack_stats": p3a_pack_stats,
        "phase3b_pack_stats": p3b_pack_stats,
        "eval_retrieval_audit": {
            "rag_48q": {k: v for k, v in rag_trace.items() if k not in ("hits", "shuffled_derangement")},
            "fact_16_h1_recall1": fact_env["h1_retrieval_recall_at_1"],
            "fact_16_h2_recall1": fact_env["h2_retrieval_recall_at_1"],
            "revocation_abstentions": fact_env["revocation_abstentions"],
            "revocation_unauthorized_bytes_read": fact_env["revocation_unauthorized_bytes_read"],
            "ood_12_facts_count": len(OOD_FORMAT_SHIFT_FACTS),
        },
        "gate_summary": gate_summary,
        "frozen_base_results": frozen_base_results,
        "sft_results": sft_results,
        "balanced_6_order_latency_replay": latency_replay,
        "wall_s": round(time.perf_counter() - t0, 3),
    }

    RES_DIR.mkdir(parents=True, exist_ok=True)
    out_p = RES_DIR / "stage1b_masked_rag_sft.json"
    out_p.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(f"[Stage 1B-A] FINALIZED in {out['wall_s']}s -> {out_p}")
    print(f"[Stage 1B-A] Gate Summary: {json.dumps(gate_summary, indent=2)}")


if __name__ == "__main__":
    main()
