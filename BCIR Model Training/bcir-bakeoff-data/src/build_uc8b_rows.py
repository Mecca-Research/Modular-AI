#!/usr/bin/env python3
"""UC-8b fixed input rows for the R1-lite BPE-8192, ported from BCIR #853's SLM-1 protocol.

  python3 -I build_uc8b_rows.py --archive DIR853 --tokenizer TOKENIZER.json --stream TRAIN.bin \
         --width 256 --out OUT_DIR

#853 (`training/tools/slm/prepare.py`, `feature_table`) gives every token a 192-bit code: six 24-bit
hashes (general category, script or MIXED, block, worst IDNA status, first identifier status, and the
pair (max combining class, scalar count)) plus the low 24 bits of the first scalar's UCA primary and
confusable class; each bit becomes +-0.006. Those values come from the UC-8b generation
g-10d1b427d12456d1 (2,285 scalars), which this host cannot rebuild (its build reads unicode.org).

#853's archive (Modular-AI `bcir-uc8b-b1-slm1-study`, data.npz + tokenizer.json) holds the code of
every one of those 2,285 scalars, because its scalar-aligned tokenizer has one token per admitted
scalar. Each field of a single-scalar code is read back exactly: the six hashed fields by matching
sha256("key/value")[:3] for the value set seen, and the two numeric fields as 24-bit integers. A
multi-scalar token of our tokenizer is then reduced exactly as #853's `reduce_token` does.

Our tokenizer differs from #853's in two ways, so two rules are added:
- a token whose bytes are not whole UTF-8 scalars, or that holds a scalar outside the 2,285, gets a
  zero row (#853 refuses such tokens; ours can't, since it is byte-level);
- a token's leading spaces are dropped before the reduction (our words keep their leading space;
  #853's pre-tokenizer splits spaces off, so its word tokens start with a letter). A token of spaces
  only keeps them.
Rows fill the first 192 of `width` dimensions; the rest are zero.

Shuffle control (#853): permute whole rows among tokens that have one, within groups of 256 sorted by
training-stream frequency then id, numpy default_rng(7159). Same permutation for every seed.
Random control (added 2026-12-24 for the fixed-row check): the same tokens get rows, at the same scale,
but every one of the 192 signs is drawn at random (numpy default_rng(20261224)), so the rows carry no
Unicode information and no shared structure between tokens.
Writes uc8b_rows.f32, uc8b_shuffled_rows.f32, uc8b_random_rows.f32 (vocab x width FP32 LE), uc8b_rows.json.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np

SCALE = 0.006
KEYS = ("gc", "script", "block", "idna", "identifier", "shape")
SEVERITY = ("valid", "deviation", "mapped", "ignored", "disallowed")


def code(key: str, value) -> bytes:
    return hashlib.sha256(f"{key}/{value}".encode()).digest()[:3]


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


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--archive", required=True, type=Path)
    ap.add_argument("--tokenizer", required=True, type=Path)
    ap.add_argument("--stream", required=True, type=Path)
    ap.add_argument("--width", type=int, default=256)
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args()

    # 1. #853 payloads and per-scalar codes
    tj = json.loads((a.archive / "tokenizer.json").read_text())
    payload = {b + 4: bytes([b]) for b in range(256)}
    for left, right, tok in tj["merges"]:
        payload[tok] = payload[left] + payload[right]
    feats = np.load(a.archive / "data.npz", allow_pickle=False)["features"]
    bits = feats > 0
    nz = np.abs(feats).sum(1) > 0
    scal = {}
    for tok, raw in payload.items():
        if not nz[tok]:
            continue
        try:
            s = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if len(s) == 1:
            scal[ord(s)] = np.packbits(bits[tok]).tobytes()  # 24 bytes
    # field decoders
    known = {
        "gc": ["Lu", "Ll", "Lt", "Lm", "Lo", "Mn", "Mc", "Me", "Nd", "Nl", "No", "Pc", "Pd", "Ps", "Pe", "Pi",
               "Pf", "Po", "Sm", "Sc", "Sk", "So", "Zs", "Zl", "Zp", "Cc", "Cf", "Cs", "Co", "Cn"],
        "idna": list(SEVERITY),
    }
    rows = {}
    unknown = {k: set() for k in KEYS}
    for cp, c in scal.items():
        parts = [c[3 * i: 3 * i + 3] for i in range(8)]
        rows[cp] = {"codes": parts, "uca": int.from_bytes(parts[6], "little"),
                    "confusable": int.from_bytes(parts[7], "little")}
    # learn value names where they are enumerable; other fields are compared by code only
    by_code = {}
    for k, vals in known.items():
        for v in vals:
            by_code[(k, code(k, v))] = v
    shape_ccc = {code("shape", (ccc, 1)): ccc for ccc in range(256)}
    for cp, r in rows.items():
        p = r["codes"]
        r["gc"] = by_code.get(("gc", p[0]))
        r["idna"] = by_code.get(("idna", p[3]))
        r["ccc"] = shape_ccc.get(p[5])
        for k, idx in (("gc", 0), ("idna", 3)):
            if r[k] is None:
                unknown[k].add(p[idx])
        if r["ccc"] is None:
            unknown["shape"].add(p[5])
    mixed = code("script", "MIXED")

    # 2. our tokenizer's token bytes
    d = json.loads(a.tokenizer.read_text())
    inv = {v: k for k, v in bytes_to_unicode().items()}
    V = max(d["model"]["vocab"].values()) + 2
    tb = [b""] * V
    for s, i in d["model"]["vocab"].items():
        tb[i] = bytes(inv[ch] for ch in s)

    table = np.zeros((V, a.width), np.float32)
    status = {"rows": 0, "partial_utf8": 0, "outside_inventory": 0, "special": 0, "nonascii_rows": 0}
    for tok in range(V):
        raw = tb[tok]
        if not raw:
            status["special"] += 1
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            status["partial_utf8"] += 1
            continue
        core = text.lstrip(" ") or text
        if any(ord(ch) not in rows for ch in core):
            status["outside_inventory"] += 1
            continue
        group = [rows[ord(ch)] for ch in core]
        first = group[0]
        scripts = {g["codes"][1] for g in group}
        idna = [g["idna"] for g in group]
        ccc = [g["ccc"] for g in group]
        if None in idna or None in ccc:
            raise SystemExit(f"undecoded field in token {tok}")
        parts = [
            first["codes"][0],
            first["codes"][1] if len(scripts) == 1 else mixed,
            first["codes"][2],
            code("idna", max(idna, key=SEVERITY.index)),
            first["codes"][4],
            code("shape", (max(ccc), len(core))),
            first["codes"][6],
            first["codes"][7],
        ]
        b = np.unpackbits(np.frombuffer(b"".join(parts), np.uint8))
        table[tok, :192] = (2 * b.astype(np.float32) - 1) * SCALE
        status["rows"] += 1
        status["nonascii_rows"] += int(not core.isascii())

    # check: a single-scalar token rebuilt here equals #853's row bit for bit
    checked = 0
    for tok in range(V):
        raw = tb[tok]
        try:
            s = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if len(s) == 1 and ord(s) in scal:
            assert np.packbits(table[tok, :192] > 0).tobytes() == scal[ord(s)], tok
            checked += 1

    # 3. shuffle control
    stream = np.fromfile(a.stream, dtype="<u2")
    freq = np.bincount(stream, minlength=V)
    has = [t for t in range(V) if np.abs(table[t]).sum() > 0]
    order = sorted(has, key=lambda t: (-int(freq[t]), t))
    rng = np.random.default_rng(7159)
    perm = np.arange(V)
    for i in range(0, len(order), 256):
        g = order[i: i + 256]
        perm[g] = rng.permutation(g)
    shuffled = table[perm]
    random_rows = np.zeros_like(table)
    signs = np.random.default_rng(20261224).integers(0, 2, size=(len(has), 192))
    random_rows[has, :192] = (2 * signs.astype(np.float32) - 1) * SCALE

    a.out.mkdir(parents=True, exist_ok=True)
    table.astype("<f4").tofile(a.out / "uc8b_rows.f32")
    shuffled.astype("<f4").tofile(a.out / "uc8b_shuffled_rows.f32")
    random_rows.astype("<f4").tofile(a.out / "uc8b_random_rows.f32")
    np.save(a.out / "uc8b_permutation.npy", perm)
    covered = float(freq[has].sum() / freq.sum())
    rec = {
        "protocol": "BCIR #853 feature_table + shuffle, ported (see module docstring)",
        "generation": "g-10d1b427d12456d1",
        "archive_sha256": {
            "data.npz": hashlib.sha256((a.archive / "data.npz").read_bytes()).hexdigest(),
            "tokenizer.json": hashlib.sha256((a.archive / "tokenizer.json").read_bytes()).hexdigest(),
        },
        "scalars_recovered": len(scal),
        "undecoded_codes": {k: len(v) for k, v in unknown.items() if v},
        "vocab": V, "width": a.width, "scale": SCALE,
        "token_status": status,
        "single_scalar_tokens_checked_against_853": checked,
        "train_token_share_with_row": round(covered, 4),
        "rows_sha256": hashlib.sha256(table.astype("<f4").tobytes()).hexdigest(),
        "shuffled_rows_sha256": hashlib.sha256(shuffled.astype("<f4").tobytes()).hexdigest(),
        "random_rows_sha256": hashlib.sha256(random_rows.astype("<f4").tobytes()).hexdigest(),
        "row_norm_equal": bool(np.allclose(np.linalg.norm(table, axis=1)[perm], np.linalg.norm(shuffled, axis=1))),
    }
    (a.out / "uc8b_rows.json").write_text(json.dumps(rec, indent=1) + "\n")
    print(json.dumps(rec, indent=1))


if __name__ == "__main__":
    main()
