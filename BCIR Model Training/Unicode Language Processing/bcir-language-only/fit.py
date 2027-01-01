"""Fit B to E from scratch on the open lessons. There is no test input argument."""

import argparse
import os
import platform
import random
from pathlib import Path
from time import perf_counter_ns as clock

import course as c
import torch
from safetensors.torch import load_file, save_file


def configure():
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    torch.use_deterministic_algorithms(True)


def host():
    try:
        import resource

        peak = (
            resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            if platform.system() == "Linux"
            else None
        )
    except ImportError:
        peak = None
    return {
        "os": platform.platform(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "torch": str(torch.__version__),
        "threads": torch.get_num_threads(),
        "interop": torch.get_num_interop_threads(),
        "max_rss_kib_linux": peak,
        "mkl_cbwr": os.environ.get("MKL_CBWR"),
        "clock": "perf_counter_ns",
        "backend": "cpu FP32",
    }


def state_digest(model):
    parts = []
    for k, v in sorted(model.state_dict().items()):
        parts.extend((k.encode(), v.cpu().numpy().tobytes()))
    return c.sha(b"".join(parts))


def model_for(seed):
    from slm.lesson_reader import Reader

    torch.manual_seed(seed)
    return Reader()


def restore(path, seed):
    m = model_for(seed)
    m.load_state_dict(load_file(path), strict=True)
    return m.eval()


class Data:
    def __init__(self, items, rows):
        from slm.lesson_reader import Encoding

        encoding = Encoding(rows)
        self.words = []
        self.causal = []
        self.labels = torch.tensor([r["y"] for r in items], dtype=torch.long)
        for r in items:
            self.words.append(encoding.pair(r["c"], r["q"]))
            self.causal.append(
                torch.tensor(list(encoding.causal(r["c"], r["q"])), dtype=torch.long)
            )
        encoding.clear()
        self.length = torch.tensor([len(x) for x in self.words])

    def batch(self, ids):
        x = torch.nn.utils.rnn.pad_sequence(
            [self.words[i] for i in ids], batch_first=True
        )
        return x, torch.arange(x.shape[1])[None, :] < self.length[ids, None]


def train_one(result, seed, arm, items, data, schedule):
    from torch.nn.functional import cross_entropy
    from torch.nn.utils import clip_grad_norm_

    tag = f"{arm}-{seed}"
    m = model_for(seed).train()
    optimizer = torch.optim.AdamW(
        m.parameters(), lr=c.PLAN["learning_rate"], foreach=False
    )
    init = state_digest(m)
    rng = random.Random(751 + seed)
    accumulated = exposure = updates = 0
    intervals = []
    for stage, step, ids in schedule:
        start = clock()
        optimizer.zero_grad(set_to_none=True)
        logits = m(*data.batch(ids))
        # Eight causal positions per item, sampled with replacement.
        triples = torch.cat(
            [data.causal[i][rng.choices(range(len(data.causal[i])), k=8)] for i in ids]
        )
        predicted = m.predict_byte(triples[:, 0], triples[:, 1])
        loss = cross_entropy(logits, data.labels[ids]) + c.PLAN[
            "byte_weight"
        ] * cross_entropy(predicted, triples[:, 2])
        loss.backward()
        clip_grad_norm_(m.parameters(), c.PLAN["clip"], error_if_nonfinite=True)
        optimizer.step()
        accumulated += clock() - start
        updates += 1
        exposure += sum(len(data.causal[i]) for i in ids)
        if step % c.STRIDE == 0:
            checkpoint = result / f"{tag}-{updates}.safetensors"
            save_file(m.state_dict(), checkpoint)
            intervals.append(
                {
                    "step": updates,
                    "stage": stage,
                    "ns": accumulated,
                    "bytes": exposure,
                    "state": state_digest(m),
                    "file": c.sha(checkpoint.read_bytes()),
                }
            )
    c.require(
        exposure == sum(c.byte_count(items[i]) for _, _, ids in schedule for i in ids),
        "token count",
    )
    return {
        "seed": seed,
        "arm": arm,
        "initial": init,
        "parameters": sum(p.numel() for p in m.parameters()),
        "checkpoints": intervals,
        "final": intervals[-1],
        "auxiliary_positions": updates * c.BATCH * 8,
        "schedule": c.sha(c.obj(schedule)),
    }


def train(catalog, output):
    configure()
    _, rows = c.catalog(catalog)
    output.mkdir(parents=True, exist_ok=False)
    items = c.read_split("train")
    chars = c.read_split("characters")
    c.require(
        all(
            c.byte_count(a) == c.byte_count(b)
            for a, b in zip(items, chars, strict=True)
        ),
        "B budget",
    )
    fits = {}
    # The sampler sees only stage membership. It is identical across conditions.
    schedules = {s: list(c.batches(s, items)) for s in c.SEEDS}
    for arm in c.TRAIN:
        source = chars if arm == "B" else items
        features = None if arm == "C" else c.permuted(rows) if arm == "E" else rows
        start = clock()
        data = Data(source, features)
        prep = clock() - start
        for seed in c.SEEDS:
            fit = train_one(output, seed, arm, source, data, schedules[seed])
            fit["shared_feature_setup_ns"] = prep
            fits[f"{arm}-{seed}"] = fit
            print(
                arm,
                seed,
                fit["final"]["bytes"],
                "bytes",
                round(fit["final"]["ns"] / 1e9, 2),
                "s",
                flush=True,
            )
        del data
    for seed in c.SEEDS:
        group = [fits[f"{arm}-{seed}"] for arm in c.TRAIN]
        budget = min(x["final"]["ns"] for x in group)
        c.require(
            len({(x["schedule"], x["initial"], x["final"]["bytes"]) for x in group})
            == 1,
            "paired seed",
        )
        for fit in group:
            fit["common_ns"] = budget
            fit["equal_time"] = max(
                (r for r in fit["checkpoints"] if r["ns"] <= budget),
                key=lambda r: r["step"],
            )
    c.save(
        output / "fits.json",
        {
            "host": host(),
            "fits": fits,
            "freeze": c.sha((c.ROOT / "freeze.json").read_bytes()),
        },
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("catalog", type=Path)
    p.add_argument("output", type=Path)
    a = p.parse_args()
    train(a.catalog, a.output)
