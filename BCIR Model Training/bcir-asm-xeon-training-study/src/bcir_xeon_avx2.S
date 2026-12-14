/*===- bcir_xeon_avx2.S - Pure x86-64 GAS Haswell-EP AVX2+FMA+F16C Kernels -===
 * Standalone pure-assembly implementation of BCIR's Haswell-EP hot micro-kernels:
 *   1. bcir_gas_sgemm_6x16_acc: LSD-resident 2x K-unrolled 6x16 AVX2+FMA kernel
 *      (45 uops/iter <= Haswell 56-uop Loop Stream Detector, .p2align 5).
 *   2. bcir_gas_transpose_8x8: 8x8 AVX2 in-register matrix transpose.
 *   3. bcir_gas_f16c_gemv_4rows: 4-row-at-a-time F16C (vcvtph2ps + vfmadd231ps)
 *      cache-line-aligned B=1 decode GEMV micro-kernel.
 *
 * System V AMD64 ABI (Linux x86-64). Verified via objdump -d & 0-ULP checks.
 *===------------------------------------------------------------------------===*/
    .intel_syntax noprefix
    .text

/* ----------------------------------------------------------------------------
 * void bcir_gas_sgemm_6x16_acc(const float *ap, const float *bp, size_t k,
 *                              float *acc_io, int init_zero)
 *   rdi = ap ([k][6] packed, 32B aligned)
 *   rsi = bp ([k][16] packed, 32B aligned)
 *   rdx = k
 *   rcx = acc_io ([6][16], 32B aligned)
 *   r8d = init_zero (1 -> zero accumulators; 0 -> load from acc_io)
 * ---------------------------------------------------------------------------- */
.macro BCIR_GAS_STEP oa, ob
    vmovaps ymm0, YMMWORD PTR [rsi + \ob]
    vmovaps ymm1, YMMWORD PTR [rsi + \ob + 32]
    vbroadcastss ymm2, DWORD PTR [rdi + \oa]
    vfmadd231ps ymm4, ymm0, ymm2
    vfmadd231ps ymm5, ymm1, ymm2
    vbroadcastss ymm3, DWORD PTR [rdi + \oa + 4]
    vfmadd231ps ymm6, ymm0, ymm3
    vfmadd231ps ymm7, ymm1, ymm3
    vbroadcastss ymm2, DWORD PTR [rdi + \oa + 8]
    vfmadd231ps ymm8, ymm0, ymm2
    vfmadd231ps ymm9, ymm1, ymm2
    vbroadcastss ymm3, DWORD PTR [rdi + \oa + 12]
    vfmadd231ps ymm10, ymm0, ymm3
    vfmadd231ps ymm11, ymm1, ymm3
    vbroadcastss ymm2, DWORD PTR [rdi + \oa + 16]
    vfmadd231ps ymm12, ymm0, ymm2
    vfmadd231ps ymm13, ymm1, ymm2
    vbroadcastss ymm3, DWORD PTR [rdi + \oa + 20]
    vfmadd231ps ymm14, ymm0, ymm3
    vfmadd231ps ymm15, ymm1, ymm3
.endm

    .globl bcir_gas_sgemm_6x16_acc
    .type bcir_gas_sgemm_6x16_acc, @function
    .p2align 5
bcir_gas_sgemm_6x16_acc:
    test r8d, r8d
    jz .Lgas_load_acc
    vxorps ymm4, ymm4, ymm4
    vxorps ymm5, ymm5, ymm5
    vxorps ymm6, ymm6, ymm6
    vxorps ymm7, ymm7, ymm7
    vxorps ymm8, ymm8, ymm8
    vxorps ymm9, ymm9, ymm9
    vxorps ymm10, ymm10, ymm10
    vxorps ymm11, ymm11, ymm11
    vxorps ymm12, ymm12, ymm12
    vxorps ymm13, ymm13, ymm13
    vxorps ymm14, ymm14, ymm14
    vxorps ymm15, ymm15, ymm15
    jmp .Lgas_ksetup

