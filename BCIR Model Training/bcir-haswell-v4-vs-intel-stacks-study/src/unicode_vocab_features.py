"""Build deterministic UC-8b (Unicode 17.0) F=156 feature matrices for BPE-4096 & scalar banks.

Uses BCIR's vendored Unicode 17.0 UCD / UCA / UTS #39 / IDNA tables directly
(training/tools/unicode/), matching the exact SLM-7/H2-A2 F=156 feature schema
(gc=31, script=16, wb=20, gb=15, idna=6, size=8, props=12, uca=24, skel=24).
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import numpy as np

_HERE = Path(__file__).resolve()
_DEFAULT_BCIR = _HERE.parents[4] / "Binary-Correspondence-Intermediate-Representation" if len(_HERE.parents) > 4 else _HERE.parent
BCIR_ROOT = Path(os.environ.get("BCIR_ROOT", str(_DEFAULT_BCIR)))
UCD_TOOLS = (
    BCIR_ROOT / "database/tools/unicode"
    if (BCIR_ROOT / "database/tools/unicode").exists()
    else (BCIR_ROOT / "training/tools/unicode")
)
if UCD_TOOLS.exists() and str(UCD_TOOLS) not in sys.path:
    sys.path.insert(0, str(UCD_TOOLS))

CATS = (("gc", 31), ("script", 16), ("wb", 20), ("gb", 15), ("idna", 6), ("size", 8))
F_DIM = sum(n for _, n in CATS) + 12 + 24 + 24  # 156


def _gpt2_unicode_to_bytes() -> dict[str, int]:
    bs = (
        list(range(ord("!"), ord("~") + 1))
        + list(range(ord("¡"), ord("¬") + 1))
        + list(range(ord("®"), ord("ÿ") + 1))
    )
    cs = list(bs)
    n = 0
    for b in range(256):
        if b not in bs:
            bs.append(b)
            cs.append(256 + n)
            n += 1
    return {chr(c): b for b, c in zip(bs, cs)}


def _hash_bits(tag: bytes, payload: bytes, n_bits: int) -> np.ndarray:
    h = hashlib.sha256(tag + payload).digest()
    val = int.from_bytes(h[:8], "little")
    bits = np.array([(val >> i) & 1 for i in range(n_bits)], dtype=np.float32)
    return 2.0 * bits - 1.0


# Fixed canonical Unicode 17.0 category-to-column mappings (independent of encounter order).
# Leading indices match the canonical ASCII/BPE-4096 column slots; remaining Unicode 17.0
# categories occupy fixed deterministic slots, with a SHA-256 fallback for any unlisted value.
GC_COLUMN_MAP: dict[str, int] = {
    "Cc": 0, "Zs": 1, "Po": 2, "Sc": 3, "Ps": 4, "Pe": 5, "Sm": 6, "Pd": 7,
    "Nd": 8, "Lu": 9, "Sk": 10, "Pc": 11, "Ll": 12, "So": 13, "Pf": 14, "Pi": 15,
    "Co": 16, "Mn": 17, "Cf": 18, "Lt": 19, "Lm": 20, "Lo": 21, "Mc": 22, "Me": 23,
    "Nl": 24, "No": 25, "Zl": 26, "Zp": 27, "Cs": 28, "Cn": 29,
}
SCRIPT_COLUMN_MAP: dict[str, int] = {
    "Zyyy": 0, "Latn": 1, "Zzzz": 2, "Zinh": 3, "Grek": 4, "Cyrl": 5, "Armn": 6, "Geor": 7,
    "Arab": 8, "Hebr": 9, "Deva": 10, "Hani": 11, "Hira": 12, "Kana": 13, "Hang": 14, "Copt": 15,
}
WB_COLUMN_MAP: dict[str, int] = {
    "Other": 0, "LF": 1, "Newline": 2, "CR": 3, "WSegSpace": 4, "Double_Quote": 5,
    "Single_Quote": 6, "MidNum": 7, "MidNumLet": 8, "Numeric": 9, "MidLetter": 10,
    "ALetter": 11, "ExtendNumLet": 12, "Extend": 13, "Format": 14, "Katakana": 15,
    "Hebrew_Letter": 16, "Regional_Indicator": 17, "ZWJ": 18, "E_Base": 19,
}
GB_COLUMN_MAP: dict[str, int] = {
    "Control": 0, "LF": 1, "CR": 2, "Other": 3, "Extend": 4, "Prepend": 5,
    "SpacingMark": 6, "ZWJ": 7, "Regional_Indicator": 8, "L": 9, "V": 10,
    "T": 11, "LV": 12, "LVT": 13, "Extended_Pictographic": 14,
}
IDNA_COLUMN_MAP: dict[str, int] = {
    "valid": 0, "mapped": 1, "disallowed": 2, "ignored": 3,
    "deviation": 4, "disallowed_STD3_valid": 5,
}


def _fixed_bucket(table: dict[str, int], tag: bytes, key: str, limit: int) -> int:
    idx = table.get(key)
    if idx is not None:
        return idx % limit
    h = hashlib.sha256(tag + key.encode("utf-8")).digest()
    return int.from_bytes(h[:4], "little") % limit


def export_feature_schema() -> dict:
    """Return the fixed, order-independent UC-8b F=156 column schema."""
    return {
        "schema_version": "uc8b_f156_canonical_v1",
        "f_dim": F_DIM,
        "cats": [{"name": n, "width": w} for n, w in CATS],
        "gc": dict(GC_COLUMN_MAP),
        "script": dict(SCRIPT_COLUMN_MAP),
        "wb": dict(WB_COLUMN_MAP),
        "gb": dict(GB_COLUMN_MAP),
        "idna": dict(IDNA_COLUMN_MAP),
    }


class UC8bFeatureExtractor:
    """Exact Unicode 17.0 UC-8b feature extractor matching SLM-7/H2-A2 F=156 layout."""

    def __init__(self):
        import unicodedata as ud
        import collate
        import idna as u_idna
        import security
        import segment

        self._ud = ud
        self.sec = security.build()
        self.uca = collate.build()
        self.scripts = self.sec.scripts
        self.seg = segment.build()
        self.idna = u_idna.build()

    def scalar_features(self, ch: str) -> np.ndarray:
        cp = ord(ch)
        vec = np.zeros(F_DIM, dtype=np.float32)
        gc_s = self._ud.category(ch)
        sc_info = self.scripts.lookup(cp)
        sc_s = str(sc_info[0] if isinstance(sc_info, tuple) else sc_info)
        seg_p = self.seg.lookup(cp)
        gb_s = str(seg_p[0] if isinstance(seg_p, tuple) else seg_p)
        wb_s = str(seg_p[1] if isinstance(seg_p, tuple) and len(seg_p) > 1 else seg_p)
        id_e = self.idna.lookup(cp)
        id_s = str(id_e[0] if isinstance(id_e, tuple) else id_e)
        nbytes = min(len(ch.encode("utf-8")), 7)

        off = 0
        for val, limit in (
            (_fixed_bucket(GC_COLUMN_MAP, b"GC:", gc_s, 31), 31),
            (_fixed_bucket(SCRIPT_COLUMN_MAP, b"SC:", sc_s, 16), 16),
            (_fixed_bucket(WB_COLUMN_MAP, b"WB:", wb_s, 20), 20),
            (_fixed_bucket(GB_COLUMN_MAP, b"GB:", gb_s, 15), 15),
            (_fixed_bucket(IDNA_COLUMN_MAP, b"IDNA:", id_s, 6), 6),
            (nbytes, 8),
        ):
            vec[off + val] = 1.0
            off += limit

        # 12 structural binary Unicode properties
        pbits = [
            1.0 if ch.isalpha() else 0.0,
            1.0 if ch.isdigit() else 0.0,
            1.0 if ch.isspace() else 0.0,
            1.0 if ch.isupper() else 0.0,
            1.0 if ch.islower() else 0.0,
            1.0 if cp < 128 else 0.0,
            1.0 if cp >= 128 else 0.0,
            1.0 if self.sec.ltr[cp] else 0.0,
            1.0 if gc_s.startswith("P") else 0.0,
            1.0 if gc_s.startswith("S") else 0.0,
            1.0 if gc_s.startswith("M") else 0.0,
            1.0 if gc_s.startswith("N") else 0.0,
        ]
        vec[off : off + 12] = pbits
        off += 12

        # 24-bit signed UCA L1 primary collation projection & 24-bit UTS #39 confusable skeleton projection
        sk = self.uca.sort_key(ch)
        l1 = sk[: sk.index(0)] if 0 in sk else sk
        l1_bytes = b"".join(int(x).to_bytes(2, "little", signed=False) for x in l1)
        skel_str = self.sec.skeleton(ch) if (cp < len(self.sec.ltr) and self.sec.ltr[cp]) else ch
        vec[off : off + 24] = _hash_bits(b"BCIR/UC8B/UCA_L1/", l1_bytes, 24)
        off += 24
        vec[off : off + 24] = _hash_bits(b"BCIR/UC8B/SKEL/", skel_str.encode("utf-8"), 24)
        return vec

    def token_string_features(self, text: str) -> np.ndarray:
        """Aggregate UC-8b F=156 features over a decoded BPE token's UTF-8 characters."""
        if not text:
            return np.zeros(F_DIM, dtype=np.float32)
        # Weight last non-space char or mean over chars so word-piece morphology + final boundary are preserved
        vecs = [self.scalar_features(c) for c in text]
        out = np.mean(vecs, axis=0).astype(np.float32)
        # Set token length bin cleanly in size slot
        off_size = 31 + 16 + 20 + 15 + 6
        out[off_size : off_size + 8] = 0.0
        out[off_size + min(len(text.encode("utf-8")), 7)] = 1.0
        return out


