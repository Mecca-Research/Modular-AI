"""Paired runtime compatibility diagnostic. Supply --base and --peer route-4.so."""

import argparse
import ctypes as ct
import hashlib
import json
from pathlib import Path
from statistics import median
import time

import b0_projection as b


def check(base, peer):
    locked = b.prev.read(b.ROOT / "projections.json")
    if b.prev.sha(base) != locked["binary"]:
        raise ValueError("Phase 2 binary changed")
    routes = {"v3": b.tuning.Projection(base), "v4": b.tuning.Projection(peer)}
    info = {
        "host": locked["host"],
        "binaries": {k: b.prev.sha(v.path) for k, v in routes.items()},
        "groups": {},
    }
    host = b.placement.probe()
    if not host or host.candidates()[1] != (0, 2):
        raise ValueError("placement")
    rng = b.np.random.default_rng(905)
    for name, n in (("qkv", 256), ("ff688", 688), ("ff640", 640), ("ff624", 624)):
        factor, tier = map(int, locked["pool"][name]["confirmed"].split("/"))
        if factor != 4 or not all(tier in r.tiers for r in routes.values()):
            raise ValueError("tier")
        q = name == "qkv"
        x, mats, out = b.inputs(name, rng, n)
        args = [
            2048,
            256,
            *([256, 128, 128] if q else [n]),
            *(a.ctypes.data for a in [x, *mats, *out]),
        ]
        oracle = None
        ns = {v + "-" + s: [] for v in routes for s in ("original", "phase2")}
        for cycle in range(12):
            for key in ("v3", "v4") if cycle % 2 == 0 else ("v4", "v3"):
                lib = routes[key].library
                fn = getattr(lib, "__wrap_" + (b.QKV if q else b.FFN))
                fn.argtypes = (b.PTR, *(b.SIZE,) * (5 if q else 3), *(b.PTR,) * (7 if q else 6))
                fn.restype = None
                lib.phase2_route.argtypes = (ct.c_uint,) * 3
                lib.phase2_route.restype = None
                with b.placement._mask((0, 2)), b.worker(lib) as pool:
                    for j in range(5):
                        for which in (0, tier) if (j + cycle) % 2 == 0 else (tier, 0):
                            for arr in out:
                                arr.fill(b.np.nan)
                            lib.phase2_route(which, which, 0)
                            start = time.perf_counter_ns()
                            fn(pool, *args)
                            delay = time.perf_counter_ns() - start
                            digest = hashlib.sha256(b"".join(a.tobytes() for a in out)).hexdigest()
                            if oracle is None:
                                if not all(b.np.isfinite(a).all() for a in out):
                                    raise ValueError("reference")
                                oracle = digest
                            if digest != oracle:
                                raise ValueError((key, name, which, j, "drift"))
                            if j:
                                ns[key + ("-phase2" if which else "-original")].append(delay)
        info["groups"][name] = dict(
            tier=tier, sha256=oracle, ns=ns, median_ns={k: median(v) for k, v in ns.items()}
        )
        print(name, info["groups"][name]["median_ns"], flush=True)
    return info


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    for k in ("base", "peer", "out"):
        ap.add_argument("--" + k, type=Path, required=True)
    args = ap.parse_args()
    args.out.write_text(json.dumps(check(args.base, args.peer), indent=2) + "\n")
