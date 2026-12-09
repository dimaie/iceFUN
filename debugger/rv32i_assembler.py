"""
rv32i_assembler.py - Two-Pass RV32I Assembler & Bundled GCC C Compiler Bridge.

Supports:
  1. Pure-Python two-pass assembly of all 37 RV32I instructions, standard
     pseudo-instructions (nop, mv, li, la, j, jr, ret, call, beqz..bgtu, etc.),
     %hi/%lo relocations, labels, and data directives (.word/.half/.byte/.asciz).
  2. Automatic compilation of freestanding C programs via the bundled
     `riscv-none-elf-gcc` toolchain targeting iceFUN User RAM (`0x00002000`).
"""

import os
import re
import shutil
import subprocess
import tempfile
from typing import Dict, List, Optional, Tuple

from .constants import (
    ABI_REG_NAMES,
    C_COMPILER_AUTO,
    C_COMPILER_BUILTIN,
    C_COMPILER_GCC,
    RAM_BASE,
    USER_RAM_SIZE,
    WORD32_MASK,
    X_REG_NAMES,
)
from .rv32cc_bridge import compile_c_to_rv32i_asm, is_rv32cc_available


# Build register name -> index map
_REG_MAP: Dict[str, int] = {"FP": 8}
for _i, (_abi, _x) in enumerate(zip(ABI_REG_NAMES, X_REG_NAMES)):
    _REG_MAP[_abi.upper()] = _i
    _REG_MAP[_x.upper()] = _i


def _find_repo_root() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.abspath(os.path.join(here, os.pardir))


def find_riscv_tool(tool_name: str) -> Optional[str]:
    """Finds a bundled xPack RISC-V toolchain executable or falls back to PATH."""
    root = _find_repo_root()
    ext = ".exe" if os.name == "nt" else ""
    bundled = os.path.join(
        root, "tools", "xpack-riscv-none-elf-gcc-15.2.0-1", "bin", f"{tool_name}{ext}"
    )
    if os.path.isfile(bundled):
        return bundled
    return shutil.which(tool_name)


def is_c_source(text: str, filename: Optional[str] = None) -> bool:
    """Heuristically detects whether editor text is C source rather than RV32I assembly."""
    if filename:
        low = filename.lower()
        if low.endswith(".c") or low.endswith(".h"):
            return True
        if low.endswith(".s") or low.endswith(".asm"):
            return False
    for raw in text.splitlines():
        s = raw.strip()
        if not s or s.startswith("//") or s.startswith("/*"):
            continue
        if re.match(r"^#\s*(include|define|ifdef|ifndef|pragma)\b", s):
            return True
        if re.search(r"\b(uint32_t|uint16_t|uint8_t|int32_t|void|int|char|return|struct|typedef|while|for)\b", s) and (
            ";" in s or "{" in s or "(" in s
        ):
            return True
    return False


def _strip_comment(line: str) -> str:
    in_str = False
    in_chr = False
    esc = False
    for idx, ch in enumerate(line):
        if esc:
            esc = False
            continue
        if ch == "\\" and (in_str or in_chr):
            esc = True
            continue
        if ch == '"' and not in_chr:
            in_str = not in_str
        elif ch == "'" and not in_str:
            in_chr = not in_chr
        elif not in_str and not in_chr:
            if ch in ("#", ";"):
                return line[:idx]
            if ch == "/" and idx + 1 < len(line) and line[idx + 1] == "/":
                return line[:idx]
    return line


def _split_operands(op_str: str) -> List[str]:
    parts: List[str] = []
    cur: List[str] = []
    depth = 0
    in_str = False
    in_chr = False
    esc = False
    for ch in op_str:
        if esc:
            cur.append(ch)
            esc = False
            continue
        if ch == "\\" and (in_str or in_chr):
            cur.append(ch)
            esc = True
            continue
        if ch == '"' and not in_chr:
            in_str = not in_str
            cur.append(ch)
        elif ch == "'" and not in_str:
            in_chr = not in_chr
            cur.append(ch)
        elif not in_str and not in_chr:
            if ch == "(":
                depth += 1
                cur.append(ch)
            elif ch == ")":
                depth = max(0, depth - 1)
                cur.append(ch)
            elif ch == "," and depth == 0:
                parts.append("".join(cur).strip())
                cur = []
            else:
                cur.append(ch)
        else:
            cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        parts.append(tail)
    return parts


