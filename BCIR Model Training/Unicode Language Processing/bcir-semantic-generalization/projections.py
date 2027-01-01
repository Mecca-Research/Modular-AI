"""ARC logical fragment over finite bags and K_BCIR posting lists."""

import argparse
import collections
import gzip
import itertools
import random
import statistics
from pathlib import Path
from time import perf_counter_ns as clock

import lab
from bcir.kbcir.equijoin import Key
from database.tools.db import witness
from lab import c

PLANS = ("loop", "factor", "semi", "auto")


def operand(generation, keys, repeats):
    return Key(
        generation,
        len(keys) * repeats,
        "string",
        "postings",
        tuple((k, tuple(range(i * repeats, (i + 1) * repeats))) for i, k in enumerate(keys)),
    )


def exhaustive():
    # Independent enumeration includes the empty domain, repeats and order.
    counts = collections.Counter()
    bags = [x for n in range(5) for x in itertools.product(range(3), repeat=n)]
    for a, b in itertools.product(bags, repeat=2):

        def key(rows):
            freq = collections.Counter(rows)
            pos = 0
            groups = []
            for name, n in freq.items():
                groups.append((name, tuple(range(pos, pos + n))))
                pos += n
            return Key("0" * 64, len(rows), "integer", "postings", tuple(groups))

        lkey, rkey = key(a), key(b)
        count = sum(x == y for x in a for y in b)
        c.require(witness.project(lkey, rkey, "count") == count, "count")
        for plan in PLANS:
            c.require(witness.project(lkey, rkey, "exists", plan=plan) == int(count > 0), "support")
        counts["bags"] += 1
        counts["wrong_if_squashed"] += int(count > 1)
        counts["wrong_if_distinct"] += int(count != len(set(a) & set(b)))
    for a, b in itertools.product(range(33), repeat=2):
        count = witness.connective
        c.require(
            count("and", a, b) == a * b
            and count("or", a, b) == int(a + b > 0)
            and count("implies", a, b) == int(a == 0 or b > 0)
            and count("not", a) == int(a == 0),
            "logic",
        )
        counts["operands"] += 1
        counts["or_is_not_sum"] += int(a + b > 1)
    return counts


def run():
    rng = random.Random(261250641)
    trials = []
    for w in lab.split()[::8]:
        profile = w["profile"]
        gen = lab.generation(profile)
        prefix = w["memory"][0]
        for n in (1, 4, 16, 64, 256):
            left = [prefix + str(i) for i in range(n)]
            for hit in ("first", "last", "none", "all"):
                right = [prefix + "x" + str(i) for i in range(n)]
                if hit in ("first", "last"):
                    i = 0 if hit == "first" else -1
                    right[i] = left[i]
                if hit == "all":
                    right = left
                for copies in (1, 8):
                    start = clock()
                    a, b = (operand(gen, keys, copies) for keys in (left, right))
                    setup = clock() - start
                    # Occurrence oracle without timing a quadratic expansion.
                    freq = collections.Counter(right * copies)
                    truth = sum(freq[x] for x in left * copies)
                    c.require(witness.project(a, b, "count") == truth, "bag disagreement")
                    selected = witness.choose(witness.candidates(a, b, "exists"))
                    for plan in PLANS:
                        c.require(
                            witness.project(a, b, "exists", plan=plan) == int(truth > 0),
                            "support disagreement",
                        )
                    times = {k: [] for k in PLANS}
                    repeats = 11
                    batch = 1 if n >= 64 else 16
                    for _ in range(repeats):
                        order = list(PLANS)
                        rng.shuffle(order)
                        for plan in order:
                            start = clock()
                            for _ in range(batch):
                                witness.project(a, b, "exists", plan=plan)
                            times[plan].append((clock() - start) / batch)
                    count_times = {}
                    if n <= 64:
                        # Same validated operands. Enumerate the join logically,
                        # without penalizing it for an unnecessary result list.
                        def explicit(left=a, right=b):
                            return sum(
                                1
                                for x, xs in left.runs
                                for y, ys in right.runs
                                if x == y
                                for _ in xs
                                for _ in ys
                            )

                        def factor(left=a, right=b):
                            return witness.project(left, right, "count")

                        funcs = [explicit, factor]
                        count_times = {f.__name__: [] for f in funcs}
                        for _ in range(repeats):
                            rng.shuffle(funcs)
                            for f in funcs:
                                start = clock()
                                value = f()
                                count_times[f.__name__].append(clock() - start)
                                c.require(value == truth, "count plan mismatch")
                    trials.append(
                        dict(
                            profile=profile,
                            groups=n,
                            overlap=hit,
                            duplicates=copies,
                            count=truth,
                            setup_ns=setup,
                            selected=selected,
                            ns=times,
                            count_ns=count_times,
                        )
                    )
    return trials


def summarize(trials):
    out = []
    for groups in (1, 4, 16, 64, 256):
        for overlap in ("first", "last", "none", "all"):
            part = [r for r in trials if (r["groups"], r["overlap"]) == (groups, overlap)]
            c.require(len(part) == 48, "incomplete microbenchmark")
            values = {
                k: statistics.median(statistics.median(r["ns"][k]) for r in part) for k in PLANS
            }
            out.append(
                dict(
                    groups=groups,
                    overlap=overlap,
                    selected=part[0]["selected"],
                    best=min(values, key=values.get),
                    **values,
                )
            )
    return out


def calibration(trials):
    """A size-only decision table. No knowledge of the hit or its position."""
    plans = PLANS[:3]
    result = []
    for n in sorted({row["groups"] for row in trials}):
        part = [r for r in trials if r["groups"] == n]
        fit = [r for r in part if r["profile"] in lab.SCRIPTS[::2]]
        test = [r for r in part if r["profile"] in lab.SCRIPTS[1::2]]

        def total(items, k):
            return sum(statistics.median(r["ns"][k]) for r in items)

        best = min(plans, key=lambda k, fit=fit: total(fit, k))
        data = {p: total(test, p) for p in PLANS}
        oracle = sum(min(statistics.median(r["ns"][k]) for k in plans) for r in test)
        result.append(
            dict(groups=n, cells=len(test), table=best, estimate=data[best], oracle=oracle, **data)
        )
    return result


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    args = ap.parse_args()
    checks = exhaustive()
    print(checks, flush=True)
    data = run()
    args.out.write_bytes(
        gzip.compress(
            c.obj(
                dict(
                    checks=checks,
                    trials=data,
                    summary=summarize(data),
                    calibration=calibration(data),
                )
            ),
            mtime=0,
        )
    )
    print(len(data), "projection shapes")
