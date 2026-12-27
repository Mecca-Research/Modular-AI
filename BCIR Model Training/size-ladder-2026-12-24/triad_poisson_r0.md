**Triad and Poisson attention at R0 (0.8M, 4 layers, 3 seeds, 2026-12-26):** neither arm collapses here the
way it did on the other platform. The Triad (A6WT: MPK32, wedge, MPK32, one attention layer with one
key-value group) reaches kv1 54.9% (that platform: 11.7%), kv2 40.9%, kv4 28.0%, kv1 at 1,024 tokens 35.2%
and 100% ordering, close to the second-lookup arm MWMG (61.5%; two key-value groups, 16 slots). So one
attention layer in four is enough with our wedge and MPK, whatever the cache shape.

Poisson attention in the Triad (A6WP) scores kv1 62.2 ± 13.1% and keeps long kv1 (43.7%), but it learns
word order late: at lr 5e-4 two of three seeds had not learned ordering when training ended (69% mean), and
at 1e-3 one of three still had not (74% mean). Swapping Poisson in for softmax in A6 (A6P) costs kv1
(52.5% vs 65.4%) and long kv1 (10.0% vs 30.9%). In an all-attention stack (B0P) Poisson lifts short kv1
well above softmax (70.8% vs 51.7%) but loses kv1 at 1,024 tokens (7.4% vs 35.3%) and MQAR-16 (3.5% vs
5.2%). Our reading: the kernel's largest weight ratio is bounded, ((1 + r) / (1 - r))^4 for radius r,
where softmax logits are not, so a match is diluted as the context fills with more tokens.

kv1 by context length (training used 256 tokens), mean of 3 seeds (B0: 2 of its seed files at this rate):

| arm | 128 | 256 | 512 | 1,024 |
|---|---:|---:|---:|---:|
| B0 (softmax) | 46.8 | 48.7 | 45.9 | 31.9 |
| B0P (Poisson) | 69.8 | 70.8 | 34.8 | 7.4 |
| A6 | 64.5 | 65.4 | 64.7 | 30.9 |
| A6P | 52.1 | 52.5 | 40.2 | 10.0 |
| A6WT (Triad) | 55.1 | 54.9 | 48.1 | 35.2 |
| A6WP (Poisson Triad) | 61.5 | 62.2 | 55.5 | 43.7 |

Softmax holds kv1 out to twice the training length; Poisson loses half of it there, which fits the bounded
weight ratio. In the Triad, MPK and the wedge carry the long range, so its Poisson twin keeps it.

**On language at 4.4M (L1, 3 seeds, 2026-12-26):** the Triad scores dev 1.4513 ± 0.0033 BPB, the same as A6
(1.4508 ± 0.0065) and 0.028 above B0, with a third less cache and 12% less training time. Its Poisson twin scores
1.4615 ± 0.0034, worse than the Triad on every seed (+0.011, +0.007, +0.013), and trains 39% slower here because
its kernel has no AMX path while softmax attention does. The other platform's one-seed edge for Poisson attention
(2.8165 vs 2.8191 at BPE-4096) does not reproduce at this vocabulary and these seeds.
