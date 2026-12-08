#!/usr/bin/env python3
"""
transport.py - Hardware UART & TCP Transport Driver for the iceFUN RV32I SoC.

Communicates with `debug_transport_uart` / `debug_core` over COM18 (115200 8N1) or a
TCP-to-Serial bridge (`tcp://127.0.0.1:2323`), using 6-byte MSB-first command/status
packets and 256-byte wire-speed burst streaming.
"""

import re
import socket
import time
import serial
import serial.tools.list_ports

from .constants import (
    ABI_REG_NAMES,
    BURST_MAX_CHUNK,
    BURST_MIN_COUNT,
    BYTE_MASK,
    CMD_CONSOLE_IO,
    CMD_DETACH,
    CMD_HALT,
    CMD_PING,
    CMD_READ_BLOCK,
    CMD_READ_MEM,
    CMD_READ_REG,
    CMD_RESET_CPU,
    CMD_RESUME,
    CMD_SET_BP,
    CMD_SET_PC,
    CMD_STATUS,
    CMD_STEP,
    CMD_WRITE_BLOCK,
    CMD_WRITE_MEM,
    CMD_WRITE_REG,
    DEFAULT_BAUD_RATE,
    DEFAULT_SERIAL_TIMEOUT_SEC,
    DEFAULT_TCP_PORT,
    DETACH_ACK_WORD,
    MAGIC_WAKE_BYTES,
    NAME_TO_REG_ID,
    PACKET_SIZE_BYTES,
    PING_SIGNATURE_DISPLAY,
    PING_SIGNATURE_WORD,
    REG_ID_INSTR,
    REG_ID_PC,
    SERIAL_BUFFER_SIZE,
    SERIAL_CONNECT_SETTLE_SEC,
    STATUS_FLAG_BP_HIT,
    STATUS_FLAG_CONSOLE_TX,
    STATUS_FLAG_EBREAK_HIT,
    STATUS_FLAG_HALTED,
    STATUS_FLAG_STEP_DONE,
    TCP_CONNECT_TIMEOUT_SEC,
    USB_SERIAL_KEYWORDS,
    WORD32_MASK,
    X_REG_NAMES,
)


def parse_tcp_target(target):
    """Parse 'tcp://host[:port]' or 'host:port' into (host, port), or return None for COM ports."""
    if not target:
        return None
    s = str(target).strip()
    if s.lower().startswith("tcp://"):
        rest = s[6:].strip()
        if "/" in rest:
            rest = rest.split("/", 1)[0]
        if not rest:
            return None
        if ":" in rest:
            host, port_str = rest.rsplit(":", 1)
            if not host or not port_str.isdigit():
                return None
            port = int(port_str)
            return (host, port) if (1 <= port <= 65535) else None
        return rest, DEFAULT_TCP_PORT

    if ":" in s:
        host, port_str = s.rsplit(":", 1)
        if host and port_str.isdigit():
            port = int(port_str)
            if 1 <= port <= 65535:
                return host, port
    return None


class _TCPStreamAdapter:
    """pyserial-compatible stream wrapper around a TCP socket with TCP_NODELAY."""

    def __init__(self, host, port, timeout=DEFAULT_SERIAL_TIMEOUT_SEC, connect_timeout=TCP_CONNECT_TIMEOUT_SEC):
        self.host = host
        self.port = int(port)
        self._timeout = timeout
        self._rx_buf = bytearray()
        self._sock = socket.create_connection((self.host, self.port), timeout=connect_timeout)
        self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        self._closed = False

    @property
    def is_open(self):
        return (not self._closed) and (self._sock is not None)

    @property
    def timeout(self):
        return self._timeout

    @timeout.setter
    def timeout(self, value):
        self._timeout = value

    def _drain_nonblocking(self):
        if not self.is_open:
            return
        self._sock.settimeout(0.0)
        try:
            while True:
                chunk = self._sock.recv(4096)
                if not chunk:
                    self.close()
                    break
                self._rx_buf.extend(chunk)
        except (BlockingIOError, socket.timeout, OSError):
            pass

    @property
    def in_waiting(self):
        self._drain_nonblocking()
        return len(self._rx_buf)

    def reset_input_buffer(self):
        self._drain_nonblocking()
        self._rx_buf.clear()

    def reset_output_buffer(self):
        pass

    def write(self, data):
        if not self.is_open:
            raise OSError("TCP transport is closed")
        self._sock.settimeout(self._timeout if self._timeout is not None else TCP_CONNECT_TIMEOUT_SEC)
        self._sock.sendall(data)
        return len(data)

    def read(self, size=1):
        if size <= 0:
            return b""
        if not self.is_open and not self._rx_buf:
            return b""
        deadline = None if self._timeout is None else (time.monotonic() + self._timeout)
        while len(self._rx_buf) < size and self.is_open:
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                self._sock.settimeout(rem)
            else:
                self._sock.settimeout(None)
            try:
                chunk = self._sock.recv(max(4096, size - len(self._rx_buf)))
            except (socket.timeout, TimeoutError):
                break
            if not chunk:
                self.close()
                break
            self._rx_buf.extend(chunk)
        take = min(size, len(self._rx_buf))
        out = bytes(self._rx_buf[:take])
        del self._rx_buf[:take]
        return out

    def close(self):
        self._closed = True
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None


