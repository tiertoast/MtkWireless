// x86_64 bluetoothd, macOS 26.7.2 (25G332), executable page 0x20a000.
.text
L_page:
.set page_rva, 0x20a000
.set features_return, 0x21674c
.set generic_backend, 0xb520f8
.set max_tx_octets, 0xb1cd04
.set max_tx_time, 0xb1cd06
.set submit_command, 0x173218
.set wait_exit, 0x20a02c
.set canary, 0xaa4608
.set canary_fail, 0x20a05d

.org 0x022
    jmp L_kick
    .fill 5, 1, 0x90

// Reuse only the verbose Local EDL initialization log. Its original
// continuation still stores the controller's maximum lengths.
.org 0xafc
    movzwl %r14w, %ecx
    movl %ecx, -0x44(%rbp)
    jmp L_local_edl_continuation
L_kick:
    // This helper can also be called while handling later link events.
    // Always make the original WAIT_FOR_LENGTH state write.
    cmpl $2, 0x84(%rbx)
    movl $3, 0x84(%rbx)
    jne L_done
    testl %edx, %edx // only links without mutual 2M support
    jne L_done
    cmpb $0, 0x46(%rbx) // central role
    jne L_done
    cmpw $0xeff, (%rbx)
    ja L_done
    .byte 0x48, 0x8d, 0x05 // lea features_return(%rip), %rax
    .long features_return - page_rva - (. - L_page) - 4
    cmpq %rax, 8(%rbp)
    jne L_done
    .byte 0x83, 0x3d // cmpl $0, generic_backend(%rip)
    .long generic_backend - page_rva - (. - L_page) - 5
    .byte 0
    jne L_done
    .byte 0x66, 0x81, 0x3d // cmpw $251, max_tx_octets(%rip)
    .long max_tx_octets - page_rva - (. - L_page) - 6
    .short 251
    jb L_done
    .byte 0x66, 0x81, 0x3d // cmpw $2120, max_tx_time(%rip)
    .long max_tx_time - page_rva - (. - L_page) - 6
    .short 2120
    jb L_done

    // The native features callback already validated the live connection.
    // Use the same queue as the native Set Data Length wrapper. Our
    // completion leaves readiness to the separate controller event.
    movl $0xc2, %edi // native command table entry for HCI opcode 0x2022
    leaq L_completion(%rip), %rsi
    movq %rbx, %rdx
    movl $251, %ecx
    movl $2120, %r8d
    xorl %eax, %eax // SysV variadic call has no vector arguments
    .byte 0x4c, 0x8b, 0x15 // mov canary(%rip), %r10
    .long canary - page_rva - (. - L_page) - 4
    movq (%r10), %r10
    cmpq -0x18(%rbp), %r10
    .byte 0x0f, 0x85
    .long canary_fail - page_rva - (. - L_page) - 4
    addq $0x20, %rsp
    popq %rbx
    popq %r14
    popq %rbp
    .byte 0xe9
    .long submit_command - page_rva - (. - L_page) - 4
L_done:
    .byte 0xe9
    .long wait_exit - page_rva - (. - L_page) - 4
L_completion:
    retq

.org 0xb9f, 0x90
L_local_edl_continuation:
