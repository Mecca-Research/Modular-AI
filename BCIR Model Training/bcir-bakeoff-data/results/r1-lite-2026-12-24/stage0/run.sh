#!/bin/bash
cd /home/claude/r1/stage0
TOK=/home/claude/r1/data/nowiki/train_nowiki.bin
lscpu | grep -E "Model name|^Model:|^CPU\(s\)|L2|L3" > host.txt; git -C /home/claude/binary-correspondence-intermediate-representation rev-parse HEAD >> host.txt
./parity $TOK 256 6 4 2 704 8 512 1000 1e-3 0 4 0 0x5A 101 100 > gate_guard0.txt 2>&1
./dd $TOK 256 6 4 2 704 8 512 1000 1e-3 0 4 0x5A 101 100 1 > dd_fp32.txt 2>&1
echo done > stage0.done