def _unescape_c_string(s: str) -> bytes:
    out = bytearray()
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s):
            nxt = s[i + 1]
            esc_map = {
                "a": 7,
                "b": 8,
                "f": 12,
                "n": 10,
                "r": 13,
                "t": 9,
                "v": 11,
                "0": 0,
                "\\": 92,
                '"': 34,
                "'": 39,
            }
            if nxt in esc_map:
                out.append(esc_map[nxt])
                i += 2
                continue
            if nxt == "x" and i + 3 < len(s):
                try:
                    out.append(int(s[i + 2 : i + 4], 16))
                    i += 4
                    continue
                except ValueError:
                    pass
        out.append(ord(ch) & 0xFF)
        i += 1
    return bytes(out)


def _enc_r(opcode: int, rd: int, funct3: int, rs1: int, rs2: int, funct7: int) -> int:
    return (
        ((funct7 & 0x7F) << 25)
        | ((rs2 & 0x1F) << 20)
        | ((rs1 & 0x1F) << 15)
        | ((funct3 & 0x7) << 12)
        | ((rd & 0x1F) << 7)
        | (opcode & 0x7F)
    )


def _enc_i(opcode: int, rd: int, funct3: int, rs1: int, imm: int) -> int:
    return (
        ((imm & 0xFFF) << 20)
        | ((rs1 & 0x1F) << 15)
        | ((funct3 & 0x7) << 12)
        | ((rd & 0x1F) << 7)
        | (opcode & 0x7F)
    )


def _enc_s(opcode: int, funct3: int, rs1: int, rs2: int, imm: int) -> int:
    imm12 = imm & 0xFFF
    return (
        (((imm12 >> 5) & 0x7F) << 25)
        | ((rs2 & 0x1F) << 20)
        | ((rs1 & 0x1F) << 15)
        | ((funct3 & 0x7) << 12)
        | ((imm12 & 0x1F) << 7)
        | (opcode & 0x7F)
    )


def _enc_b(opcode: int, funct3: int, rs1: int, rs2: int, imm: int) -> int:
    imm13 = imm & 0x1FFF
    return (
        (((imm13 >> 12) & 0x1) << 31)
        | (((imm13 >> 5) & 0x3F) << 25)
        | ((rs2 & 0x1F) << 20)
        | ((rs1 & 0x1F) << 15)
        | ((funct3 & 0x7) << 12)
        | (((imm13 >> 1) & 0xF) << 8)
        | (((imm13 >> 11) & 0x1) << 7)
        | (opcode & 0x7F)
    )


def _enc_u(opcode: int, rd: int, imm20: int) -> int:
    return (((imm20 & 0xFFFFF) << 12) | ((rd & 0x1F) << 7) | (opcode & 0x7F))


def _enc_j(opcode: int, rd: int, imm: int) -> int:
    imm21 = imm & 0x1FFFFF
    return (
        (((imm21 >> 20) & 0x1) << 31)
        | (((imm21 >> 1) & 0x3FF) << 21)
        | (((imm21 >> 11) & 0x1) << 20)
        | (((imm21 >> 12) & 0xFF) << 12)
        | ((rd & 0x1F) << 7)
        | (opcode & 0x7F)
    )


