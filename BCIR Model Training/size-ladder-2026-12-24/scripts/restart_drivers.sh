#!/bin/bash
# After a container restart: start whichever driver is not running (all are resumable).
cd /home/claude/ladder
export BCIR_ROOT=/home/claude/mecca-research/binary-correspondence-intermediate-representation
pgrep -f "scripts/lookup.py" >/dev/null || { grep -q "lookup R0 done" lookup/queue.log 2>/dev/null || { nohup setsid python3 scripts/lookup.py >> lookup.out 2>&1 < /dev/null & } ; }
sleep 2
pgrep -f "scripts/a6.py" >/dev/null || { grep -q "a6 done" a6/queue.log 2>/dev/null || { nohup setsid python3 scripts/a6.py >> a6.out 2>&1 < /dev/null & } ; }
pgrep -f "scripts/short2.py" >/dev/null || { grep -q "short2 done" stage2/queue.log 2>/dev/null || { nohup setsid python3 scripts/short2.py >> short2.out 2>&1 < /dev/null & } ; }
sleep 3; pgrep -af "scripts/(lookup|a6|stage2|short2).py|r[01]_run.py" | cut -c1-150
