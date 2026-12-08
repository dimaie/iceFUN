"""
cpu_state.py - RV32I CPU state, 32 general registers, PC, and SoC peripheral snapshot.
"""

from .constants import (
    ABI_REG_NAMES,
    NOP_WORD,
    WORD32_MASK,
    X_REG_NAMES,
)


class RV32ICPUState:
    """Encapsulates all 32 RV32I registers, PC, current instruction, and status flags."""

    def __init__(self, regs=None, status=None, mmio=None):
        regs = regs or {}
        status = status or {}
        mmio = mmio or {}

        self.regs = [0] * 32
        for idx, (abi, xname) in enumerate(zip(ABI_REG_NAMES, X_REG_NAMES)):
            if idx == 0:
                self.regs[0] = 0
            elif xname in regs:
                self.regs[idx] = regs[xname] & WORD32_MASK
            elif xname.upper() in regs:
                self.regs[idx] = regs[xname.upper()] & WORD32_MASK
            elif abi in regs:
                self.regs[idx] = regs[abi] & WORD32_MASK
            elif abi.upper() in regs:
                self.regs[idx] = regs[abi.upper()] & WORD32_MASK
            elif idx in regs:
                self.regs[idx] = regs[idx] & WORD32_MASK

        self.pc = status.get("pc", regs.get("PC", regs.get("pc", 0))) & WORD32_MASK
        self.instr = status.get("instr", regs.get("INSTR", regs.get("instr", NOP_WORD))) & WORD32_MASK

        # Execution status flags
        self.halted = bool(status.get("halted", True))
        self.step_done = bool(status.get("step_done", False))
        self.bp_hit = bool(status.get("bp_hit", False))
        self.ebreak_hit = bool(status.get("ebreak_hit", False))
        self.console_tx_avail = bool(status.get("console_tx_avail", False))
        self.raw_flags = int(status.get("flags", 0)) & 0xFF

        # Optional live iceFUN MMIO snapshot
        self.led_matrix = mmio.get("led_matrix", 0) & WORD32_MASK
        self.buttons = mmio.get("buttons", 0) & 0xF
        self.speaker = mmio.get("speaker", 0) & 0xFFFF
        self.rgb_led = mmio.get("rgb_led", 0) & 0x7
        self.timer_us = mmio.get("timer_us", 0) & WORD32_MASK
        self.timer_cycles = mmio.get("timer_cycles", 0) & WORD32_MASK

    def __getattr__(self, name):
        low = name.lower()
        if low == "fp":
            return self.regs[8]
        if low in ABI_REG_NAMES:
            return self.regs[ABI_REG_NAMES.index(low)]
        if low.startswith("x") and low[1:].isdigit():
            idx = int(low[1:])
            if 0 <= idx < 32:
                return self.regs[idx]
        raise AttributeError(f"{type(self).__name__!r} has no attribute {name!r}")

    def get_reg(self, idx: int) -> int:
        if idx == 32:
            return self.pc
        if idx == 33:
            return self.instr
        if 0 <= idx < 32:
            return 0 if idx == 0 else (self.regs[idx] & WORD32_MASK)
        return 0

    def set_reg(self, idx: int, val: int):
        v = val & WORD32_MASK
        if idx == 32:
            self.pc = v & 0xFFFFFFFC
        elif idx == 33:
            self.instr = v
        elif 1 <= idx < 32:
            self.regs[idx] = v

    def diff(self, old_state):
        """Returns set of register names (both ABI and xN, plus 'pc') that changed."""
        changed = set()
        if not old_state:
            return changed
        for idx in range(1, 32):
            if self.regs[idx] != old_state.regs[idx]:
                changed.add(ABI_REG_NAMES[idx])
                changed.add(X_REG_NAMES[idx])
                if idx == 8:
                    changed.add("fp")
        if self.pc != old_state.pc:
            changed.add("pc")
        if self.led_matrix != old_state.led_matrix:
            changed.add("led")
        if self.rgb_led != old_state.rgb_led:
            changed.add("rgb")
        if self.buttons != old_state.buttons:
            changed.add("btn")
        if self.timer_cycles != old_state.timer_cycles:
            changed.add("cycles")
        return changed
