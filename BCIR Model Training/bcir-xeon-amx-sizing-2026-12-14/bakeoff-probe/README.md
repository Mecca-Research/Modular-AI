# Bake-off throughput probes (2026-12-14)

Host: Xeon family 6 model 207, 4 cores, AVX-512 + AVX-512 BF16 + AMX, 15 GiB. Random tokens, speed only.
- trainbench.c: BCIR main 1fe2060 bcir_decoder_train (dense GQA). Build as in ../asm-training-probe/README.md. Results: dense_trainer_out.txt (contract 0x5A = AMX BF16, 0x0C = FP32 AVX-512; the "T=" field is threads).
- mixbench.c: Modular-AI 17-paper engine (bcir_17p_core.c etc., built with the study's own gcc flags, AVX2 FP32) against BCIR runtime/c and runtime/cpp. Args: d layers heads ff pattern(g=GDN-2, m=MLA, i=LinOSS-IM; repeats per layer) ffn(0 MoE, 2 dense) seq steps threads. Results: mixbench_out.txt.
Plan doc: "BCIR architecture bake-off plan" (Claude Doc).
