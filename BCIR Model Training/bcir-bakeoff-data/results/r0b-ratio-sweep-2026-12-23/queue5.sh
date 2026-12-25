#!/usr/bin/env bash
set -u
R=/home/claude/binary-correspondence-intermediate-representation
cd /home/claude/r0b
while ! grep -q DONE p2a.log 2>/dev/null; do sleep 20; done
run() { out=$1; mkdir -p $out; [ -f $out/$2_s$3.json ] && return
  BCIR_ROOT=$R python3 $R/tools/models/bakeoff_r0/r0_run.py --arm $2 --seed $3 --data data \
    --lib $R/build/r0/bcir_mixer_ext.so --out $out --lr $4 --threads 1 "${@:5}" >> p5.log 2>&1; }
run gb3 H2r21 101 5e-4 --gate-bias-init 3
run gb3 B1g 202 5e-4 --gate-bias-init 3
run gb3 H2r11 101 5e-4 --gate-bias-init 3
echo DONE >> p5.log
