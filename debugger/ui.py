"""
ui.py - Main GUI Application for the iceFUN RV32I SoC Remote Hardware Debugger.

Separates code authoring/compiling/uploading (left Code Editor) from live target
memory inspection and disassembly/debugging (right Registers, Stack, and dual-mode
Simple/Debug Memory Panels).
"""

import os
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import serial.tools.list_ports

from .code_editor import CodeEditor
from .console_window import ConsoleWindow
from .constants import (
    ANIMATE_INTERVAL_MS,
    APP_KIND_ROM,
    C_COMPILER_AUTO,
    C_COMPILER_BUILTIN,
    C_COMPILER_GCC,
    CODE_SYNC_WINDOW_BYTES,
    COLOR_ACCENT_BLUE,
    COLOR_BUSY,
    COLOR_ERROR,
    COLOR_MUTED,
    COLOR_READY,
    COLOR_WARN,
    COMM_STATE_BUSY,
    COMM_STATE_CONNECTING,
    COMM_STATE_DISCONNECTED,
    COMM_STATE_ERROR,
    COMM_STATE_IDLE,
    COMM_STATE_READY,
    DEFAULT_BAUD_RATE,
    DEFAULT_TCP_HOST,
    DEFAULT_TCP_PORT,
    DEFAULT_WIN_GEOMETRY,
    DEFAULT_WIN_MIN_H,
    DEFAULT_WIN_MIN_W,
    EDITOR_INIT_FOCUS_MS,
    FONT_UI_BODY,
    FONT_UI_BODY_BOLD,
    FONT_UI_TITLE,
    HIGHLIGHT_CLEAR_MS,
    MAX_RECENT_PROGRAMS,
    MENU_DEBUG_ANIMATE,
    MENU_DEBUG_ATTACH_ROM,
    MENU_DEBUG_CLEAR_BPS,
    MENU_DEBUG_CLEAR_SYMBOLS,
    MENU_DEBUG_COMPILE,
    MENU_DEBUG_LOAD_APP,
    MENU_DEBUG_LOAD_SYMBOLS,
    MENU_DEBUG_RESET,
    MENU_DEBUG_RUN,
    MENU_DEBUG_STEP_INTO,
    MENU_DEBUG_STEP_OVER,
    MENU_DEBUG_STOP,
    MENU_DEBUG_UNLOAD_APP,
    MENU_EDIT_CLEAR,
    MENU_EDIT_COPY,
    MENU_EDIT_CUT,
    MENU_EDIT_PASTE,
    MENU_EDIT_REDO,
    MENU_EDIT_SELECT_ALL,
    MENU_EDIT_UNDO,
    MENU_FILE_CONSOLE,
    MENU_FILE_EXIT,
    MENU_FILE_OPEN,
    MENU_FILE_SAVE,
    MENU_FILE_SAVE_AS,
    MENU_FILE_SAVE_BIN,
    MENU_TARGET_CONNECT,
    MENU_TARGET_DISCONNECT,
    MENU_TARGET_PING,
    MMIO_BASE,
    PANEL_MODE_DEBUG,
    PANEL_MODE_SIMPLE,
    PARA_ALIGN_MASK,
    RAM_BASE,
    ROM_BASE,
    STACK_SYNC_WINDOW_BYTES,
)
from .debugger import RV32IDebugger
from .load_app_dialog import LoadProgramDialog
from .memory_panel import MemoryPanel, StackPanel
from .registers_panel import RegistersPanel
from .transport import find_default_port, parse_tcp_target


