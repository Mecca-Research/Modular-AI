#!/bin/bash
# Runs every line of queue.txt (ARM SEED LR) once, in order, re-reading the file after each run,
# so lines can be appended while it runs. Skips runs whose JSON exists.
cd /home/claude/binary-correspondence-intermediate-representation
Q=/home/claude/r1/queue.txt; OUT=/home/claude/r1/runs
while true; do
  next=""
  while read -r arm seed lr; do
    [ -z "$arm" ] && continue; [[ "$arm" == \#* ]] && continue
    [ -f "$OUT/${arm}_s${seed}_lr${lr}.json" ] && continue
    [ -f "$OUT/${arm}_s${seed}_lr${lr}.failed" ] && continue
    next="$arm $seed $lr"; break
  done < "$Q"
  if [ -z "$next" ]; then
    [ -f /home/claude/r1/queue.stop ] && break
    sleep 30; continue
  fi
  set -- $next
  echo "$(date -u +%FT%TZ) start $1 s$2 lr$3" >> /home/claude/r1/queue.log
  PYTHONPATH=. python3 tools/models/bakeoff_r1/r1_run.py --arm $1 --seed $2 --lr $3 \
     --data /home/claude/r1/data/nowiki --rows /home/claude/r1/data/uc8b --lib /home/claude/r1/build/bcir_mixer_ext.so \
     --out $OUT > $OUT/${1}_s${2}_lr${3}.log 2>&1 || touch $OUT/${1}_s${2}_lr${3}.failed
  echo "$(date -u +%FT%TZ) end $1 s$2 lr$3 $(tail -1 $OUT/${1}_s${2}_lr${3}.log)" >> /home/claude/r1/queue.log
  # copy raw outputs to the project folder (weights stay local)
  mkdir -p /mnt/project-files/modular-ai/r1-lite-2026-12-24/runs
  cp $OUT/${1}_s${2}_lr${3}.json $OUT/${1}_s${2}_lr${3}.log /mnt/project-files/modular-ai/r1-lite-2026-12-24/runs/ 2>/dev/null
  cp /home/claude/r1/queue.log /mnt/project-files/modular-ai/r1-lite-2026-12-24/ 2>/dev/null
done
