#!/usr/bin/env bash
# Each arm alone on 4 threads, 120 steps of the R0 stream (as on 2026-12-20); tok/s from step time.
set -u
R=/home/claude/binary-correspondence-intermediate-representation
cd /home/claude/r0b; mkdir -p speed
for a in B0 B1 B1q B1g A2 H2 H2r21 H2r11 H1r11 H2n H2nr21 H2nr11; do
  BCIR_ROOT=$R python3 $R/tools/models/bakeoff_r0/r0_run.py --arm $a --seed 101 --data data \
    --lib $R/build/r0/bcir_mixer_ext.so --out speed --lr 5e-4 --max-steps 120 --eval-max-t 128 >> speed.log 2>&1
done
python3 -c "
import json,glob
d={}
for p in sorted(glob.glob('speed/*_s101.json')):
    r=json.load(open(p)); d[r['arm']]=r['train_tok_s']
json.dump(d,open('speed/speed4t.json','w'),indent=1)
print(d)" >> speed.log
echo DONE >> speed.log
