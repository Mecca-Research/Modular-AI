#!/usr/bin/env bash
# Seed replication for the arms that passed on seed 101 (runs after queue_pilot.sh finishes), plus a
# B0 seed-202 re-run that checks this build reproduces the 2026-12-20 record bit for bit.
set -u
R=/home/claude/binary-correspondence-intermediate-representation
OUT=/mnt/project-files/modular-ai/markov-pi-kalman-2026-12-24
DATA=/mnt/project-files/modular-ai/bakeoff-data
LIB=/home/claude/build/lib/bcir_mixer_ext.so
until grep -q DONE $OUT/pilot.log 2>/dev/null; do sleep 20; done
run() { # arm seed lr
  o=$OUT/pilot/lr$3; mkdir -p $o
  [ -f $o/$1_s$2.json ] && return
  echo "$(date -u +%FT%TZ) start $1 s$2 lr$3 load $(cut -d' ' -f1 /proc/loadavg)" >> $OUT/seeds.log
  BCIR_ROOT=$R python3 $R/tools/models/bakeoff_r0/r0_run.py --arm $1 --seed $2 --data $DATA \
    --lib $LIB --out $o --lr $3 >> $OUT/seeds.log 2>&1
}
run MH11 202 5e-4
run MH11 303 5e-4
run M4 202 5e-4
run M4 303 5e-4
run B0 202 5e-4
echo "$(date -u +%FT%TZ) DONE" >> $OUT/seeds.log
