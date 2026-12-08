# iceFUN RV32I SoC & Serial Monitor

Complete RV32I softcore processor and System-on-Chip targeting the **Devantech iceFUN** (Lattice iCE40-HX8K `cb132`), featuring an interactive serial monitor ROM with Intel HEX upload, memory/register inspection, and a host Telnet-to-Serial bridge.

## Workspace Layout
- `docs/` — Official `iceFUNdoc.pdf`, `icefun-fpga-board-schematic.pdf`, `icefun_reference.pcf`, and [c_development.md](docs/c_development.md)
- `tools/` — Self-contained OSS CAD Suite (`yosys`, `nextpnr-ice40`, `icepack`, `icetime`, `iverilog`, `vvp`), xPack `riscv-none-elf-gcc`, Devantech `iceFUNprog`, `icefun_flash.py`, and `bin2hex.py`
- `rtl/` — Verilog RTL (`rv32i_cpu.v`, `uart.v`, `led_matrix.v`, `bram_rom.v`, `bram_ram.v`, `icefun_rv32i_top.v`)
- `constraints/iceFUN.pcf` — Pin constraints for iceFUN `cb132`
- `fw/` — Freestanding C monitor firmware (`monitor.c`, `start.S`, `linker.ld`, `soc.h`), RV32I ISA self-test (`fw/tests/isa_test.S`), and RAM demo (`fw/examples/hello_ram/`)
- `sim/` — Icarus Verilog testbenches (`tb_rv32i.v`, `tb_soc.v`)
- `host/` — Host serial terminal (`serial_term.py`), Telnet-to-Serial bridge (`telnet_serial_bridge.py`), and live board test (`verify_live.py`)
- `pic_fw/` — Custom `PIC16LF1459` Dual-CDC USB firmware (`iceFUNprog` on `COM17` + FPGA UART bridge on `COM18`) with `build_pic.ps1` and `flash_pic.ps1`
- `build.ps1` — PowerShell build, simulation, synthesis, and flashing script
- `build_app.ps1` — One-command C application compiler targeting User RAM (`0x0000_2000`)

## Hardware Pinout & Wiring (Single-Cable Onboard USB Dual-CDC)
The iceFUN's onboard `PIC16LF1459` runs custom Dual-CDC firmware ([pic_fw/](pic_fw/)), providing both USB programming (`COM17`) and a transparent USB-UART bridge (`COM18`) over the single USB Mini-B cable—no external FTDI adapter is required:

| Signal | FPGA Ball | Connection | Function |
|---|---|---|---|
| `uart_tx` | `P4` | PIC `RB5` (`RX`) via `R5` | FPGA → USB UART (`COM18`) |
| `uart_rx` (pull-up) | `P5` | PIC `RB7` (`TX`) via `R6` | USB UART (`COM18`) → FPGA |
| `clk12MHz` | `P7` | On-board (PIC `RA4`) | 12 MHz oscillator |
| `key1`..`key4` | `C11, C6, A11, A5` | On-board | Active-low buttons (`key1+key4` = reset) |
| `led1`..`led8` / `lcol1`..`lcol4` | `C10..C4` / `A12..C5` | On-board | 4x8 LED matrix |
| `spkp`, `spkm` | `M12, M6` | On-board | Differential piezo speaker |
| `red`, `green`, `blue` | `P14, N14, L14` | On-board | RGB drivers |

**Serial format:** `115200` baud, `8N1`, no flow control.

## Memory Map
| Address Range | Size | Description |
|---|---|---|
| `0x0000_0000` – `0x0000_1FFF` | 8 KiB | Monitor ROM (EBR, read-only) |
| `0x0000_2000` – `0x0000_2BFF` | 3 KiB | User RAM (available for `load`, `ww`, `g`) |
| `0x0000_2C00` – `0x0000_2FFF` | 1 KiB | Monitor `.data`/`.bss`/stack (`sp = 0x3000`) |
| `0x1000_0000` | 4 B | `UART_DATA` (W: TX byte; R: `[7:0]` RX byte, `[8]` valid) |
| `0x1000_0004` | 4 B | `UART_STATUS` (R: bit0 `tx_busy`, bit1 `rx_valid`, bit2 `rx_full`, bit3 `rx_overrun`) |
| `0x1000_0010` | 4 B | `LED_MATRIX` (R/W 32-bit, active-high per LED) |
| `0x1000_0014` | 4 B | `BUTTONS` (R: `[3:0]` `{key4,key3,key2,key1}` active-high) |
| `0x1000_0018` | 4 B | `SPEAKER` (R/W `[15:0]` half-period divider at 12 MHz; `0` = mute) |
| `0x1000_001C` | 4 B | `RGB_LED` (R/W `[2:0]` `{blue,green,red}`) |
| `0x1000_0020` | 4 B | `TIMER_US` (R: 32-bit microsecond counter) |
| `0x1000_0024` | 4 B | `TIMER_CYCLES` (R: 32-bit clock cycle counter) |
| `0x1000_0028` | 4 B | `SYS_INFO` (R: `0x52563332` = `"RV32"`) |

