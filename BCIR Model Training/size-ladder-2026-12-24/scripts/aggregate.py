#!/usr/bin/env python3
"""Aggregate stage-1 (and K1) runs into markdown tables: recall rungs (R*) and the language rungs (L*)."""
import glob, json, math, os, sys
from collections import defaultdict
from pathlib import Path
ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else "/home/claude/ladder/stage1")
REF = Path("/mnt/project-files/modular-ai")
TASKS = ["kv1_T256", "kv2_T256", "kv4_T256", "mqar16_T256", "value_swap_T256", "query_change_T256",
         "ordered_T256", "passkey_T256", "kv1_T1024", "ordered_T1024", "passkey_T1024"]
def ms(xs):
    if not xs: return None
    m = sum(xs) / len(xs)
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1)) if len(xs) > 1 else 0.0
    return m, sd
def fmt(v, pct=True, nd=1):
    if v is None: return "—"
    m, sd = v; k = 100 if pct else 1
    return f"{m*k:.{nd}f} ± {sd*k:.{nd}f}" if sd else f"{m*k:.{nd}f}"
out = []
# recall rungs
for rung in sorted(p.name for p in ROOT.glob("R*")):
    rows = defaultdict(list)
    for js in glob.glob(str(ROOT / rung / "lr*" / "*.json")):
        if js.endswith("layout.json"): continue
        r = json.load(open(js)); rows[(r["arm"], r["lr"])].append(r)
    out.append(f"\n### {rung}\n")
    out.append("| arm | lr | seeds | non-emb | final loss | " + " | ".join(TASKS) + " | tok/s |")
    out.append("|---|---|---|---:|---:|" + "---:|" * len(TASKS) + "---:|")
    for (arm, lr), rs in sorted(rows.items()):
        seeds = ",".join(str(r["seed"]) for r in sorted(rs, key=lambda r: r["seed"]))
        cells = [fmt(ms([r["eval"][t]["acc"] for r in rs if t in r["eval"]])) for t in TASKS]
        out.append(f"| {arm} | {lr} | {seeds} | {rs[0]['non_embed_params']:,} | {fmt(ms([r['final_loss_last200'] for r in rs]), False, 3)} | "
                   + " | ".join(cells) + f" | {fmt(ms([r['train_tok_s'] for r in rs]), False, 0)} |")
# language rungs
for L in sorted(p for p in ROOT.glob("L*") if p.is_dir()):
    rows = defaultdict(list)
    for js in glob.glob(str(L / "*.json")):
        r = json.load(open(js)); rows[(r["arm"], r["lr"])].append(r)
    out.append(f"\n### {L.name} (test BPB at the end; dev BPB chose the rate)\n")
    out.append("| arm | lr | seeds | non-emb | dev BPB | test BPB | test BCIR docs | test GPT Data | tok/s | 4K state MiB |")
    out.append("|---|---|---|---:|---:|---:|---:|---:|---:|---:|")
    for (arm, lr), rs in sorted(rows.items()):
        seeds = ",".join(str(r["seed"]) for r in sorted(rs, key=lambda r: r["seed"]))
        out.append(f"| {arm} | {lr} | {seeds} | {rs[0]['non_embed_params']:,} | {fmt(ms([r['dev']['pooled'] for r in rs]), False, 4)} | "
                   f"{fmt(ms([r['test']['pooled'] for r in rs]), False, 4)} | {fmt(ms([r['test']['bcir_docs'] for r in rs]), False, 4)} | "
                   f"{fmt(ms([r['test']['gpt_data'] for r in rs]), False, 4)} | {fmt(ms([r['train_tok_s'] for r in rs]), False, 0)} | {rs[0].get('state_4k_mib')} |")
print("\n".join(out))
