"""
Automated test suite for the iceFUN RV32I Hardware Debugger.
"""

import os
import sys
import tkinter as tk
import unittest
from unittest import mock

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from debugger.code_editor import RV32I_INSTRUCTIONS
from debugger.constants import (
    C_COMPILER_AUTO,
    C_COMPILER_BUILTIN,
    C_COMPILER_GCC,
    CMD_CONSOLE_IO,
    CMD_DETACH,
    CMD_HALT,
    CMD_PING,
    CMD_READ_BLOCK,
    CMD_READ_REG,
    CMD_SET_BP,
    CMD_STATUS,
    CMD_STEP,
    CMD_WRITE_BLOCK,
    CMD_WRITE_REG,
    DEFAULT_USER_SP,
    DETACH_ACK_WORD,
    EBREAK_WORD,
    EXIT_TRAMPOLINE_ADDR,
    MAGIC_WAKE_BYTES,
    MMIO_LED_MATRIX,
    MMIO_RGB_LED,
    MMIO_UART_DATA,
    MMIO_UART_STATUS,
    PING_SIGNATURE_WORD,
    RAM_BASE,
    STATUS_FLAG_HALTED,
    STATUS_FLAG_STEP_DONE,
    USER_RAM_SIZE,
)
from debugger.cpu_state import RV32ICPUState
from debugger.debug_symbols import DebugSymbolTable, parse_elf_image, parse_ihex
from debugger.debugger import SparseMemory
from debugger.rv32cc_bridge import get_rv32cc_version, is_rv32cc_available
from debugger.rv32i_assembler import (
    RV32IAssembler,
    compile_c_source,
    compile_c_source_ex,
    is_c_source,
)
from debugger.rv32i_disassembler import (
    RV32IDisassembler,
    format_memory_operand_tooltip,
    is_call_instruction,
)
from debugger.rv32i_help import (
    RV32I_HELP,
    extract_asm_token_at,
    format_instruction_help,
    get_instruction_help,
)
from debugger.transport import RV32Transport
from debugger.ui import App
from debugger.console_window import ConsoleWindow
from debugger.load_app_dialog import LoadProgramDialog


