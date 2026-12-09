"""
debug_symbols.py - ELF32 RISC-V, DWARF Line, .LST, .MAP, and Intel HEX Loaders.

Supports:
  - Pure-Python ELF32 RISC-V symbol table (.symtab/.strtab) and PT_LOAD image extraction
  - DWARF source line mapping via bundled `riscv-none-elf-objdump -d -l` (optional)
  - Disassembly listing (.lst) and linker/nm (.map / .sym) parsers
  - Intel HEX (.ihex / .hex) parser for Load Program and offline inspection
"""

from bisect import bisect_right
import os
import re
import struct
import subprocess
import tempfile
from typing import Dict, List, Optional, Tuple

from .constants import WORD32_MASK
from .rv32i_assembler import find_riscv_tool

_LST_FUNC_RE = re.compile(r"^([0-9A-Fa-f]{8})\s+<([^>]+)>:\s*$")
_LST_INSN_RE = re.compile(r"^\s*([0-9A-Fa-f]+):\s+[0-9A-Fa-f]{4,8}\s+")
_LST_SRC_RE = re.compile(r"^([^:\s][^:]*):(\d+)(?:\s.*)?$")
_MAP_SYM_RE = re.compile(r"^\s*(?:0x)?([0-9A-Fa-f]{4,8})\s+[A-Za-z]?\s*([A-Za-z_.][A-Za-z0-9_$.]*)\s*$")
_OBJDUMP_FILE_LINE_RE = re.compile(r"^(.+?):(\d+)(?:\s+\(discriminator \d+\))?$")


def parse_ihex(text: str) -> Tuple[List[Tuple[int, bytes]], Optional[int]]:
    """Parses Intel HEX text into coalesced `(base_addr, data_bytes)` segments and optional `entry_pc`."""
    mem_bytes: Dict[int, int] = {}
    upper_addr = 0
    entry_pc: Optional[int] = None

    for line_no, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        if not line.startswith(":"):
            continue
        if len(line) < 11 or ((len(line) - 1) & 1) != 0:
            raise ValueError(f"Intel HEX line {line_no}: malformed record length")
        try:
            raw_rec = bytes.fromhex(line[1:])
        except ValueError as e:
            raise ValueError(f"Intel HEX line {line_no}: invalid hex") from e

        if (sum(raw_rec) & 0xFF) != 0:
            raise ValueError(f"Intel HEX line {line_no}: checksum mismatch")

        count = raw_rec[0]
        addr16 = (raw_rec[1] << 8) | raw_rec[2]
        rtype = raw_rec[3]
        data = raw_rec[4:-1]
        if len(data) != count:
            raise ValueError(f"Intel HEX line {line_no}: byte count mismatch")

        if rtype == 0x00:
            base = (upper_addr + addr16) & WORD32_MASK
            for i, b in enumerate(data):
                mem_bytes[(base + i) & WORD32_MASK] = b
        elif rtype == 0x01:
            break
        elif rtype == 0x02 and count == 2:
            upper_addr = ((data[0] << 8) | data[1]) << 4
        elif rtype == 0x04 and count == 2:
            upper_addr = ((data[0] << 8) | data[1]) << 16
        elif rtype == 0x03 and count == 4:
            cs = (data[0] << 8) | data[1]
            ip = (data[2] << 8) | data[3]
            entry_pc = ((cs << 4) + ip) & WORD32_MASK
        elif rtype == 0x05 and count == 4:
            entry_pc = int.from_bytes(data, "big") & WORD32_MASK

    if not mem_bytes:
        return [], entry_pc

    addrs = sorted(mem_bytes.keys())
    segments: List[Tuple[int, bytes]] = []
    seg_start = addrs[0]
    buf = bytearray([mem_bytes[seg_start]])
    prev = seg_start
    for a in addrs[1:]:
        if a == prev + 1:
            buf.append(mem_bytes[a])
        else:
            segments.append((seg_start, bytes(buf)))
            seg_start = a
            buf = bytearray([mem_bytes[a]])
        prev = a
    segments.append((seg_start, bytes(buf)))
    return segments, entry_pc


