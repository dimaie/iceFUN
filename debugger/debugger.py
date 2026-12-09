"""
debugger.py - Debugger Model and Asynchronous Hardware Bridge for the iceFUN RV32I SoC.

Maintains 32-bit RV32I CPU state, sparse memory cache (Monitor ROM, User/Monitor RAM,
and MMIO peripherals), delta tracking, hybrid Hardware (4 slots across ROM & RAM) +
Software (EBREAK in User RAM) breakpoints, ELF/IHEX/BIN program loading, and live
console TX/RX bridging.
All serial/TCP communications execute on a dedicated background worker thread so the
Tkinter UI event loop is never blocked.
"""

import os
import queue
import threading
import time
from typing import Dict, Optional

from .constants import (
    ABI_REG_NAMES,
    ADDR_ALIGN_MASK,
    APP_KIND_EDITOR,
    APP_KIND_RAM,
    APP_KIND_ROM,
    BYTE_MASK,
    C_COMPILER_AUTO,
    CMD_ACTION_COMPILE_UPLOAD,
    CMD_ACTION_CONNECT,
    CMD_ACTION_CONSOLE_IO,
    CMD_ACTION_DISCONNECT,
    CMD_ACTION_EXIT,
    CMD_ACTION_HALT,
    CMD_ACTION_LOAD_PROGRAM,
    CMD_ACTION_PEEK_MEM,
    CMD_ACTION_PING,
    CMD_ACTION_RESET,
    CMD_ACTION_RESUME,
    CMD_ACTION_SET_PC,
    CMD_ACTION_STEP,
    CMD_ACTION_STEP_OVER,
    CMD_ACTION_SYNC_MEM,
    CMD_ACTION_UNLOAD_PROGRAM,
    CMD_ACTION_WRITE_MEM,
    CMD_ACTION_WRITE_MMIO,
    CMD_ACTION_WRITE_REG,
    CODE_SYNC_WINDOW_BYTES,
    COMM_STATE_BUSY,
    COMM_STATE_CONNECTING,
    COMM_STATE_DISCONNECTED,
    COMM_STATE_ERROR,
    COMM_STATE_IDLE,
    COMM_STATE_READY,
    DEFAULT_BAUD_RATE,
    DEFAULT_USER_SP,
    EBREAK_WORD,
    EDITOR_APP_DISPLAY_NAME,
    EXIT_TRAMPOLINE_ADDR,
    HW_BP_SLOTS,
    MMIO_BASE,
    MMIO_BUTTONS,
    MMIO_LED_MATRIX,
    MMIO_RGB_LED,
    MMIO_SIZE,
    MMIO_SPEAKER,
    MMIO_TIMER_CYCLES,
    MMIO_TIMER_US,
    MON_RAM_BASE,
    MON_RAM_SIZE,
    RAM_BASE,
    REG_ID_PC,
    ROM_BASE,
    ROM_SIZE,
    STACK_SYNC_WINDOW_BYTES,
    STEP_OVER_FAST_POLL_INTERVAL_SEC,
    STEP_OVER_FAST_POLL_SEC,
    TARGET_RUN_POLL_SEC,
    TOTAL_BRAM_SIZE,
    USER_RAM_SIZE,
    WORD32_MASK,
    WORKER_QUEUE_POLL_SEC,
    X_REG_NAMES,
)
from .cpu_state import RV32ICPUState
from .debug_symbols import DebugSymbolTable, parse_elf_image, parse_ihex
from .rv32i_assembler import RV32IAssembler, compile_c_source_ex, is_c_source
from .rv32i_disassembler import RV32IDisassembler, is_call_instruction
from .transport import RV32Transport, find_default_port


class SparseMemory:
    """Byte-addressable sparse memory cache covering BRAM (0x0000..0x2FFF), MMIO (0x10000000+), and arbitrary addresses."""

    def __init__(self):
        self.bram = bytearray(TOTAL_BRAM_SIZE)
        self.mmio = bytearray(MMIO_SIZE)
        self.extra: Dict[int, int] = {}

    def __getitem__(self, key):
        if isinstance(key, slice):
            start = key.start or 0
            stop = key.stop or 0
            step = key.step or 1
            return bytearray(self[a] for a in range(start, stop, step))
        addr = key & WORD32_MASK
        if addr < TOTAL_BRAM_SIZE:
            return self.bram[addr]
        if MMIO_BASE <= addr < MMIO_BASE + MMIO_SIZE:
            return self.mmio[addr - MMIO_BASE]
        return self.extra.get(addr, 0)

    def __setitem__(self, key, val):
        if isinstance(key, slice):
            start = key.start or 0
            for idx, b in enumerate(val):
                self[start + idx] = b
            return
        addr = key & WORD32_MASK
        b = int(val) & BYTE_MASK
        if addr < TOTAL_BRAM_SIZE:
            self.bram[addr] = b
        elif MMIO_BASE <= addr < MMIO_BASE + MMIO_SIZE:
            self.mmio[addr - MMIO_BASE] = b
        else:
            self.extra[addr] = b

    def read_u32(self, addr: int) -> int:
        a = addr & ADDR_ALIGN_MASK
        return self[a] | (self[a + 1] << 8) | (self[a + 2] << 16) | (self[a + 3] << 24)

    def write_bytes(self, start_addr: int, data: bytes):
        for i, b in enumerate(data):
            self[(start_addr + i) & WORD32_MASK] = b

    def copy_from(self, other: "SparseMemory"):
        self.bram[:] = other.bram
        self.mmio[:] = other.mmio
        self.extra = dict(other.extra)


