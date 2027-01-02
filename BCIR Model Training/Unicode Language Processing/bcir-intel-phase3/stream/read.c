/* Local adapter for BCIR #860's exact CPUID/XCR0, read and chunkread
 * probes. The only measured head starts at zero. Link unmodified kern_*.c
 * from tools/silicon/ham_isa_bench using its build script flags plus PIC. */
#define main phase2_memory_probe
#include "main.c"
#undef main

/* Resolve outside timing. The caller must not retain pointers across DSOs. */
const kern_t *available(unsigned tier) {
    return tier < NISA && isa_ok(ALL[tier]) ? ALL[tier] : NULL;
}

double scan_head(const kern_t *k, const float *data, size_t bytes, size_t rows,
                 size_t chunk, size_t stride, size_t repeats) {
    if (!k || !data || ((uintptr_t)data % _Alignof(float)) ||
        !chunk || chunk % 64 || stride < chunk || stride % 64 ||
        !rows || bytes % stride || rows != bytes / stride ||
        (rows * chunk) % 512 || !repeats) return -1;
    double result = 0;
    if (stride == chunk) {
        for (size_t i = 0; i < repeats; ++i)
            result += k->read(data, bytes / 4);
    } else {
        for (size_t i = 0; i < repeats; ++i)
            result += k->chunkread(data, rows, chunk / 4, stride / 4);
    }
    return result;
}
