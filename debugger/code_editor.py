"""
code_editor.py - RV32I Assembly & C Code Editor for writing, editing, and compiling/assembling programs.
Source authoring/uploading lives here while disassembly, breakpoints, execution highlighting,
and stepping live in the Memory Panels.
"""

import re
import tkinter as tk
from tkinter import ttk

from .constants import (
    ABI_REG_NAMES,
    COLOR_SYNTAX_COMMENT,
    COLOR_SYNTAX_INSTRUCTION,
    COLOR_SYNTAX_LABEL,
    COLOR_SYNTAX_NUMBER,
    COLOR_SYNTAX_REGISTER,
    COLOR_SYNTAX_STRING,
    COLOR_TOOLTIP_BG,
    COLOR_TOOLTIP_BORDER,
    COLOR_TOOLTIP_FG,
    FONT_MONO_CODE,
    FONT_MONO_CODE_BOLD,
    FONT_MONO_SM,
    INSN_HOVER_TOOLTIP_DELAY_MS,
    MENU_EDIT_COPY,
    MENU_EDIT_CUT,
    MENU_EDIT_PASTE,
    MENU_EDIT_REDO,
    MENU_EDIT_SELECT_ALL,
    MENU_EDIT_UNDO,
    SYNTAX_TAG_COMMENT,
    SYNTAX_TAG_INSTRUCTION,
    SYNTAX_TAG_LABEL,
    SYNTAX_TAG_NUMBER,
    SYNTAX_TAG_REGISTER,
    SYNTAX_TAG_STRING,
    VK_KEY_A,
    VK_KEY_C,
    VK_KEY_V,
    VK_KEY_X,
    VK_KEY_Y,
    VK_KEY_Z,
    X_REG_NAMES,
)
from .rv32i_assembler import is_c_source
from .rv32i_help import extract_asm_token_at, format_instruction_help, get_instruction_help

RV32I_INSTRUCTIONS = {
    "lui", "auipc", "jal", "jalr", "beq", "bne", "blt", "bge", "bltu", "bgeu",
    "lb", "lh", "lw", "lbu", "lhu", "sb", "sh", "sw",
    "addi", "slti", "sltiu", "xori", "ori", "andi", "slli", "srli", "srai",
    "add", "sub", "sll", "slt", "sltu", "xor", "srl", "sra", "or", "and",
    "fence", "fence.i", "ecall", "ebreak", "csrrw", "csrrs", "csrrc",
    "csrrwi", "csrrsi", "csrrci",
    # Pseudo-instructions & directives
    "nop", "li", "la", "mv", "not", "neg", "seqz", "snez", "sltz", "sgtz",
    "beqz", "bnez", "blez", "bgez", "bltz", "bgtz", "bgt", "ble", "bgtu", "bleu",
    "j", "jr", "ret", "call",
    ".org", ".text", ".data", ".rodata", ".bss", ".section", ".globl", ".global",
    ".word", ".half", ".byte", ".ascii", ".asciz", ".string", ".space", ".zero",
    ".equ", ".set", ".align", ".p2align", ".balign",
    # C keywords
    "void", "int", "char", "short", "long", "unsigned", "signed", "uint32_t",
    "uint16_t", "uint8_t", "int32_t", "int16_t", "int8_t", "volatile", "const",
    "static", "inline", "struct", "typedef", "enum", "if", "else", "for",
    "while", "do", "switch", "case", "default", "break", "continue", "return",
    "sizeof", "#include", "#define", "#ifdef", "#ifndef", "#endif",
}

RV32I_REGISTERS = set(ABI_REG_NAMES) | set(X_REG_NAMES) | {"fp"}


