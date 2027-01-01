"""Apply previously frozen fits to one committed split, without any updates."""

import argparse
import gzip
import math
from pathlib import Path
from time import perf_counter_ns as clock

import course as c
import evidence
import fit
import torch


def checkpoint(folder, record, which):
    saved = (
        record[which]
        if isinstance(which, str)
        else record["checkpoints"][which // c.STRIDE - 1]
    )
    path = folder / f"{record['arm']}-{record['seed']}-{saved['step']}.safetensors"
    c.require(c.sha(path.read_bytes()) == saved["file"], "checkpoint bytes")
    m = fit.restore(path, record["seed"])
    c.require(fit.state_digest(m) == saved["state"], "checkpoint state")
    return m, saved


@torch.inference_mode()
def predict(model, data, indices, disable=None, probe=True):
    results = []
    elapsed = 0
    calls = 0
    for start in range(0, len(indices), 96):
        ids = indices[start : start + 96]
        t = clock()
        probs = model(*data.batch(ids), disable=disable).softmax(1)
        confidence, prediction = probs.max(1)
        elapsed += clock() - t
        calls += 1
        if probe:
            states = torch.cat([data.causal[i] for i in ids])
            losses = []
            for block in states.split(4096):
                logits = model.predict_byte(block[:, 0], block[:, 1])
                losses.append(
                    torch.nn.functional.cross_entropy(
                        logits, block[:, 2], reduction="none"
                    )
                    / math.log(2)
                )
            lengths = [len(data.causal[i]) for i in ids]
            bits = [float(x.double().sum()) for x in torch.cat(losses).split(lengths)]
        else:
            bits = [None] * len(ids)
        for i, y, conf, loss in zip(
            ids, prediction.tolist(), confidence.tolist(), bits, strict=True
        ):
            results.append([i, y, conf, loss, len(data.causal[i]), len(data.words[i])])
    return results, elapsed, calls


def measure(folder, split, sealed, out):
    fit.configure()
    rp, rows = c.catalog(folder.catalog)
    lock = c.verify_lock()
    record = c.read(folder.fits / "fits.json")
    c.require(
        record["freeze"] == c.sha((c.ROOT / "freeze.json").read_bytes()),
        "fit provenance",
    )
    # No prediction or checkpoint choice depends on a target.
    items = c.read_split(split, sealed)
    live = evidence.live(items, lock["bindings"])
    base = []
    for r in items:
        probe = {
            k: v
            for k, v in r.items()
            if k in ("skill", "c", "q", "subject", "place", "docs")
        }
        base.append(probe)
    output = {}

    def store(tag, state, values, ns, calls, prep=0):
        output[tag] = {
            "state": state,
            "values": values,
            "model_ns": ns,
            "batches": calls,
            "prepare_ns": prep,
        }

    start = clock()
    plain = [
        [i, evidence.exact(x, rows, rp), None, None, c.byte_count(x), 0]
        for i, x in enumerate(base)
    ]
    exact_ns = clock() - start
    store("A", None, plain, 0, 0)
    ids = list(range(len(base)))
    read_ids = [i for i, x in enumerate(base) if x["skill"] == "reading"]

    def inputs(items, features):
        # Dummy targets ensure that even accidental label access is uninformative.
        start = clock()
        data = fit.Data([{"c": x["c"], "q": x["q"], "y": -1} for x in items], features)
        return data, clock() - start

    for arm in ("C", "E", "B", "D"):
        features = None if arm == "C" else c.permuted(rows) if arm == "E" else rows
        data, prep = inputs(base, features)
        for seed in c.SEEDS:
            name = f"{arm}-{seed}"
            run = record["fits"][name]
            m, last = checkpoint(folder.fits, run, "final")
            store(name, last["state"], *predict(m, data, ids), prep=prep)
            timed, limit = checkpoint(folder.fits, run, "equal_time")
            store(
                "time-" + name, limit["state"], *predict(timed, data, ids, probe=False)
            )
            if arm == "D":
                for head in (0, 1):
                    store(
                        f"E-no{head}-{seed}",
                        last["state"],
                        *predict(m, data, ids, disable=head, probe=False),
                    )
                for j in range(1, len(c.SKILLS)):
                    prior, entry = checkpoint(folder.fits, run, j * c.STEPS)
                    valid = [
                        i for i, x in enumerate(base) if x["skill"] in c.SKILLS[:j]
                    ]
                    store(
                        f"stage{j}-{seed}",
                        entry["state"],
                        *predict(prior, data, valid, probe=False),
                    )
                c.require(fit.state_digest(m) == last["state"], "changed D")
        print(split, arm, "all seeds", flush=True)
        del data
    for setting in ("F-empty", "F-oracle", "F-live", "F-wrong"):
        probes = [dict(base[i], c=live[items[i]["family"]][setting]) for i in read_ids]
        data, prep = inputs(probes, rows)
        for seed in c.SEEDS:
            m, last = checkpoint(folder.fits, record["fits"][f"D-{seed}"], "final")
            pred, ns, calls = predict(m, data, list(range(len(probes))), probe=False)
            for v in pred:
                v[0] = read_ids[v[0]]
            store(f"{setting}-{seed}", last["state"], pred, ns, calls, prep)
            c.require(fit.state_digest(m) == last["state"], "changed evidence reader")
        del data
    trace = {
        "schema": "bcir.course.trace.v1",
        "split": split,
        "host": fit.host(),
        "conditions": output,
        "evidence": live,
        "exact_ns": exact_ns,
        "fits": c.sha((folder.fits / "fits.json").read_bytes()),
    }
    out.write_bytes(gzip.compress(c.obj(trace), compresslevel=5, mtime=0))
    print(split, len(output), "conditions", c.sha(out.read_bytes()), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("catalog", type=Path)
    p.add_argument("fits", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument(
        "--sealed", type=Path, help="External test package. Omit for development."
    )
    a = p.parse_args()
    measure(a, "test" if a.sealed else "dev", a.sealed, a.output)
