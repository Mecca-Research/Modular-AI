"""Run from BCIR with training/tools/slm on PYTHONPATH. Uses the A1 engine pin."""

import argparse
import csv
import gzip
import hashlib
import json
import statistics
import subprocess
import tempfile
from pathlib import Path

import h2_recall as h


def patch():
    s = (h.HERE / "h2_recall.inc").read_text()
    s = s.replace("if (argc != 6)", "if (argc != 7)")
    s = s.replace(
        "const uint32_t steps = 260",
        """int mode = atoi(argv[6]);
    if (!mode) {
        FILE *p = fopen("final.f32","rb");
        if (!p || fread(m.params, sizeof(float), m.n_params,p)!=m.n_params || fclose(p)) return 7;
    }
    float peak = mode == 1 ? 0.0015f : 0.003f;
    const uint32_t steps = mode == 2 ? 520 : 260""",
    )
    s = s.replace("0.003f *", "peak *").replace("st < steps;", "mode && st < steps;")
    s = s.replace("0xDEADBEEF9999ULL", "0xCAFE778899ULL")
    s = s.replace(
        "bcir_sha256_update(h, (const uint8_t *)x",
        """for (int i=0;i<384;++i) {
        int t = i%48;
        int expected = t==45 || (task==3 && (t==36 || t==39 || t==42));
        if (mask[i]!=expected || (expected && (x[i-1]!=66 || x[i+1]!=y[i]))) abort();
    }
    bcir_sha256_update(h, (const uint8_t *)x""",
    )
    return (
        s.replace(r"\"prediction\":%u", r"\"prediction\":%u,\"gap\":%.9g")
        .replace(
            "task, b * 8 + i / 48, i % 48, y[i], best);",
            "task, b * 8 + i / 48, i % 48, y[i], best, row[best]-second);",
        )
        .replace(
            'printf("{\\"task',
            """float second = -INFINITY;
                for (unsigned k=0;k<256;++k) if(k!=best && row[k]>second) second=row[k];
                printf("{\\"task""",
        )
    )


def main(a):
    out = a.out.resolve()
    out.mkdir()
    data = patch()
    rows = []
    hashes = {s: set() for s in h.SEEDS}
    with tempfile.TemporaryDirectory() as tmp:
        wd = Path(tmp)
        h.HERE = wd
        (wd / "h2_recall.inc").write_text(data)
        binary = h.build(a.peer, wd, out)
        for seed in h.SEEDS:
            for name, (layers, width, period) in h.CALIBRATION.items():
                src = a.calibration / f"{seed}-{name}"
                base = json.loads((src / "run.json").read_bytes())
                for mode, kind in enumerate(["replay", "half-lr", "double-steps"]):
                    if mode and (layers != 12 or period):
                        continue
                    dest = out / f"{seed}-{name}-{kind}"
                    dest.mkdir()
                    weights = wd / "final.f32"
                    if not mode:
                        weights.write_bytes(gzip.decompress((src / "final.f32.gz").read_bytes()))
                        if h.sha(weights) != base["weights_sha256"]:
                            raise ValueError("bad input")
                    cmd = [
                        binary,
                        "4",
                        str(seed),
                        str(layers),
                        "OPT-H1" if period else "OPT-B1",
                        str(width),
                        str(mode),
                    ]
                    lines = subprocess.check_output(cmd, cwd=wd).splitlines(keepends=True)
                    meta = json.loads(lines[-1])
                    hashes[seed].add(meta["eval_sha256"])
                    meta["weights_sha256"] = h.sha(weights)
                    if mode:
                        (dest / "steps.jsonl").write_bytes(b"".join(lines[:-673]))
                        (dest / "final.f32.gz").write_bytes(
                            gzip.compress(weights.read_bytes(), compresslevel=3, mtime=0)
                        )
                        if mode == 1 and meta["train_sha256"] != base["train_sha256"]:
                            raise ValueError("LR ablation changed data")
                    else:
                        meta["train_sha256"] = base["train_sha256"]
                        if meta["weights_sha256"] != base["weights_sha256"]:
                            raise ValueError("reload drift")
                    h.write_json(dest / "run.json", meta)
                    weights.unlink()
                    (dest / "predictions.jsonl").write_bytes(b"".join(lines[-673:-1]))
                    pred = list(map(json.loads, lines[-673:-1]))
                    steps = list(
                        map(
                            json.loads,
                            ((dest if mode else src) / "steps.jsonl").read_bytes().splitlines(),
                        )
                    )
                    if len(steps) != (520 if mode == 2 else 260):
                        raise ValueError("steps")
                    scores = {}
                    for t, key in enumerate(h.TASKS):
                        p = [x for x in pred if x["task"] == t]
                        scores[key] = statistics.mean(x["prediction"] == x["target"] for x in p)
                    r = dict(
                        seed=seed,
                        arm=name,
                        condition=kind,
                        macro=statistics.mean(scores.values()),
                        **scores,
                        unique=len({p["prediction"] for p in pred}),
                        mean_top_gap=statistics.mean(p["gap"] for p in pred),
                        clip_fraction=statistics.mean(s["grad_norm"] > 1 for s in steps),
                        **{
                            "last10_" + k: statistics.mean(x["loss"] for x in steps[t::4][-10:])
                            for t, k in enumerate(h.TASKS)
                        },
                    )
                    rows.append(r)
                    print(dest.name, round(r["macro"], 4), r["unique"], flush=True)
    if any(len(v) != 1 for v in hashes.values()):
        raise ValueError("episodes")
    with (out / "development.csv").open("w") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    (out / "development.py").write_bytes(Path(__file__).read_bytes())
    (out / "probe.inc").write_text(data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ["out", "peer", "calibration"]:
        parser.add_argument("--" + name, type=Path, required=True)
    main(parser.parse_args())
