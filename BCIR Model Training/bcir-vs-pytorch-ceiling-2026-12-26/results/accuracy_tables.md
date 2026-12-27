| Model | Stack | Optimizer copied | Seeds | Test BPB (mean +- sd) | Dev BPB | Test BPB per seed (101, 202, 303) | Test BPB, scored with BF16 GEMMs |
|---|---|---|---|---|---|---|---|
| B0 | BCIR native GEM/StreamPack | native | 3 | 2.2654 +- 0.0100 | 1.8306 +- 0.0085 | 2.2542, 2.2686, 2.2734 | 2.2654 +- 0.0100 |
| B0 | PyTorch bf16 | native | 3 | 2.2587 +- 0.0132 | 1.8224 +- 0.0075 | 2.2494, 2.2530, 2.2738 | 2.2587 +- 0.0132 |
| B0 | PyTorch fp32 | native | 3 | 2.2566 +- 0.0052 | 1.8255 +- 0.0039 | 2.2512, 2.2570, 2.2616 | 2.2566 +- 0.0052 |
| B0 | BCIR MIXER-EXT | MIXER-EXT | 3 | 2.2124 +- 0.0086 | 1.7754 +- 0.0109 | 2.2026, 2.2184, 2.2163 | 2.2124 +- 0.0086 |
| MWMG | BCIR MIXER-EXT | MIXER-EXT | 3 | 2.2357 +- 0.0050 | 1.8017 +- 0.0078 | 2.2345, 2.2412, 2.2314 | 2.2357 +- 0.0050 |
| MWMG | PyTorch bf16 | MIXER-EXT | 3 | 2.2328 +- 0.0030 | 1.7988 +- 0.0087 | 2.2342, 2.2347, 2.2293 | 2.2328 +- 0.0030 |
| MWMG | PyTorch fp32 | MIXER-EXT | 1 | 2.2392 (1 seed) | 1.8072 (1 seed) | 2.2392 | 2.2392 (1 seed) |

Matched-seed differences in test BPB (first minus second):

- BCIR native GEM/StreamPack B0 minus PyTorch bf16 B0: +0.0049, +0.0156, -0.0004 (mean +0.0067, 3 seeds)
- BCIR native GEM/StreamPack B0 minus PyTorch fp32 B0: +0.0030, +0.0116, +0.0117 (mean +0.0088, 3 seeds)
- PyTorch bf16 B0 minus PyTorch fp32 B0: -0.0019, -0.0040, +0.0122 (mean +0.0021, 3 seeds)
- BCIR native GEM/StreamPack B0 minus BCIR MIXER-EXT B0: +0.0516, +0.0502, +0.0571 (mean +0.0530, 3 seeds)
- BCIR MIXER-EXT MWMG minus PyTorch bf16 MWMG: +0.0002, +0.0065, +0.0021 (mean +0.0030, 3 seeds)
- PyTorch bf16 MWMG minus PyTorch fp32 MWMG: -0.0050 (mean -0.0050, 1 seeds)
- BCIR MIXER-EXT MWMG minus BCIR MIXER-EXT B0: +0.0319, +0.0228, +0.0152 (mean +0.0233, 3 seeds)

| R0 recall (MWMG, R0 shape), AMX scoring | Stack | kv1 T256 | kv2 T256 | mqar16 T256 | ordered T256 | passkey T256 | final train loss |
|---|---|---|---|---|---|---|---|
| seed 101 | BCIR MIXER-EXT | 0.6% | 0.5% | 0.5% | 6.3% | 10.2% | 3.59558 |
| seed 202 | BCIR MIXER-EXT | 0.5% | 0.8% | 0.5% | 6.4% | 10.1% | 3.06364 |
| seed 303 | BCIR MIXER-EXT | 0.6% | 1.0% | 0.6% | 6.2% | 9.9% | 3.66024 |
| seed 101 | PyTorch bf16 | 1.0% | 0.9% | 0.6% | 6.3% | 10.8% | 3.58648 |
| seed 202 | PyTorch bf16 | 0.4% | 0.7% | 0.5% | 6.3% | 10.2% | 2.90253 |
| seed 303 | PyTorch bf16 | 0.2% | 0.5% | 0.4% | 13.1% | 9.9% | 3.61879 |
