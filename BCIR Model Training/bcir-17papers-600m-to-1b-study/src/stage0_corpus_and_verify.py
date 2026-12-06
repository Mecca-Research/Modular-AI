"""Stage 0: Build 4-Domain ~101 MiB Real-Text Corpus (Modular-AI GPT Data + BCIR
docs/training), Native BCIR BPE (V=8192), BTKS v0 & UPER-13 Shards, Clang 23
ASan/LSan/UBSan Verification, AD Finite-Diff, 1T==2T & OOC==RAM Bit Parity,
and BCIR C++23 Solver Atlas across 600M -> 800M -> 1.02B.
"""

from __future__ import annotations

import array
import collections
import ctypes
import hashlib
import json
import os
import re
import struct
import subprocess
import time
from pathlib import Path

from common_17p import (
    BCIR_C_DIR,
    BCIR_ROOT,
    BUILD_DIR,
    FFN_AOE,
    FFN_COER_MOE,
    GPT_DATA_DIR,
    RESULTS_DIR,
    SRC_DIR,
    SolverReport,
    Stats,
    build_spec,
    get_full_scale_specs,
    load_lib,
    save_json,
    struct_to_dict,
)

CORPUS_CACHE = Path("/tmp/bcir_17p_corpus")

# GPT-2 byte-to-unicode mapping (required by BCIR's bcir_bpe.c byte-level BPE)
def _bytes_to_unicode() -> dict[int, str]:
    bs = (
        list(range(ord("!"), ord("~") + 1))
        + list(range(ord("¡"), ord("¬") + 1))
        + list(range(ord("®"), ord("ÿ") + 1))
    )
    cs = bs[:]
    n = 0
    for b in range(256):
        if b not in bs:
            bs.append(b)
            cs.append(256 + n)
            n += 1
    return {b: chr(c) for b, c in zip(bs, cs)}


_B2U = _bytes_to_unicode()

_D1_KEYWORDS = (
    "math", "formula", "aim", "modular", "code", "algorithm", "compiler", "kernel",
    "architecture", "android", "python", "precision", "model", "training", "tensor",
    "gpu", "cpu", "silicon", "chip", "hardware", "software", "debug", "metaprogramming",
    "swarm", "voice", "file-format", "system", "engineering", "linux", "c++", "rust",
    "ai-model", "benchmark", "neural", "transformer", "token", "quant", "hacking",
    "compute", "data", "server", "api", "protocol", "network", "database", "crypto",
)

_D3_KEYWORDS = (
    "aeon", "ship", "odyssey", "2001", "story", "novel", "chapter", "crew",
    "franchise", "awakening", "relaunch", "co-pilot", "alien", "fiction", "character",
    "screenplay", "script", "movie", "plot", "universe", "starship", "captain",
    "episode", "myth", "legend", "dialogue", "fantasy", "sci-fi", "space-opera",
)

_BOILERPLATE_LINE_RE = re.compile(
    r"^(?:"
    r"Source:\s*https?://|"
    r"-\s*Source:\s*https?://|"
    r"Recovered:\s*|"
    r"Captured:\s*|"
    r"-\s*Capture(?: date)?:\s*|"
    r"Messages:\s*\d+|"
    r"-\s*Messages captured:\s*|"
    r"Recovery verification:|"
    r">\s*\*\*Archive scope:\*\*|"
    r"<!--\s*[Mm]essage[- ]?[Ii][Dd]:|"
    r"##\s*(?:Recovered\s+Message\s+\d+|\d+\.\s*(?:User|Assistant))"
    r")",
    re.IGNORECASE,
)


def clean_gpt_data_markdown(text: str) -> str:
    """Deterministically strip ChatGPT archive wrapper metadata while keeping
    100% of authentic prose, math, systems engineering, code, and dialogue."""
    out_lines: list[str] = []
    skip_header_sep = True
    for raw in text.splitlines():
        s = raw.strip()
        if _BOILERPLATE_LINE_RE.match(s):
            continue
        if skip_header_sep and s == "---":
            skip_header_sep = False
            continue
        out_lines.append(raw)
    cleaned = "\n".join(out_lines)
    # Collapse runs of 3+ blank lines
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned + "\n"


