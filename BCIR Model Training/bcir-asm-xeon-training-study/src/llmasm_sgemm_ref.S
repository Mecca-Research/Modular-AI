/*===- llmasm_sgemm_ref.S - Faithful x86-64 GAS Port of alesha-pro/llm.asm ---===
 * Pure x86-64 AVX2+FMA assembly comparator faithfully mirroring the unblocked
 * 6x16 register-tiled SGEMM and 8x8 AVX2 transpose from:
 *   https://github.com/alesha-pro/llm.asm (03-minigpt-train/sgemm.asm, MIT)
 *
 * Purpose: Apples-to-apples Haswell-EP baseline showing the cost of unblocked
 * row-strided A/B reads (4K L1d aliasing, no A/B packing, 1x K-step) versus
 * BCIR's Haswell-EP L1/L2-blocked assembly (bcir_xeon_avx2.S & bcir_asm_avx2.c).
 *
 * System V AMD64 ABI:
 *   void llmasm_sgemm_6x16_nn_tile(const float *a, const float *b, float *c,
 *                                  size_t k, size_t lda_bytes, size_t ldb_bytes,
 *                                  size_t ldc_bytes)
 *     rdi = a, rsi = b, rdx = c, rcx = k, r8 = lda_bytes, r9 = ldb_bytes,
 *     [rsp+8] = ldc_bytes (before pushes).
 *===------------------------------------------------------------------------===*/
    .intel_syntax noprefix
    .text

    .globl llmasm_sgemm_6x16_nn_tile
    .type llmasm_sgemm_6x16_nn_tile, @function
    .p2align 5
llmasm_sgemm_6x16_nn_tile:
    push rbx
    push r12
    push r13
    push r14
    push r15
    mov r15, QWORD PTR [rsp + 48]   /* ldc_bytes (5 pushes * 8 + ret 8 = 48) */

    /* Row pointers for 6 rows of A: rdi=a0, r10=a1, r11=a2, r12=a3, r13=a4, r14=a5 */
    lea r10, [rdi + r8]
    lea r11, [r10 + r8]
    lea r12, [r11 + r8]
    lea r13, [r12 + r8]
    lea r14, [r13 + r8]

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

    test rcx, rcx
    jz .Lllmasm_store
    xor rbx, rbx                    /* k byte offset = l * 4 */

    .p2align 4
.Lllmasm_kloop:
    vmovups ymm0, YMMWORD PTR [rsi]
    vmovups ymm1, YMMWORD PTR [rsi + 32]

    vbroadcastss ymm2, DWORD PTR [rdi + rbx]
    vfmadd231ps ymm4, ymm0, ymm2
    vfmadd231ps ymm5, ymm1, ymm2

    vbroadcastss ymm3, DWORD PTR [r10 + rbx]
    vfmadd231ps ymm6, ymm0, ymm3
    vfmadd231ps ymm7, ymm1, ymm3

    vbroadcastss ymm2, DWORD PTR [r11 + rbx]
    vfmadd231ps ymm8, ymm0, ymm2
    vfmadd231ps ymm9, ymm1, ymm2

    vbroadcastss ymm3, DWORD PTR [r12 + rbx]
    vfmadd231ps ymm10, ymm0, ymm3
    vfmadd231ps ymm11, ymm1, ymm3

    vbroadcastss ymm2, DWORD PTR [r13 + rbx]
    vfmadd231ps ymm12, ymm0, ymm2
    vfmadd231ps ymm13, ymm1, ymm2

    vbroadcastss ymm3, DWORD PTR [r14 + rbx]
    vfmadd231ps ymm14, ymm0, ymm3
    vfmadd231ps ymm15, ymm1, ymm3

    add rsi, r9                     /* b += ldb_bytes (unpacked strided B!) */
    add rbx, 4
    dec rcx
    jnz .Lllmasm_kloop

.Lllmasm_store:
    vmovups YMMWORD PTR [rdx], ymm4
    vmovups YMMWORD PTR [rdx + 32], ymm5
    add rdx, r15
    vmovups YMMWORD PTR [rdx], ymm6
    vmovups YMMWORD PTR [rdx + 32], ymm7
    add rdx, r15
    vmovups YMMWORD PTR [rdx], ymm8
    vmovups YMMWORD PTR [rdx + 32], ymm9
    add rdx, r15
    vmovups YMMWORD PTR [rdx], ymm10
    vmovups YMMWORD PTR [rdx + 32], ymm11
    add rdx, r15
    vmovups YMMWORD PTR [rdx], ymm12
    vmovups YMMWORD PTR [rdx + 32], ymm13
    add rdx, r15
    vmovups YMMWORD PTR [rdx], ymm14
    vmovups YMMWORD PTR [rdx + 32], ymm15

    vzeroupper
    pop r15
    pop r14
    pop r13
    pop r12
    pop rbx
    ret
    .size llmasm_sgemm_6x16_nn_tile, .-llmasm_sgemm_6x16_nn_tile

    .section .note.GNU-stack,"",@progbits
