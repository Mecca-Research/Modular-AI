### Verdict for the shorter test (2026-12-28)

MGWG does not match B0 on language at 13.3M. It trails on every seed: dev BPB +0.0115, +0.0025 and +0.0113
(mean +0.0084, against seed spreads of ±0.0024 for B0 and ±0.0041 for MGWG), and test BPB +0.019 on the
mean. It keeps half of B0's 4K decode state (24.1 MiB against 48.0 MiB in FP32, 6,144 against 12,288 key-value
bytes per token) and trains 12% slower (7,200 against 8,200 tokens per second on this host).

| arm | seeds | dev BPB (pooled) | test BPB (pooled) | dev, BCIR docs | train tok/s | 4K decode state MiB | non-embedding params |
|---|---:|---:|---:|---:|---:|---:|---:|
| B0 | 3 | 1.2257 ± 0.0024 | 1.5573 ± 0.0062 | 1.7443 ± 0.0025 | 8,182 | 48.0 | 13,277,568 |
| MGWG | 3 | 1.2341 ± 0.0041 | 1.5767 ± 0.0155 | 1.7627 ± 0.0027 | 7,204 | 24.1 | 13,213,988 |

Per-seed dev gap, MGWG minus B0: +0.0115, +0.0025, +0.0113 (mean +0.0084)

How to read it against 4.4M: the 6-layer hybrids with one attention layer (A6, the Triad, MWMG) trailed B0 by
about 0.028 dev BPB at 4.4M, and WG11 (half wedge, half GQA) led B0 by 0.015 while MH11 (half MPK) trailed
by 0.014. MGWG, half GQA with the other half split between MPK and wedge, lands between those at 13.3M,
closer to B0 than the one-attention hybrids but not inside B0's noise. The data and tokenizer differ between
rungs (L1 20M tokens, L2 60M), so the 4.4M and 13.3M gaps compare in direction, not exactly.

What this test leaves open:
- Learning rate: both arms ran at 2e-3, B0's 4.4M best. MGWG's own sweep list had 4e-3 above it, and WG11's best
  language rate at 4.4M was 4e-3, so part of the gap may be the rate. One MGWG run at 4e-3 (about
  2.4 hours) would settle whether it closes.
- Recall at 13.3M: the R2 recall runs, and MH11 and WG11 at L2, were dropped from the shorter test.
- Decode speed: the 4K state is measured; tokens per second at 4K decode for this shape were not timed.
