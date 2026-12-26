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