class RV32IDebugger:
    """Core debugger model bridging the UI components to the iceFUN RV32I FPGA hardware asynchronously."""

    def __init__(self, port=None, baud=DEFAULT_BAUD_RATE, ui_dispatcher=None):
        self.port = port or find_default_port()
        self.baud = baud
        self.ui_dispatcher = ui_dispatcher
        self.comm_callback = None
        self.on_target_halt_callback = None
        self.on_console_data_callback = None

        self.transport: Optional[RV32Transport] = None
        self.is_connected = False
        self.running_target = False
        self.running = False

        # Memory & Delta Tracking
        self.memory = SparseMemory()
        self.original_memory = SparseMemory()
        self.last_modified_mem = set()
        self.last_modified_regs = set()

        # Breakpoints (4 HW slots work across ROM & RAM; extra slots in User RAM use SW EBREAK)
        self.breakpoints = set()
        self.hw_bp_slots: Dict[int, int] = {}
        self.active_bp_patches: Dict[int, bytes] = {}
        self.temp_step_over_bp_addr: Optional[int] = None

        # Loaded Program State
        self.app_loaded = False
        self.loading_app = False
        self.loaded_app_kind = None
        self.loaded_app_path = None
        self.app_entry_pc = ROM_BASE
        self.app_entry_context = None

        self.addr_to_line: Dict[int, int] = {}
        self.line_to_addr: Dict[int, int] = {}
        self.label_to_addr: Dict[str, int] = {}
        self.debug_symbols = DebugSymbolTable()

        self.start_addr = RAM_BASE
        self.is_dirty = False
        self.c_compiler_mode = C_COMPILER_AUTO
        self.last_compiler_used = ""
        self.assembler = RV32IAssembler()
        self.disassembler = RV32IDisassembler(use_abi=True)
        self.current_state = RV32ICPUState()
        self.prev_state: Optional[RV32ICPUState] = None

        self.last_visible_ranges = [
            (ROM_BASE, CODE_SYNC_WINDOW_BYTES),
            (RAM_BASE, 128),
            (MMIO_BASE, MMIO_SIZE),
        ]

        self.cmd_queue = queue.Queue()
        self.worker_running = True
        self.worker_thread = threading.Thread(
            target=self._worker_loop, daemon=True, name="IceFUNHardwareCommThread"
        )
        self.worker_thread.start()

    def set_dispatcher(self, dispatcher):
        self.ui_dispatcher = dispatcher

    def set_comm_callback(self, callback):
        self.comm_callback = callback

    def set_target_halt_callback(self, callback):
        self.on_target_halt_callback = callback

    def set_console_data_callback(self, callback):
        self.on_console_data_callback = callback

    def _post_ui(self, func, *args):
        if not func:
            return
        if self.ui_dispatcher:
            try:
                self.ui_dispatcher(func, *args)
            except Exception:
                pass
        else:
            try:
                func(*args)
            except Exception:
                pass

    def _notify_comm(self, text, state_type=COMM_STATE_IDLE):
        if self.comm_callback:
            self._post_ui(self.comm_callback, text, state_type)

    def stop(self):
        """Clean shutdown of background worker thread and hardware connection."""
        self.worker_running = False
        self.running_target = False
        self.running = False
        self.cmd_queue.put((CMD_ACTION_EXIT, (), None))
        if self.transport:
            try:
                if self.active_bp_patches or self.hw_bp_slots:
                    self.transport.halt()
                    self._remove_breakpoints()
            except Exception:
                pass
            try:
                self.transport.close(detach=True)
            except Exception:
                pass
            self.transport = None

    def get_state(self) -> RV32ICPUState:
        return self.current_state

    # -------------------------------------------------------------------------
    # Breakpoint & Symbol Management
    # -------------------------------------------------------------------------

    def toggle_breakpoint(self, addr: int):
        """Toggles a breakpoint at word-aligned 32-bit `addr`. Returns `(ok, msg)`."""
        if not self.is_connected or not self.app_loaded:
            return False, "Connect to target before setting breakpoints."

        addr = addr & ADDR_ALIGN_MASK
        if addr in self.breakpoints:
            self.breakpoints.remove(addr)
            return True, f"Removed breakpoint at 0x{addr:08X}"

        in_user_ram = RAM_BASE <= addr < (RAM_BASE + USER_RAM_SIZE)
        if not in_user_ram:
            rom_or_non_ram_bps = [
                b for b in self.breakpoints if not (RAM_BASE <= b < (RAM_BASE + USER_RAM_SIZE))
            ]
            if len(rom_or_non_ram_bps) >= HW_BP_SLOTS:
                return (
                    False,
                    f"All {HW_BP_SLOTS} hardware breakpoint slots are already used in ROM/non-User-RAM.",
                )

        self.breakpoints.add(addr)
        slot_type = "HW" if len(self.breakpoints) <= HW_BP_SLOTS or not in_user_ram else "SW EBREAK"
        return True, f"Breakpoint set at 0x{addr:08X} ({slot_type})"

    def clear_all_breakpoints(self):
        self.breakpoints.clear()

    def load_debug_symbols(self, host_path: str, source_dirs=None):
        return self.debug_symbols.load_from_file(host_path, source_dirs=source_dirs)

    def clear_debug_symbols(self):
        self.debug_symbols.clear()

    # -------------------------------------------------------------------------
    # Public Asynchronous Request API (Called from UI Main Thread)
    # -------------------------------------------------------------------------

    def request_connect(self, port, callback=None):
        self.port = port
        self._notify_comm(f"Connecting to {port}...", COMM_STATE_CONNECTING)
        self.cmd_queue.put((CMD_ACTION_CONNECT, (port, self.baud), callback))

    def request_disconnect(self, callback=None):
        self._notify_comm("Disconnecting...", COMM_STATE_BUSY)
        self.cmd_queue.put((CMD_ACTION_DISCONNECT, (), callback))

    def request_ping(self, callback=None):
        self._notify_comm("Sending Ping...", COMM_STATE_BUSY)
        self.cmd_queue.put((CMD_ACTION_PING, (), callback))

    def request_step(self, visible_ranges=None, callback=None):
        if visible_ranges:
            self.last_visible_ranges = visible_ranges
        port_name = self.port or "Target"
        self._notify_comm(f"⚡ {port_name}: Stepping...", COMM_STATE_BUSY)
        self.cmd_queue.put((CMD_ACTION_STEP, (visible_ranges,), callback))

    def request_step_over(self, visible_ranges=None, callback=None):
        if visible_ranges:
            self.last_visible_ranges = visible_ranges
        port_name = self.port or "Target"
        self._notify_comm(f"⚡ {port_name}: Stepping over...", COMM_STATE_BUSY)
        self.cmd_queue.put((CMD_ACTION_STEP_OVER, (visible_ranges,), callback))

    def request_resume(self, callback=None):
        port_name = self.port or "Target"
        self._notify_comm(f"⚡ {port_name}: Resuming...", COMM_STATE_BUSY)
        self.cmd_queue.put((CMD_ACTION_RESUME, (), callback))

    def request_halt(self, visible_ranges=None, callback=None):
        if visible_ranges:
            self.last_visible_ranges = visible_ranges
        port_name = self.port or "Target"
        self._notify_comm(f"⚡ {port_name}: Halting...", COMM_STATE_BUSY)
        self.cmd_queue.put((CMD_ACTION_HALT, (visible_ranges,), callback))

    def request_reset(self, visible_ranges=None, callback=None):
        if visible_ranges:
            self.last_visible_ranges = visible_ranges
        port_name = self.port or "Target"
        self._notify_comm(f"⚡ {port_name}: Resetting...", COMM_STATE_BUSY)
        self.cmd_queue.put((CMD_ACTION_RESET, (visible_ranges,), callback))

    def request_set_pc(self, addr, visible_ranges=None, callback=None):
        if visible_ranges:
            self.last_visible_ranges = visible_ranges
        addr &= ADDR_ALIGN_MASK
        port_name = self.port or "Target"
        self._notify_comm(f"⚡ {port_name}: Setting PC to 0x{addr:08X}...", COMM_STATE_BUSY)
        self.cmd_queue.put((CMD_ACTION_SET_PC, (addr, visible_ranges), callback))

    def compile_source_local(self, source_text: str, source_filename: Optional[str] = None):
        """Compiles C (via built-in RV32CC or optional GCC) or assembles RV32I ASM locally.
        Returns `(code_bytes, origin, entry_pc, elf_bytes_or_None)`.
        """
        if is_c_source(source_text, filename=source_filename):
            res = compile_c_source_ex(
                source_text,
                source_filename=source_filename,
                compiler_mode=self.c_compiler_mode,
            )
            code_bytes = res["bin_bytes"]
            origin = res["load_addr"]
            entry_pc = res["entry_pc"]
            elf_bytes = res["elf_bytes"]
            self.last_compiler_used = res.get("compiler_used", "")
            self.start_addr = origin
            self.addr_to_line = {}
            self.line_to_addr = {}
            self.label_to_addr = {}
            src_dirs = [os.path.dirname(os.path.abspath(source_filename))] if source_filename else []
            if elf_bytes:
                self.debug_symbols.load_from_bytes(elf_bytes, source_filename or "editor.elf", source_dirs=src_dirs)
                self.label_to_addr = dict(self.debug_symbols.symbols_by_name)
            else:
                src_label = source_filename or "user_prog.c"
                self.debug_symbols.load_from_maps(
                    symbols=res.get("symbols", {}),
                    lines=res.get("source_lines", {}),
                    source_path=src_label,
                    format_name="RV32CC",
                    source_dirs=src_dirs,
                    inline_sources={src_label: source_text, "user_prog.c": source_text},
                )
                self.label_to_addr = dict(self.debug_symbols.symbols_by_name)
                for pc_addr, (_sf, ln) in (res.get("source_lines") or {}).items():
                    self.addr_to_line[pc_addr] = ln
                    if ln not in self.line_to_addr:
                        self.line_to_addr[ln] = pc_addr
            return code_bytes, origin, entry_pc, elf_bytes

        self.last_compiler_used = "asm"
        code_bytes, origin = self.assembler.assemble(source_text, default_origin=RAM_BASE)
        self.start_addr = origin
        self.addr_to_line = dict(self.assembler.addr_to_line)
        self.line_to_addr = dict(self.assembler.line_to_addr)
        self.label_to_addr = dict(self.assembler.label_to_addr)
        return code_bytes, origin, origin, None

    def request_compile(self, source_text, source_filename=None, visible_ranges=None, callback=None):
        code_bytes, origin, entry_pc, elf_bytes = self.compile_source_local(source_text, source_filename)
        self.memory.write_bytes(origin, code_bytes)
        self.original_memory.write_bytes(origin, code_bytes)
        self.is_dirty = False
        if visible_ranges:
            self.last_visible_ranges = visible_ranges

        port_name = self.port or "Target"
        self._notify_comm(f"⚡ {port_name}: Uploading {len(code_bytes)} bytes...", COMM_STATE_BUSY)
        self.cmd_queue.put(
            (CMD_ACTION_COMPILE_UPLOAD, (origin, entry_pc, code_bytes, visible_ranges), callback)
        )

    def request_load_program(
        self,
        file_path: Optional[str],
        load_addr: int = RAM_BASE,
        entry_pc: Optional[int] = None,
        symbol_path: str = "",
        attach_rom: bool = False,
        visible_ranges=None,
        callback=None,
    ):
        if visible_ranges:
            self.last_visible_ranges = visible_ranges
        label = "Monitor ROM" if attach_rom else os.path.basename(file_path or "program")
        port_name = self.port or "Target"
        self._notify_comm(f"⚡ {port_name}: Loading {label}...", COMM_STATE_BUSY)
        self.cmd_queue.put(
            (
                CMD_ACTION_LOAD_PROGRAM,
                (file_path, load_addr & WORD32_MASK, entry_pc, symbol_path, bool(attach_rom), visible_ranges),
                callback,
            )
        )

    def request_unload_program(self, visible_ranges=None, callback=None):
        if visible_ranges:
            self.last_visible_ranges = visible_ranges
        port_name = self.port or "Target"
        self._notify_comm(f"⚡ {port_name}: Returning to Monitor ROM...", COMM_STATE_BUSY)
        self.cmd_queue.put((CMD_ACTION_UNLOAD_PROGRAM, (visible_ranges,), callback))

    def request_sync_memory(self, ranges, callback=None):
        port_name = self.port or "Target"
        self._notify_comm(f"⚡ {port_name}: Syncing memory...", COMM_STATE_BUSY)
        self.cmd_queue.put((CMD_ACTION_SYNC_MEM, (ranges,), callback))

    def request_peek_memory(self, addr, length, callback=None):
        self.cmd_queue.put((CMD_ACTION_PEEK_MEM, (addr & WORD32_MASK, int(length)), callback))

    def request_console_io(self, tx_bytes: Optional[bytes] = None, callback=None):
        self.cmd_queue.put((CMD_ACTION_CONSOLE_IO, (tx_bytes,), callback))

    def set_memory(self, addr: int, val: int):
        if not self.is_connected or not self.app_loaded or self.loading_app:
            return
        addr &= WORD32_MASK
        val &= BYTE_MASK
        self.memory[addr] = val
        self.last_modified_mem.add(addr)
        self.cmd_queue.put((CMD_ACTION_WRITE_MEM, (addr, val), None))

    def set_mmio_word(self, mmio_addr: int, val: int, callback=None):
        if not self.is_connected or not self.app_loaded or self.loading_app:
            return
        mmio_addr &= ADDR_ALIGN_MASK
        val &= WORD32_MASK
        self.memory.write_bytes(mmio_addr, val.to_bytes(4, "little"))
        if mmio_addr == MMIO_LED_MATRIX:
            self.current_state.led_matrix = val
            self.last_modified_regs.add("led")
        elif mmio_addr == MMIO_RGB_LED:
            self.current_state.rgb_led = val & 0x7
            self.last_modified_regs.add("rgb")
        self.cmd_queue.put((CMD_ACTION_WRITE_MMIO, (mmio_addr, val), callback))

    def set_register(self, reg_name: str, val: int, visible_ranges=None, callback=None):
        if not self.is_connected or not self.app_loaded or self.loading_app:
            return
        r = reg_name.lower()
        st = self.current_state
        v = val & WORD32_MASK

        if r == "pc":
            v &= ADDR_ALIGN_MASK
            st.pc = v
            self.last_modified_regs.add("pc")
            self.cmd_queue.put((CMD_ACTION_SET_PC, (v, visible_ranges), callback))
            return

        reg_id = None
        if r == "fp":
            reg_id = 8
        elif r in ABI_REG_NAMES:
            reg_id = ABI_REG_NAMES.index(r)
        elif r.startswith("x") and r[1:].isdigit():
            idx = int(r[1:])
            if 0 <= idx < 32:
                reg_id = idx

        if reg_id is not None and reg_id > 0:
            st.set_reg(reg_id, v)
            self.last_modified_regs.add(ABI_REG_NAMES[reg_id])
            self.last_modified_regs.add(X_REG_NAMES[reg_id])
            if reg_id == 8:
                self.last_modified_regs.add("fp")
            self.cmd_queue.put((CMD_ACTION_WRITE_REG, (reg_id, v), callback))

    # -------------------------------------------------------------------------
    # Background Worker Thread Loop
    # -------------------------------------------------------------------------

    def _worker_loop(self):
        while self.worker_running:
            try:
                action, args, callback = self.cmd_queue.get(timeout=WORKER_QUEUE_POLL_SEC)
            except queue.Empty:
                if self.running_target and self.transport and self.is_connected:
                    self._check_target_running()
                continue

            if action == CMD_ACTION_EXIT:
                break

            try:
                handler = getattr(self, f"_bg_{action.lower()}", None)
                result = handler(*args) if handler else None
                if callback:
                    self._post_ui(callback, result)
            except Exception as e:
                port_name = self.port or "Target"
                self._notify_comm(f"✕ {port_name}: {e}", COMM_STATE_ERROR)
                if callback:
                    self._post_ui(callback, None)
            finally:
                self.cmd_queue.task_done()

    # -------------------------------------------------------------------------
    # Internal Hardware Task Implementations (Worker Thread Only)
    # -------------------------------------------------------------------------

    def _clear_loaded_app_state(self):
        self.app_loaded = False
        self.loading_app = False
        self.loaded_app_kind = None
        self.loaded_app_path = None
        self.app_entry_pc = ROM_BASE
        self.app_entry_context = None
        self.running_target = False
        self.running = False
        self.breakpoints.clear()
        self.hw_bp_slots.clear()
        self.active_bp_patches.clear()
        self.temp_step_over_bp_addr = None
        self.debug_symbols.clear()

    def _drain_console_tx(self, max_iters: int = 16):
        if not self.transport or not self.is_connected:
            return
        collected = bytearray()
        for _ in range(max_iters):
            res = self.transport.console_io()
            if not res:
                break
            flags, raw = res
            if raw:
                collected.extend(raw)
            if not (flags & 0x10):  # STATUS_FLAG_CONSOLE_TX
                break
        if collected and self.on_console_data_callback:
            self._post_ui(self.on_console_data_callback, bytes(collected))

    def _bg_connect(self, port, baud):
        try:
            if self.transport:
                self.transport.close(detach=True)
            self.transport = RV32Transport(port, baud=baud, timeout=0.8)
            ok, msg = self.transport.ping()
            self.is_connected = ok
            if not ok:
                self._notify_comm(f"✕ {port}: Handshake failed ({msg})", COMM_STATE_ERROR)
                return False, f"Handshake failed ({msg}) — check COM18 and FPGA bitstream (build/soc.bin)"

            self.port = port
            self._clear_loaded_app_state()
            st = self.transport.halt()
            cur_pc = st.get("pc", ROM_BASE) if st else ROM_BASE

            # Auto-attach to Monitor ROM (or running User RAM program) immediately
            if cur_pc < ROM_SIZE:
                self.loaded_app_kind = APP_KIND_ROM
                self.loaded_app_path = "Monitor ROM"
                self.app_entry_pc = ROM_BASE
                self._try_auto_load_monitor_symbols()
            else:
                self.loaded_app_kind = APP_KIND_RAM
                self.loaded_app_path = f"RAM @ 0x{cur_pc:08X}"
                self.app_entry_pc = RAM_BASE
            self.app_loaded = True

            self._bg_refresh_state_and_mem(self.last_visible_ranges)
            self._notify_comm(f"● {port}: Connected ({self.loaded_app_path})", COMM_STATE_READY)
            return True, f"Connected ({port})"
        except Exception as e:
            self.is_connected = False
            self._notify_comm(f"✕ {port}: {e}", COMM_STATE_ERROR)
            return False, str(e)

    def _try_auto_load_monitor_symbols(self):
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
        mon_elf = os.path.join(root, "build", "monitor.elf")
        if os.path.isfile(mon_elf):
            self.debug_symbols.load_from_file(mon_elf, source_dirs=[os.path.join(root, "fw")])

    def _bg_disconnect(self):
        self.running_target = False
        self.running = False
        if self.transport and self.is_connected:
            try:
                self.transport.halt()
                self._remove_breakpoints()
            except Exception:
                pass
            try:
                self.transport.close(detach=True)
            except Exception:
                pass
            self.transport = None
        self._clear_loaded_app_state()
        self.is_connected = False
        self._notify_comm("○ Disconnected", COMM_STATE_DISCONNECTED)
        return True

    def _bg_ping(self):
        if not self.transport or not self.is_connected:
            return False, "Hardware target not connected."
        ok, msg = self.transport.ping()
        port_name = self.port or "Target"
        self._notify_comm(f"● {port_name}: Ready", COMM_STATE_READY)
        return ok, msg

    def _install_breakpoints(self, extra_bp_addr=None, exclude_bp_addr=None, step_if_at_sw_bp=True):
        """Programs up to 4 HW breakpoint slots and patches any overflow User RAM breakpoints with EBREAK."""
        if not self.transport or not self.is_connected:
            return False
        self._remove_breakpoints()

        all_bps = sorted(b & ADDR_ALIGN_MASK for b in self.breakpoints)
        if extra_bp_addr is not None:
            e = extra_bp_addr & ADDR_ALIGN_MASK
            if e not in all_bps:
                all_bps.insert(0, e)  # Prioritize temp Step-Over BP into a HW slot
        if exclude_bp_addr is not None:
            ex = exclude_bp_addr & ADDR_ALIGN_MASK
            all_bps = [b for b in all_bps if b != ex]

        if not all_bps:
            return False

        # Prioritize non-User-RAM (ROM) breakpoints for HW slots first
        rom_bps = [b for b in all_bps if not (RAM_BASE <= b < RAM_BASE + USER_RAM_SIZE)]
        ram_bps = [b for b in all_bps if (RAM_BASE <= b < RAM_BASE + USER_RAM_SIZE)]
        ordered = rom_bps + ram_bps

        hw_list = ordered[:HW_BP_SLOTS]
        sw_list = [b for b in ordered[HW_BP_SLOTS:] if RAM_BASE <= b < RAM_BASE + USER_RAM_SIZE]

        if step_if_at_sw_bp and self.current_state and (self.current_state.pc & ADDR_ALIGN_MASK) in sw_list:
            self.transport.step()

        for slot, addr in enumerate(hw_list):
            if self.transport.set_hw_bp(slot, addr, enable=True):
                self.hw_bp_slots[slot] = addr

        for addr in sw_list:
            orig = self.transport.read_mem_block(addr, 4)
            if orig and len(orig) == 4:
                self.active_bp_patches[addr] = bytes(orig)
                self.memory.write_bytes(addr, bytes(orig))
                self.transport.write_mem_block(addr, EBREAK_WORD.to_bytes(4, "little"))

        return bool(self.hw_bp_slots or self.active_bp_patches)

    def _remove_breakpoints(self):
        if not self.transport or not self.is_connected:
            self.hw_bp_slots.clear()
            self.active_bp_patches.clear()
            self.temp_step_over_bp_addr = None
            return

        for slot in range(HW_BP_SLOTS):
            if slot in self.hw_bp_slots:
                self.transport.set_hw_bp(slot, 0, enable=False)
        self.hw_bp_slots.clear()

        for addr, orig in list(self.active_bp_patches.items()):
            self.transport.write_mem_block(addr, orig)
            self.memory.write_bytes(addr, orig)
        self.active_bp_patches.clear()
        self.temp_step_over_bp_addr = None

    def _bg_step(self, visible_ranges=None):
        if not self.transport or not self.is_connected or not self.app_loaded or self.loading_app:
            return self.current_state
        self.last_modified_mem.clear()
        st = self.transport.step()
        new_state = self._bg_refresh_state_and_mem(visible_ranges, status_override=st)
        if st and st.get("console_tx_avail"):
            self._drain_console_tx()
        port_name = self.port or "Target"
        if new_state.pc == EXIT_TRAMPOLINE_ADDR:
            self._notify_comm(
                f"● {port_name}: Program returned a0=0x{new_state.a0:08X}", COMM_STATE_READY
            )
        elif st and st.get("ebreak_hit"):
            self._notify_comm(f"● {port_name}: Hit EBREAK at 0x{new_state.pc:08X}", COMM_STATE_READY)
        else:
            self._notify_comm(f"● {port_name}: Ready", COMM_STATE_READY)
        return new_state

    def _bg_step_over(self, visible_ranges=None):
        if not self.transport or not self.is_connected or not self.app_loaded or self.loading_app:
            return self.current_state
        self.last_modified_mem.clear()

        pc = self.current_state.pc & ADDR_ALIGN_MASK
        word = self.transport.read_mem_word(pc)
        if word is None or not is_call_instruction(word):
            return self._bg_step(visible_ranges)

        next_pc = (pc + 4) & WORD32_MASK
        self.transport.halt()
        armed = self._install_breakpoints(extra_bp_addr=next_pc, exclude_bp_addr=pc, step_if_at_sw_bp=False)
        if not armed:
            return self._bg_step(visible_ranges)

        self.temp_step_over_bp_addr = next_pc
        self.transport.resume()
        self.running_target = True
        self.running = True

        deadline = time.time() + STEP_OVER_FAST_POLL_SEC
        while self.running_target and time.time() < deadline:
            self._check_target_running(invoke_callback=False, sleep_on_running=False)
            if not self.running_target:
                return self.current_state
            time.sleep(STEP_OVER_FAST_POLL_INTERVAL_SEC)

        if self.running_target:
            port_name = self.port or "Target"
            self._notify_comm(f"⚡ {port_name}: Stepping over call at 0x{pc:08X}...", COMM_STATE_BUSY)
        return self.current_state

    def _bg_resume(self):
        if not self.transport or not self.is_connected or not self.app_loaded or self.loading_app:
            return None
        self.transport.halt()
        self._install_breakpoints()
        self.transport.resume()
        self.running_target = True
        self.running = True
        port_name = self.port or "Target"
        label = self.loaded_app_path or "Target"
        self._notify_comm(f"⚡ {port_name}: Running {label}", COMM_STATE_BUSY)
        return True

    def _bg_halt(self, visible_ranges=None):
        if not self.transport or not self.is_connected or not self.app_loaded or self.loading_app:
            return self.current_state
        self.running_target = False
        self.running = False
        st = self.transport.halt()
        self._remove_breakpoints()
        new_state = self._bg_refresh_state_and_mem(visible_ranges, status_override=st)
        self._drain_console_tx()
        port_name = self.port or "Target"
        self._notify_comm(f"● {port_name}: Ready", COMM_STATE_READY)
        return new_state

    def _bg_reset(self, visible_ranges=None):
        if not self.transport or not self.is_connected or not self.app_loaded or self.loading_app:
            return self.current_state
        self.running_target = False
        self.running = False
        self.last_modified_regs.clear()
        self.last_modified_mem.clear()
        self.transport.halt()
        self._remove_breakpoints()

        target_pc = self.app_entry_pc if self.loaded_app_kind != APP_KIND_ROM else ROM_BASE
        self.transport.reset_cpu(target_pc, halt=True)
        if self.loaded_app_kind != APP_KIND_ROM:
            self._setup_ram_entry_regs(target_pc)

        st = self._bg_refresh_state_and_mem(visible_ranges)
        port_name = self.port or "Target"
        self._notify_comm(f"● {port_name}: Reset to 0x{target_pc:08X}", COMM_STATE_READY)
        return st

    def _bg_set_pc(self, addr, visible_ranges=None):
        if not self.transport or not self.is_connected or not self.app_loaded or self.loading_app:
            return self.current_state
        self.transport.halt()
        self.transport.set_pc(addr & ADDR_ALIGN_MASK)
        st = self._bg_refresh_state_and_mem(visible_ranges)
        port_name = self.port or "Target"
        self._notify_comm(f"● {port_name}: PC set to 0x{addr & ADDR_ALIGN_MASK:08X}", COMM_STATE_READY)
        return st

    def _setup_ram_entry_regs(self, entry_pc: int):
        """Installs EBREAK exit trampoline at 0x2BFC and sets sp=0x2BF8, ra=0x2BFC, pc=entry_pc."""
        self.transport.write_mem_word(EXIT_TRAMPOLINE_ADDR, EBREAK_WORD)
        self.memory.write_bytes(EXIT_TRAMPOLINE_ADDR, EBREAK_WORD.to_bytes(4, "little"))
        self.transport.write_reg(1, EXIT_TRAMPOLINE_ADDR)  # ra
        self.transport.write_reg(2, DEFAULT_USER_SP)       # sp
        self.transport.set_pc(entry_pc & ADDR_ALIGN_MASK)

    def _bg_compile_upload(self, origin, entry_pc, code_bytes, visible_ranges=None):
        if not self.transport or not self.is_connected:
            return True
        self.running_target = False
        self.running = False
        self.transport.halt()
        self._remove_breakpoints()

        written = self.transport.write_mem_block(origin, code_bytes)
        if written != len(code_bytes):
            raise RuntimeError(f"Upload incomplete ({written}/{len(code_bytes)} bytes)")

        self._setup_ram_entry_regs(entry_pc)
        self.memory.write_bytes(origin, code_bytes)
        self.original_memory.write_bytes(origin, code_bytes)

        self.app_loaded = True
        self.loading_app = False
        self.loaded_app_kind = APP_KIND_EDITOR
        self.loaded_app_path = EDITOR_APP_DISPLAY_NAME
        self.app_entry_pc = entry_pc & ADDR_ALIGN_MASK

        ranges = list(visible_ranges or self.last_visible_ranges)
        ranges.append((origin, max(64, (len(code_bytes) + 15) & ~15)))
        self._bg_refresh_state_and_mem(ranges)
        port_name = self.port or "Target"
        self._notify_comm(f"● {port_name}: Uploaded {len(code_bytes)} B @ 0x{entry_pc:08X}", COMM_STATE_READY)
        return True

    def _bg_load_program(self, file_path, load_addr, entry_pc, symbol_path, attach_rom, visible_ranges=None):
        if not self.transport or not self.is_connected:
            return False, "Target not connected."

        self.running_target = False
        self.running = False
        self.transport.halt()
        self._remove_breakpoints()
        self.breakpoints.clear()
        self.debug_symbols.clear()

        if attach_rom:
            self.transport.reset_cpu(ROM_BASE, halt=True)
            self.app_loaded = True
            self.loaded_app_kind = APP_KIND_ROM
            self.loaded_app_path = "Monitor ROM"
            self.app_entry_pc = ROM_BASE
            if symbol_path:
                self.debug_symbols.load_from_file(symbol_path)
            else:
                self._try_auto_load_monitor_symbols()
            self._bg_refresh_state_and_mem(visible_ranges)
            port_name = self.port or "Target"
            self._notify_comm(f"● {port_name}: Attached to Monitor ROM", COMM_STATE_READY)
            return True, {"pc": ROM_BASE, "path": "Monitor ROM"}

        if not file_path or not os.path.isfile(file_path):
            return False, f"File not found: '{file_path}'"

        with open(file_path, "rb") as f:
            raw = f.read()

        ext = os.path.splitext(file_path)[1].lower()
        segments = []
        resolved_entry = entry_pc

        if raw[:4] == b"\x7fELF" or ext == ".elf":
            elf_entry, segments = parse_elf_image(raw)
            if resolved_entry is None:
                resolved_entry = elf_entry
        elif ext in (".ihex", ".hex"):
            segments, hex_entry = parse_ihex(raw.decode("utf-8", errors="replace"))
            if resolved_entry is None:
                resolved_entry = hex_entry if hex_entry is not None else (segments[0][0] if segments else load_addr)
        else:
            segments = [(load_addr, raw)]
            if resolved_entry is None:
                resolved_entry = load_addr

        if not segments:
            return False, "No loadable segments found in file."

        for seg_addr, seg_data in segments:
            if seg_addr < ROM_SIZE:
                return False, f"Cannot load segment into read-only ROM (0x{seg_addr:08X})."
            written = self.transport.write_mem_block(seg_addr, seg_data)
            if written != len(seg_data):
                return False, f"Write failed at 0x{seg_addr:08X} ({written}/{len(seg_data)} bytes)."
            self.memory.write_bytes(seg_addr, seg_data)
            self.original_memory.write_bytes(seg_addr, seg_data)

        resolved_entry = (resolved_entry if resolved_entry is not None else RAM_BASE) & ADDR_ALIGN_MASK
        self._setup_ram_entry_regs(resolved_entry)

        if symbol_path:
            self.debug_symbols.load_from_file(symbol_path)
        elif raw[:4] == b"\x7fELF" or ext == ".elf":
            self.debug_symbols.load_from_file(file_path)
        else:
            self.debug_symbols.auto_discover(file_path, [os.path.dirname(os.path.abspath(file_path))])

        self.app_loaded = True
        self.loaded_app_kind = APP_KIND_RAM
        self.loaded_app_path = os.path.basename(file_path)
        self.app_entry_pc = resolved_entry

        ranges = list(visible_ranges or self.last_visible_ranges)
        ranges.append((resolved_entry, CODE_SYNC_WINDOW_BYTES))
        self._bg_refresh_state_and_mem(ranges)

        port_name = self.port or "Target"
        self._notify_comm(f"● {port_name}: Loaded {self.loaded_app_path} @ 0x{resolved_entry:08X}", COMM_STATE_READY)
        return True, {"pc": resolved_entry, "path": file_path}

    def _bg_unload_program(self, visible_ranges=None):
        if not self.transport or not self.is_connected:
            return False, "Not connected."
        return self._bg_load_program(None, ROM_BASE, ROM_BASE, "", True, visible_ranges=visible_ranges)

    def _bg_sync_mem(self, ranges):
        if not self.transport or not self.is_connected or self.running_target:
            return
        self.last_modified_mem.clear()
        self._sync_ranges(ranges)
        port_name = self.port or "Target"
        self._notify_comm(f"● {port_name}: Ready", COMM_STATE_READY)

    def _bg_peek_memory(self, addr, length):
        if not self.transport or not self.is_connected or self.running_target:
            return None
        blk = self.transport.read_mem_block(addr, length)
        if blk is not None:
            self.memory.write_bytes(addr, blk)
        return bytes(blk) if blk is not None else None

    def _bg_write_mem(self, addr, val):
        if self.transport and self.is_connected and not self.running_target:
            self.transport.write_mem(addr, val)

    def _bg_write_mmio(self, addr, val):
        if self.transport and self.is_connected and not self.running_target:
            self.transport.write_mem_word(addr, val)
            self._refresh_mmio_snapshot()

    def _bg_write_reg(self, reg_id, val):
        if self.transport and self.is_connected and not self.running_target:
            self.transport.write_reg(reg_id, val)

    def _bg_console_io(self, tx_bytes):
        if not self.transport or not self.is_connected:
            return None
        collected = bytearray()
        if tx_bytes:
            for b in tx_bytes:
                res = self.transport.console_io(tx_byte=b)
                if res:
                    _flags, raw = res
                    if raw:
                        collected.extend(raw)
        else:
            res = self.transport.console_io()
            if res:
                flags, raw = res
                if raw:
                    collected.extend(raw)
                if flags & 0x10:
                    for _ in range(15):
                        r2 = self.transport.console_io()
                        if not r2:
                            break
                        f2, raw2 = r2
                        if raw2:
                            collected.extend(raw2)
                        if not (f2 & 0x10):
                            break
        if collected and self.on_console_data_callback:
            self._post_ui(self.on_console_data_callback, bytes(collected))
        return bytes(collected)

    def _sync_ranges(self, ranges):
        if not ranges:
            return
        for start_addr, byte_count in ranges:
            if byte_count <= 0:
                continue
            start_addr &= WORD32_MASK
            blk = self.transport.read_mem_block(start_addr, byte_count)
            if blk is None:
                continue
            for i, b in enumerate(blk):
                a = (start_addr + i) & WORD32_MASK
                if self.memory[a] != b:
                    self.last_modified_mem.add(a)
                self.memory[a] = b

    def _refresh_mmio_snapshot(self):
        blk = self.transport.read_mem_block(MMIO_BASE, 0x2C)
        if blk and len(blk) >= 0x2C:
            self.memory.write_bytes(MMIO_BASE, blk)
            return {
                "led_matrix": int.from_bytes(blk[0x10:0x14], "little"),
                "buttons": int.from_bytes(blk[0x14:0x18], "little") & 0xF,
                "speaker": int.from_bytes(blk[0x18:0x1C], "little") & 0xFFFF,
                "rgb_led": int.from_bytes(blk[0x1C:0x20], "little") & 0x7,
                "timer_us": int.from_bytes(blk[0x20:0x24], "little"),
                "timer_cycles": int.from_bytes(blk[0x24:0x28], "little"),
            }
        return {}

    def _bg_refresh_state_and_mem(self, visible_ranges=None, status_override=None):
        st = status_override or self.transport.get_status()
        regs = self.transport.read_all_regs()
        mmio = self._refresh_mmio_snapshot()

        if st and regs:
            new_state = RV32ICPUState(regs, st, mmio)
            if self.prev_state:
                self.last_modified_regs = new_state.diff(self.prev_state)
            else:
                self.last_modified_regs = set()
            self.prev_state = self.current_state
            self.current_state = new_state

        ranges = list(visible_ranges if visible_ranges is not None else self.last_visible_ranges)
        if self.current_state:
            ranges.append((self.current_state.pc, CODE_SYNC_WINDOW_BYTES))
            sp_base = max(RAM_BASE, (self.current_state.sp & ADDR_ALIGN_MASK) - 16)
            ranges.append((sp_base, STACK_SYNC_WINDOW_BYTES))
        self._sync_ranges(ranges)
        return self.current_state

    def _check_target_running(self, invoke_callback=True, sleep_on_running=True):
        st = self.transport.get_status()
        if not st:
            return
        if st.get("console_tx_avail"):
            self._drain_console_tx()

        if st.get("halted"):
            self.running_target = False
            self.running = False
            self.transport.halt()
            was_step_over = self.temp_step_over_bp_addr is not None
            self._remove_breakpoints()
            new_state = self._bg_refresh_state_and_mem(self.last_visible_ranges, status_override=st)
            self._drain_console_tx()

            port_name = self.port or "Target"
            if new_state.pc == EXIT_TRAMPOLINE_ADDR:
                self._notify_comm(
                    f"● {port_name}: Program returned a0=0x{new_state.a0:08X}", COMM_STATE_READY
                )
            elif st.get("bp_hit") and not was_step_over:
                self._notify_comm(f"● {port_name}: Breakpoint hit at 0x{new_state.pc:08X}", COMM_STATE_READY)
            elif st.get("ebreak_hit"):
                self._notify_comm(f"● {port_name}: EBREAK hit at 0x{new_state.pc:08X}", COMM_STATE_READY)
            else:
                self._notify_comm(f"● {port_name}: Halted at 0x{new_state.pc:08X}", COMM_STATE_READY)

            if invoke_callback and self.on_target_halt_callback:
                self._post_ui(self.on_target_halt_callback)
        elif sleep_on_running:
            time.sleep(TARGET_RUN_POLL_SEC)
