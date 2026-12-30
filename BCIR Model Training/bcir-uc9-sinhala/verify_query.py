"""Independent checks of the AIS-2 decisions, execution traces and Sinhala Q15 rows."""

import hashlib
import json
import math
import struct
from functools import lru_cache

from reader_diagnostic import key
from verify_epochs import BASELINE, CODES, MODES, read, require, sha

AXES = {"EXACTNESS": 9, "LATENCY": 0, "FOOTPRINT": 1, "STARTUP": 4}
BACKENDS = ["reference", "native", "q8", "both"]


def pin(value):
    return sha(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode())


def program(identity, item):
    der = bytes.fromhex(item["der"])
    path, schedule = item["certificates"]
    require(
        sha(der) == item["sha256"]
        and pin([sha(der), path["scope"], schedule["scope"]]) == identity,
        "program identity",
    )
    positions = [
        der.index(b"query." + op)
        for op in (b"resolve", b"intersect", b"seek", b"topk.", b"fuse.", b"fetch.")
    ]
    require(positions == sorted(positions) and der.count(b"query.") == 6, "query instructions")
    require(
        path["class"] == "TMSAO-1"
        and path["score"] == path["optimum"] == path["lower_bound"]
        and schedule["class"] == "TMSAO-1"
        and schedule["incumbent"] == schedule["lower_bound"]
        and path["dispatch"]["kind"] == "path"
        and schedule["dispatch"]["kind"] == "schedule",
        "unclosed solver evidence",
    )
    slots = item["slots"]
    require(
        [s[0] for s in slots] == list(range(1, 7))
        and all(s[1] >= 0 and s[2] < s[3] for s in slots)
        and all(a[3] <= b[2] for a, b in zip(slots, slots[1:]))
        and slots[-1][3] == schedule["heuristic"],
        "query placement",
    )
    return der


def decision(row, objective, programs, *, catalog=False):
    entries = row["candidates"]
    modes = ["seek", "full"] if catalog else [entries[0][1]]
    require(
        [e[:2] for e in entries] == [[b, m] for b in BACKENDS for m in modes], "candidate inventory"
    )
    legal = []
    for i, (backend, mode, reasons, cost) in enumerate(entries):
        require(len(cost) == 12 and all(type(x) is int and x >= 0 for x in cost), "candidate price")
        if reasons:
            require(catalog or not any(cost), "refused packed price")
        else:
            require(backend != "q8" or objective != "EXACTNESS", "inexact winner")
            legal.append((sum(cost) + 1023 * cost[AXES[objective]], i))
    require(legal and min(legal)[1] == row["winner"], "winner drift")
    backend, mode, _, cost = entries[row["winner"]]
    der = programs[row["program"]]
    require(
        b"query.topk." + backend.encode() in der and b"query.fetch." + mode.encode() in der,
        "wrong dispatch",
    )
    hits = row["matches"]
    require(
        len({i for i, _ in hits}) == len(hits)
        and all(i >= 0 and d >= 0 for i, d in hits)
        and hits == sorted(hits, key=lambda h: (h[1], h[0])),
        "rank order",
    )
    return cost