.Lgas_load_acc:
    vmovaps ymm4,  YMMWORD PTR [rcx + 0]
    vmovaps ymm5,  YMMWORD PTR [rcx + 32]
    vmovaps ymm6,  YMMWORD PTR [rcx + 64]
    vmovaps ymm7,  YMMWORD PTR [rcx + 96]
    vmovaps ymm8,  YMMWORD PTR [rcx + 128]
    vmovaps ymm9,  YMMWORD PTR [rcx + 160]
    vmovaps ymm10, YMMWORD PTR [rcx + 192]
    vmovaps ymm11, YMMWORD PTR [rcx + 224]
    vmovaps ymm12, YMMWORD PTR [rcx + 256]
    vmovaps ymm13, YMMWORD PTR [rcx + 288]
    vmovaps ymm14, YMMWORD PTR [rcx + 320]
    vmovaps ymm15, YMMWORD PTR [rcx + 352]

.Lgas_ksetup:
    mov rax, rdx
    shr rax, 1
    and rdx, 1
    test rax, rax
    jz .Lgas_tail

    .p2align 5
.Lgas_k2:
    prefetcht0 [rsi + 384]
    BCIR_GAS_STEP 0, 0
    BCIR_GAS_STEP 24, 64
    add rdi, 48
    add rsi, 128
    dec rax
    jnz .Lgas_k2

.Lgas_tail:
    test rdx, rdx
    jz .Lgas_store
    BCIR_GAS_STEP 0, 0

.Lgas_store:
    vmovaps YMMWORD PTR [rcx + 0],   ymm4
    vmovaps YMMWORD PTR [rcx + 32],  ymm5
    vmovaps YMMWORD PTR [rcx + 64],  ymm6
    vmovaps YMMWORD PTR [rcx + 96],  ymm7
    vmovaps YMMWORD PTR [rcx + 128], ymm8
    vmovaps YMMWORD PTR [rcx + 160], ymm9
    vmovaps YMMWORD PTR [rcx + 192], ymm10
    vmovaps YMMWORD PTR [rcx + 224], ymm11
    vmovaps YMMWORD PTR [rcx + 256], ymm12
    vmovaps YMMWORD PTR [rcx + 288], ymm13
    vmovaps YMMWORD PTR [rcx + 320], ymm14
    vmovaps YMMWORD PTR [rcx + 352], ymm15
    vzeroupper
    ret
    .size bcir_gas_sgemm_6x16_acc, .-bcir_gas_sgemm_6x16_acc

/* ----------------------------------------------------------------------------
 * void bcir_gas_transpose_8x8(const float *src, size_t lds_bytes,
 *                             float *dst, size_t ldd_bytes)
 *   rdi = src, rsi = lds_bytes, rdx = dst, rcx = ldd_bytes
 * ---------------------------------------------------------------------------- */
    .globl bcir_gas_transpose_8x8
    .type bcir_gas_transpose_8x8, @function
    .p2align 5
bcir_gas_transpose_8x8:
    vmovups ymm0, YMMWORD PTR [rdi]
    add rdi, rsi
    vmovups ymm1, YMMWORD PTR [rdi]
    add rdi, rsi
    vmovups ymm2, YMMWORD PTR [rdi]
    add rdi, rsi
    vmovups ymm3, YMMWORD PTR [rdi]
    add rdi, rsi
    vmovups ymm4, YMMWORD PTR [rdi]
    add rdi, rsi
    vmovups ymm5, YMMWORD PTR [rdi]
    add rdi, rsi
    vmovups ymm6, YMMWORD PTR [rdi]
    add rdi, rsi
    vmovups ymm7, YMMWORD PTR [rdi]

    vunpcklps ymm8,  ymm0, ymm1
    vunpckhps ymm9,  ymm0, ymm1
    vunpcklps ymm10, ymm2, ymm3
    vunpckhps ymm11, ymm2, ymm3
    vunpcklps ymm12, ymm4, ymm5
    vunpckhps ymm13, ymm4, ymm5
    vunpcklps ymm14, ymm6, ymm7
    vunpckhps ymm15, ymm6, ymm7

    vshufps ymm0, ymm8,  ymm10, 0x44
    vshufps ymm1, ymm8,  ymm10, 0xEE
    vshufps ymm2, ymm9,  ymm11, 0x44
    vshufps ymm3, ymm9,  ymm11, 0xEE
    vshufps ymm4, ymm12, ymm14, 0x44
    vshufps ymm5, ymm12, ymm14, 0xEE
    vshufps ymm6, ymm13, ymm15, 0x44
    vshufps ymm7, ymm13, ymm15, 0xEE

    vperm2f128 ymm8,  ymm0, ymm4, 0x20
    vperm2f128 ymm9,  ymm1, ymm5, 0x20
    vperm2f128 ymm10, ymm2, ymm6, 0x20
    vperm2f128 ymm11, ymm3, ymm7, 0x20
    vperm2f128 ymm12, ymm0, ymm4, 0x31
    vperm2f128 ymm13, ymm1, ymm5, 0x31
    vperm2f128 ymm14, ymm2, ymm6, 0x31
    vperm2f128 ymm15, ymm3, ymm7, 0x31

    vmovups YMMWORD PTR [rdx], ymm8
    add rdx, rcx
    vmovups YMMWORD PTR [rdx], ymm9
    add rdx, rcx
    vmovups YMMWORD PTR [rdx], ymm10
    add rdx, rcx
    vmovups YMMWORD PTR [rdx], ymm11
    add rdx, rcx
    vmovups YMMWORD PTR [rdx], ymm12
    add rdx, rcx
    vmovups YMMWORD PTR [rdx], ymm13
    add rdx, rcx
    vmovups YMMWORD PTR [rdx], ymm14
    add rdx, rcx
    vmovups YMMWORD PTR [rdx], ymm15
    vzeroupper
    ret
    .size bcir_gas_transpose_8x8, .-bcir_gas_transpose_8x8