class MockSerialStream:
    """In-memory pyserial-compatible stream simulating `debug_transport_uart` + `debug_core`."""

    def __init__(self):
        self.is_open = True
        self.timeout = 1.0
        self.debug_mode = False
        self.halted = False
        self.pc = 0x00000000
        self.regs = [0] * 32
        self.mem = bytearray(0x4000)
        self.hw_bps = {}
        self.console_tx = bytearray(b"hi!")
        self._rx_buf = bytearray()
        self._tx_log = bytearray()

    @property
    def in_waiting(self):
        return len(self._rx_buf)

    def reset_input_buffer(self):
        self._rx_buf.clear()

    def reset_output_buffer(self):
        pass

    def close(self):
        self.is_open = False

    def _push_resp(self, flags, arg, word):
        self._rx_buf.extend(bytes([flags & 0xFF, arg & 0xFF]) + (word & 0xFFFFFFFF).to_bytes(4, "big"))

    def write(self, data: bytes):
        self._tx_log.extend(data)
        if not self.debug_mode:
            if MAGIC_WAKE_BYTES in self._tx_log:
                self.debug_mode = True
                self._tx_log.clear()
                self._push_resp(0x00, 0x52, PING_SIGNATURE_WORD)
            return len(data)

        # Handle burst write payload if pending
        while len(self._tx_log) >= 6:
            cmd = self._tx_log[0]
            arg = self._tx_log[1]
            word = int.from_bytes(self._tx_log[2:6], "big")
            if cmd == CMD_WRITE_BLOCK:
                cnt = 256 if arg == 0 else arg
                if len(self._tx_log) < 6 + cnt:
                    break
                payload = self._tx_log[6 : 6 + cnt]
                del self._tx_log[: 6 + cnt]
                self.mem[word : word + cnt] = payload
                flags = STATUS_FLAG_HALTED if self.halted else 0
                self._push_resp(flags, arg, word + cnt)
                continue

            del self._tx_log[:6]
            flags = STATUS_FLAG_HALTED if self.halted else 0
            if self.console_tx:
                flags |= 0x10

            if cmd == CMD_PING:
                self._push_resp(flags, cmd, PING_SIGNATURE_WORD)
            elif cmd == CMD_STATUS:
                self._push_resp(flags, cmd, self.pc)
            elif cmd == CMD_HALT:
                self.halted = True
                self._push_resp(flags | STATUS_FLAG_HALTED, cmd, self.pc)
            elif cmd == CMD_STEP:
                self.pc += 4
                self._push_resp(flags | STATUS_FLAG_HALTED | STATUS_FLAG_STEP_DONE, cmd, self.pc)
            elif cmd == CMD_READ_REG:
                val = 0 if arg == 0 else (self.pc if arg == 32 else self.regs[arg & 31])
                self._push_resp(flags, arg, val)
            elif cmd == CMD_WRITE_REG:
                if 1 <= arg < 32:
                    self.regs[arg] = word
                val = 0 if arg == 0 else self.regs[arg & 31]
                self._push_resp(flags, arg, val)
            elif cmd == CMD_SET_BP:
                slot = arg & 3
                if arg & 0x80:
                    self.hw_bps[slot] = word
                else:
                    self.hw_bps.pop(slot, None)
                self._push_resp(flags, arg, word)
            elif cmd == CMD_READ_BLOCK:
                cnt = 256 if arg == 0 else arg
                self._push_resp(flags, arg, word)
                self._rx_buf.extend(self.mem[word : word + cnt])
            elif cmd == CMD_CONSOLE_IO:
                if arg & 1:
                    self.console_tx.append(word & 0xFF)
                take = bytes(self.console_tx[:4])
                del self.console_tx[:4]
                packed = int.from_bytes(take.ljust(4, b"\x00"), "big")
                new_flags = (STATUS_FLAG_HALTED if self.halted else 0) | (0x10 if self.console_tx else 0)
                self._push_resp(new_flags, len(take), packed)
            elif cmd == CMD_DETACH:
                self.debug_mode = False
                self._push_resp(0x00, cmd, DETACH_ACK_WORD)
            else:
                self._push_resp(flags, cmd, self.pc)
        return len(data)

    def read(self, size=1):
        out = bytes(self._rx_buf[:size])
        del self._rx_buf[: len(out)]
        return out


class TestRV32IDisassembler(unittest.TestCase):
    def test_decode_instructions_and_pseudos(self):
        dis = RV32IDisassembler(use_abi=True)
        self.assertEqual(dis.decode_word(0x00000013, 0x2000).mnemonic, "nop")
        self.assertEqual(dis.decode_word(0x00008067, 0x2000).mnemonic, "ret")
        self.assertEqual(dis.decode_word(0x00100073, 0x2000).mnemonic, "ebreak")
        self.assertEqual(dis.decode_word(0x00000073, 0x2000).mnemonic, "ecall")

        lui = dis.decode_word(0x10000537, 0x2000)
        self.assertEqual(lui.mnemonic, "lui")
        self.assertEqual(lui.operands, "a0, 0x10000")

        sw = dis.decode_word(0x00552423, 0x2004)  # sw t0, 8(a0)
        self.assertEqual(sw.mnemonic, "sw")
        self.assertIsNotNone(sw.mem_operand)
        st = RV32ICPUState({"a0": 0x10000010})
        self.assertEqual(sw.mem_operand.resolve(st), 0x10000018)

        mem = SparseMemory()
        mem.write_bytes(0x10000018, (0xCAFEBABE).to_bytes(4, "little"))
        tip = format_memory_operand_tooltip(sw.mem_operand, st, mem, symbol_name="MMIO_SPEAKER")
        self.assertIn("0x10000018", tip)
        self.assertIn("CAFEBABE", tip)
        self.assertIn("MMIO_SPEAKER", tip)

    def test_call_detection_and_patch_masking(self):
        # jal ra, +16 -> call; jal zero, +16 -> j (not call)
        self.assertTrue(is_call_instruction(0x010000EF))
        self.assertFalse(is_call_instruction(0x0100006F))

        mem = SparseMemory()
        orig_word = 0x04B00293  # li t0, 0x4B
        mem.write_bytes(0x2000, EBREAK_WORD.to_bytes(4, "little"))
        dis = RV32IDisassembler()
        inst = dis.disassemble_one(mem, 0x2000, active_patches={0x2000: orig_word.to_bytes(4, "little")})
        self.assertEqual(inst.word, orig_word)
        self.assertEqual(inst.mnemonic, "li")


