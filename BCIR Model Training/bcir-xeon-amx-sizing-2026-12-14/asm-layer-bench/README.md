# One BCIR layer in hand-written assembly vs BCIR's C (2026-12-14)

**Short answer:** with both sides measured fairly, hand-written x86 assembly did **not** beat BCIR's C.
Every output of the assembly version is **bit-identical** to BCIR's C (max difference 0), but a full
forward + backward step of the SwiGLU block ran at **0.92x** (98M) and **0.87x** (325M) of the C trainer's speed.
Extending assembly to more layers is not worth it now; the wins left in this block are C-level changes (below).

## What was compared

The layer is the SwiGLU feed-forward block of `runtime/c/bcir_decoder_train.c` (BF16-PANELS path, the
"fused linear layer" named first in `asm-training-sizing-2026-12-14.md`):

- forward: `gate = X Wg^T`, `up = X Wu^T` (one grouped GEMM), `hidden = silu(gate) * up` written as bf16 A and B panels, `y = hidden Wd^T`
- backward: `dh = dy Wd`, `dWd = dy^T hidden`, the SwiGLU VJP written as A and A^T panels, `dX = dg Wg + du Wu`, `dWg = dg^T X`, `dWu = du^T X`

All under BCIR's NDT-BF16 contract (bf16 operands rounded to nearest even, subnormals to zero, 32-deep blocks per AMX TDPBF16PS, fp32 accumulate) and BCIR's v2 exp/sigmoid.

Three arms, same inputs (`bench.c`):

| arm | what it is |
|---|---|
| C-trainer | BCIR's own entries called exactly as the trainer calls them (`bcir_tensor_mm_group_variant_pool`, `bcir_tensor_silu_mul_panels_pool`, `bcir_tensor_swiglu_backward_panels_pool`); operands packed inside each call |
| C-prepacked | the same C entries, with every operand handed over as a ready bf16 panel (packing not timed); shows what packing costs C |
| ASM | `swiglu_amx.asm` (NASM): AMX GEMM region kernel (2x2 C tiles resident over K), 4 AVX-512 packs, and both SwiGLU steps fused into GEMM epilogues; weights packed once per step (that time is counted) |

## Host

Intel Xeon 6 (family 6 model 173), 4 vCPU at 2.3 GHz under KVM, AVX-512 (F/BW/VL/BF16/FP16/VNNI) and AMX (TILE/BF16/INT8),
48 KiB L1d and 2 MiB L2 per core, 15 GiB RAM (`logs/lscpu.txt`). AMX was present and used by both sides. 4 threads, n = 2048 tokens.

## Results (median of 3 rounds of 20 timed reps each; each arm in its own process)

| shape | arm | forward | backward | step (fwd+bwd) |
|---|---|---|---|---|
| 98M (d 768, f 2048) | C-trainer | 6.99 ms (2.77 TF/s) | 14.87 ms (2.60 TF/s) | 21.9 ms |
| | C-prepacked | 5.72 ms (3.38 TF/s) | 12.89 ms (3.00 TF/s) | 18.6 ms + packs |
| | ASM | 8.09 ms (2.39 TF/s) | 14.35 ms (2.69 TF/s) | 23.7 ms incl. 1.31 ms weight packs |
| | ASM vs C-trainer | 0.86x | 1.04x | **0.92x** |
| 325M (d 1024, f 2816) | C-trainer | 11.86 ms (2.99 TF/s) | 24.74 ms (2.87 TF/s) | 36.6 ms |
| | C-prepacked | 10.42 ms (3.40 TF/s) | 22.40 ms (3.16 TF/s) | 32.8 ms + packs |
| | ASM | 14.36 ms (2.47 TF/s) | 25.05 ms (2.83 TF/s) | 42.2 ms incl. 2.75 ms weight packs |
| | ASM vs C-trainer | 0.83x | 0.99x | **0.87x** |

FLOPs counted: forward 6·n·d·f, backward 12·n·d·f. Run-to-run spread is about ±5% (p10-p90 in the logs).

**Numerical match:** all 13 outputs (gate, up, hidden A/B panels, y, dg A/A^T, du A/A^T, dX, dWg, dWu, dWd) are bit-identical
to the C-trainer at both shapes; max abs difference 0. The packs were also checked against scalar references on
inputs with subnormals, NaN, infinity and 3.4e38.

