; swiglu_amx.asm -- hand-written x86-64 kernels for BCIR's SwiGLU block under the bf16 contract
; (NDT-BF16): AMX BF16 GEMM over packed panels, the FP32->BF16 packs, and the block's fused
; epilogues (SiLU-mul forward, SwiGLU VJP backward) that write the bf16 panels directly.
;
; Numerics: every value is BCIR's bit for bit.
;  * GEMM: each 32x32 block of C keeps its four 16x16 accumulators in tmm0-3 while TDPBF16PS walks
;    the depth tiles in order; when the depth is split into chunks the accumulators go to C in
;    binary32 and come back exactly, so each element sees the contract's block steps in order.
;  * Packs: VCVTNE2PS2BF16 / VCVTNEPS2BF16, the conversion BF16-0 pinned to bcir_tensor_bf16_bits.
;  * SiLU / VJP: exp1_512n's operations in its order (separate multiply and add, no FMA),
;    VRNDSCALEPS nearest, VSCALEFPS, the same clamps and selects; sigmoid2's VDIVPS.
;
; System V AMD64 ABI. NASM 2.16. Requires AVX-512F/BW/BF16 and AMX-TILE/BF16.

bits 64
default rel
section .note.GNU-stack noalloc noexec nowrite progbits

section .rodata align=64
c_log2e:  times 16 dd 0x3fb8aa3b
c_ln2hi:  times 16 dd 0x3f317200
c_ln2lo:  times 16 dd 0x35bfbe8e
c_5040:   times 16 dd 0x39500d01
c_720:    times 16 dd 0x3ab60b61
c_120:    times 16 dd 0x3c088889
c_24:     times 16 dd 0x3d2aaaab
c_6:      times 16 dd 0x3e2aaaab
c_half:   times 16 dd 0x3f000000
c_one:    times 16 dd 0x3f800000
c_lo104:  times 16 dd 0xc2d00000
c_hi89:   times 16 dd 0x42b20000
c_ovf:    times 16 dd 0x42b17217
c_unf:    times 16 dd 0xc2cff1b5
c_inf:    times 16 dd 0x7f800000
c_sign:   times 16 dd 0x80000000
c_zero:   times 16 dd 0
; word interleave of two 16-word rows held as the low (even row) and high (odd row) halves
idx_ilv:  dw 0,16,1,17,2,18,3,19,4,20,5,21,6,22,7,23,8,24,9,25,10,26,11,27,12,28,13,29,14,30,15,31
tilecfg:  db 1, 0
          times 14 db 0
          times 8 dw 64
          times 8 dw 0
          times 8 db 16
          times 8 db 0

section .text

; ------------------------------------------------------------------------------------------------
; void amx_cfg(void) / void amx_rel(void)
global amx_cfg
amx_cfg:
    ldtilecfg [tilecfg]
    ret
global amx_rel
amx_rel:
    tilerelease
    ret

; ------------------------------------------------------------------------------------------------
; void gemm_region(const garg *g)
;   C block (32x32) at rows i, cols j: tile0 at C0+i*ldc+j*cs, tile1 at C1+i*ldc+j*cs,
;   tiles 2/3 sixteen rows below. A tile (rb, q) at A+(rb*kt+q)*1024, B tile (cb, q) likewise.
%define G_A     0
%define G_B     8
%define G_C0    16
%define G_C1    24
%define G_LDC   32
%define G_CS    40
%define G_KT    48
%define G_I0    56
%define G_I1    64
%define G_J0    72
%define G_J1    80
%define G_KC    88
%define G_FLAGS 96
%define G_EPI   104
%define G_ECTX  112
%define G_P0    120     ; rows the epilogue reads (prefetched during the last chunk), or 0
%define G_P1    128
%define G_LDP   136

; locals on the stack
%define L_KTB   0       ; kt*1024
%define L_Q1    8       ; chunk end
%define L_NQ    16      ; tiles in the chunk
%define L_INIT  24      ; 1: load C at chunk start
%define L_LAST  32      ; 1: chunk is the last
%define L_SCR   40      ; 64-aligned 32x32 fp32 scratch (flag 2: C to scratch, one chunk)
%define L_PP0   48
%define L_PP1   56
%define L_PROWS 64
%define L_SIZE  80
%define L_ALL   (L_SIZE+8+4096+64)

