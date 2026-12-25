"""Per-arm training speed alone on 4 threads: R rounds, arms in rotating order, STEPS steps each (first 20 not timed)."""
import json, sys, time
sys.path.insert(0, "/home/claude/binary-correspondence-intermediate-representation")
sys.path.insert(0, "/home/claude/binary-correspondence-intermediate-representation/tools/models/bakeoff_r1")
import r1_run as R
from bcir.hosted.models.mixer_ext import BakeoffStream, NativeMixerExt, OptimizerConfig, PrecisionPolicy
lib, data, rows_dir, out = sys.argv[1:5]
arms = ["B0", "A2", "B1", "B1uc"]
STEPS, ROUNDS = 220, 3
pol = PrecisionPolicy(**{**PrecisionPolicy.amx().__dict__, "fp64_guard_mode": "off"})
st = BakeoffStream(f"{data}/train_nowiki.bin", f"{data}/order_s101.u32", time=R.T)
tk, tg = st.buffers(0, STEPS, R.BATCH)
res = {a: [] for a in arms}
b1 = {a: [] for a in arms}
for r in range(ROUNDS):
    for a in arms[r % len(arms):] + arms[: r % len(arms)]:
        ff, _, _ = R.matched_ff(lib, a)
        with NativeMixerExt(lib, R.make_spec(a, ff, batch=R.BATCH, time_=R.T, seed=101, threads=4), pol) as m:
            if "rows" in R.ARMS[a]:
                m.set_input_features(open(f"{rows_dir}/{R.ARMS[a]['rows']}", "rb").read())
            ev = m.train_steps(tk, tg, steps=STEPS, opt=OptimizerConfig(lr=1e-3, weight_decay=0.1, grad_clip=1.0))
            ms = sum(e["step_ms"] for e in ev[20:])
            res[a].append(round((STEPS - 20) * R.BATCH * R.T / (ms / 1000), 1))
        with NativeMixerExt(lib, R.make_spec(a, ff, batch=1, time_=R.T, seed=101, threads=4), pol) as m1:
            if "rows" in R.ARMS[a]:
                m1.set_input_features(open(f"{rows_dir}/{R.ARMS[a]['rows']}", "rb").read())
            t1, g1 = tk[: R.T], tg[: R.T]
            m1.evaluate(t1, g1, n_batches=1)
            t0 = time.perf_counter()
            for _ in range(20):
                m1.evaluate(t1, g1, n_batches=1)
            b1[a].append(round(20 * R.T / (time.perf_counter() - t0), 1))
        print(a, res[a][-1], b1[a][-1], flush=True)
summ = {a: {"rounds": v, "median_tok_s": sorted(v)[len(v) // 2],
            "b1_forward_T512_rounds": b1[a], "b1_forward_tok_s": sorted(b1[a])[len(b1[a]) // 2]} for a, v in res.items()}
json.dump(summ, open(out, "w"), indent=1)
print(json.dumps(summ, indent=1))
