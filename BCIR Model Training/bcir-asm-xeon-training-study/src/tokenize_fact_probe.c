/*===- tokenize_fact_probe.c - Encode 500-Prompt Fact Probe via bcir_bpe.c -===
 * Reads results/bpe8192_tokenizer.json and a tab-separated file of
 * "<prefix>\t<target>\n" lines, encodes both via BCIR's runtime/c/bcir_bpe.c,
 * and writes "<first_target_token_id> <n_prefix_toks> <p0> <p1> ...\n".
 *===------------------------------------------------------------------------===*/
#include "bcir_bpe.h"
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int main(int argc, char **argv) {
    if (argc < 4) {
        fprintf(stderr, "usage: tokenize_fact_probe <tokenizer.json> <in.tsv> <out_toks.txt>\n");
        return 2;
    }
    FILE *tf = fopen(argv[1], "rb");
    if (!tf) { fprintf(stderr, "cannot open %s\n", argv[1]); return 1; }
    fseek(tf, 0, SEEK_END); long sz = ftell(tf); fseek(tf, 0, SEEK_SET);
    uint8_t *jb = (uint8_t *)malloc((size_t)sz);
    if (!jb || fread(jb, 1, (size_t)sz, tf) != (size_t)sz) return 1;
    fclose(tf);

    bcir_bpe *tok = NULL;
    bcir_bpe_diag diag;
    if (bcir_bpe_load(jb, (size_t)sz, NULL, &tok, &diag) != BCIR_BPE_OK || !tok) {
        fprintf(stderr, "bcir_bpe_load failed\n");
        return 1;
    }
    free(jb);

    FILE *fin = fopen(argv[2], "r");
    FILE *fout = fopen(argv[3], "w");
    if (!fin || !fout) return 1;

    char line[4096];
    uint32_t pids[256], tids[64];
    int count = 0;
    while (fgets(line, sizeof(line), fin)) {
        size_t len = strlen(line);
        while (len > 0 && (line[len - 1] == '\n' || line[len - 1] == '\r')) line[--len] = '\0';
        char *tab = strchr(line, '\t');
        if (!tab) continue;
        *tab = '\0';
        const char *prefix = line;
        const char *target = tab + 1;
        size_t np = 0, nt = 0;
        if (bcir_bpe_encode(tok, (const uint8_t *)prefix, strlen(prefix), pids, 256, &np) != BCIR_BPE_OK) continue;
        if (bcir_bpe_encode(tok, (const uint8_t *)target, strlen(target), tids, 64, &nt) != BCIR_BPE_OK) continue;
        if (np == 0 || np >= 120 || nt == 0) continue;
        fprintf(fout, "%u %zu", tids[0], np);
        for (size_t i = 0; i < np; ++i) fprintf(fout, " %u", pids[i]);
        fputc('\n', fout);
        count++;
    }
    fclose(fin);
    fclose(fout);
    bcir_bpe_free(tok);
    printf("encoded %d fact prompts\n", count);
    return 0;
}
