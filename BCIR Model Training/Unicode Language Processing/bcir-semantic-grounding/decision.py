"""Apply the predeclared memory and panel gates to a completed split."""

import argparse
from pathlib import Path

from bridge import c


def decision(runtime, memory):
    split = runtime["split"]
    c.require(
        all(memory[k] == runtime[k] for k in ("split", "fits", "freeze")),
        "wrong memory run",
    )
    c.require(set(memory["profiles"]) == set(c.SCRIPTS), "incomplete memory study")
    failures = []
    for profile, record in memory["profiles"].items():
        n = record["n"]
        c.require(n > 0 and record["old_proofs_refused"] == 3 * n, "stale proof gate")
        for seed in c.SEEDS:
            correct = all(
                record[f"{label}_{seed}"] >= 0.85 * n
                for label in ("initial", "retained", "corrected")
            )
            reliable = (
                record[f"revoked_{seed}"] == n
                and record[f"forgotten_{seed}"] <= 0.02 * n
            )
            if not (correct and reliable and n >= 200):
                failures.append([profile, seed])
    panels = runtime["panel_qualification"]
    return {
        "split": split,
        "panels": panels,
        "memory_failures": failures,
        "qualified_for_broader_controlled_evaluation": split == "test"
        and panels
        and not failures,
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("folder", type=Path)
    folder = ap.parse_args().folder
    result = decision(c.read(folder / "runtime.json"), c.read(folder / "memory.json"))
    c.save(folder / "decision.json", result)
    print(result["split"], result["qualified_for_broader_controlled_evaluation"])