@lru_cache(maxsize=512)
def encode(name, pair):
    """Rebuild all three 128-wide integer projections from the original TSV fields."""
    if name == "structured":
        return tuple(
            28000 if octet & 1 else -28000
            for field in pair
            for octet in hashlib.shake_256(field.encode()).digest(64)
        )
    values = [0] * 128
    for field in pair:
        if name == "lexical":
            for word in field.split():
                values[hashlib.sha256(word.encode()).digest()[0] & 127] += 1
        else:
            for x, y in zip("^" + field, field + "$", strict=True):
                signs = hashlib.shake_256((x + y).encode()).digest(128)
                values = [v + (1 if b & 1 else -1) for v, b in zip(values, signs, strict=True)]
    norm = max(1, math.isqrt(sum(x * x for x in values) << 30))
    return tuple(x * 983040000 // norm for x in values)


def matrices(table, revision):
    pairs = []
    for transport in ("file", "download", "link"):
        for line in (
            (table / f"Sinhala-{revision}-{transport}.tsv").read_bytes().decode().splitlines()
        ):
            pairs.append(tuple(key(line.split("\t")[:2])))
    codes = {name: [encode(name, p) for p in pairs] for name in CODES}
    for name, rows in codes.items():
        raw = b"".join(struct.pack("<128h", *r) for r in rows)
        require(sha(raw) == CODES[name], "Q15 matrix drift")
    return codes


def verify_serving(name, rows, programs, root):
    profile, rev = name.rsplit("-", 1)
    table = root / "results" / profile / "transfer"
    expected = [
        r
        for r in read(table / "Sinhala-cases.json")
        if r["epoch"] == int(rev) and r["arm"] in MODES
    ]
    require(len(expected) == len(rows) == 64, "serving count")
    matrix = matrices(table, int(rev))
    for row, original in zip(rows, expected, strict=True):
        price = decision(row, "EXACTNESS", programs)
        require(
            (row["case"], row["arm"], row["envelope"])
            == (original["case"], original["arm"], original["envelope_sha256"]),
            "serving binding",
        )
        release = {k: original[k] for k in ("value", "citation", "status", "envelope_sha256")}
        require(
            pin([original["scores"], original["raw"], release]) == row["inference"], "reader drift"
        )
        pair = tuple(key(original["query"]))
        names = ("dense", "structured") if row["arm"] == "hybrid" else (row["arm"],)
        distances = [0] * 48
        for provider in names:
            vector = encode(provider, pair)
            for i, codes in enumerate(matrix[provider]):
                distances[i] += sum((x - y) ** 2 for x, y in zip(vector, codes, strict=True))
        hits = sorted(range(48), key=distances.__getitem__)[:3]
        require(
            row["matches"] == [[i, distances[i]] for i in hits] and hits == original["rows"],
            "independent Sinhala Q15 ranking",
        )
        expected_cost = [0] * 12
        expected_cost[0] = len(names) * 6 * 53700 + 3 * (8000 + 20000)
        expected_cost[1] = len(names) * (48 * 128 * 2 + 48) + 3 * 1024
        require(
            row["admitted"] == pin(list(range(48)))
            and price == row["realized"] == expected_cost
            and row["scans"]
            == [dict(rows=48, admitted=48, dim=128, masked=True, k=48 if len(names) == 2 else 3)]
            * len(names),
            "serving price or scan",
        )


def verify(root, profiles):
    data = read(root / "queries.json")
    require(
        data["schema"] == "bcir.query-study.v1"
        and data["plan_baseline"] == BASELINE
        and data["target"] == "x86_avx2",
        "query baseline pin",
    )
    programs = {identity: program(identity, item) for identity, item in data["programs"].items()}
    used = set()
    census = 0
    for family, count in (("chunks", 696), ("lookup", 288)):
        cases = data["baseline"][family]
        require(len(cases) == count, "incomplete baseline")
        by_request = {}
        for label, row in cases.items():
            name, _, a, b = label.split("/")
            decision(row, b if family == "chunks" else a, programs, catalog=family == "chunks")
            used.add(row["program"])
            census += len(row["candidates"])
            outcome = (row["admitted"], row["matches"], row["records"])
            require(by_request.setdefault(name, outcome) == outcome, "host-dependent result")
        require(len(by_request) == (29 if family == "chunks" else 12), "request coverage")
    require(census == 6720, "baseline candidate count")
    serving = data["serving"]
    timings = read(root / "query-timings.json")
    require(
        set(timings) == set(serving) == {f"{tag}-{r}" for tag in profiles for r in (0, 1)},
        "query profiles",
    )
    for name, rows in serving.items():
        verify_serving(name, rows, programs, root)
        keys = {r["program"] for r in rows}
        require(not (keys & used), "query certificate reused across epochs")
        used.update(keys)
        samples = timings[name]
        require(
            len(samples) == 64
            and all(
                s["first"] == ("native" if (i // 4 + i) % 2 else "python")
                and all(type(s[k]) is int and s[k] > 0 for k in ("python", "native"))
                for i, s in enumerate(samples)
            ),
            "timing panel",
        )
    require(used == set(programs), "extra query programs")
    print(
        f"Verified 984 decisions, 6,720 candidates, 2,560 Q15 rankings and {len(used)} certified programs"
    )
