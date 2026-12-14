# BCIR-MPA: Multiple-Precision Arithmetic Architecture & Empirical Benchmark Study (MPA-1 through MPA-8)

Complete reproducible empirical archive evaluating the **5-level BCIR-MPA architecture (L1–L5)** and **roadmap milestones MPA-0 through MPA-7** across all **8 proposed experiments (MPA-1..MPA-8)**.

## Reproducing the Study
Stages 0–4 link directly against BCIR's C11/C++23 runtime (`runtime/c/bcir_mpa.c`, `runtime/c/bcir_dma.c`, `runtime/cpp/bcir_static_memory.cpp`) and import `bcir.kbcir.mpa` from the companion **BCIR** repository (`Mecca-Research/Binary-Correspondence-Intermediate-Representation`, **PR #843** / branch `feat/bcir-mpa-architecture`).

```bash
export BCIR_ROOT=/path/to/Binary-Correspondence-Intermediate-Representation
python3 src/stage0_mpa_verify.py
python3 src/stage1_mpa1_and_mpa4_mul_ntt_cyclotomic.py
python3 src/stage2_mpa2_and_mpa6_exact_linalg_ham.py
python3 src/stage3_mpa3_and_mpa8_f4_groebner_rewrites.py
python3 src/stage4_mpa5_and_mpa7_adaptive_ladder_g5_pareto.py
python3 src/stage5_figures_and_manifest.py
```

If `BCIR_ROOT` is unset, `src/mpa_study_common.py` automatically searches for a sibling `Binary-Correspondence-Intermediate-Representation` checkout next to `Modular-AI`. System dependencies: `gcc`, `g++` (C++23), `libgmp-dev`, `libmpfr-dev`, `libflint-dev`, and Python packages `numpy`, `matplotlib`, `sympy`.

## System & Reference Toolchain
- **Host CPU:** `Intel(R) Xeon(R) CPU @ 2.30GHz` (`2` vCPUs, `Linux-6.18.65-x86_64-with-glibc2.39`)
- **BCIR Native Units Linked Directly:**
  - `runtime/c/bcir_mpa.c` (pure ISO C11, zero-heap, zero-recursion, `bcir-cc` R1–R18 clean, Clang 18 & 23 `--analyze` clean, Clang 23 ASan+LSan+UBSan verified)
  - `runtime/c/bcir_dma.c` (freestanding strided-view DMA descriptor compiler)
  - `runtime/cpp/bcir_static_memory.cpp` (C++23 lifetime-aware static-memory solver behind C ABI)
- **External Reference Libraries Benchmarked Head-to-Head:**
  - **GMP 6.3.0** (`mpz_mul`)
  - **MPFR 4.2.1** (128-bit correctly rounded pivoted LU; forward error computed in 256-bit MPFR against exact FLINT `fmpq_t` before `double` conversion)
  - **FLINT 3.0.1** (`fmpz_mul`, `fmpq_mat_solve_fmpz_mat_{fraction_free,multi_mod,dixon,auto}`, native Arb certified balls `arb_mat_solve_lu` and `acb_dft_convol`)
  - **SymPy 1.12** (`groebner` over `QQ`, `grevlex`)

## Headline Findings (MPA-1 through MPA-8)
1. **MPA-1 (Integer Multiplication & NTT Crossovers, `64..65,536` bits):**
   - 100% bit-exact parity (`Schoolbook == Karatsuba == Toom-3 == 3-Prime NTT+CRT == GMP == FLINT`) across all 10 bit widths.
   - Measured portable-C11 crossovers on Haswell AVX2: Karatsuba beats Schoolbook at **4096 bits** and Toom-3 beats Karatsuba at **8192 bits** (`1342.1 µs` vs `4138.4 µs` Schoolbook at 65,536 bits, `3.08x`). Portable 3-prime scalar-`%` NTT+CRT does not beat Toom-3 within `65,536` bits because 64-bit hardware division (`%`) dominates butterfly cost without Montgomery/Barrett reduction — proving why crossovers must be empirically hardware-calibrated rather than imported from textbooks.
   - Honest comparison: GMP 6.3.0 (`151.1 µs`) and FLINT 3.0.1 (`191.3 µs`) hand-tuned AVX2/BMI2 assembly (`mulx`/`adcx`/`adox`) remain `8.9x` faster than portable C11 Toom-3 at 65,536 bits — validating the architectural strategy of using GMP/FLINT as reference backends while owning contracts, lifetime arenas, and verification in BCIR.
