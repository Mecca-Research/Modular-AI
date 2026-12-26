"""Re-time 4K decode for the Triad and Poisson arms beside B0, A6, MH11 and MGWG, interleaved so that
load from the training runs falls on every arm alike; best of 300 steps, 3 rounds, median of rounds."""
import json, subprocess, statistics
ARMS = [("B0", "GGGGGG", 2, 704, 16), ("A6", "MGMGMG", 1, 672, 32), ("MH11", "MGMGMG", 2, 656, 16),
        ("MGWG", "MGWGMG", 2, 656, 16), ("A6WT", "MWGMWG", 1, 656, 32), ("A6WP", "MWPMWP", 1, 656, 32),
        ("A6P", "MPMPMP", 1, 672, 32), ("B0P", "PPPPPP", 2, 704, 16)]
res = {a[0]: [] for a in ARMS}; meta = {}
for rnd in range(3):
    for arm, pat, kv, ff, S in ARMS:
        o = json.loads(subprocess.run(["./decode_bench", pat, "256", "4", str(kv), str(ff), "8192", "4096",
                                       str(S), "22", "32", "300"], capture_output=True, text=True).stdout)
        res[arm].append(o["tok_s"]); meta[arm] = o
out = []
for arm, pat, kv, ff, S in ARMS:
    m = meta[arm]
    out.append(dict(rung="L1", arm=arm, pattern=pat, kv=kv, ff=ff, S=S, weight_mib=m["weight_mib"],
                    state_mib=m["state_mib"], tok_s=statistics.median(res[arm]), tok_s_all=res[arm]))
    print(arm, pat, f"state {m['state_mib']:.3f} MiB", f"{statistics.median(res[arm]):.0f} tok/s", res[arm])
json.dump(out, open("decode_bench_triad_poisson.json", "w"), indent=1)
