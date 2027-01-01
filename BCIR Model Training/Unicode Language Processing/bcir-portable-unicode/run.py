"""Run from the assembled lab with the archived Hangul trials and a verified catalog."""

import argparse
import csv
import gzip
import hashlib
import io
import json
import os
import platform
import sys
import tempfile
import tracemalloc
from array import array
from dataclasses import asdict
from pathlib import Path
from time import perf_counter_ns as clock

import torch
from bcir.asn1.knowledge_epoch import digest
from bcir.hosted.training.unicode_segment import packaged
from bcir.kbcir.knowledge import Binding, Publication
from bcir.kbcir.query_cache import ResultCache, measure
from bcir.kbcir.scope import ExecutionScope
from db import sources
from slm import record_profile as rp
from slm import transfer
from unicode import batch_lookup, epoch_lookup, join_lookup, lookup
from unicode import offline_rag as rag
from unicode import query_projection as qp

LANGUAGES = [
    "Latin",
    "Greek",
    "Cyrillic",
    "Armenian",
    "Georgian",
    "Hebrew",
    "Arabic",
    "Syriac",
    "Thaana",
    "NKo",
    "Devanagari",
    "Bengali",
    "Gurmukhi",
    "Gujarati",
    "Odia",
    "Tamil",
    "Telugu",
    "Kannada",
    "Malayalam",
    "Sinhala",
    "Thai",
    "Lao",
    "Tibetan",
    "Hangul",
]
ARCHIVE = "4fdcf9b46254657d05045dc56cbe06c8ec41c99a4050c6f44c606a555cf841c5"
READER = "2b8dc07f8862ebecd49e4c231fc14b7b9efe5b4f1c4a6431d4f20cb11a11c51f"
REPORTS = ("tokens", "requests", "batches")


def require(ok, label):
    if not ok:
        raise ValueError(label)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def save(path, value):
    path.write_text(
        json.dumps(value, allow_nan=False, indent=2, sort_keys=True) + "\n",
        encoding="utf8",
        newline="\n",
    )


class Archive:
    def __init__(self, studies):
        self.root = studies / "bcir-uc9-hangul"
        raw = (self.root / "manifest.json").read_bytes()
        require(sha(raw) == ARCHIVE, "unexpected study manifest")
        self.files = json.loads(raw)["files"]

    def read(self, name):
        raw = (self.root / name).read_bytes()
        require(self.files[name] == {"bytes": len(raw), "sha256": sha(raw)}, name)
        return raw

    def table(self, spec, name):
        return self.read(f"results/{spec.profile}/transfer/{name}")