class TestRV32IAssembler(unittest.TestCase):
    def test_roundtrip_assembly(self):
        src = """
        .org 0x2000
        .equ VAL, 0x42
        start:
            lui  a0, 0x10000
            li   t0, VAL
            addi t1, t0, -2
            add  a0, t0, t1
            sw   a0, 16(zero)
            beq  t0, t1, done
            jal  ra, helper
        done:
            ebreak
        helper:
            mv   a0, t0
            ret
        msg:
            .asciz "OK"
        """
        asm = RV32IAssembler()
        code, origin = asm.assemble(src)
        self.assertEqual(origin, RAM_BASE)
        self.assertIn("helper", asm.label_to_addr)
        self.assertIn("done", asm.label_to_addr)

        mem = SparseMemory()
        mem.write_bytes(origin, code)
        dis = RV32IDisassembler()
        block = dis.disassemble_block(mem, origin, 8)
        self.assertEqual(block[0].mnemonic, "lui")
        self.assertEqual(block[1].mnemonic, "li")
        self.assertEqual(block[3].mnemonic, "add")
        self.assertEqual(block[6].is_call, True)

    def test_gcc_compile_hello_ram(self):
        hello_c = os.path.join(REPO_ROOT, "fw", "examples", "hello_ram", "hello_ram.c")
        with open(hello_c, "r", encoding="utf-8") as f:
            src = f.read()
        self.assertTrue(is_c_source(src, hello_c))
        bin_bytes, load_addr, entry_pc, elf_bytes = compile_c_source(
            src, hello_c, compiler_mode=C_COMPILER_GCC
        )
        self.assertEqual(load_addr, RAM_BASE)
        self.assertEqual(entry_pc, RAM_BASE)
        self.assertGreater(len(bin_bytes), 32)
        self.assertTrue(elf_bytes.startswith(b"\x7fELF"))

    def test_rv32cc_compile_hello_ram(self):
        self.assertTrue(is_rv32cc_available())
        self.assertIn("rv32cc", get_rv32cc_version() or "")
        hello_c = os.path.join(REPO_ROOT, "fw", "examples", "hello_ram", "hello_ram.c")
        with open(hello_c, "r", encoding="utf-8") as f:
            src = f.read()
        res = compile_c_source_ex(src, hello_c, compiler_mode=C_COMPILER_BUILTIN)
        bin_bytes = res["bin_bytes"]
        self.assertEqual(res["compiler_used"], "rv32cc")
        self.assertEqual(res["load_addr"], RAM_BASE)
        self.assertEqual(res["entry_pc"], RAM_BASE)
        self.assertIsNone(res["elf_bytes"])
        self.assertLessEqual(len(bin_bytes), USER_RAM_SIZE)
        self.assertIn("ram_main", res["symbols"].values())
        self.assertGreater(len(res["source_lines"]), 0)

        # Verify every emitted 32-bit word decodes cleanly as pure RV32I (no RV32M)
        mem = SparseMemory()
        mem.write_bytes(RAM_BASE, bin_bytes)
        dis = RV32IDisassembler()
        ram_main_pc = next(a for a, n in res["symbols"].items() if n == "ram_main")
        for addr in range(RAM_BASE, ram_main_pc + 16, 4):
            inst = dis.disassemble_one(mem, addr)
            self.assertNotIn(inst.mnemonic, ("mul", "mulh", "div", "divu", "rem", "remu", "???"))

    def test_rv32cc_auto_fallback_to_gcc(self):
        hello_c = os.path.join(REPO_ROOT, "fw", "examples", "hello_ram", "hello_ram.c")
        with open(hello_c, "r", encoding="utf-8") as f:
            src = f.read()
        with mock.patch("debugger.rv32i_assembler.is_rv32cc_available", return_value=False):
            res = compile_c_source_ex(src, hello_c, compiler_mode=C_COMPILER_AUTO)
        self.assertEqual(res["compiler_used"], "gcc")
        self.assertTrue(res["elf_bytes"].startswith(b"\x7fELF"))


