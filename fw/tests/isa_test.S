/* Comprehensive RV32I ISA self-test.
 * Writes 0xCAFEBABE to LED_MATRIX (0x10000010) on PASS,
 * or (0xDEAD0000 | test_id) on FAIL.
 */
    .section .text.start
    .globl _start

.macro FAIL id
    li s0, 0x10000010
    li t6, (0xDEAD0000 | \id)
    sw t6, 0(s0)
1:  j 1b
.endm

_start:
    /* Test 1: x0 immutability */
    li x0, 0x12345678
    addi x0, x0, 5
    bne x0, zero, fail_1

    /* Test 2: LUI & ADDI */
    li t0, 0x12345000
    addi t0, t0, 0x678
    lui t1, 0x12345
    addi t1, t1, 0x678
    bne t0, t1, fail_2

    /* Test 3: ADD, SUB, XOR, OR, AND */
    li a0, 100
    li a1, 42
    add t0, a0, a1
    li t1, 142
    bne t0, t1, fail_3
    sub t0, a0, a1
    li t1, 58
    bne t0, t1, fail_3
    xor t0, a0, a1
    li t1, (100 ^ 42)
    bne t0, t1, fail_3
    or t0, a0, a1
    li t1, (100 | 42)
    bne t0, t1, fail_3
    and t0, a0, a1
    li t1, (100 & 42)
    bne t0, t1, fail_3

    /* Test 4: XORI, ORI, ANDI */
    li a0, 0xAA
    xori t0, a0, 0xFF
    li t1, 0x55
    bne t0, t1, fail_4
    ori t0, a0, 0x05
    li t1, 0xAF
    bne t0, t1, fail_4
    andi t0, a0, 0x0F
    li t1, 0x0A
    bne t0, t1, fail_4

    /* Test 5: Shifts SLL, SRL, SRA, SLLI, SRLI, SRAI */
    li a0, -16          /* 0xFFFFFFF0 */
    li a1, 2
    slli t0, a0, 4
    li t1, -256
    bne t0, t1, fail_5
    srli t0, a0, 4
    li t1, 0x0FFFFFFF
    bne t0, t1, fail_5
    srai t0, a0, 2
    li t1, -4
    bne t0, t1, fail_5
    sll t0, a0, a1
    li t1, -64
    bne t0, t1, fail_5
    srl t0, a0, a1
    li t1, 0x3FFFFFFC
    bne t0, t1, fail_5
    sra t0, a0, a1
    li t1, -4
    bne t0, t1, fail_5

    /* Test 6: SLT, SLTU, SLTI, SLTIU */
    li a0, -1
    li a1, 1
    slt t0, a0, a1
    li t1, 1
    bne t0, t1, fail_6
    sltu t0, a0, a1
    bne t0, zero, fail_6
    slti t0, a0, 0
    bne t0, t1, fail_6
    sltiu t0, a0, 1
    bne t0, zero, fail_6

    /* Test 7: Branches BEQ, BNE, BLT, BGE, BLTU, BGEU */
    li a0, -5
    li a1, 3
    beq a0, a1, fail_7
    blt a1, a0, fail_7
    bge a0, a1, fail_7
    bltu a0, a1, fail_7
    bgeu a1, a0, fail_7

    /* Test 8: AUIPC */
here_auipc:
    auipc t0, 0
    la t1, here_auipc
    bne t0, t1, fail_8

    /* Test 9: JAL & JALR (including bit 0 mask) */
    jal ra, sub_func
    li t1, 0xABCD
    bne a0, t1, fail_9
    la t0, jalr_target
    ori t0, t0, 1       /* Set LSB to verify hardware clears bit 0 */
    jalr ra, t0, 0
    j fail_9
jalr_target:
    /* Returned here properly */

    /* Test 10: Memory SW/LW, SH/LH/LHU, SB/LB/LBU across byte offsets 0..3 */
    li s1, 0x00002000
    li t0, 0x89ABCDEF
    sw t0, 0(s1)
    lw t1, 0(s1)
    bne t0, t1, fail_10

    lb t1, 0(s1)        /* 0xEF -> -17 */
    li t2, -17
    bne t1, t2, fail_10
    lbu t1, 0(s1)
    li t2, 0xEF
    bne t1, t2, fail_10

    lb t1, 1(s1)        /* 0xCD -> -51 */
    li t2, -51
    bne t1, t2, fail_10
    lbu t1, 2(s1)       /* 0xAB */
    li t2, 0xAB
    bne t1, t2, fail_10
    lbu t1, 3(s1)       /* 0x89 */
    li t2, 0x89
    bne t1, t2, fail_10

    lh t1, 0(s1)        /* 0xCDEF -> -12817 */
    li t2, 0xFFFFCDEF
    bne t1, t2, fail_10
    lhu t1, 2(s1)       /* 0x89AB */
    li t2, 0x89AB
    bne t1, t2, fail_10

    /* SB and SH at different offsets */
    li t0, 0x11223344
    sw t0, 4(s1)
    li t0, 0x55
    sb t0, 5(s1)
    li t0, 0x6677
    sh t0, 6(s1)
    lw t1, 4(s1)
    li t2, 0x66775544
    bne t1, t2, fail_10

    /* Test 11: FENCE (NOP) */
    fence

    /* PASS */
    li s0, 0x10000010
    li t0, 0xCAFEBABE
    sw t0, 0(s0)
pass_loop:
    j pass_loop

sub_func:
    li a0, 0xABCD
    ret

fail_1:  FAIL 1
fail_2:  FAIL 2
fail_3:  FAIL 3
fail_4:  FAIL 4
fail_5:  FAIL 5
fail_6:  FAIL 6
fail_7:  FAIL 7
fail_8:  FAIL 8
fail_9:  FAIL 9
fail_10: FAIL 10
