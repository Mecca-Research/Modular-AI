#!/usr/bin/env bash
# R0b seeds 202/303 for the gated ratio arms at 5e-4, 2 threads (speed is measured separately).
set -u
R=/home/claude/binary-correspondence-intermediate-representation
cd /home/claude/r0b
run() { out=$1; mkdir -p $out; [ -f $out/$2_s$3.json ] && return
  BCIR_ROOT=$R python3 $R/tools/models/bakeoff_r0/r0_run.py --arm $2 --seed $3 --data data \
    --lib $R/build/r0/bcir_mixer_ext.so --out $out --lr $4 --threads 2 "${@:5}" >> p3a.log 2>&1; }
for s in 202 303; do for a in H2r11 H2r21 H1r11; do run p3/lr5e-4 $a $s 5e-4; done; done
echo DONE >> p3a.log
