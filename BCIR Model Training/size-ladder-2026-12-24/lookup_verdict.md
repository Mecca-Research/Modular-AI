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
