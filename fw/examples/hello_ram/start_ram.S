    .section .text.start
    .globl _start_ram
    .extern ram_main
    .extern _bss_start
    .extern _bss_end

_start_ram:
    addi sp, sp, -16
    sw ra, 12(sp)

    la t0, _bss_start
    la t1, _bss_end
1:
    bgeu t0, t1, 2f
    sw zero, 0(t0)
    addi t0, t0, 4
    j 1b
2:
    call ram_main

    lw ra, 12(sp)
    addi sp, sp, 16
    ret