class CodeEditor(tk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app

        self.scrollbar = ttk.Scrollbar(self, orient="vertical")
        self.scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        self.h_scrollbar = ttk.Scrollbar(self, orient="horizontal")
        self.h_scrollbar.pack(side=tk.BOTTOM, fill=tk.X)

        self.code_text = tk.Text(self, width=48, height=25, font=FONT_MONO_CODE, undo=True, wrap="none")
        self.code_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.scrollbar.config(command=self.code_text.yview)
        self.h_scrollbar.config(command=self.code_text.xview)
        self.code_text.config(yscrollcommand=self.scrollbar.set, xscrollcommand=self.h_scrollbar.set)

        self.code_text.tag_configure(SYNTAX_TAG_COMMENT, foreground=COLOR_SYNTAX_COMMENT)
        self.code_text.tag_configure(SYNTAX_TAG_STRING, foreground=COLOR_SYNTAX_STRING)
        self.code_text.tag_configure(SYNTAX_TAG_LABEL, foreground=COLOR_SYNTAX_LABEL)
        self.code_text.tag_configure(SYNTAX_TAG_INSTRUCTION, foreground=COLOR_SYNTAX_INSTRUCTION, font=FONT_MONO_CODE_BOLD)
        self.code_text.tag_configure(SYNTAX_TAG_REGISTER, foreground=COLOR_SYNTAX_REGISTER)
        self.code_text.tag_configure(SYNTAX_TAG_NUMBER, foreground=COLOR_SYNTAX_NUMBER)

        self.code_text.bind("<<Modified>>", self.on_text_modified)
        self.code_text.bind("<KeyRelease>", self.on_cursor_move)
        self.code_text.bind("<ButtonRelease-1>", self.on_cursor_move)

        self.context_menu = tk.Menu(self.code_text, tearoff=0, postcommand=self.update_context_menu_states)
        self.context_menu.add_command(label=MENU_EDIT_UNDO, accelerator="Ctrl+Z", command=self.on_undo)
        self.context_menu.add_command(label=MENU_EDIT_REDO, accelerator="Ctrl+Y", command=self.on_redo)
        self.context_menu.add_separator()
        self.context_menu.add_command(label=MENU_EDIT_CUT, accelerator="Ctrl+X", command=self.on_cut)
        self.context_menu.add_command(label=MENU_EDIT_COPY, accelerator="Ctrl+C", command=self.on_copy)
        self.context_menu.add_command(label=MENU_EDIT_PASTE, accelerator="Ctrl+V", command=self.on_paste)
        self.context_menu.add_separator()
        self.context_menu.add_command(label=MENU_EDIT_SELECT_ALL, accelerator="Ctrl+A", command=self.on_select_all)

        self.code_text.bind("<Button-1>", self.on_click_focus)
        self.code_text.bind("<Button-3>", self.show_context_menu)
        self.code_text.bind("<Control-a>", self.on_select_all)
        self.code_text.bind("<Control-A>", self.on_select_all)
        self.code_text.bind("<Control-v>", self.on_paste)
        self.code_text.bind("<Control-V>", self.on_paste)
        self.code_text.bind("<Shift-Insert>", self.on_paste)
        self.code_text.bind("<Control-c>", self.on_copy)
        self.code_text.bind("<Control-C>", self.on_copy)
        self.code_text.bind("<Control-x>", self.on_cut)
        self.code_text.bind("<Control-X>", self.on_cut)
        self.code_text.bind("<Control-z>", self.on_undo)
        self.code_text.bind("<Control-Z>", self.on_undo)
        self.code_text.bind("<Control-y>", self.on_redo)
        self.code_text.bind("<Control-Y>", self.on_redo)
        self.code_text.bind("<Control-KeyPress>", self.on_ctrl_keypress)

        self._hover_after_id = None
        self._hover_tooltip = None
        self._hover_tooltip_lbl = None
        self._hover_target = None
        self.code_text.bind("<Motion>", self._on_editor_hover_motion, add="+")
        self.code_text.bind("<Leave>", lambda e: self._hide_insn_tooltip(), add="+")
        self.code_text.bind("<ButtonPress>", lambda e: self._hide_insn_tooltip(), add="+")
        self.code_text.bind("<KeyPress>", lambda e: self._hide_insn_tooltip(), add="+")
        self.code_text.bind("<MouseWheel>", lambda e: self._hide_insn_tooltip(), add="+")
        self.code_text.bind("<Destroy>", lambda e: self._hide_insn_tooltip(), add="+")

    def get_text(self):
        return self.code_text.get("1.0", tk.END)

    def set_text(self, text):
        self.code_text.config(state=tk.NORMAL)
        self.code_text.delete("1.0", tk.END)
        self.code_text.insert("1.0", text)
        self.highlight_syntax()
        self.code_text.edit_reset()
        self.code_text.edit_modified(False)
        self.code_text.focus_set()

    def on_click_focus(self, event=None):
        if str(self.code_text.cget("state")) != str(tk.NORMAL):
            self.code_text.config(state=tk.NORMAL)
        self.code_text.focus_set()

    def on_undo(self, event=None):
        try:
            self.code_text.edit_undo()
        except tk.TclError:
            pass
        return "break"

    def on_redo(self, event=None):
        try:
            self.code_text.edit_redo()
        except tk.TclError:
            pass
        return "break"

    def has_selection(self):
        try:
            self.code_text.index("sel.first")
            return True
        except tk.TclError:
            return False

    def has_clipboard_text(self):
        try:
            return bool(self.clipboard_get())
        except tk.TclError:
            return False

    def has_content(self):
        return bool(self.get_text().strip())

    def is_editable(self):
        return str(self.code_text.cget("state")) == str(tk.NORMAL)

    def set_editable(self, editable):
        self.code_text.config(state=tk.NORMAL if editable else tk.DISABLED)

    def update_context_menu_states(self):
        editable = self.is_editable()
        has_sel = self.has_selection()
        has_clip = self.has_clipboard_text()
        has_txt = self.has_content()
        self.context_menu.entryconfig(MENU_EDIT_UNDO, state=tk.NORMAL if editable else tk.DISABLED)
        self.context_menu.entryconfig(MENU_EDIT_REDO, state=tk.NORMAL if editable else tk.DISABLED)
        self.context_menu.entryconfig(MENU_EDIT_CUT, state=tk.NORMAL if (editable and has_sel) else tk.DISABLED)
        self.context_menu.entryconfig(MENU_EDIT_COPY, state=tk.NORMAL if has_sel else tk.DISABLED)
        self.context_menu.entryconfig(MENU_EDIT_PASTE, state=tk.NORMAL if (editable and has_clip) else tk.DISABLED)
        self.context_menu.entryconfig(MENU_EDIT_SELECT_ALL, state=tk.NORMAL if has_txt else tk.DISABLED)

    def show_context_menu(self, event):
        self.code_text.focus_set()
        self.update_context_menu_states()
        try:
            self.context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.context_menu.grab_release()

    def on_cut(self, event=None):
        if not self.is_editable():
            return "break"
        try:
            self.on_copy()
            self.code_text.delete("sel.first", "sel.last")
        except tk.TclError:
            pass
        return "break"

    def on_copy(self, event=None):
        try:
            selected = self.code_text.get("sel.first", "sel.last")
            self.clipboard_clear()
            self.clipboard_append(selected)
        except tk.TclError:
            pass
        return "break"

    def on_paste(self, event=None):
        if not self.is_editable():
            return "break"
        self.code_text.focus_set()
        try:
            clip = self.clipboard_get()
        except tk.TclError:
            return "break"
        try:
            self.code_text.delete("sel.first", "sel.last")
        except tk.TclError:
            pass
        self.code_text.insert(tk.INSERT, clip)
        self.code_text.see(tk.INSERT)
        self.app.debugger.is_dirty = True
        self.highlight_syntax()
        self.app.update_menu_states()
        return "break"

    def on_select_all(self, event=None):
        self.code_text.focus_set()
        self.code_text.tag_add("sel", "1.0", "end-1c")
        return "break"

    def on_ctrl_keypress(self, event):
        kc = getattr(event, "keycode", 0)
        if kc == VK_KEY_V:
            return self.on_paste(event)
        if kc == VK_KEY_C:
            return self.on_copy(event)
        if kc == VK_KEY_X:
            return self.on_cut(event)
        if kc == VK_KEY_A:
            return self.on_select_all(event)
        if kc == VK_KEY_Z:
            return self.on_undo(event)
        if kc == VK_KEY_Y:
            return self.on_redo(event)

    def on_text_modified(self, event=None):
        if self.code_text.edit_modified():
            self.app.debugger.is_dirty = True
            self.highlight_syntax()
            self.code_text.edit_modified(False)
            self.app.update_menu_states()

    def on_cursor_move(self, event=None):
        try:
            line, col = self.code_text.index(tk.INSERT).split(".")
            self.app.cursor_pos_var.set(f"Ln {line}, Col {int(col)+1}")
            self.app.update_menu_states()
        except Exception:
            pass

    def highlight_syntax(self):
        for tag in (
            SYNTAX_TAG_COMMENT,
            SYNTAX_TAG_STRING,
            SYNTAX_TAG_LABEL,
            SYNTAX_TAG_INSTRUCTION,
            SYNTAX_TAG_REGISTER,
            SYNTAX_TAG_NUMBER,
        ):
            self.code_text.tag_remove(tag, "1.0", tk.END)

        lines = self.get_text().split("\n")
        for line_idx, line in enumerate(lines, start=1):
            # Comments (//, ;, or # when not preprocessor)
            c_idx = -1
            for marker in ("//", ";"):
                pos = line.find(marker)
                if pos >= 0 and (c_idx < 0 or pos < c_idx):
                    c_idx = pos
            hash_pos = line.find("#")
            if hash_pos >= 0 and not re.match(r"^\s*#\s*(include|define|ifdef|ifndef|endif|pragma)\b", line):
                if c_idx < 0 or hash_pos < c_idx:
                    c_idx = hash_pos

            if c_idx >= 0:
                self.code_text.tag_add(SYNTAX_TAG_COMMENT, f"{line_idx}.{c_idx}", f"{line_idx}.end")
                code_part = line[:c_idx]
            else:
                code_part = line

            for m in re.finditer(r'"(?:\\.|[^"\\])*"', code_part):
                self.code_text.tag_add(SYNTAX_TAG_STRING, f"{line_idx}.{m.start()}", f"{line_idx}.{m.end()}")

            if ":" in code_part:
                lbl = code_part.split(":", 1)[0].strip()
                if lbl and " " not in lbl and "(" not in lbl:
                    idx = code_part.find(lbl)
                    self.code_text.tag_add(SYNTAX_TAG_LABEL, f"{line_idx}.{idx}", f"{line_idx}.{idx + len(lbl)}")

            for m in re.finditer(r"(?:#|\.)?\b[A-Za-z_][A-Za-z0-9_.]*\b", code_part):
                w = m.group().lower()
                start = f"{line_idx}.{m.start()}"
                end = f"{line_idx}.{m.end()}"
                if w in RV32I_INSTRUCTIONS:
                    self.code_text.tag_add(SYNTAX_TAG_INSTRUCTION, start, end)
                elif w in RV32I_REGISTERS:
                    self.code_text.tag_add(SYNTAX_TAG_REGISTER, start, end)

            for m in re.finditer(r"\b(?:0x[0-9A-Fa-f]+|0b[01]+|[0-9]+)[uUlL]*\b", code_part):
                self.code_text.tag_add(SYNTAX_TAG_NUMBER, f"{line_idx}.{m.start()}", f"{line_idx}.{m.end()}")

    def _get_hovered_asm_command(self, x_px: int, y_px: int):
        """Returns `(line_no, col, token)` if `(x_px, y_px)` is over a documented RV32I command."""
        try:
            idx = self.code_text.index(f"@{x_px},{y_px}")
            bbox = self.code_text.bbox(idx)
        except Exception:
            return None
        if not bbox:
            return None
        bx, by, bw, bh = bbox
        if not (bx - 2 <= x_px <= bx + bw + 2 and by - 1 <= y_px <= by + bh + 1):
            return None

        tags = self.code_text.tag_names(idx)
        if SYNTAX_TAG_COMMENT in tags or SYNTAX_TAG_STRING in tags or SYNTAX_TAG_LABEL in tags:
            return None

        cur_file = getattr(self.app, "current_file", None)
        if is_c_source(self.get_text(), filename=cur_file):
            return None

        line_str, col_str = idx.split(".")
        line_no = int(line_str)
        col = int(col_str)
        line_text = self.code_text.get(f"{line_no}.0", f"{line_no}.end")
        tok = extract_asm_token_at(line_text, col)
        if not tok or get_instruction_help(tok) is None:
            return None
        return (line_no, col, tok.lower())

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

    def _hide_insn_tooltip(self):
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

    def _on_editor_hover_motion(self, event):
        hit = self._get_hovered_asm_command(event.x, event.y)
        if hit is None:
            self._hide_insn_tooltip()
            return

        line_no, _col, tok = hit
        target_key = (line_no, tok)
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
        xr, yr = event.x_root, event.y_root
        try:
            self._hover_after_id = self.after(
                INSN_HOVER_TOOLTIP_DELAY_MS,
                lambda k=target_key, t=tok, x=xr, y=yr: self._show_insn_tooltip(t, x, y, expected_key=k),
            )
        except Exception:
            pass

    def _show_insn_tooltip(self, token: str, x_root: int, y_root: int, expected_key=None):
        self._hover_after_id = None
        try:
            if not self.winfo_exists():
                return
        except Exception:
            return
        if expected_key is not None and self._hover_target != expected_key:
            return
        text = format_instruction_help(token)
        if not text:
            return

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
