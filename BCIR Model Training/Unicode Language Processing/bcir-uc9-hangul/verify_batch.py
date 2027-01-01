"""Rebuild the AIS-3 workload, allocations and G22 costs with the standard library."""

import math
from collections import OrderedDict
from fractions import Fraction

from verify_epochs import canonical, read, require, sha, tlv
from verify_query import encode


def take(data, tag):
    require(data and data[0] == tag, "DER field tag")
    first = data[1]
    width = first - 128 if first >= 128 else 0
    require(width <= 3, "DER extent")
    n = int.from_bytes(data[2 : 2 + width], "big") if width else first
    end = 2 + width + n
    body = data[2 + width : end]
    require(len(body) == n and data[:end] == tlv(tag, body), "DER field length")
    return body, data[end:]


def requests(folder):
    data = (folder / "lookups.der").read_bytes()
    offset = 0
    for record in read(folder / "certificates.json"):
        end = offset + record["length"]
        raw = data[offset:end]
        offset = end
        body, extra = take(raw, 48)
        inputs, rest = take(body, 160)
        saved, _ = take(rest, 129)
        # The envelope carries an implicitly tagged LookupInputs SEQUENCE.
        address = sha(tlv(48, inputs))
        require(not extra and address == saved.hex(), "wrong request address")
        yield address, sha(raw)
    require(offset == len(data), "trailing batch data")


def rational(x):
    return [x.numerator, x.denominator]


def allocation(group, original, folder):
    epoch = sha((folder / "epoch.der").read_bytes())
    require(group["epoch"] == epoch and group["capacity"] == 64, "batch identity")
    pairs = list(requests(folder))
    addresses = [x for x, _ in pairs]
    trace = group["trace"]
    require(
        len(set(addresses)) == 61 and trace == addresses * 2,
        "calibration stream",
    )
    for i, j in ((0, 8), (24, 40), (12, 44)):
        require(
            pairs[i] == pairs[j] and original[i]["inference"] != original[j]["inference"],
            "shared lexical rankings need separate grounding",
        )
    lru = OrderedDict()
    hits = 0
    for address in trace:
        key = epoch, address
        hits += key in lru
        lru[key] = None
        lru.move_to_end(key)
        if len(lru) > group["capacity"]:
            lru.popitem(last=False)
    require(
        group["profile"]
        == dict(
            model="branch-frequencies",
            estimator="taken/observed (maximum likelihood), exact",
            branches=[["hit", hits, len(trace)]],
            coverage="the counts are the sufficient statistics; an interval is derived from them, not stored",
        ),
        "cache branch profile",
    )
    p = Fraction(hits, len(trace))
    groups = {}
    for i, row in enumerate(original):
        for provider in ("dense", "structured") if row["arm"] == "hybrid" else (row["arm"],):
            groups.setdefault(provider, []).append(i)
    # All 48 rows are admitted to every request in this particular panel.
    cost = [Fraction(0)] * 64
    solo = [0] * 64
    scans = []
    for lanes in groups.values():
        scans.append(dict(dimension=128, members=lanes, wave=0, rows=48, solo_rows=48 * len(lanes)))
        for i in lanes:
            cost[i] += Fraction(48 * 128 * 2, len(lanes))
            solo[i] += 48 * 128 * 2
    require(group["scans"] == scans and sum(cost) == 36864 and sum(solo) == 983040, "union cost")
    for i, (member, prior, (address, envelope)) in enumerate(
        zip(group["members"], original, pairs, strict=True)
    ):
        item = {k: prior[k] for k in ("case", "arm", "inference", "envelope", "matches")}
        size = 12 * len(prior["matches"])
        expected = 64 + p * size + (1 - p) * (solo[i] + size)
        item.update(
            address=address,
            price=dict(probe=64, scan=solo[i], hit=size, fill=size),
            share=rational(cost[i]),
            expected=rational(expected),
            admitted=expected < solo[i],
        )
        require(
            envelope == prior["envelope"] and canonical(item) == canonical(member),
            "batch member, ranking or G22 price",
        )
    require(
        group["passes"]
        == dict(
            solo=dict(hits=0, calls=80, rows=3840, bytes=sum(solo)),
            cold=dict(hits=0, calls=3, rows=144, bytes=int(sum(cost))),
            warm=dict(hits=64, calls=0, rows=0, bytes=0),
        ),
        "batch pass totals",
    )


