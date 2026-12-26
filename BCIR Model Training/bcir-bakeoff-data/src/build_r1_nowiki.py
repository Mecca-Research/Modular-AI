#!/usr/bin/env python3
"""Build the no-Wikipedia R1 data for the bake-off (Modular-AI #241 step 1, 2026-12-24).

  python3 -I build_r1_nowiki.py --curated CURATED_DIR --tokenizer TOKENIZER.json \
         --encoder ENCODE_SHARDS_BIN --out OUT_DIR [--seeds 101,202,303] [--seq 512]

Inputs: the curated corpus (`curated/` of the bake-off data: BCIR docs and specs plus the GPT Data
transcripts, already split by document into train and held-out, with held-out paragraphs that
appear in training removed) and a BPE-8192 fitted on curated train only.

1. Split by document before any windowing. The 28 held-out documents are cut into a frozen dev set
   and a locked test set: within each source (bcir_docs, gpt_data), documents in SHA-256 order of
   "r1-nowiki-v1|source|path" alternate dev, test, dev, ... Training documents never move.
2. Encode train, dev and test (each per source too) with BCIR's own encoder (byte round trip checked).
3. Training stream: every training document once, in a splitmix64 shuffled order (seed 20261224),
   each followed by the end-of-text id. One window order per seed: window w is tokens
   [w*SEQ, w*SEQ + SEQ]; order_s{SEED}.u32 is a permutation of all windows.
4. token_bytes.u16: the byte length of every token id (end-of-text = 0), for raw-byte BPB.
5. r1_manifest.json: counts and the SHA-256 of every file written.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from array import array
from pathlib import Path

MASK = (1 << 64) - 1
STREAM_SEED = 20261224


class SplitMix64:
    def __init__(self, seed: int):
        self.s = seed & MASK

    def next(self) -> int:
        self.s = (self.s + 0x9E3779B97F4A7C15) & MASK
        z = self.s
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & MASK
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & MASK
        return z ^ (z >> 31)

    def below(self, n: int) -> int:
        lim = (1 << 64) - ((1 << 64) % n)
        while True:
            x = self.next()
            if x < lim:
                return x % n


def shuffle(n: int, seed: int) -> list[int]:
    r, p = SplitMix64(seed), list(range(n))
    for i in range(n - 1, 0, -1):
        j = r.below(i + 1)
        p[i], p[j] = p[j], p[i]
    return p


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def bytes_to_unicode() -> dict[int, str]:
    bs = list(range(ord("!"), ord("~") + 1)) + list(range(ord("¡"), ord("¬") + 1)) + list(range(ord("®"), ord("ÿ") + 1))
    cs = bs[:]
    n = 0
    for b in range(256):
        if b not in bs:
            bs.append(b)
            cs.append(256 + n)
            n += 1
    return dict(zip(bs, map(chr, cs)))


def token_bytes(tokenizer: Path) -> tuple[list[bytes], int]:
    d = json.loads(tokenizer.read_text(encoding="utf-8"))
    inv = {v: k for k, v in bytes_to_unicode().items()}
    vocab = d["model"]["vocab"]
    eot = d["added_tokens"][0]["id"]
    size = max(max(vocab.values()), eot) + 1
    out = [b""] * size
    for s, i in vocab.items():
        out[i] = bytes(inv[c] for c in s)
    return out, eot


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--curated", required=True, type=Path)
    ap.add_argument("--tokenizer", required=True, type=Path)
    ap.add_argument("--encoder", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--seeds", default="101,202,303")
    ap.add_argument("--seq", type=int, default=512)
    ap.add_argument("--threads", type=int, default=4)
    a = ap.parse_args()
    out = a.out
    (out / "text").mkdir(parents=True, exist_ok=True)
    (out / "shards").mkdir(parents=True, exist_ok=True)

    # 1. held-out documents, matched to the index by SHA-256
    index = [json.loads(x) for x in (a.curated / "curated_docs.jsonl").read_text().splitlines()]
    held = [r for r in index if r["split"] == "heldout"]
    texts = (a.curated / "curated_heldout.txt").read_bytes().split(b"\x00")
    assert len(texts) == len(held), (len(texts), len(held))
    for r, t in zip(held, texts):
        assert hashlib.sha256(t).hexdigest() == r["sha256"], r["path"]
    split = {}
    for src in ("bcir_docs", "gpt_data"):
        docs = sorted((r for r in held if r["source"] == src),
                      key=lambda r: hashlib.sha256(f"r1-nowiki-v1|{src}|{r['path']}".encode()).hexdigest())
        for i, r in enumerate(docs):
            split[r["path"]] = "dev" if i % 2 == 0 else "test"
    parts: dict[str, list[bytes]] = {}
    for r, t in zip(held, texts):
        s = split[r["path"]]
        parts.setdefault(s, []).append(t)
        parts.setdefault(f"{s}_{r['source']}", []).append(t)
    split_rec = [{"path": r["path"], "source": r["source"], "bytes": r["bytes"], "split": split[r["path"]]}
                 for r in held]
    for name, docs in parts.items():
        (out / "text" / f"{name}.txt").write_bytes(b"\x00".join(docs))

    # 2. encode
    enc = {}
    names = ["train"] + sorted(parts)
    for name in names:
        src = a.curated / "curated_train.txt" if name == "train" else out / "text" / f"{name}.txt"
        res = subprocess.run([str(a.encoder), str(a.tokenizer), str(src), str(out / "shards" / name), str(a.threads)],
                             check=True, capture_output=True, text=True)
        enc[name] = json.loads(res.stdout.strip().splitlines()[-1])

    # 3. training stream: documents shuffled once, each used once
    toks = array("H")
    toks.frombytes((out / "shards" / "train.bin").read_bytes())
    idx = array("Q")
    idx.frombytes((out / "shards" / "train.idx").read_bytes())
    ndoc = len(idx) - 1
    stream = array("H")
    for d in shuffle(ndoc, STREAM_SEED):
        stream.extend(toks[idx[d]: idx[d + 1]])
    (out / "train_nowiki.bin").write_bytes(stream.tobytes())
    windows = (len(stream) - 1) // a.seq
    seeds = [int(s) for s in a.seeds.split(",")]
    for s in seeds:
        (out / f"order_s{s}.u32").write_bytes(array("I", shuffle(windows, s)).tobytes())

    # 4. byte length per token id
    tb, eot = token_bytes(a.tokenizer)
    (out / "token_bytes.u16").write_bytes(array("H", [len(b) for b in tb]).tobytes())

    # bytes per token on each shard (content bytes / tokens incl. end-of-text)
    stats = {}
    for name in names:
        t = array("H")
        t.frombytes((out / "shards" / f"{name}.bin").read_bytes())
        nbytes = sum(len(tb[x]) for x in t)
        stats[name] = {"tokens": len(t), "bytes": nbytes, "bytes_per_token": round(nbytes / len(t), 4)}

    man = {
        "built": "2026-12-24",
        "what": "no-Wikipedia R1 mix: curated BCIR docs + GPT Data, BPE-8192 fitted on curated train only",
        "stream_seed": STREAM_SEED,
        "seq": a.seq,
        "train_docs": ndoc,
        "stream_tokens": len(stream),
        "windows": windows,
        "seeds": seeds,
        "eot_id": eot,
        "heldout_split": split_rec,
        "encode": enc,
        "shard_stats": stats,
        "files": {},
    }
    for p in sorted(out.rglob("*")):
        if p.is_file() and p.name != "r1_manifest.json":
            man["files"][str(p.relative_to(out))] = {"bytes": p.stat().st_size, "sha256": sha(p)}
    tk = a.tokenizer
    man["files"]["tokenizer.json (input)"] = {"bytes": tk.stat().st_size, "sha256": sha(tk)}
    (out / "r1_manifest.json").write_text(json.dumps(man, indent=1) + "\n")
    print(json.dumps({k: man[k] for k in ("train_docs", "stream_tokens", "windows", "shard_stats")}, indent=1))


if __name__ == "__main__":
    main()
