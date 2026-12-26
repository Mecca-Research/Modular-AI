#!/usr/bin/env python3
"""Speed + parameter + decode-state probe for key-value configurations (random tokens, AMX, guard off, 4 threads).
Usage: kv_probe.py LIB NAME 'JSON spec overrides' [steps]"""
import json, random, sys, time, os
sys.path.insert(0, os.environ["BCIR_ROOT"])
from bcir.hosted.models.mixer_ext import MixerExtSpec, NativeMixerExt, OptimizerConfig, PrecisionPolicy
lib, name, ov = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
steps = int(sys.argv[4]) if len(sys.argv) > 4 else 6
base = dict(vocab=512, width=128, heads=4, kvheads=2, layers=4, ff=384, batch=16, time=256, seed=101, threads=4)
base.update(ov)
L = base["layers"]
mix = tuple(base.pop("mix", ["gqa"]*L)); rope = tuple(base.pop("rope", [True]*L))
pol = PrecisionPolicy(**{**PrecisionPolicy.amx().__dict__, "fp64_guard_mode": "off"})
spec = MixerExtSpec(layer_mixers=mix, layer_use_rope=rope, **base)
stride = spec.batch*spec.time
rng = random.Random(1); tok = [rng.randrange(spec.vocab) for _ in range((steps+2)*stride)]; tgt = tok[1:]+[0]
opt = OptimizerConfig(lr=5e-4, weight_decay=0.02, grad_clip=1.0)
with NativeMixerExt(lib, spec, pol) as m:
    n = m.n_params
    st = None
    for meth in ("infer_rec_state_bytes", "decode_state_bytes", "kv_bytes_per_token"):
        if hasattr(m, meth):
            try: st = (meth, getattr(m, meth)() if callable(getattr(m, meth)) else getattr(m, meth))
            except Exception as e: st = (meth, str(e))
            break
    m.train_steps(tok[:2*stride], tgt[:2*stride], steps=2, opt=opt)
    ev = m.train_steps(tok[2*stride:], tgt[2*stride:], steps=steps, opt=opt)
ms = sorted(e["step_ms"] for e in ev); med = ms[len(ms)//2]
print(json.dumps(dict(name=name, non_embed=n-2*spec.vocab*spec.width, tok_s=round(stride/(med/1000)), state=st, mix=mix)))
