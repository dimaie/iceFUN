#!/usr/bin/env python3
"""
Automated live verification against the iceFUN RV32I monitor on COM18.
"""

import argparse
import sys
import time
import serial


def read_until(ser: serial.Serial, marker: bytes, timeout_s: float = 2.0) -> bytes:
    buf = bytearray()
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        chunk = ser.read(256)
        if chunk:
            buf.extend(chunk)
            if marker in buf:
                return bytes(buf)
    return bytes(buf)


def send_cmd(ser: serial.Serial, cmd: str, wait_marker: bytes = b"rv32> ", timeout_s: float = 2.0) -> str:
    ser.reset_input_buffer()
    ser.write((cmd + "\r").encode("ascii"))
    ser.flush()
    resp = read_until(ser, wait_marker, timeout_s=timeout_s)
    return resp.decode("ascii", errors="replace")


def main() -> int:
    parser = argparse.ArgumentParser(description="Live verification of iceFUN RV32I serial monitor")
    parser.add_argument("-P", "--port", default="COM18", help="iceFUN UART COM port (default: COM18)")
    parser.add_argument("-b", "--baud", type=int, default=115200, help="Baud rate (default: 115200)")
    parser.add_argument("--ihex", default="build/hello_ram.ihex", help="Intel HEX demo file")
    args = parser.parse_args()

    with serial.Serial(args.port, baudrate=args.baud, timeout=0.05) as ser:
        time.sleep(0.1)
        out = send_cmd(ser, "")
        if "rv32> " not in out:
            print(f"No monitor prompt received on {args.port} (got {len(out)} bytes: {out!r}).")
            print("Check onboard PIC USB-UART bridge connection: FPGA uart_tx -> P4, uart_rx -> P5, COM18 @ 115200 8N1.")
            return 2

        print("[1] Prompt OK")

        info_out = send_cmd(ser, "info")
        print(info_out.strip())
        if "RV32" not in info_out:
            print("FAIL: 'info' missing RV32")
            return 1

        send_cmd(ser, "ww 2000 cafebabe")
        rw_out = send_cmd(ser, "rw 2000")
        print(rw_out.strip())
        if "CAFEBABE" not in rw_out:
            print("FAIL: 'rw 2000' missing CAFEBABE")
            return 1

        send_cmd(ser, "led 81422418")

        with open(args.ihex, "r", encoding="ascii") as f:
            lines = [ln.strip() for ln in f if ln.strip()]

        load_out = send_cmd(ser, "load", wait_marker=b"HEX:\r\n")
        print(load_out.strip())
        payload = ("\r".join(lines) + "\r").encode("ascii")
        ser.write(payload)
        ser.flush()
        tail = read_until(ser, b"rv32> ", timeout_s=3.0).decode("ascii", errors="replace")
        print(tail.strip())
        if "Loaded " not in tail:
            print("FAIL: Intel HEX upload failed")
            return 1

        go_out = send_cmd(ser, "g 2000", timeout_s=3.0)
        print(go_out.strip())
        if "Hello from user RAM" not in go_out or "Returned 0x12345678" not in go_out:
            print("FAIL: hello_ram execution check failed")
            return 1

        print("LIVE VERIFICATION PASSED!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