def _sext(val: int, bits: int) -> int:
    sign = 1 << (bits - 1)
    mask = (1 << bits) - 1
    v = val & mask
    return v - (1 << bits) if (v & sign) else v


def _run_rv32i_program(bin_bytes: bytes, entry_pc: int = RAM_BASE, max_steps: int = 200000):
    """Minimal strict-RV32I interpreter for functional verification of compiled C binaries."""
    mem = bytearray(0x4000)
    mem[entry_pc : entry_pc + len(bin_bytes)] = bin_bytes
    mem[EXIT_TRAMPOLINE_ADDR : EXIT_TRAMPOLINE_ADDR + 4] = EBREAK_WORD.to_bytes(4, "little")

    regs = [0] * 32
    regs[1] = EXIT_TRAMPOLINE_ADDR  # ra
    regs[2] = DEFAULT_USER_SP       # sp
    pc = entry_pc
    uart_tx = bytearray()
    mmio = {}

    def read_u32(addr: int) -> int:
        if addr == MMIO_UART_STATUS:
            return 0
        if addr in mmio:
            return mmio[addr]
        if 0 <= addr <= len(mem) - 4:
            return int.from_bytes(mem[addr : addr + 4], "little")
        return 0

    def read_mem(addr: int, size: int) -> int:
        if addr >= 0x10000000:
            return read_u32(addr & ~3) >> ((addr & 3) * 8) & ((1 << (size * 8)) - 1)
        return int.from_bytes(mem[addr : addr + size], "little")

    def write_mem(addr: int, size: int, val: int):
        if addr == MMIO_UART_DATA:
            uart_tx.append(val & 0xFF)
            return
        if addr >= 0x10000000:
            mmio[addr & ~3] = val & 0xFFFFFFFF
            return
        mem[addr : addr + size] = (val & ((1 << (size * 8)) - 1)).to_bytes(size, "little")

    for _ in range(max_steps):
        insn = int.from_bytes(mem[pc : pc + 4], "little")
        if insn == EBREAK_WORD:
            return regs[10], bytes(uart_tx), mmio

        opcode = insn & 0x7F
        rd = (insn >> 7) & 0x1F
        f3 = (insn >> 12) & 0x7
        rs1 = (insn >> 15) & 0x1F
        rs2 = (insn >> 20) & 0x1F
        f7 = (insn >> 25) & 0x7F
        next_pc = (pc + 4) & 0xFFFFFFFF

        if opcode == 0x37:  # LUI
            regs[rd] = insn & 0xFFFFF000
        elif opcode == 0x17:  # AUIPC
            regs[rd] = (pc + (insn & 0xFFFFF000)) & 0xFFFFFFFF
        elif opcode == 0x6F:  # JAL
            imm = (
                ((insn >> 31) & 1) << 20
                | ((insn >> 12) & 0xFF) << 12
                | ((insn >> 20) & 1) << 11
                | ((insn >> 21) & 0x3FF) << 1
            )
            regs[rd] = next_pc
            next_pc = (pc + _sext(imm, 21)) & 0xFFFFFFFF
        elif opcode == 0x67:  # JALR
            imm = _sext(insn >> 20, 12)
            target = (regs[rs1] + imm) & ~1 & 0xFFFFFFFF
            regs[rd] = next_pc
            next_pc = target
        elif opcode == 0x63:  # BRANCH
            imm = (
                ((insn >> 31) & 1) << 12
                | ((insn >> 7) & 1) << 11
                | ((insn >> 25) & 0x3F) << 5
                | ((insn >> 8) & 0xF) << 1
            )
            off = _sext(imm, 13)
            u1, u2 = regs[rs1] & 0xFFFFFFFF, regs[rs2] & 0xFFFFFFFF
            s1, s2 = _sext(u1, 32), _sext(u2, 32)
            taken = (
                (f3 == 0 and u1 == u2)
                or (f3 == 1 and u1 != u2)
                or (f3 == 4 and s1 < s2)
                or (f3 == 5 and s1 >= s2)
                or (f3 == 6 and u1 < u2)
                or (f3 == 7 and u1 >= u2)
            )
            if taken:
                next_pc = (pc + off) & 0xFFFFFFFF
        elif opcode == 0x03:  # LOAD
            addr = (regs[rs1] + _sext(insn >> 20, 12)) & 0xFFFFFFFF
            if f3 == 0:
                regs[rd] = _sext(read_mem(addr, 1), 8) & 0xFFFFFFFF
            elif f3 == 1:
                regs[rd] = _sext(read_mem(addr, 2), 16) & 0xFFFFFFFF
            elif f3 == 2:
                regs[rd] = read_mem(addr, 4)
            elif f3 == 4:
                regs[rd] = read_mem(addr, 1)
            elif f3 == 5:
                regs[rd] = read_mem(addr, 2)
        elif opcode == 0x23:  # STORE
            imm = ((insn >> 25) << 5) | ((insn >> 7) & 0x1F)
            addr = (regs[rs1] + _sext(imm, 12)) & 0xFFFFFFFF
            write_mem(addr, 1 << f3, regs[rs2])
        elif opcode == 0x13:  # OP-IMM
            imm = _sext(insn >> 20, 12)
            u1 = regs[rs1] & 0xFFFFFFFF
            s1 = _sext(u1, 32)
            sh = rs2
            if f3 == 0:
                regs[rd] = (u1 + imm) & 0xFFFFFFFF
            elif f3 == 2:
                regs[rd] = 1 if s1 < imm else 0
            elif f3 == 3:
                regs[rd] = 1 if u1 < (imm & 0xFFFFFFFF) else 0
            elif f3 == 4:
                regs[rd] = (u1 ^ imm) & 0xFFFFFFFF
            elif f3 == 6:
                regs[rd] = (u1 | imm) & 0xFFFFFFFF
            elif f3 == 7:
                regs[rd] = (u1 & imm) & 0xFFFFFFFF
            elif f3 == 1:
                regs[rd] = (u1 << sh) & 0xFFFFFFFF
            elif f3 == 5:
                regs[rd] = ((s1 >> sh) & 0xFFFFFFFF) if (f7 & 0x20) else (u1 >> sh)
        elif opcode == 0x33:  # OP
            if f7 == 0x01:
                raise AssertionError(f"Unexpected RV32M instruction at 0x{pc:08X}: 0x{insn:08X}")
            u1, u2 = regs[rs1] & 0xFFFFFFFF, regs[rs2] & 0xFFFFFFFF
            s1, s2 = _sext(u1, 32), _sext(u2, 32)
            sh = u2 & 0x1F
            if f3 == 0:
                regs[rd] = ((u1 - u2) if (f7 & 0x20) else (u1 + u2)) & 0xFFFFFFFF
            elif f3 == 1:
                regs[rd] = (u1 << sh) & 0xFFFFFFFF
            elif f3 == 2:
                regs[rd] = 1 if s1 < s2 else 0
            elif f3 == 3:
                regs[rd] = 1 if u1 < u2 else 0
            elif f3 == 4:
                regs[rd] = u1 ^ u2
            elif f3 == 5:
                regs[rd] = ((s1 >> sh) & 0xFFFFFFFF) if (f7 & 0x20) else (u1 >> sh)
            elif f3 == 6:
                regs[rd] = u1 | u2
            elif f3 == 7:
                regs[rd] = u1 & u2
        elif opcode == 0x0F:  # FENCE
            pass
        else:
            raise AssertionError(f"Unsupported opcode 0x{opcode:02X} at 0x{pc:08X}")

        regs[0] = 0
        pc = next_pc

    raise AssertionError("RV32I simulation exceeded max_steps without returning")