class App(tk.Tk):
    def __init__(self, port=None, baud=DEFAULT_BAUD_RATE, initial_file=None):
        super().__init__()
        self.title("iceFUN RV32I SoC Hardware Debugger")
        self.geometry(DEFAULT_WIN_GEOMETRY)
        self.minsize(DEFAULT_WIN_MIN_W, DEFAULT_WIN_MIN_H)

        self.animating = False
        self.memory_panels = []
        self.current_file = initial_file
        self.stack_panel = None
        self.console_window = None
        self._clear_highlights_timer = None

        self.debugger = RV32IDebugger(port=port, baud=baud, ui_dispatcher=self.dispatcher)
        self.debugger.set_comm_callback(self.update_comm_status)
        self.debugger.set_target_halt_callback(self.on_target_halted)
        self.debugger.set_console_data_callback(self.on_console_data)

        self.recent_programs = []
        self.program_symbol_paths = {}
        self._last_symbol_dir = None

        self.create_widgets()
        self.protocol("WM_DELETE_WINDOW", self.on_exit)

        self.set_status_ready()
        self.update_menu_states()

        if port:
            self.debugger.request_connect(port, callback=self.on_connect_done)

        if initial_file and os.path.exists(initial_file):
            self.load_file(initial_file)

        self.update_ui()
        self.after(EDITOR_INIT_FOCUS_MS, lambda: self.code_editor.code_text.focus_set())

    def dispatcher(self, func, *args):
        try:
            self.after(0, func, *args)
        except Exception:
            pass

    def update_comm_status(self, text, state_type=COMM_STATE_IDLE):
        colors = {
            COMM_STATE_READY: COLOR_READY,
            COMM_STATE_BUSY: COLOR_BUSY,
            COMM_STATE_CONNECTING: COLOR_WARN,
            COMM_STATE_ERROR: COLOR_ERROR,
            COMM_STATE_DISCONNECTED: COLOR_MUTED,
        }
        fg = colors.get(state_type, "black")
        self.status_var.set(text)
        self.status_label.config(fg=fg)
        self.update_menu_states()

    def create_widgets(self):
        menubar = tk.Menu(self)

        # Files Menu
        self.file_menu = tk.Menu(menubar, tearoff=0, postcommand=self.update_menu_states)
        self.file_menu.add_command(label=MENU_FILE_OPEN, accelerator="Ctrl+O", command=self.on_open)
        self.file_menu.add_command(label=MENU_FILE_SAVE, accelerator="Ctrl+S", command=self.on_save)
        self.file_menu.add_command(label=MENU_FILE_SAVE_AS, accelerator="Ctrl+Shift+S", command=self.on_save_as)
        self.file_menu.add_command(label=MENU_FILE_SAVE_BIN, command=self.on_save_binary)
        self.file_menu.add_separator()
        self.file_menu.add_command(label=MENU_FILE_CONSOLE, accelerator="Ctrl+M", command=self.on_open_console)
        self.file_menu.add_separator()
        self.file_menu.add_command(label=MENU_FILE_EXIT, accelerator="Ctrl+Q", command=self.on_exit)
        menubar.add_cascade(label="Files", menu=self.file_menu)

        # Edit Menu
        self.edit_menu = tk.Menu(menubar, tearoff=0, postcommand=self.update_menu_states)
        self.edit_menu.add_command(label=MENU_EDIT_UNDO, accelerator="Ctrl+Z", command=lambda: self.code_editor.on_undo())
        self.edit_menu.add_command(label=MENU_EDIT_REDO, accelerator="Ctrl+Y", command=lambda: self.code_editor.on_redo())
        self.edit_menu.add_separator()
        self.edit_menu.add_command(label=MENU_EDIT_CUT, accelerator="Ctrl+X", command=lambda: self.code_editor.on_cut())
        self.edit_menu.add_command(label=MENU_EDIT_COPY, accelerator="Ctrl+C", command=lambda: self.code_editor.on_copy())
        self.edit_menu.add_command(label=MENU_EDIT_PASTE, accelerator="Ctrl+V", command=lambda: self.code_editor.on_paste())
        self.edit_menu.add_separator()
        self.edit_menu.add_command(label=MENU_EDIT_SELECT_ALL, accelerator="Ctrl+A", command=lambda: self.code_editor.on_select_all())
        self.edit_menu.add_command(label=MENU_EDIT_CLEAR, command=lambda: self.code_editor.set_text(""))
        menubar.add_cascade(label="Edit", menu=self.edit_menu)

        # Debug Menu
        self.debug_menu = tk.Menu(menubar, tearoff=0, postcommand=self.update_menu_states)
        self.debug_menu.add_command(label=MENU_DEBUG_LOAD_APP, accelerator="Ctrl+L", command=self.on_load_program)
        self.debug_menu.add_command(label=MENU_DEBUG_ATTACH_ROM, command=self.on_attach_rom)
        self.debug_menu.add_command(label=MENU_DEBUG_UNLOAD_APP, command=self.on_unload_program)
        self.debug_menu.add_separator()
        self.debug_menu.add_command(label=MENU_DEBUG_COMPILE, accelerator="F9", command=self.on_compile)

        self.c_compiler_var = tk.StringVar(value=self.debugger.c_compiler_mode)
        self.c_compiler_menu = tk.Menu(self.debug_menu, tearoff=0)
        self.c_compiler_menu.add_radiobutton(
            label="Auto (Built-in RV32CC)",
            variable=self.c_compiler_var,
            value=C_COMPILER_AUTO,
            command=self.on_change_c_compiler_mode,
        )
        self.c_compiler_menu.add_radiobutton(
            label="Built-in (RV32CC)",
            variable=self.c_compiler_var,
            value=C_COMPILER_BUILTIN,
            command=self.on_change_c_compiler_mode,
        )
        self.c_compiler_menu.add_radiobutton(
            label="External GCC (-Os)",
            variable=self.c_compiler_var,
            value=C_COMPILER_GCC,
            command=self.on_change_c_compiler_mode,
        )
        self.debug_menu.add_cascade(label="C Compiler", menu=self.c_compiler_menu)

        self.debug_menu.add_separator()
        self.debug_menu.add_command(label=MENU_DEBUG_RUN, accelerator="F5", command=self.on_run)
        self.debug_menu.add_command(label=MENU_DEBUG_STEP_OVER, accelerator="F10", command=self.on_step_over)
        self.debug_menu.add_command(label=MENU_DEBUG_STEP_INTO, accelerator="F11", command=self.on_step_into)
        self.debug_menu.add_command(label=MENU_DEBUG_STOP, accelerator="Shift+F5", command=self.on_stop)
        self.debug_menu.add_command(label=MENU_DEBUG_RESET, accelerator="Ctrl+R", command=self.on_reset)
        self.debug_menu.add_command(label=MENU_DEBUG_ANIMATE, accelerator="F8", command=self.on_animate)
        self.debug_menu.add_separator()
        self.debug_menu.add_command(label=MENU_DEBUG_CLEAR_BPS, command=self.on_clear_breakpoints)
        self.debug_menu.add_separator()
        self.debug_menu.add_command(label=MENU_DEBUG_LOAD_SYMBOLS, command=self.on_load_symbols)
        self.debug_menu.add_command(label=MENU_DEBUG_CLEAR_SYMBOLS, command=self.on_clear_symbols)
        menubar.add_cascade(label="Debug", menu=self.debug_menu)

        # Target Menu
        self.target_menu = tk.Menu(menubar, tearoff=0, postcommand=self.update_menu_states)
        self.target_menu.add_command(label=MENU_TARGET_CONNECT, command=self.on_select_target)
        self.target_menu.add_command(label=MENU_TARGET_DISCONNECT, command=self.on_disconnect_target)
        self.target_menu.add_command(label=MENU_TARGET_PING, command=self.on_ping_target)
        self.target_menu.add_separator()
        self.target_menu.add_command(label=MENU_FILE_CONSOLE, accelerator="Ctrl+M", command=self.on_open_console)
        menubar.add_cascade(label="Target", menu=self.target_menu)

        self.config(menu=menubar)

        # --- Keyboard Bindings ---
        self.bind("<Control-o>", self.on_open)
        self.bind("<Control-s>", self.on_save)
        self.bind("<Control-S>", self.on_save_as)
        self.bind("<Control-l>", self.on_load_program)
        self.bind("<Control-L>", self.on_load_program)
        self.bind("<Control-m>", lambda e: self.on_open_console())
        self.bind("<Control-M>", lambda e: self.on_open_console())
        self.bind("<Control-q>", self.on_exit)

        self.bind("<F9>", self.on_compile)
        self.bind("<F7>", self.on_compile)
        self.bind("<F5>", self.on_run)
        self.bind("<F10>", self.on_step_over)
        self.bind("<F11>", self.on_step_into)
        self.bind("<Shift-F5>", self.on_stop)
        self.bind("<Control-r>", self.on_reset)
        self.bind("<F8>", self.on_animate)

        # --- Top Status Bar ---
        status_frame = tk.Frame(self)
        status_frame.pack(side=tk.TOP, fill=tk.X, padx=10, pady=(4, 0))

        self.status_var = tk.StringVar()
        self.status_label = tk.Label(
            status_frame, textvariable=self.status_var, fg="black", anchor="w", font=FONT_UI_TITLE
        )
        self.status_label.pack(side=tk.LEFT)

        self.cursor_pos_var = tk.StringVar(value="Ln 1, Col 1")
        self.cursor_pos_label = tk.Label(
            status_frame, textvariable=self.cursor_pos_var, fg="gray", anchor="e", font=FONT_UI_BODY
        )
        self.cursor_pos_label.pack(side=tk.RIGHT)

        ttk.Separator(self, orient=tk.HORIZONTAL).pack(side=tk.TOP, fill=tk.X, pady=5)

        # --- Main Layout ---
        main_frame = tk.Frame(self)
        main_frame.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        # Left Column (Code Editor & Labels/Symbols)
        left_frame = tk.Frame(main_frame, padx=10)
        left_frame.pack(side=tk.LEFT, fill=tk.Y)

        tk.Label(left_frame, text="Code Editor (RV32I ASM or C)", font=FONT_UI_TITLE).pack(anchor="w")

        labels_frame = tk.Frame(left_frame)
        labels_frame.pack(side=tk.BOTTOM, fill=tk.X, pady=(0, 12))

        tk.Label(labels_frame, text="Symbols / Labels", font=FONT_UI_TITLE).pack(anchor="w", pady=(8, 0))

        columns = ("Label", "Address")
        self.labels_tree = ttk.Treeview(labels_frame, columns=columns, show="headings", height=6)
        self.labels_tree.heading("Label", text="Label")
        self.labels_tree.heading("Address", text="Address")
        self.labels_tree.column("Label", width=180)
        self.labels_tree.column("Address", width=110)
        self.labels_tree.bind("<Double-Button-1>", self.on_label_double_click)
        self.labels_tree.pack(fill=tk.X)

        self.code_editor = CodeEditor(left_frame, self)
        self.code_editor.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        # Right Column (Registers, Stack, Memory Panels)
        right_frame = tk.Frame(main_frame, padx=10)
        right_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.registers_panel = RegistersPanel(right_frame, self)
        self.registers_panel.pack(fill=tk.X, pady=(0, 4))

        tk.Label(right_frame, text="Stack View (SP)", font=FONT_UI_TITLE).pack(anchor="w")
        self.stack_panel = StackPanel(right_frame, self)
        self.stack_panel.pack(fill=tk.X, pady=2)

        mem_hdr_frame = tk.Frame(right_frame)
        mem_hdr_frame.pack(fill=tk.X, pady=(4, 0))
        tk.Label(mem_hdr_frame, text="Memory Panels", font=FONT_UI_TITLE).pack(side=tk.LEFT)

        tk.Button(mem_hdr_frame, text="+ Add Panel", command=self.add_memory_panel).pack(side=tk.RIGHT, padx=2)

        self.unload_app_btn = tk.Button(
            mem_hdr_frame, text="Return ROM", command=self.on_unload_program, state=tk.DISABLED
        )
        self.unload_app_btn.pack(side=tk.RIGHT, padx=2)

        self.load_app_btn = tk.Button(
            mem_hdr_frame,
            text="Load Program...",
            command=self.on_load_program,
            bg=COLOR_ACCENT_BLUE,
            fg="white",
            font=FONT_UI_BODY_BOLD,
            state=tk.DISABLED,
        )
        self.load_app_btn.pack(side=tk.RIGHT, padx=(6, 2))

        self.loaded_app_var = tk.StringVar(value="Not Connected")
        self.loaded_app_label = tk.Label(
            mem_hdr_frame, textvariable=self.loaded_app_var, font=FONT_UI_BODY_BOLD, fg=COLOR_MUTED
        )
        self.loaded_app_label.pack(side=tk.RIGHT, padx=8)

        mem_outer = tk.Frame(right_frame)
        mem_outer.pack(fill=tk.BOTH, expand=True, pady=3)

        self.mem_canvas = tk.Canvas(mem_outer, highlightthickness=0)
        mem_scrollbar = ttk.Scrollbar(mem_outer, orient="vertical", command=self.mem_canvas.yview)
        self.mem_scrollable_frame = tk.Frame(self.mem_canvas)

        self.mem_scrollable_frame.bind(
            "<Configure>", lambda e: self.mem_canvas.configure(scrollregion=self.mem_canvas.bbox("all"))
        )

        self.mem_canvas_window = self.mem_canvas.create_window((0, 0), window=self.mem_scrollable_frame, anchor="nw")
        self.mem_canvas.bind("<Configure>", lambda e: self.mem_canvas.itemconfig(self.mem_canvas_window, width=e.width))
        self.mem_canvas.configure(yscrollcommand=mem_scrollbar.set)

        self.mem_canvas.pack(side="left", fill="both", expand=True)
        mem_scrollbar.pack(side="right", fill="y")

        self.add_memory_panel(initial_start=f"{ROM_BASE:08X}", initial_mode=PANEL_MODE_DEBUG, follow_pc=True)
        self.add_memory_panel(initial_start=f"{RAM_BASE:08X}", initial_mode=PANEL_MODE_SIMPLE)
        self.add_memory_panel(initial_start=f"{MMIO_BASE:08X}", initial_mode=PANEL_MODE_SIMPLE)

    def add_memory_panel(
        self,
        initial_start=f"{RAM_BASE:08X}",
        initial_mode=PANEL_MODE_SIMPLE,
        follow_pc=True,
        visible_rows=None,
    ):
        if initial_mode == PANEL_MODE_DEBUG and initial_start == f"{RAM_BASE:08X}":
            state = self.debugger.get_state()
            if state:
                initial_start = f"{state.pc:08X}"
        panel = MemoryPanel(
            self.mem_scrollable_frame,
            self,
            initial_start=initial_start,
            visible_rows=visible_rows,
            initial_mode=initial_mode,
            follow_pc=follow_pc,
            closable=True,
        )
        panel.pack(fill=tk.X, expand=True, pady=4)
        self.memory_panels.append(panel)
        self.sync_panel(panel)
        self.update_ui()

    def sync_panel(self, panel):
        if (
            not self.debugger.is_connected
            or not getattr(self.debugger, "app_loaded", False)
            or self.debugger.running_target
            or getattr(self.debugger, "loading_app", False)
        ):
            return
        try:
            s_addr, byte_count = panel.get_sync_range()
            self.debugger.request_sync_memory([(s_addr, byte_count)], callback=lambda _r: self.update_ui())
        except Exception:
            pass

    def get_visible_memory_ranges(self):
        ranges = []
        state = self.debugger.get_state()
        if state:
            sp_start = max(RAM_BASE, (state.sp & PARA_ALIGN_MASK) - 16)
            ranges.append((sp_start, STACK_SYNC_WINDOW_BYTES))
            ranges.append((state.pc, CODE_SYNC_WINDOW_BYTES))
        for p in self.memory_panels:
            try:
                ranges.append(p.get_sync_range())
            except Exception:
                pass
        return ranges

    def on_load_program(self, event=None):
        if not self.debugger.is_connected or getattr(self.debugger, "loading_app", False):
            return "break"
        self.animating = False
        init_sym = self.program_symbol_paths.get(self.recent_programs[0], "") if self.recent_programs else ""
        dlg = LoadProgramDialog(self, self.debugger, recent_paths=self.recent_programs, initial_symbol_path=init_sym)
        self.wait_window(dlg)
        if dlg.result:
            file_path, load_addr, entry_pc, sym_path, attach_rom = dlg.result
            self.load_program(file_path, load_addr, entry_pc, sym_path, attach_rom)
        return "break"

    def on_attach_rom(self, event=None):
        if not self.debugger.is_connected or getattr(self.debugger, "loading_app", False):
            return "break"
        self.animating = False
        self.load_program(None, ROM_BASE, ROM_BASE, "", attach_rom=True)
        return "break"

    def load_program(self, file_path, load_addr=RAM_BASE, entry_pc=None, symbol_path="", attach_rom=False):
        if not self.debugger.is_connected or getattr(self.debugger, "loading_app", False):
            return
        self.animating = False
        if file_path:
            norm = os.path.abspath(file_path)
            self.recent_programs = [norm] + [p for p in self.recent_programs if p != norm]
            self.recent_programs = self.recent_programs[:MAX_RECENT_PROGRAMS]
            if symbol_path:
                self.program_symbol_paths[norm] = symbol_path

        self.debugger.loading_app = True
        self.update_menu_states()
        ranges = self.get_visible_memory_ranges()

        def on_done(result):
            self.debugger.loading_app = False
            ok, payload = result if isinstance(result, tuple) else (bool(result), str(result))
            if ok and isinstance(payload, dict):
                pc = payload.get("pc", ROM_BASE)
                for p in self.memory_panels:
                    if p.is_debug_mode() and p.follow_pc_var.get():
                        p.start_var.set(f"{pc:08X}")
                sym_note = f" — {self.debugger.debug_symbols.summary_info}" if self.debugger.debug_symbols.has_data() else ""
                self.set_status_success(f"Loaded {os.path.basename(str(payload.get('path')))} at 0x{pc:08X}{sym_note}")
            else:
                err_msg = str(payload or "Failed to load program.")
                self.set_status_fail(err_msg)
                messagebox.showerror("Load Program Failed", err_msg, parent=self)
            self.update_ui()

        self.debugger.request_load_program(
            file_path,
            load_addr=load_addr,
            entry_pc=entry_pc,
            symbol_path=symbol_path,
            attach_rom=attach_rom,
            visible_ranges=ranges,
            callback=on_done,
        )

    def on_unload_program(self, event=None):
        if not self.debugger.is_connected or getattr(self.debugger, "loading_app", False):
            return "break"
        self.animating = False
        ranges = self.get_visible_memory_ranges()
        self.debugger.request_unload_program(
            visible_ranges=ranges,
            callback=lambda _r: [self.set_status_ready(), self.update_ui()],
        )
        return "break"

    def on_load_symbols(self, event=None):
        if not self.debugger.is_connected:
            return "break"
        init_dir = self._last_symbol_dir or os.getcwd()
        path = filedialog.askopenfilename(
            parent=self,
            initialdir=init_dir,
            title="Load Debug Symbols (.ELF / .LST / .MAP)",
            filetypes=[
                ("Debug Info", "*.elf *.lst *.map *.sym"),
                ("ELF Executables", "*.elf"),
                ("Listings / Maps", "*.lst *.map *.sym"),
                ("All Files", "*.*"),
            ],
        )
        if not path:
            return "break"
        self._last_symbol_dir = os.path.dirname(os.path.abspath(path))
        ok, msg = self.debugger.load_debug_symbols(path, source_dirs=[self._last_symbol_dir, os.getcwd()])
        if ok:
            self.set_status_success(f"Loaded symbols: {msg}")
        else:
            self.set_status_fail(msg)
        self.update_ui()
        return "break"

    def on_clear_symbols(self, event=None):
        self.debugger.clear_debug_symbols()
        self.set_status_ready()
        self.update_ui()
        return "break"

    def on_label_double_click(self, event=None):
        sel = self.labels_tree.selection()
        if not sel:
            return
        values = self.labels_tree.item(sel[0], "values")
        if not values or len(values) < 2:
            return
        addr_str = str(values[1]).strip().replace("0x", "").replace("0X", "")
        dbg_panel = next((p for p in self.memory_panels if p.is_debug_mode()), None)
        if dbg_panel is None:
            return
        dbg_panel.follow_pc_var.set(False)
        dbg_panel.start_var.set(addr_str.zfill(8))
        self.sync_panel(dbg_panel)
        self.update_ui()

    def on_clear_breakpoints(self):
        if not getattr(self.debugger, "app_loaded", False):
            return
        self.debugger.clear_all_breakpoints()
        self.set_status_success("Cleared all breakpoints.")
        self.update_ui()

    def set_status_ready(self):
        if self.debugger.is_connected:
            app_lbl = self.debugger.loaded_app_path or "Ready"
            self.status_var.set(f"● {self.debugger.port}: Ready ({app_lbl})")
            self.status_label.config(fg=COLOR_READY)
        else:
            self.status_var.set("○ Disconnected")
            self.status_label.config(fg=COLOR_MUTED)

    def set_status_success(self, msg=None):
        if msg:
            self.status_var.set(msg)
        self.status_label.config(fg=COLOR_READY)

    def set_status_fail(self, msg):
        self.status_var.set(f"FAIL: {msg}")
        self.status_label.config(fg="red")

    def update_menu_states(self):
        if not hasattr(self, "debugger") or not hasattr(self, "code_editor"):
            return

        is_conn = bool(self.debugger.is_connected)
        is_loading = bool(getattr(self.debugger, "loading_app", False))
        has_app = is_conn and bool(getattr(self.debugger, "app_loaded", False)) and not is_loading
        is_running = has_app and bool(self.debugger.running_target or self.debugger.running)
        is_anim = has_app and bool(self.animating)
        is_busy = is_running or is_anim or is_loading
        has_code = self.code_editor.has_content()
        has_sel = self.code_editor.has_selection()
        has_clip = self.code_editor.has_clipboard_text()

        can_poke_hw = has_app and not is_busy
        self.code_editor.set_editable(True)
        if hasattr(self, "registers_panel") and self.registers_panel:
            self.registers_panel.set_interactive_state(can_poke_hw)
        if hasattr(self, "stack_panel") and self.stack_panel:
            self.stack_panel.set_interactive_state(can_poke_hw)
        for panel in getattr(self, "memory_panels", []):
            panel.set_interactive_state(can_poke_hw)

        # Files Menu
        self.file_menu.entryconfig(MENU_FILE_OPEN, state=tk.NORMAL)
        self.file_menu.entryconfig(MENU_FILE_SAVE, state=tk.NORMAL if has_code else tk.DISABLED)
        self.file_menu.entryconfig(MENU_FILE_SAVE_AS, state=tk.NORMAL if has_code else tk.DISABLED)
        self.file_menu.entryconfig(MENU_FILE_SAVE_BIN, state=tk.NORMAL if has_code else tk.DISABLED)
        self.file_menu.entryconfig(MENU_FILE_CONSOLE, state=tk.NORMAL if is_conn else tk.DISABLED)

        # Edit Menu
        self.edit_menu.entryconfig(MENU_EDIT_UNDO, state=tk.NORMAL)
        self.edit_menu.entryconfig(MENU_EDIT_REDO, state=tk.NORMAL)
        self.edit_menu.entryconfig(MENU_EDIT_CUT, state=tk.NORMAL if has_sel else tk.DISABLED)
        self.edit_menu.entryconfig(MENU_EDIT_COPY, state=tk.NORMAL if has_sel else tk.DISABLED)
        self.edit_menu.entryconfig(MENU_EDIT_PASTE, state=tk.NORMAL if has_clip else tk.DISABLED)
        self.edit_menu.entryconfig(MENU_EDIT_SELECT_ALL, state=tk.NORMAL if has_code else tk.DISABLED)
        self.edit_menu.entryconfig(MENU_EDIT_CLEAR, state=tk.NORMAL if has_code else tk.DISABLED)

        # Debug Menu
        can_load_app = is_conn and (not is_loading)
        is_rom = has_app and (self.debugger.loaded_app_kind == APP_KIND_ROM)
        can_exec = has_app and (not is_busy)
        can_stop = has_app and (is_running or is_anim)

        self.debug_menu.entryconfig(MENU_DEBUG_LOAD_APP, state=tk.NORMAL if can_load_app else tk.DISABLED)
        self.debug_menu.entryconfig(MENU_DEBUG_ATTACH_ROM, state=tk.NORMAL if can_load_app else tk.DISABLED)
        self.debug_menu.entryconfig(MENU_DEBUG_UNLOAD_APP, state=tk.NORMAL if (has_app and not is_rom) else tk.DISABLED)
        self.debug_menu.entryconfig(MENU_DEBUG_COMPILE, state=tk.NORMAL if (not is_busy and has_code) else tk.DISABLED)
        self.debug_menu.entryconfig(MENU_DEBUG_RUN, state=tk.NORMAL if can_exec else tk.DISABLED)
        self.debug_menu.entryconfig(MENU_DEBUG_STEP_OVER, state=tk.NORMAL if can_exec else tk.DISABLED)
        self.debug_menu.entryconfig(MENU_DEBUG_STEP_INTO, state=tk.NORMAL if can_exec else tk.DISABLED)
        self.debug_menu.entryconfig(MENU_DEBUG_STOP, state=tk.NORMAL if can_stop else tk.DISABLED)
        self.debug_menu.entryconfig(MENU_DEBUG_RESET, state=tk.NORMAL if can_exec else tk.DISABLED)
        self.debug_menu.entryconfig(MENU_DEBUG_ANIMATE, state=tk.NORMAL if (has_app and not is_running and not is_loading) else tk.DISABLED)
        self.debug_menu.entryconfig(MENU_DEBUG_CLEAR_BPS, state=tk.NORMAL if (has_app and bool(self.debugger.breakpoints)) else tk.DISABLED)
        has_syms = bool(self.debugger.debug_symbols.has_data())
        self.debug_menu.entryconfig(MENU_DEBUG_LOAD_SYMBOLS, state=tk.NORMAL if (is_conn and not is_loading) else tk.DISABLED)
        self.debug_menu.entryconfig(MENU_DEBUG_CLEAR_SYMBOLS, state=tk.NORMAL if (is_conn and has_syms) else tk.DISABLED)

        if hasattr(self, "load_app_btn"):
            self.load_app_btn.config(state=tk.NORMAL if can_load_app else tk.DISABLED)
        if hasattr(self, "unload_app_btn"):
            self.unload_app_btn.config(state=tk.NORMAL if (has_app and not is_rom) else tk.DISABLED)
        if hasattr(self, "loaded_app_var"):
            if is_loading:
                self.loaded_app_var.set("Loading...")
                self.loaded_app_label.config(fg=COLOR_WARN)
            elif has_app:
                self.loaded_app_var.set(f"Target: {self.debugger.loaded_app_path}")
                self.loaded_app_label.config(fg=COLOR_ACCENT_BLUE)
            else:
                self.loaded_app_var.set("Not Connected")
                self.loaded_app_label.config(fg=COLOR_MUTED)

        # Target Menu
        self.target_menu.entryconfig(MENU_TARGET_CONNECT, state=tk.NORMAL if not is_conn else tk.DISABLED)
        self.target_menu.entryconfig(MENU_TARGET_DISCONNECT, state=tk.NORMAL if is_conn else tk.DISABLED)
        self.target_menu.entryconfig(MENU_TARGET_PING, state=tk.NORMAL if (is_conn and not is_busy) else tk.DISABLED)
        self.target_menu.entryconfig(MENU_FILE_CONSOLE, state=tk.NORMAL if is_conn else tk.DISABLED)

    def load_file(self, file_path):
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                content = f.read()
            self.code_editor.set_text(content)
            self.current_file = file_path
            self.title(f"iceFUN RV32I SoC Hardware Debugger - {os.path.basename(file_path)}")
            self.debugger.is_dirty = True
        except Exception as e:
            messagebox.showerror("Open File Error", str(e))

    def on_open(self, event=None):
        path = filedialog.askopenfilename(
            filetypes=[("RV32I ASM / C Files", "*.s *.S *.asm *.c *.h"), ("All Files", "*.*")]
        )
        if path:
            self.load_file(path)
        return "break"

    def on_save(self, event=None):
        if self.current_file:
            try:
                with open(self.current_file, "w", encoding="utf-8") as f:
                    f.write(self.code_editor.get_text())
                self.set_status_success(f"Saved {os.path.basename(self.current_file)}")
            except Exception as e:
                self.set_status_fail(str(e))
        else:
            self.on_save_as()
        return "break"

    def on_save_as(self, event=None):
        path = filedialog.asksaveasfilename(
            defaultextension=".s", filetypes=[("RV32I Assembly", "*.s *.asm"), ("C Source", "*.c"), ("All Files", "*.*")]
        )
        if path:
            self.current_file = path
            self.on_save()
            self.title(f"iceFUN RV32I SoC Hardware Debugger - {os.path.basename(path)}")
        return "break"

    def on_save_binary(self, event=None):
        if not self.code_editor.get_text().strip():
            return "break"
        path = filedialog.asksaveasfilename(
            defaultextension=".bin", filetypes=[("Raw Binary", "*.bin"), ("All Files", "*.*")]
        )
        if path:
            try:
                code_bytes, _origin, _entry, _elf = self.debugger.compile_source_local(
                    self.code_editor.get_text(), self.current_file
                )
                with open(path, "wb") as f:
                    f.write(code_bytes)
                self.set_status_success(f"Saved binary to {path} ({len(code_bytes)} bytes)")
            except Exception as e:
                self.set_status_fail(str(e))
                messagebox.showerror("Build Error", str(e))
        return "break"

    def on_exit(self, event=None):
        if self._clear_highlights_timer:
            try:
                self.after_cancel(self._clear_highlights_timer)
            except Exception:
                pass
            self._clear_highlights_timer = None
        if self.console_window and self.console_window.winfo_exists():
            try:
                self.console_window.destroy()
            except Exception:
                pass
        if self.debugger:
            self.debugger.stop()
        self.destroy()

    def on_change_c_compiler_mode(self):
        self.debugger.c_compiler_mode = self.c_compiler_var.get()

    def on_compile(self, event=None):
        if self.animating or not self.code_editor.has_content():
            return "break"
        self.compile_code()
        return "break"

    def _compiler_tag(self):
        used = getattr(self.debugger, "last_compiler_used", "")
        if used == "rv32cc":
            return " [RV32CC]"
        if used == "gcc":
            return " [GCC]"
        if used == "asm":
            return " [ASM]"
        return ""

    def compile_code(self, quiet=False):
        text = self.code_editor.get_text()
        if not text.strip():
            return False

        if not self.debugger.is_connected:
            try:
                code_bytes, origin, entry_pc, _elf = self.debugger.compile_source_local(text, self.current_file)
                self.debugger.memory.write_bytes(origin, code_bytes)
                self.debugger.original_memory.write_bytes(origin, code_bytes)
                self.debugger.current_state.pc = entry_pc
                self.debugger.is_dirty = False
                tag = self._compiler_tag()
                self.set_status_success(
                    f"Built{tag} {len(code_bytes)} B @ 0x{origin:08X} (Offline — connect Target to upload)"
                )
                self.update_ui()
                return True
            except Exception as e:
                self.set_status_fail(str(e))
                if not quiet:
                    messagebox.showerror("Compile / Assemble Error", str(e))
                return False

        self.set_status_success("Compiling / assembling and uploading to User RAM...")
        ranges = self.get_visible_memory_ranges()

        def on_done(_ok):
            pc = self.debugger.app_entry_pc
            for p in self.memory_panels:
                if p.is_debug_mode() and p.follow_pc_var.get():
                    p.start_var.set(f"{pc:08X}")
            tag = self._compiler_tag()
            self.set_status_success(
                f"Uploaded{tag} to User RAM @ 0x{pc:08X} (Halted — F5 Run, F10 Step Over, F11 Step Into)"
            )
            self.update_ui()

        try:
            self.debugger.request_compile(text, source_filename=self.current_file, visible_ranges=ranges, callback=on_done)
        except Exception as e:
            self.set_status_fail(str(e))
            if not quiet:
                messagebox.showerror("Compile / Assemble Error", str(e))
            return False
        return True

    def on_step_over(self, event=None):
        if (
            not self.debugger.is_connected
            or not getattr(self.debugger, "app_loaded", False)
            or self.debugger.running_target
            or self.animating
        ):
            return "break"
        ranges = self.get_visible_memory_ranges()
        self.debugger.request_step_over(visible_ranges=ranges, callback=lambda _r: self.update_ui())
        return "break"

    def on_step_into(self, event=None):
        if (
            not self.debugger.is_connected
            or not getattr(self.debugger, "app_loaded", False)
            or self.debugger.running_target
            or self.animating
        ):
            return "break"
        ranges = self.get_visible_memory_ranges()
        self.debugger.request_step(visible_ranges=ranges, callback=lambda _r: self.update_ui())
        return "break"

    def on_run(self, event=None):
        if (
            not self.debugger.is_connected
            or not getattr(self.debugger, "app_loaded", False)
            or self.debugger.running_target
            or self.animating
        ):
            return "break"
        self.debugger.request_resume(callback=self.on_run_started)
        return "break"

    def on_run_started(self, _ok):
        self.set_status_success(f"Running {self.debugger.loaded_app_path or 'Target'} (12 MHz)")
        self.update_ui()

    def on_target_halted(self):
        self.update_ui()

    def on_console_data(self, data: bytes):
        if self.console_window and self.console_window.winfo_exists():
            self.console_window.append_console_bytes(data)

    def on_stop(self, event=None):
        if (
            not self.debugger.is_connected
            or not getattr(self.debugger, "app_loaded", False)
            or not (self.debugger.running_target or self.debugger.running or self.animating)
        ):
            return "break"
        self.animating = False
        ranges = self.get_visible_memory_ranges()
        self.debugger.request_halt(visible_ranges=ranges, callback=lambda _r: [self.set_status_ready(), self.update_ui()])
        return "break"

    def on_reset(self, event=None):
        if (
            not self.debugger.is_connected
            or not getattr(self.debugger, "app_loaded", False)
            or self.debugger.running_target
            or self.animating
        ):
            return "break"
        ranges = self.get_visible_memory_ranges()
        self.debugger.request_reset(visible_ranges=ranges, callback=lambda _r: [self.set_status_ready(), self.update_ui()])
        return "break"

    def on_animate(self, event=None):
        if not self.debugger.is_connected or not getattr(self.debugger, "app_loaded", False) or self.debugger.running_target:
            return "break"
        if self.animating:
            self.animating = False
            self.set_status_ready()
            self.update_menu_states()
        else:
            self.animating = True
            self.set_status_success("Animating execution (F8 or Shift+F5 to stop)...")
            self.update_menu_states()
            self._animation_loop()
        return "break"

    def _animation_loop(self):
        if not self.animating:
            return
        ranges = self.get_visible_memory_ranges()
        self.debugger.request_step(visible_ranges=ranges, callback=self._on_animate_step_done)

    def _on_animate_step_done(self, _state):
        self.update_ui()
        if self.animating:
            self.after(ANIMATE_INTERVAL_MS, self._animation_loop)

    def on_select_target(self):
        diag = tk.Toplevel(self)
        diag.title("Connect to iceFUN Target")
        diag.geometry("420x230")
        diag.resizable(False, False)
        diag.transient(self)
        diag.grab_set()

        notebook = ttk.Notebook(diag)
        notebook.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        # Tab 1: Serial COM Port
        com_tab = ttk.Frame(notebook)
        notebook.add(com_tab, text="Serial COM Port (COM18)")
        ports = [p.device for p in serial.tools.list_ports.comports()]
        ttk.Label(com_tab, text="Select Hardware COM Port (UART Bridge):").pack(pady=(16, 6))
        cb = ttk.Combobox(com_tab, values=ports, state="readonly", width=26)
        default_com = self.debugger.port or find_default_port()
        if ports:
            cb.set(default_com if default_com in ports else ports[0])
        else:
            cb.set("No COM ports found")
        cb.pack(pady=4)

        def do_conn_com():
            if not ports:
                messagebox.showerror("COM Port", "No serial COM ports found!", parent=diag)
                return
            selected = cb.get()
            diag.destroy()
            self.debugger.request_connect(selected, callback=self.on_connect_done)

        ttk.Button(com_tab, text="Connect Serial", command=do_conn_com).pack(pady=14)

        # Tab 2: TCP Bridge
        tcp_tab = ttk.Frame(notebook)
        notebook.add(tcp_tab, text="TCP Bridge")
        cur_tcp = parse_tcp_target(self.debugger.port)
        host_var = tk.StringVar(value=cur_tcp[0] if cur_tcp else DEFAULT_TCP_HOST)
        port_var = tk.StringVar(value=str(cur_tcp[1] if cur_tcp else DEFAULT_TCP_PORT))

        form = ttk.Frame(tcp_tab)
        form.pack(fill=tk.X, padx=14, pady=14)
        ttk.Label(form, text="Host / IP:").grid(row=0, column=0, sticky=tk.W, pady=4)
        ttk.Entry(form, textvariable=host_var, width=24).grid(row=0, column=1, sticky=tk.EW, padx=6)
        ttk.Label(form, text="TCP Port:").grid(row=1, column=0, sticky=tk.W, pady=4)
        ttk.Entry(form, textvariable=port_var, width=10).grid(row=1, column=1, sticky=tk.W, padx=6)
        form.columnconfigure(1, weight=1)

        def do_conn_tcp():
            host = host_var.get().strip()
            try:
                tcp_p = int(port_var.get().strip())
                if not host or not (1 <= tcp_p <= 65535):
                    raise ValueError()
            except ValueError:
                messagebox.showerror("Invalid Target", "Provide valid host and TCP port (1..65535).", parent=diag)
                return
            diag.destroy()
            self.debugger.request_connect(f"tcp://{host}:{tcp_p}", callback=self.on_connect_done)

        ttk.Button(tcp_tab, text="Connect TCP", command=do_conn_tcp).pack(pady=6)

        if cur_tcp:
            notebook.select(tcp_tab)
        else:
            notebook.select(com_tab)

    def on_connect_done(self, result):
        ok, msg = result if isinstance(result, tuple) else (bool(result), "")
        if ok:
            self.set_status_success(f"Connected to {self.debugger.port}")
        else:
            self.set_status_fail(f"Could not connect: {msg}")
        self.update_ui()

    def on_disconnect_target(self):
        if not self.debugger.is_connected:
            return
        self.animating = False
        self.debugger.request_disconnect(callback=lambda _r: [self.set_status_ready(), self.update_ui()])

    def on_ping_target(self):
        if not self.debugger.is_connected or self.debugger.running_target or self.animating:
            return
        self.debugger.request_ping(
            callback=lambda res: messagebox.showinfo(
                "Ping Test",
                f"Target Response: {res[1] if isinstance(res, tuple) else res}",
                parent=self,
            )
        )

    def on_open_console(self):
        if not self.debugger.is_connected:
            return
        if self.console_window is None or not self.console_window.winfo_exists():
            self.console_window = ConsoleWindow(self)
        else:
            self.console_window.deiconify()
            self.console_window.lift()
            self.console_window.focus_force()

    def clear_modification_highlights(self):
        if hasattr(self, "registers_panel") and self.registers_panel:
            self.registers_panel.clear_modified_highlights()
        if hasattr(self, "stack_panel") and self.stack_panel:
            self.stack_panel.clear_modified_highlights()
        for panel in getattr(self, "memory_panels", []):
            panel.clear_modified_highlights()
        if hasattr(self, "debugger") and self.debugger:
            self.debugger.last_modified_regs.clear()
            self.debugger.last_modified_mem.clear()
        self._clear_highlights_timer = None

    def update_ui(self):
        if not hasattr(self, "debugger") or not hasattr(self, "registers_panel"):
            return

        if self._clear_highlights_timer:
            try:
                self.after_cancel(self._clear_highlights_timer)
            except Exception:
                pass
            self._clear_highlights_timer = None

        state = self.debugger.get_state()
        pc = state.pc

        self.registers_panel.update_display(state, self.debugger.last_modified_regs)

        for item in self.labels_tree.get_children():
            self.labels_tree.delete(item)
        sym_tbl = getattr(self.debugger, "debug_symbols", None)
        if sym_tbl and sym_tbl.has_data():
            for addr, name in sym_tbl.sorted_symbols:
                self.labels_tree.insert("", tk.END, values=(name, f"0x{addr:08X}"))
        else:
            for label, addr in self.debugger.label_to_addr.items():
                self.labels_tree.insert("", tk.END, values=(f"{label}:", f"0x{addr:08X}"))

        if self.stack_panel:
            self.stack_panel.update_display(self.debugger.memory, pc, self.debugger.last_modified_mem)

        for panel in self.memory_panels:
            panel.update_display(self.debugger.memory, pc, self.debugger.last_modified_mem)

        if self.console_window and self.console_window.winfo_exists():
            self.console_window.update_peripherals(state)

        if self.debugger.last_modified_regs or self.debugger.last_modified_mem:
            self._clear_highlights_timer = self.after(HIGHLIGHT_CLEAR_MS, self.clear_modification_highlights)

        self.update_menu_states()