def legacy(root, groups, profiles):
    def vector(fields):
        # The only decomposed vowel signs in these closed panels.
        pairs = (("ൊ", "ൊ"), ("ോ", "ോ"), ("ൌ", "ൌ"), ("ො", "ො"), ("ෝ", "ෝ"), ("ේ", "ේ"), ("ෞ", "ෞ"))

        def normalize(s):
            for old, new in pairs:
                s = s.replace(old, new)
            return s

        return encode("lexical", tuple(map(normalize, fields)))

    output = {}
    for lang, profile, missing in (
        ("Malayalam", profiles[18], [2, 13]),
        ("Sinhala", profiles[19], [8]),
    ):
        table = root / "results" / profile / "transfer"
        rows = read(table / f"{lang}-cases.json")
        for rev in range(2):
            codes = [
                vector(line.split("\t")[:2])
                for source in ("file", "download", "link")
                for line in (table / f"{lang}-{rev}-{source}.tsv")
                .read_bytes()
                .decode()
                .splitlines()
            ]
            matches = []
            for row in rows:
                if row["epoch"] != rev or row["arm"] != "lexical":
                    continue
                q = vector(row["query"])
                ranked = sorted(
                    (sum((x - y) ** 2 for x, y in zip(q, s, strict=True)), i)
                    for i, s in enumerate(codes)
                )
                matches.append([[i, d] for d, i in ranked[:4]])
                require([i for _, i in ranked[:3]] == row["rows"], "prior lexical rank")
            require(len(matches) == 16, "missing previous profile")
            for k in (3, 4):
                output[f"{lang}-{rev}-{k}"] = dict(
                    missing=missing if k == 3 else [], matches=[m[:k] for m in matches]
                )
    require(output == groups, "lost prior lexical control")


def districts(root, observed):
    require(
        set(observed) == {"Malayalam", "Sinhala", "Thai", "Lao", "Tibetan", "Hangul"},
        "district inventory",
    )
    for lang, counts in (
        ("Malayalam", [4, 0, 0, 0]),
        ("Sinhala", [7, 0, 0, 0]),
        ("Thai", [8, 8, 0, 0]),
        ("Lao", [4, 8, 3, 0]),
        ("Tibetan", [4, 4, 4, 4]),
        ("Hangul", [8, 8, 0, 0]),
    ):
        panel = read(root.parent / ("bcir-uc9-" + lang.lower()) / "reader-diagnostic.json")[
            "districts"
        ]
        for data, record, total in zip(panel, observed[lang], counts, strict=True):
            prior = [r for r in data["rows"] if r["arm"] == "wrong_relation"]
            require(
                len(prior) == 8 and sum(r["status"] == "unsupported" for r in record) == total,
                "district acceptance",
            )
            for ref, item in zip(prior, record, strict=True):
                require(
                    ref["candidate"] == item["candidate"]
                    and ref["query"] == item["query"]
                    and math.isclose(ref["score"], item["score"], abs_tol=2e-6)
                    and item["status"] == ("unsupported" if ref["score"] >= 0.5 else "abstain")
                    and len(bytes.fromhex(item["envelope"])) == 32,
                    "district release",
                )


def verify(root, profiles, trial):
    data = read(root / "batches.json")
    solo = read(root / "queries.json")["serving"]
    timings = read(root / f"batch-timings{trial}.json")
    require(
        data["schema"] == "bcir.batch-study.v1"
        and len(profiles) == 24
        and set(data["serving"]) == set(solo) == set(timings),
        "batch inventory",
    )
    for name, group in data["serving"].items():
        allocation(group, solo[name], root / "epochs" / name)
        sample = timings[name]
        order = ["solo", "cold", "warm"] if name.endswith("-0") else ["cold", "warm", "solo"]
        require(sample["order"] == order, "timing order")
        for mode in order:
            s = sample[mode]
            require(
                set(s) == {"broadcast_ns", "lookup_ns", "release_ns"}
                and all(type(n) is int for n in s.values())
                and 0 <= s["broadcast_ns"] < s["lookup_ns"] < s["release_ns"]
                and (s["broadcast_ns"] == 0) == (mode == "warm"),
                "batch timing",
            )
    legacy(root, data["controls"], profiles)
    districts(root, data["districts"])
    print("Verified 48 batches, 3,072 addresses and prices, 128 prior queries and 192 distractors")
