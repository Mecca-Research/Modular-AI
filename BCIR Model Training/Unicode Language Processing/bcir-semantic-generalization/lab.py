"""Frozen reader and warehouse bridge. Keep the public audit Torch-free."""

import collections
import contextlib
import gzip
import json
import sys
import tempfile
from pathlib import Path
from time import perf_counter_ns as clock

ROOT = Path(__file__).resolve().parent
BASE = ROOT.parent / "bcir-semantic-grounding"
sys.path[:0] = [str(BASE), str(Path.cwd())]
import bridge
from bridge import c

SCRIPTS = c.SCRIPTS
SEEDS = c.SEEDS
FITS = BASE / "anchored/fits"
MODES = ("scalar", "grouped", "replay", "indexed")
TIMED = ("frozen", "transfer")


def sha(path):
    return c.sha(path.read_bytes())


def split(sealed=None):
    name = "test" if sealed else "dev"
    data = gzip.decompress(((sealed or ROOT) / (name + ".jsonl.gz")).read_bytes())
    spec = c.read(ROOT / "inputs.json")[name]
    c.require(c.sha(data) == spec["sha256"], "input drift")
    worlds = [json.loads(line) for line in data.splitlines()]
    c.require(
        len(worlds) == len({w["family"] for w in worlds}) == spec["items"], "family duplication"
    )
    c.require(sum(len(w["tasks"]) for w in worlds) == spec["questions"], "question coverage")
    sources = collections.defaultdict(set)
    for w in worlds:
        sources[w["profile"]].add(w["source"])
    c.require(
        set(sources) == set(SCRIPTS) and all(len(v) == spec["sources"] for v in sources.values()),
        "profile coverage",
    )
    return worlds


def load_models():
    import experiment as ex

    ex.fit.configure()
    c.init_paths()
    ex.s.verify()
    meta = c.read(FITS / "fits.json")
    c.require(
        meta["freeze"] == sha(BASE / "freeze.json")
        and meta["extension"] == sha(BASE / "anchored/registration.json"),
        "registration drift",
    )
    return {
        seed: ex.train.checkpoint(
            FITS, seed, meta["fits"][f"balanced-{seed}"]["checkpoints"]["640"]
        )
        for seed in SEEDS
    }


def unchanged(models):
    import experiment as ex

    fits = c.read(FITS / "fits.json")["fits"]
    for seed, m in models.items():
        c.require(
            ex.fit.state_digest(m) == fits[f"balanced-{seed}"]["checkpoints"]["640"]["state"],
            "state drift",
        )


def generation(profile):
    return bindings[profile]["generation"]


bindings = c.verify_lock()["bindings"]


def batches(worlds, size=8):
    groups = collections.defaultdict(list)
    for w in worlds:
        groups[w["profile"]].append(w)
    for profile, group in groups.items():
        for start in range(0, len(group), size):
            yield profile, group[start : start + size]


def capture(docs):
    return "".join("\t".join(doc) + "\n" for doc in docs).encode()


def bundle(group):
    from unicode.offline_rag import key

    used = set()
    for w in group:
        names = {key(x[0]) for x in w["docs"]} | {key(t[2][0]) for t in w["tasks"]}
        c.require(not used & names, "world alias")
        used.update(names)
    raw = capture(doc for w in group for doc in w["docs"])
    return raw, [(w, t) for w in group for t in w["tasks"]]


@contextlib.contextmanager
def catalog(profile, raw):
    from db.sources import Registry
    from unicode.offline_rag import Capture
    from unicode.rag_checks import ingest, reader

    with tempfile.TemporaryDirectory() as tmp:
        start = clock()
        reg = Registry(Path(tmp))
        pub = ingest(reg, (Capture("file", "story", raw),), 1, generation(profile))
        engine = reader(reg, pub, lambda: 1)
        yield engine, clock() - start


def forward(models, features):
    import experiment as ex

    values = []
    elapsed = 0
    for model in models.values():
        preds, ns = ex.predict(model, features)
        elapsed += ns
        values.append(preds)
    return list(zip(*values, strict=True)), elapsed


def execute(engine, raw, queries, models, mode="indexed"):
    import domain
    from slm.evidence_batch import evaluate

    times = {}
    conf = []

    def predict(values):
        start = clock()
        times["lookup_ns"] = start - first
        xs = [domain.features(q, v) for q, v in zip(queries, values, strict=True)]
        preds, times["model_ns"] = forward(models, xs)
        conf.extend(tuple(r[1] for r in p) for p in preds)
        p = [tuple(r[0] for r in item) for item in preds]
        times["prepare_ns"] = clock() - start - times["model_ns"]
        return p

    first = clock()
    out = evaluate(engine, raw, queries, domain.parse, predict, mode=mode)
    times["wall_ns"] = clock() - first
    times["verify_ns"] = (
        times["wall_ns"] - times["lookup_ns"] - times["model_ns"] - times["prepare_ns"]
    )
    return out, conf, times


def proof(decision):
    obs = decision.observed
    if obs is None:
        return None
    pin = obs.citation
    return [
        obs.status,
        obs.envelope_sha256,
        [pin.sha256, pin.begin, pin.end] if pin else None,
        decision.allowed,
    ]


def frozen_batches(items):
    import domain
    import retrieve

    for profile, worlds in retrieve.partitions(items):
        raw = capture((name, "home", sentence) for docs, _ in worlds for name, sentence in docs)
        ids = [i for _, indices in worlds for i in indices]
        questions = [domain.extract(items[i]["q"]) for i in ids]
        yield profile, raw, ids, questions


def compare_domain():
    import domain
    from slm.evidence_batch import Query

    examples = (
        ("Was X not the home of A in 2001?", Query("A", "home@2001", "X", True)),
        ("Did A live in X as of 2001?", Query("A", "home@2001", "X")),
        ("Was someone involved?", None),
    )
    for question, parsed in examples:
        c.require(domain.extract(question) == parsed, "question binding")
    a = "In 2004, A moved to X and worked in Z."
    b = "In 2001, A lived in Y and worked in Q."
    for text in (a + " " + b, b + " " + a):
        for rel, expected in [
            ("home@1999", None),
            ("home@2001", "Y"),
            ("home@2005", "X"),
            ("work@2004", "Z"),
        ]:
            c.require(
                domain.parse(text, "A", rel) == (("A", rel, expected) if expected else None),
                "time selection",
            )
        c.require(
            domain.parse(text + " " + a.replace("X", "Q"), "A", "home@2004") is None, "conflict"
        )
        c.require(domain.parse(text + " Unknown.", "A", "home@2004") is None, "unparsed suffix")
