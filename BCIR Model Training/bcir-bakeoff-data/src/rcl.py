#!/usr/bin/env python3
"""Reader, checker and scorer for recall_gen .rcl files (BCIR bake-off recall tests).

  python3 -I rcl.py check FILE...            verify structure and that an exact oracle scores 100%
  python3 -I rcl.py overlap TRAIN... -- EVAL...   count eval examples whose scored context also occurs in train
  python3 -I rcl.py show FILE [K]            print K decoded examples
  python3 -I rcl.py score FILE PRED.u16      score argmax predictions (u16, one per position, n*T)

Python API: load(path) -> dict(header..., input[n,T], target[n,T], kind[n,T], group[n]);
score(data, pred[n,T]) -> metrics dict (the scorecard definitions below).
Requires numpy.
"""
from __future__ import annotations

import hashlib
import sys

import numpy as np

IGN = 0xFFFF
NAMES = {1: "mqar", 2: "kv", 3: "value_swap", 4: "query_change", 5: "ordered", 6: "passkey", 100: "r0_train_mix"}
SPECIAL = {0: "PAD", 1: "BOS", 2: "EOS", 3: "QRY", 4: "SEP", 5: "RECALL", 6: "KEYIS", 7: "ASK"}


def load(path: str) -> dict:
    raw = open(path, "rb").read()
    if raw[:8] != b"BCIRRCL1":
        raise ValueError(f"{path}: bad magic")
    h = np.frombuffer(raw[8:40], "<u4")
    version, vocab, n, T, task, pa, pb, flags = (int(x) for x in h)
    seed = int(np.frombuffer(raw[40:48], "<u8")[0])
    N = n * T
    off = 64
    inp = np.frombuffer(raw, "<u2", N, off).reshape(n, T); off += 2 * N
    tgt = np.frombuffer(raw, "<u2", N, off).reshape(n, T); off += 2 * N
    kind = np.frombuffer(raw, "u1", N, off).reshape(n, T); off += N
    grp = np.frombuffer(raw, "<u4", n, off); off += 4 * n
    if off != len(raw):
        raise ValueError(f"{path}: size mismatch {off} != {len(raw)}")
    return dict(path=path, version=version, vocab=vocab, n=n, T=T, task=task, param_a=pa, param_b=pb,
                flags=flags, seed=seed, input=inp, target=tgt, kind=kind, group=grp)


def tok_name(t: int) -> str:
    if t in SPECIAL:
        return SPECIAL[t]
    if 8 <= t < 54:
        return "."
    if 54 <= t < 64:
        return str(t - 54)
    if 64 <= t < 288:
        return f"k{t - 64}"
    return f"v{t - 288}"


def oracle(row_in: np.ndarray, row_tg: np.ndarray, row_kd: np.ndarray) -> np.ndarray:
    """The exact answer at every scored position, derived only from earlier input tokens."""
    out = np.full(row_in.shape, IGN, dtype=np.int64)
    seq = row_in.tolist()
    for p in np.nonzero(row_tg != IGN)[0].tolist():
        k = int(row_kd[p])
        if k in (1, 2, 3, 4):  # value after the most recent earlier occurrence of this key
            key = seq[p]
            prev = max(i for i in range(p) if seq[i] == key)
            out[p] = seq[prev + 1]
        elif k == 5:  # ordered: RECALL at r; position r+j predicts the (j+1)-th stored symbol
            r = seq.index(5)
            out[p] = seq[1 + (p - r)]
        elif k == 6:  # passkey: digits after the first KEYIS
            r = seq.index(6)
            last = len(seq) - 1 - seq[::-1].index(6)
            out[p] = seq[r + 1 + (p - last)]
    return out


