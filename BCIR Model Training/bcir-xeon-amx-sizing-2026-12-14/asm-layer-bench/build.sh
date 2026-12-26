#!/bin/sh
# Build the SwiGLU block bench. R: BCIR's runtime/c (a checkout of Mecca-Research/BCIR, main 1fe2060 was used).
set -e
R=${R:?set R to BCIR runtime/c}
gcc -O3 -ffp-contract=off -fno-math-errno -c "$R/bcir_tensor.c" -o tensor.o   # BCIR's own manifest flags
nasm -f elf64 swiglu_amx.asm -o swiglu_amx.o
gcc -O2 -march=native -I"$R" bench.c swiglu_amx.o tensor.o -lm -pthread -o bench
# ./bench d f n threads reps kc tm tn only   (only: 0 all arms, 1 asm arm timed, 2 C arms timed)
# e.g. ./bench 768 2048 2048 4 20 32 512 256 2 ; ./bench 768 2048 2048 4 20 32 512 256 1
