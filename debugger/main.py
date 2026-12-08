#!/usr/bin/env python3
"""
main.py - Entry point for the iceFUN RV32I SoC Remote Hardware Debugger.

Usage:
  python -m debugger                              # Starts GUI (auto-connects to COM18 if found)
  python -m debugger --port COM18                 # Connect via serial COM port
  python -m debugger --port tcp://127.0.0.1:2323  # Connect via TCP-serial bridge
  python -m debugger --cli [args]                 # Runs CLI commands / REPL
"""

import argparse
import sys

from .constants import BYTE_MASK, DEFAULT_BAUD_RATE, NAME_TO_REG_ID, WORD32_MASK
from .transport import RV32Transport, find_default_port, format_registers, parse_address, run_repl
from .ui import App


def run_gui(port=None, baud=DEFAULT_BAUD_RATE, file=None):
    app = App(port=port, baud=baud, initial_file=file)
    app.mainloop()


def main():
    parser = argparse.ArgumentParser(description="iceFUN RV32I SoC Remote Hardware Debugger")
    parser.add_argument("file", nargs="?", default=None, help="Optional RV32I assembly (.s/.asm) or C (.c) file to open")
    parser.add_argument("--port", default=None, help="Target ('COM18' or 'tcp://host:port'; default auto-detect)")
    parser.add_argument("--baud", type=int, default=DEFAULT_BAUD_RATE, help=f"Baud rate (default {DEFAULT_BAUD_RATE})")
    parser.add_argument("--cli", action="store_true", help="Launch CLI interactive console instead of GUI")
    parser.add_argument("--ping", action="store_true", help="Send ping test ('RV32')")
    parser.add_argument("--status", action="store_true", help="Query CPU status")
    parser.add_argument("--halt", action="store_true", help="Halt target CPU")
    parser.add_argument("--resume", action="store_true", help="Resume target CPU")
    parser.add_argument("--step", type=int, nargs="?", const=1, help="Single-step N instructions")
    parser.add_argument("--reset", nargs="?", const="0", help="Reset CPU to hex address (default 0)")
    parser.add_argument("--peek", nargs="+", help="Peek memory: HEX_ADDR [COUNT]")
    parser.add_argument("--poke", nargs=2, help="Poke memory: HEX_ADDR BYTE_HEX")
    parser.add_argument("--regs", action="store_true", help="Read all 32 RV32I registers + PC")
    parser.add_argument("--setreg", nargs=2, help="Write register: REG_NAME HEX_VAL")

    args = parser.parse_args()
    port = args.port or find_default_port()

    has_cli_cmd = (
        args.cli
        or args.ping
        or args.status
        or args.halt
        or args.resume
        or args.step is not None
        or args.reset is not None
        or args.peek
        or args.poke
        or args.regs
        or args.setreg
    )

    if has_cli_cmd:
        if not port:
            print("[!] No COM port detected. Please specify --port.")
            sys.exit(1)
        t = RV32Transport(port, baud=args.baud)
        try:
            if args.ping:
                ok, msg = t.ping()
                print(f"Ping: {msg} ({'PASS' if ok else 'FAIL'})")
            elif args.status:
                print(t.get_status())
            elif args.halt:
                print(t.halt())
            elif args.resume:
                print(t.resume())
            elif args.step is not None:
                st = None
                for _ in range(args.step):
                    st = t.step()
                print(st)
            elif args.reset is not None:
                print(t.reset_cpu(parse_address(args.reset), halt=True))
            elif args.peek:
                addr = parse_address(args.peek[0])
                cnt = int(args.peek[1]) if len(args.peek) > 1 else 64
                print(t.dump_mem(addr, cnt))
            elif args.poke:
                addr = parse_address(args.poke[0])
                b = int(args.poke[1], 16) & BYTE_MASK
                print(f"0x{t.write_mem(addr, b):02X}")
            elif args.regs:
                print(format_registers(t.read_all_regs(), t.get_status()))
            elif args.setreg:
                rname = args.setreg[0].upper()
                val = int(args.setreg[1], 16) & WORD32_MASK
                if rname == "PC":
                    print(t.set_pc(val))
                elif rname in NAME_TO_REG_ID:
                    print(f"0x{t.write_reg(NAME_TO_REG_ID[rname], val):08X}")
                else:
                    print(f"Unknown register: {rname}")
            elif args.cli:
                run_repl(t)
        finally:
            t.close(detach=True)
    else:
        run_gui(port=port, baud=args.baud, file=args.file)


if __name__ == "__main__":
    main()
