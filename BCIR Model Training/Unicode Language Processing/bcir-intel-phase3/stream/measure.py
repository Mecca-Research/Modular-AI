"""From a BCIR checkout, run python -B measure.py CHECKOUT_877 SCRATCH."""

import argparse
import json
import random
import subprocess
import sys
from array import array
from contextlib import ExitStack, nullcontext
from dataclasses import asdict, replace
from hashlib import sha256
from pathlib import Path
from time import perf_counter_ns as clock

HERE = Path(__file__).resolve().parent
ROOT = Path.cwd()
P2 = HERE.parents[1] / "bcir-intel-phase2"
SHAPES = ((1, 8, 32, 1), (2, 16, 32, 1), (2, 64, 32, 1), (2, 64, 96, 2), (1, 128, 32, 2))
HORIZONS = (1, 4, 16)
ARMS = ("pack", "resident", "window")
REPEATS = 5
BUDGET = 1 << 20


def save(path, data):
    path.write_text(
        json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )


def codec():
    """Exercise standalone schema boundaries. No native training pack is modified."""
    from bcir.abi import streampack_abi as abi
    from bcir.gem.streampack import Generation, LaneSegment, StreamPack, TraceNote
    from bcir.model import Lane

    rows = []
    for version in (1, 2, 3, 4):
        segments = [
            LaneSegment(
                f"read{n}",
                n,
                n,
                Lane.U,
                1,
                "load",
                (n,),
                (),
                channel="host-1" if version == 3 else "host",
            )
            for n in range(64)
        ]
        pack = StreamPack(
            pipeline_depth=2 if version == 2 else 1,
            segments=segments,
            trace_notes=[TraceNote(n) for n in range(64)],
            generations=[Generation(n) for n in range(64)] if version == 4 else [],
        )
        raw = abi.encode(pack)
        if int.from_bytes(raw[4:6], "little") != version or abi.decode(raw) != pack:
            raise ValueError("codec preflight")
        pairs = []
        for _ in range(9):
            start = clock()
            encoded = abi.encode(pack)
            middle = clock()
            decoded = abi.decode(encoded)
            end = clock()
            if raw != encoded or pack != decoded:
                raise ValueError("schema round trip")
            pairs.append((middle - start, end - middle))
        rows.append(
            dict(
                version=version,
                bytes=len(raw),
                sha256=sha256(raw).hexdigest(),
                encode_decode_ns=pairs,
            )
        )
    return rows