def _com_num(dev: str) -> int:
    m = re.search(r"(\d+)$", dev or "")
    return int(m.group(1)) if m else -1


def find_default_port():
    """Finds the iceFUN FPGA UART COM port (preferring COM18 on Dual-CDC boards)."""
    ports = list(serial.tools.list_ports.comports())
    if not ports:
        return None
    for p in ports:
        if p.device.upper() == "COM18":
            return p.device
    usb_ports = [p for p in ports if any(kw in (p.description or "").lower() for kw in USB_SERIAL_KEYWORDS)]
    if usb_ports:
        # On iceFUN Dual-CDC, the higher COM number is the UART bridge interface
        usb_ports.sort(key=lambda p: _com_num(p.device), reverse=True)
        return usb_ports[0].device
    return ports[0].device


class RV32Transport:
    """Manages 6-byte packet exchange and 256-byte burst streaming with the iceFUN RV32I debug core."""

    def __init__(self, port, baud=DEFAULT_BAUD_RATE, timeout=DEFAULT_SERIAL_TIMEOUT_SEC, stream=None):
        self.port_name = port
        self.baud = baud
        self.timeout = timeout
        self.ser = stream
        self.supports_burst = None
        if self.ser is None:
            self.connect()
        else:
            self._wake_debug_core()

    def connect(self):
        if self.ser and self.ser.is_open:
            self.ser.close()
        tcp = parse_tcp_target(self.port_name)
        if tcp is not None:
            host, tcp_port = tcp
            self.ser = _TCPStreamAdapter(host, tcp_port, timeout=self.timeout)
        else:
            self.ser = serial.Serial(self.port_name, self.baud, timeout=self.timeout)
            if hasattr(self.ser, "set_buffer_size"):
                try:
                    self.ser.set_buffer_size(rx_size=SERIAL_BUFFER_SIZE, tx_size=SERIAL_BUFFER_SIZE)
                except Exception:
                    pass
            time.sleep(SERIAL_CONNECT_SETTLE_SEC)
        self.ser.reset_input_buffer()
        self.ser.reset_output_buffer()
        self.supports_burst = None
        self._wake_debug_core()

    def _wake_debug_core(self):
        """Ensures the FPGA UART mux is in debug mode (sending non-ASCII magic sequence if needed)."""
        if not self.is_open():
            return False
        ok, _ = self.ping()
        if ok:
            return True
        try:
            self.ser.reset_input_buffer()
            self.ser.write(MAGIC_WAKE_BYTES)
            if hasattr(self.ser, "flush"):
                self.ser.flush()
            rx = self.ser.read(PACKET_SIZE_BYTES)
            if len(rx) == PACKET_SIZE_BYTES:
                word = int.from_bytes(rx[2:6], "big")
                if word == PING_SIGNATURE_WORD:
                    return True
        except Exception:
            pass
        ok, _ = self.ping()
        return ok

    def close(self, detach=True):
        if self.ser and self.ser.is_open:
            if detach:
                try:
                    self.detach()
                except Exception:
                    pass
            try:
                self.ser.close()
            except Exception:
                pass
            self.ser = None

    def is_open(self):
        return self.ser is not None and self.ser.is_open

    def exchange_packet(self, cmd_byte, arg_byte=0x00, word=0x00000000):
        """Sends a 6-byte MSB-first command packet and returns `(flags, r_arg, r_word)` or `None`."""
        if not self.is_open():
            return None
        tx = bytes([
            cmd_byte & BYTE_MASK,
            arg_byte & BYTE_MASK,
            (word >> 24) & BYTE_MASK,
            (word >> 16) & BYTE_MASK,
            (word >> 8) & BYTE_MASK,
            word & BYTE_MASK,
        ])
        for _attempt in range(2):
            try:
                if self.ser.in_waiting:
                    self.ser.reset_input_buffer()
                self.ser.write(tx)
                if hasattr(self.ser, "flush"):
                    self.ser.flush()
                rx = self.ser.read(PACKET_SIZE_BYTES)
                if len(rx) == PACKET_SIZE_BYTES:
                    return rx[0], rx[1], int.from_bytes(rx[2:6], "big")
            except Exception:
                pass
        return None

    @staticmethod
    def _parse_status(resp):
        if not resp:
            return None
        flags, arg, pc = resp
        return {
            "halted": bool(flags & STATUS_FLAG_HALTED),
            "step_done": bool(flags & STATUS_FLAG_STEP_DONE),
            "bp_hit": bool(flags & STATUS_FLAG_BP_HIT),
            "ebreak_hit": bool(flags & STATUS_FLAG_EBREAK_HIT),
            "console_tx_avail": bool(flags & STATUS_FLAG_CONSOLE_TX),
            "flags": flags,
            "arg": arg,
            "pc": pc & WORD32_MASK,
        }

    def ping(self):
        resp = self.exchange_packet(CMD_PING)
        if not resp:
            return False, "TIMEOUT"
        _flags, _arg, word = resp
        if word == PING_SIGNATURE_WORD:
            return True, PING_SIGNATURE_DISPLAY
        return False, f"0x{word:08X}"

    def get_status(self):
        return self._parse_status(self.exchange_packet(CMD_STATUS))

    def halt(self):
        resp = self.exchange_packet(CMD_HALT)
        if not resp:
            return None
        return self._parse_status(resp)

    def resume(self):
        return self._parse_status(self.exchange_packet(CMD_RESUME))

    def step(self):
        return self._parse_status(self.exchange_packet(CMD_STEP))

    def set_pc(self, addr):
        return self._parse_status(self.exchange_packet(CMD_SET_PC, 0x00, addr & 0xFFFFFFFC))

    def reset_cpu(self, addr=0x00000000, halt=True):
        arg = 0x01 if halt else 0x00
        return self._parse_status(self.exchange_packet(CMD_RESET_CPU, arg, addr & 0xFFFFFFFC))

    def set_hw_bp(self, slot, addr, enable=True):
        arg = (0x80 if enable else 0x00) | (slot & 0x03)
        resp = self.exchange_packet(CMD_SET_BP, arg, addr & 0xFFFFFFFC)
        return resp is not None

    def detach(self):
        resp = self.exchange_packet(CMD_DETACH)
        if not resp:
            return False
        return resp[2] == DETACH_ACK_WORD

    def console_io(self, tx_byte=None):
        """Polls captured console TX bytes (up to 4 per packet) and optionally injects 1 RX byte."""
        arg = 0x01 if tx_byte is not None else 0x00
        word = (tx_byte & BYTE_MASK) if tx_byte is not None else 0
        resp = self.exchange_packet(CMD_CONSOLE_IO, arg, word)
        if not resp:
            return None
        flags, cnt, packed = resp
        cnt = min(4, cnt)
        raw = packed.to_bytes(4, "big")[:cnt]
        return flags, raw

    def read_reg(self, reg_id):
        resp = self.exchange_packet(CMD_READ_REG, reg_id & BYTE_MASK, 0)
        if not resp:
            return None
        if resp[1] != (reg_id & BYTE_MASK):
            if self.ser and self.ser.in_waiting:
                self.ser.reset_input_buffer()
            resp = self.exchange_packet(CMD_READ_REG, reg_id & BYTE_MASK, 0)
            if not resp or resp[1] != (reg_id & BYTE_MASK):
                return None
        return resp[2] & WORD32_MASK

    def write_reg(self, reg_id, val):
        v = val & WORD32_MASK
        resp = self.exchange_packet(CMD_WRITE_REG, reg_id & BYTE_MASK, v)
        if not resp:
            return None
        if resp[1] != (reg_id & BYTE_MASK):
            if self.ser and self.ser.in_waiting:
                self.ser.reset_input_buffer()
            resp = self.exchange_packet(CMD_WRITE_REG, reg_id & BYTE_MASK, v)
            if not resp or resp[1] != (reg_id & BYTE_MASK):
                return None
        return resp[2] & WORD32_MASK

    def read_all_regs(self):
        """Reads all 32 RV32I registers plus PC and INSTR."""
        regs = {}
        for idx in range(32):
            val = 0 if idx == 0 else self.read_reg(idx)
            if val is None:
                return None
            regs[X_REG_NAMES[idx]] = val
            regs[ABI_REG_NAMES[idx]] = val
        pc_val = self.read_reg(REG_ID_PC)
        instr_val = self.read_reg(REG_ID_INSTR)
        if pc_val is None or instr_val is None:
            return None
        regs["PC"] = pc_val
        regs["INSTR"] = instr_val
        return regs

    def read_mem(self, addr):
        resp = self.exchange_packet(CMD_READ_MEM, 0x00, addr & WORD32_MASK)
        if not resp:
            return None
        return resp[2] & BYTE_MASK

    def write_mem(self, addr, val):
        resp = self.exchange_packet(CMD_WRITE_MEM, val & BYTE_MASK, addr & WORD32_MASK)
        if not resp:
            return None
        return resp[2] & BYTE_MASK

    def read_mem_word(self, addr):
        blk = self.read_mem_block(addr & 0xFFFFFFFC, 4)
        if not blk or len(blk) < 4:
            return None
        return int.from_bytes(blk[:4], "little")

    def write_mem_word(self, addr, val):
        data = (val & WORD32_MASK).to_bytes(4, "little")
        return self.write_mem_block(addr & 0xFFFFFFFC, data) == 4

    def read_mem_block(self, start_addr, count):
        """Reads `count` bytes using 256-byte burst CMD_READ_BLOCK with single-byte fallback."""
        if count <= 0:
            return bytearray()

        if self.supports_burst is not False and count >= BURST_MIN_COUNT and self.is_open():
            data = bytearray()
            curr_addr = start_addr & WORD32_MASK
            remaining = count
            success = True

            while remaining > 0:
                chunk_len = min(remaining, BURST_MAX_CHUNK)
                len_arg = 0 if chunk_len == BURST_MAX_CHUNK else chunk_len
                tx = bytes([
                    CMD_READ_BLOCK,
                    len_arg,
                    (curr_addr >> 24) & BYTE_MASK,
                    (curr_addr >> 16) & BYTE_MASK,
                    (curr_addr >> 8) & BYTE_MASK,
                    curr_addr & BYTE_MASK,
                ])
                try:
                    if self.ser.in_waiting:
                        self.ser.reset_input_buffer()
                    self.ser.write(tx)
                    if hasattr(self.ser, "flush"):
                        self.ser.flush()
                    hdr = self.ser.read(PACKET_SIZE_BYTES)
                    if len(hdr) != PACKET_SIZE_BYTES or not (hdr[0] & STATUS_FLAG_HALTED) or hdr[1] != len_arg:
                        self.supports_burst = False
                        success = False
                        break
                    self.supports_burst = True
                    payload = self.ser.read(chunk_len)
                    if len(payload) != chunk_len:
                        success = False
                        break
                    data.extend(payload)
                    curr_addr = (curr_addr + chunk_len) & WORD32_MASK
                    remaining -= chunk_len
                except Exception:
                    success = False
                    break

            if success:
                return data

        # Single-byte fallback
        data = bytearray()
        for off in range(count):
            b = self.read_mem((start_addr + off) & WORD32_MASK)
            if b is None:
                return None
            data.append(b)
        return data

    def write_mem_block(self, start_addr, data):
        """Writes `data` bytes using 256-byte burst CMD_WRITE_BLOCK with single-byte fallback."""
        if not data:
            return 0
        total = len(data)

        if self.supports_burst is not False and total >= BURST_MIN_COUNT and self.is_open():
            curr_addr = start_addr & WORD32_MASK
            offset = 0
            success = True

            while offset < total:
                chunk_len = min(total - offset, BURST_MAX_CHUNK)
                len_arg = 0 if chunk_len == BURST_MAX_CHUNK else chunk_len
                chunk = bytes(data[offset : offset + chunk_len])
                tx_hdr = bytes([
                    CMD_WRITE_BLOCK,
                    len_arg,
                    (curr_addr >> 24) & BYTE_MASK,
                    (curr_addr >> 16) & BYTE_MASK,
                    (curr_addr >> 8) & BYTE_MASK,
                    curr_addr & BYTE_MASK,
                ])
                try:
                    if self.ser.in_waiting:
                        self.ser.reset_input_buffer()
                    self.ser.write(tx_hdr + chunk)
                    if hasattr(self.ser, "flush"):
                        self.ser.flush()
                    ack = self.ser.read(PACKET_SIZE_BYTES)
                    if len(ack) != PACKET_SIZE_BYTES or not (ack[0] & STATUS_FLAG_HALTED) or ack[1] != len_arg:
                        self.supports_burst = False
                        success = False
                        break
                    self.supports_burst = True
                    curr_addr = (curr_addr + chunk_len) & WORD32_MASK
                    offset += chunk_len
                except Exception:
                    success = False
                    break

            if success:
                return total

        written = 0
        for i, b in enumerate(data):
            if self.write_mem((start_addr + i) & WORD32_MASK, b) is None:
                return written
            written += 1
        return written

    def dump_mem(self, start_addr, count=64):
        """Reads and formats memory block in standard 16-byte hex/ASCII dump format."""
        blk = self.read_mem_block(start_addr, count)
        if blk is None:
            return "[!] Memory read failed"
        lines = []
        for off in range(0, len(blk), 16):
            row = blk[off : off + 16]
            addr = (start_addr + off) & WORD32_MASK
            hex_str = " ".join(f"{b:02X}" for b in row)
            ascii_str = "".join(chr(b) if 32 <= b <= 126 else "." for b in row)
            lines.append(f"{addr:08X}:  {hex_str:<47s}  |{ascii_str}|")
        return "\n".join(lines)


