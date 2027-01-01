"""AIS-4 independent replay from column values, captured TSV bytes and AIS-3 decisions."""

from collections import defaultdict
from functools import lru_cache

from reader_diagnostic import key
from verify_epochs import MODES, canonical, read, require, sha

# Digest from the published generation's sorted JSONL, before join execution.
COLUMNS = "27e6da6af2755d35dcaeb15993567c75205b8609a1281cd03cfac8441033cbd9"


def catalog(data, samples, pin):
    columns = data["columns"]
    require(data["generation"] == pin and sha(canonical(columns)) == COLUMNS, "projection pin")
    require(set(data["joins"]) == set(samples) == {"thai", "all"}, "catalog scopes")
    for scope, receipts in data["joins"].items():
        require(set(receipts) == set(columns) == set(samples[scope]), "incomplete join panel")
        for name, values in columns.items():
            # Invert raw target values independently, omitting missing measurements.
            by_value = defaultdict(list)
            for row, value in enumerate(values):
                if value is not None and (scope == "all" or columns["script"][row] == "Thai"):
                    by_value[value].append(row)
            by_source = defaultdict(list)
            selected = [i for i, s in enumerate(columns["script"]) if s == "Hang"]
            for i in selected:
                if values[i] in by_value:
                    by_source[values[i]].append(i)
            runs = sorted((rows, by_value[key]) for key, rows in by_source.items())
            count = sum(len(x) * len(y) for x, y in runs)
            method = "merge" if any(type(x) is int for x in values) else "postings"
            emitted = []
            windows = (
                [selected]
                if scope == "thai"
                else [range(i - 4, i + 4) for i in (8192, 12288, 16384)]
            )
            for page in windows:
                pairs = [(i, j) for i in page for j in by_value.get(values[i], ())]
                emitted.append(
                    dict(
                        first=page[0], last=page[-1], count=len(pairs), pairs=sha(canonical(pairs))
                    )
                )
            expected = dict(
                method=method, count=count, groups=sha(canonical(runs)), emitted=emitted
            )
            require(receipts[name] == expected, "row pair, strategy or cardinality drift")
            metrics = samples[scope][name]
            require(
                set(metrics)
                == {
                    "nested_ns",
                    "catalog_ns",
                    "lower_ns",
                    "gem_ns",
                    "ir_count_ns",
                    "catalog_count_ns",
                }
                and all(type(v) is int and v > 0 for v in metrics.values()),
                "join timing",
            )
            del pairs


def serving(data, batch, results):
    require(set(data) == set(batch) and len(data) == 48, "join serving inventory")

    @lru_cache(maxsize=1)
    def cases(profile):
        # Each profile has distinct lookup envelopes even when the source bytes agree.
        table = results / profile / "transfer"
        return {
            (r["epoch"], r["case"], r["arm"]): r
            for r in read(table / "Hangul-cases.json")
            if r["arm"] in MODES
        }

    @lru_cache(maxsize=2)
    def facts(profile, revision):
        table = results / profile / "transfer"
        return [
            key(line.split("\t")[:2])
            for kind in ("file", "download", "link")
            for line in (table / f"Hangul-{revision}-{kind}.tsv").read_bytes().decode().splitlines()
        ]

    for name, trial in data.items():
        profile, suffix = name.rsplit("-", 1)
        revision = int(suffix)
        base = batch[name]
        require(trial["epoch"] == base["epoch"], "stale join tag")
        members = {(r["case"], r["arm"]): r for r in base["members"]}
        ordered = [(i, arm) for arm in MODES for i in range(16)]
        for (i, arm), observed in zip(ordered, trial["records"], strict=True):
            control = cases(profile)[revision, i, arm]
            ref = members[i, arm]
            pair = key(control["query"])
            ids = [j for j, _ in ref["matches"] if facts(profile, revision)[j] == pair]
            release = {k: control[k] for k in ("value", "citation", "status", "envelope_sha256")}
            selected = ids[0] if ids and control["scores"][control["rank"] - 1] >= 0.5 else None
            answer = (
                release
                if selected is not None
                else dict(release, value=None, citation=None, status="abstain")
            )
            require(
                len(ids) <= 1
                and control["rank"] == (control["rows"].index(ids[0]) + 1 if ids else None)
                and release["value"] == (control["gold"] if ids else None)
                and release["status"] == ("supported" if ids else "abstain")
                and bool(release["citation"]) == bool(ids)
                and sha(canonical([control["scores"], control["raw"], release])) == ref["inference"]
                and observed
                == dict(
                    case=i,
                    arm=arm,
                    address=ref["address"],
                    eligible=ids,
                    selected=selected,
                    release=answer,
                ),
                "joined proposal or provenance drift",
            )


def districts(root, trials, original):
    require(set(trials) == set(original), "district join inventory")
    for lang, panels in trials.items():
        truth = read(root.parent / f"bcir-uc9-{lang.lower()}" / "reader-diagnostic.json")[
            "districts"
        ]
        for observed, baseline, source in zip(panels, original[lang], truth, strict=True):
            require(
                set(observed) == {"candidate", "query"}
                and observed["candidate"]["epoch"] != observed["query"]["epoch"],
                "district epoch",
            )
            exact = [r for r in source["rows"] if r["arm"] == "exact"]
            for field in ("candidate", "query"):
                raw = "".join(
                    f"{r[field][0]}\t{r[field][1]}\tother{i}\r\n" for i, r in enumerate(baseline)
                ).encode()
                for i, (r, ref, pos) in enumerate(
                    zip(observed[field]["records"], baseline, exact, strict=True)
                ):
                    release = r["release"]
                    keep = field == "query"
                    supported = keep and pos["score"] >= 0.5
                    require(
                        pos["query"] == ref["query"]
                        and r["eligible"] == ([i] if keep else [])
                        and r["selected"] == (i if supported else None),
                        "wrong district eligibility",
                    )
                    if not keep:
                        require(
                            release["envelope_sha256"] == ref["envelope"], "changed negative query"
                        )
                    if supported:
                        citation = release["citation"]
                        value = f"other{i}"
                        require(
                            release["status"] == "supported"
                            and release["value"] == value
                            and citation["sha256"] == sha(raw)
                            and raw[citation["begin"] : citation["end"]] == value.encode(),
                            "district citation",
                        )
                    else:
                        require(
                            release["status"] == "abstain"
                            and release["value"] is release["citation"] is None,
                            "unsupported release",
                        )


def verify(root, report, profiles, trial):
    data = read(root / "joins.json")
    batch = read(root / "batches.json")
    require(data["schema"] == "bcir.join-study.v1", "join version")
    catalog(
        data["catalog"],
        read(root / f"join-timings{trial}.json"),
        report[profiles[-1]]["catalog"]["generation"],
    )
    serving(data["serving"], batch["serving"], root / "results")
    rows = [r for study in data["serving"].values() for r in study["records"]]
    require(
        len(rows) == 3072
        and sum(r["selected"] is not None for r in rows) == 2928
        and sum(not r["eligible"] for r in rows) == 144,
        "masked decision totals",
    )
    districts(root, data["districts"], batch["districts"])
    print("Verified 60 catalog joins, 3,072 tagged decisions and 384 district controls")
