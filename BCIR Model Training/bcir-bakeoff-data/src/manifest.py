#!/usr/bin/env python3
"""Check the bake-off data and write manifest.json (SHA-256, size and counts of every file).

  python3 -I manifest.py DATA_DIR

Checks, each a hard failure:
  * every .bin shard: ids < vocab, its .idx starts at 0, rises, ends at the shard length, and the
    token before each document start is the end-of-text id;
  * every order_s*.u32 is a permutation of 0..W-1 for its train_mix.bin;
  * Wikipedia train and held-out titles are disjoint, and no WikiText-103 test title is in either;
  * curated train and held-out share no document hash;
  * every .rcl file has the right size for its header.
Files the build hasn't made yet are listed under "missing" rather than failing, so the manifest
can describe a partial build honestly.
"""
from __future__ import annotations

import hashlib
import json
import sys
from array import array
from pathlib import Path

EXPECTED = [
    "recall/eval", "recall/r0_train", "curated/curated_train.txt", "curated/curated_heldout.txt",
    "wiki/wiki_train.txt", "wiki/wiki_heldout.txt", "wiki/wikitext103_test.txt",
    "tokenizer/tokenizer.json", "shards/wiki_train.bin", "shards/wiki_heldout.bin",
    "shards/curated_train.bin", "shards/curated_heldout.bin", "shards/wikitext103_test.bin",
    "mix/train_mix.bin", "probes/fact_probe_seen.jsonl", "probes/fact_probe_unseen.jsonl", "recall/bpe",
]


def sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""):
            h.update(b)
    return h.hexdigest()


def u16(p: Path) -> array:
    a = array("H"); a.frombytes(p.read_bytes())
    if sys.byteorder != "little":
        a.byteswap()
    return a


def main() -> None:
    root = Path(sys.argv[1])
    checks, counts = [], {}
    eot = vocab = None
    tj = root / "tokenizer" / "tokenizer.json"
    if tj.exists():
        t = json.loads(tj.read_text(encoding="utf-8"))
        eot = t["added_tokens"][0]["id"]
        vocab = max(max(t["model"]["vocab"].values()), eot) + 1
        counts["tokenizer"] = {"vocab": vocab, "merges": len(t["model"]["merges"]), "eot_id": eot}
    for b in sorted((root / "shards").glob("*.bin")) if (root / "shards").exists() else []:
        toks = u16(b)
        idx = array("Q"); idx.frombytes(b.with_suffix(".idx").read_bytes())
        assert idx[0] == 0 and idx[-1] == len(toks), b
        assert all(idx[i] < idx[i + 1] for i in range(len(idx) - 1)), b
        assert all(toks[idx[i] - 1] == eot for i in range(1, len(idx))), b
        assert toks[-1] == eot and max(toks) < vocab, b
        counts[f"shards/{b.name}"] = {"tokens": len(toks), "docs": len(idx) - 1}
        checks.append(f"{b.name}: ids in range, document index consistent")
    mix = root / "mix" / "train_mix.bin"
    if mix.exists():
        n = mix.stat().st_size // 2
        ms = json.loads((root / "mix" / "mix_summary.json").read_text())
        W = (n - 1) // ms["seq"]
        for o in sorted((root / "mix").glob("order_s*.u32")):
            p = array("I"); p.frombytes(o.read_bytes())
            assert len(p) == W and sorted(p) == list(range(W)), o
            checks.append(f"{o.name}: permutation of {W} windows")
        counts["mix"] = {k: ms[k] for k in ("tokens", "wiki_tokens", "curated_tokens", "curated_share", "curated_passes")}
    wd = root / "wiki" / "wiki_docs.jsonl"
    if wd.exists():
        tr, ho = set(), set()
        for line in wd.open():
            d = json.loads(line)
            (tr if d["split"] == "train" else ho).add(d["title"])
        assert not tr & ho, "wiki train/held-out titles overlap"
        wt = root / "wiki" / "wikitext103_test.jsonl"
        if wt.exists():
            wtt = {json.loads(l)["title"] for l in wt.open()}
            assert not (tr | ho) & wtt, "WikiText-103 test title in the Wikipedia sample"
            checks.append(f"Wikipedia sample shares no title with the {len(wtt)} WikiText-103 test articles")
        checks.append(f"Wikipedia train ({len(tr)}) and held-out ({len(ho)}) titles disjoint")
    cd = root / "curated" / "curated_docs.jsonl"
    if cd.exists():
        recs = [json.loads(l) for l in cd.open()]
        a = {r["sha256"] for r in recs if r["split"] == "train"}
        b = {r["sha256"] for r in recs if r["split"] == "heldout"}
        assert not a & b
        checks.append(f"curated train ({len(a)} docs) and held-out ({len(b)} docs) share no document")
    for r in sorted(x for x in root.rglob("*.rcl") if ".work" not in x.parts):
        raw = r.read_bytes()
        n, T = int.from_bytes(raw[16:20], "little"), int.from_bytes(raw[20:24], "little")
        assert raw[:8] == b"BCIRRCL1" and len(raw) == 64 + 5 * n * T + 4 * n, r
    files = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.name != "manifest.json" and not str(p.relative_to(root)).startswith(".work"):
            files[str(p.relative_to(root))] = {"bytes": p.stat().st_size, "sha256": sha(p)}
    missing = [e for e in EXPECTED if not any(k == e or k.startswith(e + "/") or k.startswith(e) for k in files)]
    for s in ("curated/curated_summary.json", "wiki/wiki_summary.json", "tokenizer/tokenizer_stats.json"):
        if (root / s).exists():
            counts[s] = json.loads((root / s).read_text())
    man = {"name": "bcir-bakeoff-data", "version": 1, "checks_passed": checks, "missing": missing,
           "counts": counts, "files": files}
    (root / "manifest.json").write_text(json.dumps(man, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    print(json.dumps({"files": len(files), "checks": len(checks), "missing": missing}, indent=1))


if __name__ == "__main__":
    main()