global gemm_region
gemm_region:
    push rbx
    push rbp
    push r12
    push r13
    push r14
    push r15
    sub rsp, L_ALL                  ; 6 pushes + ret = 56; +4216 => 16-aligned
    mov rbx, rdi
    lea rax, [rsp+L_SIZE+63]
    and rax, -64
    mov [rsp+L_SCR], rax
    ldtilecfg [tilecfg]              ; a region configures the unit itself (BCIR's code releases it)
    mov rax, [rbx+G_KT]
    shl rax, 10
    mov [rsp+L_KTB], rax
    mov rbp, [rbx+G_LDC]
    mov r15, 64
    xor r12, r12                     ; k0
.kloop:
    mov rax, r12
    add rax, [rbx+G_KC]
    mov rcx, [rbx+G_KT]
    cmp rax, rcx
    cmova rax, rcx
    mov [rsp+L_Q1], rax
    mov rdx, rax
    sub rdx, r12
    mov [rsp+L_NQ], rdx
    xor edx, edx
    cmp rax, rcx
    sete dl
    mov [rsp+L_LAST], rdx
    ; init from C unless first chunk without the load flag
    mov rdx, [rbx+G_FLAGS]
    and edx, 1
    test r12, r12
    mov eax, 1
    cmovnz edx, eax
    mov [rsp+L_INIT], rdx

    mov r13, [rbx+G_I0]
.iloop:
    mov r14, [rbx+G_J0]
.jloop:
    ; a0 = A + ((i>>4)*kt + k0)*1024
    mov rax, r13
    shr rax, 4
    imul rax, [rbx+G_KT]
    add rax, r12
    shl rax, 10
    mov rsi, [rbx+G_A]
    add rsi, rax
    mov rdi, rsi
    add rdi, [rsp+L_KTB]
    ; b0 = B + ((j>>4)*kt + k0)*1024
    mov rax, r14
    shr rax, 4
    imul rax, [rbx+G_KT]
    add rax, r12
    shl rax, 10
    mov rdx, [rbx+G_B]
    add rdx, rax
    mov rcx, rdx
    add rcx, [rsp+L_KTB]
    ; c offsets: r9 = i*ldc + j*cs ; r10 = C0+off, r11 = C1+off
    mov r9, r13
    imul r9, rbp
    mov rax, r14
    imul rax, [rbx+G_CS]
    add r9, rax
    mov r10, [rbx+G_C0]
    add r10, r9
    mov r11, [rbx+G_C1]
    add r11, r9
    mov rax, rbp
    shl rax, 4                       ; 16*ldc

    cmp qword [rsp+L_INIT], 0
    jne .loadc
    tilezero tmm0
    tilezero tmm1
    tilezero tmm2
    tilezero tmm3
    jmp .cready
.loadc:
    tileloadd tmm0, [r10+rbp]
    tileloadd tmm1, [r11+rbp]
    add r10, rax
    add r11, rax
    tileloadd tmm2, [r10+rbp]
    tileloadd tmm3, [r11+rbp]
    sub r10, rax
    sub r11, rax
.cready:
    ; epilogue prefetch: on the last chunk, rows i..i+31 of P0/P1 at column j, spread over the loop
    mov qword [rsp+L_PROWS], 0
    cmp qword [rsp+L_LAST], 0
    je .pfset
    mov r9, [rbx+G_P0]
    test r9, r9
    jz .pfset
    mov qword [rsp+L_PROWS], 32
    mov rax, r13
    imul rax, [rbx+G_LDP]
    lea rax, [rax+r14*4]
    add r9, rax
    mov [rsp+L_PP0], r9
    mov r9, [rbx+G_P1]
    add r9, rax
    mov [rsp+L_PP1], r9
.pfset:
    mov r8, [rsp+L_NQ]
align 32
.qloop:
    cmp qword [rsp+L_PROWS], 0
    je .nopf
    mov rax, [rbx+G_LDP]
    mov r9, [rsp+L_PP0]
    prefetcht0 [r9]
    prefetcht0 [r9+64]
    prefetcht0 [r9+rax]
    prefetcht0 [r9+rax+64]
    lea r9, [r9+rax*2]
    mov [rsp+L_PP0], r9
    mov r9, [rsp+L_PP1]
    prefetcht0 [r9]
    prefetcht0 [r9+64]
    prefetcht0 [r9+rax]
    prefetcht0 [r9+rax+64]
    lea r9, [r9+rax*2]
    mov [rsp+L_PP1], r9
    sub qword [rsp+L_PROWS], 2
.nopf:
%ifdef ORDER_BCIR
    tileloadd   tmm4, [rsi+r15]
    tileloadd   tmm5, [rdi+r15]
    tileloaddt1 tmm6, [rdx+r15]
    tileloaddt1 tmm7, [rcx+r15]
    tdpbf16ps   tmm0, tmm4, tmm6
    tdpbf16ps   tmm1, tmm4, tmm7
    tdpbf16ps   tmm2, tmm5, tmm6
    tdpbf16ps   tmm3, tmm5, tmm7
%else
    tileloadd   tmm4, [rsi+r15]
    tileloaddt1 tmm6, [rdx+r15]
    tdpbf16ps   tmm0, tmm4, tmm6
    tileloaddt1 tmm7, [rcx+r15]
    tdpbf16ps   tmm1, tmm4, tmm7
    tileloadd   tmm5, [rdi+r15]
    tdpbf16ps   tmm2, tmm5, tmm6
    tdpbf16ps   tmm3, tmm5, tmm7
%endif
    add rsi, 1024
    add rdi, 1024
    add rdx, 1024
    add rcx, 1024
    dec r8
    jnz .qloop
    mov rax, rbp
    shl rax, 4                       ; 16*ldc

    test qword [rbx+G_FLAGS], 2
    jnz .scrstore
    tilestored [r10+rbp], tmm0
    tilestored [r11+rbp], tmm1
    add r10, rax
    add r11, rax
    tilestored [r10+rbp], tmm2
    tilestored [r11+rbp], tmm3
    sub r10, rax
    jmp .stored
.scrstore:
    mov r10, [rsp+L_SCR]
    mov eax, 128
    tilestored [r10+rax], tmm0
    tilestored [r10+rax+64], tmm1
    tilestored [r10+rax+2048], tmm2
    tilestored [r10+rax+2112], tmm3
.stored:

    cmp qword [rsp+L_LAST], 0
    je .noepi
    mov rax, [rbx+G_EPI]
    test rax, rax
    jz .noepi
    mov rdi, [rbx+G_ECTX]
    mov rsi, r13
    mov rdx, r14
    mov rcx, r10
    call rax
.noepi:
    add r14, 32
    cmp r14, [rbx+G_J1]
    jb .jloop
    add r13, 32
    cmp r13, [rbx+G_I1]
    jb .iloop
    mov r12, [rsp+L_Q1]
    cmp r12, [rbx+G_KT]
    jb .kloop

    add rsp, L_ALL
    pop r15
    pop r14
    pop r13
    pop r12
    pop rbp
    pop rbx
    ret

; ------------------------------------------------------------------------------------------------
; 16x16 dword transpose of zmm0-15 in place, using zmm16-31.
%macro TRANSPOSE16 0
    vpunpckldq zmm16, zmm0, zmm1
    vpunpckhdq zmm17, zmm0, zmm1
    vpunpckldq zmm18, zmm2, zmm3
    vpunpckhdq zmm19, zmm2, zmm3
    vpunpckldq zmm20, zmm4, zmm5
    vpunpckhdq zmm21, zmm4, zmm5
    vpunpckldq zmm22, zmm6, zmm7
    vpunpckhdq zmm23, zmm6, zmm7
    vpunpckldq zmm24, zmm8, zmm9
    vpunpckhdq zmm25, zmm8, zmm9
    vpunpckldq zmm26, zmm10, zmm11
    vpunpckhdq zmm27, zmm10, zmm11
    vpunpckldq zmm28, zmm12, zmm13
    vpunpckhdq zmm29, zmm12, zmm13
    vpunpckldq zmm30, zmm14, zmm15
    vpunpckhdq zmm31, zmm14, zmm15

    vpunpcklqdq zmm0,  zmm16, zmm18
    vpunpckhqdq zmm1,  zmm16, zmm18
    vpunpcklqdq zmm2,  zmm17, zmm19
    vpunpckhqdq zmm3,  zmm17, zmm19
    vpunpcklqdq zmm4,  zmm20, zmm22
    vpunpckhqdq zmm5,  zmm20, zmm22
    vpunpcklqdq zmm6,  zmm21, zmm23
    vpunpckhqdq zmm7,  zmm21, zmm23
    vpunpcklqdq zmm8,  zmm24, zmm26
    vpunpckhqdq zmm9,  zmm24, zmm26
    vpunpcklqdq zmm10, zmm25, zmm27
    vpunpckhqdq zmm11, zmm25, zmm27
    vpunpcklqdq zmm12, zmm28, zmm30
    vpunpckhqdq zmm13, zmm28, zmm30
    vpunpcklqdq zmm14, zmm29, zmm31
    vpunpckhqdq zmm15, zmm29, zmm31

    vshufi32x4 zmm16, zmm0, zmm4, 0x88
    vshufi32x4 zmm17, zmm1, zmm5, 0x88
    vshufi32x4 zmm18, zmm2, zmm6, 0x88
    vshufi32x4 zmm19, zmm3, zmm7, 0x88
    vshufi32x4 zmm20, zmm0, zmm4, 0xdd
    vshufi32x4 zmm21, zmm1, zmm5, 0xdd
    vshufi32x4 zmm22, zmm2, zmm6, 0xdd
    vshufi32x4 zmm23, zmm3, zmm7, 0xdd
    vshufi32x4 zmm24, zmm8, zmm12, 0x88
    vshufi32x4 zmm25, zmm9, zmm13, 0x88
    vshufi32x4 zmm26, zmm10, zmm14, 0x88
    vshufi32x4 zmm27, zmm11, zmm15, 0x88
    vshufi32x4 zmm28, zmm8, zmm12, 0xdd
    vshufi32x4 zmm29, zmm9, zmm13, 0xdd
    vshufi32x4 zmm30, zmm10, zmm14, 0xdd
    vshufi32x4 zmm31, zmm11, zmm15, 0xdd

    vshufi32x4 zmm0,  zmm16, zmm24, 0x88
    vshufi32x4 zmm1,  zmm17, zmm25, 0x88
    vshufi32x4 zmm2,  zmm18, zmm26, 0x88
    vshufi32x4 zmm3,  zmm19, zmm27, 0x88
    vshufi32x4 zmm4,  zmm20, zmm28, 0x88
    vshufi32x4 zmm5,  zmm21, zmm29, 0x88
    vshufi32x4 zmm6,  zmm22, zmm30, 0x88
    vshufi32x4 zmm7,  zmm23, zmm31, 0x88
    vshufi32x4 zmm8,  zmm16, zmm24, 0xdd
    vshufi32x4 zmm9,  zmm17, zmm25, 0xdd
    vshufi32x4 zmm10, zmm18, zmm26, 0xdd
    vshufi32x4 zmm11, zmm19, zmm27, 0xdd
    vshufi32x4 zmm12, zmm20, zmm28, 0xdd
    vshufi32x4 zmm13, zmm21, zmm29, 0xdd
    vshufi32x4 zmm14, zmm22, zmm30, 0xdd
    vshufi32x4 zmm15, zmm23, zmm31, 0xdd
%endmacro

; void transpose_tile(const void *src, void *dst): one 1 KB tile of 16x16 dwords
global transpose_tile
transpose_tile:
%assign r 0
%rep 16
    vmovdqu32 zmm %+ r, [rdi + r*64]
%assign r r+1
%endrep
    TRANSPOSE16
%assign r 0
%rep 16
    vmovdqu32 [rsi + r*64], zmm %+ r
%assign r r+1
%endrep
    vzeroupper
    ret

; ------------------------------------------------------------------------------------------------
; void pack_a(const float *x, size_t c, uint16_t *panel, size_t r0, size_t r1)
;   rows [r0, r1) of x (r x c, row-major) into the A panel of depth c: row i depth l at
;   tile (i/16, l/32), row i%16, lane l%32.
global pack_a
pack_a:
    mov r9, rsi
    shr r9, 5                        ; kt
    mov r10, rsi
    shl r10, 2                       ; row bytes of x
.row:
    cmp rcx, r8
    jae .done
    mov r11, rcx
    imul r11, r10
    add r11, rdi                     ; src row
    mov rax, rcx
    shr rax, 4
    imul rax, r9
    shl rax, 10
    mov rsi, rcx
    and rsi, 15
    shl rsi, 6
    add rax, rsi
    add rax, rdx                     ; dst: tile (i/16, 0), row i%16
    mov rsi, r9
.col:
    vmovups zmm0, [r11]
    vmovups zmm1, [r11+64]
    vcvtne2ps2bf16 zmm2, zmm1, zmm0
    vmovdqu16 [rax], zmm2
    add r11, 128
    add rax, 1024
    dec rsi
    jnz .col
    inc rcx
    jmp .row
.done:
    vzeroupper
    ret

; ------------------------------------------------------------------------------------------------
; void pack_b(const float *x, size_t r, size_t c, uint16_t *panel, size_t l0, size_t l1)
;   x (r x c) as B of depth r, columns c: depth l, column j at tile (j/16, l/32),
;   pair (l%32)/2, lane 2*(j%16)+l%2. Depth rows [l0, l1), l0 and l1 even.
global pack_b
pack_b:
    ; rdi=x rsi=r rdx=c rcx=panel r8=l0 r9=l1
    vmovdqu16 zmm31, [idx_ilv]
    mov r10, rsi
    shr r10, 5
    shl r10, 10                      ; tile stride between 16-column blocks: (r/32)*1024
    mov r11, rdx
    shl r11, 2                       ; row bytes
    shr rdx, 4                       ; 16-column blocks
.pair:
    cmp r8, r9
    jae .done
    mov rax, r8
    imul rax, r11
    add rax, rdi                     ; even row
    ; dst = panel + (l/32)*1024 + ((l%32)/2)*64
    mov rsi, r8
    shr rsi, 5
    shl rsi, 10
    push rbx
    mov rbx, r8
    and rbx, 31
    shr rbx, 1
    shl rbx, 6
    add rsi, rbx
    add rsi, rcx
    mov rbx, rdx
.blk:
    vmovups zmm0, [rax]
    vmovups zmm1, [rax+r11]
    vcvtne2ps2bf16 zmm2, zmm1, zmm0
    vpermw zmm2, zmm31, zmm2
    vmovdqu16 [rsi], zmm2
    add rax, 64
    add rsi, r10
    dec rbx
    jnz .blk
    pop rbx
    add r8, 2
    jmp .pair
.done:
    vzeroupper
    ret

; ------------------------------------------------------------------------------------------------
; void pack_bt(const float *w, size_t k, uint16_t *panel, size_t j0, size_t j1)
;   w (ncols x k, row-major) as B(l, j) = w[j][l], depth k: tile (j/16, l/32) is the dword
;   transpose of the A-layout tile of w's rows 16*(j/16).., depths 32*(l/32)... Columns [j0, j1),
;   multiples of 16.
global pack_bt
pack_bt:
    ; rdi=w rsi=k rdx=panel rcx=j0 r8=j1
    push rbx
    push r12
    mov r9, rsi
    shr r9, 5                        ; kt
    mov r10, rsi
    shl r10, 2                       ; row bytes
.jb:
    cmp rcx, r8
    jae .done
    mov r11, rcx
    imul r11, r10
    add r11, rdi                     ; w row j, depth 0
    mov rax, rcx
    shr rax, 4
    imul rax, r9
    shl rax, 10
    add rax, rdx                     ; tile (j/16, 0)
    mov r12, r9
.qb:
    mov rbx, r11
%assign t 0
%rep 16
    vmovups zmm16, [rbx]
    vmovups zmm17, [rbx+64]
    vcvtne2ps2bf16 zmm %+ t, zmm17, zmm16
    add rbx, r10
%assign t t+1
%endrep
    TRANSPOSE16
%assign t 0
%rep 16
    vmovdqu32 [rax + t*64], zmm %+ t
%assign t t+1
%endrep
    add r11, 128
    add rax, 1024
    dec r12
    jnz .qb
    add rcx, 16
    jmp .jb
.done:
    pop r12
    pop rbx
    vzeroupper
    ret

; ------------------------------------------------------------------------------------------------
; void pack_at(const float *x, size_t r, size_t c, uint16_t *panel, size_t q0, size_t q1)
;   x (r x c) into the A^T panel (rows c, depth r): row j depth l at tile (j/16, l/32), row j%16,
;   lane l%32 = x[l][j]. Depth tiles [q0, q1) (32 rows of x each).
global pack_at
pack_at:
    ; rdi=x rsi=r rdx=c rcx=panel r8=q0 r9=q1
    push rbx
    push r12
    push r13
    mov r10, rsi
    shr r10, 5
    shl r10, 10                      ; tile stride between 16-row blocks of A^T: (r/32)*1024
    mov r11, rdx
    shl r11, 2                       ; row bytes of x
    shr rdx, 4                       ; 16-column blocks of x
.qb:
    cmp r8, r9
    jae .done
    mov rax, r8
    shl rax, 5
    imul rax, r11
    add rax, rdi                     ; x row 32*qb, column 0
    mov rsi, r8
    shl rsi, 10
    add rsi, rcx                     ; A^T tile (0, qb)
    mov r12, rdx
.jb:
    vmovdqu16 zmm31, [idx_ilv]
    mov rbx, rax
    lea r13, [r11+r11]
%assign t 0
%rep 16
    vmovups zmm16, [rbx]
    vmovups zmm17, [rbx+r11]
    vcvtne2ps2bf16 zmm %+ t, zmm17, zmm16
    vpermw zmm %+ t, zmm31, zmm %+ t
    add rbx, r13
%assign t t+1
%endrep
    TRANSPOSE16
%assign t 0
%rep 16
    vmovdqu32 [rsi + t*64], zmm %+ t
%assign t t+1
%endrep
    add rax, 64
    add rsi, r10
    dec r12
    jnz .jb
    inc r8
    jmp .qb
.done:
    pop r13
    pop r12
    pop rbx
    vzeroupper
    ret

; ------------------------------------------------------------------------------------------------
%macro PSTEP 1
%assign l 0
%rep 4
%assign cr 16+l
%assign pr 20+l
    vmulps zmm %+ pr, zmm %+ pr, zmm %+ cr
    vaddps zmm %+ pr, zmm %+ pr, [%1]
%assign l l+1
%endrep
%endmacro

; sigmoid2 on four vectors: x in zmm(X..X+3) -> s in zmm16-19. Clobbers zmm8-15, zmm20-23, k1.
;   e = exp1(x < 0 ? x : -x); q = 1/(1+e); s = x >= 0 ? q : e*q   (bcir_tensor.c sigmoid2_512n)
%macro SIGMOID4 1
%assign l 0
%rep 4
%assign xr %1+l
%assign er 8+l
    vpxord zmm %+ er, zmm %+ xr, [c_sign]
    vcmpps k1, zmm %+ xr, [c_zero], 0x11          ; LT_OQ
    vmovaps zmm %+ er {k1}, zmm %+ xr
%assign l l+1
%endrep
    ; exp1_512n on zmm8-11
%assign l 0
%rep 4
%assign er 8+l
%assign cr 16+l
    vmaxps zmm %+ cr, zmm %+ er, [c_lo104]
    vminps zmm %+ cr, zmm %+ cr, [c_hi89]
%assign l l+1
%endrep
%assign l 0
%rep 4
%assign cr 16+l
%assign kr 12+l
    vmulps zmm %+ kr, zmm %+ cr, [c_log2e]
    vrndscaleps zmm %+ kr, zmm %+ kr, 0x08
%assign l l+1
%endrep
%assign l 0
%rep 4
%assign cr 16+l
%assign kr 12+l
%assign pr 20+l
    vmulps zmm %+ pr, zmm %+ kr, [c_ln2hi]
    vsubps zmm %+ cr, zmm %+ cr, zmm %+ pr
%assign l l+1
%endrep
%assign l 0
%rep 4
%assign cr 16+l
%assign kr 12+l
%assign pr 20+l
    vmulps zmm %+ pr, zmm %+ kr, [c_ln2lo]
    vsubps zmm %+ cr, zmm %+ cr, zmm %+ pr
%assign l l+1
%endrep
%assign l 0
%rep 4
%assign cr 16+l
%assign pr 20+l
    vmulps zmm %+ pr, zmm %+ cr, [c_5040]
    vaddps zmm %+ pr, zmm %+ pr, [c_720]
%assign l l+1
%endrep
    PSTEP c_120
    PSTEP c_24
    PSTEP c_6
    PSTEP c_half
    PSTEP c_one
    PSTEP c_one
%assign l 0
%rep 4
%assign er 8+l
%assign kr 12+l
%assign pr 20+l
    vscalefps zmm %+ pr, zmm %+ pr, zmm %+ kr
    vcmpps k1, zmm %+ er, [c_ovf], 0x1E           ; GT_OQ
    vmovaps zmm %+ pr {k1}, [c_inf]
    vcmpps k1, zmm %+ er, [c_unf], 0x11           ; LT_OQ
    vpxord zmm %+ pr {k1}, zmm %+ pr, zmm %+ pr
    vcmpps k1, zmm %+ er, zmm %+ er, 0x00         ; EQ_OQ: not NaN
    vmovaps zmm %+ er {k1}, zmm %+ pr
%assign l l+1
%endrep
    ; q = 1/(1+e) ; s = x >= 0 ? q : e*q
%assign l 0
%rep 4
%assign xr %1+l
%assign er 8+l
%assign kr 12+l
%assign pr 20+l
%assign sr 16+l
    vaddps zmm %+ pr, zmm %+ er, [c_one]
    vmovaps zmm %+ kr, [c_one]
    vdivps zmm %+ kr, zmm %+ kr, zmm %+ pr
    vmulps zmm %+ sr, zmm %+ er, zmm %+ kr
    vcmpps k1, zmm %+ xr, [c_zero], 0x1D          ; GE_OQ
    vmovaps zmm %+ sr {k1}, zmm %+ kr
%assign l l+1
%endrep
%endmacro

; ------------------------------------------------------------------------------------------------
; void epi_fwd(const efwd *e, size_t i, size_t j, const float *c)
;   after the gate/up GEMM's last chunk for its 32-row block at rows i, interleaved columns j:
;   gate and up (binary32, already stored) for f-columns fc = j/2 .. fc+15; hidden =
;   (g*sigmoid2(g))*u written as the hidden A panel (depth f) and B panel (depth n).
%define EF_GATE 0
%define EF_UP   8
%define EF_LDF  16
%define EF_HA   24
%define EF_HB   32
%define EF_F    40
%define EF_N    48
%define EF_BAD  56
global epi_fwd
epi_fwd:
    push rbx
    push r12
    push r13
    push r14
    push r15
    vmovdqu16 zmm30, [idx_ilv]
    vpxord zmm29, zmm29, zmm29              ; OR of not-finite lanes (as a mask image)
    mov rbx, rdi
    mov r12, rsi                            ; i
    shr rdx, 1                              ; fc
    mov r13, rdx
    mov r14, [rbx+EF_LDF]
    ; gate/up row pointers: base + i*ldf + fc*4
    mov rax, r12
    imul rax, r14
    lea rax, [rax+r13*4]
    mov rsi, [rbx+EF_GATE]
    add rsi, rax
    mov rdi, [rbx+EF_UP]
    add rdi, rax
    ; A panel: tile ((i)/16 * ktf + fc/32), row i%16 (0 here), lane fc%32
    mov r8, [rbx+EF_F]
    shr r8, 5                               ; ktf
    mov rax, r12
    shr rax, 4
    imul rax, r8
    mov rcx, r13
    shr rcx, 5
    add rax, rcx
    shl rax, 10
    mov rcx, r13
    and rcx, 31
    lea rax, [rax+rcx*2]
    add rax, [rbx+EF_HA]                    ; rows i..i+15 ; rows i+16.. at + ktf*1024
    shl r8, 10                              ; ktf*1024
    ; B panel tile (fc/16, i/32)
    mov r9, [rbx+EF_N]
    shr r9, 5
    mov rcx, r13
    shr rcx, 4
    imul rcx, r9
    mov r10, r12
    shr r10, 5
    add rcx, r10
    shl rcx, 10
    add rcx, [rbx+EF_HB]
    xor r15, r15                            ; pair-of-pairs counter: rows 4q .. 4q+3
.quad:
    vmovups zmm0, [rsi]
    vmovups zmm1, [rsi+r14]
    lea r10, [rsi+r14*2]
    vmovups zmm2, [r10]
    vmovups zmm3, [r10+r14]
    vmovups zmm4, [rdi]
    vmovups zmm5, [rdi+r14]
    lea r11, [rdi+r14*2]
    vmovups zmm6, [r11]
    vmovups zmm7, [r11+r14]
    SIGMOID4 0
%assign l 0
%rep 4
%assign sr 16+l
%assign xr l
%assign ur 4+l
    vmulps zmm %+ sr, zmm %+ xr, zmm %+ sr
    vmulps zmm %+ sr, zmm %+ sr, zmm %+ ur
    vfpclassps k1, zmm %+ sr, 0x99
    vpternlogd zmm29 {k1}, zmm29, zmm29, 0xff
%assign l l+1
%endrep
    ; pair rows (16,17) and (18,19) -> bf16
    vcvtne2ps2bf16 zmm24, zmm17, zmm16
    vcvtne2ps2bf16 zmm25, zmm19, zmm18
    ; A panel rows: r = 4q .. 4q+3 at row (r%16) of tile (r/16)
    mov r10, r15
    shl r10, 2                              ; first row of the quad
    mov r11, r10
    shr r11, 4
    imul r11, r8
    add r11, rax
    and r10, 15
    shl r10, 6
    add r11, r10
    vmovdqu16 [r11], ymm24
    vextracti64x4 [r11+64], zmm24, 1
    vmovdqu16 [r11+128], ymm25
    vextracti64x4 [r11+192], zmm25, 1
    ; B panel rows (pairs) 2q, 2q+1
    vpermw zmm24, zmm30, zmm24
    vpermw zmm25, zmm30, zmm25
    mov r10, r15
    shl r10, 7
    vmovdqu16 [rcx+r10], zmm24
    vmovdqu16 [rcx+r10+64], zmm25
    lea rsi, [rsi+r14*4]
    lea rdi, [rdi+r14*4]
    inc r15
    cmp r15, 8
    jb .quad
    vptestmd k1, zmm29, zmm29
    kortestw k1, k1
    jz .fin
    mov rax, [rbx+EF_BAD]
    mov dword [rax], 1
.fin:
    pop r15
    pop r14
    pop r13
    pop r12
    pop rbx
    vzeroupper
    ret

; ------------------------------------------------------------------------------------------------
; void epi_bwd(const ebwd *e, size_t i, size_t j, const float *dh)
;   after the dh = dy Wd GEMM's last chunk for its 32x32 block (rows i, f-columns j; dh at the
;   tile-0 address, row stride e->lddh): dg = (dy*u)*(s+(g*s)*(1-s)), du = (dy*g)*s with
;   s = sigmoid2(g), written as A panels (depth f) and A^T panels (rows f, depth n).
%define EB_LDDH 0
%define EB_GATE 8
%define EB_UP   16
%define EB_LDF  24
%define EB_DGA  32
%define EB_DGT  40
%define EB_DUA  48
%define EB_DUT  56
%define EB_F    64
%define EB_N    72
global epi_bwd
epi_bwd:
    push rbx
    push rbp
    push r12
    push r13
    push r14
    push r15
    mov rbp, rsp
    sub rsp, 4096+64
    and rsp, -64                            ; scratch: 4 tiles (dg h0, dg h1, du h0, du h1)
    mov rbx, rdi
    mov r12, rsi                            ; i
    mov r13, rdx                            ; j
    mov r14, [rbx+EB_LDF]
    mov r15, [rbx+EB_LDDH]
    ; g,u row pointers
    mov rax, r12
    imul rax, r14
    lea rax, [rax+r13*4]
    mov rsi, [rbx+EB_GATE]
    add rsi, rax
    mov rdi, [rbx+EB_UP]
    add rdi, rax
    mov rdx, rcx                            ; dh
    ; A panel offset for row i, depth j: tile (i/16*ktf + j/32), row 0
    mov r8, [rbx+EB_F]
    shr r8, 5
    mov rax, r12
    shr rax, 4
    imul rax, r8
    mov rcx, r13
    shr rcx, 5
    add rax, rcx
    shl rax, 10                             ; byte offset into dgA / duA
    shl r8, 10                              ; ktf*1024
    xor r9, r9                              ; pair p