2. **MPA-2 (Exact Rational Linear Algebra vs FP32 / FP64 / MPFR / FLINT / Arb):**
   - 100% exact parity with FLINT `fmpq_mat_solve` across Hilbert (`n=4..14`), Vandermonde (`n=4..12`), Random Dense (`n=8..64`), Sparse Banded (`n=16..64`), and Unlucky-Prime Adversarial systems (`unlucky_skipped = 3` verified).
   - On random dense systems, BCIR Dixon p-adic beats Bareiss at **`n = 64`** and beats multi-prime LU+CRT at **`n = 8`** (FLINT Dixon beats FLINT `fflu` at **`n = 16`**). On Hilbert `n = 14`, BCIR Multi-Prime CRT (`130.7 µs`, `3` primes) edges out FLINT Auto (`131.5 µs`).
   - On Hilbert `n = 14` (`κ ≈ 4.32e+18`), FP64 LU exhibits a deceptively tiny Wilkinson backward residual (`6.90e-18`) while suffering **complete forward-error collapse (`1.16` = 116% error)** — proving residual alone cannot certify ill-conditioned solves. MPFR 128-bit evaluated directly at 256-bit precision against FLINT exact `fmpq_t` achieves `6.14e-22` true forward error on Hilbert `n=14`; FLINT/Arb `arb_mat_solve_lu` honestly fails to certify at 64-bit for `n >= 12` (`arb64_ok = 0`) and certifies exact rational containment (`arb_contains_fmpq = True`) with Euclidean L2 relative radius `sqrt(sum(r_i^2))/||x||_2 = 2.26e-05` at 128-bit and `6.63e-44` at 256-bit.
