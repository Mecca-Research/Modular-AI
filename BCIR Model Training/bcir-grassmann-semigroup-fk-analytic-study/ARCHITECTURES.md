# BCIR Model Architectures Catalog (PR #257 KV Co-Design + PR #258 Grassmann / C0-Semigroup / Poisson / Hartley)

Complete architectural specifications, layer-by-layer mixer stacks, matched parameter counts, context-state byte budgets, mathematical equations, and Intel Xeon Haswell-EP macro-assembly registry bindings for all **12 model architectures** tested across `bcir-kv-hw-math-codesign-study` (PR #257) and `bcir-grassmann-semigroup-fk-analytic-study` (PR #258).

## 1. Summary Table Across All 12 Architectures

| Architecture | Study | Family | R0 Non-Emb (`4L, d=128`) | R0 `ff` | R0 4K F16 (KiB) | L1 Non-Emb (`6L, d=256`) | L1 Total (`V=4096`) | L1 `ff` | L1 4K F16 (MiB) | L1 4K FP32 (MiB) |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `A1_GQA_B0` | PR #257 (KV Co-Design Baseline) | Pure GQA Transformer | 738,432 | 352 | 4096.0 | 4,427,008 | 5,475,584 | 704 | 12.000 | 24.000 |
| `A2_GQA_WideHead` | PR #257 (KV Co-Design) | Wide-Head MQA/GQA | 738,432 | 352 | 4096.0 | 4,451,584 | 5,500,160 | 752 | 6.000 | 12.000 |
| `A3_MLA_Absorbed` | PR #257 (KV Co-Design) | Absorbed Multi-Head Latent Attention | 742,784 | 320 | 2304.0 | 4,452,352 | 5,500,928 | 640 | 6.750 | 13.500 |
| `A4_MTLA_s2` | PR #257 (KV Co-Design) | Multi-Token Stride-2 Latent Attention | 743,304 | 320 | 1152.0 | 4,453,900 | 5,502,476 | 640 | 3.375 | 6.750 |
| `A5_PyramidMLA` | PR #257 (KV Co-Design) | Pyramid-Rank Absorbed MLA | 742,784 | 320 | 2304.0 | 4,452,352 | 5,500,928 | 640 | 6.750 | 13.500 |
| `A6_MPK32_WideGQA` | PR #257 (KV Co-Design) | Kalman-Memory + WideGQA Hybrid | 730,892 | 320 | 2081.0 | 4,405,732 | 5,454,308 | 672 | 3.097 | 6.097 |
| `A7_CoDesign_Hybrid` | PR #257 (KV Co-Design) | MPK32 + GrassmannWedge + Absorbed MLA Hybrid | 747,692 | 304 | 1169.2 | 4,438,552 | 5,487,128 | 624 | 3.440 | 6.815 |
| `A6W_IsoKV` | PR #258 (Grassmannian A6W) | Iso-KV Grassmannian Wedge + A6 Hybrid | 745,286 | 320 | 2064.7 | 4,401,304 | 5,449,880 | 672 | 3.065 | 6.065 |
| `A6W_Triad` | PR #258 (Grassmannian A6W) | Balanced 3-Way Triad (New L1 Overall #1) | 741,516 | 304 | 1057.2 | 4,430,744 | 5,479,320 | 656 | 2.065 | 4.065 |
| `A6W_CSD_Semigroup` | PR #258 (C0-Semigroup / Trotter-Kato) | BCIR-CSD Lumer-Phillips Contractive Triad | 742,540 | 304 | 1057.2 | 4,433,816 | 5,482,392 | 656 | 2.065 | 4.065 |
| `A6W_Poisson_Kernel` | PR #258 (Zero-expf Spherical-Ball Poisson) | Zero-expf Harmonic Poisson Attention Triad | 741,518 | 304 | 1057.2 | 4,430,752 | 5,479,328 | 656 | 2.065 | 4.065 |
| `A6W_Hartley_Poisson` | PR #258 (Real-to-Real Hartley DHT + Cauchy-Poisson) | Spectral Hartley-Poisson Semigroup Triad | 739,340 | 336 | 1057.5 | 4,454,808 | 5,503,384 | 720 | 2.066 | 4.066 |

## 2. Exact Layer-by-Layer Topologies & Head Geometry

| Architecture | R0 Layer Stack (`L=4, d=128`) | L1 Layer Stack (`L=6, d=256`) | Attention / State Geometry | Key Architectural Property |
|---|---|---|---|---|
| `A1_GQA_B0` | `GQA -> GQA -> GQA -> GQA` | `GQA -> GQA -> GQA -> GQA -> GQA -> GQA` | `H=4`, `HKV=2`, `hd=64` | Standard RoPE (base=10000), SwiGLU FFN, Pre-RMSNorm FP64 (Rule P3) |
| `A2_GQA_WideHead` | `WideGQA -> WideGQA -> WideGQA -> WideGQA` | `WideGQA -> WideGQA -> WideGQA -> WideGQA -> WideGQA -> WideGQA` | `H=4`, `HKV=1`, `hd=64` | Single KV head (HKV=1, hd=64) halves L1 KV cache vs A1 while widening R0 head dim 2x (iso-KV at R0) |
| `A3_MLA_Absorbed` | `MLA_Abs -> MLA_Abs -> MLA_Abs -> MLA_Abs` | `MLA_Abs -> MLA_Abs -> MLA_Abs -> MLA_Abs -> MLA_Abs -> MLA_Abs` | `H=4`, `HKV=2`, `hd=64`, `dc=128`, `dr=16` | Uniform latent KV compression (dc=d/2) + decoupled RoPE key (dr=max(8, hd/4)), L1d-pinned absorbed decode |
| `A4_MTLA_s2` | `MTLA_s2 -> MTLA_s2 -> MTLA_s2 -> MTLA_s2` | `MTLA_s2 -> MTLA_s2 -> MTLA_s2 -> MTLA_s2 -> MTLA_s2 -> MTLA_s2` | `H=4`, `HKV=2`, `hd=64`, `dc=128`, `dr=16`, `stride=2` | Merges consecutive token pairs into 1/2 latent slots via learned gating w0 |
| `A5_PyramidMLA` | `MLA(dc=88) -> MLA(dc=72) -> MLA(dc=56) -> MLA(dc=40)` | `MLA(184) -> MLA(160) -> MLA(144) -> MLA(112) -> MLA(96) -> MLA(72)` | `H=4`, `HKV=2`, `hd=64`, `dc_pyr=[184, 160, 144, 112, 96, 72]`, `dr=16` | Funnel latent rank across depth (mean dc=d/2), higher capacity in early layers |
| `A6_MPK32_WideGQA` | `MPK32 -> WideGQA -> MPK32 -> WideGQA` | `MPK32 -> WideGQA -> MPK32 -> WideGQA -> MPK32 -> WideGQA` | `H=4`, `HKV=1`, `hd=64`, `mpk_slots=32` | Alternating O(1)-state 32-slot FP64-belief Kalman memory (KERN_11) + WideGQA |
| `A7_CoDesign_Hybrid` | `MPK32 -> MLA_Abs -> GrassmannWedge(R=22) -> MLA_Abs` | `MPK32 -> MLA_Abs -> GrassmannWedge(R=22) -> MLA_Abs -> MPK32 -> MLA_Abs` | `H=4`, `HKV=2`, `hd=64`, `dc=128`, `dr=16`, `mpk_slots=32`, `wedge_rank=22`, `bivectors=231` | O(1) MPK32 + GrassmannWedge (R=22) + Absorbed MLA (KERN_9/10); 68.8% R0 KV1-1K extrapolation |
| `A6W_IsoKV` | `MPK32 -> WideGQA -> GrassmannWedge(R=22) -> WideGQA` | `MPK32 -> WideGQA -> GrassmannWedge(R=22) -> WideGQA -> MPK32 -> WideGQA` | `H=4`, `HKV=1`, `hd=64`, `mpk_slots=32`, `wedge_rank=22`, `bivectors=231` | Iso-KV vs A6; preserves >=2 WideGQA layers at 4L (beats A6 across kv2/kv4/mqar8/mqar16/kv1_1024) |
| `A6W_Triad` | `MPK32 -> GrassmannWedge(R=22) -> WideGQA -> MPK32` | `MPK32 -> GrassmannWedge(R=22) -> WideGQA -> MPK32 -> GrassmannWedge(R=22) -> WideGQA` | `H=4`, `HKV=1`, `hd=64`, `mpk_slots=32`, `wedge_rank=22`, `bivectors=231` | Repeating [MPK32, GrassmannWedge, WideGQA] triad (l%3); 2.065 MiB 4K F16 (-82.8% vs A1), 0.377 MiB Q2_DHT (31.8x vs A1 F16) |
| `A6W_CSD_Semigroup` | `MPK32+CSD -> Wedge+CSD -> WideGQA+CSD -> MPK32+CSD` | `MPK32+CSD -> Wedge+CSD -> WideGQA+CSD -> MPK32+CSD -> Wedge+CSD -> WideGQA+CSD` | `H=4`, `HKV=1`, `hd=64`, `mpk_slots=32`, `wedge_rank=22`, `csd_pairs=128` | Cayley-Strang C0-semigroup A=B+C (B<=-mu0*I, C=-C^T) on every residual block (l%3 triad); ||S(dt)||_2 <= 1 certified |
| `A6W_Poisson_Kernel` | `MPK32 -> GrassmannWedge(R=22) -> PoissonGQA(p=4) -> MPK32` | `MPK32 -> GrassmannWedge(R=22) -> PoissonGQA(p=4) -> MPK32 -> GrassmannWedge(R=22) -> PoissonGQA(p=4)` | `H=4`, `HKV=1`, `hd=64`, `mpk_slots=32`, `wedge_rank=22`, `poisson_p=4` | Zero-expf B^8 harmonic Poisson kernel P_r(q,k) proportional to ((1-r)^2 / (1+r^2-2r<q,k>))^4 (l%3 triad); 266.2 tok/s 4K decode (2.54x vs A1) |
| `A6W_Hartley_Poisson` | `MPK32 -> HartleyPoisson(DHT) -> WideGQA -> MPK32` | `MPK32 -> HartleyPoisson(DHT) -> WideGQA -> MPK32 -> HartleyPoisson(DHT) -> WideGQA` | `H=4`, `HKV=1`, `hd=64`, `mpk_slots=32`, `dht_len=256` | Replaces GrassmannWedge (l%3==1) with involutory real-to-real Bracewell DHT + causal Cauchy-Poisson filter (1 KiB state/layer); best s101 test_bcir=2.9343 BPB |

## 3. Exact Mathematical Definitions of New Mixers (PR #258)

1. **Grassmannian Plücker Exterior Wedge (`GrassmannWedge`, rank `R=22`, `231` bivectors):** Projects normalized tokens into $u_t, v_t \in \mathbb{R}^{22}$ across multi-scale causal offsets $\Delta \in \{1, 2, 4, 8\}$ and forms antisymmetric 2-forms $B_{ij}(t) = u_i(t) v_j(t-\Delta) - u_j(t) v_i(t-\Delta)$ ($\binom{22}{2} = 231$ Plücker coordinates) with $O(1)$ recurrent state (`(R+1) * 8 = 184 B`/layer).
2. **BCIR Contractive Symmetric–Skew $C_0$-Semigroup (`BCIR-CSD`, `A6W_CSD_Semigroup`):** Applies Cayley–Strang operator splitting $S_{\mathrm{CS}}(\Delta t) = e^{\frac{\Delta t}{2} B} (I - \frac{\Delta t}{2} C)^{-1}(I + \frac{\Delta t}{2} C) e^{\frac{\Delta t}{2} B}$ where $B = \mathrm{diag}(-\mathrm{softplus}(a_k)) \preceq -\mu_0 I$ and $C = -C^T$ consists of $d/2$ learned $2\times 2$ skew rotations, certifying Lumer–Phillips contraction $\mu_2(A) < 0 \implies \|S_{\mathrm{CS}}\|_2 \le 1$.
3. **Zero-`expf` Spherical-Ball Harmonic Poisson Attention (`A6W_Poisson_Kernel`, `p=4` on $B^8$):** Normalizes queries and keys onto $S^{d_h-1}$ and computes strictly positive rational attention weights:
   $$P_r(\hat{q}, \hat{k}) = \frac{1 - r^2}{(1 + r^2 - 2 r \langle \hat{q}, \hat{k} \rangle)^4} \propto \left(\frac{(1 - r)^2}{1 + r^2 - 2 r \langle \hat{q}, \hat{k} \rangle}\right)^4, \quad r = 0.05 + 0.935\,\sigma(\rho) \in (0.05, 0.985)$$
   Eliminating all `expf()` calls and online softmax rescaling in decode.
4. **Real-to-Real Involutory Hartley (`DHT`) + Causal Cauchy–Poisson Semigroup (`A6W_Hartley_Poisson`):** Transforms tokens via orthonormal Bracewell radix-2 DHT ($H = H^T = H^{-1}$), applies per-frequency causal contraction $h_t(k) = e^{-\tau_k} h_{t-1}(k) + (1 - e^{-\tau_k}) (H x_t)_k$, and inverts via $H$, requiring `1 KiB` state/layer at `d=256`.

## 4. Exact 4K Context State Byte Accounting (`L=6, d=256, T=4096`)

| Configuration | KV Layers | KV Payload | Per-Token Metadata | Unquantized `O(1)` Recurrent State | Total 4K State | Ratio vs `A1` F16 (`12.00 MiB`) | Ratio vs `A1` FP32 (`24.00 MiB`) |
|---|---:|---:|---:|---:|---:|---:|---:|
| `A1_GQA_B0` (FP32) | 6 (`HKV=2, hd=64`) | 24.000 MiB | — | 0 B | **24.000 MiB** | 0.50x | 1.00x |
| `A1_GQA_B0` (F16) | 6 (`HKV=2, hd=64`) | 12.000 MiB | — | 0 B | **12.000 MiB** | 1.00x | 2.00x |
| `A6W_Triad` / `A6W_Poisson_Kernel` (F16) | 2 (`HKV=1, hd=64`) | 2.000 MiB | — | 0.065 MiB (`67,952 B`) | **2.065 MiB** | **5.81x** | **11.62x** |
| `A6W_Triad` / `A6W_Poisson_Kernel` (`Q2_DHT`, FP16 `(min,scale)`) | 2 (`HKV=1, hd=64`) | 0.250 MiB | 0.0625 MiB | 0.065 MiB (`67,952 B`) | **0.377 MiB** | **31.80x** | **63.61x** |
| `A6W_Triad` / `A6W_Poisson_Kernel` (`Q2_DHT`, FP32 `(min,scale)`) | 2 (`HKV=1, hd=64`) | 0.250 MiB | 0.1250 MiB | 0.065 MiB (`67,952 B`) | **0.440 MiB** | **27.28x** | **54.57x** |

## 5. Intel Xeon Haswell-EP 7-Layer Macro-Assembly Registry (`bcir.haswell-ep.asm-registry/1`)

- **Source:** `runtime/c/bcir_asm_avx2.h` / `runtime/c/bcir_asm_avx2.c` (merged in BCIR PR #863).
- **Host Capability Bitmask:** `0x7` (`BCIR_ASM_CAP_AVX2_FMA, BCIR_ASM_CAP_F16C, BCIR_ASM_CAP_POPCNT`).
- **Dispatch Policies:** `BCIR_ASM_DISPATCH_C_KBLOCK = 0`, `BCIR_ASM_DISPATCH_ASM_KBLOCK = 1`.

| ID | Kernel Name | Caps Mask | Live YMM | LSD uops | Align (B) | L1d (B) | Contract |
|---:|---|---:|---:|---:|---:|---:|---|
| `0` | `sgemm_6x16_kblock` | `0x1` | 16 | 45 | 32 | 20,480 | 0-ULP vs bcir_tensor_mm_kblock_pool; 0-bit 1T==NT |
| `1` | `sgemm_6x16_fused` | `0x1` | 16 | 45 | 32 | 22,528 | 0-ULP vs bcir_tensor_mm_fused_pool; 0-bit 1T==NT |
| `2` | `swiglu_v2` | `0x1` | 14 | 0 | 32 | 4,096 | 0-ULP vs bcir_tensor_silu_mul_v2_pool; 0-bit 1T==NT |
| `3` | `swiglu_fused_proj` | `0x1` | 16 | 45 | 32 | 24,576 | 0-ULP vs dual KBLOCK + silu_mul_v2; 0-bit 1T==NT |
| `4` | `rmsnorm_fp64` | `0x1` | 10 | 0 | 32 | 4,096 | FP64 sum-of-squares (Rule P3); 0-bit 1T==NT |
| `5` | `f16c_adamw_blk64` | `0x3` | 14 | 0 | 64 | 8,192 | 64-elem FP32 block scale, FLT_MIN floor; 0-bit 1T==NT |
| `6` | `fp32_gemv_4row` | `0x1` | 12 | 24 | 64 | 8,192 | rel_L2<1e-5 vs FP64; 64B chunks; 0-bit 1T==NT |
| `7` | `f16c_gemv_4row` | `0x3` | 12 | 28 | 64 | 8,192 | rel_L2<2e-3 vs FP64; 64B chunks; 0-bit 1T==NT |
| `8` | `gqa_hm_f16c_decode` | `0x3` | 12 | 0 | 64 | 16,384 | head-major group-shared F16C online softmax; 0-bit 1T==NT |
| `9` | `mla_l1pin_f16c_decode` | `0x3` | 14 | 0 | 64 | 24,576 | L1d-pinned loop-inverted absorbed MLA F16C; 0-bit 1T==NT |
| `10` | `mla_l1pin_q8_decode` | `0x3` | 14 | 0 | 64 | 24,576 | L1d-pinned absorbed MLA Q8 affine-folded (RAPID Eq.6); 0-bit 1T==NT |
| `11` | `mpk_kalman_step_f32` | `0x1` | 10 | 0 | 32 | 16,896 | FP64 belief/gain + AVX2 slot update (rel_L2<2e-6 vs FP64) |
| `12` | `hashevict_popcnt64` | `0x4` | 0 | 8 | 64 | 16,384 | exact 0-diff 64-bit Hamming similarity vs portable SWAR |
