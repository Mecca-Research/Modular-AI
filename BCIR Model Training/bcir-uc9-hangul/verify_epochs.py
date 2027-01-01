"""Independent DER writer for the AIS-1 Hangul archive. No BCIR or torch imports."""

import hashlib
import json

BASELINE = "a7fcae3591c6d113ab7e0d352613182a526d6a11fb6f7aaffd5c03cc831e9bc4"
NORMALIZATION = "NFC+LF@17.0.0:10d1b427d12456d115819fa517b9371471c59f75934946c6c9fbf527bf4840e4"
MODES = ("lexical", "dense", "structured", "hybrid")
# Little-endian Q15 is identical across revisions. The value field alone changed.
CODES = {
    "lexical": "296f70eca1e56effd5596f38cb00d62201ee9aea14055eed63a6e6ab77b0a521",
    "dense": "5b4ba7646e21f4e406ab38f6cda822f6881082698393e90fb2a16e72adede99f",
    "structured": "f4d68b81182371066540a827ee2d8834cc690d3e5ecf749767f56fd015291b36",
}


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def read(path):
    return json.loads(path.read_bytes())


def tlv(tag, data):
    n = len(data)
    width = (n.bit_length() + 7) // 8
    length = bytes([n]) if n < 128 else bytes([128 + width]) + n.to_bytes(width, "big")
    return bytes([tag]) + length + data


def pin(index, value):
    raw = bytes.fromhex(value)
    require(len(raw) == 32 and raw.hex() == value, "noncanonical SHA-256")
    return tlv(128 + index, raw)


def sequence(values):
    return tlv(48, b"".join(pin(i, value) for i, value in enumerate(values)))


def epoch(
    folder, program, unicode, tokenizer, checkpoint, catalog, sets, registry=None, revisions=None
):
    fields = dict(
        unicode=unicode,
        catalogs=[catalog],
        sets=sets,
        tokenizer=tokenizer,
        projection=None,
        checkpoint=checkpoint,
        plan_baseline=BASELINE,
        registry=registry,
        revisions=revisions,
    )
    require(read(folder / "pins.json") == fields, f"unexpected pins in {folder.name}")
    ids = catalog["row_ids"]
    gen = catalog["generation"]
    entries = b"".join(sequence([gen, ids, s["descriptor"], s["codes"]]) for s in sets)
    data = (
        pin(0, unicode)
        + tlv(161, sequence([gen, catalog["fingerprint"], ids]))
        + tlv(162, entries)
        + pin(3, tokenizer)
        + pin(5, checkpoint)
        + pin(6, BASELINE)
    )
    if registry is not None:
        data += pin(7, registry) + pin(8, revisions)
    raw = tlv(48, data)
    require(raw == (folder / "epoch.der").read_bytes(), "epoch DER")
    identity = sha(raw)
    components = dict.fromkeys("A B G H M O P Theta U W".split(), "<undeclared>")
    components.update(G={"knowledgeEpoch": identity}, P=program)
    scope = sha(canonical(dict(version="ExecutionScopeV1", components=components)))
    return identity, scope


def certificate(kind, binding, raw, admission=None):
    data = tlv(128, bytes([kind])) + pin(1, binding[0]) + pin(2, binding[1]) + pin(3, sha(raw))
    if admission is not None:
        data += pin(4, admission)
    return tlv(48, data).hex()


def training(root, epochs):
    fits = root / "prealign" / "Hang"
    target = read(fits / "targets.json")
    tokenizer = target["pins"]["tokenizer"]
    generation = target["profile"]["generation"]
    catalog = dict(
        generation=generation,
        fingerprint="b34867d6a101bbdbcab8656a21c82537f0978469fbbe1d97122c56247d0184c1",
        row_ids="d27d05a1d15f617f69f92e5fe7cccaf5f70f597987e647763bc83df0f8ba0889",
    )
    for seed in (101, 202, 303):
        for arm in ("off", "shuffled", "true"):
            name = f"{seed}-{arm}-direct"
            stages = read(fits / (name + ".json"))["ledger"]["records"]
            weights = (fits / (name + ".safetensors")).read_bytes()
            folder = epochs / name
            binding = epoch(folder, "prealign", generation, tokenizer, sha(weights), catalog, [])
            expected = [certificate(4, binding, canonical(item)) for item in stages]
            expected.append(certificate(5, binding, weights))
            require(len(expected) == 4 and read(folder / "certificates.json") == expected, name)
            yield name, binding


