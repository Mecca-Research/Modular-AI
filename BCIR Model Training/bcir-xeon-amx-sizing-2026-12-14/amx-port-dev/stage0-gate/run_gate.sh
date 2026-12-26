#!/bin/bash
cd /home/user/gate
lscpu | grep -E "Model name|^Model:|^CPU\(s\)|L2|L3" > host.txt; nproc >> host.txt; git -C /home/user/bcir rev-parse HEAD >> host.txt
./parity curated30.bin 256 6 4 2 704 8 512 1000 1e-3 0 4 0 0x5A 101 100 > gate_guard0.txt 2>&1
./parity curated30.bin 256 6 4 2 704 8 512 1000 1e-3 0 4 1 0x5A 101 100 > gate_guard1.txt 2>&1
echo done > gate.done
