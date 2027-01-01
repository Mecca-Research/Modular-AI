"""Longer matched WG11 runs. No writes to the original training archive."""

import argparse
import ctypes
import hashlib
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PRIOR = ROOT.parent / "bcir-intel-phase1"
sys.path.insert(0, str(PRIOR))
sys.path.insert(0, str(Path.cwd()))
import training as prev

from intel_driver import placement


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def observer(work):
    from bcir.toolchain import unit_options

    target = work / "observe.so"
    subprocess.run(
        [
            "gcc",
            "-std=gnu11",
            "-fPIC",
            "-shared",
            "-fvisibility=hidden",
            "-ffunction-sections",
            "-fdata-sections",
            "-Wl,--gc-sections,-z,defs",
            "-I",
            str(prev.V3),
            "-I",
            "runtime/c",
            *unit_options(["bcir_asm_avx2.c"], "gcc"),
            "-march=haswell",
            str(ROOT / "observe.c"),
            "-lm",
            "-o",
            target,
        ],
        check=True,
    )
    lib = ctypes.CDLL(str(target.resolve()))
    lib.phase2_gradient.argtypes = [ctypes.c_void_p]
    lib.phase2_wedge_input.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    lib.phase2_gradient.restype = lib.phase2_wedge_input.restype = ctypes.POINTER(ctypes.c_float)
    return lib


def fields(model, vector):
    return {
        t["name"]: vector[t["offset"] : t["offset"] + t["rows"] * t["cols"]].reshape(
            t["rows"], t["cols"]
        )
        for t in model.layout()
    }


def weights(state):
    h = hashlib.sha256()
    for k in sorted(state):
        h.update(k.encode())
        h.update(state[k].tobytes())
    return h.hexdigest()