class RV32IAssembler:
    """Two-pass RV32I assembler generating little-endian machine code bytes."""

    def __init__(self):
        self.origin: int = RAM_BASE
        self.code: bytes = b""
        self.addr_to_line: Dict[int, int] = {}
        self.line_to_addr: Dict[int, int] = {}
        self.label_to_addr: Dict[str, int] = {}
        self.source_files: Dict[int, str] = {}
        self.addr_to_source_loc: Dict[int, Tuple[str, int]] = {}
        self.equs: Dict[str, int] = {}

    @staticmethod
    def _parse_reg(tok: str) -> int:
        key = tok.strip().upper()
        if key not in _REG_MAP:
            raise ValueError(f"Unknown RV32I register '{tok}'")
        return _REG_MAP[key]

    def _eval_expr(self, expr: str, symbols: Dict[str, int], cur_pc: int) -> int:
        s = expr.strip()
        if not s:
            raise ValueError("Empty immediate expression")

        m_hi = re.match(r"^%hi\((.+)\)$", s, re.IGNORECASE)
        if m_hi:
            val = self._eval_expr(m_hi.group(1), symbols, cur_pc)
            return ((val + 0x800) >> 12) & 0xFFFFF

        m_lo = re.match(r"^%lo\((.+)\)$", s, re.IGNORECASE)
        if m_lo:
            val = self._eval_expr(m_lo.group(1), symbols, cur_pc) & 0xFFF
            return val - 0x1000 if (val & 0x800) else val

        if len(s) >= 3 and s[0] == "'" and s[-1] == "'":
            raw = _unescape_c_string(s[1:-1])
            if len(raw) != 1:
                raise ValueError(f"Invalid char literal {s}")
            return raw[0]

        # Split +/- terms respecting leading unary sign
        tokens = re.findall(r"[+-]?[^+-]+", s.replace(" ", ""))
        if not tokens:
            raise ValueError(f"Invalid expression '{expr}'")
        total = 0
        for tok in tokens:
            sign = 1
            if tok.startswith("+"):
                tok = tok[1:]
            elif tok.startswith("-"):
                sign = -1
                tok = tok[1:]
            if tok == ".":
                v = cur_pc
            elif tok in symbols:
                v = symbols[tok]
            elif tok in self.equs:
                v = self.equs[tok]
            elif tok.lower().startswith("0x"):
                v = int(tok, 16)
            elif tok.lower().startswith("0b"):
                v = int(tok, 2)
            elif tok.lower().startswith("0o"):
                v = int(tok, 8)
            else:
                try:
                    v = int(tok, 10)
                except ValueError as e:
                    raise ValueError(f"Undefined symbol or invalid number '{tok}' in '{expr}'") from e
            total += sign * v
        return total

    def _parse_mem_op(self, op: str, symbols: Dict[str, int], cur_pc: int) -> Tuple[int, int]:
        m = re.match(r"^(.*)\(\s*([A-Za-z0-9_]+)\s*\)$", op.strip())
        if not m:
            raise ValueError(f"Expected memory operand 'offset(reg)', got '{op}'")
        disp_str = m.group(1).strip()
        rs1 = self._parse_reg(m.group(2))
        disp = self._eval_expr(disp_str, symbols, cur_pc) if disp_str else 0
        return disp, rs1

    @staticmethod
    def _fits_signed(val: int, bits: int) -> bool:
        lo = -(1 << (bits - 1))
        hi = (1 << (bits - 1)) - 1
        return lo <= val <= hi

    def _encode_instruction(
        self,
        mnem: str,
        ops: List[str],
        cur_pc: int,
        symbols: Dict[str, int],
        pass_num: int,
    ) -> List[int]:
        m = mnem.lower()

        def sym_val(expr: str) -> int:
            if pass_num == 1:
                try:
                    return self._eval_expr(expr, symbols, cur_pc)
                except ValueError:
                    return cur_pc
            return self._eval_expr(expr, symbols, cur_pc)

        # R-type
        r_table = {
            "add": (0x33, 0, 0x00),
            "sub": (0x33, 0, 0x20),
            "sll": (0x33, 1, 0x00),
            "slt": (0x33, 2, 0x00),
            "sltu": (0x33, 3, 0x00),
            "xor": (0x33, 4, 0x00),
            "srl": (0x33, 5, 0x00),
            "sra": (0x33, 5, 0x20),
            "or": (0x33, 6, 0x00),
            "and": (0x33, 7, 0x00),
        }
        if m in r_table:
            if len(ops) != 3:
                raise ValueError(f"{mnem} requires 3 operands")
            op, f3, f7 = r_table[m]
            return [_enc_r(op, self._parse_reg(ops[0]), f3, self._parse_reg(ops[1]), self._parse_reg(ops[2]), f7)]

        # I-type ALU
        i_table = {
            "addi": (0x13, 0),
            "slti": (0x13, 2),
            "sltiu": (0x13, 3),
            "xori": (0x13, 4),
            "ori": (0x13, 6),
            "andi": (0x13, 7),
        }
        if m in i_table:
            if len(ops) != 3:
                raise ValueError(f"{mnem} requires 3 operands")
            op, f3 = i_table[m]
            imm = sym_val(ops[2])
            if pass_num == 2 and not self._fits_signed(imm, 12) and not (0 <= imm <= 0xFFF):
                raise ValueError(f"{mnem} immediate {imm} out of 12-bit range")
            return [_enc_i(op, self._parse_reg(ops[0]), f3, self._parse_reg(ops[1]), imm)]

        # Shift-immediate
        sh_table = {"slli": (1, 0x00), "srli": (5, 0x00), "srai": (5, 0x20)}
        if m in sh_table:
            if len(ops) != 3:
                raise ValueError(f"{mnem} requires 3 operands")
            f3, f7 = sh_table[m]
            shamt = sym_val(ops[2])
            if pass_num == 2 and not (0 <= shamt <= 31):
                raise ValueError(f"{mnem} shift amount {shamt} must be 0..31")
            return [_enc_r(0x13, self._parse_reg(ops[0]), f3, self._parse_reg(ops[1]), shamt & 0x1F, f7)]

        # Loads
        l_table = {"lb": 0, "lh": 1, "lw": 2, "lbu": 4, "lhu": 5}
        if m in l_table:
            if len(ops) != 2:
                raise ValueError(f"{mnem} requires 2 operands")
            disp, rs1 = self._parse_mem_op(ops[1], symbols, cur_pc)
            return [_enc_i(0x03, self._parse_reg(ops[0]), l_table[m], rs1, disp)]

        # Stores
        s_table = {"sb": 0, "sh": 1, "sw": 2}
        if m in s_table:
            if len(ops) != 2:
                raise ValueError(f"{mnem} requires 2 operands")
            disp, rs1 = self._parse_mem_op(ops[1], symbols, cur_pc)
            return [_enc_s(0x23, s_table[m], rs1, self._parse_reg(ops[0]), disp)]

        # Branches
        b_table = {"beq": 0, "bne": 1, "blt": 4, "bge": 5, "bltu": 6, "bgeu": 7}
        if m in b_table:
            if len(ops) != 3:
                raise ValueError(f"{mnem} requires 3 operands")
            target = sym_val(ops[2])
            off = target - cur_pc
            if pass_num == 2 and (off & 1 or not self._fits_signed(off, 13)):
                raise ValueError(f"{mnem} branch offset {off} out of range")
            return [_enc_b(0x63, b_table[m], self._parse_reg(ops[0]), self._parse_reg(ops[1]), off)]

        # Branch pseudo-ops
        bz_table = {
            "beqz": (0, True),
            "bnez": (1, True),
            "bltz": (4, True),
            "bgez": (5, True),
            "blez": (5, False),
            "bgtz": (4, False),
        }
        if m in bz_table:
            if len(ops) != 2:
                raise ValueError(f"{mnem} requires 2 operands")
            f3, rs1_is_op = bz_table[m]
            r = self._parse_reg(ops[0])
            off = sym_val(ops[1]) - cur_pc
            if pass_num == 2 and (off & 1 or not self._fits_signed(off, 13)):
                raise ValueError(f"{mnem} branch offset {off} out of range")
            rs1, rs2 = (r, 0) if rs1_is_op else (0, r)
            return [_enc_b(0x63, f3, rs1, rs2, off)]

        brev_table = {"bgt": 4, "ble": 5, "bgtu": 6, "bleu": 7}
        if m in brev_table:
            if len(ops) != 3:
                raise ValueError(f"{mnem} requires 3 operands")
            off = sym_val(ops[2]) - cur_pc
            return [_enc_b(0x63, brev_table[m], self._parse_reg(ops[1]), self._parse_reg(ops[0]), off)]

        # U-type
        if m == "lui":
            if len(ops) != 2:
                raise ValueError("lui requires 2 operands")
            return [_enc_u(0x37, self._parse_reg(ops[0]), sym_val(ops[1]))]
        if m == "auipc":
            if len(ops) != 2:
                raise ValueError("auipc requires 2 operands")
            return [_enc_u(0x17, self._parse_reg(ops[0]), sym_val(ops[1]))]

        # Jumps & Calls
        if m == "jal":
            if len(ops) == 1:
                rd = 1
                target = sym_val(ops[0])
            elif len(ops) == 2:
                rd = self._parse_reg(ops[0])
                target = sym_val(ops[1])
            else:
                raise ValueError("jal requires 1 or 2 operands")
            off = target - cur_pc
            if pass_num == 2 and (off & 1 or not self._fits_signed(off, 21)):
                raise ValueError(f"jal offset {off} out of range")
            return [_enc_j(0x6F, rd, off)]

        if m == "j":
            if len(ops) != 1:
                raise ValueError("j requires 1 operand")
            off = sym_val(ops[0]) - cur_pc
            return [_enc_j(0x6F, 0, off)]

        if m == "jr":
            if len(ops) != 1:
                raise ValueError("jr requires 1 operand")
            return [_enc_i(0x67, 0, 0, self._parse_reg(ops[0]), 0)]

        if m == "jalr":
            if len(ops) == 1:
                return [_enc_i(0x67, 1, 0, self._parse_reg(ops[0]), 0)]
            if len(ops) == 2:
                if "(" in ops[1]:
                    disp, rs1 = self._parse_mem_op(ops[1], symbols, cur_pc)
                    return [_enc_i(0x67, self._parse_reg(ops[0]), 0, rs1, disp)]
                return [_enc_i(0x67, self._parse_reg(ops[0]), 0, self._parse_reg(ops[1]), 0)]
            if len(ops) == 3:
                return [_enc_i(0x67, self._parse_reg(ops[0]), 0, self._parse_reg(ops[1]), sym_val(ops[2]))]
            raise ValueError("jalr takes 1..3 operands")

        if m == "ret":
            return [_enc_i(0x67, 0, 0, 1, 0)]

        if m == "call":
            if len(ops) != 1:
                raise ValueError("call requires 1 operand")
            target = sym_val(ops[0])
            off = target - cur_pc
            if self._fits_signed(off, 21):
                return [_enc_j(0x6F, 1, off)]
            hi20 = ((off + 0x800) >> 12) & 0xFFFFF
            lo12 = off - (hi20 << 12)
            return [_enc_u(0x17, 1, hi20), _enc_i(0x67, 1, 0, 1, lo12)]

        # Simple & System & Pseudo-ops
        if m == "nop":
            return [0x00000013]
        if m == "ecall":
            return [0x00000073]
        if m == "ebreak":
            return [0x00100073]
        if m == "fence":
            return [0x0FF0000F]
        if m == "fence.i":
            return [0x0000100F]
        if m == "mv":
            if len(ops) != 2:
                raise ValueError("mv requires 2 operands")
            return [_enc_i(0x13, self._parse_reg(ops[0]), 0, self._parse_reg(ops[1]), 0)]
        if m == "not":
            if len(ops) != 2:
                raise ValueError("not requires 2 operands")
            return [_enc_i(0x13, self._parse_reg(ops[0]), 4, self._parse_reg(ops[1]), -1)]
        if m == "neg":
            if len(ops) != 2:
                raise ValueError("neg requires 2 operands")
            return [_enc_r(0x33, self._parse_reg(ops[0]), 0, 0, self._parse_reg(ops[1]), 0x20)]
        if m == "seqz":
            return [_enc_i(0x13, self._parse_reg(ops[0]), 3, self._parse_reg(ops[1]), 1)]
        if m == "snez":
            return [_enc_r(0x33, self._parse_reg(ops[0]), 3, 0, self._parse_reg(ops[1]), 0)]
        if m == "sltz":
            return [_enc_r(0x33, self._parse_reg(ops[0]), 2, self._parse_reg(ops[1]), 0, 0)]
        if m == "sgtz":
            return [_enc_r(0x33, self._parse_reg(ops[0]), 2, 0, self._parse_reg(ops[1]), 0)]

        if m == "li":
            if len(ops) != 2:
                raise ValueError("li requires 2 operands")
            rd = self._parse_reg(ops[0])
            val = sym_val(ops[1]) & WORD32_MASK
            sval = val - 0x100000000 if (val & 0x80000000) else val
            if self._fits_signed(sval, 12):
                return [_enc_i(0x13, rd, 0, 0, sval)]
            lo = val & 0xFFF
            lo_s = lo - 0x1000 if (lo & 0x800) else lo
            hi = ((val + 0x800) >> 12) & 0xFFFFF
            if lo_s == 0:
                return [_enc_u(0x37, rd, hi)]
            return [_enc_u(0x37, rd, hi), _enc_i(0x13, rd, 0, rd, lo_s)]

        if m == "la":
            if len(ops) != 2:
                raise ValueError("la requires 2 operands")
            rd = self._parse_reg(ops[0])
            target = sym_val(ops[1]) & WORD32_MASK
            lo = target & 0xFFF
            lo_s = lo - 0x1000 if (lo & 0x800) else lo
            hi = ((target + 0x800) >> 12) & 0xFFFFF
            return [_enc_u(0x37, rd, hi), _enc_i(0x13, rd, 0, rd, lo_s)]

        raise ValueError(f"Unsupported RV32I instruction '{mnem}'")

    def assemble(self, source_text: str, default_origin: int = RAM_BASE) -> Tuple[bytes, int]:
        """Two-pass assembly returning `(machine_code_bytes, origin_addr)`."""
        self.origin = default_origin & WORD32_MASK
        self.code = b""
        self.addr_to_line = {}
        self.line_to_addr = {}
        self.label_to_addr = {}
        self.source_files = {}
        self.addr_to_source_loc = {}
        self.equs = {}

        lines = source_text.splitlines()
        symbols: Dict[str, int] = {}
        origin_set = False

        for pass_num in (1, 2):
            pc = self.origin
            out = bytearray()
            cur_source_loc: Optional[Tuple[str, int]] = None

            for line_no, raw in enumerate(lines, start=1):
                clean = _strip_comment(raw).strip()
                if not clean:
                    continue

                # .equ / = constant definitions
                m_equ = re.match(r"^\.(?:equ|set)\s+([A-Za-z_.][A-Za-z0-9_.]*)\s*,\s*(.+)$", clean, re.IGNORECASE)
                if m_equ:
                    name, val_expr = m_equ.group(1), m_equ.group(2)
                    self.equs[name] = self._eval_expr(val_expr, symbols, pc)
                    continue

                m_assign = re.match(r"^([A-Za-z_.][A-Za-z0-9_.]*)\s*=\s*(.+)$", clean)
                if m_assign:
                    name, val_expr = m_assign.group(1), m_assign.group(2)
                    self.equs[name] = self._eval_expr(val_expr, symbols, pc)
                    continue

                # Extract one or more leading labels (`lbl:`)
                while ":" in clean:
                    lbl_part, rest = clean.split(":", 1)
                    lbl = lbl_part.strip()
                    if lbl and re.match(r"^[A-Za-z_.][A-Za-z0-9_$.]*$", lbl):
                        if pass_num == 1:
                            symbols[lbl] = pc
                        else:
                            self.label_to_addr[lbl] = pc
                        clean = rest.strip()
                    else:
                        break
                if not clean:
                    continue

                parts = clean.split(None, 1)
                head = parts[0]
                arg_str = parts[1].strip() if len(parts) > 1 else ""
                head_low = head.lower()

                # Directives
                if head_low == ".org":
                    new_pc = self._eval_expr(arg_str, symbols, pc) & WORD32_MASK
                    if not origin_set and len(out) == 0:
                        self.origin = new_pc
                    elif new_pc > pc:
                        out.extend(b"\x00" * (new_pc - pc))
                    origin_set = True
                    pc = new_pc
                    continue

                if head_low in (
                    ".text",
                    ".data",
                    ".rodata",
                    ".bss",
                    ".section",
                    ".globl",
                    ".global",
                    ".extern",
                    ".type",
                    ".size",
                    ".option",
                    ".attribute",
                    ".ident",
                    ".local",
                ):
                    continue

                if head_low == ".file":
                    m_file = re.match(r'^(\d+)\s+"(.+)"$', arg_str)
                    if m_file:
                        self.source_files[int(m_file.group(1))] = m_file.group(2)
                    continue

                if head_low == ".loc":
                    loc_parts = arg_str.split()
                    if len(loc_parts) >= 2:
                        try:
                            fid = int(loc_parts[0])
                            src_ln = int(loc_parts[1])
                            src_path = self.source_files.get(fid, "")
                            if src_path and src_ln > 0:
                                cur_source_loc = (src_path, src_ln)
                        except ValueError:
                            pass
                    continue

                if head_low in (".align", ".p2align", ".balign"):
                    val = self._eval_expr(arg_str.split(",")[0], symbols, pc)
                    align_bytes = val if head_low == ".balign" else (1 << val)
                    if align_bytes > 1:
                        rem = pc % align_bytes
                        if rem:
                            pad = align_bytes - rem
                            out.extend(b"\x00" * pad)
                            pc += pad
                    continue

                if head_low in (".space", ".zero", ".skip"):
                    cnt = self._eval_expr(arg_str.split(",")[0], symbols, pc)
                    out.extend(b"\x00" * max(0, cnt))
                    pc += max(0, cnt)
                    continue

                if head_low in (".byte", ".half", ".hword", ".word", ".dword"):
                    ops = _split_operands(arg_str)
                    width = {".byte": 1, ".half": 2, ".hword": 2, ".word": 4, ".dword": 8}[head_low]
                    for op in ops:
                        v = 0
                        if pass_num == 2:
                            v = self._eval_expr(op, symbols, pc)
                        else:
                            try:
                                v = self._eval_expr(op, symbols, pc)
                            except ValueError:
                                v = 0
                        out.extend((v & ((1 << (width * 8)) - 1)).to_bytes(width, "little"))
                        pc += width
                    continue

                if head_low in (".ascii", ".asciz", ".string"):
                    ops = _split_operands(arg_str)
                    for op in ops:
                        s = op.strip()
                        if not (len(s) >= 2 and s[0] == '"' and s[-1] == '"'):
                            raise ValueError(f"Line {line_no}: expected quoted string in {head}")
                        raw_b = _unescape_c_string(s[1:-1])
                        out.extend(raw_b)
                        pc += len(raw_b)
                        if head_low in (".asciz", ".string"):
                            out.append(0)
                            pc += 1
                    continue

                # Instruction
                if pc & 3:
                    pad = 4 - (pc & 3)
                    out.extend(b"\x00" * pad)
                    pc += pad

                ops = _split_operands(arg_str) if arg_str else []
                try:
                    words = self._encode_instruction(head, ops, pc, symbols, pass_num)
                except ValueError as e:
                    raise ValueError(f"Line {line_no}: {e}") from e

                if pass_num == 2:
                    self.addr_to_line[pc] = line_no
                    self.line_to_addr[line_no] = pc
                    if cur_source_loc is not None:
                        self.addr_to_source_loc[pc] = cur_source_loc

                for w in words:
                    out.extend((w & WORD32_MASK).to_bytes(4, "little"))
                    pc += 4

            if pass_num == 2:
                self.code = bytes(out)

        return self.code, self.origin


