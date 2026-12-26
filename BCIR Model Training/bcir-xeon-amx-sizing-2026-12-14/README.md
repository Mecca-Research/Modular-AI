# Xeon AMX host: sizing, assembly check and AMX port development records (2026-12-14 to 2026-12-16)

Records of the work that set up the AMX path for the architecture bake-off, on the 4-core Xeon 6 cloud hosts
(family 6 models 173 and 207, AVX-512 and AMX BF16/INT8, 15 GiB). The engine code itself is in BCIR:
the AMX port of MIXER-EXT landed through BCIR PR #844 (`docs/research/BCIR_MIXER_EXT_AMX_PORT_2026-12-14.md`),
and the dense trainer is BCIR `runtime/c/bcir_decoder_train.c`.

| path | what it holds |
|---|---|
| `asm-training-sizing-2026-12-14.md` | sizing note: what this host can train with BCIR's C + AMX trainer versus hand-written assembly, per-day and per-week model sizes, and what BCIR's macro-assembly route can do today |
| `asm-training-probe/` | the host probes behind the note: clock and FMA peak, AMX BF16/INT8 peak, bandwidth by working-set size, BCIR GEMM variants and a trainer speed bench |
| `asm-layer-bench/` | one BCIR layer (the SwiGLU block of `bcir_decoder_train.c`) in hand-written AMX assembly against BCIR's C: bit-identical outputs, 0.92x (98M) and 0.87x (325M) of C's speed, so C stays the path |
| `bakeoff-probe/` | throughput probes for the bake-off plan: BCIR's dense trainer and the Modular-AI 17-paper engine on this host |
| `amx-port-dev/` | development tools and results from the MIXER-EXT AMX port: throughput grid (`extbench.c`, `grid*.txt`), numerics against the FP32 reference (`extcheck.c`, `numerics_*.txt`), thread-count bit-identity (`hashrun.c`), policy and KDA/GDN-2 diagnostics (`poldiag.c`, `diag2.c`, `cdmicro.c`), and the first Stage 0 gate run of 2026-12-16 (`stage0-gate/RESULTS.md`, with its stand-in BPE tokenizer `tok.json`) |

Each subfolder's README or header comment gives its build line. Paths in scripts are the ones used on the run
host. The port's two commits are in BCIR (`69129c4a`, `dbcaa9e2`), so their patch files are not repeated here.
