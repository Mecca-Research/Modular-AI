"""Frozen, paired inference. Outputs include individual decisions, keep tests private."""

import argparse
import gzip
from pathlib import Path
from time import perf_counter_ns as clock

import torch

import retrieve
import study as s
import train
from bridge import SKILLS, c, encode

# isort: split
import audit
import evidence
import fit
import measure


@torch.inference_mode()
def predict(m, inputs, disable=None):
    batch = torch.tensor(inputs)
    start = clock()
    p, role, source = m(batch, disable=disable)
    conf, pred = p.max(dim=1)
    r = role.argmax(1)
    e = source.argmax(1)
    elapsed = clock() - start
    return list(
        zip(pred.tolist(), conf.tolist(), r.tolist(), e.tolist(), strict=True)
    ), elapsed


def reference(items, rows, split, results, timing):
    """Replay all three D checkpoints on both the old and the new questions."""
    folder = c.ROOT / "results/fits"
    manifest = c.read(c.ROOT / "manifest.json")["files"]
    c.require(
        s.sha(folder / "fits.json") == manifest["results/fits/fits.json"], "old ledger"
    )
    meta = c.read(folder / "fits.json")["fits"]
    models = {
        seed: measure.checkpoint(folder, meta[f"D-{seed}"], "final")[0]
        for seed in c.SEEDS
    }
    for offset in range(0, len(items), 960):
        start = clock()
        batch = items[offset : offset + 960]
        data = fit.Data([{"c": r["c"], "q": r["q"], "y": -1} for r in batch], rows)
        timing["D_prepare_ns"] = timing.get("D_prepare_ns", 0) + clock() - start
        timing["D_words"] = timing.get("D_words", 0) + int(data.length.sum())
        for seed, m in models.items():
            tag = f"D-{seed}"
            out, ns, _ = measure.predict(m, data, list(range(len(batch))), probe=False)
            results.setdefault(tag, {}).update(
                {offset + i: (p, prob, None, None) for i, p, prob, *_ in out}
            )
            timing[tag] = timing.get(tag, 0) + ns
    print("D replay", split, len(items))


def items_for(split, sealed):
    return c.read_split(split, sealed / "language" if sealed else None) + s.new_split(
        split, sealed / "binding" if sealed else None
    )


def inference(catalog, output, sealed):
    fit.configure()
    split = "test" if sealed else "dev"
    s.verify()
    rp, rows = c.catalog(catalog)
    lock = c.verify_lock()
    ledger = c.read(s.FITS / "fits.json")
    c.require(ledger["freeze"] == s.sha(s.LOCK), "fit drift")
    items = items_for(split, sealed)
    # The frozen audit prints the size of the "test" entry unconditionally.
    # Give it only the selected rows, then restore the real split name.
    checked = audit.check_panels({"test": items}, rp, rows, lock)
    scalar = {k: {split: v["test"]} for k, v in checked.items()}
    original = c.read(s.ROOT / "audit.json")["scalar"]
    for key in c.SCRIPTS:
        for field in ("items", "bytes", "ids", "digest"):
            c.require(
                scalar[key][split][field] == original[key][split][field],
                "split audit drift",
            )
    result = {}
    timing = {}
    start = clock()
    result["exact-0"] = {
        i: (evidence.exact(r, rows, rp), None, None, None)
        for i, r in enumerate(items)
        if r["skill"] == "orthography"
    }
    timing["exact-0"] = clock() - start
    reference(items, rows, split, result, timing)
    start = clock()
    ids = [i for i, r in enumerate(items) if r["skill"] in SKILLS]
    reading = [i for i in ids if "docs" in items[i]]
    features = {i: encode(items[i]) for i in ids}
    timing["feature_ns"] = clock() - start
    models = {}

    def record(name, model, indices, inputs=None, disable=None):
        values, elapsed = predict(
            model,
            inputs if inputs is not None else [features[i] for i in indices],
            disable,
        )
        result[name] = dict(zip(indices, values, strict=True))
        timing[name] = elapsed

    for seed in c.SEEDS:
        budget = min(
            ledger["fits"][f"{order}-{seed}"]["checkpoints"]["640"]["elapsed_ns"]
            for order in s.PLAN["schedules"]
        )
        for order in s.PLAN["schedules"]:
            rec = ledger["fits"][f"{order}-{seed}"]
            checkpoints = rec["checkpoints"]
            for stage, step in enumerate(rec["ends"], 1):
                m = train.checkpoint(s.FITS, seed, checkpoints[str(step)])
                arm = order if stage == 4 else f"{order}{stage}"
                selected = [i for i in ids if items[i]["skill"] in SKILLS[:stage]]
                record(f"{arm}-{seed}", m, selected)
            cutoff = max(
                int(k) for k, x in checkpoints.items() if x["elapsed_ns"] <= budget
            )
            timing[f"cutoff_{order}_{seed}"] = cutoff
            record(
                f"time-{order}-{seed}",
                train.checkpoint(s.FITS, seed, checkpoints[str(cutoff)]),
                ids,
            )
            if order == "balanced":
                models[seed] = m
                for head in ("role", "evidence", "contradiction"):
                    record(f"no-{head}-{seed}", m, ids, disable=head)
                for key, context in (
                    ("oracle", retrieve.oracle),
                    ("wrong", retrieve.distractor),
                    ("empty", lambda _r: []),
                ):
                    record(
                        f"{key}-{seed}",
                        m,
                        reading,
                        [encode(items[i], context(items[i])) for i in reading],
                    )
    print("reading", len(reading), "queries")
    proposals, checked, stats, proofs = retrieve.live(
        items, models, predict, lock["bindings"]
    )
    for seed in c.SEEDS:
        result[f"live-{seed}"] = proposals[seed]
        result[f"verified-{seed}"] = checked[seed]
        c.require(
            fit.state_digest(models[seed])
            == ledger["fits"][f"balanced-{seed}"]["checkpoints"]["640"]["state"],
            "reader modified",
        )
    trace = {
        "split": split,
        "freeze": s.sha(s.LOCK),
        "fits": s.sha(s.FITS / "fits.json"),
        "scalar": scalar,
        "retrieval": stats,
        "proofs": proofs,
        "host": fit.host(),
        "timing": timing,
    }
    # Stream per condition to bound memory and retain the exact matched order.
    with (
        output.open("xb") as f,
        gzip.GzipFile(fileobj=f, mode="wb", compresslevel=5, mtime=0) as gz,
    ):
        gz.write(c.obj(trace) + b"\n")
        for key, values in sorted(result.items()):
            gz.write(c.obj([key, [[i, *v] for i, v in sorted(values.items())]]) + b"\n")
    print(split, len(result), "conditions", s.sha(output))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("catalog", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument("--sealed", type=Path)
    a = ap.parse_args()
    inference(a.catalog, a.output, a.sealed)
