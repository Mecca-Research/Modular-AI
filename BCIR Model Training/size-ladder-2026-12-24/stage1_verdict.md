## Stage 1 verdict (0.8M and 4.4M, 3 seeds each)

Gaps are arm minus B0 in accuracy points (recall) or BPB (language, lower is better). R0 B0 and MH11 rows are
the 2026-12-20 and 2026-12-24 records (B0 seed 101 reproduced bit for bit); R1 and L1 are this run.

| test | WG11 at R0 (0.8M) | WG11 at R1 (4.4M) | MH11 at R0 | MH11 at R1 |
|---|---:|---:|---:|---:|
| kv1 T256 | -32.6 | 0.0 (both 100) | +20.3 | 0.0 (both 100) |
| kv2 T256 | -13.9 | +16.2 | +10.4 | +23.8 |
| kv4 T256 | -5.5 | +12.8 | n/a | +26.3 |
| MQAR-16 T256 | +0.1 | +4.5 | +0.4 | +12.0 |
| passkey T256 | -11.6 | -39.4 | +21.7 | +10.2 |
| kv1 T1024 | n/a | -14.8 | n/a | +0.4 |
| test BPB, L1 language rung | (no R0 language rung) | -0.005 (noise about 0.015) | | +0.073 |

- **Geometric layer (wedge):** the recall gap to B0 closes and flips between 0.8M and 4.4M on multi-key
  recall (kv2 from -14 to +16 points, kv4 from -6 to +13), which clears the 5-point noise bar, so the rule
  calls the size threshold **supported for multi-key recall**. Two tests go the other way: passkey (one
  needle in long filler) and kv1 at T1024 get worse relative to B0, so the wedge's running-mean anchor loses
  long-range single-item lookup as context grows. On language modelling WG11 ties B0 at 4.4M (test 1.788 vs
  1.793 BPB, dev 1.409 vs 1.423) with half the 4K decode state (12.0 vs 24.0 MiB); a second language rung
  (L2, 9.7M) is needed before the language side of the threshold can be judged.
- **Keyed memory (MPK):** it does not help most at small size. Its recall lead over B0 holds or grows from
  0.8M to 4.4M (MQAR-16 from +0.4 to +12.0, kv2 from +10 to +24), and MH11 is the strongest recall arm at
  4.4M. Its cost is language quality: +0.073 test BPB at L1, the largest gap of the three arms.
- **Reading:** the two layer kinds split the work. MPK slots carry exact key-value binding at every size
  tested; the wedge head carries language statistics and multi-key structure once the model has 4.4M
  parameters, but not long-range needle lookup. That points to a three-way hybrid (GQA for long range, wedge
  for language, MPK for binding) as the next arm, tested at R2/L2.
- **Caveats:** one language rung only; each arm's learning rate was chosen on seed 101 and the wedge prefers
  a higher rate than B0 at 4.4M (1e-3 recall, 4e-3 language vs 5e-4 and 2e-3); kv1 is at ceiling for every
  arm at R1, so it can no longer separate them; the host was shared with another benchmark for part of the
  run, so tok/s figures are indicative only.