/* ----------------------------------------------------------------------------
 * void bcir_gas_f16c_gemv_4rows(const uint16_t *w0, const uint16_t *w1,
 *                               const uint16_t *w2, const uint16_t *w3,
 *                               const float *x, size_t k16, float sums[32])
 *   rdi=w0, rsi=w1, rdx=w2, rcx=w3, r8=x, r9=k16 (k/16), [rsp+8]=sums (32B aligned)
 * ---------------------------------------------------------------------------- */
    .globl bcir_gas_f16c_gemv_4rows
    .type bcir_gas_f16c_gemv_4rows, @function
    .p2align 5
bcir_gas_f16c_gemv_4rows:
    mov rax, QWORD PTR [rsp + 8]    /* sums pointer */
    vxorps ymm0, ymm0, ymm0
    vxorps ymm1, ymm1, ymm1
    vxorps ymm2, ymm2, ymm2
    vxorps ymm3, ymm3, ymm3
    vxorps ymm4, ymm4, ymm4
    vxorps ymm5, ymm5, ymm5
    vxorps ymm6, ymm6, ymm6
    vxorps ymm7, ymm7, ymm7

    test r9, r9
    jz .Lf16_done

    .p2align 5
.Lf16_loop:
    vmovups ymm8,  YMMWORD PTR [r8]
    vmovups ymm9,  YMMWORD PTR [r8 + 32]
    vcvtph2ps ymm10, XMMWORD PTR [rdi]
    vcvtph2ps ymm11, XMMWORD PTR [rdi + 16]
    vfmadd231ps ymm0, ymm8, ymm10
    vfmadd231ps ymm4, ymm9, ymm11
    vcvtph2ps ymm10, XMMWORD PTR [rsi]
    vcvtph2ps ymm11, XMMWORD PTR [rsi + 16]
    vfmadd231ps ymm1, ymm8, ymm10
    vfmadd231ps ymm5, ymm9, ymm11
    vcvtph2ps ymm10, XMMWORD PTR [rdx]
    vcvtph2ps ymm11, XMMWORD PTR [rdx + 16]
    vfmadd231ps ymm2, ymm8, ymm10
    vfmadd231ps ymm6, ymm9, ymm11
    vcvtph2ps ymm10, XMMWORD PTR [rcx]
    vcvtph2ps ymm11, XMMWORD PTR [rcx + 16]
    vfmadd231ps ymm3, ymm8, ymm10
    vfmadd231ps ymm7, ymm9, ymm11
    add r8, 64
    add rdi, 32
    add rsi, 32
    add rdx, 32
    add rcx, 32
    dec r9
    jnz .Lf16_loop

.Lf16_done:
    vaddps ymm0, ymm0, ymm4
    vaddps ymm1, ymm1, ymm5
    vaddps ymm2, ymm2, ymm6
    vaddps ymm3, ymm3, ymm7
    vmovaps YMMWORD PTR [rax + 0],  ymm0
    vmovaps YMMWORD PTR [rax + 32], ymm1
    vmovaps YMMWORD PTR [rax + 64], ymm2
    vmovaps YMMWORD PTR [rax + 96], ymm3
    vzeroupper
    ret
    .size bcir_gas_f16c_gemv_4rows, .-bcir_gas_f16c_gemv_4rows

    .section .note.GNU-stack,"",@progbits