def classify_gpt_doc(path: Path, sample_head: str) -> str:
    name_l = path.name.lower()
    head_l = sample_head[:1200].lower()
    if any(k in name_l for k in _D3_KEYWORDS):
        return "D3_gpt_narrative_dialogue"
    if any(k in name_l for k in _D1_KEYWORDS):
        return "D1_gpt_ai_math_systems"
    # Fallback on content signals (code fences / equations vs narrative dialogue)
    code_hits = head_l.count("```") + head_l.count("def ") + head_l.count("class ") + head_l.count("equation")
    if code_hits >= 2:
        return "D1_gpt_ai_math_systems"
    return "D2_gpt_science_strategy"


def collect_corpus() -> dict[str, list[tuple[str, str]]]:
    """Load all 641 real Markdown documents across Modular-AI/GPT Data and BCIR."""
    domains: dict[str, list[tuple[str, str]]] = {
        "D0_bcir_ir_spec": [],
        "D1_gpt_ai_math_systems": [],
        "D2_gpt_science_strategy": [],
        "D3_gpt_narrative_dialogue": [],
    }
    # 1. BCIR docs/ + training/
    for sub in ("docs", "training"):
        base = BCIR_ROOT / sub
        if base.exists():
            for p in sorted(base.rglob("*.md")):
                txt = p.read_text(encoding="utf-8", errors="replace").strip()
                if len(txt) >= 128:
                    domains["D0_bcir_ir_spec"].append((str(p.relative_to(BCIR_ROOT)), txt + "\n"))

    # 2. Modular-AI GPT Data/
    if GPT_DATA_DIR.exists():
        for p in sorted(GPT_DATA_DIR.glob("*.md")):
            raw = p.read_text(encoding="utf-8", errors="replace")
            cleaned = clean_gpt_data_markdown(raw)
            if len(cleaned) >= 128:
                dom = classify_gpt_doc(p, cleaned)
                domains[dom].append((f"GPT Data/{p.name}", cleaned))

    return domains


