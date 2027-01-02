/* Bounded rerun of public BCIR #860. Include the same CPUID+XCR0 check,
 * contexts, timer and dependent-load loop. Link its unmodified ISA objects.
 * Use one thread, one reusable 512 MiB buffer and at most 32 MiB of indices.
 * The host's allocator may decline the transparent huge page advice.
 */
#define main original_ham_main
#include "main.c"
#undef main

#ifdef HAM_SMALL_L2
#define L2_SAMPLE (128u << 10)
#else
#define L2_SAMPLE (1u << 20)
#endif
static const size_t footprints[] = {
    32u << 10, L2_SAMPLE, 4u << 20, 8u << 20, 16u << 20, 64u << 20,
    128u << 20, 512u << 20
};

static void record(size_t ws, const char *name, const char *isa, size_t count, st3 t) {
    printf("%zu,%s,%s,%.9g,%.9g,%.9g\n", ws, name, isa, 1000*t.med/count,
           1000*t.lo/count, 1000*t.hi/count);
}

static void sample(size_t ws, float *a, int *indices) {
    const size_t n = ws / sizeof(float);
    const size_t traffic = n / 8;
    size_t m = ws / 32;
    if (m > (8u << 20)) m = 8u << 20;
    /* Exactly representable reductions for every vector width. One active
     * lane per 64 B, changing position. Every 64 B chunk contributes one.
     */
    memset(a, 0, ws);
    for (size_t i = 0; i < n; i += 16) a[i + ((i / 16) % 16)] = 1;
    size_t expected = 0;
    for (size_t i = 0; i < m; ++i) {
        indices[i] = (int)(rng() % n);
        expected += a[indices[i]] == 1;
    }
    const kern_t *kernels[] = {&KERN_scalar, &KERN_avx2, &KERN_avx512y, &KERN_avx512z};
    for (int i = 0; i < 4; ++i) {
        const kern_t *k = kernels[i];
        if (!isa_ok(k)) continue;
        if (k->read(a,n) != n / 16 || k->gather(a,indices,m) != expected ||
            k->read(a,traffic) != traffic / 16 ||
            k->chunkread(a,traffic/16,16,128) != traffic/16 ||
            k->chunkread(a,traffic/256,256,2048) != traffic/16) {
            fprintf(stderr, "read parity failed at %zu %s\n", ws, k->name);
            exit(1);
        }
    }
    for (int r = 0; r < 6; ++r) {
        for (int j = 0; j < 4; ++j) {
            const kern_t *k = kernels[(j + r) % 4];
            if (!isa_ok(k)) continue;
            kc_t c = {.k=k, .a=a, .n=n, .m=m, .idx=indices};
            record(ws, "read", k->name, n, measure(r_read, &c));
            record(ws, "gather", k->name, m, measure(r_gather, &c));
            c.n = traffic;
            c.m = traffic/16;
            c.p1 = 16;
            c.p2 = 128;
            if (r % 2 == 0) record(ws, "head", k->name, traffic, measure(r_read, &c));
            record(ws, "token64", k->name, traffic, measure(r_chunk, &c));
            if (r % 2 != 0) record(ws, "head", k->name, traffic, measure(r_read, &c));
            c.m = traffic/256;
            c.p1 = 256;
            c.p2 = 2048;
            record(ws, "token1024", k->name, traffic, measure(r_chunk, &c));
        }
    }
    for (int i = 0; i < 4; ++i) {
        const kern_t *k = kernels[i];
        if (!isa_ok(k)) continue;
        k->write(a, n, (float)(2 + i));
        for (size_t j = 0; j < n; ++j) {
            if (a[j] != (float)(2 + i)) {
                fprintf(stderr, "write parity failed at %zu %s\n", ws, k->name);
                exit(1);
            }
        }
    }
    for (int r = 0; r < 6; ++r) {
        for (int j = 0; j < 4; ++j) {
            const kern_t *k = kernels[(j + r) % 4];
            if (!isa_ok(k)) continue;
            kc_t c = {.k=k, .a=a, .n=n};
            record(ws, "write", k->name, n, measure(r_write, &c));
        }
    }
    make_chase((uint64_t*)a, ws/64);
    ch_t c = {(uint64_t*)a, 50000, 1, {0}};
    for (int r = 0; r < 6; ++r)
        record(ws, "chase", "scalar", c.steps, measure(r_chase, &c));
    SINK += c.start[0];
    fflush(stdout);
}

int main(void) {
    cpu_set_t mask;
    if (sched_getaffinity(0, sizeof mask, &mask) || CPU_COUNT(&mask) != 1) return 2;
    TARGET_MS = 1.0;
    SAMPLES = 3;
    float *a = alloc_mem(512u << 20, 1);
    int *idx = malloc((8u << 20) * sizeof(int));
    if (!idx) return 3;
    puts("footprint,pattern,kernel,median_ps,low_ps,high_ps");
    for (size_t i = 0; i < sizeof footprints / sizeof footprints[0]; ++i)
        sample(footprints[i], a, idx);
    free(idx);
    if (munmap(a, 512u << 20)) return 4;
    return 0;
}
