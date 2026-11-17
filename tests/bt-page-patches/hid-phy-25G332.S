// x86_64 macOS 26.7.2 25G332. Both edits fit the same executable page.
.text
L_page:
.set wait_entry, 0x20a016
.set wait_exit, 0x20a02c
.set features_return, 0x21674c
.set generic_backend, 0xb520f8
.set set_phy, 0x20ad40
.set submit, 0x20ae24
.set canary, 0xaa4608
.set canary_fail, 0x20a05d

.org wait_entry - 0x20a000
L_wait:
    jmp L_kick
    .fill 7, 1, 0x90

// Reuse Set PHY's verbose request logging block. Its inputs are already in
// the submit registers. The native error logger remains at 0x20ae42.
.org 0xdac
L_log:
    jmp L_submit

L_kick:
    // Preserve the original readiness state write on every branch here.
    cmpl $2, 0x84(%rbx)
    movl $4, 0x84(%rbx)
    jne L_done
    testl %esi, %esi
    jne L_done
    cmpb $0, 0x46(%rbx) // central role
    jne L_done
    cmpw $0xeff, (%rbx)
    ja L_done
    .byte 0x48, 0x8d, 0x05 // lea features_return(%rip), %rax
    .long features_return - 0x20a000 - (. - L_page) - 4
    cmpq %rax, 8(%rbp)
    jne L_done
    .byte 0x83, 0x3d // cmpl $0, generic_backend(%rip)
    .long generic_backend - 0x20a000 - (. - L_page) - 5
    .byte 0
    jne L_done

    // Native Set PHY(conn, all_phys=3, tx=0, rx=0, options=0).
    // No PHY preference. The controller reports its real PHY, even if unchanged.
    movq %rbx, %rdi
    pushq $3
    popq %rsi
    xorl %edx, %edx
    xorl %ecx, %ecx
    xorl %r8d, %r8d
    // Reproduce the readiness function's checked epilogue, then tail call
    // Set PHY. No return PC in this borrowed region crosses a native call.
    .byte 0x48, 0x8b, 0x05
    .long canary - 0x20a000 - (. - L_page) - 4
    movq (%rax), %rax
    cmpq -0x18(%rbp), %rax
    .byte 0x0f, 0x85
    .long canary_fail - 0x20a000 - (. - L_page) - 4
    addq $0x20, %rsp
    popq %rbx
    popq %r14
    popq %rbp
    .byte 0xe9
    .long set_phy - 0x20a000 - (. - L_page) - 4
L_done:
    .byte 0xe9
    .long wait_exit - 0x20a000 - (. - L_page) - 4

.org submit - 0x20a000, 0x90
L_submit:
