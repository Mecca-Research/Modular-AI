#!/usr/bin/env bash
set -u
R=/home/claude/binary-correspondence-intermediate-representation
cd /home/claude/r0b
while ! grep -q DONE p2b.log 2>/dev/null; do sleep 20; done
run() { out=$1; mkdir -p $out; [ -f $out/$2_s$3.json ] && return
  BCIR_ROOT=$R python3 $R/tools/models/bakeoff_r0/r0_run.py --arm $2 --seed $3 --data data \
    --lib $R/build/r0/bcir_mixer_ext.so --out $out --lr $4 --threads 2 "${@:5}" >> p4.log 2>&1; }
run p2/lr5e-4 A2 101 5e-4
for s in 202 303; do for a in H2nr11 H2nr21 H2n; do run p3/lr5e-4 $a $s 5e-4; done; done
run p2/lr5e-4 A2 202 5e-4
run p2/lr5e-4 A2 303 5e-4
echo DONE >> p4.log
