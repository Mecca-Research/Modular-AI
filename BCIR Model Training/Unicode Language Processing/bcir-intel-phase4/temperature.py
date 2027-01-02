"""Temperature selection uses the development panel only."""

import csv
import io
import json
import math
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
TEMPS = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0)
BANDS = ("absent", "1-8", "9-128", "129+")


def evaluate(l1, work, arms):
    import numpy as np
    from train4 import CPU, placement, spec, tr, prev, platforms, native

    windows = np.load(native.HERE / "b0-train.npz", allow_pickle=False)["101"]
    freq = np.bincount(windows[:, 1:].ravel(), minlength=4096)
    band = np.digitize(freq, [1, 9, 129])
    batches = list(platforms.cases(l1, work, (8, 256)))
    scripts = list(platforms.cases(l1, work, (1, 256)))
    lib = tr.load_lib(l1 / "libbcir_amix_v3.so")
    for arm in arms:
        path = work / f"{arm}.amixckpt"
        stats = {}

        def add(key, logits, target, temps, stats=stats):
            y = target.ravel()
            scores = logits.reshape(-1, 4096)[: len(y)]
            pick = scores.argmax(axis=1)
            sub = scores - scores.max(axis=1, keepdims=True)
            id_ = band[y]
            for t in temps:
                z = sub / t
                total = np.exp(z).sum(axis=1, dtype=np.float64)
                top = 1 / total
                nll = np.log(total) - z[np.arange(len(y)), y]
                slots = id_ * 15 + np.minimum(14, np.floor(top * 15).astype(int))
                hit = pick == y
                blk = stats.setdefault((key, t), np.zeros((4, 4, 15), np.float64))
                for i, value in enumerate((None, hit, top, nll)):
                    blk[i] += np.bincount(slots, weights=value, minlength=60).reshape(4, 15)

        with placement._mask(CPU), tr.AmixModel(lib, spec(101)) as m:
            m.load_checkpoint(path)
            for k, x, y, _ in batches:
                if k == "dev":
                    add(k, m.forward(x.view("u4")), y, TEMPS)
            chosen = min(TEMPS, key=lambda t: (stats["dev", t][3].sum(), abs(t - 1)))
            test = sorted({chosen, 1.0})
            for k, x, y, _ in batches:
                if k != "dev":
                    add("text", m.forward(x.view("u4")), y, test)
        with placement._mask(CPU), tr.AmixModel(lib, spec(101, 1, 256)) as m:
            m.load_checkpoint(path)
            for k, x, y, n in scripts:
                add("profiles", m.forward(x.view("u4")), y.ravel()[:n], test)
        dest = HERE / "calibrated"
        dest.mkdir(exist_ok=True)
        prev.write(
            dest / f"{arm}.json",
            dict(
                arm=arm,
                sha256=prev.sha(path),
                chosen=chosen,
                exposures=np.bincount(band).tolist(),
                stats=[dict(panel=k, t=t, values=a.tolist()) for (k, t), a in stats.items()],
            ),
        )
        print(arm, chosen, flush=True)


def verify(write):
    rows = []
    for p in sorted((HERE / "calibrated").glob("*.json")):
        obj = json.loads(p.read_bytes())
        assert obj["sha256"] == json.loads((HERE / "rounding" / p.name).read_bytes())["sha256"]
        assert obj["exposures"] == [166, 288, 3300, 342]
        dev = {}
        hits = {}
        for r in obj["stats"]:
            k, t = r["panel"], r["t"]
            all_bins = [[sum(b) for b in zip(*channel, strict=True)] for channel in r["values"]]
            assert sum(all_bins[0]) == {"dev": 32768, "text": 49152, "profiles": 3038}[k]
            assert hits.setdefault(k, sum(all_bins[1])) == sum(all_bins[1])
            if k == "dev":
                dev[t] = sum(all_bins[3])
            else:
                assert t in {1, obj["chosen"]}
            for i, name in enumerate((*BANDS, "all")):
                counts, right, prob, loss = (
                    all_bins if name == "all" else [v[i] for v in r["values"]]
                )
                n = int(sum(counts))
                if not n:
                    continue
                assert all(
                    0 <= a <= m and 0 <= b <= m + 1e-9
                    for a, b, m in zip(right, prob, counts, strict=True)
                )
                rows.append(
                    dict(
                        arm=p.stem,
                        panel=k,
                        band=name,
                        temperature=t,
                        selected=int(t == obj["chosen"]),
                        targets=n,
                        correct=int(sum(right)),
                        accuracy=round(sum(right) / n, 9),
                        confidence=round(sum(prob) / n, 9),
                        nll=round(math.fsum(loss) / n, 9),
                        ece=round(sum(abs(x - y) for x, y in zip(right, prob, strict=True)) / n, 9),
                    )
                )
        assert (
            set(dev) == set(TEMPS) and min(dev, key=lambda t: (dev[t], abs(t - 1))) == obj["chosen"]
        )
        assert {(r["panel"], r["t"]) for r in obj["stats"] if r["panel"] != "dev"} == {
            (k, t) for k in ("text", "profiles") for t in {1.0, obj["chosen"]}
        }
    assert {r["arm"] for r in rows} == {
        k.split("/")[1]
        for k in json.loads((HERE / "weights.json").read_bytes())
        if k.startswith("rounding/")
    }
    f = io.StringIO()
    writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    if write:
        (HERE / "temperature.csv").write_bytes(f.getvalue().encode())
    assert (HERE / "temperature.csv").read_text(encoding="utf-8") == f.getvalue()


if __name__ == "__main__":
    if len(sys.argv) > 2:
        evaluate(*map(Path, sys.argv[1:3]), sys.argv[3:])
    else:
        verify("--write" in sys.argv)
