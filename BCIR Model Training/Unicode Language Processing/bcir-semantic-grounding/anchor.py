"""Secondary, development-motivated number supervision. Preserve the original fits."""

import argparse
from pathlib import Path
from time import perf_counter_ns as clock

import torch
from safetensors.torch import save_file

import experiment
import memory
import study as s
import summarize
import train
from bridge import ROOT, c, encode, support
from decision import decision

BASE = ROOT / "anchored"


def fit_anchored():
    """Retain the exact training stream and isolate one additional loss term."""
    train.fit.configure()
    c.init_paths()
    s.verify()
    items = s.lessons()
    start = clock()
    x = [encode(r) for r in items]
    features = torch.tensor(x)
    labels = torch.tensor([r["y"] for r in items])
    spans = torch.tensor([support(v, r["y"]) for v, r in zip(x, items, strict=True)])
    original = c.read(ROOT / "fits/fits.json")["fits"]
    out = BASE / "fits"
    out.mkdir(parents=True, exist_ok=False)
    info = {
        "freeze": s.sha(s.LOCK),
        "extension": s.sha(BASE / "registration.json"),
        "prepare_ns": clock() - start,
        "fits": {},
    }
    for seed in c.SEEDS:
        for order in s.PLAN["schedules"]:
            tag = f"{order}-{seed}"
            control = original[tag]
            batches, ends = s.schedule(items, seed, order)
            seq = [i for batch in batches for i in batch]
            m = train.model(seed)
            rec = {
                "initial": train.fit.state_digest(m),
                "parameters": sum(p.numel() for p in m.parameters()),
                "draws": len(seq),
                "bytes": sum(c.byte_count(items[i]) for i in seq),
                "exposure": c.sha(c.obj(sorted(seq))),
                "schedule": c.sha(c.obj(batches)),
                "ends": ends,
            }
            c.require(all(v == control[k] for k, v in rec.items()), "unmatched fit")
            rec["checkpoints"] = {}
            opt = torch.optim.AdamW(m.parameters(), lr=s.PLAN["lr"], foreach=False)
            elapsed = 0
            for step, idx in enumerate(batches, 1):
                start = clock()
                opt.zero_grad(set_to_none=True)
                batch, y = features[idx], labels[idx]
                shared = m.loss(batch, y, spans[idx])
                # All quantity questions in this grammar have positive polarity.
                # The existing judgment label also supervises local compatibility.
                number = batch[:, 0] == 0
                logit = (m.number(batch[:, 2]) * m.request(batch[:, 1])).sum(1)
                local = torch.nn.functional.binary_cross_entropy_with_logits(
                    logit, y.clamp_max(1).float(), reduction="none"
                )
                loss = shared + (local * number).mean()
                loss.backward()
                torch.nn.utils.clip_grad_norm_(
                    m.parameters(), s.PLAN["clip"], error_if_nonfinite=True
                )
                opt.step()
                elapsed += clock() - start
                if step in ends or step % 40 == 0:
                    name = f"{tag}-{step}.safetensors"
                    save_file(m.state_dict(), out / name)
                    rec["checkpoints"][str(step)] = {
                        "name": name,
                        "sha256": s.sha(out / name),
                        "state": train.fit.state_digest(m),
                        "elapsed_ns": elapsed,
                    }
            info["fits"][tag] = rec
            print(tag, ends, train.fit.state_digest(m))
    info["host"] = train.fit.host()
    c.save(out / "fits.json", info)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["train", "dev", "test", "rescore", "memory"])
    ap.add_argument("--catalog", type=Path)
    ap.add_argument("--trace", type=Path)
    ap.add_argument("--sealed", type=Path)
    a = ap.parse_args()
    lock = c.read(BASE / "registration.json")
    for name, digest in lock["files"].items():
        c.require(s.sha(ROOT / name) == digest, "extension drift")
    if a.action == "train":
        c.require(
            not a.sealed and not a.trace and not a.catalog, "train takes no inputs"
        )
        fit_anchored()
        return
    # This CLI owns one process. Use the same frozen inference and scoring
    # modules, changing only their checkpoint directory.
    s.FITS = BASE / "fits"
    c.require(
        c.read(s.FITS / "fits.json")["extension"] == s.sha(BASE / "registration.json"),
        "wrong fits",
    )
    split = "test" if a.sealed else "dev"
    dest = BASE / split
    if a.action in ("dev", "test"):
        c.require(a.action == split, "incorrect split")
        experiment.inference(a.catalog, a.trace, a.sealed)
    if a.action != "memory":
        c.init_paths()
        summarize.summaries(experiment.items_for(split, a.sealed), a.trace, dest)
    # Run the registry check in a fresh process for deterministic Torch setup.
    else:
        memory.measure(
            split, a.sealed / "binding" if a.sealed else None, dest / "memory.json"
        )
        c.save(
            dest / "decision.json",
            decision(c.read(dest / "runtime.json"), c.read(dest / "memory.json")),
        )


if __name__ == "__main__":
    main()