class TestRV32CCFunctionalExecution(unittest.TestCase):
    def test_execute_hello_ram(self):
        hello_c = os.path.join(REPO_ROOT, "fw", "examples", "hello_ram", "hello_ram.c")
        with open(hello_c, "r", encoding="utf-8") as f:
            src = f.read()
        res = compile_c_source_ex(src, hello_c, compiler_mode=C_COMPILER_BUILTIN)
        ret_a0, uart_bytes, mmio = _run_rv32i_program(res["bin_bytes"], res["entry_pc"])
        self.assertEqual(uart_bytes, b"Hello from user RAM on iceFUN RV32I!\r\n")
        self.assertEqual(mmio.get(MMIO_LED_MATRIX), 0x18244281)
        self.assertEqual(mmio.get(MMIO_RGB_LED), 0x04)
        self.assertEqual(ret_a0, 0x12345678)

    def test_execute_c_features_end_to_end(self):
        src = """
        #include <stdint.h>
        struct Node {
            uint16_t a;
            uint8_t b;
            int32_t c;
        };
        int g_bss_val;
        int g_data_val = 7;

        static int fact(int n) {
            if (n <= 1) return 1;
            return n * fact(n - 1);
        }

        uint32_t ram_main(void) {
            struct Node n;
            struct Node *pn = &n;
            n.a = 300;
            pn->b = (uint8_t)0x12AB;
            pn->c = -10;

            int arr[4] = {2, 4, 6, 8};
            int *p = arr;
            int sum = 0;
            for (int i = 0; i < 4; i++) {
                sum += *p++;
            }

            int q = (-47) / 5;   // -9
            int r = (-47) % 5;   // -2
            uint32_t u = 0x80000010u;
            uint32_t ush = u >> 4; // logical right shift: 0x08000001
            int32_t ssh = ((int32_t)(-64)) >> 2; // arithmetic right shift: -16

            int sw = 0;
            int k = 2;
            switch (k) {
                case 1: sw = 100; break;
                case 2: sw = 25; break;
                default: sw = 1; break;
            }
            int tern = (g_bss_val == 0) ? g_data_val : -1;

            // Expected:
            // fact(5)=120, n.a=300, n.b=0xAB=171, n.c=-10, sum=20, q=-9, r=-2,
            // ush=0x08000001, ssh=-16, sw=25, tern=7
            // total = 120 + 300 + 171 - 10 + 20 - 9 - 2 + 0x08000001 - 16 + 25 + 7
            //       = 606 + 0x08000001 = 0x0800025F
            return (uint32_t)(fact(5) + n.a + n.b + n.c + sum + q + r + (int32_t)ush + ssh + sw + tern);
        }
        """
        res = compile_c_source_ex(src, compiler_mode=C_COMPILER_BUILTIN)
        self.assertLessEqual(len(res["bin_bytes"]), USER_RAM_SIZE)
        ret_a0, _uart, _mmio = _run_rv32i_program(res["bin_bytes"], res["entry_pc"])
        self.assertEqual(ret_a0, 0x0800025F)


