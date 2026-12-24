#!/usr/bin/env python3
"""Mix the encoded Wikipedia and curated shards 80/20 and write one data order per seed.

  python3 -I build_mix.py --wiki WIKI_PREFIX --curated CUR_PREFIX --out DIR
         [--tokens 500000000] [--curated-share 0.2] [--seq 512] [--seeds 101,202,303]

Inputs are encode_shards outputs (PREFIX.bin uint16 LE, PREFIX.idx uint64 LE doc offsets; every
document already ends with the end-of-text id). The mixed stream is built from whole documents:
Wikipedia documents in a fixed shuffled order, each used once; curated documents in a fresh
shuffled order each pass (the curated set is small, so it repeats at large token counts). At
every step the source below its share gets the next piece (documents are cut into pieces of
at most 4096 tokens for this; a document's pieces stay in order). The stream is cut at
exactly --tokens (or less, if Wikipedia runs out first; the summary says so).

Writes:
  train_mix.bin            uint16 LE, the mixed training stream
  train_mix_sources.u8     one byte per 4096-token block: share of curated tokens in it, 0-255
  order_s{SEED}.u32        uint32 LE window indices, a permutation of 0..W-1, where window w covers
                           tokens [w*SEQ, w*SEQ + SEQ] (SEQ inputs plus the next token as target).
                           A trainer reads windows in this order, batch after batch; every arm
                           with the same seed then sees the same data in the same order.
  mix_summary.json

The shuffles use a fixed splitmix64 generator written out here (not numpy's), so any host with
Python 3 produces the same bytes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from array import array
from pathlib import Path

MASK = (1 << 64) - 1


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
        # rejection sampling: unbiased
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


def load(prefix: str):
    toks = array("H")
    with open(prefix + ".bin", "rb") as f:
        toks.frombytes(f.read())
    idx = array("Q")
    with open(prefix + ".idx", "rb") as f:
        idx.frombytes(f.read())
    if toks.itemsize != 2 or idx.itemsize != 8:
        raise SystemExit("unexpected array item sizes on this platform")
    import sys
    if sys.byteorder != "little":
        toks.byteswap(); idx.byteswap()
    assert idx[-1] == len(toks), prefix
    return toks, idx


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wiki", required=True)
    ap.add_argument("--curated", required=True)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--tokens", type=int, default=500_000_000)
    ap.add_argument("--curated-share", type=float, default=0.2)
    ap.add_argument("--seq", type=int, default=512)
    ap.add_argument("--seeds", default="101,202,303")
    ap.add_argument("--mix-seed", type=int, default=20261215)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    wt, wi = load(a.wiki)
    ct, ci = load(a.curated)
    nw, nc = len(wi) - 1, len(ci) - 1
    # units: documents cut into pieces of at most UNIT tokens, in shuffled document order (a
    # document's pieces stay in sequence), so a long transcript can't swing the 80/20 share
    UNIT = 4096

    def units(idx, order):
        for d in order:
            for st in range(idx[d], idx[d + 1], UNIT):
                yield st, min(st + UNIT, idx[d + 1])

    witer = units(wi, shuffle(nw, a.mix_seed ^ 0x57494B49))
    cpass = 0
    citer = units(ci, shuffle(nc, a.mix_seed ^ 0x43555200))
    share_c = a.curated_share
    got = {"w": 0, "c": 0}
    out = array("H")
    runs = []  # (source, length)
    wiki_exhausted = False
    wdocs_tokens = 0
    while len(out) < a.tokens:
        total = max(1, got["w"] + got["c"])
        pick = "c" if got["c"] / total < share_c else "w"
        if pick == "w":
            nxt = next(witer, None)
            if nxt is None:
                wiki_exhausted = True
                break
            seg = wt[nxt[0]:nxt[1]]
        else:
            nxt = next(citer, None)
            if nxt is None:
                cpass += 1
                citer = units(ci, shuffle(nc, a.mix_seed ^ 0x43555200 ^ ((cpass * 0x9E3779B97F4A7C15) & MASK)))
                nxt = next(citer)
            seg = ct[nxt[0]:nxt[1]]
        seg = seg[:a.tokens - len(out)]
        out.extend(seg)
        runs.append((pick == "c", len(seg)))
        got[pick] += len(seg)
    wpos = got["w"]
    # per 4096-token block, the curated share of its tokens (0..255)
    blocks = bytearray()
    cur_in_block = pos_in_block = 0
    for is_c, n in runs:
        while n:
            take = min(n, 4096 - pos_in_block)
            if is_c:
                cur_in_block += take
            pos_in_block += take
            n -= take
            if pos_in_block == 4096:
                blocks.append(round(255 * cur_in_block / 4096)); cur_in_block = pos_in_block = 0
    if pos_in_block:
        blocks.append(round(255 * cur_in_block / pos_in_block))
    data = out.tobytes() if __import__("sys").byteorder == "little" else (lambda x: (x.byteswap(), x.tobytes())[1])(array("H", out))
    (a.out / "train_mix.bin").write_bytes(data)
    (a.out / "train_mix_sources.u8").write_bytes(bytes(blocks))
    W = (len(out) - 1) // a.seq
    orders = {}
    for s in (int(x) for x in a.seeds.split(",") if x):
        p = array("I", shuffle(W, 0xB0A7D000 ^ s))
        if __import__("sys").byteorder != "little":
            p.byteswap()
        f = a.out / f"order_s{s}.u32"
        f.write_bytes(p.tobytes())
        orders[str(s)] = {"file": f.name, "windows": W, "sha256": hashlib.sha256(f.read_bytes()).hexdigest()}
    summary = {"tokens": len(out), "wiki_tokens": got["w"], "curated_tokens": got["c"],
               "curated_share": round(got["c"] / max(1, len(out)), 6), "wiki_tokens_available": len(wt), "wiki_docs_available": nw,
               "curated_docs": nc, "curated_passes": round(got["c"] / max(1, len(ct)), 3),
               "wiki_exhausted_before_target": wiki_exhausted, "requested_tokens": a.tokens, "seq": a.seq,
               "window_tokens": a.seq + 1, "mix_seed": a.mix_seed, "orders": orders,
               "train_mix_sha256": hashlib.sha256(data).hexdigest()}
    (a.out / "mix_summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n")
    print(json.dumps(summary, indent=1, sort_keys=True))


if __name__ == "__main__":
    main()
