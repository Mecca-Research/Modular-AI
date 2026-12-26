#!/bin/bash
# alternating runs, median tok/s: GQA AMX (guard 0) vs dense 0x5A
# args: width layers heads ff rounds
w=$1; L=$2; h=$3; ff=$4; R=${5:-5}
cd /home/user/build
for r in $(seq $R); do
  ./rf/extbench $w $L $h $h $ff 8 256 4 g 2 0 4 0 | grep -o '[0-9.]* tok/s' | sed 's/^/E /'
  ./rf/trainbench $w $L $h $ff 8 256 4 0x5A 4 | grep -o '[0-9.]* tok/s' | sed 's/^/D /'
done | python3 -c "import sys,statistics as s;d={}
for l in sys.stdin:
  k,v=l.split()[:2];d.setdefault(k,[]).append(float(v))
for k,v in d.items(): print(k,\"median\",s.median(v),\"all\",v)"
