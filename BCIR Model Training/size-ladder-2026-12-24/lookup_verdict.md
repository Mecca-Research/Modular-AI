**Second lookup, first answer (R0, 0.8M, 4 layers, 3 seeds, 2026-12-26):** one attention layer is enough
when MPK and the wedge head fill the other three. MWMG (MPK, wedge, MPK, attention) keeps A6's recall with
half of A6's attention layers: kv1 61.5% against A6's 65.4% (two attention layers), and better on the
harder tasks, kv2 45.1% vs 38.0%, kv4 30.0% vs 20.8%, kv1 at 1,024 tokens 41.0% vs 30.9%, with MQAR-16
5.3% vs 5.5% and ordering 99.9%. Canon-A convolutions add nothing to it (MWMGc is the same within noise).
Three MPK layers before the attention (M31) come close on kv1 with Canon-A (63.7 ± 8.0%) but fall behind
on kv2 and kv4. The cheaper stand-ins fail: a second attention layer over only the last 32 tokens (MSMG)
reaches 31.2%, and three wedge layers (W31) 8.3%, so the wedge does not supply the lookup itself; it helps
the one attention layer that is left.

This is the opposite of the other platform's one-attention result at the same size (its Triad, also one
attention layer in four, scored 11.7% kv1). Two differences could explain it: that run's attention keeps
one key-value group and 32 MPK slots where MWMG keeps two groups and 16, and its wedge uses fixed offsets
where ours is a global head. A6WT (the Triad with one group and 32 slots, our wedge) runs next at R0 and
separates the two.

At 6 layers MWMG has one attention layer in six (MWMGMW). It goes to R1 recall (3 seeds) and L1 language,
beside M31, before it is called the answer. In the reference decode timer at 6 layers, one-attention arms
run about 840 to 860 tok/s at 4K against 561 for A6 and 277 for B0, with a 4K cache of about 4 MiB in
FP32 against A6's 6.1 and B0's 24.0.

**Second lookup at 6 layers (R1, 4.4M, 3 seeds, lr 5e-4, 2026-12-26):** both one-attention arms keep A6's
recall with one attention layer in six, at two thirds of A6's 4K cache and about 1.45x its decode speed in
the reference timer (MWMG 860 tok/s at 4.05 MiB, M31 864 at 4.08, A6 600 at 6.09, B0 386 at 24.0, all FP32,
one thread, R1 shape). They differ in what they keep:

| arm (pattern) | kv2 | kv4 | MQAR-16 | value swap | query change | kv1 at 1,024 | passkey 1K | train tok/s |
|---|---|---|---|---|---|---|---|---|
| A6 (MGMGMG, 2 attention) | 75.3 | 52.4 | 19.5 | 36.8 | 24.7 | 100.0 | 86.1 | 11,700 |
| MWMG (MWMGMW) | 80.2 ± 5.2 | 55.8 ± 3.0 | 16.2 | 37.2 | 32.4 | 65.3 ± 29.8 | 78.9 | 20,200 |
| M31 (MMMGMM) | 75.2 ± 1.0 | 52.8 ± 0.4 | 17.0 | 23.5 ± 10.4 | 25.7 | 99.9 ± 0.1 | 84.3 | 15,300 |
| A6WT (MWGMWG) | 75.0 | 53.5 | 15.9 | 34.4 | 25.3 | 76.6 ± 40.5 | 74.0 | 15,800 |
| A6WP (Poisson Triad) | 74.9 | 53.4 | 13.5 | 14.6 | 25.1 | 100.0 | 66.2 | 10,900 |

kv1 at the training length and ordering at 256 are 100% for every arm; no arm keeps ordering at 512 (about
6%). MWMG is the best and the cheapest to train, but its recall at four times the training length depends on
the seed (one seed of three holds it). M31 holds long recall on every seed and comes closest to A6 on MQAR-16,
but loses half of its value-swap accuracy on one seed. The wedge head seems to buy the harder associative
tasks and the training speed; the third MPK layer buys length robustness. The language runs (L1, BPB against
B0) decide between them; until then MWMG is the lead for speed and M31 the safe choice for long context.

**Second lookup on language (L1, 4.4M, BPE-8192, 20M tokens, 3 seeds, 2026-12-26):** the one-attention mix costs
nothing in BPB against the two-attention A6 and trains a fifth faster, but no mix of MPK, wedge and one-group
attention closes the gap to all-attention B0 at this size.

| arm (pattern) | dev BPB | test BPB | train tok/s | train s | 4K cache MiB |
|---|---|---|---|---|---|
| B0 (GGGGGG) | 1.4231 ± 0.0037 | 1.793 | | | 24.0 |
| A6 (MGMGMG, 2 attention) | 1.4508 ± 0.0065 | 1.889 | 8,100 | 2,530 | 6.19 |
| A6WT, Triad (MWGMWG) | 1.4513 ± 0.0033 | 1.887 | 9,100 | 2,280 | 4.13 |
| MWMG (MWMGMW, 1 attention) | 1.4515 ± 0.0041 | 1.889 | 10,200 | 2,030 | 4.10 |
| A6WP, Poisson Triad | 1.4615 ± 0.0034 | 1.903 | 6,500 | 3,170 | 4.13 |

All arms use rate 2e-3 (each beat 4e-3 on seed 101). MWMG is the cheapest way to keep A6's language score and
recall: one attention layer in six, two thirds of A6's cache, 20% less training time, and the best kv2 and kv4 at
R1. The 0.028 BPB gap to B0 is the price of removing four of six attention layers at 4.4M; whether it narrows with
size is what the 13.3M mix (stage 2) measures.
