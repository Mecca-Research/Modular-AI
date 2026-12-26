#!/bin/bash
cd /home/user/gate
until [ -f gate.done ]; do sleep 5; done
./dd curated30.bin 256 6 4 2 704 8 512 1000 1e-3 0 4 0x5A 101 100 0 > dd_ulp.txt 2>&1
./dd curated30.bin 256 6 4 2 704 8 512 1000 1e-3 0 4 0x5A 101 100 1 > dd_fp32.txt 2>&1
echo done > dd.done
