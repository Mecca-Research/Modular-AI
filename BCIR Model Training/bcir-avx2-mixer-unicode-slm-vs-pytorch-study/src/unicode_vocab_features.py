"""Build deterministic UC-8b (Unicode 17.0) F=156 feature matrices for BPE-4096 & scalar banks.

Uses BCIR's vendored Unicode 17.0 UCD / UCA / UTS #39 / IDNA tables directly
(training/tools/unicode/), matching the exact SLM-7/H2-A2 F=156 feature schema
(gc=31, script=16, wb=20, gb=15, idna=6, size=8, props=12, uca=24, skel=24).
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import numpy as np

BCIR_ROOT = Path("/home/antigravity/Mecca-Research/Binary-Correspondence-Intermediate-Representation")
UCD_TOOLS = BCIR_ROOT / "training/tools/unicode"
if str(UCD_TOOLS) not in sys.path:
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

        self._gc_map: dict[str, int] = {}
        self._sc_map: dict[str, int] = {}
        self._wb_map: dict[str, int] = {}
        self._gb_map: dict[str, int] = {}
        self._idna_map: dict[str, int] = {}

    def _bucket(self, mapping: dict[str, int], key: str, limit: int) -> int:
        if key not in mapping:
            mapping[key] = len(mapping) % limit
        return mapping[key]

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
            (self._bucket(self._gc_map, gc_s, 31), 31),
            (self._bucket(self._sc_map, sc_s, 16), 16),
            (self._bucket(self._wb_map, wb_s, 20), 20),
            (self._bucket(self._gb_map, gb_s, 15), 15),
            (self._bucket(self._idna_map, id_s, 6), 6),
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
    for sym, tid in tok["model"]["vocab"].items():
        if 0 <= tid < vocab_size:
            raw = bytes(u2b.get(c, ord(c) & 0xFF) for c in sym)
            txt = raw.decode("utf-8", errors="replace")
            feats[tid] = ext.token_string_features(txt)
    if cache_path is not None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        np.save(cache_path, feats)
    return feats


if __name__ == "__main__":
    tok_p = Path(
        "/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/"
        "5124d9cd-2278-46fe-b98a-b6c13dc72259/scratch/kv_study_work/data/corpus/tokenizer_bpe4096.json"
    )
    out_p = Path(
        "/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/"
        "5124d9cd-2278-46fe-b98a-b6c13dc72259/scratch/avx2_mixer_vs_pytorch_work/data/bpe4096_uc8b_f156.npy"
    )
    f = build_bpe4096_uc8b_features(tok_p, 4096, out_p)
    print(f"Built UC-8b BPE-4096 features: shape={f.shape}, mean_l2={np.linalg.norm(f, axis=1).mean():.3f}")
