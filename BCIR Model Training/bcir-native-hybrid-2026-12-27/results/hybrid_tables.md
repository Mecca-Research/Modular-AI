## MWMG, test BPB per seed

| Stack | s101 | s202 | s303 | s404 | s505 | mean ± sd |
|---|---|---|---|---|---|---|
| BCIR native (MPK, wedge, GQA on GEM/StreamPack) | 2.2389 | 2.2343 | 2.2324 | 2.2371 | 2.2319 | 2.2349 ± 0.0030 |
| BCIR MIXER-EXT | 2.2345 | 2.2412 | 2.2314 | 2.2378 | 2.2328 | 2.2355 ± 0.0040 |
| PyTorch BF16 | 2.2342 | 2.2347 | 2.2293 | 2.2433 | 2.2279 | 2.2339 ± 0.0060 |

## Paired differences (same seed, same data order and init)

| Difference | seeds | per seed | mean ± sd | 95% interval |
|---|---|---|---|---|
| native - PyTorch BF16, MWMG | 5 | +0.0046, -0.0004, +0.0031, -0.0062, +0.0040 | +0.0010 ± 0.0045 | -0.0045 to +0.0066 |
| native - MIXER-EXT, MWMG | 5 | +0.0044, -0.0069, +0.0010, -0.0007, -0.0009 | -0.0006 ± 0.0041 | -0.0057 to +0.0045 |
| MIXER-EXT - PyTorch BF16, MWMG | 5 | +0.0002, +0.0065, +0.0021, -0.0055, +0.0049 | +0.0016 ± 0.0047 | -0.0042 to +0.0075 |
| native B0 (MIXER-EXT optimizer) - MIXER-EXT B0 | 3 | -0.0036, -0.0053, +0.0008 | -0.0027 ± 0.0032 | -0.0106 to +0.0052 |
| native B0 (MIXER-EXT optimizer) - native B0 (old optimizer) | 3 | -0.0553, -0.0555, -0.0563 | -0.0557 ± 0.0005 | -0.0570 to -0.0544 |
| native B0 (MIXER-EXT optimizer) - PyTorch BF16 B0 | 3 | -0.0504, -0.0399, -0.0567 | -0.0490 ± 0.0085 | -0.0702 to -0.0279 |

## B0, test BPB per seed

| Stack | s101 | s202 | s303 | mean ± sd |
|---|---|---|---|---|
| BCIR native, MIXER-EXT optimizer (this study) | 2.1990 | 2.2131 | 2.2171 | 2.2097 ± 0.0095 |
| BCIR native, old optimizer (2026-12-26) | 2.2542 | 2.2686 | 2.2734 | 2.2654 ± 0.0100 |
| BCIR MIXER-EXT (2026-12-26) | 2.2026 | 2.2184 | 2.2163 | 2.2124 ± 0.0086 |
| PyTorch BF16 (2026-12-26) | 2.2494 | 2.2530 | 2.2738 | 2.2587 ± 0.0132 |

## Host check: MIXER-EXT MWMG trained on both hosts

- s101: this host 2.23448, 2026-12-26 host 2.23448 (+0.00000)