def run(l1, work, seeds, peaks=False, contrast=False):
    import numpy as np
    import stage1_bcir_vs_jax_train as tr

    work.mkdir(parents=True, exist_ok=True)
    out = ROOT / "wg11"
    out.mkdir(exist_ok=True)
    data = prev.verify(l1)
    cfg = prev.read(prev.REF / "WG11_gNorm_t1.json")["config"]
    require(cfg["FF"] == 640 and cfg["feat_dim"] == 0, "wrong configuration")
    ref = prev.read(PRIOR / "training/WG11_gNorm_t1-tuning.json")["choice"]
    host = placement.probe()
    pairs = host.candidates() if host else ()
    require(
        pairs
        and list(pairs[1]) == ref["pair"]
        and ref["host"]["signature"] == host.signature
        and ref["host"]["quota"] == host.quota
        and list(host.allowed) == ref["host"]["allowed"]
        and list(host.flags) == ref["host"]["flags"]
        and list(host.l2) == ref["host"]["l2"],
        "this matched replay needs the registered training topology",
    )
    read = observer(work)
    lib = tr.load_lib(l1 / "libbcir_amix_v3.so")
    lengths = np.fromfile(data / "tok_byte_lens.u8", dtype=np.uint8)
    splits = {
        k: tr.load_u16_shard(data / (k + ".bin"), n, 256, i, stride_eval=True)
        for i, (k, n) in enumerate((("dev", 128), ("test_bcir", 64), ("test_gpt", 128)), 1)
    }
    rates = np.r_[
        tr.cosine_lrs(120, peak_lr=2.5e-3, warmup=20, min_ratio=0.1), np.full(120, 0.00025)
    ]

    def make(seed, mode):
        mixers = [
            ("wedge" if mode == "plain" and m == "wedge_gnorm_t1" else m) for m in cfg["mixers"]
        ]
        spec = tr.make_spec(
            mixers=mixers,
            vocab=4096,
            width=256,
            heads=4,
            kvheads=2,
            ff=640,
            batch=8,
            time=256,
            feat_dim=cfg["feat_dim"],
            feat_gate=cfg["feat_gate"],
            threads=2,
            seed=seed,
            mup_d_base=128,
        )
        return tr.AmixModel(lib, spec)

    def evaluate(model):
        results = {}
        for k, (x, y) in splits.items():
            r = model.eval_dataset(x.reshape(-1, 8, 256), y.reshape(-1, 8, 256), lengths)
            results[k] = {j: round(r[j], 5) for j in ("ce", "acc", "bpb")}
        return results

    def inspect(m):
        buf = np.ctypeslib.as_array(read.phase2_gradient(m.ptr), shape=(m.n_params,))
        grad = fields(m, buf)
        energy = {k: float(np.sum(np.square(v, dtype=np.float64))) for k, v in grad.items()}
        by_layer = {}
        for item in m.layout():
            key = str(item["layer"])
            by_layer[key] = by_layer.get(key, 0.0) + energy[item["name"]]
        wedge = {}
        for layer in (0, 2, 4):
            v = np.ctypeslib.as_array(read.phase2_wedge_input(m.ptr, layer), shape=(8, 256, 256))
            # Separate the first position. The t1 path explicitly zeroes this
            # position after RMS normalization and excludes its adjoint.
            rms = np.sqrt(np.mean(np.square(v, dtype=np.float64), axis=2))
            wedge[str(layer)] = {
                "t0_mean": float(np.mean(rms[:, 0])),
                "later_min": float(np.min(rms[:, 1:])),
                "later_median": float(np.median(rms[:, 1:])),
                "later_max": float(np.max(rms[:, 1:])),
            }
        top = sorted(energy, key=energy.get, reverse=True)[:5]
        return dict(squared_by_layer=by_layer, top5={k: energy[k] for k in top}, wedge_rms=wedge)

    def prefix_contrast(m, tag, x, y, history, losses, gn):
        step = 17
        require(losses == history["loss"][:16] and gn == history["norm"][:16], "restart mismatch")
        duplicate = (x[:, 0] == x[:, 1]).reshape(240, 8)
        events = {
            str(i + 1): row.nonzero()[0].tolist() for i, row in enumerate(duplicate) if row.any()
        }
        before = x[128:136]
        labels = y[128:136]
        variant = before.copy()
        hits = events.get("17", [])
        require(len(hits) <= 1, "multiple simultaneous repeated prefixes")
        i = hits[0] if hits else 0
        seq = before[i]
        variant[i, 0] = next(t for t in seq if t != seq[1]) if hits else seq[1]
        require(np.count_nonzero(variant != before) == 1, "single-token contrast")

        reductions = []

        def probe(batch):
            state = hashlib.sha256(m.weights_view().tobytes()).hexdigest()
            ce = m.loss_backward(batch, labels)
            buf = np.ctypeslib.as_array(read.phase2_gradient(m.ptr), shape=(m.n_params,))
            signal = np.ctypeslib.as_array(read.phase2_wedge_input(m.ptr, 0), shape=(8, 256, 256))
            energy = np.sum(np.square(buf, dtype=np.float64))
            z = fields(m, buf)["L0.wedge_z"]
            import reduction

            reductions.append(
                reduction.measure(read, lib, m, i, z, bool(batch[i, 0] == batch[i, 1]))
            )
            return dict(
                duplicate=bool(batch[i, 0] == batch[i, 1]),
                loss=ce,
                norm=float(np.sqrt(energy)),
                weights=state,
                gradient=hashlib.sha256(buf.tobytes()).hexdigest(),
                wedge_rms=float(np.sqrt(np.mean(np.square(signal[i, 1], dtype=np.float64)))),
                z_share=float(np.sum(np.square(z, dtype=np.float64)) / energy),
            )

        baseline = probe(before)
        changed = probe(variant)
        repeat = probe(before)
        require(
            baseline == repeat
            and changed["weights"] == baseline["weights"]
            and baseline["loss"] == history["loss"][step - 1]
            and np.isclose(baseline["norm"], history["norm"][step - 1], rtol=1e-10, atol=0),
            "contrast state drift",
        )
        require(reductions[0] == reductions[2], "reduction drift")
        results = ROOT / "reduction"
        results.mkdir(exist_ok=True)
        prev.write(results / (tag + ".json"), dict(baseline=reductions[0], changed=reductions[1]))
        dest = ROOT / "prefix"
        dest.mkdir(exist_ok=True)
        prev.write(
            dest / (tag + ".json"),
            dict(
                step=step,
                slot=i,
                events=events,
                source=history["windows"],
                baseline=baseline,
                changed=changed,
                repeat=repeat,
            ),
        )
        print(tag, baseline["norm"], changed["norm"], flush=True)

    with placement._mask(pairs[1]):
        for seed in seeds:
            with make(seed, "norm") as model:
                common = {
                    k: v.copy()
                    for k, v in fields(model, model.weights_view()).items()
                    if not k.endswith(".o_norm")
                }
            expected = weights(common)
            require(sum(v.size for v in common.values()) == 6440448, "incomplete common tensors")
            x, y = tr.load_u16_shard(data / "train.bin", 240 * 8, 256, seed * 1009)
            digest = lambda n, x=x, y=y: hashlib.sha256(
                x[: n * 8].tobytes() + y[: n * 8].tobytes()
            ).hexdigest()
            history = prev.read(PRIOR / f"training/WG11_gNorm_t1-{seed}-driver.json")
            require(digest(120) == history["windows"], "historical samples")
            for mode in ("plain", "norm") if seed == 202 else ("norm", "plain"):
                tag = f"{mode}-{seed}"
                if peaks:
                    # Exploratory matched replay. Observe both variants around
                    # every post-prefix norm above 1000, through the final spike.
                    paired = [prev.read(out / f"{arm}-{seed}.json") for arm in ("norm", "plain")]
                    targets = {
                        i
                        for row in paired
                        for i, v in enumerate(row["norm"], 1)
                        if i > 120 and v > 1000
                    }
                    if not targets:
                        continue
                    watch = {j for i in targets for j in (i - 1, i, i + 1) if j <= len(rates)}
                    original = prev.read(out / (tag + ".json"))
                path = work / (tag + ".amixckpt")
                losses, gn, ns, record = [], [], [], {}
                with make(seed, mode) as m:
                    target = fields(m, m.weights_view())
                    require(
                        set(target) - set(common)
                        == ({f"L{i}.o_norm" for i in (0, 2, 4)} if mode == "norm" else set()),
                        "extra parameters",
                    )
                    for k, v in common.items():
                        require(target[k].shape == v.shape, "layout " + k)
                        np.copyto(target[k], v)
                    require(
                        weights({k: target[k] for k in common}) == expected, "shared initialization"
                    )
                    threads = sorted(
                        sorted(os.sched_getaffinity(int(p.name)))
                        for p in Path("/proc/self/task").iterdir()
                    )
                    require(threads == [[cpu] for cpu in sorted(pairs[1])], "unexpected pool")
                    print(tag, "start", threads, flush=True)
                    for step, lr in enumerate(rates, 1):
                        if contrast and step == 17:
                            prefix_contrast(
                                m, tag, x, y, prev.read(out / (tag + ".json")), losses, gn
                            )
                            break
                        start = time.perf_counter_ns()
                        loss = m.loss_backward(
                            x[(step - 1) * 8 : step * 8], y[(step - 1) * 8 : step * 8]
                        )
                        forward = time.perf_counter_ns() - start
                        if step in watch if peaks else 12 <= step <= 40:
                            record[str(step)] = inspect(m)
                        start = time.perf_counter_ns()
                        norm = m.opt_step(lr, beta1=0.9, beta2=0.95, eps=1e-8, wd=0.02, clip=1.0)
                        ns.append(forward + time.perf_counter_ns() - start)
                        require(np.isfinite(loss) and np.isfinite(norm), "nonfinite run")
                        gn.append(norm)
                        losses.append(loss)
                        if step == 120:
                            prefix = evaluate(m)
                            if mode == "norm":
                                require(
                                    history["eval"] == prefix
                                    and losses == history["loss"]
                                    and gn == history["gradient"],
                                    "normalized prefix drift",
                                )
                            print(tag, "120", prefix["dev"]["bpb"], max(gn), flush=True)
                        if peaks and step == max(watch):
                            break
                    if contrast:
                        continue
                    if peaks:
                        require(
                            losses == original["loss"][:step] and gn == original["norm"][:step],
                            "spike replay drift",
                        )
                        diag = ROOT / "posthoc"
                        diag.mkdir(exist_ok=True)
                        prev.write(
                            diag / (tag + ".json"),
                            dict(
                                steps=step,
                                events=sorted(targets),
                                source=prev.sha(out / (tag + ".json")),
                                diagnostics=record,
                            ),
                        )
                        continue
                    final = evaluate(m)
                    m.save_checkpoint(path)
                with make(seed, mode) as check:
                    check.load_checkpoint(path)
                    require(evaluate(check) == final, "reload drift")
                prev.write(
                    out / (tag + ".json"),
                    dict(
                        arch=mode,
                        seed=seed,
                        common=expected,
                        windows=digest(240),
                        prefix_windows=digest(120),
                        threads=threads,
                        loss=losses,
                        norm=gn,
                        ns=ns,
                        diagnostics=record,
                        step120=prefix,
                        step240=final,
                        bytes=path.stat().st_size,
                        sha256=prev.sha(path),
                        reloaded=True,
                    ),
                )
                print(tag, "240", final, flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("l1", type=Path)
    ap.add_argument("work", type=Path)
    ap.add_argument("seeds", nargs="*", type=int)
    modes = ap.add_mutually_exclusive_group()
    modes.add_argument("--peaks", action="store_true")
    modes.add_argument("--contrast", action="store_true")
    args = ap.parse_args()
    run(args.l1, args.work, args.seeds or prev.SEEDS, args.peaks, args.contrast)
