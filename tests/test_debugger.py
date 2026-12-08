"""
Automated test suite for the iceFUN RV32I Hardware Debugger.
"""

import os
import sys
import tkinter as tk
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from debugger.constants import (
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
    DETACH_ACK_WORD,
    EBREAK_WORD,
    MAGIC_WAKE_BYTES,
    PING_SIGNATURE_WORD,
    RAM_BASE,
    STATUS_FLAG_HALTED,
    STATUS_FLAG_STEP_DONE,
)
from debugger.cpu_state import RV32ICPUState
from debugger.debug_symbols import DebugSymbolTable, parse_elf_image, parse_ihex
from debugger.debugger import SparseMemory
from debugger.rv32i_assembler import RV32IAssembler, compile_c_source, is_c_source
from debugger.rv32i_disassembler import (
    RV32IDisassembler,
    format_memory_operand_tooltip,
    is_call_instruction,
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
        bin_bytes, load_addr, entry_pc, elf_bytes = compile_c_source(src, hello_c)
        self.assertEqual(load_addr, RAM_BASE)
        self.assertEqual(entry_pc, RAM_BASE)
        self.assertGreater(len(bin_bytes), 32)
        self.assertTrue(elf_bytes.startswith(b"\x7fELF"))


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

            cw = ConsoleWindow(app)
            cw.append_console_bytes(b"rv32> ")
            cw.destroy()

            dlg = LoadProgramDialog(app, app.debugger)
            dlg.destroy()
            app.update_idletasks()
        finally:
            app.on_exit()


if __name__ == "__main__":
    unittest.main()