def parse_elf_image(raw_bytes: bytes) -> Tuple[int, List[Tuple[int, bytes]]]:
    """Extracts `(entry_pc, [(paddr, data_bytes), ...])` from an ELF32 little-endian image."""
    if len(raw_bytes) < 52 or raw_bytes[:4] != b"\x7fELF":
        raise ValueError("Not a valid ELF file")
    if raw_bytes[4] != 1 or raw_bytes[5] != 1:
        raise ValueError("Only 32-bit little-endian ELF files are supported")

    e_entry, e_phoff, _e_shoff = struct.unpack_from("<III", raw_bytes, 24)
    _e_flags, _e_ehsize, e_phentsize, e_phnum = struct.unpack_from("<IHHH", raw_bytes, 36)

    segments: List[Tuple[int, bytes]] = []
    if e_phoff and e_phnum and e_phentsize >= 32:
        for i in range(e_phnum):
            off = e_phoff + i * e_phentsize
            if off + 32 > len(raw_bytes):
                break
            p_type, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, _p_flags, _p_align = struct.unpack_from(
                "<8I", raw_bytes, off
            )
            if p_type == 1 and p_filesz > 0:  # PT_LOAD
                if p_offset + p_filesz <= len(raw_bytes):
                    load_addr = (p_paddr if p_paddr != 0 else p_vaddr) & WORD32_MASK
                    payload = raw_bytes[p_offset : p_offset + p_filesz]
                    if p_memsz > p_filesz:
                        # Zero-pad .bss only if small and contiguous; keep PT_LOAD exact
                        pass
                    segments.append((load_addr, payload))

    if not segments:
        # Fallback to SHT_PROGBITS sections if no PT_LOAD headers
        _e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", raw_bytes, 46)
        e_shoff = struct.unpack_from("<I", raw_bytes, 32)[0]
        if e_shoff and e_shnum and _e_shentsize >= 40:
            for i in range(e_shnum):
                off = e_shoff + i * _e_shentsize
                if off + 40 > len(raw_bytes):
                    break
                _sh_name, sh_type, sh_flags, sh_addr, sh_offset, sh_size = struct.unpack_from("<6I", raw_bytes, off)
                if sh_type == 1 and (sh_flags & 0x2) and sh_size > 0:  # SHT_PROGBITS & SHF_ALLOC
                    if sh_offset + sh_size <= len(raw_bytes):
                        segments.append((sh_addr & WORD32_MASK, raw_bytes[sh_offset : sh_offset + sh_size]))

    return e_entry & WORD32_MASK, segments


def _parse_elf_symbols(raw_bytes: bytes) -> Dict[int, str]:
    """Parses ELF32 .symtab/.strtab into `{addr: symbol_name}`."""
    if len(raw_bytes) < 52 or raw_bytes[:4] != b"\x7fELF" or raw_bytes[4] != 1 or raw_bytes[5] != 1:
        return {}

    e_shoff = struct.unpack_from("<I", raw_bytes, 32)[0]
    e_shentsize, e_shnum, _e_shstrndx = struct.unpack_from("<HHH", raw_bytes, 46)
    if not e_shoff or not e_shnum or e_shentsize < 40:
        return {}

    sections = []
    for i in range(e_shnum):
        off = e_shoff + i * e_shentsize
        if off + 40 > len(raw_bytes):
            break
        sections.append(struct.unpack_from("<10I", raw_bytes, off))

    symbols: Dict[int, str] = {}
    for sh in sections:
        _sh_name, sh_type, _sh_flags, _sh_addr, sh_offset, sh_size, sh_link, _sh_info, _align, sh_entsize = sh
        if sh_type != 2 or sh_entsize < 16 or sh_link >= len(sections):  # SHT_SYMTAB
            continue
        str_sh = sections[sh_link]
        str_off, str_size = str_sh[4], str_sh[5]
        if str_off + str_size > len(raw_bytes) or sh_offset + sh_size > len(raw_bytes):
            continue
        strtab = raw_bytes[str_off : str_off + str_size]

        count = sh_size // sh_entsize
        for idx in range(count):
            ent_off = sh_offset + idx * sh_entsize
            st_name, st_value, _st_size, st_info, _st_other, st_shndx = struct.unpack_from("<IIIBBH", raw_bytes, ent_off)
            st_type = st_info & 0x0F
            if st_name == 0 or st_shndx == 0 or st_shndx >= 0xFF00:
                continue
            if st_type not in (0, 1, 2):  # NOTYPE, OBJECT, FUNC
                continue
            if st_name >= len(strtab):
                continue
            end = strtab.find(0, st_name)
            if end == -1:
                end = len(strtab)
            name = strtab[st_name:end].decode("utf-8", errors="replace").strip()
            if not name or name.startswith("$"):
                continue
            addr = st_value & WORD32_MASK
            if addr not in symbols:
                symbols[addr] = name
            elif st_type == 2 and not name.startswith("_"):  # Prefer function/non-underscore symbol
                symbols[addr] = name

    return symbols


def _extract_elf_lines_via_objdump(raw_bytes: bytes, elf_path: Optional[str] = None) -> Dict[int, Tuple[str, int]]:
    """Uses bundled `riscv-none-elf-objdump -d -l` to extract DWARF source line info from an ELF."""
    objdump = find_riscv_tool("riscv-none-elf-objdump")
    if not objdump:
        return {}

    kwargs = {"capture_output": True, "text": True, "errors": "replace", "timeout": 10.0}
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

    tmp_path = None
    target_path = elf_path
    try:
        if not target_path or not os.path.isfile(target_path):
            fd, tmp_path = tempfile.mkstemp(suffix=".elf", prefix="icefun_sym_")
            os.close(fd)
            with open(tmp_path, "wb") as f:
                f.write(raw_bytes)
            target_path = tmp_path

        res = subprocess.run([objdump, "-d", "-l", target_path], **kwargs)
        if res.returncode != 0 or not res.stdout:
            return {}

        lines_map: Dict[int, Tuple[str, int]] = {}
        cur_file: Optional[str] = None
        cur_line: Optional[int] = None

        for raw in res.stdout.splitlines():
            s = raw.strip()
            if not s:
                continue
            m_insn = _LST_INSN_RE.match(raw)
            if m_insn:
                if cur_file and cur_line is not None:
                    addr = int(m_insn.group(1), 16) & WORD32_MASK
                    if addr not in lines_map:
                        lines_map[addr] = (cur_file, cur_line)
                continue
            if _LST_FUNC_RE.match(s):
                cur_file = None
                cur_line = None
                continue
            # objdump -d -l emits `C:\path\file.c:123` or `file.c:123 (discriminator 1)`
            m_loc = _OBJDUMP_FILE_LINE_RE.match(s)
            if m_loc and not s.startswith("Disassembly"):
                cand_file = m_loc.group(1).strip()
                if os.path.splitext(cand_file)[1]:
                    cur_file = cand_file
                    cur_line = int(m_loc.group(2))
        return lines_map
    except Exception:
        return {}
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _parse_lst_file(text: str) -> Tuple[Dict[int, str], Dict[int, Tuple[str, int]]]:
    """Parses `riscv-none-elf-objdump -d -S` or `-d -l` listing text."""
    symbols: Dict[int, str] = {}
    lines_map: Dict[int, Tuple[str, int]] = {}
    cur_src: Optional[Tuple[str, int]] = None

    for raw in text.splitlines():
        s = raw.strip()
        m_fn = _LST_FUNC_RE.match(s)
        if m_fn:
            addr = int(m_fn.group(1), 16) & WORD32_MASK
            symbols[addr] = m_fn.group(2)
            cur_src = None
            continue
        m_loc = _LST_SRC_RE.match(s)
        if m_loc and not _LST_INSN_RE.match(raw):
            cand_file = m_loc.group(1).strip()
            if os.path.splitext(cand_file)[1].lower() in (".c", ".h", ".s", ".asm", ".cpp"):
                cur_src = (cand_file, int(m_loc.group(2)))
                continue
        m_insn = _LST_INSN_RE.match(raw)
        if m_insn and cur_src is not None:
            addr = int(m_insn.group(1), 16) & WORD32_MASK
            if addr not in lines_map:
                lines_map[addr] = cur_src

    return symbols, lines_map


def _parse_map_file(text: str) -> Tuple[Dict[int, str], Dict[int, Tuple[str, int]]]:
    symbols: Dict[int, str] = {}
    for raw in text.splitlines():
        m = _MAP_SYM_RE.match(raw)
        if m:
            addr = int(m.group(1), 16) & WORD32_MASK
            name = m.group(2)
            if addr not in symbols:
                symbols[addr] = name
    return symbols, {}


