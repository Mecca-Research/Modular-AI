**A6 verdict (4.4M, 3 seeds on recall and language, 2026-12-26):** A6 keeps MPK's recall at a quarter of
B0's decode memory, but it does not hold B0's language score.

- Recall (R1, 6 layers): kv1 100%, kv2 75.3%, kv4 52.4%, MQAR-16 19.5%, ordering 100%, kv1 at 1,024
  tokens 100%. That is MH11's level (74.4%, 53.0%, 19.5%) and well above B0 (50.6%, 26.7%, 7.5%). The
  other platform's long kv1 loss for MPK hybrids (A6 3.1% at its 4-layer size) does not show here at 6
  layers.
- Language (L1, lr 2e-3 chosen on seed 101): dev 1.4508 ± 0.0065 BPB against B0's 1.4231 ± 0.0037
  (+0.028) and MH11's 1.4372 ± 0.0063 (+0.014); test 1.889 against B0's 1.793 (+0.096) and MH11's 1.866.
  The gap to B0 is more than 4 times the seed spread, so it fails the "BPB within noise" rule. The other
  platform's run agrees on the direction (A6 2.886 vs A1 2.863 dev BPB there).
- Cost: 6.19 MiB of 4K decode memory (B0 24.0, MH11 12.1), and in the reference timer 561 tok/s at 4K
  against B0's 277. Training ran at about 8,100 tok/s against B0's 13,200 here (MPK's slot scan is the
  extra work).

So A6 is the cheapest way here to buy MPK's recall, at about 0.03 dev BPB of language. The wedge
(WG11, dev 1.4085 at 12.0 MiB) remains the language leader at this size.
