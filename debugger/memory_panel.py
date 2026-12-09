"""
memory_panel.py - Dual-Flavour 32-Bit Memory Panel & Interactive RV32I Disassembly Debugger.

Supports two flavours per panel:
1. "Simple": 16-column memory cell grid (Hex / Binary / Oct / Char) with in-place byte
   editing, PC highlight (#b3d7ff), and modified cell delta highlighting (#d2f8d2).
2. "Debug" (Disassembly): Live RV32I disassembly view with clickable breakpoint gutter,
   double-click breakpoint toggling, current PC execution line highlighting (#b3d7ff / #ffeb99),
   optional "Follow PC" automatic execution tracking, C/source symbol banner, live hover
   tooltips on load/store memory operands, and right-click context actions.
"""

import tkinter as tk
from tkinter import ttk, font as tkfont

from .constants import (
    ADDR_ALIGN_MASK,
    BYTE_MASK,
    BYTES_PER_HEX_ROW,
    BYTES_PER_RV32I_INSTR,
    COLOR_ADDR_FG,
    COLOR_ASM_FG,
    COLOR_BP_FILL,
    COLOR_BP_OUTLINE,
    COLOR_DARK_MUTED,
    COLOR_DISABLED_BG,
    COLOR_EXEC_ARROW_FILL,
    COLOR_EXEC_ARROW_OUTLINE,
    COLOR_GUTTER_BG,
    COLOR_HIGHLIGHT_BP,
    COLOR_HIGHLIGHT_MOD,
    COLOR_HIGHLIGHT_PC,
    COLOR_HIGHLIGHT_SELF_MOD,
    COLOR_HIGHLIGHT_STACK,
    COLOR_MUTED,
    COLOR_PANEL_HEADER,
    COLOR_ROW_ALT,
    COLOR_SYM_BANNER_BG,
    COLOR_SYM_BANNER_FG,
    COLOR_TOOLTIP_BG,
    COLOR_TOOLTIP_BORDER,
    COLOR_TOOLTIP_FG,
    DEFAULT_DEBUG_PANEL_ROWS,
    DEFAULT_SIMPLE_PANEL_ROWS,
    DEFAULT_STACK_PANEL_ROWS,
    FONT_MONO_SM,
    FONT_MONO_SM_BOLD,
    FONT_UI_SMALL_BOLD,
    INSN_HOVER_TOOLTIP_DELAY_MS,
    MAX_INLINE_SOURCE_CHARS,
    MEM_FORMAT_BIN,
    MEM_FORMAT_CHAR,
    MEM_FORMAT_HEX,
    MEM_FORMAT_OCT,
    MEM_FORMATS,
    MEM_HOVER_TOOLTIP_DELAY_MS,
    MIN_DISASM_SYNC_BYTES,
    PANEL_MODE_DEBUG,
    PANEL_MODE_SIMPLE,
    PANEL_MODES,
    PANEL_SCROLL_SYNC_DEBOUNCE_MS,
    PANEL_WHEEL_SCROLL_LINES,
    PARA_ALIGN_MASK,
    RAM_BASE,
    WORD32_MASK,
)
from .rv32i_disassembler import RV32IDisassembler, format_memory_operand_tooltip
from .rv32i_help import format_instruction_help, get_instruction_help
from .transport import parse_address


