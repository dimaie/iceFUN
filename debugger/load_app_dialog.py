"""
load_app_dialog.py - Modal dialog for loading ELF / Intel HEX / Binary programs or attaching to Monitor ROM.
"""

import os
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from .constants import (
    COLOR_ACCENT_BLUE,
    COLOR_CHARCOAL,
    DIALOG_INIT_FOCUS_MS,
    FONT_MONO_SM,
    FONT_UI_BODY,
    FONT_UI_BODY_BOLD,
    FONT_UI_SMALL,
    RAM_BASE,
    ROM_BASE,
)
from .transport import parse_address


class LoadProgramDialog(tk.Toplevel):
    """Modal dialog for selecting an .ELF / .IHEX / .BIN file to load into User RAM or attach to Monitor ROM."""

    def __init__(self, parent, debugger, recent_paths=None, initial_symbol_path=""):
        super().__init__(parent)
        self.debugger = debugger
        self.recent_paths = list(recent_paths or [])
        self.symbol_path = initial_symbol_path or ""
        self.result = None  # (file_path, load_addr, entry_pc_or_None, symbol_path, attach_rom)

        self.title("Load Program (.ELF / .IHEX / .BIN)")
        self.geometry("540x290")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_cancel)

    def _build_ui(self):
        body = tk.Frame(self, padx=12, pady=10)
        body.pack(fill=tk.BOTH, expand=True)

        tk.Label(body, text="Program Image (.elf / .ihex / .hex / .bin):", font=FONT_UI_BODY_BOLD).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 3)
        )

        root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
        default_cand = os.path.join(root_dir, "build", "hello_ram.elf")
        default_path = self.recent_paths[0] if self.recent_paths else (default_cand if os.path.isfile(default_cand) else "")

        self.path_var = tk.StringVar(value=default_path)
        self.path_combo = ttk.Combobox(body, textvariable=self.path_var, values=self.recent_paths, width=48)
        self.path_combo.grid(row=1, column=0, sticky="ew", padx=(0, 6))
        self.path_combo.bind("<Return>", lambda e: self._on_load())
        tk.Button(body, text="Browse...", command=self._on_browse).grid(row=1, column=1, sticky="e")

        addr_row = tk.Frame(body)
        addr_row.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        tk.Label(addr_row, text="Base Addr (for .bin, hex):", font=FONT_UI_BODY).pack(side=tk.LEFT)
        self.load_addr_var = tk.StringVar(value=f"{RAM_BASE:08X}")
        tk.Entry(addr_row, textvariable=self.load_addr_var, width=11, font=FONT_MONO_SM).pack(side=tk.LEFT, padx=(4, 14))

        tk.Label(addr_row, text="Entry PC (blank = auto):", font=FONT_UI_BODY).pack(side=tk.LEFT)
        self.entry_pc_var = tk.StringVar(value="")
        tk.Entry(addr_row, textvariable=self.entry_pc_var, width=11, font=FONT_MONO_SM).pack(side=tk.LEFT, padx=4)

        tk.Label(body, text="Debug Symbols (.elf / .lst / .map, optional):", font=FONT_UI_BODY).grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(10, 3)
        )
        self.sym_var = tk.StringVar(value=self.symbol_path)
        ttk.Entry(body, textvariable=self.sym_var, width=48).grid(row=4, column=0, sticky="ew", padx=(0, 6))
        tk.Button(body, text="Browse...", command=self._on_browse_symbols).grid(row=4, column=1, sticky="e")

        tk.Label(
            body,
            text="Tip: ELF files automatically provide program segments, entry PC, and DWARF source lines.",
            fg=COLOR_CHARCOAL,
            font=FONT_UI_SMALL,
        ).grid(row=5, column=0, columnspan=2, sticky="w", pady=(10, 0))

        body.columnconfigure(0, weight=1)

        btns = tk.Frame(self, padx=12, pady=10)
        btns.pack(fill=tk.X)
        tk.Button(btns, text="Attach Monitor ROM", command=self._on_attach_rom).pack(side=tk.LEFT)
        tk.Button(btns, text="Cancel", command=self._on_cancel, width=10).pack(side=tk.RIGHT, padx=(6, 0))
        tk.Button(
            btns,
            text="Load & Break at Entry",
            command=self._on_load,
            bg=COLOR_ACCENT_BLUE,
            fg="white",
            font=FONT_UI_BODY_BOLD,
            padx=10,
        ).pack(side=tk.RIGHT)

        self.after(DIALOG_INIT_FOCUS_MS, lambda: self.path_combo.focus_set())

    def _on_browse(self):
        init_dir = os.path.dirname(self.path_var.get().strip()) if self.path_var.get().strip() else os.getcwd()
        path = filedialog.askopenfilename(
            parent=self,
            initialdir=init_dir if os.path.isdir(init_dir) else os.getcwd(),
            title="Select Program Image",
            filetypes=[
                ("RISC-V Images", "*.elf *.ihex *.hex *.bin"),
                ("ELF Executables", "*.elf"),
                ("Intel HEX", "*.ihex *.hex"),
                ("Raw Binary", "*.bin"),
                ("All Files", "*.*"),
            ],
        )
        if path:
            self.path_var.set(path)

    def _on_browse_symbols(self):
        path = filedialog.askopenfilename(
            parent=self,
            title="Select Debug Symbols (.ELF / .LST / .MAP)",
            filetypes=[
                ("Debug Info", "*.elf *.lst *.map *.sym"),
                ("All Files", "*.*"),
            ],
        )
        if path:
            self.sym_var.set(path)

    def _on_attach_rom(self):
        self.result = (None, ROM_BASE, ROM_BASE, self.sym_var.get().strip(), True)
        self.destroy()

    def _on_load(self):
        path = self.path_var.get().strip()
        if not path:
            messagebox.showwarning("Missing File", "Please select a program image or click 'Attach Monitor ROM'.", parent=self)
            return
        try:
            load_addr = parse_address(self.load_addr_var.get() or f"{RAM_BASE:X}")
        except ValueError:
            messagebox.showerror("Invalid Address", "Base address must be a valid hex integer.", parent=self)
            return
        entry_str = self.entry_pc_var.get().strip()
        entry_pc = None
        if entry_str:
            try:
                entry_pc = parse_address(entry_str)
            except ValueError:
                messagebox.showerror("Invalid Entry PC", "Entry PC must be a valid hex integer.", parent=self)
                return
        self.result = (path, load_addr, entry_pc, self.sym_var.get().strip(), False)
        self.destroy()

    def _on_cancel(self):
        self.result = None
        self.destroy()
