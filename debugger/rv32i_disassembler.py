"""
rv32i_disassembler.py - Complete RISC-V RV32I Disassembler for iceFUN Hardware Debugger.

Decodes 32-bit little-endian RV32I machine code words into structured instruction rows
with standard ABI register names (or x0..x31), pseudo-instructions, resolved branch/jump
targets, symbol annotations, and memory operand descriptors for live hover tooltips.
"""

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from .constants import ABI_REG_NAMES, EBREAK_WORD, WORD32_MASK, X_REG_NAMES


def _sign_extend(val: int, bits: int) -> int:
    sign_bit = 1 << (bits - 1)
    return (val & ((1 << bits) - 1)) - ((val & sign_bit) << 1)


def _reg_name(idx: int, use_abi: bool = True) -> str:
    idx &= 0x1F
    return ABI_REG_NAMES[idx] if use_abi else X_REG_NAMES[idx]


@dataclass
class MemoryOperand:
    """Structured representation of an RV32I load/store memory operand `offset(rs1)`."""

    text: str
    base_reg: str
    base_idx: int
    disp: int = 0
    size_bytes: int = 4
    is_signed: bool = False
    is_store: bool = False

    def resolve(self, cpu_state) -> int:
        """Evaluates 32-bit effective byte address `(rs1 + disp) & 0xFFFFFFFF`."""
        base_val = cpu_state.get_reg(self.base_idx) if cpu_state else 0
        return (base_val + self.disp) & WORD32_MASK


def format_memory_operand_tooltip(
    mem_op: MemoryOperand,
    cpu_state,
    memory,
    raw_bytes: Optional[bytes] = None,
    symbol_name: str = "",
) -> str:
    """Formats a human-readable hover tooltip showing resolved EA and BYTE/HALF/WORD content."""
    eff_addr = mem_op.resolve(cpu_state)
    sym_suffix = f"  <{symbol_name}>" if symbol_name else ""
    need = max(1, int(mem_op.size_bytes))

    if raw_bytes is not None and len(raw_bytes) >= need:
        data = [raw_bytes[i] & 0xFF for i in range(need)]
    else:
        data = [(memory[(eff_addr + i) & WORD32_MASK] & 0xFF) for i in range(need)]

    header = f"{mem_op.text} -> 0x{eff_addr:08X}{sym_suffix}"
    if need == 1:
        b0 = data[0]
        s8 = b0 - 256 if b0 >= 0x80 else b0
        dec_str = f"{b0} / {s8}" if b0 >= 0x80 else f"{b0}"
        chr_str = f", '{chr(b0)}'" if 32 <= b0 <= 126 else ""
        return f"{header}\nBYTE = 0x{b0:02X} ({dec_str}{chr_str})"
    if need == 2:
        h16 = data[0] | (data[1] << 8)
        s16 = h16 - 0x10000 if h16 >= 0x8000 else h16
        dec_str = f"{h16} / {s16}" if h16 >= 0x8000 else f"{h16}"
        return f"{header}\nHALF = 0x{h16:04X} ({dec_str})"

    w32 = data[0] | (data[1] << 8) | (data[2] << 16) | (data[3] << 24)
    s32 = w32 - 0x100000000 if w32 >= 0x80000000 else w32
    dec_str = f"{w32} / {s32}" if w32 >= 0x80000000 else f"{w32}"
    return f"{header}\nWORD = 0x{w32:08X} ({dec_str})"


@dataclass
class DisassembledInstruction:
    """Decoded RV32I instruction entry for the interactive Debug Memory Panel."""

    addr: int
    word: int
    raw_bytes: bytes
    hex_str: str
    mnemonic: str
    operands: str
    comment: str = ""
    label: str = ""
    branch_target: Optional[int] = None
    mem_operand: Optional[MemoryOperand] = None
    is_call: bool = False
    length: int = 4

    @property
    def phys_addr(self) -> int:
        return self.addr

    @property
    def addr_str(self) -> str:
        return f"{self.addr:08X}"

    @property
    def text(self) -> str:
        return f"{self.mnemonic} {self.operands}".strip() if self.operands else self.mnemonic


def is_call_instruction(word: int) -> bool:
    """Returns True if 32-bit RV32I instruction word is a subroutine call (JAL/JALR with rd != x0)."""
    opcode = word & 0x7F
    rd = (word >> 7) & 0x1F
    if rd == 0:
        return False
    if opcode == 0x6F:  # JAL
        return True
    if opcode == 0x67 and ((word >> 12) & 0x7) == 0:  # JALR
        return True
    return False


