#!/usr/bin/env python3
"""Speed-only probe for the size ladder: random tokens, AMX policy, guard off, 4 threads.
Usage: speed_probe.py LIB RUNG ARM [steps]   (prints one JSON line)"""
import json, random, sys, time, resource, os
sys.path.insert(0, os.environ["BCIR_ROOT"])
from bcir.hosted.models.mixer_ext import MixerExtSpec, NativeMixerExt, OptimizerConfig, PrecisionPolicy
RUNGS = {  # name: (d, layers, heads, kvheads, ff_b0, batch, time)
  "L0": (128, 4, 4, 2, 384, 16, 256),     # R0 size, vocab overridden below
  "L1": (256, 6, 4, 2, 704, 8, 512),      # R1-lite size
  "L2": (384, 8, 6, 3, 1056, 8, 512),
  "L3": (512, 8, 8, 4, 1408, 8, 512),
  "L4": (768, 10, 12, 6, 2048, 8, 512),
  "L5": (1024, 14, 16, 8, 2816, 8, 512),
  "R1": (256, 6, 4, 2, 704, 16, 256),
  "R2": (384, 8, 6, 3, 1056, 16, 256),
  "R3": (512, 8, 8, 4, 1408, 16, 256),
}
lib, rung, arm = sys.argv[1], sys.argv[2], sys.argv[3]
steps = int(sys.argv[4]) if len(sys.argv) > 4 else 8
d, L, H, KV, ff, B, T = RUNGS[rung]
vocab = 512 if rung in ("L0","R1","R2","R3") else 8192
if arm == "B0": mix = ("gqa",) * L
elif arm == "A2": mix = ("gqa",) * max(2, L // 3)
elif arm == "MH11": mix = tuple("mpk" if i % 2 == 0 else "gqa" for i in range(L))
elif arm == "GH11": mix = tuple("gdn2" if i % 2 == 0 else "gqa" for i in range(L))  # proxy for keyed wedge
else: raise SystemExit("arm?")
def spec(ffv, b=B, t=T):
    return MixerExtSpec(vocab=vocab, width=d, heads=H, kvheads=KV, layers=len(mix), ff=ffv, batch=b, time=t,
                        layer_mixers=mix, layer_use_rope=(True,)*len(mix), seed=101, threads=int(os.environ.get("THR","4")))
pol = PrecisionPolicy(**{**(PrecisionPolicy.amx() if os.environ.get("POL","amx")=="amx" else PrecisionPolicy()).__dict__, "fp64_guard_mode": "off"})
def ne(ffv):
    with NativeMixerExt(lib, spec(ffv, 1, 16), pol) as m: return m.n_params - 2*vocab*d
target = None
with NativeMixerExt(lib, MixerExtSpec(vocab=vocab, width=d, heads=H, kvheads=KV, layers=L, ff=ff, batch=1, time=16,
                    layer_mixers=("gqa",)*L, layer_use_rope=(True,)*L, seed=1, threads=1), pol) as m:
    target = m.n_params - 2*vocab*d
ffa = ff
if arm == "A2":  # widen ff to match B0's non-embedding count
    lo, hi = 64, 16384
    while hi - lo > 16:
        mid = (lo + hi)//32*16
        if ne(mid) < target: lo = mid
        else: hi = mid
    ffa = min((abs(ne(f)-target), f) for f in range(max(16, lo-32), hi+33, 16))[1]
n_ne = ne(ffa)
stride = B*T
rng = random.Random(1)
tok = [rng.randrange(vocab) for _ in range((steps+2)*stride)]
tgt = tok[1:] + [0]
opt = OptimizerConfig(lr=1e-3, weight_decay=0.1, grad_clip=1.0)
with NativeMixerExt(lib, spec(ffa), pol) as m:
    n_all = m.n_params
    m.train_steps(tok[:2*stride], tgt[:2*stride], steps=2, opt=opt)  # warm-up
    t0 = time.perf_counter()
    ev = m.train_steps(tok[2*stride:], tgt[2*stride:], steps=steps, opt=opt)
    wall = time.perf_counter() - t0
ms = sorted(e["step_ms"] for e in ev)
med = ms[len(ms)//2]
print(json.dumps(dict(rung=rung, arm=arm, d=d, layers=len(mix), ff=ffa, non_embed=n_ne, params=n_all,
      batch=B, time=T, steps=steps, step_ms_median=round(med,1), tok_s=round(stride/(med/1000),1),
      wall_tok_s=round(steps*stride/wall,1), maxrss_mib=round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024,1),
      loss_last=round(ev[-1]["loss"],4))))