.pair:
    ; rows 2p (r10 offset) and 2p+1
    vmovups zmm0, [rsi]                     ; g row 2p, cols 0-15
    vmovups zmm1, [rsi+r14]                 ; g row 2p+1
    vmovups zmm2, [rsi+64]                  ; g row 2p, cols 16-31
    vmovups zmm3, [rsi+r14+64]
    vmovups zmm4, [rdi]
    vmovups zmm5, [rdi+r14]
    vmovups zmm6, [rdi+64]
    vmovups zmm7, [rdi+r14+64]
    vmovups zmm24, [rdx]
    vmovups zmm25, [rdx+r15]
    vmovups zmm26, [rdx+64]
    vmovups zmm27, [rdx+r15+64]
    SIGMOID4 0
%assign l 0
%rep 4
%assign gr l
%assign ur 4+l
%assign yr 24+l
%assign sr 16+l
%assign t1 20+l
%assign t2 12+l
%assign t3 8+l
    vmulps zmm %+ t1, zmm %+ yr, zmm %+ ur          ; dy*u
    vmulps zmm %+ t2, zmm %+ gr, zmm %+ sr          ; g*s
    vmovaps zmm %+ t3, [c_one]
    vsubps zmm %+ t3, zmm %+ t3, zmm %+ sr          ; 1-s
    vmulps zmm %+ t2, zmm %+ t2, zmm %+ t3          ; (g*s)*(1-s)
    vaddps zmm %+ t2, zmm %+ sr, zmm %+ t2          ; s + ...
    vmulps zmm %+ t1, zmm %+ t1, zmm %+ t2          ; dg
    vmulps zmm %+ t3, zmm %+ yr, zmm %+ gr          ; dy*g
    vmulps zmm %+ t3, zmm %+ t3, zmm %+ sr          ; du