def format_registers(regs, status=None):
    if not regs:
        return "[!] Failed to read CPU registers"
    pc = status.get("pc", regs.get("PC", 0)) if status else regs.get("PC", 0)
    instr = regs.get("INSTR", 0)
    lines = [f"  PC: {pc:08X}   INSTR: {instr:08X}"]
    for row in range(8):
        cols = []
        for col in range(4):
            idx = row + col * 8
            abi = ABI_REG_NAMES[idx]
            val = regs.get(abi, regs.get(X_REG_NAMES[idx], 0))
            cols.append(f"{abi:<4s}({X_REG_NAMES[idx]:<3s}): {val:08X}")
        lines.append("  " + "  ".join(cols))
    return "\n".join(lines)


def parse_address(addr_str):
    s = str(addr_str).strip()
    if s.lower().startswith("0x"):
        s = s[2:]
    return int(s, 16) & WORD32_MASK


def run_repl(transport):
    """Interactive command-line debug console for iceFUN RV32I."""
    print("=" * 68)
    print("iceFUN RV32I Hardware Debug Console (Type 'help' for commands)")
    print("=" * 68)
    while True:
        try:
            line = input("rv32-dbg> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue
        parts = line.split()
        cmd = parts[0].lower()

        if cmd in ("quit", "exit", "q"):
            break
        elif cmd in ("help", "?"):
            print("Commands: ping | status | halt | resume | step [n] | reset [addr] |")
            print("          regs | setreg <name> <hex> | setpc <hex> |")
            print("          peek <hex> [len] | poke <hex> <byte_hex> | bp <slot> <hex|off> | quit")
        elif cmd == "ping":
            ok, msg = transport.ping()
            print(f"Ping: {msg} ({'PASS' if ok else 'FAIL'})")
        elif cmd == "status":
            print(transport.get_status())
        elif cmd == "halt":
            print(transport.halt())
        elif cmd == "resume":
            print(transport.resume())
        elif cmd == "step":
            n = int(parts[1]) if len(parts) > 1 else 1
            st = None
            for _ in range(n):
                st = transport.step()
            print(st)
        elif cmd == "reset":
            addr = parse_address(parts[1]) if len(parts) > 1 else 0
            print(transport.reset_cpu(addr, halt=True))
        elif cmd == "regs":
            print(format_registers(transport.read_all_regs(), transport.get_status()))
        elif cmd == "setreg" and len(parts) == 3:
            rname = parts[1].upper()
            val = int(parts[2], 16) & WORD32_MASK
            if rname in NAME_TO_REG_ID:
                print(f"0x{transport.write_reg(NAME_TO_REG_ID[rname], val):08X}")
            else:
                print(f"Unknown register: {rname}")
        elif cmd == "setpc" and len(parts) == 2:
            print(transport.set_pc(parse_address(parts[1])))
        elif cmd == "peek" and len(parts) >= 2:
            addr = parse_address(parts[1])
            cnt = int(parts[2]) if len(parts) > 2 else 64
            print(transport.dump_mem(addr, cnt))
        elif cmd == "poke" and len(parts) == 3:
            addr = parse_address(parts[1])
            val = int(parts[2], 16) & BYTE_MASK
            print(f"0x{transport.write_mem(addr, val):02X}")
        elif cmd == "bp" and len(parts) == 3:
            slot = int(parts[1]) & 0x03
            if parts[2].lower() == "off":
                print("OK" if transport.set_hw_bp(slot, 0, enable=False) else "FAIL")
            else:
                addr = parse_address(parts[2])
                print("OK" if transport.set_hw_bp(slot, addr, enable=True) else "FAIL")
        else:
            print("Unknown command. Type 'help'.")
