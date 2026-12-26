#!/usr/bin/env bash
# Chain ablation (after queue_seeds.sh): the transition kernel fixed at uniform 1/S and not trained,
# so each token's prior over states ignores the previous token. Everything else as in the pilot.
set -u
R=/home/claude/binary-correspondence-intermediate-representation
OUT=/mnt/project-files/modular-ai/markov-pi-kalman-2026-12-24
DATA=/mnt/project-files/modular-ai/bakeoff-data
LIB=/home/claude/build/lib/bcir_mixer_ext.so
# (seeds queue already finished)
run() { # arm seed
  o=$OUT/pilot/chain-uniform/lr5e-4; mkdir -p $o
  [ -f $o/$1_s$2.json ] && return
  echo "$(date -u +%FT%TZ) start $1 s$2 chain-uniform load $(cut -d' ' -f1 /proc/loadavg)" >> $OUT/ablate.log
  BCIR_ROOT=$R python3 $R/tools/models/bakeoff_r0/r0_run.py --arm $1 --seed $2 --data $DATA \
    --lib $LIB --out $o --lr 5e-4 --mpk-chain uniform >> $OUT/ablate.log 2>&1
}
run MH11 101
run M4 101
run MH11 202
run MH11 303
echo "$(date -u +%FT%TZ) DONE" >> $OUT/ablate.log