class TestDebugSymbols(unittest.TestCase):
    def test_monitor_and_hello_ram_elf_and_ihex(self):
        mon_elf = os.path.join(REPO_ROOT, "build", "monitor.elf")
        with open(mon_elf, "rb") as f:
            raw = f.read()
        entry, segs = parse_elf_image(raw)
        self.assertEqual(entry, 0)
        self.assertGreaterEqual(len(segs), 1)

        tbl = DebugSymbolTable()
        ok, _msg = tbl.load_from_file(mon_elf, source_dirs=[os.path.join(REPO_ROOT, "fw")])
        self.assertTrue(ok)
        self.assertIn("main", tbl.symbols_by_name)
        main_addr = tbl.symbols_by_name["main"]
        loc = tbl.get_source_location(main_addr)
        self.assertIsNotNone(loc)
        self.assertEqual(loc[0], "monitor.c")

        ihex_path = os.path.join(REPO_ROOT, "build", "hello_ram.ihex")
        with open(ihex_path, "r", encoding="utf-8") as f:
            hex_segs, _ = parse_ihex(f.read())
        self.assertGreaterEqual(len(hex_segs), 1)
        self.assertEqual(hex_segs[0][0], RAM_BASE)


class TestCPUState(unittest.TestCase):
    def test_aliases_and_diff(self):
        s1 = RV32ICPUState({"a0": 0x11, "sp": 0x2BF8}, {"pc": 0x2000})
        s2 = RV32ICPUState({"x10": 0x22, "sp": 0x2BF8, "x0": 0x9999}, {"pc": 0x2004})
        self.assertEqual(s2.zero, 0)
        self.assertEqual(s2.a0, 0x22)
        diff = s2.diff(s1)
        self.assertIn("a0", diff)
        self.assertIn("x10", diff)
        self.assertIn("pc", diff)
        self.assertNotIn("sp", diff)


