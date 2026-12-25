#!/bin/bash
# After a container restart: start whichever driver is not running (both are resumable).
cd /home/claude/ladder
export BCIR_ROOT=/home/claude/mecca-research/binary-correspondence-intermediate-representation
pgrep -f "scripts/k1.py" >/dev/null || { grep -q "K1 done" k1/queue.log || nohup setsid python3 scripts/k1.py >> k1.out 2>&1 < /dev/null & }
pgrep -f "scripts/stage2.py" >/dev/null || { grep -q "stage2 done" stage2/queue.log 2>/dev/null || nohup setsid python3 scripts/stage2.py >> stage2.out 2>&1 < /dev/null & }
sleep 2; pgrep -af "scripts/(k1|stage2).py|r[01]_run.py" | cut -c1-150