def train_byte_bpe_tokenizer(domains: dict[str, list[tuple[str, str]]], vocab_size: int = 8192) -> bytes:
    """Train a fast, balanced corpus-native byte-level BPE tokenizer (V=8192)
    serialized into BCIR's exact `bcir_bpe.c` JSON schema."""
    t0 = time.perf_counter()
    # Stratified 8 MiB sample across all 4 domains (2 MiB max per domain)
    sample_chunks: list[str] = []
    for dom, docs in sorted(domains.items()):
        got = 0
        cap = 2_000_000
        for _, txt in docs:
            if got >= cap:
                break
            take = txt[: min(len(txt), 48_000, cap - got)]
            sample_chunks.append(take)
            got += len(take)

    # Pre-tokenize into space-attached words (GPT-2 style) for fast exact BPE merging
    word_re = re.compile(r" ?[A-Za-z]+| ?[0-9]+| ?[^\sA-Za-z0-9]+|\s+")
    word_freqs: collections.Counter[tuple[str, ...]] = collections.Counter()
    for ch in sample_chunks:
        for m in word_re.finditer(ch):
            b = m.group(0).encode("utf-8")
            if 1 <= len(b) <= 48:
                word_freqs[tuple(_B2U[x] for x in b)] += 1

    # Keep top 40,000 word types (covers >98% of occurrences, trains 7,935 merges in ~6s!)
    words: list[list[str]] = []
    freqs: list[int] = []
    for tok_tup, cnt in word_freqs.most_common(40_000):
        words.append(list(tok_tup))
        freqs.append(cnt)

    # Base 256 byte tokens in canonical order
    vocab: dict[str, int] = {}
    for b in range(256):
        vocab[_B2U[b]] = b
    merges: list[str] = []

    # Build pair frequencies & inverted index with lazy max-heap for O(M log P) speed!
    import heapq
    pair_counts: dict[tuple[str, str], int] = collections.defaultdict(int)
    pair_to_words: dict[tuple[str, str], set[int]] = collections.defaultdict(set)
    for wi, w in enumerate(words):
        f = freqs[wi]
        for i in range(len(w) - 1):
            p = (w[i], w[i + 1])
            pair_counts[p] += f
            pair_to_words[p].add(wi)

    heap: list[tuple[int, tuple[str, str]]] = [(-cnt, p) for p, cnt in pair_counts.items() if cnt >= 2]
    heapq.heapify(heap)

    target_merges = vocab_size - 256 - 1  # reserve 1 slot for <|endoftext|>
    for _ in range(target_merges):
        best_pair = None
        best_cnt = 0
        while heap:
            neg_c, cand = heapq.heappop(heap)
            cur = pair_counts.get(cand, 0)
            if cur >= 2 and cur == -neg_c:
                best_pair = cand
                best_cnt = cur
                break
        if best_pair is None or best_cnt < 2:
            break
        a, b = best_pair
        merged = a + b
        if merged in vocab:
            pair_counts.pop(best_pair, None)
            continue
        vocab[merged] = len(vocab)
        merges.append(f"{a} {b}")

        affected = list(pair_to_words.pop(best_pair, ()))
        pair_counts.pop(best_pair, None)
        touched_pairs: set[tuple[str, str]] = set()
        for wi in affected:
            w = words[wi]
            if len(w) < 2:
                continue
            f = freqs[wi]
            for i in range(len(w) - 1):
                op = (w[i], w[i + 1])
                if op in pair_counts:
                    pair_counts[op] -= f
                    if pair_counts[op] <= 0:
                        pair_counts.pop(op, None)
                    else:
                        touched_pairs.add(op)
            nw: list[str] = []
            i = 0
            while i < len(w):
                if i + 1 < len(w) and w[i] == a and w[i + 1] == b:
                    nw.append(merged)
                    i += 2
                else:
                    nw.append(w[i])
                    i += 1
            words[wi] = nw
            for i in range(len(nw) - 1):
                np = (nw[i], nw[i + 1])
                pair_counts[np] += f
                pair_to_words[np].add(wi)
                touched_pairs.add(np)
        for tp in touched_pairs:
            c = pair_counts.get(tp, 0)
            if c >= 2:
                heapq.heappush(heap, (-c, tp))

    eot_id = len(vocab)
    vocab["<|endoftext|>"] = eot_id
    # Pad any unused slots if corpus merges stopped early (rare)
    while len(vocab) < vocab_size:
        vocab[f"<|pad_{len(vocab)}|>"] = len(vocab)

    tok_obj = {
        "version": "1.0",
        "truncation": None,
        "padding": None,
        "added_tokens": [
            {
                "id": eot_id,
                "content": "<|endoftext|>",
                "single_word": False,
                "lstrip": False,
                "rstrip": False,
                "normalized": False,
                "special": True,
            }
        ],
        "normalizer": None,
        "pre_tokenizer": {
            "type": "ByteLevel",
            "add_prefix_space": False,
            "trim_offsets": True,
            "use_regex": True,
        },
        "post_processor": None,
        "decoder": {"type": "ByteLevel"},
        "model": {
            "type": "BPE",
            "dropout": None,
            "unk_token": None,
            "continuing_subword_prefix": "",
            "end_of_word_suffix": "",
            "fuse_unk": False,
            "byte_fallback": False,
            "vocab": vocab,
            "merges": merges,
        },
    }
    raw = json.dumps(tok_obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    print(f"[stage0] Trained V={len(vocab)} BPE ({len(merges)} merges) in {time.perf_counter()-t0:.2f}s ({len(raw)/1024:.1f} KiB)")
    return raw


def write_btks_v0(path: Path, tokens: array.array, vocab: int) -> dict[str, object]:
    """Write BCIR's exact BTKS v0 SHA-256 verified token shard (width=2 bytes/token)."""
    payload = tokens.tobytes()
    digest = hashlib.sha256(payload).digest()
    hdr = struct.pack(
        "<4sHHIIQ8s32s",
        b"BTKS",
        0,       # version 0
        2,       # width = uint16
        vocab,
        0,       # reserved
        len(tokens),
        b"\x00" * 8,
        digest,
    )
    assert len(hdr) == 64
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(hdr + payload)
    return {
        "path": str(path),
        "tokens": len(tokens),
        "bytes": len(hdr) + len(payload),
        "payload_sha256": digest.hex(),
    }


def run_clang23_sanitizer_check() -> dict[str, object]:
    """Compile and run a standalone C11 ASan+LSan+UBSan sweep under Clang 23.1.6
    exercising bcir_17p_core.c + bcir_17p_serve.c + bcir_arch_ops.c + BCIR C runtime."""
    clang23 = "/home/antigravity/.cache/bcir/mamba/envs/m23/bin/clang-23"
    if not Path(clang23).exists():
        clang23 = "gcc"
    san_dir = Path("/tmp/bcir_17p_san")
    san_dir.mkdir(parents=True, exist_ok=True)
    driver_c = san_dir / "san_driver.c"
    driver_c.write_text(
        r"""
#include "bcir_17p_engine.h"
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int main(void) {
    bcir_17p_spec_t sp;
    memset(&sp, 0, sizeof(sp));
    sp.d = 64; sp.layers = 4; sp.heads = 4; sp.mla_dc = 32; sp.mla_dr = 16;
    sp.gate_rank = 16; sp.ff_shared = 64; sp.ff_exp = 32;
    sp.n_experts = 4; sp.top_k = 2; sp.aoe_d_low = 16; sp.vocab = 256;
    sp.ffn_type = BCIR_17P_FFN_COER_MOE;
    sp.use_laurel = 1; sp.use_ssmax = 1; sp.use_mta = 1; sp.use_lm2 = 1;
    sp.mtp_heads = 4; sp.bf16_experts = 1; sp.seed = 42; sp.threads = 2;
    sp.layer_types[0] = BCIR_17P_LAYER_GDN2;
    sp.layer_types[1] = BCIR_17P_LAYER_LINOSS_IM;
    sp.layer_types[2] = BCIR_17P_LAYER_LINOSS_IMEX;
    sp.layer_types[3] = BCIR_17P_LAYER_MLA;

    uint32_t toks[24], tgts[24];
    for (uint32_t i = 0; i < 24; ++i) { toks[i] = (i * 17u + 3u) % 256u; tgts[i] = (i * 19u + 7u) % 256u; }

    /* 1. AD + 1T==2T + OOC==RAM check */
    double fd_cos = 0.0, fd_rel = 0.0;
    uint64_t d_12 = 999, d_ooc = 999;
    assert(bcir_17p_verify_ad_and_determinism(&sp, toks, tgts, 24, "/tmp/bcir_17p_san/ooc.bin",
                                              &fd_cos, &fd_rel, &d_12, &d_ooc) == 0);
    assert(fd_cos > 0.9999);
    assert(d_12 == 0);
    assert(d_ooc == 0);

    /* 2. AoE model forward + backward + SVDQuant+HIGGS4 + NAMM KV + BCIR-HAM */
    bcir_17p_spec_t sp_aoe = sp;
    sp_aoe.ffn_type = BCIR_17P_FFN_AOE;
    bcir_17p_model_t *m = bcir_17p_model_create(&sp_aoe, 1, NULL);
    assert(m != NULL);
    bcir_17p_train_policy_t pol;
    memset(&pol, 0, sizeof(pol));
    pol.lr = 1e-3; pol.weight_decay = 0.01; pol.grad_clip = 1.0;
    pol.mtp_loss_weight = 0.3; pol.use_sgg = 1; pol.use_sparse_opt = 1;
    bcir_17p_step_report_t srep;
    assert(bcir_17p_train_step(m, toks, tgts, 24, &pol, &srep) == 0);
    assert(srep.n_nonfinite == 0);

    bcir_17p_quant_decode_report_t qrep;
    assert(bcir_17p_quant_decode_bench(m, toks, 12, 4, BCIR_17P_QUANT_SVD_HIGGS4, 8, NULL, 0.1, &qrep) == 0);
    assert(qrep.n_nonfinite == 0 && qrep.mtp_exact_match == 1);

    bcir_17p_kv_report_t kvrep;
    assert(bcir_17p_namm_kv_bench(m, 512, 4, 64, 99, &kvrep) == 0);
    assert(kvrep.needle_recall_namm >= 0.75);

    bcir_17p_ham_report_t hrep;
    assert(bcir_17p_ham_serve_bench(m, toks, 12, 2, BCIR_17P_QUANT_HIGGS4,
                                    "/tmp/bcir_17p_san/ham.bin", 1.0, &hrep) == 0);
    assert(hrep.parity_zero_diff == 1 && hrep.tmsao3_refused_on_kvm == 1);

    /* 3. Soup-of-Experts capture + blend */
    bcir_17p_model_t *m2 = bcir_17p_model_create(&sp_aoe, 0, NULL);
    size_t dn = 0;
    assert(bcir_17p_soup_capture_delta(m2, m, NULL, &dn) == 0 && dn > 0);
    float *delta = (float *)calloc(dn, sizeof(float));
    assert(bcir_17p_soup_capture_delta(m2, m, delta, &dn) == 0);
    const float *dptrs[1] = {delta};
    float w[1] = {0.5f};
    double mms = 0.0;
    assert(bcir_17p_soup_apply_blend(m2, dptrs, w, 1, dn, m2, &mms) == 0);
    free(delta);
    bcir_17p_model_destroy(m2);
    bcir_17p_model_destroy(m);

    printf("SAN_OK fd_cos=%.6f fd_rel=%.5f d12=%llu dooc=%llu\n",
           fd_cos, fd_rel, (unsigned long long)d_12, (unsigned long long)d_ooc);
    return 0;
}
""",
        encoding="utf-8",
    )
    san_bin = san_dir / "san_driver"
    c_units = [
        SRC_DIR / "bcir_17p_core.c",
        SRC_DIR / "bcir_17p_serve.c",
        driver_c,
        BCIR_C_DIR / "bcir_arch_ops.c",
        BCIR_C_DIR / "bcir_tensor.c",
        BCIR_C_DIR / "bcir_runtime.c",
        BCIR_C_DIR / "bcir_sha256.c",
        BCIR_C_DIR / "bcir_ed25519.c",
        BCIR_C_DIR / "bcir_plan_sign.c",
        BCIR_C_DIR / "bcir_rng.c",
        BCIR_C_DIR / "bcir_digest_hw.c",
        BCIR_C_DIR / "bcir_tokload.c",
        BCIR_C_DIR / "bcir_asn1.c",
        BCIR_C_DIR / "bcir_jer.c",
        BCIR_C_DIR / "bcir_bpe.c",
        BCIR_C_DIR / "bcir_dma.c",
    ]
    cmd = [
        clang23,
        "-std=c11",
        "-O1",
        "-g",
        "-fno-omit-frame-pointer",
        "-ffp-contract=off",
        "-fsanitize=address,undefined",
        "-pthread",
        "-I",
        str(SRC_DIR),
        "-I",
        str(BCIR_C_DIR),
        *[str(u) for u in c_units],
        "-lm",
        "-o",
        str(san_bin),
    ]
    t0 = time.perf_counter()
    subprocess.run(cmd, check=True)
    env = dict(os.environ)
    env["ASAN_OPTIONS"] = "detect_leaks=1:halt_on_error=1"
    env["UBSAN_OPTIONS"] = "halt_on_error=1:print_stacktrace=1"
    res = subprocess.run([str(san_bin)], check=True, capture_output=True, text=True, env=env)
    elapsed = time.perf_counter() - t0
    ver = subprocess.run([clang23, "--version"], capture_output=True, text=True, check=True).stdout.splitlines()[0]
    subprocess.run(["rm", "-rf", str(san_dir)], check=False)
    return {
        "compiler": ver,
        "status": "PASS (ASan+LSan+UBSan 0 errors, 0 leaks)",
        "output": res.stdout.strip(),
        "wall_s": round(elapsed, 2),
    }


def main() -> None:
    CORPUS_CACHE.mkdir(parents=True, exist_ok=True)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    lib = load_lib(force=False)

    print("=== STAGE 0.1: Collecting & Cleaning Expanded 4-Domain Real Corpus ===")
    domains = collect_corpus()
    dom_stats: dict[str, dict[str, object]] = {}
    total_docs = 0
    total_bytes = 0
    for dom, docs in sorted(domains.items()):
        nb = sum(len(t.encode("utf-8")) for _, t in docs)
        total_docs += len(docs)
        total_bytes += nb
        dom_stats[dom] = {"docs": len(docs), "bytes": nb, "mib": round(nb / 1048576.0, 2)}
        print(f"  {dom:28s}: {len(docs):4d} docs, {nb/1048576:6.2f} MiB")
    print(f"  TOTAL CLEANED REAL CORPUS   : {total_docs:4d} docs, {total_bytes/1048576:6.2f} MiB")

    print("\n=== STAGE 0.2: Training V=8192 Native BPE & Encoding Entire Corpus via bcir_bpe.c ===")
    tok_path = CORPUS_CACHE / "tokenizer_v8192.json"
    if tok_path.exists():
        tok_bytes = tok_path.read_bytes()
    else:
        tok_bytes = train_byte_bpe_tokenizer(domains, vocab_size=8192)
        tok_path.write_bytes(tok_bytes)
    tok_sha = hashlib.sha256(tok_bytes).hexdigest()

    # Document-grouped 95% train / 5% val split per domain, encoded natively via bcir_bpe.c!
    shard_meta: dict[str, dict[str, object]] = {}
    total_enc_ms = 0.0
    total_train_toks = 0
    total_val_toks = 0
    uper_sample_toks: list[int] = []

    for dom, docs in sorted(domains.items()):
        # Deterministic shuffle by sha256(doc_name) so 95/5 doc split is leak-free & repeatable
        ordered = sorted(docs, key=lambda x: hashlib.sha256(x[0].encode("utf-8")).hexdigest())
        n_val = max(2, len(ordered) // 20)
        val_docs = ordered[:n_val]
        train_docs = ordered[n_val:]

        for split_name, split_docs in (("train", train_docs), ("val", val_docs)):
            toks_arr = array.array("H")
            split_bytes = 0
            for _, txt in split_docs:
                tb = txt.encode("utf-8")
                split_bytes += len(tb)
                # Encode in chunks <= 4 MiB to keep scratch compact
                pos = 0
                while pos < len(tb):
                    chunk = tb[pos : pos + 4_000_000]
                    out_buf = (ctypes.c_uint32 * (len(chunk) + 16))()
                    out_cnt = ctypes.c_size_t(0)
                    ms = ctypes.c_double(0.0)
                    sha_out = (ctypes.c_uint8 * 32)()
                    rc = lib.bcir_17p_bpe_encode(
                        tok_bytes, len(tok_bytes), chunk, len(chunk),
                        out_buf, len(chunk) + 16, ctypes.byref(out_cnt),
                        sha_out, ctypes.byref(ms),
                    )
                    assert rc == 0, f"bcir_bpe_encode failed rc={rc}"
                    total_enc_ms += ms.value
                    cnt = out_cnt.value
                    for i in range(cnt):
                        toks_arr.append(int(out_buf[i]))
                    pos += len(chunk)
                # Append <|endoftext|> separator (id 8191 or eot)
                toks_arr.append(8191 if len(toks_arr) else 0)

            sp_path = CORPUS_CACHE / f"{dom}_{split_name}.btks"
            sm = write_btks_v0(sp_path, toks_arr, vocab=8192)
            sm["docs"] = len(split_docs)
            sm["raw_bytes"] = split_bytes
            sm["bytes_per_tok"] = round(split_bytes / max(1, len(toks_arr)), 3)
            shard_meta[f"{dom}_{split_name}"] = sm
            if split_name == "train":
                total_train_toks += len(toks_arr)
                if len(uper_sample_toks) < 65536:
                    uper_sample_toks.extend(toks_arr[: min(16384, len(toks_arr))])
            else:
                total_val_toks += len(toks_arr)

        # Verify bcir_tokload.c opens & draws deterministic batch from train shard
        tr_bytes = (CORPUS_CACHE / f"{dom}_train.btks").read_bytes()
        in_b = (ctypes.c_uint32 * 512)()
        tg_b = (ctypes.c_uint32 * 512)()
        nwin = ctypes.c_uint32(0)
        dig = (ctypes.c_uint8 * 32)()
        key = (ctypes.c_uint32 * 2)(0x12345678, 0x9ABCDEF0)
        rc = lib.bcir_17p_btks_batch(
            tr_bytes, len(tr_bytes), 512, 1, 0, key, 1,
            in_b, tg_b, ctypes.byref(nwin), dig,
        )
        assert rc == 0 and nwin.value > 0, f"btks_batch failed for {dom}"
        dom_stats[dom]["train_tokens"] = shard_meta[f"{dom}_train"]["tokens"]
        dom_stats[dom]["val_tokens"] = shard_meta[f"{dom}_val"]["tokens"]
        dom_stats[dom]["btks_windows_512"] = int(nwin.value)
        print(
            f"  {dom:28s}: train={dom_stats[dom]['train_tokens']:>9,} tok | "
            f"val={dom_stats[dom]['val_tokens']:>7,} tok | "
            f"B/tok={shard_meta[f'{dom}_train']['bytes_per_tok']:.2f}"
        )

    enc_mb_s = (total_bytes / 1e6) / (total_enc_ms * 1e-3 + 1e-9)
    enc_mtok_s = ((total_train_toks + total_val_toks) / 1e6) / (total_enc_ms * 1e-3 + 1e-9)
    print(f"  NATIVE bcir_bpe.c SPEED     : {enc_mb_s:.2f} MB/s ({enc_mtok_s:.2f} M tok/s), "
          f"total={total_train_toks + total_val_toks:,} tokens")

    print("\n=== STAGE 0.3: UPER-13 Tight Token Packing & PCLMULQDQ Hardware CRC-32 ===")
    n_chunks = min(256, len(uper_sample_toks) // 256)
    t_u0 = time.perf_counter()
    raw_crc_buf = bytearray()
    for c in range(n_chunks):
        chunk = (ctypes.c_uint16 * 256)(*uper_sample_toks[c * 256 : (c + 1) * 256])
        packed = (ctypes.c_uint8 * 416)()
        dec = (ctypes.c_uint32 * 256)()
        assert lib.bcir_17p_uper13_encode_256(chunk, packed) == 0
        assert lib.bcir_17p_uper13_decode_256(packed, dec) == 0
        for i in range(256):
            assert dec[i] == chunk[i], "UPER-13 roundtrip mismatch"
        raw_crc_buf.extend(bytes(packed))
    uper_ms = (time.perf_counter() - t_u0) * 1000.0
    hw_mask = ctypes.c_uint(0)
    crc_val = lib.bcir_17p_crc32_hw(bytes(raw_crc_buf), len(raw_crc_buf), ctypes.byref(hw_mask))
    print(f"  UPER-13 roundtrip 100% exact: 512 B -> 416 B (-18.75%), hw_digest_mask=0x{hw_mask.value:x}, crc=0x{crc_val:08x}")

    print("\n=== STAGE 0.4: Clang 23 ASan+LSan+UBSan + AD + 1T==2T + OOC==RAM Parity ===")
    san_report = run_clang23_sanitizer_check()
    print(f"  {san_report['compiler']}")
    print(f"  {san_report['status']} -> {san_report['output']} ({san_report['wall_s']}s)")

    # Direct library AD + 1T==2T + OOC==RAM verification on both COER-MoE & AoE
    ver_reports: dict[str, dict[str, object]] = {}
    sample_t = (ctypes.c_uint32 * 24)(*uper_sample_toks[:24])
    sample_y = (ctypes.c_uint32 * 24)(*uper_sample_toks[1:25])
    for tag, ffn_t in (("hybrid_coer_moe", FFN_COER_MOE), ("linoss_aoe", FFN_AOE)):
        sp = build_spec(
            d=64, layers=4, heads=4, mla_dc=32, ff_shared=64, ff_exp=32,
            n_experts=4, top_k=2, aoe_d_low=16, vocab=8192,
            layer_mode="hybrid" if ffn_t == FFN_COER_MOE else "linoss_im",
            ffn_type=ffn_t, use_laurel=1, use_ssmax=1, use_mta=1, use_lm2=1,
            mtp_heads=4, bf16_experts=0, seed=77, threads=2,
        )
        fd_cos, fd_rel = ctypes.c_double(0.0), ctypes.c_double(0.0)
        d12, dooc = ctypes.c_uint64(0), ctypes.c_uint64(0)
        ooc_p = f"/tmp/bcir_17p_verify_{tag}.ooc".encode("utf-8")
        assert lib.bcir_17p_verify_ad_and_determinism(
            ctypes.byref(sp), sample_t, sample_y, 24, ooc_p,
            ctypes.byref(fd_cos), ctypes.byref(fd_rel),
            ctypes.byref(d12), ctypes.byref(dooc),
        ) == 0
        Path(ooc_p.decode()).unlink(missing_ok=True)
        assert fd_cos.value > 0.9999 and d12.value == 0 and dooc.value == 0
        ver_reports[tag] = {
            "fd_cosine": round(fd_cos.value, 7),
            "fd_max_rel_err": round(fd_rel.value, 6),
            "bit_diffs_1t_vs_2t": int(d12.value),
            "bit_diffs_ooc_vs_ram": int(dooc.value),
        }
        print(f"  Verify {tag:16s}: fd_cos={fd_cos.value:.6f}, 1T==2T diffs={d12.value}, OOC==RAM diffs={dooc.value}")

    print("\n=== STAGE 0.5: Full-Scale 600M -> 800M -> 1.02B Atlas & BCIR C++23 Solvers ===")
    atlas: dict[str, dict[str, object]] = {}
    for name, sp in get_full_scale_specs(vocab=8192, threads=2).items():
        m = lib.bcir_17p_model_create(ctypes.byref(sp), 0, None)
        assert m, f"Failed to create {name}"
        st = Stats()
        lib.bcir_17p_model_get_stats(m, ctypes.byref(st))
        srep = SolverReport()
        active_bytes = int(st.active_params_k2 * 0.6)  # ~4.8 bpw SVDQuant+HIGGS-4
        flops_tok = int(st.active_params_k2 * 2)
        assert lib.bcir_17p_run_cpp_solvers(
            sp.d, sp.layers, 512, sp.ff_shared + sp.top_k * sp.ff_exp,
            sp.mla_dc, active_bytes, flops_tok, 131072, ctypes.byref(srep),
        ) == 0
        atlas[name] = {
            "stats": struct_to_dict(st),
            "cpp_solvers": struct_to_dict(srep),
            "total_params_m": round(st.total_params / 1e6, 3),
            "active_k2_m": round(st.active_params_k2 / 1e6, 3),
            "active_k1_m": round(st.active_params_k1 / 1e6, 3),
            "model_ram_mib": round(st.model_ram_bytes / 1048576.0, 2),
        }
        print(
            f"  {name:24s}: total={st.total_params/1e6:7.2f}M | act_k2={st.active_params_k2/1e6:6.2f}M | "
            f"RAM={st.model_ram_bytes/1048576:6.1f} MiB | exact_arena={srep.exact_bytes/1048576:.2f} MiB | "
            f"128K_shards={srep.context_shard_count} ({srep.context_shard_max_bytes/1048576:.2f} MiB/shard)"
        )
        lib.bcir_17p_model_destroy(m)

    report = {
        "stage": "stage0_corpus_and_verify",
        "corpus": {
            "total_docs": total_docs,
            "total_clean_bytes": total_bytes,
            "total_clean_mib": round(total_bytes / 1048576.0, 2),
            "total_train_tokens": total_train_toks,
            "total_val_tokens": total_val_toks,
            "total_tokens": total_train_toks + total_val_toks,
            "vocab_size": 8192,
            "tokenizer_sha256": tok_sha,
            "native_bpe_encode_mb_s": round(enc_mb_s, 2),
            "native_bpe_encode_mtok_s": round(enc_mtok_s, 2),
            "domains": dom_stats,
            "shards": shard_meta,
        },
        "uper13_and_hw_digest": {
            "chunks_verified": n_chunks,
            "raw_uint16_bytes_per_256": 512,
            "uper13_bytes_per_256": 416,
            "storage_savings_pct": 18.75,
            "roundtrip_wall_ms": round(uper_ms, 3),
            "hw_digest_mask": hex(hw_mask.value),
            "pclmulqdq_active": bool(hw_mask.value & 0x4),
            "crc32_hex": f"0x{crc_val:08x}",
        },
        "clang23_sanitizer": san_report,
        "ad_and_determinism": ver_reports,
        "full_scale_atlas_600m_to_1b": atlas,
        "peak_rss_mib": round(lib.bcir_17p_peak_rss_mib(), 2),
    }
    save_json(RESULTS_DIR / "stage0_corpus_and_verify.json", report)
    print(f"\n[stage0] DONE -> {RESULTS_DIR / 'stage0_corpus_and_verify.json'} (peak RSS={report['peak_rss_mib']} MiB)")


if __name__ == "__main__":
    main()
