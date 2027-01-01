"""Post-observation fixture correction. Rebuild complete affected catalogs only."""

import argparse
import copy
import gzip
import json
from pathlib import Path

import lab
import transfer
from lab import ROOT, c


def repair(worlds):
    revised = copy.deepcopy(worlds)
    changed = []
    for i, w in enumerate(revised):
        for task in w["tasks"]:
            kind, q, (who, rel, target, neg), _ = task
            if not q.startswith("By ") or (kind == "changed" and i % 200 % 5 == 0):
                continue
            role, year = rel.split("@")
            c.require(96 <= i % 200 <= 99 and role in ("home", "work"), "unregistered edit")
            c.require(q == f"By {year}, had {who} made {target} their home?", "unexpected old form")
            verb = "live" if role == "home" else "work"
            task[1] = f"Did {who} {'not ' if neg else ''}{verb} in {target} as of {year}?"
            changed.append(i)
    c.require(len(changed) == 288 and len(set(changed)) == 96, "repair coverage")
    return revised


def commitment(worlds):
    return c.sha(b"".join(c.obj(w) + b"\n" for w in worlds))


def corrected_trace(models, sealed, catalog, out):
    import experiment

    original = lab.split(sealed)
    revised = repair(original)
    c.require(
        commitment(revised) == c.read(ROOT / "amendment.json")["corrected"], "revised commitment"
    )
    scalar = transfer.inspect(revised, catalog, sealed)
    prior = sealed / "trace-test.gz"
    c.require(lab.sha(prior) == c.read(ROOT / "test/transfer.json")["trace"], "first trace")
    with gzip.open(prior) as f:
        results = [json.loads(line) for line in f]
    c.require(len(results) == 72000, "first observations")
    changed = rerun = 0
    times = {}
    for offset in range(0, len(original), 8):
        a = original[offset : offset + 8]
        b = revised[offset : offset + 8]
        if a == b:
            continue
        c.require(lab.bundle(a)[0] == lab.bundle(b)[0], "capture changed")
        rows = list(transfer.run(models, b))
        times.update(rows.pop()["timing"])
        c.require(len(rows) == 120, "replay size")
        for j, record in enumerate(rows):
            position = offset * 15 + j
            old = results[position]
            role = j % 15
            question_changed = a[j // 15]["tasks"][role] != b[j // 15]["tasks"][role]
            c.require(
                c.obj(old["slots"]) == c.obj(record["slots"])
                and c.obj(old["frozen"]) == c.obj(record["frozen"])
                and old["gold"] == record["gold"],
                "control drift",
            )
            if not question_changed:
                c.require(c.obj(old) == c.obj(record), "neighbor drift")
            changed += question_changed
            rerun += 1
            results[position] = record
    c.require((changed, rerun, len(times)) == (288, 2880, 24), "incomplete repair")
    with out.open("xb") as f, gzip.GzipFile(fileobj=f, mode="wb", filename="", mtime=0) as z:
        for r in results:
            z.write(c.obj(r) + b"\n")
    return dict(
        host=experiment.fit.host(),
        scalar=scalar,
        trace=lab.sha(out),
        timing=times,
        previous=lab.sha(prior),
        rerun=rerun,
        revised=changed,
        reused=len(results) - rerun,
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("catalog", type=Path)
    ap.add_argument("sealed", type=Path)
    ap.add_argument("out", type=Path)
    args = ap.parse_args()
    models = lab.load_models()
    result = corrected_trace(models, args.sealed, args.catalog, args.out)
    lab.unchanged(models)
    c.save(ROOT / "corrected/transfer.json", result)
    print("revised", result["revised"], "rerun", result["rerun"], "reused", result["reused"])