def capture(table, revision, rows, unicode):
    """Rebuild revision and row order from cited source bytes and original CRLF framing."""
    objects, ids = [], []
    for number, source in enumerate(("file", "download", "link")):
        payload = (table / f"Hangul-{revision}-{source}.tsv").read_bytes()
        cited = {
            (c["object"], c["revision"], c["sha256"])
            for r in rows
            if (c := r["citation"]) and c["source"] == source
        }
        require(len(cited) == 1, "conflicting or missing citations")
        obj, rev, checksum = cited.pop()
        require(obj == f"held-out-{number}" and checksum == sha(payload), "source bytes")
        objects.append((source, obj, rev, checksum))
        offset = 0
        for line in payload.splitlines(keepends=True):
            left, right, _ = line.split(b"\t")
            ids.append(f"{rev}-{offset + len(left) + len(right) + 2}")
            offset += len(line)
    require(len(ids) == len(set(ids)) == 48, "row order")
    fingerprint = sha(canonical(ids))
    manifest = dict(
        schema="bcir.offline-facts.v1",
        fingerprint=fingerprint,
        unicode=unicode,
        normalization=NORMALIZATION,
    )
    gen = sha(canonical(manifest))
    catalog = dict(generation=gen, fingerprint=fingerprint, row_ids=fingerprint)
    sets = [
        dict(
            catalog=gen,
            row_ids=fingerprint,
            codes=code,
            projection=None,
            descriptor=sha(canonical([name, [name, "offline-v1", 128], 65536])),
        )
        for name, code in CODES.items()
    ]
    return catalog, sorted(sets, key=lambda s: s["descriptor"]), sha(canonical(sorted(objects)))


def serving(root, epochs, report, profile):
    record = report[profile]
    table = root / "results" / profile / "transfer"
    unicode = record["catalog"]["generation"]
    tokenizer = sha((table / "scalar.json").read_bytes())
    require(tokenizer == record["record_features"]["tokenizer"], "transfer tokenizer")
    panel = read(table / "Hangul-cases.json")
    for revision in (0, 1):
        name = f"{profile}-{revision}"
        folder = epochs / name
        rows = [r for r in panel if r["epoch"] == revision and r["arm"] in MODES]
        require(
            [(r["case"], r["arm"]) for r in rows] == [(i, m) for i in range(16) for m in MODES],
            "serving panel",
        )
        catalog, sets, revisions = capture(table, revision, rows, unicode)
        registry = rows[0]["registry"]
        require(all(r["registry"] == registry for r in rows), "registry drift")
        admission = dict(
            generation=registry,
            catalog=catalog["generation"],
            org="team",
            user="sam",
            purpose="retrieve",
            at=revision + 1,
            terms=[],
            rows=list(range(48)),
        )
        require(
            canonical(admission) == canonical(read(folder / "admission.json")), "admission mask"
        )
        auth = sha(canonical(admission))
        binding = epoch(
            folder,
            "bcir.offline-facts.v1",
            unicode,
            tokenizer,
            report["weights"],
            catalog,
            sets,
            registry,
            revisions,
        )
        proofs = read(folder / "certificates.json")
        with (folder / "lookups.der").open("rb") as stream:
            for row, proof in zip(rows, proofs, strict=True):
                size = proof["length"]
                require(type(size) is int and 0 < size <= 65536, "lookup length")
                raw = stream.read(size)
                require(len(raw) == size and sha(raw) == row["envelope_sha256"], "changed lookup")
                inference = {
                    k: row[k]
                    for k in (
                        "arm",
                        "case",
                        "epoch",
                        "query",
                        "rows",
                        "scores",
                        "raw",
                        "envelope_sha256",
                    )
                }
                release = {k: row[k] for k in ("value", "citation", "status", "envelope_sha256")}
                require(
                    proof
                    == dict(
                        length=size,
                        lookup=certificate(1, binding, raw, auth),
                        inference=certificate(6, binding, canonical(inference), auth),
                        action=certificate(7, binding, canonical(release), auth),
                    ),
                    "lookup, inference or action certificate",
                )
            require(not stream.read(1), "trailing lookup evidence")
        yield name, binding


def verify(root, report, profiles, bcir, trial):
    if bcir:
        require(
            sha((bcir / "training/plans/baseline-v1.json").read_bytes()) == BASELINE,
            "plan baseline",
        )
    path = root / "epochs"
    timings = read(root / f"epoch-timings{trial}.json")
    require(
        set(timings) == {f"{p}-{r}" for p in profiles for r in (0, 1)}, "missing timing profile"
    )
    for name, samples in timings.items():
        order = [(i, m, (i + int(name[-1])) % 2 == 0) for i in range(16) for m in MODES]
        require(
            [(s["case"], s["arm"], s["legacy_first"]) for s in samples] == order, "timing panel"
        )
        require(
            all(type(s[k]) is int and s[k] > 0 for s in samples for k in ("legacy_ns", "bound_ns")),
            "invalid timing",
        )
    records = dict(training(root, path))
    for profile in profiles:
        records.update(serving(root, path, report, profile))
    require(set(records) == {p.name for p in path.iterdir()}, "epoch inventory")
    for component in (0, 1):
        require(len({pair[component] for pair in records.values()}) == 57, "reused epoch or scope")
    print("Verified 57 epochs, 3,072 original lookups and 9,252 certificates")
