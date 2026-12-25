import json
# measured probe tok/s on this host (2026-12-24 session), AMX policy, 4 threads
sp = {}
for f in ["probe1.jsonl","probe2.jsonl","probe4.jsonl"]:
    for l in open(f):
        r = json.loads(l); sp[(r["rung"], r["arm"])] = r["tok_s"]
sp[("L1","B0")]=15464.0; sp[("L1","A2")]=17700.4; sp[("L1","MH11")]=12422.5
def s(rung, arm):
    if arm == "WG11": return sp[(rung,"B0")]          # estimate: wedge layer ~10% of a GQA layer's FLOPs
    if arm == "KW11": return sp[(rung,"GH11")]        # Keyed-Wedge = GDN-2 + one antisymmetric term
    return sp[(rung, arm)]
F = 1.35  # planning factor: slower hosts seen in real runs (12.5k vs 15.5k) + dev/test evals
plan = {
 # rung: (tokens, arms, seeds, lr points on seed 101 for arms that need a sweep, arms with existing results)
 "R1": (20e6,  ["B0","A2","MH11","WG11","KW11"], 3, 3, []),
 "R2": (60e6,  ["B0","A2","MH11","WG11"], 3, 2, []),
 "R3": (100e6, ["B0","MH11","WG11"], 3, 2, []),
 "L1": (20e6,  ["B0","A2","MH11","WG11"], 3, 3, ["B0","A2"]),
 "L2": (60e6,  ["B0","A2","MH11","WG11"], 3, 2, []),
 "L3": (100e6, ["B0","A2","MH11","WG11"], 3, 2, []),
 "L4": (300e6, ["B0","MH11","WG11"], 1, 1, []),
}
tot = 0; out = {}
for rung,(tok,arms,seeds,lrs,have) in plan.items():
    rows = []; rh = 0
    for a in arms:
        h1 = tok / s(rung,a) / 3600 * F
        runs = 0 if a in have else (lrs + seeds - 1)   # sweep on seed 101, then the other seeds at the best LR
        if a == "B0" and a in have: runs = 1            # B0 seed 101 regression rerun on the new build
        rows.append((a, round(s(rung,a)), round(h1,2), runs, round(h1*runs,1))); rh += h1*runs
    out[rung] = dict(tokens=tok, rows=rows, hours=round(rh,1)); tot += rh
    print(rung, f"{tok/1e6:.0f}M tok", rows, "->", round(rh,1), "h")
print("total", round(tot,1))
json.dump(out, open("budget.json","w"), indent=1)
