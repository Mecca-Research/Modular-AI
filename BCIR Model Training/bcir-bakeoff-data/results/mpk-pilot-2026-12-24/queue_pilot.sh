#!/usr/bin/env bash
# MPK pilot, seed 101, R0 stream (5M tokens, T256), 4 threads, AMX policy, FP64 guard off.
set -u
R=/home/claude/binary-correspondence-intermediate-representation
OUT=/mnt/project-files/modular-ai/markov-pi-kalman-2026-12-24
DATA=/mnt/project-files/modular-ai/bakeoff-data
LIB=/home/claude/build/lib/bcir_mixer_ext.so
run() { # arm lr
  o=$OUT/pilot/lr$2; mkdir -p $o
  [ -f $o/$1_s101.json ] && return
  echo "$(date -u +%FT%TZ) start $1 lr$2 load $(cut -d' ' -f1 /proc/loadavg)" >> $OUT/pilot.log
  BCIR_ROOT=$R python3 $R/tools/models/bakeoff_r0/r0_run.py --arm $1 --seed 101 --data $DATA \
    --lib $LIB --out $o --lr $2 >> $OUT/pilot.log 2>&1
}
run B0 5e-4
run A2 5e-4
run M4 5e-4
run MH11 5e-4
run MH11a 5e-4
run M4 1e-3
run MH11 1e-3
run M4s32 5e-4
echo "$(date -u +%FT%TZ) DONE" >> $OUT/pilot.log
