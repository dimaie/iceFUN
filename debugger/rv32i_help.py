"""
rv32i_help.py - Comprehensive RV32I Instruction, Pseudo-Instruction, and Directive Help Catalog.

Provides instant, non-blocking in-memory lookup and formatted hover tooltip strings
for every RV32I command supported by the assembler, disassembler, and code editor.
"""

from dataclasses import dataclass
import textwrap
from typing import Dict, Optional


@dataclass(frozen=True)
class InstructionHelp:
    mnemonic: str
    syntax: str
    kind: str
    operation: str
    description: str
    expansion: str = ""


def _build_help_catalog() -> Dict[str, InstructionHelp]:
    entries = [
        # ------------------------------------------------------------------
        # Base RV32I: U-type (Upper Immediate)
        # ------------------------------------------------------------------
        InstructionHelp(
            "lui",
            "lui rd, imm20",
            "U-type",
            "rd = imm20 << 12",
            "Load Upper Immediate: places the 20-bit immediate into bits [31:12] of rd and zeroes bits [11:0].",
        ),
        InstructionHelp(
            "auipc",
            "auipc rd, imm20",
            "U-type",
            "rd = pc + (imm20 << 12)",
            "Add Upper Immediate to PC: computes a PC-relative 32-bit address using the 20-bit upper immediate.",
        ),
        # ------------------------------------------------------------------
        # Base RV32I: Jumps
        # ------------------------------------------------------------------
        InstructionHelp(
            "jal",
            "jal rd, target  |  jal target",
            "J-type",
            "rd = pc + 4; pc = pc + sext(imm21)",
            "Jump and Link: saves return address (pc + 4) in rd (defaults to ra) and jumps within +/-1 MiB.",
        ),
        InstructionHelp(
            "jalr",
            "jalr rd, offset(rs1)  |  jalr rs1",
            "I-type",
            "t = pc + 4; pc = (rs1 + sext(imm12)) & ~1; rd = t",
            "Jump and Link Register: indirect jump to (rs1 + offset) with LSB cleared; saves pc + 4 in rd.",
        ),
        # ------------------------------------------------------------------
        # Base RV32I: Conditional Branches
        # ------------------------------------------------------------------
        InstructionHelp(
            "beq",
            "beq rs1, rs2, target",
            "B-type",
            "if (rs1 == rs2) pc = pc + sext(imm13)",
            "Branch if Equal: jumps to PC-relative target (+/-4 KiB) when rs1 equals rs2.",
        ),
        InstructionHelp(
            "bne",
            "bne rs1, rs2, target",
            "B-type",
            "if (rs1 != rs2) pc = pc + sext(imm13)",
            "Branch if Not Equal: jumps to PC-relative target when rs1 differs from rs2.",
        ),
        InstructionHelp(
            "blt",
            "blt rs1, rs2, target",
            "B-type",
            "if ((int32_t)rs1 < (int32_t)rs2) pc += sext(imm13)",
            "Branch if Less Than (signed): compares rs1 and rs2 as two's-complement signed 32-bit integers.",
        ),
        InstructionHelp(
            "bge",
            "bge rs1, rs2, target",
            "B-type",
            "if ((int32_t)rs1 >= (int32_t)rs2) pc += sext(imm13)",
            "Branch if Greater or Equal (signed): compares rs1 and rs2 as signed 32-bit integers.",
        ),
        InstructionHelp(
            "bltu",
            "bltu rs1, rs2, target",
            "B-type",
            "if ((uint32_t)rs1 < (uint32_t)rs2) pc += sext(imm13)",
            "Branch if Less Than (unsigned): compares rs1 and rs2 as unsigned 32-bit integers.",
        ),
        InstructionHelp(
            "bgeu",
            "bgeu rs1, rs2, target",
            "B-type",
            "if ((uint32_t)rs1 >= (uint32_t)rs2) pc += sext(imm13)",
            "Branch if Greater or Equal (unsigned): compares rs1 and rs2 as unsigned 32-bit integers.",
        ),
        # ------------------------------------------------------------------
        # Base RV32I: Loads
        # ------------------------------------------------------------------
        InstructionHelp(
            "lb",
            "lb rd, offset(rs1)",
            "I-type (Load)",
            "rd = sext((int8_t)MEM[rs1 + sext(imm12)])",
            "Load Byte (signed): fetches 8-bit byte at (rs1 + offset) and sign-extends it to 32 bits.",
        ),
        InstructionHelp(
            "lh",
            "lh rd, offset(rs1)",
            "I-type (Load)",
            "rd = sext((int16_t)MEM16[rs1 + sext(imm12)])",
            "Load Halfword (signed): fetches 16-bit halfword at (rs1 + offset) and sign-extends it to 32 bits.",
        ),
        InstructionHelp(
            "lw",
            "lw rd, offset(rs1)",
            "I-type (Load)",
            "rd = MEM32[rs1 + sext(imm12)]",
            "Load Word: fetches a 32-bit word from (rs1 + offset) into rd.",
        ),
        InstructionHelp(
            "lbu",
            "lbu rd, offset(rs1)",
            "I-type (Load)",
            "rd = (uint32_t)MEM8[rs1 + sext(imm12)]",
            "Load Byte Unsigned: fetches 8-bit byte at (rs1 + offset) and zero-extends it to 32 bits.",
        ),
        InstructionHelp(
            "lhu",
            "lhu rd, offset(rs1)",
            "I-type (Load)",
            "rd = (uint32_t)MEM16[rs1 + sext(imm12)]",
            "Load Halfword Unsigned: fetches 16-bit halfword at (rs1 + offset) and zero-extends it to 32 bits.",
        ),
        # ------------------------------------------------------------------
        # Base RV32I: Stores
        # ------------------------------------------------------------------
        InstructionHelp(
            "sb",
            "sb rs2, offset(rs1)",
            "S-type (Store)",
            "MEM8[rs1 + sext(imm12)] = rs2[7:0]",
            "Store Byte: writes the lowest 8 bits of rs2 to memory at (rs1 + offset).",
        ),
        InstructionHelp(
            "sh",
            "sh rs2, offset(rs1)",
            "S-type (Store)",
            "MEM16[rs1 + sext(imm12)] = rs2[15:0]",
            "Store Halfword: writes the lowest 16 bits of rs2 to memory at (rs1 + offset).",
        ),
        InstructionHelp(
            "sw",
            "sw rs2, offset(rs1)",
            "S-type (Store)",
            "MEM32[rs1 + sext(imm12)] = rs2",
            "Store Word: writes all 32 bits of rs2 to memory at (rs1 + offset).",
        ),
        # ------------------------------------------------------------------
        # Base RV32I: Immediate Arithmetic & Logic
        # ------------------------------------------------------------------
        InstructionHelp(
            "addi",
            "addi rd, rs1, imm12",
            "I-type (ALU)",
            "rd = rs1 + sext(imm12)",
            "Add Immediate: adds sign-extended 12-bit immediate (-2048..2047) to rs1 (ignores overflow).",
        ),
        InstructionHelp(
            "slti",
            "slti rd, rs1, imm12",
            "I-type (ALU)",
            "rd = ((int32_t)rs1 < sext(imm12)) ? 1 : 0",
            "Set Less Than Immediate (signed): sets rd to 1 if signed rs1 < sign-extended imm12, else 0.",
        ),
        InstructionHelp(
            "sltiu",
            "sltiu rd, rs1, imm12",
            "I-type (ALU)",
            "rd = ((uint32_t)rs1 < (uint32_t)sext(imm12)) ? 1 : 0",
            "Set Less Than Immediate Unsigned: sets rd to 1 if unsigned rs1 < sign-extended imm12, else 0.",
        ),
        InstructionHelp(
            "xori",
            "xori rd, rs1, imm12",
            "I-type (ALU)",
            "rd = rs1 ^ sext(imm12)",
            "XOR Immediate: bitwise exclusive-OR of rs1 with sign-extended 12-bit immediate.",
        ),
        InstructionHelp(
            "ori",
            "ori rd, rs1, imm12",
            "I-type (ALU)",
            "rd = rs1 | sext(imm12)",
            "OR Immediate: bitwise OR of rs1 with sign-extended 12-bit immediate.",
        ),
        InstructionHelp(
            "andi",
            "andi rd, rs1, imm12",
            "I-type (ALU)",
            "rd = rs1 & sext(imm12)",
            "AND Immediate: bitwise AND of rs1 with sign-extended 12-bit immediate.",
        ),
        InstructionHelp(
            "slli",
            "slli rd, rs1, shamt",
            "I-type (Shift)",
            "rd = rs1 << (shamt & 0x1F)",
            "Shift Left Logical Immediate: shifts rs1 left by 0..31 bits, shifting zeroes into LSBs.",
        ),
        InstructionHelp(
            "srli",
            "srli rd, rs1, shamt",
            "I-type (Shift)",
            "rd = (uint32_t)rs1 >> (shamt & 0x1F)",
            "Shift Right Logical Immediate: shifts rs1 right by 0..31 bits, shifting zeroes into MSBs.",
        ),
        InstructionHelp(
            "srai",
            "srai rd, rs1, shamt",
            "I-type (Shift)",
            "rd = (int32_t)rs1 >> (shamt & 0x1F)",
            "Shift Right Arithmetic Immediate: shifts rs1 right by 0..31 bits while preserving sign bit [31].",
        ),
        # ------------------------------------------------------------------
        # Base RV32I: Register-Register Arithmetic & Logic
        # ------------------------------------------------------------------
        InstructionHelp(
            "add",
            "add rd, rs1, rs2",
            "R-type",
            "rd = rs1 + rs2",
            "Add: adds rs1 and rs2 modulo 2^32 (no arithmetic overflow trap).",
        ),
        InstructionHelp(
            "sub",
            "sub rd, rs1, rs2",
            "R-type",
            "rd = rs1 - rs2",
            "Subtract: computes rs1 - rs2 modulo 2^32.",
        ),
        InstructionHelp(
            "sll",
            "sll rd, rs1, rs2",
            "R-type",
            "rd = rs1 << (rs2 & 0x1F)",
            "Shift Left Logical: shifts rs1 left by the low 5 bits of rs2, filling LSBs with zero.",
        ),
        InstructionHelp(
            "slt",
            "slt rd, rs1, rs2",
            "R-type",
            "rd = ((int32_t)rs1 < (int32_t)rs2) ? 1 : 0",
            "Set Less Than (signed): sets rd to 1 if signed rs1 < signed rs2, else 0.",
        ),
        InstructionHelp(
            "sltu",
            "sltu rd, rs1, rs2",
            "R-type",
            "rd = ((uint32_t)rs1 < (uint32_t)rs2) ? 1 : 0",
            "Set Less Than Unsigned: sets rd to 1 if unsigned rs1 < unsigned rs2, else 0.",
        ),
        InstructionHelp(
            "xor",
            "xor rd, rs1, rs2",
            "R-type",
            "rd = rs1 ^ rs2",
            "Bitwise XOR: computes bitwise exclusive-OR of rs1 and rs2.",
        ),
        InstructionHelp(
            "srl",
            "srl rd, rs1, rs2",
            "R-type",
            "rd = (uint32_t)rs1 >> (rs2 & 0x1F)",
            "Shift Right Logical: shifts rs1 right by the low 5 bits of rs2, filling MSBs with zero.",
        ),
        InstructionHelp(
            "sra",
            "sra rd, rs1, rs2",
            "R-type",
            "rd = (int32_t)rs1 >> (rs2 & 0x1F)",
            "Shift Right Arithmetic: shifts rs1 right by the low 5 bits of rs2, replicating sign bit [31].",
        ),
        InstructionHelp(
            "or",
            "or rd, rs1, rs2",
            "R-type",
            "rd = rs1 | rs2",
            "Bitwise OR: computes bitwise inclusive-OR of rs1 and rs2.",
        ),
        InstructionHelp(
            "and",
            "and rd, rs1, rs2",
            "R-type",
            "rd = rs1 & rs2",
            "Bitwise AND: computes bitwise AND of rs1 and rs2.",
        ),
        # ------------------------------------------------------------------
        # System, Memory Ordering & Zicsr
        # ------------------------------------------------------------------
        InstructionHelp(
            "fence",
            "fence",
            "System",
            "Order memory / I/O accesses",
            "Memory Fence: enforces ordering between preceding and succeeding device I/O and memory operations.",
        ),
        InstructionHelp(
            "fence.i",
            "fence.i",
            "System",
            "Synchronize instruction & data streams",
            "Instruction Fence: flushes/synchronizes instruction fetch after writing code into RAM.",
        ),
        InstructionHelp(
            "ecall",
            "ecall",
            "System",
            "Raise environment-call exception",
            "Environment Call: transfers control to the execution environment / trap handler.",
        ),
        InstructionHelp(
            "ebreak",
            "ebreak",
            "System",
            "Halt CPU / trigger debug breakpoint",
            "Environment Break: halts the RV32I core for the hardware debugger or restarts the monitor.",
        ),
        InstructionHelp(
            "csrrw",
            "csrrw rd, csr, rs1",
            "Zicsr",
            "t = CSR[csr]; CSR[csr] = rs1; rd = t",
            "Atomic Read/Write CSR: swaps CSR value with rs1 (skips read side-effects if rd == x0).",
        ),
        InstructionHelp(
            "csrrs",
            "csrrs rd, csr, rs1",
            "Zicsr",
            "t = CSR[csr]; CSR[csr] = t | rs1; rd = t",
            "Atomic Read and Set Bits in CSR: reads CSR into rd and sets any bit that is 1 in rs1.",
        ),
        InstructionHelp(
            "csrrc",
            "csrrc rd, csr, rs1",
            "Zicsr",
            "t = CSR[csr]; CSR[csr] = t & ~rs1; rd = t",
            "Atomic Read and Clear Bits in CSR: reads CSR into rd and clears any bit that is 1 in rs1.",
        ),
        InstructionHelp(
            "csrrwi",
            "csrrwi rd, csr, uimm5",
            "Zicsr",
            "t = CSR[csr]; CSR[csr] = uimm5; rd = t",
            "Atomic Read/Write CSR Immediate: writes 5-bit zero-extended immediate to CSR and returns old value.",
        ),
        InstructionHelp(
            "csrrsi",
            "csrrsi rd, csr, uimm5",
            "Zicsr",
            "t = CSR[csr]; CSR[csr] = t | uimm5; rd = t",
            "Atomic Read and Set Bits in CSR Immediate: sets CSR bits specified by 5-bit unsigned immediate.",
        ),
        InstructionHelp(
            "csrrci",
            "csrrci rd, csr, uimm5",
            "Zicsr",
            "t = CSR[csr]; CSR[csr] = t & ~uimm5; rd = t",
            "Atomic Read and Clear Bits in CSR Immediate: clears CSR bits specified by 5-bit unsigned immediate.",
        ),
        # ------------------------------------------------------------------
        # Pseudo-instructions
        # ------------------------------------------------------------------
        InstructionHelp(
            "nop",
            "nop",
            "Pseudo",
            "No operation (pc += 4)",
            "No Operation: advances PC without modifying architectural registers or memory.",
            expansion="addi x0, x0, 0",
        ),
        InstructionHelp(
            "li",
            "li rd, imm32",
            "Pseudo",
            "rd = imm32",
            "Load Immediate: materializes any 32-bit constant into rd using 1 or 2 instructions.",
            expansion="addi rd, x0, imm12  OR  lui rd, hi20; addi rd, rd, lo12",
        ),
        InstructionHelp(
            "la",
            "la rd, symbol",
            "Pseudo",
            "rd = address(symbol)",
            "Load Address: loads the 32-bit address of a label or symbol into rd.",
            expansion="lui rd, %hi(sym); addi rd, rd, %lo(sym)",
        ),
        InstructionHelp(
            "mv",
            "mv rd, rs1",
            "Pseudo",
            "rd = rs1",
            "Move Register: copies the 32-bit value of rs1 into rd.",
            expansion="addi rd, rs1, 0",
        ),
        InstructionHelp(
            "not",
            "not rd, rs1",
            "Pseudo",
            "rd = ~rs1",
            "Bitwise NOT: computes the one's complement of rs1.",
            expansion="xori rd, rs1, -1",
        ),
        InstructionHelp(
            "neg",
            "neg rd, rs1",
            "Pseudo",
            "rd = -rs1",
            "Negate: computes the two's-complement negation (0 - rs1).",
            expansion="sub rd, x0, rs1",
        ),
        InstructionHelp(
            "seqz",
            "seqz rd, rs1",
            "Pseudo",
            "rd = (rs1 == 0) ? 1 : 0",
            "Set if Equal to Zero: sets rd to 1 if rs1 is 0, else 0.",
            expansion="sltiu rd, rs1, 1",
        ),
        InstructionHelp(
            "snez",
            "snez rd, rs1",
            "Pseudo",
            "rd = (rs1 != 0) ? 1 : 0",
            "Set if Not Equal to Zero: sets rd to 1 if rs1 is non-zero, else 0.",
            expansion="sltu rd, x0, rs1",
        ),
        InstructionHelp(
            "sltz",
            "sltz rd, rs1",
            "Pseudo",
            "rd = ((int32_t)rs1 < 0) ? 1 : 0",
            "Set if Less Than Zero (signed): sets rd to 1 if rs1 is negative, else 0.",
            expansion="slt rd, rs1, x0",
        ),
        InstructionHelp(
            "sgtz",
            "sgtz rd, rs1",
            "Pseudo",
            "rd = ((int32_t)rs1 > 0) ? 1 : 0",
            "Set if Greater Than Zero (signed): sets rd to 1 if rs1 > 0, else 0.",
            expansion="slt rd, x0, rs1",
        ),
        InstructionHelp(
            "beqz",
            "beqz rs1, target",
            "Pseudo (Branch)",
            "if (rs1 == 0) pc = target",
            "Branch if Equal to Zero: jumps to target when rs1 == 0.",
            expansion="beq rs1, x0, target",
        ),
        InstructionHelp(
            "bnez",
            "bnez rs1, target",
            "Pseudo (Branch)",
            "if (rs1 != 0) pc = target",
            "Branch if Not Equal to Zero: jumps to target when rs1 != 0.",
            expansion="bne rs1, x0, target",
        ),
        InstructionHelp(
            "blez",
            "blez rs1, target",
            "Pseudo (Branch)",
            "if ((int32_t)rs1 <= 0) pc = target",
            "Branch if Less or Equal to Zero (signed): jumps to target when rs1 <= 0.",
            expansion="bge x0, rs1, target",
        ),
        InstructionHelp(
            "bgez",
            "bgez rs1, target",
            "Pseudo (Branch)",
            "if ((int32_t)rs1 >= 0) pc = target",
            "Branch if Greater or Equal to Zero (signed): jumps to target when rs1 >= 0.",
            expansion="bge rs1, x0, target",
        ),
        InstructionHelp(
            "bltz",
            "bltz rs1, target",
            "Pseudo (Branch)",
            "if ((int32_t)rs1 < 0) pc = target",
            "Branch if Less Than Zero (signed): jumps to target when rs1 < 0.",
            expansion="blt rs1, x0, target",
        ),
        InstructionHelp(
            "bgtz",
            "bgtz rs1, target",
            "Pseudo (Branch)",
            "if ((int32_t)rs1 > 0) pc = target",
            "Branch if Greater Than Zero (signed): jumps to target when rs1 > 0.",
            expansion="blt x0, rs1, target",
        ),
        InstructionHelp(
            "bgt",
            "bgt rs1, rs2, target",
            "Pseudo (Branch)",
            "if ((int32_t)rs1 > (int32_t)rs2) pc = target",
            "Branch if Greater Than (signed): jumps to target when signed rs1 > rs2.",
            expansion="blt rs2, rs1, target",
        ),
        InstructionHelp(
            "ble",
            "ble rs1, rs2, target",
            "Pseudo (Branch)",
            "if ((int32_t)rs1 <= (int32_t)rs2) pc = target",
            "Branch if Less or Equal (signed): jumps to target when signed rs1 <= rs2.",
            expansion="bge rs2, rs1, target",
        ),
        InstructionHelp(
            "bgtu",
            "bgtu rs1, rs2, target",
            "Pseudo (Branch)",
            "if ((uint32_t)rs1 > (uint32_t)rs2) pc = target",
            "Branch if Greater Than (unsigned): jumps to target when unsigned rs1 > rs2.",
            expansion="bltu rs2, rs1, target",
        ),
        InstructionHelp(
            "bleu",
            "bleu rs1, rs2, target",
            "Pseudo (Branch)",
            "if ((uint32_t)rs1 <= (uint32_t)rs2) pc = target",
            "Branch if Less or Equal (unsigned): jumps to target when unsigned rs1 <= rs2.",
            expansion="bgeu rs2, rs1, target",
        ),
        InstructionHelp(
            "j",
            "j target",
            "Pseudo (Jump)",
            "pc = target",
            "Unconditional Jump: jumps to PC-relative target (+/-1 MiB) without saving return address.",
            expansion="jal x0, target",
        ),
        InstructionHelp(
            "jr",
            "jr rs1",
            "Pseudo (Jump)",
            "pc = rs1 & ~1",
            "Jump Register: jumps to the 32-bit address in rs1 without saving a return address.",
            expansion="jalr x0, 0(rs1)",
        ),
        InstructionHelp(
            "ret",
            "ret",
            "Pseudo (Jump)",
            "pc = ra & ~1",
            "Return from Subroutine: jumps back to the caller address stored in ra (x1).",
            expansion="jalr x0, 0(ra)",
        ),
        InstructionHelp(
            "call",
            "call target",
            "Pseudo (Call)",
            "ra = pc + 4; pc = target",
            "Call Subroutine: saves return address in ra and invokes target (1 or 2 instructions).",
            expansion="jal ra, target  OR  auipc ra, hi20; jalr ra, lo12(ra)",
        ),
        # ------------------------------------------------------------------
        # Assembler Directives
        # ------------------------------------------------------------------
        InstructionHelp(
            ".org",
            ".org addr",
            "Directive",
            "Sets assembly location counter PC = addr",
            "Origin Directive: sets the base address (default 0x2000) or zero-pads forward to addr.",
        ),
        InstructionHelp(
            ".text",
            ".text",
            "Directive",
            "Selects code section",
            "Text Section Directive: marks subsequent instructions as executable program code.",
        ),
        InstructionHelp(
            ".data",
            ".data",
            "Directive",
            "Selects initialized data section",
            "Data Section Directive: marks subsequent definitions as initialized read/write data.",
        ),
        InstructionHelp(
            ".rodata",
            ".rodata",
            "Directive",
            "Selects read-only data section",
            "Read-Only Data Directive: marks subsequent constants/strings as read-only data.",
        ),
        InstructionHelp(
            ".bss",
            ".bss",
            "Directive",
            "Selects zero-initialized data section",
            "BSS Section Directive: marks uninitialized/zero-initialized static variables.",
        ),
        InstructionHelp(
            ".section",
            ".section name",
            "Directive",
            "Selects named output section",
            "Section Directive: accepted for compatibility with GNU assembly listings.",
        ),
        InstructionHelp(
            ".globl",
            ".globl symbol",
            "Directive",
            "Marks symbol globally visible",
            "Global Symbol Directive: exports symbol visibility (alias for .global).",
        ),
        InstructionHelp(
            ".global",
            ".global symbol",
            "Directive",
            "Marks symbol globally visible",
            "Global Symbol Directive: exports symbol visibility across translation units.",
        ),
        InstructionHelp(
            ".extern",
            ".extern symbol",
            "Directive",
            "Declares external symbol",
            "External Symbol Directive: declares a symbol defined elsewhere.",
        ),
        InstructionHelp(
            ".local",
            ".local symbol",
            "Directive",
            "Marks symbol file-local",
            "Local Symbol Directive: restricts symbol visibility to the current translation unit.",
        ),
        InstructionHelp(
            ".word",
            ".word expr [, expr ...]",
            "Directive",
            "Emits 32-bit little-endian integer(s)",
            "Emit Word(s): places one or more 32-bit values or symbol addresses into output.",
        ),
        InstructionHelp(
            ".half",
            ".half expr [, expr ...]",
            "Directive",
            "Emits 16-bit little-endian integer(s)",
            "Emit Halfword(s): places one or more 16-bit values into output (alias .hword).",
        ),
        InstructionHelp(
            ".hword",
            ".hword expr [, expr ...]",
            "Directive",
            "Emits 16-bit little-endian integer(s)",
            "Emit Halfword(s): places one or more 16-bit values into output (alias .half).",
        ),
        InstructionHelp(
            ".byte",
            ".byte expr [, expr ...]",
            "Directive",
            "Emits 8-bit byte(s)",
            "Emit Byte(s): places one or more 8-bit values into output.",
        ),
        InstructionHelp(
            ".dword",
            ".dword expr [, expr ...]",
            "Directive",
            "Emits 64-bit little-endian integer(s)",
            "Emit Doubleword(s): places one or more 64-bit values into output.",
        ),
        InstructionHelp(
            ".ascii",
            '.ascii "text"',
            "Directive",
            "Emits raw ASCII/escaped bytes (no NUL)",
            "Emit String Bytes: writes string literal characters without a trailing '\\0' terminator.",
        ),
        InstructionHelp(
            ".asciz",
            '.asciz "text"',
            "Directive",
            "Emits NUL-terminated string",
            "Emit C String: writes string literal characters followed by a '\\0' byte (alias .string).",
        ),
        InstructionHelp(
            ".string",
            '.string "text"',
            "Directive",
            "Emits NUL-terminated string",
            "Emit C String: writes string literal characters followed by a '\\0' byte (alias .asciz).",
        ),
        InstructionHelp(
            ".space",
            ".space count",
            "Directive",
            "Reserves count zero bytes",
            "Reserve Space: emits count zero bytes at the current location counter (alias .zero / .skip).",
        ),
        InstructionHelp(
            ".zero",
            ".zero count",
            "Directive",
            "Reserves count zero bytes",
            "Zero Fill: emits count zero bytes at the current location counter (alias .space / .skip).",
        ),
        InstructionHelp(
            ".skip",
            ".skip count",
            "Directive",
            "Reserves count zero bytes",
            "Skip Bytes: emits count zero bytes at the current location counter (alias .space / .zero).",
        ),
        InstructionHelp(
            ".equ",
            ".equ NAME, expr",
            "Directive",
            "Defines constant NAME = expr",
            "Constant Definition: binds a symbolic name to a constant integer expression (alias .set).",
        ),
        InstructionHelp(
            ".set",
            ".set NAME, expr",
            "Directive",
            "Defines constant NAME = expr",
            "Constant Definition: binds a symbolic name to a constant integer expression (alias .equ).",
        ),
        InstructionHelp(
            ".align",
            ".align pow2",
            "Directive",
            "Zero-pads PC to 2^pow2 byte boundary",
            "Power-of-Two Alignment: pads output with zero bytes until PC is a multiple of (1 << pow2).",
        ),
        InstructionHelp(
            ".p2align",
            ".p2align pow2",
            "Directive",
            "Zero-pads PC to 2^pow2 byte boundary",
            "Power-of-Two Alignment: pads output with zero bytes until PC is a multiple of (1 << pow2).",
        ),
        InstructionHelp(
            ".balign",
            ".balign bytes",
            "Directive",
            "Zero-pads PC to byte boundary",
            "Byte Alignment: pads output with zero bytes until PC is a multiple of bytes.",
        ),
        InstructionHelp(
            ".file",
            '.file id "path"',
            "Directive",
            "Associates debug file ID with path",
            "DWARF File Directive: maps source file index id for .loc source-line tracking.",
        ),
        InstructionHelp(
            ".loc",
            ".loc file_id line [col]",
            "Directive",
            "Records source location for next instruction",
            "DWARF Line Directive: tags following machine instructions with source file and line number.",
        ),
    ]
    return {item.mnemonic.lower(): item for item in entries}