3. **MPA-3 (Modified Buchberger / F4 / F5 + C11 Modular RREF vs SymPy):**
   - Exact reduced monic `grevlex` Gröbner basis equality + two-way ideal equivalence certificate (including verified reverse ideal containment) across all 6 benchmarks (`Cyclic-3`, `Katsura-3`, `Sparse_Quadrics_4v`, `BCIR_Plucker_G24`, `Cyclic-4`, `Katsura-4`).
   - Offloading Macaulay `F_p` elimination to C11 `bcir_mpa_f4_reduce_modp` with multi-prime CRT+Farey eliminates rational coefficient swell (`Katsura-4` and `Cyclic-4`) and keeps C11 RREF at `0.17 ms` on `Katsura-4` (while Python symbolic preprocessing remains the bottleneck vs SymPy's compiled sparse algebra).
4. **MPA-4 (Cyclotomic Fields `Q(ζ_n)` vs Finite-Field NTT vs FP64 FFT & Arb `acb_t`):**
   - At 25-bit signed coefficients (`n = 32..256`), FP64 FFT loses integer exactness on `17/32` up to `245/256` output slots (`max_abs_err = 70.0`) while BCIR 3-prime NTT+CRT remains 100% exact (`0/256` wrong, `259.3 µs` at `n=256`, `6.64x` faster than FLINT/Arb `acb_dft_convol(128)` at `1722.9 µs`) and FLINT/Arb 128-bit certifies tight balls containing exact truth.
   - Confirmed hypothesis: finite-field NTT wins decisively for exact convolution, while exact `Q(ζ_n)` arithmetic scales quadratically with `φ(n)` (`6.03x` slower than Python NTT at `n=64`) and serves specialized symbolic identities.
5. **MPA-5 (Adaptive Precision Ladder & Input-Uncertainty Separation):**
   - Using directly measured C latencies across all rungs (including native C `fp32_lu_solve` and `fp64_lu_solve`) and L2 Euclidean Arb radius bounds, escalating only when required achieves **`51x–187x`** speedups over always-exact solving on well/moderately conditioned systems (`well_cond_8`: `fp64_lu` at `0.41 µs`; `hilbert_6`: `fp64_lu` at `0.27 µs`), escalates to `arb128_ball` at `κ = 10¹⁰–10¹⁶` and `bcir_exact_crt` on `hilbert_14` (`κ = 4.3e+18`), while halting escalation once input uncertainty (`δ = 10⁻³`) dominates (`well_cond_8` selects `fp32_lu` at measured `0.39 µs`, `197x` faster than always-exact).
6. **MPA-6 (Memory-Aware & HAM-Tiered Elimination with `bcir_static_memory.cpp` + `bcir_dma.c` + `O_DIRECT`):**
   - Modeling every full-solve buffer (persistent CRT accumulators at runtime `n_primes+4` capacity, rational output arrays, per-prime elimination tiles, periodic Farey + exact `A*x == b` verification scratch, and 4096-aligned certificate serialization), C++23 static-memory lifetime scheduling (`bcir_sm_incumbent`) matches both the G26 lower bound and C11 single-arena reuse (`605.3 KiB` planned & `605.3 KiB` measured arena vs `1630.3 KiB` unrestricted at `n=80, P=40`, a **`2.69x`** full-solve working-memory reduction, `37.1%` of unrestricted), with `bcir_dma.c` coalescing each matrix transfer to `1` admitted DMA descriptor.
   - Honest full-solve HAM trade-off: Mode C performs and times full `O_DIRECT` write/poison/read staging (`pwrite_all`/`pread_all` with full transfer verification) **plus** complete Garner CRT accumulation, Farey rational reconstruction, exact `A*x == b` verification, limb-for-limb reference parity, and serialized certificate checkpointing — tracking simultaneous live DRAM peaks across solve+verify and checkpoint phases (`28.2 KiB` at `n=16` up to `633.6 KiB` at `n=80`, including output limbs and `O_DIRECT` tile) while incurring real disk I/O overhead (`91.8%` of runtime at `n=16` dropping to `34.5%` at `n=80`, `1.53x` total slowdown vs in-RAM arena reuse at `n=80`), confirming HAM streaming pays off specifically when working sets exceed DRAM budgets and compute amortizes `O(n²)` I/O.
7. **MPA-7 (Joint G5 Graph-Aware Precision + BCIR-MPA Pareto Optimization):**
   - On large-offset RMSNorm variance (`x_i = 10⁴ + d_i`), naive one-pass BF16 and FP32 suffer `100%` catastrophic cancellation (`rel_err = 1.00`); shifted reformulation in FP32 slashes error `158376x` to `6.31e-06`, while under the strict `10⁻⁶` contract `selected = fp64_onepass` (`err = 2.72e-08`, `12.3 µs`) and `fp64_reformulated_shift` reaches `3.17e-14` (`24.8 µs`).
   - On fixed-budget G5 graphs (`depth=8, width=8`, identical exact output and exact-dyadic operator weights with all coefficients and ops strictly rounded to active precision), high-fanout reconvergent diamonds amplify rounding error **`52.1x`** in BF16 (`8.33e-03 → 4.34e-01`) and **`7.3x`** in FP32 (`6.78e-08 → 4.95e-07`) relative to linear chains (binary trees at `8.48e-03` BF16 / `1.76e-08` FP32); G5+MPA graph-aware hub promotion slashes reconvergent-diamond error to `3.66e-15` (`1.4e+08x` below uniform FP32) while keeping low-sensitivity chains in BF16 and binary trees in FP32.
   - On near-tied MoE routing (`Δ = 10⁻⁶`), BF16 flips top-2 routing (`preserved=False`) while FP32/FP64 (`preserved=True`) satisfy the Farey separation bound `2ε < 1/(bd)`.
8. **MPA-8 (Algebraic Rewrite Certification):**
   - Across 18 compiler/algebraic rewrites (10 valid, 8 subtle invalid), BCIR exact Gröbner certification achieves **`0/8` false certifications (0%)** and **`0/10` false rejections**, whereas small-grid (`6/8`), true binary32 random FP32 (`2/8`), and random FP64 (`1/8`) numerical tests all falsely certify subtle invalid rewrites.

## Artifact Inventory
- `src/`: `bcir_mpa_study_bench.c`, `mpa_study_common.py`, `stage0_mpa_verify.py`, `stage1_mpa1_and_mpa4_mul_ntt_cyclotomic.py`, `stage2_mpa2_and_mpa6_exact_linalg_ham.py`, `stage3_mpa3_and_mpa8_f4_groebner_rewrites.py`, `stage4_mpa5_and_mpa7_adaptive_ladder_g5_pareto.py`, `stage5_figures_and_manifest.py`
- `results/`: `stage0_verify.json`, `stage1_mpa1_mpa4.json`, `stage2_mpa2_mpa6.json`, `stage3_mpa3_mpa8.json`, `stage4_mpa5_mpa7.json`
- `figures/`: `fig01` through `fig08` (300 DPI PNG)
- `MANIFEST.json`: SHA-256 digest of every tracked study file