class MemoryPanel(tk.Frame):
    _disassembler = RV32IDisassembler(use_abi=True)

    def __init__(
        self,
        parent,
        app,
        initial_start="00002000",
        visible_rows=None,
        initial_mode=PANEL_MODE_SIMPLE,
        follow_pc=True,
        closable=True,
        scrollable=True,
    ):
        super().__init__(parent, relief=tk.RIDGE, borderwidth=2)
        self.app = app
        self.closable = closable
        self.scrollable = bool(scrollable)
        self._fixed_visible_rows = int(visible_rows) if visible_rows is not None else None
        self._sync_after_id = None
        self.v_scrollbar = None

        # Simple mode state
        self.ram_vars = []
        self.ram_entries = []
        self.ram_row_headers = []
        self.pointer_highlighted_entries = []
        self.modified_highlight_entries = []

        # Debug mode state
        self.disasm_rows = []
        self.current_instructions = []
        self._can_edit = False
        self._disasm_font = None
        self._hover_after_id = None
        self._hover_tooltip = None
        self._hover_tooltip_lbl = None
        self._hover_target = None

        # --- Top Control Bar ---
        self.ctrl = tk.Frame(self)
        self.ctrl.pack(fill=tk.X, padx=5, pady=2)

        tk.Label(self.ctrl, text="Mode:", font=FONT_UI_SMALL_BOLD).pack(side=tk.LEFT)
        self.mode_var = ttk.Combobox(self.ctrl, values=PANEL_MODES, state="readonly", width=7)
        self.mode_var.set(initial_mode if initial_mode in PANEL_MODES else PANEL_MODE_SIMPLE)
        self.mode_var.pack(side=tk.LEFT, padx=(2, 6))
        self.mode_var.bind("<<ComboboxSelected>>", self.on_mode_changed)

        self.addr_label = tk.Label(self.ctrl, text="Addr(Hex):")
        self.addr_label.pack(side=tk.LEFT)
        self.start_var = tk.StringVar(value=initial_start)
        self.entry_start = tk.Entry(self.ctrl, textvariable=self.start_var, width=10, font=FONT_MONO_SM)
        self.entry_start.pack(side=tk.LEFT, padx=2)
        self.entry_start.bind("<Return>", self.on_addr_entered)

        self.format_var = ttk.Combobox(self.ctrl, values=MEM_FORMATS, state="readonly", width=7)
        self.format_var.set(MEM_FORMAT_HEX)
        self.format_var.bind("<<ComboboxSelected>>", lambda e: self.app.update_ui())

        self.follow_pc_var = tk.BooleanVar(value=bool(follow_pc))
        self.follow_chk = tk.Checkbutton(
            self.ctrl, text="Follow PC", variable=self.follow_pc_var, command=self.on_follow_toggled
        )
        self.go_pc_btn = tk.Button(self.ctrl, text="Go PC", padx=4, pady=0, command=self.jump_to_pc)

        self.apply_btn = tk.Button(self.ctrl, text="Apply", command=self.on_apply_clicked)
        self.apply_btn.pack(side=tk.LEFT, padx=2)

        if closable:
            tk.Button(self.ctrl, text="X", fg="red", command=self.destroy_panel).pack(side=tk.RIGHT, padx=2)

        self.row_menu = tk.Menu(self, tearoff=0)

        self.sym_banner_var = tk.StringVar(value="")
        self.sym_banner_lbl = tk.Label(
            self,
            textvariable=self.sym_banner_var,
            bg=COLOR_SYM_BANNER_BG,
            fg=COLOR_SYM_BANNER_FG,
            font=FONT_MONO_SM_BOLD,
            anchor="w",
            padx=6,
            pady=1,
        )

        self.body_frame = tk.Frame(self)
        self.body_frame.pack(fill=tk.BOTH, expand=True, padx=5, pady=2)

        self.grid_frame = tk.Frame(self.body_frame)
        self.grid_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        if self.scrollable:
            self.v_scrollbar = ttk.Scrollbar(self.body_frame, orient=tk.VERTICAL, command=self._on_scrollbar)
            self.v_scrollbar.pack(side=tk.RIGHT, fill=tk.Y, padx=(2, 0))
            self._bind_scroll_events(self.body_frame)
            self._bind_scroll_events(self.grid_frame)

        self._update_mode_controls()
        self.rebuild_grid()

    def _get_visible_rows(self) -> int:
        if self._fixed_visible_rows is not None:
            return max(1, self._fixed_visible_rows)
        return DEFAULT_DEBUG_PANEL_ROWS if self.is_debug_mode() else DEFAULT_SIMPLE_PANEL_ROWS

    def _bind_scroll_events(self, widget):
        if not self.scrollable:
            return
        widget.bind("<MouseWheel>", self._on_mouse_wheel)
        widget.bind("<Button-4>", lambda e: self._on_wheel_step(-PANEL_WHEEL_SCROLL_LINES))
        widget.bind("<Button-5>", lambda e: self._on_wheel_step(PANEL_WHEEL_SCROLL_LINES))
        widget.bind("<Prior>", lambda e: self._on_wheel_step(-max(1, self._get_visible_rows() - 1)))
        widget.bind("<Next>", lambda e: self._on_wheel_step(max(1, self._get_visible_rows() - 1)))

    def is_debug_mode(self) -> bool:
        return self.mode_var.get() == PANEL_MODE_DEBUG

    def _update_mode_controls(self):
        self.format_var.pack_forget()
        self.follow_chk.pack_forget()
        self.go_pc_btn.pack_forget()
        if self.is_debug_mode():
            self.follow_chk.pack(side=tk.LEFT, padx=(4, 2), before=self.apply_btn)
            self.go_pc_btn.pack(side=tk.LEFT, padx=2, before=self.apply_btn)
        else:
            self.sym_banner_lbl.pack_forget()
            self.format_var.pack(side=tk.LEFT, padx=5, before=self.apply_btn)

    def on_mode_changed(self, event=None):
        self._update_mode_controls()
        if self.is_debug_mode() and self.follow_pc_var.get():
            state = self.app.debugger.get_state()
            if state:
                self.start_var.set(f"{state.pc:08X}")
        self.rebuild_grid()

    def on_addr_entered(self, event=None):
        if self.is_debug_mode():
            state = self.app.debugger.get_state()
            entered = self.parse_exact_addr()
            if state and entered != state.pc:
                self.follow_pc_var.set(False)
        self.app.sync_panel(self)
        self.app.update_ui()

    def on_apply_clicked(self):
        self.on_addr_entered()

    def on_follow_toggled(self):
        if self.is_debug_mode() and self.follow_pc_var.get():
            self.jump_to_pc()

    def jump_to_pc(self):
        state = self.app.debugger.get_state()
        if state:
            self.start_var.set(f"{state.pc:08X}")
            self.app.sync_panel(self)
            self.app.update_ui()

    def parse_start_addr(self) -> int:
        if self.is_debug_mode():
            return self.parse_exact_addr() & ADDR_ALIGN_MASK
        try:
            return parse_address(self.start_var.get()) & PARA_ALIGN_MASK
        except Exception:
            return 0

    def parse_exact_addr(self) -> int:
        try:
            return parse_address(self.start_var.get()) & ADDR_ALIGN_MASK
        except Exception:
            return 0

    def get_sync_range(self):
        rows = self._get_visible_rows()
        if self.is_debug_mode():
            return (self.parse_exact_addr(), max(MIN_DISASM_SYNC_BYTES, rows * BYTES_PER_RV32I_INSTR))
        return (self.parse_start_addr(), rows * BYTES_PER_HEX_ROW)

    def destroy_panel(self):
        self._hide_mem_tooltip()
        if self._sync_after_id:
            try:
                self.after_cancel(self._sync_after_id)
            except Exception:
                pass
            self._sync_after_id = None
        if self in self.app.memory_panels:
            self.app.memory_panels.remove(self)
        self.destroy()
        self.app.update_ui()

    def _schedule_sync(self):
        if self._sync_after_id:
            try:
                self.after_cancel(self._sync_after_id)
            except Exception:
                pass
            self._sync_after_id = None
        try:
            self._sync_after_id = self.after(PANEL_SCROLL_SYNC_DEBOUNCE_MS, self._flush_pending_sync)
        except Exception:
            pass

    def _flush_pending_sync(self):
        self._sync_after_id = None
        try:
            if self.winfo_exists() and hasattr(self.app, "sync_panel"):
                self.app.sync_panel(self)
        except Exception:
            pass

    def _on_mouse_wheel(self, event):
        steps = -int(event.delta / 120) if abs(event.delta) >= 120 else (-1 if event.delta > 0 else 1)
        self.scroll_lines(steps * PANEL_WHEEL_SCROLL_LINES)
        return "break"

    def _on_wheel_step(self, lines):
        self.scroll_lines(lines)
        return "break"

    def _on_scrollbar(self, action, *args):
        if action == "scroll":
            amount = int(args[0])
            what = args[1]
            lines = amount if what == "units" else amount * max(1, self._get_visible_rows() - 1)
            self.scroll_lines(lines)
        elif action == "moveto":
            self.scroll_to_fraction(max(0.0, min(1.0, float(args[0]))))

    def _set_view_address(self, addr: int, align_para: bool = False):
        val = (addr & PARA_ALIGN_MASK) if align_para else (addr & ADDR_ALIGN_MASK)
        self.start_var.set(f"{val:08X}")
        if self.is_debug_mode():
            self.follow_pc_var.set(False)
        dbg = getattr(self.app, "debugger", None)
        if dbg:
            state = dbg.get_state()
            self.update_display(dbg.memory, state.pc if state else 0, dbg.last_modified_mem)
        self._schedule_sync()

    def scroll_lines(self, delta: int):
        if delta == 0:
            return
        self._hide_mem_tooltip()
        if not self.is_debug_mode():
            curr = self.parse_start_addr()
            new_addr = max(0, curr + delta * BYTES_PER_HEX_ROW) & PARA_ALIGN_MASK
            self._set_view_address(new_addr, align_para=True)
        else:
            curr = self.parse_exact_addr()
            new_addr = max(0, curr + delta * BYTES_PER_RV32I_INSTR) & ADDR_ALIGN_MASK
            self._set_view_address(new_addr, align_para=False)

    def scroll_to_fraction(self, frac: float):
        self._hide_mem_tooltip()
        frac = max(0.0, min(1.0, float(frac)))
        curr = self.parse_start_addr()
        if curr >= 0x10000000:
            base, span_end = 0x10000000, 0x10000040
        else:
            base, span_end = 0x00000000, 0x00003000
        rows = self._get_visible_rows()
        step = BYTES_PER_RV32I_INSTR if self.is_debug_mode() else BYTES_PER_HEX_ROW
        max_off = max(0, (span_end - base) - rows * step)
        target = base + int(round(frac * max_off))
        self._set_view_address(target, align_para=(not self.is_debug_mode()))

    def _update_scrollbar(self):
        if not self.v_scrollbar:
            return
        pos = self.parse_exact_addr() if self.is_debug_mode() else self.parse_start_addr()
        if pos >= 0x10000000:
            base, total = 0x10000000, 0x40
        else:
            base, total = 0x00000000, 0x3000
        rel = max(0, pos - base)
        span = self._get_visible_rows() * (BYTES_PER_RV32I_INSTR if self.is_debug_mode() else BYTES_PER_HEX_ROW)
        lo = max(0.0, min(1.0, rel / float(total)))
        hi = max(lo, min(1.0, (rel + span) / float(total)))
        try:
            self.v_scrollbar.set(lo, hi)
        except Exception:
            pass

    def rebuild_grid(self):
        self._hide_mem_tooltip()
        for widget in self.grid_frame.winfo_children():
            widget.destroy()

        self.ram_vars = []
        self.ram_entries = []
        self.ram_row_headers = []
        self.pointer_highlighted_entries = []
        self.modified_highlight_entries = []
        self.disasm_rows = []
        self.current_instructions = []

        rows = self._get_visible_rows()
        if self.is_debug_mode():
            self._build_debug_view(rows)
        else:
            self._build_simple_grid(rows)
            self.set_interactive_state(self._can_edit)

        if hasattr(self.app, "sync_panel"):
            self.app.sync_panel(self)
        self.app.update_ui()

    def _build_simple_grid(self, rows: int):
        corner = tk.Label(self.grid_frame, text="", width=9)
        corner.grid(row=0, column=0)
        self._bind_scroll_events(corner)
        for i in range(BYTES_PER_HEX_ROW):
            hdr_lbl = tk.Label(
                self.grid_frame,
                text=f"{i:01X}",
                bg=COLOR_PANEL_HEADER,
                width=3,
                font=FONT_MONO_SM_BOLD,
                relief="ridge",
            )
            hdr_lbl.grid(row=0, column=i + 1)
            self._bind_scroll_events(hdr_lbl)

        for r in range(rows):
            row_hdr = tk.StringVar(value="")
            self.ram_row_headers.append(row_hdr)
            row_hdr_lbl = tk.Label(
                self.grid_frame,
                textvariable=row_hdr,
                bg=COLOR_PANEL_HEADER,
                width=9,
                font=FONT_MONO_SM_BOLD,
                relief="ridge",
            )
            row_hdr_lbl.grid(row=r + 1, column=0)
            self._bind_scroll_events(row_hdr_lbl)

            for c in range(BYTES_PER_HEX_ROW):
                var = tk.StringVar(value="00")
                self.ram_vars.append(var)
                entry = tk.Entry(self.grid_frame, textvariable=var, width=3, font=FONT_MONO_SM)
                self.ram_entries.append(entry)
                entry.grid(row=r + 1, column=c + 1)
                self._bind_scroll_events(entry)

                idx = r * BYTES_PER_HEX_ROW + c
                entry.bind("<Return>", lambda e, i=idx: self.on_edit(i))
                entry.bind("<FocusOut>", lambda e, i=idx: self.on_edit(i))

    def _build_debug_view(self, rows: int):
        if self._disasm_font is None:
            self._disasm_font = tkfont.Font(font=FONT_MONO_SM_BOLD)
        hdr = tk.Frame(self.grid_frame, bg=COLOR_PANEL_HEADER, relief="ridge", borderwidth=1)
        hdr.pack(fill=tk.X)
        self._bind_scroll_events(hdr)
        h_bp = tk.Label(hdr, text="BP", bg=COLOR_PANEL_HEADER, width=3, font=FONT_MONO_SM_BOLD, anchor="center")
        h_bp.pack(side=tk.LEFT)
        h_addr = tk.Label(hdr, text="Address", bg=COLOR_PANEL_HEADER, width=10, font=FONT_MONO_SM_BOLD, anchor="w")
        h_addr.pack(side=tk.LEFT, padx=2)
        h_word = tk.Label(hdr, text="Word", bg=COLOR_PANEL_HEADER, width=10, font=FONT_MONO_SM_BOLD, anchor="w")
        h_word.pack(side=tk.LEFT, padx=2)
        h_asm = tk.Label(
            hdr,
            text="Disassembled RV32I Instruction (Double-click / Gutter = Toggle BP)",
            bg=COLOR_PANEL_HEADER,
            font=FONT_MONO_SM_BOLD,
            anchor="w",
        )
        h_asm.pack(side=tk.LEFT, padx=2, fill=tk.X, expand=True)
        for hw in (h_bp, h_addr, h_word, h_asm):
            self._bind_scroll_events(hw)

        for r in range(rows):
            row_frame = tk.Frame(self.grid_frame, bg="white", bd=0)
            row_frame.pack(fill=tk.X, pady=0)

            gutter = tk.Canvas(row_frame, width=26, height=19, bg=COLOR_GUTTER_BG, highlightthickness=0, cursor="hand2")
            gutter.pack(side=tk.LEFT)

            addr_lbl = tk.Label(
                row_frame, text="", width=10, font=FONT_MONO_SM_BOLD, bg="white", fg=COLOR_ADDR_FG, anchor="w", cursor="hand2"
            )
            addr_lbl.pack(side=tk.LEFT, padx=2)

            bytes_lbl = tk.Label(
                row_frame, text="", width=10, font=FONT_MONO_SM, bg="white", fg=COLOR_MUTED, anchor="w", cursor="hand2"
            )
            bytes_lbl.pack(side=tk.LEFT, padx=2)

            asm_lbl = tk.Label(
                row_frame, text="", font=FONT_MONO_SM_BOLD, bg="white", fg=COLOR_ASM_FG, anchor="w", cursor="hand2"
            )
            asm_lbl.pack(side=tk.LEFT, padx=2, fill=tk.X, expand=True)

            row_info = {
                "index": r,
                "frame": row_frame,
                "gutter": gutter,
                "addr_lbl": addr_lbl,
                "bytes_lbl": bytes_lbl,
                "asm_lbl": asm_lbl,
                "addr": None,
                "inst": None,
            }
            self.disasm_rows.append(row_info)

            gutter.bind("<Button-1>", lambda e, idx=r: self.on_debug_row_toggle_bp(idx))
            gutter.bind("<Button-3>", lambda e, idx=r: self.on_debug_row_context_menu(e, idx))
            self._bind_scroll_events(gutter)
            for w in (row_frame, addr_lbl, bytes_lbl, asm_lbl):
                w.bind("<Double-Button-1>", lambda e, idx=r: self.on_debug_row_toggle_bp(idx))
                w.bind("<Button-3>", lambda e, idx=r: self.on_debug_row_context_menu(e, idx))
                self._bind_scroll_events(w)
            asm_lbl.bind("<Motion>", lambda e, idx=r: self._on_asm_hover_motion(e, idx), add="+")
            asm_lbl.bind("<Leave>", lambda e: self._hide_mem_tooltip(), add="+")
            asm_lbl.bind("<ButtonPress>", lambda e: self._hide_mem_tooltip(), add="+")

    def _get_hovered_mem_operand(self, row_idx: int, x_px: int):
        if row_idx < 0 or row_idx >= len(self.disasm_rows):
            return None
        inst = self.disasm_rows[row_idx].get("inst")
        if not inst or not inst.mem_operand:
            return None
        base_asm = f"{inst.mnemonic:<7s} {inst.operands}" if inst.operands else inst.mnemonic
        mem_text = inst.mem_operand.text
        char_start = base_asm.find(mem_text, len(inst.mnemonic))
        if char_start < 0:
            return None
        if self._disasm_font is None:
            self._disasm_font = tkfont.Font(font=FONT_MONO_SM_BOLD)
        x0 = self._disasm_font.measure(base_asm[:char_start])
        x1 = self._disasm_font.measure(base_asm[: char_start + len(mem_text)])
        if (x0 - 3) <= x_px <= (x1 + 5):
            return inst.mem_operand
        return None

    def _get_hovered_mnemonic(self, row_idx: int, x_px: int):
        if row_idx < 0 or row_idx >= len(self.disasm_rows):
            return None
        inst = self.disasm_rows[row_idx].get("inst")
        if not inst or not inst.mnemonic:
            return None
        if get_instruction_help(inst.mnemonic) is None:
            return None
        if self._disasm_font is None:
            self._disasm_font = tkfont.Font(font=FONT_MONO_SM_BOLD)
        mnem_w = self._disasm_font.measure(inst.mnemonic)
        if 0 <= x_px <= (mnem_w + 4):
            return inst.mnemonic
        return None

    def _position_tooltip(self, x_root: int, y_root: int):
        if not self._hover_tooltip or not self._hover_tooltip.winfo_exists():
            return
        self._hover_tooltip.update_idletasks()
        tip_w = max(120, self._hover_tooltip.winfo_reqwidth())
        tip_h = max(32, self._hover_tooltip.winfo_reqheight())
        scr_w = self.winfo_screenwidth()
        scr_h = self.winfo_screenheight()
        pos_x = min(x_root + 12, max(0, scr_w - tip_w - 4))
        pos_y = min(y_root + 18, max(0, scr_h - tip_h - 4))
        self._hover_tooltip.wm_geometry(f"+{pos_x}+{pos_y}")

    def _hide_mem_tooltip(self):
        if self._hover_after_id:
            try:
                self.after_cancel(self._hover_after_id)
            except Exception:
                pass
            self._hover_after_id = None
        self._hover_target = None
        if self._hover_tooltip is not None:
            try:
                if self._hover_tooltip.winfo_exists():
                    self._hover_tooltip.destroy()
            except Exception:
                pass
            self._hover_tooltip = None
            self._hover_tooltip_lbl = None

    def _set_tooltip_text(self, text: str, x_root: int, y_root: int):
        if self._hover_tooltip is None or not self._hover_tooltip.winfo_exists():
            tip = tk.Toplevel(self)
            tip.wm_overrideredirect(True)
            try:
                tip.wm_attributes("-topmost", True)
            except Exception:
                pass
            border = tk.Frame(tip, bg=COLOR_TOOLTIP_BORDER, bd=1)
            border.pack(fill=tk.BOTH, expand=True)
            lbl = tk.Label(
                border,
                text=text,
                bg=COLOR_TOOLTIP_BG,
                fg=COLOR_TOOLTIP_FG,
                font=FONT_MONO_SM,
                justify=tk.LEFT,
                padx=6,
                pady=3,
            )
            lbl.pack()
            self._hover_tooltip = tip
            self._hover_tooltip_lbl = lbl
        else:
            self._hover_tooltip_lbl.config(text=text)
        self._position_tooltip(x_root, y_root)

    def _on_asm_hover_motion(self, event, row_idx: int):
        mem_op = self._get_hovered_mem_operand(row_idx, event.x)
        if mem_op is not None:
            dbg = getattr(self.app, "debugger", None)
            state = dbg.get_state() if dbg else None
            eff_addr = mem_op.resolve(state)
            target_key = ("mem", row_idx, eff_addr, mem_op.size_bytes)

            if self._hover_target == target_key and self._hover_tooltip and self._hover_tooltip.winfo_exists():
                self._position_tooltip(event.x_root, event.y_root)
                return

            if self._hover_after_id:
                try:
                    self.after_cancel(self._hover_after_id)
                except Exception:
                    pass
                self._hover_after_id = None

            self._hover_target = target_key
            x_root, y_root = event.x_root, event.y_root
            try:
                self._hover_after_id = self.after(
                    MEM_HOVER_TOOLTIP_DELAY_MS,
                    lambda r=row_idx, op=mem_op, tk_key=target_key, xr=x_root, yr=y_root: self._show_mem_tooltip(
                        r, op, xr, yr, expected_key=tk_key
                    ),
                )
            except Exception:
                pass
            return

        mnemonic = self._get_hovered_mnemonic(row_idx, event.x)
        if mnemonic is not None:
            target_key = ("insn", row_idx, mnemonic.lower())
            if self._hover_target == target_key and self._hover_tooltip and self._hover_tooltip.winfo_exists():
                self._position_tooltip(event.x_root, event.y_root)
                return

            if self._hover_after_id:
                try:
                    self.after_cancel(self._hover_after_id)
                except Exception:
                    pass
                self._hover_after_id = None

            self._hover_target = target_key
            x_root, y_root = event.x_root, event.y_root
            try:
                self._hover_after_id = self.after(
                    INSN_HOVER_TOOLTIP_DELAY_MS,
                    lambda r=row_idx, mn=mnemonic, tk_key=target_key, xr=x_root, yr=y_root: self._show_insn_tooltip(
                        r, mn, xr, yr, expected_key=tk_key
                    ),
                )
            except Exception:
                pass
            return

        self._hide_mem_tooltip()

    def _show_insn_tooltip(self, row_idx: int, mnemonic: str, x_root: int, y_root: int, expected_key=None):
        self._hover_after_id = None
        try:
            if not self.winfo_exists():
                return
        except Exception:
            return
        if row_idx < 0 or row_idx >= len(self.disasm_rows):
            return
        inst = self.disasm_rows[row_idx].get("inst")
        if not inst or inst.mnemonic.lower() != mnemonic.lower():
            return

        target_key = expected_key or ("insn", row_idx, mnemonic.lower())
        if self._hover_target is not None and self._hover_target != target_key:
            return
        self._hover_target = target_key

        text = format_instruction_help(mnemonic)
        if not text:
            return
        self._set_tooltip_text(text, x_root, y_root)

    def _show_mem_tooltip(self, row_idx: int, mem_op, x_root: int, y_root: int, expected_key=None):
        self._hover_after_id = None
        try:
            if not self.winfo_exists():
                return
        except Exception:
            return
        if row_idx < 0 or row_idx >= len(self.disasm_rows):
            return
        inst = self.disasm_rows[row_idx].get("inst")
        if not inst or inst.mem_operand != mem_op:
            return

        dbg = getattr(self.app, "debugger", None)
        if not dbg:
            return
        state = dbg.get_state()
        eff_addr = mem_op.resolve(state)
        target_key = expected_key or ("mem", row_idx, eff_addr, mem_op.size_bytes)
        if self._hover_target is not None and self._hover_target != target_key:
            return
        self._hover_target = target_key

        sym_tbl = getattr(dbg, "debug_symbols", None)
        sym_name = sym_tbl.get_symbol(eff_addr) if (sym_tbl and sym_tbl.has_data()) else ""
        text = format_memory_operand_tooltip(mem_op, state, dbg.memory, symbol_name=sym_name or "")
        self._set_tooltip_text(text, x_root, y_root)

        if dbg.is_connected and getattr(dbg, "app_loaded", False) and not dbg.running_target:
            def on_peek_done(raw_bytes):
                try:
                    if (
                        not raw_bytes
                        or not self.winfo_exists()
                        or self._hover_target != target_key
                        or self._hover_tooltip_lbl is None
                        or not self._hover_tooltip_lbl.winfo_exists()
                    ):
                        return
                    fresh_txt = format_memory_operand_tooltip(
                        mem_op, state, dbg.memory, raw_bytes=raw_bytes, symbol_name=sym_name or ""
                    )
                    self._hover_tooltip_lbl.config(text=fresh_txt)
                    self._position_tooltip(x_root, y_root)
                except Exception:
                    pass

            dbg.request_peek_memory(eff_addr, mem_op.size_bytes, callback=on_peek_done)

    def on_debug_row_toggle_bp(self, row_idx: int):
        if not self.app.debugger.is_connected or not getattr(self.app.debugger, "app_loaded", False):
            return "break"
        if row_idx < 0 or row_idx >= len(self.disasm_rows):
            return "break"
        addr = self.disasm_rows[row_idx].get("addr")
        if addr is None:
            return "break"
        ok, msg = self.app.debugger.toggle_breakpoint(addr)
        if ok:
            self.app.set_status_success(msg)
        else:
            self.app.set_status_fail(msg)
        self.app.update_ui()
        return "break"

    def on_debug_row_context_menu(self, event, row_idx: int):
        if row_idx < 0 or row_idx >= len(self.disasm_rows):
            return
        row_info = self.disasm_rows[row_idx]
        addr = row_info.get("addr")
        if addr is None:
            return
        addr_desc = f"0x{addr:08X}"
        has_app = self.app.debugger.is_connected and bool(getattr(self.app.debugger, "app_loaded", False))

        self.row_menu.delete(0, tk.END)
        has_bp = addr in self.app.debugger.breakpoints
        bp_verb = "Remove Breakpoint at" if has_bp else "Set Breakpoint at"
        self.row_menu.add_command(
            label=f"{bp_verb} {addr_desc}",
            state=tk.NORMAL if has_app else tk.DISABLED,
            command=lambda: self.on_debug_row_toggle_bp(row_idx),
        )
        can_set_pc = has_app and not self.app.debugger.running_target and not self.app.animating
        self.row_menu.add_command(
            label=f"Set PC to {addr_desc}",
            state=tk.NORMAL if can_set_pc else tk.DISABLED,
            command=lambda: self.on_set_pc_to_row(addr),
        )
        self.row_menu.add_separator()
        self.row_menu.add_command(
            label="View in Simple (Hex Grid) Mode",
            command=lambda: self.on_switch_to_simple_at(addr),
        )
        self.row_menu.add_command(
            label="Copy Disassembled Instruction",
            command=lambda: self.on_copy_disasm_row(row_info),
        )
        self.row_menu.add_command(
            label="Copy All Visible Disassembly",
            command=self.on_copy_all_disasm,
        )
        try:
            self.row_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.row_menu.grab_release()

    def on_set_pc_to_row(self, addr: int):
        ranges = self.app.get_visible_memory_ranges()
        self.app.debugger.request_set_pc(addr, visible_ranges=ranges, callback=lambda _r: self.app.update_ui())

    def on_switch_to_simple_at(self, addr: int):
        self.start_var.set(f"{addr & PARA_ALIGN_MASK:08X}")
        self.mode_var.set(PANEL_MODE_SIMPLE)
        self.on_mode_changed()

    def on_copy_disasm_row(self, row_info):
        inst = row_info.get("inst")
        if inst:
            line = f"{inst.addr_str}  {inst.hex_str}  {inst.text}"
            self.clipboard_clear()
            self.clipboard_append(line)

    def on_copy_all_disasm(self):
        lines = [f"{inst.addr_str}  {inst.hex_str}  {inst.text}" for inst in self.current_instructions]
        if lines:
            self.clipboard_clear()
            self.clipboard_append("\n".join(lines))

    def set_interactive_state(self, can_edit):
        self._can_edit = can_edit
        target_state = tk.NORMAL if can_edit else tk.DISABLED
        for entry in self.ram_entries:
            entry.config(state=target_state, disabledbackground=COLOR_DISABLED_BG, disabledforeground=COLOR_DARK_MUTED)

    def on_edit(self, index):
        dbg = self.app.debugger
        if (
            not dbg.is_connected
            or not getattr(dbg, "app_loaded", False)
            or dbg.running_target
            or self.app.animating
        ):
            return
        try:
            val_str = self.ram_vars[index].get().strip()
            start_addr = self.parse_start_addr()
            addr = (start_addr + index) & WORD32_MASK
            fmt = self.format_var.get()
            if fmt == MEM_FORMAT_CHAR:
                val = ord(val_str[0]) if val_str else 0
            elif fmt == MEM_FORMAT_BIN:
                val = int(val_str, 2)
            elif fmt == MEM_FORMAT_OCT:
                val = int(val_str, 8)
            else:
                val = int(val_str, 16)
            val &= BYTE_MASK
            if val != (dbg.memory[addr] & BYTE_MASK):
                dbg.set_memory(addr, val)
                self.app.update_ui()
        except (ValueError, IndexError):
            pass

    def update_display(self, memory, pc, modified_mem):
        if self.is_debug_mode():
            self._update_debug_display(memory, pc, modified_mem)
        else:
            self._update_simple_display(memory, pc, modified_mem)

    def _update_simple_display(self, memory, pc, modified_mem):
        start_addr = self.parse_start_addr()
        rows = len(self.ram_row_headers)
        fmt = self.format_var.get()

        for r in range(rows):
            row_addr = (start_addr + r * BYTES_PER_HEX_ROW) & WORD32_MASK
            self.ram_row_headers[r].set(f"{row_addr:08X}")

        for entry in self.pointer_highlighted_entries:
            try:
                entry.config(bg="white")
            except Exception:
                pass
        self.pointer_highlighted_entries.clear()

        for entry in self.modified_highlight_entries:
            try:
                entry.config(bg="white")
            except Exception:
                pass
        self.modified_highlight_entries.clear()

        for i in range(rows * BYTES_PER_HEX_ROW):
            addr = (start_addr + i) & WORD32_MASK
            entry = self.ram_entries[i]
            val = memory[addr]
            if fmt == MEM_FORMAT_CHAR:
                display = chr(val) if 32 <= val <= 126 else "."
            elif fmt == MEM_FORMAT_BIN:
                display = f"{val:08b}"
            elif fmt == MEM_FORMAT_OCT:
                display = f"{val:03o}"
            else:
                display = f"{val:02X}"
            self.ram_vars[i].set(display)

            if addr == pc:
                entry.config(bg=COLOR_HIGHLIGHT_PC)
                self.pointer_highlighted_entries.append(entry)
            elif addr in modified_mem:
                entry.config(bg=COLOR_HIGHLIGHT_MOD)
                self.modified_highlight_entries.append(entry)

        self._update_scrollbar()

    def _update_debug_display(self, memory, pc, modified_mem):
        self._hide_mem_tooltip()
        dbg = self.app.debugger
        state = dbg.get_state()
        rows = len(self.disasm_rows)
        if rows == 0:
            return

        disasm = getattr(dbg, "disassembler", self._disassembler)
        addr_to_label = {addr: lbl for lbl, addr in dbg.label_to_addr.items()} if dbg.label_to_addr else {}
        active_patches = dict(dbg.active_bp_patches)

        sym_tbl = getattr(dbg, "debug_symbols", None)
        has_syms = bool(sym_tbl and sym_tbl.has_data())
        phys_to_label = sym_tbl.symbols_by_phys if has_syms else None

        if has_syms:
            enc = sym_tbl.get_enclosing_symbol(pc)
            src_at_pc = sym_tbl.get_source_location(pc)
            banner_parts = []
            if enc:
                sym_name, sym_off = enc
                banner_parts.append(sym_name if sym_off == 0 else f"{sym_name}+0x{sym_off:X}")
            if src_at_pc:
                s_file, s_line, s_text = src_at_pc
                loc = f"{s_file}:{s_line}"
                if s_text:
                    loc = f"{loc}: {s_text[:MAX_INLINE_SOURCE_CHARS]}"
                banner_parts.append(loc)
            if not banner_parts:
                banner_parts.append(sym_tbl.summary_info)
            self.sym_banner_var.set("  |  ".join(banner_parts))
            if not self.sym_banner_lbl.winfo_manager():
                self.sym_banner_lbl.pack(side=tk.TOP, fill=tk.X, padx=5, pady=(0, 2), before=self.body_frame)
        else:
            self.sym_banner_lbl.pack_forget()

        start_addr = self.parse_exact_addr()
        instructions = disasm.disassemble_block(
            memory,
            start_addr=start_addr,
            count=rows,
            addr_to_label=addr_to_label,
            active_patches=active_patches,
            phys_to_label=phys_to_label,
        )

        if self.follow_pc_var.get() and state:
            visible_addrs = [inst.addr for inst in instructions]
            need_reanchor = (pc not in visible_addrs) or (len(visible_addrs) > 2 and pc == visible_addrs[-1])
            if need_reanchor:
                start_addr = max(0, (pc - 8)) & ADDR_ALIGN_MASK if pc >= RAM_BASE + 8 or pc >= 8 else 0
                # Center slightly above PC so context is visible when stepping
                if pc - start_addr > (rows - 2) * 4:
                    start_addr = pc & ADDR_ALIGN_MASK
                new_str = f"{start_addr:08X}"
                if self.start_var.get() != new_str:
                    self.start_var.set(new_str)
                    if dbg.is_connected and getattr(dbg, "app_loaded", False) and not dbg.running_target:
                        self.app.sync_panel(self)
                instructions = disasm.disassemble_block(
                    memory,
                    start_addr=start_addr,
                    count=rows,
                    addr_to_label=addr_to_label,
                    active_patches=active_patches,
                    phys_to_label=phys_to_label,
                )

        self.current_instructions = instructions

        for r, row_info in enumerate(self.disasm_rows):
            gutter = row_info["gutter"]
            gutter.delete("all")

            if r >= len(instructions):
                row_info["addr"] = None
                row_info["inst"] = None
                row_info["addr_lbl"].config(text="", bg="white")
                row_info["bytes_lbl"].config(text="", bg="white")
                row_info["asm_lbl"].config(text="", bg="white")
                row_info["frame"].config(bg="white")
                continue

            inst = instructions[r]
            row_info["addr"] = inst.addr
            row_info["inst"] = inst

            is_pc = inst.addr == pc
            has_bp = inst.addr in dbg.breakpoints
            inst_range = [(inst.addr + i) & WORD32_MASK for i in range(4)]
            is_delta_mod = any(a in modified_mem for a in inst_range)
            is_self_mod = is_pc and any(memory[a] != dbg.original_memory[a] for a in inst_range) and inst.addr >= RAM_BASE

            if is_pc:
                bg_color = COLOR_HIGHLIGHT_SELF_MOD if is_self_mod else COLOR_HIGHLIGHT_PC
            elif has_bp:
                bg_color = COLOR_HIGHLIGHT_BP
            elif is_delta_mod:
                bg_color = COLOR_HIGHLIGHT_MOD
            else:
                bg_color = "white" if (r % 2 == 0) else COLOR_ROW_ALT

            if has_bp:
                gutter.create_oval(3, 3, 15, 15, fill=COLOR_BP_FILL, outline=COLOR_BP_OUTLINE)
            if is_pc:
                gutter.create_polygon(15, 4, 24, 9, 15, 14, fill=COLOR_EXEC_ARROW_FILL, outline=COLOR_EXEC_ARROW_OUTLINE)

            base_asm = f"{inst.mnemonic:<7s} {inst.operands}" if inst.operands else inst.mnemonic
            ann_parts = []
            if inst.label:
                ann_parts.append(f"<{inst.label}>")
            if inst.comment:
                ann_parts.append(inst.comment)
            if has_syms:
                src = sym_tbl.get_source_location(inst.addr)
                if src:
                    s_file, s_line, s_text = src
                    src_ann = f"{s_file}:{s_line}"
                    if s_text:
                        src_ann = f"{src_ann} {s_text[:MAX_INLINE_SOURCE_CHARS]}"
                    ann_parts.append(src_ann)
            asm_text = f"{base_asm:<28s} ; {' | '.join(ann_parts)}" if ann_parts else base_asm

            row_info["frame"].config(bg=bg_color)
            row_info["addr_lbl"].config(text=inst.addr_str, bg=bg_color)
            row_info["bytes_lbl"].config(text=inst.hex_str, bg=bg_color)
            row_info["asm_lbl"].config(text=asm_text, bg=bg_color)

        self._update_scrollbar()

    def clear_modified_highlights(self):
        if self.is_debug_mode():
            state = self.app.debugger.get_state()
            self._update_debug_display(self.app.debugger.memory, state.pc if state else 0, set())
            return
        for entry in self.modified_highlight_entries:
            try:
                entry.config(bg="white")
            except Exception:
                pass
        self.modified_highlight_entries.clear()


