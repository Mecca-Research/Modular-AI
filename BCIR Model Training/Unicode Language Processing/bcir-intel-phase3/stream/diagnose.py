"""Sample the unexpected #877 preparation cost on Linux, after measure.py."""

import json
import signal
import sys
from collections import Counter
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import measure


def sample(lib, case, profile, stream):
    from bcir.frontends.models.decode import DecoderSpec
    from bcir.hosted.models import native
    from bcir.kbcir import static_memory

    shape = case["shape"]
    batch, length, _, workers = shape
    model = DecoderSpec(**case["spec"])
    hybrid = native.Hybrid(**dict(case["hybrid"], mixers=tuple(case["hybrid"]["mixers"])))
    optimizer = native.NativeAdamW(**case["optimizer"])
    epoch = stream.Epoch(
        **dict(case["epoch"], resources=tuple(map(tuple, case["epoch"]["resources"])))
    )
    paths = Counter()

    def capture(_, frame):
        path = []
        while frame:
            code = frame.f_code
            path.append(f"{Path(code.co_filename).name}:{code.co_name}:{frame.f_lineno}")
            if code is measure.setup.__code__:
                break
            frame = frame.f_back
        paths[" > ".join(reversed(path))] += 1

    exact = static_memory.exact_layout
    calls = []

    def observe(items, budget):
        start = measure.clock()
        layout = exact(items, budget)
        calls.append((tuple(items), budget, layout, measure.clock() - start))
        return layout

    with ExitStack() as stack, patch.object(static_memory, "exact_layout", observe):
        old = signal.signal(signal.SIGPROF, capture)
        try:
            signal.setitimer(signal.ITIMER_PROF, 0.005, 0.005)
            _, detail = measure.setup(
                stack, lib, model, batch, length, workers, hybrid, profile, epoch, optimizer, stream
            )
        finally:
            signal.setitimer(signal.ITIMER_PROF, 0)
            signal.signal(signal.SIGPROF, old)
    expected = case["setup"]["pack"]
    for key in ("pack_sha256", "plan_sha256", "words_sha256", "artifact"):
        if detail[key] != expected[key]:
            raise ValueError("diagnostic diverged from measured program")

    def describe(layout, work, elapsed):
        return dict(
            budget=work,
            elapsed_ns=elapsed,
            expanded=layout.expansions,
            extent=layout.extent,
            bound=layout.lower_bound,
            reason=layout.stop_reason,
            offsets=sha256(json.dumps(sorted(layout.offsets.items())).encode()).hexdigest(),
        )

    parts = []
    for items, budget, layout, elapsed in calls:
        part = dict(items=len(items), result=describe(layout, budget, elapsed), probes=[])
        if layout.expansions:
            for work in (1, 64, 2048):
                start = measure.clock()
                candidate = exact(items, work)
                part["probes"].append(describe(candidate, work, measure.clock() - start))
        parts.append(part)
    if not parts or len(parts) % 2:
        raise ValueError("expected both sizing and program construction")
    n = len(parts) // 2
    return dict(
        shape=shape,
        setup=detail,
        samples=sum(paths.values()),
        paths=paths,
        sizing=parts[:n],
        placement=parts[n:],
    )


def main():
    checkout = Path(sys.argv[1]).resolve()
    lib = Path(sys.argv[2]).resolve() / "877" / "bcir_decoder_pack.so"
    report = json.loads((HERE / "877.json").read_bytes())
    if sha256(lib.read_bytes()).hexdigest() != report["library_sha256"]:
        raise ValueError("repeat measure.py to generate the library")
    sys.path[:0] = [str(checkout), str(measure.ROOT), str(measure.P2)]
    from bcir.hosted.models import native
    from database.tools.intel_driver.phase3 import stream
    import ham_bench as prior
    import ham_check

    if (
        native._ROOT != checkout
        or prior.checked("git", "rev-parse", "HEAD", cwd=checkout) != prior.MERGE
        or prior.checked("git", "status", "--porcelain", "--", "bcir", "runtime", cwd=checkout)
    ):
        raise ValueError("expected clean #877 merge")
    profile = ham_check.profile()
    if profile.topology != stream.ham.probe():
        raise ValueError("different host")
    rows = [sample(lib, report["cases"][index], profile, stream) for index in (0, -1)]
    measure.save(
        HERE / "diagnostic.json",
        dict(library_sha256=report["library_sha256"], period_us=5000, cases=rows),
    )
    for row in rows:
        print(row["shape"], row["samples"], row["paths"].most_common(1))


if __name__ == "__main__":
    main()
