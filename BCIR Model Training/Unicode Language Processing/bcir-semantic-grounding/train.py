"""Fit six fresh readers using public data only. No sealed path argument."""

import argparse
from pathlib import Path
from time import perf_counter_ns as clock

import torch
from safetensors.torch import load_file, save_file

import study as s
from bridge import CUES, c, encode, support

# isort: split
import fit


def model(seed):
    from slm.semantic_reader import SemanticReader

    torch.manual_seed(seed)
    return SemanticReader(len(CUES), s.PLAN["width"])


def checkpoint(folder, seed, record):
    path = folder / record["name"]
    c.require(s.sha(path) == record["sha256"], "changed checkpoint")
    m = model(seed)
    m.load_state_dict(load_file(path), strict=True)
    c.require(fit.state_digest(m) == record["state"], "state drift")
    return m.eval()


def train(out):
    fit.configure()
    c.init_paths()
    s.verify()
    out.mkdir(parents=True, exist_ok=False)
    begin = clock()
    items = s.lessons()
    feature = [encode(r) for r in items]
    examples = torch.tensor(feature)
    labels = torch.tensor([r["y"] for r in items])
    spans = torch.tensor(
        [support(x, r["y"]) for x, r in zip(feature, items, strict=True)]
    )
    info = {"freeze": s.sha(s.LOCK), "prepare_ns": clock() - begin, "fits": {}}
    for seed in c.SEEDS:
        for order in s.PLAN["schedules"]:
            tag = f"{order}-{seed}"
            batches, ends = s.schedule(items, seed, order)
            sequence = [i for batch in batches for i in batch]
            m = model(seed)
            result = {
                "initial": fit.state_digest(m),
                "parameters": sum(p.numel() for p in m.parameters()),
                "draws": len(sequence),
                "bytes": sum(c.byte_count(items[i]) for i in sequence),
                "exposure": c.sha(c.obj(sorted(sequence))),
                "schedule": c.sha(c.obj(batches)),
                "checkpoints": {},
            }
            opt = torch.optim.AdamW(m.parameters(), lr=s.PLAN["lr"], foreach=False)
            elapsed = 0
            for step, idx in enumerate(batches, 1):
                start = clock()
                opt.zero_grad(set_to_none=True)
                loss = m.loss(examples[idx], labels[idx], spans[idx])
                loss.backward()
                torch.nn.utils.clip_grad_norm_(
                    m.parameters(), s.PLAN["clip"], error_if_nonfinite=True
                )
                opt.step()
                elapsed += clock() - start
                if step in ends or step % 40 == 0:
                    name = f"{tag}-{step}.safetensors"
                    save_file(m.state_dict(), out / name)
                    result["checkpoints"][str(step)] = {
                        "name": name,
                        "sha256": s.sha(out / name),
                        "state": fit.state_digest(m),
                        "elapsed_ns": elapsed,
                    }
            result["ends"] = ends
            info["fits"][tag] = result
            print(tag, ends, elapsed, result["bytes"], fit.state_digest(m))
        for k in ("initial", "parameters", "draws", "bytes", "exposure"):
            a, b = (info["fits"][f"{mode}-{seed}"][k] for mode in s.PLAN["schedules"])
            c.require(a == b, "unmatched " + k)
    info["host"] = fit.host()
    c.save(out / "fits.json", info)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    train(parser.parse_args().out)
