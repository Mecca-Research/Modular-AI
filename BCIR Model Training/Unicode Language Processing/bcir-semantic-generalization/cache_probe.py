"""Supplementary development-only measurement. No production dispatch changes."""

import argparse
import math
import random
import statistics
import sys
from array import array
from pathlib import Path
from time import perf_counter_ns as clock

import torch

import lab
from lab import c

SHAPES = (1, 8, 32, 120)
METHODS = ("full", "branch", "frame", "table")


def topology():
    result = []
    for d in sorted(Path("/sys/devices/system/cpu/cpu0/cache").glob("index*")):
        if (d / "type").read_text().strip() == "Instruction":
            continue

        def read(field, folder=d):
            return (folder / field).read_text().strip()

        result.append(
            dict(
                level=int(read("level")),
                kind=read("type"),
                capacity=read("size"),
                shared=read("shared_cpu_list"),
                line=int(read("coherency_line_size")),
                ways=int(read("ways_of_associativity")),
            )
        )
    return result


def tensor_bytes(t):
    return t.numel() * t.element_size()


def decoded(q, val):
    import domain

    fact = domain.parse(val, *q.pair) if q and val else None
    if not q:
        return None, None, None, None, False
    if fact and fact[1] == q.relation:
        return q.subject, q.target, fact[0], fact[2], q.negative
    return q.subject, q.target, None, None, q.negative


def dense(rows):
    inputs = []
    for subject, target, actor, value, neg in rows:
        hit = actor is not None and actor == subject
        inputs.append([2, 0, 0, 0, int(hit), 0, int(hit and target == value), 0, int(neg)])
    return torch.tensor(inputs, dtype=torch.long)


def frame(rows):
    """Transient signed int32 codes. Zero is unavailable, negative target is NOT."""
    ids = {None: 0}
    buf = array("i")
    c.require(buf.itemsize == 4, "expected 32-bit native int")
    for subject, target, actor, value, neg in rows:
        for name in (subject, target, actor, value):
            ids.setdefault(name, len(ids))
        buf.extend((ids[subject], -ids[target] if neg else ids[target], ids[actor], ids[value]))
    view = torch.frombuffer(buf, dtype=torch.int32).view(-1, 4)
    c.require(view.data_ptr() == buf.buffer_info()[0], "frame copied")
    return view


def unpack(data):
    subject, target, actor, value = data.unbind(1)
    valid = (subject == actor) & (actor != 0)
    return valid.long(), (valid & (target.abs() == value)).long(), (target < 0).long()


def branch(model, hit, match, negative):
    """The identical one-candidate evidence equations. Inactive branches are omitted."""
    z = torch.zeros_like(hit)
    keys = torch.stack((hit, z, z, z, z, z, z, z + 1, z), 1).view(-1, 3, 3).float()
    source = model.evidence(keys).squeeze(2).softmax(1)
    polarity = model.contradiction(negative).softmax(1)
    unknown = source[:, 2]
    agree = source[:, 0] * match
    contrary = (1 - unknown - agree).clamp_min(0)
    yes = polarity[:, 0] * agree + polarity[:, 1] * contrary
    no = polarity[:, 0] * contrary + polarity[:, 1] * agree
    return torch.stack((no, yes, unknown), 1), source


def compile_rows(model):
    # Index = 3 * neg + hit + match. Only three values of hit + match
    # are reachable because a match implies a bound actor.
    features = torch.tensor(
        [
            [2, 0, 0, 0, hit, 0, match, 0, neg]
            for neg in (0, 1)
            for hit, match in ((0, 0), (1, 0), (1, 1))
        ]
    )
    probs, _, evidence = model(features)
    return torch.cat((probs, evidence), 1).contiguous()


def infer(model, method, x, table):
    if method == "full":
        prob, _, source = model(x)
        return prob, source
    if method == "branch":
        return branch(model, x[:, 4], x[:, 6], x[:, 8])
    h, m, n = unpack(x)
    if method == "frame":
        return branch(model, h, m, n)
    if method != "table":
        raise ValueError("unknown method")
    out = table.index_select(0, n * 3 + h + m)
    return out[:, :3], out[:, 3:]


def parity(ref, obs):
    for a, b in zip(ref, obs, strict=True):
        c.require(torch.equal(a.argmax(1), b.argmax(1)), "changed class or source")
    error = max((a - b).abs().max().item() for a, b in zip(ref, obs, strict=True))
    c.require(math.isfinite(error) and error <= 1e-6, "probability drift")
    return error