def _compile_c_with_rv32cc(source_text: str, source_filename: Optional[str] = None) -> Dict[str, object]:
    """Compiles C source to User RAM machine code via built-in `rv32cc.dll` + `RV32IAssembler`."""
    here = os.path.dirname(os.path.abspath(__file__))
    root = _find_repo_root()
    include_dirs: List[str] = []
    if source_filename:
        src_dir = os.path.dirname(os.path.abspath(source_filename))
        if os.path.isdir(src_dir):
            include_dirs.append(src_dir)
    bundled_inc = os.path.join(here, "include")
    if os.path.isdir(bundled_inc):
        include_dirs.append(bundled_inc)
    fw_inc = os.path.join(root, "fw")
    if os.path.isdir(fw_inc) and fw_inc not in include_dirs:
        include_dirs.append(fw_inc)

    asm_text = compile_c_to_rv32i_asm(
        source_text,
        source_filename=source_filename,
        include_dirs=include_dirs,
        emit_debug_info=True,
    )
    asm = RV32IAssembler()
    bin_bytes, origin = asm.assemble(asm_text, default_origin=RAM_BASE)
    if len(bin_bytes) > USER_RAM_SIZE:
        raise RuntimeError(
            f"Compiled binary is {len(bin_bytes)} bytes, exceeding {USER_RAM_SIZE}-byte User RAM limit (0x2000..0x2BFF)."
        )

    addr_to_sym: Dict[int, str] = {}
    for name, addr in asm.label_to_addr.items():
        if not name or name.startswith(".L"):
            continue
        a = addr & WORD32_MASK
        if a not in addr_to_sym or (addr_to_sym[a].startswith("_") and not name.startswith("_")):
            addr_to_sym[a] = name

    return {
        "bin_bytes": bin_bytes,
        "load_addr": origin,
        "entry_pc": origin,
        "elf_bytes": None,
        "symbols": addr_to_sym,
        "source_lines": dict(asm.addr_to_source_loc),
        "asm_text": asm_text,
        "compiler_used": "rv32cc",
    }


