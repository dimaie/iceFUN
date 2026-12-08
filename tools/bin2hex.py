#!/usr/bin/env python3
"""
Convert a little-endian raw .bin image into a 32-bit word Verilog $readmemh .hex file.
"""

import argparse
import struct
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description="Convert raw binary to 32-bit Verilog hex")
    parser.add_argument("input_bin", help="Input .bin file")
    parser.add_argument("output_hex", help="Output .hex file")
    parser.add_argument("--words", type=int, default=2048, help="Target word count (default: 2048 = 8 KiB)")
    args = parser.parse_args()

    with open(args.input_bin, "rb") as f:
        data = f.read()

    max_bytes = args.words * 4
    if len(data) > max_bytes:
        print(f"ERROR: {args.input_bin} is {len(data)} bytes, exceeds ROM capacity {max_bytes} bytes", file=sys.stderr)
        return 1

    padded = data + b"\x00" * (max_bytes - len(data))
    with open(args.output_hex, "w", encoding="ascii", newline="\n") as out:
        for i in range(0, max_bytes, 4):
            (word,) = struct.unpack_from("<I", padded, i)
            out.write(f"{word:08x}\n")

    print(f"Wrote {args.output_hex}: {len(data)} / {max_bytes} bytes ({len(data) * 100.0 / max_bytes:.1f}% full)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