%assign l l+1
%endrep
    ; dg: zmm20 (2p,h0) zmm21 (2p+1,h0) zmm22 (2p,h1) zmm23 (2p+1,h1); du likewise in zmm8-11
    vmovdqu16 zmm31, [idx_ilv]
    ; A panels: row 2p = cvt(h1, h0) of row 2p
    vcvtne2ps2bf16 zmm12, zmm22, zmm20
    vcvtne2ps2bf16 zmm13, zmm23, zmm21
    vcvtne2ps2bf16 zmm14, zmm10, zmm8
    vcvtne2ps2bf16 zmm15, zmm11, zmm9
    mov r10, r9
    shl r10, 1                              ; row 2p within the block
    mov r11, r10
    shr r11, 4
    imul r11, r8
    add r11, rax
    and r10, 15
    shl r10, 6
    add r11, r10                            ; offset of row 2p
    mov rcx, [rbx+EB_DGA]
    vmovdqu16 [rcx+r11], zmm12
    vmovdqu16 [rcx+r11+64], zmm13
    mov rcx, [rbx+EB_DUA]
    vmovdqu16 [rcx+r11], zmm14
    vmovdqu16 [rcx+r11+64], zmm15
    ; B-layout rows (pair p) per half, into the scratch tiles
    vcvtne2ps2bf16 zmm12, zmm21, zmm20       ; dg h0: rows 2p, 2p+1
    vcvtne2ps2bf16 zmm13, zmm23, zmm22       ; dg h1
    vcvtne2ps2bf16 zmm14, zmm9, zmm8         ; du h0
    vcvtne2ps2bf16 zmm15, zmm11, zmm10       ; du h1
    vpermw zmm12, zmm31, zmm12
    vpermw zmm13, zmm31, zmm13
    vpermw zmm14, zmm31, zmm14
    vpermw zmm15, zmm31, zmm15
    mov r10, r9
    shl r10, 6
    vmovdqu16 [rsp+r10], zmm12
    vmovdqu16 [rsp+r10+1024], zmm13
    vmovdqu16 [rsp+r10+2048], zmm14
    vmovdqu16 [rsp+r10+3072], zmm15
    lea rsi, [rsi+r14*2]
    lea rdi, [rdi+r14*2]
    lea rdx, [rdx+r15*2]
    inc r9
    cmp r9, 16
    jb .pair
    ; transpose the four scratch tiles into the A^T panels: tile (j/16+h, i/32)
    mov r9, [rbx+EB_N]
    shr r9, 5                               ; krn
    mov r10, r13
    shr r10, 4
    imul r10, r9
    mov r11, r12
    shr r11, 5
    add r10, r11
    shl r10, 10                             ; offset of tile (j/16, i/32)
    shl r9, 10                              ; next 16-row block of A^T
%macro TTILE 2  ; scratch offset, destination register expression
%assign t 0
%rep 16
    vmovdqu32 zmm %+ t, [rsp + %1 + t*64]
%assign t t+1
%endrep
    TRANSPOSE16
%assign t 0
%rep 16
    vmovdqu32 [%2 + t*64], zmm %+ t
%assign t t+1
%endrep
%endmacro
    mov rcx, [rbx+EB_DGT]
    add rcx, r10
    TTILE 0, rcx
    add rcx, r9
    TTILE 1024, rcx
    mov rcx, [rbx+EB_DUT]
    add rcx, r10
    TTILE 2048, rcx
    add rcx, r9
    TTILE 3072, rcx
    mov rsp, rbp
    pop r15
    pop r14
    pop r13
    pop r12
    pop rbp
    pop rbx
    vzeroupper
    ret
