#!/bin/sh
cd /home/user/probe/m17
for p in g m gggm i; do ./mixbench 256 6 4 688 $p 2 512 3 2; done
./mixbench 256 6 4 688 gggm 0 512 3 2
./mixbench 256 6 4 688 gggm 2 512 3 1
./mixbench 256 6 4 688 gggm 2 512 3 4
for p in g m gggm; do ./mixbench 512 8 8 1376 $p 2 512 2 2; done
./mixbench 256 6 4 688 gggm 2 2048 2 2
./mixbench 256 6 4 688 m 2 2048 2 2
