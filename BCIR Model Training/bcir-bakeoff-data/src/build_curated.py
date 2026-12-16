#!/usr/bin/env python3
"""Curated corpus for the BCIR bake-off: BCIR docs and specs plus the GPT Data transcripts.

Deterministic: same repo commits in, same bytes out. Writes NUL-separated UTF-8 documents
(one file per split) and a JSONL index of every document and where it went.

  python3 -I build_curated.py --bcir BCIR_CHECKOUT --mai MODULAR_AI_CHECKOUT --out DIR

Sources (pinned by the commits recorded in the index):
  bcir_docs : BCIR docs/**/*.md and training/**/*.md, at least 128 bytes
  gpt_data  : Modular-AI "GPT Data"/*.md (top level only; the archive folders are images/PDFs)

Cleaning: NFC, CRLF->LF, NUL removed. GPT transcripts lose their capture metadata (source
URLs, capture dates, message ids, archive notes); "## Message N — User" headings become
"User:" / "Assistant:" lines. Runs of 3+ newlines collapse to 2.

Dedup: exact (same cleaned text) and near (a document whose long paragraphs are at least
50% already seen in an earlier document, path order) are dropped and listed.

Held out: about 1M tokens (estimated at 3.3 bytes/token), split across sources in proportion
to their bytes, chosen in SHA-256 order of "bcir-bakeoff-v1|source|path" (documents over 1.5 MB
are never held out). Every long paragraph (>=100 chars) of a held-out document that also occurs
in a training document is removed from the held-out copy.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import unicodedata
from pathlib import Path

HELDOUT_TOKENS = 1_000_000
EST_BYTES_PER_TOKEN = 3.3
MAX_HELDOUT_DOC_BYTES = 1_500_000
PARA_MIN = 100

META_RE = re.compile(
    r"^(?:-\s*(?:Source|Capture date|Capture|Messages captured|Formatting|Recovered|Recovery verification)\s*:"
    r"|(?:Source|Captured|Recovered|Messages)\s*:"
    r"|<!--.*?-->\s*$"
    r"|>\s*\*\*Archive scope:\*\*)",
    re.IGNORECASE,
)
ROLE_RE = re.compile(r"^#{2,4}\s*(?:Recovered\s+)?Message\s+\d+\s*[—–-]\s*(User|Assistant|System|Tool)\s*$", re.I)


def norm(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    text = unicodedata.normalize("NFC", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text.replace("<|endoftext|>", "<|end of text|>") + "\n"


def clean_gpt(text: str) -> str:
    out, skip_notes = [], False
    for line in text.replace("\r\n", "\n").split("\n"):
        s = line.strip()
        if s.lower().startswith("## archive notes"):
            skip_notes = True
            continue
        if skip_notes:
            if s == "---" or s.startswith("## "):
                skip_notes = False
                if s == "---":
                    continue
            else:
                continue
        if META_RE.match(s):
            continue
        m = ROLE_RE.match(s)
        if m:
            out.append(m.group(1).capitalize() + ":")
            continue
        if s == "---":
            continue
        out.append(line)
    return norm("\n".join(out))


def git_head(repo: Path) -> str:
    return subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()


def paragraphs(text: str) -> list[bytes]:
    return [hashlib.sha256(p.strip().encode()).digest()[:12] for p in text.split("\n\n") if len(p.strip()) >= PARA_MIN]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bcir", required=True, type=Path)
    ap.add_argument("--mai", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    commits = {"bcir": git_head(a.bcir), "modular_ai": git_head(a.mai)}

    docs = []  # (source, relpath, text)
    for sub in ("docs", "training"):
        for p in sorted((a.bcir / sub).rglob("*.md")):
            t = norm(p.read_text(encoding="utf-8", errors="replace"))
            if len(t.encode()) >= 128:
                docs.append(("bcir_docs", str(p.relative_to(a.bcir)), t))
    for p in sorted((a.mai / "GPT Data").glob("*.md")):
        t = clean_gpt(p.read_text(encoding="utf-8", errors="replace"))
        if len(t.encode()) >= 128:
            docs.append(("gpt_data", f"GPT Data/{p.name}", t))

    index, kept, seen_text, seen_para = [], [], set(), set()
    for src, rel, t in docs:
        h = hashlib.sha256(t.encode()).hexdigest()
        rec = {"source": src, "path": rel, "sha256": h, "bytes": len(t.encode())}
        paras = paragraphs(t)
        if h in seen_text:
            rec["split"] = "dropped_exact_duplicate"
        elif paras and sum(p in seen_para for p in paras) >= 0.5 * len(paras):
            rec["split"] = "dropped_near_duplicate"
        else:
            rec["split"] = "pending"
            kept.append((rec, t, paras))
        seen_text.add(h)
        seen_para.update(paras)
        index.append(rec)

    # held-out quota per source, by bytes share. Candidates in hash order; a held-out document
    # loses every long paragraph that also appears in a training document (decontamination), and
    # candidates are added until each source's quota is met after stripping.
    from collections import Counter
    tot = sum(r["bytes"] for r, _, _ in kept)
    quota = {}
    for src in ("bcir_docs", "gpt_data"):
        b = sum(r["bytes"] for r, _, _ in kept if r["source"] == src)
        quota[src] = HELDOUT_TOKENS * EST_BYTES_PER_TOKEN * b / tot
    train_count = Counter()
    for rec, _, paras in kept:
        rec["split"] = "train"
        train_count.update(set(paras))
    order = sorted(range(len(kept)), key=lambda i: hashlib.sha256(
        f"bcir-bakeoff-v1|{kept[i][0]['source']}|{kept[i][0]['path']}".encode()).hexdigest())
    chosen = []
    got = {k: 0.0 for k in quota}
    for i in order:
        rec, t, paras = kept[i]
        if rec["bytes"] > MAX_HELDOUT_DOC_BYTES or got[rec["source"]] >= quota[rec["source"]]:
            continue
        rec["split"] = "heldout"
        train_count.subtract(set(paras))
        chosen.append(i)
        got[rec["source"]] += rec["bytes"]
    # strip against the final training set
    stripped_paras = 0
    texts = [t for _, t, _ in kept]
    for i in chosen:
        rec, t, _ = kept[i]
        out = []
        for para in t.split("\n\n"):
            ps = para.strip()
            if len(ps) >= PARA_MIN and train_count[hashlib.sha256(ps.encode()).digest()[:12]] > 0:
                stripped_paras += 1
                continue
            out.append(para)
        nt = norm("\n\n".join(out))
        if nt != t:
            rec["heldout_stripped_bytes"] = rec["bytes"] - len(nt.encode())
            rec["bytes"] = len(nt.encode())
            rec["sha256"] = hashlib.sha256(nt.encode()).hexdigest()
        texts[i] = nt
    kept = [(rec, texts[i], paras) for i, (rec, _, paras) in enumerate(kept)]
    moved = stripped_paras
    stats = {}
    for split in ("train", "heldout"):
        with open(a.out / f"curated_{split}.txt", "wb") as f:
            n = 0
            for rec, t, _ in kept:
                if rec["split"] == split:
                    if n:
                        f.write(b"\x00")
                    f.write(t.encode())
                    n += 1
        stats[split] = {"docs": n, "bytes": sum(r["bytes"] for r, _, _ in kept if r["split"] == split),
                        "by_source": {s: sum(r["bytes"] for r, _, _ in kept if r["split"] == split and r["source"] == s) for s in quota}}
    with open(a.out / "curated_docs.jsonl", "w") as f:
        for rec in index:
            f.write(json.dumps(rec, sort_keys=True) + "\n")
    summary = {"commits": commits, "docs_found": len(docs), "kept": len(kept),
               "dropped_exact": sum(r["split"] == "dropped_exact_duplicate" for r in index),
               "dropped_near": sum(r["split"] == "dropped_near_duplicate" for r in index),
               "heldout_paragraphs_stripped_for_overlap": moved, "splits": stats}
    (a.out / "curated_summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n")
    print(json.dumps(summary, indent=1, sort_keys=True))


if __name__ == "__main__":
    main()