class TestTransportMock(unittest.TestCase):
    def test_mock_protocol(self):
        mock = MockSerialStream()
        t = RV32Transport("MOCK", stream=mock)
        ok, msg = t.ping()
        self.assertTrue(ok)
        self.assertIn("RV32", msg)

        st = t.halt()
        self.assertTrue(st["halted"])
        self.assertEqual(t.write_reg(5, 0xCAFEBABE), 0xCAFEBABE)
        self.assertEqual(t.read_reg(5), 0xCAFEBABE)
        self.assertEqual(t.write_reg(0, 0xFFFFFFFF), 0)

        payload = bytes(range(64))
        self.assertEqual(t.write_mem_block(0x2000, payload), 64)
        self.assertEqual(bytes(t.read_mem_block(0x2000, 64)), payload)

        self.assertTrue(t.set_hw_bp(0, 0x2010, enable=True))
        flags, con_bytes = t.console_io(tx_byte=ord("!"))
        self.assertEqual(con_bytes, b"hi!!")
        self.assertFalse(bool(flags & 0x10))

        st_step = t.step()
        self.assertTrue(st_step["step_done"])
        self.assertEqual(st_step["pc"], 4)
        t.close(detach=True)
        self.assertFalse(mock.debug_mode)


class TestRV32IHelp(unittest.TestCase):
    def test_rv32i_help_complete_coverage(self):
        c_keywords = {
            "void", "int", "char", "short", "long", "unsigned", "signed", "uint32_t",
            "uint16_t", "uint8_t", "int32_t", "int16_t", "int8_t", "volatile", "const",
            "static", "inline", "struct", "typedef", "enum", "if", "else", "for",
            "while", "do", "switch", "case", "default", "break", "continue", "return",
            "sizeof", "#include", "#define", "#ifdef", "#ifndef", "#endif",
        }
        asm_tokens = [tok for tok in RV32I_INSTRUCTIONS if tok not in c_keywords]
        self.assertGreaterEqual(len(asm_tokens), 75)
        for tok in asm_tokens:
            entry = get_instruction_help(tok.upper())
            self.assertIsNotNone(entry, f"Missing help entry for '{tok}'")
            self.assertTrue(entry.syntax)
            self.assertTrue(entry.operation)
            self.assertTrue(entry.description)
            formatted = format_instruction_help(tok)
            self.assertIsNotNone(formatted)
            self.assertIn(entry.syntax, formatted)

        # Spot-check additional assembler/disassembler directives and CSR/pseudo entries
        for extra in (".hword", ".dword", ".skip", ".local", ".file", ".loc", "fence.i", "csrrwi", "beqz", "ret"):
            self.assertIn(extra, RV32I_HELP)

        self.assertEqual(extract_asm_token_at("  addi a0, a1, 4", 3), "addi")
        self.assertEqual(extract_asm_token_at("  fence.i", 7), "fence.i")
        self.assertEqual(extract_asm_token_at(".org 0x2000", 0), ".org")
        self.assertIsNone(extract_asm_token_at("  addi a0, a1, 4", 0))
        self.assertIsNone(extract_asm_token_at("  addi a0, a1, 4", 99))


