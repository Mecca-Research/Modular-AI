#!/usr/bin/env python3
"""Rewrite recall test files (.rcl, synthetic vocab 512) into the language models' BPE ids.

  python3 -I rcl_to_bpe.py TOKENIZER.json OUTDIR FILE.rcl...

R0 trains small models on the synthetic vocabulary directly. From R1 on the arms are language
models on the BPE-8192 tokenizer, so the same recall tests are given to them in their own ids:
every synthetic id maps to one BPE token that is a whole word by itself, so the tests stay exactly
the same tests. Keys, values and filler are distinct lowercase words (" apple"-like tokens) drawn
in a fixed hash order; digits are the digit tokens; the markers are punctuation tokens.

PAD and BOS both map to the end-of-text id (PAD is never scored). Every other id maps one-to-one.
The output keeps the .rcl layout with vocab = the tokenizer's size and flags bit 0 set; targets
are mapped the same way (0xFFFF still means not scored). Writes bpe_map.json with the table.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

import numpy as np

SALT = "bcir-bakeoff-v1|rcl-map|"
IGN = 0xFFFF


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print(__doc__)
        return 2
    tok = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    out = Path(argv[1])
    out.mkdir(parents=True, exist_ok=True)
    vocab = tok["model"]["vocab"]
    eot = [t["id"] for t in tok["added_tokens"] if t["content"] == "<|endoftext|>"][0]
    V = max(max(vocab.values()), eot) + 1

    def need(*cands: str) -> int:
        for c in cands:
            if c in vocab:
                return vocab[c]
        raise SystemExit(f"none of {cands} is a single token")

    table = np.full(512, -1, dtype=np.int64)
    table[0] = eot  # PAD
    table[1] = eot  # BOS
    table[2] = need("Ċ")             # EOS: newline
    table[3] = need("Ġ?", "?")       # QRY
    table[4] = need(",")             # SEP
    table[5] = need(":")             # RECALL
    table[6] = need("Ġ=", "=")       # KEYIS
    table[7] = need("?")             # ASK
    for d in range(10):
        table[54 + d] = need(str(d))
    used = set(int(x) for x in table if x >= 0)
    words = sorted((k for k, v in vocab.items() if re.fullmatch(r"Ġ[a-z]{3,9}", k) and v not in used),
                   key=lambda k: hashlib.sha256((SALT + k).encode()).hexdigest())
    need_n = 46 + 224 + 224
    if len(words) < need_n:
        raise SystemExit(f"only {len(words)} word tokens, need {need_n}")
    ids = [vocab[w] for w in words[:need_n]]
    table[8:54] = ids[:46]
    table[64:288] = ids[46:270]
    table[288:512] = ids[270:494]
    assert (table >= 0).all()
    assert len(set(table[1:].tolist())) == 511, "map must be one-to-one apart from PAD"
    inv_name = {v: k for k, v in vocab.items()}
    (out / "bpe_map.json").write_text(json.dumps(
        {"tokenizer_sha256": hashlib.sha256(Path(argv[0]).read_bytes()).hexdigest(), "eot_id": eot,
         "map": [{"synthetic": i, "bpe": int(table[i]), "token": inv_name.get(int(table[i]), "<|endoftext|>")} for i in range(512)]},
        indent=0, ensure_ascii=False) + "\n", encoding="utf-8")
    for f in argv[2:]:
        raw = bytearray(Path(f).read_bytes())
        h = np.frombuffer(bytes(raw[8:40]), "<u4").copy()
        n, T = int(h[2]), int(h[3])
        N = n * T
        inp = np.frombuffer(bytes(raw), "<u2", N, 64)
        tgt = np.frombuffer(bytes(raw), "<u2", N, 64 + 2 * N)
        mi = table[inp].astype("<u2")
        mt = np.where(tgt == IGN, IGN, table[np.minimum(tgt, 511)]).astype("<u2")
        h[1] = V
        h[7] |= 1
        raw[8:40] = h.astype("<u4").tobytes()
        raw[64:64 + 2 * N] = mi.tobytes()
        raw[64 + 2 * N:64 + 4 * N] = mt.tobytes()
        # check: mapping back (EOT -> BOS/PAD as originally) gives the original file
        back = np.full(V, -1, dtype=np.int64)
        for i in range(1, 512):
            back[table[i]] = i
        ri = back[mi.astype(np.int64)]
        ri[(inp == 0)] = 0
        assert np.array_equal(ri, inp.astype(np.int64)), f
        dst = out / (Path(f).stem + ".bpe.rcl")
        dst.write_bytes(bytes(raw))
    print(json.dumps({"files": len(argv) - 2, "vocab": V, "eot_id": eot}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
