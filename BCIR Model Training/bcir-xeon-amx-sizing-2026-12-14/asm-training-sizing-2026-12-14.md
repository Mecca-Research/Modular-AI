# Assembly-level model training on the cloud Xeon: sizing and a first experiment

Written 2026-12-14. Sources: `alesha-pro/llm.asm` at a0c0421; BCIR `main` at 1fe2060 (after #843); Modular-AI `main` at 2f99e5d (after #237, #238, #239). Every number is marked **M** (measured by me on this host today) or **E** (estimate, with its assumptions). Nothing was pushed or posted. The probe and bench sources are in `asm-training-probe/` next to this file.

## Bottom line

1. **The host has changed, and that matters more than C versus assembly.** Today's session runs on a 4-core Intel Xeon 6 (family 6, model 173, Granite Rapids) with AVX-512, AVX-512 FP16/BF16 and **AMX** (BF16 and INT8 tiles), 15 GiB RAM. Most merged studies ran on a 2-vCPU Haswell-EP (AVX2 only, 7.8 GiB). A few ran on other hosts (Xeon 6985P-C, Sapphire Rapids, Xeon 8573C, EPYC 9V74). The cloud machine is not fixed, so every run needs a host fingerprint, and sizing has to be per host.
2. **BCIR's existing C trainer already uses AMX, and on this host it is fast.** `bcir_decoder_train.c` under the BF16 contract trains a 325M dense Llama/SwiGLU model at **808 tok/s (M)** on 4 cores, about **1.58 TFLOP/s effective (M)**. Under FP32 AVX-512 the same model runs 203 tok/s. For comparison, the Haswell host trained a 10M model at 356 tok/s and a 200M model at 31-36 tok/s.
3. **Hand-written assembly has real but bounded headroom.** The C AMX GEMMs reach 11-25% of the measured AMX peak, and the trainer spends roughly 40-50% of its time outside GEMMs. A tuned path (pre-packed BF16 weights, tile-resident accumulation, fused element-wise steps) could plausibly reach **3-6.5 TFLOP/s effective (E)**, about 2.5-4x today's trainer. On FP32 AVX-512, the C GEMMs already reach 55-65% of peak, so assembly gains there are about 1.3-1.5x (E).
4. **Largest model, compute-optimal (20 tokens per parameter), on this host:** about **33M in 24 hours and 87M in a week with today's C + AMX (M-based)**, rising to about **54M per day and 140-180M per week with tuned assembly (E)**. For one pass over a fixed 100M-token corpus the limits are much larger: about 216M per day today, and memory (about 600M with FP32 AdamW in 15 GiB) becomes the cap first.
5. **BCIR cannot emit assembly kernels yet.** "ROP" in BCIR is Registry-Oriented Programming, a RID-addressed declarative form with no registers by design. Its macro-assembly step (MC3, "ROP v2 registry assembly") is open, the assembler is "missing / correctly gated", and native x86 instruction selection and register allocation are deferred (option D in the feasibility note is rejected). The working route today is hand-written NASM/GAS kernels, or C with verbatim inline asm (the ASM1 edge), linked into the existing trainer.

## 1. What llm.asm is, and what carries over to training

llm.asm is more than an inference engine. It has seven parts; two matter here:

- **`03-minigpt-train/`**: a complete from-scratch trainer in pure NASM (about 9,700 lines, 33.9 KB binary, no libc). Llama-style FP32 model (RMSNorm, RoPE, causal MHA, SwiGLU, untied head), full analytical backward pass, AdamW with clipping and warmup/cosine schedule, resumable checkpoints. Gradients match PyTorch CPU on all 21 tensors (worst max abs diff 3.35e-8, cosine 1.0) and runs are bit-exact across 1-24 threads. Its reported result: a 2.68M-parameter model at 27,662 tok/s on 24 EPYC 7642 threads, reaching val loss 1.51 on TinyShakespeare in about 4 minutes. That is roughly 0.44 TFLOP/s by the 6N rule.
- **`01-qwen3-inference/` and `00-engine/`**: CPU inference (AVX2) and bare-metal GPU inference with hand-assembled Ampere SASS. These are inference only; nothing in the GPU path does backward passes.

**Reusable for BCIR training:** the zero-libc thread pool (clone + futex, cache-line-isolated completion slots); deterministic partitioning over disjoint output tiles, which gives bit-exact results at any thread count (the same property BCIR's pool already enforces); the 6x16 AVX2 SGEMM micro-kernel structure (12 YMM accumulators, NN/TN/NT layouts); and the backward kernels for RMSNorm, RoPE, MHA, SwiGLU, cross-entropy and AdamW as worked examples. It is MIT licensed.

**Not reusable as is:** AVX2 and FP32 only (no AVX-512, no AMX, no BF16); byte vocabulary of at most 256; attention stores the full B x H x T x T probability matrix; one fixed model shape with none of BCIR's mixers (GDN-2, MLA, MoE). Its SGEMM is the part BCIR's C already does better on this host.

## 2. BCIR's assembly-related machinery today

From `docs/BCIR_MACHINE_CODE_HAL_ISA_AUDIT.md`, `docs/research/BCIR_NATIVE_BACKEND_FEASIBILITY.md`, `bcir/frontends/rop.py` and `bcir/codegen/`:

| Piece | State | Use for training kernels |
| --- | --- | --- |
| ROP front end (`rop.py`) | Landed: `module { resource ... phase { claim ... } }` lowered to BCIR claims | Describes data movement and phases, not instructions or registers |
| ROP v2 macro assembly (MC3) | **Open**: constants, immediates, offsets/strides, macros/includes, BSP names | Would be the natural way to generate kernel variants; not usable yet |
| Assembler (text to machine code) | **Missing, gated** (G1-G4 unmet) | None |
| Native ISel, register allocation, scheduling, encoding (MC10) | **Deferred**; general x86-64 native objects rejected | None |
| Inline asm edge (ASM1) | Landed: inline asm passes through C emission verbatim | Usable today to embed hand-written kernels |
| Object emission | Through `llc` or clang | Usable: link hand-written `.o` files |
| C tensor runtime (`bcir_tensor.c`) | Landed: FP32 v1/v2/v3 GEMMs (AVX2 6x16, AVX-512 8x48 register blocks), a BF16 AMX GEMM held bit-exact to a portable twin, BF16 pre-packed panels, deterministic pool | The baseline; also the place to plug an assembly GEMM (the trainer's `provider.mm` hook) |
| C trainer (`bcir_decoder_train.c`) | Landed: dense Llama/SwiGLU, FP32/KBLOCK/BF16 contracts, layer recompute | The end-to-end harness |

So the readiness answer: BCIR has the runtime, the contracts and the hook to adopt assembly kernels, but not the generator. A fixed, small kernel family (one GEMM shape class, one ISA) fits the feasibility note's G3 gate for a bounded finite-table emitter, which makes it a reasonable first MC3 target later.

## 3. This host, measured

| Item | Value | How |
| --- | --- | --- |
| CPU | Intel Xeon 6 (model 173), 4 vCPUs, 1 thread per core, KVM | lscpu (M) |
| Caches per core | L1d 48 KiB, L2 2 MiB; L3 reported as 504 MiB, shared with other tenants | sysfs (M) |
| RAM | 15 GiB, no swap | free (M) |
| Clock | about 3.8 GHz on one core | dependent imul chain (M) |
| FP32 FMA peak, AVX2 | 119 GFLOP/s per core; 434-485 on 4 cores | (M) |
| FP32 FMA peak, AVX-512 | 217-225 GFLOP/s per core; 797-873 on 4 cores | (M) |
| **AMX BF16 peak** | **3.28 TFLOP/s per core; 13.0 TFLOP/s on 4 cores** | TDPBF16PS loop (M) |
| AMX INT8 peak | 5.65 TOPS per core; 25.4 on 4 cores | TDPBSSD loop (M) |
| Read bandwidth, 1 core | L1 about 250 GB/s (a lower bound, my loop is latency-limited); L2 130-175; past 2 MiB 23-28; DRAM about 14 | AVX-512 sweep (M) |
| Read bandwidth, 4 cores | L1 910-960; L2 630-665; 8-128 MiB total about 92-102; DRAM about 51-56 (read-modify-write 78-84) | (M) |
| Hardware counters | **None**: the VM exposes no CPU PMU (no `arch_perfmon`; only software, tracepoint and breakpoint events) | (M) |

The usable L3 share behaves like roughly 100-128 MiB before bandwidth falls to DRAM level, but it is shared and can change. The roofline consequence: at 13 TFLOP/s and about 55 GB/s from DRAM, a kernel needs about 240 FLOP per DRAM byte to be compute-bound, so GEMM blocking has to keep panels in the 2 MiB L2.

### BCIR C GEMMs on this host (M, GFLOP/s)

| Shape (m x n x k) | FP32 kblock 1 core | FP32 kblock 4 cores | AMX BF16 1 core | AMX BF16 4 cores |
| --- | ---: | ---: | ---: | ---: |
| 1024 x 1024 x 1024 | 132 | 513 | 818 | 2,646 |
| 1024 x 4096 x 1024 | 127 | 475 | 835 | 3,089 |
| A transposed (weight adjoint), 1024 cubed | 99 | **249** | 693 | 2,307 |
| B transposed, k 4096 | 133 | 518 | 688 | 2,602 |
| 256 x 1024 x 1024 | 147 | 452 | 605 | 1,460 |

FP32 reaches 55-65% of the AVX-512 peak except the weight-adjoint shape (about 30%). AMX reaches 18-25% of peak on one core and 11-24% on four. The AMX figures include packing FP32 operands into BF16 tiles on every call.

### BCIR C trainer on this host (M)

Dense Llama/SwiGLU, vocab 8192, untied head, batch 8 x 256 tokens, 4 threads, random tokens (speed only).

| Parameters | FP32 AVX-512 (KBLOCK) | AMX BF16 | Effective TFLOP/s (6N, AMX) | Memory |
| ---: | ---: | ---: | ---: | ---: |
| 17M | 3,838 tok/s | 10,643 tok/s | 1.08 | 0.85 GiB |
| 60M | 1,114 | 3,769 | 1.36 | 2.2 GiB |
| 98M | 657 | 2,451 | 1.43 | 3.2 GiB |
| 325M | 203 | 808 | 1.58 | 9.0 GiB |

The 6N figure counts embedding parameters too, so true FLOPs are a little lower for the small models. At 325M the trainer runs at about 12% of the AMX peak while its GEMMs alone run at 18-24%, so roughly 40-50% of step time is outside GEMMs (packing, attention, norms, SwiGLU, loss, AdamW, synchronization).

## 4. Headroom from hand-tuned assembly (E)

| Path | Today (M) | Plausible tuned (E) | What gets it there |
| --- | --- | --- | --- |
| FP32 AVX-512 GEMM | 55-65% of peak; 30% for weight adjoints | 75-85% | 14x32 or 8x48 ZMM register tiles, packed panels sized for L2, software prefetch, a dedicated transposed-A kernel |
| AMX BF16 GEMM | 11-25% of peak | 45-70% | Weights stored once as BF16 tiles (the existing BF16-PANELS layout), C tiles kept resident across all of K, double-buffered tile loads, L2-sized panels, no per-call conversion |
| Non-GEMM work | about 40-50% of step time | 15-25% | Fuse RMSNorm, RoPE, SwiGLU and residual adds into GEMM prologues and epilogues; keep the activation stream in L2; BF16 activations |
| Whole trainer, AMX | 1.4-1.6 TFLOP/s | **3-6.5 TFLOP/s** (planning value 4) | The three rows together |

The ceiling logic: even infinitely fast GEMMs would only about double today's trainer, because of the non-GEMM share. That is why the first experiment below covers a fused linear layer, not a bare GEMM.

## 5. Largest model per time budget on this host

Assumptions: compute per token = 6N (attention adds about 10-40% more at contexts of 1-2K tokens and is ignored here); effective rate R as in the row label; "compute-optimal" means 20 tokens per parameter, so N = sqrt(R x t / 120). Rows marked M use a measured rate; rows marked E use an estimated one.

### Compute-optimal (20 tokens per parameter): largest model / tokens seen

| Rate | 1 hour | 8 hours | 24 hours | 7 days | 30 days |
| --- | --- | --- | --- | --- | --- |
| Old Haswell host, C FP32 (45 GFLOP/s, M) | 1.2M / 25M | 3.3M / 66M | 5.7M / 114M | 15M / 0.30B | 31M / 0.62B |
| This host, C FP32 AVX-512 (0.40 TFLOP/s, M) | 3.5M / 69M | 9.8M / 0.20B | 17M / 0.34B | 45M / 0.90B | 93M / 1.9B |
| **This host, C + AMX (1.5 TFLOP/s, M)** | 6.7M / 0.13B | 19M / 0.38B | **33M / 0.66B** | **87M / 1.7B** | 180M / 3.6B |
| This host, tuned asm AMX (4 TFLOP/s, E) | 11M / 0.22B | 31M / 0.62B | 54M / 1.1B | 142M / 2.8B | 294M / 5.9B |
| This host, stretch (6.5 TFLOP/s, E) | 14M / 0.28B | 40M / 0.79B | 68M / 1.4B | 181M / 3.6B | 375M / 7.5B |

### One pass over a fixed 100M-token corpus (the curated set's size): largest model

| Rate | 8 hours | 24 hours | 7 days |
| --- | --- | --- | --- |
| C + AMX (1.5 TFLOP/s, M) | 72M | 216M | memory-bound (about 600M) |
| Tuned asm AMX (4 TFLOP/s, E) | 192M | 576M | memory-bound |

### Memory cap (E, from the 325M measurement)

FP32 weights, gradients and two AdamW moments take 16 bytes per parameter, plus activations. In 15 GiB that allows about 600M with layer recompute; with BF16 moments (as in AdaBF16) about 1B. The old 7.8 GiB host capped near 300M in RAM; the 600M runs there used out-of-core HAM storage, where cold reads ran at 0.07-0.09 GB/s.

## 6. First experiment: one fused linear layer, C versus assembly

**Goal:** measure, on one kernel, how much hand-written assembly gains over BCIR's C on this host, and whether it stays inside BCIR's bit-exact contracts.

**Kernel:** the SwiGLU block's projections at the 98M and 325M shapes (rows = 2,048 tokens; d = 768 to ff = 2,048, and d = 1,024 to ff = 2,816): forward Y = X W, backward dX = dY W^T and dW = X^T dY, with the SiLU-gate multiply fused into the forward epilogue and its derivative into the backward prologue.

**Arms, same harness and inputs:**
1. C FP32 kblock (`bcir_tensor_mm_kblock_pool`) and C AMX BF16 (`bcir_tensor_mm_bf16_group_pool` with panels): today's baselines.
2. Assembly AVX-512 FP32: ZMM register-tiled micro-kernel (8x48 to match the v3 contract's block order, so results can be bit-exact), plus a dedicated transposed-A kernel for dW.
3. Assembly AMX BF16: weights pre-packed once as BF16 tiles, 2x2 C tiles resident over all of K, double-buffered A/B tile loads, panels sized to the 2 MiB L2, epilogue fused. Held to the BF16 contract's accumulation order so it can be admitted bit for bit; otherwise it runs as its own contract.

Write the kernels in NASM (or GAS) as standalone objects, called through the trainer's `provider.mm` hook. llm.asm's pool and tile-partitioning scheme is a usable template. Leave MC3 macro generation for after the hand-written kernel proves out; the block sizes then become the macro parameters.

**Metrics to log per run:**
- Host fingerprint: lscpu model, flags (AVX-512, AMX), cache sizes, RAM, and the probe's measured FMA and AMX peaks for that session.
- Per kernel call: median and spread of time over at least 20 calls; achieved GFLOP/s and percent of the session's measured peak; bytes moved per level by the blocking model and the resulting FLOP-per-byte; bit-exact flag against the contract, and max absolute error and ULP against an FP64 reference.
- Cache behaviour: hardware miss counters are not available on this VM, so use proxies: sweep the panel sizes across the 48 KiB, 2 MiB and roughly 100 MiB boundaries and record where throughput falls. Log real L1, L2 and LLC misses with `perf` whenever a host with a PMU turns up.
- End to end (step 2, after the kernel wins): plug the winning kernel into the 98M trainer and log tok/s, effective TFLOP/s, peak memory, and the loss curve on real data (for example 20M tokens of WikiText plus their corpus), same seed as the C run. The loss curves must match the C run within the contract (bit-exact) or within a stated tolerance.

**Success criteria (E):** the AMX arm reaches at least 40% of the measured AMX peak on the 2,048 x 2,816 x 1,024 shapes, and the end-to-end 98M step is at least 1.8x faster than today's 2,451 tok/s.

## 7. Notes for the research write-up

- Report every result with its host fingerprint; effective training FLOP rate differs by about 35-40x between the old Haswell host (38.5 GFLOP/s at 200M) and this one (1.58 TFLOP/s at 325M).
- The bigger lever on this host was choosing AMX BF16 over FP32 (about 2.8-4x end to end, measured, growing with model size). Assembly is the next lever on top of that, not a substitute.
- If the next session lands on a host without AMX, the FP32 AVX-512 or AVX2 rows apply, and the probe will say which.
