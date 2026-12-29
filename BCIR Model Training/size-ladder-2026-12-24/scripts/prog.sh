#!/bin/bash
# one-line progress for short2
cd /home/claude/ladder
pgrep -f scripts/short2.py >/dev/null || echo "DRIVER DOWN"
grep -E "short2|L2" stage2/queue.log | tail -2 | cut -c1-200
python3 - <<'P'
import json,glob,os
for f in glob.glob('/home/claude/ladder/ckpt2/L2/*.json'):
    d=json.load(open(f)); e=d.get('extra',d)
    print(os.path.basename(f), 'step', e.get('s0'), '/', e.get('run',{}).get('steps'), 'wall', round(e.get('wall_s',0)))
P
