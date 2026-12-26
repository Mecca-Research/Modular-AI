#!/usr/bin/env bash
# R0b ungated hybrids, seed 101, after the main queue.
set -u
R=/home/claude/binary-correspondence-intermediate-representation
cd /home/claude/r0b
while ! grep -q DONE p1.log; do sleep 20; done
run() { out=$1; mkdir -p $out; [ -f $out/$2_s$3.json ] && return
  BCIR_ROOT=$R python3 $R/tools/models/bakeoff_r0/r0_run.py --arm $2 --seed $3 --data data \
    --lib $R/build/r0/bcir_mixer_ext.so --out $out --lr $4 "${@:5}" >> p2b.log 2>&1; }
run p2/lr5e-4 H2nr11 101 5e-4
run p2/lr5e-4 H2nr21 101 5e-4
run p2/lr5e-4 H2n 101 5e-4
echo DONE >> p2b.log