### Where the time goes (98M, ms per step, `stages` lines in the logs)

| stage | C-trainer | ASM |
|---|---|---|
| gate+up GEMM | 3.6 | 3.8 without its epilogue |
| silu(gate)*up into panels | 1.3-1.5 (separate pass) | 1.2-1.8 (fused epilogue) |
| down GEMM | 1.9 | 2.0 |
| dh + dWd GEMMs | 3.5-3.9 | 3.0 without the epilogue |
| SwiGLU VJP into panels | 2.1-2.4 (separate pass) | 2.6-3.3 (fused epilogue) |
| dX + dWg + dWu GEMMs | 8.0-8.8 | 7.4-7.9 |
| packing X, dy, weights | inside the calls | 0.6 + 0.5 + 1.3 |

So the hand-written GEMM is at parity with BCIR's C kernel (both reach 3.0-4.3 TF/s per GEMM, about 25-33% of the
13 TF/s 4-core AMX peak measured in the sizing note). The fused epilogues did not beat BCIR's separate vectorized passes:
they run while the AMX unit waits, they read gate/up from memory in short strided rows, and the bf16 panel writes are
half cache lines. `logs/c_gemm_alone_*.txt` (`c-alone/iso.c`) shows BCIR's C GEMM alone at the block's exact shapes: 2.7-3.9 TF/s.

## What did not work and what did

- First runs showed assembly 2.5-3x faster. That was a harness bug, caught before reporting: the assembly thread pool pinned the
  main thread to CPU 0 before BCIR's pool was created, so BCIR's workers inherited the pin and all ran on one core. Fixed by creating
  BCIR's pool first; all numbers above are after the fix. The earlier probes in `asm-training-probe/` do not pin threads, so the
  sizing note's numbers are not affected.
- BCIR must be built with its own manifest flags (`-O3 -ffp-contract=off -fno-math-errno`). Built with `-march=native` and no
  `-ffp-contract=off`, GCC fuses multiply-adds in the SiLU/VJP code and 3-73 elements per output differ by 1 bf16 ulp. The earlier
  sizing probes used that build; it changes timings little but it is not the contract build.
- Tuning that helped the assembly: depth chunk 32 tiles (whole K) and 512x256 blocks (+15-20%), keeping dh in a per-block 32x32 scratch
  instead of a full buffer (-1 ms bwd), and prefetching the next block's gate/up rows during the GEMM (-1 ms bwd). Tile load order made no difference.

## Verdict

Not worth extending hand assembly to more layers now. BCIR's C AMX kernel is already as fast as a hand-scheduled one, and assembly
adds a second implementation to keep bit-exact. The measurable wins in this block are in C:

1. **Pack weights once per step and reuse the panels** in forward and backward: with every operand prepacked the C step is 10-15%
   faster (98M 18.6 vs 21.9 ms, 325M 32.8 vs 36.6 ms). Counting one weight pack per step (1.3 and 2.75 ms here) leaves a net gain
   of roughly 3-9%, so this is modest.
2. **The SiLU and VJP passes are 14-18% of the block** (3.4-3.9 ms at 98M, 5.2-5.8 ms at 325M). Fusing them pays only if the AMX unit keeps running, e.g. by
   doing the activation inside the next GEMM's A pack rather than in the producing GEMM's epilogue.
3. **GEMMs run at 25-33% of AMX peak**; the next lever is the kernel's blocking (more C tiles per A/B load, B reuse across rows), which
   can be tried in C with intrinsics first.

## Files

- `swiglu_amx.asm` - the assembly layer (NASM, x86-64 SysV, AMX + AVX-512)
- `bench.c` - harness: arms, bit-exact comparison, unit checks, timing and stage breakdown
- `build.sh` - build commands (BCIR's `bcir_tensor.c` with its manifest flags)
- `c-alone/` - BCIR's C GEMM alone at the block's shapes
- `logs/` - final runs (`final_<shape>_<arm>_r<round>.txt`), C GEMM-alone runs, `lscpu`

Code was built against a read-only scratch clone of Mecca-Research/BCIR main (1fe2060); nothing was pushed or changed in the repo.
