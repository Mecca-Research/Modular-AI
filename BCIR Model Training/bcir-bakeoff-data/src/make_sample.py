#!/usr/bin/env python3
"""Tokenizer training sample: about 80% Wikipedia and 20% curated text by bytes, as the plan says.

  python3 -I make_sample.py --wiki wiki_train.txt --curated curated_train.txt --out sample.txt [--mb 200]

Documents are taken from each source in SHA-256 order of their bytes (salted), so the sample
depends only on the inputs. Documents are kept whole except that each is cut at 1 MB, so one huge
transcript can't dominate the curated share. Output is NUL-separated, like the inputs.
"""
import argparse, hashlib, json
from pathlib import Path

SALT = b"bcir-bakeoff-v1|tok-sample|"
CUT = 1_000_000

def take(path: Path, budget: int):
    docs = [d for d in path.read_bytes().split(b"\0") if d]
    docs.sort(key=lambda d: hashlib.sha256(SALT + d).digest())
    out, n = [], 0
    for d in docs:
        if n >= budget:
            break
        d = d[:CUT]
        while d and (d[-1] & 0xC0) == 0x80:  # don't end inside a UTF-8 character
            d = d[:-1]
        if d and d[-1] >= 0xC0:
            d = d[:-1]
        out.append(d); n += len(d)
    return out, n, len(docs)

ap = argparse.ArgumentParser()
ap.add_argument("--wiki", required=True, type=Path)
ap.add_argument("--curated", required=True, type=Path)
ap.add_argument("--out", required=True, type=Path)
ap.add_argument("--mb", type=float, default=200)
a = ap.parse_args()
w, wb, wn = take(a.wiki, int(a.mb * 0.8e6))
c, cb, cn = take(a.curated, int(a.mb * 0.2e6))
a.out.write_bytes(b"\0".join(w + c))
print(json.dumps({"wiki_docs": len(w), "wiki_bytes": wb, "curated_docs": len(c), "curated_bytes": cb,
                  "sample_bytes": a.out.stat().st_size, "sha256": hashlib.sha256(a.out.read_bytes()).hexdigest()}))
