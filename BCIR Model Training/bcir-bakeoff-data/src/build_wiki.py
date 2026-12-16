#!/usr/bin/env python3
"""English Wikipedia sample and WikiText-103 test for the BCIR bake-off.

Needs network access to huggingface.co (downloads run through curl, so the usual proxy and CA
settings apply) and pyarrow. Disk: one parquet file at a time (~0.5 GB) plus the output text.

  python3 -I build_wiki.py --out DIR [--revision SHA] [--rate 0.09] [--keep-parquet]
  python3 -I build_wiki.py --out DIR --from-local WIKITEXT_PARQUET   # dry run, no network

Source: Hugging Face dataset wikimedia/wikipedia, config 20231101.en (columns id, url, title,
text). The revision is resolved once and written to wiki_summary.json; pass --revision to rebuild
the identical sample anywhere.

Selection is by a hash of the title only, so it does not depend on file order or on which host
runs it: u = first 8 bytes of SHA-256("bcir-bakeoff-v1|wiki|" + title) / 2^64.
  held out : u < 0.0006, then the lowest-u articles up to HELDOUT_BYTES (about 2M tokens)
  train    : 0.001 <= u < 0.001 + rate (rate 0.09 is about 450M tokens)
Articles whose title is a WikiText-103 validation or test article are dropped from both, so the
WikiText-103 test stays clean. Articles under 500 bytes (stubs, lists of links) are skipped.

Writes: wiki_train.txt and wiki_heldout.txt (NUL-separated "Title\\n\\ntext" documents, NFC),
wiki_docs.jsonl (title, id, u, bytes, split), wikitext103_test.txt (the raw test split as one
text, as published), wikitext103_test.jsonl (its articles), wiki_summary.json.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

HF = "https://huggingface.co"
WIKI_REPO = "wikimedia/wikipedia"
WIKI_CONFIG = "20231101.en"
WT_REPO = "Salesforce/wikitext"
WT_CONFIG = "wikitext-103-raw-v1"
HELDOUT_U = 0.0006
TRAIN_U0 = 0.001
HELDOUT_BYTES = 8_600_000  # about 2M tokens at ~4.3 bytes per token
MIN_BYTES = 500
SALT = "bcir-bakeoff-v1|wiki|"


def u_of(title: str) -> float:
    return int.from_bytes(hashlib.sha256((SALT + title).encode()).digest()[:8], "big") / 2**64


def curl(url: str, dest: Path | None = None) -> bytes:
    cmd = ["curl", "-fsSL", "--retry", "5", "--retry-delay", "5", url]
    if dest is not None:
        cmd[1:1] = ["-o", str(dest)]
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0:
        sys.exit(f"download failed ({r.returncode}): {url}\n{r.stderr.decode(errors='replace')}")
    return r.stdout


def hf_json(path: str):
    return json.loads(curl(f"{HF}/api/{path}"))


def norm(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\x00", "")
    text = unicodedata.normalize("NFC", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text.replace("<|endoftext|>", "<|end of text|>") + "\n"


WT_TITLE = re.compile(r"^ = ([^=].*?) = $")


def wikitext_articles(lines: list[str]) -> list[tuple[str, str]]:
    """Split WikiText raw lines into (title, text) articles at the top-level ' = Title = ' lines."""
    arts, title, buf = [], None, []
    for line in lines:
        m = WT_TITLE.match(line.rstrip("\n"))
        if m:
            if title is not None:
                arts.append((title, "".join(buf)))
            title, buf = m.group(1).strip(), [line]
        elif title is not None:
            buf.append(line)
    if title is not None:
        arts.append((title, "".join(buf)))
    return arts


def main() -> None:
    import pyarrow.parquet as pq

    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--revision", default=None, help="wikimedia/wikipedia commit; default: resolve main")
    ap.add_argument("--wikitext-revision", default=None)
    ap.add_argument("--rate", type=float, default=0.09)
    ap.add_argument("--keep-parquet", action="store_true")
    ap.add_argument("--from-local", type=Path, default=None, help="dry run: a WikiText parquet as the article source")
    a = ap.parse_args()
    out = a.out
    raw = out / "raw"
    raw.mkdir(parents=True, exist_ok=True)

    summary = {"salt": SALT, "rate": a.rate, "heldout_u": HELDOUT_U, "train_u0": TRAIN_U0,
               "heldout_bytes_target": HELDOUT_BYTES, "min_bytes": MIN_BYTES}

    # 1. WikiText-103 validation and test: titles to exclude, and the test text itself
    exclude: set[str] = set()
    if a.from_local is None:
        wrev = a.wikitext_revision or hf_json(f"datasets/{WT_REPO}/revision/main")["sha"]
        summary["wikitext_repo"], summary["wikitext_revision"] = WT_REPO, wrev
        for split in ("validation", "test"):
            f = raw / f"wt103_{split}.parquet"
            curl(f"{HF}/datasets/{WT_REPO}/resolve/{wrev}/{WT_CONFIG}/{split}-00000-of-00001.parquet", f)
            summary[f"wikitext103_{split}_parquet_sha256"] = hashlib.sha256(f.read_bytes()).hexdigest()
            lines = pq.read_table(f).column("text").to_pylist()
            arts = wikitext_articles(lines)
            exclude.update(t for t, _ in arts)
            if split == "test":
                (out / "wikitext103_test.txt").write_text("".join(lines), encoding="utf-8")
                with open(out / "wikitext103_test.jsonl", "w") as fj:
                    for t, body in arts:
                        fj.write(json.dumps({"title": t, "bytes": len(body.encode())}) + "\n")
                summary["wikitext103_test_articles"] = len(arts)
                summary["wikitext103_test_bytes"] = len("".join(lines).encode())
    summary["excluded_titles"] = len(exclude)

    # 2. the Wikipedia articles
    if a.from_local is not None:
        lines = pq.read_table(a.from_local).column("text").to_pylist()
        sources = [("local", [(t, f"local-{i}", body) for i, (t, body) in enumerate(wikitext_articles(lines))])]
        summary["source"] = f"dry run from {a.from_local.name}"
    else:
        rev = a.revision or hf_json(f"datasets/{WIKI_REPO}/revision/main")["sha"]
        summary["wiki_repo"], summary["wiki_config"], summary["wiki_revision"] = WIKI_REPO, WIKI_CONFIG, rev
        tree = hf_json(f"datasets/{WIKI_REPO}/tree/{rev}/{WIKI_CONFIG}")
        files = sorted(x["path"] for x in tree if x["path"].endswith(".parquet"))
        if not files:
            sys.exit("no parquet files listed for the Wikipedia config")
        summary["wiki_files"] = len(files)
        sources = [(p, None) for p in files]

    train_f = open(out / "wiki_train.txt", "wb")
    held: list[tuple[float, str, str, str]] = []
    docs = []
    n_train = b_train = n_seen = n_excl = n_short = 0
    file_sha = {}
    for name, local in sources:
        if local is None:
            f = raw / Path(name).name
            print(f"fetching {name}", file=sys.stderr, flush=True)
            curl(f"{HF}/datasets/{WIKI_REPO}/resolve/{summary['wiki_revision']}/{name}", f)
            file_sha[Path(name).name] = hashlib.sha256(f.read_bytes()).hexdigest()
            pf = pq.ParquetFile(f)
            rows = ((r["title"], str(r["id"]), r["text"]) for b in pf.iter_batches(batch_size=2048, columns=["id", "title", "text"]) for r in b.to_pylist())
        else:
            rows = iter(local)
        for title, aid, text in rows:
            n_seen += 1
            u = u_of(title)
            if u >= TRAIN_U0 + a.rate and u >= HELDOUT_U:
                continue
            if title in exclude:
                n_excl += 1
                continue
            body = norm(f"{title}\n\n{text}")
            nb = len(body.encode())
            if nb < MIN_BYTES:
                n_short += 1
                continue
            if u < HELDOUT_U:
                held.append((u, title, aid, body))
            elif TRAIN_U0 <= u < TRAIN_U0 + a.rate:
                if n_train:
                    train_f.write(b"\x00")
                train_f.write(body.encode())
                n_train += 1
                b_train += nb
                docs.append({"title": title, "id": aid, "u": round(u, 12), "bytes": nb, "split": "train"})
        if local is None and not a.keep_parquet:
            f.unlink()
    train_f.close()

    held.sort()
    hb = 0
    with open(out / "wiki_heldout.txt", "wb") as fh:
        n_held = 0
        for u, title, aid, body in held:
            if hb >= HELDOUT_BYTES:
                break
            if n_held:
                fh.write(b"\x00")
            fh.write(body.encode())
            hb += len(body.encode())
            n_held += 1
            docs.append({"title": title, "id": aid, "u": round(u, 12), "bytes": len(body.encode()), "split": "heldout"})
    with open(out / "wiki_docs.jsonl", "w") as fd:
        for d in docs:
            fd.write(json.dumps(d, ensure_ascii=False, sort_keys=True) + "\n")
    summary.update({"articles_seen": n_seen, "dropped_wikitext_titles": n_excl, "dropped_short": n_short,
                    "train_docs": n_train, "train_bytes": b_train, "heldout_docs": n_held, "heldout_bytes": hb,
                    "parquet_sha256": file_sha})
    (out / "wiki_summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n")
    print(json.dumps({k: v for k, v in summary.items() if k != "parquet_sha256"}, indent=1, sort_keys=True))


if __name__ == "__main__":
    main()