def check(path: str) -> dict:
    d = load(path)
    inp, tg, kd = d["input"], d["target"], d["kind"]
    assert d["vocab"] == 512 and inp.max() < 512
    scored = tg != IGN
    assert np.array_equal(scored, kd != 0), "kind/target disagree"
    assert (tg[scored] < 512).all()
    # teacher forcing: the input after a scored position is the scored answer (except ordered last copy)
    ok = 0
    for i in range(d["n"]):
        o = oracle(inp[i], tg[i], kd[i])
        s = scored[i]
        if not np.array_equal(o[s], tg[i][s].astype(np.int64)):
            raise AssertionError(f"{path}: oracle mismatch in example {i}")
        ok += 1
    per_ex = scored.sum(1)
    if d["task"] == 4:
        g = d["group"]
        a, b = inp[0::2], inp[1::2]
        qa = np.array([np.nonzero(tg[2 * i] != IGN)[0][0] for i in range(d["n"] // 2)])
        # identical context before the query key, different answers
        for i in range(d["n"] // 2):
            assert np.array_equal(a[i, :qa[i]], b[i, :qa[i]])
            assert tg[2 * i, qa[i]] != tg[2 * i + 1, qa[i]]
            assert g[2 * i] == g[2 * i + 1] == i
    return dict(file=path.split("/")[-1], task=NAMES.get(d["task"], d["task"]), n=d["n"], T=d["T"],
                param=d["param_a"], scored_per_example=f"{per_ex.min()}-{per_ex.max()}",
                pad_fraction=round(float((inp == 0).mean()), 4), oracle_exact=f"{ok}/{d['n']}")


def ex_hash(row: np.ndarray) -> bytes:
    return hashlib.sha256(row.astype("<u2").tobytes()).digest()[:16]


def overlap(train: list[str], evals: list[str]) -> dict:
    seen = set()
    for p in train:
        for row in load(p)["input"]:
            seen.add(ex_hash(row))
    res = {}
    for p in evals:
        d = load(p)
        res[p.split("/")[-1]] = int(sum(ex_hash(r) in seen for r in d["input"]))
    return res


def score(d: dict, pred: np.ndarray) -> dict:
    """Scorecard definitions:
    acc: share of scored positions where argmax == target.
    exact: share of examples with every scored position right.
    value_swap: acc on re-bound keys (kind 2), untouched keys (kind 3), and both_correct = both
      re-bound queries right in an example.
    query_change: both_correct = both members of a pair right.
    passkey: digit acc and exact (all 5 digits).
    Chance: mqar/kv/swap/qchg answer is one of 224 values (0.45%); ordered 1/16; passkey digit 1/10."""
    tg, kd = d["target"], d["kind"]
    s = tg != IGN
    hit = (pred == tg) & s
    m = {"acc": float(hit.sum() / s.sum()), "exact": float(((hit | ~s).all(1)).mean())}
    if d["task"] == 3:
        m["acc_rebound"] = float(hit[kd == 2].mean())
        m["acc_untouched"] = float(hit[kd == 3].mean())
        m["both_correct"] = float(((hit | (kd != 2)).all(1)).mean())
    if d["task"] == 4:
        e = (hit | ~s).all(1)
        m["both_correct"] = float((e[0::2] & e[1::2]).mean())
    return m


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[0] == "check":
        for p in argv[1:]:
            print(check(p))
        return 0
    if len(argv) >= 3 and argv[0] == "overlap":
        i = argv.index("--")
        print(overlap(argv[1:i], argv[i + 1:]))
        return 0
    if len(argv) >= 2 and argv[0] == "show":
        d = load(argv[1])
        for i in range(int(argv[2]) if len(argv) > 2 else 2):
            row = [x for x in d["input"][i].tolist()]
            while row and row[-1] == 0:
                row.pop()
            sc = {p: tok_name(int(d["target"][i][p])) for p in np.nonzero(d["target"][i] != IGN)[0].tolist()}
            print(f"--- example {i} ({len(row)} tokens, {len(sc)} scored)")
            print(" ".join(tok_name(t) + (f"[->{sc[p]}]" if p in sc else "") for p, t in enumerate(row)))
        return 0
    if len(argv) == 3 and argv[0] == "score":
        d = load(argv[1])
        pred = np.fromfile(argv[2], "<u2").reshape(d["n"], d["T"])
        print(score(d, pred))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