## Build, Simulate, Synthesis & Flash
```powershell
# Full firmware + simulations + synthesis/P&R
powershell -ExecutionPolicy Bypass -File build.ps1

# Flash bitstream to iceFUN (COM17)
python tools/icefun_flash.py --port COM17 build/soc.bin
```

## Writing & Building C Programs
Compile custom bare-metal C programs for User RAM (`0x0000_2000`, 3 KiB max) with:
```powershell
powershell -ExecutionPolicy Bypass -File build_app.ps1 -Source fw/examples/hello_ram/hello_ram.c
```
Then type `load` in PuTTY, paste the generated `build/*.ihex`, and run `g 2000`. See [docs/c_development.md](docs/c_development.md) for the full C SDK guide, peripheral examples, and manual GCC flags.

## Connecting with Telnet or Serial Terminal
- **Option A — Telnet client via local bridge:**
  ```powershell
  python host/telnet_serial_bridge.py --port COM18 --tcp-port 2323
  ```
  Then connect with any Telnet client (`telnet 127.0.0.1 2323`, PuTTY Telnet mode, or TeraTerm TCP/IP) to `127.0.0.1:2323`.
- **Option B — Direct Serial Terminal:**
  ```powershell
  python host/serial_term.py --port COM18
  ```
  Or upload an Intel HEX file directly:
  ```powershell
  python host/serial_term.py --port COM18 --send-hex build/hello_ram.ihex
  ```

## Monitor Commands
- `help` / `?` — List commands
- `info` — Print SoC ID, memory map, uptime, cycle counter
- `d <addr> [len]` — Hex + ASCII memory dump
- `rw|rh|rb <addr>` — Read 32/16/8-bit value
- `ww|wh|wb <addr> <val>` — Write 32/16/8-bit value
- `fill <addr> <len> <byte>` — Fill memory range
- `load` — Receive Intel HEX records into RAM (`:00000001FF` ends, empty line/Ctrl-C cancels)
- `g [addr]` — Call function at `addr` (default `0x2000`) and print return value `a0` + cycles
- `led <hex32>` — Set 4x8 LED matrix
- `btn` — Read push button states
- `beep <hz> <ms>` — Play piezo tone
- `rgb <0..7>` — Set RGB LED outputs
- `demo` — Run scratch RAM + LED + RGB self-test
- `reset` — Warm restart monitor

## Remote Hardware Debugger (`debugger/`)
The SoC includes an on-chip hardware debug core (`rtl/debug_core.v`, `rtl/debug_transport_uart.v`) that shares `COM18` (`115200 8N1`) transparently with the Monitor ROM. Flash `build/soc.bin` to enable it on hardware.

```powershell
# Launch GUI debugger (auto-detects COM18)
python -m debugger

# Open a specific assembly/C file or TCP bridge
python -m debugger fw/examples/hello_ram/hello_ram.c --port COM18
python -m debugger --port tcp://127.0.0.1:2323

# CLI / interactive REPL
python -m debugger --port COM18 --ping
python -m debugger --port COM18 --cli
```

- **Shortcuts**: `F9` Compile/Assemble & Upload, `Ctrl+L` Load `.elf`/`.ihex`/`.bin` or Attach Monitor ROM, `F5` Run, `F10` Step Over, `F11` Step Into, `Shift+F5` Stop/Halt, `F8` Animate, `Ctrl+R` Reset, `Ctrl+M` Target UART Console & Peripherals.
- **Breakpoints**: Up to 4 hardware breakpoints work across both Monitor ROM and User RAM; additional User RAM breakpoints use `EBREAK` patches.