class RV32IDisassembler:
    """Stateless 32-bit RV32I disassembler."""

    def __init__(self, use_abi: bool = True):
        self.use_abi = use_abi

    @staticmethod
    def _read_word(memory, addr: int, active_patches: Optional[Dict[int, bytes]] = None) -> Tuple[int, bytes]:
        addr &= WORD32_MASK
        if active_patches and addr in active_patches:
            raw = bytes(active_patches[addr][:4])
            if len(raw) == 4:
                w = raw[0] | (raw[1] << 8) | (raw[2] << 16) | (raw[3] << 24)
                return w, raw
        b0 = memory[addr] & 0xFF
        b1 = memory[(addr + 1) & WORD32_MASK] & 0xFF
        b2 = memory[(addr + 2) & WORD32_MASK] & 0xFF
        b3 = memory[(addr + 3) & WORD32_MASK] & 0xFF
        w = b0 | (b1 << 8) | (b2 << 16) | (b3 << 24)
        return w, bytes((b0, b1, b2, b3))

    def decode_word(
        self,
        word: int,
        addr: int,
        raw_bytes: Optional[bytes] = None,
        addr_to_label: Optional[Dict[int, str]] = None,
        phys_to_label: Optional[Dict[int, str]] = None,
    ) -> DisassembledInstruction:
        word &= WORD32_MASK
        addr &= WORD32_MASK
        if raw_bytes is None:
            raw_bytes = word.to_bytes(4, "little")

        opcode = word & 0x7F
        rd = (word >> 7) & 0x1F
        funct3 = (word >> 12) & 0x7
        rs1 = (word >> 15) & 0x1F
        rs2 = (word >> 20) & 0x1F
        funct7 = (word >> 25) & 0x7F

        imm_i = _sign_extend(word >> 20, 12)
        imm_s = _sign_extend(((word >> 25) << 5) | ((word >> 7) & 0x1F), 12)
        imm_b = _sign_extend(
            (((word >> 31) & 1) << 12)
            | (((word >> 7) & 1) << 11)
            | (((word >> 25) & 0x3F) << 5)
            | (((word >> 8) & 0xF) << 1),
            13,
        )
        imm_u = (word >> 12) & 0xFFFFF
        imm_j = _sign_extend(
            (((word >> 31) & 1) << 20)
            | (((word >> 12) & 0xFF) << 12)
            | (((word >> 20) & 1) << 11)
            | (((word >> 21) & 0x3FF) << 1),
            21,
        )

        rd_s = _reg_name(rd, self.use_abi)
        rs1_s = _reg_name(rs1, self.use_abi)
        rs2_s = _reg_name(rs2, self.use_abi)

        mnemonic = ".word"
        operands = f"0x{word:08X}"
        comment = ""
        branch_target: Optional[int] = None
        mem_operand: Optional[MemoryOperand] = None
        is_call = False

        def _fmt_target(target_addr: int) -> str:
            t = target_addr & WORD32_MASK
            lbl = None
            if phys_to_label and t in phys_to_label:
                lbl = phys_to_label[t]
            elif addr_to_label and t in addr_to_label:
                lbl = addr_to_label[t]
            if lbl:
                return f"0x{t:08X} <{lbl}>"
            return f"0x{t:08X}"

        if opcode == 0x37:  # LUI
            mnemonic = "lui"
            operands = f"{rd_s}, 0x{imm_u:X}"
            comment = f"0x{(imm_u << 12) & WORD32_MASK:08X}"
        elif opcode == 0x17:  # AUIPC
            mnemonic = "auipc"
            operands = f"{rd_s}, 0x{imm_u:X}"
            pc_rel = (addr + (imm_u << 12)) & WORD32_MASK
            comment = f"0x{pc_rel:08X}"
        elif opcode == 0x6F:  # JAL
            target = (addr + imm_j) & WORD32_MASK
            branch_target = target
            t_str = _fmt_target(target)
            if rd == 0:
                mnemonic = "j"
                operands = t_str
            elif rd == 1:
                mnemonic = "jal"
                operands = t_str
                is_call = True
            else:
                mnemonic = "jal"
                operands = f"{rd_s}, {t_str}"
                is_call = True
        elif opcode == 0x67 and funct3 == 0:  # JALR
            if rd == 0 and rs1 == 1 and imm_i == 0:
                mnemonic = "ret"
                operands = ""
            elif rd == 0 and imm_i == 0:
                mnemonic = "jr"
                operands = rs1_s
            elif rd == 1 and imm_i == 0:
                mnemonic = "jalr"
                operands = rs1_s
                is_call = True
            else:
                mnemonic = "jalr"
                operands = f"{rd_s}, {imm_i}({rs1_s})" if imm_i != 0 else f"{rd_s}, 0({rs1_s})"
                is_call = rd != 0
        elif opcode == 0x63:  # BRANCH
            target = (addr + imm_b) & WORD32_MASK
            branch_target = target
            t_str = _fmt_target(target)
            b_ops = {0: "beq", 1: "bne", 4: "blt", 5: "bge", 6: "bltu", 7: "bgeu"}
            if funct3 in b_ops:
                base_m = b_ops[funct3]
                if rs2 == 0 and base_m in ("beq", "bne", "blt", "bge"):
                    mnemonic = f"{base_m}z"
                    operands = f"{rs1_s}, {t_str}"
                elif rs1 == 0 and base_m == "blt":
                    mnemonic = "bgtz"
                    operands = f"{rs2_s}, {t_str}"
                elif rs1 == 0 and base_m == "bge":
                    mnemonic = "blez"
                    operands = f"{rs2_s}, {t_str}"
                else:
                    mnemonic = base_m
                    operands = f"{rs1_s}, {rs2_s}, {t_str}"
        elif opcode == 0x03:  # LOAD
            l_ops = {
                0: ("lb", 1, True),
                1: ("lh", 2, True),
                2: ("lw", 4, False),
                4: ("lbu", 1, False),
                5: ("lhu", 2, False),
            }
            if funct3 in l_ops:
                mnemonic, sz, signed = l_ops[funct3]
                op_txt = f"{imm_i}({rs1_s})"
                operands = f"{rd_s}, {op_txt}"
                mem_operand = MemoryOperand(
                    text=op_txt,
                    base_reg=rs1_s,
                    base_idx=rs1,
                    disp=imm_i,
                    size_bytes=sz,
                    is_signed=signed,
                    is_store=False,
                )
        elif opcode == 0x23:  # STORE
            s_ops = {0: ("sb", 1), 1: ("sh", 2), 2: ("sw", 4)}
            if funct3 in s_ops:
                mnemonic, sz = s_ops[funct3]
                op_txt = f"{imm_s}({rs1_s})"
                operands = f"{rs2_s}, {op_txt}"
                mem_operand = MemoryOperand(
                    text=op_txt,
                    base_reg=rs1_s,
                    base_idx=rs1,
                    disp=imm_s,
                    size_bytes=sz,
                    is_signed=False,
                    is_store=True,
                )
        elif opcode == 0x13:  # ALUI
            shamt = (word >> 20) & 0x1F
            if word == 0x00000013:
                mnemonic = "nop"
                operands = ""
            elif funct3 == 0:
                if rs1 == 0:
                    mnemonic = "li"
                    operands = f"{rd_s}, {imm_i}"
                    if imm_i < 0 or imm_i > 9:
                        comment = f"0x{imm_i & WORD32_MASK:X}"
                elif imm_i == 0:
                    mnemonic = "mv"
                    operands = f"{rd_s}, {rs1_s}"
                else:
                    mnemonic = "addi"
                    operands = f"{rd_s}, {rs1_s}, {imm_i}"
            elif funct3 == 1 and funct7 == 0:
                mnemonic = "slli"
                operands = f"{rd_s}, {rs1_s}, {shamt}"
            elif funct3 == 2:
                mnemonic = "slti"
                operands = f"{rd_s}, {rs1_s}, {imm_i}"
            elif funct3 == 3:
                if imm_i == 1:
                    mnemonic = "seqz"
                    operands = f"{rd_s}, {rs1_s}"
                else:
                    mnemonic = "sltiu"
                    operands = f"{rd_s}, {rs1_s}, {imm_i}"
            elif funct3 == 4:
                if imm_i == -1:
                    mnemonic = "not"
                    operands = f"{rd_s}, {rs1_s}"
                else:
                    mnemonic = "xori"
                    operands = f"{rd_s}, {rs1_s}, {imm_i}"
            elif funct3 == 5:
                if funct7 == 0:
                    mnemonic = "srli"
                    operands = f"{rd_s}, {rs1_s}, {shamt}"
                elif funct7 == 0x20:
                    mnemonic = "srai"
                    operands = f"{rd_s}, {rs1_s}, {shamt}"
            elif funct3 == 6:
                mnemonic = "ori"
                operands = f"{rd_s}, {rs1_s}, {imm_i}"
            elif funct3 == 7:
                mnemonic = "andi"
                operands = f"{rd_s}, {rs1_s}, 0x{imm_i & 0xFFF:X}" if imm_i >= 10 or imm_i < 0 else f"{rd_s}, {rs1_s}, {imm_i}"
        elif opcode == 0x33:  # ALU R-type
            if funct3 == 0:
                if funct7 == 0:
                    mnemonic, operands = "add", f"{rd_s}, {rs1_s}, {rs2_s}"
                elif funct7 == 0x20:
                    if rs1 == 0:
                        mnemonic, operands = "neg", f"{rd_s}, {rs2_s}"
                    else:
                        mnemonic, operands = "sub", f"{rd_s}, {rs1_s}, {rs2_s}"
            elif funct3 == 1 and funct7 == 0:
                mnemonic, operands = "sll", f"{rd_s}, {rs1_s}, {rs2_s}"
            elif funct3 == 2 and funct7 == 0:
                if rs2 == 0:
                    mnemonic, operands = "sltz", f"{rd_s}, {rs1_s}"
                elif rs1 == 0:
                    mnemonic, operands = "sgtz", f"{rd_s}, {rs2_s}"
                else:
                    mnemonic, operands = "slt", f"{rd_s}, {rs1_s}, {rs2_s}"
            elif funct3 == 3 and funct7 == 0:
                if rs1 == 0:
                    mnemonic, operands = "snez", f"{rd_s}, {rs2_s}"
                else:
                    mnemonic, operands = "sltu", f"{rd_s}, {rs1_s}, {rs2_s}"
            elif funct3 == 4 and funct7 == 0:
                mnemonic, operands = "xor", f"{rd_s}, {rs1_s}, {rs2_s}"
            elif funct3 == 5:
                if funct7 == 0:
                    mnemonic, operands = "srl", f"{rd_s}, {rs1_s}, {rs2_s}"
                elif funct7 == 0x20:
                    mnemonic, operands = "sra", f"{rd_s}, {rs1_s}, {rs2_s}"
            elif funct3 == 6 and funct7 == 0:
                mnemonic, operands = "or", f"{rd_s}, {rs1_s}, {rs2_s}"
            elif funct3 == 7 and funct7 == 0:
                mnemonic, operands = "and", f"{rd_s}, {rs1_s}, {rs2_s}"
        elif opcode == 0x0F:  # FENCE
            if funct3 == 0:
                mnemonic, operands = "fence", ""
            elif funct3 == 1:
                mnemonic, operands = "fence.i", ""
        elif opcode == 0x73:  # SYSTEM
            if word == 0x00000073:
                mnemonic, operands = "ecall", ""
            elif word == EBREAK_WORD:
                mnemonic, operands = "ebreak", ""
            elif funct3 in (1, 2, 3, 5, 6, 7):
                csr_names = {1: "csrrw", 2: "csrrs", 3: "csrrc", 5: "csrrwi", 6: "csrrsi", 7: "csrrci"}
                csr = (word >> 20) & 0xFFF
                mnemonic = csr_names[funct3]
                src = f"{rs1}" if funct3 >= 5 else rs1_s
                operands = f"{rd_s}, 0x{csr:03X}, {src}"

        label = ""
        if phys_to_label and addr in phys_to_label:
            label = phys_to_label[addr]
        elif addr_to_label and addr in addr_to_label:
            label = addr_to_label[addr]

        return DisassembledInstruction(
            addr=addr,
            word=word,
            raw_bytes=raw_bytes,
            hex_str=f"{word:08X}",
            mnemonic=mnemonic,
            operands=operands,
            comment=comment,
            label=label,
            branch_target=branch_target,
            mem_operand=mem_operand,
            is_call=is_call,
            length=4,
        )

    def disassemble_one(
        self,
        memory,
        addr: int,
        active_patches: Optional[Dict[int, bytes]] = None,
        addr_to_label: Optional[Dict[int, str]] = None,
        phys_to_label: Optional[Dict[int, str]] = None,
    ) -> DisassembledInstruction:
        addr = addr & 0xFFFFFFFC
        word, raw = self._read_word(memory, addr, active_patches=active_patches)
        return self.decode_word(
            word,
            addr,
            raw_bytes=raw,
            addr_to_label=addr_to_label,
            phys_to_label=phys_to_label,
        )

    def disassemble_block(
        self,
        memory,
        start_addr: int,
        count: int,
        addr_to_label: Optional[Dict[int, str]] = None,
        active_patches: Optional[Dict[int, bytes]] = None,
        phys_to_label: Optional[Dict[int, str]] = None,
    ) -> List[DisassembledInstruction]:
        """Disassembles `count` consecutive 32-bit aligned RV32I instructions starting at `start_addr`."""
        addr = start_addr & 0xFFFFFFFC
        out: List[DisassembledInstruction] = []
        for _ in range(max(0, count)):
            inst = self.disassemble_one(
                memory,
                addr,
                active_patches=active_patches,
                addr_to_label=addr_to_label,
                phys_to_label=phys_to_label,
            )
            out.append(inst)
            addr = (addr + 4) & WORD32_MASK
        return out