def _compile_c_with_gcc(source_text: str, source_filename: Optional[str] = None) -> Dict[str, object]:
    """Compiles C source for iceFUN User RAM (`0x00002000`) using bundled `riscv-none-elf-gcc`."""
    gcc = find_riscv_tool("riscv-none-elf-gcc")
    objcopy = find_riscv_tool("riscv-none-elf-objcopy")
    if not gcc or not objcopy:
        raise RuntimeError(
            "Bundled riscv-none-elf-gcc toolchain not found under tools/xpack-riscv-none-elf-gcc-*/bin."
        )

    root = _find_repo_root()
    ld_script = os.path.join(root, "fw", "examples", "hello_ram", "link_ram.ld")
    start_s = os.path.join(root, "fw", "examples", "hello_ram", "start_ram.S")
    fw_inc = os.path.join(root, "fw")

    if not os.path.isfile(ld_script) or not os.path.isfile(start_s):
        raise RuntimeError(f"Missing RAM linker/startup scripts under {root}/fw/examples/hello_ram/.")

    kwargs = {"capture_output": True, "text": True, "timeout": 20.0}
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

    with tempfile.TemporaryDirectory(prefix="icefun_dbg_") as tmpdir:
        base_name = os.path.basename(source_filename) if source_filename else "user_prog.c"
        if not base_name.lower().endswith((".c", ".s", ".S")):
            base_name = "user_prog.c"
        src_path = os.path.join(tmpdir, base_name)
        elf_path = os.path.join(tmpdir, "prog.elf")
        bin_path = os.path.join(tmpdir, "prog.bin")

        prepared_src = source_text
        extra_incs: List[str] = []
        if source_filename:
            src_dir = os.path.dirname(os.path.abspath(source_filename))
            if os.path.isdir(src_dir):
                extra_incs.append(f"-I{src_dir}")

                def _resolve_rel_inc(m):
                    rel = m.group(2)
                    cand = os.path.normpath(os.path.join(src_dir, rel))
                    if os.path.isfile(cand):
                        return f'{m.group(1)}"{cand.replace(os.sep, "/")}"'
                    return m.group(0)

                prepared_src = re.sub(
                    r'^(\s*#\s*include\s+)"([^"]+)"',
                    _resolve_rel_inc,
                    prepared_src,
                    flags=re.MULTILINE,
                )

        with open(src_path, "w", encoding="utf-8") as f:
            f.write(prepared_src)

        cmd = [
            gcc,
            "-g",
            "-march=rv32i",
            "-mabi=ilp32",
            "-Os",
            "-ffreestanding",
            "-nostdlib",
            "-mno-relax",
            "-Wall",
            "-Wextra",
            f"-I{fw_inc}",
        ] + extra_incs + [
            "-T",
            ld_script,
            start_s,
            src_path,
            "-lgcc",
            "-o",
            elf_path,
        ]
        res = subprocess.run(cmd, **kwargs)
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "GCC compilation failed").strip()
            raise RuntimeError(err)

        res2 = subprocess.run([objcopy, "-O", "binary", elf_path, bin_path], **kwargs)
        if res2.returncode != 0:
            raise RuntimeError((res2.stderr or "objcopy -O binary failed").strip())

        with open(bin_path, "rb") as f:
            bin_bytes = f.read()
        with open(elf_path, "rb") as f:
            elf_bytes = f.read()

    if len(bin_bytes) > USER_RAM_SIZE:
        raise RuntimeError(
            f"Compiled binary is {len(bin_bytes)} bytes, exceeding {USER_RAM_SIZE}-byte User RAM limit (0x2000..0x2BFF)."
        )

    return {
        "bin_bytes": bin_bytes,
        "load_addr": RAM_BASE,
        "entry_pc": RAM_BASE,
        "elf_bytes": elf_bytes,
        "symbols": {},
        "source_lines": {},
        "asm_text": "",
        "compiler_used": "gcc",
    }


