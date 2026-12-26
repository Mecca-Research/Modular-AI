#!/usr/bin/env bash
# R0b phase 1: seed 101, rate checks + B1 diagnostic + reproducibility check.
set -u
R=/home/claude/binary-correspondence-intermediate-representation
cd /home/claude/r0b
run() { # arm lr
  out=p1/lr$2; mkdir -p $out
  [ -f $out/$1_s101.json ] && return
  BCIR_ROOT=$R python3 $R/tools/models/bakeoff_r0/r0_run.py --arm $1 --seed 101 --data data \
    --lib $R/build/r0/bcir_mixer_ext.so --out $out --lr $2 >> p1.log 2>&1
}
run B0 5e-4
run H2r11 5e-4
run B1q 5e-4
run B1g 5e-4
run H2r21 5e-4
run H1r11 5e-4
run B1 2.5e-4
run H2r11 1e-3
run H2r21 1e-3
run H1r11 1e-3
run B1 2e-3
run H2 1e-3
echo DONE >> p1.log