class TestGUISmoke(unittest.TestCase):
    def test_app_offline_smoke(self):
        try:
            app = App(port=None)
        except tk.TclError as e:
            self.skipTest(f"Tk display unavailable: {e}")
            return

        try:
            app.code_editor.set_text(".org 0x2000\nstart:\n  li a0, 42\n  ret\n")
            self.assertTrue(app.compile_code(quiet=True))
            app.registers_panel.toggle_reg_names()
            app.update_ui()

            # Built-in RV32CC C compile smoke test (offline)
            app.code_editor.set_text(
                "#include \"soc.h\"\n"
                "uint32_t ram_main(void) {\n"
                "  MMIO_RGB_LED = 2u;\n"
                "  return 0x42u;\n"
                "}\n"
            )
            self.assertTrue(app.compile_code(quiet=True))
            self.assertEqual(app.debugger.last_compiler_used, "rv32cc")
            self.assertIn("[RV32CC]", app.status_var.get())
            self.assertTrue(app.debugger.debug_symbols.has_data())
            ram_main_addr = app.debugger.debug_symbols.symbols_by_name.get("ram_main")
            self.assertIsNotNone(ram_main_addr)
            loc = app.debugger.debug_symbols.get_source_location(ram_main_addr)
            self.assertIsNotNone(loc)

            cw = ConsoleWindow(app)
            cw.append_console_bytes(b"rv32> ")
            cw.destroy()

            dlg = LoadProgramDialog(app, app.debugger)
            dlg.destroy()
            app.update_idletasks()
        finally:
            app.on_exit()

    def test_gui_hover_help_smoke(self):
        try:
            app = App(port=None)
        except tk.TclError as e:
            self.skipTest(f"Tk display unavailable: {e}")
            return

        try:
            app.code_editor.set_text(".org 0x2000\nstart:\n  lw a0, 0(sp)\n  addi a0, a0, 1\n  ret\n")
            self.assertTrue(app.compile_code(quiet=True))
            app.update_idletasks()

            # CodeEditor hover tooltip show & hide
            bbox = app.code_editor.code_text.bbox("3.3")
            if bbox:
                hit = app.code_editor._get_hovered_asm_command(bbox[0] + 1, bbox[1] + 1)
                self.assertEqual(hit, (3, 3, "lw"))
            app.code_editor._hover_target = (3, "lw")
            app.code_editor._show_insn_tooltip("lw", 100, 100, expected_key=(3, "lw"))
            self.assertIsNotNone(app.code_editor._hover_tooltip)
            self.assertIn("Load Word", app.code_editor._hover_tooltip_lbl.cget("text"))
            app.code_editor._hide_insn_tooltip()
            self.assertIsNone(app.code_editor._hover_tooltip)

            # MemoryPanel debug disassembly mnemonic hover vs memory operand hover
            dbg_panel = next((p for p in app.memory_panels if p.is_debug_mode()), None)
            self.assertIsNotNone(dbg_panel)
            dbg_panel.start_var.set("00002000")
            app.update_ui()
            app.update_idletasks()
            self.assertGreater(len(dbg_panel.disasm_rows), 0)
            inst0 = dbg_panel.disasm_rows[0]["inst"]
            self.assertEqual(dbg_panel._get_hovered_mnemonic(0, 2), inst0.mnemonic)
            dbg_panel._hover_target = ("insn", 0, inst0.mnemonic.lower())
            dbg_panel._show_insn_tooltip(0, inst0.mnemonic, 120, 120, expected_key=("insn", 0, inst0.mnemonic.lower()))
            self.assertIsNotNone(dbg_panel._hover_tooltip)
            self.assertIn(inst0.mnemonic, dbg_panel._hover_tooltip_lbl.cget("text"))
            dbg_panel._hide_mem_tooltip()
            self.assertIsNone(dbg_panel._hover_tooltip)
        finally:
            app.on_exit()


if __name__ == "__main__":
    unittest.main()