def setup(stack, lib, spec, batch, time, workers, hybrid, profile, epoch, optimizer, stream):
    from bcir.hosted.models import native, native_pack

    opts = dict(batch_size=batch, context_length=time, contract="v1", seed=1729, threads=workers)
    extra = {"hybrid": hybrid} if hybrid else {}
    stub = native.NativeDecoder(lib, spec, **opts, transient=(16, 16), **extra)
    try:
        decisions = stub.program_decisions(steps=1)
    finally:
        stub.close()
    tp = native_pack.training_pack(spec, batch, time, **decisions, **extra)
    place = native_pack.place_by_lifetime(tp)
    trainer = native.NativeDecoder(lib, spec, **opts, transient=(place.floats, 0), **extra)
    stack.callback(trainer.close)
    if hybrid:
        trainer.set_groups(trainer.mixer_ext_groups(d_base=spec.d_model // 2))
    before = clock()
    w = stream.Window(trainer, profile, BUDGET, epoch, optimizer)
    elapsed = clock() - before
    p = w._prepared
    detail = dict(
        prepare_ns=elapsed,
        claims=tp.claims,
        phases=len(tp.module.phases),
        pack_bytes=len(p.pack),
        plan_bytes=len(p.plan),
        words_bytes=len(p._program) * 8,
        pack_version=int.from_bytes(p.pack[4:6], "little"),
        plan_version=int.from_bytes(p.plan[4:6], "little"),
        pack_sha256=sha256(p.pack).hexdigest(),
        plan_sha256=sha256(p.plan).hexdigest(),
        words_sha256=sha256(p._program).hexdigest(),
        artifact=p.artifact.workload_digest,
        parameters=trainer.state.plan.parameters,
        memory_bytes=trainer.memory_bytes,
        transient_floats=place.floats,
        groups=getattr(trainer.state, "group_count", 0),
        instance_masks=trainer.instance_families(),
    )
    return w, detail


def invalidations(window, profile, epoch, optimizer, stream):
    """Reject before a new update and time an explicit rebuild on restored state."""
    from database.tools.intel_driver import placement

    rows = {}
    trainer = window._prepared.trainer
    initial = stream._weights(trainer)
    for item in (
        "generation",
        "schema",
        "weights",
        "placement",
        "resources",
        "optimizer",
        "weight_bytes",
        "live_affinity",
    ):
        new, opt = epoch, optimizer
        context = nullcontext()
        if item == "optimizer":
            opt = replace(opt, weight_decay=0.12)
        elif item == "weight_bytes":
            original = trainer.buffers["weights"][0]
            trainer.buffers["weights"][0] = original + 0.25
        elif item == "live_affinity":
            context = placement._mask(profile.topology.host.allowed[:1])
        elif item == "resources":
            new = replace(epoch, resources=((1, 9, 9), (2, 1, 2)))
        else:
            new = replace(epoch, **{item: getattr(epoch, item) + 1})
        try:
            with context:
                before = clock()
                try:
                    window.verify(new, opt)
                except stream.StaleProgram:
                    rejected = clock() - before
                else:
                    raise ValueError("accepted stale " + item)
        finally:
            if item == "weight_bytes":
                trainer.buffers["weights"][0] = original
        if window.valid or stream._weights(trainer) != initial:
            raise ValueError("invalidation changed state")
        before = clock()
        window = stream.Window(trainer, profile, BUDGET, epoch, optimizer)
        rows[item] = dict(reject_ns=rejected, rebuild_ns=clock() - before)
    return rows


def trajectory(branch, shape, lib, profile, stream, prior):
    from bcir.frontends.models.decode import DecoderSpec
    from bcir.hosted.models import native

    batch, time, d, workers = shape
    wide = d == 96
    vocab, heads, kv, layers, ff = (512, 6, 2, 6, 192) if wide else (64, 2, 1, 3, 48)
    spec = DecoderSpec(
        vocab_size=vocab,
        d_model=d,
        n_heads=heads,
        n_layers=layers,
        d_ff=ff,
        rope_base=10000.0,
        activation="silu_gate",
        n_kv_heads=kv,
        tied_embeddings=False,
        rms_norm_eps=1e-5,
    )
    mixers = ("mpk", "wedge", "mpk", "gqa", "mpk", "wedge") if wide else ("mpk", "wedge", "gqa")
    hybrid = native.Hybrid(mixers, states=4, rank=8 if wide else 5, chunk=4) if branch else None
    optimizer = native.NativeAdamW(lr=0.001, weight_decay=0.1)
    epoch = stream.Epoch(2 if wide else 1, 1, 1, 1, ((1, 9, 9), (2, 1, 1)))
    rng = random.Random(817)
    output = dict(
        shape=shape,
        spec=asdict(spec),
        epoch=asdict(epoch),
        setup={},
        hybrid=asdict(hybrid) if hybrid else None,
        optimizer=asdict(optimizer),
        calibration=[],
        evaluation=[],
    )
    with ExitStack() as stack:
        sessions = {}
        for name in ARMS:
            sessions[name], output["setup"][name] = setup(
                stack, lib, spec, batch, time, workers, hybrid, profile, epoch, optimizer, stream
            )
        window = sessions["window"]
        trainer = window._prepared.trainer

        def update(stream_rng, count, price):
            jobs = []
            for _ in range(count):
                seq = array("I", (stream_rng.randrange(vocab) for _ in range(batch * time + 1)))
                jobs.append((seq[:-1], seq[1:]))
            jobs = tuple(jobs)
            order = list(ARMS)
            rng.shuffle(order)
            times, states, event_trace = {}, {}, {}
            for name in order:
                active = sessions[name]._prepared
                start = clock()
                if name == "window":
                    events = window.train(jobs, epoch, optimizer, price)
                else:
                    events = tuple(
                        active.run(x, y, resident=name == "resident", optimizer=optimizer)[0]
                        for x, y in jobs
                    )
                times[name] = clock() - start
                event_trace[name] = sha256(
                    json.dumps(events, allow_nan=False, sort_keys=True).encode()
                ).hexdigest()
                states[name] = prior.state(active.trainer, events[-1]).hex()
            if len(set(states.values())) != 1 or len(set(event_trace.values())) != 1:
                raise ValueError("native execution disagreement")
            return dict(
                order=order,
                ns=times,
                states=states,
                events=event_trace,
                step=events[-1]["step"],
                count=count,
            )

        # Match the exact nine-step prefix of Phase 2 for the two shared shapes.
        for step in range(9):
            if step in (0, 1):
                inputs = random.Random(17 if not step else 29)
            start = clock()
            window.verify(epoch, optimizer)
            stream._weights(trainer)
            verification_ns = clock() - start
            row = update(inputs, 1, None)
            output["calibration"].append(dict(row, verification_ns=verification_ns))
        price = stream.Price(
            window.scope,
            tuple(
                (r["ns"]["pack"], r["ns"]["resident"], r["verification_ns"])
                for r in output["calibration"]
            ),
        )
        output["minimum"] = price.minimum
        if shape in (SHAPES[1], SHAPES[3]):
            archive = json.loads(
                (P2 / ("ham_native_877.json" if branch else "ham_native_main.json")).read_text(
                    encoding="utf-8"
                )
            )
            ref = archive["cases"][int(wide)]
            output["phase2_route"] = ref["route"]
            for row, original in zip(output["calibration"], ref["rows"][:9], strict=True):
                if row["states"]["window"] != original["state_sha256"][ref["route"]]:
                    raise ValueError("Phase 2 prefix divergence")
        inputs = random.Random(41)
        for _ in range(REPEATS):
            horizons = list(HORIZONS)
            rng.shuffle(horizons)
            for n in horizons:
                row = update(inputs, n, price)
                output["evaluation"].append(dict(row, resident=price.use(window.scope, n)))
        if shape == SHAPES[1]:
            output["invalidations"] = invalidations(window, profile, epoch, optimizer, stream)
    print("native", "877" if branch else "main", shape, output["minimum"], flush=True)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hybrid", type=Path)
    parser.add_argument("scratch", type=Path)
    parser.add_argument("--stage", choices=("all", "main", "877", "layout"), default="all")
    args = parser.parse_args()
    work = args.scratch.resolve()
    work.mkdir(parents=True, exist_ok=True)
    if args.stage == "all":
        for stage in ("main", "877", "layout"):
            subprocess.run(
                [sys.executable, "-I", "-B", __file__, args.hybrid, work, "--stage", stage],
                check=True,
            )
        return
    branch = args.stage == "877"
    checkout = args.hybrid.resolve() if branch else ROOT
    sys.path[:0] = [str(checkout), str(ROOT), str(HERE), str(P2)]
    from bcir.hosted.models import native
    from database.tools.intel_driver.phase3 import stream
    import ham_bench as prior
    import ham_check

    if native._ROOT != checkout or hasattr(native, "Hybrid") != branch:
        raise ValueError("incorrect native source")
    if branch and (
        prior.checked("git", "rev-parse", "HEAD", cwd=checkout) != prior.MERGE
        or prior.checked("git", "status", "--porcelain", "--", "bcir", "runtime", cwd=checkout)
    ):
        raise ValueError("expected clean #877 merge")
    profile = ham_check.profile()
    if profile.topology != stream.ham.probe():
        raise ValueError("recalibrate the Phase 2 HAM profile on this hardware first")
    if args.stage == "layout":
        import heads

        result = heads.measure(profile, work, stream)
        result["codec"] = codec()
    else:
        lib = native.NativeDecoder.build(work / args.stage, cc="gcc", pack=True)
        result = dict(
            source=prior.MERGE if branch else "main",
            library_sha256=sha256(lib.read_bytes()).hexdigest(),
            cases=[trajectory(branch, shape, lib, profile, stream, prior) for shape in SHAPES],
        )
    result["topology"] = asdict(profile.topology)
    result["gcc"] = prior.checked("gcc", "--version").splitlines()[0]
    save(HERE / f"{args.stage}.json", result)


if __name__ == "__main__":
    main()
