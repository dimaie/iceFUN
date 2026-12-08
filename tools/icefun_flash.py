#!/usr/bin/env python3
"""
CLI programmer for Devantech iceFUN (Lattice iCE40-HX8K) over USB CDC serial.
Implements the protocol from devantech/iceFUNprog/iceFUNprog.c.
"""

import argparse
import sys
import time
import serial

DONE = 0xB0
GET_VER = 0xB1
RESET_FPGA = 0xB2
ERASE_CHIP = 0xB3
ERASE_64K = 0xB4
PROG_PAGE = 0xB5
READ_PAGE = 0xB6
VERIFY_PAGE = 0xB7
GET_CDONE = 0xB8
RELEASE_FPGA = 0xB9

FLASH_SIZE = 1048576  # 1 MiB


def read_exact(ser: serial.Serial, n: int, timeout_s: float = 5.0) -> bytes:
    buf = bytearray()
    deadline = time.monotonic() + timeout_s
    while len(buf) < n:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"Timed out waiting for {n} bytes (got {len(buf)}: {buf.hex()})")
        chunk = ser.read(n - len(buf))
        if chunk:
            buf.extend(chunk)
    return bytes(buf)


def get_version(ser: serial.Serial) -> int:
    ser.write(bytes([GET_VER]))
    ser.flush()
    resp = read_exact(ser, 2)
    if resp[0] != 38:
        raise RuntimeError(f"Unexpected GET_VER header: {resp[0]} (expected 38), full={resp.hex()}")
    return resp[1]


def reset_fpga(ser: serial.Serial) -> bytes:
    ser.write(bytes([RESET_FPGA]))
    ser.flush()
    return read_exact(ser, 3)


def release_fpga(ser: serial.Serial) -> int:
    ser.write(bytes([RELEASE_FPGA]))
    ser.flush()
    resp = read_exact(ser, 1)
    return resp[0]


def get_cdone(ser: serial.Serial) -> int:
    ser.write(bytes([GET_CDONE]))
    ser.flush()
    resp = read_exact(ser, 1)
    return resp[0]


def parse_offset(text: str) -> int:
    s = text.strip()
    mult = 1
    if s.endswith(("k", "K")):
        mult = 1024
        s = s[:-1]
    elif s.endswith(("m", "M")):
        mult = 1024 * 1024
        s = s[:-1]
    return int(s, 0) * mult


def main() -> int:
    parser = argparse.ArgumentParser(description="Program Devantech iceFUN FPGA board")
    parser.add_argument("bitstream", nargs="?", help="Path to .bin bitstream file")
    parser.add_argument("-P", "--port", default="COM17", help="Serial port (default: COM17)")
    parser.add_argument("-o", "--offset", default="0", help="Flash start offset (supports 0x, k, M)")
    parser.add_argument("--info", action="store_true", help="Query board version without resetting/erasing")
    parser.add_argument("--no-verify", action="store_true", help="Skip flash verification")
    args = parser.parse_args()

    if not args.info and not args.bitstream:
        parser.error("Provide a bitstream file or --info")

    rw_offset = parse_offset(args.offset)

    with serial.Serial(args.port, baudrate=115200, timeout=0.5, write_timeout=2.0) as ser:
        ser.reset_input_buffer()
        ser.reset_output_buffer()

        ver = get_version(ser)
        print(f"iceFUN v{ver} on {args.port}")

        if args.info:
            return 0

        with open(args.bitstream, "rb") as f:
            data = f.read()

        if rw_offset + len(data) > FLASH_SIZE:
            raise ValueError(f"Image size ({rw_offset + len(data)}) exceeds 1 MiB flash")

        flash_id = reset_fpga(ser)
        print(f"Flash ID: {flash_id[0]:02X} {flash_id[1]:02X} {flash_id[2]:02X}")

        # Pad to 256-byte page boundary with 0xFF
        padded_len = (len(data) + 255) & ~255
        buf = data + b"\xFF" * (padded_len - len(data))

        start_sector = rw_offset >> 16
        end_sector = ((rw_offset + len(data) - 1) >> 16) + 1 if len(data) > 0 else start_sector
        for sector in range(start_sector, end_sector):
            print(f"Erasing 64k sector {sector:02X}0000...")
            ser.write(bytes([ERASE_64K, sector]))
            ser.flush()
            read_exact(ser, 1, timeout_s=10.0)

        print(f"Programming {len(data)} bytes ({padded_len // 256} pages)...", end="", flush=True)
        for idx in range(0, padded_len, 256):
            addr = rw_offset + idx
            pkt = bytes([PROG_PAGE, (addr >> 16) & 0xFF, (addr >> 8) & 0xFF, addr & 0xFF]) + buf[idx:idx + 256]
            ser.write(pkt)
            ser.flush()
            resp = read_exact(ser, 4, timeout_s=5.0)
            if resp[0] != 0:
                print()
                raise RuntimeError(
                    f"Program failed near {addr:06X}: offset={resp[1]}, expected={resp[2]:02X}, read={resp[3]:02X}"
                )
            if ((idx // 256) % 10) == 9:
                print(".", end="", flush=True)
        print(" OK")

        if not args.no_verify:
            print("Verifying...", end="", flush=True)
            for idx in range(0, padded_len, 256):
                addr = rw_offset + idx
                pkt = bytes([VERIFY_PAGE, (addr >> 16) & 0xFF, (addr >> 8) & 0xFF, addr & 0xFF]) + buf[idx:idx + 256]
                ser.write(pkt)
                ser.flush()
                resp = read_exact(ser, 4, timeout_s=5.0)
                if resp[0] != 0:
                    print()
                    raise RuntimeError(
                        f"Verify failed near {addr:06X}: offset={resp[1]}, expected={resp[2]:02X}, read={resp[3]:02X}"
                    )
                if ((idx // 256) % 10) == 9:
                    print(".", end="", flush=True)
            print(" OK")

        rel = release_fpga(ser)
        print(f"Released FPGA (status=0x{rel:02X}). Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
