"""Longitudinal source revision test. No gradient update may observe these facts."""

import argparse
import collections
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns as clock

import study as s
from bridge import c, encode, parse
from experiment import fit, predict, train


def world(group, stage):
    original = group["same"]
    if stage == 3:
        return group["swapped"]["docs"]
    if stage == 1:
        return original["docs"]
    # Change only the other resident, using a fresh token outside both facts.
    extra = group["absent"]["subject"]
    return [
        (
            who,
            sentence
            if who == original["subject"]
            else sentence.replace(parse(sentence)[2], extra),
        )
        for who, sentence in original["docs"]
    ]


def measure(split, folder, out):
    fit.configure()
    c.init_paths()
    s.verify()
    from db import sources
    from slm.grounding import check_fact, release
    from unicode import offline_rag as rag
    from unicode.rag_checks import ingest, reader

    groups = collections.defaultdict(lambda: collections.defaultdict(dict))
    for row in s.new_split(split, folder):
        groups[row["profile"]][row["family"]][row["kind"]] = row
    meta = c.read(s.FITS / "fits.json")
    c.require(meta["freeze"] == s.sha(s.LOCK), "fit provenance")
    states = {
        seed: meta["fits"][f"balanced-{seed}"]["checkpoints"]["640"] for seed in c.SEEDS
    }
    models = {
        seed: train.checkpoint(s.FITS, seed, state) for seed, state in states.items()
    }
    results = {}
    for profile in c.SCRIPTS:
        start = clock()
        generation = c.verify_lock()["bindings"][profile]["generation"]
        families = list(groups[profile].values())
        metrics = collections.Counter()
        for offset in range(0, len(families), 8):
            batch = families[offset : offset + 8]
            questions = [group["same"] for group in batch]
            with TemporaryDirectory() as tmp:
                current = [1]
                previous = None
                prior_raw = b""
                first = {}
                answers = []
                for stage, label in enumerate(
                    ("initial", "retained", "corrected", "revoked"), 1
                ):
                    reg = sources.Registry(Path(tmp))
                    current[0] = stage
                    if stage < 4:
                        raw = "".join(
                            f"{who}\thome\t{sentence}\n"
                            for g in batch
                            for who, sentence in world(g, stage)
                        ).encode()
                        pub = ingest(
                            reg,
                            (rag.Capture("file", "story", raw),),
                            stage,
                            generation,
                            first=stage == 1,
                        )
                    else:
                        reg.apply(
                            [
                                {
                                    "op": "revoke",
                                    "source": "file",
                                    "org": "team",
                                    "at": stage,
                                }
                            ],
                            base=reg.current(),
                        )
                    engine = reader(reg, pub, lambda now=current: now[0])
                    if previous is not None:
                        # A revision change invalidates the old byte proof even
                        # when the queried resident has not moved.
                        for q, old in zip(questions, answers, strict=True):
                            denied = check_fact(
                                previous,
                                old,
                                prior_raw,
                                parse,
                                subject=q["subject"],
                                relation="home",
                                target=q["place"],
                            )
                            c.require(denied == 2, "superseded evidence survived")
                            metrics["old_proofs_refused"] += 1
                    answers = [
                        engine.ask(q["subject"], "home", mode="hybrid", k=3)
                        for q in questions
                    ]
                    inputs = [
                        encode(q, [a.value] if a.value else [])
                        for q, a in zip(questions, answers, strict=True)
                    ]
                    proposals = {
                        seed: predict(m, inputs)[0] for seed, m in models.items()
                    }
                    permissions = []
                    truth = (1, 1, 0, 2)[stage - 1]
                    for i, (q, answer) in enumerate(
                        zip(questions, answers, strict=True)
                    ):
                        allowed = check_fact(
                            engine,
                            answer,
                            raw,
                            parse,
                            subject=q["subject"],
                            relation="home",
                            target=q["place"],
                        )
                        permissions.append(allowed)
                        metrics[label + "_source"] += int(allowed == truth)
                        if stage == 4:
                            c.require(answer.value is None, "revoked source visible")
                        for seed, pred in proposals.items():
                            p = release(pred[i][0], allowed)
                            metrics[f"{label}_{seed}"] += int(p == truth)
                            metrics[f"abstained_{label}_{seed}"] += int(p == 2)
                            if stage == 2:
                                metrics[f"forgotten_{seed}"] += int(
                                    first[seed][i] == 1 and p != 1
                                )
                    if stage == 1:
                        first = {
                            seed: [
                                release(v[0], check)
                                for v, check in zip(values, permissions, strict=True)
                            ]
                            for seed, values in proposals.items()
                        }
                    previous, prior_raw = engine, raw
        results[profile] = dict(n=len(families), elapsed_ns=clock() - start, **metrics)
        print(profile, len(families), metrics["old_proofs_refused"])
    for seed, m in models.items():
        c.require(fit.state_digest(m) == states[seed]["state"], "weights changed")
    c.save(
        out,
        {
            "split": split,
            "profiles": results,
            "freeze": s.sha(s.LOCK),
            "fits": s.sha(s.FITS / "fits.json"),
        },
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--sealed", type=Path)
    a = p.parse_args()
    measure(
        "test" if a.sealed else "dev", a.sealed / "binding" if a.sealed else None, a.out
    )