def compile_c_source_ex(
    source_text: str,
    source_filename: Optional[str] = None,
    compiler_mode: str = C_COMPILER_AUTO,
) -> Dict[str, object]:
    """Compiles C source using `rv32cc` (built-in) or `riscv-none-elf-gcc` (fallback).

    Returns a dict containing `bin_bytes`, `load_addr`, `entry_pc`, `elf_bytes`,
    `symbols`, `source_lines`, `asm_text`, and `compiler_used`.
    """
    mode = (compiler_mode or C_COMPILER_AUTO).lower()
    if mode == C_COMPILER_BUILTIN:
        return _compile_c_with_rv32cc(source_text, source_filename=source_filename)
    if mode == C_COMPILER_GCC:
        return _compile_c_with_gcc(source_text, source_filename=source_filename)
    if is_rv32cc_available():
        return _compile_c_with_rv32cc(source_text, source_filename=source_filename)
    return _compile_c_with_gcc(source_text, source_filename=source_filename)


def compile_c_source(
    source_text: str,
    source_filename: Optional[str] = None,
    compiler_mode: str = C_COMPILER_AUTO,
) -> Tuple[bytes, int, int, Optional[bytes]]:
    """Compiles C source for iceFUN User RAM (`0x00002000`).

    Returns `(bin_bytes, load_addr, entry_pc, elf_bytes_or_None)`.
    """
    res = compile_c_source_ex(source_text, source_filename=source_filename, compiler_mode=compiler_mode)
    return res["bin_bytes"], res["load_addr"], res["entry_pc"], res["elf_bytes"]
