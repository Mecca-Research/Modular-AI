#!/bin/bash
# old engine (950f354) vs AMX port, 4 threads, vocab 8192, B x T = 8 x 256 (2,048 tokens/step), 4 timed steps after 1 warm-up
cd /home/user/build
for size in "256 4 4 4 688" "512 8 8 8 1376"; do
  set -- $size
  for pat in g m 2 k 222m; do
    kv=$4; [ "$pat" = "g" ] && kv=$4
    ./rf_old/extbench $1 $2 $3 $kv $5 8 256 4 $pat 0 1 4 0 | sed 's/^/OLD_default /'
    ./rf_old/extbench $1 $2 $3 $kv $5 8 256 4 $pat 1 0 4 0 | sed 's/^/OLD_best    /'
    ./rf/extbench     $1 $2 $3 $kv $5 8 256 4 $pat 2 1 4 0 | sed 's/^/AMX_guard1  /'
    ./rf/extbench     $1 $2 $3 $kv $5 8 256 4 $pat 2 0 4 0 | sed 's/^/AMX_guard0  /'
  done
  ./rf/trainbench $1 $2 $3 $5 8 256 4 0x0C 4 | sed 's/^/DENSE_fp32  /'
  ./rf/trainbench $1 $2 $3 $5 8 256 4 0x5A 4 | sed 's/^/DENSE_amx   /'
done
