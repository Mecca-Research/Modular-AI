## K1 verdict (key-value cache shapes, 0.8M then 4.4M, 3 seeds each)

All shapes have B0's non-embedding count. Decode memory is the 4K-token cache plus any fixed state, from
the engine's own accounting. B0 and MH11 rows at 4.4M are stage 1's.

| shape at 4.4M | 4K decode memory | kv2 | kv4 | MQAR-16 | passkey | kv1 T1024 |
|---|---:|---:|---:|---:|---:|---:|
| B0 (GQA, 4 heads, 2 groups) | 24.0 MiB | 50.6 | 26.7 | 7.5 | 89.8 | 99.6 |
| K1h2g1 (GQA, 2 wide heads, 1 group) | 24.0 MiB | 51.0 | 26.5 | 7.0 | 87.6 | 100.0 |
| MH11 (MPK, GQA alternating) | 12.1 MiB | 74.4 | 53.0 | 19.5 | 100.0 | 100.0 |
| K1mggm (MPK, GQA, GQA, MPK) | 12.1 MiB | 75.2 | 52.6 | 19.7 | 99.9 | 100.0 |
| K1mh11g4 (MH11 with 4 groups) | 24.1 MiB | 75.3 | 53.1 | 17.6 | 100.0 | 100.0 |
| K1mh11h8 (MH11 with 8 heads, 2 groups) | 6.1 MiB | 75.2 | 53.0 | 19.1 | 99.9 | 99.7 |

- **Pick:** K1mh11h8 keeps MH11's recall with half of MH11's decode memory, a quarter of B0's. Narrower
  heads with fewer groups cost nothing here once MPK slots sit beside the attention layers.
- **Placement does not matter at 4.4M:** MPK alternating with GQA or at both ends of every four layers
  gives the same recall (within 1 point on every test).
- **More groups do not help:** giving MH11 four groups doubles its cache and lowers MQAR-16 by 2 points.
- **Attention alone:** two wide heads with one group match B0 at the same cache size, and no
  attention-only shape beats B0 on recall; one group with 4 heads (MQA) halves the cache and loses 10 kv1
  points at 0.8M.
- **MLA at 0.8M:** a latent of half the width reaches 44% kv1 against B0's 52%, a quarter width 31%. With
  no RoPE share or an eighth of the head, MLA never learns the ordering task (10 to 21% against 100%; a
  quarter share is enough), which keeps its training loss near 3.3, yet it passes the kv1 and MQAR-16 keep
  rule. The keep rule needs an ordering check (ordered T256 at 95% or more) before it is used again.
- **Caveat:** the container moved to another Xeon (2.10 GHz, also AMX) at 10:02 UTC during the 0.8M
  runs. A finished run repeated bit for bit there, so accuracies compare across the move, but tok/s at
  4.4M is from the new host and is not comparable with stage 1's.

**K1's pick on language (L1, 4.4M, 3 seeds, rate 2e-3 chosen over 1e-3 and 4e-3, 2026-12-27):** dev 1.4455 ± 0.0041
BPB (test 1.883) at 10,100 tok/s and 6.1 MiB. That is 0.008 above MH11 (1.4372, 12.1 MiB) and 0.022 above B0, so
halving MH11's cache with narrower heads costs a little on language though nothing on recall. It is the best of the
6 MiB-or-smaller arms here (A6 1.4508, Triad 1.4513, MWMG 1.4515), and the wedge-beside-attention WG11 (1.4085) is
still the only 4.4M arm that beats B0 on language.
