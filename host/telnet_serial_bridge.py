#!/usr/bin/env python3
"""
Telnet-to-Serial bridge for the iceFUN RV32I Monitor.
Exposes a local TCP Telnet server (default 127.0.0.1:2323) bridged to COM18 @ 115200 8N1,
so any Telnet client (Windows telnet, PuTTY Telnet mode, TeraTerm TCP/IP, nc) can
connect directly to the FPGA monitor.
"""

import argparse
import socket
import sys
import threading
import serial

IAC = 255
DONT = 254
DO = 253
WONT = 252
WILL = 251
SB = 250
SE = 240
ECHO = 1
SGA = 3


def strip_telnet_iac(data: bytes, state: list) -> bytes:
    """Filter Telnet IAC negotiations from client -> serial stream.
    state = [mode] where 0=normal, 1=IAC, 2=IAC+cmd, 3=SB, 4=SB+IAC.
    """
    out = bytearray()
    for b in data:
        m = state[0]
        if m == 0:
            if b == IAC:
                state[0] = 1
            else:
                out.append(b)
        elif m == 1:
            if b == IAC:
                out.append(IAC)
                state[0] = 0
            elif b in (WILL, WONT, DO, DONT):
                state[0] = 2
            elif b == SB:
                state[0] = 3
            else:
                state[0] = 0
        elif m == 2:
            state[0] = 0
        elif m == 3:
            if b == IAC:
                state[0] = 4
        elif m == 4:
            if b == SE:
                state[0] = 0
            elif b != IAC:
                state[0] = 3
    return bytes(out)


def serve_client(conn: socket.socket, ser: serial.Serial) -> None:
    # Request character-at-a-time mode with remote echo (handled by FPGA monitor)
    conn.sendall(bytes([IAC, WILL, ECHO, IAC, WILL, SGA, IAC, DO, SGA]))
    stop_ev = threading.Event()
    iac_state = [0]

    def ser_to_tcp() -> None:
        while not stop_ev.is_set():
            try:
                data = ser.read(256)
                if data:
                    conn.sendall(data)
            except OSError:
                break

    t = threading.Thread(target=ser_to_tcp, daemon=True)
    t.start()

    try:
        while not stop_ev.is_set():
            chunk = conn.recv(1024)
            if not chunk:
                break
            clean = strip_telnet_iac(chunk, iac_state)
            # Telnet NVT CR+NUL -> CR
            clean = clean.replace(b"\r\x00", b"\r")
            if clean:
                ser.write(clean)
                ser.flush()
    except OSError:
        pass
    finally:
        stop_ev.set()
        conn.close()
        t.join(timeout=0.5)


def main() -> int:
    parser = argparse.ArgumentParser(description="Telnet-to-Serial bridge for iceFUN RV32I Monitor")
    parser.add_argument("-P", "--port", default="COM18", help="Serial port (default: COM18)")
    parser.add_argument("-b", "--baud", type=int, default=115200, help="Baud rate (default: 115200)")
    parser.add_argument("--host", default="127.0.0.1", help="TCP bind address (default: 127.0.0.1)")
    parser.add_argument("--tcp-port", type=int, default=2323, help="TCP Telnet port (default: 2323)")
    args = parser.parse_args()

    with serial.Serial(args.port, baudrate=args.baud, timeout=0.05) as ser:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind((args.host, args.tcp_port))
            srv.listen(1)
            print(f"Telnet bridge listening on {args.host}:{args.tcp_port} <-> {args.port} @ {args.baud} 8N1")
            print(f"Connect using: telnet {args.host} {args.tcp_port} (or PuTTY Telnet)")
            while True:
                conn, addr = srv.accept()
                print(f"Client connected from {addr[0]}:{addr[1]}")
                serve_client(conn, ser)
                print("Client disconnected.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