class StackPanel(MemoryPanel):
    def __init__(self, parent, app, visible_rows=DEFAULT_STACK_PANEL_ROWS):
        super().__init__(
            parent,
            app,
            initial_start="00002FF0",
            visible_rows=visible_rows,
            initial_mode=PANEL_MODE_SIMPLE,
            follow_pc=False,
            closable=False,
            scrollable=False,
        )
        self.mode_var.pack_forget()
        for widget in self.ctrl.winfo_children():
            if isinstance(widget, tk.Label):
                if widget.cget("text") == "Mode:":
                    widget.pack_forget()
                elif "Addr" in widget.cget("text"):
                    widget.config(text="Track SP:")

    def update_display(self, memory, pc, modified_mem):
        state = self.app.debugger.get_state()
        sp = state.sp & WORD32_MASK
        sp_aligned = sp & PARA_ALIGN_MASK
        start_view = max(0, sp_aligned - BYTES_PER_HEX_ROW)
        self.start_var.set(f"{start_view:08X}")

        super().update_display(memory, pc, modified_mem)

        rows = len(self.ram_row_headers)
        for i in range(rows * BYTES_PER_HEX_ROW):
            addr = (start_view + i) & WORD32_MASK
            if sp <= addr < sp + 4:
                entry = self.ram_entries[i]
                entry.config(bg=COLOR_HIGHLIGHT_STACK)
                if entry in self.modified_highlight_entries:
                    self.modified_highlight_entries.remove(entry)
                if entry not in self.pointer_highlighted_entries:
                    self.pointer_highlighted_entries.append(entry)