def build_bpe4096_uc8b_features(tokenizer_path: Path, vocab_size: int = 4096, cache_path: Path | None = None) -> np.ndarray:
    if cache_path is not None and cache_path.exists():
        arr = np.load(cache_path)
        if arr.shape == (vocab_size, F_DIM):
            return arr.astype(np.float32)
    tok = json.loads(tokenizer_path.read_text())
    u2b = _gpt2_unicode_to_bytes()
    ext = UC8bFeatureExtractor()
    feats = np.zeros((vocab_size, F_DIM), dtype=np.float32)
    for sym, tid in sorted(tok["model"]["vocab"].items(), key=lambda kv: kv[1]):
        if 0 <= tid < vocab_size:
            raw = bytes(u2b.get(c, ord(c) & 0xFF) for c in sym)
            txt = raw.decode("utf-8", errors="replace")
            feats[tid] = ext.token_string_features(txt)
    if cache_path is not None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        np.save(cache_path, feats)
    return feats


if __name__ == "__main__":
    work = Path(__file__).resolve().parent.parent
    tok_p = Path(sys.argv[1]) if len(sys.argv) > 1 else (work.parent / "kv_study_work" / "data" / "corpus" / "tokenizer_bpe4096.json")
    out_p = Path(sys.argv[2]) if len(sys.argv) > 2 else (work / "data" / "bpe4096_uc8b_f156.npy")
    f = build_bpe4096_uc8b_features(tok_p, 4096, out_p)
    print(f"Built UC-8b BPE-4096 features: shape={f.shape}, mean_l2={np.linalg.norm(f, axis=1).mean():.3f}")
