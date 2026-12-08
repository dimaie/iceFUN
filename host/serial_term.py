#!/usr/bin/env python3
"""
Interactive Windows serial terminal for the iceFUN RV32I Monitor,
with optional Intel HEX upload support.
"""

import argparse
import msvcrt
import sys
import threading
import time
import serial


def upload_ihex(ser: serial.Serial, path: str) -> None:
    with open(path, "r", encoding="ascii") as f:
        lines = [ln.strip() for ln in f if ln.strip()]

    ser.reset_input_buffer()
    ser.write(b"\rload\r")
    ser.flush()
    time.sleep(0.15)
    while ser.in_waiting:
        sys.stdout.write(ser.read(ser.in_waiting).decode("ascii", errors="replace"))
    sys.stdout.flush()

    for ln in lines:
        ser.write((ln + "\r").encode("ascii"))
        ser.flush()
        time.sleep(0.015)
        while ser.in_waiting:
            sys.stdout.write(ser.read(ser.in_waiting).decode("ascii", errors="replace"))
            sys.stdout.flush()

    time.sleep(0.15)
    while ser.in_waiting:
        sys.stdout.write(ser.read(ser.in_waiting).decode("ascii", errors="replace"))
    sys.stdout.flush()


def main() -> int:
    parser = argparse.ArgumentParser(description="Serial terminal for iceFUN RV32I Monitor")
    parser.add_argument("-P", "--port", default="COM18", help="Serial port (default: COM18)")
    parser.add_argument("-b", "--baud", type=int, default=115200, help="Baud rate (default: 115200)")
    parser.add_argument("--send-hex", help="Upload an Intel HEX file via monitor 'load' command and exit")
    args = parser.parse_args()

    with serial.Serial(args.port, baudrate=args.baud, timeout=0.05) as ser:
        if args.send_hex:
            upload_ihex(ser, args.send_hex)
            return 0

        print(f"Connected to {args.port} at {args.baud} 8N1. Press Ctrl-] to exit.")
        stop_ev = threading.Event()

        def reader() -> None:
            while not stop_ev.is_set():
                data = ser.read(256)
                if data:
                    sys.stdout.write(data.decode("ascii", errors="replace"))
                    sys.stdout.flush()

        t = threading.Thread(target=reader, daemon=True)
        t.start()

        try:
            while True:
                if msvcrt.kbhit():
                    ch = msvcrt.getch()
                    if ch == b"\x1d":  # Ctrl-]
                        break
                    if ch in (b"\x00", b"\xe0"):
                        _ = msvcrt.getch()  # discard extended key code
                        continue
                    ser.write(ch)
                    ser.flush()
                else:
                    time.sleep(0.01)
        except KeyboardInterrupt:
            pass
        finally:
            stop_ev.set()
            t.join(timeout=0.5)
    print("\nDisconnected.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
