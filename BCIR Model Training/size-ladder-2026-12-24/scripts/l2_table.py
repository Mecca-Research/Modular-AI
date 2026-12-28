#!/usr/bin/env python3
"""Table for the shorter stage 2 (L2, MGWG vs B0, lr 2e-3, 3 seeds) from stage2/L2/*.json."""
import json, glob, statistics as st
rows = {}
for f in sorted(glob.glob("/home/claude/ladder/stage2/L2/*_lr0.002.json")):
    d = json.load(open(f)); rows.setdefault(d["arm"], []).append(d)
def ms(xs): return f"{st.mean(xs):.4f} ± {st.stdev(xs):.4f}" if len(xs) > 1 else f"{xs[0]:.4f}"
print("| arm | seeds | dev BPB (pooled) | test BPB (pooled) | dev, BCIR docs | train tok/s | 4K decode state MiB | non-embedding params |")
print("|---|---:|---:|---:|---:|---:|---:|---:|")
for a in ("B0", "MGWG"):
    r = rows.get(a, [])
    if not r: continue
    print(f"| {a} | {len(r)} | {ms([x['dev']['pooled'] for x in r])} | {ms([x['test']['pooled'] for x in r])} | "
          f"{ms([x['dev']['bcir_docs'] for x in r])} | {st.mean(x['train_tok_s'] for x in r):,.0f} | {r[0]['state_4k_mib']:.1f} | {r[0]['non_embed_params']:,} |")
if "B0" in rows and "MGWG" in rows:
    b = {x["seed"]: x for x in rows["B0"]}; m = {x["seed"]: x for x in rows["MGWG"]}
    gaps = [m[s]["dev"]["pooled"] - b[s]["dev"]["pooled"] for s in sorted(b) if s in m]
    print("\nPer-seed dev gap, MGWG minus B0: " + ", ".join(f"{g:+.4f}" for g in gaps) + (f" (mean {st.mean(gaps):+.4f})" if gaps else ""))