def write_rows(out, name, rows):
    with (
        (out / (name + ".csv.gz")).open("wb") as stream,
        gzip.GzipFile(filename="", mode="wb", fileobj=stream, mtime=0) as zipped,
        io.TextIOWrapper(zipped, encoding="utf8", newline="") as text,
    ):
        writer = csv.DictWriter(text, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def scalar_profile(archive, spec, catalog, ledger):
    raw = archive.table(spec, "scalar.json")
    require(
        sha(raw) == ledger["tokenizer"]
        and ledger["generation"] == spec.generation
        and ledger["records"] == spec.records,
        "scalar provenance",
    )
    # Recover the subset from the original scalar prefix, then independently
    # bind every row, merge and normalization identity through the toolkit.
    tok = rp.BytePairTokenizer(tuple(tuple(m) for m in json.loads(raw)["merges"]))
    chars = set()
    for part in tok._token_bytes().values():
        try:
            ch = part.decode("utf8")
        except UnicodeDecodeError:
            continue
        require(len(ch) == 1 and ord(ch) not in chars, "not a scalar vocabulary")
        chars.add(ord(ch))
    rows = {cp: catalog[cp] for cp in sorted(chars)}
    profile = rp.UnicodeRecordInterface.from_json(raw.decode("utf8"), rows)
    require(
        profile.spec == spec and profile.digest == ledger["tokenizer"], "record binding"
    )
    return profile


def projection(archive, profile, expected):
    spec = profile.spec
    control = json.loads(
        (Path(transfer.__file__).parent / "fixtures/categories-query.json").read_bytes()
    )
    categories = ("Lu", "Ll", "Nd", "Po")
    codes = array("h")
    for row in profile.rows.values():
        gc = row["general_category"]
        codes.extend(
            [32767 * int(c == gc) for c in categories]
            if gc in categories
            else [-16384] * 4
        )
    ids = tuple(f"U+{c:04X}" for c in profile.rows)
    space = lookup.Space(
        "categories",
        ("uc8-category", "1", 4),
        ids,
        sha(rp.canonical_json(ids).encode()),
        spec.generation,
        codes.tobytes(),
        1024,
        expected["head"],
    )
    head = qp.load(archive.table(spec, "categories.q8.json"), space, control["policy"])
    # Decode the recorded signed Q8 rows with the scalar definition. No
    # feature detection or native dispatch is used for this projection.
    t = head.tensor
    hidden = control["hidden"]
    signed = array("b", t.codes)
    require(
        len(hidden) == head.width and t.group_size == head.width, "projection width"
    )
    q = qp.normalize(
        [
            sum(x * signed[i * head.width + j] for j, x in enumerate(hidden))
            * (2.0**exp)
            for i, exp in enumerate(t.exponents)
        ]
    )
    require(list(q) == expected["q15"] == control["q15"], "projection codes")
    vector = lookup.Vector(space.provider, q, spec.generation, head.digest)
    hits = lookup._reference(((space, vector),), None, 10)
    require([space.ids[i] for i, _ in hits] == expected["top"], "projection ranking")
    return head.digest


def cuts(parts):
    return tuple(
        tuple(packaged().boundaries(parts, kind=k)) for k in ("grapheme", "word")
    )


def refused(encode, raw):
    try:
        encode(raw)
    except ValueError:
        return
    raise ValueError("accepted invalid or out-of-profile text")


def text_trial(archive, profile, ledger, times, reverse):
    # Time just the byte-to-aligned-ID interface. Boundaries, attribution,
    # archive and provenance comparisons are untimed and mandatory.
    language = LANGUAGES[rp.REPERTOIRES.index(profile.spec)]
    encoders = (profile.encode_reference, profile.encode)
    for raw in (
        b"\xc0\x80",
        b"\x80",
        b"\xe0\x80\x80",
        b"\xed\xa0\x80",
        b"\xf4\x90\x80\x80",
        b"x\xf0\x90",
    ):
        for encode in encoders:
            refused(encode, raw)
    require(len(ledger["cases"]) == 162, "text panel width")
    for number, row in enumerate(ledger["cases"]):
        raw = archive.table(profile.spec, row["file"])
        require(sha(raw) == row["source"], "TSV source")
        item = {
            "profile": language,
            "file": row["file"],
            "bytes": len(raw),
            "source": sha(raw),
        }
        if row.get("outside"):
            for encode in encoders:
                refused(encode, raw)
            times.append(dict(item, tokens=0, reference_ns=0, portable_ns=0))
            continue
        elapsed = {}
        for k in (1, 0) if (number + reverse) % 2 else (0, 1):
            start = clock()
            ids = encoders[k](raw)
            elapsed[k] = clock() - start
            require(ids == row["ids"], "token ID drift")
        times.append(
            dict(item, tokens=len(ids), reference_ns=elapsed[0], portable_ns=elapsed[1])
        )
        text = raw.decode("utf8")
        normalized = rp.nfc_lf(text)
        bounds = (*cuts([text]), *cuts([normalized]))
        require(
            sha(normalized.encode()) == row["normalized"]
            and sha(rp.canonical_json(bounds).encode()) == row["cuts"],
            "normalization or boundaries",
        )
        for value, expected in ((text, bounds[:2]), (normalized, bounds[2:])):
            require(
                cuts([value[i : i + 7] for i in range(0, len(value), 7)]) == expected,
                "split boundary drift",
            )
        aligned = list(profile.aligned(raw))
        spans = sorted({pair for _, _, origins, _ in aligned for pair in origins})
        require(
            sha(rp.canonical_json(aligned).encode()) == row["alignment"]
            and b"".join(raw[a:b] for a, b in spans) == raw,
            "source alignment",
        )
    # All modern syllables, plus the fully decomposed and partially composed forms.
    if profile.spec == rp.HANGUL:
        for lead in range(19):
            for medial in range(21):
                cp = 0xAC00 + (lead * 21 + medial) * 28
                final = [""] + [chr(0x11A7 + i) for i in range(1, 28)]
                lv = chr(0x1100 + lead) + chr(0x1161 + medial)
                forms = [
                    "".join(chr(cp + i) for i in range(28)),
                    "".join(lv + t for t in final),
                    "".join(chr(cp) + t for t in final),
                ]
                expected = profile.encode_reference(forms[0].encode())
                require(
                    len(expected) == 28
                    and all(
                        fn(v.encode()) == expected for v in forms for fn in encoders
                    ),
                    "syllable family drift",
                )


def serve(service, run, model, row, captures):
    facts = service.catalog.facts

    def choose(options):
        nonlocal before, after, scores, proposal, rank, ordered
        before = clock()
        selected, scores = transfer.propose(model, pair, options, facts)
        proposal = None if selected is None else facts[selected].value
        support = next((i for i in options if facts[i].pair == pair), None)
        ordered = options
        rank = None if support is None else options.index(support) + 1
        after = clock()
        return support

    before = after = scores = proposal = rank = ordered = None
    start = clock()
    pair = tuple(map(rag.key, row["query"]))
    answer, receipt = run.ask(service, pair, mode=row["arm"], k=3, choose=choose)
    end = clock()
    require(
        list(ordered) == row["rows"]
        and rank == row["rank"]
        and scores == row["scores"]
        and proposal == row["raw"],
        "ranking or reader drift",
    )
    require(
        all(row[k] == v for k, v in asdict(answer).items())
        and sha(receipt.lookup_der) == row["envelope_sha256"],
        "release or evidence drift",
    )
    if answer.citation:
        c = answer.citation
        raw = captures[(c.source, c.object)]
        require(
            sha(raw) == c.sha256
            and 0 <= c.begin < c.end <= len(raw)
            and raw[c.begin : c.end] == answer.value.encode()
            and answer.value == row["gold"],
            "citation",
        )
    else:
        require(
            answer.value is None and answer.status == "abstain", "unverified answer"
        )
    return receipt, (before - start, after - before, end - after, end - start)


def batch_trial(label, service, run, rows, receipts, cache_prior, result):
    pairs = [tuple(map(rag.key, r["query"])) for r in rows]
    reqs = [
        service._request(pair, rag.MODES[r["arm"]], 3)
        for pair, r in zip(pairs, rows, strict=True)
    ]
    epoch = run.binding.epoch

    def check(members):
        for m, ref in zip(members, receipts, strict=True):
            require(m.receipt == ref, "batch and solo receipt mismatch")
        ranked = tuple(tuple(i for i, _ in m.result.matches) for m in members)
        facts = service.catalog.facts
        allowed = join_lookup.masks(epoch.digest.hex(), pairs, facts, ranked)
        for pair, options, hits, row in zip(pairs, ranked, allowed, rows, strict=True):
            expected = tuple(i for i in options if facts[i].pair == pair)
            require(
                tuple(hits) == expected and list(options) == row["rows"], "ranked mask"
            )

    first = batch_lookup.lookup_many(run, service.index, reqs).members
    check(first)
    trace = [m.address for m in first]
    freq = measure(trace + trace, len(trace))
    hits, n = freq.counts["hit"]
    require(hits == n - len(set(trace)) and n == 2 * len(trace), "reuse counts")
    if cache_prior:
        cache, old = cache_prior
        require(
            all(cache.get(epoch, m.address, m.price) is None for m in old),
            "cross-epoch hit",
        )
    cache = ResultCache(len(trace), freq)
    fill = batch_lookup.lookup_many(run, service.index, reqs, cache=cache)
    warm = batch_lookup.lookup_many(run, service.index, reqs, cache=cache)
    check(fill.members)
    check(warm.members)
    tied = 0
    for pair, req, row, member in zip(pairs, reqs, rows, warm.members, strict=True):
        # An address may be shared by two queries. Ground each hit with its own roles.
        run._verify(service.index, req, member.receipt)
        facts = service.catalog.facts
        support = next(
            (i for i, _ in member.result.matches if facts[i].pair == pair), None
        )
        live = service._deliver(pair, req, member.receipt.lookup_der, support)
        require(all(row[k] == v for k, v in asdict(live).items()), "hit delivery")
        if (
            label["panel"] in ("Malayalam", "Sinhala", "Hangul")
            and row["arm"] == "lexical"
            and support is None
        ):
            _, deeper, _ = service._retrieve(pair, "lexical", 4)
            require(
                [i for i, _ in deeper.matches[:3]] == row["rows"]
                and len({d for _, d in deeper.matches}) == 1
                and facts[deeper.matches[3][0]].pair == pair,
                "four-way lexical tie",
            )
            tied += 1
    for base, cold, hit in zip(first, fill.members, warm.members, strict=True):
        price = base.price
        profitable = (
            n * price.probe + hits * price.hit + (n - hits) * (price.scan + price.fill)
            < n * price.scan
        )
        require(
            price.admit(freq) == profitable
            and not cold.hit
            and hit.hit == profitable
            and hit.result == cold.result == base.result,
            "cache price or result",
        )
    result.append(
        dict(
            label,
            epoch=epoch.digest.hex(),
            members=len(trace),
            unique=len(set(trace)),
            hits=sum(int(m.hit) for m in warm.members),
            depth4_recovered=tied,
            observed=hits,
            requests=n,
        )
    )
    return cache, first


def request_trial(
    archive, work, model, profile, language, panel, tokenizer, output, batches, reverse
):
    spec = profile.spec

    def table(f):
        return archive.table(spec, panel + "-" + f + ".json")

    questions = json.loads(table("cases"))
    denied = json.loads(table("denials"))
    registry = sources.Registry(work)
    publication = prior = cache = None
    previous = None
    baseline = digest(epoch_lookup.BASELINE.read_bytes())
    require(len(denied) == 80 and len(questions) == 384, "incomplete frozen panel")

    for rev in (0, 1):
        at = rev + 1
        caps, queries = transfer.fixture(panel, rev)
        captures = {(cap.source, cap.object): cap.raw for cap in caps}
        for cap in caps:
            require(
                archive.table(spec, f"{panel}-{rev}-{cap.source}.tsv") == cap.raw,
                "fixture drift",
            )
        if previous is not None:
            require(
                all(
                    q[:2] == p[:2] and q[2] != p[2]
                    for q, p in zip(queries, previous, strict=True)
                ),
                "revision coverage",
            )
        previous = queries
        published = transfer.ingest(registry, caps, at, spec.generation, first=not rev)

        def new_reader(opt, at=at, published=published):
            return transfer.reader(
                sources.Registry(work, reuse_snapshot=opt), published, lambda: at
            )

        endpoints = [new_reader(False), new_reader(True)]
        epoch = epoch_lookup.from_index(
            endpoints[1].index,
            tokenizer=tokenizer,
            plan_baseline=baseline,
            checkpoint=bytes.fromhex(READER),
        )
        if prior is None:
            publication = Publication(epoch)
        else:
            publication.publish(prior, epoch)
        prior = epoch
        run = epoch_lookup.Execution(
            publication, Binding(epoch, ExecutionScope(P="bcir.offline-facts.v1"))
        )
        rows = [
            row for row in questions if row["arm"] in rag.MODES and row["epoch"] == rev
        ]
        require(
            [(r["case"], r["arm"]) for r in rows]
            == [(i, m) for i in range(16) for m in rag.MODES],
            "panel order",
        )
        require(
            all(
                [*r["query"], r["gold"]] == list(queries[r["case"]])
                and registry.current() == r["registry"]
                for r in rows
            ),
            "original questions",
        )
        label = {"profile": language, "panel": panel, "revision": rev}
        receipts = []
        # One first call per mode on a new endpoint. Published codes, weights
        # and OS caches are resident. All 64 calls then use warmed instances.
        for i, row in enumerate(rows[:4] + rows):
            cold = i < 4
            case = row["case"]
            order = (case + rev + reverse + LANGUAGES.index(language)) % 2
            observations = {}
            for opt in (order, 1 - order):
                endpoint = new_reader(bool(opt)) if cold else endpoints[opt]
                observations[opt] = serve(endpoint, run, model, row, captures)
            receipt, ref = observations[0]
            other, fast = observations[1]
            require(receipt == other, "lookup decision or proof drift")
            if not cold:
                receipts.append(receipt)
            output.append(
                dict(
                    label,
                    case=case,
                    arm=row["arm"],
                    cold=int(cold),
                    portable_first=order,
                    first=int(row["rank"] == 1),
                    recalled=int(row["rank"] is not None),
                    proposed=int(row["raw"] == row["gold"]),
                    correct=int(row["value"] == row["gold"]),
                    abstained=int(row["value"] is None),
                    evidence=sha(receipt.lookup_der),
                    decision=sha(
                        rp.canonical_json(
                            {
                                k: row[k]
                                for k in (
                                    "query",
                                    "gold",
                                    "rows",
                                    "scores",
                                    "raw",
                                    "status",
                                    "value",
                                    "citation",
                                )
                            }
                        ).encode()
                    ),
                    reference_lookup_ns=ref[0],
                    reference_reader_ns=ref[1],
                    reference_release_ns=ref[2],
                    reference_ns=ref[3],
                    portable_lookup_ns=fast[0],
                    portable_reader_ns=fast[1],
                    portable_release_ns=fast[2],
                    portable_ns=fast[3],
                )
            )
        if panel == "Hangul":
            base = f"epochs/{spec.profile}-{rev}/"
            require(
                archive.read(base + "epoch.der") == epoch.encode(), "knowledge binding"
            )
            require(
                archive.read(base + "lookups.der")
                == b"".join(r.lookup_der for r in receipts),
                "original decisions",
            )
            proofs = json.loads(archive.read(base + "certificates.json"))
            for actual, expected in zip(receipts, proofs, strict=True):
                require(
                    actual.certificate.hex() == expected["lookup"], "lookup certificate"
                )
        cache = batch_trial(label, endpoints[1], run, rows, receipts, cache, batches)
        for name, opt in (("reference", False), ("portable", True)):
            # Separate allocation pass so tracing never changes reported latencies.
            candidate = new_reader(opt)
            tracemalloc.start()
            try:
                serve(candidate, run, model, rows[3], captures)
                retained, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            batches[-1][name + "_peak_bytes"] = peak
            batches[-1][name + "_retained_bytes"] = retained
        denials = [("ungranted", "other", at), ("stale", "sam", at + 30)]
        if rev:
            denials.append(("revoked", "sam", 3))
        for name, user, when in denials:
            # Replay earlier clocks before publishing the final revocation.
            if name == "revoked":
                for source in transfer.KINDS:
                    registry.apply(
                        [{"op": "revoke", "source": source, "org": "team", "at": 3}],
                        base=registry.current(),
                    )
            expected = [r for r in denied if r["epoch"] == rev and r["reason"] == name]
            for opt in (False, True):
                service = transfer.reader(
                    endpoints[int(opt)].index.authority.registry,
                    published,
                    lambda t=when: t,
                    user,
                )
                for q, refusal in zip(queries, expected, strict=True):
                    answer = service.ask(*q[:2])
                    require(
                        answer.citation is None
                        and answer.value is None
                        and refusal
                        == dict(
                            reason=name, epoch=rev, query=list(q[:2]), **asdict(answer)
                        ),
                        "denied release drift",
                    )
        batches[-1]["denials"] = 16 * len(denials)


def districts(archive, model, tokenizer):
    """Check the frozen reader's mistakes before and after the live two-role mask."""
    panels = json.loads(archive.read("reader-diagnostic.json"))["districts"]
    oracle = json.loads(archive.read("joins.json"))["districts"]["Hangul"]
    proposed = negatives = positives = 0
    for group, expected in zip(panels, oracle, strict=True):
        rows = [r for r in group["rows"] if r["arm"] == "wrong_relation"]
        queries = [tuple(r["query"]) for r in rows]
        for field in ("candidate", "query"):
            with tempfile.TemporaryDirectory() as work:
                raw = "".join(
                    f"{r[field][0]}\t{r[field][1]}\tother{i}\r\n"
                    for i, r in enumerate(rows)
                ).encode()
                registry = sources.Registry(Path(work))
                pub = transfer.ingest(
                    registry,
                    (rag.Capture("file", "distractors", raw),),
                    1,
                    rp.HANGUL.generation,
                )
                service = transfer.reader(registry, pub, lambda: 1)
                epoch = epoch_lookup.from_index(
                    service.index,
                    tokenizer=tokenizer,
                    plan_baseline=digest(epoch_lookup.BASELINE.read_bytes()),
                    checkpoint=bytes.fromhex(READER),
                )
                run = epoch_lookup.Execution(
                    Publication(epoch),
                    Binding(epoch, ExecutionScope(P="bcir.offline-facts.v1")),
                )
                facts = service.catalog.facts

                def choose(pair, ids, facts=facts):
                    return transfer.propose(model, pair, ids, facts)[0]

                answers = join_lookup.ground(
                    run, service, queries, choose, mode="structured", k=8
                )
                require(
                    epoch.digest.hex() == expected[field]["epoch"], "district epoch"
                )
                for i, (item, reference) in enumerate(
                    zip(answers, expected[field]["records"], strict=True)
                ):
                    require(
                        list(item.eligible) == reference["eligible"]
                        and item.selected == reference["selected"]
                        and asdict(item.answer) == reference["release"],
                        "district released row",
                    )
                    if field == "candidate":
                        pick, scores = transfer.propose(model, queries[i], [i], facts)
                        require(
                            abs(scores[0] - rows[i]["score"]) <= 1e-6,
                            "rounded diagnostic score",
                        )
                        proposed += int(pick is not None)
                        negatives += int(
                            item.answer.value is None and item.answer.citation is None
                        )
                    else:
                        positives += int(item.answer.value == f"other{i}")
    require((proposed, negatives, positives) == (16, 32, 32), "role challenge")
    return {
        "wrong_relation_accepted_by_reader": proposed,
        "blocked": negatives,
        "positive": positives,
    }


def host():
    details = {
        "os": platform.system(),
        "machine": platform.machine(),
        "kernel": platform.release(),
        "python": platform.python_version(),
        "compiler": platform.python_compiler(),
        "torch": torch.__version__,
        "intraop": torch.get_num_threads(),
        "interop": torch.get_num_interop_threads(),
        "clock": "perf_counter_ns",
        "reader": "FP32",
        "ranking": "integer Q15 reference",
        "projection": "scalar Q8",
        "dispatch": "no BCIR native kernels",
        "torch_cpu": torch.backends.cpu.get_cpu_capability(),
    }
    if sys.platform.startswith("linux"):
        info = Path("/proc/cpuinfo")
        if info.is_file():
            fields = dict(
                line.split(":", 1)
                for line in info.read_text().split("\n\n")[0].splitlines()
                if ":" in line
            )
            fields = {key.strip(): value.strip() for key, value in fields.items()}
            details.update(
                cpu=fields.get("model name", "unknown"),
                flags=fields.get("flags", fields.get("Features", "")).split(),
            )
        if hasattr(os, "sched_getaffinity"):
            details["affinity"] = sorted(os.sched_getaffinity(0))
    try:
        import resource
    except ImportError:
        details["peak_rss_bytes"] = None
    else:
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        details["peak_rss_bytes"] = peak * (1 if sys.platform == "darwin" else 1024)
    return details


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("studies", type=Path)
    p.add_argument("catalog", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument(
        "--reverse", action="store_true", help="reverse execution order for the repeat"
    )
    p.add_argument(
        "--profile", choices=LANGUAGES, help="diagnostics only, not a complete run"
    )
    args = p.parse_args()
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    archive = Archive(args.studies)
    model = transfer.load_reader(
        args.studies / "bcir-offline-rag-slm67/reader.json", READER
    )
    inputs = json.loads(archive.read("text.json"))
    require(
        len(inputs["b1"]["documents"]) == 110
        and sum(d["tokens"] for d in inputs["b1"]["documents"]) == 2058249,
        "B1 split",
    )
    summary = json.loads(archive.read("results/summary.json"))
    role_checks = districts(
        archive,
        model,
        bytes.fromhex(inputs["profiles"][rp.HANGUL.profile]["tokenizer"]),
    )
    start = clock()
    catalog = rp.records(args.catalog, rp.HANGUL.generation)
    catalog_ns = clock() - start
    tokens, requests, batches = [], [], []
    bindings = {}
    items = list(zip(LANGUAGES, rp.REPERTOIRES, strict=True))
    for language, spec in reversed(items) if args.reverse else items:
        if args.profile and language != args.profile:
            continue
        ledger = inputs["profiles"][spec.profile]
        t = clock()
        profile = scalar_profile(archive, spec, catalog, ledger)
        head = projection(archive, profile, summary[spec.profile]["projected"])
        bindings[language] = {
            "generation": spec.generation,
            "rows": spec.rows,
            "records": spec.records,
            "count": spec.count,
            "atomic_index_bytes": sys.getsizeof(profile._atomic),
            "tokenizer": profile.digest,
            "head": head,
            "bind_ns": clock() - t,
        }
        text_trial(archive, profile, ledger, tokens, args.reverse)
        for panel in dict.fromkeys(("Hangul", language)):
            with tempfile.TemporaryDirectory() as tmp:
                request_trial(
                    archive,
                    Path(tmp),
                    model,
                    profile,
                    language,
                    panel,
                    bytes.fromhex(profile.digest),
                    requests,
                    batches,
                    int(args.reverse),
                )
        print(language, "verified", len(requests), "requests so far", flush=True)
    args.output.mkdir(parents=True, exist_ok=False)
    for name, rows in zip(REPORTS, (tokens, requests, batches), strict=True):
        write_rows(args.output, name, rows)
    save(
        args.output / "run.json",
        {
            "schema": "bcir.unicode.portable.v1",
            "archive": ARCHIVE,
            "reader": READER,
            "host": host(),
            "districts": role_checks,
            "reverse": args.reverse,
            "profiles": bindings,
            "catalog_ns": catalog_ns,
            "baseline": sha(epoch_lookup.BASELINE.read_bytes()),
            "artifacts": {
                path.name: sha(path.read_bytes())
                for path in sorted(args.output.glob("*.csv.gz"))
            },
        },
    )


if __name__ == "__main__":
    main()
