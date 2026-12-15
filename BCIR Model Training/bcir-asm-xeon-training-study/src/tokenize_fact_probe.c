/*===- tokenize_fact_probe.c - Joint-BPE Fact-Probe Tokenizer via bcir_bpe.c -===
 * Reads results/bpe8192_tokenizer.json and a tab-separated file of
 * "<prefix>\t<target>\n" lines.
 *
 * CRITICAL BPE BOUNDARY PRESERVATION:
 * Because fact prefixes end with a space ("... is ") and byte-level BPE attaches
 * leading spaces to the following word token (e.g., " BCIR" -> single token 1114
 * rather than standalone space 32 + "BCIR" 2155), we encode the JOINT text
 * (prefix + target) through BCIR's runtime/c/bcir_bpe.c and split at the exact
 * valid token boundary preceding the target continuation (moving the trailing
 * prefix space into the scored target token).
 *
 * Writes: "<first_target_token_id> <n_prefix_toks> <p0> <p1> ...\n".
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
    char full[4096];
    uint8_t dec[4096];
    uint32_t fids[256];
    int count = 0;
    int exact_boundary = 0;
    int adjusted_boundary = 0;
    int skipped = 0;

    while (fgets(line, sizeof(line), fin)) {
        size_t len = strlen(line);
        while (len > 0 && (line[len - 1] == '\n' || line[len - 1] == '\r')) line[--len] = '\0';
        char *tab = strchr(line, '\t');
        if (!tab) continue;
        *tab = '\0';
        const char *prefix = line;
        const char *target = tab + 1;
        size_t plen = strlen(prefix);
        size_t tlen = strlen(target);
        if (plen == 0 || tlen == 0 || plen + tlen + 1u >= sizeof(full)) {
            skipped++;
            continue;
        }

        /* Desired byte cut point: move trailing ASCII spaces of prefix into the
         * scored continuation so byte-level BPE scores the natural space-prefixed
         * token (e.g. " BCIR" = 1114 instead of standalone " " + "BCIR"). */
        size_t cut_bytes = plen;
        while (cut_bytes > 0 && prefix[cut_bytes - 1] == ' ') cut_bytes--;
        if (cut_bytes == 0) {
            skipped++;
            continue;
        }

        memcpy(full, prefix, plen);
        memcpy(full + plen, target, tlen);
        size_t flen = plen + tlen;
        full[flen] = '\0';

        size_t nf = 0;
        if (bcir_bpe_encode(tok, (const uint8_t *)full, flen, fids, 256, &nf) != BCIR_BPE_OK || nf < 2u) {
            skipped++;
            continue;
        }

        /* Walk token prefixes of the joint encoding to find the largest valid
         * token boundary whose decoded bytes fit within cut_bytes (or, if a rare
         * merge crosses cut_bytes, step back to the preceding valid token boundary). */
        size_t split_np = 0;
        size_t split_bytes = 0;
        for (size_t k = 1; k < nf; ++k) {
            size_t dl = 0;
            if (bcir_bpe_decode(tok, fids, k, dec, sizeof(dec), &dl) != BCIR_BPE_OK) break;
            if (dl <= cut_bytes && memcmp(dec, full, dl) == 0) {
                split_np = k;
                split_bytes = dl;
                if (dl == cut_bytes) break;
            } else {
                break;
            }
        }
        if (split_np == 0 || split_np >= 120u || split_np >= nf) {
            skipped++;
            continue;
        }
        if (split_bytes == cut_bytes) exact_boundary++;
        else adjusted_boundary++;

        uint32_t target_tok = fids[split_np];
        fprintf(fout, "%u %zu", target_tok, split_np);
        for (size_t i = 0; i < split_np; ++i) fprintf(fout, " %u", fids[i]);
        fputc('\n', fout);
        count++;
    }
    fclose(fin);
    fclose(fout);
    bcir_bpe_free(tok);
    printf("encoded %d fact prompts (exact_bpe_boundary=%d, adjusted=%d, skipped=%d)\n",
           count, exact_boundary, adjusted_boundary, skipped);
    return 0;
}
