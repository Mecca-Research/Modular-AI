#!/bin/sh
cd /home/user/probe
for c in 0x5A 0x0C; do
./trainbench 256 4 4 688 8 256 12 $c 4
./trainbench 384 6 6 1024 8 256 8 $c 4
./trainbench 512 8 8 1376 8 256 6 $c 4
./trainbench 640 10 10 1728 8 256 4 $c 4
./trainbench 768 12 12 2048 8 256 3 $c 4
done
./trainbench 512 8 8 1376 4 1024 4 0x5A 4
