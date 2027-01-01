"""Post-hoc, fixed-weight sensitivity test on all four single-candidate controls."""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

import torch

from verify import PANELS, PROFILES, ROOT, read, require


@torch.no_grad()
def run(bcir, results):
    sys.path[:0] = [str(bcir), str(bcir / "training/tools")]
    from bcir.hosted.training.stages import _module_digest
    from slm import transfer as t

    torch.set_num_threads(1)
    reader = ROOT.parent / "bcir-offline-rag-slm67/reader.json"
    pin = read(results / "summary.json")["weights"]
    model = t.load_reader(reader, pin)
    details = []
    accepted = {
        arm: Counter() for arm in ("exact", "reversed", "shuffled", "wrong_relation")
    }

    def score(x):
        return model(torch.tensor([[x]])).softmax(-1)[0, 1].item()

    for language in PANELS:
        records = read(results / PROFILES[0] / "transfer" / f"{language}-cases.json")
        for r in records:
            arm = r["arm"]
            if arm not in accepted:
                continue
            question = tuple(map(t.rag.key, r["query"]))
            j = r["case"]
            fields = t._fields(language, j)
            subject, relation = map(t.rag.key, (fields[0], fields[2]))
            require(question == (subject, relation), "unexpected fixture key")
            other = t.rag.key(t._fields(language, j ^ 1)[0])
            candidate = {
                "exact": question,
                "reversed": question[::-1],
                "shuffled": (other, relation),
                "wrong_relation": (subject, t.rag.key(fields[3])),
            }[arm]
            a, b, c, d = x = t.features(question, candidate)
            scores = {
                "observed": score(x),
                "zero_subject_relation": score([a, 0.0, c, d]),
                "zero_relation_subject": score([a, b, 0.0, d]),
                "zero_both": score([a, 0.0, 0.0, d]),
            }
            require([scores["observed"]] == r["scores"], "reader score drift")
            for key, value in scores.items():
                accepted[arm][key] += int(value >= 0.5)
            if (scores["observed"] >= 0.5) != (arm == "exact") or any(
                (v >= 0.5) != (scores["observed"] >= 0.5) for v in scores.values()
            ):
                details.append(
                    {
                        "panel": language,
                        "arm": arm,
                        "case": j,
                        "epoch": r["epoch"],
                        "query": question,
                        "features": x,
                        "scores": scores,
                    }
                )
    require(_module_digest(model) == pin, "changed weights")
    return {
        "threshold": 0.5,
        "weights": pin,
        "profile": PROFILES[0],
        "rows_per_arm": len(PANELS) * 32,
        "acceptances": accepted,
        "misses_or_changed_decisions": details,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bcir", type=Path, required=True)
    parser.add_argument("--results", type=Path, default=ROOT / "results")
    parser.add_argument(
        "--output",
        type=Path,
        help="fresh JSON path, otherwise verify the archived result",
    )
    args = parser.parse_args()
    data = run(args.bcir.resolve(), args.results)
    encoded = json.dumps(data, sort_keys=True, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        with args.output.open("x", encoding="utf-8", newline="\n") as f:
            f.write(encoded)
    else:
        require(
            encoded.encode() == (ROOT / "reader-diagnostic.json").read_bytes(),
            "diagnostic drift",
        )
    print(json.dumps(data["acceptances"], sort_keys=True))
