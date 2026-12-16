#!/usr/bin/env python3
"""Fact probe: 500 Wikipedia facts as cloze prompts, plus 500 unseen controls.

  python3 -I build_fact_probe.py --train wiki_train.txt --heldout wiki_heldout.txt --out DIR [--n 500]

Each item is the opening of an article's lead paragraph cut just before a year that the lead
states (for example "... was a Canadian painter born in" -> " 1931"). The year must not occur
earlier in the prompt or in the title, so it can't be copied from context.

  fact_probe_seen.jsonl    500 items from articles in the training stream (memorised knowledge;
                           the baseline the MoE-plus-database arm is measured against)
  fact_probe_unseen.jsonl  500 items from held-out articles (no model has read them: the floor
                           that guessing from context alone reaches)

Fields: id, title, prompt, answer (with its leading space), choices (the answer and three nearby
years, sorted), answer_index. Score two ways: top-1 exact (greedy continuation equals the answer)
and 4-way choice (highest log-probability of the full continuation; chance is 25%). Because the
BCIR tokenizer splits words only at spaces and the answer starts with one, tokens(prompt + answer)
= tokens(prompt) + tokens(answer), so continuations can be scored token by token.

Articles are taken in SHA-256 order of their title (salted), so the probe depends only on inputs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

SALT = "bcir-bakeoff-v1|fact-probe|"
YEAR = re.compile(r"(?<= )(1[0-9]{3}|20[0-2][0-9])(?=[ ,.;:)])")


def items_from(path: Path, n: int, tag: str):
    docs = [d.decode("utf-8") for d in path.read_bytes().split(b"\0") if d]
    keyed = []
    for d in docs:
        title, _, body = d.partition("\n\n")
        keyed.append((hashlib.sha256((SALT + title).encode()).hexdigest(), title, body))
    keyed.sort()
    out = []
    for h, title, body in keyed:
        if len(out) >= n:
            break
        para = next((p for p in body.split("\n") if len(p.strip()) >= 80 and not p.strip().startswith("=")), None)
        if para is None:
            continue
        para = para.strip()
        for m in YEAR.finditer(para):
            if m.start() < 40 or m.start() > 400:
                continue
            year = m.group(1)
            prefix = para[:m.start() - 1]  # stop before the space; the answer carries it
            if year in prefix or year in title:
                continue
            y = int(year)
            r = int(h[:16], 16)
            offs = [1, 2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 25]
            ds = []
            k = 0
            while len(ds) < 3:
                o = offs[(r >> (4 * k)) % len(offs)] * (1 if (r >> (40 + k)) & 1 else -1)
                k += 1
                c = y + o
                if 1000 <= c <= 2029 and c != y and c not in ds:
                    ds.append(c)
                if k > 30:
                    raise SystemExit("could not draw distractors")
            choices = sorted([y] + ds)
            out.append({"id": f"{tag}-{len(out):03d}", "title": title, "prompt": f"{title}\n\n{prefix}",
                        "answer": f" {year}", "choices": [f" {c}" for c in choices], "answer_index": choices.index(y)})
            break
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--train", required=True, type=Path)
    ap.add_argument("--heldout", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--n", type=int, default=500)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    res = {}
    for tag, path in (("seen", a.train), ("unseen", a.heldout)):
        items = items_from(path, a.n, tag)
        with open(a.out / f"fact_probe_{tag}.jsonl", "w", encoding="utf-8") as f:
            for it in items:
                f.write(json.dumps(it, ensure_ascii=False, sort_keys=True) + "\n")
        res[tag] = len(items)
    print(json.dumps(res))


if __name__ == "__main__":
    main()
