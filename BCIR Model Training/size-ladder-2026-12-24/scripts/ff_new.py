import sys, json
sys.path.insert(0, "/home/claude/binary-correspondence-intermediate-representation")
lib = "/home/claude/ladder/build3/bcir_mixer_ext.so"
out = []
sys.path.insert(0, "/home/claude/binary-correspondence-intermediate-representation/tools/models/bakeoff_r1")
import r1_run
for arm in ("A6WT", "A6WP", "A6P", "B0P"):
    ff, ne, tgt = r1_run.matched_ff(lib, arm)
    out.append(("L1", arm, ff, ne, round(100 * (ne - tgt) / tgt, 2)))
print(json.dumps(out))