RV32I_HELP: Dict[str, InstructionHelp] = _build_help_catalog()


def get_instruction_help(token: str) -> Optional[InstructionHelp]:
    """Looks up an RV32I instruction, pseudo-instruction, or directive by mnemonic."""
    if not token:
        return None
    return RV32I_HELP.get(token.strip().lower())


def format_instruction_help(token: str) -> Optional[str]:
    """Formats a concise multi-line tooltip for an RV32I assembly command."""
    entry = get_instruction_help(token)
    if entry is None:
        return None

    lines = [
        f"{entry.syntax}   [{entry.kind}]",
        f"Op: {entry.operation}",
    ]
    if entry.expansion:
        lines.append(f"Expands: {entry.expansion}")
    wrapped = textwrap.fill(entry.description, width=64)
    lines.append(wrapped)
    return "\n".join(lines)


def _is_asm_ident_char(ch: str) -> bool:
    return ch.isalnum() or ch in ("_", ".")


def extract_asm_token_at(line: str, col: int) -> Optional[str]:
    """Extracts the assembly mnemonic/directive token under 0-based `col` in `line`."""
    if not line or col < 0 or col >= len(line):
        return None
    if not _is_asm_ident_char(line[col]):
        return None

    start = col
    while start > 0 and _is_asm_ident_char(line[start - 1]):
        start -= 1
    end = col + 1
    while end < len(line) and _is_asm_ident_char(line[end]):
        end += 1

    tok = line[start:end]
    return tok if tok else None
