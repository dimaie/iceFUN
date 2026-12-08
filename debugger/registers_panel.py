"""
registers_panel.py - RV32I CPU State & SoC Status Panel matching PCEmu styling.
Displays all 32 general-purpose registers (toggleable between ABI names and x0..x31),
PC, current instruction word, HLT state, and live iceFUN SoC MMIO telemetry (LED, RGB, BTN, Cycles)
with inline editing and green delta change highlighting.
"""

import tkinter as tk

from .constants import (
    ABI_REG_NAMES,
    COLOR_DARK_MUTED,
    COLOR_DISABLED_BG,
    COLOR_FLAG_LABEL_BG,
    COLOR_HIGHLIGHT_MOD,
    COLOR_REG_LABEL_BG,
    FONT_MONO_CODE,
    FONT_MONO_CODE_BOLD,
    FONT_UI_SMALL,
    FONT_UI_TITLE,
    MMIO_LED_MATRIX,
    MMIO_RGB_LED,
    WORD32_MASK,
    X_REG_NAMES,
)


class RegistersPanel(tk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.use_abi_names = True

        self.reg_vars = {}
        self.reg_entries = {}
        self.reg_labels = {}
        self.ctrl_vars = {}
        self.ctrl_entries = {}
        self.last_highlighted_entries = []

        hdr = tk.Frame(self)
        hdr.pack(fill=tk.X, anchor="w")
        tk.Label(hdr, text="CPU State (RV32I @ 12 MHz)", font=FONT_UI_TITLE).pack(side=tk.LEFT)
        self.abi_toggle_btn = tk.Button(
            hdr, text="Names: ABI (ra, sp, a0)", font=FONT_UI_SMALL, padx=6, pady=0, command=self.toggle_reg_names
        )
        self.abi_toggle_btn.pack(side=tk.RIGHT)

        cpu_table = tk.Frame(self)
        cpu_table.pack(anchor="w", pady=4)

        # 4 rows x 8 registers = 32 RV32I registers
        for row_idx in range(4):
            for col_idx in range(8):
                reg_idx = row_idx * 8 + col_idx
                lbl = tk.Label(
                    cpu_table,
                    text=f"{ABI_REG_NAMES[reg_idx]}:",
                    bg=COLOR_REG_LABEL_BG,
                    width=5,
                    anchor="e",
                    font=FONT_MONO_CODE_BOLD,
                    relief="ridge",
                )
                lbl.grid(row=row_idx, column=col_idx * 2, padx=1, pady=1)
                self.reg_labels[reg_idx] = lbl

                var = tk.StringVar(value="00000000")
                self.reg_vars[reg_idx] = var
                entry = tk.Entry(cpu_table, textvariable=var, width=9, font=FONT_MONO_CODE)
                self.reg_entries[reg_idx] = entry
                entry.grid(row=row_idx, column=col_idx * 2 + 1, padx=1, pady=1)
                entry.bind("<Return>", lambda e, idx=reg_idx: self.on_reg_edit(idx))
                entry.bind("<FocusOut>", lambda e, idx=reg_idx: self.on_reg_edit(idx))

        # Control & SoC MMIO Strip
        tk.Label(self, text="Control & SoC MMIO", font=FONT_UI_TITLE).pack(anchor="w", pady=(6, 0))
        ctrl_table = tk.Frame(self)
        ctrl_table.pack(anchor="w", pady=3)

        ctrl_items = [
            ("pc", 9, True),
            ("instr", 9, False),
            ("hlt", 2, False),
            ("led", 9, True),
            ("rgb", 2, True),
            ("btn", 4, False),
            ("cycles", 11, False),
        ]
        for idx, (key, width, editable) in enumerate(ctrl_items):
            tk.Label(
                ctrl_table,
                text=f"{key}:",
                bg=COLOR_FLAG_LABEL_BG,
                width=len(key) + 2,
                anchor="e",
                font=FONT_MONO_CODE_BOLD,
                relief="ridge",
            ).grid(row=0, column=idx * 2, padx=1, pady=1)
            var = tk.StringVar(value="")
            self.ctrl_vars[key] = var
            entry = tk.Entry(ctrl_table, textvariable=var, width=width, font=FONT_MONO_CODE)
            self.ctrl_entries[key] = entry
            entry.grid(row=0, column=idx * 2 + 1, padx=1, pady=1)
            if editable:
                entry.bind("<Return>", lambda e, k=key: self.on_ctrl_edit(k))
                entry.bind("<FocusOut>", lambda e, k=key: self.on_ctrl_edit(k))

    def toggle_reg_names(self):
        self.use_abi_names = not self.use_abi_names
        for idx, lbl in self.reg_labels.items():
            name = ABI_REG_NAMES[idx] if self.use_abi_names else X_REG_NAMES[idx]
            lbl.config(text=f"{name}:")
        self.abi_toggle_btn.config(
            text="Names: ABI (ra, sp, a0)" if self.use_abi_names else "Names: x0..x31"
        )
        if hasattr(self.app, "debugger"):
            self.app.debugger.disassembler.use_abi = self.use_abi_names
        self.app.update_ui()

    def set_interactive_state(self, can_edit):
        target_state = tk.NORMAL if can_edit else tk.DISABLED
        for idx, entry in self.reg_entries.items():
            if idx == 0:
                entry.config(state="readonly", readonlybackground="white")
            else:
                entry.config(state=target_state, disabledbackground=COLOR_DISABLED_BG, disabledforeground=COLOR_DARK_MUTED)
        for key, entry in self.ctrl_entries.items():
            if key in ("instr", "hlt", "btn", "cycles"):
                entry.config(state="readonly", readonlybackground="white")
            else:
                entry.config(state=target_state, disabledbackground=COLOR_DISABLED_BG, disabledforeground=COLOR_DARK_MUTED)

    def _can_edit_now(self) -> bool:
        dbg = self.app.debugger
        return bool(
            dbg.is_connected
            and getattr(dbg, "app_loaded", False)
            and not getattr(dbg, "loading_app", False)
            and not dbg.running_target
            and not self.app.animating
        )

    def on_reg_edit(self, reg_idx: int):
        if reg_idx == 0 or not self._can_edit_now():
            return
        try:
            raw_val = int(self.reg_vars[reg_idx].get().strip(), 16) & WORD32_MASK
            state = self.app.debugger.get_state()
            if state.get_reg(reg_idx) != raw_val:
                self.app.debugger.set_register(X_REG_NAMES[reg_idx], raw_val)
                self.app.update_ui()
            else:
                self.reg_vars[reg_idx].set(f"{raw_val:08X}")
        except (ValueError, AttributeError):
            pass

    def on_ctrl_edit(self, key: str):
        if not self._can_edit_now():
            return
        try:
            raw_val = int(self.ctrl_vars[key].get().strip(), 16) & WORD32_MASK
            state = self.app.debugger.get_state()
            if key == "pc":
                aligned = raw_val & 0xFFFFFFFC
                if state.pc != aligned:
                    self.app.debugger.request_set_pc(
                        aligned, visible_ranges=self.app.get_visible_memory_ranges(), callback=lambda _r: self.app.update_ui()
                    )
                else:
                    self.ctrl_vars["pc"].set(f"{state.pc:08X}")
            elif key == "led":
                if state.led_matrix != raw_val:
                    self.app.debugger.set_mmio_word(MMIO_LED_MATRIX, raw_val, callback=lambda _r: self.app.update_ui())
            elif key == "rgb":
                rgb = raw_val & 0x7
                if state.rgb_led != rgb:
                    self.app.debugger.set_mmio_word(MMIO_RGB_LED, rgb, callback=lambda _r: self.app.update_ui())
        except (ValueError, AttributeError):
            pass

    def update_display(self, state, modified_regs):
        for entry in self.last_highlighted_entries:
            try:
                entry.config(bg="white")
            except Exception:
                pass
        self.last_highlighted_entries.clear()

        mod_low = {r.lower() for r in modified_regs}
        for idx in range(32):
            self.reg_vars[idx].set(f"{state.get_reg(idx):08X}")
            if ABI_REG_NAMES[idx] in mod_low or X_REG_NAMES[idx] in mod_low:
                entry = self.reg_entries[idx]
                entry.config(bg=COLOR_HIGHLIGHT_MOD)
                self.last_highlighted_entries.append(entry)

        self.ctrl_vars["pc"].set(f"{state.pc:08X}")
        self.ctrl_vars["instr"].set(f"{state.instr:08X}")
        self.ctrl_vars["hlt"].set("1" if state.halted else "0")
        self.ctrl_vars["led"].set(f"{state.led_matrix:08X}")
        self.ctrl_vars["rgb"].set(f"{state.rgb_led:01X}")
        self.ctrl_vars["btn"].set(f"{state.buttons:04b}")
        self.ctrl_vars["cycles"].set(f"{state.timer_cycles}")

        for key in ("pc", "led", "rgb", "btn", "cycles"):
            if key in mod_low:
                entry = self.ctrl_entries[key]
                entry.config(bg=COLOR_HIGHLIGHT_MOD)
                self.last_highlighted_entries.append(entry)

    def clear_modified_highlights(self):
        for entry in self.last_highlighted_entries:
            try:
                entry.config(bg="white")
            except Exception:
                pass
        self.last_highlighted_entries.clear()