class DebugSymbolTable:
    """Generic container holding RV32I symbols, source line maps, and cached host sources."""

    def __init__(self):
        self.symbols_by_phys: Dict[int, str] = {}
        self.symbols_by_name: Dict[str, int] = {}
        self.sorted_symbols: List[Tuple[int, str]] = []
        self._sorted_phys: List[int] = []
        self.lines_by_phys: Dict[int, Tuple[str, int]] = {}
        self.source_dirs: List[str] = []
        self.source_cache: Dict[str, Optional[List[str]]] = {}
        self.source_path: Optional[str] = None
        self.format_name: str = ""

    def clear(self):
        self.symbols_by_phys.clear()
        self.symbols_by_name.clear()
        self.sorted_symbols.clear()
        self._sorted_phys.clear()
        self.lines_by_phys.clear()
        self.source_dirs.clear()
        self.source_cache.clear()
        self.source_path = None
        self.format_name = ""

    def has_data(self) -> bool:
        return bool(self.symbols_by_phys or self.lines_by_phys)

    @property
    def summary_info(self) -> str:
        if not self.has_data():
            return "No symbols loaded"
        fname = os.path.basename(self.source_path) if self.source_path else "Symbols"
        parts = [f"{len(self.symbols_by_phys)} symbols"]
        if self.lines_by_phys:
            parts.append(f"{len(self.lines_by_phys)} lines")
        fmt = f" [{self.format_name}]" if self.format_name else ""
        return f"{fname}{fmt} ({', '.join(parts)})"

    def _apply_parsed(
        self,
        symbols: Dict[int, str],
        lines: Dict[int, Tuple[str, int]],
        source_path: str,
        format_name: str,
        source_dirs: List[str],
    ):
        self.clear()
        self.source_path = source_path
        self.format_name = format_name
        self.source_dirs = list(source_dirs)
        self.lines_by_phys = dict(lines)

        entries: List[Tuple[int, str]] = []
        for addr, name in symbols.items():
            a = addr & WORD32_MASK
            self.symbols_by_phys[a] = name
            self.symbols_by_name[name] = a
            entries.append((a, name))
        entries.sort(key=lambda x: x[0])
        self.sorted_symbols = entries
        self._sorted_phys = [x[0] for x in entries]

    def load_from_maps(
        self,
        symbols: Dict[int, str],
        lines: Dict[int, Tuple[str, int]],
        source_path: str,
        format_name: str,
        source_dirs: Optional[List[str]] = None,
        inline_sources: Optional[Dict[str, str]] = None,
    ) -> Tuple[bool, str]:
        """Populates symbols and source-line maps directly from in-memory dictionaries."""
        clean_syms = {
            (addr & WORD32_MASK): name
            for addr, name in (symbols or {}).items()
            if name and not name.startswith(".L")
        }
        self._apply_parsed(
            clean_syms,
            dict(lines or {}),
            source_path or "editor.c",
            format_name or "RV32CC",
            list(source_dirs or []),
        )
        if inline_sources:
            for src_key, src_text in inline_sources.items():
                if not src_key:
                    continue
                split_lines = src_text.splitlines()
                self.source_cache[src_key.lower()] = split_lines
                self.source_cache[os.path.basename(src_key).lower()] = split_lines
        return True, self.summary_info

    def get_symbol(self, addr: int) -> Optional[str]:
        return self.symbols_by_phys.get(addr & WORD32_MASK)

    def get_enclosing_symbol(self, addr: int, max_distance: int = 0x1000) -> Optional[Tuple[str, int]]:
        """Returns `(symbol_name, byte_offset)` for nearest symbol at or before `addr`."""
        if not self._sorted_phys:
            return None
        addr &= WORD32_MASK
        idx = bisect_right(self._sorted_phys, addr) - 1
        if idx < 0:
            return None
        sym_addr, name = self.sorted_symbols[idx]
        dist = addr - sym_addr
        if 0 <= dist <= max_distance:
            return name, dist
        return None

    def _load_source_file_lines(self, src_file: str) -> Optional[List[str]]:
        key = src_file.lower()
        if key in self.source_cache:
            return self.source_cache[key]
        base_name = os.path.basename(src_file)
        base_key = base_name.lower()
        if base_key in self.source_cache:
            return self.source_cache[base_key]

        candidates: List[str] = []
        norm_rel = src_file.replace("\\", os.sep).replace("/", os.sep)
        if os.path.isabs(src_file) and os.path.isfile(src_file):
            candidates.append(src_file)
        for d in self.source_dirs:
            if not d or not os.path.isdir(d):
                continue
            candidates.append(os.path.join(d, norm_rel))
            candidates.append(os.path.join(d, base_name))

        loaded: Optional[List[str]] = None
        for cand in candidates:
            if os.path.isfile(cand):
                for enc in ("utf-8", "latin-1"):
                    try:
                        with open(cand, "r", encoding=enc) as f:
                            loaded = f.read().splitlines()
                        break
                    except (OSError, UnicodeDecodeError):
                        continue
                if loaded is not None:
                    break

        self.source_cache[key] = loaded
        return loaded

    def get_source_location(self, addr: int) -> Optional[Tuple[str, int, Optional[str]]]:
        """Returns `(filename, line_no, source_text_or_None)` for `addr`."""
        entry = self.lines_by_phys.get(addr & WORD32_MASK)
        if not entry:
            return None
        src_file, line_no = entry
        short_name = os.path.basename(src_file) or src_file
        src_lines = self._load_source_file_lines(src_file)
        src_text: Optional[str] = None
        if src_lines is not None and 1 <= line_no <= len(src_lines):
            src_text = src_lines[line_no - 1].strip()
        return short_name, line_no, src_text

    def load_from_bytes(
        self,
        raw_bytes: bytes,
        virtual_path: str,
        source_dirs: Optional[List[str]] = None,
        elf_disk_path: Optional[str] = None,
    ) -> Tuple[bool, str]:
        try:
            if not raw_bytes:
                return False, f"Empty debug file: '{os.path.basename(virtual_path)}'"
            dirs = list(source_dirs or [])
            ext = os.path.splitext(virtual_path)[1].lower()

            if raw_bytes[:4] == b"\x7fELF" or ext == ".elf":
                syms = _parse_elf_symbols(raw_bytes)
                lines = _extract_elf_lines_via_objdump(raw_bytes, elf_path=elf_disk_path)
                if syms or lines:
                    self._apply_parsed(syms, lines, virtual_path, "ELF32", dirs)
                    return True, self.summary_info
                return False, f"No symbols found in {os.path.basename(virtual_path)}."

            text = raw_bytes.decode("utf-8", errors="replace")
            if ext == ".lst" or _LST_FUNC_RE.search(text):
                syms, lines = _parse_lst_file(text)
                if syms or lines:
                    self._apply_parsed(syms, lines, virtual_path, "LST", dirs)
                    return True, self.summary_info

            syms, lines = _parse_map_file(text)
            if syms or lines:
                self._apply_parsed(syms, lines, virtual_path, "MAP", dirs)
                return True, self.summary_info

            return False, f"No recognized symbols in {os.path.basename(virtual_path)}."
        except Exception as e:
            return False, f"Could not load symbols: {e}"

    def load_from_file(self, host_path: str, source_dirs: Optional[List[str]] = None) -> Tuple[bool, str]:
        try:
            if not host_path or not os.path.isfile(host_path):
                return False, f"File not found: '{host_path}'"
            dirs: List[str] = []
            host_dir = os.path.dirname(os.path.abspath(host_path))
            for d in [host_dir] + list(source_dirs or []):
                if d and os.path.isdir(d) and d not in dirs:
                    dirs.append(d)
            with open(host_path, "rb") as f:
                raw_bytes = f.read()
            return self.load_from_bytes(raw_bytes, host_path, source_dirs=dirs, elf_disk_path=host_path)
        except Exception as e:
            return False, f"Could not load symbols: {e}"

    def auto_discover(self, program_path: str, search_dirs: List[str]) -> Tuple[bool, str]:
        """Searches for matching .elf / .lst / .map / .sym beside `program_path` or in `search_dirs`."""
        if not program_path:
            return False, ""
        stem = os.path.splitext(os.path.basename(program_path))[0].lower()
        if not stem:
            return False, ""

        seen_dirs: List[str] = []
        prog_dir = os.path.dirname(os.path.abspath(program_path)) if os.path.exists(program_path) else ""
        for d in ([prog_dir] if prog_dir else []) + list(search_dirs or []):
            if d and os.path.isdir(d):
                norm = os.path.normcase(os.path.abspath(d))
                if norm not in seen_dirs:
                    seen_dirs.append(norm)

        for d in seen_dirs:
            try:
                entries = {e.name.lower(): e.path for e in os.scandir(d) if e.is_file()}
            except OSError:
                continue
            for ext in (".elf", ".lst", ".map", ".sym"):
                cand = entries.get(stem + ext)
                if cand:
                    ok, msg = self.load_from_file(cand, source_dirs=seen_dirs)
                    if ok:
                        return True, msg
        return False, ""