@torch.inference_mode()
def run(models):
    import domain
    import experiment

    model = next(iter(models.values()))
    stats = dict(
        topology=topology(),
        byteorder=sys.byteorder,
        host=experiment.fit.host(),
        parameters=sum(t.numel() for t in model.parameters()),
        parameter_bytes=sum(tensor_bytes(t) for t in model.parameters()),
        evidence_bytes=sum(
            tensor_bytes(t) for m in (model.evidence, model.contradiction) for t in m.parameters()
        ),
    )
    tables = {}
    compile_ns = []
    for seed, m in models.items():
        for _ in range(11):
            start = clock()
            tables[seed] = compile_rows(m)
            compile_ns.append(clock() - start)
    stats.update(compile_ns=compile_ns, table_bytes=tensor_bytes(tables[seed]))
    rng = random.Random(119)
    runs = []
    details = {}
    states = set()
    for profile, group in lab.batches(lab.split()):
        raw, tasks = lab.bundle(group)
        queries = [domain.extract(q) for _, (_, q, _, _) in tasks]
        with lab.catalog(profile, raw) as (engine, _):
            out, _, _ = lab.execute(engine, raw, queries, models)
            rows = [decoded(q, d.observed.value) for q, d in zip(queries, out, strict=True)]
            spaces = {s.name: len(s.packed) for s in engine.index.spaces}
            details[profile] = dict(
                capture_bytes=len(raw), spaces=spaces, keys=engine.catalog.rows_total
            )
        original = torch.tensor(
            [domain.features(q, d.observed.value) for q, d in zip(queries, out, strict=True)]
        )
        c.require(torch.equal(original, dense(rows)), "dense cues changed")
        states.update(tuple(x) for x in original[:, [4, 6, 8]].tolist())
        for size in SHAPES:
            items = rows[:size]
            x = dense(items)
            z = frame(items)
            for seed, m in models.items():
                ref = infer(m, "full", x, None)
                jobs = []
                for method in METHODS:
                    builder, prepared = (dense, x) if method in ("full", "branch") else (frame, z)
                    err = parity(ref, infer(m, method, prepared, tables[seed]))
                    for fresh in (False, True):
                        jobs.append((method, builder, prepared, err, fresh))
                for repeat in range(5):
                    rng.shuffle(jobs)
                    for method, builder, prepared, err, fresh in jobs:
                        start = clock()
                        data = builder(items) if fresh else prepared
                        built = clock()
                        observed = infer(m, method, data, tables[seed])
                        stop = clock()
                        runs.append(
                            dict(
                                profile=profile,
                                seed=seed,
                                size=size,
                                method=method,
                                fresh=fresh,
                                repeat=repeat,
                                ns=stop - start,
                                build_ns=built - start if fresh else 0,
                                error=max(err, parity(ref, observed)),
                            )
                        )
        print(profile, "frame and evidence checks passed", flush=True)
    c.require(len(states) == 6, "missing evidence state")
    stats.update(states=sorted(states), profiles=details)
    return stats, runs


def summary(runs):
    result = []
    for fresh in (False, True):
        for size in SHAPES:
            part = [r for r in runs if r["fresh"] == fresh and r["size"] == size]
            for method in METHODS:
                values = [v for v in part if v["method"] == method]
                elapsed = sorted(v["ns"] for v in values)
                c.require(len(values) == 360, "incomplete frame sample")
                result.append(
                    dict(
                        size=size,
                        fresh=fresh,
                        method=method,
                        n=len(values),
                        median_ns=statistics.median(elapsed),
                        p95_ns=elapsed[math.ceil(0.95 * len(values)) - 1],
                        build_ns=statistics.median(v["build_ns"] for v in values),
                        speedup=sum(v["ns"] for v in part if v["method"] == "full") / sum(elapsed),
                        max_error=max(v["error"] for v in values),
                    )
                )
    return result


if __name__ == "__main__":
    import gzip

    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    args = ap.parse_args()
    models = lab.load_models()
    stats, runs = run(models)
    lab.unchanged(models)
    args.out.write_bytes(
        gzip.compress(c.obj(dict(stats=stats, summary=summary(runs), runs=runs)), mtime=0)
    )
    print(len(runs), "inner-loop samples")
