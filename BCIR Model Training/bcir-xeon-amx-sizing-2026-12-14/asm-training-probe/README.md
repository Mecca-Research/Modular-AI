# Host probe and baseline benches (2026-12-14)

Small C programs used for the assembly-training sizing note (`../asm-training-sizing-2026-12-14.md`).
Build with GCC 13 on x86-64 Linux. BCIR sources come from the BCIR repo's `runtime/c/` (main at 1fe2060).

    gcc -O2 -march=native -pthread peak.c -o peak                 # clock + FP32 FMA peak (AVX2, AVX-512)
    gcc -O2 -march=native -mamx-tile -mamx-bf16 -mamx-int8 -pthread amx.c -o amx   # AMX BF16/INT8 peak
    gcc -O2 -march=native -pthread bw.c -o bw                     # bandwidth vs working-set size
    R=<path to BCIR>/runtime/c
    gcc -O3 -march=native -c $R/bcir_tensor.c -I$R -o tensor.o
    gcc -O3 -march=native -c $R/bcir_decoder_train.c -I$R -o dtrain.o
    gcc -O3 -march=native -I$R gemmbench.c tensor.o -lm -pthread -o gemmbench      # BCIR GEMM variants
    gcc -O3 -march=native -I$R trainbench.c dtrain.o tensor.o -lm -pthread -o trainbench
    ./trainbench <width> <layers> <heads> <ff> <batch> <time> <steps> <contract> <threads>
    # contract 0x0C = KBLOCK+REDUCE (FP32 AVX-512); 0x5A = BF16+ATTNBF16+REDUCE+EXP (AMX)

trainbench uses random tokens and targets, vocab 8192, untied head; it measures speed only.
