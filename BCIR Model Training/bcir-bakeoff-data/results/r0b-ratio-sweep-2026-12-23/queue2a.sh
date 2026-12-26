#!/usr/bin/env bash
# R0b B1 diagnostic runs, one thread each, beside the main queue (results are bit-identical across thread counts).
set -u
R=/home/claude/binary-correspondence-intermediate-representation
cd /home/claude/r0b
run() { out=$1; mkdir -p $out; [ -f $out/$2_s$3.json ] && return
  BCIR_ROOT=$R python3 $R/tools/models/bakeoff_r0/r0_run.py --arm $2 --seed $3 --data data \
    --lib $R/build/r0/bcir_mixer_ext.so --out $out --lr $4 --threads 1 "${@:5}" >> p2a.log 2>&1; }
run diagw B1 101 5e-4
run p2/lr5e-4 B1g 202 5e-4
run p2/lr5e-4 B1q 202 5e-4
run p2/lr5e-4 B1g 303 5e-4
run p2/lr5e-4 B1q 303 5e-4
run gb3 B1g 101 5e-4 --gate-bias-init 3
run gb3 B1 101 5e-4 --gate-bias-init 3
run diagw B0 101 5e-4
echo DONE >> p2a.log
