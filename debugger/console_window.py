"""
console_window.py - Target UART Console & Live iceFUN Hardware Peripherals Window.

Provides a bidirectional UART terminal bridged through `CMD_CONSOLE_IO` (non-intrusive
while debugging) alongside a live visual readout of the iceFUN 4x8 LED Matrix,
RGB LED, Push Buttons, and Cycle/Microsecond Timers.
"""

import tkinter as tk
from tkinter import ttk

from .constants import (
    COLOR_ACCENT_BLUE,
    COLOR_CHARCOAL,
    COLOR_MUTED,
    CONSOLE_POLL_MS,
    FONT_MONO_CODE,
    FONT_UI_BODY_BOLD,
    FONT_UI_SMALL,
    FONT_UI_TITLE,
    MMIO_LED_MATRIX,
    MMIO_RGB_LED,
)


class ConsoleWindow(tk.Toplevel):
    """Target UART Terminal & iceFUN Hardware Peripherals Monitor."""

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.debugger = app.debugger
        self._poll_timer = None
        self._led_ovals = []

        self.title("iceFUN Target UART Console & Peripherals")
        self.geometry("760x560")
        self.minsize(600, 440)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self._build_ui()
        self.update_peripherals(self.debugger.get_state())
        self._schedule_poll()

    def _build_ui(self):
        # --- Top Peripherals Strip ---
        hw_frame = tk.LabelFrame(self, text="iceFUN Hardware Peripherals (Live MMIO)", font=FONT_UI_TITLE, padx=8, pady=6)
        hw_frame.pack(side=tk.TOP, fill=tk.X, padx=10, pady=(8, 4))

        # 4x8 LED Matrix canvas (4 columns x 8 rows)
        led_box = tk.Frame(hw_frame)
        led_box.pack(side=tk.LEFT, padx=(0, 14))
        tk.Label(led_box, text="4x8 LED Matrix", font=FONT_UI_SMALL).pack()
        self.led_canvas = tk.Canvas(led_box, width=84, height=116, bg="#1b1f23", highlightthickness=1)
        self.led_canvas.pack()
        self._led_ovals = []
        for col in range(4):
            col_ovals = []
            for row in range(8):
                x0 = 8 + col * 18
                y0 = 6 + row * 13
                oval = self.led_canvas.create_oval(x0, y0, x0 + 10, y0 + 10, fill="#33383d", outline="#555b62")
                col_ovals.append(oval)
            self._led_ovals.append(col_ovals)

        # RGB + Buttons + Timers + Quick Controls
        info_box = tk.Frame(hw_frame)
        info_box.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        row0 = tk.Frame(info_box)
        row0.pack(fill=tk.X, pady=2)
        tk.Label(row0, text="RGB LED:", font=FONT_UI_BODY_BOLD).pack(side=tk.LEFT)
        self.rgb_swatch = tk.Label(row0, text=" OFF ", bg="#222222", fg="white", width=8, font=FONT_UI_SMALL, relief="ridge")
        self.rgb_swatch.pack(side=tk.LEFT, padx=6)
        for idx, name in enumerate(("Off", "R", "G", "Y", "B", "M", "C", "W")):
            tk.Button(
                row0,
                text=name,
                width=3,
                font=FONT_UI_SMALL,
                command=lambda v=idx: self._set_rgb(v),
            ).pack(side=tk.LEFT, padx=1)

        row1 = tk.Frame(info_box)
        row1.pack(fill=tk.X, pady=4)
        tk.Label(row1, text="Buttons (K4..K1):", font=FONT_UI_BODY_BOLD).pack(side=tk.LEFT)
        self.btn_var = tk.StringVar(value="0000")
        tk.Label(row1, textvariable=self.btn_var, font=FONT_MONO_CODE, fg=COLOR_ACCENT_BLUE).pack(side=tk.LEFT, padx=6)

        row2 = tk.Frame(info_box)
        row2.pack(fill=tk.X, pady=2)
        self.timer_var = tk.StringVar(value="Uptime: 0 us  |  Cycles: 0")
        tk.Label(row2, textvariable=self.timer_var, font=FONT_MONO_CODE, fg=COLOR_CHARCOAL).pack(side=tk.LEFT)

        row3 = tk.Frame(info_box)
        row3.pack(fill=tk.X, pady=(6, 0))
        tk.Label(row3, text="LED Matrix Hex:", font=FONT_UI_SMALL).pack(side=tk.LEFT)
        self.led_hex_var = tk.StringVar(value="00000000")
        tk.Entry(row3, textvariable=self.led_hex_var, width=10, font=FONT_MONO_CODE).pack(side=tk.LEFT, padx=4)
        tk.Button(row3, text="Set LEDs", font=FONT_UI_SMALL, command=self._apply_led_hex).pack(side=tk.LEFT, padx=2)
        tk.Button(row3, text="Clear LEDs", font=FONT_UI_SMALL, command=lambda: self._set_led(0)).pack(side=tk.LEFT, padx=2)

        # --- Console Output ---
        term_frame = tk.LabelFrame(self, text="UART Console (115200 8N1 via Debug Bridge)", font=FONT_UI_TITLE, padx=6, pady=6)
        term_frame.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=10, pady=4)

        txt_wrap = tk.Frame(term_frame)
        txt_wrap.pack(fill=tk.BOTH, expand=True)
        sb = ttk.Scrollbar(txt_wrap, orient="vertical")
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.term_text = tk.Text(
            txt_wrap,
            bg="#0d1117",
            fg="#e6edf3",
            insertbackground="#e6edf3",
            font=FONT_MONO_CODE,
            state=tk.DISABLED,
            wrap="char",
            yscrollcommand=sb.set,
        )
        self.term_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.config(command=self.term_text.yview)

        # --- Input Row ---
        in_row = tk.Frame(term_frame)
        in_row.pack(fill=tk.X, pady=(6, 0))
        tk.Label(in_row, text="Send:", font=FONT_UI_BODY_BOLD).pack(side=tk.LEFT)
        self.input_var = tk.StringVar()
        self.input_entry = tk.Entry(in_row, textvariable=self.input_var, font=FONT_MONO_CODE)
        self.input_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)
        self.input_entry.bind("<Return>", lambda e: self._send_line())

        tk.Button(in_row, text="Send + CR", bg=COLOR_ACCENT_BLUE, fg="white", command=self._send_line).pack(side=tk.LEFT, padx=2)
        tk.Button(in_row, text="Send Ctrl-C", command=lambda: self._send_raw(b"\x03")).pack(side=tk.LEFT, padx=2)
        tk.Button(in_row, text="Poll", command=self._poll_now).pack(side=tk.LEFT, padx=2)
        tk.Button(in_row, text="Clear", command=self._clear_console).pack(side=tk.LEFT, padx=2)

        self.status_var = tk.StringVar(value="Ready")
        tk.Label(self, textvariable=self.status_var, fg=COLOR_MUTED, font=FONT_UI_SMALL, anchor="w").pack(
            side=tk.BOTTOM, fill=tk.X, padx=10, pady=(0, 4)
        )

    def _set_rgb(self, val: int):
        if self.debugger.is_connected and not self.debugger.running_target:
            self.debugger.set_mmio_word(MMIO_RGB_LED, val & 7, callback=lambda _r: self.app.update_ui())

    def _set_led(self, val: int):
        if self.debugger.is_connected and not self.debugger.running_target:
            self.debugger.set_mmio_word(MMIO_LED_MATRIX, val & 0xFFFFFFFF, callback=lambda _r: self.app.update_ui())

    def _apply_led_hex(self):
        try:
            val = int(self.led_hex_var.get().strip(), 16)
            self._set_led(val)
        except ValueError:
            pass

    def update_peripherals(self, state):
        if not state or not self.winfo_exists():
            return
        led = state.led_matrix
        self.led_hex_var.set(f"{led:08X}")
        for col in range(4):
            col_byte = (led >> (col * 8)) & 0xFF
            for row in range(8):
                on = bool((col_byte >> row) & 1)
                color = "#ff3b30" if on else "#33383d"
                self.led_canvas.itemconfig(self._led_ovals[col][row], fill=color)

        rgb = state.rgb_led & 7
        rgb_colors = {
            0: ("OFF", "#222222", "white"),
            1: ("RED", "#dc3545", "white"),
            2: ("GRN", "#28a745", "white"),
            3: ("YEL", "#ffc107", "black"),
            4: ("BLU", "#0d6efd", "white"),
            5: ("MAG", "#d63384", "white"),
            6: ("CYN", "#0dcaf0", "black"),
            7: ("WHT", "#f8f9fa", "black"),
        }
        txt, bg, fg = rgb_colors[rgb]
        self.rgb_swatch.config(text=txt, bg=bg, fg=fg)
        self.btn_var.set(f"{state.buttons:04b} (0x{state.buttons:X})")
        self.timer_var.set(f"Uptime: {state.timer_us:,} us  |  Cycles: {state.timer_cycles:,}")

    def append_console_bytes(self, data: bytes):
        if not data or not self.winfo_exists():
            return
        text = data.decode("ascii", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
        self.term_text.config(state=tk.NORMAL)
        self.term_text.insert(tk.END, text)
        self.term_text.see(tk.END)
        self.term_text.config(state=tk.DISABLED)

    def _send_line(self):
        txt = self.input_var.get()
        self.input_var.set("")
        self._send_raw((txt + "\r").encode("ascii", errors="replace"))

    def _send_raw(self, raw: bytes):
        if not self.debugger.is_connected:
            self.status_var.set("Not connected.")
            return
        self.debugger.request_console_io(tx_bytes=raw)
        self.status_var.set(f"Sent {len(raw)} byte(s)")

    def _poll_now(self):
        if self.debugger.is_connected:
            self.debugger.request_console_io()

    def _clear_console(self):
        self.term_text.config(state=tk.NORMAL)
        self.term_text.delete("1.0", tk.END)
        self.term_text.config(state=tk.DISABLED)

    def _schedule_poll(self):
        self._poll_timer = self.after(CONSOLE_POLL_MS, self._on_poll_tick)

    def _on_poll_tick(self):
        if not self.winfo_exists():
            return
        if self.debugger.is_connected and not self.debugger.running_target:
            # While halted, occasionally poll only if flag was seen; while running, worker already drains on console_tx_avail
            pass
        self._schedule_poll()

    def _on_close(self):
        if self._poll_timer:
            try:
                self.after_cancel(self._poll_timer)
            except Exception:
                pass
            self._poll_timer = None
        self.destroy()
