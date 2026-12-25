"""Check the fixed input-row hook: zero rows change nothing; rows F match an embedding pre-shifted by F (wd 0)."""
import random, struct, sys
from bcir.hosted.models.mixer_ext import MixerExtSpec, NativeMixerExt, OptimizerConfig, PrecisionPolicy
lib = sys.argv[1]
V, D, B, T = 512, 64, 2, 32
def spec(**k): return MixerExtSpec(vocab=V, width=D, heads=4, kvheads=2, layers=2, ff=128, batch=B, time=T,
    layer_mixers=("gqa","gqa"), layer_use_rope=(True,True), gate_mode="g1_headwise", qk_norm=True, seed=7, threads=1, **k)
rng = random.Random(3)
tok = [rng.randrange(V) for _ in range(3*B*T)]; tgt = [rng.randrange(V) for _ in range(3*B*T)]
F = [rng.uniform(-0.01, 0.01) for _ in range(V*D)]
Fb = struct.pack(f"<{V*D}f", *F)
opt = OptimizerConfig(lr=1e-3, weight_decay=0.0, grad_clip=1.0)
pol = PrecisionPolicy.amx()
def run(setup):
    with NativeMixerExt(lib, spec(), pol) as m:
        setup(m)
        ev = m.train_steps(tok, tgt, steps=3, opt=opt)
        return [e["loss"] for e in ev], m.weights_bytes()
base, wb = run(lambda m: None)
zero, wz = run(lambda m: m.set_input_features(bytes(4*V*D)))
assert base == zero and wb == wz, "zero rows changed training"
feat, wf = run(lambda m: m.set_input_features(Fb))
def shifted(m):
    raw = bytearray(m.weights_bytes()); lay = {t["name"]: t for t in m.tensor_layout()}
    o = lay["embed"]["offset"]
    e = struct.unpack_from(f"<{V*D}f", raw, o*4)
    struct.pack_into(f"<{V*D}f", raw, o*4, *[a+b for a, b in zip(e, F)])
    m.load_weights_bytes(bytes(raw))
shift, ws = run(shifted)
d = max(abs(a-b) for a, b in zip(feat, shift))
assert feat != base, "rows had no effect"
print("zero rows identical; F rows vs shifted embedding max loss diff", d, "losses", feat, shift)
assert d < 1e-5
try:
    with NativeMixerExt(lib, spec(), pol) as m: m.set_input_features(struct.pack("<f", float("nan"))*(V*D))
    raise SystemExit("nan accepted")
except ValueError: print("non-finite rows refused")
